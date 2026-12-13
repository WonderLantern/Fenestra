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
sys.path.insert(0, str(ROOT / 'host'))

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
    raise unittest.SkipTest('no host C compiler on PATH')


def _compile_and_run(test_case: unittest.TestCase, name: str, sources: list[str], harness: str,
                     *, extra_flags: list[str] | None = None) -> None:
    cc = _compiler()
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f'pre-v10-{name}-', dir=build) as tmp:
        folder = Path(tmp)
        c_path = folder / f'{name}.c'
        exe = folder / (f'{name}.exe' if os.name == 'nt' else name)
        c_path.write_text(harness, encoding='ascii')
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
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
_Static_assert(sizeof(FxFrameSlot) == 128u, "FxFrameSlot 2-cache-line layout");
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
static FxResult b_stop(void *c) { (void)c; return FX_OK; }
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
    get_rtos, get_ptp, d_cmd, d_fmt, d_create, d_resume, d_delay, 0, 0, 0, 0, 0
};

int main(void) {
    /* 1. Startup service: after 100 failed boot inspects, a late mid-session inspect
     * must NOT activate modules (P1-23). */
    FxStartupService svc;
    fx_startup_service_init(&svc, 0x00090532u,
        (FxStartupBackend){ NULL, b_activate, b_health, b_stop, b_token });
    svc.io = (FxStartupIO){ NULL, io_read, io_create, io_remove };
    svc.journal.desired = FX_STARTUP_DEMO | FX_STARTUP_AUTO;
    g_io_read_err = FX_IO;
    for (uint32_t i = 0u; i < 105u; ++i)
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
    atomic_store(&svc.cleanup_window, 1u);
    atomic_store(&svc.shutdown, 1u);
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.shutdown_done) == 1u);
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
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED && atomic_load(&g_rtos.closed) == 1u);
    return 0;
}
"""
        _compile_and_run(
            self,
            'startup_rtos',
            ['src/startup.c', 'src/startup_service.c', 'src/native_rtos.c', 'src/ptp.c', 'src/memory.c'],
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

        import c110_capture_trampolines as cap_tramp
        bad_block = struct.pack('<4I', 0xd503201f, 0x36000100, 0xd503201f, 0xd503201f)
        bad_sha = file_io.sha(bad_block)
        fake_img = bytearray(0x1000)
        fake_img[0x100:0x110] = bad_block
        with patch.object(cap_tramp, 'ORIGINAL_SHA', file_io.sha(fake_img)), \
             patch.object(cap_tramp, 'HOOKS', {'tbz_test': (cap_tramp.BASE + 0x100, bad_sha)}):
            with self.assertRaisesRegex(ValueError, 'unhandled PC-relative'):
                cap_tramp.emit(bytes(fake_img))

        self.assertTrue(len(export_sdk.PUBLIC_SDK_HEADERS) > 0)
        for h in export_sdk.PUBLIC_SDK_HEADERS:
            name = Path(h).name
            self.assertFalse(name.startswith('fenestra_c110_'), f'camera-private header leaked: {h}')
            self.assertNotIn('core_port', name)
            self.assertNotIn('card_boot', name)


if __name__ == '__main__':
    unittest.main()
