"""Tier 1 WSL GCC 13 sanitizer & concurrency interleaving bench (TSan + ASan + UBSan).

Stages clean LF sources in D:\\CodexWork\\tmp and compiles/runs inside WSL ubuntu-noble
across 5 domains, each paired with mandatory positive-control mutants applied directly
to REAL production source files (no mock-only mutants) proving the bench catches the
underlying concurrency, lifecycle, memory, and fail-closed defects.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = Path('D:/CodexWork/tmp')


def _to_wsl(p: Path) -> str:
    s = str(p.resolve()).replace('\\', '/')
    drive = s[0].lower()
    return f'/mnt/{drive}{s[2:]}'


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
) -> subprocess.CompletedProcess[str]:
    hpath = folder / f'{name}.c'
    hpath.write_text(harness_code, encoding='ascii', newline='\n')
    exe = folder / f'{name}.elf'
    san_flags = (
        ['-fsanitize=thread', '-O1', '-g', '-fno-omit-frame-pointer']
        if sanitizer == 'tsan'
        else ['-fsanitize=address,undefined', '-O1', '-g', '-fno-omit-frame-pointer']
    )
    cmd = [
        'wsl', '-d', 'ubuntu-noble', '--',
        'gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread',
        *san_flags,
        *(extra_defs or []),
        '-I', _to_wsl(ROOT / 'include'),
        '-I', _to_wsl(ROOT / 'src'),
        _to_wsl(hpath),
        *[_to_wsl(s) for s in sources],
        '-o', _to_wsl(exe),
    ]
    comp = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} failed to COMPILE (rc={comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
    if sanitizer == 'tsan':
        return subprocess.run(
            ['wsl', '-d', 'ubuntu-noble', '--', 'setarch', 'x86_64', '-R', 'env',
             'TSAN_OPTIONS=halt_on_error=1:second_deadlock_stack=1', _to_wsl(exe)],
            capture_output=True, text=True, timeout=90,
        )
    return subprocess.run(
        ['wsl', '-d', 'ubuntu-noble', '--', 'env',
         'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1',
         'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1', _to_wsl(exe)],
        capture_output=True, text=True, timeout=90,
    )


H10_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static FxStartupService g_svc;
static FxStartupFiles g_sf;
static pthread_mutex_t g_fs_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_files[3][128];
static uint32_t g_sizes[3], g_pos[3];
static int g_exists[3];
static _Atomic int g_in_stop = 0, g_in_nvm = 0, g_stop_calls = 0;
static _Atomic int g_done_cycles = 0, g_sysc_exit = 0;
static _Atomic int g_force_nvm_busy = 0;

static int32_t fs_open(const char *p, uint32_t mode, uint32_t flags) {
    (void)flags;
    int id = p[0] - '0';
    pthread_mutex_lock(&g_fs_mu);
    if (mode == 0u && !g_exists[id]) { pthread_mutex_unlock(&g_fs_mu); return (int32_t)UINT32_C(0x80000010); }
    g_pos[id] = 0u;
    pthread_mutex_unlock(&g_fs_mu);
    return id + 1;
}
static uint32_t fs_read(int32_t fd, void *buf, uint32_t cap, uint32_t *n) {
    int id = fd - 1;
    pthread_mutex_lock(&g_fs_mu);
    uint32_t rem = g_pos[id] < g_sizes[id] ? g_sizes[id] - g_pos[id] : 0u;
    uint32_t k = rem < cap ? rem : cap;
    if (k) memcpy(buf, g_files[id] + g_pos[id], k);
    g_pos[id] += k;
    *n = k;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t fs_write(int32_t fd, const void *buf, uint32_t n, uint32_t *d, void *x) {
    (void)x;
    int id = fd - 1;
    pthread_mutex_lock(&g_fs_mu);
    memcpy(g_files[id], buf, n); g_sizes[id] = n; g_exists[id] = 1;
    *d = n;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t fs_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t fs_remove(const char *p) {
    int id = p[0] - '0';
    pthread_mutex_lock(&g_fs_mu);
    g_exists[id] = 0; g_sizes[id] = 0u;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static const FxStartupFileProfile g_prof = {
    fs_open, fs_read, fs_write, fs_close, fs_remove, {"0", "1", "2"}, UINT32_C(0x80000010)
};
static FxResult b_act(void *c) { (void)c; return FX_OK; }
static FxResult b_health(void *c) { (void)c; return FX_OK; }
static uint64_t b_tok(void *c) { (void)c; return 77u; }
static FxResult b_stop(void *c, uint32_t ep) {
    (void)c; (void)ep;
    int prev = atomic_exchange(&g_in_stop, 1);
    assert(prev == 0);
    assert(atomic_load(&g_in_nvm) == 0);
    atomic_fetch_add(&g_stop_calls, 1);
    atomic_store(&g_in_nvm, 1);
    if (atomic_load(&g_force_nvm_busy)) {
        atomic_store(&g_in_nvm, 0);
        atomic_store(&g_in_stop, 0);
        return FX_TIMEOUT;
    }
    atomic_store(&g_in_nvm, 0);
    atomic_store(&g_in_stop, 0);
    return FX_OK;
}
static void *worker_fn(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_sysc_exit, memory_order_acquire)) {
        fx_startup_service_tick(&g_svc);
        sched_yield();
    }
    return NULL;
}
int main(void) {
    FxStartupBackend be = {NULL, b_act, b_health, b_stop, b_tok};
    fx_startup_service_init(&g_svc, 0x1234u, be);
    g_sf = (FxStartupFiles){.profile = &g_prof, .shutdown_epoch = &g_svc.shutdown_epoch};
    assert(fx_startup_files(&g_svc.io, &g_sf) == FX_OK);
    assert(fx_startup_inspect(&g_svc.journal, &g_svc.io) == FX_OK);
    assert(fx_startup_configure(&g_svc.journal, &g_svc.io, FX_STARTUP_AUTO) == FX_OK);
    assert(fx_startup_arm(&g_svc.journal, &g_svc.io, 1u) == FX_OK);
    fx_startup_running(&g_svc.journal);

    /* Phase 1: NVM FX_TIMEOUT during shutdown leaves boot.flag intact (no clean_shutdown)! */
    atomic_store(&g_force_nvm_busy, 1);
    uint32_t ep0 = fx_startup_service_begin_shutdown(&g_svc);
    fx_startup_service_tick(&g_svc);
    assert(fx_startup_service_shutdown_completed(&g_svc, ep0));
    assert(g_exists[FX_STARTUP_FLAG] == 1);
    assert(g_svc.journal.phase == FX_STARTUP_RUNNING);
    assert(g_svc.journal.error == FX_TIMEOUT);
    (void)fx_startup_service_cancel_shutdown(&g_svc);

    /* Phase 2: 200 concurrent begin/cancel/end_cleanup cycles against live worker thread. */
    atomic_store(&g_force_nvm_busy, 0);
    pthread_t th;
    assert(pthread_create(&th, NULL, worker_fn, NULL) == 0);
    for (int i = 0; i < 200; ++i) {
        uint32_t ep = fx_startup_service_begin_shutdown(&g_svc);
        if ((i & 3) == 0) {
            int cr = fx_startup_service_cancel_shutdown(&g_svc);
            assert(cr == 0 || cr == 1);
        } else {
            for (int w = 0; w < 2000 && !fx_startup_service_shutdown_completed(&g_svc, ep); ++w)
                sched_yield();
            if (fx_startup_service_shutdown_completed(&g_svc, ep))
                atomic_fetch_add(&g_done_cycles, 1);
            fx_startup_service_end_cleanup(&g_svc, ep);
            int cr = fx_startup_service_cancel_shutdown(&g_svc);
            assert(cr == 0 || cr == 1);
        }
    }
    atomic_store_explicit(&g_sysc_exit, 1, memory_order_release);
    pthread_join(th, NULL);
    assert(atomic_load(&g_stop_calls) > 0);
    assert(atomic_load(&g_done_cycles) > 0);

    /* Phase 3 (HIGH-3b cancel TOCTOU): pinning clean_shutdown_epoch blocks remove(FLAG) after cancel! */
    g_exists[FX_STARTUP_FLAG] = 1;
    uint32_t ep_c = fx_startup_service_begin_shutdown(&g_svc);
    fx_startup_files_set_clean_epoch(&g_svc.io, ep_c);
    (void)fx_startup_service_cancel_shutdown(&g_svc);
    assert(g_svc.io.remove(g_svc.io.context, FX_STARTUP_FLAG) == FX_TIMEOUT);
    assert(g_exists[FX_STARTUP_FLAG] == 1);
    fx_startup_files_set_clean_epoch(&g_svc.io, 0u);
    g_exists[FX_STARTUP_FLAG] = 0; g_sizes[FX_STARTUP_FLAG] = 0u;

    /* Phase 4 (HIGH-3a): closed cleanup window with stopped==FX_OK & RUNNING records FX_TIMEOUT! */
    fx_startup_init_profile(&g_svc.journal, 0, 0x1234u);
    assert(fx_startup_inspect(&g_svc.journal, &g_svc.io) == FX_OK);
    assert(fx_startup_arm(&g_svc.journal, &g_svc.io, 2u) == FX_OK);
    fx_startup_running(&g_svc.journal);
    g_svc.journal.error = FX_OK;
    uint32_t ep_cw = fx_startup_service_begin_shutdown(&g_svc);
    fx_startup_service_end_cleanup(&g_svc, ep_cw);
    fx_startup_service_tick(&g_svc);
    assert(g_svc.journal.error == FX_TIMEOUT);
    assert(g_svc.journal.phase == FX_STARTUP_RUNNING);
    assert(g_exists[FX_STARTUP_FLAG] == 1);
    printf("H10_OK\n");
    return 0;
}
"""

H09_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_nor_redirect.h"
#include "fenestra_nor_file.h"
#include "fenestra_capacity.h"
#include "fenestra_sha256.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_backing[16384];
static uint8_t g_repl[4096];
static FxNorRedirectRegistry g_reg;
#define H09_CODE_BASE UINT64_C(0x40000000)
#define H09_DDR_PA_BASE UINT64_C(0xa10000000)
static FxResult nor_read_words(void *ctx, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)ctx; (void)physical;
    for (uint32_t i = 0u; i < count; ++i) {
        uint64_t pos = (mapped - H09_CODE_BASE) + (uint64_t)i * 4u;
        uint32_t w = 0u; memcpy(&w, g_backing + pos, 4u); out[i] = w;
    }
    return FX_OK;
}
static FxNorWindow g_win;
static FxPlatformOwner g_owner;
static FxNamedBinding g_binds[5];
static FxPlatform g_plat;
static FxNorRedirectPort g_port;
static _Atomic int g_alloc_a = 0, g_free_a = 0, g_alloc_b = 0, g_free_b = 0;
static _Atomic int g_stop = 0, g_reads = 0;

#ifdef FX_TEST_AUTO_RESTORE
/* Minimal in-memory FNOR v1 image for real FX_RESOURCE_AUTO_APPLY / AUTO_RESTORE retry test (MEDIUM-1). */
static uint8_t g_fnor[FX_NOR_FILE_HEADER_BYTES + FX_NOR_ENTRY_BYTES + 64u];
static uint32_t g_fnor_pos;
static uint8_t g_decl_seg[FX_NOR_DECL_HEADER_BYTES + FX_NOR_DECL_ENTRY_BYTES];
static FxSegment g_mod_seg;
static int32_t card_open(const char *p, uint32_t m, uint32_t f) { (void)p; (void)m; (void)f; g_fnor_pos = 0u; return 1; }
static uint32_t card_read(int32_t fd, void *dst, uint32_t cap, uint32_t *got) {
    (void)fd;
    uint32_t rem = g_fnor_pos < sizeof(g_fnor) ? (uint32_t)sizeof(g_fnor) - g_fnor_pos : 0u;
    uint32_t k = rem < cap ? rem : cap;
    if (k) memcpy(dst, g_fnor + g_fnor_pos, k);
    g_fnor_pos += k;
    *got = k;
    return 0u;
}
static uint32_t card_close(int32_t fd) { (void)fd; return 0u; }
#else
static int32_t card_open(const char *p, uint32_t m, uint32_t f) { (void)p; (void)m; (void)f; return -1; }
static uint32_t card_read(int32_t fd, void *dst, uint32_t cap, uint32_t *got) { (void)fd; (void)dst; (void)cap; *got = 0u; return 1u; }
static uint32_t card_close(int32_t fd) { (void)fd; return 0u; }
#endif

FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *name) { (void)r; (void)name; return NULL; }
FxCapacityDomain *fx_capacity_find_card_domain(FxCapacityRegistry *r) { (void)r; return NULL; }
FxCapacityClaim fx_capacity_file_open(FxCapacityDomain *d, int32_t res) { (void)d; (void)res; return (FxCapacityClaim){0}; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t res) { (void)c; (void)res; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0u; i < 5u; ++i)
        if (g_binds[i].name && !strcmp(g_binds[i].name, name)) return &g_binds[i];
    return NULL;
}
static FxResult my_cache(void *ctx, uint64_t a, uint32_t n, uint32_t i) { (void)ctx; (void)a; (void)n; (void)i; return FX_OK; }
static void *tagged_alloc(uint32_t bytes, _Atomic int *ctr, uint32_t tag) {
    atomic_fetch_add(ctr, 1);
    uint8_t *raw = malloc((size_t)bytes + 16u);
    assert(raw != NULL);
    uint32_t hdr[4] = { tag, bytes, 0u, 0u };
    memcpy(raw, hdr, 16u);
    return raw + 16u;
}
static void tagged_free(void *p, _Atomic int *ctr, uint32_t tag) {
    if (!p) return;
    uint8_t *raw = (uint8_t *)p - 16u;
    uint32_t hdr[4];
    memcpy(hdr, raw, 16u);
    assert(hdr[0] == tag);
    atomic_fetch_add(ctr, 1);
    free(raw);
}
static void *alloc_a(uint32_t n, uint32_t f) { (void)f; return tagged_alloc(n, &g_alloc_a, 0xaaaa1111u); }
static void free_a(void *p) { tagged_free(p, &g_free_a, 0xaaaa1111u); }
static void *alloc_b(uint32_t n, uint32_t f) { (void)f; return tagged_alloc(n, &g_alloc_b, 0xbbbb2222u); }
static void free_b(void *p) { tagged_free(p, &g_free_b, 0xbbbb2222u); }

static FxResult cpu_roots(void *c, uint64_t *o, uint32_t cap, uint32_t *n) {
    (void)c; (void)cap; o[0] = UINT64_C(0x10000); *n = 1u; return FX_OK;
}
static FxResult cpu_query(void *c, uint64_t r, uint64_t va, uint64_t *pa, uint32_t *at) {
    (void)c; (void)r; *pa = (va - H09_CODE_BASE) + H09_DDR_PA_BASE; *at = 0x100u; return FX_OK;
}
static FxResult cpu_read(void *c, uint64_t va, void *dst, uint32_t n) {
    (void)c; memcpy(dst, g_backing + (va - H09_CODE_BASE), n); return FX_OK;
}
static FxResult cpu_physical(void *ctx, uintptr_t a, uint64_t *pa) { (void)ctx; *pa = (uint64_t)a & ~UINT64_C(4095); return FX_OK; }
static FxResult cpu_unmap(void *ctx, uint64_t r, uint64_t va) { (void)ctx; (void)r; (void)va; return FX_IO; }
static FxResult cpu_map(void *ctx, uint64_t r, uint64_t va, uint64_t pa, uint32_t a) { (void)ctx; (void)r; (void)va; (void)pa; (void)a; return FX_IO; }
static FxResult cpu_sync(void *ctx, uintptr_t a, uint32_t b, uint32_t i) { (void)ctx; (void)a; (void)b; (void)i; return FX_OK; }
static FxResult cpu_snap(void *c, FxResult (*fn)(void *), void *arg) { (void)c; return fn(arg); }
static FxResult cpu_tx(void *c, FxResult (*fn)(void *), void *arg) { (void)c; return fn(arg); }
static FxResult cpu_target(void *c, uint64_t va, uint32_t n) {
    (void)c;
    return (va >= H09_CODE_BASE && va + n <= H09_CODE_BASE + sizeof(g_backing)) ? FX_OK : FX_CAPABILITY;
}
static int cpu_is_ddr_pa(void *c, uint64_t pa, uint32_t n) {
    (void)c; (void)n;
    return pa >= H09_DDR_PA_BASE && pa < H09_DDR_PA_BASE + sizeof(g_backing);
}
static FxResult cpu_patch_ddr(void *c, uint64_t va, uint64_t pa, const void *src, uint32_t n) {
    (void)c; (void)va; memcpy(g_backing + (pa - H09_DDR_PA_BASE), src, n); return FX_OK;
}
static FxResult cpu_prepare_tables(void *c, uint32_t need, void *(*a)(uint32_t, uint32_t), void (*f)(void *)) {
    (void)c; (void)need; (void)a; (void)f; return FX_OK;
}
static uint32_t describe_res(uint32_t id, FxNorResourceInfo *o) { (void)id; (void)o; return 0u; }
static FxNorCpuPort get_cpu(const void *c) {
    return (FxNorCpuPort){
        .context = (void *)c, .roots = cpu_roots, .query = cpu_query, .read = cpu_read,
        .physical = cpu_physical, .unmap = cpu_unmap, .map = cpu_map, .sync = cpu_sync,
        .snapshot = cpu_snap, .transaction = cpu_tx, .target = cpu_target,
        .prepare_tables = cpu_prepare_tables, .is_ddr_pa = cpu_is_ddr_pa, .patch_ddr = cpu_patch_ddr,
    };
}
static FxResult call_svc(uint64_t tok, uint64_t *cookie, uint32_t op, const void *in, uint32_t n, FxServiceReply *rep) {
    FxServiceRequest q = {0};
    q.arg[2] = op; q.bytes = n;
    if (in && n) memcpy(q.data, in, n);
    return fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_CALL, &g_owner, tok, cookie, &q, rep);
}
static void *reader_fn(void *arg) {
    (void)arg;
    uint8_t buf[64];
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)fx_nor_redirect_read_original(&g_reg, H09_CODE_BASE + 4096u + 64u, H09_DDR_PA_BASE + 4096u + 64u, buf, sizeof(buf));
        atomic_fetch_add(&g_reads, 1);
    }
    return NULL;
}
int main(void) {
    memset(g_backing, 0x22, sizeof(g_backing));
    memset(g_repl, 0x77, sizeof(g_repl));
    memset(g_plat.identity, 0x5a, sizeof(g_plat.identity));
    g_plat.io.cache = my_cache;
    g_win = (FxNorWindow){ {H09_CODE_BASE, H09_CODE_BASE, 0u, sizeof(g_backing)}, {NULL, nor_read_words} };
    g_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)alloc_a, {0}};
    g_binds[1] = (FxNamedBinding){"rtos.memory.release",  FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)free_a, {0}};
    g_binds[2] = (FxNamedBinding){"camera.card.open",     FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)card_open, {0}};
    g_binds[3] = (FxNamedBinding){"camera.card.read",     FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)card_read, {0}};
    g_binds[4] = (FxNamedBinding){"camera.card.close",    FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)card_close, {0}};
    g_owner.platform = &g_plat; g_owner.phase = FX_OWNER_RUNNING;
    g_port = (FxNorRedirectPort){ .window = &g_win, .describe = describe_res, .cpu_port = get_cpu, .code_begin = H09_CODE_BASE, .code_end = H09_CODE_BASE + sizeof(g_backing) };

    FxNorRedirectSpec sp = {0};
    sp.original_pointer = H09_CODE_BASE + 4096u + 64u; sp.source_offset = 4096u + 64u; sp.resource = FX_NOR_REDIRECT_CODE; sp.bytes = 64u;
    fx_sha256(g_backing + 4096u + 64u, 64u, sp.original_sha256);
    fx_sha256(g_repl, 64u, sp.replacement_sha256);
    uint8_t blk[sizeof(FxNorRedirectFeed) + 64u];
    FxNorRedirectFeed feed = {0u, 64u};
    memcpy(blk, &feed, sizeof(feed)); memcpy(blk + sizeof(feed), g_repl, 64u);
    FxServiceReply rep;

    pthread_t th;
    assert(pthread_create(&th, NULL, reader_fn, NULL) == 0);
    for (int i = 0; i < 80; ++i) {
        if (i & 1) {
            g_binds[0].address = (uintptr_t)alloc_b;
            g_binds[1].address = (uintptr_t)free_b;
        } else {
            g_binds[0].address = (uintptr_t)alloc_a;
            g_binds[1].address = (uintptr_t)free_a;
        }
        uint64_t cookie = 0u, tok = (uint64_t)(i + 1);
        assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, tok, &cookie, NULL, NULL) == FX_OK);
        assert(call_svc(tok, &cookie, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
        assert(call_svc(tok, &cookie, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
        assert(call_svc(tok, &cookie, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
        assert(call_svc(tok, &cookie, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
        assert(call_svc(tok, &cookie, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
        assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, tok, &cookie, NULL, NULL) == FX_OK);
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    pthread_join(th, NULL);

    /* Final quiesced cycle drains deferred nodes. */
    uint64_t cf = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 999u, &cf, NULL, NULL) == FX_OK);
    assert(call_svc(999u, &cf, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc(999u, &cf, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc(999u, &cf, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc(999u, &cf, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
    assert(call_svc(999u, &cf, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 999u, &cf, NULL, NULL) == FX_OK);
    assert(atomic_load(&g_reads) > 0);
    assert(g_reg.retired == NULL && g_reg.used == 0u);
    assert(atomic_load(&g_alloc_a) == atomic_load(&g_free_a));
    assert(atomic_load(&g_alloc_b) == atomic_load(&g_free_b));

#ifdef FX_TEST_AUTO_RESTORE
    /* MEDIUM-1: auto_restore_module() FX_BUSY retry must NOT leak span/AutoBundle! */
    FxNorFileHeader fh = {0};
    memcpy(fh.magic, FX_NOR_FILE_MAGIC, 4u);
    fh.version = FX_NOR_FILE_VERSION;
    fh.header_bytes = FX_NOR_FILE_HEADER_BYTES;
    fh.entry_count = 1u;
    fh.file_bytes = sizeof(g_fnor);
    memcpy(fh.target_sha256, g_plat.identity, 32u);
    FxNorManifestEntry me = {0};
    me.nor_offset = 4096u + 64u;
    me.payload_offset = FX_NOR_FILE_HEADER_BYTES + FX_NOR_ENTRY_BYTES;
    me.bytes = 64u;
    me.flags = FX_NOR_ENTRY_HAS_ORIG_SHA;
    fx_sha256(g_backing + 4096u + 64u, 64u, me.original_sha256);
    memcpy(g_fnor + FX_NOR_FILE_HEADER_BYTES, &me, sizeof(me));
    memcpy(g_fnor + FX_NOR_FILE_HEADER_BYTES + FX_NOR_ENTRY_BYTES, g_repl, 64u);
    fx_sha256(g_fnor + FX_NOR_FILE_HEADER_BYTES, sizeof(g_fnor) - FX_NOR_FILE_HEADER_BYTES, fh.payload_sha256);
    memcpy(g_fnor, &fh, sizeof(fh));

    FxNorDeclHeader dh = {0};
    memcpy(dh.magic, FX_NOR_DECL_MAGIC, 4u);
    dh.version = FX_NOR_DECL_VERSION;
    dh.total_bytes = sizeof(g_decl_seg);
    dh.count = 1u;
    FxNorDeclEntry de = {0};
    de.flags = FX_NOR_DECL_HAS_SHA256;
    fx_sha256(g_fnor, sizeof(g_fnor), de.sha256);
    strcpy(de.path, "patch.nor");
    memcpy(g_decl_seg, &dh, sizeof(dh));
    memcpy(g_decl_seg + FX_NOR_DECL_HEADER_BYTES, &de, sizeof(de));
    g_mod_seg = (FxSegment){.flags = FX_READ | FX_SEG_NOR_DECL, .image_offset = 0u,
                            .file_bytes = sizeof(g_decl_seg), .memory_bytes = sizeof(g_decl_seg)};
    g_owner.module_image = g_decl_seg;
    g_owner.module_segments[0] = g_mod_seg;
    g_owner.module_segment_count = 1u;
    g_binds[0].address = (uintptr_t)alloc_a;
    g_binds[1].address = (uintptr_t)free_a;
    uint64_t auto_cookie = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_AUTO_APPLY, &g_owner, 0u, &auto_cookie, NULL, NULL) == FX_OK);
    assert(auto_cookie != 0u && g_reg.global_spans != NULL);
    /* Force unlink_and_free_span() to return 0 once via test-only copy (FX_TEST_AUTO_RESTORE). */
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_AUTO_RESTORE, &g_owner, 0u, &auto_cookie, NULL, NULL) == FX_BUSY);
    assert(auto_cookie != 0u);
    /* Retry -> skips global_apply_batch (unapplied==1), finishes unlink & free with zero leak! */
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_AUTO_RESTORE, &g_owner, 0u, &auto_cookie, NULL, NULL) == FX_OK);
    assert(auto_cookie == 0u);
    assert(g_reg.global_spans == NULL && g_reg.retired == NULL && g_reg.used == 0u);
    assert(atomic_load(&g_alloc_a) == atomic_load(&g_free_a));
    assert(atomic_load(&g_alloc_b) == atomic_load(&g_free_b));
#endif
    printf("H09_OK\n");
    return 0;
}
"""

H05_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_display.h"
#include "fenestra_hooks.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static FxHookRegistry g_hooks;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
uint32_t fx_native_vg_create_path(uintptr_t a) { (void)a; return 0u; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *d, uint32_t n, uint32_t w) {
    (void)o; (void)a; (void)d; (void)n; (void)w; return FX_OK;
}
static pthread_mutex_t g_gui_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_surf[0x120] __attribute__((aligned(8)));
static uint8_t g_page[0x120] __attribute__((aligned(8)));
static void *volatile g_cur_view_ptr = g_page;
/* Plain non-atomic shared object list protected ONLY by GUI_MUTEX so TSan catches missing lock()! */
static void *g_obj_list[4];
static uint32_t g_obj_count = 0u;
static uint32_t g_ev_seq = 0u, g_bind_seq = 0u, g_remove_seq = 0u, g_clear_seq = 0u, g_vis_seq = 0u, g_draw_seq = 0u;
static _Atomic uint32_t g_vis_calls = 0u, g_insert_fail = 0u, g_stop = 0u, g_remove_stuck = 0u;
static _Atomic uint32_t g_fake_cur_dev = 1u;
static _Atomic uint64_t g_gate = 1u;
static FxNativeDisplay *g_layers[2];

static void m_lock(void *m) { (void)m; pthread_mutex_lock(&g_gui_mu); }
static void m_unlock(void *m) { (void)m; pthread_mutex_unlock(&g_gui_mu); }
static void *m_find_row(uint32_t id, void *s) {
    (void)id; (void)s;
    return atomic_load(&g_remove_stuck) ? g_layers[0]->object : NULL;
}
static uint32_t m_remove(void *s, void *o) {
    (void)s;
    g_remove_seq = ++g_ev_seq;
    if (atomic_load(&g_remove_stuck)) return 0u;
    for (uint32_t i = 0u; i < g_obj_count; ++i) {
        if (g_obj_list[i] == o) {
            for (uint32_t j = i + 1u; j < g_obj_count; ++j) g_obj_list[j - 1u] = g_obj_list[j];
            g_obj_list[--g_obj_count] = NULL;
            return 1u;
        }
    }
    return 1u;
}
static uint32_t m_insert(void *s, void *o) {
    (void)s;
    if (atomic_load(&g_insert_fail)) return 0u;
    for (uint32_t i = 0u; i < g_obj_count; ++i) assert(g_obj_list[i] != o);
    assert(g_obj_count < 4u);
    g_obj_list[g_obj_count++] = o;
    return 1u;
}
static void *m_cur_page(void) { return &g_page; }
static uint32_t m_page_id(void *p) { (void)p; return 1u; }
static uint32_t m_view_state(void *p) { (void)p; return 1u; }
static void m_vis_cb(void *s, uint32_t v) { (void)s; (void)v; g_vis_seq = ++g_ev_seq; atomic_fetch_add(&g_vis_calls, 1u); }
static uint32_t m_draw(void *s, void *a, void *b) { (void)s; (void)a; (void)b; g_draw_seq = ++g_ev_seq; return 1u; }
static void m_submit(void *p, uint32_t a, uint32_t b) { (void)p; (void)a; (void)b; }
static void m_tgt_en(uint32_t a, uint32_t b, uint32_t c, uint32_t d) { (void)a; (void)b; (void)c; (void)d; }
static void m_bind(void *o) { (void)o; g_bind_seq = ++g_ev_seq; }
static void m_clear(const uint16_t *r, const uint32_t *s, void *x) { (void)r; (void)s; (void)x; g_clear_seq = ++g_ev_seq; }
static uint32_t m_cur_dev(void) { return atomic_load(&g_fake_cur_dev); }
static uint32_t m_global_tgt(uint32_t idx) { (void)idx; return 1u; }

const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = 0x1000u,
    .ram_end = UINTPTR_MAX,
    .gui_mutex = 1u,
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .gui_object_remove = (uintptr_t)m_remove,
    .gui_object_insert = (uintptr_t)m_insert,
    .native_current_page = (uintptr_t)m_cur_page,
    .native_transparent_clear_rectangle = (uintptr_t)m_clear,
    .gui_set_visible = (uintptr_t)m_vis_cb,
    .gui_extended_draw_body = (uintptr_t)m_draw,
    .native_menu_compositor_submit = (uintptr_t)m_submit,
    .native_graphics_target_enable = (uintptr_t)m_tgt_en,
    .gui_bind_target = (uintptr_t)m_bind,
    .native_view_id = (uintptr_t)m_page_id,
    .native_view_state = (uintptr_t)m_view_state,
    .current_view_pointer = (uintptr_t)&g_cur_view_ptr,
    .native_graphics_current_device = (uintptr_t)m_cur_dev,
    .native_global_target = (uintptr_t)m_global_tgt,
    .native_menu_find_row_by_id = (uintptr_t)m_find_row,
    .shooting_view_id = 1u,
    .native_menu_progress = 1u,
};

static uint32_t collect_fn(void *ctx, FxNativeDisplay **out, uint32_t cap) {
    (void)ctx;
    uint32_t n = 0u;
    for (uint32_t i = 0u; i < 2u && n < cap; ++i)
        if (atomic_load_explicit(&g_layers[i]->attached, memory_order_acquire))
            out[n++] = g_layers[i];
    return n;
}
static void *sync_worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 600 && !atomic_load(&g_stop); ++i)
        (void)fx_native_display_sync_global_order(collect_fn, NULL, NULL);
    return NULL;
}
static void *detach_worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 300; ++i) {
        pthread_mutex_lock(&g_gui_mu);
        if (g_obj_count == 0u) { g_obj_list[g_obj_count++] = g_layers[0]->object; }
        g_layers[0]->attached = 1u;
        g_hooks.scene_layers.global_attach_count = 2u;
        pthread_mutex_unlock(&g_gui_mu);
        fx_native_display_detach(g_layers[0]);
    }
    return NULL;
}
int main(void) {
    FxNativeDisplay d1, d2;
    memset(&d1, 0, sizeof(d1)); memset(&d2, 0, sizeof(d2));
    d1.attached = 1u; d1.global_overlay = 1u; d1.surface = g_surf; d1.width = 64u; d1.height = 64u;
    d2.attached = 1u; d2.global_overlay = 1u; d2.surface = g_surf; d2.width = 64u; d2.height = 64u;
    d1.application = (uintptr_t)g_page; d2.application = (uintptr_t)g_page;
    d1.target[0] = 1u; d1.target[2] = 1u; d2.target[0] = 1u; d2.target[2] = 1u;
    memcpy(g_surf + 0x108u, d1.target, sizeof(d1.target));
    g_layers[0] = &d1; g_layers[1] = &d2;
    g_obj_list[0] = d1.object; g_obj_list[1] = d2.object; g_obj_count = 2u;
    g_hooks.scene_layers.global_attach_count = 2u;
    g_hooks.scene_layers.global_surface = g_surf;

    /* 1. Concurrent sync_global_order() vs detach() mutating non-atomic g_obj_list! */
    pthread_t th1, th2, th3;
    assert(pthread_create(&th1, NULL, sync_worker, NULL) == 0);
    assert(pthread_create(&th2, NULL, sync_worker, NULL) == 0);
    assert(pthread_create(&th3, NULL, detach_worker, NULL) == 0);
    pthread_join(th3, NULL);
    atomic_store(&g_stop, 1u);
    pthread_join(th1, NULL);
    pthread_join(th2, NULL);

    /* 2. HIGH-1 (Round-2): last global owns_target detach clears BEFORE remove,
     *    and restores visibility / calls draw_body STRICTLY AFTER remove! */
    g_ev_seq = g_bind_seq = g_remove_seq = g_clear_seq = g_vis_seq = g_draw_seq = 0u;
    d1.attached = 1u; d2.attached = 0u; d1.gate = &g_gate;
    g_hooks.scene_layers.global_attach_count = 1u;
    g_hooks.scene_layers.global_surface = g_surf;
    atomic_store(&g_fake_cur_dev, 1u);
    atomic_store(&g_remove_stuck, 1u);
    fx_native_display_detach(&d1);
    /* Failed removal must keep d1.attached==1 AND global_surface intact (no state tear!). */
    assert(d1.attached == 1u && g_hooks.scene_layers.global_surface == g_surf);
    assert(g_vis_seq == 0u && g_draw_seq == 0u);
    atomic_store(&g_remove_stuck, 0u);
    g_ev_seq = g_bind_seq = g_remove_seq = g_clear_seq = g_vis_seq = g_draw_seq = 0u;
    fx_native_display_detach(&d1);
    assert(g_bind_seq > 0u && g_clear_seq > g_bind_seq && g_remove_seq > g_clear_seq &&
           g_vis_seq > g_remove_seq && g_draw_seq > g_vis_seq);
    assert(d1.attached == 0u && g_hooks.scene_layers.global_surface == NULL);

    /* 3. HIGH-5: !owns_target detach still skips target clear cleanly and clears global_surface. */
    g_clear_seq = 0u; g_bind_seq = 0u;
    d1.attached = 1u;
    g_hooks.scene_layers.global_attach_count = 1u;
    g_hooks.scene_layers.global_surface = g_surf;
    atomic_store(&g_fake_cur_dev, 99u);
    fx_native_display_detach(&d1);
    assert(g_bind_seq == 0u && g_clear_seq == 0u);
    assert(g_hooks.scene_layers.global_surface == NULL);

    /* 4. Last-layer insert failure tears down shared target AND calls restore_visible. */
    atomic_store(&g_fake_cur_dev, 1u);
    d1.attached = 1u; d2.attached = 1u;
    g_hooks.scene_layers.global_attach_count = 2u;
    g_hooks.scene_layers.global_surface = g_surf;
    atomic_store(&g_vis_calls, 0u);
    atomic_store(&g_insert_fail, 1u);
    assert(fx_native_display_sync_global_order(collect_fn, NULL, NULL) == FX_IO);
    assert(d1.attached == 0u && d2.attached == 0u);
    assert(g_hooks.scene_layers.global_attach_count == 0u);
    assert(g_hooks.scene_layers.global_surface == NULL);
    assert(atomic_load(&g_vis_calls) == 1u);
    printf("H05_OK\n");
    return 0;
}
"""

H06_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_mmu.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>

static FxNativeL3Pool g_pool;
static _Atomic uint32_t g_mmu_lock = 0u, g_stop = 0u, g_taken = 0u, g_obs_ready = 0u;
static const uint32_t MAX_T = 512u;

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}
static void *my_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, bytes); }
static void my_free(void *p) { free(p); }
static FxResult my_pa(void *ctx, uintptr_t va, uint64_t *pa) { (void)ctx; *pa = (uint64_t)va & ~UINT64_C(4095); return FX_OK; }

static void *taker(void *arg) {
    (void)arg;
    for (int i = 0; i < 600; ++i) {
        while (atomic_exchange_explicit(&g_mmu_lock, 1u, memory_order_acquire)) {}
        uint64_t va = 0u, pa = 0u;
        if (fx_native_l3_pool_take_locked(&g_pool, &va, &pa) == FX_OK)
            atomic_fetch_add(&g_taken, 1u);
        atomic_store_explicit(&g_mmu_lock, 0u, memory_order_release);
        sched_yield();
    }
    return NULL;
}
static void *observer(void *arg) {
    (void)arg;
    atomic_store_explicit(&g_obs_ready, 1u, memory_order_release);
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        uint32_t avail = fx_native_l3_pool_available(&g_pool);
        uint64_t c = atomic_load_explicit(&g_pool.counts, memory_order_acquire);
        uint32_t total = (uint32_t)(c >> 32u);
        uint32_t free_t = (uint32_t)(c & UINT32_MAX);
        assert(free_t <= total);
        assert(total <= MAX_T);
        assert(avail <= MAX_T);
    }
    return NULL;
}
int main(void) {
    fx_native_l3_pool_init(&g_pool, MAX_T);
    pthread_t t_take, t_obs;
    assert(pthread_create(&t_take, NULL, taker, NULL) == 0);
    assert(pthread_create(&t_obs, NULL, observer, NULL) == 0);
    while (!atomic_load_explicit(&g_obs_ready, memory_order_acquire)) sched_yield();
    for (uint32_t target = 16u; target <= MAX_T; target += 16u) {
        (void)fx_native_l3_pool_ensure(&g_pool, target, my_alloc, my_free, my_pa, NULL);
        sched_yield();
    }
    pthread_join(t_take, NULL);
    atomic_store_explicit(&g_stop, 1u, memory_order_release);
    pthread_join(t_obs, NULL);

    uint32_t actual_total = 0u, actual_free = 0u, actual_used = 0u;
    for (FxNativeL3Chunk *c = atomic_load(&g_pool.chunks); c; ) {
        FxNativeL3Chunk *next = c->next;
        for (uint32_t i = 0u; i < c->count; ++i) {
            ++actual_total;
            if (c->entries[i].in_use) ++actual_used;
            else ++actual_free;
        }
        free(c->raw_alloc);
        free(c);
        c = next;
    }
    assert(actual_total == fx_native_l3_pool_total(&g_pool));
    assert(actual_free == fx_native_l3_pool_free(&g_pool));
    assert(actual_used == atomic_load(&g_taken));
    printf("H06_OK\n");
    return 0;
}
"""

NVM_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_nvm_virtual.h"
#include "fenestra_nvm_guard.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxNvmVirtualStore g_store;
static pthread_mutex_t g_disk_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_disk[2][1024];
static uint32_t g_disk_len[2];
static int g_disk_present[2];
static _Atomic int g_stop = 0;

static void *n_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void n_free(void *p) { free(p); }
static uint64_t n_now(void) { return 2000u; }
static int32_t n_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    int slot = p[strlen(p) - 1] == '1' ? 1 : 0;
    pthread_mutex_lock(&g_disk_mu);
    if (flags == 0u && !g_disk_present[slot]) { pthread_mutex_unlock(&g_disk_mu); return (int32_t)UINT32_C(0x80000010); }
    pthread_mutex_unlock(&g_disk_mu);
    return slot + 1;
}
static uint32_t n_read(int32_t fd, void *b, uint32_t n, uint32_t *a) {
    int slot = fd - 1;
    pthread_mutex_lock(&g_disk_mu);
    uint32_t k = g_disk_len[slot] < n ? g_disk_len[slot] : n;
    if (k) memcpy(b, g_disk[slot], k);
    *a = k;
    pthread_mutex_unlock(&g_disk_mu);
    return 0u;
}
static uint32_t n_write(int32_t fd, const void *b, uint32_t n, uint32_t *a, void *r) {
    (void)r;
    int slot = fd - 1;
    assert(n <= sizeof(g_disk[0]));
    pthread_mutex_lock(&g_disk_mu);
    memcpy(g_disk[slot], b, n); g_disk_len[slot] = n; g_disk_present[slot] = 1;
    *a = n;
    pthread_mutex_unlock(&g_disk_mu);
    return 0u;
}
static uint32_t n_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t n_unlink(const char *p) {
    int slot = p[strlen(p) - 1] == '1' ? 1 : 0;
    pthread_mutex_lock(&g_disk_mu);
    g_disk_present[slot] = 0; g_disk_len[slot] = 0u;
    pthread_mutex_unlock(&g_disk_mu);
    return 0u;
}
static uint32_t n_mkdir(const char *p) { (void)p; return 0u; }

/* Real fx_port_nvm_guard_latch() extracted verbatim from all 3 ports! */
#define FX_TEST_CARD_INPUTS 1
typedef struct { _Atomic uint32_t nvm_guard_latched; } State;
static State g_state;
static int g_on_latch_rc;
static int g_on_latch(void) { return g_on_latch_rc; }
/*__REAL_PORT_LATCHES__*/

static void *writer_fn(void *arg) {
    (void)arg;
    uint8_t buf[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    uint32_t ok_writes = 0u;
    for (int i = 0; i < 400; ++i) {
        buf[0] = (uint8_t)i;
        int wr = fx_nvm_virtual_write(&g_store, 0x0du, buf, sizeof(buf));
        if (wr == 1) ++ok_writes;
        (void)fx_nvm_virtual_read(&g_store, 0x0du, buf, sizeof(buf));
        if ((i & 31) == 0) (void)fx_nvm_virtual_erase(&g_store, 0x0du);
    }
    assert(ok_writes > 0u);
    return NULL;
}
static void *flusher_fn(void *arg) {
    (void)arg;
    while (!atomic_load(&g_stop)) {
        FxResult pr = fx_nvm_virtual_poll_flush(&g_store, 3000u, 1);
        assert(pr == FX_OK || pr == FX_BUSY);
        uint32_t st = fx_nvm_virtual_status(&g_store, 1, 0);
        assert(st <= 4u);
        sched_yield();
    }
    return NULL;
}
static void *clearer_fn(void *arg) {
    (void)arg;
    FxNvmReplaySpec spec = {0x0du, 8u, 0u};
    while (!atomic_load(&g_stop)) {
        FxResult cr = fx_nvm_virtual_clear(&g_store, &spec, 1u);
        assert(cr == FX_OK || cr == FX_BUSY);
        sched_yield();
    }
    return NULL;
}
int main(void) {
    /*__CALL_PORT_LATCHES__*/

    FxNvmVirtualIO io = {n_alloc, n_free, n_open, n_read, n_write, n_close, n_unlink, n_mkdir, n_now, 0, 'A', "606D61", {1}};
    FxNvmReplaySpec spec = {0x0du, 8u, 0u};
    assert(fx_nvm_virtual_activate(&g_store, &io, &spec, 1u) == FX_OK);
    /* Deterministic write/readback round-trip before stress. */
    uint8_t tx[8] = {0xde, 0xad, 0xbe, 0xef, 1, 2, 3, 4}, rx[8] = {0};
    assert(fx_nvm_virtual_write(&g_store, 0x0du, tx, sizeof(tx)) == 1);
    assert(fx_nvm_virtual_read(&g_store, 0x0du, rx, sizeof(rx)) == 1);
    assert(memcmp(tx, rx, sizeof(tx)) == 0);
    pthread_t tw, tf, tc;
    assert(pthread_create(&tw, NULL, writer_fn, NULL) == 0);
    assert(pthread_create(&tf, NULL, flusher_fn, NULL) == 0);
    assert(pthread_create(&tc, NULL, clearer_fn, NULL) == 0);
    pthread_join(tw, NULL);
    atomic_store(&g_stop, 1);
    pthread_join(tf, NULL);
    pthread_join(tc, NULL);
    assert(fx_nvm_virtual_clear(&g_store, &spec, 1u) == FX_OK);
    /* Post-stress deterministic round-trip after clear. */
    assert(fx_nvm_virtual_write(&g_store, 0x0du, tx, sizeof(tx)) == 1);
    memset(rx, 0, sizeof(rx));
    assert(fx_nvm_virtual_read(&g_store, 0x0du, rx, sizeof(rx)) == 1);
    assert(memcmp(tx, rx, sizeof(tx)) == 0);
    printf("NVM_OK\n");
    return 0;
}
"""


def _extract_real_port_latches(fail_open_zr: bool = False) -> tuple[str, str]:
    import re
    ports = (
        ('zr_c110', ROOT / 'src/platform/zr_c110/menu.c'),
        ('z9_c532', ROOT / 'src/platform/z9_c532/menu.c'),
        ('z63_c201', ROOT / 'src/platform/z63_c201/menu.c'),
    )
    defs, calls = [], []
    for label, path in ports:
        txt = path.read_text(encoding='utf-8')
        m = re.search(r'int fx_port_nvm_guard_latch\(void\)\s*\{.*?\n\}', txt, re.S)
        assert m is not None, f'missing fx_port_nvm_guard_latch in {label}'
        body = m.group(0)
        body = body.replace('fx_port_nvm_guard_latch', f'latch_{label}', 1)
        body = body.replace('FX_CARD_PORT_INPUTS', 'FX_TEST_CARD_INPUTS')
        body = body.replace('fx_card_port_nvm_on_latch()', 'g_on_latch()')
        body = body.replace('state()', '(&g_state)')
        body = body.replace('__asm__ volatile("dmb ish":::"memory");', 'atomic_thread_fence(memory_order_release);')
        body = body.replace('FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(1u)', '0')
        if fail_open_zr and label == 'zr_c110':
            fail_closed = ('if(rc!=FX_OK) {\n'
                           '                atomic_store_explicit(&s->nvm_guard_latched,0u,memory_order_release);\n'
                           '                return rc;\n'
                           '            }')
            assert fail_closed in body
            body = body.replace(fail_closed, '(void)rc; /* mutant: fail open */', 1)
        defs.append(body)
        calls.append(
            f'    atomic_store(&g_state.nvm_guard_latched, 0u);\n'
            f'    g_on_latch_rc = FX_BUSY; assert(latch_{label}() == FX_BUSY && atomic_load(&g_state.nvm_guard_latched) == 0u);\n'
            f'    g_on_latch_rc = FX_IO; assert(latch_{label}() == FX_IO && atomic_load(&g_state.nvm_guard_latched) == 0u);\n'
            f'    g_on_latch_rc = FX_OK; assert(latch_{label}() == FX_OK && atomic_load(&g_state.nvm_guard_latched) == 1u);\n'
            f'    g_on_latch_rc = FX_IO; assert(latch_{label}() == FX_OK && atomic_load(&g_state.nvm_guard_latched) == 1u);\n'
        )
    return '\n'.join(defs), '\n'.join(calls)


class WslSanitizerTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _wsl_ready():
            self.skipTest('WSL ubuntu-noble GCC 13 sanitizers unavailable')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)

    def test_h10_tsan_asan_and_mutants(self) -> None:
        srcs = [ROOT / 'src/startup_service.c', ROOT / 'src/startup_files.c',
                ROOT / 'src/startup.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c']
        with tempfile.TemporaryDirectory(prefix='fenestra-t1-h10-', dir=TMP_ROOT) as tmp:
            folder = Path(tmp)
            for san in ('tsan', 'asan'):
                r = _compile_run_wsl(folder, f'h10_{san}', srcs, H10_HARNESS, san)
                self.assertEqual(r.returncode, 0, f'H10 {san} failed:\n{r.stdout}\n{r.stderr}')
                self.assertIn('H10_OK', r.stdout)
            txt = (ROOT / 'src/startup_service.c').read_text(encoding='utf-8')
            # Mutant 1: drop !cw_ok FX_TIMEOUT recording -> Phase 4 MUST fail!
            mut1 = folder / 'startup_service_mut1.c'
            old1 = 'else if(!cw_ok && s->journal.phase==FX_STARTUP_RUNNING)'
            self.assertIn(old1, txt)
            mut1.write_text(txt.replace(old1, 'else if(0)', 1), encoding='utf-8', newline='\n')
            rm1 = _compile_run_wsl(folder, 'h10_mut1', [mut1, *srcs[1:]], H10_HARNESS, 'asan')
            self.assertNotEqual(rm1.returncode, 0, 'H10 mutant1 (!cw_ok) unexpectedly passed!')
            self.assertIn('Assertion', rm1.stderr)
            self.assertIn('FX_TIMEOUT', rm1.stderr)
            # Mutant 2: drop stopped==FX_OK before clean_shutdown -> Phase 1 MUST fail!
            mut2 = folder / 'startup_service_mut2.c'
            old2 = 'if(stopped==FX_OK && cw_ok && s->journal.phase==FX_STARTUP_RUNNING)'
            self.assertIn(old2, txt)
            mut2.write_text(txt.replace(old2, 'if(cw_ok && s->journal.phase==FX_STARTUP_RUNNING)', 1), encoding='utf-8', newline='\n')
            rm2 = _compile_run_wsl(folder, 'h10_mut2', [mut2, *srcs[1:]], H10_HARNESS, 'asan')
            self.assertNotEqual(rm2.returncode, 0, 'H10 mutant2 (stopped!=FX_OK) unexpectedly passed!')
            self.assertIn('g_exists[FX_STARTUP_FLAG] == 1', rm2.stderr)
            # Mutant 3: drop clean_shutdown_epoch guard in startup_files.c -> Phase 3 MUST fail!
            sftxt = (ROOT / 'src/startup_files.c').read_text(encoding='utf-8')
            mut3 = folder / 'startup_files_mut3.c'
            old3 = 'if(expected)'
            self.assertIn(old3, sftxt)
            mut3.write_text(sftxt.replace(old3, 'if(0)', 1), encoding='utf-8', newline='\n')
            rm3 = _compile_run_wsl(folder, 'h10_mut3', [srcs[0], mut3, *srcs[2:]], H10_HARNESS, 'asan')
            self.assertNotEqual(rm3.returncode, 0, 'H10 mutant3 (cancel TOCTOU) unexpectedly passed!')
            self.assertIn('FX_TIMEOUT', rm3.stderr)

    def test_h09_tsan_asan_and_mutants(self) -> None:
        base_txt = (ROOT / 'src/nor_redirect.c').read_text(encoding='utf-8')
        srcs = [ROOT / 'src/nor_redirect.c', ROOT / 'src/nor.c',
                ROOT / 'src/overlay_ranges.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c']
        old_enter = '    if (!enter(r)) return 0;\n    int unlinked = 0;'
        self.assertIn(old_enter, base_txt)
        inj = '    static _Atomic int fx_unlink_busy_once = 0;\n    if (sp->owner && sp->owner->module_segment_count && atomic_load(&sp->enabled) == SPAN_OFF && !atomic_exchange(&fx_unlink_busy_once, 1)) return 0;\n' + old_enter
        with tempfile.TemporaryDirectory(prefix='fenestra-t1-h09-', dir=TMP_ROOT) as tmp:
            folder = Path(tmp)
            # 1. Run UNMODIFIED src/nor_redirect.c for concurrent reader + dual-allocator TSan/ASan!
            for san in ('tsan', 'asan'):
                r = _compile_run_wsl(folder, f'h09_{san}', srcs, H09_HARNESS, san)
                self.assertEqual(r.returncode, 0, f'H09 {san} failed:\n{r.stdout}\n{r.stderr}')
                self.assertIn('H09_OK', r.stdout)
            # Mutant 1 on UNMODIFIED nor_redirect.c (no FX_TEST_AUTO_RESTORE!) -> MUST trigger ThreadSanitizer!
            mut1 = folder / 'nor_redirect_mut1.c'
            old1 = 'if (atomic_load_explicit(&r->active_copiers, memory_order_seq_cst) != 0u) return;'
            self.assertIn(old1, base_txt)
            mut1.write_text(base_txt.replace(old1, '/* mutant: ignore active_copiers */', 1), encoding='utf-8', newline='\n')
            rm1 = _compile_run_wsl(folder, 'h09_mut1', [mut1, *srcs[1:]], H09_HARNESS, 'tsan')
            self.assertNotEqual(rm1.returncode, 0, 'H09 mutant1 unexpectedly passed under TSan!')
            self.assertIn('ThreadSanitizer', rm1.stderr)
            # 2. Separate AUTO_RESTORE FX_BUSY retry check + Mutant 2 (MEDIUM-1)!
            nr_busy = folder / 'nor_redirect_busy.c'
            nr_busy.write_text(base_txt.replace(old_enter, inj, 1), encoding='utf-8', newline='\n')
            ra = _compile_run_wsl(folder, 'h09_auto', [nr_busy, *srcs[1:]], H09_HARNESS, 'asan', ['-DFX_TEST_AUTO_RESTORE=1'])
            self.assertEqual(ra.returncode, 0, f'H09 AUTO_RESTORE failed:\n{ra.stdout}\n{ra.stderr}')
            self.assertIn('H09_OK', ra.stdout)
            txt = nr_busy.read_text(encoding='utf-8')
            mut2 = folder / 'nor_redirect_mut2.c'
            old2 = 'if (!all_freed) return FX_BUSY;\n        bundle->restored = 1u;'
            self.assertIn(old2, txt)
            mut2.write_text(txt.replace(old2, 'bundle->restored = 1u;\n        if (!all_freed) return FX_BUSY;', 1), encoding='utf-8', newline='\n')
            rm2 = _compile_run_wsl(folder, 'h09_mut2', [mut2, *srcs[1:]], H09_HARNESS, 'asan', ['-DFX_TEST_AUTO_RESTORE=1'])
            self.assertNotEqual(rm2.returncode, 0, 'H09 mutant2 (auto_restore leak) unexpectedly passed!')
            self.assertIn('Assertion', rm2.stderr)
            self.assertIn('g_reg.global_spans == NULL', rm2.stderr)

    def test_h05_tsan_asan_and_mutants(self) -> None:
        srcs = [ROOT / 'src/native_display.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c']
        with tempfile.TemporaryDirectory(prefix='fenestra-t1-h05-', dir=TMP_ROOT) as tmp:
            folder = Path(tmp)
            for san in ('tsan', 'asan'):
                r = _compile_run_wsl(folder, f'h05_{san}', srcs, H05_HARNESS, san)
                self.assertEqual(r.returncode, 0, f'H05 {san} failed:\n{r.stdout}\n{r.stderr}')
                self.assertIn('H05_OK', r.stdout)
            txt = (ROOT / 'src/native_display.c').read_text(encoding='utf-8')
            # Mutant 1: drop lock()/unlock() in fx_native_display_sync_global_order -> TSan catches race on g_obj_list!
            mut1 = folder / 'native_display_mut1.c'
            old1 = '    lock();\n    FxNativeDisplay *ordered[FX_SCENE_MAX_LAYERS];\n    uint32_t n=collect(ctx,ordered,FX_SCENE_MAX_LAYERS);\n    FxResult err=n?reorder_global_locked(ordered,n,on_evict,ctx,&need_submit):FX_OK;\n    unlock();'
            self.assertIn(old1, txt)
            mut1.write_text(txt.replace(old1, old1.replace('    lock();', '    /* no lock */').replace('    unlock();', '    /* no unlock */'), 1),
                            encoding='utf-8', newline='\n')
            rm1 = _compile_run_wsl(folder, 'h05_mut1', [mut1, *srcs[1:]], H05_HARNESS, 'tsan')
            self.assertNotEqual(rm1.returncode, 0, 'H05 mutant1 (missing lock) unexpectedly passed TSan!')
            self.assertIn('ThreadSanitizer', rm1.stderr)
            # Mutant 2: drop gui_set_visible in finalize_global_surface_locked.
            mut2 = folder / 'native_display_mut2.c'
            old2 = 'if(fx_native_display_profile.gui_set_visible)'
            self.assertIn(old2, txt)
            mut2.write_text(txt.replace(old2, 'if(0)', 1), encoding='utf-8', newline='\n')
            rm2 = _compile_run_wsl(folder, 'h05_mut2', [mut2, *srcs[1:]], H05_HARNESS, 'asan')
            self.assertNotEqual(rm2.returncode, 0, 'H05 mutant2 (missing restore_visible) unexpectedly passed!')
            self.assertIn('Assertion', rm2.stderr)

    def test_h06_tsan_asan_and_mutant(self) -> None:
        srcs = [ROOT / 'src/native_mmu_engine.c', ROOT / 'src/memory.c']
        with tempfile.TemporaryDirectory(prefix='fenestra-t1-h06-', dir=TMP_ROOT) as tmp:
            folder = Path(tmp)
            for san in ('tsan', 'asan'):
                r = _compile_run_wsl(folder, f'h06_{san}', srcs, H06_HARNESS, san)
                self.assertEqual(r.returncode, 0, f'H06 {san} failed:\n{r.stdout}\n{r.stderr}')
                self.assertIn('H06_OK', r.stdout)
            mut = folder / 'native_mmu_engine_mut.c'
            txt = (ROOT / 'src/native_mmu_engine.c').read_text(encoding='utf-8')
            old = 'atomic_fetch_add_explicit(&pool->counts, ((uint64_t)take << 32u) | (uint64_t)take, memory_order_acq_rel);'
            self.assertIn(old, txt)
            mut.write_text(
                '#define _DEFAULT_SOURCE\n#include <unistd.h>\n' + txt.replace(
                    old,
                    'atomic_fetch_add_explicit(&pool->counts, (uint64_t)take, memory_order_acq_rel);\n'
                    '        usleep(20000);\n'
                    '        atomic_fetch_add_explicit(&pool->counts, ((uint64_t)take << 32u), memory_order_acq_rel);',
                    1,
                ),
                encoding='utf-8', newline='\n',
            )
            rm = _compile_run_wsl(folder, 'h06_mut', [mut, *srcs[1:]], H06_HARNESS, 'asan')
            self.assertNotEqual(rm.returncode, 0, 'H06 mutant unexpectedly passed!')
            self.assertIn('free_t <= total', rm.stderr)

    def test_nvm_tsan_asan_and_mutants(self) -> None:
        srcs = [ROOT / 'src/nvm_virtual.c', ROOT / 'src/nvm_guard.c', ROOT / 'src/memory.c']
        defs, calls = _extract_real_port_latches(fail_open_zr=False)
        harness = NVM_HARNESS.replace('/*__REAL_PORT_LATCHES__*/', defs).replace('/*__CALL_PORT_LATCHES__*/', calls)
        with tempfile.TemporaryDirectory(prefix='fenestra-t1-nvm-', dir=TMP_ROOT) as tmp:
            folder = Path(tmp)
            for san in ('tsan', 'asan'):
                r = _compile_run_wsl(folder, f'nvm_{san}', srcs, harness, san)
                self.assertEqual(r.returncode, 0, f'NVM {san} failed:\n{r.stdout}\n{r.stderr}')
                self.assertIn('NVM_OK', r.stdout)
            # Mutant 1: fail-open mutation on REAL extracted zr_c110 fx_port_nvm_guard_latch().
            defs_m, calls_m = _extract_real_port_latches(fail_open_zr=True)
            harness_m = NVM_HARNESS.replace('/*__REAL_PORT_LATCHES__*/', defs_m).replace('/*__CALL_PORT_LATCHES__*/', calls_m)
            rm1 = _compile_run_wsl(folder, 'nvm_mut1', srcs, harness_m, 'asan')
            self.assertNotEqual(rm1.returncode, 0, 'NVM fail-open latch mutant unexpectedly passed!')
            self.assertIn('Assertion', rm1.stderr)
            # Mutant 2: drop lock_enter/lock_leave in REAL src/nvm_virtual.c -> TSan MUST catch data race!
            vtxt = (ROOT / 'src/nvm_virtual.c').read_text(encoding='utf-8')
            mut2 = folder / 'nvm_virtual_mut2.c'
            old_le = 'static void lock_enter(FxNvmVirtualStore *s) {\n    while (atomic_exchange_explicit(&s->lock, 1u, memory_order_acquire))\n        nvm_yield();\n}'
            self.assertIn(old_le, vtxt)
            mut2.write_text(vtxt.replace(old_le, 'static void lock_enter(FxNvmVirtualStore *s) { (void)s; }', 1),
                            encoding='utf-8', newline='\n')
            rm2 = _compile_run_wsl(folder, 'nvm_mut2', [mut2, *srcs[1:]], harness, 'tsan')
            self.assertNotEqual(rm2.returncode, 0, 'NVM unlocked-cache mutant unexpectedly passed TSan!')
            self.assertIn('ThreadSanitizer', rm2.stderr)


if __name__ == '__main__':
    unittest.main()
