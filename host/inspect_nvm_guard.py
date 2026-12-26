"""Pinned internal-NVM DataService reader/writer/eraser preimage and block-table checks."""
from __future__ import annotations

import struct

from platform_profiles import BASE
from profile_registry import nvm_guard_specs

SPECS = nvm_guard_specs()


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
    for prefix in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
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
    observed: dict[int, tuple[int, int]] = {}
    for i in range(count):
        bid, ram, size, _meta = struct.unpack_from('<QQQQ', original, tbl_off + i * 0x20)
        if bid == 0 and ram == 0:
            continue
        if not (0 < bid < MAX_BLOCK_ID) or size == 0 or ram == 0:
            raise ValueError(f'{target} unexpected DataService NVM entry [{i:#x}]: bid={bid:#x} ram={ram:#x} size={size:#x}')
        prev = observed.get(bid)
        if prev is not None and prev != (ram, size):
            raise ValueError(
                f'{target} inconsistent DataService RAM mapping for bid={bid:#x}: {prev} vs {(ram, size)}'
            )
        observed[bid] = (ram, size)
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
    spec['replay_blocks'] = tuple((bid, observed[bid][0], observed[bid][1]) for bid in expected)
    return spec
