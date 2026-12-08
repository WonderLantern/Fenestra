# `.wlm` module format

This specification accompanies `include/fenestra_module.h`, `host/module_header.py` and `host/pack_module.py`. Integers are little-endian. The body checksum is SHA-256, not a signature. The SDK packer defaults to v2 for service modules and emits v3 when stack sizes are specified.

## Fixed 128-byte header

| Offset | Bytes | Field |
| ---: | ---: | --- |
| 0 | 8 | ASCII `FENESTRA` |
| 8 | 4 | Format version: 1, 2, 3 or 4 |
| 12 | 4 | Header length: must be 128 |
| 16 | 4 | ABI: currently 1 |
| 20 | 4 | ISA: currently 1 (AArch64) |
| 24 | 32 | Target firmware SHA-256 (`module_identity`), or `PORTABLE_MODULE_IDENTITY` (`SHA256("fenestra.portable-sdk/v1")`) for `--portable` EL0 SDK modules |
| 56 | 32 | SHA-256 of `[128, end of file)` |
| 88 | 4 | Total package bytes |
| 92 | 4 | Total loaded-image bytes |
| 96 | 4 | Entry offset within the loaded image, aligned to 4 bytes |
| 100 | 4 | Segment count: 1–8 |
| 104 | 4 | Relocation count: 0–128 |
| 108 | 8 | Required capability bitmap (unknown/unassigned upper bits outside `FX_SDK_CAPS` are rejected) |
| 116 | 4 | v2/v3/v4 entry ABI: 1 (copied EL0 services) or 2 (v4 native resident EL1 `fenestra_native_entry`); reserved zero in v1 |
| 120 | 4 | v3/v4 native task stack bytes; reserved zero in v1/v2 |
| 124 | 4 | v3/v4 user stack bytes; reserved zero in v1/v2 |

Legacy v1 service-entry inference uses capability bits for compatibility. New packers should explicitly emit v2, v3, or v4: bytes 116–127 are not all reserved in those formats. Target-pinned v2/v3/v4 packages (including standalone `.nor`-carrier packages built by `fenestra.py nor-module` with `FX_SDK_QUERY = 0x10000`) may include an `FX_READ` `FND1` external `.nor` declaration segment to auto-activate card `.nor` overlays when the module binds.

Each target profile defines a fixed 32-byte `module_identity` constant in `host/platform_profiles.py`: `z9-c532` and new v1.0 ports use `application_sha256`, while `zr-c110` retains its historical pinned C1.10 constant (`43bf4f5f1278fa6b0a551ceb6fa4ee749dc74bbc8a5ef4fba19b30062184e546`) to preserve `.wlm` binary compatibility (no update-package file is ever needed or read). Pure EL0 SDK modules (`entry_abi = 1`, without `FX_SDK_NATIVE` or embedded target-offset `FND1` `.nor` segments) may use `PORTABLE_MODULE_IDENTITY` (`291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7`) so one `.wlm` runs across all supported cameras. Read the identity from the matching profile rather than applying one convention to both targets.

## Segment table

The table starts at offset 128. Each 24-byte entry has format `<6I`:

1. Offset in the loaded image.
2. Offset of data in the package.
3. File-backed data length.
4. Memory length, including any zero-initialized tail.
5. Permissions: R=1, W=2, X=4.
6. Alignment: a power of two from 1 through 4096.

Memory segments and file-backed ranges must not overlap. Segment data cannot overlap headers or descriptor tables. Every segment must be readable; W+X is prohibited. Segments with different permissions cannot share a native page. The entry must be in file-backed executable data, not BSS.

## Relocation table

The relocation table immediately follows the segment table. Each 16-byte entry has format `<IIQ`: destination image offset, relocation type and target image offset. Only type 1 is supported: a 64-bit pointer relative to the loaded image base. Destinations must be unique, aligned to 8 bytes and within writable segments. Targets must lie within readable image memory. External symbols are resolved through services rather than arbitrary symbol-name binding.

## Stacks, SIMD and capacity

Both v3 stack fields must satisfy their individual ranges and be aligned to 4096 bytes. Native stacks range from 32768 to 1048576 bytes; user stacks range from 4096 to 1048576 bytes. v1/v2 default to 65536 bytes each. Unsupported required capabilities cause rejection. `--simd` adds the SIMD capability requirement; clearing that bit does not make SIMD code compatible with a core that lacks context preservation.

The current native worker limits packages to 1048576 bytes and loaded images to 4194304 bytes. Changing these limits requires coordinated loader, worker preflight, memory-budget, documentation and boundary-test changes.

## Implementing a packer or validator

Validate lengths and descriptor boundaries before hashing the body or allocating based on header values. Then check target identity, capabilities, segments and relocations. Reject truncated tables, integer overflow, overlapping segments, non-executable entries, unknown entry ABIs and nonzero reserved fields.

Use `host/module_header.py:validate_package` for host preflight and compare its behavior with the C loader. `module.json` records build provenance and preflight results; it is not read during camera-side discovery. Installing a module does not require recompiling Fenestra.
