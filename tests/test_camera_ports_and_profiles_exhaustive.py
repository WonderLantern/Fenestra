"""Exhaustive Tier-2 AArch64 EL1 Unicorn Suite for All 12 Thin Camera-Port Files & Core Port Runtime.

Compiles unmodified C11 translation units for all three camera families under
FxCorePort v4:
  - Nikon ZR (`zr_c110`: `hal_profile.c`, `rtos.c`, `display_profile.c`, `ui_dispatch_profile.c`)
  - Nikon Z9 (`z9_c532`: `hal_profile.c`, `rtos.c`, `display_profile.c`, `ui_dispatch_profile.c`)
  - Nikon Z6III (`z63_c201`: `hal_profile.c`, `rtos.c`, `display_profile.c`, `ui_dispatch_profile.c`)
  - `src/native_hook_pages.c` (W^X multi-root hook-page encoding & rollback)
  - Core-owned `src/platform/common/port_*.c` EL1 runtime modules (`port_exec_context.c`,
    `port_nvm_guard_glue.c`, `port_state.c`, `port_menu_ui.c`, `port_loader.c`,
    `port_lifecycle.c`, `port_module_session.c`, `port_module_worker.c`)

with `clang --target=aarch64-none-elf -Wall -Wextra -Werror` and executes them
in Unicorn ARM64 EL1, verifying:
  1. Pure `.rodata` const-profile retention & `FxPortServicesV4` / `FxPortBoardProfile` /
     `FxPortAboutInfo` / `FxPortObservationProfile` / `FX_PTP_CAPABILITIES == 511u`
     contracts across ZR, Z9, and Z6III (plus standalone embedded export wrappers,
     RTOS MMU query/protect paths, ZR `locale_index_addr < stock_language_count`,
     and Z6III `fx_z63_current_page` bounded 16-hop traversal & `enable_target`).
  2. `src/native_hook_pages.c` W^X multi-root encoding, cache-failure rollback,
     and second-protect rollback.
  3. Core `port_exec_context.c` (clean + drifted `tpidrro_el0` / `cpacr_el1`),
     `port_nvm_guard_glue.c` (`FxPortNvmSpec` live replay via `fx_port_nvm_ram_writable`),
     and full `PortUnicornVM` EL1 closure across `port_state`, `port_lifecycle`,
     `port_menu_ui`, `port_loader`, `port_module_session`, `port_module_worker`
     with real SHA-256-verified `.wlm` service and resident packages.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re as _re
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
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))

from _native_runner import default_tmp_root
import test_r544_stage2_port_symmetry as sym_mod
import test_stage4_port_common_el1_unicorn as s4_mod

TMP_ROOT = default_tmp_root()

CODE_BASE = 0x50000000
CODE_SIZE = 0x00400000
HALT_ADDR = 0x503FF000
STACK_BASE = 0x51000000
STACK_SIZE = 0x00100000
HEAP_BASE = 0x52000000
HEAP_SIZE = 0x01000000

BASE_LINK_SCRIPT = """SECTIONS {
  . = 0x50000000;
  __fx_core_code_begin = .;
  .text : { *(.text .text.*) }
  .rodata : { *(.rodata .rodata.*) }
  __fx_core_code_end = .;
  . = ALIGN(4096);
  .data : { *(.data .data.*) }
  . = ALIGN(4096);
  .bss : { __bss_start = .; *(.bss .bss.* COMMON) __bss_end = .; }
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


def _require_a64_unicorn(tc: unittest.TestCase):
    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    objcopy = _find_tool('llvm-objcopy')
    nm = _find_tool('llvm-nm')
    if not all((clang, lld, objcopy, nm)):
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('LLVM AArch64 toolchain (clang, ld.lld, llvm-objcopy, llvm-nm) missing')
        tc.skipTest('LLVM AArch64 toolchain missing')
    try:
        import unicorn as uc_mod  # type: ignore
        import unicorn.arm64_const as a64  # type: ignore
    except ImportError:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
            tc.fail('unicorn Python package missing')
        tc.skipTest('unicorn Python package missing')
    return clang, lld, objcopy, nm, uc_mod, a64


_REPO_HDR_DIGEST: bytes | None = None


def _repo_headers_digest() -> bytes:
    global _REPO_HDR_DIGEST
    if _REPO_HDR_DIGEST is not None:
        return _REPO_HDR_DIGEST
    h = hashlib.sha256()
    for sub in ('include', 'src'):
        base = ROOT / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob('*')):
            if p.is_file() and p.suffix in ('.h', '.inc'):
                h.update(p.relative_to(ROOT).as_posix().encode('utf-8'))
                h.update(b'\0')
                h.update(p.read_bytes())
                h.update(b'\0')
    _REPO_HDR_DIGEST = h.digest()
    return _REPO_HDR_DIGEST


def _dir_headers_digest(dirs: list[Path]) -> bytes:
    h = hashlib.sha256()
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.glob('*')):
            if p.is_file() and p.suffix in ('.h', '.inc'):
                h.update(p.name.encode('utf-8'))
                h.update(b'\0')
                h.update(p.read_bytes())
                h.update(b'\0')
    return h.digest()


def _compile_a64_objects(
    clang: str,
    td: Path,
    sources: list[Path],
    cflags: list[str],
) -> list[str]:
    cache_env = os.environ.get('FENESTRA_A64_OBJ_CACHE', '').strip()
    cache_dir = Path(cache_env) if cache_env else None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
    root_s = str(ROOT)
    td_s = str(td)
    norm_flags = [
        f.replace(td_s, '<TD>').replace(root_s, '<ROOT>')
        for f in cflags
    ]
    flags_key = (
        '\0'.join(norm_flags).encode('utf-8')
        + b'\0HDR\0'
        + _repo_headers_digest()
        + _dir_headers_digest([td])
    )

    def _one(idx_src: tuple[int, Path]) -> str:
        idx, src = idx_src
        out_o = td / f'obj_{idx:03d}.o'
        use_flags = [f for f in cflags if f != '-mgeneral-regs-only'] if src.suffix == '.S' else cflags
        if cache_dir is not None and src.is_relative_to(ROOT):
            h = hashlib.sha256(flags_key)
            h.update(src.relative_to(ROOT).as_posix().encode('utf-8'))
            h.update(b'\0')
            h.update(src.read_bytes())
            cached_o = cache_dir / f'{h.hexdigest()[:32]}.o'
            if cached_o.is_file():
                shutil.copy2(cached_o, out_o)
                return str(out_o)
            r = subprocess.run([clang, *use_flags, '-c', str(src), '-o', str(out_o)],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise AssertionError(f'AArch64 compile failed for {src}:\n{r.stderr}')
            if out_o.is_file():
                tmp_c = cache_dir / f'.tmp_{os.getpid()}_{idx}_{h.hexdigest()[:16]}.o'
                shutil.copy2(out_o, tmp_c)
                try:
                    os.replace(tmp_c, cached_o)
                except OSError:
                    tmp_c.unlink(missing_ok=True)
            return str(out_o)

        r = subprocess.run([clang, *use_flags, '-c', str(src), '-o', str(out_o)],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError(f'AArch64 compile failed for {src}:\n{r.stderr}')
        return str(out_o)

    with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as pool:
        return list(pool.map(_one, enumerate(sources)))


def _link_and_extract(
    lld: str,
    objcopy: str,
    nm: str,
    td: Path,
    name: str,
    objs: list[str],
    keep_syms: list[str],
    ld_text: str = BASE_LINK_SCRIPT,
) -> tuple[Path, bytes, dict[str, int]]:
    ld_p = td / f'{name}.ld'
    ld_p.write_text(ld_text, encoding='utf-8', newline='\n')
    rsp_p = td / f'{name}.rsp'
    rsp_p.write_text('\n'.join(f'"{Path(o).as_posix()}"' for o in objs) + '\n', encoding='utf-8', newline='\n')
    elf_p = td / f'{name}.elf'
    bin_p = td / f'{name}.bin'
    lr = subprocess.run(
        [
            lld, '-m', 'aarch64elf', '-T', str(ld_p), '--gc-sections',
            '--unresolved-symbols=report-all',
            *(f'--undefined={s}' for s in keep_syms),
            f'@{rsp_p}', '-o', str(elf_p),
        ],
        capture_output=True, text=True, timeout=60,
    )
    if lr.returncode != 0:
        raise AssertionError(f'{name} link failed:\n{lr.stderr}')
    subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)], check=True, timeout=30)
    syms: dict[str, int] = {}
    for ln in subprocess.check_output([nm, '--defined-only', str(elf_p)], text=True).splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return elf_p, bin_p.read_bytes(), syms


def _map_page_if_needed(uc, mapped_pages: set[int], addr: int, count_pages: int = 1) -> None:
    base = addr & ~0xFFF
    for i in range(count_pages):
        pg = base + i * 0x1000
        if pg not in mapped_pages:
            mapped_pages.add(pg)
            uc.mem_map(pg, 0x1000)


class CameraPortsAndProfilesExhaustiveTests(unittest.TestCase):
    def test_01_all_three_camera_families_thin_port_v4_profiles_and_native_hook_pages_el1_unicorn(self) -> None:
        clang, lld, objcopy, nm, uc_mod, a64 = _require_a64_unicorn(self)

        # 1A: Nikon ZR (zr_c110: hal_profile.c, rtos.c, display_profile.c, ui_dispatch_profile.c)
        with tempfile.TemporaryDirectory(prefix='fx_cam_zr_v4_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            sym_mod._write_profile_headers(td, ROOT, 'zr-c110')
            drv_zr = td / 'zr_driver.c'
            drv_zr.write_text(r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include "zr_target_addrs.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_core_runtime.h"
#include "fenestra_memory.h"

extern const FxNativeDisplayProfile fx_native_display_profile;
extern const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile;
extern const FxNativeRtosProfile fx_native_rtos_profile;
const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};
static FxNorCpuNativeState g_nor_cpu_st;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu_st; }

static FxNativePage g_zr_page;
static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;

void *stub_zr_gui_page(void) { return &g_zr_page; }
int32_t stub_zr_spin_try(void *c) { (void)c; return 1; }
int32_t stub_zr_spin_unlock(void *c) { (void)c; return 0; }
int32_t stub_zr_ctx_attr(void *c, uint64_t va, uint32_t *a, int32_t l) {
    (void)c;(void)va;(void)l; if (a) *a = 0x6u; return 0;
}
int32_t stub_zr_ctx_prot(void *c, uint64_t va, uint64_t b, uint32_t a, uint32_t f, int32_t l) {
    (void)c;(void)va;(void)b;(void)a;(void)f;(void)l; return 0;
}

FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
int fx_port_menu_ptp_active(void) { return 1; }
void fx_port_ptp_disconnect(void) {}
void fx_port_font_enter(const void *r) { (void)r; }
uint32_t fx_port_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)e; (void)l; if (d) { d[0] = 0; d[1] = 0; } return 0u;
}
void fx_port_font_leave(void) {}
uint64_t fx_port_system_dispatch(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
FxNativePage *fx_port_menu_page(uint32_t g, uint32_t id) { (void)g;(void)id; return &g_zr_page; }
void fx_port_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { (void)l;(void)id;*t=0;*b=0; }
uint64_t fx_port_menu_navigate(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op) { (void)op; return 0; }
void fx_port_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_port_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

uint64_t fx_c110_system_original(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
uint64_t fx_c110_navigate_original(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_c110_ptp_original_lookup(uint32_t op) { (void)op; return 0; }
void fx_c110_ptp_original_session(uint32_t s) { (void)s; }
uint32_t fx_c110_ptp_original_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

extern uint64_t fx_c110_system_dispatch(void *, uint32_t);
extern FxNativePage *fx_c110_menu_page(uint32_t, uint32_t);
extern void fx_c110_menu_text(int32_t, int32_t, const uint16_t **, uint32_t *);
extern uint64_t fx_c110_menu_navigate(uint32_t);
extern void fx_c110_font_enter(const void *);
extern uint32_t fx_c110_font_line_metrics(uintptr_t, uintptr_t, int32_t[2]);
extern void fx_c110_font_leave(void);
extern const FxNativePtpDescriptor *fx_c110_ptp_lookup(uint32_t);
extern void fx_c110_ptp_session(uint32_t);
extern uint32_t fx_c110_ptp_operations(uint8_t *, uint32_t, const uint8_t *);
extern FxPtp *fx_c110_menu_ptp(void);
extern FxRtos *fx_c110_menu_rtos(void);
extern FxLinuxBridge *fx_c110_menu_linux(void);
extern int fx_c110_menu_ptp_active(void);

uint32_t drv_run_zr_all(void) {
    if (!fx_native_display_profile.native_global_surface ||
        fx_native_ui_dispatch_profile.current_page == 0u)
        return 1u;
    if (fx_port_services.abi != FX_PORT_SERVICES_ABI ||
        fx_port_services.bytes != sizeof(FxPortServicesV4))
        return 2u;
    const FxPortHal *hal = fx_port_services.hal;
    const FxPortBoardProfile *board = fx_port_services.board;
    const FxPortObservationProfile *obs = fx_port_services.observation;
    if (!hal || !board || !obs) return 3u;
    if (hal->menu.state_magic != UINT32_C(0x46584331)) return 4u;
    if (hal->comm.ptp_capabilities != FX_PTP_CAPABILITIES) return 5u;
    if (hal->ui.current_page() != &g_zr_page) return 6u;
    if (!board->locale_index_addr || !board->stock_language_count) return 7u;
    if (board->about.easter_egg != 0) return 8u; /* default Port easter egg MUST be NULL */
    if (obs->segment_count != FX_OBS_SEGMENTS || !obs->segments) return 9u;
    /* Exercise all 14 standalone embedded target exports */
    (void)fx_c110_system_dispatch(0, 0u);
    if (fx_c110_menu_page(2u, 1u) != &g_zr_page) return 10u;
    const uint16_t *t = 0; uint32_t b = 0u; int32_t d[2] = {0, 0};
    fx_c110_menu_text(0, 0, &t, &b);
    (void)fx_c110_menu_navigate(1u);
    fx_c110_font_enter(0);
    (void)fx_c110_font_line_metrics(0u, 0u, d);
    fx_c110_font_leave();
    (void)fx_c110_ptp_lookup(1u);
    fx_c110_ptp_session(1u);
    (void)fx_c110_ptp_operations(0, 0u, 0);
    (void)fx_c110_menu_ptp();
    (void)fx_c110_menu_rtos();
    (void)fx_c110_menu_linux();
    (void)fx_c110_menu_ptp_active();

    /* Exercise zr_c110/rtos.c MMU wrappers */
    FxNativeMmuContext *ctx = (FxNativeMmuContext *)(uintptr_t)FX_ZR_U64(FX_ZR_MMU_CTX);
    memset(ctx, 0, sizeof(*ctx));
    ctx->root = UINT64_C(0x52800000);
    uint32_t attr = 0u;
    if (fx_native_rtos_profile.mmu_attributes(0x50000000u, &attr) != 0 || attr != 0x6u) return 11u;
    if (fx_native_rtos_profile.mmu_protect(0x50000000u, 4096u, 0x6u) != 0) return 12u;
    return 0u;
}
''', encoding='utf-8', newline='\n')

            zr_dir = ROOT / 'src' / 'platform' / 'zr_c110'
            zr_objs = _compile_a64_objects(
                clang, td,
                [
                    drv_zr,
                    zr_dir / 'hal_profile.c',
                    zr_dir / 'rtos.c',
                    zr_dir / 'display_profile.c',
                    zr_dir / 'ui_dispatch_profile.c',
                    ROOT / 'src' / 'native_nor_cpu.c',
                    ROOT / 'src' / 'native_mmu_engine.c',
                    ROOT / 'src' / 'mmu_geometry.c',
                    ROOT / 'src' / 'memory.c',
                ],
                [
                    '--target=aarch64-none-elf', '-std=c11', '-O1',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-ffunction-sections', '-fdata-sections',
                    '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_ZR_TARGET_GEN_HEADER=1',
                    '-I', str(td), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'), '-I', str(zr_dir),
                ],
            )
            _, img_zr, syms_zr = _link_and_extract(
                lld, objcopy, nm, td, 'zr_v4', zr_objs,
                [
                    'drv_run_zr_all', 'fx_port_services', 'fx_native_display_profile',
                    'fx_native_ui_dispatch_profile', 'fx_native_rtos_profile',
                    'stub_zr_gui_page', 'stub_zr_spin_try', 'stub_zr_spin_unlock',
                    'stub_zr_ctx_attr', 'stub_zr_ctx_prot',
                ],
            )
            uc_zr = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            mapped_zr: set[int] = set()
            uc_zr.mem_map(CODE_BASE, CODE_SIZE)
            uc_zr.mem_map(STACK_BASE, STACK_SIZE)
            uc_zr.mem_map(HEAP_BASE, HEAP_SIZE)
            uc_zr.mem_write(CODE_BASE, img_zr)
            uc_zr.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))

            pzr_txt = (td / 'platform_port_profile.h').read_text(encoding='utf-8')
            zra_txt = (td / 'zr_gen_addrs.h').read_text(encoding='utf-8')
            def _u64_macro(txt: str, name: str) -> int:
                m = _re.search(rf'#define\s+{name}\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)', txt)
                assert m is not None, f'missing macro {name}'
                return int(m.group(1), 16)

            zr_mmu_ctx = _u64_macro(zra_txt, 'FX_ZR_MMU_CTX')
            _map_page_if_needed(uc_zr, mapped_zr, zr_mmu_ctx, 2)
            zr_stubs = {
                _u64_macro(pzr_txt, 'FX_PORT_GUI_CURRENT_PAGE'): syms_zr['stub_zr_gui_page'],
                _u64_macro(zra_txt, 'FX_ZR_SPIN_TRY'): syms_zr['stub_zr_spin_try'],
                _u64_macro(zra_txt, 'FX_ZR_SPIN_UNLOCK'): syms_zr['stub_zr_spin_unlock'],
                _u64_macro(zra_txt, 'FX_ZR_MMU_CTX_ATTR'): syms_zr['stub_zr_ctx_attr'],
                _u64_macro(zra_txt, 'FX_ZR_MMU_CTX_PROTECT'): syms_zr['stub_zr_ctx_prot'],
            }
            for sa in zr_stubs:
                _map_page_if_needed(uc_zr, mapped_zr, sa, 1)
                uc_zr.mem_write(sa, struct.pack('<I', 0xD4200020))
            s4_mod._attach_at_s1e1_hooks(uc_zr, a64, uc_mod, CODE_BASE, img_zr)

            def _intr_zr(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                if pc in zr_stubs:
                    u.reg_write(a64.UC_ARM64_REG_PC, zr_stubs[pc])
                    return
                raise RuntimeError(f'unexpected trap in zr at {pc:#x}')

            uc_zr.hook_add(uc_mod.UC_HOOK_INTR, _intr_zr)
            uc_zr.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
            uc_zr.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc_zr.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc_zr.emu_start(syms_zr['drv_run_zr_all'], HALT_ADDR)
            self.assertEqual(uc_zr.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF, 0)

        # 1B: Nikon Z9 (z9_c532: hal_profile.c, rtos.c, display_profile.c, ui_dispatch_profile.c)
        with tempfile.TemporaryDirectory(prefix='fx_cam_z9_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            sym_mod._write_profile_headers(td, ROOT, 'z9-c532')
            drv_z9 = td / 'z9_driver.c'
            drv_z9.write_text(r'''
#include "port_state.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_core_runtime.h"
#include "fenestra_memory.h"

extern const FxNativeDisplayProfile fx_native_display_profile;
extern const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile;
extern const FxNativeRtosProfile fx_native_rtos_profile;
const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};
static FxNorCpuNativeState g_nor_cpu_st;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu_st; }

static FxNativePage g_z9_page;
static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;

void *stub_z9_gui_page(void) { return &g_z9_page; }
int32_t stub_z9_spin_try(void *c) { (void)c; return 1; }
int32_t stub_z9_spin_unlock(void *c) { (void)c; return 0; }
int32_t stub_z9_ctx_attr(void *c, uint64_t va, uint32_t *a, int32_t l) {
    (void)c;(void)va;(void)l; if (a) *a = 0x6u; return 0;
}
int32_t stub_z9_ctx_prot(void *c, uint64_t va, uint64_t b, uint32_t a, uint32_t f, int32_t l) {
    (void)c;(void)va;(void)b;(void)a;(void)f;(void)l; return 0;
}

FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
int fx_port_menu_ptp_active(void) { return 1; }
void fx_port_ptp_disconnect(void) {}
void fx_port_font_enter(const void *r) { (void)r; }
uint32_t fx_port_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)e; (void)l; if (d) { d[0] = 0; d[1] = 0; } return 0u;
}
void fx_port_font_leave(void) {}
uint64_t fx_port_system_dispatch(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
FxNativePage *fx_port_menu_page(uint32_t g, uint32_t id) { (void)g;(void)id; return &g_z9_page; }
void fx_port_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { (void)l;(void)id;*t=0;*b=0; }
uint64_t fx_port_menu_navigate(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op) { (void)op; return 0; }
void fx_port_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_port_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

uint64_t fx_z9_system_original(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
uint64_t fx_z9_navigate_original(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_z9_ptp_original_lookup(uint32_t op) { (void)op; return 0; }
void fx_z9_ptp_original_session(uint32_t s) { (void)s; }
uint32_t fx_z9_ptp_original_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

extern uint64_t fx_z9_system_dispatch(void *, uint32_t);
extern FxNativePage *fx_z9_menu_page(uint32_t, uint32_t);
extern void fx_z9_menu_text(int32_t, int32_t, const uint16_t **, uint32_t *);
extern uint64_t fx_z9_menu_navigate(uint32_t);
extern void fx_z9_font_enter(const void *);
extern uint32_t fx_z9_font_line_metrics(uintptr_t, uintptr_t, int32_t[2]);
extern void fx_z9_font_leave(void);
extern const FxNativePtpDescriptor *fx_z9_ptp_lookup(uint32_t);
extern void fx_z9_ptp_session(uint32_t);
extern uint32_t fx_z9_ptp_operations(uint8_t *, uint32_t, const uint8_t *);
extern FxPtp *fx_z9_menu_ptp(void);
extern FxRtos *fx_z9_menu_rtos(void);
extern FxLinuxBridge *fx_z9_menu_linux(void);
extern int fx_z9_menu_ptp_active(void);

uint32_t drv_run_z9_all(void) {
    if (!fx_native_display_profile.native_global_surface ||
        fx_native_display_profile.global_surface_index != 4u ||
        fx_native_ui_dispatch_profile.current_page == 0u)
        return 1u;
    if (fx_port_services.abi != FX_PORT_SERVICES_ABI ||
        fx_port_services.bytes != sizeof(FxPortServicesV4))
        return 2u;
    const FxPortHal *hal = fx_port_services.hal;
    const FxPortBoardProfile *board = fx_port_services.board;
    if (!hal || !board || hal->menu.state_magic != UINT32_C(0x465a394d)) return 3u;
    if (hal->comm.ptp_capabilities != FX_PTP_CAPABILITIES) return 4u;
    if (fx_port_services.observation != 0 || board->about.easter_egg != 0) return 5u;
    if (hal->ui.current_page() != &g_z9_page) return 6u;
    (void)fx_z9_system_dispatch(0, 0u);
    if (fx_z9_menu_page(2u, 1u) != &g_z9_page) return 7u;
    const uint16_t *t = 0; uint32_t b = 0u; int32_t d9[2] = {0, 0};
    fx_z9_menu_text(0, 0, &t, &b);
    (void)fx_z9_menu_navigate(1u);
    fx_z9_font_enter(0);
    (void)fx_z9_font_line_metrics(0u, 0u, d9);
    fx_z9_font_leave();
    (void)fx_z9_ptp_lookup(1u);
    fx_z9_ptp_session(1u);
    (void)fx_z9_ptp_operations(0, 0u, 0);
    (void)fx_z9_menu_ptp();
    (void)fx_z9_menu_rtos();
    (void)fx_z9_menu_linux();
    (void)fx_z9_menu_ptp_active();

    /* Exercise z9_c532/rtos.c MMU wrappers */
    FxNativeMmuContext *ctx = (FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa04e0cd00);
    memset(ctx, 0, sizeof(*ctx));
    ctx->root = UINT64_C(0x52800000);
    uint32_t attr = 0u;
    if (fx_native_rtos_profile.mmu_attributes(0x50000000u, &attr) != 0 || attr != 0x6u) return 8u;
    if (fx_native_rtos_profile.mmu_protect(0x50000000u, 4096u, 0x6u) != 0) return 9u;
    return 0u;
}
''', encoding='utf-8', newline='\n')

            z9_dir = ROOT / 'src' / 'platform' / 'z9_c532'
            z9_objs = _compile_a64_objects(
                clang, td,
                [
                    drv_z9,
                    z9_dir / 'hal_profile.c',
                    z9_dir / 'rtos.c',
                    z9_dir / 'display_profile.c',
                    z9_dir / 'ui_dispatch_profile.c',
                    ROOT / 'src' / 'native_nor_cpu.c',
                    ROOT / 'src' / 'native_mmu_engine.c',
                    ROOT / 'src' / 'mmu_geometry.c',
                    ROOT / 'src' / 'memory.c',
                ],
                [
                    '--target=aarch64-none-elf', '-std=c11', '-O1',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-ffunction-sections', '-fdata-sections',
                    '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                    '-I', str(td), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'), '-I', str(z9_dir),
                ],
            )
            _, img9, syms9 = _link_and_extract(
                lld, objcopy, nm, td, 'z9', z9_objs,
                [
                    'drv_run_z9_all', 'fx_port_services', 'fx_native_display_profile',
                    'fx_native_ui_dispatch_profile', 'fx_native_rtos_profile',
                    'stub_z9_gui_page', 'stub_z9_spin_try', 'stub_z9_spin_unlock',
                    'stub_z9_ctx_attr', 'stub_z9_ctx_prot',
                ],
            )
            uc9 = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            mapped9: set[int] = set()
            uc9.mem_map(CODE_BASE, CODE_SIZE)
            uc9.mem_map(STACK_BASE, STACK_SIZE)
            uc9.mem_map(HEAP_BASE, HEAP_SIZE)
            uc9.mem_write(CODE_BASE, img9)
            uc9.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))
            _map_page_if_needed(uc9, mapped9, 0xA04E0C000, 2)

            p9_txt = (td / 'platform_port_profile.h').read_text(encoding='utf-8')
            m_gui9 = _re.search(r'#define\s+FX_PORT_GUI_CURRENT_PAGE\s+UINT64_C\((0x[0-9a-fA-F]+)\)', p9_txt)
            assert m_gui9 is not None
            z9_stubs = {
                int(m_gui9.group(1), 16): syms9['stub_z9_gui_page'],
                0x40173C60: syms9['stub_z9_spin_try'],
                0x40173D04: syms9['stub_z9_spin_unlock'],
                0x40173104: syms9['stub_z9_ctx_attr'],
                0x401731C0: syms9['stub_z9_ctx_prot'],
            }
            for sa in z9_stubs:
                _map_page_if_needed(uc9, mapped9, sa, 1)
                uc9.mem_write(sa, struct.pack('<I', 0xD4200020))
            s4_mod._attach_at_s1e1_hooks(uc9, a64, uc_mod, CODE_BASE, img9)

            def _intr9(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                if pc in z9_stubs:
                    u.reg_write(a64.UC_ARM64_REG_PC, z9_stubs[pc])
                    return
                raise RuntimeError(f'unexpected trap in z9 at {pc:#x}')

            uc9.hook_add(uc_mod.UC_HOOK_INTR, _intr9)
            uc9.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
            uc9.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc9.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc9.emu_start(syms9['drv_run_z9_all'], HALT_ADDR)
            self.assertEqual(uc9.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF, 0)

        # 1C: Nikon Z6III (z63_c201: display_profile.c, hal_profile.c, rtos.c, ui_dispatch_profile.c) + src/native_hook_pages.c
        with tempfile.TemporaryDirectory(prefix='fx_cam_z63_hp_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            sym_mod._write_profile_headers(td, ROOT, 'z63-c201')
            drv_z63 = td / 'z63_and_hook_pages_driver.c'
            drv_z63.write_text(r'''
#include "port_state.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_rtos.h"
#include "fenestra_hooks.h"
#include "fenestra_machine.h"
#include "fenestra_native_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_core_runtime.h"
#include "fenestra_memory.h"

extern void *fx_z63_current_page(void);
extern const FxNativeDisplayProfile fx_native_display_profile;
extern const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile;
extern const FxNativeRtosProfile fx_native_rtos_profile;
extern FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *retained);
const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};
static FxNorCpuNativeState g_nor_cpu_st;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu_st; }

static uintptr_t g_z63_root_ptr = 0u;
static uint32_t g_enable_tgt_calls = 0u;
static uint32_t g_rebuild_dev_calls = 0u;
static uint32_t g_last_dev = 0u;

void *stub_z63_raw_page(void) { return (void *)g_z63_root_ptr; }
void stub_z63_tgt_set(uint32_t dev, uint32_t k, uint32_t t, uint32_t en) {
    (void)k;(void)t;(void)en; ++g_enable_tgt_calls; g_last_dev = dev;
}
void stub_z63_dev_rebuild(uint32_t dev) {
    if (dev == g_last_dev) ++g_rebuild_dev_calls;
}
int32_t stub_z63_spin_try(void *c) { (void)c; return 1; }
int32_t stub_z63_spin_unlock(void *c) { (void)c; return 0; }
int32_t stub_z63_ctx_attr(void *c, uint64_t va, uint32_t *a, int32_t l) {
    (void)c;(void)va;(void)l; if (a) *a = 0x6u; return 0;
}
int32_t stub_z63_ctx_prot(void *c, uint64_t va, uint64_t b, uint32_t a, uint32_t f, int32_t l) {
    (void)c;(void)va;(void)b;(void)a;(void)f;(void)l; return 0;
}

static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;
static FxNativePage g_z63_page;
static FxNativeMappingRegistry g_map_reg;

FxNativeMappingRegistry *fx_native_mappings(void) { return &g_map_reg; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
int fx_port_menu_ptp_active(void) { return 1; }
void fx_port_ptp_disconnect(void) {}
void fx_port_font_enter(const void *r) { (void)r; }
uint32_t fx_port_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)e; (void)l; if (d) { d[0] = 0; d[1] = 0; } return 0u;
}
void fx_port_font_leave(void) {}
uint64_t fx_port_system_dispatch(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
FxNativePage *fx_port_menu_page(uint32_t g, uint32_t id) { (void)g;(void)id; return &g_z63_page; }
void fx_port_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { (void)l;(void)id;*t=0;*b=0; }
uint64_t fx_port_menu_navigate(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op) { (void)op; return 0; }
void fx_port_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_port_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }
uint64_t fx_z63_system_original(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
uint64_t fx_z63_navigate_original(uint32_t p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_z63_ptp_original_lookup(uint32_t op) { (void)op; return 0; }
void fx_z63_ptp_original_session(uint32_t s) { (void)s; }
uint32_t fx_z63_ptp_original_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

extern uint64_t fx_z63_system_dispatch(void *, uint32_t);
extern FxNativePage *fx_z63_menu_page(uint32_t, uint32_t);
extern void fx_z63_menu_text(int32_t, int32_t, const uint16_t **, uint32_t *);
extern uint64_t fx_z63_menu_navigate(uint32_t);
extern void fx_z63_font_enter(const void *);
extern uint32_t fx_z63_font_line_metrics(uintptr_t, uintptr_t, int32_t[2]);
extern void fx_z63_font_leave(void);
extern const FxNativePtpDescriptor *fx_z63_ptp_lookup(uint32_t);
extern void fx_z63_ptp_session(uint32_t);
extern uint32_t fx_z63_ptp_operations(uint8_t *, uint32_t, const uint8_t *);
extern FxPtp *fx_z63_menu_ptp(void);
extern FxRtos *fx_z63_menu_rtos(void);
extern FxLinuxBridge *fx_z63_menu_linux(void);
extern int fx_z63_menu_ptp_active(void);

static uint32_t g_hp_attr = 0x6u;
static int g_hp_fail_second_prot = 0;
static int g_hp_prot_calls = 0;
static FxResult g_hp_cache_rc = FX_OK;
static uint32_t g_hp_inval_calls = 0u;

static int32_t hp_translate(void *v, uint64_t va, uint64_t *pa, int32_t l) {
    (void)v;(void)l; *pa = va; return 0;
}
static int32_t hp_attributes(void *v, uint64_t va, uint32_t *a, int32_t l) {
    (void)v;(void)va;(void)l; *a = g_hp_attr; return 0;
}
static int32_t hp_protect(void *v, uint64_t va, uint64_t b, uint32_t a, uint32_t f, int32_t l) {
    (void)v;(void)va;(void)b;(void)f;(void)l;
    ++g_hp_prot_calls;
    if (g_hp_fail_second_prot && g_hp_prot_calls == 2) return -1;
    g_hp_attr = a;
    return 0;
}
static void hp_invalidate(void) { ++g_hp_inval_calls; }
static FxResult hp_cache(void *c, uint64_t a, uint32_t b, uint32_t f) {
    (void)c;(void)a;(void)b;(void)f; return g_hp_cache_rc;
}

static uint8_t g_hook_page_buf[4096] __attribute__((aligned(4096)));

uint32_t drv_run_z63_and_hook_pages(void) {
    static uint8_t nodes[20][128] __attribute__((aligned(16)));
    memset(nodes, 0, sizeof(nodes));
    g_z63_root_ptr = (uintptr_t)nodes[0] | 1u;
    if (fx_z63_current_page() != 0) return 1u;
    g_z63_root_ptr = 0x1000u;
    if (fx_z63_current_page() != 0) return 2u;
    *(uintptr_t *)(nodes[0] + 16u) = (uintptr_t)nodes[1];
    *(uintptr_t *)(nodes[1] + 16u) = (uintptr_t)nodes[2];
    *(uintptr_t *)(nodes[2] + 16u) = 0u;
    g_z63_root_ptr = (uintptr_t)nodes[0];
    if (fx_z63_current_page() != (void *)nodes[2]) return 3u;
    *(uintptr_t *)(nodes[1] + 16u) = (uintptr_t)nodes[1];
    if (fx_z63_current_page() != 0) return 4u;
    for (uint32_t i = 0u; i < 18u; ++i)
        *(uintptr_t *)(nodes[i] + 16u) = (uintptr_t)nodes[i + 1u];
    *(uintptr_t *)(nodes[18] + 16u) = 0u;
    if (fx_z63_current_page() != 0) return 5u;

    void (*en_fn)(uint32_t, uint32_t, uint32_t, uint32_t) =
        (void (*)(uint32_t, uint32_t, uint32_t, uint32_t))fx_native_display_profile.native_graphics_target_enable;
    en_fn(3u, 1u, 2u, 1u);
    if (g_enable_tgt_calls != 1u || g_rebuild_dev_calls != 1u) return 6u;
    if (fx_native_ui_dispatch_profile.current_page == 0u) return 7u;

    if (fx_port_services.abi != FX_PORT_SERVICES_ABI ||
        fx_port_services.bytes != sizeof(FxPortServicesV4) ||
        fx_port_services.observation != 0)
        return 8u;
    const FxPortHal *hal = fx_port_services.hal;
    if (!hal || hal->menu.state_magic != UINT32_C(0x465a364d) || hal->menu.nav_compact_prefix != 14u ||
        hal->comm.ptp_capabilities != FX_PTP_CAPABILITIES)
        return 8u;
    if (hal->ui.current_page() != 0) return 8u;
    (void)fx_z63_system_dispatch(0, 0u);
    (void)fx_z63_menu_page(2u, 1u);
    const uint16_t *t = 0; uint32_t b = 0u; int32_t d63[2] = {0, 0};
    fx_z63_menu_text(0, 0, &t, &b);
    (void)fx_z63_menu_navigate(1u);
    fx_z63_font_enter(0);
    (void)fx_z63_font_line_metrics(0u, 0u, d63);
    fx_z63_font_leave();
    (void)fx_z63_ptp_lookup(1u);
    fx_z63_ptp_session(1u);
    (void)fx_z63_ptp_operations(0, 0u, 0);
    (void)fx_z63_menu_ptp();
    (void)fx_z63_menu_rtos();
    (void)fx_z63_menu_linux();
    (void)fx_z63_menu_ptp_active();

    FxNativeMmuContext *z63_mmu = (FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa04edb048);
    memset(z63_mmu, 0, sizeof(*z63_mmu));
    z63_mmu->root = UINT64_C(0x52800000);
    uint32_t attr = 0u;
    if (fx_native_rtos_profile.mmu_attributes(0x50000000u, &attr) != 0 || attr != 0x6u) return 9u;
    if (fx_native_rtos_profile.mmu_protect(0x50000000u, 4096u, 0x6u) != 0) return 10u;

    /* src/native_hook_pages.c (W^X multi-root hook page encode & rollback) */
    static FxNativeMmuContext hp_mmu;
    memset(&hp_mmu, 0, sizeof(hp_mmu));
    hp_mmu.root = UINT64_C(0x52810000);
    static FxNamedBinding hp_bindings[7];
    memset(hp_bindings, 0, sizeof(hp_bindings));
    hp_bindings[0] = (FxNamedBinding){"rtos.mmu.context", FX_BIND_TABLE, 0u, 1, 0, FX_SDK_NATIVE, sizeof(FxNativeMmuContext), (uintptr_t)&hp_mmu, {0}};
    hp_bindings[1] = (FxNamedBinding){"rtos.mmu.context.protect", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)hp_protect, {0}};
    hp_bindings[2] = (FxNamedBinding){"rtos.mmu.context.attributes", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)hp_attributes, {0}};
    hp_bindings[3] = (FxNamedBinding){"rtos.mmu.context.translate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)hp_translate, {0}};
    hp_bindings[4] = (FxNamedBinding){"rtos.mmu.invalidate-all", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)hp_invalidate, {0}};
    hp_bindings[5] = (FxNamedBinding){"rtos.spinlock.try-lock", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)stub_z63_spin_try, {0}};
    hp_bindings[6] = (FxNamedBinding){"rtos.spinlock.unlock", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, FX_SDK_NATIVE, 0, (uintptr_t)stub_z63_spin_unlock, {0}};

    static FxPlatform hp_plat;
    memset(&hp_plat, 0, sizeof(hp_plat));
    hp_plat.abi = FX_PLATFORM_ABI;
    hp_plat.count = 7u;
    hp_plat.bindings = hp_bindings;
    hp_plat.io.cache = hp_cache;
    static FxPlatformOwner hp_owner;
    memset(&hp_owner, 0, sizeof(hp_owner));
    hp_owner.platform = &hp_plat;

    static FxHookCell cells[64];
    memset(cells, 0, sizeof(cells));
    uint32_t retained = 0u;
    memset(&g_map_reg, 0, sizeof(g_map_reg));

    if (fx_native_hook_page(&hp_owner, g_hook_page_buf + 4u, cells, &retained) != FX_ARGUMENT) return 11u;
    atomic_store(&g_map_reg.lock, 1u);
    if (fx_native_hook_page(&hp_owner, g_hook_page_buf, cells, &retained) != FX_BUSY) return 12u;
    atomic_store(&g_map_reg.lock, 0u);
    g_hp_attr = 0x6u; g_hp_prot_calls = 0; g_hp_fail_second_prot = 0; g_hp_cache_rc = FX_OK;
    if (fx_native_hook_page(&hp_owner, g_hook_page_buf, cells, &retained) != FX_OK || retained != 0u) return 13u;
    g_hp_attr = 0x6u; g_hp_prot_calls = 0; g_hp_cache_rc = FX_IO;
    if (fx_native_hook_page(&hp_owner, g_hook_page_buf, cells, &retained) != FX_IO || retained != 0u) return 14u;
    g_hp_attr = 0x6u; g_hp_prot_calls = 0; g_hp_cache_rc = FX_OK; g_hp_fail_second_prot = 1;
    if (fx_native_hook_page(&hp_owner, g_hook_page_buf, cells, &retained) != FX_IO) return 15u;
    return 0u;
}
''', encoding='utf-8', newline='\n')

            z63_dir = ROOT / 'src' / 'platform' / 'z63_c201'
            z63_objs = _compile_a64_objects(
                clang, td,
                [
                    drv_z63,
                    z63_dir / 'display_profile.c',
                    z63_dir / 'hal_profile.c',
                    z63_dir / 'rtos.c',
                    z63_dir / 'ui_dispatch_profile.c',
                    ROOT / 'src' / 'native_hook_pages.c',
                    ROOT / 'src' / 'hooks.c',
                    ROOT / 'src' / 'hook_vm.c',
                    ROOT / 'src' / 'platform.c',
                    ROOT / 'src' / 'platform_bindings.c',
                    ROOT / 'src' / 'binding_store.c',
                    ROOT / 'src' / 'native_nor_cpu.c',
                    ROOT / 'src' / 'native_mmu_engine.c',
                    ROOT / 'src' / 'mmu_geometry.c',
                    ROOT / 'src' / 'memory.c',
                    ROOT / 'src' / 'sha256.c',
                ],
                [
                    '--target=aarch64-none-elf', '-std=c11', '-O1',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-ffunction-sections', '-fdata-sections',
                    '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                    '-I', str(td), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'), '-I', str(z63_dir),
                ],
            )
            _, img63, syms63 = _link_and_extract(
                lld, objcopy, nm, td, 'z63_hp', z63_objs,
                [
                    'drv_run_z63_and_hook_pages', 'fx_port_services', 'fx_native_display_profile',
                    'fx_native_ui_dispatch_profile', 'fx_native_rtos_profile',
                    'stub_z63_raw_page', 'stub_z63_tgt_set', 'stub_z63_dev_rebuild',
                    'stub_z63_spin_try', 'stub_z63_spin_unlock', 'stub_z63_ctx_attr', 'stub_z63_ctx_prot',
                ],
            )
            uc63 = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            mapped63: set[int] = set()
            map63_len = max(CODE_SIZE, ((syms63['__bss_end'] - CODE_BASE) + 0xFFF) & ~0xFFF)
            uc63.mem_map(CODE_BASE, map63_len)
            uc63.mem_map(STACK_BASE, STACK_SIZE)
            uc63.mem_map(HEAP_BASE, HEAP_SIZE)
            uc63.mem_write(CODE_BASE, img63)
            uc63.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))
            _map_page_if_needed(uc63, mapped63, 0xA04EDB000, 2)

            z63_stubs = {
                0x403EE214: syms63['stub_z63_raw_page'],
                0x404060D4: syms63['stub_z63_tgt_set'],
                0x40404718: syms63['stub_z63_dev_rebuild'],
                0x40176C18: syms63['stub_z63_spin_try'],
                0x40176CC0: syms63['stub_z63_spin_unlock'],
                0x40175248: syms63['stub_z63_ctx_attr'],
                0x401752F4: syms63['stub_z63_ctx_prot'],
            }
            for sa in z63_stubs:
                _map_page_if_needed(uc63, mapped63, sa, 1)
                uc63.mem_write(sa, struct.pack('<I', 0xD4200020))
            s4_mod._attach_at_s1e1_hooks(uc63, a64, uc_mod, CODE_BASE, img63)

            def _intr63(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                if pc in z63_stubs:
                    u.reg_write(a64.UC_ARM64_REG_PC, z63_stubs[pc])
                    return
                raise RuntimeError(f'unexpected trap in z63 at {pc:#x}')

            uc63.hook_add(uc_mod.UC_HOOK_INTR, _intr63)
            uc63.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
            uc63.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc63.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc63.emu_start(syms63['drv_run_z63_and_hook_pages'], HALT_ADDR)
            self.assertEqual(uc63.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF, 0)

    def test_02_port_common_core_shell_el1_modules_exhaustive_closure_unicorn(self) -> None:
        clang, lld, objcopy, nm, uc_mod, a64 = _require_a64_unicorn(self)
        import pack_module

        # 2A: Direct EL1 closure on port_exec_context.c + port_nvm_guard_glue.c (FxPortServicesV4)
        with tempfile.TemporaryDirectory(prefix='fx_pcom_exec_nvm_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            stub_addrs = {
                'ALLOC': 0x55000000, 'RELEASE': 0x55000010, 'OPEN': 0x55000020,
                'READ': 0x55000030, 'WRITE': 0x55000040, 'CLOSE': 0x55000050,
                'UNLINK': 0x55000060, 'MKDIR': 0x55000070, 'TASK_DELAY': 0x55000080,
            }
            exec_nvm_c = td / 'exec_nvm_drv.c'
            exec_nvm_c.write_text(r'''
#include "port_common.h"
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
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
extern uint32_t fx_card_port_nvm_gate(uint32_t op, uint32_t block_id, uintptr_t a1, uint32_t a2, uint32_t a3);

static const uint64_t g_nvm_masks[4] = { UINT64_C(0x6), UINT64_C(0x0), UINT64_C(0x0), UINT64_C(0x0) };
static const FxNvmReplaySpec g_nvm_replays[2] = {
    { 0x01u, 0x40u, (uintptr_t)UINT64_C(0x52700000) },
    { 0x02u, 0x40u, (uintptr_t)UINT64_C(0x52700100) },
};
static const FxPortNvmSpec g_nvm_spec = {
    .masks = g_nvm_masks, .mask_words = 4u,
    .replay_count = 2u, .replay_specs = g_nvm_replays,
    .ram_lo = UINT64_C(0x52000000), .ram_hi = UINT64_C(0x53000000),
    .allocate = UINT64_C(0x55000000), .release = UINT64_C(0x55000010),
    .open = UINT64_C(0x55000020), .read = UINT64_C(0x55000030),
    .write = UINT64_C(0x55000040), .close = UINT64_C(0x55000050),
    .unlink = UINT64_C(0x55000060), .mkdir = UINT64_C(0x55000070),
    .task_delay = UINT64_C(0x55000080),
    .boot_drive = (uint32_t)'A',
    .tag6 = "606D61",
    .target_sha256 = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32},
};
static const FxPortServicesV4 g_v4_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4), .nvm = &g_nvm_spec,
};
const FxPortServicesV4 *fx_core_services(void) { return &g_v4_svc; }

static FxNvmVirtualStore g_nvm_store;
FxNvmVirtualStore *fx_core_nvm_store(void) { return &g_nvm_store; }

static int g_guard_active = 1;
int fx_port_nvm_guard_active(void) { return g_guard_active; }
int fx_port_nvm_guard_latch(void) { g_guard_active = 1; return fx_card_port_nvm_on_latch(); }

static uint32_t g_drift_mode = 0u;
int fx_port_private_call(uintptr_t owned_root, int (*operation)(FxPortExecContext *), FxPortExecContext *ctx) {
    (void)owned_root;
    int r = operation ? operation(ctx) : FX_OK;
    if (g_drift_mode == 1u) {
        uint64_t v = 0u;
        __asm__ volatile("mrs %0, tpidrro_el0" : "=r"(v));
        v ^= 0x1234u;
        __asm__ volatile("msr tpidrro_el0, %0" :: "r"(v) : "memory");
    } else if (g_drift_mode == 2u) {
        uint64_t v = 0u;
        __asm__ volatile("mrs %0, cpacr_el1" : "=r"(v));
        v ^= (UINT64_C(3) << 20u);
        __asm__ volatile("msr cpacr_el1, %0" :: "r"(v) : "memory");
    }
    return r;
}

static int clean_op(FxPortExecContext *ctx) { (void)ctx; return FX_OK; }
typedef struct { void *buf; uint32_t bytes; uint32_t pad; } SchemaDesc;

uint32_t drv_run_exec_and_nvm(void) {
    __asm__ volatile("msr ttbr0_el1, %0" :: "r"(UINT64_C(0x52800000)));
    __asm__ volatile("msr cpacr_el1, %0" :: "r"(UINT64_C(3) << 20));

    FxPortExecContext ctx;
    memset(&ctx, 0, sizeof(ctx));
    if (fx_port_exec_call(0, UINT64_C(0x52800000), clean_op) != FX_ARGUMENT) return 1u;
    g_drift_mode = 0u;
    if (fx_port_exec_call(&ctx, UINT64_C(0x52800000), clean_op) != FX_OK || ctx.diagnostics.context_errors != 0u)
        return 1u;
    g_drift_mode = 1u;
    if (fx_port_exec_call(&ctx, UINT64_C(0x52800000), clean_op) != FX_INTEGRITY || ctx.diagnostics.context_errors == 0u)
        return 2u;
    g_drift_mode = 0u;
    if (fx_port_exec_call(&ctx, UINT64_C(0x52800000), clean_op) != FX_INTEGRITY) return 2u;
    memset(&ctx, 0, sizeof(ctx));
    g_drift_mode = 2u;
    if (fx_port_exec_call(&ctx, UINT64_C(0x52800000), clean_op) != FX_INTEGRITY || ctx.diagnostics.context_errors == 0u)
        return 2u;
    __asm__ volatile("msr cpacr_el1, %0" :: "r"(UINT64_C(3) << 20));
    g_drift_mode = 0u;
    fx_port_private_fault(&ctx, 0x96000004u, 0x50001000u, 0x52000000u, FX_STATE);
    if (ctx.diagnostics.faults != 1u) return 2u;

    memset(&g_nvm_store, 0, sizeof(g_nvm_store));
    if (fx_port_nvm_guard_latch() != FX_OK) return 3u;
    if (!fx_card_port_nvm_should_block(0x01u) || fx_card_port_nvm_should_block(0x07u)) return 4u;

    uint8_t blk[64];
    memset(blk, 0xA5, sizeof(blk));
    if (fx_card_port_nvm_write_block(0x01u, blk, sizeof(blk)) != 1) return 5u;
    SchemaDesc sdesc = {blk, sizeof(blk), 0u};
    if (fx_card_port_nvm_write_schema(0x02u, &sdesc) != 1) return 6u;
    if (fx_card_port_nvm_poll(0u, 1) != (int)FX_OK) return 7u;
    (void)fx_card_port_nvm_poll(0u, 0);

    memset((void *)(uintptr_t)UINT64_C(0x52700000), 0, 0x200u);
    memset(&g_nvm_store, 0, sizeof(g_nvm_store));
    if (fx_port_nvm_guard_latch() != FX_OK) return 8u;
    if (((volatile uint8_t *)(uintptr_t)UINT64_C(0x52700000))[0] != 0xA5u ||
        ((volatile uint8_t *)(uintptr_t)UINT64_C(0x52700100))[0] != 0xA5u)
        return 9u;

    uint8_t rback[64];
    memset(rback, 0, sizeof(rback));
    if (fx_card_port_nvm_read_block_post(0x01u, rback, sizeof(rback), 0u) != 1u || rback[0] != 0xA5u)
        return 10u;
    memset(rback, 0, sizeof(rback));
    SchemaDesc rdesc = {rback, sizeof(rback), 0u};
    if (fx_card_port_nvm_read_schema_post(0x02u, &rdesc, 0u) != 1u || rback[0] != 0xA5u)
        return 11u;
    if (fx_card_port_nvm_read_pre(0x01u) != 0) return 12u;
    if (fx_card_port_nvm_erase_block(0x01u) != 1) return 13u;
    if (fx_card_port_nvm_read_pre(0x01u) != 1) return 14u;
    /* v4 unified Core IAT NVM gate dispatcher (ops 0..5 + default) */
    if (fx_card_port_nvm_gate(1u, 0x01u, (uintptr_t)blk, sizeof(blk), 0u) != 1u) return 16u;
    if (fx_card_port_nvm_gate(0u, 0x02u, (uintptr_t)&sdesc, 0u, 0u) != 1u) return 17u;
    memset(rback, 0, sizeof(rback));
    if (fx_card_port_nvm_gate(5u, 0x01u, (uintptr_t)rback, sizeof(rback), 0u) != 1u || rback[0] != 0xA5u) return 18u;
    memset(rback, 0, sizeof(rback));
    if (fx_card_port_nvm_gate(4u, 0x02u, (uintptr_t)&rdesc, 0u, 0u) != 1u || rback[0] != 0xA5u) return 19u;
    if (fx_card_port_nvm_gate(3u, 0x01u, 0u, 0u, 0u) != 0u) return 20u;
    if (fx_card_port_nvm_gate(2u, 0x01u, 0u, 0u, 0u) != 1u) return 21u;
    if (fx_card_port_nvm_gate(3u, 0x01u, 0u, 0u, 0u) != 1u) return 22u;
    if (fx_card_port_nvm_gate(99u, 0x01u, 0u, 0u, 0u) != 0u) return 23u;
    (void)fx_card_port_nvm_status(0);
    (void)fx_card_port_nvm_status(1);
    (void)fx_card_port_nvm_poll(0u, 1);
    if (fx_card_port_nvm_clear() != (int)FX_OK) return 15u;
    return 0u;
}
''', encoding='utf-8', newline='\n')

            en_objs = _compile_a64_objects(
                clang, td,
                [
                    exec_nvm_c,
                    ROOT / 'src' / 'platform' / 'common' / 'port_exec_context.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_nvm_guard_glue.c',
                    ROOT / 'src' / 'nvm_guard.c',
                    ROOT / 'src' / 'nvm_virtual.c',
                    ROOT / 'src' / 'nvm_virtual_codec.c',
                    ROOT / 'src' / 'memory.c',
                    ROOT / 'src' / 'sha256.c',
                ],
                [
                    '--target=aarch64-none-elf', '-std=c11', '-O1',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-ffunction-sections', '-fdata-sections',
                    '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1',
                    '-I', str(td), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'),
                ],
            )
            _, en_img, en_syms = _link_and_extract(
                lld, objcopy, nm, td, 'exec_nvm', en_objs, ['drv_run_exec_and_nvm']
            )
            uc_en = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc_en.mem_map(CODE_BASE, CODE_SIZE)
            uc_en.mem_map(STACK_BASE, STACK_SIZE)
            uc_en.mem_map(HEAP_BASE, HEAP_SIZE)
            uc_en.mem_map(0x55000000, 0x10000)
            uc_en.mem_write(CODE_BASE, en_img)
            uc_en.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))

            heap_ptr = [HEAP_BASE]
            card_fs: dict[str, bytes] = {}
            open_fds: dict[int, tuple[str, int]] = {}
            next_fd = [3]

            def _cstr(u, p: int) -> str:
                raw = bytes(u.mem_read(p, 128))
                return raw.split(b'\0', 1)[0].decode('latin1')

            def _s_alloc(u) -> int:
                sz = (int(u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF) + 63) & ~63
                p = heap_ptr[0]
                heap_ptr[0] += max(64, sz)
                return p

            def _s_open(u) -> int:
                path = _cstr(u, u.reg_read(a64.UC_ARM64_REG_X0)).upper()
                mode = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
                if mode == 0 and path not in card_fs:
                    return 0x80000010
                if mode != 0:
                    card_fs[path] = b''
                fd = next_fd[0]
                next_fd[0] += 1
                open_fds[fd] = (path, 0)
                return fd

            def _s_read(u) -> int:
                fd = int(u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF)
                dst = u.reg_read(a64.UC_ARM64_REG_X1)
                sz = int(u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF)
                got_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if fd not in open_fds:
                    u.mem_write(got_p, struct.pack('<I', 0))
                    return 1
                k, off = open_fds[fd]
                blob = card_fs.get(k, b'')
                chunk = blob[off:off + sz]
                if chunk:
                    u.mem_write(dst, chunk)
                open_fds[fd] = (k, off + len(chunk))
                u.mem_write(got_p, struct.pack('<I', len(chunk)))
                return 0

            def _s_write(u) -> int:
                fd = int(u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF)
                src = u.reg_read(a64.UC_ARM64_REG_X1)
                sz = int(u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF)
                got_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if fd not in open_fds:
                    u.mem_write(got_p, struct.pack('<I', 0))
                    return 1
                k, off = open_fds[fd]
                chunk = bytes(u.mem_read(src, sz))
                buf = bytearray(card_fs.get(k, b''))
                if off > len(buf):
                    buf.extend(b'\x00' * (off - len(buf)))
                buf[off:off + len(chunk)] = chunk
                card_fs[k] = bytes(buf)
                open_fds[fd] = (k, off + len(chunk))
                u.mem_write(got_p, struct.pack('<I', len(chunk)))
                return 0

            def _s_close(u) -> int:
                open_fds.pop(int(u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF), None)
                return 0

            def _s_unlink(u) -> int:
                card_fs.pop(_cstr(u, u.reg_read(a64.UC_ARM64_REG_X0)).upper(), None)
                return 0

            nvm_handlers = {
                stub_addrs['ALLOC']: _s_alloc,
                stub_addrs['RELEASE']: lambda u: 0,
                stub_addrs['OPEN']: _s_open,
                stub_addrs['READ']: _s_read,
                stub_addrs['WRITE']: _s_write,
                stub_addrs['CLOSE']: _s_close,
                stub_addrs['UNLINK']: _s_unlink,
                stub_addrs['MKDIR']: lambda u: 0,
                stub_addrs['TASK_DELAY']: lambda u: 0,
            }
            for addr in nvm_handlers:
                uc_en.mem_write(addr, struct.pack('<I', 0xD4200020))
            s4_mod._attach_at_s1e1_hooks(uc_en, a64, uc_mod, CODE_BASE, en_img)

            def _intr_en(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                fn = nvm_handlers.get(pc)
                if fn is not None:
                    ret = fn(u)
                    u.reg_write(a64.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
                    u.reg_write(a64.UC_ARM64_REG_PC, u.reg_read(a64.UC_ARM64_REG_LR))
                    return
                raise RuntimeError(f'unexpected trap in exec_nvm at {pc:#x}')

            uc_en.hook_add(uc_mod.UC_HOOK_INTR, _intr_en)
            uc_en.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
            uc_en.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc_en.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc_en.emu_start(en_syms['drv_run_exec_and_nvm'], HALT_ADDR)
            rc_en = uc_en.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.assertEqual(rc_en, 0, f'drv_run_exec_and_nvm failed at step {rc_en}')

        # 2B: Full PortUnicornVM closure across Core port_state/lifecycle/menu_ui/loader/session/worker
        target = 'zr-c110'
        with tempfile.TemporaryDirectory(prefix='fx_pcom_full6_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            profile = sym_mod._write_profile_headers(td, ROOT, target)
            srcs, inc_dirs, stage2 = sym_mod._collect_target_sources(ROOT, target)
            srcs = [s for s in srcs if s.name not in ('private_call.S', 'user_call.S')]
            raw_drv = sym_mod._driver_c_for_target(target, stage2)
            raw_drv = raw_drv.replace('void fx_core_image_bounds(', 'static void unused_orig_image_bounds(')
            filtered_lines = [
                ln for ln in raw_drv.splitlines()
                if not any(
                    tok in ln
                    for tok in (
                        'fx_card_port_nvm_status(',
                        'fx_card_port_nvm_on_latch(',
                        'fx_card_port_nvm_poll(',
                        'fx_card_port_nvm_clear(',
                        'fx_port_private_call(',
                        'fx_port_user_call(',
                        'fx_port_user_return[',
                    )
                )
            ]
            drv_c = td / 'driver.c'
            drv_c.write_text('\n'.join(filtered_lines) + '\n', encoding='utf-8', newline='\n')
            closure_c = td / 'pcom_closure_driver.c'
            closure_c.write_text(r'''
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_startup_ui.h"
#include <stdint.h>

extern int fx_port_safe_format_enabled(void);

extern volatile uint32_t drv_nvm_latch_rc;
static uint32_t g_mock_nvm_status = FX_NVM_STATUS_VIRTUAL;
uint32_t fx_card_port_nvm_status(int clearing) {
    return clearing ? FX_NVM_STATUS_CLEARING : g_mock_nvm_status;
}
int fx_card_port_nvm_on_latch(void) { return (int)drv_nvm_latch_rc; }
int fx_card_port_nvm_poll(uint64_t now_ms, int force_all) { (void)now_ms; (void)force_all; return FX_OK; }
int fx_card_port_nvm_clear(void) { return FX_OK; }

__attribute__((aligned(4096))) const uint8_t fx_port_user_return[4096] = {0xc0, 0x03, 0x5f, 0xd6};
extern const uint8_t __fx_core_code_end[];

void fx_core_image_bounds(FxImageBounds *out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    uintptr_t code_end = ((uintptr_t)__fx_core_code_end + 4095u) & ~UINT64_C(4095);
    uintptr_t split = (uintptr_t)fx_port_user_return;
    out->core_rx_begin = UINT64_C(0x50000000);
    out->core_rx_end   = split > UINT64_C(0x50000000) ? split : UINT64_C(0x50001000);
    out->port_rx_begin = out->core_rx_end;
    out->port_rx_end   = code_end > out->port_rx_begin ? code_end : (out->port_rx_begin + 4096u);
}

void drv_request_auto_start(void) {
    FxPortState *s = fx_port_state();
    if (s) (void)fx_startup_service_request(fx_port_core_startup(s), FX_START_AUTO_ON);
}

uintptr_t drv_get_port_state_ptr(void) { return (uintptr_t)fx_port_state(); }
uintptr_t drv_get_core_menu_page_ptr(void) {
    FxPortState *s = fx_port_state();
    return s ? (uintptr_t)&fx_port_core_menu(s)->page : 0u;
}
void drv_fault_loaded_resident(void) {
    FxPortState *s = fx_port_state();
    if (!s) return;
    uint32_t count = atomic_load(&s->modules);
    for (uint32_t i = 0u; i < count; ++i) {
        if (s->residents && s->residents[i] && s->owners && s->owners[i]) {
            fx_native_module_fault(s->owners[i], FX_IO);
            break;
        }
    }
}

static uintptr_t g_active_private_root = 0u;
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = 4u;
    *sctlr = 1u;
    *ttbr0 = g_active_private_root;
    *tcr = 25u | (UINT64_C(1) << 23);
    *mair = 0xffu;
}
int fx_exec_test_translated(uint64_t va, uint64_t pa) {
    return va == pa;
}

int fx_port_private_call(uintptr_t owned_root, int (*operation)(FxPortExecContext *), FxPortExecContext *ctx) {
    uintptr_t prev = g_active_private_root;
    g_active_private_root = owned_root;
    int r = operation ? operation(ctx) : FX_OK;
    g_active_private_root = prev;
    return r;
}

int fx_port_user_call(uintptr_t entry, const void *api, uintptr_t user_root,
                      uintptr_t user_sp, FxPortExecContext *ctx) {
    (void)user_root; (void)user_sp; (void)ctx;
    int (*fn)(const void *) = (int (*)(const void *))entry;
    return fn(api);
}
void fx_port_call_on_stack(void (*fn)(void *), void *arg, void *stack_top) {
    (void)stack_top;
    if (fn) fn(arg);
}

static FxPortModuleSession *g_call_sess;
static FxPortSessionBuffers g_call_sbufs;
static const char *g_call_npath;
static const char *g_call_lpath;
static uint32_t g_call_bytes;
static FxResult g_call_rc;
static int g_call_mod_res;

static void run_on_session_stack_body(void) {
    g_call_rc = fx_port_session_load(g_call_sess, g_call_npath, g_call_lpath, g_call_bytes, 0, FX_SDK_QUERY);
    if (g_call_rc == FX_OK) {
        FxServiceModule *api = (FxServiceModule *)g_call_sbufs.api;
        memset(api, 0, sizeof(*api));
        api->base.abi = FX_ABI;
        api->base.bytes = sizeof(*api);
        api->service_abi = FX_SERVICE_ABI;
        api->exchange = (FxServiceExchange *)g_call_sbufs.exchange;
        api->event = FX_EVENT_TICK;
        g_call_rc = fx_port_session_invoke(g_call_sess, 200u, &g_call_mod_res);
        if (g_call_rc == FX_OK) {
            uint64_t cnt = 0u, hz = 0u;
            __asm__ volatile("mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=r"(cnt), "=r"(hz));
            uint64_t now_t = (hz && hz <= UINT32_MAX) ? (cnt / hz * 1000u + (cnt % hz) * 1000u / hz) : 0u;
            g_call_rc = fx_port_session_invoke_grace(g_call_sess, now_t + 5000u, &g_call_mod_res);
        }
    }
}

__attribute__((noinline)) static void call_with_custom_sp(uintptr_t new_sp, void (*fn)(void)) {
    register uintptr_t r_sp __asm__("x9") = new_sp;
    register void (*r_fn)(void) __asm__("x10") = fn;
    __asm__ volatile(
        "stp x19, x30, [sp, #-16]!\n"
        "mov x19, sp\n"
        "mov sp, x9\n"
        "blr x10\n"
        "mov sp, x19\n"
        "ldp x19, x30, [sp], #16\n"
        : "+r"(r_sp), "+r"(r_fn)
        :
        : "x0", "x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8",
          "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory"
    );
}

uint32_t drv_exercise_port_common_deep(void) {
    __asm__ volatile("msr cpacr_el1, %0" :: "r"(UINT64_C(3) << 20));
    FxPortState *s = fx_port_state();
    if (!s) return 1u;

    if (fx_port_noop(s) != 1u) return 2u;
    void *tmp_m = fx_port_allocate(64u);
    if (!tmp_m) return 3u;
    fx_port_release(tmp_m);

    atomic_store(&s->nvm_guard_latched, 0u);
    drv_nvm_latch_rc = FX_IO;
    if (fx_port_nvm_guard_latch() != FX_IO || fx_port_nvm_guard_active()) return 4u;
    drv_nvm_latch_rc = FX_OK;
    if (fx_port_nvm_guard_latch() != FX_OK || !fx_port_nvm_guard_active()) return 5u;
    if (fx_port_nvm_guard_latch() != FX_OK) return 6u;
    if (!fx_port_safe_format_enabled()) return 7u;
    (void)fx_port_raw_card_unlink("A:\\FENESTRA\\NOPE.TMP");
    (void)fx_port_raw_card_rename("A:\\FENESTRA\\A.TMP", "A:\\FENESTRA\\B.TMP");

    (void)fx_native_hooks();
    (void)fx_native_shared_accounts();
    (void)fx_native_capacity_registry();
    (void)fx_native_mappings();
    (void)fx_native_ui_dispatch_domain();
    (void)fx_native_apps_domain();
    (void)fx_native_module_bus();
    (void)fx_native_module_loaded("FENESTRA/svc.wlm");
    (void)fx_native_module_loaded("FENESTRA/res.wlm");
    (void)fx_native_module_loaded("svc");
    (void)fx_native_module_loaded("res");
    (void)fx_native_module_loaded("nonexistent");
    (void)fx_port_startup_health(s);
    (void)fx_port_startup_token(s);
    for (uint32_t wi = 0u; wi < atomic_load(&s->modules); ++wi) {
        if (s->workers && s->workers[wi]) {
            (void)fx_port_worker_phase(s->workers[wi]);
            (void)fx_port_worker_error(s->workers[wi]);
            (void)fx_port_worker_identity(s->workers[wi]);
            (void)fx_port_worker_quiesced(s->workers[wi]);
            (void)fx_port_worker_action(s->workers[wi], 1u);
        }
    }

    FxPlatformOwner dummy_owner;
    memset(&dummy_owner, 0, sizeof(dummy_owner));
    fx_native_module_fault(&dummy_owner, FX_OK);

    if (!fx_port_text_ensure(s, fx_port_text_count() + 16u)) return 10u;
    if (!fx_port_text_ensure(s, fx_port_text_count())) return 11u;

    FxNativeMenu *core_menu = fx_port_core_menu(s);
    FxStartupService *startup = fx_port_core_startup(s);
    atomic_store(&fx_port_core_ptp(s)->enabled, 1u);

    uint32_t nvm_modes[4] = {FX_NVM_STATUS_VIRTUAL, FX_NVM_STATUS_CLEARED, FX_NVM_STATUS_VOLATILE, FX_NVM_STATUS_NORMAL};
    for (uint32_t i = 0u; i < 4u; ++i) {
        g_mock_nvm_status = nvm_modes[i];
        (void)fx_port_page_opened(&core_menu->page);
    }
    fx_port_refresh_core(s);

    const FxNativeDescriptor *cdesc = (const FxNativeDescriptor *)core_menu->page.descriptor;
    const FxNativeRow *crows = (const FxNativeRow *)cdesc->rows;
    const uintptr_t *cev = (const uintptr_t *)cdesc->events;
    for (uint32_t r = 0u; r < cdesc->count; ++r) {
        uint32_t row_id = crows[r].word[6];
        if (row_id != 0x7ff5u && row_id != 0x7ff7u && row_id != 0x7ff8u &&
            row_id != 0x7ff9u && row_id != 0x7ffbu)
            continue;
        const FxNativeEvent *ev = (const FxNativeEvent *)cev[r];
        if (!ev) continue;
        for (uint32_t j = 0u; j < 18u; ++j) {
            if (!ev[j].event) break;
            if (ev[j].callback >= UINT64_C(0x50000000) && ev[j].callback < UINT64_C(0x50400000) &&
                ev[j].callback != (uintptr_t)fx_port_noop) {
                uint32_t (*cb)(void *) = (uint32_t (*)(void *))ev[j].callback;
                if (row_id == 0x7ff9u) {
                    uint32_t saved_ph = atomic_load(&startup->phase);
                    uint32_t saved_err = atomic_load(&startup->error);
                    atomic_store(&startup->phase, FX_STARTUP_IO_ERROR);
                    atomic_store(&startup->error, FX_INTEGRITY);
                    (void)cb(&core_menu->page);
                    atomic_store(&startup->phase, saved_ph);
                    atomic_store(&startup->error, saved_err);
                } else {
                    (void)cb(&core_menu->page);
                }
                break;
            }
        }
    }
    atomic_store(&fx_port_core_ptp(s)->enabled, 1u);
    const uint16_t *mtxt = 0; uint32_t mbytes = 0u;
    uint32_t phases[6] = {FX_STARTUP_UNCHECKED, FX_STARTUP_READY, FX_STARTUP_IO_ERROR,
                          FX_STARTUP_ARMED, FX_STARTUP_RUNNING, FX_STARTUP_STOPPED};
    for (uint32_t i = 0u; i < 6u; ++i) {
        uint32_t saved = atomic_load(&startup->phase);
        atomic_store(&startup->phase, phases[i]);
        fx_port_menu_text(99, (int32_t)(FX_PORT_TEXT_BASE + 10u), &mtxt, &mbytes);
        atomic_store(&startup->phase, saved);
    }
    for (uint32_t tid = FX_PORT_TEXT_BASE; tid < fx_port_text_count() + 4u; tid += 7u) {
        fx_port_menu_text(0, (int32_t)tid, &mtxt, &mbytes);
    }

    FxExecLayout lay;
    memset(&lay, 0, sizeof(lay));
    if (fx_port_session_layout(4096u, 8192u, &lay) != FX_OK) return 20u;
    uint32_t alloc_sz = lay.bytes + 4096u;
    void *salloc = fx_port_allocate(alloc_sz);
    if (!salloc) return 21u;
    FxPortModuleSession *sess = 0;
    FxPortSessionBuffers sbufs;
    memset(&sbufs, 0, sizeof(sbufs));
    if (fx_port_session_init(salloc, alloc_sz, 4096u, 8192u, &sess, &sbufs) != FX_OK || !sess)
        return 22u;

    static char sess_npath[32] = "A:\\FENESTRA\\svc.wlm";
    sess_npath[0] = fx_port_active_drive();
    g_call_sess = sess;
    g_call_sbufs = sbufs;
    g_call_npath = sess_npath;
    g_call_lpath = "FENESTRA/svc.wlm";
    g_call_bytes = 256u;
    g_call_rc = FX_STATE;
    g_call_mod_res = -1;
    uintptr_t sess_sp = ((uintptr_t)sbufs.kernel_stack + sbufs.stack_bytes - 64u) & ~UINT64_C(15);
    call_with_custom_sp(sess_sp, run_on_session_stack_body);
    if (g_call_rc != FX_OK || g_call_mod_res != 0) return 30u + (uint32_t)g_call_rc;
    if (fx_port_session_close(sess) != FX_OK) return 49u;

    return 0u;
}
''', encoding='utf-8', newline='\n')

            all_srcs = [drv_c, closure_c, *srcs]
            cflags = [
                '--target=aarch64-none-elf', '-std=c11', '-O1',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                '-DFX_CARD_PORT_INPUTS=1', '-DFX_ZR_TARGET_GEN_HEADER=1', '-DFX_EXEC_UNIT_TEST=1',
                '-I', str(td),
                *(arg for inc in inc_dirs for arg in ('-I', str(inc))),
            ]
            objs = _compile_a64_objects(clang, td, all_srcs, cflags)
            keep_syms = [
                'drv_exercise_port_common_deep', 'drv_request_auto_start',
                'drv_get_port_state_ptr', 'drv_get_core_menu_page_ptr', 'drv_fault_loaded_resident',
                'drv_boot_aborted', 'drv_card_mounted', 'drv_nvm_latch_rc', 'drv_port_state',
                'fx_port_card_port_attach', 'fx_port_system_dispatch', 'fx_port_menu_page',
                'fx_port_menu_text', 'fx_port_menu_navigate', 'fx_port_page_opened',
                'fx_port_load_once', 'fx_port_start_modules', 'fx_port_startup_stop',
                'fx_port_ptp_init', 'fx_port_module_stage',
            ]
            _, bin_img, syms = _link_and_extract(lld, objcopy, nm, td, 'pcom_full6', objs, keep_syms)

            mod_ident = bytes.fromhex(profile['module_identity'])
            min_code = struct.pack('<2I', 0x52800000, 0xD65F03C0)  # mov w0, #0; ret
            padded_code = min_code + (b'\x1f\x20\x03\xd5' * ((256 - 152 - len(min_code)) // 4))
            svc_wlm = pack_module._emit_package(
                [(0, padded_code, len(padded_code), 5, 4096)], [], 0, mod_ident, 0x10000,
                entry_abi=1, explicit_stacks=False,
            )
            res_wlm = pack_module._emit_package(
                [(0, min_code, len(min_code), 5, 4096)], [], 0, mod_ident, 0x10000,
                entry_abi=2, explicit_stacks=False,
            )
            self.assertEqual(len(svc_wlm), 256)

            image = {
                'target': target, 'family': 'zr', 'stage2': True,
                'profile': profile, 'bin': bin_img, 'syms': syms,
                'dir': td, 'obj_map': {},
            }
            vm = sym_mod.PortUnicornVM(image)
            s4_mod._attach_at_s1e1_hooks(vm.uc, a64, uc_mod, CODE_BASE, bin_img)
            vm.uc.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)

            boot_drv = profile.get('boot_drive', 'A')
            vm.card_dir_entries = [('SVC.WLM', len(svc_wlm)), ('RES.WLM', len(res_wlm))]
            vm.card_files[f'{boot_drv}:\\FENESTRA\\SVC.WLM'] = svc_wlm
            vm.card_files[f'{boot_drv}:\\FENESTRA\\RES.WLM'] = res_wlm

            vm.call_fn('fx_port_card_port_attach', step_bg=True)
            vm.dispatch_sys_event(vm.port['EVT_APP_READY'], step_bg=True)

            pt = profile['port']
            vm.call_fn('fx_port_menu_page', 2, pt['SETUP_PAGE_ID'])
            vm.call_fn('fx_port_menu_page', 2, sym_mod.FX_NATIVE_FENESTRA_PAGE)
            for _ in range(4):
                vm.step_all_bg_tasks()
            s_ptr = vm.call_fn('drv_get_port_state_ptr')
            self.assertNotEqual(s_ptr, 0)
            start_rc = vm.call_fn('fx_port_start_modules', s_ptr, step_bg=True) & 0xFFFFFFFF
            self.assertEqual(start_rc, 0, f'fx_port_start_modules returned {start_rc}')
            for _ in range(8):
                vm.step_all_bg_tasks()

            cm_page = vm.call_fn('drv_get_core_menu_page_ptr')
            if 'GUI_CURRENT_PAGE' in pt:
                vm._register_stub(pt['GUI_CURRENT_PAGE'], 'GUI_CURRENT_PAGE', lambda u: cm_page)
            if 'GUI_FIND_ROW' in pt:
                vm._register_stub(pt['GUI_FIND_ROW'], 'GUI_FIND_ROW', lambda u: sym_mod.STOCK_TABLES_BASE + 0x80000)
            if 'GUI_ROW_CHILD' in pt:
                vm._register_stub(pt['GUI_ROW_CHILD'], 'GUI_ROW_CHILD', lambda u: sym_mod.STOCK_TABLES_BASE + 0x80100)
            zra_pcom = td / 'zr_gen_addrs.h'
            if zra_pcom.is_file():
                m_ptp_len = _re.search(
                    r'#define\s+FX_ZR_PTP_LEN_FN\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)',
                    zra_pcom.read_text(encoding='utf-8'),
                )
                if m_ptp_len is not None:
                    vm._register_stub(int(m_ptp_len.group(1), 16), 'PTP_LEN_FN', lambda u: 0x1FFFF8)

            rc_deep = vm.call_fn('drv_exercise_port_common_deep') & 0xFFFFFFFF
            self.assertEqual(rc_deep, 0, f'drv_exercise_port_common_deep failed at step {rc_deep}')

            for _ in range(6):
                vm.step_all_bg_tasks()
            vm.call_fn('drv_fault_loaded_resident')

            vm.dispatch_sys_event(vm.port['EVT_SHUTDOWN'], step_bg=True)
            for _ in range(16):
                vm.step_all_bg_tasks()


if __name__ == '__main__':
    unittest.main()
