"""Exercise unified SOLID global NOR substitution and external .nor auto-apply."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))


class NorRedirectTests(unittest.TestCase):
    def test_global_solid_overlay_runtime(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='nor-redirect-') as tmp:
            output = Path(tmp) / 'fixture.exe'
            command = [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                       '-I', 'include', 'src/nor_redirect.c', 'src/nor_redirect_spans.c', 'src/nor_redirect_dma.c', 'src/nor_redirect_shadow.c', 'src/nor_redirect_file.c', 'src/nor_cpu.c', 'src/nor.c', 'src/overlay_ranges.c',
                       'src/sha256.c', 'src/memory.c', 'tests/nor_redirect_fixture.c', '-o', str(output)]
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(output)], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_external_nor_auto_apply_and_restore(self):
        from nor_file import diff_to_nor, pack_nor, parse_nor
        from pack_module import pack_nor_module

        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='nor-auto-wlm-') as tmp:
            d = Path(tmp)
            card = d / 'card'
            (card / 'mods').mkdir(parents=True)
            nor_bytes = bytes((i * 37 + (i >> 8) * 13) & 0xff for i in range(80 * 4096))
            nor_path = d / 'nor.bin'
            nor_path.write_bytes(nor_bytes)
            fw_digest = hashlib.sha256(nor_bytes).digest()

            # A: generated via diff_to_nor, placed in subdir mods/a.nor, SHA-256 pinned in .wlm.
            patched_a = bytearray(nor_bytes)
            patched_a[4096 + 48:4096 + 64] = bytes([0xaa]) * 16
            nor_a = diff_to_nor(nor_bytes, bytes(patched_a))
            info_a = parse_nor(nor_a)
            self.assertEqual(info_a['entry_count'], 1)
            (card / 'mods' / 'a.nor').write_bytes(nor_a)
            wlm_a = d / 'mod_a.wlm'
            wlm_a.write_bytes(pack_nor_module(fw_digest, [dict(path='mods/a.nor', sha256=hashlib.sha256(nor_a).digest())]))
            # Verify .wlm stays tiny (zero payload embedded).
            self.assertLess(wlm_a.stat().st_size, 1024)

            # B: disjoint patch on SAME 4 KiB page, unpinned .nor.
            nor_b = pack_nor(fw_digest, [(4096 + 96, bytes([0xbb]) * 16, nor_bytes[4096 + 96:4096 + 112])])
            (card / 'b.nor').write_bytes(nor_b)
            wlm_b = d / 'mod_b.wlm'
            wlm_b.write_bytes(pack_nor_module(fw_digest, ['b.nor']))

            # C: overlapping span conflict.
            nor_c = pack_nor(fw_digest, [(4096 + 56, bytes([0xcc]) * 16, nor_bytes[4096 + 56:4096 + 72])])
            (card / 'c.nor').write_bytes(nor_c)
            wlm_c = d / 'mod_c.wlm'
            wlm_c.write_bytes(pack_nor_module(fw_digest, ['c.nor']))

            # Bad pinned SHA-256.
            wlm_bad_pin = d / 'bad_pin.wlm'
            wlm_bad_pin.write_bytes(pack_nor_module(fw_digest, [dict(path='b.nor', sha256=b'\xff' * 32)]))

            # Bad original NOR digest.
            nor_bad_orig = pack_nor(fw_digest, [(4096 + 200, bytes([0xdd]) * 16, b'\x00' * 16)])
            (card / 'bad_orig.nor').write_bytes(nor_bad_orig)
            wlm_bad_orig = d / 'bad_orig.wlm'
            wlm_bad_orig.write_bytes(pack_nor_module(fw_digest, ['bad_orig.nor']))

            # Optional missing .nor file.
            wlm_opt = d / 'opt.wlm'
            wlm_opt.write_bytes(pack_nor_module(fw_digest, [dict(path='does_not_exist.nor', optional=True)]))

            # Wrong target firmware digest inside .nor file.
            nor_wrong_fw = pack_nor(b'\x11' * 32, [(4096 + 240, bytes([0xee]) * 16, nor_bytes[4096 + 240:4096 + 256])])
            (card / 'wrong_fw.nor').write_bytes(nor_wrong_fw)
            wlm_wrong_fw = d / 'wrong_fw.wlm'
            wlm_wrong_fw.write_bytes(pack_nor_module(fw_digest, ['wrong_fw.nor']))

            # Standalone SNOR_USER slice diff (simulating CMOS SZIN SPI archive at base_offset = 8 * 4096).
            szin_orig = nor_bytes[8 * 4096 + 64:8 * 4096 + 576]
            szin_patched = bytearray(szin_orig)
            szin_patched[16:40] = bytes([0x77]) * 24
            nor_szin = diff_to_nor(szin_orig, bytes(szin_patched), base_offset=8 * 4096 + 64, target_sha256=fw_digest)
            (card / 'mods' / 'szin.nor').write_bytes(nor_szin)
            wlm_szin = d / 'szin.wlm'
            wlm_szin.write_bytes(pack_nor_module(fw_digest, [dict(path='mods/szin.nor', sha256=hashlib.sha256(nor_szin).digest())]))

            # 1,024 disjoint SNOR_USER spans to verify O(log N) sorted flat span index.
            many_base = 10 * 4096
            many_entries = [
                (many_base + i * 32, bytes([(i * 17 + 0x41) & 0xff]) * 8, None)
                for i in range(1024)
            ]
            nor_many = pack_nor(fw_digest, many_entries)
            (card / 'mods' / 'many1024.nor').write_bytes(nor_many)
            wlm_many = d / 'many1024.wlm'
            wlm_many.write_bytes(pack_nor_module(fw_digest, ['mods/many1024.nor']))

            # 200 KiB SNOR_USER span with orig_sha (verifies 4 * 64 KiB bulk_read calls).
            big_base = 20 * 4096
            big_orig = nor_bytes[big_base:big_base + 200 * 1024]
            nor_bulk = diff_to_nor(big_orig, bytes([0x5c]) * (200 * 1024),
                                   base_offset=big_base, target_sha256=fw_digest, include_orig_sha=True)
            self.assertTrue(parse_nor(nor_bulk)['entries'][0]['has_original_sha256'])
            (card / 'mods' / 'bulk200k.nor').write_bytes(nor_bulk)
            wlm_bulk = d / 'bulk200k.wlm'
            wlm_bulk.write_bytes(pack_nor_module(fw_digest, ['mods/bulk200k.nor']))

            # 200 KiB SNOR_USER span with --no-orig-sha / include_orig_sha=False (0 original NOR reads).
            nor_noorig = diff_to_nor(big_orig, bytes([0xa3]) * (200 * 1024),
                                     base_offset=big_base, target_sha256=fw_digest, include_orig_sha=False)
            self.assertFalse(parse_nor(nor_noorig)['entries'][0]['has_original_sha256'])
            (card / 'mods' / 'noorig200k.nor').write_bytes(nor_noorig)
            wlm_noorig = d / 'noorig200k.wlm'
            wlm_noorig.write_bytes(pack_nor_module(fw_digest, ['mods/noorig200k.nor']))

            output = d / 'auto_fixture.exe'
            command = [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                       '-I', 'include', 'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                       'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/extensions.c', 'src/extensions_providers.c', 'src/extensions_streams.c', 'src/stream.c', 'src/audio.c',
                       'src/native_call.c', 'src/module.c', 'src/binding_store.c',
                       'src/slot_pool.c', 'src/capacity.c', 'src/services.c', 'src/nor_redirect.c', 'src/nor_redirect_spans.c', 'src/nor_redirect_dma.c', 'src/nor_redirect_shadow.c', 'src/nor_redirect_file.c', 'src/nor_cpu.c',
                       'src/nor.c', 'src/overlay_ranges.c',
                       'src/sha256.c', 'src/memory.c', 'tests/nor_auto_wlm_fixture.c', '-o', str(output)]
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([
                str(output), str(card), str(nor_path), str(wlm_a), str(wlm_b), str(wlm_c),
                str(wlm_bad_pin), str(wlm_bad_orig), str(wlm_opt), str(wlm_wrong_fw), str(wlm_szin),
                str(wlm_many), str(wlm_bulk), str(wlm_noorig),
            ], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_nor_file_merge_gap_split_and_nor_diff_defaults(self):
        from module_header import validate_package
        from nor_file import diff_to_nor, pack_nor, parse_nor
        from pack_module import pack_nor_module

        orig = bytearray(b'\x11' * 256)
        patched = bytearray(orig)
        # Two 1-byte edits separated by a 4-byte unchanged gap: indices 10 and 15 (gap = 4).
        patched[10] = 0x22
        patched[15] = 0x33
        # merge_gap=3 must keep them separate; merge_gap=4 must merge into [10..16).
        sep = parse_nor(diff_to_nor(bytes(orig), bytes(patched), merge_gap=3))
        merged = parse_nor(diff_to_nor(bytes(orig), bytes(patched), merge_gap=4))
        self.assertEqual(sep['entry_count'], 2)
        self.assertEqual(merged['entry_count'], 1)
        self.assertEqual(merged['entries'][0]['nor_offset'], 10)
        self.assertEqual(merged['entries'][0]['bytes'], 6)

        # split_offsets must prevent any single span from straddling the boundary (e.g., SOLID -> SNOR_USER).
        split_info = parse_nor(diff_to_nor(bytes(orig), bytes(patched), merge_gap=8, split_offsets=(12,)))
        self.assertEqual(split_info['entry_count'], 2)
        self.assertEqual(split_info['entries'][0]['nor_offset'], 10)
        self.assertEqual(split_info['entries'][0]['bytes'], 2)
        self.assertEqual(split_info['entries'][1]['nor_offset'], 12)
        self.assertEqual(split_info['entries'][1]['bytes'], 4)

        # pack_nor_module must always include FX_SDK_QUERY (0x10000) even if capabilities=0 is passed.
        fw = b'\xaa' * 32
        pkg = pack_nor_module(fw, ['demo.nor'], capabilities=0)
        hdr = validate_package(pkg, fw)
        self.assertEqual(hdr['required'] & 0x10000, 0x10000)

        # fenestra.py nor-diff with --target and --base-offset 0x160000 emits expected NOR offsets.
        with tempfile.TemporaryDirectory(prefix='fenestra-nor-diff-') as tmp:
            tdir = Path(tmp)
            a = tdir / 'orig.bin'
            b = tdir / 'patched.bin'
            out = tdir / 'out.nor'
            a.write_bytes(bytes(orig))
            b.write_bytes(bytes(patched))
            res = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'fenestra.py'), 'nor-diff',
                 '--target', 'zr-c110', '--base-offset', '0x160000',
                 '--original', str(a), '--patched', str(b), '--output', str(out)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            info = parse_nor(out.read_bytes())
            self.assertEqual(info['entries'][0]['nor_offset'], 0x160000 + 10)


if __name__ == '__main__':
    unittest.main()
