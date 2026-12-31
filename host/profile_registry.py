"""Single declarative target-profile registry loaded from ``targets/*.json``.

Every target-specific address, preimage, ABI table, and builder descriptor lives
once in ``targets/<target>.json`` (``schema: "fenestra.target-profile/v1"``).
Legacy policy files without that schema (such as ``targets/nikon-zr.json``) are
ignored cleanly. Adding a new EXPEED 7 camera/firmware requires only dropping a
new declarative JSON profile in ``targets/`` (plus its thin platform HAL folder
when introducing a new camera family).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'fenestra.target-profile/v1'

_REQUIRED_TOP_KEYS = (
    'schema', 'target', 'model', 'version', 'bytes', 'nor_layout_offset',
    'sha256', 'module_identity', 'functions', 'tables', 'native_pages',
    'port', 'zplugin', 'ptp_identity', 'card_boot_hooks', 'card_capacity',
    'build', 'abi_evidence', 'ui_condition_abi', 'displaced_sites',
)


def parse_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f'expected integer or hex string, got bool {value!r}')
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value, 0)
    raise ValueError(f'expected integer or hex string, got {value!r}')


def _check_sha256(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f'{label}: expected 64-hex SHA-256, got {value!r}')
    bytes.fromhex(value)
    return value


def _targets_dir(root: Path | None = None) -> Path:
    return (Path(root) if root is not None else ROOT) / 'targets'


def load_raw_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Discover, validate, and deterministically order all v1 target profiles."""
    tdir = _targets_dir(root)
    if not tdir.is_dir():
        raise ValueError(f'targets directory missing: {tdir}')
    rows: list[tuple[int, str, dict[str, Any]]] = []
    seen: set[str] = set()
    for path in sorted(tdir.glob('*.json')):
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or raw.get('schema') != SCHEMA:
            continue
        missing = [k for k in _REQUIRED_TOP_KEYS if k not in raw]
        if missing:
            raise ValueError(f'{path.name}: missing required profile keys: {missing}')
        target = raw['target']
        if not isinstance(target, str) or target != path.stem:
            raise ValueError(f'{path.name}: target {target!r} must match filename stem {path.stem!r}')
        if target in seen:
            raise ValueError(f'duplicate target profile {target!r}')
        _check_sha256(raw['sha256'], f'{target}.sha256')
        _check_sha256(raw['module_identity'], f'{target}.module_identity')
        seen.add(target)
        order = raw.get('order', 1000)
        if isinstance(order, bool) or not isinstance(order, int):
            raise ValueError(f'{path.name}: order must be an integer')
        rows.append((order, target, raw))
    if not rows:
        raise ValueError(f'no {SCHEMA} profiles found in {tdir}')
    rows.sort(key=lambda item: (item[0], item[1]))
    return {target: doc for _, target, doc in rows}


def list_targets(root: Path | None = None) -> tuple[str, ...]:
    return tuple(load_raw_profiles(root))


def default_target(root: Path | None = None) -> str:
    raw = load_raw_profiles(root)
    for name, doc in raw.items():
        if doc.get('default') is True:
            return name
    return next(iter(raw))


def targets_for_legacy_builder(builder_name: str, root: Path | None = None) -> tuple[str, ...]:
    raw = load_raw_profiles(root)
    return tuple(
        name for name, doc in raw.items()
        if doc.get('builder_spec', {}).get('legacy_builder') == builder_name
    )


def profile_relpath(target: str, root: Path | None = None) -> str:
    raw = load_raw_profiles(root)
    if target not in raw:
        raise ValueError(f'unknown target profile {target!r}')
    return f'targets/{target}.json'


def detect_target_by_sha256(
    sha256_hex: str,
    targets: tuple[str, ...] | list[str] | None = None,
    root: Path | None = None,
) -> str | None:
    raw = load_raw_profiles(root)
    pool = raw.keys() if targets is None else targets
    matched = [name for name in pool if name in raw and raw[name]['sha256'] == sha256_hex]
    if len(matched) == 1:
        return matched[0]
    if len(matched) > 1:
        raise ValueError(f'ambiguous firmware SHA-256 matches multiple targets: {matched}')
    return None


def _decode_build_descriptor(raw_build: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw_build)
    if 'core_hooks' in out and out['core_hooks'] is not None:
        ch = out['core_hooks']
        out['core_hooks'] = {
            'base': {parse_int(a): sym for a, sym in ch['base'].items()},
            'ptp': {parse_int(a): tuple(pair) for a, pair in ch['ptp'].items()},
            'rtos': (parse_int(ch['rtos'][0]), ch['rtos'][1], ch['rtos'][2]),
        }
    ns = dict(out['native_namespace'])
    for key in ('root', 'navigate', 'apply'):
        ns[key] = parse_int(ns[key])
    out['native_namespace'] = ns
    return out


def platform_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Build the runtime ``PROFILES`` mapping consumed by ``host/platform_profiles.py``."""
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        prof: dict[str, Any] = {
            'model': doc['model'],
            'version': doc['version'],
            'bytes': parse_int(doc['bytes']),
            'nor_layout_offset': parse_int(doc['nor_layout_offset']),
            'sha256': doc['sha256'],
            'module_identity': doc['module_identity'],
        }
        if 'ddr_range' in doc and doc['ddr_range'] is not None:
            prof['ddr_range'] = (parse_int(doc['ddr_range'][0]), parse_int(doc['ddr_range'][1]))
        if 'boot_drive' in doc:
            prof['boot_drive'] = doc['boot_drive']
        if 'data_header_offsets' in doc:
            prof['data_header_offsets'] = tuple(parse_int(x) for x in doc['data_header_offsets'])
        if 'namespace_base' in doc:
            prof['namespace_base'] = parse_int(doc['namespace_base'])
        if 'boot_max_drive_index' in doc:
            prof['boot_max_drive_index'] = parse_int(doc['boot_max_drive_index'])
        if 'boot_alias_address' in doc:
            prof['boot_alias_address'] = parse_int(doc['boot_alias_address'])
        if doc.get('require_legacy_c110_pin'):
            prof['require_legacy_c110_pin'] = True
        for about_key in ('port_version', 'port_author', 'port_copyright'):
            if about_key in doc and doc[about_key] is not None:
                if not isinstance(doc[about_key], str) or not doc[about_key]:
                    raise ValueError(f'{target}.{about_key}: expected non-empty string')
                prof[about_key] = doc[about_key]
        prof['functions'] = {k: parse_int(v) for k, v in doc['functions'].items()}
        prof['tables'] = {k: (parse_int(pair[0]), parse_int(pair[1])) for k, pair in doc['tables'].items()}
        np = doc['native_pages']
        prof['native_pages'] = {
            'first': parse_int(np['first']),
            'stop': parse_int(np['stop']),
            'kinds': {int(k): parse_int(v) for k, v in np['kinds'].items()},
        }
        prof['port'] = {k: parse_int(v) for k, v in doc['port'].items()}
        zp = dict(doc['zplugin'])
        zp['base'] = parse_int(zp['base'])
        zp['unit_bytes'] = parse_int(zp['unit_bytes'])
        prof['zplugin'] = zp
        prof['ptp_identity'] = tuple(tuple(group) for group in doc['ptp_identity'])
        prof['card_boot_hooks'] = tuple(parse_int(x) for x in doc['card_boot_hooks'])
        cc = doc['card_capacity']
        prof['card_capacity'] = {
            'chain': [(parse_int(a), parse_int(b)) for a, b in cc['chain']],
            'loop': parse_int(cc['loop']),
            'error': parse_int(cc['error']),
        }
        prof['build'] = _decode_build_descriptor(doc['build'])
        prof['abi_evidence'] = list(doc['abi_evidence'])
        out[target] = prof
    return out


def ui_condition_abi(root: Path | None = None) -> dict[str, tuple[int, int, str]]:
    out: dict[str, tuple[int, int, str]] = {}
    for target, doc in load_raw_profiles(root).items():
        row = doc['ui_condition_abi']
        out[target] = (parse_int(row[0]), parse_int(row[1]), str(row[2]))
    return out


def displaced_sites(root: Path | None = None) -> dict[str, dict[str, int]]:
    return {
        target: {sym: parse_int(addr) for sym, addr in doc['displaced_sites'].items()}
        for target, doc in load_raw_profiles(root).items()
    }


def card_format_specs(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('card_format')
        if raw is None:
            continue
        spec: dict[str, Any] = {}
        for k, v in raw.items():
            if k == 'media_dirs':
                spec[k] = tuple(v)
            elif k.endswith('_before') or k.endswith('_sig'):
                spec[k] = str(v)
            else:
                spec[k] = parse_int(v)
        out[target] = spec
    return out


def nvm_guard_specs(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('nvm_guard')
        if raw is None:
            continue
        spec: dict[str, Any] = {}
        for k, v in raw.items():
            if k == 'block_ids':
                spec[k] = tuple(parse_int(x) for x in v)
            elif k.endswith('_before') or k.endswith('_sig'):
                spec[k] = str(v)
            else:
                spec[k] = parse_int(v)
        out[target] = spec
    return out


def nor_access_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('nor_access')
        if raw is None:
            continue
        spec: dict[str, Any] = {}
        for k, v in raw.items():
            if k in ('store', 'requests'):
                spec[k] = tuple(parse_int(x) for x in v)
            elif k == 'try_lock_checks':
                spec[k] = tuple((parse_int(pc), parse_int(insn)) for pc, insn in v)
            elif k == 'layouts':
                spec[k] = tuple(
                    (parse_int(m), parse_int(reg), parse_int(lk), parse_int(wt), parse_int(ul), tuple(parse_int(g) for g in gaps))
                    for m, reg, lk, wt, ul, gaps in v
                )
            else:
                spec[k] = parse_int(v)
        out[target] = spec
    return out


def nor_cpu_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('nor_cpu')
        if raw is None:
            continue
        spec: dict[str, Any] = {}
        for k, v in raw.items():
            if k == 'extra_protected':
                spec[k] = tuple((parse_int(a), parse_int(b)) for a, b in v)
            elif k in ('spin_try_offs', 'spin_unlock_offs'):
                spec[k] = tuple(parse_int(x) for x in v)
            elif isinstance(v, bool) or k == 'cw_layout':
                spec[k] = v
            else:
                spec[k] = parse_int(v)
        out[target] = spec
    return out


def nor_resource_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('nor_resource')
        if raw is None:
            continue
        spec: dict[str, Any] = {}
        for k, v in raw.items():
            if k == 'latched':
                spec[k] = [
                    (parse_int(rid), parse_int(c), parse_int(s), bool(lnk), parse_int(th), parse_int(st), parse_int(sl))
                    for rid, c, s, lnk, th, st, sl in v
                ]
            elif k == 'direct_latched':
                spec[k] = [
                    (parse_int(rid), parse_int(c), parse_int(bl), parse_int(mv), parse_int(sl))
                    for rid, c, bl, mv, sl in v
                ]
            elif k == 'layout':
                spec[k] = str(v)
            else:
                spec[k] = parse_int(v)
        out[target] = spec
    return out


def font_site_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('font_sites')
        if raw is None:
            continue
        out[target] = {
            'sha256': raw['sha256'],
            'prefix': raw['prefix'],
            'lock': parse_int(raw['lock']),
            'unlock': parse_int(raw['unlock']),
            'line_probe': parse_int(raw['line_probe']),
            'measure': parse_int(raw['measure']),
            'set_layout': parse_int(raw['set_layout']),
            'enter': [parse_int(a) for a in raw['enter']],
        }
    return out


def ui_dispatch_profiles(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('ui_dispatch_sites')
        if raw is None:
            continue
        spec: dict[str, Any] = {
            'sha256': raw['sha256'],
            'poll': parse_int(raw['poll']),
            'wait': parse_int(raw['wait']),
            'event_wait': parse_int(raw['event_wait']),
            'event_group': parse_int(raw['event_group']),
            'current_task': parse_int(raw['current_task']),
            'event_set': parse_int(raw['event_set']),
            'event_set_native': parse_int(raw['event_set_native']),
            'wake_reference': parse_int(raw['wake_reference']),
            'wake_mask': parse_int(raw['wake_mask']),
            'loops': [(parse_int(w), parse_int(p)) for w, p in raw['loops']],
        }
        if 'wake_imm_word_hex' in raw:
            spec['wake_imm_word'] = bytes.fromhex(raw['wake_imm_word_hex'])
        if 'argument_setups' in raw:
            spec['argument_setups'] = {parse_int(k): parse_int(v) for k, v in raw['argument_setups'].items()}
        out[target] = spec
    return out


def c110_display_abi_specs(root: Path | None = None) -> dict[str, tuple[dict[str, int], dict[str, tuple[int, int]], str]]:
    out: dict[str, tuple[dict[str, int], dict[str, tuple[int, int]], str]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_display_abi')
        if raw is None:
            continue
        fns = {k: parse_int(a) for k, a in raw['functions'].items()}
        callers = {k: (parse_int(a), parse_int(sz)) for k, (a, sz) in raw['caller_ranges'].items()}
        out[target] = (fns, callers, str(raw['label']))
    return out


def c110_display_abi_meta(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_display_abi')
        if raw is not None:
            out[target] = {'analysis_capture_sha256': raw.get('analysis_capture_sha256')}
    return out


def c110_file_abi_ranges(root: Path | None = None) -> dict[str, tuple[dict[str, tuple[int, int]], str]]:
    out: dict[str, tuple[dict[str, tuple[int, int]], str]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_file_abi')
        if raw is None:
            continue
        ranges = {k: (parse_int(a), parse_int(sz)) for k, (a, sz) in raw['ranges'].items()}
        out[target] = (ranges, str(raw['label']))
    return out


def c110_file_abi_meta(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_file_abi')
        if raw is not None:
            out[target] = {'analysis_capture_sha256': raw.get('analysis_capture_sha256')}
    return out


def c110_menu_image_configs(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_menu_image')
        if raw is None:
            continue
        out[target] = {
            'version': raw['version'],
            'sha': raw['sha'],
            'bytes': parse_int(raw['bytes']),
            'hooks': {parse_int(a): sym for a, sym in raw['hooks'].items()},
            'ptp_hooks': {parse_int(a): sym for a, sym in raw['ptp_hooks'].items()},
            'ptp_info_hooks': {parse_int(a): sym for a, sym in raw['ptp_info_hooks'].items()},
            'startup_hooks': {parse_int(a): sym for a, sym in raw['startup_hooks'].items()},
            'rtos_hooks': {parse_int(a): sym for a, sym in raw['rtos_hooks'].items()},
            'navigation_hooks': {parse_int(a): sym for a, sym in raw['navigation_hooks'].items()},
            'ui_dispatch_hooks': {parse_int(a): sym for a, sym in raw['ui_dispatch_hooks'].items()},
            'font_scope_hooks': {parse_int(a): sym for a, sym in raw['font_scope_hooks'].items()},
            'font_line_probe': (parse_int(raw['font_line_probe'][0]), raw['font_line_probe'][1]),
        }
    return out


def c110_menu_image_flags(root: Path | None = None) -> dict[str, dict[str, bool]]:
    out: dict[str, dict[str, bool]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('c110_menu_image')
        if raw is not None:
            out[target] = {
                'supports_analysis_capture': bool(raw.get('supports_analysis_capture', False)),
            }
    return out


def builder_specs(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('builder_spec')
        if raw is None:
            continue
        spec: dict[str, Any] = {
            'mode': raw['mode'],
            'legacy_builder': raw.get('legacy_builder'),
            'platform_dir': raw['platform_dir'],
            'platform_sources': list(raw['platform_sources']),
            'linker_script': raw['linker_script'],
            'symbol_prefix': raw['symbol_prefix'],
            'debug_identity_arrays': list(raw['debug_identity_arrays']),
        }
        if 'menu_hooks' in raw:
            spec['menu_hooks'] = {parse_int(a): sym for a, sym in raw['menu_hooks'].items()}
        if 'ptp_preimages' in raw:
            spec['ptp_preimages'] = {parse_int(a): (pair[0], pair[1]) for a, pair in raw['ptp_preimages'].items()}
        if 'addr_map' in raw:
            spec['addr_map'] = {
                k: (v if k.endswith('_STR') else parse_int(v))
                for k, v in raw['addr_map'].items()
            }
        if 'sysc_event_table' in raw:
            tbl = raw['sysc_event_table']
            spec['sysc_event_table'] = {
                'address': parse_int(tbl['address']),
                'stride': parse_int(tbl['stride']),
                'error_label': tbl['error_label'],
                'events': tuple((parse_int(ev), name.encode('ascii')) for ev, name in tbl['events']),
            }
        out[target] = spec
    return out


def zr_target_hooks(root: Path | None = None) -> dict[str, tuple[dict[int, str], dict[int, tuple[str, str]]]]:
    out: dict[str, tuple[dict[int, str], dict[int, tuple[str, str]]]] = {}
    for target, spec in builder_specs(root).items():
        if 'menu_hooks' in spec and 'ptp_preimages' in spec:
            out[target] = (spec['menu_hooks'], spec['ptp_preimages'])
    return out


def zr_addr_maps(root: Path | None = None) -> dict[str, dict[str, Any]]:
    return {
        target: spec['addr_map']
        for target, spec in builder_specs(root).items()
        if 'addr_map' in spec
    }


def observation_specs(root: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for target, doc in load_raw_profiles(root).items():
        raw = doc.get('observation')
        if raw is None:
            continue
        out[target] = {
            'base_sha256': raw['base_sha256'],
            'package_sha256': raw['package_sha256'],
            'pool_start': parse_int(raw['pool_start']),
            'pool_end': parse_int(raw['pool_end']),
            'stride': parse_int(raw['stride']),
            'segments': [(label, parse_int(addr), parse_int(sz)) for label, addr, sz in raw['segments']],
        }
    return out
