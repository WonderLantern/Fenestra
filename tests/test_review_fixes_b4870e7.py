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
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub,
    0, 0, 0, 0, 0,
};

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
        harness = r"""
#include "fenestra_c110_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int g_close_calls[8];
static int g_close_fail_fd = -1;
static int32_t stub_open(const char *p, uint32_t f, uint32_t a) {
    (void)p; (void)f; (void)a;
    return (int32_t)UINT32_C(0x80000010);
}
static uint32_t stub_read(int32_t fd, void *buf, uint32_t n, uint32_t *done) {
    (void)fd; (void)buf; (void)n; *done = 0u; return 0u;
}
static uint32_t stub_close(int32_t fd) {
    if (fd >= 0 && fd < 8) g_close_calls[fd]++;
    return fd == g_close_fail_fd ? 7u : 0u;
}
static uint32_t stub_write(int32_t fd, const void *buf, uint32_t n, uint32_t *done, void *ctx) {
    (void)fd; (void)buf; (void)n; (void)ctx; *done = 0u; return 0u;
}
static uint32_t stub_dir_open(const char *p, int32_t *fd) { (void)p; *fd = -1; return 1u; }
static uint32_t stub_dir_next(int32_t fd, void *d) { (void)fd; (void)d; return 1u; }
static uint32_t stub_dir_close(int32_t fd) { (void)fd; return 0u; }
static void *stub_alloc(uint32_t b, uint32_t k) { (void)b; (void)k; return 0; }
static void stub_free(void *p) { (void)p; }
static uint64_t stub_meta(const char *p) { (void)p; return 0u; }
int fx_c110_current_view(uint32_t *out) { (void)out; return 0; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
void *test_fn_stub(uint64_t addr) {
    if (addr == UINT64_C(0x402e883c)) return (void *)stub_open;
    if (addr == UINT64_C(0x402e8a0c)) return (void *)stub_read;
    if (addr == UINT64_C(0x402e889c)) return (void *)stub_close;
    if (addr == UINT64_C(0x402e8ad0)) return (void *)stub_write;
    if (addr == UINT64_C(0x402e8fb8)) return (void *)stub_dir_open;
    if (addr == UINT64_C(0x402e9068)) return (void *)stub_dir_next;
    if (addr == UINT64_C(0x402e90b8)) return (void *)stub_dir_close;
    if (addr == UINT64_C(0x40f41084)) return (void *)stub_alloc;
    if (addr == UINT64_C(0x40f410c4)) return (void *)stub_free;
    if (addr == UINT64_C(0x41486740)) return (void *)stub_meta;
    return 0;
}
int main(void) {
    FxC110Services svc;
    memset(&svc, 0, sizeof(svc));
    strcpy(svc.id, "demo");
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.operation = FX_S_FILE_READ;
    q.bytes = 32u;
    memcpy(q.data, "demo-1234567890123456789012.bin", 31u);
    FxResult r = fx_c110_service_call(&svc, &q, &a);
    assert(r == FX_EMPTY);
    /* Also verify FX_S_FILE_CREATE uses char file[FX_MODULE_FILE_BYTES] and p[128] before stop revokes IO. */
    q.operation = FX_S_FILE_CREATE;
    q.bytes = 36u;
    memcpy(q.data, "demo-1234567890123456789012.bin", 31u);
    memcpy(q.data + 32u, "TEST", 4u);
    assert(fx_c110_service_call(&svc, &q, &a) == FX_IO);

    /* Item 7 sibling: fx_c110_service_stop must close streams 1..2 even when stream 0 fails. */
    memset(g_close_calls, 0, sizeof(g_close_calls));
    g_close_fail_fd = 1;
    svc.streams[0] = (FxC110FileStream){.id = 1u, .fd = 1};
    svc.streams[1] = (FxC110FileStream){.id = 2u, .fd = 2};
    svc.streams[2] = (FxC110FileStream){.id = 3u, .fd = 3};
    assert(fx_c110_service_stop(&svc, 0u) == FX_CLOSE);
    assert(g_close_calls[1] == 1 && g_close_calls[2] == 1 && g_close_calls[3] == 1);
    assert(svc.streams[0].failed == 2u);
    assert(svc.streams[1].id == 0u && svc.streams[2].id == 0u);
    puts("ITEM1_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i1-', dir=TMP_ROOT) as td:
            d = Path(td)
            svc_ok = _make_wsl_services_copy(ROOT / 'src/platform/zr_c110/services.c', d / 'services_ok.c')
            res = _compile_run_wsl(
                d, 'i1_ok',
                [svc_ok, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c',
                 ROOT / 'src/memory.c', ROOT / 'src/capacity.c', ROOT / 'src/accounting.c',
                 ROOT / 'src/platform.c', ROOT / 'src/binding_store.c', ROOT / 'src/native_call.c'],
                harness, 'asan', extra_includes=[ROOT / 'src/platform/zr_c110'],
            )
            self.assertIn('ITEM1_PASS', res.stdout)
            # FX_PLATFORM_PROFILE=1 path of fx_c110_service_stop(): non-BUSY fx_platform_stop
            # failure MUST still close all s->streams[], while FX_BUSY defers close for retry.
            stop_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/services.c', 'FxResult fx_c110_service_stop(')
            stop_h = f"""
#include "fenestra_c110_services.h"
#include "fenestra_memory.h"
#include "zr_target_addrs.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxResult g_plat_rc;
static int g_closed[8];
static uint32_t stub_close(int32_t fd) {{ g_closed[fd]++; return 0u; }}
#define FN(a,t) ((t)stub_close)
static FxFileObserver file_observer(void) {{ return (FxFileObserver){{0}}; }}
static FxResult test_plat_stop(FxPlatformOwner *p, uint32_t panic) {{ (void)p;(void)panic; return g_plat_rc; }}
#define fx_platform_stop test_plat_stop
{stop_fn}
int main(void) {{
    FxC110Services svc; FxPlatformOwner plat = {{0}};
    memset(&svc, 0, sizeof(svc));
    atomic_init(&svc.platform, &plat);
    svc.streams[0] = (FxC110FileStream){{.id=1u,.fd=1}};
    svc.streams[1] = (FxC110FileStream){{.id=2u,.fd=2}};
    g_plat_rc = FX_BUSY;
    assert(fx_c110_service_stop(&svc, 0u) == FX_BUSY);
    assert(g_closed[1] == 0 && g_closed[2] == 0 && svc.streams[0].id == 1u);
    g_plat_rc = FX_IO;
    assert(fx_c110_service_stop(&svc, 0u) == FX_IO);
    assert(g_closed[1] == 1 && g_closed[2] == 1 && svc.streams[0].id == 0u && svc.streams[1].id == 0u);
    g_plat_rc = FX_CLOSE;
    svc.streams[0] = (FxC110FileStream){{.id=3u,.fd=3}};
    assert(fx_c110_service_stop(&svc, 1u) == FX_CLOSE);
    assert(g_closed[3] == 0 && svc.streams[0].id == 3u);
    puts("ITEM1_PROFILE_STOP_PASS");
    return 0;
}}
"""
            res_p = _compile_run_wsl(d, 'i1_prof', [ROOT / 'src/memory.c'], stop_h, 'asan', extra_defs=['-DFX_PLATFORM_PROFILE=1'], extra_includes=[ROOT / 'src/platform/zr_c110'])
            self.assertIn('ITEM1_PROFILE_STOP_PASS', res_p.stdout)
            # Positive control: reverting to char file[32] MUST trigger ASan stack-buffer-overflow.
            svc_bad = _make_wsl_services_copy(ROOT / 'src/platform/zr_c110/services.c', d / 'services_bad.c', mutate_overflow=True)
            bad = _compile_run_wsl(
                d, 'i1_bad',
                [svc_bad, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c',
                 ROOT / 'src/memory.c', ROOT / 'src/capacity.c', ROOT / 'src/accounting.c',
                 ROOT / 'src/platform.c', ROOT / 'src/binding_store.c', ROOT / 'src/native_call.c'],
                harness, 'asan', extra_defs=['-Wno-stringop-overflow'], extra_includes=[ROOT / 'src/platform/zr_c110'], expect_fail=True,
            )
            self.assertNotEqual(bad.returncode, 0)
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
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub, 0,0,0,0,0
};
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
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub, 0,0,0,0,0
};
static _Atomic int g_go;
static _Atomic int g_bad;
static void *t_revoke(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    fx_rtos_revoke();
    return NULL;
}
static void *t_recover(void *arg) {
    (void)arg;
    uint8_t q10[4], out[16];
    fx_ptp_put32(q10, FX_RTOS_OP_RECOVER);
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    uint32_t n = 0u;
    uint32_t rc = fx_rtos_request(q10, 4u, out, &n);
    if (rc != FX_PTP_OK && rc != FX_PTP_BUSY)
        atomic_store_explicit(&g_bad, 2, memory_order_release);
    return NULL;
}
static void *t_quiesce(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    int q = fx_rtos_quiesced();
    if (q != 0 && q != 1)
        atomic_store_explicit(&g_bad, 3, memory_order_release);
    return NULL;
}
static void *t_worker(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    fx_rtos_worker_step(&g_rtos);
    return NULL;
}
static uint64_t noop_fn(void) { return 7u; }
int main(void) {
    fx_ptp_init(&g_ptp);
    g_rtos.task = 9;
    g_rtos.kind = 1u;
    g_rtos.address = (uint64_t)(uintptr_t)&noop_fn;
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
        atomic_store_explicit(&g_go, 0, memory_order_release);
        pthread_t a, b, c, w;
        assert(pthread_create(&a, NULL, t_revoke, NULL) == 0);
        assert(pthread_create(&b, NULL, t_recover, NULL) == 0);
        assert(pthread_create(&c, NULL, t_quiesce, NULL) == 0);
        assert(pthread_create(&w, NULL, t_worker, NULL) == 0);
        atomic_store_explicit(&g_go, 1, memory_order_release);
        assert(pthread_join(a, NULL) == 0);
        assert(pthread_join(b, NULL) == 0);
        assert(pthread_join(c, NULL) == 0);
        assert(pthread_join(w, NULL) == 0);
        uint32_t cl = atomic_load_explicit(&g_rtos.closed, memory_order_acquire);
        uint32_t ph = atomic_load_explicit(&g_rtos.phase, memory_order_acquire);
        uint32_t rj = atomic_load_explicit(&g_rtos.rejected, memory_order_acquire);
        /* Transient tags must never leak once all participating threads have joined. */
        if ((ph & 0x300u) || (ph == FX_RTOS_IDLE && cl != 0u) ||
            (ph == FX_RTOS_REVOKED && rj != 0u && cl != 0u) ||
            (ph == FX_RTOS_REVOKED && rj == 0u && cl == 0u)) {
            fprintf(stderr, "INVARIANT BROKEN iter=%d mode=%d ph=0x%x cl=%u rj=%u\n", i, mode, ph, cl, rj);
            atomic_store_explicit(&g_bad, 1, memory_order_release);
            break;
        }
    }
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
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub, 0,0,0,0,0
};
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

                P = 'Z9' if pref == 'z9' else 'Z63'
                pu = pref.upper()
                harness = f"""
#include "module_session.h"
#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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
FxResult fx_{pref}_card_files(FxTextFiles *f, Fx{P}CardScope *sc) {{
    memset(sc, 0, sizeof(*sc)); sc->fd = -1;
    *f = (FxTextFiles){{sc, s_open, 0, s_read, s_close}};
    return FX_OK;
}}
static uint64_t (*g_last_tables)[512];
static uintptr_t g_img_va;
static uint32_t g_space_hits, g_seal_hits;
FxResult fx_{pref}_space_init(Fx{P}AddressSpace *sp, void *t, uint32_t lim, void *ctx, int (*id)(void *,uintptr_t,uint32_t)) {{
    (void)lim;(void)ctx;(void)id; memset(sp, 0, sizeof(*sp)); sp->tables = (uint64_t (*)[512])t; sp->used = 4u;
    ++g_space_hits;
    g_last_tables = sp->tables;
    if (g_img_va) {{
        g_last_tables[0][(g_img_va >> 30) & 511u] = (uint64_t)(uintptr_t)&g_last_tables[1][0] | 3u;
        g_last_tables[1][(g_img_va >> 21) & 511u] = (uint64_t)(uintptr_t)&g_last_tables[2][0] | 3u;
    }}
    return FX_OK;
}}
FxResult fx_{pref}_space_map(Fx{P}AddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t fl) {{ (void)sp;(void)va;(void)bytes;(void)fl; return FX_OK; }}
FxResult fx_{pref}_space_map_resolved(Fx{P}AddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t fl, int (*r)(void *,uintptr_t,uint32_t,uint64_t *)) {{ (void)sp;(void)va;(void)bytes;(void)fl;(void)r; return FX_OK; }}
FxResult fx_{pref}_space_seal(Fx{P}AddressSpace *sp, uintptr_t *root) {{ (void)sp; ++g_seal_hits; *root = 0x1000u; return FX_OK; }}
FxResult fx_{pref}_exec_call(Fx{P}ExecContext *ctx, uintptr_t root, int (*op)(Fx{P}ExecContext *)) {{
    (void)root;(void)op; ++g_exec_hits; g_last_simd = (uint32_t)ctx->simd_enabled; return FX_OK;
}}
int fx_{pref}_user_call(uintptr_t e, const void *a, uintptr_t r, uintptr_t sp, Fx{P}ExecContext *c) {{
    (void)e;(void)a;(void)r;(void)sp;(void)c; return 0;
}}
const uint8_t fx_{pref}_user_return[4096] __attribute__((aligned(4096))) = {{0}};
__asm__(".section .rodata.fxtest,\\\"a\\\",@progbits\\n.balign 4096\\n.global __fx_core_code_begin\\n__fx_core_code_begin:\\n.space 4096\\n.global __fx_core_code_end\\n__fx_core_code_end:\\n.text\\n");

static void load_case(const char *path, uint64_t caps, FxResult want_r, uint32_t want_simd) {{
    FILE *fp = fopen(path, "rb"); assert(fp);
    g_pkg_len = (uint32_t)fread(g_pkg, 1u, sizeof(g_pkg), fp); fclose(fp);
    assert(g_pkg_len > 128u);
    FxExecLayout layout;
    assert(fx_{pref}_session_layout(4096u, 8192u, &layout) == FX_OK);
    uint32_t alloc_bytes = layout.bytes + 4096u;
    void *mem = aligned_alloc(4096u, alloc_bytes); assert(mem); memset(mem, 0, alloc_bytes);
    Fx{P}ModuleSession *s = 0; Fx{P}SessionBuffers bufs;
    assert(fx_{pref}_session_init(mem, alloc_bytes, 4096u, 8192u, &s, &bufs) == FX_OK);
    g_img_va = (uintptr_t)bufs.image;
    g_exec_hits = 0u; g_space_hits = 0u; g_seal_hits = 0u; g_last_simd = 99u;
    FxResult r = fx_{pref}_session_load(s, "A:\\\\FENESTRA\\\\test.wlm", "FENESTRA/test.wlm", g_pkg_len, NULL, caps);
    if (r != want_r) {{
        const Fx{P}ExecDiagnostics *dg = fx_{pref}_session_diagnostics(s);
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
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        z9_fn = _extract_c_function(ROOT / 'src/platform/common/port_state.c', 'void fx_native_module_fault(')
        z63_fn = z9_fn
        z9_fn = z9_fn.replace('FxPortState', 'State').replace('fx_port_state()', 'state()').replace('fx_port_worker_shutdown', 'fx_z9_worker_shutdown').replace('fx_port_core_loader_wait(s)', '&s->loader_wait')
        z63_fn = z63_fn.replace('FxPortState', 'State').replace('fx_port_state()', 'state()').replace('fx_port_worker_shutdown', 'fx_z63_worker_shutdown').replace('fx_port_core_loader_wait(s)', '&s->loader_wait')
        zr_obs_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/demo_worker.c', 'void fx_c110_demo_observer_fault(')
        zr_fault_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/demo_worker.c', 'void fx_c110_demo_fault_owner(')
        res_src = (ROOT / 'src/resident.c').read_text(encoding='utf-8')
        ctrl_block = res_src.split('/* FX_RESIDENT_CTRL_BEGIN */', 1)[1].split('/* FX_RESIDENT_CTRL_END */', 1)[0]
        res_edge_fn = _extract_c_function(ROOT / 'src/resident.c', 'int fx_resident_request_stop_edge(')
        res_stop_fn = _extract_c_function(ROOT / 'src/resident.c', 'void fx_resident_request_stop(')
        harness = f"""
#define _DEFAULT_SOURCE
#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_worker_wait.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

enum {{ FX_RESIDENT_EMPTY, FX_RESIDENT_LOADING, FX_RESIDENT_RUNNING, FX_RESIDENT_STOPPING, FX_RESIDENT_STOPPED, FX_RESIDENT_FAULT }};
{ctrl_block}
typedef struct {{ _Atomic uint64_t ctrl; FxPlatformOwner owner; }} FxResident;
typedef struct {{ uint32_t shutdown; }} FxZ9ModuleWorker;
typedef struct {{ uint32_t shutdown; }} FxZ63ModuleWorker;
enum {{ QUEUED, LOADING, ACTIVE, PLAYING, FINISHED, PANICKED }};
typedef struct FxC110Demo {{
    uint32_t generic;
    struct {{ _Atomic uint32_t phase; }} public;
    struct {{ _Atomic(FxPlatformOwner *) platform; }} native;
    _Atomic uint32_t child_count;
    FxResident **residents;
    _Atomic(struct FxC110Demo *) *children;
    _Atomic uint32_t observer_fault;
    FxWorkerWait wait;
}} FxC110Demo;
static uint32_t fx_c110_demo_phase(FxC110Demo *d) {{ return atomic_load_explicit(&d->public.phase, memory_order_acquire); }}
static FxPlatformOwner *fx_resident_owner(FxResident *r) {{ return &r->owner; }}
typedef struct {{
    _Atomic uint32_t modules;
    FxPlatformOwner **owners;
    FxResident **residents;
    FxZ9ModuleWorker **workers;
    FxWorkerWait loader_wait;
}} Z9State;
typedef struct {{
    _Atomic uint32_t modules;
    FxPlatformOwner **owners;
    FxResident **residents;
    FxZ63ModuleWorker **workers;
    FxWorkerWait loader_wait;
}} Z63State;
static Z9State g_z9;
static Z63State g_z63;
static uint32_t g_wakes;
static void wake_cb(void *ctx) {{ (void)ctx; ++g_wakes; }}
{res_edge_fn}
{res_stop_fn}
static void fx_z9_worker_shutdown(FxZ9ModuleWorker *w) {{ w->shutdown = 1u; }}
static void fx_z63_worker_shutdown(FxZ63ModuleWorker *w) {{ w->shutdown = 1u; }}

{zr_obs_fn}
{zr_fault_fn}

static void z9_fault(FxPlatformOwner *owner, FxResult error) {{
    typedef Z9State State;
    State *(*state_fn)(void) = 0; (void)state_fn;
    #define state() (&g_z9)
    {z9_fn[z9_fn.index('{') + 1:z9_fn.rindex('}')]}
    #undef state
}}
static void z63_fault(FxPlatformOwner *owner, FxResult error) {{
    typedef Z63State State;
    #define state() (&g_z63)
    {z63_fn[z63_fn.index('{') + 1:z63_fn.rindex('}')]}
    #undef state
}}

/* Exact two-step sequence used in src/hooks.c:135-137 and 153-155. */
static void hooks_two_step_zr(FxC110Demo *ctrl, FxPlatformOwner *owner, FxResult error) {{
    int latched = fx_owner_latch_fault(owner, error);
    if (latched) fx_c110_demo_fault_owner(ctrl, owner, error);
    if (latched == 1) fx_platform_wake(owner);
}}
static void hooks_two_step_z9(FxPlatformOwner *owner, FxResult error) {{
    int latched = fx_owner_latch_fault(owner, error);
    if (latched) z9_fault(owner, error);
    if (latched == 1) fx_platform_wake(owner);
}}
static void hooks_two_step_z63(FxPlatformOwner *owner, FxResult error) {{
    int latched = fx_owner_latch_fault(owner, error);
    if (latched) z63_fault(owner, error);
    if (latched == 1) fx_platform_wake(owner);
}}

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) {{ (void)o; return 0; }}
static FxPlatformOwner g_race_owner;
static _Atomic int g_go;
static void *racer_quiesce(void *arg) {{
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {{}}
    uint32_t expected = FX_OWNER_STOPPING;
    (void)atomic_compare_exchange_strong_explicit(&g_race_owner.phase, &expected, FX_OWNER_QUIESCED,
        memory_order_acq_rel, memory_order_acquire);
    return NULL;
}}
static void *racer_fault(void *arg) {{
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {{}}
    (void)fx_owner_latch_fault(&g_race_owner, FX_IO);
    return NULL;
}}
int main(void) {{
    FxPlatformOwner o1 = {{0}}, o2 = {{0}}, o3 = {{0}};
    atomic_init(&o1.phase, FX_OWNER_QUIESCED);
    atomic_init(&o2.phase, FX_OWNER_RUNNING);
    atomic_init(&o2.wake_callback, (uintptr_t)wake_cb);
    atomic_init(&o3.phase, FX_OWNER_RUNNING);
    atomic_init(&o3.wake_callback, (uintptr_t)wake_cb);
    FxZ9ModuleWorker w9 = {{0}};
    FxZ63ModuleWorker w63 = {{0}};
    FxResident *res_none[1] = {{0}};
    FxPlatformOwner *owners9[1] = {{&o2}};
    FxZ9ModuleWorker *workers9[1] = {{&w9}};
    g_z9.owners = owners9; g_z9.residents = res_none; g_z9.workers = workers9;
    atomic_init(&g_z9.modules, 1u);
    FxPlatformOwner *owners63[1] = {{&o3}};
    FxZ63ModuleWorker *workers63[1] = {{&w63}};
    g_z63.owners = owners63; g_z63.residents = res_none; g_z63.workers = workers63;
    atomic_init(&g_z63.modules, 1u);

    /* Quiesced owner MUST remain quiesced with first_error == 0. */
    z9_fault(&o1, FX_IO);
    assert(atomic_load(&o1.phase) == FX_OWNER_QUIESCED && atomic_load(&o1.first_error) == 0u);
    z63_fault(&o1, FX_TIMEOUT);
    assert(atomic_load(&o1.phase) == FX_OWNER_QUIESCED && atomic_load(&o1.first_error) == 0u);

    /* EL0 workers on both Z9 and Z6III MUST be shut down and woken via two-step hooks chain too. */
    hooks_two_step_z9(&o2, FX_INTEGRITY);
    assert(atomic_load(&o2.phase) == FX_OWNER_FAULT && atomic_load(&o2.first_error) == FX_INTEGRITY);
    assert(w9.shutdown == 1u && g_wakes == 1u);
    /* Repeat call on already-FAULT owner MUST NOT re-wake (no wake storm!). */
    hooks_two_step_z9(&o2, FX_TIMEOUT);
    assert(atomic_load(&o2.first_error) == FX_INTEGRITY && g_wakes == 1u);
    hooks_two_step_z63(&o3, FX_IO);
    assert(atomic_load(&o3.phase) == FX_OWNER_FAULT && atomic_load(&o3.first_error) == FX_IO);
    assert(w63.shutdown == 1u && g_wakes == 2u);
    hooks_two_step_z63(&o3, FX_TIMEOUT);
    assert(g_wakes == 2u);
    assert(fx_owner_latch_fault(&o1, FX_IO) == 0);
    assert(fx_owner_latch_fault(&o2, FX_TIMEOUT) == 2);

    /* ZR P1-1: hooks.c latches first (returns 1), then calls fx_c110_demo_fault_owner() (sees latched==2).
     * Both EL0 observer_fault+wake AND resident stop+parent wait signal MUST fire! */
    FxC110Demo zr_ctrl = {{0}}, zr_child = {{0}};
    FxPlatformOwner zr_el0_owner = {{0}};
    FxResident zr_res = {{0}};
    atomic_init(&zr_el0_owner.phase, FX_OWNER_RUNNING);
    atomic_init(&zr_res.owner.phase, FX_OWNER_RUNNING);
    atomic_init(&zr_ctrl.wait.epoch, 1u); zr_ctrl.wait.initialized = 1u;
    zr_child.generic = 1u;
    atomic_init(&zr_child.public.phase, ACTIVE);
    atomic_init(&zr_child.native.platform, &zr_el0_owner);
    atomic_init(&zr_child.wait.epoch, 1u); zr_child.wait.initialized = 1u;
    FxResident *zr_res_arr[2] = {{0, &zr_res}};
    _Atomic(FxC110Demo *) zr_ch_arr[2] = {{&zr_child, 0}};
    zr_ctrl.residents = zr_res_arr;
    zr_ctrl.children = zr_ch_arr;
    atomic_init(&zr_ctrl.child_count, 2u);
    hooks_two_step_zr(&zr_ctrl, &zr_el0_owner, FX_IO);
    assert(atomic_load(&zr_child.observer_fault) == FX_IO);
    assert(atomic_load(&zr_child.wait.signals) == 1u);
    /* Repeat call while observer_fault is already set MUST NOT bump child signals again. */
    hooks_two_step_zr(&zr_ctrl, &zr_el0_owner, FX_TIMEOUT);
    assert(atomic_load(&zr_child.wait.signals) == 1u);
    /* Exercise real src/resident.c edge helper directly: NULL, 0->1, 1->2, 2->2. */
    (void)pack_ctrl;
    (void)ctrl_need;
    assert(fx_resident_request_stop_edge(NULL, 1u) == 0);
    FxResident edge_r = {{0}};
    assert(fx_resident_request_stop_edge(&edge_r, 0u) == 1 && ctrl_stop(atomic_load(&edge_r.ctrl)) == 1u);
    assert(fx_resident_request_stop_edge(&edge_r, 0u) == 0);
    assert(fx_resident_request_stop_edge(&edge_r, 1u) == 1 && ctrl_stop(atomic_load(&edge_r.ctrl)) == 2u);
    assert(fx_resident_request_stop_edge(&edge_r, 1u) == 0);
    fx_resident_request_stop(&edge_r, 1u);
    assert(ctrl_stop(atomic_load(&edge_r.ctrl)) == 2u);
    /* Resident child via two-step hooks chain MUST stop and wake parent controller wait ONCE. */
    hooks_two_step_zr(&zr_ctrl, &zr_res.owner, FX_INTEGRITY);
    assert(ctrl_stop(atomic_load(&zr_res.ctrl)) == 2u && atomic_load(&zr_ctrl.wait.signals) == 1u);
    /* Repeat fault on already-stopped resident MUST NOT bump parent wait signals again (MEDIUM-1). */
    hooks_two_step_zr(&zr_ctrl, &zr_res.owner, FX_TIMEOUT);
    assert(atomic_load(&zr_ctrl.wait.signals) == 1u);
    /* Direct single-step call (e.g. native_scene.c) MUST also work identically. */
    FxC110Demo zr_child2 = {{0}}; FxPlatformOwner zr_el0_2 = {{0}};
    atomic_init(&zr_el0_2.phase, FX_OWNER_RUNNING);
    zr_child2.generic = 1u; atomic_init(&zr_child2.public.phase, ACTIVE);
    atomic_init(&zr_child2.native.platform, &zr_el0_2);
    atomic_init(&zr_child2.wait.epoch, 1u); zr_child2.wait.initialized = 1u;
    zr_ch_arr[0] = &zr_child2;
    fx_c110_demo_fault_owner(&zr_ctrl, &zr_el0_2, FX_STATE);
    assert(atomic_load(&zr_child2.observer_fault) == FX_STATE && atomic_load(&zr_child2.wait.signals) == 1u);

    /* Concurrent race: QUIESCED must never retain a stale first_error. */
    for (int i = 0; i < 400; ++i) {{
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
    }}
    puts("ITEM5_PASS");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i5-', dir=TMP_ROOT) as td:
            d = Path(td)
            i5_srcs = [
                ROOT / 'src/worker_wait.c', ROOT / 'src/capacity.c', ROOT / 'src/platform.c',
                ROOT / 'src/binding_store.c', ROOT / 'src/services.c', ROOT / 'src/accounting.c',
                ROOT / 'src/native_call.c', ROOT / 'src/slot_pool.c', ROOT / 'src/module.c',
                ROOT / 'src/extensions.c', ROOT / 'src/stream.c', ROOT / 'src/module_bus.c',
                ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
            ]
            res = _compile_run_wsl(d, 'i5_tsan', i5_srcs, harness, 'tsan')
            self.assertIn('ITEM5_PASS', res.stdout)
            # Separate positive-control mutants for BOTH ZR branches (EL0 and resident).
            bad_zr_res = zr_fault_fn.replace(
                'fx_worker_wait_signal(&d->wait);', 'if(latched==1)fx_worker_wait_signal(&d->wait);', 1
            )
            self.assertNotEqual(bad_zr_res, zr_fault_fn)
            bad_r = _compile_run_wsl(
                d, 'i5_mut_res', i5_srcs,
                harness.replace(zr_fault_fn, bad_zr_res, 1), 'asan', expect_fail=True,
            )
            self.assertNotEqual(bad_r.returncode, 0, 'ZR resident latched==1 mutant unexpectedly passed')
            bad_zr_el0 = zr_fault_fn.replace(
                'fx_c110_demo_observer_fault(child,error);', 'if(latched==1)fx_c110_demo_observer_fault(child,error);', 1
            )
            self.assertNotEqual(bad_zr_el0, zr_fault_fn)
            bad_e = _compile_run_wsl(
                d, 'i5_mut_el0', i5_srcs,
                harness.replace(zr_fault_fn, bad_zr_el0, 1), 'asan', expect_fail=True,
            )
            self.assertNotEqual(bad_e.returncode, 0, 'ZR EL0 latched==1 mutant unexpectedly passed')
            # Confirm real src/resident.c exports fx_resident_request_stop_edge.
            res_src = (ROOT / 'src/resident.c').read_text(encoding='utf-8')
            self.assertIn('int fx_resident_request_stop_edge(', res_src)
            self.assertIn('fx_resident_request_stop_edge(d->residents[i],1u)', zr_fault_fn)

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
            cpr = _extract_c_function(ROOT / 'src/native_files.inc', 'static int card_path_reserved(')
            cpn = _extract_c_function(ROOT / 'src/native_files.inc', 'static int card_path_n(')
            cpn_harness = f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define FX_FILE_PATH_BYTES 256u
static char fx_port_active_drive(void) {{ return 'A'; }}
{cpr}
{cpn}
int main(void) {{
    char out[280];
    assert(card_path_n(out, "a..b.txt", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\a..b.txt") == 0);
    assert(card_path_n(out, "dir/x..y.bin", 64u) == 1);
    assert(card_path_n(out, "d/", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\d") == 0);
    assert(card_path_n(out, "ab/", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\ab") == 0);
    assert(card_path_n(out, "abc/", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\abc") == 0);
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
    assert(card_path_n(out, "caf\\xc3\\xa9.txt", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\caf\\xe9.txt") == 0);
    assert(card_path_n(out, "lo\\xc2\\x80hi\\xc3\\xbf.bin", 64u) == 1 && strcmp(out, "A:\\\\FENESTRA\\\\lo\\x80hi\\xff.bin") == 0);
    assert(card_path_n(out, "\\xc4\\x80.txt", 64u) == 0);
    assert(card_path_n(out, "\\xe4\\xb8\\xad.txt", 64u) == 0);
    assert(card_path_n(out, "\\xf0\\x9f\\x93\\xb7.txt", 64u) == 0);
    assert(card_path_n(out, "\\xc0\\xaf.txt", 64u) == 0);
    puts("CPN_PASS");
    return 0;
}}
"""
            rcpn = _compile_run_wsl(d, 'i6_cpn', [], cpn_harness, 'asan')
            self.assertIn('CPN_PASS', rcpn.stdout)

    def test_item7_native_resources_detach_continues_and_no_double_delete(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_resources.h"
#include "fenestra_events.h"
#include "fenestra_extensions.h"
#include "fenestra_hooks.h"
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
            ROOT / 'src/native_resources.c', ROOT / 'src/native_mmu_engine.c', ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/capacity.c', ROOT / 'src/worker_wait.c', ROOT / 'src/slot_pool.c',
            ROOT / 'src/hooks.c', ROOT / 'src/module_bus.c', ROOT / 'src/machine.c',
            ROOT / 'src/platform.c', ROOT / 'src/binding_store.c', ROOT / 'src/native_call.c',
            ROOT / 'src/accounting.c', ROOT / 'src/services.c', ROOT / 'src/module.c',
            ROOT / 'src/sha256.c', ROOT / 'src/memory.c', ROOT / 'src/extensions.c', ROOT / 'src/stream.c',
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
            ROOT / 'src/extensions_native.c', ROOT / 'src/extensions.c', ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c', ROOT / 'src/platform.c', ROOT / 'src/binding_store.c',
            ROOT / 'src/native_call.c', ROOT / 'src/accounting.c', ROOT / 'src/services.c',
            ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c', ROOT / 'src/stream.c',
        ]
        bus_srcs = [
            *srcs, ROOT / 'src/native_resources.c', ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/native_nor_cpu.c', ROOT / 'src/capacity.c', ROOT / 'src/worker_wait.c',
            ROOT / 'src/hooks.c', ROOT / 'src/machine.c',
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

        # C check on verbatim fx_c110_demo_debug() from zr_c110/demo_worker.c.
        ensure_tsan_ready(self)
        fn = _extract_c_function(ROOT / 'src/platform/zr_c110/demo_worker.c', 'uint32_t fx_c110_demo_debug(')
        harness = f"""
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
enum {{ QUEUED, LOADING, ACTIVE, PLAYING, FINISHED }};
#define FX_C110_DEMO_PACKAGE_SIZE 1024u
static uint8_t g_img[8192];
typedef struct {{
    struct {{ _Atomic uint32_t phase, error, frame, invocations; uint32_t task_id, context_checks, context_errors, faults; uint64_t esr, elr, far; }} public;
    _Atomic uint32_t child_count, text_state;
    uint32_t user_entries, user_exits, card_load_attempts;
    struct {{ struct {{ struct {{ uint32_t generation, outstanding; }} runtime; struct {{ uint32_t bytes, entry_offset; }} module; }} loader; }} extension;
}} FxC110Demo;
static uint64_t now(void) {{ return 123u; }}
static uint32_t fx_c110_demo_phase(const FxC110Demo *d) {{ return atomic_load(&d->public.phase); }}
static int debug_region(FxC110Demo *d, uint32_t id, const uint8_t **start, uint32_t *size) {{
    (void)d;
    if (id != 2u) return 0;
    *start = g_img; *size = sizeof(g_img); return 1;
}}
{fn}
int main(void) {{
    FxC110Demo d;
    memset(&d, 0, sizeof(d));
    atomic_init(&d.public.phase, ACTIVE);
    for (uint32_t i = 0; i < sizeof(g_img); ++i) g_img[i] = (uint8_t)i;
    uint8_t req[12], out[8192];
    fx_ptp_put32(req, 2u); fx_ptp_put32(req + 4, 0u); fx_ptp_put32(req + 8, 4096u);
    uint32_t cap = 4096u;
    assert(fx_c110_demo_debug(&d, FX_PTP_READ_REGION, req, 12u, out, &cap) == FX_PTP_OK);
    assert(cap == 4096u && memcmp(out, g_img, 4096u) == 0);
    cap = 1024u;
    assert(fx_c110_demo_debug(&d, FX_PTP_READ_REGION, req, 12u, out, &cap) == FX_PTP_ARGUMENT);
    assert(cap == 0u);
    cap = 10u;
    assert(fx_c110_demo_debug(&d, FX_PTP_DIAGNOSTICS, req, 0u, out, &cap) == FX_PTP_ARGUMENT);
    cap = 128u;
    assert(fx_c110_demo_debug(&d, FX_PTP_DIAGNOSTICS, req, 0u, out, &cap) == FX_PTP_OK && cap == 128u);
    cap = 0u;
    assert(fx_c110_demo_debug(&d, FX_PTP_REGIONS, req, 0u, out, &cap) == FX_PTP_ARGUMENT && cap == 0u);
    assert(fx_c110_demo_debug(&d, FX_PTP_DIAGNOSTICS, req, 0u, NULL, &cap) == FX_PTP_ARGUMENT);
    assert(fx_c110_demo_debug(&d, FX_PTP_DIAGNOSTICS, req, 0u, out, NULL) == FX_PTP_ARGUMENT);
    puts("ITEM9_PASS");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i9-', dir=TMP_ROOT) as td:
            res = _compile_run_wsl(Path(td), 'i9_ok', [ROOT / 'src/ptp.c', ROOT / 'src/memory.c'], harness, 'asan')
            self.assertIn('ITEM9_PASS', res.stdout)

    def test_item10_frame_debug_no_unsigned_overflow(self) -> None:
        fn = _extract_c_function(ROOT / 'src/platform/zr_c110/frame_debug.c', 'uint32_t fx_c110_frame_request(')
        # Ensure source/w/h validation precedes (w*bpp+7u)/8u in both request() and fx_c110_frame_request().
        full = (ROOT / 'src/platform/zr_c110/frame_debug.c').read_text(encoding='utf-8')
        for marker in ('static uint32_t request(', 'uint32_t fx_c110_frame_request('):
            body = _extract_c_function(ROOT / 'src/platform/zr_c110/frame_debug.c', marker)
            self.assertLess(body.index('w>FX_FS_MAX_ROI'), body.index('(w*bpp+7u)/8u'), marker)
        self.assertIn('if((source!=1u && source!=2u) || ', fn)
        # Also compile with clang -fsanitize=unsigned-integer-overflow if available on host/WSL.
        req_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/frame_debug.c', 'static uint32_t request(')
        host_clang: str | None = None
        if not tool_available('clang'):
            host_clang = shutil.which('clang') if os.name == 'nt' else None
            if not host_clang:
                ensure_clang_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = f"""
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "fenestra_c110_observation.h"
#include "frame_sample_native.h"
#include "event_trace_native.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define UNCHECKED 32u
const uint8_t fx_c110_debug_identity[32] = {{0}};
FxEventTrace *fx_c110_menu_event_trace(void) {{ return 0; }}
FxEventTrace *fx_c110_menu_event_trace_create(void) {{ assert(0); return 0; }}
FxC110Observation *fx_c110_menu_observation(void) {{ return 0; }}
FxPtp *fx_c110_menu_ptp(void) {{ return 0; }}
uint64_t fx_c110_observation_activation(void) {{ return 1u; }}
void fx_c110_frame_cancel(uint32_t r) {{ (void)r; }}
static uint64_t clock_now(void) {{ return 1u; }}
static uint64_t frequency(void) {{ return 1000000u; }}
static uint32_t status(FxFrameSample *s, uint8_t *o, uint32_t *n, uint32_t c) {{ (void)s;(void)o;(void)n;(void)c;return FX_PTP_OK; }}
static int take(FxFrameSample *s) {{ (void)s; return 1; }}
static void give(FxFrameSample *s) {{ (void)s; }}
{req_fn}
{fn}
int main(void) {{
    FxFrameSample samp;
    memset(&samp, 0, sizeof(samp));
    uint8_t in[64] = {{0}}, out[256] = {{0}};
    fx_ptp_put32(in, 1u);
    fx_ptp_put32(in + 28, 2u);
    fx_ptp_put32(in + 40, UINT32_C(0x20000000));
    fx_ptp_put32(in + 44, 1u);
    fx_ptp_put32(in + 56, 8u);
    uint32_t n = 224u;
    assert(fx_c110_frame_request(in, 64u, out, &n) == FX_PTP_ARGUMENT);
    n = 224u;
    assert(request(&samp, in, 64u, out, &n, 224u) == FX_PTP_ARGUMENT);
    puts("ITEM10_PASS");
    return 0;
}}
"""
        def _compile_and_run_clang(c_path: Path, exe_base: Path) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
            if host_clang:
                exe_path = exe_base.with_suffix('.exe')
                comp_p = subprocess.run([
                    host_clang, '-std=c11', '-Werror',
                    '-fsanitize=undefined,unsigned-integer-overflow',
                    '-fsanitize-trap=undefined,unsigned-integer-overflow',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src/platform/zr_c110'),
                    str(c_path), str(ROOT / 'src/ptp.c'), str(ROOT / 'src/memory.c'), '-o', str(exe_path),
                ], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp_p.returncode, 0, comp_p.stdout + comp_p.stderr)
                run_p = subprocess.run([str(exe_path)], capture_output=True, text=True, timeout=30)
                return comp_p, run_p
            comp_p = run_cmd([
                'clang', '-std=c11', '-Werror',
                '-fsanitize=undefined,unsigned-integer-overflow',
                '-fsanitize-trap=undefined,unsigned-integer-overflow',
                '-I', _to_wsl(ROOT / 'include'), '-I', _to_wsl(ROOT / 'src'),
                '-I', _to_wsl(ROOT / 'src/platform/zr_c110'),
                _to_wsl(c_path), _to_wsl(ROOT / 'src/ptp.c'), _to_wsl(ROOT / 'src/memory.c'), '-o', _to_wsl(exe_base),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp_p.returncode, 0, comp_p.stdout + comp_p.stderr)
            run_p = run_cmd([_to_wsl(exe_base)], capture_output=True, text=True, timeout=30)
            return comp_p, run_p

        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i10-', dir=TMP_ROOT) as td:
            d = Path(td)
            hp = d / 'i10.c'
            hp.write_text(harness, encoding='ascii', newline='\n')
            _, run = _compile_and_run_clang(hp, d / 'i10.elf')
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('ITEM10_PASS', run.stdout)
            # Positive control: computing (w*bpp+7u)/8u before w>FX_FS_MAX_ROI MUST trap!
            bad_fn = fn.replace(
                'uint32_t row_bytes=source==1u?count:(w*bpp+7u)/8u;', '', 1
            ).replace(
                'if((source!=1u && source!=2u) || ',
                'uint32_t row_bytes=source==1u?count:(w*bpp+7u)/8u;\n        if((source!=1u && source!=2u) || ', 1,
            )
            hp_bad = d / 'i10_bad.c'
            hp_bad.write_text(harness.replace(fn, bad_fn, 1), encoding='ascii', newline='\n')
            _, run_bad = _compile_and_run_clang(hp_bad, d / 'i10_bad.elf')
            self.assertNotEqual(run_bad.returncode, 0, 'positive control did not trap on unsigned overflow')
        self.assertIn('w>FX_FS_MAX_ROI', full)


if __name__ == '__main__':
    unittest.main()
