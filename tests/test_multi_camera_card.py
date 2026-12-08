"""Verify per-firmware multi-camera card file naming, portable EL0 .wlm modules, and foreign .wlm coexistence."""
import hashlib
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
    PORTABLE_MODULE_IDENTITY,
    PROFILES,
    boot_filename,
    firmware_tag,
    port_target_tag,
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
        self.assertEqual(firmware_tag(zr_sha), '606D61')
        self.assertEqual(firmware_tag(z9_sha), '6380DE')
        self.assertEqual(boot_filename(zr_sha), 'BOOT_606D61.BIN')
        self.assertEqual(boot_filename(z9_sha), 'BOOT_6380DE.BIN')
        self.assertNotEqual(boot_filename(zr_sha), boot_filename(z9_sha))
        self.assertEqual(port_target_tag('zr-c110', zr_sha), 'ZR-C110_606D61')
        self.assertEqual(port_target_tag('z9-c532', z9_sha), 'Z9-C532_6380DE')
        self.assertEqual(
            hashlib.sha256(b'fenestra.portable-sdk/v1').hexdigest(),
            PORTABLE_MODULE_IDENTITY,
        )
        self.assertEqual(PORTABLE_IDENTITY, bytes.fromhex(PORTABLE_MODULE_IDENTITY))

    def test_portable_sdk_module_build_and_privilege_rejection(self):
        if not shutil.which('clang') or not shutil.which('ld.lld'):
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
            # Portable EL0 module validates against BOTH ZR and Z9 target identities.
            for target in ('zr-c110', 'z9-c532'):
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
        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='multi-cam-card-') as tmp:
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


if __name__ == '__main__':
    unittest.main()
