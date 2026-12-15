"""AnyZCam SAPLUGIN (.zplugin) v6 single-member and v7 bundle generator and verifier.

Implements the public AnyZCam SAPLUGIN wire specification (ZFlashCore / ZFlashKit):
- Wire magic: 8-byte ASCII "ZPLUGIN\\0" (5a 50 4c 55 47 49 4e 00)
- Single-member v6: 256-byte header + count * 32-byte IEEE CRC-32 records + contiguous literals
- Multi-member bundle v7: 128-byte envelope + count * 24-byte directory + embedded v6 members
- Zero Nikon keys, container encryption, or firmware repacking required.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import struct
import tempfile
import zlib

from file_io import publish_temp_no_replace, sha

MAGIC = b'ZPLUGIN\x00'
HOST_SUFFIX = '.zplugin'
VERSION_V6 = 6
VERSION_V7 = 7
MAX_MEMBERS = 64
VENDOR_BYTES = 32
MODEL_BYTES = 32
DEFAULT_VENDOR = 'Nikon'

HEADER_V6 = struct.Struct('<8s4H4I32s32s4Q32s32s32s32s')
RECORD_V6 = struct.Struct('<IIQQII')
ENVELOPE_V7 = struct.Struct('<8s4HIIQ32s32s32s')
ENTRY_V7 = struct.Struct('<IIQQ')

REGION_IDS = {
    'nor-eg': 1,
    'nand-nisi': 2,
}
REGION_NAMES = {v: k for k, v in REGION_IDS.items()}

# AnyZCam ZFlashKit canonical plugin naming convention: <model>-<plugin>-c<M><NN>[-<variant>].zplugin
ZFLASHKIT_NAME_RE = re.compile(r'^([a-z0-9]+)-.+-c(\d+)(\d\d)(?:-[a-z0-9]+)*\.zplugin$')


def crc32_u32(data: bytes | bytearray | memoryview) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def encode_id_string(value: str, size: int, label: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{label} must be a non-empty string')
    try:
        raw = value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError(f'{label} must be valid UTF-8') from exc
    if len(raw) >= size:
        raise ValueError(f'{label} exceeds {size - 1} UTF-8 bytes')
    if any(b < 0x20 or b == 0x7F or b == ord('"') for b in raw):
        raise ValueError(f'{label} contains invalid characters')
    return raw + bytes(size - len(raw))


def decode_id_string(raw: bytes, label: str) -> str:
    nul = raw.find(b'\x00')
    if nul <= 0 or any(raw[nul:]):
        raise ValueError(f'invalid {label} string in ZPLUGIN header')
    text = raw[:nul]
    if any(b < 0x20 or b == 0x7F or b == ord('"') for b in text):
        raise ValueError(f'invalid {label} characters in ZPLUGIN header')
    try:
        return text.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError(f'invalid UTF-8 {label} string in ZPLUGIN header') from exc


def parse_firmware_version(version_str: str | int, *, strict_minor: bool = True) -> int:
    """Encode 'C 1.10' -> 0x0001000a, 'C 1.10.2' -> 3-part u32; rejects ambiguous 1-digit minor by default."""
    if type(version_str) is int:
        if not 0 < version_str <= 0xFFFFFFFF:
            raise ValueError('firmware version out of uint32 range')
        return version_str
    if not isinstance(version_str, str):
        raise ValueError('expected firmware version string or integer')
    text = version_str.strip()
    if re.fullmatch(r'0[xX][0-9a-fA-F]+', text):
        val = int(text, 16)
        if not 0 < val <= 0xFFFFFFFF:
            raise ValueError('firmware version out of uint32 range')
        return val
    minor_pat = r'(\d{2})' if strict_minor else r'(\d{1,2})'
    m = re.fullmatch(rf'(?:[cC]\s*)?(\d+)\.{minor_pat}(?:\.(\d{{1,2}}))?', text)
    if not m:
        raise ValueError(f'unrecognized firmware version {version_str!r} (expected two-digit minor like "C 1.10" or "C 1.10.1")')
    major, minor = int(m.group(1)), int(m.group(2))
    patch = int(m.group(3)) if m.group(3) is not None else None
    if not (0 < major <= 0xFFFF and 0 <= minor <= 99):
        raise ValueError(f'firmware version components out of range: {version_str!r}')
    if patch is not None:
        if not (0 <= patch <= 99):
            raise ValueError(f'firmware patch component out of range: {version_str!r}')
        return (major << 16) | 0x8000 | (minor << 7) | patch
    return (major << 16) | minor


def format_firmware_version(fw_u32: int) -> str:
    major = fw_u32 >> 16
    low = fw_u32 & 0xFFFF
    if low & 0x8000:
        minor = (low >> 7) & 0xFF
        patch = low & 0x7F
        return f'C {major}.{minor:02d}.{patch}'
    return f'C {major}.{low:02d}'


def changed_runs(old: bytes | bytearray | memoryview, new: bytes | bytearray | memoryview):
    """Yield maximal contiguous runs (start, end) of unequal bytes."""
    if len(old) != len(new):
        raise ValueError('original and patched regions differ in length')
    first = None
    for pos in range(0, len(old), 65536):
        left = old[pos:pos + 65536]
        right = new[pos:pos + 65536]
        if left == right:
            if first is not None:
                yield first, pos
                first = None
            continue
        for idx, (a, b) in enumerate(zip(left, right), pos):
            if a != b:
                if first is None:
                    first = idx
            elif first is not None:
                yield first, idx
                first = None
    if first is not None:
        yield first, len(old)


def serialize_v6(
    *,
    vendor: str,
    model: str,
    firmware: int | str,
    region: str | int,
    original: bytes | bytearray | memoryview,
    patched: bytes | bytearray | memoryview,
    spans: list[tuple[int, int]] | None = None,
    package_sha256: bytes | None = None,
) -> bytes:
    """Serialize an AnyZCam SAPLUGIN v6 single-member binary in memory."""
    if len(original) != len(patched):
        raise ValueError('original and patched regions differ in length')
    if not original:
        raise ValueError('region input is empty')
    vendor_raw = encode_id_string(vendor, VENDOR_BYTES, 'vendor')
    model_raw = encode_id_string(model, MODEL_BYTES, 'model')
    fw_u32 = parse_firmware_version(firmware)
    if isinstance(region, str):
        if region not in REGION_IDS:
            raise ValueError(f'unsupported SAPLUGIN region {region!r}')
        region_id = REGION_IDS[region]
    else:
        region_id = int(region)
        if not 1 <= region_id <= 0xFFFF:
            raise ValueError(f'unsupported SAPLUGIN region {region!r}')
    pkg_bytes = bytes(32) if package_sha256 is None else bytes(package_sha256)
    if len(pkg_bytes) != 32:
        raise ValueError('package_sha256 must be 32 bytes')

    before = memoryview(original)
    after = memoryview(patched)
    if spans is not None:
        prev_end = 0
        for start, end in spans:
            if not prev_end <= start < end <= len(before):
                raise ValueError('declared spans must be sorted, non-overlapping, and inside region')
            if before[prev_end:start] != after[prev_end:start]:
                raise ValueError('changed bytes outside declared windows')
            prev_end = end
        if before[prev_end:] != after[prev_end:]:
            raise ValueError('changed bytes outside declared windows')

    runs = list(changed_runs(before, after))
    count = len(runs)
    data_offset = HEADER_V6.size + count * RECORD_V6.size
    cursor = data_offset
    records_buf = bytearray()
    literals_buf = bytearray()
    for start, end in runs:
        orig_slice = before[start:end]
        new_slice = after[start:end]
        records_buf += RECORD_V6.pack(
            region_id,
            end - start,
            start,
            cursor,
            crc32_u32(orig_slice),
            crc32_u32(new_slice),
        )
        literals_buf += new_slice
        cursor += end - start

    body_bytes = bytes(records_buf) + bytes(literals_buf)
    body_digest = hashlib.sha256(body_bytes).digest()
    header = HEADER_V6.pack(
        MAGIC,
        VERSION_V6,
        HEADER_V6.size,
        RECORD_V6.size,
        0,
        count,
        region_id,
        fw_u32,
        0,
        vendor_raw,
        model_raw,
        len(before),
        HEADER_V6.size,
        data_offset,
        cursor,
        pkg_bytes,
        hashlib.sha256(before).digest(),
        hashlib.sha256(after).digest(),
        body_digest,
    )
    return header + body_bytes


def inspect_zplugin(
    data: bytes | bytearray | memoryview,
    *,
    original: bytes | bytearray | memoryview | None = None,
    expected_patched: bytes | bytearray | memoryview | None = None,
    base_offset: int = 0x160000,
    unit_bytes: int = 0x20000,
) -> dict:
    """Validate an AnyZCam SAPLUGIN v6 or v7 image; optionally replay against stock original."""
    view = memoryview(data)
    total_len = len(view)
    if total_len < 16 or bytes(view[:8]) != MAGIC:
        raise ValueError('not a valid ZPLUGIN v6/v7 file (bad magic or truncated)')
    version, hdr_bytes, rec_bytes, reserved = struct.unpack_from('<4H', view, 8)

    if version == VERSION_V6:
        if total_len < HEADER_V6.size or (hdr_bytes, rec_bytes, reserved) != (HEADER_V6.size, RECORD_V6.size, 0):
            raise ValueError('invalid SAPLUGIN v6 header geometry')
        (
            _magic, _ver, _hs, _rs, _res,
            count, region_id, fw_u32, flags,
            vendor_raw, model_raw,
            region_bytes, table_off, data_off, file_bytes,
            pkg_hash, orig_hash, res_hash, body_hash,
        ) = HEADER_V6.unpack_from(view, 0)
        if flags != 0:
            raise ValueError('non-zero SAPLUGIN v6 flags')
        vendor = decode_id_string(vendor_raw, 'vendor')
        model = decode_id_string(model_raw, 'model')
        if not 1 <= region_id <= 0xFFFF:
            raise ValueError(f'unknown SAPLUGIN region ID {region_id}')
        if region_bytes == 0:
            raise ValueError('zero SAPLUGIN region_bytes')
        if (table_off != HEADER_V6.size or data_off != table_off + count * RECORD_V6.size
                or file_bytes != total_len or data_off > file_bytes):
            raise ValueError('invalid SAPLUGIN v6 table/data/file_bytes offsets')
        literal_bytes = file_bytes - data_off
        if not (count <= literal_bytes <= region_bytes):
            raise ValueError('SAPLUGIN v6 literal byte count out of bounds')
        if hashlib.sha256(view[HEADER_V6.size:]).digest() != body_hash:
            raise ValueError('SAPLUGIN v6 body SHA-256 mismatch')

        if original is not None:
            if len(original) != region_bytes:
                raise ValueError('original region length mismatch')
            if hashlib.sha256(original).digest() != orig_hash:
                raise ValueError('original region SHA-256 mismatch')
        if expected_patched is not None:
            if len(expected_patched) != region_bytes or hashlib.sha256(expected_patched).digest() != res_hash:
                raise ValueError('expected patched region SHA-256 mismatch')

        orig_view = memoryview(original) if original is not None else None
        replay = hashlib.sha256() if orig_view is not None else None
        prev_end = 0
        cursor = data_off
        units: set[int] = set()
        eff_base = base_offset if region_id == 1 else 0
        eff_unit = unit_bytes if region_id == 1 else (0x20000 if region_id == 2 else 2048)

        for i in range(count):
            rec_reg, size, start, data_at, orig_crc, res_crc = RECORD_V6.unpack_from(
                view, table_off + i * RECORD_V6.size
            )
            end = start + size
            if rec_reg != region_id or size == 0 or start < prev_end or end > region_bytes:
                raise ValueError(f'record {i}: invalid region, zero size, unordered, overlapping, or out of bounds')
            if i and start == prev_end:
                raise ValueError(f'record {i} at {start:#x}: adjacent records split a maximal changed run')
            if data_at != cursor or cursor + size > file_bytes:
                raise ValueError(f'record {i}: non-contiguous literal offset')
            lit = view[cursor:cursor + size]
            if crc32_u32(lit) != res_crc:
                raise ValueError(f'record {i} at {start:#x}: replacement CRC-32 mismatch')
            if orig_view is not None:
                src_slice = orig_view[start:end]
                if crc32_u32(src_slice) != orig_crc:
                    raise ValueError(f'record {i} at {start:#x}: original preimage CRC-32 mismatch')
                for off_i, (ob, nb) in enumerate(zip(src_slice, lit), start):
                    if ob == nb:
                        raise ValueError(f'record {i}: unchanged byte included at region offset {off_i:#x}')
                replay.update(orig_view[prev_end:start])
                replay.update(lit)
            if eff_unit > 0:
                units.update(range((eff_base + start) // eff_unit, (eff_base + end - 1) // eff_unit + 1))
            prev_end = end
            cursor += size

        if cursor != file_bytes:
            raise ValueError('unreferenced trailing literal bytes in SAPLUGIN v6')
        if replay is not None and orig_view is not None:
            replay.update(orig_view[prev_end:])
            if replay.digest() != res_hash:
                raise ValueError('replayed region SHA-256 mismatch')

        return dict(
            schema='anyzcam.saplugin/v6',
            version=VERSION_V6,
            vendor=vendor,
            model=model,
            firmware_u32=f'{fw_u32:#010x}',
            firmware_label=format_firmware_version(fw_u32),
            region=REGION_NAMES.get(region_id, f'region-{region_id}'),
            region_id=region_id,
            region_bytes=region_bytes,
            records=count,
            literal_bytes=literal_bytes,
            file_bytes=file_bytes,
            file_sha256=sha(view),
            package_sha256=pkg_hash.hex(),
            original_sha256=orig_hash.hex(),
            result_sha256=res_hash.hex(),
            body_sha256=body_hash.hex(),
            touched_units=sorted(units),
            replayed=orig_view is not None,
        )

    if version == VERSION_V7:
        if total_len < ENVELOPE_V7.size or (hdr_bytes, rec_bytes, reserved) != (ENVELOPE_V7.size, ENTRY_V7.size, 0):
            raise ValueError('invalid SAPLUGIN v7 envelope geometry')
        (
            _magic, _ver, _hs, _es, _res,
            fw_u32, member_count, bundle_bytes,
            vendor_raw, model_raw, body_hash,
        ) = ENVELOPE_V7.unpack_from(view, 0)
        vendor = decode_id_string(vendor_raw, 'vendor')
        model = decode_id_string(model_raw, 'model')
        if not 1 <= member_count <= MAX_MEMBERS or bundle_bytes != total_len:
            raise ValueError('invalid SAPLUGIN v7 member count or file size')
        dir_end = ENVELOPE_V7.size + member_count * ENTRY_V7.size
        if dir_end > total_len:
            raise ValueError('truncated SAPLUGIN v7 directory')
        if hashlib.sha256(view[ENVELOPE_V7.size:]).digest() != body_hash:
            raise ValueError('SAPLUGIN v7 envelope body SHA-256 mismatch')

        cursor = dir_end
        prev_region = 0
        members = []
        for idx in range(member_count):
            reg_id, e_flags, m_off, m_bytes = ENTRY_V7.unpack_from(view, ENVELOPE_V7.size + idx * ENTRY_V7.size)
            if e_flags != 0 or reg_id <= prev_region or m_off != cursor or m_bytes < HEADER_V6.size or m_off + m_bytes > total_len:
                raise ValueError(f'bundle entry {idx}: invalid region ordering, flags, or bounds')
            reg_name = REGION_NAMES.get(reg_id)
            if isinstance(original, dict):
                member_orig = original.get(reg_name, original.get(reg_id))
            else:
                member_orig = original if (original is not None and member_count == 1) else None
            if isinstance(expected_patched, dict):
                member_patched = expected_patched.get(reg_name, expected_patched.get(reg_id))
            else:
                member_patched = expected_patched if (expected_patched is not None and member_count == 1) else None
            m_info = inspect_zplugin(
                view[m_off:m_off + m_bytes],
                original=member_orig,
                expected_patched=member_patched,
                base_offset=base_offset,
                unit_bytes=unit_bytes,
            )
            if (m_info['version'] != VERSION_V6 or m_info['region_id'] != reg_id
                    or m_info['vendor'] != vendor or m_info['model'] != model
                    or int(m_info['firmware_u32'], 16) != fw_u32):
                raise ValueError(f'bundle member {idx}: identity or region mismatch with v7 envelope')
            members.append(m_info)
            prev_region = reg_id
            cursor += m_bytes
        if cursor != total_len:
            raise ValueError('unreferenced trailing bytes in SAPLUGIN v7 bundle')
        return dict(
            schema='anyzcam.saplugin/v7',
            version=VERSION_V7,
            vendor=vendor,
            model=model,
            firmware_u32=f'{fw_u32:#010x}',
            firmware_label=format_firmware_version(fw_u32),
            member_count=member_count,
            file_bytes=bundle_bytes,
            file_sha256=sha(view),
            body_sha256=body_hash.hex(),
            members=members,
        )

    raise ValueError(f'unsupported SAPLUGIN version {version}')


def _atomic_write_verified(out_path: Path, payload: bytes, verify_fn) -> dict:
    dest = Path(out_path)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f'destination already exists: {dest}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f'.{dest.name}.', dir=dest.parent)
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        info = verify_fn(tmp_path.read_bytes())
        publish_temp_no_replace(tmp_path, dest)
        info['path'] = str(dest)
        return info
    finally:
        tmp_path.unlink(missing_ok=True)


def build_zplugin(
    out_path: Path | str,
    *,
    vendor: str = DEFAULT_VENDOR,
    model: str,
    firmware: int | str,
    region: str | int = 'nor-eg',
    original: bytes | bytearray | memoryview,
    patched: bytes | bytearray | memoryview,
    spans: list[tuple[int, int]] | None = None,
    base_offset: int = 0x160000,
    unit_bytes: int = 0x20000,
    allow_empty: bool = False,
) -> dict:
    """Build, write atomically, and self-verify an AnyZCam SAPLUGIN v6 .zplugin file."""
    payload = serialize_v6(
        vendor=vendor,
        model=model,
        firmware=firmware,
        region=region,
        original=original,
        patched=patched,
        spans=spans,
    )
    if not allow_empty and len(payload) == HEADER_V6.size:
        raise ValueError('refusing to write a 0-record .zplugin (original and patched images are identical)')
    return _atomic_write_verified(
        Path(out_path),
        payload,
        lambda raw: inspect_zplugin(
            raw,
            original=original,
            expected_patched=patched,
            base_offset=base_offset,
            unit_bytes=unit_bytes,
        ),
    )


def build_target_zplugin(
    target: str,
    original: bytes | bytearray | memoryview,
    patched: bytes | bytearray | memoryview,
    out_path: Path | str,
    *,
    spans: list[tuple[int, int]] | None = None,
) -> dict:
    """Build and verify an AnyZCam .zplugin for a registered Fenestra target profile."""
    from platform_profiles import PROFILES
    if target not in PROFILES:
        raise ValueError(f'unknown target profile {target!r}')
    p = PROFILES[target]
    zp = p['zplugin']
    if len(original) != p['bytes'] or sha(original) != p['sha256']:
        raise ValueError('original application image does not match pinned profile SHA-256')
    return build_zplugin(
        out_path,
        vendor=zp['vendor'],
        model=zp['model'],
        firmware=zp['firmware'],
        region=zp['region'],
        original=original,
        patched=patched,
        spans=spans,
        base_offset=zp['base'],
        unit_bytes=zp['unit_bytes'],
    )


def build_zplugin_bundle(member_paths: list[Path | str], out_path: Path | str) -> dict:
    """Combine 1..64 standalone v6 .zplugin files for the same camera/firmware into a v7 bundle."""
    if not 1 <= len(member_paths) <= MAX_MEMBERS:
        raise ValueError(f'bundle requires 1..{MAX_MEMBERS} v6 member files')
    members_by_region: dict[int, bytes] = {}
    identity = None
    for mp in member_paths:
        raw = Path(mp).read_bytes()
        info = inspect_zplugin(raw)
        if info['version'] != VERSION_V6:
            raise ValueError(f'{mp}: bundle members must be v6 single-member files')
        cur_id = (info['vendor'], info['model'], int(info['firmware_u32'], 16))
        if identity is not None and cur_id != identity:
            raise ValueError('bundle members target different vendor, model, or firmware')
        identity = cur_id
        reg_id = info['region_id']
        if reg_id in members_by_region:
            raise ValueError(f'duplicate region ID {reg_id} in bundle')
        members_by_region[reg_id] = raw

    assert identity is not None
    vendor_str, model_str, fw_u32 = identity
    ordered = sorted(members_by_region)
    directory = bytearray()
    cursor = ENVELOPE_V7.size + len(ordered) * ENTRY_V7.size
    blobs = bytearray()
    for reg_id in ordered:
        blob = members_by_region[reg_id]
        directory += ENTRY_V7.pack(reg_id, 0, cursor, len(blob))
        blobs += blob
        cursor += len(blob)
    body = bytes(directory) + bytes(blobs)
    envelope = ENVELOPE_V7.pack(
        MAGIC,
        VERSION_V7,
        ENVELOPE_V7.size,
        ENTRY_V7.size,
        0,
        fw_u32,
        len(ordered),
        ENVELOPE_V7.size + len(body),
        encode_id_string(vendor_str, VENDOR_BYTES, 'vendor'),
        encode_id_string(model_str, MODEL_BYTES, 'model'),
        hashlib.sha256(body).digest(),
    )
    return _atomic_write_verified(Path(out_path), envelope + body, inspect_zplugin)
