# Getting started

## 1. Choose a workflow

- **Install a release on camera**: use **[AnyZCam](https://github.com/AnyZcam)** (**ZFlashKit** GUI or **ZFlashCli** CLI) to install the target's `.zplugin` file (`*-loader.zplugin` recommended, or standalone embedded `*.zplugin`) and copy `FENESTRA/` to your memory card. Neither Python, LLVM, nor keys are required to install prebuilt `.zplugin` deliverables. See [AnyZCam installation and `.zplugin` deliverables](anyzcam.md).
- **Build AnyZCam deliverables from source**: install Python 3.11+, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`), and `requirements.txt`, and supply the unencrypted stock `MAIN`/`EG` application image or a `128 MiB` `P0` SPI NOR dump (for example from `ZFlashCli dump P0`). **No firmware repacking and no secret keys are required.**
- **Develop `.wlm` modules**: install Python 3.11+ and LLVM. Original firmware images and keys are not required. Build target-pinned modules with `--target zr-c110` / `--target z9-c532`, or cross-camera portable EL0 modules with `--portable`.

## 2. Prepare a workspace

Create local input and build directories in the extracted source tree (both are gitignored):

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
  --output build/dist
```

`build/dist` must not already exist. The packager verifies each stock input's complete SHA-256, compiles and verifies the card-boot loaders, shared `B_<TAG6>.BIN` Core, per-camera `PORTS/P_<TAG6>.BIN` Ports, and standalone embedded cores, replay-verifies every `.zplugin` against the stock image, and writes:

- `build/dist/plugins/zr-fenestra-c110-loader.zplugin` and `z9-fenestra-c532-loader.zplugin` (recommended card-boot hooks)
- `build/dist/plugins/zr-fenestra-c110.zplugin` and `z9-fenestra-c532.zplugin` (standalone embedded builds; omit with `--no-embedded`)
- `build/dist/card/FENESTRA/` (`B_606D61.BIN`, `B_6380DE.BIN`, `PORTS/P_606D61.BIN`, `PORTS/P_6380DE.BIN`)
- `build/dist/manifest.json`

## 4. Build individual targets

Build only the lightweight card-boot loader `.zplugin` for a single target:

```sh
python fenestra.py card-loader --target zr-c110 --firmware inputs/zr-c110-main.bin --output build/zr-loader
python fenestra.py card-loader --target z9-c532 --firmware inputs/z9-c532-main.bin --output build/z9-loader
```

Build the shared card Core once and per-camera card Ports separately (`zr-c110` also accepts `--no-native-capture`, `--sensor-trace`, and `--event-trace`; `fenestra.py dist` enables capture, sensor trace, and event trace on `zr-c110` automatically):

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

The Fenestra menu provides `Activate`, `Auto activate`, module management (`Modules`), and `USB Debug`. WonderLantern hosts module pages. `Auto activate` defaults to `Off`; existing strict-`8.3` per-firmware card settings (`S_<TAG6>.0/1`) remain effective across updates on both `"A:"` and `"B:"` card slots.

If an abnormal shutdown leaves `FENESTRA\B_<TAG6>.FLG` on the card, Fenestra suppresses automatic activation on the next boot only; manual `Activate` remains available, and enabling `Auto activate` automatically clears the abnormal-boot flag. Reboot the camera to unload active hooks or return to a clean stock state.

Place `.wlm` modules (keep stems `<= 8` chars for FAT32 cards; FAT32 SFN-mangled `~` `.wlm` names are skipped during discovery) and `.nor` overlays in `FENESTRA/` on the card. Disabled modules use `.wlm.disabled` on exFAT (or `.off` on FAT32, translated transparently across both ASCII SFNs and UTF-16LE LFNs by the Port card shim, which scopes `"A:"` → `"B:"` drive rewriting strictly to `A:\FENESTRA` without affecting `DCIM`). On a shared multi-camera card, each camera loads matching target-pinned `.wlm` files and cross-camera `--portable` EL0 `.wlm` files while marking foreign-target `.wlm` packages as `Incompatible`.

## 7. Troubleshooting

| Failure | Action |
| --- | --- |
| Wrong original firmware length or identity | Supply an unencrypted stock `MAIN`/`EG` image (`88,157,349` B for `zr-c110`, `81,823,629` B for `z9-c532`) or a `128 MiB` `P0` SPI NOR dump matching the exact target firmware version. |
| AnyZCam `SAPPLED.BIN` does not boot | Confirm the card uses an MBR partition table (`<= 2 TB`, FAT32/exFAT), is in Slot 1, and (on Z9/Z8/Z6III/ZR) is CFexpress 2.0 (PCIe 3.0) rather than CFexpress 4.0 or 4 TB. |
| LLVM tool not found | Put `clang`, `ld.lld`, `llvm-objcopy`, and `llvm-nm` from the same LLVM installation on `PATH`. |
| Output directory already exists | Choose a new subdirectory beneath `build/`. |
| SDK module shown as `Incompatible` | Rebuild with the camera's `--target` (or `--portable` if the module uses only portable EL0 SDK services). |
| Unexpected native menu or camera behavior | Boot without `FENESTRA/` on the card (card-boot mode) or run AnyZCam **Revert** (`ZFlashKit` / `ZFlashCli revert`) to restore stock NOR flash, then report the model, digest, and reproduction steps. |

Local build directories can contain displaced original firmware instructions and workstation paths. Share only the error message, source revision, and SHA-256 digests rather than uploading `build/`.
