"""Regression and ecosystem tests for R8 remediation and Day-0 multi-model expansion."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import build_dist
import export_sdk
import module_manifest
import platform_profiles
import ptp_contract


def _compiler() -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        raise unittest.SkipTest('clang or gcc required')
    return cc


def _compile_and_run(test_case: unittest.TestCase, prefix: str, sources: list[str], fixture_c: str) -> None:
    cc = _compiler()
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=build) as tmp:
        folder = Path(tmp)
        src = folder / 'fixture.c'
        src.write_text('#define _CRT_SECURE_NO_WARNINGS\n' + fixture_c, encoding='ascii')
        exe = folder / 'fixture.exe'
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-I', 'include', *sources, str(src), '-o', str(exe),
        ]
        built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
        test_case.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        ran = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=30)
        test_case.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)


class R8AndEcosystemTests(unittest.TestCase):
    def test_start03_shared_enable_ui_state_table(self):
        """Canonical Enable state precedence table shared across ZR, Z9, and Day-0 ports."""
        fixture = r'''
#include "fenestra_startup_ui.h"
#include <assert.h>

int main(void) {
    /* Interactivity */
    assert(fx_startup_enable_interactive(0, FX_STARTUP_READY) == 1);
    assert(fx_startup_enable_interactive(0, FX_STARTUP_ARMED) == 1);
    assert(fx_startup_enable_interactive(0, FX_STARTUP_RUNNING) == 1);
    assert(fx_startup_enable_interactive(0, FX_STARTUP_UNCHECKED) == 0);
    assert(fx_startup_enable_interactive(0, FX_STARTUP_IO_ERROR) == 0);
    assert(fx_startup_enable_interactive(1, FX_STARTUP_READY) == 0);

    /* Precedence: Stopping > Checking > Card error > Saving > Save error > Error/Active > Loading > Safe mode > Next On > Off */
    assert(fx_startup_enable_state(1, FX_STARTUP_UNCHECKED, FX_STARTUP_AUTO, 1u, 1, FX_IO, 1, 1, 1) == FX_ENABLE_STOPPING);
    assert(fx_startup_enable_state(0, FX_STARTUP_UNCHECKED, FX_STARTUP_AUTO, 1u, 1, FX_IO, 1, 1, 1) == FX_ENABLE_CHECKING_CARD);
    assert(fx_startup_enable_state(0, FX_STARTUP_IO_ERROR, FX_STARTUP_AUTO, 1u, 1, FX_IO, 1, 1, 1) == FX_ENABLE_CARD_ERROR);
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, FX_STARTUP_AUTO, 1u, 1, FX_IO, 1, 1, 1) == FX_ENABLE_SAVING);
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, FX_STARTUP_AUTO, 1u, 0, FX_IO, 1, 1, 1) == FX_ENABLE_SAVE_ERROR);

    /* Runtime error + active module states */
    assert(fx_startup_enable_state(0, FX_STARTUP_RUNNING, FX_STARTUP_AUTO, 0u, 0, FX_OK, 0, 0, 1) == FX_ENABLE_ERROR);
    assert(fx_startup_enable_state(0, FX_STARTUP_RUNNING, 0u, 0u, 0, FX_OK, 0, 0, 1) == FX_ENABLE_NEXT_OFF);
    assert(fx_startup_enable_state(0, FX_STARTUP_RUNNING, FX_STARTUP_AUTO, 0u, 0, FX_OK, 0, 1, 0) == FX_ENABLE_ON);
    assert(fx_startup_enable_state(0, FX_STARTUP_RUNNING, 0u, 0u, 0, FX_OK, 0, 1, 0) == FX_ENABLE_NEXT_OFF);

    /* Loading */
    assert(fx_startup_enable_state(0, FX_STARTUP_ARMED, FX_STARTUP_AUTO, 0u, 0, FX_OK, 0, 0, 0) == FX_ENABLE_LOADING);
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, FX_STARTUP_AUTO, 0u, 0, FX_OK, 1, 0, 0) == FX_ENABLE_LOADING);

    /* START-01: abnormal_flag MUST strictly precede desired AUTO */
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, FX_STARTUP_AUTO, 1u, 0, FX_OK, 0, 0, 0) == FX_ENABLE_SAFE_MODE);
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, 0u, 1u, 0, FX_OK, 0, 0, 0) == FX_ENABLE_SAFE_MODE);

    /* Ordinary idle states */
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, FX_STARTUP_AUTO, 0u, 0, FX_OK, 0, 0, 0) == FX_ENABLE_NEXT_ON);
    assert(fx_startup_enable_state(0, FX_STARTUP_READY, 0u, 0u, 0, FX_OK, 0, 0, 0) == FX_ENABLE_OFF);
    return 0;
}
'''
        _compile_and_run(self, 'r8-start03-', [], fixture)

    def test_audio03_audio04_audio05_contracts(self):
        """AUDIO-03 continuation skips query(); AUDIO-04 permanent STOP fails closed; AUDIO-05 STATUS propagates error."""
        fixture = r'''
#include "fenestra_audio.h"
#include <assert.h>
#include <string.h>

typedef struct {
    uint32_t query_calls;
    uint32_t lookup_calls;
    uint32_t open_calls;
    uint32_t stop_calls;
    int fail_query;
    int fail_lookup;
    FxResult open_result;
    FxResult stop_result;
    FxResult status_result;
    FxStream stream;
} MockAudio;

static FxResult m_query(void *ctx, FxAudioInfo *info) {
    MockAudio *m = ctx;
    ++m->query_calls;
    if (m->fail_query) return FX_IO;
    memset(info, 0, sizeof(*info));
    info->abi = FX_AUDIO_ABI;
    info->bytes = (uint32_t)sizeof(*info);
    info->operations = 0x7fu;
    info->directions = FX_AUDIO_CAPTURE;
    info->formats = 1u << FX_AUDIO_S16;
    info->rate_min = 48000u;
    info->rate_max = 48000u;
    info->channels_max = 2u;
    info->period_min = 256u;
    info->period_max = 1024u;
    return FX_OK;
}

static FxResult m_open(void *ctx, const FxAudioOpen *req, FxStream *stream) {
    MockAudio *m = ctx;
    (void)req;
    assert(stream == &m->stream);
    ++m->open_calls;
    return m->open_result;
}

static FxResult m_start(void *ctx) { (void)ctx; return FX_OK; }
static FxResult m_stop(void *ctx) { MockAudio *m = ctx; ++m->stop_calls; return m->stop_result; }
static FxResult m_close(void *ctx) { (void)ctx; return FX_OK; }
static FxResult m_status(void *ctx, FxAudioStatus *st) {
    MockAudio *m = ctx;
    if (m->status_result != FX_OK) return m->status_result;
    st->frames = 123u;
    return FX_OK;
}

static FxResult m_lookup(void *ctx, uint64_t handle, FxStreamInfo *out) {
    MockAudio *m = ctx;
    ++m->lookup_calls;
    if (m->fail_lookup) return FX_IO;
    memset(out, 0, sizeof(*out));
    out->token = handle;
    out->address = (uint64_t)(uintptr_t)&m->stream;
    out->owner = 7u;
    out->generation = 1u;
    out->payload = 2u * 2u * 256u;
    return FX_OK;
}

int main(void) {
    MockAudio mock;
    memset(&mock, 0, sizeof(mock));
    mock.open_result = FX_BUSY;
    mock.stop_result = FX_IO;
    mock.status_result = FX_IO;

    FxAudioDevice dev;
    memset(&dev, 0, sizeof(dev));
    dev.driver.context = &mock;
    dev.driver.query = m_query;
    dev.driver.open = m_open;
    dev.driver.start = m_start;
    dev.driver.stop = m_stop;
    dev.driver.close = m_close;
    dev.driver.status = m_status;
    dev.lookup_context = &mock;
    dev.stream_lookup = m_lookup;

    FxProviderClient client = {FX_PROVIDER_ABI, (uint32_t)sizeof(FxProviderClient), 7u, 1u};
    FxAudioOpen req = {1u, FX_AUDIO_CAPTURE, 0u, {48000u, 2u, FX_AUDIO_S16, 256u}};
    FxServiceReply rep;
    memset(&rep, 0, sizeof(rep));

    /* First OPEN returns FX_BUSY -> FX_AUDIO_OPENING */
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_OPEN, &req, (uint32_t)sizeof(req), &rep) == FX_BUSY);
    assert(dev.state == FX_AUDIO_OPENING);
    assert(mock.query_calls == 1u && mock.lookup_calls == 1u && mock.open_calls == 1u);

    /* Break query() and stream_lookup() before continuation (AUDIO-03). */
    mock.fail_query = 1;
    mock.fail_lookup = 1;

    /* Continuation with mismatched params must fail closed with FX_BUSY without re-querying. */
    FxAudioOpen bad_req = req;
    bad_req.format.period_frames = 512u;
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_OPEN, &bad_req, (uint32_t)sizeof(bad_req), &rep) == FX_BUSY);
    assert(mock.query_calls == 1u && mock.lookup_calls == 1u && mock.open_calls == 1u);

    /* Continuation with matching params succeeds directly without re-running query() or stream_lookup(). */
    mock.open_result = FX_OK;
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_OPEN, &req, (uint32_t)sizeof(req), &rep) == FX_OK);
    assert(dev.state == FX_AUDIO_OPENED);
    assert(mock.query_calls == 1u && mock.lookup_calls == 1u && mock.open_calls == 2u);

    /* START -> RUNNING */
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_START, 0, 0u, &rep) == FX_OK);
    assert(dev.state == FX_AUDIO_RUNNING);

    /* AUDIO-05: STATUS error propagates directly without partial reply bytes. */
    memset(&rep, 0, sizeof(rep));
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_STATUS, 0, 0u, &rep) == FX_IO);
    assert(rep.bytes == 0u);

    /* AUDIO-04: permanent STOP error stays fail-closed in FX_AUDIO_STOPPING surfacing exact error. */
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_STOP, 0, 0u, &rep) == FX_IO);
    assert(dev.state == FX_AUDIO_STOPPING);
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_CLOSE, 0, 0u, &rep) == FX_STATE);

    /* Once driver stop recovers, STOP completes and CLOSE succeeds. */
    mock.stop_result = FX_OK;
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_STOP, 0, 0u, &rep) == FX_OK);
    assert(dev.state == FX_AUDIO_STOPPED);
    assert(fx_audio_provider(&dev, &client, FX_AUDIO_CLOSE, 0, 0u, &rep) == FX_OK);
    assert(dev.state == FX_AUDIO_IDLE && dev.owner == 0u);
    return 0;
}
'''
        _compile_and_run(self, 'r8-audio03-', ['src/audio.c', 'src/memory.c'], fixture)

    def test_fs14_safe_format_restores_readonly_attr_on_failed_unlink(self):
        """FS-14: best-effort FAT attribute restoration when unlink still fails after clearing READ_ONLY."""
        fixture = r'''
#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint32_t g_setattr_calls = 0u;
static uint32_t g_setattr_vals[8];
static char g_setattr_paths[8][64];
static int g_dir_step = 0;

static int m_enabled(void) { return 1; }
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void m_free(void *p) { free(p); }

static uint32_t m_dir_open(const char *path, int32_t *fd) {
    if (!strcmp(path, "A:\\FENESTRA")) { *fd = 1; return 0u; }
    if (!strcmp(path, "A:\\DCIM")) { g_dir_step = 0; *fd = 2; return 0u; }
    return FX_SAFE_FORMAT_MISSING;
}

static uint32_t m_dir_next(int32_t fd, void *entry) {
    uint8_t *raw = entry;
    if (fd == 2 && g_dir_step == 0) {
        g_dir_step = 1;
        memset(raw, 0, 0x220);
        strcpy((char *)raw, "LOCKED.NEF");
        raw[0x20e] = 0x21u; /* ARCHIVE | READ_ONLY */
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}

static uint32_t m_dir_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t m_unlink(const char *path) { (void)path; return FX_SAFE_FORMAT_ERROR; }
static uint32_t m_rmdir(const char *path) { (void)path; return 0u; }
static uint32_t m_mkdir(const char *path) { (void)path; return 0u; }
static uint32_t m_setattr(const char *path, uint32_t attr) {
    if (g_setattr_calls < 8u) {
        g_setattr_vals[g_setattr_calls] = attr;
        strncpy(g_setattr_paths[g_setattr_calls], path, 63u);
    }
    ++g_setattr_calls;
    return 0u;
}

int main(void) {
    static const char *const dirs[] = {"A:\\DCIM"};
    FxSafeFormatIO io = {
        m_enabled, m_alloc, m_free,
        m_dir_open, m_dir_next, m_dir_close,
        m_unlink, m_rmdir, m_mkdir, m_setattr,
        dirs, 1u
    };
    uint32_t status = 0u;
    int intercepted = fx_safe_format_handle(&io, "A:", &status);
    assert(intercepted == 1);
    assert(status == FX_SAFE_FORMAT_ERROR);
    assert(g_setattr_calls >= 2u);
    assert(g_setattr_vals[0] == 0u);
    assert(g_setattr_vals[g_setattr_calls - 1u] == 0x21u);
    assert(strcmp(g_setattr_paths[g_setattr_calls - 1u], "A:\\DCIM\\LOCKED.NEF") == 0);
    return 0;
}
'''
        _compile_and_run(self, 'r8-fs14-', ['src/card_safe_format.c', 'src/memory.c'], fixture)

    def test_road02_frame_broker_zero_copy_multi_consumer(self):
        """ROAD-02: zero-copy multi-consumer frame broker leases, backpressure, policies, stale rejection, quiesce."""
        fixture = r'''
#include "fenestra_frame_broker.h"
#include <assert.h>
#include <string.h>

static FxFrameDescriptor make_frame(uint64_t addr, uint64_t ts) {
    FxFrameDescriptor d;
    memset(&d, 0, sizeof(d));
    d.address = addr;
    d.timestamp = ts;
    d.bytes = 1920u * 1080u * 2u;
    d.width = 1920u;
    d.height = 1080u;
    d.stride = 1920u * 2u;
    d.format = 1u;
    return d;
}

int main(void) {
    FxFrameBroker broker;
    assert(fx_frame_broker_init(&broker, 0u, 1u) == FX_ARGUMENT);
    assert(fx_frame_broker_init(&broker, FX_FRAME_BROKER_MAX_SLOTS + 1u, 1u) == FX_ARGUMENT);
    assert(fx_frame_broker_init(&broker, 3u, 0u) == FX_ARGUMENT);
    assert(fx_frame_broker_init(&broker, 3u, 0xABCDULL) == FX_OK);

    /* Consumer 0 = LATEST (HUD/monitor), Consumer 1 = ORDERED (recorder) */
    assert(fx_frame_broker_subscribe(&broker, 0u, FX_FRAME_POLICY_LATEST) == FX_OK);
    assert(fx_frame_broker_subscribe(&broker, 0u, FX_FRAME_POLICY_LATEST) == FX_BUSY);
    assert(fx_frame_broker_subscribe(&broker, 1u, FX_FRAME_POLICY_ORDERED) == FX_OK);

    FxFrameLease l0, l1, l2;
    assert(fx_frame_broker_acquire(&broker, 0u, &l0) == FX_EMPTY);

    /* Publish 3 frames into 3 slots */
    uint64_t seq = 0u;
    FxFrameDescriptor f1 = make_frame(0x10000000ULL, 100u);
    FxFrameDescriptor f2 = make_frame(0x20000000ULL, 200u);
    FxFrameDescriptor f3 = make_frame(0x30000000ULL, 300u);
    FxFrameDescriptor f4 = make_frame(0x40000000ULL, 400u);
    assert(fx_frame_broker_publish(&broker, &f1, &seq) == FX_OK && seq == 1u);
    assert(fx_frame_broker_publish(&broker, &f2, &seq) == FX_OK && seq == 2u);
    assert(fx_frame_broker_publish(&broker, &f3, &seq) == FX_OK && seq == 3u);

    /* LATEST jumps directly to seq 3 (dropping 1 & 2 for consumer 0); ORDERED gets seq 1 */
    assert(fx_frame_broker_acquire(&broker, 0u, &l0) == FX_OK);
    assert(l0.desc.sequence == 3u && l0.desc.address == 0x30000000ULL);
    assert(atomic_load(&broker.consumers[0].dropped) == 2u);

    assert(fx_frame_broker_acquire(&broker, 1u, &l1) == FX_OK);
    assert(l1.desc.sequence == 1u && l1.desc.address == 0x10000000ULL);
    assert(atomic_load(&broker.consumers[1].dropped) == 0u);

    /* Consumer 1 also leases seq 2; now ALL 3 slots are actively leased! */
    assert(fx_frame_broker_acquire(&broker, 1u, &l2) == FX_OK);
    assert(l2.desc.sequence == 2u && l2.desc.address == 0x20000000ULL);

    /* Backpressure: publishing f4 MUST fail with FX_BUSY and never overwrite any leased slot. */
    assert(fx_frame_broker_publish(&broker, &f4, &seq) == FX_BUSY);
    assert(atomic_load(&broker.dropped_publish) == 1u);

    /* Release seq 1 lease; double-release fails with FX_STALE. */
    FxFrameLease stale_copy = l1;
    assert(fx_frame_broker_release(&broker, &l1) == FX_OK);
    assert(fx_frame_broker_release(&broker, &l1) == FX_STALE);
    assert(fx_frame_broker_release(&broker, &stale_copy) == FX_STALE);

    /* Now f4 evicts the freed slot cleanly. */
    assert(fx_frame_broker_publish(&broker, &f4, &seq) == FX_OK && seq == 4u);

    /* Both consumers can simultaneously hold zero-copy leases on seq 4 (refcount == 2). */
    FxFrameLease c0_f4, c1_f3, c1_f4;
    assert(fx_frame_broker_acquire(&broker, 0u, &c0_f4) == FX_OK && c0_f4.desc.sequence == 4u);
    assert(fx_frame_broker_acquire(&broker, 1u, &c1_f3) == FX_OK && c1_f3.desc.sequence == 3u);
    assert(fx_frame_broker_acquire(&broker, 1u, &c1_f4) == FX_OK && c1_f4.desc.sequence == 4u);
    assert(c0_f4.slot == c1_f4.slot && c0_f4.desc.address == c1_f4.desc.address);

    /* Close gate: no new publish/acquire/subscribe, quiesced strictly waits for all leases. */
    fx_frame_broker_close(&broker);
    assert(fx_frame_broker_quiesced(&broker) == 0);
    assert(fx_frame_broker_publish(&broker, &f1, &seq) == FX_STATE);
    assert(fx_frame_broker_acquire(&broker, 0u, &l1) == FX_STATE);
    assert(fx_frame_broker_subscribe(&broker, 2u, FX_FRAME_POLICY_LATEST) == FX_STATE);

    assert(fx_frame_broker_release(&broker, &l0) == FX_OK);
    assert(fx_frame_broker_release(&broker, &l2) == FX_OK);
    assert(fx_frame_broker_release(&broker, &c0_f4) == FX_OK);
    assert(fx_frame_broker_release(&broker, &c1_f3) == FX_OK);
    assert(fx_frame_broker_quiesced(&broker) == 0);
    assert(fx_frame_broker_release(&broker, &c1_f4) == FX_OK);
    assert(fx_frame_broker_quiesced(&broker) == 1);
    assert(fx_frame_broker_unsubscribe(&broker, 0u) == FX_OK);
    assert(fx_frame_broker_unsubscribe(&broker, 0u) == FX_STATE);
    return 0;
}
'''
        _compile_and_run(self, 'r8-road02-', ['src/frame_broker.c', 'src/memory.c'], fixture)

    def test_road03_hud_layout_compiler_and_input(self):
        """ROAD-03: interactive shooting HUD layer compilation, clipping, touch hit-testing, dial & revision fences."""
        fixture = r'''
#include "fenestra_hud.h"
#include <assert.h>
#include <string.h>

int main(void) {
    FxHudDocument doc;
    assert(fx_hud_init(&doc, 0u, 480u) == FX_ARGUMENT);
    assert(fx_hud_init(&doc, 720u, 480u) == FX_OK);
    fx_hud_set_background(&doc, 1, 0x000000u);

    /* Insert widgets out of layer order to verify deterministic z-ordering. */
    FxHudWidget alert_btn;
    memset(&alert_btn, 0, sizeof(alert_btn));
    alert_btn.id = 40u;
    alert_btn.kind = FX_HUD_BUTTON;
    alert_btn.layer = FX_HUD_LAYER_ALERT;
    alert_btn.x = 100u; alert_btn.y = 100u; alert_btn.w = 120u; alert_btn.h = 40u;
    alert_btn.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE;
    alert_btn.fg_rgb = 0xffffffu; alert_btn.bg_rgb = 0x880000u; alert_btn.focus_rgb = 0xffcc00u;
    strcpy(alert_btn.label, "REC");
    assert(fx_hud_upsert(&doc, &alert_btn) == FX_OK);

    FxHudWidget underlay;
    memset(&underlay, 0, sizeof(underlay));
    underlay.id = 10u;
    underlay.kind = FX_HUD_RECT;
    underlay.layer = FX_HUD_LAYER_UNDERLAY;
    underlay.x = 0u; underlay.y = 0u; underlay.w = 900u; underlay.h = 60u; /* clips to 720 */
    underlay.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED;
    underlay.bg_rgb = 0x112233u;
    assert(fx_hud_upsert(&doc, &underlay) == FX_OK);

    FxHudWidget bar;
    memset(&bar, 0, sizeof(bar));
    bar.id = 20u;
    bar.kind = FX_HUD_BAR;
    bar.layer = FX_HUD_LAYER_METERS;
    bar.x = 10u; bar.y = 200u; bar.w = 20u; bar.h = 100u;
    bar.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_VERTICAL;
    bar.bg_rgb = 0x222222u; bar.fg_rgb = 0x00ff00u; bar.focus_rgb = 0xff0000u;
    bar.value = 50u; bar.max_value = 100u; bar.peak_value = 80u;
    assert(fx_hud_upsert(&doc, &bar) == FX_OK);

    /* Zero-sized bar must not underflow. */
    FxHudWidget zero_bar = bar;
    zero_bar.id = 21u; zero_bar.w = 0u; zero_bar.h = 0u; zero_bar.y = 0u;
    assert(fx_hud_upsert(&doc, &zero_bar) == FX_OK);

    FxHudWidget hist;
    memset(&hist, 0, sizeof(hist));
    hist.id = 22u;
    hist.kind = FX_HUD_HISTOGRAM;
    hist.layer = FX_HUD_LAYER_METERS;
    hist.x = 40u; hist.y = 200u; hist.w = 64u; hist.h = 40u;
    hist.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED;
    hist.bg_rgb = 0x101010u; hist.fg_rgb = 0xccccccu;
    hist.max_value = 4u;
    hist.bins[0] = 64u; hist.bins[1] = 128u; hist.bins[2] = 255u; hist.bins[3] = 0u;
    assert(fx_hud_upsert(&doc, &hist) == FX_OK);

    FxHudWidget img;
    memset(&img, 0, sizeof(img));
    img.id = 23u;
    img.kind = FX_HUD_IMAGE;
    img.layer = FX_HUD_LAYER_METERS;
    img.x = 120u; img.y = 200u; img.w = 32u; img.h = 32u;
    img.flags = FX_HUD_FLAG_VISIBLE;
    img.value = 64u;
    assert(fx_hud_upsert(&doc, &img) == FX_OK);

    /* Overlapping lower-layer button under alert_btn */
    FxHudWidget lower_btn = alert_btn;
    lower_btn.id = 30u;
    lower_btn.layer = FX_HUD_LAYER_WIDGETS;
    strcpy(lower_btn.label, "ISO");
    assert(fx_hud_upsert(&doc, &lower_btn) == FX_OK);

    /* Compile onto FxSceneCommand buffer and check order + clipping + tight capacity */
    FxSceneCommand cmds[256];
    uint32_t count = 0u;
    assert(fx_hud_compile(&doc, cmds, 2u, &count) == FX_BOUNDS);
    assert(fx_hud_compile(&doc, cmds, 256u, &count) == FX_OK);
    assert(count > 10u);
    assert(cmds[0].kind == FX_SCENE_CLEAR);
    /* Underlay must emit right after CLEAR and be clipped to viewport width 720 */
    assert(cmds[1].kind == FX_SCENE_RECT && cmds[1].rgb == 0x112233u && cmds[1].glyph == 720u);
    /* Verify IMAGE emitted */
    int saw_image = 0;
    for (uint32_t i = 0u; i < count; ++i)
        if (cmds[i].kind == FX_SCENE_IMAGE && cmds[i].rgb == 64u) saw_image = 1;
    assert(saw_image == 1);

    /* Touch hit-test in overlapping zone MUST pick topmost layer (alert_btn = 40) */
    FxHudAction act;
    FxHudInput stale_in = {FX_HUD_INPUT_TOUCH_DOWN, doc.revision + 99u, 110u, 110u, 0};
    assert(fx_hud_handle_input(&doc, &stale_in, &act) == FX_STALE);

    FxHudInput down = {FX_HUD_INPUT_TOUCH_DOWN, doc.revision, 110u, 110u, 0};
    assert(fx_hud_handle_input(&doc, &down, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_FOCUS && act.widget_id == 40u);

    /* Release inside activates 40 */
    FxHudInput up = {FX_HUD_INPUT_TOUCH_UP, doc.revision, 115u, 115u, 0};
    assert(fx_hud_handle_input(&doc, &up, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_ACTIVATE && act.widget_id == 40u);

    /* Press inside then drag outside -> no activation */
    FxHudInput down2 = {FX_HUD_INPUT_TOUCH_DOWN, 0u, 110u, 110u, 0};
    assert(fx_hud_handle_input(&doc, &down2, &act) == FX_OK);
    FxHudInput up_out = {FX_HUD_INPUT_TOUCH_UP, 0u, 10u, 10u, 0};
    assert(fx_hud_handle_input(&doc, &up_out, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_NONE);

    /* KEY_NEXT cycles focus between lower_btn (30, layer 2) and alert_btn (40, layer 3) */
    FxHudInput nxt = {FX_HUD_INPUT_KEY_NEXT, 0u, 0u, 0u, 0};
    assert(fx_hud_handle_input(&doc, &nxt, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_FOCUS && act.widget_id == 30u);

    /* DIAL_STEP delivers signed delta to focused widget 30 */
    FxHudInput dial = {FX_HUD_INPUT_DIAL_STEP, 0u, 0u, 0u, -3};
    assert(fx_hud_handle_input(&doc, &dial, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_DIAL && act.widget_id == 30u && act.delta == -3);

    /* Hiding focused widget clears focus */
    assert(fx_hud_set_visible(&doc, 30u, 0) == FX_OK);
    assert(doc.focused_id == 0u);
    assert(fx_hud_handle_input(&doc, &dial, &act) == FX_OK && act.kind == FX_HUD_ACTION_NONE);

    /* KEY_DISMISS */
    FxHudInput dismiss = {FX_HUD_INPUT_KEY_DISMISS, 0u, 0u, 0u, 0};
    assert(fx_hud_handle_input(&doc, &dismiss, &act) == FX_OK && act.kind == FX_HUD_ACTION_DISMISS);
    return 0;
}
'''
        _compile_and_run(self, 'r8-road03-', ['src/hud.c', 'src/memory.c'], fixture)

    def test_build10_centralized_target_descriptors_and_day0_extensibility(self):
        """BUILD-10: host scripts resolve targets from PROFILES descriptors; synthetic Day-0 target works without script edits."""
        platform_profiles.validate_target_descriptors()
        for target in sorted(platform_profiles.PROFILES):
            desc = platform_profiles.target_build_descriptor(target)
            for key in ('builder', 'candidate_file', 'candidate_sha_key', 'elf_file', 'bin_file',
                        'debug_identity_header', 'debug_identity_symbol', 'verify_mode',
                        'native_namespace'):
                self.assertIn(key, desc, f'{target} missing build.{key}')
            if desc['verify_mode'] == 'standard-core':
                self.assertTrue(desc.get('core_hooks'), f'{target} missing build.core_hooks')
            self.assertIn('ptp_identity', platform_profiles.PROFILES[target])
            self.assertIn('card_boot_hooks', platform_profiles.PROFILES[target])
            self.assertIn('card_capacity', platform_profiles.PROFILES[target])
            self.assertIn('capture_provider', platform_profiles.PROFILES[target])

        # Verify a synthetic 3rd Day-0 target validates cleanly and resolves via target_build_descriptor + ptp_contract.
        day0 = json.loads(json.dumps(platform_profiles.PROFILES['z9-c532']))
        day0['model'] = 'Nikon Z8'
        day0['firmware'] = 'C 2.01'
        day0['module_identity'] = 'ab' * 32
        day0['ptp_identity'] = (('Z 8', 'NIKON Z 8', 'Nikon Z8'), ('C 2.01', '2.01', 'V2.01'))
        platform_profiles.validate_target_descriptors({'z8-c201': day0})
        with mock.patch.dict(platform_profiles.PROFILES, {'z8-c201': day0}, clear=False):
            self.assertEqual(platform_profiles.target_build_descriptor('z8-c201')['verify_mode'], 'standard-core')
        with mock.patch.dict(ptp_contract.PROFILES, {'z8-c201': day0['ptp_identity']}, clear=False):
            self.assertEqual(ptp_contract.identify('Nikon Z8', 'C 2.01', 'auto'), 'z8-c201')

        # Missing core_hooks on standard-core must fail closed.
        broken = json.loads(json.dumps(day0))
        broken['build']['core_hooks'] = {}
        with self.assertRaises(ValueError):
            platform_profiles.validate_target_descriptors({'z8-broken': broken})

    def test_build12_embedded_failure_cleans_partial_output(self):
        """BUILD-12: failed embedded build removes partial staging directory instead of leaving stale files."""
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='r8-build12-', dir=build) as tmp:
            out = Path(tmp) / 'embedded-zr-c110'
            fw_dummy = Path(tmp) / 'dummy.bin'
            fw_dummy.write_bytes(b'fw')
            def fake_run(cmd, **kwargs):
                out.mkdir(parents=True, exist_ok=True)
                (out / 'partial.bin').write_bytes(b'partial')
                raise subprocess.CalledProcessError(1, cmd)
            with mock.patch.object(build_dist, 'load', return_value=(platform_profiles.PROFILES['zr-c110'], b'fw')):
                with mock.patch.object(build_dist.subprocess, 'run', side_effect=fake_run):
                    with self.assertRaises(subprocess.CalledProcessError):
                        build_dist.build_embedded('zr-c110', fw_dummy, out)
            self.assertFalse(out.exists(), 'partial embedded output directory was not removed on failure')

    def test_sdk04_version_macros_and_manifest_c_abi(self):
        """SDK-04 + ROAD-01: ABI macros in fenestra_version.h, compatibility.md, and fenestra_manifest.h layout."""
        ver_h = (ROOT / 'include/fenestra_version.h').read_text(encoding='utf-8')
        compat_md = (ROOT / 'docs/compatibility.md').read_text(encoding='utf-8')
        for macro in (
            'FX_SDK_ABI_MAJOR', 'FX_SDK_ABI_MINOR', 'FX_LOADER_ABI_VER',
            'FX_BOOT_PAYLOAD_ABI_VER', 'FX_CORE_PORT_ABI_VER', 'FX_MODULE_PACKAGE_MIN_VER',
            'FX_MODULE_PACKAGE_MAX_VER', 'FX_SERVICE_ABI_VER', 'FX_FRAME_BROKER_ABI_VER',
            'FX_HUD_ABI_VER', 'FX_MANIFEST_ABI_VER', 'FX_SDK_VERSION_AT_LEAST',
        ):
            self.assertIn(macro, ver_h)
        self.assertIn('FX_SDK_VERSION_AT_LEAST', compat_md)
        self.assertIn('fenestra.module-manifest/v1', compat_md)

        fixture = r'''
#include "fenestra_version.h"
#include "fenestra_manifest.h"
#include <assert.h>

int main(void) {
    assert(FX_SDK_VERSION_AT_LEAST(1u, 0u));
    assert(!FX_SDK_VERSION_AT_LEAST(1u, 1u));
    assert(!FX_SDK_VERSION_AT_LEAST(2u, 0u));
    assert(sizeof(FxModuleIdentityRecord) == 168u);
    assert(sizeof(FxModuleDependencyStatus) == 152u);
    return 0;
}
'''
        _compile_and_run(self, 'r8-sdk04-', [], fixture)

    def test_sdk01_export_sdk_and_portable_preflight_with_manifest(self):
        """SDK-01 + ROAD-01 + ROAD-04: export_sdk bundles new libs and portable build preflights all targets + emits manifest."""
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='r8-sdk01-', dir=build) as tmp:
            tmp_path = Path(tmp)
            sdk_out = tmp_path / 'sdk'
            export_sdk.export(sdk_out)
            for rel in (
                'docs/compatibility.md',
                'include/fenestra_frame_broker.h',
                'include/fenestra_hud.h',
                'include/fenestra_manifest.h',
                'src/frame_broker.c',
                'src/hud.c',
                'host/module_manifest.py',
            ):
                self.assertTrue((sdk_out / rel).is_file(), f'SDK export missing {rel}')

            # Build a minimal portable module with manifest metadata.
            mod_c = tmp_path / 'meter.c'
            mod_c.write_text(
                '#include "fenestra_sdk.h"\n'
                'int fenestra_module_entry(const FxServiceModule *api) { return api ? 0 : -1; }\n',
                encoding='ascii',
            )
            mod_out = tmp_path / 'out'
            cmd = [
                sys.executable, '-B', str(ROOT / 'host/build_sdk_module.py'),
                '--portable',
                '--id', 'meter',
                '--feature-id', 'com.example.meter',
                '--version', '1.2.3',
                '--requires', 'optional:com.example.aux>=1.0.0',
                '--provides', 'example.meter.v1',
                '--conflicts', 'com.example.legacy',
                '--emit-manifest',
                '--output-dir', str(mod_out),
                str(mod_c),
            ]
            res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            meta = json.loads((mod_out / 'module.json').read_text(encoding='utf-8'))
            self.assertEqual(list(meta['preflight_targets'].keys()), sorted(platform_profiles.PROFILES))
            for tgt in sorted(platform_profiles.PROFILES):
                self.assertEqual(meta['preflight_targets'][tgt]['entry_abi'], 1)

            manifest_path = mod_out / 'meter.manifest.json'
            self.assertTrue(manifest_path.is_file())
            mf = json.loads(manifest_path.read_text(encoding='utf-8'))
            self.assertEqual(mf['schema'], 'fenestra.module-manifest/v1')
            self.assertEqual(mf['feature_id'], 'com.example.meter')
            self.assertEqual(mf['package_id'], 'meter')
            self.assertTrue(mf['portable'])
            self.assertEqual(mf['version'], '1.2.3')
            self.assertEqual(mf['provides_services'], ['example.meter.v1'])
            self.assertEqual(mf['conflicts'], ['com.example.legacy'])

    def test_road01_road04_manifest_resolver_edge_cases(self):
        """ROAD-01 / ROAD-04: multi-target same-feature_id coexistence, deps, services, conflicts, cycles, FAT32 stems."""
        raw_zr = module_manifest.build_manifest(
            package_id='raw_zr', feature_id='com.example.raw', version='1.1.0',
            target='zr-c110', entry_abi=2, provides_services=['example.frames.v1'],
            nor_overlays=[{'path': 'NOR/606D61/RAW.NOR', 'optional': False}],
        )
        raw_z9 = module_manifest.build_manifest(
            package_id='raw_z9', feature_id='com.example.raw', version='1.1.0',
            target='z9-c532', entry_abi=2, provides_services=['example.frames.v1'],
            nor_overlays=[{'path': 'NOR/6380DE/RAW.NOR', 'optional': False}],
        )
        hud = module_manifest.build_manifest(
            package_id='hud', feature_id='com.example.hud', version='1.0.0',
            target='portable', entry_abi=1,
            requires=[
                module_manifest.parse_requirement_spec('com.example.raw>=1.0.0,<2.0.0'),
                module_manifest.parse_requirement_spec('service:example.frames.v1'),
                module_manifest.parse_requirement_spec('optional:com.example.audio>=1.0.0'),
            ],
        )

        # Shared multi-camera card resolves cleanly on BOTH ZR and Z9!
        card_files = {'raw_zr.wlm', 'raw_z9.wlm', 'hud.wlm', 'NOR/606D61/RAW.NOR', 'NOR/6380DE/RAW.NOR'}
        zr_res = module_manifest.resolve_card_set([raw_zr, raw_z9, hud], 'zr-c110', card_files=card_files)
        self.assertTrue(zr_res['passed'], zr_res)
        self.assertEqual(zr_res['load_order'], ['raw_zr', 'hud'])
        self.assertEqual([w['code'] for w in zr_res['warnings']], ['MISSING_DEPENDENCY'])

        z9_res = module_manifest.resolve_card_set([raw_zr, raw_z9, hud], 'z9-c532', card_files=card_files)
        self.assertTrue(z9_res['passed'], z9_res)
        self.assertEqual(z9_res['load_order'], ['raw_z9', 'hud'])

        # Missing required .nor overlay is caught when card_files is supplied.
        missing_nor = module_manifest.resolve_card_set([raw_zr, hud], 'zr-c110', card_files={'raw_zr.wlm', 'hud.wlm'})
        self.assertFalse(missing_nor['passed'])
        self.assertIn('MISSING_NOR_OVERLAY', {e['code'] for e in missing_nor['errors']})

        # Duplicate feature_id on same target fails.
        dup_feat = module_manifest.build_manifest(
            package_id='raw_port', feature_id='com.example.raw', version='1.0.0', target='portable',
        )
        res_df = module_manifest.resolve_card_set([raw_zr, dup_feat], 'zr-c110')
        self.assertFalse(res_df['passed'])
        self.assertIn('DUPLICATE_FEATURE_FOR_TARGET', {e['code'] for e in res_df['errors']})

        # Duplicate package_id anywhere fails.
        dup_pkg = module_manifest.build_manifest(
            package_id='raw_zr', feature_id='com.example.other', version='1.0.0', target='z9-c532',
        )
        res_dp = module_manifest.resolve_card_set([raw_zr, dup_pkg], 'zr-c110')
        self.assertFalse(res_dp['passed'])
        self.assertIn('DUPLICATE_PACKAGE_ID', {e['code'] for e in res_dp['errors']})

        # Version mismatch, conflict, cycle, SDK/cap mismatch, and FAT32 >8-char warning.
        old_raw = module_manifest.build_manifest(
            package_id='raw_zr', feature_id='com.example.raw', version='0.9.0',
            target='zr-c110', provides_services=['example.frames.v1'],
        )
        res_vm = module_manifest.resolve_card_set([old_raw, hud], 'zr-c110')
        self.assertFalse(res_vm['passed'])
        self.assertIn('DEPENDENCY_VERSION_MISMATCH', {e['code'] for e in res_vm['errors']})

        c_a = module_manifest.build_manifest(
            package_id='alpha_long_id', feature_id='com.example.a', version='1.0.0', target='portable',
            requires=[{'feature_id': 'com.example.b'}], conflicts=['com.example.c'],
            sdk_min='2.0.0', required_capabilities=1 << 29,
        )
        c_b = module_manifest.build_manifest(
            package_id='beta', feature_id='com.example.b', version='1.0.0', target='portable',
            requires=[{'feature_id': 'com.example.a'}],
        )
        c_c = module_manifest.build_manifest(
            package_id='gamma', feature_id='com.example.c', version='1.0.0', target='portable',
        )
        res_bad = module_manifest.resolve_card_set([c_a, c_b, c_c], 'zr-c110')
        self.assertFalse(res_bad['passed'])
        codes = {e['code'] for e in res_bad['errors']}
        self.assertTrue({'CONFLICT', 'DEPENDENCY_CYCLE', 'SDK_VERSION_INCOMPATIBLE', 'MISSING_CAPABILITIES'} <= codes, codes)
        self.assertIn('FAT32_LONG_STEM', {w['code'] for w in res_bad['warnings']})


if __name__ == '__main__':
    unittest.main()
