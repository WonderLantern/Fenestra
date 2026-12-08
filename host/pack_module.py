"""Pack a freestanding AArch64 PIE into the bounded Fenestra module format."""
import argparse
import hashlib
import json
import struct
from pathlib import Path

HEADER = 128
MEMORY_LIMIT = 64 * 1024 * 1024
RESIDENT_MEMORY_LIMIT = 128 * 1024 * 1024
FILE_LIMIT = 64 * 1024 * 1024
SEGMENT_LIMIT = 32
RELOCATION_LIMIT = 65536
STACK_LIMIT = 8 * 1024 * 1024
# Minimal position-independent AArch64 services-entry stub for pure NOR-patch .wlm:
# sends FX_LIFE_CONFIGURE(FX_MODULE_APP) then FX_LIFE_FINISH so the worker parks at 0% CPU
# while the auto-applied global SOLID NOR overlay stays active until clean unload.
NOR_STUB_WORDS = (
    0xf9401801, 0xb4000221, 0xb9402002, 0xb9433023,
    0x11000464, 0x7100089f, 0x54000188, 0x52800305,
    0xb9000024, 0xb9000425, 0xb9000822, 0xb9000c3f,
    0xf9000824, 0x7100049f, 0x9a9f17e6, 0xf9000c26,
    0xf900103f, 0xf900143f, 0x52800000, 0xd65f03c0,
)


from nor_file import build_nor_decl


def _emit_package(segments, relocations, entry: int, firmware: bytes, capabilities: int,
                  *, entry_abi: int, explicit_stacks: bool,
                  native_stack_bytes=None, user_stack_bytes=None, file_limit: int = FILE_LIMIT) -> bytes:
    native = entry_abi == 2
    table_end = HEADER + len(segments) * 24 + len(relocations) * 16
    position = table_end
    table = bytearray()
    payload = bytearray()
    for address, data, memsz, permissions, alignment in segments:
        table += struct.pack("<6I", address, position, len(data), memsz, permissions, alignment)
        payload += data
        position += len(data)
    body = bytes(table) + b"".join(struct.pack("<IIQ", *r) for r in relocations) + bytes(payload)
    header = bytearray(HEADER)
    header[:8] = b"FENESTRA"
    struct.pack_into("<4I", header, 8, 4 if native else 3 if explicit_stacks else 2 if entry_abi else 1, HEADER, 1, 1)
    if entry_abi:
        struct.pack_into('<I', header, 116, entry_abi)
    if explicit_stacks:
        struct.pack_into('<2I', header, 120, native_stack_bytes, user_stack_bytes)
    header[24:56] = firmware
    header[56:88] = hashlib.sha256(body).digest()
    struct.pack_into("<5IQ", header, 88, HEADER + len(body), max(s[0] + s[2] for s in segments),
                     entry, len(segments), len(relocations), capabilities)
    result = bytes(header) + body
    if len(result) > file_limit:
        raise ValueError("module package exceeds its entry ABI capacity")
    return result


def pack_nor_module(firmware: bytes, nor_decls, capabilities: int = 0x10000) -> bytes:
    """Pack external .nor declaration(s) into a tiny zero-polling services .wlm."""
    if len(firmware) != 32 or not 0 <= capabilities <= 0xffffffffffffffff:
        raise ValueError("invalid target or capability mask")
    # NOR_STUB_WORDS sends FX_S_LIFECYCLE (FX_LIFE_FINISH), which requires FX_SDK_QUERY (0x10000).
    capabilities |= 0x10000
    decl_blob = build_nor_decl(nor_decls)
    code = struct.pack(f"<{len(NOR_STUB_WORDS)}I", *NOR_STUB_WORDS)
    decl_addr = 4096
    if decl_addr + len(decl_blob) > MEMORY_LIMIT:
        raise ValueError("NOR declaration exceeds module memory limit")
    segments = [
        (0, code, len(code), 5, 4096),                 # FX_READ | FX_EXECUTE
        (decl_addr, decl_blob, len(decl_blob), 1, 4096),  # FX_READ (FND1)
    ]
    return _emit_package(segments, [], 0, firmware, capabilities, entry_abi=1, explicit_stacks=False)


def pack(elf: bytes, firmware: bytes, capabilities: int = 0, *, entry_abi: int = 0,
         native_stack_bytes=None, user_stack_bytes=None, nor_decls=None):
    if type(entry_abi) is not int or entry_abi not in (0,1,2):raise ValueError('unsupported module entry ABI')
    native = entry_abi == 2
    memory_limit = RESIDENT_MEMORY_LIMIT if native else MEMORY_LIMIT
    file_limit = FILE_LIMIT
    explicit_stacks = native_stack_bytes is not None or user_stack_bytes is not None
    if explicit_stacks:
        native_stack_bytes = 65536 if native_stack_bytes is None else native_stack_bytes
        user_stack_bytes = 65536 if user_stack_bytes is None else user_stack_bytes
        if (entry_abi != 1 or type(native_stack_bytes) is not int or type(user_stack_bytes) is not int
                or not 32768 <= native_stack_bytes <= STACK_LIMIT or not 4096 <= user_stack_bytes <= STACK_LIMIT
                or (native_stack_bytes | user_stack_bytes) & 4095):
            raise ValueError('explicit service stacks must be page aligned and within the native contract')
    if len(firmware) != 32 or not 0 <= capabilities <= 0xffffffffffffffff:
        raise ValueError("invalid target or capability mask")
    if len(elf) < 64 or elf[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError("expected little-endian ELF64")
    (kind, machine, version, entry, phoff, shoff, flags, ehsize, phsize,
     phcount, shsize, shcount, shnames) = struct.unpack_from("<HHIQQQIHHHHHH", elf, 16)
    if kind != 3 or machine != 183 or version != 1 or ehsize != 64 or phsize != 56 or shsize != 64:
        raise ValueError("expected freestanding AArch64 ET_DYN")
    if phcount > 32 or shcount > 256 or phoff + phcount * 56 > len(elf) or shoff + shcount * 64 > len(elf):
        raise ValueError("invalid ELF tables")
    segments = []
    for i in range(phcount):
        ptype, pflags, offset, address, physical, filesz, memsz, alignment = struct.unpack_from(
            "<IIQQQQQQ", elf, phoff + i * 56)
        if ptype in (3, 7):
            raise ValueError("dynamic interpreter/TLS not supported")
        if ptype == 2:
            if offset + filesz > len(elf) or filesz % 16:
                raise ValueError("invalid dynamic table")
            for position in range(offset, offset + filesz, 16):
                tag, value = struct.unpack_from("<QQ", elf, position)
                if tag == 1:
                    raise ValueError("shared-library dependencies not supported")
        if ptype != 1 or memsz == 0:
            continue
        if (not pflags & 4 or pflags & ~7 or pflags & 3 == 3 or filesz > memsz or
            offset + filesz > len(elf) or address + memsz > memory_limit or alignment == 0 or
            alignment > 4096 or alignment & (alignment - 1) or (address - offset) % alignment):
            raise ValueError("invalid load segment; use a 4096-byte maximum page size")
        permissions = (1 if pflags & 4 else 0) | (2 if pflags & 2 else 0) | (4 if pflags & 1 else 0)
        # ELF p_align constrains the load base and address/file-offset congruence.
        # A segment itself may start partway into its page.
        field_alignment = alignment if address == 0 else min(alignment, address & -address)
        segments.append((address, elf[offset:offset + filesz], memsz, permissions, field_alignment))
    if not 1 <= len(segments) <= SEGMENT_LIMIT or min(s[0] for s in segments) != 0:
        raise ValueError("unsupported segment count/base")
    for i, a in enumerate(segments):
        for b in segments[:i]:
            if a[0] < b[0] + b[2] and b[0] < a[0] + a[2]:
                raise ValueError("overlapping segments")
    if entry % 4 or not any(s[3] & 4 and s[0] <= entry and entry + 4 <= s[0] + len(s[1]) for s in segments):
        raise ValueError("entry is not in file-backed executable text")
    relocations = []
    relocation_offsets = set()
    for i in range(shcount):
        name, stype, sflags, address, offset, size, link, info, align, entsize = struct.unpack_from(
            "<IIQQQQIIQQ", elf, shoff + i * 64)
        if stype != 4 or not sflags & 2:
            continue
        if entsize != 24 or size % 24 or offset + size > len(elf):
            raise ValueError("invalid RELA table")
        for position in range(offset, offset + size, 24):
            target, rinfo, addend = struct.unpack_from("<QQq", elf, position)
            if rinfo != 1027 or addend < 0:  # R_AARCH64_RELATIVE, symbol index zero
                raise ValueError("only internal R_AARCH64_RELATIVE relocations are supported")
            if target % 8 or not any(s[3] & 2 and s[0] <= target and target + 8 <= s[0] + s[2] for s in segments):
                raise ValueError("relocation does not belong to writable module data")
            if not any(s[0] <= addend < s[0] + s[2] for s in segments):
                raise ValueError("relocation leaves module memory")
            if target in relocation_offsets:
                raise ValueError("duplicate relocation")
            relocations.append((target, 1, addend))
            relocation_offsets.add(target)
    relocations.sort()
    if len(relocations) > RELOCATION_LIMIT:
        raise ValueError("too many relocations")
    if nor_decls:
        decl_blob = build_nor_decl(nor_decls)
        if len(segments) >= SEGMENT_LIMIT:
            raise ValueError("no free segment slot for NOR declarations")
        next_addr = (max(s[0] + s[2] for s in segments) + 4095) & ~4095
        if next_addr + len(decl_blob) > memory_limit:
            raise ValueError("NOR declarations exceed module memory limit")
        segments.append((next_addr, decl_blob, len(decl_blob), 1, 4096))
    return _emit_package(segments, relocations, entry, firmware, capabilities,
                         entry_abi=entry_abi, explicit_stacks=explicit_stacks,
                         native_stack_bytes=native_stack_bytes, user_stack_bytes=user_stack_bytes,
                         file_limit=file_limit)


def main():
    from target_c110 import load_profile, require_module_target
    from platform_profiles import PROFILES
    load_profile()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--firmware-sha256", required=True)
    parser.add_argument("--capabilities", default="0")
    parser.add_argument('--entry-abi', choices=('legacy','services','native'), default='legacy')
    parser.add_argument('--target', choices=('zr-c110', 'z9-c532'), default='zr-c110')
    parser.add_argument('--native-stack-bytes', type=lambda x: int(x,0))
    parser.add_argument('--user-stack-bytes', type=lambda x: int(x,0))
    parser.add_argument('--nor', action='append', default=[], help='declare external .nor file relative to FENESTRA/')
    args = parser.parse_args()
    if args.firmware_sha256 != PROFILES[args.target]['module_identity']:
        parser.error("module identity differs from selected target")
    try:
        value = pack(args.elf.read_bytes(), bytes.fromhex(args.firmware_sha256), int(args.capabilities, 0),
                     entry_abi={'legacy':0,'services':1,'native':2}[args.entry_abi], native_stack_bytes=args.native_stack_bytes,
                     user_stack_bytes=args.user_stack_bytes, nor_decls=args.nor or None)
    except (OSError, ValueError, struct.error) as exc:
        parser.error(str(exc))
    if args.target == 'zr-c110':
        require_module_target(value)
    args.output.write_bytes(value)
    print(json.dumps({"path": str(args.output), "bytes": len(value),
                      "sha256": hashlib.sha256(value).hexdigest(), "camera_executed": False}))


if __name__ == "__main__":
    main()
