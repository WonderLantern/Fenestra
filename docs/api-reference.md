# SDK and binding reference

This index follows the SDK headers and profiles in this distribution. Refer to the headers for parameters, structure layouts, and error codes, and query capabilities and versions before use. These interfaces do not make arbitrary native addresses safe to call.

## Service families

| Service | Entry points | Contract |
| --- | --- | --- |
| Version metadata | `fenestra_version.h` | Compile-time `FX_VERSION_MAJOR/MINOR/PATCH`, `FX_VERSION_STRING`, and `FX_RELEASE_TAG`. |
| Messages, bindings, and continuations | `fenestra_sdk.h`, `fenestra_async.h` | One in-flight request per client; retrieve the reply for the matching sequence (`FxSdkBatch` chains sequential requests); `FX_EVENT_STOP` delivered ahead of `fx_service_stop()`; up to `4096` platform bindings. |
| Generic extensions | `fenestra_extensions_sdk.h`, [Module services](module-services.md) | `core.providers`, `core.streams`, `core.time`, `core.logs` (`256 B` UTF-8, `16..4096` configurable ring), and `core.self`. |
| Shared streams, frame broker, and audio | `fenestra_stream.h`, `fenestra_frame_broker.h`, `fenestra_audio.h` | SPSC lock-free ring (`fx_stream_*_bounded`), multi-consumer `FxFrameBroker` (`64` slots / `16` consumers), and optional module-side PCM provider library. |
| Native resident extensions (`v4`) | `fenestra_native_sdk.h`, `fenestra_native_hook.h`, `fenestra_native_call.h`, [Native extensions](native-extensions.md) | EL1 `fenestra_native_entry`, synchronous service adapter, atomic pointer hooks, and `fx_native_aapcs64_ext()` (`<= 4 KiB` stack args + SIMD/FP). |
| UI, documents, and input | `fenestra_sdk.h`, `fenestra_document_sdk.h`, `fenestra_ui_list_sdk.h` | Owner, control ID, revision, focus epoch, `FxUiControlV2` (`128 B` UTF-8 + `32` options via `FX_UI_SET_OPTION`), `4 MiB` growable documents, and paged `ACTION` lists. |
| Drawing and shooting HUD | `fenestra_scene_sdk.h`, `fenestra_hud.h` | Up to `4096` commands / `8192×8192` / `4 MiB` data / `8` Z-order layers (`FX_SCENE_SET_ZORDER`, `FX_SCENE_TEXT_UTF8`), OpenVG LRU cache, and `FxHudDocument` (`128` widgets / `8` layers / `256` bins). Submission acknowledgment does not confirm physical display scanout. |
| Card streams and exFAT | `fenestra_file_sdk.h`, `fenestra_exfat.h` | Module file handles (sharing the 30-FCB `"camera.card.streams.a"` quota), UTF-8 subdirs, and read-only exFAT (`256 KiB` I/O / `64 KiB` dir). |
| Resource substitution | `fenestra_nor_sdk.h`, `fenestra_nor_file.h`, `fenestra_nor_redirect.h`, [Resource substitution](file-substitution.md) | Linux RAM bind mounts (`--ranges` live replace + execute-bit preservation), versioned `FNOR` v1/v2 multi-target & `FNR1`/`FNR2` 64-bit ranges, native reader/API tables, retained snapshots, RAM images, 3-site pointer + `copy_submit` DMA overrides, live DDR `.data` & `SOLID` in-place patching. See [NOR Port integration](nor-porting.md). |
| Mapping and MMU | `fenestra_mapping_sdk.h`, `fenestra_mmu_sdk.h` | Unified AArch64 MMU engine (`31..48`-bit VA, `FxNativeL3Pool`, BBM, multi-root sync), address spaces, permissions, caches, invalidation, and reclamation. |
| Tasks, hooks, locks, and events | `fenestra_tasks_sdk.h`, `fenestra_hooks.h`, `fenestra_mutex_sdk.h`, `fenestra_events_sdk.h` | Multi-context `core.tasks` (`8` named contexts, `4 MiB` budget), `core.hooks` (`128` VM steps with loops & `FX_INTERCEPT_CODE_PATCH`, `8 MiB` budget), mutexes, semaphores, and events. |
| Video configuration | `fenestra_video_sdk.h`, `fenestra_capture.h` | Generalized `camera.video.configuration` supporting 7 codecs (`R3D`, `N-RAW`, `ProRes RAW`, `ProRes`, `H.265 10b`, `H.265 8b`, `H.264`), up to 64 modes, and UTF-8 labels. General services do not add sensor capabilities by themselves. |
| Resources and communication | `fenestra_accounting_sdk.h`, `fenestra_bus_sdk.h` | Owner/generation, shared budgets, bulk bus messages, drops, and congestion handling. |

## Before calling a service

Query the platform and binding descriptors. Check version, kind, ABI, availability, and capabilities. Reject unsupported versions or use a documented fallback. Native functions use the calling convention declared by the profile. A generic integer-call wrapper cannot replace an API requiring object state, floating-point arguments, or a particular interrupt context.

## SDK function index

### fenestra_accounting_sdk.h

Source: [fenestra_accounting_sdk.h](../include/fenestra_accounting_sdk.h)

- `fx_sdk_account`

### fenestra_async.h

Source: [fenestra_async.h](../include/fenestra_async.h)

- `fx_sdk_batch_step`
- `fx_sdk_batch_cancel`

### fenestra_audio.h

Source: [fenestra_audio.h](../include/fenestra_audio.h)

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

### fenestra_mutex_sdk.h

Source: [fenestra_mutex_sdk.h](../include/fenestra_mutex_sdk.h)

- `fx_sdk_mutex_config`
- `fx_sdk_mutex_create`
- `fx_sdk_mutex_call`

### fenestra_native_hook.h

Source: [fenestra_native_hook.h](../include/fenestra_native_hook.h)

- `fx_native_hook_pointer`
- `fx_native_hook_restore`

### fenestra_native_sdk.h

Source: [fenestra_native_sdk.h](../include/fenestra_native_sdk.h)

- `fx_native_request`
- `fx_native_ui_put`

### fenestra_nor_sdk.h

Source: [fenestra_nor_sdk.h](../include/fenestra_nor_sdk.h)

- `FxNorApi` (`camera.nor/v1`, `camera.nor.window/v1`, `camera.nor.api/v1`)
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

- `fx_sdk_submit`
- `fx_sdk_take`
- `fx_sdk_platform`
- `fx_sdk_open`
- `fx_sdk_wait`
- `fx_sdk_capacity`
- `fx_sdk_open_instance`
- `fx_sdk_declare`
- `fx_sdk_call_frame`
- `fx_sdk_memory_allocate`
- `fx_sdk_memory_release`
- `fx_sdk_memory_module`
- `fx_sdk_ui`
- `fx_sdk_ui_get`
- `fx_sdk_ui_hide`
- `fx_sdk_events`
- `fx_sdk_ui_queue`
- `fx_sdk_ui_control_capacity`
- `fx_sdk_ui_move`
- `fx_sdk_ui_remove`
- `fx_sdk_ui_reorder`
- `fx_sdk_ui_status`
- `fx_sdk_event_revision`
- `fx_sdk_text_event`
- `fx_sdk_ui_query`
- `fx_sdk_lifecycle`

### fenestra_semaphore_sdk.h

Source: [fenestra_semaphore_sdk.h](../include/fenestra_semaphore_sdk.h)

- `fx_sdk_semaphore_config`
- `fx_sdk_semaphore_create`
- `fx_sdk_semaphore_call`

### fenestra_stream.h

Source: [fenestra_stream.h](../include/fenestra_stream.h)

- `fx_stream_layout`
- `fx_stream_init`
- `fx_stream_produce`
- `fx_stream_commit`
- `fx_stream_cancel`
- `fx_stream_consume`
- `fx_stream_release`
- `fx_stream_produce_bounded`
- `fx_stream_commit_bounded`
- `fx_stream_cancel_bounded`
- `fx_stream_consume_bounded`
- `fx_stream_release_bounded`
- `fx_stream_set_clock`
- `fx_stream_close`
- `fx_stream_quiesced`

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

- `FX_VERSION_MAJOR`
- `FX_VERSION_MINOR`
- `FX_VERSION_PATCH`
- `FX_VERSION_STRING`
- `FX_RELEASE_TAG`

### fenestra_video_sdk.h

Source: [fenestra_video_sdk.h](../include/fenestra_video_sdk.h)

- `fx_sdk_video_query`
- `fx_sdk_video_begin`
- `fx_sdk_video_header`
- `fx_sdk_video_mode`
- `fx_sdk_video_commit`

## Profile native function names

The following table lists native function bindings. Composite services such as `camera.display.scene` are registered by the shared runtime; this table is not a complete runtime service enumeration.

| Name | ZR C1.10 | Z9 C5.32 | Z6III C2.01 |
|---|---|---|---|
| `camera.card.close` | Available | Available | Available |
| `camera.card.directory.close` | Available | Available | Available |
| `camera.card.directory.next` | Available | Available | Available |
| `camera.card.directory.open` | Available | Available | Available |
| `camera.card.open` | Available | Available | Available |
| `camera.card.read` | Available | Available | Available |
| `camera.card.rename` | Available | Available | Available |
| `camera.card.seek64` | Available | Available | Available |
| `camera.card.write` | Available | Available | Available |
| `camera.menu.page.get` | Available | Available | Available |
| `camera.menu.text.get` | Available | Available | Available |
| `camera.sensor.cold-init` | Available | Available | Not registered |
| `camera.sensor.power` | Available | Available | Not registered |
| `camera.sensor.resource.set` | Available | Available | Not registered |
| `camera.sensor.spi.read` | Available | Available | Not registered |
| `camera.sensor.spi.write` | Available | Available | Not registered |
| `camera.ui.bounds.get` | Available | Available | Available |
| `camera.ui.bounds.set` | Available | Available | Available |
| `camera.ui.editor.delete-byte` | Available | Available | Available |
| `camera.ui.editor.hit` | Available | Available | Available |
| `camera.ui.editor.init` | Available | Available | Available |
| `camera.ui.editor.insert-byte` | Available | Available | Available |
| `camera.ui.editor.read` | Available | Available | Available |
| `camera.ui.text.align` | Available | Available | Available |
| `camera.ui.text.measure` | Available | Available | Available |
| `native.string.length` | Available | Not registered | Not registered |
| `rtos.context.is-irq` | Available | Available | Available |
| `rtos.event.clear-keep` | Available | Available | Available |
| `rtos.event.clear-keep-irq` | Available | Available | Available |
| `rtos.event.create` | Available | Available | Available |
| `rtos.event.delete` | Available | Available | Available |
| `rtos.event.set` | Available | Available | Available |
| `rtos.event.set-irq` | Available | Available | Available |
| `rtos.event.wait` | Available | Available | Available |
| `rtos.irq.affinity.get` | Available | Available | Available |
| `rtos.irq.affinity.set` | Available | Available | Available |
| `rtos.irq.disable` | Available | Available | Available |
| `rtos.irq.enable` | Available | Available | Available |
| `rtos.irq.limit` | Available | Available | Available |
| `rtos.irq.pending.clear` | Available | Available | Available |
| `rtos.irq.pending.is-set` | Available | Available | Available |
| `rtos.irq.pending.set` | Available | Available | Available |
| `rtos.irq.priority-levels` | Available | Available | Available |
| `rtos.irq.priority.get` | Available | Available | Available |
| `rtos.irq.priority.set` | Available | Available | Available |
| `rtos.irq.register` | Available | Available | Available |
| `rtos.irq.register-affinity` | Available | Available | Available |
| `rtos.irq.status` | Available | Available | Available |
| `rtos.irq.trigger.get` | Available | Available | Available |
| `rtos.irq.trigger.set` | Available | Available | Available |
| `rtos.irq.unregister` | Available | Available | Available |
| `rtos.memory.allocate` | Available | Available | Available |
| `rtos.memory.release` | Available | Available | Available |
| `rtos.mmu.attributes` | Available | Available | Available |
| `rtos.mmu.context.attributes` | Available | Available | Available |
| `rtos.mmu.context.map` | Available | Available | Available |
| `rtos.mmu.context.protect` | Available | Available | Available |
| `rtos.mmu.context.translate` | Available | Available | Available |
| `rtos.mmu.context.unmap` | Available | Available | Available |
| `rtos.mmu.context.walk` | Available | Available | Available |
| `rtos.mmu.invalidate` | Available | Available | Available |
| `rtos.mmu.invalidate-all` | Available | Available | Available |
| `rtos.mmu.map` | Available | Available | Available |
| `rtos.mmu.mapped` | Available | Available | Available |
| `rtos.mmu.protect` | Available | Available | Available |
| `rtos.mmu.translate` | Available | Available | Available |
| `rtos.mmu.unmap` | Available | Available | Available |
| `rtos.mutex.create` | Available | Available | Available |
| `rtos.mutex.delete` | Available | Available | Available |
| `rtos.mutex.lock` | Available | Available | Available |
| `rtos.mutex.lock-timeout` | Available | Available | Available |
| `rtos.mutex.try-lock` | Available | Available | Available |
| `rtos.mutex.unlock` | Available | Available | Available |
| `rtos.semaphore.create` | Available | Available | Available |
| `rtos.semaphore.delete` | Available | Available | Available |
| `rtos.semaphore.poll` | Available | Available | Available |
| `rtos.semaphore.signal` | Available | Available | Available |
| `rtos.semaphore.signal-irq` | Available | Available | Available |
| `rtos.semaphore.wait` | Available | Available | Available |
| `rtos.semaphore.wait-timeout` | Available | Available | Available |
| `rtos.spinlock.init` | Available | Available | Available |
| `rtos.spinlock.try-lock` | Available | Available | Available |
| `rtos.spinlock.unlock` | Available | Available | Available |
| `rtos.task.create` | Available | Available | Available |
| `rtos.task.delay` | Available | Available | Available |
| `rtos.task.resume` | Available | Available | Available |

## Native firmware inputs

This index does not include original firmware instructions, table contents, or keys. Build-time original bytes come only from user-supplied firmware verified against its complete SHA-256. When adding a binding, update the profile, independent checks, and porting documentation together.
