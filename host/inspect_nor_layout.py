"""Read the NOR layout records from an exact original application image."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

RECORD = struct.Struct('<5Q')
NAMES = ('LOADER', 'SOLID', 'SNOR_USER')


def decode_layout(data, table, application_base):
    """Decode the profile-selected table; no original file or device mutation."""
    if table < 0 or table > len(data) - len(NAMES) * RECORD.size:
        raise ValueError('truncated NOR layout')
    labels = b'LOADER\0SOLID\0SNOR_USER\0'
    name_offset = data.find(labels)
    if name_offset < 0 or data.find(labels, name_offset + 1) >= 0:
        raise ValueError('ambiguous original layout labels')
    rows = []
    relocation = None
    for index, name in enumerate(NAMES):
        offset = table + index * RECORD.size
        address, size, attributes, name_address, physical = RECORD.unpack_from(data, offset)
        delta = name_address - (application_base + name_offset)
        if (not size or address + size >= 1 << 64 or address != physical
                or (address | size) & 3
                or (rows and address != rows[-1]['mapped_end'])
                or (relocation is not None and delta != relocation)):
            raise ValueError('inconsistent original layout record')
        relocation = delta
        rows.append(dict(name=name, record_file_offset=offset, mapped_start=address,
                         mapped_end=address + size, bytes=size, native_attributes=attributes,
                         name_runtime_address=name_address))
        name_offset += len(name) + 1
    origin = rows[0]['mapped_start']
    for row in rows:
        row['chip_start'] = row['mapped_start'] - origin
        row['chip_end'] = row['mapped_end'] - origin
    if rows[1]['mapped_start'] != application_base:
        raise ValueError('application origin differs from the SOLID record')
    return rows


def inspect(target, firmware):
    from platform_profiles import BASE, load
    profile, data = load(target, firmware)
    table = profile['nor_layout_offset']
    rows = decode_layout(data, table, BASE)
    origin = rows[0]['mapped_start']
    records = data[table:table + len(NAMES) * RECORD.size]
    return dict(target=target, application_sha256=profile['sha256'],
                application_bytes=len(data), record_bytes=RECORD.size,
                records_sha256=hashlib.sha256(records).hexdigest(), regions=rows,
                resource_coordinates=dict(application_file_zero=BASE - origin,
                                          mapped_window_zero=origin),
                scope='static original layout and coordinate conversion',
                live_mapping_verified=False, consumer_redirection_installed=False)


def main():
    from platform_profiles import PROFILES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=tuple(PROFILES), required=True)
    parser.add_argument('--firmware', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(inspect(args.target, args.firmware), indent=2))


if __name__ == '__main__':
    main()
