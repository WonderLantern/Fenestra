"""Pinned PrFILE2 card-format and directory helper preimage checks for Safe Format."""
from __future__ import annotations

import struct

from platform_profiles import BASE
from profile_registry import card_format_specs

SPECS = card_format_specs()


def _calls_target(original: bytes, start: int, target: int, window: int = 0x50) -> bool:
    for off in range(0, window, 4):
        pc = start + off
        word = struct.unpack_from('<I', original, pc - BASE)[0]
        if (word >> 26) != 0x25:
            continue
        disp = word & 0x3FFFFFF
        if disp & 0x2000000:
            disp -= 0x4000000
        if pc + disp * 4 == target:
            return True
    return False


def _loads_0x80005010(original: bytes, start: int, window: int = 0x40) -> bool:
    words = struct.unpack_from(f'<{window // 4}I', original, start - BASE)
    lo_regs = {w & 0x1F for w in words if (w & 0xFFFFFFE0) == 0x528A0200}  # mov w*, #0x5010
    hi_regs = {w & 0x1F for w in words if (w & 0xFFFFFFE0) == 0x72B00000}  # movk w*, #0x8000, lsl #16
    return bool(lo_regs & hi_regs)


def inspect_card_format(target: str, original: bytes) -> dict:
    if target not in SPECS:
        raise ValueError(f'no safe-format spec for target {target!r}')
    spec = dict(SPECS[target])
    checks = (
        ('format_site', 'format_before', 4),
        ('format_site', 'format_sig', 16),
        ('format_mbr_site', 'format_mbr_before', 4),
        ('format_mbr_site', 'format_mbr_sig', 16),
        ('mkdir', 'mkdir_before', 16),
        ('rmdir', 'rmdir_before', 16),
        ('setattr', 'setattr_before', 16),
    )
    for addr_key, hex_key, size in checks:
        addr = spec[addr_key]
        want = bytes.fromhex(spec[hex_key])
        got = original[addr - BASE:addr - BASE + size]
        if len(want) != size or got != want:
            raise ValueError(
                f'{target} safe-format preimage mismatch at {addr_key} ({addr:#x}): '
                f'got {got.hex()}, expected {want.hex()}'
            )
    resolve = spec['drive_resolve']
    for addr_key in ('format_site', 'format_mbr_site'):
        if not _calls_target(original, spec[addr_key], resolve):
            raise ValueError(
                f'{target} {addr_key} ({spec[addr_key]:#x}) does not call drive_resolve {resolve:#x}'
            )
    if not _loads_0x80005010(original, spec['format_mbr_site']):
        raise ValueError(
            f"{target} format_mbr_site ({spec['format_mbr_site']:#x}) missing 0x80005010 argument error constant"
        )
    return spec
