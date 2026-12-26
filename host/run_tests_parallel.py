"""Parallel unit-test runner with isolated temp dirs and optional archive verification.

Passes through caller environment variables (such as ``FENESTRA_WSL_DISTRO``,
``FENESTRA_REQUIRE_SANITIZERS``, and ``FENESTRA_TEST_*_FW``) without hardcoding
machine-specific paths or firmware locations.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SERIAL = (
    'test_qemu_el1_mmu_smp.py',
    'test_qemu_full_binary_e2e.py',
    'test_xip_mmu_bbm_fault_exhaustion.py',
    'test_review_fixes_b4870e7.py',
    'test_wsl_sanitizers.py',
)


def _git_output(repo: Path, args: list[str]) -> str:
    try:
        return subprocess.check_output(['git', *args], cwd=str(repo), text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return '<unknown>'


def _verify_git_archive(repo: Path, tmp_root: Path) -> tuple[int, str]:
    stage = Path(tempfile.mkdtemp(dir=str(tmp_root), prefix='fx-src-stage-'))
    tar_path = stage.with_suffix('.tar')
    try:
        with tar_path.open('wb') as f:
            subprocess.run(
                ['git', '-c', 'core.autocrlf=false', 'archive', '--format=tar', 'HEAD'],
                cwd=str(repo),
                stdout=f,
                check=True,
            )
        with tarfile.open(tar_path, 'r:') as tf:
            tf.extractall(stage)
        inv = json.loads((stage / 'SOURCE-INVENTORY.json').read_text(encoding='utf-8'))
        env = os.environ.copy()
        env['TEMP'] = str(tmp_root)
        env['TMP'] = str(tmp_root)
        env['TMPDIR'] = str(tmp_root)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        r = subprocess.run(
            [sys.executable, '-B', 'verify_source.py', '--distribution'],
            cwd=str(stage),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        out = (
            f'ARCHIVE_VERSION={inv.get("version")}\n'
            f'ARCHIVE_EXIT_CODE={r.returncode}\n'
            f'ARCHIVE_STDOUT={r.stdout.strip()}\n'
        )
        if r.stderr.strip():
            out += f'ARCHIVE_STDERR={r.stderr.strip()}\n'
        return r.returncode, out
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        tar_path.unlink(missing_ok=True)


def _run_module(
    repo: Path,
    tmp_root: Path,
    mod: str,
    timeout: int,
) -> tuple[str, int, int, int, float, str, str]:
    t0 = time.monotonic()
    td = Path(tempfile.mkdtemp(dir=str(tmp_root), prefix=f'fx-par-{mod[:-3]}-'))
    env = os.environ.copy()
    env['TEMP'] = str(td)
    env['TMP'] = str(td)
    env['TMPDIR'] = str(td)
    env['FENESTRA_TMP_DIR'] = str(td)
    env['FENESTRA_TMPDIR'] = str(td)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    try:
        r = subprocess.run(
            [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', mod, '-v'],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        dt = time.monotonic() - t0
        so = exc.stdout.decode('utf-8', 'replace') if isinstance(exc.stdout, bytes) else (exc.stdout or '')
        se = exc.stderr.decode('utf-8', 'replace') if isinstance(exc.stderr, bytes) else (exc.stderr or '')
        return (mod, 124, 0, 0, dt, so, se + f'\nTIMEOUT after {timeout}s\n')
    dt = time.monotonic() - t0
    ran_matches = list(re.finditer(r'^Ran (\d+) tests? in [0-9.]+s\s*$', r.stderr, re.M))
    if not ran_matches:
        ran_matches = list(re.finditer(r'^Ran (\d+) tests? in [0-9.]+s\s*$', r.stdout, re.M))
        tail_stream = r.stdout[ran_matches[-1].end():] if ran_matches else r.stdout
    else:
        tail_stream = r.stderr[ran_matches[-1].end():]
    ran = int(ran_matches[-1].group(1)) if ran_matches else 0
    m_skip = re.search(r'^(?:OK|FAILED)\s+\([^\n)]*\bskipped=(\d+)', tail_stream, re.M)
    skipped = int(m_skip.group(1)) if m_skip else 0
    if r.returncode == 0:
        shutil.rmtree(td, ignore_errors=True)
    return (mod, r.returncode, ran, skipped, dt, r.stdout, r.stderr)


def _check_log_target(path: Path | None, overwrite: bool) -> None:
    if path is not None and path.exists() and not overwrite:
        raise FileExistsError(f'Refusing to overwrite existing log: {path}')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=REPO_ROOT, help='Repository root (defaults to parent of host/)')
    parser.add_argument('--workers', type=int, default=min(16, max(1, os.cpu_count() or 1)), help='Parallel worker count')
    parser.add_argument('--tmp-dir', type=Path, default=None, help='Base directory for isolated per-module temp dirs')
    parser.add_argument('--timeout', type=int, default=600, help='Per-module timeout in seconds')
    parser.add_argument('--serial', action='append', default=[], help='Test module filename to run serially (repeatable)')
    parser.add_argument('--pattern', default='test_*.py', help='Glob pattern under tests/')
    parser.add_argument('--log', type=Path, default=None, help='Write summary + failures/skips log')
    parser.add_argument('--raw-log', type=Path, default=None, help='Write complete raw stdout/stderr log')
    parser.add_argument('--overwrite', action='store_true', help='Allow overwriting existing --log / --raw-log files')
    parser.add_argument('--verify-archive', action='store_true', help='Also run verify_source.py --distribution on clean git archive HEAD')
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    if args.workers < 1:
        parser.error('--workers must be >= 1')
    _check_log_target(args.log, args.overwrite)
    _check_log_target(args.raw_log, args.overwrite)

    tmp_root = (args.tmp_dir or Path(os.environ.get('FENESTRA_TMP_DIR') or tempfile.gettempdir())).resolve()
    tmp_root.mkdir(parents=True, exist_ok=True)

    head = _git_output(repo, ['rev-parse', 'HEAD'])
    status = _git_output(repo, ['status', '-s'])
    all_mods = sorted(p.name for p in (repo / 'tests').glob(args.pattern))
    if not all_mods:
        print(f'No test modules matched tests/{args.pattern}', file=sys.stderr)
        return 2
    serial_set = set(DEFAULT_SERIAL) | set(args.serial)
    serial_mods = [m for m in all_mods if m in serial_set]
    parallel_mods = [m for m in all_mods if m not in serial_set]

    archive_rc = 0
    archive_text = ''
    if args.verify_archive:
        archive_rc, archive_text = _verify_git_archive(repo, tmp_root)

    t_all = time.monotonic()
    results: list[tuple[str, int, int, int, float, str, str]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_run_module, repo, tmp_root, m, args.timeout) for m in parallel_mods]
        for fut in as_completed(futs):
            results.append(fut.result())
    for m in serial_mods:
        results.append(_run_module(repo, tmp_root, m, args.timeout))

    results.sort(key=lambda x: x[0])
    total_ran = sum(x[2] for x in results)
    total_skip = sum(x[3] for x in results)
    failed = [x for x in results if x[1] != 0]

    resolved_wsl = '<none>'
    sys.path.insert(0, str(repo / 'tests'))
    try:
        import _native_runner  # type: ignore[import-not-found]
        resolved_wsl = _native_runner.wsl_distro() or '<none>'
    except Exception:
        resolved_wsl = '<unavailable>'

    summary = [
        f'HEAD={head}',
        f'GIT_STATUS={status or "<clean>"}',
        f'CPU_COUNT={os.cpu_count()} MAX_WORKERS={args.workers}',
        (
            f'FENESTRA_REQUIRE_SANITIZERS={os.environ.get("FENESTRA_REQUIRE_SANITIZERS", "0")} '
            f'FENESTRA_WSL_DISTRO={os.environ.get("FENESTRA_WSL_DISTRO", "<auto>")} '
            f'RESOLVED_WSL={resolved_wsl} HOST_CLANG={shutil.which("clang") or "<none>"}'
        ),
    ]
    if args.verify_archive:
        summary.extend(archive_text.rstrip().splitlines())
    if args.raw_log is not None:
        summary.append(f'RAW_LOG={args.raw_log}')
    summary.append(
        f'TOTAL_MODULES={len(results)} TOTAL_RAN={total_ran} TOTAL_SKIPPED={total_skip} '
        f'FAILED={len(failed)} ELAPSED={time.monotonic() - t_all:.1f}s'
    )
    for mod, rc, ran, skip, dt, _, _ in results:
        summary.append(f'  {mod}: rc={rc} ran={ran} skipped={skip} time={dt:.1f}s')

    raw_parts = list(summary) + ['']
    markers: list[str] = []
    for mod, rc, ran, skip, dt, so, se in results:
        raw_parts.append(f'=== {mod} (rc={rc} ran={ran} skipped={skip} time={dt:.1f}s) ===')
        if so.strip():
            raw_parts.append('--- STDOUT ---\n' + so.rstrip())
        if se.strip():
            raw_parts.append('--- STDERR ---\n' + se.rstrip())
        for line in (so + '\n' + se).splitlines():
            if 'SDK_COMPILE_OK' in line:
                markers.append(f'{mod}: {line.strip()}')

    if args.raw_log is not None:
        args.raw_log.parent.mkdir(parents=True, exist_ok=True)
        args.raw_log.write_text('\n'.join(raw_parts) + '\n', encoding='utf-8', newline='\n')

    full_log = '\n'.join(summary) + '\n\n'
    if markers:
        full_log += '=== KEY STDOUT MARKERS ===\n' + '\n'.join(markers) + '\n\n'
    for mod, rc, _, skip, _, so, se in results:
        if rc != 0:
            full_log += f'=== FAILED {mod} (rc={rc}) ===\nSTDOUT:\n{so}\nSTDERR:\n{se}\n'
        elif skip > 0:
            full_log += f'=== SKIPPED DETAILS {mod} (skipped={skip}) ===\n'
            full_log += '\n'.join(l for l in (so + '\n' + se).splitlines() if 'skipped' in l.lower()) + '\n'

    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        args.log.write_text(full_log, encoding='utf-8', newline='\n')

    print('\n'.join(summary))
    if markers:
        print('\n'.join(markers))
    if failed:
        for mod, rc, _, _, _, so, se in failed:
            tail = (so + '\n' + se)[-8000:]
            print(f'FAIL {mod} rc={rc}:\n{tail}')
        return 1
    if archive_rc != 0:
        return archive_rc
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
