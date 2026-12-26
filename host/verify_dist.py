"""Build a multi-camera distribution and verify every produced ``.zplugin``.

All firmware paths are passed explicitly via ``--firmware target=path``; no
local filesystem paths or stock firmware dumps are embedded here.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git_output(repo: Path, args: list[str]) -> str:
    try:
        return subprocess.check_output(['git', *args], cwd=str(repo), text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return '<unknown>'


def _match_target(name: str, targets: list[str], profiles: dict | None = None) -> str | None:
    low = name.lower()
    if profiles is None:
        from platform_profiles import PROFILES as profiles
    # 1. Exact declarative zplugin filename match from targets/*.json.
    for t in targets:
        zp = profiles.get(t, {}).get('zplugin', {})
        for key in ('name', 'loader_name'):
            val = zp.get(key)
            if isinstance(val, str) and val.lower() == low:
                return t
    ordered = sorted(targets, key=len, reverse=True)
    # 2. Match full target identifiers (e.g. zr-c200 vs zr-c110) before generic model prefixes.
    for t in ordered:
        tl = t.lower()
        if tl in low:
            return t
        if '-' in tl:
            model, ver = tl.split('-', 1)
            if f'{model}-fenestra-{ver}' in low:
                return t
    for t in ordered:
        prefix = t.split('-', 1)[0].lower()
        if f'{prefix}-' in low:
            return t
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=REPO_ROOT, help='Repository root (defaults to parent of host/)')
    parser.add_argument('--output', type=Path, required=True, help='Output distribution directory')
    parser.add_argument('--firmware', action='append', required=True, metavar='TARGET=PATH',
                        help='Target firmware input (repeatable)')
    parser.add_argument('--overwrite', action='store_true', help='Pass --overwrite to fenestra.py dist')
    parser.add_argument('--log', type=Path, default=None, help='Optional receipt log path')
    parser.add_argument('--overwrite-log', action='store_true', help='Allow overwriting existing --log')
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    out_dir = args.output.resolve()
    if args.log is not None and args.log.exists() and not args.overwrite_log:
        raise FileExistsError(f'Refusing to overwrite existing log: {args.log}')

    fws: dict[str, str] = {}
    for spec in args.firmware:
        if '=' not in spec:
            parser.error(f'Expected TARGET=PATH for --firmware, got: {spec}')
        target, fw_path = spec.split('=', 1)
        if not target or not fw_path:
            parser.error(f'Invalid --firmware specification: {spec}')
        fws[target] = fw_path

    head = _git_output(repo, ['rev-parse', 'HEAD'])
    status = _git_output(repo, ['status', '-s'])
    cmd = [sys.executable, '-B', 'fenestra.py', 'dist', '--output', str(out_dir)]
    if args.overwrite:
        cmd.append('--overwrite')
    for target, fw_path in fws.items():
        cmd += ['--firmware', f'{target}={fw_path}']

    r = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=600)
    lines = [
        f'HEAD={head}',
        f'GIT_STATUS={status or "<clean>"}',
        f'DIST_RC={r.returncode}',
        '=== DIST STDOUT (FULL) ===',
        r.stdout.rstrip(),
    ]
    if r.stderr.strip():
        lines += ['=== DIST STDERR (FULL) ===', r.stderr.rstrip()]

    inspect_failed = 0
    if r.returncode == 0:
        core_json = out_dir / 'fenestra' / 'core' / 'core-manifest.json'
        if core_json.exists():
            cm = json.loads(core_json.read_text(encoding='utf-8'))
            lines.append(
                f"CORE_ABI={cm.get('core_abi_sha256')} EXPORTS={cm.get('core_export_count')} "
                f"BOOT={cm.get('boot_bin_bytes')} CORE_RX={cm.get('core_rx_bytes')} CORE_RW={cm.get('core_rw_bytes')}"
            )
        else:
            manifests = sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob('*manifest*.json'))
            lines.append(f'MANIFESTS={manifests}')

        lines.append('=== ZPLUGIN-INSPECT (FULL RAW STDOUT/STDERR) ===')
        targets = list(fws.keys())
        inspected = 0
        for zp in sorted(out_dir.rglob('*.zplugin')):
            target = _match_target(zp.name, targets)
            if target is None:
                inspect_failed += 1
                lines.append(f'--- INSPECT {zp.name} (UNMATCHED TARGET) rc=1 ---')
                continue
            inspected += 1
            ir = subprocess.run(
                [sys.executable, '-B', 'fenestra.py', 'zplugin-inspect', str(zp), '--target', target, '--original', fws[target]],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if ir.returncode != 0:
                inspect_failed += 1
            lines.append(f'--- INSPECT {zp.name} ({target}) rc={ir.returncode} ---')
            if ir.stdout.strip():
                lines.append(ir.stdout.rstrip())
            if ir.stderr.strip():
                lines.append('STDERR:\n' + ir.stderr.rstrip())
        lines.append(f'ZPLUGIN_INSPECT_COUNT={inspected} ZPLUGIN_INSPECT_FAILED={inspect_failed}')

        for p in sorted(out_dir.rglob('*.json')):
            if p.name in ('release.json', 'dist.json', 'card-manifest.json', 'manifest.json'):
                lines.append(f'=== {p.relative_to(out_dir).as_posix()} (FULL) ===')
                lines.append(p.read_text(encoding='utf-8').rstrip())

        lines.append('=== BIN SIZES ===')
        for bp in sorted(out_dir.rglob('*')):
            if bp.is_file() and bp.suffix.lower() == '.bin':
                lines.append(f'BIN {bp.relative_to(out_dir).as_posix()}={bp.stat().st_size}')

    out_text = '\n'.join(lines) + '\n'
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        args.log.write_text(out_text, encoding='utf-8', newline='\n')
        print(f'WROTE={args.log} BYTES={args.log.stat().st_size} DIST_RC={r.returncode} INSPECT_FAILED={inspect_failed}')
    else:
        print(out_text)

    if r.returncode != 0:
        if args.log is not None:
            print(out_text[-2000:], file=sys.stderr)
        return r.returncode
    return inspect_failed


if __name__ == '__main__':
    raise SystemExit(main())
