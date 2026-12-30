# File and resource substitution

Modules can replace a Linux file or selected ranges of a camera SPI NOR resource in RAM while preserving the original stored bytes. Substitutions last for the current boot and must be enabled again after reboot. Load a replacement before its consumer opens the resource (in card-boot mode, the Card Loader's pre-`Create2nd` barrier activates auto-enabled `.wlm`/`.nor` modules before Stage-4 consumers initialize; see [Card boot loader, Core, and Port ABI](card-payload.md)), or arrange a consumer-controlled reload.

## Unified transparent `SOLID` + `SNOR_USER` + Live DDR `.data` substitution (`.nor` / `camera.nor.redirect/v1`)

All five Card Ports (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) expose `camera.nor.redirect/v1` (requiring `FX_SDK_BINDING | FX_SDK_NATIVE` for dynamic runtime sessions) and automatically activate external `.nor` files declared by any loaded `.wlm` inside `fx_platform_bind_module()`.

### External `.nor` files (`FNOR` v1 & v2 multi-target) and `.wlm` declarations (`FND1` v1)

Global transparent NOR substitution uses self-describing external `.nor` files on the memory card rather than embedding NOR payloads inside `.wlm` packages:

- **`.nor` file (`FNOR` v1 & v2, `include/fenestra_nor_file.h`)**:
  - Extensible `FxNorFileHeader` (`96..256 B`, 8-byte aligned; v1.0 emits `96 B`): magic `"FNOR"`, version `1` or `2`, `header_bytes`, split mandatory/advisory `flags` (bit `0` = `FX_NOR_FILE_FLAG_MULTI_TARGET` on v2; unknown mandatory bits `0..15` fail closed with `FX_CAPABILITY`, bits `16..31` advisory), `target_sha256[32]` (`application_sha256` on single-target, all-zero on multi-target v2), `payload_sha256[32]` covering `[96 .. file_bytes)` (including any extended header bytes `[96, header_bytes)`), exact `file_bytes`, and `entry_count` (`1..65536` spans, or `1..64` `FxNorTargetEntry` records on multi-target v2).
  - **Multi-target FNOR v2 (`FX_NOR_FILE_FLAG_MULTI_TARGET`)**: bundles up to 64 distinct camera/firmware targets in one `.nor` file via 64-byte `FxNorTargetEntry` descriptors (`target_sha256`, `manifest_offset`, `payload_offset`, `payload_bytes`, `entry_count`, `flags`). Runtime auto-activation selects the matching firmware target slice in a single streaming forward pass and verifies the full-file `payload_sha256` before committing; `host/module_manifest.py` accepts multi-target `.nor` files alongside `--portable` modules.
  - `entry_count` × 64-byte `FxNorManifestEntry` records sorted strictly ascending by `nor_offset` with non-overlapping spans, `payload_offset`, `bytes`, flags (`FX_NOR_ENTRY_HAS_ORIG_SHA = 1`, **mandatory** for `SOLID` and `LIVE_DATA` spans, optional for `SNOR_USER` data/weight overlays; `FX_NOR_ENTRY_LIVE_DATA = 2` for live DDR `.data` VA targets outside `[code_begin, code_end)`), and per-entry `original_sha256[32]`.
  - Contiguous replacement payload streamed directly into 64-byte-aligned `FxNorGlobalSpan` buffers in a single forward pass with zero double-buffering (`256 MiB` aggregate budget, `FX_NOR_REDIRECT_BUDGET`).
- **`.wlm` declaration (`FND1` v1)**:
  - Any target-pinned EL0 (`v2`/`v3`) or EL1 native resident (`v4`) `.wlm` (and any `--portable` EL0 `.wlm` with multi-target FNOR v2) declares external `.nor` files via a tiny `FX_READ` segment (`FxNorDeclHeader` `16 B` + `1..128` `FxNorDeclEntry` `168 B` relative paths under `FENESTRA/`, optional whole-file SHA-256 pin `FX_NOR_DECL_HAS_SHA256`, optional missing-file skip `FX_NOR_DECL_OPTIONAL`). Standalone `.nor`-carrier `.wlm` files built by `fenestra.py nor-module` automatically include `FX_SDK_QUERY` (`0x10000`) and optionally accept `--lifecycle-tier {resident,oneshot,on-demand,dormant}` (for example `--lifecycle-tier oneshot` so pure-NOR modules reclaim EL0 RAM via the worker pool immediately after `FX_LIFE_FINISH` while keeping the global NOR overlay live).
  - On `fx_platform_bind_module()`, Core reads and hashes all declared `.nor` files, verifies every pinned original span against true unmodified NOR or live DDR, and commits all spans atomically (skipping peer-parked MMU transactions altogether when a batch only touches `SNOR_USER`). Overlapping byte spans fail atomically with `FX_BUSY`.
  - Clean stop (`fx_platform_stop(owner, 0)`) automatically restores only the stopping module's bytes while preserving other modules' live spans on shared 4 KiB pages or shared resources. On single-module fault isolation (`FX_RESOURCE_PANIC`), blocking NOR worker/MMU transactions are skipped and mapped pages remain safely retained until reboot without affecting other modules.
- **Host CLI**:
  - `python fenestra.py nor-diff --original <orig.bin> --patched <patched.bin> [--target zr-c200] [--base-offset 0x7e80000] [--no-orig-sha] --output patch.nor` (`nor-diff` auto-defaults `--base-offset` to `0x160000` for stock `MAIN`/`EG` images and splits spans automatically at the `SOLID`/`SNOR_USER` boundary; `host/nor_file.py` also supports `pack_nor_multi_target()` and `FX_NOR_ENTRY_LIVE_DATA` for FNOR v2)
  - `python fenestra.py nor-inspect patch.nor`
  - `python fenestra.py nor-module --target zr-c200 --nor patch.nor [--lifecycle-tier oneshot] --output patch.wlm`
  - `python fenestra.py module my_mod.c --target zr-c200 --id my_mod --native --nor patch.nor --output-dir build/my_mod` *(or `python host/build_sdk_module.py ...`)*

### Unified `SOLID` + `SNOR_USER` + Live DDR `.data` overlay coverage (all 5 targets)

Every global publication (automatic `.nor` declaration or dynamic `camera.nor.redirect/v1`) covers `[0x40200000, 0x48000000)` across all five supported targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) plus validated live DDR `.data` addresses (`FX_NOR_ENTRY_LIVE_DATA` / `FX_NOR_REDIRECT_LIVE_DATA`, disallowing spans straddling `SOLID`/`SNOR_USER` and protecting kernel/Loader/Core/Port, peer-parking helper ranges, MMU page tables, and displaced Port route byte spans):

1. **Byte-accurate DDR in-place patching & self-managed SPI NOR XIP (`SOLID` + Live DDR `.data`)**:
   - **DDR-backed `SOLID` `.text` (and live DDR `.data`)**: `fx_native_mmu_patch_ddr_in_place()` writes exact replacement bytes in place via a fast writable VA/PA path or temporary RW/XN scratch alias (`dc cvac` + `dsb ish` + `dsb sy` + `ic ialluis; dsb ish; isb`), using **zero L3 splits and zero 4 KiB shadow pages**, rolling back all touched spans on failure, and checking `protected_ranges` at **exact byte granularity**.
   - **True SPI NOR XIP**: duplicates touched 4 KiB pages into owned DDR RAM, draws pre-allocated L3 tables from Core's `FxNativeL3Pool` (`<= 4096` tables, allocated strictly outside spinlocks, never touching Nikon's `allocated[20]` bitmap), splits 1 GiB / 2 MiB blocks via ARMv8 Break-Before-Make (clearing Contiguous hint bit 52), and updates every active MMU root atomically. Zero MMU shadow pages are ever placed over `SNOR_USER`.
2. **All synchronous DMA copies (`copy_submit` across `[0x40200000, 0x48000000)`)**: routes `copy_submit` (`0x40eb4a30` `zr-c110`, `0x40eb4978` `zr-c200`, `0x40cab09c` `z9-c532`/`z9-c533`, `0x40caaf20` `z63-c201` — declared in `targets/<target>.json`), queries an atomically published sorted `FxNorSpanTable` in `O(log N)` under a seqlock fence + Dekker `seq_cst` `active_copiers` retirement guard, verifies linear descriptors, `copy_xlate` physical contiguity, and physical DDR destination windows (`[0xa00000000, 0xa40000000)` cached / `[0x840000000, 0x8c0000000)` uncached), and splits intersecting reads into original NOR segments and PoC-cleaned DDR RAM chunks with automatic beat-width downgrade. Non-linear descriptors (`d[14..17] != 0`) without hardware decryption/chaining (`d[9..12] == 0`) materialize a 64-byte-aligned temporary RAM buffer (`dc civac` before DMA read, overlay, `dc cvac` before final `copy_submit`); encrypted/chained descriptors fail closed (`3`).
3. **Boot-cached & ROM-backed resource getters + early-boot latched CMOS pointers**: routes all **three** public resource getter tail branches (`getter1`, `getter2` cached branch, and `getter2` ROM-pointer `site3` branch), stores overrides in a dynamically growable `FxNorResourceTable` (`FX_NOR_MAX_LATCHED = 64`), materializes 64-byte-aligned PoC-cleaned RAM copies across `[0x40200000, 0x48000000)` (including `"SZIN"` CMOS SPI register archives `0x64` at `0xa057b0340` `zr-c110` / `0x64` at `0xa058db040` `zr-c200` / `0x5f` at `0xa04c22980` `z9-c532` & `z9-c533` / `0x63` at `0xa04ce57f0` `z63-c201`, all defined in `targets/<target>.json`), and atomically updates latched CMOS BSS pointers via CAS.
4. **Unmodified `camera.nor/v1` readback**: transparently recovers true unmodified original bytes (`orig_bytes` / `orig_page[4096]`) across both DDR in-place spans and SPI NOR shadow pages.

### Dynamic `camera.nor.redirect/v1` session ABI

For runtime-computed `SOLID`, `SNOR_USER`, or live DDR `.data` patches, modules open `camera.nor.redirect/v1` directly (`resource == FX_NOR_REDIRECT_CODE`, `FX_NOR_REDIRECT_SNOR_USER`, or `FX_NOR_REDIRECT_LIVE_DATA`; `caller == 0`). All operations use `q.arg[2]`; `q.arg[3]` is zero.

| Operation | Request payload | Effect |
| --- | --- | --- |
| `QUERY` (0) | empty | `FxNorRedirectInfo`: ABI, operations (`0x3fff` with batch + overlay info), maximum `FEED`, `256 MiB` budget and used bytes |
| `BEGIN` (1) | `FxNorRedirectSpec` | Validate single-span `SOLID` / `SNOR_USER` / `LIVE_DATA` target bounds (`caller == 0`), reserve owned RAM |
| `FEED` (2) | `FxNorRedirectFeed` followed by data | Append at exact next offset; hash full prepared replacement |
| `VERIFY` (3) | empty | Hash unmodified NOR/DDR in bounded 64 KiB steps and clean prepared RAM to PoC; `FX_BUSY` retains progress |
| `COMMIT` (4) | empty | Execute atomic single-span in-place DDR / MMU XIP + DMA + resource-cache commit; overlap returns `FX_BUSY` |
| `RESTORE` (5) | empty | Restore original bytes/mappings for this session while preserving other modules' spans (retaining escaped RAM until reboot) |
| `CANCEL` (6) | empty | Free unpublished staging (single-span or batch); fails with `FX_CLOSE` if `UNCERTAIN` |
| `STATUS` (7) | empty | `FxNorRedirectStatus`: phase (including `UNCERTAIN` and `STAGING`), uploaded/verified bytes, first failure, hit count |
| `DESCRIBE` (8) | `FxNorRedirectIndex` (resource ID) | `FxNorRedirectDescription`: original cache pointer, chip offset, resource ID, length |
| `CODE_INFO` (9) | empty | `FxNorRedirectCodeInfo`: `code_begin`, `code_end`, `page_bytes` (`4096`), `flags` (`IN_PLACE_DDR \| LIVE_DATA \| BATCH`) |
| `BEGIN_BATCH` (10) | empty | Start an atomic multi-span batch session (`FX_NOR_REDIRECT_STAGING`) |
| `ADD_SPAN` (11) | `FxNorRedirectSpec` | Add a span (`CODE` / `SNOR_USER` / `LIVE_DATA`) to the batch; follow with `FEED` + `VERIFY` |
| `COMMIT_BATCH` (12) | empty | Atomically publish every verified span in one transaction, rolling back all spans on any failure |
| `DESCRIBE_OVERLAY` (13) | empty | `FxNorRedirectOverlayInfo`: `live_spans`, `ddr_spans`, `shadow_pages`, `resource_overrides`, `revision`, `used_bytes`, `budget_bytes` |

No specific neural-network loader or camera behavior has been physically qualified (`physical_qualified: false`). See [NOR Port integration](nor-porting.md) for the complete 8-route Port architecture and verified 5-target addresses.

## Linux files (`fenestra-file-overlay`)

The Linux helper publishes a RAM snapshot over an existing file using a read-only bind mount. Any process in that mount namespace subsequently opening the path sees the snapshot through ordinary Linux file APIs; existing descriptors and mappings keep their prior contents until reloaded.

```sh
python host/build_linux_overlay.py --cc aarch64-linux-gnu-gcc --output-dir build/linux-overlay
fenestra-file-overlay /card/FENESTRA/OVERLAY/settings.conf /etc/settings.conf SHA256 /run
fenestra-file-overlay --ranges APPLICATION_SHA256 /card/patch.fnr /path/to/resource.bin RECIPE_SHA256 /run
fenestra-file-overlay --unmount /etc/settings.conf
```

`host/build_linux_overlay.py` accepts `--cc`, `--output-dir`, `--overwrite`, and `--timeout`.

The helper verifies tmpfs/ramfs staging (rejecting active swap; treating missing `/proc/swaps` on `CONFIG_SWAP=n` kernels as zero swap), copies and hashes the source with `O_NOATIME` (`EPERM` fallback), omits `MS_NOEXEC` whenever the original file carries execute bits (`st_mode & 0111u`) while keeping `MS_NOEXEC` on data files, preserves ownership and mode (`0777u`), supports live hot-replacement of already-overlaid targets (validating the new source or `FNR1`/`FNR2` recipe *before* detaching the prior mount and mounting onto `/proc/self/fd/<fd>` opened with `O_NOFOLLOW`), and reports distinct exit codes: `0` = published & cleaned, `1` = failed before modifying target, `2` = failed after detaching prior overlay (target reverted), `3` = published but staging cleanup failed.

## Programmable range, NOR read, and RTOS snapshot libraries (`camera.nor/v1`, `FNR1`/`FNR2`, `fx_overlay_*`)

### Offline NOR layout inspection (all 5 targets)

Run `host/inspect_nor_layout.py --target <target> --firmware <path>` to verify the firmware fingerprint and decode the stock NOR partition table:

| Region | `zr-c110` & `zr-c200` | `z9-c532` & `z9-c533` | `z63-c201` |
| --- | --- | --- | --- |
| `LOADER` | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` |
| `SOLID` | `[0x40160000, 0x46400000)` | `[0x40160000, 0x45980000)` | `[0x40160000, 0x45980000)` |
| `SNOR_USER` | `[0x46400000, 0x48000000)` | `[0x45980000, 0x48000000)` | `[0x45980000, 0x48000000)` |
| `nor_layout_offset` (`MAIN`/`EG`) | `0x53b3280` (`zr-c110`) / `0x5491ce0` (`zr-c200`) | `0x4db9d80` | `0x5464268` |

### NOR read service (`camera.nor/v1`) and native API tables

All five Card Ports generate `camera.nor/v1` from their independently decoded layout records. Open the `DEVICE` binding via the module SDK (`FX_NOR_QUERY` returns `FxNorInfo`; `FX_NOR_READ` reads with short-read advancement; zero write/erase/command opcodes). Native modules may also open two read-only `TABLE` bindings via `FX_BIND_DESCRIBE`:

| Binding | Native type | Lifetime |
| --- | --- | --- |
| `camera.nor.window/v1` | `const FxNorWindow` (`48 B`) | Port, until reboot |
| `camera.nor.api/v1` | `const FxNorApi` (`160 B`) | Shared Core, until reboot |

```c
FxOverlayRangeIO original = {(void *)window, api->window_read};
```

`FxNorView`, `FxNorStore` (`FxNorSnapshot` / `FxNorReadLease`), and `FxNorImage` support lock-free consumer-scoped snapshots without global publication.

### Multi-version `FNR1` (32-bit) & `FNR2` (64-bit) range recipes

One `FNR1` (`< 4 GiB`) or `FNR2` (64-bit offsets/lengths, streaming SHA-256, `>= 5 GiB` tested) recipe can target multiple firmware revisions:

```sh
python fenestra.py range-substitution --manifest replacement.json --output module-data.fnr
```

| Record | Fields (`FNR1` / `FNR2`) |
| --- | --- |
| Header (`16 B` / `24 B`) | Magic `FNR1`/`FNR2`, format `1`/`2`, total bytes (`u32`/`u64`), version count (`u32`, + `u32` reserved in `FNR2`) |
| Version (`120 B` / `136 B`) | Application SHA-256, original-region SHA-256, result SHA-256, region offset `u64`, region bytes (`u32`/`u64`), segment count `u32`, table offset (`u32`/`u64`), reserved zero `u32` |
| Segment (`16 B` / `24 B`) | Start relative to region (`u32`/`u64`), exclusive end (`u32`/`u64`), replacement-data offset (`u32`/`u64`), reserved zero (`u32` in `FNR1`) |

### Shared RTOS snapshot service (`fx_overlay_*`)

Core also provides `fx_overlay_activate`, `fx_overlay_card_begin`, `fx_overlay_bulk_step`, `fx_overlay_file_open`, and `fx_overlay_card_reset` for custom module-hooked resource consumers, verifying originals in bounded steps and retaining live handles across restores until consumers drain.
