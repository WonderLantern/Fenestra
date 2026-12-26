"""Portable regression tests for Stage-1 Persistence & Storage fixes (Waves 2A, 2B, 3A, 3B)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _run_host_c(tc: unittest.TestCase, sources: list[str], code: str, *, extra_flags: list[str] | None = None) -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('host C compiler unavailable')
        tc.skipTest('host C compiler unavailable')
    tmp_root = os.environ.get('FENESTRA_TMP_DIR') or None
    if tmp_root:
        Path(tmp_root).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fenestra-s1-persist-', dir=tmp_root) as tmp:
        td = Path(tmp)
        src = td / 'test_driver.c'
        exe = td / ('test_driver.exe' if os.name == 'nt' else 'test_driver')
        src.write_text(code, encoding='utf-8')
        san_flags = []
        if 'clang' in Path(cc).name.lower():
            san_flags = ['-fsanitize=undefined', '-fsanitize-trap=undefined']
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            *san_flags,
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            *(extra_flags or []),
            str(src), *[str(ROOT / s) for s in sources],
            '-o', str(exe),
        ]
        comp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        if comp.returncode != 0:
            raise AssertionError(f'C compile failed ({comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
        run = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            raise AssertionError(f'C test failed ({run.returncode}):\nstdout={run.stdout}\nstderr={run.stderr}')
        return run.stdout


class Stage1PersistIoTests(unittest.TestCase):
    def test_wave2a_r15_01_startup_uncertain_commit_reconciles_on_reverse_toggle(self) -> None:
        """Wave 2A (R15-01 / R342): uncertain slot write must never allow no-op FX_OK on reverse toggle."""
        code = r'''
#include "fenestra_startup.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    uint8_t data[3][64];
    uint32_t present[3];
    uint32_t call;
    uint32_t fail_call;
    uint32_t create_calls;
} MockCard;

static FxResult m_read(void *ctx, uint32_t id, uint8_t *out, uint32_t cap, uint32_t *n) {
    MockCard *c = (MockCard *)ctx;
    if (id >= 3u || cap < 64u) return FX_ARGUMENT;
    ++c->call;
    if (c->call == c->fail_call) return FX_IO;
    if (!c->present[id]) return FX_EMPTY;
    memcpy(out, c->data[id], 64u);
    *n = 64u;
    return FX_OK;
}

static FxResult m_create(void *ctx, uint32_t id, const uint8_t *in, uint32_t n) {
    MockCard *c = (MockCard *)ctx;
    if (id >= 3u || n != 64u) return FX_ARGUMENT;
    ++c->call;
    if (c->call == c->fail_call) return FX_IO;
    if (c->present[id]) return FX_IO;
    memcpy(c->data[id], in, 64u);
    c->present[id] = 1u;
    ++c->create_calls;
    return FX_OK;
}

static FxResult m_remove(void *ctx, uint32_t id) {
    MockCard *c = (MockCard *)ctx;
    if (id >= 3u) return FX_ARGUMENT;
    ++c->call;
    if (c->call == c->fail_call) return FX_IO;
    if (!c->present[id]) return FX_EMPTY;
    c->present[id] = 0u;
    return FX_OK;
}

static FxStartupIO make_io(MockCard *c) {
    FxStartupIO io = {c, m_read, m_create, m_remove};
    return io;
}

static uint32_t crc32_60(const uint8_t *p) {
    uint32_t s = UINT32_MAX;
    for (uint32_t i = 0u; i < 60u; ++i) {
        s ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            s = (s & 1u) ? ((s >> 1u) ^ 0xedb88320u) : (s >> 1u);
    }
    return ~s;
}

static void put32(uint8_t *p, uint32_t v) {
    for (uint32_t i = 0u; i < 4u; ++i) p[i] = (uint8_t)(v >> (8u * i));
}

static void seed_cfg(MockCard *c, uint32_t slot, uint32_t ident, uint32_t gen, uint32_t desired) {
    uint8_t *p = c->data[slot];
    memset(p, 0, 64u);
    memcpy(p, "FXCONF1", 8u);
    put32(p + 8u, ident);
    put32(p + 12u, gen);
    put32(p + 16u, desired);
    put32(p + 60u, crc32_60(p));
    c->present[slot] = 1u;
}

static int run_reboot_inspect(MockCard *c, FxStartup *s, uint32_t ident) {
    FxStartupIO io = make_io(c);
    c->call = 0u;
    c->fail_call = 0u;
    fx_startup_init_profile(s, 0, ident);
    return fx_startup_inspect(s, &io) == FX_OK;
}

int main(void) {
    /* 1) R342 core scenario: existing slot has original (2 or 3); configure(new_value) writes gen+1
     *    on card then fails on readback (call 3). Next configure(original) MUST rewrite card so reboot
     *    inspects original (NOT new_value!). Also verify create-fail (mode 2), same-retry (mode 3), healthy (mode 0). */
    for (uint32_t original = 2u; original <= 3u; ++original) {
        uint32_t new_val = original ^ 1u;
        for (uint32_t mode = 0u; mode < 4u; ++mode) {
            MockCard c;
            memset(&c, 0, sizeof(c));
            seed_cfg(&c, FX_STARTUP_CFG0, 110u, 5u, original);
            FxStartup s;
            if (!run_reboot_inspect(&c, &s, 110u)) return 10;
            FxStartupIO io = make_io(&c);
            c.call = 0u;
            c.create_calls = 0u;
            c.fail_call = (mode == 1u || mode == 3u) ? 3u : (mode == 2u ? 2u : 0u);
            FxResult r = fx_startup_configure(&s, &io, new_val);
            if (r != (mode ? FX_IO : FX_OK)) return 11;

            c.fail_call = 0u;
            c.call = 0u;
            c.create_calls = 0u;
            uint32_t next = (mode == 3u) ? new_val : original;
            if (fx_startup_configure(&s, &io, next) != FX_OK) return 12;
            if (s.desired != next) return 13;
            if (mode == 1u && c.create_calls == 0u) {
                fprintf(stderr, "R15-01 REPRO: reverse configure skipped write after uncertain commit\n");
                return 14;
            }
            FxStartup after;
            if (!run_reboot_inspect(&c, &after, 110u)) return 15;
            if (after.desired != next) {
                fprintf(stderr, "R15-01 REPRO: reboot desired=%u != configured=%u (mode=%u)\n",
                        after.desired, next, mode);
                return 16;
            }
        }
    }

    /* 2) Fresh card (slot == UINT32_MAX): create CFG0 succeeds, readback fails, then reverse back to default. */
    {
        MockCard c;
        memset(&c, 0, sizeof(c));
        FxStartup s;
        if (!run_reboot_inspect(&c, &s, 110u)) return 20;
        uint32_t def = s.desired;
        FxStartupIO io = make_io(&c);
        c.call = 0u;
        c.fail_call = 3u;
        if (fx_startup_configure(&s, &io, def ^ 1u) != FX_IO) return 21;
        c.call = 0u;
        c.fail_call = 0u;
        if (fx_startup_configure(&s, &io, def) != FX_OK) return 22;
        FxStartup after;
        if (!run_reboot_inspect(&c, &after, 110u)) return 23;
        if (after.desired != def) return 24;
    }

    /* 3) fx_startup_reset() mid-reset readback failure from READY must also mark persisted_desired uncertain. */
    {
        MockCard c;
        memset(&c, 0, sizeof(c));
        seed_cfg(&c, FX_STARTUP_CFG0, 110u, 2u, FX_STARTUP_DEMO);
        FxStartup s;
        if (!run_reboot_inspect(&c, &s, 110u)) return 30;
        FxStartupIO io = make_io(&c);
        /* Calls inside reset: 1:read CFG0, 2:read CFG1, 3:read FLAG, 4:remove CFG0, 5:read CFG0(empty),
         * 6:create CFG0(gen=1, AUTO|DEMO), 7:readback CFG0 -> fail at call 7! */
        c.call = 0u;
        c.fail_call = 7u;
        if (fx_startup_reset(&s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_IO) return 31;
        c.call = 0u;
        c.fail_call = 0u;
        /* Now configure back to FX_STARTUP_DEMO: must NOT take no-op fast path! */
        if (fx_startup_configure(&s, &io, FX_STARTUP_DEMO) != FX_OK) return 32;
        FxStartup after;
        if (!run_reboot_inspect(&c, &after, 110u)) return 33;
        if (after.desired != FX_STARTUP_DEMO) return 34;
    }

    puts("WAVE2A_STARTUP_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/startup.c', 'src/memory.c'], code)
        self.assertIn('WAVE2A_STARTUP_OK', out)

    def test_wave2b_r17_01_r62_r42_virtual_nvm_tristate_cleared_and_recovery(self) -> None:
        """Wave 2B (R17-01/R343, R62, R42): tri-state load, R62 CLEARED->VOLATILE on drop, R42 clean-flush recovery."""
        code = r'''
#include "fenestra_nvm_virtual.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_files[2][1024];
static uint32_t g_lens[2];
static int g_active_fd = 0;
static uint32_t g_pos = 0u;
static uint32_t g_blk = 0x100u;
static uint32_t g_latest = 0u;
static uint32_t g_fault_mode = 0u; /* 0=none,1=open,2=read,3=close,4=alloc */
static int g_fault_hit = 0;
static int g_fail_alloc_all = 0;
static int g_fail_write_io = 0;
static int g_fail_unlink_io = 0;

static int slot_from_path(const char *p) {
    char expected[64];
    for (uint32_t i = 0u; i < 2u; ++i) {
        if (fx_nvm_virtual_path('A', "ABC123", g_blk, i, expected) && strcmp(expected, p) == 0)
            return (int)i;
    }
    return -1;
}

static void *m_alloc(uint32_t n, uint32_t flags) {
    (void)flags;
    if (g_fail_alloc_all) return NULL;
    if (g_fault_mode == 4u && g_active_fd == (int)(10u + g_latest) && !g_fault_hit) {
        g_fault_hit = 1;
        return NULL;
    }
    return calloc(1u, n ? n : 1u);
}
static void m_free(void *p) { free(p); }
static uint32_t m_mkdir(const char *p) { (void)p; return 0u; }
static uint64_t m_now(void) { return 1000u; }

static int32_t m_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    int s = slot_from_path(p);
    if (s < 0) return (int32_t)UINT32_C(0x80000010);
    if (g_fault_mode == 1u && (uint32_t)s == g_latest && flags == 0u && !g_fault_hit) {
        g_fault_hit = 1;
        return -7; /* non-ENOENT transient open error */
    }
    if (flags == 0u && !g_lens[s]) return (int32_t)UINT32_C(0x80000010);
    if (flags != 0u) g_lens[s] = 0u;
    g_pos = 0u;
    g_active_fd = 10 + s;
    return g_active_fd;
}

static uint32_t m_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    int s = fd - 10;
    if (g_fault_mode == 2u && (uint32_t)s == g_latest && !g_fault_hit) {
        g_fault_hit = 1;
        *got = 0u;
        return 3u;
    }
    uint32_t rem = g_lens[s] - g_pos;
    uint32_t take = rem < n ? rem : n;
    if (take) memcpy(buf, g_files[s] + g_pos, take);
    g_pos += take;
    *got = take;
    return 0u;
}

static uint32_t m_write(int32_t fd, const void *buf, uint32_t n, uint32_t *put, void *res) {
    (void)res;
    if (g_fail_write_io) { *put = 0u; return 9u; }
    int s = fd - 10;
    if (g_pos + n > sizeof(g_files[s])) return 1u;
    memcpy(g_files[s] + g_pos, buf, n);
    g_pos += n;
    g_lens[s] = g_pos;
    *put = n;
    return 0u;
}

static uint32_t m_close(int32_t fd) {
    g_active_fd = 0;
    if (g_fault_mode == 3u && fd == (int)(10u + g_latest) && !g_fault_hit) {
        g_fault_hit = 1;
        return 8u;
    }
    return 0u;
}

static uint32_t m_unlink(const char *p) {
    if (g_fail_unlink_io) return 13u;
    int s = slot_from_path(p);
    if (s >= 0) g_lens[s] = 0u;
    return 0u;
}

static void write_record(uint32_t slot, uint64_t gen, const uint8_t *data, uint32_t sz, const FxNvmVirtualIO *io) {
    FxNvmRecordHeader h;
    memset(&h, 0, sizeof(h));
    memcpy(h.magic, FX_NVM_VIRTUAL_MAGIC, 4u);
    h.version = FX_NVM_VIRTUAL_VERSION;
    h.header_bytes = FX_NVM_VIRTUAL_HEADER_BYTES;
    memcpy(h.target_sha256, io->target_sha256, 32u);
    h.generation = gen;
    h.block_id = g_blk;
    h.payload_bytes = sz;
    h.crc32 = fx_nvm_virtual_crc32(&h, data, sz);
    memcpy(g_files[slot], &h, sizeof(h));
    memcpy(g_files[slot] + sizeof(h), data, sz);
    g_lens[slot] = (uint32_t)sizeof(h) + sz;
}

int main(void) {
    FxNvmVirtualIO io;
    memset(&io, 0, sizeof(io));
    io.allocate = m_alloc;
    io.release = m_free;
    io.open = m_open;
    io.read = m_read;
    io.write = m_write;
    io.close = m_close;
    io.unlink = m_unlink;
    io.mkdir = m_mkdir;
    io.now_ms = m_now;
    io.drive = 'A';
    memcpy(io.tag6, "ABC123", 7u);
    io.target_sha256[0] = 1u;

    uint8_t old_data[64], new_data[64], rep_data[64], ram[64];
    memset(old_data, 0x11, sizeof(old_data));
    memset(new_data, 0x22, sizeof(new_data));
    memset(rep_data, 0x33, sizeof(rep_data));

    /* Part 1 (R17-01 / R343): transient open/read/close/alloc failure on latest slot MUST NOT replay stale slot or overwrite latest! */
    for (uint32_t latest = 0u; latest < 2u; ++latest) {
        g_latest = latest;
        for (uint32_t mode = 0u; mode <= 4u; ++mode) {
            FxNvmVirtualStore store;
            memset(&store, 0, sizeof(store));
            g_fault_mode = mode;
            g_fault_hit = 0;
            g_fail_alloc_all = 0;
            g_fail_write_io = 0;
            g_active_fd = 0;
            write_record(latest, 2u, new_data, 64u, &io);
            write_record(latest ^ 1u, 1u, old_data, 64u, &io);
            memset(ram, 0xEE, sizeof(ram));
            FxNvmReplaySpec spec = {g_blk, 64u, (uintptr_t)ram};
            if (fx_nvm_virtual_activate(&store, &io, &spec, 1u) != FX_OK) return 10;
            if (mode == 0u) {
                if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VIRTUAL) return 11;
                if (memcmp(ram, new_data, 64u) != 0) return 12;
                if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 13;
                if (fx_nvm_virtual_poll_flush(&store, 500u, 1) != FX_OK) return 14;
                FxNvmRecordHeader hdr;
                memcpy(&hdr, g_files[latest ^ 1u], sizeof(hdr));
                if (hdr.generation != 3u) return 15;
            } else {
                if (!g_fault_hit) return 16;
                if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) {
                    fprintf(stderr, "R17-01 REPRO: transient mode=%u reported non-VOLATILE\n", mode);
                    return 17;
                }
                if (memcmp(ram, old_data, 64u) == 0) {
                    fprintf(stderr, "R17-01 REPRO: transient mode=%u replayed stale gen1 into RAM\n", mode);
                    return 18;
                }
                /* Subsequent write + flush MUST NOT overwrite the intact latest gen2 slot on card! */
                if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 19;
                if (fx_nvm_virtual_poll_flush(&store, 500u, 1) == FX_OK) {
                    fprintf(stderr, "R17-01 REPRO: flush succeeded despite uncertain boot slot (mode=%u)\n", mode);
                    return 20;
                }
                FxNvmRecordHeader latest_hdr;
                memcpy(&latest_hdr, g_files[latest], sizeof(latest_hdr));
                if (latest_hdr.generation != 2u || memcmp(g_files[latest] + sizeof(latest_hdr), new_data, 64u) != 0) {
                    fprintf(stderr, "R17-01 REPRO: intact gen2 on card was overwritten (mode=%u)\n", mode);
                    return 21;
                }
            }
            if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_OK) return 22;
        }
    }

    /* Corrupt CRC on latest slot MUST still fall back cleanly to valid older slot (not confused with transient IO). */
    {
        FxNvmVirtualStore store;
        memset(&store, 0, sizeof(store));
        g_fault_mode = 0u;
        write_record(0u, 2u, new_data, 64u, &io);
        write_record(1u, 1u, old_data, 64u, &io);
        g_files[0][sizeof(FxNvmRecordHeader) + 5u] ^= 0xFFu;
        memset(ram, 0xEE, sizeof(ram));
        FxNvmReplaySpec spec = {g_blk, 64u, (uintptr_t)ram};
        if (fx_nvm_virtual_activate(&store, &io, &spec, 1u) != FX_OK) return 25;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VIRTUAL) return 26;
        if (memcmp(ram, old_data, 64u) != 0) return 27;
        if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_OK) return 28;
    }

    /* Part 2 (R62): clear -> CLEARED -> failed write allocation -> MUST be VOLATILE (NOT CLEARED),
     * and unrelated clean flush MUST NOT falsely clear the dropped-write VOLATILE state until clear(). */
    {
        FxNvmVirtualStore store;
        memset(&store, 0, sizeof(store));
        g_fault_mode = 0u; g_fail_alloc_all = 0; g_fail_write_io = 0;
        g_lens[0] = g_lens[1] = 0u;
        if (fx_nvm_virtual_activate(&store, &io, NULL, 0u) != FX_OK) return 30;
        if (fx_nvm_virtual_clear(&store, NULL, 0u) != FX_OK) return 31;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_CLEARED) return 32;
        g_fail_alloc_all = 1;
        if (fx_nvm_virtual_write(&store, g_blk, new_data, 64u) != 0) return 33;
        g_fail_alloc_all = 0;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) {
            fprintf(stderr, "R62 REPRO: status stayed CLEARED after dropped write allocation failure\n");
            return 34;
        }
        /* Subsequent write+flush on same/other block cannot silently erase dropped-write uncertainty. */
        if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 35;
        if (fx_nvm_virtual_poll_flush(&store, 500u, 1) != FX_OK) return 36;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) {
            fprintf(stderr, "R42 SAFETY VIOLATION: recovered VIRTUAL despite prior dropped write\n");
            return 37;
        }
        /* Explicit clear resets dropped-write state cleanly back to CLEARED. */
        if (fx_nvm_virtual_clear(&store, NULL, 0u) != FX_OK) return 38;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_CLEARED) return 39;
    }

    /* Part 3 (R42): transient card write error degrades to VOLATILE; subsequent clean flush auto-recovers VIRTUAL. */
    {
        FxNvmVirtualStore store;
        memset(&store, 0, sizeof(store));
        g_fault_mode = 0u; g_fail_alloc_all = 0; g_fail_write_io = 0;
        g_lens[0] = g_lens[1] = 0u;
        if (fx_nvm_virtual_activate(&store, &io, NULL, 0u) != FX_OK) return 40;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VIRTUAL) return 41;
        if (!fx_nvm_virtual_write(&store, g_blk, new_data, 64u)) return 42;
        g_fail_write_io = 1;
        if (fx_nvm_virtual_poll_flush(&store, 500u, 1) != FX_IO) return 43;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) return 44;
        g_fail_write_io = 0;
        if (fx_nvm_virtual_poll_flush(&store, 1000u, 1) != FX_OK) return 45;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VIRTUAL) {
            fprintf(stderr, "R42 REPRO: status stayed VOLATILE after clean flush recovered all dirty blocks\n");
            return 46;
        }
        if (fx_nvm_virtual_clear(&store, NULL, 0u) != FX_OK) return 47;
    }

    /* Part 4 (Step-A review): failed clear() MUST preserve FX_NVM_SLOT_UNCERTAIN_BIT and DROPPED_WRITE_BIT! */
    {
        FxNvmVirtualStore store;
        memset(&store, 0, sizeof(store));
        g_latest = 0u; g_fault_mode = 2u; g_fault_hit = 0;
        g_fail_alloc_all = 0; g_fail_write_io = 0; g_fail_unlink_io = 0;
        g_active_fd = 0;
        write_record(0u, 2u, new_data, 64u, &io);
        write_record(1u, 1u, old_data, 64u, &io);
        memset(ram, 0xEE, sizeof(ram));
        FxNvmReplaySpec spec = {g_blk, 64u, (uintptr_t)ram};
        if (fx_nvm_virtual_activate(&store, &io, &spec, 1u) != FX_OK) return 50;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) return 51;
        /* Inject unlink failure during clear(): intact gen2 on card remains, so protection MUST persist! */
        g_fail_unlink_io = 1;
        if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_IO) return 52;
        g_fail_unlink_io = 0;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) return 53;
        if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 54;
        if (fx_nvm_virtual_poll_flush(&store, 500u, 1) == FX_OK) {
            fprintf(stderr, "STEP-A REPRO: flush succeeded after failed clear() lost uncertain-slot bit!\n");
            return 55;
        }
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) return 56;
        FxNvmRecordHeader latest_hdr;
        memcpy(&latest_hdr, g_files[0], sizeof(latest_hdr));
        if (latest_hdr.generation != 2u || memcmp(g_files[0] + sizeof(latest_hdr), new_data, 64u) != 0) {
            fprintf(stderr, "STEP-A REPRO: intact gen2 on card overwritten after failed clear()!\n");
            return 57;
        }
        /* Subsequent healthy clear() unlinks on-card files and lifts uncertain-slot protection cleanly. */
        if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_OK) return 58;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_CLEARED) return 59;
        if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 60;
        if (fx_nvm_virtual_poll_flush(&store, 1000u, 1) != FX_OK) return 61;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VIRTUAL) return 62;

        /* Failed clear() after prior dropped write (R62) must also keep DROPPED_WRITE_BIT until clear succeeds. */
        g_fail_alloc_all = 1;
        if (fx_nvm_virtual_write(&store, g_blk + 1u, new_data, 64u) != 0) return 63;
        g_fail_alloc_all = 0;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) return 64;
        g_fail_unlink_io = 1;
        if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_IO) return 65;
        g_fail_unlink_io = 0;
        if (!fx_nvm_virtual_write(&store, g_blk, rep_data, 64u)) return 66;
        if (fx_nvm_virtual_poll_flush(&store, 1500u, 1) != FX_OK) return 67;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_VOLATILE) {
            fprintf(stderr, "STEP-A REPRO: R42 falsely recovered VIRTUAL after failed clear() dropped R62 bit!\n");
            return 68;
        }
        if (fx_nvm_virtual_clear(&store, &spec, 1u) != FX_OK) return 69;
        if (fx_nvm_virtual_status(&store, 1, 0) != FX_NVM_STATUS_CLEARED) return 70;
    }

    puts("WAVE2B_NVM_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/nvm_virtual.c', 'src/nvm_virtual_codec.c', 'src/memory.c'], code)
        self.assertIn('WAVE2B_NVM_OK', out)

    def test_wave3a_r15_02_r16_02_r16_03_loadord_errors_and_nlogn_sort(self) -> None:
        """Wave 3A (R15-02/R16-02/R346, R16-03): propagate LOADORD errors/oversize and O(n log n) single-pass sort."""
        code = r'''
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t g_mode = 0u, g_cursor = 0u, g_reads = 0u, g_ord_len = 16u;
static uint8_t g_cfg[16386];
static uint8_t g_fw[32];
static const char *g_names[4] = {"alpha.wlm", "beta.wlm", "zeta.wlm", "LOADORD.TXT"};

static FxResult d_open(void *p) { (void)p; g_cursor = 0u; return FX_OK; }
static FxResult d_close(void *p) { (void)p; return FX_OK; }
static FxResult d_next(void *p, FxModuleDirectoryEntry *e) {
    (void)p;
    if (g_cursor >= 4u) return FX_EMPTY;
    uint32_t i = g_cursor++;
    memset(e, 0, sizeof(*e));
    memcpy(e->name, g_names[i], strlen(g_names[i]));
    e->bytes = (i == 3u) ? g_ord_len : 1024u;
    return FX_OK;
}
static FxResult d_read(void *p, const char *file, uint8_t *out, uint32_t n, uint32_t *actual) {
    (void)p;
    if (strcmp(file, "LOADORD.TXT") != 0) return FX_ARGUMENT;
    ++g_reads;
    if (g_mode == 1u) return FX_IO;
    if (g_mode == 2u) return FX_CLOSE;
    uint32_t take = (g_mode == 3u) ? 5u : (n < g_ord_len ? n : g_ord_len);
    memcpy(out, g_cfg, take);
    *actual = take;
    return FX_OK;
}
static void *m_alloc(void *p, uint32_t n) { (void)p; return malloc(n ? n : 1u); }
static void m_free(void *p, void *q) { (void)p; free(q); }

int main(void) {
    FxModuleDirectory io = {NULL, d_open, d_next, d_close, d_read};
    FxIndexMemory mem = {NULL, m_alloc, m_free};
    FxAllocationObserver no_obs = {NULL, NULL};
    uint8_t scratch[16385];

    /* Part 1 (R15-02/R16-02/R346): healthy, IO error, CLOSE error, short read, oversize > 16 KiB */
    memset(g_cfg, '#', sizeof(g_cfg));
    memcpy(g_cfg, "zeta\nbeta\nalpha\n", 16u);
    for (uint32_t mode = 0u; mode <= 4u; ++mode) {
        g_mode = mode;
        g_ord_len = (mode == 4u) ? 16385u : 16u;
        g_reads = 0u;
        FxModuleInventory inv;
        memset(&inv, 0, sizeof(inv));
        FxResult rc = fx_modules_discover_accounted_ex(
            &io, g_fw, 0u, scratch, (uint32_t)sizeof(scratch),
            &inv, mem, no_obs, no_obs, FX_DISCOVER_ENUMERATE_ONLY);
        if (mode == 0u) {
            if (rc != FX_OK || inv.count != 3u || g_reads != 1u) return 10;
            if (strcmp(inv.entries[0].id, "zeta") != 0 ||
                strcmp(inv.entries[1].id, "beta") != 0 ||
                strcmp(inv.entries[2].id, "alpha") != 0) return 11;
        } else {
            FxResult exp_rc = (mode == 1u) ? FX_IO : (mode == 2u) ? FX_CLOSE : (mode == 3u) ? FX_INTEGRITY : FX_BOUNDS;
            if (rc != exp_rc || inv.count != 0u) {
                fprintf(stderr, "R15-02 REPRO: mode=%u got rc=%d count=%u (expected rc=%d count=0)\n",
                        mode, (int)rc, inv.count, (int)exp_rc);
                fx_modules_destroy(&inv);
                return 12 + (int)mode;
            }
            if (mode == 4u && g_reads != 0u) return 19;
        }
        fx_modules_destroy(&inv);
    }

    /* Small caller scratch (256 B) with valid 1024 B LOADORD.TXT must still apply order via memory.allocate. */
    {
        g_mode = 0u;
        g_ord_len = 1024u;
        g_reads = 0u;
        memset(g_cfg, ' ', 1024u);
        memcpy(g_cfg, "zeta\nbeta\nalpha\n", 16u);
        uint8_t tiny_scratch[256];
        FxModuleInventory inv;
        memset(&inv, 0, sizeof(inv));
        FxResult rc = fx_modules_discover_accounted_ex(
            &io, g_fw, 0u, tiny_scratch, (uint32_t)sizeof(tiny_scratch),
            &inv, mem, no_obs, no_obs, FX_DISCOVER_ENUMERATE_ONLY);
        if (rc != FX_OK || inv.count != 3u || g_reads != 1u) return 20;
        if (strcmp(inv.entries[0].id, "zeta") != 0 ||
            strcmp(inv.entries[1].id, "beta") != 0 ||
            strcmp(inv.entries[2].id, "alpha") != 0) return 21;
        fx_modules_destroy(&inv);
    }

    /* Empty 0-byte LOADORD.TXT returns FX_OK with deterministic alphabetical order. */
    {
        g_mode = 0u;
        g_ord_len = 0u;
        g_reads = 0u;
        FxModuleInventory inv;
        memset(&inv, 0, sizeof(inv));
        FxResult rc = fx_modules_discover_accounted_ex(
            &io, g_fw, 0u, scratch, (uint32_t)sizeof(scratch),
            &inv, mem, no_obs, no_obs, FX_DISCOVER_ENUMERATE_ONLY);
        if (rc != FX_OK || inv.count != 3u || g_reads != 0u) return 22;
        if (strcmp(inv.entries[0].id, "alpha") != 0 ||
            strcmp(inv.entries[1].id, "beta") != 0 ||
            strcmp(inv.entries[2].id, "zeta") != 0) return 23;
        fx_modules_destroy(&inv);
    }

    /* Part 2 (R16-03): 512 reversed modules + duplicates + .wlm suffix + unranked tail in O(n log n). */
    {
        FxModuleInventory inv;
        memset(&inv, 0, sizeof(inv));
        if (fx_module_index_init(&inv.index, mem, (uint32_t)sizeof(FxDiscoveredModule), FX_MODULE_INDEX_BUDGET) != FX_OK)
            return 30;
        const uint32_t N = 512u;
        const uint32_t RANKED = 400u;
        for (uint32_t i = 0u; i < N; ++i) {
            char name[FX_MODULE_ID_BYTES];
            memset(name, 0, sizeof(name));
            snprintf(name, sizeof(name), "mod_%03u", i);
            uint32_t slot = 0u;
            if (fx_module_index_add(&inv.index, name, &slot) != FX_OK) return 31;
            FxDiscoveredModule *rec = &((FxDiscoveredModule *)inv.index.records)[slot];
            memset(rec, 0, sizeof(*rec));
            memcpy(rec->id, name, FX_MODULE_ID_BYTES);
            rec->enabled = 1u;
        }
        inv.entries = (FxDiscoveredModule *)inv.index.records;
        inv.count = inv.index.count;

        /* Build ~12 KiB LOADORD.TXT listing mod_399..mod_000 in reverse, with duplicate lines and .WLM suffix. */
        uint8_t ord[16384];
        uint32_t pos = 0u;
        const char *hdr = "# priority list\r\n";
        memcpy(ord + pos, hdr, strlen(hdr));
        pos += (uint32_t)strlen(hdr);
        for (uint32_t k = 0u; k < RANKED; ++k) {
            uint32_t idn = RANKED - 1u - k;
            int w = snprintf((char *)ord + pos, sizeof(ord) - pos,
                             (k % 3u == 0u) ? "  MOD_%03u.WLM  \r\n" : "mod_%03u\n", idn);
            if (w <= 0 || pos + (uint32_t)w >= sizeof(ord)) return 32;
            pos += (uint32_t)w;
        }
        /* Append duplicate of mod_399 at the end -> MUST keep first-seen rank 1 (index 0)! */
        int dw = snprintf((char *)ord + pos, sizeof(ord) - pos, "mod_399\nnonexistent_mod\n");
        if (dw <= 0 || pos + (uint32_t)dw >= sizeof(ord)) return 33;
        pos += (uint32_t)dw;

        clock_t t0 = clock();
        fx_modules_apply_load_order(&inv, ord, pos);
        clock_t t1 = clock();
        double ms = (double)(t1 - t0) * 1000.0 / (double)CLOCKS_PER_SEC;
        if (ms > 100.0) {
            fprintf(stderr, "R16-03 PERF REPRO: 512-module sort took %.1f ms (> 100 ms)\n", ms);
            fx_modules_destroy(&inv);
            return 34;
        }
        /* First 400 must be mod_399..mod_000; remaining 112 must be alphabetical mod_400..mod_511. */
        for (uint32_t i = 0u; i < RANKED; ++i) {
            char exp[32];
            snprintf(exp, sizeof(exp), "mod_%03u", RANKED - 1u - i);
            if (strcmp(inv.entries[i].id, exp) != 0) return 35;
            uint32_t found_slot = UINT32_MAX;
            if (fx_module_index_find(&inv.index, exp, &found_slot) != FX_OK || found_slot != i) return 36;
        }
        for (uint32_t i = RANKED; i < N; ++i) {
            char exp[32];
            snprintf(exp, sizeof(exp), "mod_%03u", i);
            if (strcmp(inv.entries[i].id, exp) != 0) return 37;
            uint32_t found_slot = UINT32_MAX;
            if (fx_module_index_find(&inv.index, exp, &found_slot) != FX_OK || found_slot != i) return 38;
        }
        fx_modules_destroy(&inv);
    }

    puts("WAVE3A_LOADORD_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/services.c', 'src/module.c', 'src/sha256.c', 'src/memory.c'], code)
        self.assertIn('WAVE3A_LOADORD_OK', out)

    def test_wave3b_r15_03_r351_r15_04_r336_safe_format(self) -> None:
        """Wave 3B (R15-03/R351, R15-04, R336): snapshot error propagation, O(path) dir stack, trailing-sep roots."""
        code = r'''
#include "fenestra_safe_format.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *sf_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n ? n : 1u); }
static void sf_free(void *p) { free(p); }

/* --- Part 1: R15-03 / R351 root attr snapshot error propagation --- */
enum { FD_FEN = 1, FD_ROOT = 2, FD_CLIP = 3, FD_DCIM = 4 };
static uint32_t g1_mode = 0u, g1_openmask = 0u, g1_pos[8];
static uint32_t g1_clip = 1u, g1_live = 1u, g1_deleted = 0u, g1_del_with_fcb = 0u, g1_setattr_calls = 0u;

static uint32_t p1_open(const char *p, int32_t *fd) {
    int f = !strcmp(p, "A:\\FENESTRA") ? FD_FEN :
            !strcmp(p, "A:\\") ? FD_ROOT :
            !strcmp(p, "A:\\CLIPDATA") ? FD_CLIP :
            !strcmp(p, "A:\\DCIM") ? FD_DCIM : 0;
    if (!f) return FX_SAFE_FORMAT_MISSING;
    if (f == FD_ROOT) {
        if (g1_mode == 3u) return 9u;
        if (g1_mode == 5u) return FX_SAFE_FORMAT_MISSING;
    }
    if (f == FD_CLIP && !g1_clip) return FX_SAFE_FORMAT_MISSING;
    if (g1_openmask & (1u << f)) return FX_SAFE_FORMAT_ERROR;
    g1_openmask |= (1u << f);
    g1_pos[f] = 0u;
    *fd = f;
    return 0u;
}
static uint32_t p1_next(int32_t fd, void *raw) {
    memset(raw, 0, 0x220u);
    if (fd == FD_ROOT && g1_mode == 4u) return 11u;
    if (g1_pos[fd]++) return FX_SAFE_FORMAT_DIR_END;
    if (fd == FD_ROOT) {
        memcpy(raw, "CLIPDATA", 9u);
        ((uint8_t *)raw)[0x20e] = 0x10u;
        return 0u;
    }
    if (fd == FD_CLIP && g1_live) {
        memcpy(raw, "VID.MOV", 8u);
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t p1_close(int32_t fd) {
    if (!(g1_openmask & (1u << fd))) return FX_SAFE_FORMAT_ERROR;
    if (fd == FD_ROOT && (g1_mode == 1u || g1_mode == 2u)) {
        if (g1_mode == 1u) g1_openmask &= ~(1u << fd);
        return 7u;
    }
    g1_openmask &= ~(1u << fd);
    return 0u;
}
static uint32_t p1_unlink(const char *p) {
    if (strcmp(p, "A:\\CLIPDATA\\VID.MOV") != 0 || !g1_clip || !g1_live) return FX_SAFE_FORMAT_ERROR;
    if (g1_openmask) ++g1_del_with_fcb;
    g1_live = 0u;
    ++g1_deleted;
    return 0u;
}
static uint32_t p1_rmdir(const char *p) {
    if (strcmp(p, "A:\\CLIPDATA") != 0 || !g1_clip || g1_live) return FX_SAFE_FORMAT_ERROR;
    if (g1_openmask) ++g1_del_with_fcb;
    g1_clip = 0u;
    return 0u;
}
static uint32_t p1_mkdir(const char *p) { (void)p; return FX_SAFE_FORMAT_ERROR; }
static uint32_t p1_setattr(const char *p, uint32_t a) { (void)p; (void)a; ++g1_setattr_calls; return 0u; }

/* --- Part 2: R15-04 deep legal 32-level tree whose prefix sum exceeds old 16 KiB dir_pool --- */
static char g2_dirs[32][1024];
static char g2_segs[32][256];
static int g2_dir_alive[32];
static char g2_leaf_path[1024];
static int g2_leaf_alive = 1;
static uint32_t g2_unlinked = 0u, g2_rmdirs = 0u;
static int g2_fd_idx = -2;
static uint32_t g2_fd_step = 0u;

static void p2_build_tree(void) {
    strcpy(g2_dirs[0], "A:\\DCIM");
    g2_dir_alive[0] = 1;
    for (int d = 1; d < 32; ++d) {
        if (d <= 2) {
            /* 200-char ASCII LFN segment so prefix sum across 32 levels > 21 KiB (> 16 KiB old dir_pool) while max path < 1000 B. */
            memset(g2_segs[d], (d == 1) ? 'A' : 'B', 200u);
            g2_segs[d][200] = '\0';
        } else {
            snprintf(g2_segs[d], sizeof(g2_segs[d]), "DEEP_LEVEL_%02d_SEG", d);
        }
        size_t plen = strlen(g2_dirs[d - 1]);
        size_t slen = strlen(g2_segs[d]);
        memcpy(g2_dirs[d], g2_dirs[d - 1], plen);
        g2_dirs[d][plen] = '\\';
        memcpy(g2_dirs[d] + plen + 1u, g2_segs[d], slen + 1u);
        g2_dir_alive[d] = 1;
    }
    size_t dlen = strlen(g2_dirs[31]);
    memcpy(g2_leaf_path, g2_dirs[31], dlen);
    memcpy(g2_leaf_path + dlen, "\\IMG.NEF", 9u);
    g2_leaf_alive = 1;
    g2_unlinked = 0u;
    g2_rmdirs = 0u;
    g2_fd_idx = -2;
    g2_fd_step = 0u;
}
static uint32_t p2_open(const char *p, int32_t *fd) {
    if (g2_fd_idx != -2) return FX_SAFE_FORMAT_ERROR;
    if (strcmp(p, "A:\\FENESTRA") == 0) { g2_fd_idx = -1; g2_fd_step = 0u; *fd = 1; return 0u; }
    for (int d = 0; d < 32; ++d) {
        if (g2_dir_alive[d] && strcmp(p, g2_dirs[d]) == 0) {
            g2_fd_idx = d;
            g2_fd_step = 0u;
            *fd = 10 + d;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_MISSING;
}
static uint32_t p2_next(int32_t fd, void *raw) {
    (void)fd;
    uint8_t *b = (uint8_t *)raw;
    memset(b, 0, 0x220u);
    if (g2_fd_idx < 0 || g2_fd_step++ > 0u) return FX_SAFE_FORMAT_DIR_END;
    if (g2_fd_idx < 31) {
        if (!g2_dir_alive[g2_fd_idx + 1]) return FX_SAFE_FORMAT_DIR_END;
        const char *seg = g2_segs[g2_fd_idx + 1];
        size_t slen = strlen(seg);
        if (slen <= 12u) {
            memcpy(b, seg, slen + 1u);
        } else {
            for (size_t i = 0u; i < slen; ++i) b[14u + i * 2u] = (uint8_t)seg[i];
        }
        b[0x20e] = 0x10u;
        return 0u;
    }
    if (g2_leaf_alive) {
        memcpy(b, "IMG.NEF", 8u);
        b[0x20e] = 0x20u;
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t p2_close(int32_t fd) { (void)fd; if (g2_fd_idx == -2) return FX_SAFE_FORMAT_ERROR; g2_fd_idx = -2; return 0u; }
static uint32_t p2_unlink(const char *p) {
    if (!g2_leaf_alive || strcmp(p, g2_leaf_path) != 0) return FX_SAFE_FORMAT_ERROR;
    g2_leaf_alive = 0;
    ++g2_unlinked;
    return 0u;
}
static uint32_t p2_rmdir(const char *p) {
    for (int d = 1; d < 32; ++d) {
        if (g2_dir_alive[d] && strcmp(p, g2_dirs[d]) == 0) {
            if (d < 31 && g2_dir_alive[d + 1]) return FX_SAFE_FORMAT_ERROR;
            if (d == 31 && g2_leaf_alive) return FX_SAFE_FORMAT_ERROR;
            g2_dir_alive[d] = 0;
            ++g2_rmdirs;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}
static uint32_t p2_mkdir(const char *p) { (void)p; return FX_SAFE_FORMAT_ERROR; }

/* --- Part 3: R336 trailing separator on media_dirs roots --- */
static uint32_t g3_active = 0u, g3_cursor = 0u, g3_dcim_live = 1u, g3_clip_live = 1u, g3_clip_dir = 1u;
static uint32_t g3_dcim_deleted = 0u, g3_clip_deleted = 0u, g3_clip_rmdirs = 0u;

static uint32_t p3_open(const char *p, int32_t *fd) {
    if (g3_active) return FX_SAFE_FORMAT_ERROR;
    if (!strcmp(p, "A:\\FENESTRA")) { g3_active = 1u; *fd = 1; return 0u; }
    if (!strcmp(p, "A:\\DCIM") || !strcmp(p, "A:\\DCIM\\") || !strcmp(p, "A:/DCIM") || !strcmp(p, "A:/DCIM/") || !strcmp(p, "A:\\DCIM\\\\")) {
        g3_active = 2u; g3_cursor = 0u; *fd = 2; return 0u;
    }
    if (!strcmp(p, "A:\\CLIPDATA") || !strcmp(p, "A:\\CLIPDATA\\") || !strcmp(p, "A:/CLIPDATA") || !strcmp(p, "A:/CLIPDATA/")) {
        if (!g3_clip_dir) return FX_SAFE_FORMAT_MISSING;
        g3_active = 3u; g3_cursor = 0u; *fd = 3; return 0u;
    }
    if (!strcmp(p, "A:\\") || !strcmp(p, "A:/")) return FX_SAFE_FORMAT_MISSING;
    return FX_SAFE_FORMAT_ERROR;
}
static uint32_t p3_next(int32_t fd, void *raw) {
    memset(raw, 0, 0x220u);
    if (g3_cursor++) return FX_SAFE_FORMAT_DIR_END;
    if (fd == 2 && g3_dcim_live) { memcpy(raw, "IMG.NEF", 8u); return 0u; }
    if (fd == 3 && g3_clip_live) { memcpy(raw, "CLP.MOV", 8u); return 0u; }
    return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t p3_close(int32_t fd) { if ((uint32_t)fd != g3_active) return FX_SAFE_FORMAT_ERROR; g3_active = 0u; return 0u; }
static uint32_t p3_unlink(const char *p) {
    if (g3_active) return FX_SAFE_FORMAT_ERROR;
    if (g3_dcim_live && (!strcmp(p, "A:\\DCIM\\IMG.NEF") || !strcmp(p, "A:/DCIM\\IMG.NEF"))) {
        g3_dcim_live = 0u; ++g3_dcim_deleted; return 0u;
    }
    if (g3_clip_live && (!strcmp(p, "A:\\CLIPDATA\\CLP.MOV") || !strcmp(p, "A:/CLIPDATA\\CLP.MOV"))) {
        g3_clip_live = 0u; ++g3_clip_deleted; return 0u;
    }
    return FX_SAFE_FORMAT_ERROR;
}
static uint32_t p3_rmdir(const char *p) {
    if (g3_active || g3_clip_live || !g3_clip_dir) return FX_SAFE_FORMAT_ERROR;
    if (!strcmp(p, "A:\\CLIPDATA") || !strcmp(p, "A:/CLIPDATA")) {
        g3_clip_dir = 0u; ++g3_clip_rmdirs; return 0u;
    }
    return FX_SAFE_FORMAT_ERROR;
}
static uint32_t p3_mkdir(const char *p) { (void)p; return FX_SAFE_FORMAT_ERROR; }

int main(void) {
    /* Part 1 (R15-03 / R351) */
    {
        const char *roots[2] = {"A:\\CLIPDATA", "A:\\DCIM"};
        FxSafeFormatIO io = {NULL, sf_alloc, sf_free, p1_open, p1_next, p1_close,
                             p1_unlink, p1_rmdir, p1_mkdir, p1_setattr, roots, 2u, 'A'};
        for (uint32_t mode = 0u; mode <= 5u; ++mode) {
            g1_mode = mode;
            g1_openmask = 0u;
            g1_clip = 1u; g1_live = 1u; g1_deleted = 0u; g1_del_with_fcb = 0u; g1_setattr_calls = 0u;
            uint32_t st = 99u;
            if (fx_safe_format_handle(&io, "A:", &st) != 1) return 10;
            if (mode == 0u || mode == 5u) {
                if (st != 0u || g1_deleted != 1u || g1_clip != 0u || g1_openmask != 0u) return 11 + (int)mode;
                if (mode == 5u && g1_setattr_calls != 0u) return 17;
            } else {
                uint32_t exp_st = (mode == 1u || mode == 2u) ? 7u : (mode == 3u) ? 9u : 11u;
                if (st != exp_st || g1_deleted != 0u || g1_clip != 1u || g1_live != 1u || g1_del_with_fcb != 0u) {
                    fprintf(stderr, "R15-03/R351 REPRO: mode=%u st=%u deleted=%u clip=%u live=%u del_fcb=%u\n",
                            mode, st, g1_deleted, g1_clip, g1_live, g1_del_with_fcb);
                    return 20 + (int)mode;
                }
                if (mode != 2u && g1_openmask != 0u) return 29;
            }
        }
    }

    /* Part 2 (R15-04): 32-level deep legal tree (> 21 KiB prefix sum, < 1024 B max path) */
    {
        p2_build_tree();
        const char *roots[1] = {"A:\\DCIM"};
        FxSafeFormatIO io = {NULL, sf_alloc, sf_free, p2_open, p2_next, p2_close,
                             p2_unlink, p2_rmdir, p2_mkdir, NULL, roots, 1u, 'A'};
        uint32_t st = 99u;
        if (fx_safe_format_handle(&io, "A:", &st) != 1) return 30;
        if (st != 0u || g2_unlinked != 1u || g2_rmdirs != 31u || g2_leaf_alive || !g2_dir_alive[0]) {
            fprintf(stderr, "R15-04 REPRO: 32-level deep tree failed st=%u unlinked=%u rmdirs=%u\n",
                    st, g2_unlinked, g2_rmdirs);
            return 31;
        }
        if (g2_fd_idx != -2) return 32;
    }

    /* Part 3 (R336): trailing separators on media_dirs roots */
    {
        const char *tr_roots[2] = {"A:\\DCIM\\", "A:/CLIPDATA/"};
        if (!fx_safe_format_path_allowed("A:\\DCIM", tr_roots, 2u)) {
            fprintf(stderr, "R336 REPRO: exact root denied when media_dirs has trailing slash\n");
            return 40;
        }
        if (!fx_safe_format_path_allowed("A:\\DCIM\\IMG.NEF", tr_roots, 2u)) {
            fprintf(stderr, "R336 REPRO: descendant denied when media_dirs has trailing slash\n");
            return 41;
        }
        if (!fx_safe_format_path_allowed("A:/CLIPDATA/CLP.MOV", tr_roots, 2u)) return 42;
        if (fx_safe_format_path_allowed("A:\\DCIM2\\IMG.NEF", tr_roots, 2u)) return 43;
        if (fx_safe_format_path_allowed("A:\\FENESTRA\\BOOT.BIN", tr_roots, 2u)) return 44;
        if (fx_safe_format_path_allowed("A:\\DCIM\\..\\FENESTRA\\BOOT.BIN", tr_roots, 2u)) return 45;

        const char *dcim_variants[5] = {"A:\\DCIM", "A:/DCIM", "A:\\DCIM\\", "A:/DCIM/", "A:\\DCIM\\\\"};
        const char *clip_variants[5] = {"A:\\CLIPDATA", "A:/CLIPDATA", "A:\\CLIPDATA\\", "A:/CLIPDATA/", "A:/CLIPDATA/"};
        for (uint32_t m = 0u; m < 5u; ++m) {
            const char *roots[2] = {dcim_variants[m], clip_variants[m]};
            FxSafeFormatIO io = {NULL, sf_alloc, sf_free, p3_open, p3_next, p3_close,
                                 p3_unlink, p3_rmdir, p3_mkdir, NULL, roots, 2u, 'A'};
            g3_active = 0u; g3_dcim_live = 1u; g3_clip_live = 1u; g3_clip_dir = 1u;
            g3_dcim_deleted = 0u; g3_clip_deleted = 0u; g3_clip_rmdirs = 0u;
            uint32_t st = 99u;
            if (fx_safe_format_handle(&io, "A:", &st) != 1 || st != 0u || g3_active != 0u ||
                g3_dcim_deleted != 1u || g3_clip_deleted != 1u || g3_clip_rmdirs != 1u) {
                fprintf(stderr, "R336 REPRO: mode=%u st=%u dcim_del=%u clip_del=%u clip_rm=%u\n",
                        m, st, g3_dcim_deleted, g3_clip_deleted, g3_clip_rmdirs);
                return 50 + (int)m;
            }
        }
    }

    puts("WAVE3B_SAFE_FORMAT_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/card_safe_format.c', 'src/memory.c'], code)
        self.assertIn('WAVE3B_SAFE_FORMAT_OK', out)

    def test_step3_torn_clear_reset_short_write_and_shutdown_cancel_races(self) -> None:
        """Step-3: NVM torn-clear ordering & active_slot sync, startup torn-reset ordering, short-write loop, and SHUTDOWN_CANCEL non-poisoning."""
        code = r'''
#include "fenestra_nvm_virtual.h"
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"
#include "fenestra_startup_service.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char path[64];
    int present;
    uint8_t data[512];
    uint32_t len;
} VfsFile;

static VfsFile g_vfs[8];
typedef struct { VfsFile *f; uint32_t pos; int wr; } VfsFd;
static VfsFd g_fds[8];
static int g_fail_unlink_slot = -1;
static int g_fail_open_slot = -1;
static int g_fail_after_unlinks = -1;
static int g_unlinks_done = 0;
static int g_tear_write_bytes = -1;

static VfsFile *vfs_find(const char *p, int create) {
    for (int i = 0; i < 8; ++i)
        if (g_vfs[i].present && strcmp(g_vfs[i].path, p) == 0) return &g_vfs[i];
    if (!create) return NULL;
    for (int i = 0; i < 8; ++i) {
        if (!g_vfs[i].present) {
            memset(&g_vfs[i], 0, sizeof(g_vfs[i]));
            strncpy(g_vfs[i].path, p, 63);
            g_vfs[i].present = 1;
            return &g_vfs[i];
        }
    }
    return NULL;
}

static void *v_alloc(uint32_t b, uint32_t fl) { (void)fl; return malloc(b ? b : 1u); }
static void v_free(void *p) { free(p); }
static uint32_t v_mkdir(const char *p) { (void)p; return 0u; }
static uint64_t v_now(void) { return 10000u; }

static int32_t v_open(const char *p, uint32_t mode, uint32_t attr) {
    (void)attr;
    int wr = (mode != 0u);
    size_t plen = strlen(p);
    int sl = (plen >= 2u && p[plen - 2u] == '.') ? (p[plen - 1u] - '0') : -1;
    if (!wr && g_fail_open_slot >= 0 && sl == g_fail_open_slot) return -7;
    VfsFile *f = vfs_find(p, wr);
    if (!f) return (int32_t)UINT32_C(0x80000010);
    if (wr) f->len = 0u;
    for (int i = 0; i < 8; ++i) {
        if (!g_fds[i].f) { g_fds[i] = (VfsFd){f, 0u, wr}; return i + 1; }
    }
    return -1;
}

static uint32_t v_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    VfsFd *o = &g_fds[fd - 1];
    uint32_t rem = (o->pos < o->f->len) ? (o->f->len - o->pos) : 0u;
    uint32_t k = n < rem ? n : rem;
    if (k) memcpy(dst, o->f->data + o->pos, k);
    o->pos += k;
    *got = k;
    return 0u;
}

static uint32_t v_write(int32_t fd, const void *src, uint32_t n, uint32_t *put, void *u) {
    (void)u;
    VfsFd *o = &g_fds[fd - 1];
    if (g_tear_write_bytes >= 0) {
        uint32_t allow = (o->f->len < (uint32_t)g_tear_write_bytes)
            ? ((uint32_t)g_tear_write_bytes - o->f->len) : 0u;
        if (n > allow) {
            if (allow) {
                memcpy(o->f->data + o->pos, src, allow);
                o->pos += allow;
                o->f->len += allow;
            }
            *put = allow;
            return 5u;
        }
    }
    memcpy(o->f->data + o->pos, src, n);
    o->pos += n;
    o->f->len += n;
    *put = n;
    return 0u;
}

static uint32_t v_close(int32_t fd) { g_fds[fd - 1].f = NULL; return 0u; }

static uint32_t v_unlink(const char *p) {
    size_t plen = strlen(p);
    int sl = (plen >= 2u && p[plen - 2u] == '.') ? (p[plen - 1u] - '0') : -1;
    if (g_fail_unlink_slot >= 0 && sl == g_fail_unlink_slot) return 5u;
    if (g_fail_after_unlinks >= 0 && g_unlinks_done >= g_fail_after_unlinks) return 5u;
    VfsFile *f = vfs_find(p, 0);
    if (!f) return UINT32_C(0x80000010);
    f->present = 0;
    ++g_unlinks_done;
    return 0u;
}

/* --- Startup reset & short-write harness --- */
typedef struct {
    uint8_t files[3][64];
    uint32_t len[3];
    int present[3];
    int open_id;
    uint32_t pos;
    uint32_t max_chunk;
    int zero_write;
    int over_write;
    int fail_after_removes;
    int removes_done;
} SfMock;

static SfMock g_sf;
static int32_t sf_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    int id = p[0] - '0';
    if (flags == 0u && !g_sf.present[id]) return (int32_t)UINT32_C(0x80000010);
    if (flags != 0u) { g_sf.present[id] = 1; g_sf.len[id] = 0u; }
    g_sf.open_id = id;
    g_sf.pos = 0u;
    return 10 + id;
}
static uint32_t sf_read_cancel_hook(int32_t fd, void *dst, uint32_t n, uint32_t *got);
static uint32_t sf_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    int id = fd - 10;
    uint32_t rem = (g_sf.pos < g_sf.len[id]) ? (g_sf.len[id] - g_sf.pos) : 0u;
    uint32_t k = n < rem ? n : rem;
    if (k) memcpy(dst, g_sf.files[id] + g_sf.pos, k);
    g_sf.pos += k;
    *got = k;
    return 0u;
}
static uint32_t sf_write(int32_t fd, const void *src, uint32_t n, uint32_t *put, void *u) {
    (void)u;
    int id = fd - 10;
    if (g_sf.zero_write) { *put = 0u; return 0u; }
    if (g_sf.over_write) { *put = n + 1u; return 0u; }
    uint32_t k = (g_sf.max_chunk && n > g_sf.max_chunk) ? g_sf.max_chunk : n;
    memcpy(g_sf.files[id] + g_sf.pos, src, k);
    g_sf.pos += k;
    g_sf.len[id] = g_sf.pos;
    *put = k;
    return 0u;
}
static uint32_t sf_close(int32_t fd) { (void)fd; g_sf.open_id = -1; return 0u; }
static uint32_t sf_remove(const char *p) {
    int id = p[0] - '0';
    if (g_sf.fail_after_removes >= 0 && g_sf.removes_done >= g_sf.fail_after_removes) return 5u;
    if (!g_sf.present[id]) return UINT32_C(0x80000010);
    g_sf.present[id] = 0;
    g_sf.len[id] = 0u;
    ++g_sf.removes_done;
    return 0u;
}

/* --- Startup service SHUTDOWN_CANCEL preemption harness --- */
static FxStartupService g_ss;
static FxStartupFiles g_ssf;
static int g_cancel_in_stop = 0;
static int g_cancel_after_flag_read = 0;

static FxResult b_act(void *c) { (void)c; return FX_OK; }
static FxResult b_hlth(void *c) { (void)c; return FX_OK; }
static uint64_t b_tok(void *c) { (void)c; return 0xCAFEBABEULL; }
static FxResult b_stop(void *c, uint32_t ep) {
    (void)c; (void)ep;
    if (g_cancel_in_stop) (void)fx_startup_service_cancel_shutdown(&g_ss);
    return FX_OK;
}

static uint32_t sf_read_cancel_hook(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    uint32_t rc = sf_read(fd, dst, n, got);
    if (g_cancel_after_flag_read && (fd - 10) == (int)FX_STARTUP_FLAG && *got == 64u) {
        g_cancel_after_flag_read = 0;
        (void)fx_startup_service_cancel_shutdown(&g_ss);
    }
    return rc;
}

int main(void) {
    FxNvmVirtualIO io = {
        v_alloc, v_free, v_open, v_read, v_write, v_close, v_unlink, v_mkdir, v_now, NULL,
        'A', "606D61", {1, 2, 3}
    };
    uint8_t ram[16] = {0};
    FxNvmReplaySpec spec = {1u, 16u, (uintptr_t)ram};

    /* 1) #154 Item 1: partial clear() failure on EITHER slot 0 or slot 1 + torn next flush preserves surviving data! */
    for (int fail_slot = 0; fail_slot <= 1; ++fail_slot) {
        static FxNvmVirtualStore st, reb;
        memset(&st, 0, sizeof(st));
        memset(&reb, 0, sizeof(reb));
        memset(g_vfs, 0, sizeof(g_vfs));
        memset(g_fds, 0, sizeof(g_fds));
        g_fail_unlink_slot = -1; g_fail_after_unlinks = -1; g_tear_write_bytes = -1;
        if (fx_nvm_virtual_activate(&st, &io, &spec, 1u) != FX_OK) return 10;
        if (!fx_nvm_virtual_write(&st, 1u, "GEN1_PAYLOAD!!!!", 16u) || fx_nvm_virtual_poll_flush(&st, 20000u, 1) != FX_OK) return 11;
        if (!fx_nvm_virtual_write(&st, 1u, "GEN2_PAYLOAD!!!!", 16u) || fx_nvm_virtual_poll_flush(&st, 30000u, 1) != FX_OK) return 12;
        if (!fx_nvm_virtual_write(&st, 1u, "GEN3_PAYLOAD!!!!", 16u) || fx_nvm_virtual_poll_flush(&st, 40000u, 1) != FX_OK) return 13;

        g_fail_unlink_slot = fail_slot;
        if (fx_nvm_virtual_clear(&st, &spec, 1u) != FX_IO) return 14;
        g_fail_unlink_slot = -1;

        if (!fx_nvm_virtual_write(&st, 1u, "GEN4_TORN_WRITE!", 16u)) return 15;
        g_tear_write_bytes = 20;
        if (fx_nvm_virtual_poll_flush(&st, 50000u, 1) != FX_IO) return 16;
        g_tear_write_bytes = -1;

        memset(ram, 0, sizeof(ram));
        if (fx_nvm_virtual_activate(&reb, &io, &spec, 1u) != FX_OK) return 17;
        uint8_t out[16] = {0};
        if (fx_nvm_virtual_read(&reb, 1u, out, 16u) != 1 || memcmp(out, "GEN3_PAYLOAD!!!!", 16u) != 0) {
            fprintf(stderr, "BUG1 REPRO (fail_slot=%d): data lost or older gen resurrected!\n", fail_slot);
            return 18;
        }
    }

    /* 2) #155 Item 1: torn clear() after 1 unlink NEVER resurrects erased secret from slot 0 or slot 1! */
    for (int extra_step = 0; extra_step <= 1; ++extra_step) {
        static FxNvmVirtualStore st, reb;
        memset(&st, 0, sizeof(st));
        memset(&reb, 0, sizeof(reb));
        memset(g_vfs, 0, sizeof(g_vfs));
        memset(g_fds, 0, sizeof(g_fds));
        g_fail_unlink_slot = -1; g_fail_after_unlinks = -1; g_tear_write_bytes = -1;
        if (fx_nvm_virtual_activate(&st, &io, &spec, 1u) != FX_OK) return 20;
        if (extra_step) {
            if (!fx_nvm_virtual_write(&st, 1u, "PRE_SEED_PAYLOAD", 16u) || fx_nvm_virtual_poll_flush(&st, 15000u, 1) != FX_OK) return 21;
        }
        if (!fx_nvm_virtual_write(&st, 1u, "SECRET_OLD_GEN!!", 16u) || fx_nvm_virtual_poll_flush(&st, 25000u, 1) != FX_OK) return 22;
        if (!fx_nvm_virtual_erase(&st, 1u) || fx_nvm_virtual_poll_flush(&st, 35000u, 1) != FX_OK) return 23;

        g_unlinks_done = 0;
        g_fail_after_unlinks = 1; /* Power cut right after first slot unlink! */
        if (fx_nvm_virtual_clear(&st, &spec, 1u) != FX_IO) return 24;
        g_fail_after_unlinks = -1;

        memset(ram, 0xAA, sizeof(ram));
        if (fx_nvm_virtual_activate(&reb, &io, &spec, 1u) != FX_OK) return 25;
        uint8_t out[16] = {0};
        if (fx_nvm_virtual_read(&reb, 1u, out, 16u) != 0 || !fx_nvm_virtual_is_erased(&reb, 1u) ||
            memcmp(ram, "SECRET_OLD_GEN!!", 16u) == 0) {
            fprintf(stderr, "NVM_CLEAR_TORN REPRO (extra=%d): resurrected SECRET_OLD_GEN!!\n", extra_step);
            return 26;
        }
    }

    /* 2b) #160 Item 1: clear() when older slot fails open() transiently (FX_NVM_LOAD_UNCERTAIN):
     *     - if unlink(older) also fails, preserve newer winner (never resurrect stale gen)!
     *     - if unlink(older) succeeds, delete both slots cleanly and return FX_OK! */
    for (int older_slot = 0; older_slot <= 1; ++older_slot) {
        for (int unlink_also_fails = 0; unlink_also_fails <= 1; ++unlink_also_fails) {
            static FxNvmVirtualStore st, reb;
            memset(&st, 0, sizeof(st));
            memset(&reb, 0, sizeof(reb));
            memset(g_vfs, 0, sizeof(g_vfs));
            memset(g_fds, 0, sizeof(g_fds));
            g_fail_unlink_slot = -1; g_fail_open_slot = -1; g_fail_after_unlinks = -1; g_tear_write_bytes = -1;
            if (fx_nvm_virtual_activate(&st, &io, &spec, 1u) != FX_OK) return 60;
            if (older_slot == 0) {
                /* First write -> slot 1; second -> slot 0 (old); third -> slot 1 (new winner)! */
                if (!fx_nvm_virtual_write(&st, 1u, "SEED_GEN1_SLOT1!", 16u) || fx_nvm_virtual_poll_flush(&st, 15000u, 1) != FX_OK) return 61;
            }
            if (!fx_nvm_virtual_write(&st, 1u, "STALE_OLDER_GEN!", 16u) || fx_nvm_virtual_poll_flush(&st, 25000u, 1) != FX_OK) return 62;
            if (!fx_nvm_virtual_write(&st, 1u, "FRESH_WINNER_GEN", 16u) || fx_nvm_virtual_poll_flush(&st, 35000u, 1) != FX_OK) return 63;

            g_fail_open_slot = older_slot;
            g_fail_unlink_slot = unlink_also_fails ? older_slot : -1;
            FxResult cr = fx_nvm_virtual_clear(&st, &spec, 1u);
            g_fail_open_slot = -1;
            g_fail_unlink_slot = -1;

            memset(ram, 0, sizeof(ram));
            if (fx_nvm_virtual_activate(&reb, &io, &spec, 1u) != FX_OK) return 64;
            uint8_t out[16] = {0};
            if (unlink_also_fails) {
                if (cr != FX_IO) return 65;
                if (fx_nvm_virtual_read(&reb, 1u, out, 16u) != 1 || memcmp(out, "FRESH_WINNER_GEN", 16u) != 0) {
                    fprintf(stderr, "BUG_160_1 REPRO (older=%d): resurrected STALE_OLDER_GEN!\n", older_slot);
                    return 66;
                }
            } else {
                /* H-02 fail-closed: non-ENOENT open() error still reports FX_IO / VOLATILE while unlinking both slots! */
                if (cr != FX_IO || fx_nvm_virtual_status(&st, 1, 0) != FX_NVM_STATUS_VOLATILE) return 67;
                if (fx_nvm_virtual_read(&reb, 1u, out, 16u) != 0) return 68;
            }
        }
    }

    /* 3) #155 Item 3: startup_files.c short-write loop (1-byte & 7-byte legal short writes + stalled/overrun guards)
     *    and #155 Item 2: torn fx_startup_reset() never resurrects FX_STARTUP_AUTO ON! */
    static const FxStartupFileProfile prof = {
        .open = sf_open, .read = sf_read, .write = sf_write,
        .close = sf_close, .remove = sf_remove,
        .paths = {"0", "1", "2"}, .missing = UINT32_C(0x80000010),
    };
    _Atomic uint32_t sd_ep = 0u;
    for (int toggle_order = 0; toggle_order <= 1; ++toggle_order) {
        memset(&g_sf, 0, sizeof(g_sf));
        g_sf.fail_after_removes = -1;
        g_sf.max_chunk = toggle_order ? 7u : 1u; /* Legal 1-byte and 7-byte short writes! */
        FxStartupFiles files = {0};
        files.profile = &prof;
        files.shutdown_epoch = &sd_ep;
        FxStartupIO sio;
        if (fx_startup_files(&sio, &files) != FX_OK) return 30;
        FxStartup s;
        fx_startup_init_profile(&s, 0, 110u);
        if (fx_startup_inspect(&s, &sio) != FX_OK) return 31;
        /* Toggle so winner (AUTO OFF) lands in CFG0 (toggle_order==0) or CFG1 (toggle_order==1) while peer has AUTO ON! */
        if (toggle_order == 0) {
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 32; /* CFG0 gen1 AUTO ON */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO) != FX_OK) return 33;                   /* CFG1 gen2 AUTO OFF */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 34; /* CFG0 gen3 AUTO ON */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO) != FX_OK) return 35;                   /* CFG1 gen4 AUTO OFF? Wait: slot flips 0->1->0->1; do 1 more so CFG0 is gen5 AUTO OFF! */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 36; /* CFG0 gen5 AUTO ON */
        }
        /* Explicitly place AUTO ON in older slot and AUTO OFF in newer winner slot (both orientations): */
        memset(&g_sf, 0, sizeof(g_sf));
        g_sf.fail_after_removes = -1;
        g_sf.max_chunk = 1u;
        fx_startup_init_profile(&s, 0, 110u);
        if (fx_startup_inspect(&s, &sio) != FX_OK) return 37;
        if (toggle_order == 0) {
            /* CFG0 = gen 1 AUTO OFF -> CFG1 = gen 2 AUTO ON -> CFG0 = gen 3 AUTO OFF (winner = CFG0, older = CFG1 AUTO ON!) */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 38; /* CFG0 gen1 AUTO ON */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO) != FX_OK) return 39;                   /* CFG1 gen2 AUTO OFF */
        } else {
            /* CFG0 = gen 1 AUTO ON -> CFG1 = gen 2 AUTO OFF -> CFG0 = gen 3 AUTO ON -> wait: make winner = CFG0 AUTO OFF, older = CFG1 AUTO ON! */
            s.slot = 0u; /* first write targets CFG1 */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 40; /* CFG1 gen1 AUTO ON */
            if (fx_startup_configure(&s, &sio, FX_STARTUP_DEMO) != FX_OK) return 41;                   /* CFG0 gen2 AUTO OFF */
        }
        g_sf.removes_done = 0;
        g_sf.fail_after_removes = 1; /* Power cut right after first slot remove! */
        if (fx_startup_reset(&s, &sio, FX_STARTUP_DEMO) != FX_IO) return 42;
        g_sf.fail_after_removes = -1;

        FxStartup reb_s;
        fx_startup_init_profile(&reb_s, 0, 110u);
        if (fx_startup_inspect(&reb_s, &sio) != FX_OK || (reb_s.desired & FX_STARTUP_AUTO) != 0u) {
            fprintf(stderr, "STARTUP_RESET_TORN REPRO (order=%d): desired=%u resurrected AUTO!\n",
                    toggle_order, reb_s.desired);
            return 43;
        }
    }

    /* Stalled 0-byte write and over-reported write in create_record must fail closed with FX_IO */
    {
        memset(&g_sf, 0, sizeof(g_sf));
        g_sf.fail_after_removes = -1;
        FxStartupFiles files = {0};
        files.profile = &prof;
        files.shutdown_epoch = &sd_ep;
        FxStartupIO sio;
        if (fx_startup_files(&sio, &files) != FX_OK) return 44;
        uint8_t dummy[64] = {0};
        g_sf.zero_write = 1;
        if (sio.create(sio.context, FX_STARTUP_CFG0, dummy, 64u) != FX_IO) return 45;
        g_sf.zero_write = 0;
        g_sf.over_write = 1;
        if (sio.create(sio.context, FX_STARTUP_CFG0, dummy, 64u) != FX_IO) return 46;
        g_sf.over_write = 0;
    }

    /* 4) #154 Item 2: preemptive SHUTDOWN_CANCEL (Window A & Window B) never poisons startup.error,
     *    while genuine end_cleanup timeout positive control DOES set FX_TIMEOUT! */
    static const FxStartupFileProfile prof_cancel = {
        .open = sf_open, .read = sf_read_cancel_hook, .write = sf_write,
        .close = sf_close, .remove = sf_remove,
        .paths = {"0", "1", "2"}, .missing = UINT32_C(0x80000010),
    };
    for (int win = 0; win < 3; ++win) {
        memset(&g_ss, 0, sizeof(g_ss));
        memset(&g_ssf, 0, sizeof(g_ssf));
        memset(&g_sf, 0, sizeof(g_sf));
        g_sf.fail_after_removes = -1;
        g_cancel_in_stop = 0;
        g_cancel_after_flag_read = 0;
        fx_startup_service_init(&g_ss, 110u, (FxStartupBackend){NULL, b_act, b_hlth, b_stop, b_tok});
        g_ssf.profile = &prof_cancel;
        g_ssf.shutdown_epoch = &g_ss.shutdown_epoch;
        if (fx_startup_files(&g_ss.io, &g_ssf) != FX_OK) return 50;
        g_ss.journal.desired = FX_STARTUP_DEMO | FX_STARTUP_AUTO;
        /* Seed CFG0 with AUTO ON */
        FxStartup seed;
        fx_startup_init_profile(&seed, 0, 110u);
        (void)fx_startup_inspect(&seed, &g_ss.io);
        if (fx_startup_configure(&seed, &g_ss.io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) != FX_OK) return 51;

        fx_startup_service_tick(&g_ss);
        fx_startup_service_tick(&g_ss);
        if (atomic_load(&g_ss.phase) != FX_STARTUP_RUNNING || atomic_load(&g_ss.error) != FX_OK) return 52;

        uint32_t ep = fx_startup_service_begin_shutdown(&g_ss);
        if (win == 0) g_cancel_in_stop = 1;
        else if (win == 1) g_cancel_after_flag_read = 1;
        else fx_startup_service_end_cleanup(&g_ss, ep); /* Positive control: genuine 2s timeout without cancel */

        fx_startup_service_tick(&g_ss);
        g_cancel_in_stop = 0;
        g_cancel_after_flag_read = 0;
        fx_startup_service_tick(&g_ss);

        if (win < 2) {
            if (atomic_load(&g_ss.error) != FX_OK || atomic_load(&g_ss.phase) != FX_STARTUP_RUNNING ||
                !g_ss.journal.owned || !g_sf.present[FX_STARTUP_FLAG]) {
                fprintf(stderr, "BUG2 REPRO (win=%d): error=%u phase=%u owned=%u flag=%d\n",
                        win, atomic_load(&g_ss.error), atomic_load(&g_ss.phase),
                        g_ss.journal.owned, g_sf.present[FX_STARTUP_FLAG]);
                return 53 + win;
            }
        } else {
            if (atomic_load(&g_ss.error) != FX_TIMEOUT) {
                fprintf(stderr, "BUG2 POSITIVE CONTROL FAILED: end_cleanup did not record FX_TIMEOUT (%u)\n",
                        atomic_load(&g_ss.error));
                return 56;
            }
        }
    }

    puts("STEP3_PERSIST_CANCEL_OK");
    return 0;
}
'''
        out = _run_host_c(
            self,
            [
                'src/nvm_virtual.c',
                'src/nvm_virtual_codec.c',
                'src/startup.c',
                'src/startup_files.c',
                'src/startup_service.c',
                'src/memory.c',
            ],
            code,
        )
        self.assertIn('STEP3_PERSIST_CANCEL_OK', out)


if __name__ == '__main__':
    unittest.main()
