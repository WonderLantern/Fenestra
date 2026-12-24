"""Regression tests for Phase-2A Critical R544 fixes (Wave 1A: R203, Wave 1B: R214)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _find_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    out = subprocess.check_output([nm, '-n', str(elf)], text=True)
    syms: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


R203_DRIVER_C = r"""
#include "fenestra_c110_capture_menu.h"
#include "fenestra_capture_service.h"
#include "fenestra_memory.h"
#include <stdint.h>

static FxC110CaptureMenu g_menu;
static uint8_t g_cfg_buf[sizeof(FxVideoConfigurationData) + FX_VIDEO_MAX_MODES * sizeof(FxVideoConfigurationMode)];
static FxPlatformOwner g_owner;

FxC110CaptureMenu *fx_c110_capture_menu(void) { return &g_menu; }
FxC110CaptureMenu *fx_c110_capture_create(void) { return &g_menu; }
int fx_c110_menu_modules_active(void) { return 1; }
FxResult fx_c110_capture_hooks_prepare(FxC110CaptureHooks *h, const void *c, uint32_t bytes) {
    (void)h; (void)c; (void)bytes; return FX_OK;
}
uint64_t fx_c110_original_capture_resolution(void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_lookup(const void *t, uint32_t a, uint32_t b, uint32_t c, uint32_t d) {
    (void)t; (void)a; (void)b; (void)c; (void)d; return 0u;
}
uint64_t fx_c110_original_capture_initialize(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_restart(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_build(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_job(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_properties(const uint32_t *a, const uint32_t *b, uint32_t c) {
    (void)a; (void)b; (void)c; return 0u;
}
uint64_t fx_c110_original_capture_property(uint32_t a, uint32_t b) { (void)a; (void)b; return 0u; }
uint64_t fx_c110_original_capture_quick_template(uint32_t a, uint32_t b) { (void)a; (void)b; return 0u; }
uint64_t fx_c110_original_capture_quick_control(uint32_t a) { (void)a; return 0u; }
uint64_t fx_c110_original_capture_quick_initialize(uint32_t id) {
    *(volatile uint32_t *)(uintptr_t)UINT64_C(0xa03546350) = id;
    *(volatile uint16_t *)(uintptr_t)UINT64_C(0xa03546354) = 17u;
    return 1u;
}
uint64_t fx_c110_original_capture_quick_current(void) { return 0u; }
uint64_t fx_c110_original_capture_quick_commit(void) { return 0u; }
uint64_t fx_c110_original_capture_deferred(const uint32_t *a, const uint32_t *b, uint32_t c) {
    (void)a; (void)b; (void)c; return 0u;
}

static void init_stock_quick_rom(void) {
    FxC110QuickControl *orig = (FxC110QuickControl *)(uintptr_t)UINT64_C(0xa02871398);
    orig->id = 0xd2u;
    orig->kind = 2u;
    orig->entries = UINT64_C(0xa0286a408);
    orig->count = 63u;
    FxC110QuickEntry *ents = (FxC110QuickEntry *)(uintptr_t)UINT64_C(0xa0286a408);
    memset(ents, 0, 63u * sizeof(*ents));
    ents[0].flags = 1u;
    ents[0].data = UINT64_C(0xa0289c000);
    ents[3].flags = 2u;
    ents[3].data = UINT64_C(0xa0289c050);

    FxC110QuickVariant *cap_var = (FxC110QuickVariant *)(uintptr_t)UINT64_C(0xa0289c000);
    memset(cap_var, 0, sizeof(*cap_var));
    cap_var->word[0] = UINT64_C(0xa0289c0c0);
    FxC110QuickWidget *cap_w = (FxC110QuickWidget *)(uintptr_t)UINT64_C(0xa0289c0c0);
    memset(cap_w, 0, sizeof(*cap_w));
    cap_w->count = 17u;
    cap_w->data = UINT64_C(0xa0289c108);

    FxC110QuickVariant *vars = (FxC110QuickVariant *)(uintptr_t)UINT64_C(0xa0289c050);
    memset(vars, 0, 2u * sizeof(*vars));
    vars[0].word[1] = UINT64_C(0xa0289c2a0);
    vars[1].word[1] = UINT64_C(0xa0289c658);

    FxC110QuickWidget *w0 = (FxC110QuickWidget *)(uintptr_t)UINT64_C(0xa0289c2a0);
    FxC110QuickWidget *w1 = (FxC110QuickWidget *)(uintptr_t)UINT64_C(0xa0289c658);
    memset(w0, 0, sizeof(*w0));
    memset(w1, 0, sizeof(*w1));
    w0->count = 17u; w0->data = UINT64_C(0xa0289ca10);
    w1->count = 17u; w1->data = UINT64_C(0xa0289cba8);
}

static void setup_modes(uint32_t count) {
    memset(&g_menu, 0, sizeof(g_menu));
    FxVideoConfigurationData *cfg = (FxVideoConfigurationData *)(void *)g_cfg_buf;
    memset(cfg, 0, sizeof(g_cfg_buf));
    cfg->abi = FX_VIDEO_CONFIGURATION_ABI;
    cfg->bytes = fx_video_configuration_bytes(count);
    cfg->count = count;
    for (uint32_t i = 0u; i < count; ++i) {
        cfg->modes[i].profile.mode_id = 0x100u + i;
        cfg->modes[i].quick_template = i % 17u;
        cfg->modes[i].native_codec = 1u;
        g_menu.hooks.profiles[i].mode_id = 0x100u + i;
    }
    g_menu.hooks.configuration = cfg;
    atomic_store(&g_menu.ready, 1u);
}

static void fill_control_canaries(void) {
    volatile uint32_t *ctrl = (volatile uint32_t *)(uintptr_t)UINT64_C(0xa03546350);
    for (uint32_t i = 0u; i < 0x300u / 4u; ++i) ctrl[i] = 0xDEADBEEFu;
}

uint32_t run_r203_suite(void) {
    init_stock_quick_rom();

    /* Attach resource first (cookie = (uintptr_t)&g_menu). */
    memset(&g_menu, 0, sizeof(g_menu));
    FxServiceRequest q;
    FxServiceReply a;
    uint64_t cookie = 0u;
    FxResult r = fx_c110_capture_resource(0, FX_RESOURCE_ATTACH, 0, &g_owner, 0u, &cookie, 0, 0);
    if (r != FX_OK) return 9u;

    /* 1) FX_VIDEO_QUERY must advertise <= 51 max_modes (exact 51 for CONTROL+0x228 boundary). */
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.arg[2] = FX_VIDEO_QUERY;
    r = fx_c110_capture_resource(0, FX_RESOURCE_CALL, 0, &g_owner, 0u, &cookie, &q, &a);
    if (r != FX_OK) return 10u;
    FxVideoConfigurationInfo info;
    memcpy(&info, a.data, sizeof(info));
    if (info.max_modes != 51u || a.value[3] != 51u) return 11u;

    /* 2) FX_VIDEO_BEGIN must reject 52 and 64 modes before allocation, and accept 51 modes. */
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.arg[2] = FX_VIDEO_BEGIN;
    q.arg[3] = fx_video_configuration_bytes(52u);
    r = fx_c110_capture_resource(0, FX_RESOURCE_CALL, 0, &g_owner, 0u, &cookie, &q, &a);
    if (r == FX_OK) return 20u;

    q.arg[3] = fx_video_configuration_bytes(64u);
    r = fx_c110_capture_resource(0, FX_RESOURCE_CALL, 0, &g_owner, 0u, &cookie, &q, &a);
    if (r == FX_OK) return 21u;

    q.arg[3] = fx_video_configuration_bytes(51u);
    r = fx_c110_capture_resource(0, FX_RESOURCE_CALL, 0, &g_owner, 0u, &cookie, &q, &a);
    if (r != FX_OK) return 22u;

    /* 3) Boundary MAX count=51 (17+51=68 entries -> 8+67*8=0x220..0x227): prepare & initialize succeed cleanly. */
    setup_modes(51u);
    if (!fx_c110_capture_quick_prepare()) return 30u;
    fill_control_canaries();
    *(volatile uintptr_t *)(uintptr_t)UINT64_C(0xa03546148) = (uintptr_t)&g_menu.quick.control;
    (void)fx_c110_capture_quick_initialize(0xd2u);
    if (atomic_load(&g_menu.hooks.fault) != 0u) return 31u;
    volatile uint32_t *ctrl = (volatile uint32_t *)(uintptr_t)UINT64_C(0xa03546350);
    if (*(volatile uint16_t *)(uintptr_t)UINT64_C(0xa03546354) != 68u) return 32u;
    /* Last entry i=67 sits at +0x220/+0x224; selection sits at +0x228/+0x22c (value 51); +0x230+ untouched. */
    if (ctrl[0x220u / 4u] != 67u || ctrl[0x224u / 4u] != 67u) return 33u;
    if (ctrl[0x228u / 4u] != 51u) return 34u;
    if (*(volatile uint16_t *)(uintptr_t)UINT64_C(0xa0354657c) != 51u) return 35u;
    for (uint32_t off = 0x230u; off < 0x2b0u; off += 4u) {
        if (ctrl[off / 4u] != 0xDEADBEEFu) return 36u;
    }

    /* 4) Overflow trigger count=52 and count=64: prepare must fail AND forced initialize must fault with 0 OOB writes. */
    uint32_t bad_counts[2] = {52u, 64u};
    for (uint32_t k = 0u; k < 2u; ++k) {
        setup_modes(bad_counts[k]);
        if (fx_c110_capture_quick_prepare() != 0) return 40u + k;
        /* Defense-in-depth: even if prepared were forced, initialize must refuse and never corrupt CONTROL+0x228+. */
        g_menu.quick.prepared = 1u;
        fill_control_canaries();
        *(volatile uintptr_t *)(uintptr_t)UINT64_C(0xa03546148) = (uintptr_t)&g_menu.quick.control;
        (void)fx_c110_capture_quick_initialize(0xd2u);
        if (atomic_load(&g_menu.hooks.fault) != (uint32_t)FX_INTEGRITY) return 50u + k;
        for (uint32_t off = 0x228u; off < 0x2b0u; off += 4u) {
            if (ctrl[off / 4u] != 0xDEADBEEFu) return 60u + k;
        }
    }
    return 0u;
}
"""


def _run_r203_unicorn() -> tuple[int, int]:
    import unicorn as uc_mod
    import unicorn.arm64_const as uc_arm64

    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    objcopy = _find_tool('llvm-objcopy')
    nm = _find_tool('llvm-nm')
    assert clang and lld and objcopy and nm

    with tempfile.TemporaryDirectory(prefix='fenestra-r203-') as tmp:
        td = Path(tmp)
        driver = td / 'driver.c'
        driver.write_text(R203_DRIVER_C, encoding='utf-8')
        sources = [
            driver,
            ROOT / 'src/platform/zr_c110/capture_menu.c',
            ROOT / 'src/platform/zr_c110/capture_quick.c',
            ROOT / 'src/video_configuration.c',
            ROOT / 'src/capture_profile.c',
            ROOT / 'src/records.c',
            ROOT / 'src/memory.c',
        ]
        objs: list[str] = []
        for i, src in enumerate(sources):
            obj = td / f'o{i}.o'
            comp = subprocess.run(
                [
                    clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                    '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src/platform/zr_c110'),
                    '-c', str(src), '-o', str(obj),
                ],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            if comp.returncode != 0:
                raise AssertionError(f'AArch64 compile failed for {src}: {comp.stderr}')
            objs.append(str(obj))

        ld_script = td / 'link.ld'
        ld_script.write_text(
            'SECTIONS {\n'
            '  . = 0x40000000;\n'
            '  .text : { *(.text*) }\n'
            '  .rodata : { *(.rodata*) }\n'
            '  .data : { *(.data*) }\n'
            '  .bss (NOLOAD) : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n'
            '}\n',
            encoding='ascii',
        )
        elf = td / 'r203.elf'
        raw_bin = td / 'r203.bin'
        subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
             '-e', 'run_r203_suite', '--undefined=run_r203_suite', *objs, '-o', str(elf)],
            cwd=ROOT, check=True, timeout=60,
        )
        subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
        syms = _nm_symbols(nm, elf)
        image = raw_bin.read_bytes()
        code_base = 0x40000000
        map_size = max(0x400000, ((syms['__bss_end'] - code_base) + 0xfff) & ~0xfff)

        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, map_size)
        uc.mem_write(code_base, image)
        # Stub page containing native allocator (0x40f41084) & free (0x40f410c4) -> RET instructions
        stub_page = 0x40f41000
        uc.mem_map(stub_page, 0x1000)
        ret_insn = struct.pack('<I', 0xd65f03c0)  # AArch64 RET
        uc.mem_write(0x40f41084, ret_insn)
        uc.mem_write(0x40f410c4, ret_insn)
        # Heap return buffer for native allocator
        heap_base = 0x70000000
        uc.mem_map(heap_base, 0x100000)
        alloc_calls = [0]

        def on_alloc(emu, address, size, user_data):
            alloc_calls[0] += 1
            emu.reg_write(uc_arm64.UC_ARM64_REG_X0, heap_base)

        uc.hook_add(uc_mod.UC_HOOK_CODE, on_alloc, begin=0x40f41084, end=0x40f41084)

        # Nikon stock quick descriptor RAM + live quick control RAM + owner state RAM
        uc.mem_map(0xa02860000, 0x40000)
        uc.mem_map(0xa03546000, 0x2000)
        uc.mem_map(0xa03df9000, 0x1000)

        stack_base = 0x60000000
        stop = 0x50000000
        uc.mem_map(stack_base, 0x40000)
        uc.mem_map(stop, 0x1000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x3e000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
        uc.emu_start(syms['run_r203_suite'], stop, count=5_000_000)
        return int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0)), alloc_calls[0]


class R544CriticalFixesTests(unittest.TestCase):
    def test_r203_zr_quick_selector_never_overlaps_control_0x228(self) -> None:
        if not (_find_tool('clang') and _find_tool('ld.lld') and _find_tool('llvm-objcopy') and _find_tool('llvm-nm')):
            self.skipTest('AArch64 clang/lld toolchain required')
        try:
            import unicorn  # noqa: F401
        except ImportError:
            self.skipTest('unicorn not installed')

        rc, alloc_calls = _run_r203_unicorn()
        self.assertEqual(rc, 0, f'R203 AArch64 Unicorn check failed with code {rc} (alloc_calls={alloc_calls})')
        self.assertEqual(alloc_calls, 1, f'Expected exactly 1 allocation (for 51 modes; 52 & 64 rejected), got {alloc_calls}')

    def test_r214_compact_ipc_dispatch_zeroes_request_tail_and_preserves_r353(self) -> None:
        """Wave 1B (R214 Core): prior FX_S_LOG stack bytes must never leak into q->data[q->bytes..]; R353 preserved."""
        clang = _find_tool('clang')
        if not clang:
            self.skipTest('clang required for host UBSan R214 test')

        host_c = r'''
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int g_backend_seen = 0;
static uint32_t g_backend_nonzero_tail = 0;

static FxResult probe_backend(void *ctx, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx;
    if (q->operation != FX_S_NATIVE) return FX_CAPABILITY;
    ++g_backend_seen;
    for (uint32_t i = q->bytes; i < FX_SERVICE_BYTES; ++i) {
        if (q->data[i] != 0u) {
            ++g_backend_nonzero_tail;
        }
    }
    const char *msg = "OK";
    memcpy(a->data, msg, 2u);
    a->bytes = 2u;
    a->value[0] = q->bytes;
    return FX_OK;
}

int main(void) {
    FxServiceOwner owner;
    memset(&owner, 0, sizeof(owner));
    FxServiceBackend backend;
    memset(&backend, 0, sizeof(backend));
    backend.call = probe_backend;
    fx_service_init(&owner, 1u, 1u, FX_SDK_QUERY | FX_SDK_NATIVE, backend);

    /* Step 1: Dispatch a 64-byte FX_S_LOG filled with 'X' (0x58) to poison dispatch's stack frame. */
    FxServiceRequest log_req;
    FxServiceReply log_rep;
    memset(&log_req, 0, sizeof(log_req));
    memset(&log_rep, 0xCC, sizeof(log_rep));
    log_req.sequence = 1u;
    log_req.generation = 1u;
    log_req.operation = FX_S_LOG;
    log_req.bytes = 64u;
    memset(log_req.data, 'X', 64u);
    if (fx_service_dispatch(&owner, &log_req, &log_rep) != FX_OK) return 2;

    /* Step 2: Dispatch a 13-byte FX_S_NATIVE request; caller zeroes byte 13, backend verifies full tail is 0. */
    FxServiceRequest nat_req;
    FxServiceReply nat_rep;
    memset(&nat_req, 0, sizeof(nat_req));
    memset(&nat_rep, 0xA5, sizeof(nat_rep));
    nat_req.sequence = 2u;
    nat_req.generation = 1u;
    nat_req.operation = FX_S_NATIVE;
    nat_req.arg[0] = 1u;
    nat_req.bytes = 13u;
    memcpy(nat_req.data, "original name", 13u);
    nat_req.data[13] = 0u;
    if (fx_service_dispatch(&owner, &nat_req, &nat_rep) != FX_OK) return 3;
    if (g_backend_seen != 1 || g_backend_nonzero_tail != 0u) {
        fprintf(stderr, "R214_TAIL_LEAK seen=%d nonzero=%u\n", g_backend_seen, g_backend_nonzero_tail);
        return 4;
    }
    if (nat_rep.bytes != 2u || memcmp(nat_rep.data, "OK", 2u) != 0) return 5;
    /* R353 invariant: caller-side reply trailing canaries remain untouched. */
    for (uint32_t i = 2u; i < FX_SERVICE_BYTES; ++i) {
        if (nat_rep.data[i] != 0xA5u) return 6;
    }

    /* Step 3 (R353 replay): mutating caller inactive suffix on sequence=2 replay still hits cached reply. */
    memset(nat_req.data + 13u, 'Z', 32u);
    FxServiceReply replay_rep;
    memset(&replay_rep, 0x5Au, sizeof(replay_rep));
    if (fx_service_dispatch(&owner, &nat_req, &replay_rep) != FX_OK) return 7;
    if (g_backend_seen != 1) return 8;
    if (replay_rep.bytes != 2u || memcmp(replay_rep.data, "OK", 2u) != 0) return 9;
    for (uint32_t i = 2u; i < FX_SERVICE_BYTES; ++i) {
        if (replay_rep.data[i] != 0x5Au) return 10;
    }
    puts("R214_HOST_OK");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fenestra-r214-host-') as tmp:
            td = Path(tmp)
            src = td / 'r214_host.c'
            exe = td / ('r214_host.exe' if os.name == 'nt' else 'r214_host')
            src.write_text(host_c, encoding='utf-8')
            comp = subprocess.run(
                [
                    clang, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=undefined', '-fsanitize-trap=undefined',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    str(src),
                    str(ROOT / 'src/services.c'),
                    str(ROOT / 'src/module.c'),
                    str(ROOT / 'src/sha256.c'),
                    str(ROOT / 'src/memory.c'),
                    '-o', str(exe),
                ],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, f'Compile failed: {comp.stderr}')
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, f'R214 host check failed (rc={run.returncode}): {run.stderr}')
            self.assertIn('R214_HOST_OK', run.stdout)

    def test_r214_zr_services_native_strlen_unicorn_after_dirty_log(self) -> None:
        """Wave 1B (R214 ZR AArch64): real src/services.c + zr_c110/services.c LOG->NATIVE strlen & direct dirty tail."""
        if not (_find_tool('clang') and _find_tool('ld.lld') and _find_tool('llvm-objcopy') and _find_tool('llvm-nm')):
            self.skipTest('AArch64 clang/lld toolchain required')
        try:
            import unicorn as uc_mod
            import unicorn.arm64_const as uc_arm64
        except ImportError:
            self.skipTest('unicorn not installed')

        r214_driver_c = r'''
#include "fenestra_services.h"
#include "fenestra_c110_services.h"
#include "fenestra_c110_display.h"
#include "fenestra_memory.h"
#include <stdint.h>

static FxC110Services g_zr;
static FxServiceOwner g_owner;

FxC110View fx_c110_current_view(void) { FxC110View v = {0}; return v; }
FxCapacityRegistry *fx_native_capacity_registry(void) { return 0; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; FxFileObserver o = {0}; return o; }
void fx_c110_services_init_minimal(void) { memset(&g_zr, 0, sizeof(g_zr)); }

uint32_t run_r214_suite(void) {
    fx_c110_services_init_minimal();
    memset(&g_owner, 0, sizeof(g_owner));
    FxServiceBackend backend;
    memset(&backend, 0, sizeof(backend));
    backend.context = &g_zr;
    backend.call = fx_c110_service_call;
    fx_service_init(&g_owner, 1u, 1u, FX_SDK_QUERY | FX_SDK_NATIVE, backend);

    /* 1) LOG with 64 'X' bytes poisons fx_service_dispatch stack slot for q.data[13]. */
    FxServiceRequest req;
    FxServiceReply rep;
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.sequence = 1u;
    req.generation = 1u;
    req.operation = FX_S_LOG;
    req.bytes = 64u;
    memset(req.data, 'X', 64u);
    if (fx_service_dispatch(&g_owner, &req, &rep) != FX_OK) return 2u;

    /* 2) Valid NATIVE strlen with bytes=13 ("original name" + caller NUL at [13]) MUST return FX_OK & value=13. */
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.sequence = 2u;
    req.generation = 1u;
    req.operation = FX_S_NATIVE;
    req.arg[0] = 1u;
    req.bytes = 13u;
    memcpy(req.data, "original name", 13u);
    req.data[13] = 0u;
    FxResult r = fx_service_dispatch(&g_owner, &req, &rep);
    if (r != FX_OK || rep.value[0] != 13u) return 10u + (uint32_t)r;

    /* 3) Direct backend call with dirty byte at q.data[q.bytes] must NOT read past active span -> FX_OK, len=13. */
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_NATIVE;
    req.arg[0] = 1u;
    req.bytes = 13u;
    memcpy(req.data, "original name", 13u);
    req.data[13] = 'Z';
    r = fx_c110_service_call(&g_zr, &req, &rep);
    if (r != FX_OK || rep.value[0] != 13u) return 40u;

    /* 4) Boundary: bytes == FX_SERVICE_BYTES must still return FX_ARGUMENT. */
    req.bytes = FX_SERVICE_BYTES;
    if (fx_c110_service_call(&g_zr, &req, &rep) != FX_ARGUMENT) return 50u;
    return 0u;
}
'''
        with tempfile.TemporaryDirectory(prefix='fenestra-r214-uc-') as tmp:
            td = Path(tmp)
            drv = td / 'r214_drv.c'
            drv.write_text(r214_driver_c, encoding='utf-8')
            sources = [
                drv,
                ROOT / 'src/services.c',
                ROOT / 'src/platform/zr_c110/services.c',
                ROOT / 'src/module.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
            ]
            objs: list[str] = []
            for i, src in enumerate(sources):
                obj = td / f'o{i}.o'
                comp = subprocess.run(
                    [
                        _find_tool('clang'), '--target=aarch64-none-elf', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror',
                        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                        '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                        '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                        '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                        '-I', str(ROOT / 'src/platform/zr_c110'),
                        '-c', str(src), '-o', str(obj),
                    ],
                    cwd=ROOT, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(comp.returncode, 0, f'Compile failed for {src}: {comp.stderr}')
                objs.append(str(obj))

            ld_script = td / 'link.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0x40000000;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data : { *(.data*) }\n'
                '  .bss (NOLOAD) : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n'
                '}\n',
                encoding='ascii',
            )
            elf = td / 'r214.elf'
            raw_bin = td / 'r214.bin'
            subprocess.run(
                [_find_tool('ld.lld'), '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '-e', 'run_r214_suite', '--undefined=run_r214_suite', *objs, '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([_find_tool('llvm-objcopy'), '-O', 'binary', str(elf), str(raw_bin)],
                           cwd=ROOT, check=True, timeout=60)
            syms = _nm_symbols(_find_tool('llvm-nm'), elf)
            image = raw_bin.read_bytes()
            code_base = 0x40000000
            map_size = max(0x400000, ((syms['__bss_end'] - code_base) + 0xfff) & ~0xfff)

            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, map_size)
            uc.mem_write(code_base, image)
            # Map FX_ZR_STRLEN (0x41486740) with RET + hook implementing real NUL-terminated strlen
            uc.mem_map(0x41486000, 0x1000)
            uc.mem_write(0x41486740, struct.pack('<I', 0xd65f03c0))
            strlen_calls = [0]

            def on_strlen(emu, address, size, user_data):
                strlen_calls[0] += 1
                ptr = emu.reg_read(uc_arm64.UC_ARM64_REG_X0)
                buf = emu.mem_read(ptr, 2048)
                nul = buf.find(0)
                emu.reg_write(uc_arm64.UC_ARM64_REG_X0, nul if nul >= 0 else 2048)

            uc.hook_add(uc_mod.UC_HOOK_CODE, on_strlen, begin=0x41486740, end=0x41486740)
            stack_base = 0x60000000
            stop = 0x50000000
            uc.mem_map(stack_base, 0x40000)
            uc.mem_map(stop, 0x1000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x3e000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
            uc.emu_start(syms['run_r214_suite'], stop, count=5_000_000)
            rc = int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))
            self.assertEqual(rc, 0, f'R214 ZR AArch64 Unicorn test failed with code {rc} (strlen_calls={strlen_calls[0]})')
            self.assertEqual(strlen_calls[0], 2)


if __name__ == '__main__':
    unittest.main()
