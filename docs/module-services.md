# Generic module services

These services add reusable control and bulk-data paths to ordinary modules.
Open a named binding at version 1 through `fx_sdk_open`, consume the reply,
then call it through `fx_sdk_platform`. Service request/reply payloads remain
bounded by `FX_SERVICE_BYTES` (768). Large data belongs in a stream or validated
module memory. The headers define the wire structures and numeric operations.

## Providers and self information

`core.providers` supports QUERY, ENUM, LOOKUP, CALL and REMOVE. QUERY returns
provider ABI, metadata budget, used bytes and change revision; these byte counts
do not describe system-wide free RAM. ENUM takes the previous token as cursor.
LOOKUP matches a name, inclusive minimum/maximum versions and required feature
bits. CALL copies a `FxProviderRequest` followed by up to 752 argument bytes.

Native modules publish providers at runtime, without a core opcode/name
whitelist. A handler receives a stable 16-byte `FxProviderClient` containing ABI,
size, owner and generation. This is a value description, not a private core
owner object. Never retain a caller's request/reply pointers after returning.
Handlers may be concurrent and return a normal service result. A reply cannot
exceed 768 bytes.

Removal immediately rejects new calls and returns BUSY until in-flight calls
finish. Once inactive and drained (`!active && calls == 0`), a `Provider` slot
can be recycled for a subsequent publication with a fresh monotonic token.
Provider names are globally unique while active. Publication/removal wakes
existing clients; use LOOKUP again after a wake. No automatic dependency solver
or module-load ordering is implied. Published native code and contexts stay
pinned until restart.

`core.self`, operation 0, returns `FxModuleSelfInfo`: owner/generation, purpose,
entry ABI, image address/size, capabilities and target identity. It does not
export private core structure layouts.

## Shared streams

`core.streams` registers, looks up and removes stream tokens. A stream is a
64-byte-aligned, module-owned writable range initialized with
`fx_stream_init`. The whole range must lie in validated writable image segments;
ordinary modules can reserve it in BSS. Registration does not map another
ordinary module's image or create arbitrary EL0 heap mappings. Native providers
access the same retained CPU address through the token descriptor.

`fenestra_stream.h` implements a single-producer/single-consumer ring with
fixed payload slots, a 192-byte cache-line-split header (3 × 64 B cache lines
separating immutable metadata, producer atomics, and consumer atomics), and a
32-byte per-slot descriptor.
Slot counts are powers of two. Producer/consumer claims carry epoch, position
and atomic nonces (`_Atomic uint64_t`) so a cancelled claim cannot commit a
later reservation. Cross-privilege EL1↔EL0 consumers should use the bounded
APIs (`fx_stream_produce_bounded`, `fx_stream_commit_bounded`,
`fx_stream_cancel_bounded`, `fx_stream_consume_bounded`,
`fx_stream_release_bounded`) with the registered `max_bytes`, which take a
single `volatile` geometry snapshot to prevent EL0 in-place `slots`/`payload`
inflation; `FX_STREAM_LOOKUP` also revalidates the live `FxStream` header
against the registered `FxStreamInfo`. Publishing a frame uses release/acquire
ordering; no per-frame service request is needed. Full rings return BUSY and
increment dropped attempts rather than overwriting unread data. Close blocks
publication and allows committed data to drain. `fx_stream_quiesced` concerns
ring claims, not external DMA completion.

Set `clock_id`/`clock_hz` before publication with `fx_stream_set_clock`.
Timestamps may use monotonic nanoseconds, the architectural counter or a sample
index. The default is nanoseconds at 1 GHz; a producer must actually supply that
unit or select another clock. `fx_time_scale` converts ticks without overflowing
the intermediate counter multiplication. Neither the ring nor registration
performs device cache maintenance. A driver must finish DMA/cache work before
commit and acknowledge all users before reinitializing storage.

## Time, logs and continuations

`core.time` offers absolute millisecond one-shot/periodic timers. QUERY returns
milliseconds and frequency 1000, plus raw counter/frequency when the profile
provides them. CREATE returns a token; ARM takes `FxTimerRequest`. POLL returns
cumulative expirations since the last ARM and the next deadline, aggregating
missed periods. CANCEL disarms; RELEASE disarms and permits metadata reuse
with a fresh token. Old tokens become stale. Expiration wakes the ordinary
worker's WAIT path (`fx_sdk_wait` with `observed = 0` returns the current
ticket immediately without sleeping). These are cooperative worker timers, not
hard IRQ deadlines.

`core.logs` offers per-owner structured records with sequence, time, severity,
owner/generation and up to 256 UTF-8 text bytes (`FX_LOG_TEXT`). Storage is
allocated lazily, defaulting to 256 records per used client (`FX_LOG_DEFAULT_CAPACITY`,
configurable via `FX_LOG_CONFIGURE` between `16` and `4096` records). QUERY reports
oldest/next/dropped; READ below oldest returns STALE so losses are visible. This is
separate from the legacy 128-byte last-log field and does not add a USB log-reader
command or stack unwinder.

`FxSdkBatch` in `fenestra_async.h` is a module-owned continuation: it submits
one request at a time and copies each result before reusing the exchange.
Cancellation drains an already submitted result, then prevents subsequent
commands. It is not a multi-request wire protocol or a task scheduler.

The shared extension registry has a lazy 4 MiB metadata budget. Timers reuse
released nodes and drained inactive `Provider` slots are recycled with fresh
tokens; stream metadata and published native code/contexts remain retained
until restart. Image and stream storage is separate from that budget. Hundreds
of installed modules do not imply hundreds of simultaneously active tasks or
unlimited RAM.

## Files and UI

`card.files` retains existing copied OPEN/READ/WRITE/CLOSE and 64-bit SEEK.
QUERY advertises available operations. READ_MODULE/WRITE_MODULE transfer an
entire validated image range directly through original file functions, without
768-byte copies. Return values include the actual transferred count and native
status. Partial transfers are valid; the caller advances by the returned count.
Both `"A:"` and `"B:"` file opens as well as `DIRECTORY_OPEN` handles share the
30-FCB `"camera.card.streams.a"` quota domain so modules cannot exhaust stock
RTOS FCBs.

OPEN also accepts `FxFileOriginalOpen` for original flags/attributes; these are
not POSIX flags. DIRECTORY_OPEN/NEXT/CLOSE enumerate the requested card directory
(defaulting to `A:\FENESTRA` when the path is empty) using raw unmodified
`camera.card.*` firmware bindings, returning real on-disk UTF-16/SFN names,
64-bit sizes, and original attributes—ordinary `.off` files are **never**
rewritten by general `card.files` calls (`.off` ↔ `.wlm.disabled` translation
is scoped strictly to Fenestra's module catalog). Relative paths resolve under
slot 0 `A:\FENESTRA\`, while explicit `A:/` and `B:/` paths address their real
physical card slots with no dynamic drive remapping. RENAME uses two validated card
names. Original rename semantics do not promise atomic replacement or
power-loss durability. Uncertain closes retain their resource and cannot be
blindly repeated. These adapters do not add stat, delete, fsync or internal
volume access; native extensions can provide additional protocols themselves.

UI remains the native PAGE/ACTION/CHOICE/SWITCH/DIALOG and document/edit system
with owner/revision/focus routing (`1 MiB` control and event budgets). Classic `FxUiControl` (v1, `384 B`) holds 48-byte labels and 8 inline options; `FxUiControlV2` (`672 B`, advertised by `FX_UI_CAP_V2_UTF8`) widens labels/text to 128 UTF-8 bytes (`FX_UI_TEXT_V2`) and inline options to 48 bytes, while `FX_UI_SET_OPTION` supports up to 32 128-byte UTF-8 options (`FX_UI_MAX_OPTIONS`). The `fenestra_ui_list_sdk.h` helper represents even larger selections using paged native ACTION rows with module-owned values, stable IDs and revision/serial fences. Documents (`core.ui.document/v1`) grow dynamically up to `4 MiB` with bulk buffer streaming; attach a document for long content. No raw touch/joystick device ABI is added.

## Audio providers

`fenestra_audio.h` and `src/audio.c` are an optional **module-side** provider
library. The core contains no codec, audio policy or physical PCM driver.
A native extension supplies `FxAudioDriver` operations and stream lookup,
then publishes any suitable provider name through the generic registry.

QUERY advertises directions, formats, rate/channel/period limits and operation
bits. OPEN binds a caller-owned stream to S16, packed S24, S32 or F32 periods.
START/STOP/STATUS/CONTROL/CLOSE govern the driver. BUSY leaves explicit pending
open/start/stop/close state so the same operation can continue. The driver must
make these retries continuation-safe. Changed OPEN parameters while pending
are rejected (`FX_BUSY`); a matching `FX_AUDIO_OPENING` continuation skips
`driver.query()` and `stream_lookup()` and invokes `driver.open()` directly so
transient capability-probe faults cannot stall bring-up (`AUDIO-03`). Acknowledged
CLOSE releases the device's owner; failed or pending operations retain it. A
running/starting/stopping device must stop before close — if `driver.stop()`
returns a permanent non-`FX_OK` error, the device intentionally remains
fail-closed in `FX_AUDIO_STOPPING` surfacing the exact driver error and blocking
`CLOSE` until stop succeeds (`AUDIO-04`). `FX_AUDIO_STATUS` propagates any
non-`FX_OK` `driver.status()` error directly with zero reply bytes rather than
synthesizing a partial status payload (`AUDIO-05`).

The helper validates format sizes and stream ownership and preserves client
identity by value. It does not program a Nikon audio controller, add a mixer,
handle headphone routing or infer microphone gain registers. Providers must
declare concrete controls and their units. Synthetic PCM tests validate sample
data transport and pending-operation lifetime; they do not qualify a physical
capture/playback path.

## Zero-copy multi-consumer frame broker (`FxFrameBroker`)

`include/fenestra_frame_broker.h` and `src/frame_broker.c` provide an optional
**module-side** zero-copy multi-consumer frame lease library (`FX_FRAME_BROKER_ABI = 1`,
zero Core arena cost) complementing SPSC `FxStream` (`ROAD-02`). One producer
publishes descriptors (`FxFrameDescriptor`, 56 B, valid sequences `1 .. UINT64_MAX - 1`,
with `UINT64_MAX` reserved as the terminal consumer cursor sentinel) into up to 64 slots
(`FX_FRAME_BROKER_MAX_SLOTS`) after completing DMA and cache maintenance; up to 16 subscribers
(`FX_FRAME_BROKER_CONSUMERS`) concurrently lease published frames under either
`FX_FRAME_POLICY_LATEST` (HUD/analyzer skips to newest) or `FX_FRAME_POLICY_ORDERED`
(recorder/encoder consumes sequentially with per-consumer drop counters). Each slot packs `[generation (30b) | state (2b) | active_lease_mask (32b)]`
into a single `_Atomic uint64_t` paired with a monotonic `issued_word` so every
acquired lease carries a unique one-shot `lease_token` within `(epoch, slot, generation)`:
the producer never overwrites an actively leased slot (returning `FX_BUSY` and
incrementing `dropped_publish` under backpressure), duplicate release of a copied
or stale lease always returns `FX_STALE` without consuming another consumer's
active lease, consumer subscribe/unsubscribe transitions use a 4-state `reg_state`
with monotonic `reg_gen` and `active_acquires` fencing, and
`fx_frame_broker_close()` + `fx_frame_broker_quiesced()` gate both backing-buffer
reclamation and broker teardown (once callers stop entering new APIs on the
pointer) on zero active leases, zero active publishes, and zero in-flight `active_ops`.

## Interactive shooting HUD (`FxHudDocument`)

`include/fenestra_hud.h` and `src/hud.c` provide an optional **module-side**
shooting HUD layout and input library (`FX_HUD_ABI = 1`, zero Core arena cost,
`ROAD-03`). Modules compose up to 128 typed widgets (`FX_HUD_MAX_WIDGETS`: `RECT`,
`LABEL` up to 96 UTF-8 bytes, `BAR` with horizontal/vertical fill and peak markers,
`HISTOGRAM` up to 256 bins, `IMAGE`, and `BUTTON`) across 8 explicit z-layers
(`FX_HUD_MAX_LAYERS`, starting with `UNDERLAY`, `METERS`, `WIDGETS`, `ALERT`).
`fx_hud_compile()` emits clipped, z-ordered `FxSceneCommand[]` records (including
`FX_SCENE_TEXT_UTF8` on canvases up to `8192×8192`) onto the existing
`camera.display.scene` ABI (failing closed with `FX_BOUNDS` if caller
command capacity is exceeded), while `fx_hud_handle_input()` performs reverse-z
topmost viewport-clipped touch hit-testing, opaque occlusion filtering for both
touch and keyboard/dial focus (`KEY_NEXT`/`KEY_PREV`/`DIAL_STEP`/`KEY_ACTIVATE`),
and separated visual `revision` vs. structural `layout_revision` gesture fencing
so same-revision `TOUCH_DOWN`→`TOUCH_UP` sequences and concurrent telemetry
meter updates complete cleanly while stale `TOUCH_UP` / `TOUCH_CANCEL` events
always release any active pressed state without touching Nikon's Setup menu
widget hierarchy.
