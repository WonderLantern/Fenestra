"""Stage-4 Core closure tests: nor.c, debug.c, and services.c.

Exercises uncovered NOR heapsort/overlap/alias/store/image-fault paths,
FXDB STATUS/MODULE/LOGS/replay/error wire-protocol paths, and service
region-overlap/capability-dispatch/discovery-cleanup paths under ASan+UBSan.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, srcs: list[Path], harness: str) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4NorDebugServicesClosureTests(unittest.TestCase):
    def test_nor_window_heapsort_overlap_store_and_image_faults(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_nor.h"
#include "fenestra_overlay_ranges.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32));
}

typedef struct {
    uint8_t backing[1024];
    uint64_t base_mapped;
    FxResult fail_status;
    int fail_after_calls;
    int calls;
} FakeWords;

static FxResult fake_words(void *ctx, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t count) {
    (void)phys;
    FakeWords *fw = ctx;
    fw->calls++;
    if (fw->fail_status != FX_OK && fw->calls > fw->fail_after_calls)
        return fw->fail_status;
    uint64_t off = mapped - fw->base_mapped;
    assert(off + count * 4u <= sizeof(fw->backing));
    for (uint32_t i = 0u; i < count; ++i) {
        const uint8_t *p = fw->backing + off + i * 4u;
        out[i] = (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
    }
    return FX_OK;
}

typedef struct {
    uint32_t offset;
    uint8_t fill;
    uint32_t len;
} FragSpec;

static uint32_t make_recipe(uint8_t *out, uint32_t cap, const uint8_t app[32],
                            uint64_t orig_offset, const uint8_t *orig, uint32_t orig_len,
                            const FragSpec *frags, uint32_t nfrags) {
    memset(out, 0, cap);
    uint8_t orig_sha[32], res_sha[32], patched[256];
    assert(orig_len <= sizeof(patched));
    memcpy(patched, orig, orig_len);
    for (uint32_t i = 0u; i < nfrags; ++i)
        memset(patched + frags[i].offset, frags[i].fill, frags[i].len);
    fx_sha256(orig, orig_len, orig_sha);
    fx_sha256(patched, orig_len, res_sha);

    uint32_t ver_off = FX_RANGE_HEADER_BYTES;
    uint32_t tbl_off = ver_off + FX_RANGE_VERSION_BYTES;
    uint32_t data_cur = tbl_off + nfrags * FX_RANGE_SEGMENT_BYTES;
    for (uint32_t i = 0u; i < nfrags; ++i) {
        uint8_t *e = out + tbl_off + i * FX_RANGE_SEGMENT_BYTES;
        put32(e + 0u, frags[i].offset);
        put32(e + 4u, frags[i].offset + frags[i].len);
        put32(e + 8u, data_cur);
        put32(e + 12u, 0u);
        memset(out + data_cur, frags[i].fill, frags[i].len);
        data_cur += frags[i].len;
    }
    assert(data_cur <= cap);
    memcpy(out + 0u, "FNR1", 4u);
    put32(out + 4u, 1u);
    put32(out + 8u, data_cur);
    put32(out + 12u, 1u);
    uint8_t *v = out + ver_off;
    memcpy(v + 0u, app, 32u);
    memcpy(v + 32u, orig_sha, 32u);
    memcpy(v + 64u, res_sha, 32u);
    put64(v + 96u, orig_offset);
    put32(v + 104u, orig_len);
    put32(v + 108u, nfrags);
    put32(v + 112u, tbl_off);
    put32(v + 116u, 0u);
    return data_cur;
}

typedef struct {
    uint8_t *buf;
    uint32_t cap;
    uint64_t token;
    int release_calls;
} FakeMem;

static FxResult fm_reserve(void *c, uint32_t bytes, FxOverlayAllocation *out) {
    (void)bytes;
    FakeMem *m = c;
    out->token = m->token;
    out->data = m->buf;
    out->capacity = m->cap;
    return FX_OK;
}
static FxResult fm_release(void *c, uint64_t token) {
    (void)token;
    FakeMem *m = c;
    m->release_calls++;
    return FX_OK;
}

int main(void) {
    static uint8_t aligned_backing[1024] __attribute__((aligned(16)));
    FakeWords fw;
    memset(&fw, 0, sizeof(fw));
    for (uint32_t i = 0u; i < 1024u; ++i) {
        aligned_backing[i] = (uint8_t)(i & 0xffu);
        fw.backing[i] = (uint8_t)(i & 0xffu);
    }
    fw.base_mapped = (uint64_t)(uintptr_t)aligned_backing;

    FxNorWindow win = {
        .geometry = {.mapped = fw.base_mapped, .physical = 0x100000u, .offset = 0x1000u, .bytes = 512u},
        .access = {.context = &fw, .words = fake_words},
    };
    uint32_t actual = 0u;
    uint8_t out_buf[512];

    /* 1. fx_nor_window_read destination aliasing mapped range (L37) */
    assert(fx_nor_window_read(&win, 0x1000u, aligned_backing + 16u, 32u, &actual) == FX_ARGUMENT);

    /* 2. fx_nor_window_read first-chunk hard error returns error with actual == 0 (L52) */
    fw.fail_status = FX_IO;
    fw.fail_after_calls = 0;
    fw.calls = 0;
    assert(fx_nor_window_read(&win, 0x1000u, out_buf, 64u, &actual) == FX_IO);
    assert(actual == 0u);
    fw.fail_status = FX_OK;

    /* 3. Build 3 separate verified recipes whose fragments are intentionally out-of-order
     *    across recipes so fx_nor_view_init exercises full heap sort (sift/exchange L63-71). */
    uint8_t app[32];
    memset(app, 0x77, sizeof(app));
    FxOverlayRangeIO orig_io = {.context = &win, .read = fx_nor_window_read};

    uint8_t rec_a[512], rec_b[512], rec_c[512], rec_ov[512];
    FragSpec fa[] = {{200u, 0xA1u, 12u}, {240u, 0xA2u, 8u}};
    FragSpec fb[] = {{16u, 0xB1u, 8u}, {80u, 0xB2u, 16u}};
    FragSpec fc[] = {{4u, 0xC1u, 4u}, {140u, 0xC2u, 12u}};
    FragSpec fov[] = {{204u, 0xDDu, 8u}}; /* overlaps rec_a [200..212) */

    uint32_t la = make_recipe(rec_a, sizeof(rec_a), app, 0x1000u, fw.backing, 256u, fa, 2u);
    uint32_t lb = make_recipe(rec_b, sizeof(rec_b), app, 0x1000u, fw.backing, 256u, fb, 2u);
    uint32_t lc = make_recipe(rec_c, sizeof(rec_c), app, 0x1000u, fw.backing, 256u, fc, 2u);
    uint32_t lov = make_recipe(rec_ov, sizeof(rec_ov), app, 0x1000u, fw.backing, 256u, fov, 1u);

    FxOverlayRangeOriginal orig_desc = {.data = NULL, .bytes = 256u, .offset = 0x1000u};
    memcpy(orig_desc.application_sha256, app, 32u);
    uint8_t vscratch[128];

    FxOverlayRangeView va, vb, vc, vov;
    assert(fx_overlay_ranges_init_io(&va, rec_a, la, &orig_desc, &orig_io) == FX_OK);
    while (fx_overlay_ranges_verify_io(&va, vscratch, sizeof(vscratch)) == FX_BUSY) {}
    assert(va.verified == 1u);

    assert(fx_overlay_ranges_init_io(&vb, rec_b, lb, &orig_desc, &orig_io) == FX_OK);
    while (fx_overlay_ranges_verify_io(&vb, vscratch, sizeof(vscratch)) == FX_BUSY) {}
    assert(vb.verified == 1u);

    assert(fx_overlay_ranges_init_io(&vc, rec_c, lc, &orig_desc, &orig_io) == FX_OK);
    while (fx_overlay_ranges_verify_io(&vc, vscratch, sizeof(vscratch)) == FX_BUSY) {}
    assert(vc.verified == 1u);

    assert(fx_overlay_ranges_init_io(&vov, rec_ov, lov, &orig_desc, &orig_io) == FX_OK);
    while (fx_overlay_ranges_verify_io(&vov, vscratch, sizeof(vscratch)) == FX_BUSY) {}
    assert(vov.verified == 1u);

    FxNorFragment frags[16];
    FxNorView nview;
    uint32_t req = 0u;

    /* Overlapping fragments across recipes -> FX_INTEGRITY (L116) */
    const FxOverlayRangeView *ov_list[2] = {&va, &vov};
    assert(fx_nor_view_init(&nview, orig_io, 0x1000u, 512u, app, ov_list, 2u, frags, 16u, &req) == FX_INTEGRITY);

    /* Non-overlapping unsorted recipes -> sorts 6 fragments cleanly (L63-71) */
    const FxOverlayRangeView *ok_list[3] = {&va, &vb, &vc};
    assert(fx_nor_view_init(&nview, orig_io, 0x1000u, 512u, app, ok_list, 3u, frags, 16u, &req) == FX_OK);
    assert(req == 6u);

    /* check_read aliasing window->geometry.mapped (L129, L131) */
    assert(fx_nor_view_read(&nview, 0x1000u, aligned_backing + 8u, 32u, &actual) == FX_ARGUMENT);

    /* Verify sorted readback matches patched bytes */
    assert(fx_nor_view_read(&nview, 0x1000u, out_buf, 256u, &actual) == FX_OK);
    assert(actual == 256u);
    assert(out_buf[4] == 0xC1u && out_buf[16] == 0xB1u && out_buf[80] == 0xB2u);
    assert(out_buf[140] == 0xC2u && out_buf[200] == 0xA1u && out_buf[240] == 0xA2u);

    /* 4. fx_nor_store_publish defensive states (L220, L226, L228) */
    FxNorStore store;
    assert(fx_nor_store_init(&store, orig_io, 0x1000u, 512u) == FX_OK);
    uint64_t rev = 0u;

    /* NULL snapshot->view -> FX_STATE (L220) */
    FxNorSnapshot bad_snap = {0};
    assert(fx_nor_store_publish(&store, 1u, &bad_snap, &rev) == FX_STATE);

    /* Dirty snapshot (unowned but readers != 0) -> resets store & FX_STATE (L228) */
    FxNorSnapshot dirty_snap = {.view = &nview, .readers = 1u};
    assert(fx_nor_store_publish(&store, 1u, &dirty_snap, &rev) == FX_STATE);
    assert(atomic_load(&dirty_snap.store) == NULL);

    /* Publish valid snapshot, then try to publish same snapshot into a second store -> L226 FX_STATE */
    FxNorSnapshot good_snap = {.view = &nview};
    assert(fx_nor_store_publish(&store, 1u, &good_snap, &rev) == FX_OK);
    assert(rev == 2u);

    FxNorStore store2;
    assert(fx_nor_store_init(&store2, orig_io, 0x1000u, 512u) == FX_OK);
    assert(fx_nor_store_publish(&store2, 1u, &good_snap, &rev) == FX_STATE);

    /* 5. fx_nor_image_begin uncertain allocation aliasing mapped source -> L333 FX_INTEGRITY, NO release */
    FxNorImage img1 = {0};
    FakeMem fm_alias = {.buf = aligned_backing, .cap = 256u, .token = 1u, .release_calls = 0};
    FxOverlayMemory om_alias = {.context = &fm_alias, .reserve = fm_reserve, .release = fm_release};
    assert(fx_nor_image_begin(&img1, &store, 0x1000u, 64u, om_alias) == FX_INTEGRITY);
    assert(img1.phase == FX_NOR_IMAGE_UNCERTAIN);
    assert(fm_alias.release_calls == 0);
    assert(fx_nor_image_finish(&img1) == FX_CLOSE);

    /* 6. fx_nor_image_step hard I/O error -> L348 FX_NOR_IMAGE_FAILED */
    uint8_t dst_copy[256];
    FxNorImage img2 = {0};
    FakeMem fm_ok = {.buf = dst_copy, .cap = sizeof(dst_copy), .token = 2u, .release_calls = 0};
    FxOverlayMemory om_ok = {.context = &fm_ok, .reserve = fm_reserve, .release = fm_release};
    assert(fx_nor_image_begin(&img2, &store, 0x1000u, 128u, om_ok) == FX_OK);
    fw.fail_status = FX_IO;
    fw.fail_after_calls = 0;
    fw.calls = 0;
    assert(fx_nor_image_step(&img2, 64u) == FX_IO);
    assert(img2.phase == FX_NOR_IMAGE_FAILED && img2.failure == FX_IO);
    assert(fx_nor_image_cancel(&img2) == FX_OK);
    assert(fm_ok.release_calls == 1);

    puts("NOR_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_nor_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'nor_closure',
                [
                    ROOT / 'src' / 'nor.c',
                    ROOT / 'src' / 'overlay_ranges.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                harness,
            )
            self.assertIn('NOR_CLOSURE_PASS', out)

    def test_debug_protocol_status_module_and_services_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_debug.h"
#include "fenestra_extension_services.h"
#include "fenestra_services.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32));
}

static void make_dbg_frame(uint8_t frame[FX_DEBUG_HEADER], uint16_t op, uint32_t id, uint64_t sess) {
    memset(frame, 0, FX_DEBUG_HEADER);
    memcpy(frame, "FXDB", 4u);
    frame[4] = 1u;
    frame[5] = 0u;
    frame[6] = (uint8_t)op;
    frame[7] = (uint8_t)(op >> 8);
    put32(frame + 8u, id);
    put32(frame + 12u, 0u);
    put64(frame + 16u, sess);
    put32(frame + 24u, 0u);
    put32(frame + 28u, fx_debug_crc(frame, FX_DEBUG_HEADER));
}

static void send_and_read(FxDebug *d, const uint8_t *frame, uint64_t now, uint8_t *resp, uint32_t *rlen) {
    uint32_t consumed = 0u;
    assert(fx_debug_feed(d, frame, FX_DEBUG_HEADER, now, &consumed) == FX_OK);
    assert(consumed == FX_DEBUG_HEADER);
    assert(fx_debug_read(d, resp, 512u, rlen) == FX_OK);
    assert(*rlen >= FX_DEBUG_HEADER);
    assert(get32(resp + 28u) == fx_debug_crc(resp, *rlen));
}

/* Mock FxModuleDirectory returning 1 disabled manifest entry to hit kept==0 (services.c L346) */
typedef struct {
    int listed;
} DisabledDir;

static FxResult d_open(void *c) { ((DisabledDir *)c)->listed = 0; return FX_OK; }
static FxResult d_next(void *c, FxModuleDirectoryEntry *ent) {
    DisabledDir *d = c;
    memset(ent, 0, sizeof(*ent));
    if (d->listed == 0) {
        d->listed = 1;
        strcpy(ent->name, "sample.wlm");
        ent->bytes = FX_MODULE_HEADER + 24u + 16u;
        return FX_OK;
    }
    if (d->listed == 1) {
        d->listed = 2;
        strcpy(ent->name, "sample.wlm.disabled");
        ent->bytes = 0u;
        return FX_OK;
    }
    return FX_EMPTY;
}
static FxResult d_close(void *c) { (void)c; return FX_OK; }
static FxResult d_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *actual) {
    (void)c; (void)name;
    /* Minimal valid services-ABI v1 package for discovery */
    uint8_t fw[32];
    memset(fw, 0x42, sizeof(fw));
    memset(dst, 0, cap);
    uint32_t code_off = FX_MODULE_HEADER + 24u;
    uint32_t total = code_off + 16u;
    memcpy(dst, "FENESTRA", 8u);
    put32(dst + 8u, 2u);
    put32(dst + 12u, FX_MODULE_HEADER);
    put32(dst + 16u, FX_ABI);
    put32(dst + 20u, FX_ISA_AARCH64);
    memcpy(dst + 24u, fw, 32u);
    put32(dst + 88u, total);
    put32(dst + 92u, 4096u);
    put32(dst + 96u, 0u);
    put32(dst + 100u, 1u);
    put32(dst + 104u, 0u);
    put64(dst + 108u, FX_SDK_QUERY);
    put32(dst + 116u, FX_MODULE_ENTRY_SERVICES);
    uint8_t *s0 = dst + FX_MODULE_HEADER;
    put32(s0 + 0u, 0u);
    put32(s0 + 4u, code_off);
    put32(s0 + 8u, 16u);
    put32(s0 + 12u, 16u);
    put32(s0 + 16u, FX_READ | FX_EXECUTE);
    put32(s0 + 20u, 4096u);
    uint8_t h[32];
    fx_sha256(dst + FX_MODULE_HEADER, total - FX_MODULE_HEADER, h);
    memcpy(dst + 56u, h, 32u);
    *actual = total;
    return FX_OK;
}
static void *m_alloc(void *c, uint32_t bytes) { (void)c; return malloc(bytes); }
static void m_free(void *c, void *p) { (void)c; free(p); }

static uint32_t g_backend_ops = 0u;
static FxResult svc_backend(void *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)a;
    g_backend_ops |= (1u << (q->operation & 31u));
    return FX_OK;
}
static FxResult svc_stop(void *c, uint32_t panic) { (void)c; (void)panic; return FX_OK; }

int main(void) {
    /* --- Part A: src/debug.c (all 17 open lines: status() + FX_DBG_MODULE) --- */
    FxLoader loader;
    fx_loader_init(&loader, FX_SDK_CAPS, 65536u);
    loader.runtime.phase = FX_ACTIVE;
    loader.runtime.generation = 7u;
    loader.runtime.reserved_bytes = 8192u;
    loader.runtime.ram_budget = 65536u;
    loader.runtime.first_fault.reason = FX_IO;
    loader.runtime.fault_count = 1u;
    loader.module.prepared = 1u;
    loader.module.bytes = 4096u;
    loader.module.entry_offset = 64u;
    loader.card.verified = 1u;
    loader.card.bytes = 512u;
    loader.card.read_calls = 2u;
    memset(loader.package_sha256, 0xAB, 32u);
    memset(loader.target_firmware_sha256, 0xCD, 32u);

    FxDebug dbg;
    fx_debug_init(&dbg, &loader);
    fx_debug_enable(&dbg, 1);
    assert(fx_debug_connect(&dbg, 100u, 1000u) == FX_OK);
    fx_debug_log(&dbg, 2u, 1001u, "hello-debug");

    uint8_t frame[FX_DEBUG_HEADER], resp[512];
    uint32_t rlen = 0u;

    /* HELLO */
    make_dbg_frame(frame, FX_DBG_HELLO, 1u, 0u);
    send_and_read(&dbg, frame, 1002u, resp, &rlen);
    assert(get32(resp + 24u) == (0x80000000u | (uint32_t)FX_OK));
    assert(rlen == FX_DEBUG_HEADER + 64u);

    /* STATUS (L74-81) */
    make_dbg_frame(frame, FX_DBG_STATUS, 2u, 100u);
    send_and_read(&dbg, frame, 1003u, resp, &rlen);
    assert(get32(resp + 24u) == (0x80000000u | (uint32_t)FX_OK));
    assert(rlen == FX_DEBUG_HEADER + 72u);
    assert(get32(resp + 32u) == FX_ABI);
    assert(get32(resp + 36u) == (uint32_t)FX_ACTIVE);
    assert(get32(resp + 40u) == 7u);
    assert(get32(resp + 76u) == 1u); /* fault_count */

    /* MODULE (L116-125) */
    make_dbg_frame(frame, FX_DBG_MODULE, 3u, 100u);
    send_and_read(&dbg, frame, 1004u, resp, &rlen);
    assert(get32(resp + 24u) == (0x80000000u | (uint32_t)FX_OK));
    assert(rlen == FX_DEBUG_HEADER + 96u);
    assert(get32(resp + 32u) == 1u);
    assert(get32(resp + 36u) == 4096u);
    assert(get32(resp + 40u) == 64u);
    assert(resp[64] == 0xAB && resp[96] == 0xCD);

    /* LOGS */
    make_dbg_frame(frame, FX_DBG_LOGS, 4u, 100u);
    send_and_read(&dbg, frame, 1005u, resp, &rlen);
    assert(get32(resp + 32u) == 1u);

    /* Replay exact previous frame -> cached response */
    send_and_read(&dbg, frame, 1006u, resp, &rlen);
    assert(get32(resp + 32u) == 1u);

    /* Unknown opcode -> FX_CAPABILITY */
    make_dbg_frame(frame, 0x99u, 5u, 100u);
    send_and_read(&dbg, frame, 1007u, resp, &rlen);
    assert(get32(resp + 24u) == (0x80000000u | (uint32_t)FX_CAPABILITY));

    /* --- Part B: src/services.c (all 8 open lines) --- */
    /* 1. Discovery where all found modules are disabled -> kept==0 destroys found (L346) */
    DisabledDir dd = {0};
    FxModuleDirectory mdir = {.context = &dd, .open = d_open, .next = d_next, .read = d_read, .close = d_close};
    FxIndexMemory imem = {.context = NULL, .allocate = m_alloc, .release = m_free};
    uint8_t fw[32], scratch[1024];
    memset(fw, 0x42, sizeof(fw));
    FxModuleInventory found = {0};
    FxAllocationObserver obs_none = {0};
    assert(fx_modules_discover_accounted_ex(&mdir, fw, FX_SDK_CAPS, scratch, sizeof(scratch),
                                            &found, imem, obs_none, obs_none, 0u) == FX_OK);
    assert(found.count == 0u && found.entries == NULL);

    /* 2. Region overlap rejection (L390-392) */
    FxServiceOwner svc;
    fx_service_init(&svc, 1u, 1u, FX_SDK_CAPS | FX_SDK_SUBSTITUTION | FX_SDK_ACCELERATOR,
                    (FxServiceBackend){NULL, svc_backend, svc_stop});
    uint8_t mem_buf[256];
    uint32_t rid1 = 0u, rid2 = 0u;
    assert(fx_service_region(&svc, "r1", mem_buf, 128u, FX_REGION_READ | FX_REGION_WRITE, &rid1) == FX_OK);
    assert(fx_service_region(&svc, "r_ov", mem_buf + 64u, 128u, FX_REGION_READ, &rid2) == FX_ARGUMENT);
    assert(fx_service_region(&svc, "r2", mem_buf + 128u, 128u, FX_REGION_READ, &rid2) == FX_OK);

    /* 3. Capability dispatch for FILE_OPEN/CHUNK/CLOSE (L451), SUBSTITUTION (L457), ACCELERATOR (L458) */
    const uint32_t ops[5] = {
        FX_S_FILE_OPEN, FX_S_FILE_CHUNK, FX_S_FILE_CLOSE, FX_S_SUBSTITUTION, FX_S_ACCELERATOR
    };
    for (uint32_t i = 0u; i < 5u; ++i) {
        FxServiceRequest q = {.generation = 1u, .sequence = i + 1u, .operation = ops[i]};
        FxServiceReply a = {0};
        assert(fx_service_dispatch(&svc, &q, &a) == FX_OK);
    }
    assert(g_backend_ops != 0u);

    /* 4. Rejected request error path (L558: stale generation / bad sequence) */
    FxServiceRequest bad_q = {.generation = 999u, .sequence = 6u, .operation = FX_S_QUERY};
    FxServiceReply bad_a = {0};
    assert(fx_service_dispatch(&svc, &bad_q, &bad_a) == FX_STALE);
    assert(bad_a.result == (uint32_t)FX_STALE);

    puts("DEBUG_SERVICES_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_dbgs_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'debug_services_closure',
                [
                    ROOT / 'src' / 'debug.c',
                    ROOT / 'src' / 'loader.c',
                    ROOT / 'src' / 'card.c',
                    ROOT / 'src' / 'runtime.c',
                    ROOT / 'src' / 'exec.c',
                    ROOT / 'src' / 'services.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                harness,
            )
            self.assertIn('DEBUG_SERVICES_CLOSURE_PASS', out)


if __name__ == '__main__':
    unittest.main()
