"""NOR data substitution: real packed recipes, aligned backend, retained views."""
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
from range_substitution import pack
from inspect_nor_layout import decode_layout


class NorTests(unittest.TestCase):
    def test_concurrent_snapshot_ownership(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='nor-race-') as tmp:
            binary = Path(tmp) / 'race.exe'
            command = [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', 'include',
                       'src/nor.c', 'src/overlay_ranges.c', 'src/sha256.c', 'src/memory.c',
                       'tests/nor_concurrency_fixture.c', '-o', str(binary)]
            if os.name != 'nt':
                command.append('-pthread')
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_shared_nor_reader_and_multiple_modules(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='nor-') as tmp:
            directory = Path(tmp)
            original = bytes((i * 31) % 256 for i in range(81920))
            (directory / 'original').write_bytes(original)
            for name, data in [('a', b'ABCD'), ('b', b'12345678'), ('c', b'WXYZ')]:
                (directory / name).write_bytes(data)
            base = 0x10000160000
            for name, start, end, spans in [
                ('a.fnr', 4096, 74096, [(8190, 8194, 'a'), (69628, 69636, 'b')]),
                ('b.fnr', 2048, 62048, [(9000, 9004, 'c')]),
            ]:
                recipe = pack({'schema': 'fenestra.range-substitution/v1', 'versions': [{
                    'application_sha256': '11' * 32, 'original': 'original', 'original_base': base,
                    'region': {'start': base + start, 'end': base + end},
                    'segments': [{'start': base + lo, 'end': base + hi, 'file': data}
                                 for lo, hi, data in spans]}]}, directory)
                (directory / name).write_bytes(recipe)
            binary = directory / 'nor.exe'
            command = [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                       '-I', 'include', 'src/nor.c', 'src/overlay_ranges.c', 'src/sha256.c',
                       'src/memory.c', 'tests/nor_fixture.c', '-o', str(binary)]
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            output = directory / 'actual'
            run = subprocess.run([str(binary), str(directory / 'original'), str(directory / 'a.fnr'),
                                  str(directory / 'b.fnr'), str(output)],
                                 capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            expected = bytearray(original)
            expected[8190:8194] = b'ABCD'
            expected[69628:69636] = b'12345678'
            expected[9000:9004] = b'WXYZ'
            self.assertEqual(output.read_bytes(), expected)
            self.assertEqual(hashlib.sha256((directory / 'original').read_bytes()).digest(),
                             hashlib.sha256(original).digest())

    def test_layout_geometry_and_corruption(self):
        # Synthetic records; no original firmware is distributed in the test.
        labels = b'LOADER\0SOLID\0SNOR_USER\0'
        for solid_end in [0x46400000, 0x45980000]:
            image = bytearray(512)
            image[32:32 + len(labels)] = labels
            starts = [0x40000000, 0x40160000, solid_end, 0x48000000]
            name = 0xa00000020
            for i, text in enumerate(['LOADER', 'SOLID', 'SNOR_USER']):
                struct.pack_into('<5Q', image, 128 + 40*i, starts[i], starts[i+1]-starts[i],
                                 0x12, name, starts[i])
                name += len(text) + 1
            rows = decode_layout(image, 128, 0x40160000)
            self.assertEqual(rows[1]['chip_start'], 0x160000)
            self.assertEqual(rows[2]['mapped_start'], solid_end)
            for pos in [128, 136, 160, 208 + 24]:
                bad = bytearray(image)
                bad[pos] ^= 1
                with self.assertRaises(ValueError):
                    decode_layout(bad, 128, 0x40160000)
            with self.assertRaises(ValueError):
                decode_layout(image[:230], 128, 0x40160000)
