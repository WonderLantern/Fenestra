"""Keyless Fenestra build and AnyZCam (.zplugin + card FENESTRA/) deliverable entry point."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / 'host'))


def _parse_target_fw_pairs(pairs: list[str]) -> dict[str, Path]:
    from platform_profiles import PROFILES
    out: dict[str, Path] = {}
    for item in pairs:
        if '=' not in item:
            raise ValueError(f'expected <target>=<firmware_path>, got {item!r}')
        target, raw_path = item.split('=', 1)
        target = target.strip()
        if target not in PROFILES:
            raise ValueError(f'unknown target {target!r} (choices: {", ".join(PROFILES)})')
        if target in out:
            raise ValueError(f'duplicate firmware entry for {target!r}')
        out[target] = Path(raw_path).resolve(strict=True)
    return out


def main():
    if sys.argv[1:2] == ['module']:
        from build_sdk_module import main as build_module
        return build_module(sys.argv[2:])
    from platform_profiles import FENESTRA_RELEASE, FENESTRA_VERSION, PROFILES
    targets = tuple(PROFILES)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('-V', '--version', action='version', version=f'Fenestra {FENESTRA_VERSION} ({FENESTRA_RELEASE})')
    commands = p.add_subparsers(dest='command', required=True)

    build = commands.add_parser('build', help='compile, verify, and emit an embedded AnyZCam .zplugin from a stock MAIN/NOR image')
    loader = commands.add_parser('card-loader', help='build a card-boot loader and emit its AnyZCam .zplugin')
    payload = commands.add_parser('card-payload', help='wrap a flat AArch64 image for the card loader')
    core = commands.add_parser('card-core', help='build the shared camera-agnostic Fenestra Core payload without firmware inputs')
    port = commands.add_parser('card-port', help='build a camera Port for a shared card Core')
    sdk_cmd = commands.add_parser('export-sdk', help='export the standalone firmware-free C module SDK')
    sdk_cmd.add_argument('--output', type=Path, required=True)
    sdk_cmd.add_argument('--overwrite', action='store_true', help='replace an existing --output directory atomically')

    dist = commands.add_parser('dist', help='build a complete keyless AnyZCam deliverable bundle (plugins/*.zplugin + shared card/FENESTRA/)')
    dist.add_argument('--firmware', action='append', required=True, metavar='TARGET=PATH',
                      help='stock MAIN/EG or 128 MiB NOR dump for a target, e.g. zr-c110=inputs/eg.b (repeatable)')
    dist.add_argument('--no-embedded', action='store_true', help='emit only card-loader .zplugin(s) + shared card/FENESTRA/ runtime')
    dist.add_argument('--output', type=Path, required=True)
    dist.add_argument('--overwrite', action='store_true', help='replace an existing --output directory atomically')
    dist.add_argument('--timeout', type=int, default=180, help='per-tool compiler/linker timeout in seconds (default: 180)')

    zp_cmd = commands.add_parser('zplugin', help='pack or bundle AnyZCam SAPLUGIN v6/v7 .zplugin files offline')
    zp_cmd.add_argument('--target', choices=targets, help='registered target profile for v6 packing')
    zp_cmd.add_argument('--original', type=Path, help='stock MAIN/EG or 128 MiB NOR dump for v6 packing')
    zp_cmd.add_argument('--patched', type=Path, help='modified MAIN/EG image for v6 packing')
    zp_cmd.add_argument('--bundle', nargs='+', type=Path, help='combine 1..64 existing v6 .zplugin members into a v7 bundle')
    zp_cmd.add_argument('--output', type=Path, required=True)

    zp_chk = commands.add_parser('zplugin-inspect', help='inspect and optionally replay-verify an AnyZCam .zplugin file')
    zp_chk.add_argument('file', type=Path)
    zp_chk.add_argument('--original', type=Path, help='optional stock MAIN/EG or 128 MiB NOR dump to verify CRC-32 preimages and replay SHA-256')
    zp_chk.add_argument('--target', choices=targets, help='optional target profile when --original is a 128 MiB NOR dump or EG+CRC16')

    ranges = commands.add_parser('range-substitution', help='pack multi-version read-only range replacements')
    ranges.add_argument('--manifest', type=Path, required=True)
    ranges.add_argument('--output', type=Path, required=True)

    nor_diff = commands.add_parser('nor-diff', help='generate a self-describing .nor substitution file from original vs patched firmware')
    nor_diff.add_argument('--original', type=Path, required=True)
    nor_diff.add_argument('--patched', type=Path, required=True)
    nor_diff.add_argument('--target', choices=targets, help='pin target application_sha256 when diffing standalone SNOR_USER or slice files')
    nor_diff.add_argument('--base-offset', type=lambda v: int(v, 0), default=None,
                          help='NOR partition base offset (auto-defaults to 0x160000 for EG/MAIN images)')
    nor_diff.add_argument('--merge-gap', type=int, default=64)
    nor_diff.add_argument('--no-orig-sha', action='store_true',
                          help='omit per-span original NOR readback SHA-256 for large SNOR_USER data overlays')
    nor_diff.add_argument('--output', type=Path, required=True)

    nor_inspect = commands.add_parser('nor-inspect', help='validate and inspect a .nor substitution file')
    nor_inspect.add_argument('file', type=Path)

    nor_wlm = commands.add_parser('nor-module', help='create a lightweight .wlm that declares external .nor file(s)')
    nor_wlm.add_argument('--target', choices=targets, required=True)
    nor_wlm.add_argument('--nor', action='append', required=True, help='relative .nor path under FENESTRA/ (repeatable)')
    nor_wlm.add_argument('--pin', action='append', default=[], help='optional local .nor file(s) to pin exact SHA-256 (matched by order)')
    nor_wlm.add_argument('--optional', action='store_true', help='mark declared .nor files as optional if missing on card')
    nor_wlm.add_argument('--lifecycle-tier', choices=('resident', 'oneshot', 'on-demand', 'dormant'), default='resident',
                         help='declarative 4-tier module lifecycle policy (default: resident)')
    nor_wlm.add_argument('--trigger-mask', default='0',
                         help='ON_DEMAND trigger mask (int/hex or comma-separated menu-open,photo-mode,video-mode,usb-connected,live-view; default: 0)')
    nor_wlm.add_argument('--output', type=Path, required=True)

    locator = commands.add_parser('locate-profile', help='auto-locate EXPEED 7 firmware bindings and layout by structural signatures')
    locator.add_argument('--firmware', type=Path, required=True)
    locator.add_argument('--compare-target', choices=targets)
    locator.add_argument('--output', type=Path)

    manifest_cmd = commands.add_parser('manifest', help='resolve module manifests, dependencies, conflicts, and multi-target identities for a card')
    manifest_cmd.add_argument('inputs', nargs='+', type=Path, help='manifest JSON file(s) or directory containing *.manifest.json')
    manifest_cmd.add_argument('--target', choices=targets, required=True)
    manifest_cmd.add_argument('--card-dir', type=Path, help='optional FENESTRA/ directory to check referenced .wlm and .nor files')
    manifest_cmd.add_argument('--sdk-version', default=FENESTRA_VERSION)

    verify_cmd = commands.add_parser('verify', help='run multi-tier portable source, sanitizer, QEMU/Unicorn, and optional ROM/mutant gates')
    verify_cmd.add_argument('--strict', action='store_true', help='fail closed on missing toolchains or unexempted test skips')
    verify_cmd.add_argument('--with-mutants', action='store_true', help='also run the 24-mutant 100%% kill-rate Tier-2 gate')
    verify_cmd.add_argument('--with-auto-mutants', action='store_true', help='also run the 200+ unbiased C11 auto-mutation >=98%% kill-rate Tier-2 gate')
    verify_cmd.add_argument('--with-chaos', action='store_true', help='also run the instruction-quantum preemptive Unicorn ARM64 chaos Tier-2 gate')
    verify_cmd.add_argument('--chaos-seeds', default='20', help='seeds per target for --with-chaos (default: 20)')
    verify_cmd.add_argument('--jobs', type=int, default=None, help='parallel test worker count')
    verify_cmd.add_argument('--firmware', action='append', default=[], metavar='TARGET=PATH',
                            help='optional stock firmware path for Tier-2 ROM/E2E/dist gates (repeatable)')
    verify_cmd.add_argument('--firmware-dir', type=Path, default=None,
                            help='optional directory to auto-discover stock firmware images by SHA-256')
    verify_cmd.add_argument('--tmp-dir', type=Path, default=None, help='isolated temporary directory outside repository root')
    verify_cmd.add_argument('--json-out', type=Path, default=None, help='write machine-readable JSON verification receipt')
    verify_cmd.add_argument('--pattern', default='test_*.py', help='test filename glob pattern (default: test_*.py)')
    verify_cmd.add_argument('--skip-tier0', action='store_true', help='skip Tier-0 static checks')
    verify_cmd.add_argument('--timeout', type=int, default=900, help='per-test-module timeout in seconds (default: 900)')

    for c in (build, loader, port):
        c.add_argument('--target', choices=targets, required=True)
        c.add_argument('--firmware', type=Path, required=True,
                       help='unencrypted stock MAIN/EG image, 128 MiB P0 NOR dump, or EG+CRC16 member (no keys needed)')
    build.add_argument('--output', type=Path, required=True)
    build.add_argument('--overwrite', action='store_true', help='replace an existing --output directory')
    build.add_argument('--timeout', type=int, default=120, help='per-tool compiler/linker timeout in seconds (default: 120)')
    loader.add_argument('--output', type=Path, required=True)
    loader.add_argument('--overwrite', action='store_true', help='replace an existing --output directory')
    loader.add_argument('--timeout', type=int, default=120, help='per-tool compiler/linker timeout in seconds (default: 120)')
    loader.add_argument('--emit-main', action='store_true')
    payload.add_argument('--image', type=Path, required=True)
    payload.add_argument('--entry-offset', type=lambda value: int(value, 0), default=0)
    payload.add_argument('--output', type=Path, required=True)
    core.add_argument('--output', type=Path, required=True)
    core.add_argument('--overwrite', action='store_true', help='replace an existing --output directory')
    core.add_argument('--timeout', type=int, default=180, help='per-tool compiler/linker timeout in seconds (default: 180)')
    port.add_argument('--core', type=Path, required=True)
    port.add_argument('--output', type=Path, required=True)
    port.add_argument('--overwrite', action='store_true', help='replace an existing --output directory')
    port.add_argument('--timeout', type=int, default=180, help='per-tool compiler/linker timeout in seconds (default: 180)')

    args = p.parse_args()
    if getattr(args, 'timeout', 1) < 1:
        p.error('--timeout must be a positive integer')
    if args.command == 'range-substitution':
        from range_substitution import write
        print(json.dumps(write(args.manifest, args.output), indent=2))
        return
    if args.command == 'nor-diff':
        from file_io import atomic_new
        from inspect_nor_layout import decode_layout
        from nor_file import diff_to_nor, parse_nor
        from platform_profiles import BASE, PROFILES
        orig = args.original.resolve(strict=True).read_bytes()
        patched = args.patched.resolve(strict=True).read_bytes()
        target_sha = bytes.fromhex(PROFILES[args.target]['sha256']) if args.target else None
        base_offset = args.base_offset
        split_offsets = ()
        matched_target = args.target
        if not matched_target:
            for tname, tprof in PROFILES.items():
                if len(orig) == tprof['bytes']:
                    matched_target = tname
                    break
        if matched_target and len(orig) == PROFILES[matched_target]['bytes']:
            if base_offset is None:
                base_offset = 0x160000
            elif base_offset == 0:
                raise ValueError(
                    f'MAIN/EG image for {matched_target} starts at NOR offset 0x160000 (not 0); '
                    'omit --base-offset or pass --base-offset 0x160000'
                )
            layout = decode_layout(orig, PROFILES[matched_target]['nor_layout_offset'], BASE)
            solid_ends = [row['mapped_end'] - BASE for row in layout if row['name'] == 'SOLID']
            if solid_ends:
                split_offsets = tuple(solid_ends)
        if base_offset is None:
            base_offset = 0
        data = diff_to_nor(orig, patched, base_offset=base_offset, merge_gap=args.merge_gap,
                           target_sha256=target_sha, include_orig_sha=not args.no_orig_sha,
                           split_offsets=split_offsets)
        atomic_new(args.output, data)
        info = parse_nor(data)
        info['path'] = str(args.output)
        print(json.dumps(info, indent=2))
        return
    if args.command == 'nor-inspect':
        from nor_file import parse_nor
        print(json.dumps(parse_nor(args.file.resolve(strict=True).read_bytes()), indent=2))
        return
    if args.command == 'locate-profile':
        from file_io import atomic_new
        from locate_profile import _hex_json, compare_against_target, locate_profile, normalize_locate_firmware
        raw = normalize_locate_firmware(args.firmware.resolve(strict=True).read_bytes(), args.compare_target)
        located = locate_profile(raw)
        if args.compare_target:
            located['comparison'] = compare_against_target(located, args.compare_target)
        rendered = json.dumps(_hex_json(located), indent=2)
        if args.output:
            atomic_new(args.output, (rendered + '\n').encode('utf-8'))
        print(rendered)
        return
    if args.command == 'nor-module':
        import hashlib
        from file_io import atomic_new
        from module_header import LIFECYCLE_TIER_NAMES, LIFECYCLE_TIERS, parse_lifecycle_tier, parse_trigger_mask
        from pack_module import pack_nor_module
        from platform_profiles import PROFILES
        profile = PROFILES[args.target]
        if args.pin and len(args.pin) != len(args.nor):
            p.error('--pin must match the number of --nor entries')
        try:
            tier = parse_lifecycle_tier(args.lifecycle_tier)
            tmask = parse_trigger_mask(args.trigger_mask)
            if tmask and tier != LIFECYCLE_TIERS['on-demand']:
                raise ValueError('--trigger-mask requires --lifecycle-tier on-demand')
        except ValueError as exc:
            p.error(str(exc))
        decls = []
        for idx, relpath in enumerate(args.nor):
            sha256 = hashlib.sha256(args.pin[idx].resolve(strict=True).read_bytes()).digest() if args.pin else None
            decls.append(dict(path=relpath, sha256=sha256, optional=args.optional))
        data = pack_nor_module(bytes.fromhex(profile['module_identity']), decls,
                               lifecycle_tier=tier, trigger_mask=tmask)
        atomic_new(args.output, data)
        print(json.dumps(dict(target=args.target, path=str(args.output), bytes=len(data),
                              sha256=hashlib.sha256(data).hexdigest(),
                              module_identity=profile['module_identity'],
                              application_sha256=profile['sha256'],
                              lifecycle_tier=LIFECYCLE_TIER_NAMES[tier],
                              trigger_mask=tmask,
                              nor_files=args.nor,
                              camera_executed=False), indent=2))
        return
    if args.command == 'zplugin':
        from zplugin import build_target_zplugin, build_zplugin_bundle
        from platform_profiles import PROFILES, read_stock_application
        if args.bundle:
            if args.target or args.original or args.patched:
                p.error('--bundle cannot be combined with --target/--original/--patched')
            print(json.dumps(build_zplugin_bundle(args.bundle, args.output), indent=2))
            return
        if not (args.target and args.original and args.patched):
            p.error('v6 zplugin packing requires --target, --original, and --patched (or use --bundle)')
        orig = read_stock_application(PROFILES[args.target], args.original.resolve(strict=True))
        patched = args.patched.resolve(strict=True).read_bytes()
        print(json.dumps(build_target_zplugin(args.target, orig, patched, args.output), indent=2))
        return
    if args.command == 'zplugin-inspect':
        from zplugin import inspect_zplugin
        from platform_profiles import PROFILES, read_stock_application
        orig = None
        base_off, unit_sz = 0x160000, 0x20000
        if args.target:
            zp_cfg = PROFILES[args.target]['zplugin']
            base_off, unit_sz = zp_cfg['base'], zp_cfg['unit_bytes']
        if args.original:
            orig_path = args.original.resolve(strict=True)
            orig = (read_stock_application(PROFILES[args.target], orig_path)
                    if args.target else orig_path.read_bytes())
        print(json.dumps(inspect_zplugin(
            args.file.resolve(strict=True).read_bytes(),
            original=orig, base_offset=base_off, unit_bytes=unit_sz,
        ), indent=2))
        return
    if args.command == 'dist':
        from build_dist import build_dist
        pairs = _parse_target_fw_pairs(args.firmware)
        print(json.dumps(build_dist(pairs, args.output, include_embedded=not args.no_embedded,
                                    overwrite=args.overwrite, timeout=args.timeout), indent=2))
        return
    if args.command == 'card-loader':
        from build_card_loader import build as build_loader
        print(json.dumps(build_loader(args.target, args.firmware, args.output,
                                      emit_main=args.emit_main, overwrite=args.overwrite,
                                      timeout=args.timeout), indent=2))
        return
    if args.command == 'card-payload':
        from card_payload import write
        print(f'{write(args.image, args.entry_offset, args.output)} bytes written to {args.output}')
        return
    if args.command in ('card-core', 'card-port'):
        from build_card_fenestra import build_core, build_port
        report = (build_core(args.output, overwrite=args.overwrite, timeout=args.timeout) if args.command == 'card-core'
                  else build_port(args.target, args.firmware, args.core, args.output,
                                  overwrite=args.overwrite,
                                  timeout=args.timeout))
        print(json.dumps(report, indent=2))
        return
    if args.command == 'export-sdk':
        from export_sdk import export as export_sdk
        res = export_sdk(args.output, overwrite=args.overwrite)
        print(json.dumps({'version': FENESTRA_VERSION, 'files': len(res['files']), 'output': str(args.output)}, indent=2))
        return
    if args.command == 'manifest':
        from module_manifest import load_manifests, resolve_card_set
        manifests = load_manifests(args.inputs)
        card_files = None
        if args.card_dir is not None:
            cdir = args.card_dir.resolve(strict=True)
            card_files = {p.relative_to(cdir).as_posix() for p in cdir.rglob('*') if p.is_file()}
        res = resolve_card_set(manifests, args.target, sdk_version=args.sdk_version, card_files=card_files)
        print(json.dumps(res, indent=2))
        if not res['passed']:
            raise SystemExit(1)
        return
    if args.command == 'build':
        from build_dist import build_embedded
        print(json.dumps(build_embedded(args.target, args.firmware.resolve(strict=True), args.output,
                                        overwrite=args.overwrite, timeout=args.timeout), indent=2))
        return
    if args.command == 'verify':
        from verify_all import run_verify
        rc, _ = run_verify(
            strict=args.strict,
            with_mutants=args.with_mutants,
            with_auto_mutants=args.with_auto_mutants,
            with_chaos=args.with_chaos,
            chaos_seeds=args.chaos_seeds,
            jobs=args.jobs,
            firmware=args.firmware,
            firmware_dir=args.firmware_dir,
            tmp_dir=args.tmp_dir,
            json_out=args.json_out,
            pattern=args.pattern,
            skip_tier0=args.skip_tier0,
            timeout=args.timeout,
        )
        if rc != 0:
            raise SystemExit(rc)
        return


if __name__ == '__main__':
    main()
