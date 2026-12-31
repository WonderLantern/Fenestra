# SDK and binding reference

This index follows the **64** curated public SDK headers (`PUBLIC_SDK_HEADERS` in `host/export_sdk.py`) and declarative target profiles (`targets/*.json`). Refer to the headers for exact parameters, structure layouts, and error codes, and query capabilities and versions before use. These interfaces do not make arbitrary native addresses safe to call.

## Service families

| Service | Entry points | Contract |
| --- | --- | --- |
| Version metadata | `fenestra_version.h` | Compile-time `FX_VERSION_MAJOR/MINOR/PATCH`, `FX_VERSION_STRING` (`1.0.0`), `FX_RELEASE_TAG`, and `FX_SDK_VERSION_AT_LEAST(maj, min)`. |
| Lifecycle & catalog cache | `fenestra_module.h`, `fenestra_module_lifecycle.h` | Declarative 4-tier lifecycle (`RESIDENT`, `ONESHOT`, `ON_DEMAND` + `trigger_mask`, `DORMANT`), compact `32 KiB` default / `16 KiB` min EL1 stack, `INDEX.FXC` validated cache codec, and fail-closed EL1 reclaim gate. |
| Messages, bindings, and continuations | `fenestra_sdk.h`, `fenestra_async.h`, `fenestra_manifest.h` | One in-flight request per client (`FxSdkBatch` chains sequential requests); `FX_EVENT_STOP` ahead of `fx_service_stop()`; up to `4096` platform bindings; `fenestra.module-manifest/v1` runtime identity/dependency records. |
| Generic extensions | `fenestra_extensions_sdk.h`, [Module services](module-services.md) | `core.providers`, `core.streams`, `core.time`, `core.logs` (`256 B` UTF-8, `16..4096` configurable ring), and `core.self`. |
| Shared streams, frame broker, and audio | `fenestra_stream.h`, `fenestra_frame_broker.h`, `fenestra_audio.h` | SPSC lock-free ring (`fx_stream_*_bounded`, `192 B` header), multi-consumer `FxFrameBroker` v2 (`FX_FRAME_BROKER_ABI = 2`, `64` slots / `16` consumers / `32` leases per slot, `62`-bit gen), and optional module-side PCM provider library. |
| Native resident extensions (`v4`) | `fenestra_native_sdk.h`, `fenestra_native_hook.h`, `fenestra_native_call.h`, [Native extensions](native-extensions.md) | EL1 `fenestra_native_entry`, synchronous service adapter, atomic pointer hooks, and `fx_native_aapcs64_ext()` (`560 B` `FxNativeCallFrame` + `<= 4 KiB` extra stack args + SIMD/FP). |
| UI, documents, and input | `fenestra_sdk.h`, `fenestra_document_sdk.h`, `fenestra_ui_list_sdk.h` | Owner, control ID, revision, focus epoch, unified **`672 B` `FxUiControl` (`FX_UI_CONTROL_ABI = 2`, `128 B` UTF-8 + `32` options via `FX_UI_SET_OPTION`)**, `4 MiB` growable documents, and paged `ACTION` lists. |
| Drawing and shooting HUD | `fenestra_scene_sdk.h`, `fenestra_hud.h` | Up to `4096` commands / `8192×8192` / `4 MiB` data / `8` Z-order layers (`FX_SCENE_SET_ZORDER`, `FX_SCENE_TEXT_UTF8`, `FX_SCENE_CLEAR_TRANSPARENT`), OpenVG LRU cache, and module-side `FxHudDocument` (`128` widgets / `8` layers / `256` bins). |
| Card streams | `fenestra_file_sdk.h` | Module file handles (sharing the 30-FCB `"camera.card.streams.a"` quota) and subdirectories (narrow `PrFILE2`: ASCII + `U+0080..U+00FF` Latin-1; `> U+00FF` fails closed). |
| Resource substitution | `fenestra_nor_sdk.h`, `fenestra_nor_file.h`, `fenestra_nor_redirect.h`, [Resource substitution](file-substitution.md) | Linux RAM bind mounts (`--ranges` live replace), versioned `FNOR` v1/v2 multi-target & `FNR1`/`FNR2` 64-bit ranges, native reader/API tables, retained snapshots, 3-site pointer + `copy_submit` DMA overrides, and live DDR `.data` / `SOLID` patching. |
| Mapping and MMU | `fenestra_mapping_sdk.h`, `fenestra_mmu_sdk.h` | Unified AArch64 MMU engine (`31..48`-bit VA, `FxNativeL3Pool`, BBM, multi-root sync), address spaces, permissions, caches, and invalidation. |
| Tasks, hooks, locks, and events | `fenestra_tasks_sdk.h`, `fenestra_hooks.h`, `fenestra_mutex_sdk.h`, `fenestra_events_sdk.h` | Multi-context `core.tasks` (`8` contexts, `4 MiB` budget), `core.hooks` (`128` VM steps, `8 MiB` budget), mutexes, semaphores, and events. |
| Video configuration & capture helpers | `fenestra_video_sdk.h`, `fenestra_capture.h` | Generalized `camera.video.configuration` (`7` codecs, up to `64` modes, UTF-8 labels) plus standalone module-side `FxCaptureProfile` arithmetic checks (`fenestra_capture.h` / `src/capture_profile.c` are **module-side SDK utilities only and are NOT compiled into Core `BOOT.BIN`**). |
| Resources and communication | `fenestra_accounting_sdk.h`, `fenestra_bus_sdk.h` | Owner/generation, shared budgets, bulk bus messages, drops, and congestion handling. |

## Before calling a service

Query the platform and binding descriptors. Check version, kind, ABI, availability, and capabilities. Reject unsupported versions or use a documented fallback. Native functions use the exact calling convention declared by the profile.

## Core Error Codes, Runtime Phases, and Capability Masks

### `FxResult` (`include/fenestra.h`)

| Value | Constant | Meaning |
| ---: | --- | --- |
| `0` | `FX_OK` | Success |
| `1` | `FX_ARGUMENT` | Invalid argument, alignment, magic, or schema |
| `2` | `FX_STATE` | Operation invalid in current lifecycle or session phase |
| `3` | `FX_CAPABILITY` | Required capability or mandatory flag bit unsupported |
| `4` | `FX_BUDGET` | Memory, slot, or metadata budget exhausted |
| `5` | `FX_BUSY` | Concurrent contention or in-flight operation still active (retry) |
| `6` | `FX_STALE` | Generation, sequence, lease token, or ring cursor expired |
| `7` | `FX_TIMEOUT` | Bounded deadline or watchdog elapsed |
| `8` | `FX_IO` | Card, filesystem, or hardware I/O error |
| `9` | `FX_BOUNDS` | Range, size, segment, or address limit exceeded |
| `10` | `FX_INTEGRITY` | CRC-32, SHA-256, preimage, or structure validation failure |
| `11` | `FX_CLOSE` | Underlying handle close or teardown cleanup failed |
| `12` | `FX_EMPTY` | No entry, EOF, or empty queue |
| `13` | `FX_INTERRUPTED` | Cancelled by shutdown or boot abort |

### `FxPhase` & Core Runtime Limits (`include/fenestra.h`)

- `FxPhase`: `FX_BYPASS` (`0`), `FX_VALIDATING` (`1`), `FX_PREPARED` (`2`), `FX_ACTIVE` (`3`), `FX_QUIESCING` (`4`), `FX_DISABLED` (`5`), `FX_PANIC` (`6`).
- Core limits: `FX_ABI = 1`, `FX_MAX_LEASES = 64`, `FX_CARD_LIMIT = 64 MiB`, `FX_READ_CALL_LIMIT = 65536`.
- Video planning capability bits (`FxVideoCaps`): `FX_FULL_READOUT` (`1<<0`), `FX_FRAME_LEASE` (`1<<1`), `FX_MODE_TRANSACTION` (`1<<2`), `FX_ENCODER_3_2` (`1<<3`), `FX_STORAGE_HANDOFF` (`1<<4`), `FX_RESTORE_MODE` (`1<<5`), `FX_THERMAL_LIMITS` (`1<<6`), `FX_BUFFER_OWNERSHIP` (`1<<7`), `FX_VIDEO_REQUIRED` (`0xff`).

### SDK Capability Bits (`include/fenestra_services.h`)

| Bit | Hex | Constant | Scope |
| ---: | --- | --- | --- |
| `16` | `0x010000` | `FX_SDK_QUERY` | Runtime query, logs, events, lifecycle |
| `17` | `0x020000` | `FX_SDK_MEMORY` | Module memory regions and transactional patches |
| `18` | `0x040000` | `FX_SDK_FILES` | Card file and directory services |
| `19` | `0x080000` | `FX_SDK_NATIVE` | Native bindings, hooks, MMU, critical calls, NOR redirects (classifies module as early-boot Phase A) |
| `20` | `0x100000` | `FX_SDK_MENU` | Native menu pages and `FxUiControl` UI graph |
| `21` | `0x200000` | `FX_SDK_BINDING` | Named platform bindings (`core.*`, `camera.*`, `card.files`, `rtos.*`) |
| `22` | `0x400000` | `FX_SDK_SIMD` | Full `Q0..Q31` / `FPCR` / `FPSR` EL0 continuation (required or optional) |
| — | `0x7f0000` | `FX_SDK_CAPS` | Aggregate 1.x SDK capability mask (`FX_SDK_QUERY..FX_SDK_SIMD`) |

## Complete SDK Header, Function, and Struct Index (64 / 64 Public Headers)

Every header listed in `PUBLIC_SDK_HEADERS` (`host/export_sdk.py`) is exported into standalone SDK bundles without firmware dependencies.

### fenestra.h

Source: [fenestra.h](../include/fenestra.h)

- Constants & enums: `FX_ABI`, `FX_MAX_LEASES`, `FX_CARD_LIMIT`, `FX_READ_CALL_LIMIT`, `FxResult` (`FX_OK`..`FX_INTERRUPTED`), `FxPhase` (`FX_BYPASS`..`FX_PANIC`), `FX_FULL_READOUT`..`FX_VIDEO_REQUIRED`
- Structs: `FxFault`, `FxLease`, `FxRuntime`, `FxCardIO`, `FxCardReceipt`, `FxVideoCaps`, `FxVideoRequest`, `FxVideoPlan`
- Functions: `fx_init`, `fx_begin`, `fx_prepared`, `fx_publish`, `fx_acquire`, `fx_release`, `fx_disable`, `fx_confirm_quiesced`, `fx_heartbeat`, `fx_execution_idle`, `fx_execution_resume`, `fx_poll`, `fx_panic`, `fx_reject`, `fx_release_allowed`, `fx_sha256`, `fx_card_read`, `fx_card_read_unpinned`

### fenestra_accounting.h

Source: [fenestra_accounting.h](../include/fenestra_accounting.h)

- Constants & enums: `FX_ACCOUNT_METADATA_BUDGET`, `FX_ACCOUNT_QUERY`, `FX_ACCOUNT_ENUM`, `FX_ACCOUNT_MANAGED`, `FX_ACCOUNT_EXTERNAL`, `FX_ACCOUNT_PARTIAL`, `FX_ACCOUNT_APPROXIMATE`, `FX_ACCOUNT_METADATA_FAILED`, `FX_ACCOUNT_INVALID`
- Structs: `FxAccountInfo`, `FxAccountRow`, `FxAccountRowInfo`, `FxAccountState`
- Functions: `fx_account_init`, `fx_account_destroy`, `fx_account_register_static`, `fx_account_acquire`, `fx_account_release`, `fx_account_retain`, `fx_account_unretain`, `fx_account_get`, `fx_account_next`, `fx_account_info`, `fx_account_observer`

### fenestra_accounting_sdk.h

Source: [fenestra_accounting_sdk.h](../include/fenestra_accounting_sdk.h)

- `fx_sdk_account`

### fenestra_allocation_observer.h

Source: [fenestra_allocation_observer.h](../include/fenestra_allocation_observer.h)

- Enums: `FX_ALLOC_REQUESTED`, `FX_ALLOC_PUBLISHED`, `FX_ALLOC_FREE_PENDING`, `FX_ALLOC_FREE_PUBLISHED`, `FX_ALLOC_UNTRACKED`
- Structs & functions: `FxAllocationObserver`, `FxRetainedAccount`, `fx_allocation_observe`, `fx_retained_account`

### fenestra_api.h

Source: [fenestra_api.h](../include/fenestra_api.h)

- Base module entry descriptor & entrypoint typedef: `FxModuleServices`, `FxModuleEntry`

### fenestra_async.h

Source: [fenestra_async.h](../include/fenestra_async.h)

- `FxSdkCommand`, `FxSdkBatch`, `fx_sdk_batch_step`, `fx_sdk_batch_cancel`

### fenestra_audio.h

Source: [fenestra_audio.h](../include/fenestra_audio.h) *(standalone module-side library `src/audio.c`)*

- Structs: `FxAudioInfo`, `FxAudioFormat`, `FxAudioOpen`, `FxAudioStatus`, `FxAudioControl`, `FxAudioDriver`, `FxAudioDevice`
- Functions: `fx_audio_provider`, `fx_audio_sample_bytes`

### fenestra_binding_store.h

Source: [fenestra_binding_store.h](../include/fenestra_binding_store.h)

- Constants: `FX_BINDING_CHUNK`, `FX_BINDING_DIRECTORY`, `FX_BINDING_IDENTITIES`, `FX_BINDING_INLINE_DECLARATIONS`, `FX_BINDING_INLINE_LEASES`, `FX_BINDING_METADATA_BUDGET`
- Structs: `FxNamedBinding`, `FxBindingDeclaration`, `FxBindingDeclarationBlock`, `FxBindingDeclarationDirectory`, `FxBindingDeclarationLeaf`, `FxBindingLease`, `FxBindingSlot`, `FxBindingStore`
- Functions: `fx_binding_store_init`, `fx_binding_store_destroy`, `fx_binding_store_declare`, `fx_binding_store_declaration`, `fx_binding_store_find`, `fx_binding_store_existing`, `fx_binding_store_lease`, `fx_binding_store_lease_at`, `fx_binding_store_take`, `fx_binding_store_release`

### fenestra_bus_sdk.h

Source: [fenestra_bus_sdk.h](../include/fenestra_bus_sdk.h)

- `fx_sdk_bus_query`, `fx_sdk_bus_enum`, `fx_sdk_bus_capacity`, `fx_sdk_bus_reserve`, `fx_sdk_bus_named`, `fx_sdk_bus_send`, `fx_sdk_bus_poll`, `fx_sdk_bus_remove`

### fenestra_canvas.h

Source: [fenestra_canvas.h](../include/fenestra_canvas.h)

- Struct & macros: `FxCanvas`, `FX_G7`
- Inline software pixel-buffer helpers: `fx_canvas_valid`, `fx_yyuv`, `fx_clear`, `fx_rect`, `fx_glyph`, `fx_text`, `fx_byte`, `fx_char`

### fenestra_capacity.h

Source: [fenestra_capacity.h](../include/fenestra_capacity.h)

- Constants & enums: `FX_CAPACITY_METADATA_BUDGET`, `FX_CAPACITY_QUERY`, `FX_CAPACITY_VIEW`, `FX_CAPACITY_KNOWN_LIMIT`, `FX_CAPACITY_PARTIAL`, `FX_CAPACITY_APPROXIMATE`, `FX_CAPACITY_METADATA_FAILED`, `FX_CAPACITY_INVALID`
- Structs: `FxCapacityClaim`, `FxCapacityDomain`, `FxCapacityInfo`, `FxCapacityRegistry`, `FxCapacityRequest`, `FxCapacityWatch`
- Functions: `fx_capacity_init`, `fx_capacity_destroy`, `fx_capacity_register`, `fx_capacity_seed`, `fx_capacity_find`, `fx_capacity_card_domain_name`, `fx_capacity_find_card_domain`, `fx_capacity_acquire`, `fx_capacity_retain`, `fx_capacity_release`, `fx_capacity_publish`, `fx_capacity_failed`, `fx_capacity_file_open`, `fx_capacity_info`, `fx_capacity_resource`, `fx_native_capacity_registry`

### fenestra_capture.h

Source: [fenestra_capture.h](../include/fenestra_capture.h) *(standalone module-side helper `src/capture_profile.c` — exported for `.wlm` modules only, NOT compiled into Core `BOOT.BIN`)*

- `FxCaptureSize`, `FxCaptureRect`, `FxCaptureProfile` (`FX_CAPTURE_ABI = 1`, `FX_CAPTURE_CODEC_R3D..H264`)
- `fx_capture_codec_is_raw`, `fx_capture_profile_check`

### fenestra_critical.h

Source: [fenestra_critical.h](../include/fenestra_critical.h)

- `FX_CRITICAL_QUERY`, `FxCriticalCall`, `FxCriticalInfo`

### fenestra_critical_sdk.h

Source: [fenestra_critical_sdk.h](../include/fenestra_critical_sdk.h)

- `fx_sdk_critical_call`

### fenestra_document_sdk.h

Source: [fenestra_document_sdk.h](../include/fenestra_document_sdk.h)

- `fx_sdk_document`

### fenestra_events.h

Source: [fenestra_events.h](../include/fenestra_events.h)

- Enums & structs: `FX_EVENT_QUERY`, `FX_EVENT_ANY`, `FX_EVENT_ALL`, `FX_EVENT_CLEAR_MATCH`, `FX_EVENT_CLEAR_ALL`, `FxEventInfo`, `FxEventRequest`
- Function: `fx_native_event_signal`

### fenestra_events_sdk.h

Source: [fenestra_events_sdk.h](../include/fenestra_events_sdk.h)

- `fx_sdk_event`

### fenestra_extensions.h

Source: [fenestra_extensions.h](../include/fenestra_extensions.h)

- Constants: `FX_PROVIDER_ABI`, `FX_LOG_TEXT` (`256`), `FX_LOG_DEFAULT_CAPACITY` (`256`), `FX_LOG_MIN_CAPACITY` (`16`), `FX_LOG_MAX_CAPACITY` (`4096`)
- Structs: `FxExtensionDomain`, `FxModuleSelfInfo`, `FxProviderClient`, `FxProviderDeclaration`, `FxProviderInfo`, `FxProviderLookup`, `FxProviderRequest`, `FxProviderCall`, `FxStreamRegistration`, `FxStreamInfo`, `FxTimerRequest`, `FxTimerInfo`, `FxLogInfo`, `FxLogRecord`, `FxLogWrite`
- Functions: `fx_extensions_create`, `fx_extensions_pulse`, `fx_extensions_resource`, `fx_extensions_stop`, `fx_extensions_stream`, `fx_native_extensions`, `fx_provider_publish`, `fx_provider_remove`, `fx_provider_lookup`, `fx_provider_call`

### fenestra_extensions_sdk.h

Source: [fenestra_extensions_sdk.h](../include/fenestra_extensions_sdk.h)

- `fx_sdk_provider_find`, `fx_sdk_provider_call`, `fx_sdk_stream_register`, `fx_sdk_log_write`, `fx_sdk_timer_arm`

### fenestra_file_sdk.h

Source: [fenestra_file_sdk.h](../include/fenestra_file_sdk.h)

- `fx_sdk_file_seek`, `fx_sdk_file_tell`

### fenestra_frame_broker.h

Source: [fenestra_frame_broker.h](../include/fenestra_frame_broker.h) *(standalone module-side library `src/frame_broker.c`; `FX_FRAME_BROKER_ABI = 2`)*

- `FxFrameDescriptor` (`56 B`), `FxFrameSlot` (`384 B`), `FxFrameConsumer` (`64 B`), `FxFrameLease` (`96 B`), `FxFrameBroker` (`25,728 B`)
- `fx_frame_broker_init`, `fx_frame_broker_subscribe`, `fx_frame_broker_unsubscribe`, `fx_frame_broker_publish`, `fx_frame_broker_acquire`, `fx_frame_broker_release`, `fx_frame_broker_close`, `fx_frame_broker_quiesced`

### fenestra_hud.h

Source: [fenestra_hud.h](../include/fenestra_hud.h) *(standalone module-side library `src/hud.c`; `FX_HUD_ABI = 1`)*

- `FxHudWidget`, `FxHudDocument`, `FxHudInput`, `FxHudAction`
- `fx_hud_init`, `fx_hud_clear`, `fx_hud_set_background`, `fx_hud_upsert`, `fx_hud_remove`, `fx_hud_set_visible`, `fx_hud_set_focus`, `fx_hud_compile`, `fx_hud_compile_ex`, `fx_hud_handle_input`

### fenestra_manifest.h

Source: [fenestra_manifest.h](../include/fenestra_manifest.h) *(`FX_MANIFEST_ABI = 1`, `fenestra.module-manifest/v1`)*

- `FxModuleIdentityRecord` (`200 B`), `FxModuleDependencyStatus` (`216 B`), `FX_DEP_OK`..`FX_DEP_OPTIONAL_ABSENT`, `FX_DEP_FLAG_*`

### fenestra_mapping.h

Source: [fenestra_mapping.h](../include/fenestra_mapping.h)

- Constants & enums: `FX_MAPPING_MAX_BYTES`, `FX_MAPPING_ROOT_ALL`, `FX_MAPPING_ALL_ROOTS`, `FX_MAPPING_QUERY`
- Structs: `FxMappingInfo`, `FxMappingLockStatus`, `FxMappingRequest`, `FxMappingRootRequest`, `FxMappingLockedRequest`

### fenestra_mapping_sdk.h

Source: [fenestra_mapping_sdk.h](../include/fenestra_mapping_sdk.h)

- `fx_sdk_mapping`, `fx_sdk_mapping_root`, `fx_sdk_mapping_locked`

### fenestra_memory.h

Source: [fenestra_memory.h](../include/fenestra_memory.h) *(standalone module-side library `src/memory.c`)*

- `fx_memcpy`, `fx_memmove`, `fx_memset`, `fx_memcmp`, `fx_ram_copy`, `fx_ram_zero`, `fx_ram_equal`

### fenestra_mmu_context.h

Source: [fenestra_mmu_context.h](../include/fenestra_mmu_context.h)

- `FxNativeMmuContext`, `fx_native_mmu_view_pages`

### fenestra_mmu_sdk.h

Source: [fenestra_mmu_sdk.h](../include/fenestra_mmu_sdk.h)

- Structs & functions: `FxMmuArenaLayout`, `fx_mmu_arena_layout`, `fx_mmu_context_prepare`, `fx_sdk_mmu_context_write`, `fx_sdk_mmu_map`, `fx_sdk_mmu_protect`, `fx_sdk_mmu_unmap`, `fx_sdk_mmu_query`

### fenestra_module.h

Source: [fenestra_module.h](../include/fenestra_module.h)

- Header & limit constants: `FX_MODULE_HEADER` (`128`), `FX_MODULE_HEADER_EXT_MIN` (`144`), `FX_MODULE_HEADER_EXT_SCHED` (`152`), `FX_MODULE_HEADER_EXT_INIT` (`160`), `FX_MODULE_HEADER_MAX` (`256`), `FX_MODULE_HEADER_FLAG_INIT_ARRAY`, `FX_MODULE_HEADER_FLAG_SCHEDULE`, `FX_MODULE_HEADER_FLAG_KNOWN_MANDATORY`, `FX_MODULE_HEADER_FLAG_MANDATORY_MASK`, `FX_MODULE_INIT_ARRAY_MAX` (`1024`), `FX_MODULE_PERIOD_DEFAULT`/`MIN`/`MAX` (`33`/`8`/`5000`), `FX_MODULE_BUDGET_DEFAULT`/`MIN`/`MAX` (`100`/`10`/`2000`), `FX_MODULE_SEGMENTS` (`64`), `FX_MODULE_RELOCATIONS` (`262144`), `FX_MODULE_MEMORY_LIMIT` (`64 MiB`), `FX_NATIVE_MODULE_PACKAGE_LIMIT` (`64 MiB`), `FX_RESIDENT_IMAGE_LIMIT` (`128 MiB`), `FX_MODULE_STACK_DEFAULT` (`65536`), `FX_MODULE_NATIVE_STACK_MIN` (`32768`), `FX_MODULE_USER_STACK_MIN` (`4096`), `FX_MODULE_STACK_MAX` (`8 MiB`), `FX_MODULE_ENTRY_LEGACY`/`SERVICES`/`NATIVE` (`0`/`1`/`2`), `FX_MODULE_PORTABLE_IDENTITY_INIT`, `FX_READ`/`FX_WRITE`/`FX_EXECUTE`/`FX_SEG_NOR_DECL`
- Structs & functions: `FxModuleStacks`, `FxSegment`, `FxModule`, `fx_module_stacks_valid`, `fx_module_header_entry`, `fx_module_run_init_array`, `fx_module_is_foreign_target`, `fx_module_preflight_header`, `fx_module_preflight_metadata`, `fx_module_inspect`, `fx_module_inspect_digest`, `fx_module_load_inspected`, `fx_module_prepare`

### fenestra_module_bus.h

Source: [fenestra_module_bus.h](../include/fenestra_module_bus.h)

- Constants: `FX_BUS_BUDGET`, `FX_BUS_BYTES`, `FX_BUS_DEFAULT_QUEUE`, `FX_BUS_MSG_BULK`, `FX_BUS_PUBLISH`
- Structs & functions: `FxModuleBus`, `FxModuleBusInfo`, `FxModuleEndpoint`, `FxEndpointInfo`, `FxEndpointRequest`, `FxBusQueueRequest`, `FxBusCapacity`, `FxBusEndpointCapacity`, `FxModuleMessage`, `FxBusBulkMessage`, `fx_module_bus_init`, `fx_module_bus_destroy`, `fx_module_bus_memory`, `fx_module_bus_call`, `fx_module_bus_stop`, `fx_native_module_bus`

### fenestra_module_index.h

Source: [fenestra_module_index.h](../include/fenestra_module_index.h)

- Constants: `FX_MODULE_ID_BYTES` (`32`), `FX_MODULE_FILE_BYTES` (`64`), `FX_MODULE_INDEX_BUDGET`
- Structs & functions: `FxIndexMemory`, `FxModuleIndex`, `fx_module_index_init`, `fx_module_index_destroy`, `fx_module_index_account`, `fx_module_index_reserve`, `fx_module_index_add`, `fx_module_index_find`, `fx_module_index_rehash`, `fx_module_index_retain`, `fx_module_index_shrink`

### fenestra_module_lifecycle.h

Source: [fenestra_module_lifecycle.h](../include/fenestra_module_lifecycle.h)

- `FX_MODULE_NATIVE_STACK_DEFAULT` (`32,768`), `FX_MODULE_NATIVE_STACK_COMPACT_MIN` (`16,384`)
- `FX_MODULE_HEADER_EXT_LIFECYCLE` (`168`), `FX_MODULE_HEADER_FLAG_LIFECYCLE` (`1u << 18`)
- `FX_MODULE_TIER_RESIDENT` (`0`), `FX_MODULE_TIER_ONESHOT` (`1`), `FX_MODULE_TIER_ON_DEMAND` (`2`), `FX_MODULE_TIER_DORMANT` (`3`)
- `FX_TRIGGER_MENU_OPEN`, `FX_TRIGGER_PHOTO_MODE`, `FX_TRIGGER_VIDEO_MODE`, `FX_TRIGGER_USB_CONNECTED`, `FX_TRIGGER_LIVE_VIEW` (`FX_TRIGGER_KNOWN_MASK = 0x1f`)
- `fx_module_stacks_valid_v6`, `fx_module_header_lifecycle`, `fx_module_classify_boot_flags` (`FX_INDEX_CACHE_FLAG_EARLY`, `FX_INDEX_CACHE_FLAGS_KNOWN`)
- `FxIndexCacheHeader` (`64 B`, `FX_INDEX_CACHE_MAGIC = 0x43495846`, `FX_INDEX_CACHE_VERSION = 2`, `FX_INDEX_CACHE_MAX = 128`), `FxIndexCacheEntry` (`152 B`), `fx_index_cache_fingerprint`, `fx_index_cache_encode`, `fx_index_cache_decode`, `fx_index_cache_find`
- `fx_resident_reclaim_eligible`, `fx_resident_reclaim` (operates on opaque `FxResident` and `FxHookRegistry`)

### fenestra_mutex_sdk.h

Source: [fenestra_mutex_sdk.h](../include/fenestra_mutex_sdk.h)

- Struct & functions: `FxMutexConfig`, `fx_sdk_mutex_config`, `fx_sdk_mutex_create`, `fx_sdk_mutex_call`

### fenestra_native_call.h

Source: [fenestra_native_call.h](../include/fenestra_native_call.h)

- `FxNativeCallFrame` (`560 B`, `FX_NATIVE_STACK_BYTES = 256`, `FX_NATIVE_EXT_STACK_MAX = 4096`)
- `fx_native_call_frame_check`, `fx_native_call_ext_check`, `fx_native_aapcs64`, `fx_native_aapcs64_ext`

### fenestra_native_hook.h

Source: [fenestra_native_hook.h](../include/fenestra_native_hook.h)

- Struct & functions: `FxNativePointerHook`, `fx_native_hook_pointer`, `fx_native_hook_restore`

### fenestra_native_mapping.h

Source: [fenestra_native_mapping.h](../include/fenestra_native_mapping.h)

- `FxNativeMappingLease`, `FxNativeMappingRegistry`, `fx_native_mappings`

### fenestra_native_sdk.h

Source: [fenestra_native_sdk.h](../include/fenestra_native_sdk.h)

- `fx_native_request`, `fx_native_ui_put`

### fenestra_nor.h

Source: [fenestra_nor.h](../include/fenestra_nor.h)

- Structs: `FxNorWindow`, `FxNorAccess`, `FxNorGeometry`, `FxNorGuard`, `FxNorFragment`, `FxNorView`, `FxNorSnapshot`, `FxNorReadLease`, `FxNorStore`, `FxNorImage`
- Functions: `fx_nor_guarded_words`, `fx_nor_window_read`, `fx_nor_view_init`, `fx_nor_view_apply`, `fx_nor_view_read`, `fx_nor_store_init`, `fx_nor_store_open`, `fx_nor_store_publish`, `fx_nor_store_collect`, `fx_nor_store_close`, `fx_nor_image_begin`, `fx_nor_image_step`, `fx_nor_image_finish`, `fx_nor_image_cancel`, `fx_nor_image_borrow`, `fx_nor_lease_read`, `fx_nor_lease_apply`

### fenestra_nor_file.h

Source: [fenestra_nor_file.h](../include/fenestra_nor_file.h) *(`FNOR` v1/v2 & `FND1` v1 wire formats)*

- `FxNorFileHeader` (`96 B`, `"FNOR"`), `FxNorTargetEntry` (`64 B`), `FxNorManifestEntry` (`64 B`)
- `FxNorDeclHeader` (`16 B`, `"FND1"`), `FxNorDeclEntry` (`168 B`)
- `FX_NOR_FILE_FLAG_MULTI_TARGET`, `FX_NOR_ENTRY_HAS_ORIG_SHA`, `FX_NOR_ENTRY_LIVE_DATA`, `FX_NOR_DECL_HAS_SHA256`, `FX_NOR_DECL_OPTIONAL`
- Path helpers: `fx_path_is_windows_reserved`, `fx_nor_decl_native_path`, `fx_nor_decl_native_path_drive`

### fenestra_nor_redirect.h

Source: [fenestra_nor_redirect.h](../include/fenestra_nor_redirect.h) *(`camera.nor.redirect/v1` wire ABI)*

- `FX_NOR_REDIRECT_QUERY`..`FX_NOR_REDIRECT_DESCRIBE_OVERLAY` (`0..13`)
- `FX_NOR_REDIRECT_CODE`, `FX_NOR_REDIRECT_SNOR_USER`, `FX_NOR_REDIRECT_LIVE_DATA`
- `FxNorRedirectSpec` (`96 B`), `FxNorRedirectFeed`, `FxNorRedirectIndex` (`8 B`), `FxNorRedirectDescription` (`24 B`), `FxNorRedirectCodeInfo` (`24 B`), `FxNorRedirectInfo`, `FxNorRedirectStatus` (`32 B`), `FxNorRedirectOverlayInfo` (`48 B`)

### fenestra_nor_sdk.h

Source: [fenestra_nor_sdk.h](../include/fenestra_nor_sdk.h)

- `FxNorRead`, `FxNorInfo`, `FxNorWindow` (`48 B`), `FxNorApi` (`160 B`), `FxNorNative` (`camera.nor/v1`, `camera.nor.window/v1`, `camera.nor.api/v1`)
- `fx_native_nor_resource`, `fx_native_nor_read_words`, `fx_native_nor_bulk_read`

### fenestra_overlay.h

Source: [fenestra_overlay.h](../include/fenestra_overlay.h)

- Constants: `FX_OVERLAY_ABI`, `FX_OVERLAY_CHUNK`, `FX_OVERLAY_HANDLES`, `FX_OVERLAY_HASH_STEP`, `FX_OVERLAY_OBJECT_LIMIT`, `FX_OVERLAY_TARGETS`, `FX_OVERLAY_VERSIONS`, `FX_OVERLAY_MODEL`, `FX_OVERLAY_SAME_SIZE`
- Structs & functions: `FxOverlay`, `FxOverlayActor`, `FxOverlayAllocation`, `FxOverlayHandle`, `FxOverlayMemory`, `FxOverlayPolicy`, `FxOverlayTarget`, `FxOverlayTargetSpec`, `FxOverlayVersion`, `fx_overlay_init`, `fx_overlay_register`, `fx_overlay_begin`, `fx_overlay_feed`, `fx_overlay_seal`, `fx_overlay_publish`, `fx_overlay_restore`, `fx_overlay_activate`, `fx_overlay_open`, `fx_overlay_read`, `fx_overlay_seek`, `fx_overlay_view`, `fx_overlay_close`, `fx_overlay_drain`, `fx_overlay_collect`, `fx_overlay_abort`, `fx_overlay_stop`, `fx_overlay_panic`

### fenestra_overlay_ranges.h

Source: [fenestra_overlay_ranges.h](../include/fenestra_overlay_ranges.h) *(standalone module-side library `src/overlay_ranges.c`)*

- Constants: `FX_RANGE_HEADER_BYTES`, `FX_RANGE_VERSION_BYTES`, `FX_RANGE_SEGMENT_BYTES`, `FX_RANGE_V2_HEADER_BYTES`, `FX_RANGE_V2_VERSION_BYTES`, `FX_RANGE_V2_SEGMENT_BYTES`, `FX_RANGE_VERIFY_STEP`
- Structs & functions (`FNR1` 32-bit & `FNR2` 64-bit): `FxOverlayRangeIO`, `FxOverlayRangeOriginal`, `FxOverlayRangeOriginal64`, `FxOverlayRangeRegion`, `FxOverlayRangeRegion64`, `FxOverlayRangeView`, `fx_overlay_ranges_init`, `fx_overlay_ranges_init64`, `fx_overlay_ranges_init_io`, `fx_overlay_ranges_init_io64`, `fx_overlay_ranges_verify`, `fx_overlay_ranges_verify_io`, `fx_overlay_ranges_region`, `fx_overlay_ranges_region64`, `fx_overlay_ranges_fragment`, `fx_overlay_ranges_fragment64`, `fx_overlay_ranges_read`, `fx_overlay_ranges_read64`

### fenestra_platform.h

Source: [fenestra_platform.h](../include/fenestra_platform.h)

- Constants & opcodes: `FX_PLATFORM_ABI`, `FX_PLATFORM_MAX_BINDINGS` (`4096`), `FX_S_PLATFORM` (`22`), `FX_S_UI` (`23`), `FX_S_LIFECYCLE` (`24`), `FX_BIND_*`, `FX_CALL_*`, `FX_RESOURCE_*`, `FX_MODULE_APP/EXTENSION/SERVICE`, `FX_OWNER_*`, `FX_LIFE_*`, `FX_UI_*`, `FX_INPUT_*`
- Structs: `FxPlatformInfo` (`144 B`), `FxBindingInfo` (`120 B`), `FxBindingCapacity`, `FxUiInfo` (`32 B`), `FxUiStatus`, `FxUiFocus` (`32 B`), `FxUiControl` (`672 B`, `FX_UI_CONTROL_ABI = 2`; deprecated typedef alias `FxUiControlV2`), `FxUiControlExt`, `FxUiControlStore`, `FxUiOptionRequest` (`144 B`), `FxUiEvent`, `FxUiTextEvent` (`152 B`), `FxUiQueueInfo` (`48 B`), `FxUiControlCapacity` (`64 B`), `FxOwnerUi`, `FxPlatformIO`, `FxPlatform`, `FxPlatformOwner`, `FxProviderContext`
- Functions: `fx_platform_init`, `fx_platform_bind_module`, `fx_platform_prepare_native`, `fx_platform_open_binding`, `fx_platform_binding`, `fx_platform_find`, `fx_platform_dispatch`, `fx_platform_invoke_native`, `fx_platform_module_range`, `fx_platform_module_transfer`, `fx_platform_account_observer`, `fx_platform_retain_context`, `fx_platform_notify`, `fx_platform_notify_locked`, `fx_platform_wake`, `fx_platform_stop`, `fx_platform_ui_changed`, `fx_platform_ui_stamp`, `fx_owner_latch_fault`, `fx_ui_get_control_v2`, `fx_ui_get_label_text`, `fx_ui_get_option_text`, `fx_ui_page_index`, `fx_ui_page_slot`, `fx_ui_page_reference`, `fx_ui_reference`, `fx_ui_presence`, `fx_ui_project_page`, `fx_ui_retired_parent_slot`, `fx_ui_focus_open`, `fx_ui_focus_read`, `fx_ui_focus_close`, `fx_ui_observed_active`, `fx_ui_route`, `fx_ui_route_observed`, `fx_ui_route_text_observed`, `fx_ui_poll_event`, `fx_ui_poll_message`, `fx_ui_defer_cancel`, `fx_ui_snapshot`, `fx_ui_snapshot_range`, `fx_ui_snapshot_selected`, `fx_ui_snapshot_layout`, `fx_ui_snapshot_layout_u16`, `fx_ui_snapshot_versioned`

### fenestra_records.h

Source: [fenestra_records.h](../include/fenestra_records.h) *(standalone module-side library `src/records.c`)*

- `FX_RECORD_BYTES`, `FX_RECORD_EDITS`, `FxRecordEdit`, `FxRecordProgram`, `fx_record_check`, `fx_record_apply`

### fenestra_resident.h

Source: [fenestra_resident.h](../include/fenestra_resident.h)

- Constants & structs: `FX_RESIDENT_ABI`, `FX_NATIVE_EXPORTS_V1_BYTES` (`32`), `FX_NATIVE_EXPORTS_FLAG_MANDATORY_MASK`, phases (`FX_RESIDENT_EMPTY`, `FX_RESIDENT_LOADING`, `FX_RESIDENT_RUNNING`, `FX_RESIDENT_STOPPING`, `FX_RESIDENT_STOPPED`, `FX_RESIDENT_FAULT`), notifications (`FX_RESIDENT_SHUTDOWN`, `FX_RESIDENT_PANIC`), `FxNativeBootstrap` (`128 B`), `FxNativeExports`, `FxNativeModuleEntry`, `FxResident`, `FxResidentHost`
- Functions: `fx_native_resident_host`, `fx_native_resident_protect`, `fx_resident_start`, `fx_resident_step`, `fx_resident_phase`, `fx_resident_owner`, `fx_resident_identity`, `fx_resident_error`, `fx_resident_detail`, `fx_resident_poll`, `fx_resident_request_stop`, `fx_resident_request_stop_edge`, `fx_platform_destroy`

### fenestra_resources.h

Source: [fenestra_resources.h](../include/fenestra_resources.h)

- Constants & enums: `FX_FILE_PATH_BYTES`, `FX_FILE_OPEN`, `FX_FILE_SEEK`, `FX_HOOK_TICK`, `FX_MEMORY_ALLOCATE`, `FX_MEMORY_COPY_ALLOCATE`, `FX_MEMORY_FROM_MODULE`
- Structs & functions: `FxMemoryInfo`, `FxMemoryRequest`, `FxModuleMemoryRequest`, `FxMemoryCopyRequest`, `FxFileInfo`, `FxFileRequest`, `FxFileBufferRequest`, `FxFileModuleRequest`, `FxFilePathRequest`, `FxFileSeekRequest`, `FxFileDirectoryEntry`, `FxFileOriginalOpen`, `FxFileRename`, `FxFileRenameExt`, `fx_native_resource`, `fx_platform_pulse`

### fenestra_scene.h

Source: [fenestra_scene.h](../include/fenestra_scene.h)

- Constants & enums: `FX_SCENE_ABI` (`1`), `FX_SCENE_COMMANDS` (`4096`), `FX_SCENE_EXTENT` (`8192`), `FX_SCENE_DATA_BYTES` (`4 MiB`), `FX_SCENE_MAX_LAYERS` (`8`), `FX_SCENE_GLOBAL_PAGE` (`UINT32_MAX`), `FX_SCENE_CLEAR_TRANSPARENT` (`1`), `FX_SCENE_RGBA8` (`1`), `FX_SCENE_CAPACITY_PARTIAL` (`1`), `FX_SCENE_CAP_PAGE`/`GLOBAL`/`IMAGE`/`CAPACITY`/`ALPHA`/`TEXT_UTF8`/`MULTI_LAYER`, `FX_SCENE_CLEAR`/`GLYPH`/`RECT`/`IMAGE`/`TEXT_UTF8`, `FX_SCENE_QUERY`/`SUBMIT`/`HIDE`/`STATUS`/`CAPACITY`/`SET_ZORDER`
- Structs & functions: `FxSceneCommand`, `FxSceneImage`, `FxSceneText`, `FxScene`, `FxSceneSubmission`, `FxSceneImageSubmission`, `FxSceneInfo`, `FxSceneCapacity`, `FxSceneStore`, `fx_scene_init`, `fx_scene_validate`, `fx_scene_stage`, `fx_scene_stage_images`, `fx_scene_candidate`, `fx_scene_commit`

### fenestra_scene_sdk.h

Source: [fenestra_scene_sdk.h](../include/fenestra_scene_sdk.h)

- Command builders & submission helpers: `fx_scene_clear`, `fx_scene_glyph`, `fx_scene_rectangle`, `fx_scene_image`, `fx_sdk_scene_capacity`, `fx_sdk_scene_submit_images`, `fx_sdk_scene_submit`, `fx_sdk_scene_submit_global`

### fenestra_schedule.h

Source: [fenestra_schedule.h](../include/fenestra_schedule.h)

- `FX_SCHEDULE_QUERY`, `FxScheduleInfo`, `FxScheduleWait`

### fenestra_sdk.h

Source: [fenestra_sdk.h](../include/fenestra_sdk.h)

- Client state: `FxSdkClient`
- Core & binding calls: `fx_sdk_submit`, `fx_sdk_take`, `fx_sdk_platform`, `fx_sdk_open`, `fx_sdk_wait`, `fx_sdk_capacity`, `fx_sdk_open_instance`, `fx_sdk_declare`, `fx_sdk_call_frame`
- `fx_sdk_memory_allocate`, `fx_sdk_memory_release`, `fx_sdk_memory_module`
- `fx_sdk_ui`, `fx_sdk_ui_get`, `fx_sdk_ui_hide`, `fx_sdk_events`, `fx_sdk_ui_queue`, `fx_sdk_ui_control_capacity`, `fx_sdk_ui_move`, `fx_sdk_ui_remove`, `fx_sdk_ui_reorder`, `fx_sdk_ui_status`, `fx_sdk_event_revision`, `fx_sdk_text_event`, `fx_sdk_ui_query`, `fx_sdk_lifecycle`

### fenestra_semaphore_sdk.h

Source: [fenestra_semaphore_sdk.h](../include/fenestra_semaphore_sdk.h)

- Struct & functions: `FxSemaphoreConfig`, `fx_sdk_semaphore_config`, `fx_sdk_semaphore_create`, `fx_sdk_semaphore_call`

### fenestra_services.h

Source: [fenestra_services.h](../include/fenestra_services.h)

- Constants & enums: `FX_SERVICE_ABI` (`1`), `FX_SERVICE_BYTES` (`768`), `FX_SERVICE_EXCHANGE_BYTES`, `FX_SERVICE_REGIONS` (`8`), `FX_SERVICE_PATCHES` (`8`), `FX_SERVICE_PATCH_BYTES` (`64`), `FX_SERVICE_EVENTS` (`8`), `FX_MODULE_OWNER_LIMIT` (`65534`), `FX_SDK_QUERY`..`FX_SDK_SIMD`, `FX_SDK_CAPS`, `FX_S_QUERY`..`FX_S_PANIC`, `FX_EVENT_INIT`..`FX_EVENT_STOP`, `FX_REGION_READ/WRITE/PATCH`, `FX_DISCOVER_PREFLIGHT`, `FX_DISCOVER_ENUMERATE_ONLY`
- Structs & functions: `FxServiceRequest`, `FxServiceReply`, `FxServiceExchange`, `FxServiceModule`, `FxDiscoveredModule`, `FxModuleInventory`, `FxModuleDirectoryEntry`, `FxModuleDirectory`, `FxServiceRegion`, `FxServicePatch`, `FxServiceBackend`, `FxServiceOwner`, `fx_service_name`, `fx_module_directory_inspect`, `fx_module_directory_inspect_accounted`, `fx_modules_discover`, `fx_modules_discover_preflight`, `fx_modules_discover_accounted`, `fx_modules_discover_accounted_ex`, `fx_modules_apply_load_order`, `fx_modules_destroy`, `fx_service_init`, `fx_service_region`, `fx_service_event`, `fx_service_dispatch`, `fx_service_stop`, `fx_service_fault`, `fx_service_fault_poll`

### fenestra_sha256.h

Source: [fenestra_sha256.h](../include/fenestra_sha256.h) *(standalone module-side library `src/sha256.c`)*

- `FxSha256`, `fx_sha256_init`, `fx_sha256_update`, `fx_sha256_final`

### fenestra_slot_pool.h

Source: [fenestra_slot_pool.h](../include/fenestra_slot_pool.h)

- Constants: `FX_NATIVE_BUFFER_BUDGET`, `FX_NATIVE_BUFFER_MAX_BYTES`, `FX_NATIVE_RESOURCE_BUDGET`, `FX_SLOT_POOL_CHUNK`, `FX_SLOT_POOL_LIMIT`, `FX_SLOT_POOL_MAX_ITEM`
- Structs & functions: `FxSlotBudget`, `FxSlotPool`, `fx_slot_pool_init`, `fx_slot_pool_destroy`, `fx_slot_pool_limit`, `fx_slot_pool_take`, `fx_slot_pool_get`, `fx_slot_pool_at`, `fx_slot_pool_retain`, `fx_slot_pool_release`

### fenestra_stream.h

Source: [fenestra_stream.h](../include/fenestra_stream.h) *(standalone module-side library `src/stream.c`)*

- Structs: `FxStream`, `FxStreamFrame`, `FxStreamSpan`
- Functions: `fx_stream_layout`, `fx_stream_init`, `fx_stream_produce`, `fx_stream_commit`, `fx_stream_cancel`, `fx_stream_consume`, `fx_stream_release`
- `fx_stream_produce_bounded`, `fx_stream_commit_bounded`, `fx_stream_cancel_bounded`, `fx_stream_consume_bounded`, `fx_stream_release_bounded`
- `fx_stream_set_clock`, `fx_stream_close`, `fx_stream_quiesced`

### fenestra_tasks.h

Source: [fenestra_tasks.h](../include/fenestra_tasks.h)

- Constants: `FX_TASK_QUERY`, `FX_TASK_BUDGET`, `FX_TASK_CONTEXT_BYTES`, `FX_TASK_MAX_CONTEXTS` (`8`), `FX_TASK_SESSION_QUEUE`
- Structs & functions: `FxTaskCapacity`, `FxTaskContextSlot`, `FxTaskDomain`, `FxTaskInfo`, `FxTaskPost`, `FxTaskSession`, `FxTaskStatus`, `fx_tasks_resource`, `fx_native_tasks_resource`, `fx_tasks_attach`, `fx_tasks_capture`, `fx_tasks_register_context`, `fx_tasks_pending`, `fx_tasks_pending_context`, `fx_tasks_poll`, `fx_tasks_poll_context`, `fx_tasks_poll_background`

### fenestra_tasks_sdk.h

Source: [fenestra_tasks_sdk.h](../include/fenestra_tasks_sdk.h)

- `fx_sdk_task_post`, `fx_sdk_task`

### fenestra_time.h

Source: [fenestra_time.h](../include/fenestra_time.h)

- `fx_time_scale` (overflow-free 64-bit tick-to-nanosecond/microsecond scaling)

### fenestra_ui_document.h

Source: [fenestra_ui_document.h](../include/fenestra_ui_document.h)

- Constants: `FX_UI_DOCUMENT_BYTES`, `FX_UI_DOCUMENT_MAX_SLOTS`
- Structs & functions: `FxUiDocument`, `FxUiDocumentInfo`, `FxUiDocumentRequest`, `FxUiDocumentBufferRequest`, `fx_ui_document_resource`, `fx_ui_document_acquire`, `fx_ui_document_release`, `fx_ui_document_text`, `fx_ui_document_bytes`, `fx_ui_document_version`

### fenestra_ui_list_sdk.h

Source: [fenestra_ui_list_sdk.h](../include/fenestra_ui_list_sdk.h)

- Struct & functions: `FxUiListItem`, `fx_sdk_list_item`, `fx_sdk_list_published`, `fx_sdk_list_selected`

### fenestra_version.h

Source: [fenestra_version.h](../include/fenestra_version.h)

- `FX_VERSION_MAJOR`, `FX_VERSION_MINOR`, `FX_VERSION_PATCH`, `FX_VERSION_STRING`, `FX_RELEASE_TAG`, `FX_SDK_VERSION_AT_LEAST`

### fenestra_video_configuration.h

Source: [fenestra_video_configuration.h](../include/fenestra_video_configuration.h) *(standalone module-side library `src/video_configuration.c`)*

- Constants: `FX_VIDEO_BINDING_VERSION`, `FX_VIDEO_CONFIGURATION_ABI`, `FX_VIDEO_LEGACY_ABI`, `FX_VIDEO_MODES`, `FX_VIDEO_MAX_MODES` (`64`), `FX_VIDEO_RECORDS`
- Structs & functions: `FxVideoConfiguration`, `FxVideoConfigurationData`, `FxVideoConfigurationInfo`, `FxVideoConfigurationMode`, `fx_video_configuration_bytes`, `fx_video_configuration_check`

### fenestra_video_sdk.h

Source: [fenestra_video_sdk.h](../include/fenestra_video_sdk.h)

- `fx_sdk_video_query`, `fx_sdk_video_begin`, `fx_sdk_video_header`, `fx_sdk_video_mode`, `fx_sdk_video_commit`

## Profile native function names (all 5 targets)

Exact native function binding matrix verified against `targets/*.json` (`zr-c110`: `86`, `zr-c200`: `86`, `z9-c532`: `85`, `z9-c533`: `85`, `z63-c201`: `80`). Composite services such as `camera.display.scene` are registered by the shared Core runtime.

| Name | `zr-c110` | `zr-c200` | `z9-c532` | `z9-c533` | `z63-c201` |
| --- | --- | --- | --- | --- | --- |
| `camera.card.close` | Available | Available | Available | Available | Available |
| `camera.card.directory.close` | Available | Available | Available | Available | Available |
| `camera.card.directory.next` | Available | Available | Available | Available | Available |
| `camera.card.directory.open` | Available | Available | Available | Available | Available |
| `camera.card.open` | Available | Available | Available | Available | Available |
| `camera.card.read` | Available | Available | Available | Available | Available |
| `camera.card.rename` | Available | Available | Available | Available | Available |
| `camera.card.seek64` | Available | Available | Available | Available | Available |
| `camera.card.write` | Available | Available | Available | Available | Available |
| `camera.menu.page.get` | Available | Available | Available | Available | Available |
| `camera.menu.text.get` | Available | Available | Available | Available | Available |
| `camera.sensor.cold-init` | Available | Available | Available | Available | Not registered |
| `camera.sensor.power` | Available | Available | Available | Available | Not registered |
| `camera.sensor.resource.set` | Available | Available | Available | Available | Not registered |
| `camera.sensor.spi.read` | Available | Available | Available | Available | Not registered |
| `camera.sensor.spi.write` | Available | Available | Available | Available | Not registered |
| `camera.ui.bounds.get` | Available | Available | Available | Available | Available |
| `camera.ui.bounds.set` | Available | Available | Available | Available | Available |
| `camera.ui.editor.delete-byte` | Available | Available | Available | Available | Available |
| `camera.ui.editor.hit` | Available | Available | Available | Available | Available |
| `camera.ui.editor.init` | Available | Available | Available | Available | Available |
| `camera.ui.editor.insert-byte` | Available | Available | Available | Available | Available |
| `camera.ui.editor.read` | Available | Available | Available | Available | Available |
| `camera.ui.text.align` | Available | Available | Available | Available | Available |
| `camera.ui.text.measure` | Available | Available | Available | Available | Available |
| `native.string.length` | Available | Available | Not registered | Not registered | Not registered |
| `rtos.context.is-irq` | Available | Available | Available | Available | Available |
| `rtos.event.clear-keep` | Available | Available | Available | Available | Available |
| `rtos.event.clear-keep-irq` | Available | Available | Available | Available | Available |
| `rtos.event.create` | Available | Available | Available | Available | Available |
| `rtos.event.delete` | Available | Available | Available | Available | Available |
| `rtos.event.set` | Available | Available | Available | Available | Available |
| `rtos.event.set-irq` | Available | Available | Available | Available | Available |
| `rtos.event.wait` | Available | Available | Available | Available | Available |
| `rtos.irq.affinity.get` | Available | Available | Available | Available | Available |
| `rtos.irq.affinity.set` | Available | Available | Available | Available | Available |
| `rtos.irq.disable` | Available | Available | Available | Available | Available |
| `rtos.irq.enable` | Available | Available | Available | Available | Available |
| `rtos.irq.limit` | Available | Available | Available | Available | Available |
| `rtos.irq.pending.clear` | Available | Available | Available | Available | Available |
| `rtos.irq.pending.is-set` | Available | Available | Available | Available | Available |
| `rtos.irq.pending.set` | Available | Available | Available | Available | Available |
| `rtos.irq.priority-levels` | Available | Available | Available | Available | Available |
| `rtos.irq.priority.get` | Available | Available | Available | Available | Available |
| `rtos.irq.priority.set` | Available | Available | Available | Available | Available |
| `rtos.irq.register` | Available | Available | Available | Available | Available |
| `rtos.irq.register-affinity` | Available | Available | Available | Available | Available |
| `rtos.irq.status` | Available | Available | Available | Available | Available |
| `rtos.irq.trigger.get` | Available | Available | Available | Available | Available |
| `rtos.irq.trigger.set` | Available | Available | Available | Available | Available |
| `rtos.irq.unregister` | Available | Available | Available | Available | Available |
| `rtos.memory.allocate` | Available | Available | Available | Available | Available |
| `rtos.memory.release` | Available | Available | Available | Available | Available |
| `rtos.mmu.attributes` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.attributes` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.map` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.protect` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.translate` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.unmap` | Available | Available | Available | Available | Available |
| `rtos.mmu.context.walk` | Available | Available | Available | Available | Available |
| `rtos.mmu.invalidate` | Available | Available | Available | Available | Available |
| `rtos.mmu.invalidate-all` | Available | Available | Available | Available | Available |
| `rtos.mmu.map` | Available | Available | Available | Available | Available |
| `rtos.mmu.mapped` | Available | Available | Available | Available | Available |
| `rtos.mmu.protect` | Available | Available | Available | Available | Available |
| `rtos.mmu.translate` | Available | Available | Available | Available | Available |
| `rtos.mmu.unmap` | Available | Available | Available | Available | Available |
| `rtos.mutex.create` | Available | Available | Available | Available | Available |
| `rtos.mutex.delete` | Available | Available | Available | Available | Available |
| `rtos.mutex.lock` | Available | Available | Available | Available | Available |
| `rtos.mutex.lock-timeout` | Available | Available | Available | Available | Available |
| `rtos.mutex.try-lock` | Available | Available | Available | Available | Available |
| `rtos.mutex.unlock` | Available | Available | Available | Available | Available |
| `rtos.semaphore.create` | Available | Available | Available | Available | Available |
| `rtos.semaphore.delete` | Available | Available | Available | Available | Available |
| `rtos.semaphore.poll` | Available | Available | Available | Available | Available |
| `rtos.semaphore.signal` | Available | Available | Available | Available | Available |
| `rtos.semaphore.signal-irq` | Available | Available | Available | Available | Available |
| `rtos.semaphore.wait` | Available | Available | Available | Available | Available |
| `rtos.semaphore.wait-timeout` | Available | Available | Available | Available | Available |
| `rtos.spinlock.init` | Available | Available | Available | Available | Available |
| `rtos.spinlock.try-lock` | Available | Available | Available | Available | Available |
| `rtos.spinlock.unlock` | Available | Available | Available | Available | Available |
| `rtos.task.create` | Available | Available | Available | Available | Available |
| `rtos.task.delay` | Available | Available | Available | Available | Available |
| `rtos.task.resume` | Available | Available | Available | Available | Available |

## Native firmware inputs

This index does not include original firmware instructions, table contents, or keys. Build-time original bytes come only from user-supplied firmware verified against its complete SHA-256.
