"""Host-side module manifest, dependency resolver, and multi-target identity tool (ROAD-01 / ROAD-04).

Separates logical feature identity (`feature_id`, stable across camera bodies
and releases) from on-card package filename stem (`package_id`, e.g. `raw_zr`
vs `raw_z9` on a shared multi-camera memory card) without adding Core boot scan
overhead or modifying card filename conventions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

_HOST_DIR = str(Path(__file__).resolve().parent)
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from platform_profiles import FENESTRA_VERSION, PROFILES

SCHEMA = 'fenestra.module-manifest/v1'
CATALOG_SCHEMA = 'fenestra.card-catalog/v1'

FEATURE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,62}$')
PACKAGE_ID_RE = re.compile(r'^[a-z0-9_-]{1,31}$')
SERVICE_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9._/-]{0,62}$')
SEMVER_RE = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')
SHA256_RE = re.compile(r'^[0-9a-fA-F]{64}$')
WLM_FILE_RE = re.compile(r'^[A-Za-z0-9_-]{1,31}\.wlm$')
_WINDOWS_RESERVED_IDS = {
    'con', 'prn', 'aux', 'nul',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
}

DEFAULT_SDK_CAP_MASK = 0x01ff0000  # FX_SDK_CAPS (bits 16..22) + ACCELERATOR (23) + SUBSTITUTION (24)


def _check_non_bool_int(value, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (lo <= value <= hi):
        raise ValueError(f'invalid {name}: {value!r} (expected integer in [{lo}, {hi}])')
    return value


def _check_safe_rel_path(path: str, name: str) -> str:
    if not isinstance(path, str) or not path or '\\' in path or ':' in path or path.startswith('/'):
        raise ValueError(f'invalid {name}: {path!r}')
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f or ch in '*?"<>|' for ch in path):
        raise ValueError(f'invalid {name}: {path!r}')
    parts = path.split('/')
    for part in parts:
        stem = part.split('.', 1)[0].rstrip(' ').lower()
        if not part or part in ('.', '..') or part[-1] in '. ' or stem in _WINDOWS_RESERVED_IDS:
            raise ValueError(f'invalid {name}: {path!r}')
    return path


def parse_semver(text: str) -> tuple[int, int, int]:
    if not isinstance(text, str):
        raise ValueError(f'invalid semantic version: {text!r}')
    m = SEMVER_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f'expected MAJOR.MINOR.PATCH semantic version, got {text!r}')
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def parse_requirement_spec(spec: str) -> dict:
    """Parse CLI requirement syntax:
       '[optional:]<feature_id>[>=min][,<max]' or '[optional:]service:<name>'.
    """
    raw = spec.strip()
    optional = False
    if raw.startswith('optional:'):
        optional = True
        raw = raw[len('optional:'):].strip()
    if raw.startswith('service:'):
        svc = raw[len('service:'):].strip()
        if not SERVICE_NAME_RE.fullmatch(svc):
            raise ValueError(f'invalid service name in requirement: {spec!r}')
        return dict(service=svc, optional=optional)
    min_v = None
    max_v = None
    if '>=' in raw:
        lhs, rhs = raw.split('>=', 1)
        if ',' in rhs:
            lo, hi = rhs.split(',', 1)
            min_v = lo.strip()
            hi = hi.strip()
            if not hi.startswith('<'):
                raise ValueError(f'expected <MAX bound after comma in {spec!r}')
            max_v = hi[1:].strip()
        else:
            min_v = rhs.strip()
        fid = lhs.strip()
    elif '<' in raw:
        lhs, rhs = raw.split('<', 1)
        fid = lhs.strip()
        max_v = rhs.strip()
    else:
        fid = raw
    if not FEATURE_ID_RE.fullmatch(fid):
        raise ValueError(f'invalid feature_id in requirement: {spec!r}')
    if min_v is not None:
        parse_semver(min_v)
    if max_v is not None:
        parse_semver(max_v)
    if min_v is not None and max_v is not None and parse_semver(min_v) >= parse_semver(max_v):
        raise ValueError(f'empty/inverted version interval in requirement: {spec!r}')
    entry = dict(feature_id=fid, optional=optional)
    if min_v is not None:
        entry['min_version'] = min_v
    if max_v is not None:
        entry['max_version'] = max_v
    return entry


def build_manifest(
    *,
    package_id: str,
    feature_id: str,
    version: str = '1.0.0',
    target: str = 'portable',
    file_name: str | None = None,
    entry_abi: int = 1,
    sha256: str = '',
    byte_size: int = 0,
    required_capabilities: int = 0,
    optional_capabilities: int = 0,
    sdk_min: str = FENESTRA_VERSION,
    sdk_max: str | None = None,
    requires: list[dict] | None = None,
    provides_services: list[str] | None = None,
    conflicts: list[str] | None = None,
    nor_overlays: list[dict] | None = None,
    allow_unknown_target: bool = False,
) -> dict:
    if not isinstance(package_id, str) or not PACKAGE_ID_RE.fullmatch(package_id) or package_id in _WINDOWS_RESERVED_IDS:
        raise ValueError(f'invalid package_id: {package_id!r}')
    if not isinstance(feature_id, str) or not FEATURE_ID_RE.fullmatch(feature_id):
        raise ValueError(f'invalid feature_id: {feature_id!r}')
    parse_semver(version)
    sdk_min_t = parse_semver(sdk_min)
    if sdk_max is not None:
        sdk_max_t = parse_semver(sdk_max)
        if sdk_min_t >= sdk_max_t:
            raise ValueError(f'empty/inverted sdk version interval: [{sdk_min}, {sdk_max})')
    if not isinstance(target, str) or (target != 'portable' and not allow_unknown_target and target not in PROFILES):
        raise ValueError(f'unknown manifest target: {target!r}')
    entry_abi = _check_non_bool_int(entry_abi, 'entry_abi', 1, 2)
    req_caps = _check_non_bool_int(required_capabilities, 'required_capabilities', 0, 0xffffffff)
    opt_caps = _check_non_bool_int(optional_capabilities, 'optional_capabilities', 0, 0xffffffffffffffff)
    byte_size = _check_non_bool_int(byte_size, 'bytes', 0, 64 * 1024 * 1024)
    if not isinstance(sha256, str) or (sha256 != '' and not SHA256_RE.fullmatch(sha256)):
        raise ValueError(f'invalid sha256 digest: {sha256!r}')
    norm_sha = sha256.lower()
    if file_name is None:
        norm_file = f'{package_id}.wlm'
    else:
        if not isinstance(file_name, str) or not WLM_FILE_RE.fullmatch(file_name):
            raise ValueError(f'invalid manifest file name: {file_name!r}')
        if file_name[:-4].lower() in _WINDOWS_RESERVED_IDS:
            raise ValueError(f'reserved manifest file stem: {file_name!r}')
        norm_file = file_name
    norm_nor = []
    if nor_overlays is not None and not isinstance(nor_overlays, list):
        raise ValueError('nor_overlays must be a list')
    for ov in (nor_overlays or []):
        if not isinstance(ov, dict):
            raise ValueError(f'invalid nor_overlays entry: {ov!r}')
        ov_path = _check_safe_rel_path(ov.get('path'), 'nor_overlays.path')
        ov_opt = ov.get('optional', False)
        if not isinstance(ov_opt, bool):
            raise ValueError(f'nor_overlays.optional must be boolean: {ov!r}')
        ov_sha = ov.get('sha256')
        if ov_sha is None:
            ov_sha = ''
        if not isinstance(ov_sha, str) or (ov_sha != '' and not SHA256_RE.fullmatch(ov_sha)):
            raise ValueError(f'invalid nor_overlays.sha256: {ov!r}')
        ov_mt = ov.get('multi_target', False)
        if not isinstance(ov_mt, bool):
            raise ValueError(f'nor_overlays.multi_target must be boolean: {ov!r}')
        entry = dict(ov, path=ov_path, optional=ov_opt)
        if ov_mt:
            entry['multi_target'] = True
        if ov_sha:
            entry['sha256'] = ov_sha.lower()
        else:
            entry.pop('sha256', None)
        norm_nor.append(entry)
    if target == 'portable':
        if entry_abi != 1:
            raise ValueError('portable modules must use EL0 entry_abi=1')
        if req_caps & 0x80000:
            raise ValueError('portable modules cannot require FX_SDK_NATIVE (0x80000)')
        if any(not ov.get('multi_target', False) for ov in norm_nor):
            raise ValueError('portable modules cannot declare target-pinned .nor overlays (set multi_target=True for FNOR v2)')
    if requires is not None and not isinstance(requires, list):
        raise ValueError('requires must be a list')
    norm_req = []
    for item in (requires or []):
        if not isinstance(item, dict):
            raise ValueError(f'invalid requirement entry: {item!r}')
        selectors = [k for k in ('feature_id', 'package_id', 'service') if item.get(k) not in (None, '')]
        if len(selectors) != 1:
            raise ValueError(f'requirement must specify exactly one of feature_id/package_id/service: {item!r}')
        if item.get('feature_id') is not None:
            if not isinstance(item['feature_id'], str) or not FEATURE_ID_RE.fullmatch(item['feature_id']):
                raise ValueError(f'invalid requirement feature_id: {item!r}')
        if item.get('package_id') is not None:
            if (not isinstance(item['package_id'], str) or
                    not PACKAGE_ID_RE.fullmatch(item['package_id']) or
                    item['package_id'] in _WINDOWS_RESERVED_IDS):
                raise ValueError(f'invalid requirement package_id: {item!r}')
        if item.get('service') is not None:
            if not isinstance(item['service'], str) or not SERVICE_NAME_RE.fullmatch(item['service']):
                raise ValueError(f'invalid requirement service: {item!r}')
        min_v = item.get('min_version')
        max_v = item.get('max_version')
        min_t = parse_semver(min_v) if min_v is not None else None
        max_t = parse_semver(max_v) if max_v is not None else None
        if min_t is not None and max_t is not None and min_t >= max_t:
            raise ValueError(f'empty/inverted requirement version interval: {item!r}')
        opt_raw = item.get('optional', False)
        if not isinstance(opt_raw, bool):
            raise ValueError(f'requirement optional must be boolean: {item!r}')
        norm_req.append(dict(item, optional=opt_raw))
    if provides_services is not None and not isinstance(provides_services, list):
        raise ValueError('provides_services must be a list')
    norm_prov = []
    for raw_s in (provides_services or []):
        if not isinstance(raw_s, str):
            raise ValueError(f'invalid provides_services entry: {raw_s!r}')
        s = raw_s.strip()
        if not s:
            continue
        if not SERVICE_NAME_RE.fullmatch(s):
            raise ValueError(f'invalid provides_services entry: {s!r}')
        norm_prov.append(s)
    norm_prov = sorted(set(norm_prov))
    if conflicts is not None and not isinstance(conflicts, list):
        raise ValueError('conflicts must be a list')
    norm_conf = []
    for raw_c in (conflicts or []):
        if not isinstance(raw_c, str):
            raise ValueError(f'invalid conflicts entry: {raw_c!r}')
        c = raw_c.strip()
        if not c:
            continue
        if not FEATURE_ID_RE.fullmatch(c):
            raise ValueError(f'invalid conflicts feature_id: {c!r}')
        norm_conf.append(c)
    norm_conf = sorted(set(norm_conf))
    return dict(
        schema=SCHEMA,
        feature_id=feature_id,
        package_id=package_id,
        file=norm_file,
        version=version,
        target=target,
        portable=(target == 'portable'),
        entry_abi=entry_abi,
        sha256=norm_sha,
        bytes=byte_size,
        sdk_min=sdk_min,
        sdk_max=sdk_max,
        required_capabilities=req_caps,
        optional_capabilities=opt_caps,
        requires=norm_req,
        provides_services=norm_prov,
        conflicts=norm_conf,
        nor_overlays=norm_nor,
    )


def validate_manifest(doc: dict, *, allow_unknown_target: bool = False) -> dict:
    if not isinstance(doc, dict) or doc.get('schema') != SCHEMA:
        raise ValueError(f'expected manifest schema {SCHEMA!r}')
    return build_manifest(
        package_id=doc['package_id'],
        feature_id=doc['feature_id'],
        version=doc['version'],
        target=doc['target'],
        file_name=doc.get('file'),
        entry_abi=doc.get('entry_abi', 1),
        sha256=doc.get('sha256', ''),
        byte_size=doc.get('bytes', 0),
        required_capabilities=doc.get('required_capabilities', 0),
        optional_capabilities=doc.get('optional_capabilities', 0),
        sdk_min=doc.get('sdk_min', FENESTRA_VERSION),
        sdk_max=doc.get('sdk_max'),
        requires=doc.get('requires', []),
        provides_services=doc.get('provides_services', []),
        conflicts=doc.get('conflicts', []),
        nor_overlays=doc.get('nor_overlays', []),
        allow_unknown_target=allow_unknown_target,
    )


def _version_satisfies(ver: tuple[int, int, int], min_s: str | None, max_s: str | None) -> bool:
    if min_s is not None and ver < parse_semver(min_s):
        return False
    if max_s is not None and ver >= parse_semver(max_s):
        return False
    return True


def resolve_card_set(
    manifests: list[dict],
    target: str,
    *,
    sdk_version: str = FENESTRA_VERSION,
    capabilities: int = DEFAULT_SDK_CAP_MASK,
    card_files: set[str] | None = None,
    allow_unknown_target: bool = False,
) -> dict:
    """Resolve a set of manifests deployed together on one shared card for a given camera target.

    - Multiple target-pinned packages sharing one `feature_id` across DIFFERENT
      targets (e.g. `raw_zr` for `zr-c110` and `raw_z9` for `z9-c532`) coexist
      cleanly on one card (ROAD-04).
    - Duplicate `package_id` anywhere on the flat `A:\\FENESTRA\\` card or
      duplicate `feature_id` applicable to the SAME target is reported as an error.
    - Missing required dependencies, version mismatches, missing services,
      mutually exclusive conflicts, SDK version/capability mismatches, missing
      required `.nor` files, and dependency cycles are diagnosed deterministically.
    """
    if not allow_unknown_target and target not in PROFILES:
        raise ValueError(f'unknown target {target!r}')
    sdk_ver = parse_semver(sdk_version)
    validated = [validate_manifest(m, allow_unknown_target=allow_unknown_target) for m in manifests]

    errors: list[dict] = []
    warnings: list[dict] = []
    seen_pkg: dict[str, dict] = {}
    active: list[dict] = []
    foreign: list[dict] = []

    for m in sorted(validated, key=lambda item: (item['package_id'], item['target'])):
        pid = m['package_id']
        if len(pid) > 8:
            warnings.append(dict(code='FAT32_LONG_STEM', package_id=pid,
                                 message=f'package_id {pid!r} exceeds 8 chars (requires exFAT to keep the full on-card ID; FAT32 stores a `~`-mangled 8.3 short name)'))
        if pid in seen_pkg:
            errors.append(dict(code='DUPLICATE_PACKAGE_ID', package_id=pid,
                               message=f'duplicate on-card package_id {pid!r} in flat A:\\FENESTRA\\'))
            continue
        seen_pkg[pid] = m
        if m['target'] == 'portable' or m['target'] == target:
            active.append(m)
        else:
            foreign.append(m)

    by_feature: dict[str, dict] = {}
    by_pkg: dict[str, dict] = {}
    by_service: dict[str, list[dict]] = {}

    for m in active:
        pid = m['package_id']
        fid = m['feature_id']
        by_pkg[pid] = m
        if fid in by_feature:
            errors.append(dict(
                code='DUPLICATE_FEATURE_FOR_TARGET',
                feature_id=fid,
                packages=[by_feature[fid]['package_id'], pid],
                message=f'multiple packages provide feature_id {fid!r} on target {target!r}',
            ))
        else:
            by_feature[fid] = m
        for svc in m['provides_services']:
            by_service.setdefault(svc, []).append(m)

        if not _version_satisfies(sdk_ver, m['sdk_min'], m['sdk_max']):
            errors.append(dict(
                code='SDK_VERSION_INCOMPATIBLE',
                package_id=pid,
                sdk_version=sdk_version,
                sdk_min=m['sdk_min'],
                sdk_max=m['sdk_max'],
            ))
        missing_caps = m['required_capabilities'] & ~capabilities
        if missing_caps:
            errors.append(dict(
                code='MISSING_CAPABILITIES',
                package_id=pid,
                missing_mask=hex(missing_caps),
            ))
        if card_files is not None:
            norm_files = {p.replace('\\', '/').upper() for p in card_files}
            if m['file'].replace('\\', '/').upper() not in norm_files:
                errors.append(dict(code='MISSING_PACKAGE_FILE', package_id=pid, file=m['file']))
            for ov in m['nor_overlays']:
                ov_path = ov.get('path', '')
                if ov_path and ov_path.replace('\\', '/').upper() not in norm_files:
                    rec = dict(code='MISSING_NOR_OVERLAY', package_id=pid, path=ov_path)
                    if ov.get('optional'):
                        warnings.append(rec)
                    else:
                        errors.append(rec)

    # Diagnose duplicate global named-service providers among active packages (MAN-02).
    for svc, provs in sorted(by_service.items()):
        if len(provs) > 1:
            errors.append(dict(
                code='DUPLICATE_SERVICE_PROVIDER',
                service=svc,
                packages=sorted(p['package_id'] for p in provs),
                message=f'multiple active packages provide global service {svc!r} on target {target!r}',
            ))

    # Check dependencies and conflicts among active packages.
    req_edges: dict[str, set[str]] = {m['package_id']: set() for m in active}
    opt_edges: list[tuple[str, str]] = []
    for m in active:
        pid = m['package_id']
        for cf in m['conflicts']:
            if cf in by_feature and by_feature[cf]['package_id'] != pid:
                errors.append(dict(
                    code='CONFLICT',
                    package_id=pid,
                    conflicts_with=by_feature[cf]['package_id'],
                    feature_id=cf,
                ))
        for req in m['requires']:
            opt = bool(req.get('optional'))
            provider = None
            if req.get('feature_id'):
                provider = by_feature.get(req['feature_id'])
            elif req.get('package_id'):
                provider = by_pkg.get(req['package_id'])
            elif req.get('service'):
                provs = by_service.get(req['service'], [])
                if provs:
                    matched = [
                        cand for cand in provs
                        if _version_satisfies(parse_semver(cand['version']), req.get('min_version'), req.get('max_version'))
                    ]
                    provider = matched[0] if matched else provs[0]
            if provider is None:
                entry = dict(code='MISSING_DEPENDENCY', package_id=pid, requirement=req)
                (warnings if opt else errors).append(entry)
                continue
            pver = parse_semver(provider['version'])
            if not _version_satisfies(pver, req.get('min_version'), req.get('max_version')):
                entry = dict(
                    code='DEPENDENCY_VERSION_MISMATCH',
                    package_id=pid,
                    provider_package=provider['package_id'],
                    provider_version=provider['version'],
                    requirement=req,
                )
                (warnings if opt else errors).append(entry)
                continue
            if provider['package_id'] != pid:
                if opt:
                    opt_edges.append((pid, provider['package_id']))
                else:
                    req_edges[pid].add(provider['package_id'])

    def _kahn_order(graph: dict[str, set[str]]) -> tuple[list[str], list[str]]:
        in_deg = {pid: len(deps) for pid, deps in graph.items()}
        rev: dict[str, list[str]] = {pid: [] for pid in graph}
        for pid, deps in graph.items():
            for dep in deps:
                rev[dep].append(pid)
        ready = sorted(pid for pid, deg in in_deg.items() if deg == 0)
        order: list[str] = []
        while ready:
            cur = ready.pop(0)
            order.append(cur)
            for nxt in sorted(rev[cur]):
                in_deg[nxt] -= 1
                if in_deg[nxt] == 0:
                    ready.append(nxt)
                    ready.sort()
        cycle = sorted(pid for pid, deg in in_deg.items() if deg > 0)
        return order, cycle

    def _reachable(graph: dict[str, set[str]], start: str, goal: str) -> bool:
        seen = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(graph.get(node, ()))
        return False

    # Required edges form a hard DAG; optional edges only add soft ordering
    # preferences when they do not introduce a cycle (MAN-03).
    load_order, req_cycle = _kahn_order(req_edges)
    if req_cycle:
        errors.append(dict(code='DEPENDENCY_CYCLE', packages=req_cycle))
    else:
        combined: dict[str, set[str]] = {pid: set(deps) for pid, deps in req_edges.items()}
        for pid, dep in sorted(set(opt_edges)):
            if dep in combined[pid]:
                continue
            if _reachable(combined, dep, pid):
                warnings.append(dict(
                    code='OPTIONAL_DEPENDENCY_CYCLE_IGNORED',
                    package_id=pid,
                    provider_package=dep,
                    message=f'ignoring optional ordering edge {pid!r} -> {dep!r} to avoid cycle',
                ))
            else:
                combined[pid].add(dep)
        load_order, _ = _kahn_order(combined)

    return dict(
        schema=CATALOG_SCHEMA,
        passed=(len(errors) == 0),
        target=target,
        sdk_version=sdk_version,
        active_packages=[m['package_id'] for m in active],
        foreign_packages=[dict(package_id=m['package_id'], target=m['target'], feature_id=m['feature_id']) for m in foreign],
        load_order=load_order,
        errors=errors,
        warnings=warnings,
    )


def load_manifests(paths: list[Path]) -> list[dict]:
    found: list[Path] = []
    for p in paths:
        rp = Path(p).resolve(strict=True)
        if rp.is_dir():
            found.extend(sorted(rp.glob('*.manifest.json')))
        else:
            found.append(rp)
    return [json.loads(fp.read_text(encoding='utf-8')) for fp in found]


def format_loadord(load_order: list[str]) -> str:
    """Format a resolved topological load order as a camera LOADORD.TXT file (SL-11)."""
    lines = ['# Fenestra module load order (generated by module_manifest.py)']
    for pid in load_order:
        if not isinstance(pid, str) or not PACKAGE_ID_RE.fullmatch(pid):
            raise ValueError(f'invalid package_id in load_order: {pid!r}')
        lines.append(pid)
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', nargs='+', type=Path, help='manifest JSON file(s) or directory containing *.manifest.json')
    parser.add_argument('--target', choices=tuple(sorted(PROFILES)), required=True)
    parser.add_argument('--card-dir', type=Path, help='optional FENESTRA/ directory to verify referenced .wlm and .nor files exist')
    parser.add_argument('--sdk-version', default=FENESTRA_VERSION)
    parser.add_argument('--write-loadord', type=Path, help='optional output path for resolved LOADORD.TXT')
    args = parser.parse_args(argv)
    manifests = load_manifests(args.inputs)
    card_files = None
    if args.card_dir is not None:
        cdir = args.card_dir.resolve(strict=True)
        card_files = {p.relative_to(cdir).as_posix() for p in cdir.rglob('*') if p.is_file()}
    result = resolve_card_set(manifests, args.target, sdk_version=args.sdk_version, card_files=card_files)
    if args.write_loadord is not None and result['passed']:
        args.write_loadord.write_text(format_loadord(result['load_order']), encoding='ascii')
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
