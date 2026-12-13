"""Self-describing external .nor substitution files (FNOR v1) and .wlm FND1 declarations."""
import hashlib
import struct

FNOR_MAGIC = b"FNOR"
FNOR_VERSION = 1
FNOR_HEADER = struct.Struct("<4s3I32s32sQII")
FNOR_HEADER_MAX = 256
FNOR_FLAG_MANDATORY_MASK = 0x0000FFFF
FNOR_ENTRY = struct.Struct("<QQII32sQ")
FNOR_ENTRY_HAS_ORIG_SHA = 1
FNOR_ENTRY_FLAG_MANDATORY_MASK = 0x0000FFFF
FNOR_MAX_ENTRIES = 4096

FND1_MAGIC = b"FND1"
FND1_VERSION = 1
FND1_HEADER = struct.Struct("<4s3I")
FND1_ENTRY = struct.Struct("<II32s128s")
FND1_HAS_SHA256 = 1
FND1_OPTIONAL = 2
FND1_MAX_FILES = 32
FND1_PATH_BYTES = 128

assert FNOR_HEADER.size == 96
assert FNOR_ENTRY.size == 64
assert FND1_HEADER.size == 16
assert FND1_ENTRY.size == 168


def validate_nor_relpath(path: str) -> str:
    if not isinstance(path, str):
        raise ValueError("NOR path must be a string")
    raw = path.encode("ascii")
    if len(raw) < 5 or len(raw) >= FND1_PATH_BYTES:
        raise ValueError(f"invalid .nor relative path length: {path!r}")
    if not path.lower().endswith(".nor"):
        raise ValueError(f"external NOR file must end with .nor: {path!r}")
    if any(b < 0x20 or b >= 0x7F or chr(b) in ':*?"<>|' for b in raw):
        raise ValueError(f"disallowed character in .nor path: {path!r}")
    norm = path.replace("\\", "/")
    parts = norm.split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid path segment in .nor path: {path!r}")
    if len(parts[-1]) <= 4:
        raise ValueError(f"empty filename stem before .nor: {path!r}")
    return norm


def pack_nor(target_sha256: bytes, entries) -> bytes:
    """Pack [(nor_offset, replacement_bytes, original_bytes_or_None), ...] into FNOR v1."""
    if not isinstance(target_sha256, (bytes, bytearray)) or len(target_sha256) != 32:
        raise ValueError("target_sha256 must be 32 bytes")
    items = []
    for row in entries:
        if len(row) == 2:
            nor_offset, replacement = row
            original = None
        elif len(row) == 3:
            nor_offset, replacement, original = row
        else:
            raise ValueError("each entry must be (nor_offset, replacement[, original])")
        replacement = bytes(replacement)
        if (not isinstance(nor_offset, int) or isinstance(nor_offset, bool) or
                nor_offset < 0 or not replacement or
                len(replacement) > 0xFFFFFFFF or
                nor_offset > 0xFFFFFFFFFFFFFFFF - len(replacement)):
            raise ValueError("invalid NOR span offset or replacement length")
        orig_sha = b"\x00" * 32
        flags = 0
        if original is not None:
            original = bytes(original)
            if len(original) != len(replacement):
                raise ValueError("original bytes length must match replacement length")
            orig_sha = hashlib.sha256(original).digest()
            flags |= FNOR_ENTRY_HAS_ORIG_SHA
        items.append((nor_offset, replacement, flags, orig_sha))
    if not 1 <= len(items) <= FNOR_MAX_ENTRIES:
        raise ValueError("entry count out of range")
    items.sort(key=lambda r: r[0])
    for i in range(1, len(items)):
        prev_off, prev_rep, _, _ = items[i - 1]
        if items[i][0] < prev_off + len(prev_rep):
            raise ValueError("overlapping NOR substitution spans")

    manifest_end = FNOR_HEADER.size + len(items) * FNOR_ENTRY.size
    cursor = manifest_end
    manifest = bytearray()
    payload = bytearray()
    for nor_offset, replacement, flags, orig_sha in items:
        manifest += FNOR_ENTRY.pack(nor_offset, cursor, len(replacement), flags, orig_sha, 0)
        payload += replacement
        cursor += len(replacement)
    body = bytes(manifest) + bytes(payload)
    payload_sha256 = hashlib.sha256(body).digest()
    header = FNOR_HEADER.pack(
        FNOR_MAGIC,
        FNOR_VERSION,
        FNOR_HEADER.size,
        0,
        bytes(target_sha256),
        payload_sha256,
        FNOR_HEADER.size + len(body),
        len(items),
        0,
    )
    return header + body


def diff_to_nor(original_fw: bytes, patched_fw: bytes, *, base_offset: int = 0,
                merge_gap: int = 64, target_sha256: bytes = None,
                include_orig_sha: bool = True, split_offsets=()) -> bytes:
    """Generate a verified FNOR v1 .nor file from original vs patched firmware images."""
    if len(original_fw) != len(patched_fw):
        raise ValueError("original and patched firmware lengths must match")
    if merge_gap < 0:
        raise ValueError("merge_gap must be >= 0")
    if target_sha256 is None:
        target_sha256 = hashlib.sha256(original_fw).digest()
    n = len(original_fw)
    boundaries = sorted({off for off in split_offsets if 0 < off < n})
    spans = []
    i = 0
    while i < n:
        if original_fw[i] == patched_fw[i]:
            i += 1
            continue
        start = i
        end = i + 1
        while end < n:
            if original_fw[end] != patched_fw[end]:
                end += 1
                continue
            # Look ahead up to merge_gap unchanged bytes to coalesce nearby patches.
            probe = end + 1
            limit = min(n, end + 1 + merge_gap)
            while probe < limit and original_fw[probe] == patched_fw[probe]:
                probe += 1
            if probe < limit:
                end = probe + 1
            else:
                break
        # Never allow a single span to straddle a partition boundary (e.g. SOLID/SNOR_USER).
        seg_start = start
        for b in boundaries:
            if seg_start < b < end:
                orig_slice = original_fw[seg_start:b] if include_orig_sha else None
                spans.append((base_offset + seg_start, patched_fw[seg_start:b], orig_slice))
                seg_start = b
        orig_slice = original_fw[seg_start:end] if include_orig_sha else None
        spans.append((base_offset + seg_start, patched_fw[seg_start:end], orig_slice))
        i = end
    if not spans:
        raise ValueError("no differences found between original and patched firmware")
    return pack_nor(target_sha256, spans)


def parse_nor(data: bytes) -> dict:
    """Validate and inspect an FNOR v1 .nor image."""
    if len(data) < FNOR_HEADER.size:
        raise ValueError("truncated FNOR header")
    magic, version, hdr_bytes, flags, target_sha, body_sha, file_bytes, count, reserved = FNOR_HEADER.unpack_from(data, 0)
    if (magic != FNOR_MAGIC or version != FNOR_VERSION or
            hdr_bytes < FNOR_HEADER.size or hdr_bytes > FNOR_HEADER_MAX or (hdr_bytes & 7) != 0 or
            reserved != 0 or file_bytes != len(data) or not 1 <= count <= FNOR_MAX_ENTRIES):
        raise ValueError("invalid FNOR header")
    if flags & FNOR_FLAG_MANDATORY_MASK:
        raise ValueError("unsupported mandatory FNOR header flags")
    manifest_end = hdr_bytes + count * FNOR_ENTRY.size
    if manifest_end > len(data):
        raise ValueError("truncated FNOR manifest")
    if hashlib.sha256(data[FNOR_HEADER.size:]).digest() != body_sha:
        raise ValueError("FNOR body SHA-256 mismatch")
    entries = []
    prev_nor_end = 0
    cursor = manifest_end
    for i in range(count):
        nor_off, pay_off, length, eflags, orig_sha, eres = FNOR_ENTRY.unpack_from(data, hdr_bytes + i * FNOR_ENTRY.size)
        if not length or eres:
            raise ValueError("invalid FNOR manifest entry")
        if (eflags & FNOR_ENTRY_FLAG_MANDATORY_MASK) & ~FNOR_ENTRY_HAS_ORIG_SHA:
            raise ValueError("unsupported mandatory FNOR entry flags")
        if nor_off > 0xFFFFFFFFFFFFFFFF - length:
            raise ValueError("FNOR manifest entry offset overflow")
        if i and nor_off < prev_nor_end:
            raise ValueError("unsorted or overlapping FNOR manifest entries")
        if pay_off < cursor or pay_off > file_bytes or length > file_bytes - pay_off:
            raise ValueError("invalid FNOR payload offset/length")
        entries.append(dict(
            nor_offset=nor_off,
            payload_offset=pay_off,
            bytes=length,
            flags=eflags,
            has_original_sha256=bool(eflags & FNOR_ENTRY_HAS_ORIG_SHA),
            original_sha256=orig_sha.hex() if (eflags & FNOR_ENTRY_HAS_ORIG_SHA) else None,
        ))
        prev_nor_end = nor_off + length
        cursor = pay_off + length
    return dict(
        version=version,
        header_bytes=hdr_bytes,
        flags=flags,
        file_bytes=file_bytes,
        sha256=hashlib.sha256(data).hexdigest(),
        target_sha256=target_sha.hex(),
        payload_sha256=body_sha.hex(),
        entry_count=count,
        entries=entries,
    )


def build_nor_decl(decls) -> bytes:
    """Build an FND1 v1 declaration blob for embedding in a .wlm FX_READ segment.

    Each item is a dict with keys: path (str), sha256 (optional 32B bytes or hex str), optional (bool).
    """
    items = list(decls)
    if not 1 <= len(items) <= FND1_MAX_FILES:
        raise ValueError("NOR declaration count out of range (1..32)")
    body = bytearray()
    for item in items:
        if isinstance(item, str):
            path, digest, optional = item, None, False
        elif isinstance(item, dict):
            path = item["path"]
            digest = item.get("sha256")
            optional = bool(item.get("optional", False))
        else:
            raise ValueError("declaration must be a path string or dict")
        norm = validate_nor_relpath(path)
        flags = FND1_OPTIONAL if optional else 0
        sha_bytes = b"\x00" * 32
        if digest is not None:
            sha_bytes = bytes.fromhex(digest) if isinstance(digest, str) else bytes(digest)
            if len(sha_bytes) != 32:
                raise ValueError("declaration sha256 must be 32 bytes")
            flags |= FND1_HAS_SHA256
        raw_path = norm.encode("ascii").ljust(FND1_PATH_BYTES, b"\x00")
        body += FND1_ENTRY.pack(flags, 0, sha_bytes, raw_path)
    total = FND1_HEADER.size + len(body)
    return FND1_HEADER.pack(FND1_MAGIC, FND1_VERSION, total, len(items)) + bytes(body)


def parse_nor_decl(data: bytes) -> list:
    if len(data) < FND1_HEADER.size:
        raise ValueError("truncated FND1 header")
    magic, version, total, count = FND1_HEADER.unpack_from(data, 0)
    if (magic != FND1_MAGIC or version != FND1_VERSION or total != len(data) or
            not 1 <= count <= FND1_MAX_FILES or FND1_HEADER.size + count * FND1_ENTRY.size != total):
        raise ValueError("invalid FND1 header")
    out = []
    for i in range(count):
        flags, reserved, sha_bytes, raw_path = FND1_ENTRY.unpack_from(data, FND1_HEADER.size + i * FND1_ENTRY.size)
        if reserved or (flags & ~(FND1_HAS_SHA256 | FND1_OPTIONAL)):
            raise ValueError("invalid FND1 entry flags")
        head, sep, tail = raw_path.partition(b"\x00")
        if not sep or any(tail):
            raise ValueError("FND1 entry path must be NUL-terminated and zero-padded")
        path = head.decode("ascii")
        validate_nor_relpath(path)
        out.append(dict(
            path=path,
            optional=bool(flags & FND1_OPTIONAL),
            sha256=sha_bytes.hex() if (flags & FND1_HAS_SHA256) else None,
        ))
    return out
