# File and resource substitution

Modules can replace a Linux file or selected ranges of a camera SPI NOR resource in RAM while preserving the original stored bytes. Substitutions last for the current boot and must be enabled again after reboot. Load a replacement before its consumer opens the resource (in card-boot mode, the Card Loader's pre-`Create2nd` barrier automatically activates auto-enabled `.wlm`/`.nor` modules before Stage-4 consumers initialize; see [Card boot loader, Core, and Port ABI](card-payload.md)), or arrange a consumer-controlled reload.

## Unified transparent `SOLID` + `SNOR_USER` + Live DDR `.data` substitution (`.nor` / `camera.nor.redirect/v1`)

Card Ports expose `camera.nor.redirect/v1` (requiring `FX_SDK_BINDING | FX_SDK_NATIVE` for dynamic runtime sessions) and automatically activate external `.nor` files declared by any loaded `.wlm` inside `fx_platform_bind_module()`.

### External `.nor` files (`FNOR` v1 & v2 multi-target) and `.wlm` declarations (`FND1` v1)

Global transparent NOR substitution uses self-describing external `.nor` files on the memory card rather than embedding NOR payloads inside `.wlm` packages:

- **`.nor` file (`FNOR` v1 & v2, `include/fenestra_nor_file.h`)**:
  - Extensible `FxNorFileHeader` (`96..256 B`, 8-byte aligned; v1.0 emits `96 B`): magic `"FNOR"`, version `1` or `2`, `header_bytes`, split mandatory/advisory `flags` (bit `0` = `FX_NOR_FILE_FLAG_MULTI_TARGET` on v2; unknown mandatory bits `0..15` fail closed with `FX_CAPABILITY`, bits `16..31` advisory), `target_sha256[32]` (`application_sha256` on single-target, all-zero on multi-target v2), `payload_sha256[32]` covering `[96 .. file_bytes)` (including any extended header bytes `[96, header_bytes)`), exact `file_bytes`, and `entry_count` (`1..65536` spans, or `1..64` `FxNorTargetEntry` records on multi-target v2).
  - **Multi-target FNOR v2 (`FX_NOR_FILE_FLAG_MULTI_TARGET`)**: bundles up to 64 distinct camera/firmware targets in one `.nor` file via 64-byte `FxNorTargetEntry` descriptors (`target_sha256`, `manifest_offset`, `payload_offset`, `payload_bytes`, `entry_count`, `flags`). Runtime auto-activation selects the matching firmware target slice in a single streaming forward pass and verifies the full-file `payload_sha256` before committing; `host/module_manifest.py` accepts multi-target `.nor` files alongside `--portable` modules.
  - `entry_count` × 64-byte `FxNorManifestEntry` records sorted strictly ascending by `nor_offset` with non-overlapping spans, `payload_offset`, `bytes`, flags (`FX_NOR_ENTRY_HAS_ORIG_SHA = 1`, **mandatory** for `SOLID` and `LIVE_DATA` spans, optional for `SNOR_USER` data/weight overlays; `FX_NOR_ENTRY_LIVE_DATA = 2` for live DDR `.data` VA targets outside `[code_begin, code_end)`), and per-entry `original_sha256[32]`.
  - Contiguous replacement payload streamed directly into 64-byte-aligned `FxNorGlobalSpan` buffers in a single forward pass with zero double-buffering (256 MiB aggregate budget, `FX_NOR_REDIRECT_BUDGET`).
- **`.wlm` declaration (`FND1` v1)**:
  - Any target-pinned EL0 (`v2`/`v3`) or EL1 native resident (`v4`) `.wlm` declares external `.nor` files via a tiny `FX_READ` segment (`FxNorDeclHeader` + 1..128 `FxNorDeclEntry` relative paths under `FENESTRA/`, optional whole-file SHA-256 pin `FX_NOR_DECL_HAS_SHA256`, optional missing-file skip `FX_NOR_DECL_OPTIONAL`). Standalone `.nor`-carrier `.wlm` files built by `fenestra.py nor-module` automatically include `FX_SDK_QUERY` (`0x10000`).
  - On `fx_platform_bind_module()`, Core reads and hashes all declared `.nor` files, verifies every pinned original span against true unmodified NOR or live DDR (using `orig_bytes` snapshots when another module already patched a DDR span, per-page `orig_page` snapshots when another module already XIP-mapped a SPI NOR `SOLID` page, or `64 KiB`-chunked guarded `fx_native_nor_bulk_read` with per-4 KiB-page `AT S1E1R` validation for `SNOR_USER`), and commits all spans atomically (skipping peer-parked MMU transactions altogether when a batch only touches `SNOR_USER`). Overlapping byte spans fail atomically with `FX_BUSY`.
  - Clean stop (`fx_platform_stop(owner, 0)`) automatically restores only the stopping module's bytes while preserving other modules' live spans on shared 4 KiB pages or shared resources. On single-module fault isolation (`FX_RESOURCE_PANIC`), blocking NOR worker/MMU transactions are skipped and mapped pages remain safely retained until reboot without affecting other modules.
- **Host CLI**:
  - `python fenestra.py nor-diff --original <orig.bin> --patched <patched.bin> [--target zr-c110] [--base-offset 0x7e80000] [--no-orig-sha] --output patch.nor` (when diffing full `MAIN`/`EG` images, `nor-diff` auto-defaults `--base-offset` to `0x160000` and splits spans at the `SOLID`/`SNOR_USER` boundary automatically; pass `--no-orig-sha` only on multi-megabyte `SNOR_USER` weight/data overlays to skip original-NOR readback hashing while retaining whole-payload SHA-256 verification; `host/nor_file.py` also supports `pack_nor_multi_target()` and `FX_NOR_ENTRY_LIVE_DATA` for FNOR v2)
  - `python fenestra.py nor-inspect patch.nor`
  - `python fenestra.py nor-module --target zr-c110 --nor patch.nor --output patch.wlm`
  - `python fenestra.py module my_mod.c --target zr-c110 --id my_mod --native --nor patch.nor --output-dir build/my_mod`

### Unified `SOLID` + `SNOR_USER` + Live DDR `.data` overlay coverage

Every global publication (from automatic `.nor` declaration or dynamic `camera.nor.redirect/v1`) covers `[0x40200000, 0x48000000)` on ZR C1.10, Z9 C5.32, and Z6III C2.01 plus validated live DDR `.data` addresses (`FX_NOR_ENTRY_LIVE_DATA` / `FX_NOR_REDIRECT_LIVE_DATA`, disallowing spans that straddle `SOLID`/`SNOR_USER` and protecting kernel/Loader/Core/Port, coordinator ranges, MMU page tables, and displaced Port route byte spans):

1. **Byte-accurate DDR in-place patching & self-managed SPI NOR XIP (`SOLID` + Live DDR `.data`)**:
   - **DDR-backed `SOLID` `.text` (and live DDR `.data`)**: because EXPEED 7 copies `SOLID` `.text` into DDR at boot (`is_ddr_pa(pa)`), `fx_native_mmu_patch_ddr_in_place()` writes exact replacement bytes in place via a fast writable VA/PA path or temporary RW/XN scratch alias (with `dc cvac` + `dsb ish` + `dsb sy` + `ic ialluis; dsb ish; isb`), using **zero L3 splits and zero 4 KiB shadow pages**, rolling back all touched spans on failure, and checking `protected_ranges` at **exact byte-range granularity** so patches cleanly coexist on the same 4 KiB page as a displaced Port hook (as long as bytes do not overlap).
   - **True SPI NOR XIP**: when `SOLID` pages are mapped directly to SPI NOR physical addresses, Core duplicates touched 4 KiB pages into owned DDR RAM, pre-allocates L3 tables from Fenestra's self-managed `FxNativeL3Pool` (up to `4096` tables, allocated strictly **outside** spinlock/IRQ-off, never consuming Nikon's `allocated[20]` bitmap), splits 1 GiB / 2 MiB blocks via ARMv8 break-before-make (clearing Contiguous hint bit 52), and updates every active MMU root atomically inside one peer-parked NOR worker transaction. Zero MMU shadow pages or L3 tables are ever placed over `SNOR_USER`.
2. **All synchronous DMA copies (`copy_submit` across `[0x40200000, 0x48000000)`)**: routes `copy_submit` (`0x40eb4a30` ZR / `0x40cab09c` Z9; see `host/platform_profiles.py` for Z6III C2.01), queries an atomically published sorted flat `FxNorSpanTable` in `O(log N)` binary-search time under a seqlock revision fence + `active_copiers` retirement guard, runs a two-phase preflight verifying linear descriptors, `copy_xlate` physical contiguity, and physical DDR destination windows — cached 1 GiB `[0xa00000000, 0xa40000000)` and uncached 2 GiB `[0x840000000, 0x8c0000000)` — before issuing chunk 0, and splits intersecting linear `SOLID`/`SNOR_USER` reads into original NOR segments and PoC-cleaned DDR RAM chunks with automatic beat-width downgrade on unaligned sub-chunks. For non-linear descriptors (`d[14..17] != 0`) without hardware decryption/chaining (`d[9..12] == 0`), Core materializes a 64-byte cache-line-aligned temporary RAM buffer (`dc civac` before DMA read, overlays active spans, `dc cvac` before issuing a single final `copy_submit` with the original non-linear descriptor); hardware decryption/chained descriptors fail closed (`3`).
3. **Boot-cached & ROM-backed `SOLID` / `SNOR_USER` resource getters + early-boot latched CMOS pointers**: routes all **three** public resource getter tail branches (`getter1`, `getter2` cached branch, and `getter2` uncached ROM-pointer `site3` branch), stores active resource overrides in a **dynamically growable `FxNorResourceTable`** (removing the legacy 128-resource cap; `FX_NOR_MAX_LATCHED = 64`), materializes 64-byte-aligned PoC-cleaned RAM copies for any affected resource in `[0x40200000, 0x48000000)` (including `"SZIN"` CMOS SPI register archives `0x64` on ZR / `0x5f` on Z9 and companion sensor resources `0x5a`/`0x0c`/`0x62` on ZR and `0x55`/`0x0b`/`0x5d` on Z9; Z6III C2.01 values are defined in `host/platform_profiles.py`), and atomically updates their early-boot latched CMOS BSS pointers via CAS (`0xa057b0340` etc. on ZR; `0xa04c22980` etc. on Z9).
4. **Unmodified `camera.nor/v1` readback**: whether a span is patched in place in DDR or XIP-shadowed over SPI NOR, `fx_native_nor_read_words` transparently returns the true unmodified original bytes (`orig_bytes` / `orig_page[4096]`) instead of failing with `FX_STATE`.

### Dynamic `camera.nor.redirect/v1` session ABI

For runtime-computed `SOLID`, `SNOR_USER`, or live DDR `.data` patches, modules can open `camera.nor.redirect/v1` directly (`resource == FX_NOR_REDIRECT_CODE`, `FX_NOR_REDIRECT_SNOR_USER`, or `FX_NOR_REDIRECT_LIVE_DATA`; `caller == 0`). All operations use `q.arg[2]`; `q.arg[3]` is zero.

| Operation | Request payload | Effect |
| --- | --- | --- |
| QUERY (0) | empty | `FxNorRedirectInfo`: ABI, operations (`0x3fff` with batch + overlay info), maximum FEED, 256 MiB budget and used bytes |
| BEGIN (1) | `FxNorRedirectSpec` | Validate single-span `SOLID` / `SNOR_USER` / `LIVE_DATA` target bounds (`caller == 0`), reserve owned RAM |
| FEED (2) | `FxNorRedirectFeed` followed by data | Append at the exact next offset; hash the full prepared replacement |
| VERIFY (3) | empty | Hash unmodified NOR/DDR in bounded 64 KiB steps and clean prepared RAM to PoC; `FX_BUSY` retains progress |
| COMMIT (4) | empty | Execute atomic single-span in-place DDR / MMU XIP + DMA + resource-cache commit; overlap returns `FX_BUSY` |
| RESTORE (5) | empty | Restore original bytes/mappings for this session while preserving other modules' spans (retaining escaped RAM until reboot) |
| CANCEL (6) | empty | Free unpublished staging (single-span or batch); fails with `FX_CLOSE` if `UNCERTAIN` |
| STATUS (7) | empty | `FxNorRedirectStatus`: phase (including `FX_NOR_REDIRECT_UNCERTAIN` and `FX_NOR_REDIRECT_STAGING`), uploaded/verified bytes, first failure, hit count |
| DESCRIBE (8) | `FxNorRedirectIndex` containing resource ID | Current `FxNorRedirectDescription`: original cache pointer, chip offset, resource ID and length |
| CODE_INFO (9) | empty | `FxNorRedirectCodeInfo`: `code_begin`, `code_end`, `page_bytes` (`4096`), `flags` (`IN_PLACE_DDR | LIVE_DATA | BATCH`) |
| BEGIN_BATCH (10) | empty | Start an atomic multi-span batch session (`FX_NOR_REDIRECT_STAGING`) |
| ADD_SPAN (11) | `FxNorRedirectSpec` | Add a span (`CODE` / `SNOR_USER` / `LIVE_DATA`) to the current batch; follow with `FEED` + `VERIFY` before adding next span |
| COMMIT_BATCH (12) | empty | Atomically publish every verified span in the batch in one transaction, rolling back all spans on any failure |
| DESCRIBE_OVERLAY (13) | empty | `FxNorRedirectOverlayInfo`: `live_spans`, `ddr_spans`, `shadow_pages`, `resource_overrides`, `revision`, `used_bytes`, `budget_bytes` |

No specific neural-network loader or camera behavior has been physically qualified by host fixtures. See [NOR Port integration](nor-porting.md) for the complete 8-route Port architecture and verified firmware addresses.

## Linux files (`fenestra-file-overlay`)

The Linux helper publishes a RAM snapshot over an existing file using a read-only bind mount. Any process in that mount namespace that subsequently opens the same path sees the snapshot through ordinary Linux file APIs. Existing file descriptors and memory mappings retain their previous contents. A program that already parsed a configuration or loaded a network must reload it.

Build with an AArch64 Linux compiler:

```sh
python host/build_linux_overlay.py --cc aarch64-linux-gnu-gcc --output-dir build/linux-overlay
```

Run through the existing Linux execution service after activation, with the caller's normal mount privileges. Use a RAM directory already present on the camera. The example paths are illustrative.

```sh
fenestra-file-overlay /card/FENESTRA/OVERLAY/settings.conf /etc/settings.conf SHA256 /run
fenestra-file-overlay --unmount /etc/settings.conf
```

The arguments are source file, existing target file, source SHA-256 and RAM staging directory. An optional final decimal byte limit overrides the default 64 MiB. Pass `--unmount TARGET` to detach an active RAM replacement in the current mount namespace (`MNT_DETACH`). The helper verifies that staging uses tmpfs or ramfs, copies and hashes the source, closes the writable descriptor, makes its staging mount read-only (omitting `MS_NOEXEC` whenever the original file carries execute bits `original.st_mode & 0111u`, while keeping `MS_NOEXEC` on non-executable data files), then moves it onto the target. If replacement targets a path that is already overlaid, it verifies the new snapshot first, detaches the prior file mount, reopens the underlying regular file with `O_NOFOLLOW`, and moves the new snapshot onto `/proc/self/fd/<fd>` (preventing mount stacking without breaking an active overlay if verification fails). A missing source, bad digest, excess length or staging error leaves the currently visible target in place. Exit codes distinguish outcomes explicitly (`LINUX-01`): `0` = published and staging cleaned cleanly, `1` = failed before modifying target (prior state untouched), `2` = failed after detaching a prior overlay (target reverted to underlying file), `3` = new snapshot is active but post-publish staging cleanup failed. An empty replacement is allowed. It preserves the original file's ordinary ownership and permission bits (`original.st_mode & 0777u`, including execute bits for shared libraries and binaries). Staging files and directories are removed after publication. Kernel references keep the published snapshot alive.

The helper uses standard Linux 4.14 mount APIs and runs in its caller's namespace. The provider must choose the namespace that contains the intended consumers. A namespace created after publication inherits the replacement, while an existing independent namespace may not see it. File xattrs and security labels require a platform-specific policy where the kernel uses them. Linux 4.14 tmpfs can swap, so the helper rejects active swap when staging on tmpfs (treating a missing `/proc/swaps` on `CONFIG_SWAP=n` kernels as zero active swap devices). Enabling swap later would invalidate that RAM-only assumption.

Original and source files are opened read-only with `O_NOATIME`. All files created by the helper are on verified RAM storage. The helper uses the caller's existing privileges. Camera deployment and real recognition-model reload remain separate qualification work. Linux integration tests use a disposable mount namespace with a read-only lower directory.

Linux consumers of regular resource files can also apply multi-version `FNR1` range recipes at the original path. Pass the application SHA-256 and the recipe SHA-256 separately. Recipe coordinates are offsets in the target file. The helper composes a RAM copy of the file using only the selected fragments, then publishes it through the same read-only mount (preserving execute bits on executable targets and applying `MS_NOEXEC` to non-executable targets) used for whole-file replacement. Verification reads the private RAM snapshot through the shared callback backend with 4 KiB scratch storage. Both the recipe and the target file must fit the configured byte limit.

```sh
fenestra-file-overlay --ranges APPLICATION_SHA256 /card/patch.fnr /path/to/resource.bin RECIPE_SHA256 /run
```

The target must match the selected original region before applying the recipe. Live replacement is supported on already-overlaid targets as well: the helper validates the recipe file, digest, and target identity **before** detaching the prior mount (exiting `1` with the active overlay intact on any bad recipe), then detaches, recomposes against the underlying original regular file, and atomically mounts the new snapshot (exiting `2` if post-detach composition/mount fails). A missing identity, incorrect original region, or rejected recipe leaves the current target visible when not yet detached.

## Programmable range, NOR read, and RTOS snapshot libraries (`camera.nor/v1`, `FNR1`, `fx_overlay_*`)

In addition to the transparent `camera.nor.redirect/v1` `.nor` routes above, Core exports passive C libraries for modules that need read-only NOR inspection, multi-version `FNR1` range composition, or consumer-scoped RAM snapshots on custom module-hooked resources.

### Offline NOR layout inspection

Run `host/inspect_nor_layout.py --target <target> --firmware <path>` to validate the complete original fingerprint and decode the stock NOR partition table:

| Region | ZR C1.10 mapped window | Z9 C5.32 mapped window |
| --- | --- | --- |
| LOADER | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` |
| SOLID | `[0x40160000, 0x46400000)` | `[0x40160000, 0x45980000)` |
| SNOR_USER | `[0x46400000, 0x48000000)` | `[0x45980000, 0x48000000)` |

The 40-byte records begin at application file offset `0x53b3280` on ZR and `0x4db9d80` on Z9. Chip-relative offsets subtract the window origin.

### NOR read service (`camera.nor/v1`) and native API tables

All three Ports generate `camera.nor/v1` from their independently decoded layout records. Open the `DEVICE` binding through the normal module SDK. `q.arg[2] = FX_NOR_QUERY` returns `FxNorInfo`, including chip coordinates, the original application identity, and the maximum request size. `FX_NOR_READ` takes `FxNorRead { offset, bytes, reserved=0 }` in `q.data` and returns copied data in `reply.data`; advance by `reply.bytes`, as reads can be short. `q.arg[3]` must be zero. The service has no write/erase/command opcode. Reading polls the original NOR request mutex once (`FX_BUSY` on contention), checks each touched translation against physical NOR (returning true unmodified `orig_page` bytes for Fenestra-shadowed `SOLID` pages), and releases the mutex on every acquired path.

Native modules can also open two read-only `TABLE` bindings via `FX_BIND_DESCRIBE` (requiring `FX_SDK_BINDING | FX_SDK_NATIVE` for the API table; check `abi` and `bytes` before calling callbacks):

| Binding | Native type | Lifetime |
| --- | --- | --- |
| `camera.nor.window/v1` | `const FxNorWindow` (48 bytes) | Port, until reboot |
| `camera.nor.api/v1` | `const FxNorApi` (160 bytes) | Shared Core, until reboot |

```c
FxOverlayRangeIO original = {(void *)window, api->window_read};
```

For consumer-scoped multi-module views without global publication, verify each selected `FNR1` through the same original IO provider and pass their views to `fx_nor_view_init` (`FxNorView` / `fx_nor_view_read` / `fx_nor_view_apply`). `FxNorStore` manages lock-free publication of immutable `FxNorSnapshot` instances with caller-owned `FxNorReadLease` lifetimes, and `FxNorImage` materializes a contiguous RAM copy (`image_begin` / `image_step` / `image_borrow` / `image_finish`) for consumers that retain a buffer pointer.

### Multi-version `FNR1` & 64-bit `FNR2` range recipes

A module may ship one `FNR1` (32-bit, `< 4 GiB`) or `FNR2` (64-bit offsets/lengths, streaming SHA-256) recipe containing multiple compatible firmware versions. Each version supplies the exact original application SHA-256, a source region, multiple non-overlapping replacement segments, and replacement content (with optional `original_base`, e.g. `"0x160000"` when referencing a `MAIN`/`EG` slice in chip coordinates).

```json
{
  "schema": "fenestra.range-substitution/v1",
  "versions": [
    {
      "application_sha256": "<64 hexadecimal characters>",
      "original": "original-image.bin",
      "region": {"start": "0x1000", "end": "0x2000"},
      "segments": [
        {"start": "0x1100", "end": "0x1104", "file": "four-bytes.bin"},
        {"start": "0x1800", "end": "0x1808", "file": "eight-bytes.bin"}
      ]
    }
  ]
}
```

```sh
python fenestra.py range-substitution --manifest replacement.json --output module-data.fnr
```

`FNR1` uses little-endian 32-bit offsets/lengths; `FNR2` (auto-selected when any offset or length exceeds 32 bits, or explicitly requested via `format_version=2`) widens total bytes, region bytes, segment bounds, and replacement offsets to little-endian 64-bit (`FxOverlayRangeRegion64` / `fx_overlay_ranges_init64` / `fx_overlay_ranges_read64` / `fx_overlay_ranges_fragment64`). Version blocks appear in record order; parsers reject extra trailing data.

| Record | Fields (`FNR1` / `FNR2`) |
| --- | --- |
| Header (`16 B` / `24 B`) | Magic `FNR1`/`FNR2`, format `1`/`2`, total bytes (`u32`/`u64`), version count (`u32`, + `u32` reserved in `FNR2`) |
| Version (`120 B` / `136 B`) | Application SHA-256, original-region SHA-256, result SHA-256, region offset `u64`, region bytes (`u32`/`u64`), segment count `u32`, table offset (`u32`/`u64`), reserved zero `u32` |
| Segment (`16 B` / `24 B`) | Start relative to region (`u32`/`u64`), exclusive end (`u32`/`u64`), replacement-data offset (`u32`/`u64`), reserved zero (`u32` in `FNR1`) |

### Shared RTOS snapshot service (`fx_overlay_*`)

Core also provides the RAM snapshot store, card staging, and exact-name resolver (`fx_overlay_activate`, `fx_overlay_card_begin`, `fx_overlay_bulk_step`, `fx_overlay_file_open`, `fx_overlay_card_reset`) for custom module-hooked file or embedded-resource consumers:

1. A provider registers the canonical resource name, original bytes and digest, publisher owner, compatibility fingerprint, and size limit, supplying a RAM allocator and consumer-lease validation.
2. After Activate, `fx_overlay_activate` verifies the original in bounded worker steps.
3. `fx_overlay_card_begin` and `fx_overlay_bulk_step` stage and verify a card replacement, then publish the completed snapshot with an expected revision and real consumer lease.
4. A module-hooked consumer calls `fx_overlay_file_open` (`FX_EMPTY` resumes its original resolver; other errors propagate) and uses the returned handle for read, seek, size, and close.
5. Restoring a target affects future opens while old handles retain the prior snapshot. On shutdown, close admission and drain consumers before releasing resources; uncertain native references remain retained until reboot.
