"""Package a flat, locally supplied AArch64 boot image for the memory card (FNB3 + IEEE CRC-32)."""
import struct
import zlib

from file_io import atomic_new, read_bounded

MAGIC = b'FNB3'
HEADER = struct.Struct('<4sIIIII')
HEADER_PREFIX = struct.Struct('<4sIIII')
HEADER_MAX = 256
MANDATORY_FLAG_MASK = 0x0000ffff
ADDRESS = 0x401a0000
CAPACITY = 0x5d000


def crc32_raw(data):
    """IEEE 802.3 CRC-32 over raw bytes."""
    return zlib.crc32(data) & 0xffffffff


def crc32_file(raw):
    """IEEE 802.3 CRC-32 over an FNB3 file skipping only the 4-byte crc32 word at [20..24)."""
    if len(raw) < HEADER.size:
        raise ValueError('FNB3 payload is shorter than the base header')
    return zlib.crc32(raw[HEADER.size:], zlib.crc32(raw[:HEADER_PREFIX.size])) & 0xffffffff


def pack(image, entry_offset, *, flags=0, extra_header=b'', allow_mandatory_flags=False, capacity=CAPACITY):
    if not 4 <= len(image) <= capacity:
        raise ValueError('image exceeds the payload arena or has no entry instruction')
    if not 0 <= entry_offset <= len(image) - 4 or entry_offset % 4:
        raise ValueError('invalid AArch64 entry offset')
    if not 0 <= flags <= 0xffffffff:
        raise ValueError('flags must fit in uint32')
    if not allow_mandatory_flags and (flags & MANDATORY_FLAG_MASK):
        raise ValueError('unknown mandatory FNB3 flags cannot be emitted without explicit opt-in')
    if len(extra_header) % 4:
        raise ValueError('extra FNB3 header bytes must be 4-byte aligned')
    header_bytes = HEADER.size + len(extra_header)
    if header_bytes > HEADER_MAX:
        raise ValueError('FNB3 header exceeds HEADER_MAX (256 bytes)')
    prefix = HEADER_PREFIX.pack(MAGIC, header_bytes, len(image), entry_offset, flags)
    body = extra_header + image
    crc = zlib.crc32(body, zlib.crc32(prefix)) & 0xffffffff
    return prefix + struct.pack('<I', crc) + body


def parse_header(raw, *, capacity=CAPACITY):
    if len(raw) < HEADER.size:
        raise ValueError('FNB3 payload truncated before base header')
    magic, header_bytes, image_bytes, entry_offset, flags, crc = HEADER.unpack_from(raw, 0)
    if magic != MAGIC:
        raise ValueError(f'unsupported card payload magic {magic!r}; expected {MAGIC!r}')
    if header_bytes < HEADER.size or header_bytes > HEADER_MAX or (header_bytes % 4):
        raise ValueError(f'invalid FNB3 header_bytes={header_bytes}')
    if header_bytes > len(raw) or image_bytes != len(raw) - header_bytes:
        raise ValueError('FNB3 image_bytes does not match file length')
    if not 4 <= image_bytes <= capacity or (entry_offset % 4) or entry_offset > image_bytes - 4:
        raise ValueError('FNB3 image_bytes or entry_offset out of bounds')
    if crc32_file(raw) != crc:
        raise ValueError('FNB3 CRC-32 mismatch')
    if flags & MANDATORY_FLAG_MASK:
        raise ValueError(f'unsupported mandatory FNB3 flags {flags & MANDATORY_FLAG_MASK:#x}')
    return dict(
        magic=magic.decode('ascii'),
        header_bytes=header_bytes,
        image_bytes=image_bytes,
        entry_offset=entry_offset,
        flags=flags,
        crc32=crc,
        extra_header=raw[HEADER.size:header_bytes],
        image=raw[header_bytes:],
    )


def write(image_path, entry_offset, destination, *, flags=0, extra_header=b'', capacity=CAPACITY):
    data = pack(read_bounded(image_path, capacity), entry_offset,
                flags=flags, extra_header=extra_header, capacity=capacity)
    atomic_new(destination, data)
    return len(data)
