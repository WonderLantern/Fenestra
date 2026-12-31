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

import build_card_loader
import build_dist
import export_sdk
import module_manifest
import platform_profiles
import ptp_contract
import ptp_identity
from _native_runner import require_sanitizers


def _compiler() -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        if require_sanitizers():
            raise AssertionError('clang or gcc required (FENESTRA_REQUIRE_SANITIZERS=1)')
        raise unittest.SkipTest('clang or gcc required')
    return cc


def _compile_and_run(test_case: unittest.TestCase, prefix: str, sources: list[str], fixture_c: str) -> None:
    cc = _compiler()
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        folder = Path(tmp)
        src = folder / 'fixture.c'
        src.write_text('#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n' + fixture_c, encoding='ascii')
        exe = folder / 'fixture.exe'
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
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
        dirs, 1u, 'A'
    };
    uint32_t status = 0u;
    int intercepted = fx_safe_format_handle(&io, "A:", &status);
    assert(intercepted == 1);
    assert(status == FX_SAFE_FORMAT_ERROR);
    assert(g_setattr_calls >= 2u);
    assert(g_setattr_vals[0] == 0x20u);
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
        """ROAD-03 + COMPAT-07: HUD compilation passes real fx_scene_validate() including edge IMAGE, scale>32, and bg off."""
        fixture = r'''
#include "fenestra_hud.h"
#include "fenestra_scene.h"
#include <assert.h>
#include <string.h>

FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *b, uint32_t n, uint32_t w) {
    (void)o; (void)a; (void)b; (void)n; (void)w; return FX_OK;
}

int main(void) {
    FxHudDocument doc;
    assert(fx_hud_init(&doc, 0u, 480u) == FX_ARGUMENT);
    assert(fx_hud_init(&doc, 720u, 480u) == FX_OK);
    /* COMPAT-07: default init and clear_enabled=0 still produce a leading FX_SCENE_CLEAR passing fx_scene_validate(). */
    {
        FxSceneCommand min_cmds[8];
        uint32_t min_n = 0u;
        fx_hud_set_background(&doc, 0, 0x123456u);
        assert(fx_hud_compile(&doc, min_cmds, 8u, &min_n) == FX_OK);
        assert(min_n == 1u && min_cmds[0].kind == FX_SCENE_CLEAR && min_cmds[0].rgb == 0u);
        FxScene min_scene = {720u, 480u, 8u, min_n, min_cmds, 0, 0u, 0u};
        assert(fx_scene_validate(&min_scene) == FX_OK);
    }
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
    img.x = 700u; img.y = 460u; img.w = 64u; img.h = 64u; /* overhangs 720x480; clips to 20x20 (COMPAT-07) */
    img.flags = FX_HUD_FLAG_VISIBLE;
    img.value = 64u;
    assert(fx_hud_upsert(&doc, &img) == FX_OK);

    /* Label with scale > 32 must clamp to 32 so fx_scene_validate() accepts it (COMPAT-07). */
    FxHudWidget big_lbl;
    memset(&big_lbl, 0, sizeof(big_lbl));
    big_lbl.id = 24u;
    big_lbl.kind = FX_HUD_LABEL;
    big_lbl.layer = FX_HUD_LAYER_METERS;
    big_lbl.x = 0u; big_lbl.y = 100u; big_lbl.scale = 64u;
    big_lbl.flags = FX_HUD_FLAG_VISIBLE;
    big_lbl.fg_rgb = 0x00ffccu;
    strcpy(big_lbl.label, "A");
    assert(fx_hud_upsert(&doc, &big_lbl) == FX_OK);

    /* Partially overlapping lower-layer button under alert_btn (visible at x=[80..100), overlapped at x=[100..200)) */
    FxHudWidget lower_btn = alert_btn;
    lower_btn.id = 30u;
    lower_btn.layer = FX_HUD_LAYER_WIDGETS;
    lower_btn.x = 80u;
    strcpy(lower_btn.label, "ISO");
    assert(fx_hud_upsert(&doc, &lower_btn) == FX_OK);

    /* Compile onto FxSceneCommand buffer and check order + clipping + tight capacity + real fx_scene_validate() */
    FxSceneCommand cmds[256];
    uint32_t count = 0u;
    assert(fx_hud_compile(&doc, cmds, 2u, &count) == FX_BOUNDS);
    assert(fx_hud_compile(&doc, cmds, 256u, &count) == FX_OK);
    assert(count > 10u);
    assert(cmds[0].kind == FX_SCENE_CLEAR);
    /* Underlay must emit right after CLEAR and be clipped to viewport width 720 */
    assert(cmds[1].kind == FX_SCENE_RECT && cmds[1].rgb == 0x112233u && cmds[1].glyph == 720u);
    /* Verify IMAGE emitted and clipped to 20x20, and oversized glyph scale clamped to 32 */
    int saw_image = 0, saw_clamped_glyph = 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (cmds[i].kind == FX_SCENE_IMAGE && cmds[i].rgb == 64u) {
            assert(cmds[i].glyph == 20u && cmds[i].scale == 20u);
            saw_image = 1;
        }
        if (cmds[i].kind == FX_SCENE_GLYPH && cmds[i].glyph == 'A' && cmds[i].rgb == 0x00ffccu) {
            assert(cmds[i].scale == 32u);
            saw_clamped_glyph = 1;
        }
    }
    assert(saw_image == 1 && saw_clamped_glyph == 1);
    /* Validate full compiled HUD through real src/scene.c fx_scene_validate(). */
    uint8_t img_blob[256];
    memset(img_blob, 0, sizeof(img_blob));
    FxSceneImage desc = {4u, 4u, 16u, FX_SCENE_RGBA8, 96u, 0u};
    memcpy(img_blob + 64u, &desc, sizeof(desc));
    FxScene scene = {720u, 480u, 256u, count, cmds, img_blob, sizeof(img_blob), sizeof(img_blob)};
    assert(fx_scene_validate(&scene) == FX_OK);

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
        _compile_and_run(self, 'r8-road03-', ['src/hud.c', 'src/scene.c', 'src/memory.c'], fixture)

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
        with tempfile.TemporaryDirectory(prefix='r8-build12-') as tmp:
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
        # test-quality: allow-static-contract (fenestra_version.h ABI macro presence matches docs/compatibility.md)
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
#include "fenestra_module_index.h"
#include <assert.h>

int main(void) {
    assert(FX_SDK_VERSION_AT_LEAST(1u, 0u));
    assert(!FX_SDK_VERSION_AT_LEAST(1u, 1u));
    assert(!FX_SDK_VERSION_AT_LEAST(2u, 0u));
    assert(FX_PACKAGE_ID_MAX == FX_MODULE_ID_BYTES);
    assert(sizeof(FxModuleIdentityRecord) == 200u);
    assert(sizeof(FxModuleDependencyStatus) == 216u);
    return 0;
}
'''
        _compile_and_run(self, 'r8-sdk04-', [], fixture)

    def test_sdk01_export_sdk_and_portable_preflight_with_manifest(self):
        """SDK-01 + ROAD-01 + ROAD-04: export_sdk bundles new libs and portable build preflights all targets + emits manifest."""
        with tempfile.TemporaryDirectory(prefix='r8-sdk01-') as tmp:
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
            # F-09 #3: verify exported SDK excludes dead internal headers and every exported header/source compiles cleanly.
            for excluded in ('include/fenestra_exfat.h', 'include/fenestra_lzss.h', 'include/fenestra_nef_metadata.h'):
                self.assertFalse((sdk_out / excluded).exists(), f'SDK export leaked {excluded}')
            import os as _os
            import shutil as _shutil
            host_clang = _os.environ.get('FENESTRA_CLANG') or _shutil.which('clang')
            if not host_clang:
                if require_sanitizers() or _os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                    self.fail('clang required for SDK export compile closure')
                self.skipTest('host clang unavailable for SDK export compile closure')
            sdk_objs = tmp_path / 'sdk-objs'
            sdk_objs.mkdir()
            sdk_hdrs = sorted((sdk_out / 'include').glob('*.h'))
            sdk_srcs = sorted((sdk_out / 'src').glob('*.c'))
            for hdr in sdk_hdrs:
                probe = sdk_objs / f'{hdr.stem}.c'
                probe.write_text(f'#include "{hdr.name}"\nint fx_sdk_hdr_{hdr.stem}(void) {{ return 0; }}\n', encoding='ascii')
                cr = subprocess.run([host_clang, '--target=aarch64-none-elf', '-mgeneral-regs-only', '-ffreestanding',
                                     '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(sdk_out / 'include'),
                                     '-c', str(probe), '-o', str(sdk_objs / f'{hdr.stem}.o')],
                                    capture_output=True, text=True, timeout=30)
                self.assertEqual(cr.returncode, 0, f'SDK header {hdr.name} failed:\n{cr.stderr}')
            for src in sdk_srcs:
                cr = subprocess.run([host_clang, '--target=aarch64-none-elf', '-mgeneral-regs-only', '-ffreestanding',
                                     '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(sdk_out / 'include'),
                                     '-c', str(src), '-o', str(sdk_objs / f'{src.stem}.o')],
                                    capture_output=True, text=True, timeout=30)
                self.assertEqual(cr.returncode, 0, f'SDK source {src.name} failed:\n{cr.stderr}')
            print(f'SDK_COMPILE_OK headers={len(sdk_hdrs)} srcs={len(sdk_srcs)}')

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

            # Verify exported standalone SDK compiles directly for Z9 and Z6III too (P2-4).
            for tgt in ('z9-c532', 'z63-c201'):
                tgt_out = tmp_path / f'out-{tgt}'
                res_t = subprocess.run([
                    sys.executable, '-B', str(sdk_out / 'build_module.py'),
                    '--target', tgt, '--id', f'mod_{tgt[:2]}', '--output-dir', str(tgt_out), str(mod_c),
                ], cwd=tmp_path, capture_output=True, text=True, timeout=120)
                self.assertEqual(res_t.returncode, 0, res_t.stdout + res_t.stderr)
                t_meta = json.loads((tgt_out / 'module.json').read_text(encoding='utf-8'))
                self.assertEqual(t_meta['target'], tgt)
                self.assertEqual(t_meta['preflight_targets'][tgt]['entry_abi'], 1)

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
        # MEDIUM-1/2: reject trailing-dot path segments while permitting internal double dots across manifest & nor_file.
        import nor_file  # noqa: E402
        self.assertEqual(module_manifest._check_safe_rel_path('NOR/a..b.nor', 'p'), 'NOR/a..b.nor')
        self.assertEqual(nor_file.validate_nor_relpath('NOR/a..b.nor'), 'NOR/a..b.nor')
        for bad_rel in ('foo./a.nor', 'NOR/foo.', 'foo./bar/a.nor'):
            with self.assertRaises(ValueError):
                module_manifest._check_safe_rel_path(bad_rel, 'p')
            with self.assertRaises(ValueError):
                nor_file.validate_nor_relpath(bad_rel)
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

    def test_compat_loader_handoff_core_port_and_day0_profile(self):
        """COMPAT-01 / COMPAT-03: FxCardPayloadBoot v2 runtime layout/drive negotiation, v1 prefix compat, and Day-0 ddr_range."""
        cc = _compiler()
        fixture = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>
#include "fenestra_core_port.h"
#include "fenestra_load_sequence.h"
static uint8_t g_core_img[8192] __attribute__((aligned(4096)));
static uint8_t g_ctrl[4096] __attribute__((aligned(4096)));
const FxCoreExport fx_core_exports[1] = {{0u, 0}};
const uint32_t fx_core_export_count = 0u;
FxLoadTiming *fx_core_load_timing(void) { return 0; }
#define FX_UNIVERSAL_CORE 1
#undef FX_BOOT_CONTROL_ADDRESS
#undef FX_BOOT_ALIAS_ADDRESS
#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_ctrl)
#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_ctrl)
#include "fenestra_core_runtime.h"
FxResult fx_core_runtime_init(const FxPortServicesV4 *s) { (void)s; return FX_OK; }
void fx_core_runtime_bind(FxCoreRuntime *r, const FxPortServicesV4 *s) { (void)r; (void)s; }
#include "core_port.c"

static char g_opened[64];
static uint8_t g_scratch[4096];
static FxCardMountState m_mount(void *c) { (void)c; return FX_CARD_MOUNT_READY; }
static uint64_t m_clock(void *c) { (void)c; return 0u; }
static FxResult m_wait(void *c, uint32_t ms) { (void)c; (void)ms; return FX_OK; }
static void *m_alloc(void *c, uint32_t n) { (void)c; return n <= sizeof(g_scratch) ? g_scratch : 0; }
static void m_free(void *c, void *p) { (void)c; (void)p; }
static int32_t m_open(void *c, const char *path, uint32_t mode) {
    (void)c; (void)mode;
    memset(g_opened, 0, sizeof(g_opened));
    strncpy(g_opened, path, sizeof(g_opened) - 1u);
    return (int32_t)UINT32_C(0x80000010); /* FX_EMPTY after verifying exact path */
}
static uint32_t m_read(void *c, int32_t fd, void *b, uint32_t m, uint32_t *a) { (void)c; (void)fd; (void)b; (void)m; *a = 0u; return 0u; }
static uint32_t m_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }
static FxResult m_copy(uint32_t off, const void *d, uint32_t n) { (void)off; (void)d; (void)n; return FX_OK; }
static FxResult m_protect_rx(uintptr_t base, uint32_t rx, uint32_t rw) { (void)base; (void)rx; (void)rw; return FX_OK; }

int main(void) {
    const uint8_t app_sha[32] = {1u};
    const FxCardBootIO io = {
        .mount_state = m_mount, .clock_ms = m_clock, .wait_ms = m_wait,
        .allocate = m_alloc, .release = m_free,
        .files = {.open = m_open, .read = m_read, .close = m_close},
        .missing_file_error = UINT32_C(0x80000010),
    };
    /* 1. v3 144-byte PIE DDR handoff with custom boot_drive='B' and custom control page */
    uint8_t custom_ctrl[4096];
    memset(custom_ctrl, 0, sizeof(custom_ctrl));
    memset(g_ctrl, 0, sizeof(g_ctrl));
    FxCardPayloadBoot boot = {
        .abi = FX_CARD_PAYLOAD_ABI, .bytes = (uint32_t)sizeof(boot),
        .io = &io, .target = "P_DAY0", .application = app_sha,
        .image_bytes = 4096u, .capacity = FX_CARD_PAYLOAD_CAPACITY, .copy = m_copy,
        .loader_abi = FX_BOOT_LOADER_ABI,
        .loader_flags = FX_CARD_BOOT_FLAG_EARLY_BARRIER | FX_CARD_BOOT_FLAG_FNB3_EXT_HDR | FX_CARD_BOOT_FLAG_PIE_DDR,
        .arena_address = FX_CARD_PAYLOAD_ADDRESS,
        .control_address = (uint64_t)(uintptr_t)custom_ctrl,
        .alias_address = (uint64_t)(uintptr_t)custom_ctrl,
        .boot_drive = (uint32_t)'B',
        .image_base = (uint64_t)(uintptr_t)g_core_img,
        .image_rx_bytes = 4096u,
        .image_mem_bytes = 8192u,
        .protect_rx = m_protect_rx,
        .ddr_min = UINT64_C(0xa00000000),
        .ddr_max = UINT64_C(0xa80000000),
    };
    assert(boot.bytes == FX_CARD_BOOT_V3_MIN_BYTES);
    fx_universal_core_start(&boot);
    assert(!strcmp(g_opened, "B:\\FENESTRA\\PORTS\\P_DAY0.BIN"));
    assert(fx_core_boot_drive() == 'B');
    FxImageBounds bounds = {0};
    fx_core_image_bounds(&bounds);
    assert(bounds.core_rx_begin == (uintptr_t)g_core_img && bounds.core_rx_end == (uintptr_t)g_core_img + 4096u);
    assert(bounds.core_rw_begin == (uintptr_t)g_core_img + 4096u && bounds.core_rw_end == (uintptr_t)g_core_img + 8192u);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 20u)) == FX_BOOT_STAGE_PORT_READ);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 24u)) == (uint32_t)FX_EMPTY);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == 0u);

    /* 2. Legacy v2 handoff (bytes == FX_CARD_BOOT_V2_MIN_BYTES < V3) adopts boot.alias_address and fails closed */
    memset(custom_ctrl, 0, sizeof(custom_ctrl));
    memset(g_ctrl, 0, sizeof(g_ctrl));
    memset(g_opened, 0, sizeof(g_opened));
    boot.bytes = FX_CARD_BOOT_V2_MIN_BYTES;
    fx_universal_core_start(&boot);
    assert(g_opened[0] == '\0');
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 20u)) == FX_BOOT_STAGE_CORE_ENTERED);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 24u)) == (uint32_t)FX_ARGUMENT);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == 0u);

    /* 2b. Legacy v1 handoff (bytes == FX_CARD_BOOT_V1_BYTES) records to default alias; NULL boot is safe no-op */
    boot.bytes = FX_CARD_BOOT_V1_BYTES;
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == FX_BOOT_STAGE_CORE_ENTERED);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 24u)) == (uint32_t)FX_ARGUMENT);
    memset(g_ctrl, 0, sizeof(g_ctrl));
    fx_universal_core_start(0);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == 0u);

    /* 3. Missing FX_CARD_BOOT_FLAG_PIE_DDR or protect_rx fails closed with FX_CAPABILITY */
    memset(custom_ctrl, 0, sizeof(custom_ctrl));
    boot.bytes = (uint32_t)sizeof(boot);
    boot.loader_flags &= ~(uint32_t)FX_CARD_BOOT_FLAG_PIE_DDR;
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 20u)) == FX_BOOT_STAGE_CORE_ENTERED);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 24u)) == (uint32_t)FX_CAPABILITY);

    /* 4. Unaligned image_base fails closed with FX_CAPABILITY */
    memset(custom_ctrl, 0, sizeof(custom_ctrl));
    boot.loader_flags |= FX_CARD_BOOT_FLAG_PIE_DDR;
    boot.image_base = (uint64_t)(uintptr_t)g_core_img + 16u;
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 20u)) == FX_BOOT_STAGE_CORE_ENTERED);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 24u)) == (uint32_t)FX_CAPABILITY);

    /* 5. Invalid boot_drive fails closed with FX_ARGUMENT */
    memset(custom_ctrl, 0, sizeof(custom_ctrl));
    boot.image_base = (uint64_t)(uintptr_t)g_core_img;
    boot.boot_drive = (uint32_t)'1';
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 20u)) == FX_BOOT_STAGE_CORE_ENTERED);
    assert(atomic_load((_Atomic uint32_t *)(custom_ctrl + 24u)) == (uint32_t)FX_ARGUMENT);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='compat-handoff-') as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text('#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n' + fixture, encoding='ascii')
            exe = folder / 'fixture.exe'
            cmd = [
                cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-D_CRT_SECURE_NO_WARNINGS',
                '-I', 'include', '-I', 'src', 'src/card_payload.c', 'src/sha256.c', 'src/memory.c',
                str(src), '-o', str(exe),
            ]
            built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            ran = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

            # Day-0 build_card_loader.native_inputs accepts non-'A' boot_drive + custom ddr_range and rejects invalid values.
            from displaced import SITES
            prof = json.loads(json.dumps(platform_profiles.PROFILES['z9-c532']))
            prof['boot_drive'] = 'B'
            prof['ddr_range'] = [0xa00000000, 0xb00000000]
            [site] = [a for sym, a in SITES['z9-c532'].items() if sym.endswith('_system_original')]
            probe, lookup, status = prof['card_boot_hooks']
            max_off = max(site + 0x10c, probe + 20, build_card_loader.RESERVATION_END) - platform_profiles.BASE
            fake_orig = bytearray(max_off + 64)
            # Valid pre-indexed stp x29, x30, [sp, #-16]! at site; Sysc lock/unlock sequence; BL lookup/status at probe.
            site_off = site - platform_profiles.BASE
            fake_orig[site_off:site_off + 4] = (0xa9bf7bfd).to_bytes(4, 'little')
            mov_x0 = (0xd2880000, 0xf2a02460, 0xf2c00140, 0xd503201f)  # x0 = 0xa01234000; nop
            for i, w in enumerate(mov_x0):
                fake_orig[site_off + 0x4c + i * 4:site_off + 0x50 + i * 4] = w.to_bytes(4, 'little')
                fake_orig[site_off + 0xf8 + i * 4:site_off + 0xfc + i * 4] = w.to_bytes(4, 'little')
            fake_orig[site_off + 0x5c:site_off + 0x60] = build_card_loader.branch(site + 0x5c, site - 0x40, True)
            fake_orig[site_off + 0x108:site_off + 0x10c] = build_card_loader.branch(site + 0x108, site - 0x20, False)
            fake_orig[probe - platform_profiles.BASE:probe - platform_profiles.BASE + 4] = build_card_loader.branch(probe, lookup, True)
            fake_orig[probe + 16 - platform_profiles.BASE:probe + 20 - platform_profiles.BASE] = build_card_loader.branch(probe + 16, status, True)
            out_hdr = folder / 'day0_hdr'
            out_hdr.mkdir()
            build_card_loader.native_inputs('z9-c532', prof, bytes(fake_orig), out_hdr)
            hdr_text = (out_hdr / 'card_boot_profile.h').read_text(encoding='ascii')
            self.assertIn("#define FX_BOOT_DRIVE 'B'", hdr_text)
            self.assertIn('#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)', hdr_text)
            self.assertIn('#define FX_BOOT_DDR_MAX UINT64_C(0xb00000000)', hdr_text)
            self.assertIn('B:\\\\FENESTRA\\\\BOOT.BIN', hdr_text)
            bad_prof = dict(prof, boot_drive='1')
            with self.assertRaises(ValueError):
                build_card_loader.native_inputs('z9-c532', bad_prof, bytes(fake_orig), out_hdr)
            multi_prof = dict(prof, boot_drives=['A', 'B'])
            with self.assertRaises(ValueError):
                build_card_loader.native_inputs('z9-c532', multi_prof, bytes(fake_orig), out_hdr)

    def test_compat_prefix_abi_and_capability_passthrough(self):
        """COMPAT-04 / COMPAT-05: fx_modules_discover honors caller capability mask; fx_sdk_text_event & FxUiControl prefix rules."""
        import pack_module
        fw = bytes([0x42] * 32)
        custom_cap = 1 << 23  # Valid uint32 bit outside default FX_SDK_CAPS
        wlm_bytes = pack_module._emit_package(
            segments=[(0, bytes.fromhex('c0035fd6') + bytes(4092), 4096, 5, 4096)],
            relocations=[],
            entry=0,
            firmware=fw,
            capabilities=custom_cap,
            entry_abi=1,
            explicit_stacks=False,
        )
        wlm_hex = ','.join(str(b) for b in wlm_bytes)
        fixture = f'''
#include "fenestra_sdk.h"
#include "fenestra_services.h"
#include "fenestra_resident.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static const uint8_t g_pkg[] = {{{wlm_hex}}};
static const uint8_t g_fw[32] = {{{','.join(str(b) for b in fw)}}};
typedef struct {{ int idx; }} DirCtx;
static FxResult d_open(void *c) {{ ((DirCtx *)c)->idx = 0; return FX_OK; }}
static FxResult d_next(void *c, FxModuleDirectoryEntry *e) {{
    DirCtx *d = c;
    if (d->idx > 0) return FX_EMPTY;
    ++d->idx;
    memset(e, 0, sizeof(*e));
    strcpy(e->name, "accel.wlm");
    e->bytes = (uint64_t)sizeof(g_pkg);
    return FX_OK;
}}
static FxResult d_close(void *c) {{ (void)c; return FX_OK; }}
static FxResult d_read(void *c, const char *n, uint8_t *dst, uint32_t cap, uint32_t *out) {{
    (void)c; (void)n;
    if (cap < sizeof(g_pkg)) return FX_BOUNDS;
    memcpy(dst, g_pkg, sizeof(g_pkg));
    *out = (uint32_t)sizeof(g_pkg);
    return FX_OK;
}}
static void *m_alloc(void *c, uint32_t n) {{ (void)c; return malloc(n); }}
static void m_free(void *c, void *p) {{ (void)c; free(p); }}
FxResult fx_extensions_stop(FxPlatformOwner *o) {{ (void)o; return FX_OK; }}

int main(void) {{
    DirCtx dctx = {{0}};
    FxModuleDirectory dir = {{&dctx, d_open, d_next, d_close, d_read}};
    FxIndexMemory mem = {{0, m_alloc, m_free}};
    uint8_t scratch[16384];

    /* 1. COMPAT-05: default FX_SDK_CAPS rejects bit 23 */
    FxModuleInventory inv1;
    memset(&inv1, 0, sizeof(inv1));
    assert(fx_modules_discover(&dir, g_fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv1, mem) == FX_OK);
    assert(inv1.count == 0u);
    fx_modules_destroy(&inv1);

    /* 2. COMPAT-05: passing FX_SDK_CAPS | (1u<<23) accepts bit 23 instead of silently dropping it */
    FxModuleInventory inv2;
    memset(&inv2, 0, sizeof(inv2));
    assert(fx_modules_discover(&dir, g_fw, FX_SDK_CAPS | (1u << 23), scratch, sizeof(scratch), &inv2, mem) == FX_OK);
    assert(inv2.count == 1u && inv2.entries[0].required == (1u << 23));
    fx_modules_destroy(&inv2);

    /* 3. COMPAT-04: fx_sdk_text_event accepts future extended reply (> sizeof(FxUiTextEvent), <= FX_SERVICE_BYTES) */
    FxServiceReply rep;
    memset(&rep, 0, sizeof(rep));
    rep.result = FX_OK;
    FxUiTextEvent src_ev;
    memset(&src_ev, 0, sizeof(src_ev));
    src_ev.event.serial = 9u;
    src_ev.event.control = 1u;
    src_ev.event.event = FX_INPUT_TEXT;
    src_ev.event.value = 2u;
    strcpy(src_ev.text, "OK");
    memcpy(rep.data, &src_ev, sizeof(src_ev));
    rep.bytes = (uint32_t)sizeof(src_ev) + 16u;
    FxUiTextEvent dst_ev;
    memset(&dst_ev, 0, sizeof(dst_ev));
    assert(fx_sdk_text_event(&rep, &dst_ev) == FX_OK);
    assert(dst_ev.event.serial == 9u && !strcmp(dst_ev.text, "OK"));
    rep.bytes = (uint32_t)sizeof(src_ev) - 1u;
    assert(fx_sdk_text_event(&rep, &dst_ev) == FX_EMPTY);
    rep.bytes = FX_SERVICE_BYTES + 1u;
    assert(fx_sdk_text_event(&rep, &dst_ev) == FX_EMPTY);

    /* 4. COMPAT-04 / Track C5a: FxUiControl PUT accepts unified 672B FX_UI_CONTROL_BYTES and rejects undersized/retired 384B payloads */
    static const FxNamedBinding dummy_bind = {{
        .name = "test.dummy", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES,
        .version = 1u, .flags = FX_BIND_READ, .capabilities = FX_SDK_QUERY,
        .bytes = 4u, .address = 0x1000u,
    }};
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.count = 1u;
    plat.bindings = &dummy_bind;
    plat.model = "Test"; plat.firmware = "1.0";
    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxUiControl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    assert(sizeof(ctrl) == FX_UI_CONTROL_BYTES && FX_UI_CONTROL_BYTES == 672u);
    ctrl.abi = FX_UI_CONTROL_ABI; ctrl.bytes = FX_UI_CONTROL_BYTES;
    ctrl.id = 1u; ctrl.kind = FX_UI_ACTION; ctrl.flags = FX_UI_ENABLED | FX_UI_VISIBLE;
    strcpy(ctrl.label, "Go");
    FxServiceRequest req;
    memset(&req, 0, sizeof(req));
    req.operation = FX_S_UI; req.arg[0] = FX_UI_PUT;
    req.bytes = FX_UI_CONTROL_BYTES;
    memcpy(req.data, &ctrl, FX_UI_CONTROL_BYTES);
    assert(fx_platform_dispatch(&owner, &req, &rep) == FX_OK);
    req.bytes = FX_UI_CONTROL_BYTES - 4u;
    assert(fx_platform_dispatch(&owner, &req, &rep) == FX_ARGUMENT);
    req.bytes = 384u; /* Retired truncated v1 payload rejected */
    assert(fx_platform_dispatch(&owner, &req, &rep) == FX_ARGUMENT);
    return 0;
}}
'''
        _compile_and_run(
            self, 'compat-abi-',
            ['src/services.c', 'src/module.c', 'src/module_load_buffer.c', 'src/sha256.c', 'src/memory.c',
             'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
             'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/native_call.c', 'src/binding_store.c',
             'src/slot_pool.c', 'src/capacity.c', 'src/accounting.c', 'src/ui_document.c', 'src/text_fit.c'],
            fixture,
        )

    def test_compat_ptp_identity_forward_reserved_bytes(self):
        """COMPAT-09: host FXI1 parser ignores future reserved metadata bytes while rejecting invalid headers/digests."""
        import struct
        raw = bytearray(256)
        raw[0:4] = b'FXI1'
        struct.pack_into('<10I', raw, 4, 1, 256, 2, 1, 1, 1, 1 << (ptp_identity.IDENTITY_OPERATION - 1), 532, 1, 3)
        # Populate future reserved slots [44:64] and [240:256] with non-zero bytes.
        raw[44:48] = b'\x01\x02\x03\x04'
        raw[240:244] = b'\xaa\xbb\xcc\xdd'
        raw[64:96] = bytes([0x11] * 32)
        raw[96:128] = bytes([0x22] * 32)
        raw[128:160] = bytes([0x33] * 32)
        raw[160:168] = b'Nikon Z9'
        raw[208:214] = b'C 5.32'
        parsed = ptp_identity.parse_identity(bytes(raw))
        self.assertEqual(parsed['model'], 'Nikon Z9')
        self.assertEqual(parsed['firmware'], 'C 5.32')
        self.assertEqual(parsed['application_sha256'], '11' * 32)
        self.assertEqual(parsed['module_target_sha256'], '22' * 32)
        # Bad magic or missing capability still fails closed.
        bad = bytearray(raw); bad[0:4] = b'FXI2'
        with self.assertRaises(ValueError):
            ptp_identity.parse_identity(bytes(bad))
        bad_cap = bytearray(raw); struct.pack_into('<I', bad_cap, 28, 0)
        with self.assertRaises(ValueError):
            ptp_identity.parse_identity(bytes(bad_cap))


if __name__ == '__main__':
    unittest.main()
