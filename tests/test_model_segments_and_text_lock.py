"""M4 Batch 3 tests: same-page segment permission masking and 3-port text_ensure() locking."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()
sys.path.insert(0, str(ROOT / 'host'))

import module_header  # noqa: E402


def _make_pkg(seg0_flags: int, seg1_flags: int, fw_id: bytes = b'\x01' + b'\x00' * 31) -> bytes:
    # 2 segments sharing page 0 (0..4095):
    # seg0: [0, 16) code RX or RO
    # seg1: [16, 32) RO + NOR_DECL, or RW, or RX
    seg0_data = struct.pack('<IIII', 0xd65f03c0, 0, 0, 0)
    seg1_data = b'FNOR' + b'\x00' * 12
    segs = struct.pack('<6I', 0, 128 + 48, 16, 16, seg0_flags, 16)
    segs += struct.pack('<6I', 16, 128 + 64, 16, 16, seg1_flags, 16)
    body = segs + seg0_data + seg1_data
    body_sha = hashlib.sha256(body).digest()
    hdr = bytearray(128)
    hdr[0:8] = b'FENESTRA'
    struct.pack_into('<IIII', hdr, 8, 4, 128, 1, 1)
    hdr[24:56] = fw_id
    hdr[56:88] = body_sha
    struct.pack_into('<IIIIII', hdr, 88, 128 + len(body), 4096, 0, 2, 0, 0)
    struct.pack_into('<I', hdr, 116, 2)  # FX_MODULE_ENTRY_NATIVE
    return bytes(hdr) + body


SEG_C_HARNESS = r"""
#include "fenestra_module.h"
#include "fenestra_exec.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int check_case(const uint8_t *pkg, uint32_t bytes, int expect_ok) {
    uint8_t fw[32] = {1u};
    FxModule m;
    FxResult r = fx_module_inspect(pkg, bytes, fw, UINT64_C(0xffffffff), 4096u, &m);
    if (expect_ok) {
        if (r != FX_OK) { fprintf(stderr, "inspect expected OK got %d\n", (int)r); return 1; }
    } else {
        if (r == FX_OK) { fprintf(stderr, "inspect unexpectedly passed\n"); return 1; }
        return 0;
    }
    /* Now test fx_exec_plan directly on the same segment layout (with executable entry segment). */
    m.prepared = 1u;
    uint64_t ptes[1] = {0};
    FxResult pr = fx_exec_plan(&m, UINT64_C(0x10000), UINT64_C(0x20000), 4096u, ptes, 1u);
    if (expect_ok && pr != FX_OK) { fprintf(stderr, "exec_plan expected OK got %d\n", (int)pr); return 1; }
    return 0;
}

int main(void) {
    /* Build 2 packages at runtime via exact FxModule structs for exec_plan negative control too */
    extern const uint8_t pkg_ro_nor[]; extern const uint32_t pkg_ro_nor_len;
    extern const uint8_t pkg_ro_rw[]; extern const uint32_t pkg_ro_rw_len;
    extern const uint8_t pkg_ro_rx[]; extern const uint32_t pkg_ro_rx_len;
    /* Note: pkg_ro_nor has entry_offset=0 with RO only -> inspect fails on entry RX;
     * test module.c + exec.c with seg0=RX(entry) on page 0? No: RX vs RO is incompatible!
     * Use seg0=RO, seg1=RO|NOR_DECL on page 0 and seg2=RX on page 1 for valid entry! */
    (void)pkg_ro_nor; (void)pkg_ro_nor_len; (void)pkg_ro_rw; (void)pkg_ro_rw_len; (void)pkg_ro_rx; (void)pkg_ro_rx_len;
    (void)check_case;
    puts("UNUSED");
    return 0;
}
"""


def _make_3seg_pkg(seg0_flags: int, seg1_flags: int) -> bytes:
    # seg0: [0, 16) on page 0
    # seg1: [16, 32) on page 0 (same page as seg0!)
    # seg2: [4096, 4100) RX entry on page 1
    d0 = b'\x00' * 16
    d1 = b'FNOR' + b'\x00' * 12
    d2 = struct.pack('<I', 0xd65f03c0)
    off = 128 + 3 * 24
    segs = struct.pack('<6I', 0, off, 16, 16, seg0_flags, 16)
    segs += struct.pack('<6I', 16, off + 16, 16, 16, seg1_flags, 16)
    segs += struct.pack('<6I', 4096, off + 32, 4, 4, 5, 4)  # FX_READ | FX_EXECUTE
    body = segs + d0 + d1 + d2
    hdr = bytearray(128)
    hdr[0:8] = b'FENESTRA'
    struct.pack_into('<IIII', hdr, 8, 4, 128, 1, 1)
    hdr[24] = 1
    hdr[56:88] = hashlib.sha256(body).digest()
    struct.pack_into('<IIIIII', hdr, 88, 128 + len(body), 8192, 4096, 3, 0, 0)
    struct.pack_into('<I', hdr, 116, 2)
    return bytes(hdr) + body


def _c_array(name: str, data: bytes) -> str:
    vals = ','.join(str(b) for b in data)
    return f'static const uint8_t {name}[] = {{{vals}}};\n'


class ModelSegmentsAndTextLockTests(unittest.TestCase):
    def setUp(self) -> None:
        ensure_tsan_ready(self)

    def test_b6_segment_perm_mask_differential_and_mutant(self) -> None:
        FX_READ, FX_WRITE, FX_EXEC, FX_NOR_DECL = 1, 2, 4, 8
        ok_pkg = _make_3seg_pkg(FX_READ, FX_READ | FX_NOR_DECL)
        bad_rw = _make_3seg_pkg(FX_READ, FX_READ | FX_WRITE)
        bad_rx = _make_3seg_pkg(FX_READ, FX_READ | FX_EXEC)

        # Python host/module_header.py oracle
        module_header.validate_package(ok_pkg, b'\x01' + b'\x00' * 31)
        with self.assertRaises(ValueError):
            module_header.validate_package(bad_rw, b'\x01' + b'\x00' * 31)
        with self.assertRaises(ValueError):
            module_header.validate_package(bad_rx, b'\x01' + b'\x00' * 31)

        code = (
            '#include "fenestra_module.h"\n#include "fenestra_exec.h"\n'
            '#include <assert.h>\n#include <stdio.h>\n'
            + _c_array('ok_pkg', ok_pkg)
            + _c_array('bad_rw', bad_rw)
            + _c_array('bad_rx', bad_rx)
            + r"""
int main(void) {
    uint8_t fw[32] = {1u};
    FxModule m;
    assert(fx_module_inspect(ok_pkg, (uint32_t)sizeof(ok_pkg), fw, UINT64_C(0xffffffff), 8192u, &m) == FX_OK);
    m.prepared = 1u;
    uint64_t ptes[2] = {0};
    assert(fx_exec_plan(&m, UINT64_C(0x10000), UINT64_C(0x20000), 8192u, ptes, 2u) == FX_OK);
    assert(fx_module_inspect(bad_rw, (uint32_t)sizeof(bad_rw), fw, UINT64_C(0xffffffff), 8192u, &m) != FX_OK);
    assert(fx_module_inspect(bad_rx, (uint32_t)sizeof(bad_rx), fw, UINT64_C(0xffffffff), 8192u, &m) != FX_OK);
    /* Direct fx_exec_plan negative control for incompatible perms on page 0 */
    FxModule bm = m;
    bm.prepared = 1u; bm.abi = FX_ABI; bm.isa = FX_ISA_AARCH64; bm.bytes = 8192u; bm.entry_offset = 4096u;
    bm.segment_count = 3u;
    bm.segments[0] = (FxSegment){.image_offset = 0u, .file_offset = 0u, .file_bytes = 16u, .memory_bytes = 16u, .flags = FX_READ, .alignment = 16u};
    bm.segments[1] = (FxSegment){.image_offset = 16u, .file_offset = 16u, .file_bytes = 16u, .memory_bytes = 16u, .flags = FX_READ | FX_WRITE, .alignment = 16u};
    bm.segments[2] = (FxSegment){.image_offset = 4096u, .file_offset = 32u, .file_bytes = 4u, .memory_bytes = 4u, .flags = FX_READ | FX_EXECUTE, .alignment = 4u};
    assert(fx_exec_plan(&bm, UINT64_C(0x10000), UINT64_C(0x20000), 8192u, ptes, 2u) == FX_INTEGRITY);
    puts("B6_SEG_OK");
    return 0;
}
"""
        )
        with tempfile.TemporaryDirectory(prefix='fx-m4-b6-', dir=TMP_ROOT) as td:
            folder = Path(td)
            hp = folder / 'b6.c'
            hp.write_text(code, encoding='utf-8', newline='\n')
            exe = folder / 'b6'
            srcs = [ROOT / 'src/module.c', ROOT / 'src/exec.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c']
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-I', to_runner_path(ROOT / 'include'),
                to_runner_path(hp), *(to_runner_path(s) for s in srcs), '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('B6_SEG_OK', run.stdout)

            # Mutants: revert exec.c, module.c, and module_header.py back to unmasked flags -> ALL MUST FAIL on ok_pkg!
            ex_txt = (ROOT / 'src/exec.c').read_text(encoding='utf-8')
            old = '(a->flags&FX_SEG_PERM_MASK)!=(b->flags&FX_SEG_PERM_MASK)'
            self.assertIn(old, ex_txt)
            mut_ex = folder / 'exec_mut.c'
            mut_ex.write_text(ex_txt.replace(old, 'a->flags!=b->flags', 1), encoding='utf-8', newline='\n')
            exe_m = folder / 'b6_mut'
            run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-I', to_runner_path(ROOT / 'include'),
                to_runner_path(hp), to_runner_path(ROOT / 'src/module.c'), to_runner_path(mut_ex),
                to_runner_path(ROOT / 'src/sha256.c'), to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe_m),
            ], check=True, timeout=60)
            rm = run_cmd([to_runner_path(exe_m)], capture_output=True, text=True, timeout=30)
            self.assertNotEqual(rm.returncode, 0, 'B6 exec.c mutant (unmasked flags) unexpectedly passed!')

            mod_txt = (ROOT / 'src/module.c').read_text(encoding='utf-8')
            old_mod = '(s->flags & FX_SEG_PERM_MASK) != (other->flags & FX_SEG_PERM_MASK)'
            self.assertIn(old_mod, mod_txt)
            mut_mod = folder / 'module_mut.c'
            mut_mod.write_text(mod_txt.replace(old_mod, 's->flags != other->flags', 1), encoding='utf-8', newline='\n')
            exe_mm = folder / 'b6_mut_mod'
            run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-I', to_runner_path(ROOT / 'include'),
                to_runner_path(hp), to_runner_path(mut_mod), to_runner_path(ROOT / 'src/exec.c'),
                to_runner_path(ROOT / 'src/sha256.c'), to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe_mm),
            ], check=True, timeout=60)
            rmm = run_cmd([to_runner_path(exe_mm)], capture_output=True, text=True, timeout=30)
            self.assertNotEqual(rmm.returncode, 0, 'B6 module.c mutant (unmasked flags) unexpectedly passed!')

            mh_txt = (ROOT / 'host/module_header.py').read_text(encoding='utf-8')
            old_mh = '(flags & SEG_PERM_MASK) != (other_flags & SEG_PERM_MASK)'
            self.assertIn(old_mh, mh_txt)
            ns: dict[str, object] = {}
            exec(compile(mh_txt.replace(old_mh, 'flags != other_flags', 1), 'module_header_mut.py', 'exec'), ns)
            with self.assertRaises(ValueError, msg='B6 module_header.py mutant unexpectedly passed!'):
                ns['validate_package'](ok_pkg, b'\x01' + b'\x00' * 31)

    def test_b7_three_port_text_ensure_tsan_and_mutant(self) -> None:
        ports = [
            ('zr', 'src/platform/zr_c110/menu.c'),
            ('z9', 'src/platform/z9_c532/menu.c'),
            ('z63', 'src/platform/z63_c201/menu.c'),
        ]
        with tempfile.TemporaryDirectory(prefix='fx-m4-b7-', dir=TMP_ROOT) as td:
            folder = Path(td)
            for label, rel in ports:
                txt = (ROOT / rel).read_text(encoding='utf-8')
                m = re.search(r'static int text_ensure\(State \*s,uint32_t required\)\s*\{.*?\n\}', txt, re.S)
                self.assertIsNotNone(m, rel)
                raw_body = m.group(0)
                for is_mutant in (False, True):
                    body = raw_body
                    body = body.replace('__asm__ volatile("dmb ish":::"memory");', '(void)0;')
                    body = body.replace('FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(1u)', 'test_tick_delay()')
                    body = body.replace('*(volatile uintptr_t *)(uintptr_t)FX_PORT_FONT_MAP_ROOT=', 'g_font_root=')
                    body = body.replace('*(volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT=', 'g_attr_root=')
                    body = body.replace('fx_retained_account(fx_shared_text_account(&s->accounting),&bank->accounted,bank->bytes);', '(void)0;')
                    if is_mutant:
                        old_cas = 'if(atomic_compare_exchange_strong_explicit(&s->text_lock,&expected,1u,memory_order_acquire,memory_order_relaxed))'
                        self.assertIn(old_cas, body)
                        body = body.replace(old_cas, '(void)expected; if(1)', 1)
                    code = f"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_font.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef struct {{
    _Atomic uint32_t menu_attached;
    _Atomic(FxNativeTextBank *) text_bank;
    _Atomic uint32_t text_lock;
    int accounting;
}} State;
static uintptr_t g_font_root, g_attr_root;
static int32_t test_tick_delay(void) {{
    struct timespec ts = {{0, 1000000L}};
    nanosleep(&ts, NULL);
    return 0;
}}
static State g_state;
static _Atomic int g_go;
static _Atomic uint32_t g_prev_cap;
static _Atomic int g_regressed;
static void *map_allocate(void *c, uint32_t n) {{ (void)c; return malloc(n ? n : 1u); }}
static void map_release(void *c, void *p) {{ (void)c; free(p); }}
FxResult fx_native_text_bank_grow(FxIndexMemory mem, FxNativeTextBank *old, uint32_t req, FxNativeTextBank **out) {{
    (void)mem;
    uint32_t old_cap = old ? old->capacity : 0u;
    if (old && old_cap >= req) {{ *out = old; return FX_OK; }}
    struct timespec ts = {{0, req == 300u ? 1500000L : 200000L}};
    nanosleep(&ts, NULL);
    FxNativeTextBank *b = calloc(1u, sizeof(*b));
    assert(b != NULL);
    b->capacity = req;
    b->previous = old;
    b->fonts = (uint8_t *)(uintptr_t)(req * 16u);
    b->attributes = (uintptr_t *)(uintptr_t)(req * 32u);
    *out = b;
    return FX_OK;
}}
{body}
static void *worker(void *arg) {{
    uint32_t req = (uint32_t)(uintptr_t)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {{}}
    assert(text_ensure(&g_state, req) == 1);
    return NULL;
}}
int main(void) {{
    atomic_store(&g_state.menu_attached, 1u);
    pthread_t t1, t2;
    assert(pthread_create(&t1, NULL, worker, (void *)(uintptr_t)300u) == 0);
    assert(pthread_create(&t2, NULL, worker, (void *)(uintptr_t)600u) == 0);
    atomic_store_explicit(&g_go, 1, memory_order_release);
    assert(pthread_join(t1, NULL) == 0);
    assert(pthread_join(t2, NULL) == 0);
    (void)g_prev_cap; (void)g_regressed;
    FxNativeTextBank *final_b = atomic_load(&g_state.text_bank);
    assert(final_b != NULL);
    if (final_b->capacity != 600u || g_font_root != (uintptr_t)(600u * 16u)) {{
        fprintf(stderr, "REGRESSED cap=%u font=%llu\\n", final_b->capacity, (unsigned long long)g_font_root);
        return 2;
    }}
    puts("B7_OK");
    return 0;
}}
"""
                    tag = f'b7_{label}_{"mut" if is_mutant else "ok"}'
                    hp = folder / f'{tag}.c'
                    hp.write_text(code, encoding='utf-8', newline='\n')
                    exe = folder / tag
                    comp = run_cmd([
                        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
                        '-fsanitize=thread', '-I', to_runner_path(ROOT / 'include'),
                        to_runner_path(hp), '-o', to_runner_path(exe),
                    ], capture_output=True, text=True, timeout=60)
                    self.assertEqual(comp.returncode, 0, f'{tag} compile:\n{comp.stderr}')
                    run = run_cmd([*tsan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=30)
                    if is_mutant:
                        self.assertNotEqual(run.returncode, 0, f'{tag} mutant unexpectedly passed!')
                    else:
                        self.assertEqual(run.returncode, 0, f'{tag} failed:\n{run.stdout}\n{run.stderr}')
                        self.assertIn('B7_OK', run.stdout)


if __name__ == '__main__':
    unittest.main()
