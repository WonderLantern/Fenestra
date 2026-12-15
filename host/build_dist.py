"""Keyless AnyZCam (.zplugin + card FENESTRA/) build and deliverable packager."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from build_card_fenestra import build_core as build_card_core, build_port as build_card_port
from build_card_loader import CONTROL, LOADER, build as build_loader
from card_payload import ADDRESS, CAPACITY, PIE_MAX_BYTES
from file_io import atomic_new, prepare_output_dir, sha
from platform_profiles import (
    FENESTRA_VERSION,
    PROFILES,
    ROOT,
    SHARED_BOOT_FILENAME,
    load,
    target_build_descriptor,
    validate_target_descriptors,
    validate_unique_firmware_tags,
)
from zplugin import build_target_zplugin


def build_embedded(
    target: str,
    firmware: Path | str,
    output: Path | str,
    *,
    sensor_trace: bool = False,
    event_trace: bool = False,
    overwrite: bool = False,
    timeout: int = 120,
) -> dict:
    """Compile, verify, and package a standalone embedded Fenestra .zplugin (zero keys)."""
    out = prepare_output_dir(output, root=ROOT, overwrite=overwrite, create=False)
    validate_target_descriptors()
    profile, original = load(target, firmware)
    desc = target_build_descriptor(target)
    fw_arg = str(Path(firmware).resolve(strict=True))
    command = [desc['builder'], '--firmware', fw_arg, '--output-dir', str(out), '--timeout', str(timeout)]
    if desc['supports_native_capture']:
        command.append('--native-capture')
    if desc['supports_trace_hooks']:
        if sensor_trace:
            command.append('--sensor-trace')
        if event_trace:
            command.append('--event-trace')
    candidate_path = out / desc['candidate_file']

    try:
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
            safe_format_protection=False,
            nvm_persistence_guard=False,
            flashable=False,
        )
        atomic_new(out / 'zplugin.json', (json.dumps(receipt, indent=2) + '\n').encode('utf-8'))
        return receipt
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise


def build_dist(
    targets_firmwares: dict[str, Path],
    output: Path | str,
    *,
    include_embedded: bool = True,
    sensor_trace: bool = False,
    event_trace: bool = False,
    overwrite: bool = False,
    timeout: int | None = None,
) -> dict:
    """Atomically produce an AnyZCam installation bundle: plugins/*.zplugin + shared card/FENESTRA/."""
    if not targets_firmwares:
        raise ValueError('at least one target firmware is required')
    validate_target_descriptors()
    for target in targets_firmwares:
        if target not in PROFILES:
            raise ValueError(f'unknown target {target!r}')
    out = prepare_output_dir(output, root=ROOT, overwrite=False, create=False) if not overwrite else (
        prepare_output_dir(output, root=ROOT, overwrite=False, create=False)
        if not (Path(output).resolve().exists() or Path(output).resolve().is_symlink())
        else Path(output).resolve()
    )
    if out == ROOT.resolve() or out == out.parent or ROOT.resolve().is_relative_to(out) or out == ROOT.resolve() / 'build':
        raise ValueError(f'refusing unsafe output directory: {out}')

    out.parent.mkdir(parents=True, exist_ok=True)
    staging = out.parent / f'.{out.name}.staging-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    staging.mkdir(parents=False, exist_ok=False)
    plugins_dir = staging / 'plugins'
    card_fenestra = staging / 'card' / 'FENESTRA'
    (card_fenestra / 'PORTS').mkdir(parents=True)
    plugins_dir.mkdir(parents=True)
    work = staging / '_work'
    work.mkdir(parents=True)

    published = False
    try:
        core_dir = work / 'card-core'
        timeout_kw = {'timeout': timeout} if timeout is not None else {}
        core_report = build_card_core(core_dir, **timeout_kw)
        shared_boot_rel = f'FENESTRA/{SHARED_BOOT_FILENAME}'
        shared_boot_bytes = (core_dir / shared_boot_rel).read_bytes()
        atomic_new(staging / 'card' / shared_boot_rel, shared_boot_bytes)
        shared_boot_sha = sha(shared_boot_bytes)

        plugin_entries = []
        card_entries = [dict(
            kind='shared-core',
            targets=sorted(targets_firmwares.keys()),
            file=f'card/{shared_boot_rel}',
            bytes=len(shared_boot_bytes),
            sha256=shared_boot_sha,
        )]
        port_capacity = PIE_MAX_BYTES
        target_budgets = {}

        for target, fw_path in sorted(targets_firmwares.items()):
            fw_resolved = Path(fw_path).resolve(strict=True)

            # 1. Card-boot loader .zplugin (slot 0 'A:' exclusive, lightweight NOR hook).
            loader_dir = work / f'loader-{target}'
            loader_report = build_loader(target, fw_resolved, loader_dir, **timeout_kw)
            loader_zp_src = loader_dir / loader_report['zplugin_file']
            loader_zp_dst = plugins_dir / loader_report['zplugin_file']
            atomic_new(loader_zp_dst, loader_zp_src.read_bytes())

            desc = target_build_descriptor(target)
            # 2. Per-firmware Port (FENESTRA/PORTS/P_<TAG6>.BIN) linked against the single shared Core.
            port_dir = work / f'port-{target}'
            port_report = build_card_port(
                target, fw_resolved, core_dir, port_dir,
                native_capture=bool(desc['supports_native_capture']),
                sensor_trace=bool(sensor_trace and desc['supports_trace_hooks']),
                event_trace=bool(event_trace and desc['supports_trace_hooks']),
                **timeout_kw,
            )
            if port_report['boot_file'] != shared_boot_rel or port_report['boot_sha256'] != shared_boot_sha:
                raise ValueError(f'shared BOOT.BIN mismatch for {target}')
            port_rel = port_report['port_file']
            port_raw = (port_dir / port_rel).read_bytes()
            atomic_new(staging / 'card' / port_rel, port_raw)
            card_entries.append(dict(
                kind='port',
                target=target,
                firmware_tag=port_report['firmware_tag'],
                file=f'card/{port_rel}',
                bytes=len(port_raw),
                sha256=sha(port_raw),
                safe_format_protection=bool(port_report.get('safe_format_protection')),
                nvm_persistence_guard=bool(port_report.get('nvm_persistence_guard')),
            ))

            plugin_entries.append(dict(
                kind='card-loader',
                target=target,
                boot_drive=loader_report['boot_drive'],
                loader_abi=loader_report['loader_abi'],
                file=f'plugins/{loader_zp_dst.name}',
                bytes=loader_report['zplugin_bytes'],
                sha256=loader_report['zplugin_sha256'],
                records=loader_report['zplugin_records'],
                touched_units=loader_report['zplugin_touched_units'],
                loader_bytes=loader_report['loader_bytes'],
                loader_capacity=loader_report['loader_capacity'],
                loader_headroom_bytes=loader_report['loader_headroom_bytes'],
                requires_card_files=[loader_report['boot_file']],
                fenestra_install_files=[shared_boot_rel, port_rel],
                safe_format_protection=bool(port_report.get('safe_format_protection')),
                nvm_persistence_guard=bool(port_report.get('nvm_persistence_guard')),
            ))
            target_budgets[target] = dict(
                firmware_tag=port_report['firmware_tag'],
                port_bytes=port_report['port_bytes'],
                port_rx_bytes=port_report['port_rx_bytes'],
                port_rw_mem_bytes=port_report['port_rw_mem_bytes'],
                port_total_mem_bytes=port_report['port_total_mem_bytes'],
                port_reloc_count=port_report['port_reloc_count'],
                port_core_imports=port_report['port_core_imports'],
                port_capacity=port_capacity,
                port_headroom_bytes=port_capacity - port_report['port_total_mem_bytes'],
                veneer_island_bytes=port_report['veneer_island_bytes'],
                loader_bytes=loader_report['loader_bytes'],
                loader_capacity=loader_report['loader_capacity'],
                loader_headroom_bytes=loader_report['loader_headroom_bytes'],
                routes=port_report['routes'],
            )

            # 3. Optional standalone embedded Fenestra .zplugin.
            if include_embedded:
                emb_dir = work / f'embedded-{target}'
                emb_report = build_embedded(
                    target, fw_resolved, emb_dir,
                    sensor_trace=sensor_trace, event_trace=event_trace,
                    **timeout_kw,
                )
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
                    safe_format_protection=False,
                    nvm_persistence_guard=False,
                ))

        shutil.rmtree(work)
        boot_drives = sorted({p['boot_drive'] for p in plugin_entries if p['kind'] == 'card-loader'})
        manifest = dict(
            schema='fenestra.anyzcam-dist/v1',
            fenestra_version=FENESTRA_VERSION,
            installer='https://github.com/AnyZcam',
            boot_drive=boot_drives[0] if len(boot_drives) == 1 else 'per-target',
            boot_drives=boot_drives,
            payload_format='FNB3+FPI1',
            core_port_abi=core_report['abi'],
            core_abi_sha256=core_report['core_abi_sha256'],
            shared_boot_file=shared_boot_rel,
            targets=sorted(targets_firmwares.keys()),
            core_sha256=core_report['core_sha256'],
            core_bytes=core_report['core_bytes'],
            arena_budget=dict(
                address=ADDRESS,
                capacity=CAPACITY,
                loader_address=LOADER,
                loader_capacity=CONTROL - LOADER,
                pie_ddr_capacity=PIE_MAX_BYTES,
                core_bytes=core_report['core_bytes'],
                core_boot_bytes=core_report['boot_bytes'],
                core_rx_bytes=core_report['rx_bytes'],
                core_rw_mem_bytes=core_report['rw_mem_bytes'],
                core_total_mem_bytes=core_report['total_mem_bytes'],
                core_reloc_count=core_report['reloc_count'],
                core_export_count=core_report['export_count'],
                core_headroom_bytes=PIE_MAX_BYTES - core_report['total_mem_bytes'],
                port_capacity=port_capacity,
                targets=target_budgets,
            ),
            plugins=plugin_entries,
            card_files=card_entries,
            keys_required=False,
            flashable=False,
        )
        atomic_new(staging / 'manifest.json', (json.dumps(manifest, indent=2) + '\n').encode('utf-8'))
        if out.exists() or out.is_symlink():
            if not overwrite:
                raise FileExistsError(f'output directory already exists: {out}')
            if out.is_symlink() or out.is_file():
                out.unlink()
            else:
                shutil.rmtree(out)
        staging.rename(out)
        published = True
        return manifest
    finally:
        if not published:
            shutil.rmtree(staging, ignore_errors=True)
