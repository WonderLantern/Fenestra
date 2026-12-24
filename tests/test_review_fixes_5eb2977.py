"""Targeted regression tests for the 5eb2977 full-audit fixes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import ptp_linux  # noqa: E402
import ptp_observe  # noqa: E402
import ptp_wpd  # noqa: E402
from _native_runner import default_tmp_root, ensure_tsan_ready, require_sanitizers, run_cmd, to_runner_path, tsan_exec_prefix
from platform_profiles import PROFILES  # noqa: E402

TMP_ROOT = default_tmp_root()


def _find_cc() -> str | None:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    return None


def _compile_run(d: Path, name: str, sources: list[Path], code: str, extra_flags: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    cc = _find_cc()
    if not cc:
        if require_sanitizers():
            raise AssertionError('host C compiler required (FENESTRA_REQUIRE_SANITIZERS=1)')
        raise unittest.SkipTest('host C compiler unavailable')
    src = d / f'{name}.c'
    exe = d / (f'{name}.exe' if os.name == 'nt' else name)
    src.write_text(code, encoding='utf-8', newline='\n')
    cmd = [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'include'),
           *(extra_flags or []), str(src), *map(str, sources), '-o', str(exe)]
    subprocess.run(cmd, check=True, timeout=60)
    return subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30)


class ReviewFixes5eb2977Tests(unittest.TestCase):
    def test_api_reference_table_and_oz_list_parity(self) -> None:
        lines = (ROOT / 'docs/api-reference.md').read_text(encoding='utf-8').splitlines()
        hdr_idx = next(i for i, ln in enumerate(lines) if ln.startswith('| Name | ZR C1.10 | Z9 C5.32 | Z6III C2.01 |'))
        doc_rows: dict[str, list[str]] = {}
        for ln in lines[hdr_idx + 2:]:
            if not ln.startswith('|'):
                break
            cols = [c.strip() for c in ln.strip().strip('|').split('|')]
            self.assertEqual(len(cols), 4, f'malformed api-reference row: {ln}')
            self.assertTrue(cols[0].startswith('`') and cols[0].endswith('`'), cols[0])
            doc_rows[cols[0][1:-1]] = cols[1:]
        all_names = sorted(set().union(*(PROFILES[t]['functions'] for t in ('zr-c110', 'z9-c532', 'z63-c201'))))
        self.assertEqual(sorted(doc_rows), all_names)
        for name in all_names:
            want = ['Available' if name in PROFILES[t]['functions'] else 'Not registered' for t in ('zr-c110', 'z9-c532', 'z63-c201')]
            self.assertEqual(doc_rows[name], want, name)
        # Verify every cold-path -Oz file listed in platform_profiles.py exists.
        import platform_profiles
        import inspect
        src = inspect.getsource(platform_profiles)
        import re
        m = re.search(r'cold\s*=\s*\((.*?)\)', src, re.S)
        self.assertIsNotNone(m)
        cold_files = re.findall(r"'([^']+)'", m.group(1))
        self.assertGreater(len(cold_files), 20)
        for rel in cold_files:
            self.assertTrue((ROOT / rel).is_file(), f'missing -Oz cold file: {rel}')

    def test_host_wpd_observe_linux_and_pack_module(self) -> None:
        # WPD serial exact segment match: must reject VID/PID or substring collisions.
        matches = [
            r'\\?\usb#vid_04b0&pid_0452#123456#{6ac27878-a6fa-4155-ba85-f98f491d4f33}',
            r'\\?\usb#vid_04b0&pid_0452#9123456#{6ac27878-a6fa-4155-ba85-f98f491d4f33}',
        ]
        self.assertEqual(ptp_wpd.WpdPtp.select_match(matches, serial='123456'), matches[0])
        with self.assertRaises(RuntimeError):
            ptp_wpd.WpdPtp.select_match(matches, serial='04b0')
        with self.assertRaises(RuntimeError):
            ptp_wpd.WpdPtp.select_match(matches, serial='12345')

        # ptp_observe: non-ZR parameterized caps (bit 1 clear) must not fabricate ZR SHA/DDR range.
        import struct
        desc = bytearray(224)
        struct.pack_into('<4sII', desc, 0, b'FXOV', 1, 224)
        struct.pack_into('<9I', desc, 12, 1, 1024, 524288, 300000, 10, 256, 128, 1, 512)
        struct.pack_into('<2Q', desc, 48, 1, 1)
        desc[64:96] = b'\x11' * 32
        desc[96:128] = b'\x22' * 32
        desc[128:160] = b'\x33' * 32
        struct.pack_into('<2I', desc, 160, 1, 1)
        fake_client = mock.Mock()
        fake_client.query.return_value = bytes(desc)
        info = ptp_observe.Observation(fake_client).describe()
        self.assertEqual(info['base_sha256'], '11' * 32)
        self.assertIsNone(info['normal_ram_physical_range'])
        self.assertIsNone(info['video_pool_identity_range'])

        # ptp_linux: exchange() respects v2 1020B limit; stage=4 errors MUST propagate (no fallback to stage=0).
        cli = mock.Mock(payload_limit=4096, pending=None)
        bridge = ptp_linux.LinuxBridge(cli)
        bridge._version = 2
        with self.assertRaises(ValueError):
            bridge.exchange(b'x' * 1021)
        fake_elf = b'\x7fELF\x02\x01' + b'\x00' * 12 + struct.pack('<H', 183) + b'\x00' * 4096
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fenestra-5eb-lin-', dir=TMP_ROOT) as td:
            ep = Path(td) / 'agent'
            ep.write_bytes(fake_elf)
            for exc_cls in (TimeoutError, RuntimeError, ptp_linux.BackendError, ValueError):
                bridge2 = ptp_linux.LinuxBridge(mock.Mock(payload_limit=1024, pending=None))
                status_ok = dict(version=3, hooked=1, ready=0, address=0x80000000, nonce=bridge2.nonce,
                                 running=0, completions=0, dropped=0, sequence=0)
                with mock.patch.object(bridge2, 'status', return_value=status_ok), \
                     mock.patch.object(bridge2, 'call', side_effect=[b'', b'x' * 12, b'', b'x' * 16]), \
                     mock.patch.object(bridge2, 'command', side_effect=exc_cls('stage4 fail')) as cmd_mock:
                    with self.assertRaises(exc_cls):
                        bridge2.bootstrap(ep)
                    self.assertEqual(cmd_mock.call_count, 1)

        # file_io._is_link_or_junction fails closed on OSError.
        import file_io
        with mock.patch.object(file_io.os.path, 'islink', side_effect=OSError('denied')):
            self.assertTrue(file_io._is_link_or_junction('dummy'))

        # Reserved names with spaces before dot must be rejected across Python validators.
        import nor_file
        import module_manifest
        for bad_nor in ('CON .nor', 'con .nor', 'com1 .txt.nor'):
            with self.assertRaises(ValueError, msg=bad_nor):
                nor_file.validate_nor_relpath(bad_nor)
            with self.assertRaises(ValueError, msg=bad_nor):
                module_manifest._check_safe_rel_path(bad_nor, 'nor')

        # pack_module: main() must not invoke target_c110.load_profile() for --portable or non-ZR targets.
        import pack_module
        import target_c110
        for extra_argv in (['--target', 'z63-c201'], ['--portable', '--entry-abi', 'services']):
            with mock.patch.object(target_c110, 'load_profile', side_effect=AssertionError('unexpected load_profile')), \
                 mock.patch.object(pack_module, 'pack', return_value=b'\x00' * 64):
                with tempfile.TemporaryDirectory(prefix='fenestra-5eb-pm-', dir=TMP_ROOT) as td:
                    in_elf = Path(td) / 'in.elf'
                    out_wlm = Path(td) / 'out.wlm'
                    in_elf.write_bytes(b'\x7fELF')
                    with mock.patch.object(sys, 'argv', ['pack_module.py', str(in_elf), str(out_wlm), *extra_argv]):
                        pack_module.main()
                    self.assertTrue(out_wlm.is_file())

    def test_source_contracts_uaf_cancel_and_ptp_caps(self) -> None:
        zr_srv = (ROOT / 'src/platform/zr_c110/services.c').read_text(encoding='utf-8')
        self.assertLess(zr_srv.index('fx_platform_bind_module('), zr_srv.index('fx_ui_dispatch_register('))
        self.assertIn('if(p->nor_auto_cookie) (void)fx_platform_stop(p,0);', zr_srv)
        zr_st = (ROOT / 'src/platform/zr_c110/startup.c').read_text(encoding='utf-8')
        self.assertIn('if(!modules_stopped)', zr_st)
        self.assertNotIn('if(ep_changed)modules_stopped=0;', zr_st)
        common_loader = (ROOT / 'src/platform/common/port_loader.c').read_text(encoding='utf-8')
        self.assertIn('fx_observation_cancel(obs, FX_OBS_LOCAL_REVOKE)', common_loader)
        self.assertIn('fx_observation_quiesced(obs)', common_loader)
        for port in ('z9_c532', 'z63_c201'):
            hal_src = (ROOT / f'src/platform/{port}/hal_profile.c').read_text(encoding='utf-8')
            caps_idx = hal_src.index('_PTP_CAPS')
            caps_blk = hal_src[caps_idx:caps_idx + 240]
            self.assertNotIn('FX_PTP_OBSERVATION', caps_blk)
        nor_src = (ROOT / 'src/nor_redirect.c').read_text(encoding='utf-8')
        self.assertIn('xlate_contiguous(p, channel, 1u, tmp_pa, bytes)', nor_src)
        self.assertIn('xlate_contiguous(p, channel, 1u, dst, bytes)', nor_src)
        self.assertIn('xlate_contiguous(p, channel, 0u, src, bytes)', nor_src)
        self.assertIn('target_matched = 0;', nor_src)
        boot_src = (ROOT / 'src/card_boot_native.c').read_text(encoding='utf-8')
        self.assertIn('if(src_data)return FX_BUSY;', boot_src)
        lin_src = (ROOT / 'src/native_linux.c').read_text(encoding='utf-8')
        self.assertIn('uint32_t len=copy_rx_text(text,rx_buf);', lin_src)
        self.assertIn('read_invalidate((uint8_t *)cur,step);', lin_src)
        self.assertIn('if(range_non_cacheable((uintptr_t)p,n))', lin_src)
        self.assertIn('if(!agent_quiesced(s))', lin_src)
        zr_st = (ROOT / 'src/platform/zr_c110/startup.c').read_text(encoding='utf-8')
        self.assertIn('fx_c110_ptp_quiesced()', zr_st)

    def test_rtos_no_pulse_vprintf_create_fail_and_bin_alloc(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxRtos g_rtos;
static FxPtp g_ptp;
static int32_t g_create_rc = -5;
static int32_t g_resume_rc = 0;
static uint32_t g_create_calls = 0u;
static uint32_t g_fmt_calls = 0u;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *a, char *b) { (void)a; (void)b; }
static int32_t fmt_stub(char *out, uint64_t cap, const char *fmt, const void *ap) {
    (void)ap; ++g_fmt_calls;
    if (cap > 2u) { out[0] = fmt[0]; out[1] = 0; }
    return 1;
}
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; ++g_create_calls; return g_create_rc; }
static int32_t resume_stub(int32_t id) { (void)id; return g_resume_rc; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }
static void *alloc_stub(uint32_t n, uint32_t a) { (void)n; (void)a; return NULL; }
static void rel_stub(void *p) { (void)p; }
static int32_t attr_stub(uint64_t a, uint32_t *o) { (void)a; (void)o; return 0; }
static int32_t prot_stub(uint64_t a, uint64_t b, uint32_t c) { (void)a; (void)b; (void)c; return 0; }
static void inv_stub(void) {}
const FxNativeRtosProfile fx_native_rtos_profile = {
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub,
    alloc_stub, rel_stub, attr_stub, prot_stub, inv_stub
};
int main(void) {
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    /* worker_step in IDLE, DONE, REVOKED+rejected MUST NOT pulse worker_busy or drop quiesced. */
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.worker_busy) == 0u && fx_rtos_quiesced() == 1);
    atomic_store(&g_rtos.phase, FX_RTOS_DONE);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.worker_busy) == 0u && fx_rtos_quiesced() == 1);
    atomic_store(&g_rtos.phase, FX_RTOS_REVOKED);
    atomic_store(&g_rtos.rejected, 1u);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.worker_busy) == 0u && fx_rtos_quiesced() == 1);

    /* vprintf rejects negative task ID and masks transient tag bits (0x100/0x200). */
    g_rtos.task = -5;
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    assert(fx_rtos_vprintf("x", NULL, (uintptr_t)g_rtos.stack) == 0u && g_fmt_calls == 0u);
    g_rtos.task = 7;
    atomic_store(&g_rtos.phase, FX_RTOS_REVOKED | 0x200u);
    assert(fx_rtos_vprintf("x", NULL, (uintptr_t)g_rtos.stack) == 1u && g_fmt_calls == 1u);

    /* revoke() during RTOS_PHASE_STARTING (worker_busy==0) settles as rejected=1, closed=0, quiesced=1. */
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.rejected, 0u);
    atomic_store(&g_rtos.worker_busy, 0u);
    atomic_store(&g_rtos.phase, FX_RTOS_QUEUED | 0x200u);
    fx_rtos_revoke();
    assert((atomic_load(&g_rtos.phase) & 0xffu) == FX_RTOS_REVOKED &&
           atomic_load(&g_rtos.rejected) == 1u &&
           atomic_load(&g_rtos.closed) == 0u &&
           fx_rtos_quiesced() == 1);
    /* Positive control: revoke() during FX_RTOS_RUNNING sets closed=1, rejected=0, quiesced=0. */
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.rejected, 0u);
    atomic_store(&g_rtos.worker_busy, 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    fx_rtos_revoke();
    assert((atomic_load(&g_rtos.phase) & 0xffu) == FX_RTOS_REVOKED &&
           atomic_load(&g_rtos.closed) == 1u &&
           atomic_load(&g_rtos.rejected) == 0u &&
           fx_rtos_quiesced() == 0);
    atomic_store(&g_rtos.worker_busy, 0u);

    /* BIN_ALLOC rejects QUEUED, RUNNING, and RTOS_TAG_BIN (0x400). */
    uint8_t ba[12], out[64];
    fx_ptp_put32(ba, 9u); fx_ptp_put32(ba + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(ba + 8, 4096u);
    uint32_t n = 64u;
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.phase, FX_RTOS_QUEUED);
    assert(fx_rtos_request(ba, 12u, out, &n) == FX_PTP_BUSY);
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    assert(fx_rtos_request(ba, 12u, out, &n) == FX_PTP_BUSY);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE | 0x400u);
    assert(fx_rtos_request(ba, 12u, out, &n) == FX_PTP_BUSY);

    /* op=7 CAS refuses REVOKED. */
    uint8_t ack[8];
    g_rtos.job = 1u;
    fx_ptp_put32(ack, 7u); fx_ptp_put32(ack + 4, 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_REVOKED);
    assert(fx_rtos_request(ack, 8u, out, &n) == FX_PTP_BUSY);

    /* create() returning negative must clear s->task to 0 and stay quiesced (closed==0). */
    g_rtos.task = 0;
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);
    uint8_t run[16];
    fx_ptp_put32(run, 5u); fx_ptp_put32(run + 4, 0u); fx_ptp_put32(run + 8, 100u);
    run[12] = 'a';
    assert(fx_rtos_request(run, 13u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_rtos.task == 0 && atomic_load(&g_rtos.closed) == 0u && fx_rtos_quiesced() == 1);

    /* op=8 rejects transient phase tags with FX_PTP_BUSY. */
    g_rtos.job = 9u;
    uint8_t cancel[8];
    fx_ptp_put32(cancel, 8u); fx_ptp_put32(cancel + 4, 9u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE | 0x400u);
    assert(fx_rtos_request(cancel, 8u, out, &n) == FX_PTP_BUSY);

    /* resume() failing preserves negative task handle, stays quiesced, and blocks s->stack reuse. */
    g_create_rc = 42;
    g_resume_rc = -9;
    g_create_calls = 0u;
    g_rtos.task = 0;
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.rejected, 0u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);
    assert(fx_rtos_request(run, 13u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_rtos.task == -42 && g_create_calls == 1u);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_IDLE && atomic_load(&g_rtos.rejected) == 0u);
    assert(fx_rtos_quiesced() == 1);
    assert(fx_rtos_vprintf("x", NULL, (uintptr_t)g_rtos.stack) == 0u);
    /* Without op=10 recovery, op=5 returns FX_PTP_UNSUPPORTED (not BUSY) and op=9 BIN_FREE stays usable. */
    assert(fx_rtos_request(run, 13u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_create_calls == 1u && g_rtos.task == -42 && fx_rtos_quiesced() == 1);
    uint8_t bf[12];
    fx_ptp_put32(bf, 9u); fx_ptp_put32(bf + 4, FX_RTOS_BIN_FREE); fx_ptp_put32(bf + 8, 0u);
    assert(fx_rtos_request(bf, 12u, out, &n) != FX_PTP_BUSY);
    puts("RTOS_5EB_OK");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-5eb-rtos-', dir=TMP_ROOT) as td:
            r = _compile_run(Path(td), 'rtos5eb',
                             [ROOT / 'src/native_rtos.c', ROOT / 'src/ptp.c', ROOT / 'src/memory.c'], harness)
            self.assertIn('RTOS_5EB_OK', r.stdout)

    def test_hud_utf8_mmu_geo_and_linux_sub1_busy(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_hud.h"
#include "fenestra_native_mmu.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_platform.h"
#include "fenestra_native_linux.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "fenestra_native_ui.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxLinuxBridge g_lin;
static FxPtp g_ptp;
static FxLinuxBridge *get_lin(void) { return &g_lin; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static uint32_t orig_rx(uint32_t op, const uint8_t *p) { (void)op; (void)p; return 0u; }
static uint8_t g_stage_pool[65536];
static uint32_t g_stage_allocs = 0u, g_stage_releases = 0u;
static uint8_t *alloc_s(uint32_t n) { (void)n; ++g_stage_allocs; return n <= sizeof(g_stage_pool) ? g_stage_pool : NULL; }
static void rel_s(void *p) { (void)p; ++g_stage_releases; }
static int32_t off_s(const void *p) { (void)p; return -1; }
static int32_t try_s(void *p) { (void)p; return -1; }
static int32_t unl_s(void *p) { (void)p; return 0; }
static int32_t enq_s(uintptr_t a, const void *b, uint32_t c) { (void)a; (void)b; (void)c; return -1; }
static int32_t not_s(uintptr_t a) { (void)a; return 0; }
static volatile uint8_t g_ready = 0u;
static volatile uint32_t g_psize = 0x100000u;
static volatile uint64_t g_paddr = 0u;
static volatile uintptr_t g_q = 0u;
static _Atomic uintptr_t g_cb = 0u;
const FxNativeLinuxProfile fx_native_linux_profile = {
    .state = get_lin, .ptp = get_ptp, .ready = &g_ready, .pool_address = &g_paddr,
    .pool_size = &g_psize, .callback = &g_cb, .queue = &g_q,
    .pool = 0x80000000u, .queue_block_end = 0x80100000u, .pool_bytes = 0x100000u,
    .bootstrap_token = "FXL3", .receive = orig_rx, .allocate = alloc_s, .release = rel_s,
    .offset = off_s, .try_lock = try_s, .unlock = unl_s, .enqueue = enq_s, .notify = not_s,
    .release_opcode = 4u, .release_zero_offset = 0u
};
void fx_rtos_revoke(void) {}
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *d, uint32_t n, uint32_t w) {
    (void)o; (void)a; (void)d; (void)n; (void)w; return FX_CAPABILITY;
}
uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *), FxNativeMmuContext *source, FxNativeMmuContext *view) {
    (void)spin_try; if (source && view) *view = *source; return 0u;
}
int64_t fx_native_mmu_lock_leave(uint64_t token, int32_t (*spin_unlock)(void *), FxNativeMmuContext *source, const FxNativeMmuContext *view) {
    (void)token; (void)spin_unlock; (void)source; (void)view; return 0;
}
int main(void) {
    /* HUD UTF-8 truncation: fill FX_HUD_LABEL_MAX with 3-byte CJK chars. */
    FxHudDocument doc;
    assert(fx_hud_init(&doc, 640u, 480u) == FX_OK);
    FxHudWidget w;
    memset(&w, 0, sizeof(w));
    w.id = 1u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.flags = FX_HUD_FLAG_VISIBLE;
    w.label[0] = 'a';
    for (uint32_t i = 1u; i + 3u <= FX_HUD_LABEL_MAX; i += 3u) {
        w.label[i] = (char)0xe4; w.label[i + 1u] = (char)0xb8; w.label[i + 2u] = (char)0xad;
    }
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    size_t len = strlen(doc.widgets[0].label);
    assert(len > 1u && len < FX_HUD_LABEL_MAX);
    assert((len - 1u) % 3u == 0u);
    assert(doc.widgets[0].label[0] == 'a');
    for (size_t i = 1u; i < len; i += 3u) {
        assert((uint8_t)doc.widgets[0].label[i] == 0xe4u);
        assert((uint8_t)doc.widgets[0].label[i + 1u] == 0xb8u);
        assert((uint8_t)doc.widgets[0].label[i + 2u] == 0xadu);
    }
    /* Short NUL-terminated label with trailing continuation junk must stay intact. */
    memset(&w, 0x80, sizeof(w));
    w.id = 2u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE; w.max_value = 0u;
    memcpy(w.label, "ok", 3u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[1].label, "ok") == 0);

    /* Caller-truncated incomplete UTF-8 before an early NUL must be stripped. */
    memset(&w, 0, sizeof(w));
    w.id = 3u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    w.label[0] = 'x'; w.label[1] = (char)0xe4; w.label[2] = (char)0xb8; w.label[3] = '\0';
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[2].label, "x") == 0);

    /* Composite truncated UTF-8 + trailing lone lead byte strips both cleanly. */
    memset(&w, 0, sizeof(w));
    w.id = 4u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    w.label[0] = 'a'; w.label[1] = (char)0xe4; w.label[2] = (char)0xb8; w.label[3] = (char)0xe4; w.label[4] = '\0';
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[3].label, "a") == 0);

    /* Orphan continuation byte after valid ASCII/UTF-8 must NOT erase valid prefix (7f7f183). */
    memset(&w, 0, sizeof(w));
    w.id = 5u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    w.label[0] = 'a'; w.label[1] = (char)0x80; w.label[2] = '\0';
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[4].label, "a") == 0);

    memset(&w, 0, sizeof(w));
    w.id = 6u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    memcpy(w.label, "\xe4\xb8\xad\x80", 5u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[5].label, "\xe4\xb8\xad") == 0);

    memset(&w, 0, sizeof(w));
    w.id = 7u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    memcpy(w.label, "\xc3", 2u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[6].label, "") == 0);

    memset(&w, 0, sizeof(w));
    w.id = 8u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    memcpy(w.label, "\xe4\xb8\xad\xe4\xb8", 6u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[7].label, "\xe4\xb8\xad") == 0);

    memset(&w, 0, sizeof(w));
    w.id = 9u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    memcpy(w.label, "\xc0\xaf", 3u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[8].label, "") == 0);

    memset(&w, 0, sizeof(w));
    w.id = 10u; w.kind = FX_HUD_LABEL; w.w = 100u; w.h = 30u; w.layer = 0u;
    w.flags = FX_HUD_FLAG_VISIBLE;
    memcpy(w.label, "\xed\xa0\x80", 4u);
    assert(fx_hud_upsert(&doc, &w) == FX_OK);
    assert(strcmp(doc.widgets[9].label, "") == 0);

    /* MMU geometry rejects TG0 != 0 and EPD0 != 0. */
    FxNativeMmuGeometry g;
    assert(fx_native_mmu_geometry_from_regs(25u, 2u, 0xffu, &g) == FX_OK);
    assert(fx_native_mmu_geometry_from_regs(25u | (1u << 14u), 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fx_native_mmu_geometry_from_regs(25u | (1u << 7u), 2u, 0xffu, &g) == FX_CAPABILITY);

    /* native_linux op=8 sub=1 refuses writes while command_running is set. */
    fx_ptp_init(&g_ptp);
    static uint8_t fake_shared[FX_LINUX_SHARED_BYTES];
    static uint8_t fake_stage[64];
    g_lin.hooked = 1u;
    g_lin.shared = fake_shared;
    g_lin.stage_buf = fake_stage;
    g_lin.stage_cap = 64u;
    uint8_t s1[16] = {0}, out[64] = {0};
    fx_ptp_put32(s1, 8u); fx_ptp_put32(s1 + 4, 1u); fx_ptp_put32(s1 + 8, 0u); s1[12] = 0x55u;
    uint32_t out_n = 0u;
    /* op=8 sub=1 refuses writes while command_running (1u or 2u) is set and does not hold log_lock. */
    atomic_store(&g_lin.command_running, 2u);
    assert(fx_linux_quiesced() == 0);
    assert(fx_linux_request(s1, 13u, out, &out_n) == FX_PTP_BUSY);
    atomic_store(&g_lin.command_running, 1u);
    assert(fx_linux_request(s1, 13u, out, &out_n) == FX_PTP_BUSY);
    atomic_store(&g_lin.command_running, 0u);
    atomic_store(&g_lin.log_lock, 1u);
    assert(fx_linux_request(s1, 13u, out, &out_n) == FX_PTP_OK && out_n == 4u && fake_stage[0] == 0x55u);
    atomic_store(&g_lin.log_lock, 0u);

    /* op=6 -> op=1(new_nonce) must reclaim stage_raw and succeed in the same session. */
    memset(&g_lin, 0, sizeof(g_lin));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    g_ready = 1u;
    g_paddr = 0x80000000u;
    g_psize = 0x100000u;
    g_cb = (uintptr_t)orig_rx;
    g_lin.hooked = 1u;
    g_lin.shared = fake_shared;
    g_stage_allocs = g_stage_releases = 0u;
    uint8_t cmd1[12], cmd6[4];
    fx_ptp_put32(cmd6, 6u);
    fx_ptp_put32(cmd1, 1u); fx_ptp_put64(cmd1 + 4u, UINT64_C(0x1122334455667788));
    g_lin.stage_raw = g_stage_pool;
    g_lin.stage_buf = g_stage_pool;
    g_lin.stage_cap = 128u;
    g_lin.stage_bytes = 128u;
    atomic_store(&g_lin.launch_possible, 0u);
    atomic_store((_Atomic uint32_t *)(fake_shared + FX_LINUX_STATUS_OFF + 32u), 0u);
    assert(fx_linux_request(cmd6, 4u, out, &out_n) == FX_PTP_OK);
    assert(g_lin.stage_raw == NULL && g_stage_releases == 1u && fx_linux_quiesced() == 1);
    /* Second bootstrap op=1 with new nonce actually executes and succeeds! */
    assert(fx_linux_request(cmd1, 12u, out, &out_n) == FX_PTP_OK);
    assert(g_lin.nonce == UINT64_C(0x1122334455667788));

    /* Session change via fx_linux_tick() also reclaims stage_raw. */
    g_lin.stage_raw = g_stage_pool;
    g_lin.stage_buf = g_stage_pool;
    g_lin.stage_cap = 128u;
    g_lin.stage_bytes = 128u;
    g_lin.session = 1u;
    g_lin.generation = 1u;
    atomic_store((_Atomic uint32_t *)(fake_shared + 72), 0u);
    fx_linux_tick(2u, 1u, 1);
    assert(g_lin.stage_raw == NULL && g_stage_releases == 2u && fx_linux_quiesced() == 1);

    /* Positive control: while agent is live (launch_possible==1, agent==1), op=6 keeps stage_raw
     * and op=1(new_nonce) returns FX_PTP_BUSY. Once agent exits (2u), op=1 reclaims stage_raw and returns OK. */
    g_lin.stage_raw = g_stage_pool;
    g_lin.stage_buf = g_stage_pool;
    g_lin.stage_cap = 128u;
    g_lin.stage_bytes = 128u;
    atomic_store(&g_lin.launch_possible, 1u);
    atomic_store((_Atomic uint32_t *)(fake_shared + FX_LINUX_STATUS_OFF + 32u), 1u);
    assert(fx_linux_request(cmd6, 4u, out, &out_n) == FX_PTP_OK);
    assert(g_lin.stage_raw == g_stage_pool && g_stage_releases == 2u && fx_linux_quiesced() == 0);
    fx_ptp_put64(cmd1 + 4u, UINT64_C(0x2233445566778899));
    assert(fx_linux_request(cmd1, 12u, out, &out_n) == FX_PTP_BUSY);
    assert(g_lin.stage_raw == g_stage_pool && g_stage_releases == 2u);
    atomic_store((_Atomic uint32_t *)(fake_shared + FX_LINUX_STATUS_OFF + 32u), 2u);
    assert(fx_linux_request(cmd1, 12u, out, &out_n) == FX_PTP_OK);
    assert(g_lin.stage_raw == NULL && g_stage_releases == 3u && fx_linux_quiesced() == 1);
    assert(g_lin.nonce == UINT64_C(0x2233445566778899));
    puts("MISC_5EB_OK");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-5eb-misc-', dir=TMP_ROOT) as td:
            r = _compile_run(Path(td), 'misc5eb', [
                ROOT / 'src/hud.c', ROOT / 'src/scene.c', ROOT / 'src/native_mmu_engine.c',
                ROOT / 'src/native_linux.c', ROOT / 'src/ptp.c', ROOT / 'src/transfers.c',
                ROOT / 'src/memory.c',
            ], harness)
            self.assertIn('MISC_5EB_OK', r.stdout)

    def test_three_port_nvm_latch_serializes_concurrent_callers(self) -> None:
        import re
        for label, rel in (('zr', 'src/platform/zr_c110/menu.c'),
                           ('common', 'src/platform/common/port_state.c')):
            txt = (ROOT / rel).read_text(encoding='utf-8')
            m = re.search(r'int fx_port_nvm_guard_latch\(void\)\s*\{.*?\n\}', txt, re.S)
            self.assertIsNotNone(m, rel)
            body = m.group(0).replace('FX_CARD_PORT_INPUTS', 'FX_TEST_CARD_INPUTS')
            body = body.replace('FxPortState', 'State')
            body = body.replace('fx_card_port_nvm_on_latch()', 'g_on_latch()')
            body = body.replace('fx_port_state()', '(&g_state)')
            body = body.replace('state()', '(&g_state)')
            body = re.sub(r'__asm__ volatile\("dmb ish"\s*:::\s*"memory"\);', 'atomic_thread_fence(memory_order_release);', body)
            body = re.sub(r'(?:FX_PORT_)?FN\(FX_PORT_TASK_DELAY,\s*int32_t \(\*\)\(uint32_t\)\)\(1u\)', 'usleep(1000)', body)
            # Run on GCC with pthread + TSan to verify no double invocation or early FX_OK.
            ensure_tsan_ready(self)
            code = f"""
#define _DEFAULT_SOURCE
#include "fenestra.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>
#define FX_TEST_CARD_INPUTS 1
typedef struct {{ _Atomic uint32_t nvm_guard_latched; }} State;
static State g_state;
static _Atomic int g_calls, g_go, g_done;
static int g_on_latch(void) {{
    atomic_fetch_add(&g_calls, 1);
    usleep(2000);
    atomic_store_explicit(&g_done, 1, memory_order_release);
    return FX_OK;
}}
{body}
static void *worker(void *arg) {{
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {{}}
    int rc = fx_port_nvm_guard_latch();
    assert(rc == FX_OK);
    assert(atomic_load_explicit(&g_done, memory_order_acquire) == 1);
    assert(atomic_load_explicit(&g_state.nvm_guard_latched, memory_order_acquire) == 1u);
    return NULL;
}}
int main(void) {{
    pthread_t t1, t2;
    assert(pthread_create(&t1, NULL, worker, NULL) == 0);
    assert(pthread_create(&t2, NULL, worker, NULL) == 0);
    atomic_store_explicit(&g_go, 1, memory_order_release);
    assert(pthread_join(t1, NULL) == 0);
    assert(pthread_join(t2, NULL) == 0);
    assert(atomic_load(&g_calls) == 1);
    puts("LATCH_CONC_OK");
    return 0;
}}
"""
            TMP_ROOT.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=f'fenestra-latch-{label}-', dir=TMP_ROOT) as td:
                src = Path(td) / 'latch.c'
                src.write_text(code, encoding='utf-8', newline='\n')
                wsl_src = to_runner_path(src)
                wsl_inc = to_runner_path(ROOT / 'include')
                wsl_bin = wsl_src[:-2]
                run_cmd(['gcc', '-std=c11', '-O1', '-pthread',
                         '-fsanitize=thread', '-I', wsl_inc, wsl_src, '-o', wsl_bin], check=True, timeout=60)
                run = run_cmd([*tsan_exec_prefix(), wsl_bin],
                              capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 0, f'{label}: {run.stdout}\n{run.stderr}')
                self.assertIn('LATCH_CONC_OK', run.stdout)


if __name__ == '__main__':
    unittest.main()
