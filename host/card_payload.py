"""Package a flat, locally supplied AArch64 boot image for the memory card (FNB2 + IEEE CRC-32)."""
import struct
import zlib

from file_io import atomic_new, read_bounded

MAGIC = b'FNB2'
HEADER = struct.Struct('<4sIIII')
HEADER_PREFIX = struct.Struct('<4sIII')
ADDRESS = 0x401a0000
CAPACITY = 0x5d000


def crc32_ieee(data, entry_offset=None):
    if entry_offset is None:
        return zlib.crc32(data) & 0xffffffff
    prefix = HEADER_PREFIX.pack(MAGIC, HEADER.size, len(data), entry_offset)
    return zlib.crc32(data, zlib.crc32(prefix)) & 0xffffffff


def pack(image, entry_offset):
    if not 4 <= len(image) <= CAPACITY:
        raise ValueError('image exceeds the payload arena or has no entry instruction')
    if not 0 <= entry_offset <= len(image)-4 or entry_offset % 4:
        raise ValueError('invalid AArch64 entry offset')
    prefix = HEADER_PREFIX.pack(MAGIC, HEADER.size, len(image), entry_offset)
    crc = zlib.crc32(image, zlib.crc32(prefix)) & 0xffffffff
    return prefix + struct.pack('<I', crc) + image


def write(image_path, entry_offset, destination):
    data = pack(read_bounded(image_path, CAPACITY), entry_offset)
    atomic_new(destination, data)
    return len(data)
