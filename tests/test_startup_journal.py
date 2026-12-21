"""Unit tests for simplified boot.flag / Enable startup journal semantics."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class StartupJournalTests(unittest.TestCase):
    def test_startup_journal_and_service_semantics(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler, 'Clang or GCC is required for the startup journal fixture')
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='startup-journal-', dir=build) as temporary:
            binary = Path(temporary) / 'fixture.exe'
            command = [
                compiler, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-I', 'include',
                'src/startup.c', 'src/startup_files.c', 'src/startup_service.c', 'src/memory.c',
                'tests/startup_journal_fixture.c',
                '-o', str(binary),
            ]
            built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            result = subprocess.run([str(binary)], cwd=ROOT, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
