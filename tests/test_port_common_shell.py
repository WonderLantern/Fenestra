"""Tier-1 direct host/WSL sanitizer tests for src/platform/common/ shell modules.

Compiles unmodified C translation units from src/platform/common/ directly
under host/WSL GCC ASan+UBSan (and TSan for concurrent state/lifecycle shells)
with zero regex source slicing and zero private host paths.
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT') or Path(__file__).resolve().parents[1]).resolve()
COMMON = ROOT / 'src/platform/common'
TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    *,
    mode: str = 'asan',
    extra_inc: list[Path] | None = None,
    extra_defs: list[str] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    flags = (
        ['-fsanitize=thread', '-pthread']
        if mode == 'tsan'
        else ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
    )
    inc_flags: list[str] = []
    for inc in (extra_inc or []):
        inc_flags.extend(['-I', to_runner_path(inc)])
    inc_flags.extend([
        '-I', to_runner_path(COMMON),
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
    ])
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        *flags,
        *(extra_defs or []),
        *inc_flags,
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if mode == 'tsan' else asan_exec_prefix()
    res = run_cmd([*prefix, to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class PortCommonShellSanitizerTests(unittest.TestCase):
    def test_port_address_space_contract_and_poisoning_asan(self) -> None:
        ensure_gcc_ready(self)
        src = COMMON / 'port_address_space.c'
        self.assertTrue(src.is_file(), f'missing {src}')
        harness = r'''
#define _GNU_SOURCE
#include "port_common.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

typedef struct {
    int fail_after;
    int calls;
    uint64_t forced_pa;
    int use_forced_pa;
} ProbeCtx;

static int probe_fn(void *ctx, uintptr_t va, uint32_t flags) {
    (void)va;
    (void)flags;
    ProbeCtx *p = (ProbeCtx *)ctx;
    ++p->calls;
    if (p->fail_after > 0 && p->calls >= p->fail_after) return 0;
    return 1;
}

static int resolve_fn(void *ctx, uintptr_t va, uint32_t flags, uint64_t *pa) {
    (void)flags;
    ProbeCtx *p = (ProbeCtx *)ctx;
    ++p->calls;
    if (p->fail_after > 0 && p->calls >= p->fail_after) return 0;
    *pa = p->use_forced_pa ? p->forced_pa : (uint64_t)va;
    return 1;
}

int main(void) {
    /* Allocate page-aligned table pool strictly inside 39-bit VA range. */
    size_t pool_bytes = 8u * 4096u;
    void *pool = mmap(NULL, pool_bytes, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    assert(pool != MAP_FAILED);
    uintptr_t limit = (uintptr_t)(UINT64_C(1) << 39);
    assert((uintptr_t)pool < limit - pool_bytes);

    FxPortAddressSpace sp;
    memset(&sp, 0, sizeof(sp));
    ProbeCtx ctx = {0, 0, 0, 0};

    /* 1. Argument validation on init */
    assert(fx_port_space_init(NULL, pool, 4u, &ctx, probe_fn) == FX_ARGUMENT);
    assert(fx_port_space_init(&sp, NULL, 4u, &ctx, probe_fn) == FX_ARGUMENT);
    assert(fx_port_space_init(&sp, (uint8_t *)pool + 8u, 4u, &ctx, probe_fn) == FX_ARGUMENT);
    assert(fx_port_space_init(&sp, pool, 2u, &ctx, probe_fn) == FX_ARGUMENT);
    assert(fx_port_space_init(&sp, pool, FX_PORT_TABLES + 1u, &ctx, probe_fn) == FX_ARGUMENT);
    assert(fx_port_space_init(&sp, pool, 4u, &ctx, NULL) == FX_ARGUMENT);

    /* 2. Overlap between FxPortAddressSpace struct and table pool rejected */
    assert(fx_port_space_init((FxPortAddressSpace *)pool, pool, 4u, &ctx, probe_fn) == FX_ARGUMENT);

    /* 3. Read-only probe failure MUST NOT zero any byte of pool */
    memset(pool, 0xA5, 4 * 4096);
    ctx.fail_after = 3;
    ctx.calls = 0;
    assert(fx_port_space_init(&sp, pool, 4u, &ctx, probe_fn) == FX_CAPABILITY);
    for (size_t i = 0; i < 4 * 4096; ++i) assert(((uint8_t *)pool)[i] == 0xA5);

    /* 4. Valid init zeroes pool and rejects double init with FX_BUSY */
    ctx.fail_after = 0;
    ctx.calls = 0;
    assert(fx_port_space_init(&sp, pool, 6u, &ctx, probe_fn) == FX_OK);
    assert(sp.used == 1u && sp.capacity == 6u && sp.sealed == 0u);
    assert(fx_port_space_init(&sp, pool, 6u, &ctx, probe_fn) == FX_BUSY);

    /* 5. Map validation: W^X, missing READ, unknown flag, pool USER/EXEC overlap */
    uintptr_t va_base = 0x10000000u;
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_WRITE) == FX_ARGUMENT);
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_WRITE | FX_PORT_MAP_EXECUTE) == FX_ARGUMENT);
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_READ | 32u) == FX_ARGUMENT);
    assert(fx_port_space_map(&sp, va_base + 1u, 4096u, FX_PORT_MAP_READ) == FX_ARGUMENT);
    assert(fx_port_space_map(&sp, (uintptr_t)pool, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_USER) == FX_CAPABILITY);
    assert(fx_port_space_map(&sp, (uintptr_t)pool, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_EXECUTE) == FX_CAPABILITY);

    /* 6. Valid mappings: kernel RO-X, user RW, user RX */
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_EXECUTE) == FX_OK);
    assert(fx_port_space_map(&sp, va_base + 4096u, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_WRITE | FX_PORT_MAP_USER) == FX_OK);
    assert(fx_port_space_map(&sp, va_base + 8192u, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_EXECUTE | FX_PORT_MAP_USER) == FX_OK);

    /* Check PTE attributes directly in L3 leaf table */
    uint64_t *l0 = sp.tables[0];
    uint64_t *l1 = (uint64_t *)(uintptr_t)(l0[(va_base >> 30) & 511u] & UINT64_C(0x0000fffffffff000));
    uint64_t *l2 = (uint64_t *)(uintptr_t)(l1[(va_base >> 21) & 511u] & UINT64_C(0x0000fffffffff000));
    uint64_t pte_krx = l2[(va_base >> 12) & 511u];
    uint64_t pte_urw = l2[((va_base + 4096u) >> 12) & 511u];
    uint64_t pte_urx = l2[((va_base + 8192u) >> 12) & 511u];
    assert((pte_krx & (UINT64_C(1) << 53)) == 0u);  /* PXN cleared */
    assert((pte_krx & (UINT64_C(1) << 54)) != 0u);  /* UXN set */
    assert((pte_urw & (UINT64_C(1) << 53)) != 0u);  /* PXN set */
    assert((pte_urw & (UINT64_C(1) << 54)) != 0u);  /* UXN set */
    assert((pte_urw & (UINT64_C(1) << 6)) != 0u);   /* AP[1] USER */
    assert((pte_urx & (UINT64_C(1) << 54)) == 0u);  /* UXN cleared */
    assert((pte_urx & (UINT64_C(1) << 53)) != 0u);  /* PXN set */

    /* 7. Seal succeeds once, blocks subsequent map and double seal */
    uintptr_t root = 0u;
    assert(fx_port_space_seal(&sp, &root) == FX_OK);
    assert(root == (uintptr_t)pool);
    assert(fx_port_space_seal(&sp, &root) == FX_STATE);
    assert(fx_port_space_map(&sp, va_base + 12288u, 4096u, FX_PORT_MAP_READ) == FX_STATE);

    /* 8. Duplicate mapping poisons space (FX_INTEGRITY -> seal returns FX_STATE) */
    memset(&sp, 0, sizeof(sp));
    assert(fx_port_space_init(&sp, pool, 6u, &ctx, probe_fn) == FX_OK);
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_READ) == FX_OK);
    assert(fx_port_space_map(&sp, va_base, 4096u, FX_PORT_MAP_READ) == FX_INTEGRITY);
    assert(fx_port_space_seal(&sp, &root) == FX_STATE);

    /* 9. Mid-range resolve failure poisons unpublished space */
    memset(&sp, 0, sizeof(sp));
    ctx.fail_after = 0;
    assert(fx_port_space_init(&sp, pool, 6u, &ctx, probe_fn) == FX_OK);
    ctx.fail_after = 2;
    ctx.calls = 0;
    assert(fx_port_space_map_resolved(&sp, va_base, 8192u, FX_PORT_MAP_READ, resolve_fn) == FX_CAPABILITY);
    assert(fx_port_space_seal(&sp, &root) == FX_STATE);

    /* 10. Table pool exhaustion (capacity=3: L0+L1+L2 for first 2MiB; second 2MiB needs 4th table) */
    memset(&sp, 0, sizeof(sp));
    ctx.fail_after = 0;
    assert(fx_port_space_init(&sp, pool, 3u, &ctx, probe_fn) == FX_OK);
    assert(fx_port_space_map(&sp, 0x10000000u, 4096u, FX_PORT_MAP_READ) == FX_OK);
    assert(fx_port_space_map(&sp, 0x10200000u, 4096u, FX_PORT_MAP_READ) == FX_BUDGET);
    assert(fx_port_space_seal(&sp, &root) == FX_STATE);

    munmap(pool, pool_bytes);
    puts("PORT_SPACE_ASAN_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx-pspace-', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'test_port_space',
                [src, ROOT / 'src/memory.c'],
                harness,
                mode='asan',
            )
            self.assertIn('PORT_SPACE_ASAN_PASS', out)

    def test_port_task_contract_and_fault_injection_asan(self) -> None:
        ensure_gcc_ready(self)
        src = COMMON / 'port_task.c'
        self.assertTrue(src.is_file(), f'missing {src}')
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
extern uintptr_t mock_task_create_addr;
extern uintptr_t mock_task_resume_addr;
extern uintptr_t mock_task_delay_addr;
#define FX_PORT_TASK_CREATE (mock_task_create_addr)
#define FX_PORT_TASK_RESUME (mock_task_resume_addr)
#define FX_PORT_TASK_DELAY  (mock_task_delay_addr)
#endif
'''
        harness = r'''
#include "port_common.h"
#include "port_hal.h"
#include "fenestra_module.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    uint32_t attributes, reserved;
    uintptr_t context, entry;
    uint32_t priority, reserved2;
    uint64_t stack_bytes;
    uintptr_t stack;
    uint32_t processor, affinity;
} MockTask;

static int32_t g_create_rc = 7;
static int32_t g_resume_rc = 0;
static int32_t g_delay_fail_at = 0;
static uint32_t g_delay_calls = 0;
static uint32_t g_delay_sum = 0;
static uint32_t g_delay_max_step = 0;
static MockTask g_last_task;
static int32_t g_last_resume_id = -1;

int32_t mock_task_create(const void *t) {
    memcpy(&g_last_task, t, sizeof(g_last_task));
    return g_create_rc;
}
int32_t mock_task_resume(int32_t id) {
    g_last_resume_id = id;
    return g_resume_rc;
}
int32_t mock_task_delay(uint32_t ticks) {
    ++g_delay_calls;
    if (g_delay_fail_at && (int32_t)g_delay_calls == g_delay_fail_at) return -1;
    g_delay_sum += ticks;
    if (ticks > g_delay_max_step) g_delay_max_step = ticks;
    return 0;
}
uintptr_t mock_task_create_addr = (uintptr_t)mock_task_create;
uintptr_t mock_task_resume_addr = (uintptr_t)mock_task_resume;
uintptr_t mock_task_delay_addr  = (uintptr_t)mock_task_delay;
static FxPortBoardProfile g_task_board;
const FxPortBoardProfile *fx_port_board(void) {
    g_task_board.task_create = mock_task_create_addr;
    g_task_board.task_resume = mock_task_resume_addr;
    g_task_board.task_delay  = mock_task_delay_addr;
    return &g_task_board;
}

__attribute__((aligned(16))) static void dummy_entry(void *arg) { (void)arg; }

int main(void) {
    static _Alignas(16) uint8_t stack[8192];
    FxPortTaskScope s;
    memset(&s, 0, sizeof(s));

    /* 1. Argument boundary checks */
    assert(fx_port_task_start(NULL, dummy_entry, NULL, stack, sizeof(stack)) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, NULL, NULL, stack, sizeof(stack)) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, dummy_entry, NULL, NULL, sizeof(stack)) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, dummy_entry, NULL, stack + 1, 4096u) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, dummy_entry, NULL, stack, 4095u) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, dummy_entry, NULL, stack, 4096u + 4u) == FX_ARGUMENT);
    assert(fx_port_task_start(&s, dummy_entry, NULL, stack, FX_MODULE_STACK_MAX + 16u) == FX_ARGUMENT);
    assert(fx_port_task_start_ex(&s, dummy_entry, NULL, stack, sizeof(stack), 0u, 1u, UINT32_MAX) == FX_ARGUMENT);
    assert(fx_port_task_start_ex(&s, dummy_entry, NULL, stack, sizeof(stack), 256u, 1u, UINT32_MAX) == FX_ARGUMENT);
    assert(fx_port_task_start_ex(&s, dummy_entry, NULL, stack, sizeof(stack), 28u, 4u, UINT32_MAX) == FX_ARGUMENT);

    /* 2. TASK_CREATE failure */
    g_create_rc = -5;
    assert(fx_port_task_start(&s, dummy_entry, (void *)0x1234, stack, sizeof(stack)) == FX_IO);
    assert(s.phase == FX_PORT_TASK_FAILED && s.native_error == (uint32_t)-5 && s.id == -1);
    assert(fx_port_task_start(&s, dummy_entry, NULL, stack, sizeof(stack)) == FX_BUSY);

    /* 3. TASK_RESUME failure */
    memset(&s, 0, sizeof(s));
    g_create_rc = 11;
    g_resume_rc = -9;
    assert(fx_port_task_start(&s, dummy_entry, (void *)0x5678, stack, sizeof(stack)) == FX_IO);
    assert(s.phase == FX_PORT_TASK_FAILED && s.id == 11 && g_last_resume_id == 11);

    /* 4. Healthy start & default parameters */
    memset(&s, 0, sizeof(s));
    g_create_rc = 42;
    g_resume_rc = 0;
    int ctx_val = 99;
    assert(fx_port_task_start(&s, dummy_entry, &ctx_val, stack, sizeof(stack)) == FX_OK);
    assert(s.phase == FX_PORT_TASK_RUNNING && s.id == 42);
    assert(g_last_task.context == (uintptr_t)&ctx_val);
    assert(g_last_task.entry == (uintptr_t)dummy_entry);
    assert(g_last_task.priority == 28u && g_last_task.processor == 1u && g_last_task.affinity == UINT32_MAX);
    assert(g_last_task.stack == (uintptr_t)stack && g_last_task.stack_bytes == sizeof(stack));
    assert(fx_port_task_start(&s, dummy_entry, &ctx_val, stack, sizeof(stack)) == FX_BUSY);

    /* 5. Delay chunking + fault propagation */
    assert(fx_port_task_delay_ticks(0u) == FX_ARGUMENT);
    g_delay_calls = 0; g_delay_sum = 0; g_delay_max_step = 0; g_delay_fail_at = 0;
    assert(fx_port_task_delay_ticks(2500u) == FX_OK);
    assert(g_delay_calls == 3u && g_delay_sum == 2500u && g_delay_max_step == 1000u);

    g_delay_calls = 0; g_delay_sum = 0; g_delay_fail_at = 2;
    assert(fx_port_task_delay_ticks(2500u) == FX_IO);
    assert(g_delay_calls == 2u && g_delay_sum == 1000u);

    puts("PORT_TASK_ASAN_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx-ptask-', dir=TMP_ROOT) as td:
            inc = Path(td) / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(
                Path(td),
                'test_port_task',
                [src],
                harness,
                mode='asan',
                extra_inc=[inc],
            )
            self.assertIn('PORT_TASK_ASAN_PASS', out)

    def test_port_card_and_module_stage_canary_and_close_fault_asan(self) -> None:
        ensure_gcc_ready(self)
        card_c = COMMON / 'port_card.c'
        stage_c = COMMON / 'port_module_stage.c'
        self.assertTrue(card_c.is_file() and stage_c.is_file())
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
int32_t mock_card_open(const char *p, uint32_t f, uint32_t a);
uint32_t mock_card_read(int32_t fd, void *dst, uint32_t bytes, uint32_t *done);
uint32_t mock_card_close(int32_t fd);
uint32_t mock_card_unlink(const char *p);
uint32_t mock_card_dir_open(const char *p, int32_t *fd);
uint32_t mock_card_dir_next(int32_t fd, void *buf);
uint32_t mock_card_rename(const char *a, const char *b);
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_PORT_CARD_OPEN     ((uintptr_t)mock_card_open)
#define FX_PORT_CARD_READ     ((uintptr_t)mock_card_read)
#define FX_PORT_CARD_CLOSE    ((uintptr_t)mock_card_close)
#define FX_PORT_CARD_UNLINK   ((uintptr_t)mock_card_unlink)
#define FX_PORT_CARD_DIR_OPEN ((uintptr_t)mock_card_dir_open)
#define FX_PORT_CARD_DIR_NEXT ((uintptr_t)mock_card_dir_next)
#define FX_PORT_CARD_RENAME   ((uintptr_t)mock_card_rename)
#define FX_PORT_TARGET_IDENTITY { \
    0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe, \
    0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe,0xca,0xfe,0xba,0xbe }
#endif
'''
        harness = r'''
#include "port_common.h"
#include "fenestra_port_services.h"
#include "platform_port_profile.h"
#include "fenestra_memory.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t g_file_data[512];
static uint32_t g_file_len = 256u;
static uint32_t g_file_pos = 0u;
static int g_fd_open = 0;
static int g_inject_overread = 0;
static int g_inject_close_err = 0;

int32_t mock_card_open(const char *p, uint32_t f, uint32_t a) {
    (void)p; (void)f; (void)a;
    if (g_fd_open) return -1;
    g_fd_open = 1;
    g_file_pos = 0u;
    return 10;
}
uint32_t mock_card_read(int32_t fd, void *dst, uint32_t bytes, uint32_t *done) {
    if (fd != 10 || !g_fd_open) { *done = 0u; return 1u; }
    if (g_inject_overread) { *done = bytes + 1u; return 0u; }
    uint32_t rem = g_file_pos < g_file_len ? (g_file_len - g_file_pos) : 0u;
    uint32_t n = rem < bytes ? rem : bytes;
    if (n) memcpy(dst, g_file_data + g_file_pos, n);
    g_file_pos += n;
    *done = n;
    return 0u;
}
uint32_t mock_card_close(int32_t fd) {
    if (fd != 10 || !g_fd_open) return 1u;
    g_fd_open = 0;
    return g_inject_close_err ? UINT32_C(0x80000001) : 0u;
}
uint32_t mock_card_unlink(const char *p) { (void)p; return 0u; }
uint32_t mock_card_dir_open(const char *p, int32_t *fd) { (void)p; *fd = -1; return UINT32_C(0x80000010); }
uint32_t mock_card_dir_next(int32_t fd, void *buf) { (void)fd; (void)buf; return UINT32_C(0x80000030); }
uint32_t mock_card_rename(const char *a, const char *b) { (void)a; (void)b; return 0u; }
static const FxPortBoardProfile g_board = {
    .boot_drive = (uint32_t)(uint8_t)FX_TARGET_BOOT_DRIVE,
    .module_identity = FX_PORT_TARGET_IDENTITY,
    .card_open = FX_PORT_CARD_OPEN, .card_read = FX_PORT_CARD_READ, .card_close = FX_PORT_CARD_CLOSE,
    .card_unlink = FX_PORT_CARD_UNLINK, .card_dir_open = FX_PORT_CARD_DIR_OPEN,
    .card_dir_next = FX_PORT_CARD_DIR_NEXT, .card_rename = FX_PORT_CARD_RENAME,
};
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { return mock_card_open(p, f, a); }
uint32_t fx_port_raw_card_unlink(const char *p) { return mock_card_unlink(p); }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { return mock_card_dir_open(p, fd); }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { return mock_card_dir_next(fd, buf); }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { return mock_card_rename(a, b); }
FxResult fx_extensions_stop(FxPlatformOwner *o, uint32_t p) { (void)o; (void)p; return FX_OK; }

int main(void) {
    FxTextFiles files;
    FxPortCardScope scope;
    memset(&scope, 0, sizeof(scope));
    assert(fx_port_card_files(&files, &scope) == FX_OK);

    /* 1. Strict module path whitelist */
    assert(files.open(files.context, "B:\\FENESTRA\\demo.wlm", FX_TEXT_READ) < 0);
    assert(files.open(files.context, "A:\\FENESTRA\\DEMO.WLM", FX_TEXT_READ) < 0);
    assert(files.open(files.context, "A:\\FENESTRA\\../x.wlm", FX_TEXT_READ) < 0);
    assert(files.open(files.context, "A:\\FENESTRA\\demo.txt", FX_TEXT_READ) < 0);
    assert(files.open(files.context, "A:\\FENESTRA\\demo.wlm", FX_TEXT_CREATE) < 0);

    /* 2. Valid open -> read -> close, then reuse works */
    memset(g_file_data, 0x5A, sizeof(g_file_data));
    int32_t fd = files.open(files.context, "A:\\FENESTRA\\demo.wlm", FX_TEXT_READ);
    assert(fd == 10);
    assert(files.open(files.context, "A:\\FENESTRA\\demo.wlm", FX_TEXT_READ) < 0); /* double open blocked */
    uint8_t buf[64];
    uint32_t done = 0u;
    assert(files.read(files.context, fd, buf, sizeof(buf), &done) == 0u && done == 64u);
    assert(files.close(files.context, fd) == 0u);
    assert(fx_port_card_files(&files, &scope) == FX_OK);

    /* 3. Overread (done > bytes) poisons scope as uncertain */
    g_inject_overread = 1;
    fd = files.open(files.context, "A:\\FENESTRA\\demo.wlm", FX_TEXT_READ);
    assert(fd == 10);
    assert(files.read(files.context, fd, buf, 16u, &done) != 0u);
    assert(scope.uncertain == 1u);
    assert(files.close(files.context, fd) != 0u); /* poisoned scope refuses further ops */
    assert(fx_port_card_files(&files, &scope) == FX_BUSY);
    g_inject_overread = 0;
    g_fd_open = 0;

    /* 4. Close error poisons scope and propagates FX_CLOSE through fx_port_module_stage */
    static FxPortModuleStage st;
    static uint8_t fbuf[512];
    static uint8_t pkg[512];
    static _Alignas(4096) uint8_t img[4096];
    memset(&st, 0, sizeof(st));

    /* Reject overlap and mismatched paths before attempting */
    assert(fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/demo.wlm",
        256u, NULL, FX_SDK_QUERY, fbuf, 257u, fbuf + 10u, 256u, img, 4096u, 100u) == FX_ARGUMENT);
    assert(fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/other.wlm",
        256u, NULL, FX_SDK_QUERY, fbuf, 257u, pkg, 256u, img, 4096u, 100u) == FX_ARGUMENT);
    assert(st.attempted == 0u);

    /* Close error during module staging MUST return FX_CLOSE, and second call FX_BUSY */
    g_inject_close_err = 1;
    g_file_len = 256u;
    FxResult r = fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/demo.wlm",
        256u, NULL, FX_SDK_QUERY, fbuf, 257u, pkg, 256u, img, 4096u, 100u);
    assert(r == FX_CLOSE);
    assert(st.attempted == 1u && st.native.uncertain == 1u);
    assert(fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/demo.wlm",
        256u, NULL, FX_SDK_QUERY, fbuf, 257u, pkg, 256u, img, 4096u, 100u) == FX_BUSY);

    /* 5. Real .wlm v2 package: canary FX_PORT_TARGET_IDENTITY matches (FX_OK),
     *    while mismatched target SHA is rejected (FX_CAPABILITY). */
    g_inject_close_err = 0;
    const uint8_t canary_id[32] = FX_PORT_TARGET_IDENTITY;
    uint8_t wrong_id[32];
    memset(wrong_id, 0x11, sizeof(wrong_id));

    /* Build valid 160-byte v2 .wlm package (128B header + 24B segment + 8B code) */
    memset(g_file_data, 0, sizeof(g_file_data));
    memcpy(g_file_data + 0u, "FENESTRA", 8u);
    uint32_t u32v;
    u32v = 2u;     memcpy(g_file_data + 8u, &u32v, 4u);    /* version=2 */
    u32v = 128u;   memcpy(g_file_data + 12u, &u32v, 4u);   /* header_bytes=128 */
    u32v = FX_ABI; memcpy(g_file_data + 16u, &u32v, 4u);   /* abi */
    u32v = FX_ISA_AARCH64; memcpy(g_file_data + 20u, &u32v, 4u);
    u32v = 160u;   memcpy(g_file_data + 88u, &u32v, 4u);   /* package_size */
    u32v = 4096u;  memcpy(g_file_data + 92u, &u32v, 4u);   /* image_bytes */
    u32v = 0u;     memcpy(g_file_data + 96u, &u32v, 4u);   /* entry_offset */
    u32v = 1u;     memcpy(g_file_data + 100u, &u32v, 4u);  /* segment_count */
    u32v = 0u;     memcpy(g_file_data + 104u, &u32v, 4u);  /* relocation_count */
    uint64_t req_caps = FX_SDK_QUERY;
    memcpy(g_file_data + 108u, &req_caps, 8u);
    u32v = FX_MODULE_ENTRY_SERVICES; memcpy(g_file_data + 116u, &u32v, 4u);
    /* Segment 0 at offset 128: image_offset=0, file_offset=152, file_bytes=8, mem=4096, RX, align=4096 */
    u32v = 0u;     memcpy(g_file_data + 128u, &u32v, 4u);
    u32v = 152u;   memcpy(g_file_data + 132u, &u32v, 4u);
    u32v = 8u;     memcpy(g_file_data + 136u, &u32v, 4u);
    u32v = 4096u;  memcpy(g_file_data + 140u, &u32v, 4u);
    u32v = FX_READ | FX_EXECUTE; memcpy(g_file_data + 144u, &u32v, 4u);
    u32v = 4096u;  memcpy(g_file_data + 148u, &u32v, 4u);
    /* 8B payload (AArch64 ret + nop) */
    u32v = UINT32_C(0xd65f03c0); memcpy(g_file_data + 152u, &u32v, 4u);
    u32v = UINT32_C(0xd503201f); memcpy(g_file_data + 156u, &u32v, 4u);
    /* Body SHA-256 over bytes 128..160 */
    uint8_t body_sha[32];
    fx_sha256(g_file_data + 128u, 32u, body_sha);
    memcpy(g_file_data + 56u, body_sha, 32u);
    g_file_len = 160u;

    /* 5a. Wrong target SHA -> MUST fail FX_CAPABILITY */
    memcpy(g_file_data + 24u, wrong_id, 32u);
    memset(&st, 0, sizeof(st));
    assert(fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/demo.wlm",
        160u, NULL, FX_SDK_QUERY, fbuf, 161u, pkg, 160u, img, 4096u, 100u) == FX_CAPABILITY);

    /* 5b. Canary FX_PORT_TARGET_IDENTITY -> MUST succeed FX_OK */
    memcpy(g_file_data + 24u, canary_id, 32u);
    memset(&st, 0, sizeof(st));
    assert(fx_port_module_stage(&st, "A:\\FENESTRA\\demo.wlm", "FENESTRA/demo.wlm",
        160u, NULL, FX_SDK_QUERY, fbuf, 161u, pkg, 160u, img, 4096u, 100u) == FX_OK);
    assert(st.loader.module.bytes == 4096u && st.loader.module.segment_count == 1u);

    puts("PORT_CARD_STAGE_ASAN_PASS");
    return 0;
}
'''
        srcs = [
            card_c, stage_c,
            ROOT / 'src/file_card.c', ROOT / 'src/card.c', ROOT / 'src/exec.c',
            ROOT / 'src/loader.c', ROOT / 'src/module.c', ROOT / 'src/runtime.c',
            ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c', ROOT / 'src/services.c',
            ROOT / 'src/accounting.c', ROOT / 'src/capacity.c', ROOT / 'src/native_call.c',
            ROOT / 'src/slot_pool.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx-pcard-', dir=TMP_ROOT) as td:
            inc = Path(td) / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(
                Path(td),
                'test_port_card_stage',
                srcs,
                harness,
                mode='asan',
                extra_inc=[inc],
            )
            self.assertIn('PORT_CARD_STAGE_ASAN_PASS', out)

    def test_port_services_ui_refresh_and_stop_asan(self) -> None:
        ensure_gcc_ready(self)
        svc_c = COMMON / 'port_services.c'
        self.assertTrue(svc_c.is_file())
        harness = r'''
#include "port_common.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_ui_callbacks.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint32_t g_refresh_calls = 0u;
static FxPlatformOwner *g_refreshed_owner = NULL;
static const FxNamedBinding k_bind = {
    .name = "test.binding", .kind = 1u, .abi = 1u, .version = 1u, .bytes = 4u, .address = 0x40000000u,
};
static const FxPlatform k_plat = {
    .abi = FX_PLATFORM_ABI, .bindings = &k_bind, .count = 1u,
};

const FxPlatform *fx_platform_target(void) { return &k_plat; }
void fx_native_ui_refresh_owner(FxPlatformOwner *owner) {
    ++g_refresh_calls;
    g_refreshed_owner = owner;
}
FxResult fx_extensions_stop(FxPlatformOwner *o, uint32_t p) { (void)o; (void)p; return FX_OK; }

int main(void) {
    assert(fx_port_services_init(NULL, 1u, 1u, FX_SDK_QUERY) == FX_ARGUMENT);
    assert(fx_port_service_call(NULL, NULL, NULL) == FX_ARGUMENT);
    assert(fx_port_service_stop(NULL, 0u) == FX_ARGUMENT);

    static FxPortServices svc;
    memset(&svc, 0, sizeof(svc));
    assert(fx_port_services_init(&svc, 3u, 1u, FX_SDK_QUERY | FX_SDK_MENU) == FX_OK);

    /* Non-UI query must NOT trigger UI refresh */
    FxServiceRequest q;
    FxServiceReply a;
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.sequence = 1u;
    q.operation = FX_S_UI;
    q.arg[0] = FX_UI_QUERY;
    assert(fx_port_service_call(&svc, &q, &a) == FX_OK);
    assert(g_refresh_calls == 0u);

    /* UI mutation (FX_UI_PUT) MUST trigger fx_native_ui_refresh_owner */
    FxUiControl ctl;
    memset(&ctl, 0, sizeof(ctl));
    ctl.abi = FX_PLATFORM_ABI;
    ctl.bytes = (uint32_t)sizeof(ctl);
    ctl.id = 1u;
    ctl.kind = FX_UI_ACTION;
    ctl.flags = FX_UI_ENABLED | FX_UI_VISIBLE;
    strcpy(ctl.label, "Test Action");
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.sequence = 2u;
    q.operation = FX_S_UI;
    q.arg[0] = FX_UI_PUT;
    q.bytes = (uint32_t)sizeof(ctl);
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_port_service_call(&svc, &q, &a) == FX_OK);
    assert(g_refresh_calls == 1u && g_refreshed_owner == &svc.platform);

    /* Clean stop succeeds */
    assert(fx_port_service_stop(&svc, 0u) == FX_OK);

    puts("PORT_SERVICES_ASAN_PASS");
    return 0;
}
'''
        srcs = [
            svc_c,
            ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c', ROOT / 'src/services.c',
            ROOT / 'src/accounting.c', ROOT / 'src/capacity.c', ROOT / 'src/native_call.c',
            ROOT / 'src/slot_pool.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx-psvc-', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'test_port_services',
                srcs,
                harness,
                mode='asan',
            )
            self.assertIn('PORT_SERVICES_ASAN_PASS', out)

    def test_port_services_concurrent_ui_tsan(self) -> None:
        ensure_tsan_ready(self)
        svc_c = COMMON / 'port_services.c'
        self.assertTrue(svc_c.is_file())
        harness = r'''
#include "port_common.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_ui_callbacks.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static _Atomic uint32_t g_refresh_calls = 0u;
static _Atomic uint32_t g_done = 0u;
static const FxNamedBinding k_bind = {
    .name = "test.binding", .kind = 1u, .abi = 1u, .version = 1u, .bytes = 4u, .address = 0x40000000u,
};
static const FxPlatform k_plat = {
    .abi = FX_PLATFORM_ABI, .bindings = &k_bind, .count = 1u,
};

const FxPlatform *fx_platform_target(void) { return &k_plat; }
void fx_native_ui_refresh_owner(FxPlatformOwner *owner) {
    (void)owner;
    atomic_fetch_add_explicit(&g_refresh_calls, 1u, memory_order_relaxed);
}
FxResult fx_extensions_stop(FxPlatformOwner *o, uint32_t p) { (void)o; (void)p; return FX_OK; }

static FxPortServices g_svc;

static void *gui_reader(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_done, memory_order_acquire)) {
        uint32_t count = 0u;
        int visible = 0;
        (void)fx_ui_presence(&g_svc.platform, &count, &visible);
        (void)fx_platform_ui_stamp(&g_svc.platform);
    }
    return NULL;
}

int main(void) {
    memset(&g_svc, 0, sizeof(g_svc));
    assert(fx_port_services_init(&g_svc, 4u, 1u, FX_SDK_QUERY | FX_SDK_MENU) == FX_OK);
    pthread_t th;
    assert(pthread_create(&th, NULL, gui_reader, NULL) == 0);
    for (uint32_t i = 1u; i <= 200u; ++i) {
        FxUiControl ctl;
        memset(&ctl, 0, sizeof(ctl));
        ctl.abi = FX_PLATFORM_ABI;
        ctl.bytes = (uint32_t)sizeof(ctl);
        ctl.id = 1u;
        ctl.kind = FX_UI_ACTION;
        ctl.flags = FX_UI_ENABLED | FX_UI_VISIBLE;
        snprintf(ctl.label, sizeof(ctl.label), "Item %u", i);
        FxServiceRequest q;
        FxServiceReply a;
        memset(&q, 0, sizeof(q));
        memset(&a, 0, sizeof(a));
        q.sequence = i;
        q.operation = FX_S_UI;
        q.arg[0] = FX_UI_PUT;
        q.bytes = (uint32_t)sizeof(ctl);
        memcpy(q.data, &ctl, sizeof(ctl));
        assert(fx_port_service_call(&g_svc, &q, &a) == FX_OK);
    }
    atomic_store_explicit(&g_done, 1u, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(atomic_load_explicit(&g_refresh_calls, memory_order_relaxed) == 200u);
    assert(fx_port_service_stop(&g_svc, 0u) == FX_OK);
    puts("PORT_SERVICES_TSAN_PASS");
    return 0;
}
'''
        srcs = [
            svc_c,
            ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c', ROOT / 'src/services.c',
            ROOT / 'src/accounting.c', ROOT / 'src/capacity.c', ROOT / 'src/native_call.c',
            ROOT / 'src/slot_pool.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx-psvc-tsan-', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'test_port_services_tsan',
                srcs,
                harness,
                mode='tsan',
            )
            self.assertIn('PORT_SERVICES_TSAN_PASS', out)

    def test_port_ptp_shell_canary_dispatch_and_tsan(self) -> None:
        ensure_gcc_ready(self)
        ensure_tsan_ready(self)
        ptp_c = COMMON / 'port_ptp_shell.c'
        self.assertTrue(ptp_c.is_file(), f'missing {ptp_c}')
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
#define FX_TARGET_MODEL "CanaryCam"
#define FX_TARGET_VERSION "C 9.99"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_TARGET_BOOT_FLAG_PATH "A:\\FENESTRA\\B_CANARY.FLG"
#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\FENESTRA\\S_CANARY.0"
#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\FENESTRA\\S_CANARY.1"
#define FX_PORT_PTP_VERSION_CODE 999u
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_CARD_OPEN 0u
#define FX_PORT_CARD_READ 0u
#define FX_PORT_CARD_WRITE 0u
#define FX_PORT_CARD_CLOSE 0u
#define FX_PORT_CARD_UNLINK 0u
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#endif
'''
        harness = r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const uint8_t k_sha_app[32] = {0x11};
static const uint8_t k_sha_mod[32] = {0x22};
static const uint8_t k_sha_bld[32] = {0x33};
#define TEST_CAPS FX_PTP_CAPABILITIES

FX_PORT_DEFINE_PTP_IDENTITY(g_canary_id, TEST_CAPS, k_sha_app, k_sha_mod, k_sha_bld);

static FxPtp g_ptp;
static FxPortState g_state;
static _Atomic int g_active = 1;
static _Atomic int g_obs_quiesced = 1;
static _Atomic uint32_t g_disconnect_epochs = 0u;
static _Atomic uint32_t g_linux_revokes = 0u;
static _Atomic uint32_t g_obs_cancels = 0u;
static _Atomic uint32_t g_linux_ticks = 0u;
static _Atomic uint32_t g_obs_hits = 0u;
static _Atomic uint32_t g_stop_poll = 0u;

static const FxPortHal g_hal = {
    .comm = { .ptp_capabilities = TEST_CAPS, .ptp_identity = &g_canary_id },
};
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL,
    .version = FX_TARGET_VERSION,
    .ptp_version_code = FX_PORT_PTP_VERSION_CODE,
};
static const FxPortServicesV4 g_svc = { .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc), .hal = &g_hal, .board = &g_board };

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return NULL; }
void *fx_port_allocate(uint32_t b) { return calloc(1u, b ? b : 1u); }
void fx_port_release(void *p) { free(p); }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { (void)p;(void)fd; return 1u; }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { (void)fd;(void)buf; return 1u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a;(void)b; return 1u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) {
    (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0;
}
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return atomic_load_explicit(&g_active, memory_order_acquire); }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    return bump ? (atomic_fetch_add(&g_disconnect_epochs, 1u) + 1u) : atomic_load(&g_disconnect_epochs);
}
void fx_port_observation_cancel(FxPortState *s, uint32_t r) { (void)s;(void)r; atomic_fetch_add(&g_obs_cancels, 1u); }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return atomic_load(&g_obs_quiesced); }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *in, uint32_t n, uint8_t *out, uint32_t *c) {
    (void)s;(void)in;(void)n; atomic_fetch_add(&g_obs_hits, 1u); fx_ptp_put32(out, 0xCAFEu); *c = 4u; return FX_PTP_OK;
}
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s; (void)g; (void)e; atomic_fetch_add(&g_linux_ticks, 1u); }
void fx_linux_revoke(void) { atomic_fetch_add(&g_linux_revokes, 1u); }
int fx_linux_quiesced(void) { return 1; }
uint32_t fx_linux_request(const uint8_t *in, uint32_t n, uint8_t *out, uint32_t *c) {
    (void)in; (void)n; (void)out; (void)c; return FX_PTP_UNSUPPORTED;
}
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *in, uint32_t n, uint8_t *out, uint32_t *c) {
    (void)in; (void)n; (void)out; (void)c; return FX_PTP_UNSUPPORTED;
}
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return NULL; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) {
    (void)o; (void)c; (void)ops; return 0u;
}

static uint32_t build_req(uint8_t *buf, uint64_t session, uint32_t req_id, uint16_t op,
                          const uint8_t *payload, uint32_t plen) {
    uint32_t total = FX_PTP_HEADER + plen;
    memset(buf, 0, total);
    memcpy(buf, "FXP2", 4u);
    buf[4] = (uint8_t)FX_PTP_VERSION;
    buf[6] = (uint8_t)(op & 0xFFu);
    buf[7] = (uint8_t)(op >> 8);
    fx_ptp_put64(buf + 8u, session);
    fx_ptp_put32(buf + 16u, req_id);
    fx_ptp_put32(buf + 20u, plen);
    if (plen) memcpy(buf + FX_PTP_HEADER, payload, plen);
    fx_ptp_put32(buf + 28u, fx_ptp_crc(buf, total));
    return total;
}

static void *poll_thread(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop_poll, memory_order_acquire)) {
        fx_port_ptp_poll();
    }
    return NULL;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    fx_port_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);

    /* 1. Verify HELLO and FX_PTP_IDENTITY carry exact canary model/version/firmware */
    uint8_t hello[64];
    assert(fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK);
    uint64_t sess = fx_ptp_get64(hello + 8u);
    assert(fx_ptp_get32(hello + 24u) == 999u);
    assert(strcmp((const char *)(hello + 40u), "CanaryCam") == 0);

    uint8_t id_out[FX_PTP_IDENTITY_BYTES];
    uint32_t id_len = sizeof(id_out);
    assert(fx_ptp_identity(&g_ptp, NULL, 0u, id_out, &id_len) == FX_PTP_OK);
    assert(strcmp((const char *)(id_out + 160u), "CanaryCam") == 0);
    assert(strcmp((const char *)(id_out + 208u), "C 9.99") == 0);

    /* 2. Dispatch ECHO, STATUS, DIAGNOSTICS, OBSERVATION via fx_port_ptp_poll */
    uint8_t frame[128], resp[256];
    uint32_t rlen = 0u;
    const uint8_t msg[4] = {1, 2, 3, 4};
    uint32_t flen = build_req(frame, sess, 1u, FX_PTP_ECHO, msg, 4u);
    assert(fx_ptp_submit(&g_ptp, frame, flen) == FX_PTP_OK);
    fx_port_ptp_poll();
    assert(fx_ptp_fetch(&g_ptp, sess, 1u, 0u, resp, sizeof(resp), &rlen) == FX_PTP_OK);
    assert(rlen == FX_PTP_HEADER + 4u && memcmp(resp + FX_PTP_HEADER, msg, 4u) == 0);

    flen = build_req(frame, sess, 2u, FX_PTP_STATUS, NULL, 0u);
    assert(fx_ptp_submit(&g_ptp, frame, flen) == FX_PTP_OK);
    fx_port_ptp_poll();
    assert(fx_ptp_fetch(&g_ptp, sess, 2u, 0u, resp, sizeof(resp), &rlen) == FX_PTP_OK);
    assert(rlen == FX_PTP_HEADER + 32u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 0u) == 999u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 4u) == 1u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 8u) == TEST_CAPS);

    flen = build_req(frame, sess, 3u, FX_PTP_OBSERVATION, NULL, 0u);
    assert(fx_ptp_submit(&g_ptp, frame, flen) == FX_PTP_OK);
    fx_port_ptp_poll();
    assert(fx_ptp_fetch(&g_ptp, sess, 3u, 0u, resp, sizeof(resp), &rlen) == FX_PTP_OK);
    assert(rlen == FX_PTP_HEADER + 4u && fx_ptp_get32(resp + FX_PTP_HEADER) == 0xCAFEu);
    assert(atomic_load(&g_obs_hits) == 1u);

    flen = build_req(frame, sess, 4u, FX_PTP_DIAGNOSTICS, NULL, 0u);
    assert(fx_ptp_submit(&g_ptp, frame, flen) == FX_PTP_OK);
    fx_port_ptp_poll();
    assert(fx_ptp_fetch(&g_ptp, sess, 4u, 0u, resp, sizeof(resp), &rlen) == FX_PTP_OK);
    assert(rlen == FX_PTP_HEADER + 128u && memcmp(resp + FX_PTP_HEADER, "FXD1", 4u) == 0);

    /* 3. Disconnect & inactive shutdown revoke path */
    fx_port_ptp_disconnect();
    assert(atomic_load(&g_disconnect_epochs) == 1u);
    assert(atomic_load(&g_linux_revokes) == 1u);

    atomic_store_explicit(&g_active, 0, memory_order_release);
    atomic_store_explicit(&g_obs_quiesced, 0, memory_order_release);
    fx_port_ptp_poll();
    assert(atomic_load(&g_ptp.enabled) == 0u);
    assert(atomic_load(&g_obs_cancels) == 1u && atomic_load(&g_linux_revokes) == 2u);
    /* Still unquiesced -> second poll revokes again */
    fx_port_ptp_poll();
    assert(atomic_load(&g_obs_cancels) == 2u && atomic_load(&g_linux_revokes) == 3u);

    /* 4. Concurrent TSan torture: poll thread vs enable/hello/submit/disconnect */
    atomic_store_explicit(&g_obs_quiesced, 1, memory_order_release);
    atomic_store_explicit(&g_active, 1, memory_order_release);
    pthread_t th;
    assert(pthread_create(&th, NULL, poll_thread, NULL) == 0);
    for (uint32_t i = 0u; i < 300u; ++i) {
        fx_ptp_enable(&g_ptp, 1);
        if (fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK) {
            uint64_t s2 = fx_ptp_get64(hello + 8u);
            uint32_t n2 = build_req(frame, s2, 1u, FX_PTP_STATUS, NULL, 0u);
            (void)fx_ptp_submit(&g_ptp, frame, n2);
        }
        if ((i & 7u) == 0u) fx_port_ptp_disconnect();
    }
    atomic_store_explicit(&g_stop_poll, 1u, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(atomic_load(&g_linux_ticks) > 0u);

    puts("PORT_PTP_SHELL_PASS");
    return 0;
}
'''
        srcs = [ptp_c, ROOT / 'src/ptp.c', ROOT / 'src/memory.c']
        for mode in ('asan', 'tsan'):
            with tempfile.TemporaryDirectory(prefix=f'fx-pptp-{mode}-', dir=TMP_ROOT) as td:
                inc = Path(td) / 'inc'
                inc.mkdir()
                (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
                out = _build_and_run(
                    Path(td),
                    f'test_port_ptp_{mode}',
                    srcs,
                    harness,
                    mode=mode,
                    extra_inc=[inc],
                )
                self.assertIn('PORT_PTP_SHELL_PASS', out)

    def test_port_about_ui_and_font_gate_asan(self) -> None:
        ensure_gcc_ready(self)
        about_c = COMMON / 'port_about_ui.c'
        self.assertTrue(about_c.is_file(), f'missing {about_c}')
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
#define FX_TARGET_MODEL "CanaryCam"
#define FX_TARGET_VERSION "C 9.99"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_GUI_MUTEX 0u
#define FX_PORT_GUI_LOCK_FN 0u
#define FX_PORT_GUI_UNLOCK_FN 0u
#define FX_PORT_GUI_FIND_ROW 0u
#define FX_PORT_GUI_MARK_DIRTY 0u
#define FX_PORT_GUI_COMPOSITOR_SUBMIT 0u
#define FX_PORT_GUI_COMPOSITOR_CTX 0u
#define FX_PORT_FONT_LOCK_FN 0u
#define FX_PORT_FONT_UNLOCK_FN 0u
#define FX_PORT_FONT_ENGINE_PTR 0u
#define FX_PORT_FONT_SELECT_FN 0u
#define FX_PORT_FONT_PREPARE_FN 0u
#define FX_PORT_FONT_FALLBACK_DATA 0u
#define FX_PORT_FONT_FALLBACK_BYTES 0u
#define FX_PORT_FONT_MEASURE_FN 0u
#define FX_PORT_FONT_SET_LAYOUT_FN 0u
#define FX_PORT_CARD_OPEN 0u
#define FX_PORT_CARD_UNLINK 0u
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#endif
'''
        harness = r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxNativeFont *g_last_font_enter = (FxNativeFont *)(uintptr_t)0x1;
static const FxTextRegions *g_last_regions_enter = (const FxTextRegions *)(uintptr_t)0x1;
static FxNativeFont *g_last_font_metrics = (FxNativeFont *)(uintptr_t)0x1;
static FxNativeFont *g_last_font_leave = (FxNativeFont *)(uintptr_t)0x1;
static int g_fail_alloc = 0;
static int g_free_calls = 0;

static FxNativeEvent g_nav[3] = {
    {0x298u, 0u, 0u, 0u},
    {0x297u, 0u, 0u, 0u},
    {0x3cau, 0u, 0u, 0u},
};
static uint8_t g_hdr[340];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc;
static FxNativeDialogStyle g_dlg_style;
static FxNativeUiReaderProfile g_rdr_prof = {
    .width = 720u, .height = 480u,
};
static FxPortHal g_hal = {
    .ui = { .dialog = &g_dlg_style, .reader = &g_rdr_prof },
};

static FxNativeMenu g_core_menu;
static FxNativeFont g_font_scope;
static FxTextRegions g_text_regions;
static FxTextRegion g_about_region;
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .menu_stay_selector = 0x749u,
};
static const FxNativeFontProfile g_font_prof = {0};
static const FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
    .hal = &g_hal, .board = &g_board, .display_ui = { .font = &g_font_prof },
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font_scope; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) { (void)s; (void)slot; return &g_about_region; }
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS; }
void *fx_port_allocate(uint32_t bytes) { return g_fail_alloc ? NULL : calloc(1u, bytes ? bytes : 1u); }
void fx_port_release(void *memory) { ++g_free_calls; free(memory); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    FxNativeMenuProfile pr = {
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
    return pr;
}

/* Stub non-inline GUI/font sinks to directly verify port_about_ui.c gating & real fx_about_build_pages */
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) { (void)d; (void)p; (void)sc; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *t, FxNativePage *p, void **out) {
    (void)t; (void)p; if (out) *out = NULL; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *p) { (void)t; (void)p; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *p, uint32_t r,
                                uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t; (void)p; (void)r; (void)l; (void)v; (void)e; (void)u; return FX_OK;
}
FxResult fx_native_reader_apply(const FxNativeUiReaderProfile *r, FxNativePage *p, const char *t, const char *b) {
    (void)r; (void)p; (void)t; (void)b; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *req) {
    (void)p; (void)req; g_last_font_enter = f; g_last_regions_enter = r;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)p; (void)e; (void)l; (void)d; g_last_font_metrics = f; return 77u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) {
    (void)p; g_last_font_leave = f;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(g_hdr, 0, sizeof(g_hdr));
    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_hdr + 4u, &bg_id, 4u);
    memcpy(g_hdr + 72u, &txt_id, 4u);
    memset(&g_dlg_desc, 0, sizeof(g_dlg_desc));
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)g_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_dlg_style = (FxNativeDialogStyle){ &g_dlg_desc, g_dlg_rows, 340u, 2u };

    g_state.setup.header = (uintptr_t)g_hdr;
    g_state.setup.rows = (uintptr_t)g_state.rows;
    g_state.setup.count = FX_PORT_SETUP_STOCK_ROW_COUNT;
    g_core_menu.page.identity = (FX_PORT_FENESTRA_ID << 16) | 2u;
    g_core_menu.page.descriptor = (uintptr_t)&g_state.setup;

    /* 1. Before menu_attached==1, font hooks MUST pass NULL scope & regions */
    int32_t dims[2] = {0, 0};
    fx_port_font_enter(NULL);
    assert(g_last_font_enter == NULL && g_last_regions_enter == NULL);
    assert(fx_port_font_line_metrics(0u, 0u, dims) == 77u && g_last_font_metrics == NULL);
    fx_port_font_leave();
    assert(g_last_font_leave == NULL);

    /* 2. Once menu_attached==1, font hooks pass live Core font_scope & text_regions */
    atomic_store(&g_state.menu_attached, 1u);
    fx_port_font_enter(NULL);
    assert(g_last_font_enter == &g_font_scope);
    assert(g_last_regions_enter == &g_text_regions);
    assert(fx_port_font_line_metrics(0u, 0u, dims) == 77u && g_last_font_metrics == &g_font_scope);
    fx_port_font_leave();
    assert(g_last_font_leave == &g_font_scope);

    /* 3. About ensure: transient alloc failure returns NULL, retry builds real About pages & registers text_region */
    g_fail_alloc = 1;
    assert(fx_port_about_ensure(&g_state) == NULL);
    assert(fx_port_about_open_action(NULL) == 0u);
    g_fail_alloc = 0;
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL);
    assert(atomic_load(&ab->initialized) == 1u);
    assert(ab->menu.page.identity == ((FX_NATIVE_ABOUT_PAGE << 16) | 2u));
    assert(ab->reader.page.identity == ((FX_NATIVE_ABOUT_READER_PAGE << 16) | 2u));
    assert(fx_port_about_open_action(NULL) == 1u);
    assert(fx_port_about_ensure(&g_state) == ab);
    assert(g_text_regions.count == 1u);

    free(ab);
    puts("PORT_ABOUT_FONT_ASAN_PASS");
    return 0;
}
'''
        srcs = [
            about_c, ROOT / 'src/native_menu.c', ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c', ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx-pabout-', dir=TMP_ROOT) as td:
            inc = Path(td) / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(
                Path(td),
                'test_port_about_ui',
                srcs,
                harness,
                mode='asan',
                extra_inc=[inc],
            )
            self.assertIn('PORT_ABOUT_FONT_ASAN_PASS', out)


if __name__ == '__main__':
    unittest.main()
