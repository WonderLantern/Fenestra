"""Regression tests for pre-v1.0 exhaustive audit P0/P1/P2 fixes.

All tests execute real compiled C code or real host modules with negative
counter-examples so broken implementations fail closed.
"""
from __future__ import annotations

from binascii import crc_hqx
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / 'host', ROOT / 'tests'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path  # noqa: E402

import export_sdk  # noqa: E402
import file_io  # noqa: E402
import locate_profile  # noqa: E402
import platform_profiles  # noqa: E402
import ptp_client  # noqa: E402
import ptp_rtos  # noqa: E402
import zplugin  # noqa: E402


def _compiler() -> str:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
        raise AssertionError('no host C compiler on PATH')
    raise unittest.SkipTest('no host C compiler on PATH')


def _compile_and_run(test_case: unittest.TestCase, name: str, sources: list[str], harness: str,
                     *, extra_flags: list[str] | None = None) -> None:
    cc = _compiler()
    with tempfile.TemporaryDirectory(prefix=f'pre-v10-{name}-') as tmp:
        folder = Path(tmp)
        c_path = folder / f'{name}.c'
        exe = folder / (f'{name}.exe' if os.name == 'nt' else name)
        c_path.write_text(harness, encoding='ascii')
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            *(extra_flags or []),
            *[str(ROOT / s) for s in sources],
            str(c_path), '-o', str(exe),
        ]
        comp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        test_case.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
        run = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=60)
        test_case.assertEqual(run.returncode, 0, f'run failed:\n{run.stdout}\n{run.stderr}')


class PreV10FreezeAuditTests(unittest.TestCase):
    def test_scene_alpha_hud_occlusion_and_stream_broker_c_contracts(self) -> None:
        harness = r"""
#include "fenestra_scene.h"
#include "fenestra_hud.h"
#include "fenestra_stream.h"
#include "fenestra_frame_broker.h"
#include "fenestra_critical.h"
#include "fenestra_audio.h"
#include <assert.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(FxStream) == 192u, "FxStream cache-line-split v1.0 layout");
_Static_assert(offsetof(FxStream, written) == 64u, "producer atomics on CL1");
_Static_assert(offsetof(FxStream, read) == 128u, "consumer atomics on CL2");
_Static_assert(sizeof(FxFrameSlot) == 384u, "FxFrameSlot 6-cache-line v2 layout");
_Static_assert(offsetof(FxFrameSlot, leases) == 128u, "FxFrameSlot leases cache-line alignment");
_Static_assert(sizeof(FxFrameConsumer) == 64u, "FxFrameConsumer 1-cache-line layout");
_Static_assert(offsetof(FxCriticalCall, call) == 32u, "FxCriticalCall explicit reserved2");

static FxResult dummy_query(void *c, FxAudioInfo *o) { (void)c; (void)o; return FX_OK; }
static FxResult dummy_open(void *c, const FxAudioOpen *o, FxStream *s) { (void)c;(void)o;(void)s; return FX_OK; }
static FxResult dummy_simple(void *c) { (void)c; return FX_OK; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *b, uint32_t c, uint32_t d) {
    (void)o; (void)a; (void)b; (void)c; (void)d; return FX_CAPABILITY;
}

int main(void) {
    /* 1. Scene transparent clear validation (P0-06). */
    FxSceneCommand cmds[2] = {0};
    cmds[0] = (FxSceneCommand){ .kind = FX_SCENE_CLEAR, .rgb = 0u, .scale = FX_SCENE_CLEAR_TRANSPARENT };
    FxScene scene = { .width = 640u, .height = 480u, .capacity = 2u, .count = 1u, .commands = cmds };
    assert(fx_scene_validate(&scene) == FX_OK);
    /* Non-zero rgb with FX_SCENE_CLEAR_TRANSPARENT must fail closed. */
    cmds[0].rgb = 0x112233u;
    assert(fx_scene_validate(&scene) == FX_INTEGRITY);

    /* 2. HUD transparent clear, bar peak clamp, opaque upper-layer occlusion, and pressed_id clear. */
    FxHudDocument hud;
    assert(fx_hud_init(&hud, 320u, 240u) == FX_OK);
    FxHudWidget bg_btn = {
        .id = 1u, .kind = FX_HUD_BUTTON, .layer = FX_HUD_LAYER_WIDGETS,
        .x = 10u, .y = 10u, .w = 100u, .h = 40u, .border_px = 1u, .scale = 1u,
        .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE,
        .fg_rgb = 0xffffffu, .bg_rgb = 0x202020u,
    };
    FxHudWidget occluder = {
        .id = 2u, .kind = FX_HUD_RECT, .layer = FX_HUD_LAYER_ALERT,
        .x = 10u, .y = 10u, .w = 100u, .h = 40u,
        .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED,
        .fg_rgb = 0x404040u, .bg_rgb = 0x404040u,
    };
    FxHudWidget bar = {
        .id = 3u, .kind = FX_HUD_BAR, .layer = FX_HUD_LAYER_METERS,
        .x = 10u, .y = 60u, .w = 10u, .h = 10u, .border_px = 1u,
        .flags = FX_HUD_FLAG_VISIBLE,
        .fg_rgb = 0x00ff00u, .bg_rgb = 0x101010u, .focus_rgb = 0xff0000u,
        .value = 500u, .max_value = 1000u, .peak_value = 1000u,
    };
    assert(fx_hud_upsert(&hud, &bg_btn) == FX_OK);
    assert(fx_hud_upsert(&hud, &bar) == FX_OK);
    /* Without occluder, touch hits bg_btn and sets pressed_id = 1. */
    FxHudInput down = { .kind = FX_HUD_INPUT_TOUCH_DOWN, .x = 20u, .y = 20u };
    FxHudAction act = {0};
    assert(fx_hud_handle_input(&hud, &down, &act) == FX_OK);
    assert(hud.pressed_id == 1u);
    /* Updating widget 1 to disabled must clear pressed_id. */
    bg_btn.flags = FX_HUD_FLAG_VISIBLE;
    assert(fx_hud_upsert(&hud, &bg_btn) == FX_OK);
    assert(hud.pressed_id == 0u);
    bg_btn.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE;
    assert(fx_hud_upsert(&hud, &bg_btn) == FX_OK);
    /* Adding an opaque upper-layer panel above bg_btn occludes touches on bg_btn. */
    assert(fx_hud_upsert(&hud, &occluder) == FX_OK);
    assert(fx_hud_handle_input(&hud, &down, &act) == FX_OK);
    assert(hud.pressed_id == 0u && act.kind == FX_HUD_ACTION_NONE);
    /* Compiling HUD with clear_enabled = 0 emits FX_SCENE_CLEAR_TRANSPARENT and passes validation. */
    fx_hud_set_background(&hud, 0, 0u);
    FxSceneCommand compiled[FX_SCENE_COMMANDS];
    uint32_t compiled_count = 0u;
    assert(fx_hud_compile(&hud, compiled, FX_SCENE_COMMANDS, &compiled_count) == FX_OK);
    assert(compiled_count >= 1u && compiled[0].kind == FX_SCENE_CLEAR &&
           compiled[0].rgb == 0u && compiled[0].scale == FX_SCENE_CLEAR_TRANSPARENT);
    FxScene out_scene = {
        .width = 320u, .height = 240u, .capacity = FX_SCENE_COMMANDS,
        .count = compiled_count, .commands = compiled,
    };
    assert(fx_scene_validate(&out_scene) == FX_OK);

    /* 3. FrameBroker fail-closed quiesced(NULL) and close-vs-acquire (P0-12 / P1-18). */
    assert(fx_frame_broker_quiesced(NULL) == 0);
    FxFrameBroker broker;
    assert(fx_frame_broker_init(&broker, 4u, 1u) == FX_OK);
    assert(fx_frame_broker_subscribe(&broker, 0u, FX_FRAME_POLICY_LATEST) == FX_OK);
    FxFrameDescriptor desc = {
        .address = 0x1000u, .bytes = 64u, .width = 8u, .height = 8u,
        .stride = 8u, .format = 1u, .timestamp = 100u,
    };
    uint64_t seq = 0u;
    assert(fx_frame_broker_publish(&broker, &desc, &seq) == FX_OK && seq == 1u);
    FxFrameLease lease = {0};
    assert(fx_frame_broker_acquire(&broker, 0u, &lease) == FX_OK);
    fx_frame_broker_close(&broker);
    assert(fx_frame_broker_quiesced(&broker) == 0);
    assert(fx_frame_broker_release(&broker, &lease) == FX_OK);
    assert(fx_frame_broker_quiesced(&broker) == 1);

    /* 4. Audio STOP rejected from OPENING/CLOSING/FAILED (P1-19). */
    FxAudioDevice dev = {
        .driver = { .query = dummy_query, .open = dummy_open, .start = dummy_simple,
                    .stop = dummy_simple, .close = dummy_simple },
        .owner = 1u, .generation = 1u, .state = FX_AUDIO_OPENING,
    };
    FxProviderClient cli = { 1u, sizeof(cli), 1u, 1u };
    FxServiceReply rep = {0};
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_STOP, NULL, 0u, &rep) == FX_STATE);
    dev.state = FX_AUDIO_CLOSING;
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_STOP, NULL, 0u, &rep) == FX_STATE);
    dev.state = FX_AUDIO_FAILED;
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_STOP, NULL, 0u, &rep) == FX_STATE);
    dev.state = FX_AUDIO_RUNNING;
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_STOP, NULL, 0u, &rep) == FX_OK);
    assert(dev.state == FX_AUDIO_STOPPED);
    return 0;
}
"""
        _compile_and_run(
            self,
            'scene_hud_broker',
            ['src/scene.c', 'src/hud.c', 'src/stream.c', 'src/frame_broker.c', 'src/audio.c', 'src/memory.c'],
            harness,
        )

    def test_startup_service_and_rtos_revoke_c_contracts(self) -> None:
        harness = r"""
#include "fenestra_startup_service.h"
#include "fenestra_native_rtos.h"
#include <assert.h>
#include <string.h>

static int g_activate_calls = 0;
static int g_clean_removed = 0;
static int g_flag_present = 0;
static uint8_t g_flag_data[64];
static FxResult g_io_read_err = FX_IO;
static FxResult g_health_res = FX_BUSY;

static FxResult io_read(void *ctx, uint32_t kind, uint8_t *out, uint32_t cap, uint32_t *n) {
    (void)ctx; (void)cap;
    if (g_io_read_err != FX_OK) return g_io_read_err;
    if (kind == FX_STARTUP_FLAG && g_flag_present) {
        memcpy(out, g_flag_data, 64u); *n = 64u; return FX_OK;
    }
    return FX_EMPTY;
}
static FxResult io_create(void *ctx, uint32_t kind, const uint8_t *data, uint32_t bytes) {
    (void)ctx;
    if (kind == FX_STARTUP_FLAG && bytes == 64u) {
        memcpy(g_flag_data, data, 64u);
        g_flag_present = 1;
    }
    return FX_OK;
}
static FxResult io_remove(void *ctx, uint32_t kind) {
    (void)ctx;
    if (kind == FX_STARTUP_FLAG) { g_flag_present = 0; ++g_clean_removed; }
    return FX_OK;
}
static FxResult b_activate(void *c) { (void)c; ++g_activate_calls; return FX_OK; }
static FxResult b_health(void *c) { (void)c; return g_health_res; }
static FxResult b_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }
static uint64_t b_token(void *c) { (void)c; return 42u; }

static FxRtos g_rtos;
static FxPtp g_ptp;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void d_cmd(const char *a, char *b) { (void)a; (void)b; }
static int32_t d_fmt(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d;return 0; }
static int32_t d_create(const FxRtosNativeTask *t) { (void)t; return 1; }
static int32_t d_resume(int32_t id) { (void)id; return 0; }
static int32_t d_delay(uint32_t ms) { (void)ms; return 0; }

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = d_cmd, .format = d_fmt,
    .create = d_create, .resume = d_resume, .delay = d_delay,
};
int32_t fx_native_mmu_query_attr_locked(void *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*a)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)c;(void)t;(void)u;(void)a;(void)va;(void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(void *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
    uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return -1;
}

int main(void) {
    /* 1. Startup service: after 100 failed boot inspects, a late mid-session inspect
     * must NOT activate modules (P1-23). */
    FxStartupService svc;
    fx_startup_service_init(&svc, 0x00090532u,
        (FxStartupBackend){ NULL, b_activate, b_health, b_stop, b_token });
    svc.io = (FxStartupIO){ NULL, io_read, io_create, io_remove };
    svc.journal.desired = FX_STARTUP_DEMO | FX_STARTUP_AUTO;
    g_io_read_err = FX_IO;
    for (uint32_t i = 0u; i < FX_STARTUP_MAX_ATTEMPTS + 5u; ++i)
        fx_startup_service_tick(&svc);
    assert(svc.automatic_attempted == 1u && g_activate_calls == 0);
    g_io_read_err = FX_OK;
    atomic_store(&svc.inspect_requested, 1u);
    fx_startup_service_tick(&svc);
    assert(svc.journal.phase == FX_STARTUP_READY && g_activate_calls == 0);

    /* 2. Startup service: shutdown promotes ARMED -> RUNNING when health() == FX_OK
     * so clean shutdown removes the real FXBOOT1 flag instead of triggering crash recovery. */
    assert(fx_startup_arm(&svc.journal, &svc.io, 42u) == FX_OK);
    assert(svc.journal.phase == FX_STARTUP_ARMED && g_flag_present == 1);
    g_health_res = FX_OK;
    uint32_t sd_ep = fx_startup_service_begin_shutdown(&svc);
    fx_startup_service_tick(&svc);
    assert(fx_startup_service_shutdown_completed(&svc, sd_ep));
    assert(g_flag_present == 0 && g_clean_removed == 1);

    /* 3. RTOS revoke on DONE job must NOT poison s->closed; op=5 rejects when ptp->enabled == 0 (P1-24). */
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_ptp, 0, sizeof(g_ptp));
    atomic_store(&g_rtos.phase, FX_RTOS_DONE);
    fx_rtos_revoke();
    assert(atomic_load(&g_rtos.closed) == 0u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);
    uint8_t req[32] = {0}, out[64] = {0};
    uint32_t n = 0u;
    fx_ptp_put32(req, 5u);
    fx_ptp_put32(req + 4, 0u);
    fx_ptp_put32(req + 8, 100u);
    memcpy(req + 12, "hi", 2u);
    assert(fx_rtos_request(req, 14u, out, &n) == FX_PTP_CLOSED);
    atomic_store(&g_ptp.enabled, 1u);
    assert(fx_rtos_request(req, 14u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_QUEUED);
    atomic_store(&g_ptp.enabled, 0u);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED && atomic_load(&g_rtos.closed) == 0u &&
           atomic_load(&g_rtos.rejected) == 1u && fx_rtos_quiesced() == 1);
    return 0;
}
"""
        _compile_and_run(
            self,
            'startup_rtos',
            ['src/startup.c', 'src/startup_files.c', 'src/startup_service.c', 'src/native_rtos.c', 'src/ptp.c', 'src/memory.c'],
            harness,
        )

    def test_wlm_fnor_extensible_headers_and_nor_full_read_c_contracts(self) -> None:
        harness = r"""
#include "fenestra_module.h"
#include "fenestra_nor.h"
#include "fenestra_platform.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <string.h>

static void put32(uint8_t *p, uint32_t v) {
    for (uint32_t i = 0u; i < 4u; ++i) p[i] = (uint8_t)(v >> (i * 8u));
}
static void put64(uint8_t *p, uint64_t v) {
    for (uint32_t i = 0u; i < 8u; ++i) p[i] = (uint8_t)(v >> (i * 8u));
}

static uint8_t g_nor_buf[64];
static FxResult short_read(void *ctx, uint64_t off, void *out, uint32_t bytes, uint32_t *done) {
    (void)ctx;
    uint32_t chunk = bytes > 5u ? 5u : bytes;
    memcpy(out, g_nor_buf + off, chunk);
    *done = chunk;
    return FX_OK;
}

int main(void) {
    /* 1. fx_nor_view_read loops over arbitrary short reads until all bytes arrive (P1-13). */
    for (uint32_t i = 0u; i < 64u; ++i) g_nor_buf[i] = (uint8_t)(i ^ 0x5au);
    FxNorView view = {
        .original = { NULL, short_read },
        .offset = 0u,
        .bytes = 64u,
        .fragments = NULL,
        .count = 0u,
    };
    uint8_t got[64] = {0};
    uint32_t actual = 0u;
    assert(fx_nor_view_read(&view, 0u, got, 64u, &actual) == FX_OK);
    assert(actual == 64u && memcmp(got, g_nor_buf, 64u) == 0);

    /* 2. .wlm v4 extensible header (160 B), advisory vs mandatory flags, optional_capabilities (P0-02). */
    uint8_t fw[32];
    memset(fw, 0x42, sizeof(fw));
    uint8_t pkg[160 + 24 + 4];
    memset(pkg, 0, sizeof(pkg));
    memcpy(pkg, "FENESTRA", 8u);
    put32(pkg + 8u, 4u);            /* version = 4 */
    put32(pkg + 12u, 160u);         /* extended header_bytes = 160 */
    put32(pkg + 16u, FX_ABI);
    put32(pkg + 20u, FX_ISA_AARCH64);
    memcpy(pkg + 24u, fw, 32u);     /* target firmware identity */
    put32(pkg + 88u, (uint32_t)sizeof(pkg)); /* package_bytes */
    put32(pkg + 92u, 4096u);        /* image_bytes */
    put32(pkg + 96u, 0u);           /* entry_offset */
    put32(pkg + 100u, 1u);          /* segment_count */
    put32(pkg + 104u, 0u);          /* relocation_count */
    put64(pkg + 108u, FX_SDK_NATIVE); /* required_capabilities (at offset 108? check!) */
    /* Wait: let's check exact header layout:
     * 0..7 magic, 8..11 ver, 12..15 hdr_bytes, 16..19 abi, 20..23 isa,
     * 24..55 target[32], 56..87 digest[32], 88..91 pkg_bytes, 92..95 image_bytes,
     * 96..99 entry_offset, 100..103 seg_count, 104..107 reloc_count,
     * 108..115 required_caps (8B), 116..119 entry_abi, 120..127 stacks (0 for v4),
     * 128..135 optional_caps (8B), 136..139 header_flags (4B), 140..159 reserved(0). */
    put32(pkg + 116u, FX_MODULE_ENTRY_NATIVE);
    put64(pkg + 128u, FX_SDK_QUERY);
    put32(pkg + 136u, 0x00010000u); /* advisory flag bit 16 */
    /* Segment 0 (24 bytes) at offset 160: image_offset=0, file_offset=184, file_bytes=4, mem=4, RX, align=4096 */
    uint8_t *seg = pkg + 160u;
    put32(seg + 0u, 0u);
    put32(seg + 4u, 184u);
    put32(seg + 8u, 4u);
    put32(seg + 12u, 4u);
    put32(seg + 16u, FX_READ | FX_EXECUTE);
    put32(seg + 20u, 4096u);
    put32(pkg + 184u, 0xd65f03c0u); /* RET */

    /* Body SHA-256 covers [128 .. sizeof(pkg)), including extended header bytes [128..160). */
    uint8_t digest[32];
    fx_sha256(pkg + FX_MODULE_HEADER, (uint32_t)(sizeof(pkg) - FX_MODULE_HEADER), digest);
    memcpy(pkg + 56u, digest, 32u);

    FxModule mod = {0};
    assert(fx_module_inspect(pkg, (uint32_t)sizeof(pkg), fw, FX_SDK_NATIVE, 65536u, &mod) == FX_OK);
    assert(mod.header_bytes == 160u);
    assert(mod.optional_capabilities == FX_SDK_QUERY);
    assert(mod.header_flags == 0x00010000u);

    /* Setting unknown mandatory header_flags bit 0 must fail closed even with recomputed digest! */
    put32(pkg + 136u, 0x00000001u);
    fx_sha256(pkg + FX_MODULE_HEADER, (uint32_t)(sizeof(pkg) - FX_MODULE_HEADER), digest);
    memcpy(pkg + 56u, digest, 32u);
    assert(fx_module_inspect(pkg, (uint32_t)sizeof(pkg), fw, FX_SDK_NATIVE, 65536u, &mod) == FX_CAPABILITY);
    return 0;
}
"""
        _compile_and_run(
            self,
            'wlm_nor_ext',
            ['src/module.c', 'src/nor.c', 'src/overlay_ranges.c', 'src/sha256.c', 'src/memory.c'],
            harness,
        )

    def test_ptp_client_flags_payload_limit_and_rtos_job_mismatch(self) -> None:
        class FakeTransport:
            def __init__(self, limit: int, flags: int):
                self.limit = limit
                self.flags = flags
                self.last_fetch_max = 0
                self.last_write = b''

            def read(self, op, params, maximum):
                if op == 0x95e0:
                    return (
                        struct.pack('<4sIQ4I', b'FXP2', 2, 0x1122334455, self.limit, 3, 110, 1)
                        + struct.pack('<II', 0, self.flags)
                        + bytes(24)
                    )
                self.last_fetch_max = maximum
                req = self.last_write
                resp = req[:24] + struct.pack('<I', 0x80000000) + bytes(4) + req[32:]
                return resp[:28] + struct.pack('<I', zlib.crc32(resp)) + resp[32:]

            def write(self, op, params, payload):
                self.last_write = payload

        t = FakeTransport(limit=4096, flags=4)
        cli = ptp_client.Client(t)
        info = cli.hello()
        self.assertTrue(info['job_control'])
        self.assertFalse(info['privileged_backend'])
        self.assertEqual(info['payload_limit'], 4096)
        payload = b'Z' * 2048
        cli.submit(2, payload)
        self.assertEqual(cli.fetch(), payload)
        self.assertEqual(t.last_fetch_max, 4096 + 32)

        t2 = FakeTransport(limit=1024, flags=5)
        cli2 = ptp_client.Client(t2)
        self.assertTrue(cli2.hello()['privileged_backend'])

        rtos = ptp_rtos.RtosDebug(cli2)
        with patch.object(rtos, 'job_status', return_value={'job': 99, 'produced': 0, 'phase': 3}):
            with self.assertRaisesRegex(ValueError, 'job identity mismatch'):
                rtos.wait_job(7, timeout=1.0)

    def test_host_tools_fat_fallback_version_nor_and_tbz_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / 'out.bin'
            with patch('os.link', side_effect=OSError('hard link not supported on FAT')):
                file_io.atomic_new(dst, b'fenestra')
            self.assertEqual(dst.read_bytes(), b'fenestra')
            with patch('os.link', side_effect=OSError('hard link not supported on FAT')):
                with self.assertRaises(FileExistsError):
                    file_io.atomic_new(dst, b'overwrite')

        with self.assertRaises(ValueError):
            zplugin.parse_firmware_version('C 1.5')
        self.assertEqual(zplugin.parse_firmware_version('C 10.00'), (10 << 16) | 0)
        m = zplugin.ZFLASHKIT_NAME_RE.match('z9-fenestra-c1000-loader.zplugin')
        self.assertIsNotNone(m)
        self.assertEqual((int(m.group(2)), int(m.group(3))), (10, 0))

        payload = bytes((i * 13) & 0xFF for i in range(4096))
        prof = {'bytes': len(payload), 'zplugin': {'base': 0x200000}}
        with tempfile.TemporaryDirectory() as tmp:
            p64 = Path(tmp) / 'nor64.bin'
            with p64.open('wb') as f:
                f.seek(0x200000)
                f.write(payload)
                f.seek(0x4000000 - 1)
                f.write(b'\x00')
            self.assertEqual(platform_profiles.read_stock_application(prof, p64), payload)

        even_eg = bytearray(0x9000)
        struct.pack_into('<Q', even_eg, 0x8140, 3)
        even_crc = crc_hqx(even_eg, 0)
        even_with_crc = bytes(even_eg) + struct.pack('>H', even_crc)
        self.assertEqual(len(even_with_crc) & 1, 0)
        self.assertEqual(locate_profile.normalize_locate_firmware(even_with_crc), bytes(even_eg))

        import verify_target_rom_contracts as rom_audit
        self.assertTrue(rom_audit.is_pc_relative_word(0x36000100))  # tbz x0, #0, #0x20
        self.assertFalse(rom_audit.is_pc_relative_word(0xd503201f)) # nop

        self.assertTrue(len(export_sdk.PUBLIC_SDK_HEADERS) > 0)
        for h in export_sdk.PUBLIC_SDK_HEADERS:
            name = Path(h).name
            self.assertFalse(name.startswith('fenestra_c110_'), f'camera-private header leaked: {h}')
            self.assertNotIn('core_port', name)
            self.assertNotIn('card_boot', name)

    def test_r10_mem01_aarch64_exact_bounds_and_guard_pages(self):
        """R10-T01/T02 (MEM-01): hardware guard-page test + AArch64 Unicorn per-instruction
        memory trace proving zero reads before source, zero reads past source+len,
        and strict natural alignment across all (src_off, dst_off, len) combinations."""
        # 1. Host C hardware guard-page test (upper & lower PAGE_NOACCESS / PROT_NONE boundaries).
        harness = r'''
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
static uint8_t *alloc_guarded(size_t *page_out) {
    SYSTEM_INFO si; GetSystemInfo(&si);
    size_t pg = (size_t)si.dwPageSize;
    uint8_t *base = (uint8_t *)VirtualAlloc(NULL, pg * 3u, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    assert(base != NULL);
    DWORD old = 0;
    assert(VirtualProtect(base, pg, PAGE_NOACCESS, &old));
    assert(VirtualProtect(base + pg * 2u, pg, PAGE_NOACCESS, &old));
    *page_out = pg;
    return base + pg;
}
static void free_guarded(uint8_t *mid, size_t pg) {
    VirtualFree(mid - pg, 0, MEM_RELEASE);
}
#else
#include <sys/mman.h>
#include <unistd.h>
static uint8_t *alloc_guarded(size_t *page_out) {
    size_t pg = (size_t)sysconf(_SC_PAGESIZE);
    uint8_t *base = (uint8_t *)mmap(NULL, pg * 3u, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(base != MAP_FAILED);
    assert(mprotect(base, pg, PROT_NONE) == 0);
    assert(mprotect(base + pg * 2u, pg, PROT_NONE) == 0);
    *page_out = pg;
    return base + pg;
}
static void free_guarded(uint8_t *mid, size_t pg) {
    munmap(mid - pg, pg * 3u);
}
#endif

int main(void) {
    size_t pg = 0u;
    uint8_t *src_pg = alloc_guarded(&pg);
    uint8_t *dst_pg = alloc_guarded(&pg);
    const size_t lens[] = {0u, 1u, 3u, 7u, 8u, 15u, 16u, 31u, 32u, 33u, 40u, 47u, 48u, 63u, 64u, 79u, 96u};
    for (size_t li = 0u; li < sizeof(lens)/sizeof(lens[0]); ++li) {
        size_t n = lens[li];
        for (size_t so = 0u; so < 8u; ++so) {
            for (size_t doff = 0u; doff < 8u; ++doff) {
                /* Flush against lower guard page (page start + off) */
                uint8_t *s_lo = src_pg + so;
                uint8_t *d_lo = dst_pg + doff;
                for (size_t k = 0u; k < n; ++k) s_lo[k] = (uint8_t)((k * 29u + so * 7u + doff + 1u) & 0xffu);
                fx_memset(d_lo, 0xA5, n);
                fx_memcpy(d_lo, s_lo, n);
                assert(fx_memcmp(d_lo, s_lo, n) == 0);

                /* Flush against upper guard page (page end - n) */
                if (n > 0u) {
                    uint8_t *s_hi = src_pg + pg - n;
                    uint8_t *d_hi = dst_pg + pg - n;
                    for (size_t k = 0u; k < n; ++k) s_hi[k] = (uint8_t)((k * 17u + n + 3u) & 0xffu);
                    fx_memset(d_hi, 0x5A, n);
                    fx_memcpy(d_hi, s_hi, n);
                    assert(fx_memcmp(d_hi, s_hi, n) == 0);
                }
            }
        }
        /* Overlapping forward and backward fx_memmove */
        if (n >= 4u) {
            for (size_t off = 0u; off < 8u; ++off) {
                for (size_t delta = 1u; delta <= 11u && delta < n; ++delta) {
                    uint8_t ref[256];
                    for (size_t k = 0u; k < 200u; ++k) ref[k] = (uint8_t)((k * 13u + 5u) & 0xffu);
                    memcpy(src_pg + off, ref, 200u);
                    memmove(ref + delta, ref, n);
                    fx_memmove(src_pg + off + delta, src_pg + off, n);
                    assert(memcmp(src_pg + off, ref, 200u) == 0);

                    memcpy(src_pg + off, ref, 200u);
                    memmove(ref, ref + delta, n);
                    fx_memmove(src_pg + off, src_pg + off + delta, n);
                    assert(memcmp(src_pg + off, ref, 200u) == 0);
                }
            }
        }
    }
    free_guarded(src_pg, pg);
    free_guarded(dst_pg, pg);
    return 0;
}
'''
        _compile_and_run(self, 'r10-mem01-guard', ['src/memory.c'], harness, extra_flags=['-O2', '-fno-unroll-loops'])

        # 2. AArch64 Unicorn per-instruction memory-access bounds & strict-alignment proof
        # on the real compiled aarch64-none-elf object code of src/memory.c.
        clang = shutil.which('clang')
        lld = shutil.which('ld.lld')
        try:
            import unicorn
            from unicorn import arm64_const
        except ImportError:
            unicorn = None
        if not (clang and lld and unicorn):
            if (
                os.environ.get('FENESTRA_STRICT_TESTS') == '1'
                or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1'
                or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1'
            ):
                self.fail('clang, ld.lld, and unicorn required for MEM-01 AArch64 check')
            self.skipTest('clang, ld.lld, or unicorn unavailable for MEM-01 AArch64 check')

        with tempfile.TemporaryDirectory(prefix='r10-mem01-uc-') as tmp:
            folder = Path(tmp)
            obj = folder / 'memory.o'
            elf = folder / 'memory.elf'
            subprocess.check_call([
                clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-fno-unroll-loops',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-I', str(ROOT / 'include'), '-c', str(ROOT / 'src/memory.c'), '-o', str(obj),
            ])
            ld_script = folder / 'link.ld'
            ld_script.write_text('SECTIONS { . = 0x10000; .text : { *(.text*) } }\n', encoding='utf-8')
            subprocess.check_call([
                lld, '-m', 'aarch64elf', '-T', str(ld_script), '-e', 'fx_memcpy', str(obj), '-o', str(elf),
            ])
            raw = elf.read_bytes()
            # Parse ELF64 program headers (PT_LOAD) and .symtab without external llvm-nm/objcopy.
            e_phoff, e_shoff = struct.unpack_from('<QQ', raw, 32)
            e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from('<HHHH', raw, 54)
            uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
            CODE_BASE = 0x10000
            uc.mem_map(CODE_BASE, 0x10000)
            for i in range(e_phnum):
                p_type, p_flags, p_off, p_va, _pa, p_filesz, _memsz, _align = struct.unpack_from(
                    '<IIQQQQQQ', raw, e_phoff + i * e_phentsize)
                if p_type == 1 and p_filesz:
                    uc.mem_write(p_va, raw[p_off:p_off + p_filesz])
            syms = {}
            shdrs = [struct.unpack_from('<IIQQQQIIQQ', raw, e_shoff + i * e_shentsize) for i in range(e_shnum)]
            for sh_type, _f, _a, sh_off, sh_sz, sh_link, _info, _al, sh_entsz in (
                    (s[1], s[2], s[3], s[4], s[5], s[6], s[7], s[8], s[9]) for s in shdrs):
                if sh_type == 2 and sh_entsz >= 24:  # SHT_SYMTAB
                    str_off = shdrs[sh_link][4]
                    for off in range(0, sh_sz, sh_entsz):
                        st_name, _info, _other, _shndx, st_val, _st_sz = struct.unpack_from('<IBBHQQ', raw, sh_off + off)
                        if st_name:
                            end = raw.index(b'\x00', str_off + st_name)
                            syms[raw[str_off + st_name:end].decode('ascii', 'ignore')] = st_val
            self.assertIn('fx_memcpy', syms)
            self.assertIn('fx_memmove', syms)
            self.assertIn('fx_memcmp', syms)

            DATA_BASE = 0x40000
            STACK_BASE = 0x60000
            STOP_PC = 0x1fffc
            uc.mem_map(DATA_BASE, 0x10000)
            uc.mem_map(STACK_BASE, 0x10000)

            bounds = {'r_lo': 0, 'r_hi': 0, 'w_lo': 0, 'w_hi': 0, 'err': None}

            def hook_mem(emu, access, address, size, value, _user):
                if STACK_BASE <= address < STACK_BASE + 0x10000:
                    return
                if size > 1 and (address & (size - 1)) != 0:
                    bounds['err'] = f'unaligned access addr={address:#x} size={size}'
                    emu.emu_stop()
                    return
                if access == unicorn.UC_MEM_READ:
                    if address < bounds['r_lo'] or address + size > bounds['r_hi']:
                        bounds['err'] = (f'OOB read [{address:#x}, {address + size:#x}) '
                                         f'outside [{bounds["r_lo"]:#x}, {bounds["r_hi"]:#x})')
                        emu.emu_stop()
                elif access == unicorn.UC_MEM_WRITE:
                    if address < bounds['w_lo'] or address + size > bounds['w_hi']:
                        bounds['err'] = (f'OOB write [{address:#x}, {address + size:#x}) '
                                         f'outside [{bounds["w_lo"]:#x}, {bounds["w_hi"]:#x})')
                        emu.emu_stop()

            uc.hook_add(unicorn.UC_HOOK_MEM_READ | unicorn.UC_HOOK_MEM_WRITE, hook_mem)

            for length in (1, 7, 8, 15, 16, 31, 32, 33, 40, 47, 48, 63, 64, 65):
                for so in range(8):
                    for doff in range(8):
                        src_addr = DATA_BASE + 0x1000 + so
                        dst_addr = DATA_BASE + 0x4000 + doff
                        pattern = bytes(((k * 37 + so * 11 + doff * 3 + 1) & 0xff) for k in range(length))
                        uc.mem_write(DATA_BASE + 0x0f80, b'\xEE' * 0x200)
                        uc.mem_write(DATA_BASE + 0x3f80, b'\xCC' * 0x200)
                        uc.mem_write(src_addr, pattern)
                        bounds.update(r_lo=src_addr, r_hi=src_addr + length,
                                      w_lo=dst_addr, w_hi=dst_addr + length, err=None)
                        uc.reg_write(arm64_const.UC_ARM64_REG_SP, STACK_BASE + 0x8000)
                        uc.reg_write(arm64_const.UC_ARM64_REG_X0, dst_addr)
                        uc.reg_write(arm64_const.UC_ARM64_REG_X1, src_addr)
                        uc.reg_write(arm64_const.UC_ARM64_REG_X2, length)
                        uc.reg_write(arm64_const.UC_ARM64_REG_LR, STOP_PC)
                        uc.emu_start(syms['fx_memcpy'], STOP_PC)
                        self.assertIsNone(bounds['err'],
                                          f'fx_memcpy(so={so}, doff={doff}, len={length}): {bounds["err"]}')
                        self.assertEqual(bytes(uc.mem_read(dst_addr, length)), pattern)

    def test_r10_frame_broker_fb02_fb03_fb04_fb06(self):
        """R10-T03/T04/T05/T06: per-lease one-shot identity (FB-03), active_ops broker
        quiescence (FB-02), 4-state unsubscribe/resubscribe fencing (FB-04), and
        UINT64_MAX terminal sequence sentinel (FB-06)."""
        harness = r'''
#include "fenestra_frame_broker.h"
#include <assert.h>
#include <stdatomic.h>
#include <string.h>

int main(void) {
    FxFrameBroker b;
    assert(fx_frame_broker_init(&b, 4u, 77u) == FX_OK);
    assert(fx_frame_broker_subscribe(&b, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    assert(fx_frame_broker_subscribe(&b, 1u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    assert(fx_frame_broker_subscribe(&b, 2u, FX_FRAME_POLICY_ORDERED) == FX_OK);

    FxFrameDescriptor d = {0};
    d.address = 0x90000000ULL;
    d.bytes = 4096u;
    uint64_t seq = 0u;
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_OK && seq == 1u);

    /* FB-03: Two consumers acquire the same frame -> distinct one-shot lease tokens. */
    FxFrameLease l0, l1, l2;
    assert(fx_frame_broker_acquire(&b, 0u, &l0) == FX_OK);
    assert(fx_frame_broker_acquire(&b, 1u, &l1) == FX_OK);
    assert(l0.slot == l1.slot && l0.generation == l1.generation);
    assert(l0.lease_slot < FX_FRAME_BROKER_MAX_LEASES && l1.lease_slot < FX_FRAME_BROKER_MAX_LEASES);
    assert(l0.lease_slot != l1.lease_slot);
    assert(l0.lease_token != 0u && l1.lease_token != 0u && l0.lease_token != l1.lease_token);

    /* Copy l0, release l0, then release stale copy while l1 is still held:
     * MUST return FX_STALE and MUST NOT consume l1's active lease! */
    FxFrameLease l0_copy = l0;
    assert(fx_frame_broker_release(&b, &l0) == FX_OK);
    assert(fx_frame_broker_release(&b, &l0_copy) == FX_STALE);

    /* Consumer 2 acquires the same frame AFTER l0 released -> gets a fresh bit
     * (never reusing l0's bit within the same generation), so releasing l0_copy
     * again STILL returns FX_STALE without disturbing l1 or l2! */
    assert(fx_frame_broker_acquire(&b, 2u, &l2) == FX_OK);
    assert(l2.slot == l1.slot && l2.generation == l1.generation);
    assert(l2.lease_token != l0_copy.lease_token && l2.lease_token != l1.lease_token);
    assert(fx_frame_broker_release(&b, &l0_copy) == FX_STALE);

    /* Both l1 and l2 must still release cleanly with FX_OK. */
    assert(fx_frame_broker_release(&b, &l1) == FX_OK);
    assert(fx_frame_broker_release(&b, &l2) == FX_OK);

    /* FB-04: Unsubscribe clears policy BEFORE FREE; in-flight acquire_busy blocks unsubscribe & re-subscribe. */
    atomic_store(&b.consumers[0].acquire_busy, 1u);
    assert(fx_frame_broker_unsubscribe(&b, 0u) == FX_BUSY);
    atomic_store(&b.consumers[0].acquire_busy, 0u);
    assert(fx_frame_broker_unsubscribe(&b, 0u) == FX_OK);
    assert(atomic_load(&b.consumers[0].policy) == 0u);
    atomic_store(&b.consumers[0].acquire_busy, 1u);
    assert(fx_frame_broker_subscribe(&b, 0u, FX_FRAME_POLICY_LATEST) == FX_BUSY);
    atomic_store(&b.consumers[0].acquire_busy, 0u);
    assert(fx_frame_broker_subscribe(&b, 0u, FX_FRAME_POLICY_LATEST) == FX_OK);
    assert(atomic_load(&b.consumers[0].policy) == FX_FRAME_POLICY_LATEST);

    /* FB-06: Terminal sequence UINT64_MAX - 1 is published once, acquired once, never re-acquired. */
    FxFrameBroker bmax;
    assert(fx_frame_broker_init(&bmax, 2u, 88u) == FX_OK);
    atomic_store(&bmax.sequence, UINT64_MAX - 2u);
    assert(fx_frame_broker_subscribe(&bmax, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    assert(fx_frame_broker_publish(&bmax, &d, &seq) == FX_OK && seq == UINT64_MAX - 1u);
    assert(fx_frame_broker_publish(&bmax, &d, &seq) == FX_BUDGET);
    FxFrameLease lmax;
    assert(fx_frame_broker_acquire(&bmax, 0u, &lmax) == FX_OK);
    assert(lmax.desc.sequence == UINT64_MAX - 1u);
    assert(fx_frame_broker_acquire(&bmax, 0u, &lmax) == FX_EMPTY);
    assert(fx_frame_broker_release(&bmax, &lmax) == FX_OK);

    /* FB-02: active_ops gates fx_frame_broker_quiesced() even when all slot masks are 0. */
    assert(atomic_load(&b.active_ops) == 0u);
    fx_frame_broker_close(&b);
    atomic_store(&b.active_ops, 1u);
    assert(fx_frame_broker_quiesced(&b) == 0);
    atomic_store(&b.active_ops, 0u);
    assert(fx_frame_broker_quiesced(&b) == 1);
    return 0;
}
'''
        _compile_and_run(self, 'r10-fb', ['src/frame_broker.c', 'src/memory.c'], harness)

    def test_r10_hud_gestures_occlusion_and_startup_serialization(self):
        """R10-T07/T08/T13 + DOC-02: HUD same-revision touch gestures across telemetry updates,
        stale TOUCH_UP/TOUCH_CANCEL pressed cleanup, viewport/occlusion focus unification,
        START-06 full-I/O Saving lock & FX_BUSY overlap rejection, and DOC-02 wording."""
        mm_doc02 = r'''
#include "fenestra_module_manager.h"
#include "fenestra_platform.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>
static void *mm_alloc(void *c, uint32_t n) { (void)c; return calloc(1u, n ? n : 1u); }
static void mm_free(void *c, void *p) { (void)c; free(p); }
static FxResult mm_open(void *c) { (void)c; return FX_EMPTY; }
static FxResult mm_next(void *c, FxModuleDirectoryEntry *e) { (void)c;(void)e; return FX_EMPTY; }
static FxResult mm_close(void *c) { (void)c; return FX_OK; }
static FxResult mm_read(void *c, const char *n, uint8_t *b, uint32_t cap, uint32_t *g) { (void)c;(void)n;(void)b;(void)cap;*g=0;return FX_IO; }
static FxResult mm_ren(void *c, const char *a, const char *b) { (void)c;(void)a;(void)b; return FX_OK; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
int main(void) {
    static FxModuleManager m;
    FxNamedBinding binds[1] = {{.name="core.self",.kind=FX_BIND_DEVICE,.abi=FX_CALL_DEVICE,.version=1u,.address=1u}};
    FxPlatform plat = {.abi=FX_PLATFORM_ABI,.bindings=binds,.count=1u};
    FxModuleManagerIO io = {.directory={0,mm_open,mm_next,mm_close,mm_read},.memory={0,mm_alloc,mm_free},.rename=mm_ren};
    assert(fx_module_manager_init(&m, &plat, &io, 0) == FX_OK);
    static FxUiControl snap[32];
    uint32_t count = 0u, rev = 0u;
    assert(fx_ui_snapshot(&m.ui, snap, 32u, &count, &rev) == FX_OK && count > 0u);
    for (uint32_t i = 0u; i < count; ++i) {
        assert(strstr(snap[i].label, "On Activate") == NULL);
        assert(strstr(snap[i].text, "On Activate") == NULL);
    }
    fx_module_manager_destroy(&m);
    return 0;
}
'''
        _compile_and_run(
            self, 'doc02-mm',
            ['src/module_manager.c', 'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_store.c',
             'src/platform_ui_snapshot.c', 'src/platform_ui_events.c', 'src/binding_store.c',
             'src/native_call.c', 'src/services.c', 'src/module.c', 'src/sha256.c', 'src/memory.c'],
            mm_doc02,
        )

        harness = r'''
#include "fenestra_hud.h"
#include "fenestra_startup_service.h"
#include <assert.h>
#include <stdatomic.h>
#include <string.h>

static FxStartupService g_svc;
static int g_write_saw_busy = 0;
static int g_write_saw_nonzero_cmd = 0;
static uint8_t g_slots[2][64];
static uint32_t g_slot_len[2];

static FxResult mock_read(void *c, uint32_t kind, uint8_t *out, uint32_t cap, uint32_t *n) {
    (void)c; (void)cap;
    if (kind != FX_STARTUP_CFG0 && kind != FX_STARTUP_CFG1) return FX_EMPTY;
    int idx = (kind == FX_STARTUP_CFG1) ? 1 : 0;
    if (g_slot_len[idx] == 0u) return FX_EMPTY;
    memcpy(out, g_slots[idx], g_slot_len[idx]);
    *n = g_slot_len[idx];
    return FX_OK;
}
static FxResult mock_create(void *c, uint32_t kind, const uint8_t *in, uint32_t n) {
    (void)c;
    /* START-06: During active journal write I/O, command must stay non-zero and
     * overlapping requests must be rejected with FX_BUSY. */
    if (atomic_load(&g_svc.command) != 0u) g_write_saw_nonzero_cmd = 1;
    if (fx_startup_service_request(&g_svc, FX_START_AUTO_OFF) == FX_BUSY) g_write_saw_busy = 1;
    int idx = (kind == FX_STARTUP_CFG1) ? 1 : 0;
    memcpy(g_slots[idx], in, n);
    g_slot_len[idx] = n;
    return FX_OK;
}
static FxResult mock_remove(void *c, uint32_t kind) {
    (void)c;
    if (kind == FX_STARTUP_CFG0) g_slot_len[0] = 0u;
    if (kind == FX_STARTUP_CFG1) g_slot_len[1] = 0u;
    return FX_OK;
}
static FxResult mock_ok(void *c) { (void)c; return FX_OK; }
static FxResult mock_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }
static uint64_t mock_tok(void *c) { (void)c; return 1u; }

int main(void) {
    /* --- HUD-03: same-revision gesture + concurrent telemetry + stale cleanup --- */
    FxHudDocument doc;
    assert(fx_hud_init(&doc, 720u, 480u) == FX_OK);

    FxHudWidget btn;
    memset(&btn, 0, sizeof(btn));
    btn.id = 1u; btn.kind = FX_HUD_BUTTON; btn.layer = FX_HUD_LAYER_WIDGETS;
    btn.x = 50u; btn.y = 50u; btn.w = 100u; btn.h = 40u;
    btn.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE;
    assert(fx_hud_upsert(&doc, &btn) == FX_OK);

    FxHudWidget meter;
    memset(&meter, 0, sizeof(meter));
    meter.id = 2u; meter.kind = FX_HUD_BAR; meter.layer = FX_HUD_LAYER_METERS;
    meter.x = 10u; meter.y = 10u; meter.w = 20u; meter.h = 100u;
    meter.flags = FX_HUD_FLAG_VISIBLE; meter.value = 10u; meter.max_value = 100u;
    assert(fx_hud_upsert(&doc, &meter) == FX_OK);

    uint32_t frame_rev = doc.revision;
    uint32_t layout_rev = doc.layout_revision;
    FxHudAction act;

    /* TOUCH_DOWN at frame_rev bumps visual revision, NOT layout_revision. */
    FxHudInput down = {FX_HUD_INPUT_TOUCH_DOWN, frame_rev, 80u, 70u, 0};
    assert(fx_hud_handle_input(&doc, &down, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_FOCUS && act.widget_id == 1u);
    assert(doc.pressed_id == 1u && doc.revision == frame_rev + 1u && doc.layout_revision == layout_rev);

    /* 60 Hz telemetry meter update between DOWN and UP bumps visual revision, NOT layout_revision. */
    meter.value = 75u;
    assert(fx_hud_upsert(&doc, &meter) == FX_OK);
    assert(doc.layout_revision == layout_rev && doc.revision == frame_rev + 2u);

    /* TOUCH_UP tagged with the ORIGINAL displayed frame_rev MUST succeed and activate! */
    FxHudInput up = {FX_HUD_INPUT_TOUCH_UP, frame_rev, 80u, 70u, 0};
    assert(fx_hud_handle_input(&doc, &up, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_ACTIVATE && act.widget_id == 1u && doc.pressed_id == 0u);

    /* Layout change mid-gesture -> stale TOUCH_UP returns FX_STALE AND clears pressed_id! */
    uint32_t rev2 = doc.revision;
    FxHudInput down2 = {FX_HUD_INPUT_TOUCH_DOWN, rev2, 80u, 70u, 0};
    assert(fx_hud_handle_input(&doc, &down2, &act) == FX_OK && doc.pressed_id == 1u);
    FxHudWidget extra = meter; extra.id = 3u; extra.x = 400u;
    assert(fx_hud_upsert(&doc, &extra) == FX_OK);
    assert(doc.layout_revision != layout_rev);
    FxHudInput stale_up = {FX_HUD_INPUT_TOUCH_UP, rev2, 80u, 70u, 0};
    assert(fx_hud_handle_input(&doc, &stale_up, &act) == FX_STALE);
    assert(doc.pressed_id == 0u);

    /* TOUCH_CANCEL with stale revision also clears pressed_id. */
    uint32_t rev3 = doc.revision;
    FxHudInput down3 = {FX_HUD_INPUT_TOUCH_DOWN, rev3, 80u, 70u, 0};
    assert(fx_hud_handle_input(&doc, &down3, &act) == FX_OK && doc.pressed_id == 1u);
    FxHudInput cancel = {FX_HUD_INPUT_TOUCH_CANCEL, rev3 + 999u, 0u, 0u, 0};
    assert(fx_hud_handle_input(&doc, &cancel, &act) == FX_STALE);
    assert(doc.pressed_id == 0u);

    /* --- HUD-05: off-viewport & fully occluded widgets excluded from focus & touch --- */
    FxHudWidget offscreen = btn;
    offscreen.id = 10u; offscreen.x = 720u; offscreen.y = 50u;
    assert(fx_hud_upsert(&doc, &offscreen) == FX_OK);
    assert(fx_hud_set_focus(&doc, 10u) == FX_STATE);

    /* Overhanging button at x=700..760: touch at x=720 (outside viewport) must miss! */
    FxHudWidget edge = btn;
    edge.id = 11u; edge.x = 700u; edge.y = 200u; edge.w = 60u; edge.h = 40u;
    assert(fx_hud_upsert(&doc, &edge) == FX_OK);
    FxHudInput out_touch = {FX_HUD_INPUT_TOUCH_DOWN, 0u, 720u, 210u, 0};
    assert(fx_hud_handle_input(&doc, &out_touch, &act) == FX_OK && act.kind == FX_HUD_ACTION_NONE);

    /* Opaque cover completely occluding btn (id=1) clears focus and excludes it from KEY_NEXT. */
    assert(fx_hud_set_focus(&doc, 1u) == FX_OK && doc.focused_id == 1u);
    FxHudWidget modal;
    memset(&modal, 0, sizeof(modal));
    modal.id = 20u; modal.kind = FX_HUD_RECT; modal.layer = FX_HUD_LAYER_ALERT;
    modal.x = 40u; modal.y = 40u; modal.w = 120u; modal.h = 60u;
    modal.flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED;
    assert(fx_hud_upsert(&doc, &modal) == FX_OK);
    assert(doc.focused_id == 0u);
    assert(fx_hud_set_focus(&doc, 1u) == FX_STATE);
    FxHudInput next_key = {FX_HUD_INPUT_KEY_NEXT, 0u, 0u, 0u, 0};
    assert(fx_hud_handle_input(&doc, &next_key, &act) == FX_OK);
    assert(act.kind == FX_HUD_ACTION_FOCUS && act.widget_id == 11u);

    /* --- START-06: command stays busy across journal write I/O --- */
    FxStartupBackend be = {0, mock_ok, mock_ok, mock_stop, mock_tok};
    fx_startup_service_init(&g_svc, 0x12345678u, be);
    g_svc.io.read = mock_read;
    g_svc.io.create = mock_create;
    g_svc.io.remove = mock_remove;
    fx_startup_service_tick(&g_svc);
    assert(atomic_load(&g_svc.phase) == FX_STARTUP_READY);
    assert(fx_startup_service_request(&g_svc, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&g_svc);
    assert(g_write_saw_nonzero_cmd == 1);
    assert(g_write_saw_busy == 1);
    assert(atomic_load(&g_svc.command) == 0u);
    assert((atomic_load(&g_svc.desired) & FX_STARTUP_AUTO) != 0u);
    assert(fx_startup_service_request(&g_svc, FX_START_AUTO_OFF) == FX_OK);
    return 0;
}
'''
        _compile_and_run(self, 'r10-hud-start',
                         ['src/hud.c', 'src/startup_service.c', 'src/startup_files.c', 'src/startup.c', 'src/memory.c', 'src/sha256.c'],
                         harness)

    def test_r10_safe_format_fs15_fs16_and_abi04(self):
        """R10-T10/T14/T15: Safe Format root attr snapshot & unknown-attr non-destructive guard (FS-15),
        bounded inner dir_next scan with zero FCB leak (FS-16), and 64-bit lossless optional_capabilities
        across CLI/header/module/FxDiscoveredModule (ABI-04)."""
        import module_header
        import pack_module

        fw = bytes.fromhex(platform_profiles.PROFILES['zr-c110']['module_identity'])
        code = bytes.fromhex('c0035fd6') * 4
        opt64 = (1 << 63) | (1 << 32) | (1 << 16)
        pkg = pack_module._emit_package(
            [(0, code, len(code), 5, 16)], [], 0, fw, 0x10000,
            entry_abi=1, explicit_stacks=False, optional_capabilities=opt64,
        )
        info = module_header.validate_package(pkg, fw)
        self.assertEqual(info['optional'], opt64)

        # Required bit 32 must still be rejected by host validator and C parser.
        bad_req = bytearray(pkg)
        struct.pack_into('<Q', bad_req, 108, 1 << 32)
        with self.assertRaises(ValueError):
            module_header.validate_package(bytes(bad_req), fw)

        fw_bytes = ','.join(str(b) for b in fw)
        pkg_bytes = ','.join(str(b) for b in pkg)
        harness = f'''
#include "fenestra_safe_format.h"
#include "fenestra_services.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

/* --- Safe Format FS-15 & FS-16 mock --- */
static int g_parent_openable = 1;
static int g_endless_vol = 0;
static int g_open_fds = 0;
static int g_setattr_calls = 0;
static uint32_t g_last_setattr_val = 0xdeadbeefu;
static uint8_t g_clip_attr = 0x13u; /* DIR | READ_ONLY | HIDDEN */
static int g_root_cursor = 0;

static int sf_enabled(void) {{ return 1; }}
static void *sf_alloc(uint32_t n, uint32_t f) {{ (void)f; return malloc(n); }}
static void sf_free(void *p) {{ free(p); }}
static uint32_t sf_dopen(const char *p, int32_t *fd) {{
    if (!strcmp(p, "A:\\\\")) {{
        if (!g_parent_openable) return FX_SAFE_FORMAT_MISSING;
        g_root_cursor = 0; ++g_open_fds; *fd = 1; return 0u;
    }}
    if (!strcmp(p, "A:\\\\FENESTRA")) {{ ++g_open_fds; *fd = 2; return 0u; }}
    if (!strcmp(p, "A:\\\\CLIPDATA")) {{ ++g_open_fds; *fd = 3; return 0u; }}
    if (!strcmp(p, "A:\\\\DCIM")) return FX_SAFE_FORMAT_MISSING;
    return FX_SAFE_FORMAT_MISSING;
}}
static uint32_t sf_dnext(int32_t fd, void *entry) {{
    uint8_t *raw = (uint8_t *)entry;
    memset(raw, 0, 0x220u);
    if (fd == 1) {{
        if (g_root_cursor++ == 0) {{
            memcpy(raw, "CLIPDATA", 9u);
            raw[0x20e] = g_clip_attr;
            return 0u;
        }}
        return FX_SAFE_FORMAT_DIR_END;
    }}
    if (fd == 3 && g_endless_vol) {{
        raw[0x20e] = 0x08u; /* endless volume label */
        return 0u;
    }}
    return FX_SAFE_FORMAT_DIR_END;
}}
static uint32_t sf_dclose(int32_t fd) {{ (void)fd; --g_open_fds; return 0u; }}
static uint32_t sf_unlink(const char *p) {{ (void)p; return 0u; }}
static uint32_t sf_rmdir(const char *p) {{ (void)p; return FX_SAFE_FORMAT_ERROR; }}
static uint32_t sf_mkdir(const char *p) {{ (void)p; return 0u; }}
static uint32_t sf_setattr(const char *p, uint32_t a) {{
    (void)p; ++g_setattr_calls; g_last_setattr_val = a; return 0u;
}}

/* --- ABI-04 discovery mock --- */
static const uint8_t g_fw[32] = {{{fw_bytes}}};
static const uint8_t g_pkg[] = {{{pkg_bytes}}};
static int g_dir_i = 0;
static FxResult d_open(void *c) {{ (void)c; g_dir_i = 0; return FX_OK; }}
static FxResult d_next(void *c, FxModuleDirectoryEntry *out) {{
    (void)c;
    if (g_dir_i++ > 0) return FX_EMPTY;
    memset(out, 0, sizeof(*out));
    memcpy(out->name, "opt64.wlm", 10u);
    out->bytes = sizeof(g_pkg);
    return FX_OK;
}}
static FxResult d_close(void *c) {{ (void)c; return FX_OK; }}
static FxResult d_read(void *c, const char *n, uint8_t *buf, uint32_t cap, uint32_t *got) {{
    (void)c; (void)n;
    if (cap < sizeof(g_pkg)) return FX_BOUNDS;
    memcpy(buf, g_pkg, sizeof(g_pkg));
    *got = (uint32_t)sizeof(g_pkg);
    return FX_OK;
}}
static void *ix_alloc(void *c, uint32_t n) {{ (void)c; return malloc(n); }}
static void ix_free(void *c, void *p) {{ (void)c; free(p); }}

int main(void) {{
    static const char *const dirs[] = {{"A:\\\\CLIPDATA"}};
    FxSafeFormatIO io = {{sf_enabled, sf_alloc, sf_free, sf_dopen, sf_dnext, sf_dclose,
                         sf_unlink, sf_rmdir, sf_mkdir, sf_setattr, dirs, 1u, 'A'}};
    uint32_t st = 0u;

    /* FS-15a: Root attr captured from parent A:\\ -> stripped before rmdir, RESTORED (0x03) on failure! */
    g_parent_openable = 1; g_endless_vol = 0; g_open_fds = 0; g_setattr_calls = 0;
    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);
    assert(g_open_fds == 0);
    assert(g_setattr_calls == 2 && g_last_setattr_val == 0x03u);

    /* FS-15b: Parent A:\\ not openable (attr unknown) -> NEVER calls destructive setattr! */
    g_parent_openable = 0; g_endless_vol = 0; g_open_fds = 0; g_setattr_calls = 0;
    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);
    assert(g_open_fds == 0);
    assert(g_setattr_calls == 0);

    /* FS-16: Endless volume-label entries hit FX_SAFE_FORMAT_SCAN_LIMIT, return error, close fd! */
    g_parent_openable = 1; g_endless_vol = 1; g_open_fds = 0; g_setattr_calls = 0;
    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);
    assert(g_open_fds == 0);

    /* ABI-04: FxDiscoveredModule.optional preserves full 64-bit optional_capabilities losslessly! */
    FxModuleDirectory mdir = {{0, d_open, d_next, d_close, d_read}};
    FxModuleInventory inv = {{0}};
    FxIndexMemory mem = {{0, ix_alloc, ix_free}};
    uint8_t scratch[4096];
    assert(fx_modules_discover(&mdir, g_fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);
    assert(inv.count == 1u);
    assert(inv.entries[0].optional == UINT64_C(0x8000000100010000));
    fx_modules_destroy(&inv);
    return 0;
}}
'''
        _compile_and_run(
            self, 'r10-fs-abi',
            ['src/card_safe_format.c', 'src/module.c', 'src/services.c',
             'src/memory.c', 'src/sha256.c'],
            harness,
        )

    def test_r10_manifest_build13_and_linux01(self):
        """R10-T17/T18/T19/T21/T22 + DOC-03: MAN-02 duplicate service providers, MAN-03 optional
        cycle tolerance vs required cycle refusal, MAN-04 schema/identity validation parity,
        BUILD-13 staged no-replace fallback without partial visibility, LINUX-01 exit codes, DOC-03."""
        import module_manifest

        # MAN-02: duplicate global service provider diagnosed as error.
        p1 = module_manifest.build_manifest(package_id='svc_a', feature_id='feat.a', target='zr-c110',
                                            provides_services=['camera.raw'])
        p2 = module_manifest.build_manifest(package_id='svc_b', feature_id='feat.b', target='zr-c110',
                                            provides_services=['camera.raw'])
        res_dup = module_manifest.resolve_card_set([p1, p2], 'zr-c110')
        self.assertFalse(res_dup['passed'])
        self.assertTrue(any(e['code'] == 'DUPLICATE_SERVICE_PROVIDER' and e['service'] == 'camera.raw'
                            for e in res_dup['errors']))

        # MAN-03a: optional-only cycle does NOT fail deployment, emits warning & valid order.
        oa = module_manifest.build_manifest(package_id='opt_a', feature_id='feat.oa', target='zr-c110',
                                            requires=[{'feature_id': 'feat.ob', 'optional': True}])
        ob = module_manifest.build_manifest(package_id='opt_b', feature_id='feat.ob', target='zr-c110',
                                            requires=[{'feature_id': 'feat.oa', 'optional': True}])
        res_opt_cyc = module_manifest.resolve_card_set([oa, ob], 'zr-c110')
        self.assertTrue(res_opt_cyc['passed'], res_opt_cyc)
        self.assertEqual(sorted(res_opt_cyc['load_order']), ['opt_a', 'opt_b'])
        self.assertTrue(any(w['code'] == 'OPTIONAL_DEPENDENCY_CYCLE_IGNORED' for w in res_opt_cyc['warnings']))

        # MAN-03b: mixed required (a -> b) + optional back-edge (b -> opt a) orders b before a.
        ma = module_manifest.build_manifest(package_id='mix_a', feature_id='feat.ma', target='zr-c110',
                                            requires=[{'feature_id': 'feat.mb', 'optional': False}])
        mb = module_manifest.build_manifest(package_id='mix_b', feature_id='feat.mb', target='zr-c110',
                                            requires=[{'feature_id': 'feat.ma', 'optional': True}])
        res_mix = module_manifest.resolve_card_set([ma, mb], 'zr-c110')
        self.assertTrue(res_mix['passed'], res_mix)
        self.assertEqual(res_mix['load_order'], ['mix_b', 'mix_a'])
        self.assertTrue(any(w['code'] == 'OPTIONAL_DEPENDENCY_CYCLE_IGNORED' for w in res_mix['warnings']))

        # MAN-03c: true required cycle still fails with DEPENDENCY_CYCLE.
        ra = module_manifest.build_manifest(package_id='req_a', feature_id='feat.ra', target='zr-c110',
                                            requires=[{'feature_id': 'feat.rb', 'optional': False}])
        rb = module_manifest.build_manifest(package_id='req_b', feature_id='feat.rb', target='zr-c110',
                                            requires=[{'feature_id': 'feat.ra', 'optional': False}])
        res_rcyc = module_manifest.resolve_card_set([ra, rb], 'zr-c110')
        self.assertFalse(res_rcyc['passed'])
        self.assertTrue(any(e['code'] == 'DEPENDENCY_CYCLE' for e in res_rcyc['errors']))

        # MAN-04: malformed schema/identity/interval/selector/bool inputs rejected.
        bad_cases = [
            dict(package_id='con', feature_id='feat.x'),
            dict(package_id='ok1', feature_id='feat.x', sha256='not-a-hex-digest'),
            dict(package_id='ok1', feature_id='feat.x', byte_size=-1),
            dict(package_id='ok1', feature_id='feat.x', byte_size=True),
            dict(package_id='ok1', feature_id='feat.x', file_name='../evil.wlm'),
            dict(package_id='ok1', feature_id='feat.x', sdk_min='2.0.0', sdk_max='1.0.0'),
            dict(package_id='ok1', feature_id='feat.x', sdk_min='1.0.0', sdk_max='1.0.0'),
            dict(package_id='ok1', feature_id='feat.x',
                 requires=[{'feature_id': 'feat.a', 'service': 'cam.s'}]),
            dict(package_id='ok1', feature_id='feat.x',
                 requires=[{'feature_id': 'feat.a', 'optional': 'false'}]),
            dict(package_id='ok1', feature_id='feat.x',
                 requires=[{'feature_id': 'feat.a', 'min_version': '2.0.0', 'max_version': '2.0.0'}]),
            dict(package_id='ok1', feature_id='feat.x', required_capabilities=(1 << 32)),
            dict(package_id='ok1', feature_id='feat.x', target='zr-c110',
                 nor_overlays=[{'path': '../escape.nor'}]),
        ]
        for kwargs in bad_cases:
            with self.assertRaises(ValueError, msg=f'should reject {kwargs}'):
                module_manifest.build_manifest(**kwargs)
        with self.assertRaises(ValueError):
            module_manifest.parse_requirement_spec('feat.a>=2.0.0,<1.0.0')

        # BUILD-13: FAT32/exFAT fallback publishes via staged no-replace rename (never os.open(dest) streaming).
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'staged.bin'
            real_open = os.open

            def guarded_open(p, *args, **kwargs):
                if Path(p) == dest:
                    raise AssertionError('must not stream directly into dest')
                return real_open(p, *args, **kwargs)

            with patch('os.link', side_effect=OSError('hardlink unsupported')), \
                 patch('os.open', side_effect=guarded_open):
                file_io.atomic_new(dest, b'fenestra-atomic-fat')
            self.assertEqual(dest.read_bytes(), b'fenestra-atomic-fat')
            with patch('os.link', side_effect=OSError('hardlink unsupported')):
                with self.assertRaises(FileExistsError):
                    file_io.atomic_new(dest, b'must-not-overwrite')
            self.assertEqual(dest.read_bytes(), b'fenestra-atomic-fat')

        # LINUX-01 & DOC-03: verify explicit exit codes 2 & 3 by compiling & executing linux/fenestra_file_overlay.c, plus docs.
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(prefix='pre-v10-linux01-', dir=default_tmp_root()) as ltd:
            ld = Path(ltd)
            ov_probe = ld / 'linux01_ov.c'
            ov_probe.write_text(
                '#define main fx_ov_main_real\n'
                '#include "fenestra_file_overlay.c"\n'
                '#undef main\n'
                '#include <assert.h>\n'
                'int main(void) {\n'
                '    OverlayState s2 = {.source=-1,.target=-1,.root=-1,.directory=-1,.payload=-1,.detached=1,.published=0};\n'
                '    assert(finalize_overlay(&s2, "fail_after_detach", 1) == 2);\n'
                '    OverlayState s3 = {.source=-1,.target=-1,.root=-1,.directory=-1,.payload=-1,.published=1,.directory_mounted=1};\n'
                '    strcpy(s3.directory_path, "/nonexistent_fx_ov_cleanup");\n'
                '    assert(finalize_overlay(&s3, "cleanup_fail", 0) == 3);\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8', newline='\n',
            )
            ov_exe = to_runner_path(ld / 'linux01_ov')
            cb = run_cmd(
                ['gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                 '-I', to_runner_path(ROOT / 'include'), '-I', to_runner_path(ROOT / 'linux'),
                 to_runner_path(ov_probe), to_runner_path(ROOT / 'linux/overlay_recipe.c'),
                 to_runner_path(ROOT / 'src/overlay_ranges.c'), to_runner_path(ROOT / 'src/sha256.c'),
                 to_runner_path(ROOT / 'src/memory.c'), '-o', ov_exe],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(cb.returncode, 0, cb.stdout + cb.stderr)
            rb = run_cmd([ov_exe], capture_output=True, text=True, timeout=30)
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            self.assertIn('previous overlay was detached before failure', rb.stderr)
            self.assertIn('replacement is active, but staging cleanup failed', rb.stderr)
        compat_doc = (ROOT / 'docs/compatibility.md').read_text(encoding='utf-8')
        self.assertIn('128..256 B', compat_doc)
        self.assertIn('FX_MODULE_HEADER_FLAG_LIFECYCLE', compat_doc)
        self.assertNotIn('extra_header_bytes', compat_doc)


if __name__ == '__main__':
    unittest.main()
