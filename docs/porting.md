# Platform porting guide

## Target definition and prerequisites

A port targets an exact camera model, firmware revision, and original application SHA-256. The five supported EXPEED 7 profiles (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`) share one byte-identical universal Core (`BOOT.BIN`), while each firmware has independently verified startup events, menu namespaces, function ABIs, Safe Format / `DataService` NVM Guard / NOR specs, and MMU/task interfaces. Never copy raw addresses between sibling bodies or minor firmware updates (see [Engineering lessons and permanent invariants](engineering-lessons.md)).

Prepare the unencrypted stock `MAIN`/`EG` application image (or `128 MiB` `P0` SPI NOR dump via AnyZCam), its full SHA-256 digest, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`, `llvm-size`), and a target test environment. Keep firmware dumps, disassembly, and vendor tables strictly in local gitignored `inputs/` directories.

## Architectural boundary rules (Loader / Core / Thin Port)

Respect the hard binary layer boundaries enforced by `host/verify_architecture_boundaries.py` and `host/verify_frozen_loader.py`:

- **Frozen Card Loader (`card-loader`, `src/card_boot_{entry,native}.c`, `src/card_payload.c`, `src/memory.c`, `host/build_card_loader.py`)**: per-target `<= 8,192 B` binary (`0x401fd000..0x401ff000`, currently `8,048 B` synthetic / `8,136–8,144 B` across all 5 stock ROMs with `48–56 B` headroom, `data_bss = 0`, `simd_fp = 0`; control page at `0x401ff000..0x40200000`). Preserves slot 0 (`boot_drive`) exclusive boot, `READ_CHUNK = 512 KiB`, runtime-probed GPR-only AArch64 `crc32x`/`crc32b`, `BARRIER_POLL_MS = 2`, `FNB3+FPI1` PIE DDR loading (`<= 16 MiB`, `R_AARCH64_RELATIVE`, W^X `protect_rx`), `FxCardPayloadBoot` v3 (`144 B`, `loader_abi = 3`, `loader_flags = 0x7f`), `COMMITTING`/`ABORT`/`COMMIT_UNCERTAIN` linearization, and `10 s` idle / `30 s` hard progress-lease timeouts.
- **Universal PIE Core (`card-core`, `128` TUs in `CORE_SHARED_SOURCES`, `0` `PORT_COMMON_SOURCES`, `BOOT.BIN`)**: camera-agnostic and byte-identical across all EXPEED 7 targets. Never add `#ifdef` model branches, camera-specific addresses, or single-body capture/trace hooks to Core. All shared runtime updates ship as a single `BOOT.BIN` drop-in with zero Port rebuilds under `FxCorePort v4` (`"FXPORT-ABI-v4:"`).
- **Thin Pure-Data Port (`card-port`, `targets/<target>.json` + `src/platform/<target>/`)**: strictly **`<= 24 KiB`**, **`<= 25` Core IAT imports**, **`0` Core runtime C functions compiled into the Port ELF** (all 5 current EXPEED 7 thin Ports measure `21,308–21,328 B`, `22` imports, `52` routes, `1,248 B` veneer island). Every Port must supply a unique `FxPortBoardProfile.record_identity` so shared multi-camera cards isolate startup journals cleanly.

## 1. Author a declarative target profile (`targets/<target>.json`)

All target profiles are declarative JSON documents under `targets/<target>.json`, loaded dynamically by `host/profile_registry.py` (`host/platform_profiles.py` is a thin compatibility façade; shared builders and verifiers resolve targets from the registry with zero target `if/elif` chains).

First run the structural locator against the unencrypted stock `MAIN`/`EG` image (or `64/128/256 MiB` `P0` SPI NOR dump or `EG+CRC16` image) to bootstrap candidate offsets:

```sh
python fenestra.py locate-profile --firmware inputs/new-main.bin --output build/located-profile.json
```

Pass `--compare-target zr-c110`, `--compare-target zr-c200`, `--compare-target z9-c532`, `--compare-target z9-c533`, or `--compare-target z63-c201` to cross-check against an existing firmware. Then create `targets/<target>.json` specifying:

- **Identity & metadata**: `model`, `version`, `size`, full `sha256` (unique 24-bit `<TAG6>` verified by `validate_unique_firmware_tags()`), `module_identity` (`= sha256` for all new targets), `record_identity`, `boot_drive` (slot 0 exclusive, default `'A'`), optional `ddr_range`, and `about` metadata (`port_version`, `port_author`, `port_copyright`).
- **Deliverable & descriptor fields**: `zplugin` (`vendor`, `model`, `firmware`, `region`, `base`, `unit_bytes`, `name`, `loader_name`), `build`, `ptp_identity`, `card_boot_hooks`, `card_capacity`, `port` constants (emitted automatically into generated `bindings/platform_port_profile.h`).
- **Hardware protection & NOR tables**: `safe_format` (`format_site`, `format_mbr_site`, `mkdir`, `rmdir`, `setattr`, `media_dirs`, preimages), `nvm_guard` (5 NVM hooks, block table VA/count, guarded `block_ids`, preimages), `nor_layout_offset`, `nor_access`, `nor_resource`, `nor_cpu`, `functions` (native named bindings — e.g. `86` on ZR, `85` on Z9, `80` on Z6III), `tables`, and `native_pages`.

Validate the new JSON descriptor immediately with `python -m unittest tests/test_profile_registry.py` (`validate_target_descriptors()`).

## 2. Implement the 7-file `FxCorePort v4` thin Port

Create `src/platform/<target>/` containing strictly the pure-data profile tables and minimal AArch64 displaced hook gates (`7` files):

| File | Responsibility |
| --- | --- |
| `hal_profile.c` | Exports immutable `FxPortServicesV4` (`264 B`), `FxPortHal` (`264 B`), `FxPortBoardProfile` (`584 B`), `FxPortAboutInfo` (`48 B`, optional `FxAboutEasterEgg *` `56 B`, default `NULL` so `Port Author` `0x7fe3` stays read-only/non-enterable), `FxPortInstallSpec` (`192 B`), `FxPortSafeFormatSpec` (`88 B`), `FxPortNvmSpec` (`160 B`), `FxPortNorBoardSpec` (`80 B`), optional pure-data `FxPortObservationProfile` (`80 B`), `FX_PORT_DEFINE_PTP_IDENTITY(...)`, and `FX_PORT_DEFINE_METADATA(...)`. |
| `display_profile.c` | Immutable `FxNativeDisplayProfile` / OpenVG framebuffer descriptor tables (zero Core display logic). |
| `ui_dispatch_profile.c` | Immutable UI/event/navigation descriptors and Setup template row index (`+2`). |
| `rtos.c` | Minimal RTOS monitor profile table (no duplicated Core RTOS/Linux code). |
| `startup_trampoline.S` | Displaced AArch64 hook gates for startup, menu, Safe Format, NVM Guard, and NOR routes (including generated `.inc` preimage windows from `host/displaced.py`). |
| `ptp_trampoline.S` | Displaced PTP lookup, session, and operations-extension hook gates. |
| `rtos_printf.S` | Displaced RTOS `printf` capture gate for `USB Debug` output. |

### `FxCorePort v4` NULL-Fallback Convention

Thin Ports leave optional HAL pointers `NULL` (`0`) whenever Core's generic implementation suffices:

- `FX_PORT_PTP_STATE_FN = 0`: Core drives PTP polling and buffer negotiation (`fx_port_ptp_ensure_buffers()` / `fx_port_ptp_try_detach_buffers()`) directly. Never call stock `PTP_BUF_FN()` outside active USB callbacks (pre-USB returns `0x0c` across all 5 EXPEED 7 ROMs); supply only verified `PTP_LEN_FN` (`0x1FFFF8`) and USB-callback-safe payload hooks.
- `mmu_attributes = NULL` / `mmu_protect = NULL`: Core falls back automatically to `fx_native_mmu_query_attr_locked()` and `fx_native_mmu_protect_all_roots()`.
- `obs = NULL`: Core automatically provides generic Template 2 (`FX_OBS_TEMPLATE_CUSTOM`, 1..16 segments) read-only observation with full 9/9 PTP parity (`FX_PTP_CAPABILITIES = 511`).
- `about.easter_egg = NULL`: Core renders `Port Author` (`0x7fe3`) as a non-enterable read-only row on About page `0x7002`.

Never add camera-specific capture, sensor-trace, or event-trace hooks to a Port; report unsupported capabilities as unavailable (`0`) rather than stubbing success.

## 3. Generate displaced instructions and verify bindings

`host/displaced.py` extracts original instructions from the SHA-256-verified stock firmware into local generated `.inc` files, rejecting unsupported PC-relative `ADR`/`ADRP`/literal loads or relative branches inside displaced windows. For every hook, verify its virtual address, original instruction length/digest, register/stack convention, call vs tail-branch behavior, continuation address, reentrancy, and IRQ/task context.

Verify named bindings (`rtos.memory.allocate`, `camera.card.*`, `camera.display.scene`, `rtos.mmu.*`, etc.) with explicit ABIs (such as `aapcs64-u64x8`), context constraints, and owner-lifetime retention rules.

## 4. Enforce binary ratchets, ROM contracts, and multi-scale gates

Every new Port must pass all offline binary and contract checks before hardware bring-up:

```sh
# 1. Build loader, universal Core, thin Port, and replay-verified .zplugin
python fenestra.py dist --firmware <target>=inputs/<target>-main.bin --output build/dist --overwrite

# 2. Enforce Frozen Loader (<= 8,192 B, data_bss=0, simd_fp=0)
python host/verify_frozen_loader.py

# 3. Enforce binary ELF ratchets (Port <= 24 KiB, <= 25 imports, 0 Core C; 0 dead Core exports)
python host/verify_architecture_boundaries.py --ratchet-check \
  --core-elf build/card-core/main.elf \
  --port-pair build/dist/card/FENESTRA/PORTS/P_<TAG6>.BIN:build/<target>-card/port.elf

# 4. Enforce 5-ROM hardware contracts (hooks, Safe Format, NVM Guard, NOR, OSCOM POOL, PTP buffer)
python host/verify_target_rom_contracts.py --firmware <target>=inputs/<target>-main.bin

# 5. Replay-verify SAPLUGIN v6 .zplugin
python fenestra.py zplugin-inspect build/dist/plugins/<target>-loader.zplugin \
  --target <target> --original inputs/<target>-main.bin

# 6. Run full strict verification suite (Scales 1–4)
python -B fenestra.py verify --strict --firmware <target>=inputs/<target>-main.bin
```

## 5. Staged emulation and hardware bring-up

Test in order: (1) stock baseline boot; (2) inactive cold boot (`Enable: Off`) and clean shutdown; (3) `USB Debug` 9/9 PTP parity in inactive & `Safe mode`; (4) `Enable -> Next On` early-boot activation, module discovery, `INDEX.FXC`, and 4-tier lifecycle (`RESIDENT`, `ONESHOT`, `ON_DEMAND`, `DORMANT`); (5) `About` 7-row UI, WonderLantern apps, touch/joystick navigation; (6) Safe Format & Virtual NVM persistence; (7) fault isolation, `SHUTDOWN_CANCEL`, abnormal-shutdown `Safe mode`, and restart recovery.

Distinguish static analysis, Unicorn emulation, full-system QEMU, and physical-device results strictly (`physical_qualified: false` until verified on real camera hardware).

## Port deliverables

Provide `targets/<target>.json`, the 7 files under `src/platform/<target>/`, documented native binding differences, exact stock `MAIN`/`EG` SHA-256 digests, and updated `SOURCE-INVENTORY.json` passing `verify_source.py --distribution`. Never commit vendor disassembly, raw firmware bytes, card dumps, or private workstation paths.
