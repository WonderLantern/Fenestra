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
        build = None
        with tempfile.TemporaryDirectory(prefix='fs05-conflict-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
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
                '    (void)c; (void)f; uint32_t take = (uint32_t)sizeof(g_pkg);\n'
                '    if (cap < take) take = cap;\n'
                '    memcpy(out, g_pkg, take); *n = take; return FX_OK;\n'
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
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/module_manager.c', 'src/module.c', 'src/sha256.c',
                 'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                 'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/binding_store.c', 'src/services.c', 'src/slot_pool.c',
                 'src/capacity.c', 'src/accounting.c', 'src/ui_document.c', 'src/text_fit.c',
                 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_dist01_atomic_staging_leaves_no_partial_output(self):
        """Simulated mid-build failure cleans staging and leaves output path absent."""
        build = None
        with tempfile.TemporaryDirectory(prefix='dist-atomic-', dir=build) as tmp:
            base = Path(tmp)
            out = base / 'bundle'
            fake_fw = base / 'fw.bin'
            fake_fw.write_bytes(b'placeholder')
            core_dir_created = []

            def fake_core(dest):
                p = Path(dest)
                (p / 'FENESTRA').mkdir(parents=True)
                (p / 'FENESTRA/BOOT.BIN').write_bytes(b'FNB3' + bytes(24))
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
        build = None
        with tempfile.TemporaryDirectory(prefix='startup-reset-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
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
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/startup.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_rtos_binary_loader_op9_c_and_python(self):
        """Real C test of op=9 binary loader (INFO/ALLOC/PREPARE/FREE) + Python load_exec."""
        cc = _compiler()
        build = None
        with tempfile.TemporaryDirectory(prefix='rtos-bin-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#include "fenestra_native_rtos.h"\n'
                '#include "fenestra_nor_cpu_native.h"\n'
                '#include <assert.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'static FxRtos g_rtos;\n'
                'static FxPtp g_ptp;\n'
                'static uint32_t g_last_attr = 0u;\n'
                'static int g_fail_protect = 0;\n'
                'static int g_allocs = 0, g_frees = 0, g_prot_calls = 0, g_inv_calls = 0, g_attr_calls = 0;\n'
                'static uint32_t g_attr_first = 0x100u, g_attr_rest = 0x100u;\n'
                'static FxRtos *get_rtos(void) { return &g_rtos; }\n'
                'static FxPtp *get_ptp(void) { return &g_ptp; }\n'
                'static void dummy_cmd(const char *a, char *b) { (void)a; (void)b; }\n'
                'static int32_t dummy_fmt(char *a, uint64_t b, const char *c, const void *d) { (void)a;(void)b;(void)c;(void)d;return 0; }\n'
                'static int32_t dummy_create(const FxRtosNativeTask *t) { (void)t; return 1; }\n'
                'static int32_t dummy_resume(int32_t id) { (void)id; return 0; }\n'
                'static int32_t dummy_delay(uint32_t ms) { (void)ms; return 0; }\n'
                'static void *t_alloc(uint32_t n, uint32_t f) { (void)f; ++g_allocs; return malloc(n); }\n'
                'static void t_free(void *p) { ++g_frees; free(p); }\n'
                'static int32_t t_attr(uint64_t va, uint32_t *out) { (void)va; *out = (g_attr_calls++ == 0) ? g_attr_first : g_attr_rest; return 0; }\n'
                'static int32_t t_prot(uint64_t va, uint64_t n, uint32_t a) { (void)va;(void)n; ++g_prot_calls; if (g_fail_protect) return -1; g_last_attr = a; return 0; }\n'
                'static void t_inv(void) { ++g_inv_calls; }\n'
                'int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),\n'
                '    int32_t (*a)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {\n'
                '    (void)c;(void)t;(void)u;(void)a;(void)va;(void)out; return -1;\n'
                '}\n'
                'int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),\n'
                '    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),\n'
                '    uint64_t va, uint64_t bytes, uint32_t attr) {\n'
                '    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return -1;\n'
                '}\n'
                'const FxNativeRtosProfile fx_native_rtos_profile = {\n'
                '    .state = get_rtos, .ptp = get_ptp, .command = dummy_cmd, .format = dummy_fmt,\n'
                '    .create = dummy_create, .resume = dummy_resume, .delay = dummy_delay,\n'
                '    .allocate = t_alloc, .release = t_free,\n'
                '    .mmu_attributes = t_attr, .mmu_protect = t_prot, .mmu_invalidate = t_inv,\n'
                '};\n'
                'int main(void) {\n'
                '    uint8_t req[32], out[512]; uint32_t n = 0u;\n'
                '    /* INFO */\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_INFO);\n'
                '    assert(fx_rtos_request(req, 8u, out, &n) == FX_PTP_OK && n == 16u + FX_RTOS_BIN_SLOTS * 24u);\n'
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
                '    /* FREE retains slot as DIRTY and invalidates TLB if mmu_protect restore fails */\n'
                '    g_fail_protect = 1; int inv_before = g_inv_calls;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_UNSUPPORTED && g_frees == 0);\n'
                '    assert(g_rtos.binaries[slot].state == FX_RTOS_BIN_DIRTY && g_inv_calls == inv_before + 1);\n'
                '    /* FREE restores original attr (0x100) and releases */\n'
                '    g_fail_protect = 0;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_OK && (g_last_attr & 0xfffu) == 0x100u && g_frees == 1);\n'
                '    /* R5-T16: partial mmu_protect failure in PREPARE marks slot DIRTY so FREE MUST restore before release */\n'
                '    g_attr_calls = 0; g_attr_first = 0x100u; g_attr_rest = 0x100u;\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(req + 8, 16u);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_OK);\n'
                '    slot = fx_ptp_get32(out); g_fail_protect = 1; inv_before = g_inv_calls;\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_PREPARE);\n'
                '    fx_ptp_put32(req + 8, slot); fx_ptp_put32(req + 12, 0u); fx_ptp_put32(req + 16, 0u);\n'
                '    assert(fx_rtos_request(req, 20u, out, &n) == FX_PTP_UNSUPPORTED);\n'
                '    assert(g_rtos.binaries[slot].state == FX_RTOS_BIN_DIRTY && g_inv_calls == inv_before + 1);\n'
                '    int prot_before = g_prot_calls;\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_FREE); fx_ptp_put32(req + 8, slot);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_UNSUPPORTED && g_prot_calls == prot_before + 1 && g_frees == 1);\n'
                '    /* R5-T16: closed RTOS state rejects ALLOC, PREPARE, and FREE with FX_PTP_BUSY */\n'
                '    atomic_store(&g_rtos.closed, 1u);\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(req + 8, 16u);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_BUSY);\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_PREPARE);\n'
                '    fx_ptp_put32(req + 8, slot); fx_ptp_put32(req + 12, 0u); fx_ptp_put32(req + 16, 0u);\n'
                '    assert(fx_rtos_request(req, 20u, out, &n) == FX_PTP_BUSY);\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_FREE); fx_ptp_put32(req + 8, slot);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_BUSY);\n'
                '    atomic_store(&g_rtos.closed, 0u); g_fail_protect = 0; prot_before = g_prot_calls;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_OK && g_prot_calls == prot_before + 1 && g_frees == 2);\n'
                '    /* R5-T16: multi-page ALLOC rejects heterogeneous page attrs and read-only orig_attr */\n'
                '    g_attr_calls = 0; g_attr_first = 0x100u; g_attr_rest = 0x104u;\n'
                '    fx_ptp_put32(req, 9u); fx_ptp_put32(req + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(req + 8, 5000u);\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_UNSUPPORTED && g_frees == 3);\n'
                '    g_attr_calls = 0; g_attr_first = 0x101u; g_attr_rest = 0x101u;\n'
                '    assert(fx_rtos_request(req, 12u, out, &n) == FX_PTP_UNSUPPORTED && g_frees == 4);\n'
                '    assert(g_allocs == g_frees);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'rtos_bin.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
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

        # R5-T16: post-submit TimeoutError retains the slot; pre-submit prepare failure auto-frees it.
        class TimeoutClient(FakeClient):
            def query(self, code, data):
                op, = struct.unpack_from('<I', data, 0)
                if op == 5:
                    state['job'] = 8
                    state['phase'] = 2  # RUNNING
                    return struct.pack('<I', 8)
                return super().query(code, data)

        state.update(freed=False, phase=0, job=0)
        with self.assertRaises(TimeoutError):
            RtosDebug(TimeoutClient()).load_exec(img, entry_offset=0, timeout_ms=10)
        self.assertFalse(state['freed'])

        class FailPrepareClient(FakeClient):
            def query(self, code, data):
                op, = struct.unpack_from('<I', data, 0)
                if op == 9 and struct.unpack_from('<I', data, 4)[0] == 2:
                    raise RuntimeError('prepare failed')
                return super().query(code, data)

        state.update(freed=False, phase=0, job=0)
        with self.assertRaises(RuntimeError):
            RtosDebug(FailPrepareClient()).load_exec(img, entry_offset=0)
        self.assertTrue(state['freed'])

    def test_safe_format_card_preserves_fenestra_and_clears_media(self):
        """Safe Format wipes DCIM/CLIPDATA/MISC (incl. read-only locked files) & keeps FENESTRA + SAPPLED.BIN."""
        cc = _compiler()
        build = None
        with tempfile.TemporaryDirectory(prefix='safe-fmt-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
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
                'static uint32_t g_fenestra_open_rc = 0u;\n'
                'static int g_fenestra_bad_fd = 0;\n'
                'static uint32_t g_fenestra_close_rc = 0u;\n'
                'static uint32_t g_dcim_final_open_rc = 0u;\n'
                'static int g_dcim_final_bad_fd = 0;\n'
                'static uint32_t g_dcim_final_close_rc = 0u;\n'
                'static int g_dcim_opens = 0;\n'
                'static int g_inject_non_ascii_lfn = 0;\n'
                'static int g_inject_overlong_lfn = 0;\n'
                'static int g_inject_bad_sfn_good_lfn = 0;\n'
                'static int g_inject_bad_sfn_bad_lfn = 0;\n'
                'static int g_fenestra_fd = -1;\n'
                'static int g_dcim_final_fd = -1;\n'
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
                '    if (ci_eq(p, "A:\\\\FENESTRA")) {\n'
                '        if (g_fenestra_open_rc) return g_fenestra_open_rc;\n'
                '        if (g_fenestra_bad_fd) { *fd = -1; return 0u; }\n'
                '    }\n'
                '    int is_dcim = ci_eq(p, "A:\\\\DCIM");\n'
                '    if (is_dcim) ++g_dcim_opens;\n'
                '    if (is_dcim && g_dcim_opens == 2) {\n'
                '        if (g_dcim_final_open_rc) return g_dcim_final_open_rc;\n'
                '        if (g_dcim_final_bad_fd) { *fd = -1; return 0u; }\n'
                '    }\n'
                '    int idx = find_node(p); if (idx < 0 || !g_nodes[idx].is_dir) return FX_SAFE_FORMAT_MISSING;\n'
                '    for (int i = 0; i < 8; ++i) if (!g_dirs[i].open) {\n'
                '        g_dirs[i].open = 1; strcpy(g_dirs[i].dir, p); g_dirs[i].cursor = 0; *fd = i;\n'
                '        if (ci_eq(p, "A:\\\\FENESTRA")) g_fenestra_fd = i;\n'
                '        if (is_dcim && g_dcim_opens == 2) g_dcim_final_fd = i;\n'
                '        return 0u;\n'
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
                '        if (g_inject_non_ascii_lfn && ci_eq(child, "DSC_0001.NEF")) {\n'
                '            raw[14u] = 0x2du; raw[15u] = 0x4eu; /* U+4E2D non-ASCII LFN with empty SFN */\n'
                '        } else if (g_inject_overlong_lfn && ci_eq(child, "DSC_0001.NEF")) {\n'
                '            for (size_t k = 0; k < 70u; ++k) raw[14u + k * 2u] = (uint8_t)\'a\';\n'
                '        } else if (g_inject_bad_sfn_good_lfn && ci_eq(child, "DSC_0001.NEF")) {\n'
                '            raw[0] = 0xb0u; raw[1] = 0xa1u; raw[2] = 0u;\n'
                '            for (size_t k = 0; child[k]; ++k) raw[14u + k * 2u] = (uint8_t)child[k];\n'
                '        } else if (g_inject_bad_sfn_bad_lfn && ci_eq(child, "DSC_0001.NEF")) {\n'
                '            raw[0] = 0xb0u; raw[1] = 0xa1u; raw[2] = 0u;\n'
                '            raw[14u] = 0x2du; raw[15u] = 0x4eu;\n'
                '        } else if (strlen(child) <= 12u) strcpy((char *)raw, child);\n'
                '        else { for (size_t k = 0; child[k]; ++k) raw[14u + k * 2u] = (uint8_t)child[k]; }\n'
                '        raw[0x20e] = nd->attr;\n'
                '        return 0u;\n'
                '    }\n'
                '    return FX_SAFE_FORMAT_DIR_END;\n'
                '}\n'
                'static uint32_t m_dclose(int32_t fd) {\n'
                '    g_dirs[fd].open = 0;\n'
                '    if (fd == g_fenestra_fd) { g_fenestra_fd = -1; if (g_fenestra_close_rc) return g_fenestra_close_rc; }\n'
                '    if (fd == g_dcim_final_fd) { g_dcim_final_fd = -1; if (g_dcim_final_close_rc) return g_dcim_final_close_rc; }\n'
                '    return 0u;\n'
                '}\n'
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
                '    g_fenestra_open_rc = 0u; g_fenestra_bad_fd = 0; g_fenestra_close_rc = 0u;\n'
                '    g_dcim_final_open_rc = 0u; g_dcim_final_bad_fd = 0; g_dcim_final_close_rc = 0u;\n'
                '    g_dcim_opens = 0; g_inject_non_ascii_lfn = 0; g_inject_overlong_lfn = 0;\n'
                '    g_inject_bad_sfn_good_lfn = 0; g_inject_bad_sfn_bad_lfn = 0;\n'
                '    g_fenestra_fd = -1; g_dcim_final_fd = -1;\n'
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
                '                         m_unlink, m_rmdir, m_mkdir, m_setattr, dirs, 3u, \'A\'};\n'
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
                '    /* 6. R4-06 / T08: non-missing probe error, bad fd, or probe close error fails closed (NO stock format) */\n'
                '    seed_card(); g_fenestra_open_rc = FX_SAFE_FORMAT_ERROR; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);\n'
                '    seed_card(); g_fenestra_bad_fd = 1; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st != 0u);\n'
                '    seed_card(); g_fenestra_close_rc = UINT32_C(0x80002001); st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == UINT32_C(0x80002001));\n'
                '    assert(find_node("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") >= 0);\n'
                '    /* 7. R4-08 / T09: final DCIM open error, bad fd, or close error propagates (no false OK) */\n'
                '    seed_card(); g_dcim_final_open_rc = FX_SAFE_FORMAT_ERROR; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);\n'
                '    seed_card(); g_dcim_final_bad_fd = 1; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st != 0u);\n'
                '    seed_card(); g_dcim_final_close_rc = UINT32_C(0x80002002); st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == UINT32_C(0x80002002));\n'
                '    /* 8. R4-09 / T11: non-ASCII or >63-char LFN fails closed while preserving FENESTRA */\n'
                '    seed_card(); g_inject_non_ascii_lfn = 1; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st != 0u);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\BOOT.BIN") >= 0);\n'
                '    seed_card(); g_inject_overlong_lfn = 1; st = 0u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st != 0u);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\BOOT.BIN") >= 0);\n'
                '    /* 9. FS-10: non-ASCII OEM SFN falls back to valid ASCII UTF-16LE LFN; both invalid still fails closed */\n'
                '    seed_card(); g_inject_bad_sfn_good_lfn = 1; st = 99u;\n'
                '    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == 0u);\n'
                '    assert(find_node("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") < 0);\n'
                '    assert(find_node("A:\\\\FENESTRA\\\\BOOT.BIN") >= 0);\n'
                '    seed_card(); g_inject_bad_sfn_bad_lfn = 1; st = 0u;\n'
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
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/card_safe_format.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_r4_03_discovery_activation_isolation(self):
        """T05 / R4-03: fx_modules_discover_accounted isolates duplicates regardless of order and bad packages."""
        cc = _compiler()
        build = None
        fw_zr = bytes.fromhex(PROFILES['zr-c110']['module_identity'])
        fw_z9 = bytes.fromhex(PROFILES['z9-c532']['module_identity'])
        code = bytes.fromhex('c0035fd6') * 4
        good_pkg = _emit_package([(0, code, len(code), 5, 16)], [], 0, fw_zr, 0, entry_abi=1, explicit_stacks=False)
        foreign_pkg = _emit_package([(0, code, len(code), 5, 16)], [], 0, fw_z9, 0, entry_abi=1, explicit_stacks=False)
        corrupt_pkg = bytearray(good_pkg)
        corrupt_pkg[-1] ^= 0xff
        with tempfile.TemporaryDirectory(prefix='r4-disc-', dir=build) as tmp:
            folder = Path(tmp)
            p_good = folder / 'good.wlm'
            p_foreign = folder / 'foreign.wlm'
            p_corrupt = folder / 'corrupt.wlm'
            p_good.write_bytes(good_pkg)
            p_foreign.write_bytes(foreign_pkg)
            p_corrupt.write_bytes(bytes(corrupt_pkg))
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#include "fenestra_module.h"\n'
                '#include "fenestra_services.h"\n'
                '#include <assert.h>\n'
                '#include <stdio.h>\n'
                '#include <stdlib.h>\n'
                '#include <string.h>\n'
                'typedef struct { const char *name; const char *path; uint64_t bytes; } Entry;\n'
                'typedef struct { const Entry *items; uint32_t count, cursor; int open; FxResult read_err, close_err; } Dir;\n'
                'static size_t g_allocs = 0, g_frees = 0;\n'
                'static void *m_alloc(void *c, uint32_t n) { (void)c; ++g_allocs; return malloc(n); }\n'
                'static void m_free(void *c, void *p) { (void)c; if (p) ++g_frees; free(p); }\n'
                'static FxResult d_open(void *c) { Dir *d = c; d->cursor = 0u; d->open = 1; return FX_OK; }\n'
                'static FxResult d_next(void *c, FxModuleDirectoryEntry *out) {\n'
                '    Dir *d = c; if (d->cursor >= d->count) return FX_EMPTY;\n'
                '    memset(out, 0, sizeof(*out));\n'
                '    strncpy(out->name, d->items[d->cursor].name, 31u);\n'
                '    out->bytes = d->items[d->cursor].bytes; ++d->cursor; return FX_OK;\n'
                '}\n'
                'static FxResult d_close(void *c) { Dir *d = c; d->open = 0; return d->close_err; }\n'
                'static FxResult d_read(void *c, const char *name, uint8_t *buf, uint32_t cap, uint32_t *actual) {\n'
                '    Dir *d = c; if (d->read_err != FX_OK) return d->read_err;\n'
                '    for (uint32_t i = 0u; i < d->count; ++i) if (!strcmp(d->items[i].name, name)) {\n'
                '        FILE *f = fopen(d->items[i].path, "rb"); if (!f) return FX_IO;\n'
                '        size_t n = fread(buf, 1u, cap, f); fclose(f);\n'
                '        *actual = (uint32_t)n; return FX_OK;\n'
                '    }\n'
                '    return FX_EMPTY;\n'
                '}\n'
                'static void parse_hex(const char *s, uint8_t out[32]) {\n'
                '    for (int i = 0; i < 32; ++i) {\n'
                '        unsigned v = 0u; assert(sscanf(s + i * 2, "%2x", &v) == 1); out[i] = (uint8_t)v;\n'
                '    }\n'
                '}\n'
                'static uint64_t fsize(const char *p) {\n'
                '    FILE *f = fopen(p, "rb"); assert(f); fseek(f, 0, SEEK_END);\n'
                '    long n = ftell(f); fclose(f); assert(n > 0); return (uint64_t)n;\n'
                '}\n'
                'int main(int argc, char **argv) {\n'
                '    assert(argc == 5);\n'
                '    uint8_t fw[32]; parse_hex(argv[1], fw);\n'
                '    uint64_t sg = fsize(argv[2]), sf = fsize(argv[3]), sc = fsize(argv[4]);\n'
                '    FxIndexMemory mem = {0, m_alloc, m_free};\n'
                '    uint8_t scratch[16384];\n'
                '    /* 1. dup.wlm BEFORE dup.wlm.disabled + good.wlm -> ONLY good activates */\n'
                '    Entry e1[] = {{"dup.wlm", argv[2], sg}, {"good.wlm", argv[2], sg}, {"dup.wlm.disabled", argv[2], sg}};\n'
                '    Dir d1 = {e1, 3u, 0u, 0, FX_OK, FX_OK};\n'
                '    FxModuleDirectory io1 = {&d1, d_open, d_next, d_close, d_read};\n'
                '    FxModuleInventory inv = {0};\n'
                '    assert(fx_modules_discover(&io1, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);\n'
                '    assert(inv.count == 1u && !strcmp(inv.entries[0].id, "good"));\n'
                '    uint32_t slot = 99u;\n'
                '    assert(fx_module_index_find(&inv.index, "good", &slot) == FX_OK && slot == 0u);\n'
                '    assert(fx_module_index_find(&inv.index, "dup", &slot) == FX_EMPTY);\n'
                '    fx_modules_destroy(&inv);\n'
                '    /* 2. dup.wlm.disabled BEFORE dup.wlm + good.wlm -> ONLY good activates */\n'
                '    Entry e2[] = {{"dup.wlm.disabled", argv[2], sg}, {"dup.wlm", argv[2], sg}, {"good.wlm", argv[2], sg}};\n'
                '    Dir d2 = {e2, 3u, 0u, 0, FX_OK, FX_OK};\n'
                '    FxModuleDirectory io2 = {&d2, d_open, d_next, d_close, d_read};\n'
                '    assert(fx_modules_discover(&io2, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);\n'
                '    assert(inv.count == 1u && !strcmp(inv.entries[0].id, "good"));\n'
                '    fx_modules_destroy(&inv);\n'
                '    /* 3. Only conflicted pair -> FX_OK, count==0, cleanly freed inventory */\n'
                '    Entry e3[] = {{"dup.wlm", argv[2], sg}, {"dup.wlm.disabled", argv[2], sg}};\n'
                '    Dir d3 = {e3, 2u, 0u, 0, FX_OK, FX_OK};\n'
                '    FxModuleDirectory io3 = {&d3, d_open, d_next, d_close, d_read};\n'
                '    assert(fx_modules_discover(&io3, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);\n'
                '    assert(inv.count == 0u && inv.entries == NULL && inv.index.records == NULL);\n'
                '    /* 4. corrupt + foreign + oversized + good -> ONLY good activates */\n'
                '    Entry e4[] = {{"corrupt.wlm", argv[4], sc}, {"foreign.wlm", argv[3], sf}, {"tiny.wlm", argv[2], 16u}, {"good.wlm", argv[2], sg}};\n'
                '    Dir d4 = {e4, 4u, 0u, 0, FX_OK, FX_OK};\n'
                '    FxModuleDirectory io4 = {&d4, d_open, d_next, d_close, d_read};\n'
                '    assert(fx_modules_discover(&io4, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);\n'
                '    assert(inv.count == 1u && !strcmp(inv.entries[0].id, "good"));\n'
                '    fx_modules_destroy(&inv);\n'
                '    /* 5. Global read FX_IO aborts whole discovery */\n'
                '    Entry e5[] = {{"good.wlm", argv[2], sg}};\n'
                '    Dir d5 = {e5, 1u, 0u, 0, FX_IO, FX_OK};\n'
                '    FxModuleDirectory io5 = {&d5, d_open, d_next, d_close, d_read};\n'
                '    assert(fx_modules_discover(&io5, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_IO && inv.count == 0u);\n'
                '    /* 6. Global close FX_CLOSE aborts whole discovery */\n'
                '    Dir d6 = {e5, 1u, 0u, 0, FX_OK, FX_CLOSE};\n'
                '    FxModuleDirectory io6 = {&d6, d_open, d_next, d_close, d_read};\n'
                '    assert(fx_modules_discover(&io6, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_CLOSE && inv.count == 0u);\n'
                '    assert(g_allocs == g_frees);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'disc.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/module.c', 'src/services.c', 'src/sha256.c', 'src/memory.c',
                 str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run(
                [str(exe), PROFILES['zr-c110']['module_identity'], str(p_good), str(p_foreign), str(p_corrupt)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_r4_04_startup_service_reset_command(self):
        """T06 / R4-04: FX_START_RESET recovers dual-corrupt slots, ignores FX_IO, and preserves foreign records."""
        cc = _compiler()
        build = None
        with tempfile.TemporaryDirectory(prefix='r4-reset-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#include "fenestra_startup_service.h"\n'
                '#include <assert.h>\n'
                '#include <string.h>\n'
                'typedef struct { int present; uint8_t data[65]; uint32_t size; } Slot;\n'
                'static Slot g_slots[3];\n'
                'static FxResult g_force_read_err = FX_OK;\n'
                'static int g_removes = 0;\n'
                'static FxResult s_read(void *c, uint32_t id, uint8_t *out, uint32_t cap, uint32_t *n) {\n'
                '    (void)c; if (g_force_read_err != FX_OK) return g_force_read_err;\n'
                '    if (!g_slots[id].present) return FX_EMPTY;\n'
                '    uint32_t k = g_slots[id].size; if (k > cap) k = cap;\n'
                '    memcpy(out, g_slots[id].data, k); *n = k; return FX_OK;\n'
                '}\n'
                'static FxResult s_create(void *c, uint32_t id, const uint8_t *in, uint32_t n) {\n'
                '    (void)c; if (g_slots[id].present) return FX_INTEGRITY;\n'
                '    memcpy(g_slots[id].data, in, n); g_slots[id].size = n; g_slots[id].present = 1; return FX_OK;\n'
                '}\n'
                'static FxResult s_remove(void *c, uint32_t id) {\n'
                '    (void)c; ++g_removes; if (!g_slots[id].present) return FX_EMPTY;\n'
                '    g_slots[id].present = 0; g_slots[id].size = 0; return FX_OK;\n'
                '}\n'
                'static FxResult b_ok(void *c) { (void)c; return FX_OK; }\n'
                'static FxResult b_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }\n'
                'static uint64_t b_tok(void *c) { (void)c; return 42u; }\n'
                'int main(void) {\n'
                '    FxStartupBackend be = {0, b_ok, b_ok, b_stop, b_tok};\n'
                '    FxStartupIO io = {0, s_read, s_create, s_remove};\n'
                '    /* 1. Dual-corrupt slots -> FX_START_RESET recovers to READY with Auto=Off */\n'
                '    memset(g_slots, 0, sizeof(g_slots)); g_force_read_err = FX_OK; g_removes = 0;\n'
                '    g_slots[FX_STARTUP_CFG0].present = 1; g_slots[FX_STARTUP_CFG0].size = 64u;\n'
                '    memset(g_slots[FX_STARTUP_CFG0].data, 0xaa, 64u);\n'
                '    g_slots[FX_STARTUP_CFG1].present = 1; g_slots[FX_STARTUP_CFG1].size = 16u;\n'
                '    memset(g_slots[FX_STARTUP_CFG1].data, 0x55, 16u);\n'
                '    FxStartupService svc; fx_startup_service_init(&svc, 532u, be); svc.io = io;\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR && atomic_load(&svc.error) == (uint32_t)FX_INTEGRITY);\n'
                '    assert(fx_startup_service_request(&svc, FX_START_RESET) == FX_OK);\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(atomic_load(&svc.phase) == FX_STARTUP_READY && atomic_load(&svc.error) == (uint32_t)FX_OK);\n'
                '    assert(atomic_load(&svc.desired) == FX_STARTUP_DEMO && svc.automatic_attempted == 1u);\n'
                '    /* 2. Transient FX_IO error -> FX_START_RESET MUST NOT remove any slot */\n'
                '    g_force_read_err = FX_IO; g_removes = 0;\n'
                '    fx_startup_service_init(&svc, 532u, be); svc.io = io;\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR && atomic_load(&svc.error) == (uint32_t)FX_IO);\n'
                '    assert(fx_startup_service_request(&svc, FX_START_RESET) == FX_OK);\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(g_removes == 0 && atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR);\n'
                '    /* 3. Valid foreign-identity config slot -> FX_START_RESET refuses & keeps slot intact */\n'
                '    g_force_read_err = FX_OK; g_removes = 0;\n'
                '    uint8_t saved_cfg[64]; memcpy(saved_cfg, g_slots[FX_STARTUP_CFG0].data, 64u);\n'
                '    fx_startup_service_init(&svc, 110u, be); svc.io = io;\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR && atomic_load(&svc.error) == (uint32_t)FX_INTEGRITY);\n'
                '    assert(fx_startup_service_request(&svc, FX_START_RESET) == FX_OK);\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(g_removes == 0 && atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR);\n'
                '    assert(g_slots[FX_STARTUP_CFG0].present && !memcmp(g_slots[FX_STARTUP_CFG0].data, saved_cfg, 64u));\n'
                '    /* 4. Dual-corrupt config slots + valid foreign-identity boot flag -> FX_START_RESET refuses */\n'
                '    FxStartup foreign_arm; fx_startup_init_profile(&foreign_arm, 0, 532u);\n'
                '    assert(fx_startup_inspect(&foreign_arm, &io) == FX_OK);\n'
                '    assert(fx_startup_arm(&foreign_arm, &io, 99u) == FX_OK);\n'
                '    uint8_t saved_flag[64]; memcpy(saved_flag, g_slots[FX_STARTUP_FLAG].data, 64u);\n'
                '    memset(g_slots[FX_STARTUP_CFG0].data, 0xee, 64u);\n'
                '    g_removes = 0; fx_startup_service_init(&svc, 110u, be); svc.io = io;\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR && atomic_load(&svc.error) == (uint32_t)FX_INTEGRITY);\n'
                '    assert(fx_startup_service_request(&svc, FX_START_RESET) == FX_OK);\n'
                '    fx_startup_service_tick(&svc);\n'
                '    assert(g_removes == 0 && g_slots[FX_STARTUP_FLAG].present && !memcmp(g_slots[FX_STARTUP_FLAG].data, saved_flag, 64u));\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'svc_reset.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/startup.c', 'src/startup_files.c', 'src/startup_service.c', 'src/memory.c',
                 str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_abi01_host_c_differential_v1_to_v4(self):
        """T13 / ABI-01: Python validate_package() and C fx_module_inspect() agree across v1-v4 relocations."""
        cc = _compiler()
        build = None
        fw = bytes.fromhex(PROFILES['z9-c532']['module_identity'])
        code = bytes.fromhex('c0035fd6') * 4
        data = bytes(32)

        def make_v1_from_v2(pkg: bytes) -> bytes:
            b = bytearray(pkg)
            struct.pack_into('<I', b, 8, 1)  # version = 1
            struct.pack_into('<I', b, 116, 0)  # v1 clears entry_abi
            return bytes(b)

        def make_reloc_variant(base: bytes, mode: str) -> bytes:
            b = bytearray(base)
            rel_off = 128 + 2 * 24
            r0 = bytes(b[rel_off:rel_off + 16])
            r1 = bytes(b[rel_off + 16:rel_off + 32])
            if mode == 'desc':
                b[rel_off:rel_off + 32] = r1 + r0
            elif mode == 'dup':
                b[rel_off:rel_off + 32] = r0 + r0
            b[56:88] = hashlib.sha256(b[128:]).digest()
            return bytes(b)

        vectors = []
        for label, entry_abi, explicit_stacks, ns, us, to_v1 in (
            ('v1', 1, False, None, None, True),
            ('v2', 1, False, None, None, False),
            ('v3', 1, True, 65536, 65536, False),
            ('v4', 2, False, None, None, False),
        ):
            empty = _emit_package(
                [(0, code, len(code), 5, 16), (4096, data, len(data), 3, 16)],
                [], 0, fw, 0, entry_abi=entry_abi, explicit_stacks=explicit_stacks,
                native_stack_bytes=ns, user_stack_bytes=us,
            )
            sorted_pkg = _emit_package(
                [(0, code, len(code), 5, 16), (4096, data, len(data), 3, 16)],
                [(4096, 1, 0), (4104, 1, 4)], 0, fw, 0, entry_abi=entry_abi,
                explicit_stacks=explicit_stacks, native_stack_bytes=ns, user_stack_bytes=us,
            )
            if to_v1:
                empty = make_v1_from_v2(empty)
                sorted_pkg = make_v1_from_v2(sorted_pkg)
            vectors.append((f'{label}_empty', empty, True))
            vectors.append((f'{label}_sorted', sorted_pkg, True))
            vectors.append((f'{label}_desc', make_reloc_variant(sorted_pkg, 'desc'), False))
            vectors.append((f'{label}_dup', make_reloc_variant(sorted_pkg, 'dup'), False))

        with tempfile.TemporaryDirectory(prefix='abi01-diff-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'inspect.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#include "fenestra_module.h"\n'
                '#include "fenestra_services.h"\n'
                '#include <stdio.h>\n'
                '#include <stdlib.h>\n'
                'int main(int argc, char **argv) {\n'
                '    if (argc != 3) return 2;\n'
                '    uint8_t fw[32];\n'
                '    for (int i = 0; i < 32; ++i) { unsigned v = 0u; if (sscanf(argv[1] + i * 2, "%2x", &v) != 1) return 3; fw[i] = (uint8_t)v; }\n'
                '    FILE *f = fopen(argv[2], "rb"); if (!f) return 4;\n'
                '    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);\n'
                '    uint8_t *buf = malloc((size_t)n); if (!buf) { fclose(f); return 5; }\n'
                '    if ((long)fread(buf, 1u, (size_t)n, f) != n) { free(buf); fclose(f); return 6; }\n'
                '    fclose(f);\n'
                '    uint32_t entry = fx_module_header_entry(buf, (uint32_t)n);\n'
                '    uint32_t lim = (entry == FX_MODULE_ENTRY_NATIVE) ? FX_RESIDENT_IMAGE_LIMIT : FX_MODULE_MEMORY_LIMIT;\n'
                '    FxModule mod;\n'
                '    FxResult r = fx_module_inspect(buf, (uint32_t)n, fw, FX_SDK_CAPS, lim, &mod);\n'
                '    free(buf);\n'
                '    return r == FX_OK ? 0 : 1;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'inspect.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/module.c', 'src/sha256.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            fw_hex = PROFILES['z9-c532']['module_identity']
            for name, payload, expected_ok in vectors:
                p = folder / f'{name}.wlm'
                p.write_bytes(payload)
                try:
                    validate_package(payload, fw)
                    py_ok = True
                except ValueError:
                    py_ok = False
                c_run = subprocess.run([str(exe), fw_hex, str(p)], capture_output=True, text=True, timeout=10)
                c_ok = (c_run.returncode == 0)
                self.assertEqual(py_ok, c_ok, f'mismatch on {name}: py={py_ok} c={c_ok}')
                self.assertEqual(py_ok, expected_ok, f'unexpected verdict on {name}: got {py_ok}')

    def test_fs02_module_catalog_symmetry(self):
        """T12 / FS-02: open/rename/unlink/dirent translation is symmetric across exFAT and FAT32 .off."""
        cc = _compiler()
        build = None
        with tempfile.TemporaryDirectory(prefix='fs02-sym-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#define FX_PORT_SHIM_TEST 1\n'
                '#include "fenestra_port_card_shim.h"\n'
                '#include <assert.h>\n'
                '#include <ctype.h>\n'
                '#include <string.h>\n'
                'typedef struct { int used; char path[128]; } File;\n'
                'static File g_files[16];\n'
                'static int g_fat32_reject_lfn = 0;\n'
                'static int ci_eq(const char *a, const char *b) {\n'
                '    while (*a && *b) { if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return 0; ++a; ++b; }\n'
                '    return *a == *b;\n'
                '}\n'
                'static int is_disabled_lfn(const char *p) {\n'
                '    size_t n = strlen(p); return n > 13u && ci_eq(p + n - 13u, ".wlm.disabled");\n'
                '}\n'
                'static int find_f(const char *p) {\n'
                '    for (int i = 0; i < 16; ++i) if (g_files[i].used && ci_eq(g_files[i].path, p)) return i;\n'
                '    return -1;\n'
                '}\n'
                'static void add_f(const char *p) {\n'
                '    for (int i = 0; i < 16; ++i) if (!g_files[i].used) { g_files[i].used = 1; strcpy(g_files[i].path, p); return; }\n'
                '    assert(0);\n'
                '}\n'
                'int32_t fx_port_shim_test_open(const char *p, uint32_t f, uint32_t a) {\n'
                '    (void)f; (void)a;\n'
                '    if (g_fat32_reject_lfn && is_disabled_lfn(p)) return (int32_t)UINT32_C(0x80001001);\n'
                '    int i = find_f(p); return i >= 0 ? i : (int32_t)UINT32_C(0x80000010);\n'
                '}\n'
                'uint32_t fx_port_shim_test_unlink(const char *p) {\n'
                '    if (g_fat32_reject_lfn && is_disabled_lfn(p)) return UINT32_C(0x80001001);\n'
                '    int i = find_f(p); if (i < 0) return UINT32_C(0x80000010);\n'
                '    g_files[i].used = 0; return 0u;\n'
                '}\n'
                'uint32_t fx_port_shim_test_dir_open(const char *p, int32_t *fd) { (void)p; *fd = 0; return 0u; }\n'
                'uint32_t fx_port_shim_test_dir_next(int32_t fd, void *buf) { (void)fd; (void)buf; return UINT32_C(0x80000010); }\n'
                'uint32_t fx_port_shim_test_rename(const char *a, const char *b) {\n'
                '    if (g_fat32_reject_lfn && (is_disabled_lfn(a) || is_disabled_lfn(b))) return UINT32_C(0x80001001);\n'
                '    int i = find_f(a); if (i < 0) return UINT32_C(0x80000010);\n'
                '    if (find_f(b) >= 0) return UINT32_C(0x80001002);\n'
                '    strcpy(g_files[i].path, b); return 0u;\n'
                '}\n'
                'static void assert_lfn(const uint8_t *d, const char *expected) {\n'
                '    size_t n = strlen(expected);\n'
                '    for (size_t i = 0; i <= n; ++i) {\n'
                '        uint16_t ch = (uint16_t)(d[14u + i * 2u] | ((uint16_t)d[15u + i * 2u] << 8u));\n'
                '        assert(ch == (uint8_t)expected[i]);\n'
                '    }\n'
                '}\n'
                'int main(void) {\n'
                '    /* 1. FAT32 8.3 mode: disable -> open -> enable -> disable -> unlink via .OFF fallback */\n'
                '    memset(g_files, 0, sizeof(g_files)); g_fat32_reject_lfn = 1;\n'
                '    add_f("A:\\\\FENESTRA\\\\DEMO.WLM");\n'
                '    assert(fx_port_card_rename("A:\\\\FENESTRA\\\\demo.wlm", "A:\\\\FENESTRA\\\\demo.wlm.disabled") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\demo.off") >= 0);\n'
                '    assert(fx_port_card_open("A:\\\\FENESTRA\\\\demo.wlm.disabled", 0u, 0u) >= 0);\n'
                '    assert(fx_port_card_rename("A:\\\\FENESTRA\\\\demo.wlm.disabled", "A:\\\\FENESTRA\\\\demo.wlm") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\demo.wlm") >= 0);\n'
                '    assert(fx_port_card_rename("A:\\\\FENESTRA\\\\demo.wlm", "A:\\\\FENESTRA\\\\demo.wlm.disabled") == 0u);\n'
                '    assert(fx_port_card_unlink("A:\\\\FENESTRA\\\\demo.wlm.disabled") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\demo.off") < 0);\n'
                '    /* 2. exFAT mode: native .wlm.disabled works directly; legacy .off still opens/renames/unlinks */\n'
                '    memset(g_files, 0, sizeof(g_files)); g_fat32_reject_lfn = 0;\n'
                '    add_f("A:\\\\FENESTRA\\\\app.wlm");\n'
                '    add_f("A:\\\\FENESTRA\\\\legacy.off");\n'
                '    assert(fx_port_card_rename("A:\\\\FENESTRA\\\\app.wlm", "A:\\\\FENESTRA\\\\app.wlm.disabled") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\app.wlm.disabled") >= 0);\n'
                '    assert(fx_port_card_open("A:\\\\FENESTRA\\\\legacy.wlm.disabled", 0u, 0u) >= 0);\n'
                '    assert(fx_port_card_rename("A:\\\\FENESTRA\\\\legacy.wlm.disabled", "A:\\\\FENESTRA\\\\legacy.wlm") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\legacy.wlm") >= 0);\n'
                '    add_f("A:\\\\FENESTRA\\\\drop.off");\n'
                '    assert(fx_port_card_unlink("A:\\\\FENESTRA\\\\drop.wlm.disabled") == 0u);\n'
                '    assert(find_f("A:\\\\FENESTRA\\\\drop.off") < 0);\n'
                '    /* 3. Outside A:\\FENESTRA\\ (or Slot 1 B:) MUST NOT translate to .off */\n'
                '    add_f("A:\\\\USER\\\\note.off");\n'
                '    add_f("B:\\\\FENESTRA\\\\demo.off");\n'
                '    add_f("A:\\\\FENESTRA\\\\SUB\\\\deep.off");\n'
                '    assert(fx_port_card_open("A:\\\\USER\\\\note.wlm.disabled", 0u, 0u) < 0);\n'
                '    assert(fx_port_card_open("B:\\\\FENESTRA\\\\demo.wlm.disabled", 0u, 0u) < 0);\n'
                '    assert(fx_port_card_open("A:\\\\FENESTRA\\\\SUB\\\\deep.wlm.disabled", 0u, 0u) < 0);\n'
                '    assert(fx_port_card_unlink("A:\\\\USER\\\\note.wlm.disabled") == UINT32_C(0x80000010));\n'
                '    assert(find_f("A:\\\\USER\\\\note.off") >= 0);\n'
                '    /* 4. Directory entry translation for both SFN DEMO.OFF and UTF-16LE LFN longmod.off */\n'
                '    uint8_t sfn[128] = {0}; strcpy((char *)sfn, "DEMO.OFF");\n'
                '    fx_port_translate_module_dirent(sfn); assert_lfn(sfn, "demo.wlm.disabled");\n'
                '    uint8_t lfn[128] = {0}; const char *nm = "LongMod.OFF";\n'
                '    for (size_t i = 0; nm[i]; ++i) lfn[14u + i * 2u] = (uint8_t)nm[i];\n'
                '    fx_port_translate_module_dirent(lfn); assert_lfn(lfn, "longmod.wlm.disabled");\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'fs02.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_r6_audio_lifecycle_and_query_fault_isolation(self):
        """AUDIO-01 / AUDIO-02: reject unpaired audio callbacks and allow STOP/CLOSE when query() fails."""
        cc = _compiler()
        build = None
        with tempfile.TemporaryDirectory(prefix='r6-audio-', dir=build) as tmp:
            folder = Path(tmp)
            src = folder / 'fixture.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#include "fenestra_audio.h"\n'
                '#include <assert.h>\n'
                '#include <string.h>\n'
                'static int g_fail_query = 0, g_stopped = 0, g_closed = 0;\n'
                'static uint8_t g_stream_buf[256];\n'
                'static FxResult a_query(void *c, FxAudioInfo *info) {\n'
                '    (void)c; if (g_fail_query) return FX_IO;\n'
                '    info->formats = 1u << FX_AUDIO_S16; info->directions = FX_AUDIO_PLAYBACK;\n'
                '    info->channels_max = 2u; info->rate_min = 48000u; info->rate_max = 48000u;\n'
                '    info->period_min = 16u; info->period_max = 64u; return FX_OK;\n'
                '}\n'
                'static FxResult a_open(void *c, const FxAudioOpen *p, FxStream *s) { (void)c; (void)p; (void)s; return FX_OK; }\n'
                'static FxResult a_start(void *c) { (void)c; return FX_OK; }\n'
                'static FxResult a_stop(void *c) { (void)c; ++g_stopped; return FX_OK; }\n'
                'static FxResult a_close(void *c) { (void)c; ++g_closed; return FX_OK; }\n'
                'static FxResult a_status(void *c, FxAudioStatus *st) { (void)c; (void)st; return FX_OK; }\n'
                'static FxResult a_lookup(void *c, uint64_t h, FxStreamInfo *out) {\n'
                '    (void)c; (void)h; memset(out, 0, sizeof(*out));\n'
                '    out->owner = 1u; out->generation = 7u; out->payload = sizeof(g_stream_buf);\n'
                '    out->address = (uintptr_t)g_stream_buf; return FX_OK;\n'
                '}\n'
                'int main(void) {\n'
                '    FxProviderClient owner = {.owner = 1u, .generation = 7u};\n'
                '    FxServiceReply reply = {0};\n'
                '    /* AUDIO-02: unpaired lifecycle callback sets rejected with FX_ARGUMENT */\n'
                '    FxAudioDriver bad[] = {\n'
                '        {.query = a_query, .open = a_open},\n'
                '        {.query = a_query, .close = a_close},\n'
                '        {.query = a_query, .open = a_open, .close = a_close, .start = a_start},\n'
                '        {.query = a_query, .start = a_start, .stop = a_stop},\n'
                '        {.query = a_query, .stop = a_stop},\n'
                '    };\n'
                '    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {\n'
                '        FxAudioDevice dev = {.driver = bad[i]};\n'
                '        assert(fx_audio_provider(&dev, &owner, FX_AUDIO_QUERY, NULL, 0u, &reply) == FX_ARGUMENT);\n'
                '    }\n'
                '    /* AUDIO-01: faulted query() after OPEN/START MUST NOT block STATUS, STOP, or CLOSE */\n'
                '    FxAudioDevice dev = {\n'
                '        .driver = {.query = a_query, .open = a_open, .start = a_start, .stop = a_stop, .close = a_close, .status = a_status},\n'
                '        .stream_lookup = a_lookup,\n'
                '    };\n'
                '    FxAudioOpen req = {.stream = 1u, .direction = FX_AUDIO_PLAYBACK,\n'
                '                       .format = {.format = FX_AUDIO_S16, .channels = 2u, .rate = 48000u, .period_frames = 16u}};\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_OPEN, &req, sizeof(req), &reply) == FX_OK);\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_START, NULL, 0u, &reply) == FX_OK);\n'
                '    g_fail_query = 1;\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_QUERY, NULL, 0u, &reply) == FX_IO);\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_STATUS, NULL, 0u, &reply) == FX_OK);\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_STOP, NULL, 0u, &reply) == FX_OK && g_stopped == 1);\n'
                '    assert(fx_audio_provider(&dev, &owner, FX_AUDIO_CLOSE, NULL, 0u, &reply) == FX_OK && g_closed == 1);\n'
                '    assert(dev.owner == 0u && dev.state == FX_AUDIO_IDLE);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            exe = folder / 'audio_r6.exe'
            comp = subprocess.run(
                [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                 '-D_CRT_SECURE_NO_WARNINGS',
                 '-I', 'include', 'src/audio.c', 'src/memory.c', str(src), '-o', str(exe)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_r6_build_tools_staging_and_validation(self):
        """BUILD-01/02/04/05/07/09: staging cleanup on failure, reserved Windows IDs, and PROFILES sync."""
        import build_sdk_module
        import export_sdk
        build = None
        with tempfile.TemporaryDirectory(prefix='r6-tools-', dir=build) as tmp:
            folder = Path(tmp)
            # BUILD-04: export_sdk leaves neither destination nor staging dir behind on mid-export write failure.
            sdk_out = folder / 'sdk'
            orig_write = Path.write_text
            def boom_inventory(self, *a, **kw):
                if self.name == 'SDK-INVENTORY.json':
                    raise OSError('disk full')
                return orig_write(self, *a, **kw)
            with mock.patch.object(Path, 'write_text', boom_inventory):
                with self.assertRaises(OSError):
                    export_sdk.export(sdk_out)
            self.assertFalse(sdk_out.exists())
            self.assertEqual(list(folder.iterdir()), [])
            # Retry on the exact same path succeeds cleanly.
            res = export_sdk.export(sdk_out)
            self.assertTrue((sdk_out / 'SDK-INVENTORY.json').is_file())
            self.assertGreater(len(res['files']), 10)

            # BUILD-02/05/07/09: bad args and compile failures never leave output-dir or stage behind.
            bad_c = folder / 'bad.c'
            bad_c.write_text('int broken( { return ; }\n', encoding='ascii')
            mod_out = folder / 'mod-out'
            for reserved in ('con', 'nul', 'com1', 'lpt9'):
                with self.assertRaises(ValueError):
                    build_sdk_module.main([str(bad_c), '--id', reserved, '--output-dir', str(mod_out)])
                self.assertFalse(mod_out.exists())
            with self.assertRaises(ValueError):
                build_sdk_module.main([str(bad_c), '--id', 'okmod', '--optional', '-1', '--output-dir', str(mod_out)])
            self.assertFalse(mod_out.exists())
            with self.assertRaises(ValueError):
                build_sdk_module.main([str(bad_c), '--id', 'okmod', '--optional', '0x10000000000000000', '--output-dir', str(mod_out)])
            self.assertFalse(mod_out.exists())
            with self.assertRaises(SystemExit):
                build_sdk_module.main([str(bad_c), '--id', 'okmod', '--timeout', '0', '--output-dir', str(mod_out)])
            self.assertFalse(mod_out.exists())
            with self.assertRaises(SystemExit):
                build_sdk_module.main([str(bad_c), '--id', 'okmod', '--native', '--user-stack-bytes', '4096', '--output-dir', str(mod_out)])
            self.assertFalse(mod_out.exists())
            if shutil.which('clang') and shutil.which('ld.lld'):
                with self.assertRaises(subprocess.CalledProcessError):
                    build_sdk_module.main([str(bad_c), '--id', 'okmod', '--output-dir', str(mod_out)])
                self.assertFalse(mod_out.exists())
                self.assertFalse(any(p.name.startswith('.mod-out.stage-') for p in folder.iterdir()))

        # BUILD-01: no hardcoded ('zr-c110', 'z9-c532') choices remain in fenestra.py or host/pack_module.py.
        for rel in ('fenestra.py', 'host/pack_module.py'):
            self.assertNotIn("choices=('zr-c110', 'z9-c532')", (ROOT / rel).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
