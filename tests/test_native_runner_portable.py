"""Portable unit tests for tests/_native_runner.py environment controls and WSL staging."""
from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import _native_runner as nr


class NativeRunnerPortableTests(unittest.TestCase):
    def setUp(self) -> None:
        nr.wsl_distro.cache_clear()
        nr._default_wsl_stage_base.cache_clear()
        nr._wsl_drive_mounted.cache_clear()

    def tearDown(self) -> None:
        nr.wsl_distro.cache_clear()
        nr._default_wsl_stage_base.cache_clear()
        nr._wsl_drive_mounted.cache_clear()

    def test_forbid_tmp_drives_and_min_free_gb(self) -> None:
        tmp_base = nr.default_tmp_root()
        work = Path(tempfile.mkdtemp(prefix='fx-nr-test-', dir=str(tmp_base)))
        try:
            # Verify FENESTRA_TMP_DIR override resolves cleanly
            with mock.patch.dict(os.environ, {
                'FENESTRA_TMP_DIR': str(work),
                'FENESTRA_FORBID_TMP_DRIVES': '',
                'FENESTRA_MIN_TMP_FREE_GB': '',
            }, clear=False):
                self.assertEqual(nr.default_tmp_root(), work.resolve())

            # Verify FENESTRA_FORBID_TMP_DRIVES rejects matching drive on Windows
            if os.name == 'nt':
                drive_letter = work.resolve().drive.rstrip(':').upper()
                with mock.patch.dict(os.environ, {
                    'FENESTRA_TMP_DIR': str(work),
                    'FENESTRA_FORBID_TMP_DRIVES': drive_letter,
                    'FENESTRA_MIN_TMP_FREE_GB': '',
                }, clear=False):
                    with self.assertRaisesRegex(RuntimeError, 'disallowed drive'):
                        nr.default_tmp_root()

            # Verify FENESTRA_MIN_TMP_FREE_GB fails closed when free space is below threshold
            fake_usage = shutil._ntuple_diskusage(total=10 * 1024**3, used=9 * 1024**3, free=100 * 1024**2)
            with mock.patch.dict(os.environ, {
                'FENESTRA_TMP_DIR': str(work),
                'FENESTRA_FORBID_TMP_DRIVES': '',
                'FENESTRA_MIN_TMP_FREE_GB': '2',
            }, clear=False), mock.patch('shutil.disk_usage', return_value=fake_usage):
                with self.assertRaisesRegex(RuntimeError, 'Insufficient free space'):
                    nr.default_tmp_root()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_require_explicit_wsl_distro_and_override(self) -> None:
        with mock.patch.object(nr, 'is_native_posix', return_value=False):
            # Explicit distro override takes precedence without invoking wsl -l -q
            nr.wsl_distro.cache_clear()
            with mock.patch.dict(os.environ, {
                'FENESTRA_WSL_DISTRO': 'custom-ci-distro',
                'FENESTRA_REQUIRE_EXPLICIT_WSL_DISTRO': '1',
            }, clear=False), mock.patch('subprocess.run') as mrun:
                self.assertEqual(nr.wsl_distro(), 'custom-ci-distro')
                mrun.assert_not_called()

            # Missing distro with FENESTRA_REQUIRE_EXPLICIT_WSL_DISTRO=1 fails closed (None)
            nr.wsl_distro.cache_clear()
            with mock.patch.dict(os.environ, {
                'FENESTRA_WSL_DISTRO': '',
                'FENESTRA_REQUIRE_EXPLICIT_WSL_DISTRO': '1',
            }, clear=False), mock.patch('subprocess.run') as mrun:
                self.assertIsNone(nr.wsl_distro())
                mrun.assert_not_called()

    def test_qemu_override_and_stage_root_env(self) -> None:
        with mock.patch.dict(os.environ, {
            'FENESTRA_QEMU_AARCH64': '/opt/custom/qemu-system-aarch64',
            'FENESTRA_WSL_STAGE_ROOT': '/dev/shm/',
        }, clear=False):
            self.assertEqual(nr.resolve_tool_command('qemu-system-aarch64'), '/opt/custom/qemu-system-aarch64')
            self.assertEqual(nr.resolve_tool_command('gcc'), 'gcc')
            self.assertEqual(
                nr._rewrite_tool_args(['qemu-system-aarch64', '-M', 'virt']),
                ['/opt/custom/qemu-system-aarch64', '-M', 'virt'],
            )
            nr._default_wsl_stage_base.cache_clear()
            self.assertEqual(nr._default_wsl_stage_base(), '/dev/shm')

    def test_synced_dir_refreshes_dirty_child_files(self) -> None:
        tmp_base = nr.default_tmp_root()
        work = Path(tempfile.mkdtemp(prefix='fx-nr-sync-', dir=str(tmp_base)))
        inc_dir = work / 'inc'
        inc_dir.mkdir()
        (inc_dir / 'a.h').write_text('#define A 1\n', encoding='ascii')

        saved = (
            nr._STAGE_ROOT,
            dict(nr._STAGE_REGISTERED),
            dict(nr._STAGE_SYNCED_FILES),
            set(nr._STAGE_SYNCED_DIRS),
            dict(nr._STAGE_SYNCED_DIR_FILES),
        )
        tars_sent: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            payload = kwargs.get('input')
            if payload:
                with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as tf:
                    tars_sent.append(sorted(m.name for m in tf.getmembers()))
            else:
                tars_sent.append([])
            return mock.Mock(returncode=0, stdout=b'', stderr=b'')

        try:
            stage = '/dev/shm/fx-runner-unit-test'
            wsl_inc = f'{stage}/m/t/inc'
            nr._STAGE_ROOT = stage
            nr._STAGE_REGISTERED = {wsl_inc: inc_dir}
            nr._STAGE_SYNCED_FILES = {}
            nr._STAGE_SYNCED_DIRS = set()
            nr._STAGE_SYNCED_DIR_FILES = {}

            with mock.patch.object(nr, 'is_native_posix', return_value=False), \
                 mock.patch.object(nr, 'runner_prefix', return_value=['wsl', '-d', 'mock', '--']), \
                 mock.patch('subprocess.run', side_effect=fake_run):
                # 1. Initial sync sends full directory contents (a.h)
                nr._sync_staged_args(['gcc', '-I', wsl_inc, '-c', 'foo.c'])
                self.assertEqual(tars_sent[-1], ['m/t/inc/a.h'])

                # 2. Unchanged second call sends zero tar entries
                nr._sync_staged_args(['gcc', '-I', wsl_inc, '-c', 'foo.c'])
                self.assertEqual(tars_sent[-1], [])

                # 3. Writing a brand-new header inside the already-synced -I dir packs ONLY b.h
                (inc_dir / 'b.h').write_text('#define B 2\n', encoding='ascii')
                nr._sync_staged_args(['gcc', '-I', wsl_inc, '-c', 'foo.c'])
                self.assertEqual(tars_sent[-1], ['m/t/inc/b.h'])
        finally:
            nr._STAGE_ROOT, nr._STAGE_REGISTERED, nr._STAGE_SYNCED_FILES, nr._STAGE_SYNCED_DIRS, nr._STAGE_SYNCED_DIR_FILES = saved
            shutil.rmtree(work, ignore_errors=True)

    def test_sync_registered_embedded_paths_local_includes_and_pruning(self) -> None:
        tmp_base = nr.default_tmp_root()
        work = Path(tempfile.mkdtemp(prefix='fx-nr-inc-', dir=str(tmp_base)))
        sub = work / 'sub'
        sub.mkdir()
        main_c = sub / 'main.c'
        mid_inc = sub / 'mid.inc'
        leaf_h = sub / 'leaf.h'
        embedded_blob = work / 'embedded.bin'
        gone_dir = work / 'ephemeral'
        gone_dir.mkdir()
        gone_file = gone_dir / 'old.c'
        gone_file.write_text('int x;\n', encoding='ascii')

        leaf_h.write_text('#define LEAF 1\n', encoding='ascii')
        mid_inc.write_text('#include "leaf.h"\n', encoding='ascii')
        main_c.write_text('#include "mid.inc"\nint main(void){return LEAF;}\n', encoding='ascii')
        embedded_blob.write_bytes(b'FXDATA')

        saved = (
            nr._STAGE_ROOT,
            dict(nr._STAGE_REGISTERED),
            dict(nr._STAGE_SYNCED_FILES),
            set(nr._STAGE_SYNCED_DIRS),
            dict(nr._STAGE_SYNCED_DIR_FILES),
        )
        tars_sent: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            payload = kwargs.get('input')
            if payload:
                with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as tf:
                    tars_sent.append(sorted(m.name for m in tf.getmembers()))
            else:
                tars_sent.append([])
            return mock.Mock(returncode=0, stdout=b'', stderr=b'')

        try:
            stage = '/dev/shm/fx-runner-unit-test'
            wsl_main = f'{stage}/m/t/sub/main.c'
            wsl_blob = f'{stage}/m/t/embedded.bin'
            wsl_gone = f'{stage}/m/t/ephemeral/old.c'
            nr._STAGE_ROOT = stage
            nr._STAGE_REGISTERED = {
                wsl_main: main_c,
                wsl_blob: embedded_blob,
                wsl_gone: gone_file,
            }
            nr._STAGE_SYNCED_FILES = {}
            nr._STAGE_SYNCED_DIRS = set()
            nr._STAGE_SYNCED_DIR_FILES = {}

            # Delete ephemeral dir before sync so pruning is verified
            shutil.rmtree(gone_dir)

            with mock.patch.object(nr, 'is_native_posix', return_value=False), \
                 mock.patch.object(nr, 'runner_prefix', return_value=['wsl', '-d', 'mock', '--']), \
                 mock.patch('subprocess.run', side_effect=fake_run):
                # 1. Passing ONLY wsl_main in CLI args still syncs wsl_blob AND transitive local includes
                nr._sync_staged_args(['gcc', wsl_main, '-o', f'{stage}/m/t/main.elf'])
                self.assertEqual(
                    tars_sent[-1],
                    ['m/t/embedded.bin', 'm/t/sub/leaf.h', 'm/t/sub/main.c', 'm/t/sub/mid.inc'],
                )
                self.assertNotIn(wsl_gone, nr._STAGE_REGISTERED)

                # 2. Second unchanged call packs nothing
                nr._sync_staged_args(['gcc', wsl_main, '-o', f'{stage}/m/t/main.elf'])
                self.assertEqual(tars_sent[-1], [])

                # 3. Mutating leaf.h alone re-syncs ONLY leaf.h
                leaf_h.write_text('#define LEAF 200\n', encoding='ascii')
                nr._sync_staged_args(['gcc', wsl_main, '-o', f'{stage}/m/t/main.elf'])
                self.assertEqual(tars_sent[-1], ['m/t/sub/leaf.h'])
        finally:
            nr._STAGE_ROOT, nr._STAGE_REGISTERED, nr._STAGE_SYNCED_FILES, nr._STAGE_SYNCED_DIRS, nr._STAGE_SYNCED_DIR_FILES = saved
            shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
