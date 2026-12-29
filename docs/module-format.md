# `.wlm` module format and `INDEX.FXC` catalog cache

This specification accompanies `include/fenestra_module.h`, `include/fenestra_module_lifecycle.h`, `host/module_header.py`, and `host/pack_module.py`. All integers are little-endian. The body checksum is SHA-256 (integrity check, not a cryptographic signature). The SDK packer emits v2 for default service modules, v3 when explicit stack sizes are given, and v4 for native EL1 resident modules.

## `.wlm` Header (128-byte base, extensible to 144–256 bytes in v2–v4)

| Offset | Bytes | Field |
| ---: | ---: | --- |
| `0` | `8` | ASCII `FENESTRA` |
| `8` | `4` | Format version: `1`, `2`, `3`, or `4` |
| `12` | `4` | Header length `header_bytes`: `128` in v1; `128` or `144..256` (8-byte aligned) in v2–v4 (`168` when `FX_MODULE_HEADER_FLAG_LIFECYCLE` is set) |
| `16` | `4` | ABI: `1` |
| `20` | `4` | ISA: `1` (AArch64) |
| `24` | `32` | Target `module_identity` from `targets/<target>.json` (`= application_sha256` on `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`; legacy pinned C 1.10 constant on `zr-c110`) or `PORTABLE_MODULE_IDENTITY` (`291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7`) for `--portable` EL0 SDK modules |
| `56` | `32` | SHA-256 of `[128, end of file)` (covers extended header bytes `[128, header_bytes)`, descriptor tables, and payload; runtime TOCTOU pinning hashes `[0, end)` in one pass via `fx_module_inspect_with_digest()`) |
| `88` | `4` | Total package bytes (format/parser ceiling: `64 MiB`) |
| `92` | `4` | Total loaded-image bytes (`64 MiB` EL0, `128 MiB` EL1 v4) |
| `96` | `4` | Entry offset within loaded image (4-byte aligned, inside file-backed executable segment) |
| `100` | `4` | Segment count: `1..64` (`FX_MODULE_SEGMENTS`) |
| `104` | `4` | Relocation count: `0..262,144` (`FX_MODULE_RELOCATIONS`; `SHT_RELA` + `SHT_RELR` decoded, `PT_GNU_RELRO` promoted) |
| `108` | `8` | Required capability bitmap (64-bit wire field; `1.x` assigns bits within `0..31`, including `FX_SDK_SIMD = 0x400000` bit 22, `FX_SDK_ACCELERATOR` bit 23, `FX_SDK_SUBSTITUTION` bit 24; unsupported bits fail closed via `required & ~caps`) |
| `116` | `4` | v2/v3/v4 entry ABI: `1` (copied EL0 services) or `2` (v4 native EL1 `fenestra_native_entry`); reserved zero in v1 |
| `120` | `4` | v3 native EL1 service stack bytes (`16,384..8,388,608 B`, 4 KiB-aligned; default `32,768 B` when v1/v2); **must be zero in v1, v2, and v4** |
| `124` | `4` | v3 EL0 user stack bytes (`4,096..8,388,608 B`, 4 KiB-aligned; default `65,536 B` when v1/v2); **must be zero in v1, v2, and v4** |
| `128` | `8` | *(Optional, `header_bytes >= 144`)* Lossless 64-bit advisory `optional_capabilities` (e.g. `0x400000` with `--optional 0x400000 --simd-source <file.c>`) |
| `136` | `4` | *(Optional, `header_bytes >= 144`)* `header_flags`: bits `0..15` mandatory (bit `1` = `FX_MODULE_HEADER_FLAG_INIT_ARRAY`, `entry_abi == 2` only; unknown mandatory bits fail closed with `FX_CAPABILITY`); bits `16..31` advisory (bit `17` = `FX_MODULE_HEADER_FLAG_SCHEDULE`, bit `18` = **`FX_MODULE_HEADER_FLAG_LIFECYCLE`**) |
| `140` | `4` | *(Optional, `header_bytes >= 144`)* Reserved zero (`header_reserved`) |
| `144` | `8` | *(Optional, `header_bytes >= 152`, `FLAG_SCHEDULE`)* `period_ms` (`8..5000`, default `33`) and `budget_ms` (`10..2000`, default `100`) |
| `152` | `8` | *(Optional, `header_bytes >= 160`, `FLAG_INIT_ARRAY`)* `init_array_offset` and `init_array_count` (`1..1024`, `entry_abi == 2` only) |
| `160` | `4` | *(Optional, `header_bytes >= 168`, **`FLAG_LIFECYCLE`**)* `lifecycle_tier`: `0` = `FX_MODULE_TIER_RESIDENT` (default when bit 18 unset), `1` = `FX_MODULE_TIER_ONESHOT`, `2` = `FX_MODULE_TIER_ON_DEMAND`, `3` = `FX_MODULE_TIER_DORMANT`; values `> 3` fail closed with `FX_BOUNDS` |
| `164` | `4` | *(Optional, `header_bytes >= 168`, **`FLAG_LIFECYCLE`**)* `trigger_mask`: `FX_TRIGGER_MENU_OPEN` (`1<<0`), `PHOTO_MODE` (`1<<1`), `VIDEO_MODE` (`1<<2`), `USB_CONNECTED` (`1<<3`), `LIVE_VIEW` (`1<<4`); known mask `0x1f` (must be `0` unless `lifecycle_tier == ON_DEMAND`; `0` with `ON_DEMAND` defaults at runtime to `FX_TRIGGER_MENU_OPEN`) |
| `168..header_bytes` | — | *(Optional)* Future extension metadata bytes (covered by body SHA-256) |

### Target `module_identity` Table (`targets/*.json`)

| Target | `module_identity` |
| --- | --- |
| `zr-c110` | `43bf4f5f1278fa6b0a551ceb6fa4ee749dc74bbc8a5ef4fba19b30062184e546` *(legacy C 1.10 pin)* |
| `zr-c200` | `3816aedfb282d43a789621a7ace741ef3c2696ea318c35a29f2fdac214682978` (`= application_sha256`) |
| `z9-c532` | `6380ded18395ce11cb327c766721274c85127d2cf1a1e887ee60e3d156810bdd` (`= application_sha256`) |
| `z9-c533` | `21ee53fe528b05099719723396134c8adf76a4491c33de61cc89c0ce4a872010` (`= application_sha256`) |
| `z63-c201` | `d78e4d0358f550d9f3a3a9da3a8beee314a3b90de8bcc13117e029f7821cf252` (`= application_sha256`) |
| `--portable` (EL0 only) | `291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7` (`PORTABLE_MODULE_IDENTITY`) |

## Segment and Relocation Tables

- **Segment table** (starts at `header_bytes`, `24 B` `<6I` per entry): `(image_offset, file_offset, file_bytes, mem_bytes, flags, align)`. Permissions: `R = 1`, `W = 2`, `X = 4`, optional `FX_SEG_NOR_DECL = 8` (marks an `FND1` external `.nor` declaration segment alongside `R`). Non-overlapping, readable, no W+X, distinct permissions cannot share a 4 KiB page, entry inside file-backed executable code.
- **Relocation table** (follows segment table, `16 B` `<IIQ` per entry): `(dest_offset, type=1 R_AARCH64_RELATIVE, target_offset)`. Destinations must be **strictly ascending**, 8-byte aligned, inside readable non-executable data (RW or RELRO), targeting readable image memory.

## Validated Card Catalog Cache (`A:\FENESTRA\INDEX.FXC` v2)

To avoid reopening `DORMANT` and `ON_DEMAND` `.wlm` headers and to classify early-boot vs deferred modules in RAM on warm cold-boots (`N = 14..31`), Core maintains a pure Layer-2 validated cache file `A:\FENESTRA\INDEX.FXC` (`include/fenestra_module_lifecycle.h`, `src/module_index_cache.c`):

| Record | Size | Little-Endian Fields |
| --- | ---: | --- |
| `FxIndexCacheHeader` | `64 B` | `magic = "FXIC"` (`0x43495846`), `version = 2`, `header_bytes = 64`, `entry_count` (`0..128`), `target_sha256[32]`, `dir_fingerprint` (`u64` FNV-1a over sorted `(filename, byte_size)` directory entries), `crc32` (IEEE CRC-32 over header with `crc32` zeroed + all entries; runtime-probed GPR-only AArch64 `crc32x`/`crc32b` with nibble fallback), `reserved = 0` |
| `FxIndexCacheEntry` × `entry_count` | `152 B` each | `id[32]`, `file[64]`, `bytes`, `image_bytes`, `entry_abi`, `required`, `lifecycle_tier`, `trigger_mask`, `period_ms`, `budget_ms`, `optional(u64)`, `stacks.native_bytes`, `stacks.user_bytes`, `boot_flags` (`bit 0 = FX_INDEX_CACHE_FLAG_EARLY`), `reserved = 0` |

Any single-bit corruption, version mismatch (including legacy v1 files), unknown `boot_flags`, non-zero `reserved`, invalid stacks, size mismatch, firmware mismatch (`target_sha256`), or added/removed/resized `.wlm` (`dir_fingerprint` mismatch) invalidates `INDEX.FXC` fail-closed and triggers a clean full preflight scan (writing `INDEX.FXC` asynchronously after `boot_settled = 1`).

## Implementing a packer or validator

Validate lengths, header bounds, and lifecycle fields before hashing or allocating. Use `host/module_header.py:validate_package()` (including `parse_lifecycle_tier()` and `parse_trigger_mask()`) and cross-check bit-for-bit against `src/module.c:fx_module_preflight_metadata()` and `fx_module_header_lifecycle()`.
