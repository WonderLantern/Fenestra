# Intentional design decisions and non-goals (Fenestra v1.0)

This document records behaviors of Fenestra v1.0 that are **deliberate design choices** — not bugs, missing fallbacks, or regressions. Reviewers, automated audits, and contributors should check this list before filing defects against these contracts. For hard-won technical pitfalls and automated regression guards, see [Engineering lessons and permanent invariants](engineering-lessons.md). Separate open qualification items and deferred scope are listed in [Section 17](#17-distinction-from-open--deferred-items).

---

## 1. Frozen Core, Thin Pure-Data Port, Per-Model Loader, Untouched `LOADER`

- **Behavior:** `FENESTRA/BOOT.BIN` (Core, `128` TUs, `467,288 B`, `867` dynamic exports) contains no camera-specific addresses, menu indices, or `#ifdef` model branches and is byte-identical across all five supported EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`). All per-model hooks, addresses, menu layouts, Safe Format sites, NVM guard masks, and FAT32 `8.3` catalog parameters live as declarative data tables (`targets/<target>.json`) plus minimal displaced AArch64 hook gates in thin `PORTS/P_<TAG6>.BIN` (`<= 24 KiB`, `<= 25` Core IAT imports, `0` Core C functions). Frozen Card Loaders (`<= 8,192 B` at `0x401fd000..0x401ff000`, `data_bss = 0`, `simd_fp = 0`, `READ_CHUNK = 512 KiB`, runtime-probed GPR-only AArch64 `crc32x`/`crc32b`, `BARRIER_POLL_MS = 2`) allow per-model customization while leaving Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`) untouched.
- **Why:** Keeps multi-camera maintenance isolated in thin declarative Port files, avoids duplicating Core on a shared memory card, minimizes flashed NOR surface (2 × `128 KiB` erase units in `MAIN`), and guarantees Core bugfixes or lifecycle upgrades ship as a single `BOOT.BIN` drop-in with zero Port rebuilds under `FxCorePort v4` (`"FXPORT-ABI-v4:"`).

## 2. Slot 0 (`"A:"`) Exclusive Boot

- **Behavior:** The card-boot loader boots exclusively from physical slot 0 (`"A:"`). It rejects multi-slot configurations and never probes, opens, or waits on slot 1 (`"B:"`) during boot, even if slot 0 is empty or lacks `FENESTRA/BOOT.BIN`.
- **Why:** Eliminates ambiguous dual-card precedence and avoids boot latency when slot 1 holds media only or another camera's card. Ordinary dual-card shooting and explicit `"B:"` file I/O remain unaffected.

## 3. Single Boot-Time Master Switch (`Enable`) — No Mid-Session Activation

- **Behavior:** Fenestra exposes one boot-time `Enable` toggle (backed by `FX_STARTUP_AUTO` in `S_<TAG6>.0/1`), defaulting to `Off`. Toggling `Enable` never loads or unloads modules mid-session — it only schedules the next boot (`Off` <-> `Next On` while inactive; `On` <-> `Next Off` while active; `Safe mode` -> `Next On` while clearing `B_<TAG6>.FLG`). All five camera Ports derive display status from `include/fenestra_startup_ui.h`, holding `command` non-zero across both queuing and journal I/O completion (`Saving`), returning `FX_BUSY` on overlapping requests, and surfacing `Save error` on write/unlink failure without advancing `desired`. On two-tier boot, Step-4 wait is capped at `<= 600 ms` (`STEP4_BARRIER_MS`) to clear Nikon's `2,000 ms` `AppSeq` watchdog, cold-boot slot-0 `CardMountComplete` spawns within `10,000 ms` (`POWER_WINDOW_MS`) of `PowerOnBoot`, and mid-session hot-insertion latches `SKIPPED`.
- **Why:** Ensures modules execute on one deterministic early-boot path respecting Nikon's cold-boot watchdog and card-mount sequencing.

## 4. No Arbitrary Hot-Unloading of Hooked Native Code; Mechanical Fail-Closed Reclamation

- **Behavior:** Disabling a module in `Modules` or flipping `Enable` to `Next Off` takes effect at the next boot. Published native hooks (`state >= 3`), UI callbacks, extensions, and uncertain native resources remain pinned until reboot. However, for clean EL0 modules (`FX_LIFE_FINISH` or `ON_DEMAND` trigger leave), Core's reusable 8-slot worker pool (`port_worker_pool.c` + `fx_port_call_on_stack` trampoline) reclaims **100%** of session, page-table, stack, image, and service RAM back onto the pool's permanent `8 KiB` `shell_stack` without calling a non-existent `del_tsk`. For EL1 `ONESHOT` modules, `fx_resident_reclaim_eligible()` reclaims memory **only** when a mechanical fail-closed gate verifies `phase == FX_RESIDENT_STOPPED`, `fx_hooks_owner_count == 0`, `extensions == 0`, `native_ui == 0`, `tick_subscriptions == 0`, `capacity_watches == NULL`, `native_resources == NULL`, `provider_contexts == NULL`, and `bindings.active == bindings.declarations == 0` (restoring DDR `FX_READ | FX_WRITE` before free).
- **Why:** Stock Nikon RTOS tasks read published hooks, menus, and text tables without external reference counting. Combining full EL0 pool reclamation with a mechanical fail-closed EL1 gate delivers zero-leak scaling for `ONESHOT`/`ON_DEMAND` workloads without risking EL1 use-after-free crashes.

## 5. Per-Module Fault Isolation and Non-Secure EL1 Ceiling

- **Behavior:** When a `.wlm` faults, Fenestra records its first error, stops only that module, and retains only its uncertain native resources instead of invoking a global Panic takeover; unrelated modules and `USB Debug` continue operating. Native `v4` modules execute directly at Non-Secure EL1 with no separate MMU sandbox.
- **Why:** A single misbehaving module must not break diagnostics or sibling modules. Nikon cold boot enters `MAIN` at Non-Secure EL1 without hypervisor vectors; isolated user-mode execution belongs to EL0 SDK modules (`v1`–`v3`).

## 6. Decoupled 9/9 `USB Debug` Availability

- **Behavior:** `USB Debug` can be toggled `On`/`Off` whenever the Port `State` is initialized and not shutting down — including when `Enable` is `Off`, zero modules are enabled, the journal reports `Card error`, or `B_<TAG6>.FLG` forced `Safe mode`. All five targets drive `fx_ptp_poll()` from the persistent Core port worker with full 9/9 capability parity (`FX_PTP_CAPABILITIES = 511`); module-only queries (`FX_PTP_DIAGNOSTICS..FX_PTP_READ_REGION`) return `FX_PTP_CLOSED` when no module runtime is active.
- **Why:** Inspecting a failed boot, running `op = 9` probes, or diagnosing hardware in `Safe mode` must not depend on enabling `.wlm` modules first.

## 7. Latched Internal-NVM Suppression + Card-Backed Virtual NVM

- **Behavior:** In card-boot mode, right before the first enabled compatible `.wlm` loads, Core monotonically sets `nvm_guard_latched = 1` for the remainder of that boot through power-off shutdown. Internal SPI Flash writes and erases to the firmware's verified `DataService` persistent block table (`11` IDs on `zr-c110`/`zr-c200`, `9` on `z9-c532`/`z9-c533`, `11` on `z63-c201`) are suppressed while `fx_nvm_virtual_activate()` activates the Card-Backed Virtual NVM Shadow Store (`A:\FENESTRA\NVM\<TAG6>\B_<XX>.0/.1`, 72-byte `FNVM` A/B CRC-32 files bound to `target_sha256`, pre-scanned once at boot with `0` probe writes and `0` blind FAT misses). Write/erase hooks update only the in-RAM Shadow Cache (`O(1)` `memcpy`, zero card I/O in hooks); read hooks call stock read first and overlay cached bytes; the worker debounces card flushes (`300 ms`) and runs a synchronous flush while `FX_SD_CLEANUP` is open during shutdown; card errors degrade cleanly to `Volatile` while keeping internal Flash protected.
- **Why:** Prevents volatile module-backed `DataService` settings from persisting into internal Flash and boot-looping stock firmware, while preserving user settings across Fenestra-enabled reboots. Direct raw SPI Flash controller commands from privileged EL1 code sit outside this boundary. Switch `Enable` to `Next Off` and reboot to permanently save stock settings into internal Flash.

## 8. Programmable `USB Debug` Binary Loader (`op = 9`) and Zero Camera-Specific Hooks in Core/Ports

- **Behavior:** All legacy camera-specific inline capture, sensor-trace, event-trace, and frame-trace hooks (and `hal->features` backdoors) are permanently omitted from Core and all five Ports. Generic read-only observation lives in Core (`src/observation.c`, Template 2 on all 5 targets + pure-data Template 1 on ZR), target-specific capture pipelines belong in external `.wlm` modules, and ad-hoc privileged probes use PTP RTOS monitor `op = 9` (`16` slots × `<= 16 MiB`, `bin_sync_icache()` strictly before `rtos_mmu_protect()` then `mmu_invalidate()`; slots are intentionally not auto-freed on disconnect/revoke, and partial `mmu_protect` failure marks a slot `FX_RTOS_BIN_DIRTY` and retains it until reboot).
- **Why:** Preserves thin pure-data Ports (`<= 24 KiB`), clean-room boundaries, and cross-body parity, while never returning partially protected or in-use executable pages to the stock RTOS heap.

## 9. In-Camera `Safe format` Is Media Cleanup, Not Filesystem Repair

- **Behavior:** When `Safe format` is `On` (card-boot default) on slot 0 (`"A:"`), intercepting `PrFILE2` `cmd 0x18` and `cmd 0x1e` deletes files/subdirectories strictly inside allowed media folders (`A:\DCIM`, `A:\CLIPDATA` on ZR, `A:\MISC`, stripping `ATTR_READ_ONLY` with best-effort restoration on failed `unlink`) and ensures `A:\DCIM` exists while preserving `A:\FENESTRA\` and `A:\SAPPLED.BIN`. Stock pass-through occurs **only** on slot 1 (`"B:"`), when `Safe format` is `Off`, or when `dir_open("A:\\FENESTRA")` returns explicit `FX_SAFE_FORMAT_MISSING` (`0x80000010`). Narrow Nikon `PrFILE2` decoding accepts ASCII/Latin-1 (`<= 0xFF`) and fails closed (`FX_SAFE_FORMAT_ERROR`) on any code unit `> 0xFF` without falling back to stock format.
- **Why:** Protects Fenestra and AnyZCam card files during routine clearing while ensuring transient driver errors or unsupported filenames never silently escalate into wiping the card.

## 10. Strict `A:\FENESTRA\` Scoping and ASCII `8.3` Rules for the FAT32 Module Shim

- **Behavior:** Mapping disabled modules between `<stem>.wlm.disabled` (exFAT) and `<stem>.off` (FAT32) applies **only** to direct children of `A:\FENESTRA\` in the module-catalog shim; public `camera.card.*` bindings remain bound to unmodified raw firmware APIs. FAT32 `~`-mangled SFNs and AppleDouble `._*.wlm` files are skipped; duplicate `<id>.wlm` + `<id>.wlm.disabled`/`.off` pairs are isolated regardless of enumeration order; disabled files trigger `0` file reads during activation discovery.
- **Why:** Prevents global `.off` rewriting from touching unrelated camera/user files and eliminates truncation aliasing on FAT32 cards.

## 11. Keyless `FNB3+FPI1` PIE DDR Payloads and `FxCorePort v4` Semantic ABI Decoupling

- **Behavior:** `BOOT.BIN` uses an unencrypted, unsigned `FNB3+FPI1` PIE DDR format (`24..256 B` extensible header, `<= 16 MiB` DDR image, `R_AARCH64_RELATIVE` relocation, W^X protection, IEEE CRC-32); legacy `FNB1`/`FNB2` drafts are rejected with `FX_INTEGRITY`. Thin Ports (`PORTS/P_<TAG6>.BIN`, `FxCorePort v4`, `144 B`) are validated against `application_sha256`, the 25-word `"FXPORT-ABI-v4:"` semantic `core_abi_sha256`, and whole-image IEEE CRC-32, resolving Core imports by 64-bit truncated `SHA-256("FXSYM:" + name)[0..8)`.
- **Why:** Keeps Fenestra keyless/open (CRC-32 detects accidental corruption, not adversarial card writers) while enabling zero-rebuild Core upgrades across all five camera targets.

## 12. Latched Early-Boot Diagnostics on the Control Page (`0x401ff000`)

- **Behavior:** `phase`, `core_stage`, `core_result`, and `FX_BOOT_GATE_READY` at `0x401ff000` record only the single early-boot handoff and attach pass and are not rewritten by later lazy GUI attachment.
- **Why:** Preserves root-cause telemetry for slow card mounts, barrier timeouts, or mid-`COMMITTING` aborts (`COMMIT_UNCERTAIN`, `ROLLBACK_FAILED`).

## 13. Bounded Shutdown Window, Sticky `B_<TAG6>.FLG`, Shutdown Cancel Safety, and Strict `Reset settings` Gating

- **Behavior:** Shutdown waits a bounded ~2 s window (`60 × 33` ticks across all five targets) before forwarding Nikon's shutdown event; failure to quiesce leaves `B_<TAG6>.FLG` on disk to force `Safe mode` on next boot. If `EVT_SHUTDOWN_CANCEL` arrives after `fx_port_startup_stop()` has already initiated worker-pool/on-demand shutdown, Core restores `startup->shutdown_epoch` and resumes `Module Manager` while deliberately keeping the stopped worker pool and `ON_DEMAND` controller latched off until reboot (never racing against half-torn-down worker threads). `Reset settings` (`FX_START_RESET`) is enabled **only** when all present `S_<TAG6>.0/1` slots report `FX_INTEGRITY`, preserving `B_<TAG6>.FLG` and any valid foreign-identity records.
- **Why:** Prevents a hung module from trapping power-off, avoids unsafe pool resurrection on cancelled shutdowns, and ensures transient `FX_IO` glitches never erase valid settings or another camera's journal.

## 14. 7-Row `About` Page, Contributors List Fallback, and Optional Easter Eggs

- **Behavior:** `About` (`0x7ffc` -> page `0x7002`) renders 7 rows (`Fenestra`, `Fenestra Contributors`, `Port`, `Port Contributors`, `License`, `Credits & Notice`, `Back`). Multi-contributor strings condense to `<first> et al.` on the menu row while single-contributor entries show verbatim. Both `Fenestra Contributors` (`0x7fe1`) and `Port Contributors` (`0x7fe3`) are always enterable: when Core or the Port explicitly attaches an active `FxAboutEasterEgg` (`56 B`), entering opens the easter egg; when `NULL` or empty (default), entering opens the full paged Contributors list (`FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS` / `FX_ABOUT_DOC_PORT_CONTRIBUTORS`).
- **Why:** Gives users clear attribution, complete multi-contributor visibility, Port/ABI diagnostics, and license text directly on-camera while keeping optional easter eggs opt-in without dead-end rows.

## 15. 5-ROM PTP Buffer Contract (`PTP_LEN_FN` vs `PTP_BUF_FN`)

- **Behavior:** Core's `fx_port_ptp_ensure_buffers()` queries only `capacity()` (`PTP_LEN_FN`, cold-verified immediate `0x1FFFF8` across all 5 stock ROMs) and **never** calls `payload()` (`PTP_BUF_FN`) outside an active USB PTP callback (where pre-USB `g_ptp_buf0 == NULL` returns `0x0c`). Extended buffers allocate a single 64 B-aligned slab down the `256 -> 64 -> 16 -> 1 KiB` OOM ladder strictly under lock order `ptp_ext_lock -> p->locked`, detaching and scrubbing safely on `USB Debug: Off`.
- **Why:** Eliminates pre-USB EL1 dereference crashes while delivering full `256 KiB` PTP throughput automatically across all five targets.

## 16. Declarative 4-Tier Module Lifecycle, Tiered Boot Barrier, and `INDEX.FXC` v2 Cache

- **Behavior:** Modules default backward-compatibly to `RESIDENT` (`0`) when `FX_MODULE_HEADER_FLAG_LIFECYCLE` (`bit 18`) is unset, and may opt into `ONESHOT` (`1`), `ON_DEMAND` (`2`, with `trigger_mask` bits `0..4`), or `DORMANT` (`3`). Core captures a single-pass `A:\FENESTRA\` directory snapshot (supplying `FxStartupFiles.dir_hint` to skip blind opens for absent journal files) and caches preflight metadata in `A:\FENESTRA\INDEX.FXC` v2 (`"FXIC"` `64 B` header + `<= 128` × `152 B` entries including `optional`, `stacks`, and `boot_flags`) keyed by hardware-accelerated IEEE CRC-32, `target_sha256`, and a 64-bit FNV-1a directory fingerprint — failing closed to full re-scan on any mismatch. Only modules requiring early-boot hooks/NOR (`FX_INDEX_CACHE_FLAG_EARLY`: `FX_MODULE_ENTRY_NATIVE`, `FX_SDK_NATIVE`, or `FX_SEG_NOR_DECL`) hold Nikon's boot barrier; when zero early modules are present, `boot_settled = 1` releases the camera immediately while `fx_startup_arm()`, Virtual NVM latch, deferred EL0 loading, and `INDEX.FXC` writeback execute asynchronously on the loader task (strictly arming `B_<TAG6>.FLG` before any module executes). `ON_DEMAND` menu triggers set atomic `s->pending_triggers` outside `GUI_MUTEX`, drained on the loader task.
- **Why:** Allows large multi-module cards (`N = 14..31`) to boot cleanly within Nikon's early-boot watchdog, 30-FCB cap, and finite RTOS RAM/TCB budgets — with near-zero power-on delay when no early-hook module is installed — without breaking existing v1–v4 `.wlm` packages or weakening crash-safe `B_<TAG6>.FLG` protection.

---

## 17. Distinction from Open / Deferred Items

| Item | Status | Notes |
| --- | --- | --- |
| Full physical-device hardware qualification (`physical_qualified: false`) | **Open** | Offline static, sanitizer, deterministic concurrency, 5-ROM disassembly, Unicorn, and 4-core QEMU gates pass; on-camera boot, shutdown, Safe Format, decoupled `USB Debug`, Virtual NVM, and multicore cache coherence require physical hardware qualification. |
| Large-directory Safe Format hardware timing | **Open** | `src/card_safe_format.c` holds at most 1 directory FCB (`FX_SAFE_FORMAT_BATCH = 256`); real-card throughput on multi-thousand-photo directories requires physical measurement. |
| Card controller physical power-loss durability (`STORE-01`) | **Open** | `write -> close -> reopen -> readback` confirms filesystem-visible bytes, not CFexpress/SD controller power-loss flush semantics. |
| EL2 (Hypervisor / Stage-2) native module privilege | **Deferred** | Post-v1.0 roadmap; rootless card-boot runs at Non-Secure EL1. |
| Separate raw NVMe / SPI Flash paths outside hooked firmware APIs | **Boundary** | PC formatting and direct EL1 hardware controller writes sit outside `PrFILE2` Safe Format and `DataService` NVM Guard hooks. |
| Standalone embedded builds (`*-fenestra-*.zplugin`) NVM guard / Safe Format | **Scope note** | Wired in Card-boot mode only (`manifest.json` publishes `safe_format_protection: false` / `nvm_persistence_guard: false` for embedded builds). |
| Camera-specific video pipeline C Ports | **Out of scope** | Core generalizes `camera.video.configuration`; body-specific video extensions belong in external `.wlm` / `.nor` modules. |
| macOS host CI qualification | **Open / Scope note** | Host PTP supports macOS via PyUSB/libusb; GitHub Actions CI gates Linux (`ubuntu-latest`) and Windows (`windows-latest`). |
| `src/native_linux.c` 96 B RX `dc ivac` live-DMA hardware check | **Open (HW gate)** | Fixed to pure `dc ivac` (skipping Device/NC `PAR_EL1` pages) and proven against 5-ROM OSCOM `POOL` layout (`0 B` header, 64 B-padded allocations, 96 B RX stride); live hardware DMA confirmation remains on the HW checklist. |
| `src/card_port_install.c` early-boot XIP BBM without peer-core park | **Open (HW gate)** | Migrates active XIP route pages with local IRQ/FIQ masking (`daifset #3`); stock NOR-worker peer-core parking shares a 4 KiB page with `callback_wrapper` (self-unmap risk) and its pre-`Create2nd` state requires hardware verification. |
| Intentional fail-closed contracts (`audio.c`, `native_rtos.c`, `FX_S_FILE_OPEN`) | **Intentional** | `audio.c` retains `STOPPING`/`CLOSING` on non-`FX_OK` driver returns; `native_rtos.c` stores `-tid` only after `create() > 0 && resume() != 0` so suspended stacks are never reused; Core `src/services.c` / `src/platform/common/port_services.c` `FX_S_FILE_OPEN`/`READ`/`CREATE` retain the fixed 32 B filename wire slot (`1 <= n <= 29`, `fx_service_name(file, 32u, 1)`). |
