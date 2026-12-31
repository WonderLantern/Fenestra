"""Materialize local-only assembly includes from an already pinned original image."""
from pathlib import Path
import struct
from profile_registry import displaced_sites

SITES = displaced_sites()


def _is_pc_relative_aarch64(word: int) -> bool:
    return (
        (word & 0x1F000000) == 0x10000000      # ADR / ADRP
        or (word & 0x3B000000) == 0x18000000   # LDR / LDRSW / PRFM (literal)
        or (word & 0x7C000000) == 0x14000000   # B / BL
        or (word & 0x7E000000) == 0x34000000   # CBZ / CBNZ
        or (word & 0x7E000000) == 0x36000000   # TBZ / TBNZ
        or (word & 0xFF000000) == 0x54000000   # B.cond / BC.cond
    )


def prepare(target, original, out):
    generated = []
    for label, address in SITES[target].items():
        data = original[address - 0x40160000:address - 0x40160000 + 16]
        if len(data) != 16:
            raise ValueError('displaced window out of bounds')
        for word in struct.unpack('<4I', data):
            if _is_pc_relative_aarch64(word):
                raise ValueError(f'PC-relative displaced instruction {word:#010x} at {label} ({address:#x})')
        path = Path(out) / (label + '.inc')
        path.write_text('.byte ' + ','.join(str(b) for b in data) + '\n', encoding='ascii')
        generated.append(path)
    return generated
