"""Exercise generic same-VA NOR CPU XIP transaction and rollback state machine."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NorCpuTests(unittest.TestCase):
    def test_nor_cpu_xip_transactions(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT/'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'build', prefix='nor-cpu-') as tmp:
            output = Path(tmp)/'fixture.exe'
            command = [compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                       '-I', 'include', 'src/nor_cpu.c', 'src/sha256.c', 'src/memory.c',
                       'tests/nor_cpu_fixture.c', '-o', str(output)]
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            run = subprocess.run([str(output)], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == '__main__':
    unittest.main()
