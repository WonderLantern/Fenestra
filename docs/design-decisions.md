# Intentional design decisions and non-goals (Fenestra v1.0)

This document records behaviors of Fenestra v1.0 that are **deliberate design choices** — not bugs, missing fallbacks, or regressions. Reviewers, automated audits, and contributors should check this list before filing defects against these contracts. Separate items that remain pending qualification or explicitly deferred are listed in [Section 14](#14-distinction-from-open--deferred-items).

---

## 1. Frozen Core, unrestricted Port, per-model Loader, untouched `LOADER`

- **Behavior:** `FENESTRA/BOOT.BIN` (Core) contains no camera-specific addresses, menu indices, or `#ifdef` model branches and is byte-identical across supported EXPEED 7 targets (`zr-c110`, `z9-c532`). All per-model hooks, addresses, menu layouts, Safe Format sites, NVM guard masks, and FAT32 `8.3` catalog shims live in `PORTS/P_<TAG6>.BIN` (Port). Card-boot loaders (`<= 8 KiB` at `0x401fd000..0x401ff000`) allow per-model customization while leaving Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`) untouched.
- **Why:** Keeps multi-camera maintenance focused in Port files, avoids duplicating Core on a shared memory card, and minimizes flashed NOR surface (2 × `128 KiB` erase units in `MAIN`). Core intentionally encodes shared EXPEED 7 domain invariants (AArch64, 4 KiB pages, fixed `[0x401a0000, 0x401fd000)` arena, slot 0 `"A:"`, and profile ABI structs) rather than introducing runtime hardware abstraction layers that burn arena space.

## 2. Slot 0 (`"A:"`) exclusive boot

- **Behavior:** The card-boot loader boots exclusively from physical slot 0 (`"A:"`). It rejects multi-slot `boot_drives` configurations and never probes, opens, or waits on slot 1 (`"B:"`) during boot, even if slot 0 is empty or lacks `FENESTRA/BOOT.BIN`.
- **Why:** Eliminates ambiguous dual-card precedence and avoids adding boot latency when slot 1 holds media only or a second camera's card. Ordinary dual-card shooting and explicit `"B:"` file I/O remain unaffected.

## 3. Single boot-time master switch (`Enable`) — no mid-session activation

- **Behavior:** Fenestra exposes one boot-time `Enable` toggle (backed by the existing `FX_STARTUP_AUTO` bit in `S_<TAG6>.0/1`), defaulting to `Off`. Toggling `Enable` never loads or unloads modules in the current session — it only updates the next boot (`Off` ↔ `Next On` while inactive; `On` ↔ `Next Off` while active; `Safe mode` → `Next On` while clearing `B_<TAG6>.FLG`). Both camera Ports derive display status from the same canonical header-only precedence helper (`include/fenestra_startup_ui.h`), holding `command` non-zero across both command queuing and journal I/O completion so `Saving` covers the full write/publish duration, overlapping duplicate requests return `FX_BUSY` identically on both ZR and Z9 (`START-06`), and `Save error` surfaces if journal write or `B_<TAG6>.FLG` unlink fails (without advancing in-memory `desired` or prematurely reporting `Next On`, so pressing `Enable` again retries recovery cleanly). There is no `Activate` action, `FX_START_ACTIVATE`, or `FX_BOOT_ACTIVATE`. Once early boot settles, reopening the Fenestra menu or mounting a card later may re-inspect journal status (`Card error` → `Off` / `Next On` / `Safe mode`) but intentionally **never** launches modules after Stage-4 (`Create2nd`) has started.
- **Why:** Users can already toggle individual `.wlm` packages inside `Modules` while Fenestra is `Off`. Eliminating mid-session activation ensures modules run on one deterministic early-boot lifecycle before Nikon initializes Stage-4 camera subsystems, preventing hooks that expect pre-`Create2nd` state from behaving differently depending on when the user pressed `Activate`.

## 4. No general hot-unloading of loaded modules or retained native assets

- **Behavior:** Disabling a module in `Modules` or flipping `Enable` to `Next Off` takes effect only after a reboot. Likewise, published dynamic text banks, hooks, UI storage, and uncertain native resources owned by a stopped or faulted module remain allocated/retained until reboot (no `free()` of memory still potentially reachable from stock firmware tasks).
- **Why:** Stock Nikon RTOS tasks read published menu descriptors, text tables, and hook dispatch slots without external reference counting. Retaining published storage until reboot trades bounded heap memory for freedom from EL1 use-after-free crashes.

## 5. Per-module fault isolation and Non-Secure EL1 ceiling

- **Behavior:** When a `.wlm` faults, Fenestra records its first error, stops only that module, and retains only its uncertain native resources instead of invoking a global Panic takeover; unrelated modules and `USB Debug` continue operating. Card-loaded `v4` native resident modules execute directly at Non-Secure EL1 (the same privilege level as stock RTOS code) with no separate MMU sandbox.
- **Why:** A single misbehaving module should not take down diagnostics or unrelated features. Conversely, Nikon cold boot hands `MAIN` over at EL1 with no hypervisor vectors installed, so native `v4` modules are trusted privileged code by contract; isolated user-mode execution belongs to EL0 SDK modules (`v1`/`v2`).

## 6. Decoupled `USB Debug` availability

- **Behavior:** `USB Debug` can be toggled `On`/`Off` whenever the Port `State` is initialized and the camera is not shutting down — including when `Enable` is `Off`, when zero modules are enabled, when the card journal reports `Card error`, or when `B_<TAG6>.FLG` forced `Safe mode`. Both targets drive `fx_ptp_poll()` from a single persistent port worker thread (no second polling call inside `zr-c110`'s module worker). On `zr-c110`, capture overlay hooks remain gated on *modules* active (`fx_c110_menu_modules_active()`), and module-only demo debug queries (`FX_PTP_DIAGNOSTICS..FX_PTP_READ_REGION`) intentionally return `FX_PTP_CLOSED` when no module runtime is running.
- **Why:** Debugging a failed boot, inspecting memory in `Safe mode`, or running one-shot `op = 9` probes must not require enabling `.wlm` modules first.

## 7. Latched stock `DataService` internal-NVM write/erase suppression (anti-`FEN-CASE-0001`)

- **Behavior:** In card-boot mode, the moment the first enabled, capability-compatible `.wlm` module begins loading during early boot, the Port monotonically sets `nvm_guard_latched = 1` for the entire remainder of that boot — **including power-off shutdown** (it is never cleared before hardware reset, even if a module faults or stops after loading). Both Card Ports surface this latch directly via the read-only `Settings` menu row (`Volatile` when latched, `Normal` otherwise; never inferred from `Enable`), and `manifest.json` explicitly records `nvm_persistence_guard` (`true` for card-boot, `false` for standalone embedded). While latched, Nikon's low-level internal-NVM primitives (`write_schema`, `write_block`, and `erase_block`) return virtual success (`1`) without touching internal Flash whenever `block_id` matches the target's verified `DataService` persistent block table (11 block IDs on `zr-c110`, 9 on `z9-c532`, including Movie group `0x0f`). Consequently, camera setting changes made during a module-loaded boot apply normally in **volatile RAM** for the entire session, **intentionally do not persist across a reboot**, and revert to the last saved stock baseline. Non-`DataService` internal-NVM blocks pass through unchanged, and boots where no enabled compatible `.wlm` loads (`Enable: Off`, `Safe mode`, or all modules disabled) persist stock settings normally.
- **Why:** Prevents the `FEN-CASE-0001` boot-loop class where a `.wlm` stores extension-only or volatile-table-backed `DataService` settings (such as non-stock video codecs/resolutions) that stock firmware flushes to internal Flash and reloads on a subsequent boot when the card is removed, Fenestra is `Off`, or the `.wlm` is disabled — including across mid-session saves and sudden battery pulls. Because returning virtual success avoids spurious Nikon NVM error codes (`0x291d`, PTP failures), users who want to update permanent stock camera settings intentionally switch `Enable` to `Next Off`, reboot, change and save their settings on a clean stock boot, then switch `Enable` back to `Next On`.
- **Explicit boundary:** This guard does not try to save volatile RAM changes into Flash with heuristic allowlists (because latent stock enum values with `NULL` resource banks can pass stock setter checks), nor can it block privileged EL1 code (a native `v4` module or a `USB Debug` probe) that drives the SPI NOR controller directly beneath the stock NVM API. Standalone `.wlm` modules should persist module-owned preferences on the memory card and re-apply extension modes after boot.

## 8. Programmable `USB Debug` binary loader (`op = 9`) lifecycle and trust model

- **Behavior:**
  - Hardcoded `zr-c110` `--sensor-trace` and `--event-trace` hooks are disabled by default in `fenestra.py dist` (opt-in on custom builds); ad-hoc probes use PTP RTOS monitor `op = 9`.
  - Uploaded executable slots (`FX_RTOS_BIN_SLOTS = 4`, up to `1 MiB` each) are intentionally **not** automatically freed on PTP disconnect, host timeout, or `fx_rtos_revoke()`.
  - If `mmu_protect()` fails partway through `PREPARE` or fails to restore `orig_attr` during `FREE`, the slot transitions to `FX_RTOS_BIN_DIRTY` (`3`), invalidates TLBs, and refuses heap release (intentionally leaking that allocation until reboot).
  - Uploaded binaries execute unsigned at privileged EL1 (matching existing `op = 3` write + `op = 5 kind = 1` native call).
- **Why:** Auto-freeing on disconnect could reclaim pages still executing on a revoked worker task or referenced by a `--keep` resident hook/callback; freeing read-only or executable pages back to the stock RTOS heap would corrupt or fault subsequent stock allocations; `USB Debug` itself is an explicit local opt-in privileged diagnostic interface, not an untrusted sandbox.

## 9. In-camera `Safe format` is media cleanup, not filesystem repair

- **Behavior:** When `Safe format` is `On` (default in card-boot mode; `safe_format_protection: true` in `manifest.json`, `false` for standalone embedded) and the target is slot 0 (`"A:"`), intercepting `PrFILE2` `cmd 0x18` (logical format) and `cmd 0x1e` (MBR + partition format) deletes files and subdirectories strictly inside the target's allowed media folders (`A:\DCIM`, `A:\CLIPDATA` on ZR, `A:\MISC`, stripping FAT read-only attribute `0x01` and performing best-effort attribute restoration if `unlink` still fails), verifies/recreates empty `A:\DCIM`, and leaves `A:\FENESTRA\` and `A:\SAPPLED.BIN` intact without reinitializing the MBR, partition table, or FAT/exFAT metadata.
- **Fail-closed & storage-profile rules:** Pass-through to stock destructive format happens **only** for slot 1 (`"B:"`), when `Safe format` is switched `Off`, or when `dir_open("A:\\FENESTRA")` returns explicit `FX_SAFE_FORMAT_MISSING` (`0x80000010`). Any other probe error fails closed and returns a non-zero status. Media entries without a usable ASCII 8.3 SFN whose UTF-16LE LFN is non-ASCII or `> 63` characters intentionally abort cleanup with a non-zero error and **never** fall back to stock format; files unlinked before that entry are not rolled back.
- **Why:** Preserves Fenestra and AnyZCam card files during routine in-camera card clearing while guaranteeing transient driver errors or unexpected filenames never silently escalate into wiping the card. Users needing genuine filesystem repair or repartitioning explicitly toggle `Safe format` to `Off` first.

## 10. Strict `A:\FENESTRA\` scoping and ASCII `8.3` rules for the FAT32 module shim

- **Behavior:** Mapping disabled modules between `<stem>.wlm.disabled` (exFAT) and `<stem>.off` (FAT32) applies **only** to direct children of `A:\FENESTRA\` in the Fenestra module-catalog/Port shim (`include/fenestra_port_card_shim.h`, `src/native_modules.c`). Public `camera.card.*` module bindings point to unmodified raw firmware file APIs. FAT32 short-name-mangled `.wlm` entries containing `~` and macOS AppleDouble `._*.wlm` entries are skipped during discovery. Duplicate `<id>.wlm` + `<id>.wlm.disabled` pairs are isolated (neither copy activates, regardless of enumeration order).
- **Why:** Rewriting `.off` globally would break unrelated user or camera files on `A:` or `B:`. Skipping `~`-mangled SFNs prevents ambiguous truncation aliasing on FAT32 cards (keep `.wlm` stems `<= 8` ASCII characters on FAT32).

## 11. Keyless `FNB3` extensible CRC-32, no `FNB1`/`FNB2` fallback, and lockstep Core/Port pairing

- **Behavior:** `FENESTRA/BOOT.BIN` uses an unencrypted, unsigned `FNB3` extensible header (`24..256 B`, 4-byte aligned, with split lower-16 mandatory / upper-16 advisory `flags`) carrying an IEEE 802.3 CRC-32 over `[0, 20)` followed by `[24, file_bytes)` (protecting the base header, any future extension metadata `[24, header_bytes)`, and the entire flat image). Legacy `FNB1` images and pre-release draft `FNB2` payloads are rejected with `FX_INTEGRITY` with no compatibility fallback; unknown mandatory flags fail closed with `FX_CAPABILITY`. `PORTS/P_<TAG6>.BIN` must match the exact `core_sha256` of `BOOT.BIN`, the exact `application_sha256` of camera firmware, and its own whole-image IEEE CRC-32 (`fx_core_port_validate()`).
- **Why:** Fenestra is intentionally keyless/open (CRC-32 guards against accidental truncation, partial writes, or bit flips, not malicious adversaries with write access to the card). Making `FNB3` extensible before v1.0 freezes (together with `FxCardPayloadBoot` and control-page `+28/+32` capability negotiation) allows future `1.x` metadata extensions without forcing a NOR loader re-flash, while omitting `FNB1`/`FNB2` downgrade branches ensures a flipped header byte cannot skip CRC verification over `entry_offset` or `flags`. Lockstep SHA-256 pairing removes the complexity and attack surface of an embedded ELF dynamic linker in early boot.

## 12. Latched early-boot diagnostics on the control page (`0x401ff000`)

- **Behavior:** `phase`, `core_stage`, `core_result`, and `FX_BOOT_GATE_READY` at `FX_BOOT_CONTROL_ADDRESS` (`0x401ff000`) record only the single early-boot handoff and attach pass. They are intentionally **not** rewritten later if lazy GUI attachment finishes after `FX_BOOT_STAGE_ATTACH_DEFERRED` (`FX_TIMEOUT`).
- **Why:** Keeping early-boot telemetry monotonic/latched preserves root-cause evidence of slow mounts, barrier timeouts, or mid-`COMMITTING` aborts (`FX_BOOT_GATE_COMMIT_UNCERTAIN`, `FX_BOOT_GATE_ROLLBACK_FAILED`). Inspect the Fenestra menu or PTP status query for live runtime state.

## 13. Bounded shutdown window, sticky `B_<TAG6>.FLG`, and strict `Reset settings` gating

- **Behavior:**
  - Shutdown waits only a bounded window (~500 ms: 15 × 33 ticks on `zr-c110` and matching bounded polling on `z9-c532`) for modules and `USB Debug` transports to quiesce before forwarding Nikon's shutdown event. If shutdown does not finish in time, `B_<TAG6>.FLG` is intentionally left on disk (after `cleanup_window` clears), forcing `Safe mode` on the next boot.
  - The in-camera `Reset settings` row stays disabled during normal operation and on raw `FX_IO` errors. It is enabled **only** when all present `S_<TAG6>.0/1` journal slots report `FX_INTEGRITY`, resets solely the current firmware tag to defaults (`Enable: Off`), preserves any existing `B_<TAG6>.FLG` (leaving `Enable` in `Safe mode` until explicitly re-enabled), and refuses to unlink valid foreign-identity config slots or boot flags.
- **Why:** A hung task must never trap the camera powered on draining the battery or corrupting media, and a transient card-read glitch (`FX_IO`) must never offer a button that destroys valid user configuration or another body's slot file on a shared card.

---

## 14. Distinction from open / deferred items

Unlike Sections 1–13 above, the following items are **known gaps or deferred roadmap scope** (not claimed as solved or permanent features):

| Item | Status | Notes |
| --- | --- | --- |
| Full physical-device hardware qualification (`QA-03`) | **Open** | Host C/Python tests, preimage/block-mask checks, standalone Unicorn menu checks, and `.zplugin` replay pass offline; end-to-end on-camera boot, shutdown, Safe Format, decoupled `USB Debug`, and latched `DataService` NVM guard execution still require physical hardware testing. |
| Large-directory Safe Format hardware timing (`FS-11`) | **Open** | `src/card_safe_format.c` holds at most one directory FCB (`FX_SAFE_FORMAT_BATCH = 256`); real-card throughput on multi-thousand-photo directories will be measured on hardware during device qualification. |
| Card controller physical power-loss durability (`STORE-01`) | **Open** | Startup journal `write → close → reopen → readback` confirms filesystem-visible bytes only, not underlying NVMe/SD/CFexpress controller cache flush semantics. |
| EL2 (Hypervisor / Stage-2) native module privilege | **Deferred** | Documented as post-v1.0 roadmap in [native-extensions.md](native-extensions.md); rootless card-boot runs at Non-Secure EL1. |
| Separate raw NVMe / SPI Flash paths outside hooked firmware APIs | **Boundary** | Safe Format guards `PrFILE2` `cmd 0x18`/`0x1e`, and the NVM guard covers stock `DataService` NVM primitives (`write_schema`, `write_block`, `erase_block`); PC formatting or direct EL1 hardware controller writes sit outside those hooks. |
| Standalone embedded builds (`*-fenestra-*.zplugin`) NVM guard / Safe Format | **Scope note** | Both the `PrFILE2` Safe Format gates and the latched `DataService` NVM persistence guard are wired in the recommended card-boot Port builder (`host/build_card_fenestra.py`), and `manifest.json` explicitly publishes `safe_format_protection: false` / `nvm_persistence_guard: false` for embedded builds. |
| `FX_EVENT_STOP` delivery ahead of `fx_service_stop()` (`ARCH-14`) | **Deferred (v1.1)** | Shutdown currently invokes `fx_service_stop()` directly without queueing a prior `FX_EVENT_STOP`; the latched `DataService` NVM guard already prevents stock NVM poisoning even without a graceful module stop callback. |
| macOS host CI qualification (`QA-05`) | **Open / Scope note** | Automated GitHub Actions CI covers Linux (`ubuntu-latest`) and Windows (`windows-latest`); macOS host builds/tooling are not CI-gated in v1.0. |
