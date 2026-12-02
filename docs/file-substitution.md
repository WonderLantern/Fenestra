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
```

The arguments are source file, existing target file, source SHA-256 and RAM staging directory. An optional final decimal byte limit overrides the default 64 MiB. The helper verifies that staging uses tmpfs or ramfs, copies and hashes the source, closes the writable descriptor, makes its staging mount read-only, then moves it onto the target. A missing source, bad digest, excess length or staging error leaves the currently visible target in place. An empty replacement is allowed. It preserves the original file's ordinary ownership and permission bits. Staging files and directories are removed after publication. Kernel references keep the published snapshot alive.

The helper uses standard Linux 4.14 mount APIs and runs in its caller's namespace. The provider must choose the namespace that contains the intended consumers. A namespace created after publication inherits the replacement, while an existing independent namespace may not see it. File xattrs and security labels require a platform-specific policy where the kernel uses them. Linux 4.14 tmpfs can swap, so the helper rejects active swap when staging on tmpfs. Enabling swap later would invalidate that RAM-only assumption.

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
If its current view is already replaced, unmount that view first to expose the
original. A missing identity, incorrect original region, or rejected recipe
leaves the current target visible.

A direct CPU load or instruction fetch from the old NOR mapping still follows that mapping. A platform adapter must publish RAM shadow pages through the applicable MMU or reroute the resource consumer to the range reader. DMA consumers need their own mapping and cache handling. Original-consumer hooks and transparent CPU/DMA remapping remain unimplemented; the read service and composition APIs below do not install them. Retain both the recipe and original mapping until all users have finished.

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

### Scoped native NOR resource pointers

Card Ports expose `camera.nor.redirect/v1`, a DEVICE requiring
`FX_SDK_BINDING | FX_SDK_NATIVE`. The ordinary resource getter is routed in
both ZR C1.10 and Z9 C5.32. This binding is absent from legacy monolithic builds,
which do not install the route. Opening the service creates a Core-owned
session, not a replacement. All operations use `q.arg[2]`; `q.arg[3]` is zero.

| Operation | Request payload | Effect |
| --- | --- | --- |
| QUERY (0) | empty | `FxNorRedirectInfo`: ABI, operations, maximum FEED, retained/staged byte budget |
| BEGIN (1) | `FxNorRedirectSpec` | Validate exact original caller/resource, pointer, full resource length and chip offset; reserve owned RAM |
| FEED (2) | `FxNorRedirectFeed` followed by data | Append at the exact next offset; hash the full prepared replacement |
| VERIFY (3) | empty | Hash original NOR in bounded steps, clean prepared RAM to PoC; BUSY retains progress |
| COMMIT (4) | empty | Recheck descriptor, publish completed RAM atomically; conflict returns BUSY |
| RESTORE (5) | empty | Close this session's future pointer substitution |
| CANCEL (6) | empty | Free unpublished staging; forget a restored publication without freeing escaped RAM |
| STATUS (7) | empty | `FxNorRedirectStatus`: phase, uploaded/verified bytes, first failure, selected-call count |
| DESCRIBE (8) | `FxNorRedirectIndex` containing resource ID | Current `FxNorRedirectDescription`: original pointer, chip offset, resource ID and length |
| CALLERS (9) | `FxNorRedirectIndex` containing first list index | Copied u64 return PCs; `reply.value[0]` is total count, `reply.bytes / 8` is this page's count |

The specification is 96 bytes: three u64 values (`caller`, `original_pointer`,
`source_offset`), two u32 (`resource`, `bytes`), then the original and replacement
SHA-256 digests. `caller` is the return PC immediately after an original direct
BL to the public resource getter, from the independently checked Port binding
receipt. It is not a wildcard or the getter's address. The descriptor's ROM
bank plus resource offset must equal the requested chip offset; its cache
pointer and full resource length must also match. The original descriptor is
read, never overwritten.

`FxNorRedirectIndex` is two u32 values: `value`, then zero `reserved`.
DESCRIBE returns 24 bytes (two u64, then two u32). CALLERS returns an empty
page when `value` equals the total count. These queries avoid embedding a
different raw descriptor address in each module. The list records direct
reachability only; modules still need the selected consumer's ABI and meaning.

Module sequence:

1. Select a **read-only** consumer in the matching model's profile. Direct
   call reachability does not prove that the consumer is safe: do not target
   settings persistence, updater, calibration writer or writable caches.
2. Select and verify the compatible FNR1 recipes with `camera.nor.api/v1` and
   `camera.nor.window/v1`. Compose their arbitrary ranges in a `FxNorView`.
3. Materialize or stream the complete requested resource view, calculate its
   result digest, and BEGIN with the original descriptor and both digests.
   FEED carries at most `QUERY.max_feed` bytes after its 8-byte header. Use the
   existing reliable SDK request/reply sequence; a successful chunk advances
   once. Do not retry accepted chunks after losing local progress: use STATUS.
4. Repeat VERIFY from a worker when BUSY, yielding between calls. It handles
   at most 64 KiB per call; contention preserves accepted hash progress. A
   source access, mapping or unlock error is terminal for that preparation.
   Cache BUSY retries its pending prefix before reading further NOR, and READY
   requires every prepared byte to have completed cache cleaning.
5. COMMIT only after READY. A second live publication of the same caller and
   resource conflicts, even from the same module. Restore the earlier handle
   before publishing a replacement. Different callers/resources are independent.
6. RESTORE, owner stop, fault or detach restores original resolution for future
   calls. A late reader may still hold the previously returned pointer. Every
   published image and its metadata therefore remain allocated until reboot;
   closing a menu or restoring a handle is not permission to free them.

Core copies upload data; it never returns a pointer into module memory. The
hot lookup uses configurable hash buckets, with no allocation, lock, NOR read
or hashing of resource contents. It matches the exact
caller, resource and original pointer. A changed pointer or null original
result leaves original behavior intact. A restored newest entry is a tombstone,
so it cannot resurrect an older replacement. Restoring an old handle cannot
remove another owner's later publication. There is no fixed module/route count;
the aggregate staging/retention budget defaults to 128 MiB and is configurable
with `FX_NOR_REDIRECT_BUDGET`. QUERY reports actual retained plus staged bytes.

This is a CPU resource-pointer adapter. It does not redirect direct NOR loads,
instruction fetches or physical DMA addresses, and does not rewrite original
shared caches or settings. A consumer requiring special alignment, writable
buffers, model validation or accelerator mappings needs its own adapter.
No specific neural-network loader or camera behavior has been physically
qualified by the host fixture. See [NOR Port integration](nor-porting.md).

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
