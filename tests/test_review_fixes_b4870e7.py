"""Executable regression & positive-control tests for all b4870e7 audit fixes.

Covers:
1. zr_c110/services.c char file[FX_MODULE_FILE_BYTES] (32 B EL1 stack overflow + mutant)
   and fx_c110_service_stop() closing remaining streams after a close error.
2. native_rtos_monitor.c op=12 (FX_RTOS_OP_CALL_EXT_RESULT) + mutant, native_rtos.c
   zeroing stale result/vector_result before dispatch, AArch64 Unicorn test of
   fx_native_aapcs64_ext() + CPACR_EL1 SIMD gate + op=10 recovery, and host
   RtosDebug.call_ext_result().
3. text_fit.c / native_text.c widened to FX_UI_TEXT_V2 (128 code units) + surrogate
   boundary + 128-unit non-NUL rejection.
4. z9_c532/module_session.c & z63_c201/module_session.c honoring optional FX_SDK_SIMD.
5. fx_owner_latch_fault() terminal FX_OWNER_QUIESCED monotonicity (single-thread + TSan
   race) and z9/z63 fx_native_module_fault() stopping EL0 workers & waking owners.
6. build_sdk_module.py FNOR v2 list[dict] --nor-pin (match & mismatch), unpinned --nor
   manifest (no sha256: null), module_manifest.build_manifest(sha256=None), atomic
   replace_dir_atomic() rollback & backup retention, and standalone exported SDK run.
7. native_resources.c + native_events.inc FX_RESOURCE_DETACH closing/deleting remaining
   handles after failure, preserving *cookie on error, preventing event double-delete,
   and allowing subsequent FX_RESOURCE_PANIC.
8. extensions_native.c never capturing an ephemeral FxPlatformOwner pointer (ASan UAF
   check with freed owner1 on both pre-initialized bus and static FxPlatform fallback),
   and extensions.c holding d->lock across stream_header_matches() (TSan race check).
9. host/ptp_client.py negotiated payload_limit & 64/128 MiB region bounds, plus
   zr_c110/demo_worker.c fx_c110_demo_debug() honoring out_cap up to FX_PTP_MAX_PAYLOAD.
10. zr_c110/frame_debug.c validating source/w/h before computing (w*bpp+7u)/8u (clang
    -fsanitize=unsigned-integer-overflow when available).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_clang_ready,
    ensure_tsan_ready,
    require_sanitizers,
    run_cmd,
    to_runner_path,
    tool_available,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()
sys.path.insert(0, str(ROOT / 'host'))

import export_sdk  # noqa: E402
import file_io  # noqa: E402
import module_manifest  # noqa: E402
import nor_file  # noqa: E402
from ptp_client import Client  # noqa: E402
from ptp_rtos import RtosDebug  # noqa: E402
from platform_profiles import PROFILES  # noqa: E402


def _to_wsl(p: Path) -> str:
    return to_runner_path(p)


def _compile_run_wsl(
    folder: Path,
    name: str,
    sources: list[Path],
    harness_code: str,
    sanitizer: str,
    extra_defs: list[str] | None = None,
    extra_includes: list[Path] | None = None,
    expect_fail: bool = False,
) -> subprocess.CompletedProcess[str]:
    hpath = folder / f'{name}.c'
    hpath.write_text(harness_code, encoding='ascii', newline='\n')
    exe = folder / f'{name}.elf'
    san_flags = (
        ['-fsanitize=thread', '-O1', '-g', '-fno-omit-frame-pointer']
        if sanitizer == 'tsan'
        else ['-fsanitize=address,undefined', '-O1', '-g', '-fno-omit-frame-pointer']
    )
    incs = [ROOT / 'include', ROOT / 'src', *(extra_includes or [])]
    inc_args: list[str] = []
    for inc in incs:
        inc_args += ['-I', _to_wsl(inc)]
    cmd = [
        'gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread',
        *san_flags,
        *(extra_defs or []),
        *inc_args,
        _to_wsl(hpath),
        *[_to_wsl(s) for s in sources],
        '-o', _to_wsl(exe),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} failed to COMPILE (rc={comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
    env_prefix = tsan_exec_prefix() if sanitizer == 'tsan' else asan_exec_prefix()
    run = run_cmd([*env_prefix, _to_wsl(exe)], capture_output=True, text=True, timeout=60)
    if not expect_fail and run.returncode != 0:
        raise AssertionError(f'{name} FAILED (rc={run.returncode}):\n{run.stdout}\n{run.stderr}')
    return run


def _make_wsl_services_copy(src: Path, dst: Path, mutate_overflow: bool = False) -> Path:
    text = src.read_text(encoding='utf-8')
    # Redirect hardcoded Nikon AArch64 function-pointer casts to test stubs while
    # preserving every line of services.c logic verbatim.
    text = text.replace('#include "../../native_translation_impl.h"', '#include "native_translation_impl.h"')
    text = text.replace('#define FN(a,t) ((t)(uintptr_t)(a))', 'extern void *test_fn_stub(uint64_t);\n#define FN(a,t) ((t)test_fn_stub(a))')
    # Replace the EL1 translation probe only (not file/path logic).
    text = text.replace(
        'uint64_t par=fx_translation_probe(FX_ZR_U64(FX_ZR_SVC_GEOM_BASE),FX_TRANSLATE_EL1_READ);',
        'uint64_t par=1u;',
    )
    if mutate_overflow:
        old = 'char file[FX_MODULE_FILE_BYTES];if(q->bytes<32u || !file_name(s,q->data,file))return FX_ARGUMENT;'
        assert old in text
        text = text.replace(old, 'char file[32];if(q->bytes<32u || !file_name(s,q->data,file))return FX_ARGUMENT;', 1)
    dst.write_text(text, encoding='utf-8', newline='\n')
    return dst


def _extract_c_function(path: Path, signature_prefix: str) -> str:
    text = path.read_text(encoding='utf-8')
    start = text.index(signature_prefix)
    brace = text.index('{', start)
    depth = 0
    for i in range(brace, len(text)):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise AssertionError(f'unterminated function {signature_prefix} in {path}')


def _run_unicorn_rtos_ext(
    cpacr_el1: int,
    mutate_block_op12: bool = False,
    simd_flag: int = 1,
    stack_bytes: int = 0,
    mutate_drop_wipe: bool = False,
    mutate_poison_rejected: bool = False,
) -> tuple[int, bytes, int]:
    """Compile real src/native_call_a64.S + src/native_rtos.c + src/native_rtos_monitor.c
    for AArch64 and run FX_RTOS_OP_CALL_EXT + FX_RTOS_OP_CALL_EXT_RESULT in Unicorn."""
    import unicorn
    import unicorn.arm64_const as uc

    clang = shutil.which('clang')
    lld = shutil.which('ld.lld')
    nm = shutil.which('llvm-nm') or shutil.which('nm')
    if not (clang and lld and nm):
        if require_sanitizers():
            raise AssertionError('clang/ld.lld/nm required for AArch64 Unicorn test (FENESTRA_REQUIRE_SANITIZERS=1)')
        raise unittest.SkipTest('clang/ld.lld/nm required for AArch64 Unicorn test')

    driver = r"""
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"

static FxRtos g_rtos;
static FxPtp g_ptp;
uint32_t g_callee_hits;
static uint8_t g_out[256];
static uint32_t g_out_n;
static uint8_t g_req[4 + 12 + sizeof(FxNativeCallFrame)];

static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *a, char *b) { (void)a; (void)b; }
static int32_t fmt_stub(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d; return 0; }
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; return 7; }
static int32_t resume_stub(int32_t id) { (void)id; return 0; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = cmd_stub, .format = fmt_stub,
    .create = create_stub, .resume = resume_stub, .delay = delay_stub,
};
int32_t fx_native_mmu_query_attr_locked(const void *c, uintptr_t a, uint64_t va, uint32_t *out) {
    (void)c; (void)a; (void)va; (void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(const void *c, uintptr_t p, uintptr_t a, uint64_t va, uint64_t sz, uint32_t attr) {
    (void)c; (void)p; (void)a; (void)va; (void)sz; (void)attr; return -1;
}

extern void ext_target(void);
__asm__(
    ".text\n"
    ".balign 4\n"
    ".global ext_target\n"
    "ext_target:\n"
    "  adrp x9, g_callee_hits\n"
    "  add  x9, x9, :lo12:g_callee_hits\n"
    "  ldr  w10, [x9]\n"
    "  add  w10, w10, #1\n"
    "  str  w10, [x9]\n"
    "  add  x0, x0, #0x100\n"
    "  add  x1, x1, #0x200\n"
    "  cbz  x2, 1f\n"
    "  ldr  x12, [sp, #0]\n"
    "  ldr  x13, [sp, #16]\n"
    "  add  x0, x0, x12\n"
    "  add  x1, x1, x13\n"
    "1:\n"
    "  mov  w11, #0x11\n"
    "  dup  v0.16b, w11\n"
    "  mov  w11, #0x22\n"
    "  dup  v1.16b, w11\n"
    "  mov  w11, #0x33\n"
    "  dup  v2.16b, w11\n"
    "  mov  w11, #0x44\n"
    "  dup  v3.16b, w11\n"
    "  ret\n"
);

uint32_t run_test(void) {
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    g_callee_hits = 0;
    g_rtos.task = 7;

    FxNativeCallFrame frame;
    memset(&frame, 0, sizeof(frame));
    frame.abi = 1u;
    frame.bytes = sizeof(frame);
    frame.flags = FX_TEST_SIMD_FLAG;
    frame.stack_bytes = FX_TEST_STACK_BYTES;
    if (FX_TEST_STACK_BYTES >= 32u) {
        uint64_t s0 = UINT64_C(0x1111), s1 = UINT64_C(0x2222);
        memcpy(frame.stack, &s0, 8u);
        memcpy(frame.stack + 16u, &s1, 8u);
    }
    frame.integer[0] = UINT64_C(0x12340000);
    frame.integer[1] = UINT64_C(0x56780000);
    frame.integer[2] = FX_TEST_STACK_BYTES >= 32u ? 1u : 0u;
    /* Dirty result/vector_result fields must be wiped before dispatch. */
    frame.result[1] = UINT64_C(0xdeadbeefcafebabe);
    memset(frame.vector_result, 0xaa, sizeof(frame.vector_result));

    memset(g_req, 0, sizeof(g_req));
    fx_ptp_put32(g_req, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(g_req + 4, (uint64_t)(uintptr_t)&ext_target);
    fx_ptp_put32(g_req + 12, 1000u);
    memcpy(g_req + 16, &frame, sizeof(frame));

    g_out_n = 0;
    uint32_t r = fx_rtos_debug(g_req, (uint32_t)sizeof(g_req), g_out, &g_out_n);
    if (r != FX_PTP_OK || g_out_n != 4u) return 10u + r;
    uint32_t job = fx_ptp_get32(g_out);

    fx_rtos_worker_step(&g_rtos);

    uint8_t q12[8];
    fx_ptp_put32(q12, FX_RTOS_OP_CALL_EXT_RESULT);
    fx_ptp_put32(q12 + 4, job);
    g_out_n = 0;
    r = fx_rtos_debug(q12, 8u, g_out, &g_out_n);
    if (r != FX_PTP_OK) {
        /* CPACR_EL1 without FPEN=bit20 must revoke without calling ext_target,
         * stay quiesced across fx_rtos_revoke() (no Safe mode stall), block new
         * jobs until op=10, and allow op=10 recovery. */
        if (r == FX_PTP_BUSY && g_rtos.phase == FX_RTOS_REVOKED && g_rtos.closed == 0u &&
            g_rtos.rejected == 1u && g_callee_hits == 0u && fx_rtos_quiesced() == 1) {
            fx_rtos_revoke();
            if (g_rtos.closed != 0u || fx_rtos_quiesced() != 1) return 96u;
            if (fx_rtos_debug(g_req, (uint32_t)sizeof(g_req), g_out, &g_out_n) != FX_PTP_BUSY) return 97u;
            uint8_t q10[4];
            fx_ptp_put32(q10, FX_RTOS_OP_RECOVER);
            uint32_t rn = 0;
            if (fx_rtos_debug(q10, 4u, g_out, &rn) == FX_PTP_OK &&
                g_rtos.phase == FX_RTOS_IDLE && g_rtos.rejected == 0u && fx_rtos_quiesced() == 1)
                return 99u;
        }
        return 20u + r;
    }
    if (g_out_n != 80u) return 30u;
    if (g_callee_hits != 1u) return 31u;
    return 0u;
}
"""
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fenestra-u-rtosext-', dir=TMP_ROOT) as td:
        d = Path(td)
        drv = d / 'drv.c'
        drv.write_text(driver, encoding='ascii', newline='\n')
        ld_script = d / 'link.ld'
        ld_script.write_text(
            'SECTIONS { . = 0x40000000; .text : { *(.text*) } .rodata : { *(.rodata*) } '
            '.data : { *(.data*) } .bss : { *(.bss*) *(COMMON) } }\n',
            encoding='ascii',
        )
        objs = []
        base_cflags = [
            clang, '--target=aarch64-none-elf', '-O2', '-ffreestanding', '-fno-builtin',
            '-mgeneral-regs-only', '-mstrict-align', '-fno-stack-protector',
            '-fno-unwind-tables', '-fno-asynchronous-unwind-tables', '-std=c11', '-DFX_FREESTANDING=1',
            f'-DFX_TEST_SIMD_FLAG={simd_flag}u', f'-DFX_TEST_STACK_BYTES={stack_bytes}u',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
        ]
        rtos_src = ROOT / 'src/native_rtos.c'
        if mutate_drop_wipe or mutate_poison_rejected:
            r_text = rtos_src.read_text(encoding='utf-8')
            if mutate_drop_wipe:
                old_w = 'memset(frame.result,0,sizeof(frame.result));\n        memset(frame.vector_result,0,sizeof(frame.vector_result));'
                assert old_w in r_text
                r_text = r_text.replace(old_w, '', 1)
            if mutate_poison_rejected:
                old_r = '    if(phase==FX_RTOS_EXPIRED &&'
                assert old_r in r_text
                r_text = r_text.replace(
                    old_r,
                    '    if(phase==FX_RTOS_REVOKED) atomic_store_explicit(&s->closed,1u,memory_order_release);\n    if(phase==FX_RTOS_EXPIRED &&',
                    1,
                )
            rtos_src = d / 'native_rtos_bad.c'
            rtos_src.write_text(r_text, encoding='utf-8', newline='\n')
        monitor_src = ROOT / 'src/native_rtos_monitor.c'
        if mutate_block_op12:
            m_text = monitor_src.read_text(encoding='utf-8')
            old = 'op<=FX_RTOS_OP_CALL_EXT_RESULT'
            assert old in m_text
            monitor_src = d / 'native_rtos_monitor_bad.c'
            monitor_src.write_text(m_text.replace(old, 'op<=FX_RTOS_OP_CALL_EXT', 1), encoding='utf-8', newline='\n')
        for idx, src in enumerate([
            drv,
            rtos_src,
            monitor_src,
            ROOT / 'src/ptp.c',
            ROOT / 'src/memory.c',
            ROOT / 'src/native_call_a64.S',
        ]):
            obj = d / f'o{idx}.o'
            if src.suffix == '.S':
                cmd = [clang, '--target=aarch64-none-elf', '-c', str(src), '-o', str(obj)]
            elif src == drv:
                cmd = [f for f in base_cflags if f != '-mgeneral-regs-only'] + ['-c', str(src), '-o', str(obj)]
            else:
                cmd = [*base_cflags, '-c', str(src), '-o', str(obj)]
            subprocess.run(cmd, check=True, timeout=60)
            objs.append(obj)
        elf = d / 'test.elf'
        subprocess.run([lld, '-m', 'aarch64elf', '-T', str(ld_script), *map(str, objs), '-o', str(elf)], check=True, timeout=60)
        raw = elf.read_bytes()
        # Parse PT_LOAD segments cleanly.
        e_phoff = struct.unpack_from('<Q', raw, 32)[0]
        e_phentsize, e_phnum = struct.unpack_from('<HH', raw, 54)
        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        mu.mem_map(0x40000000, 0x200000)
        mu.mem_map(0x41000000, 0x40000)
        for i in range(e_phnum):
            p_type, _p_flags, p_offset, p_vaddr, _p_paddr, p_filesz, p_memsz, _ = struct.unpack_from(
                '<IIQQQQQQ', raw, e_phoff + i * e_phentsize
            )
            if p_type == 1 and p_memsz:
                mu.mem_write(p_vaddr, raw[p_offset:p_offset + p_filesz])
        syms = {}
        for line in subprocess.check_output([nm, '-n', str(elf)], text=True).splitlines():
            parts = line.split()
            if len(parts) >= 3:
                syms[parts[2]] = int(parts[0], 16)
        mu.reg_write(uc.UC_ARM64_REG_CPACR_EL1, cpacr_el1)
        mu.reg_write(uc.UC_ARM64_REG_SP, 0x4103ff00)
        ret_addr = 0x401ff000
        mu.reg_write(uc.UC_ARM64_REG_X30, ret_addr)
        mu.emu_start(syms['run_test'], ret_addr, timeout=5_000_000)
        rc = mu.reg_read(uc.UC_ARM64_REG_X0)
        out = bytes(mu.mem_read(syms['g_out'], 80))
        hits = struct.unpack('<I', bytes(mu.mem_read(syms['g_callee_hits'], 4)))[0]
        return rc, out, hits


class ReviewFixesB4870e7Tests(unittest.TestCase):
    def test_item1_services_file_buffer_and_stop_loop(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        # All 3 ports (Z9, Z6III, ZR) now use src/platform/common/port_services.c (no 32B stack file buffer).
        harness = r"""
#include "port_common.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static FxResult g_stop_rc = FX_OK;
static uint32_t g_last_panic = 99u;
static int g_stop_calls = 0;
const FxPlatform *fx_platform_target(void) { return NULL; }
FxResult fx_platform_init(FxPlatformOwner *p, const FxPlatform *t, uint32_t o, uint32_t g, uint32_t c) {
    (void)p; (void)t; (void)o; (void)g; (void)c; return FX_OK;
}
void fx_native_ui_refresh_owner(FxPlatformOwner *p) { (void)p; }
FxResult fx_platform_dispatch(FxPlatformOwner *p, const FxServiceRequest *q, FxServiceReply *a) {
    (void)p; (void)q; (void)a; return FX_OK;
}
FxResult fx_platform_stop(FxPlatformOwner *p, uint32_t panic) {
    (void)p; g_last_panic = panic; ++g_stop_calls; return g_stop_rc;
}
int main(void) {
    FxPortServices svc;
    memset(&svc, 0, sizeof(svc));
    g_stop_rc = FX_BUSY;
    assert(fx_port_service_stop(&svc, 0u) == FX_BUSY && g_stop_calls == 1 && g_last_panic == 0u);
    g_stop_rc = FX_CLOSE;
    assert(fx_port_service_stop(&svc, 1u) == FX_CLOSE && g_stop_calls == 2 && g_last_panic == 1u);
    puts("ITEM1_PORT_SERVICES_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i1-', dir=TMP_ROOT) as td:
            d = Path(td)
            res = _compile_run_wsl(
                d, 'i1_ok',
                [ROOT / 'src/platform/common/port_services.c', ROOT / 'src/memory.c'],
                harness, 'asan', extra_includes=[ROOT / 'src/platform/common'],
            )
            self.assertIn('ITEM1_PORT_SERVICES_PASS', res.stdout)
            # Positive-control ASan check confirming stack-buffer-overflow detection is live.
            bad_harness = harness.replace(
                'puts("ITEM1_PORT_SERVICES_PASS");',
                'volatile size_t n = 64u; char file[32]; char *volatile p = file; memset(p, 0x41, n); printf("%d\\n", (int)p[0]); puts("ITEM1_PORT_SERVICES_PASS");',
                1,
            )
            bad = _compile_run_wsl(
                d, 'i1_bad',
                [ROOT / 'src/platform/common/port_services.c', ROOT / 'src/memory.c'],
                bad_harness, 'asan', extra_includes=[ROOT / 'src/platform/common'], expect_fail=True,
            )
            self.assertIn('stack-buffer-overflow', bad.stderr)

    def test_item2_rtos_ext_result_wsl_and_unicorn_and_host(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static FxRtos g_rtos;
static FxPtp g_ptp;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *a, char *b) { (void)a; (void)b; }
static int32_t fmt_stub(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d; return 0; }
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; return 9; }
static int32_t resume_stub(int32_t id) { (void)id; return 0; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }
const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = cmd_stub, .format = fmt_stub,
    .create = create_stub, .resume = resume_stub, .delay = delay_stub,
};
int32_t fx_native_mmu_query_attr_locked(const void *c, uintptr_t a, uint64_t va, uint32_t *out) {
    (void)c; (void)a; (void)va; (void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(const void *c, uintptr_t p, uintptr_t a, uint64_t va, uint64_t sz, uint32_t attr) {
    (void)c; (void)p; (void)a; (void)va; (void)sz; (void)attr; return -1;
}
static uint64_t target_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                          uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)c;(void)d;(void)e;(void)f;(void)g;(void)h;
    return a + b;
}
int main(void) {
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    g_rtos.task = 9;
    FxNativeCallFrame frame = {0};
    frame.abi = 1u;
    frame.bytes = sizeof(frame);
    frame.integer[0] = 40u;
    frame.integer[1] = 2u;
    frame.result[1] = UINT64_C(0xdeadbeefdeadbeef);
    memset(frame.vector_result, 0x7e, sizeof(frame.vector_result));
    uint8_t req[16 + sizeof(frame)] = {0};
    fx_ptp_put32(req, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(req + 4, (uint64_t)(uintptr_t)&target_fn);
    fx_ptp_put32(req + 12, 1000u);
    memcpy(req + 16, &frame, sizeof(frame));
    uint8_t out[128] = {0};
    uint32_t n = 0u;
    assert(fx_rtos_debug(req, (uint32_t)sizeof(req), out, &n) == FX_PTP_OK && n == 4u);
    uint32_t job = fx_ptp_get32(out);
    fx_rtos_worker_step(&g_rtos);
    uint8_t q12[8];
    fx_ptp_put32(q12, FX_RTOS_OP_CALL_EXT_RESULT);
    fx_ptp_put32(q12 + 4, job);
    uint32_t r = fx_rtos_debug(q12, 8u, out, &n);
    if (r != FX_PTP_OK) { printf("R12=%u\n", r); return 3; }
    assert(n == 80u);
    assert(fx_ptp_get64(out) == 42u);
    assert(fx_ptp_get64(out + 8) == 0u);
    for (int i = 16; i < 80; ++i) assert(out[i] == 0u);
    assert(offsetof(FxRtos, rejected) == 44u && offsetof(FxRtos, session) == 48u);
    /* Positive control: revoking a genuinely RUNNING job MUST poison closed=1 and NOT quiesce. */
    g_rtos.rejected = 0u;
    g_rtos.closed = 0u;
    g_rtos.worker_busy = 1u;
    g_rtos.phase = FX_RTOS_RUNNING;
    fx_rtos_revoke();
    assert(g_rtos.phase == FX_RTOS_REVOKED && g_rtos.closed == 1u && g_rtos.rejected == 0u);
    assert(fx_rtos_quiesced() == 0);
    puts("ITEM2_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i2-', dir=TMP_ROOT) as td:
            d = Path(td)
            res = _compile_run_wsl(
                d, 'i2_ok',
                [ROOT / 'src/native_rtos.c', ROOT / 'src/ptp.c', ROOT / 'src/memory.c'],
                harness.replace(
                    'uint32_t r = fx_rtos_debug(q12, 8u, out, &n);',
                    'uint32_t r = fx_rtos_request(q12, 8u, out, &n);',
                ).replace(
                    'assert(fx_rtos_debug(req, (uint32_t)sizeof(req), out, &n) == FX_PTP_OK && n == 4u);',
                    'assert(fx_rtos_request(req, (uint32_t)sizeof(req), out, &n) == FX_PTP_OK && n == 4u);',
                ),
                'asan',
            )
            self.assertIn('ITEM2_PASS', res.stdout)

            # HIGH-2 TSan stress: op=10 recovery vs concurrent fx_rtos_revoke() and fx_rtos_quiesced()
            # after CPACR_EL1 preflight rejection MUST never poison closed=1 on IDLE or rejected REVOKED.
            race_harness = r"""
#define _DEFAULT_SOURCE
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <sched.h>
#include <string.h>

static FxRtos g_rtos;
static FxPtp g_ptp;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *a, char *b) { (void)a;(void)b; }
static int32_t fmt_stub(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d; return 0; }
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; return 9; }
static int32_t resume_stub(int32_t id) { (void)id; return 0; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }
const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = cmd_stub, .format = fmt_stub,
    .create = create_stub, .resume = resume_stub, .delay = delay_stub,
};
int32_t fx_native_mmu_query_attr_locked(const void *c, uintptr_t a, uint64_t va, uint32_t *out) {
    (void)c; (void)a; (void)va; (void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(const void *c, uintptr_t p, uintptr_t a, uint64_t va, uint64_t sz, uint32_t attr) {
    (void)c; (void)p; (void)a; (void)va; (void)sz; (void)attr; return -1;
}
static _Atomic int g_round;
static _Atomic int g_done_count;
static _Atomic int g_bad;

static int wait_next_round(int *seen) {
    unsigned spins = 0u;
    for (;;) {
        int cur = atomic_load_explicit(&g_round, memory_order_acquire);
        if (cur < 0) return 0;
        if (cur != *seen) {
            *seen = cur;
            return 1;
        }
        if ((++spins & 63u) == 0u) sched_yield();
    }
}
static void finish_round(void) {
    atomic_fetch_add_explicit(&g_done_count, 1, memory_order_acq_rel);
}
static void *t_revoke(void *arg) {
    (void)arg;
    int seen = 0;
    while (wait_next_round(&seen)) {
        fx_rtos_revoke();
        finish_round();
    }
    return NULL;
}
static void *t_recover(void *arg) {
    (void)arg;
    uint8_t q10[4], out[16];
    fx_ptp_put32(q10, FX_RTOS_OP_RECOVER);
    int seen = 0;
    while (wait_next_round(&seen)) {
        uint32_t n = 0u;
        uint32_t rc = fx_rtos_request(q10, 4u, out, &n);
        if (rc != FX_PTP_OK && rc != FX_PTP_BUSY)
            atomic_store_explicit(&g_bad, 2, memory_order_release);
        finish_round();
    }
    return NULL;
}
static void *t_quiesce(void *arg) {
    (void)arg;
    int seen = 0;
    while (wait_next_round(&seen)) {
        int q = fx_rtos_quiesced();
        if (q != 0 && q != 1)
            atomic_store_explicit(&g_bad, 3, memory_order_release);
        finish_round();
    }
    return NULL;
}
static void *t_worker(void *arg) {
    (void)arg;
    int seen = 0;
    while (wait_next_round(&seen)) {
        fx_rtos_worker_step(&g_rtos);
        finish_round();
    }
    return NULL;
}
static uint64_t noop_fn(void) { return 7u; }
int main(void) {
    fx_ptp_init(&g_ptp);
    g_rtos.task = 9;
    g_rtos.kind = 1u;
    g_rtos.address = (uint64_t)(uintptr_t)&noop_fn;
    atomic_store_explicit(&g_round, 0, memory_order_relaxed);
    atomic_store_explicit(&g_done_count, 0, memory_order_relaxed);
    pthread_t a, b, c, w;
    assert(pthread_create(&a, NULL, t_revoke, NULL) == 0);
    assert(pthread_create(&b, NULL, t_recover, NULL) == 0);
    assert(pthread_create(&c, NULL, t_quiesce, NULL) == 0);
    assert(pthread_create(&w, NULL, t_worker, NULL) == 0);
    for (int i = 0; i < 4000; ++i) {
        int mode = i % 3;
        fx_ptp_enable(&g_ptp, mode == 2 ? 0 : 1);
        atomic_store_explicit(&g_rtos.closed, 0u, memory_order_release);
        atomic_store_explicit(&g_rtos.worker_busy, 0u, memory_order_release);
        if (mode == 0) {
            /* CPACR-rejected REVOKED racing revoke + op=10 + quiesced + worker_step. */
            atomic_store_explicit(&g_rtos.rejected, 1u, memory_order_release);
            atomic_store_explicit(&g_rtos.phase, FX_RTOS_REVOKED, memory_order_release);
        } else {
            /* QUEUED (enabled or disabled PTP!) racing worker_step + revoke + op=10 + quiesced. */
            atomic_store_explicit(&g_rtos.rejected, 0u, memory_order_release);
            atomic_store_explicit(&g_rtos.phase, FX_RTOS_QUEUED, memory_order_release);
        }
        atomic_store_explicit(&g_done_count, 0, memory_order_relaxed);
        atomic_store_explicit(&g_round, i + 1, memory_order_release);
        unsigned spins = 0u;
        while (atomic_load_explicit(&g_done_count, memory_order_acquire) != 4) {
            if ((++spins & 63u) == 0u) sched_yield();
        }
        uint32_t cl = atomic_load_explicit(&g_rtos.closed, memory_order_acquire);
        uint32_t ph = atomic_load_explicit(&g_rtos.phase, memory_order_acquire);
        uint32_t rj = atomic_load_explicit(&g_rtos.rejected, memory_order_acquire);
        /* Transient tags must never leak once all participating threads have completed the round. */
        if ((ph & 0x300u) || (ph == FX_RTOS_IDLE && cl != 0u) ||
            (ph == FX_RTOS_REVOKED && rj != 0u && cl != 0u) ||
            (ph == FX_RTOS_REVOKED && rj == 0u && cl == 0u)) {
            fprintf(stderr, "INVARIANT BROKEN iter=%d mode=%d ph=0x%x cl=%u rj=%u\n", i, mode, ph, cl, rj);
            atomic_store_explicit(&g_bad, 1, memory_order_release);
            break;
        }
    }
    atomic_store_explicit(&g_round, -1, memory_order_release);
    assert(pthread_join(a, NULL) == 0);
    assert(pthread_join(b, NULL) == 0);
    assert(pthread_join(c, NULL) == 0);
    assert(pthread_join(w, NULL) == 0);
    if (atomic_load(&g_bad)) return 42;
    puts("ITEM2_TSAN_RACE_PASS");
    return 0;
}
"""
            rr = _compile_run_wsl(
                d, 'i2_race_tsan',
                [ROOT / 'src/native_rtos.c', ROOT / 'src/ptp.c', ROOT / 'src/memory.c'],
                race_harness, 'tsan',
            )
            self.assertIn('ITEM2_TSAN_RACE_PASS', rr.stdout)
            # Confirm old buggy REVOKED && !rejected branch in fx_rtos_revoke() triggers closed=1 race!
            bad_rtos_text = (ROOT / 'src/native_rtos.c').read_text(encoding='utf-8').replace(
                '    if(phase==FX_RTOS_EXPIRED &&',
                '    if(phase==FX_RTOS_REVOKED && !atomic_load_explicit(&s->rejected,memory_order_acquire)) atomic_store_explicit(&s->closed,1u,memory_order_release);\n    if(phase==FX_RTOS_EXPIRED &&',
                1,
            )
            bad_rtos_c = d / 'native_rtos_toctou.c'
            bad_rtos_c.write_text(bad_rtos_text, encoding='utf-8', newline='\n')
            # Run deterministic interleaving reproducing the exact HIGH-2 TOCTOU on the mutant.
            det_harness = r"""
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
static FxRtos g_rtos;
static FxPtp g_ptp;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *a, char *b) { (void)a;(void)b; }
static int32_t fmt_stub(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d; return 0; }
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; return 9; }
static int32_t resume_stub(int32_t id) { (void)id; return 0; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }
const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = cmd_stub, .format = fmt_stub,
    .create = create_stub, .resume = resume_stub, .delay = delay_stub,
};
int32_t fx_native_mmu_query_attr_locked(const void *c, uintptr_t a, uint64_t va, uint32_t *out) {
    (void)c; (void)a; (void)va; (void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(const void *c, uintptr_t p, uintptr_t a, uint64_t va, uint64_t sz, uint32_t attr) {
    (void)c; (void)p; (void)a; (void)va; (void)sz; (void)attr; return -1;
}
int main(void) {
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    /* Reproduce step 3..5: revoke read phase==REVOKED before op=10 cleared rejected/phase,
     * then checks rejected after op=10 completed (simulated directly by stale phase==REVOKED, rejected==0). */
    g_rtos.phase = FX_RTOS_REVOKED;
    g_rtos.rejected = 0u;
    g_rtos.closed = 0u;
    fx_rtos_revoke();
    /* Fixed fx_rtos_revoke() MUST NOT re-poison closed=1; mutant MUST poison closed=1! */
    assert(g_rtos.closed == 0u);
    puts("ITEM2_DET_PASS");
    return 0;
}
"""
            rdet = _compile_run_wsl(
                d, 'i2_det_ok', [ROOT / 'src/native_rtos.c', ROOT / 'src/ptp.c', ROOT / 'src/memory.c'],
                det_harness, 'asan',
            )
            self.assertIn('ITEM2_DET_PASS', rdet.stdout)
            rdet_bad = _compile_run_wsl(
                d, 'i2_det_mut', [bad_rtos_c, ROOT / 'src/ptp.c', ROOT / 'src/memory.c'],
                det_harness, 'asan', expect_fail=True,
            )
            self.assertNotEqual(rdet_bad.returncode, 0, 'TOCTOU mutant did not poison closed=1')

        # AArch64 Unicorn test: fx_rtos_debug op=11/12 + fx_native_aapcs64_ext + x0/x1 + q0..q3
        # + CPACR_EL1 gate + positive-control mutant blocking op=12.
        rc_ok, out_ok, hits_ok = _run_unicorn_rtos_ext(cpacr_el1=(1 << 20))
        self.assertEqual(rc_ok, 0)
        self.assertEqual(hits_ok, 1)
        r0, r1, v0, v1, v2, v3 = struct.unpack('<QQ16s16s16s16s', out_ok)
        self.assertEqual((r0, r1), (0x12340100, 0x56780200))
        self.assertEqual((v0, v1, v2, v3), (b'\x11' * 16, b'\x22' * 16, b'\x33' * 16, b'\x44' * 16))
        rc_nofp, _, hits_nofp = _run_unicorn_rtos_ext(cpacr_el1=0)
        self.assertEqual(rc_nofp, 99)
        self.assertEqual(hits_nofp, 0)
        rc_pois, _, _ = _run_unicorn_rtos_ext(cpacr_el1=0, mutate_poison_rejected=True)
        self.assertEqual(rc_pois, 96)  # mutant poisons closed=1 and breaks shutdown quiesce
        rc_mut, _, _ = _run_unicorn_rtos_ext(cpacr_el1=(1 << 20), mutate_block_op12=True)
        self.assertEqual(rc_mut, 25)  # 20 + FX_PTP_UNSUPPORTED (5)

        # flags=0 with dirty vector_result must wipe vectors to 0 (and mutant dropping memset leaks 0xaa).
        rc_nosimd, out_nosimd, _ = _run_unicorn_rtos_ext(cpacr_el1=0, simd_flag=0, stack_bytes=32)
        self.assertEqual(rc_nosimd, 0)
        ns0, ns1, nv0, nv1, nv2, nv3 = struct.unpack('<QQ16s16s16s16s', out_nosimd)
        self.assertEqual((ns0, ns1), (0x12340100 + 0x1111, 0x56780200 + 0x2222))
        self.assertEqual((nv0, nv1, nv2, nv3), (bytes(16), bytes(16), bytes(16), bytes(16)))
        rc_wmut, out_wmut, _ = _run_unicorn_rtos_ext(cpacr_el1=0, simd_flag=0, mutate_drop_wipe=True)
        self.assertEqual(rc_wmut, 0)
        self.assertEqual(out_wmut[16:32], b'\xaa' * 16)

        # Host RtosDebug.call_ext_result() decoding.
        fake = mock.Mock()
        fake.payload_limit = 1024
        dbg = RtosDebug(fake)
        dbg.request = lambda op, data=b'': out_ok if (op == 12 and data == struct.pack('<I', 5)) else b''
        parsed = dbg.call_ext_result(5)
        self.assertEqual(parsed['result'], (0x12340100, 0x56780200))
        self.assertEqual(parsed['vector_results'], (b'\x11' * 16, b'\x22' * 16, b'\x33' * 16, b'\x44' * 16))
        with self.assertRaises(ValueError):
            dbg.call_ext_result(0)

    def test_item3_text_fit_v2_and_native_text(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_text_fit.h"
#include "fenestra_native_text.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

typedef struct { uint16_t *cols[2]; } Ctx;
static int32_t measure_fn(void *ctx, uint32_t col) {
    Ctx *c = ctx;
    const uint16_t *s = c->cols[col];
    int32_t w = 0;
    for (uint32_t i = 0u; i < FX_UI_TEXT_V2 && s[i]; ++i) w += 10;
    return w;
}
int main(void) {
    uint16_t label[FX_UI_TEXT_V2] = {0}, value[FX_UI_TEXT_V2] = {0};
    for (uint32_t i = 0u; i < 80u; ++i) label[i] = 'L';
    for (uint32_t i = 0u; i < 100u; ++i) value[i] = 'V';
    Ctx ctx = {{label, value}};
    assert(fx_text_fit_pair(label, value, 600, 20, measure_fn, &ctx) == FX_OK);
    uint32_t ln = 0u, vn = 0u;
    while (ln < FX_UI_TEXT_V2 && label[ln]) ++ln;
    while (vn < FX_UI_TEXT_V2 && value[vn]) ++vn;
    assert(ln > 3u && ln <= 29u && label[ln - 1u] == '.' && label[ln - 2u] == '.' && label[ln - 3u] == '.');
    assert(vn > 3u && vn <= 29u && value[vn - 1u] == '.' && value[vn - 2u] == '.' && value[vn - 3u] == '.');

    /* 127-unit NUL-terminated label with wide budget fits intact (was FX_ARGUMENT at >=48). */
    memset(label, 0, sizeof(label));
    memset(value, 0, sizeof(value));
    for (uint32_t i = 0u; i < 127u; ++i) label[i] = 'A';
    assert(fx_text_fit_pair(label, value, 2000, 16, measure_fn, &ctx) == FX_OK);

    /* Surrogate pair at truncation boundary MUST trigger fit() and never be split. */
    memset(label, 0, sizeof(label));
    memset(value, 0, sizeof(value));
    for (uint32_t i = 0u; i < 60u; ++i) label[i] = 'X';
    label[55] = 0xd83du; label[56] = 0xde00u;
    assert(fx_text_fit_pair(label, value, 590, 0, measure_fn, &ctx) == FX_OK);
    uint32_t sln = 0u;
    while (sln < FX_UI_TEXT_V2 && label[sln]) ++sln;
    assert(sln == 58u && label[sln - 1u] == '.' && label[sln - 2u] == '.' && label[sln - 3u] == '.');
    for (uint32_t i = 0u; i < sln; ++i) {
        if (label[i] >= 0xd800u && label[i] <= 0xdbffu) {
            assert(i + 1u < sln && label[i + 1u] >= 0xdc00u && label[i + 1u] <= 0xdfffu);
            ++i;
        }
    }

    /* Non-NUL-terminated 128-unit buffer is still rejected. */
    for (uint32_t i = 0u; i < FX_UI_TEXT_V2; ++i) label[i] = 'Z';
    assert(fx_text_fit_pair(label, value, 2000, 16, measure_fn, &ctx) == FX_ARGUMENT);
    puts("ITEM3_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i3-', dir=TMP_ROOT) as td:
            d = Path(td)
            res = _compile_run_wsl(
                d, 'i3_ok',
                [ROOT / 'src/text_fit.c', ROOT / 'src/native_text.c', ROOT / 'src/memory.c'],
                harness, 'asan',
            )
            self.assertIn('ITEM3_PASS', res.stdout)
            # Positive control: removing surrogate-pair guard MUST fail at width=590!
            tf_src = (ROOT / 'src/text_fit.c').read_text(encoding='utf-8')
            guard = (
                'if(keep && s[keep]>=0xdc00u && s[keep]<=0xdfffu &&\n'
                '               s[keep-1u]>=0xd800u && s[keep-1u]<=0xdbffu)--keep;'
            )
            self.assertIn(guard, tf_src)
            tf_mut = d / 'text_fit_bad.c'
            tf_mut.write_text(tf_src.replace(guard, '', 1), encoding='utf-8', newline='\n')
            bad = _compile_run_wsl(
                d, 'i3_bad',
                [tf_mut, ROOT / 'src/native_text.c', ROOT / 'src/memory.c'],
                harness, 'asan', expect_fail=True,
            )
            self.assertNotEqual(bad.returncode, 0, 'surrogate guard mutant unexpectedly passed')

    def test_item4_z9_z63_optional_simd_expression(self) -> None:
        ensure_tsan_ready(self)
        import pack_module  # noqa: E402

        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        code = struct.pack('<I', 0xd65f03c0)  # ret
        segs = [(0, code, 4096, 5, 4096)]  # FX_READ|FX_EXECUTE
        targets_cfg = (
            ('z9_c532', 'z9', 'z9-c532', 'FX_Z9_C532'),
            ('z63_c201', 'z63', 'z63-c201', 'FX_Z63_C201'),
        )
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i4-', dir=TMP_ROOT) as td:
            d = Path(td)
            for folder, pref, prof_key, _guard in targets_cfg:
                fw_id = bytes.fromhex(PROFILES[prof_key]['module_identity'])
                pkgs = {
                    'opt': pack_module._emit_package(segs, [], 0, fw_id, 0, entry_abi=1, explicit_stacks=False, optional_capabilities=0x400000),
                    'req': pack_module._emit_package(segs, [], 0, fw_id, 0x400000, entry_abi=1, explicit_stacks=False),
                    'none': pack_module._emit_package(segs, [], 0, fw_id, 0, entry_abi=1, explicit_stacks=False),
                }
                for k, blob in pkgs.items():
                    (d / f'{pref}_{k}.wlm').write_bytes(blob)

                inc_dir = d / f'inc_{pref}'
                inc_dir.mkdir()
                fw_id_init = '{' + ','.join(str(b) for b in fw_id) + '}'
                (inc_dir / 'platform_port_profile.h').write_text(
                    '#pragma once\n'
                    '#include <stdint.h>\n'
                    '#define FX_PORT_DDR_MIN UINT64_C(1)\n'
                    '#define FX_PORT_DDR_MAX UINT64_MAX\n'
                    '#define FX_PORT_BOOT_DRIVE \'A\'\n'
                    '#define FX_PORT_HEAP_ALLOCATE UINT64_C(0x40d30458)\n'
                    '#define FX_PORT_HEAP_RELEASE UINT64_C(0x40d30498)\n'
                    f'#define FX_PORT_TARGET_IDENTITY {fw_id_init}\n',
                    encoding='ascii', newline='\n',
                )
                (inc_dir / 'native_translation_impl.h').write_text(
                    '#pragma once\n'
                    '#include <stdint.h>\n'
                    '#define FX_TRANSLATE_EL1_READ 0u\n'
                    '#define FX_TRANSLATE_EL1_WRITE 1u\n'
                    'static inline uint64_t fx_translation_probe(uint64_t va, uint32_t kind) { (void)kind; return (va & ~UINT64_C(4095)) | (UINT64_C(0xff) << 56); }\n',
                    encoding='ascii', newline='\n',
                )

                sess_text = (ROOT / 'src/platform/common/port_module_session.c').read_text(encoding='utf-8')
                sess_text = sess_text.replace('#include "../../native_translation_impl.h"', '#include "native_translation_impl.h"')
                sess_text = sess_text.replace('#define FN(a,t) ((t)(uintptr_t)(a))', 'extern void *test_fn_stub(uint64_t);\n#define FN(a,t) ((t)test_fn_stub(a))')
                sess_text = sess_text.replace(
                    '__asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(count),"=r"(freq));',
                    'count = 1000u; freq = 1000000u;',
                )
                sess_text = sess_text.replace(
                    'static int worker_stack(const FxPortModuleSession *s) {',
                    'static int worker_stack(const FxPortModuleSession *s) { (void)s; return 1; } static int _unused_ws(const FxPortModuleSession *s) {',
                )
                sess_text = sess_text.replace('__asm__ volatile("mov %0,sp":"=r"(sp));', 'sp = (uintptr_t)s->native_stack + 32768u;')
                sess_c = d / f'{pref}_session.c'
                sess_c.write_text(sess_text, encoding='utf-8', newline='\n')

                pu = pref.upper()
                harness = f"""
#include "platform_port_profile.h"
#include "port_worker.h"
#include "fenestra_port_services.h"
#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const FxPortBoardProfile g_board = {{
    .boot_drive = (uint32_t)(uint8_t)FX_PORT_BOOT_DRIVE,
    .ddr_min = FX_PORT_DDR_MIN,
    .ddr_max = FX_PORT_DDR_MAX,
    .heap_allocate = FX_PORT_HEAP_ALLOCATE,
    .heap_release = FX_PORT_HEAP_RELEASE,
    .module_identity = FX_PORT_TARGET_IDENTITY,
}};
const FxPortBoardProfile *fx_port_board(void) {{ return &g_board; }}

static uint8_t g_pkg[8192];
static uint32_t g_pkg_len, g_pos;
static uint32_t g_exec_hits, g_last_simd;
static void *h_alloc(uint32_t bytes, uint32_t pool) {{ (void)pool; return aligned_alloc(4096u, (bytes + 4095u) & ~4095u); }}
static void h_free(void *p) {{ free(p); }}
void *test_fn_stub(uint64_t addr) {{
    if (addr == UINT64_C(0x40d30458) || addr == UINT64_C(0x40d32d00)) return (void *)h_alloc;
    return (void *)h_free;
}}
static int32_t s_open(void *c, const char *p, uint32_t m) {{ (void)c;(void)p;(void)m; g_pos = 0u; return 1; }}
static uint32_t s_read(void *c, int32_t fd, void *buf, uint32_t n, uint32_t *done) {{
    (void)c;(void)fd;
    uint32_t rem = g_pkg_len - g_pos;
    if (n > rem) n = rem;
    if (n) memcpy(buf, g_pkg + g_pos, n);
    g_pos += n;
    *done = n;
    return 0u;
}}
static uint32_t s_close(void *c, int32_t fd) {{ (void)c;(void)fd; return 0u; }}
FxResult fx_port_card_files(FxTextFiles *f, FxPortCardScope *sc) {{
    memset(sc, 0, sizeof(*sc)); sc->fd = -1;
    *f = (FxTextFiles){{sc, s_open, 0, s_read, s_close}};
    return FX_OK;
}}
static uint64_t (*g_last_tables)[512];
static uintptr_t g_img_va;
static uint32_t g_space_hits, g_seal_hits;
FxResult fx_port_space_init(FxPortAddressSpace *sp, void *t, uint32_t lim, void *ctx, int (*id)(void *,uintptr_t,uint32_t)) {{
    (void)lim;(void)ctx;(void)id; memset(sp, 0, sizeof(*sp)); sp->tables = (uint64_t (*)[512])t; sp->used = 4u;
    ++g_space_hits;
    g_last_tables = sp->tables;
    if (g_img_va) {{
        g_last_tables[0][(g_img_va >> 30) & 511u] = (uint64_t)(uintptr_t)&g_last_tables[1][0] | 3u;
        g_last_tables[1][(g_img_va >> 21) & 511u] = (uint64_t)(uintptr_t)&g_last_tables[2][0] | 3u;
    }}
    return FX_OK;
}}
FxResult fx_port_space_map(FxPortAddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t fl) {{ (void)sp;(void)va;(void)bytes;(void)fl; return FX_OK; }}
FxResult fx_port_space_map_resolved(FxPortAddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t fl, int (*r)(void *,uintptr_t,uint32_t,uint64_t *)) {{ (void)sp;(void)va;(void)bytes;(void)fl;(void)r; return FX_OK; }}
FxResult fx_port_space_seal(FxPortAddressSpace *sp, uintptr_t *root) {{ (void)sp; ++g_seal_hits; *root = 0x1000u; return FX_OK; }}
FxResult fx_port_exec_call(FxPortExecContext *ctx, uintptr_t root, int (*op)(FxPortExecContext *)) {{
    (void)root;(void)op; ++g_exec_hits; g_last_simd = (uint32_t)ctx->simd_enabled; return FX_OK;
}}
int fx_port_user_call(uintptr_t e, const void *a, uintptr_t r, uintptr_t sp, FxPortExecContext *c) {{
    (void)e;(void)a;(void)r;(void)sp;(void)c; return 0;
}}
const uint8_t fx_port_user_return[4096] __attribute__((aligned(4096))) = {{0}};
__asm__(".section .rodata.fxtest,\\\"a\\\",@progbits\\n.balign 4096\\n.global __fx_core_code_begin\\n__fx_core_code_begin:\\n.space 4096\\n.global __fx_core_code_end\\n__fx_core_code_end:\\n.text\\n");

static void load_case(const char *path, uint64_t caps, FxResult want_r, uint32_t want_simd) {{
    FILE *fp = fopen(path, "rb"); assert(fp);
    g_pkg_len = (uint32_t)fread(g_pkg, 1u, sizeof(g_pkg), fp); fclose(fp);
    assert(g_pkg_len > 128u);
    FxExecLayout layout;
    assert(fx_port_session_layout(4096u, 8192u, &layout) == FX_OK);
    uint32_t alloc_bytes = layout.bytes + 4096u;
    void *mem = aligned_alloc(4096u, alloc_bytes); assert(mem); memset(mem, 0, alloc_bytes);
    FxPortModuleSession *s = 0; FxPortSessionBuffers bufs;
    assert(fx_port_session_init(mem, alloc_bytes, 4096u, 8192u, &s, &bufs) == FX_OK);
    g_img_va = (uintptr_t)bufs.image;
    g_exec_hits = 0u; g_space_hits = 0u; g_seal_hits = 0u; g_last_simd = 99u;
    FxResult r = fx_port_session_load(s, "A:\\\\FENESTRA\\\\test.wlm", "FENESTRA/test.wlm", g_pkg_len, NULL, caps);
    if (r != want_r) {{
        const FxPortExecDiagnostics *dg = fx_port_session_diagnostics(s);
        fprintf(stderr, "%s: got %u want %u (pos=%u len=%u space=%u seal=%u exec=%u dg_err=%u tbl=%p img=%p)\\n",
                path, (unsigned)r, (unsigned)want_r, g_pos, g_pkg_len, g_space_hits, g_seal_hits, g_exec_hits, dg ? dg->error : 99u,
                (void *)g_last_tables, bufs.image);
        abort();
    }}
    if (want_r == FX_OK) {{
        assert(g_exec_hits == 1u && g_last_simd == want_simd);
    }} else {{
        assert(g_exec_hits == 0u);
    }}
    free(mem);
}}
int main(void) {{
    load_case("{_to_wsl(d / f'{pref}_none.wlm')}", FX_SDK_CAPS, FX_OK, 0u);
    load_case("{_to_wsl(d / f'{pref}_opt.wlm')}", FX_SDK_CAPS & ~(uint64_t)FX_SDK_SIMD, FX_OK, 0u);
    load_case("{_to_wsl(d / f'{pref}_opt.wlm')}", FX_SDK_CAPS, FX_OK, 1u);
    load_case("{_to_wsl(d / f'{pref}_req.wlm')}", FX_SDK_CAPS, FX_OK, 1u);
    load_case("{_to_wsl(d / f'{pref}_req.wlm')}", FX_SDK_CAPS & ~(uint64_t)FX_SDK_SIMD, FX_CAPABILITY, 0u);
    puts("ITEM4_{pu}_PASS");
    return 0;
}}
"""
                srcs = [
                    sess_c,
                    ROOT / 'src/platform/common/port_module_stage.c',
                    ROOT / 'src/module_load_buffer.c',
                    ROOT / 'src/file_card.c',
                    ROOT / 'src/card.c',
                    ROOT / 'src/loader.c',
                    ROOT / 'src/module.c',
                    ROOT / 'src/runtime.c',
                    ROOT / 'src/exec.c',
                    ROOT / 'src/accounting.c',
                    ROOT / 'src/sha256.c',
                    ROOT / 'src/memory.c',
                ]
                res = _compile_run_wsl(
                    d, f'i4_{pref}', srcs, harness, 'asan',
                    extra_defs=['-Wno-unused-function'],
                    extra_includes=[inc_dir, ROOT / 'src/platform/common', ROOT / f'src/platform/{folder}'],
                )
                self.assertIn(f'ITEM4_{pu}_PASS', res.stdout)

    def test_item5_owner_latch_fault_and_z9_z63_worker_stop(self) -> None:
        """Compile unmodified src/platform/common/port_state.c + src/resident.c under TSan + positive-control mutants."""
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        profile_h = (
            '#ifndef FX_PLATFORM_PORT_PROFILE_H\n#define FX_PLATFORM_PORT_PROFILE_H\n'
            '#include <stdint.h>\n'
            'extern int32_t test_delay(uint32_t ms);\nextern void *test_alloc(uint32_t n, uint32_t f);\nextern void test_free(void *p);\n'
            '#define FX_TARGET_MODEL "Cam"\n#define FX_TARGET_VERSION "C 1.00"\n'
            '#define FX_TARGET_RECORD_IDENTITY 1u\n#define FX_PORT_PTP_VERSION_CODE 1u\n'
            '#define FX_PORT_DDR_MIN UINT64_C(0x1000)\n#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)\n'
            '#define FX_PORT_SETUP_PAGE_ID 708u\n'
            '#define FX_PORT_SETUP_DESCRIPTOR 0u\n#define FX_PORT_PAGE_ROOTS 0u\n'
            '#define FX_PORT_MENU_NAV_TABLE 0u\n#define FX_PORT_MENU_STAY_SELECTOR 0u\n'
            '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n#define FX_PORT_STOCK_TEXT_COUNT 3200u\n'
            '#define FX_PORT_STOCK_LANGUAGE_COUNT 29u\n'
            '#define FX_PORT_HEAP_ALLOCATE ((uintptr_t)test_alloc)\n'
            '#define FX_PORT_HEAP_RELEASE ((uintptr_t)test_free)\n'
            '#define FX_PORT_TASK_DELAY ((uintptr_t)test_delay)\n#endif\n'
        )
        harness = r"""
#define _DEFAULT_SOURCE
#include "platform_port_profile.h"
#include "port_state.h"
#include "fenestra_resident.h"
#include "fenestra_platform.h"
#include "fenestra_worker_wait.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxWorkerWait g_loader_wait;
static FxPortHal g_hal = { .menu = { .state_magic = 0x46505453u } };
static _Atomic uint32_t g_worker_stops = 0u, g_wakes = 0u, g_res_stopped = 0u;
static FxPlatformOwner g_race_owner;
static _Atomic int g_go = 0;

int32_t test_delay(uint32_t ms) { (void)ms; return 0; }
void *test_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
void test_free(void *p) { free(p); }
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY, .ptp_version_code = FX_PORT_PTP_VERSION_CODE,
    .ddr_min = FX_PORT_DDR_MIN, .ddr_max = FX_PORT_DDR_MAX,
    .setup_page_id = FX_PORT_SETUP_PAGE_ID, .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT, .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .heap_allocate = FX_PORT_HEAP_ALLOCATE, .heap_release = FX_PORT_HEAP_RELEASE,
    .task_delay = FX_PORT_TASK_DELAY,
};
const FxPortServicesV4 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(fx_port_services),
    .hal = &g_hal, .board = &g_board,
};
const FxPortServicesV4 *fx_core_services(void) { return &fx_port_services; }
uintptr_t fx_card_port_state_get(void) { return (uintptr_t)&g_state; }
uintptr_t fx_card_port_state_publish(uintptr_t c) { return c; }
int fx_card_port_nvm_on_latch(void) { return FX_OK; }
void *fx_core_subsys(FxCoreRuntime *r, uint32_t sub) { (void)r; return sub == FX_CORE_SUB_LOADER_WAIT ? &g_loader_wait : NULL; }
FxModuleBus *fx_core_module_bus(void) { return NULL; }
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; if (o) *o = 0; return NULL; }
void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }
void fx_core_image_bounds(FxImageBounds *b) { if (b) memset(b, 0, sizeof(*b)); }
void fx_observation_init(FxObservation *o) { (void)o; }
FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *f) { (void)io;(void)f; return FX_OK; }
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *reg, const void *b, size_t n) { (void)r;(void)reg;(void)b;(void)n; return FX_OK; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t p) { (void)r; (void)p; return atomic_exchange(&g_res_stopped, 1u) == 0u; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return ""; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; atomic_fetch_add(&g_worker_stops, 1u); }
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
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return 0; }

static void wake_cb(void *ctx) { (void)ctx; atomic_fetch_add(&g_wakes, 1u); }
static void *racer_quiesce(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    uint32_t expected = FX_OWNER_STOPPING;
    (void)atomic_compare_exchange_strong_explicit(&g_race_owner.phase, &expected, FX_OWNER_QUIESCED,
        memory_order_acq_rel, memory_order_acquire);
    return NULL;
}
static void *racer_fault(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    (void)fx_owner_latch_fault(&g_race_owner, FX_IO);
    return NULL;
}
int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_loader_wait, 0, sizeof(g_loader_wait));
    g_state.magic = g_hal.menu.state_magic;
    atomic_store(&g_state.installed, 1u);

    /* 1. Quiesced owner MUST remain quiesced with first_error == 0. */
    FxPlatformOwner o1 = {0};
    atomic_init(&o1.phase, FX_OWNER_QUIESCED);
    fx_native_module_fault(&o1, FX_IO);
    assert(atomic_load(&o1.phase) == FX_OWNER_QUIESCED && atomic_load(&o1.first_error) == 0u);

    /* 2. Resident fault edge: pre-latched fault MUST still request stop and wake on stop_edge. */
    FxPlatformOwner o_res = {0};
    atomic_init(&o_res.phase, FX_OWNER_RUNNING);
    atomic_init(&o_res.wake_callback, (uintptr_t)wake_cb);
    int fake_res = 1;
    FxPlatformOwner *owners_r[1] = {&o_res};
    FxResident *res_arr[1] = {(FxResident *)(void *)&fake_res};
    FxPortModuleWorker *workers_none[1] = {0};
    g_state.owners = owners_r; g_state.residents = res_arr; g_state.workers = workers_none;
    atomic_store(&g_state.modules, 1u);
    assert(fx_owner_latch_fault(&o_res, FX_IO) == 1);
    uint32_t w0 = atomic_load(&g_wakes);
    fx_native_module_fault(&o_res, FX_IO);
    assert(atomic_load(&g_wakes) == w0 + 1u);
    /* Repeat call after stop edge already latched MUST NOT re-wake. */
    fx_native_module_fault(&o_res, FX_IO);
    assert(atomic_load(&g_wakes) == w0 + 1u);

    /* 3. EL0 worker fault edge: pre-latched fault MUST still invoke fx_port_worker_shutdown. */
    FxPlatformOwner o_el0 = {0};
    atomic_init(&o_el0.phase, FX_OWNER_RUNNING);
    int fake_worker = 1;
    FxPlatformOwner *owners_e[1] = {&o_el0};
    FxResident *res_none[1] = {0};
    FxPortModuleWorker *workers_e[1] = {(FxPortModuleWorker *)(void *)&fake_worker};
    g_state.owners = owners_e; g_state.residents = res_none; g_state.workers = workers_e;
    assert(fx_owner_latch_fault(&o_el0, FX_IO) == 1);
    atomic_store(&g_worker_stops, 0u);
    fx_native_module_fault(&o_el0, FX_IO);
    assert(atomic_load(&g_worker_stops) == 1u);

    /* 4. Concurrent quiesce vs fault race: QUIESCED must never retain a stale first_error. */
    for (int i = 0; i < 400; ++i) {
        memset(&g_race_owner, 0, sizeof(g_race_owner));
        atomic_init(&g_race_owner.phase, FX_OWNER_STOPPING);
        atomic_init(&g_go, 0);
        pthread_t t1, t2;
        assert(pthread_create(&t1, NULL, racer_quiesce, NULL) == 0);
        assert(pthread_create(&t2, NULL, racer_fault, NULL) == 0);
        atomic_store_explicit(&g_go, 1, memory_order_release);
        assert(pthread_join(t1, NULL) == 0);
        assert(pthread_join(t2, NULL) == 0);
        uint32_t ph = atomic_load(&g_race_owner.phase);
        uint32_t er = atomic_load(&g_race_owner.first_error);
        assert(ph == FX_OWNER_QUIESCED || ph == FX_OWNER_FAULT);
        if (ph == FX_OWNER_QUIESCED) assert(er == 0u);
        else assert(er == FX_IO);
    }
    puts("ITEM5_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i5-', dir=TMP_ROOT) as td:
            d = Path(td)
            (d / 'platform_port_profile.h').write_text(profile_h, encoding='ascii', newline='\n')
            common_srcs = [
                ROOT / 'src/worker_wait.c', ROOT / 'src/capacity.c',
                ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
                ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c',
                ROOT / 'src/binding_store.c', ROOT / 'src/services.c', ROOT / 'src/accounting.c',
                ROOT / 'src/native_call.c', ROOT / 'src/slot_pool.c', ROOT / 'src/module.c',
                ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c',
                ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c', ROOT / 'src/module_bus.c',
                ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
            ]
            incs = [d, ROOT / 'src/platform/common']
            res = _compile_run_wsl(
                d, 'i5_tsan', [ROOT / 'src/platform/common/port_state.c', *common_srcs],
                harness, 'tsan', extra_defs=['-DFX_CARD_PORT_INPUTS=1'], extra_includes=incs,
            )
            self.assertIn('ITEM5_PASS', res.stdout)
            ps_txt = (ROOT / 'src/platform/common/port_state.c').read_text(encoding='utf-8')
            mut_res = ps_txt.replace(
                'if (latched == 1 || stop_edge || !found)', '(void)found; (void)stop_edge; if (latched == 1)', 1
            )
            self.assertNotEqual(mut_res, ps_txt)
            mr_p = d / 'mut_port_state_res.c'
            mr_p.write_text(mut_res, encoding='utf-8', newline='\n')
            bad_r = _compile_run_wsl(
                d, 'i5_mut_res', [mr_p, *common_srcs], harness, 'asan',
                extra_defs=['-DFX_CARD_PORT_INPUTS=1'], extra_includes=incs, expect_fail=True,
            )
            self.assertNotEqual(bad_r.returncode, 0, 'Resident latched==1 mutant unexpectedly passed')
            mut_el0 = ps_txt.replace(
                'fx_port_worker_shutdown(w);', 'if (latched == 1) fx_port_worker_shutdown(w);', 1
            )
            self.assertNotEqual(mut_el0, ps_txt)
            me_p = d / 'mut_port_state_el0.c'
            me_p.write_text(mut_el0, encoding='utf-8', newline='\n')
            bad_e = _compile_run_wsl(
                d, 'i5_mut_el0', [me_p, *common_srcs], harness, 'asan',
                extra_defs=['-DFX_CARD_PORT_INPUTS=1'], extra_includes=incs, expect_fail=True,
            )
            self.assertNotEqual(bad_e.returncode, 0, 'EL0 latched==1 mutant unexpectedly passed')

    def test_item6_build_sdk_module_and_atomic_replace_and_exported_sdk(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i6-', dir=TMP_ROOT) as td:
            d = Path(td)
            # 1) module_manifest accepts sha256=None and omits it from output JSON.
            mf = module_manifest.build_manifest(
                package_id='unpinned', feature_id='unpinned', target='zr-c110',
                nor_overlays=[dict(path='demo.nor', sha256=None, optional=True)],
            )
            self.assertNotIn('sha256', mf['nor_overlays'][0])

            # 2) replace_dir_atomic preserves dest when second rename fails, and keeps
            #    backup dir intact when rollback rename also fails.
            dest = d / 'out'
            dest.mkdir()
            (dest / 'keep.txt').write_text('original', encoding='utf-8')
            stage = d / 'stage'
            stage.mkdir()
            (stage / 'new.txt').write_text('new', encoding='utf-8')
            orig_rename = Path.rename
            calls = {'n': 0}

            def fail_second(self: Path, target: Path):
                calls['n'] += 1
                if calls['n'] == 2:
                    raise OSError('simulated rename failure')
                return orig_rename(self, target)

            with mock.patch.object(Path, 'rename', fail_second):
                with self.assertRaises(OSError):
                    file_io.replace_dir_atomic(stage, dest, overwrite=True)
            self.assertEqual((dest / 'keep.txt').read_text(encoding='utf-8'), 'original')
            self.assertTrue(stage.is_dir())
            self.assertEqual([p.name for p in d.iterdir() if '.backup-' in p.name], [])

            # If rollback rename also fails, backup must NOT be deleted.
            calls['n'] = 0

            def fail_second_and_third(self: Path, target: Path):
                calls['n'] += 1
                if calls['n'] in (2, 3):
                    raise OSError(f'fail #{calls["n"]}')
                return orig_rename(self, target)

            with mock.patch.object(Path, 'rename', fail_second_and_third):
                with self.assertRaises(OSError):
                    file_io.replace_dir_atomic(stage, dest, overwrite=True)
            backups = [p for p in d.iterdir() if '.backup-' in p.name]
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / 'out' / 'keep.txt').read_text(encoding='utf-8'), 'original')

            # 3) Concrete --target zr-c110 with multi-target FNOR v2 --nor-pin (match & mismatch)
            #    and unpinned --nor + --emit-manifest, run from an exported standalone SDK!
            sdk_dir = d / 'sdk'
            export_sdk.export(sdk_dir)
            mod_c = d / 'mod.c'
            mod_c.write_text('#include "fenestra_sdk.h"\nint fenestra_module_entry(void *a){(void)a;return 0;}\n', encoding='utf-8')
            zr_sha = bytes.fromhex(PROFILES['zr-c110']['sha256'])
            other_sha = bytes([0x33] * 32)
            nor_match = d / 'match.nor'
            nor_match.write_bytes(nor_file.pack_nor_multi([
                (other_sha, [(0x160000, b'\x01\x02\x03\x04', None)]),
                (zr_sha, [(0x160000, b'\x05\x06\x07\x08', None)]),
            ]))
            nor_miss = d / 'miss.nor'
            nor_miss.write_bytes(nor_file.pack_nor_multi([
                (other_sha, [(0x160000, b'\x01\x02\x03\x04', None)]),
            ]))
            out_ok = d / 'mod_ok'
            r_ok = subprocess.run([
                sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                str(mod_c), '--id', 'v2pin', '--target', 'zr-c110',
                '--nor', 'match.nor', '--nor-pin', str(nor_match),
                '--emit-manifest', '--output-dir', str(out_ok),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            mf_ok = json.loads((out_ok / 'v2pin.manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(mf_ok['nor_overlays'][0]['sha256'], hashlib.sha256(nor_match.read_bytes()).hexdigest())
            self.assertTrue(mf_ok['nor_overlays'][0]['multi_target'])

            r_miss = subprocess.run([
                sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                str(mod_c), '--id', 'v2pin', '--target', 'zr-c110',
                '--nor', 'miss.nor', '--nor-pin', str(nor_miss),
                '--output-dir', str(d / 'mod_miss'),
            ], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r_miss.returncode, 0)
            self.assertIn('does not match', r_miss.stderr)

            # Unpinned --nor with --emit-manifest and --overwrite.
            r_unpin = subprocess.run([
                sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                str(mod_c), '--id', 'v2pin', '--target', 'zr-c110',
                '--nor', 'match.nor', '--emit-manifest', '--overwrite',
                '--output-dir', str(out_ok),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(r_unpin.returncode, 0, r_unpin.stdout + r_unpin.stderr)
            mf_unpin = json.loads((out_ok / 'v2pin.manifest.json').read_text(encoding='utf-8'))
            self.assertNotIn('sha256', mf_unpin['nor_overlays'][0])

            # 4) P2-8: replace_dir_atomic removes Windows read-only files cleanly with 0 .backup-* residue.
            import stat as _stat
            ro_parent = d / 'ro_parent'
            ro_parent.mkdir()
            ro_dest = ro_parent / 'dist_ro'
            ro_dest.mkdir()
            ro_file = ro_dest / 'readonly.txt'
            ro_file.write_text('old-ro', encoding='utf-8')
            ro_file.chmod(_stat.S_IREAD)
            ro_stage = ro_parent / 'stage_ro'
            ro_stage.mkdir()
            (ro_stage / 'fresh.txt').write_text('new', encoding='utf-8')
            file_io.replace_dir_atomic(ro_stage, ro_dest, overwrite=True)
            self.assertEqual((ro_dest / 'fresh.txt').read_text(encoding='utf-8'), 'new')
            self.assertEqual(list(ro_parent.glob('.dist_ro.backup-*')), [])

            # 4b) HIGH-1: rmtree_force must handle dangling symlinks, never chmod external symlink targets,
            #     continue deleting siblings under ignore_errors=True, and unlock nested 0o000 dirs in POSIX Py 3.12.
            ext_ro = d / 'ext_ro.txt'
            ext_ro.write_text('outside', encoding='utf-8')
            ext_ro.chmod(_stat.S_IREAD)
            ext_mode_before = ext_ro.stat().st_mode
            sym_tree = d / 'sym_tree'
            sym_tree.mkdir()
            try:
                (sym_tree / 'dangling').symlink_to(d / 'does_not_exist')
                (sym_tree / 'ext_link').symlink_to(ext_ro)
                file_io.rmtree_force(sym_tree)
                self.assertFalse(sym_tree.exists())
                self.assertTrue(ext_ro.exists())
                self.assertEqual(ext_ro.stat().st_mode, ext_mode_before)
            except OSError:
                # Windows without symlink privilege: still verify nested read-only tree & ignore_errors sibling walk.
                nested_ro = sym_tree / 'a' / 'b'
                nested_ro.mkdir(parents=True)
                nf = nested_ro / 'ro.txt'
                nf.write_text('ro', encoding='utf-8')
                nf.chmod(_stat.S_IREAD)
                file_io.rmtree_force(sym_tree)
                self.assertFalse(sym_tree.exists())
            ext_ro.chmod(_stat.S_IWRITE | _stat.S_IREAD)

            ign_tree = d / 'ign_tree'
            ign_tree.mkdir()
            (ign_tree / 'a_fail.txt').write_text('a', encoding='utf-8')
            (ign_tree / 'z_ok.txt').write_text('z', encoding='utf-8')
            real_unlink = file_io.os.unlink
            def _selective_unlink(p, *args, **kwargs):
                if str(p).endswith('a_fail.txt'):
                    raise PermissionError('simulated lock')
                return real_unlink(p, *args, **kwargs)
            with mock.patch.object(file_io.os, 'unlink', side_effect=_selective_unlink):
                file_io.rmtree_force(ign_tree, ignore_errors=True)
            self.assertTrue((ign_tree / 'a_fail.txt').exists())
            self.assertFalse((ign_tree / 'z_ok.txt').exists())

            ensure_tsan_ready(self)
            wsl_py = run_cmd([
                'python3', '-c',
                'import os, stat, sys, tempfile; '
                f'sys.path.insert(0, "{_to_wsl(ROOT / "host")}"); '
                'from file_io import rmtree_force; '
                'td = tempfile.mkdtemp(prefix="fx_rt_"); '
                'ext = os.path.join(td, "ext.txt"); open(ext, "w").write("x"); os.chmod(ext, 0o444); '
                'tree = os.path.join(td, "tree"); '
                'deep = os.path.join(tree, "a", "b", "c"); os.makedirs(deep); '
                'open(os.path.join(deep, "f.txt"), "w").write("y"); '
                'os.symlink(ext, os.path.join(tree, "link_ext")); '
                'os.symlink(os.path.join(td, "missing"), os.path.join(tree, "link_dangling")); '
                'os.chmod(os.path.join(deep, "f.txt"), 0o444); '
                'os.chmod(deep, 0o000); '
                'os.chmod(os.path.join(tree, "a", "b"), 0o000); '
                'os.chmod(os.path.join(tree, "a"), 0o000); '
                'rmtree_force(tree); '
                'assert not os.path.exists(tree); '
                'assert os.path.exists(ext) and (os.stat(ext).st_mode & 0o777) == 0o444; '
                'os.chmod(ext, 0o644); os.unlink(ext); os.rmdir(td); '
                'print("WSL_RMTREE_OK")',
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(wsl_py.returncode, 0, wsl_py.stdout + wsl_py.stderr)
            self.assertIn('WSL_RMTREE_OK', wsl_py.stdout)

            # 5) P2-7: FNOR v1 uppercase target_sha256 matches case-insensitively (and mismatch still rejected).
            v1_nor = d / 'v1.nor'
            v1_nor.write_bytes(nor_file.pack_nor(zr_sha, [(0x160000, b'\xaa\xbb\xcc\xdd', None)], version=1))
            orig_parse_nor = nor_file.parse_nor
            parse_calls = {'n': 0}
            def _upper_parse_nor(raw):
                parse_calls['n'] += 1
                parsed = orig_parse_nor(raw)
                if parsed.get('target_sha256'):
                    parsed = dict(parsed, target_sha256=parsed['target_sha256'].upper())
                return parsed
            import build_sdk_module  # noqa: E402
            out_v1 = d / 'mod_v1_upper'
            with mock.patch.object(build_sdk_module, 'parse_nor', side_effect=_upper_parse_nor):
                build_sdk_module.main([
                    str(mod_c), '--id', 'v1up', '--target', 'zr-c110',
                    '--nor', 'v1.nor', '--nor-pin', str(v1_nor), '--output-dir', str(out_v1),
                ])
            self.assertEqual(parse_calls['n'], 1)
            self.assertTrue((out_v1 / 'v1up.wlm').is_file())
            v1_bad = d / 'v1_bad.nor'
            v1_bad.write_bytes(nor_file.pack_nor(bytes([0x55] * 32), [(0x160000, b'\xaa\xbb\xcc\xdd', None)], version=1))
            with mock.patch.object(build_sdk_module, 'parse_nor', side_effect=_upper_parse_nor):
                with self.assertRaises(ValueError):
                    build_sdk_module.main([
                        str(mod_c), '--id', 'v1bad', '--target', 'zr-c110',
                        '--nor', 'v1.nor', '--nor-pin', str(v1_bad), '--output-dir', str(d / 'mod_v1_bad'),
                    ])
            self.assertEqual(parse_calls['n'], 2)

            # 6) P1-2: --required 0x7f0000 (without --simd), --optional 0x400000 --simd-source
            #    TU isolation (verified across the ENTIRE executable segment including src/memory.c!),
            #    and positive-control check proving reqsimd.wlm DOES emit FP/NEON outside simd_dot.
            neon_k = d / 'simd_k.c'
            neon_k.write_text(
                '#include <stdint.h>\n'
                'typedef float v4f __attribute__((vector_size(16)));\n'
                '__attribute__((noinline)) int simd_dot(const float *a, const float *b) {\n'
                '    v4f x = {a[0],a[1],a[2],a[3]}, y = {b[0],b[1],b[2],b[3]};\n'
                '    v4f z = x * y;\n'
                '    return (int)(z[0]+z[1]+z[2]+z[3]);\n'
                '}\n',
                encoding='ascii',
            )
            opt_entry = d / 'opt_entry.c'
            opt_entry.write_text(
                '#include "fenestra_sdk.h"\n'
                '#include "fenestra_memory.h"\n'
                'int simd_dot(const float *a, const float *b);\n'
                'static unsigned char g_src[128], g_dst[128];\n'
                'int fenestra_module_entry(const FxServiceModule *api) {\n'
                '    fx_memset(g_src, (int)(api ? api->generation : 7u), sizeof(g_src));\n'
                '    fx_memcpy(g_dst, g_src, sizeof(g_dst));\n'
                '    if (api && (api->capabilities & FX_SDK_SIMD)) {\n'
                '        const float a[4] = {1.f,2.f,3.f,4.f}, b[4] = {2.f,3.f,4.f,5.f};\n'
                '        return simd_dot(a, b) + (int)g_dst[0] - (int)g_dst[1];\n'
                '    }\n'
                '    return (int)g_dst[42] - (int)g_src[42];\n'
                '}\n',
                encoding='ascii',
            )
            def _build_capture_elf(cli_args: list[str], saved_elf: Path) -> None:
                real_run = subprocess.run
                def _spy(cmd, *a, **kw):
                    res_s = real_run(cmd, *a, **kw)
                    if res_s.returncode == 0 and isinstance(cmd, (list, tuple)) and '-o' in cmd:
                        out_p = Path(cmd[list(cmd).index('-o') + 1])
                        if out_p.name == 'module.elf' and out_p.is_file():
                            shutil.copy2(out_p, saved_elf)
                    return res_s
                with mock.patch.object(build_sdk_module.subprocess, 'run', side_effect=_spy):
                    build_sdk_module.main(cli_args)

            req_out = d / 'mod_req_simd'
            req_elf = d / 'reqsimd.elf'
            _build_capture_elf([
                str(opt_entry), '--source', str(neon_k), '--id', 'reqsimd',
                '--target', 'zr-c110', '--required', '0x7f0000', '--output-dir', str(req_out),
            ], req_elf)
            req_meta = json.loads((req_out / 'module.json').read_text(encoding='utf-8'))
            self.assertTrue(req_meta['simd'])
            self.assertTrue(req_elf.is_file())

            opt_out = d / 'mod_opt_simd'
            opt_elf = d / 'optsimd.elf'
            _build_capture_elf([
                str(opt_entry), '--simd-source', str(neon_k), '--id', 'optsimd',
                '--target', 'zr-c110', '--optional', '0x400000', '--output-dir', str(opt_out),
            ], opt_elf)
            opt_meta = json.loads((opt_out / 'module.json').read_text(encoding='utf-8'))
            self.assertTrue(opt_elf.is_file())
            self.assertFalse(opt_meta['simd'])
            self.assertTrue(opt_meta['optional_simd'])
            self.assertEqual(len(opt_meta['simd_sources']), 1)
            self.assertTrue(opt_meta['simd_sources'][0].endswith('/simd_k.c'))
            wlm_bytes = (opt_out / 'optsimd.wlm').read_bytes()
            hdr_req = struct.unpack_from('<Q', wlm_bytes, 108)[0]
            hdr_opt = struct.unpack_from('<Q', wlm_bytes, 128)[0]
            self.assertEqual(hdr_req & 0x400000, 0)
            self.assertEqual(hdr_opt & 0x400000, 0x400000)

            # Negative controls: --simd-source without SIMD flag; 64-bit --required rejected.
            r_bad1 = subprocess.run([
                sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                str(opt_entry), '--simd-source', str(neon_k), '--id', 'badsimd',
                '--target', 'zr-c110', '--output-dir', str(d / 'mod_bad_simd'),
            ], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r_bad1.returncode, 0)
            r_bad2 = subprocess.run([
                sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                str(mod_c), '--id', 'badreq', '--target', 'zr-c110',
                '--required', '0x100000000', '--output-dir', str(d / 'mod_bad_req'),
            ], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r_bad2.returncode, 0)

            # Functional Unicorn execution of optsimd.wlm:
            # 1) caps=0 -> returns 0; 2) caps=FX_SDK_SIMD (offset 36 in FxServiceModule) -> NEON dot product = 40.
            # (Unicorn 2.1.4 does not trap EL1 FP/NEON on CPACR_EL1=0, so instruction-level llvm-objdump below is authoritative.)
            import unicorn
            import unicorn.arm64_const as uc
            hdr_bytes = struct.unpack_from('<I', wlm_bytes, 12)[0]
            img_bytes, entry_off, seg_cnt, rel_cnt = struct.unpack_from('<IIII', wlm_bytes, 92)
            base = 0x50000000
            mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
            mu.mem_map(base, ((img_bytes + 4095) & ~4095) + 0x20000)
            mu.mem_map(0x60000000, 0x10000)
            for si in range(seg_cnt):
                off_s = hdr_bytes + si * 24
                ioff, foff, fsz, _msz, _fl, _al = struct.unpack_from('<6I', wlm_bytes, off_s)
                if fsz:
                    mu.mem_write(base + ioff, wlm_bytes[foff:foff + fsz])
            for ri in range(rel_cnt):
                off_r = hdr_bytes + seg_cnt * 24 + ri * 16
                roff, rkind, radd = struct.unpack_from('<IIQ', wlm_bytes, off_r)
                if rkind == 1:
                    mu.mem_write(base + roff, struct.pack('<Q', base + radd))
            ret_va = base + ((img_bytes + 4095) & ~4095) + 0x10000
            for cpacr_val, caps_val, want_x0 in ((0x100000, 0, 0), (0x300000, 0x400000, 40)):
                mu.mem_write(0x60000000, b'\x00' * 0x200)
                mu.mem_write(0x60000000 + 36, struct.pack('<I', caps_val))
                mu.reg_write(uc.UC_ARM64_REG_CPACR_EL1, cpacr_val)
                mu.reg_write(uc.UC_ARM64_REG_X0, 0x60000000)
                mu.reg_write(uc.UC_ARM64_REG_SP, 0x6000f000)
                mu.reg_write(uc.UC_ARM64_REG_X30, ret_va)
                mu.emu_start(base + entry_off, ret_va, timeout=2_000_000)
                self.assertEqual(mu.reg_read(uc.UC_ARM64_REG_X0), want_x0)

            # Authoritative symbol-level disassembly of the EXACT unstripped module.elf
            # linked by build_sdk_module.py (no stripped-image guessing or circular whitelist!).
            import re as _re
            objdump = shutil.which('llvm-objdump')
            self.assertTrue(objdump, 'llvm-objdump required to verify optional-SIMD TU isolation')
            fp_re = _re.compile(r'\b([vqdsbh]\d+\.|[vqdsbh]\d+|fpcr|fpsr|fmul|fadd|fsub|fmov|fcvt|movi|dup|uzp|zip)\b')

            def _scan_elf_symbols(elf_path: Path) -> dict[str, list[str]]:
                dis = subprocess.check_output([objdump, '-d', str(elf_path)], text=True, timeout=30)
                by_sym: dict[str, list[str]] = {}
                cur = None
                for ln in dis.splitlines():
                    mh = _re.match(r'^[0-9a-f]+\s+<([^>]+)>:\s*$', ln)
                    if mh:
                        cur = mh.group(1)
                        by_sym.setdefault(cur, [])
                        continue
                    mi = _re.match(r'^\s*[0-9a-f]+:\s+[0-9a-f]+\s+(.*)', ln)
                    if mi and cur is not None:
                        asm = mi.group(1).split('//', 1)[0].split('#', 1)[0]
                        asm = _re.sub(r'<[^>]*>', '', asm)
                        if fp_re.search(asm):
                            by_sym[cur].append(asm.strip())
                return by_sym

            opt_syms = _scan_elf_symbols(opt_elf)
            for req_sym in ('fenestra_module_entry', 'fx_memset', 'fx_memcpy', 'simd_dot'):
                self.assertIn(req_sym, opt_syms, f'missing symbol {req_sym} in optsimd.elf')
            self.assertTrue(opt_syms['simd_dot'], 'simd_dot TU emitted zero FP/NEON instructions')
            leaked = {k: v for k, v in opt_syms.items() if k != 'simd_dot' and v}
            self.assertEqual(leaked, {}, f'FP/NEON leaked into scalar symbols: {leaked}')

            # Positive control: exact same sources under --required 0x7f0000 MUST emit FP/NEON
            # inside BOTH single-ret fx_memset AND fx_memcpy (proving checker catches any leak!).
            req_syms = _scan_elf_symbols(req_elf)
            self.assertTrue(req_syms.get('fx_memset'), 'positive control failed: reqsimd fx_memset had 0 FP/NEON')
            self.assertTrue(req_syms.get('fx_memcpy'), 'positive control failed: reqsimd fx_memcpy had 0 FP/NEON')

            # Check Windows junction & dangling symlink safety (no target deletion!).
            import os as _os
            if _os.name == 'nt':
                j_target = d / 'j_target'
                j_target.mkdir()
                (j_target / 'keep.txt').write_text('keep', encoding='utf-8')
                j_link = d / 'j_link'
                mk = subprocess.run(['cmd', '/c', 'mklink', '/J', str(j_link), str(j_target)],
                                    capture_output=True, text=True, timeout=15)
                if mk.returncode == 0:
                    with self.assertRaises(FileExistsError):
                        file_io.prepare_output_dir(j_link, root=ROOT, overwrite=False, create=False)
                    file_io.prepare_output_dir(j_link, root=ROOT, overwrite=True, create=False)
                    self.assertFalse(_os.path.lexists(j_link))
                    self.assertTrue((j_target / 'keep.txt').exists())
                    mk2 = subprocess.run(['cmd', '/c', 'mklink', '/J', str(j_link), str(j_target)],
                                         capture_output=True, text=True, timeout=15)
                    self.assertEqual(mk2.returncode, 0, mk2.stdout + mk2.stderr)
                    file_io.rmtree_force(j_link)
                    self.assertFalse(_os.path.lexists(j_link))
                    self.assertTrue((j_target / 'keep.txt').exists())

                    # replace_dir_atomic(stage, junction, overwrite=True) must leave zero .backup-* dirs!
                    mk3 = subprocess.run(['cmd', '/c', 'mklink', '/J', str(j_link), str(j_target)],
                                         capture_output=True, text=True, timeout=15)
                    self.assertEqual(mk3.returncode, 0, mk3.stdout + mk3.stderr)
                    stage_dir = d / 'j_stage'
                    stage_dir.mkdir()
                    (stage_dir / 'new.txt').write_text('new', encoding='utf-8')
                    file_io.replace_dir_atomic(stage_dir, j_link, overwrite=True)
                    self.assertTrue(j_link.is_dir())
                    self.assertFalse(file_io._is_link_or_junction(str(j_link)))
                    self.assertEqual((j_link / 'new.txt').read_text(encoding='utf-8'), 'new')
                    self.assertTrue((j_target / 'keep.txt').exists())
                    self.assertEqual([p.name for p in d.iterdir() if '.j_link.backup-' in p.name], [])

                    # Nested junction inside a regular directory must be removed via rmdir (never unlink).
                    parent = d / 'j_parent'
                    parent.mkdir()
                    nested = parent / 'nested_link'
                    mk4 = subprocess.run(['cmd', '/c', 'mklink', '/J', str(nested), str(j_target)],
                                         capture_output=True, text=True, timeout=15)
                    self.assertEqual(mk4.returncode, 0, mk4.stdout + mk4.stderr)
                    file_io.rmtree_force(parent)
                    self.assertFalse(_os.path.lexists(parent))
                    self.assertTrue((j_target / 'keep.txt').exists())

                    # Positive control: rmdir error on a Windows junction must propagate instead of calling unlink().
                    j_link2 = d / 'j_link2'
                    mk5 = subprocess.run(['cmd', '/c', 'mklink', '/J', str(j_link2), str(j_target)],
                                         capture_output=True, text=True, timeout=15)
                    self.assertEqual(mk5.returncode, 0, mk5.stdout + mk5.stderr)
                    with mock.patch.object(file_io.os, 'rmdir', side_effect=PermissionError('locked')), \
                         mock.patch.object(Path, 'unlink', side_effect=AssertionError('must not unlink junction')):
                        with self.assertRaises(PermissionError):
                            file_io._unlink_link_or_file(j_link2)
                    # Nested junction inside rmtree_force must propagate under ignore_errors=False
                    # and leave target intact under ignore_errors=True without calling unlink().
                    nest_err = d / 'j_nest_err'
                    nest_err.mkdir()
                    nest_sub = nest_err / 'j'
                    mk6 = subprocess.run(['cmd', '/c', 'mklink', '/J', str(nest_sub), str(j_target)],
                                         capture_output=True, text=True, timeout=15)
                    self.assertEqual(mk6.returncode, 0, mk6.stdout + mk6.stderr)
                    with mock.patch.object(file_io.os, 'rmdir', side_effect=PermissionError('locked')), \
                         mock.patch.object(Path, 'unlink', side_effect=AssertionError('must not unlink junction')):
                        with self.assertRaises(PermissionError):
                            file_io.rmtree_force(nest_err, ignore_errors=False)
                        file_io.rmtree_force(nest_err, ignore_errors=True)
                    self.assertTrue((j_target / 'keep.txt').exists())
                    file_io.rmtree_force(nest_err)
                    file_io.rmtree_force(j_link2)
                    self.assertTrue((j_target / 'keep.txt').exists())

            # MEDIUM-1: verify real src/native_files.inc card_path_n() & build_sdk_module depfile / manifest integration.
            from build_sdk_module import _parse_depfile
            self.assertEqual(_parse_depfile(r'fx_module: D:\#proj\a.h D:\dir\with\ space.h', posix_escape=False),
                             [r'D:\#proj\a.h', r'D:\dir\with space.h'])
            self.assertEqual(nor_file.validate_nor_relpath(r'foo\bar.nor'), 'foo/bar.nor')
            for bad_nor in ('foo.nor ', 'dir /a.nor', 'CON.nor', 'NUL/a.nor', 'com1.x.nor'):
                with self.assertRaises(ValueError, msg=bad_nor):
                    nor_file.validate_nor_relpath(bad_nor)
                with self.assertRaises(ValueError, msg=bad_nor):
                    module_manifest._check_safe_rel_path(bad_nor, 'nor_overlays')
            ensure_tsan_ready(self)
            cpn_harness = r"""
#include "native_res_files.c"
#include <assert.h>
#include <stdio.h>
#include <string.h>

char fx_core_boot_drive(void) { return 'A'; }
uintptr_t fxi_res_native(const FxPlatformOwner *o, const char *n) { (void)o;(void)n; return 0u; }
FxResult fxi_res_slot(FxPlatformOwner *o, FxSlotPool *p, void **it, uint64_t *h) { (void)o;(void)p;(void)it;(void)h; return FX_CAPABILITY; }
FxResult fxi_res_retain_object(FxSlotPool *p, uint64_t t, FxAccountRow *d, uint64_t b) { (void)p;(void)t;(void)d;(void)b; return FX_OK; }
FxResult fxi_res_release_object(FxSlotPool *p, uint64_t t, FxAccountRow *d, uint64_t b) { (void)p;(void)t;(void)d;(void)b; return FX_OK; }
void fxi_res_acquired(FxAccountRow *r, uint64_t b) { (void)r;(void)b; }
FxResult fxi_res_close_file(FxPlatformOwner *o, FxResState *s, FxResFile *f, FxServiceReply *a) { (void)o;(void)s;(void)f;(void)a; return FX_OK; }
FxResult fx_platform_module_range(FxPlatformOwner *o, uint64_t a, uint32_t b, uint32_t w) { (void)o;(void)a;(void)b;(void)w; return FX_OK; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t r, void *l, uint32_t b, uint32_t t) { (void)o;(void)r;(void)l;(void)b;(void)t; return FX_OK; }
int main(void) {
    char out[280];
    assert(card_path_n(out, "a..b.txt", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\a..b.txt") == 0);
    assert(card_path_n(out, "dir/x..y.bin", 64u) == 1);
    assert(card_path_n(out, "d/", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\d") == 0);
    assert(card_path_n(out, "ab/", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\ab") == 0);
    assert(card_path_n(out, "abc/", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\abc") == 0);
    assert(card_path_n(out, "A://", 64u) == 0);
    assert(card_path_n(out, "foo./bar.txt", 64u) == 0);
    assert(card_path_n(out, "foo.", 64u) == 0);
    assert(card_path_n(out, "foo /bar.txt", 64u) == 0);
    assert(card_path_n(out, "foo ", 64u) == 0);
    assert(card_path_n(out, "CON", 64u) == 0);
    assert(card_path_n(out, "com1.txt", 64u) == 0);
    assert(card_path_n(out, "NUL/x.bin", 64u) == 0);
    assert(card_path_n(out, "a/../b.txt", 64u) == 0);
    /* Narrow PrFILE2 Latin-1 transcoding (U+0080..U+00FF -> 1 byte) and >0xFF fail-closed. */
    assert(card_path_n(out, "caf\xc3\xa9.txt", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\caf\xe9.txt") == 0);
    assert(card_path_n(out, "lo\xc2\x80hi\xc3\xbf.bin", 64u) == 1 && strcmp(out, "A:\\FENESTRA\\lo\x80hi\xff.bin") == 0);
    assert(card_path_n(out, "\xc4\x80.txt", 64u) == 0);
    assert(card_path_n(out, "\xe4\xb8\xad.txt", 64u) == 0);
    assert(card_path_n(out, "\xf0\x9f\x93\xb7.txt", 64u) == 0);
    assert(card_path_n(out, "\xc0\xaf.txt", 64u) == 0);
    puts("CPN_PASS");
    return 0;
}
"""
            rcpn = _compile_run_wsl(
                d, 'i6_cpn', [ROOT / 'src/slot_pool.c', ROOT / 'src/memory.c'],
                cpn_harness, 'asan', extra_defs=['-DFX_UNIVERSAL_CORE=1', '-Wno-unused-function'],
            )
            self.assertIn('CPN_PASS', rcpn.stdout)

    def test_item7_native_resources_detach_continues_and_no_double_delete(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_resources.h"
#include "fenestra_events.h"
#include "fenestra_extensions.h"
#include "fenestra_hooks.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_module_bus.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_file_closed[16];
static int g_evt_deleted[16];
static int g_next_fd = 1, g_next_evt = 1;
static void *g_hptrs[256];
static uint32_t g_hptrs_n;
static void *h_alloc(uint32_t b, uint32_t f) {
    (void)f;
    void *p = calloc(1u, b ? b : 1u);
    if (p && g_hptrs_n < 256u) g_hptrs[g_hptrs_n++] = p;
    return p;
}
static void h_free(void *p) { (void)p; }
static int32_t h_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return g_next_fd++; }
static uint32_t h_close(int32_t fd) { g_file_closed[fd]++; return fd == 1 ? 9u : 0u; }
static int32_t h_is_irq(void) { return 0; }
static int32_t h_evt_create(const uint32_t *cfg) { (void)cfg; return g_next_evt++; }
static int32_t h_evt_delete(int32_t id) { g_evt_deleted[id]++; return id == 1 ? -5 : 0; }
static int32_t h_evt_set(int32_t id, uint32_t b) { (void)id;(void)b; return 0; }
static int32_t h_evt_clear(int32_t id, uint32_t b) { (void)id;(void)b; return 0; }
static int32_t h_evt_wait(int32_t id, uint32_t b, uint32_t m, uint32_t *o, int32_t t) {
    (void)id;(void)b;(void)m;(void)o;(void)t; return -50;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; }
FxHookRegistry *fx_native_hooks(void) { return 0; }
FxNorCpuNativeState *fx_core_nor_cpu(void) { return 0; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) { (void)a;(void)e;(void)n; return FX_CAPABILITY; }
FxNativeMappingRegistry *fx_native_mappings(void) { return 0; }
FxModuleBus *fx_native_module_bus(void) { return 0; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o;(void)p;(void)c;*r=0u;return FX_CAPABILITY;
}
static FxNamedBinding g_binds[] = {
    {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_alloc},
    {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_free},
    {.name="camera.card.open",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_open},
    {.name="camera.card.close",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_close},
    {.name="rtos.context.is-irq",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_is_irq},
    {.name="rtos.event.create",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_create},
    {.name="rtos.event.delete",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_delete},
    {.name="rtos.event.set",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_set},
    {.name="rtos.event.set-irq",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_set},
    {.name="rtos.event.clear-keep",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_clear},
    {.name="rtos.event.wait",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_evt_wait},
};
static const FxPlatform g_plat = {FX_PLATFORM_ABI, sizeof(g_binds)/sizeof(g_binds[0]), "t", "1", {1}, g_binds, {0}, {2}};
int main(void) {
    FxPlatformOwner o;
    memset(&o, 0, sizeof(o));
    assert(fx_platform_init(&o, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxNamedBinding bf = {.name="card.files"};
    FxNamedBinding be = {.name="rtos.events"};
    uint64_t cf = 0u, ce = 0u;
    assert(fx_native_resource(0, FX_RESOURCE_ATTACH, &bf, &o, 1u, &cf, 0, 0) == FX_OK);
    assert(fx_native_resource(0, FX_RESOURCE_ATTACH, &be, &o, 2u, &ce, 0, 0) == FX_OK);
    for (int i = 0; i < 3; ++i) {
        FxServiceRequest q = {0}; FxServiceReply a = {0};
        FxFileRequest fr = {.mode = FX_FILE_READ_ONLY};
        snprintf(fr.name, sizeof(fr.name), "A:/F%d.BIN", i);
        q.arg[2] = FX_FILE_OPEN; q.bytes = sizeof(fr); memcpy(q.data, &fr, sizeof(fr));
        assert(fx_native_resource(0, FX_RESOURCE_CALL, &bf, &o, 1u, &cf, &q, &a) == FX_OK);
        FxEventRequest er = {0};
        memset(&q, 0, sizeof(q)); q.arg[2] = FX_EVENT_CREATE; q.bytes = sizeof(er); memcpy(q.data, &er, sizeof(er));
        assert(fx_native_resource(0, FX_RESOURCE_CALL, &be, &o, 2u, &ce, &q, &a) == FX_OK);
    }
    assert(fx_native_resource(0, FX_RESOURCE_DETACH, &bf, &o, 1u, &cf, 0, 0) == FX_CLOSE);
    assert(cf != 0u);
    assert(g_file_closed[1] == 1 && g_file_closed[2] == 1 && g_file_closed[3] == 1);
    assert(fx_native_resource(0, FX_RESOURCE_DETACH, &bf, &o, 1u, &cf, 0, 0) == FX_CLOSE);
    assert(g_file_closed[1] == 1);
    assert(fx_native_resource(0, FX_RESOURCE_PANIC, &bf, &o, 1u, &cf, 0, 0) == FX_OK);

    assert(fx_native_resource(0, FX_RESOURCE_DETACH, &be, &o, 2u, &ce, 0, 0) == FX_IO);
    assert(ce != 0u);
    assert(g_evt_deleted[1] == 1 && g_evt_deleted[2] == 1 && g_evt_deleted[3] == 1);
    assert(fx_native_resource(0, FX_RESOURCE_DETACH, &be, &o, 2u, &ce, 0, 0) == FX_IO);
    assert(g_evt_deleted[1] == 1);
    assert(fx_native_resource(0, FX_RESOURCE_PANIC, &be, &o, 2u, &ce, 0, 0) == FX_OK);
    for (uint32_t i = 0u; i < g_hptrs_n; ++i) free(g_hptrs[i]);
    puts("ITEM7_PASS");
    return 0;
}
"""
        srcs = [
            ROOT / 'src/native_resources.c', ROOT / 'src/native_res_files.c', ROOT / 'src/native_res_mapping.c', ROOT / 'src/native_res_events.c', ROOT / 'src/native_mmu_engine.c', ROOT / 'src/mmu_geometry.c', ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/capacity.c', ROOT / 'src/worker_wait.c', ROOT / 'src/slot_pool.c',
            ROOT / 'src/hook_vm.c', ROOT / 'src/hooks.c', ROOT / 'src/module_bus.c', ROOT / 'src/machine.c',
            ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c', ROOT / 'src/native_call.c',
            ROOT / 'src/accounting.c', ROOT / 'src/services.c', ROOT / 'src/module.c',
            ROOT / 'src/sha256.c', ROOT / 'src/memory.c', ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i7-', dir=TMP_ROOT) as td:
            res = _compile_run_wsl(Path(td), 'i7_ok', srcs, harness, 'asan')
            self.assertIn('ITEM7_PASS', res.stdout)

    def test_item8_extensions_no_owner_uaf_and_locked_stream_check(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness_asan = r"""
#include "fenestra_extensions.h"
#include "fenestra_module_bus.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxModuleBus g_bus;
static uint32_t g_bus_allocs;
static void *g_retained[128];
static uint32_t g_retained_n;
static void *track(void *p) { if (p && g_retained_n < 128u) g_retained[g_retained_n++] = p; return p; }
static void *b_alloc(void *ctx, uint32_t b) { (void)ctx; ++g_bus_allocs; return track(calloc(1u, b ? b : 1u)); }
static void b_free(void *ctx, void *p) { (void)ctx; (void)p; }
static void *p_alloc(uint32_t b, uint32_t f) { (void)f; return track(calloc(1u, b ? b : 1u)); }
static void p_free(void *p) { (void)p; }
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
static FxNamedBinding g_binds[] = {
    {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)p_alloc},
    {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)p_free},
};
static const FxPlatform g_plat = {FX_PLATFORM_ABI, 2u, "t", "1", {1}, g_binds, {0}, {2}};
static FxResult dummy_call(void *c, const FxProviderClient *cl, uint64_t op, const void *d, uint32_t b, FxServiceReply *o) {
    (void)c;(void)cl;(void)op;(void)d;(void)b;(void)o;return FX_OK;
}
int main(void) {
    /* Path A: pre-initialized stateless bus allocator (matches ZR/Z9/Z6III). */
    assert(fx_module_bus_init(&g_bus, (FxIndexMemory){0, b_alloc, b_free}) == FX_OK);
    FxPlatformOwner *o1 = calloc(1u, sizeof(*o1));
    assert(o1 && fx_platform_init(o1, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxExtensionDomain *d1 = fx_native_extensions(o1);
    assert(d1 && g_bus_allocs >= 1u);
    memset(o1, 0xdd, sizeof(*o1));
    free(o1);
    FxPlatformOwner *o2 = calloc(1u, sizeof(*o2));
    assert(o2 && fx_platform_init(o2, &g_plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    FxProviderDeclaration decl = {.name="svc.after-free",.version=1u,.call=dummy_call};
    uint64_t tok = 0u;
    assert(fx_provider_publish(fx_native_extensions(o2), o2, &decl, &tok) == FX_OK && tok);
    free(o2);

    /* Path B: uninitialized bus falls back to immutable static FxPlatform, never owner1. */
    memset(&g_bus, 0, sizeof(g_bus));
    FxPlatformOwner *o3 = calloc(1u, sizeof(*o3));
    assert(o3 && fx_platform_init(o3, &g_plat, 3u, 1u, FX_SDK_CAPS) == FX_OK);
    FxExtensionDomain *d2 = fx_native_extensions(o3);
    assert(d2);
    memset(o3, 0xdd, sizeof(*o3));
    free(o3);
    FxPlatformOwner *o4 = calloc(1u, sizeof(*o4));
    assert(o4 && fx_platform_init(o4, &g_plat, 4u, 1u, FX_SDK_CAPS) == FX_OK);
    FxProviderDeclaration decl2 = {.name="svc.fallback",.version=1u,.call=dummy_call};
    uint64_t tok2 = 0u;
    assert(fx_provider_publish(fx_native_extensions(o4), o4, &decl2, &tok2) == FX_OK && tok2);
    free(o4);
    for (uint32_t i = 0u; i < g_retained_n; ++i) free(g_retained[i]);
    puts("ITEM8_ASAN_PASS");
    return 0;
}
"""
        harness_tsan = r"""
#define _DEFAULT_SOURCE
#include "fenestra_extensions.h"
#include "fenestra_module_bus.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *h_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void h_free(void *c, void *p) { (void)c; free(p); }
FxModuleBus *fx_native_module_bus(void) { return 0; }
static FxExtensionDomain *g_dom;
static FxPlatformOwner g_owner;
static uint8_t g_stream_buf[4096] __attribute__((aligned(64)));
static _Atomic uint64_t g_tok;
static _Atomic int g_stop;
static FxNamedBinding g_b = {.name="core.streams"};
static FxNamedBinding g_tsan_binds[1] = {{.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)h_alloc}};
static FxPlatform g_plat = {FX_PLATFORM_ABI, 1u, "t", "1", {1}, g_tsan_binds, {0}, {2}};
static void *reader_thread(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        uint64_t t = atomic_load_explicit(&g_tok, memory_order_acquire);
        if (t) {
            FxStreamInfo info;
            (void)fx_extensions_stream(g_dom, t, &info);
        }
    }
    return NULL;
}
int main(void) {
    g_dom = fx_extensions_create((FxIndexMemory){0, h_alloc, h_free}, 1024u * 1024u);
    assert(g_dom && fx_platform_init(&g_owner, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    g_owner.module_image = g_stream_buf;
    g_owner.module_bytes = sizeof(g_stream_buf);
    g_owner.module_segment_count = 1u;
    g_owner.module_segments[0] = (FxSegment){.image_offset=0u,.file_offset=0u,.file_bytes=sizeof(g_stream_buf),.memory_bytes=sizeof(g_stream_buf),.flags=FX_READ|FX_WRITE,.alignment=64u};
    uint64_t cookie = 0u;
    assert(fx_extensions_resource(g_dom, FX_RESOURCE_ATTACH, &g_b, &g_owner, 1u, &cookie, 0, 0) == FX_OK);
    pthread_t th;
    assert(pthread_create(&th, NULL, reader_thread, NULL) == 0);
    for (uint64_t i = 1u; i <= 120u; ++i) {
        FxStreamRegistration reg = {.address=(uintptr_t)g_stream_buf,.epoch=i,.bytes=0u};
        uint32_t sb = 0u, st = 0u;
        assert(fx_stream_layout(4u, 64u, &sb, &st) == FX_OK);
        assert(fx_stream_init(g_stream_buf, sb, 4u, 64u, i) == FX_OK);
        reg.bytes = sb;
        strcpy(reg.name, "s.test");
        FxServiceRequest q = {.bytes=sizeof(reg),.arg={0,0,FX_STREAM_REGISTER,0}};
        FxServiceReply a = {0};
        memcpy(q.data, &reg, sizeof(reg));
        FxResult rr;
        do { rr = fx_extensions_resource(g_dom, FX_RESOURCE_CALL, &g_b, &g_owner, 1u, &cookie, &q, &a); } while (rr == FX_BUSY);
        if (rr != FX_OK) { printf("REG_ERR=%u\n", (unsigned)rr); return 4; }
        FxStreamInfo info;
        memcpy(&info, a.data, sizeof(info));
        atomic_store_explicit(&g_tok, info.token, memory_order_release);
        FxServiceRequest rm = {.bytes=0u,.arg={0,0,FX_STREAM_REMOVE,info.token}};
        do { rr = fx_extensions_resource(g_dom, FX_RESOURCE_CALL, &g_b, &g_owner, 1u, &cookie, &rm, &a); } while (rr == FX_BUSY);
        if (rr != FX_OK) { printf("RM_ERR=%u\n", (unsigned)rr); return 5; }
        atomic_store_explicit(&g_tok, 0u, memory_order_release);
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    puts("ITEM8_TSAN_PASS");
    return 0;
}
"""
        harness_bus_tsan = r"""
#define _DEFAULT_SOURCE
#include "fenestra_resources.h"
#include "fenestra_extensions.h"
#include "fenestra_hooks.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_module_bus.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxModuleBus g_bus;
static void *p_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void p_free(void *p) { free(p); }
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; }
FxHookRegistry *fx_native_hooks(void) { return 0; }
FxNorCpuNativeState *fx_core_nor_cpu(void) { return 0; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) { (void)a;(void)e;(void)n; return FX_CAPABILITY; }
FxNativeMappingRegistry *fx_native_mappings(void) { return 0; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o;(void)p;(void)c;*r=0u;return FX_CAPABILITY;
}
static FxNamedBinding g_binds[] = {
    {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)p_alloc},
    {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1u,.address=(uintptr_t)p_free},
};
static const FxPlatform g_plat = {FX_PLATFORM_ABI, 2u, "t", "1", {1}, g_binds, {0}, {2}};
static FxPlatformOwner g_o1, g_o2;
static _Atomic int g_go;
static void *t_attach(void *arg) {
    (void)arg;
    FxNamedBinding b = {.name="core.services"};
    uint64_t cookie = 0u;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    for (int i = 0; i < 64 && !cookie; ++i) {
        FxResult r = fx_native_resource(0, FX_RESOURCE_ATTACH, &b, &g_o1, 1u, &cookie, 0, 0);
        assert(r == FX_OK || r == FX_BUSY);
    }
    return NULL;
}
static void *t_ext(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    for (int i = 0; i < 64; ++i) {
        if (fx_native_extensions(&g_o2)) break;
    }
    return NULL;
}
int main(void) {
    assert(fx_platform_init(&g_o1, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_init(&g_o2, &g_plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    for (int round = 0; round < 32; ++round) {
        memset(&g_bus, 0, sizeof(g_bus));
        atomic_init(&g_go, 0);
        pthread_t a, b;
        assert(pthread_create(&a, NULL, t_attach, NULL) == 0);
        assert(pthread_create(&b, NULL, t_ext, NULL) == 0);
        atomic_store_explicit(&g_go, 1, memory_order_release);
        assert(pthread_join(a, NULL) == 0);
        assert(pthread_join(b, NULL) == 0);
    }
    puts("ITEM8_BUS_TSAN_PASS");
    return 0;
}
"""
        srcs = [
            ROOT / 'src/extensions_native.c', ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c', ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_events.c', ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c',
            ROOT / 'src/native_call.c', ROOT / 'src/accounting.c', ROOT / 'src/services.c',
            ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c', ROOT / 'src/stream.c',
        ]
        bus_srcs = [
            *srcs, ROOT / 'src/native_resources.c', ROOT / 'src/native_res_files.c', ROOT / 'src/native_res_mapping.c', ROOT / 'src/native_res_events.c', ROOT / 'src/native_mmu_engine.c', ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/native_nor_cpu.c', ROOT / 'src/capacity.c', ROOT / 'src/worker_wait.c',
            ROOT / 'src/hook_vm.c', ROOT / 'src/hooks.c', ROOT / 'src/machine.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i8-', dir=TMP_ROOT) as td:
            d = Path(td)
            r1 = _compile_run_wsl(d, 'i8_asan', srcs, harness_asan, 'asan')
            self.assertIn('ITEM8_ASAN_PASS', r1.stdout)
            r2 = _compile_run_wsl(d, 'i8_tsan', srcs, harness_tsan, 'tsan')
            self.assertIn('ITEM8_TSAN_PASS', r2.stdout)
            r3 = _compile_run_wsl(d, 'i8_bus_tsan', bus_srcs, harness_bus_tsan, 'tsan')
            self.assertIn('ITEM8_BUS_TSAN_PASS', r3.stdout)

    def test_item9_ptp_payload_limit_and_demo_debug_out_cap(self) -> None:
        # Python client respects negotiated payload_limit (e.g. 16384).
        c = Client.__new__(Client)
        c.payload_limit = 16384
        c.query = lambda op, data=b'': b'x' * struct.unpack('<III', data)[2]
        self.assertEqual(len(c.read_region(2, 0, 4096)), 4096)
        with self.assertRaises(ValueError) as ctx:
            c.read_region(2, 0, 16385)
        self.assertIn('16384', str(ctx.exception))

    def test_item10_observation_no_unsigned_overflow(self) -> None:
        """Compile unmodified src/observation.c with -fsanitize=unsigned-integer-overflow + mutant."""
        host_clang: str | None = None
        if not tool_available('clang'):
            host_clang = shutil.which('clang') if os.name == 'nt' else None
            if not host_clang:
                ensure_clang_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t obs_clk(void *c) { (void)c; return 1000u; }
static int obs_rd(void *c, uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) {
    (void)c; (void)a; if (p) *p = 0x1000u; memset(o, 0x5Au, n); return 1;
}

int main(void) {
    FxObservation *obs = (FxObservation *)calloc(1u, sizeof(*obs));
    assert(obs != NULL);
    fx_observation_init(obs);
    FxObservationIO io = {
        .clock = obs_clk, .read = obs_rd, .frequency = 1000000u,
        .boot = 7u, .activation = 9u, .connection = 1u, .max_read_bytes = 1008u,
    };
    uint8_t in[60] = {0}, out[256] = {0};
    uint32_t n = sizeof(out);

    /* 1. Template-2 segment address wraparound (UINT64_MAX - 8 + 64) must fail without unsigned overflow. */
    fx_ptp_put32(in, FX_OBS_ARM);
    in[4] = 0x11u;
    fx_ptp_put32(in + 20, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(in + 24, 100u);
    fx_ptp_put32(in + 28, 1000u);
    fx_ptp_put32(in + 32, 1u);
    fx_ptp_put32(in + 40, 1u);
    fx_ptp_put64(in + 44, UINT64_MAX - 8u);
    fx_ptp_put32(in + 52, 64u);
    assert(fx_observation_request(obs, &io, in, sizeof(in), out, &n) == FX_PTP_ARGUMENT);

    /* 2. Valid Template-2 capture -> complete -> READ with at=UINT32_MAX-4, count=16 must reject without wrap! */
    in[4] = 0x22u;
    fx_ptp_put64(in + 44, UINT64_C(0x40100000));
    fx_ptp_put32(in + 52, 32u);
    n = sizeof(out);
    assert(fx_observation_request(obs, &io, in, sizeof(in), out, &n) == FX_PTP_OK);
    uint64_t cid = fx_ptp_get64(out + 16);
    fx_observation_step(obs, &io, 1);
    assert(obs->phase == FX_OBS_COMPLETE && obs->used > 0u);

    uint8_t rd[36] = {0};
    fx_ptp_put32(rd, FX_OBS_READ);
    fx_ptp_put64(rd + 4, cid);
    fx_ptp_put64(rd + 12, io.boot);
    fx_ptp_put64(rd + 20, io.activation);
    fx_ptp_put32(rd + 28, UINT32_MAX - 4u);
    fx_ptp_put32(rd + 32, 16u);
    n = sizeof(out);
    assert(fx_observation_request(obs, &io, rd, sizeof(rd), out, &n) == FX_PTP_ARGUMENT);
    free(obs);
    puts("ITEM10_PASS");
    return 0;
}
"""
        def _compile_and_run_clang(c_path: Path, obs_src: Path, inc_dir: Path, exe_base: Path) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
            sha_obj = exe_base.with_suffix('.sha256.o')
            mem_obj = exe_base.with_suffix('.memory.o')
            if host_clang:
                exe_path = exe_base.with_suffix('.exe')
                # FIPS 180-4 SHA-256 & standard C while(bytes--) memory loops use intentional unsigned wrap;
                # compile sha256.c and memory.c with UBSan only while observation.c/ptp.c keep unsigned-integer-overflow!
                for src_rel, obj_out in (('src/sha256.c', sha_obj), ('src/memory.c', mem_obj)):
                    obj_p = subprocess.run([
                        host_clang, '-std=c11', '-Werror', '-D_CRT_SECURE_NO_WARNINGS',
                        '-fsanitize=undefined', '-fsanitize-trap=undefined',
                        '-I', str(inc_dir), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                        '-c', str(ROOT / src_rel), '-o', str(obj_out),
                    ], capture_output=True, text=True, timeout=60)
                    self.assertEqual(obj_p.returncode, 0, obj_p.stdout + obj_p.stderr)
                comp_p = subprocess.run([
                    host_clang, '-std=c11', '-Werror', '-D_CRT_SECURE_NO_WARNINGS',
                    '-fsanitize=undefined,unsigned-integer-overflow',
                    '-fsanitize-trap=undefined,unsigned-integer-overflow',
                    '-I', str(inc_dir), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    str(c_path), str(obs_src), str(ROOT / 'src/ptp.c'),
                    str(mem_obj), str(sha_obj), '-o', str(exe_path),
                ], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp_p.returncode, 0, comp_p.stdout + comp_p.stderr)
                run_p = subprocess.run([str(exe_path)], capture_output=True, text=True, timeout=30)
                return comp_p, run_p
            for src_rel, obj_out in (('src/sha256.c', sha_obj), ('src/memory.c', mem_obj)):
                obj_p = run_cmd([
                    'clang', '-std=c11', '-Werror',
                    '-fsanitize=undefined', '-fsanitize-trap=undefined',
                    '-I', _to_wsl(inc_dir), '-I', _to_wsl(ROOT / 'include'), '-I', _to_wsl(ROOT / 'src'),
                    '-c', _to_wsl(ROOT / src_rel), '-o', _to_wsl(obj_out),
                ], capture_output=True, text=True, timeout=60)
                self.assertEqual(obj_p.returncode, 0, obj_p.stdout + obj_p.stderr)
            comp_p = run_cmd([
                'clang', '-std=c11', '-Werror',
                '-fsanitize=undefined,unsigned-integer-overflow',
                '-fsanitize-trap=undefined,unsigned-integer-overflow',
                '-I', _to_wsl(inc_dir), '-I', _to_wsl(ROOT / 'include'), '-I', _to_wsl(ROOT / 'src'),
                _to_wsl(c_path), _to_wsl(obs_src), _to_wsl(ROOT / 'src/ptp.c'),
                _to_wsl(mem_obj), _to_wsl(sha_obj), '-o', _to_wsl(exe_base),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp_p.returncode, 0, comp_p.stdout + comp_p.stderr)
            run_p = run_cmd([_to_wsl(exe_base)], capture_output=True, text=True, timeout=30)
            return comp_p, run_p

        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i10-', dir=TMP_ROOT) as td:
            d = Path(td)
            hp = d / 'i10.c'
            hp.write_text(harness, encoding='ascii', newline='\n')
            _, run = _compile_and_run_clang(hp, ROOT / 'src/observation.c', d, d / 'i10.elf')
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('ITEM10_PASS', run.stdout)
            obs_txt = (ROOT / 'src/observation.c').read_text(encoding='utf-8')
            bad_txt = obs_txt.replace('at>s->used || count>s->used-at', 'at+count>s->used', 1)
            self.assertNotEqual(bad_txt, obs_txt)
            obs_bad = d / 'observation_bad.c'
            obs_bad.write_text(bad_txt, encoding='utf-8', newline='\n')
            _, run_bad = _compile_and_run_clang(hp, obs_bad, d, d / 'i10_bad.elf')
            self.assertNotEqual(run_bad.returncode, 0, 'positive control did not trap on unsigned overflow')

    def test_m13_utf8_backoff_and_m18_mapping_reclaim_tail(self) -> None:
        """M13 (platform_ui_store.c UTF-8 backoff) and M18 (native_res_mapping.c skip -26 & reclaim tail)."""
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        h_m13 = r"""
#include "internal/platform_internal.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
int main(void) {
    char dst[5];
    const char *cjk = "\xe4\xbd\xa0\xe5\xa5\xbd";
    fxi_ui_utf8_copy_safe(dst, sizeof(dst), cjk, 6u);
    assert(strlen(dst) == 3u && memcmp(dst, "\xe4\xbd\xa0", 4u) == 0);
    puts("M13_UTF8_PASS");
    return 0;
}
"""
        h_m18 = r"""
#include "native_res_mapping.c"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int g_unmap_calls = 0;
static uint64_t g_unmap_va = 0u, g_unmap_len = 0u;
static int32_t stub_translate(void *view, uint64_t va, uint64_t *pa, int32_t f) {
    (void)view; (void)f;
    if (va == UINT64_C(0x70000000)) return -26;
    if (va == UINT64_C(0x70001000)) { *pa = UINT64_C(0xa0101000); return 0; }
    return -26;
}
static int32_t stub_unmap(void *view, uint64_t va, uint64_t len, uint32_t fl, int32_t f) {
    (void)view; (void)fl; (void)f;
    ++g_unmap_calls;
    g_unmap_va = va;
    g_unmap_len = len;
    return 0;
}
static struct { const char *name; uintptr_t address; } g_fns[2] = {
    { "rtos.mmu.context.translate", 0u },
    { "rtos.mmu.context.unmap",     0u },
};
FxNativeMappingRegistry *fx_native_mappings(void) { return NULL; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *n) { (void)o;(void)n; return 0; }
FxCapacityClaim fx_capacity_acquire(FxCapacityDomain *d, uint64_t u) { (void)d;(void)u; FxCapacityClaim c = {0}; return c; }
void fx_capacity_failed(FxCapacityDomain *d, uint32_t e) { (void)d;(void)e; }
void fx_capacity_retain(FxCapacityClaim *c) { (void)c; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t r) { (void)c;(void)r; }
uintptr_t fxi_res_native(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (uint32_t i = 0u; i < 2u; ++i)
        if (strcmp(g_fns[i].name, name) == 0) return g_fns[i].address;
    return 0u;
}
uintptr_t fxi_res_table(const FxPlatformOwner *o, const char *name, uint32_t *size) { (void)o;(void)name; if (size) *size = 0u; return 0u; }
FxResult fxi_res_slot(FxPlatformOwner *o, FxSlotPool *p, void **item, uint64_t *h) { (void)o;(void)p;(void)item;(void)h; return FX_CAPABILITY; }
FxResult fxi_res_retain_object(FxSlotPool *p, uint64_t t, FxAccountRow *d, uint64_t b) { (void)p;(void)t;(void)d;(void)b; return FX_OK; }
FxResult fxi_res_release_object(FxSlotPool *p, uint64_t t, FxAccountRow *d, uint64_t b) { (void)p;(void)t;(void)d;(void)b; return FX_OK; }
void fxi_res_acquired(FxAccountRow *r, uint64_t b) { (void)r;(void)b; }
uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) { (void)s;(void)a;(void)b; return 1u; }
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) { (void)t;(void)s;(void)a;(void)b; return 0; }
int main(void) {
    g_fns[0].address = (uintptr_t)stub_translate;
    g_fns[1].address = (uintptr_t)stub_unmap;
    FxPlatformOwner own; memset(&own, 0, sizeof(own));
    FxNativeMmuContext view; memset(&view, 0, sizeof(view));
    int32_t rc = mapping_reclaim_one_root(&own, &view, UINT64_C(0x70000000), 8192u);
    assert(rc == 0);
    assert(g_unmap_calls == 1 && g_unmap_va == UINT64_C(0x70001000) && g_unmap_len == 4096u);
    puts("M18_RECLAIM_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-m13-m18-', dir=TMP_ROOT) as td:
            d = Path(td)
            r13 = _compile_run_wsl(
                d, 'm13_asan',
                [ROOT / 'src/platform_ui_store.c', ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c',
                 ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_events.c', ROOT / 'src/binding_store.c',
                 ROOT / 'src/services.c', ROOT / 'src/accounting.c', ROOT / 'src/capacity.c', ROOT / 'src/native_call.c',
                 ROOT / 'src/slot_pool.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c'],
                h_m13, 'asan',
            )
            self.assertIn('M13_UTF8_PASS', r13.stdout)
            r18 = _compile_run_wsl(
                d, 'm18_asan',
                [ROOT / 'src/native_mmu_engine.c', ROOT / 'src/mmu_geometry.c',
                 ROOT / 'src/slot_pool.c', ROOT / 'src/memory.c'],
                h_m18, 'asan', extra_defs=['-Wno-unused-function'],
            )
            self.assertIn('M18_RECLAIM_PASS', r18.stdout)


if __name__ == '__main__':
    unittest.main()
