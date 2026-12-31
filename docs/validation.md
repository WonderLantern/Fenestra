# Testing and compatibility

Fenestra uses a **4-Scale Verification System** spanning static/ABI ratchets, host sanitizers, deterministic bare-metal concurrency checking, unbiased C11 mutation sweeps, multi-ROM disassembly contracts, instruction-quantum preemptive Unicorn ARM64 chaos, and 4-core Cortex-A53 QEMU full-system tests. See [Engineering lessons and permanent invariants](engineering-lessons.md) for why zero-mock binary E2E and negative-control mutants are mandatory.

> **Honest Qualification Boundary (`physical_qualified: false`):** All offline verification suites below provide strong automated correctness and regression proof, but **do not** replace physical camera hardware qualification.

## Quick Verification Commands

Run from the repository root with Python 3.11+, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`, `llvm-size`), and `requirements-host.txt` installed (plus GCC 13 sanitizers, Unicorn, and `qemu-system-aarch64` for Scales 2–4):

```sh
python -B fenestra.py verify --strict
python -B fenestra.py verify --strict --with-mutants
python -B fenestra.py verify --strict --with-auto-mutants --with-chaos
python -B -m unittest discover -s tests -v
python -B host/run_tests_parallel.py --verify-archive
python -B verify_source.py --distribution
```

## 4-Scale Verification Matrix

| Scale | Scope & Engines | Primary Entrypoints / Suites | What It Proves |
| --- | --- | --- | --- |
| **Scale 1: Static, ABI, Boundary & Distribution** | Clean-room inventory, Frozen Card Loader ceiling, binary ELF thin-Port ratchets, anti-Maginot test quality (`R-TEST-01..04`), C11+C++17 SDK header compilation | `verify_source.py --distribution`, `host/verify_frozen_loader.py`, `host/verify_architecture_boundaries.py --ratchet-check --core-elf <main.elf> --port-pair <P_*.BIN>:<port.elf>`, `host/verify_test_quality.py`, `tests/test_sdk_cpp17_and_abi.py`, `tests/test_profile_registry.py` | Zero cycles, zero SDK leaks across all **64** `PUBLIC_SDK_HEADERS` (C11 + C++17 `-Werror`, 0 orphan externs), Frozen Loader `<= 8,192 B` (`data_bss = 0`, `simd_fp = 0`), Thin Ports `<= 24 KiB` / `<= 25` Core IAT imports / `0` Core C functions, `0` dead Core exports (`R-BIN-01`), `core_abi_sha256` & `abi_words = 25` intact |
| **Scale 2: Host Sanitizers, Concurrency, Mutation, Coverage & Binary E2E** | GCC ASan+UBSan+TSan harnesses, deterministic `_Atomic` concurrency model checker, unbiased C11 auto-mutation sweep, whole-repo coverage ledger, Unicorn AArch64 compiled binary lifecycle & instruction-quantum preemptive chaos (`17..257`-insn quanta + `CLREX`), `N = 1/14/31` perf/memory/4-tier lifecycle budgets | `tests/test_wsl_sanitizers.py`, `tests/test_deterministic_concurrency_checker.py`, `tests/test_wave6_core_perf_lifecycle.py`, `tests/test_perf_memory_lifecycle_budget.py`, `tests/test_usb_debug_9of9_parity_e2e.py`, `tests/test_torn_write_crash_consistency.py`, `tests/test_stateful_fuzz_torture.py`, `host/verify_mutation_kill_rate.py`, `host/run_auto_mutation_sweep.py`, `host/run_coverage_ledger.py`, `host/run_binary_e2e.py`, `host/run_binary_chaos_preempt.py`, `host/run_linux_vfs_tests.sh` | Zero ASan/UBSan/TSan findings; lock-order (`ptp_ext_lock -> p->locked`), `try_lock`-miss, `hooks.c` `state < 3` UAF, Dekker `slot_readers`, `SHUTDOWN_CANCEL`, and torn-write crash consistency; unmodified host CLIs passing 9/9 `FX_PTP_*` ops against real `BOOT.BIN` + `P_<TAG6>.BIN` (incl. v4 NULL fallbacks); reusable worker pool (`1` task / `0 B` RAM across 20–1024 cycles), `INDEX.FXC` invalidation, fail-closed EL1 reclaim gate, and `>= 98%` non-equivalent mutation kill rate |
| **Scale 3: 5-ROM Hardware Contract Audit** | Cold stock-ROM disassembly & instruction-signature verification across all 5 registered targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) | `host/verify_target_rom_contracts.py --require-all-targets --firmware ...`, `tests/test_rom_contracts_and_hw01.py`, `host/verify_dist.py` | Verifies every hook preimage, `Safe format` / `DataService` NVM Guard / NOR resource & DMA VAs, stock `PTP_LEN_FN == 0x1FFFF8` vs pre-USB `PTP_BUF_FN() == 0x0c` contract, OSCOM shared `POOL` WB-cacheable `0 B`-header / 64 B-padded / 96 B-stride contract (pure `dc ivac` proof), and SAPLUGIN v6/v7 `.zplugin` replay SHA-256 |
| **Scale 4: 4-Core Cortex-A53 EL1 SMP & Full-System QEMU** | Bare-metal 4-core Cortex-A53 EL1 SMP MMU/BBM/TLBI tests + full-system stock-ROM QEMU `-M virt` and full-system camera-board QEMU boot/menu/About/PTP/shutdown qualification | `tests/test_qemu_el1_mmu_smp.py`, `tests/test_xip_mmu_bbm_fault_exhaustion.py`, `host/run_qemu_virt_full_binary_e2e.py --firmware ...` | Proves multi-core ARMv8 Break-Before-Make (`0 -> TLBI -> table`), cross-core RO+X patching (`VBAR_EL1` on Cores 0–3, plus no-`TLBI` negative-control mutant triggering `ESR EC=0x25` Data Abort), and full-system boot, 7-row `About`, 9/9 PTP, `.wlm`/`.nor` loading, Virtual NVM, Safe Format, and clean shutdown on stock ROMs |

### Converged Offline Verification Receipts (`physical_qualified: false`)

- **Main `unittest` Suite Footprint (`host/verify_test_quality.py`):** **`464` unit/integration tests across `94` `tests/test_*.py` modules** (`mutant_proofs = 48`, `static_contracts = 3`), covering Core, `src/platform/common/port_*.c`, Layer-2 pure codecs (`nvm_virtual_codec.c`, `mmu_geometry.c`, `nor_redirect_spans.c`, `nor_redirect_dma.c`, `module_index_cache.c`), `FxFrameBroker` v2 (`FX_FRAME_BROKER_ABI = 2`, 62-bit gen, 32×64-bit `lease_token`, Dekker eviction), `FxHudDocument`, unified `672 B` `FxUiControl`, 4-tier module lifecycle, tiered boot barrier (zero-early instant release), single-pass `A:\FENESTRA\` snapshot & `INDEX.FXC` v2 (`152 B`), `tests/test_wave7_boot_speedup.py` (`5/5`, incl. `llvm-objdump` HW `crc32x`/`crc32b` & 0-SIMD disassembly verification + live `Client.boot_perf()` `FXP1`), `tests/test_deterministic_concurrency_checker.py` (`9/9`, incl. Sub8/Sub9 retained-svc, `FxWorkerWait`, and tiered-boot shutdown/cancel ASan+TSan), `tests/test_perf_memory_lifecycle_budget.py` (`9/9` budgets), `tests/test_aarch64_core_and_frozen_loader_coverage.py` & `tests/test_port_common_and_branch_95pct_closure.py` (`>= 95.0%` whole-repo & per-domain coverage floor), `linux/fenestra_file_overlay.c` + `5 GiB` sparse `FNR2` + `unshare --mount` VFS hot-replace, and all 5 declarative `targets/*.json` profiles.
- **Scale 1 (Static, ABI, Frozen Loader & 5-ROM `dist`):**
  - `fenestra.py dist` passed **`5/5` stock ROMs** (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`; `10` `.zplugin`s = `5` card-loader + `5` embedded, `keys_required = false`, `flashable = false`), emitting universal `BOOT.BIN = 467,304 B` (`rx = 462,848 B`, `rw_file = 4 B`, `rw_mem = 4,352 B`, `total_mem = 471,040 B`, `869` dynamic exports, `1,101` relocations, `0` dead exports), `FxCorePort v4` `core_abi_sha256 = 29107a6f00b285b5c412e02740a1e482e1f20909751a599a98a1414c836d1bba`, Thin Ports `21,308–21,328 B` (`22` Core imports, `52` routes, `1,248 B` veneer island), and Frozen Loaders `8,048 / 8,192 B` (`+144 B` headroom; per-target `8,136–8,144 / 8,192 B` with `+48–56 B` headroom, `data_bss = 0`, `simd_fp = 0`, real `id_aa64isar0_el1` + `crc32x`/`crc32b` verified by `llvm-objdump`, `0` frozen-file diffs against baseline).
  - `host/verify_architecture_boundaries.py --ratchet-check --core-elf` + 5× `--port-pair`: **PASS** (`files = 334`, `cycles = 0`, `sdk_leaks = 0`, `layer2_pure = 57`, `loader_closure = 20`, `abi_words = 25`, `violations = 0`).
- **Scale 2 (Unbiased C11 Auto-Mutation, Whole-Repo Coverage & 5-ROM Unicorn E2E):**
  - **Auto-Mutation `--ci-gate`** (`.github/workflows/source-tests.yml` Linux CI gate, `--max-wall-seconds 900`): **`139 / 139` (`100.00%`)** non-equivalent killed across 52 TUs (`survived = 0`, `equivalent_documented = 17`, `errors = 0`, `--self-test PASS`; locally under concurrent host load `wall = 148.67 s` exceeded the `120 s` local default cap while killing `139 / 139`, and subsequent targeted `--ci-gate` runs on `port_lifecycle.c` / `port_state.c` / `port_loader.c` / `port_nvm_guard_glue.c` killed `9 / 9` = `100.00%` with `0` survived; `src/worker_wait.c` is outside the 52-TU sweep and covered by `test_model_resident_wake.py`, `test_deterministic_concurrency_checker.py`, and `test_wave6_core_perf_lifecycle.py`).
  - **Full 52-TU Auto-Mutation Sweep** (`host/run_auto_mutation_sweep.py`, v1.0 full-ledger baseline prior to final lifecycle/About hardening; modified 52-TU files re-gated by `--ci-gate` above): **PASS** — **`765 / 777` (`98.46% >= 98.0%`)** non-equivalent killed (`survived = 12`, `equivalent_documented = 55`, `errors = 0`, `wall = 358.80 s`).
  - **Whole-Repo Coverage Ledger** (`host/run_coverage_ledger.py --enforce --min-line-pct 95.0`, v1.0 full-ledger baseline; modified lifecycle/About TUs re-verified by targeted `>= 95%` suites): **PASS**, `violations = []`, **`zero_hit = 0`** repo-wide, `modules_executed = 82/82` `rc = 0`, whole-repo effective line **`27,660 / 28,269` (`97.85% >= 95.0%`)**):
    - Core host `-O2` (`110` files): **`20,062 / 20,462` (`98.05%` effective line)**, **`19,240 / 26,715` (`72.02%` effective branch >= `72.0%`)**.
    - Core AArch64 asm (`4` files: `native_hook_pages.c`, `native_rtos_monitor.c`, `native_ui_dispatch.c`, `platform_native.c`): **`406 / 409` (`99.27%` AArch64 `llvm-cov` line, `76.86%` branch)**.
    - Frozen Loader / EL1 Installer (`3` files: `card_boot_entry.c`, `card_boot_native.c`, `card_port_install.c`): **`1,093 / 1,116` (`97.94%` effective AArch64 `llvm-cov` line, `73.05%` branch)**.
    - Shared `src/platform/common/port_*.c` (`20/20` files): **`4,467 / 4,592` (`97.28%` aggregate line)** — `12` host `-O2` files **`1,769 / 1,816` (`97.41%` line)** and `8` AArch64 `llvm-cov` files **`2,698 / 2,776` (`97.19%` line, `67.68%` branch)**.
    - Camera Ports (`12/12` files): **`62 / 62` (`100.0%`)** AArch64 `llvm-cov` (`8/8` `.rodata` tables verified). Linux Agent (`3/3` files): **`648 / 664` (`97.59%` line, `71.13%` branch)**. All repository headers (`include/*.h`, `145` files; subset includes all `64` exported `PUBLIC_SDK_HEADERS`): **`922 / 964` (`95.64%` effective line, `67.53%` branch)**.
  - **Scale-2 5-ROM Unicorn Binary E2E** (`host/run_binary_e2e.py`): **`5/5` stock ROMs PASS** (`17.67–31.88 s`; cold XIP migration, `12` fuzz + `2` OOM, `38` EL0 ERET/SVC + PT checks, `res_init`/`nor_mod`/`el0_good`/`el0_bad`, 7-row About + easter egg, Safe Format, 9/9 PTP + `FXP1` `boot-perf`, shutdown cancel + quiesce). Apples-to-apples Unicorn cold-boot instruction reductions: **Cold Loader `-87.4%` (`7.93×`, `28.21M -> 3.56M` insns, `BOOT.BIN` reads `9 -> 2`, blind missing opens `3 -> 0`)**, **Cold/Warm 4-Module `-81.1..81.5%` (`5.30–5.40×`, `30.8M -> 5.7M` insns, `AT S1E1` `802 -> 616`)**, **Zero-Early EL0-Only `-85.0..85.2%` (`6.65–6.74×`, `29.2M -> 4.3M` insns, `el0_entries_at_barrier_return == 0`)**.
- **Scale 3 (5-ROM Stock-ROM Contracts):** `host/verify_target_rom_contracts.py --require-all-targets`: **`5/5` stock ROMs PASS** (`22` Category-B proofs, `0` PC-relative hazards, all branches within ±128 MiB `imm26`).
- **Scale 4 (5-ROM 4-Core QEMU `-M virt` SMP & 4-Core Full-System Stock-ROM QEMU):**
  - **5-ROM 4-Core QEMU `-M virt` SMP** (`host/run_qemu_virt_full_binary_e2e.py`): **`5/5` stock ROMs PASS** (timer IRQs reduced `-2.8%..-11.8%` across all 5 ROMs: `z9-c532 -2.8%`, `zr-c200 -4.5%`, `zr-c110 -9.0%`, `z9-c533 -10.6%`, `z63-c201 -11.8%`; `pa_ne_va = true`, `private_roots = 2`, `el0_entries = 2–3`, `el0_exits = 2–3`, `hw_irq_preemptions >= 1`, `svc_ec15 = true`, `dabort_ec24 = true`, `frame_broker = 128`, `ui_v2_utf8 = true`, `nor_solid_page_remap = true`, `nor_solid_ddr_inplace = true`, `two_tier_cold_boot = true`, `about_7row = true`, `ptp = 9`, `pool1_leaked_bytes = 0`, `open_handles = 0`).
  - **4-Core Full-System Stock-ROM QEMU (`zr-c110` in `94.18 s`, `z9-c532` in `141.94 s`, captured on `9dc032f` prior to final `nvm_replay_closed` / About empty-fallback hardening, with identical `FxCorePort v4` ABI, `467,304 B` `BOOT.BIN` layout, and 7-row About UI; 5-ROM `dist`, Unicorn E2E, and 4-core QEMU `-M virt` verified at identical `467,304 B` / `869`-export `BOOT.BIN` & `FxCorePort v4` ABI):** **`all_passed = true`** (`pc_forced = false`, `task_frame_injected = false`, `ram_patched = false`, cold `0x401fd000` boot `phase=4 stage=8 res=0`, full MCU menu navigation through Setup -> Fenestra `0x7000` -> 7-row About `0x7002` -> all 6 Reader views `0x7003` [`Fenestra`, `Fenestra Contributors`, `Port`, `Port Contributors`, `License`, `Credits & Notice`] -> WonderLantern `0x7001` -> Module UI `0x7100`, `12` unique non-black framebuffer captures each, clean shutdown with `B_<TAG6>.FLG` tombstoned, `nor_commands = 0`, PCIe NVMe INTx reduced `-6` on both bodies [`128 -> 122` on ZR, `129 -> 123` on Z9], `fault_observations = []`).
- **CI Coverage:** Linux CI installs `clang`/`lld`, GCC sanitizers, Unicorn, and `qemu-system-aarch64`, runs `verify_source.py --distribution`, `verify_architecture_boundaries.py`, `verify_test_quality.py`, `verify_frozen_loader.py`, the parallel unittest suite, `--ci-gate` auto-mutation, AArch64 Linux helper build, and a privileged mount-namespace VFS step; Windows CI runs native checks + LLVM builds; macOS host tooling is not CI-gated in v1.0.

## Core, Thin Port, and AnyZCam `.zplugin` Verification

Supply unencrypted stock `MAIN`/`EG` images (or `128 MiB` `P0` SPI NOR dumps) for all five targets to build and replay-verify the complete deliverable bundle offline:

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/z63-c201-main.bin \
  --output build/verify-dist

python fenestra.py zplugin-inspect build/verify-dist/plugins/zr-fenestra-c110-loader.zplugin --target zr-c110 --original inputs/zr-c110-main.bin
python fenestra.py zplugin-inspect build/verify-dist/plugins/zr-fenestra-c200-loader.zplugin --target zr-c200 --original inputs/zr-c200-main.bin
python fenestra.py zplugin-inspect build/verify-dist/plugins/z9-fenestra-c532-loader.zplugin --target z9-c532 --original inputs/z9-c532-main.bin
python fenestra.py zplugin-inspect build/verify-dist/plugins/z9-fenestra-c533-loader.zplugin --target z9-c533 --original inputs/z9-c533-main.bin
python fenestra.py zplugin-inspect build/verify-dist/plugins/z6iii-fenestra-c201-loader.zplugin --target z63-c201 --original inputs/z63-c201-main.bin

python host/verify_target_rom_contracts.py --require-all-targets \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/z63-c201-main.bin
```

Standalone embedded builds can also be run via `python fenestra.py build --target <target> --firmware <path> --output <dir>`. Output directories must not already exist unless `--overwrite` is passed. Different LLVM versions may emit different machine code while still satisfying all ABI, ratchet, and replay checks.

## Verification & Harness CLI Reference

| Script | Purpose | Complete Public CLI Flags |
| --- | --- | --- |
| `verify_source.py` | Clean-room source tree, LF, and `SOURCE-INVENTORY.json` verifier | `--distribution` (strict release-archive inventory check) |
| `host/verify_frozen_loader.py` | Frozen Card Loader ceiling (`<= 8,192 B`), `data_bss = 0`, `simd_fp = 0`, closure & byte-identity gate | `--repo`, `--baseline`, `--work-dir`, `--max-bytes` (default `8192`), `--static-only`, `--allow-loader-change`, `--allow-closure-change`, `--compare-git-ref`, `--firmware TARGET=PATH`, `--reference-manifest`, `--json-out` |
| `host/verify_architecture_boundaries.py` | 5-layer dependency, zero-cycle, zero-SDK-leak, and binary ELF thin-Port / live-call ratchet gate | `--repo`, `--baseline`, `--json-out`, `--write-baseline`, `--ratchet-check`, `--allow-loader-change`, `--allow-loader-closure-change`, `--allow-abi-change`, `--core-elf`, `--port-pair PORT_BIN:PORT_ELF` |
| `host/verify_test_quality.py` | Anti-Maginot test quality auditor (`R-TEST-01..04`) | `--repo` / `--root`, `--json-out` |
| `host/verify_target_rom_contracts.py` | Multi-ROM disassembly, hook preimage, Safe Format, NVM Guard, NOR, OSCOM POOL & PTP buffer auditor | `--firmware TARGET=PATH` (repeatable), `--firmware-dir`, `--static-only`, `--require-all-targets`, `--json-out`, `--markdown-out` |
| `host/run_coverage_ledger.py` | Whole-repo strict `-O2` line/branch + AArch64 Unicorn `llvm-cov` coverage ledger | `--repo`, `--tmp-dir`, `--workers`, `--worker-timeout`, `--modules`, `--min-line-pct` (default `95.0`), `--enforce`, `--json-out`, `--md-out` *(plus internal subprocess `--worker-*` flags)* |
| `host/run_auto_mutation_sweep.py` | Unbiased compile-valid (`-Wall -Wextra -Werror`) C11 operator/branch mutation sweeper | `--repo`, `--per-file` (default `16`), `--ci-gate` (`3`/TU within `120 s`), `--max-wall-seconds`, `--jobs`, `--timeout`, `--filter-file`, `--min-kill-rate` (default `98.0`), `--compile-only`, `--self-test`, `--json-out` |
| `host/verify_mutation_kill_rate.py` | Curated 24-mutant negative-control kill-rate verifier | `--repo`, `--work-dir`, `--jobs`, `--mutant` (repeatable filter), `--timeout`, `--json-out`, `--keep-work-dir`, `--auto-discover`, `--self-test` |
| `host/run_binary_e2e.py` | Scale-2 Unicorn AArch64 compiled binary E2E suite | `--target`, `--firmware TARGET=PATH`, `--firmware-dir`, `--synthetic`, `--require-all-targets`, `--json-out`, `--markdown-out` |
| `host/run_binary_chaos_preempt.py` | Scale-2 instruction-quantum preemptive ARM64 Unicorn chaos suite | `--target`, `--firmware TARGET=PATH`, `--firmware-dir`, `--synthetic`, `--seeds`, `--jobs`, `--require-all-targets`, `--self-test`, `--json-out`, `--markdown-out` |
| `host/run_qemu_virt_full_binary_e2e.py` | Scale-4 4-core Cortex-A53 QEMU `-M virt` full-binary SMP E2E suite | `--target`, `--firmware TARGET=PATH`, `--firmware-dir`, `--synthetic`, `--require-all-targets`, `--self-test-pa-ne-va`, `--json-out` |
| `host/verify_dist.py` | End-to-end `dist` deliverable build and receipt verifier | `--repo`, `--output`, `--firmware TARGET=PATH`, `--overwrite`, `--log`, `--overwrite-log` |
| `host/run_tests_parallel.py` | Parallel isolated-temp unittest runner with optional archive verification | `--repo`, `--workers`, `--tmp-dir`, `--timeout`, `--serial` (repeatable), `--pattern`, `--log`, `--raw-log`, `--overwrite`, `--verify-archive` |

## Hardware Qualification Checklist (`physical_qualified: false`)

The following physical-hardware properties cannot be closed by host emulation, sanitizers, or QEMU TCG and remain mandatory on the physical camera sign-off checklist:

1. **Real Cortex-A53 out-of-order cache coherence and live DMA:** Confirming real hardware `dc cvac` / `dc ivac` / `ic ialluis` coherence, `PA != VA` page-table behavior, and live OSCOM `POOL` DMA under real Linux traffic (note: `src/native_linux.c` RX invalidation is already fixed to pure `dc ivac` skipping `PAR_EL1` Device/NC pages and proven against 5-ROM OSCOM `POOL` layout in `tests/test_rom_contracts_and_hw01.py`, leaving only live-DMA hardware confirmation).
2. **Real RTOS preemptive priority latency:** Verifying `GUI_MUTEX`, `bind_lock`, reusable worker-pool wakeup, and normal shutdown settlement under the `2,000 ms` watchdog on physical multi-core hardware.
3. **Physical storage power-loss durability (`STORE-01`) & native `PrFILE2` behavior:** Verifying CFexpress/SD controller write-cache flush durability for `S_<TAG6>.0/1`, `B_<TAG6>.FLG`, `INDEX.FXC`, and `NVM/<TAG6>/B_<XX>.0/.1`, plus live `PrFILE2` codepage/error behavior and end-to-end Safe Format `cmd 0x18`/`cmd 0x1e` menu prompts.
4. **Live boot, `SHUTDOWN_CANCEL`, and physical USB links:** Cold/warm boot timing, mid-shutdown `SHUTDOWN_CANCEL`, early-boot multi-core NOR XIP migration, live Z6III PTP `DeviceInfo.Model` string capture, and physical Windows WPD / Linux PyUSB / macOS PyUSB sessions.

## Compatibility Limits and Frozen v1.0 Ceilings

- **Supported firmware identities:** Strictly ZR C 1.10 (`zr-c110`), ZR C 2.00 (`zr-c200`), Z9 C 5.32 (`z9-c532`), Z9 C 5.33 (`z9-c533`), and Z6III C 2.01 (`z63-c201`). Other versions require independent profiles.
- **Conservative v1.0 boundaries:**
  - `FX_MODULE_HEADER_FLAG_INIT_ARRAY` is supported only for native resident modules (`entry_abi == 2`) and rejected for EL0 modules (`entry_abi == 1`).
  - `FX_INTERCEPT_CODE_PATCH` is not bound to `patch_ddr` on EXPEED 7 targets in v1.0 (only ±128 MiB direct branches exist in `src/hooks.c`).
  - `FX_BUS_SEND_BULK` is restricted to same-owner endpoints until cross-owner handle leases ship.
  - `FX_SCENE_CAP_TEXT_UTF8` is reported only when `draw_utf8_text` is bound; `FX_SCENE_IMAGE` requires `FX_SCENE_CAP_IMAGE`.
  - `fx_native_mmu_ensure_l3_locked()` performs ARMv8 Break-Before-Make (`0 -> TLBI -> table`), so callers must never split a 2 MiB/1 GiB block containing the executing code, stack, `VBAR_EL1`, or any sibling 4 KiB page actively accessed by another live core.
  - `fx_port_nvm_guard_latch()` fails closed on any non-`FX_OK` return; direct raw SPI Flash commands from privileged EL1 code sit outside the `DataService` NVM guard boundary.
  - Narrow Nikon `PrFILE2` runtime APIs (`src/card_safe_format.c`, `src/native_res_files.c`) accept ASCII and Latin-1 (`U+0080..U+00FF`) and fail closed on codepoints `> U+00FF` until a wide `PrFILE2` API is verified on hardware.
  - Published native hooks, UI callbacks, or extensions pin module storage until reboot (`fx_resident_reclaim_eligible` fails closed whenever any hook/callback/extension/binding remains active); general hot-unloading of hooked EL1 code is not supported.
- **Frozen v1.0 ceilings (not expanded in v1.0):** `z63_c201` 18-slot compaction of the 56-entry stock `MENU_NAV_TABLE`; `src/platform/common/port_card.c` `.wlm` 5..35-character filenames and `64 KiB` single reads; `src/observation.c` `period_ms >= 100`; `src/native_ui.c` 32-bit row mask; `src/native_font.c` 64-layer `active_mask`; `host/pack_module.py` `shcount > 1024`; `src/nor_redirect.c` `256 MiB` total budget; `39`-bit EL0 VA; `1280×800` framebuffer fallback; and `64` exported public SDK headers (`export_sdk.py`, including `include/fenestra_module_lifecycle.h` and `10` standalone `src/*.c` libraries).
