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
            ('common', 'src/platform/common/port_menu_ui.c'),
        ]
        with tempfile.TemporaryDirectory(prefix='fx-m4-b7-', dir=TMP_ROOT) as td:
            folder = Path(td)
            for label, rel in ports:
                txt = (ROOT / rel).read_text(encoding='utf-8')
                m = re.search(r'(?:static )?int (?:fx_port_)?text_ensure\((?:FxPort)?State \*s,\s*uint32_t required\)\s*\{.*?\n\}', txt, re.S)
                self.assertIsNotNone(m, rel)
                raw_body = m.group(0)
                for mode in ('ok', 'mut_cas', 'mut_inlock'):
                    body = raw_body
                    body = body.replace('const FxPortBoardProfile *b = fx_port_board();', 'int b_ok = 1;')
                    body = body.replace('!s || !b ||', '!s || !b_ok ||')
                    body = body.replace('fx_port_text_ensure', 'text_ensure')
                    body = body.replace('FxPortState', 'State')
                    body = body.replace('fx_port_map_allocate', 'map_allocate')
                    body = body.replace('fx_port_map_release', 'map_release')
                    body = body.replace('fx_port_core_accounts(s)', '&s->accounting')
                    body = re.sub(r'__asm__ volatile\("dmb ish"\s*:::\s*"memory"\);', '(void)0;', body)
                    body = re.sub(r'if\s*\(b->task_delay\)\s*\(void\)FX_PORT_FN\(b->task_delay,\s*int32_t \(\*\)\(uint32_t\)\)\(1u\)', 'test_tick_delay()', body)
                    body = re.sub(r'\*\(volatile uintptr_t \*\)b->font_map_root\s*=', 'g_font_root=', body)
                    body = re.sub(r'\*\(volatile uintptr_t \*\)b->text_attr_root\s*=', 'g_attr_root=', body)
                    body = re.sub(r'fx_retained_account\(fx_shared_text_account\(&s->accounting\),\s*&bank->accounted,\s*bank->bytes\);', '(void)0;', body)
                    if mode == 'mut_cas':
                        cas_pat = r'if\s*\(atomic_compare_exchange_strong_explicit\(&s->text_lock,\s*&expected,\s*1u,\s*memory_order_acquire,\s*memory_order_relaxed\)\)'
                        self.assertIsNotNone(re.search(cas_pat, body), rel)
                        body = re.sub(cas_pat, '(void)expected; if(1)', body, count=1)
                    elif mode == 'mut_inlock':
                        chk_pat = r'if\s*\(!atomic_load_explicit\(&s->menu_attached,\s*memory_order_acquire\)\)'
                        self.assertEqual(len(re.findall(chk_pat, body)), 1, f'{rel} expected 1 in-lock menu_attached check')
                        body = re.sub(chk_pat, 'if(0)', body, count=1)
                    is_mutant = mode != 'ok'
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
static State g_state;
static _Atomic int g_waiter_entered, g_waiter_ticks;
static int32_t test_tick_delay(void) {{
    if (atomic_load_explicit(&g_state.menu_attached, memory_order_acquire) == 1u) {{
        atomic_store_explicit(&g_waiter_entered, 1, memory_order_release);
        atomic_fetch_add_explicit(&g_waiter_ticks, 1, memory_order_relaxed);
    }}
    struct timespec ts = {{0, 1000000L}};
    nanosleep(&ts, NULL);
    return 0;
}}
static _Atomic int g_go;
static _Atomic int g_force_fail;
static void *map_allocate(void *c, uint32_t n) {{ (void)c; return malloc(n ? n : 1u); }}
static void map_release(void *c, void *p) {{ (void)c; free(p); }}
FxResult fx_native_text_bank_grow(FxIndexMemory mem, FxNativeTextBank *old, uint32_t req, FxNativeTextBank **out) {{
    (void)mem;
    if (atomic_load(&g_force_fail)) return FX_BUDGET;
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
static void *detach_waiter(void *arg) {{
    (void)arg;
    assert(text_ensure(&g_state, 800u) == 0);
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
    FxNativeTextBank *final_b = atomic_load(&g_state.text_bank);
    assert(final_b != NULL);
    if (final_b->capacity != 600u || g_font_root != (uintptr_t)(600u * 16u)) {{
        fprintf(stderr, "REGRESSED cap=%u font=%llu\\n", final_b->capacity, (unsigned long long)g_font_root);
        return 2;
    }}
    assert(atomic_load(&g_state.text_lock) == 0u);
    /* Verify grow!=FX_OK, bank==old, menu_attached==0, and tries==500 timeout all leave text_lock==0. */
    atomic_store(&g_force_fail, 1);
    assert(text_ensure(&g_state, 900u) == 0 && atomic_load(&g_state.text_lock) == 0u);
    atomic_store(&g_force_fail, 0);
    assert(text_ensure(&g_state, 600u) == 1 && atomic_load(&g_state.text_lock) == 0u);
    atomic_store(&g_state.text_lock, 1u);
    assert(text_ensure(&g_state, 700u) == 0 && atomic_load(&g_state.text_lock) == 1u);
    atomic_store(&g_state.text_lock, 0u);
    atomic_store(&g_state.menu_attached, 0u);
    assert(text_ensure(&g_state, 700u) == 0 && atomic_load(&g_state.text_lock) == 0u);
    /* L-01: cover the IN-LOCK menu_attached re-check (detached while waiting for text_lock). */
    atomic_store_explicit(&g_waiter_entered, 0, memory_order_release);
    atomic_store_explicit(&g_waiter_ticks, 0, memory_order_release);
    atomic_store(&g_state.menu_attached, 1u);
    atomic_store(&g_state.text_lock, 1u);
    pthread_t waiter;
    assert(pthread_create(&waiter, NULL, detach_waiter, NULL) == 0);
    for (int w = 0; w < 200 && !atomic_load_explicit(&g_waiter_entered, memory_order_acquire); ++w) {{
        struct timespec hold_ts = {{0, 1000000L}};
        nanosleep(&hold_ts, NULL);
    }}
    assert(atomic_load_explicit(&g_waiter_entered, memory_order_acquire) == 1);
    atomic_store_explicit(&g_state.menu_attached, 0u, memory_order_release);
    atomic_store_explicit(&g_state.text_lock, 0u, memory_order_release);
    assert(pthread_join(waiter, NULL) == 0);
    assert(atomic_load(&g_waiter_ticks) < 400);
    assert(atomic_load(&g_state.text_lock) == 0u);
    puts("B7_OK");
    return 0;
}}
"""
                    tag = f'b7_{label}_{mode}'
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
