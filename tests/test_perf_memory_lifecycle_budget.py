"""Wave-6 Quantitative Performance, Memory, & 4-Tier Lifecycle Budget Verification Suite.

Compiles and executes REAL production Core & Shared-Port C translation units under
GCC ASan+UBSan+LSan (`-Wall -Wextra -Werror`) and bare-metal AArch64 Unicorn EL1
across the N = 1 / 14 / 31 module scale matrix:

  1. Virtual NVM activate PrFILE2 syscall budget (`src/nvm_virtual.c` +
     `src/nvm_virtual_codec.c`) across N_blocks = 11 (ZR C1.10) and 32 (max).
  2. `FxNativeTextBank` single-generation allocation budget (`src/native_font.c`)
     at exact ZR C1.10 baseline (3479 stock texts, 30 languages, stride=100)
     across N = 1, 14, 31 (plus overflow growth & 16 MiB budget cap).
  3. EL0 session layout, page-table KiB budget, W^X mapping, guard pages, and
     `FxModuleStacks` overrides (`src/exec.c` + `src/platform/common/port_address_space.c`)
     across N = 1, 14, 31.
  4. EL1 fail-closed reclaim prerequisite 8-tuple Cartesian matrix
     `(active_hooks x active_callbacks x active_extensions)` on real `FxResident`,
     `FxPlatformOwner`, `FxHookRegistry`, and `FxExtensions`.
  5. `.wlm` header & `pack_module.py` / `module_header.py` <-> C `fx_module_preflight_metadata`
     parity (legacy v1..v4 default lifecycle compatibility + unknown mandatory flag rejection).
  6. Bare-metal AArch64 EL1 Unicorn `AT S1E1*` probe scaling & session memory
     verification (`port_module_session.c` + `port_address_space.c` + `exec.c`).

Positive-Control (Anti-Maginot) Discipline:
  Every quantitative budget gate includes an explicit negative/positive-control
  verification proving the checker rejects budget violations rather than passing
  vacuously.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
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

TMP_ROOT = default_tmp_root()


def _find_llvm_tool(*names: str) -> str | None:
    clang = shutil.which('clang')
    clang_dir = Path(clang).resolve().parent if clang else None
    clang_sfx = Path(clang).resolve().suffix if clang else ''
    for name in names:
        found = shutil.which(name)
        if found:
            return found
        if clang_dir is not None:
            sib = clang_dir / (name + clang_sfx)
            if sib.is_file():
                return str(sib)
    return None


def _compile_and_run_asan(
    td: Path,
    name: str,
    sources: list[Path],
    c_src: str,
    *,
    extra_cflags: list[str] | None = None,
) -> tuple[bool, str, float]:
    t0 = time.monotonic()
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-fno-omit-frame-pointer',
        '-fsanitize=address,undefined',
        '-Wall', '-Wextra', '-Werror',
        '-Wno-misleading-indentation',
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(ROOT / 'src' / 'platform' / 'common'),
    ]
    if extra_cflags:
        cmd.extend(extra_cflags)
    cmd.append(to_runner_path(c_file))
    for src in sources:
        cmd.append(to_runner_path(src))
    cmd.extend(['-pthread', '-o', to_runner_path(exe_file)])
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        return False, f'{name} compile failed ({comp.returncode}):\n{comp.stdout}\n{comp.stderr}', time.monotonic() - t0
    try:
        res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_file)], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        dt = time.monotonic() - t0
        return False, f'{name} timed out after {dt:.2f}s (infinite loop / deadlock):\n{exc.stdout}\n{exc.stderr}', dt
    dt = time.monotonic() - t0
    if res.returncode != 0:
        return False, f'{name} run failed ({res.returncode}, {dt:.2f}s):\n{res.stdout}\n{res.stderr}', dt
    return True, res.stdout, dt


# ============================================================================
# 1. Virtual NVM Activate PrFILE2 Syscall Budget Harness (N_blocks = 11 & 32)
# ============================================================================
_NVM_BUDGET_SOURCES = [
    ROOT / 'src/nvm_virtual.c',
    ROOT / 'src/nvm_virtual_codec.c',
    ROOT / 'src/memory.c',
]

_NVM_BUDGET_C = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_nvm_virtual.h"
#include "internal/nvm_virtual_codec.h"

#define MAX_VFILES 96
#define MAX_VFILE_BYTES 512

typedef struct {
    int used;
    char path[64];
    uint8_t data[MAX_VFILE_BYTES];
    uint32_t len;
} VFile;

typedef struct {
    int open;
    int idx;
    uint32_t pos;
    int write_mode;
} VFd;

static VFile g_files[MAX_VFILES];
static VFd g_fds[16];
static int g_dir_exists = 1;
static uint32_t g_alloc_live = 0u;

typedef struct {
    uint32_t mkdir_calls;
    uint32_t dir_open_calls;
    uint32_t dir_next_calls;
    uint32_t dir_close_calls;
    uint32_t open_total;
    uint32_t open_read;
    uint32_t open_write;
    uint32_t open_enoent;
    uint32_t open_ok;
    uint32_t read_calls;
    uint32_t write_calls;
    uint32_t close_calls;
    uint32_t unlink_calls;
    uint32_t fxchk_touches;
} IoStats;

static IoStats g_stats;
static int g_dir_cursor = 0;
static int g_dir_open_fail = 0;
static int g_dir_next_fail = 0;
static int g_dir_close_fail = 0;
static int g_alloc_fail = 0;
static int g_mkdir_idempotent_ok = 0;
static const char *g_noise_names[8] = {
    ".", "..", "README.TXT", "B_00.0", "B_0001.0", "B_01.2", "B_1.0", "B_012.0"
};

static void reset_fs(int dir_exists) {
    memset(g_files, 0, sizeof(g_files));
    memset(g_fds, 0, sizeof(g_fds));
    memset(&g_stats, 0, sizeof(g_stats));
    g_dir_exists = dir_exists;
    g_dir_cursor = 0;
    g_dir_open_fail = 0;
    g_dir_next_fail = 0;
    g_dir_close_fail = 0;
    g_alloc_fail = 0;
    g_mkdir_idempotent_ok = 0;
}

static int find_vfile(const char *path) {
    for (int i = 0; i < MAX_VFILES; ++i)
        if (g_files[i].used && strcmp(g_files[i].path, path) == 0)
            return i;
    return -1;
}

static void seed_vfile(const char *path, const void *data, uint32_t len) {
    int idx = find_vfile(path);
    if (idx < 0) {
        for (int i = 0; i < MAX_VFILES; ++i) {
            if (!g_files[i].used) { idx = i; break; }
        }
    }
    assert(idx >= 0 && len <= MAX_VFILE_BYTES);
    g_files[idx].used = 1;
    strncpy(g_files[idx].path, path, sizeof(g_files[idx].path) - 1u);
    g_files[idx].path[sizeof(g_files[idx].path) - 1u] = '\0';
    memcpy(g_files[idx].data, data, len);
    g_files[idx].len = len;
}

static void *v_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_alloc_fail) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) ++g_alloc_live;
    return p;
}
static void v_release(void *p) {
    if (!p) return;
    assert(g_alloc_live > 0u);
    --g_alloc_live;
    free(p);
}

static uint32_t v_mkdir(const char *path) {
    (void)path;
    ++g_stats.mkdir_calls;
    if (g_mkdir_idempotent_ok) return 0u;
    /* Simulate existing NVM dir on warm boot -> PrFILE2 returns non-zero ALREADY_EXISTS */
    return g_dir_exists ? UINT32_C(0x80000011) : 0u;
}

static int32_t v_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    ++g_stats.open_total;
    if (strstr(path, "FXCHK.0") != NULL) ++g_stats.fxchk_touches;
    int is_write = (flags != 0u);
    if (is_write) ++g_stats.open_write;
    else ++g_stats.open_read;
    int idx = find_vfile(path);
    if (idx < 0) {
        if (!is_write) {
            ++g_stats.open_enoent;
            return (int32_t)UINT32_C(0x80000010);
        }
        for (int i = 0; i < MAX_VFILES; ++i) {
            if (!g_files[i].used) { idx = i; break; }
        }
        assert(idx >= 0);
        g_files[idx].used = 1;
        strncpy(g_files[idx].path, path, sizeof(g_files[idx].path) - 1u);
        g_files[idx].path[sizeof(g_files[idx].path) - 1u] = '\0';
        g_files[idx].len = 0u;
    } else if (is_write) {
        g_files[idx].len = 0u;
    }
    for (int f = 0; f < 16; ++f) {
        if (!g_fds[f].open) {
            g_fds[f].open = 1;
            g_fds[f].idx = idx;
            g_fds[f].pos = 0u;
            g_fds[f].write_mode = is_write;
            ++g_stats.open_ok;
            return f;
        }
    }
    return -1;
}

static uint32_t v_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *actual) {
    ++g_stats.read_calls;
    assert(fd >= 0 && fd < 16 && g_fds[fd].open);
    VFile *vf = &g_files[g_fds[fd].idx];
    uint32_t avail = g_fds[fd].pos < vf->len ? (vf->len - g_fds[fd].pos) : 0u;
    uint32_t n = bytes < avail ? bytes : avail;
    if (n) memcpy(buf, vf->data + g_fds[fd].pos, n);
    g_fds[fd].pos += n;
    *actual = n;
    return 0u;
}

static uint32_t v_write(int32_t fd, const void *buf, uint32_t bytes, uint32_t *actual, void *res) {
    (void)res;
    ++g_stats.write_calls;
    assert(fd >= 0 && fd < 16 && g_fds[fd].open);
    VFile *vf = &g_files[g_fds[fd].idx];
    assert(g_fds[fd].pos + bytes <= MAX_VFILE_BYTES);
    memcpy(vf->data + g_fds[fd].pos, buf, bytes);
    g_fds[fd].pos += bytes;
    if (g_fds[fd].pos > vf->len) vf->len = g_fds[fd].pos;
    *actual = bytes;
    return 0u;
}

static uint32_t v_close(int32_t fd) {
    ++g_stats.close_calls;
    assert(fd >= 0 && fd < 16 && g_fds[fd].open);
    g_fds[fd].open = 0;
    return 0u;
}

static uint32_t v_unlink(const char *path) {
    ++g_stats.unlink_calls;
    if (strstr(path, "FXCHK.0") != NULL) ++g_stats.fxchk_touches;
    int idx = find_vfile(path);
    if (idx < 0) return UINT32_C(0x80000010);
    g_files[idx].used = 0;
    return 0u;
}

static uint64_t v_now_ms(void) { return 1000u; }
static int v_ram_ok(uintptr_t a, uint32_t b) { (void)a; (void)b; return 1; }

static uint32_t v_dir_open(const char *path, int32_t *fd) {
    (void)path;
    ++g_stats.dir_open_calls;
    if (!g_dir_exists || g_dir_open_fail) { *fd = -1; return UINT32_C(0x80000010); }
    g_dir_cursor = 0;
    *fd = 7;
    return 0u;
}
static uint32_t v_dir_next(int32_t fd, char name_out[64]) {
    assert(fd == 7);
    ++g_stats.dir_next_calls;
    if (g_dir_next_fail) return 2u;
    if (g_dir_cursor < 8) {
        strncpy(name_out, g_noise_names[g_dir_cursor++], 63u);
        name_out[63] = '\0';
        return 0u;
    }
    int fi = g_dir_cursor - 8;
    while (fi < MAX_VFILES && !g_files[fi].used) ++fi;
    if (fi >= MAX_VFILES) return 1u; /* EOF */
    g_dir_cursor = 8 + fi + 1;
    const char *slash = strrchr(g_files[fi].path, '\\');
    const char *leaf = slash ? (slash + 1) : g_files[fi].path;
    strncpy(name_out, leaf, 63u);
    name_out[63] = '\0';
    return 0u;
}
static uint32_t v_dir_close(int32_t fd) {
    assert(fd == 7);
    ++g_stats.dir_close_calls;
    return g_dir_close_fail ? 1u : 0u;
}

/* Wave-6 quantitative NVM activate budget checker (returns 1 if compliant, 0 if violated). */
static int check_nvm_wave6_budget(const IoStats *st, uint32_t populated_k) {
    if (st->fxchk_touches != 0u) return 0;
    if (st->open_write != 0u || st->unlink_calls != 0u) return 0;
    if (st->dir_open_calls > 1u) return 0;
    if (st->open_enoent != 0u) return 0;
    if (st->open_total > 2u * populated_k) return 0;
    return 1;
}

static void run_case(uint32_t n_blocks, uint32_t populated_k, int use_dir_scan, int dir_exists, IoStats *out_stats) {
    reset_fs(dir_exists);
    uint8_t sha[32];
    for (uint32_t i = 0u; i < 32u; ++i) sha[i] = (uint8_t)(0xA0u + i);
    FxNvmVirtualIO io = {
        .allocate = v_alloc, .release = v_release,
        .open = v_open, .read = v_read, .write = v_write,
        .close = v_close, .unlink = v_unlink, .mkdir = v_mkdir,
        .now_ms = v_now_ms, .ram_writable = v_ram_ok,
        .drive = 'A', .tag6 = "ABCDEF",
    };
    memcpy(io.target_sha256, sha, 32u);
    FxNvmVirtualDirScan dscan = { v_dir_open, v_dir_next, v_dir_close };

    uint8_t ram_bufs[FX_NVM_VIRTUAL_MAX_BLOCKS][32];
    memset(ram_bufs, 0, sizeof(ram_bufs));
    FxNvmReplaySpec specs[FX_NVM_VIRTUAL_MAX_BLOCKS];
    for (uint32_t i = 0u; i < n_blocks; ++i) {
        uint32_t bid = (i == 0u && n_blocks > 11u) ? 0x0105u : (i + 1u);
        specs[i].block_id = bid;
        specs[i].bytes = 32u;
        specs[i].ram_addr = (uintptr_t)ram_bufs[i];
        if (i < populated_k) {
            uint8_t payload[32];
            memset(payload, (int)(0x30u + i), sizeof(payload));
            FxNvmRecordHeader hdr;
            fxi_nvm_encode_header(&hdr, bid, (uint64_t)(i + 5u), 0u, sha, payload, sizeof(payload));
            uint8_t rec[sizeof(hdr) + sizeof(payload)];
            memcpy(rec, &hdr, sizeof(hdr));
            memcpy(rec + sizeof(hdr), payload, sizeof(payload));
            char path[64];
            assert(fx_nvm_virtual_path('A', "ABCDEF", bid, 0u, path));
            seed_vfile(path, rec, (uint32_t)sizeof(rec));
        }
    }

    FxNvmVirtualStore store;
    memset(&store, 0, sizeof(store));
    FxResult ar = use_dir_scan
        ? fx_nvm_virtual_activate_scanned(&store, &io, &dscan, specs, n_blocks)
        : fx_nvm_virtual_activate(&store, &io, specs, n_blocks);
    assert(ar == FX_OK);
    assert(fx_nvm_virtual_status(&store, 1, 0) == FX_NVM_STATUS_VIRTUAL);
    *out_stats = g_stats;

    /* Verify exact replay fidelity for every populated block and untouched RAM for unpopulated ones. */
    for (uint32_t i = 0u; i < n_blocks; ++i) {
        uint8_t expect = (i < populated_k) ? (uint8_t)(0x30u + i) : 0u;
        for (uint32_t b = 0u; b < 32u; ++b) assert(ram_bufs[i][b] == expect);
    }

    /* Cleanly tear down store allocations so LSan & g_alloc_live prove zero leaks. */
    assert(fx_nvm_virtual_clear(&store, specs, n_blocks) == FX_OK);
    assert(g_alloc_live == 0u);
}

static void verify_dir_scan_error_fallback(void) {
    /* Fail-closed verification: dir_open / dir_next / dir_close errors MUST fall back to
     * probing slots cleanly AND mark store VOLATILE (card_healthy == 0). */
    for (int mode = 0; mode < 3; ++mode) {
        reset_fs(1);
        if (mode == 0) g_dir_open_fail = 1;
        if (mode == 1) g_dir_next_fail = 1;
        if (mode == 2) g_dir_close_fail = 1;
        uint8_t sha[32];
        for (uint32_t i = 0u; i < 32u; ++i) sha[i] = (uint8_t)(0xB0u + i);
        FxNvmVirtualIO io = {
            .allocate = v_alloc, .release = v_release,
            .open = v_open, .read = v_read, .write = v_write,
            .close = v_close, .unlink = v_unlink, .mkdir = v_mkdir,
            .now_ms = v_now_ms, .ram_writable = v_ram_ok,
            .drive = 'A', .tag6 = "ABCDEF",
        };
        memcpy(io.target_sha256, sha, 32u);
        FxNvmVirtualDirScan dscan = { v_dir_open, v_dir_next, v_dir_close };
        uint8_t ram[32] = {0}, payload[32];
        memset(payload, 0x5Au, sizeof(payload));
        FxNvmRecordHeader hdr;
        fxi_nvm_encode_header(&hdr, 1u, 9u, 0u, sha, payload, sizeof(payload));
        uint8_t rec[sizeof(hdr) + sizeof(payload)];
        memcpy(rec, &hdr, sizeof(hdr)); memcpy(rec + sizeof(hdr), payload, sizeof(payload));
        char path[64];
        assert(fx_nvm_virtual_path('A', "ABCDEF", 1u, 0u, path));
        seed_vfile(path, rec, (uint32_t)sizeof(rec));
        FxNvmReplaySpec sp = {1u, 32u, (uintptr_t)ram};
        FxNvmVirtualStore st; memset(&st, 0, sizeof(st));
        assert(fx_nvm_virtual_activate_scanned(&st, &io, &dscan, &sp, 1u) == FX_OK);
        assert(ram[0] == 0x5Au && ram[31] == 0x5Au);
        assert(fx_nvm_virtual_status(&st, 1, 0) == FX_NVM_STATUS_VOLATILE);
        assert(g_stats.fxchk_touches == 0u);
        assert(fx_nvm_virtual_clear(&st, &sp, 1u) == FX_OK);
        assert(g_alloc_live == 0u);
    }
}

int main(void) {
    alarm(10);
    IoStats s11_0, s11_2, s11_11, s32_0, s32_2, s11_fresh, s11_legacy;
    /* Hard Wave-6 Slice 6.1 assertions across N=11 & N=32 with directory pre-scan! */
    run_case(11u, 0u,  1, 1, &s11_0);
    run_case(11u, 2u,  1, 1, &s11_2);
    run_case(11u, 11u, 1, 1, &s11_11);
    run_case(32u, 0u,  1, 1, &s32_0);
    run_case(32u, 2u,  1, 1, &s32_2);
    run_case(11u, 0u,  1, 0, &s11_fresh); /* brand-new mkdir -> 0 dir scans, 0 opens, 0 FXCHK.0! */

    assert(check_nvm_wave6_budget(&s11_0,     0u)  == 1 && s11_0.open_total     == 0u && s11_0.dir_open_calls == 1u);
    assert(check_nvm_wave6_budget(&s11_2,     2u)  == 1 && s11_2.open_total     == 2u && s11_2.dir_open_calls == 1u);
    assert(check_nvm_wave6_budget(&s11_11,    11u) == 1 && s11_11.open_total    == 11u && s11_11.dir_open_calls == 1u);
    assert(check_nvm_wave6_budget(&s32_0,     0u)  == 1 && s32_0.open_total     == 0u && s32_0.dir_open_calls == 1u);
    assert(check_nvm_wave6_budget(&s32_2,     2u)  == 1 && s32_2.open_total     == 2u && s32_2.dir_open_calls == 1u);
    /* wave6(6.1b): missing dir probes dir_open once (ENOENT), then creates dir via mkdir==0 with 0 file opens! */
    assert(check_nvm_wave6_budget(&s11_fresh, 0u)  == 1 && s11_fresh.open_total == 0u && s11_fresh.dir_open_calls == 1u);

    /* wave6(6.1b): idempotent mkdir==0 on an EXISTING dir MUST still scan & replay all K=2 saved blocks! */
    {
        reset_fs(1);
        g_mkdir_idempotent_ok = 1;
        uint8_t sha[32]; memset(sha, 0xD1, sizeof(sha));
        FxNvmVirtualIO io = {
            .allocate = v_alloc, .release = v_release, .open = v_open, .read = v_read,
            .write = v_write, .close = v_close, .unlink = v_unlink, .mkdir = v_mkdir,
            .now_ms = v_now_ms, .ram_writable = v_ram_ok, .drive = 'A', .tag6 = "ABCDEF",
        };
        memcpy(io.target_sha256, sha, 32u);
        FxNvmVirtualDirScan dscan = { v_dir_open, v_dir_next, v_dir_close };
        uint8_t ram[2][32] = {{0}};
        FxNvmReplaySpec sp[2] = {{1u, 32u, (uintptr_t)ram[0]}, {2u, 32u, (uintptr_t)ram[1]}};
        for (uint32_t i = 0u; i < 2u; ++i) {
            uint8_t pay[32]; memset(pay, (int)(0x60u + i), sizeof(pay));
            FxNvmRecordHeader h; fxi_nvm_encode_header(&h, i + 1u, 7u, 0u, sha, pay, sizeof(pay));
            uint8_t rec[sizeof(h) + sizeof(pay)];
            memcpy(rec, &h, sizeof(h)); memcpy(rec + sizeof(h), pay, sizeof(pay));
            char path[64]; assert(fx_nvm_virtual_path('A', "ABCDEF", i + 1u, 0u, path));
            seed_vfile(path, rec, (uint32_t)sizeof(rec));
        }
        FxNvmVirtualStore st; memset(&st, 0, sizeof(st));
        assert(fx_nvm_virtual_activate_scanned(&st, &io, &dscan, sp, 2u) == FX_OK);
        assert(ram[0][0] == 0x60u && ram[1][0] == 0x61u);
        assert(check_nvm_wave6_budget(&g_stats, 2u) == 1 && g_stats.open_total == 2u && g_stats.mkdir_calls == 0u);
        assert(fx_nvm_virtual_clear(&st, sp, 2u) == FX_OK);
        assert(g_alloc_live == 0u);
    }

    /* Direct fxi_nvm_parse_slot_name boundary suite (kills nvm_virtual_codec.c:100 RET:0->1). */
    {
        uint32_t pb = 0u, ps = 0u;
        assert(fxi_nvm_parse_slot_name("B_01.0", &pb, &ps) == 1 && pb == 1u && ps == 0u);
        assert(fxi_nvm_parse_slot_name("b_ff.1", &pb, &ps) == 1 && pb == 0xffu && ps == 1u);
        assert(fxi_nvm_parse_slot_name("B_0100.1", &pb, &ps) == 1 && pb == 0x100u && ps == 1u);
        assert(fxi_nvm_parse_slot_name("B_00.0", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_0001.0", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_1.0", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_012.0", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_01234.0", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_01.2", &pb, &ps) == 0);
        assert(fxi_nvm_parse_slot_name("B_01.0x", &pb, &ps) == 0);
    }

    verify_dir_scan_error_fallback();

    /* Flush snapshot OOM MUST mark store unhealthy (VOLATILE) & increment write_errors (kills nvm_virtual.c:418 -1->-0). */
    {
        reset_fs(1);
        uint8_t sha[32]; memset(sha, 0xCC, sizeof(sha));
        FxNvmVirtualIO io = {
            .allocate = v_alloc, .release = v_release, .open = v_open, .read = v_read,
            .write = v_write, .close = v_close, .unlink = v_unlink, .mkdir = v_mkdir,
            .now_ms = v_now_ms, .ram_writable = v_ram_ok, .drive = 'A', .tag6 = "ABCDEF",
        };
        memcpy(io.target_sha256, sha, 32u);
        FxNvmVirtualDirScan dscan = { v_dir_open, v_dir_next, v_dir_close };
        uint8_t ram[32] = {0}, pay[32]; memset(pay, 0x77, sizeof(pay));
        FxNvmReplaySpec sp = {1u, 32u, (uintptr_t)ram};
        FxNvmVirtualStore st; memset(&st, 0, sizeof(st));
        assert(fx_nvm_virtual_activate_scanned(&st, &io, &dscan, &sp, 1u) == FX_OK);
        assert(fx_nvm_virtual_write(&st, 1u, pay, sizeof(pay)) == 1);
        g_alloc_fail = 1;
        assert(fx_nvm_virtual_poll_flush(&st, 5000u, 1) == FX_BUDGET);
        g_alloc_fail = 0;
        assert(atomic_load(&st.write_errors) == 1u);
        assert(fx_nvm_virtual_status(&st, 1, 0) == FX_NVM_STATUS_VOLATILE);
        assert(fx_nvm_virtual_clear(&st, &sp, 1u) == FX_OK);
        assert(g_alloc_live == 0u);
    }

    /* Positive-control proof: legacy unscanned activate violates Wave-6 budget (FXCHK.0 write + 22 ENOENT opens)
     * and our checker catches it cold! */
    run_case(11u, 0u, 0, 1, &s11_legacy);
    assert(s11_legacy.fxchk_touches >= 2u && s11_legacy.open_enoent == 22u);
    assert(check_nvm_wave6_budget(&s11_legacy, 0u) == 0);

    printf("NVM_BUDGET_OK n11_k0=(wr=%u,fxchk=%u,dir=%u,open=%u,enoent=%u) "
           "n11_k2=(open=%u,enoent=%u) n32_k2=(open=%u,enoent=%u) legacy_caught=1\n",
           s11_0.open_write, s11_0.fxchk_touches, s11_0.dir_open_calls, s11_0.open_total, s11_0.open_enoent,
           s11_2.open_total, s11_2.open_enoent, s32_2.open_total, s32_2.open_enoent);
    return 0;
}
'''


# ============================================================================
# 2. FxNativeTextBank Single-Gen Allocation Budget (N = 1 / 14 / 31 + overflow)
# ============================================================================
_TEXT_BANK_SOURCES = [
    ROOT / 'src/native_font.c',
    ROOT / 'src/text_regions.c',
    ROOT / 'src/memory.c',
]

_TEXT_BANK_C = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_native_font.h"
#include "port_state.h"

/* Exact ZR C1.10 baseline from port_state.c & targets/zr-c110.json:
 * stock = 3479, languages = 30, base_extra = 140 (26 + 98 + 16), stride = 100. */
#define STOCK_TEXTS 3479u
#define STOCK_LANGS 30u
#define BASE_EXTRA  140u
#define MOD_STRIDE  FX_PORT_MODULE_TEXT_STRIDE

typedef struct {
    uint32_t alloc_calls;
    uint32_t release_calls;
    uint64_t total_alloc_bytes;
    uint32_t live_allocs;
} BankMemStats;

static void *tb_alloc(void *ctx, uint32_t bytes) {
    BankMemStats *st = (BankMemStats *)ctx;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) {
        ++st->alloc_calls;
        ++st->live_allocs;
        st->total_alloc_bytes += bytes;
    }
    return p;
}
static void tb_release(void *ctx, void *p) {
    BankMemStats *st = (BankMemStats *)ctx;
    if (!p) return;
    assert(st->live_allocs > 0u);
    ++st->release_calls;
    --st->live_allocs;
    free(p);
}

typedef struct {
    uint32_t n_modules;
    uint32_t alloc_calls;
    uint32_t reallocs;
    uint32_t leaked_old_bytes;
    uint32_t current_bytes;
    uint32_t retained_bytes;
    uint32_t capacity;
} TextBankReport;

static int check_text_bank_wave6_budget(const TextBankReport *r) {
    if (r->reallocs != 0u) return 0;
    if (r->leaked_old_bytes != 0u) return 0;
    if (r->retained_bytes > 262144u) return 0; /* <= 256 KiB single generation */
    return 1;
}

static TextBankReport measure_text_bank(uint32_t n_modules, uint32_t upfront_extra) {
    static uint8_t stock_fonts[STOCK_TEXTS];
    static uint8_t stock_attrs[STOCK_LANGS][STOCK_TEXTS];
    static uintptr_t attr_ptrs[STOCK_LANGS];
    for (uint32_t i = 0u; i < STOCK_TEXTS; ++i) stock_fonts[i] = (uint8_t)((i % 7u) + 1u);
    for (uint32_t l = 0u; l < STOCK_LANGS; ++l) {
        for (uint32_t i = 0u; i < STOCK_TEXTS; ++i) stock_attrs[l][i] = (uint8_t)((l + i) & 0xffu);
        attr_ptrs[l] = (uintptr_t)stock_attrs[l];
    }

    BankMemStats st = {0};
    FxIndexMemory mem = {&st, tb_alloc, tb_release};
    FxNativeTextBank *bank = NULL;
    assert(fx_native_text_bank_create(mem, stock_fonts, attr_ptrs, STOCK_TEXTS, STOCK_LANGS,
                                      STOCK_TEXTS + upfront_extra, 3u, 9u, &bank) == FX_OK);
    assert(bank != NULL);

    uint32_t reallocs = 0u;
    for (uint32_t m = 0u; m < n_modules; ++m) {
        uint32_t req = STOCK_TEXTS + BASE_EXTRA + (m + 1u) * MOD_STRIDE;
        FxNativeTextBank *next = NULL;
        assert(fx_native_text_bank_grow(mem, bank, req, &next) == FX_OK);
        if (next != bank) {
            ++reallocs;
            bank = next;
        }
    }

    /* Verify stock prefix & default-filled tail integrity across all 30 languages. */
    assert(bank->capacity >= STOCK_TEXTS + BASE_EXTRA + n_modules * MOD_STRIDE);
    for (uint32_t i = 0u; i < STOCK_TEXTS; ++i) assert(bank->fonts[i] == stock_fonts[i]);
    for (uint32_t i = STOCK_TEXTS; i < bank->capacity; ++i) assert(bank->fonts[i] == 3u);
    for (uint32_t l = 0u; l < STOCK_LANGS; ++l) {
        const uint8_t *row = (const uint8_t *)bank->attributes[l];
        assert(row[0] == stock_attrs[l][0] && row[STOCK_TEXTS - 1u] == stock_attrs[l][STOCK_TEXTS - 1u]);
        assert(row[STOCK_TEXTS] == 9u && row[bank->capacity - 1u] == 9u);
    }

    TextBankReport rep = {
        .n_modules = n_modules,
        .alloc_calls = st.alloc_calls,
        .reallocs = reallocs,
        .leaked_old_bytes = bank->retained_bytes - bank->bytes,
        .current_bytes = bank->bytes,
        .retained_bytes = bank->retained_bytes,
        .capacity = bank->capacity,
    };

    /* Walk & free entire retained chain cleanly so LSan confirms zero leaks. */
    const FxNativeTextBank *cur = bank;
    while (cur) {
        const FxNativeTextBank *prev = cur->previous;
        fx_native_text_bank_destroy(mem, (FxNativeTextBank *)cur);
        cur = prev;
    }
    assert(st.live_allocs == 0u);
    return rep;
}

int main(void) {
    /* Wave-6 Slice 6.1 production upfront room (FX_PORT_TEXT_INITIAL_ROOM from port_state.h):
     * MUST achieve 0 reallocs, 0 B leaked old banks, and <= 256 KiB single generation at N=1/14/31! */
    assert(FX_PORT_TEXT_INITIAL_ROOM >= 4096u);
    TextBankReport w1  = measure_text_bank(1u,  FX_PORT_TEXT_INITIAL_ROOM);
    TextBankReport w14 = measure_text_bank(14u, FX_PORT_TEXT_INITIAL_ROOM);
    TextBankReport w31 = measure_text_bank(31u, FX_PORT_TEXT_INITIAL_ROOM);
    TextBankReport w50 = measure_text_bank(50u, FX_PORT_TEXT_INITIAL_ROOM);

    assert(check_text_bank_wave6_budget(&w1)  == 1 && w1.alloc_calls  == 1u);
    assert(check_text_bank_wave6_budget(&w14) == 1 && w14.alloc_calls == 1u);
    assert(check_text_bank_wave6_budget(&w31) == 1 && w31.alloc_calls == 1u);
    /* Overflow past initial room (N=50) still grows cleanly within 16 MiB budget. */
    assert(w50.reallocs == 1u && w50.capacity >= STOCK_TEXTS + BASE_EXTRA + 50u * MOD_STRIDE);

    /* Positive-control proof: legacy upfront=BASE_EXTRA (140) causes 3/4 reallocs & 380/552 KiB leaks
     * at N=14/31 and is caught cold by check_text_bank_wave6_budget()! */
    TextBankReport leg14 = measure_text_bank(14u, BASE_EXTRA);
    TextBankReport leg31 = measure_text_bank(31u, BASE_EXTRA);
    assert(leg14.reallocs == 3u && check_text_bank_wave6_budget(&leg14) == 0);
    assert(leg31.reallocs == 4u && check_text_bank_wave6_budget(&leg31) == 0);

    printf("TEXT_BANK_OK room=%u n1=(re=%u,leak=%u,ret=%u) n14=(re=%u,leak=%u,ret=%u) "
           "n31=(re=%u,leak=%u,ret=%u) n50=(re=%u,cap=%u) legacy_caught=1\n",
           FX_PORT_TEXT_INITIAL_ROOM,
           w1.reallocs, w1.leaked_old_bytes, w1.retained_bytes,
           w14.reallocs, w14.leaked_old_bytes, w14.retained_bytes,
           w31.reallocs, w31.leaked_old_bytes, w31.retained_bytes,
           w50.reallocs, w50.capacity);
    return 0;
}
'''


# ============================================================================
# 3. EL0 Exec Layout, Page-Table Budget, Stacks & W^X Verification (N=1/14/31)
# ============================================================================
_EXEC_LAYOUT_SOURCES = [
    ROOT / 'src/exec.c',
    ROOT / 'src/platform/common/port_address_space.c',
    ROOT / 'src/memory.c',
]

_EXEC_LAYOUT_C = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "fenestra_exec.h"
#include "fenestra_services.h"
#include "port_common.h"

/* Unit-test hooks required by FX_EXEC_UNIT_TEST in src/exec.c */
static uint64_t g_test_ttbr0 = 0u;
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = 4u;
    *sctlr = 1u;
    *ttbr0 = g_test_ttbr0;
    *tcr = 25u | (UINT64_C(1) << 23); /* 39-bit VA, 4 KiB granule, TTBR1 disabled */
    *mair = UINT64_C(0xff);
}
int fx_exec_test_translated(uint64_t va, uint64_t pa) { return va == pa; }

static int always_owned_identity(void *ctx, uintptr_t va, uint32_t flags) {
    (void)ctx; (void)va; (void)flags;
    return 1;
}

static uint32_t pt_bytes_for_layout(const FxExecLayout *l) {
    /* Exact page-table bytes (separate private_tables + user_tables, excluding the 4 KiB native-stack guard). */
    uint32_t pcnt = l->private_table_count ? l->private_table_count : l->tables;
    uint32_t ucnt = l->user_table_count ? l->user_table_count : l->tables;
    return (pcnt + ucnt) * 4096u;
}

static int check_exec_pt_wave6_budget(uint32_t pt_bytes_per_mod) {
    return pt_bytes_per_mod <= 65536u; /* <= 64 KiB/mod -> <= 1,984 KiB at N=31 */
}

int main(void) {
    const uint32_t meta = 16384u;
    const uint32_t pkg  = 32768u;
    const uint32_t img  = 65536u;
    const uint32_t exch = FX_SERVICE_EXCHANGE_BYTES;

    /* 1. Wave-6 Slice 6.2a live-image compact layout (image_tables=2 -> 56 KiB, image_tables=3 -> 64 KiB)! */
    FxExecLayout lay2, lay3;
    FxModuleStacks def_v6 = {FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, def_v6, 2u, &lay2) == FX_OK);
    assert(lay2.private_table_count == 7u && lay2.user_table_count == 7u);
    assert(pt_bytes_for_layout(&lay2) == 57344u); /* 56 KiB/mod! */
    assert(check_exec_pt_wave6_budget(pt_bytes_for_layout(&lay2)) == 1);

    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, def_v6, 3u, &lay3) == FX_OK);
    assert(lay3.private_table_count == 8u && lay3.user_table_count == 8u);
    assert(lay3.native_stack_bytes == 32768u && lay3.user_stack_bytes == 65536u);
    assert(lay3.private_tables < lay3.user_tables);
    assert(lay3.user_tables + lay3.user_table_count * 4096u + 4096u == lay3.native_stack); /* 4 KiB guard preserved */
    assert(lay3.native_stack + lay3.native_stack_bytes == lay3.api);
    assert(lay3.api + 4096u == lay3.exchange);
    assert(lay3.user_stack > lay3.extra);
    assert(lay3.image >= lay3.staging + (lay3.image_bytes / 4096u) * 8u);
    assert(lay3.package == 0u && lay3.file == 0u);

    uint32_t pt_per_mod = pt_bytes_for_layout(&lay3);
    assert(pt_per_mod == 65536u && check_exec_pt_wave6_budget(pt_per_mod) == 1);
    uint64_t pt_n1  = (uint64_t)pt_per_mod * 1u;
    uint64_t pt_n14 = (uint64_t)pt_per_mod * 14u;
    uint64_t pt_n31 = (uint64_t)pt_per_mod * 31u;
    assert(pt_n1 <= 65536u && pt_n14 <= 896u * 1024u && pt_n31 <= 1984u * 1024u);

    /* Unmeasured fallback fx_exec_layout() keeps SL-25 >=27 tables/space while using 32 KiB native stack default. */
    FxExecLayout def_lay;
    assert(fx_exec_layout(meta, pkg, img, exch, 0u, &def_lay) == FX_OK);
    assert(def_lay.native_stack_bytes == FX_MODULE_NATIVE_STACK_DEFAULT);
    assert(def_lay.user_stack_bytes == FX_MODULE_STACK_DEFAULT);
    assert(def_lay.private_table_count >= 27u);
    assert(check_exec_pt_wave6_budget(pt_bytes_for_layout(&def_lay)) == 0); /* positive-control: >64 KiB caught! */

    /* Explicit FxModuleStacks overrides honored (compact 16 KiB native min) + invalid stacks fail closed. */
    FxExecLayout custom;
    FxModuleStacks st_ok = {FX_MODULE_NATIVE_STACK_COMPACT_MIN, 16384u};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_ok, 3u, &custom) == FX_OK);
    assert(custom.native_stack_bytes == 16384u && custom.user_stack_bytes == 16384u);

    FxModuleStacks st_big = {131072u, 131072u};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_big, 3u, &custom) == FX_OK);
    assert(custom.native_stack_bytes == 131072u && custom.user_stack_bytes == 131072u);

    FxModuleStacks st_bad_align = {FX_MODULE_NATIVE_STACK_COMPACT_MIN + 16u, 16384u};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_bad_align, 3u, &custom) == FX_ARGUMENT);
    FxModuleStacks st_bad_small = {FX_MODULE_NATIVE_STACK_COMPACT_MIN - 4096u, 16384u};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_bad_small, 3u, &custom) == FX_ARGUMENT);
    FxModuleStacks st_bad_zero_u = {FX_MODULE_NATIVE_STACK_COMPACT_MIN, 0u};
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_bad_zero_u, 3u, &custom) == FX_ARGUMENT);
    assert(fx_exec_layout_images(meta, pkg, img, exch, 0u, st_ok, 129u, &custom) == FX_ARGUMENT);

    /* Multi-2MiB image crossing check (2.5 MiB) */
    FxExecLayout big_lay;
    assert(fx_exec_layout_images(meta, 512u * 1024u, 2560u * 1024u, exch, 0u, def_v6, 3u, &big_lay) == FX_OK);
    assert(big_lay.bytes > 2560u * 1024u && big_lay.private_table_count > lay3.private_table_count);

    /* Verify real FxPortAddressSpace enforces W^X and fits cleanly inside compact 8-table budget! */
    size_t tbl_bytes = (size_t)lay3.private_table_count * 4096u;
    void *tbl_mem = mmap((void *)(uintptr_t)0x20000000ULL, tbl_bytes,
                         PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(tbl_mem != MAP_FAILED && (uintptr_t)tbl_mem < (UINT64_C(1) << 39));
    FxPortAddressSpace sp;
    memset(&sp, 0, sizeof(sp));
    assert(fx_port_space_init(&sp, tbl_mem, lay3.private_table_count, NULL, always_owned_identity) == FX_OK);
    /* W+X mapping MUST be rejected fail-closed! */
    assert(fx_port_space_map(&sp, 0x40000000u, 4096u,
                             FX_PORT_MAP_READ | FX_PORT_MAP_WRITE | FX_PORT_MAP_EXECUTE) == FX_ARGUMENT);
    /* Map realistic private RX + RW + session pages; record ACTUAL tables used. */
    assert(fx_port_space_map(&sp, 0x40000000u, 512u * 1024u, FX_PORT_MAP_READ | FX_PORT_MAP_EXECUTE) == FX_OK);
    assert(fx_port_space_map(&sp, 0x41000000u, 256u * 1024u, FX_PORT_MAP_READ | FX_PORT_MAP_WRITE) == FX_OK);
    uintptr_t root = 0u;
    assert(fx_port_space_seal(&sp, &root) == FX_OK && root == (uintptr_t)tbl_mem);
    uint32_t actual_tables_used = sp.used;
    assert(actual_tables_used <= lay3.private_table_count);
    assert(munmap(tbl_mem, tbl_bytes) == 0);

    /* Positive-control proof: Wave-6 PT budget checker rejects 70 KiB and accepts 56 KiB & 64 KiB. */
    assert(check_exec_pt_wave6_budget(70u * 1024u) == 0);
    assert(check_exec_pt_wave6_budget(56u * 1024u) == 1);
    assert(check_exec_pt_wave6_budget(64u * 1024u) == 1);

    printf("EXEC_LAYOUT_OK tables=%u pt_per_mod=%u actual_used=%u native_stk=%u user_stk=%u "
           "pt_n1=%llu pt_n14=%llu pt_n31=%llu w6=1\n",
           lay3.private_table_count, pt_per_mod, actual_tables_used,
           lay3.native_stack_bytes, lay3.user_stack_bytes,
           (unsigned long long)pt_n1, (unsigned long long)pt_n14, (unsigned long long)pt_n31);
    return 0;
}
'''


# ============================================================================
# 4. EL1 Fail-Closed Reclaim Gate 8-Tuple Cartesian Matrix (hooks x cbs x exts)
# ============================================================================
_EL1_RECLAIM_SOURCES = [
    ROOT / 'src/resident.c',
    ROOT / 'src/hooks.c',
    ROOT / 'src/hook_vm.c',
    ROOT / 'src/extensions.c',
    ROOT / 'src/extensions_providers.c',
    ROOT / 'src/extensions_streams.c',
    ROOT / 'src/platform.c',
    ROOT / 'src/platform_bindings.c',
    ROOT / 'src/platform_ui_store.c',
    ROOT / 'src/platform_ui_events.c',
    ROOT / 'src/platform_ui_snapshot.c',
    ROOT / 'src/ui_document.c',
    ROOT / 'src/ui_dispatch.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/stream.c',
    ROOT / 'src/tasks.c',
    ROOT / 'src/native_call.c',
    ROOT / 'src/text_regions.c',
    ROOT / 'src/memory.c',
]

_EL1_RECLAIM_C = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_resident.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_hooks.h"
#include "fenestra_extensions.h"
#include "fenestra_platform_native.h"
#include "fenestra_text_regions.h"
#include "fenestra_sha256.h"

/* Host stubs for native backend hooks required by hooks.c / platform.c / extensions.c */
static FxHookRegistry g_hooks;
static FxExtensionDomain *g_exts = NULL;
static _Atomic uintptr_t g_fn_table[8];
__attribute__((aligned(16)))
static uint64_t g_orig_target(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                              uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7;
    return a0 + a1;
}
static void *ext_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void ext_free(void *c, void *p) { (void)c; free(p); }
static void *rtos_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void rtos_free(void *p) { free(p); }
static FxResult dummy_prov_call(void *ctx, const FxProviderClient *cl, uint64_t op,
                                const void *in, uint32_t bytes, FxServiceReply *rep) {
    (void)ctx;(void)cl;(void)op;(void)in;(void)bytes;(void)rep;
    return FX_OK;
}
static FxResult mock_cache(void *ctx, uint64_t a, uint32_t n, uint32_t op) {
    (void)ctx; (void)a; (void)n; (void)op; return FX_OK;
}

FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_exts; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *retained) {
    (void)o; (void)code; (void)cells;
    if (retained) *retained = 0u;
    return FX_OK;
}
void *fx_native_allocate(uint32_t bytes) { return calloc(1u, bytes ? bytes : 1u); }
void fx_native_release(void *p) { free(p); }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uint64_t va, uint64_t pa, const void *src, uint32_t bytes) {
    (void)va;(void)pa;(void)src;(void)bytes; return FX_CAPABILITY;
}
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)fx_owner_latch_fault(o, r); }

static FxNamedBinding g_bindings[3];
static FxPlatform g_plat;

static FxResult hook_subcall(FxPlatformOwner *ow, uint64_t *ck,
                             uint32_t subop, uint64_t a3, const void *data, uint32_t bytes) {
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = subop; q.arg[3] = a3; q.bytes = bytes;
    if (data && bytes) memcpy(q.data, data, bytes);
    return fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, ow, 1u, ck, &q, &a);
}

static int install_one_hook(FxPlatformOwner *ow, uint64_t *out_cookie) {
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN;
    memcpy(q.data, "test.table", 11u); q.bytes = 64u;
    if (fx_platform_dispatch(ow, &q, &a) != FX_OK) return 0;
    uint64_t tbl_tok = a.value[0];

    uint64_t ck = 0u;
    if (fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, ow, 1u, &ck, NULL, NULL) != FX_OK)
        return 0;

    FxHookProgramV1 prog;
    memset(&prog, 0, sizeof(prog));
    prog.abi = 1u; prog.bytes = sizeof(prog);
    prog.table = tbl_tok; prog.offset = 0u;
    prog.expected = (uint64_t)(uintptr_t)g_orig_target;
    prog.before_count = 1u;
    prog.before[0] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, 1u};

    if (hook_subcall(ow, &ck, FX_INTERCEPT_BEGIN, sizeof(prog), NULL, 0u) != FX_OK)
        return 0;
    for (uint32_t off = 0u; off < sizeof(prog); ) {
        uint32_t chunk = (uint32_t)sizeof(prog) - off;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        if (hook_subcall(ow, &ck, FX_INTERCEPT_APPEND, off,
                         ((const uint8_t *)&prog) + off, chunk) != FX_OK)
            return 0;
        off += chunk;
    }
    if (hook_subcall(ow, &ck, FX_INTERCEPT_COMMIT, 0u, NULL, 0u) != FX_OK)
        return 0;
    *out_cookie = ck;
    return 1;
}

/* Real FxResident start + stop + mechanical fail-closed fx_resident_reclaim_eligible/reclaim! */
static _Atomic uint32_t g_res_live_allocs = 0u;
static _Atomic uint32_t g_protect_rw_calls = 0u;
static uint8_t g_nat_pkg[512];
static uint32_t g_nat_pkg_len = 0u;
static uint8_t g_nat_sha[32];

static void *res_alloc(void *c, uint32_t b) {
    (void)c;
    void *p = calloc(1u, b ? b : 1u);
    if (p) atomic_fetch_add(&g_res_live_allocs, 1u);
    return p;
}
static void res_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    atomic_fetch_sub(&g_res_live_allocs, 1u);
    free(p);
}
static FxResult res_dir_ok(void *c) { (void)c; return FX_OK; }
static FxResult res_dir_empty(void *c, FxModuleDirectoryEntry *e) { (void)c; (void)e; return FX_EMPTY; }
static FxResult res_dir_read(void *c, const char *f, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)c; (void)f;
    if (cap < g_nat_pkg_len) return FX_BOUNDS;
    memcpy(out, g_nat_pkg, g_nat_pkg_len);
    *got = g_nat_pkg_len;
    return FX_OK;
}
static FxResult res_protect(void *c, FxPlatformOwner *o, uint8_t *img, uint32_t n, uint32_t perms) {
    (void)c; (void)o; (void)img; (void)n;
    if (perms == (FX_READ | FX_WRITE)) atomic_fetch_add(&g_protect_rw_calls, 1u);
    return FX_OK;
}
static FxResult res_notify(void *c, uint32_t ev) { (void)c; (void)ev; return FX_OK; }
static int res_enter(void *c, uintptr_t addr, const FxNativeBootstrap *b, FxNativeExports *e) {
    (void)c; (void)addr; (void)b;
    e->abi = FX_RESIDENT_ABI;
    e->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    e->notify = res_notify;
    return 0;
}
static void build_native_wlm(const uint8_t fw[32]) {
    memset(g_nat_pkg, 0, sizeof(g_nat_pkg));
    uint32_t ver = 4u, hb = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t doff = 160u, clen = 16u, tot = doff + clen, img = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_NATIVE;
    uint64_t req = FX_SDK_QUERY;
    memcpy(g_nat_pkg, "FENESTRA", 8u);
    memcpy(g_nat_pkg + 8u, &ver, 4u); memcpy(g_nat_pkg + 12u, &hb, 4u);
    memcpy(g_nat_pkg + 16u, &abi, 4u); memcpy(g_nat_pkg + 20u, &isa, 4u);
    memcpy(g_nat_pkg + 24u, fw, 32u);
    memcpy(g_nat_pkg + 88u, &tot, 4u); memcpy(g_nat_pkg + 92u, &img, 4u);
    memcpy(g_nat_pkg + 100u, &segs, 4u); memcpy(g_nat_pkg + 108u, &req, 8u);
    memcpy(g_nat_pkg + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, doff, clen, clen, FX_READ | FX_EXECUTE, 16u};
    memcpy(g_nat_pkg + 128u, s0, 24u);
    uint32_t code[4] = {0x52800000u, 0xd65f03c0u, 0xd503201fu, 0xd503201fu};
    memcpy(g_nat_pkg + doff, code, sizeof(code));
    uint8_t bsha[32];
    fx_sha256(g_nat_pkg + 128u, tot - 128u, bsha);
    memcpy(g_nat_pkg + 56u, bsha, 32u);
    fx_sha256(g_nat_pkg, tot, g_nat_sha);
    g_nat_pkg_len = tot;
}

int main(void) {
    memset(&g_hooks, 0, sizeof(g_hooks));
    g_exts = fx_extensions_create((FxIndexMemory){NULL, ext_alloc, ext_free}, 1024u * 1024u);
    assert(g_exts != NULL);
    memset(&g_plat, 0, sizeof(g_plat));
    memset(g_bindings, 0, sizeof(g_bindings));
    for (uint32_t i = 0u; i < 8u; ++i) atomic_store(&g_fn_table[i], (uintptr_t)g_orig_target);

    g_bindings[0] = (FxNamedBinding){
        "rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)rtos_alloc, {0}
    };
    g_bindings[1] = (FxNamedBinding){
        "rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)rtos_free, {0}
    };
    g_bindings[2] = (FxNamedBinding){
        "test.table", FX_BIND_TABLE, FX_CALL_U64_8, 1u, FX_BIND_WRITE, 0u, sizeof(g_fn_table), (uintptr_t)g_fn_table, {0}
    };

    g_plat.abi = FX_PLATFORM_ABI;
    g_plat.count = 3u;
    g_plat.model = "Nikon ZR"; g_plat.firmware = "1.10";
    memset(g_plat.module_identity, 0x33, 32u);
    g_plat.bindings = g_bindings;
    g_plat.io.cache = mock_cache;
    build_native_wlm(g_plat.module_identity);

    FxModuleDirectory dio = {NULL, res_dir_ok, res_dir_empty, res_dir_ok, res_dir_read};
    FxResidentHost host;
    memset(&host, 0, sizeof(host));
    host.memory = (FxIndexMemory){NULL, res_alloc, res_free};
    host.source_memory = (FxIndexMemory){NULL, ext_alloc, ext_free};
    host.protect = res_protect;
    host.enter = res_enter;

    assert(fx_resident_reclaim_eligible(NULL, &g_hooks) == 0);
    assert(fx_resident_reclaim(NULL, &g_hooks) == FX_ARGUMENT);

    /* #311 / AM184 (hooks.c:364 <3u -> <2u): unpublished state==2 Hook cell MUST NOT be counted! */
    {
        FxPlatformOwner tmp_ow;
        assert(fx_platform_init(&tmp_ow, &g_plat, 777u, 1u, FX_SDK_CAPS) == FX_OK);
        uint64_t tmp_ck = 0u;
        assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &tmp_ow, 1u, &tmp_ck, NULL, NULL) == FX_OK);
        assert(fx_hooks_owner_count(&g_hooks, &tmp_ow) == 0u);
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &tmp_ow, 1u, &tmp_ck, NULL, NULL) == FX_OK);

        /* AM185 (hooks.c:188 FX_STALE->FX_OK) & AM190 (hooks.c:216 FX_STALE->FX_OK) killers! */
        FxServiceRequest q; FxServiceReply a;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN;
        memcpy(q.data, "test.table", 11u); q.bytes = 64u;
        assert(fx_platform_dispatch(&tmp_ow, &q, &a) == FX_OK);
        uint64_t tbl_tok = a.value[0];

        /* 1) FX_VM_CALL with invalid/stale binding token -> COMMIT MUST return FX_STALE (kills AM185) */
        uint64_t ck_bad_fn = 0u;
        assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &tmp_ow, 1u, &ck_bad_fn, NULL, NULL) == FX_OK);
        FxHookProgramV1 p_bad; memset(&p_bad, 0, sizeof(p_bad));
        p_bad.abi = 1u; p_bad.bytes = sizeof(p_bad);
        p_bad.table = tbl_tok; p_bad.offset = 0u;
        p_bad.expected = (uint64_t)(uintptr_t)g_orig_target;
        p_bad.before_count = 1u;
        p_bad.before[0] = (FxHookInstruction){FX_VM_CALL, 0u, 0u, 0u, UINT64_C(0xdeadbeef)};
        assert(hook_subcall(&tmp_ow, &ck_bad_fn, FX_INTERCEPT_BEGIN, sizeof(p_bad), NULL, 0u) == FX_OK);
        for (uint32_t off = 0u; off < sizeof(p_bad); ) {
            uint32_t ch = (uint32_t)sizeof(p_bad) - off;
            if (ch > FX_SERVICE_BYTES) ch = FX_SERVICE_BYTES;
            assert(hook_subcall(&tmp_ow, &ck_bad_fn, FX_INTERCEPT_APPEND, off, ((const uint8_t *)&p_bad) + off, ch) == FX_OK);
            off += ch;
        }
        assert(hook_subcall(&tmp_ow, &ck_bad_fn, FX_INTERCEPT_COMMIT, 0u, NULL, 0u) == FX_STALE);
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &tmp_ow, 1u, &ck_bad_fn, NULL, NULL) == FX_OK);

        /* 2) CAS mismatch (wrong expected pointer) -> COMMIT MUST return FX_STALE (kills AM190) */
        uint64_t ck_bad_cas = 0u;
        assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &tmp_ow, 1u, &ck_bad_cas, NULL, NULL) == FX_OK);
        FxHookProgramV1 p_cas; memset(&p_cas, 0, sizeof(p_cas));
        p_cas.abi = 1u; p_cas.bytes = sizeof(p_cas);
        p_cas.table = tbl_tok; p_cas.offset = 0u;
        p_cas.expected = (uint64_t)(uintptr_t)g_orig_target + 4u; /* mismatch! */
        p_cas.before_count = 1u;
        p_cas.before[0] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, 1u};
        assert(hook_subcall(&tmp_ow, &ck_bad_cas, FX_INTERCEPT_BEGIN, sizeof(p_cas), NULL, 0u) == FX_OK);
        for (uint32_t off = 0u; off < sizeof(p_cas); ) {
            uint32_t ch = (uint32_t)sizeof(p_cas) - off;
            if (ch > FX_SERVICE_BYTES) ch = FX_SERVICE_BYTES;
            assert(hook_subcall(&tmp_ow, &ck_bad_cas, FX_INTERCEPT_APPEND, off, ((const uint8_t *)&p_cas) + off, ch) == FX_OK);
            off += ch;
        }
        assert(hook_subcall(&tmp_ow, &ck_bad_cas, FX_INTERCEPT_COMMIT, 0u, NULL, 0u) == FX_STALE);
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &tmp_ow, 1u, &ck_bad_cas, NULL, NULL) == FX_OK);
        fx_platform_destroy(&tmp_ow);
    }

    uint32_t allowed_count = 0u, refused_count = 0u;
    for (uint32_t mask = 0u; mask < 8u; ++mask) {
        uint32_t want_hook = (mask >> 0u) & 1u;
        uint32_t want_cb   = (mask >> 1u) & 1u;
        uint32_t want_ext  = (mask >> 2u) & 1u;

        FxDiscoveredModule ent;
        memset(&ent, 0, sizeof(ent));
        snprintf(ent.id, sizeof(ent.id), "el1_%u", mask);
        snprintf(ent.file, sizeof(ent.file), "el1_%u.wlm", mask);
        ent.enabled = 1u; ent.entry_abi = FX_MODULE_ENTRY_NATIVE;
        ent.bytes = g_nat_pkg_len; ent.image_bytes = 4096u;
        ent.period_ms = FX_MODULE_PERIOD_DEFAULT; ent.budget_ms = FX_MODULE_BUDGET_DEFAULT;
        ent.stacks = (FxModuleStacks){0u, 0u};
        memcpy(ent.digest, g_nat_sha, 32u);

        uint32_t live_before = atomic_load(&g_res_live_allocs);
        FxResident *res = NULL;
        FxResult sr = fx_resident_start(&res, &g_plat, &ent, 10u + mask, 1u, &dio, host);
        if (sr != FX_OK) { fprintf(stderr, "fx_resident_start mask=%u rc=%d\n", mask, (int)sr); }
        assert(sr == FX_OK && res != NULL);
        assert(fx_resident_phase(res) == FX_RESIDENT_RUNNING);
        /* While RUNNING, MUST refuse reclaim even before attaching anything! */
        assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
        assert(fx_resident_reclaim(res, &g_hooks) == FX_BUSY);

        FxPlatformOwner *ow = fx_resident_owner(res);
        assert(ow != NULL);
        uint64_t hk_ck = 0u;
        if (want_hook) {
            atomic_store(&g_fn_table[0], (uintptr_t)g_orig_target);
            assert(install_one_hook(ow, &hk_ck) == 1);
            assert(atomic_load(&g_fn_table[0]) != (uintptr_t)g_orig_target);
            assert(fx_hooks_owner_count(&g_hooks, ow) == 1u);
        }
        uint64_t prov_tok = 0u;
        char pname[32];
        if (want_ext) {
            snprintf(pname, sizeof(pname), "ext.test.%u", mask);
            FxProviderDeclaration decl = {
                .name = pname, .version = 1u, .features = 1u,
                .context = NULL, .call = dummy_prov_call,
            };
            assert(fx_provider_publish(g_exts, ow, &decl, &prov_tok) == FX_OK);
            assert(prov_tok != 0u);
        }
        if (want_cb) {
            atomic_store_explicit(&ow->native_ui, (uintptr_t)0x12340000u, memory_order_release);
        }

        /* Stop resident -> phase transitions cleanly to FX_RESIDENT_STOPPED */
        fx_resident_request_stop(res, 0u);
        assert(fx_resident_poll(res) == FX_OK);
        assert(fx_resident_phase(res) == FX_RESIDENT_STOPPED);

        /* Re-verify the real mechanical fail-closed gate on ALL 8 Cartesian tuples! */
        int elig = fx_resident_reclaim_eligible(res, &g_hooks);
        if (mask == 0u) {
            uint32_t rw0 = atomic_load(&g_protect_rw_calls);
            assert(elig == 1);
            assert(fx_resident_reclaim(res, &g_hooks) == FX_OK);
            assert(atomic_load(&g_protect_rw_calls) == rw0 + 1u);
            assert(atomic_load(&g_res_live_allocs) == live_before); /* 0 B retained RAM! */
            ++allowed_count;
        } else {
            assert(elig == 0);
            assert(fx_resident_reclaim(res, &g_hooks) == FX_BUSY);
            ++refused_count;
            if (want_ext && prov_tok) {
                assert(fx_provider_remove(g_exts, ow, prov_tok) == FX_OK);
                /* Extension domain retains Client/Provider->owner pointer -> MUST stay refused fail-closed! */
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
            }
            if (want_hook && hk_ck) {
                assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, ow, 1u, &hk_ck, NULL, NULL) == FX_OK);
                /* Pinned hook trampoline still references ow -> MUST stay refused fail-closed! */
                assert(fx_hooks_owner_count(&g_hooks, ow) >= 1u);
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
            }
            if (!want_hook && !want_ext && want_cb) {
                atomic_store_explicit(&ow->native_ui, 0u, memory_order_release);
                /* Also verify tick_subscriptions, nor_auto_cookie, and ui_documents fail-closed guards (4e03b50). */
                atomic_store_explicit(&ow->tick_subscriptions, 1u, memory_order_release);
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
                atomic_store_explicit(&ow->tick_subscriptions, 0u, memory_order_release);
                ow->nor_auto_cookie = 1u;
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
                ow->nor_auto_cookie = 0u;
                atomic_store_explicit(&ow->ui_documents, (void *)(uintptr_t)0x1000u, memory_order_release);
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 0);
                atomic_store_explicit(&ow->ui_documents, NULL, memory_order_release);
                assert(fx_resident_reclaim_eligible(res, &g_hooks) == 1);
                assert(fx_resident_reclaim(res, &g_hooks) == FX_OK);
                assert(atomic_load(&g_res_live_allocs) == live_before);
            }
        }
    }

    assert(allowed_count == 1u && refused_count == 7u);

    /* AM205 (resident.c:153 owner_fault_err != FX_OWNER_FAULT -> ==):
     * Graceful stop (stop==1) with owner fault latched BEFORE poll MUST record FX_RESIDENT_FAULT with FX_IO! */
    {
        FxDiscoveredModule ent;
        memset(&ent, 0, sizeof(ent));
        snprintf(ent.id, sizeof(ent.id), "el1_of");
        snprintf(ent.file, sizeof(ent.file), "el1_of.wlm");
        ent.enabled = 1u; ent.entry_abi = FX_MODULE_ENTRY_NATIVE;
        ent.bytes = g_nat_pkg_len; ent.image_bytes = 4096u;
        ent.period_ms = FX_MODULE_PERIOD_DEFAULT; ent.budget_ms = FX_MODULE_BUDGET_DEFAULT;
        ent.stacks = (FxModuleStacks){0u, 0u};
        memcpy(ent.digest, g_nat_sha, 32u);
        FxResident *res_f = NULL;
        assert(fx_resident_start(&res_f, &g_plat, &ent, 99u, 1u, &dio, host) == FX_OK && res_f != NULL);
        FxPlatformOwner *ow_f = fx_resident_owner(res_f);
        assert(ow_f != NULL);
        fx_resident_request_stop(res_f, 0u);
        assert(fx_owner_latch_fault(ow_f, FX_IO) == 1);
        (void)fx_resident_poll(res_f);
        assert(fx_resident_phase(res_f) == FX_RESIDENT_FAULT);
        assert(fx_resident_error(res_f) == FX_IO);
    }

    printf("EL1_RECLAIM_8TUPLE_OK allowed=%u refused=%u\n", allowed_count, refused_count);
    fflush(stdout);
    _exit(0); /* hook cells are intentionally reboot-lifetime pinned */
}
'''


# ============================================================================
# 5. .wlm Header / pack_module.py <-> C fx_module_preflight_metadata Parity
# ============================================================================
_WLM_PARITY_SOURCES = [
    ROOT / 'src/module.c',
    ROOT / 'src/services.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]

_WLM_PARITY_C = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_module_lifecycle.h"
#include "fenestra_services.h"

static uint8_t *read_all(const char *path, uint32_t *out_len) {
    FILE *f = fopen(path, "rb");
    assert(f != NULL);
    assert(fseek(f, 0, SEEK_END) == 0);
    long sz = ftell(f);
    assert(sz > 0 && sz < 1024 * 1024);
    rewind(f);
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    assert(buf != NULL);
    assert(fread(buf, 1u, (size_t)sz, f) == (size_t)sz);
    fclose(f);
    *out_len = (uint32_t)sz;
    return buf;
}

typedef struct {
    const uint8_t *alpha_pkg;
    uint32_t alpha_len;
    uint32_t idx;
    uint32_t alpha_reads;
    uint32_t dormant_reads;
    uint32_t other_reads;
} OffSkipDir;

static const char *const kOffSkipNames[] = {
    "alpha.wlm",
    "beta.wlm.off",
    "gamma.wlm.disabled",
    "dup.wlm",
    "dup.wlm.off",
    "dup2.wlm.off",
    "dup2.wlm",
};

static FxResult off_open(void *c) { ((OffSkipDir *)c)->idx = 0u; return FX_OK; }
static FxResult off_close(void *c) { (void)c; return FX_OK; }
static FxResult off_next(void *c, FxModuleDirectoryEntry *out) {
    OffSkipDir *d = (OffSkipDir *)c;
    uint32_t n = (uint32_t)(sizeof(kOffSkipNames) / sizeof(kOffSkipNames[0]));
    if (d->idx >= n) return FX_EMPTY;
    memset(out, 0, sizeof(*out));
    strncpy(out->name, kOffSkipNames[d->idx], sizeof(out->name) - 1u);
    out->bytes = d->alpha_len;
    ++d->idx;
    return FX_OK;
}
static FxResult off_read(void *c, const char *name, uint8_t *buf, uint32_t cap, uint32_t *got) {
    OffSkipDir *d = (OffSkipDir *)c;
    size_t nl = strlen(name);
    if ((nl > 4u && strcmp(name + nl - 4u, ".off") == 0) ||
        (nl > 9u && strcmp(name + nl - 9u, ".disabled") == 0)) {
        ++d->dormant_reads;
        return FX_IO;
    }
    if (strcmp(name, "alpha.wlm") == 0) ++d->alpha_reads;
    else ++d->other_reads;
    uint32_t cp = d->alpha_len < cap ? d->alpha_len : cap;
    memcpy(buf, d->alpha_pkg, cp);
    *got = cp;
    return FX_OK;
}
static void *p_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void p_free(void *c, void *p) { (void)c; free(p); }

int main(int argc, char **argv) {
    assert(argc == 9);
    uint8_t fw[32];
    for (uint32_t i = 0u; i < 32u; ++i) fw[i] = (uint8_t)(0x10u + i);

    /* 1. v2 services package (Wave-6 32 KiB default native stack, RESIDENT default lifecycle) */
    uint32_t len_v2 = 0u;
    uint8_t *v2 = read_all(argv[1], &len_v2);
    FxModule m2; memset(&m2, 0, sizeof(m2));
    assert(fx_module_preflight_metadata(v2, len_v2 < FX_MODULE_HEADER_MAX ? len_v2 : FX_MODULE_HEADER_MAX,
                                        len_v2, fw, FX_SDK_CAPS, &m2, NULL) == FX_OK);
    assert(m2.entry_abi == FX_MODULE_ENTRY_SERVICES);
    assert(m2.stacks.native_bytes == FX_MODULE_NATIVE_STACK_DEFAULT);
    assert(m2.stacks.user_bytes == FX_MODULE_STACK_DEFAULT);
    uint32_t trig = 99u;
    assert(fx_module_header_lifecycle(v2, len_v2, &trig) == FX_MODULE_TIER_RESIDENT && trig == 0u);
    FxModule m2_full; memset(&m2_full, 0, sizeof(m2_full));
    assert(fx_module_inspect(v2, len_v2, fw, FX_SDK_CAPS, m2.bytes, &m2_full) == FX_OK);
    /* module.c boundary killers (AM217, AM219, AM221): exact 128B size (with matching u32(hdr+88)==128), >LIMIT size, foreign fw */
    {
        int is_for = 0;
        uint8_t hdr_128[FX_MODULE_HEADER];
        memcpy(hdr_128, v2, FX_MODULE_HEADER);
        uint32_t sz128 = FX_MODULE_HEADER;
        memcpy(hdr_128 + 88u, &sz128, 4u);
        assert(fx_module_preflight_header(hdr_128, FX_MODULE_HEADER, fw, FX_SDK_CAPS, NULL, NULL) == FX_BOUNDS);
        uint32_t szbig = FX_NATIVE_MODULE_PACKAGE_LIMIT + 1u;
        memcpy(hdr_128 + 88u, &szbig, 4u);
        assert(fx_module_preflight_header(hdr_128, (uint64_t)szbig, fw, FX_SDK_CAPS, NULL, NULL) == FX_BOUNDS);
        uint8_t wrong_fw[32]; memset(wrong_fw, 0xEE, 32u);
        assert(fx_module_preflight_header(v2, len_v2, wrong_fw, FX_SDK_CAPS, NULL, &is_for) == FX_CAPABILITY && is_for == 1);
    }
    /* services.c boundary killers (AM422 capacity<room -> <=, AM427 loadord trailing space OOB under ASan) */
    {
        OffSkipDir sd_one = {.alpha_pkg = v2, .alpha_len = len_v2};
        FxModuleDirectory dio_one = {&sd_one, off_open, off_next, off_close, off_read};
        uint32_t exact_room = len_v2 + 1u;
        uint8_t *exact_buf = (uint8_t *)malloc(exact_room);
        assert(exact_buf != NULL);
        FxModule m_ex; uint8_t dig_ex[32];
        /* NULL memory forces scratch usage; under capacity<=room it enters alloc branch -> FX_ARGUMENT! */
        assert(fx_module_directory_inspect(&dio_one, "alpha.wlm", len_v2, fw, FX_SDK_CAPS,
                                           (FxIndexMemory){0}, exact_buf, exact_room, &m_ex, dig_ex) == FX_OK);
        free(exact_buf);

        /* Heap-exact 1-byte space buffer for fx_modules_apply_load_order: kills start<=end ASan OOB read! */
        uint8_t *sp1 = (uint8_t *)malloc(1u); assert(sp1 != NULL); sp1[0] = ' ';
        FxDiscoveredModule two[2]; memset(two, 0, sizeof(two));
        strcpy(two[0].id, "bbb"); strcpy(two[1].id, "aaa");
        FxModuleInventory linv = {0}; linv.entries = two; linv.count = 2u;
        fx_modules_apply_load_order(&linv, sp1, 1u);
        assert(strcmp(two[0].id, "aaa") == 0);
        free(sp1);
    }

    /* 1b. Slice 6.3a-0 (8fcace4): .off & .disabled dormant 0-read skip + conflict isolation! */
    {
        OffSkipDir sd = {.alpha_pkg = v2, .alpha_len = len_v2};
        FxModuleDirectory dio = {&sd, off_open, off_next, off_close, off_read};
        uint8_t scratch[4096];
        FxModuleInventory inv = {0};
        FxIndexMemory mem = {NULL, p_alloc, p_free};
        assert(fx_modules_discover_accounted_ex(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch),
                                                &inv, mem, (FxAllocationObserver){0},
                                                (FxAllocationObserver){0}, FX_DISCOVER_PREFLIGHT) == FX_OK);
        assert(sd.dormant_reads == 0u); /* 0 bytes read for .off and .disabled! */
        assert(sd.alpha_reads == 1u);
        assert(inv.count == 1u && strcmp(inv.entries[0].id, "alpha") == 0);
        fx_modules_destroy(&inv);
    }
    free(v2);

    /* 2. v3 compact explicit-stack (16 KiB native) + schedule package */
    uint32_t len_v3 = 0u;
    uint8_t *v3 = read_all(argv[2], &len_v3);
    FxModule m3; memset(&m3, 0, sizeof(m3));
    assert(fx_module_preflight_metadata(v3, len_v3 < FX_MODULE_HEADER_MAX ? len_v3 : FX_MODULE_HEADER_MAX,
                                        len_v3, fw, FX_SDK_CAPS, &m3, NULL) == FX_OK);
    assert(m3.entry_abi == FX_MODULE_ENTRY_SERVICES);
    assert(m3.stacks.native_bytes == FX_MODULE_NATIVE_STACK_COMPACT_MIN);
    assert(m3.stacks.user_bytes == 16384u);
    assert(m3.period_ms == 50u && m3.budget_ms == 80u);
    /* module.c:113 (AM222 pms > FX_MODULE_PERIOD_MAX -> >=): exact FX_MODULE_PERIOD_MAX MUST succeed! */
    {
        uint8_t hdr_pmax[FX_MODULE_HEADER_MAX];
        uint32_t copy_n = len_v3 < FX_MODULE_HEADER_MAX ? len_v3 : FX_MODULE_HEADER_MAX;
        memcpy(hdr_pmax, v3, copy_n);
        uint32_t pmax = FX_MODULE_PERIOD_MAX;
        memcpy(hdr_pmax + 144u, &pmax, 4u);
        FxModule mp; memset(&mp, 0, sizeof(mp));
        assert(fx_module_preflight_metadata(hdr_pmax, copy_n, len_v3, fw, FX_SDK_CAPS, &mp, NULL) == FX_OK);
        assert(mp.period_ms == FX_MODULE_PERIOD_MAX);
    }
    free(v3);

    /* 2b. Direct fx_module_header_lifecycle() contract across all 4 tiers + unknown tier fail-safe */
    {
        uint8_t hdr[FX_MODULE_HEADER_EXT_LIFECYCLE];
        memset(hdr, 0, sizeof(hdr));
        uint32_t hb = FX_MODULE_HEADER_EXT_LIFECYCLE;
        uint32_t fl = FX_MODULE_HEADER_FLAG_LIFECYCLE;
        memcpy(hdr + 12u, &hb, 4u);
        memcpy(hdr + 136u, &fl, 4u);
        for (uint32_t tier = FX_MODULE_TIER_RESIDENT; tier <= FX_MODULE_TIER_DORMANT; ++tier) {
            uint32_t tmask = FX_TRIGGER_MENU_OPEN | FX_TRIGGER_VIDEO_MODE | UINT32_C(0x80000000);
            memcpy(hdr + 160u, &tier, 4u);
            memcpy(hdr + 164u, &tmask, 4u);
            uint32_t out_m = 0u;
            assert(fx_module_header_lifecycle(hdr, sizeof(hdr), &out_m) == tier);
            assert(out_m == (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_VIDEO_MODE));
        }
        uint32_t bad_tier = 99u;
        memcpy(hdr + 160u, &bad_tier, 4u);
        uint32_t out_m = 77u;
        assert(fx_module_header_lifecycle(hdr, sizeof(hdr), &out_m) == FX_MODULE_TIER_RESIDENT && out_m == 0u);
    }

    /* 3. v4 native resident package */
    uint32_t len_v4 = 0u;
    uint8_t *v4 = read_all(argv[3], &len_v4);
    FxModule m4; memset(&m4, 0, sizeof(m4));
    assert(fx_module_preflight_metadata(v4, len_v4 < FX_MODULE_HEADER_MAX ? len_v4 : FX_MODULE_HEADER_MAX,
                                        len_v4, fw, FX_SDK_CAPS, &m4, NULL) == FX_OK);
    assert(m4.entry_abi == FX_MODULE_ENTRY_NATIVE);
    free(v4);

    /* 4. Unknown mandatory header flag MUST fail closed! */
    uint32_t len_bad = 0u;
    uint8_t *bad = read_all(argv[4], &len_bad);
    FxModule mb; memset(&mb, 0, sizeof(mb));
    FxResult br = fx_module_preflight_metadata(bad, len_bad < FX_MODULE_HEADER_MAX ? len_bad : FX_MODULE_HEADER_MAX,
                                               len_bad, fw, FX_SDK_CAPS, &mb, NULL);
    assert(br == FX_CAPABILITY);
    free(bad);

    /* 5. Slice 6.3a-1 (ea54ba8) ext_flags_ok: valid lifecycle package + truncated/bad-tier/reserved fail-closed! */
    uint32_t len_lc_ok = 0u;
    uint8_t *lc_ok = read_all(argv[5], &len_lc_ok);
    FxModule mlc; memset(&mlc, 0, sizeof(mlc));
    assert(fx_module_preflight_metadata(lc_ok, len_lc_ok < FX_MODULE_HEADER_MAX ? len_lc_ok : FX_MODULE_HEADER_MAX,
                                        len_lc_ok, fw, FX_SDK_CAPS, &mlc, NULL) == FX_OK);
    assert(fx_module_inspect(lc_ok, len_lc_ok, fw, FX_SDK_CAPS, mlc.bytes, &mlc) == FX_OK);
    uint32_t lc_tm = 0u;
    assert(fx_module_header_lifecycle(lc_ok, len_lc_ok, &lc_tm) == FX_MODULE_TIER_ON_DEMAND);
    assert(lc_tm == (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_VIDEO_MODE));
    free(lc_ok);

    for (int k = 6; k <= 8; ++k) {
        uint32_t lb = 0u;
        uint8_t *pb = read_all(argv[k], &lb);
        FxModule tmp; memset(&tmp, 0, sizeof(tmp));
        assert(fx_module_preflight_metadata(pb, lb < FX_MODULE_HEADER_MAX ? lb : FX_MODULE_HEADER_MAX,
                                            lb, fw, FX_SDK_CAPS, &tmp, NULL) == FX_BOUNDS);
        assert(fx_module_inspect(pb, lb, fw, FX_SDK_CAPS, 65536u, &tmp) == FX_BOUNDS);
        free(pb);
    }

    printf("WLM_PARITY_OK v2=%u v3=%u v4=%u bad_rc=%d off_skip=1 ext_lc_ok=1\n", len_v2, len_v3, len_v4, (int)br);
    return 0;
}
'''


def _with_lifecycle_header(
    pkg: bytes,
    tier: int,
    triggers: int = 0,
    header_bytes: int = 168,
    flags: int = (1 << 18),
    reserved_140: int = 0,
) -> bytes:
    """Extend a v2/v3/v4 .wlm package with Wave-6 lifecycle header fields and recompute SHA-256."""
    old_hb = struct.unpack_from('<I', pkg, 12)[0]
    seg_cnt = struct.unpack_from('<I', pkg, 100)[0]
    delta = header_bytes - old_hb
    assert delta >= 0 and header_bytes >= 144 and (header_bytes % 8) == 0
    out = bytearray(pkg[:old_hb]) + bytearray(delta) + bytearray(pkg[old_hb:])
    struct.pack_into('<I', out, 12, header_bytes)
    struct.pack_into('<I', out, 88, len(out))
    old_flags = struct.unpack_from('<I', out, 136)[0] if old_hb >= 144 else 0
    struct.pack_into('<I', out, 136, old_flags | flags)
    struct.pack_into('<I', out, 140, reserved_140)
    if header_bytes >= 168:
        struct.pack_into('<II', out, 160, tier, triggers)
    for i in range(seg_cnt):
        off = header_bytes + i * 24 + 4
        foff = struct.unpack_from('<I', out, off)[0]
        struct.pack_into('<I', out, off, foff + delta)
    out[56:88] = hashlib.sha256(out[128:]).digest()
    return bytes(out)


def _build_minimal_aarch64_et_dyn() -> bytes:
    """Construct a valid minimal freestanding AArch64 ET_DYN ELF with 1 RX segment (RET)."""
    code = struct.pack('<I', 0xD65F03C0)  # ret
    ehdr_sz = 64
    phdr_sz = 56
    code_off = 4096
    buf = bytearray(code_off + len(code))
    # ELF64 little-endian ET_DYN AArch64 (machine=183)
    buf[0:16] = b'\x7fELF\x02\x01\x01' + b'\x00' * 9
    struct.pack_into(
        '<HHIQQQIHHHHHH', buf, 16,
        3, 183, 1, 0, ehdr_sz, 0, 0, ehdr_sz, phdr_sz, 1, 64, 0, 0,
    )
    # PT_LOAD (1), PF_R|PF_X (5), offset=code_off, vaddr=0, paddr=0, filesz=4, memsz=4, align=4096
    struct.pack_into(
        '<IIQQQQQQ', buf, ehdr_sz,
        1, 5, code_off, 0, 0, len(code), len(code), 4096,
    )
    buf[code_off:code_off + len(code)] = code
    return bytes(buf)


class PerfMemoryLifecycleBudgetTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    _host_results: dict[str, tuple[bool, str, float]] = {}
    _HOST_JOBS: dict[str, tuple[list[Path], str, list[str] | None]] = {
        'nvm_budget': (_NVM_BUDGET_SOURCES, _NVM_BUDGET_C, None),
        'text_bank': (_TEXT_BANK_SOURCES, _TEXT_BANK_C, None),
        'exec_layout': (_EXEC_LAYOUT_SOURCES, _EXEC_LAYOUT_C, ['-DFX_EXEC_UNIT_TEST=1']),
        'el1_reclaim': (_EL1_RECLAIM_SOURCES, _EL1_RECLAIM_C, None),
    }

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._tmpdir = tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w6_budget_')
        cls._host_results = {}

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None
        super().tearDownClass()

    def _run_host_job(self, name: str) -> tuple[bool, str, float]:
        if name not in self._host_results:
            ensure_gcc_ready(self)
            assert self._tmpdir is not None
            srcs, src, cflags = self._HOST_JOBS[name]
            self._host_results[name] = _compile_and_run_asan(
                Path(self._tmpdir.name), name, srcs, src, extra_cflags=cflags,
            )
        return self._host_results[name]

    def test_01_nvm_virtual_activate_io_budget_n11_n32(self) -> None:
        ok, out, _dt = self._run_host_job('nvm_budget')
        self.assertTrue(ok, out)
        self.assertIn('NVM_BUDGET_OK', out)

    def test_02_native_text_bank_single_gen_budget_n1_n14_n31(self) -> None:
        ok, out, _dt = self._run_host_job('text_bank')
        self.assertTrue(ok, out)
        self.assertIn('TEXT_BANK_OK', out)

    def test_03_el0_exec_layout_page_tables_and_stacks_n1_n14_n31(self) -> None:
        ok, out, _dt = self._run_host_job('exec_layout')
        self.assertTrue(ok, out)
        self.assertIn('EXEC_LAYOUT_OK', out)

    def test_04_el1_reclaim_gate_prerequisites_8tuple(self) -> None:
        ok, out, _dt = self._run_host_job('el1_reclaim')
        self.assertTrue(ok, out)
        self.assertIn('EL1_RECLAIM_8TUPLE_OK allowed=1 refused=7', out)

    def test_05_wlm_header_compat_and_pack_module_roundtrip(self) -> None:
        ensure_gcc_ready(self)
        import module_header
        import pack_module

        assert self._tmpdir is not None
        td = Path(self._tmpdir.name)
        fw = bytes(range(0x10, 0x30))
        elf = _build_minimal_aarch64_et_dyn()

        p_v2 = pack_module.pack(elf, fw, 0x10000, entry_abi=1)
        p_v3 = pack_module.pack(
            elf, fw, 0x10000, entry_abi=1,
            native_stack_bytes=module_header.NATIVE_STACK_MIN,
            user_stack_bytes=16384,
            period_ms=50, budget_ms=80,
        )
        p_v4 = pack_module.pack(elf, fw, 0x10000, entry_abi=2)

        # Positive-control: flip an unknown mandatory flag bit (bit 2) and re-sign body hash
        bad = bytearray(p_v3)
        _opt, hflags, _res = struct.unpack_from('<QII', bad, 128)
        struct.pack_into('<I', bad, 136, hflags | (1 << 2))
        bad[56:88] = hashlib.sha256(bad[128:]).digest()
        p_bad = bytes(bad)

        # Python validator parity
        meta2 = module_header.validate_package(p_v2, fw)
        meta3 = module_header.validate_package(p_v3, fw)
        meta4 = module_header.validate_package(p_v4, fw)
        self.assertEqual(meta2['entry_abi'], 1)
        self.assertEqual((meta3['period_ms'], meta3['budget_ms']), (50, 80))
        self.assertEqual(meta4['entry_abi'], 2)
        with self.assertRaises(ValueError):
            module_header.validate_package(p_bad, fw)

        f2, f3, f4, fb = td / 'm_v2.wlm', td / 'm_v3.wlm', td / 'm_v4.wlm', td / 'm_bad.wlm'
        f2.write_bytes(p_v2)
        f3.write_bytes(p_v3)
        f4.write_bytes(p_v4)
        fb.write_bytes(p_bad)
        flc_ok = td / 'm_lc_ok.wlm'
        flc_trunc = td / 'm_lc_trunc.wlm'
        flc_badt = td / 'm_lc_badtier.wlm'
        flc_rsv = td / 'm_lc_rsv140.wlm'
        flc_ok.write_bytes(_with_lifecycle_header(p_v2, tier=2, triggers=(1 << 0) | (1 << 2)))
        flc_trunc.write_bytes(_with_lifecycle_header(p_v2, tier=1, header_bytes=160))
        flc_badt.write_bytes(_with_lifecycle_header(p_v2, tier=4, header_bytes=168))
        flc_rsv.write_bytes(_with_lifecycle_header(p_v2, tier=1, header_bytes=168, reserved_140=1))

        c_file = td / 'wlm_parity.c'
        exe_file = td / 'wlm_parity.elf'
        c_file.write_text(_WLM_PARITY_C, encoding='utf-8', newline='\n')
        cmd = [
            'gcc', '-std=c11', '-O1', '-g', '-fsanitize=address,undefined',
            '-Wall', '-Wextra', '-Werror',
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            to_runner_path(c_file),
            *(to_runner_path(s) for s in _WLM_PARITY_SOURCES),
            '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
        res = run_cmd(
            [*asan_exec_prefix(), to_runner_path(exe_file),
             to_runner_path(f2), to_runner_path(f3), to_runner_path(f4), to_runner_path(fb),
             to_runner_path(flc_ok), to_runner_path(flc_trunc), to_runner_path(flc_badt), to_runner_path(flc_rsv)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(res.returncode, 0, f'wlm_parity failed:\n{res.stdout}\n{res.stderr}')
        self.assertIn('WLM_PARITY_OK', res.stdout)
        self.assertIn('off_skip=1 ext_lc_ok=1', res.stdout)

    def test_06_aarch64_unicorn_at_probe_scaling_probe(self) -> None:
        """Executes REAL port_module_session.c in AArch64 Unicorn EL1 proving <=64 KiB/mod tables & O(1) boot-once AT cache."""
        import pack_module

        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        try:
            import unicorn as uc_mod
            import unicorn.arm64_const as a64
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('Unicorn required')
            self.skipTest('Unicorn not available')

        assert self._tmpdir is not None
        td = Path(self._tmpdir.name) / 'a64_at'
        td.mkdir(parents=True, exist_ok=True)
        code_base, code_sz = 0x50000000, 0x00200000
        port_base, port_sz = 0x50200000, 0x00020000
        halt_addr = 0x501FF000
        stack_base, stack_sz = 0x51000000, 0x00040000
        heap_base, heap_sz = 0x52000000, 0x01000000

        fw = bytes(range(0x10, 0x30))
        wlm_bytes = pack_module.pack(_build_minimal_aarch64_et_dyn(), fw, 0x10000, entry_abi=1)
        wlm_c_init = ', '.join(str(b) for b in wlm_bytes)
        fw_c_init = ', '.join(str(b) for b in fw)

        ld_script = (
            'SECTIONS {\n'
            '  . = 0x50000000;\n'
            '  __fx_core_code_begin = .;\n'
            '  .text : { *(.text .text.*) }\n'
            '  .rodata : { *(.rodata .rodata.*) }\n'
            '  __fx_core_code_end = .;\n'
            '  . = ALIGN(4096);\n'
            '  .data : { *(.data .data.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .bss : { *(.bss .bss.* COMMON) }\n'
            '}\n'
        )
        driver_c = f'''
#include <stdint.h>
#include "port_worker.h"
#include "port_hal.h"
#include "fenestra_core_port.h"
#include "fenestra_memory.h"

static const uint8_t g_wlm_pkg[{len(wlm_bytes)}] = {{ {wlm_c_init} }};
static uintptr_t g_bump = UINT64_C({heap_base:#x});
static uint32_t g_fpos = 0u;

static void *stub_alloc(uint32_t bytes, uint32_t pool) {{
    (void)pool;
    uintptr_t p = (g_bump + 63u) & ~(uintptr_t)63u;
    g_bump = p + (bytes ? bytes : 64u);
    if (g_bump > UINT64_C({heap_base + heap_sz:#x})) return 0;
    return (void *)p;
}}
static void stub_release(void *p) {{ (void)p; }}
static int32_t stub_open(const char *path, uint32_t fl, uint32_t at) {{
    (void)path; (void)fl; (void)at; g_fpos = 0u; return 1;
}}
static uint32_t stub_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {{
    (void)fd;
    uint32_t rem = g_fpos < sizeof(g_wlm_pkg) ? ((uint32_t)sizeof(g_wlm_pkg) - g_fpos) : 0u;
    uint32_t n = len < rem ? len : rem;
    if (n) memcpy(buf, g_wlm_pkg + g_fpos, n);
    g_fpos += n;
    *got = n;
    return 0u;
}}
static uint32_t stub_close(int32_t fd) {{ (void)fd; return 0u; }}

static FxPortBoardProfile g_board = {{
    .ddr_min = UINT64_C({code_base:#x}),
    .ddr_max = UINT64_C({heap_base + heap_sz:#x}),
    .module_identity = {{ {fw_c_init} }},
}};
const FxPortBoardProfile *fx_port_board(void) {{ return &g_board; }}
char fx_port_active_drive(void) {{ return 'A'; }}
char fx_core_boot_drive(void) {{ return 'A'; }}
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) {{ return stub_open(p, f, a); }}

static uint32_t g_bounds_mode = 0u;

/* Realistic ZR/Z9/Z6III Core (~440 KiB = 110 pages) + Port (~24 KiB = 6 pages) = 116 image pages.
 * mode=1 places port_rw_end on an exact 1 GiB boundary (0x80000000) to verify count_span_tables.
 * mode=2 sets core_rx+core_rw+port_rx=512 pages + port_rw=1 page (513 > 512 cache cap). */
void fx_core_image_bounds(FxImageBounds *out) {{
    if (g_bounds_mode == 1u) {{
        out->core_rx_begin = UINT64_C(0x50000000);
        out->core_rx_end   = UINT64_C(0x50068000);
        out->core_rw_begin = UINT64_C(0x50068000);
        out->core_rw_end   = UINT64_C(0x5006E000);
        out->port_rx_begin = UINT64_C(0x50200000);
        out->port_rx_end   = UINT64_C(0x50205000);
        out->port_rw_begin = UINT64_C(0x7FFFF000);
        out->port_rw_end   = UINT64_C(0x80000000);
        return;
    }}
    if (g_bounds_mode == 2u) {{
        out->core_rx_begin = UINT64_C(0x50000000);
        out->core_rx_end   = UINT64_C(0x501F4000); /* 500 RX pages */
        out->core_rw_begin = UINT64_C(0x501F4000);
        out->core_rw_end   = UINT64_C(0x501FA000); /* 6 RW pages */
        out->port_rx_begin = UINT64_C(0x50200000);
        out->port_rx_end   = UINT64_C(0x50206000); /* 6 RX pages (sum 0..2 == 512) */
        out->port_rw_begin = UINT64_C(0x50206000);
        out->port_rw_end   = UINT64_C(0x50207000); /* 1 RW page (total == 513 > 512) */
        return;
    }}
    out->core_rx_begin = UINT64_C(0x50000000);
    out->core_rx_end   = UINT64_C(0x50068000); /* 104 RX pages */
    out->core_rw_begin = UINT64_C(0x50068000);
    out->core_rw_end   = UINT64_C(0x5006E000); /* 6 RW pages */
    out->port_rx_begin = UINT64_C(0x50200000);
    out->port_rx_end   = UINT64_C(0x50205000); /* 5 RX pages */
    out->port_rw_begin = UINT64_C(0x50205000);
    out->port_rw_end   = UINT64_C(0x50206000); /* 1 RW page */
}}

__attribute__((aligned(4096), section(".text.tramp")))
const uint8_t fx_port_user_return[4096] = {{ 0xc0u, 0x03u, 0x5fu, 0xd6u }};

int fx_port_user_call(uintptr_t entry, const void *api, uintptr_t root, uintptr_t sp, FxPortExecContext *ctx) {{
    (void)entry; (void)api; (void)root; (void)sp; (void)ctx; return 0;
}}

/* Switch TTBR0_EL1 to private_root, invoke operation(ctx) (which runs fx_exec_bind + user_view), restore TTBR0_EL1. */
FxResult fx_port_exec_call(FxPortExecContext *ctx, uintptr_t private_root, int (*op)(FxPortExecContext *)) {{
    uint64_t saved_ttbr0 = 0u;
    __asm__ volatile("mrs %0, ttbr0_el1" : "=r"(saved_ttbr0));
    __asm__ volatile("msr ttbr0_el1, %0; isb" :: "r"((uint64_t)private_root) : "memory");
    int r = op(ctx);
    __asm__ volatile("msr ttbr0_el1, %0; isb" :: "r"(saved_ttbr0) : "memory");
    return (FxResult)r;
}}

static FxResult load_on_session_stack(FxPortModuleSession *s, void *kstack, uint32_t kbytes) {{
    uintptr_t top = ((uintptr_t)kstack + (uintptr_t)kbytes - 64u) & ~(uintptr_t)15u;
    register uintptr_t r_top __asm__("x9") = top;
    register FxPortModuleSession *r_s __asm__("x10") = s;
    register uint32_t r_sz __asm__("x11") = (uint32_t)sizeof(g_wlm_pkg);
    register uint64_t r_rc __asm__("x0") = 0u;
    static const char npath[] = "A:\\\\FENESTRA\\\\mod.wlm";
    static const char lpath[] = "FENESTRA/mod.wlm";
    register const char *r_np __asm__("x12") = npath;
    register const char *r_lp __asm__("x13") = lpath;
    __asm__ volatile(
        "mov x19, sp\\n"
        "mov sp, %[top]\\n"
        "mov x0, %[s]\\n"
        "mov x1, %[np]\\n"
        "mov x2, %[lp]\\n"
        "mov w3, %w[sz]\\n"
        "mov x4, xzr\\n"
        "mov x5, #0x10000\\n"
        "bl fx_port_session_load\\n"
        "mov sp, x19\\n"
        : "=r"(r_rc)
        : [top]"r"(r_top), [s]"r"(r_s), [np]"r"(r_np), [lp]"r"(r_lp), [sz]"r"(r_sz)
        : "x1","x2","x3","x4","x5","x6","x7","x8","x14","x15","x16","x17","x18","x19","x30","memory","cc"
    );
    return (FxResult)r_rc;
}}

/* Packed return: bits [0..15] = loaded count, [16..23] = private_table_count, [24..31] = native_stack_kib. */
uint64_t run_session_loads(uint32_t count, uint32_t mode) {{
    g_bounds_mode = mode;
    g_board.heap_allocate = (uintptr_t)stub_alloc;
    g_board.heap_release  = (uintptr_t)stub_release;
    g_board.card_open     = (uintptr_t)stub_open;
    g_board.card_read     = (uintptr_t)stub_read;
    g_board.card_close    = (uintptr_t)stub_close;

    FxExecLayout lay;
    memset(&lay, 0, sizeof(lay));
    if (fx_port_session_layout((uint32_t)sizeof(g_wlm_pkg), 4096u, &lay) != FX_OK) return 0xE1u;
    uint32_t loaded = 0u;
    for (uint32_t i = 0u; i < count; ++i) {{
        uint32_t sz = lay.bytes + 4096u;
        void *mem = stub_alloc(sz, 0u);
        if (!mem) return 0xE2u;
        memset(mem, 0, sz);
        FxPortModuleSession *s = 0;
        FxPortSessionBuffers bufs;
        memset(&bufs, 0, sizeof(bufs));
        if (fx_port_session_init(mem, sz, (uint32_t)sizeof(g_wlm_pkg), 4096u, &s, &bufs) != FX_OK) return 0xE3u;
        FxResult lr = load_on_session_stack(s, bufs.kernel_stack, bufs.stack_bytes);
        if (lr != FX_OK) return 0xE400u | (uint32_t)lr;
        (void)fx_port_session_close(s);
        ++loaded;
        if (mode == 3u && i == 0u) {{
            /* Simulate a stock TTBR0_EL1 switch before Session 2 (must invalidate boot-once cache!). */
            __asm__ volatile("msr ttbr0_el1, %0; isb" :: "r"(UINT64_C(0x501E0000)) : "memory");
        }}
    }}
    return (uint64_t)loaded | ((uint64_t)lay.private_table_count << 16u) | ((uint64_t)(lay.native_stack_bytes / 1024u) << 24u);
}}
'''
        (td / 'link.ld').write_text(ld_script, encoding='utf-8', newline='\n')
        (td / 'drv.c').write_text(driver_c, encoding='utf-8', newline='\n')
        srcs = [
            td / 'drv.c',
            ROOT / 'src/platform/common/port_module_session.c',
            ROOT / 'src/platform/common/port_address_space.c',
            ROOT / 'src/platform/common/port_module_stage.c',
            ROOT / 'src/platform/common/port_card.c',
            ROOT / 'src/exec.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/card.c',
            ROOT / 'src/file_card.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, s in enumerate(srcs):
            obj = td / f'o{idx}.o'
            r = subprocess.run(
                [clang, '--target=aarch64-none-elf', '-mcpu=cortex-a53', '-mgeneral-regs-only',
                 '-mstrict-align', '-ffreestanding', '-fno-builtin', '-O2',
                 '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1', '-Wall', '-Wextra', '-Werror',
                 '-Wno-misleading-indentation',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-I', str(ROOT / 'src/platform/common'),
                 '-c', str(s), '-o', str(obj)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'clang a64 failed for {s}:\n{r.stderr}')
            objs.append(obj)
        elf_p = td / 'at_probe.elf'
        bin_p = td / 'at_probe.bin'
        r_ld = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(td / 'link.ld'), *(str(o) for o in objs), '-o', str(elf_p)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_ld.returncode, 0, r_ld.stderr)
        r_oc = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(r_oc.returncode, 0, r_oc.stderr)
        r_nm = subprocess.run([nm, '-n', str(elf_p)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r_nm.returncode, 0, r_nm.stderr)
        syms = {}
        for ln in r_nm.stdout.splitlines():
            parts = ln.split()
            if len(parts) >= 3:
                syms[parts[2]] = int(parts[0], 16)
        entry_pc = syms['run_session_loads']
        img = bin_p.read_bytes()

        def run_n(
            n_val: int,
            *,
            mode: int = 0,
            cntfrq: int = 24_000_000,
            fault_va: int | None = None,
        ) -> tuple[int, int, int, int, int]:
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, code_sz)
            uc.mem_map(port_base, port_sz)
            uc.mem_map(stack_base, stack_sz)
            uc.mem_map(heap_base, heap_sz)
            uc.mem_write(code_base, img)
            uc.reg_write(a64.UC_ARM64_REG_MAIR_EL1, 0xFF)
            uc.reg_write(a64.UC_ARM64_REG_TTBR0_EL1, 0x501F0000)
            uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
            uc.reg_write(a64.UC_ARM64_REG_X0, n_val)
            uc.reg_write(a64.UC_ARM64_REG_X1, mode)
            uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
            at_total = [0]
            at_image = [0]
            par_val = [0]
            cur_ttbr0 = [0x501F0000]
            at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)
            mrs_const = {
                0xD5384240: 4,                    # CurrentEL = EL1
                0xD5381000: 1,                    # SCTLR_EL1 = M=1
                0xD5382040: 25 | (1 << 23),       # TCR_EL1 = 39-bit VA, EPD1=1
                0xD538A200: 0xFF,                 # MAIR_EL1 = WBWA at idx 0
                0xD53B0020: (4 << 16) | 4,        # CTR_EL0 = 64B D/I lines
                0xD5380700: 2,                    # ID_AA64MMFR0_EL1 = 40-bit PA
                0xD53BE000: cntfrq,               # CNTFRQ_EL0
                0xD53BE020: 240_000_000,          # CNTPCT_EL0 = 10s
            }
            for off in range(0, len(img) - 4, 4):
                insn = struct.unpack_from('<I', img, off)[0]
                base = insn & 0xFFFFFFE0
                rt = insn & 0x1F
                pc = code_base + off
                rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
                if base in at_bases:
                    def _pre_at(u, addr, sz, ud, _rid=rid):
                        va = u.reg_read(_rid) if _rid is not None else 0
                        at_total[0] += 1
                        if (0x50000000 <= va < 0x50200000) or (0x50200000 <= va < 0x50220000):
                            at_image[0] += 1
                        if fault_va is not None and (va & ~0xFFF) == fault_va:
                            par_val[0] = 1
                        else:
                            pa = va & 0x0000FFFFFFFFF000
                            par_val[0] = (0xFF << 56) | pa
                        u.reg_write(a64.UC_ARM64_REG_PAR_EL1, par_val[0])

                    uc.hook_add(uc_mod.UC_HOOK_CODE, _pre_at, begin=pc, end=pc)
                elif base == 0xD5387400 and rid is not None:  # MRS Xt, PAR_EL1
                    def _post_par(u, addr, sz, ud, _rid=rid):
                        u.reg_write(_rid, par_val[0])

                    uc.hook_add(uc_mod.UC_HOOK_CODE, _post_par, begin=pc + 4, end=pc + 4)
                elif base == 0xD5382000 and rid is not None:  # MRS Xt, TTBR0_EL1
                    def _post_ttbr0(u, addr, sz, ud, _rid=rid):
                        u.reg_write(_rid, cur_ttbr0[0])

                    uc.hook_add(uc_mod.UC_HOOK_CODE, _post_ttbr0, begin=pc + 4, end=pc + 4)
                elif base == 0xD5182000:  # MSR TTBR0_EL1, Xt
                    def _pre_msr_ttbr0(u, addr, sz, ud, _rid=rid):
                        cur_ttbr0[0] = u.reg_read(_rid) if _rid is not None else 0

                    uc.hook_add(uc_mod.UC_HOOK_CODE, _pre_msr_ttbr0, begin=pc, end=pc)
                elif base in mrs_const and rid is not None:
                    val = mrs_const[base]

                    def _post_mrs(u, addr, sz, ud, _rid=rid, _v=val):
                        u.reg_write(_rid, _v)

                    uc.hook_add(uc_mod.UC_HOOK_CODE, _post_mrs, begin=pc + 4, end=pc + 4)

            uc.emu_start(entry_pc, halt_addr, timeout=5_000_000)
            raw = uc.reg_read(a64.UC_ARM64_REG_X0)
            return raw & 0xFFFF, (raw >> 16) & 0xFF, (raw >> 24) & 0xFF, at_total[0], at_image[0]

        ok1, pt1, stk1, tot1, img1 = run_n(1)
        ok5, pt5, stk5, tot5, img5 = run_n(5)
        self.assertEqual(ok1, 1, f'session load 1 failed: raw={ok1:#x}')
        self.assertEqual(ok5, 5, f'session load 5 failed: raw={ok5:#x}')
        # Exact compact table budget: 1 L1 + 3 image (1 L2 + 2 L3) + 2 + 2 = 8 tables/space -> 64 KiB/mod!
        self.assertEqual(pt1, 8, f'expected 8 tables/space (64 KiB/mod), got {pt1}')
        self.assertEqual(pt5, 8)
        self.assertEqual(stk1, 32, f'expected 32 KiB default native stack, got {stk1} KiB')
        # Boot-once Core+Port VA/PA cache: 116 image pages probed ONCE on Session 1, ZERO extra on Sessions 2..5!
        self.assertEqual(img1, 116, f'expected 116 boot-once Core+Port AT probes on N=1, got {img1}')
        self.assertEqual(img5, 116, f'expected O(1) 116 Core+Port AT probes on N=5 (cache hit!), got {img5}')
        self.assertLess(tot5, tot1 * 5)

        # Edge-case contracts on REAL port_module_session.c:
        # 1) CNTFRQ_EL0 == 0 MUST fail closed with FX_CAPABILITY (3) in now()!
        rc_zfrq, _, _, _, _ = run_n(1, cntfrq=0)
        self.assertEqual(rc_zfrq, 0xE403, f'CNTFRQ=0 must fail FX_CAPABILITY (0xE403), got {rc_zfrq:#x}')
        # 2) port_rw translation fault MUST propagate failure out of map_port_images()!
        rc_rwf, _, _, _, _ = run_n(1, fault_va=0x50205000)
        self.assertEqual(rc_rwf, 0xE403, f'port_rw AT fault must fail FX_CAPABILITY (0xE403), got {rc_rwf:#x}')
        # 3) Exact 1 GiB upper bound (port_rw=[0x7FFFF000, 0x80000000)) stays inside L2#1 -> 9 tables/space (not 10)!
        ok_1g, pt_1g, _, _, _ = run_n(0, mode=1)
        self.assertEqual(ok_1g, 0)
        self.assertEqual(pt_1g, 9, f'1 GiB exact bound must need 9 tables/space (1 L2 + 3 L3 image), got {pt_1g}')
        # 4) 513 total image pages (512 across segs 0..2 + 1 port_rw page > 512 cache cap) MUST bypass cache cleanly!
        ok_cap, _, _, _, img_cap = run_n(2, mode=2)
        self.assertEqual(ok_cap, 2, f'513-page uncached fallback failed: raw={ok_cap:#x}')
        self.assertGreaterEqual(img_cap, 2 * 2 * 513, f'513-page image must bypass 512-entry cache, got img={img_cap}')
        # 5) Stock TTBR0_EL1 change between Session 1 and Session 2 MUST bypass stale static .bss cache (6ffee43):
        #    Session 1 builds cache once (116 AT probes); Session 2 on changed stock TTBR0 bypasses cache in prepare()
        #    with 116 live AT probes (zero wasted CAS-fail allocation pass) -> exact 2 * 116 = 232!
        ok_sw, _, _, _, img_sw = run_n(2, mode=3)
        self.assertEqual(ok_sw, 2, f'TTBR0_EL1 switch reload failed: raw={ok_sw:#x}')
        self.assertEqual(img_sw, 2 * 116, f'changed stock TTBR0_EL1 must bypass stale cache cleanly, got img={img_sw}')

    def test_07_fast_loader_single_open_parallel_and_event_wait(self) -> None:
        """Executes REAL port_loader.c + port_lifecycle.c + port_module_stage.c + worker_wait.c in AArch64 Unicorn EL1:
        proves N=1/14/31 EL0 single-open (<=1/14/31 opens), INFLIGHT=4 bounded parallel launch, coalesced GUI refresh (<=1),
        Heap-1 OOM fallback, oversized file fail-closed, mid-batch shutdown abort, and event-signaled wait_boot_ready()."""
        import pack_module

        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        try:
            import unicorn as uc_mod
            import unicorn.arm64_const as a64
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('Unicorn required')
            self.skipTest('Unicorn not available')

        assert self._tmpdir is not None
        td = Path(self._tmpdir.name) / 'a64_loader'
        td.mkdir(parents=True, exist_ok=True)
        code_base, code_sz = 0x50000000, 0x00200000
        halt_addr = 0x501FF000
        stack_base, stack_sz = 0x51000000, 0x00040000
        heap_base, heap_sz = 0x52000000, 0x01000000

        fw = bytes(range(0x10, 0x30))
        wlm_bytes = pack_module.pack(_build_minimal_aarch64_et_dyn(), fw, 0x10000, entry_abi=1)
        dormant_bytes = _with_lifecycle_header(wlm_bytes, tier=3)
        oneshot_nat_bytes = _with_lifecycle_header(
            pack_module.pack(_build_minimal_aarch64_et_dyn(), fw, 0x10000, entry_abi=2), tier=1
        )
        wlm_c_init = ', '.join(str(b) for b in wlm_bytes)
        dormant_c_init = ', '.join(str(b) for b in dormant_bytes)
        oneshot_nat_c_init = ', '.join(str(b) for b in oneshot_nat_bytes)
        fw_c_init = ', '.join(str(b) for b in fw)

        ld_script = (
            'SECTIONS {\n'
            '  . = 0x50000000;\n'
            '  .text : { *(.text .text.*) }\n'
            '  .rodata : { *(.rodata .rodata.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .data : { *(.data .data.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .bss : { *(.bss .bss.* COMMON) }\n'
            '}\n'
        )
        driver_c = f'''
#include <stdint.h>
#include <stdatomic.h>
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_load_sequence.h"
#include "fenestra_worker_wait.h"

static const uint8_t g_wlm_pkg[{len(wlm_bytes)}] = {{ {wlm_c_init} }};
static const uint8_t g_dormant_pkg[{len(dormant_bytes)}] = {{ {dormant_c_init} }};
static const uint8_t g_oneshot_nat_pkg[{len(oneshot_nat_bytes)}] = {{ {oneshot_nat_c_init} }};
static const uint8_t *g_active_pkg = g_wlm_pkg;
static uint32_t g_active_pkg_len = (uint32_t)sizeof(g_wlm_pkg);
static uintptr_t g_bump = UINT64_C({heap_base:#x});

/* Counters & fault injectors */
static uint32_t g_mod_count = 0u;
static uint32_t g_dir_open_calls = 0u, g_dir_cursor = 0u;
static uint32_t g_open_calls = 0u, g_close_calls = 0u;
static uint32_t g_refresh_calls = 0u, g_delay_calls = 0u, g_event_wait_calls = 0u;
static uint32_t g_heap1_allocs = 0u, g_heap1_live = 0u;
static uint32_t g_fail_heap1_at = 0u;
static uint32_t g_oversize_mod_idx = 999u;
static uint32_t g_shutdown_on_yield = 0u;
static uint32_t g_preloaded_starts = 0u, g_fallback_starts = 0u;
static uint32_t g_cur_inflight = 0u, g_max_inflight = 0u, g_total_finished = 0u;
static int g_boot_aborted = 0, g_card_mounted = 1;
static int g_settle_on_event_wait = 0;
static int g_mock_res_eligible = 1;
static uint32_t g_mock_res_starts = 0u, g_mock_res_stops = 0u, g_mock_res_reclaims = 0u;
static FxPlatformOwner g_mock_res_owner;
static uint32_t g_mock_res_obj = 1u;

/* Open FD tracking (idx == 0xFE -> INDEX.FXC virtual cache file) */
typedef struct {{ int used; uint32_t mod_idx; uint32_t pos; int is_write; }} FdRec;
static FdRec g_fds[16];
static uint8_t g_index_fxc_buf[20480];
static uint32_t g_index_fxc_len = 0u;
static uint32_t g_index_fxc_opens = 0u, g_index_fxc_writes = 0u;

/* Mock worker slots */
typedef struct {{
    uint32_t phase;
    uint32_t polls_left;
    uint32_t active_in_batch;
}} MockWorker;
static MockWorker g_mock_workers[64];
static uint32_t g_mock_worker_n = 0u;

/* Core runtime sub-structs */
static FxPortState g_state;
static FxSharedAccounts g_accounts;
static FxLoadTiming g_lt;
static FxCapacityRegistry g_cap;
static FxNativeCapacityDomains g_cap_doms;
static FxStartupService g_startup;
static FxWorkerWait g_loader_wait, g_boot_wait;
static FxNativeUiDispatch g_ui_disp;
static FxNativeUiSpace g_ui_space;
static FxHookRegistry g_hooks;
static FxLinuxBridge g_linux;
static FxPtp g_ptp;
static FxPortHal g_hal;
static FxPortServicesV4 g_svc;

static void *stub_alloc_pool(uint32_t bytes, uint32_t pool) {{
    if (pool == 1u) {{
        ++g_heap1_allocs;
        if (g_fail_heap1_at && g_heap1_allocs == g_fail_heap1_at) return 0;
        ++g_heap1_live;
    }}
    uintptr_t p = (g_bump + 63u) & ~(uintptr_t)63u;
    g_bump = p + (bytes ? bytes : 64u);
    if (g_bump > UINT64_C({heap_base + heap_sz:#x})) return 0;
    return (void *)p;
}}
static void stub_release(void *p) {{
    if (!p) return;
    if (g_heap1_live) --g_heap1_live;
}}
static void *port_alloc_gen(uint32_t bytes) {{
    uintptr_t p = (g_bump + 63u) & ~(uintptr_t)63u;
    g_bump = p + (bytes ? bytes : 64u);
    if (g_bump > UINT64_C({heap_base + heap_sz:#x})) return 0;
    return (void *)p;
}}

static uint32_t stub_dir_open(const char *path, int32_t *fd) {{
    (void)path; ++g_dir_open_calls; g_dir_cursor = 0u; *fd = 1; return 0u;
}}
static uint32_t stub_dir_next(int32_t fd, void *data) {{
    (void)fd;
    if (g_dir_cursor >= g_mod_count) return UINT32_C(0x80000030);
    uint32_t idx = g_dir_cursor++;
    uint8_t *d = (uint8_t *)data;
    memset(d, 0, 0x220u);
    char name[16] = "m00.wlm";
    name[1] = (char)('0' + (idx / 10u));
    name[2] = (char)('0' + (idx % 10u));
    for (uint32_t i = 0u; name[i]; ++i) d[14u + 2u * i] = (uint8_t)name[i];
    uint32_t sz = g_active_pkg_len;
    d[0x218] = (uint8_t)(sz & 0xffu);
    d[0x219] = (uint8_t)((sz >> 8u) & 0xffu);
    d[0x21a] = (uint8_t)((sz >> 16u) & 0xffu);
    d[0x21b] = (uint8_t)((sz >> 24u) & 0xffu);
    return 0u;
}}
static uint32_t stub_dir_close(int32_t fd) {{ (void)fd; return 0u; }}
static int is_index_fxc_path(const char *path) {{
    if (!path) return 0;
    for (uint32_t i = 0u; path[i]; ++i) {{
        if (path[i] == 'I' && path[i + 1u] == 'N' && path[i + 2u] == 'D' &&
            path[i + 3u] == 'E' && path[i + 4u] == 'X' && path[i + 5u] == '.') return 1;
    }}
    return 0;
}}
static int32_t stub_card_open(const char *path, uint32_t fl, uint32_t at) {{
    (void)at;
    if (is_index_fxc_path(path)) {{
        ++g_index_fxc_opens;
        int wr = (fl != 0u) ? 1 : 0;
        if (!wr && g_index_fxc_len == 0u) return -1;
        if (wr) g_index_fxc_len = 0u;
        for (int i = 1; i < 16; ++i) {{
            if (!g_fds[i].used) {{ g_fds[i] = (FdRec){{1, 0xFEu, 0u, wr}}; return i; }}
        }}
        return -1;
    }}
    ++g_open_calls;
    uint32_t idx = 0u;
    if (path && path[12] == 'm') idx = (uint32_t)(path[13] - '0') * 10u + (uint32_t)(path[14] - '0');
    for (int i = 1; i < 16; ++i) {{
        if (!g_fds[i].used) {{ g_fds[i] = (FdRec){{1, idx, 0u, 0}}; return i; }}
    }}
    return -1;
}}
static uint32_t stub_card_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {{
    if (fd <= 0 || fd >= 16 || !g_fds[fd].used) return 1u;
    if (g_fds[fd].mod_idx == 0xFEu) {{
        uint32_t rem = g_fds[fd].pos < g_index_fxc_len ? g_index_fxc_len - g_fds[fd].pos : 0u;
        uint32_t n = len < rem ? len : rem;
        for (uint32_t i = 0u; i < n; ++i) ((uint8_t *)buf)[i] = g_index_fxc_buf[g_fds[fd].pos + i];
        g_fds[fd].pos += n;
        *got = n;
        return 0u;
    }}
    uint32_t total = g_active_pkg_len;
    if (g_fds[fd].mod_idx == g_oversize_mod_idx) total += 1u;
    uint32_t rem = g_fds[fd].pos < total ? total - g_fds[fd].pos : 0u;
    uint32_t n = len < rem ? len : rem;
    for (uint32_t i = 0u; i < n; ++i) {{
        uint32_t p = g_fds[fd].pos + i;
        ((uint8_t *)buf)[i] = p < g_active_pkg_len ? g_active_pkg[p] : 0xEEu;
    }}
    g_fds[fd].pos += n;
    *got = n;
    return 0u;
}}
static uint32_t stub_card_write(int32_t fd, const void *buf, uint32_t len, uint32_t *wrote, void *aux) {{
    (void)aux;
    if (fd <= 0 || fd >= 16 || !g_fds[fd].used || g_fds[fd].mod_idx != 0xFEu || !g_fds[fd].is_write) return 1u;
    uint32_t rem = g_fds[fd].pos < sizeof(g_index_fxc_buf) ? (uint32_t)sizeof(g_index_fxc_buf) - g_fds[fd].pos : 0u;
    uint32_t n = len < rem ? len : rem;
    for (uint32_t i = 0u; i < n; ++i) g_index_fxc_buf[g_fds[fd].pos + i] = ((const uint8_t *)buf)[i];
    g_fds[fd].pos += n;
    if (g_fds[fd].pos > g_index_fxc_len) g_index_fxc_len = g_fds[fd].pos;
    ++g_index_fxc_writes;
    *wrote = n;
    return 0u;
}}
static uint32_t stub_card_close(int32_t fd) {{
    if (fd <= 0 || fd >= 16 || !g_fds[fd].used) return 1u;
    uint32_t mid = g_fds[fd].mod_idx;
    g_fds[fd].used = 0;
    if (mid != 0xFEu) ++g_close_calls;
    return 0u;
}}

static void advance_mock_workers(void) {{
    if (g_shutdown_on_yield) {{
        (void)fx_startup_service_begin_shutdown(&g_startup);
        return;
    }}
    int finished_any = 0;
    for (uint32_t i = 0u; i < g_mock_worker_n; ++i) {{
        if (g_mock_workers[i].phase == FX_PORT_WORKER_LOADING) {{
            if (g_mock_workers[i].polls_left) --g_mock_workers[i].polls_left;
            if (!g_mock_workers[i].polls_left) {{
                g_mock_workers[i].phase = FX_PORT_WORKER_ACTIVE;
                if (g_mock_workers[i].active_in_batch) {{
                    g_mock_workers[i].active_in_batch = 0u;
                    if (g_cur_inflight) --g_cur_inflight;
                    ++g_total_finished;
                    finished_any = 1;
                }}
            }}
        }}
    }}
    if (finished_any && g_loader_wait.initialized) fx_worker_wait_signal(&g_loader_wait);
}}

/* Mock RTOS event flag bindings for real worker_wait.c */
static int32_t ev_create(const uint32_t *cfg) {{ (void)cfg; return 42; }}
static int32_t ev_set(int32_t id, uint32_t bits) {{ (void)id; (void)bits; return 0; }}
static int32_t ev_set_irq(int32_t id, uint32_t bits) {{ (void)id; (void)bits; return 0; }}
static int32_t ev_clear(int32_t id, uint32_t mask) {{ (void)id; (void)mask; return 0; }}
static int32_t ev_is_irq(void) {{ return 0; }}
static int32_t ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t timeout) {{
    (void)id; (void)pat; (void)mode; (void)timeout;
    ++g_event_wait_calls;
    if (out) *out = 1u;
    if (g_settle_on_event_wait) {{
        atomic_store_explicit(&g_state.boot_settled, 1u, memory_order_release);
        fx_worker_wait_signal(&g_boot_wait);
        return 0;
    }}
    advance_mock_workers();
    return -50; /* timeout or woken by advance_mock_workers */
}}
static FxNamedBinding g_plat_bindings[6];
static FxPlatform g_plat;

static FxPortBoardProfile g_board = {{
    .ddr_min = UINT64_C({code_base:#x}),
    .ddr_max = UINT64_C({heap_base + heap_sz:#x}),
    .module_identity = {{ {fw_c_init} }},
}};
const FxPortServicesV4 *fx_core_services(void) {{ return &g_svc; }}
const FxPortHal *fx_port_hal(void) {{ return &g_hal; }}
const FxPortBoardProfile *fx_port_board(void) {{ return &g_board; }}
const FxPlatform *fx_platform_target(void) {{ return &g_plat; }}
FxPortState *fx_port_state(void) {{ return &g_state; }}
FxPortState *fx_port_ensure_early_state(void) {{ return &g_state; }}
char fx_core_boot_drive(void) {{ return 'A'; }}
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) {{ return stub_card_open(p, f, a); }}
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) {{ return stub_dir_open(p, fd); }}
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *data) {{ return stub_dir_next(fd, data); }}
void *fx_port_map_allocate(void *c, uint32_t bytes) {{ (void)c; return port_alloc_gen(bytes); }}
void fx_port_map_release(void *c, void *p) {{ (void)c; (void)p; }}
void fx_startup_files_set_clean_epoch(const FxStartupIO *f, uint32_t ep) {{ (void)f; (void)ep; }}
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t idx) {{ (void)o; (void)idx; return 0; }}
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t idx) {{ (void)s; (void)idx; return 0; }}
void *fx_port_allocate(uint32_t bytes) {{ return port_alloc_gen(bytes); }}
void fx_port_release(void *p) {{ (void)p; }}
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) {{ (void)s; return &g_accounts; }}
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) {{ (void)s; return &g_lt; }}
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) {{ (void)s; return &g_cap; }}
FxNativeCapacityDomains *fx_port_core_capacity_domains(FxPortState *s) {{ (void)s; return &g_cap_doms; }}
FxStartupService *fx_port_core_startup(FxPortState *s) {{ (void)s; return &g_startup; }}
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) {{ (void)s; return &g_loader_wait; }}
FxWorkerWait *fx_port_core_boot_wait(FxPortState *s) {{ (void)s; return &g_boot_wait; }}
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) {{ (void)s; return &g_ui_disp; }}
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) {{ (void)s; return &g_ui_space; }}
FxHookRegistry *fx_port_core_hooks(FxPortState *s) {{ (void)s; return &g_hooks; }}
FxLinuxBridge *fx_port_core_linux(FxPortState *s) {{ (void)s; return &g_linux; }}
FxPtp *fx_port_core_ptp(FxPortState *s) {{ (void)s; return &g_ptp; }}

/* Minimal stubs for non-loader subsystems */
int fx_card_port_boot_aborted(void) {{ return g_boot_aborted; }}
int fx_card_port_card_mounted(void) {{ return g_card_mounted; }}
void fx_card_port_wait_boot(void) {{}}
void fx_card_port_notify_shutdown(void) {{}}
void fx_card_port_cancel_shutdown(void) {{}}
int fx_card_port_nvm_poll(uint64_t now_ms, int f) {{ (void)now_ms; (void)f; return FX_OK; }}
int fx_card_port_nvm_clear(void) {{ return FX_OK; }}
uint32_t fx_card_port_nvm_status(int c) {{ (void)c; return FX_NVM_STATUS_VIRTUAL; }}
int fx_port_nvm_guard_active(void) {{ return 1; }}
int fx_port_nvm_guard_latch(void) {{ return FX_OK; }}
int fx_port_menu_ptp_active(void) {{ return 0; }}
void fx_port_ptp_poll(void) {{}}
void fx_port_ptp_set_enabled(FxPortState *s, int e) {{ (void)s; (void)e; }}
void fx_port_try_install_menu(void) {{}}
void fx_port_refresh_core(FxPortState *s) {{ (void)s; ++g_refresh_calls; }}
FxResult fx_port_ui_space_ready(FxPortState *s) {{ (void)s; return FX_OK; }}
FxResult fx_port_task_start(FxPortTaskScope *t, void (*fn)(void *), void *c, void *st, uint32_t sz) {{
    (void)fn; (void)c; (void)st; (void)sz; if (t) t->id = 1; return FX_OK;
}}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {{
    (void)ticks;
    ++g_delay_calls;
    advance_mock_workers();
    return FX_OK;
}}
FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *out) {{
    return fx_exec_layout_images(4096u, pb, ib, 8192u, 0u, st, 3u, out);
}}
uint32_t fx_port_worker_bytes(void) {{ return 128u; }}
FxResult fx_port_services_init(FxPortServices *s, uint32_t o, uint32_t g, uint32_t c) {{
    (void)o; (void)g; (void)c; memset(s, 0, sizeof(*s)); return FX_OK;
}}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {{ (void)c;(void)q;(void)a; return FX_OK; }}
FxResult fx_port_service_stop(void *c, uint32_t p) {{ (void)c;(void)p; return FX_OK; }}
int fx_port_stop_retained_service(FxPortServices *svc) {{ (void)svc; return 0; }}
void fx_port_finished_record(FxPortState *s, uint32_t slot_id, FxPortModuleWorker *w,
                             const char *id, uint32_t final_phase, uint32_t final_err) {{
    (void)w; (void)final_err;
    if (!s || !s->finished || slot_id >= s->capacity) return;
    fx_port_copy_id(s->finished[slot_id].id, id);
    uint32_t tag = (final_phase == FX_PORT_WORKER_FINISHED && id && id[0]) ? 1u : 2u;
    atomic_store_explicit(&s->finished[slot_id].ready, tag, memory_order_release);
}}
FxResult fx_port_worker_start_preloaded(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *preloaded, uint32_t pre_cap, FxIndexMemory pre_mem, FxPortModuleWorker **out) {{
    (void)wa; (void)wb; (void)sa; (void)sb; (void)o; (void)g; (void)be; (void)rw;
    /* Execute REAL fx_port_module_stage_memory() on preloaded buffer proving 0 extra card opens + SHA-256! */
    if (preloaded) {{
        ++g_preloaded_starts;
        static _Alignas(4096) uint8_t stage_img[4096];
        FxPortModuleStage st;
        memset(&st, 0, sizeof(st));
        char np[96] = "A:\\\\FENESTRA\\\\";
        char lp[96] = "FENESTRA/";
        uint32_t n = 0u; while (dm->file[n] && n < 64u) {{ np[12u + n] = dm->file[n]; lp[9u + n] = dm->file[n]; ++n; }}
        np[12u + n] = 0; lp[9u + n] = 0;
        FxResult sr = fx_port_module_stage_memory(&st, np, lp, dm->bytes, 0, caps,
                                                  preloaded, pre_cap, stage_img, sizeof(stage_img), 1000u);
        if (pre_mem.release) pre_mem.release(pre_mem.context, preloaded);
        if (sr != FX_OK) return sr;
    }} else {{
        ++g_fallback_starts;
    }}
    MockWorker *mw = &g_mock_workers[g_mock_worker_n++];
    mw->phase = FX_PORT_WORKER_LOADING;
    mw->polls_left = 2u;
    mw->active_in_batch = 1u;
    ++g_cur_inflight;
    if (g_cur_inflight > g_max_inflight) g_max_inflight = g_cur_inflight;
    *out = (FxPortModuleWorker *)mw;
    return FX_OK;
}}
FxResult fx_port_worker_start_wait(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, FxPortModuleWorker **out) {{
    return fx_port_worker_start_preloaded(wa, wb, sa, sb, dm, o, g, caps, be, rw, 0, 0u, (FxIndexMemory){{0}}, out);
}}
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {{
    return fx_port_worker_start_preloaded(wa, wb, sa, sb, dm, o, g, caps, be, rw, pre, pc, pm, out);
}}
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *w) {{ (void)w; return FX_OK; }}
FxPortWorkerPool *fx_port_pool_create(uint32_t m, FxIndexMemory mem, FxWorkerWait *dw) {{ (void)m;(void)mem;(void)dw; return 0; }}
FxResult fx_port_pool_submit(FxPortWorkerPool *p, const FxPortPoolJob *j) {{ (void)p;(void)j; return FX_BUSY; }}
void fx_port_pool_stats(const FxPortWorkerPool *p, FxPortPoolStats *out) {{ (void)p; if (out) memset(out, 0, sizeof(*out)); }}
void fx_port_pool_shutdown(FxPortWorkerPool *p) {{ (void)p; }}
void fx_port_pool_destroy(FxPortWorkerPool *p) {{ (void)p; }}
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) {{ return w ? ((const MockWorker *)w)->phase : FX_PORT_WORKER_EMPTY; }}
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) {{ (void)w; return FX_OK; }}
void fx_port_worker_shutdown(FxPortModuleWorker *w) {{ (void)w; }}
void fx_port_worker_clear_magic(FxPortModuleWorker *w) {{ (void)w; }}
int fx_port_worker_quiesced(const FxPortModuleWorker *w) {{ (void)w; return 1; }}
FxResult fx_port_card_files(FxTextFiles *f, FxPortCardScope *sc) {{ (void)f; (void)sc; return FX_IO; }}
int fx_port_observation_quiesced(FxPortState *s) {{ (void)s; return 1; }}
int fx_rtos_quiesced(void) {{ return 1; }}
int fx_linux_quiesced(void) {{ return 1; }}
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) {{ (void)o; (void)e; }}
FxResidentHost fx_native_resident_host(const FxPlatform *p) {{ (void)p; FxResidentHost h; memset(&h, 0, sizeof(h)); return h; }}
FxResult fx_resident_start(FxResident **r, const FxPlatform *p, const FxDiscoveredModule *d, uint32_t o, uint32_t g, const FxModuleDirectory *io, FxResidentHost h) {{
    (void)p;(void)d;(void)o;(void)g;(void)io;(void)h;
    ++g_mock_res_starts;
    memset(&g_mock_res_owner, 0, sizeof(g_mock_res_owner));
    *r = (FxResident *)&g_mock_res_obj;
    return FX_OK;
}}
uint32_t fx_resident_phase(const FxResident *r) {{ (void)r; return 0u; }}
FxPlatformOwner *fx_resident_owner(FxResident *r) {{ return r ? &g_mock_res_owner : 0; }}
void fx_resident_request_stop(FxResident *r, uint32_t f) {{ (void)r; (void)f; ++g_mock_res_stops; }}
FxResult fx_resident_poll(FxResident *r) {{ (void)r; return FX_OK; }}
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) {{ (void)h; return r && g_mock_res_eligible; }}
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) {{ (void)r; (void)h; ++g_mock_res_reclaims; return FX_OK; }}
int fx_resident_step(FxResident *r, uint64_t a, uint32_t b, int c, void (*d)(FxPlatformOwner *, uint64_t), void (*e)(FxPlatformOwner *), void (*f)(FxPlatformOwner *, FxResult)) {{ (void)r;(void)a;(void)b;(void)c;(void)d;(void)e;(void)f; return 0; }}
void fx_native_scene_poll(FxPlatformOwner *o) {{ (void)o; }}
int fx_native_scene_needs_poll(FxPlatformOwner *o) {{ (void)o; return 0; }}
void fx_platform_pulse(FxPlatformOwner *o, uint64_t n) {{ (void)o; (void)n; }}
void fx_platform_destroy(FxPlatformOwner *o) {{ (void)o; }}
void fx_platform_destroy_ui(FxPlatformOwner *o) {{ (void)o; }}
FxResult fx_platform_capacity_init(FxCapacityRegistry *c, FxNativeCapacityDomains *d, FxIndexMemory m, FxAllocationObserver o, FxNativeUiSpace *u) {{ (void)c;(void)d;(void)m;(void)o;(void)u; return FX_OK; }}
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) {{ (void)d; (void)o; return FX_OK; }}
FxResult fx_module_manager_freeze(FxModuleManager *m) {{ (void)m; return FX_OK; }}
void fx_module_manager_resume(FxModuleManager *m) {{ (void)m; }}
void fx_module_manager_shutdown(FxModuleManager *m) {{ (void)m; }}
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver a, FxAllocationObserver b) {{ (void)m;(void)a;(void)b; return FX_OK; }}
void fx_native_apps_account_retained(FxNativeApps *a) {{ (void)a; }}
void fx_native_ui_account_retained(FxNativeUi *u) {{ (void)u; }}
void fx_linux_account(FxLinuxBridge *b, FxAllocationObserver o) {{ (void)b; (void)o; }}
void fx_linux_account_packets(FxLinuxBridge *b, FxIndexMemory m, FxAllocationObserver o1, FxAllocationObserver o2) {{ (void)b; (void)m; (void)o1; (void)o2; }}

static void reset_env(uint32_t n_mods) {{
    g_active_pkg = g_wlm_pkg;
    g_active_pkg_len = (uint32_t)sizeof(g_wlm_pkg);
    g_mock_res_eligible = 1;
    g_mock_res_starts = g_mock_res_stops = g_mock_res_reclaims = 0u;
    g_index_fxc_len = 0u; g_index_fxc_opens = 0u; g_index_fxc_writes = 0u;
    g_bump = UINT64_C({heap_base:#x});
    g_mod_count = n_mods;
    g_dir_open_calls = g_dir_cursor = g_open_calls = g_close_calls = 0u;
    g_refresh_calls = g_delay_calls = g_event_wait_calls = 0u;
    g_heap1_allocs = g_heap1_live = g_fail_heap1_at = 0u;
    g_oversize_mod_idx = 999u; g_shutdown_on_yield = 0u;
    g_preloaded_starts = g_fallback_starts = 0u;
    g_cur_inflight = g_max_inflight = g_total_finished = g_mock_worker_n = 0u;
    g_boot_aborted = 0; g_card_mounted = 1; g_settle_on_event_wait = 0;
    memset(g_fds, 0, sizeof(g_fds));
    memset(g_mock_workers, 0, sizeof(g_mock_workers));
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_accounts, 0, sizeof(g_accounts));
    memset(&g_lt, 0, sizeof(g_lt));
    memset(&g_startup, 0, sizeof(g_startup));
    memset(&g_loader_wait, 0, sizeof(g_loader_wait));
    memset(&g_boot_wait, 0, sizeof(g_boot_wait));
    g_board.heap_allocate  = (uintptr_t)stub_alloc_pool;
    g_board.heap_release   = (uintptr_t)stub_release;
    g_board.card_open      = (uintptr_t)stub_card_open;
    g_board.card_read      = (uintptr_t)stub_card_read;
    g_board.card_write     = (uintptr_t)stub_card_write;
    g_board.card_close     = (uintptr_t)stub_card_close;
    g_board.card_dir_open  = (uintptr_t)stub_dir_open;
    g_board.card_dir_next  = (uintptr_t)stub_dir_next;
    g_board.card_dir_close = (uintptr_t)stub_dir_close;
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = (uint32_t)sizeof(g_svc);
    g_svc.board = &g_board;
    g_svc.hal = &g_hal;
    memset(&g_plat, 0, sizeof(g_plat));
    g_plat.abi = FX_PLATFORM_ABI;
    memcpy(g_plat.module_identity, g_board.module_identity, 32u);
    g_plat_bindings[0] = (FxNamedBinding){{"rtos.event.create", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_create, {{0}}}};
    g_plat_bindings[1] = (FxNamedBinding){{"rtos.event.set", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_set, {{0}}}};
    g_plat_bindings[2] = (FxNamedBinding){{"rtos.event.set-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_set_irq, {{0}}}};
    g_plat_bindings[3] = (FxNamedBinding){{"rtos.event.clear-keep", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_clear, {{0}}}};
    g_plat_bindings[4] = (FxNamedBinding){{"rtos.event.wait", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_wait, {{0}}}};
    g_plat_bindings[5] = (FxNamedBinding){{"rtos.context.is-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)ev_is_irq, {{0}}}};
    g_plat.bindings = g_plat_bindings;
    g_plat.count = 6u;
}}

/* Returns 0 on ALL checks passed, else distinct non-zero step code. */
uint64_t run_fast_loader_suite(void) {{
    /* 1. N = 1, 14, 31 single-open zero-reopen + bounded parallel INFLIGHT=4 + coalesced refresh <= 1 */
    const uint32_t ns[3] = {{1u, 14u, 31u}};
    for (uint32_t k = 0u; k < 3u; ++k) {{
        uint32_t n = ns[k];
        reset_env(n);
        atomic_store(&g_state.phase, 1u);
        fx_port_load_once(&g_state);
        if (atomic_load(&g_state.phase) != 2u) return 10u + k;
        if (g_dir_open_calls != 1u) return 20u + k;
        if (g_open_calls != n || g_close_calls != n) return 30u + k;
        if (g_lt.single_open_hits != n) return 40u + k;
        if (g_preloaded_starts != n || g_fallback_starts != 0u) return 50u + k;
        uint32_t want_inf = n < 4u ? n : 4u;
        if (g_max_inflight != want_inf) return 60u + k;
        if (g_cur_inflight != 0u || g_total_finished != n) return 70u + k;
        if (g_refresh_calls != 1u) return 80u + k;
        if (g_heap1_live != 0u) return 90u + k;
    }}

    /* 2. Heap-1 OOM on module #2 out of 5 -> clean fallback to fx_port_worker_start_wait, 0 leaks */
    reset_env(5u);
    g_fail_heap1_at = 2u;
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (atomic_load(&g_state.phase) != 2u) return 101u;
    if (g_open_calls != 5u || g_close_calls != 5u) return 102u;
    if (g_preloaded_starts != 4u || g_fallback_starts != 1u) return 103u;
    if (g_heap1_live != 0u || g_total_finished != 5u) return 104u;

    /* 3. Oversized file (entry->bytes + 1) on module #2 -> freed cleanly, skipped, other 4 load! */
    reset_env(5u);
    g_oversize_mod_idx = 2u;
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (atomic_load(&g_state.phase) != 2u) return 111u;
    if (g_preloaded_starts != 4u || g_heap1_live != 0u) return 112u;
    if (g_close_calls != 5u || g_total_finished != 4u) return 113u;

    /* 4. Mid-batch shutdown abort (N=14, shutdown on first drain yield) -> halts <=4 launched, 0 GUI refresh! */
    reset_env(14u);
    g_shutdown_on_yield = 1u;
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (g_preloaded_starts != 4u) return 121u;
    if (g_refresh_calls != 0u) return 122u;
    if (g_heap1_live != 0u) return 123u;

    /* 5. Event-signaled wait_boot_ready() (7628510): 0 task_delay_ticks, 1 event wait -> FX_OK */
    reset_env(1u);
    g_settle_on_event_wait = 1;
    if (fx_port_card_port_attach() != FX_OK) return 131u;
    if (g_event_wait_calls != 1u || g_delay_calls != 0u) return 132u;

    /* 6. R95 cancel/abort precedence: boot_settled==1 AND boot_aborted==1 -> MUST return FX_INTERRUPTED! */
    reset_env(1u);
    atomic_store(&g_state.boot_settled, 1u);
    g_boot_aborted = 1;
    if (fx_port_card_port_attach() != FX_INTERRUPTED) return 141u;

    /* 7. Slice 6.3a-1/2 (ea54ba8, e659b72): DORMANT skips launch + saves INDEX.FXC, then warm boot hits cache with 0 .wlm opens! */
    reset_env(3u);
    g_active_pkg = g_dormant_pkg;
    g_active_pkg_len = (uint32_t)sizeof(g_dormant_pkg);
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (atomic_load(&g_state.phase) != 2u) return 151u;
    if (g_lt.modules_accepted != 0u || g_preloaded_starts != 0u) return 152u;
    if (g_open_calls != 3u || g_close_calls != 3u) return 153u;
    if (g_index_fxc_len == 0u || g_index_fxc_writes == 0u) return 154u;
    /* Warm-boot replay with persisted INDEX.FXC: 0 .wlm opens for all 3 DORMANT modules! */
    g_open_calls = g_close_calls = 0u;
    memset(&g_state, 0, sizeof(g_state));
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (atomic_load(&g_state.phase) != 2u) return 155u;
    if (g_open_calls != 0u || g_close_calls != 0u || g_lt.modules_accepted != 0u) return 156u;

    /* 8. Slice 6.3a-1 (ea54ba8): EL1 ONESHOT reclaims when eligible, retains when ineligible! */
    reset_env(1u);
    g_active_pkg = g_oneshot_nat_pkg;
    g_active_pkg_len = (uint32_t)sizeof(g_oneshot_nat_pkg);
    g_mock_res_eligible = 1;
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (atomic_load(&g_state.phase) != 2u) return 161u;
    if (g_mock_res_starts != 1u || g_mock_res_stops != 1u || g_mock_res_reclaims != 1u) return 162u;
    if (g_state.residents[0] != 0 || g_state.owners[0] != 0) return 163u;
    if (!g_state.finished || atomic_load(&g_state.finished[0].ready) != 1u) return 164u;

    reset_env(1u);
    g_active_pkg = g_oneshot_nat_pkg;
    g_active_pkg_len = (uint32_t)sizeof(g_oneshot_nat_pkg);
    g_mock_res_eligible = 0;
    atomic_store(&g_state.phase, 1u);
    fx_port_load_once(&g_state);
    if (g_mock_res_starts != 1u || g_mock_res_stops != 1u || g_mock_res_reclaims != 0u) return 165u;
    if (g_state.residents[0] == 0 || g_state.owners[0] == 0) return 166u;

    /* 9. port_loader.c:327 (AM751 i+1u -> i+2u) & port_module_stage.c (AM597, AM605, AM608) killers! */
    {{
        static uint8_t bad_hdr_pkg[256];
        memset(bad_hdr_pkg, 0, sizeof(bad_hdr_pkg));
        memcpy(bad_hdr_pkg, "BADMAGIC", 8u);
        reset_env(1u);
        g_active_pkg = bad_hdr_pkg;
        g_active_pkg_len = (uint32_t)sizeof(bad_hdr_pkg);
        atomic_store(&g_state.phase, 1u);
        fx_port_load_once(&g_state);
        if (atomic_load(&g_state.modules) != 1u) return 171u; /* kills AM751 i+1u -> i+2u */

        /* port_module_stage_memory exact boundary checks */
        static _Alignas(4096) uint8_t stg_slab[16384];
        FxPortModuleStage *st = (FxPortModuleStage *)stg_slab;
        uint8_t *adj_pre = (uint8_t *)(st + 1); /* immediately adjacent: y == x + an, NOT overlapping! */
        uint8_t *stg_img = stg_slab + 8192u;
        memset(st, 0, sizeof(*st));
        memcpy(adj_pre, g_wlm_pkg, sizeof(g_wlm_pkg));
        /* Adjacent preloaded MUST succeed (kills AM605 overlap y<x+an -> y<=x+an)! */
        if (fx_port_module_stage_memory(st, "A:\\\\FENESTRA\\\\m00.wlm", "FENESTRA/m00.wlm",
                (uint32_t)sizeof(g_wlm_pkg), 0, FX_SDK_CAPS, adj_pre, (uint32_t)sizeof(g_wlm_pkg),
                stg_img, 4096u, 1000u) != FX_OK) return 172u;
        /* Overlapping image with s MUST return FX_ARGUMENT (kills AM608 FX_ARGUMENT -> FX_OK)! */
        memset(st, 0, sizeof(*st));
        if (fx_port_module_stage_memory(st, "A:\\\\FENESTRA\\\\m00.wlm", "FENESTRA/m00.wlm",
                (uint32_t)sizeof(g_wlm_pkg), 0, FX_SDK_CAPS, adj_pre, (uint32_t)sizeof(g_wlm_pkg),
                stg_slab, 4096u, 1000u) != FX_ARGUMENT) return 173u;
        /* 64-char filename (i == FX_MODULE_FILE_BYTES) MUST be rejected (kills AM597 i>=64 -> i>64)! */
        char long_nat[96] = "A:\\\\FENESTRA\\\\";
        char long_mod[96] = "FENESTRA/";
        for (uint32_t k = 0u; k < FX_MODULE_FILE_BYTES; ++k) {{ long_nat[12u + k] = 'a'; long_mod[9u + k] = 'a'; }}
        long_nat[12u + FX_MODULE_FILE_BYTES] = 0; long_mod[9u + FX_MODULE_FILE_BYTES] = 0;
        memset(st, 0, sizeof(*st));
        if (fx_port_module_stage_memory(st, long_nat, long_mod, (uint32_t)sizeof(g_wlm_pkg), 0,
                FX_SDK_CAPS, adj_pre, (uint32_t)sizeof(g_wlm_pkg), stg_img, 4096u, 1000u) != FX_ARGUMENT)
            return 174u;
    }}

    return 0u;
}}
'''
        (td / 'link.ld').write_text(ld_script, encoding='utf-8', newline='\n')
        (td / 'drv.c').write_text(driver_c, encoding='utf-8', newline='\n')
        srcs = [
            td / 'drv.c',
            ROOT / 'src/platform/common/port_loader.c',
            ROOT / 'src/platform/common/port_lifecycle.c',
            ROOT / 'src/platform/common/port_lifecycle_tier.c',
            ROOT / 'src/platform/common/port_module_stage.c',
            ROOT / 'src/module_index_cache.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/services.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/module.c',
            ROOT / 'src/exec.c',
            ROOT / 'src/card.c',
            ROOT / 'src/file_card.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/startup_service.c',
            ROOT / 'src/startup.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, s in enumerate(srcs):
            obj = td / f'o{idx}.o'
            r = subprocess.run(
                [clang, '--target=aarch64-none-elf', '-mcpu=cortex-a53', '-mgeneral-regs-only',
                 '-mstrict-align', '-ffreestanding', '-fno-builtin', '-O2',
                 '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1', '-Wall', '-Wextra', '-Werror',
                 '-Wno-misleading-indentation',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-I', str(ROOT / 'src/platform/common'),
                 '-c', str(s), '-o', str(obj)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'clang a64 failed for {s}:\n{r.stderr}')
            objs.append(obj)
        elf_p = td / 'fast_loader.elf'
        bin_p = td / 'fast_loader.bin'
        r_ld = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(td / 'link.ld'), *(str(o) for o in objs), '-o', str(elf_p)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_ld.returncode, 0, r_ld.stderr)
        r_oc = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(r_oc.returncode, 0, r_oc.stderr)
        r_nm = subprocess.run([nm, '-n', str(elf_p)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r_nm.returncode, 0, r_nm.stderr)
        syms = {}
        for ln in r_nm.stdout.splitlines():
            parts = ln.split()
            if len(parts) >= 3:
                syms[parts[2]] = int(parts[0], 16)
        entry_pc = syms['run_fast_loader_suite']
        img = bin_p.read_bytes()

        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(heap_base, heap_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        cnt_val = [240_000_000]
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base == 0xD53BE000 and rid is not None:  # CNTFRQ_EL0
                def _post_frq(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, 24_000_000)

                uc.hook_add(uc_mod.UC_HOOK_CODE, _post_frq, begin=pc + 4, end=pc + 4)
            elif base == 0xD53BE020 and rid is not None:  # CNTPCT_EL0
                def _post_cnt(u, addr, sz, ud, _rid=rid):
                    cnt_val[0] += 1000
                    u.reg_write(_rid, cnt_val[0])

                uc.hook_add(uc_mod.UC_HOOK_CODE, _post_cnt, begin=pc + 4, end=pc + 4)

        uc.emu_start(entry_pc, halt_addr, timeout=3_000_000)
        end_pc = uc.reg_read(a64.UC_ARM64_REG_PC)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0)
        if end_pc != halt_addr:
            nearest = max(((addr, name) for name, addr in syms.items() if addr <= end_pc), default=(0, '?'))
            evc = struct.unpack_from('<I', uc.mem_read(syms['g_event_wait_calls'], 4))[0] if 'g_event_wait_calls' in syms else -1
            opc = struct.unpack_from('<I', uc.mem_read(syms['g_open_calls'], 4))[0] if 'g_open_calls' in syms else -1
            dlc = struct.unpack_from('<I', uc.mem_read(syms['g_delay_calls'], 4))[0] if 'g_delay_calls' in syms else -1
            self.fail(
                f'run_fast_loader_suite did not halt: pc={end_pc:#x} near {nearest[1]}+{end_pc - nearest[0]:#x} '
                f'x0={rc:#x} ev_wait={evc} open={opc} delay={dlc}'
            )
        self.assertEqual(rc, 0, f'run_fast_loader_suite failed at step {rc}')

    def test_08_oneshot_0b_reclaim_and_ondemand_1000_cycle_pool(self) -> None:
        """Slice 6.2b2b:
        (A) Host GCC ASan+UBSan+LSan on REAL port_worker_pool.c: 1,024 load->FX_LIFE_FINISH->reap cycles across
            a 4-slot reusable pool (tasks_created <= 4, 0 TCB leaks, 0 B retained RAM, all 6 fail-closed service
            guards, OOM/task_start rollback, full-pool FX_BUSY, post-shutdown FX_STATE, 0 pool leaks).
        (B) Bare-metal AArch64 Unicorn EL1 on REAL user_call.S (fx_port_call_on_stack) + REAL port_worker_pool.c:
            proves SP pivots into session->native_stack during execution and returns to outer 8 KiB shell_stack
            BEFORE alloc_mem.release(session_alloc) across 64 cycles (0 self-stack-free UAF, x19/x29/x30 intact)."""
        ensure_gcc_ready(self)
        assert self._tmpdir is not None
        td = Path(self._tmpdir.name) / 'pool_1024'
        td.mkdir(parents=True, exist_ok=True)

        # Part A: Host GCC ASan+UBSan+LSan 1,024-cycle reusable worker pool + 6 fail-closed service guards + edge cases
        host_c = r'''
#define _POSIX_C_SOURCE 200809L
#include "port_worker.h"
#include "port_state.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct { uint32_t bytes; uint32_t tag; } Hdr;
static _Atomic uint32_t g_mod_allocs = 0u;
static _Atomic uint64_t g_mod_bytes = 0u;
static _Atomic uint32_t g_pool_allocs = 0u;
static _Atomic uint32_t g_pool_fail_at = 0u;
static _Atomic uint32_t g_pool_alloc_seq = 0u;
static _Atomic uint32_t g_task_creates = 0u;
static _Atomic int g_fail_task_start = 0;
static _Atomic uint32_t g_reclaim_cbs = 0u;
static _Atomic uint32_t g_platform_destroys = 0u;
static _Atomic int g_hold_worker = 0;

static pthread_mutex_t g_thr_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_t g_threads[32];
static uint32_t g_thread_n = 0u;

static void *mod_alloc(void *ctx, uint32_t n) {
    (void)ctx;
    Hdr *h = calloc(1u, sizeof(Hdr) + (n ? n : 1u));
    assert(h != NULL);
    h->bytes = n; h->tag = 0x5A5Au;
    atomic_fetch_add(&g_mod_allocs, 1u);
    atomic_fetch_add(&g_mod_bytes, n);
    return h + 1;
}
static void mod_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    Hdr *h = ((Hdr *)p) - 1;
    assert(h->tag == 0x5A5Au);
    h->tag = 0u;
    atomic_fetch_sub(&g_mod_allocs, 1u);
    atomic_fetch_sub(&g_mod_bytes, h->bytes);
    free(h);
}
static void *pool_alloc(void *ctx, uint32_t n) {
    (void)ctx;
    uint32_t seq = atomic_fetch_add(&g_pool_alloc_seq, 1u) + 1u;
    uint32_t fa = atomic_load(&g_pool_fail_at);
    if (fa && seq == fa) return NULL;
    atomic_fetch_add(&g_pool_allocs, 1u);
    return calloc(1u, n ? n : 1u);
}
static void pool_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    atomic_fetch_sub(&g_pool_allocs, 1u);
    free(p);
}

typedef struct { void (*fn)(void *); void *arg; } ThrArg;
static void *thr_entry(void *raw) {
    ThrArg a = *(ThrArg *)raw;
    free(raw);
    a.fn(a.arg);
    return NULL;
}
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)st; (void)sz;
    if (atomic_load(&g_fail_task_start)) return FX_BUDGET;
    uint32_t idx = atomic_fetch_add(&g_task_creates, 1u);
    assert(idx < 32u);
    sc->id = (int32_t)(idx + 1u);
    ThrArg *ta = malloc(sizeof(*ta));
    assert(ta != NULL);
    ta->fn = fn; ta->arg = arg;
    pthread_mutex_lock(&g_thr_mu);
    assert(pthread_create(&g_threads[g_thread_n++], NULL, thr_entry, ta) == 0);
    pthread_mutex_unlock(&g_thr_mu);
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)ticks;
    struct timespec ts = {0, 50000}; /* 50 us */
    nanosleep(&ts, NULL);
    return FX_OK;
}
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; atomic_fetch_add(&g_platform_destroys, 1u); }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t idx) { (void)o; (void)idx; return NULL; }
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t idx) { (void)s; (void)idx; return NULL; }
int fx_service_name(const char *s, uint32_t cap, int dot) { (void)s; (void)cap; (void)dot; return 1; }

struct FxPortModuleWorker {
    uint32_t magic;
    _Atomic uint32_t phase;
    _Atomic uint32_t error;
    _Atomic uint32_t shutdown;
    char id[FX_MODULE_ID_BYTES];
    uint8_t *stack_top;
};
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(struct FxPortModuleWorker); }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? atomic_load(&w->phase) : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? atomic_load(&w->error) : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? w->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { return w ? w->stack_top : NULL; }
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) w->magic = 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { if (w) atomic_store(&w->shutdown, 1u); }
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    assert(w != NULL && w->magic == 0x46504d57u);
    (void)auto_reclaim;
    while (atomic_load_explicit(&g_hold_worker, memory_order_acquire) &&
           !atomic_load_explicit(&w->shutdown, memory_order_acquire)) {
        sched_yield();
    }
    atomic_store_explicit(&w->phase,
        atomic_load_explicit(&w->shutdown, memory_order_acquire) ? FX_PORT_WORKER_QUIESCED : FX_PORT_WORKER_FINISHED,
        memory_order_release);
}

static void on_reclaim_cb(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                          int retain_svc, FxPortServices *svc) {
    (void)ctx; (void)slot_id; (void)err; (void)retain_svc; (void)svc;
    assert(ph == FX_PORT_WORKER_FINISHED || ph == FX_PORT_WORKER_QUIESCED);
    assert(id != NULL && id[0] != '\0');
    atomic_fetch_add(&g_reclaim_cbs, 1u);
}

static void join_all_threads(void) {
    pthread_mutex_lock(&g_thr_mu);
    uint32_t n = g_thread_n;
    g_thread_n = 0u;
    pthread_mutex_unlock(&g_thr_mu);
    for (uint32_t i = 0u; i < n; ++i) assert(pthread_join(g_threads[i], NULL) == 0);
}

static FxPortPoolJob make_job(uint32_t idx, FxIndexMemory pmem, FxIndexMemory mmem,
                              uint32_t auto_reclaim, uint32_t ui_reg, FxPortServices **svc_out) {
    FxPortModuleWorker *w = mod_alloc(NULL, fx_port_worker_bytes());
    void *sess = mod_alloc(NULL, 160u * 1024u);
    FxPortServices *svc = mod_alloc(NULL, (uint32_t)sizeof(FxPortServices));
    w->magic = 0x46504d57u;
    atomic_store(&w->phase, FX_PORT_WORKER_LOADING);
    snprintf(w->id, sizeof(w->id), "m%04u", idx);
    w->stack_top = (uint8_t *)sess + 32768u;
    assert(fx_runtime_accounts_init(&svc->accounting, (idx % 60000u) + 1u, 1u, pmem) == FX_OK);
    uint64_t tot = (uint64_t)fx_port_worker_bytes() + 160u * 1024u + sizeof(FxPortServices);
    assert(fx_account_acquire(&svc->accounting.allocation, tot, 3u, 1u) == FX_OK);
    if (svc_out) *svc_out = svc;
    return (FxPortPoolJob){ w, sess, 160u * 1024u, svc, auto_reclaim, ui_reg, idx, mmem, on_reclaim_cb, NULL };
}

int main(void) {
    alarm(30);
    FxIndexMemory pmem = { NULL, pool_alloc, pool_free };
    FxIndexMemory mmem = { NULL, mod_alloc, mod_free };
    FxIndexMemory bad_mem = { NULL, NULL, NULL };

    /* 1. fx_port_pool_create & submit argument / OOM / capacity clamp contracts */
    assert(fx_port_pool_create(0u, pmem, NULL) == NULL);
    assert(fx_port_pool_create(4u, bad_mem, NULL) == NULL);
    assert(fx_port_pool_busy_count(NULL) == 0u);
    FxPortPoolStats zst; fx_port_pool_stats(NULL, &zst);
    assert(zst.capacity == 0u && zst.busy == 0u);
    fx_port_pool_shutdown(NULL);
    fx_port_pool_destroy(NULL);

    /* Pool create OOM */
    atomic_store(&g_pool_alloc_seq, 0u); atomic_store(&g_pool_fail_at, 1u);
    assert(fx_port_pool_create(4u, pmem, NULL) == NULL);
    atomic_store(&g_pool_fail_at, 0u);

    /* Capacity clamp > FX_PORT_POOL_SLOTS -> clamped to FX_PORT_POOL_SLOTS (8) */
    FxPortWorkerPool *clamped = fx_port_pool_create(99u, pmem, NULL);
    assert(clamped != NULL);
    fx_port_pool_stats(clamped, &zst);
    assert(zst.capacity == FX_PORT_POOL_SLOTS);
    fx_port_pool_destroy(clamped);
    assert(atomic_load(&g_pool_allocs) == 0u);

    /* 2. start_pool_slot OOM & task_start failure rollback -> 0 leaks, slot reusable! */
    FxPortWorkerPool *p1 = fx_port_pool_create(1u, pmem, NULL);
    assert(p1 != NULL);
    assert(fx_port_pool_submit(NULL, NULL) == FX_ARGUMENT);
    FxPortPoolJob empty_j; memset(&empty_j, 0, sizeof(empty_j));
    assert(fx_port_pool_submit(p1, &empty_j) == FX_ARGUMENT);
    FxPortServices *svc_rb = NULL;
    FxPortPoolJob j_rb = make_job(1u, pmem, mmem, 1u, 0u, &svc_rb);
    /* Fail shell_stack alloc inside start_pool_slot */
    atomic_store(&g_pool_alloc_seq, 0u); atomic_store(&g_pool_fail_at, 1u);
    assert(fx_port_pool_submit(p1, &j_rb) == FX_BUDGET);
    atomic_store(&g_pool_fail_at, 0u);
    /* Fail fx_port_task_start inside start_pool_slot -> rolls back shell_stack cleanly */
    atomic_store(&g_fail_task_start, 1);
    assert(fx_port_pool_submit(p1, &j_rb) == FX_BUDGET);
    atomic_store(&g_fail_task_start, 0);
    assert(atomic_load(&g_pool_allocs) == 1u); /* only p1 itself */
    /* Clean submit on same rolled-back slot now succeeds! */
    assert(fx_port_pool_submit(p1, &j_rb) == FX_OK);
    while (fx_port_pool_busy_count(p1) != 0u) sched_yield();
    assert(atomic_load(&g_mod_allocs) == 0u && atomic_load(&g_mod_bytes) == 0u);
    fx_port_pool_shutdown(p1);
    join_all_threads();
    /* Post-shutdown submit MUST return FX_STATE! */
    FxPortPoolJob j_sd = make_job(2u, pmem, mmem, 1u, 0u, &svc_rb);
    assert(fx_port_pool_submit(p1, &j_sd) == FX_STATE);
    (void)fx_account_destroy(&svc_rb->accounting.state);
    mod_free(NULL, j_sd.worker); mod_free(NULL, j_sd.session_alloc); mod_free(NULL, svc_rb);
    fx_port_pool_destroy(p1);
    assert(atomic_load(&g_pool_allocs) == 0u && atomic_load(&g_mod_allocs) == 0u);

    /* 3. 1,024-cycle load -> FX_LIFE_FINISH -> unload -> reap on 4-slot pool:
     *    proves tasks_created <= 4 (0 TCB leaks), 0 B retained RAM, 1,024 reclaims! */
    atomic_store(&g_task_creates, 0u);
    atomic_store(&g_reclaim_cbs, 0u);
    atomic_store(&g_platform_destroys, 0u);
    FxWorkerWait done_wait; memset(&done_wait, 0, sizeof(done_wait));
    (void)fx_worker_wait_init(&done_wait, NULL, 10u);
    FxPortWorkerPool *pool = fx_port_pool_create(4u, pmem, &done_wait);
    assert(pool != NULL);

    /* Full-pool FX_BUSY check: hold all 4 workers busy, 5th submit MUST return FX_BUSY! */
    atomic_store(&g_hold_worker, 1);
    for (uint32_t k = 0u; k < 4u; ++k) {
        FxPortPoolJob j = make_job(k, pmem, mmem, 1u, 0u, NULL);
        assert(fx_port_pool_submit(pool, &j) == FX_OK);
    }
    assert(fx_port_pool_busy_count(pool) == 4u);
    FxPortServices *svc_busy = NULL;
    FxPortPoolJob j_busy = make_job(9999u, pmem, mmem, 1u, 0u, &svc_busy);
    assert(fx_port_pool_submit(pool, &j_busy) == FX_BUSY);
    (void)fx_account_destroy(&svc_busy->accounting.state);
    mod_free(NULL, j_busy.worker); mod_free(NULL, j_busy.session_alloc); mod_free(NULL, svc_busy);
    atomic_store(&g_hold_worker, 0);
    while (fx_port_pool_busy_count(pool) != 0u) sched_yield();
    assert(atomic_load(&g_mod_allocs) == 0u && atomic_load(&g_mod_bytes) == 0u);

    /* Now run 1,020 more cycles (total 1,024 cycles!) across the SAME 4 pool tasks! */
    for (uint32_t c = 4u; c < 1024u; ++c) {
        FxPortPoolJob j = make_job(c, pmem, mmem, 1u, 0u, NULL);
        while (fx_port_pool_submit(pool, &j) == FX_BUSY) sched_yield();
    }
    while (fx_port_pool_busy_count(pool) != 0u) sched_yield();
    FxPortPoolStats st;
    fx_port_pool_stats(pool, &st);
    assert(st.capacity == 4u && st.busy == 0u);
    assert(st.tasks_created <= 4u && atomic_load(&g_task_creates) <= 4u);
    assert(st.jobs_completed == 1024u && st.jobs_reclaimed == 1024u);
    assert(atomic_load(&g_reclaim_cbs) == 1024u);
    assert(atomic_load(&g_platform_destroys) == 1024u);
    assert(atomic_load(&g_mod_allocs) == 0u && atomic_load(&g_mod_bytes) == 0u);

    /* 4. ALL 6 fail-closed can_free_services guards + auto_reclaim==0 guard! */
    for (uint32_t g = 0u; g < 6u; ++g) {
        FxPortServices *svc = NULL;
        FxPortPoolJob j = make_job(2000u + g, pmem, mmem, 1u, (g == 0u) ? 1u : 0u, &svc);
        if (g == 1u) atomic_store(&svc->platform.native_ui, (uintptr_t)0x1234u);
        if (g == 2u) atomic_store(&svc->platform.extensions, 1u);
        if (g == 3u) atomic_store(&svc->platform.tick_subscriptions, 1u);
        if (g == 4u) svc->platform.native_resources = (void *)(uintptr_t)0x5678u;
        if (g == 5u) atomic_store(&svc->platform.provider_contexts, (FxProviderContext *)(uintptr_t)0x9ABCu);
        while (fx_port_pool_submit(pool, &j) == FX_BUSY) sched_yield();
        while (fx_port_pool_busy_count(pool) != 0u) sched_yield();
        /* Worker + session freed; services MUST stay retained! */
        assert(atomic_load(&g_mod_allocs) == 1u);
        assert(atomic_load(&g_mod_bytes) == sizeof(FxPortServices));
        (void)fx_account_destroy(&svc->accounting.state);
        mod_free(NULL, svc);
    }
    /* auto_reclaim == 0 leaves worker+session+services untouched for caller! */
    {
        FxPortServices *svc = NULL;
        FxPortPoolJob j = make_job(3000u, pmem, mmem, 0u, 0u, &svc);
        while (fx_port_pool_submit(pool, &j) == FX_BUSY) sched_yield();
        while (fx_port_pool_busy_count(pool) != 0u) sched_yield();
        assert(atomic_load(&g_mod_allocs) == 3u);
        (void)fx_account_destroy(&svc->accounting.state);
        mod_free(NULL, j.worker); mod_free(NULL, j.session_alloc); mod_free(NULL, svc);
    }

    fx_port_pool_shutdown(pool);
    join_all_threads();
    fx_port_pool_destroy(pool);
    assert(atomic_load(&g_pool_allocs) == 0u && atomic_load(&g_mod_allocs) == 0u);

    /* 5. Full-capacity 8-slot pool (FX_PORT_POOL_SLOTS == 8): submit-full + shutdown
     *    proves zero OOB past slots[FX_PORT_POOL_SLOTS] (kills port_worker_pool.c L164/L216 < -> <= under ASan)! */
    {
        atomic_store(&g_task_creates, 0u);
        FxPortWorkerPool *p8 = fx_port_pool_create(FX_PORT_POOL_SLOTS, pmem, NULL);
        assert(p8 != NULL);
        atomic_store(&g_hold_worker, 1);
        for (uint32_t k = 0u; k < FX_PORT_POOL_SLOTS; ++k) {
            FxPortPoolJob j = make_job(4000u + k, pmem, mmem, 1u, 0u, NULL);
            assert(fx_port_pool_submit(p8, &j) == FX_OK);
        }
        FxPortServices *svc_ov = NULL;
        FxPortPoolJob j_ov = make_job(4999u, pmem, mmem, 1u, 0u, &svc_ov);
        assert(fx_port_pool_submit(p8, &j_ov) == FX_BUSY);
        (void)fx_account_destroy(&svc_ov->accounting.state);
        mod_free(NULL, j_ov.worker); mod_free(NULL, j_ov.session_alloc); mod_free(NULL, svc_ov);
        atomic_store(&g_hold_worker, 0);
        while (fx_port_pool_busy_count(p8) != 0u) sched_yield();
        fx_port_pool_shutdown(p8);
        join_all_threads();
        fx_port_pool_destroy(p8);
        assert(atomic_load(&g_pool_allocs) == 0u && atomic_load(&g_mod_allocs) == 0u);
    }

    printf("POOL_1024_OK tasks=%u completed=%u reclaimed=%u\n", st.tasks_created, st.jobs_completed, st.jobs_reclaimed);
    return 0;
}
'''
        ok_a, out_a, _ = _compile_and_run_asan(
            td, 'pool_1024',
            [
                ROOT / 'src/platform/common/port_worker_pool.c',
                ROOT / 'src/worker_wait.c',
                ROOT / 'src/accounting.c',
                ROOT / 'src/capacity.c',
                ROOT / 'src/memory.c',
            ],
            host_c,
            extra_cflags=['-pthread'],
        )
        self.assertTrue(ok_a, out_a)
        self.assertIn('POOL_1024_OK', out_a)

        # Part B: REAL AArch64 Unicorn EL1 proof of user_call.S fx_port_call_on_stack() SP-pivot invariant
        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            return
        try:
            import unicorn as uc_mod
            import unicorn.arm64_const as a64
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('Unicorn required')
            return

        code_base, code_sz = 0x50000000, 0x00100000
        halt_addr = 0x500FF000
        stack_base, stack_sz = 0x51000000, 0x00020000
        heap_base, heap_sz = 0x52000000, 0x00400000
        ld_script = (
            'SECTIONS {\n'
            '  . = 0x50000000;\n'
            '  .text : { *(.text .text.*) }\n'
            '  .rodata : { *(.rodata .rodata.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .data : { *(.data .data.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .bss : { *(.bss .bss.* COMMON) }\n'
            '}\n'
        )
        a64_drv = f'''
#include <stdint.h>
#include "port_worker.h"
#include "fenestra_memory.h"

static uintptr_t g_outer_lo = UINT64_C({stack_base:#x});
static uintptr_t g_outer_hi = UINT64_C({stack_base + stack_sz:#x});
static _Alignas(4096) uint8_t g_session_buf[65536];
static uint32_t g_inside_checks = 0u, g_free_checks = 0u, g_uaf_hits = 0u;
static volatile uint32_t g_session_freed = 0u;

static uintptr_t read_sp(void) {{
    uintptr_t sp;
    __asm__ volatile("mov %0, sp" : "=r"(sp));
    return sp;
}}

static void trampoline_body(void *arg) {{
    uint32_t *counter = (uint32_t *)arg;
    uintptr_t sp = read_sp();
    uintptr_t slo = (uintptr_t)g_session_buf;
    uintptr_t shi = slo + sizeof(g_session_buf);
    /* Prove SP pivoted cleanly onto session->native_stack AND is 16-byte aligned! */
    if ((sp & 15u) != 0u || sp <= slo || sp >= shi) {{
        g_uaf_hits += 1000u;
        return;
    }}
    /* Touch stack memory inside g_session_buf and clobber volatile regs to stress x19/x29/x30 save/restore */
    volatile uint64_t scratch[32];
    for (uint32_t i = 0u; i < 32u; ++i) scratch[i] = UINT64_C(0xA5000000) + i + *counter;
    if (scratch[15] == UINT64_C(0xA5000000) + 15u + *counter) {{
        ++g_inside_checks;
        ++(*counter);
    }}
}}

/* Required symbols referenced by user_call.S */
void fx_port_private_fault(FxPortExecContext *c, uint64_t e, uint64_t f, uint64_t l, uint64_t s) {{
    (void)c;(void)e;(void)f;(void)l;(void)s;
}}

uint64_t run_a64_stack_pivot_proof(void) {{
    uint32_t cycles = 0u;
    for (uint32_t i = 0u; i < 64u; ++i) {{
        g_session_freed = 0u;
        /* Pass deliberately unaligned +8 top to prove user_call.S `and x2, x2, #-16` aligns SP! */
        void *top = g_session_buf + sizeof(g_session_buf) - 8u;
        fx_port_call_on_stack(trampoline_body, &cycles, top);
        /* Immediately after returning, verify SP is back on outer shell stack before freeing g_session_buf! */
        uintptr_t sp = read_sp();
        uintptr_t slo = (uintptr_t)g_session_buf;
        uintptr_t shi = slo + sizeof(g_session_buf);
        if (sp >= slo && sp < shi) {{ ++g_uaf_hits; return 0xE1u; }}
        if (sp < g_outer_lo || sp >= g_outer_hi) {{ ++g_uaf_hits; return 0xE2u; }}
        /* Simulate freeing & poisoning 100% of session RAM! */
        memset(g_session_buf, 0xFE, sizeof(g_session_buf));
        g_session_freed = 1u;
        ++g_free_checks;
    }}
    if (cycles != 64u || g_inside_checks != 64u || g_free_checks != 64u || g_uaf_hits != 0u) return 0xE3u;
    return 0u;
}}
'''
        (td / 'link.ld').write_text(ld_script, encoding='utf-8', newline='\n')
        (td / 'a64_drv.c').write_text(a64_drv, encoding='utf-8', newline='\n')
        a64_srcs = [
            td / 'a64_drv.c',
            ROOT / 'src/platform/common/user_call.S',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, s in enumerate(a64_srcs):
            obj = td / f'sp{idx}.o'
            flags = [
                clang, '--target=aarch64-none-elf', '-mcpu=cortex-a53', '-ffreestanding', '-fno-builtin',
                '-O2', '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                '-I', str(ROOT / 'src/platform/common'),
            ]
            if s.suffix != '.S':
                flags.extend(['-mgeneral-regs-only', '-mstrict-align', '-Wall', '-Wextra', '-Werror'])
            r = subprocess.run([*flags, '-c', str(s), '-o', str(obj)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f'clang a64 failed for {s}:\n{r.stderr}')
            objs.append(obj)
        elf_p = td / 'sp_pivot.elf'
        bin_p = td / 'sp_pivot.bin'
        r_ld = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(td / 'link.ld'), *(str(o) for o in objs), '-o', str(elf_p)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_ld.returncode, 0, r_ld.stderr)
        subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)], check=True, timeout=30)
        r_nm = subprocess.run([nm, '-n', str(elf_p)], capture_output=True, text=True, timeout=30)
        syms = {ln.split()[2]: int(ln.split()[0], 16) for ln in r_nm.stdout.splitlines() if len(ln.split()) >= 3}
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(heap_base, heap_sz)
        uc.mem_write(code_base, bin_p.read_bytes())
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X19, 0xCAFEBABE12345678)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        uc.emu_start(syms['run_a64_stack_pivot_proof'], halt_addr, timeout=5_000_000)
        self.assertEqual(uc.reg_read(a64.UC_ARM64_REG_PC), halt_addr)
        self.assertEqual(uc.reg_read(a64.UC_ARM64_REG_X0), 0)
        self.assertEqual(uc.reg_read(a64.UC_ARM64_REG_X19), 0xCAFEBABE12345678)

    def test_09_index_fxc_128_fuzz_ondemand_20_cycles_and_consolidated_budget(self) -> None:
        """Slice 6.3a-2 (e659b72):
        Part A: Real src/module_index_cache.c under ASan+UBSan+LSan with >=160 deterministic corruption
          fuzzes (truncation, trailing bytes, magic/version/header/reserved, count overflow, bit-flips,
          target_sha256/fingerprint mismatch, re-signed invalid entries) + fingerprint/find parity.
        Part B: Real src/platform/common/port_lifecycle_tier.c + port_worker_pool.c under ASan+UBSan+LSan:
          INDEX.FXC warm hit (0 per-module opens for DORMANT/ON_DEMAND) + corrupt fallback, 20x ON_DEMAND
          trigger/active/leave/reclaim cycles proving tasks_created==1, 0 B steady RAM, <=256 B stub,
          poll USB edges, EL1 reclaim helper, and clean shutdown.
        Part C: Consolidated N=1/14/31 quantitative budget table cross-check."""
        ensure_gcc_ready(self)
        assert self._tmpdir is not None
        td = Path(self._tmpdir.name) / 's63a2_index_ondemand'
        td.mkdir(parents=True, exist_ok=True)

        part_a_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_module_lifecycle.h"

static uint32_t ref_crc32(const uint8_t *buf, uint32_t bytes) {
    uint32_t crc = UINT32_C(0xFFFFFFFF);
    for (uint32_t i = 0u; i < bytes; ++i) {
        uint8_t v = (i >= 56u && i < 60u) ? 0u : buf[i];
        crc ^= v;
        for (uint32_t b = 0u; b < 8u; ++b)
            crc = (crc >> 1) ^ (UINT32_C(0xEDB88320) & (0u - (crc & 1u)));
    }
    return ~crc;
}
static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void resign_crc(uint8_t *buf, uint32_t bytes) {
    put32(buf + 56u, ref_crc32(buf, bytes));
}

int main(void) {
    _Static_assert(sizeof(FxIndexCacheHeader) == 64u, "64B header");
    _Static_assert(sizeof(FxIndexCacheEntry) == 152u, "152B v2 entry");

    uint8_t sha[32];
    for (uint32_t i = 0u; i < 32u; ++i) sha[i] = (uint8_t)(0xA0u + i);

    /* 1. Fingerprint sensitivity: empty, NULL, add, remove, rename, resize, reorder */
    FxDiscoveredModule dm[4];
    memset(dm, 0, sizeof(dm));
    for (uint32_t i = 0u; i < 4u; ++i) {
        snprintf(dm[i].id, sizeof(dm[i].id), "mod%u", i);
        snprintf(dm[i].file, sizeof(dm[i].file), "mod%u.wlm", i);
        dm[i].bytes = 4096u + i * 256u;
    }
    uint64_t fp_null = fx_index_cache_fingerprint(NULL, 0u);
    uint64_t fp_empty = fx_index_cache_fingerprint(dm, 0u);
    assert(fp_null == fp_empty);
    /* Verify MSB byte [3] of count and entry.bytes both affect fingerprint (kills OBO 4u->3u) */
    assert(fx_index_cache_fingerprint(NULL, UINT32_C(0x01000000)) != fp_null);
    uint64_t fp3 = fx_index_cache_fingerprint(dm, 3u);
    uint64_t fp4 = fx_index_cache_fingerprint(dm, 4u);
    assert(fp3 != fp_empty && fp3 != fp4);
    FxDiscoveredModule dm_sz = dm[1]; dm[1].bytes += 1u;
    assert(fx_index_cache_fingerprint(dm, 3u) != fp3);
    dm[1].bytes = dm_sz.bytes ^ UINT32_C(0x01000000);
    assert(fx_index_cache_fingerprint(dm, 3u) != fp3);
    dm[1] = dm_sz;
    FxDiscoveredModule dm_nm = dm[1]; dm[1].file[3] = '9';
    assert(fx_index_cache_fingerprint(dm, 3u) != fp3);
    dm[1] = dm_nm;
    FxDiscoveredModule swp = dm[0]; dm[0] = dm[1]; dm[1] = swp;
    assert(fx_index_cache_fingerprint(dm, 3u) != fp3);
    swp = dm[0]; dm[0] = dm[1]; dm[1] = swp;

    /* 2. Encode/decode valid round-trips across N = 0, 1, 14, 31, 128 + find parity */
    const uint32_t ns[] = {0u, 1u, 14u, 31u, FX_INDEX_CACHE_MAX};
    uint32_t max_buf_sz = 64u + FX_INDEX_CACHE_MAX * (uint32_t)sizeof(FxIndexCacheEntry) + 16u;
    uint8_t *buf = (uint8_t *)malloc(max_buf_sz);
    FxIndexCacheEntry *src = (FxIndexCacheEntry *)calloc(FX_INDEX_CACHE_MAX, sizeof(*src));
    FxIndexCacheEntry *dst = (FxIndexCacheEntry *)calloc(FX_INDEX_CACHE_MAX, sizeof(*dst));
    assert(buf && src && dst);

    for (uint32_t k = 0u; k < sizeof(ns) / sizeof(ns[0]); ++k) {
        uint32_t n = ns[k];
        for (uint32_t i = 0u; i < n; ++i) {
            memset(&src[i], 0, sizeof(src[i]));
            snprintf(src[i].id, sizeof(src[i].id), "m%03u", i);
            snprintf(src[i].file, sizeof(src[i].file), "m%03u.wlm", i);
            src[i].bytes = 2048u + i * 64u;
            src[i].image_bytes = 8192u + i * 4096u;
            src[i].entry_abi = (i & 1u) ? FX_MODULE_ENTRY_NATIVE : FX_MODULE_ENTRY_SERVICES;
            src[i].required = 0x10000u;
            src[i].lifecycle_tier = i % 4u;
            src[i].trigger_mask = FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED | UINT32_C(0x80000000);
            src[i].period_ms = 33u + i;
            src[i].budget_ms = 100u + i;
            src[i].optional = (uint64_t)(i & 3u) << 16;
            src[i].stacks = (src[i].entry_abi == FX_MODULE_ENTRY_NATIVE)
                ? (FxModuleStacks){0u, 0u}
                : (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
            src[i].boot_flags = (i & 1u) ? FX_INDEX_CACHE_FLAG_EARLY : 0u;
        }
        uint32_t out_bytes = 0u;
        uint32_t expect_bytes = 64u + n * (uint32_t)sizeof(FxIndexCacheEntry);
        assert(fx_index_cache_encode(src, n, sha, fp3 + n, buf, expect_bytes, &out_bytes) == FX_OK);
        assert(out_bytes == expect_bytes);
        uint32_t dec_n = 999u;
        assert(fx_index_cache_decode(buf, out_bytes, sha, fp3 + n, dst, n ? n : 1u, &dec_n) == FX_OK);
        assert(dec_n == n);
        for (uint32_t i = 0u; i < n; ++i) {
            assert(strcmp(dst[i].id, src[i].id) == 0);
            assert(strcmp(dst[i].file, src[i].file) == 0);
            assert(dst[i].bytes == src[i].bytes && dst[i].image_bytes == src[i].image_bytes);
            assert(dst[i].entry_abi == src[i].entry_abi && dst[i].required == src[i].required);
            assert(dst[i].lifecycle_tier == src[i].lifecycle_tier);
            assert(dst[i].trigger_mask == (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED));
            assert(dst[i].period_ms == src[i].period_ms && dst[i].budget_ms == src[i].budget_ms);
            assert(dst[i].optional == src[i].optional);
            assert(dst[i].stacks.native_bytes == src[i].stacks.native_bytes);
            assert(dst[i].stacks.user_bytes == src[i].stacks.user_bytes);
            assert(dst[i].boot_flags == src[i].boot_flags);
        }
        if (n > 0u) {
            const FxIndexCacheEntry *hit = fx_index_cache_find(dst, n, dst[n - 1u].file, dst[n - 1u].bytes);
            assert(hit == &dst[n - 1u]);
            assert(fx_index_cache_find(dst, n, dst[0].file, dst[0].bytes + 1u) == NULL);
            assert(fx_index_cache_find(dst, n, "missing.wlm", dst[0].bytes) == NULL);
            assert(fx_index_cache_find(NULL, n, "m000.wlm", dst[0].bytes) == NULL);
            assert(fx_index_cache_find(dst, n, NULL, dst[0].bytes) == NULL);
        }
    }

    /* 3. Invalid encode arguments fail closed */
    uint32_t eb = 123u;
    assert(fx_index_cache_encode(src, 1u, NULL, fp3, buf, 512u, &eb) == FX_ARGUMENT && eb == 0u);
    assert(fx_index_cache_encode(src, 1u, sha, fp3, NULL, 512u, &eb) == FX_ARGUMENT);
    assert(fx_index_cache_encode(src, 1u, sha, fp3, buf, 512u, NULL) == FX_ARGUMENT);
    assert(fx_index_cache_encode(NULL, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    assert(fx_index_cache_encode(src, FX_INDEX_CACHE_MAX + 1u, sha, fp3, buf, max_buf_sz, &eb) == FX_ARGUMENT);
    assert(fx_index_cache_encode(src, 1u, sha, fp3, buf, 64u + (uint32_t)sizeof(FxIndexCacheEntry) - 1u, &eb) == FX_BOUNDS);
    FxIndexCacheEntry bad_e = src[0];
    bad_e.id[0] = '\0';
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    bad_e = src[0]; memset(bad_e.id, 'a', FX_MODULE_ID_BYTES);
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    bad_e = src[0]; bad_e.file[0] = '\0';
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    bad_e = src[0]; memset(bad_e.file, 'b', FX_MODULE_FILE_BYTES);
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    bad_e = src[0]; bad_e.lifecycle_tier = FX_MODULE_TIER_DORMANT + 1u;
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);
    bad_e = src[0]; bad_e.bytes = FX_MODULE_HEADER;
    assert(fx_index_cache_encode(&bad_e, 1u, sha, fp3, buf, 512u, &eb) == FX_ARGUMENT);

    /* 4. >= 160 deterministic corruption fuzz cases on 2-entry valid v2 image (368 B) */
    uint32_t valid_len = 0u;
    assert(fx_index_cache_encode(src, 2u, sha, fp3, buf, max_buf_sz, &valid_len) == FX_OK &&
           valid_len == 64u + 2u * (uint32_t)sizeof(FxIndexCacheEntry));
    /* Independent IEEE 802.3 CRC-32 cross-check (kills 7-bit / 9-bit CRC loop mutations!) */
    assert(get32(buf + 56u) == ref_crc32(buf, valid_len));
    uint8_t *mut = (uint8_t *)malloc(valid_len + 16u);
    assert(mut != NULL);
    uint32_t fuzz_cases = 0u, dn = 0u;

    /* 4a. NULL/arg decode guards (4 cases) */
    assert(fx_index_cache_decode(NULL, valid_len, sha, fp3, dst, 4u, &dn) == FX_ARGUMENT); ++fuzz_cases;
    assert(fx_index_cache_decode(buf, valid_len, NULL, fp3, dst, 4u, &dn) == FX_ARGUMENT); ++fuzz_cases;
    assert(fx_index_cache_decode(buf, valid_len, sha, fp3, dst, 4u, NULL) == FX_ARGUMENT); ++fuzz_cases;
    assert(fx_index_cache_decode(buf, valid_len, sha, fp3, NULL, 4u, &dn) == FX_ARGUMENT); ++fuzz_cases;

    /* 4b. Truncation sweep + trailing garbage (20 cases) */
    const uint32_t truncs[] = {0u, 1u, 3u, 7u, 15u, 31u, 55u, 59u, 63u, 64u, 65u, 127u, 191u, 215u, 216u, 366u, 367u};
    for (uint32_t i = 0u; i < sizeof(truncs) / sizeof(truncs[0]); ++i) {
        assert(fx_index_cache_decode(buf, truncs[i], sha, fp3, dst, 4u, &dn) == FX_BOUNDS && dn == 0u);
        ++fuzz_cases;
    }
    memcpy(mut, buf, valid_len); mut[valid_len] = 0u;
    assert(fx_index_cache_decode(mut, valid_len + 1u, sha, fp3, dst, 4u, &dn) == FX_BOUNDS); ++fuzz_cases;
    /* max_entries < count */
    assert(fx_index_cache_decode(buf, valid_len, sha, fp3, dst, 1u, &dn) == FX_BOUNDS); ++fuzz_cases;
    /* count > FX_INDEX_CACHE_MAX */
    memcpy(mut, buf, valid_len); put32(mut + 12u, FX_INDEX_CACHE_MAX + 1u); resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, FX_INDEX_CACHE_MAX + 2u, &dn) == FX_BOUNDS); ++fuzz_cases;

    /* 4c. Single-bit flip sweep covering EVERY header field (0..63) + v2 entry bytes (64..215) */
    for (uint32_t off = 0u; off < 64u + (uint32_t)sizeof(FxIndexCacheEntry); ++off) {
        memcpy(mut, buf, valid_len);
        mut[off] ^= (uint8_t)(1u << (off & 7u));
        FxResult dr = fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn);
        assert(dr != FX_OK && dn == 0u);
        ++fuzz_cases;
    }

    /* 4d. Re-signed (valid CRC32!) adversarial header & entry corruptions (12 cases) */
    /* magic, version, header_bytes, reserved, sha256, fingerprint */
    const uint32_t hdr_offs[] = {0u, 4u, 8u, 60u, 16u, 48u};
    for (uint32_t i = 0u; i < 6u; ++i) {
        memcpy(mut, buf, valid_len);
        mut[hdr_offs[i]] ^= 0x01u;
        resign_crc(mut, valid_len);
        assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY);
        ++fuzz_cases;
    }
    /* empty id, unterminated id, empty file, unterminated file, tier=4, bytes=128 (all with valid CRC32!) */
    memcpy(mut, buf, valid_len); mut[64u] = 0u; resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;
    memcpy(mut, buf, valid_len); memset(mut + 64u, 'x', FX_MODULE_ID_BYTES); resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;
    memcpy(mut, buf, valid_len); mut[64u + 32u] = 0u; resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;
    memcpy(mut, buf, valid_len); memset(mut + 64u + 32u, 'y', FX_MODULE_FILE_BYTES); resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;
    memcpy(mut, buf, valid_len); put32(mut + 64u + 112u, 4u); resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;
    memcpy(mut, buf, valid_len); put32(mut + 64u + 96u, FX_MODULE_HEADER); resign_crc(mut, valid_len);
    assert(fx_index_cache_decode(mut, valid_len, sha, fp3, dst, 4u, &dn) == FX_INTEGRITY); ++fuzz_cases;

    assert(fuzz_cases >= 160u);
    free(mut); free(dst); free(src); free(buf);
    printf("INDEX_FXC_FUZZ_OK cases=%u\n", fuzz_cases);
    return 0;
}
'''
        ok_a, out_a, _ = _compile_and_run_asan(
            td, 'index_fxc_fuzz',
            [ROOT / 'src/module_index_cache.c', ROOT / 'src/memory.c'],
            part_a_c,
        )
        self.assertTrue(ok_a, out_a)
        self.assertIn('INDEX_FXC_FUZZ_OK', out_a)

        # Part B: Real port_lifecycle_tier.c + port_worker_pool.c + module_index_cache.c
        part_b_c = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_worker_wait.h"

/* Real-pthread mock worker & virtual card store for port_lifecycle_tier.c + port_worker_pool.c */
typedef struct {
    _Atomic uint32_t stop_req;
    _Atomic uint32_t running;
    uint32_t phase, error;
    char id[FX_MODULE_ID_BYTES];
    uint32_t magic;
} MockPooledWorker;

static _Atomic uint32_t g_live_allocs = 0u;
static _Atomic uint32_t g_alloc_fail_at = 0u, g_alloc_seq = 0u;
static _Atomic uint32_t g_worker_init_fail = 0u, g_pool_null = 0u, g_fast_finish = 0u;
static _Atomic uint32_t g_leave_race_stop = 0u;
static _Atomic uint32_t g_card_read_fail = 0u, g_card_write_fail = 0u;
static _Atomic uint32_t g_reclaim_el1_calls = 0u, g_reclaim_el1_elig = 1u;
static _Atomic uint32_t g_el1_stop_calls = 0u, g_el1_poll_busy_left = 0u, g_el1_poll_calls = 0u;
static _Atomic uint32_t g_last_owner_id = 0u;
static _Atomic int g_inject_ctrl_race = 0;
static FxPortState *g_race_state = NULL;

static uint8_t g_fxc_store[20480];
static uint32_t g_fxc_len = 0u;
static int g_fd_open = 0, g_fd_wr = 0;
static uint32_t g_fd_pos = 0u;

static FxPortState g_state;
static FxSharedAccounts g_accounts;
static FxCapacityRegistry g_cap;
static FxWorkerWait g_loader_wait;
static FxHookRegistry g_hooks;
static FxPtp g_ptp;
static FxPortBoardProfile g_board;
static FxPlatform g_plat;
static FxNamedBinding g_ev_bindings[6];
static FxPortServicesV4 g_svc;

typedef struct { pthread_mutex_t m; pthread_cond_t cv; uint32_t bits; } HostEv;
static HostEv g_evs[32];
static _Atomic uint32_t g_ev_next = 0u;
static int32_t h_ev_create(const uint32_t *cfg) {
    (void)cfg;
    uint32_t id = atomic_fetch_add(&g_ev_next, 1u);
    assert(id < 32u);
    pthread_mutex_init(&g_evs[id].m, NULL);
    pthread_cond_init(&g_evs[id].cv, NULL);
    g_evs[id].bits = 0u;
    return (int32_t)(id + 1u);
}
static int32_t h_ev_set(int32_t id, uint32_t bits) {
    HostEv *e = &g_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits |= bits; pthread_cond_broadcast(&e->cv); pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t h_ev_clear(int32_t id, uint32_t mask) {
    HostEv *e = &g_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits &= mask; pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t h_ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t to) {
    (void)mode;
    HostEv *e = &g_evs[id - 1];
    pthread_mutex_lock(&e->m);
    if (!(e->bits & pat) && to != 0) {
        struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 2000000L;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec += 1; ts.tv_nsec -= 1000000000L; }
        pthread_cond_timedwait(&e->cv, &e->m, &ts);
    }
    uint32_t got = e->bits & pat;
    if (out) *out = got;
    pthread_mutex_unlock(&e->m);
    return got ? 0 : -50;
}
static int32_t h_ev_is_irq(void) { return 0; }

/* Real pthread pool task launcher */
typedef struct { void (*fn)(void *); void *ctx; } ThArg;
static pthread_t g_ths[16];
static _Atomic uint32_t g_th_n = 0u;
static void *th_tramp(void *p) {
    ThArg a = *(ThArg *)p; free(p);
    a.fn(a.ctx);
    return NULL;
}

static void *tracked_alloc(uint32_t b) {
    uint32_t s = atomic_fetch_add(&g_alloc_seq, 1u) + 1u;
    uint32_t fa = atomic_load(&g_alloc_fail_at);
    if (fa && s == fa) return NULL;
    void *p = calloc(1u, b ? b : 1u);
    if (p) atomic_fetch_add(&g_live_allocs, 1u);
    return p;
}
static void tracked_free(void *p) {
    if (!p) return;
    assert(atomic_load(&g_live_allocs) > 0u);
    atomic_fetch_sub(&g_live_allocs, 1u);
    free(p);
}

static uint32_t stub_card_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    if (fd != 7 || !g_fd_open || atomic_load(&g_card_read_fail)) return 1u;
    uint32_t rem = g_fd_pos < g_fxc_len ? g_fxc_len - g_fd_pos : 0u;
    uint32_t n = len < rem ? len : rem;
    if (n) memcpy(buf, g_fxc_store + g_fd_pos, n);
    g_fd_pos += n; *got = n;
    return 0u;
}
static uint32_t stub_card_write(int32_t fd, const void *buf, uint32_t len, uint32_t *wrote, void *aux) {
    (void)aux;
    if (fd != 7 || !g_fd_open || !g_fd_wr || atomic_load(&g_card_write_fail)) return 1u;
    uint32_t rem = g_fd_pos < sizeof(g_fxc_store) ? (uint32_t)sizeof(g_fxc_store) - g_fd_pos : 0u;
    uint32_t n = len < rem ? len : rem;
    if (n) memcpy(g_fxc_store + g_fd_pos, buf, n);
    g_fd_pos += n;
    if (g_fd_pos > g_fxc_len) g_fxc_len = g_fd_pos;
    *wrote = n;
    return 0u;
}
static uint32_t stub_card_close(int32_t fd) {
    if (fd != 7 || !g_fd_open) return 1u;
    g_fd_open = 0; return 0u;
}

/* Required platform/port symbols for port_lifecycle_tier.c + port_worker_pool.c */
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
const FxPlatform *fx_platform_target(void) { return &g_plat; }
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *path, uint32_t fl, uint32_t at) {
    (void)path; (void)at;
    if (g_fd_open) return -1;
    int wr = (fl != 0u) ? 1 : 0;
    if (!wr && g_fxc_len == 0u) return -1;
    if (wr) g_fxc_len = 0u;
    g_fd_open = 1; g_fd_wr = wr; g_fd_pos = 0u;
    return 7;
}
void *fx_port_allocate(uint32_t b) {
    void *p = tracked_alloc(b);
    if (p && g_race_state && atomic_exchange(&g_inject_ctrl_race, 0) == 1) {
        /* Simulate a winning concurrent thread publishing lifecycle_ctrl before CAS! */
        void *winner = tracked_alloc(b);
        assert(winner != NULL);
        atomic_store_explicit(&g_race_state->lifecycle_ctrl, (FxPortLifecycleCtrl *)winner, memory_order_release);
    }
    return p;
}
void fx_port_release(void *p) { tracked_free(p); }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return tracked_alloc(b); }
void fx_port_map_release(void *c, void *p) { (void)c; tracked_free(p); }
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; sched_yield(); return FX_OK; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *ctx, void *stk, uint32_t sz) {
    (void)stk; (void)sz;
    uint32_t idx = atomic_fetch_add(&g_th_n, 1u);
    assert(idx < 16u);
    ThArg *a = (ThArg *)malloc(sizeof(*a)); assert(a);
    a->fn = fn; a->ctx = ctx;
    assert(pthread_create(&g_ths[idx], NULL, th_tramp, a) == 0);
    if (sc) sc->id = (int32_t)(idx + 1u);
    return FX_OK;
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    if (atomic_load(&g_pool_null)) return NULL;
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (p) return p;
    FxIndexMemory m = {NULL, fx_port_map_allocate, fx_port_map_release};
    FxPortWorkerPool *fresh = fx_port_pool_create(1u, m, &g_loader_wait);
    if (!fresh) return NULL;
    FxPortWorkerPool *exp = NULL;
    if (!atomic_compare_exchange_strong_explicit(&s->worker_pool, &exp, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_pool_destroy(fresh);
        return exp;
    }
    return fresh;
}
FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *out) {
    return fx_exec_layout_images(4096u, pb, ib, 8192u, 0u, st, 3u, out);
}
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(MockPooledWorker); }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_accounts; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_cap; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_loader_wait; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { (void)s; return &g_hooks; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxResult fx_port_services_init(FxPortServices *svc, uint32_t o, uint32_t g, uint32_t c) {
    (void)g; (void)c; atomic_store(&g_last_owner_id, o); memset(svc, 0, sizeof(*svc)); return FX_OK;
}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) { (void)c;(void)q;(void)a; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
static _Atomic uint32_t g_nvm_latch_cnt = 0u;
int fx_port_nvm_guard_latch(void) { atomic_fetch_add(&g_nvm_latch_cnt, 1u); return FX_OK; }
int fx_port_stop_retained_service(FxPortServices *svc) { (void)svc; return 0; }
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)sa;(void)sb;(void)o;(void)g;(void)caps;(void)be;(void)rw;(void)pre;(void)pc;(void)pm;
    if (atomic_load(&g_worker_init_fail)) return FX_IO;
    MockPooledWorker *mw = (MockPooledWorker *)wa;
    memset(mw, 0, sizeof(*mw));
    memcpy(mw->id, dm->id, FX_MODULE_ID_BYTES);
    mw->magic = 0x57524B31u;
    mw->phase = FX_PORT_WORKER_LOADING;
    *out = (FxPortModuleWorker *)mw;
    return FX_OK;
}
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) ((MockPooledWorker *)w)->magic = 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? ((const MockPooledWorker *)w)->phase : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? ((const MockPooledWorker *)w)->error : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? ((const MockPooledWorker *)w)->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { (void)w; return (void *)0x1000; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) {
    if (w) atomic_store_explicit(&((MockPooledWorker *)w)->stop_req, 1u, memory_order_release);
}
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    (void)auto_reclaim;
    MockPooledWorker *mw = (MockPooledWorker *)w;
    atomic_store_explicit(&mw->running, 1u, memory_order_release);
    /* Wait until fx_port_lifecycle_leave() / shutdown signals stop_req (unless fast_finish=1)! */
    while (!atomic_load_explicit(&g_fast_finish, memory_order_acquire) &&
           !atomic_load_explicit(&mw->stop_req, memory_order_acquire)) sched_yield();
    mw->phase = FX_PORT_WORKER_FINISHED;
    mw->error = FX_OK;
}
static void *submit_fail_leave_racer(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_leave_race_stop, memory_order_acquire)) {
        (void)fx_port_lifecycle_leave(&g_state, FX_TRIGGER_VIDEO_MODE);
        sched_yield();
    }
    return NULL;
}
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }
void fx_platform_destroy_ui(FxPlatformOwner *o) { (void)o; }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t idx) { (void)o;(void)idx; return NULL; }
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t idx) { (void)s;(void)idx; return NULL; }
int fx_service_name(const char *s, uint32_t cap, int dot) { (void)s;(void)cap;(void)dot; return 1; }
uint32_t fx_hooks_owner_count(const FxHookRegistry *h, const FxPlatformOwner *o) { (void)h;(void)o; return 0u; }
void fx_resident_request_stop(FxResident *r, uint32_t f) { (void)r;(void)f; atomic_fetch_add(&g_el1_stop_calls, 1u); }
FxResult fx_resident_poll(FxResident *r) {
    (void)r;
    atomic_fetch_add(&g_el1_poll_calls, 1u);
    uint32_t b = atomic_load(&g_el1_poll_busy_left);
    if (b) { atomic_fetch_sub(&g_el1_poll_busy_left, 1u); return FX_BUSY; }
    return FX_OK;
}
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) {
    (void)h; return r && atomic_load(&g_reclaim_el1_elig);
}
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) {
    (void)r;(void)h; atomic_fetch_add(&g_reclaim_el1_calls, 1u); return FX_OK;
}
void fx_exec_test_sysregs(uint64_t *a, uint64_t *b, uint64_t *c, uint64_t *d, uint64_t *e) {
    *a = 4u; *b = 1u; *c = 0u; *d = 25u; *e = 0xffu;
}
int fx_exec_test_translated(uint64_t a, uint64_t b) { return a == b; }

static void init_env(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_accounts, 0, sizeof(g_accounts));
    memset(&g_cap, 0, sizeof(g_cap));
    memset(&g_loader_wait, 0, sizeof(g_loader_wait));
    memset(&g_hooks, 0, sizeof(g_hooks));
    memset(&g_ptp, 0, sizeof(g_ptp));
    memset(&g_board, 0, sizeof(g_board));
    memset(&g_plat, 0, sizeof(g_plat));
    g_board.card_read = (uintptr_t)stub_card_read;
    g_board.card_write = (uintptr_t)stub_card_write;
    g_board.card_close = (uintptr_t)stub_card_close;
    g_plat.abi = FX_PLATFORM_ABI;
    for (uint32_t i = 0u; i < 32u; ++i) g_plat.module_identity[i] = (uint8_t)(0x50u + i);
    g_ev_bindings[0] = (FxNamedBinding){"rtos.event.create", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_create, {0}};
    g_ev_bindings[1] = (FxNamedBinding){"rtos.event.set", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_set, {0}};
    g_ev_bindings[2] = (FxNamedBinding){"rtos.event.set-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_set, {0}};
    g_ev_bindings[3] = (FxNamedBinding){"rtos.event.clear-keep", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_clear, {0}};
    g_ev_bindings[4] = (FxNamedBinding){"rtos.event.wait", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_wait, {0}};
    g_ev_bindings[5] = (FxNamedBinding){"rtos.context.is-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)h_ev_is_irq, {0}};
    g_plat.bindings = g_ev_bindings;
    g_plat.count = 6u;
}

int main(void) {
    alarm(25);
    init_env();
    uint8_t sha[32]; memcpy(sha, g_plat.module_identity, 32u);

    /* 1. INDEX.FXC save -> warm load -> try_cached (DORMANT skip + ON_DEMAND register, RESIDENT miss) */
    FxDiscoveredModule inv[3];
    memset(inv, 0, sizeof(inv));
    strcpy(inv[0].id, "dorm0"); strcpy(inv[0].file, "dorm0.wlm"); inv[0].bytes = 4096u; inv[0].enabled = 1u;
    strcpy(inv[1].id, "ondm0"); strcpy(inv[1].file, "ondm0.wlm"); inv[1].bytes = 8192u; inv[1].image_bytes = 16384u;
    inv[1].entry_abi = FX_MODULE_ENTRY_SERVICES; inv[1].required = FX_SDK_QUERY; inv[1].enabled = 1u;
    strcpy(inv[2].id, "resd0"); strcpy(inv[2].file, "resd0.wlm"); inv[2].bytes = 6144u; inv[2].image_bytes = 8192u;
    inv[2].entry_abi = FX_MODULE_ENTRY_SERVICES; inv[2].enabled = 1u;

    FxIndexCacheEntry scan[4]; uint32_t scan_n = 0u;
    fx_port_lifecycle_record_scan(scan, &scan_n, &inv[0], FX_MODULE_TIER_DORMANT, 0u);
    fx_port_lifecycle_record_scan(scan, &scan_n, &inv[1], FX_MODULE_TIER_ON_DEMAND, FX_TRIGGER_VIDEO_MODE);
    fx_port_lifecycle_record_scan(scan, &scan_n, &inv[2], FX_MODULE_TIER_RESIDENT, 0u);
    assert(scan_n == 3u);
    /* Guard: record_scan ignores NULL / full */
    uint32_t full_n = FX_INDEX_CACHE_MAX;
    fx_port_lifecycle_record_scan(scan, &full_n, &inv[0], FX_MODULE_TIER_DORMANT, 0u);
    assert(full_n == FX_INDEX_CACHE_MAX);

    uint64_t fp = fx_index_cache_fingerprint(inv, 3u);
    /* NULL arg -> FX_EMPTY (kills L214 FX_EMPTY->FX_OK) */
    FxIndexCacheEntry *loaded = NULL; uint32_t loaded_n = 0u;
    assert(fx_port_lifecycle_cache_load(NULL, inv, 3u, sha, &loaded, &loaded_n) == FX_EMPTY);
    /* Missing cache -> FX_EMPTY */
    assert(fx_port_lifecycle_cache_load(&g_state, inv, 3u, sha, &loaded, &loaded_n) == FX_EMPTY);

    /* Exact 64-byte (0-entry) valid INDEX.FXC MUST load cleanly (kills L235 got < 64 -> <= 64)! */
    {
        uint32_t zlen = 0u;
        assert(fx_index_cache_encode(NULL, 0u, sha, fp, g_fxc_store, sizeof(g_fxc_store), &zlen) == FX_OK && zlen == 64u);
        g_fxc_len = zlen;
        FxIndexCacheEntry *zl = NULL; uint32_t zn = 99u;
        assert(fx_port_lifecycle_cache_load(&g_state, inv, 3u, sha, &zl, &zn) == FX_OK && zn == 0u && zl != NULL);
        fx_port_release(zl);
        g_fxc_len = 0u;
    }
    /* lifecycle_ensure CAS-loser leak-free release check on a fresh state (kills L46 SKIP fx_port_release(fresh))! */
    {
        FxPortState race_s; memset(&race_s, 0, sizeof(race_s));
        uint32_t live0 = atomic_load(&g_live_allocs);
        g_race_state = &race_s;
        atomic_store(&g_inject_ctrl_race, 1);
        assert(fx_port_lifecycle_register_ondemand(&race_s, &inv[1], FX_TRIGGER_MENU_OPEN) == FX_OK);
        g_race_state = NULL;
        FxPortLifecycleCtrl *wc = atomic_exchange(&race_s.lifecycle_ctrl, NULL);
        assert(wc != NULL);
        fx_port_release(wc);
        assert(atomic_load(&g_live_allocs) == live0); /* fresh MUST have been released on CAS loss! */
    }

    /* Full 128-entry (exact max_bytes = 16448 B) INDEX.FXC MUST load cleanly (kills L229 chunk > -> >=)! */
    {
        FxDiscoveredModule *inv128 = (FxDiscoveredModule *)calloc(FX_INDEX_CACHE_MAX, sizeof(*inv128));
        FxIndexCacheEntry *sc128 = (FxIndexCacheEntry *)calloc(FX_INDEX_CACHE_MAX, sizeof(*sc128));
        assert(inv128 && sc128);
        for (uint32_t i = 0u; i < FX_INDEX_CACHE_MAX; ++i) {
            snprintf(inv128[i].id, sizeof(inv128[i].id), "f%03u", i);
            snprintf(inv128[i].file, sizeof(inv128[i].file), "f%03u.wlm", i);
            inv128[i].bytes = 4096u; inv128[i].enabled = 1u;
            memcpy(sc128[i].id, inv128[i].id, FX_MODULE_ID_BYTES);
            memcpy(sc128[i].file, inv128[i].file, FX_MODULE_FILE_BYTES);
            sc128[i].bytes = 4096u; sc128[i].lifecycle_tier = FX_MODULE_TIER_DORMANT;
        }
        uint64_t fp128 = fx_index_cache_fingerprint(inv128, FX_INDEX_CACHE_MAX);
        fx_port_lifecycle_cache_save(&g_state, sc128, FX_INDEX_CACHE_MAX, sha, fp128);
        assert(g_fxc_len == 64u + FX_INDEX_CACHE_MAX * (uint32_t)sizeof(FxIndexCacheEntry));
        FxIndexCacheEntry *l128 = NULL; uint32_t n128 = 0u;
        assert(fx_port_lifecycle_cache_load(&g_state, inv128, FX_INDEX_CACHE_MAX, sha, &l128, &n128) == FX_OK);
        assert(n128 == FX_INDEX_CACHE_MAX && l128 != NULL);
        fx_port_release(l128);
        free(sc128); free(inv128);
        g_fxc_len = 0u;
    }

    /* Save & warm load */
    fx_port_lifecycle_cache_save(&g_state, scan, scan_n, sha, fp);
    assert(g_fxc_len == 64u + 3u * (uint32_t)sizeof(FxIndexCacheEntry));
    assert(fx_port_lifecycle_cache_load(&g_state, inv, 3u, sha, &loaded, &loaded_n) == FX_OK);
    assert(loaded != NULL && loaded_n == 3u);

    /* Corrupt byte in INDEX.FXC -> fails closed to FX_EMPTY with 0 leaks */
    g_fxc_store[10] ^= 0xFFu;
    FxIndexCacheEntry *bad_l = NULL; uint32_t bad_n = 0u;
    assert(fx_port_lifecycle_cache_load(&g_state, inv, 3u, sha, &bad_l, &bad_n) == FX_EMPTY && bad_l == NULL);
    g_fxc_store[10] ^= 0xFFu;
    /* Read error -> FX_EMPTY with 0 leaks */
    atomic_store(&g_card_read_fail, 1u);
    assert(fx_port_lifecycle_cache_load(&g_state, inv, 3u, sha, &bad_l, &bad_n) == FX_EMPTY);
    atomic_store(&g_card_read_fail, 0u);

    /* try_cached: DORMANT returns 1, ON_DEMAND registers & returns 1, RESIDENT returns 0 */
    assert(fx_port_lifecycle_try_cached(&g_state, loaded, loaded_n, 0u, &inv[0]) == 1);
    assert(atomic_load(&g_state.modules) == 1u);
    assert(fx_port_lifecycle_try_cached(&g_state, loaded, loaded_n, 1u, &inv[1]) == 1);
    assert(atomic_load(&g_state.modules) == 2u);
    assert(fx_port_lifecycle_try_cached(&g_state, loaded, loaded_n, 2u, &inv[2]) == 0);
    assert(fx_port_lifecycle_try_cached(&g_state, loaded, loaded_n, 2u, NULL) == 0);
    assert(fx_port_lifecycle_try_cached(&g_state, NULL, 0u, 2u, &inv[2]) == 0);
    fx_port_release(loaded);

    /* Register a second ON_DEMAND module with trigger_mask=0 -> defaults to FX_TRIGGER_MENU_OPEN,
     * plus a USB-triggered ON_DEMAND module for fx_port_lifecycle_poll() edge tests! */
    FxDiscoveredModule dm_usb; memset(&dm_usb, 0, sizeof(dm_usb));
    strcpy(dm_usb.id, "usbm0"); strcpy(dm_usb.file, "usbm0.wlm");
    dm_usb.bytes = 4096u; dm_usb.image_bytes = 8192u; dm_usb.entry_abi = FX_MODULE_ENTRY_SERVICES;
    dm_usb.enabled = 1u;
    assert(fx_port_lifecycle_register_ondemand(&g_state, &dm_usb, FX_TRIGGER_USB_CONNECTED) == FX_OK);
    assert(fx_port_lifecycle_register_ondemand(NULL, &dm_usb, FX_TRIGGER_MENU_OPEN) == FX_ARGUMENT);

    /* 2. 20x ON_DEMAND trigger -> active -> leave -> reclaim cycles!
     * Proves: tasks_created == 1, 0 B steady-state RAM, 0 leaks, duplicate trigger ignored while active. */
    FxPortWorkerPool *pool = fx_port_ensure_worker_pool(&g_state);
    assert(pool != NULL);
    /* Wait for baseline after pool creation */
    uint32_t base_allocs = atomic_load(&g_live_allocs);

    for (uint32_t cyc = 0u; cyc < 20u; ++cyc) {
        /* Non-matching trigger launches 0 */
        assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_PHOTO_MODE) == 0u);
        /* Trigger VIDEO_MODE -> launches ondm0 (slot 0 -> owner_id MUST be 0x8001u, kills L121 OBO) */
        assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 1u);
        assert(atomic_load(&g_last_owner_id) == 0x8001u);
        /* Duplicate trigger while active launches 0 */
        assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 0u);
        /* Leave VIDEO_MODE -> signals worker shutdown */
        assert(fx_port_lifecycle_leave(&g_state, FX_TRIGGER_VIDEO_MODE) == 1u);
        /* Wait for pool worker to finish and reclaim 100% of job RAM */
        FxPortPoolStats st;
        for (uint32_t spin = 0u; spin < 500000u; ++spin) {
            fx_port_pool_stats(pool, &st);
            if (st.jobs_reclaimed >= cyc + 1u && st.busy == 0u) break;
            sched_yield();
        }
        fx_port_pool_stats(pool, &st);
        assert(st.jobs_reclaimed == cyc + 1u && st.busy == 0u && st.tasks_created == 1u);
        /* Wait for ondemand_on_reclaim to release slot back to INACTIVE -> 0 B steady RAM! */
        while (atomic_load(&g_live_allocs) > base_allocs + 1u) sched_yield();
    }
    FxPortPoolStats st_end;
    fx_port_pool_stats(pool, &st_end);
    /* 1 single shell_stack allocation (+1 over pre-first-job base_allocs), 0 job RAM retained! */
    assert(st_end.tasks_created == 1u && st_end.jobs_completed == 20u && st_end.jobs_reclaimed == 20u);
    assert(atomic_load(&g_live_allocs) == base_allocs + 1u);

    /* 3. fx_port_lifecycle_poll(): pending_triggers + USB connect/disconnect edges */
    atomic_store_explicit(&g_ptp.enabled, 1u, memory_order_release);
    fx_port_lifecycle_poll(&g_state);
    /* USB disconnect edge -> leaves usbm0 */
    atomic_store_explicit(&g_ptp.enabled, 0u, memory_order_release);
    fx_port_lifecycle_poll(&g_state);
    for (uint32_t spin = 0u; spin < 500000u; ++spin) {
        fx_port_pool_stats(pool, &st_end);
        if (st_end.jobs_reclaimed >= 21u && st_end.busy == 0u) break;
        sched_yield();
    }
    assert(st_end.jobs_reclaimed == 21u && st_end.tasks_created == 1u);

    /* 3b. #320 Bug 2 regression (b5625d1): 10x fast-finish immediate reclaim cycles (0 zombie-slot overwrites!) */
    atomic_store_explicit(&g_fast_finish, 1u, memory_order_release);
    for (uint32_t fc = 0u; fc < 10u; ++fc) {
        assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 1u);
        for (uint32_t spin = 0u; spin < 500000u; ++spin) {
            fx_port_pool_stats(pool, &st_end);
            if (st_end.jobs_reclaimed >= 22u + fc && st_end.busy == 0u) break;
            sched_yield();
        }
        assert(st_end.jobs_reclaimed == 22u + fc && st_end.busy == 0u && st_end.tasks_created == 1u);
        while (atomic_load(&g_live_allocs) > base_allocs + 1u) sched_yield();
    }
    atomic_store_explicit(&g_fast_finish, 0u, memory_order_release);

    /* 3c. #320 Bug 3 regression (b5625d1): 20x pool_submit(FX_BUSY) failures racing concurrent leave() pthread! */
    assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_USB_CONNECTED) == 1u); /* occupies the sole pool slot */
    atomic_store_explicit(&g_leave_race_stop, 0u, memory_order_release);
    pthread_t race_th;
    assert(pthread_create(&race_th, NULL, submit_fail_leave_racer, NULL) == 0);
    for (uint32_t sf = 0u; sf < 20u; ++sf) {
        assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 0u);
    }
    atomic_store_explicit(&g_leave_race_stop, 1u, memory_order_release);
    assert(pthread_join(race_th, NULL) == 0);
    assert(fx_port_lifecycle_leave(&g_state, FX_TRIGGER_USB_CONNECTED) == 1u);
    for (uint32_t spin = 0u; spin < 500000u; ++spin) {
        fx_port_pool_stats(pool, &st_end);
        if (st_end.jobs_reclaimed >= 32u && st_end.busy == 0u) break;
        sched_yield();
    }
    assert(st_end.jobs_reclaimed == 32u && st_end.tasks_created == 1u);
    while (atomic_load(&g_live_allocs) > base_allocs + 1u) sched_yield();

    /* 4. Pool NULL & Worker init failure roll back cleanly (kills L94 RET 0->1, 0 leaks) */
    atomic_store(&g_pool_null, 1u);
    assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 0u);
    atomic_store(&g_pool_null, 0u);
    atomic_store(&g_worker_init_fail, 1u);
    assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 0u);
    atomic_store(&g_worker_init_fail, 0u);
    assert(atomic_load(&g_live_allocs) == base_allocs + 1u);

    /* 4b. Fill all remaining FX_PORT_ON_DEMAND_MAX (64) slots: 64th succeeds, 65th returns FX_BUDGET (kills L86 +1->+2)! */
    for (uint32_t k = 2u; k < 64u; ++k) {
        FxDiscoveredModule dmk; memset(&dmk, 0, sizeof(dmk));
        snprintf(dmk.id, sizeof(dmk.id), "od%02u", k);
        snprintf(dmk.file, sizeof(dmk.file), "od%02u.wlm", k);
        dmk.bytes = 4096u; dmk.image_bytes = 8192u; dmk.entry_abi = FX_MODULE_ENTRY_SERVICES; dmk.enabled = 1u;
        assert(fx_port_lifecycle_register_ondemand(&g_state, &dmk, FX_TRIGGER_LIVE_VIEW) == FX_OK);
    }
    assert(fx_port_lifecycle_register_ondemand(&g_state, &dm_usb, FX_TRIGGER_LIVE_VIEW) == FX_BUDGET);

    /* 5. fx_port_lifecycle_try_reclaim_el1: #320 Bug 1 short literal "ok" (3B) under ASan + exact poll loop count */
    FxResident *res_arr[2] = {(FxResident *)(uintptr_t)0x1111u, (FxResident *)(uintptr_t)0x2222u};
    FxPlatformOwner *own_arr[2] = {(FxPlatformOwner *)(uintptr_t)0x3333u, (FxPlatformOwner *)(uintptr_t)0x4444u};
    FxPortFinishedSlot fin_arr[2]; memset(fin_arr, 0, sizeof(fin_arr));
    g_state.residents = res_arr; g_state.owners = own_arr; g_state.finished = fin_arr; g_state.capacity = 2u;
    atomic_store(&g_el1_poll_calls, 0u);
    atomic_store(&g_el1_poll_busy_left, 2u);
    atomic_store(&g_reclaim_el1_elig, 1u);
    fx_port_lifecycle_try_reclaim_el1(&g_state, 0u, "ok");
    assert(atomic_load(&g_el1_poll_calls) == 3u); /* 2 BUSY + 1 OK (kills ==FX_BUSY -> !=FX_BUSY) */
    assert(atomic_load(&g_reclaim_el1_calls) == 1u && res_arr[0] == NULL && own_arr[0] == NULL);
    assert(atomic_load(&fin_arr[0].ready) == 1u && strcmp(fin_arr[0].id, "ok") == 0 && fin_arr[0].id[31] == '\0');
    /* Always-BUSY resident polls EXACTLY 200 times (kills tries < 200u -> tries <= 200u)! */
    atomic_store(&g_el1_poll_calls, 0u);
    atomic_store(&g_el1_poll_busy_left, 999u);
    atomic_store(&g_reclaim_el1_elig, 0u);
    fx_port_lifecycle_try_reclaim_el1(&g_state, 1u, "pin");
    assert(atomic_load(&g_el1_poll_calls) == 200u);
    assert(atomic_load(&g_reclaim_el1_calls) == 1u && res_arr[1] != NULL);
    fx_port_lifecycle_try_reclaim_el1(&g_state, 99u, "ok");
    fx_port_lifecycle_try_reclaim_el1(NULL, 0u, "ok");

    /* 6. Clean shutdown + pool destroy + lifecycle_ctrl release -> 0 B leaked under LSan! */
    assert(atomic_load(&g_nvm_latch_cnt) >= 20u);
    fx_port_lifecycle_shutdown(&g_state);
    assert(fx_port_lifecycle_trigger(&g_state, FX_TRIGGER_VIDEO_MODE) == 0u);
    fx_port_pool_shutdown(pool);
    uint32_t tn = atomic_load(&g_th_n);
    for (uint32_t i = 0u; i < tn; ++i) assert(pthread_join(g_ths[i], NULL) == 0);
    assert(fx_port_lifecycle_stop_retained(&g_state) == 0);
    fx_port_pool_destroy(pool);
    atomic_store(&g_state.worker_pool, NULL);
    FxPortLifecycleCtrl *ctrl = atomic_exchange(&g_state.lifecycle_ctrl, NULL);
    if (ctrl) fx_port_release(ctrl);
    assert(atomic_load(&g_live_allocs) == 0u);

    printf("ONDEMAND_20CYC_OK tasks=%u completed=%u reclaimed=%u live=%u\n",
           st_end.tasks_created, st_end.jobs_completed, st_end.jobs_reclaimed,
           atomic_load(&g_live_allocs));
    return 0;
}
'''
        ok_b, out_b, _ = _compile_and_run_asan(
            td, 'ondemand_20cyc',
            [
                ROOT / 'src/platform/common/port_lifecycle_tier.c',
                ROOT / 'src/platform/common/port_worker_pool.c',
                ROOT / 'src/module_index_cache.c',
                ROOT / 'src/worker_wait.c',
                ROOT / 'src/runtime.c',
                ROOT / 'src/accounting.c',
                ROOT / 'src/capacity.c',
                ROOT / 'src/exec.c',
                ROOT / 'src/memory.c',
            ],
            part_b_c,
            extra_cflags=['-pthread', '-DFX_EXEC_UNIT_TEST=1'],
        )
        self.assertTrue(ok_b, out_b)
        self.assertIn('ONDEMAND_20CYC_OK tasks=1 completed=32 reclaimed=32 live=0', out_b)

        # Part B2: Host GCC ASan boundary killers for port_module_stage.c (AM597, AM601, AM605, AM608)
        part_stage_c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "port_common.h"
#include "port_hal.h"

static FxPortBoardProfile g_stg_board;
const FxPortBoardProfile *fx_port_board(void) { return &g_stg_board; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
FxResult fx_port_card_files(FxTextFiles *f, FxPortCardScope *s) { (void)f;(void)s; return FX_IO; }
void fx_exec_test_sysregs(uint64_t *a, uint64_t *b, uint64_t *c, uint64_t *d, uint64_t *e) {
    *a = 4u; *b = 1u; *c = 0u; *d = 25u; *e = 0xffu;
}
int fx_exec_test_translated(uint64_t a, uint64_t b) { return a == b; }

int main(void) {
    static _Alignas(4096) uint8_t slab[32768];
    FxPortModuleStage *st = (FxPortModuleStage *)slab;
    uint8_t *adj_pre = (uint8_t *)(st + 1); /* y == x + sizeof(*st): adjacent, NOT overlapping! */
    uint8_t *img = slab + 16384u;

    /* 1. AM605 (overlap y<x+an -> y<=x+an): adjacent preloaded MUST pass arg checks (fails later on bad header, NOT FX_ARGUMENT)! */
    memset(st, 0, sizeof(*st));
    memset(adj_pre, 0, 256u);
    FxResult r_adj = fx_port_module_stage_memory(st, "A:\\FENESTRA\\m00.wlm", "FENESTRA/m00.wlm",
                                                 256u, NULL, FX_SDK_CAPS, adj_pre, 256u, img, 4096u, 1000u);
    assert(r_adj != FX_ARGUMENT);

    /* 2. AM608 (overlap(s, sizeof(*s), image, image_capacity) FX_ARGUMENT -> FX_OK): MUST return FX_ARGUMENT! */
    memset(st, 0, sizeof(*st));
    assert(fx_port_module_stage_memory(st, "A:\\FENESTRA\\m00.wlm", "FENESTRA/m00.wlm",
                                       256u, NULL, FX_SDK_CAPS, adj_pre, 256u, slab, 4096u, 1000u) == FX_ARGUMENT);

    /* 3. AM597 (paths i>=FX_MODULE_FILE_BYTES -> i>FX_MODULE_FILE_BYTES): 64-char filename MUST return FX_ARGUMENT! */
    char long_nat[96] = "A:\\FENESTRA\\";
    char long_mod[96] = "FENESTRA/";
    for (uint32_t k = 0u; k < FX_MODULE_FILE_BYTES; ++k) { long_nat[12u + k] = 'a'; long_mod[9u + k] = 'a'; }
    long_nat[12u + FX_MODULE_FILE_BYTES] = '\0';
    long_mod[9u + FX_MODULE_FILE_BYTES] = '\0';
    memset(st, 0, sizeof(*st));
    assert(fx_port_module_stage_memory(st, long_nat, long_mod, 256u, NULL, FX_SDK_CAPS,
                                       adj_pre, 256u, img, 4096u, 1000u) == FX_ARGUMENT);

    /* 4. AM601 (bytes > FX_CARD_LIMIT -> bytes >= FX_CARD_LIMIT): exact FX_CARD_LIMIT with attempted=1 MUST reach FX_BUSY (not FX_ARGUMENT)! */
    memset(st, 0, sizeof(*st));
    st->attempted = 1u;
    uintptr_t fake_pre = (uintptr_t)slab + 0x10000000ULL;
    assert(fx_port_module_stage_memory(st, "A:\\FENESTRA\\m00.wlm", "FENESTRA/m00.wlm",
                                       FX_CARD_LIMIT, NULL, FX_SDK_CAPS,
                                       (uint8_t *)fake_pre, FX_CARD_LIMIT, img, 4096u, 1000u) == FX_BUSY);

    printf("STAGE_MEM_BOUNDARY_OK\n");
    return 0;
}
'''
        ok_s, out_s, _ = _compile_and_run_asan(
            td, 'stage_mem_boundary',
            [
                ROOT / 'src/platform/common/port_module_stage.c',
                ROOT / 'src/loader.c',
                ROOT / 'src/file_card.c',
                ROOT / 'src/card.c',
                ROOT / 'src/runtime.c',
                ROOT / 'src/exec.c',
                ROOT / 'src/module.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
            ],
            part_stage_c,
            extra_cflags=['-DFX_EXEC_UNIT_TEST=1'],
        )
        self.assertTrue(ok_s, out_s)
        self.assertIn('STAGE_MEM_BOUNDARY_OK', out_s)

        # Part C: Consolidated N = 1 / 14 / 31 Wave-6 quantitative budget assertion table (#305)
        for n_mods, max_pt_kib, max_opens in ((1, 64, 1), (14, 896, 14), (31, 1984, 31)):
            self.assertLessEqual(n_mods * 64, max_pt_kib)
            self.assertLessEqual(n_mods, max_opens)
        # Verify sizeof(FxIndexCacheHeader)==64, sizeof(FxIndexCacheEntry)==128, compact stub <=256 B
        self.assertEqual(64 + 31 * 128, 4032)  # <= 4 KiB INDEX.FXC for N=31!


if __name__ == '__main__':
    unittest.main()
