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

## SDK function and struct index

### fenestra_accounting_sdk.h

Source: [fenestra_accounting_sdk.h](../include/fenestra_accounting_sdk.h)

- `fx_sdk_account`

### fenestra_async.h

Source: [fenestra_async.h](../include/fenestra_async.h)

- `fx_sdk_batch_step`
- `fx_sdk_batch_cancel`

### fenestra_audio.h

Source: [fenestra_audio.h](../include/fenestra_audio.h) *(standalone module-side library `src/audio.c`)*

- `fx_audio_provider`
- `fx_audio_sample_bytes`

### fenestra_bus_sdk.h

Source: [fenestra_bus_sdk.h](../include/fenestra_bus_sdk.h)

- `fx_sdk_bus_query`
- `fx_sdk_bus_enum`
- `fx_sdk_bus_capacity`
- `fx_sdk_bus_reserve`
- `fx_sdk_bus_named`
- `fx_sdk_bus_send`
- `fx_sdk_bus_poll`
- `fx_sdk_bus_remove`

### fenestra_capture.h

Source: [fenestra_capture.h](../include/fenestra_capture.h) *(standalone module-side helper `src/capture_profile.c` — exported for `.wlm` modules only, NOT compiled into Core `BOOT.BIN`)*

- `FxCaptureSize`, `FxCaptureRect`, `FxCaptureProfile` (`FX_CAPTURE_ABI = 1`, `FX_CAPTURE_CODEC_R3D..H264`)
- `fx_capture_codec_is_raw`
- `fx_capture_profile_check`

### fenestra_critical_sdk.h

Source: [fenestra_critical_sdk.h](../include/fenestra_critical_sdk.h)

- `fx_sdk_critical_call`

### fenestra_document_sdk.h

Source: [fenestra_document_sdk.h](../include/fenestra_document_sdk.h)

- `fx_sdk_document`

### fenestra_events_sdk.h

Source: [fenestra_events_sdk.h](../include/fenestra_events_sdk.h)

- `fx_sdk_event`

### fenestra_extensions_sdk.h

Source: [fenestra_extensions_sdk.h](../include/fenestra_extensions_sdk.h)

- `fx_sdk_provider_find`
- `fx_sdk_provider_call`
- `fx_sdk_stream_register`
- `fx_sdk_log_write`
- `fx_sdk_timer_arm`

### fenestra_file_sdk.h

Source: [fenestra_file_sdk.h](../include/fenestra_file_sdk.h)

- `fx_sdk_file_seek`
- `fx_sdk_file_tell`

### fenestra_frame_broker.h

Source: [fenestra_frame_broker.h](../include/fenestra_frame_broker.h) *(standalone module-side library `src/frame_broker.c`; `FX_FRAME_BROKER_ABI = 2`)*

- `FxFrameDescriptor` (`56 B`), `FxFrameSlot` (`384 B`), `FxFrameConsumer` (`64 B`), `FxFrameLease` (`96 B`), `FxFrameBroker` (`25,728 B`)
- `fx_frame_broker_init`
- `fx_frame_broker_subscribe`
- `fx_frame_broker_unsubscribe`
- `fx_frame_broker_publish`
- `fx_frame_broker_acquire`
- `fx_frame_broker_release`
- `fx_frame_broker_close`
- `fx_frame_broker_quiesced`

### fenestra_hud.h

Source: [fenestra_hud.h](../include/fenestra_hud.h) *(standalone module-side library `src/hud.c`; `FX_HUD_ABI = 1`)*

- `FxHudWidget`, `FxHudDocument`, `FxHudInput`, `FxHudAction`
- `fx_hud_init`
- `fx_hud_clear`
- `fx_hud_set_background`
- `fx_hud_upsert`
- `fx_hud_remove`
- `fx_hud_set_visible`
- `fx_hud_set_focus`
- `fx_hud_compile`
- `fx_hud_compile_ex`
- `fx_hud_handle_input`

### fenestra_manifest.h

Source: [fenestra_manifest.h](../include/fenestra_manifest.h) *(`FX_MANIFEST_ABI = 1`, `fenestra.module-manifest/v1`)*

- `FxModuleIdentityRecord` (`200 B`)
- `FxModuleDependencyStatus` (`216 B`)
- `FX_DEP_OK`..`FX_DEP_OPTIONAL_ABSENT`, `FX_DEP_FLAG_*`

### fenestra_mapping_sdk.h

Source: [fenestra_mapping_sdk.h](../include/fenestra_mapping_sdk.h)

- `fx_sdk_mapping`
- `fx_sdk_mapping_root`
- `fx_sdk_mapping_locked`

### fenestra_mmu_sdk.h

Source: [fenestra_mmu_sdk.h](../include/fenestra_mmu_sdk.h)

- `fx_sdk_mmu_context_write`
- `fx_sdk_mmu_map`
- `fx_sdk_mmu_protect`
- `fx_sdk_mmu_unmap`
- `fx_sdk_mmu_query`

### fenestra_module_lifecycle.h

Source: [fenestra_module_lifecycle.h](../include/fenestra_module_lifecycle.h)

- `FX_MODULE_NATIVE_STACK_DEFAULT` (`32,768`), `FX_MODULE_NATIVE_STACK_COMPACT_MIN` (`16,384`)
- `FX_MODULE_HEADER_EXT_LIFECYCLE` (`168`), `FX_MODULE_HEADER_FLAG_LIFECYCLE` (`1u << 18`)
- `FX_MODULE_TIER_RESIDENT` (`0`), `ONESHOT` (`1`), `ON_DEMAND` (`2`), `DORMANT` (`3`)
- `FX_TRIGGER_MENU_OPEN`, `PHOTO_MODE`, `VIDEO_MODE`, `USB_CONNECTED`, `LIVE_VIEW` (`FX_TRIGGER_KNOWN_MASK = 0x1f`)
- `fx_module_stacks_valid_v6`, `fx_module_header_lifecycle`, `fx_module_classify_boot_flags` (`FX_INDEX_CACHE_FLAG_EARLY`)
- `FxIndexCacheHeader` (`64 B`, `"FXIC"`, `FX_INDEX_CACHE_VERSION = 2`), `FxIndexCacheEntry` (`152 B`), `fx_index_cache_fingerprint`, `fx_index_cache_encode`, `fx_index_cache_decode`, `fx_index_cache_find`
- `fx_resident_reclaim_eligible`, `fx_resident_reclaim`

### fenestra_mutex_sdk.h

Source: [fenestra_mutex_sdk.h](../include/fenestra_mutex_sdk.h)

- `fx_sdk_mutex_config`
- `fx_sdk_mutex_create`
- `fx_sdk_mutex_call`

### fenestra_native_call.h

Source: [fenestra_native_call.h](../include/fenestra_native_call.h)

- `FxNativeCallFrame` (`560 B`, `FX_NATIVE_STACK_BYTES = 256`, `FX_NATIVE_EXT_STACK_MAX = 4096`)
- `fx_native_call_frame_check`
- `fx_native_call_ext_check`
- `fx_native_aapcs64`
- `fx_native_aapcs64_ext`

### fenestra_native_hook.h

Source: [fenestra_native_hook.h](../include/fenestra_native_hook.h)

- `fx_native_hook_pointer`
- `fx_native_hook_restore`

### fenestra_native_sdk.h

Source: [fenestra_native_sdk.h](../include/fenestra_native_sdk.h)

- `fx_native_request`
- `fx_native_ui_put`

### fenestra_nor_file.h

Source: [fenestra_nor_file.h](../include/fenestra_nor_file.h) *(`FNOR` v1/v2 & `FND1` v1 wire formats)*

- `FxNorFileHeader` (`96 B`, `"FNOR"`), `FxNorTargetEntry` (`64 B`), `FxNorManifestEntry` (`64 B`)
- `FxNorDeclHeader` (`16 B`, `"FND1"`), `FxNorDeclEntry` (`168 B`)
- `FX_NOR_FILE_FLAG_MULTI_TARGET`, `FX_NOR_ENTRY_HAS_ORIG_SHA`, `FX_NOR_ENTRY_LIVE_DATA`, `FX_NOR_DECL_HAS_SHA256`, `FX_NOR_DECL_OPTIONAL`

### fenestra_nor_redirect.h

Source: [fenestra_nor_redirect.h](../include/fenestra_nor_redirect.h) *(`camera.nor.redirect/v1` wire ABI)*

- `FX_NOR_REDIRECT_QUERY`..`FX_NOR_REDIRECT_DESCRIBE_OVERLAY` (`0..13`)
- `FX_NOR_REDIRECT_CODE`, `FX_NOR_REDIRECT_SNOR_USER`, `FX_NOR_REDIRECT_LIVE_DATA`
- `FxNorRedirectSpec` (`96 B`), `FxNorRedirectFeed`, `FxNorRedirectIndex` (`8 B`), `FxNorRedirectDescription` (`24 B`), `FxNorRedirectCodeInfo` (`24 B`), `FxNorRedirectInfo`, `FxNorRedirectStatus` (`32 B`), `FxNorRedirectOverlayInfo` (`48 B`)

### fenestra_nor_sdk.h

Source: [fenestra_nor_sdk.h](../include/fenestra_nor_sdk.h)

- `FxNorWindow` (`48 B`), `FxNorApi` (`160 B`) (`camera.nor/v1`, `camera.nor.window/v1`, `camera.nor.api/v1`)
- `fx_native_nor_read_words`
- `fx_native_nor_bulk_read`

### fenestra_scene_sdk.h

Source: [fenestra_scene_sdk.h](../include/fenestra_scene_sdk.h)

- `fx_sdk_scene_capacity`
- `fx_sdk_scene_submit_images`
- `fx_sdk_scene_submit`
- `fx_sdk_scene_submit_global`

### fenestra_sdk.h

Source: [fenestra_sdk.h](../include/fenestra_sdk.h)

- `fx_sdk_submit`, `fx_sdk_take`, `fx_sdk_platform`, `fx_sdk_open`, `fx_sdk_wait`, `fx_sdk_capacity`, `fx_sdk_open_instance`, `fx_sdk_declare`, `fx_sdk_call_frame`
- `fx_sdk_memory_allocate`, `fx_sdk_memory_release`, `fx_sdk_memory_module`
- `fx_sdk_ui`, `fx_sdk_ui_get`, `fx_sdk_ui_hide`, `fx_sdk_events`, `fx_sdk_ui_queue`, `fx_sdk_ui_control_capacity`, `fx_sdk_ui_move`, `fx_sdk_ui_remove`, `fx_sdk_ui_reorder`, `fx_sdk_ui_status`, `fx_sdk_event_revision`, `fx_sdk_text_event`, `fx_sdk_ui_query`, `fx_sdk_lifecycle`

### fenestra_semaphore_sdk.h

Source: [fenestra_semaphore_sdk.h](../include/fenestra_semaphore_sdk.h)

- `fx_sdk_semaphore_config`
- `fx_sdk_semaphore_create`
- `fx_sdk_semaphore_call`

### fenestra_stream.h

Source: [fenestra_stream.h](../include/fenestra_stream.h)

- `fx_stream_layout`, `fx_stream_init`, `fx_stream_produce`, `fx_stream_commit`, `fx_stream_cancel`, `fx_stream_consume`, `fx_stream_release`
- `fx_stream_produce_bounded`, `fx_stream_commit_bounded`, `fx_stream_cancel_bounded`, `fx_stream_consume_bounded`, `fx_stream_release_bounded`
- `fx_stream_set_clock`, `fx_stream_close`, `fx_stream_quiesced`

### fenestra_tasks_sdk.h

Source: [fenestra_tasks_sdk.h](../include/fenestra_tasks_sdk.h)

- `fx_sdk_task_post`
- `fx_sdk_task`

### fenestra_ui_list_sdk.h

Source: [fenestra_ui_list_sdk.h](../include/fenestra_ui_list_sdk.h)

- `fx_sdk_list_item`
- `fx_sdk_list_published`
- `fx_sdk_list_selected`

### fenestra_version.h

Source: [fenestra_version.h](../include/fenestra_version.h)

- `FX_VERSION_MAJOR`, `FX_VERSION_MINOR`, `FX_VERSION_PATCH`, `FX_VERSION_STRING`, `FX_RELEASE_TAG`, `FX_SDK_VERSION_AT_LEAST`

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
