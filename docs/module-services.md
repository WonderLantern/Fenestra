# Generic module services

These services add reusable control and bulk-data paths to ordinary modules. Open a named binding at version 1 through `fx_sdk_open`, consume the reply, then call it through `fx_sdk_platform`. Service request/reply payloads remain bounded by `FX_SERVICE_BYTES` (`768 B`). Large data belongs in a stream, frame broker, or validated module memory.

## Providers and self information

`core.providers` supports `QUERY`, `ENUM`, `LOOKUP`, `CALL`, and `REMOVE`. `QUERY` returns provider ABI, metadata budget, used bytes, and change revision (not system-wide free RAM). `ENUM` takes the previous token as cursor; `LOOKUP` matches a name, inclusive version interval, and required feature bits; `CALL` copies `FxProviderRequest` plus up to `752` argument bytes.

Native modules publish providers at runtime without a core whitelist. A handler receives a stable 16-byte `FxProviderClient` by value (`abi`, `size`, `owner`, `generation`). Never retain caller request/reply pointers after returning; replies cannot exceed `768 B`. Removal rejects new calls immediately and returns `FX_BUSY` until in-flight calls drain, after which inactive drained slots recycle with a fresh monotonic token. Published native code and contexts remain pinned until reboot.

`core.self` (operation `0`) returns `FxModuleSelfInfo`: owner/generation, purpose, entry ABI, image address/size, capabilities, and target identity.

## Shared streams (`FxStream`)

`core.streams` registers, looks up, and removes stream tokens. A stream is a 64-byte-aligned module-owned writable range initialized with `fx_stream_init` inside validated writable image segments.

`fenestra_stream.h` implements a single-producer/single-consumer ring with fixed payload slots, a **`192 B` cache-line-split header** (3 × `64 B` cache lines separating immutable metadata, producer atomics, and consumer atomics), and a `32 B` per-slot descriptor. Power-of-two slot counts and atomic `_Atomic uint64_t` claim nonces prevent cancelled claims from committing later reservations. Cross-privilege EL1 <-> EL0 callers should use the bounded APIs (`fx_stream_produce_bounded`, `fx_stream_commit_bounded`, `fx_stream_cancel_bounded`, `fx_stream_consume_bounded`, `fx_stream_release_bounded`) with the registered `max_bytes`; `FX_STREAM_LOOKUP` revalidates the live header against registered `FxStreamInfo`. Full rings return `FX_BUSY` and increment drop counters. Set `clock_id`/`clock_hz` with `fx_stream_set_clock`; use `fx_time_scale` for overflow-free tick conversion.

## Time, logs, and continuations

- **`core.time`**: absolute millisecond one-shot/periodic cooperative worker timers (`QUERY`, `CREATE`, `ARM` taking `FxTimerRequest`, `POLL`, `CANCEL`, `RELEASE`). Released nodes recycle with fresh tokens; expirations wake `fx_sdk_wait` (`observed = 0` returns current ticket immediately).
- **`core.logs`**: per-owner structured records (`256 B` UTF-8 `FX_LOG_TEXT`, lazy allocation, default `256` records configurable via `FX_LOG_CONFIGURE` between `16` and `4096`). Reading below `oldest` returns `FX_STALE` so drops are explicit.
- **`FxSdkBatch` (`fenestra_async.h`)**: module-owned sequential continuation submitting one request at a time and copying each reply before reusing the exchange.
- The shared extension registry enforces a lazy `4 MiB` metadata budget.

## Files and UI

`card.files` provides copied `OPEN`/`READ`/`WRITE`/`CLOSE` and 64-bit `SEEK`, plus `READ_MODULE`/`WRITE_MODULE` bulk transfers directly against validated module image ranges. Both `"A:"` and `"B:"` file opens and `DIRECTORY_OPEN` handles share the 30-FCB `"camera.card.streams.a"` quota domain. `DIRECTORY_OPEN`/`NEXT`/`CLOSE` call raw unmodified `camera.card.*` firmware bindings (never rewriting ordinary `.off` files; `.off` <-> `.wlm.disabled` translation is scoped strictly to Fenestra's module catalog under `A:\FENESTRA\`). Relative paths resolve under `A:\FENESTRA\`, while explicit `A:/` and `B:/` address physical slots directly. Narrow `PrFILE2` paths accept ASCII and Latin-1 (`U+0080..U+00FF`) and fail closed on codepoints `> U+00FF`.

UI uses the native `PAGE`/`ACTION`/`CHOICE`/`SWITCH`/`DIALOG`/`EDIT`/`DOCUMENT` system with owner/revision/focus routing (`1 MiB` control and event budgets). **`FxUiControl` is unified at `672 B` (`FX_UI_CONTROL_ABI = 2`)** — carrying `128 B` UTF-8 `label`/`text` (`FX_UI_TEXT_V2`) and `8 × 48 B` inline `options`, with `FX_UI_SET_OPTION` supporting up to `32` × `128 B` UTF-8 options (`FX_UI_MAX_OPTIONS`). Legacy `384 B` payloads are rejected with `FX_ARGUMENT`. Use `fenestra_ui_list_sdk.h` for large paged selections and `core.ui.document/v1` (dynamically growable up to `4 MiB`) for long documents.

## Audio providers

`include/fenestra_audio.h` and `src/audio.c` are an optional **module-side** provider library (zero Core codec or PCM driver). `QUERY`, `OPEN`, `START`, `STOP`, `STATUS`, `CONTROL`, and `CLOSE` govern caller-owned streams (`S16`, packed `S24`, `S32`, `F32`). A matching `FX_AUDIO_OPENING` continuation skips `driver.query()` and `stream_lookup()` and invokes `driver.open()` directly; permanent non-`FX_OK` `driver.stop()` returns remain fail-closed in `FX_AUDIO_STOPPING` blocking `CLOSE` until stop succeeds; `FX_AUDIO_STATUS` propagates non-`FX_OK` `driver.status()` errors directly with zero reply bytes.

## Zero-copy multi-consumer frame broker (`FxFrameBroker` v2)

`include/fenestra_frame_broker.h` and `src/frame_broker.c` provide an optional **module-side** zero-copy multi-consumer frame lease library (**`FX_FRAME_BROKER_ABI = 2`**, zero Core arena cost, `sizeof(FxFrameBroker) == 25728`, `sizeof(FxFrameSlot) == 384`, `sizeof(FxFrameLease) == 96`, `sizeof(FxFrameDescriptor) == 56`, `sizeof(FxFrameConsumer) == 64`):

- One producer publishes `FxFrameDescriptor` records (valid sequences `1 .. UINT64_MAX - 1`, with `UINT64_MAX` reserved as the terminal consumer cursor sentinel) into up to `64` slots (`FX_FRAME_BROKER_MAX_SLOTS`) after completing DMA and cache maintenance; up to `16` subscribers (`FX_FRAME_BROKER_CONSUMERS`) concurrently lease published frames under `FX_FRAME_POLICY_LATEST` (HUD/analyzer skips to newest) or `FX_FRAME_POLICY_ORDERED` (recorder/encoder advances sequentially with per-consumer drop counters).
- Each `FxFrameSlot` (`384 B`, 64-byte cache-line isolated) packs **`[62-bit strictly monotonic generation (bits 63:2) | 2-bit slot state (bits 1:0)]`** (`0=FREE, 1=WRITING, 2=PUBLISHED, 3=EVICTING`) in `gen_state` alongside **`32 × 64-bit` atomic `leases[FX_FRAME_BROKER_MAX_LEASES]` cells** (`offsetof(FxFrameSlot, leases) == 128`) driven by a globally unique monotonic 64-bit `next_lease_token` (`1 .. UINT64_MAX - 1`), lifting sequential-reuse exhaustion completely while supporting up to `32` simultaneous active leases per slot under Dekker `seq_cst` eviction fencing.
- Duplicate release of a copied or stale `FxFrameLease` (`96 B`) always fails with `FX_STALE` without releasing another consumer's active lease.
- Per-consumer `acquire()` is serialized by non-blocking `acquire_busy` CAS (returning `FX_BUSY` on concurrent same-`consumer_id` contention, zero spinlock); `subscribe()` / `unsubscribe()` use a 4-state `reg_state` (`[63:2] = reg_gen`, `[1:0] = 0..3`) and return `FX_BUSY` under active acquire contention.
- `fx_frame_broker_close()` + `fx_frame_broker_quiesced()` gate backing-buffer reclamation and broker teardown (once callers stop invoking APIs on the pointer) on zero active leases, zero active publishes, and zero in-flight `active_ops`.

## Interactive shooting HUD (`FxHudDocument`)

`include/fenestra_hud.h` and `src/hud.c` provide an optional **module-side** shooting HUD layout and input library (`FX_HUD_ABI = 1`, zero Core arena cost). Modules compose up to `128` typed widgets (`RECT`, `LABEL` up to `96` UTF-8 bytes, `BAR` with peak markers, `HISTOGRAM` up to `256` bins, `IMAGE`, `BUTTON`) across `8` z-layers (`UNDERLAY`, `METERS`, `WIDGETS`, `ALERT`). `fx_hud_compile()` / `fx_hud_compile_ex()` emit clipped z-ordered `FxSceneCommand[]` records (including `FX_SCENE_TEXT_UTF8` and transparent `FX_SCENE_CLEAR_TRANSPARENT` live-viewfinder clears on canvases up to `8192×8192`, failing closed with `FX_BOUNDS` on capacity overflow), while `fx_hud_handle_input()` runs reverse-z viewport-clipped touch hit-testing, opaque occlusion filtering for both touch and dial/key focus, and separated visual `revision` vs structural `layout_revision` gesture fencing.
