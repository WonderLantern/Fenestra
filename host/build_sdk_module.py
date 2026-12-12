"""Compile an independent AArch64 .wlm; never rebuild or replace demo."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
from pack_module import pack
from target_c110 import PACKAGE_SHA256, require_module_target
from platform_profiles import PORTABLE_MODULE_IDENTITY, PROFILES
from module_header import PORTABLE_IDENTITY, validate_package

ROOT = Path(__file__).resolve().parents[1]
_WINDOWS_RESERVED_IDS = frozenset(
    {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}
)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('--id', required=True)
    p.add_argument('--native', action='store_true', help='build a v4 native resident extension')
    p.add_argument('--include-dir', type=Path, action='append', default=[])
    p.add_argument('--library', type=Path, action='append', default=[])
    p.add_argument('--debug', action='store_true', help='keep source line information and frame pointers')
    p.add_argument('--source', dest='support', type=Path, action='append', default=[], help='additional owned C translation unit')
    p.add_argument('--nor', action='append', default=[], help='declare external .nor file relative to FENESTRA/ (repeatable)')
    p.add_argument('--nor-pin', type=Path, action='append', default=[], help='optional local .nor file(s) to pin exact SHA-256')
    p.add_argument('--nor-optional', action='store_true', help='mark declared .nor files as optional if missing on card')
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--required', type=lambda x: int(x, 0), default=None)
    p.add_argument('--optimize', choices=('2', 's', 'z'), default='2', help='LLVM optimization level; s/z reduce card package size')
    p.add_argument('--simd', action='store_true', help='enable module FP/Advanced SIMD; requires the new core capability')
    p.add_argument('--optional', type=lambda x: int(x, 0), default=0,
                   help='reserved optional-capability mask; must be 0 in v1.0')
    p.add_argument('--timeout', type=int, default=60,
                   help='per-invocation compiler/linker timeout in seconds (default: 60)')
    p.add_argument('--native-stack-bytes', type=lambda x: int(x, 0),
                   help='v3: owned RTOS task stack, 32768..8388608 bytes, page aligned')
    p.add_argument('--user-stack-bytes', type=lambda x: int(x, 0),
                   help='v3: EL0 module stack, 4096..8388608 bytes, page aligned')
    p.add_argument('--target', choices=tuple(PROFILES), default='zr-c110')
    p.add_argument('--portable', action='store_true',
                   help='build a cross-target portable EL0 service-ABI .wlm (no --native, FX_SDK_NATIVE, or --nor)')
    p.add_argument('--feature-id', help='logical cross-body feature ID for <id>.manifest.json (ROAD-01 / ROAD-04)')
    p.add_argument('--version', default='1.0.0', help='module SemVer version for manifest output (default: 1.0.0)')
    p.add_argument('--sdk-min', help='minimum Fenestra SDK version for manifest output (default: current SDK)')
    p.add_argument('--sdk-max', help='exclusive maximum Fenestra SDK version for manifest output')
    p.add_argument('--requires', action='append', default=[],
                   help='dependency spec [optional:]<feature_id>[>=min][,<max] or [optional:]service:<name>')
    p.add_argument('--provides', action='append', default=[], help='named service exported by this module (repeatable)')
    p.add_argument('--conflicts', action='append', default=[], help='mutually exclusive feature_id (repeatable)')
    p.add_argument('--emit-manifest', action='store_true', help='write <id>.manifest.json (fenestra.module-manifest/v1)')
    args = p.parse_args(argv)
    if args.required is None:
        args.required = 0x370000 if args.portable else 0x3f0000
    if args.simd:
        args.required |= 0x400000
    if args.portable and (args.native or args.nor or (args.required & 0x80000)):
        p.error('--portable cannot be combined with --native, --nor, or FX_SDK_NATIVE (0x80000)')
    if args.nor_pin and len(args.nor_pin) != len(args.nor):
        p.error('--nor-pin must match the number of --nor entries')
    if args.timeout < 1:
        p.error('--timeout must be a positive integer')
    if args.native and (args.native_stack_bytes is not None or args.user_stack_bytes is not None):
        p.error('native entry uses the Loader stack; create owned RTOS tasks for resident work')
    source, out = args.source.resolve(strict=True), args.output_dir.resolve()
    if source.suffix != '.c' or out == ROOT:
        raise ValueError('C entry source and a new output directory required')
    if out.exists() or out.is_symlink():
        raise FileExistsError(f'output directory already exists: {out}')
    support = [f.resolve(strict=True) for f in args.support]
    if any(f.suffix != '.c' for f in support) or len(set([source, *support])) != 1 + len(support):
        raise ValueError('distinct owned C support sources required')
    include_dirs = [directory.resolve(strict=True) for directory in args.include_dir]
    libraries = [f.resolve(strict=True) for f in args.library]
    if any(f.suffix != '.a' for f in libraries):
        p.error('static .a libraries required')
    row = dict(id=args.id, file=args.id + '.wlm', sha256='00' * 32, bytes=129,
               required=args.required, optional=args.optional, enabled=True)
    if (not args.id or len(args.id) > 15 or args.id in _WINDOWS_RESERVED_IDS or
        any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in args.id) or
        not 0 <= args.required <= 0x7f0000 or args.required & ~0x7f0000 or args.optional):
        raise ValueError('invalid module identity/capabilities')
    clang, linker = shutil.which('clang'), shutil.which('ld.lld')
    if not clang or not linker:
        raise RuntimeError('LLVM required')
    compile_flags = [clang, '--target=aarch64-none-elf', '-std=c11', '-O' + args.optimize, '-Wall', '-Wextra', '-Werror',
                     '-Wconversion', '-Wshadow', '-ffreestanding', '-fno-builtin', *([] if args.simd else ['-mgeneral-regs-only']),
                     '-mstrict-align', '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                     '-fpie', '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include')]
    for directory in include_dirs:
        compile_flags += ['-I', str(directory)]
    if args.debug:
        compile_flags += ['-g', '-fno-omit-frame-pointer']
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f'.{out.name}.stage-', dir=out.parent))
    try:
        obj, elf = stage / 'module.o', stage / 'module.elf'
        objects = []
        dependencies = set()
        for i, path in enumerate([source, *support, ROOT / 'src/memory.c']):
            destination = obj if i == 0 else stage / f'support-{i}.o'
            objects.append(destination)
            dep = stage / f'support-{i}.d'
            subprocess.run([*compile_flags, '-MMD', '-MF', str(dep), '-MT', 'fx_module', '-c', str(path), '-o', str(destination)], check=True, timeout=args.timeout)
            body = dep.read_text(encoding='utf-8').replace('\\\n', '').removeprefix('fx_module:')
            for token in re.findall(r'(?:\\.|[^\s])+', body):
                name = re.sub(r'\\([ #:\\])', r'\1', token)
                dependency = Path(name).resolve(strict=True)
                dependencies.add(dependency)
        subprocess.run([linker, '-m', 'aarch64elf', '-pie', '--no-dynamic-linker', '-Bsymbolic', '--gc-sections',
                        '-z', 'max-page-size=4096', '-e', 'fenestra_native_entry' if args.native else 'fenestra_module_entry',
                        *map(str, objects), *map(str, libraries), '-o', str(elf)], check=True, timeout=args.timeout)
        identity = PORTABLE_MODULE_IDENTITY if args.portable else PROFILES[args.target]['module_identity']
        nor_decls = None
        if args.nor:
            nor_decls = []
            for idx, rel in enumerate(args.nor):
                digest = hashlib.sha256(args.nor_pin[idx].resolve(strict=True).read_bytes()).digest() if args.nor_pin else None
                nor_decls.append(dict(path=rel, sha256=digest, optional=args.nor_optional))
        data = pack(elf.read_bytes(), bytes.fromhex(identity), args.required, entry_abi=2 if args.native else 1,
                    native_stack_bytes=args.native_stack_bytes, user_stack_bytes=args.user_stack_bytes, nor_decls=nor_decls)
        if args.portable:
            if data[24:56] != PORTABLE_IDENTITY:
                raise ValueError('portable module identity differs')
            preflight_targets = {
                name: validate_package(data, bytes.fromhex(profile['module_identity']))
                for name, profile in sorted(PROFILES.items())
            }
            preflight = preflight_targets[next(iter(preflight_targets))]
        else:
            if args.target == 'zr-c110':
                require_module_target(data)
            elif data[24:56] != bytes.fromhex(identity):
                raise ValueError('module target identity differs')
            preflight = validate_package(data, bytes.fromhex(identity))
            preflight_targets = {args.target: preflight}
        row.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), portable=bool(args.portable))
        (stage / row['file']).write_bytes(data)
        sources = [source, *support, *libraries, *sorted(dependencies),
                   ROOT / 'host/build_sdk_module.py', ROOT / 'host/pack_module.py', ROOT / 'host/nor_file.py',
                   ROOT / 'host/target_c110.py', ROOT / 'host/module_header.py', ROOT / 'host/platform_profiles.py', ROOT / 'src/memory.c']
        report = dict(modules=[row], target='portable' if args.portable else args.target, portable=bool(args.portable),
                      preflight=preflight, preflight_targets=preflight_targets, simd=args.simd, optimize=args.optimize,
                      sources={(f.relative_to(ROOT).as_posix() if f.is_relative_to(ROOT) else 'external/' + hashlib.sha256(str(f.parent).encode()).hexdigest()[:12] + '/' + f.name): hashlib.sha256(f.read_bytes()).hexdigest() for f in sources})
        want_manifest = bool(args.emit_manifest or args.feature_id or args.requires or args.provides or args.conflicts or args.sdk_min or args.sdk_max or args.version != '1.0.0')
        if want_manifest:
            from module_manifest import build_manifest, parse_requirement_spec
            from platform_profiles import FENESTRA_VERSION
            manifest_nor = [
                dict(path=d['path'], sha256=d['sha256'].hex() if d['sha256'] else None, optional=bool(d['optional']))
                for d in (nor_decls or [])
            ]
            manifest_doc = build_manifest(
                package_id=args.id,
                feature_id=args.feature_id or args.id,
                version=args.version,
                target='portable' if args.portable else args.target,
                file_name=row['file'],
                entry_abi=2 if args.native else 1,
                sha256=row['sha256'],
                byte_size=row['bytes'],
                required_capabilities=args.required,
                optional_capabilities=args.optional,
                sdk_min=args.sdk_min or FENESTRA_VERSION,
                sdk_max=args.sdk_max,
                requires=[parse_requirement_spec(s) for s in args.requires],
                provides_services=args.provides,
                conflicts=args.conflicts,
                nor_overlays=manifest_nor,
            )
            manifest_file = f'{args.id}.manifest.json'
            (stage / manifest_file).write_text(json.dumps(manifest_doc, indent=2) + '\n', encoding='utf-8')
            report['manifest'] = manifest_file
        (stage / 'module.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        if out.exists() or out.is_symlink():
            raise FileExistsError(f'output directory already exists: {out}')
        stage.rename(out)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
