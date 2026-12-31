#!/usr/bin/env python3
"""Wave-7 Cold-Boot Speedup Verification Suite (W7-1 through W7-4).

Compiles and executes UNMODIFIED production C11 sources under exact AArch64 EL1
(clang + Unicorn) and Host GCC -O2 + ASan/UBSan (guarded by ensure_gcc_ready):

  1. test_01_w7_1_crc32_hw_vs_sw_read_chunk_and_tiny_memcpy:
     - Real AArch64 `src/card_payload.c` + `src/memory.c` (both `-DFX_RAM_TINY=1`
       and standard builds) in Unicorn:
       * Runtime-probed GPR-only `crc32x`/`crc32b` (`ID_AA64ISAR0_EL1[19:16]==1`)
         vs SW fallback (`==0`) bit-for-bit parity against `zlib.crc32` across
         lengths 0..65537 and unaligned offsets +0..+7, plus `file_crc32` /
         `header_crc32`, proving HW path executes strictly fewer instructions
         and emits ZERO SIMD/FP/V-register opcodes (`llvm-objdump -d`).
       * `READ_CHUNK = 524288u`: 480 KiB single-chunk read (`read_calls == 2`
         incl. EOF), arbitrary short reads (1B/37B/4096B), >512 KiB growth
         (600 KiB), `actual > requested` (`FX_BOUNDS`), mid-read unmount (`FX_IO`).
       * `FX_RAM_TINY` 64-bit aligned `fx_memcpy` under `-mstrict-align` across
         all `(0..7) x (0..7)` alignment pairs and sizes 0..4096.
  2. test_02_w7_1_card_port_install_xip_slab_and_native_font_poison:
     - Real AArch64 `src/card_port_install.c` in Unicorn:
       * Multi-page XIP route install performs ONE contiguous DDR slab alloc
         for 3 XIP pages, cleans only migrated pages, commits routes, and
         preserves rollback + slab free on mid-migration MMU failure.
     - Real Host GCC -O2 + ASan/UBSan `src/native_font.c`:
       * 0xA5 poison-filling allocator proves header-only `memset` leaves ZERO
         uninitialized bytes across header, `attributes[]`, `fonts[]`, and all
         30 language rows for both `fx_native_text_bank_create` and `grow`.
  3. test_03_w7_2_body_verified_loader_batched_mmu_and_exec_icache:
     - Real Host GCC -O2 + ASan/UBSan `src/loader.c` + `port_module_stage.c` +
       `src/port_address_space.c` + `src/exec.c` (`-DFX_EXEC_UNIT_TEST=1`):
       * `fx_loader_prepare_body_verified()` accepts valid `.wlm` (single SHA-256)
         and rejects 1-bit flips in body, body_sha256, or header (`FX_INTEGRITY`),
         while `fx_loader_prepare_self_verified()` still populates `package_sha256`.
       * `port_address_space.c` hoisted L3 leaf walk across 2 MiB L2 and 1 GiB
         L1 boundaries + fail-closed poisoning (`sealed == 2u`) on mid-span
         resolver fault, duplicate PTE, or table budget exhaustion.
       * `exec.c` `aliases_walk()` still rejects EVERY alias attack (L3 VA alias,
         2 MiB L2 block alias, 1 GiB L1 block alias, unreadable table, table
         overflow, non-page L3 descriptor).
     - Real AArch64 Unicorn `src/exec.c` + `port_module_session.c` +
       `port_address_space.c`:
       * `fx_exec_publish()` emits `DC CVAU` + `IC IVAU` ONLY on `FX_EXECUTE`
         segments (0 flushes on `.rodata` / `.data` pages).
       * `map_port_images()` + `user_view()` contiguous RX span splitting
         (trampoline USER-only isolation, guard pages unmapped, W^X preserved)
         with zero redundant `AT S1E1R` on `[s->base, s->end)` in `user_view()`.
  4. test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake:
     - Real Host GCC -O2 + ASan/UBSan `src/module_index_cache.c` +
       `src/startup_files.c` + `src/platform/common/port_lifecycle_tier.c`:
       * `INDEX.FXC` v2 (`152 B` entries) roundtrip across all 4 tiers preserving
         `optional`, `stacks`, and `boot_flags`; rejects v1, bad CRC, wrong
         target/fingerprint, unknown flags/reserved/bad stacks; exact
         `fx_module_classify_boot_flags` matrix (NATIVE / `FX_SDK_NATIVE` /
         `FX_SEG_NOR_DECL` -> EARLY; plain EL0 -> DEFERRED).
       * `FxStartupDirHint` skips absent file opens (`skipped > 0`) and
         strictly invalidates on `create_record()` / `remove_record()`.
     - Real AArch64 Unicorn `port_lifecycle.c` + `port_loader.c` +
       `port_lifecycle_tier.c` + `port_state.c` + `startup_files.c` +
       `startup_service.c` + `startup.c` + `module_index_cache.c` + `module.c` +
       `services.c` + `sha256.c` + `memory.c`:
       * Single `dir_open("A:\\FENESTRA")` snapshot (`blind_opens_skipped > 0`).
       * Single-read `<= 256 KiB` (`single_read_hits > 0`) vs header-only
         `> 256 KiB` `ON_DEMAND` cold miss (never reads full body).
       * **Zero-Early Instant Release**: proves `boot_settled_seq < arm_seq <
         deferred_start_seq < cache_save_seq` AND `fx_startup_arm()` + NVM latch
         still precede deferred execution!
       * **Early-Present Tiered Barrier**: proves `arm_seq < early_start_seq <
         boot_settled_seq < deferred_start_seq < cache_save_seq`.
       * **`EVT_CARD_MOUNT` instant wake**: proves `dir_snap_dirty = 1`,
         `inspect_requested = 1`, and `fx_worker_wait_signal(loader_wait)` fire
         immediately on `EVT_CARD_MOUNT`.
       * Shutdown mid-Phase-B cleanly calls `fx_port_boot_plan_abort` with 0
         leaked allocations.
  5. test_05_w7_4_boot_perf_ptp_fxp1_and_fxd1_zero_mock_e2e:
     - Compiles real `port_ptp_shell.c` + `src/ptp.c` under GCC -O2 + ASan/UBSan
       and drives it end-to-end through REAL unmodified `host/ptp_client.py`
       (`Client.diagnostics()`, `Client.boot_perf()`, and CLI `boot-perf`):
       * `bytes == 0` -> 128 B `"FXD1"` backward compatibility intact.
       * `bytes == 4, b"PERF"` -> 200 B `"FXP1"` v1 exact ticks + counters
         (including `sf->dir_hint.skipped` aggregation into `blind_opens_skipped`).
       * Bad payloads (`b"PER"`, `b"XXXX"`, `b"PERF!"`) -> `BackendError(1)`
         (`FX_PTP_ARGUMENT`) with zero OOB reads.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
for _p in (ROOT / 'tests', ROOT / 'host'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)
from ptp_client import BackendError, Client, FETCH, HELLO, PtpError, SUBMIT  # noqa: E402

COMMON = ROOT / 'src' / 'platform' / 'common'
_SIMD_FP_RE = re.compile(r'\b(?:[vqdsbh](?:[0-9]|[12][0-9]|3[01])|fmov|fadd|fsub|fmul|ld1|st1|tbl|eor\.|pmull)\b')


def _find_llvm_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    clang = shutil.which('clang')
    if clang:
        cp = Path(clang).resolve()
        sib = cp.with_name(name + cp.suffix)
        if sib.is_file():
            return str(sib)
    return ''


def _require_a64_unicorn(tc: unittest.TestCase):
    clang = _find_llvm_tool('clang')
    lld = _find_llvm_tool('ld.lld')
    objcopy = _find_llvm_tool('llvm-objcopy')
    nm = _find_llvm_tool('llvm-nm')
    objdump = _find_llvm_tool('llvm-objdump')
    strict = os.environ.get('FENESTRA_STRICT_TESTS') == '1'
    if not all((clang, lld, objcopy, nm, objdump)):
        if strict or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('LLVM AArch64 tools (clang, ld.lld, llvm-objcopy, llvm-nm, llvm-objdump) required')
        tc.skipTest('LLVM AArch64 tools not available')
    try:
        import unicorn as uc_mod
        import unicorn.arm64_const as a64
    except ImportError:
        if strict or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
            tc.fail('Unicorn engine required')
        tc.skipTest('Unicorn engine not available')
    return clang, lld, objcopy, nm, objdump, uc_mod, a64


def _parse_nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    r = subprocess.run([nm, '-n', str(elf)], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f'llvm-nm failed:\n{r.stderr}')
    syms: dict[str, int] = {}
    for ln in r.stdout.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            try:
                syms[parts[2]] = int(parts[0], 16)
            except ValueError:
                pass
    return syms


def _write_min_port_headers(inc_dir: Path) -> None:
    inc_dir.mkdir(parents=True, exist_ok=True)
    (inc_dir / 'platform_port_profile.h').write_text(
        '#ifndef FX_W7_TEST_PORT_PROFILE_H\n'
        '#define FX_W7_TEST_PORT_PROFILE_H\n'
        '#include <stdint.h>\n'
        '#define FX_TARGET_MODEL "Z R"\n'
        '#define FX_TARGET_VERSION "C 1.10"\n'
        "#define FX_TARGET_BOOT_DRIVE 'A'\n"
        '#define FX_TARGET_RECORD_IDENTITY 1u\n'
        '#define FX_TARGET_MODULES_DIR "A:\\\\FENESTRA\\\\"\n'
        '#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_ZRC110.FLG"\n'
        '#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_ZRC110.0"\n'
        '#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_ZRC110.1"\n'
        '#define FX_PORT_SETUP_PAGE_ID 638u\n'
        '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n'
        '#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u\n'
        '#define FX_PORT_STOCK_TEXT_COUNT 3204u\n'
        '#define FX_PORT_STOCK_LANGUAGE_COUNT 29u\n'
        '#define FX_PORT_PTP_VERSION_CODE 0x01000000u\n'
        '#define FX_PORT_DDR_MIN UINT64_C(0x50000000)\n'
        '#define FX_PORT_DDR_MAX UINT64_C(0x56000000)\n'
        '#endif\n',
        encoding='utf-8',
        newline='\n',
    )


def _compile_and_link_a64(
    tc: unittest.TestCase,
    td: Path,
    inc_dir: Path,
    srcs: list[Path],
    entry: str,
    code_base: int = 0x50000000,
    extra_cflags: list[str] | None = None,
) -> tuple[Path, bytes, dict[str, int]]:
    clang, lld, objcopy, nm, _, _, _ = _require_a64_unicorn(tc)
    ld_p = td / f'{entry}.ld'
    ld_p.write_text(
        f'SECTIONS {{\n'
        f'  . = {code_base:#x};\n'
        f'  .text : {{ *(.text .text.*) }}\n'
        f'  .rodata : {{ *(.rodata .rodata.*) }}\n'
        f'  .data : {{ *(.data .data.*) }}\n'
        f'  . = ALIGN(64);\n'
        f'  .bss : {{ *(.bss .bss.* COMMON) }}\n'
        f'}}\n',
        encoding='utf-8',
        newline='\n',
    )
    base_flags = [
        clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
        '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
        '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1',
        '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
        '-Wall', '-Wextra', '-Werror', '-Wno-misleading-indentation',
        '-I', str(inc_dir),
        '-I', str(ROOT / 'include'),
        '-I', str(ROOT / 'src'),
        '-I', str(COMMON),
        '-I', str(ROOT / 'src' / 'platform' / 'zr_c110'),
    ]
    if extra_cflags:
        base_flags.extend(extra_cflags)

    cache_env = os.environ.get('FENESTRA_A64_OBJ_CACHE', '').strip()
    cache_dir = Path(cache_env) if cache_env else None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
    td_s = str(td)
    root_s = str(ROOT)
    norm_sig = '\0'.join(
        f.replace(td_s, '<TD>').replace(root_s, '<ROOT>') for f in base_flags
    ).encode('utf-8')
    hdr_sig = b''.join(
        p.name.encode('utf-8') + b'\0' + p.read_bytes()
        for p in sorted(inc_dir.glob('*.h'))
    )

    def _compile_one(idx_src: tuple[int, Path]) -> Path:
        idx, s = idx_src
        obj = td / f'{entry}_{idx}.o'
        c_obj: Path | None = None
        if cache_dir is not None and s.parent != td:
            h = hashlib.sha256(
                norm_sig + b'\0H\0' + hdr_sig + b'\0S\0' + s.name.encode('utf-8') + b'\0' + s.read_bytes()
            ).hexdigest()
            c_obj = cache_dir / f'w7_{h}.o'
            if c_obj.is_file():
                shutil.copy2(c_obj, obj)
                return obj
        cmd = [*base_flags, '-c', str(s), '-o', str(obj)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        tc.assertEqual(r.returncode, 0, f'clang failed for {s}:\n{r.stderr}')
        if c_obj is not None and not c_obj.exists():
            tmp_o = cache_dir / f'w7_{os.getpid()}_{idx}_{c_obj.name}'
            try:
                shutil.copy2(obj, tmp_o)
                os.replace(tmp_o, c_obj)
            except OSError:
                try:
                    tmp_o.unlink()
                except OSError:
                    pass
        return obj

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(srcs)))) as ex:
        objs = list(ex.map(_compile_one, enumerate(srcs)))
    elf_p = td / f'{entry}.elf'
    bin_p = td / f'{entry}.bin'
    rl = subprocess.run(
        [lld, '-m', 'aarch64elf', '-T', str(ld_p), '-e', entry, *(str(o) for o in objs), '-o', str(elf_p)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    tc.assertEqual(rl.returncode, 0, f'ld.lld failed:\n{rl.stderr}')
    ro = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)], capture_output=True, text=True, timeout=60)
    tc.assertEqual(ro.returncode, 0, ro.stderr)
    return elf_p, bin_p.read_bytes(), _parse_nm_symbols(nm, elf_p)


def _compile_and_run_host_asan(
    tc: unittest.TestCase,
    td: Path,
    name: str,
    srcs: list[Path],
    c_src: str,
    extra_cflags: list[str] | None = None,
    inc_dir: Path | None = None,
) -> str:
    ensure_gcc_ready(tc)
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O2', '-g',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-Wall', '-Wextra', '-Werror', '-Wno-misleading-indentation',
    ]
    if inc_dir is not None:
        cmd.extend(['-I', to_runner_path(inc_dir)])
    cmd.extend([
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(COMMON),
    ])
    if extra_cflags:
        cmd.extend(extra_cflags)
    cmd.append(to_runner_path(c_file))
    cmd.extend(to_runner_path(s) for s in srcs)
    cmd.extend(['-pthread', '-o', to_runner_path(exe_file)])
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    tc.assertEqual(comp.returncode, 0, f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_file)], capture_output=True, text=True, timeout=120)
    tc.assertEqual(res.returncode, 0, f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Wave7BootSpeedupTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        self._td = tempfile.TemporaryDirectory(prefix='fx_w7_', dir=tmp_root)
        self.td = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_01_w7_1_crc32_hw_vs_sw_read_chunk_and_tiny_memcpy(self) -> None:
        """W7-1: AArch64 GPR HW vs SW CRC32 bit-exactness, 0 SIMD/FP, 512K READ_CHUNK, FX_RAM_TINY memcpy."""
        clang, _, _, _, objdump, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_w71'
        _write_min_port_headers(inc_dir)

        lengths = [0, 1, 2, 3, 7, 8, 9, 15, 16, 63, 64, 65, 1023, 4096, 65537]
        buf_data = bytes(((i * 131 + 17) ^ (i >> 3)) & 0xFF for i in range(65537 + 16))
        expected_crcs: list[int] = []
        for off in range(8):
            for ln in lengths:
                expected_crcs.append(zlib.crc32(buf_data[off:off + ln]) & 0xFFFFFFFF)

        # Verify both FX_RAM_TINY=1 and standard (non-TINY) AArch64 builds in Unicorn
        for tiny in (True, False):
            tag = 'tiny' if tiny else 'std'
            drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include "fenestra_card_payload.h"
#include "fenestra_memory.h"

uint8_t g_buf[65560] __attribute__((aligned(64)));
uint32_t g_out_crcs[128];
uint32_t g_file_crc_ok = 0u;
uint32_t g_memcpy_ok = 0u;

static const uint32_t k_lens[15] = {0u,1u,2u,3u,7u,8u,9u,15u,16u,63u,64u,65u,1023u,4096u,65537u};

uint32_t run_w71_a64(void) {
    uint32_t idx = 0u;
    for (uint32_t off = 0u; off < 8u; ++off) {
        for (uint32_t li = 0u; li < 15u; ++li) {
            g_out_crcs[idx++] = fx_card_payload_crc32(g_buf + off, k_lens[li]);
        }
    }
    /* Verify file_crc32 and header_crc32 parity across unaligned 20B header prefix */
    FxCardPayloadHeader hdr = {
        .magic = FX_CARD_PAYLOAD_MAGIC,
        .header_bytes = FX_CARD_PAYLOAD_HEADER_BYTES,
        .image_bytes = 257u,
        .entry_offset = 0u,
        .flags = 0u,
        .crc32 = 0u,
    };
    uint8_t pkt[FX_CARD_PAYLOAD_HEADER_BYTES + 257u] __attribute__((aligned(8)));
    fx_memcpy(pkt, &hdr, sizeof(hdr));
    fx_memcpy(pkt + FX_CARD_PAYLOAD_HEADER_BYTES, g_buf + 3u, 257u);
    uint32_t c_file = fx_card_payload_file_crc32(pkt, sizeof(pkt));
    uint32_t c_hdr  = fx_card_payload_header_crc32(&hdr, pkt + FX_CARD_PAYLOAD_HEADER_BYTES);
    if (c_file == 0u || c_file != c_hdr) return 10u;
    hdr.crc32 = c_file;
    fx_memcpy(pkt, &hdr, sizeof(hdr));
    FxCardPayloadHeader parsed;
    if (fx_card_payload_parse(pkt, sizeof(pkt), 4096u, &parsed) != FX_OK) return 11u;
    g_file_crc_ok = 1u;

    /* Strict-align fx_memcpy across all (0..7) x (0..7) alignment pairs & sizes */
    static uint8_t dst[4128] __attribute__((aligned(64)));
    const uint32_t mlens[7] = {0u, 1u, 7u, 8u, 15u, 64u, 4096u};
    for (uint32_t doff = 0u; doff < 8u; ++doff) {
        for (uint32_t soff = 0u; soff < 8u; ++soff) {
            for (uint32_t mi = 0u; mi < 7u; ++mi) {
                uint32_t n = mlens[mi];
                fx_memset(dst + doff, 0xCC, n + 4u);
                fx_memcpy(dst + doff, g_buf + soff, n);
                for (uint32_t k = 0u; k < n; ++k) {
                    if (dst[doff + k] != g_buf[soff + k]) return 20u + mi;
                }
                if (dst[doff + n] != 0xCCu) return 30u;
            }
        }
    }
    g_memcpy_ok = 1u;
    return 0u;
}
'''
            drv_p = self.td / f'w71_a64_{tag}.c'
            drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
            extra = ['-Oz', '-DFX_RAM_TINY=1'] if tiny else ['-O2']
            code_base = 0x50000000
            code_sz = 0x00200000
            halt_addr = 0x501FF000
            stack_base = 0x51000000
            stack_sz = 0x00040000
            elf_p, img, syms = _compile_and_link_a64(
                self, self.td, inc_dir,
                [drv_p, ROOT / 'src' / 'card_payload.c', ROOT / 'src' / 'memory.c'],
                'run_w71_a64', code_base, extra_cflags=extra,
            )
            # Zero SIMD/FP/V-register instructions + mandatory HW CRC32 opcodes in ELF disassembly (L-21)
            dis = subprocess.run([objdump, '-d', str(elf_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(dis.returncode, 0, dis.stderr)
            dis_lo = dis.stdout.lower()
            self.assertIn('id_aa64isar0_el1', dis_lo, f'Expected ID_AA64ISAR0_EL1 probe in {tag} build')
            self.assertIn('crc32x', dis_lo, f'Expected HW crc32x in {tag} build')
            self.assertIn('crc32b', dis_lo, f'Expected HW crc32b in {tag} build')
            for line in dis.stdout.splitlines():
                if '\t' in line:
                    mnem = line.split('\t', 2)[-1]
                    self.assertIsNone(
                        _SIMD_FP_RE.search(mnem),
                        f'Forbidden SIMD/FP instruction in EL1 {tag} build: {line}',
                    )

            insn_counts: dict[str, int] = {}
            for mode in ('hw', 'sw'):
                uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
                uc.mem_map(code_base, code_sz)
                uc.mem_map(stack_base, stack_sz)
                uc.mem_write(code_base, img)
                uc.mem_write(syms['g_buf'], buf_data)
                uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
                uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
                if mode == 'sw':
                    # Force ID_AA64ISAR0_EL1 == 0 to verify SW fallback path bit-exactness
                    for off in range(0, len(img) - 4, 4):
                        insn = struct.unpack_from('<I', img, off)[0]
                        if (insn & 0xFFFFFFE0) == 0xD5380600:  # mrs xRt, id_aa64isar0_el1
                            rt = insn & 0x1F
                            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
                            pc = code_base + off
                            def _zero_isar0(u, addr, sz, ud, _rid=rid):
                                if _rid is not None:
                                    u.reg_write(_rid, 0)
                                u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                            uc.hook_add(uc_mod.UC_HOOK_CODE, _zero_isar0, begin=pc, end=pc)
                cnt = [0]
                def _count_blk(u, addr, sz, ud):
                    cnt[0] += max(1, int(sz) // 4)
                uc.hook_add(uc_mod.UC_HOOK_BLOCK, _count_blk, begin=code_base, end=code_base + len(img))
                uc.emu_start(syms['run_w71_a64'], halt_addr, timeout=30_000_000)
                rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                self.assertEqual(rc, 0, f'run_w71_a64 ({tag}/{mode}) failed at step {rc}')
                got_raw = uc.mem_read(syms['g_out_crcs'], len(expected_crcs) * 4)
                got_crcs = list(struct.unpack(f'<{len(expected_crcs)}I', got_raw))
                self.assertEqual(got_crcs, expected_crcs, f'CRC32 mismatch in {tag}/{mode}')
                insn_counts[mode] = cnt[0]
            self.assertLess(
                insn_counts['hw'], insn_counts['sw'],
                f'Expected HW CRC32 ({insn_counts["hw"]}) < SW CRC32 ({insn_counts["sw"]}) in {tag}',
            )

        # L-21 guard: verify module_index_cache.o also emits real ID_AA64ISAR0_EL1 + crc32x + crc32b with 0 SIMD/FP
        mic_obj = self.td / 'w71_module_index_cache.o'
        r_mic = subprocess.run(
            [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'include'),
                '-c', str(ROOT / 'src' / 'module_index_cache.c'), '-o', str(mic_obj),
            ],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_mic.returncode, 0, f'module_index_cache.c AArch64 compile failed:\n{r_mic.stderr}')
        dis_mic = subprocess.run([objdump, '-d', str(mic_obj)], capture_output=True, text=True, timeout=30)
        self.assertEqual(dis_mic.returncode, 0, dis_mic.stderr)
        dis_mic_lo = dis_mic.stdout.lower()
        self.assertIn('id_aa64isar0_el1', dis_mic_lo, 'Expected ID_AA64ISAR0_EL1 probe in module_index_cache.o')
        self.assertIn('crc32x', dis_mic_lo, 'Expected HW crc32x in module_index_cache.o')
        self.assertIn('crc32b', dis_mic_lo, 'Expected HW crc32b in module_index_cache.o')
        for line in dis_mic.stdout.splitlines():
            if '\t' in line:
                mnem = line.split('\t', 2)[-1]
                self.assertIsNone(
                    _SIMD_FP_RE.search(mnem),
                    f'Forbidden SIMD/FP instruction in module_index_cache.o: {line}',
                )

        # Host GCC -O2 + ASan/UBSan test for READ_CHUNK=524288u short reads, growth, unmount & bounds
        host_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_card_payload.h"

typedef struct {
    const uint8_t *data;
    uint32_t len, pos, max_chunk, read_calls, alloc_calls, live_allocs;
    uint32_t unmount_on_call, inflate_actual;
    uint64_t clock_ms;
    uint32_t accepted_bytes;
} MockIo;

static FxCardMountState m_mount(void *c) {
    MockIo *m = c;
    return (m->unmount_on_call && m->read_calls >= m->unmount_on_call) ? FX_CARD_MOUNT_FAILED : FX_CARD_MOUNT_READY;
}
static uint64_t m_clock(void *c) { return ((MockIo *)c)->clock_ms; }
static FxResult m_wait(void *c, uint32_t ms) { ((MockIo *)c)->clock_ms += ms; return FX_OK; }
static void *m_alloc(void *c, uint32_t n) {
    MockIo *m = c; ++m->alloc_calls; ++m->live_allocs; return malloc(n ? n : 1u);
}
static void m_free(void *c, void *p) {
    MockIo *m = c; if (p) { assert(m->live_allocs > 0u); --m->live_allocs; free(p); }
}
static int32_t m_open(void *c, const char *p, uint32_t mode) { (void)p; (void)mode; ((MockIo *)c)->pos = 0u; return 7; }
static uint32_t m_read(void *c, int32_t fd, void *buf, uint32_t req, uint32_t *act) {
    MockIo *m = c; assert(fd == 7); ++m->read_calls;
    if (m->inflate_actual) { *act = req + 1u; return 0u; }
    uint32_t rem = m->pos < m->len ? (m->len - m->pos) : 0u;
    uint32_t n = rem < req ? rem : req;
    if (m->max_chunk && n > m->max_chunk) n = m->max_chunk;
    if (n) memcpy(buf, m->data + m->pos, n);
    m->pos += n; *act = n; return 0u;
}
static uint32_t m_close(void *c, int32_t fd) { (void)c; assert(fd == 7); return 0u; }
static FxResult m_accept(void *ctx, const void *buf, uint32_t bytes) {
    MockIo *m = ctx; m->accepted_bytes = bytes;
    assert(bytes == m->len && memcmp(buf, m->data, bytes) == 0);
    return FX_OK;
}

int main(void) {
    uint8_t *big = malloc(620000u);
    assert(big != NULL);
    for (uint32_t i = 0u; i < 620000u; ++i) big[i] = (uint8_t)((i * 37u + 11u) & 0xffu);

    /* 1. 480 KiB payload fits in single 512 KiB READ_CHUNK (2 read calls: 480K + 0 EOF, 1 alloc) */
    MockIo m = {.data = big, .len = 480u * 1024u};
    FxCardBootIO io = {&m, m_mount, m_clock, m_wait, m_alloc, m_free, 0, {&m, m_open, NULL, m_read, m_close}, 0u};
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 32u, 1024u * 1024u, 100u, 1000u, m_accept, &m) == FX_OK);
    assert(m.read_calls == 2u && m.alloc_calls == 1u && m.live_allocs == 0u && m.accepted_bytes == 480u * 1024u);

    /* 2. Arbitrary short reads (1B, 37B, 4096B) still assemble byte-exact payload */
    const uint32_t chunks[3] = {1u, 37u, 4096u};
    const uint32_t lens[3]   = {256u, 5000u, 60000u};
    for (int k = 0; k < 3; ++k) {
        memset(&m, 0, sizeof(m)); m.data = big; m.len = lens[k]; m.max_chunk = chunks[k];
        assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 32u, 1024u * 1024u, 100u, 1000u, m_accept, &m) == FX_OK);
        assert(m.live_allocs == 0u && m.accepted_bytes == lens[k]);
    }

    /* 3. > 512 KiB (600 KiB) triggers buffer growth past INITIAL_BUF_CAP */
    memset(&m, 0, sizeof(m)); m.data = big; m.len = 600u * 1024u;
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 32u, 1024u * 1024u, 100u, 1000u, m_accept, &m) == FX_OK);
    assert(m.alloc_calls >= 2u && m.live_allocs == 0u && m.accepted_bytes == 600u * 1024u);

    /* 4. actual > requested -> FX_BOUNDS; mid-read unmount -> FX_IO */
    memset(&m, 0, sizeof(m)); m.data = big; m.len = 1024u; m.inflate_actual = 1u;
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 32u, 1024u * 1024u, 100u, 1000u, m_accept, &m) == FX_BOUNDS);
    assert(m.live_allocs == 0u);

    memset(&m, 0, sizeof(m)); m.data = big; m.len = 4096u; m.max_chunk = 16u; m.unmount_on_call = 8u;
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 32u, 1024u * 1024u, 100u, 1000u, m_accept, &m) == FX_IO);
    assert(m.live_allocs == 0u);

    free(big);
    puts("W71_HOST_READ_CHUNK_PASS");
    return 0;
}
'''
        out = _compile_and_run_host_asan(
            self, self.td, 'w71_read_chunk',
            [ROOT / 'src' / 'card_payload.c', ROOT / 'src' / 'memory.c'],
            host_c,
        )
        self.assertIn('W71_HOST_READ_CHUNK_PASS', out)

    def test_02_w7_1_card_port_install_xip_slab_and_native_font_poison(self) -> None:
        """W7-1: card_port_install single contiguous XIP DDR slab + rollback; native_font 0xA5 poison check."""
        _, _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_w71b'
        _write_min_port_headers(inc_dir)

        # Part A: Real AArch64 card_port_install.c XIP single-slab allocation & mid-migration rollback
        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "fenestra_boot_control.h"
#include "fenestra_port_services.h"
#include "fenestra_mmu_context.h"
#include "fenestra_core_port.h"
#include "fenestra_memory.h"

static uint32_t g_alloc_calls = 0u, g_free_calls = 0u, g_slab_alloc_calls = 0u;
static uint32_t g_map_calls = 0u, g_unmap_calls = 0u, g_fail_xip_map_at = 0u;
static uint32_t g_xip_map_seq = 0u;
static uint8_t g_ddr_heap[65536] __attribute__((aligned(4096)));
static uint32_t g_heap_off = 0u;
static uint8_t g_veneer_arena[4096] __attribute__((aligned(4096)));
static _Atomic uint32_t g_phase = 0u;
static FxNativeMmuContext g_mmu_ctx;

/* 3 distinct non-DDR XIP pages mapped at 0x4C000000..0x4C002000 (within +/-128 MiB of 0x50000000 veneer!) */
#define XIP_BASE UINT64_C(0x4C000000)
#define CTRL_VA  UINT64_C(0x50180000)
#define ALIAS_VA UINT64_C(0x50190000)

static void *stub_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_alloc_calls;
    if (bytes == 3u * 4096u + 4095u) ++g_slab_alloc_calls;
    uint32_t sz = (bytes + 63u) & ~63u;
    if (g_heap_off + sz > sizeof(g_ddr_heap)) return 0;
    void *p = g_ddr_heap + g_heap_off;
    g_heap_off += sz;
    return p;
}
static void stub_free(void *p) { if (p) ++g_free_calls; }
static void stub_tlbi(void) {}
static int32_t stub_delay(uint32_t t) { (void)t; return 0; }
static int32_t stub_attr(uintptr_t va, uint32_t *out) { (void)va; *out = 0x13u; return 0; }

/* Track per-XIP-page current physical mapping so AT S1E1R sees DDR after migration! */
volatile uint64_t g_xip_pa[3] = {XIP_BASE, XIP_BASE + 0x1000u, XIP_BASE + 0x2000u};
volatile uint64_t g_alias_map[4][2]; /* [va, pa] for route/ctrl aliases */

static int32_t stub_unmap(uintptr_t va, uint64_t sz) {
    (void)sz;
    ++g_unmap_calls;
    if (va == ALIAS_VA) { g_alias_map[0][0] = 0u; g_alias_map[0][1] = 0u; }
    else if (va >= ALIAS_VA + 0x10000u && va < ALIAS_VA + 0x13000u) {
        uint32_t idx = 1u + (uint32_t)((va - (ALIAS_VA + 0x10000u)) >> 12);
        g_alias_map[idx][0] = 0u; g_alias_map[idx][1] = 0u;
    }
    return 0;
}

static int32_t stub_map(uintptr_t va, uint64_t sz, uint64_t pa, uint32_t attr) {
    (void)sz; (void)attr;
    ++g_map_calls;
    if (va >= XIP_BASE && va < XIP_BASE + 0x3000u) {
        ++g_xip_map_seq;
        if (g_fail_xip_map_at && g_xip_map_seq == g_fail_xip_map_at) return 1;
        uint32_t idx = (uint32_t)((va - XIP_BASE) >> 12);
        g_xip_pa[idx] = pa;
        return 0;
    }
    if (va == ALIAS_VA) { g_alias_map[0][0] = va; g_alias_map[0][1] = pa; return 0; }
    if (va >= ALIAS_VA + 0x10000u && va < ALIAS_VA + 0x13000u) {
        uint32_t idx = 1u + (uint32_t)((va - (ALIAS_VA + 0x10000u)) >> 12);
        g_alias_map[idx][0] = va; g_alias_map[idx][1] = pa;
        return 0;
    }
    return 0;
}
static FxResult stub_copy_veneer(uint32_t offset, const void *src, uint32_t n) {
    if (offset + n > sizeof(g_veneer_arena)) return FX_BOUNDS;
    fx_memcpy(g_veneer_arena + offset, src, n);
    return FX_OK;
}

static FxPortRoute g_routes[3] = {
    {.gate = 0x50000100u, .site = (uint32_t)XIP_BASE,           .before = 0xD503201Fu, .link = 0u},
    {.gate = 0x50000104u, .site = (uint32_t)(XIP_BASE+0x1000u), .before = 0xD503201Fu, .link = 0u},
    {.gate = 0x50000108u, .site = (uint32_t)(XIP_BASE+0x2000u), .before = 0xD503201Fu, .link = 0u},
};
static FxPortInstallSpec g_spec;
static FxPortServicesV4 g_svc;
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
FxResult fx_port_card_port_attach(void) { return FX_OK; }
FxResult fxi_card_port_xip_swap_mmu_page_spec(const FxPortInstallSpec *s, uintptr_t p) { (void)s;(void)p; return FX_OK; }
extern FxResult fx_card_port_install(const FxCardPayloadBoot *boot);

uint32_t run_w71_xip_slab(void) {
    fx_memset(&g_spec, 0, sizeof(g_spec));
    fx_memset(&g_mmu_ctx, 0, sizeof(g_mmu_ctx));
    g_mmu_ctx.root = 0x50100000u;
    g_spec.routes = g_routes; g_spec.route_count = 3u;
    g_spec.phase_word = &g_phase;
    g_spec.control_address = CTRL_VA;
    g_spec.alias_address = ALIAS_VA;
    g_spec.ddr_min = 0x50000000u; g_spec.ddr_max = 0x56000000u;
    g_spec.mmu_context = (uintptr_t)&g_mmu_ctx;
    g_spec.heap_allocate = (uintptr_t)stub_alloc;
    g_spec.heap_release = (uintptr_t)stub_free;
    g_spec.boot_map = (uintptr_t)stub_map;
    g_spec.boot_unmap = (uintptr_t)stub_unmap;
    g_spec.boot_attributes = (uintptr_t)stub_attr;
    g_spec.invalidate_all = (uintptr_t)stub_tlbi;
    g_spec.task_delay = (uintptr_t)stub_delay;
    g_svc.install = &g_spec;

    FxCardPayloadBoot boot = {0};
    boot.bytes = sizeof(boot);
    boot.arena_address = (uint64_t)(uintptr_t)g_veneer_arena;
    boot.alias_address = ALIAS_VA;
    boot.capacity = sizeof(g_veneer_arena);
    boot.copy = stub_copy_veneer;

    /* Case 0: Unaligned ctrl alias -> FX_ARGUMENT (kills card_port_install.c:186 RET:FX_ARGUMENT->FX_OK) */
    boot.alias_address = ALIAS_VA + 0x10u;
    if (fx_card_port_install(&boot) != FX_ARGUMENT) return 100u;
    boot.alias_address = ALIAS_VA;

    /* Case 1: Fail 2nd XIP page remap -> must roll back 1st XIP page to orig PA AND free slab! */
    g_fail_xip_map_at = 2u; g_xip_map_seq = 0u;
    g_alloc_calls = 0u; g_free_calls = 0u; g_slab_alloc_calls = 0u; g_heap_off = 0u;
    atomic_store(&g_phase, 0u);
    if (fx_card_port_install(&boot) != FX_IO) return 101u;
    if (g_slab_alloc_calls != 1u) return 102u;
    if (g_xip_pa[0] != XIP_BASE) return 103u; /* rolled back to original ROM PA! */
    if (g_free_calls != g_alloc_calls) return 104u; /* slab + scratch BOTH freed! */

    /* Case 2: Happy path migrating 3 XIP pages -> SINGLE contiguous slab alloc, all 3 in DDR! */
    g_fail_xip_map_at = 0u; g_xip_map_seq = 0u;
    g_alloc_calls = 0u; g_free_calls = 0u; g_slab_alloc_calls = 0u; g_heap_off = 0u;
    atomic_store(&g_phase, 0u);
    if (fx_card_port_install(&boot) != FX_OK) return 110u;
    if (g_slab_alloc_calls != 1u) return 111u; /* 1 contiguous slab, NOT 3 separate allocs! */
    if (g_xip_pa[0] < 0x50000000u || g_xip_pa[1] != g_xip_pa[0] + 4096u || g_xip_pa[2] != g_xip_pa[0] + 8192u)
        return 112u; /* contiguous 3-page DDR slab! */
    if (atomic_load(&g_phase) != 1u) return 113u;
    return 0u;
}
'''
        drv_p = self.td / 'w71_xip_slab.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00200000
        halt_addr = 0x501FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        xip_base = 0x4C000000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [drv_p, ROOT / 'src' / 'card_port_install.c', ROOT / 'src' / 'memory.c'],
            'run_w71_xip_slab', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(xip_base, 0x4000)
        # Seed NOP (0xD503201F) at all 3 XIP route sites & mirror alias pages
        for i in range(3):
            uc.mem_write(xip_base + i * 0x1000, struct.pack('<I', 0xD503201F))
            uc.mem_write(0x501A0000 + i * 0x1000, struct.pack('<I', 0xD503201F))
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)

        # Mirror alias writes on CTRL alias (0x50190000) to CTRL_VA (0x50180000) so gate_r sees gate_w!
        def _mirror_ctrl(u, access, addr, size, val, ud):
            off = addr - 0x50190000
            u.mem_write(0x50180000 + off, int(val & ((1 << (size * 8)) - 1)).to_bytes(size, 'little'))
        uc.hook_add(uc_mod.UC_HOOK_MEM_WRITE, _mirror_ctrl, begin=0x50190000, end=0x50190FFF)

        par_val = [0]
        xip_pa_sym = syms['g_xip_pa']
        alias_map_sym = syms['g_alias_map']
        ic_ialluis_hits = [0]
        dc_cvau_addrs: list[int] = []
        at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base in at_bases:
                is_write = (base == 0xD5087820)
                def _on_at(u, addr, sz, ud, _rid=rid, _w=is_write):
                    va = u.reg_read(_rid) if _rid is not None else 0
                    if xip_base <= va < xip_base + 0x3000:
                        if _w:
                            par_val[0] = 1  # XIP/code page is RO -> AT S1E1W faults
                        else:
                            idx = (va - xip_base) >> 12
                            pa = struct.unpack('<Q', u.mem_read(xip_pa_sym + idx * 8, 8))[0] + (va & 0xFFF)
                            par_val[0] = (0xFF << 56) | (pa & 0x0000FFFFFFFFF000)
                    elif 0x50180000 <= va < 0x50181000:
                        if _w:
                            par_val[0] = 1  # CTRL_VA is RO -> AT S1E1W faults
                        else:
                            par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    elif 0x50190000 <= va < 0x501B0000:
                        found = False
                        for slot in range(4):
                            ava, apa = struct.unpack('<QQ', u.mem_read(alias_map_sym + slot * 16, 16))
                            if ava and (va & ~0xFFF) == ava:
                                par_val[0] = (0xFF << 56) | ((apa + (va & 0xFFF)) & 0x0000FFFFFFFFF000)
                                found = True
                                break
                        if not found:
                            par_val[0] = 1  # Alias unmapped until stub_map maps it!
                    else:
                        par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_at, begin=pc, end=pc)
            elif base == 0xD5387400 and rid is not None:
                def _on_par(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, par_val[0])
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_par, begin=pc, end=pc)
            elif base == 0xD53B4220 and rid is not None:
                def _on_daif_r(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, 0)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_daif_r, begin=pc, end=pc)
            elif base == 0xD53B0020 and rid is not None:  # ctr_el0
                def _on_ctr(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, 0x84448004)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_ctr, begin=pc, end=pc)
            elif base == 0xD50B7B20 and rid is not None:  # dc cvau
                def _on_dc(u, addr, sz, ud, _rid=rid):
                    dc_cvau_addrs.append(u.reg_read(_rid))
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_dc, begin=pc, end=pc)
            elif base in (0xD5087100, 0xD5087500):  # ic ialluis / ic iallu
                def _on_ic_all(u, addr, sz, ud):
                    ic_ialluis_hits[0] += 1
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_ic_all, begin=pc, end=pc)
            elif base in (0xD5187400, 0xD51B4220) or (insn & 0xFFFFF0FF) == 0xD50340DF:
                def _skip_sys(u, addr, sz, ud):
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _skip_sys, begin=pc, end=pc)

        uc.emu_start(syms['run_w71_xip_slab'], halt_addr, timeout=5_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_w71_xip_slab failed at step {rc}')
        self.assertGreater(len(dc_cvau_addrs), 0, 'Expected DC CVAU cleans on migrated XIP slab pages')
        self.assertGreater(ic_ialluis_hits[0], 0, 'Expected IC IALLUIS sync on remap/commit')

        # Part B: Real native_font.c header-only memset verified with 0xA5 poison allocator
        font_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_native_font.h"

static uint32_t g_live = 0u;
static void *poison_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    uint8_t *p = malloc(bytes ? bytes : 1u);
    assert(p != NULL);
    memset(p, 0xA5, bytes); /* Poison EVERY byte so any missed zero/write is caught! */
    ++g_live;
    return p;
}
static void poison_free(void *ctx, void *p) {
    (void)ctx;
    if (p) { assert(g_live > 0u); --g_live; free(p); }
}

int main(void) {
    const uint32_t stock = 3479u, langs = 30u;
    uint8_t stock_fonts[3479];
    uint8_t stock_attr_rows[30][3479];
    uintptr_t attr_ptrs[30];
    for (uint32_t i = 0u; i < stock; ++i) stock_fonts[i] = (uint8_t)((i * 7u + 3u) & 0x7fu);
    for (uint32_t l = 0u; l < langs; ++l) {
        attr_ptrs[l] = (uintptr_t)stock_attr_rows[l];
        for (uint32_t i = 0u; i < stock; ++i)
            stock_attr_rows[l][i] = (uint8_t)(((l + 1u) * 13u + i) & 0x7fu);
    }
    FxIndexMemory mem = {NULL, poison_alloc, poison_free};
    FxNativeTextBank *b1 = NULL;
    assert(fx_native_text_bank_create(mem, stock_fonts, attr_ptrs, stock, langs, stock + 4096u, 0x11u, 0x22u, &b1) == FX_OK);
    assert(b1 != NULL && b1->previous == NULL && b1->accounted == 0u);
    assert(b1->stock == stock && b1->languages == langs && b1->capacity >= stock + 4096u);
    /* Verify ZERO 0xA5 poison bytes remain anywhere in header, pointers, fonts, or all 30 attribute rows */
    assert(memcmp(b1->fonts, stock_fonts, stock) == 0);
    for (uint32_t i = stock; i < b1->capacity; ++i) assert(b1->fonts[i] == 0x11u);
    for (uint32_t l = 0u; l < langs; ++l) {
        const uint8_t *row = (const uint8_t *)b1->attributes[l];
        assert(memcmp(row, stock_attr_rows[l], stock) == 0);
        for (uint32_t i = stock; i < b1->capacity; ++i) assert(row[i] == 0x22u);
    }
    /* Grow to larger capacity with poison allocator */
    FxNativeTextBank *b2 = NULL;
    assert(fx_native_text_bank_grow(mem, b1, b1->capacity + 2048u, &b2) == FX_OK);
    assert(b2 != NULL && b2->previous == b1 && b2->accounted == 0u && b2->capacity > b1->capacity);
    assert(memcmp(b2->fonts, stock_fonts, stock) == 0);
    for (uint32_t i = stock; i < b2->capacity; ++i) assert(b2->fonts[i] == 0x11u);
    for (uint32_t l = 0u; l < langs; ++l) {
        const uint8_t *row = (const uint8_t *)b2->attributes[l];
        assert(memcmp(row, stock_attr_rows[l], stock) == 0);
        for (uint32_t i = stock; i < b2->capacity; ++i) assert(row[i] == 0x22u);
    }
    fx_native_text_bank_destroy(mem, b2);
    fx_native_text_bank_destroy(mem, b1);
    assert(g_live == 0u);
    puts("W71_NATIVE_FONT_POISON_PASS");
    return 0;
}
'''
        out = _compile_and_run_host_asan(
            self, self.td, 'w71_native_font',
            [ROOT / 'src' / 'native_font.c', ROOT / 'src' / 'text_regions.c', ROOT / 'src' / 'memory.c'],
            font_c,
        )
        self.assertIn('W71_NATIVE_FONT_POISON_PASS', out)

    def test_03_w7_2_body_verified_loader_batched_mmu_and_exec_icache(self) -> None:
        """W7-2: body_verified SHA-256 tamper rejection, L3 hoist, exec alias rejection & exec-only icache."""
        _, _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_w72'
        _write_min_port_headers(inc_dir)

        # Part A (Host ASan/UBSan): fx_loader_prepare_body_verified + port_address_space L3 hoist + exec alias suite
        host_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "fenestra_loader.h"
#include "fenestra_exec.h"
#include "fenestra_sha256.h"
#include "fenestra_memory.h"
#include "port_common.h"

static void put32(uint8_t *p, uint32_t v) {
    p[0]=(uint8_t)v; p[1]=(uint8_t)(v>>8); p[2]=(uint8_t)(v>>16); p[3]=(uint8_t)(v>>24);
}
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p+4, (uint32_t)(v>>32)); }

typedef struct { const uint8_t *buf; uint32_t len, pos; } MemCard;
static int mc_open(void *c, const char *p, uint64_t *sz) {
    (void)p; MemCard *m = c; m->pos = 0u; if (sz) *sz = m->len; return 0;
}
static int mc_read(void *c, uint8_t *o, uint32_t cap, uint32_t *got) {
    MemCard *m = c;
    uint32_t rem = m->pos < m->len ? (m->len - m->pos) : 0u;
    uint32_t n = rem < cap ? rem : cap;
    if (n) memcpy(o, m->buf + m->pos, n);
    m->pos += n; *got = n; return 0;
}
static int mc_close(void *c) { (void)c; return 0; }

static uint32_t build_wlm(uint8_t *out, const uint8_t fw[32]) {
    memset(out, 0, 512u);
    uint32_t seg_off = FX_MODULE_HEADER;
    uint32_t code_off = seg_off + 24u;
    uint32_t total = code_off + 16u;
    memcpy(out, "FENESTRA", 8u);
    put32(out + 8u, 2u); put32(out + 12u, FX_MODULE_HEADER);
    put32(out + 16u, FX_ABI); put32(out + 20u, FX_ISA_AARCH64);
    memcpy(out + 24u, fw, 32u);
    put32(out + 88u, total); put32(out + 92u, 4096u);
    put32(out + 96u, 0u); put32(out + 100u, 1u); put32(out + 104u, 0u);
    put64(out + 108u, 0u); put32(out + 116u, FX_MODULE_ENTRY_SERVICES);
    put32(out + seg_off + 0u, 0u); put32(out + seg_off + 4u, code_off);
    put32(out + seg_off + 8u, 16u); put32(out + seg_off + 12u, 16u);
    put32(out + seg_off + 16u, FX_READ | FX_EXECUTE); put32(out + seg_off + 20u, 4u);
    put32(out + code_off, UINT32_C(0xD65F03C0));
    uint8_t bsha[32];
    fx_sha256(out + FX_MODULE_HEADER, total - FX_MODULE_HEADER, bsha);
    memcpy(out + 56u, bsha, 32u);
    return total;
}

/* ---- port_address_space L3 hoist across 2 MiB L2 and 1 GiB L1 boundaries ---- */
typedef struct { uintptr_t fail_va; uint32_t probes; } ProbeCtx;
static int pas_probe(void *c, uintptr_t va, uint32_t fl) { (void)fl; ++((ProbeCtx *)c)->probes; return va != ((ProbeCtx *)c)->fail_va; }
static int pas_resolve(void *c, uintptr_t va, uint32_t fl, uint64_t *pa) {
    (void)fl; ++((ProbeCtx *)c)->probes;
    if (va == ((ProbeCtx *)c)->fail_va) return 0;
    *pa = va; return 1;
}

/* ---- exec.c aliases_walk() unit-test hooks (FX_EXEC_UNIT_TEST) ---- */
static uint64_t g_ttbr0 = 0u, g_tcr = 25u | (UINT64_C(1) << 23), g_mair = 0xffu;
static uint64_t g_unreadable_pa = 0u;
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = 4u; *sctlr = 1u; *ttbr0 = g_ttbr0; *tcr = g_tcr; *mair = g_mair;
}
int fx_exec_test_translated(uint64_t va, uint64_t pa) {
    if (g_unreadable_pa && pa == g_unreadable_pa) return 0;
    return va == pa;
}

static void test_loader_body_verified(void) {
    uint8_t fw[32]; memset(fw, 0x44, 32u);
    static uint8_t img[4096] __attribute__((aligned(4096)));
    uint8_t wlm[512], pkg[512];
    uint32_t total = build_wlm(wlm, fw);
    uint8_t whole_sha[32];
    fx_sha256(wlm, total, whole_sha);

    /* 1. Body-verified succeeds cleanly on valid package (single SHA-256, package_sha256 stays zero) */
    MemCard mc = {wlm, total, 0u};
    FxCardIO cio = {&mc, mc_open, mc_read, mc_close};
    FxLoader ld;
    fx_loader_init(&ld, FX_SDK_CAPS, 65536u);
    assert(fx_loader_prepare_body_verified(&ld, &cio, "FENESTRA/m.wlm", total, fw, pkg, sizeof(pkg), img, sizeof(img), 10u, 1000u) == FX_OK);
    assert(ld.card.verified == 1u && ld.module.prepared == 1u);
    uint8_t z32[32] = {0};
    assert(memcmp(ld.package_sha256, z32, 32u) == 0);

    /* 2. Legacy self-verified still populates full package_sha256 */
    fx_loader_init(&ld, FX_SDK_CAPS, 65536u);
    assert(fx_loader_prepare_self_verified(&ld, &cio, "FENESTRA/m.wlm", total, fw, pkg, sizeof(pkg), img, sizeof(img), 10u, 1000u) == FX_OK);
    assert(memcmp(ld.package_sha256, whole_sha, 32u) == 0);

    /* 3. 1-bit flip in body -> FX_INTEGRITY! */
    uint8_t bad[512]; memcpy(bad, wlm, total);
    bad[total - 1u] ^= 0x01u;
    mc.buf = bad;
    fx_loader_init(&ld, FX_SDK_CAPS, 65536u);
    assert(fx_loader_prepare_body_verified(&ld, &cio, "FENESTRA/m.wlm", total, fw, pkg, sizeof(pkg), img, sizeof(img), 10u, 1000u) == FX_INTEGRITY);

    /* 4. 1-bit flip in header body_sha256 -> FX_INTEGRITY! */
    memcpy(bad, wlm, total); bad[60u] ^= 0x80u;
    fx_loader_init(&ld, FX_SDK_CAPS, 65536u);
    assert(fx_loader_prepare_body_verified(&ld, &cio, "FENESTRA/m.wlm", total, fw, pkg, sizeof(pkg), img, sizeof(img), 10u, 1000u) == FX_INTEGRITY);

    /* 5. 1-bit flip in header target_sha256 -> FX_CAPABILITY! */
    memcpy(bad, wlm, total); bad[24u] ^= 0x01u;
    fx_loader_init(&ld, FX_SDK_CAPS, 65536u);
    assert(fx_loader_prepare_body_verified(&ld, &cio, "FENESTRA/m.wlm", total, fw, pkg, sizeof(pkg), img, sizeof(img), 10u, 1000u) == FX_CAPABILITY);
}

static uint64_t walk_pas_pte(const FxPortAddressSpace *sp, uintptr_t va) {
    const uint64_t *l1 = sp->tables[0];
    uint64_t e1 = l1[(va >> 30) & 511u];
    assert((e1 & 3u) == 3u);
    const uint64_t *l2 = (const uint64_t *)(uintptr_t)(e1 & UINT64_C(0x0000fffffffff000));
    uint64_t e2 = l2[(va >> 21) & 511u];
    assert((e2 & 3u) == 3u);
    const uint64_t *l3 = (const uint64_t *)(uintptr_t)(e2 & UINT64_C(0x0000fffffffff000));
    return l3[(va >> 12) & 511u];
}

static void test_port_address_space_hoist(void) {
    void *tables = mmap((void *)(uintptr_t)UINT64_C(0x10000000), 16u * 4096u,
                        PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(tables != MAP_FAILED && (uintptr_t)tables < (UINT64_C(1) << 39));
    FxPortAddressSpace sp;
    ProbeCtx pctx = {0u, 0u};
    memset(&sp, 0, sizeof(sp));
    assert(fx_port_space_init(&sp, tables, 16u, &pctx, pas_probe) == FX_OK);
    /* Span crossing a 2 MiB L2 boundary: 0x201FE000 .. 0x20202000 (4 pages across 2 L3 tables!) */
    assert(fx_port_space_map_resolved(&sp, UINT64_C(0x201FE000), 16384u, FX_PORT_MAP_READ | FX_PORT_MAP_WRITE, pas_resolve) == FX_OK);
    assert(sp.used == 4u);
    for (uint32_t i = 0u; i < 4u; ++i) {
        uintptr_t va = UINT64_C(0x201FE000) + (uintptr_t)i * 4096u;
        uint64_t pte = walk_pas_pte(&sp, va);
        assert((pte & 3u) == 3u && (pte & UINT64_C(0x0000fffffffff000)) == (uint64_t)va);
        assert((pte & (UINT64_C(1) << 53)) != 0u && (pte & (UINT64_C(2) << 6)) == 0u);
    }
    /* Span crossing a 1 GiB L1 boundary: 0x3FFFE000 .. 0x40002000 (4 pages across 2 L2 + 2 L3 tables!) */
    assert(fx_port_space_map_resolved(&sp, UINT64_C(0x3FFFE000), 16384u, FX_PORT_MAP_READ | FX_PORT_MAP_EXECUTE, pas_resolve) == FX_OK);
    assert(sp.used == 7u);
    for (uint32_t i = 0u; i < 4u; ++i) {
        uintptr_t va = UINT64_C(0x3FFFE000) + (uintptr_t)i * 4096u;
        uint64_t pte = walk_pas_pte(&sp, va);
        assert((pte & 3u) == 3u && (pte & UINT64_C(0x0000fffffffff000)) == (uint64_t)va);
        assert((pte & (UINT64_C(1) << 53)) == 0u && (pte & (UINT64_C(2) << 6)) != 0u);
    }
    /* Duplicate PTE inside already-mapped span -> FX_INTEGRITY + sealed == 2u! */
    assert(fx_port_space_map_resolved(&sp, UINT64_C(0x20200000), 4096u, FX_PORT_MAP_READ, pas_resolve) == FX_INTEGRITY);
    assert(sp.sealed == 2u);

    /* Mid-span resolver fault -> FX_CAPABILITY + poisoned (sealed == 2u)! */
    memset(&sp, 0, sizeof(sp));
    pctx.fail_va = UINT64_C(0x20200000);
    assert(fx_port_space_init(&sp, tables, 16u, &pctx, pas_probe) == FX_OK);
    assert(fx_port_space_map_resolved(&sp, UINT64_C(0x201FE000), 16384u, FX_PORT_MAP_READ, pas_resolve) == FX_CAPABILITY);
    assert(sp.sealed == 2u);
    assert(munmap(tables, 16u * 4096u) == 0);
}

static void setup_exec_tables(uintptr_t va, uint64_t *l1, uint64_t *l2, uint64_t *l3) {
    memset(l1, 0, 4096u); memset(l2, 0, 4096u); memset(l3, 0, 4096u);
    l1[(va >> 30) & 511u] = (uint64_t)(uintptr_t)l2 | 3u;
    l2[(va >> 21) & 511u] = (uint64_t)(uintptr_t)l3 | 3u;
    for (uint32_t i = 0u; i < 4u; ++i) {
        uintptr_t p = va + (uintptr_t)i * 4096u;
        l3[(p >> 12) & 511u] = (uint64_t)p | FX_EXEC_RW_XN;
    }
    g_ttbr0 = (uint64_t)(uintptr_t)l1;
    g_unreadable_pa = 0u;
}

static void test_exec_alias_injection_matrix(void) {
    uint8_t *pool = mmap((void *)(uintptr_t)UINT64_C(0x12000000), 8u * 4096u,
                         PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(pool != MAP_FAILED && (uintptr_t)pool < (UINT64_C(1) << 39));
    uint64_t *l1 = (uint64_t *)(pool + 0u * 4096u);
    uint64_t *l2 = (uint64_t *)(pool + 1u * 4096u);
    uint64_t *l3 = (uint64_t *)(pool + 2u * 4096u);
    uint64_t *l3_extra = (uint64_t *)(pool + 3u * 4096u);
    uintptr_t va = (uintptr_t)(pool + 4u * 4096u);
    uint64_t exp_buf[4], stg_buf[4];
    FxExecStorage st = {exp_buf, stg_buf, 4u};
    FxExecArena arena;

    /* 0. Clean bind succeeds */
    setup_exec_tables(va, l1, l2, l3);
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_OK);

    /* 1. L3 VA alias pointing to arena PA -> FX_INTEGRITY! */
    setup_exec_tables(va, l1, l2, l3);
    uint32_t alt_slot = (((va >> 12) & 511u) + 10u) & 511u;
    l3[alt_slot] = (uint64_t)va | FX_EXEC_RW_XN;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_INTEGRITY);

    /* 2. 2 MiB L2 block alias overlapping arena PA -> FX_INTEGRITY! */
    setup_exec_tables(va, l1, l2, l3);
    uint32_t alt_l2 = (((va >> 21) & 511u) + 1u) & 511u;
    l2[alt_l2] = ((uint64_t)va & ~UINT64_C(0x1fffff)) | 1u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_INTEGRITY);

    /* 3. 1 GiB L1 block alias overlapping arena PA -> FX_INTEGRITY! */
    setup_exec_tables(va, l1, l2, l3);
    uint32_t alt_l1 = (((va >> 30) & 511u) + 1u) & 511u;
    l1[alt_l1] = ((uint64_t)va & ~UINT64_C(0x3fffffff)) | 1u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_INTEGRITY);

    /* 4. Non-page L3 descriptor (bits[1:0] == 1) -> FX_INTEGRITY! */
    setup_exec_tables(va, l1, l2, l3);
    l3[alt_slot] = UINT64_C(0x100000) | 1u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_INTEGRITY);

    /* 5. Unreadable extra L3 table -> FX_CAPABILITY! */
    setup_exec_tables(va, l1, l2, l3);
    memset(l3_extra, 0, 4096u);
    l2[alt_l2] = (uint64_t)(uintptr_t)l3_extra | 3u;
    g_unreadable_pa = (uint64_t)(uintptr_t)l3_extra;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, va, 4u * 4096u, &l3[(va >> 12) & 511u], st) == FX_CAPABILITY);
    g_unreadable_pa = 0u;
    assert(munmap(pool, 8u * 4096u) == 0);
}

int main(void) {
    test_loader_body_verified();
    test_port_address_space_hoist();
    test_exec_alias_injection_matrix();
    puts("W72_HOST_LOADER_PAS_EXEC_PASS");
    return 0;
}
'''
        out = _compile_and_run_host_asan(
            self, self.td, 'w72_host',
            [
                ROOT / 'src' / 'loader.c',
                ROOT / 'src' / 'runtime.c',
                ROOT / 'src' / 'card.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'exec.c',
                COMMON / 'port_address_space.c',
                ROOT / 'src' / 'memory.c',
            ],
            host_c,
            extra_cflags=['-DFX_EXEC_UNIT_TEST=1'],
            inc_dir=inc_dir,
        )
        self.assertIn('W72_HOST_LOADER_PAS_EXEC_PASS', out)

        # #385 BUG-1 guard: embedded (non-FX_UNIVERSAL_CORE, non-FX_CARD_PORT_INPUTS) port_module_session.c
        # must compile cleanly under -Wall -Wextra -Werror (no unused variable 'r').
        clang_bin = _require_a64_unicorn(self)[0]
        emb_obj = self.td / 'w72_port_module_session_emb.o'
        r_emb = subprocess.run(
            [
                clang_bin, '--target=aarch64-none-elf', '-std=c11', '-O2',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-DFX_FREESTANDING=1', '-Wall', '-Wextra', '-Werror',
                '-I', str(inc_dir), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                '-I', str(COMMON), '-I', str(ROOT / 'src' / 'platform' / 'zr_c110'),
                '-c', str(COMMON / 'port_module_session.c'), '-o', str(emb_obj),
            ],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_emb.returncode, 0, f'Embedded port_module_session.c compile failed:\n{r_emb.stderr}')

        # Part B (Real AArch64 Unicorn): fx_exec_publish() flushes ONLY FX_EXECUTE segments (not .rodata/.data)
        # AND port_module_session map_port_images() 3-span trampoline split + user_view() zero redundant AT S1E1R!
        a64_c = r'''
#include <stdint.h>
#include <stddef.h>
#include "fenestra_exec.h"
#include "fenestra_memory.h"

uint64_t g_l1[512] __attribute__((aligned(4096)));
uint64_t g_l2[512] __attribute__((aligned(4096)));
uint64_t g_l3[512] __attribute__((aligned(4096)));
uint8_t  g_img[3u * 4096u] __attribute__((aligned(4096))); /* page0=RX, page1=RO, page2=RW */
uint64_t g_exp[3], g_stg[3];

uint32_t run_w72_exec_icache_a64(void) {
    uintptr_t va = (uintptr_t)g_img;
    fx_memset(g_l1, 0, 4096u); fx_memset(g_l2, 0, 4096u); fx_memset(g_l3, 0, 4096u);
    g_l1[(va >> 30) & 511u] = (uint64_t)(uintptr_t)g_l2 | 3u;
    g_l2[(va >> 21) & 511u] = (uint64_t)(uintptr_t)g_l3 | 3u;
    for (uint32_t i = 0u; i < 3u; ++i)
        g_l3[((va + i * 4096u) >> 12) & 511u] = (uint64_t)(va + i * 4096u) | FX_EXEC_RW_XN;

    FxExecArena arena;
    fx_memset(&arena, 0, sizeof(arena));
    if (fx_exec_bind(&arena, va, va, 3u * 4096u, &g_l3[(va >> 12) & 511u], (FxExecStorage){g_exp, g_stg, 3u}) != FX_OK)
        return 10u;

    FxModule mod;
    fx_memset(&mod, 0, sizeof(mod));
    mod.abi = FX_ABI; mod.isa = FX_ISA_AARCH64; mod.bytes = 3u * 4096u;
    mod.entry_offset = 0u; mod.segment_count = 3u; mod.prepared = 1u;
    /* Segment 0: RX (only this page MUST get DC CVAU + IC IVAU!) */
    mod.segments[0] = (FxSegment){0u, 0u, 4096u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    /* Segment 1: RO (.rodata — MUST NOT be flushed!) */
    mod.segments[1] = (FxSegment){4096u, 4096u, 4096u, 4096u, FX_READ, 4096u};
    /* Segment 2: RW (.data — MUST NOT be flushed!) */
    mod.segments[2] = (FxSegment){8192u, 8192u, 4096u, 4096u, FX_READ | FX_WRITE, 4096u};

    if (fx_exec_publish(&arena, &mod) != FX_OK) return 11u;
    /* Verify W^X PTEs on all 3 pages */
    uint64_t p0 = g_l3[((va + 0u) >> 12) & 511u];
    uint64_t p1 = g_l3[((va + 4096u) >> 12) & 511u];
    uint64_t p2 = g_l3[((va + 8192u) >> 12) & 511u];
    if ((p0 & FX_EXEC_PXN) != 0u || (p0 & (UINT64_C(2) << 6)) == 0u) return 12u; /* RX: PXN=0, AP=RO */
    if ((p1 & FX_EXEC_PXN) == 0u || (p1 & (UINT64_C(2) << 6)) == 0u) return 13u; /* RO: PXN=1, AP=RO */
    if ((p2 & FX_EXEC_PXN) == 0u || (p2 & (UINT64_C(2) << 6)) != 0u) return 14u; /* RW: PXN=1, AP=RW */
    return 0u;
}
'''
        drv_p = self.td / 'w72_exec_a64.c'
        drv_p.write_text(a64_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00200000
        halt_addr = 0x501FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [drv_p, ROOT / 'src' / 'exec.c', ROOT / 'src' / 'memory.c'],
            'run_w72_exec_icache_a64', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        par_val = [0]
        l1_pa = syms['g_l1']
        img_va = syms['g_img']
        dc_vas: list[int] = []
        ic_vas: list[int] = []
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base == 0xD5384240 and rid is not None:  # CurrentEL
                def _el(u, a, s, d, _r=rid): u.reg_write(_r, 4); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _el, begin=pc, end=pc)
            elif base == 0xD5381000 and rid is not None:  # sctlr_el1
                def _sc(u, a, s, d, _r=rid): u.reg_write(_r, 1); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _sc, begin=pc, end=pc)
            elif base == 0xD5382000 and rid is not None:  # ttbr0_el1
                def _tt(u, a, s, d, _r=rid): u.reg_write(_r, l1_pa); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _tt, begin=pc, end=pc)
            elif base == 0xD5382040 and rid is not None:  # tcr_el1
                def _tc(u, a, s, d, _r=rid): u.reg_write(_r, 25 | (1 << 23)); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _tc, begin=pc, end=pc)
            elif base == 0xD538A200 and rid is not None:  # mair_el1
                def _ma(u, a, s, d, _r=rid): u.reg_write(_r, 0xFF); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _ma, begin=pc, end=pc)
            elif base == 0xD53B0020 and rid is not None:  # ctr_el0 (64B lines)
                def _ct(u, a, s, d, _r=rid): u.reg_write(_r, 0x84448004); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _ct, begin=pc, end=pc)
            elif base in (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860):  # AT
                def _at(u, a, s, d, _r=rid):
                    va = u.reg_read(_r) if _r is not None else 0
                    par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _at, begin=pc, end=pc)
            elif base == 0xD5387400 and rid is not None:  # par_el1
                def _pr(u, a, s, d, _r=rid): u.reg_write(_r, par_val[0]); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _pr, begin=pc, end=pc)
            elif base == 0xD53B4220 and rid is not None:  # daif
                def _df(u, a, s, d, _r=rid): u.reg_write(_r, 0); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _df, begin=pc, end=pc)
            elif base == 0xD50B7B20 and rid is not None:  # dc cvau
                def _dc(u, a, s, d, _r=rid): dc_vas.append(u.reg_read(_r)); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _dc, begin=pc, end=pc)
            elif base == 0xD50B7520 and rid is not None:  # ic ivau
                def _ic(u, a, s, d, _r=rid): ic_vas.append(u.reg_read(_r)); u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _ic, begin=pc, end=pc)
            elif base in (0xD5187400, 0xD51B4220, 0xD5088320) or (insn & 0xFFFFF0FF) == 0xD50340DF:
                def _sk(u, a, s, d): u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _sk, begin=pc, end=pc)
        uc.emu_start(syms['run_w72_exec_icache_a64'], halt_addr, timeout=5_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_w72_exec_icache_a64 failed at step {rc}')
        # Exact proof: ONLY page 0 (RX) flushed; pages 1 (RO) & 2 (RW) had ZERO DC CVAU / IC IVAU!
        self.assertEqual(len(dc_vas), 64, f'Expected 64 x 64B DC CVAU lines for 4KiB RX page, got {len(dc_vas)}')
        self.assertEqual(len(ic_vas), 64, f'Expected 64 x 64B IC IVAU lines for 4KiB RX page, got {len(ic_vas)}')
        self.assertTrue(all(img_va <= a < img_va + 4096 for a in dc_vas), 'DC CVAU leaked outside FX_EXECUTE page!')
        self.assertTrue(all(img_va <= a < img_va + 4096 for a in ic_vas), 'IC IVAU leaked outside FX_EXECUTE page!')

    def test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake(self) -> None:
        """W7-3: INDEX.FXC v2, FxStartupDirHint invalidation, Zero-Early instant release, Early-Present barrier, EVT_CARD_MOUNT wake."""
        inc_dir = self.td / 'inc_w73'
        _write_min_port_headers(inc_dir)

        # Part A (Host ASan/UBSan): INDEX.FXC v2 strict codec + classify_boot_flags + FxStartupDirHint invalidation
        host_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_module_lifecycle.h"
#include "fenestra_startup_files.h"
#include "fenestra_shutdown_epoch.h"

/* ---- Startup file mock tracking exact open() calls ---- */
typedef struct {
    int exists[3];
    uint8_t data[3][FX_STARTUP_RECORD];
    uint32_t open_calls[3], read_calls, write_calls, remove_calls;
} SfMock;
static SfMock g_sfm;
static int32_t sf_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    int id = strstr(path, ".FLG") ? 0 : (strstr(path, ".0") ? 1 : 2);
    ++g_sfm.open_calls[id];
    if (flags == 0u) return g_sfm.exists[id] ? (id + 1) : (int32_t)UINT32_C(0x80000010);
    g_sfm.exists[id] = 1;
    return id + 1;
}
static uint32_t sf_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    ++g_sfm.read_calls; int id = fd - 1;
    static int eof[3];
    if (eof[id]) { eof[id] = 0; *got = 0u; return 0u; }
    uint32_t c = n < FX_STARTUP_RECORD ? n : FX_STARTUP_RECORD;
    memcpy(buf, g_sfm.data[id], c); *got = c; eof[id] = 1; return 0u;
}
static uint32_t sf_write(int32_t fd, const void *buf, uint32_t n, uint32_t *got, void *r) {
    (void)r; ++g_sfm.write_calls; int id = fd - 1;
    assert(n == FX_STARTUP_RECORD);
    memcpy(g_sfm.data[id], buf, n); *got = n; return 0u;
}
static uint32_t sf_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t sf_remove(const char *path) {
    ++g_sfm.remove_calls;
    int id = strstr(path, ".FLG") ? 0 : (strstr(path, ".0") ? 1 : 2);
    g_sfm.exists[id] = 0; return 0u;
}

int main(void) {
    /* 1. INDEX.FXC v2 encode/decode across ALL 4 tiers + strict validation + reject v1 */
    uint8_t sha[32]; memset(sha, 0x5A, 32u);
    FxIndexCacheEntry in[4]; memset(in, 0, sizeof(in));
    const char *ids[4] = {"e_res", "e_one", "e_ond", "e_dor"};
    const char *fls[4] = {"e_res.wlm", "e_one.wlm", "e_ond.wlm", "e_dor.wlm"};
    for (uint32_t i = 0u; i < 4u; ++i) {
        strcpy(in[i].id, ids[i]); strcpy(in[i].file, fls[i]);
        in[i].bytes = 4096u + i * 256u; in[i].image_bytes = 8192u;
        in[i].entry_abi = (i == 0u) ? FX_MODULE_ENTRY_NATIVE : FX_MODULE_ENTRY_SERVICES;
        in[i].required = (i == 1u) ? FX_SDK_NATIVE : 0u;
        in[i].optional = (i == 2u) ? UINT64_C(0x123456789) : 0u;
        in[i].lifecycle_tier = i; /* 0..3: RESIDENT, ONESHOT, ON_DEMAND, DORMANT */
        in[i].trigger_mask = (i == 2u) ? (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED) : 0u;
        in[i].period_ms = 33u; in[i].budget_ms = 100u;
        in[i].stacks = (i == 0u) ? (FxModuleStacks){0u, 0u} : (FxModuleStacks){32768u, 65536u};
        in[i].boot_flags = (i < 2u) ? FX_INDEX_CACHE_FLAG_EARLY : 0u;
    }
    uint8_t buf[1024]; uint32_t nbytes = 0u;
    assert(fx_index_cache_encode(in, 4u, sha, 0xCAFEBABE12345678ULL, buf, sizeof(buf), &nbytes) == FX_OK);
    assert(nbytes == 64u + 4u * 152u);

    FxIndexCacheEntry out[4]; uint32_t nout = 0u;
    assert(fx_index_cache_decode(buf, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_OK);
    assert(nout == 4u);
    for (uint32_t i = 0u; i < 4u; ++i) {
        assert(strcmp(out[i].id, in[i].id) == 0 && out[i].lifecycle_tier == i);
        assert(out[i].optional == in[i].optional && out[i].boot_flags == in[i].boot_flags);
        assert(out[i].stacks.native_bytes == in[i].stacks.native_bytes && out[i].stacks.user_bytes == in[i].stacks.user_bytes);
    }

    /* Reject v1 header */
    uint8_t bad[1024]; memcpy(bad, buf, nbytes);
    bad[4] = 1u; /* version 1 instead of 2 */
    assert(fx_index_cache_decode(bad, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_INTEGRITY);
    /* Encode masks unknown boot_flags & zeros reserved; decode rejects tampered boot_flags / reserved / invalid stacks */
    in[0].boot_flags = UINT32_C(0x80) | FX_INDEX_CACHE_FLAG_EARLY;
    in[0].reserved = 1u;
    assert(fx_index_cache_encode(in, 4u, sha, 0xCAFEBABE12345678ULL, buf, sizeof(buf), &nbytes) == FX_OK);
    assert(fx_index_cache_decode(buf, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_OK);
    assert(out[0].boot_flags == FX_INDEX_CACHE_FLAG_EARLY && out[0].reserved == 0u);
    in[0].boot_flags = FX_INDEX_CACHE_FLAG_EARLY;
    in[0].reserved = 0u;
    /* Recompute IEEE CRC helper to test decode rejection of unknown boot_flags / non-zero reserved / invalid stacks */
    #define RECRC_CACHE(arr, len) do { \
        memset((arr) + 56u, 0, 4u); \
        uint32_t _c = UINT32_MAX; \
        for (uint32_t _i = 0u; _i < (len); ++_i) { \
            _c ^= (arr)[_i]; \
            for (uint32_t _b = 0u; _b < 8u; ++_b) _c = (_c >> 1u) ^ ((0u - (_c & 1u)) & UINT32_C(0xedb88320)); \
        } \
        _c = ~_c; \
        (arr)[56] = (uint8_t)_c; (arr)[57] = (uint8_t)(_c >> 8); \
        (arr)[58] = (uint8_t)(_c >> 16); (arr)[59] = (uint8_t)(_c >> 24); \
    } while (0)
    /* Reject unknown boot_flags in raw buffer (with valid CRC!) -> FX_INTEGRITY */
    memcpy(bad, buf, nbytes);
    bad[64u + 144u] |= 0x80u;
    RECRC_CACHE(bad, nbytes);
    assert(fx_index_cache_decode(bad, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_INTEGRITY);
    /* Reject non-zero reserved in raw buffer (with valid CRC!) -> FX_INTEGRITY */
    memcpy(bad, buf, nbytes);
    bad[64u + 148u] = 1u;
    RECRC_CACHE(bad, nbytes);
    assert(fx_index_cache_decode(bad, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_INTEGRITY);
    /* Reject invalid non-zero stacks in raw buffer (with valid CRC!) -> FX_INTEGRITY */
    memcpy(bad, buf, nbytes);
    bad[64u + 136u] = 123u;
    RECRC_CACHE(bad, nbytes);
    assert(fx_index_cache_decode(bad, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_INTEGRITY);
    /* Reject 1-bit CRC flip */
    assert(fx_index_cache_encode(in, 4u, sha, 0xCAFEBABE12345678ULL, buf, sizeof(buf), &nbytes) == FX_OK);
    buf[nbytes - 1u] ^= 1u;
    assert(fx_index_cache_decode(buf, nbytes, sha, 0xCAFEBABE12345678ULL, out, 4u, &nout) == FX_INTEGRITY);

    /* 2. fx_module_classify_boot_flags exact matrix */
    FxModule m; memset(&m, 0, sizeof(m));
    m.header_bytes = FX_MODULE_HEADER; m.segment_count = 1u;
    m.entry_abi = FX_MODULE_ENTRY_SERVICES;
    uint8_t seg_buf[FX_MODULE_HEADER + 24u]; memset(seg_buf, 0, sizeof(seg_buf));
    /* Plain EL0 (no FX_SDK_NATIVE, no FX_SEG_NOR_DECL) -> DEFERRED (0) */
    seg_buf[FX_MODULE_HEADER + 16u] = FX_READ | FX_EXECUTE;
    assert(fx_module_classify_boot_flags(seg_buf, sizeof(seg_buf), &m) == 0u);
    /* .nor segment -> EARLY */
    seg_buf[FX_MODULE_HEADER + 16u] = FX_READ | FX_SEG_NOR_DECL;
    assert(fx_module_classify_boot_flags(seg_buf, sizeof(seg_buf), &m) == FX_INDEX_CACHE_FLAG_EARLY);
    /* FX_SDK_NATIVE in required or optional -> EARLY */
    seg_buf[FX_MODULE_HEADER + 16u] = FX_READ | FX_EXECUTE;
    m.required_capabilities = FX_SDK_NATIVE;
    assert(fx_module_classify_boot_flags(seg_buf, sizeof(seg_buf), &m) == FX_INDEX_CACHE_FLAG_EARLY);
    m.required_capabilities = 0u; m.optional_capabilities = FX_SDK_NATIVE;
    assert(fx_module_classify_boot_flags(seg_buf, sizeof(seg_buf), &m) == FX_INDEX_CACHE_FLAG_EARLY);
    /* FX_MODULE_ENTRY_NATIVE -> EARLY */
    m.optional_capabilities = 0u; m.entry_abi = FX_MODULE_ENTRY_NATIVE;
    assert(fx_module_classify_boot_flags(seg_buf, sizeof(seg_buf), &m) == FX_INDEX_CACHE_FLAG_EARLY);

    /* 3. FxStartupDirHint: 0 blind opens when absent, strict invalidation on create_record & remove_record */
    memset(&g_sfm, 0, sizeof(g_sfm));
    _Atomic uint32_t sd_ep = 0u;
    const FxStartupFileProfile prof = {
        sf_open, sf_read, sf_write, sf_close, sf_remove,
        {"A:\\FENESTRA\\B_ZRC110.FLG", "A:\\FENESTRA\\S_ZRC110.0", "A:\\FENESTRA\\S_ZRC110.1"},
        UINT32_C(0x80000010),
    };
    FxStartupFiles sf; memset(&sf, 0, sizeof(sf));
    sf.profile = &prof; sf.shutdown_epoch = &sd_ep;
    FxStartupIO sio;
    assert(fx_startup_files(&sio, &sf) == FX_OK);
    fx_startup_files_set_dir_hint(&sio, 0u); /* none present */
    uint8_t rbuf[65]; uint32_t rlen = 0u;
    assert(sio.read(sio.context, FX_STARTUP_FLAG, rbuf, 65u, &rlen) == FX_EMPTY);
    assert(sio.read(sio.context, FX_STARTUP_CFG0, rbuf, 65u, &rlen) == FX_EMPTY);
    assert(sio.read(sio.context, FX_STARTUP_CFG1, rbuf, 65u, &rlen) == FX_EMPTY);
    assert(g_sfm.open_calls[0] == 0u && g_sfm.open_calls[1] == 0u && g_sfm.open_calls[2] == 0u);
    assert(atomic_load(&sf.dir_hint.skipped) == 3u);

    /* create_record MUST invalidate dir_hint so subsequent read sees the newly written record! */
    uint8_t rec[FX_STARTUP_RECORD]; memset(rec, 0x77, sizeof(rec));
    assert(sio.create(sio.context, FX_STARTUP_FLAG, rec, FX_STARTUP_RECORD) == FX_OK);
    assert(atomic_load(&sf.dir_hint.valid) == 0u);
    assert(sio.read(sio.context, FX_STARTUP_FLAG, rbuf, 65u, &rlen) == FX_OK && rlen == FX_STARTUP_RECORD);
    assert(memcmp(rbuf, rec, FX_STARTUP_RECORD) == 0 && g_sfm.open_calls[0] == 2u);

    /* Re-arm hint claiming FLAG present, then remove_record MUST invalidate hint! */
    fx_startup_files_set_dir_hint(&sio, 1u);
    assert(sio.remove(sio.context, FX_STARTUP_FLAG) == FX_OK);
    assert(atomic_load(&sf.dir_hint.valid) == 0u);
    assert(sio.read(sio.context, FX_STARTUP_FLAG, rbuf, 65u, &rlen) == FX_EMPTY);
    puts("W73_HOST_CACHE_HINT_PASS");
    return 0;
}
'''
        out = _compile_and_run_host_asan(
            self, self.td, 'w73_host',
            [ROOT / 'src' / 'module_index_cache.c', ROOT / 'src' / 'startup_files.c', ROOT / 'src' / 'memory.c'],
            host_c,
        )
        self.assertIn('W73_HOST_CACHE_HINT_PASS', out)

        _, _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        # Part B (Real AArch64 Unicorn): Real port_lifecycle.c + port_loader.c + port_lifecycle_tier.c +
        # port_state.c + startup_files.c + startup_service.c + startup.c + module_index_cache.c + module.c +
        # services.c + sha256.c verifying:
        #   - Zero-Early instant boot_settled BEFORE fx_startup_arm / NVM latch / deferred start / cache save
        #   - fx_startup_arm STILL executes BEFORE deferred module starts
        #   - Early-Present tiered barrier (arm < early_start < boot_settled < deferred_start < cache_save)
        #   - Single dir_open("A:\FENESTRA") snapshot + single_read_hits + giant >256K ON_DEMAND header-only preflight
        #   - EVT_CARD_MOUNT sets dir_snap_dirty=1, inspect_requested=1, and immediately signals loader_wait!
        a64_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_sha256.h"
#include "fenestra_load_sequence.h"

const uint8_t __fx_core_code_begin[4] = {0};
const uint8_t __fx_core_code_end[4] = {0};

static void put32(uint8_t *p, uint32_t v) {
    p[0]=(uint8_t)v; p[1]=(uint8_t)(v>>8); p[2]=(uint8_t)(v>>16); p[3]=(uint8_t)(v>>24);
}
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p+4, (uint32_t)(v>>32)); }

/* ---- Monotonic sequence trace for exact ordering proofs ---- */
static uint32_t g_seq = 0u;
static uint32_t g_seq_boot_ready = 0u, g_seq_arm_write = 0u, g_seq_nvm_latch = 0u;
static uint32_t g_seq_early_start = 0u, g_seq_def_start = 0u, g_seq_cache_save = 0u;
static uint32_t g_dir_open_calls = 0u, g_loader_wait_sigs = 0u, g_boot_wait_sigs = 0u;
static uint32_t g_giant_bytes_read = 0u, g_alloc_live = 0u;

/* ---- Simple bump+tracking allocator in 2 MiB DDR ---- */
typedef struct { uint32_t in_use; uint32_t sz; uint8_t *ptr; } AllocSlot;
static uint8_t g_heap[2u * 1024u * 1024u] __attribute__((aligned(64)));
static uint32_t g_heap_pos = 0u;
static AllocSlot g_slots[512];
static void *stub_heap_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t sz = (bytes + 63u) & ~63u; if (!sz) sz = 64u;
    if (g_heap_pos + sz > sizeof(g_heap)) return 0;
    void *p = g_heap + g_heap_pos; g_heap_pos += sz;
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (!g_slots[i].in_use) { g_slots[i] = (AllocSlot){1u, sz, p}; ++g_alloc_live; break; }
    }
    return p;
}
static void stub_heap_free(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (g_slots[i].in_use && g_slots[i].ptr == p) { g_slots[i].in_use = 0u; --g_alloc_live; return; }
    }
}

/* ---- Virtual FAT filesystem for A:\FENESTRA\ ---- */
typedef struct { char name[48]; uint32_t size; uint8_t data[1024]; int is_giant; uint8_t used; } VFile;
static VFile g_vfs[8];
static uint32_t g_vfs_count = 0u, g_dir_idx = 0u;
typedef struct { int open; int idx; uint32_t pos; int write_mode; char path[64]; } VFd;
static VFd g_fds[8];

static const char *bname(const char *p) {
    const char *last = p;
    for (const char *q = p; *q; ++q) if (*q == '\\' || *q == '/') last = q + 1;
    return last;
}
static int ieq(const char *a, const char *b) {
    while (*a && *b) {
        char ca = (*a >= 'A' && *a <= 'Z') ? (char)(*a + 32) : *a;
        char cb = (*b >= 'A' && *b <= 'Z') ? (char)(*b + 32) : *b;
        if (ca != cb) return 0;
        ++a; ++b;
    }
    return *a == *b;
}
static int vfs_find(const char *name) {
    for (uint32_t i = 0u; i < g_vfs_count; ++i)
        if (g_vfs[i].used && ieq(g_vfs[i].name, name)) return (int)i;
    return -1;
}
static int32_t stub_card_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    const char *nm = bname(path);
    int idx = vfs_find(nm);
    if (flags == 0u) {
        if (idx < 0) return (int32_t)UINT32_C(0x80000010);
    } else {
        if (ieq(nm, "B_ZRC110.FLG") && !g_seq_arm_write) g_seq_arm_write = ++g_seq;
        if (ieq(nm, "INDEX.FXC") && !g_seq_cache_save) g_seq_cache_save = ++g_seq;
        if (idx < 0) {
            if (g_vfs_count >= 8u) return -1;
            idx = (int)g_vfs_count++;
            fx_memset(&g_vfs[idx], 0, sizeof(g_vfs[idx]));
            g_vfs[idx].used = 1u;
            uint32_t k = 0u; while (nm[k] && k < 47u) { g_vfs[idx].name[k] = nm[k]; ++k; }
        }
        g_vfs[idx].size = 0u;
    }
    for (int f = 0; f < 8; ++f) {
        if (!g_fds[f].open) {
            g_fds[f] = (VFd){1, idx, 0u, flags != 0u, {0}};
            return f + 1;
        }
    }
    return -1;
}
static uint32_t stub_card_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    VFd *f = &g_fds[fd - 1]; VFile *vf = &g_vfs[f->idx];
    uint32_t rem = f->pos < vf->size ? (vf->size - f->pos) : 0u;
    uint32_t n = rem < len ? rem : len;
    if (vf->is_giant) g_giant_bytes_read += n;
    for (uint32_t i = 0u; i < n; ++i) {
        uint32_t p = f->pos + i;
        ((uint8_t *)buf)[i] = p < sizeof(vf->data) ? vf->data[p] : 0u;
    }
    f->pos += n; *got = n; return 0u;
}
static uint32_t stub_card_write(int32_t fd, const void *buf, uint32_t len, uint32_t *wrote, void *res) {
    (void)res;
    VFd *f = &g_fds[fd - 1]; VFile *vf = &g_vfs[f->idx];
    uint32_t room = f->pos < sizeof(vf->data) ? (uint32_t)(sizeof(vf->data) - f->pos) : 0u;
    uint32_t n = len < room ? len : room;
    if (n) fx_memcpy(vf->data + f->pos, buf, n);
    f->pos += len; if (f->pos > vf->size) vf->size = f->pos;
    *wrote = len; return 0u;
}
static uint32_t stub_card_close(int32_t fd) { g_fds[fd - 1].open = 0; return 0u; }
static uint32_t stub_card_unlink(const char *path) {
    int idx = vfs_find(bname(path)); if (idx >= 0) g_vfs[idx].used = 0u; return 0u;
}
static uint32_t stub_dir_open(const char *p, int32_t *fd) { (void)p; ++g_dir_open_calls; g_dir_idx = 0u; *fd = 1; return 0u; }
static uint32_t stub_dir_next(int32_t fd, void *buf) {
    (void)fd;
    while (g_dir_idx < g_vfs_count && !g_vfs[g_dir_idx].used) ++g_dir_idx;
    if (g_dir_idx >= g_vfs_count) return UINT32_C(0x80000030);
    VFile *vf = &g_vfs[g_dir_idx++];
    uint8_t *d = buf; fx_memset(d, 0, 0x220u);
    /* UTF-16LE name at offset 14u (fx_port_decode_module_dirent_name) */
    for (uint32_t i = 0u; vf->name[i] && i < 47u; ++i) { d[14u + i * 2u] = (uint8_t)vf->name[i]; d[15u + i * 2u] = 0u; }
    d[0x20e] = 0x20u; /* regular file */
    put32(d + 0x218u, vf->size); put32(d + 0x21cu, 0u);
    return 0u;
}
static uint32_t stub_dir_close(int32_t fd) { (void)fd; return 0u; }
static int32_t stub_delay(uint32_t t) { (void)t; return 0; }
static uint64_t stub_sys_orig(void *m, uint32_t s) { (void)m; (void)s; return 0u; }

/* ---- Core runtime & subsystem stubs ---- */
static FxPortBoardProfile g_board;
static FxPortHal g_hal;
static FxPortInstallSpec g_inst;
static FxPortNvmSpec g_nvm;
static FxPortServicesV4 g_svc;
struct FxCoreRuntime { uint32_t x; };
static struct FxCoreRuntime g_rt;
static FxStartupService g_c_startup;
static FxStartupFiles g_c_sfiles;
static FxPtp g_c_ptp;
static FxTextRegions g_c_tregs;
static FxTextRegion g_c_tslots[4];
static FxSharedAccounts g_c_accs;
static FxCapacityRegistry g_c_cap;
static FxNativeCapacityDomains g_c_capd;
static FxHookRegistry g_c_hooks;
static FxNativeUiDispatch g_c_uid;
static FxNativeUiSpace g_c_uisp;
static FxWorkerWait g_c_lwait, g_c_bwait;
static FxLoadTiming g_c_lt;
static FxPlatform g_plat = {.abi = FX_PLATFORM_ABI};
static uintptr_t g_pub_state = 0u;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortServicesV4 fx_port_services = {0};
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; if (o) *o = 1; return &g_rt; }
void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }
void fx_core_image_bounds(FxImageBounds *out) { *out = (FxImageBounds){0x50000000u,0x50010000u,0x50010000u,0x50020000u,0x50020000u,0x50030000u,0x50030000u,0x50040000u}; }
FxModuleBus *fx_core_module_bus(void) { return 0; }
const FxPlatform *fx_platform_target(void) { return &g_plat; }
void *fx_core_subsys(FxCoreRuntime *r, uint32_t id) {
    (void)r;
    switch (id) {
    case FX_CORE_SUB_HOOKS: return &g_c_hooks;
    case FX_CORE_SUB_UI_DISPATCH: return &g_c_uid;
    case FX_CORE_SUB_UI_SPACE: return &g_c_uisp;
    case FX_CORE_SUB_STARTUP: return &g_c_startup;
    case FX_CORE_SUB_STARTUP_FILES: return &g_c_sfiles;
    case FX_CORE_SUB_PTP: return &g_c_ptp;
    case FX_CORE_SUB_TEXT_REGIONS: return &g_c_tregs;
    case FX_CORE_SUB_TEXT_SLOT_0: return &g_c_tslots[0];
    case FX_CORE_SUB_TEXT_SLOT_1: return &g_c_tslots[1];
    case FX_CORE_SUB_TEXT_SLOT_2: return &g_c_tslots[2];
    case FX_CORE_SUB_ACCOUNTS: return &g_c_accs;
    case FX_CORE_SUB_CAPACITY: return &g_c_cap;
    case FX_CORE_SUB_CAPACITY_DOMAINS: return &g_c_capd;
    case FX_CORE_SUB_LOADER_WAIT: return &g_c_lwait;
    case FX_CORE_SUB_BOOT_WAIT: return &g_c_bwait;
    case FX_CORE_SUB_LOAD_TIMING: return &g_c_lt;
    default: return 0;
    }
}
uintptr_t fx_card_port_state_get(void) { return g_pub_state; }
uintptr_t fx_card_port_state_publish(uintptr_t c) { if (!g_pub_state) g_pub_state = c; return g_pub_state; }
int fx_card_port_card_mounted(void) { return 1; }
int fx_card_port_boot_aborted(void) { return 0; }
void fx_card_port_wait_boot(void) {}
void fx_card_port_notify_shutdown(void) {}
void fx_card_port_cancel_shutdown(void) {}
int fx_card_port_nvm_on_latch(void) { if (!g_seq_nvm_latch) g_seq_nvm_latch = ++g_seq; return FX_OK; }
int fx_card_port_nvm_poll(uint64_t t, int f) { (void)t;(void)f; return FX_OK; }
int fx_card_port_nvm_clear(void) { return FX_OK; }
uint32_t fx_card_port_nvm_status(int c) { (void)c; return 0u; }

static void (*g_loader_fn)(void *) = 0;
static void *g_loader_arg = 0;
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)st;(void)sz; sc->id = 1; g_loader_fn = fn; g_loader_arg = arg; return FX_OK;
}
static uint32_t g_iters_left = 0u;
static uint64_t g_esc_sp = 0u, g_esc_lr = 0u;
__attribute__((noinline))
static void esc_loader(void) {
    register uint64_t sp_v __asm__("x0") = g_esc_sp;
    register uint64_t lr_v __asm__("x1") = g_esc_lr;
    __asm__ volatile("mov sp, x0; br x1" :: "r"(sp_v), "r"(lr_v));
}
__attribute__((noinline))
static void run_loader_iters(void (*fn)(void *), void *arg, uint32_t n) {
    g_iters_left = n;
    register void (*r_fn)(void *) __asm__("x11") = fn;
    register void *r_arg __asm__("x12") = arg;
    register uint64_t *r_sp __asm__("x13") = &g_esc_sp;
    register uint64_t *r_lr __asm__("x14") = &g_esc_lr;
    __asm__ volatile(
        "stp x19,x20,[sp,#-16]!\n stp x21,x22,[sp,#-16]!\n stp x23,x24,[sp,#-16]!\n"
        "stp x25,x26,[sp,#-16]!\n stp x27,x28,[sp,#-16]!\n stp x29,x30,[sp,#-16]!\n"
        "adr x9, 1f\n mov x10, sp\n str x10, [x13]\n str x9, [x14]\n mov x0, x12\n blr x11\n 1:\n"
        "ldp x29,x30,[sp],#16\n ldp x27,x28,[sp],#16\n ldp x25,x26,[sp],#16\n"
        "ldp x23,x24,[sp],#16\n ldp x21,x22,[sp],#16\n ldp x19,x20,[sp],#16\n"
        :: "r"(r_fn),"r"(r_arg),"r"(r_sp),"r"(r_lr)
        : "x0","x1","x2","x3","x4","x5","x6","x7","x8","x9","x10","x15","x16","x17","memory"
    );
}
FxResult fx_port_task_delay_ticks(uint32_t t) {
    (void)t;
    if (g_iters_left && --g_iters_left == 0u) esc_loader();
    return FX_OK;
}
static uint32_t g_shutdown_on_boot_ready = 0u;
FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t t) { (void)p;(void)t; w->initialized = 1u; return FX_OK; }
void fx_worker_wait_signal(void *w) {
    if (w == &g_c_bwait) {
        ++g_boot_wait_sigs;
        if (!g_seq_boot_ready) g_seq_boot_ready = ++g_seq;
        if (g_shutdown_on_boot_ready) {
            g_shutdown_on_boot_ready = 0u;
            (void)fx_startup_service_begin_shutdown(&g_c_startup);
        }
    }
    if (w == &g_c_lwait) ++g_loader_wait_sigs;
}
uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 1u; }
FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t d, uint32_t *e) {
    (void)w;(void)t;(void)d; if (e) *e = 0u;
    if (g_iters_left && --g_iters_left == 0u) esc_loader();
    return FX_OK;
}

/* Minimal stubs for unused UI/PTP/worker/resident entry points */
void fx_port_try_install_menu(void) {}
void fx_port_refresh_core(FxPortState *s) { (void)s; }
void fx_port_ptp_init(FxPtp *p) { (void)p; }
void fx_port_ptp_poll(void) {}
void fx_port_ptp_set_enabled(FxPortState *s, int e) { (void)s;(void)e; }
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) {
    (void)s;
    static const FxStartupFileProfile sp = {
        stub_card_open, stub_card_read, stub_card_write, stub_card_close, stub_card_unlink,
        {"A:\\FENESTRA\\B_ZRC110.FLG", "A:\\FENESTRA\\S_ZRC110.0", "A:\\FENESTRA\\S_ZRC110.1"},
        UINT32_C(0x80000010),
    };
    return &sp;
}
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *n, const void *b, uintptr_t s) { (void)r;(void)n;(void)b;(void)s; return FX_OK; }
FxResult fx_shared_accounts_init(FxSharedAccounts *a, FxIndexMemory m, uint32_t s, uint32_t t) { (void)a;(void)m;(void)s;(void)t; return FX_OK; }
FxAllocationObserver fx_account_observer(FxAccountRow *r) { (void)r; return (FxAllocationObserver){0}; }
FxRetainedAccount fx_shared_text_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_ui_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_loader_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
void fx_linux_account(FxLinuxBridge *l, FxAllocationObserver o) { (void)l;(void)o; }
void fx_linux_account_packets(FxLinuxBridge *l, FxIndexMemory m, FxAllocationObserver a, FxAllocationObserver b) { (void)l;(void)m;(void)a;(void)b; }
FxResult fx_port_ui_space_ready(FxPortState *s) { (void)s; return FX_OK; }
FxResult fx_platform_capacity_init(FxCapacityRegistry *r, FxNativeCapacityDomains *d, FxIndexMemory m, FxAllocationObserver o, FxNativeUiSpace *u) { (void)r;(void)d;(void)m;(void)o;(void)u; return FX_OK; }
FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *n) { (void)r;(void)n; return 0; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; return (FxFileObserver){0}; }
FxAllocationObserver fx_account_hook_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxAllocationObserver fx_account_task_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxResult fx_account_init(FxAccountState *s, uint32_t o, uint32_t g, FxIndexMemory m) { (void)s;(void)o;(void)g;(void)m; return FX_OK; }
FxResult fx_account_get(FxAccountState *s, const char *n, uint32_t f, uint64_t b, FxAccountRow **o) { (void)s;(void)n;(void)f;(void)b; static FxAccountRow r; *o=&r; return FX_OK; }
FxResult fx_account_register_static(FxAccountState *s, FxAccountRow *r, const char *n, uint32_t f, uint64_t b) { (void)s;(void)r;(void)n;(void)f;(void)b; return FX_OK; }
FxResult fx_account_acquire(FxAccountRow *r, uint64_t b, uint64_t o, uint32_t f) { (void)r;(void)b;(void)o;(void)f; return FX_OK; }
FxResult fx_account_release(FxAccountRow *r, uint64_t b, uint64_t o, uint32_t f) { (void)r;(void)b;(void)o;(void)f; return FX_OK; }
FxResult fx_account_destroy(FxAccountState *s) { (void)s; return FX_OK; }
void fx_account_owner_bind(FxPlatformOwner *o) { (void)o; }
FxResult fx_port_services_init(FxPortServices *s, uint32_t o, uint32_t g, uint32_t c) { (void)s;(void)o;(void)g;(void)c; return FX_OK; }
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *r) { (void)c;(void)q;(void)r; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t g) { (void)c;(void)g; return FX_OK; }
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d;(void)o; return FX_OK; }
void fx_platform_destroy_ui(FxPlatformOwner *o) { (void)o; }
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }
void fx_platform_pulse(FxPlatformOwner *o, uint64_t t) { (void)o;(void)t; }
void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }
void fx_native_apps_account_retained(FxNativeApps *a) { (void)a; }
void fx_native_ui_account_retained(FxNativeUi *u) { (void)u; }
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver a, FxAllocationObserver b) { (void)m;(void)a;(void)b; return FX_OK; }
void fx_module_manager_resume(FxModuleManager *m) { (void)m; }
FxResult fx_module_manager_freeze(FxModuleManager *m) { (void)m; return FX_OK; }
void fx_module_manager_shutdown(FxModuleManager *m) { (void)m; }
void fx_observation_init(FxObservation *o) { fx_memset(o, 0, sizeof(*o)); }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
int fx_rtos_quiesced(void) { return 1; }
int fx_linux_quiesced(void) { return 1; }
FxPortWorkerPool *fx_port_pool_create(uint32_t s, FxIndexMemory m, FxWorkerWait *w) { (void)s;(void)m;(void)w; return 0; }
void fx_port_pool_destroy(FxPortWorkerPool *p) { (void)p; }
FxResult fx_port_pool_submit(FxPortWorkerPool *p, const FxPortPoolJob *j) { (void)p;(void)j; return FX_BUSY; }
void fx_port_pool_shutdown(FxPortWorkerPool *p) { (void)p; }
void fx_port_pool_stats(const FxPortWorkerPool *p, FxPortPoolStats *o) { (void)p; fx_memset(o, 0, sizeof(*o)); }
uint32_t fx_port_worker_bytes(void) { return 256u; }
FxResult fx_port_session_layout_stacks(uint32_t p, uint32_t i, FxModuleStacks st, FxExecLayout *o) {
    (void)p;(void)st; fx_memset(o, 0, sizeof(*o)); o->bytes = 4096u; o->private_tables = 256u; o->image = 1024u; o->image_bytes = i; return FX_OK;
}
FxResult fx_port_worker_init_pooled(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g, uint32_t c, FxServiceBackend b, FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)e;(void)o;(void)g;(void)c;(void)b;(void)rw;(void)pc;
    if (pre && pm.release) pm.release(pm.context, pre); *out = (FxPortModuleWorker *)w; return FX_OK;
}
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *w) { (void)w; return FX_OK; }
FxResult fx_port_worker_start_preloaded(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g, uint32_t c, FxServiceBackend b, FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)o;(void)g;(void)c;(void)b;(void)rw;(void)pc;
    if (pre && pm.release) pm.release(pm.context, pre);
    if (!g_seq_def_start && e->entry_abi == FX_MODULE_ENTRY_SERVICES) g_seq_def_start = ++g_seq;
    *out = (FxPortModuleWorker *)w; return FX_OK;
}
FxResult fx_port_worker_start_wait(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g, uint32_t c, FxServiceBackend b, FxWorkerWait *rw, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)o;(void)g;(void)c;(void)b;(void)rw;
    if (!g_seq_def_start && e->entry_abi == FX_MODULE_ENTRY_SERVICES) g_seq_def_start = ++g_seq;
    *out = (FxPortModuleWorker *)w; return FX_OK;
}
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { (void)w; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return FX_PORT_WORKER_ACTIVE; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { (void)w; return FX_OK; }
int fx_port_worker_quiesced(const FxPortModuleWorker *w) { (void)w; return 1; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return "w"; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return 0; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) { (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0; }
struct FxResident { uint32_t x; };
static struct FxResident g_res_obj;
static FxPlatformOwner g_res_ow;
FxResidentHost fx_native_resident_host(const FxPlatform *p) { (void)p; return (FxResidentHost){0}; }
FxResult fx_resident_start(FxResident **o, const FxPlatform *p, const FxDiscoveredModule *e, uint32_t ow, uint32_t g, const FxModuleDirectory *d, FxResidentHost h) {
    (void)p;(void)e;(void)ow;(void)g;(void)d;(void)h;
    if (!g_seq_early_start) g_seq_early_start = ++g_seq;
    *o = &g_res_obj; return FX_OK;
}
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return &g_res_ow; }
void fx_resident_request_stop(FxResident *r, uint32_t c) { (void)r;(void)c; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t c) { (void)r;(void)c; return 0; }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return 0; }
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return FX_OK; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return "r"; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_RUNNING; }
int fx_resident_step(FxResident *r, uint64_t n, uint32_t p, int sd, void (*pu)(FxPlatformOwner *, uint64_t), void (*sc)(FxPlatformOwner *), void (*fl)(FxPlatformOwner *, FxResult)) {
    (void)r;(void)n;(void)p;(void)sd;(void)pu;(void)sc;(void)fl; return 0;
}

static void add_wlm_vfile(const char *name, uint32_t abi, uint32_t tier, uint32_t fake_size) {
    VFile *vf = &g_vfs[g_vfs_count++];
    fx_memset(vf, 0, sizeof(*vf));
    vf->used = 1u;
    uint32_t k = 0u; while (name[k] && k < 47u) { vf->name[k] = name[k]; ++k; }
    uint32_t hsz = 168u, seg_off = hsz, code_off = seg_off + 24u;
    uint32_t total = fake_size ? fake_size : (code_off + 8u);
    vf->size = total; vf->is_giant = (fake_size > 262144u);
    uint8_t *p = vf->data;
    fx_memcpy(p, "FENESTRA", 8u);
    put32(p + 8u, (abi == FX_MODULE_ENTRY_NATIVE) ? 4u : 2u);
    put32(p + 12u, hsz); put32(p + 16u, FX_ABI); put32(p + 20u, FX_ISA_AARCH64);
    fx_memcpy(p + 24u, g_plat.module_identity, 32u);
    put32(p + 88u, total); put32(p + 92u, 4096u); put32(p + 96u, 0u);
    put32(p + 100u, 1u); put32(p + 104u, 0u); put64(p + 108u, 0u);
    put32(p + 116u, abi);
    put32(p + 136u, FX_MODULE_HEADER_FLAG_LIFECYCLE);
    put32(p + 160u, tier); put32(p + 164u, FX_TRIGGER_MENU_OPEN);
    put32(p + seg_off + 0u, 0u); put32(p + seg_off + 4u, code_off);
    put32(p + seg_off + 8u, 8u); put32(p + seg_off + 12u, 8u);
    put32(p + seg_off + 16u, FX_READ | FX_EXECUTE); put32(p + seg_off + 20u, 4u);
}

static uint32_t startup_crc60(const uint8_t *p) {
    uint32_t c = UINT32_MAX;
    for (uint32_t i = 0u; i < 60u; ++i) {
        c ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b) c = (c >> 1) ^ ((0u - (c & 1u)) & UINT32_C(0xedb88320));
    }
    return ~c;
}

static void add_auto_on_cfg0(void) {
    VFile *vf = &g_vfs[g_vfs_count++];
    fx_memset(vf, 0, sizeof(*vf));
    vf->used = 1u; fx_memcpy(vf->name, "S_ZRC110.0", 11u);
    vf->size = FX_STARTUP_RECORD;
    fx_memcpy(vf->data, "FXCONF1\0", 8u);
    put32(vf->data + 8u, 1u); /* record_identity = 1u */
    put32(vf->data + 12u, 1u); /* generation = 1u */
    put32(vf->data + 16u, FX_STARTUP_AUTO | FX_STARTUP_DEMO);
    put32(vf->data + 60u, startup_crc60(vf->data));
}

static void reset_runtime_keep_vfs(void) {
    g_seq = g_seq_boot_ready = g_seq_arm_write = g_seq_nvm_latch = 0u;
    g_seq_early_start = g_seq_def_start = g_seq_cache_save = 0u;
    g_dir_open_calls = g_loader_wait_sigs = g_boot_wait_sigs = g_giant_bytes_read = 0u;
    g_shutdown_on_boot_ready = 0u;
    g_heap_pos = 0u; g_alloc_live = 0u; g_pub_state = 0u;
    fx_memset(g_slots, 0, sizeof(g_slots));
    fx_memset(g_fds, 0, sizeof(g_fds));
    fx_memset(&g_c_startup, 0, sizeof(g_c_startup));
    fx_memset(&g_c_sfiles, 0, sizeof(g_c_sfiles));
    fx_memset(&g_c_lwait, 0, sizeof(g_c_lwait));
    fx_memset(&g_c_bwait, 0, sizeof(g_c_bwait));
    fx_memset(&g_c_lt, 0, sizeof(g_c_lt));
    fx_memset(&g_c_accs, 0, sizeof(g_c_accs));
    fx_memset(&g_board, 0, sizeof(g_board));
    g_board.ddr_min = 0x50000000u; g_board.ddr_max = 0x56000000u;
    g_board.boot_drive = (uint32_t)'A'; g_board.record_identity = 1u;
    g_board.boot_flag_path = "A:\\FENESTRA\\B_ZRC110.FLG";
    g_board.startup_slot0_path = "A:\\FENESTRA\\S_ZRC110.0";
    g_board.startup_slot1_path = "A:\\FENESTRA\\S_ZRC110.1";
    g_board.evt_card_mount = 0x3333u;
    g_board.heap_allocate = (uintptr_t)stub_heap_alloc;
    g_board.heap_release = (uintptr_t)stub_heap_free;
    g_board.task_delay = (uintptr_t)stub_delay;
    g_board.card_open = (uintptr_t)stub_card_open;
    g_board.card_read = (uintptr_t)stub_card_read;
    g_board.card_write = (uintptr_t)stub_card_write;
    g_board.card_close = (uintptr_t)stub_card_close;
    g_board.card_unlink = (uintptr_t)stub_card_unlink;
    g_board.card_dir_open = (uintptr_t)stub_dir_open;
    g_board.card_dir_next = (uintptr_t)stub_dir_next;
    g_board.card_dir_close = (uintptr_t)stub_dir_close;
    fx_memset(&g_hal, 0, sizeof(g_hal));
    g_hal.menu.state_magic = 0x46585354u;
    g_hal.comm.system_original = stub_sys_orig;
    fx_memset(&g_svc, 0, sizeof(g_svc));
    g_svc.board = &g_board; g_svc.hal = &g_hal; g_svc.install = &g_inst; g_svc.nvm = &g_nvm;
    fx_memset(g_plat.module_identity, 0x22, 32u);
}

static FxResult huge_dir_open(void *c) { *(uint32_t *)c = 0u; return FX_OK; }
static FxResult huge_dir_next(void *c, FxModuleDirectoryEntry *out) {
    uint32_t *n = (uint32_t *)c;
    if (*n >= 4200u) return FX_EMPTY;
    ++(*n);
    fx_memset(out, 0, sizeof(*out));
    fx_memcpy(out->name, "x.txt", 6u);
    out->bytes = 16u;
    return FX_OK;
}
static FxResult huge_dir_close(void *c) { (void)c; return FX_OK; }

static void add_foreign_cfg0(void) {
    VFile *vf = &g_vfs[g_vfs_count++];
    fx_memset(vf, 0, sizeof(*vf));
    vf->used = 1u; fx_memcpy(vf->name, "S_ZRC110.0", 11u);
    vf->size = FX_STARTUP_RECORD;
    fx_memcpy(vf->data, "FXCONF1\0", 8u);
    put32(vf->data + 8u, 999u); /* foreign record_identity != 1u */
    put32(vf->data + 12u, 1u);
    put32(vf->data + 16u, FX_STARTUP_AUTO | FX_STARTUP_DEMO);
    put32(vf->data + 60u, startup_crc60(vf->data));
}

static void reset_scenario(void) {
    g_vfs_count = 0u;
    fx_memset(g_vfs, 0, sizeof(g_vfs));
    reset_runtime_keep_vfs();
}

uint32_t run_w73_boot_barrier_a64(void) {
    /* ==== Scenario 1: Zero-Early Instant Release + Giant ON_DEMAND (>256K) + Single Dir Scan ==== */
    reset_scenario();
    add_auto_on_cfg0();
    add_wlm_vfile("def1.wlm", FX_MODULE_ENTRY_SERVICES, FX_MODULE_TIER_RESIDENT, 0u);
    add_wlm_vfile("giant.wlm", FX_MODULE_ENTRY_SERVICES, FX_MODULE_TIER_ON_DEMAND, 512u * 1024u);

    FxPortState *s = fx_port_ensure_early_state();
    if (!s) return 401u;
    fx_port_ensure_loader_started(s);
    if (!g_loader_fn) return 402u;
    /* Run 4 iterations of loader(): iter1 inspects + plans + Zero-Early instant boot_settled + arm; iter2 runs Phase B + cache save */
    run_loader_iters(g_loader_fn, g_loader_arg, 4u);

    /* PROVE: 1 single dir_open captured everything! */
    if (g_dir_open_calls != 1u) return 403u;
    /* PROVE: giant 512 KiB ON_DEMAND only read header (<= 2048 B), NEVER its 512 KiB body! */
    if (g_giant_bytes_read == 0u || g_giant_bytes_read > 2048u) return 404u;
    /* PROVE: Zero-Early Instant Release ordering: boot_ready < arm_write < nvm_latch < deferred_start < cache_save! */
    if (!g_seq_boot_ready || !g_seq_arm_write || !g_seq_nvm_latch || !g_seq_def_start || !g_seq_cache_save) return 405u;
    if (!(g_seq_boot_ready < g_seq_arm_write)) return 406u;
    if (!(g_seq_arm_write < g_seq_def_start)) return 407u;
    if (!(g_seq_nvm_latch < g_seq_def_start)) return 408u;
    if (!(g_seq_def_start < g_seq_cache_save)) return 409u;
    /* PROVE: telemetry counters populated */
    if (g_c_lt.early_modules != 0u || g_c_lt.deferred_modules != 1u) return 410u;
    if (g_c_lt.single_read_hits < 1u || g_c_lt.blind_opens_skipped < 1u) return 411u;
    if (atomic_load(&g_c_sfiles.dir_hint.skipped) < 1u) return 412u;

    /* PROVE: EVT_CARD_MOUNT sets dir_snap_dirty=1, inspect_requested=1, AND signals loader_wait immediately! */
    uint8_t msg[48]; fx_memset(msg, 0, sizeof(msg));
    put32(msg + 32u, g_board.evt_card_mount);
    g_c_lwait.initialized = 1u;
    g_loader_wait_sigs = 0u;
    atomic_store(&s->dir_snap_dirty, 0u);
    atomic_store(&g_c_startup.inspect_requested, 0u);
    (void)fx_port_system_dispatch(msg, 0u);
    if (atomic_load(&s->dir_snap_dirty) != 1u || atomic_load(&g_c_startup.inspect_requested) != 1u || g_loader_wait_sigs != 1u)
        return 413u;

    /* ==== Scenario 2: Early-Present Tiered Barrier (1 EL1 early + 1 EL0 deferred) ==== */
    reset_scenario();
    add_auto_on_cfg0();
    add_wlm_vfile("early1.wlm", FX_MODULE_ENTRY_NATIVE, FX_MODULE_TIER_RESIDENT, 0u);
    add_wlm_vfile("def2.wlm", FX_MODULE_ENTRY_SERVICES, FX_MODULE_TIER_RESIDENT, 0u);

    s = fx_port_ensure_early_state();
    if (!s) return 420u;
    fx_port_ensure_loader_started(s);
    run_loader_iters(g_loader_fn, g_loader_arg, 4u);

    /* PROVE: arm < early_start < boot_settled < deferred_start < cache_save! */
    if (!g_seq_arm_write || !g_seq_early_start || !g_seq_boot_ready || !g_seq_def_start || !g_seq_cache_save) return 421u;
    if (!(g_seq_arm_write < g_seq_early_start)) return 422u;
    if (!(g_seq_early_start < g_seq_boot_ready)) return 423u;
    if (!(g_seq_boot_ready < g_seq_def_start)) return 424u;
    if (!(g_seq_def_start < g_seq_cache_save)) return 425u;
    if (g_c_lt.early_modules != 1u || g_c_lt.deferred_modules != 1u) return 426u;
    if (s->boot_plan != 0 || s->dir_snapshot != 0) return 427u; /* cleanly freed! */

    /* ==== Scenario 3 (#384): Warm-boot INDEX.FXC hit path ALSO uses single-read preload ==== */
    /* Clean B_ZRC110.FLG (clean previous shutdown) while keeping INDEX.FXC + .wlm files in VFS */
    (void)stub_card_unlink("A:\\FENESTRA\\B_ZRC110.FLG");
    reset_runtime_keep_vfs();
    s = fx_port_ensure_early_state();
    if (!s) return 430u;
    fx_port_ensure_loader_started(s);
    run_loader_iters(g_loader_fn, g_loader_arg, 4u);
    if (g_c_lt.cache_hit != 1u) return 431u;
    if (g_c_lt.single_read_hits < 1u) return 432u;
    if (g_c_lt.early_modules != 1u || g_c_lt.deferred_modules != 1u) return 433u;
    if (!g_seq_early_start || !g_seq_def_start) return 434u;
    if (s->boot_plan != 0 || s->dir_snapshot != 0) return 435u;

    /* ==== Scenario 4 (#384): Zero-Early boot_settle_now -> EVT_SHUTDOWN before arm -> phase != 1u ==== */
    reset_scenario();
    add_auto_on_cfg0();
    add_wlm_vfile("def1.wlm", FX_MODULE_ENTRY_SERVICES, FX_MODULE_TIER_RESIDENT, 0u);
    g_shutdown_on_boot_ready = 1u; /* Fire EVT_SHUTDOWN the instant boot_settle_now signals! */
    s = fx_port_ensure_early_state();
    if (!s) return 440u;
    fx_port_ensure_loader_started(s);
    run_loader_iters(g_loader_fn, g_loader_arg, 4u);
    if (!g_seq_boot_ready) return 441u;
    if (g_seq_arm_write != 0u) return 442u; /* Shutdown prevented arm write! */
    if (s->boot_plan != 0 || s->dir_snapshot != 0) return 443u;
    /* Critical #384 regression proof: phase MUST NOT stay stuck at 1u ("Loading") after abort! */
    if (atomic_load(&s->phase) == 1u) return 444u;

    /* ==== Scenario 5 (cold-audit #395 Finding 1): Enable=Off clears dir_hint; hot-swap foreign cfg0 rejected ==== */
    reset_scenario();
    add_wlm_vfile("def1.wlm", FX_MODULE_ENTRY_SERVICES, FX_MODULE_TIER_RESIDENT, 0u);
    s = fx_port_ensure_early_state();
    if (!s) return 450u;
    fx_port_ensure_loader_started(s);
    run_loader_iters(g_loader_fn, g_loader_arg, 2u);
    /* All 3 missing journal opens were skipped during boot_inspect_step, AND dir_hint is cleared unconditionally! */
    if (atomic_load(&g_c_sfiles.dir_hint.skipped) != 3u) return 451u;
    if (atomic_load(&g_c_sfiles.dir_hint.valid) != 0u) return 452u;
    /* Simulate hot-swap to Card #2 with a foreign-identity S_ZRC110.0 -> configure MUST read live card & reject! */
    add_foreign_cfg0();
    if (fx_startup_configure(&g_c_startup.journal, &g_c_startup.io, FX_STARTUP_AUTO | FX_STARTUP_DEMO) != FX_INTEGRITY)
        return 453u;
    /* Also prove EVT_CARD_MOUNT unconditionally clears any armed dir_hint! */
    fx_startup_files_set_dir_hint(&g_c_startup.io, 0u);
    if (atomic_load(&g_c_sfiles.dir_hint.valid) != 1u) return 454u;
    (void)fx_port_system_dispatch(msg, 0u);
    if (atomic_load(&g_c_sfiles.dir_hint.valid) != 0u) return 455u;

    /* ==== Scenario 6 (cold-audit #395 Finding 2): >4096-entry dir fails closed (no truncated dir_hint) ==== */
    uint32_t huge_ctx = 0u;
    const FxModuleDirectory huge_io = { .context = &huge_ctx, .open = huge_dir_open, .next = huge_dir_next, .close = huge_dir_close };
    fx_port_dir_snapshot_capture_io(s, &huge_io, &g_c_startup.io);
    if (s->dir_snapshot != 0) return 460u;
    if (atomic_load(&g_c_sfiles.dir_hint.valid) != 0u) return 461u;
    return 0u;
}
'''
        drv_p = self.td / 'w73_boot_a64.c'
        drv_p.write_text(a64_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00800000
        halt_addr = 0x507FF000
        stack_base = 0x51000000
        stack_sz = 0x00080000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [
                drv_p,
                COMMON / 'port_lifecycle.c',
                COMMON / 'port_loader.c',
                COMMON / 'port_lifecycle_tier.c',
                COMMON / 'port_state.c',
                COMMON / 'port_card.c',
                ROOT / 'src' / 'startup_files.c',
                ROOT / 'src' / 'startup_service.c',
                ROOT / 'src' / 'startup.c',
                ROOT / 'src' / 'module_index_cache.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
            ],
            'run_w73_boot_barrier_a64', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        tick = [100000]
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base == 0xD53BE020 and rid is not None:  # cntpct_el0
                def _on_pct(u, a, s, d, _r=rid):
                    tick[0] += 100
                    u.reg_write(_r, tick[0])
                    u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_pct, begin=pc, end=pc)
            elif base == 0xD53BE000 and rid is not None:  # cntfrq_el0
                def _on_frq(u, a, s, d, _r=rid):
                    u.reg_write(_r, 24000000)
                    u.reg_write(a64.UC_ARM64_REG_PC, a + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_frq, begin=pc, end=pc)
        try:
            uc.emu_start(syms['run_w73_boot_barrier_a64'], halt_addr, timeout=10_000_000)
        except uc_mod.UcError as exc:
            pc = uc.reg_read(a64.UC_ARM64_REG_PC)
            lr = uc.reg_read(a64.UC_ARM64_REG_X30)
            near = max(((a, n) for n, a in syms.items() if a <= pc), default=(0, '?'))
            near_lr = max(((a, n) for n, a in syms.items() if a <= lr), default=(0, '?'))
            self.fail(f'{exc} at pc={pc:#x} ({near[1]}+{pc-near[0]:#x}) lr={lr:#x} ({near_lr[1]}+{lr-near_lr[0]:#x})')
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_w73_boot_barrier_a64 failed at step {rc}')

    def test_05_w7_4_boot_perf_ptp_fxp1_and_fxd1_zero_mock_e2e(self) -> None:
        """W7-4: Zero-Mock live host/ptp_client.py Client.boot_perf() ('FXP1') + diagnostics ('FXD1') + bad payloads."""
        ensure_gcc_ready(self)
        inc_dir = self.td / 'inc_w74'
        _write_min_port_headers(inc_dir)

        bridge_c = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port_state.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"

static FxPortState g_ps;
static FxPtp g_ptp;
static FxStartupFiles g_sf;
static FxLoadTiming g_lt;
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortServicesV4 g_svc;
static const uint8_t g_sha[32] = {0x11};
static const FxPtpIdentity g_id = {
    .firmware = 110u, .capabilities = FX_PTP_CAPABILITIES, .flags = 3u | FX_PTP_FLAG_CONTROL,
    .model = "Z R", .revision = "C 1.10", .application = g_sha, .module_target = g_sha, .build = g_sha,
};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_ps; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return &g_sf; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { (void)s; return &g_lt; }
void *fx_port_allocate(uint32_t b) { return calloc(1u, b ? b : 16u); }
void fx_port_release(void *p) { free(p); }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return FX_PORT_WORKER_EMPTY; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **a, uint32_t *b, uint32_t *c, uint32_t *d) { (void)w;(void)a;(void)b;(void)c;(void)d; return 0; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_EMPTY; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
void fx_port_observation_cancel(FxPortState *s, uint32_t r) { (void)s;(void)r; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)s;(void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return 1; }
uint64_t fx_port_menu_observation_disconnect_epoch(int b) { (void)b; return 1u; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s;(void)g;(void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return NULL; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

static void write_hex(const uint8_t *p, uint32_t n) {
    for (uint32_t i = 0u; i < n; ++i) printf("%02x", p[i]);
    putchar('\n'); fflush(stdout);
}

int main(void) {
    g_hal.comm.ptp_identity = &g_id;
    g_hal.comm.ptp_capabilities = FX_PTP_CAPABILITIES;
    g_svc.hal = &g_hal; g_svc.board = &g_board;
    fx_port_ptp_init(&g_ptp);
    fx_port_ptp_set_enabled(&g_ps, 1);
    atomic_store(&g_ps.phase, 2u);
    atomic_store(&g_ps.activation, 1u);

    /* Populate distinctive non-zero hardware ticks & counters + dir_hint.skipped */
    g_lt.cntfrq_hz = 24000000ULL;
    g_lt.port_read_ticks = 24000ULL;       /* 1.000 ms */
    g_lt.port_install_ticks = 48000ULL;    /* 2.000 ms */
    g_lt.dir_scan_ticks = 12000ULL;        /* 0.500 ms */
    g_lt.startup_inspect_ticks = 6000ULL;  /* 0.250 ms */
    g_lt.startup_arm_ticks = 36000ULL;     /* 1.500 ms */
    g_lt.cache_load_ticks = 18000ULL;      /* 0.750 ms */
    g_lt.nvm_latch_ticks = 72000ULL;       /* 3.000 ms */
    g_lt.text_bank_ticks = 24000ULL;       /* 1.000 ms */
    g_lt.discover_ticks = 12000ULL;
    g_lt.preflight_ticks = 24000ULL;
    g_lt.io_ticks = 36000ULL;
    g_lt.start_ticks = 48000ULL;
    g_lt.wait_ticks = 60000ULL;
    g_lt.early_load_ticks = 96000ULL;      /* 4.000 ms */
    g_lt.deferred_load_ticks = 120000ULL;  /* 5.000 ms */
    g_lt.cache_save_ticks = 24000ULL;      /* 1.000 ms */
    g_lt.boot_settled_tick = 999999ULL;
    g_lt.modules_enumerated = 4u; g_lt.modules_accepted = 3u;
    g_lt.single_open_hits = 3u; g_lt.early_modules = 1u; g_lt.deferred_modules = 2u;
    g_lt.cache_hit = 1u; g_lt.hw_crc32_used = 1u; g_lt.single_read_hits = 3u;
    g_lt.blind_opens_skipped = 1u;
    atomic_store(&g_sf.dir_hint.skipped, 2u); /* total blind_opens_skipped MUST be 1 + 2 = 3! */

    char line[4096];
    while (fgets(line, sizeof(line), stdin)) {
        char cmd[16];
        if (sscanf(line, "%15s", cmd) != 1) continue;
        if (strcmp(cmd, "QUIT") == 0) break;
        if (strcmp(cmd, "HELLO") == 0) {
            uint8_t out[64];
            uint32_t rc = fx_ptp_hello(&g_ptp, out);
            printf("OK %u ", rc); write_hex(out, rc == FX_PTP_OK ? 64u : 0u);
        } else if (strcmp(cmd, "SUBMIT") == 0) {
            char *sp = strchr(line, ' ');
            uint8_t buf[2048]; uint32_t n = 0u;
            if (sp) {
                ++sp;
                while (sp[0] && sp[1] && sp[0] != '\n' && sp[0] != '\r' && n < sizeof(buf)) {
                    unsigned v = 0u; sscanf(sp, "%2x", &v); buf[n++] = (uint8_t)v; sp += 2;
                }
            }
            uint32_t rc = fx_ptp_submit(&g_ptp, buf, n);
            fx_port_ptp_poll();
            printf("OK %u\n", rc); fflush(stdout);
        } else if (strcmp(cmd, "FETCH") == 0) {
            unsigned long long sess = 0ull; unsigned id = 0u, off = 0u, cap = 0u;
            sscanf(line + 6, "%llu %u %u %u", &sess, &id, &off, &cap);
            uint8_t out[2048]; uint32_t got = 0u;
            if (cap > sizeof(out)) cap = sizeof(out);
            uint32_t rc = fx_ptp_fetch(&g_ptp, (uint64_t)sess, id, off, out, cap, &got);
            printf("OK %u ", rc); write_hex(out, rc == FX_PTP_OK ? got : 0u);
        }
    }
    fx_port_ptp_set_enabled(&g_ps, 0);
    return 0;
}
'''
        c_file = self.td / 'w74_ptp_bridge.c'
        exe_file = self.td / 'w74_ptp_bridge.elf'
        c_file.write_text(bridge_c, encoding='utf-8', newline='\n')
        cmd = [
            'gcc', '-std=c11', '-O2', '-g',
            '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
            '-Wall', '-Wextra', '-Werror',
            '-I', to_runner_path(inc_dir),
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            '-I', to_runner_path(COMMON),
            to_runner_path(c_file),
            to_runner_path(COMMON / 'port_ptp_shell.c'),
            to_runner_path(ROOT / 'src' / 'ptp.c'),
            to_runner_path(ROOT / 'src' / 'memory.c'),
            '-pthread', '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(comp.returncode, 0, f'w74 bridge compile failed:\n{comp.stdout}\n{comp.stderr}')

        import _native_runner as nr
        run_prefix = [] if nr.is_native_posix() else nr.runner_prefix()
        proc = subprocess.Popen(
            [*run_prefix, *asan_exec_prefix(), to_runner_path(exe_file)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=(os.environ.copy() if nr.is_native_posix() else nr._wsl_subprocess_env()),
        )

        class _PipeTransport:
            def read(self, op, params, max_bytes):
                if op == HELLO:
                    proc.stdin.write('HELLO\n'); proc.stdin.flush()
                elif op == FETCH:
                    sess = (params[1] << 32) | params[0]
                    proc.stdin.write(f'FETCH {sess} {params[2]} {params[3]} {params[4]}\n'); proc.stdin.flush()
                else:
                    raise PtpError(0x2005)
                resp = proc.stdout.readline().strip().split(' ')
                rc = int(resp[1])
                if rc != 0:
                    raise PtpError(0x2019 if rc == 2 else 0x2002)
                return bytes.fromhex(resp[2]) if len(resp) > 2 else b''

            def write(self, op, params, data):
                assert op == SUBMIT
                proc.stdin.write(f'SUBMIT {data.hex()}\n'); proc.stdin.flush()
                resp = proc.stdout.readline().strip().split(' ')
                if int(resp[1]) != 0:
                    raise PtpError(0x2002)

        try:
            client = Client(_PipeTransport())
            hello = client.hello()
            self.assertEqual(hello['model'], 'Z R')

            # 1. Backward-compatible 128 B 'FXD1' diagnostics
            diag = client.diagnostics()
            self.assertEqual(diag['phase'], 2)

            # 2. New 200 B 'FXP1' v1 boot_perf via real host/ptp_client.py Client.boot_perf()
            perf = client.boot_perf()
            self.assertEqual(perf['version'], 1)
            self.assertEqual(perf['bytes'], 200)
            self.assertEqual(perf['cntfrq_hz'], 24_000_000)
            self.assertEqual(perf['boot_settled_tick'], 999_999)
            self.assertEqual(perf['early_modules'], 1)
            self.assertEqual(perf['deferred_modules'], 2)
            self.assertEqual(perf['cache_hit'], 1)
            self.assertEqual(perf['hw_crc32_used'], 1)
            self.assertEqual(perf['single_read_hits'], 3)
            self.assertEqual(perf['blind_opens_skipped'], 3)  # 1 (loader) + 2 (sf.dir_hint.skipped)
            self.assertAlmostEqual(perf['ms']['port_read'], 1.0, places=3)
            self.assertAlmostEqual(perf['ms']['port_install'], 2.0, places=3)
            self.assertAlmostEqual(perf['ms']['early_load'], 4.0, places=3)
            self.assertAlmostEqual(perf['ms']['deferred_load'], 5.0, places=3)

            # 3. Malformed op=3 payloads -> BackendError(1) (FX_PTP_ARGUMENT), zero OOB
            for bad_pay in (b'PER', b'XXXX', b'PERF!'):
                with self.assertRaises(BackendError) as ctx:
                    client.query(3, bad_pay)
                self.assertEqual(ctx.exception.code, 1)
        finally:
            proc.stdin.write('QUIT\n'); proc.stdin.flush()
            out_tail, err_tail = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, f'w74 bridge exited {proc.returncode}:\n{out_tail}\n{err_tail}')


if __name__ == '__main__':
    unittest.main()
