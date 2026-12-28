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
    cmd = [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-D_CRT_SECURE_NO_WARNINGS', '-I', str(ROOT / 'include'),
           *(extra_flags or []), str(src), *map(str, sources), '-o', str(exe)]
    subprocess.run(cmd, check=True, timeout=60)
    return subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30)


class ReviewFixes5eb2977Tests(unittest.TestCase):
    def test_api_reference_table_and_oz_list_parity(self) -> None:
        lines = (ROOT / 'docs/api-reference.md').read_text(encoding='utf-8').splitlines()
        targets = ('zr-c110', 'zr-c200', 'z9-c532', 'z9-c533', 'z63-c201')
        hdr_idx = next(i for i, ln in enumerate(lines) if ln.startswith('| Name | `zr-c110` | `zr-c200` | `z9-c532` | `z9-c533` | `z63-c201` |'))
        doc_rows: dict[str, list[str]] = {}
        for ln in lines[hdr_idx + 2:]:
            if not ln.startswith('|'):
                break
            cols = [c.strip() for c in ln.strip().strip('|').split('|')]
            self.assertEqual(len(cols), 1 + len(targets), f'malformed api-reference row: {ln}')
            self.assertTrue(cols[0].startswith('`') and cols[0].endswith('`'), cols[0])
            doc_rows[cols[0][1:-1]] = cols[1:]
        all_names = sorted(set().union(*(PROFILES[t]['functions'] for t in targets)))
        self.assertEqual(sorted(doc_rows), all_names)
        for name in all_names:
            want = ['Available' if name in PROFILES[t]['functions'] else 'Not registered' for t in targets]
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

    def test_compiled_z9_z63_ptp_caps_exclude_observation(self) -> None:
        """Compile real z9_c532 and z63_c201 hal_profile.c and assert full 9/9 PTP parity with Template-2 Core Observation (observation==NULL)."""
        from platform_profiles import firmware_tag
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        for tgt, cam, pfx in (('z9-c532', 'z9_c532', 'z9'), ('z63-c201', 'z63_c201', 'z63')):
            prof = PROFILES[tgt]
            tag = firmware_tag(prof['sha256'])
            with tempfile.TemporaryDirectory(prefix=f'fenestra-5eb-{pfx}-', dir=TMP_ROOT) as td:
                d = Path(td)
                hdr_lines = [
                    '#ifndef FX_PLATFORM_PORT_PROFILE_H',
                    '#define FX_PLATFORM_PORT_PROFILE_H',
                    '#include <stdint.h>',
                    f'#define FX_TARGET_TAG "{tag}"',
                    f'#define FX_TARGET_MODEL "{prof["model"]}"',
                    f'#define FX_TARGET_VERSION "{prof["version"]}"',
                    '#define FX_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(prof['sha256']))) + '}',
                    '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(prof['module_identity']))) + '}',
                    "#define FX_TARGET_BOOT_DRIVE 'A'",
                    '#define FX_TARGET_RECORD_IDENTITY 1u',
                    '#define FX_PORT_DDR_MIN UINT64_C(0xa00000000)',
                    '#define FX_PORT_DDR_MAX UINT64_C(0xa40000000)',
                    f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/P_{tag}.BIN"',
                    f'#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_{tag}.FLG"',
                    f'#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_{tag}.0"',
                    f'#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_{tag}.1"',
                    f'#define FX_PORT_CARD_RENAME UINT64_C({prof["functions"]["camera.card.rename"]:#x})',
                ]
                for k, v in sorted(prof['port'].items()):
                    hdr_lines.append(f'#define FX_PORT_{k} ' + (f'UINT64_C({v:#x})' if v >= 0x40000000 else f'{v}u'))
                if 'LOCALE_INDEX_ADDR' not in prof['port']:
                    hdr_lines.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
                hdr_lines.append('#endif\n')
                (d / 'platform_port_profile.h').write_text('\n'.join(hdr_lines), encoding='ascii')
                (d / f'{pfx}_debug_identity.h').write_text(
                    f'static const uint8_t fx_{pfx}_debug_application[32]={{0}}, '
                    f'fx_{pfx}_debug_module[32]={{0}}, fx_{pfx}_debug_build[32]={{0}};\n',
                    encoding='ascii',
                )
                harness = (
                    '#include <assert.h>\n#include <stdio.h>\n#include "port_state.h"\n'
                    '#undef FX_PORT_DEFINE_TARGET_EXPORTS\n#define FX_PORT_DEFINE_TARGET_EXPORTS(p)\n'
                    'const FxNativeDisplayProfile fx_native_display_profile = {0};\n'
                    'const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};\n'
                    'const FxNativeRtosProfile fx_native_rtos_profile = {0};\n'
                    'void *fx_z63_current_page(void) { return 0; }\n'
                    f'uint64_t fx_{pfx}_system_original(void *m, uint32_t s) {{ (void)m;(void)s; return 0u; }}\n'
                    f'uint64_t fx_{pfx}_navigate_original(uint32_t p) {{ (void)p; return 0u; }}\n'
                    f'const FxNativePtpDescriptor *fx_{pfx}_ptp_original_lookup(uint32_t op) {{ (void)op; return 0; }}\n'
                    f'void fx_{pfx}_ptp_original_session(uint32_t s) {{ (void)s; }}\n'
                    f'uint32_t fx_{pfx}_ptp_original_operations(uint8_t *o, uint32_t c, const uint8_t *ops) {{ (void)o;(void)c;(void)ops; return 0u; }}\n'
                    'FxPtp *fx_port_menu_ptp(void) { return 0; }\n'
                    'int fx_port_menu_ptp_active(void) { return 0; }\n'
                    'void fx_port_ptp_disconnect(void) {}\n'
                    'FxLinuxBridge *fx_port_menu_linux(void) { return 0; }\n'
                    '#include "hal_profile.c"\n'
                    'const FxPortHal *fx_port_hal(void) { return fx_port_services.hal; }\n'
                    'int main(void) {\n'
                    '    const FxPortHal *h = fx_port_hal();\n'
                    '    assert(h->comm.ptp_capabilities == FX_PTP_CAPABILITIES);\n'
                    '    assert((h->comm.ptp_capabilities & (1u << (FX_PTP_OBSERVATION - 1u))) != 0u);\n'
                    '    assert(fx_port_services.observation == 0);\n'
                    '    assert((h->comm.ptp_capabilities & (1u << (FX_PTP_STATUS - 1u))) != 0u);\n'
                    '    puts("HAL_PTP_CAPS_OK");\n'
                    '    return 0;\n'
                    '}\n'
                )
                r = _compile_run(
                    d, f'hal_{pfx}', [ROOT / 'src/memory.c'], harness,
                    extra_flags=['-I', str(d), '-I', str(ROOT / f'src/platform/{cam}'), '-I', str(ROOT / 'src/platform/common'), '-I', str(ROOT / 'src'), '-Wno-unused-const-variable'],
                )
                self.assertIn('HAL_PTP_CAPS_OK', r.stdout)

    def test_rtos_no_pulse_vprintf_create_fail_and_bin_alloc(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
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
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*a)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)c;(void)t;(void)u;(void)a;(void)va;(void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
    uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return -1;
}
const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = get_rtos, .ptp = get_ptp, .command = cmd_stub, .format = fmt_stub,
    .create = create_stub, .resume = resume_stub, .delay = delay_stub,
    .allocate = alloc_stub, .release = rel_stub,
    .mmu_attributes = attr_stub, .mmu_protect = prot_stub, .mmu_invalidate = inv_stub,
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
                ROOT / 'src/hud.c', ROOT / 'src/scene.c', ROOT / 'src/native_mmu_engine.c', ROOT / 'src/mmu_geometry.c',
                ROOT / 'src/native_linux.c', ROOT / 'src/ptp.c', ROOT / 'src/transfers.c',
                ROOT / 'src/memory.c',
            ], harness)
            self.assertIn('MISC_5EB_OK', r.stdout)

    def test_three_port_nvm_latch_serializes_concurrent_callers(self) -> None:
        """Compile unmodified src/platform/common/port_state.c under GCC TSan to test concurrent fx_port_nvm_guard_latch."""
        ensure_tsan_ready(self)
        profile_h = (
            '#ifndef FX_PLATFORM_PORT_PROFILE_H\n#define FX_PLATFORM_PORT_PROFILE_H\n'
            '#include <stdint.h>\n'
            'extern int32_t test_delay(uint32_t ms);\n'
            'extern void *test_alloc(uint32_t n, uint32_t f);\n'
            'extern void test_free(void *p);\n'
            '#define FX_TARGET_MODEL "Cam"\n#define FX_TARGET_VERSION "C 1.00"\n'
            '#define FX_TARGET_RECORD_IDENTITY 1u\n#define FX_PORT_PTP_VERSION_CODE 1u\n'
            '#define FX_PORT_DDR_MIN UINT64_C(0x1000)\n#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)\n'
            '#define FX_PORT_SETUP_PAGE_ID 708u\n'
            '#define FX_PORT_SETUP_DESCRIPTOR 0u\n#define FX_PORT_PAGE_ROOTS 0u\n'
            '#define FX_PORT_MENU_NAV_TABLE 0u\n#define FX_PORT_MENU_STAY_SELECTOR 0u\n'
            '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n#define FX_PORT_STOCK_TEXT_COUNT 3200u\n'
            '#define FX_PORT_STOCK_LANGUAGE_COUNT 29u\n'
            '#define FX_PORT_HEAP_ALLOCATE ((uintptr_t)test_alloc)\n'
            '#define FX_PORT_HEAP_RELEASE ((uintptr_t)test_free)\n'
            '#define FX_PORT_TASK_DELAY ((uintptr_t)test_delay)\n'
            '#endif\n'
        )
        code = r"""
#define _DEFAULT_SOURCE
#include "port_state.h"
#include "fenestra_nvm_guard.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static FxPortState g_state;
static FxPortHal g_hal = { .menu = { .state_magic = 0x46505453u } };
static _Atomic int g_calls, g_go, g_done;

int32_t test_delay(uint32_t ms) { (void)ms; usleep(1000); return 0; }
void *test_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
void test_free(void *p) { free(p); }
uintptr_t fx_card_port_state_get(void) { return (uintptr_t)&g_state; }
uintptr_t fx_card_port_state_publish(uintptr_t c) { return c; }
int fx_card_port_nvm_on_latch(void) {
    atomic_fetch_add(&g_calls, 1);
    usleep(2000);
    atomic_store_explicit(&g_done, 1, memory_order_release);
    return FX_OK;
}
void *fx_core_subsys(FxCoreRuntime *r, uint32_t s) { (void)r;(void)s; return NULL; }
FxModuleBus *fx_core_module_bus(void) { return NULL; }
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; if (o) *o = 0; return NULL; }
void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }
void fx_core_image_bounds(FxImageBounds *b) { if (b) memset(b, 0, sizeof(*b)); }
void fx_observation_init(FxObservation *o) { (void)o; }
FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *f) { (void)io;(void)f; return FX_OK; }
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *reg, const void *b, size_t n) { (void)r;(void)reg;(void)b;(void)n; return FX_OK; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *c) { (void)c; FxFileObserver o = {0}; return o; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t f) { (void)r;(void)f; return 0; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return ""; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
void fx_worker_wait_signal(void *w) { (void)w; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return ""; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) { (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }
void fx_port_ptp_init(FxPtp *p) { (void)p; }
FxResult fx_port_start_modules(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_health(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_stop(void *c, uint32_t e) { (void)c;(void)e; return FX_OK; }
uint64_t fx_port_startup_token(void *c) { (void)c; return 0u; }
FxResult fx_native_apps_flush_native(void) { return FX_OK; }
FxResult fx_native_ui_flush_owner(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m;(void)b; }
void fx_startup_service_init(FxStartupService *s, uint32_t id, FxStartupBackend b) { (void)s;(void)id;(void)b; }
const FxNativeDisplayProfile fx_native_display_profile = {0};
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};
const FxNativeFontProfile fx_port_font_profile = {0};
const FxNativePtpProfile fx_native_ptp_profile = {0};
const FxNativeLinuxProfile fx_native_linux_profile = {0};
const FxNativeRtosProfile fx_native_rtos_profile = {0};
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return NULL; }
static FxPortBoardProfile g_board = {
    .ddr_min = UINT64_C(0x1000),
    .ddr_max = UINT64_C(0x7fffffffffff),
    .heap_allocate = (uintptr_t)test_alloc,
    .heap_release = (uintptr_t)test_free,
    .task_delay = (uintptr_t)test_delay,
};
static const FxPortNvmSpec g_nvm = {0};
const FxPortServicesV4 fx_port_services = { .hal = &g_hal, .board = &g_board, .nvm = &g_nvm };
const FxPortServicesV4 *fx_core_services(void) { return &fx_port_services; }
const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};

static void *worker(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_go, memory_order_acquire)) {}
    int rc = fx_port_nvm_guard_latch();
    assert(rc == FX_OK);
    assert(atomic_load_explicit(&g_done, memory_order_acquire) == 1);
    assert(atomic_load_explicit(&g_state.nvm_guard_latched, memory_order_acquire) == 1u);
    return NULL;
}
int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    g_state.magic = g_hal.menu.state_magic;
    atomic_store(&g_state.installed, 1u);
    pthread_t t1, t2;
    assert(pthread_create(&t1, NULL, worker, NULL) == 0);
    assert(pthread_create(&t2, NULL, worker, NULL) == 0);
    atomic_store_explicit(&g_go, 1, memory_order_release);
    assert(pthread_join(t1, NULL) == 0);
    assert(pthread_join(t2, NULL) == 0);
    assert(atomic_load(&g_calls) == 1);
    puts("LATCH_CONC_OK");
    return 0;
}
"""
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fenestra-latch-common-', dir=TMP_ROOT) as td:
            d = Path(td)
            (d / 'platform_port_profile.h').write_text(profile_h, encoding='ascii', newline='\n')
            src = d / 'latch.c'
            src.write_text(code, encoding='utf-8', newline='\n')
            wsl_bin = to_runner_path(d / 'latch_tsan')
            run_cmd([
                'gcc', '-std=c11', '-O1', '-pthread', '-fsanitize=thread', '-DFX_CARD_PORT_INPUTS=1',
                '-I', to_runner_path(d), '-I', to_runner_path(ROOT / 'src/platform/common'),
                '-I', to_runner_path(ROOT / 'include'), '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(src), to_runner_path(ROOT / 'src/platform/common/port_state.c'),
                to_runner_path(ROOT / 'src/memory.c'), '-o', wsl_bin,
            ], check=True, timeout=60)
            run = run_cmd([*tsan_exec_prefix(), wsl_bin], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, f'latch tsan: {run.stdout}\n{run.stderr}')
            self.assertIn('LATCH_CONC_OK', run.stdout)


if __name__ == '__main__':
    unittest.main()
