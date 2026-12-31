# Engineering Lessons and Permanent Invariants

This document distills recurring systems-engineering failures encountered while designing, modularizing, and hardening Fenestra v1.0 for bare-metal AArch64 EXPEED 7 camera firmware. Every entry follows a strict **Pitfall -> Root Mechanism -> Hard Invariant -> Automated Guard** chain so future contributors and port authors do not repeat already-solved defects.

All offline verification methods summarized here (static analysis, sanitizers, instruction-level emulation, multi-ROM disassembly, and 4-core QEMU) provide strong regression proof but remain **`physical_qualified: false`** until validated on target camera hardware.

---

## 1. Enforcing True Binary Architecture Boundaries

### 1.1 Header-Only Linting Permits "Fake Thin Ports"

- **Pitfall:** Refactoring shared port C files into `src/platform/common/` satisfied `#include` dependency checks while compiled per-firmware Port binaries (`PORTS/P_<TAG6>.BIN`) still measured `95–133 KiB` with `246–257` Core imports and `81` hook routes — duplicating ~84% of Core runtime logic into every camera Port.
- **Root Mechanism:** Source-level `#include` hygiene does not govern linker composition. Compiling shared runtime translation units into each Port silently defeats card-only Core updates: fixing a bug in `BOOT.BIN` leaves stale copies frozen inside every `P_<TAG6>.BIN`.
- **Hard Invariant (`FxCorePort v4`):**
  - All shared runtime code (`128` translation units in `CORE_SHARED_SOURCES`, including `private_call.S`, `user_call.S`, `card_safe_format.c`, `nvm_guard.c`, `platform_native.c`, `card_port_install.c`, `card_port_xip.c`, and all `src/platform/common/port_*.c`) compiles **exclusively** into the single shared universal `BOOT.BIN`.
  - `PORT_COMMON_SOURCES` is strictly empty (`()`).
  - Every compiled thin Port `P_<TAG6>.BIN` must satisfy binary ELF ratchets: **`<= 24 KiB`**, **`<= 25` dynamic Core IAT imports**, and **`0` Core runtime C functions** compiled into the Port ELF (current EXPEED 7 thin Ports measure `21,308–21,328 B`, `22` imports, `52` routes, and a `1,248 B` veneer island).
- **Automated Guard:** `host/verify_architecture_boundaries.py --ratchet-check --core-elf <main.elf> --port-pair <P_*.BIN>:<port.elf>` (inspects linked ELF symbols and section sizes directly with `llvm-nm` / `llvm-size`), enforced in `tests/test_architecture_boundaries.py`.

### 1.2 Camera-Specific Feature Hooks Inside Core or Ports

- **Pitfall:** Early prototypes placed camera-specific capture, sensor-trace, and event-trace hooks directly in Core and one camera Port, introducing per-model feature backdoors (`hal->features`) and asymmetric behavior across sibling EXPEED 7 bodies.
- **Root Mechanism:** Conflating a camera-agnostic runtime framework (`BOOT.BIN` + thin pure-data `P_<TAG6>.BIN`) with feature plugins (`.wlm` modules) ties Core maintenance to single-firmware offsets and breaks cross-body parity.
- **Hard Invariant:** Core and all Ports contain **zero** camera-specific capture/trace hooks or feature-extension backdoors. Feature policies belong in external `.wlm` modules; ad-hoc EL1 probes use the generic `USB Debug` binary loader (`FX_PTP_RTOS_MONITOR`, `op = 9`). Module-side helper codecs (such as `src/capture_profile.c`) are exported exclusively in the standalone SDK and excluded from `CORE_SHARED_SOURCES`.
- **Automated Guard:** `host/core_sources.py` allowlists, `host/verify_architecture_boundaries.py`, and `tests/test_sdk_cpp17_and_abi.py`.

### 1.3 Silent Core-to-Port ABI Drift

- **Pitfall:** Adding fields to a Core-owned struct shared across the Core/Port boundary left `core_abi_sha256` unchanged when that struct was absent from `fx_core_abi_descriptor`, allowing an older Port to misalign adjacent fields in `FxPortState`.
- **Root Mechanism:** Semantic ABI hashing only protects structs and offsets explicitly enumerated in the digest descriptor (and by design cannot detect same-width field swaps or undocumented padding reinterpretation).
- **Hard Invariant:** Mutable Core-internal subsystems live behind the opaque Core-allocated `FxCoreRuntime` handle; every struct crossing `FxCorePort v4` (`144 B`) — `FxPortServicesV4` (`264 B`), `FxPortHal` (`264 B`), `FxPortBoardProfile` (`584 B`), `FxPortAboutInfo` (`48 B`), `FxAboutEasterEgg` (`56 B`), `FxPortInstallSpec` (`192 B`), `FxPortSafeFormatSpec` (`88 B`), `FxPortNvmSpec` (`160 B`), `FxPortNorBoardSpec` (`80 B`), `FxPortObservationProfile` (`80 B`), `FxNamedBinding`, and native GUI descriptors — has its `sizeof` and key offsets hashed into the 25-word (`100 B`) `"FXPORT-ABI-v4:"` descriptor in `src/core_port.c`.
- **Automated Guard:** `tests/test_card_payload.py` (ABI mismatch & Core internal-refactor compatibility tests) and `host/verify_architecture_boundaries.py` (`abi_words=25` + `core_abi_sha256` check).

---

## 2. Four-Scale Zero-Mock Verification

### 2.1 Python Mocks Hide Deleted Protocol Operations and Unwired Core APIs

- **Pitfall:** During a refactor, three `FX_PTP_*` operations (`DIAGNOSTICS`, `REGIONS`, `READ_REGION`) were silently dropped, observation requests on non-ZR targets rejected valid segments, and `fx_ptp_attach_buffers()` had **zero** production callers anywhere in firmware — yet host unit tests, Python transport mocks, and mutation scores all reported green.
- **Root Mechanism:**
  1. Host CLI tests connected to fake Python server mocks instead of compiled AArch64 `BOOT.BIN` + `P_<TAG6>.BIN`.
  2. Unit tests invoked `fx_ptp_attach_buffers()` directly without verifying that any production code path actually called it.
  3. Advertised capability bitmasks (`FX_PTP_CAPABILITIES = 511`) were never cross-checked 1:1 against operations actually succeeding on the compiled binary.
- **Hard Invariant:**
  - Every user-facing protocol must be exercised by the **unmodified production host CLI** talking directly to **compiled AArch64 binaries** (Scale-2 Unicorn and Scale-4 QEMU).
  - **Capability Truth Invariant:** advertised capability bits must equal the exact set of operations succeeding end-to-end (an extra advertised bit or missing working op fails the test).
  - **Zero Dead Core Exports (`R-BIN-01`):** every exported Core function in `BOOT.BIN` must have at least one live caller or valid IAT consumer.
  - E2E tests must exercise real `FxCorePort v4` NULL-fallback descriptor paths (this directly caught an unguarded `NULL` function pointer dereference in RTOS debug initialization).
- **Automated Guard:** `tests/test_usb_debug_9of9_parity_e2e.py`, `host/verify_architecture_boundaries.py --core-elf`, `host/run_binary_e2e.py`, and `host/run_qemu_virt_full_binary_e2e.py`.

### 2.2 Empty Checks, Swallowed Return Values, and Unscoped Equivalent-Mutant Proofs

- **Pitfall:**
  - Concurrency harnesses cast `(void)fx_rtos_request(...)`, checking only sanitizer cleanliness while silently masking `FX_PTP_BUSY` regressions caused by a transient busy pulse.
  - Some tests copied production snippets into mock structs or checked source substrings instead of compiling and executing real production `.c` files.
  - An unscoped equivalent-mutant proof entry in `host/run_auto_mutation_sweep.py` later matched a real null-pointer-dereference mutant in a refactored function (`sync_fenestra_egg()`).
- **Root Mechanism:** A check that cannot fail on a known bad mutant provides zero regression protection.
- **Hard Invariant:**
  - Every critical positive invariant is paired with an executable negative-control mutant (`R-TEST-01..04`).
  - Tests must never discard return codes of production APIs under test or silently downgrade to text assertions when a compiler/runner is missing (`FENESTRA_STRICT_TESTS=1`).
  - Equivalent-mutant waivers must use context-scoped (`prev_line`-anchored) entries (`SCOPED_EQUIVALENT_PROOFS`) and be re-audited whenever the target function changes.
- **Automated Guard:** `host/verify_test_quality.py`, `host/verify_mutation_kill_rate.py`, `host/run_auto_mutation_sweep.py --self-test`, and `fenestra.py verify --strict`.

---

## 3. Deterministic Concurrency and Bare-Metal `_Atomic` Safety

### 3.1 Why Host ThreadSanitizer Misses Bare-Metal Lock-Order Deadlocks and `try_lock` Leaks

- **Pitfall:** Clean TSan runs missed real multi-threaded failures: inverted lock ordering between `ptp_ext_lock` and `p->locked`, `768 KiB` PTP slab retention leaks when a `try_lock` failed on a stale completion path, lazy-initialization races in `port_about_ui.c`, and concurrent `op = 1` / `revoke` races in `native_linux.c`.
- **Root Mechanism:** ThreadSanitizer detects unsynchronized memory accesses (data races), not lock-order inversions across custom C11 `_Atomic` spinlocks, non-recursive firmware benaphore re-entry, leaked resources on `try_lock` miss paths, or lock-free state-machine deadlocks/ABA.
- **Hard Invariant:** Every concurrent state machine is verified by **both** (a) deterministic lock-contention matrices, exhaustive small-state Cartesian interleavings, and post-shutdown `live_allocs == 0 && quiesced() == 1` assertions, and (b) instruction-quantum preemptive AArch64 Unicorn execution (`17..257`-instruction quanta with per-quantum `CLREX` to break load-exclusive/store-exclusive loops).
- **Automated Guard:** `tests/test_deterministic_concurrency_checker.py` and `host/run_binary_chaos_preempt.py`.

### 3.2 Stop-Loss Rule: Rewrite the State Table Instead of Stacking Local `if` Patches

- **Pitfall:** Repeated local `if` patches to a multi-field lifecycle state machine (`src/resident.c`) repeatedly introduced inverse regressions (missing fault wakeups, early returns stalling `FX_RESIDENT_LOADING`, shutdown loops ignoring `FX_RESIDENT_FAULT`, and no-op `fx_platform_wake()` calls where `wake_callback` had never been bound).
- **Root Mechanism:** Spreading coupled invariants across independent booleans and integer fields creates unobserved state combinations.
- **Hard Invariant:** If a state machine fails to converge after two targeted fixes, stop patching branches immediately. Write out the full state transition table, pack coupled lifecycle flags into a single atomic control word (or serialize under one lock), audit all four sides of every wakeup (`sender -> binding site -> waiter -> edge consumption`), and exhaustively test the state matrix under TSan.
- **Automated Guard:** Single-word atomic `ctrl` in `src/resident.c`, single-word `fenestra_shutdown_epoch.h`, and `tests/test_model_resident_wake.py`.

### 3.3 Spinlocks Over Blocking I/O or RTOS Mutexes

- **Pitfall:** Holding an unbounded busy-wait spinlock across blocking card I/O (`nvm_virtual.c`) or across Nikon's blocking `GUI_MUTEX` (`native_scene.c`) risks fixed-priority starvation deadlocks and `2,000 ms` watchdog expiry on a preemptive RTOS.
- **Root Mechanism:** Under strict fixed-priority scheduling, a higher-priority thread spinning on an `_Atomic` flag preempts the lower-priority lock holder forever.
- **Hard Invariant:** Never invoke blocking card I/O, `GUI_MUTEX`, `TASK_CREATE`, heap allocation, or external callbacks while holding a private CAS spinlock or IRQ-disabled critical section. Release the spinlock (or use an atomic pending-trigger bitmask drained by the loader task, as `port_menu_ui.c` does for `ON_DEMAND` triggers) before blocking.
- **Automated Guard:** `src/platform/common/port_menu_ui.c` (`s->pending_triggers`), `src/platform/common/port_ptp_shell.c` (`ptp_ext_lock -> p->locked` bounded yielding), and `tests/test_wsl_sanitizers.py`.

### 3.4 Lock-Free Reads of Unpinned Objects (Concurrent UAF)

- **Pitfall:**
  - `fx_hooks_owner_count()` (`src/hooks.c`) dereferenced `cell->slot` without first checking `cell->state >= 3` (installed/retained), racing with concurrent `hook_detach()` freeing an unpublished (`state == 2`) `Hook`.
  - `port_module_ui.c` and other slot readers accessed `s->workers[i]` / `s->residents[i]` without pinning `slot_readers` or using acquire loads, racing with module reclamation.
  - `src/nor_redirect.c` reversed Dekker ordering on `active_copiers` and omitted pinning on a DDR readback helper.
  - Inserting a node into an un-removable permanent list before all fallible initialization finished caused heap UAF on cleanup rollback.
- **Root Mechanism:** Reclaiming memory concurrently with lock-free readers requires a strict bidirectional barrier protocol and uniform pinned accessors at **every** reader site.
- **Hard Invariant:**
  - Any lock-free slot reclamation uses Dekker `seq_cst` pinning (`fx_port_slot_read_enter/leave` + atomic `fx_port_slot_{worker,service,owner,resident}`) or monotonic lifetime proofs (`cell->state >= 3` acquire load before dereferencing `cell->slot` in `src/hooks.c`).
  - Permanent lists only link objects after every fallible setup step has succeeded.
  - Fixing one reader site requires a whole-repository search to convert every sibling reader to the same pinned accessor in the same change.
- **Automated Guard:** `tests/test_wave6_core_perf_lifecycle.py` (`test_05`, `test_06`), `tests/test_wsl_sanitizers.py`, and `tests/test_deterministic_concurrency_checker.py`.

### 3.5 Transient Busy Pulses, Dirty Failure States, and `EVT_SHUTDOWN_CANCEL`

- **Pitfall:** Setting `worker_busy = 1` before winning `CAS(QUEUED -> RUNNING)` in `native_rtos.c` caused periodic `FX_PTP_BUSY` / false non-quiescence every `10 ms`; failing task creation cleared `task = 0` while leaving `closed = 1` and `phase = IDLE` (permanently non-quiesced); `EVT_SHUTDOWN_CANCEL` left stale `shutdown`/`ABORT` flags that broke a second shutdown; `op = 6` Linux revoke failed to release `stage_raw`.
- **Root Mechanism:** Updating auxiliary status flags before committing the primary state transition creates observable impossible states, and non-reentrant shutdown flags fail when the user cancels power-off.
- **Hard Invariant:** Only the winner of a primary state CAS may transition busy/active flags (use explicit transient states where needed); shutdown and `SHUTDOWN_CANCEL` must be idempotently repeatable; `quiesced()` must remain reachable on every error, cancellation, and task-creation-failure path.
- **Automated Guard:** `tests/test_deterministic_concurrency_checker.py`, `tests/test_loader_lifecycle.py`, and `host/run_binary_chaos_preempt.py`.

### 3.6 Bounded Buffers, Shift Widths, and Concurrent Bitmaps

- **Pitfall:** Implicit destination-buffer sizes led to stack overflows (`memset(file, 0, 64)` into a 32-byte caller buffer); 32-bit bitmasks silently truncated 34-row tables or risked `1u << 32` UB; combining concurrent bitmap snapshots via XOR (`1 ^ 1 == 0`) cleared live allocation bits.
- **Root Mechanism:** Missing explicit capacity parameters, unchecked shift widths, and non-monotonic bitmap updates.
- **Hard Invariant:** Every buffer-writing helper accepts an explicit `out_cap` parameter; bitmask widths are enforced via `_Static_assert`; concurrent allocation bitmaps use locking or monotonic atomic OR commits (never cross-snapshot XOR).
- **Automated Guard:** `tests/test_card_payload.py`, `tests/test_wsl_sanitizers.py`, and `-Wall -Wextra -Werror -fsanitize=address,undefined`.

---

## 4. Multi-Firmware ARMv8 Hardware Contracts

Never extrapolate one camera firmware's internal ABI to sibling models or minor revisions. Every contract below is independently verified across all five registered EXPEED 7 stock ROMs (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) by `host/verify_target_rom_contracts.py`.

| Hardware Contract | Root Mechanism / Hazard | Hard Invariant | Automated Guard |
| --- | --- | --- | --- |
| **Stock PTP Buffer Contract** | Across all 5 ROMs, `PTP_LEN_FN` (`capacity()`) returns immediate `0x1FFFF8` (`2,097,144 B`), whereas `PTP_BUF_FN()` (`payload()`) returns unaligned `0x0c` before USB initialization (`g_ptp_buf0 == NULL`). Dereferencing `0x0c` crashes EL1. | Core queries **only** `capacity()` outside active USB PTP callbacks and **never** calls `payload()` pre-USB. Extended buffers use `fx_port_ptp_ensure_buffers()` (`256 -> 64 -> 16 -> 1 KiB` OOM ladder under `ptp_ext_lock -> p->locked`). | `host/verify_target_rom_contracts.py` + `tests/test_usb_debug_9of9_parity_e2e.py` |
| **OSCOM Shared `POOL` Cacheability** | Across all 5 ROMs, OSCOM `POOL` is WB-Cacheable with `0 B` in-band allocator headers, 64 B-padded RTOS allocations, and 96 B (`0x60`) RX ring stride. Issuing `dc civac` on RX lines risks writing dirty CPU cache bytes over live DMA logs. | `src/native_linux.c` `read_invalidate()` uses **pure `dc ivac`** (skipping Device / Normal-NC pages via `PAR_EL1` check) and never `dc civac`. | `tests/test_rom_contracts_and_hw01.py` |
| **SOLID RO Code & Multi-Root BBM** | SOLID XIP pages are mapped `AP[2:1] = 11` (RO) and multiple private `TTBR0_EL1` roots coexist across RTOS tasks. Updating a live block entry in place violates ARMv8 Break-Before-Make (BBM); dereferencing raw `TTBR0_EL1` physical addresses as VAs faults. | All L2->L3 splits and permission updates execute `0 -> dsbs/TLBI -> new descriptor` across all roots under `fx_native_mmu_lock_enter` / `fx_native_mmu_lock_leave` using pre-allocated `FxNativeL3Pool` tables (`<= 4096`) allocated strictly outside spinlocks. | `tests/test_xip_mmu_bbm_fault_exhaustion.py` + `tests/test_qemu_el1_mmu_smp.py` |
| **`op = 9 PREPARE` Cache/MMU Order & SIMD** | Running `dc cvau` *after* restricting a mapping to execute-only or read-only risks faults; stale TLBs/I-cache execute old code; invoking NEON/FP with `CPACR_EL1.FPEN` disabled (`bit 20 == 0`) traps EL1. | `bin_sync_icache()` (`dc cvau` + `dsb ish; ic ialluis; dsb ish; isb`) executes **strictly before** `rtos_mmu_protect()` drops write permission to RX, followed by `mmu_invalidate()`. `TTBR0_EL1` switches always execute `isb`. `op = 11` checks `CPACR_EL1` bit 20 before SIMD calls. | `tests/test_r9_fixes.py` + `tests/test_usb_debug_9of9_parity_e2e.py` |
| **Early-Boot Watchdog & Frozen Loader Ceiling** | Nikon's `AppSeq` Step-4 enforces a `2,000 ms` cross-worker barrier; pre-power `DRIVE_STATUS` returns `0x80001003` or `0x80001005` (`PENDING`); the `LOADER` slot at `0x401fd000..0x401ff000` is strictly `8,192 B`. | Step-4 wait is capped at `STEP4_BARRIER_MS = 600`; pre-power `PENDING` passes straight through with `0` waits; cold boots spawn on `PowerOnBoot -> CardMountComplete` within `POWER_WINDOW_MS = 10000`. The 4 Frozen Card Loader C files + 20-header closure stay immutable (`<= 8,192 B`, `data_bss = 0`, `simd_fp = 0`). | `host/verify_frozen_loader.py` + `tests/test_loader_lifecycle.py` |
| **Non-Recursive `GUI_MUTEX` & No `del_tsk`** | Stock `GUI_MUTEX` is a non-recursive benaphore, and EXPEED 7 exposes no generic safe `del_tsk` contract to reclaim RTOS task control blocks. Repeated `TASK_CREATE` leaks TCBs; freeing a task's active stack from inside that task crashes immediately; prematurely tearing down platform services on `FX_LIFE_FINISH` revokes live `.nor` overlays (`nor_auto_cookie`), hooks, bindings, UI, or scene layers; freeing `worker`/`session` without snapshotting `FxPortExecDiagnostics` erases EL0 crash telemetry (`esr`, `elr`, `far`, `faults`, `hw_irq`). | Never re-enter `GUI_MUTEX` or call `TASK_CREATE` / blocking I/O while holding it. EL0 modules run on a bounded reusable worker pool (`FX_PORT_POOL_SLOTS = 8`, permanent `8 KiB` outer `shell_stack`) via `fx_port_call_on_stack` (`user_call.S`). Before freeing `worker`/`session`, `port_on_pool_reclaim()` snapshots compact EL0 exec/fault diagnostics into `FxPortFinishedSlot` (`ready = 1` for `FINISHED`, `ready = 2` for `FAULT`/`QUIESCED`, aggregated by `FX_PTP_DIAGNOSTICS`). If `fx_port_owner_has_persistent_state()` is true, `finish_reclaim_stop()` skips `fx_service_stop()`, unbinds `wake_callback`/`module_image`, reclaims `worker` + `session` 100%, and retains `services`/`owners` until `fx_port_startup_stop()` cleanly revokes them on camera shutdown; stateless `ONESHOT` modules still reclaim 100% (`0 B` steady RAM). | `tests/test_wave6_core_perf_lifecycle.py` (`test_04`, `test_05`, `test_09`) + `host/run_binary_e2e.py` |
| **Private `TTBR0_EL1` Visibility vs Flat-DDR Emulators** | Allocating a cached Core+Port translation table (`FxPortImagePaCache`) on the stock RTOS heap worked under Unicorn (flat DDR without hardware `TTBR0_EL1` walks) yet caused 100% EL0 `FX_INTEGRITY` EL1 Data Aborts (`EC = 0x25`) on real ARMv8 hardware-MMU QEMU `-M virt` when `user_view()` executed under `s->private_root` (which maps only `[s->base, s->end)`, `BOOT.BIN`, and `Port` — never stock heap). | Any state dereferenced after switching `TTBR0_EL1` to `s->private_root` must reside inside `[s->base, s->end)` or `BOOT.BIN`'s static `.bss` (`[core_rw_begin, core_rw_end)`), never on stock heap; populate caches strictly on stock `TTBR0_EL1`, read-only under `s->private_root`, and verify every MMU-sensitive change on real 4-core hardware-MMU QEMU `-M virt`. | `src/platform/common/port_module_session.c` + `host/run_qemu_virt_full_binary_e2e.py` |
| **PrFILE2 30-FCB Ceiling & Narrow Paths** | Nikon's `PrFILE2` filesystem enforces a hard ~30-FCB global limit and narrow 1-byte paths (`U+0000..U+00FF`). | Keep at most 1 directory FCB open during scans/Safe Format, bound parallel module staging (`FX_LOADER_MAX_INFLIGHT = 4`), close FCBs unconditionally on error paths, and fail closed on code units `> 0xFF`. | `tests/test_torn_write_crash_consistency.py` + `tests/test_wave6_core_perf_lifecycle.py` |
| **Sibling-Model Divergence (Z6III vs Z9)** | Copying raw addresses or tables across sibling cameras introduced wrong Z6III key codes (`0x2ab` vs `0x2b2`), stale Z9 addresses, SIMD `STR/STP Q0` spills in UI loops, and missing sensor bindings (`80` functions on Z6III vs `85` on Z9 vs `86` on ZR). | Every target profile lives in its own declarative `targets/<target>.json` verified against its exact stock ROM SHA-256 and instruction signatures. | `tests/test_profile_registry.py` + `host/verify_target_rom_contracts.py` |

---

## 5. Designing for `N = 1 -> 14 -> 31` Module Scaling

Testing only with a single demo `.wlm` hides linear boot-time, FCB, and RAM blowups that cripple real multi-module installations (`N = 14` typical, `N = 31` full page of `FXR3` regions). Seven concrete bottlenecks were eliminated mechanically:

| Scaling Bottleneck | Root Cause | Permanent Architectural Fix | Automated Guard |
| --- | --- | --- | --- |
| **1. NVM cold-boot I/O (`216–327 ms`)** | Creating/unlinking probe file `FXCHK.0` and blindly opening `2 × replay_specs` (`22–64` FAT misses) on every boot. | Single directory pre-scan before `mkdir`; `0` probe writes; open only existing `B_<XX>.0/.1` files (handling idempotent `mkdir == 0`). | `test_wave6_core_perf_lifecycle.py` (`test_01`) |
| **2. TextBank doubling leak (`671 ms`, `552–700 KiB`)** | `native_font.c` doubled capacity starting from `64`/`256` across 29–30 languages while retaining every `bank->previous` generation forever. | Upfront capacity sizing (`FX_PORT_TEXT_INITIAL_ROOM = 4096`) allocates one single-generation `FxNativeTextBank` (`0` reallocs at `N = 31`). | `test_wave6_core_perf_lifecycle.py` (`test_01`) |
| **3. EL0 `.wlm` double-open** | `port_loader.c` opened/read/closed each `.wlm` for preflight, then `port_module_worker.c` reopened and re-read it from FAT. | Single-open preloaded staging (`fx_port_module_stage_memory` + `fx_port_session_load_preloaded`), eliminating duplicate card opens. | `test_wave6_core_perf_lifecycle.py` (`test_03`) |
| **4. Serial boot launch & polling (`2,639 ms` @ `N=14`)** | Launching modules strictly sequentially with 5-tick polling waits. | Bounded parallel inflight pipeline (`FX_LOADER_MAX_INFLIGHT = 4`, respecting the 30-FCB cap) + event-signaled `wait_boot_ready()` (`FX_CORE_SUB_BOOT_WAIT`). | `test_wave6_core_perf_lifecycle.py` + `test_e2e_v3_full_binary_lifecycle.py` |
| **5. Repeated `TTBR0_EL1` walks (~230 `AT S1E1R`/mod)** | Every EL0 module re-walked Core and Port physical addresses from scratch. | Boot-once `FxPortImagePaCache` in `BOOT.BIN` static `.bss` (always mapped in both stock `TTBR0_EL1` and `s->private_root`), populated strictly on stock `TTBR0_EL1` and validated against live `stock_ttbr0` and section RX/RW flags on reuse. | `test_wave6_core_perf_lifecycle.py` (`test_02`) + `run_qemu_virt_full_binary_e2e.py` |
| **6. Oversized EL0 page tables (`220 KiB`) & dual `64 KiB` stacks** | Reserving 55 page tables for a hypothetical `16 + 16 MiB` Core+Port map plus `64 KiB` EL1 stacks per module. | Exact live-image page tables via `fx_exec_layout_images()` (`<= 64 KiB/mod`) + compact `32 KiB` default / `16 KiB` minimum EL1 service stack, hoisted L3 walks, batched `user_view()`, header-only session/TextBank zeroing, and `FX_EXECUTE`-only I-cache sync. | `test_wave6_core_perf_lifecycle.py` (`test_02`) + `test_wave7_boot_speedup.py` |
| **7. Resident-only zombie RAM at `N = 31` & synchronous boot barrier** | Treating every module as permanently resident, double-hashing unpinned EL0 bodies, running bit-by-bit loader CRC-32 across `64 KiB` chunks, and blocking camera boot on non-early modules and `INDEX.FXC` writeback. | Declarative **4-tier lifecycle** (`DORMANT`, `ONESHOT`, `ON_DEMAND` with `trigger_mask`, `RESIDENT`), single-pass `A:\FENESTRA\` directory snapshot (`dir_hint` eliminating absent-file blind opens), `INDEX.FXC` v2 (`152 B` entries with `boot_flags`), **tiered boot barrier** (zero-early instant `boot_settled` release while strictly arming `B_<TAG6>.FLG` before execution), single-read `<= 256 KiB` preloading, single-pass EL0 body SHA-256 (`fx_loader_prepare_body_verified()`), runtime-probed GPR-only AArch64 `crc32x`/`crc32b` + `512 KiB` loader reads, reusable worker pool (`100%` EL0 RAM reclaim), and mechanical fail-closed EL1 reclamation (`fx_resident_reclaim_eligible`). | `test_wave6_core_perf_lifecycle.py` (`test_04`–`test_08`) + `test_wave7_boot_speedup.py` + `test_deterministic_concurrency_checker.py` (`Sub9`) |

### 5.1 Guarding Function-Level Target Attributes & Scoped Directory Hints

- **Pitfall:** Under Clang `--target=aarch64-none-elf` without global `-march=armv8-a+crc`, a translation-unit-scope `#if __has_builtin(__builtin_arm_crc32d)` evaluates to `0` even when the helper carries `__attribute__((target("crc")))`, silently compiling out hardware `crc32x`/`crc32b` acceleration into `0` emitted instructions while independent `ID_AA64ISAR0_EL1` telemetry still reports hardware support present. Separately, leaving a negative directory hint (`FxStartupFiles.dir_hint`) active past `fx_startup_inspect()` or publishing a hint from a truncated directory walk (`> 4096` entries without hitting `FX_EMPTY`) can mask files after card hot-swap or hide crash/journal records.
- **Hard Invariant:** Never gate function-scoped `__attribute__((target(...)))` code paths with translation-unit `__has_builtin(...)` checks, and mechanically verify with `llvm-objdump -d` that expected GPR hardware instructions (`mrs ..., id_aa64isar0_el1`, `crc32x`, `crc32b`) are actually emitted in the compiled AArch64 objects/ELFs with `0` SIMD/FP regressions. Scope directory negative caches strictly to the single `fx_startup_inspect()` pass (unconditional clear immediately on return and on `EVT_CARD_MOUNT`), publish directory snapshots only after observing explicit `FX_EMPTY` EOF, compile both Card-boot (`FX_UNIVERSAL_CORE`) and Standalone Embedded macro configurations under `-Werror` (`fenestra.py dist`), and ensure concurrent SMP PTP callers retry non-spinning `0x2019` (`DeviceBusy`) replies.
- **Automated Guard:** `tests/test_wave7_boot_speedup.py` (`test_01` disassembly + Unicorn bit-exact check; `test_04` Scenarios 5–6 hot-swap & `> 4096`-entry EOF guards) and `fenestra.py dist`.

---

## 6. Host Tooling, Filesystem Safety, and Anti-Drift Discipline

### 6.1 Symlinks, Windows Junctions, and Cross-Platform Paths

- **Pitfall:** Calling `Path.resolve()` before checking `.is_symlink()` caused `--overwrite` cleanup to dereference and delete real target directories; `Path.unlink()` failed with `PermissionError` on Windows directory junctions; treating `FILE_ATTRIBUTE_REPARSE_POINT` uniformly misclassified OneDrive/WOF files; five separate C/Python path validators drifted on Windows reserved device names (`CON`, `NUL`, `COM1..9`, `LPT1..9`) and trailing spaces/dots.
- **Hard Invariant:** Always inspect un-dereferenced paths (`lexists`, `is_symlink`, `isjunction`) before deletion; remove Windows directory junctions with `os.rmdir()`; enforce identical FAT32/Windows path restrictions across `host/nor_file.py`, `host/module_manifest.py`, `host/build_sdk_module.py`, `src/overlay_file.c`, and `src/native_res_files.c`.
- **Automated Guard:** `host/file_io.py`, `tests/test_native_package.py`, and `tests/test_sdk_cpp17_and_abi.py`.

### 6.2 Build Hygiene, Compiler Lists, and Read-Only Distributions

- **Pitfall:** Renaming C sources left stale entries in `-Oz` optimization lists, silently downgrading size-critical files to `-O2`; Windows CRLF checkouts broke strict `verify_source.py` SHA-256 digests; `ptp_wpd.py` attempted to write generated COM caches into read-only distribution trees.
- **Hard Invariant:** Enforce LF line endings via `.gitattributes` (`0` CRLF files); assert that every entry in `HOT_CORE_SOURCES` / `CORE_SHARED_SOURCES` resolves to a real tracked file; direct host runtime caches into writable build/temp locations rather than read-only source trees; keep `SOURCE-INVENTORY.json` synchronized with `python verify_source.py --distribution`.
- **Automated Guard:** `verify_source.py --distribution`, `tests/test_architecture_boundaries.py`, and `tests/test_native_runner_portable.py`.

### 6.3 Preventing Documentation-to-Code Drift

- **Pitfall:** Rapid ABI and firmware evolution (v2 -> v4 `FxCorePort`, 3 -> 5 targets, deleted capture/trace flags, fixed cache-invalidation ordering) left prose documentation contradicting code and neighboring docs.
- **Hard Invariant:** Treat documentation constants (`sizeof`, ABI versions, target tables, CLI flags, capability masks, and clean-room boundaries) as testable invariants rather than manual checklists. Every architecture/ABI change updates both the affected docs and mechanical ground-truth sync checks in the same release stream, and preserves the explicit **`physical_qualified: false`** boundary wherever hardware validation has not yet run.
- **Automated Guard:** `docs/compatibility.md`, `host/verify_architecture_boundaries.py`, and release-gate ground-truth verification against `targets/*.json` and `include/*.h`.
