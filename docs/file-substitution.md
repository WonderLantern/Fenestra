# File and resource substitution

Modules can replace a file or selected ranges of a ROM resource while preserving the original stored bytes. Substitutions last for the current boot. Each replacement must be enabled again after reboot. Load a replacement before its consumer opens the resource, or arrange a consumer-controlled reload.

## Linux files

The Linux helper publishes a RAM snapshot over an existing file using a read-only bind mount. Any process in that mount namespace that subsequently opens the same path sees the snapshot through ordinary Linux file APIs. Existing file descriptors and memory mappings retain their previous contents. A program that already parsed a configuration or loaded a network must reload it.

Build with an AArch64 Linux compiler.

```sh
python host/build_linux_overlay.py --cc aarch64-linux-gnu-gcc --output-dir build/linux-overlay
```

Run through the existing Linux execution service after activation, with the caller's normal mount privileges. Use a RAM directory already present on the camera. The example paths are illustrative.

```sh
fenestra-file-overlay /card/FENESTRA/OVERLAY/settings.conf /etc/settings.conf SHA256 /run
fenestra-file-overlay --unmount /etc/settings.conf
```

The arguments are source file, existing target file, source SHA-256 and RAM staging directory. An optional final decimal byte limit overrides the default 64 MiB. Pass `--unmount TARGET` to detach an active RAM replacement in the current mount namespace (`MNT_DETACH`). The helper verifies that staging uses tmpfs or ramfs, copies and hashes the source, closes the writable descriptor, makes its staging mount read-only, then moves it onto the target. If whole-file replacement targets a path that is already overlaid, it verifies the new snapshot first, detaches the prior file mount, reopens the underlying regular file with `O_NOFOLLOW`, and moves the new snapshot onto `/proc/self/fd/<fd>` (preventing mount stacking without breaking an active overlay if verification fails). A missing source, bad digest, excess length or staging error leaves the currently visible target in place. An empty replacement is allowed. It preserves the original file's ordinary ownership and permission bits. Staging files and directories are removed after publication. Kernel references keep the published snapshot alive.

The helper uses standard Linux 4.14 mount APIs and runs in its caller's namespace. The provider must choose the namespace that contains the intended consumers. A namespace created after publication inherits the replacement, while an existing independent namespace may not see it. File xattrs and security labels require a platform-specific policy where the kernel uses them. Linux 4.14 tmpfs can swap, so the helper rejects active swap when staging on tmpfs (treating a missing `/proc/swaps` on `CONFIG_SWAP=n` kernels as zero active swap devices). Enabling swap later would invalidate that RAM-only assumption.

Original and source files are opened read-only with O_NOATIME. All files created by the helper are on verified RAM storage. The helper uses the caller's existing privileges. Camera deployment and real recognition-model reload remain separate qualification work. Linux integration tests use a disposable mount namespace with a read-only lower directory.

## NOR ranges and version selection

A module may ship one FNR1 recipe containing multiple compatible firmware versions. Each version supplies the exact original application SHA-256, a source region, multiple non-overlapping replacement segments and replacement content. A provider gives the runtime the original read-only region and current application identity. The runtime selects one exact identity, checks the region geometry and verifies the original and resulting view before exposing reads.

Coordinates are byte offsets in the provider's source address space. Start is inclusive and end is exclusive. The provider may represent a file, a partition or a NOR read window. Segments keep their original lengths. Different versions may describe different regions, segment locations and content. The packer rejects overlaps and duplicate identities. The runtime rejects overlaps and ambiguous matches for the current identity. An unsupported application identity returns FX_EMPTY so the caller can keep its original path.

Prepare a manifest beside the original reference and replacement fragments.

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

Add more version records for other supported images. An optional original_sha256 pins the declared original region before packaging. Build the recipe with the common entry point.

Each version may also specify original_base, the provider coordinate of byte
zero in its original reference file. It defaults to zero. For example, an
application component beginning at chip offset 0x160000 can use
`"original_base": "0x160000"` while its region and segments use chip offsets.
The packer seeks to `region.start - original_base` in that component. The
reference needs only the selected region. FNR1 retains the provider coordinates
and its existing wire format. Region and replacement choices belong to the
module, so a new range recipe uses the same Core and Port build.

```sh
python fenestra.py range-substitution --manifest replacement.json --output module-data.fnr
```

The packer stores hashes and replacement segments. The original image stays local. A module can bundle the recipe as data or load it from the card. The runtime borrows immutable provider-owned recipe bytes and an original read-only region. Call fx_overlay_ranges_init, then fx_overlay_ranges_verify in a worker, yielding on FX_BUSY. Verification processes at most 64 KiB per call. Once verified, fx_overlay_ranges_read composes reads from the original bytes and replacement spans. Random reads use a binary search over sorted segments. RAM usage scales with replacement data and descriptors.

For a source accessed through a driver, supply FxOverlayRangeIO to
fx_overlay_ranges_init_io, with the same source geometry and identity and a
null source.data. Its callback receives an absolute provider offset. The
Port owns the original read operation, access width, alignment, serialization
and source lifetime. Use fx_overlay_ranges_verify_io with worker-owned scratch
storage. Each call accepts at most the smaller of 64 KiB and scratch capacity.
Short reads advance by their accepted byte count. A busy or failed source
read leaves verification progress intact for retry. Scratch is borrowed only
for the call. Original source bytes and recipe bytes remain immutable until
all reads finish. The provider must prevent its destination from aliasing its
own backing storage.

After verification, fx_overlay_ranges_read accepts both source types.
Fully replaced spans come directly from the recipe. Gaps are read through
the provider. If a later source read fails, actual reports the accepted prefix,
including any preceding replacement bytes. A caller resumes at offset plus
actual. No-progress success and inconsistent callback byte counts return
FX_IO. Provider errors propagate to the caller.

Linux consumers of regular resource files can apply the same recipe at the
original path. Pass the application SHA-256 and the recipe SHA-256 separately.
Recipe coordinates are offsets in the target file. The helper composes a RAM
copy of the file using only the selected fragments, then publishes it through
the same read-only mount used for whole-file replacement. Verification reads
the private RAM snapshot through the shared callback backend with 4 KiB scratch
storage. Both the recipe and
the target file must fit the configured byte limit. The range mount serves
data and uses Linux's no-execute flag.

```sh
fenestra-file-overlay --ranges APPLICATION_SHA256 /card/patch.fnr /path/to/resource.bin RECIPE_SHA256 /run
```

The target must match the selected original region before applying the recipe.
If its current view is already overlaid, `--ranges` refuses to stack with `EBUSY`;
detach the existing overlay with `fenestra-file-overlay --unmount TARGET` first to expose the
original. A missing identity, incorrect original region, or rejected recipe
leaves the current target visible.

The passive `fx_overlay_ranges_*` and `camera.nor/v1` helpers below do not install consumer hooks or modify page tables by themselves; direct CPU loads/instruction fetches and DMA consumers require either consumer-side integration or the transparent `camera.nor.redirect/v1` Card Port routes documented in the section below. Retain both the recipe and original mapping until all users have finished.

The existing original applications contain the NOR layout records used for
offline coordinate inspection. Run host/inspect_nor_layout.py with --target
and --firmware to validate the complete original fingerprint and decode them.
The original ZR C1.10 and Z9 C5.32 tables independently describe these windows.

| Region | ZR C1.10 mapped window | Z9 C5.32 mapped window |
| --- | --- | --- |
| LOADER | [0x40000000, 0x40160000) | [0x40000000, 0x40160000) |
| SOLID | [0x40160000, 0x46400000) | [0x40160000, 0x45980000) |
| SNOR_USER | [0x46400000, 0x48000000) | [0x45980000, 0x48000000) |

The 40-byte records begin at application file offset 0x53b3280 on ZR and
0x4db9d80 on Z9. Their label pointers address RAM, and their mapped and
physical window addresses match in these static records. Chip-relative
offsets subtract the window origin. This verifies the original layout and
address conversion. Runtime alias publication, cached copies and accelerator
visibility still require the corresponding Port implementation. Runtime
source adapters get their geometry from their profile. No module fragment
location is encoded in the shared range reader.

### NOR read service and multi-module views

Both Ports generate `camera.nor/v1` from their independently decoded layout
records. The same Core implements the service. Open the DEVICE binding through
the normal module SDK. `q.arg[2] = FX_NOR_QUERY` returns `FxNorInfo`, including
chip coordinates, the original application identity and the maximum request
size. `FX_NOR_READ` takes `FxNorRead { offset, bytes, reserved=0 }` in `q.data`.
It returns copied data in `reply.data`; advance by `reply.bytes`, as reads can
be short. `q.arg[3]` must be zero. The service has no write/erase/command opcode.
Geometry discovery does not access the device. Reading checks each touched
translation against the expected physical NOR before performing aligned
32-bit loads. An unmapped or RAM-shadowed source returns `FX_STATE`.

`FxNorWindow` is the shared backend for that service and for native consumers.
Its Port-supplied `words` callback performs aligned reads; the common adapter
handles unaligned starts, partial words and source bounds without reading
beyond the declared window. It accepts at most 256 bytes per call. The native
backend polls the original NOR request mutex once, checks the translation,
reads the words, and releases the mutex on every acquired path. Contention
returns `FX_BUSY` with no copied reply; a failed unlock returns `FX_CLOSE`.
It never leaves that mutex held across SDK calls or spins waiting for a writer.
The shared guard also rejects a self-owned nonrecursive mutex or an invalid
native task context rather than treating it as an acquired lock.

The original request wrappers hold this mutex through worker completion,
including the mapping/controller restoration. Both model bindings are checked
independently by `host/inspect_nor_access.py` during Port generation. This
coordinates with the normal RTOS NOR worker. It does not establish exclusion
with early boot, panic logging, an independent updater or diagnostic code that
bypasses that worker. It issues no original update/write/erase request.

Native modules open two additional named TABLE bindings:

| Binding | Native type | Lifetime |
| --- | --- | --- |
| `camera.nor.window/v1` | `const FxNorWindow` (48 bytes) | Port, until reboot |
| `camera.nor.api/v1` | `const FxNorApi` (160 bytes) | Shared Core, until reboot |

`FX_BIND_DESCRIBE` supplies their addresses under the existing native binding
contract. The API table requires `FX_SDK_BINDING | FX_SDK_NATIVE`; check its
`abi` and `bytes` before calling the typed C callbacks. This is the native
AArch64 ABI, not a host wire format. Future compatible table versions append
fields. Modules share the Core implementation, rather than statically linking
their own copies. The original-source IO is constructed as follows:

```c
FxOverlayRangeIO original = {(void *)window, api->window_read};
```

The Port's descriptor is immutable. Copying it does not make the physical NOR
window writable. Static layout records are not a live mapping guarantee: the
original system can remap application pages to RAM. Such pages intentionally
fail the physical-source check. An adapter needing them must supply a stable,
verified original-source alias or a fingerprinted original backing; it must
not relabel current patched application RAM as the original NOR.

For several modules, verify each selected FNR1 through the same original IO
provider and pass their views to `fx_nor_view_init`. It fills caller-owned
`FxNorFragment` storage and reports the required descriptor count when capacity
is insufficient. There is no compiled module-count limit. Original verification
regions may overlap; only overlapping replacement segments conflict. Conflicts
fail publication instead of choosing an implicit winning module. Descriptors
are sorted by address with an O(n log n) heap sort.

The resulting `FxNorView` is immutable. `fx_nor_view_read` combines original
gaps with replacement data, including requests spanning several modules.
Provider failure returns the accepted prefix in `actual`, allowing a retry at
the next byte. `fx_nor_view_apply` instead updates just the replacement spans
in a RAM buffer already filled by an original reader. This supports a consumer
adapter that preserves the original reader's request/completion semantics.
Only the actual bytes returned by that reader belong in the apply call.
The destination must be owned RAM; the service does not convert an original
NOR pointer into writable memory.

Changing the enabled module set builds a new view with separate descriptor
storage. `FxNorStore` publishes those views for a specific resource consumer:

1. Initialize one store with the original provider and its geometry. Its
   initial revision is 1 and no replacement is selected.
2. A zero-initialized `FxNorSnapshot` borrows a verified `FxNorView`. Publish
   it using the expected store revision. A stale revision changes nothing;
   another store cannot simultaneously claim the same snapshot.
3. Open a caller-owned `FxNorReadLease` at the resource's original open/admission
   point. `FX_EMPTY` resumes the stock path; `FX_BUSY` means retry, not absence.
   All reads/applications through that lease use its original snapshot even
   if another module selection is published in the meantime.
4. Close only when the consumer finishes. A busy close retains the lease.
   Copying a lease does not create a reference and cannot close the real lease.
5. Publishing NULL restores stock resolution for future opens. Old consumers
   still retain their selected bytes. Collect an unpublished snapshot after its
   last lease closes, then release its view, recipes and backing owners.

Store operations use a short nonblocking publication lock. They never hold it
while reading NOR, allocating, hashing, or running a native consumer. Snapshot
and lease storage is supplied by the caller, without fixed module/reader slot
arrays. A module unload must wait for collection; closing its menu is not a
native consumer completion. The native hook and its code/context owners also
remain retained under the existing hook lifetime contract.

### Native consumers that retain a pointer

`FxNorImage` turns a pinned snapshot range into one contiguous RAM allocation
using the existing `FxOverlayMemory` allocator contract. The range comes from
the consumer, not a compiled resource list. `image_begin` opens a lease and
reserves RAM, then `image_step` copies at most the caller's budget or 64 KiB per
call. A source BUSY preserves the accepted prefix. No incomplete pointer is
exposed. `image_borrow` returns the finished address and length once; pass that
address through the consumer's original resource parameter, keeping the job
alive through all asynchronous users.

Cancellation cannot free a borrowed image. After real native completion,
`image_finish` releases its RAM and closes its snapshot lease. If the lease
close is busy after RAM release, retry finish without releasing RAM again.
An uncertain allocator release retains ownership and is not retried. Before
borrow, an ordinary preparation failure can be cancelled safely. Allocator
callbacks must supply RAM only and must not reenter the same image operation.

CPU publication does not provide accelerator coherency. A DMA consumer needs
its original cache-clean, address-translation, submission and completion
sequence before handing this RAM pointer to hardware. These helpers do not
alter an original XIP pointer, change page tables, or submit accelerator work.

### Unified transparent `SOLID` + `SNOR_USER` NOR substitution (`camera.nor.redirect/v1`)

Card Ports expose `camera.nor.redirect/v1` (requiring `FX_SDK_BINDING | FX_SDK_NATIVE` for dynamic runtime sessions) and automatically activate external `.nor` files declared by any loaded `.wlm` inside `fx_platform_bind_module()`.

#### External `.nor` files (`FNOR` v1) and `.wlm` declarations (`FND1` v1)

Global transparent NOR substitution uses self-describing external `.nor` files on the memory card rather than embedding NOR payloads inside `.wlm` packages:

- **`.nor` file (`FNOR` v1, `include/fenestra_nor_file.h`)**:
  - 96-byte `FxNorFileHeader`: magic `"FNOR"`, version `1`, `header_bytes = 96`, pinned `target_sha256[32]` (`application_sha256`), `payload_sha256[32]` covering `[96 .. file_bytes)`, exact `file_bytes`, and `entry_count` (1..4096).
  - `entry_count` × 64-byte `FxNorManifestEntry` records sorted strictly ascending by `nor_offset` with non-overlapping spans, `payload_offset`, `bytes`, and per-entry `original_sha256[32]` (`FX_NOR_ENTRY_HAS_ORIG_SHA`, **mandatory** for all `SOLID` spans; optional only for `SNOR_USER` data/weight overlays).
  - Contiguous replacement payload streamed directly into 64-byte-aligned `FxNorGlobalSpan` buffers in a single forward pass with zero double-buffering (256 MiB aggregate budget, `FX_NOR_REDIRECT_BUDGET`).
- **`.wlm` declaration (`FND1` v1)**:
  - Any target-pinned EL0 (`v2`/`v3`) or EL1 native resident (`v4`) `.wlm` declares external `.nor` files via a tiny `FX_READ` segment (`FxNorDeclHeader` + 1..32 `FxNorDeclEntry` relative paths under `FENESTRA/`, optional whole-file SHA-256 pin `FX_NOR_DECL_HAS_SHA256`, optional missing-file skip `FX_NOR_DECL_OPTIONAL`). Standalone `.nor`-carrier `.wlm` files built by `fenestra.py nor-module` automatically include `FX_SDK_QUERY` (`0x10000`).
  - On `fx_platform_bind_module()`, Core reads and hashes all declared `.nor` files, verifies every pinned original span against true unmodified NOR (requiring `FX_NOR_ENTRY_HAS_ORIG_SHA` on `SOLID`, using per-page `orig_page` snapshots when another module already XIP-mapped a `SOLID` page, or `64 KiB`-chunked guarded `fx_native_nor_bulk_read` with per-4 KiB-page `AT S1E1R` validation for `SNOR_USER`), and commits all spans atomically (skipping peer-parked MMU transactions altogether when a batch only touches `SNOR_USER`). Overlapping byte spans fail atomically with `FX_BUSY`.
  - Clean stop (`fx_platform_stop(owner, 0)`) automatically restores only the stopping module's bytes while preserving other modules' live spans on shared 4 KiB pages or shared resources. On single-module fault isolation (`FX_RESOURCE_PANIC`), blocking NOR worker/MMU transactions are skipped and mapped pages remain safely retained until reboot without affecting other modules.
- **Host CLI**:
  - `python fenestra.py nor-diff --original <orig.bin> --patched <patched.bin> [--target zr-c110] [--base-offset 0x7e80000] [--no-orig-sha] --output patch.nor` (when diffing full `MAIN`/`EG` images, `nor-diff` auto-defaults `--base-offset` to `0x160000` and splits spans at the `SOLID`/`SNOR_USER` boundary automatically; pass `--no-orig-sha` only on multi-megabyte `SNOR_USER` weight/data overlays to skip original-NOR readback hashing while retaining whole-payload SHA-256 verification)
  - `python fenestra.py nor-inspect patch.nor`
  - `python fenestra.py nor-module --target zr-c110 --nor patch.nor --output patch.wlm`
  - `python fenestra.py module my_mod.c --target zr-c110 --id my_mod --native --nor patch.nor --output-dir build/my_mod`

#### Unified `SOLID` + `SNOR_USER` overlay coverage

Every global publication (from automatic `.nor` declaration or dynamic `FX_NOR_REDIRECT_CODE`) covers `[0x40200000, 0x48000000)` on both ZR C1.10 and Z9 C5.32 (disallowing spans that straddle the `SOLID`/`SNOR_USER` boundary, and protecting kernel/Loader/Core/Port, coordinator ranges, and every 4 KiB page carrying a displaced Port route):

1. **CPU instruction fetch (XIP) & direct loads (`SOLID` only: `[0x40200000, 0x46400000)` ZR / `[0x40200000, 0x45980000)` Z9)**: duplicates touched 4 KiB `SOLID` pages into owned DDR RAM, composes all active disjoint byte spans on each clean `SOLID` 4 KiB page (multiple modules may patch disjoint bytes on the same clean 4 KiB page, while 4 KiB pages carrying displaced Port routes or coordinator code are protected), pre-checks MMU L3 page-table pool capacity before splitting 2 MiB blocks, and switches every active MMU root in one peer-parked NOR worker transaction under the unified IRQ+FIQ-masked MMU spinlock with break-before-make unmap TLBI + cross-core I-cache invalidation (`ic ialluis`). Zero MMU shadow pages or L3 tables are ever placed over `SNOR_USER`.
2. **All synchronous linear DMA copies (`copy_submit` across `[0x40200000, 0x48000000)`)**: routes `copy_submit` (`0x40eb4a30` ZR / `0x40cab09c` Z9), queries an atomically published sorted flat `FxNorSpanTable` in `O(log N)` binary-search time under a seqlock revision fence + `active_copiers` retirement guard, runs a two-phase preflight verifying linear descriptors, `copy_xlate` physical contiguity, and tightened 1 GiB physical DDR destination windows — cached `[0xa00000000, 0xa40000000)` and uncached `[0x880000000, 0x8c0000000)` — before issuing chunk 0, and splits intersecting `SOLID` and `SNOR_USER` reads into original NOR segments and PoC-cleaned DDR RAM chunks with automatic beat-width downgrade on unaligned sub-chunks. Non-linear descriptors intersecting an active overlay fail closed (`3`).
3. **Boot-cached & ROM-backed `SOLID` / `SNOR_USER` resource getters + early-boot latched CMOS pointers**: routes all **three** public resource getter tail branches (`getter1`, `getter2` cached branch, and `getter2` uncached ROM-pointer `site3` branch), materializes 64-byte-aligned PoC-cleaned RAM copies for any affected resource in `[0x40200000, 0x48000000)` (including `"SZIN"` CMOS SPI register archives `0x64` on ZR / `0x5f` on Z9 and companion sensor resources `0x5a`/`0x0c`/`0x62` on ZR and `0x55`/`0x0b`/`0x5d` on Z9), and atomically updates their early-boot latched CMOS BSS pointers via CAS (`0xa057b0340` etc. on ZR; `0xa04c22980` etc. on Z9).
4. **Unmodified `camera.nor/v1` readback**: when `AT S1E1R` shows a page is XIP-shadowed by Fenestra, `fx_native_nor_read_words` transparently returns the true unmodified bytes from that page's immutable `orig_page[4096]` snapshot instead of failing with `FX_STATE`.

#### Dynamic `camera.nor.redirect/v1` session ABI

For runtime-computed `SOLID` patches, modules can also open `camera.nor.redirect/v1` directly (`resource == FX_NOR_REDIRECT_CODE`, `caller == 0`). All operations use `q.arg[2]`; `q.arg[3]` is zero.

| Operation | Request payload | Effect |
| --- | --- | --- |
| QUERY (0) | empty | `FxNorRedirectInfo`: ABI, operations (`0x3ff` with XIP), maximum FEED, 256 MiB budget and used bytes |
| BEGIN (1) | `FxNorRedirectSpec` | Validate `SOLID` target bounds (`caller == 0`, `resource == FX_NOR_REDIRECT_CODE`), reserve owned RAM |
| FEED (2) | `FxNorRedirectFeed` followed by data | Append at the exact next offset; hash the full prepared replacement |
| VERIFY (3) | empty | Hash unmodified NOR in bounded 64 KiB steps and clean prepared RAM to PoC; `FX_BUSY` retains progress |
| COMMIT (4) | empty | Execute unified peer-parked MMU XIP + DMA + `SOLID` resource-cache commit; overlap returns `FX_BUSY` |
| RESTORE (5) | empty | Restore original bytes/mappings for this session while preserving other modules' spans (retaining escaped RAM until reboot) |
| CANCEL (6) | empty | Free unpublished staging; fails with `FX_CLOSE` if `UNCERTAIN` |
| STATUS (7) | empty | `FxNorRedirectStatus`: phase (including `FX_NOR_REDIRECT_UNCERTAIN`), uploaded/verified bytes, first failure, hit count |
| DESCRIBE (8) | `FxNorRedirectIndex` containing resource ID | Current `FxNorRedirectDescription`: original cache pointer, chip offset, resource ID and length |
| CODE_INFO (9) | empty | `FxNorRedirectCodeInfo`: `code_begin`, `code_end`, `page_bytes` (`4096`), `flags` |

No specific neural-network loader or camera behavior has been physically qualified by host fixtures. See [NOR Port integration](nor-porting.md).

## Shared RTOS snapshot service

The shared Core includes the RAM snapshot store, card staging, exact-name resolver and range reader. This also supports embedded resources without a filesystem path.

1. A provider registers the canonical resource name, original bytes and digest, publisher owner, compatibility fingerprint and size limit. It supplies a RAM allocator and consumer-lease validation.
2. After Activate, fx_overlay_activate verifies the original in bounded worker steps.
3. fx_overlay_card_begin and fx_overlay_bulk_step stage and verify a card replacement. Publish the completed snapshot using the expected revision and a real consumer lease.
4. A hooked consumer calls fx_overlay_file_open. FX_EMPTY resumes its original resolver. Other errors propagate. It uses the returned handle for read, seek, size and close.
5. Restoring a target affects future opens. Old handles retain the prior snapshot. Use fx_overlay_card_reset to reuse a completed loading job after publication, cancellation or rejection. It refuses to abandon an unpublished staged snapshot or an uncertain file close.
6. On module shutdown, close admission and drain consumers before releasing resources. Uncertain native references remain retained until reboot.

ZR and Z9 still need qualified hooks at their original resource/model loading entry points. Linking these services alone does not redirect those consumers. The reserved SDK substitution bit is separate from SIMD and outside the default module capability mask. Module owner and target bindings determine access. A wrapper provider can expose the shared native API using the existing named-binding mechanism.

## FNR1 transport

All integers are little-endian. The total recipe size fits uint32. Version records follow the header. For each version, its segment table is followed immediately by its replacement bytes. Version blocks appear in record order. Parsers reject extra trailing data.

| Record | Fields |
| --- | --- |
| Header, 16 bytes | Magic FNR1, format 1, total bytes, version count |
| Version, 120 bytes | Application SHA-256, original-region SHA-256, result SHA-256, region offset u64, region bytes u32, segment count u32, table offset u32, reserved zero u32 |
| Segment, 16 bytes | Start relative to region u32, exclusive end u32, replacement-data offset u32, reserved zero u32 |

Hashes detect data and compatibility mismatches. Retain the immutable source data for the lifetime of a range view. Multiple independent resource publications require consumer quiescence or a provider-owned transaction when the consumer needs a consistent bundle.

## Card Loader early-boot card-mount barrier and startup journal

Without modifying Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`), the `MAIN` Card Loader (`src/card_boot_entry.c` at `0x401fd000..0x401ff000`, `<= 8 KiB`, `loader_abi = 2`) remaps any SPI NOR XIP (`PA == VA`) arena/control pages to DDR (`fx_card_boot_ensure_ddr`), lets all card-mount prerequisite phases (`FastBoot`, `1stBoot`, and the `Sysc` asynchronous mailbox worker's `PowerOnBoot`, `StartUpCardMountUnMount`, `CardFirstMountReqested`, `CardInsert`, `CardMountComplete`, and `CardMountError` events) run unimpeded, and **blocks all non-card-mount-dependent boot stages** (`Create2nd`, `Initialize2nd`, `AllAppReadySyncHook`, `AppFirstStartCompleteSyncHook`, and `AppFirstStartComplete`) **before** forwarding to Nikon's original `system_dispatch` (`0x40f760e4` ZR / `0x40d65a98` Z9); on timeout or mount failure it atomically sets `FX_BOOT_GATE_ABORT` to fence any late worker or Port install:

- **Empty card slots / mount error (`FX_CARD_MOUNT_FAILED`)**: `drive_status` across configured `FX_BOOT_DRIVES` (`"A:"`, `"B:"`) reports `0x88000105` immediately on `StartUpCardMountUnMount`, bypassing the barrier in `0–5 ms`.
- **Inserted card with `FENESTRA/B_<TAG6>.BIN` + `FENESTRA/PORTS/P_<TAG6>.BIN`**: `Create2nd` waits until a card mounts on `"A:"` or `"B:"`, `B_<TAG6>.BIN` and `PORTS/P_<TAG6>.BIN` are verified and installed, the winning drive letter is recorded at `FX_BOOT_CONTROL_ADDRESS + 16` (`0x401ff010`), early zero-`.bss` `State *` is published in `FX_BOOT_CONTROL_ADDRESS + 8` (`0x401ff008`), strict-`8.3` per-firmware `B_<TAG6>.FLG` and `S_<TAG6>.0`/`S_<TAG6>.1` are inspected, and all auto-activated EL1/EL0 `.wlm` (including `--portable` cross-camera EL0 SDK modules, while cleanly skipping foreign-target `.wlm` files) and external `.nor` (`SOLID` + `SNOR_USER` + CMOS `.bss` latched slots + `copy_submit`) modules finish activating — **before `Create2nd` and all downstream Stage-4 subsystems (CMOS cold-init, CEVA weight DMA, video/menu tasks) execute**.
- **Decoupled late GUI Setup-menu binding**: early module activation at `Create2nd` touches zero uninitialized Stage-4 GUI structures (`GUI_LOCK`, `stock_page`, `font_map`); Port binds the `Fenestra` and `WonderLantern` Setup Menu pages lazily once `stock_page` and `font_map` become ready (`AllAppReadySyncHook` / `AppFirstStartComplete`).
- **Per-module fault isolation & `B_<TAG6>.FLG` semantics**: there is no global Fenestra Panic takeover; a faulting `.wlm` isolates and retains only its own uncertain resources without affecting other modules or USB/PTP. A leftover `B_<TAG6>.FLG` from an unclean power loss **only** suppresses `Auto activate` on the next boot (leaving Fenestra `Ready` for manual `Activate`), and re-enabling `Auto activate` (`On`) automatically deletes any stale `B_<TAG6>.FLG` and clears the abnormal state.
