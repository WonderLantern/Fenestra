"""Package a flat, locally supplied AArch64 boot image for the memory card (FNB3 + IEEE CRC-32)."""
import struct
import zlib

from file_io import atomic_new, read_bounded

MAGIC = b'FNB3'
PIE_MAGIC = b'FPI1'
HEADER = struct.Struct('<4sIIIII')
HEADER_PREFIX = struct.Struct('<4sIIII')
PIE_HEADER = struct.Struct('<4sIIIII')
HEADER_MAX = 256
MANDATORY_FLAG_MASK = 0x0000ffff
FLAG_PIE = 0x00000001
KNOWN_MANDATORY_FLAGS = FLAG_PIE
ADDRESS = 0x401a0000
CAPACITY = 0x5d000
PIE_MAX_BYTES = 16 * 1024 * 1024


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
    unknown_mandatory = flags & (MANDATORY_FLAG_MASK & ~KNOWN_MANDATORY_FLAGS)
    if not allow_mandatory_flags and (flags & MANDATORY_FLAG_MASK):
        if unknown_mandatory or not (flags & FLAG_PIE) or len(extra_header) < PIE_HEADER.size:
            raise ValueError('unknown or incomplete mandatory FNB3 flags cannot be emitted without explicit opt-in')
    if len(extra_header) % 4:
        raise ValueError('extra FNB3 header bytes must be 4-byte aligned')
    header_bytes = HEADER.size + len(extra_header)
    if header_bytes > HEADER_MAX:
        raise ValueError('FNB3 header exceeds HEADER_MAX (256 bytes)')
    prefix = HEADER_PREFIX.pack(MAGIC, header_bytes, len(image), entry_offset, flags)
    body = extra_header + image
    crc = zlib.crc32(body, zlib.crc32(prefix)) & 0xffffffff
    return prefix + struct.pack('<I', crc) + body


def pack_pie(rx_rw_bytes, rx_bytes, rw_file_bytes, rw_mem_bytes, relocs, entry_offset,
             *, flags=0, trailing_extra=b'', capacity=PIE_MAX_BYTES):
    """Pack a position-independent DDR-loadable FNB3+FPI1 payload."""
    if rx_bytes < 4096 or (rx_bytes % 4096) or rx_bytes > capacity:
        raise ValueError('PIE rx_bytes must be non-zero 4 KiB-aligned within capacity')
    if (rw_file_bytes % 4) or rw_file_bytes > rw_mem_bytes or rw_mem_bytes > capacity - rx_bytes:
        raise ValueError('PIE rw_file_bytes / rw_mem_bytes out of bounds')
    total_mem = (rx_bytes + rw_mem_bytes + 4095) & ~4095
    if total_mem > capacity:
        raise ValueError('PIE total memory exceeds capacity')
    if len(rx_rw_bytes) != rx_bytes + rw_file_bytes:
        raise ValueError('PIE rx_rw_bytes length does not match rx_bytes + rw_file_bytes')
    if not 0 <= entry_offset <= rx_bytes - 4 or (entry_offset % 4):
        raise ValueError('PIE entry_offset out of RX bounds')
    reloc_bytes = bytearray()
    for off in relocs:
        if (off % 8) or not 0 <= off <= len(rx_rw_bytes) - 8:
            raise ValueError(f'PIE relocation offset {off:#x} invalid')
        reloc_bytes += struct.pack('<I', off)
    pie_hdr = PIE_HEADER.pack(PIE_MAGIC, rx_bytes, rw_file_bytes, rw_mem_bytes,
                              len(rx_rw_bytes), len(relocs))
    flat = bytes(rx_rw_bytes) + bytes(reloc_bytes)
    return pack(flat, entry_offset, flags=flags | FLAG_PIE,
                extra_header=pie_hdr + trailing_extra,
                allow_mandatory_flags=True, capacity=capacity)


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
    eff_cap = max(capacity, PIE_MAX_BYTES) if (flags & FLAG_PIE) else capacity
    if not 4 <= image_bytes <= eff_cap or (entry_offset % 4) or entry_offset > image_bytes - 4:
        raise ValueError('FNB3 image_bytes or entry_offset out of bounds')
    if crc32_file(raw) != crc:
        raise ValueError('FNB3 CRC-32 mismatch')
    unknown_mandatory = flags & (MANDATORY_FLAG_MASK & ~KNOWN_MANDATORY_FLAGS)
    if unknown_mandatory:
        raise ValueError(f'unsupported mandatory FNB3 flags {unknown_mandatory:#x}')
    pie = None
    extra = raw[HEADER.size:header_bytes]
    image = raw[header_bytes:]
    if flags & FLAG_PIE:
        if len(extra) < PIE_HEADER.size:
            raise ValueError('FNB3 PIE payload missing FPI1 header')
        pmagic, rx_bytes, rw_file_bytes, rw_mem_bytes, reloc_offset, reloc_count = PIE_HEADER.unpack_from(extra, 0)
        if pmagic != PIE_MAGIC:
            raise ValueError(f'invalid PIE header magic {pmagic!r}')
        if rx_bytes < 4096 or (rx_bytes % 4096) or rx_bytes > eff_cap:
            raise ValueError('invalid PIE rx_bytes')
        if (rw_file_bytes % 4) or rw_file_bytes > rw_mem_bytes or rw_mem_bytes > eff_cap - rx_bytes:
            raise ValueError('invalid PIE rw bounds')
        total_mem = (rx_bytes + rw_mem_bytes + 4095) & ~4095
        if total_mem > eff_cap or entry_offset >= rx_bytes:
            raise ValueError('PIE total memory or entry_offset out of bounds')
        if reloc_offset != rx_bytes + rw_file_bytes or reloc_offset + reloc_count * 4 != image_bytes:
            raise ValueError('PIE relocation table bounds mismatch')
        pie = dict(rx_bytes=rx_bytes, rw_file_bytes=rw_file_bytes, rw_mem_bytes=rw_mem_bytes,
                   total_mem_bytes=total_mem, reloc_offset=reloc_offset, reloc_count=reloc_count)
    return dict(
        magic=magic.decode('ascii'),
        header_bytes=header_bytes,
        image_bytes=image_bytes,
        entry_offset=entry_offset,
        flags=flags,
        crc32=crc,
        extra_header=extra,
        image=image,
        pie=pie,
    )


def write(image_path, entry_offset, destination, *, flags=0, extra_header=b'', capacity=CAPACITY):
    data = pack(read_bounded(image_path, capacity), entry_offset,
                flags=flags, extra_header=extra_header, capacity=capacity)
    atomic_new(destination, data)
    return len(data)
