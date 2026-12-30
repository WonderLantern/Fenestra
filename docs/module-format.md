# `.wlm` module format and `INDEX.FXC` catalog cache

This specification accompanies `include/fenestra_module.h`, `include/fenestra_module_lifecycle.h`, `host/module_header.py`, and `host/pack_module.py`. All integers are little-endian. The body checksum is SHA-256 (integrity check, not a cryptographic signature). The SDK packer emits v2 for default service modules, v3 when explicit stack sizes are given, and v4 for native EL1 resident modules.

## `.wlm` Header (128-byte base, extensible to 144–256 bytes in v2–v4)

| Offset | Bytes | Field |
| ---: | ---: | --- |
| `0` | `8` | ASCII `FENESTRA` (`FX_MODULE_HEADER = 128`, `FX_MODULE_HEADER_EXT_MIN = 144`, `FX_MODULE_HEADER_EXT_SCHED = 152`, `FX_MODULE_HEADER_EXT_INIT = 160`, `FX_MODULE_HEADER_EXT_LIFECYCLE = 168`, `FX_MODULE_HEADER_MAX = 256`) |
| `8` | `4` | Format version: `1`, `2`, `3`, or `4` |
| `12` | `4` | Header length `header_bytes`: `128` in v1; `128` or `144..256` (8-byte aligned) in v2–v4 (`168` when `FX_MODULE_HEADER_FLAG_LIFECYCLE` is set) |
| `16` | `4` | ABI: `1` (`FX_ABI`) |
| `20` | `4` | ISA: `1` (`FX_ISA_AARCH64`) |
| `24` | `32` | Target `module_identity` from `targets/<target>.json` (`= application_sha256` on `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`; legacy pinned C 1.10 constant on `zr-c110`) or `PORTABLE_MODULE_IDENTITY` (`FX_MODULE_PORTABLE_IDENTITY_INIT`: `291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7`) for `--portable` EL0 SDK modules |
| `56` | `32` | SHA-256 of `[128, end of file)` (covers extended header bytes `[128, header_bytes)`, descriptor tables, and payload; runtime TOCTOU pinning hashes `[0, end)` in one pass via `fx_module_inspect_digest()`) |
| `88` | `4` | Total package bytes (format/parser ceiling: `FX_MODULE_MEMORY_LIMIT = FX_NATIVE_MODULE_PACKAGE_LIMIT = 64 MiB`) |
| `92` | `4` | Total loaded-image bytes (`FX_NATIVE_MODULE_IMAGE_LIMIT = 64 MiB` EL0, `FX_RESIDENT_IMAGE_LIMIT = 128 MiB` EL1 v4) |
| `96` | `4` | Entry offset within loaded image (4-byte aligned, inside file-backed executable segment) |
| `100` | `4` | Segment count: `1..64` (`FX_MODULE_SEGMENTS`) |
| `104` | `4` | Relocation count: `0..262,144` (`FX_MODULE_RELOCATIONS = FX_RESIDENT_RELOCATIONS`; `SHT_RELA` + `SHT_RELR` decoded, `PT_GNU_RELRO` promoted) |
| `108` | `8` | Required capability bitmap (64-bit wire field; `1.x` assigns bits within `0..31`, including `FX_SDK_SIMD = 0x400000` bit 22, plus reserved future extension bits `FX_SDK_ACCELERATOR` bit 23 and `FX_SDK_SUBSTITUTION` bit 24 declared in internal `include/fenestra_extension_services.h`; unsupported bits fail closed via `required & ~caps`) |
| `116` | `4` | v2/v3/v4 entry ABI: `0` = `FX_MODULE_ENTRY_LEGACY` (v1 only), `1` = `FX_MODULE_ENTRY_SERVICES` (copied EL0 services), or `2` = `FX_MODULE_ENTRY_NATIVE` (v4 native EL1 `fenestra_native_entry`); reserved zero in v1 |
| `120` | `4` | v3 native EL1 service stack bytes (`FX_MODULE_NATIVE_STACK_COMPACT_MIN = 16,384 B` runtime v6 minimum / `FX_MODULE_NATIVE_STACK_MIN = 32,768 B` legacy floor, up to `FX_MODULE_STACK_MAX = 8,388,608 B`, 4 KiB-aligned; default `FX_MODULE_NATIVE_STACK_DEFAULT = 32,768 B`, legacy `FX_MODULE_STACK_DEFAULT = 65,536 B`); **must be zero in v1, v2, and v4** |
| `124` | `4` | v3 EL0 user stack bytes (`FX_MODULE_USER_STACK_MIN = 4,096 B` .. `FX_MODULE_STACK_MAX = 8,388,608 B`, 4 KiB-aligned; default `FX_MODULE_STACK_DEFAULT = 65,536 B` when v1/v2); **must be zero in v1, v2, and v4** |
| `128` | `8` | *(Optional, `header_bytes >= 144`)* Lossless 64-bit advisory `optional_capabilities` (e.g. `0x400000` with `--optional 0x400000 --simd-source <file.c>`) |
| `136` | `4` | *(Optional, `header_bytes >= 144`)* `header_flags`: bits `0..15` mandatory (`FX_MODULE_HEADER_FLAG_MANDATORY_MASK = 0x0000ffff`; known mandatory mask `FX_MODULE_HEADER_FLAG_KNOWN_MANDATORY = FX_MODULE_HEADER_FLAG_INIT_ARRAY = 1<<1`, `entry_abi == 2` only; unknown mandatory bits fail closed with `FX_CAPABILITY`); bits `16..31` advisory (bit `17` = `FX_MODULE_HEADER_FLAG_SCHEDULE`, bit `18` = **`FX_MODULE_HEADER_FLAG_LIFECYCLE`**) |
| `140` | `4` | *(Optional, `header_bytes >= 144`)* Reserved zero (`header_reserved`) |
| `144` | `8` | *(Optional, `header_bytes >= 152`, `FX_MODULE_HEADER_FLAG_SCHEDULE`)* `period_ms` (`FX_MODULE_PERIOD_MIN = 8` .. `FX_MODULE_PERIOD_MAX = 5000`, default `FX_MODULE_PERIOD_DEFAULT = 33`) and `budget_ms` (`FX_MODULE_BUDGET_MIN = 10` .. `FX_MODULE_BUDGET_MAX = 2000`, default `FX_MODULE_BUDGET_DEFAULT = 100`) |
| `152` | `8` | *(Optional, `header_bytes >= 160`, `FX_MODULE_HEADER_FLAG_INIT_ARRAY`)* `init_array_offset` and `init_array_count` (`1..FX_MODULE_INIT_ARRAY_MAX` = `1024`, `entry_abi == 2` only) |
| `160` | `4` | *(Optional, `header_bytes >= 168`, **`FX_MODULE_HEADER_FLAG_LIFECYCLE`**)* `lifecycle_tier`: `0` = `FX_MODULE_TIER_RESIDENT` (default when bit 18 unset), `1` = `FX_MODULE_TIER_ONESHOT`, `2` = `FX_MODULE_TIER_ON_DEMAND`, `3` = `FX_MODULE_TIER_DORMANT`; values `> 3` fail closed with `FX_BOUNDS` |
| `164` | `4` | *(Optional, `header_bytes >= 168`, **`FX_MODULE_HEADER_FLAG_LIFECYCLE`**)* `trigger_mask`: `FX_TRIGGER_MENU_OPEN` (`1<<0`), `FX_TRIGGER_PHOTO_MODE` (`1<<1`), `FX_TRIGGER_VIDEO_MODE` (`1<<2`), `FX_TRIGGER_USB_CONNECTED` (`1<<3`), `FX_TRIGGER_LIVE_VIEW` (`1<<4`); known mask `FX_TRIGGER_KNOWN_MASK = 0x1f` (must be `0` unless `lifecycle_tier == FX_MODULE_TIER_ON_DEMAND`; `0` with `ON_DEMAND` defaults at runtime to `FX_TRIGGER_MENU_OPEN`) |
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

- **Segment table** (starts at `header_bytes`, `24 B` `<6I` per `FxSegment` entry): `(image_offset, file_offset, file_bytes, memory_bytes, flags, alignment)`. Permissions (`FX_SEG_PERM_MASK = 7`, total valid mask `FX_SEG_FLAG_MASK = 15`): `FX_READ = 1`, `FX_WRITE = 2`, `FX_EXECUTE = 4`, optional `FX_SEG_NOR_DECL = 8` (marks an `FND1` external `.nor` declaration segment alongside `FX_READ`). Non-overlapping, readable, no W+X, distinct permissions cannot share a 4 KiB page, entry inside file-backed executable code.
- **Relocation table** (follows segment table, `16 B` `<IIQ` per entry): `(dest_offset, type=1 R_AARCH64_RELATIVE, target_offset)`. Destinations must be **strictly ascending**, 8-byte aligned, inside readable non-executable data (RW or RELRO), targeting readable image memory.

## Validated Card Catalog Cache (`A:\FENESTRA\INDEX.FXC` v2)

To avoid reopening `DORMANT` and `ON_DEMAND` `.wlm` headers and to classify early-boot vs deferred modules in RAM on warm cold-boots (`N = 14..31`), Core maintains a pure Layer-2 validated cache file `A:\FENESTRA\INDEX.FXC` (`include/fenestra_module_lifecycle.h`, `src/module_index_cache.c`). Constants: `FX_INDEX_CACHE_MAGIC = 0x43495846` (`"FXIC"`), `FX_INDEX_CACHE_VERSION = 2`, `FX_INDEX_CACHE_MAX = 128`, `FX_INDEX_CACHE_FLAG_EARLY = 1<<0`, `FX_INDEX_CACHE_FLAGS_KNOWN = FX_INDEX_CACHE_FLAG_EARLY`.

### `FxIndexCacheHeader` (`64 B`, little-endian)

| Offset | Bytes | Type | Field | Semantics |
| ---: | ---: | --- | --- | --- |
| `+0` | `4` | `uint32_t` | `magic` | `FX_INDEX_CACHE_MAGIC` (`0x43495846`, ASCII `"FXIC"`) |
| `+4` | `4` | `uint32_t` | `version` | `FX_INDEX_CACHE_VERSION` (`2`; legacy v1 fails closed) |
| `+8` | `4` | `uint32_t` | `header_bytes` | Exact `64` (`sizeof(FxIndexCacheHeader)`) |
| `+12` | `4` | `uint32_t` | `entry_count` | Number of trailing `FxIndexCacheEntry` records (`0..FX_INDEX_CACHE_MAX` = `128`) |
| `+16` | `32` | `uint8_t[32]` | `target_sha256` | Full stock application SHA-256 binding cache to exact camera firmware |
| `+48` | `8` | `uint64_t` | `dir_fingerprint` | FNV-1a digest over sorted `(filename, byte_size)` directory entries (`fx_index_cache_fingerprint()`) |
| `+56` | `4` | `uint32_t` | `crc32` | IEEE 802.3 CRC-32 over header (with `crc32` zeroed) + all `entry_count * 152` entry bytes (runtime-probed GPR-only AArch64 `crc32x`/`crc32b` with nibble fallback) |
| `+60` | `4` | `uint32_t` | `reserved` | Must be `0` |

### `FxIndexCacheEntry` (`152 B` each, little-endian, starting at offset `64`)

| Offset | Bytes | Type | Field | Semantics |
| ---: | ---: | --- | --- | --- |
| `+0` | `32` | `char[32]` | `id` | NUL-terminated canonical module ID (`FX_MODULE_ID_BYTES = 32`) |
| `+32` | `64` | `char[64]` | `file` | NUL-terminated filename under `A:\FENESTRA\` (`FX_MODULE_FILE_BYTES = 64`) |
| `+96` | `4` | `uint32_t` | `bytes` | On-card `.wlm` package byte length |
| `+100` | `4` | `uint32_t` | `image_bytes` | Validated loaded image byte length |
| `+104` | `4` | `uint32_t` | `entry_abi` | `FX_MODULE_ENTRY_LEGACY` (`0`), `FX_MODULE_ENTRY_SERVICES` (`1`), or `FX_MODULE_ENTRY_NATIVE` (`2`) |
| `+108` | `4` | `uint32_t` | `required` | Low 32-bit `required_capabilities` mask |
| `+112` | `4` | `uint32_t` | `lifecycle_tier` | `0..3` (`FX_MODULE_TIER_RESIDENT`..`FX_MODULE_TIER_DORMANT`) |
| `+116` | `4` | `uint32_t` | `trigger_mask` | `FX_TRIGGER_*` mask (`<= FX_TRIGGER_KNOWN_MASK`) |
| `+120` | `4` | `uint32_t` | `period_ms` | Declared scheduler period (`8..5000`) |
| `+124` | `4` | `uint32_t` | `budget_ms` | Declared scheduler budget (`10..2000`) |
| `+128` | `8` | `uint64_t` | `optional` | Full 64-bit `optional_capabilities` |
| `+136` | `4` | `uint32_t` | `stacks.native_bytes` | EL1 service stack size (`FxModuleStacks.native_bytes`) |
| `+140` | `4` | `uint32_t` | `stacks.user_bytes` | EL0 user stack size (`FxModuleStacks.user_bytes`) |
| `+144` | `4` | `uint32_t` | `boot_flags` | Bit `0` = `FX_INDEX_CACHE_FLAG_EARLY` (classified via `fx_module_classify_boot_flags()`); unknown bits fail closed |
| `+148` | `4` | `uint32_t` | `reserved` | Must be `0` |

Any single-bit corruption, version mismatch (including legacy v1 files), unknown `boot_flags`, non-zero `reserved`, invalid stacks, size mismatch, firmware mismatch (`target_sha256`), or added/removed/resized `.wlm` (`dir_fingerprint` mismatch) invalidates `INDEX.FXC` fail-closed and triggers a clean full preflight scan (writing `INDEX.FXC` asynchronously after `boot_settled = 1`).

## Implementing a packer or validator

Validate lengths, header bounds, and lifecycle fields before hashing or allocating. Use `host/module_header.py:validate_package()` (including `parse_lifecycle_tier()` and `parse_trigger_mask()`) and cross-check bit-for-bit against `src/module.c:fx_module_preflight_metadata()` and `fx_module_header_lifecycle()`.
