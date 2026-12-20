# Platform porting guide

## Target definition and prerequisites

A port targets a camera model, exact firmware version and original application identity. ZR and Z9 share the core, but have separately validated startup events, menu namespaces, function ABIs, and MMU/task interfaces. A shared processor or similar firmware version is not evidence of identical bindings.

Prepare the unencrypted stock `MAIN`/`EG` application image (or `128 MiB` `P0` SPI NOR dump via AnyZCam), its SHA-256 digest, instruction-analysis tools and a target test environment. Keep firmware dumps, disassembly and vendor tables in local input directories. Profiles contain the required addresses, offsets, lengths, digests, ABI descriptions and structure semantics. Builds extract required original instructions from user-provided firmware with zero repacking or secret keys.

## Architectural boundary rules (Loader / Core / Port)

When adding a new camera model or firmware version, respect the strict responsibility split between the three runtime layers:

- **Loader (`card-loader`, `src/card_boot_*`, `host/build_card_loader.py`) — per-model customization permitted**: each target builds its own `<= 8 KiB` loader (`0x401fd000..0x401ff000`, currently `7,748` bytes with `444` bytes headroom and `0` SIMD/FP instructions on ZR, Z9, and Z6III; control page at `0x401ff000..0x40200000`) and may customize target-specific details such as the verified slot 0 `boot_drive` (any single uppercase ASCII letter `'A'..'Z'`, defaulting to `'A'`; multi-drive `boot_drives` scanning is rejected), target physical DDR range (`ddr_range`, emitting `FX_BOOT_DDR_MIN`/`FX_BOOT_DDR_MAX`), optional `boot_alias_address`, displaced `system_dispatch` prologue forms, or target memory-arena/MMU DDR-backing checks (`fx_card_boot_ensure_ddr`, multi-root MMU sync with atomic `allocated[]` updates for `private_roots != 0`, dynamic alias VA selection, read-only `fx_card_boot_alias_live()` on shutdown), while preserving `FNB3+FPI1` PIE DDR loading (`<= 16 MiB`, `R_AARCH64_RELATIVE`, `fx_card_boot_protect_rx`) + IEEE CRC-32 verification, `FxCardPayloadBoot` (`144 B`, `loader_abi = 3`) runtime handoff, `FX_BOOT_GATE_COMMITTING` / `ABORT` / `COMMIT_UNCERTAIN` linearization, progress-lease timeouts (`CONTROL+36 progress_seq`), batched contiguous XIP route-page migration, early-boot mount-pending `0x80001005` recognition, and fixed slot 0 marker + `core_stage`/`core_result` + `loader_abi`/`loader_flags` + `alias_address` diagnostics (`0x401ff010..0x401ff02f`).
- **Core (`card-core`, `SHARED` sources in `host/build_card_fenestra.py` + `src/core_port.c`) — frozen for per-model porting, camera-agnostic**: avoid modifying Core when adding a new camera port; every supported EXPEED 7 target executes the exact same byte-identical compiled PIE DDR Core payload (`FENESTRA/BOOT.BIN`, up to `16 MiB` with real `.data`/`.bss` and a sorted 64-bit export table), reading runtime layout/drive parameters dynamically from `FxCardPayloadBoot` with no model-specific branches or hardcoded camera addresses. Shared framework bug fixes and additive Core exports require **zero Port rebuilds** under `FxCorePort` v2 semantic ABI decoupling (`SL-33`).
- **Port (`card-port`, `src/platform/<target>/`, `bindings/`, `include/fenestra_port_card_shim.h`, `src/card_safe_format.c`, `src/nvm_guard.c`, `host/platform_profiles.py`) — unrestricted per-target customization**: absorb all camera and firmware differences inside Port—including raw unmodified native symbol bindings, module-catalog FAT32 `8.3` & UTF-16LE LFN translation (`<stem>.off` ↔ `<stem>.wlm.disabled`), Safe Format card hooks (`host/inspect_card_format.py`), latched stock `DataService` internal-NVM guard specs (`host/inspect_nvm_guard.py`), UI/menu geometry, font locks, NOR resource tables, and hardware services. Every new Port **must** initialize its startup journal via `fx_startup_init_profile()` using a unique per-firmware `record_identity` (never reusing ZR's `110`, Z9's `0x00090532`, or Z6III's `630201`) so a shared multi-camera card isolates startup journals cleanly across bodies.

## 1. Define identities and AnyZCam `.zplugin` metadata

Add a profile to `host/platform_profiles.py` with target ID, model, version, application size, SHA-256 (verified to have a unique 24-bit `<TAG6>` via `validate_unique_firmware_tags()`), module identity, `functions`, `tables`, `native_pages`, optional `boot_drive` (slot 0 exclusive, defaults to `'A'`), centralized `port` constants (emitted automatically into `bindings/platform_port_profile.h` as `FX_PORT_*` alongside shared `FENESTRA/BOOT.BIN` and strict FAT32 `8.3` per-firmware `<TAG6>` paths `PORTS/P_<TAG6>.BIN`, `B_<TAG6>.FLG`, and `S_<TAG6>.0/1`), `host/inspect_card_format.py` Safe Format entrypoints (`format_site`, `format_mbr_site`, `mkdir`, `rmdir`, `setattr`, `media_dirs`), `host/inspect_nvm_guard.py` `DataService` NVM write/erase entrypoints and block-ID table spec, `zplugin` metadata (`vendor`, `model`, `firmware`, `region='nor-eg'`, `base=0x160000`, `unit_bytes=0x20000`, `name`, and `loader_name`), and the centralized `BUILD-10` target descriptors (`ptp_identity`, `card_boot_hooks`, `card_capacity`, `capture_provider`, and `build` — validated by `validate_target_descriptors()`). Because shared host scripts (`build_dist.py`, `build_card_loader.py`, `build_card_fenestra.py`, `ptp_contract.py`, `verify_build_identity.py`, `verify_native_namespace.py`, `verify_platform_build.py`) read all target metadata dynamically from `PROFILES`, onboarding a new Day-0 camera target does not require duplicating hardcoded target `if/elif` chains across shared tooling.

For EXPEED 7 `MAIN` images starting at `SOLID` (`0x40160000`), run the structural signature locator first to bootstrap and cross-check candidate offsets and bindings without manual hex-hunting:

```sh
python fenestra.py locate-profile --firmware inputs/new-main.bin --output build/located-profile.json
```

`host/locate_profile.py` directly accepts raw `MAIN`/`EG` images, `64/128/256 MiB` `P0` SPI NOR dumps (emitting `untrimmed_nor_slice: true` + warning when a full NOR slice is passed without `--compare-target`), and both odd-length and even-length `EG+CRC16` images. It locates the NOR partition table (`LOADER`/`SOLID`/`SNOR_USER`), `0x401a0000..0x40200000` RX reservation status, `system_dispatch` and all `eSyscCommandId_*` IDs, the 96-byte native page descriptor array, range-based card FCB/drive readiness gates (`16..128` FCBs reported as `fcb_count`), all three NOR resource getter sites (`site`, `site2`, `site3`) plus the `copy_submit` / `copy_xlate` DMA chain, RTOS MMU/heap/task/locale/menu globals, range-based UI dispatch clusters (`3..16` wait/poll loops), and range-based paired font-mutex clusters (`6..32` sites over `0x42xx` high-half addresses). Pass `--compare-target zr-c110`, `--compare-target z9-c532`, or `--compare-target z63-c201` to verify 100% agreement against an existing profile. All build commands (`dist`, `card-core`, `card-port`, `card-loader`, `build`, `module`, `export-sdk`) support out-of-tree `--output` / `--output-dir`, `--overwrite`, and `--timeout`. All three targets (`zr-c110`, `z9-c532`, `z63-c201`) expose `FX_PTP_OBSERVATION` parity (`src/observation.c`) alongside `FX_PTP_RTOS_MONITOR` (`op = 9/10/11`). Always verify every new target's displaced instruction windows and call ABIs independently before qualification.

Relocate and describe every required native binding for the new version. Changing an old profile's expected hash does not validate its addresses or ABI against another firmware.

## 2. Identify the minimum installation hooks

Locate stock startup-complete, normal-shutdown and card-mount events, native page/text lookups, navigation and input dispatch. Check touch, directional controls/joystick and locale-dependent layouts.

For each hook, record its virtual address, containing image, original instruction length and hash, register/stack convention, call versus tail-branch behavior, continuation address, reentrancy and task context. A mid-function window has a different contract from a function entry; for example, the common UI dispatch gate cannot treat x0 as an ordinary page argument.

Choose validated executable space or an explicit mapping strategy. Existing profiles use reserved RX space in the original image. Validate the original contents and available link size on the new target independently.

## 3. Generate displaced instructions

`host/displaced.py` reads required instructions from a validated original application and generates local `.inc` files. Distributed `.S` sources contain the include references and project-owned gate code.

PC-relative ADR/ADRP, literal loads, conditional branches and relative calls require relocation or a different hook location. `host/c110_capture_trampolines.py` only handles its explicitly checked instruction forms; it is not a general AArch64 relocator. Reject unsupported instructions at build time.

Include generated files in compiler dependencies and build identity. Independently compare linked trampolines with their original windows and verify continuation targets.

## 4. Implement required services

Create `src/platform/<profile>/` and reuse common `src/native_*.c` adapters where possible.

| Service | Required checks |
| --- | --- |
| Memory and cache | Allocation/free ABI, page size, execute permissions, cache/TLB synchronization |
| Tasks and waits | Creation, stacks, scheduling, timeout units, wake semantics, exit status |
| Card files | Path encoding, open flags, seek64, actual transfer counts, errors, close/flush |
| UI/input | Page namespace, object lifetime, touch hit-testing/routing, focus and revisions |
| Display | Surfaces, coordinates, synchronization, lock order, submission completion |
| PTP | Stock operation lookup, sessions, DeviceInfo extensions, cancellation/disconnect |
| Linux/RTOS bridge | Channel availability, pointer address spaces, privileges, request ownership |
| Fault isolation and shutdown | Per-module fault isolation, uncertain resource retention, normal shutdown hook, flag cleanup |

Report unsupported services as unavailable in capability queries. A no-op returning success is not a valid adapter for missing functionality.

## 5. Register named bindings

Use capability names such as `rtos.memory.allocate`, `camera.card.read` and `camera.display.scene`. Specify version, kind, ABI, context constraints and length. Existing function bindings use explicit conventions such as `aapcs64-u64x8`. Functions with structure parameters, different return conventions or floating-point arguments need suitable adapters.

Modules request names; profiles supply addresses and expected identities. Represent sensor formats and filesystem differences with general descriptors or distinct capability versions rather than extensive model-specific branches in modules.

## 6. Preserve owner and resource lifetimes

Associate every callback, hook, task, mapping and buffer with its owner. Determine whether stock code retains pointers, invokes callbacks asynchronously and stops access before reclamation. Retain resources until reboot if access cannot be proven to have stopped.

Successful address translation does not establish DMA readiness. Pixel leases and device buffers require checks for producer completion, consumer references, stride, packing, dimensions, cache attributes and invalidation timing. Capture capability must be demonstrated by actual acquisition, not container metadata or a synthetic image.

## 7. Integrate build and independent validation

The common sequence is `profile → original identity check → binding generation → compilation → independent validation → SAPLUGIN v6 .zplugin + card bundle packaging`. Extend CLI target choices and builder dispatch without depending on historical development directories.

Independent checks should cover:

1. Complete original application identity and every patch window's address and digest.
2. Link-region bounds and each branch's actual ELF symbol target.
3. Byte-for-byte reconstruction of the original application when declared patches are reversed, rejecting undeclared changes.
4. Complete compiler dependency identity and consistent embedded identity copies.
5. Stock page slots, empty slots and special navigation values, with no new-page conflicts.
6. AnyZCam SAPLUGIN v6 maximal changed-run coalescing, IEEE CRC-32 preimage and replacement verification, touched `128 KiB` NOR unit bounds, and full post-patch SHA-256 replay (`zplugin-inspect`).

## 8. Emulator and hardware testing

QEMU is not bundled. Use an emulator matching the target firmware and keep generated images, recordings and snapshots in local build directories. Implement interfaces against native firmware APIs; emulator-only MMIO is not a substitute. Record missing device coverage, including touch, and exercise available input paths.

Test in order: stock baseline boot; inactive cold boot and normal shutdown; boot-time `Enable` toggle and reboot activation; module discovery/management; touch and joystick navigation; USB enable/disable and disconnect; faults and abnormal-shutdown guard; restart recovery; memory pressure and concurrent modules.

Hardware tests must identify the exact build and begin with limited observations. Sensor modes, effective RAW bit depth, precapture buffers and decoded output files require separate feature testing. Distinguish static analysis, instruction-level emulation, full-system QEMU and physical-device results.

## Port deliverables

Provide the profile, project-owned adapters, API differences, build commands and compatibility information. Supply stock `MAIN`/`EG` SHA-256 hashes and explicit input formats for local keyless `.zplugin` and card-bundle generation. Exclude vendor disassembly/tables, firmware binaries, card contents and identifying device logs. Run shared regressions for existing profiles as well as the new target.
