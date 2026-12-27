# Getting started

## 1. Choose a workflow

- **Install a release on camera**: use **[AnyZCam](https://github.com/AnyZcam)** (**ZFlashKit** GUI or **ZFlashCli** CLI) to install the target's `.zplugin` file (`*-loader.zplugin` recommended, or standalone embedded `*.zplugin`) and copy `FENESTRA/` to your memory card. Neither Python, LLVM, nor keys are required to install prebuilt `.zplugin` deliverables. If upgrading from any pre-v1.0 `FNB1` or pre-release draft `FNB2`/`loader_abi = 2` loader, flash the finalized v1.0 `FNB3+FPI1` (`loader_abi = 3`) `*-loader.zplugin` together with the updated `BOOT.BIN` and `PORTS/P_<TAG6>.BIN` — card-only updates apply across builds sharing the finalized v1.0 `FNB3+FPI1` contract (whose extensible `24..256 B` header, `16 MiB` PIE DDR loading, and semantic `FxCorePort` v4 ABI decoupling allow future `1.x` Core updates without NOR re-flashing or Port rebuilds). Note also that v1.0 uses strict `8.3` per-firmware startup journals (`B_<TAG6>.FLG`, `S_<TAG6>.0/1`) rather than pre-v1.0 `BOOT.FLAG`/`STARTUP.0/1`, so upgrading from legacy `main` starts clean with `Enable: Off` (legacy files may be deleted). See [AnyZCam installation and `.zplugin` deliverables](anyzcam.md).
- **Build AnyZCam deliverables from source**: install Python 3.11+, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`), and `requirements.txt`, and supply the unencrypted stock `MAIN`/`EG` application image or a `128 MiB` `P0` SPI NOR dump (for example from `ZFlashCli dump P0`). **No firmware repacking and no secret keys are required.**
- **Develop `.wlm` modules**: install Python 3.11+ and LLVM. Original firmware images and keys are not required. Build target-pinned modules with `--target zr-c110` / `--target zr-c200` / `--target z9-c532` / `--target z9-c533` / `--target z63-c201`, or cross-camera portable EL0 modules with `--portable`.

## 2. Prepare a workspace

Create local input and build directories in the extracted source tree (both are gitignored; NTFS, ext4, and APFS publish via `os.link()`, while FAT32/exFAT workspaces publish fully `fsync`ed sibling temporary files via atomic no-replace rename — `MoveFileW` on Windows or `renameat2(RENAME_NOREPLACE)` on Linux — so destinations never expose partial bytes):

```text
inputs/      Unencrypted stock MAIN/EG images or 128 MiB P0 SPI NOR dumps
build/       Build outputs, verification receipts, card bundles, and .zplugin files
```

Create a virtual environment and install build/test dependencies:

```sh
python -m venv .venv
python -m pip install -r requirements.txt
```

For USB/PTP host debugging tools, also install `requirements-host.txt`. Linux PyUSB requires system `libusb`; Windows uses the built-in WPD driver without replacing the camera USB driver.

Confirm that `clang --version`, `ld.lld --version`, `llvm-objcopy --version`, and `llvm-nm --version` are available on `PATH` and target `aarch64-none-elf`.

## 3. Build a complete AnyZCam distribution (`dist`)

Build all `.zplugin` installers and the shared multi-camera `card/FENESTRA/` directory in one command (supply one or more `--firmware TARGET=PATH` pairs):

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z63-c201=inputs/eg2010_0201i0.bi \
  --output build/dist
```

`build/dist` must not already exist. The packager builds inside a sibling temporary staging directory and publishes atomically only after every target and `manifest.json` succeed (deleting the staging directory on any failure so no partial bundle is left behind). It verifies each stock input's complete SHA-256, checks 24-bit `<TAG6>` uniqueness across profiles, compiles and verifies the card-boot loaders, the single shared `FNB3` `BOOT.BIN` Core, per-camera `PORTS/P_<TAG6>.BIN` Ports, and standalone embedded cores, replay-verifies every `.zplugin` against the stock image, and writes:

- `build/dist/plugins/zr-fenestra-c110-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, and `z6iii-fenestra-c201-loader.zplugin` (recommended card-boot hooks)
- `build/dist/plugins/zr-fenestra-c110.zplugin`, `z9-fenestra-c532.zplugin`, and `z6iii-fenestra-c201.zplugin` (standalone embedded builds; omit with `--no-embedded`)
- `build/dist/card/FENESTRA/` (single shared `BOOT.BIN`, plus `PORTS/P_606D61.BIN`, `PORTS/P_6380DE.BIN`, and `PORTS/P_D78E4D.BIN`)
- `build/dist/manifest.json` (records `requires_card_files`, full `fenestra_install_files`, and per-target `arena_budget` sizes & headroom)

## 4. Build individual targets

Build only the lightweight card-boot loader `.zplugin` for a single target:

```sh
python fenestra.py card-loader --target zr-c110 --firmware inputs/zr-c110-main.bin --output build/zr-loader
python fenestra.py card-loader --target z9-c532 --firmware inputs/z9-c532-main.bin --output build/z9-loader
```

Build the shared card Core once and per-camera card Ports separately (`zr-c110` also accepts `--no-native-capture`, and opt-in `--sensor-trace` / `--event-trace`; default `fenestra.py dist` builds PIE DDR images up to `16 MiB` each — currently leaving `> 16.5 MiB` headroom on `zr-c110`, `z9-c532`, and `z63-c201` — and omits legacy hardcoded trace hooks in favor of the USB Debug `op=9` binary loader for custom on-demand diagnostics):

```sh
python fenestra.py card-core --output build/card-core
python fenestra.py card-port --target zr-c110 --firmware inputs/zr-c110-main.bin --core build/card-core --output build/zr-card
python fenestra.py card-port --target z9-c532 --firmware inputs/z9-c532-main.bin --core build/card-core --output build/z9-card
```

Build only a standalone embedded `.zplugin` with full platform reconstruction and Unicorn namespace checks:

```sh
python fenestra.py build --target zr-c110 --firmware inputs/zr-c110-main.bin --output build/zr-embedded
python fenestra.py build --target z9-c532 --firmware inputs/z9-c532-main.bin --output build/z9-embedded
```

## 5. Inspect and verify `.zplugin` deliverables

Replay-verify any `.zplugin` file offline against the stock `MAIN`/`EG` image or `128 MiB` `P0` NOR dump:

```sh
python fenestra.py zplugin-inspect build/dist/plugins/zr-fenestra-c110-loader.zplugin \
  --target zr-c110 \
  --original inputs/zr-c110-main.bin
```

## 6. Camera controls and modules

The Fenestra menu provides `Enable`, `Settings` (card-boot read-only status), `Clear virtual NVM` (card-boot), `Modules`, `USB Debug`, `Safe format` (card-boot), `Reset settings`, and `Back` on `zr-c110`, `z9-c532`, and `z63-c201` (standalone embedded builds omit the card-boot-only `Settings`, `Clear virtual NVM`, and `Safe format` rows — see the mode comparison table in [anyzcam.md](anyzcam.md)):

- **`Enable`** (unified boot-time master switch and live state, defaulting to `Off`): controls whether the **next boot** loads enabled `.wlm` / `.nor` modules in early boot (before Stage-4 `Create2nd`); modules no longer activate mid-session, so manage module switches in `Modules` first, toggle `Enable`, and reboot. All three ports share the canonical precedence table (`include/fenestra_startup_ui.h`) displaying `Off`, `Next On`, `Saving`, `Save error`, `Loading`, `On`, `Next Off`, `Safe mode`, `Checking card`, `Card error`, `Error`, or `Stopping`. If saving `Enable` encounters a card write or `B_<TAG6>.FLG` unlink failure, `Enable` shows `Save error` (never prematurely claiming `Next On`) and pressing `Enable` again retries the save/unlink cleanly. Existing strict-`8.3` per-firmware startup journals (`S_<TAG6>.0/1`) live on physical slot 0 (`"A:"`) and remain effective across updates.
- **`Settings`** (read-only status row in card-boot mode): directly reads `fx_card_port_nvm_status()` — displays `Normal` when stock camera settings write to internal Flash normally, `Virtual` when the Card-Backed Virtual NVM Shadow Store is active (`A:\FENESTRA\NVM\<TAG6>\B_<XX>.0/.1`, persisting settings across Fenestra-enabled reboots while keeping internal Flash untouched), `Volatile` if card storage is unavailable/degraded (RAM-only, internal Flash still protected), or `Clearing` / `Cleared` after invoking `Clear virtual NVM`.
- **`Clear virtual NVM`** (card-boot action): removes `<boot_drive>:\FENESTRA\NVM\<TAG6>\` and resets the Virtual NVM Shadow Cache on the worker thread so the next Fenestra-enabled boot starts fresh from the untouched stock internal-Flash baseline.
- **`Modules`**: enable/disable individual `.wlm` packages before booting with Fenestra enabled; WonderLantern hosts loaded module pages.
- **`USB Debug`**: decoupled from module activation on `zr-c110`, `z9-c532`, and `z63-c201` — usable whenever the port is online and not shutting down, including when `Enable` is `Off` or the camera booted into `Safe mode`.
- **`Safe format`**: `On` by default in card-boot mode — a Fenestra-preserving media-cleanup mode that wipes media directories instead of rebuilding the filesystem; switch `Off` when you need a true stock format to repair a card.
- **`Reset settings`**: greyed out during normal operation and on raw I/O errors; enabled only when all present startup journal slots `S_<TAG6>.0/1` — whether a sole slot or both slots — report `FX_INTEGRITY` corruption, restoring defaults with `Enable: Off` without touching valid foreign-identity records. If a crash flag `B_<TAG6>.FLG` is also present, `Reset settings` intentionally preserves `B_<TAG6>.FLG` so `Enable` transitions to `Safe mode` until you explicitly re-enable it.

If an abnormal shutdown leaves `FENESTRA\B_<TAG6>.FLG` on the card, Fenestra boots into `Safe mode` on the next boot (leaving modules unloaded while keeping `Modules` and `USB Debug` available). Toggling `Enable` from `Safe mode` clears `B_<TAG6>.FLG` and sets `Next On` for the following boot.

**Stock settings persistence (NVM guard & Card-Backed Virtual NVM):** in card-boot mode, once at least one enabled compatible `.wlm` begins loading on a boot, Nikon's persistent `DataService` internal-NVM writes and erases are blocked from touching internal Flash for the remainder of that boot including shutdown (`FEN-CASE-0001`). Instead, changes are saved asynchronously to atomic A/B CRC-32 files under `A:\FENESTRA\NVM\<TAG6>\` (and flushed synchronously on shutdown) so your settings persist across Fenestra-enabled reboots without ever risking a stock/cardless boot loop. Removing the card, switching `Enable` to `Next Off`, or pressing `Clear virtual NVM` returns cleanly to the untouched stock internal-Flash baseline. Whenever you want to permanently save ordinary stock camera settings into internal Flash, switch `Enable` to `Next Off`, reboot into clean stock mode (or disable all `.wlm` modules), make your changes, then switch `Enable` back to `Next On` and reboot.

Place `.wlm` modules (keep stems `<= 8` chars for FAT32 cards; FAT32 SFN-mangled `~` `.wlm` names are skipped during discovery) and `.nor` overlays in `A:\FENESTRA\` on your slot 0 memory card. Disabled modules use `.wlm.disabled` on exFAT (or `.off` on FAT32, mapped transparently across both ASCII SFNs and UTF-16LE LFNs strictly for direct children of `A:\FENESTRA\` without affecting ordinary `.off` files in `card.files`). On a shared multi-camera card, each camera loads matching target-pinned `.wlm` files and cross-camera `--portable` EL0 `.wlm` files while marking foreign-target `.wlm` packages as `Incompatible`. Both Module Manager and early-boot discovery isolate single-module problems — duplicate `<id>.wlm` / `<id>.wlm.disabled` conflicts (activating neither copy regardless of directory enumeration order), corrupt files, or incompatible packages — so unrelated valid modules remain usable. Global directory/read/close I/O or memory exhaustion errors still abort discovery.

## 7. Troubleshooting

| Failure | Action |
| --- | --- |
| Wrong original firmware length or identity | Supply an unencrypted stock `MAIN`/`EG` image (`88,157,349` B for `zr-c110`, `81,823,629` B for `z9-c532`, `88,830,367` B for `z63-c201`) or a `128 MiB` `P0` SPI NOR dump matching the exact target firmware version. |
| AnyZCam `SAPPLED.BIN` does not boot | Confirm the card uses an MBR partition table (`<= 2 TB`, FAT32/exFAT), is in Slot 1, and (on Z9/Z8/Z6III/ZR) is CFexpress 2.0 (PCIe 3.0) rather than CFexpress 4.0 or 4 TB. |
| LLVM tool not found | Put `clang`, `ld.lld`, `llvm-objcopy`, and `llvm-nm` from the same LLVM installation on `PATH`. |
| Output directory already exists | Choose a new subdirectory beneath `build/`. |
| SDK module shown as `Incompatible` | Rebuild with the camera's `--target` (or `--portable` if the module uses only portable EL0 SDK services). |
| `Enable` shows `Card error` (corrupt journal) | If all present `S_<TAG6>.0` / `S_<TAG6>.1` slots are corrupt (`FX_INTEGRITY`, whether one slot or both are present), select `Reset settings` in the Fenestra menu to recreate defaults (`Enable: Off`). If a card contains a colliding valid foreign record or you prefer offline recovery, back up and remove only `A:\FENESTRA\S_<TAG6>.0` and `S_<TAG6>.1` on a host computer (if the cause is a card I/O fault, `Reset settings` stays disabled to avoid erasing valid settings). |
| Unexpected native menu or camera behavior | Boot without `FENESTRA/` on the card (card-boot mode) or run AnyZCam **Revert** (`ZFlashKit` / `ZFlashCli revert`) to restore stock NOR flash, then report the model, digest, and reproduction steps. |

Local build directories can contain displaced original firmware instructions and workstation paths. Share only the error message, source revision, and SHA-256 digests rather than uploading `build/`.
