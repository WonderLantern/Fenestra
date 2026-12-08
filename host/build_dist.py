"""Keyless AnyZCam (.zplugin + card FENESTRA/) build and deliverable packager."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

from build_card_fenestra import build_core as build_card_core, build_port as build_card_port
from build_card_loader import build as build_loader
from file_io import atomic_new, sha
from platform_profiles import FENESTRA_VERSION, PROFILES, ROOT, load
from zplugin import build_target_zplugin


def build_embedded(target: str, firmware: Path | str, output: Path | str) -> dict:
    """Compile, verify, and package a standalone embedded Fenestra .zplugin (zero keys)."""
    out = Path(output).resolve()
    if not out.is_relative_to(ROOT / 'build') or out == ROOT / 'build' or out.exists():
        raise ValueError('choose a new output directory beneath build/')
    profile, original = load(target, firmware)
    # Stage the normalized stock application image inside a sibling temp or pass directly if size==bytes;
    # all underlying builders call platform_profiles.load() which handles EG, 128 MiB P0, and EG+CRC16.
    fw_arg = str(Path(firmware).resolve(strict=True))
    if target == 'zr-c110':
        command = [
            'build_c110_menu.py', '--firmware', fw_arg, '--output-dir', str(out),
            '--native-capture', '--sensor-trace', '--event-trace',
        ]
        candidate_path = out / 'c110-menu.snapshot'
    elif target == 'z9-c532':
        command = ['build_z9_core.py', '--firmware', fw_arg, '--output-dir', str(out)]
        candidate_path = out / 'z9-core.main'
    else:
        raise ValueError(f'unknown target {target!r}')

    subprocess.run([sys.executable, '-B', str(ROOT / 'host' / command[0]), *command[1:]], cwd=ROOT, check=True)
    subprocess.run([
        sys.executable, '-B', str(ROOT / 'host/verify_platform_build.py'),
        '--target', target, '--firmware', fw_arg,
        '--build', str(out), '--output', str(out / 'verification.json'),
    ], cwd=ROOT, check=True)

    candidate = candidate_path.read_bytes()
    zplugin_name = profile['zplugin']['name']
    zp = build_target_zplugin(target, original, candidate, out / zplugin_name)
    receipt = dict(
        schema='fenestra.anyzcam-embedded/v1',
        fenestra_version=FENESTRA_VERSION,
        target=target,
        model=zp['model'],
        firmware=zp['firmware_label'],
        original_sha256=profile['sha256'],
        candidate_sha256=sha(candidate),
        zplugin_file=zplugin_name,
        zplugin_bytes=zp['file_bytes'],
        zplugin_sha256=zp['file_sha256'],
        zplugin_records=zp['records'],
        zplugin_literal_bytes=zp['literal_bytes'],
        zplugin_touched_units=zp['touched_units'],
        verification_file='verification.json',
        flashable=False,
    )
    atomic_new(out / 'zplugin.json', (json.dumps(receipt, indent=2) + '\n').encode('utf-8'))
    return receipt


def build_dist(
    targets_firmwares: dict[str, Path],
    output: Path | str,
    *,
    include_embedded: bool = True,
) -> dict:
    """Produce a clean AnyZCam installation bundle: plugins/*.zplugin + shared card/FENESTRA/."""
    if not targets_firmwares:
        raise ValueError('at least one target firmware is required')
    for target in targets_firmwares:
        if target not in PROFILES:
            raise ValueError(f'unknown target {target!r}')
    out = Path(output).resolve()
    if not out.is_relative_to(ROOT / 'build') or out == ROOT / 'build' or out.exists():
        raise ValueError('choose a new output directory beneath build/')

    out.mkdir(parents=True)
    plugins_dir = out / 'plugins'
    card_fenestra = out / 'card' / 'FENESTRA'
    (card_fenestra / 'PORTS').mkdir(parents=True)
    plugins_dir.mkdir(parents=True)
    work = out / '_work'
    work.mkdir(parents=True)

    try:
        core_dir = work / 'card-core'
        core_report = build_card_core(core_dir)
        plugin_entries = []
        card_entries = []

        for target, fw_path in sorted(targets_firmwares.items()):
            fw_resolved = Path(fw_path).resolve(strict=True)

            # 1. Card-boot loader .zplugin (recommended lightweight NOR hook).
            loader_dir = work / f'loader-{target}'
            loader_report = build_loader(target, fw_resolved, loader_dir)
            loader_zp_src = loader_dir / loader_report['zplugin_file']
            loader_zp_dst = plugins_dir / loader_report['zplugin_file']
            atomic_new(loader_zp_dst, loader_zp_src.read_bytes())
            plugin_entries.append(dict(
                kind='card-loader',
                target=target,
                file=f'plugins/{loader_zp_dst.name}',
                bytes=loader_report['zplugin_bytes'],
                sha256=loader_report['zplugin_sha256'],
                records=loader_report['zplugin_records'],
                touched_units=loader_report['zplugin_touched_units'],
                requires_card_files=[loader_report['boot_file']],
            ))

            # 2. Shared Core + per-firmware Port card files (FENESTRA/B_<TAG6>.BIN + PORTS/P_<TAG6>.BIN).
            port_dir = work / f'port-{target}'
            port_report = build_card_port(
                target, fw_resolved, core_dir, port_dir,
                native_capture=True,
                sensor_trace=(target == 'zr-c110'),
                event_trace=(target == 'zr-c110'),
            )
            for rel_card in (port_report['boot_file'], port_report['port_file']):
                src_file = port_dir / rel_card
                dst_file = out / 'card' / rel_card
                raw = src_file.read_bytes()
                atomic_new(dst_file, raw)
                card_entries.append(dict(
                    target=target,
                    firmware_tag=port_report['firmware_tag'],
                    file=f'card/{rel_card}',
                    bytes=len(raw),
                    sha256=sha(raw),
                ))

            # 3. Optional standalone embedded Fenestra .zplugin.
            if include_embedded:
                emb_dir = work / f'embedded-{target}'
                emb_report = build_embedded(target, fw_resolved, emb_dir)
                emb_zp_src = emb_dir / emb_report['zplugin_file']
                emb_zp_dst = plugins_dir / emb_report['zplugin_file']
                atomic_new(emb_zp_dst, emb_zp_src.read_bytes())
                plugin_entries.append(dict(
                    kind='embedded',
                    target=target,
                    file=f'plugins/{emb_zp_dst.name}',
                    bytes=emb_report['zplugin_bytes'],
                    sha256=emb_report['zplugin_sha256'],
                    records=emb_report['zplugin_records'],
                    touched_units=emb_report['zplugin_touched_units'],
                ))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    manifest = dict(
        schema='fenestra.anyzcam-dist/v1',
        fenestra_version=FENESTRA_VERSION,
        installer='https://github.com/AnyZcam',
        targets=sorted(targets_firmwares.keys()),
        core_sha256=core_report['core_sha256'],
        core_bytes=core_report['core_bytes'],
        plugins=plugin_entries,
        card_files=card_entries,
        keys_required=False,
        flashable=False,
    )
    atomic_new(out / 'manifest.json', (json.dumps(manifest, indent=2) + '\n').encode('utf-8'))
    return manifest
