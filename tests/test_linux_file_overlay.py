"""Linux VFS integration in an explicitly isolated mount namespace."""
import errno
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))
from range_substitution import pack


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux syscall helper')
class LinuxFileOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='linux-overlay-')
        cls.binary = Path(cls.temporary.name) / 'fenestra-file-overlay'
        compiler = shutil.which('cc') or shutil.which('clang')
        subprocess.run([compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                        '-I', str(ROOT / 'include'), str(ROOT / 'linux/fenestra_file_overlay.c'),
                        str(ROOT / 'linux/overlay_recipe.c'),
                        str(ROOT / 'src/overlay_ranges.c'), str(ROOT / 'src/sha256.c'),
                        str(ROOT / 'src/memory.c'),
                        '-o', str(cls.binary)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_cli_rejects_invalid_digest(self):
        run = subprocess.run([str(self.binary), '/source', '/target', 'invalid', '/dev/shm'],
                             capture_output=True, text=True, timeout=10)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('SHA-256', run.stderr)

    @unittest.skipUnless(os.getenv('FENESTRA_TEST_MOUNTS') == '1',
                         'requires an isolated privileged mount namespace')
    def test_actual_path_substitution_on_read_only_lower(self):
        self.assertEqual(os.geteuid(), 0)
        with tempfile.TemporaryDirectory(dir='/dev/shm', prefix='fenestra-vfs-') as temp:
            root = Path(temp)
            lower = root / 'lower'
            lower.mkdir()
            original = b'mode=original\n'
            replacement = b'mode=card\n'
            target = lower / 'build.prop'
            target.write_bytes(original)
            source = root / 'replacement'
            source.write_bytes(replacement)
            digest = hashlib.sha256(replacement).hexdigest()
            ram = root / 'ram'
            ram.mkdir()
            # Hosted runners may have swap enabled. ramfs cannot swap.
            subprocess.run(['mount', '-t', 'ramfs', '-o', 'mode=0700', 'ramfs', str(ram)], check=True)
            subprocess.run(['mount', '--bind', str(lower), str(lower)], check=True)
            subprocess.run(['mount', '-o', 'remount,bind,ro', str(lower)], check=True)
            published = False
            old = target.open('rb')
            try:
                run = subprocess.run([str(self.binary), str(source), str(target), digest, str(ram)],
                                     capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                published = True
                self.assertEqual(old.read(), original)
                self.assertEqual(target.read_bytes(), replacement)
                child = subprocess.check_output([sys.executable, '-c',
                    'from pathlib import Path; import sys; sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())',
                    str(target)])
                self.assertEqual(child, replacement)
                source.write_bytes(b'changed after publication')
                self.assertEqual(target.read_bytes(), replacement)
                with self.assertRaises(OSError) as error:
                    os.open(target, os.O_WRONLY)
                self.assertEqual(error.exception.errno, errno.EROFS)
                before = sorted(p.name for p in ram.iterdir())
                bad = subprocess.run([str(self.binary), str(source), str(target), '00'*32, str(ram)],
                                     capture_output=True, text=True, timeout=15)
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn('copy and verify replacement: Bad message', bad.stderr)
                self.assertEqual(target.read_bytes(), replacement)
                self.assertEqual(sorted(p.name for p in ram.iterdir()), before)

                # Consecutive hot-replace over our OWN previously published (unlinked payload,
                # st_nlink==0) overlay! Must succeed cleanly and unmount once back to `original`.
                rep2 = b'mode=card-v2\n'
                source.write_bytes(rep2)
                rep2_digest = hashlib.sha256(rep2).hexdigest()
                hot = subprocess.run([str(self.binary), str(source), str(target), rep2_digest, str(ram)],
                                     capture_output=True, text=True, timeout=15)
                self.assertEqual(hot.returncode, 0, hot.stdout + hot.stderr)
                self.assertEqual(target.read_bytes(), rep2)
                self.assertFalse(list(ram.iterdir()))

                subprocess.run(['umount', str(target)], check=True)
                published = False
                self.assertEqual(target.read_bytes(), original)

                # Both versions share the original file but describe different
                # regions and replacements. Only version 2 may appear here.
                ref = root / 'original'
                ref.write_bytes(original)
                source.write_bytes(b'RAM')
                (root / 'tail').write_bytes(b'v2')
                versions = [
                    dict(application_sha256='11'*32, original=ref.name,
                         region=dict(start=0, end=8), segments=[
                             dict(start=0, end=3, file=source.name)]),
                    dict(application_sha256='22'*32, original=ref.name,
                         region=dict(start=3, end=len(original)), segments=[
                             dict(start=4, end=7, file=source.name),
                             dict(start=len(original)-3, end=len(original)-1, file='tail')]),
                ]
                recipe = pack(dict(schema='fenestra.range-substitution/v1', versions=versions), root)
                source.write_bytes(recipe)
                digest = hashlib.sha256(recipe).hexdigest()
                command = [str(self.binary), '--ranges', '22'*32, str(source),
                           str(target), digest, str(ram)]
                wrong = list(command)
                wrong[2] = '33'*32
                self.assertNotEqual(subprocess.run(wrong, capture_output=True, timeout=15).returncode, 0)
                self.assertEqual(target.read_bytes(), original)

                bad_data = root / 'wrong-original'
                bad_data.write_bytes(b'x'*len(original))
                wrong = list(command)
                wrong[4] = str(bad_data)
                self.assertNotEqual(subprocess.run(wrong, capture_output=True, timeout=15).returncode, 0)
                self.assertEqual(bad_data.read_bytes(), b'x'*len(original))
                self.assertFalse(list(ram.iterdir()))

                run = subprocess.run(command, capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                published = True
                self.assertEqual(target.read_bytes(), original[:4] + b'RAM' + original[7:-3] + b'v2\n')
                self.assertFalse(list(ram.iterdir()))
                mi_v1 = [ln for ln in Path('/proc/self/mountinfo').read_text(encoding='utf-8').splitlines()
                         if ln.split()[4] == str(target)]
                self.assertEqual(len(mi_v1), 1, mi_v1)
                # Consecutive --ranges hot-replace using FNR2 (64-bit) schema directly over
                # the live mounted FNR1 overlay (no umount between run and run_v2!), with
                # DISTINCT output bytes and verified mount_id change so a no-op fails.
                source.write_bytes(b'V2X')
                (root / 'tail_v2').write_bytes(b'v3')
                versions_v2 = [
                    versions[0],
                    dict(application_sha256='22'*32, original=ref.name,
                         region=dict(start=3, end=len(original)), segments=[
                             dict(start=4, end=7, file=source.name),
                             dict(start=len(original)-3, end=len(original)-1, file='tail_v2')]),
                ]
                recipe_v2 = pack(dict(schema='fenestra.range-substitution/v2', versions=versions_v2), root)
                self.assertEqual(recipe_v2[:4], b'FNR2')
                source_v2 = root / 'recipe-v2'
                source_v2.write_bytes(recipe_v2)
                source.write_bytes(recipe)
                digest_v2 = hashlib.sha256(recipe_v2).hexdigest()
                cmd_v2 = [str(self.binary), '--ranges', '22'*32, str(source_v2),
                          str(target), digest_v2, str(ram)]
                run_v2 = subprocess.run(cmd_v2, capture_output=True, text=True, timeout=15)
                self.assertEqual(run_v2.returncode, 0, run_v2.stdout + run_v2.stderr)
                self.assertEqual(target.read_bytes(), original[:4] + b'V2X' + original[7:-3] + b'v3\n')
                mi_v2 = [ln for ln in Path('/proc/self/mountinfo').read_text(encoding='utf-8').splitlines()
                         if ln.split()[4] == str(target)]
                self.assertEqual(len(mi_v2), 1, mi_v2)
                # Kernel mount_id may be recycled immediately after umount; compare mount root (field 3).
                self.assertNotEqual(mi_v2[0].split()[3], mi_v1[0].split()[3], (mi_v1, mi_v2))
                self.assertFalse(list(ram.iterdir()))
                self.assertEqual(ref.read_bytes(), original)
                old.seek(0)
                self.assertEqual(old.read(), original)
                subprocess.run(['umount', str(target)], check=True)
                published = False
                self.assertEqual(target.read_bytes(), original)

                # Consecutive non---ranges hot-replace must take mode/uid/gid and
                # MS_NOEXEC from the TRUE underlying file, not from the prior overlay.
                exec_lower = root / 'exec-lower'
                exec_lower.mkdir()
                subprocess.run(['mount', '-t', 'ramfs', '-o', 'mode=0755', 'ramfs', str(exec_lower)], check=True)
                try:
                    exec_target = exec_lower / 'tool.bin'
                    exec_target.write_bytes(original)
                    os.chmod(exec_target, 0o755)
                    prior_ro = exec_lower / 'prior-ro.bin'
                    prior_ro.write_bytes(b'mode=prior-ro\n')
                    os.chmod(prior_ro, 0o444)
                    subprocess.run(['mount', '--bind', str(prior_ro), str(exec_target)], check=True)
                    subprocess.run(['mount', '-o', 'remount,bind,ro,noexec', str(exec_target)], check=True)
                    try:
                        self.assertEqual(os.stat(exec_target).st_mode & 0o777, 0o444)
                        rep_exec = b'#!/bin/sh\necho ok\n'
                        exec_src = root / 'exec-src'
                        exec_src.write_bytes(rep_exec)
                        rep_exec_sha = hashlib.sha256(rep_exec).hexdigest()
                        hr = subprocess.run([str(self.binary), str(exec_src), str(exec_target), rep_exec_sha, str(ram)],
                                            capture_output=True, text=True, timeout=15)
                        self.assertEqual(hr.returncode, 0, hr.stdout + hr.stderr)
                        self.assertEqual(exec_target.read_bytes(), rep_exec)
                        self.assertEqual(os.stat(exec_target).st_mode & 0o777, 0o755)
                        mi_lines = Path('/proc/self/mountinfo').read_text(encoding='utf-8').splitlines()
                        exec_lines = [ln for ln in mi_lines if ln.split()[4] == str(exec_target)]
                        self.assertEqual(len(exec_lines), 1, exec_lines)
                        self.assertNotIn('noexec', exec_lines[0].split()[5].split(','))
                        subprocess.run(['umount', str(exec_target)], check=True)
                        self.assertEqual(exec_target.read_bytes(), original)
                    finally:
                        subprocess.run(['umount', '-l', str(exec_target)], capture_output=True)
                finally:
                    subprocess.run(['umount', '-l', str(exec_lower)], check=True)

                # Same-st_dev bind mount (with a space in its name -> mountinfo \040 escape)
                # + live --ranges replacement (must detach prior mount instead of stacking).
                spaced_lower = root / 'spaced-lower'
                spaced_lower.mkdir()
                subprocess.run(['mount', '-t', 'ramfs', '-o', 'mode=0755', 'ramfs', str(spaced_lower)], check=True)
                try:
                    spaced_target = spaced_lower / 'build with space.prop'
                    spaced_target.write_bytes(original)
                    ram_overlay = spaced_lower / 'overlay-src.prop'
                    ram_overlay.write_bytes(b'mode=prior\n')
                    # First bind-mount a file from the SAME ramfs mount (same st_dev!).
                    subprocess.run(['mount', '--bind', str(ram_overlay), str(spaced_target)], check=True)
                    try:
                        # Confirm st_dev really matches parent (the old heuristic returned 0 here!).
                        self.assertEqual(os.lstat(spaced_target).st_dev, os.lstat(spaced_lower).st_dev)
                        self.assertEqual(spaced_target.read_bytes(), b'mode=prior\n')
                        # Live --ranges replace must detect mountinfo match, detach prior overlay,
                        # reopen underlying `original`, and apply the range recipe cleanly.
                        cmd_live = [str(self.binary), '--ranges', '22'*32, str(source),
                                    str(spaced_target), digest, str(ram)]
                        live = subprocess.run(cmd_live, capture_output=True, text=True, timeout=15)
                        self.assertEqual(live.returncode, 0, live.stdout + live.stderr)
                        self.assertEqual(spaced_target.read_bytes(), original[:4] + b'RAM' + original[7:-3] + b'v2\n')
                        # Unmounting once must reveal the true `original` (not stacked `mode=prior\n`).
                        subprocess.run(['umount', str(spaced_target)], check=True)
                        self.assertEqual(spaced_target.read_bytes(), original)
                    finally:
                        subprocess.run(['umount', '-l', str(spaced_target)], capture_output=True)
                finally:
                    subprocess.run(['umount', '-l', str(spaced_lower)], check=True)

                # Verify O_NOATIME EPERM fallback for a non-owner unprivileged process.
                os.chmod(root, 0o755)
                os.chmod(source, 0o644)
                probe_target = root / 'noatime-probe.prop'
                probe_target.write_bytes(original)
                os.chmod(probe_target, 0o644)
                unpriv_bin = root / 'fenestra-file-overlay'
                shutil.copy2(self.binary, unpriv_bin)
                os.chmod(unpriv_bin, 0o755)
                non_owner = subprocess.run(
                    [str(unpriv_bin), str(source), str(probe_target), digest, str(ram)],
                    user=65534, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(non_owner.returncode, 0)
                self.assertNotIn('open source:', non_owner.stderr)
                self.assertNotIn('open original:', non_owner.stderr)
                self.assertIn('create private staging directory:', non_owner.stderr)
            finally:
                old.close()
                if published:
                    subprocess.run(['umount', '-l', str(target)], check=True)
                subprocess.run(['umount', '-l', str(lower)], check=True)
                subprocess.run(['umount', '-l', str(ram)], check=True)
