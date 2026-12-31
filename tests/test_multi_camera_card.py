"""Verify per-firmware multi-camera card file naming, portable EL0 .wlm modules, and foreign .wlm coexistence."""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

from export_sdk import export
from module_header import PORTABLE_IDENTITY, validate_package
from pack_module import _emit_package
from platform_profiles import (
    FENESTRA_RELEASE,
    FENESTRA_VERSION,
    PORTABLE_MODULE_IDENTITY,
    PROFILES,
    boot_filename,
    firmware_tag,
    port_target_tag,
    validate_unique_firmware_tags,
)

FX_SDK_NATIVE = 1 << 19
FX_SDK_MENU = 1 << 20


def _make_wlm(firmware: bytes, code: bytes, *, required: int, entry_abi: int = 1) -> bytes:
    return _emit_package(
        [(0, code, len(code), 5, 16)],
        [],
        0,
        firmware,
        required,
        entry_abi=entry_abi,
        explicit_stacks=False,
    )


class MultiCameraCardTests(unittest.TestCase):
    def test_per_firmware_tag_card_naming(self):
        zr_sha = PROFILES['zr-c110']['sha256']
        z9_sha = PROFILES['z9-c532']['sha256']
        z63_sha = PROFILES['z63-c201']['sha256']
        self.assertEqual(firmware_tag(zr_sha), '606D61')
        self.assertEqual(firmware_tag(z9_sha), '6380DE')
        self.assertEqual(firmware_tag(z63_sha), 'D78E4D')
        # Single shared byte-identical Core on slot 0 (BOOT-03).
        self.assertEqual(boot_filename(zr_sha), 'BOOT.BIN')
        self.assertEqual(boot_filename(z9_sha), 'BOOT.BIN')
        self.assertEqual(boot_filename(z63_sha), 'BOOT.BIN')
        self.assertEqual(port_target_tag('zr-c110', zr_sha), 'P_606D61')
        self.assertEqual(port_target_tag('z9-c532', z9_sha), 'P_6380DE')
        self.assertEqual(port_target_tag('z63-c201', z63_sha), 'P_D78E4D')
        # Tag uniqueness validation across profiles (DIST-03).
        tags = validate_unique_firmware_tags()
        self.assertEqual(set(tags.keys()), {'606D61', '3816AE', '6380DE', '21EE53', 'D78E4D'})
        with self.assertRaises(ValueError):
            validate_unique_firmware_tags({
                'cam-a': {'sha256': 'abcdef' + '0' * 58},
                'cam-b': {'sha256': 'abcdef' + '1' * 58},
            })
        for name in (
            boot_filename(zr_sha),
            port_target_tag('zr-c110', zr_sha) + '.BIN',
            port_target_tag('z9-c532', z9_sha) + '.BIN',
            port_target_tag('z63-c201', z63_sha) + '.BIN',
        ):
            stem, ext = name.split('.')
            self.assertLessEqual(len(stem), 8, name)
            self.assertLessEqual(len(ext), 3, name)
        self.assertEqual(
            hashlib.sha256(b'fenestra.portable-sdk/v1').hexdigest(),
            PORTABLE_MODULE_IDENTITY,
        )
        self.assertEqual(PORTABLE_IDENTITY, bytes.fromhex(PORTABLE_MODULE_IDENTITY))

    def test_portable_sdk_module_build_and_privilege_rejection(self):
        if not shutil.which('clang') or not shutil.which('ld.lld'):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang + ld.lld required')
            self.skipTest('LLVM clang + ld.lld required')
        with tempfile.TemporaryDirectory(prefix='fenestra-portable-sdk-') as tmp:
            root = Path(tmp)
            sdk = root / 'sdk'
            export(sdk)
            src = root / 'app.c'
            src.write_text(
                '#include "fenestra_sdk.h"\n'
                'static FxSdkClient client;\n'
                'int fenestra_module_entry(const FxServiceModule *api) {\n'
                '    if (!api) return -1;\n'
                '    (void)client;\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8',
            )
            out_dir = root / 'out'
            res = subprocess.run(
                [sys.executable, '-B', str(sdk / 'build_module.py'), str(src), '--portable',
                 '--required', hex(FX_SDK_MENU), '--id', 'shared_app', '--output-dir', str(out_dir)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            blob = (out_dir / 'shared_app.wlm').read_bytes()
            # Portable EL0 module validates against ZR, Z9, and Z6III target identities.
            for target in ('zr-c110', 'z9-c532', 'z63-c201'):
                target_id = bytes.fromhex(PROFILES[target]['module_identity'])
                info = validate_package(blob, target_id)
                self.assertEqual(info['entry_abi'], 1)
                self.assertEqual(info['required'], FX_SDK_MENU)

            # Reject --portable combined with --native.
            bad_native = subprocess.run(
                [sys.executable, '-B', str(sdk / 'build_module.py'), str(src), '--portable', '--native',
                 '--id', 'bad_nat', '--output-dir', str(root / 'bad1')],
                capture_output=True, text=True, timeout=60,
            )
            self.assertNotEqual(bad_native.returncode, 0)

            # Reject --portable if --required requests FX_SDK_NATIVE capability.
            bad_cap = subprocess.run(
                [sys.executable, '-B', str(sdk / 'build_module.py'), str(src), '--portable',
                 '--required', hex(FX_SDK_NATIVE), '--id', 'priv_app', '--output-dir', str(root / 'bad2')],
                capture_output=True, text=True, timeout=60,
            )
            self.assertNotEqual(bad_cap.returncode, 0)

    def test_shared_card_discovery_coexistence_and_fail_closed(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        with tempfile.TemporaryDirectory(prefix='multi-cam-card-') as tmp:
            d = Path(tmp)
            zr_hex = PROFILES['zr-c110']['module_identity']
            z9_hex = PROFILES['z9-c532']['module_identity']
            zr_id = bytes.fromhex(zr_hex)
            z9_id = bytes.fromhex(z9_hex)

            code = struct.pack('<2I', 0xD2800000, 0xD65F03C0)  # mov x0, #0; ret
            zr_wlm = d / 'zr_mod.wlm'
            zr_wlm.write_bytes(_make_wlm(zr_id, code, required=FX_SDK_NATIVE, entry_abi=1))

            z9_wlm = d / 'z9_mod.wlm'
            z9_wlm.write_bytes(_make_wlm(z9_id, code, required=FX_SDK_NATIVE, entry_abi=1))

            portable_wlm = d / 'shared_app.wlm'
            portable_wlm.write_bytes(_make_wlm(PORTABLE_IDENTITY, code, required=FX_SDK_MENU, entry_abi=1))

            # Forged portable package claiming FX_SDK_NATIVE (must NOT be silently skipped!).
            forged_wlm = d / 'forged_port.wlm'
            forged_wlm.write_bytes(_make_wlm(PORTABLE_IDENTITY, code, required=FX_SDK_NATIVE, entry_abi=1))
            with self.assertRaises(ValueError):
                validate_package(forged_wlm.read_bytes(), zr_id)

            # Corrupt local ZR package (body byte flipped -> digest mismatch).
            corrupt_bytes = bytearray(_make_wlm(zr_id, code, required=FX_SDK_MENU, entry_abi=1))
            corrupt_bytes[-1] ^= 0xFF
            corrupt_wlm = d / 'corrupt_zr.wlm'
            corrupt_wlm.write_bytes(bytes(corrupt_bytes))

            exe = d / 'multi_cam_fixture.exe'
            cmd = [
                compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-D_CRT_SECURE_NO_WARNINGS',
                '-I', 'include', 'src/module.c', 'src/services.c', 'src/sha256.c', 'src/memory.c',
                'tests/multi_camera_card_fixture.c', '-o', str(exe),
            ]
            built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run(
                [str(exe), zr_hex, z9_hex, str(zr_wlm), str(z9_wlm),
                 str(portable_wlm), str(forged_wlm), str(corrupt_wlm)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_port_card_shim_drive_and_fat32_83_translation(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        with tempfile.TemporaryDirectory(prefix='port-card-shim-') as tmp:
            d = Path(tmp)
            src = d / 'shim_test.c'
            src.write_text(
                '#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n'
                '#define FX_PORT_SHIM_TEST 1\n'
                '#include "fenestra_port_card_shim.h"\n'
                '#include <stdio.h>\n'
                '#include <string.h>\n'
                'static char g_last_open[128];\n'
                'static char g_last_unlink[128];\n'
                'static char g_last_dir[128];\n'
                'static char g_last_ren_from[128];\n'
                'static char g_last_ren_to[128];\n'
                'static int g_fat32 = 0;\n'
                'static uint8_t g_next_entry[0x220];\n'
                'int32_t fx_port_shim_test_open(const char *p, uint32_t f, uint32_t a) {\n'
                '    (void)f; (void)a;\n'
                '    snprintf(g_last_open, sizeof(g_last_open), "%s", p);\n'
                '    if (g_fat32 && strstr(p, ".wlm.disabled")) return (int32_t)UINT32_C(0x80001001);\n'
                '    if (strstr(p, "demo.off")) return 7;\n'
                '    if (strstr(p, "demo.wlm")) return 3;\n'
                '    return (int32_t)UINT32_C(0x80000010);\n'
                '}\n'
                'uint32_t fx_port_shim_test_unlink(const char *p) {\n'
                '    snprintf(g_last_unlink, sizeof(g_last_unlink), "%s", p);\n'
                '    if (g_fat32 && strstr(p, ".wlm.disabled")) return UINT32_C(0x80001001);\n'
                '    if (!g_fat32 && strstr(p, ".wlm.disabled")) return UINT32_C(0x80000010);\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t fx_port_shim_test_dir_open(const char *p, int32_t *fd) {\n'
                '    snprintf(g_last_dir, sizeof(g_last_dir), "%s", p);\n'
                '    *fd = 5;\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t fx_port_shim_test_dir_next(int32_t fd, void *buf) {\n'
                '    (void)fd;\n'
                '    memcpy(buf, g_next_entry, sizeof(g_next_entry));\n'
                '    return 0u;\n'
                '}\n'
                'uint32_t fx_port_shim_test_rename(const char *a, const char *b) {\n'
                '    snprintf(g_last_ren_from, sizeof(g_last_ren_from), "%s", a);\n'
                '    snprintf(g_last_ren_to, sizeof(g_last_ren_to), "%s", b);\n'
                '    if (g_fat32 && (strstr(a, ".wlm.disabled") || strstr(b, ".wlm.disabled")))\n'
                '        return UINT32_C(0x80001001);\n'
                '    if (!g_fat32 && strstr(a, ".wlm.disabled")) return UINT32_C(0x80000010);\n'
                '    return 0u;\n'
                '}\n'
                'int main(void) {\n'
                '    int32_t fd = -1;\n'
                '    /* Slot 0 exclusive (FS-03): active drive is fixed to A:. */\n'
                '    if (fx_port_active_drive() != \'A\') return 1;\n'
                '    if (fx_port_card_open("A:\\\\FENESTRA\\\\demo.wlm", 0u, 0u) != 3) return 2;\n'
                '    if (strcmp(g_last_open, "A:\\\\FENESTRA\\\\demo.wlm") != 0) return 3;\n'
                '    if (fx_port_card_unlink("A:\\\\FENESTRA\\\\B_606D61.FLG") != 0u) return 4;\n'
                '    if (strcmp(g_last_unlink, "A:\\\\FENESTRA\\\\B_606D61.FLG") != 0) return 5;\n'
                '    if (fx_port_card_dir_open("A:\\\\FENESTRA", &fd) != 0u || fd != 5) return 6;\n'
                '    if (strcmp(g_last_dir, "A:\\\\FENESTRA") != 0) return 7;\n'
                '    /* Explicit B: stays B: (ordinary dual-card I/O never rewritten). */\n'
                '    (void)fx_port_card_open("B:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF", 0u, 0u);\n'
                '    if (strcmp(g_last_open, "B:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") != 0) return 8;\n'
                '    /* FAT32 .wlm.disabled <-> .off symmetry across open, rename, AND unlink (FS-02). */\n'
                '    g_fat32 = 1;\n'
                '    if (fx_port_card_open("A:\\\\FENESTRA\\\\demo.wlm.disabled", 0u, 0u) != 7) return 9;\n'
                '    if (strcmp(g_last_open, "A:\\\\FENESTRA\\\\demo.off") != 0) return 10;\n'
                '    if (fx_port_card_rename("A:\\\\FENESTRA\\\\demo.wlm", "A:\\\\FENESTRA\\\\demo.wlm.disabled") != 0u) return 11;\n'
                '    if (strcmp(g_last_ren_from, "A:\\\\FENESTRA\\\\demo.wlm") != 0 ||\n'
                '        strcmp(g_last_ren_to, "A:\\\\FENESTRA\\\\demo.off") != 0) return 12;\n'
                '    if (fx_port_card_unlink("A:\\\\FENESTRA\\\\demo.wlm.disabled") != 0u) return 22;\n'
                '    if (strcmp(g_last_unlink, "A:\\\\FENESTRA\\\\demo.off") != 0) return 23;\n'
                '    g_fat32 = 0;\n'
                '    if (fx_port_card_rename("A:\\\\FENESTRA\\\\demo.wlm.disabled", "A:\\\\FENESTRA\\\\demo.wlm") != 0u) return 13;\n'
                '    if (strcmp(g_last_ren_from, "A:\\\\FENESTRA\\\\demo.off") != 0 ||\n'
                '        strcmp(g_last_ren_to, "A:\\\\FENESTRA\\\\demo.wlm") != 0) return 14;\n'
                '    if (fx_port_card_unlink("A:\\\\FENESTRA\\\\demo.wlm.disabled") != 0u) return 24;\n'
                '    if (strcmp(g_last_unlink, "A:\\\\FENESTRA\\\\demo.off") != 0) return 25;\n'
                '    /* Non-A:\\FENESTRA paths and subdirectories never rewrite .wlm.disabled -> .off (FS-01). */\n'
                '    g_fat32 = 1;\n'
                '    (void)fx_port_card_open("A:\\\\DATA\\\\foo.wlm.disabled", 0u, 0u);\n'
                '    if (strcmp(g_last_open, "A:\\\\DATA\\\\foo.wlm.disabled") != 0) return 26;\n'
                '    (void)fx_port_card_open("A:\\\\FENESTRA\\\\SUB\\\\foo.wlm.disabled", 0u, 0u);\n'
                '    if (strcmp(g_last_open, "A:\\\\FENESTRA\\\\SUB\\\\foo.wlm.disabled") != 0) return 27;\n'
                '    (void)fx_port_card_unlink("B:\\\\FENESTRA\\\\foo.wlm.disabled");\n'
                '    if (strcmp(g_last_unlink, "B:\\\\FENESTRA\\\\foo.wlm.disabled") != 0) return 28;\n'
                '    memset(g_next_entry, 0, sizeof(g_next_entry));\n'
                '    strcpy((char *)g_next_entry, "DEMO.WLM");\n'
                '    uint8_t out[0x220];\n'
                '    if (fx_port_card_dir_next(5, out) != 0u) return 15;\n'
                '    if (strcmp((char *)out, "demo.wlm") != 0 || out[14] != 0u) return 16;\n'
                '    memset(g_next_entry, 0, sizeof(g_next_entry));\n'
                '    strcpy((char *)g_next_entry, "DEMO.OFF");\n'
                '    if (fx_port_card_dir_next(5, out) != 0u) return 17;\n'
                '    const char *exp = "demo.wlm.disabled";\n'
                '    for (size_t i = 0; i <= strlen(exp); ++i) {\n'
                '        if (out[14u + i * 2u] != (uint8_t)exp[i] || out[15u + i * 2u] != 0u) return 18;\n'
                '    }\n'
                '    (void)fx_port_card_open("A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF", 0u, 0u);\n'
                '    if (strcmp(g_last_open, "A:\\\\DCIM\\\\100NIKON\\\\DSC_0001.NEF") != 0) return 19;\n'
                '    /* UTF-16LE LFN foo.off must also translate to foo.wlm.disabled. */\n'
                '    memset(g_next_entry, 0, sizeof(g_next_entry));\n'
                '    const char *lfn_off = "foo.off";\n'
                '    for (size_t i = 0; i <= strlen(lfn_off); ++i) g_next_entry[14u + i * 2u] = (uint8_t)lfn_off[i];\n'
                '    if (fx_port_card_dir_next(5, out) != 0u) return 20;\n'
                '    const char *lfn_exp = "foo.wlm.disabled";\n'
                '    for (size_t i = 0; i <= strlen(lfn_exp); ++i) {\n'
                '        if (out[14u + i * 2u] != (uint8_t)lfn_exp[i] || out[15u + i * 2u] != 0u) return 21;\n'
                '    }\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8',
            )
            exe = d / 'shim_test.exe'
            cmd = [
                compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-D_CRT_SECURE_NO_WARNINGS',
                '-I', 'include', str(src), '-o', str(exe),
            ]
            built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_v1_0_cli_version_and_export_sdk(self):
        self.assertEqual(FENESTRA_VERSION, '1.0.0')
        self.assertEqual(FENESTRA_RELEASE, 'v1.0')
        ver = subprocess.run(
            [sys.executable, '-B', str(ROOT / 'fenestra.py'), '--version'],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
        self.assertIn('Fenestra 1.0.0 (v1.0)', ver.stdout + ver.stderr)
        with tempfile.TemporaryDirectory(prefix='fenestra-sdk-cli-') as tmp:
            out = Path(tmp) / 'sdk'
            res = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'fenestra.py'), 'export-sdk', '--output', str(out)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertTrue((out / 'include' / 'fenestra_version.h').is_file())
            inv = __import__('json').loads((out / 'SDK-INVENTORY.json').read_text(encoding='utf-8'))
            self.assertEqual(inv['version'], '1.0.0')


if __name__ == '__main__':
    unittest.main()
