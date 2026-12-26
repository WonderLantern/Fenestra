"""Self-describing external .nor substitution files (FNOR v1 & v2) and .wlm FND1 declarations."""
import hashlib
import struct

FNOR_MAGIC = b"FNOR"
FNOR_VERSION = 1
FNOR_VERSION_2 = 2
FNOR_HEADER = struct.Struct("<4s3I32s32sQII")
FNOR_HEADER_MAX = 256
FNOR_FLAG_MULTI_TARGET = 1
FNOR_FLAG_MANDATORY_MASK = 0x0000FFFF
FNOR_TARGET_ENTRY = struct.Struct("<32sQQQII")
FNOR_MAX_TARGETS = 64
FNOR_ENTRY = struct.Struct("<QQII32sQ")
FNOR_ENTRY_HAS_ORIG_SHA = 1
FNOR_ENTRY_LIVE_DATA = 2
FNOR_ENTRY_FLAG_MANDATORY_MASK = 0x0000FFFF
FNOR_MAX_ENTRIES = 65536

FND1_MAGIC = b"FND1"
FND1_VERSION = 1
FND1_HEADER = struct.Struct("<4s3I")
FND1_ENTRY = struct.Struct("<II32s128s")
FND1_HAS_SHA256 = 1
FND1_OPTIONAL = 2
FND1_MAX_FILES = 128
FND1_PATH_BYTES = 128

assert FNOR_HEADER.size == 96
assert FNOR_TARGET_ENTRY.size == 64
assert FNOR_ENTRY.size == 64
assert FND1_HEADER.size == 16
assert FND1_ENTRY.size == 168


_WINDOWS_RESERVED_NAMES = frozenset(
    {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}
)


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
    for p in parts:
        stem = p.split(".", 1)[0].rstrip(" ").lower()
        if not p or p in (".", "..") or p[-1] in ". " or stem in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"invalid path segment in .nor path: {path!r}")
    if len(parts[-1]) <= 4:
        raise ValueError(f"empty filename stem before .nor: {path!r}")
    return norm


def _normalize_entries(entries, *, allow_live_data: bool = False):
    items = []
    for row in entries:
        extra_flags = 0
        if len(row) == 2:
            nor_offset, replacement = row
            original = None
        elif len(row) == 3:
            nor_offset, replacement, original = row
        elif len(row) == 4:
            nor_offset, replacement, original, extra_flags = row
            if not isinstance(extra_flags, int) or isinstance(extra_flags, bool) or extra_flags < 0:
                raise ValueError("invalid entry flags")
        else:
            raise ValueError("each entry must be (nor_offset, replacement[, original[, flags]])")
        replacement = bytes(replacement)
        if (not isinstance(nor_offset, int) or isinstance(nor_offset, bool) or
                nor_offset < 0 or not replacement or
                len(replacement) > 0xFFFFFFFF or
                nor_offset > 0xFFFFFFFFFFFFFFFF - len(replacement)):
            raise ValueError("invalid NOR span offset or replacement length")
        if extra_flags & ~FNOR_ENTRY_LIVE_DATA:
            raise ValueError(f"unsupported extra entry flags: {extra_flags:#x}")
        if (extra_flags & FNOR_ENTRY_LIVE_DATA) and not allow_live_data:
            raise ValueError("FX_NOR_ENTRY_LIVE_DATA requires FNOR v2")
        orig_sha = b"\x00" * 32
        flags = extra_flags
        if original is not None:
            original = bytes(original)
            if len(original) != len(replacement):
                raise ValueError("original bytes length must match replacement length")
            orig_sha = hashlib.sha256(original).digest()
            flags |= FNOR_ENTRY_HAS_ORIG_SHA
        if (flags & FNOR_ENTRY_LIVE_DATA) and not (flags & FNOR_ENTRY_HAS_ORIG_SHA):
            raise ValueError("LIVE_DATA entries require original_bytes (original_sha256)")
        items.append((nor_offset, replacement, flags, orig_sha))
    if not 1 <= len(items) <= FNOR_MAX_ENTRIES:
        raise ValueError("entry count out of range")
    items.sort(key=lambda r: (1 if (r[2] & FNOR_ENTRY_LIVE_DATA) else 0, r[0]))
    for i in range(1, len(items)):
        prev_off, prev_rep, prev_flags, _ = items[i - 1]
        cur_off, _, cur_flags, _ = items[i]
        if bool(prev_flags & FNOR_ENTRY_LIVE_DATA) == bool(cur_flags & FNOR_ENTRY_LIVE_DATA):
            if cur_off < prev_off + len(prev_rep):
                raise ValueError("overlapping NOR substitution spans")
    return items


def pack_nor(target_sha256: bytes, entries, *, version: int = FNOR_VERSION) -> bytes:
    """Pack [(nor_offset, replacement[, original[, flags]]), ...] into FNOR v1 or v2."""
    if version not in (FNOR_VERSION, FNOR_VERSION_2):
        raise ValueError(f"unsupported FNOR version: {version}")
    if not isinstance(target_sha256, (bytes, bytearray)) or len(target_sha256) != 32:
        raise ValueError("target_sha256 must be 32 bytes")
    entries_list = list(entries)
    has_live = any(len(r) == 4 and (r[3] & FNOR_ENTRY_LIVE_DATA) for r in entries_list)
    if has_live and version < FNOR_VERSION_2:
        version = FNOR_VERSION_2
    items = _normalize_entries(entries_list, allow_live_data=(version >= FNOR_VERSION_2))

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
        version,
        FNOR_HEADER.size,
        0,
        bytes(target_sha256),
        payload_sha256,
        FNOR_HEADER.size + len(body),
        len(items),
        0,
    )
    return header + body


def pack_nor_multi(targets) -> bytes:
    """Pack [(target_sha256, entries), ...] into a single multi-target FNOR v2 file."""
    target_list = list(targets)
    if not 1 <= len(target_list) <= FNOR_MAX_TARGETS:
        raise ValueError(f"target count out of range (1..{FNOR_MAX_TARGETS})")
    normalized = []
    seen = set()
    for target_sha256, entries in target_list:
        if not isinstance(target_sha256, (bytes, bytearray)) or len(target_sha256) != 32:
            raise ValueError("target_sha256 must be 32 bytes")
        key = bytes(target_sha256)
        if key == b"\x00" * 32:
            raise ValueError("target_sha256 cannot be all zeros in multi-target FNOR v2")
        if key in seen:
            raise ValueError("duplicate target_sha256 in multi-target FNOR v2")
        seen.add(key)
        items = _normalize_entries(list(entries), allow_live_data=True)
        normalized.append((key, items))

    dir_end = FNOR_HEADER.size + len(normalized) * FNOR_TARGET_ENTRY.size
    cursor = dir_end
    target_dir = bytearray()
    sections = bytearray()
    for key, items in normalized:
        manifest_off = cursor
        manifest_bytes = len(items) * FNOR_ENTRY.size
        payload_off = manifest_off + manifest_bytes
        pcur = payload_off
        manifest = bytearray()
        payload = bytearray()
        for nor_offset, replacement, flags, orig_sha in items:
            manifest += FNOR_ENTRY.pack(nor_offset, pcur, len(replacement), flags, orig_sha, 0)
            payload += replacement
            pcur += len(replacement)
        target_dir += FNOR_TARGET_ENTRY.pack(
            key, manifest_off, payload_off, len(payload), len(items), 0,
        )
        sections += manifest
        sections += payload
        cursor = pcur

    body = bytes(target_dir) + bytes(sections)
    payload_sha256 = hashlib.sha256(body).digest()
    header = FNOR_HEADER.pack(
        FNOR_MAGIC,
        FNOR_VERSION_2,
        FNOR_HEADER.size,
        FNOR_FLAG_MULTI_TARGET,
        b"\x00" * 32,
        payload_sha256,
        FNOR_HEADER.size + len(body),
        len(normalized),
        0,
    )
    return header + body


def diff_to_nor(original_fw: bytes, patched_fw: bytes, *, base_offset: int = 0,
                merge_gap: int = 64, target_sha256: bytes = None,
                include_orig_sha: bool = True, split_offsets=(),
                version: int = FNOR_VERSION) -> bytes:
    """Generate a verified FNOR .nor file from original vs patched firmware images."""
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
            probe = end + 1
            limit = min(n, end + 1 + merge_gap)
            while probe < limit and original_fw[probe] == patched_fw[probe]:
                probe += 1
            if probe < limit:
                end = probe + 1
            else:
                break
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
    return pack_nor(target_sha256, spans, version=version)


def _parse_manifest_entries(data: bytes, manifest_off: int, count: int,
                            payload_lo: int, payload_hi: int, version: int) -> list:
    if not 1 <= count <= FNOR_MAX_ENTRIES:
        raise ValueError("invalid FNOR entry count")
    if manifest_off + count * FNOR_ENTRY.size > len(data):
        raise ValueError("truncated FNOR manifest")
    allowed_flags = FNOR_ENTRY_HAS_ORIG_SHA | (FNOR_ENTRY_LIVE_DATA if version >= FNOR_VERSION_2 else 0)
    entries = []
    prev_nor_end = 0
    prev_live_end = 0
    seen_nor = False
    seen_live = False
    cursor = payload_lo
    for i in range(count):
        nor_off, pay_off, length, eflags, orig_sha, eres = FNOR_ENTRY.unpack_from(
            data, manifest_off + i * FNOR_ENTRY.size)
        if not length or eres:
            raise ValueError("invalid FNOR manifest entry")
        if (eflags & FNOR_ENTRY_FLAG_MANDATORY_MASK) & ~allowed_flags:
            raise ValueError("unsupported mandatory FNOR entry flags")
        is_live = bool(eflags & FNOR_ENTRY_LIVE_DATA)
        if is_live and not (eflags & FNOR_ENTRY_HAS_ORIG_SHA):
            raise ValueError("LIVE_DATA FNOR entry requires original_sha256")
        if nor_off > 0xFFFFFFFFFFFFFFFF - length:
            raise ValueError("FNOR manifest entry offset overflow")
        if is_live:
            if seen_live and nor_off < prev_live_end:
                raise ValueError("unsorted or overlapping FNOR live-data entries")
            prev_live_end = nor_off + length
            seen_live = True
        else:
            if seen_live:
                raise ValueError("FNOR manifest must list NOR entries before LIVE_DATA entries")
            if seen_nor and nor_off < prev_nor_end:
                raise ValueError("unsorted or overlapping FNOR manifest entries")
            prev_nor_end = nor_off + length
            seen_nor = True
        if pay_off < cursor or pay_off > payload_hi or length > payload_hi - pay_off:
            raise ValueError("invalid FNOR payload offset/length")
        entries.append(dict(
            nor_offset=nor_off,
            payload_offset=pay_off,
            bytes=length,
            flags=eflags,
            live_data=is_live,
            has_original_sha256=bool(eflags & FNOR_ENTRY_HAS_ORIG_SHA),
            original_sha256=orig_sha.hex() if (eflags & FNOR_ENTRY_HAS_ORIG_SHA) else None,
        ))
        cursor = pay_off + length
    return entries


def parse_nor(data: bytes) -> dict:
    """Validate and inspect an FNOR v1 or v2 .nor image."""
    if len(data) < FNOR_HEADER.size:
        raise ValueError("truncated FNOR header")
    magic, version, hdr_bytes, flags, target_sha, body_sha, file_bytes, count, reserved = FNOR_HEADER.unpack_from(data, 0)
    if (magic != FNOR_MAGIC or version not in (FNOR_VERSION, FNOR_VERSION_2) or
            hdr_bytes < FNOR_HEADER.size or hdr_bytes > FNOR_HEADER_MAX or (hdr_bytes & 7) != 0 or
            reserved != 0 or file_bytes != len(data)):
        raise ValueError("invalid FNOR header")
    allowed_hdr_flags = FNOR_FLAG_MULTI_TARGET if version >= FNOR_VERSION_2 else 0
    if (flags & FNOR_FLAG_MANDATORY_MASK) & ~allowed_hdr_flags:
        raise ValueError("unsupported mandatory FNOR header flags")
    if hashlib.sha256(data[FNOR_HEADER.size:]).digest() != body_sha:
        raise ValueError("FNOR body SHA-256 mismatch")

    if flags & FNOR_FLAG_MULTI_TARGET:
        if not 1 <= count <= FNOR_MAX_TARGETS:
            raise ValueError("invalid FNOR v2 target count")
        if target_sha != b"\x00" * 32:
            raise ValueError("multi-target FNOR v2 header target_sha256 must be zero")
        dir_end = hdr_bytes + count * FNOR_TARGET_ENTRY.size
        if dir_end > len(data):
            raise ValueError("truncated FNOR v2 target directory")
        cursor = dir_end
        seen = set()
        targets = []
        for i in range(count):
            tsha, moff, poff, pbytes, ecount, tflags = FNOR_TARGET_ENTRY.unpack_from(
                data, hdr_bytes + i * FNOR_TARGET_ENTRY.size)
            if tflags != 0 or tsha == b"\x00" * 32 or tsha in seen:
                raise ValueError("invalid or duplicate FNOR v2 target entry")
            seen.add(tsha)
            if not 1 <= ecount <= FNOR_MAX_ENTRIES:
                raise ValueError("invalid FNOR v2 target entry count")
            mbytes = ecount * FNOR_ENTRY.size
            if moff < cursor or moff + mbytes > poff or poff + pbytes > file_bytes:
                raise ValueError("overlapping or out-of-bounds FNOR v2 target section")
            entries = _parse_manifest_entries(data, moff, ecount, poff, poff + pbytes, version)
            targets.append(dict(
                target_sha256=tsha.hex(),
                manifest_offset=moff,
                payload_offset=poff,
                payload_bytes=pbytes,
                entry_count=ecount,
                entries=entries,
            ))
            cursor = poff + pbytes
        return dict(
            version=version,
            header_bytes=hdr_bytes,
            flags=flags,
            multi_target=True,
            file_bytes=file_bytes,
            sha256=hashlib.sha256(data).hexdigest(),
            target_sha256=None,
            payload_sha256=body_sha.hex(),
            target_count=count,
            targets=targets,
        )

    if not 1 <= count <= FNOR_MAX_ENTRIES:
        raise ValueError("invalid FNOR entry count")
    manifest_end = hdr_bytes + count * FNOR_ENTRY.size
    if manifest_end > len(data):
        raise ValueError("truncated FNOR manifest")
    entries = _parse_manifest_entries(data, hdr_bytes, count, manifest_end, file_bytes, version)
    return dict(
        version=version,
        header_bytes=hdr_bytes,
        flags=flags,
        multi_target=False,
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
        raise ValueError(f"NOR declaration count out of range (1..{FND1_MAX_FILES})")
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
