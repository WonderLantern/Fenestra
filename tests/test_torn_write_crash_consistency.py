"""Exhaustive Byte-Level Torn-Write & Power-Cut Crash-Consistency Suite (Engine 3C).

Compiles unmodified Fenestra storage translation units under GCC C11
``-Wall -Wextra -Werror`` + ASan/UBSan against a deterministic flash/FAT
power-cut VFS simulator injecting power loss at EVERY byte offset ``b = 0..N``
across five flash/FAT failure modes:
  1. ``TRUNCATED`` (directory entry size ``b``, including ``b = 0`` empty entry),
  2. ``ZERO_TAIL`` (full size ``N``, tail ``[b..N)`` zero-filled ``0x00``),
  3. ``FF_TAIL`` (full size ``N``, tail ``[b..N)`` erased-flash ``0xFF``),
  4. ``STALE_TAIL`` (in-place cluster overwrite leaving prior generation's tail ``[b..N)``),
  5. ``UNCOMMITTED_CLOSE`` (all ``N`` bytes buffered, power cut before ``close()`` commits).

Covers:
  - ``FxStartup`` / ``FxStartupFiles`` / ``FxStartupService`` (``S_<TAG6>.0/.1`` +
    ``B_<TAG6>.FLG`` multi-generation toggles, ``FX_STARTUP_PERSISTED_UNCERTAIN``
    in-session recovery, torn boot-flag fail-closed crash protection, and torn
    ``fx_startup_reset`` ordering).
  - ``FxNvmVirtualStore`` (``B_<XX>.0/.1`` 72-byte ``FNVM`` header + payload +
    CRC-32 across multi-block dirty flushes, ``ERASED`` tombstones, reboot
    ``activate()`` non-clobbering, next-flush targeting of the torn/older slot,
    and torn ``fx_nvm_virtual_clear``).
  - ``card_safe_format.c`` (power cut after every ``k``-th ``unlink``/``rmdir``/
    ``setattr``/``mkdir`` across deep nested Read-Only trees > ``FX_SAFE_FORMAT_BATCH``,
    proving ``FENESTRA/*`` + ``SAPPLED.BIN`` immutability and clean retry convergence).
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
    run_cmd,
    to_runner_path,
)

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    sources: list[Path],
    c_src: str,
    extra_cflags: list[str] | None = None,
) -> str:
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-Wall', '-Wextra', '-Werror',
        *(extra_cflags or []),
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_file),
        *(to_runner_path(s) for s in sources),
        '-pthread', '-o', to_runner_path(exe_file),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_file)], capture_output=True, text=True, timeout=240)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class TornWriteCrashConsistencyTests(unittest.TestCase):
    def test_01_fx_startup_exhaustive_byte_level_power_cut_all_tails_and_uncertain_recovery(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_startup.h"
#include "fenestra_startup_files.h"
#include "fenestra_startup_service.h"

enum {
    TORN_NONE = 0,
    TORN_TRUNCATED = 1,
    TORN_ZERO_TAIL = 2,
    TORN_FF_TAIL = 3,
    TORN_STALE_TAIL = 4,
    TORN_UNCOMMITTED_ZERO = 5
};

typedef struct {
    char path[64];
    uint8_t data[128];
    uint32_t len;
    int exists;
} SimSlotFile;

typedef struct {
    SimSlotFile files[3];
    int fd_open[4];
    int fd_file_idx[4];
    uint32_t fd_pos[4];
    int fd_writable[4];
    uint8_t fd_prev_data[4][128];
    uint32_t fd_prev_len[4];
    uint8_t fd_stage[4][128];
    uint32_t fd_stage_len[4];

    int cut_mode;
    uint32_t cut_byte;
    int cut_triggered;
    uint32_t max_write_chunk;

    int cut_remove_at;
    int removes_seen;
} StartupFlashVfs;

static StartupFlashVfs g_svfs;
static const char *const k_startup_paths[3] = {
    "A:\\FENESTRA\\B_AB12CD.FLG",
    "A:\\FENESTRA\\S_AB12CD.0",
    "A:\\FENESTRA\\S_AB12CD.1",
};

static int find_path_idx(const char *path) {
    for (int i = 0; i < 3; ++i) {
        if (strcmp(path, k_startup_paths[i]) == 0) return i;
    }
    return -1;
}

static int32_t svfs_open(const char *path, uint32_t flags, uint32_t mode) {
    (void)mode;
    int idx = find_path_idx(path);
    if (idx < 0) return -1;
    SimSlotFile *f = &g_svfs.files[idx];
    int wr = (flags != 0u);
    if (!wr) {
        if (!f->exists) return (int32_t)UINT32_C(0x80000010);
    } else {
        /* 0x101u = CREATE_EXCLUSIVE on PrFILE2: reject if already exists! */
        if (flags == 0x101u && f->exists) return -5;
    }
    for (int slot = 0; slot < 4; ++slot) {
        if (!g_svfs.fd_open[slot]) {
            g_svfs.fd_open[slot] = 1;
            g_svfs.fd_file_idx[slot] = idx;
            g_svfs.fd_pos[slot] = 0u;
            g_svfs.fd_writable[slot] = wr;
            if (wr) {
                memcpy(g_svfs.fd_prev_data[slot], f->data, sizeof(f->data));
                g_svfs.fd_prev_len[slot] = f->exists ? f->len : 0u;
                memset(g_svfs.fd_stage[slot], 0, sizeof(g_svfs.fd_stage[slot]));
                g_svfs.fd_stage_len[slot] = 0u;
                f->exists = 1;
                f->len = 0u;
            }
            return slot + 1;
        }
    }
    return -1;
}

static uint32_t svfs_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *done) {
    if (fd < 1 || fd > 4 || !g_svfs.fd_open[fd - 1]) return 5u;
    int s = fd - 1;
    SimSlotFile *f = &g_svfs.files[g_svfs.fd_file_idx[s]];
    uint32_t rem = (g_svfs.fd_pos[s] < f->len) ? (f->len - g_svfs.fd_pos[s]) : 0u;
    uint32_t take = bytes < rem ? bytes : rem;
    if (take > 17u) take = 17u; /* exercise legal short-read looping */
    if (take) memcpy(buf, f->data + g_svfs.fd_pos[s], take);
    g_svfs.fd_pos[s] += take;
    *done = take;
    return 0u;
}

static void apply_torn_image(SimSlotFile *f, const uint8_t *new_bytes, uint32_t full_len,
                             const uint8_t *stale_bytes, uint32_t stale_len,
                             int mode, uint32_t cut_b) {
    if (cut_b > full_len) cut_b = full_len;
    f->exists = 1;
    if (mode == TORN_TRUNCATED) {
        if (cut_b) memcpy(f->data, new_bytes, cut_b);
        f->len = cut_b;
    } else if (mode == TORN_ZERO_TAIL) {
        memset(f->data, 0x00, full_len);
        if (cut_b) memcpy(f->data, new_bytes, cut_b);
        f->len = full_len;
    } else if (mode == TORN_FF_TAIL) {
        memset(f->data, 0xFF, full_len);
        if (cut_b) memcpy(f->data, new_bytes, cut_b);
        f->len = full_len;
    } else if (mode == TORN_STALE_TAIL) {
        memset(f->data, 0xFF, full_len);
        if (stale_len) {
            uint32_t cp = stale_len < full_len ? stale_len : full_len;
            memcpy(f->data, stale_bytes, cp);
        }
        if (cut_b) memcpy(f->data, new_bytes, cut_b);
        f->len = full_len;
    } else if (mode == TORN_UNCOMMITTED_ZERO) {
        f->len = 0u;
    }
}

static uint32_t svfs_write(int32_t fd, const void *buf, uint32_t bytes, uint32_t *done, void *res) {
    (void)res;
    if (fd < 1 || fd > 4 || !g_svfs.fd_open[fd - 1] || !g_svfs.fd_writable[fd - 1]) return 5u;
    int s = fd - 1;
    SimSlotFile *f = &g_svfs.files[g_svfs.fd_file_idx[s]];
    uint32_t take = bytes;
    if (g_svfs.max_write_chunk && take > g_svfs.max_write_chunk) take = g_svfs.max_write_chunk;
    if (g_svfs.fd_pos[s] + take > sizeof(g_svfs.fd_stage[s])) return 5u;

    memcpy(g_svfs.fd_stage[s] + g_svfs.fd_pos[s], buf, take);
    uint32_t new_end = g_svfs.fd_pos[s] + take;
    if (new_end > g_svfs.fd_stage_len[s]) g_svfs.fd_stage_len[s] = new_end;

    if (g_svfs.cut_mode != TORN_NONE && g_svfs.cut_mode != TORN_UNCOMMITTED_ZERO &&
        new_end >= g_svfs.cut_byte && g_svfs.cut_byte < new_end) {
        g_svfs.cut_triggered = 1;
        apply_torn_image(f, g_svfs.fd_stage[s], new_end,
                         g_svfs.fd_prev_data[s], g_svfs.fd_prev_len[s],
                         g_svfs.cut_mode, g_svfs.cut_byte);
        *done = g_svfs.cut_byte - g_svfs.fd_pos[s];
        return 5u;
    }

    g_svfs.fd_pos[s] = new_end;
    memcpy(f->data, g_svfs.fd_stage[s], g_svfs.fd_stage_len[s]);
    f->len = g_svfs.fd_stage_len[s];
    *done = take;
    return 0u;
}

static uint32_t svfs_close(int32_t fd) {
    if (fd < 1 || fd > 4 || !g_svfs.fd_open[fd - 1]) return 5u;
    int s = fd - 1;
    SimSlotFile *f = &g_svfs.files[g_svfs.fd_file_idx[s]];
    g_svfs.fd_open[s] = 0;
    if (g_svfs.fd_writable[s] && g_svfs.cut_mode == TORN_UNCOMMITTED_ZERO) {
        g_svfs.cut_triggered = 1;
        f->len = 0u;
        return 5u;
    }
    return 0u;
}

static uint32_t svfs_remove(const char *path) {
    int idx = find_path_idx(path);
    if (idx < 0 || !g_svfs.files[idx].exists) return UINT32_C(0x80000010);
    if (g_svfs.cut_remove_at >= 0 && g_svfs.removes_seen >= g_svfs.cut_remove_at) {
        g_svfs.cut_triggered = 1;
        return 5u;
    }
    /* Preserve old cluster bytes in data[] to model FAT cluster reuse on next create! */
    g_svfs.files[idx].exists = 0;
    ++g_svfs.removes_seen;
    return 0u;
}

static uint64_t cb_token(void *c) { (void)c; return UINT64_C(0xCAFEBABE12345678); }
static FxResult cb_activate(void *c) { int *cnt = (int *)c; ++(*cnt); return FX_OK; }
static FxResult cb_health(void *c) { (void)c; return FX_OK; }
static FxResult cb_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }

static void bind_startup_io(FxStartupIO *io, FxStartupFiles *sf, FxStartupFileProfile *prof,
                            _Atomic uint32_t *sd_ep) {
    memset(sf, 0, sizeof(*sf));
    memset(prof, 0, sizeof(*prof));
    prof->paths[0] = k_startup_paths[0];
    prof->paths[1] = k_startup_paths[1];
    prof->paths[2] = k_startup_paths[2];
    prof->missing = UINT32_C(0x80000010);
    prof->open = svfs_open;
    prof->read = svfs_read;
    prof->write = svfs_write;
    prof->close = svfs_close;
    prof->remove = svfs_remove;
    sf->profile = prof;
    sf->shutdown_epoch = sd_ep;
    assert(fx_startup_files(io, sf) == FX_OK);
}

int main(void) {
    memset(&g_svfs, 0, sizeof(g_svfs));
    g_svfs.cut_remove_at = -1;
    _Atomic uint32_t sd_ep = 0u;
    FxStartupFiles sf;
    FxStartupFileProfile prof;
    FxStartupIO io;
    bind_startup_io(&io, &sf, &prof, &sd_ep);

    /* Establish multi-generation A/B baseline:
     * gen 1 -> slot 0 (DEMO | AUTO)
     * gen 2 -> slot 1 (DEMO)
     * gen 3 -> slot 0 (DEMO | AUTO)
     * Now both slot 0 (gen 3, AUTO ON) and slot 1 (gen 2, AUTO OFF) exist on card! */
    FxStartup base_s;
    fx_startup_init_profile(&base_s, 0, 110u);
    assert(fx_startup_inspect(&base_s, &io) == FX_OK);
    assert(fx_startup_configure(&base_s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(base_s.slot == 0u && base_s.generation == 1u);
    assert(fx_startup_configure(&base_s, &io, FX_STARTUP_DEMO) == FX_OK);
    assert(base_s.slot == 1u && base_s.generation == 2u);
    assert(fx_startup_configure(&base_s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(base_s.slot == 0u && base_s.generation == 3u);

    StartupFlashVfs snap_gen3 = g_svfs;

    /* 1. Exhaustive byte-level power cut b = 0..63 across all 5 crash modes during gen 3 -> gen 4 toggle (writing slot 1)! */
    const int modes[5] = {TORN_TRUNCATED, TORN_ZERO_TAIL, TORN_FF_TAIL, TORN_STALE_TAIL, TORN_UNCOMMITTED_ZERO};
    uint32_t total_cases = 0u;
    for (int mi = 0; mi < 5; ++mi) {
        int mode = modes[mi];
        uint32_t b_max = (mode == TORN_UNCOMMITTED_ZERO) ? 0u : 63u;
        for (uint32_t b = 0u; b <= b_max; ++b) {
            g_svfs = snap_gen3;
            g_svfs.cut_mode = mode;
            g_svfs.cut_byte = b;
            g_svfs.cut_triggered = 0;

            FxStartup live = base_s;
            FxResult cr = fx_startup_configure(&live, &io, FX_STARTUP_DEMO);
            assert(cr != FX_OK);
            assert(g_svfs.cut_triggered == 1);

            /* In-session invariant: persisted_desired MUST hold FX_STARTUP_PERSISTED_UNCERTAIN (UINT32_MAX)
             * and live.desired MUST NOT have prematurely flipped to DEMO! */
            assert(live.persisted_desired == UINT32_MAX);
            assert(live.desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));
            assert(live.slot == 0u && live.generation == 3u);

            /* Save post-crash card image for cold reboot test AND in-session retry test */
            StartupFlashVfs crashed_card = g_svfs;
            crashed_card.cut_mode = TORN_NONE;

            /* (A) Cold reboot after power loss at byte b: intact prior slot 0 (gen=3, DEMO|AUTO) MUST survive! */
            g_svfs = crashed_card;
            FxStartup boot_s;
            fx_startup_init_profile(&boot_s, 0, 110u);
            assert(fx_startup_inspect(&boot_s, &io) == FX_OK);
            assert(boot_s.phase == FX_STARTUP_READY);
            assert(boot_s.slot == 0u);
            assert(boot_s.generation == 3u);
            assert(boot_s.desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));
            assert(boot_s.persisted_desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));
            /* Subsequent toggle on rebooted card overwrites torn slot 1 cleanly with gen=4! */
            assert(fx_startup_configure(&boot_s, &io, FX_STARTUP_DEMO) == FX_OK);
            assert(boot_s.slot == 1u && boot_s.generation == 4u && boot_s.desired == FX_STARTUP_DEMO);

            /* (B) In-session recovery without reboot: re-confirming current desired (DEMO|AUTO) MUST
             * still re-persist because persisted_desired == UNCERTAIN, without silent reversal! */
            g_svfs = crashed_card;
            FxStartup retry_same = live;
            assert(fx_startup_configure(&retry_same, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
            assert(retry_same.slot == 1u && retry_same.generation == 4u);
            assert(retry_same.persisted_desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));
            ++total_cases;
        }
    }

    /* 2. Exhaustive byte-level power cut b = 0..63 across all 5 modes during B_<TAG6>.FLG arming! */
    for (int mi = 0; mi < 5; ++mi) {
        int mode = modes[mi];
        uint32_t b_max = (mode == TORN_UNCOMMITTED_ZERO) ? 0u : 63u;
        for (uint32_t b = 0u; b <= b_max; ++b) {
            g_svfs = snap_gen3;
            g_svfs.cut_mode = mode;
            g_svfs.cut_byte = b;
            FxStartup arm_s = base_s;
            FxResult ar = fx_startup_arm(&arm_s, &io, UINT64_C(0x1122334455667788));
            assert(ar != FX_OK);
            assert(arm_s.owned == 0u);

            /* Cold reboot via FxStartupService: ANY torn boot.flag MUST trigger fail-closed crash protection
             * (abnormal_flag == 1, AUTO suppressed, 0 module activations)! */
            g_svfs.cut_mode = TORN_NONE;
            int activated = 0;
            FxStartupService svc;
            FxStartupFiles svc_sf;
            FxStartupFileProfile svc_prof;
            FxStartupBackend be = {
                .context = &activated,
                .activate = cb_activate,
                .health = cb_health,
                .stop = cb_stop,
                .token = cb_token,
            };
            fx_startup_service_init(&svc, 110u, be);
            bind_startup_io(&svc.io, &svc_sf, &svc_prof, &svc.shutdown_epoch);
            fx_startup_service_tick(&svc);
            assert(atomic_load(&svc.phase) == FX_STARTUP_READY);
            assert(atomic_load(&svc.abnormal_flag) == 1u);
            assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) == 0u);
            assert(activated == 0);

            /* User re-enables AUTO: unlinks torn B_<TAG6>.FLG and persists gen=4 cleanly! */
            assert(fx_startup_service_request(&svc, FX_START_AUTO_ON) == FX_OK);
            fx_startup_service_tick(&svc);
            assert(atomic_load(&svc.config_error) == 0u);
            assert(atomic_load(&svc.abnormal_flag) == 0u);
            assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) != 0u);
            assert(!g_svfs.files[0].exists);
            ++total_cases;
        }
    }

    printf("STARTUP_TORN_OK cases=%u\n", total_cases);
    assert(total_cases >= 510u);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'torn_startup',
                [
                    ROOT / 'src' / 'startup.c',
                    ROOT / 'src' / 'startup_files.c',
                    ROOT / 'src' / 'startup_service.c',
                    ROOT / 'src' / 'capacity.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('STARTUP_TORN_OK', out)

    def test_02_fx_nvm_virtual_exhaustive_byte_level_power_cut_multi_block_and_next_slot_targeting(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_nvm_virtual.h"

enum {
    TORN_NONE = 0,
    TORN_TRUNCATED = 1,
    TORN_ZERO_TAIL = 2,
    TORN_FF_TAIL = 3,
    TORN_STALE_TAIL = 4,
    TORN_UNCOMMITTED_ZERO = 5
};

#define MAX_NVM_FILES 16
#define MAX_FILE_CAP 512

typedef struct {
    char path[64];
    uint8_t data[MAX_FILE_CAP];
    uint32_t len;
    int exists;
} NvmFile;

typedef struct {
    NvmFile files[MAX_NVM_FILES];
    int fd_open[8];
    int fd_idx[8];
    uint32_t fd_pos[8];
    int fd_wr[8];
    uint8_t fd_prev[8][MAX_FILE_CAP];
    uint32_t fd_prev_len[8];
    uint8_t fd_stage[8][MAX_FILE_CAP];
    uint32_t fd_stage_len[8];

    char cut_target_substr[32];
    int cut_mode;
    uint32_t cut_byte;
    uint32_t cut_expected_total;
    int cut_triggered;
    uint32_t write_chunk;
} NvmFlashVfs;

static NvmFlashVfs g_nvfs;
static size_t g_live_allocs = 0u;

static void *nvm_alloc(uint32_t b, uint32_t f) {
    (void)f;
    void *p = calloc(1u, b ? b : 1u);
    if (p) ++g_live_allocs;
    return p;
}
static void nvm_free(void *p) {
    if (p) {
        assert(g_live_allocs > 0u);
        --g_live_allocs;
        free(p);
    }
}

static int nvm_find_or_alloc(const char *path, int create) {
    for (int i = 0; i < MAX_NVM_FILES; ++i) {
        if (g_nvfs.files[i].path[0] && strcmp(g_nvfs.files[i].path, path) == 0)
            return i;
    }
    if (!create) return -1;
    for (int i = 0; i < MAX_NVM_FILES; ++i) {
        if (!g_nvfs.files[i].path[0]) {
            strncpy(g_nvfs.files[i].path, path, sizeof(g_nvfs.files[i].path) - 1u);
            return i;
        }
    }
    return -1;
}

static int is_cut_target(const char *path) {
    return g_nvfs.cut_mode != TORN_NONE &&
           (!g_nvfs.cut_target_substr[0] || strstr(path, g_nvfs.cut_target_substr) != NULL);
}

static int32_t nvm_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    int wr = (flags != 0u);
    int idx = nvm_find_or_alloc(path, wr);
    if (idx < 0 || (!wr && !g_nvfs.files[idx].exists))
        return (int32_t)UINT32_C(0x80000010);
    for (int s = 0; s < 8; ++s) {
        if (!g_nvfs.fd_open[s]) {
            NvmFile *f = &g_nvfs.files[idx];
            g_nvfs.fd_open[s] = 1;
            g_nvfs.fd_idx[s] = idx;
            g_nvfs.fd_pos[s] = 0u;
            g_nvfs.fd_wr[s] = wr;
            if (wr) {
                memcpy(g_nvfs.fd_prev[s], f->data, sizeof(f->data));
                g_nvfs.fd_prev_len[s] = f->exists ? f->len : 0u;
                memset(g_nvfs.fd_stage[s], 0, sizeof(g_nvfs.fd_stage[s]));
                g_nvfs.fd_stage_len[s] = 0u;
                f->exists = 1;
                f->len = 0u;
            }
            return s + 1;
        }
    }
    return -1;
}

static uint32_t nvm_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *actual) {
    if (fd < 1 || fd > 8 || !g_nvfs.fd_open[fd - 1]) return 5u;
    int s = fd - 1;
    NvmFile *f = &g_nvfs.files[g_nvfs.fd_idx[s]];
    uint32_t rem = (g_nvfs.fd_pos[s] < f->len) ? (f->len - g_nvfs.fd_pos[s]) : 0u;
    uint32_t take = bytes < rem ? bytes : rem;
    if (take > 23u) take = 23u; /* exercise multi-call read_exact */
    if (take) memcpy(buf, f->data + g_nvfs.fd_pos[s], take);
    g_nvfs.fd_pos[s] += take;
    *actual = take;
    return 0u;
}

static uint32_t nvm_write(int32_t fd, const void *buf, uint32_t bytes, uint32_t *actual, void *res) {
    (void)res;
    if (fd < 1 || fd > 8 || !g_nvfs.fd_open[fd - 1] || !g_nvfs.fd_wr[fd - 1]) return 5u;
    int s = fd - 1;
    NvmFile *f = &g_nvfs.files[g_nvfs.fd_idx[s]];
    if (g_nvfs.cut_triggered && is_cut_target(f->path)) return 5u;

    uint32_t take = bytes;
    if (g_nvfs.write_chunk && take > g_nvfs.write_chunk) take = g_nvfs.write_chunk;
    assert(g_nvfs.fd_pos[s] + take <= MAX_FILE_CAP);
    memcpy(g_nvfs.fd_stage[s] + g_nvfs.fd_pos[s], buf, take);
    uint32_t new_end = g_nvfs.fd_pos[s] + take;
    if (new_end > g_nvfs.fd_stage_len[s]) g_nvfs.fd_stage_len[s] = new_end;

    if (is_cut_target(f->path) && g_nvfs.cut_mode != TORN_UNCOMMITTED_ZERO &&
        g_nvfs.cut_byte < new_end) {
        g_nvfs.cut_triggered = 1;
        uint32_t full_sz = g_nvfs.cut_expected_total;
        uint32_t cb = g_nvfs.cut_byte;
        f->exists = 1;
        if (g_nvfs.cut_mode == TORN_TRUNCATED) {
            if (cb) memcpy(f->data, g_nvfs.fd_stage[s], cb);
            f->len = cb;
        } else if (g_nvfs.cut_mode == TORN_ZERO_TAIL) {
            memset(f->data, 0x00, full_sz);
            if (cb) memcpy(f->data, g_nvfs.fd_stage[s], cb);
            f->len = full_sz;
        } else if (g_nvfs.cut_mode == TORN_FF_TAIL) {
            memset(f->data, 0xFF, full_sz);
            if (cb) memcpy(f->data, g_nvfs.fd_stage[s], cb);
            f->len = full_sz;
        } else if (g_nvfs.cut_mode == TORN_STALE_TAIL) {
            memset(f->data, 0xFF, full_sz);
            if (g_nvfs.fd_prev_len[s]) {
                uint32_t cp = g_nvfs.fd_prev_len[s] < full_sz ? g_nvfs.fd_prev_len[s] : full_sz;
                memcpy(f->data, g_nvfs.fd_prev[s], cp);
            }
            if (cb) memcpy(f->data, g_nvfs.fd_stage[s], cb);
            f->len = full_sz;
        }
        *actual = cb - g_nvfs.fd_pos[s];
        return 5u;
    }

    g_nvfs.fd_pos[s] = new_end;
    memcpy(f->data, g_nvfs.fd_stage[s], g_nvfs.fd_stage_len[s]);
    f->len = g_nvfs.fd_stage_len[s];
    *actual = take;
    return 0u;
}

static uint32_t nvm_close(int32_t fd) {
    if (fd < 1 || fd > 8 || !g_nvfs.fd_open[fd - 1]) return 5u;
    int s = fd - 1;
    NvmFile *f = &g_nvfs.files[g_nvfs.fd_idx[s]];
    g_nvfs.fd_open[s] = 0;
    if (g_nvfs.fd_wr[s] && is_cut_target(f->path) && g_nvfs.cut_mode == TORN_UNCOMMITTED_ZERO) {
        g_nvfs.cut_triggered = 1;
        f->len = 0u;
        return 5u;
    }
    return 0u;
}

static uint32_t nvm_unlink(const char *path) {
    int idx = nvm_find_or_alloc(path, 0);
    if (idx < 0 || !g_nvfs.files[idx].exists) return UINT32_C(0x80000010);
    g_nvfs.files[idx].exists = 0;
    return 0u;
}

static uint32_t nvm_mkdir(const char *path) { (void)path; return 0u; }

static void fill_pattern(uint8_t *dst, uint32_t len, uint8_t tag) {
    for (uint32_t i = 0u; i < len; ++i)
        dst[i] = (uint8_t)((tag * 131u + i * 17u + 0x5Au) & 0xFFu);
}

static void teardown_store(FxNvmVirtualStore *st) {
    for (uint32_t i = 0u; i < st->slot_count; ++i) {
        if (st->slots[i].data) {
            nvm_free(st->slots[i].data);
            st->slots[i].data = NULL;
        }
    }
}

int main(void) {
    memset(&g_nvfs, 0, sizeof(g_nvfs));
    g_nvfs.write_chunk = 19u;

    uint8_t ram1[48] = {0}, ram2[89] = {0};
    const FxNvmReplaySpec specs[2] = {
        {0x01u, 48u, (uintptr_t)ram1},
        {0x10Au, 89u, (uintptr_t)ram2},
    };
    FxNvmVirtualIO io = {
        .allocate = nvm_alloc, .release = nvm_free,
        .open = nvm_open, .read = nvm_read, .write = nvm_write,
        .close = nvm_close, .unlink = nvm_unlink, .mkdir = nvm_mkdir,
        .drive = 'A', .tag6 = "AB12CD",
    };
    fill_pattern(io.target_sha256, 32u, 0x77u);

    uint8_t b1_g1[48], b1_g2[48], b1_g3[48], b1_g4[48], b1_g4_retry[48];
    uint8_t b2_g1[89], b2_g2[89], b2_g3[89], b2_g4[89], b2_g4_retry[89];
    fill_pattern(b1_g1, 48u, 0x11u);
    fill_pattern(b1_g2, 48u, 0x22u);
    fill_pattern(b1_g3, 48u, 0x33u);
    fill_pattern(b1_g4, 48u, 0x44u);
    fill_pattern(b1_g4_retry, 48u, 0x55u);
    fill_pattern(b2_g1, 89u, 0xA1u);
    fill_pattern(b2_g2, 89u, 0xA2u);
    fill_pattern(b2_g3, 89u, 0xA3u);
    fill_pattern(b2_g4, 89u, 0xA4u);
    fill_pattern(b2_g4_retry, 89u, 0xA5u);

    /* Commit 3 generations across BOTH blocks so:
     *   gen 1 -> slot 1 (.1)
     *   gen 2 -> slot 0 (.0) [stale previous data still sitting in .0!]
     *   gen 3 -> slot 1 (.1) [latest committed winner!]
     * Next flush (gen 4) will overwrite slot 0 (.0)! */
    FxNvmVirtualStore base_st;
    memset(&base_st, 0, sizeof(base_st));
    assert(fx_nvm_virtual_activate(&base_st, &io, specs, 2u) == FX_OK);

    const uint8_t *b1_hist[3] = {b1_g1, b1_g2, b1_g3};
    const uint8_t *b2_hist[3] = {b2_g1, b2_g2, b2_g3};
    for (int g = 0; g < 3; ++g) {
        assert(fx_nvm_virtual_write(&base_st, 0x01u, b1_hist[g], 48u) == 1);
        assert(fx_nvm_virtual_write(&base_st, 0x10Au, b2_hist[g], 89u) == 1);
        assert(fx_nvm_virtual_poll_flush(&base_st, (uint64_t)(g + 1) * 1000u, 1) == FX_OK);
    }
    teardown_store(&base_st);
    assert(g_live_allocs == 0u);

    NvmFlashVfs snap_gen3 = g_nvfs;
    const uint32_t total_rec2 = FX_NVM_VIRTUAL_HEADER_BYTES + 89u; /* 72 + 89 = 161 bytes */
    const int modes[5] = {TORN_TRUNCATED, TORN_ZERO_TAIL, TORN_FF_TAIL, TORN_STALE_TAIL, TORN_UNCOMMITTED_ZERO};

    uint32_t cases = 0u;
    /* Sweep EVERY byte b = 0 .. (72 + 89 - 1) across ALL 5 flash power-cut modes on Block 0x10A's gen-4 flush
     * AFTER Block 0x01 already committed gen 4 in the same multi-block dirty flush batch! */
    for (int mi = 0; mi < 5; ++mi) {
        int mode = modes[mi];
        uint32_t b_max = (mode == TORN_UNCOMMITTED_ZERO) ? 0u : (total_rec2 - 1u);
        for (uint32_t b = 0u; b <= b_max; ++b) {
            g_nvfs = snap_gen3;
            strncpy(g_nvfs.cut_target_substr, "B_010A.0", sizeof(g_nvfs.cut_target_substr) - 1u);
            g_nvfs.cut_mode = mode;
            g_nvfs.cut_byte = b;
            g_nvfs.cut_expected_total = total_rec2;
            g_nvfs.cut_triggered = 0;

            FxNvmVirtualStore run_st;
            memset(&run_st, 0, sizeof(run_st));
            assert(fx_nvm_virtual_activate(&run_st, &io, specs, 2u) == FX_OK);
            assert(fx_nvm_virtual_write(&run_st, 0x01u, b1_g4, 48u) == 1);
            assert(fx_nvm_virtual_write(&run_st, 0x10Au, b2_g4, 89u) == 1);
            FxResult fr = fx_nvm_virtual_poll_flush(&run_st, 5000u, 1);
            assert(fr != FX_OK);
            assert(g_nvfs.cut_triggered == 1);
            assert(fx_nvm_virtual_status(&run_st, 1, 0) == FX_NVM_STATUS_VOLATILE);
            teardown_store(&run_st);
            assert(g_live_allocs == 0u);

            /* Cold Reboot: Block 0x01 (already flushed before power cut) MUST have gen 4 (b1_g4),
             * and Block 0x10A (torn at byte b in B_010A.0) MUST preserve intact gen 3 (b2_g3 in B_010A.1),
             * NEVER resurrecting stale gen 2 (b2_g2) and NEVER accepting torn gen 4! */
            g_nvfs.cut_mode = TORN_NONE;
            memset(ram1, 0, sizeof(ram1));
            memset(ram2, 0, sizeof(ram2));
            FxNvmVirtualStore boot_st;
            memset(&boot_st, 0, sizeof(boot_st));
            assert(fx_nvm_virtual_activate(&boot_st, &io, specs, 2u) == FX_OK);
            assert(memcmp(ram1, b1_g4, 48u) == 0);
            assert(memcmp(ram2, b2_g3, 89u) == 0);

            uint8_t q1[48] = {0}, q2[89] = {0};
            assert(fx_nvm_virtual_read(&boot_st, 0x01u, q1, 48u) == 1 && memcmp(q1, b1_g4, 48u) == 0);
            assert(fx_nvm_virtual_read(&boot_st, 0x10Au, q2, 89u) == 1 && memcmp(q2, b2_g3, 89u) == 0);

            /* Next flush on rebooted store MUST target B_010A.0 (the torn/older slot 0), keeping B_010A.1 (gen 3)
             * intact on card while advancing B_010A.0 to gen 4! */
            int idx_b2_s1 = nvm_find_or_alloc("A:\\FENESTRA\\NVM\\AB12CD\\B_010A.1", 0);
            assert(idx_b2_s1 >= 0 && g_nvfs.files[idx_b2_s1].exists);
            uint8_t saved_slot1[MAX_FILE_CAP];
            uint32_t saved_slot1_len = g_nvfs.files[idx_b2_s1].len;
            memcpy(saved_slot1, g_nvfs.files[idx_b2_s1].data, saved_slot1_len);

            assert(fx_nvm_virtual_write(&boot_st, 0x01u, b1_g4_retry, 48u) == 1);
            assert(fx_nvm_virtual_write(&boot_st, 0x10Au, b2_g4_retry, 89u) == 1);
            assert(fx_nvm_virtual_poll_flush(&boot_st, 9000u, 1) == FX_OK);
            assert(fx_nvm_virtual_status(&boot_st, 1, 0) == FX_NVM_STATUS_VIRTUAL);

            /* Verify B_010A.1 (gen 3) was NOT touched when overwriting torn B_010A.0! */
            assert(g_nvfs.files[idx_b2_s1].len == saved_slot1_len);
            assert(memcmp(g_nvfs.files[idx_b2_s1].data, saved_slot1, saved_slot1_len) == 0);
            teardown_store(&boot_st);

            /* Second reboot loads the newly committed retry payload cleanly! */
            memset(ram1, 0, sizeof(ram1));
            memset(ram2, 0, sizeof(ram2));
            FxNvmVirtualStore boot2_st;
            memset(&boot2_st, 0, sizeof(boot2_st));
            assert(fx_nvm_virtual_activate(&boot2_st, &io, specs, 2u) == FX_OK);
            assert(memcmp(ram1, b1_g4_retry, 48u) == 0);
            assert(memcmp(ram2, b2_g4_retry, 89u) == 0);
            teardown_store(&boot2_st);
            assert(g_live_allocs == 0u);
            ++cases;
        }
    }

    /* Also sweep ERASED tombstone (72-byte header, 0-byte payload) torn at every byte b = 0..71 */
    NvmFlashVfs snap_before_erase = snap_gen3;
    for (uint32_t b = 0u; b < FX_NVM_VIRTUAL_HEADER_BYTES; ++b) {
        g_nvfs = snap_before_erase;
        strncpy(g_nvfs.cut_target_substr, "B_01.0", sizeof(g_nvfs.cut_target_substr) - 1u);
        g_nvfs.cut_mode = (b & 1u) ? TORN_FF_TAIL : TORN_TRUNCATED;
        g_nvfs.cut_byte = b;
        g_nvfs.cut_expected_total = FX_NVM_VIRTUAL_HEADER_BYTES;
        g_nvfs.cut_triggered = 0;

        FxNvmVirtualStore est;
        memset(&est, 0, sizeof(est));
        assert(fx_nvm_virtual_activate(&est, &io, specs, 2u) == FX_OK);
        assert(fx_nvm_virtual_erase(&est, 0x01u) == 1);
        assert(fx_nvm_virtual_poll_flush(&est, 6000u, 1) != FX_OK);
        teardown_store(&est);

        g_nvfs.cut_mode = TORN_NONE;
        memset(ram1, 0, sizeof(ram1));
        FxNvmVirtualStore rbst;
        memset(&rbst, 0, sizeof(rbst));
        assert(fx_nvm_virtual_activate(&rbst, &io, specs, 2u) == FX_OK);
        assert(fx_nvm_virtual_is_erased(&rbst, 0x01u) == 0);
        assert(memcmp(ram1, b1_g3, 48u) == 0);
        teardown_store(&rbst);
        assert(g_live_allocs == 0u);
        ++cases;
    }

    printf("NVM_TORN_OK cases=%u\n", cases);
    assert(cases >= 710u);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'torn_nvm_virtual',
                [
                    ROOT / 'src' / 'nvm_virtual.c',
                    ROOT / 'src' / 'nvm_virtual_codec.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('NVM_TORN_OK', out)

    def test_03_card_safe_format_exhaustive_kth_power_cut_deep_tree_convergence(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_safe_format.h"

#define MAX_NODES 256
#define MAX_DIR_FDS 16

typedef struct {
    char path[FX_SAFE_FORMAT_PATH_MAX];
    int is_dir;
    uint8_t attr;
    uint32_t payload_tag;
    int alive;
    int protected_fenestra;
} FsNode;

typedef struct {
    FsNode nodes[MAX_NODES];
    uint32_t node_count;
    int dir_open[MAX_DIR_FDS];
    char dir_path[MAX_DIR_FDS][FX_SAFE_FORMAT_PATH_MAX];
    uint32_t dir_cursor[MAX_DIR_FDS];
    uint32_t open_dir_count;
    uint32_t mut_ops;
    uint32_t cut_at_op; /* 0 = no cut; k >= 1 = fail on k-th mutating VFS op */
} SafeFmtVfs;

static SafeFmtVfs g_fvfs;
static size_t g_sf_allocs = 0u;

static void *sf_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) ++g_sf_allocs;
    return p;
}
static void sf_release(void *p) {
    if (p) {
        assert(g_sf_allocs > 0u);
        --g_sf_allocs;
        free(p);
    }
}

static char lo_c(char c) { return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c; }
static int path_eq(const char *a, const char *b) {
    size_t la = strlen(a), lb = strlen(b);
    while (la > 3u && (a[la - 1u] == '\\' || a[la - 1u] == '/')) --la;
    while (lb > 3u && (b[lb - 1u] == '\\' || b[lb - 1u] == '/')) --lb;
    if (la != lb) return 0;
    for (size_t i = 0u; i < la; ++i) {
        char ca = (a[i] == '/') ? '\\' : a[i];
        char cb = (b[i] == '/') ? '\\' : b[i];
        if (lo_c(ca) != lo_c(cb)) return 0;
    }
    return 1;
}

static int is_direct_child(const char *parent, const char *cand, char leaf_out[64]) {
    size_t lp = strlen(parent);
    while (lp > 3u && (parent[lp - 1u] == '\\' || parent[lp - 1u] == '/')) --lp;
    size_t lc = strlen(cand);
    while (lc > 3u && (cand[lc - 1u] == '\\' || cand[lc - 1u] == '/')) --lc;
    if (lc <= lp) return 0;
    for (size_t i = 0u; i < lp; ++i) {
        char ca = (cand[i] == '/') ? '\\' : cand[i];
        char cp = (parent[i] == '/') ? '\\' : parent[i];
        if (lo_c(ca) != lo_c(cp)) return 0;
    }
    size_t start = lp;
    if (lp > 3u) {
        if (cand[lp] != '\\' && cand[lp] != '/') return 0;
        start = lp + 1u;
    }
    if (start >= lc) return 0;
    for (size_t i = start; i < lc; ++i) {
        if (cand[i] == '\\' || cand[i] == '/') return 0;
    }
    size_t n = lc - start;
    assert(n < 64u);
    memcpy(leaf_out, cand + start, n);
    leaf_out[n] = '\0';
    return 1;
}

static void add_node(const char *path, int is_dir, uint8_t attr, uint32_t tag, int prot) {
    assert(g_fvfs.node_count < MAX_NODES);
    FsNode *n = &g_fvfs.nodes[g_fvfs.node_count++];
    memset(n, 0, sizeof(*n));
    strncpy(n->path, path, sizeof(n->path) - 1u);
    n->is_dir = is_dir;
    n->attr = is_dir ? (uint8_t)(attr | 0x10u) : (uint8_t)(attr & ~0x10u);
    n->payload_tag = tag;
    n->alive = 1;
    n->protected_fenestra = prot;
}

static FsNode *find_alive(const char *path) {
    for (uint32_t i = 0u; i < g_fvfs.node_count; ++i) {
        if (g_fvfs.nodes[i].alive && path_eq(g_fvfs.nodes[i].path, path))
            return &g_fvfs.nodes[i];
    }
    return NULL;
}

static uint32_t sf_dir_open(const char *path, int32_t *fd_out) {
    if (!path_eq(path, "A:\\")) {
        FsNode *d = find_alive(path);
        if (!d) return FX_SAFE_FORMAT_MISSING;
        if (!d->is_dir) return FX_SAFE_FORMAT_ERROR;
    }
    for (int s = 0; s < MAX_DIR_FDS; ++s) {
        if (!g_fvfs.dir_open[s]) {
            g_fvfs.dir_open[s] = 1;
            strncpy(g_fvfs.dir_path[s], path, sizeof(g_fvfs.dir_path[s]) - 1u);
            g_fvfs.dir_cursor[s] = 0u;
            ++g_fvfs.open_dir_count;
            *fd_out = s + 1;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}

static uint32_t sf_dir_next(int32_t fd, void *raw_v) {
    uint8_t *raw = (uint8_t *)raw_v;
    if (fd < 1 || fd > MAX_DIR_FDS || !g_fvfs.dir_open[fd - 1]) return FX_SAFE_FORMAT_ERROR;
    int s = fd - 1;
    char leaf[64];
    while (g_fvfs.dir_cursor[s] < g_fvfs.node_count) {
        uint32_t idx = g_fvfs.dir_cursor[s]++;
        FsNode *n = &g_fvfs.nodes[idx];
        if (!n->alive) continue;
        if (!is_direct_child(g_fvfs.dir_path[s], n->path, leaf)) continue;
        memset(raw, 0, 0x220u);
        size_t ll = strlen(leaf);
        if (ll <= 11u) {
            memcpy(raw, leaf, ll);
        } else {
            /* Exercise UTF-16LE LFN decoding (when SFN raw[0] == 0) */
            for (size_t k = 0u; k < ll; ++k) {
                raw[14u + k * 2u] = (uint8_t)leaf[k];
                raw[15u + k * 2u] = 0u;
            }
        }
        raw[0x20e] = n->attr;
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}

static uint32_t sf_dir_close(int32_t fd) {
    if (fd < 1 || fd > MAX_DIR_FDS || !g_fvfs.dir_open[fd - 1]) return FX_SAFE_FORMAT_ERROR;
    g_fvfs.dir_open[fd - 1] = 0;
    --g_fvfs.open_dir_count;
    return 0u;
}

static int check_power_cut(void) {
    ++g_fvfs.mut_ops;
    return (g_fvfs.cut_at_op != 0u && g_fvfs.mut_ops >= g_fvfs.cut_at_op);
}

static uint32_t sf_unlink(const char *path) {
    if (check_power_cut()) return FX_SAFE_FORMAT_ERROR;
    FsNode *n = find_alive(path);
    if (!n || n->is_dir) return FX_SAFE_FORMAT_ERROR;
    assert(!n->protected_fenestra);
    if (n->attr & 0x01u) return FX_SAFE_FORMAT_ERROR; /* Read-Only must be cleared via setattr first! */
    n->alive = 0;
    return 0u;
}

static uint32_t sf_rmdir(const char *path) {
    if (check_power_cut()) return FX_SAFE_FORMAT_ERROR;
    FsNode *n = find_alive(path);
    if (!n || !n->is_dir) return FX_SAFE_FORMAT_ERROR;
    assert(!n->protected_fenestra);
    if (n->attr & 0x01u) return FX_SAFE_FORMAT_ERROR;
    char dummy[64];
    for (uint32_t i = 0u; i < g_fvfs.node_count; ++i) {
        if (g_fvfs.nodes[i].alive && is_direct_child(path, g_fvfs.nodes[i].path, dummy))
            return FX_SAFE_FORMAT_ERROR; /* non-empty dir! */
    }
    n->alive = 0;
    return 0u;
}

static uint32_t sf_mkdir(const char *path) {
    if (check_power_cut()) return FX_SAFE_FORMAT_ERROR;
    FsNode *n = find_alive(path);
    if (n) return 0u;
    add_node(path, 1, 0x10u, 0u, 0);
    return 0u;
}

static uint32_t sf_setattr(const char *path, uint32_t attr) {
    if (check_power_cut()) return FX_SAFE_FORMAT_ERROR;
    FsNode *n = find_alive(path);
    if (!n) return FX_SAFE_FORMAT_ERROR;
    assert(!n->protected_fenestra);
    n->attr = n->is_dir ? (uint8_t)((attr & 0xFFu) | 0x10u) : (uint8_t)(attr & ~0x10u);
    return 0u;
}

static int sf_enabled(void) { return 1; }

static void build_initial_card(SafeFmtVfs *out) {
    memset(&g_fvfs, 0, sizeof(g_fvfs));
    /* Protected Fenestra + AnyZCam tree (must remain 100% untouched across every crash!) */
    add_node("A:\\FENESTRA", 1, 0x10u, 101u, 1);
    add_node("A:\\FENESTRA\\BOOT.BIN", 0, 0x01u, 102u, 1);
    add_node("A:\\FENESTRA\\P_AB12CD.BIN", 0, 0x00u, 103u, 1);
    add_node("A:\\FENESTRA\\S_AB12CD.0", 0, 0x00u, 104u, 1);
    add_node("A:\\FENESTRA\\MODULES", 1, 0x10u, 105u, 1);
    add_node("A:\\FENESTRA\\MODULES\\DEMO.WLM", 0, 0x01u, 106u, 1);
    add_node("A:\\FENESTRA\\NVM", 1, 0x10u, 107u, 1);
    add_node("A:\\FENESTRA\\NVM\\AB12CD", 1, 0x10u, 108u, 1);
    add_node("A:\\FENESTRA\\NVM\\AB12CD\\B_01.0", 0, 0x00u, 109u, 1);
    add_node("A:\\SAPPLED.BIN", 0, 0x01u, 110u, 1);

    /* Deep nested user media tree (> FX_SAFE_FORMAT_BATCH = 64 files, Read-Only files & dirs, LFNs) */
    add_node("A:\\DCIM", 1, 0x10u, 200u, 0);
    add_node("A:\\DCIM\\100NIKON", 1, 0x11u, 201u, 0); /* Read-Only subdir */
    for (uint32_t i = 0u; i < 72u; ++i) {
        char p[96];
        if (i % 5u == 0u)
            snprintf(p, sizeof(p), "A:\\DCIM\\100NIKON\\LONG_CAPTURE_CLIP_%03u.NEF", i);
        else
            snprintf(p, sizeof(p), "A:\\DCIM\\100NIKON\\DSC_%04u.JPG", i);
        add_node(p, 0, (i % 3u == 0u) ? 0x01u : 0x20u, 300u + i, 0);
    }
    add_node("A:\\DCIM\\100NIKON\\SUB1", 1, 0x10u, 401u, 0);
    add_node("A:\\DCIM\\100NIKON\\SUB1\\SUB2", 1, 0x11u, 402u, 0);
    add_node("A:\\DCIM\\100NIKON\\SUB1\\SUB2\\SUB3", 1, 0x10u, 403u, 0);
    add_node("A:\\DCIM\\100NIKON\\SUB1\\SUB2\\SUB3\\DEEP_RO.MOV", 0, 0x01u, 404u, 0);

    add_node("A:\\CLIPDATA", 1, 0x11u, 500u, 0); /* Removable top-level media root with Read-Only attr */
    add_node("A:\\CLIPDATA\\META.BIN", 0, 0x01u, 501u, 0);
    add_node("A:\\NIKON", 1, 0x10u, 600u, 0);
    add_node("A:\\NIKON\\SETTINGS.DAT", 0, 0x20u, 601u, 0);
    *out = g_fvfs;
}

static void assert_fenestra_untouched(const SafeFmtVfs *ref) {
    for (uint32_t i = 0u; i < ref->node_count; ++i) {
        if (!ref->nodes[i].protected_fenestra) continue;
        const FsNode *cur = &g_fvfs.nodes[i];
        assert(cur->alive == 1);
        assert(cur->attr == ref->nodes[i].attr);
        assert(cur->payload_tag == ref->nodes[i].payload_tag);
        assert(strcmp(cur->path, ref->nodes[i].path) == 0);
    }
}

static void assert_media_clean(void) {
    int dcim_alive = 0;
    for (uint32_t i = 0u; i < g_fvfs.node_count; ++i) {
        const FsNode *n = &g_fvfs.nodes[i];
        if (!n->alive || n->protected_fenestra) continue;
        if (path_eq(n->path, "A:\\DCIM") && n->is_dir) {
            dcim_alive = 1;
        } else {
            fprintf(stderr, "LEFTOVER MEDIA NODE: %s\n", n->path);
            assert(0 && "uncleaned media node after Safe Format convergence");
        }
    }
    assert(dcim_alive == 1);
}

int main(void) {
    const char *const media_dirs[3] = {"A:\\DCIM", "A:\\CLIPDATA", "A:\\NIKON"};
    FxSafeFormatIO io = {
        .allocate = sf_alloc, .release = sf_release,
        .dir_open = sf_dir_open, .dir_next = sf_dir_next, .dir_close = sf_dir_close,
        .unlink = sf_unlink, .rmdir = sf_rmdir, .mkdir = sf_mkdir, .setattr = sf_setattr,
        .enabled = sf_enabled,
        .media_dirs = media_dirs, .media_dir_count = 3u,
        .boot_drive = 'A',
    };

    SafeFmtVfs initial;
    build_initial_card(&initial);

    /* 1. Clean baseline pass discovers exact total mutating operations K */
    g_fvfs = initial;
    uint32_t status = 99u;
    assert(fx_safe_format_handle(&io, "A:", &status) == 1);
    assert(status == 0u);
    assert(g_fvfs.open_dir_count == 0u && g_sf_allocs == 0u);
    uint32_t total_ops = g_fvfs.mut_ops;
    assert(total_ops > 100u);
    assert_fenestra_untouched(&initial);
    assert_media_clean();

    /* 2. Sweep power cut at EVERY mutating step k = 1 .. total_ops:
     *    - After cut k: FENESTRA tree and SAPPLED.BIN are 100% untouched, 0 leaked FDs/allocs.
     *    - After reboot + retry: Safe Format converges to clean media with status == 0! */
    for (uint32_t k = 1u; k <= total_ops; ++k) {
        g_fvfs = initial;
        g_fvfs.cut_at_op = k;
        g_fvfs.mut_ops = 0u;
        status = 0u;
        assert(fx_safe_format_handle(&io, "A:", &status) == 1);
        assert(status != 0u);
        assert(g_fvfs.open_dir_count == 0u && g_sf_allocs == 0u);
        assert_fenestra_untouched(&initial);

        /* Reboot: clear transient power-cut trigger and re-run Safe Format */
        g_fvfs.cut_at_op = 0u;
        status = 99u;
        assert(fx_safe_format_handle(&io, "A:", &status) == 1);
        assert(status == 0u);
        assert(g_fvfs.open_dir_count == 0u && g_sf_allocs == 0u);
        assert_fenestra_untouched(&initial);
        assert_media_clean();
    }

    printf("SAFE_FORMAT_TORN_OK ops=%u\n", total_ops);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'torn_safe_format',
                [
                    ROOT / 'src' / 'card_safe_format.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('SAFE_FORMAT_TORN_OK', out)

    def test_04_negative_controls_detect_planted_torn_write_clobber(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "fenestra_nvm_virtual.h"
#include "internal/nvm_virtual_codec.h"

int main(void) {
    /* Negative Control A: verify CRC-32 + header validator rejects a 0xFF-tail torn FNVM record at EVERY byte b < 72+32 */
    uint8_t sha[32];
    memset(sha, 0x42, sizeof(sha));
    uint8_t payload[32];
    for (uint32_t i = 0u; i < 32u; ++i) payload[i] = (uint8_t)(i + 1u);

    FxNvmRecordHeader good_hdr;
    fxi_nvm_encode_header(&good_hdr, 0x05u, 7u, 0u, sha, payload, 32u);
    uint8_t wire[FX_NVM_VIRTUAL_HEADER_BYTES + 32u];
    memcpy(wire, &good_hdr, sizeof(good_hdr));
    memcpy(wire + sizeof(good_hdr), payload, 32u);

    for (uint32_t b = 0u; b < sizeof(wire); ++b) {
        uint8_t torn[sizeof(wire)];
        memset(torn, 0xFF, sizeof(torn));
        if (b) memcpy(torn, wire, b);
        /* Only when payload tail happened to already be 0xFF could wire == torn; here payload[31] == 32 != 0xFF! */
        FxNvmRecordHeader th;
        memcpy(&th, torn, sizeof(th));
        FxResult vr = fxi_nvm_validate_header(&th, 0x05u, 32u, sha);
        int accepted = 0;
        if (vr == FX_OK) {
            uint32_t crc = fx_nvm_virtual_crc32(&th, torn + sizeof(th), 32u);
            if (crc == th.crc32) accepted = 1;
        }
        assert(accepted == 0 && "0xFF-tail torn record must NEVER validate");
    }

    /* Negative Control B: single-slot in-place overwrite loses prior generation on b=0 truncate, whereas A/B slot picks prior */
    int pick_ab = fxi_nvm_pick_slot(FX_NVM_LOAD_CORRUPT, NULL, FX_NVM_LOAD_VALID, &good_hdr);
    int pick_inplace = fxi_nvm_pick_slot(FX_NVM_LOAD_CORRUPT, NULL, FX_NVM_LOAD_MISSING, NULL);
    assert(pick_ab == 1);
    assert(pick_inplace == -1);
    printf("TORN_NEGATIVE_CONTROLS_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'torn_neg_ctrl',
                [
                    ROOT / 'src' / 'nvm_virtual_codec.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('TORN_NEGATIVE_CONTROLS_OK', out)

    def test_05_torn_clear_and_torn_reset_no_time_travel_resurrection(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_nvm_virtual.h"
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"

/* In-memory VFS with targeted k-th unlink failure, transient open failure, and 7-byte short-write chunking */
typedef struct {
    char name[96];
    uint8_t data[512];
    uint32_t len;
    int exists;
} MemFile;

static MemFile g_mf[16];
static int g_fd_idx[16];
static uint32_t g_fd_off[16];
static uint32_t g_unlink_cnt = 0u;
static uint32_t g_fail_unlink_at = 0u;
static char g_fail_open_substr[32];
static uint32_t g_short_write_cap = 0u;

static int find_mf(const char *p, int create) {
    for (int i = 0; i < 16; ++i)
        if (g_mf[i].exists && strcmp(g_mf[i].name, p) == 0) return i;
    if (!create) return -1;
    for (int i = 0; i < 16; ++i) {
        if (!g_mf[i].exists) {
            memset(&g_mf[i], 0, sizeof(g_mf[i]));
            strncpy(g_mf[i].name, p, sizeof(g_mf[i].name) - 1u);
            g_mf[i].exists = 1;
            return i;
        }
    }
    return -1;
}

static void *nvm_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void nvm_free(void *p) { free(p); }
static void teardown_st(FxNvmVirtualStore *st) {
    for (uint32_t i = 0u; i < st->slot_count; ++i) {
        if (st->slots[i].data) { nvm_free(st->slots[i].data); st->slots[i].data = NULL; }
    }
}
static uint32_t nvm_mkdir(const char *p) { (void)p; return 0u; }
static int32_t nvm_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    if (g_fail_open_substr[0] && strstr(p, g_fail_open_substr))
        return (int32_t)UINT32_C(0x80000005); /* transient non-ENOENT I/O error -> FX_NVM_LOAD_UNCERTAIN */
    int idx = find_mf(p, flags != 0u);
    if (idx < 0) return (int32_t)UINT32_C(0x80000010);
    if (flags != 0u) g_mf[idx].len = 0u;
    for (int fd = 1; fd < 16; ++fd) {
        if (g_fd_idx[fd] == 0) { g_fd_idx[fd] = idx + 1; g_fd_off[fd] = 0u; return fd; }
    }
    return -1;
}
static uint32_t nvm_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    int idx = g_fd_idx[fd] - 1;
    uint32_t rem = g_mf[idx].len - g_fd_off[fd];
    uint32_t take = n < rem ? n : rem;
    if (take) memcpy(dst, g_mf[idx].data + g_fd_off[fd], take);
    g_fd_off[fd] += take;
    *got = take;
    return 0u;
}
static uint32_t nvm_write(int32_t fd, const void *src, uint32_t n, uint32_t *done, void *res) {
    (void)res;
    int idx = g_fd_idx[fd] - 1;
    uint32_t take = (g_short_write_cap && n > g_short_write_cap) ? g_short_write_cap : n;
    memcpy(g_mf[idx].data + g_fd_off[fd], src, take);
    g_fd_off[fd] += take;
    if (g_fd_off[fd] > g_mf[idx].len) g_mf[idx].len = g_fd_off[fd];
    *done = take;
    return 0u;
}
static uint32_t nvm_close(int32_t fd) { g_fd_idx[fd] = 0; return 0u; }
static uint32_t nvm_unlink(const char *p) {
    ++g_unlink_cnt;
    if (g_fail_unlink_at && g_unlink_cnt == g_fail_unlink_at) return UINT32_C(0x80000001);
    int idx = find_mf(p, 0);
    if (idx < 0) return UINT32_C(0x80000010);
    g_mf[idx].exists = 0;
    return 0u;
}

int main(void) {
    /* 1. #155 Item 1: Torn fx_nvm_virtual_clear() after 1st unlink MUST NOT resurrect older gen=1 data over gen=2 ERASED tombstone! */
    memset(g_mf, 0, sizeof(g_mf));
    memset(g_fd_idx, 0, sizeof(g_fd_idx));
    g_fail_unlink_at = 0u;
    g_fail_open_substr[0] = '\0';
    g_short_write_cap = 0u;

    uint8_t sha[32];
    memset(sha, 0x77, sizeof(sha));
    uint8_t ram[32];
    memset(ram, 0, sizeof(ram));
    const FxNvmReplaySpec spec = {0x01u, 32u, (uintptr_t)ram};
    FxNvmVirtualIO nio = {
        .allocate = nvm_alloc, .release = nvm_free,
        .open = nvm_open, .read = nvm_read, .write = nvm_write,
        .close = nvm_close, .unlink = nvm_unlink, .mkdir = nvm_mkdir,
        .drive = 'A', .tag6 = "AB12CD",
    };
    memcpy(nio.target_sha256, sha, 32u);

    uint8_t d_g1[32] = {0}, d_g2[32] = {0}, d_g4[32] = {0};
    memcpy(d_g1, "GEN1_DATA", 9u);
    memcpy(d_g2, "SECRET_OLD_GEN2!", 16u);
    memcpy(d_g4, "SECRET_OLD_GEN4!", 16u);

    FxNvmVirtualStore st;
    memset(&st, 0, sizeof(st));
    assert(fx_nvm_virtual_activate(&st, &nio, &spec, 1u) == FX_OK);
    assert(fx_nvm_virtual_write(&st, 0x01u, d_g1, 32u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st, 1000u, 1) == FX_OK); /* slot 1 = gen 1 */
    assert(fx_nvm_virtual_write(&st, 0x01u, d_g2, 32u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st, 2000u, 1) == FX_OK); /* slot 0 = gen 2 ("SECRET_OLD_GEN2!") */
    assert(fx_nvm_virtual_erase(&st, 0x01u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st, 3000u, 1) == FX_OK); /* slot 1 = gen 3 (ERASED tombstone!) */

    /* Inject power-cut / I/O failure on 2nd unlink inside fx_nvm_virtual_clear():
     * older slot 0 (gen=2) MUST be unlinked FIRST, leaving slot 1 (gen=3 ERASED tombstone) intact! */
    g_unlink_cnt = 0u;
    g_fail_unlink_at = 2u;
    assert(fx_nvm_virtual_clear(&st, &spec, 1u) != FX_OK);
    g_fail_unlink_at = 0u;

    /* Cold reboot: ram MUST NOT resurrect "SECRET_OLD_GEN2!"! */
    teardown_st(&st);
    memset(ram, 0, sizeof(ram));
    FxNvmVirtualStore rbst;
    memset(&rbst, 0, sizeof(rbst));
    assert(fx_nvm_virtual_activate(&rbst, &nio, &spec, 1u) == FX_OK);
    assert(fx_nvm_virtual_is_erased(&rbst, 0x01u) == 1);
    assert(memcmp(ram, "SECRET_OLD_GEN2!", 16u) != 0);

    /* 2. #160 Item 1: Transient open() failure (FX_NVM_LOAD_UNCERTAIN) on older slot 0 + unlink failure on slot 0
     *    MUST NOT unlink newer slot 1 tombstone and resurrect slot 0 on reboot! */
    assert(fx_nvm_virtual_write(&rbst, 0x01u, d_g4, 32u) == 1);
    assert(fx_nvm_virtual_poll_flush(&rbst, 4000u, 1) == FX_OK); /* slot 0 = gen 4 ("SECRET_OLD_GEN4!") */
    assert(fx_nvm_virtual_erase(&rbst, 0x01u) == 1);
    assert(fx_nvm_virtual_poll_flush(&rbst, 5000u, 1) == FX_OK); /* slot 1 = gen 5 (ERASED tombstone!) */

    /* Now slot 0 (B_0001.0) has gen=4 ("SECRET_OLD_GEN4!") and slot 1 (B_0001.1) has gen=5 (ERASED).
     * Inject transient open() error on .0 (st[0] = UNCERTAIN) + fail 1st unlink (on .0):
     * clear_one_block MUST NOT unlink .1 (gen=5 ERASED)! */
    strncpy(g_fail_open_substr, ".0", sizeof(g_fail_open_substr) - 1u);
    g_unlink_cnt = 0u;
    g_fail_unlink_at = 1u;
    assert(fx_nvm_virtual_clear(&rbst, &spec, 1u) != FX_OK);
    g_fail_open_substr[0] = '\0';
    g_fail_unlink_at = 0u;
    teardown_st(&rbst);

    memset(ram, 0, sizeof(ram));
    FxNvmVirtualStore rbst2;
    memset(&rbst2, 0, sizeof(rbst2));
    assert(fx_nvm_virtual_activate(&rbst2, &nio, &spec, 1u) == FX_OK);
    assert(fx_nvm_virtual_is_erased(&rbst2, 0x01u) == 1);
    assert(memcmp(ram, "SECRET_OLD_GEN4!", 16u) != 0);
    teardown_st(&rbst2);

    /* 3. #155 Items 2 & 3: FxStartupFiles bounded short-write loop (7 B/call) + torn fx_startup_reset() non-resurrection of AUTO ON! */
    memset(g_mf, 0, sizeof(g_mf));
    memset(g_fd_idx, 0, sizeof(g_fd_idx));
    g_short_write_cap = 7u; /* 64-byte config written in 10 short writes of 7B! */
    const FxStartupFileProfile sfp = {
        .open = nvm_open,
        .read = nvm_read,
        .write = nvm_write,
        .close = nvm_close,
        .remove = nvm_unlink,
        .paths = {"A:\\FENESTRA\\B_TEST.FLG", "A:\\FENESTRA\\S_TEST.0", "A:\\FENESTRA\\S_TEST.1"},
        .missing = UINT32_C(0x80000010),
    };
    _Atomic uint32_t sd_ep = 0u;
    FxStartupFiles sf;
    memset(&sf, 0, sizeof(sf));
    sf.profile = &sfp;
    sf.shutdown_epoch = &sd_ep;
    FxStartupIO sio;
    assert(fx_startup_files(&sio, &sf) == FX_OK);

    FxStartup sj;
    fx_startup_init(&sj, 0x12345678u);
    assert(fx_startup_inspect(&sj, &sio) == FX_OK);
    assert(fx_startup_configure(&sj, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK); /* gen=1: AUTO ON -> slot 0 */
    /* Touch desired toggle OFF then ON then OFF so slot 1 holds gen=3 (AUTO ON) and slot 0 holds gen=4 (AUTO OFF)! */
    assert(fx_startup_configure(&sj, &sio, FX_STARTUP_DEMO) == FX_OK);                   /* gen=2: AUTO OFF -> slot 1 */
    assert(fx_startup_configure(&sj, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK); /* gen=3: AUTO ON  -> slot 0 */
    assert(fx_startup_configure(&sj, &sio, FX_STARTUP_DEMO) == FX_OK);                   /* gen=4: AUTO OFF -> slot 1 */

    /* Now slot 0 has older gen=3 (AUTO ON) and slot 1 has newer gen=4 (AUTO OFF).
     * Torn fx_startup_reset() failing on 2nd unlink MUST delete older slot 0 (gen=3 AUTO ON) FIRST,
     * so reboot sees gen=4 AUTO OFF (NEVER resurrecting AUTO ON)! */
    g_unlink_cnt = 0u;
    g_fail_unlink_at = 2u;
    assert(fx_startup_reset(&sj, &sio, FX_STARTUP_DEMO) != FX_OK);
    g_fail_unlink_at = 0u;

    FxStartup rbsj;
    fx_startup_init(&rbsj, 0x12345678u);
    assert(fx_startup_inspect(&rbsj, &sio) == FX_OK);
    assert((rbsj.desired & FX_STARTUP_AUTO) == 0u);

    printf("TORN_CLEAR_AND_RESET_NO_RESURRECTION_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'torn_clear_reset_regression',
                [
                    ROOT / 'src' / 'nvm_virtual.c',
                    ROOT / 'src' / 'nvm_virtual_codec.c',
                    ROOT / 'src' / 'startup.c',
                    ROOT / 'src' / 'startup_files.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('TORN_CLEAR_AND_RESET_NO_RESURRECTION_OK', out)


if __name__ == '__main__':
    unittest.main()
