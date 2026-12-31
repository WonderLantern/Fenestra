"""Decode the entry contract in a .wlm header, independently of its name."""
import struct

HEADER_BASE = 128
HEADER_EXT_MIN = 144
HEADER_EXT_SCHED = 152
HEADER_EXT_INIT = 160
HEADER_EXT_LIFECYCLE = 168
HEADER_MAX = 256
HEADER_FLAG_INIT_ARRAY = 1 << 1
HEADER_FLAG_SCHEDULE = 1 << 17
HEADER_FLAG_LIFECYCLE = 1 << 18
HEADER_FLAG_KNOWN_MANDATORY = HEADER_FLAG_INIT_ARRAY
HEADER_FLAG_MANDATORY_MASK = 0x0000FFFF
LIFECYCLE_TIERS = {
    'resident': 0,
    'oneshot': 1,
    'on-demand': 2,
    'dormant': 3,
}
LIFECYCLE_TIER_NAMES = {v: k for k, v in LIFECYCLE_TIERS.items()}
TRIGGER_BITS = {
    'menu-open': 1 << 0,
    'photo-mode': 1 << 1,
    'video-mode': 1 << 2,
    'usb-connected': 1 << 3,
    'live-view': 1 << 4,
}
TRIGGER_KNOWN_MASK = 0x1F
INIT_ARRAY_MAX = 1024
PERIOD_MIN, PERIOD_MAX = 8, 5000
BUDGET_MIN, BUDGET_MAX = 10, 2000
SEG_NOR_DECL = 8
SEG_PERM_MASK = 7
SEG_FLAG_MASK = 15


def parse_lifecycle_tier(value) -> int:
    """Parse a declarative .wlm lifecycle tier name or integer (0..3)."""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError(f'invalid lifecycle_tier {value!r}')
    if isinstance(value, int):
        if 0 <= value <= 3:
            return value
        raise ValueError(f'lifecycle_tier must be 0..3, got {value}')
    key = str(value).strip().lower().replace('_', '-')
    if key in LIFECYCLE_TIERS:
        return LIFECYCLE_TIERS[key]
    raise ValueError(f'unknown lifecycle_tier {value!r} (expected: {", ".join(LIFECYCLE_TIERS)})')


def parse_trigger_mask(value) -> int:
    """Parse an ON_DEMAND trigger mask (int/hex or comma-separated FX_TRIGGER_* names)."""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError(f'invalid trigger_mask {value!r}')
    if isinstance(value, int):
        if value < 0 or (value & ~TRIGGER_KNOWN_MASK):
            raise ValueError(f'trigger_mask {value:#x} contains bits outside known mask {TRIGGER_KNOWN_MASK:#x}')
        return value
    raw = str(value).strip().lower()
    if not raw or raw in ('0', 'none'):
        return 0
    try:
        num = int(raw, 0)
    except ValueError:
        mask = 0
        for part in raw.split(','):
            tok = part.strip().replace('_', '-')
            if not tok:
                continue
            if tok not in TRIGGER_BITS:
                raise ValueError(f'unknown trigger name {tok!r} (expected: {", ".join(TRIGGER_BITS)})')
            mask |= TRIGGER_BITS[tok]
        return mask
    if num < 0 or (num & ~TRIGGER_KNOWN_MASK):
        raise ValueError(f'trigger_mask {num:#x} contains bits outside known mask {TRIGGER_KNOWN_MASK:#x}')
    return num


def _header_bytes_valid(version, header, total_len):
    if header == HEADER_BASE:
        return header <= total_len
    if version < 2:
        return False
    return HEADER_EXT_MIN <= header <= HEADER_MAX and (header & 7) == 0 and header <= total_len


def entry_abi(data):
    if len(data)<128 or data[:8]!=b'FENESTRA':raise ValueError('module header missing')
    version,header,abi,isa=struct.unpack_from('<4I',data,8)
    if (abi,isa)!=(1,1) or version not in (1,2,3,4) or not _header_bytes_valid(version,header,len(data)):raise ValueError('unsupported module header')
    if version<3 and any(data[120 if version==2 else 116:128]):raise ValueError('reserved module header bytes set')
    if version==4 and any(data[120:128]):raise ValueError("reserved native header fields set")
    if version>=2:
        kind=struct.unpack_from('<I',data,116)[0]
        if kind!=(2 if version==4 else 1):raise ValueError('unsupported module entry ABI')
        return kind
    return 1 if struct.unpack_from('<Q',data,108)[0]&0x3f0000 else 0


PACKAGE_LIMIT = 64 * 1024 * 1024
IMAGE_LIMIT = 64 * 1024 * 1024
RESIDENT_IMAGE_LIMIT = 128 * 1024 * 1024
SEGMENT_LIMIT = 64
RELOCATION_LIMIT = 262144
STACK_DEFAULT = 65536
NATIVE_STACK_DEFAULT = 32768
NATIVE_STACK_MIN = 16384
USER_STACK_MIN = 4096
STACK_LIMIT = 8 * 1024 * 1024
PORTABLE_IDENTITY = bytes.fromhex('291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7')


def stack_requirements(data):
    if entry_abi(data)==2:return 0,0
    if struct.unpack_from('<I', data, 8)[0] < 3:
        return NATIVE_STACK_DEFAULT, STACK_DEFAULT
    native, user = struct.unpack_from('<2I', data, 120)
    if (not NATIVE_STACK_MIN <= native <= STACK_LIMIT or not USER_STACK_MIN <= user <= STACK_LIMIT
            or (native | user) & 4095):
        raise ValueError('invalid module stack declaration')
    return native, user


ALL_CAPABILITIES_MASK = 0xffffffff


def validate_package(data, identity, *, capabilities=ALL_CAPABILITIES_MASK):
    """Independent worker preflight; never allocates or changes an image.

    Mirrors the Loader's descriptor/relocation contract and the actual native
    workers' capacities. The target identity is supplied by the chosen profile.
    This is corruption/ABI validation, not a package signature or sandbox.
    """
    kind=entry_abi(data)
    native=kind==2
    header_bytes=struct.unpack_from('<I',data,12)[0]
    if not header_bytes < len(data) <= PACKAGE_LIMIT:
        raise ValueError('module package exceeds native worker capacity')
    portable=(data[24:56] == PORTABLE_IDENTITY)
    if data[24:56] != identity and not portable:
        raise ValueError('module target or service entry differs')
    if portable and kind != 1:
        raise ValueError('portable modules must use copied-service EL0 entry ABI')
    native_stack, user_stack = stack_requirements(data)
    import hashlib
    if hashlib.sha256(data[128:]).digest() != data[56:88]:
        raise ValueError('module body checksum differs')
    optional_caps, header_flags = 0, 0
    period_ms, budget_ms = 33, 100
    init_array_offset, init_array_count = 0, 0
    lifecycle_tier, trigger_mask = 0, 0
    if header_bytes > HEADER_BASE:
        optional_caps, header_flags, hdr_reserved = struct.unpack_from('<QII', data, HEADER_BASE)
        if hdr_reserved != 0:
            raise ValueError('reserved extended module header bytes set')
        if header_flags & (HEADER_FLAG_MANDATORY_MASK & ~HEADER_FLAG_KNOWN_MANDATORY):
            raise ValueError('unsupported mandatory module header flags')
        if header_flags & HEADER_FLAG_SCHEDULE:
            if header_bytes < HEADER_EXT_SCHED:
                raise ValueError('truncated schedule extended header')
            pms, bms = struct.unpack_from('<II', data, 144)
            if pms:
                if not PERIOD_MIN <= pms <= PERIOD_MAX:
                    raise ValueError('module period_ms out of range')
                period_ms = pms
            if bms:
                if not BUDGET_MIN <= bms <= BUDGET_MAX:
                    raise ValueError('module budget_ms out of range')
                budget_ms = bms
        if header_flags & HEADER_FLAG_INIT_ARRAY:
            if not native:
                raise ValueError('init_array header extension requires native entry_abi == 2')
            if header_bytes < HEADER_EXT_INIT:
                raise ValueError('truncated init_array extended header')
            init_array_offset, init_array_count = struct.unpack_from('<II', data, 152)
            if not 1 <= init_array_count <= INIT_ARRAY_MAX or (init_array_offset & 7):
                raise ValueError('invalid init_array header declaration')
        if header_flags & HEADER_FLAG_LIFECYCLE:
            if header_bytes < HEADER_EXT_LIFECYCLE:
                raise ValueError('truncated lifecycle extended header')
            lifecycle_tier, trigger_mask = struct.unpack_from('<II', data, 160)
            if lifecycle_tier > 3:
                raise ValueError('module lifecycle_tier out of range')
            if trigger_mask & ~TRIGGER_KNOWN_MASK:
                raise ValueError('unknown module trigger_mask bits set')
    size, image, entry, count, relocs, required = struct.unpack_from('<5IQ', data, 88)
    if size != len(data) or not 0 < image <= (RESIDENT_IMAGE_LIMIT if native else IMAGE_LIMIT) or required & ~capabilities:
        raise ValueError('module size/image/capabilities outside native worker contract')
    if portable and (required & 0x80000):
        raise ValueError('portable modules cannot request FX_SDK_NATIVE')
    if not 0 < count <= SEGMENT_LIMIT or relocs > RELOCATION_LIMIT:
        raise ValueError('module segment/relocation capacity exceeded')
    table_end = header_bytes + count * 24 + relocs * 16
    if table_end > len(data):
        raise ValueError('module descriptor tables truncated')
    segments = [struct.unpack_from('<6I', data, header_bytes + i * 24) for i in range(count)]
    def overlaps(a, n, b, m):
        return a < b + m and b < a + n
    def inside(at, n, permission, backed=False):
        return any(at >= start and n <= (file_bytes if backed else memory_bytes) - (at - start)
                   and flags & permission == permission
                   for start, _, file_bytes, memory_bytes, flags, _ in segments)
    for i, (start, offset, file_bytes, memory_bytes, flags, alignment) in enumerate(segments):
        if (not memory_bytes or file_bytes > memory_bytes or start > image or memory_bytes > image - start
                or offset < table_end or offset > size or file_bytes > size - offset
                or flags & ~SEG_FLAG_MASK or not flags & 1 or flags & 6 == 6
                or not 0 < alignment <= 4096 or alignment & (alignment - 1) or start & (alignment - 1)):
            raise ValueError('invalid module segment')
        if flags & SEG_NOR_DECL:
            if (flags & SEG_PERM_MASK) != 1 or file_bytes != memory_bytes or memory_bytes < 16:
                raise ValueError('invalid FX_SEG_NOR_DECL segment')
        for other, file_at, file_n, memory_n, other_flags, _ in segments[:i]:
            if overlaps(start, memory_bytes, other, memory_n) or (file_bytes and file_n and overlaps(offset, file_bytes, file_at, file_n)):
                raise ValueError('overlapping module segments')
            if (flags & SEG_PERM_MASK) != (other_flags & SEG_PERM_MASK) and overlaps(start & ~4095, ((start + memory_bytes + 4095) & ~4095) - (start & ~4095),
                                                  other & ~4095, ((other + memory_n + 4095) & ~4095) - (other & ~4095)):
                raise ValueError('incompatible permissions share a native page')
    if entry & 3 or not inside(entry, 4, 4, True):
        raise ValueError('module entry is not backed executable code')
    if init_array_count and not inside(init_array_offset, init_array_count * 8, 1, True):
        raise ValueError('init_array outside backed readable segment')
    def inside_reloc(at, n):
        return any(at >= start and n <= memory_bytes - (at - start)
                   and (flags & 1) and not (flags & 4)
                   for start, _, _, memory_bytes, flags, _ in segments)
    seen = set()
    previous = -1
    for i in range(relocs):
        at, rkind, value = struct.unpack_from('<IIQ', data, header_bytes + count * 24 + i * 16)
        if (rkind != 1 or at & 7 or at in seen or not inside_reloc(at, 8)
                or value > 0xffffffff or not inside(value, 1, 1)):
            raise ValueError('invalid module relocation')
        if seen and at<=previous:raise ValueError("module relocations must be strictly ascending")
        previous=at
        seen.add(at)
    return dict(package_bytes=size, image_bytes=image, entry_offset=entry,
                segments=count, relocations=relocs, required=required, optional=optional_caps,
                header_bytes=header_bytes, header_flags=header_flags, entry_abi=kind,
                native_stack_bytes=native_stack, user_stack_bytes=user_stack,
                period_ms=period_ms, budget_ms=budget_ms,
                init_array_offset=init_array_offset, init_array_count=init_array_count,
                lifecycle_tier=lifecycle_tier,
                lifecycle_tier_name=LIFECYCLE_TIER_NAMES[lifecycle_tier],
                trigger_mask=trigger_mask)
