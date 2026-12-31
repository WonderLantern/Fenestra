"""Host C and preimage-inspector unit tests for the DataService NVM persistence guard,
boot-time-only activation lifecycle, and decoupled USB Debug contracts."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import inspect_nvm_guard as nvm_mod  # noqa: E402
from _native_runner import default_tmp_root
from platform_profiles import BASE  # noqa: E402


HOST_C_HARNESS = r"""
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS 1
#endif
#include "fenestra_nvm_guard.h"
#include <assert.h>
#include <stdint.h>

static int g_active = 0;
static int test_active(void) { return g_active; }

static int in_list(uint32_t id, const uint32_t *list, uint32_t count) {
    for (uint32_t i = 0u; i < count; ++i)
        if (list[i] == id) return 1;
    return 0;
}

static void check_target(const uint64_t *masks, uint32_t words, const uint32_t *ids, uint32_t count) {
    FxNvmGuard g = { test_active, masks, words, 0u };
    g_active = 0;
    for (uint32_t id = 0u; id <= words * 64u + 2u; ++id)
        assert(fx_nvm_guard_should_block(&g, id) == 0);
    g_active = 1;
    for (uint32_t id = 0u; id < words * 64u; ++id)
        assert(fx_nvm_guard_should_block(&g, id) == in_list(id, ids, count));
    assert(fx_nvm_guard_should_block(&g, words * 64u) == 0);
    assert(fx_nvm_guard_should_block(&g, 255u) == 0);
    assert(fx_nvm_guard_should_block(&g, UINT32_MAX) == 0);
    /* fail_closed_above=1 blocks IDs beyond mask_words*64 when active. */
    FxNvmGuard strict = { test_active, masks, words, 1u };
    assert(fx_nvm_guard_should_block(&strict, words * 64u) == 1);
    assert(fx_nvm_guard_should_block(&strict, UINT32_MAX) == 1);
}

int main(void) {
    const uint64_t all_ones[2] = { UINT64_MAX, UINT64_MAX };
    FxNvmGuard no_cb = { 0, all_ones, 2u, 1u };
    assert(fx_nvm_guard_should_block(0, 0x11u) == 0);
    assert(fx_nvm_guard_should_block(&no_cb, 0x11u) == 0);

    const uint32_t zr_ids[] = { 0x03u, 0x08u, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x12u, 0x4eu, 0x51u, 0x57u, 0x59u };
    const uint32_t z9_ids[] = { 0x07u, 0x0du, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x4bu, 0x4fu, 0x53u };
    const uint32_t z63_ids[] = { 0x07u, 0x0du, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x4cu, 0x4fu, 0x54u, 0x56u, 0x58u };
    const uint64_t zr_masks[2] = { UINT64_C(0x000000000007c108), UINT64_C(0x0000000002824000) };
    const uint64_t z9_masks[2] = { UINT64_C(0x000000000003e080), UINT64_C(0x0000000000088800) };
    const uint64_t z63_masks[2] = { UINT64_C(0x000000000003e080), UINT64_C(0x0000000001509000) };
    check_target(zr_masks, 2u, zr_ids, 11u);
    check_target(z9_masks, 2u, z9_ids, 9u);
    check_target(z63_masks, 2u, z63_ids, 11u);

    /* Multi-word (>128) block IDs work without ABI change. */
    const uint32_t wide_ids[] = { 1u, 130u, 257u };
    const uint64_t wide_masks[5] = { UINT64_C(1) << 1, 0u, UINT64_C(1) << 2, 0u, UINT64_C(1) << 1 };
    check_target(wide_masks, 5u, wide_ids, 3u);
    return 0;
}
"""


def find_compiler() -> str | None:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    return None


def make_synthetic_image(target: str) -> bytearray:
    spec = nvm_mod.SPECS[target]
    max_end = max(
        spec['write_schema_site'] + 16,
        spec['read_schema_site'] + 16,
        spec['write_block_site'] + 16,
        spec['read_block_site'] + 16,
        spec['erase_block_site'] + 16,
        spec['block_table'] + spec['block_table_count'] * 0x20,
    ) - BASE
    buf = bytearray(max_end)
    for prefix in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
        off = spec[f'{prefix}_site'] - BASE
        buf[off:off + 16] = bytes.fromhex(spec[f'{prefix}_sig'])
    tbl_off = spec['block_table'] - BASE
    for idx, bid in enumerate(spec['block_ids']):
        struct.pack_into('<QQQQ', buf, tbl_off + (idx + 1) * 0x20, bid, 0xa03f00000 + idx * 0x100, 0x100, 0)
    return buf


class NvmGuardTests(unittest.TestCase):
    def test_host_c_mask_evaluation(self) -> None:
        cc = find_compiler()
        if not cc:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('no host C compiler on PATH')
            self.skipTest('no host C compiler on PATH')
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            harness = tmp_path / 'test_nvm.c'
            exe = tmp_path / ('test_nvm.exe' if os.name == 'nt' else 'test_nvm')
            harness.write_text(HOST_C_HARNESS, encoding='ascii')
            cmd = [
                cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-D_CRT_SECURE_NO_WARNINGS',
                '-I', str(ROOT / 'include'),
                str(ROOT / 'src' / 'nvm_guard.c'), str(harness),
                '-o', str(exe),
            ]
            subprocess.run(cmd, check=True, cwd=ROOT)
            subprocess.run([str(exe)], check=True, cwd=ROOT)

    def test_block_id_masks_and_range_validation(self) -> None:
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['zr-c110']['block_ids']),
                         (0x000000000007c108, 0x0000000002824000))
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['z9-c532']['block_ids']),
                         (0x000000000003e080, 0x0000000000088800))
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['z63-c201']['block_ids']),
                         (0x000000000003e080, 0x0000000001509000))
        with self.assertRaises(ValueError):
            nvm_mod.block_id_masks((0,))
        self.assertEqual(nvm_mod.block_id_masks((128,)), (0, 0, 1))
        with self.assertRaises(ValueError):
            nvm_mod.block_id_masks((nvm_mod.MAX_BLOCK_ID,))
        with self.assertRaises(ValueError):
            nvm_mod.inspect_nvm_guard('unknown-target', b'')

    def test_inspector_preimage_and_table_mismatch_rejected(self) -> None:
        for target in ('zr-c110', 'z9-c532', 'z63-c201'):
            spec = nvm_mod.SPECS[target]
            img = make_synthetic_image(target)
            res = nvm_mod.inspect_nvm_guard(target, bytes(img))
            self.assertEqual(
                (res['mask_lo'], res['mask_hi']),
                nvm_mod.block_id_masks(spec['block_ids']),
            )
            for prefix in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
                bad = bytearray(img)
                bad[spec[f'{prefix}_site'] - BASE + 4] ^= 0x01
                with self.assertRaises(ValueError):
                    nvm_mod.inspect_nvm_guard(target, bytes(bad))
            # Adding an unreviewed persistent DataService block ID fails closed.
            extra = bytearray(img)
            tbl_off = spec['block_table'] - BASE
            struct.pack_into('<QQQQ', extra, tbl_off + 0x40 * 0x20, 0x2a, 0xa04000000, 0x40, 0)
            with self.assertRaises(ValueError):
                nvm_mod.inspect_nvm_guard(target, bytes(extra))
            # Dropping an expected persistent block ID fails closed.
            missing = bytearray(img)
            struct.pack_into('<QQQQ', missing, tbl_off + 0x20, 0, 0, 0, 0)
            with self.assertRaises(ValueError):
                nvm_mod.inspect_nvm_guard(target, bytes(missing))

    def test_boot_only_and_usb_decoupling_contracts(self) -> None:
        for sub in ('include', 'src'):
            for p in (ROOT / sub).rglob('*'):
                if p.suffix in ('.c', '.h'):
                    # test-quality: allow-static-contract (removed legacy FX_START_ACTIVATE/FX_BOOT_ACTIVATE symbols)
                    text = p.read_text(encoding='utf-8')
                    self.assertNotIn('FX_START_ACTIVATE', text, f'stale FX_START_ACTIVATE in {p}')
                    self.assertNotIn('FX_BOOT_ACTIVATE', text, f'stale FX_BOOT_ACTIVATE in {p}')

    def test_three_port_latch_fail_closed_and_ptp_decoupling_c(self) -> None:
        """Compile unmodified src/platform/common/port_state.c to test fx_port_nvm_guard_latch & fx_port_menu_ptp_active."""
        from _native_runner import asan_exec_prefix, ensure_gcc_ready, run_cmd, to_runner_path
        ensure_gcc_ready(self)
        profile_h = (
            '#ifndef FX_PLATFORM_PORT_PROFILE_H\n#define FX_PLATFORM_PORT_PROFILE_H\n'
            '#include <stdint.h>\n'
            'extern int32_t test_delay(uint32_t ms);\n'
            'extern void *test_alloc(uint32_t n, uint32_t f);\n'
            'extern void test_free(void *p);\n'
            '#define FX_TARGET_MODEL "TestCam"\n#define FX_TARGET_VERSION "C 1.00"\n'
            '#define FX_TARGET_RECORD_IDENTITY 1u\n#define FX_PORT_PTP_VERSION_CODE 1u\n'
            '#define FX_PORT_DDR_MIN UINT64_C(0x1000)\n#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)\n'
            '#define FX_PORT_SETUP_PAGE_ID 708u\n'
            '#define FX_PORT_SETUP_DESCRIPTOR 0u\n#define FX_PORT_PAGE_ROOTS 0u\n'
            '#define FX_PORT_MENU_NAV_TABLE 0u\n#define FX_PORT_MENU_STAY_SELECTOR 0u\n'
            '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n#define FX_PORT_STOCK_TEXT_COUNT 3200u\n'
            '#define FX_PORT_STOCK_LANGUAGE_COUNT 29u\n'
            '#define FX_PORT_HEAP_ALLOCATE ((uintptr_t)test_alloc)\n'
            '#define FX_PORT_HEAP_RELEASE ((uintptr_t)test_free)\n'
            '#define FX_PORT_TASK_DELAY ((uintptr_t)test_delay)\n'
            '#endif\n'
        )
        harness = r"""
#include "port_state.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_startup_service.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxStartupService g_startup;
static FxPortHal g_hal = { .menu = { .state_magic = 0x46505453u } };
static int g_rc = FX_OK, g_calls = 0;

int32_t test_delay(uint32_t ms) { (void)ms; return 0; }
void *test_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
void test_free(void *p) { free(p); }
uintptr_t fx_card_port_state_get(void) { return (uintptr_t)&g_state; }
uintptr_t fx_card_port_state_publish(uintptr_t c) { return c; }
int fx_card_port_nvm_on_latch(void) { ++g_calls; return g_rc; }
void *fx_core_subsys(FxCoreRuntime *r, uint32_t sub) { (void)r; return sub == FX_CORE_SUB_STARTUP ? &g_startup : NULL; }
FxModuleBus *fx_core_module_bus(void) { return NULL; }
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; if (o) *o = 0; return NULL; }
void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }
void fx_core_image_bounds(FxImageBounds *b) { if (b) memset(b, 0, sizeof(*b)); }
void fx_observation_init(FxObservation *o) { (void)o; }
FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *f) { (void)io; (void)f; return FX_OK; }
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *reg, const void *b, size_t n) { (void)r;(void)reg;(void)b;(void)n; return FX_OK; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *c) { (void)c; FxFileObserver o = {0}; return o; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t f) { (void)r;(void)f; return 0; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return ""; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
void fx_worker_wait_signal(void *w) { (void)w; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return ""; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) { (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }
void fx_port_ptp_init(FxPtp *p) { (void)p; }
FxResult fx_port_start_modules(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_health(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_stop(void *c, uint32_t e) { (void)c;(void)e; return FX_OK; }
uint64_t fx_port_startup_token(void *c) { (void)c; return 0u; }
FxResult fx_native_apps_flush_native(void) { return FX_OK; }
FxResult fx_native_ui_flush_owner(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m;(void)b; }
void fx_startup_service_init(FxStartupService *s, uint32_t id, FxStartupBackend b) { (void)s;(void)id;(void)b; }
const FxNativeDisplayProfile fx_native_display_profile = {0};
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};
const FxNativeFontProfile fx_port_font_profile = {0};
const FxNativePtpProfile fx_native_ptp_profile = {0};
const FxNativeLinuxProfile fx_native_linux_profile = {0};
const FxNativeRtosProfile fx_native_rtos_profile = {0};
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return NULL; }
static FxPortBoardProfile g_board = {
    .ddr_min = UINT64_C(0x1000),
    .ddr_max = UINT64_C(0x7fffffffffff),
    .heap_allocate = (uintptr_t)test_alloc,
    .heap_release = (uintptr_t)test_free,
    .task_delay = (uintptr_t)test_delay,
};
static const FxPortNvmSpec g_nvm = {0};
const FxPortServicesV4 fx_port_services = { .hal = &g_hal, .board = &g_board, .nvm = &g_nvm };
const FxPortServicesV4 *fx_core_services(void) { return &fx_port_services; }
const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_startup, 0, sizeof(g_startup));
    g_state.magic = g_hal.menu.state_magic;
    atomic_store(&g_state.installed, 1u);

    /* USB PTP active must be decoupled from module activation (activation==0 still active!). */
    atomic_store(&g_state.activation, 0u);
    assert(fx_port_menu_ptp_active() == 1);
    (void)fx_startup_service_begin_shutdown(&g_startup);
    assert(fx_port_menu_ptp_active() == 0);

    /* NVM guard latch fails closed on FX_BUSY / FX_IO and latches once on FX_OK. */
    atomic_store(&g_state.nvm_guard_latched, 0u); g_calls = 0;
    g_rc = FX_BUSY; assert(fx_port_nvm_guard_latch() == FX_BUSY);
    assert(atomic_load(&g_state.nvm_guard_latched) == 0u && g_calls == 1 && !fx_port_nvm_guard_active());
    g_rc = FX_IO; assert(fx_port_nvm_guard_latch() == FX_IO);
    assert(atomic_load(&g_state.nvm_guard_latched) == 0u && g_calls == 2 && !fx_port_nvm_guard_active());
    g_rc = FX_OK; assert(fx_port_nvm_guard_latch() == FX_OK);
    assert(atomic_load(&g_state.nvm_guard_latched) == 1u && g_calls == 3 && fx_port_nvm_guard_active());
    g_rc = FX_IO; assert(fx_port_nvm_guard_latch() == FX_OK);
    assert(atomic_load(&g_state.nvm_guard_latched) == 1u && g_calls == 3);
    puts("PORT_STATE_NVM_PTP_OK");
    return 0;
}
"""
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='nvm-latch-ps-', dir=tmp_root) as tmp:
            td = Path(tmp)
            (td / 'platform_port_profile.h').write_text(profile_h, encoding='ascii', newline='\n')
            src = td / 't.c'
            src.write_text(harness, encoding='utf-8', newline='\n')
            exe = td / 't_san'
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-DFX_CARD_PORT_INPUTS=1',
                '-I', to_runner_path(td), '-I', to_runner_path(ROOT / 'src/platform/common'),
                '-I', to_runner_path(ROOT / 'include'), '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_state.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            run = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, f'run failed:\n{run.stdout}\n{run.stderr}')
            self.assertIn('PORT_STATE_NVM_PTP_OK', run.stdout)


if __name__ == '__main__':
    unittest.main()
