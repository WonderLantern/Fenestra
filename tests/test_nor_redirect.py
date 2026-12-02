"""Exercise scoped native pointer resolution and escaped-buffer ownership."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NorRedirectTests(unittest.TestCase):
    def test_native_consumer_publication(self):
        compiler=shutil.which('clang') or shutil.which('gcc')
        self.assertIsNotNone(compiler)
        (ROOT/'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'build',prefix='nor-redirect-') as tmp:
            output=Path(tmp)/'fixture.exe'
            command=[compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion','-Wshadow',
                '-I','include','src/nor_redirect.c','src/nor.c','src/overlay_ranges.c',
                'src/sha256.c','src/memory.c','tests/nor_redirect_fixture.c','-o',str(output)]
            built=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=60)
            self.assertEqual(built.returncode,0,built.stdout+built.stderr)
            run=subprocess.run([str(output)],capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stdout+run.stderr)


if __name__=='__main__':unittest.main()
