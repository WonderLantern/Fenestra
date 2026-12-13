"""Pinned internal-NVM DataService writer/eraser preimage and block-mask checks."""
from __future__ import annotations

import struct

from platform_profiles import BASE

SPECS = {
    'zr-c110': dict(
        # DataService group-to-NVM-block table (0x7b stride-0x20 records).
        block_table=0x442e69f8,
        block_table_count=0x7b,
        write_schema_site=0x40f82b60,
        write_schema_before='ff8302d1',
        write_schema_sig='ff8302d1f63b00f9f55308a9f37b09a9',
        write_block_site=0x40f82168,
        write_block_before='ff8302d1',
        write_block_sig='ff8302d1f83300f9f75b07a9f55308a9',
        erase_block_site=0x40f82c34,
        erase_block_before='ff0301d1',
        erase_block_sig='ff0301d1f41300f9f37b03a9f303002a',
        block_ids=(0x03, 0x08, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x4e, 0x51, 0x57, 0x59),
    ),
    'z9-c532': dict(
        block_table=0x433ba1c8,
        block_table_count=0x7b,
        write_schema_site=0x40d7173c,
        write_schema_before='ff8302d1',
        write_schema_sig='ff8302d1f63b00f9f55308a9f37b09a9',
        write_block_site=0x40d71268,
        write_block_before='ff4302d1',
        write_block_sig='ff4302d1f63300f9f55307a9f37b08a9',
        erase_block_site=0x40d71810,
        erase_block_before='ff0301d1',
        erase_block_sig='ff0301d1f41300f9f37b03a9f303002a',
        block_ids=(0x07, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x4b, 0x4f, 0x53),
    ),
}


MAX_BLOCK_ID = 4096


def block_id_masks(block_ids: tuple[int, ...], *, min_words: int = 2) -> tuple[int, ...]:
    if not block_ids:
        raise ValueError('NVM guard requires at least one block ID')
    max_bid = 0
    for bid in block_ids:
        if not 0 < bid < MAX_BLOCK_ID:
            raise ValueError(f'NVM block ID out of supported range (1..{MAX_BLOCK_ID - 1}): {bid:#x}')
        if bid > max_bid:
            max_bid = bid
    words = max(min_words, (max_bid // 64) + 1)
    masks = [0] * words
    for bid in block_ids:
        masks[bid // 64] |= 1 << (bid % 64)
    return tuple(masks)


def inspect_nvm_guard(target: str, original: bytes) -> dict:
    if target not in SPECS:
        raise ValueError(f'no NVM persistence guard spec for target {target!r}')
    spec = dict(SPECS[target])
    for prefix in ('write_schema', 'write_block', 'erase_block'):
        addr = spec[f'{prefix}_site']
        want4 = bytes.fromhex(spec[f'{prefix}_before'])
        want16 = bytes.fromhex(spec[f'{prefix}_sig'])
        off = addr - BASE
        got = original[off:off + 16]
        if len(want4) != 4 or len(want16) != 16 or want16[:4] != want4 or got != want16:
            raise ValueError(
                f'{target} NVM guard preimage mismatch at {prefix}_site ({addr:#x}): '
                f'got {got.hex()}, expected {want16.hex()}'
            )
    tbl_off = spec['block_table'] - BASE
    count = spec['block_table_count']
    if tbl_off < 0 or tbl_off + count * 0x20 > len(original):
        raise ValueError(f'{target} DataService block table exceeds image bounds')
    observed = set()
    for i in range(count):
        bid, ram, size, _meta = struct.unpack_from('<QQQQ', original, tbl_off + i * 0x20)
        if bid == 0 and ram == 0:
            continue
        if not (0 < bid < MAX_BLOCK_ID) or size == 0:
            raise ValueError(f'{target} unexpected DataService NVM entry [{i:#x}]: bid={bid:#x} ram={ram:#x} size={size:#x}')
        observed.add(bid)
    expected = tuple(sorted(spec['block_ids']))
    if tuple(sorted(observed)) != expected:
        raise ValueError(
            f'{target} DataService NVM block IDs mismatch: '
            f'got {[hex(x) for x in sorted(observed)]}, expected {[hex(x) for x in expected]}'
        )
    masks = block_id_masks(expected)
    spec['masks'] = masks
    spec['mask_lo'] = masks[0]
    spec['mask_hi'] = masks[1]
    return spec
