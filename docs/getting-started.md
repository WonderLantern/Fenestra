# Getting started

## 1. Choose a workflow

- **Install a release on camera**: use **[AnyZCam](https://github.com/AnyZcam)** (**ZFlashKit** GUI or **ZFlashCli** CLI) to install the target's `.zplugin` file (`*-loader.zplugin` recommended, or standalone embedded `*.zplugin`) and copy `FENESTRA/` to your slot 0 (`"A:"`) memory card. Neither Python, LLVM, nor keys are required to install prebuilt `.zplugin` deliverables. If upgrading from any pre-v1.0 `FNB1` or draft `FNB2`/`loader_abi = 2` loader, flash the finalized v1.0 `FNB3+FPI1` (`loader_abi = 3`) `*-loader.zplugin` together with the updated `BOOT.BIN` and `PORTS/P_<TAG6>.BIN` — card-only updates apply across all builds sharing the finalized v1.0 `FNB3+FPI1` and `FxCorePort v4` (`"FXPORT-ABI-v4:"`) contracts, allowing future `1.x` Core updates without NOR re-flashing or Port rebuilds. Note that v1.0 uses strict `8.3` per-firmware startup journals (`B_<TAG6>.FLG`, `S_<TAG6>.0/1`) rather than pre-v1.0 `BOOT.FLAG`/`STARTUP.0/1`, so upgrading from legacy drafts starts clean with `Enable: Off`. See [AnyZCam installation and `.zplugin` deliverables](anyzcam.md).
- **Build AnyZCam deliverables from source**: install Python 3.11+, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`, `llvm-size`), and `requirements.txt`, and supply the unencrypted stock `MAIN`/`EG` application image or a `128 MiB` `P0` SPI NOR dump (for example from `ZFlashCli dump P0`). **No firmware repacking and no secret keys are required.**
- **Develop `.wlm` modules**: install Python 3.11+ and LLVM. Original firmware images and keys are not required. Build target-pinned modules with `--target zr-c110`, `--target zr-c200`, `--target z9-c532`, `--target z9-c533`, or `--target z63-c201`, or build cross-camera portable EL0 modules with `--portable` (optionally declaring `--lifecycle-tier {resident,oneshot,on-demand,dormant}` and `--trigger-mask`).

> **Qualification status (`physical_qualified: false`):** Offline builds, sanitizers, multi-ROM disassembly contracts, Unicorn emulation, and 4-core QEMU suites do not replace physical camera hardware qualification.

## 2. Prepare a workspace

Create local input and build directories in the extracted source tree (both are gitignored; NTFS, ext4, and APFS publish via `os.link()`, while FAT32/exFAT workspaces publish `fsync`ed sibling temporary files via atomic no-replace rename — `MoveFileW` on Windows or `renameat2(RENAME_NOREPLACE)` on Linux — so destinations never expose partial bytes):

```text
inputs/      Unencrypted stock MAIN/EG images or 128 MiB P0 SPI NOR dumps
build/       Build outputs, verification receipts, card bundles, and .zplugin files
```

Create a virtual environment and install build/test dependencies:

```sh
python -m venv .venv
python -m pip install -r requirements.txt
```

For USB/PTP host debugging tools, also install `requirements-host.txt`. Linux and macOS PyUSB require system `libusb`; Windows uses the built-in WPD driver without replacing the camera USB driver.

Confirm that `clang --version`, `ld.lld --version`, `llvm-objcopy --version`, `llvm-nm --version`, and `llvm-size --version` are available on `PATH` and target `aarch64-none-elf`.

## 3. Build a complete 5-target AnyZCam distribution (`dist`)

Build all `.zplugin` installers and the shared multi-camera `card/FENESTRA/` directory in one command (supply one to five `--firmware TARGET=PATH` pairs):

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/z63-c201-main.bin \
  --output build/dist
```

`build/dist` must not already exist (unless `--overwrite` is passed). The packager builds inside a sibling staging directory and publishes atomically only after every target and `manifest.json` succeed (deleting the staging directory on any failure). It verifies each stock input's complete SHA-256, checks 24-bit `<TAG6>` uniqueness across declarative `targets/*.json` profiles, compiles and verifies the Frozen Card Loaders (`<= 8,192 B`, `data_bss = 0`, `simd_fp = 0`), the single shared universal `FNB3+FPI1` `BOOT.BIN` Core (`467,288 B`, `867` exports), thin per-firmware `PORTS/P_<TAG6>.BIN` Ports (`21,308–21,328 B`, `22` imports, `52` routes), and standalone embedded cores, replay-verifies every `.zplugin` against its stock image, and writes:

- `build/dist/plugins/zr-fenestra-c110-loader.zplugin`, `zr-fenestra-c200-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, `z9-fenestra-c533-loader.zplugin`, and `z6iii-fenestra-c201-loader.zplugin` (recommended card-boot hooks)
- `build/dist/plugins/zr-fenestra-c110.zplugin`, `zr-fenestra-c200.zplugin`, `z9-fenestra-c532.zplugin`, `z9-fenestra-c533.zplugin`, and `z6iii-fenestra-c201.zplugin` (standalone embedded builds; omit with `--no-embedded`)
- `build/dist/card/FENESTRA/` (single shared `BOOT.BIN`, plus `PORTS/P_606D61.BIN`, `PORTS/P_3816AE.BIN`, `PORTS/P_6380DE.BIN`, `PORTS/P_21EE53.BIN`, and `PORTS/P_D78E4D.BIN`)
- `build/dist/manifest.json` (records `requires_card_files`, full `fenestra_install_files`, capability flags, and per-target size/headroom budgets)

## 4. Build individual targets

All five targets build identically with zero model-specific capture or trace flags (`BOOT.BIN` is `467,288 B` and every thin Port is `21,308–21,328 B`; ad-hoc EL1 probes use `USB Debug` `op = 9`):

```sh
# Lightweight Frozen Card Loader .zplugin for any single target
python fenestra.py card-loader --target zr-c110 --firmware inputs/zr-c110-main.bin --output build/zr-c110-loader
python fenestra.py card-loader --target zr-c200 --firmware inputs/zr-c200-main.bin --output build/zr-c200-loader
python fenestra.py card-loader --target z9-c532 --firmware inputs/z9-c532-main.bin --output build/z9-c532-loader
python fenestra.py card-loader --target z9-c533 --firmware inputs/z9-c533-main.bin --output build/z9-c533-loader
python fenestra.py card-loader --target z63-c201 --firmware inputs/z63-c201-main.bin --output build/z63-c201-loader

# Universal shared Core once + per-firmware thin Ports
python fenestra.py card-core --output build/card-core
python fenestra.py card-port --target zr-c110 --firmware inputs/zr-c110-main.bin --core build/card-core --output build/zr-c110-card
python fenestra.py card-port --target zr-c200 --firmware inputs/zr-c200-main.bin --core build/card-core --output build/zr-c200-card
python fenestra.py card-port --target z9-c532 --firmware inputs/z9-c532-main.bin --core build/card-core --output build/z9-c532-card
python fenestra.py card-port --target z9-c533 --firmware inputs/z9-c533-main.bin --core build/card-core --output build/z9-c533-card
python fenestra.py card-port --target z63-c201 --firmware inputs/z63-c201-main.bin --core build/card-core --output build/z63-c201-card

# Optional standalone embedded .zplugin
python fenestra.py build --target zr-c200 --firmware inputs/zr-c200-main.bin --output build/zr-c200-embedded
```

## 5. Inspect and verify `.zplugin` deliverables

Replay-verify any `.zplugin` file offline against its stock `MAIN`/`EG` image or `128 MiB` `P0` NOR dump:

```sh
python fenestra.py zplugin-inspect build/dist/plugins/zr-fenestra-c200-loader.zplugin \
  --target zr-c200 \
  --original inputs/zr-c200-main.bin
```

## 6. Slot 0 (`A:\FENESTRA\`) card layout and camera controls

Copy `FENESTRA/` to physical **slot 0 (`"A:"`)**:

```text
A:\FENESTRA\
  BOOT.BIN                 # Single shared universal Core (all 5 targets)
  INDEX.FXC                # Auto-generated validated module metadata cache (CRC-32 + dir fingerprint)
  PORTS\
    P_606D61.BIN           # zr-c110
    P_3816AE.BIN           # zr-c200
    P_6380DE.BIN           # z9-c532
    P_21EE53.BIN           # z9-c533
    P_D78E4D.BIN           # z63-c201
  B_<TAG6>.FLG             # Active-boot crash-guard flag (cleared on clean shutdown)
  S_<TAG6>.0 / S_<TAG6>.1  # Dual-slot startup journal (Enable state)
  NVM\<TAG6>\B_<XX>.0/.1   # Card-Backed Virtual NVM A/B CRC-32 shadow blocks
  LOADORD.TXT              # Optional explicit module load order
  <module>.wlm             # Enabled module (RESIDENT, ONESHOT, ON_DEMAND, or DORMANT)
  <module>.wlm.disabled    # Disabled module on exFAT (or <stem>.off on FAT32; 0 reads at boot)
```

The Fenestra menu provides `Enable`, `Settings` (card-boot read-only status), `Modules`, `USB Debug`, `Safe format` (card-boot), `Clear virtual NVM` (card-boot), `Reset settings`, `About`, and `Back` identically across all five targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`; standalone embedded builds omit card-boot-only `Settings`, `Clear virtual NVM`, and `Safe format`):

- **`Enable`** (`0x7ff5`, defaulting to `Off`): controls whether the **next boot** loads enabled `.wlm` / `.nor` modules during early boot (before Stage-4 `Create2nd`). All five targets share `include/fenestra_startup_ui.h` displaying `Off`, `Next On`, `Saving`, `Save error`, `Loading`, `On`, `Next Off`, `Safe mode`, `Checking card`, `Card error`, `Error`, or `Stopping`.
- **`Settings`** (`0x7ffa`, card-boot read-only): displays `Normal` (stock Flash active), `Virtual` (Card-Backed Virtual NVM Shadow Store active under `A:\FENESTRA\NVM\<TAG6>\`), `Volatile` (RAM-only fallback if card I/O degrades; internal Flash stays protected), or `Clearing` / `Cleared`.
- **`Modules`** (`0x7ff4`): enable/disable individual `.wlm` packages for the next boot; WonderLantern hosts loaded module pages.
- **`USB Debug`** (`0x7ff7`): decoupled from module activation across all five targets with full 9/9 PTP parity (`FX_PTP_CAPABILITIES = 511`) — usable even when `Enable` is `Off` or in `Safe mode`.
- **`Safe format`** (`0x7ff8`, card-boot default `On`): Fenestra-preserving media-cleanup mode wiping media folders (`DCIM`, `CLIPDATA` on ZR, `MISC`) while preserving `A:\FENESTRA\` and `A:\SAPPLED.BIN`; switch `Off` when a genuine stock format is needed.
- **`Clear virtual NVM`** (`0x7ffb`, card-boot): removes `A:\FENESTRA\NVM\<TAG6>\` and resets the Shadow Cache on the worker thread.
- **`Reset settings`** (`0x7ff9`): enabled **only** when all present `S_<TAG6>.0/1` journal slots report `FX_INTEGRITY` corruption; dispatches `FX_START_RESET` to restore `Enable: Off` while preserving `B_<TAG6>.FLG` and any valid foreign-identity records.
- **`About`** (`0x7ffc` -> page `0x7002`, reader `0x7003` with `Prev`/`Next`): 7-row menu showing `Fenestra` (version `1.0.0`, `FxCorePort v4`, active target), `Fenestra Contributors` (single contributor verbatim or `<first> et al.` for multiple; opens the paged Contributors list by default or an active `FxAboutEasterEgg` when attached), `Port` (model, firmware, `<TAG6>`, `52` routes, Port contributors/version), `Port Contributors` (same list-or-easter-egg behavior), `License` (`PolyForm-Noncommercial-1.0.0` + `EXCEPTIONS.md`), `Credits & Notice`, and `Back`.

If an abnormal shutdown leaves `A:\FENESTRA\B_<TAG6>.FLG` on the card, Fenestra boots into `Safe mode` (leaving modules unloaded while keeping `Modules` and `USB Debug` usable). Toggling `Enable` from `Safe mode` persists `FX_STARTUP_AUTO`, clears `B_<TAG6>.FLG`, and sets `Next On`.

**Stock settings persistence:** in card-boot mode, loading any enabled compatible `.wlm` monotonically latches the `DataService` NVM guard through shutdown so volatile module settings never poison internal camera Flash, while saving settings to `A:\FENESTRA\NVM\<TAG6>\`. To save ordinary stock settings permanently into internal Flash, switch `Enable` to `Next Off`, reboot into clean stock mode, make your changes, then switch `Enable` back to `Next On`.

**4-tier module lifecycle & `INDEX.FXC`:** modules declare `resident` (default), `oneshot` (run once at boot then reclaim), `on-demand` (0 B module RAM at boot; launched via the reusable worker pool on triggers such as `menu-open` or `usb-connected`), or `dormant` (`0` reads/RAM). Core maintains `A:\FENESTRA\INDEX.FXC` automatically (protected by IEEE CRC-32, `target_sha256`, and a 64-bit directory fingerprint) to accelerate subsequent cold boots; deleting `INDEX.FXC` is always safe and simply triggers a clean re-scan on the next boot.

Place `.wlm` modules (keep stems `<= 8` chars for FAT32; SFN-mangled `~` `.wlm` names are skipped) and `.nor` overlays in `A:\FENESTRA\`. On a shared multi-camera card, each camera loads matching target-pinned `.wlm` files and `--portable` EL0 `.wlm` files while marking foreign-target `.wlm` packages `Incompatible`. Duplicate `<id>.wlm` / `<id>.wlm.disabled` (or `.off`) conflicts are isolated per identity without aborting unrelated valid modules.

## 7. Complete `fenestra.py` CLI Reference (17 Subcommands & All Flags)

Top-level options: `-V` / `--version` (prints Fenestra version `1.0.0`). `fenestra.py module` dispatches directly to `host/build_sdk_module.py` (identical to `build_module.py` in an exported SDK; see [Module development](module-development.md) for all 36 module builder flags).

| Subcommand | Purpose | Complete CLI Flags |
| --- | --- | --- |
| `build` | Compile, verify, and emit a standalone embedded AnyZCam `.zplugin` | `--target`, `--firmware`, `--output`, `--overwrite`, `--timeout` (default `120`) |
| `card-loader` | Build a lightweight Frozen Card Loader `.zplugin` (`<= 8,192 B`) | `--target`, `--firmware`, `--output`, `--overwrite`, `--timeout` (default `120`), `--emit-main` (also emit patched `MAIN` image for offline inspection) |
| `card-payload` | Wrap a raw AArch64 binary into an `FNB3` `BOOT.BIN` card payload | `--image`, `--entry-offset`, `--output` |
| `card-core` | Build the universal shared `FNB3+FPI1` PIE `BOOT.BIN` Core | `--output`, `--overwrite`, `--timeout` (default `180`) |
| `card-port` | Build a thin `FxCorePort v4` `P_<TAG6>.BIN` Port against `--core` | `--target`, `--firmware`, `--core`, `--output`, `--overwrite`, `--timeout` (default `180`) |
| `export-sdk` | Export a standalone 64-header module SDK (no firmware required) | `--output`, `--overwrite` |
| `dist` | Build complete multi-target `.zplugin` + shared `card/FENESTRA/` bundle | `--firmware TARGET=PATH` (repeatable), `--no-embedded` (omit embedded `.zplugin`s), `--output`, `--overwrite`, `--timeout` (default `180`) |
| `module` | Compile and pack a `.wlm` SDK or native module (forwards to `host/build_sdk_module.py`) | Positional `source`, `--id`, `--target` / `--portable`, `--output-dir`, `--overwrite`, `--native`, `--source`, `--simd`, `--simd-source`, `--library`, `--include-dir`, `--required`, `--optional`, `--optimize`, `--debug`, `--no-werror`, `--clang`, `--lld`, `--timeout`, `--native-stack-bytes`, `--user-stack-bytes`, `--period-ms`, `--budget-ms`, `--lifecycle-tier`, `--trigger-mask`, `--nor`, `--nor-pin`, `--nor-optional`, `--emit-manifest`, `--feature-id`, `--version`, `--provides`, `--requires`, `--conflicts`, `--sdk-min`, `--sdk-max` |
| `zplugin` | Pack an AnyZCam SAPLUGIN v6 patch or combine 1..64 v6 files into a v7 bundle | `--target`, `--original`, `--patched`, `--bundle BUNDLE [...]`, `--output` |
| `zplugin-inspect` | Inspect and optionally replay-verify a `.zplugin` against stock ROM | Positional `file`, `--original`, `--target` |
| `range-substitution` | Pack a manifest-driven file/range substitution payload | `--manifest`, `--output` |
| `nor-diff` | Diff original vs patched firmware/slice into an `FNOR` `.nor` overlay | `--original`, `--patched`, `--target`, `--base-offset` (default `0x160000` for `EG`/`MAIN`), `--merge-gap`, `--no-orig-sha` (omit per-span readback SHA-256 for large `SNOR_USER` overlays), `--output` |
| `nor-inspect` | Inspect headers, spans, and digests of an `FNOR` `.nor` file | Positional `file` |
| `nor-module` | Build a declarative `.wlm` module carrying `FND1` `.nor` declarations | `--target`, `--nor` (repeatable), `--pin` (repeatable local `.nor` for SHA-256 pin), `--optional`, `--lifecycle-tier {resident,oneshot,on-demand,dormant}`, `--trigger-mask`, `--output` |
| `locate-profile` | Structurally locate candidate hook/table offsets in a stock firmware | `--firmware`, `--compare-target`, `--output` |
| `manifest` | Validate `.manifest.json` files and optional on-card `.wlm`/`.nor` references | Positional `inputs [...]`, `--target`, `--card-dir`, `--sdk-version` |
| `verify` | Run Tier-0 static gates, parallel unit tests, and optional Tier-2 suites | `--strict`, `--with-mutants`, `--with-auto-mutants`, `--with-chaos`, `--chaos-seeds` (default `20`), `--jobs`, `--firmware TARGET=PATH` (repeatable), `--firmware-dir`, `--tmp-dir`, `--json-out`, `--pattern` (default `test_*.py`), `--skip-tier0`, `--timeout` (default `900`) |

## 8. Troubleshooting

| Failure | Action |
| --- | --- |
| Wrong original firmware length or identity | Supply an unencrypted stock `MAIN`/`EG` image (`88,157,349 B` for `zr-c110`, `89,067,221 B` for `zr-c200`, `81,823,629 B` for `z9-c532` / `z9-c533`, `88,830,367 B` for `z63-c201`) or a matching `128 MiB` `P0` SPI NOR dump. |
| AnyZCam `SAPPLED.BIN` does not boot | Confirm the card uses an MBR partition table (`<= 2 TB`, FAT32/exFAT), is in Slot 1, and uses CFexpress 2.0 (PCIe 3.0) rather than CFexpress 4.0 or 4 TB. |
| LLVM tool not found | Put `clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`, and `llvm-size` from the same LLVM installation on `PATH`. |
| Output directory already exists | Choose a new subdirectory beneath `build/` or pass `--overwrite`. |
| SDK module shown as `Incompatible` | Rebuild with the camera's `--target` (or `--portable` for pure EL0 SDK modules). |
| `Enable` shows `Card error` (corrupt journal) | If all present `S_<TAG6>.0/1` slots report `FX_INTEGRITY`, select `Reset settings` to recreate defaults (`Enable: Off`), or delete only `A:\FENESTRA\S_<TAG6>.0` and `S_<TAG6>.1` offline. |
| Early-boot failure (`core_stage` / `core_result` at `0x401ff014..0x401ff01b`) | Inspect `phase`, `gate`, `core_stage` (`1=LOADER_READ .. 8=COMPLETE, 9=ATTACH_DEFERRED`), and `core_result` against the control-page table in [card-payload.md](card-payload.md). |
| Unexpected native menu or camera behavior | Boot without `FENESTRA/` on the card (card-boot mode) or run AnyZCam **Revert** (`ZFlashKit` / `ZFlashCli revert`) to restore stock NOR flash, then report the model, digest, and reproduction steps. |

Local `build/` directories can contain displaced original firmware instructions and workstation paths. Share only the error message, source revision, and SHA-256 digests.
