"""Pinned PrFILE2 card-format and directory helper preimage checks for Safe Format."""
from __future__ import annotations

from platform_profiles import BASE

SPECS = {
    'zr-c110': dict(
        format_site=0x402e91e8,
        format_before='f60f1df8',
        format_mbr_site=0x402edf40,
        format_mbr_before='ff8302d1',
        mkdir=0x402e8f28,
        mkdir_before='f40f1ef8f37b01a914de81d2b460a0f2',
        rmdir=0x402e8f70,
        rmdir_before='f40f1ef8f37b01a914de81d2b460a0f2',
        setattr=0x402e8ed8,
        setattr_before='f553bea9f37b01a915de81d2b560a0f2',
        media_dirs=('DCIM', 'CLIPDATA', 'MISC'),
    ),
    'z9-c532': dict(
        format_site=0x402dd304,
        format_before='f60f1df8',
        format_mbr_site=0x402e19ac,
        format_mbr_before='ff8302d1',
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
        format_mbr_site=0x402e4d60,
        format_mbr_before='ff8302d1',
        mkdir=0x402e68cc,
        mkdir_before='fe0f1ef8f44f01a914108cd2f30300aa',
        rmdir=0x402e6914,
        rmdir_before='fe0f1ef8f44f01a914108cd2f30300aa',
        setattr=0x402e687c,
        setattr_before='fe57bea9f44f01a915108cd2f40300aa',
        media_dirs=('DCIM', 'MISC'),
    ),
}


def inspect_card_format(target: str, original: bytes) -> dict:
    if target not in SPECS:
        raise ValueError(f'no safe-format spec for target {target!r}')
    spec = dict(SPECS[target])
    checks = (
        ('format_site', 'format_before', 4),
        ('format_mbr_site', 'format_mbr_before', 4),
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
    return spec
