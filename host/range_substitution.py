"""Build immutable multi-version replacement recipes (FNR1 32-bit & FNR2 64-bit) from local original images."""
import hashlib
import json
from pathlib import Path
import struct

from file_io import atomic_new

HEADER = struct.Struct('<4sIII')
VERSION = struct.Struct('<32s32s32sQIIII')
SEGMENT = struct.Struct('<4I')
HEADER_V2 = struct.Struct('<4sIQII')
VERSION_V2 = struct.Struct('<32s32s32sQQQIIQ')
SEGMENT_V2 = struct.Struct('<3Q')
MAX_U32 = (1 << 32) - 1
MAX_U64 = (1 << 64) - 1

assert HEADER.size == 16
assert VERSION.size == 120
assert SEGMENT.size == 16
assert HEADER_V2.size == 24
assert VERSION_V2.size == 136
assert SEGMENT_V2.size == 24


def integer(value, name):
    if isinstance(value, str):
        value = int(value, 0)
    if type(value) is not int or not 0 <= value <= MAX_U64:
        raise ValueError(f'{name} must fit an unsigned 64-bit offset')
    return value


def digest(value):
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError('application_sha256 must contain 64 hexadecimal characters')
    data = bytes.fromhex(value)
    if len(data) != 32:
        raise ValueError('application_sha256 must contain exactly 32 bytes')
    return data


def _hash_stream(file_obj, offset, length, hash_objs):
    file_obj.seek(offset)
    remaining = length
    while remaining > 0:
        chunk = file_obj.read(min(remaining, 1024 * 1024))
        if not chunk:
            raise ValueError('short original image')
        for h in hash_objs:
            h.update(chunk)
        remaining -= len(chunk)


def pack(manifest, directory, *, format_version: int | None = None):
    schema = manifest.get('schema')
    if schema == 'fenestra.range-substitution/v1':
        fmt = 1 if format_version is None else format_version
    elif schema == 'fenestra.range-substitution/v2':
        fmt = 2 if format_version is None else format_version
    else:
        raise ValueError('unsupported recipe schema')
    if fmt not in (1, 2):
        raise ValueError(f'unsupported FNR format_version: {fmt}')
    versions = manifest.get('versions')
    if not isinstance(versions, list) or not versions:
        raise ValueError('at least one compatible version is required')
    directory = Path(directory)
    identities = set()
    records = []
    parts = []
    hdr_struct = HEADER if fmt == 1 else HEADER_V2
    ver_struct = VERSION if fmt == 1 else VERSION_V2
    seg_struct = SEGMENT if fmt == 1 else SEGMENT_V2
    cursor = hdr_struct.size + len(versions) * ver_struct.size
    for version in versions:
        identity = digest(version['application_sha256'])
        if identity in identities:
            raise ValueError('duplicate application identity')
        identities.add(identity)
        start = integer(version['region']['start'], 'region start')
        end = integer(version['region']['end'], 'region end')
        if start >= end:
            raise ValueError('region must have non-zero length')
        region_len = end - start
        if fmt == 1 and region_len > MAX_U32:
            raise ValueError('region must have 1..UINT32_MAX bytes in FNR1 (use schema v2 / FNR2 for >4 GiB)')
        original_base = integer(version.get('original_base', 0), 'original base')
        if start < original_base:
            raise ValueError('region precedes original image base')
        segments = version['segments']
        if not segments:
            raise ValueError('at least one replacement segment is required')
        original_path = directory / version['original']
        with original_path.open('rb') as source:
            source.seek(0, 2)
            if end - original_base > source.tell():
                raise ValueError('region exceeds original image')
            table = []
            blobs = []
            previous = start
            data_offset = cursor + len(segments) * seg_struct.size
            orig_hasher = hashlib.sha256()
            output_hash = hashlib.sha256()
            for segment in sorted(segments, key=lambda row: integer(row['start'], 'start')):
                first = integer(segment['start'], 'segment start')
                last = integer(segment['end'], 'segment end')
                if first < previous or first >= last or last > end:
                    raise ValueError('segments overlap or exceed their original region')
                with (directory / segment['file']).open('rb') as payload:
                    contents = payload.read(last - first + 1)
                if len(contents) != last - first:
                    raise ValueError('replacement length must equal end - start')
                if first > previous:
                    _hash_stream(source, previous - original_base, first - previous, (orig_hasher, output_hash))
                _hash_stream(source, first - original_base, last - first, (orig_hasher,))
                output_hash.update(contents)
                if fmt == 1:
                    table.append(seg_struct.pack(first - start, last - start, data_offset, 0))
                else:
                    table.append(seg_struct.pack(first - start, last - start, data_offset))
                blobs.append(contents)
                data_offset += len(contents)
                previous = last
            if end > previous:
                _hash_stream(source, previous - original_base, end - previous, (orig_hasher, output_hash))
        original_hash = orig_hasher.digest()
        expected = version.get('original_sha256')
        if expected is not None and original_hash != digest(expected):
            raise ValueError('original region checksum differs')
        if fmt == 1 and data_offset > MAX_U32:
            raise ValueError('recipe exceeds format capacity')
        if fmt == 1:
            records.append(ver_struct.pack(identity, original_hash, output_hash.digest(), start,
                                           region_len, len(segments), cursor, 0))
        else:
            records.append(ver_struct.pack(identity, original_hash, output_hash.digest(), start,
                                           region_len, cursor, len(segments), 0, 0))
        parts.extend((*table, *blobs))
        cursor = data_offset
    if fmt == 1:
        return HEADER.pack(b'FNR1', 1, cursor, len(versions)) + b''.join(records + parts)
    return HEADER_V2.pack(b'FNR2', 2, cursor, len(versions), 0) + b''.join(records + parts)


def write(manifest_path, output):
    manifest_path = Path(manifest_path).resolve(strict=True)
    data = pack(json.loads(manifest_path.read_text(encoding='utf-8')), manifest_path.parent)
    atomic_new(output, data)
    ver_count = HEADER.unpack_from(data)[3] if data[:4] == b'FNR1' else HEADER_V2.unpack_from(data)[3]
    return dict(bytes=len(data), versions=ver_count,
                sha256=hashlib.sha256(data).hexdigest())
