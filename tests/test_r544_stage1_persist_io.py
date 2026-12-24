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
        tc.skipTest('host C compiler unavailable')
    with tempfile.TemporaryDirectory(prefix='fenestra-s1-persist-') as tmp:
        td = Path(tmp)
        src = td / 'test_driver.c'
        exe = td / ('test_driver.exe' if os.name == 'nt' else 'test_driver')
        src.write_text(code, encoding='utf-8')
        san_flags = []
        if 'clang' in Path(cc).name.lower():
            san_flags = ['-fsanitize=undefined', '-fsanitize-trap=undefined']
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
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


if __name__ == '__main__':
    unittest.main()
