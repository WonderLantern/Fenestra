"""Regression tests for loader mount/throttling, shutdown/cancel lifecycle, and Virtual NVM IO lock."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

from platform_profiles import PROFILES


def _find_c_compiler() -> str | None:
    return shutil.which('clang') or shutil.which('gcc')


def _require_aarch64_unicorn(tc: unittest.TestCase):
    clang = shutil.which('clang')
    lld = shutil.which('ld.lld')
    nm = shutil.which('llvm-nm')
    objcopy = shutil.which('llvm-objcopy')
    if not all((clang, lld, nm, objcopy)):
        tc.skipTest('LLVM clang/ld.lld/llvm-nm/llvm-objcopy required for AArch64 Unicorn test')
    try:
        import unicorn
        from unicorn import arm64_const
    except ImportError as exc:
        tc.skipTest(f'unicorn required for AArch64 execution test: {exc}')
    return clang, lld, nm, objcopy, unicorn, arm64_const


def _nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    out = subprocess.check_output([nm, '--defined-only', str(elf)], cwd=ROOT, text=True)
    syms: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


class LoaderLifecycleTests(unittest.TestCase):
    def test_card_boot_mount_pending_0x80001005_aarch64(self):
        """Real src/card_boot_native.c in Unicorn: 0x80001005 -> PENDING, unknown -> FAILED, 0 -> READY."""
        clang, lld, nm, objcopy, uc_mod, uc_arm64 = _require_aarch64_unicorn(self)
        build_dir = ROOT / 'build'
        build_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='mount-state-uc-', dir=build_dir) as tmp:
            folder = Path(tmp)
            profile_h = folder / 'card_boot_profile.h'
            profile_h.write_text(
                '#include <stdint.h>\n'
                '#define FX_BOOT_DRIVE \'A\'\n'
                '#define FX_BOOT_MAX_DRIVE_INDEX 7u\n'
                '#define FX_BOOT_DRIVE_INDEX UINT64_C(0x50001000)\n'
                '#define FX_BOOT_DRIVE_STATUS UINT64_C(0x50001010)\n'
                '#define FX_BOOT_DELAY UINT64_C(0x50001020)\n'
                '#define FX_BOOT_ALLOCATE UINT64_C(0x50001030)\n'
                '#define FX_BOOT_FREE UINT64_C(0x50001040)\n'
                '#define FX_BOOT_OPEN UINT64_C(0x50001050)\n'
                '#define FX_BOOT_READ UINT64_C(0x50001060)\n'
                '#define FX_BOOT_CLOSE UINT64_C(0x50001070)\n'
                '#define FX_BOOT_MAP UINT64_C(0x50001080)\n'
                '#define FX_BOOT_UNMAP UINT64_C(0x50001090)\n'
                '#define FX_BOOT_ATTRIBUTES UINT64_C(0x500010a0)\n'
                '#define FX_BOOT_INVALIDATE_ALL UINT64_C(0x500010b0)\n'
                '#define FX_BOOT_MMU_CONTEXT UINT64_C(0x50002000)\n'
                '#define FX_BOOT_TARGET "P_TEST"\n'
                '#define FX_BOOT_PAYLOAD_PATH "A:\\\\FENESTRA\\\\BOOT.BIN"\n'
                'static const uint8_t fx_boot_application_sha[32] = {0};\n',
                encoding='ascii',
            )
            obj = folder / 'card_boot_native.o'
            mem_obj = folder / 'memory.o'
            for src, out_obj in ((ROOT / 'src/card_boot_native.c', obj), (ROOT / 'src/memory.c', mem_obj)):
                subprocess.run(
                    [clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                     '-Wconversion', '-Wshadow', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                     '-mstrict-align', '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                     '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                     '-I', str(folder), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                     '-c', str(src), '-o', str(out_obj)],
                    cwd=ROOT, check=True, timeout=60,
                )
            ld_script = folder / 'link.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0x40000000;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data : { *(.data*) }\n'
                '  .bss : { *(.bss*) *(COMMON) }\n'
                '}\n',
                encoding='ascii',
            )
            elf = folder / 'test.elf'
            raw_bin = folder / 'test.bin'
            subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '--undefined=fx_card_boot_mount_state', str(obj), str(mem_obj), '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
            syms = _nm_symbols(nm, elf)
            entry = syms['fx_card_boot_mount_state']
            image = raw_bin.read_bytes()

            code_base = 0x40000000
            stack_base = 0x60000000
            stub_base = 0x50001000
            stop = stub_base + 0x200
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, max(0x10000, (len(image) + 0xfff) & ~0xfff))
            uc.mem_write(code_base, image)
            uc.mem_map(stack_base, 0x10000)
            uc.mem_map(stub_base, 0x2000)

            state = {'drive': 0, 'status': 0, 'spec': b'', 'status_calls': 0}

            def hook_code(u, pc, _size, _data):
                if pc == 0x50001000:  # FX_BOOT_DRIVE_INDEX(spec)
                    ptr = u.reg_read(uc_arm64.UC_ARM64_REG_X0)
                    state['spec'] = bytes(u.mem_read(ptr, 3))
                    u.reg_write(uc_arm64.UC_ARM64_REG_X0, state['drive'])
                    u.reg_write(uc_arm64.UC_ARM64_REG_PC, u.reg_read(uc_arm64.UC_ARM64_REG_X30))
                elif pc == 0x50001010:  # FX_BOOT_DRIVE_STATUS(drive)
                    state['status_calls'] += 1
                    u.reg_write(uc_arm64.UC_ARM64_REG_X0, state['status'])
                    u.reg_write(uc_arm64.UC_ARM64_REG_PC, u.reg_read(uc_arm64.UC_ARM64_REG_X30))

            uc.hook_add(uc_mod.UC_HOOK_CODE, hook_code, begin=0x50001000, end=0x50001020)

            def call(drive: int, status: int) -> int:
                state['drive'] = drive
                state['status'] = status
                state['spec'] = b''
                state['status_calls'] = 0
                uc.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0xe000)
                uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
                uc.emu_start(entry, stop, count=2000)
                self.assertEqual(state['spec'], b'A:\x00')
                return int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))

            # FxCardMountState: PENDING=0, READY=1, FAILED=2
            self.assertEqual(call(0, 0x0), 1)
            self.assertEqual(state['status_calls'], 1)
            for pending in (0x80001002, 0x80001003, 0x80001005):
                self.assertEqual(call(0, pending), 0, hex(pending))
                self.assertEqual(state['status_calls'], 1)
            for failed in (0x80001004, 0x80001006, 0xdeadbeef):
                self.assertEqual(call(0, failed), 2, hex(failed))
                self.assertEqual(state['status_calls'], 1)
            for bad_drive in (0x80000001, 8):
                self.assertEqual(call(bad_drive, 0), 0, hex(bad_drive))
                self.assertEqual(state['status_calls'], 0)

    def test_read_body_throttling_errors_and_clock_rollback(self):
        """Real src/card_payload.c: <=2 clock/chunk, mount every 8 chunks, immediate read error & final check."""
        compiler = _find_c_compiler()
        if not compiler:
            self.skipTest('no host C compiler on PATH')
        build_dir = ROOT / 'build'
        build_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='payload-throttle-', dir=build_dir) as tmp:
            folder = Path(tmp)
            harness = folder / 'harness.c'
            harness.write_text(
                '#include "fenestra_card_payload.h"\n'
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'enum { CHUNK = 65536u, CHUNKS = 18u, BODY = CHUNK * CHUNKS };\n'
                'typedef struct {\n'
                '    uint8_t *file;\n'
                '    uint32_t total, pos, read_calls, clock_calls, mount_calls, body_clock, body_mount;\n'
                '    int in_body, fail_read_at, fail_mount_at_chunk, accepted, closed;\n'
                '    int backwards_clock_at;\n'
                '    uint64_t now;\n'
                '    uint32_t mount_seq[64];\n'
                '    uint32_t mount_seq_n;\n'
                '} Fix;\n'
                'static uint64_t clk(void *ctx) {\n'
                '    Fix *f = ctx;\n'
                '    ++f->clock_calls;\n'
                '    if (f->in_body) ++f->body_clock;\n'
                '    if (f->backwards_clock_at > 0 && (int)f->read_calls == f->backwards_clock_at) {\n'
                '        f->backwards_clock_at = -1;\n'
                '        return 50u;\n'
                '    }\n'
                '    return f->now;\n'
                '}\n'
                'static FxCardMountState mnt(void *ctx) {\n'
                '    Fix *f = ctx;\n'
                '    ++f->mount_calls;\n'
                '    if (f->in_body) {\n'
                '        if (f->mount_seq_n < 64u) f->mount_seq[f->mount_seq_n++] = f->read_calls;\n'
                '        ++f->body_mount;\n'
                '    }\n'
                '    if (f->fail_mount_at_chunk >= 0 && (int)f->read_calls >= f->fail_mount_at_chunk)\n'
                '        return FX_CARD_MOUNT_FAILED;\n'
                '    return FX_CARD_MOUNT_READY;\n'
                '}\n'
                'static FxResult wait_ms(void *ctx, uint32_t ms) { ((Fix *)ctx)->now += ms; return FX_OK; }\n'
                'static void *alloc_fn(void *ctx, uint32_t n) { (void)ctx; return malloc(n); }\n'
                'static void free_fn(void *ctx, void *p) { (void)ctx; free(p); }\n'
                'static int32_t open_fn(void *ctx, const char *p, uint32_t m) {\n'
                '    (void)p; (void)m; ((Fix *)ctx)->in_body = 1; return 1;\n'
                '}\n'
                'static uint32_t read_fn(void *ctx, int32_t fd, void *buf, uint32_t cap, uint32_t *out) {\n'
                '    Fix *f = ctx; assert(fd == 1);\n'
                '    uint32_t idx = f->read_calls++;\n'
                '    if (f->fail_read_at >= 0 && (int)idx == f->fail_read_at) { *out = 0u; return 1u; }\n'
                '    uint32_t rem = f->total - f->pos;\n'
                '    uint32_t take = rem > cap ? cap : rem;\n'
                '    if (take) memcpy(buf, f->file + f->pos, take);\n'
                '    f->pos += take; *out = take; f->now += 5u;\n'
                '    return 0u;\n'
                '}\n'
                'static uint32_t close_fn(void *ctx, int32_t fd) {\n'
                '    Fix *f = ctx; assert(fd == 1); f->in_body = 0; ++f->closed; return 0u;\n'
                '}\n'
                'static FxResult accept_fn(void *ctx, const void *buf, uint32_t len) {\n'
                '    Fix *f = ctx; (void)buf; assert(len == f->total); ++f->accepted; return FX_OK;\n'
                '}\n'
                'static FxResult run(Fix *f) {\n'
                '    FxCardBootIO io = {.context = f, .mount_state = mnt, .clock_ms = clk, .wait_ms = wait_ms,\n'
                '        .allocate = alloc_fn, .release = free_fn,\n'
                '        .files = {.context = f, .open = open_fn, .read = read_fn, .close = close_fn},\n'
                '        .missing_file_error = UINT32_C(0x80000010)};\n'
                '    return fx_card_boot_read(&io, "A:\\\\FENESTRA\\\\BOOT.BIN", 64u, f->total + CHUNK, 100u, 5000u, accept_fn, f);\n'
                '}\n'
                'int main(void) {\n'
                '    uint32_t total = BODY;\n'
                '    uint8_t *data = calloc(1u, total);\n'
                '    assert(data);\n'
                '    /* 1. Happy path: 18 data chunks + 1 EOF read = 19 read() calls */\n'
                '    Fix f = {.file = data, .total = total, .now = 1000u, .fail_read_at = -1, .fail_mount_at_chunk = -1, .backwards_clock_at = -1};\n'
                '    assert(run(&f) == FX_OK && f.accepted == 1 && f.closed == 1);\n'
                '    assert(f.read_calls == CHUNKS + 1u);\n'
                '    /* <= 2 clock calls per chunk plus 1 initial clock before open/read_body */\n'
                '    assert(f.body_clock <= 2u * f.read_calls + 1u);\n'
                '    /* mount_state inside read_body fires only on i = 0, 8, 16 */\n'
                '    assert(f.body_mount == 3u && f.mount_seq[0] == 0u && f.mount_seq[1] == 8u && f.mount_seq[2] == 16u);\n'
                '    /* 2. Read error on chunk 3 (non-multiple of 8) aborts immediately */\n'
                '    f = (Fix){.file = data, .total = total, .now = 1000u, .fail_read_at = 3, .fail_mount_at_chunk = -1, .backwards_clock_at = -1};\n'
                '    assert(run(&f) == FX_IO && f.read_calls == 4u && f.accepted == 0 && f.closed == 1);\n'
                '    /* 3. Unmount at chunk 11 (between throttled checks) still caught before accept() */\n'
                '    f = (Fix){.file = data, .total = total, .now = 1000u, .fail_read_at = -1, .fail_mount_at_chunk = 11, .backwards_clock_at = -1};\n'
                '    assert(run(&f) == FX_IO && f.accepted == 0 && f.closed == 1);\n'
                '    /* 4. Backwards clock sample does not underflow or trigger false timeout */\n'
                '    f = (Fix){.file = data, .total = total, .now = 1000u, .fail_read_at = -1, .fail_mount_at_chunk = -1, .backwards_clock_at = 5};\n'
                '    assert(run(&f) == FX_OK && f.accepted == 1 && f.closed == 1);\n'
                '    free(data);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder / 'payload_throttle.exe'
            subprocess.run(
                [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 str(harness), str(ROOT / 'src/card_payload.c'), str(ROOT / 'src/memory.c'),
                 '-o', str(binary)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([str(binary)], cwd=ROOT, check=True, timeout=15)

    def test_zr_startup_shutdown_cancel_lifecycle_aarch64(self):
        """Real src/platform/zr_c110/startup.c in Unicorn: publish guard, no post-shutdown spin, cancel, 2nd shutdown."""
        clang, lld, nm, objcopy, uc_mod, uc_arm64 = _require_aarch64_unicorn(self)
        build_dir = ROOT / 'build'
        build_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='startup-uc-', dir=build_dir) as tmp:
            folder = Path(tmp)
            port_h = folder / 'platform_port_profile.h'
            port_h.write_text(
                '#include <stdint.h>\n'
                '#define FX_TARGET_RECORD_IDENTITY 110u\n'
                '#define FX_PORT_TASK_CREATE UINT64_C(0x50001000)\n'
                '#define FX_PORT_TASK_RESUME UINT64_C(0x50001010)\n'
                '#define FX_PORT_TASK_DELAY UINT64_C(0x50001020)\n'
                '#define FX_PORT_EVT_CREATE_2ND 1u\n'
                '#define FX_PORT_EVT_INIT_2ND 6u\n'
                '#define FX_PORT_EVT_SHUTDOWN 8u\n'
                '#define FX_PORT_EVT_SHUTDOWN_CANCEL 9u\n'
                '#define FX_PORT_EVT_ALL_APP_READY 18u\n'
                '#define FX_PORT_EVT_APP_READY_SYNC 19u\n'
                '#define FX_PORT_EVT_APP_READY 20u\n'
                '#define FX_PORT_EVT_CARD_MOUNT 25u\n',
                encoding='ascii',
            )
            driver_c = folder / 'driver.c'
            driver_c.write_text(
                '#include "fenestra_c110_startup.h"\n'
                '#include "fenestra_nvm_guard.h"\n'
                '#include "fenestra_ptp.h"\n'
                '#include "fenestra_c110_rtos.h"\n'
                '#include "fenestra_memory.h"\n'
                'static uint32_t g_refresh, g_nvm_forced, g_nvm_unforced, g_mounted, g_stop_calls, g_clean_calls, g_clean_ep_set, g_clean_ep_cleared;\n'
                'static int g_nvm_rc;\n'
                'static uint32_t g_sys_events[8], g_sys_before[8], g_sys_n;\n'
                'static FxC110Startup g_s;\n'
                'static void fake_refresh(void *ctx) { (void)ctx; ++g_refresh; }\n'
                'static uint32_t fake_core_phase(void *ctx) { (void)ctx; return 2u; }\n'
                'static int fake_stop(void *ctx) { (void)ctx; ++g_stop_calls; return 1; }\n'
                'static FxResult fake_activate(void *ctx, uint32_t act) { (void)ctx; (void)act; return FX_OK; }\n'
                'void fx_c110_startup_files(FxC110Startup *s) { (void)s; }\n'
                'void fx_c110_menu_try_attach(void) {}\n'
                'void fx_c110_menu_system_event(uint32_t ev, int before) {\n'
                '    if (g_sys_n < 8u) { g_sys_events[g_sys_n] = ev; g_sys_before[g_sys_n] = (uint32_t)before; ++g_sys_n; }\n'
                '}\n'
                'int fx_c110_menu_nvm_poll(int force) {\n'
                '    if (force) ++g_nvm_forced; else ++g_nvm_unforced;\n'
                '    return g_nvm_rc;\n'
                '}\n'
                'void fx_c110_ptp_poll(struct FxC110Demo *d) { (void)d; }\n'
                'int fx_c110_ptp_quiesced(void) { return 1; }\n'
                'struct FxC110Demo *fx_c110_menu_demo(void) { return 0; }\n'
                'FxPtp *fx_c110_menu_ptp(void) { return 0; }\n'
                'int fx_c110_menu_ptp_active(void) { return 0; }\n'
                'int fx_port_nvm_guard_active(void) { return 0; }\n'
                'int fx_card_port_boot_aborted(void) { return 1; }\n'
                'int fx_card_port_card_mounted(void) { return (int)g_mounted; }\n'
                'uint32_t fx_card_port_nvm_status(int c) { (void)c; return 0u; }\n'
                'void fx_card_port_wait_boot(void) {}\n'
                'void fx_card_port_notify_shutdown(void) {}\n'
                'void fx_card_port_cancel_shutdown(void) {}\n'
                'uint64_t fx_c110_system_original(void *e, uint32_t s) { (void)e; (void)s; return 0x42u; }\n'
                'void fx_startup_init_profile(FxStartup *j, int c, uint32_t id) {\n'
                '    (void)c; j->phase = FX_STARTUP_READY; j->record_identity = id;\n'
                '}\n'
                'FxResult fx_startup_inspect(FxStartup *j, const FxStartupIO *io) { (void)j; (void)io; return FX_OK; }\n'
                'FxResult fx_startup_arm(FxStartup *j, const FxStartupIO *io, uint64_t t) { (void)j; (void)io; (void)t; return FX_OK; }\n'
                'FxResult fx_startup_configure(FxStartup *j, const FxStartupIO *io, uint32_t d) { (void)j; (void)io; (void)d; return FX_OK; }\n'
                'FxResult fx_startup_reset(FxStartup *j, const FxStartupIO *io, uint32_t d) { (void)j; (void)io; (void)d; return FX_OK; }\n'
                'FxResult fx_startup_clean_shutdown(FxStartup *j, const FxStartupIO *io, int c) { (void)io; (void)c; ++g_clean_calls; j->phase = FX_STARTUP_STOPPED; return FX_OK; }\n'
                'void fx_startup_files_set_clean_epoch(const FxStartupIO *io, uint32_t ep) { (void)io; if (ep) g_clean_ep_set = ep; else g_clean_ep_cleared = 1u; }\n'
                'void fx_startup_running(FxStartup *j) { j->phase = FX_STARTUP_RUNNING; }\n'
                '#include "platform/zr_c110/startup.c"\n'
                'void test_reset(void) {\n'
                '    memset(&g_s, 0, sizeof(g_s));\n'
                '    g_s.context = &g_s;\n'
                '    g_s.refresh = fake_refresh;\n'
                '    g_s.core_phase = fake_core_phase;\n'
                '    g_s.stop = fake_stop;\n'
                '    g_s.activate = fake_activate;\n'
                '    g_s.started = 1u; g_s.task = 7;\n'
                '    g_s.journal.phase = FX_STARTUP_RUNNING;\n'
                '    g_refresh = g_nvm_forced = g_nvm_unforced = g_stop_calls = g_clean_calls = g_clean_ep_set = g_clean_ep_cleared = g_sys_n = 0u;\n'
                '    g_nvm_rc = 0;\n'
                '    g_mounted = 1u;\n'
                '}\n'
                'uint32_t test_publish_guard(void) {\n'
                '    test_reset();\n'
                '    publish(&g_s);\n'
                '    if (g_refresh != 1u) return 1u;\n'
                '    (void)fx_c110_startup_begin_shutdown(&g_s);\n'
                '    publish(&g_s);\n'
                '    return g_refresh == 1u ? 0u : 2u;\n'
                '}\n'
                'void test_worker_entry(void) { worker(&g_s); }\n'
                'uint32_t test_worker_prepare(uint32_t ep, uint32_t done_gen, uint32_t mounted, uint32_t nvm_rc) {\n'
                '    test_reset();\n'
                '    atomic_store(&g_s.shutdown_epoch, ep);\n'
                '    atomic_store(&g_s.shutdown_done_epoch, done_gen);\n'
                '    g_mounted = mounted;\n'
                '    g_nvm_rc = (int)nvm_rc;\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t test_pack_counts(void) {\n'
                '    return (g_refresh & 0x3fu) | ((g_clean_calls & 0x3u) << 6) |\n'
                '           ((g_nvm_forced & 0xffu) << 8) |\n'
                '           ((g_nvm_unforced & 0xffu) << 16) |\n'
                '           ((fx_sd_gen(atomic_load(&g_s.shutdown_done_epoch)) & 0x3cu) << 22) |\n'
                '           ((g_stop_calls & 0xfu) << 28);\n'
                '}\n'
                'uint32_t test_sysc_second_shutdown(void) {\n'
                '    test_reset();\n'
                '    atomic_store(&g_s.shutdown_epoch, 8u);\n'
                '    atomic_store(&g_s.shutdown_done_epoch, 4u);\n'
                '    fx_c110_startup_shutdown(&g_s);\n'
                '    /* Sysc MUST NEVER run nvm_poll(1) directly; worker owns it exclusively. */\n'
                '    if (g_nvm_forced != 0u || g_nvm_unforced != 0u) return 0xffffffffu;\n'
                '    if (atomic_load(&g_s.shutdown_epoch) != 13u) return 0xfffffffeu;\n'
                '    /* Even when worker never started, shutdown_epoch MUST close PTP/file gates (HIGH-3d). */\n'
                '    test_reset(); g_s.started = 0u; g_s.task = 0;\n'
                '    fx_c110_startup_shutdown(&g_s);\n'
                '    if (atomic_load(&g_s.shutdown_epoch) != 5u) return 0xfffffffdu;\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t test_dispatch_cancel(void) {\n'
                '    test_reset();\n'
                '    uint8_t msg[64] = {0};\n'
                '    uint32_t ev = FX_PORT_EVT_SHUTDOWN_CANCEL;\n'
                '    memcpy(msg + 32u, &ev, 4u);\n'
                '    uint64_t r = fx_c110_system_dispatch(msg, 0u);\n'
                '    if (r != 0x42u || g_sys_n != 1u || g_sys_events[0] != 9u || g_sys_before[0] != 0u) return 1u;\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t test_ep_offset(void) { return (uint32_t)offsetof(FxC110Startup, shutdown_epoch); }\n'
                'uint32_t test_last_error(void) { return (uint32_t)g_s.journal.error; }\n'
                'uint32_t test_clean_ep_check(void) { return (g_clean_ep_set == 7u && g_clean_ep_cleared == 1u) ? 1u : 0u; }\n',
                encoding='ascii',
            )
            driver_obj = folder / 'driver.o'
            mem_obj = folder / 'memory.o'
            for src, out_obj in ((driver_c, driver_obj), (ROOT / 'src/memory.c', mem_obj)):
                subprocess.run(
                    [clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                     '-Wconversion', '-Wshadow', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                     '-mstrict-align', '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                     '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1', '-DFX_CARD_PORT_INPUTS=1',
                     '-I', str(folder), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                     '-c', str(src), '-o', str(out_obj)],
                    cwd=ROOT, check=True, timeout=60,
                )
            ld_script = folder / 'link.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0x40000000;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data : { *(.data*) }\n'
                '  .bss : { *(.bss*) *(COMMON) }\n'
                '}\n',
                encoding='ascii',
            )
            elf = folder / 'startup.elf'
            raw_bin = folder / 'startup.bin'
            subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '--undefined=test_publish_guard', '--undefined=test_worker_entry',
                 '--undefined=test_worker_prepare', '--undefined=test_pack_counts',
                 '--undefined=test_dispatch_cancel',
                 '--undefined=test_sysc_second_shutdown', '--undefined=test_ep_offset',
                 '--undefined=test_last_error', '--undefined=test_clean_ep_check',
                 str(driver_obj), str(mem_obj), '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
            syms = _nm_symbols(nm, elf)
            image = raw_bin.read_bytes()

            code_base = 0x40000000
            stack_base = 0x60000000
            stub_base = 0x50001000
            stop = stub_base + 0x200
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, max(0x80000, (len(image) + 0xfff) & ~0xfff))
            uc.mem_write(code_base, image)
            uc.mem_map(stack_base, 0x20000)
            uc.mem_map(stub_base, 0x2000)

            delays = {'count': 0, 'limit': 1}

            def hook_delay(u, pc, _size, _data):
                if pc == 0x50001020:
                    delays['count'] += 1
                    if delays['count'] >= delays['limit']:
                        u.emu_stop()
                    else:
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                        u.reg_write(uc_arm64.UC_ARM64_REG_PC, u.reg_read(uc_arm64.UC_ARM64_REG_X30))

            h_delay = uc.hook_add(uc_mod.UC_HOOK_CODE, hook_delay, begin=0x50001020, end=0x50001024)

            def call(name: str, *args: int, max_delays: int = 1) -> int:
                delays['count'] = 0
                delays['limit'] = max_delays
                for idx, val in enumerate(args):
                    uc.reg_write(getattr(uc_arm64, f'UC_ARM64_REG_X{idx}'), val)
                uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x1e000)
                uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
                uc.emu_start(syms[name], stop, count=200000)
                return int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))

            def unpack(v: int) -> tuple[int, int, int, int, int, int]:
                return (v & 0x3f, (v >> 6) & 0x3, (v >> 8) & 0xff, (v >> 16) & 0xff, (v >> 22) & 0x3c, (v >> 28) & 0xf)

            # 1. publish() skips refresh() when shutdown_epoch is active (7u)
            self.assertEqual(call('test_publish_guard'), 0)
            # 2. First shutdown iteration (ep=7u): stop() once, nvm_poll(1), clean_shutdown once, done_gen=4u, no refresh
            call('test_worker_prepare', 7, 0, 1, 0)
            call('test_worker_entry', max_delays=1)
            self.assertEqual(unpack(call('test_pack_counts')), (0, 1, 1, 0, 4, 1))
            self.assertEqual(call('test_clean_ep_check'), 1)
            # 3. Post-shutdown without cancel (ep=7u, done_gen=4u): zero nvm_poll(1) or nvm_poll(0)
            call('test_worker_prepare', 7, 4, 1, 0)
            call('test_worker_entry', max_delays=3)
            self.assertEqual(unpack(call('test_pack_counts')), (0, 0, 0, 0, 4, 0))
            # 4. Cancelled shutdown with card mounted (ep=8u, done_gen=4u): non-forced nvm_poll(0) + deferred refresh
            # (refresh count is 2: 1 from initial non-shutdown boot publish + 1 from ep_changed 0->8)
            call('test_worker_prepare', 8, 4, 1, 0)
            call('test_worker_entry', max_delays=2)
            self.assertEqual(unpack(call('test_pack_counts')), (2, 0, 0, 2, 4, 0))
            # 5. Cancelled shutdown with card unmounted (ep=8u, done_gen=4u): no nvm_poll
            call('test_worker_prepare', 8, 4, 0, 0)
            call('test_worker_entry', max_delays=2)
            self.assertEqual(unpack(call('test_pack_counts')), (2, 0, 0, 0, 4, 0))
            # 6. Sysc second shutdown (ep=8->15, waits 60 ticks, closes cleanup->13): NEVER calls nvm_poll on Sysc!
            self.assertEqual(call('test_sysc_second_shutdown', max_delays=65), 0)
            # 7. Real worker 2nd shutdown (ep=7 -> cancel 8 -> 2nd 15) inside one worker: stop() called only ONCE, done_gen=12
            call_off_ep = call('test_ep_offset')
            call('test_worker_prepare', 7, 0, 1, 0)
            step_state = {'n': 0}

            def hook_multi(u, pc, _size, _data):
                if pc == 0x50001020:
                    step_state['n'] += 1
                    if step_state['n'] == 1:
                        u.mem_write(syms['g_s'] + call_off_ep, (8).to_bytes(4, 'little'))
                    elif step_state['n'] == 2:
                        u.mem_write(syms['g_s'] + call_off_ep, (15).to_bytes(4, 'little'))
                    else:
                        u.emu_stop()
                        return
                    u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    u.reg_write(uc_arm64.UC_ARM64_REG_PC, u.reg_read(uc_arm64.UC_ARM64_REG_X30))

            uc.hook_del(h_delay)
            h2 = uc.hook_add(uc_mod.UC_HOOK_CODE, hook_multi, begin=0x50001020, end=0x50001024)
            uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x1e000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
            uc.emu_start(syms['test_worker_entry'], stop, count=200000)
            uc.hook_del(h2)
            h_delay = uc.hook_add(uc_mod.UC_HOOK_CODE, hook_delay, begin=0x50001020, end=0x50001024)
            # stop_calls==1, clean_calls==1 (already STOPPED on 2nd), nvm_forced==2, nvm_unforced==1, done_gen==12!
            self.assertEqual(unpack(call('test_pack_counts')), (1, 1, 2, 1, 12, 1))
            # 8. nvm_poll(1) == FX_BUSY (5) exhausts 250 retries -> MUST NOT call clean_shutdown; error == FX_TIMEOUT (7)!
            call('test_worker_prepare', 7, 0, 1, 5)
            uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x1e000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
            delays['count'] = 0
            delays['limit'] = 251
            uc.emu_start(syms['test_worker_entry'], stop, count=2000000)
            self.assertEqual(unpack(call('test_pack_counts')), (0, 0, 250, 0, 4, 1))
            self.assertEqual(call('test_last_error'), 7)
            # 9. system_dispatch routes FX_PORT_EVT_SHUTDOWN_CANCEL (9) with before=0
            self.assertEqual(call('test_dispatch_cancel'), 0)


    def test_zr_z9_shutdown_events_and_alias_live_contract(self):
        """ZR/Z9 use async EVT_SHUTDOWN with EVT_SHUTDOWN_CANCEL; shutdown uses read-only alias_live."""
        self.assertEqual(PROFILES['zr-c110']['port']['EVT_SHUTDOWN'], 8)
        self.assertEqual(PROFILES['zr-c110']['port']['EVT_SHUTDOWN_CANCEL'], 9)
        self.assertEqual(PROFILES['z9-c532']['port']['EVT_SHUTDOWN'], 7)
        self.assertEqual(PROFILES['z9-c532']['port']['EVT_SHUTDOWN_CANCEL'], 8)
        install_text = (ROOT / 'src/card_port_install.c').read_text(encoding='utf-8')
        notify_fn = install_text.split('void fx_card_port_notify_shutdown(void)', 1)[1].split('\n}', 1)[0]
        self.assertIn('fx_card_boot_alias_live', notify_fn)
        self.assertNotIn('fx_card_boot_ensure_alias', notify_fn)

    def test_nvm_virtual_io_lock_serialization_and_active_bit(self):
        """Real src/nvm_virtual.c: concurrent poll_flush(0) returns FX_BUSY; hooks stay active under IO lock."""
        compiler = _find_c_compiler()
        if not compiler:
            self.skipTest('no host C compiler on PATH')
        build_dir = ROOT / 'build'
        build_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='nvm-iolock-', dir=build_dir) as tmp:
            folder = Path(tmp)
            harness = folder / 'harness.c'
            harness.write_text(
                '#include "fenestra_nvm_virtual.h"\n'
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'static FxNvmVirtualStore g_store;\n'
                'static int g_open_calls = 0, g_in_open = 0, g_reentrant_rc = -1, g_hook_ok = 0, g_hook_read_ok = 0;\n'
                'static uint32_t g_status_during_io = 99u;\n'
                'static uint64_t g_now = 1000u;\n'
                'static uint8_t g_written[256];\n'
                'static uint32_t g_written_len = 0u;\n'
                'static void *alloc_fn(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }\n'
                'static void free_fn(void *p) { free(p); }\n'
                'static uint64_t now_fn(void) { return g_now; }\n'
                'static int32_t open_fn(const char *path, uint32_t flags, uint32_t attr) {\n'
                '    (void)path; (void)attr;\n'
                '    if (flags == 0u) return (int32_t)UINT32_C(0x80000010);\n'
                '    assert(!g_in_open);\n'
                '    g_in_open = 1;\n'
                '    ++g_open_calls;\n'
                '    if (g_open_calls == 1) {\n'
                '        /* Non-blocking flush must return FX_BUSY rather than racing on the same slot file. */\n'
                '        g_reentrant_rc = (int)fx_nvm_virtual_poll_flush(&g_store, g_now, 0);\n'
                '        /* DataService RAM hooks and status must stay live while IO_LOCK bit is held. */\n'
                '        uint8_t v[4] = {9, 8, 7, 6};\n'
                '        g_hook_ok = fx_nvm_virtual_write(&g_store, 0x0du, v, sizeof(v));\n'
                '        uint8_t r[4] = {0};\n'
                '        g_hook_read_ok = fx_nvm_virtual_read(&g_store, 0x0du, r, sizeof(r)) && memcmp(r, v, 4u) == 0;\n'
                '        g_status_during_io = fx_nvm_virtual_status(&g_store, 1, 0);\n'
                '    }\n'
                '    g_in_open = 0;\n'
                '    return 1;\n'
                '}\n'
                'static uint32_t read_fn(int32_t fd, void *b, uint32_t n, uint32_t *a) { (void)fd; (void)b; (void)n; *a = 0u; return 1u; }\n'
                'static uint32_t write_fn(int32_t fd, const void *b, uint32_t n, uint32_t *a, void *r) {\n'
                '    (void)fd; (void)r;\n'
                '    if (g_written_len + n <= sizeof(g_written)) { memcpy(g_written + g_written_len, b, n); g_written_len += n; }\n'
                '    *a = n; return 0u;\n'
                '}\n'
                'static uint32_t close_fn(int32_t fd) { (void)fd; return 0u; }\n'
                'static uint32_t unlink_fn(const char *p) { (void)p; return 0u; }\n'
                'static uint32_t mkdir_fn(const char *p) { (void)p; return 0u; }\n'
                'int main(void) {\n'
                '    FxNvmVirtualIO io = {alloc_fn, free_fn, open_fn, read_fn, write_fn, close_fn,\n'
                '        unlink_fn, mkdir_fn, now_fn, 0, \'A\', "606D61", {1}};\n'
                '    FxNvmReplaySpec spec = {0x0du, 4u, 0u};\n'
                '    assert(fx_nvm_virtual_activate(&g_store, &io, &spec, 1u) == FX_OK);\n'
                '    uint8_t init[4] = {1, 2, 3, 4};\n'
                '    assert(fx_nvm_virtual_write(&g_store, 0x0du, init, sizeof(init)) == 1);\n'
                '    g_now += 1000u;\n'
                '    assert(fx_nvm_virtual_poll_flush(&g_store, g_now, 0) == FX_OK);\n'
                '    assert(g_open_calls == 1);\n'
                '    assert(g_reentrant_rc == (int)FX_BUSY);\n'
                '    assert(g_hook_ok == 1 && g_hook_read_ok == 1);\n'
                '    assert(g_status_during_io == FX_NVM_STATUS_VIRTUAL);\n'
                '    /* Second write arrived during first flush so dirty bit stays set for next flush. */\n'
                '    assert(atomic_load(&g_store.dirty_count) == 1u);\n'
                '    assert((atomic_load(&g_store.active) & 2u) == 0u);\n'
                '    g_written_len = 0u;\n'
                '    assert(fx_nvm_virtual_poll_flush(&g_store, g_now, 1) == FX_OK);\n'
                '    assert(g_open_calls == 2 && atomic_load(&g_store.dirty_count) == 0u);\n'
                '    assert(fx_nvm_virtual_clear(&g_store, &spec, 1u) == FX_OK);\n'
                '    assert((atomic_load(&g_store.active) & 3u) == 1u);\n'
                '    assert(fx_nvm_virtual_status(&g_store, 1, 0) == FX_NVM_STATUS_CLEARED);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder / 'nvm_iolock.exe'
            subprocess.run(
                [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 str(harness), str(ROOT / 'src/nvm_virtual.c'), str(ROOT / 'src/memory.c'),
                 '-o', str(binary)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([str(binary)], cwd=ROOT, check=True, timeout=15)


if __name__ == '__main__':
    unittest.main()
