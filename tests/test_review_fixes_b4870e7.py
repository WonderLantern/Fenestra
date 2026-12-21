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
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = Path('D:/CodexWork/tmp')
sys.path.insert(0, str(ROOT / 'host'))

import export_sdk  # noqa: E402
import file_io  # noqa: E402
import module_manifest  # noqa: E402
import nor_file  # noqa: E402
from ptp_client import Client  # noqa: E402
from ptp_rtos import RtosDebug  # noqa: E402
from platform_profiles import PROFILES  # noqa: E402


def _to_wsl(p: Path) -> str:
    s = str(p.resolve()).replace('\\', '/')
    return f'/mnt/{s[0].lower()}{s[2:]}'


def _wsl_ready() -> bool:
    if not shutil.which('wsl'):
        return False
    r = subprocess.run(
        ['wsl', '-d', 'ubuntu-noble', '--', 'test', '-f', '/usr/lib/gcc/x86_64-linux-gnu/13/libtsan.so'],
        capture_output=True, timeout=15,
    )
    return r.returncode == 0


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
        'wsl', '-d', 'ubuntu-noble', '--',
        'gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread',
        *san_flags,
        *(extra_defs or []),
        *inc_args,
        _to_wsl(hpath),
        *[_to_wsl(s) for s in sources],
        '-o', _to_wsl(exe),
    ]
    comp = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} failed to COMPILE (rc={comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
    env_prefix = ['setarch', 'x86_64', '-R'] if sanitizer == 'tsan' else []
    run = subprocess.run(
        ['wsl', '-d', 'ubuntu-noble', '--', *env_prefix, _to_wsl(exe)],
        capture_output=True, text=True, timeout=60,
    )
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
        'uint64_t par=fx_translation_probe(UINT64_C(0xa02c54178),FX_TRANSLATE_EL1_READ);',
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
) -> tuple[int, bytes, int]:
    """Compile real src/native_call_a64.S + src/native_rtos.c + src/native_rtos_monitor.c
    for AArch64 and run FX_RTOS_OP_CALL_EXT + FX_RTOS_OP_CALL_EXT_RESULT in Unicorn."""
    import unicorn
    import unicorn.arm64_const as uc

    clang = shutil.which('clang')
    lld = shutil.which('ld.lld')
    nm = shutil.which('llvm-nm') or shutil.which('nm')
    if not (clang and lld and nm):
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
        /* CPACR_EL1 without FPEN=bit20 must revoke without calling ext_target
         * and allow op=10 recovery. */
        if (r == FX_PTP_BUSY && g_rtos.phase == FX_RTOS_REVOKED && g_rtos.closed == 0u && g_callee_hits == 0u) {
            uint8_t q10[4];
            fx_ptp_put32(q10, FX_RTOS_OP_RECOVER);
            uint32_t rn = 0;
            if (fx_rtos_debug(q10, 4u, g_out, &rn) == FX_PTP_OK && g_rtos.phase == FX_RTOS_IDLE)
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
        if mutate_drop_wipe:
            r_text = rtos_src.read_text(encoding='utf-8')
            old_w = 'memset(frame.result,0,sizeof(frame.result));\n        memset(frame.vector_result,0,sizeof(frame.vector_result));'
            assert old_w in r_text
            rtos_src = d / 'native_rtos_bad.c'
            rtos_src.write_text(r_text.replace(old_w, '', 1), encoding='utf-8', newline='\n')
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
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
                harness, 'asan',
            )
            self.assertIn('ITEM1_PASS', res.stdout)
            # FX_PLATFORM_PROFILE=1 path of fx_c110_service_stop(): non-BUSY fx_platform_stop
            # failure MUST still close all s->streams[], while FX_BUSY defers close for retry.
            stop_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/services.c', 'FxResult fx_c110_service_stop(')
            stop_h = f"""
#include "fenestra_c110_services.h"
#include "fenestra_memory.h"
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
            res_p = _compile_run_wsl(d, 'i1_prof', [ROOT / 'src/memory.c'], stop_h, 'asan', extra_defs=['-DFX_PLATFORM_PROFILE=1'])
            self.assertIn('ITEM1_PROFILE_STOP_PASS', res_p.stdout)
            # Positive control: reverting to char file[32] MUST trigger ASan stack-buffer-overflow.
            svc_bad = _make_wsl_services_copy(ROOT / 'src/platform/zr_c110/services.c', d / 'services_bad.c', mutate_overflow=True)
            bad = _compile_run_wsl(
                d, 'i1_bad',
                [svc_bad, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c',
                 ROOT / 'src/memory.c', ROOT / 'src/capacity.c', ROOT / 'src/accounting.c',
                 ROOT / 'src/platform.c', ROOT / 'src/binding_store.c', ROOT / 'src/native_call.c'],
                harness, 'asan', extra_defs=['-Wno-stringop-overflow'], expect_fail=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('stack-buffer-overflow', bad.stderr)

    def test_item2_rtos_ext_result_wsl_and_unicorn_and_host(self) -> None:
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        lines = []
        for target in ('z9_c532', 'z63_c201'):
            src = (ROOT / f'src/platform/{target}/module_session.c').read_text(encoding='utf-8')
            match = [ln.strip() for ln in src.splitlines() if 's->exec.simd_enabled=' in ln]
            self.assertEqual(len(match), 1, target)
            lines.append((target, match[0]))
        harness = f"""
#include <stdint.h>
#include <assert.h>
#include <stdio.h>
#define FX_SDK_SIMD 0x400000u
typedef struct {{ struct {{ struct {{ uint64_t required_capabilities, optional_capabilities; }} module; }} loader; }} Stage;
typedef struct {{ Stage stage; struct {{ uint64_t simd_enabled; }} exec; }} Sess;
static uint64_t eval_z9(uint64_t req, uint64_t opt, uint64_t caps) {{
    Sess ss = {{{{{{{{req, opt}}}}}}, {{0}}}}; Sess *s = &ss;
    {lines[0][1]}
    return s->exec.simd_enabled;
}}
static uint64_t eval_z63(uint64_t req, uint64_t opt, uint64_t caps) {{
    Sess ss = {{{{{{{{req, opt}}}}}}, {{0}}}}; Sess *s = &ss;
    {lines[1][1]}
    return s->exec.simd_enabled;
}}
int main(void) {{
    assert(eval_z9(0u, 0u, FX_SDK_SIMD) == 0u);
    assert(eval_z9(0u, FX_SDK_SIMD, 0u) == 0u);
    assert(eval_z9(0u, FX_SDK_SIMD, FX_SDK_SIMD) == 1u);
    assert(eval_z9(FX_SDK_SIMD, 0u, FX_SDK_SIMD) == 1u);
    assert(eval_z9(FX_SDK_SIMD, 0u, 0u) == 0u);
    assert(eval_z63(0u, 0u, FX_SDK_SIMD) == 0u);
    assert(eval_z63(0u, FX_SDK_SIMD, 0u) == 0u);
    assert(eval_z63(0u, FX_SDK_SIMD, FX_SDK_SIMD) == 1u);
    assert(eval_z63(FX_SDK_SIMD, 0u, FX_SDK_SIMD) == 1u);
    assert(eval_z63(FX_SDK_SIMD, 0u, 0u) == 0u);
    puts("ITEM4_PASS");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i4-', dir=TMP_ROOT) as td:
            res = _compile_run_wsl(Path(td), 'i4_ok', [], harness, 'asan')
            self.assertIn('ITEM4_PASS', res.stdout)

    def test_item5_owner_latch_fault_and_z9_z63_worker_stop(self) -> None:
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        z9_fn = _extract_c_function(ROOT / 'src/platform/z9_c532/menu.c', 'void fx_native_module_fault(')
        z63_fn = _extract_c_function(ROOT / 'src/platform/z63_c201/menu.c', 'void fx_native_module_fault(')
        harness = f"""
#define _DEFAULT_SOURCE
#include "fenestra_platform.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

typedef struct {{ uint32_t stopped; }} FxResident;
typedef struct {{ uint32_t shutdown; }} FxZ9ModuleWorker;
typedef struct {{ uint32_t shutdown; }} FxZ63ModuleWorker;
typedef struct {{
    _Atomic uint32_t modules;
    FxPlatformOwner **owners;
    FxResident **residents;
    FxZ9ModuleWorker **workers;
}} Z9State;
typedef struct {{
    _Atomic uint32_t modules;
    FxPlatformOwner **owners;
    FxResident **residents;
    FxZ63ModuleWorker **workers;
}} Z63State;
static Z9State g_z9;
static Z63State g_z63;
static uint32_t g_wakes;
static void wake_cb(void *ctx) {{ (void)ctx; ++g_wakes; }}
static void fx_resident_request_stop(FxResident *r, uint32_t panic) {{ (void)panic; r->stopped = 1u; }}
static void fx_z9_worker_shutdown(FxZ9ModuleWorker *w) {{ w->shutdown = 1u; }}
static void fx_z63_worker_shutdown(FxZ63ModuleWorker *w) {{ w->shutdown = 1u; }}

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

    /* EL0 workers on both Z9 and Z6III MUST be shut down and woken. */
    z9_fault(&o2, FX_INTEGRITY);
    assert(atomic_load(&o2.phase) == FX_OWNER_FAULT && atomic_load(&o2.first_error) == FX_INTEGRITY);
    assert(w9.shutdown == 1u && g_wakes == 1u);
    /* Repeat call on already-FAULT owner MUST NOT re-wake (no wake storm!). */
    z9_fault(&o2, FX_TIMEOUT);
    assert(atomic_load(&o2.first_error) == FX_INTEGRITY && g_wakes == 1u);
    z63_fault(&o3, FX_IO);
    assert(atomic_load(&o3.phase) == FX_OWNER_FAULT && atomic_load(&o3.first_error) == FX_IO);
    assert(w63.shutdown == 1u && g_wakes == 2u);
    z63_fault(&o3, FX_TIMEOUT);
    assert(g_wakes == 2u);
    assert(fx_owner_latch_fault(&o1, FX_IO) == 0);
    assert(fx_owner_latch_fault(&o2, FX_TIMEOUT) == 2);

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
            res = _compile_run_wsl(Path(td), 'i5_tsan', [], harness, 'tsan')
            self.assertIn('ITEM5_PASS', res.stdout)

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

    def test_item7_native_resources_detach_continues_and_no_double_delete(self) -> None:
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
        if not _wsl_ready():
            self.skipTest('WSL GCC 13 required')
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
        wsl_clang = shutil.which('wsl') and subprocess.run(
            ['wsl', '-d', 'ubuntu-noble', '--', 'which', 'clang'], capture_output=True, text=True, timeout=10
        ).returncode == 0
        req_fn = _extract_c_function(ROOT / 'src/platform/zr_c110/frame_debug.c', 'static uint32_t request(')
        if wsl_clang:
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
            with tempfile.TemporaryDirectory(prefix='fenestra-rfix9-i10-', dir=TMP_ROOT) as td:
                d = Path(td)
                hp = d / 'i10.c'
                hp.write_text(harness, encoding='ascii', newline='\n')
                exe = d / 'i10.elf'
                comp = subprocess.run([
                    'wsl', '-d', 'ubuntu-noble', '--', 'clang', '-std=c11', '-Werror',
                    '-fsanitize=undefined,unsigned-integer-overflow',
                    '-fsanitize-trap=undefined,unsigned-integer-overflow',
                    '-I', _to_wsl(ROOT / 'include'), '-I', _to_wsl(ROOT / 'src'),
                    '-I', _to_wsl(ROOT / 'src/platform/zr_c110'),
                    _to_wsl(hp), _to_wsl(ROOT / 'src/ptp.c'), _to_wsl(ROOT / 'src/memory.c'), '-o', _to_wsl(exe),
                ], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
                run = subprocess.run(['wsl', '-d', 'ubuntu-noble', '--', _to_wsl(exe)],
                                     capture_output=True, text=True, timeout=30)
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
                exe_bad = d / 'i10_bad.elf'
                comp_bad = subprocess.run([
                    'wsl', '-d', 'ubuntu-noble', '--', 'clang', '-std=c11', '-Werror',
                    '-fsanitize=undefined,unsigned-integer-overflow',
                    '-fsanitize-trap=undefined,unsigned-integer-overflow',
                    '-I', _to_wsl(ROOT / 'include'), '-I', _to_wsl(ROOT / 'src'),
                    '-I', _to_wsl(ROOT / 'src/platform/zr_c110'),
                    _to_wsl(hp_bad), _to_wsl(ROOT / 'src/ptp.c'), _to_wsl(ROOT / 'src/memory.c'), '-o', _to_wsl(exe_bad),
                ], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp_bad.returncode, 0, comp_bad.stdout + comp_bad.stderr)
                run_bad = subprocess.run(['wsl', '-d', 'ubuntu-noble', '--', _to_wsl(exe_bad)],
                                         capture_output=True, text=True, timeout=30)
                self.assertNotEqual(run_bad.returncode, 0, 'positive control did not trap on unsigned overflow')
        self.assertIn('w>FX_FS_MAX_ROI', full)


if __name__ == '__main__':
    unittest.main()
