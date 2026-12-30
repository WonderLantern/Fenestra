# Generic module services

These services add reusable control, UI, scene drawing, concurrency, and bulk-data paths to ordinary EL0 (`v1`–`v3`) and EL1 native (`v4`) modules. Open a named binding at version 1 through `fx_sdk_open`, consume the reply, then call it through `fx_sdk_platform`. Service request/reply payloads remain bounded by `FX_SERVICE_BYTES` (`768 B`, inside page-rounded `FX_SERVICE_EXCHANGE_BYTES`). Large data belongs in a stream, frame broker, document buffer, or validated module memory.

## Core Service Opcodes (`include/fenestra_services.h`, `include/fenestra_platform.h`)

| Opcode | Value | Capability / Contract |
| --- | ---: | --- |
| `FX_S_QUERY` .. `FX_S_EVENT` | `1..3` | `FX_SDK_QUERY` (`1<<16`): runtime query, structured log (`128 B`), event poll (`FX_EVENT_INIT=1, TICK=2, ACTION=3, VIEW=4, STOP=5`) |
| `FX_S_REGION_INFO` .. `FX_S_PATCH_ABORT` | `4..10` | `FX_SDK_MEMORY` (`1<<17`): declared region inspection (`FX_REGION_READ/WRITE/PATCH`), reads/writes, transactional patches (`FX_SERVICE_PATCHES = 8`, `FX_SERVICE_PATCH_BYTES = 64`) |
| `FX_S_FILE_READ`, `FX_S_FILE_CREATE` | `11..12` | `FX_SDK_FILES` (`1<<18`): copied card reads/creates |
| `FX_S_NATIVE`, `FX_S_MENU`, `FX_S_BINDING`, `FX_S_PANIC` | `13..16` | `FX_SDK_NATIVE` (`1<<19`), `FX_SDK_MENU` (`1<<20`), `FX_SDK_BINDING` (`1<<21`), and self-fault isolation (`FX_S_PANIC`) |
| `FX_S_SUBSTITUTION`, `FX_S_ACCELERATOR`, `FX_S_FILE_OPEN`, `FX_S_FILE_CHUNK`, `FX_S_FILE_CLOSE` | `17..21` | Additive extension opcodes declared in internal `include/fenestra_extension_services.h` (`FX_SDK_SUBSTITUTION = 1<<24` / `FX_SDK_ACCELERATOR = 1<<23` reserved future bits not in `FX_SDK_CAPS` or `PUBLIC_SDK_HEADERS`; streaming card file open/chunk/close uses `FX_SDK_FILES`) |
| `FX_S_PLATFORM` | `22` | Named binding bus: `FX_BIND_DESCRIBE=0`, `OPEN=1`, `CLOSE=2`, `CALL=3`, `COPY=4`, `STORE=5`, `INFO=6`, `ENUMERATE=7`, `DECLARE=8`, `CAPACITY=9` (kinds: `FX_BIND_FUNCTION=1`, `TABLE=2`, `HOOK=3`, `DEVICE=4`; flags: `FX_BIND_READ=1`, `WRITE=2`, `ESCAPE=4`, `PROVIDER=8`) |
| `FX_S_UI` | `23` | Native UI graph: `FX_UI_PUT=0`, `HIDE=1`, `GET=2`, `INPUT=3`, `POLL=4`, `QUERY=5`, `FOCUS=6`, `REMOVE=7`, `REORDER=8`, `STATUS=9`, `QUEUE=10`, `CONTROL_CAPACITY=11`, `MOVE=12`, `SET_OPTION=13` |
| `FX_S_LIFECYCLE` | `24` | Owner lifecycle: `FX_LIFE_QUERY=0`, `FX_LIFE_CONFIGURE=1` (`FX_MODULE_APP=1`, `EXTENSION=2`, `SERVICE=3`), `FX_LIFE_FINISH=2` (triggers worker-pool reclaim for EL0), `FX_LIFE_SCHEDULE=3` |

## Providers and self information (`core.providers`, `core.self`)

`core.providers` (`include/fenestra_extensions.h`, `FX_PROVIDER_ABI`) supports `QUERY`, `ENUM`, `LOOKUP`, `CALL`, and `REMOVE`. `QUERY` returns provider ABI, metadata budget, used bytes, and change revision (not system-wide free RAM). `ENUM` takes the previous token as cursor; `LOOKUP` matches a name, inclusive version interval, and required feature bits; `CALL` copies `FxProviderRequest` plus up to `752` argument bytes.

Native modules publish providers at runtime without a core whitelist. A handler receives a stable 16-byte `FxProviderClient` by value (`abi`, `size`, `owner`, `generation`). Never retain caller request/reply pointers after returning; replies cannot exceed `768 B`. Removal rejects new calls immediately and returns `FX_BUSY` until in-flight calls drain, after which inactive drained slots recycle with a fresh monotonic token. Published native code and contexts remain pinned until reboot.

`core.self` (operation `0`) returns `FxModuleSelfInfo`: owner/generation, purpose, entry ABI, image address/size, capabilities, and target identity.

## Shared streams (`core.streams`, `FxStream`)

`core.streams` registers, looks up, and removes stream tokens. A stream is a 64-byte-aligned module-owned writable range initialized with `fx_stream_init` inside validated writable image segments.

`fenestra_stream.h` implements a single-producer/single-consumer ring with fixed payload slots, a **`192 B` cache-line-split header** (3 × `64 B` cache lines separating immutable metadata, producer atomics, and consumer atomics), and a `32 B` per-slot descriptor. Power-of-two slot counts and atomic `_Atomic uint64_t` claim nonces prevent cancelled claims from committing later reservations. Cross-privilege EL1 <-> EL0 callers should use the bounded APIs (`fx_stream_produce_bounded`, `fx_stream_commit_bounded`, `fx_stream_cancel_bounded`, `fx_stream_consume_bounded`, `fx_stream_release_bounded`) with the registered `max_bytes`; `FX_STREAM_LOOKUP` revalidates the live header against registered `FxStreamInfo`. Full rings return `FX_BUSY` and increment drop counters. Set `clock_id`/`clock_hz` with `fx_stream_set_clock`; use `fx_time_scale` (`fenestra_time.h`) for overflow-free tick conversion.

## Module bus, tasks, events, critical calls, and scheduling

- **`core.bus` (`include/fenestra_module_bus.h`, `fenestra_bus_sdk.h`):** typed pub/sub endpoints (`FX_BUS_BUDGET`, `FX_BUS_BYTES`, `FX_BUS_DEFAULT_QUEUE`, `FX_BUS_PUBLISH`, `FX_BUS_MSG_BULK`). Same-owner endpoints may exchange `FxBusBulkMessage` references; cross-owner traffic uses copied messages.
- **`core.tasks` (`include/fenestra_tasks.h`, `fenestra_tasks_sdk.h`):** multi-context deferred task posting (`FX_TASK_QUERY`, up to `FX_TASK_MAX_CONTEXTS = 8`, `FX_TASK_CONTEXT_BYTES`, `FX_TASK_SESSION_QUEUE`, `FX_TASK_BUDGET = 4 MiB`).
- **`core.events` (`include/fenestra_events.h`, `fenestra_events_sdk.h`):** RTOS event flags (`FX_EVENT_QUERY`, `FX_EVENT_ANY`, `FX_EVENT_ALL`, `FX_EVENT_CLEAR_MATCH`, `FX_EVENT_CLEAR_ALL`, `fx_native_event_signal`).
- **`core.critical` (`include/fenestra_critical.h`, `fenestra_critical_sdk.h`):** IRQ/mutex-scoped native invocations (`FX_CRITICAL_QUERY`, `FxCriticalCall`, `FxCriticalInfo`; requires `FX_SDK_NATIVE`).
- **`core.schedule` (`include/fenestra_schedule.h`):** cooperative wait/scheduling (`FX_SCHEDULE_QUERY`, `FxScheduleInfo`, `FxScheduleWait`).
- **`core.time` & `core.logs` (`include/fenestra_extensions.h`):** `core.time` offers absolute millisecond one-shot/periodic cooperative timers (`QUERY`, `CREATE`, `ARM`, `POLL`, `CANCEL`, `RELEASE`); `core.logs` offers per-owner structured records (`FX_LOG_TEXT = 256 B` UTF-8, `FX_LOG_DEFAULT_CAPACITY = 256`, configurable between `FX_LOG_MIN_CAPACITY = 16` and `FX_LOG_MAX_CAPACITY = 4096`; reading below `oldest` returns `FX_STALE`).
- **`FxSdkBatch` (`fenestra_async.h`):** module-owned sequential continuation submitting one request at a time and copying each reply before reusing the exchange.
- The shared extension registry enforces a lazy `4 MiB` metadata budget.

## Files and UI (`card.files`, `FX_S_UI`, `core.ui.document`)

`card.files` (`include/fenestra_resources.h`, `fenestra_file_sdk.h`) provides copied `FX_FILE_OPEN`/`READ`/`WRITE`/`CLOSE` and 64-bit `FX_FILE_SEEK` (`FX_FILE_PATH_BYTES`), plus `READ_MODULE`/`WRITE_MODULE` bulk transfers directly against validated module image ranges. Both `"A:"` and `"B:"` file opens and `DIRECTORY_OPEN` handles share the 30-FCB `"camera.card.streams.a"` quota domain. `DIRECTORY_OPEN`/`NEXT`/`CLOSE` call raw unmodified `camera.card.*` firmware bindings (never rewriting ordinary `.off` files; `.off` <-> `.wlm.disabled` translation is scoped strictly to Fenestra's module catalog under `A:\FENESTRA\`). Relative paths resolve under `A:\FENESTRA\`, while explicit `A:/` and `B:/` address physical slots directly. Narrow `PrFILE2` paths accept ASCII and Latin-1 (`U+0080..U+00FF`) and fail closed on codepoints `> U+00FF`.

UI uses the native `FX_UI_PAGE`/`ACTION`/`SWITCH`/`CHOICE`/`DIALOG`/`EDIT`/`DOCUMENT` system with owner/revision/focus routing (`FX_UI_CONTROL_BUDGET = 1 MiB`, `FX_UI_EVENT_BUDGET = 1 MiB`). **`FxUiControl` is unified at `672 B` (`FX_UI_CONTROL_ABI = 2`, `FX_UI_CONTROL_BYTES = 672`)** — carrying `128 B` UTF-8 `label`/`text` (`FX_UI_TEXT = FX_UI_TEXT_V2 = 128`) and `8 × 48 B` inline `options` (`FX_UI_OPTIONS = 8`, `FX_UI_OPTION_TEXT = 48`), with `FX_UI_SET_OPTION` supporting up to `FX_UI_MAX_OPTIONS = 32` × `128 B` UTF-8 options (`FxUiOptionRequest` `144 B`). Control flags are `FX_UI_ENABLED`, `FX_UI_VISIBLE`, `FX_UI_ROOT` (internal tombstone `FX_UI_RETIRED = 8` rejected on `PUT`); input kinds are `FX_INPUT_ACTIVATE`..`FX_INPUT_TEXT` (`FxUiTextEvent` = `FX_UI_TEXT_EVENT_V1_BYTES = 152 B`). Capabilities advertised in `FxUiInfo` span `FX_UI_CAP_ROOT` (`1`) through `FX_UI_CAP_V2_UTF8` (`65536`). Use `fenestra_ui_list_sdk.h` for large paged selections and **`core.ui.document/v1`** (`include/fenestra_ui_document.h`, `FX_UI_DOCUMENT_BYTES`, `FX_UI_DOCUMENT_MAX_SLOTS`, dynamically growable up to `4 MiB`) for long documents.

## Scene drawing (`camera.display.scene/v1`, `include/fenestra_scene.h`)

`camera.display.scene/v1` renders double-buffered 2D command lists (`FxSceneStore`) onto either a module's own menu page or the global shooting-view overlay (`FX_SCENE_GLOBAL_PAGE = UINT32_MAX`), supporting up to `FX_SCENE_MAX_LAYERS = 8` Z-ordered global layers:

- **Format limits:** `FX_SCENE_ABI = 1`, up to `FX_SCENE_COMMANDS = 4096` commands per frame, canvas coordinates up to `FX_SCENE_EXTENT = 8192` (`8192×8192`), and up to `FX_SCENE_DATA_BYTES = 4 MiB` of sidecar image/UTF-8 text data per submission.
- **Operations (`q.arg[2]`):** `FX_SCENE_QUERY` (`0`, returns `FxSceneInfo`), `FX_SCENE_SUBMIT` (`1`, accepts `FxSceneSubmission` `32 B` or extended `FxSceneImageSubmission` `48 B`), `FX_SCENE_HIDE` (`2`), `FX_SCENE_STATUS` (`3`), `FX_SCENE_CAPACITY` (`4`, returns `FxSceneCapacity` with `FX_SCENE_CAPACITY_PARTIAL = 1` flag when non-core graphics memory is unmeasured), `FX_SCENE_SET_ZORDER` (`5`, updates global layer Z-order across `8` layers).
- **Capabilities (`FxSceneInfo.capabilities`):** `FX_SCENE_CAP_PAGE` (`1`), `FX_SCENE_CAP_GLOBAL` (`2`), `FX_SCENE_CAP_IMAGE` (`4`), `FX_SCENE_CAP_CAPACITY` (`8`), `FX_SCENE_CAP_ALPHA` (`16`), `FX_SCENE_CAP_TEXT_UTF8` (`32`, reported only when the Port binds `draw_utf8_text`), `FX_SCENE_CAP_MULTI_LAYER` (`64`).
- **Command kinds (`FxSceneCommand`):** `FX_SCENE_CLEAR` (`1`, set `scale = FX_SCENE_CLEAR_TRANSPARENT = 1` for transparent viewfinder clear), `FX_SCENE_GLYPH` (`2`, ASCII glyph + integer scale), `FX_SCENE_RECT` (`3`, RGB888 filled rectangle), `FX_SCENE_IMAGE` (`4`, references `FxSceneImage` with `format = FX_SCENE_RGBA8 = 1` top-down non-premultiplied sRGB RGBA bytes), `FX_SCENE_TEXT_UTF8` (`5`, references 4-byte-aligned `FxSceneText` in sidecar data).
- Standalone software pixel-buffer rendering helpers (for module-owned offscreen YUV/RGB bitmaps) are also provided in `include/fenestra_canvas.h` (`FxCanvas`, `fx_clear`, `fx_rect`, `fx_glyph`, `fx_text`).

## Audio providers (`include/fenestra_audio.h`, `src/audio.c`)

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
