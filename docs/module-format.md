# `.wlm` module format

This specification accompanies `include/fenestra_module.h`, `host/module_header.py` and `host/pack_module.py`. Integers are little-endian. The body checksum is SHA-256, not a signature. The SDK packer defaults to v2 for service modules and emits v3 when stack sizes are specified.

## Header (128-byte base, extensible to 144–256 bytes in v2–v4)

| Offset | Bytes | Field |
| ---: | ---: | --- |
| 0 | 8 | ASCII `FENESTRA` |
| 8 | 4 | Format version: 1, 2, 3 or 4 |
| 12 | 4 | Header length `header_bytes`: `128` in v1; `128` or `144..256` (8-byte aligned) in v2–v4 |
| 16 | 4 | ABI: currently 1 |
| 20 | 4 | ISA: currently 1 (AArch64) |
| 24 | 32 | Profile `module_identity` (`application_sha256` on Z9 and new v1.0 ports; see historical ZR C1.10 constant below) or `PORTABLE_MODULE_IDENTITY` (`SHA256("fenestra.portable-sdk/v1")`) for `--portable` EL0 SDK modules |
| 56 | 32 | SHA-256 of `[128, end of file)` (covering any extended header bytes `[128, header_bytes)`, descriptor tables, and payload; runtime TOCTOU pinning hashes `[0, end)` in a single pass via `fx_module_inspect_with_digest()`) |
| 88 | 4 | Total package bytes (format/parser ceiling: 64 MiB) |
| 92 | 4 | Total loaded-image bytes (format/parser ceiling: 64 MiB EL0, 128 MiB EL1 v4) |
| 96 | 4 | Entry offset within the loaded image, aligned to 4 bytes |
| 100 | 4 | Segment count: 1–64 (`FX_MODULE_SEGMENTS`) |
| 104 | 4 | Relocation count: 0–262,144 (`FX_MODULE_RELOCATIONS` / `FX_RESIDENT_RELOCATIONS`; packer decodes both `SHT_RELA` and `SHT_RELR` and promotes `PT_GNU_RELRO` segments) |
| 108 | 8 | Required capability bitmap (64-bit wire field; `1.x` assigns capability bits within `0..31` including `FX_SDK_ACCELERATOR` bit 23 and `FX_SDK_SUBSTITUTION` bit 24, and rejects unsupported bits — including `32..63` — via `required & ~caps`, so `fx_modules_discover()` honors the caller's 32-bit capability mask losslessly) |
| 116 | 4 | v2/v3/v4 entry ABI: 1 (copied EL0 services) or 2 (v4 native resident EL1 `fenestra_native_entry`); reserved zero in v1 |
| 120 | 4 | v3 native task stack bytes (32 KiB–8 MiB, 4 KiB-aligned); **must be zero in v1, v2, and v4** |
| 124 | 4 | v3 user stack bytes (4 KiB–8 MiB, 4 KiB-aligned); **must be zero in v1, v2, and v4** |
| 128 | 8 | *(Optional, when `header_bytes >= 144`)* Lossless 64-bit advisory `optional_capabilities` bitmap (preserved without truncation in `FxDiscoveredModule`; unknown bits are ignored by `1.x`) |
| 136 | 4 | *(Optional, when `header_bytes >= 144`)* `header_flags`: bits `0..15` mandatory (bit `1` = `FX_MODULE_HEADER_FLAG_INIT_ARRAY`, supported only for native resident `entry_abi == 2` and rejected for `entry_abi == 1`; unknown mandatory bits fail closed with `FX_CAPABILITY`); bits `16..31` advisory (bit `17` = `FX_MODULE_HEADER_FLAG_SCHEDULE`) |
| 140 | 4 | *(Optional, when `header_bytes >= 144`)* Reserved zero (`header_reserved`) |
| 144 | 8 | *(Optional, when `header_bytes >= 152` and `FX_MODULE_HEADER_FLAG_SCHEDULE`)* `period_ms` (`8..5000`, default `33`) and `budget_ms` (`10..2000`, default `100`) |
| 152 | 8 | *(Optional, when `header_bytes >= 160` and `FX_MODULE_HEADER_FLAG_INIT_ARRAY`)* `init_array_offset` and `init_array_count` (`<= 1024` constructors invoked by `fx_module_run_init_array()`; `entry_abi == 2` only) |
| 160..`header_bytes` | — | *(Optional)* Future extension metadata bytes (covered by body SHA-256) |

Legacy v1 service-entry inference uses capability bits for compatibility. New packers should explicitly emit v2, v3, or v4: bytes 116–127 are not all reserved in those formats. Target-pinned v2/v3/v4 packages (including standalone `.nor`-carrier packages built by `fenestra.py nor-module` with `FX_SDK_QUERY = 0x10000`) — as well as `--portable` packages paired with multi-target FNOR v2 `.nor` files — may include an `FX_READ | FX_SEG_NOR_DECL` `FND1` external `.nor` declaration segment to auto-activate card `.nor` overlays when the module binds.

Each target profile defines a fixed 32-byte `module_identity` constant in `host/platform_profiles.py`: `z9-c532` and new v1.0 ports use `application_sha256`, while `zr-c110` retains its historical pinned C1.10 constant (`43bf4f5f1278fa6b0a551ceb6fa4ee749dc74bbc8a5ef4fba19b30062184e546`) to preserve `.wlm` binary compatibility (no update-package file is ever needed or read). Pure EL0 SDK modules (`entry_abi = 1`, without `FX_SDK_NATIVE`) may use `PORTABLE_MODULE_IDENTITY` (`291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7`) so one `.wlm` runs across all supported cameras (when pairing `--portable` with `--nor`, the referenced `.nor` must be a multi-target FNOR v2 file). Read the identity from the matching profile rather than applying one convention to both targets.

## Segment table

The table starts at offset `header_bytes` (`128` for base headers). Each 24-byte entry has format `<6I`:

1. Offset in the loaded image.
2. Offset of data in the package.
3. File-backed data length.
4. Memory length, including any zero-initialized tail.
5. Permissions & segment flags: `R = 1`, `W = 2`, `X = 4`, optional `FX_SEG_NOR_DECL = 8` (explicitly tags an `FND1` external `.nor` declaration segment alongside `R`).
6. Alignment: a power of two from 1 through 4096.

Memory segments and file-backed ranges must not overlap. Segment data cannot overlap headers or descriptor tables. Every segment must be readable; W+X is prohibited. Segments with different permissions cannot share a native page. The entry must be in file-backed executable data, not BSS.

## Relocation table

The relocation table immediately follows the segment table. Each 16-byte entry has format `<IIQ`: destination image offset, relocation type and target image offset. Only type 1 is supported: a 64-bit pointer relative to the loaded image base (`R_AARCH64_RELATIVE`). Destinations must be **strictly ascending** (unique and sorted in increasing order across **all** format versions v1–v4, enforced identically by both `host/module_header.py` and `src/module.c`), aligned to 8 bytes and within writable segments. Targets must lie within readable image memory. External symbols are resolved through services rather than arbitrary symbol-name binding.

## Stacks, SIMD and capacity

Both v3 stack fields must satisfy their individual ranges and be aligned to 4096 bytes. Native stacks range from `32,768` bytes (32 KiB) to `8,388,608` bytes (8 MiB, `FX_MODULE_STACK_MAX`); user stacks range from `4,096` bytes (4 KiB) to `8,388,608` bytes (8 MiB). v1/v2 default to `65,536` bytes (64 KiB) each; v4 native resident modules must set both stack fields to `0`. Unsupported required capabilities cause rejection. `--simd` adds the SIMD capability requirement; clearing that bit does not make SIMD code compatible with a core that lacks context preservation.

Declared format/parser ceilings (`include/fenestra_module.h` and `host/module_header.py`) are up to `64` segments, `262,144` relocations, `64 MiB` (`67,108,864` B) packages, `64 MiB` EL0 loaded images (`FX_NATIVE_MODULE_IMAGE_LIMIT`), and `128 MiB` (`134,217,728` B) EL1 v4 resident images (`FX_RESIDENT_IMAGE_LIMIT`). Allocations use actual preflight sizes rather than reserving the ceiling; **these are parser maxima, not a guarantee that free camera RAM at runtime can host a maximum-size module alongside stock camera tasks.** Changing these limits requires coordinated loader, worker preflight, memory-budget, documentation and boundary-test changes.

## Implementing a packer or validator

Validate lengths and descriptor boundaries before hashing the body or allocating based on header values. Then check target identity, capabilities, segments and relocations. Reject truncated tables, integer overflow, overlapping segments, non-executable entries, unknown entry ABIs and nonzero reserved fields.

Use `host/module_header.py:validate_package` for host preflight and compare its behavior with the C loader. `module.json` records build provenance and preflight results; it is not read during camera-side discovery. Installing a module does not require recompiling Fenestra.
