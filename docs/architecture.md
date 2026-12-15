# Architecture and resource model

## Layers

| Layer | Responsibilities | Main sources |
| --- | --- | --- |
| Card loader | Early-boot card-mount barrier with progress-lease stall timeouts, slot 0 (`"A:"`) exclusive load, `FNB3+FPI1` PIE DDR heap loading (`<= 16 MiB`, `R_AARCH64_RELATIVE` + W^X RX/RW protection) + legacy flat fallback, multi-root MMU sync, dynamic alias VA probe, runtime handoff negotiation (`FxCardPayloadBoot` v3 `144 B` + control page `+28..+44`), (`0x401fd000..0x401ff000`, `<= 8 KiB`; per-model customization allowed) | `src/card_boot_*.c`, `host/build_card_loader.py` |
| Core | Camera-agnostic PIE DDR runtime (`<= 16 MiB`, real `.data`/`.bss`), module format, state machines, accounting, messages, scheduling, and sorted 64-bit dynamic export table (kept frozen across EXPEED 7 ports; decoupled from Port binary layout via `FxCorePort` v2 semantic ABI digest) | `src/module.c`, `src/services.c`, `src/module_manager.c`, `src/core_port.c` |
| Common native adapters | Binding registry, native calls, UI, display, tasks, memory, USB Debug binary loader (`op=9`) | `src/platform_native.c`, `src/native_*.c` |
| Platform Port | Unrestricted per-target PIE DDR runtime (`<= 16 MiB`, dynamic Core IAT stubs + tiny 24 B/route veneer island in `0x401a0000`), addresses, event IDs, page layouts, Safe Format hooks, `DataService` NVM persistence guard, module-catalog FAT32 `8.3` shim | `host/platform_profiles.py`, `src/platform/`, `src/card_safe_format.c`, `src/nvm_guard.c`, `include/fenestra_port_card_shim.h` |
| Modules | Feature policy, settings, state machines, algorithms | `modules/demo/`, `examples/hello/` |
| Host tools | Compilation, validation, PTP, AnyZCam `.zplugin` packaging, atomic card bundle assembly | `host/`, `fenestra.py` |

Addresses and hardware/menu quirks belong to Ports (and per-model loaders where early boot requires it), never to Core. Core stays camera-agnostic and byte-identical across EXPEED 7 targets (within its architecture domain: AArch64, 4 KiB pages, `FNB3+FPI1` PIE DDR execution, `[0x401a0000, 0x401fd000)` veneer island / legacy flat arena, slot 0 active `boot_drive` convention, and semantic `FxCorePort` v2 profile ABI structs). Public `camera.card.*` bindings remain bound to unmodified raw firmware functions so general module file APIs never rewrite ordinary `.off` files; FAT32 `8.3` / UTF-16LE LFN `<stem>.off` ↔ `<stem>.wlm.disabled` translation is scoped strictly to the direct `<boot_drive>:\FENESTRA\` module catalog across `enumerate`, `open`, `rename`, and `unlink`. Modules request named services and versions rather than embedding a camera's addresses in shared algorithms. The core exposes capability queries, resource allocation and described native interfaces. Sensor, codec and accelerator capabilities depend on the selected profile.

## Startup and activation

The firmware contains menu and event hooks that execute before activation. These hooks check extension state and preserve stock behavior while inactive. Menu registration and the startup guard also require extension code. Build checks validate patch locations and branch targets; startup behavior requires a separate comparison with stock firmware.

`Enable` (the single boot-time module-activation switch backed by the `FX_STARTUP_AUTO` bit in `S_<TAG6>.0/1`) defaults to `Off`; there is no mid-session manual activation command, so modules always execute on one deterministic early-boot path (before Stage-4 `Create2nd`). Toggling `Enable` only schedules the next boot (`Off` ↔ `Next On` while inactive; `On` ↔ `Next Off` while active), after you have configured enabled/disabled modules in `Modules`. Early-boot activation creates a strict `8.3` per-firmware startup flag (`B_<TAG6>.FLG`) and journal slots (`S_<TAG6>.0` / `S_<TAG6>.1`) on physical slot 0 (`"A:"`). The normal shutdown path clears the flag after resources and tasks meet their completion conditions. A flag left over at the next boot enters `Safe mode` (suppressing module activation for that boot while leaving `Modules` and `USB Debug` usable); toggling `Enable` from `Safe mode` persists `FX_STARTUP_AUTO` before unlinking stale `B_<TAG6>.FLG` and transitions the display to `Next On` for the following boot. Once early boot settles, later card re-inspection updates menu state without starting modules mid-session. Torn or corrupt inactive config slots are overwritten cleanly while preserving valid foreign-identity records; if all present config slots are corrupt, inspect fails closed into `FX_STARTUP_IO_ERROR`. Explicit recovery is exposed in-camera through the Fenestra menu's `Reset settings` row (disabled during normal use and on raw `FX_IO` errors; enabled only when `phase == FX_STARTUP_IO_ERROR` with `error == FX_INTEGRITY`), which dispatches `FX_BOOT_RESET` (ZR) / `FX_START_RESET` (Z9) to `fx_startup_reset()` and resets to safe defaults (`Enable: Off`) while refusing to delete any valid foreign-identity config slot or boot flag (or offline by deleting `A:\FENESTRA\S_<TAG6>.0` and `S_<TAG6>.1` on a host computer). Note that `write → close → reopen → readback` verifies filesystem-visible contents, not physical power-loss flash durability without hardware verification of the card driver/controller cache. These card files are separate from internal firmware Flash. Existing card settings remain effective across updates.

To prevent volatile extension-backed settings (such as non-stock video modes written through Nikon's `DataService` APIs, `FEN-CASE-0001`) from persisting into internal camera Flash and looping the next boot, Card Ports latch `fx_port_nvm_guard_latch()` monotonically right before the first enabled compatible `.wlm` begins loading. While latched (through the remainder of the boot, including power-off shutdown), writes and erases to every target `DataService` persistent NVM block ID return virtual success (`1`) without modifying internal NVM; live RAM changes remain active for the session, non-`DataService` blocks pass through, and boots with no enabled `.wlm` loaded (including `Enable: Off` and `Safe mode`) persist stock settings normally. Privileged EL1 code issuing raw SPI Flash operations directly beneath the stock NVM API sits outside this boundary.

## Module entry and messages

A service module receives `FxModuleServices *`. Check its `bytes` field before treating it as `FxServiceModule`. The `service_abi` and capability bits identify available features. `FxSdkClient` retains sequence and pending-request state: submit a request, return from the module entry, and collect the reply on a subsequent invocation after the worker has processed it.

Requests and replies are copied through `FxServiceExchange`. Message bodies are limited to `FX_SERVICE_BYTES`, currently 768 bytes. Larger data belongs in buffers with explicit capacity and ownership, accessed through chunked services. Do not retain pointers to module stack storage across calls. An `FX_OK` return may indicate successful submission; inspect the matching reply for the operation's result.

## Lifecycle

Module kinds are APP, EXTENSION and SERVICE. Page visibility and execution state are managed separately. Closing a page does not destroy resident code. Foreground changes use events and focus epochs. Disabling a module for the next boot does not unload the current instance.

Owner and generation identify an instance. Resources, binding leases, callbacks and hooks belong to that owner. When execution ends, code or data still referenced by stock firmware may remain retained until references are removed, native access has demonstrably stopped, or the camera restarts. Reclamation requires both unreachable callbacks and completed native task/device access.

Handle `FX_BUSY`, `FX_EMPTY`, missing capabilities and capacity limits explicitly. Retain the current state when retrying and return control rather than waiting in a loop inside an entry call. Scheduling and wait services yield execution time. Total budgets, per-module image limits and available RAM remain finite.

## UI and display

Fenestra owns core management pages; WonderLantern hosts module pages. Modules submit `FxUiControl` objects of kind PAGE, ACTION, SWITCH, CHOICE, DIALOG, EDIT or DOCUMENT, using stable module-local control and parent identifiers.

Input arrives through a module event queue. Modules do not register arbitrary function pointers directly on stock touch objects. Control revision and focus epoch distinguish delayed input for obsolete pages or controls. A successful UI submission means the native compositor accepted the update, not that the panel has already scanned it out.

Graphics services use named bindings such as `camera.display.scene`. The demo module owns its character field, animation timing and title reveal; the core provides general drawing submission.

## Native calls, hooks and memory

Bindings describe kind, ABI, version, address and expected firmware bytes. Calls, code patches, MMU mappings and device access have distinct context requirements. A readable address is not necessarily callable. Respect task versus interrupt context, physical versus virtual addresses, cache coherence and outstanding DMA access.

Dynamic hook pages, native resident mappings, and `SOLID` NOR CPU XIP pages serialize all AArch64 page-table mutations under a unified eager SIMD-free IRQ+FIQ-masked MMU spinlock (`fx_native_mmu_lock_enter/leave`). EL0 module address spaces resolve DDR-backed code and trampoline pages via `fx_translation_probe()` (supporting `PA != VA`), place an unmapped 4 KiB guard page below `native_stack`, and synchronize TTBR0/TLB transitions with inner-shareable (`dsb ishst` / `dsb ish`) barriers. Published native references must retain their backing resources. Hot replacement requires stable indirection and a reliable reference-revocation protocol.

## Fault isolation and debugging

v1.0 isolates faults per module: a faulting `.wlm` records its first fault, stops its own execution, and retains only its uncertain native resources without triggering a global Fenestra Panic takeover of other modules or USB/PTP. Native calls and MMIO operations retain their hardware-specific requirements and cannot isolate arbitrary privileged EL1 corruption.

USB Debug exposes explicit memory access, execution and shell operations. RTOS memory reads and dumps probe each 4 KiB page via `fx_translation_probe()` before dereferencing, returning `FX_PTP_ARGUMENT` on unmapped pages. Normal Fenestra operation does not schedule internal firmware Flash writes. This does not impose hardware write protection on commands deliberately issued through the debugger.
