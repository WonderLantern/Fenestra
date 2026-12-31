"""Compile an independent AArch64 .wlm; never rebuild or replace demo."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
from file_io import replace_dir_atomic, rmtree_force, validate_output_dir
from pack_module import pack
from nor_file import parse_nor, validate_nor_relpath
from target_c110 import PACKAGE_SHA256, require_module_target
from platform_profiles import PORTABLE_MODULE_IDENTITY, PROFILES
from profile_registry import default_target
from module_header import (
    BUDGET_MAX,
    BUDGET_MIN,
    LIFECYCLE_TIER_NAMES,
    LIFECYCLE_TIERS,
    PERIOD_MAX,
    PERIOD_MIN,
    PORTABLE_IDENTITY,
    TRIGGER_BITS,
    parse_lifecycle_tier,
    parse_trigger_mask,
    validate_package,
)

ROOT = Path(__file__).resolve().parents[1]
_WINDOWS_RESERVED_IDS = frozenset(
    {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}
)


def _parse_depfile(text: str, *, posix_escape: bool | None = None) -> list[str]:
    """Parse Make-style .d dependency output safely across POSIX and Windows paths."""
    if posix_escape is None:
        posix_escape = os.name != 'nt'
    joined = text.replace('\\\r\n', ' ').replace('\\\n', ' ')
    colon = joined.find(':')
    if colon < 0:
        return []
    body = joined[colon + 1:]
    tokens = []
    cur = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch in ' \t\r\n':
            if cur:
                tokens.append(''.join(cur))
                cur = []
            i += 1
        elif ch == '\\' and i + 1 < n and (body[i + 1] == ' ' or (posix_escape and body[i + 1] == '#')):
            cur.append(body[i + 1])
            i += 2
        elif ch == '$' and i + 1 < n and body[i + 1] == '$':
            cur.append('$')
            i += 2
        else:
            cur.append(ch)
            i += 1
    if cur:
        tokens.append(''.join(cur))
    return tokens


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('--id', required=True)
    p.add_argument('--native', action='store_true', help='build a v4 native resident extension')
    p.add_argument('--include-dir', type=Path, action='append', default=[])
    p.add_argument('--library', type=Path, action='append', default=[])
    p.add_argument('--debug', action='store_true', help='keep source line information and frame pointers')
    p.add_argument('--source', dest='support', type=Path, action='append', default=[], help='additional owned C/C++/asm (.c/.cpp/.cc/.S/.s) translation unit')
    p.add_argument('--simd-source', dest='simd_support', type=Path, action='append', default=[], help='additional C/C++ (.c/.cpp/.cc) translation unit compiled with FP/Advanced SIMD enabled (isolates NEON for --optional 0x400000 builds; .S/.a inputs are not scanned for FP/NEON)')
    p.add_argument('--nor', action='append', default=[], help='declare external .nor file relative to FENESTRA/ (repeatable; portable requires multi-target FNOR v2)')
    p.add_argument('--nor-pin', type=Path, action='append', default=[], help='optional local .nor file(s) to pin exact SHA-256')
    p.add_argument('--nor-optional', action='store_true', help='mark declared .nor files as optional if missing on card')
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--overwrite', action='store_true', help='replace an existing --output-dir atomically')
    p.add_argument('--required', type=lambda x: int(x, 0), default=None)
    p.add_argument('--optimize', choices=('2', 's', 'z'), default='2', help='LLVM optimization level; s/z reduce card package size')
    p.add_argument('--simd', action='store_true', help='enable module FP/Advanced SIMD; requires the new core capability')
    p.add_argument('--optional', type=lambda x: int(x, 0), default=0,
                   help='advisory optional-capability mask recorded in extended .wlm header')
    p.add_argument('--clang', help='path to LLVM clang binary (default: $FENESTRA_CLANG or PATH)')
    p.add_argument('--lld', help='path to LLVM ld.lld binary (default: $FENESTRA_LLD or PATH)')
    p.add_argument('--no-werror', action='store_true', help='do not pass -Werror when compiling external C sources')
    p.add_argument('--timeout', type=int, default=60,
                   help='per-invocation compiler/linker timeout in seconds (default: 60)')
    p.add_argument('--native-stack-bytes', type=lambda x: int(x, 0),
                   help='v3: owned RTOS task stack, 16384..8388608 bytes, page aligned (default: 32768)')
    p.add_argument('--user-stack-bytes', type=lambda x: int(x, 0),
                   help='v3: EL0 module stack, 4096..8388608 bytes, page aligned')
    p.add_argument('--period-ms', type=int, default=None,
                   help=f'advisory worker poll period hint in ms ({PERIOD_MIN}..{PERIOD_MAX})')
    p.add_argument('--budget-ms', type=int, default=None,
                   help=f'advisory worker tick budget hint in ms ({BUDGET_MIN}..{BUDGET_MAX})')
    p.add_argument('--lifecycle-tier', choices=tuple(LIFECYCLE_TIERS), default='resident',
                   help='declarative 4-tier module lifecycle policy (default: resident)')
    p.add_argument('--trigger-mask', default='0',
                   help=f'ON_DEMAND trigger mask (int/hex or comma-separated: {", ".join(TRIGGER_BITS)}; default: 0)')
    p.add_argument('--target', choices=tuple(PROFILES), default=default_target())
    p.add_argument('--portable', action='store_true',
                   help='build a cross-target portable EL0 service-ABI .wlm (forbids --native and FX_SDK_NATIVE; allows multi-target FNOR v2 --nor)')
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
    req_simd = bool(args.required & 0x400000)
    opt_simd = bool(args.optional & 0x400000)
    if args.simd_support and not (req_simd or opt_simd):
        p.error('--simd-source requires FX_SDK_SIMD (0x400000) via --simd/--required or --optional')
    if args.portable and (args.native or (args.required & 0x80000)):
        p.error('--portable cannot be combined with --native or FX_SDK_NATIVE (0x80000)')
    if args.nor_pin and len(args.nor_pin) != len(args.nor):
        p.error('--nor-pin must match the number of --nor entries')
    if args.timeout < 1:
        p.error('--timeout must be a positive integer')
    if args.native and (args.native_stack_bytes is not None or args.user_stack_bytes is not None):
        p.error('native entry uses the Loader stack; create owned RTOS tasks for resident work')
    if args.period_ms is not None and not (PERIOD_MIN <= args.period_ms <= PERIOD_MAX):
        p.error(f'--period-ms must be in {PERIOD_MIN}..{PERIOD_MAX}')
    if args.budget_ms is not None and not (BUDGET_MIN <= args.budget_ms <= BUDGET_MAX):
        p.error(f'--budget-ms must be in {BUDGET_MIN}..{BUDGET_MAX}')
    try:
        lifecycle_tier = parse_lifecycle_tier(args.lifecycle_tier)
        trigger_mask = parse_trigger_mask(args.trigger_mask)
        if trigger_mask and lifecycle_tier != LIFECYCLE_TIERS['on-demand']:
            raise ValueError('--trigger-mask requires --lifecycle-tier on-demand')
    except ValueError as exc:
        p.error(str(exc))
    source = args.source.resolve(strict=True)
    entry_exts = {'.c', '.cpp', '.cc'}
    support_exts = {'.c', '.cpp', '.cc', '.S', '.s'}
    if source.suffix not in entry_exts:
        raise ValueError('C/C++ entry source and a safe output directory required')
    out = validate_output_dir(args.output_dir, root=ROOT, overwrite=args.overwrite)
    support = [f.resolve(strict=True) for f in args.support]
    simd_support = [f.resolve(strict=True) for f in args.simd_support]
    if any(f.suffix not in support_exts for f in support) or any(f.suffix not in entry_exts for f in simd_support):
        raise ValueError('distinct owned C/C++/assembly support sources (.c/.cpp/.cc/.S/.s) and C/C++ --simd-source files (.c/.cpp/.cc) required')
    memory_c = (ROOT / 'src/memory.c').resolve(strict=True)
    if len(set([source, *support, *simd_support, memory_c])) != 2 + len(support) + len(simd_support):
        raise ValueError('distinct owned C/C++/assembly support sources (.c/.cpp/.cc/.S/.s) required')
    simd_support_set = set(simd_support)
    include_dirs = [directory.resolve(strict=True) for directory in args.include_dir]
    libraries = [f.resolve(strict=True) for f in args.library]
    if any(f.suffix != '.a' for f in libraries):
        p.error('static .a libraries required')
    row = dict(id=args.id, file=args.id + '.wlm', sha256='00' * 32, bytes=129,
               required=args.required, optional=args.optional, enabled=True)
    # v1.x discovery and runtime masks are 32-bit (see include/fenestra_services.h:26-27).
    if (not args.id or len(args.id) > 31 or args.id in _WINDOWS_RESERVED_IDS or
        any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in args.id) or
        not 0 <= args.required <= 0xffffffff or
        not 0 <= args.optional <= 0xffffffffffffffff):
        raise ValueError('invalid module identity/capabilities')
    clang_req = args.clang or os.environ.get('FENESTRA_CLANG') or 'clang'
    lld_req = args.lld or os.environ.get('FENESTRA_LLD') or 'ld.lld'
    clang = str(Path(clang_req).resolve()) if Path(clang_req).is_file() else shutil.which(clang_req)
    linker = str(Path(lld_req).resolve()) if Path(lld_req).is_file() else shutil.which(lld_req)
    if not clang or not linker:
        raise RuntimeError('LLVM required')
    warn_flags = ['-Wall', '-Wextra', '-Wconversion', '-Wshadow']
    if not args.no_werror:
        warn_flags.insert(2, '-Werror')
    common_arch = [clang, '--target=aarch64-none-elf', '-O' + args.optimize,
                   '-ffreestanding', '-fno-builtin',
                   '-mstrict-align', '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                   '-fpie', '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                   *(('-DFX_PORTABLE=1',) if args.portable else ()), '-I', str(ROOT / 'include')]
    for directory in include_dirs:
        common_arch += ['-I', str(directory)]
    if args.debug:
        common_arch += ['-g', '-fno-omit-frame-pointer']
    c_flags_scalar = [*common_arch, '-mgeneral-regs-only', '-std=c11', *warn_flags]
    c_flags_simd = [*common_arch, '-std=c11', *warn_flags]
    cpp_flags_scalar = [*common_arch, '-mgeneral-regs-only', '-std=c++17', '-fno-exceptions', '-fno-rtti', '-fno-threadsafe-statics', *warn_flags]
    cpp_flags_simd = [*common_arch, '-std=c++17', '-fno-exceptions', '-fno-rtti', '-fno-threadsafe-statics', *warn_flags]
    asm_flags = [clang, '--target=aarch64-none-elf', '-fpie', '-DFX_FREESTANDING=1',
                 *(('-DFX_PORTABLE=1',) if args.portable else ()), '-I', str(ROOT / 'include')]
    for directory in include_dirs:
        asm_flags += ['-I', str(directory)]
    if args.debug:
        asm_flags += ['-g']
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f'.{out.name}.stage-', dir=out.parent))
    try:
        obj, elf = stage / 'module.o', stage / 'module.elf'
        objects = []
        dependencies = set()
        for i, path in enumerate([source, *support, *simd_support, ROOT / 'src/memory.c']):
            destination = obj if i == 0 else stage / f'support-{i}.o'
            objects.append(destination)
            dep = stage / f'support-{i}.d'
            suf = path.suffix
            # For optional-SIMD builds, only --simd-source TUs drop -mgeneral-regs-only so
            # entry/runtime checks and src/memory.c never emit FP/NEON when CPACR_EL1.FPEN=0b01.
            use_simd_tu = req_simd or (path in simd_support_set)
            if suf == '.c':
                flags = c_flags_simd if use_simd_tu else c_flags_scalar
                cmd = [*flags, '-MMD', '-MF', str(dep), '-MT', 'fx_module', '-c', str(path), '-o', str(destination)]
            elif suf in ('.cpp', '.cc'):
                flags = cpp_flags_simd if use_simd_tu else cpp_flags_scalar
                cmd = [*flags, '-MMD', '-MF', str(dep), '-MT', 'fx_module', '-c', str(path), '-o', str(destination)]
            elif suf == '.S':
                cmd = [*asm_flags, '-MMD', '-MF', str(dep), '-MT', 'fx_module', '-c', str(path), '-o', str(destination)]
            else:
                cmd = [*asm_flags, '-c', str(path), '-o', str(destination)]
            dep_cwd = Path.cwd()
            subprocess.run(cmd, cwd=dep_cwd, check=True, timeout=args.timeout)
            if dep.is_file():
                for name in _parse_depfile(dep.read_text(encoding='utf-8')):
                    cand = Path(name)
                    dependency = (cand if cand.is_absolute() else (dep_cwd / cand)).resolve(strict=True)
                    dependencies.add(dependency)
        link_libs = ['--start-group', *map(str, libraries), '--end-group'] if libraries else []
        subprocess.run([linker, '-m', 'aarch64elf', '-pie', '--no-dynamic-linker', '-Bsymbolic', '--gc-sections',
                        '-z', 'max-page-size=4096', '-e', 'fenestra_native_entry' if args.native else 'fenestra_module_entry',
                        *map(str, objects), *link_libs, '-o', str(elf)], check=True, timeout=args.timeout)
        identity = PORTABLE_MODULE_IDENTITY if args.portable else PROFILES[args.target]['module_identity']
        nor_decls = None
        if args.nor:
            nor_decls = []
            expected_app_sha = PROFILES[args.target]['sha256']
            for idx, rel in enumerate(args.nor):
                norm_rel = validate_nor_relpath(rel)
                digest = None
                is_multi_target = bool(args.portable)
                if args.nor_pin:
                    raw_nor = args.nor_pin[idx].resolve(strict=True).read_bytes()
                    parsed_nor = parse_nor(raw_nor)
                    if args.portable:
                        if parsed_nor.get('version', 1) < 2 or not parsed_nor.get('targets'):
                            raise ValueError('--portable --nor-pin requires a multi-target FNOR v2 file')
                    elif str(parsed_nor.get('target_sha256') or '').lower() != expected_app_sha.lower():
                        targets_raw = parsed_nor.get('targets') or ()
                        if isinstance(targets_raw, dict):
                            target_shas = {k.lower() for k in targets_raw}
                        else:
                            target_shas = {
                                str(t.get('target_sha256', '')).lower()
                                for t in targets_raw if isinstance(t, dict)
                            }
                        if expected_app_sha.lower() not in target_shas:
                            raise ValueError(f'--nor-pin target_sha256 does not match {args.target}')
                    if parsed_nor.get('multi_target'):
                        is_multi_target = True
                    digest = hashlib.sha256(raw_nor).digest()
                nor_decls.append(dict(path=norm_rel, sha256=digest, optional=args.nor_optional,
                                      multi_target=is_multi_target))
        data = pack(elf.read_bytes(), bytes.fromhex(identity), args.required, entry_abi=2 if args.native else 1,
                    native_stack_bytes=args.native_stack_bytes, user_stack_bytes=args.user_stack_bytes,
                    nor_decls=nor_decls, optional_capabilities=args.optional,
                    period_ms=args.period_ms or 0, budget_ms=args.budget_ms or 0,
                    lifecycle_tier=lifecycle_tier, trigger_mask=trigger_mask)
        if args.portable:
            if data[24:56] != PORTABLE_IDENTITY:
                raise ValueError('portable module identity differs')
            preflight_targets = {
                name: validate_package(data, bytes.fromhex(profile['module_identity']))
                for name, profile in sorted(PROFILES.items())
            }
            preflight = preflight_targets[next(iter(preflight_targets))]
        else:
            if PROFILES[args.target].get('require_legacy_c110_pin'):
                require_module_target(data)
            elif data[24:56] != bytes.fromhex(identity):
                raise ValueError('module target identity differs')
            preflight = validate_package(data, bytes.fromhex(identity))
            preflight_targets = {args.target: preflight}
        row.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), portable=bool(args.portable),
                   lifecycle_tier=LIFECYCLE_TIER_NAMES[lifecycle_tier], trigger_mask=trigger_mask)
        (stage / row['file']).write_bytes(data)
        sources = [source, *support, *simd_support, *libraries, *sorted(dependencies),
                   ROOT / 'host/build_sdk_module.py', ROOT / 'host/file_io.py', ROOT / 'host/pack_module.py', ROOT / 'host/nor_file.py',
                   ROOT / 'host/target_c110.py', ROOT / 'host/module_header.py', ROOT / 'host/profile_registry.py', ROOT / 'host/platform_profiles.py', ROOT / 'src/memory.c']
        source_map = {}
        path_keys = {}
        for f in sources:
            raw_bytes = f.read_bytes()
            digest_hex = hashlib.sha256(raw_bytes).hexdigest()
            if f.is_relative_to(ROOT):
                key = f.relative_to(ROOT).as_posix()
            else:
                key = f'external/{digest_hex[:12]}/{f.name}'
            source_map[key] = digest_hex
            path_keys[f] = key
        report = dict(modules=[row], target='portable' if args.portable else args.target, portable=bool(args.portable),
                      preflight=preflight, preflight_targets=preflight_targets, simd=req_simd, optional_simd=opt_simd,
                      simd_sources=[path_keys[f] for f in simd_support], optimize=args.optimize,
                      sources=source_map)
        want_manifest = bool(args.emit_manifest or args.feature_id or args.requires or args.provides or args.conflicts or args.sdk_min or args.sdk_max or args.version != '1.0.0')
        if want_manifest:
            from module_manifest import build_manifest, parse_requirement_spec
            from platform_profiles import FENESTRA_VERSION
            feature_id = args.feature_id or args.id
            if not args.feature_id and feature_id[0] in '_-':
                raise ValueError('module --id starting with "_" or "-" requires an explicit --feature-id starting with [a-z0-9]')
            manifest_nor = []
            for d in (nor_decls or []):
                item = dict(path=d['path'], optional=bool(d['optional']),
                            multi_target=bool(d.get('multi_target')))
                if d['sha256']:
                    item['sha256'] = d['sha256'].hex()
                manifest_nor.append(item)
            manifest_doc = build_manifest(
                package_id=args.id,
                feature_id=feature_id,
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
        replace_dir_atomic(stage, out, overwrite=args.overwrite)
    except BaseException:
        rmtree_force(stage, ignore_errors=True)
        raise
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
