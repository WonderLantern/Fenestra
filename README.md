# Fenestra v1.0

> **Fenestra v1.0 (`1.0.0`):** Card-boot camera firmware extension runtime with keyless [AnyZCam](https://github.com/AnyZcam) `.zplugin` installation, `FNB3+FPI1` PIE DDR byte-identical Core (`<= 16 MiB`) & thin Ports (`FxCorePort v4`, `<= 24 KiB`, `<= 25` Core IAT imports, `"FXPORT-ABI-v4:"` semantic ABI decoupling), unified `SOLID + SNOR_USER + Live DDR` `FNOR` v1/v2 overlays, slot 0 (`A:`) exclusive multi-camera single-card support, UTF-16LE Safe Format card protection, latched `DataService` internal-NVM guard with Card-Backed Virtual NVM (`A/B` CRC-32), decoupled `USB Debug` (`op = 9/10/11/12`, `16 × 16 MiB` binary loader, `256 KiB` PTP, `128 KiB` `FXL3` Linux bridge, Windows/Linux/macOS), and frozen Core / thin-Port separation. Physical-device hardware qualification is ongoing.

**Bricking risk is still there, but we found ways to unbrick your brick😋.**

Fenestra is a camera firmware extension runtime that loads independent `.wlm` modules and `.nor` read-only overlays from a memory card. The Fenestra menu manages activation, modules, and debugging. WonderLantern hosts module pages and settings. Adding a module does not require rebuilding the core. A character-rain animation is included as `modules/demo/`.

This repository contains the core, module SDK, host debugging tools, keyless **[AnyZCam](https://github.com/AnyZcam)** `.zplugin` and card-bundle packaging tools, and development documentation. Build tools extract required original instructions locally from an unencrypted stock `MAIN`/`EG` image or `128 MiB` `P0` SPI NOR dump without secret keys.

## USB Debug

USB Debugging is designed to provide authorized entities with full access to the camera body.

## Supported targets

| Profile | Original firmware | Source support | AnyZCam deliverables |
| --- | --- | --- | --- |
| `zr-c110` | Nikon ZR C1.10 | Core, card-boot loader/thin Port, SDK, `.nor` overlays, Safe Format, `DataService` NVM guard, native menus, and decoupled PTP debugging | `zr-fenestra-c110-loader.zplugin` + shared `FENESTRA/BOOT.BIN` + `PORTS/P_606D61.BIN`, `zr-fenestra-c110.zplugin` |
| `zr-c200` | Nikon ZR C2.00 | Core, card-boot loader/thin Port, SDK, `.nor` overlays, Safe Format, `DataService` NVM guard, native menus, and decoupled PTP debugging | `zr-fenestra-c200-loader.zplugin` + shared `FENESTRA/BOOT.BIN` + `PORTS/P_3816AE.BIN`, `zr-fenestra-c200.zplugin` |
| `z9-c532` | Nikon Z9 C5.32 | Core, card-boot loader/thin Port, SDK, `.nor` overlays, Safe Format, `DataService` NVM guard, native menus, and decoupled PTP debugging | `z9-fenestra-c532-loader.zplugin` + shared `FENESTRA/BOOT.BIN` + `PORTS/P_6380DE.BIN`, `z9-fenestra-c532.zplugin` |
| `z9-c533` | Nikon Z9 C5.33 | Core, card-boot loader/thin Port, SDK, `.nor` overlays, Safe Format, `DataService` NVM guard, native menus, and decoupled PTP debugging | `z9-fenestra-c533-loader.zplugin` + shared `FENESTRA/BOOT.BIN` + `PORTS/P_21EE53.BIN`, `z9-fenestra-c533.zplugin` |
| `z63-c201` | Nikon Z6III C2.01 | Core, card-boot loader/thin Port, SDK, `.nor` overlays, Safe Format, `DataService` NVM guard, native menus, and decoupled PTP debugging | `z6iii-fenestra-c201-loader.zplugin` + shared `FENESTRA/BOOT.BIN` + `PORTS/P_D78E4D.BIN`, `z6iii-fenestra-c201.zplugin` |

Other firmware versions require their own validated profiles. Full physical-device hardware qualification is ongoing across camera subsystems. Fenestra `Enable` (boot-time module activation) defaults to `Off`; existing card settings remain effective, `Settings` (`Virtual` / `Volatile` / `Clearing` / `Cleared` / `Normal` in card-boot mode) reports live Card-Backed Virtual NVM status alongside `Clear virtual NVM`, and `USB Debug` can be toggled independently while modules are inactive or in `Safe mode`. See [AnyZCam installation and `.zplugin` deliverables](docs/anyzcam.md) for the Card-boot vs. Standalone Embedded feature comparison (`Safe format` and `DataService` NVM guard are Card-boot features).

## Getting started

Fenestra installs via **[AnyZCam](https://github.com/AnyZcam)** ([ZFlashKit](https://github.com/AnyZcam/ZFlashKit) GUI or [ZFlashCli](https://github.com/AnyZcam/ZFlashCli) CLI), which flashes verified SAPLUGIN `.zplugin` diffs directly to the application NOR partition (`PATCH_EG`) and maintains an automatic NAND rollback journal (`Revert`).

1. Install the matching `*-loader.zplugin` (`zr-fenestra-c110-loader.zplugin`, `zr-fenestra-c200-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, `z9-fenestra-c533-loader.zplugin`, or `z6iii-fenestra-c201-loader.zplugin`) onto the camera with **ZFlashKit** or **ZFlashCli** (or install the standalone embedded `*-fenestra-*.zplugin`).
2. Copy the `FENESTRA/` folder (single shared `BOOT.BIN`, per-firmware thin `PORTS/P_<TAG6>.BIN`, and any `.wlm` / `.nor` modules) to the root of your **slot 0 (`"A:"`, primary slot)** memory card (exFAT or FAT32). One shared memory card supports ZR C1.10/C2.00, Z9 C5.32/C5.33, and Z6III C2.01 simultaneously; Fenestra boots exclusively from slot 0 (`"A:"`) without scanning slot 1 (`"B:"`), while ordinary dual-card shooting and explicit `"B:"` I/O remain unaffected.

To build the complete AnyZCam deliverable bundle locally from unencrypted stock `MAIN`/`EG` images or `128 MiB` `P0` NOR dumps (for example from `ZFlashCli dump P0`) with **zero keys**:

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/eg2010_0201i0.bi \
  --output build/dist
```

Developing standalone `.wlm` modules requires neither original firmware nor keys (export the standalone C SDK with `python fenestra.py export-sdk --output build/sdk`). See [AnyZCam installation and `.zplugin` deliverables](docs/anyzcam.md) and [Getting started](docs/getting-started.md) for setup and commands.

## Porting quick start

A platform port targets an exact camera model and firmware build. Start with the [architecture and resource lifetimes](docs/architecture.md), then follow the [platform porting guide](docs/porting.md). Existing profiles are examples of the integration structure; their addresses and calling conventions must be established independently for a new target.

1. **Prepare the inputs and toolchain.** Follow [Getting started](docs/getting-started.md) to install Python, LLVM, and build dependencies. Obtain the target's unencrypted stock `MAIN`/`EG` image (or `128 MiB` `P0` SPI NOR dump via AnyZCam) and record its complete SHA-256 identity. Keep firmware dumps local.
2. **Define the target profile.** Run `python fenestra.py locate-profile --firmware inputs/new-main.bin` to bootstrap candidate offsets, then study [host/platform_profiles.py](host/platform_profiles.py) and the [SDK binding reference](docs/api-reference.md). Record the model, firmware identity, image layout, module identity, `port` constants, `zplugin` metadata, and native binding contracts. For every hook, establish the original instruction window, continuation, register/stack convention, and execution context.
3. **Implement platform adapters.** Use [src/platform/](src/platform/) and the shared native adapters as entry points. Connect memory/cache, tasks, card access, UI/input, display, NOR redirect, USB/PTP, and shutdown services through named bindings. Preserve owner and callback lifetimes. Report an unsupported capability as unavailable instead of returning success from a placeholder. See [Architecture](docs/architecture.md) and [API reference](docs/api-reference.md).
4. **Integrate the build and AnyZCam `.zplugin` deliverables.** Populate the centralized target descriptor (`build`, `ptp_identity`, `card_boot_hooks`, `card_capacity`, `capture_provider`, and `zplugin`) in [host/platform_profiles.py](host/platform_profiles.py) — shared host build, packaging, verification, and PTP scripts resolve targets dynamically from `PROFILES` without editing target `if/elif` chains — and verify with `validate_target_descriptors()`. Extract displaced instructions from the hash-verified input, validate relocation, branch destinations, and executable space, and replay-verify emitted `.zplugin` files with `zplugin-inspect`.
5. **Bring up the core in stages.** Establish an original-firmware baseline, then test inactive startup and normal shutdown before activation, module loading, menu/input, and USB debugging. Check native startup behavior as well as flash activity. Follow [Testing and compatibility](docs/validation.md) and [Debugging](docs/debugging.md). Emulator results and hardware results are separate; document which paths each actually exercises.
6. **Validate a module and document the port.** Build the hello example and demo for the new target using [Module development](docs/module-development.md). Check the target identity, capabilities, message exchange, UI, and retained resources against the [module format](docs/module-format.md). Document supported bindings, known limitations, build commands, and input identities. Run affected shared-core regressions on existing targets and follow [Contributing and releases](docs/publication.md) when preparing the source distribution.

For a module targeting an already supported profile, begin with [Module development](docs/module-development.md) and [API reference](docs/api-reference.md). Use capability queries and named services; pure EL0 SDK modules can also be built once with `--portable` to run across all supported bodies.

## Documentation

- [AnyZCam installation and `.zplugin` deliverables](docs/anyzcam.md)
- [Installation, builds, and troubleshooting](docs/getting-started.md)
- [Architecture and resource lifetimes](docs/architecture.md)
- [Intentional design decisions and non-goals](docs/design-decisions.md)
- [Card boot loader, Core, and Port ABI](docs/card-payload.md)
- [SDK, Core, and ABI compatibility policy](docs/compatibility.md)
- [Module development tutorial](docs/module-development.md)
- [`.wlm` file format](docs/module-format.md)
- [Generic module services, providers, streams, and audio](docs/module-services.md)
- [Native resident EL1 extensions (`v4`)](docs/native-extensions.md)
- [File, range, and `.nor` resource substitution](docs/file-substitution.md)
- [NOR Port integration and 8-route architecture](docs/nor-porting.md)
- [SDK and named binding reference](docs/api-reference.md)
- [Platform porting guide](docs/porting.md)
- [USB/PTP, RTOS/Linux, and remote debugging](docs/debugging.md)
- [Testing and compatibility](docs/validation.md)
- [Contributing and releases](docs/publication.md)

## License

[PolyForm Noncommercial 1.0.0](LICENSE), with a separate [commercial photography permission](EXCEPTIONS.md). Commercial photography, filmmaking, and paid shooting assignments are permitted. The permission does not authorize selling covered software or modules, or providing paid flashing services to third parties; derivative `.wlm` modules incorporating Fenestra code remain under PolyForm Noncommercial 1.0.0 and `EXCEPTIONS.md`. Separately licensed dependencies retain their own terms.
