"""Portable Fenestra build and local ciphertext-patch generation entry point."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent/'host'))

def main():
    if sys.argv[1:2] == ['module']:
        from build_sdk_module import main as build_module
        return build_module(sys.argv[2:])
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='build/independently verify a core from an original application component')
    make = commands.add_parser('make-patch', help='decode, build, verify, re-encode and produce ciphertext replacements')
    loader = commands.add_parser('card-loader', help='build an experimental payload-independent card loader')
    payload = commands.add_parser('card-payload', help='wrap a flat AArch64 image for the card loader')
    ranges = commands.add_parser('range-substitution', help='pack multi-version read-only range replacements')
    ranges.add_argument('--manifest', type=Path, required=True)
    ranges.add_argument('--output', type=Path, required=True)
    nor_diff = commands.add_parser('nor-diff', help='generate a self-describing .nor substitution file from original vs patched firmware')
    nor_diff.add_argument('--original', type=Path, required=True)
    nor_diff.add_argument('--patched', type=Path, required=True)
    nor_diff.add_argument('--target', choices=('zr-c110', 'z9-c532'), help='pin target application_sha256 when diffing standalone SNOR_USER or slice files')
    nor_diff.add_argument('--base-offset', type=lambda v: int(v, 0), default=0)
    nor_diff.add_argument('--merge-gap', type=int, default=64)
    nor_diff.add_argument('--no-orig-sha', action='store_true',
                          help='omit per-span original NOR readback SHA-256 for large SNOR_USER data overlays')
    nor_diff.add_argument('--output', type=Path, required=True)
    nor_inspect = commands.add_parser('nor-inspect', help='validate and inspect a .nor substitution file')
    nor_inspect.add_argument('file', type=Path)
    nor_wlm = commands.add_parser('nor-module', help='create a lightweight .wlm that declares external .nor file(s)')
    nor_wlm.add_argument('--target', choices=('zr-c110', 'z9-c532'), required=True)
    nor_wlm.add_argument('--nor', action='append', required=True, help='relative .nor path under FENESTRA/ (repeatable)')
    nor_wlm.add_argument('--pin', action='append', default=[], help='optional local .nor file(s) to pin exact SHA-256 (matched by order)')
    nor_wlm.add_argument('--optional', action='store_true', help='mark declared .nor files as optional if missing on card')
    nor_wlm.add_argument('--output', type=Path, required=True)
    locator = commands.add_parser('locate-profile', help='auto-locate EXPEED 7 firmware bindings and layout by structural signatures')
    locator.add_argument('--firmware', type=Path, required=True)
    locator.add_argument('--compare-target', choices=('zr-c110', 'z9-c532'))
    locator.add_argument('--output', type=Path)
    core = commands.add_parser('card-core', help='build one shared Fenestra BOOT.BIN without firmware inputs')
    port = commands.add_parser('card-port', help='build a camera Port for a shared card Core')
    for c in (build, make, loader, port):
        c.add_argument('--target', choices=('zr-c110', 'z9-c532'), required=True)
        c.add_argument('--firmware', type=Path, required=True)
    build.add_argument('--output', type=Path, required=True)
    make.add_argument('--key', type=Path, required=True, help='private local body key/mask file; never printed')
    make.add_argument('--digest-suffix', type=Path, help='ZR only: private 8-byte digest suffix file')
    make.add_argument('--envelope-key', type=Path, help='ZR r3: user RSA public/private PEM for exact envelope reproduction')
    make.add_argument('--release', choices=('r3', 'custom'), default='r3', help='r3 requires exact reference bytes; custom builds a different, unqualified result')
    make.add_argument('--work', type=Path, required=True)
    make.add_argument('--output', type=Path, required=True)
    loader.add_argument('--output', type=Path, required=True)
    loader.add_argument('--emit-main', action='store_true')
    payload.add_argument('--image', type=Path, required=True)
    payload.add_argument('--entry-offset', type=lambda value:int(value,0), default=0)
    payload.add_argument('--output', type=Path, required=True)
    core.add_argument('--output', type=Path, required=True)
    port.add_argument('--core', type=Path, required=True)
    port.add_argument('--output', type=Path, required=True)
    port.add_argument('--no-native-capture', action='store_true', help='ZR only: omit optional capture hooks')
    port.add_argument('--sensor-trace', action='store_true', help='ZR only: include passive SPI sensor trace hooks')
    port.add_argument('--event-trace', action='store_true', help='ZR only: include passive event trace hooks')
    args = p.parse_args()
    if args.command == 'range-substitution':
        from range_substitution import write
        print(json.dumps(write(args.manifest, args.output), indent=2))
        return
    if args.command == 'nor-diff':
        from nor_file import diff_to_nor, parse_nor
        from cipher_patch import atomic_new
        from platform_profiles import PROFILES
        orig = args.original.resolve(strict=True).read_bytes()
        patched = args.patched.resolve(strict=True).read_bytes()
        target_sha = bytes.fromhex(PROFILES[args.target]['sha256']) if args.target else None
        data = diff_to_nor(orig, patched, base_offset=args.base_offset, merge_gap=args.merge_gap,
                           target_sha256=target_sha, include_orig_sha=not args.no_orig_sha)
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
        from locate_profile import compare_against_target, locate_profile, _hex_json
        from cipher_patch import atomic_new
        located = locate_profile(args.firmware.resolve(strict=True).read_bytes())
        if args.compare_target:
            located['comparison'] = compare_against_target(located, args.compare_target)
        rendered = json.dumps(_hex_json(located), indent=2)
        if args.output:
            atomic_new(args.output, (rendered + '\n').encode('utf-8'))
        print(rendered)
        return
    if args.command == 'nor-module':
        import hashlib
        from pack_module import pack_nor_module
        from platform_profiles import PROFILES
        from cipher_patch import atomic_new
        profile = PROFILES[args.target]
        if args.pin and len(args.pin) != len(args.nor):
            p.error('--pin must match the number of --nor entries')
        decls = []
        for idx, relpath in enumerate(args.nor):
            sha256 = hashlib.sha256(args.pin[idx].resolve(strict=True).read_bytes()).digest() if args.pin else None
            decls.append(dict(path=relpath, sha256=sha256, optional=args.optional))
        data = pack_nor_module(bytes.fromhex(profile['module_identity']), decls)
        atomic_new(args.output, data)
        print(json.dumps(dict(target=args.target, path=str(args.output), bytes=len(data),
                              sha256=hashlib.sha256(data).hexdigest(),
                              module_identity=profile['module_identity'],
                              application_sha256=profile['sha256'],
                              nor_files=args.nor,
                              camera_executed=False), indent=2))
        return
    if args.command == 'card-loader':
        from build_card_loader import build
        print(json.dumps(build(args.target,args.firmware,args.output,emit_main=args.emit_main),indent=2))
        return
    if args.command == 'card-payload':
        from card_payload import write
        print(f'{write(args.image,args.entry_offset,args.output)} bytes written to {args.output}')
        return
    if args.command in ('card-core','card-port'):
        from build_card_fenestra import build_core, build_port
        report = (build_core(args.output) if args.command=='card-core'
                  else build_port(args.target,args.firmware,args.core,args.output,
                                  native_capture=not args.no_native_capture,
                                  sensor_trace=args.sensor_trace,
                                  event_trace=args.event_trace))
        print(json.dumps(report,indent=2))
        return
    from repack import build_core, produce
    if args.command == 'build':
        result = build_core(args.target, args.firmware.resolve(), args.output)
        print(result)
    else:
        result = produce(args.target, args.firmware, args.key, args.digest_suffix, args.work, args.output,
                         release=args.release, envelope_key=args.envelope_key)
        print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
