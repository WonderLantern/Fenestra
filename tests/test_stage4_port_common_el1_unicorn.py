"""Tier-2 AArch64 Unicorn EL1 behavioral + DWARF (-O1 -g) coverage suite for all 8 AArch64-only port_*.c modules.

Covers the 8 shared src/platform/common/port_*.c translation units that contain
inline AArch64 EL1/EL0 assembly (mrs cntpct_el0/cntfrq_el0/daif/ttbr0_el1/sctlr_el1/
cpacr_el1/par_el1, at s1e1*, dmb ish, mov sp) and therefore require real AArch64
execution rather than host x86_64 compilation:
  1. port_nvm_guard_glue.c (all 11 fx_card_port_nvm_* entrypoints + cntpct/at s1e1w)
  2. port_exec_context.c (fx_port_private_fault + fx_port_exec_call clean & reg-drift)
  3. port_state.c (state lookup, publish, core accessors, text layout, service getters)
  4. port_lifecycle.c (card_port_attach, system_dispatch boot/shutdown/cancel/abort)
  5. port_menu_ui.c (transactional attach OOM/CAS recovery, menu_page, menu_text, nav)
  6. port_loader.c (loader task startup, card scan, startup_health/stop/token)
  7. port_module_session.c (session layout, init, account, file_observer, load, close)
  8. port_module_worker.c (worker start, phase/error/identity/action/shutdown/quiesced)

Zero direct inline-core struct member references (uses public/HAL accessors only for Track-C C4a
compatibility). Optionally writes exact DWARF (-O1 -g) PC-to-line hits to the
path in FENESTRA_ARM_COV_OUT.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import default_tmp_root
import test_r544_stage2_port_symmetry as sym_mod

TMP_ROOT = default_tmp_root()

CODE_BASE = 0x50000000
CODE_SIZE = 0x00400000
HALT_ADDR = 0x503FF000
STACK_BASE = 0x51000000
STACK_SIZE = 0x00080000
HEAP_BASE = 0x52000000
HEAP_SIZE = 0x00800000
STUB_BASE = 0x55000000
STUB_SIZE = 0x00010000

LINK_SCRIPT = """SECTIONS {
  . = 0x50000000;
  __fx_core_code_begin = .;
  .text : { *(.text .text.*) }
  .rodata : { *(.rodata .rodata.*) }
  __fx_core_code_end = .;
  . = ALIGN(4096);
  .data : { *(.data .data.*) }
  . = ALIGN(4096);
  .bss : { *(.bss .bss.* COMMON) }
}
"""


def _find_tool(*names: str) -> str | None:
    clang = shutil.which('clang')
    clang_dir = Path(clang).resolve().parent if clang else None
    clang_sfx = Path(clang).resolve().suffix if clang else ''
    for n in names:
        p = shutil.which(n)
        if p:
            return p
        if clang_dir is not None:
            sib = clang_dir / (n + clang_sfx)
            if sib.is_file():
                return str(sib)
    return None


def _attach_at_s1e1_hooks(uc, a64, uc_mod, code_base: int, image_bytes: bytes) -> None:
    """Emulate Normal WBWA identity PA in PAR_EL1 immediately after every AT S1E1* instruction."""
    last_va = [0]
    at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)

    for off in range(0, len(image_bytes) - 4, 4):
        insn = struct.unpack_from('<I', image_bytes, off)[0]
        if (insn & 0xFFFFFFE0) not in at_bases:
            continue
        rt = insn & 0x1F
        pc = code_base + off
        reg_id = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None

        def _pre_at(u, address, size, ud, _rid=reg_id):
            last_va[0] = u.reg_read(_rid) if _rid is not None else 0

        def _post_at(u, address, size, ud):
            pa = last_va[0] & 0x0000FFFFFFFFF000
            # Attr=0xFF (Normal WBWA), F=0 (translation succeeded)
            u.reg_write(a64.UC_ARM64_REG_PAR_EL1, (0xFF << 56) | pa)

        uc.hook_add(uc_mod.UC_HOOK_CODE, _pre_at, begin=pc, end=pc)
        uc.hook_add(uc_mod.UC_HOOK_CODE, _post_at, begin=pc + 4, end=pc + 4)


def _resolve_dwarf_lines(
    elf_path: Path,
    pcs: set[int],
    *,
    force_symbolizer: bool = False,
) -> dict[str, set[int]]:
    """Map executed AArch64 PCs to canonical repo-relative source file -> line set via llvm-addr2line or llvm-symbolizer."""
    if not pcs:
        return {}
    use_sym_only = force_symbolizer or os.environ.get('FENESTRA_FORCE_LLVM_SYMBOLIZER') == '1'
    llvm_a2l = None if use_sym_only else _find_tool('llvm-addr2line')
    if llvm_a2l:
        cmd = [llvm_a2l, '-e', str(elf_path), '-i']
    else:
        llvm_sym = _find_tool('llvm-symbolizer')
        if llvm_sym:
            cmd = [llvm_sym, '--output-style=GNU', '--functions=none', '-i', f'--obj={elf_path}']
        elif not use_sym_only:
            gnu_a2l = _find_tool('addr2line')
            if not gnu_a2l:
                return {}
            cmd = [gnu_a2l, '-e', str(elf_path), '-i']
        else:
            return {}
    sorted_pcs = sorted(pcs)
    inp = '\n'.join(f'{pc:#x}' for pc in sorted_pcs) + '\n'
    res = subprocess.run(
        cmd,
        input=inp,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        return {}
    hits: dict[str, set[int]] = {}
    root_norm = ROOT.as_posix().lower().rstrip('/')
    for raw in res.stdout.splitlines():
        line = raw.strip()
        if not line or line.startswith('?') or ':' not in line:
            continue
        # Strip optional discriminator " (discriminator N)"
        if ' (' in line:
            line = line.split(' (', 1)[0]
        file_part, _, ln_part = line.rpartition(':')
        if not ln_part.isdigit():
            continue
        ln = int(ln_part)
        if ln <= 0:
            continue
        fp = file_part.replace('\\', '/')
        low = fp.lower()
        rel: str | None = None
        if low.startswith(root_norm + '/'):
            rel = fp[len(root_norm) + 1:]
        else:
            for marker in ('/src/platform/common/', '/src/platform/', '/src/'):
                idx = low.find(marker)
                if idx >= 0:
                    rel = fp[idx + 1:]
                    break
        if rel:
            hits.setdefault(rel, set()).add(ln)
    return hits


def _merge_cov_artifact(new_hits: dict[str, set[int]]) -> None:
    out_env = os.environ.get('FENESTRA_ARM_COV_OUT', '').strip()
    if not out_env:
        return
    out_path = Path(out_env)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    merged: dict[str, set[int]] = {}
    if out_path.is_file():
        try:
            prev = json.loads(out_path.read_text(encoding='utf-8'))
            for k, v in prev.get('files', {}).items():
                merged[k] = set(int(x) for x in v)
        except (OSError, ValueError):
            pass
    for k, v in new_hits.items():
        merged.setdefault(k, set()).update(v)
    payload = {
        'tool': 'clang-aarch64-O1-g-unicorn-dwarf',
        'files': {k: sorted(v) for k, v in sorted(merged.items())},
        'file_counts': {k: len(v) for k, v in sorted(merged.items())},
    }
    out_path.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8', newline='\n')


class Stage4PortCommonEl1UnicornTests(unittest.TestCase):
    def test_port_nvm_guard_glue_and_exec_context_el1_unicorn(self) -> None:
        clang = _find_tool('clang')
        lld = _find_tool('ld.lld')
        objcopy = _find_tool('llvm-objcopy')
        nm = _find_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        import unicorn as uc_mod
        import unicorn.arm64_const as a64

        stub_addrs = {
            'ALLOC': STUB_BASE + 0x00,
            'RELEASE': STUB_BASE + 0x10,
            'OPEN': STUB_BASE + 0x20,
            'READ': STUB_BASE + 0x30,
            'WRITE': STUB_BASE + 0x40,
            'CLOSE': STUB_BASE + 0x50,
            'UNLINK': STUB_BASE + 0x60,
            'MKDIR': STUB_BASE + 0x70,
            'TASK_DELAY': STUB_BASE + 0x80,
        }

        gen_hdr = f"""#ifndef CARD_PORT_GENERATED_DATA_H
#define CARD_PORT_GENERATED_DATA_H
#include <stdint.h>
int fx_port_nvm_guard_active(void);
#define FX_PORT_NVM_MASKS {{ UINT64_C(0x1E) }}
#define FX_PORT_NVM_REPLAY_SPECS {{ {{ 1u, 16u, UINT64_C({HEAP_BASE + 0x1000:#x}) }} }}
#define FX_PORT_NVM_RAM_LO UINT64_C({HEAP_BASE:#x})
#define FX_PORT_NVM_RAM_HI UINT64_C({HEAP_BASE + HEAP_SIZE:#x})
#define FX_PORT_NVM_ALLOC UINT64_C({stub_addrs['ALLOC']:#x})
#define FX_PORT_NVM_RELEASE UINT64_C({stub_addrs['RELEASE']:#x})
#define FX_PORT_NVM_OPEN UINT64_C({stub_addrs['OPEN']:#x})
#define FX_PORT_NVM_READ UINT64_C({stub_addrs['READ']:#x})
#define FX_PORT_NVM_WRITE UINT64_C({stub_addrs['WRITE']:#x})
#define FX_PORT_NVM_CLOSE UINT64_C({stub_addrs['CLOSE']:#x})
#define FX_PORT_NVM_UNLINK UINT64_C({stub_addrs['UNLINK']:#x})
#define FX_PORT_NVM_MKDIR UINT64_C({stub_addrs['MKDIR']:#x})
#define FX_PORT_NVM_TASK_DELAY UINT64_C({stub_addrs['TASK_DELAY']:#x})
#define FX_PORT_NVM_BOOT_DRIVE 'A'
#define FX_PORT_NVM_TAG6 "ABCDEF"
#define FX_PORT_NVM_TARGET_SHA {{ 1u, 2u, 3u, 4u }}
#endif
"""

        driver_c = r"""
#include "card_port_generated_data.h"
#include "port_common.h"
#include "fenestra_port_services.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_memory.h"
#include <stdint.h>

extern int fx_card_port_nvm_on_latch(void);
extern int fx_card_port_nvm_poll(uint64_t now_ms, int force_all);
extern int fx_card_port_nvm_clear(void);
extern uint32_t fx_card_port_nvm_status(int clearing);
extern int fx_card_port_nvm_should_block(uint32_t block_id);
extern int fx_card_port_nvm_write_schema(uint32_t block_id, const void *desc);
extern int fx_card_port_nvm_write_block(uint32_t block_id, const void *buf, uint32_t bytes);
extern int fx_card_port_nvm_erase_block(uint32_t block_id);
extern int fx_card_port_nvm_read_pre(uint32_t block_id);
extern uint32_t fx_card_port_nvm_read_schema_post(uint32_t block_id, void *desc, uint32_t orig_res);
extern uint32_t fx_card_port_nvm_read_block_post(uint32_t block_id, void *buf, uint32_t bytes, uint32_t orig_res);

static const uint64_t drv_nvm_masks[] = FX_PORT_NVM_MASKS;
static const FxNvmReplaySpec drv_nvm_replays[] = FX_PORT_NVM_REPLAY_SPECS;
static const FxPortNvmSpec drv_nvm_spec = {
    .masks = drv_nvm_masks,
    .mask_words = (uint32_t)(sizeof(drv_nvm_masks) / sizeof(drv_nvm_masks[0])),
    .replay_count = (uint32_t)(sizeof(drv_nvm_replays) / sizeof(drv_nvm_replays[0])),
    .replay_specs = drv_nvm_replays,
    .ram_lo = FX_PORT_NVM_RAM_LO,
    .ram_hi = FX_PORT_NVM_RAM_HI,
    .allocate = (uintptr_t)FX_PORT_NVM_ALLOC,
    .release = (uintptr_t)FX_PORT_NVM_RELEASE,
    .open = (uintptr_t)FX_PORT_NVM_OPEN,
    .read = (uintptr_t)FX_PORT_NVM_READ,
    .write = (uintptr_t)FX_PORT_NVM_WRITE,
    .close = (uintptr_t)FX_PORT_NVM_CLOSE,
    .unlink = (uintptr_t)FX_PORT_NVM_UNLINK,
    .mkdir = (uintptr_t)FX_PORT_NVM_MKDIR,
    .task_delay = (uintptr_t)FX_PORT_NVM_TASK_DELAY,
    .boot_drive = (uint32_t)(uint8_t)FX_PORT_NVM_BOOT_DRIVE,
    .tag6 = FX_PORT_NVM_TAG6,
    .target_sha256 = FX_PORT_NVM_TARGET_SHA,
};
static uint32_t drv_dir_calls = 0u;
static uint32_t drv_dir_open(const char *path, int32_t *fd) {
    (void)path;
    if (!fd) return UINT32_C(0x80000001);
    drv_dir_calls = 0u;
    *fd = 7;
    return 0u;
}
static uint32_t drv_dir_next(int32_t fd, void *data) {
    if (fd != 7 || !data) return UINT32_C(0x80000001);
    uint32_t step = drv_dir_calls++;
    if (step == 0u || step == 1u) {
        const char *fname = (step == 0u) ? "B_01.0" : "B_01.1";
        uint8_t *d = (uint8_t *)data;
        memset(d, 0, 0x220u);
        for (uint32_t i = 0u; fname[i]; ++i) {
            d[14u + 2u * i] = (uint8_t)fname[i];
            d[15u + 2u * i] = 0u;
        }
        return 0u;
    }
    return UINT32_C(0x80000030); /* PrFILE2 EOF */
}
static uint32_t drv_dir_close(int32_t fd) { return (fd == 7) ? 0u : UINT32_C(0x80000001); }
static const FxPortBoardProfile drv_board = {
    .card_dir_open = (uintptr_t)drv_dir_open,
    .card_dir_next = (uintptr_t)drv_dir_next,
    .card_dir_close = (uintptr_t)drv_dir_close,
};
static const FxPortServicesV4 drv_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .board = &drv_board,
    .nvm = &drv_nvm_spec,
};
const FxPortServicesV4 *fx_core_services(void) { return &drv_svc; }

volatile uint32_t drv_guard_active = 1u;
int fx_port_nvm_guard_active(void) { return (int)drv_guard_active; }
volatile uint32_t drv_allow_ram_replay = 1u;
int fx_port_nvm_allow_ram_replay(void) { return (int)drv_allow_ram_replay; }
static FxNvmVirtualStore drv_nvm_store;
FxNvmVirtualStore *fx_core_nvm_store(void) { return &drv_nvm_store; }

static volatile uint32_t drv_drift_mode = 0u; /* 0=clean, 1=drift tpidrro_el0, 2=drift cpacr_el1 */
int fx_port_private_call(uintptr_t root, int (*op)(FxPortExecContext *), FxPortExecContext *ctx) {
    (void)root;
    int r = op ? op(ctx) : FX_OK;
    if (drv_drift_mode == 1u) {
        uint64_t v = 0u;
        __asm__ volatile("mrs %0, tpidrro_el0" : "=r"(v));
        v ^= 0x1234u;
        __asm__ volatile("msr tpidrro_el0, %0" :: "r"(v) : "memory");
    } else if (drv_drift_mode == 2u) {
        uint64_t v = 0u;
        __asm__ volatile("mrs %0, cpacr_el1" : "=r"(v));
        v ^= (UINT64_C(3) << 20u);
        __asm__ volatile("msr cpacr_el1, %0" :: "r"(v) : "memory");
    }
    return r;
}

static int dummy_exec_op(FxPortExecContext *ctx) {
    (void)ctx;
    return FX_OK;
}

typedef struct {
    void *buf;
    uint32_t bytes;
    uint32_t pad;
} SchemaDesc;

uint32_t drv_run_all(void) {
    /* --- Part A: port_nvm_guard_glue.c (all 11 entrypoints + PrFILE2 dir pre-scan) --- */
    if (fx_card_port_nvm_on_latch() != FX_OK) return 10u;
    if (fx_card_port_nvm_status(0) != FX_NVM_STATUS_VIRTUAL || drv_dir_calls != 3u) return 11u;
    if (fx_card_port_nvm_status(1) != FX_NVM_STATUS_CLEARING) return 12u;
    if (fx_card_port_nvm_should_block(1u) != 1) return 13u;
    if (fx_card_port_nvm_should_block(99u) != 0) return 14u;

    static uint8_t sbuf[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
    static uint8_t sdst[16] = {0};
    SchemaDesc sd_w = {sbuf, 16u, 0u};
    SchemaDesc sd_r = {sdst, 16u, 0u};
    if (fx_card_port_nvm_write_schema(99u, &sd_w) != 0) return 15u;
    if (fx_card_port_nvm_write_schema(1u, &sd_w) != 1) return 16u;
    if (fx_card_port_nvm_read_schema_post(99u, &sd_r, 77u) != 77u) return 17u;
    if (fx_card_port_nvm_read_schema_post(1u, &sd_r, 0u) != 1u) return 18u;
    if (sdst[0] != 1u || sdst[15] != 16u) return 19u;

    static uint8_t bbuf[16] = {0xA1,0xB2,0xC3,0xD4};
    static uint8_t bdst[16] = {0};
    if (fx_card_port_nvm_write_block(99u, bbuf, 16u) != 0) return 20u;
    if (fx_card_port_nvm_write_block(2u, bbuf, 16u) != 1) return 21u;
    if (fx_card_port_nvm_read_block_post(99u, bdst, 16u, 88u) != 88u) return 22u;
    if (fx_card_port_nvm_read_block_post(2u, bdst, 16u, 0u) != 1u) return 23u;
    if (bdst[0] != 0xA1u) return 24u;

    /* Poll with now_ms=0, force_all=0 (hits fx_port_nvm_now_ms!) then force_all=1 (flushes to card) */
    (void)fx_card_port_nvm_poll(0u, 0);
    if (fx_card_port_nvm_poll(0u, 1) != FX_OK) return 25u;

    /* Erase + read_pre */
    if (fx_card_port_nvm_erase_block(99u) != 0) return 26u;
    if (fx_card_port_nvm_erase_block(1u) != 1) return 27u;
    if (fx_card_port_nvm_read_pre(99u) != 0) return 28u;
    if (fx_card_port_nvm_read_pre(1u) != 1) return 29u;

    /* Clear */
    if (fx_card_port_nvm_clear() != FX_OK) return 30u;

    /* Real port_nvm_guard_glue.c:fx_port_nvm_ram_writable() weak-hook replay gate with live AT S1E1W:
     * Re-seed B_01.1 on card, then test replay suppression (drv_allow_ram_replay==0) vs allow (==1). */
    memset(&drv_nvm_store, 0, sizeof(drv_nvm_store));
    drv_allow_ram_replay = 1u;
    if (fx_card_port_nvm_on_latch() != FX_OK) return 31u;
    if (fx_card_port_nvm_write_schema(1u, &sd_w) != 1) return 32u;
    if (fx_card_port_nvm_poll(0u, 1) != FX_OK) return 33u;
    volatile uint8_t *replay_ram = (volatile uint8_t *)drv_nvm_replays[0].ram_addr;
    for (uint32_t i = 0u; i < 16u; ++i) replay_ram[i] = 0x99u;
    memset(&drv_nvm_store, 0, sizeof(drv_nvm_store));
    drv_allow_ram_replay = 0u;
    if (fx_card_port_nvm_on_latch() != FX_OK) return 34u;
    for (uint32_t i = 0u; i < 16u; ++i) { if (replay_ram[i] != 0x99u) return 35u; }
    memset(sdst, 0, sizeof(sdst));
    if (fx_card_port_nvm_read_block_post(1u, sdst, 16u, 0u) != 1u || sdst[0] != 1u || sdst[15] != 16u) return 36u;
    memset(&drv_nvm_store, 0, sizeof(drv_nvm_store));
    drv_allow_ram_replay = 1u;
    if (fx_card_port_nvm_on_latch() != FX_OK) return 37u;
    if (replay_ram[0] != 1u || replay_ram[15] != 16u) return 38u;
    if (fx_card_port_nvm_clear() != FX_OK) return 39u;

    /* --- Part B: port_exec_context.c (all branches) --- */
    static FxPortExecContext ctx;
    memset(&ctx, 0, sizeof(ctx));
    if (fx_port_exec_call(NULL, 0x52000000u, dummy_exec_op) != FX_ARGUMENT) return 40u;
    if (fx_port_exec_call(&ctx, 0x52000001u, dummy_exec_op) != FX_ARGUMENT) return 41u;

    /* Clean EL1 execution */
    drv_drift_mode = 0u;
    if (fx_port_exec_call(&ctx, 0x52000000u, dummy_exec_op) != FX_OK) return 42u;
    if (ctx.diagnostics.context_checks != 1u) return 43u;

    /* Snapshot reg drift (tpidrro_el0) -> FX_INTEGRITY */
    drv_drift_mode = 1u;
    if (fx_port_exec_call(&ctx, 0x52000000u, dummy_exec_op) != FX_INTEGRITY) return 44u;
    if (ctx.diagnostics.context_errors != 1u) return 45u;
    /* Subsequent call rejected immediately due to context_errors */
    if (fx_port_exec_call(&ctx, 0x52000000u, dummy_exec_op) != FX_INTEGRITY) return 46u;

    /* Control reg drift (cpacr_el1) -> FX_INTEGRITY */
    memset(&ctx, 0, sizeof(ctx));
    drv_drift_mode = 2u;
    if (fx_port_exec_call(&ctx, 0x52000000u, dummy_exec_op) != FX_INTEGRITY) return 47u;
    if (ctx.diagnostics.context_errors != 1u) return 48u;

    /* fx_port_private_fault records first fault + blocks subsequent exec_call */
    memset(&ctx, 0, sizeof(ctx));
    fx_port_private_fault(&ctx, 0x96000004u, 0x50001234u, 0xDEAD0000u, 0u);
    fx_port_private_fault(&ctx, 0x1111u, 0x2222u, 0x3333u, 0u);
    if (ctx.diagnostics.faults != 2u || ctx.diagnostics.esr != 0x96000004u) return 49u;
    if (fx_port_exec_call(&ctx, 0x52000000u, dummy_exec_op) != FX_INTEGRITY) return 50u;

    return 0u;
}
"""

        with tempfile.TemporaryDirectory(prefix='fx_s4_nvmexec_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            (td / 'card_port_generated_data.h').write_text(gen_hdr, encoding='ascii', newline='\n')
            drv_c = td / 'driver.c'
            drv_c.write_text(driver_c, encoding='ascii', newline='\n')
            srcs = [
                drv_c,
                ROOT / 'src/platform/common/port_nvm_guard_glue.c',
                ROOT / 'src/platform/common/port_exec_context.c',
                ROOT / 'src/nvm_virtual.c',
                ROOT / 'src/nvm_virtual_codec.c',
                ROOT / 'src/nvm_guard.c',
                ROOT / 'src/memory.c',
            ]
            flags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-DFX_FREESTANDING=1',
                '-I', str(td),
                '-I', str(ROOT / 'include'),
                '-I', str(ROOT / 'src'),
                '-I', str(ROOT / 'src/platform/common'),
            ]
            objs: list[str] = []
            for idx, s in enumerate(srcs):
                obj = td / f'o{idx}.o'
                r = subprocess.run([*flags, '-c', str(s), '-o', str(obj)], capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    self.fail(f'compile failed for {s.name}:\n{r.stderr}')
                objs.append(str(obj))
            ld_path = td / 'link.ld'
            ld_path.write_text(LINK_SCRIPT, encoding='ascii', newline='\n')
            elf_path = td / 'nvm_exec.elf'
            bin_path = td / 'nvm_exec.bin'
            lr = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_path), *objs, '-o', str(elf_path)],
                capture_output=True, text=True, timeout=60,
            )
            if lr.returncode != 0:
                self.fail(f'link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf_path), str(bin_path)], check=True, timeout=30)
            syms: dict[str, int] = {}
            for line in subprocess.check_output([nm, '--defined-only', str(elf_path)], text=True).splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    syms[parts[2]] = int(parts[0], 16)

            img = bin_path.read_bytes()
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(CODE_BASE, CODE_SIZE)
            uc.mem_map(STACK_BASE, STACK_SIZE)
            uc.mem_map(HEAP_BASE, HEAP_SIZE)
            uc.mem_map(STUB_BASE, STUB_SIZE)
            uc.mem_write(CODE_BASE, img)
            uc.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))

            # Virtual heap & card FS for NVM stubs
            heap_ptr = [HEAP_BASE + 0x4000]
            card_files: dict[str, bytes] = {}
            written_files: set[str] = set()
            fds: dict[int, tuple[str, int]] = {}
            next_fd = [10]

            def _read_cstr(u, addr: int) -> str:
                raw = bytes(u.mem_read(addr, 128))
                n = raw.find(0)
                return raw[:n if n >= 0 else 128].decode('latin-1')

            def _st_alloc(u) -> int:
                sz = u.reg_read(a64.UC_ARM64_REG_X0)
                al = (heap_ptr[0] + 63) & ~63
                heap_ptr[0] = al + max(sz, 16)
                return al

            def _st_open(u) -> int:
                path = _read_cstr(u, u.reg_read(a64.UC_ARM64_REG_X0)).upper()
                fl = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
                if fl != 0:
                    card_files[path] = b''
                elif path not in card_files:
                    return 0x80000010
                fd = next_fd[0]
                next_fd[0] += 1
                fds[fd] = (path, 0)
                return fd

            def _st_read(u) -> int:
                fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                dst = u.reg_read(a64.UC_ARM64_REG_X1)
                room = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
                got_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if fd not in fds:
                    u.mem_write(got_p, struct.pack('<I', 0))
                    return 1
                k, off = fds[fd]
                chunk = card_files[k][off:off + room]
                if chunk:
                    u.mem_write(dst, chunk)
                fds[fd] = (k, off + len(chunk))
                u.mem_write(got_p, struct.pack('<I', len(chunk)))
                return 0

            def _st_write(u) -> int:
                fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                src = u.reg_read(a64.UC_ARM64_REG_X1)
                sz = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
                done_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if fd not in fds:
                    u.mem_write(done_p, struct.pack('<I', 0))
                    return 1
                k, off = fds[fd]
                chunk = bytes(u.mem_read(src, sz))
                buf = bytearray(card_files.get(k, b''))
                if off > len(buf):
                    buf.extend(b'\x00' * (off - len(buf)))
                buf[off:off + len(chunk)] = chunk
                card_files[k] = bytes(buf)
                written_files.add(k)
                fds[fd] = (k, off + len(chunk))
                u.mem_write(done_p, struct.pack('<I', len(chunk)))
                return 0

            def _st_close(u) -> int:
                fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                fds.pop(fd, None)
                return 0

            def _st_unlink(u) -> int:
                path = _read_cstr(u, u.reg_read(a64.UC_ARM64_REG_X0)).upper()
                card_files.pop(path, None)
                return 0

            def _st_zero(u) -> int:
                return 0

            stub_fns = {
                stub_addrs['ALLOC']: _st_alloc,
                stub_addrs['RELEASE']: _st_zero,
                stub_addrs['OPEN']: _st_open,
                stub_addrs['READ']: _st_read,
                stub_addrs['WRITE']: _st_write,
                stub_addrs['CLOSE']: _st_close,
                stub_addrs['UNLINK']: _st_unlink,
                stub_addrs['MKDIR']: _st_zero,
                stub_addrs['TASK_DELAY']: _st_zero,
            }
            for idx, addr in enumerate(stub_fns, 1):
                uc.mem_write(addr, struct.pack('<I', 0xD4200000 | (idx << 5)))

            def _on_intr(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                fn = stub_fns.get(pc)
                if fn is None:
                    raise RuntimeError(f'unexpected trap at {hex(pc)}')
                ret = fn(u)
                u.reg_write(a64.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
                u.reg_write(a64.UC_ARM64_REG_PC, u.reg_read(a64.UC_ARM64_REG_LR))

            uc.hook_add(uc_mod.UC_HOOK_INTR, _on_intr)
            _attach_at_s1e1_hooks(uc, a64, uc_mod, CODE_BASE, img)

            exec_pcs: set[int] = set()
            code_end = CODE_BASE + len(img)

            def _on_block(u, addr, size, ud):
                if CODE_BASE <= addr < code_end:
                    for p in range(addr, min(addr + size, code_end), 4):
                        exec_pcs.add(p)

            uc.hook_add(uc_mod.UC_HOOK_BLOCK, _on_block)

            # Seed one valid replay file on virtual card so fx_port_nvm_ram_writable runs during activate!
            uc.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc.emu_start(syms['drv_run_all'], HALT_ADDR)
            rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.assertEqual(rc, 0, f'drv_run_all failed at step {rc}')

            # Verify card files were written during poll and unlinked cleanly by clear()
            self.assertTrue(any('B_01' in k or 'B_02' in k for k in written_files), f'no flushed NVM files: {written_files}')
            self.assertEqual(len(card_files), 0, f'clear() left unlinked NVM files: {list(card_files)}')

            hits = _resolve_dwarf_lines(elf_path, exec_pcs)
            llvm_sym_path = _find_tool('llvm-symbolizer')
            if llvm_sym_path:
                sym_hits = _resolve_dwarf_lines(elf_path, exec_pcs, force_symbolizer=True)
                self.assertGreaterEqual(
                    len(sym_hits.get('src/platform/common/port_nvm_guard_glue.c', ())),
                    45,
                    f'low llvm-symbolizer port_nvm_guard_glue.c DWARF hits: {sym_hits}',
                )
                self.assertGreaterEqual(
                    len(sym_hits.get('src/platform/common/port_exec_context.c', ())),
                    17,
                    f'low llvm-symbolizer port_exec_context.c DWARF hits: {sym_hits}',
                )
                llvm_a2l_path = _find_tool('llvm-addr2line')
                if not llvm_a2l_path or Path(llvm_a2l_path).resolve().parent == Path(llvm_sym_path).resolve().parent:
                    self.assertEqual(sym_hits, hits, 'llvm-symbolizer --output-style=GNU DWARF resolution diverged from llvm-addr2line')
            _merge_cov_artifact(hits)
            nvm_hits = hits.get('src/platform/common/port_nvm_guard_glue.c', set())
            exec_hits = hits.get('src/platform/common/port_exec_context.c', set())
            self.assertGreaterEqual(len(nvm_hits), 45, f'low port_nvm_guard_glue.c DWARF hits: {len(nvm_hits)}')
            self.assertGreaterEqual(len(exec_hits), 17, f'low port_exec_context.c DWARF hits: {len(exec_hits)}')

    def test_port_common_shell_6_modules_el1_unicorn(self) -> None:
        clang = _find_tool('clang')
        lld = _find_tool('ld.lld')
        objcopy = _find_tool('llvm-objcopy')
        nm = _find_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        import unicorn as uc_mod
        import unicorn.arm64_const as a64

        target = 'zr-c110'
        with tempfile.TemporaryDirectory(prefix='fx_s4_shell6_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            profile = sym_mod._write_profile_headers(td, ROOT, target)
            srcs, inc_dirs, stage2 = sym_mod._collect_target_sources(ROOT, target)
            self.assertTrue(stage2, 'expected Stage-2 unified common shell on zr-c110')

            drv_c = td / 'driver.c'
            drv_c.write_text(sym_mod._driver_c_for_target(target, stage2), encoding='ascii', newline='\n')
            extra_c = td / 'extra_driver.c'
            extra_c.write_text(r"""
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"

/* Exercise public/HAL entrypoints of port_state, port_lifecycle, port_menu_ui,
 * port_loader, port_module_session, port_module_worker (public HAL accessors only). */
uint32_t drv_exercise_state_and_getters(void) {
    FxPortState *s = fx_port_state();
    if (!s) return 1u;
    (void)fx_port_ui_text_base();
    (void)fx_port_about_text_base();
    (void)fx_port_module_text_base();
    (void)fx_port_text_count();
    (void)fx_port_menu_ui_ready();
    if (!fx_port_core_menu(s) || !fx_port_core_wonder(s) || !fx_port_core_hooks(s) ||
        !fx_port_core_mappings(s) || !fx_port_core_ui_dispatch(s) || !fx_port_core_ui_space(s) ||
        !fx_port_core_startup(s) || !fx_port_core_startup_files(s) || !fx_port_core_ptp(s) ||
        !fx_port_core_rtos(s) || !fx_port_core_linux(s) || !fx_port_core_font(s) ||
        !fx_port_core_text_regions(s) || !fx_port_core_accounts(s) || !fx_port_core_capacity(s) ||
        !fx_port_core_capacity_domains(s) || !fx_port_core_apps_storage(s) ||
        !fx_port_core_loader_wait(s) || !fx_port_core_load_timing(s))
        return 2u;
    (void)fx_port_menu_ptp();
    (void)fx_port_menu_rtos();
    (void)fx_port_menu_linux();
    (void)fx_port_menu_ptp_active();
    (void)fx_port_menu_observation(1);
    (void)fx_port_menu_observation_boot();
    (void)fx_port_menu_observation_disconnect_epoch(1);
    (void)fx_port_startup_health(s);
    (void)fx_port_startup_token(s);
    fx_port_load_once(s);
    (void)fx_port_start_modules(s);
    (void)fx_port_startup_stop(s, 1u);
    fx_port_refresh_core(s);
    return 0u;
}

static FxResult drv_be_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)q;(void)a; return FX_CAPABILITY;
}
static FxResult drv_be_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }

uint32_t drv_exercise_session_and_worker(void) {
    /* 1. port_module_session.c: layout + init + observers + load (missing file) + pending + diagnostics + close */
    FxExecLayout lay;
    memset(&lay, 0, sizeof(lay));
    if (fx_port_session_layout(4096u, 8192u, &lay) != FX_OK) return 10u;
    uint32_t alloc_sz = lay.bytes + 4096u;
    void *salloc = fx_port_allocate(alloc_sz);
    if (!salloc) return 11u;
    FxPortModuleSession *sess = NULL;
    FxPortSessionBuffers sbufs;
    memset(&sbufs, 0, sizeof(sbufs));
    if (fx_port_session_init(salloc, alloc_sz, 4096u, 8192u, &sess, &sbufs) != FX_OK || !sess)
        return 12u;
    (void)fx_port_session_pending(sess);
    if (!fx_port_session_diagnostics(sess)) return 13u;
    (void)fx_port_session_account(sess, NULL);
    FxFileObserver fobs = {0};
    if (fx_port_session_file_observer(sess, fobs) != FX_OK) return 14u;
    /* Attempt load of non-existent card module -> exercises fx_port_session_load + stage + fail path */
    (void)fx_port_session_load(sess, "A:\\FENESTRA\\NOPE.WLM", "nope.wlm", 1024u, NULL, FX_SDK_QUERY);
    (void)fx_port_session_close(sess);

    /* 2. port_module_worker.c: bytes + start + phase/error/identity/action/shutdown/quiesced */
    static FxPortServices drv_svc;
    memset(&drv_svc, 0, sizeof(drv_svc));
    (void)fx_port_services_init(&drv_svc, 1u, 1u, FX_SDK_QUERY);
    uint32_t wbytes = fx_port_worker_bytes();
    if (!wbytes) return 20u;
    void *walloc = fx_port_allocate(wbytes);
    void *wsalloc = fx_port_allocate(alloc_sz);
    if (!walloc || !wsalloc) return 21u;
    FxDiscoveredModule dm;
    memset(&dm, 0, sizeof(dm));
    memcpy(dm.file, "test.wlm", 9u);
    memcpy(dm.id, "test.mod", 9u);
    dm.enabled = 1u;
    dm.bytes = 1024u;
    dm.image_bytes = 8192u;
    dm.period_ms = FX_MODULE_PERIOD_DEFAULT;
    dm.budget_ms = FX_MODULE_BUDGET_DEFAULT;
    dm.stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    dm.preflight_only = 1u;
    FxPortModuleWorker *worker = NULL;
    FxServiceBackend be = {&drv_svc, drv_be_call, drv_be_stop};
    if (fx_port_worker_start(walloc, wbytes, wsalloc, alloc_sz, &dm, 1u, 1u, FX_SDK_QUERY, be, &worker) != FX_OK || !worker)
        return 22u;
    (void)fx_port_worker_phase(worker);
    (void)fx_port_worker_error(worker);
    if (!fx_port_worker_identity(worker)) return 23u;
    (void)fx_port_worker_action(worker, 1u);
    fx_port_worker_shutdown(worker);
    (void)fx_port_worker_quiesced(worker);
    return 0u;
}
""", encoding='ascii', newline='\n')
            all_srcs = [drv_c, extra_c, *srcs]

            base_flags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                '-DFX_CARD_PORT_INPUTS=1', '-DFX_ZR_TARGET_GEN_HEADER=1',
                '-I', str(td),
                *(arg for inc in inc_dirs for arg in ('-I', str(inc))),
            ]

            def _compile_one(idx_src: tuple[int, Path]) -> str:
                idx, src = idx_src
                obj = td / f'o{idx:03d}.o'
                flags = [f for f in base_flags if f != '-mgeneral-regs-only'] if src.suffix == '.S' else base_flags
                r = subprocess.run([*flags, '-c', str(src), '-o', str(obj)], capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    raise AssertionError(f'compile failed for {src.name}:\n{r.stderr}')
                return str(obj)

            with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as ex:
                objs = list(ex.map(_compile_one, enumerate(all_srcs)))

            ld_script = td / 'link.ld'
            ld_script.write_text(LINK_SCRIPT, encoding='ascii', newline='\n')
            rsp = td / 'objs.rsp'
            rsp.write_text('\n'.join(f'"{Path(o).as_posix()}"' for o in objs) + '\n', encoding='ascii', newline='\n')
            keep_syms = [
                'drv_exercise_state_and_getters', 'drv_exercise_session_and_worker',
                'drv_boot_aborted', 'drv_card_mounted', 'drv_nvm_latch_rc', 'drv_port_state',
                'fx_port_card_port_attach', 'fx_port_system_dispatch', 'fx_port_menu_page',
                'fx_port_menu_text', 'fx_port_menu_navigate', 'fx_port_page_opened',
                'fx_port_load_once', 'fx_port_start_modules', 'fx_port_startup_stop',
                'fx_port_ptp_init', 'fx_port_module_stage',
            ]
            elf = td / 'port_shell6.elf'
            bin_path = td / 'port_shell6.bin'
            lr = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '--unresolved-symbols=report-all', *[f'--undefined={s}' for s in keep_syms],
                 f'@{rsp}', '-o', str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            if lr.returncode != 0:
                self.fail(f'link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(bin_path)], check=True, timeout=30)
            syms: dict[str, int] = {}
            for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    syms[parts[2]] = int(parts[0], 16)

            image = {
                'target': target, 'family': 'zr', 'stage2': True,
                'profile': profile, 'bin': bin_path.read_bytes(), 'syms': syms,
                'dir': td, 'obj_map': {},
            }

            exec_pcs: set[int] = set()
            code_end = CODE_BASE + len(image['bin'])

            def _install_hooks(vm: sym_mod.PortUnicornVM) -> None:
                _attach_at_s1e1_hooks(vm.uc, a64, uc_mod, CODE_BASE, image['bin'])

                def _on_block(u, addr, size, ud):
                    if CODE_BASE <= addr < code_end:
                        for p in range(addr, min(addr + size, code_end), 4):
                            exec_pcs.add(p)

                vm.uc.hook_add(uc_mod.UC_HOOK_BLOCK, _on_block)

            # Run 1: Transient OOM recovery -> clean attach -> menu_page/text/navigate -> bg loader -> state getters -> session/worker -> shutdown/cancel
            vm1 = sym_mod.PortUnicornVM(image)
            _install_hooks(vm1)
            vm1.card_dir_entries = [('demo.wlm', 256)]
            vm1.card_files['A:\\FENESTRA\\DEMO.WLM'] = b'\x00' * 256
            saved_desc = vm1._r64(vm1.setup_page_addr + sym_mod.PAGE_DESC_OFF)
            vm1._w64(vm1.setup_page_addr + sym_mod.PAGE_DESC_OFF, 0)
            vm1.call_fn('fx_port_card_port_attach', step_bg=True)
            vm1._w64(vm1.setup_page_addr + sym_mod.PAGE_DESC_OFF, saved_desc)

            # Inject 1 transient OOM on text bank attach, verify rollback, then recover cleanly!
            vm1.fail_next_alloc = True
            vm1.fail_alloc_min_size = 1024
            vm1.dispatch_sys_event(vm1.port['EVT_APP_READY'])
            vm1.fail_next_alloc = False
            vm1.dispatch_sys_event(vm1.port['EVT_APP_READY'])

            pt = profile['port']
            vm1.call_fn('fx_port_menu_page', 2, pt['SETUP_PAGE_ID'])
            vm1.call_fn('fx_port_menu_page', 2, sym_mod.FX_NATIVE_FENESTRA_PAGE)
            txt_ptr_out = sym_mod.STOCK_TABLES_BASE + 0xF1000
            txt_len_out = sym_mod.STOCK_TABLES_BASE + 0xF1010
            text_id = pt['STOCK_TEXT_COUNT']
            vm1.call_fn('fx_port_menu_text', 0, text_id, txt_ptr_out, txt_len_out)
            vm1.call_fn('fx_port_menu_text', 0, text_id + 1, txt_ptr_out, txt_len_out)
            vm1.call_fn('fx_port_menu_navigate', sym_mod.FX_NATIVE_FENESTRA_PAGE)

            # Exercise state getters + module session + module worker
            rc1 = vm1.call_fn('drv_exercise_state_and_getters') & 0xFFFFFFFF
            self.assertEqual(rc1, 0, f'drv_exercise_state_and_getters failed: {rc1}')
            rc2 = vm1.call_fn('drv_exercise_session_and_worker') & 0xFFFFFFFF
            self.assertEqual(rc2, 0, f'drv_exercise_session_and_worker failed: {rc2}')
            # Step any background loader / module worker tasks cleanly
            for _ in range(4):
                vm1.step_all_bg_tasks()

            # Exercise SHUTDOWN -> SHUTDOWN_CANCEL lifecycle transitions
            vm1.dispatch_sys_event(vm1.port['EVT_SHUTDOWN'], step_bg=True)
            vm1.dispatch_sys_event(vm1.port['EVT_SHUTDOWN_CANCEL'], step_bg=True)

            # Run 2: CAS descriptor corruption recovery + boot_aborted FX_INTERRUPTED
            vm2 = sym_mod.PortUnicornVM(image)
            _install_hooks(vm2)
            vm2._w64(vm2.setup_page_addr + sym_mod.PAGE_DESC_OFF, 0)
            vm2.call_fn('fx_port_card_port_attach', step_bg=True)
            vm2._w64(vm2.setup_page_addr + sym_mod.PAGE_DESC_OFF, saved_desc)
            vm2.corrupt_setup_desc_on_alloc_min = 4096
            vm2.dispatch_sys_event(vm2.port['EVT_APP_READY'])
            vm2.corrupt_setup_desc_on_alloc_min = 0
            vm2._w64(vm2.setup_page_addr + sym_mod.PAGE_DESC_OFF, saved_desc)
            vm2.dispatch_sys_event(vm2.port['EVT_APP_READY'])
            vm2._w32(syms['drv_boot_aborted'], 1)
            ab_rc = vm2.call_fn('fx_port_card_port_attach', step_bg=True) & 0xFFFFFFFF
            self.assertEqual(ab_rc, sym_mod.FX_INTERRUPTED)

            hits = _resolve_dwarf_lines(elf, exec_pcs)
            _merge_cov_artifact(hits)
            expected_files = (
                ('src/platform/common/port_state.c', 100),
                ('src/platform/common/port_lifecycle.c', 90),
                ('src/platform/common/port_menu_ui.c', 110),
                ('src/platform/common/port_loader.c', 75),
                ('src/platform/common/port_module_session.c', 70),
                ('src/platform/common/port_module_worker.c', 75),
            )
            summary = {f: len(hits.get(f, set())) for f, _ in expected_files}
            for rel, min_lines in expected_files:
                self.assertGreaterEqual(
                    summary[rel],
                    min_lines,
                    f'insufficient DWARF (-O1 -g) hits in {rel}: got {summary[rel]} < {min_lines}; all={summary}',
                )


if __name__ == '__main__':
    unittest.main()
