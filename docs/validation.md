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
| **Scale 2: Host Sanitizers, Concurrency, Mutation, Coverage & Binary E2E** | GCC ASan+UBSan+TSan harnesses, deterministic `_Atomic` concurrency model checker, unbiased C11 auto-mutation sweep, whole-repo coverage ledger, Unicorn AArch64 compiled binary lifecycle & instruction-quantum preemptive chaos (`17..257`-insn quanta + `CLREX`), `N = 1/14/31` perf/memory/4-tier lifecycle budgets | `tests/test_wsl_sanitizers.py`, `tests/test_deterministic_concurrency_checker.py`, `tests/test_wave6_core_perf_lifecycle.py`, `tests/test_usb_debug_9of9_parity_e2e.py`, `tests/test_torn_write_crash_consistency.py`, `tests/test_stateful_fuzz_torture.py`, `host/verify_mutation_kill_rate.py`, `host/run_auto_mutation_sweep.py`, `host/run_coverage_ledger.py`, `host/run_binary_e2e.py`, `host/run_binary_chaos_preempt.py`, `host/run_linux_vfs_tests.sh` | Zero ASan/UBSan/TSan findings; lock-order (`ptp_ext_lock -> p->locked`), `try_lock`-miss, `hooks.c` `state < 3` UAF, Dekker `slot_readers`, `SHUTDOWN_CANCEL`, and torn-write crash consistency; unmodified host CLIs passing 9/9 `FX_PTP_*` ops against real `BOOT.BIN` + `P_<TAG6>.BIN` (incl. v4 NULL fallbacks); reusable worker pool (`1` task / `0 B` RAM across 20–50 cycles), `INDEX.FXC` invalidation, fail-closed EL1 reclaim gate, and `>= 98%` non-equivalent mutation kill rate |
| **Scale 3: 5-ROM Hardware Contract Audit** | Cold stock-ROM disassembly & instruction-signature verification across all 5 registered targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) | `host/verify_target_rom_contracts.py --require-all-targets --firmware ...`, `tests/test_rom_contracts_and_hw01.py`, `host/verify_dist.py` | Verifies every hook preimage, `Safe format` / `DataService` NVM Guard / NOR resource & DMA VAs, stock `PTP_LEN_FN == 0x1FFFF8` vs pre-USB `PTP_BUF_FN() == 0x0c` contract, OSCOM shared `POOL` WB-cacheable `0 B`-header / 64 B-padded / 96 B-stride contract (pure `dc ivac` proof), and SAPLUGIN v6/v7 `.zplugin` replay SHA-256 |
| **Scale 4: 4-Core Cortex-A53 EL1 SMP & Full-System QEMU** | Bare-metal 4-core Cortex-A53 EL1 SMP MMU/BBM/TLBI tests + full-system stock-ROM QEMU `-M virt` boot/menu/About/PTP/shutdown qualification | `tests/test_qemu_el1_mmu_smp.py`, `tests/test_xip_mmu_bbm_fault_exhaustion.py`, `host/run_qemu_virt_full_binary_e2e.py --firmware ...` | Proves multi-core ARMv8 Break-Before-Make (`0 -> TLBI -> table`), cross-core RO+X patching (`VBAR_EL1` on Cores 0–3, plus no-`TLBI` negative-control mutant triggering `ESR EC=0x25` Data Abort), and full-system boot, 7-row `About`, 9/9 PTP, `.wlm`/`.nor` loading, Virtual NVM, Safe Format, and clean shutdown on stock ROMs |

### Current Main `unittest` Suite Footprint

- **`431` unit/integration tests across `89` `tests/test_*.py` modules** (`host/verify_test_quality.py`: `mutant_proofs = 48`, `static_contracts = 3`), covering Core, `src/platform/common/port_*.c`, Layer-2 pure codecs (`nvm_virtual_codec.c`, `mmu_geometry.c`, `nor_redirect_spans.c`, `nor_redirect_dma.c`, `module_index_cache.c`), `FxFrameBroker` v2 (`FX_FRAME_BROKER_ABI = 2`, 62-bit gen, 32×64-bit `lease_token`, Dekker eviction), `FxHudDocument`, unified `672 B` `FxUiControl`, 4-tier module lifecycle & `INDEX.FXC` + CLI `--lifecycle-tier`/`--trigger-mask`, `linux/fenestra_file_overlay.c` + `5 GiB` sparse `FNR2` + `unshare --mount` VFS hot-replace, and all 5 declarative `targets/*.json` profiles.
- Full-suite unbiased auto-mutation sweeps (`host/run_auto_mutation_sweep.py`), whole-repo strict `-O2` + Unicorn DWARF coverage ledgers (`host/run_coverage_ledger.py`), and 5-target stock-ROM Scale-3/Scale-4 E2E runs execute as release-signoff gates via `fenestra.py verify --strict --with-mutants --with-auto-mutants --with-chaos --firmware-dir <dir>` (exact post-lifecycle release receipts are recorded at release signoff rather than extrapolated from prior runs).
- Linux CI installs `clang`/`lld` so freestanding AArch64 C11 + C++17 SDK compilation tests execute on both Ubuntu and Windows alongside a privileged Linux mount-namespace step for VFS tests; macOS host tooling is not CI-gated in v1.0.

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
