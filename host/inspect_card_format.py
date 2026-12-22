"""Pinned PrFILE2 card-format and directory helper preimage checks for Safe Format."""
from __future__ import annotations

import struct

from platform_profiles import BASE

SPECS = {
    'zr-c110': dict(
        format_site=0x402e91e8,
        format_before='f60f1df8',
        format_sig='f60f1df8f55301a9f37b02a914de81d2',
        format_mbr_site=0x402edf40,
        format_mbr_before='ff8302d1',
        format_mbr_sig='ff8302d1fc6f04a9fa6705a9f85f06a9',
        drive_resolve=0x40913428,
        mkdir=0x402e8f28,
        mkdir_before='f40f1ef8f37b01a914de81d2b460a0f2',
        rmdir=0x402e8f70,
        rmdir_before='f40f1ef8f37b01a914de81d2b460a0f2',
        setattr=0x402e8ed8,
        setattr_before='f553bea9f37b01a915de81d2b560a0f2',
        media_dirs=('DCIM', 'CLIPDATA', 'MISC'),
    ),
    'zr-c200': dict(
        format_site=0x402e92d8,
        format_before='f60f1df8',
        format_sig='f60f1df8f55301a9f37b02a914de85d2',
        format_mbr_site=0x402ee030,
        format_mbr_before='ff8302d1',
        format_mbr_sig='ff8302d1fc6f04a9fa6705a9f85f06a9',
        drive_resolve=0x409153e8,
        mkdir=0x402e9018,
        mkdir_before='f40f1ef8f37b01a914de85d25462a0f2',
        rmdir=0x402e9060,
        rmdir_before='f40f1ef8f37b01a914de85d25462a0f2',
        setattr=0x402e8fc8,
        setattr_before='f553bea9f37b01a915de85d25562a0f2',
        media_dirs=('DCIM', 'CLIPDATA', 'MISC'),
    ),
    'z9-c532': dict(
        format_site=0x402dd304,
        format_before='f60f1df8',
        format_sig='f60f1df8f55301a9f37b02a9148582d2',
        format_mbr_site=0x402e19ac,
        format_mbr_before='ff8302d1',
        format_mbr_sig='ff8302d1fc6f04a9fa6705a9f85f06a9',
        drive_resolve=0x408c041c,
        mkdir=0x402dd044,
        mkdir_before='f40f1ef8f37b01a9148582d2545da0f2',
        rmdir=0x402dd08c,
        rmdir_before='f40f1ef8f37b01a9148582d2545da0f2',
        setattr=0x402dcff4,
        setattr_before='f553bea9f37b01a9158582d2555da0f2',
        media_dirs=('DCIM', 'MISC'),
    ),
    'z9-c533': dict(
        format_site=0x402dd304,
        format_before='f60f1df8',
        format_sig='f60f1df8f55301a9f37b02a9148582d2',
        format_mbr_site=0x402e19ac,
        format_mbr_before='ff8302d1',
        format_mbr_sig='ff8302d1fc6f04a9fa6705a9f85f06a9',
        drive_resolve=0x408c041c,
        mkdir=0x402dd044,
        mkdir_before='f40f1ef8f37b01a9148582d2545da0f2',
        rmdir=0x402dd08c,
        rmdir_before='f40f1ef8f37b01a9148582d2545da0f2',
        setattr=0x402dcff4,
        setattr_before='f553bea9f37b01a9158582d2555da0f2',
        media_dirs=('DCIM', 'MISC'),
    ),
    'z63-c201': dict(
        format_site=0x402e6b8c,
        format_before='fe0f1df8',
        format_sig='fe0f1df8f65701a9f44f02a913108cd2',
        format_mbr_site=0x402eb784,
        format_mbr_before='ff8302d1',
        format_mbr_sig='ff8302d1fd7b04a9fc6f05a9fa6706a9',
        drive_resolve=0x4090c970,
        mkdir=0x402e68cc,
        mkdir_before='fe0f1ef8f44f01a914108cd2f30300aa',
        rmdir=0x402e6914,
        rmdir_before='fe0f1ef8f44f01a914108cd2f30300aa',
        setattr=0x402e687c,
        setattr_before='fe57bea9f44f01a915108cd2f40300aa',
        media_dirs=('DCIM', 'MISC'),
    ),
}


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
