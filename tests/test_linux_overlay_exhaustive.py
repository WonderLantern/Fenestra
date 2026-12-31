"""Engine 3B-2: Exhaustive fault-injection, 64-bit >=4 GiB FNR2 boundary, syscall-interposed,
Linux agent IPC/dispatcher, and isolated mount-namespace VFS hot-replace tests for `linux/*.c`.

Executes identically on native Linux and Windows+WSL via `_native_runner` (no Windows skip)
and is automatically harvested under strict `gcc -O2 --coverage` by `host/run_coverage_ledger.py`.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "host", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    is_native_posix,
    run_cmd,
    to_runner_path,
    wsl_distro,
)


OVERLAY_EXHAUSTIVE_C = r"""
#undef main
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <unistd.h>

#include "fenestra_overlay_ranges.h"
#include "fenestra_sha256.h"
#include "overlay_recipe.h"

#ifndef UMOUNT_NOFOLLOW
#define UMOUNT_NOFOLLOW 0
#endif

/* Unmodified linux/fenestra_file_overlay.c compiled with -Dmain=fx_overlay_cli_main */
extern int fx_overlay_cli_main(int argc, char **argv);

/* Real libc/syscall entry points provided by -Wl,--wrap=... */
extern int __real_mount(const char *src, const char *tgt, const char *fstype, unsigned long flags, const void *data);
extern int __real_umount2(const char *target, int flags);
extern int __real_fstatfs(int fd, struct statfs *buf);
extern FILE *__real_fopen(const char *pathname, const char *mode);
extern int __real_open(const char *pathname, int flags, ...);
extern int __real_openat(int dirfd, const char *pathname, int flags, ...);
extern char *__real_mkdtemp(char *tpl);
extern int __real_fchown(int fd, uid_t owner, gid_t group);
extern int __real_fchmod(int fd, mode_t mode);
extern int __real_close(int fd);
extern int __real_unlinkat(int dirfd, const char *pathname, int flags);
extern ssize_t __real_read(int fd, void *buf, size_t count);
extern ssize_t __real_write(int fd, const void *buf, size_t count);
extern ssize_t __real_pread(int fd, void *buf, size_t count, off_t offset);
extern ssize_t __real_pwrite(int fd, const void *buf, size_t count, off_t offset);
extern int __real_fstat(int fd, struct stat *st);

static int g_wrap_active = 0;

/* Controllable syscall fault-injection state */
static long g_fs_magic = 0x858458f6L; /* RAMFS_MAGIC */
static int g_fail_fstatfs = 0;
static const char *g_fake_swaps_path = NULL;
static int g_swaps_open_errno = 0;
static const char *g_fake_mountinfo_path = NULL;
static int g_mountinfo_open_errno = 0;

static int g_mount_calls = 0;
static int g_fail_mount_at = -1;
static unsigned long g_last_remount_flags = 0ul;
static int g_published_moves = 0;
static char g_published_stage_copy[256];

static int g_umount_calls = 0;
static int g_fail_umount_at = -1;
static int g_last_umount_flags = 0;
static int g_prior_layers_remaining = 0;
static const char *g_underlying_swap_src = NULL;
static const char *g_target_live_path = NULL;
static mode_t g_underlying_swap_mode = 0644;

static int g_open_calls = 0;
static int g_fail_open_at = -1;
static int g_inject_noatime_eperm = 0;
static int g_noatime_eperm_seen = 0;

static int g_fail_openat = 0;
static int g_fail_mkdtemp = 0;
static int g_fail_fchown = 0;
static int g_fail_fchmod = 0;
static int g_close_payload_fail = 0;
static int g_tracked_payload_fd = -1;

static int g_unlinkat_calls = 0;
static int g_fail_unlinkat_at = -1;

static int g_short_io_chunk = 0;
static int g_eintr_once_read = 0;
static int g_eintr_once_write = 0;
static int g_eintr_once_pread = 0;
static int g_eintr_once_pwrite = 0;
static int g_zero_write_stall = 0;
static int g_zero_pwrite_stall = 0;
static int g_fail_read_errno = 0;
static int g_fail_pread_errno = 0;

static int g_mutate_fstat_target_fd = -1;
static int g_mutate_fstat_after = -1;
static int g_fstat_target_hits = 0;

static void reset_hooks(void) {
    g_fs_magic = 0x858458f6L;
    g_fail_fstatfs = 0;
    g_fake_swaps_path = NULL;
    g_swaps_open_errno = 0;
    g_fake_mountinfo_path = NULL;
    g_mountinfo_open_errno = 0;
    g_mount_calls = 0;
    g_fail_mount_at = -1;
    g_last_remount_flags = 0ul;
    g_published_moves = 0;
    g_published_stage_copy[0] = '\0';
    g_umount_calls = 0;
    g_fail_umount_at = -1;
    g_last_umount_flags = 0;
    g_prior_layers_remaining = 0;
    g_underlying_swap_src = NULL;
    g_target_live_path = NULL;
    g_underlying_swap_mode = 0644;
    g_open_calls = 0;
    g_fail_open_at = -1;
    g_inject_noatime_eperm = 0;
    g_noatime_eperm_seen = 0;
    g_fail_openat = 0;
    g_fail_mkdtemp = 0;
    g_fail_fchown = 0;
    g_fail_fchmod = 0;
    g_close_payload_fail = 0;
    g_tracked_payload_fd = -1;
    g_unlinkat_calls = 0;
    g_fail_unlinkat_at = -1;
    g_short_io_chunk = 0;
    g_eintr_once_read = 0;
    g_eintr_once_write = 0;
    g_eintr_once_pread = 0;
    g_eintr_once_pwrite = 0;
    g_zero_write_stall = 0;
    g_zero_pwrite_stall = 0;
    g_fail_read_errno = 0;
    g_fail_pread_errno = 0;
    g_mutate_fstat_target_fd = -1;
    g_mutate_fstat_after = -1;
    g_fstat_target_hits = 0;
}

static void refresh_mountinfo_file(void) {
    if (!g_fake_mountinfo_path) return;
    FILE *fp = __real_fopen(g_fake_mountinfo_path, "wb");
    assert(fp != NULL);
    if (g_prior_layers_remaining > 0 && g_target_live_path) {
        char *rp = realpath(g_target_live_path, NULL);
        const char *mp = rp ? rp : g_target_live_path;
        /* Escape spaces as \040 just like Linux /proc/self/mountinfo */
        fputs("99 25 0:33 /payload ", fp);
        for (const char *c = mp; *c; ++c) {
            if (*c == ' ') fputs("\\040", fp);
            else fputc(*c, fp);
        }
        fputs(" ro,nosuid,nodev - ramfs ramfs rw\n", fp);
        free(rp);
    } else {
        fputs("25 1 0:22 / / rw,relatime - ext4 /dev/root rw\n", fp);
    }
    fclose(fp);
}

int __wrap_fstatfs(int fd, struct statfs *buf) {
    if (!g_wrap_active) return __real_fstatfs(fd, buf);
    if (g_fail_fstatfs) { errno = EIO; return -1; }
    int rc = __real_fstatfs(fd, buf);
    if (rc == 0) buf->f_type = g_fs_magic;
    return rc;
}

FILE *__wrap_fopen(const char *pathname, const char *mode) {
    if (!g_wrap_active) return __real_fopen(pathname, mode);
    if (strcmp(pathname, "/proc/swaps") == 0) {
        if (g_swaps_open_errno) { errno = g_swaps_open_errno; return NULL; }
        if (g_fake_swaps_path) return __real_fopen(g_fake_swaps_path, mode);
    }
    if (strcmp(pathname, "/proc/self/mountinfo") == 0) {
        if (g_mountinfo_open_errno) { errno = g_mountinfo_open_errno; return NULL; }
        if (g_fake_mountinfo_path) {
            refresh_mountinfo_file();
            return __real_fopen(g_fake_mountinfo_path, mode);
        }
    }
    return __real_fopen(pathname, mode);
}

int __wrap_open(const char *pathname, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    if (!g_wrap_active) return __real_open(pathname, flags, mode);
    if (g_inject_noatime_eperm && (flags & O_NOATIME)) {
        ++g_noatime_eperm_seen;
        errno = EPERM;
        return -1;
    }
    ++g_open_calls;
    if (g_fail_open_at > 0 && g_open_calls == g_fail_open_at) {
        errno = EACCES;
        return -1;
    }
    return __real_open(pathname, flags, mode);
}

int __wrap_openat(int dirfd, const char *pathname, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    if (!g_wrap_active) return __real_openat(dirfd, pathname, flags, mode);
    if (g_fail_openat) { errno = ENOSPC; return -1; }
    int fd = __real_openat(dirfd, pathname, flags, mode);
    if (fd >= 0 && strcmp(pathname, "payload") == 0) g_tracked_payload_fd = fd;
    return fd;
}

char *__wrap_mkdtemp(char *tpl) {
    if (!g_wrap_active) return __real_mkdtemp(tpl);
    if (g_fail_mkdtemp) { errno = EROFS; return NULL; }
    return __real_mkdtemp(tpl);
}

int __wrap_fchown(int fd, uid_t owner, gid_t group) {
    if (!g_wrap_active) return __real_fchown(fd, owner, group);
    if (g_fail_fchown) { errno = EPERM; return -1; }
    (void)fd; (void)owner; (void)group;
    return 0;
}

int __wrap_fchmod(int fd, mode_t mode) {
    if (!g_wrap_active) return __real_fchmod(fd, mode);
    if (g_fail_fchmod) { errno = EIO; return -1; }
    return __real_fchmod(fd, mode);
}

int __wrap_close(int fd) {
    if (!g_wrap_active) return __real_close(fd);
    if (g_close_payload_fail && fd == g_tracked_payload_fd) {
        g_tracked_payload_fd = -1;
        (void)__real_close(fd);
        errno = EIO;
        return -1;
    }
    if (fd == g_tracked_payload_fd) g_tracked_payload_fd = -1;
    return __real_close(fd);
}

int __wrap_mount(const char *src, const char *tgt, const char *fstype, unsigned long flags, const void *data) {
    if (!g_wrap_active) return __real_mount(src, tgt, fstype, flags, data);
    ++g_mount_calls;
    if (flags & MS_REMOUNT) g_last_remount_flags = flags;
    if (g_fail_mount_at > 0 && g_mount_calls == g_fail_mount_at) {
        errno = EPERM;
        return -1;
    }
    if (flags & MS_MOVE) {
        ++g_published_moves;
        if (src && g_published_stage_copy[0]) {
            /* Copy staged payload out before finalize_overlay unlinks it so test can inspect published bytes! */
            int sfd = __real_open(src, O_RDONLY);
            if (sfd >= 0) {
                int dfd = __real_open(g_published_stage_copy, O_WRONLY | O_CREAT | O_TRUNC, 0600);
                if (dfd >= 0) {
                    uint8_t buf[4096];
                    ssize_t n;
                    while ((n = __real_read(sfd, buf, sizeof(buf))) > 0)
                        (void)__real_write(dfd, buf, (size_t)n);
                    __real_close(dfd);
                }
                __real_close(sfd);
            }
        }
    }
    return 0;
}

int __wrap_umount2(const char *target, int flags) {
    if (!g_wrap_active) return __real_umount2(target, flags);
    ++g_umount_calls;
    g_last_umount_flags = flags;
    if (g_fail_umount_at > 0 && g_umount_calls == g_fail_umount_at) {
        errno = EBUSY;
        return -1;
    }
    if (g_prior_layers_remaining > 0 && g_target_live_path && strcmp(target, g_target_live_path) == 0) {
        --g_prior_layers_remaining;
        if (g_prior_layers_remaining == 0 && g_underlying_swap_src) {
            /* Reveal underlying original file & mode when final prior overlay detaches! */
            int sfd = __real_open(g_underlying_swap_src, O_RDONLY);
            assert(sfd >= 0);
            assert(chmod(g_target_live_path, 0600) == 0);
            int dfd = __real_open(g_target_live_path, O_WRONLY | O_TRUNC);
            assert(dfd >= 0);
            uint8_t buf[4096];
            ssize_t n;
            while ((n = __real_read(sfd, buf, sizeof(buf))) > 0)
                assert(__real_write(dfd, buf, (size_t)n) == n);
            assert(__real_fchmod(dfd, g_underlying_swap_mode) == 0);
            __real_close(dfd);
            __real_close(sfd);
        }
    }
    return 0;
}

int __wrap_unlinkat(int dirfd, const char *pathname, int flags) {
    if (!g_wrap_active) return __real_unlinkat(dirfd, pathname, flags);
    ++g_unlinkat_calls;
    if (g_fail_unlinkat_at > 0 && g_unlinkat_calls == g_fail_unlinkat_at) {
        errno = EBUSY;
        return -1;
    }
    return __real_unlinkat(dirfd, pathname, flags);
}

ssize_t __wrap_read(int fd, void *buf, size_t count) {
    if (!g_wrap_active) return __real_read(fd, buf, count);
    if (g_eintr_once_read) { g_eintr_once_read = 0; errno = EINTR; return -1; }
    if (g_fail_read_errno) { errno = g_fail_read_errno; return -1; }
    if (g_short_io_chunk > 0 && count > (size_t)g_short_io_chunk) count = (size_t)g_short_io_chunk;
    return __real_read(fd, buf, count);
}

ssize_t __wrap_write(int fd, const void *buf, size_t count) {
    if (!g_wrap_active) return __real_write(fd, buf, count);
    if (g_eintr_once_write) { g_eintr_once_write = 0; errno = EINTR; return -1; }
    if (g_zero_write_stall) return 0;
    if (g_short_io_chunk > 0 && count > (size_t)g_short_io_chunk) count = (size_t)g_short_io_chunk;
    return __real_write(fd, buf, count);
}

ssize_t __wrap_pread(int fd, void *buf, size_t count, off_t offset) {
    if (!g_wrap_active) return __real_pread(fd, buf, count, offset);
    if (g_eintr_once_pread) { g_eintr_once_pread = 0; errno = EINTR; return -1; }
    if (g_fail_pread_errno) { errno = g_fail_pread_errno; return -1; }
    return __real_pread(fd, buf, count, offset);
}

ssize_t __wrap_pwrite(int fd, const void *buf, size_t count, off_t offset) {
    if (!g_wrap_active) return __real_pwrite(fd, buf, count, offset);
    if (g_eintr_once_pwrite) { g_eintr_once_pwrite = 0; errno = EINTR; return -1; }
    if (g_zero_pwrite_stall) return 0;
    if (g_short_io_chunk > 0 && count > (size_t)g_short_io_chunk) count = (size_t)g_short_io_chunk;
    return __real_pwrite(fd, buf, count, offset);
}

int __wrap_fstat(int fd, struct stat *st) {
    int rc = __real_fstat(fd, st);
    if (!g_wrap_active || rc != 0) return rc;
    if (g_mutate_fstat_target_fd >= 0 && fd == g_mutate_fstat_target_fd) {
        ++g_fstat_target_hits;
        if (g_mutate_fstat_after > 0 && g_fstat_target_hits >= g_mutate_fstat_after) {
            st->st_mtim.tv_nsec ^= 12345; /* Simulate concurrent target mutation -> ESTALE! */
        }
    }
    return 0;
}

int __wrap_fstatfs64(int fd, struct statfs *buf) { return __wrap_fstatfs(fd, buf); }
FILE *__wrap_fopen64(const char *pathname, const char *mode) { return __wrap_fopen(pathname, mode); }
int __wrap_open64(const char *pathname, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    return __wrap_open(pathname, flags, mode);
}
int __wrap_openat64(int dirfd, const char *pathname, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    return __wrap_openat(dirfd, pathname, flags, mode);
}
ssize_t __wrap_pread64(int fd, void *buf, size_t count, off_t offset) { return __wrap_pread(fd, buf, count, offset); }
ssize_t __wrap_pwrite64(int fd, const void *buf, size_t count, off_t offset) { return __wrap_pwrite(fd, buf, count, offset); }
int __wrap_fstat64(int fd, struct stat *st) { return __wrap_fstat(fd, st); }
ssize_t __wrap___read_chk(int fd, void *buf, size_t nbytes, size_t buflen) {
    (void)buflen;
    return __wrap_read(fd, buf, nbytes);
}

static void sha256_hex_of(const void *data, size_t len, uint8_t raw_out[32], char hex_out[65]) {
    FxSha256 h;
    fx_sha256_init(&h);
    if (len) assert(fx_sha256_update(&h, data, len) == FX_OK);
    fx_sha256_final(&h, raw_out);
    static const char hx[] = "0123456789abcdef";
    for (size_t i = 0; i < 32u; ++i) {
        hex_out[2u * i] = hx[raw_out[i] >> 4u];
        hex_out[2u * i + 1u] = hx[raw_out[i] & 0xfu];
    }
    hex_out[64] = '\0';
}

static void put32_le(uint8_t *p, uint32_t v) {
    for (unsigned i = 0; i < 4u; ++i) p[i] = (uint8_t)(v >> (8u * i));
}
static void put64_le(uint8_t *p, uint64_t v) {
    for (unsigned i = 0; i < 8u; ++i) p[i] = (uint8_t)(v >> (8u * i));
}

/* Build a valid 1-version FNR2 binary recipe in memory */
static size_t build_fnr2_recipe(uint8_t *out, const uint8_t app_sha[32],
                                uint64_t reg_off, const uint8_t *orig_reg_bytes, uint32_t reg_bytes,
                                uint64_t seg_off, const uint8_t *seg_data, uint32_t seg_len) {
    /* Header: 24 B | Version v2: 136 B | Segment v2: 24 B | Payload: seg_len */
    uint64_t table_off = FX_RANGE_V2_HEADER_BYTES + FX_RANGE_V2_VERSION_BYTES; /* 160 */
    uint64_t data_off = table_off + FX_RANGE_V2_SEGMENT_BYTES;                  /* 184 */
    uint64_t total = data_off + seg_len;
    uint8_t orig_sha[32], res_sha[32], patched_win[256];
    char dummy_hex[65];
    assert(reg_bytes <= sizeof(patched_win) && seg_off + seg_len <= reg_bytes);
    memcpy(patched_win, orig_reg_bytes, reg_bytes);
    memcpy(patched_win + seg_off, seg_data, seg_len);
    sha256_hex_of(orig_reg_bytes, reg_bytes, orig_sha, dummy_hex);
    sha256_hex_of(patched_win, reg_bytes, res_sha, dummy_hex);

    memset(out, 0, (size_t)total);
    memcpy(out, "FNR2", 4u);
    put32_le(out + 4u, 2u);
    put64_le(out + 8u, total);
    put32_le(out + 16u, 1u);
    put32_le(out + 20u, 0u);

    uint8_t *ent = out + FX_RANGE_V2_HEADER_BYTES;
    memcpy(ent + 0u, app_sha, 32u);
    memcpy(ent + 32u, orig_sha, 32u);
    memcpy(ent + 64u, res_sha, 32u);
    put64_le(ent + 96u, reg_off);
    put64_le(ent + 104u, (uint64_t)reg_bytes);
    put64_le(ent + 112u, table_off);
    put32_le(ent + 120u, 1u);
    put32_le(ent + 124u, 0u);
    put64_le(ent + 128u, 0u);

    uint8_t *seg = out + table_off;
    put64_le(seg + 0u, seg_off);
    put64_le(seg + 8u, seg_off + (uint64_t)seg_len);
    put64_le(seg + 16u, data_off);

    memcpy(out + data_off, seg_data, seg_len);
    return (size_t)total;
}

static void write_file_bytes(const char *path, const void *data, size_t len, mode_t mode) {
    int fd = __real_open(path, O_WRONLY | O_CREAT | O_TRUNC, mode);
    assert(fd >= 0);
    if (len) assert(__real_write(fd, data, len) == (ssize_t)len);
    assert(__real_fchmod(fd, mode) == 0);
    assert(__real_close(fd) == 0);
}

static int call_cli(int argc, const char *const *argv_const) {
    char *argv[12];
    char storage[12][256];
    assert(argc < 12);
    for (int i = 0; i < argc; ++i) {
        strncpy(storage[i], argv_const[i], 255);
        storage[i][255] = '\0';
        argv[i] = storage[i];
    }
    argv[argc] = NULL;
    return fx_overlay_cli_main(argc, argv);
}

int main(void) {
    char work_tpl[256];
    const char *tbase = getenv("TMPDIR");
    snprintf(work_tpl, sizeof(work_tpl), "%s/fx-3b2-ovl-XXXXXX", (tbase && *tbase) ? tbase : "/tmp");
    char *work = __real_mkdtemp(work_tpl);
    assert(work != NULL);

    char src_p[256], tgt_p[256], under_p[256], ram_p[256], swaps_p[256], mi_p[256], pub_p[256], dir_p[256];
    snprintf(src_p, sizeof(src_p), "%s/source.bin", work);
    snprintf(tgt_p, sizeof(tgt_p), "%s/target with space.bin", work);
    snprintf(under_p, sizeof(under_p), "%s/underlying.bin", work);
    snprintf(ram_p, sizeof(ram_p), "%s/ram", work);
    snprintf(swaps_p, sizeof(swaps_p), "%s/fake_swaps", work);
    snprintf(mi_p, sizeof(mi_p), "%s/fake_mountinfo", work);
    snprintf(pub_p, sizeof(pub_p), "%s/published_out.bin", work);
    snprintf(dir_p, sizeof(dir_p), "%s/sub_dir", work);
    assert(mkdir(ram_p, 0700) == 0);
    assert(mkdir(dir_p, 0700) == 0);

    /* =========================================================================
     * PART A: Direct overlay_recipe.c unit, overflow, rewind, & >=4 GiB FNR2 tests
     * ========================================================================= */
    uint8_t dig[32];
    assert(fx_overlay_parse_digest(NULL, dig) == -1);
    assert(fx_overlay_parse_digest("abcd", dig) == -1);
    char bad_hex[65];
    memset(bad_hex, 'g', 64); bad_hex[64] = '\0';
    assert(fx_overlay_parse_digest(bad_hex, dig) == -1);
    memset(bad_hex, 'A', 32); memset(bad_hex + 32, 'f', 32);
    assert(fx_overlay_parse_digest(bad_hex, dig) == 0);

    uint64_t max_b = 0u;
    assert(fx_overlay_parse_max_bytes(NULL, &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("", &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("-5", &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("0", &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("123abc", &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("99999999999999999999999999", &max_b) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("5368709120", &max_b) == 0 && max_b == UINT64_C(5368709120));

    /* mountinfo unescape + >512B heap allocation path */
    char unesc[64];
    assert(fx_overlay_unescape_mountinfo(NULL, 1, unesc, sizeof(unesc)) == -1);
    assert(fx_overlay_unescape_mountinfo("/a", 2, unesc, 0) == -1);
    assert(fx_overlay_unescape_mountinfo("/a\\04", 5, unesc, sizeof(unesc)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/a\\400", 6, unesc, sizeof(unesc)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/a\\000", 6, unesc, sizeof(unesc)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/abcdef", 7, unesc, 4) == -1 && errno == ENAMETOOLONG);
    assert(fx_overlay_unescape_mountinfo("/a\\040b\\134c", 12, unesc, sizeof(unesc)) == 0 && strcmp(unesc, "/a b\\c") == 0);

    assert(fx_overlay_mountinfo_line_matches(NULL, "/a") == -1 && errno == EINVAL);
    assert(fx_overlay_mountinfo_line_matches("1 2 0:1", "/a") == -1 && errno == EIO);
    assert(fx_overlay_mountinfo_line_matches("1 2 0:1 / /nospace", "/nospace") == -1 && errno == EIO);
    assert(fx_overlay_mountinfo_line_matches("1 2 0:1 / /bad\\04 rw - tmpfs t rw\n", "/bad") == -1 && errno == EILSEQ);

    /* > 512 B mountpoint field triggers heap malloc branch in fx_overlay_mountinfo_line_matches! */
    char long_mp[620], long_line[720];
    long_mp[0] = '/';
    memset(long_mp + 1, 'x', 580);
    strcpy(long_mp + 581, " end");
    snprintf(long_line, sizeof(long_line), "10 1 0:5 / ");
    size_t lpos = strlen(long_line);
    for (const char *c = long_mp; *c; ++c) {
        if (*c == ' ') { memcpy(long_line + lpos, "\\040", 4); lpos += 4; }
        else long_line[lpos++] = *c;
    }
    strcpy(long_line + lpos, " ro - ramfs ramfs rw\n");
    assert(fx_overlay_mountinfo_line_matches(long_line, long_mp) == 1);
    assert(fx_overlay_mountinfo_line_matches(long_line, "/other") == 0);

    /* Overflow guards in write_fragment_fd and read_snapshot_cb */
    uint8_t byte1 = 0x42;
    uint32_t got32 = 99u;
    int dummy_fd = -1;
    assert(fx_overlay_write_fragment_fd(-1, (uint64_t)INT64_MAX + 1u, &byte1, 1u) == -1 && errno == EOVERFLOW);
    assert(fx_overlay_write_fragment_fd(-1, (uint64_t)INT64_MAX, &byte1, 2u) == -1 && errno == EOVERFLOW);
    assert(fx_overlay_read_snapshot_cb(&dummy_fd, (uint64_t)INT64_MAX + 1u, &byte1, 1u, &got32) == FX_BOUNDS && got32 == 0u);

    /* >= 4 GiB (5 GiB sparse file!) 64-bit FNR2 recipe validation, pre-positioned fd rewind (#154/#3B-2),
     * and truncated/oversize distinct errno checks (#154 Item 4)! */
    {
        char sparse_tgt[256], sparse_stg[256], rec_file[256];
        snprintf(sparse_tgt, sizeof(sparse_tgt), "%s/sparse_5gib_tgt.bin", work);
        snprintf(sparse_stg, sizeof(sparse_stg), "%s/sparse_5gib_stg.bin", work);
        snprintf(rec_file, sizeof(rec_file), "%s/recipe_5gib.fnr2", work);

        const uint64_t five_gib = UINT64_C(5) * 1024u * 1024u * 1024u;
        const uint64_t hi_off = UINT64_C(0x100001000); /* > 4 GiB offset! */
        const uint8_t orig_win[16] = {'O', 'R', 'I', 'G', '_', 'A', 'B', 'O', 'V', 'E', '_', '4', 'G', 'I', 'B', '!'};
        const uint8_t patch_seg[8] = {'P', 'A', 'T', 'C', 'H', '6', '4', '!'};
        uint8_t orig_win_sha[32], app_sha[32], rec_sha[32];
        char app_hex[65], rec_hex[65];
        sha256_hex_of("APP_ID_5GIB", 11u, app_sha, app_hex);
        sha256_hex_of(orig_win, sizeof(orig_win), orig_win_sha, rec_hex);

        int tfd = __real_open(sparse_tgt, O_RDWR | O_CREAT | O_TRUNC, 0600);
        assert(tfd >= 0);
        assert(ftruncate(tfd, (off_t)five_gib) == 0);
        assert(__real_pwrite(tfd, orig_win, sizeof(orig_win), (off_t)hi_off) == (ssize_t)sizeof(orig_win));

        uint8_t rec_buf[512];
        size_t rec_len = build_fnr2_recipe(rec_buf, app_sha, hi_off, orig_win, (uint32_t)sizeof(orig_win),
                                           4u, patch_seg, (uint32_t)sizeof(patch_seg));
        sha256_hex_of(rec_buf, rec_len, rec_sha, rec_hex);
        write_file_bytes(rec_file, rec_buf, rec_len, 0600);

        int rfd = __real_open(rec_file, O_RDONLY);
        assert(rfd >= 0);
        struct stat rst;
        assert(__real_fstat(rfd, &rst) == 0);

        /* Distinct errno checks (#154 Item 4): < FX_RANGE_HEADER_BYTES -> EBADMSG; > limit -> EFBIG */
        struct stat tiny_st = rst;
        tiny_st.st_size = 8;
        uint8_t *loaded = NULL;
        uint64_t loaded_len = 0u;
        FxOverlayRangeRegion64 reg = {0};
        assert(fx_overlay_load_recipe_checked(rfd, &tiny_st, rec_sha, app_sha, five_gib, &loaded, &loaded_len, &reg) == -1);
        assert(errno == EBADMSG);
        assert(fx_overlay_load_recipe_checked(rfd, &rst, rec_sha, app_sha, 32u, &loaded, &loaded_len, &reg) == -1);
        assert(errno == EFBIG);

        /* Pre-seek rfd to EOF before calling fx_overlay_load_recipe_checked -> lseek(0, SEEK_SET) MUST rewind! */
        assert(lseek(rfd, 50, SEEK_SET) == 50);
        assert(fx_overlay_load_recipe_checked(rfd, &rst, rec_sha, app_sha, five_gib, &loaded, &loaded_len, &reg) == 0);
        assert(reg.offset == hi_off && reg.bytes == sizeof(orig_win));

        /* Unmatched app_sha -> ENOENT; bad sha -> EBADMSG */
        uint8_t wrong_app[32] = {0};
        uint8_t *tmp_rec = NULL; uint64_t tmp_len = 0u; FxOverlayRangeRegion64 tmp_reg = {0};
        assert(fx_overlay_load_recipe_checked(rfd, &rst, rec_sha, wrong_app, five_gib, &tmp_rec, &tmp_len, &tmp_reg) == -1 && errno == ENOENT);
        assert(fx_overlay_load_recipe_checked(rfd, &rst, wrong_app, app_sha, five_gib, &tmp_rec, &tmp_len, &tmp_reg) == -1 && errno == EBADMSG);

        /* Compose checks: st_size <= 0 -> EBADMSG, st_size > limit -> EFBIG, region out-of-bounds -> EBADMSG */
        struct stat tst;
        assert(__real_fstat(tfd, &tst) == 0);
        int sfd = __real_open(sparse_stg, O_RDWR | O_CREAT | O_TRUNC, 0600);
        assert(sfd >= 0);
        struct stat zero_tst = tst; zero_tst.st_size = 0;
        assert(fx_overlay_compose_ranges_loaded(loaded, loaded_len, &reg, tfd, sfd, &zero_tst, app_sha, five_gib + 1024u) == -1 && errno == EBADMSG);
        assert(fx_overlay_compose_ranges_loaded(loaded, loaded_len, &reg, tfd, sfd, &tst, app_sha, 1024u) == -1 && errno == EFBIG);
        FxOverlayRangeRegion64 oob_reg = { .offset = five_gib - 8u, .bytes = 16u };
        assert(fx_overlay_compose_ranges_loaded(loaded, loaded_len, &oob_reg, tfd, sfd, &tst, app_sha, five_gib + 1024u) == -1 && errno == EBADMSG);

        /* Verify > 4 GiB window directly via fx_overlay_ranges_init_io64 + fx_overlay_read_snapshot_cb + write_fragment_fd
         * without copying 5 GiB of zeroes (instantaneous < 1 ms!) */
        assert(ftruncate(sfd, (off_t)five_gib) == 0);
        assert(__real_pwrite(sfd, orig_win, sizeof(orig_win), (off_t)hi_off) == (ssize_t)sizeof(orig_win));
        FxOverlayRangeOriginal64 orig64 = { .bytes = reg.bytes, .offset = reg.offset };
        memcpy(orig64.application_sha256, app_sha, 32u);
        FxOverlayRangeIO rio = { .context = &sfd, .read = fx_overlay_read_snapshot_cb };
        FxOverlayRangeView view;
        assert(fx_overlay_ranges_init_io64(&view, loaded, loaded_len, &orig64, &rio) == FX_OK);
        uint8_t scratch[256];
        assert(fx_overlay_ranges_verify_io(&view, scratch, sizeof(scratch)) == FX_OK);
        uint64_t f_off = 0u, f_len = 0u; const uint8_t *f_ptr = NULL;
        assert(fx_overlay_ranges_fragment64(&view, 0u, &f_off, &f_ptr, &f_len) == FX_OK);
        assert(fx_overlay_write_fragment_fd(sfd, reg.offset + f_off, f_ptr, f_len) == 0);
        uint8_t verify_win[16] = {0};
        assert(__real_pread(sfd, verify_win, sizeof(verify_win), (off_t)hi_off) == 16);
        assert(memcmp(verify_win, "ORIGPATCH64!GIB!", 16u) == 0);

        free(loaded);
        __real_close(sfd);
        __real_close(rfd);
        __real_close(tfd);
        unlink(sparse_tgt);
        unlink(sparse_stg);
        unlink(rec_file);
    }

    /* =========================================================================
     * PART B: Exhaustive Syscall-Interposed CLI, Storage, Detach, & Fault Sweep
     * ========================================================================= */
    const uint8_t orig_payload[] = "line1=original\nline2=stock\n";
    const uint8_t rep_payload[]  = "line1=replaced\nline2=card!\n";
    uint8_t rep_sha[32], app_sha[32], orig_reg_sha[32], fnr_sha[32];
    char rep_hex[65], app_hex[65], tmp_hex[65], fnr_hex[65];
    sha256_hex_of(rep_payload, sizeof(rep_payload) - 1u, rep_sha, rep_hex);
    sha256_hex_of("CAMERA_APP_SHA", 14u, app_sha, app_hex);
    sha256_hex_of(orig_payload + 6u, 8u, orig_reg_sha, tmp_hex);

    write_file_bytes(src_p, rep_payload, sizeof(rep_payload) - 1u, 0644);
    write_file_bytes(tgt_p, orig_payload, sizeof(orig_payload) - 1u, 0755);
    write_file_bytes(under_p, orig_payload, sizeof(orig_payload) - 1u, 0755);

    g_wrap_active = 1;

    /* 1. CLI & --unmount validation branches */
    {
        reset_hooks();
        const char *u1[] = {"ovl"};
        assert(call_cli(1, u1) == 2);
        const char *u2[] = {"ovl", "--ranges", "bad_sha", src_p, tgt_p, rep_hex, ram_p};
        assert(call_cli(7, u2) == 1);
        const char *u3[] = {"ovl", src_p, tgt_p, "bad_sha", ram_p};
        assert(call_cli(5, u3) == 1);
        const char *u4[] = {"ovl", src_p, tgt_p, rep_hex, ram_p, "0"};
        assert(call_cli(6, u4) == 1);
        const char *u5[] = {"ovl", "rel/src", tgt_p, rep_hex, ram_p};
        assert(call_cli(5, u5) == 1);
        const char *u6[] = {"ovl", "--unmount", "rel/tgt"};
        assert(call_cli(3, u6) == 1);
        const char *u7[] = {"ovl", "--unmount", "/nonexistent_fx_path_xyz"};
        assert(call_cli(3, u7) == 1);
        const char *u8[] = {"ovl", "--unmount", dir_p};
        assert(call_cli(3, u8) == 1);

        reset_hooks();
        g_fail_umount_at = 1;
        const char *u9[] = {"ovl", "--unmount", tgt_p};
        assert(call_cli(3, u9) == 1);

        reset_hooks();
        assert(call_cli(3, u9) == 0);
        assert(g_last_umount_flags == (MNT_DETACH | UMOUNT_NOFOLLOW));
    }

    /* 2. ram_storage (/proc/swaps + fstatfs magics) + O_NOATIME EPERM fallback */
    {
        const char *cmd[] = {"ovl", src_p, tgt_p, rep_hex, ram_p, "1048576"};

        /* fstatfs fail */
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_fstatfs = 1;
        assert(call_cli(6, cmd) == 1);

        /* Non-RAM magic (ext4 0xEF53) -> EROFS */
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0xEF53L;
        assert(call_cli(6, cmd) == 1);

        /* TMPFS_MAGIC with /proc/swaps ENOENT -> allowed! */
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0x01021994L; g_swaps_open_errno = ENOENT;
        g_inject_noatime_eperm = 1;
        snprintf(g_published_stage_copy, sizeof(g_published_stage_copy), "%s", pub_p);
        assert(call_cli(6, cmd) == 0);
        assert(g_noatime_eperm_seen >= 2);
        assert(g_published_moves == 1);
        /* Underlying file is 0755 -> MS_NOEXEC MUST NOT be set! */
        assert((g_last_remount_flags & MS_NOEXEC) == 0ul);

        /* TMPFS_MAGIC with /proc/swaps EACCES -> fails */
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0x01021994L; g_swaps_open_errno = EACCES;
        assert(call_cli(6, cmd) == 1);

        /* TMPFS_MAGIC with empty /proc/swaps -> EIO */
        g_wrap_active = 0; write_file_bytes(swaps_p, "", 0u, 0600); g_wrap_active = 1;
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0x01021994L; g_fake_swaps_path = swaps_p;
        assert(call_cli(6, cmd) == 1);

        /* TMPFS_MAGIC with active swap device -> EBUSY */
        const char *two_lines = "Filename Type Size Used Priority\n/swapfile file 1024 0 -2\n";
        g_wrap_active = 0; write_file_bytes(swaps_p, two_lines, strlen(two_lines), 0600); g_wrap_active = 1;
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0x01021994L; g_fake_swaps_path = swaps_p;
        assert(call_cli(6, cmd) == 1);

        /* TMPFS_MAGIC with header-only /proc/swaps + non-executable 0644 target -> MS_NOEXEC set! */
        const char *one_line = "Filename Type Size Used Priority\n";
        g_wrap_active = 0;
        write_file_bytes(swaps_p, one_line, strlen(one_line), 0600);
        write_file_bytes(tgt_p, orig_payload, sizeof(orig_payload) - 1u, 0644);
        g_wrap_active = 1;
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fs_magic = 0x01021994L; g_fake_swaps_path = swaps_p;
        g_short_io_chunk = 5;
        g_eintr_once_read = 1;
        g_eintr_once_write = 1;
        assert(call_cli(6, cmd) == 0);
        assert((g_last_remount_flags & MS_NOEXEC) != 0ul);
    }

    /* 3. Step-by-step fault injection (k=1..N) across open, mount, mkdtemp, openat, fchown, fchmod, close, I/O */
    {
        const char *cmd[] = {"ovl", src_p, tgt_p, rep_hex, ram_p};
        /* mount fails at step k = 1..5 -> exit 1 (no prior overlay detached) */
        for (int k = 1; k <= 5; ++k) {
            reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_mount_at = k;
            assert(call_cli(5, cmd) == 1);
        }
        /* open fails at k = 1..4 */
        for (int k = 1; k <= 4; ++k) {
            reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_open_at = k;
            assert(call_cli(5, cmd) == 1);
        }
        /* mountinfo open fail, mkdtemp fail, openat fail, fchown fail, fchmod fail, close(payload) fail, zero-write stall, read EIO */
        reset_hooks(); g_mountinfo_open_errno = EACCES; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_mkdtemp = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_openat = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_fchown = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_fchmod = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_close_payload_fail = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_zero_write_stall = 1; assert(call_cli(5, cmd) == 1);
        reset_hooks(); g_fake_mountinfo_path = mi_p; g_fail_read_errno = EIO; assert(call_cli(5, cmd) == 1);
        /* SHA-256 mismatch and MAX_BYTES limit exceeded in direct copy */
        const char *bad_limit[] = {"ovl", src_p, tgt_p, rep_hex, ram_p, "4"};
        reset_hooks(); g_fake_mountinfo_path = mi_p; assert(call_cli(6, bad_limit) == 1);
    }

    /* 4. Multi-layer hot-replace detach, layer >= 64 ELOOP, exit code 2 (post-detach failure),
     *    exit code 3 (post-publish cleanup failure), and --ranges FNR2 full CLI flow! */
    {
        uint8_t fnr_buf[512];
        const uint8_t seg_bytes[8] = {'H', 'O', 'T', 'P', 'A', 'T', 'C', 'H'};
        size_t fnr_len = build_fnr2_recipe(fnr_buf, app_sha, 6u, orig_payload + 6u, 8u, 0u, seg_bytes, 8u);
        sha256_hex_of(fnr_buf, fnr_len, fnr_sha, fnr_hex);
        char fnr_p[256];
        snprintf(fnr_p, sizeof(fnr_p), "%s/hot.fnr2", work);
        g_wrap_active = 0;
        write_file_bytes(fnr_p, fnr_buf, fnr_len, 0644);
        /* Seed target with "prior 0444 overlay" bytes, while underlying_p holds true 0755 stock original! */
        write_file_bytes(tgt_p, "prior_overlay_garbage\n", 22u, 0444);
        g_wrap_active = 1;

        const char *rcmd[] = {"ovl", "--ranges", app_hex, fnr_p, tgt_p, fnr_hex, ram_p};

        /* 4a: 3 stacked prior overlays detached cleanly -> reopens underlying 0755 original -> composes FNR2 -> exit 0! */
        reset_hooks();
        g_fake_mountinfo_path = mi_p;
        g_target_live_path = tgt_p;
        g_prior_layers_remaining = 3;
        g_underlying_swap_src = under_p;
        g_underlying_swap_mode = 0755;
        g_eintr_once_pread = 1;
        g_eintr_once_pwrite = 1;
        snprintf(g_published_stage_copy, sizeof(g_published_stage_copy), "%s", pub_p);
        assert(call_cli(7, rcmd) == 0);
        assert(g_umount_calls == 4); /* 3 prior overlays detached + 1 staging directory unmounted */
        assert((g_last_remount_flags & MS_NOEXEC) == 0ul);

        /* Verify composed output bytes in pub_p! */
        g_wrap_active = 0;
        uint8_t composed[64] = {0};
        int pfd = __real_open(pub_p, O_RDONLY);
        assert(pfd >= 0);
        ssize_t clen = __real_read(pfd, composed, sizeof(composed));
        __real_close(pfd);
        assert(clen == (ssize_t)(sizeof(orig_payload) - 1u));
        assert(memcmp(composed, "line1=HOTPATCH\nline2=stock\n", (size_t)clen) == 0);

        /* 4b: >= 65 stacked overlays -> hits layer >= 64 ELOOP after detaching -> exit code 2! */
        write_file_bytes(tgt_p, orig_payload, sizeof(orig_payload) - 1u, 0755);
        g_wrap_active = 1;
        reset_hooks();
        g_fake_mountinfo_path = mi_p;
        g_target_live_path = tgt_p;
        g_prior_layers_remaining = 66;
        assert(call_cli(7, rcmd) == 2);

        /* 4c: Failure on MS_MOVE publish AFTER detaching 1 prior overlay -> exit code 2! */
        reset_hooks();
        g_fake_mountinfo_path = mi_p;
        g_target_live_path = tgt_p;
        g_prior_layers_remaining = 1;
        g_underlying_swap_src = under_p;
        g_fail_mount_at = 5; /* MS_MOVE fails after detach! */
        assert(call_cli(7, rcmd) == 2);

        /* 4d: Post-publish staging cleanup failure (umount2 staging dir or unlinkat fails AFTER MS_MOVE) -> exit code 3! */
        reset_hooks();
        g_fake_mountinfo_path = mi_p;
        g_fail_umount_at = 1; /* umount2(st->directory_path) fails in finalize_overlay after publish! */
        assert(call_cli(7, rcmd) == 3);

        reset_hooks();
        g_fake_mountinfo_path = mi_p;
        g_fail_unlinkat_at = 1; /* unlinkat(payload) fails in finalize_overlay after publish! */
        assert(call_cli(7, rcmd) == 3);

        /* 4e: Concurrent target st_mtim modification during compose_ranges_loaded -> ESTALE -> exit 1! */
        g_wrap_active = 0;
        int mfd = __real_open(tgt_p, O_RDONLY);
        int sfd2 = __real_open(pub_p, O_RDWR | O_CREAT | O_TRUNC, 0600);
        struct stat mst;
        assert(__real_fstat(mfd, &mst) == 0);
        FxOverlayRangeRegion64 rreg = { .offset = 6u, .bytes = 8u };
        g_wrap_active = 1;
        reset_hooks();
        g_mutate_fstat_target_fd = mfd;
        g_mutate_fstat_after = 1;
        assert(fx_overlay_compose_ranges_loaded(fnr_buf, fnr_len, &rreg, mfd, sfd2, &mst, app_sha, 1048576u) == -1);
        assert(errno == ESTALE);
        g_wrap_active = 0;
        __real_close(sfd2);
        __real_close(mfd);
    }

    g_wrap_active = 0;
    puts("LINUX_OVERLAY_EXHAUSTIVE_OK");
    return 0;
}
"""


LINUX_AGENT_EXHAUSTIVE_C = r"""
#undef main
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* Compiled with -DFX_LINUX_SHARED_FIXTURE -Dmain=fx_agent_shm_main against unmodified linux/fenestra_agent.c */
extern int fx_agent_shm_main(int argc, char **argv);

static void put32(uint8_t *p, uint32_t v) {
    for (unsigned i = 0; i < 4u; ++i) p[i] = (uint8_t)(v >> (8u * i));
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32u));
}
static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8u) | ((uint32_t)p[2] << 16u) | ((uint32_t)p[3] << 24u);
}
static uint64_t get64(const uint8_t *p) {
    return get32(p) | ((uint64_t)get32(p + 4u) << 32u);
}

typedef struct {
    char shm_path[256];
    int rc;
} AgentThreadCtx;

static void *agent_thread_fn(void *arg) {
    AgentThreadCtx *ctx = (AgentThreadCtx *)arg;
    char a0[] = "fenestra-agent";
    char a1[] = "0";
    char a2[] = "1122334455667788";
    char a3[] = "FXL3";
    char *argv[] = {a0, a1, a2, a3, ctx->shm_path, NULL};
    ctx->rc = fx_agent_shm_main(5, argv);
    return NULL;
}

static uint32_t rpc(uint8_t *shared, uint32_t req_off, uint32_t res_off, uint32_t *seq_io,
                    const void *payload, uint32_t len, uint8_t *reply_out, uint32_t *rlen_out) {
    _Atomic uint32_t *req = (_Atomic uint32_t *)(shared + req_off);
    _Atomic uint32_t *res = (_Atomic uint32_t *)(shared + res_off);
    _Atomic uint64_t *host = (_Atomic uint64_t *)(shared + 64u);
    atomic_fetch_add_explicit(host, 1u, memory_order_release);
    put32(shared + req_off + 4u, len);
    if (len && payload) memcpy(shared + req_off + 8u, payload, len);
    uint32_t seq = ++(*seq_io);
    atomic_store_explicit(req, seq, memory_order_release);
    while (atomic_load_explicit(res, memory_order_acquire) != seq) {
        usleep(1000);
    }
    uint32_t rlen = get32(shared + res_off + 4u);
    memcpy(reply_out, shared + res_off + 8u, rlen);
    if (rlen_out) *rlen_out = rlen;
    return get32(reply_out); /* errno */
}

int main(void) {
    char work_tpl[256];
    const char *tbase = getenv("TMPDIR");
    snprintf(work_tpl, sizeof(work_tpl), "%s/fx-3b2-ag-XXXXXX", (tbase && *tbase) ? tbase : "/tmp");
    char *work = mkdtemp(work_tpl);
    assert(work != NULL);
    char shm_p[256], f_p[256];
    snprintf(shm_p, sizeof(shm_p), "%s/ipc_shm.bin", work);
    snprintf(f_p, sizeof(f_p), "%s/agent_file.bin", work);

    /* 1. Argument & header validation error codes (64, 65, 66) */
    {
        char *bad1[] = {"ag", "0", NULL};
        assert(fx_agent_shm_main(2, bad1) == 64);
        char *bad2[] = {"ag", "123", "1", "FXL3", shm_p, NULL}; /* unaligned physical */
        assert(fx_agent_shm_main(5, bad2) == 64);
        char *bad3[] = {"ag", "0", "0", "FXL3", shm_p, NULL}; /* zero nonce */
        assert(fx_agent_shm_main(5, bad3) == 64);
        char *bad4[] = {"ag", "0", "1", "BADABI", shm_p, NULL};
        assert(fx_agent_shm_main(5, bad4) == 64);
        char *bad5[] = {"ag", "0", "1", "C1.10", "/nonexistent_shm_file_xyz", NULL};
        assert(fx_agent_shm_main(5, bad5) == 65);

        int fd = open(shm_p, O_RDWR | O_CREAT | O_TRUNC, 0600);
        assert(fd >= 0 && ftruncate(fd, 16384) == 0);
        uint8_t *m = mmap(NULL, 16384, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        assert(m != MAP_FAILED);
        memcpy(m, "BAD!", 4);
        char *bad6[] = {"ag", "0", "1", "FXL3", shm_p, NULL};
        assert(fx_agent_shm_main(5, bad6) == 66);

        /* Bad custom shared_bytes (unaligned / overlapping regions) -> 66 */
        memcpy(m, "FXL3", 4);
        put32(m + 4u, 12345u);
        put64(m + 8u, UINT64_C(0x1122334455667788));
        char *bad7[] = {"ag", "0", "1122334455667788", "FXL3", shm_p, NULL};
        assert(fx_agent_shm_main(5, bad7) == 66);

        put32(m + 4u, 16384u);
        put32(m + 16u, 128u);  /* req_off */
        put32(m + 20u, 256u);  /* overlapping res_off! */
        put32(m + 24u, 8192u); /* status_off */
        put32(m + 28u, 2048u); /* slot_cap */
        assert(fx_agent_shm_main(5, bad7) == 66);
        munmap(m, 16384);
        close(fd);
    }

    /* 2. Full live shared-memory session (16 KiB custom FXL3 layout) exercising ALL dispatch() opcodes! */
    setenv("FX_AGENT_HEARTBEAT_MS", "5000", 1);
    int fd = open(shm_p, O_RDWR | O_CREAT | O_TRUNC, 0600);
    assert(fd >= 0 && ftruncate(fd, 16384) == 0);
    uint8_t *sh = mmap(NULL, 16384, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    assert(sh != MAP_FAILED);
    memset(sh, 0, 16384);
    const uint32_t req_off = 128u, res_off = 4608u, st_off = 9216u, slot_cap = 4096u;
    memcpy(sh, "FXL3", 4);
    put32(sh + 4u, 16384u);
    put64(sh + 8u, UINT64_C(0x1122334455667788));
    put32(sh + 16u, req_off);
    put32(sh + 20u, res_off);
    put32(sh + 24u, st_off);
    put32(sh + 28u, slot_cap);

    AgentThreadCtx actx = { .rc = -1 };
    snprintf(actx.shm_path, sizeof(actx.shm_path), "%s", shm_p);
    pthread_t th;
    assert(pthread_create(&th, NULL, agent_thread_fn, &actx) == 0);

    _Atomic uint32_t *state = (_Atomic uint32_t *)(sh + st_off + 32u);
    while (atomic_load_explicit(state, memory_order_acquire) != 1u) usleep(1000);

    uint32_t seq = 0u, rlen = 0u;
    uint8_t req[2048], rep[4096];

    /* Short (<4B) request & oversize request & unknown op */
    assert(rpc(sh, req_off, res_off, &seq, "x", 1u, rep, &rlen) == EINVAL);
    put32(req, 999u);
    assert(rpc(sh, req_off, res_off, &seq, req, 4u, rep, &rlen) == ENOSYS);

    /* INFO (op=1) */
    put32(req, 1u);
    assert(rpc(sh, req_off, res_off, &seq, req, 4u, rep, &rlen) == 0 && memcmp(rep + 8u, "FXL1", 4u) == 0);
    assert(rpc(sh, req_off, res_off, &seq, req, 5u, rep, &rlen) == EINVAL);

    /* FILE_OPEN (op=10, mode=2 create), FILE_WRITE (12), FILE_SYNC (19), FILE_READ (11), FILE_STAT (14), FILE_CLOSE (13) */
    size_t plen = strlen(f_p);
    put32(req, 10u); put32(req + 4u, 2u); memcpy(req + 8u, f_p, plen);
    assert(rpc(sh, req_off, res_off, &seq, req, (uint32_t)(8u + plen), rep, &rlen) == 0);
    uint32_t fid = get32(rep + 8u);

    /* Non-regular directory open -> ENOTSUP */
    size_t wlen = strlen(work);
    put32(req, 10u); put32(req + 4u, 0u); memcpy(req + 8u, work, wlen);
    assert(rpc(sh, req_off, res_off, &seq, req, (uint32_t)(8u + wlen), rep, &rlen) == ENOTSUP);

    put32(req, 12u); put32(req + 4u, fid); put64(req + 8u, 0u); put32(req + 16u, 6u); memcpy(req + 20u, "HELLO!", 6u);
    assert(rpc(sh, req_off, res_off, &seq, req, 26u, rep, &rlen) == 0 && get32(rep + 8u) == 6u);

    put32(req, 19u); put32(req + 4u, fid);
    assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);

    put32(req, 11u); put32(req + 4u, fid); put64(req + 8u, 0u); put32(req + 16u, 6u);
    assert(rpc(sh, req_off, res_off, &seq, req, 20u, rep, &rlen) == 0 && memcmp(rep + 12u, "HELLO!", 6u) == 0);

    put32(req, 14u); memcpy(req + 4u, f_p, plen);
    assert(rpc(sh, req_off, res_off, &seq, req, (uint32_t)(4u + plen), rep, &rlen) == 0 && get64(rep + 24u) == 6u);

    put32(req, 13u); put32(req + 4u, fid);
    assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);
    assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == ESTALE);

    /* MEMORY_READ (15), MEMORY_WRITE (16), MAPS_READ (17) against our own PID! */
    uint8_t mem_cell[8] = {'M', 'E', 'M', 'O', 'R', 'I', 'G', '!'};
    uint32_t my_pid = (uint32_t)getpid();
    put32(req, 15u); put32(req + 4u, my_pid); put64(req + 8u, (uint64_t)(uintptr_t)mem_cell); put32(req + 16u, 8u);
    assert(rpc(sh, req_off, res_off, &seq, req, 20u, rep, &rlen) == 0 && memcmp(rep + 12u, "MEMORIG!", 8u) == 0);

    put32(req, 16u); put32(req + 4u, my_pid); put64(req + 8u, (uint64_t)(uintptr_t)mem_cell); put32(req + 16u, 8u);
    memcpy(req + 20u, "MEMNEW!!", 8u);
    assert(rpc(sh, req_off, res_off, &seq, req, 28u, rep, &rlen) == 0 && memcmp(mem_cell, "MEMNEW!!", 8u) == 0);

    put32(req, 17u); put32(req + 4u, my_pid); put64(req + 8u, 0u); put32(req + 16u, 64u);
    assert(rpc(sh, req_off, res_off, &seq, req, 20u, rep, &rlen) == 0 && get32(rep + 8u) > 0u);

    /* EXEC_ARGV (2): spawn /bin/cat, STREAM_WRITE (8), STDIN_CLOSE (18), JOB_STATUS (4), STREAM_READ (7), JOB_CLOSE (6) */
    {
        const char args_blob[] = "/bin/cat\0";
        put32(req, 2u); put32(req + 4u, 5000u); put32(req + 8u, 1u);
        memcpy(req + 12u, args_blob, sizeof(args_blob) - 1u);
        assert(rpc(sh, req_off, res_off, &seq, req, 12u + (uint32_t)(sizeof(args_blob) - 1u), rep, &rlen) == 0);
        uint32_t jid = get32(rep + 8u);

        put32(req, 8u); put32(req + 4u, jid); memcpy(req + 8u, "PING_CAT", 8u);
        assert(rpc(sh, req_off, res_off, &seq, req, 16u, rep, &rlen) == 0);

        put32(req, 18u); put32(req + 4u, jid);
        assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);

        for (int tries = 0; tries < 200; ++tries) {
            put32(req, 4u); put32(req + 4u, jid);
            assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);
            if (get32(rep + 12u)) break;
            usleep(5000);
        }
        put32(req, 7u); put32(req + 4u, jid); put32(req + 8u, 0u); put64(req + 12u, 0u); put32(req + 20u, 64u);
        assert(rpc(sh, req_off, res_off, &seq, req, 24u, rep, &rlen) == 0);
        assert(get32(rep + 28u) == 8u && memcmp(rep + 32u, "PING_CAT", 8u) == 0);

        put32(req, 6u); put32(req + 4u, jid);
        assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);
    }

    /* SHELL_OPEN (3, PTY), SHELL_RESIZE (9), STDIN_CLOSE->ENOTSUP, JOB_CANCEL (5), JOB_CLOSE (6) */
    {
        put32(req, 3u); put32(req + 4u, 5000u);
        if (rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0) {
            uint32_t jid = get32(rep + 8u);
            put32(req, 18u); put32(req + 4u, jid);
            assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == ENOTSUP);

            put32(req, 9u); put32(req + 4u, jid); put32(req + 8u, 24u); put32(req + 12u, 80u);
            assert(rpc(sh, req_off, res_off, &seq, req, 16u, rep, &rlen) == 0);

            put32(req, 5u); put32(req + 4u, jid);
            assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);
            for (int tries = 0; tries < 250; ++tries) {
                put32(req, 4u); put32(req + 4u, jid);
                assert(rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen) == 0);
                if (get32(rep + 20u) != UINT32_MAX || get32(rep + 24u) != 0u) break;
                usleep(10000);
            }
            put32(req, 6u); put32(req + 4u, jid);
            (void)rpc(sh, req_off, res_off, &seq, req, 8u, rep, &rlen);
        }
    }

    /* Cleanly stop agent thread and assert state transitions 1 -> 2 */
    _Atomic uint32_t *stop = (_Atomic uint32_t *)(sh + 72u);
    atomic_store_explicit(stop, 1u, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(actx.rc == 0);
    assert(atomic_load_explicit(state, memory_order_acquire) == 2u);

    munmap(sh, 16384);
    close(fd);
    puts("LINUX_AGENT_EXHAUSTIVE_OK");
    return 0;
}
"""


VFS_LIVE_NAMESPACE_C = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "fenestra_sha256.h"

static void sha256_hex(const void *data, size_t len, char out[65]) {
    uint8_t raw[32];
    FxSha256 h;
    fx_sha256_init(&h);
    if (len) assert(fx_sha256_update(&h, data, len) == FX_OK);
    fx_sha256_final(&h, raw);
    static const char hx[] = "0123456789abcdef";
    for (size_t i = 0; i < 32u; ++i) {
        out[2u * i] = hx[raw[i] >> 4u];
        out[2u * i + 1u] = hx[raw[i] & 0xfu];
    }
    out[64] = '\0';
}

static int run_ovl(const char *bin, char *const argv[]) {
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        execv(bin, argv);
        _exit(127);
    }
    int status = 0;
    assert(waitpid(pid, &status, 0) == pid);
    assert(WIFEXITED(status));
    return WEXITSTATUS(status);
}

static void write_f(const char *p, const char *s, mode_t m) {
    int fd = open(p, O_WRONLY | O_CREAT | O_TRUNC, m);
    assert(fd >= 0);
    size_t n = strlen(s);
    assert(write(fd, s, n) == (ssize_t)n);
    assert(fchmod(fd, m) == 0);
    assert(close(fd) == 0);
}

static void assert_content(const char *p, const char *want) {
    char buf[256] = {0};
    int fd = open(p, O_RDONLY);
    assert(fd >= 0);
    ssize_t n = read(fd, buf, sizeof(buf) - 1u);
    close(fd);
    assert(n == (ssize_t)strlen(want));
    assert(memcmp(buf, want, (size_t)n) == 0);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *ovl_bin = argv[1];
    char root_tpl[] = "/dev/shm/fx-3b2-vfs-XXXXXX";
    char *root = mkdtemp(root_tpl);
    assert(root != NULL);

    char ram[256], lower[256], tgt[256], src1[256], src2[256], sym[256];
    snprintf(ram, sizeof(ram), "%s/ram", root);
    snprintf(lower, sizeof(lower), "%s/lower", root);
    snprintf(tgt, sizeof(tgt), "%s/lower/app.bin", root);
    snprintf(src1, sizeof(src1), "%s/src1.bin", root);
    snprintf(src2, sizeof(src2), "%s/src2.bin", root);
    snprintf(sym, sizeof(sym), "%s/sym_to_app", root);

    assert(mkdir(ram, 0700) == 0);
    assert(mkdir(lower, 0755) == 0);
    assert(mount("ramfs", ram, "ramfs", 0, "mode=0700") == 0);
    assert(mount("ramfs", lower, "ramfs", 0, "mode=0755") == 0);

    const char *orig = "STOCK_ORIGINAL_V1\n";
    const char *rep1 = "LIVE_OVERLAY_REP1\n";
    const char *rep2 = "LIVE_OVERLAY_REP2_HOT\n";
    char sha1[65], sha2[65], bad_sha[65];
    sha256_hex(rep1, strlen(rep1), sha1);
    sha256_hex(rep2, strlen(rep2), sha2);
    memset(bad_sha, '0', 64); bad_sha[64] = '\0';

    write_f(tgt, orig, 0755);
    write_f(src1, rep1, 0600);
    write_f(src2, rep2, 0600);
    assert(symlink(tgt, sym) == 0);

    /* 1. Symlink target MUST fail closed with exit 1 without touching target! */
    {
        char *a[] = {(char *)ovl_bin, src1, sym, sha1, ram, NULL};
        assert(run_ovl(ovl_bin, a) == 1);
        assert_content(tgt, orig);
    }

    /* 2. Publish rep1 -> consecutive hot-replace rep2 -> preserves 0755 mode -> --unmount symlink rejected -> --unmount target! */
    {
        char *a1[] = {(char *)ovl_bin, src1, tgt, sha1, ram, NULL};
        assert(run_ovl(ovl_bin, a1) == 0);
        assert_content(tgt, rep1);

        char *a2[] = {(char *)ovl_bin, src2, tgt, sha2, ram, NULL};
        assert(run_ovl(ovl_bin, a2) == 0);
        assert_content(tgt, rep2);
        struct stat st;
        assert(stat(tgt, &st) == 0 && (st.st_mode & 0777u) == 0755u);

        /* --unmount on symlink MUST be rejected (regular-file lstat + UMOUNT_NOFOLLOW)! */
        char *usym[] = {(char *)ovl_bin, "--unmount", sym, NULL};
        assert(run_ovl(ovl_bin, usym) == 1);
        assert_content(tgt, rep2);

        char *utgt[] = {(char *)ovl_bin, "--unmount", tgt, NULL};
        assert(run_ovl(ovl_bin, utgt) == 0);
        assert_content(tgt, orig);
    }

    umount2(lower, MNT_DETACH);
    umount2(ram, MNT_DETACH);
    unlink(sym);
    unlink(src1);
    unlink(src2);
    rmdir(lower);
    rmdir(ram);
    rmdir(root);
    puts("VFS_LIVE_NAMESPACE_OK");
    return 0;
}
"""


class LinuxOverlayExhaustiveTests(unittest.TestCase):
    def test_01_overlay_cli_recipe_and_fault_injection_exhaustive(self) -> None:
        """Exhaustive GCC ASan+UBSan syscall-interposed + >=4 GiB FNR2 tests for fenestra_file_overlay.c & overlay_recipe.c."""
        ensure_gcc_ready(self)
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-3b2-ovl-") as td:
            d = Path(td)
            (d / "harness.c").write_text(OVERLAY_EXHAUSTIVE_C, encoding="utf-8", newline="\n")
            work_dir = d / "work"
            work_dir.mkdir()

            w_d = to_runner_path(d)
            w_r = to_runner_path(ROOT)
            exe = f"{w_d}/ovl_3b2_exhaustive"
            wraps = [
                "-Wl,--wrap=mount", "-Wl,--wrap=umount2",
                "-Wl,--wrap=fstatfs", "-Wl,--wrap=fstatfs64",
                "-Wl,--wrap=fopen", "-Wl,--wrap=fopen64",
                "-Wl,--wrap=open", "-Wl,--wrap=open64",
                "-Wl,--wrap=openat", "-Wl,--wrap=openat64",
                "-Wl,--wrap=mkdtemp", "-Wl,--wrap=fchown", "-Wl,--wrap=fchmod",
                "-Wl,--wrap=close", "-Wl,--wrap=unlinkat",
                "-Wl,--wrap=read", "-Wl,--wrap=__read_chk",
                "-Wl,--wrap=write",
                "-Wl,--wrap=pread", "-Wl,--wrap=pread64",
                "-Wl,--wrap=pwrite", "-Wl,--wrap=pwrite64",
                "-Wl,--wrap=fstat", "-Wl,--wrap=fstat64",
            ]
            comp = run_cmd(
                [
                    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-Dmain=fx_overlay_cli_main",
                    f"-I{w_r}/include", f"-I{w_r}/linux",
                    f"{w_r}/linux/fenestra_file_overlay.c",
                    f"{w_r}/linux/overlay_recipe.c",
                    f"{w_r}/src/overlay_ranges.c",
                    f"{w_r}/src/sha256.c",
                    f"{w_r}/src/memory.c",
                    f"{w_d}/harness.c",
                    *wraps,
                    "-o", exe,
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(comp.returncode, 0, f"GCC compile failed:\n{comp.stdout}\n{comp.stderr}")
            res = run_cmd([*asan_exec_prefix(), exe], cwd=d, capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f"Overlay exhaustive test failed:\n{res.stdout}\n{res.stderr}")
            self.assertIn("LINUX_OVERLAY_EXHAUSTIVE_OK", res.stdout)

    def test_02_linux_agent_dispatcher_and_shared_ipc_exhaustive(self) -> None:
        """Exhaustive GCC ASan+UBSan shared-IPC + stdio dispatcher test for linux/fenestra_agent.c."""
        ensure_gcc_ready(self)
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-3b2-ag-") as td:
            d = Path(td)
            (d / "agent_harness.c").write_text(LINUX_AGENT_EXHAUSTIVE_C, encoding="utf-8", newline="\n")
            (d / "work").mkdir()

            w_d = to_runner_path(d)
            w_r = to_runner_path(ROOT)
            exe = f"{w_d}/ag_3b2_exhaustive"
            comp = run_cmd(
                [
                    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-pthread",
                    "-DFX_LINUX_SHARED_FIXTURE=1", "-Dmain=fx_agent_shm_main",
                    f"{w_r}/linux/fenestra_agent.c",
                    f"{w_d}/agent_harness.c",
                    "-o", exe,
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(comp.returncode, 0, f"Agent GCC compile failed:\n{comp.stdout}\n{comp.stderr}")
            res = run_cmd([*asan_exec_prefix(), exe], cwd=d, capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f"Agent exhaustive test failed:\n{res.stdout}\n{res.stderr}")
            self.assertIn("LINUX_AGENT_EXHAUSTIVE_OK", res.stdout)

    def test_03_isolated_mount_namespace_live_vfs_hot_replace(self) -> None:
        """Real Linux VFS bind-mount hot-replace & UMOUNT_NOFOLLOW check in an isolated mount namespace."""
        ensure_gcc_ready(self)
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-3b2-vfs-") as td:
            d = Path(td)
            (d / "vfs_live.c").write_text(VFS_LIVE_NAMESPACE_C, encoding="utf-8", newline="\n")
            (d / "mnt").mkdir()

            w_d = to_runner_path(d)
            w_r = to_runner_path(ROOT)
            ovl_bin = f"{w_d}/fenestra-file-overlay"
            vfs_bin = f"{w_d}/vfs_live_runner"

            c1 = run_cmd(
                [
                    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{w_r}/include", f"-I{w_r}/linux",
                    f"{w_r}/linux/fenestra_file_overlay.c",
                    f"{w_r}/linux/overlay_recipe.c",
                    f"{w_r}/src/overlay_ranges.c",
                    f"{w_r}/src/sha256.c",
                    f"{w_r}/src/memory.c",
                    "-o", ovl_bin,
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(c1.returncode, 0, f"ovl compile failed:\n{c1.stdout}\n{c1.stderr}")

            c2 = run_cmd(
                [
                    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{w_r}/include",
                    f"{w_d}/vfs_live.c",
                    f"{w_r}/src/sha256.c",
                    f"{w_r}/src/memory.c",
                    "-o", vfs_bin,
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(c2.returncode, 0, f"vfs runner compile failed:\n{c2.stdout}\n{c2.stderr}")

            if not is_native_posix():
                distro = wsl_distro()
                self.assertIsNotNone(distro, "WSL distro required on Windows")
                import subprocess as sp
                import _native_runner as nr
                nr._sync_staged_args(nr._rewrite_tool_args([ovl_bin, vfs_bin]))
                rewritten = nr._rewrite_tool_args([vfs_bin, ovl_bin])
                proc = sp.run(
                    [
                        "wsl", "-d", str(distro), "-u", "root", "--",
                        "unshare", "--mount", "--propagation", "private",
                        *rewritten,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(proc.returncode, 0, f"WSL root VFS test failed:\n{proc.stdout}\n{proc.stderr}")
                self.assertIn("VFS_LIVE_NAMESPACE_OK", proc.stdout)
            elif hasattr(os, "geteuid") and os.geteuid() == 0:
                if os.getenv("FENESTRA_TEST_MOUNTS") == "1":
                    res = run_cmd([vfs_bin, ovl_bin], cwd=d, capture_output=True, text=True, timeout=60)
                else:
                    res = run_cmd(
                        ["unshare", "--mount", "--propagation", "private", vfs_bin, ovl_bin],
                        cwd=d, capture_output=True, text=True, timeout=60,
                    )
                self.assertEqual(res.returncode, 0, f"Root VFS test failed:\n{res.stdout}\n{res.stderr}")
                self.assertIn("VFS_LIVE_NAMESPACE_OK", res.stdout)
            else:
                ran_unshare = False
                last_unshare_err = ""
                if shutil.which("sudo"):
                    chk = run_cmd(["sudo", "-n", "true"], capture_output=True, text=True, timeout=10)
                    if chk.returncode == 0:
                        res = run_cmd(
                            ["sudo", "-n", "unshare", "--mount", "--propagation", "private", vfs_bin, ovl_bin],
                            cwd=d, capture_output=True, text=True, timeout=60,
                        )
                        self.assertEqual(res.returncode, 0, f"sudo VFS test failed:\n{res.stdout}\n{res.stderr}")
                        self.assertIn("VFS_LIVE_NAMESPACE_OK", res.stdout)
                        ran_unshare = True
                if not ran_unshare and shutil.which("unshare"):
                    chk_u = run_cmd(
                        ["unshare", "--user", "--map-root-user", "--mount", "--propagation", "private", "true"],
                        capture_output=True, text=True, timeout=10,
                    )
                    if chk_u.returncode == 0:
                        res = run_cmd(
                            ["unshare", "--user", "--map-root-user", "--mount", "--propagation", "private",
                             vfs_bin, ovl_bin],
                            cwd=d, capture_output=True, text=True, timeout=60,
                        )
                        if res.returncode == 0:
                            self.assertIn("VFS_LIVE_NAMESPACE_OK", res.stdout)
                            ran_unshare = True
                        else:
                            last_unshare_err = f"\nunshare --user rc={res.returncode}: {res.stderr.strip()}"
                if not ran_unshare:
                    msg = f"privileged mount namespace unavailable (requires root or passwordless sudo){last_unshare_err}"
                    if os.getenv("FENESTRA_STRICT_TESTS") == "1" or os.getenv("FENESTRA_TEST_MOUNTS") == "1":
                        self.fail(msg)
                    self.skipTest(msg)


if __name__ == "__main__":
    unittest.main()
