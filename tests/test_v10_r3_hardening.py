"""Regression tests for v1.0 release-review r3 hardening, USB binary loader (op=9), and Safe Format."""
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import build_dist
from module_header import validate_package
from pack_module import _emit_package
from platform_profiles import PROFILES, firmware_tag
from ptp_rtos import RtosDebug


def _compiler():
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        raise unittest.SkipTest('clang or gcc required')
    return cc


class V10R3HardeningTests(unittest.TestCase):
    def test_abi01_relocation_strictly_ascending_all_versions(self):
        """Host validator rejects unsorted/duplicate relocations on v1-v4 (EL0 and EL1)."""
        fw = bytes.fromhex(PROFILES['z9-c532']['module_identity'])
        code = bytes.fromhex('c0035fd6') * 4
        data = bytes(32)
        for entry_abi, explicit_stacks, ns, us in (
            (1, False, None, None),
            (1, True, 65536, 65536),
            (2, False, None, None),
        ):
            good = _emit_package(
                [(0, code, len(code), 5, 16), (4096, data, len(data), 3, 16)],
                [(4096, 1, 0), (4104, 1, 4)],
                0, fw, 0,
                entry_abi=entry_abi,
                explicit_stacks=explicit_stacks,
                native_stack_bytes=ns,
                user_stack_bytes=us,
            )
            info = validate_package(good, fw)
            self.assertEqual(info['relocations'], 2)
            # Swap the two 16-byte relocation records and recompute body SHA-256 (offset 56..88).
            rel_off = 128 + 2 * 24
            r0 = good[rel_off:rel_off + 16]
            r1 = good[rel_off + 16:rel_off + 32]
            swapped = bytearray(good)
            swapped[rel_off:rel_off + 32] = r1 + r0
            swapped[56:88] = hashlib.sha256(swapped[128:]).digest()
            with self.assertRaises(ValueError, msg=f'entry_abi={entry_abi} stacks={explicit_stacks}'):
                validate_package(bytes(swapped), fw)
        # Also verify legacy v1 header rejects unsorted relocations identically to C parser.
        v2 = _emit_package(
            [(0, code, len(code), 5, 16), (4096, data, len(data), 3, 16)],
            [(4096, 1, 0), (4104, 1, 4)],
            0, fw, 0, entry_abi=1, explicit_stacks=False,
        )
        v1 = bytearray(v2)
        struct.pack_into('<I', v1, 8, 1)
        struct.pack_into('<I', v1, 116, 0)
        rel_off = 128 + 2 * 24
        v1[rel_off:rel_off + 32] = v1[rel_off + 16:rel_off + 32] + v1[rel_off:rel_off + 16]
        v1[56:88] = hashlib.sha256(v1[128:]).digest()
        with self.assertRaises(ValueError, msg='v1 unsorted'):
            validate_package(bytes(v1), fw)

    def test_fs01_public_card_bindings_not_shimmed(self):
        """Public camera.card.* bindings stay mapped to raw stock addresses (no .off rewrite)."""
        src = (ROOT / 'host/platform_profiles.py').read_text(encoding='utf-8')
        self.assertNotIn('fx_port_card_dir_next', src)
        self.assertNotIn("'camera.card.open': 'fx_port_card_open'", src)
        self.assertNotIn("'camera.card.rename': 'fx_port_card_rename'", src)

    def test_fs05_module_name_conflict_isolated_not_fatal(self):
        """Simultaneous dup.wlm + dup.wlm.disabled isolates only dup; sibling good.wlm still commits."""
        cc = _compiler()
        fw = bytes.fromhex(PROFILES['z9-c532']['module_identity'])
        code = bytes.fromhex('c0035fd6') * 4
        pkg = _emit_package([(0, code, len(code), 5, 16)], [], 0, fw, 0, entry_abi=1, explicit_stacks=False)
        fw_bytes = ','.join(str(b) for b in fw)
        pkg_bytes = ','.join(str(b) for b in pkg)
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fs05-conflict-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#define _CRT_SECURE_NO_WARNINGS\n'
                '#include "fenestra_module_manager.h"\n'
                '#include <assert.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                f'static const uint8_t g_fw[32] = {{{fw_bytes}}};\n'
                f'static const uint8_t g_pkg[] = {{{pkg_bytes}}};\n'
                'static const char *g_names[] = {"dup.wlm", "dup.wlm.disabled", "good.wlm"};\n'
                'static size_t g_idx = 0;\n'
                'static FxResult d_open(void *c) { (void)c; g_idx = 0; return FX_OK; }\n'
                'static FxResult d_next(void *c, FxModuleDirectoryEntry *out) {\n'
                '    (void)c; if (g_idx >= 3u) return FX_EMPTY;\n'
                '    memset(out, 0, sizeof(*out)); strcpy(out->name, g_names[g_idx++]);\n'
                '    out->bytes = sizeof(g_pkg); return FX_OK;\n'
                '}\n'
                'static FxResult d_close(void *c) { (void)c; return FX_OK; }\n'
                'static FxResult d_read(void *c, const char *f, uint8_t *out, uint32_t cap, uint32_t *n) {\n'
                '    (void)c; (void)f; if (cap < sizeof(g_pkg)) return FX_BOUNDS;\n'
                '    memcpy(out, g_pkg, sizeof(g_pkg)); *n = (uint32_t)sizeof(g_pkg); return FX_OK;\n'
                '}\n'
                'static FxResult d_ren(void *c, const char *a, const char *b) { (void)c;(void)a;(void)b; return FX_IO; }\n'
                'static void *m_alloc(void *c, uint32_t n) { (void)c; return malloc(n); }\n'
                'static void m_free(void *c, void *p) { (void)c; free(p); }\n'
                'FxResult fx_native_call_frame_check(const FxNativeCallFrame *a) { (void)a; return FX_OK; }\n'
                'void fx_extensions_stop(FxPlatformOwner *o) { (void)o; }\n'
                'int main(void) {\n'
                '    static const FxNamedBinding dummy_bind = {"dummy.table", FX_BIND_TABLE, FX_CALL_BYTES, 1u, FX_BIND_READ, FX_SDK_BINDING, 4u, 0x1000u, {0}};\n'
                '    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .count = 1u, .model = "Nikon Z9", .firmware = "C 5.32", .bindings = &dummy_bind};\n'
                '    memcpy(plat.identity, g_fw, 32u); memcpy(plat.module_identity, g_fw, 32u);\n'
                '    FxModuleManagerIO io = {{0, d_open, d_next, d_close, d_read}, d_ren, 0, 0, {0, m_alloc, m_free}, 65536u};\n'
                '    static FxModuleManager mgr;\n'
                '    FxResult ir = fx_module_manager_init(&mgr, &plat, &io, 0);\n'
                '    if (ir != FX_OK) return (int)ir + 100;\n'
                '    assert(fx_module_manager_scan(&mgr) == FX_OK);\n'
                '    assert(mgr.scanned == 1u && mgr.count == 2u);\n'
                '    int saw_dup = 0, saw_good = 0;\n'
                '    uint32_t dup_slot = 0u;\n'
                '    for (uint32_t i = 0u; i < mgr.count; ++i) {\n'
                '        if (!strcmp(mgr.entries[i].id, "dup")) {\n'
                '            saw_dup = 1; dup_slot = i;\n'
                '            assert(mgr.entries[i].present == 1u && mgr.entries[i].valid == 0u);\n'
                '            assert(mgr.entries[i].enabled == 0u && mgr.entries[i].error == (uint32_t)FX_INTEGRITY);\n'
                '        } else if (!strcmp(mgr.entries[i].id, "good")) {\n'
                '            saw_good = 1;\n'
                '            assert(mgr.entries[i].present == 1u && mgr.entries[i].valid == 1u && mgr.entries[i].enabled == 1u);\n'
                '        }\n'
                '    }\n'
                '    assert(saw_dup && saw_good);\n'
                '    /* Enabling conflicted entry must fail closed with FX_INTEGRITY without renaming. */\n'
                '    assert(fx_module_manager_enable(&mgr, dup_slot, 1u) == FX_INTEGRITY);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'fs05.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', 'include', 'src/module_manager.c', 'src/module.c', 'src/sha256.c',
                 'src/platform.c', 'src/binding_store.c', 'src/services.c', 'src/slot_pool.c',
                 'src/capacity.c', 'src/accounting.c', 'src/ui_document.c', 'src/text_fit.c',
                 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_dist01_atomic_staging_leaves_no_partial_output(self):
        """Simulated mid-build failure cleans staging and leaves output path absent."""
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='dist-atomic-', dir=build) as tmp:
            base = Path(tmp)
            out = base / 'bundle'
            fake_fw = base / 'fw.bin'
            fake_fw.write_bytes(b'placeholder')
            core_dir_created = []

            def fake_core(dest):
                p = Path(dest)
                (p / 'FENESTRA').mkdir(parents=True)
                (p / 'FENESTRA/BOOT.BIN').write_bytes(b'FNB2' + bytes(20))
                core_dir_created.append(p)
                return dict(core_sha256='0' * 64, core_bytes=4, entry=0x401a0000, port_address=0x401a1000)

            with mock.patch.object(build_dist, 'build_card_core', side_effect=fake_core), \
                 mock.patch.object(build_dist, 'build_loader', side_effect=RuntimeError('injected failure')):
                with self.assertRaises(RuntimeError):
                    build_dist.build_dist({'zr-c110': fake_fw, 'z9-c532': fake_fw}, out)

            self.assertFalse(out.exists(), 'partial output bundle must not exist on failure')
            leftovers = [p.name for p in base.iterdir() if p.name.startswith('.bundle.staging-')]
            self.assertEqual(leftovers, [], f'staging dir leaked: {leftovers}')

    def test_store02_startup_reset_and_foreign_protection(self):
        """fx_startup_reset recovers all-corrupt slots while preserving valid foreign records."""
        cc = _compiler()
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='startup-reset-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#define _CRT_SECURE_NO_WARNINGS\n'
                '#include "fenestra_startup.h"\n'
                '#include <assert.h>\n'
                '#include <string.h>\n'
                'typedef struct { int present; uint8_t data[65]; uint32_t size; } Slot;\n'
                'static Slot g_slots[3];\n'
                'static FxResult s_read(void *c, uint32_t id, uint8_t *out, uint32_t cap, uint32_t *n) {\n'
                '    (void)c; if (!g_slots[id].present) return FX_EMPTY;\n'
                '    uint32_t k = g_slots[id].size; if (k > cap) k = cap;\n'
                '    memcpy(out, g_slots[id].data, k); *n = k; return FX_OK;\n'
                '}\n'
                'static FxResult s_create(void *c, uint32_t id, const uint8_t *in, uint32_t n) {\n'
                '    (void)c; if (g_slots[id].present) return FX_INTEGRITY;\n'
                '    memcpy(g_slots[id].data, in, n); g_slots[id].size = n; g_slots[id].present = 1; return FX_OK;\n'
                '}\n'
                'static FxResult s_remove(void *c, uint32_t id) {\n'
                '    (void)c; if (!g_slots[id].present) return FX_EMPTY;\n'
                '    g_slots[id].present = 0; g_slots[id].size = 0; return FX_OK;\n'
                '}\n'
                'int main(void) {\n'
                '    FxStartupIO io = {0, s_read, s_create, s_remove};\n'
                '    /* Case 1: both slots corrupt -> IO_ERROR, configure refuses, reset recovers. */\n'
                '    memset(g_slots, 0, sizeof(g_slots));\n'
                '    g_slots[FX_STARTUP_CFG0].present = 1; g_slots[FX_STARTUP_CFG0].size = 64u;\n'
                '    memset(g_slots[FX_STARTUP_CFG0].data, 0xaa, 64u);\n'
                '    g_slots[FX_STARTUP_CFG1].present = 1; g_slots[FX_STARTUP_CFG1].size = 12u;\n'
                '    memset(g_slots[FX_STARTUP_CFG1].data, 0x55, 12u);\n'
                '    FxStartup s; fx_startup_init_profile(&s, 0, 532u);\n'
                '    assert(fx_startup_inspect(&s, &io) == FX_INTEGRITY && s.phase == FX_STARTUP_IO_ERROR);\n'
                '    assert(fx_startup_configure(&s, &io, FX_STARTUP_DEMO) == FX_STATE);\n'
                '    assert(fx_startup_reset(&s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);\n'
                '    assert(s.phase == FX_STARTUP_READY && s.generation == 1u && s.slot == 0u);\n'
                '    assert(!g_slots[FX_STARTUP_CFG1].present && g_slots[FX_STARTUP_CFG0].present);\n'
                '    /* Re-inspecting confirms the recovered journal is valid and persistent. */\n'
                '    FxStartup s2; fx_startup_init_profile(&s2, 0, 532u);\n'
                '    assert(fx_startup_inspect(&s2, &io) == FX_OK && s2.desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));\n'
                '    /* Case 2: valid foreign-identity record MUST be preserved (reset refuses). */\n'
                '    FxStartup foreign; fx_startup_init_profile(&foreign, 0, 110u);\n'
                '    assert(fx_startup_inspect(&foreign, &io) == FX_INTEGRITY && foreign.phase == FX_STARTUP_IO_ERROR);\n'
                '    uint8_t saved[64]; memcpy(saved, g_slots[FX_STARTUP_CFG0].data, 64u);\n'
                '    assert(fx_startup_reset(&foreign, &io, FX_STARTUP_DEMO) == FX_INTEGRITY);\n'
                '    assert(g_slots[FX_STARTUP_CFG0].present && !memcmp(g_slots[FX_STARTUP_CFG0].data, saved, 64u));\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'startup_reset.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', 'include', 'src/startup.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_rtos_binary_loader_op9_c_and_python(self):
        """Real C test of op=9 binary loader (INFO/ALLOC/PREPARE/FREE) + Python load_exec."""
        cc = _compiler()
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='rtos-bin-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#define _CRT_SECURE_NO_WARNINGS\n'
                '#include "fenestra_native_rtos.h"\n'
                '#include <assert.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'static FxRtos g_rtos;\n'
                'static FxPtp g_ptp;\n'
                'static uint32_t g_last_attr = 0u;\n'
                'static int g_fail_protect = 0;\n'
                'static int g_allocs = 0, g_frees = 0;\n'
                'static FxRtos *get_rtos(void) { return &g_rtos; }\n'
                'static FxPtp *get_ptp(void) { return &g_ptp; }\n'
                'static void dummy_cmd(const char *a, char *b) { (void)a; (void)b; }\n'
                'static int32_t dummy_fmt(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d;return 0; }\n'
                'static int32_t dummy_create(const FxRtosNativeTask *t) { (void)t; return 1; }\n'
                'static int32_t dummy_resume(int32_t id) { (void)id; return 0; }\n'
                'static int32_t dummy_delay(uint32_t ms) { (void)ms; return 0; }\n'
                'static void *t_alloc(uint32_t n, uint32_t f) { (void)f; ++g_allocs; return malloc(n); }\n'
                'static void t_free(void *p) { ++g_frees; free(p); }\n'
                'static int32_t t_attr(uint64_t va, uint32_t *out) { (void)va; *out = 0x100u; return 0; }\n'
                'static int32_t t_prot(uint64_t va, uint64_t n, uint32_t a) { (void)va;(void)n; if (g_fail_protect) return -1; g_last_attr = a; return 0; }\n'
                'static void t_inv(void) {}\n'
                'const FxNativeRtosProfile fx_native_rtos_profile = {\n'
                '    get_rtos, get_ptp, dummy_cmd, dummy_fmt, dummy_create, dummy_resume, dummy_delay,\n'
                '    t_alloc, t_free, t_attr, t_prot, t_inv\n'
                '};\n'
                'int main(void) {\n'
                '    uint8_t req[32], out[256]; uint32_t n = 0u;\n'
                '    /* INFO */\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_INFO);\n'
                '    assert(fx_rtos_request(req, 8u, out, &n) == FX_PTP_OK && n == 16u + 4u * 24u);\n'
                '    assert(fx_ptp_get32(out) == FX_RTOS_BIN_SLOTS && fx_ptp_get32(out + 12) == 0u);\n'
                '    /* ALLOC 16 bytes -> 4096-aligned */\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(req + 8, 16u);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_OK && n == 16u);\n'
                '    uint32_t slot = fx_ptp_get32(out); uint32_t span = fx_ptp_get32(out + 4);\n'
                '    uint64_t addr = fx_ptp_get64(out + 8);\n'
                '    assert(slot == 0u && span == 4096u && (addr & 4095u) == 0u);\n'
                '    const uint8_t payload[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};\n'
                '    memcpy((void *)(uintptr_t)addr, payload, 16u);\n'
                '    /* PREPARE with wrong CRC fails */\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_PREPARE);\n'
                '    fx_ptp_put32(req + 8, slot); fx_ptp_put32(req + 12, 1u); fx_ptp_put32(req + 16, 0xdeadbeefu);\n'
                '    assert(fx_rtos_request(req, 20u, out, &n) == FX_PTP_ARGUMENT);\n'
                '    /* PREPARE without CRC check returns actual IEEE CRC-32 and maps RX (perm=3) */\n'
                '    fx_ptp_put32(req + 12, 0u); fx_ptp_put32(req + 16, 0u);\n'
                '    assert(fx_rtos_request(req, 20u, out, &n) == FX_PTP_OK && n == 16u);\n'
                '    uint32_t crc = fx_ptp_get32(out + 12);\n'
                '    assert((g_last_attr & 3u) == 3u);\n'
                '    /* PREPARE with matching CRC + writable flag maps RWX (perm=2) */\n'
                '    fx_ptp_put32(req + 12, 3u); fx_ptp_put32(req + 16, crc);\n'
                '    assert(fx_rtos_request(req, 20u, out, &n) == FX_PTP_OK && (g_last_attr & 3u) == 2u);\n'
                '    /* FREE refused while worker is RUNNING */\n'
                '    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_FREE); fx_ptp_put32(req + 8, slot);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_BUSY);\n'
                '    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);\n'
                '    /* FREE retains slot if mmu_protect restore fails */\n'
                '    g_fail_protect = 1;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_UNSUPPORTED && g_frees == 0);\n'
                '    /* FREE restores original attr (0x100) and releases */\n'
                '    g_fail_protect = 0;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_OK && (g_last_attr & 0xfffu) == 0x100u && g_frees == 1);\n'
                '    assert(g_allocs == 1);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'rtos_bin.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', 'include', '-I', 'src', 'src/native_rtos.c', 'src/ptp.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

        # Python RtosDebug.load_exec() round-trip on a fake PTP client
        mem = bytearray(4096)
        state = {'freed': False, 'phase': 0, 'job': 0, 'prepared_crc': None}
        base_addr = 0xa10000000

        class FakeClient:
            def query(self, code, data):
                assert code == 7
                op, = struct.unpack_from('<I', data, 0)
                if op == 9:
                    sub, = struct.unpack_from('<I', data, 4)
                    if sub == 1:
                        return struct.pack('<IIQ', 0, 4096, base_addr)
                    if sub == 2:
                        slot, flags, want = struct.unpack_from('<III', data, 8)
                        assert slot == 0 and flags == 1
                        state['prepared_crc'] = want
                        return struct.pack('<QII', base_addr, 12, want)
                    if sub == 3:
                        state['freed'] = True
                        return b''
                if op == 3:
                    addr, cnt = struct.unpack_from('<QI', data, 4)
                    off = addr - base_addr
                    mem[off:off + cnt] = data[16:16 + cnt]
                    return struct.pack('<I', cnt)
                if op == 5:
                    state['job'] = 7
                    state['phase'] = 3
                    return struct.pack('<I', 7)
                if op == 4:
                    return struct.pack('<4sIIIIIQIIQ4I', b'FXS1', 1, 3, state['phase'], state['job'], 1,
                                       0x1234, 0, 0, 1, 1, 0, 5000, 1)
                if op == 7:
                    state['phase'] = 0
                    return b''
                raise AssertionError(f'unexpected op {op}')

        img = b'\x20\x00\x80\xd2\xc0\x03\x5f\xd6\x1f\x20\x03\xd5'
        res = RtosDebug(FakeClient()).load_exec(img, entry_offset=0, args=(1, 2))
        self.assertEqual(res['result'], 0x1234)
        self.assertEqual(state['prepared_crc'], zlib.crc32(img) & 0xffffffff)
        self.assertEqual(bytes(mem[:len(img)]), img)
        self.assertTrue(state['freed'])
        self.assertFalse(res['retained'])

    def test_safe_format_card_preserves_fenestra_and_clears_media(self):
        """Safe Format wipes DCIM/CLIPDATA/MISC (incl. read-only locked files) & keeps FENESTRA + SAPPLED.BIN."""
        cc = _compiler()
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='safe-fmt-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#define _CRT_SECURE_NO_WARNINGS\n'
                '#include "fenestra_safe_format.h"\n'
                '#include <assert.h>\n'
                '#include <ctype.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'typedef struct { int used, is_dir; uint8_t attr; char path[256]; } Node;\n'
                'static Node g_nodes[64];\n'
                'typedef struct { int open; char dir[256]; size_t cursor; } DirHandle;\n'
                'static DirHandle g_dirs[8];\n'
                'static int g_enabled = 1;\n'
                'static int g_fail_unlink_locked = 0;\n'
                'static int ci_eq(const char *a, const char *b) {\n'
                '    while (*a && *b) { if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return 0; ++a; ++b; }\n'
                '    return *a == *b;\n'
                '}\n'
                'static void add_node(const char *p, int is_dir, uint8_t attr) {\n'
                '    for (size_t i = 0; i < 64; ++i) if (!g_nodes[i].used) {\n'
                '        g_nodes[i].used = 1; g_nodes[i].is_dir = is_dir; g_nodes[i].attr = attr | (is_dir ? 0x10u : 0u);\n'
                '        strcpy(g_nodes[i].path, p); return;\n'
                '    }\n'
                '    assert(0);\n'
                '}\n'
                'static int find_node(const char *p) {\n'
                '    for (size_t i = 0; i < 64; ++i) if (g_nodes[i].used && ci_eq(g_nodes[i].path, p)) return (int)i;\n'
                '    return -1;\n'
                '}\n'
                'static int is_enabled(void) { return g_enabled; }\n'
                'static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }\n'
                'static void m_free(void *p) { free(p); }\n'
                'static uint32_t m_dopen(const char *p, int32_t *fd) {\n'
                '    int idx = find_node(p); if (idx < 0 || !g_nodes[idx].is_dir) return FX_SAFE_FORMAT_MISSING;\n'
                '    for (int i = 0; i < 8; ++i) if (!g_dirs[i].open) {\n'
                '        g_dirs[i].open = 1; strcpy(g_dirs[i].dir, p); g_dirs[i].cursor = 0; *fd = i; return 0u;\n'
                '    }\n'
                '    return FX_SAFE_FORMAT_ERROR;\n'
                '}\n'
                'static uint32_t m_dnext(int32_t fd, void *entry) {\n'
                '    uint8_t *raw = (uint8_t *)entry; memset(raw, 0, 0x220u);\n'
                '    DirHandle *h = &g_dirs[fd]; size_t dlen = strlen(h->dir);\n'
                '    while (h->cursor < 64u) {\n'
                '        Node *nd = &g_nodes[h->cursor++];\n'
                '        if (!nd->used) continue;\n'
                '        if (strlen(nd->path) <= dlen + 1u || nd->path[dlen] != \'\\\\\') continue;\n'
                '        int match = 1;\n'
                '        for (size_t k = 0; k < dlen; ++k)\n'
                '            if (tolower((unsigned char)nd->path[k]) != tolower((unsigned char)h->dir[k])) { match = 0; break; }\n'
                '        if (!match) continue;\n'
                '        const char *child = nd->path + dlen + 1u;\n'
                '        if (strchr(child, \'\\\\\')) continue;\n'
                '        /* Populate UTF-16LE LFN (exFAT style) for long names and SFN for <= 12 chars. */\n'
                '        if (strlen(child) <= 12u) strcpy((char *)raw, child);\n'
                '        else { for (size_t k = 0; child[k]; ++k) raw[14u + k * 2u] = (uint8_t)child[k]; }\n'
                '        raw[0x20e] = nd->attr;\n'
                '        return 0u;\n'
                '    }\n'
                '    return FX_SAFE_FORMAT_DIR_END;\n'
                '}\n'
                'static uint32_t m_dclose(int32_t fd) { g_dirs[fd].open = 0; return 0u; }\n'
                'static uint32_t m_setattr(const char *p, uint32_t a) {\n'
                '    int idx = find_node(p); if (idx < 0) return FX_SAFE_FORMAT_MISSING;\n'
                '    if (g_fail_unlink_locked) return FX_SAFE_FORMAT_ERROR;\n'
                '    g_nodes[idx].attr = (uint8_t)((g_nodes[idx].attr & 0x10u) | (a & 0x27u));\n'
                '    return 0u;\n'
                '}\n'
                'static uint32_t m_unlink(const char *p) {\n'
                '    int idx = find_node(p); if (idx < 0 || g_nodes[idx].is_dir) return FX_SAFE_FORMAT_MISSING;\n'
                '    if (g_nodes[idx].attr & 0x01u) return UINT32_C(0x80001005);\n'
                '    g_nodes[idx].used = 0; return 0u;\n'
                '}\n'
                'static uint32_t m_rmdir(const char *p) {\n'
                '    int idx = find_node(p); if (idx < 0 || !g_nodes[idx].is_dir) return FX_SAFE_FORMAT_MISSING;\n'
                '    size_t len = strlen(p);\n'
                '    for (size_t i = 0; i < 64; ++i) if (g_nodes[i].used && strlen(g_nodes[i].path) > len &&\n'
                '        g_nodes[i].path[len] == \'\\\\\' && !strncmp(g_nodes[i].path, p, len)) return FX_SAFE_FORMAT_ERROR;\n'
                '    g_nodes[idx].used = 0; return 0u;\n'
                '}\n'
                'static uint32_t m_mkdir(const char *p) {\n'
                '    if (find_node(p) >= 0) return FX_SAFE_FORMAT_ERROR;\n'
                '    add_node(p, 1, 0u); return 0u;\n'
                '}\n'
                'static void seed_card(void) {\n'
                '    memset(g_nodes, 0, sizeof(g_nodes)); memset(g_dirs, 0, sizeof(g_dirs));\n'
                '    g_enabled = 1; g_fail_unlink_locked = 0;\n'
                '    add_node("A:\\\\FENESTRA", 1, 0u);\n'
                '    add_node("A:\\\\FENESTRA\\\\BOOT.BIN", 0, 0u);\n'
                '    add_node("A:\\\\FENESTRA\\\\PORTS", 1, 0u);\n'
                '    add_node("A:\\\\FENESTRA\\\\PORTS\\\\P_606D61.BIN", 0, 0u);\n'
                '    add_node("A:\\\\SAPPLED.BIN", 0, 0u);\n'
                '    add_node("A:\\\\DCIM", 1, 0u);\n'
                '    add_node("A:\\\\DCIM\\\\100NIKON", 1, 0u);\n'
                '    add_node("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF", 0, 0u);\n'
                '    add_node("A:\\\\DCIM\\\\100NIKON\\\\LOCKED.NEF", 0, 0x01u);\n'
                '    add_node("A:\\\\DCIM\\\\100NIKON\\\\long_exfat_video_clip_0001.MOV", 0, 0u);\n'
                '    add_node("A:\\\\CLIPDATA", 1, 0u);\n'
                '    add_node("A:\\\\CLIPDATA\\\\A001C001", 1, 0u);\n'
                '    add_node("A:\\\\CLIPDATA\\\\A001C001\\\\CLIP.R3D", 0, 0u);\n'
                '    add_node("A:\\\\MISC", 1, 0u);\n'
                '    add_node("A:\\\\MISC\\\\AUTPRINT.MRK", 0, 0u);\n'
                '}\n'
                'int main(void) {\n'
                '    static const char *const dirs[] = {"A:\\\\DCIM", "A:\\\\CLIPDATA", "A:\\\\MISC"};\n'
                '    FxSafeFormatIO io = {is_enabled, m_alloc, m_free, m_dopen, m_dnext, m_dclose,\n'
                '                         m_unlink, m_rmdir, m_mkdir, m_setattr, dirs, 3u};\n'
                '    /* Path allow/deny checks */\n'
                '    assert(!fx_safe_format_path_allowed("A:\\\\FENESTRA", dirs, 3u));\n'
                '    assert(!fx_safe_format_path_allowed("A:\\\\FENESTRA\\\\BOOT.BIN", dirs, 3u));\n'
                '    assert(!fx_safe_format_path_allowed("A:\\\\SAPPLED.BIN", dirs, 3u));\n'
                '    assert(!fx_safe_format_path_allowed("A:\\\\DCIM\\\\..\\\\FENESTRA\\\\BOOT.BIN", dirs, 3u));\n'
                '    assert(!fx_safe_format_path_allowed("B:\\\\DCIM\\\\DSC_0001.NEF", dirs, 3u));\n'
                '    assert(!fx_safe_format_path_allowed("A:\\\\CUSTOM\\\\data.bin", dirs, 3u));\n'
                '    assert(fx_safe_format_path_allowed("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF", dirs, 3u));\n'
                '    assert(fx_safe_format_path_allowed("A:\\\\CLIPDATA\\\\A001\\\\x.R3D", dirs, 3u));\n'
                '    /* 1. Intercept A: with FENESTRA -> wipe media, keep FENESTRA + SAPPLED.BIN + empty DCIM */\n'
                '    seed_card(); uint32_t st = 99u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == 0u);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\BOOT.BIN") >= 0);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\PORTS\\\\P_606D61.BIN") >= 0);\n'
                '    assert(find_node("A:\\\\SAPPLED.BIN") >= 0);\n'
                '    assert(find_node("A:\\\\DCIM") >= 0);\n'
                '    assert(find_node("A:\\\\DCIM\\\\100NIKON") < 0);\n'
                '    assert(find_node("A:\\\\CLIPDATA") < 0);\n'
                '    assert(find_node("A:\\\\MISC") < 0);\n'
                '    /* 2. Slot 1 B: passes straight through to stock format */\n'
                '    seed_card(); assert(fx_safe_format_handle(&io, "B:", &st) == 0);\n'
                '    assert(find_node("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") >= 0);\n'
                '    /* 3. Safe format = Off passes straight through to stock format */\n'
                '    seed_card(); g_enabled = 0; assert(fx_safe_format_handle(&io, "A:", &st) == 0);\n'
                '    assert(find_node("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") >= 0);\n'
                '    /* 4. Unpatched card (no A:\\FENESTRA) passes straight through to stock format */\n'
                '    seed_card(); g_nodes[find_node("A:\\\\FENESTRA")].used = 0;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 0);\n'
                '    /* 5. Unlink failure on A: with FENESTRA MUST NOT fall through to stock format */\n'
                '    seed_card(); g_fail_unlink_locked = 1; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st != 0u);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\BOOT.BIN") >= 0);\n'
                '    /* Confirm zero leaked directory handles */\n'
                '    for (int i = 0; i < 8; ++i) assert(!g_dirs[i].open);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'safe_fmt.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-I', 'include', 'src/card_safe_format.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)


if __name__ == '__main__':
    unittest.main()
