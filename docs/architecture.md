# Architecture and resource model

## Layered acyclic DAG (`FxCorePort v4`)

Fenestra enforces a strict, mechanically verified acyclic layer hierarchy so universal Core updates ship as a single `BOOT.BIN` replacement on slot 0 without touching internal SPI NOR or rebuilding per-firmware Ports (see [Engineering lessons and permanent invariants](engineering-lessons.md) for the rationale behind each boundary):

```text
  [1] Frozen Card Loader (0x401fd000..0x401ff000, <= 8,192 B, data_bss=0, simd_fp=0)
        │  FxCardPayloadBoot v3 (144 B, loader_abi=3, flags=0x7f, FNB3+FPI1 PIE DDR)
        ▼
  [2] Universal PIE Core (A:\FENESTRA\BOOT.BIN — 128 TUs, 467,304 B, 869 dynamic exports)
        │  All shared runtime, src/platform/common/port_*.c, MMU, Safe Format, Virtual NVM,
        │  4-tier lifecycle, tiered boot barrier, INDEX.FXC v2, worker pool, 9/9 PTP + FXP1, About UI
        │  ◄── FxCorePort v4 (144 B, "FXPORT-ABI-v4:" 25 words / 100 B) + 64-bit IAT ──►
        ▼
  [3] Thin Per-Firmware Port (A:\FENESTRA\PORTS\P_<TAG6>.BIN — <= 24 KiB, <= 25 imports, 0 Core C)
        │  Pure-data FxPortServicesV4 / FxPortHal / FxPortBoardProfile / FxPortAboutInfo
        │  + 52 displaced AArch64 route gates + 1,248 B veneer island at 0x401a0000
        ▼
  [4] Modules (A:\FENESTRA\*.wlm + *.nor — EL0 service-ABI v1–v3 or EL1 native v4)
```

| Layer | Responsibilities | Main sources |
| --- | --- | --- |
| Frozen Card Loader | Early-boot card-mount barrier (`BARRIER_POLL_MS = 2`) with progress-lease stall timeouts (`10 s` idle / `30 s` hard, `STEP4_BARRIER_MS = 600`), slot 0 (`"A:"`) exclusive load (`READ_CHUNK = 512 KiB`, runtime-probed GPR-only AArch64 `crc32x`/`crc32b`), `FNB3+FPI1` PIE DDR heap loading (`<= 16 MiB`, `R_AARCH64_RELATIVE` + W^X RX/RW protection) + legacy flat fallback, multi-root MMU sync, dynamic alias VA probe, runtime handoff (`FxCardPayloadBoot` v3 `144 B`, `loader_abi = 3`, `loader_flags = 0x7f`), `0x401fd000..0x401ff000` (`<= 8,192 B`, `data_bss = 0`, `simd_fp = 0`) | `src/card_boot_{entry,native}.c`, `src/card_payload.c`, `src/memory.c`, `host/build_card_loader.py` |
| Universal PIE Core (`BOOT.BIN`) | Camera-agnostic PIE DDR runtime (`128` TUs in `CORE_SHARED_SOURCES`, `0` `PORT_COMMON_SOURCES`, `467,304 B`, `869` sorted 64-bit dynamic exports, `0` dead exports), shared EXPEED-7 port runtime shell (`src/platform/common/port_*.c`), card route/XIP installer (`card_port_install.c` single DDR slab + targeted `dc cvau` + `ic ialluis`, `card_port_xip.c`), Safe Format & Virtual NVM engines, 4-tier lifecycle, tiered boot barrier (zero-early instant release), single-pass `A:\FENESTRA` snapshot & `INDEX.FXC` v2 codec (`module_index_cache.c`, `port_lifecycle_tier.c`), reusable EL0 worker pool (`port_worker_pool.c`, `user_call.S`), generic read-only observation (`observation.c`), 9/9 PTP shell + `FXP1` boot-perf telemetry, 7-row `About` (Contributors list + optional easter-egg UI), module format, state machines, accounting, and scheduling | `src/*.c`, `src/platform/common/port_*.c`, `host/core_sources.py`, `host/build_card_fenestra.py` |
| Common Native Adapters | Binding registry, native calls (`FxNativeCallFrame` `560 B`), unified AArch64 MMU engine (`native_mmu_engine.c`), UI, display, tasks, memory, USB Debug binary loader (`op = 9`) and RTOS/Linux bridges | `src/platform_native.c`, `src/native_*.c` |
| Thin Platform Port (`P_<TAG6>.BIN`) | Pure-data per-target PIE DDR binary (`21,308–21,328 B`, `<= 24 KiB` ceiling, `22` Core IAT imports `<= 25`, `0` Core C functions, `52` routes, `1,248 B` veneer island): immutable `FxPortServicesV4` / `FxPortHal` / `FxPortBoardProfile` / `FxPortAboutInfo` / `FxPortInstallSpec` / `FxPortSafeFormatSpec` / `FxPortNvmSpec` / `FxPortNorBoardSpec` tables and minimal AArch64 displaced hook gates (`7` files per target) | `targets/*.json`, `host/profile_registry.py`, `src/platform/<target>/{display_profile.c,hal_profile.c,ui_dispatch_profile.c,rtos.c,*.S}` |
| Modules | Feature policy, settings, state machines, algorithms (`--portable` EL0 or target-pinned EL1) | `modules/demo/`, `examples/hello/` |
| Host Tools | Compilation, validation, declarative profile registry, PTP/RTOS/Linux/Observation clients, AnyZCam `.zplugin` packaging, atomic card bundle assembly | `host/`, `fenestra.py` |

Addresses and hardware/menu quirks belong strictly to declarative `targets/*.json` profiles and thin Ports (and per-model loaders where early boot requires it), never to Core. Core stays camera-agnostic and byte-identical across all five EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`). Public `camera.card.*` bindings remain bound to unmodified raw firmware functions so general module file APIs never rewrite ordinary `.off` files; FAT32 `8.3` / UTF-16LE LFN `<stem>.off` <-> `<stem>.wlm.disabled` translation is scoped strictly to direct children of `<boot_drive>:\FENESTRA\` across `enumerate`, `open`, `rename`, and `unlink`.

### `FxCorePort v4` ABI Contract Structs (`"FXPORT-ABI-v4:"`)

Mutable Core subsystem state is encapsulated inside the Core-allocated opaque `FxCoreRuntime` handle so Core internal refactors do not invalidate existing thin Ports. All immutable boundary structs are fingerprinted in the 25-word (`100 B`) `"FXPORT-ABI-v4:"` semantic digest (`src/core_port.c`, verified by `core_abi_sha256`):

| Struct | AArch64 `sizeof` (bytes) | Role |
| --- | ---: | --- |
| `FxCorePort` | `144` | Top-level Core <-> Port handoff descriptor (`abi = 4`, IAT, routes, services bundle) |
| `FxCardPayloadBoot` | `144` | Frozen Card Loader (`loader_abi = 3`) -> Core boot handoff descriptor |
| `FxPortServicesV4` | `264` | Immutable Port service table (`callbacks`, `hal`, `board` [embedding `about`], `install`, `safe_format`, `nvm`, `nor_board`, `observation`, `rom_bindings`, `display_ui`, `comm`, `nor`) |
| `FxPortHal` | `264` | Pure-data firmware HAL sub-bundles (`menu`, `ui`, `comm`; optional callbacks left `NULL` fall back to Core) |
| `FxPortBoardProfile` | `584` | Camera menu IDs, navigation table, Setup template index (`+2`), PTP version code |
| `FxPortAboutInfo` | `48` | Port version, author, copyright, `<TAG6>`, and optional `FxAboutEasterEgg *` (default `NULL`) |
| `FxAboutEasterEgg` | `56` | Optional read-only easter-egg descriptor (`56 B`); inactive/NULL falls back to the paged Contributors list |
| `FxPortInstallSpec` | `192` | Displaced route patch table (`52` routes across all 5 targets) and veneer island spec |
| `FxPortSafeFormatSpec` | `88` | `PrFILE2` `cmd 0x18` / `cmd 0x1e` format hooks and allowed media directory list |
| `FxPortNvmSpec` | `160` | 5-hook `DataService` NVM guard spec, block table VA, and masked block bitmap |
| `FxPortNorBoardSpec` | `80` | NOR resource getter, DMA copy, callback, and `SOLID` CPU XIP spec |
| `FxPortObservationProfile` | `80` | Optional pure-data Template 1 profile (`zr-c110`/`zr-c200`); Template 2 is universal in Core |

## Startup, activation, and Virtual NVM

The firmware contains menu and event hooks that execute before activation. These hooks check extension state and preserve stock behavior while inactive.

`Enable` (`0x7ff5`, the single boot-time module-activation switch backed by `FX_STARTUP_AUTO` in `S_<TAG6>.0/1`) defaults to `Off`; there is no mid-session manual activation command, so modules always execute on one deterministic early-boot path (before Stage-4 `Create2nd`). Toggling `Enable` schedules only the next boot (`Off` <-> `Next On` while inactive; `On` <-> `Next Off` while active). Early-boot activation creates a strict `8.3` per-firmware startup flag (`B_<TAG6>.FLG`) and dual journal slots (`S_<TAG6>.0` / `S_<TAG6>.1`) on physical slot 0 (`"A:"`). Normal shutdown clears the flag only after all resources, workers, and Virtual NVM flushes meet completion criteria while `FX_SD_CLEANUP` is open.

A leftover `B_<TAG6>.FLG` at the next boot enters `Safe mode` (suppressing module activation while keeping `Modules` and `USB Debug` usable). Toggling `Enable` from `Safe mode` persists `FX_STARTUP_AUTO` before unlinking stale `B_<TAG6>.FLG` and transitions to `Next On`. Torn or corrupt inactive config slots are overwritten cleanly while preserving valid foreign-identity records; if all present config slots are corrupt, inspect fails closed into `FX_STARTUP_IO_ERROR`. In-camera recovery is exposed through the Fenestra menu's `Reset settings` row (`0x7ff9`, enabled **only** when `phase == FX_STARTUP_IO_ERROR && error == FX_INTEGRITY`), which dispatches **`FX_START_RESET`** uniformly across all five targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) to `fx_startup_reset()` and resets to `Enable: Off` without deleting valid foreign-identity records or `B_<TAG6>.FLG`. Note that `write -> close -> reopen -> readback` verifies filesystem-visible contents, not physical power-loss flash durability (`STORE-01`).

To prevent volatile extension-backed settings (such as non-stock video modes written through Nikon's `DataService` APIs) from persisting into internal camera Flash and boot-looping stock firmware — while preserving settings across Fenestra-enabled reboots — Core latches `fx_port_nvm_guard_latch()` monotonically right before the first enabled compatible `.wlm` begins loading and activates the Card-Backed Virtual NVM Shadow Store (`src/nvm_virtual.c`, `A:\FENESTRA\NVM\<TAG6>\B_<XX>.0/.1`). On cold boot, `fx_nvm_virtual_activate()` performs a single directory pre-scan before `mkdir` (`0` probe files, `0` blind FAT misses for absent blocks) and loads valid alternating A/B CRC-32 files into the lock-protected in-RAM Shadow Cache; when latched before `boot_settled` (early-boot modules before `Create2nd`), it replays saved blocks into `PreparePhase` DDR buffers (`AT S1E1W` checked), whereas post-`boot_settled` latches (Zero-Early deferred or mid-session `ON_DEMAND`) deliberately suppress live `PreparePhase` RAM replay so live Nikon `DataService` RAM is never overwritten while still suppressing 100% of internal SPI NOR writes and serving Shadow Cache overlays. While latched through shutdown, writes and erases to masked `DataService` block IDs update only the in-RAM Shadow Cache (`O(1)` `memcpy`, zero card I/O in hooks) and return virtual success (`1`); reads overlay the Shadow Cache on top of stock read; a background worker debounces card flushes (`300 ms`) and runs a forced synchronous flush while `FX_SD_CLEANUP` is open during shutdown (and latch `FX_BUSY` spins abort immediately with `FX_STATE` if shutdown starts). Non-`DataService` blocks pass through; boots with no enabled `.wlm` loaded persist stock settings normally; card errors degrade cleanly to `Volatile` (RAM-only).

## Fenestra Menu and 7-Row `About` UI

Fenestra registers its own management menu under Setup (`0x7ff0` `Fenestra`, `0x7ff7` on ZR / `0x7ff1` on Z9 & Z6III `WonderLantern`) with rows `0x7ff5` `Enable`, `0x7ffa` `Settings` (card-boot Virtual NVM status), `0x7ff4` `Modules`, `0x7ff7` `USB Debug`, `0x7ff8` `Safe format`, `0x7ffb` `Clear virtual NVM`, `0x7ff9` `Reset settings`, **`0x7ffc` `About`**, and `0x7ff3` `Back`.

Selecting `About` opens page **`0x7002`** (`include/fenestra_about.h`, `src/platform/common/port_about_ui.c`), displaying the 4-pane luminous window logo (`0x7fd0`, `16×16` RGBA8 scaled to `96×96` at `(1136, 48)`) and seven rows:

1. `0x7fe0` `Fenestra` -> opens reader **`0x7003`** (`Prev` `0x7fe7` / `Next` `0x7fe8`, `FX_ABOUT_DOC_BYTES = 1792`) with version (`1.0.0`), `FxCorePort v4`, contributors, copyright, license, and active camera/firmware.
2. `0x7fe1` `Fenestra Contributors` -> displays single contributor verbatim or `<first> et al.` when multiple contributors are listed; always enters reader `0x7003` — opens the easter-egg reader/scene when Core's `FxAboutEasterEgg *` (`56 B`) is active, or the paged Fenestra Contributors list when `NULL`/empty (default).
3. `0x7fe2` `Port` -> opens reader `0x7003` with model, firmware, Port version, `<TAG6>`, `record_identity`, route count (`52`), Port contributors/copyright, and `FxCorePort v4 verified`.
4. `0x7fe3` `Port Contributors` -> displays single contributor verbatim or `<first> et al.` for multi-contributor Ports; always enters reader `0x7003` — opens the Port's active `FxAboutEasterEgg` when populated, or the paged Port Contributors list when `FxPortAboutInfo.easter_egg == NULL` (default).
5. `0x7fe4` `License` -> `PolyForm Noncommercial License 1.0.0` + `EXCEPTIONS.md` summary.
6. `0x7fe5` `Credits & Notice` -> `NOTICE` attribution and third-party notices.
7. `0x7fe6` `Back` -> returns to the Fenestra menu.

## Declarative 4-Tier Module Lifecycle, `INDEX.FXC`, and Worker Pool

To scale cleanly from `N = 1` to `N = 31` installed modules without exhausting camera RAM, RTOS TCBs (EXPEED 7 has no generic `del_tsk`), or `PrFILE2` FCBs (`30`-FCB limit), Core implements a backward-compatible **4-tier module lifecycle** (`include/fenestra_module_lifecycle.h`, `FX_MODULE_HEADER_FLAG_LIFECYCLE = 1u << 18`, extended header bytes `[160..168)`):

| Tier | Enum (`+160`) | CLI (`--lifecycle-tier`) | Cold-Boot Behavior | Steady-State RAM / Tasks |
| --- | ---: | --- | --- | --- |
| `RESIDENT` *(default)* | `0` | `resident` | Loaded & started at boot (exact backward compatibility for all v1–v4 `.wlm` packages without bit 18) | EL0: `<= 64 KiB` exact live-image page tables + `32 KiB` default (`16 KiB` min) EL1 stack; reclaims 100% RAM if `FX_LIFE_FINISH` is sent |
| `ONESHOT` | `1` | `oneshot` | Loaded & run once at boot (e.g., `.nor` patch / one-time setup), then stopped and reclaimed | EL0: `0 B` module RAM & `0` dedicated tasks after completion via worker pool. EL1: 100% reclaimed **only** if mechanical fail-closed gate passes |
| `ON_DEMAND` | `2` | `on-demand` | Registered as a compact `<= 256 B` `FxPortOnDemandSlot` stub; **not** loaded at boot (`0 B` module image/PT/stack RAM) | Launched onto the reusable EL0 worker pool when any bit in `trigger_mask` fires (`FX_TRIGGER_MENU_OPEN` and `FX_TRIGGER_USB_CONNECTED` are emitted by Core; `PHOTO_MODE`, `VIDEO_MODE`, and `LIVE_VIEW` are reserved extensible trigger bits for future/module emitters); reclaimed back to `0 B` module RAM on `FX_TRIGGER_USB_CONNECTED` disconnect, module `FX_LIFE_FINISH`, or shutdown |
| `DORMANT` | `3` | `dormant` | Skipped at boot (`0` image reads, `0` RAM, `0` tasks); `.off` / `.wlm.disabled` files also skip with `0` file reads during discovery | `0 B` RAM, `0` tasks |

### Key Scaling & Reclamation Mechanisms

- **Single-Pass Directory Snapshot & Validated Catalog Cache (`A:\FENESTRA\INDEX.FXC` v2, `src/module_index_cache.c`):** One upfront `dir_open("A:\\FENESTRA")` captures startup-journal presence (`B_<TAG6>.FLG`, `S_<TAG6>.0/1`, eliminating blind FAT opens for absent files via `FxStartupFiles.dir_hint`), `INDEX.FXC` presence, `NVM` presence, `loadord.txt`, and all `.wlm`/`.disabled`/`.off` entries in a single pass. `INDEX.FXC` v2 (`"FXIC"` `64 B` header + `<= 128` × `152 B` entries including `optional`, `stacks`, and `boot_flags`) uses runtime-probed GPR-only AArch64 `crc32x`/`crc32b` (nibble fallback), full 32-byte `target_sha256`, and a 64-bit FNV-1a directory fingerprint over sorted `(filename, byte_size)`. Any 1-bit flip, firmware change, or added/removed/resized `.wlm` invalidates the cache fail-closed; on cache hit, `DORMANT`/`ON_DEMAND` modules skip opens completely and active modules hydrate metadata in RAM.
- **Tiered Boot Barrier & Single-Read Bounded Parallel Launch (`src/platform/common/port_lifecycle.c`, `src/platform/common/port_loader.c`):** Active modules are classified by `fx_module_classify_boot_flags()` (`FX_INDEX_CACHE_FLAG_EARLY` iff `FX_MODULE_ENTRY_NATIVE`, `FX_SDK_NATIVE`, or `FX_SEG_NOR_DECL`). If `early_modules == 0`, `boot_settled = 1` fires **immediately** to unblock Nikon's boot barrier before `fx_startup_arm()`, Virtual NVM latch, and deferred EL0 loading run asynchronously on the loader task (still arming `B_<TAG6>.FLG` strictly before any module executes); if `early_modules > 0`, the barrier waits only for early modules and releases before deferred modules and post-`boot_settled` `INDEX.FXC` writeback. Active `.wlm` files `<= 256 KiB` use single-read full preloading, single-pass body SHA-256 (`fx_loader_prepare_body_verified()`), and bounded parallel waves (`FX_LOADER_MAX_INFLIGHT = 4`, below the 30-FCB cap).
- **Exact Live-Image EL0 Page Tables, Hoisted L3 Walks & `FxPortImagePaCache`:** Core+Port `(va, pa)` translations are cached once at boot in `BOOT.BIN` static `.bss` (`FxPortImagePaCache`, validated once per `map_port_images()` against `stock_ttbr0` and section RX/RW flags), `fx_port_space_map_resolved()` hoists L3 leaf-table lookups per 2 MiB block, `user_view()` maps contiguous runs reusing `private_space`'s identity proof, `fx_exec_publish()` syncs I-cache only on `FX_EXECUTE` segments, and each EL0 session allocates exact live-image 39-bit page tables via `fx_exec_layout_images()` (`<= 64 KiB/mod`, down from `220 KiB/mod`) with header-only zeroing. `FxNativeTextBank` pre-allocates `FX_PORT_TEXT_INITIAL_ROOM = 4096` upfront with header-only zeroing (`0` doubling reallocations at `N = 31`).
- **Reusable EL0 Worker Pool & Stack-Pivot Trampoline (`src/platform/common/port_worker_pool.c`, `user_call.S`):** Because EXPEED 7 lacks a generic safe `del_tsk`, up to `FX_PORT_POOL_SLOTS = 8` pooled RTOS tasks hold a permanent `8 KiB` outer `shell_stack` and pivot onto each module's dynamically allocated `native_stack` via the 13-instruction AArch64 trampoline `fx_port_call_on_stack()`. When an EL0 module sends `FX_LIFE_FINISH` or an `ON_DEMAND` trigger leaves, execution returns to `shell_stack`, runs Dekker `slot_readers` drain, and frees **100%** of the module's session, page tables, user/native stacks, image, and services (`1` `TASK_CREATE` across `20–50+` cycles, `0 B` retained module RAM).
- **Mechanical Fail-Closed EL1 Reclamation Gate (`src/resident.c`):** Never trusts a module's declared tier alone. `fx_resident_reclaim_eligible()` returns `1` **only** when `phase == FX_RESIDENT_STOPPED`, `fx_hooks_owner_count(hooks, owner) == 0`, `extensions == 0`, `native_ui == 0`, `tick_subscriptions == 0`, `capacity_watches == NULL`, `native_resources == NULL`, `provider_contexts == NULL`, `bindings.active == 0`, and `bindings.declarations == 0`. Before freeing image memory, `fx_resident_reclaim()` restores DDR `FX_READ | FX_WRITE` permissions. Any module that installed a hook, UI callback, or extension stays pinned fail-closed until reboot.

## Module entry, messages, UI, and display

A service module receives `FxModuleServices *`. Check `bytes` before treating it as `FxServiceModule`; inspect `service_abi` and capability bits before calling optional services. Requests and replies are copied through `FxServiceExchange` (`FX_SERVICE_BYTES = 768 B`); larger data uses chunked or leased services (`FxStream`, `FxFrameBroker` v2). Do not retain pointers to module stack storage across calls, and never spin in an entry call waiting for `FX_BUSY` or I/O.

Fenestra owns core management pages; WonderLantern hosts module pages. Modules submit unified `672 B` `FxUiControl` objects (`FX_UI_CONTROL_ABI = 2`; `PAGE`, `ACTION`, `SWITCH`, `CHOICE`, `DIALOG`, `EDIT`, `DOCUMENT`) using stable module-local control and parent IDs. Input arrives through a module event queue with control revision and focus epoch filtering. Graphics services use named bindings such as `camera.display.scene`.

## Native calls, MMU, and concurrency invariants

Dynamic hook pages, native resident mappings, `camera.memory.map/v1` (up to `512 MiB` with `FX_MAPPING_ROOT_ALL`), `op = 9` debug binaries, and `SOLID` NOR CPU XIP pages share the unified AArch64 MMU engine (`src/native_mmu_engine.c`, dynamic `TCR_EL1.T0SZ` `31..48`-bit VA / `PARange` `32..48`-bit PA, self-managed `FxNativeL3Pool` up to `4096` tables allocated strictly outside spinlocks, ARMv8 Break-Before-Make splitting clearing Contiguous hint bit 52, and DDR in-place patching).

Key runtime concurrency and lock-order invariants:

- **Unified MMU spinlock (`fx_native_mmu_lock_enter/leave`):** Eager SIMD-free recursive IRQ+FIQ-masked spinlock serializing all page-table mutations and multi-root walks; never holds heap allocations inside the lock.
- **PTP extended-slab lock order:** Strictly **`ptp_ext_lock -> p->locked`** (`port_ptp_shell.c`); slab allocation, zeroing, and scrubbing always occur outside `p->locked`.
- **Slot reclamation Dekker protocol (`port_state.h`):** Readers bracket all `s->workers[i]`, `s->services[i]`, `s->owners[i]`, and `s->residents[i]` accesses with `fx_port_slot_read_enter/leave()` (`seq_cst` `slot_readers`) and acquire helpers `fx_port_slot_{worker,service,owner,resident}()`; reclaimers null slot pointers with `seq_cst` before waiting for `slot_readers == 0`.
- **Hook registry permanent-pin rule (`src/hooks.c`):** `fx_hooks_owner_count()` checks `cell->state >= 3` (`installed` or `retained`, permanently pinned for reboot lifetime) with `acquire` ordering before dereferencing `cell->slot`, eliminating UAF against concurrent unpublished (`state == 2`) `hook_detach()`.
- **Linux bridge serialization (`src/native_linux.c`):** `command_running = 2` exclusive CAS + atomic `shared_load()`, unconditional fail-closed `launch_possible = 1` on raw `sh` (`op = 2`), and pure `dc ivac` RX invalidation skipping `PAR_EL1` Device/NC pages.
- **Shutdown authority & `GUI_MUTEX`:** Single-word `fenestra_shutdown_epoch.h` owned exclusively by the startup/loader worker; `GUI_MUTEX` is non-recursive and never wraps `TASK_CREATE` or blocking card I/O (menu-open triggers set atomic `s->pending_triggers`, drained by `fx_port_lifecycle_poll()` on the loader task).

## Fault isolation and debugging

v1.0 isolates faults per module: a faulting `.wlm` records its first fault, stops its own execution, and retains only uncertain native resources without taking down other modules or USB/PTP. Privileged EL1 code retains hardware-level capabilities and cannot isolate arbitrary kernel corruption.

`USB Debug` exposes explicit memory access, execution, binary loading (`op = 9`), recovery (`op = 10`), extended calls (`op = 11`/`12`), read-only observation (`op = 8`), and Linux bridge (`op = 6`) across all five targets. RTOS memory reads probe every 4 KiB page via `fx_translation_probe()` before dereferencing, returning `FX_PTP_ARGUMENT` on unmapped addresses. Normal Fenestra operation does not schedule internal firmware Flash writes, though debugger commands retain full privileged access.
