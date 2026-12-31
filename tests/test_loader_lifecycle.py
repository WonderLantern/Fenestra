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
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('LLVM clang/ld.lld/llvm-nm/llvm-objcopy required for AArch64 Unicorn test')
        tc.skipTest('LLVM clang/ld.lld/llvm-nm/llvm-objcopy required for AArch64 Unicorn test')
    try:
        import unicorn
        from unicorn import arm64_const
    except ImportError as exc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
            tc.fail(f'unicorn required for AArch64 execution test: {exc}')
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
        with tempfile.TemporaryDirectory(prefix='mount-state-uc-') as tmp:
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
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('no host C compiler on PATH')
            self.skipTest('no host C compiler on PATH')
        with tempfile.TemporaryDirectory(prefix='payload-throttle-') as tmp:
            folder = Path(tmp)
            harness = folder / 'harness.c'
            harness.write_text(
                '#include "fenestra_card_payload.h"\n'
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'enum { CHUNK = 524288u, CHUNKS = 18u, BODY = CHUNK * CHUNKS };\n'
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
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 str(harness), str(ROOT / 'src/card_payload.c'), str(ROOT / 'src/memory.c'),
                 '-o', str(binary)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([str(binary)], cwd=ROOT, check=True, timeout=15)

    def test_card_boot_entry_two_tier_lifecycle_aarch64(self):
        """Real compiled src/card_boot_entry.c in Unicorn: pre-power PENDING 0-wait, PowerOnBoot+CARD_MOUNT+Sysc lock, slot-0 hot-insert block, Step-4 600ms non-abort cap."""
        clang, lld, nm, objcopy, uc_mod, uc_arm64 = _require_aarch64_unicorn(self)
        with tempfile.TemporaryDirectory(prefix='boot-entry-uc-') as tmp:
            folder = Path(tmp)
            # Compile production card_boot_entry.c + card_boot_native.c + card_payload.c + memory.c
            # with exact production -Oz -flto -moutline flags and trapped native stubs.
            LOADER = 0x401FD000
            CTRL = 0x401FF000
            ALIAS = 0x70000000
            STUB = 0x50001000
            MMU_CTX = 0x50002000
            SYSC_LOCK_OBJ = 0xA0343E160
            EV_CREATE_2ND = 0x101
            EV_INIT_2ND = 0x102
            EV_ALL_APP_READY = 0x103
            EV_APP_READY_SYNC = 0x104
            EV_APP_READY = 0x105
            EV_SHUTDOWN = 0x106
            EV_CARD_MOUNT = 0x107
            EV_POWER_ON = 0x108
            EV_CARD_INSERT = 0x109
            EV_CARD_MOUNT_ERR = 0x10A

            (folder / 'card_boot_profile.h').write_text(
                '#include <stdint.h>\n'
                f'#define FX_BOOT_DELAY {STUB + 0x00:#x}\n'
                f'#define FX_BOOT_ALLOCATE {STUB + 0x10:#x}\n'
                f'#define FX_BOOT_FREE {STUB + 0x20:#x}\n'
                f'#define FX_BOOT_TASK_CREATE {STUB + 0x30:#x}\n'
                f'#define FX_BOOT_TASK_RESUME {STUB + 0x40:#x}\n'
                f'#define FX_BOOT_OPEN {STUB + 0x50:#x}\n'
                f'#define FX_BOOT_READ {STUB + 0x60:#x}\n'
                f'#define FX_BOOT_CLOSE {STUB + 0x70:#x}\n'
                f'#define FX_BOOT_MAP {STUB + 0x80:#x}\n'
                f'#define FX_BOOT_UNMAP {STUB + 0x90:#x}\n'
                f'#define FX_BOOT_ATTRIBUTES {STUB + 0xA0:#x}\n'
                f'#define FX_BOOT_INVALIDATE_ALL {STUB + 0xB0:#x}\n'
                f'#define FX_BOOT_DRIVE_INDEX {STUB + 0xC0:#x}\n'
                f'#define FX_BOOT_DRIVE_STATUS {STUB + 0xD0:#x}\n'
                f'#define FX_BOOT_SYSC_LOCK {STUB + 0xE0:#x}\n'
                f'#define FX_BOOT_SYSC_UNLOCK {STUB + 0xF0:#x}\n'
                f'#define FX_BOOT_SYSC_LOCK_OBJ UINT64_C({SYSC_LOCK_OBJ:#x})\n'
                f'#define FX_BOOT_CREATE_2ND {EV_CREATE_2ND:#x}\n'
                f'#define FX_BOOT_INIT_2ND {EV_INIT_2ND:#x}\n'
                f'#define FX_BOOT_ALL_APP_READY {EV_ALL_APP_READY:#x}\n'
                f'#define FX_BOOT_APP_READY_SYNC {EV_APP_READY_SYNC:#x}\n'
                f'#define FX_BOOT_APP_READY {EV_APP_READY:#x}\n'
                f'#define FX_BOOT_SHUTDOWN {EV_SHUTDOWN:#x}\n'
                f'#define FX_BOOT_CARD_MOUNT {EV_CARD_MOUNT:#x}\n'
                f'#define FX_BOOT_POWER_ON {EV_POWER_ON:#x}\n'
                f'#define FX_BOOT_CARD_INSERT {EV_CARD_INSERT:#x}\n'
                f'#define FX_BOOT_CARD_MOUNT_ERR {EV_CARD_MOUNT_ERR:#x}\n'
                f'#define FX_BOOT_MMU_CONTEXT {MMU_CTX:#x}\n'
                '#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)\n'
                '#define FX_BOOT_DDR_MAX UINT64_C(0xa80000000)\n'
                "#define FX_BOOT_DRIVE 'A'\n"
                '#define FX_BOOT_TARGET "P_TEST"\n'
                '#define FX_BOOT_PAYLOAD_PATH "A:\\\\FENESTRA\\\\BOOT.BIN"\n'
                'static const uint8_t fx_boot_application_sha[32] = {0};\n',
                encoding='ascii',
            )
            tramp = folder / 'boot_trampoline.S'
            tramp.write_text(
                '.section .text.card_boot_entry,"ax",%progbits\n'
                '.global fx_card_boot_entry\n'
                'fx_card_boot_entry:\nb fx_card_boot_dispatch\n'
                '.text\n.global fx_card_boot_original\n'
                'fx_card_boot_original:\nmov x0, #0x55\nret\n',
                encoding='ascii',
            )
            c_flags = [
                '-std=c11', '-Oz', '-flto', '-moutline',
                '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-DFX_FREESTANDING=1', '-DFX_RAM_TINY=1', '-ffreestanding', '-fno-builtin',
                '-mgeneral-regs-only', '-mstrict-align', '-fno-stack-protector',
                '-fno-asynchronous-unwind-tables', '-ffunction-sections', '-fdata-sections',
            ]
            objs = []
            for src in (ROOT / 'src/card_boot_entry.c', ROOT / 'src/card_boot_native.c',
                        ROOT / 'src/card_payload.c', ROOT / 'src/memory.c', tramp):
                o = folder / (src.stem + '.o')
                fl = c_flags if src.suffix == '.c' else []
                subprocess.run(
                    [clang, '--target=aarch64-none-elf', *fl,
                     '-I', str(ROOT / 'include'), '-I', str(folder),
                     '-c', str(src), '-o', str(o)],
                    cwd=ROOT, check=True, timeout=60,
                )
                objs.append(str(o))
            ld_s = folder / 'boot.ld'
            ld_s.write_text(
                f'ENTRY(fx_card_boot_entry)\nSECTIONS {{\n  . = {LOADER:#x};\n'
                '  .text : { KEEP(*(.text.card_boot_entry)) *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n  .data : { *(.data*) }\n  .bss : { *(.bss*) *(COMMON) }\n'
                f'  ASSERT(. <= {CTRL:#x}, "loader exceeds 8KiB")\n'
                '  ASSERT(SIZEOF(.data) + SIZEOF(.bss) == 0, "zero data/bss")\n}\n',
                encoding='ascii',
            )
            elf = folder / 'boot.elf'
            raw_bin = folder / 'boot.bin'
            subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_s), '--no-undefined', '--gc-sections', *objs, '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
            image = raw_bin.read_bytes()
            self.assertLessEqual(len(image), 8192)

            # Locate AT S1E1R / AT S1E1W / MRS CNTPCT_EL0 / MRS CNTFRQ_EL0 / MRS PAR_EL1 instructions
            at_sites: dict[int, tuple[int, int]] = {}  # pc -> (is_write, reg)
            mrs_sites: dict[int, tuple[str, int]] = {}  # pc -> (kind, reg)
            for off in range(0, len(image) - 3, 4):
                w = struct.unpack_from('<I', image, off)[0]
                pc = LOADER + off
                if (w & 0xFFFFFFE0) == 0xD5087800:  # at s1e1r, Xt
                    at_sites[pc] = (0, w & 0x1F)
                elif (w & 0xFFFFFFE0) == 0xD5087820:  # at s1e1w, Xt
                    at_sites[pc] = (1, w & 0x1F)
                elif (w & 0xFFFFFFE0) == 0xD5387400:  # mrs Xt, par_el1
                    mrs_sites[pc] = ('par', w & 0x1F)
                elif (w & 0xFFFFFFE0) == 0xD53BE020:  # mrs Xt, cntpct_el0
                    mrs_sites[pc] = ('cntpct', w & 0x1F)
                elif (w & 0xFFFFFFE0) == 0xD53BE000:  # mrs Xt, cntfrq_el0
                    mrs_sites[pc] = ('cntfrq', w & 0x1F)

            XREGS = [getattr(uc_arm64, f'UC_ARM64_REG_X{i}') for i in range(31)]

            def make_vm():
                uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
                uc.mem_map(0x401FC000, 0x6000)  # loader + CTRL page (0x401FF000)
                uc.mem_write(LOADER, image)
                uc.mem_map(ALIAS, 0x2000)
                uc.mem_map(0x60000000, 0x20000)  # stack + msg + heap
                uc.mem_map(STUB, 0x4000)  # stubs + MMU_CTX
                uc.mem_write(MMU_CTX, struct.pack('<Q', 0xA01000000))  # non-zero aligned root

                st = {
                    'drive_status': 0x80001003,
                    'clock_ms': 1000,
                    'ctrl_ddr': False,
                    'alias_mapped': False,
                    'par': 1,
                    'lock_held': 0,
                    'lock_calls': 0,
                    'unlock_calls': 0,
                    'lock_obj_seen': [],
                    'mmu_calls': 0,
                    'alloc_calls': 0,
                    'alloc_while_locked': 0,
                    'task_create_calls': 0,
                    'task_create_while_locked': 0,
                    'wait_calls': 0,
                    'wait_while_locked': 0,
                    'complete_on_wait': 0,  # if >0, set phase=READY on Nth wait_ms
                    'next_heap': 0x60010000,
                }

                def sync_alias_to_ctrl():
                    if st['alias_mapped']:
                        uc.mem_write(CTRL, bytes(uc.mem_read(ALIAS, 0x100)))

                def sync_ctrl_to_alias():
                    if st['alias_mapped']:
                        uc.mem_write(ALIAS, bytes(uc.mem_read(CTRL, 0x100)))

                def hook_sys(u, pc, _sz, _ud):
                    if pc in at_sites:
                        is_w, reg = at_sites[pc]
                        va = u.reg_read(XREGS[reg]) & ~0xFFF
                        if va == CTRL:
                            if is_w:
                                st['par'] = 1  # CTRL VA is RO
                            else:
                                st['par'] = 0xA02000000 if st['ctrl_ddr'] else CTRL
                        elif va == ALIAS:
                            st['par'] = 0xA02000000 if st['alias_mapped'] else 1
                        elif 0x60010000 <= va < 0x60020000:
                            st['par'] = 0xA03000000 + (va - 0x60010000)
                        else:
                            st['par'] = 1
                        u.reg_write(uc_arm64.UC_ARM64_REG_PC, pc + 4)
                    elif pc in mrs_sites:
                        kind, reg = mrs_sites[pc]
                        if kind == 'par':
                            u.reg_write(XREGS[reg], st['par'])
                        elif kind == 'cntfrq':
                            u.reg_write(XREGS[reg], 1000)
                        else:
                            u.reg_write(XREGS[reg], st['clock_ms'])
                        u.reg_write(uc_arm64.UC_ARM64_REG_PC, pc + 4)

                uc.hook_add(uc_mod.UC_HOOK_CODE, hook_sys, begin=LOADER, end=LOADER + len(image))

                def hook_stub(u, pc, _sz, _ud):
                    off = pc - STUB
                    lr = u.reg_read(uc_arm64.UC_ARM64_REG_X30)
                    sync_alias_to_ctrl()
                    if off == 0x00:  # DELAY
                        ms = u.reg_read(uc_arm64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                        st['wait_calls'] += 1
                        if st['lock_held']:
                            st['wait_while_locked'] += 1
                        st['clock_ms'] += ms
                        if st['complete_on_wait'] > 0 and st['wait_calls'] >= st['complete_on_wait']:
                            u.mem_write(CTRL, struct.pack('<I', 4))
                            sync_ctrl_to_alias()
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0x10:  # ALLOCATE
                        sz = u.reg_read(uc_arm64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                        st['alloc_calls'] += 1
                        if st['lock_held']:
                            st['alloc_while_locked'] += 1
                        ptr = (st['next_heap'] + 0xFFF) & ~0xFFF
                        st['next_heap'] = ptr + max(sz, 0x1000)
                        if st['next_heap'] > 0x60020000:
                            u.mem_map(ptr, ((sz + 0xFFF) & ~0xFFF) + 0x1000)
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, ptr)
                    elif off == 0x20:  # FREE
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0x30:  # TASK_CREATE
                        st['task_create_calls'] += 1
                        if st['lock_held']:
                            st['task_create_while_locked'] += 1
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 7)
                    elif off == 0x40:  # TASK_RESUME
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0x80:  # MAP(va, len, pa, attr)
                        va = u.reg_read(uc_arm64.UC_ARM64_REG_X0)
                        st['mmu_calls'] += 1
                        if va == CTRL:
                            st['ctrl_ddr'] = True
                        elif va == ALIAS:
                            st['alias_mapped'] = True
                            sync_ctrl_to_alias()
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0x90:  # UNMAP
                        st['mmu_calls'] += 1
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0xA0:  # ATTRIBUTES(va, *out)
                        out_p = u.reg_read(uc_arm64.UC_ARM64_REG_X1)
                        st['mmu_calls'] += 1
                        u.mem_write(out_p, struct.pack('<I', 0x100))
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0xB0:  # INVALIDATE_ALL
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0xC0:  # DRIVE_INDEX
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0xD0:  # DRIVE_STATUS
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, st['drive_status'])
                    elif off == 0xE0:  # SYSC_LOCK(obj)
                        st['lock_calls'] += 1
                        st['lock_held'] += 1
                        st['lock_obj_seen'].append(u.reg_read(uc_arm64.UC_ARM64_REG_X0))
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    elif off == 0xF0:  # SYSC_UNLOCK(obj)
                        st['unlock_calls'] += 1
                        st['lock_held'] -= 1
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    else:
                        u.reg_write(uc_arm64.UC_ARM64_REG_X0, 0)
                    u.reg_write(uc_arm64.UC_ARM64_REG_PC, lr)

                uc.hook_add(uc_mod.UC_HOOK_CODE, hook_stub, begin=STUB, end=STUB + 0x100)

                def dispatch(ev: int, slot: int = 0) -> int:
                    msg_va = 0x60000100
                    uc.mem_write(msg_va, b'\x00' * 64)
                    uc.mem_write(msg_va + 32, struct.pack('<I', ev))
                    uc.mem_write(msg_va + 40, struct.pack('<I', slot))
                    stop = STUB + 0x200
                    uc.reg_write(uc_arm64.UC_ARM64_REG_X0, msg_va)
                    uc.reg_write(uc_arm64.UC_ARM64_REG_X1, 0)
                    uc.reg_write(uc_arm64.UC_ARM64_REG_SP, 0x6000E000)
                    uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
                    uc.emu_start(LOADER, stop, count=400000)
                    sync_alias_to_ctrl()
                    return int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))

                def ctrl_u32(off: int) -> int:
                    return struct.unpack_from('<I', bytes(uc.mem_read(CTRL + off, 4)))[0]

                def ctrl_u64(off: int) -> int:
                    return struct.unpack_from('<Q', bytes(uc.mem_read(CTRL + off, 8)))[0]

                return uc, st, dispatch, ctrl_u32, ctrl_u64

            # Scenario 1 & 2: Pre-power PENDING (0x80001003 & 0x80001005) -> 0 work/0 wait -> PowerOnBoot -> CARD_MOUNT!
            _uc, st, dispatch, ctrl_u32, ctrl_u64 = make_vm()
            for pending_code in (0x80001003, 0x80001005):
                st['drive_status'] = pending_code
                for ev in (EV_CREATE_2ND, EV_INIT_2ND, EV_ALL_APP_READY, EV_APP_READY_SYNC, EV_APP_READY):
                    self.assertEqual(dispatch(ev), 0x55)
            self.assertEqual(st['lock_calls'], 0)
            self.assertEqual(st['mmu_calls'], 0)
            self.assertEqual(st['alloc_calls'], 0)
            self.assertEqual(st['task_create_calls'], 0)
            self.assertEqual(st['wait_calls'], 0)
            self.assertEqual(ctrl_u32(0), 0)
            # PowerOnBoot stamps CTRL+48 under Sysc lock with phase == 0 (migrating 4KiB control page once)
            st['clock_ms'] = 15636
            self.assertEqual(dispatch(EV_POWER_ON), 0x55)
            self.assertEqual(st['lock_calls'], 1)
            self.assertEqual(st['unlock_calls'], 1)
            self.assertEqual(st['lock_held'], 0)
            self.assertEqual(st['lock_obj_seen'], [SYSC_LOCK_OBJ])
            self.assertEqual(st['alloc_calls'], 1)  # 4KiB control-page DDR migration
            self.assertEqual(ctrl_u32(0), 0)
            self.assertEqual(ctrl_u64(48), 15636 | 1)
            # Slot-1 CARD_MOUNT ignored even if READY
            st['drive_status'] = 0
            self.assertEqual(dispatch(EV_CARD_MOUNT, slot=1), 0x55)
            self.assertEqual(st['task_create_calls'], 0)
            self.assertEqual(ctrl_u32(0), 0)
            # Slot-0 CARD_MOUNT within 10 s acquires+releases lock strictly before stack ALLOCATE/TASK_CREATE/DELAY, spawns 1 worker, completes!
            st['alloc_while_locked'] = 0
            st['clock_ms'] = 15854
            st['complete_on_wait'] = 2
            self.assertEqual(dispatch(EV_CARD_MOUNT, slot=0), 0x55)
            self.assertEqual(st['lock_calls'], 2)
            self.assertEqual(st['unlock_calls'], 2)
            self.assertEqual(st['lock_held'], 0)
            self.assertEqual(st['alloc_calls'], 2)
            self.assertEqual(st['alloc_while_locked'], 0)
            self.assertEqual(st['task_create_while_locked'], 0)
            self.assertEqual(st['wait_while_locked'], 0)
            self.assertEqual(st['task_create_calls'], 1)
            self.assertEqual(ctrl_u32(0), 4)

            # Scenario 3A: Slot-1 CardInsert/CardMountError ignored; Slot-0 CardInsert latches SKIPPED so later CARD_MOUNT does 0 work!
            _uc, st, dispatch, ctrl_u32, _ctrl_u64 = make_vm()
            self.assertEqual(dispatch(EV_CARD_INSERT, slot=1), 0x55)
            self.assertEqual(dispatch(EV_CARD_MOUNT_ERR, slot=1), 0x55)
            self.assertEqual(st['lock_calls'], 0)
            self.assertEqual(ctrl_u32(0), 0)
            self.assertEqual(dispatch(EV_CARD_INSERT, slot=0), 0x55)
            self.assertEqual(ctrl_u32(0), 2)  # SKIPPED
            st['drive_status'] = 0
            self.assertEqual(dispatch(EV_CARD_MOUNT, slot=0), 0x55)
            self.assertEqual(st['task_create_calls'], 0)
            self.assertEqual(ctrl_u32(0), 2)

            # Scenario 3B: Slot-0 CardMountError latches SKIPPED
            _uc, st, dispatch, ctrl_u32, _ctrl_u64 = make_vm()
            self.assertEqual(dispatch(EV_CARD_MOUNT_ERR, slot=0), 0x55)
            self.assertEqual(ctrl_u32(0), 2)
            st['drive_status'] = 0
            self.assertEqual(dispatch(EV_CARD_MOUNT, slot=0), 0x55)
            self.assertEqual(st['task_create_calls'], 0)

            # Scenario 3C: CARD_MOUNT > 10,000 ms after PowerOnBoot latches SKIPPED even without CardInsert
            _uc, st, dispatch, ctrl_u32, _ctrl_u64 = make_vm()
            st['clock_ms'] = 5000
            self.assertEqual(dispatch(EV_POWER_ON), 0x55)
            st['clock_ms'] = 15002  # > 10,000 ms after PowerOnBoot
            st['drive_status'] = 0
            self.assertEqual(dispatch(EV_CARD_MOUNT, slot=0), 0x55)
            self.assertEqual(st['task_create_calls'], 0)
            self.assertEqual(ctrl_u32(0), 2)

            # Scenario 4: Warm-reboot Step-4 (MOUNT_READY at CREATE_2ND): <= 600ms cap WITHOUT ABORT/EXPIRED,
            # INIT_2ND does 0 extra wait, post-Step-6 ALL_APP_READY finishes full wait cleanly!
            _uc, st, dispatch, ctrl_u32, _ctrl_u64 = make_vm()
            st['drive_status'] = 0
            st['clock_ms'] = 100
            self.assertEqual(dispatch(EV_CREATE_2ND), 0x55)
            self.assertEqual(st['task_create_calls'], 1)
            self.assertEqual(ctrl_u32(0), 1)  # still STARTED (NOT aborted!)
            self.assertEqual(ctrl_u32(4) & (4 | 256), 0)  # neither ABORT nor BARRIER_EXPIRED!
            self.assertLessEqual(st['clock_ms'] - 100, 605)
            step4_waits = st['wait_calls']
            self.assertGreater(step4_waits, 0)
            # INIT_2ND must NOT add another 600ms wait on an already-started worker!
            self.assertEqual(dispatch(EV_INIT_2ND), 0x55)
            self.assertEqual(st['wait_calls'], step4_waits)
            # Post-Step-6 ALL_APP_READY completes the full barrier wait!
            st['complete_on_wait'] = step4_waits + 3
            self.assertEqual(dispatch(EV_ALL_APP_READY), 0x55)
            self.assertEqual(ctrl_u32(0), 4)  # READY
            self.assertEqual(st['wait_calls'], step4_waits + 3)

    def test_zr_startup_shutdown_cancel_lifecycle_aarch64(self):
        """Real src/platform/common/port_lifecycle.c + src/startup_service.c in Unicorn (Z9/Z6III/ZR): shutdown, cancel+resume (R96-97), 2nd shutdown, wait_boot_ready (R95)."""
        clang, lld, nm, objcopy, uc_mod, uc_arm64 = _require_aarch64_unicorn(self)
        with tempfile.TemporaryDirectory(prefix='startup-uc-') as tmp:
            folder = Path(tmp)
            port_h = folder / 'platform_port_profile.h'
            port_h.write_text(
                '#include <stdint.h>\n'
                '#define FX_TARGET_MODEL "Nikon ZR"\n#define FX_TARGET_VERSION "C 1.10"\n'
                '#define FX_TARGET_RECORD_IDENTITY 110u\n#define FX_PORT_PTP_VERSION_CODE 110u\n'
                '#define FX_PORT_DDR_MIN UINT64_C(0x40000000)\n#define FX_PORT_DDR_MAX UINT64_C(0x70000000)\n'
                '#define FX_PORT_SETUP_PAGE_ID 708u\n#define FX_PORT_SETUP_STOCK_ROW_COUNT 53u\n'
                '#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 50u\n#define FX_PORT_STOCK_TEXT_COUNT 3479u\n'
                '#define FX_PORT_STOCK_LANGUAGE_COUNT 30u\n'
                '#define FX_PORT_EVT_CREATE_2ND 1u\n#define FX_PORT_EVT_INIT_2ND 6u\n'
                '#define FX_PORT_EVT_SHUTDOWN 8u\n#define FX_PORT_EVT_SHUTDOWN_CANCEL 9u\n'
                '#define FX_PORT_EVT_ALL_APP_READY 18u\n#define FX_PORT_EVT_APP_READY_SYNC 19u\n'
                '#define FX_PORT_EVT_APP_READY 20u\n#define FX_PORT_EVT_CARD_MOUNT 25u\n',
                encoding='ascii',
            )
            driver_c = folder / 'driver.c'
            driver_c.write_text(
                '#include "platform_port_profile.h"\n'
                '#include "port_state.h"\n'
                '#include "fenestra_memory.h"\n'
                'static FxPortState g_s;\n'
                'static FxStartupService g_startup;\n'
                'static FxPtp g_ptp;\n'
                'static FxWorkerWait g_wait;\n'
                'static FxSharedAccounts g_acc;\n'
                'static FxNativeModules g_mgmt;\n'
                'static uint32_t g_notify_sd, g_cancel_sd, g_wait_boot, g_resume_calls, g_refresh_calls, g_install_calls;\n'
                'static int g_aborted;\n'
                'static uint64_t fake_sys_orig(void *m, uint32_t s) { (void)m; (void)s; return 0x42u; }\n'
                'static const FxPortHal g_hal = { .comm = { .system_original = fake_sys_orig } };\n'
                'static const FxPortBoardProfile g_board = {\n'
                '    .evt_create_2nd = FX_PORT_EVT_CREATE_2ND, .evt_init_2nd = FX_PORT_EVT_INIT_2ND,\n'
                '    .evt_shutdown = FX_PORT_EVT_SHUTDOWN, .evt_shutdown_cancel = FX_PORT_EVT_SHUTDOWN_CANCEL,\n'
                '    .evt_all_app_ready = FX_PORT_EVT_ALL_APP_READY, .evt_app_ready_sync = FX_PORT_EVT_APP_READY_SYNC,\n'
                '    .evt_app_ready = FX_PORT_EVT_APP_READY, .evt_card_mount = FX_PORT_EVT_CARD_MOUNT,\n'
                '};\n'
                'static const FxPortInstallSpec g_inst = {0};\n'
                'static const FxPortServicesV4 g_svc = { .hal = &g_hal, .board = &g_board, .install = &g_inst };\n'
                'const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }\n'
                'const FxPortHal *fx_port_hal(void) { return &g_hal; }\n'
                'const FxPortBoardProfile *fx_port_board(void) { return &g_board; }\n'
                'FxPortState *fx_port_state(void) { return &g_s; }\n'
                'FxPortState *fx_port_ensure_early_state(void) { return &g_s; }\n'
                'FxStartupService *fx_port_core_startup(FxPortState *s) { (void)s; return &g_startup; }\n'
                'FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }\n'
                'FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_wait; }\n'
                'FxWorkerWait *fx_port_core_boot_wait(FxPortState *s) { (void)s; return 0; }\n'
                'void fx_port_lifecycle_poll(FxPortState *s) { (void)s; }\n'
                'FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_acc; }\n'
                'FxRetainedAccount fx_shared_loader_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }\n'
                'void *fx_port_allocate(uint32_t b) { (void)b; return 0; }\n'
                'int fx_port_menu_ptp_active(void) { return 0; }\n'
                'void fx_port_ptp_poll(void) {}\n'
                'void fx_port_refresh_core(FxPortState *s) { (void)s; ++g_refresh_calls; }\n'
                'void fx_port_try_install_menu(void) { ++g_install_calls; }\n'
                'FxResult fx_port_task_start(FxPortTaskScope *t, void (*fn)(void *), void *c, void *st, uint32_t sz) { (void)t;(void)fn;(void)c;(void)st;(void)sz; return FX_OK; }\n'
                'FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }\n'
                'int fx_resident_step(FxResident *r, uint64_t n, uint32_t p, int s, void (*pl)(FxPlatformOwner *, uint64_t), void (*sp)(FxPlatformOwner *), void (*ft)(FxPlatformOwner *, FxResult)) { (void)r;(void)n;(void)p;(void)s;(void)pl;(void)sp;(void)ft; return 0; }\n'
                'void fx_platform_pulse(FxPlatformOwner *o, uint64_t t) { (void)o;(void)t; }\n'
                'void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }\n'
                'void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; }\n'
                'void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }\n'
                'uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }\n'
                'uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { (void)w; return 0u; }\n'
                'FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t ms) { (void)w;(void)p;(void)ms; return FX_OK; }\n'
                'void fx_worker_wait_signal(void *w) { (void)w; }\n'
                'uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 0u; }\n'
                'FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t d, uint32_t *e) { (void)w;(void)t;(void)d; if(e)*e=1u; return FX_OK; }\n'
                'void fx_module_manager_resume(FxModuleManager *m) { (void)m; ++g_resume_calls; }\n'
                'int fx_port_nvm_guard_active(void) { return 0; }\n'
                'int fx_card_port_boot_aborted(void) { return g_aborted; }\n'
                'int fx_card_port_card_mounted(void) { return 1; }\n'
                'void fx_card_port_wait_boot(void) { ++g_wait_boot; }\n'
                'void fx_card_port_notify_shutdown(void) { ++g_notify_sd; }\n'
                'void fx_card_port_cancel_shutdown(void) { ++g_cancel_sd; }\n'
                'int fx_card_port_nvm_poll(uint64_t n, int f) { (void)n;(void)f; return FX_OK; }\n'
                'int fx_card_port_nvm_clear(void) { return FX_OK; }\n'
                'uint32_t fx_card_port_nvm_status(int c) { (void)c; return 0u; }\n'
                '#include "platform/common/port_lifecycle.c"\n'
                'uint32_t run_lifecycle_checks(void) {\n'
                '    memset(&g_s, 0, sizeof(g_s));\n'
                '    memset(&g_startup, 0, sizeof(g_startup));\n'
                '    atomic_store(&g_s.management, &g_mgmt);\n'
                '    uint8_t msg[64] = {0};\n'
                '    /* Two-tier lifecycle: CREATE_2ND/INIT_2ND do NOT call wait_boot/install_menu;\n'
                '     * ALL_APP_READY/APP_READY_SYNC/APP_READY/CARD_MOUNT each call both. */\n'
                '    uint32_t ev = FX_PORT_EVT_CREATE_2ND; memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 11u;\n'
                '    ev = FX_PORT_EVT_INIT_2ND; memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 12u;\n'
                '    if (g_wait_boot != 0u || g_install_calls != 0u) return 13u;\n'
                '    const uint32_t post_evs[4] = {FX_PORT_EVT_ALL_APP_READY, FX_PORT_EVT_APP_READY_SYNC,\n'
                '        FX_PORT_EVT_APP_READY, FX_PORT_EVT_CARD_MOUNT};\n'
                '    for (uint32_t i = 0u; i < 4u; ++i) {\n'
                '        memcpy(msg + 32u, &post_evs[i], 4u);\n'
                '        if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 14u;\n'
                '    }\n'
                '    if (g_wait_boot != 4u || g_install_calls != 4u) return 15u;\n'
                '    ev = FX_PORT_EVT_SHUTDOWN;\n'
                '    memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 1u;\n'
                '    if (g_notify_sd != 1u || atomic_load(&g_startup.shutdown_epoch) != 5u) return 2u;\n'
                '    /* R96-97: SHUTDOWN_CANCEL must cancel epoch AND resume Module Manager without GUI refresh. */\n'
                '    ev = FX_PORT_EVT_SHUTDOWN_CANCEL;\n'
                '    memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 3u;\n'
                '    if (g_cancel_sd != 1u || g_resume_calls != 1u || g_refresh_calls != 0u) return 4u;\n'
                '    if (atomic_load(&g_startup.shutdown_epoch) != 8u) return 5u;\n'
                '    /* 2nd SHUTDOWN advances epoch cleanly. */\n'
                '    ev = FX_PORT_EVT_SHUTDOWN;\n'
                '    memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 6u;\n'
                '    if (atomic_load(&g_startup.shutdown_epoch) != 13u) return 7u;\n'
                '    /* R95: wait_boot_ready() returns FX_INTERRUPTED even when boot_settled == 1 if shutting_down! */\n'
                '    atomic_store(&g_s.boot_settled, 1u);\n'
                '    if (wait_boot_ready() != FX_INTERRUPTED) return 8u;\n'
                '    /* Clear shutdown; boot_aborted==1 also returns FX_INTERRUPTED even with boot_settled==1. */\n'
                '    atomic_store(&g_startup.shutdown_epoch, 0u);\n'
                '    g_aborted = 1;\n'
                '    if (wait_boot_ready() != FX_INTERRUPTED) return 9u;\n'
                '    if (atomic_load(&g_s.nvm_replay_closed) != 1u) return 11u;\n'
                '    g_aborted = 0;\n'
                '    if (wait_boot_ready() != FX_OK) return 10u;\n'
                '    /* Timeout exit with boot_settled==0 MUST still close nvm_replay_closed! */\n'
                '    atomic_store(&g_s.boot_settled, 0u);\n'
                '    atomic_store(&g_s.nvm_replay_closed, 0u);\n'
                '    if (wait_boot_ready() != FX_TIMEOUT) return 12u;\n'
                '    if (atomic_load(&g_s.nvm_replay_closed) != 1u || atomic_load(&g_s.boot_settled) != 0u) return 13u;\n'
                '    /* Post-Create2nd EVT_APP_READY dispatch MUST also close nvm_replay_closed even if wait_boot_ready was bypassed. */\n'
                '    atomic_store(&g_s.nvm_replay_closed, 0u);\n'
                '    ev = FX_PORT_EVT_APP_READY;\n'
                '    memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_port_system_dispatch(msg, 0u) != 0x42u) return 14u;\n'
                '    if (atomic_load(&g_s.nvm_replay_closed) != 1u) return 15u;\n'
                '    return 0u;\n'
                '}\n',
                encoding='ascii',
            )
            objs = []
            for idx, src in enumerate((driver_c, ROOT / 'src/startup_service.c', ROOT / 'src/startup.c',
                                       ROOT / 'src/sha256.c', ROOT / 'src/memory.c')):
                out_obj = folder / f'o{idx}.o'
                subprocess.run(
                    [clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                     '-Wconversion', '-Wshadow', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                     '-mstrict-align', '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                     '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1', '-DFX_CARD_PORT_INPUTS=1',
                     '-I', str(folder), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                     '-I', str(ROOT / 'src/platform/common'),
                     '-c', str(src), '-o', str(out_obj)],
                    cwd=ROOT, check=True, timeout=60,
                )
                objs.append(str(out_obj))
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
                 '--undefined=run_lifecycle_checks', *objs, '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
            syms = _nm_symbols(nm, elf)
            image = raw_bin.read_bytes()

            code_base = 0x40000000
            stack_base = 0x60000000
            stop = 0x50001200
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, max(0x80000, (len(image) + 0xfff) & ~0xfff))
            uc.mem_write(code_base, image)
            uc.mem_map(stack_base, 0x20000)
            uc.mem_map(0x50001000, 0x2000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x1e000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
            uc.emu_start(syms['run_lifecycle_checks'], stop, count=200000)
            self.assertEqual(int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0)), 0)


    def test_zr_z9_shutdown_events_and_alias_live_contract(self):
        """ZR/Z9 use async EVT_SHUTDOWN with EVT_SHUTDOWN_CANCEL; shutdown uses read-only alias_live."""
        self.assertEqual(PROFILES['zr-c110']['port']['EVT_SHUTDOWN'], 8)
        self.assertEqual(PROFILES['zr-c110']['port']['EVT_SHUTDOWN_CANCEL'], 9)
        self.assertEqual(PROFILES['z9-c532']['port']['EVT_SHUTDOWN'], 7)
        self.assertEqual(PROFILES['z9-c532']['port']['EVT_SHUTDOWN_CANCEL'], 8)
        compiler = _find_c_compiler()
        if not compiler:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('no host C compiler on PATH')
            self.skipTest('no host C compiler on PATH')
        with tempfile.TemporaryDirectory(prefix='notify-sd-c-') as tmp:
            folder = Path(tmp)
            (folder / 'card_port_install_test_defs.h').write_text(
                'extern uint8_t g_ctrl[4096];\n'
                'extern const FxPortRoute fx_card_port_routes[1];\n'
                '#define FX_ROUTE_SITE_PTR(s) ((uintptr_t)(s))\n'
                '#define FX_ROUTE_ALIAS_PTR(b, i) ((uintptr_t)(b) + (i) * 4096u)\n'
                '#define FX_ROUTE_WRITE_PTR(a, o) ((uintptr_t)(a) + (o))\n'
                '#define FX_ROUTE_ALIASES_ADDR ((uintptr_t)0x70061000u)\n'
                '#define ROUTE_COUNT 1u\n',
                encoding='ascii',
            )
            c_src = folder / 'notify.c'
            c_src.write_text(
                '#include <assert.h>\n#include <stdatomic.h>\n#include <stdint.h>\n#include <string.h>\n'
                'uint8_t g_ctrl[4096] __attribute__((aligned(4096)));\n'
                '_Atomic uint32_t fx_card_port_phase = 1u;\n'
                '#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_PORT_INSTALL_TEST 1\n'
                '#include "card_boot_native.h"\n'
                'static int g_ensure_calls = 0, g_alias_live_calls = 0, g_alias_is_live = 1;\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a;(void)b; ++g_ensure_calls; return FX_OK; }\n'
                'int fx_card_boot_alias_live(uintptr_t a, uintptr_t b) { (void)a;(void)b; ++g_alias_live_calls; return g_alias_is_live; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t a, uintptr_t b) { (void)a;(void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t a) { (void)a; return FX_OK; }\n'
                'void fx_card_boot_clean(uintptr_t a, uint32_t b) { (void)a;(void)b; }\n'
                'void fx_card_boot_sync_instructions(void) {}\n'
                'FxCardMountState fx_card_boot_mount_state(void *c) { (void)c; return FX_CARD_MOUNT_READY; }\n'
                'uint64_t fx_card_boot_clock_ms(void *c) { (void)c; return 0u; }\n'
                'FxResult fx_card_boot_wait_ms(void *u, uint32_t ms) { (void)u;(void)ms; return FX_OK; }\n'
                '#include "card_port_install.c"\n'
                'const FxPortRoute fx_card_port_routes[1] = {{0u, 0u, 0u, 0u, 0u}};\n'
                'int main(void) {\n'
                '    memset(g_ctrl, 0, sizeof(g_ctrl));\n'
                '    atomic_store((_Atomic uint32_t *)g_ctrl, 1u);\n'
                '    fx_card_port_notify_shutdown();\n'
                '    assert(g_ensure_calls == 0 && g_alias_live_calls == 1);\n'
                '    assert(fx_card_port_boot_aborted() == 1);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_ctrl + 4u)) & FX_BOOT_GATE_ABORT) != 0u);\n'
                '    fx_card_port_cancel_shutdown();\n'
                '    assert(g_ensure_calls == 0 && g_alias_live_calls == 2);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_ctrl + 4u)) & FX_BOOT_GATE_ABORT) == 0u);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / ('notify.exe' if os.name == 'nt' else 'notify')
            subprocess.run(
                [compiler, '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', str(folder), '-I', 'include', '-I', 'src', 'src/memory.c', str(c_src), '-o', str(exe)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([str(exe)], cwd=ROOT, check=True, timeout=15)

    def test_nvm_virtual_io_lock_serialization_and_active_bit(self):
        """Real src/nvm_virtual.c: concurrent poll_flush(0) returns FX_BUSY; hooks stay active under IO lock."""
        compiler = _find_c_compiler()
        if not compiler:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('no host C compiler on PATH')
            self.skipTest('no host C compiler on PATH')
        with tempfile.TemporaryDirectory(prefix='nvm-iolock-') as tmp:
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
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 str(harness), str(ROOT / 'src/nvm_virtual.c'), str(ROOT / 'src/nvm_virtual_codec.c'), str(ROOT / 'src/memory.c'),
                 '-o', str(binary)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([str(binary)], cwd=ROOT, check=True, timeout=15)


if __name__ == '__main__':
    unittest.main()
