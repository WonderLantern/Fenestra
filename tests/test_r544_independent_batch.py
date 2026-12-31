"""Portable In-Repo Runner for the R544 Independent C Regression Fixtures.

Stages `include/`, `src/`, `linux/`, and `tests/r544_fixtures/` into an isolated
RAM-backed POSIX workspace (`/dev/shm` on Linux/WSL, `tempfile` fallback elsewhere)
with zero writes to the repository working tree and zero external harness dependency:
  1. Executes all active R544 regression fixtures (`120+` rounds across `R166..R544`)
     in parallel under GCC (`-O2`), verifying 100% `exit_code == 0` and 0
     `REPRO`/`DEFECT`/`VULN` markers.
  2. Executes the 8 historical 00c83d8 bug-reproducer fixtures (`R217, R325, R336,
     R337, R342, R343, R346, R351`), verifying every fixture compiles cleanly
     (0 GCC compile errors) and no longer observes the historical unfixed defect.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import unittest
import uuid

from _native_runner import ensure_gcc_ready, is_native_posix, runner_prefix, _wsl_subprocess_env

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
FIXTURES_DIR = Path(__file__).resolve().parent / 'r544_fixtures'

_POSIX_WORKER_PY = r'''#!/usr/bin/env python3
from __future__ import annotations
import concurrent.futures as cf
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys

def rewrite_script(script: str, gcov_keep: bool) -> str:
    lines = script.replace('\r\n', '\n').replace('\r', '\n').splitlines()
    lines = [s for s in lines if not re.match(r'^\s*python(?:3)?\s+\S*merge_delta\.py\s*$', s)]
    out = '\n'.join(lines) + '\n'
    out = re.sub(r'xargs\s+-P\s*\d+', 'xargs -P1', out)
    out = re.sub(r'(?<![A-Za-z0-9_/-])python(?=\s)', 'python3', out)
    if not gcov_keep:
        out = re.sub(r'\s--coverage\b', '', out)
        out = re.sub(r'^.*\bgcov\b.*$', ': # gcov skipped in fast regression mode', out, flags=re.M)
    else:
        # Strict -O2 harvest: never allow -O0/-O1 supplemental flags to pollute Tier-1 -O2 coverage,
        # and harvest all .gcno/.gcda directly after execution so split sibling TUs are never missed.
        out = re.sub(r'-O[01gs]\b', '-O2', out)
        out = re.sub(r'^.*\bgcov\b.*$', ': # gcov harvested uniformly across all .gcno post-run', out, flags=re.M)
        out = re.sub(r"((?:CFLAGS|flags)=['\"])([^'\"]+)(['\"])",
                     lambda m: m.group(1) + m.group(2) + ' -fprofile-update=atomic' + m.group(3), out)
    def add_bridge(line: str) -> str:
        s = line.strip()
        if (
            s.startswith('gcc ')
            and ' -o ' in f' {s} '
            and ' -c ' not in f' {s} '
            and 'fx_test_runtime_bridge.c' not in s
        ):
            return line.replace(' -o ', ' fx_test_runtime_bridge.c -o ', 1)
        return line
    return '\n'.join(add_bridge(ln) for ln in out.splitlines()) + '\n'

def expand_tokens(tokens: list[str], tu_splits: dict[str, list[str]]) -> list[str]:
    out, seen = [], set()
    for t in tokens:
        if t not in seen:
            out.append(t); seen.add(t)
        for sib in tu_splits.get(t, ()):
            if sib not in seen:
                out.append(sib); seen.add(sib)
    return out

def apply_tu_splits(script: str, tu_splits: dict[str, list[str]]) -> str:
    out = re.sub(
        r"(sources=['\"])([^'\"]+)(['\"])",
        lambda m: m.group(1) + ' '.join(expand_tokens(m.group(2).split(), tu_splits)) + m.group(3),
        script,
    )
    out = re.sub(
        r"(for\s+[A-Za-z_][A-Za-z0-9_]*\s+in\s+)([^;]+)(;\s*do\b[^\n]*source/src/\$\{?)",
        lambda m: m.group(1) + ' '.join(expand_tokens(m.group(2).split(), tu_splits)) + m.group(3),
        out,
    )
    new_lines = []
    for ln in out.splitlines():
        mc = re.match(r'^(\s*gcc\b.*?\s-c\s+)source/src/([A-Za-z0-9_]+)\.c(\s+-o\s+)(\S+?)/?\2\.o(.*)$', ln)
        if mc and mc.group(2) in tu_splits:
            pre, stem, mid, odir, post = mc.groups()
            for s in [stem, *tu_splits[stem]]:
                new_lines.append(f'{pre}source/src/{s}.c{mid}{odir}/{s}.o{post}')
            continue
        def repl_direct(m: re.Match[str]) -> str:
            stem = m.group(1)
            if stem not in tu_splits:
                return m.group(0)
            return ' '.join([f'source/src/{stem}.c', *(f'source/src/{s}.c' for s in tu_splits[stem])])
        if ' -c ' not in f' {ln} ':
            ln = re.sub(r'\bsource/src/([A-Za-z0-9_]+)\.c\b', repl_direct, ln)
        new_lines.append(ln)
    return '\n'.join(new_lines) + '\n'

def run_round(stage: pathlib.Path, rnd: str, tu_splits: dict[str, list[str]], gcov_out: pathlib.Path | None) -> dict:
    work = stage / 'work' / rnd
    rd = work / rnd
    (rd / 'obj').mkdir(parents=True, exist_ok=True)
    src_link = work / 'source'
    if not src_link.exists():
        src_link.symlink_to(stage / 'source', target_is_directory=True)

    fix_root = stage / 'r544_fixtures'
    round_src = fix_root / 'rounds' / rnd
    for sib in (fix_root / 'rounds').glob('R*'):
        if sib.name != rnd and not (work / sib.name).exists():
            (work / sib.name).symlink_to(sib, target_is_directory=True)
    shutil.copytree(round_src, rd, dirs_exist_ok=True)
    if rnd == 'R181':
        sh_src = fix_root / '_shared' / 'R50' / 'tests' / 'module_fixture.h'
        sh_dst = work / 'R50' / 'tests' / 'module_fixture.h'
        sh_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sh_src, sh_dst)

    script_path = round_src / 'reproduce.sh'
    ad_src = fix_root / 'v10_adapter' / rnd
    if ad_src.is_dir():
        if (ad_src / 'tests').is_dir():
            shutil.copytree(ad_src / 'tests', rd / 'tests', dirs_exist_ok=True)
        if (ad_src / 'reproduce.sh').is_file():
            script_path = ad_src / 'reproduce.sh'
    for sname in ('fx_test_runtime_bridge.c', 'fx_ui_control_v2_compat.h'):
        sf = fix_root / 'v10_adapter' / sname
        if sf.is_file():
            shutil.copy2(sf, work / sname)

    raw_script = script_path.read_text(encoding='utf-8', errors='replace')
    raw_script = apply_tu_splits(raw_script, tu_splits)
    replay = rewrite_script(raw_script, gcov_keep=(gcov_out is not None))
    replay_sh = rd / 'replay.sh'
    replay_sh.write_text(replay, encoding='utf-8', newline='\n')

    gcc_tmp = stage / 'gcc_tmp'
    gcc_tmp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({
        'OMP_NUM_THREADS': '1',
        'PYTHONHASHSEED': '0',
        'PYTHONDONTWRITEBYTECODE': '1',
        'TMPDIR': str(gcc_tmp),
        'TEMP': str(gcc_tmp),
        'TMP': str(gcc_tmp),
    })
    proc = subprocess.Popen(
        ['bash', str(replay_sh)],
        cwd=str(work),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors='replace',
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=240)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        rc = 124

    run_log = (rd / 'run.log').read_text(encoding='utf-8', errors='replace') if (rd / 'run.log').is_file() else ''
    combined = out + '\n' + run_log
    compile_err = bool(re.search(r'\berror:\s|collect2:\s+error:|undefined reference to', combined))
    repro_hits = [
        ln.strip()[:200]
        for ln in combined.splitlines()
        if re.search(r'\bREPRO\b|\bDEFECT\b|\bVULN\b', ln)
    ]
    if gcov_out is not None and rc == 0 and not compile_err and not repro_hits:
        r_gcov = gcov_out / rnd
        r_gcov.mkdir(parents=True, exist_ok=True)
        for idx, gcno in enumerate(sorted(work.rglob('*.gcno'))):
            sub_d = r_gcov / f'u{idx:03d}'
            sub_d.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ['gcov', '-j', '-b', '-o', str(gcno.parent), str(gcno)],
                cwd=str(sub_d),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    return {
        'round': rnd,
        'exit_code': rc,
        'compile_error': compile_err,
        'repro_observed': bool(repro_hits),
        'repro_lines': repro_hits[:3],
        'tail': '\n'.join(combined.strip().splitlines()[-12:]),
    }

def main() -> int:
    stage = pathlib.Path(sys.argv[1]).resolve()
    gcov_dir = pathlib.Path(sys.argv[2]).resolve() if len(sys.argv) > 2 and sys.argv[2] else None
    manifest = json.loads((stage / 'r544_fixtures' / 'manifest.json').read_text(encoding='utf-8'))
    src_dir = stage / 'source' / 'src'
    tu_splits = {
        k: [s for s in v if (src_dir / f'{s}.c').is_file()]
        for k, v in manifest['tu_splits'].items()
    }
    tu_splits = {k: v for k, v in tu_splits.items() if v}
    selected = manifest['selected']
    cpus = os.cpu_count() or 4
    jobs = max(1, min(64, cpus, len(selected)))
    results = {}
    with cf.ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = {pool.submit(run_round, stage, rnd, tu_splits, gcov_dir): rnd for rnd in selected}
        for f in cf.as_completed(futs):
            r = f.result()
            results[r['round']] = r
    print(json.dumps({
        'jobs': jobs,
        'active_rounds': manifest['active_regression_rounds'],
        'historical_repro_fixed_rounds': manifest['historical_repro_fixed_rounds'],
        'results': results,
    }))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
'''


def _build_in_memory_tar() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:') as tf:
        for sub in ('include', 'src', 'linux'):
            sroot = ROOT / sub
            if not sroot.is_dir():
                continue
            for p in sorted(sroot.rglob('*')):
                if not p.is_file() or '__pycache__' in p.parts:
                    continue
                data = p.read_bytes()
                ti = tarfile.TarInfo(name='source/' + p.relative_to(ROOT).as_posix())
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))
        for p in sorted(FIXTURES_DIR.rglob('*')):
            if not p.is_file() or '__pycache__' in p.parts:
                continue
            data = p.read_bytes()
            ti = tarfile.TarInfo(name='r544_fixtures/' + p.relative_to(FIXTURES_DIR).as_posix())
            ti.size = len(data)
            ti.mode = 0o755 if p.suffix == '.sh' else 0o644
            tf.addfile(ti, io.BytesIO(data))
        wb = _POSIX_WORKER_PY.encode('utf-8')
        wti = tarfile.TarInfo(name='_r544_worker.py')
        wti.size = len(wb)
        wti.mode = 0o755
        tf.addfile(wti, io.BytesIO(wb))
    return buf.getvalue()


_POSIX_BOOTSTRAP_PY = r'''
import io, os, pathlib, shutil, subprocess, sys, tarfile
tag, want_gcov = sys.argv[1], sys.argv[2] == '1'
base = pathlib.Path('/dev/shm')
if not (base.is_dir() and os.access(base, os.W_OK)):
    base = pathlib.Path(os.environ.get('TMPDIR', '/tmp'))
stage = base / tag
stage.mkdir(parents=True, exist_ok=True)
try:
    raw_in = sys.stdin.buffer.read()
    with tarfile.open(fileobj=io.BytesIO(raw_in), mode='r:') as tf:
        tf.extractall(stage)
    if want_gcov:
        gcov_out = stage / 'gcov_out'
        gcov_out.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([sys.executable, '-B', str(stage / '_r544_worker.py'), str(stage), str(gcov_out)],
                           capture_output=True)
        if r.returncode != 0:
            sys.stderr.buffer.write(r.stdout + b'\n' + r.stderr)
            raise SystemExit(r.returncode)
        (stage / 'report.json').write_bytes(r.stdout)
        out_buf = io.BytesIO()
        with tarfile.open(fileobj=out_buf, mode='w:') as tf:
            tf.add(stage / 'report.json', arcname='report.json')
            tf.add(gcov_out, arcname='gcov_out')
        sys.stdout.buffer.write(out_buf.getvalue())
    else:
        r = subprocess.run([sys.executable, '-B', str(stage / '_r544_worker.py'), str(stage)],
                           capture_output=True)
        if r.returncode != 0:
            sys.stderr.buffer.write(r.stdout + b'\n' + r.stderr)
            raise SystemExit(r.returncode)
        sys.stdout.buffer.write(r.stdout)
finally:
    shutil.rmtree(stage, ignore_errors=True)
'''


def execute_r544_portable_batch(gcov_dest: Path | None = None) -> dict:
    tar_bytes = _build_in_memory_tar()
    tag = f'fx-r544-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    prefix = [] if is_native_posix() else runner_prefix()
    env = os.environ.copy() if is_native_posix() else _wsl_subprocess_env()
    res = subprocess.run(
        [*prefix, 'python3', '-B', '-c', _POSIX_BOOTSTRAP_PY, tag, '1' if gcov_dest is not None else '0'],
        input=tar_bytes,
        env=env,
        capture_output=True,
        timeout=600,
    )
    if res.returncode != 0:
        stderr_txt = res.stderr.decode('utf-8', errors='replace')
        stdout_txt = res.stdout.decode('utf-8', errors='replace')
        raise AssertionError(f'R544 portable batch failed ({res.returncode}):\n{stdout_txt}\n{stderr_txt}')

    if gcov_dest is not None:
        gcov_dest.mkdir(parents=True, exist_ok=True)
        report_data = None
        with tarfile.open(fileobj=io.BytesIO(res.stdout), mode='r:') as tf:
            for m in tf.getmembers():
                rel = Path(m.name)
                if rel.is_absolute() or '..' in rel.parts:
                    raise ValueError(f'Unsafe tar member: {m.name}')
                if m.name == 'report.json':
                    fobj = tf.extractfile(m)
                    assert fobj is not None
                    report_data = json.loads(fobj.read().decode('utf-8'))
                elif m.isfile() and m.name.startswith('gcov_out/'):
                    out_p = gcov_dest / Path(*rel.parts[1:])
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(m)
                    assert fobj is not None
                    out_p.write_bytes(fobj.read())
        assert report_data is not None
        return report_data

    return json.loads(res.stdout.decode('utf-8'))


class R544IndependentBatchTests(unittest.TestCase):
    def test_all_64_r544_independent_c_fixtures_portable(self) -> None:
        ensure_gcc_ready(self)
        self.assertTrue((FIXTURES_DIR / 'manifest.json').is_file())
        report = execute_r544_portable_batch()
        results: dict[str, dict] = report['results']
        active: list[str] = report['active_rounds']
        hist_fixed: list[str] = report['historical_repro_fixed_rounds']

        manifest = json.loads((FIXTURES_DIR / 'manifest.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(active), 120)
        self.assertEqual(len(hist_fixed), 8)
        self.assertEqual(len(results), manifest['selected_count'])
        self.assertEqual(len(results), len(active) + len(hist_fixed))

        failed_active = []
        repro_active = []
        for rnd in active:
            r = results[rnd]
            if r['exit_code'] != 0 or r['compile_error']:
                failed_active.append((rnd, r['exit_code'], r['tail']))
            if r['repro_observed']:
                repro_active.append((rnd, r['repro_lines']))

        self.assertEqual(failed_active, [], f'Active R544 regression fixtures failed: {failed_active}')
        self.assertEqual(repro_active, [], f'Defect markers observed in active R544 fixtures: {repro_active}')

        compile_broken_hist = []
        regressed_hist = []
        for rnd in hist_fixed:
            r = results[rnd]
            if r['compile_error']:
                compile_broken_hist.append((rnd, r['tail']))
            if r['repro_observed']:
                regressed_hist.append((rnd, r['repro_lines']))

        self.assertEqual(compile_broken_hist, [], f'Historical REPRO fixtures failed to compile: {compile_broken_hist}')
        self.assertEqual(regressed_hist, [], f'Historical fixed bug REPRO regressed: {regressed_hist}')


if __name__ == '__main__':
    unittest.main()
