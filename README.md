# Fenestra v1.0

> **Fenestra v1.0 (`1.0.0`):** Card-boot camera firmware extension runtime with keyless [AnyZCam](https://github.com/AnyZcam) `.zplugin` installation, `FNB3+FPI1` PIE DDR byte-identical universal Core (`BOOT.BIN`, `467,304 B`, `869` dynamic exports, `<= 16 MiB` DDR ceiling) & thin pure-data camera Ports (`FxCorePort v4`, `<= 24 KiB`, `<= 25` Core IAT imports, `0` Core C functions, `"FXPORT-ABI-v4:"` semantic ABI decoupling), declarative 4-tier module lifecycle (`DORMANT` / `ONESHOT` / `ON_DEMAND` / `RESIDENT`) with tiered early-vs-deferred boot barrier (zero-early instant release), single-pass `INDEX.FXC` v2 catalog caching (`152 B` entries, GPR HW CRC-32), and reusable EL0 worker pooling, unified `SOLID + SNOR_USER + Live DDR` `FNOR` v1/v2 overlays, slot 0 (`"A:"`) exclusive multi-camera single-card support, UTF-16LE Safe Format card protection, latched `DataService` internal-NVM guard with Card-Backed Virtual NVM (`A/B` CRC-32), 7-row `About` menu, and decoupled 9/9 `USB Debug` (`op = 9/10/11/12`, `FXP1` `200 B` boot-perf telemetry, `16 × 16 MiB` binary loader, `256 KiB` PTP, `128 KiB` `FXL3` Linux bridge, Windows/Linux/macOS). **Qualification status: `physical_qualified: false`** — offline static, sanitizer, multi-ROM disassembly, Unicorn, and 4-core QEMU verification do not replace physical camera hardware testing.

> **Attribution & Noncommercial Notice:** Fenestra is authored by **R3tr0ooo and the Fenestra contributors** (`Copyright (c) 2026 R3tr0ooo and the Fenestra contributors`) under **[PolyForm Noncommercial 1.0.0](LICENSE)** with the **[Commercial Photography Permission](EXCEPTIONS.md)**. You **must** retain all copyright, author attribution, `Required Notice:`, `LICENSE`, `NOTICE`, `EXCEPTIONS.md`, and in-camera `About` attribution notices. **Removing or obscuring attribution, selling/reselling/renting/paywalling Fenestra or derivative builds/modules, or providing paid flashing, installation, activation, or update services to third parties is strictly prohibited.** See [Attribution, Prohibited Uses, and License](#attribution-prohibited-uses-and-license) below.

**Bricking risk is still there, but we found ways to unbrick your brick😋.**

Fenestra is a camera firmware extension runtime that loads independent `.wlm` modules and `.nor` read-only overlays from a memory card. The Fenestra menu manages activation, Virtual NVM status, modules, `Safe format`, `USB Debug`, and `About`. WonderLantern hosts module pages and settings. Adding or updating a module does not require rebuilding Core or Ports. A character-rain animation is included as `modules/demo/`.

This repository contains the universal Core, thin per-target Ports, standalone C/C++17 module SDK (`64` public headers + `10` standalone libraries), host debugging tools, keyless **[AnyZCam](https://github.com/AnyZcam)** `.zplugin` and card-bundle packaging tools, multi-scale verification suites, and documentation. Build tools extract required original instructions locally from an unencrypted stock `MAIN`/`EG` image or `128 MiB` `P0` SPI NOR dump without secret keys.

## USB Debug

USB Debugging is designed to provide authorized entities with full access to the camera body. `USB Debug` is decoupled from module activation with full 9/9 `FX_PTP_*` capability parity (`FX_PTP_CAPABILITIES = 511`) across all five supported EXPEED 7 targets, and can be enabled independently even when `Enable` is `Off` or the camera is in `Safe mode`.

## Supported targets

| Profile | Camera / Firmware | Stock `MAIN`/`EG` bytes | `<TAG6>` | Thin Port (`P_<TAG6>.BIN`) | AnyZCam deliverables |
| --- | --- | ---: | --- | --- | --- |
| `zr-c110` | Nikon ZR C 1.10 | `88,157,349` | `606D61` | `21,328 B` (`22` imports, `52` routes) | `zr-fenestra-c110-loader.zplugin` + `BOOT.BIN` + `PORTS/P_606D61.BIN`, `zr-fenestra-c110.zplugin` |
| `zr-c200` | Nikon ZR C 2.00 | `89,067,221` | `3816AE` | `21,328 B` (`22` imports, `52` routes) | `zr-fenestra-c200-loader.zplugin` + `BOOT.BIN` + `PORTS/P_3816AE.BIN`, `zr-fenestra-c200.zplugin` |
| `z9-c532` | Nikon Z9 C 5.32 | `81,823,629` | `6380DE` | `21,308 B` (`22` imports, `52` routes) | `z9-fenestra-c532-loader.zplugin` + `BOOT.BIN` + `PORTS/P_6380DE.BIN`, `z9-fenestra-c532.zplugin` |
| `z9-c533` | Nikon Z9 C 5.33 | `81,823,629` | `21EE53` | `21,308 B` (`22` imports, `52` routes) | `z9-fenestra-c533-loader.zplugin` + `BOOT.BIN` + `PORTS/P_21EE53.BIN`, `z9-fenestra-c533.zplugin` |
| `z63-c201` | Nikon Z6III C 2.01 | `88,830,367` | `D78E4D` | `21,328 B` (`22` imports, `52` routes) | `z6iii-fenestra-c201-loader.zplugin` + `BOOT.BIN` + `PORTS/P_D78E4D.BIN`, `z6iii-fenestra-c201.zplugin` |

Other firmware versions require their own validated declarative profile under `targets/<target>.json`. Fenestra `Enable` (boot-time module activation) defaults to `Off`; existing card settings remain effective, `Settings` (`Virtual` / `Volatile` / `Clearing` / `Cleared` / `Normal` in card-boot mode) reports live Card-Backed Virtual NVM status alongside `Clear virtual NVM`, `About` (`0x7ffc -> 0x7002`) displays the 7-row version/port/license/credits view, and `USB Debug` can be toggled independently while modules are inactive or in `Safe mode`. See [AnyZCam installation and `.zplugin` deliverables](docs/anyzcam.md) for the Card-boot vs. Standalone Embedded feature comparison (`Safe format` and `DataService` NVM guard are Card-boot features).

## Getting started

Fenestra installs via **[AnyZCam](https://github.com/AnyZcam)** ([ZFlashKit](https://github.com/AnyZcam/ZFlashKit) GUI or [ZFlashCli](https://github.com/AnyZcam/ZFlashCli) CLI), which flashes verified SAPLUGIN `.zplugin` diffs directly to the application NOR partition (`PATCH_EG`) and maintains an automatic NAND rollback journal (`Revert`).

1. Install the matching `*-loader.zplugin` (`zr-fenestra-c110-loader.zplugin`, `zr-fenestra-c200-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, `z9-fenestra-c533-loader.zplugin`, or `z6iii-fenestra-c201-loader.zplugin`) onto the camera with **ZFlashKit** or **ZFlashCli** (or install the standalone embedded `*-fenestra-*.zplugin`).
2. Copy the `FENESTRA/` folder (single shared `BOOT.BIN`, per-firmware thin `PORTS/P_<TAG6>.BIN`, and any `.wlm` / `.nor` modules) to the root of your **slot 0 (`"A:"`, primary slot)** memory card (exFAT or FAT32). One shared memory card supports ZR C 1.10/C 2.00, Z9 C 5.32/C 5.33, and Z6III C 2.01 simultaneously; Fenestra boots exclusively from slot 0 (`"A:"`) without scanning slot 1 (`"B:"`), while ordinary dual-card shooting and explicit `"B:"` I/O remain unaffected.

To build the complete AnyZCam deliverable bundle locally from unencrypted stock `MAIN`/`EG` images or `128 MiB` `P0` NOR dumps (for example from `ZFlashCli dump P0`) with **zero keys**:

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/z63-c201-main.bin \
  --output build/dist
```

Developing standalone `.wlm` modules requires neither original firmware nor keys: export the standalone C/C++17 SDK (`64` headers + `10` standalone libraries + `build_module.py`) with `python fenestra.py export-sdk --output build/sdk`, or build directly in-tree with `python fenestra.py module ...` (which dispatches directly to `host/build_sdk_module.py`, including `--portable`, `--native`, `--lifecycle-tier {resident,oneshot,on-demand,dormant}`, and `--trigger-mask`).

### CLI subcommands (`python fenestra.py <command>`)

`fenestra.py` provides **17** subcommands: `build`, `card-loader`, `card-payload`, `card-core`, `card-port`, `export-sdk`, `dist`, `module` (forwards to `host/build_sdk_module.py`), `zplugin`, `zplugin-inspect`, `range-substitution`, `nor-diff`, `nor-inspect`, `nor-module`, `locate-profile`, `manifest`, and `verify`. See [Getting started](docs/getting-started.md), [Module development](docs/module-development.md), and [AnyZCam deliverables](docs/anyzcam.md) for complete usage and all flags.

## Porting quick start

A platform port targets an exact camera model and firmware build. Start with [Architecture and resource lifetimes](docs/architecture.md) and [Engineering lessons and permanent invariants](docs/engineering-lessons.md), then follow the [Platform porting guide](docs/porting.md). Existing profiles illustrate the integration structure; addresses and calling conventions must be established independently for each new target.

1. **Prepare the inputs and toolchain.** Follow [Getting started](docs/getting-started.md) to install Python 3.11+, LLVM (`clang` / `ld.lld` / `llvm-objcopy`), and host dependencies. Obtain the target's unencrypted stock `MAIN`/`EG` image (or `128 MiB` `P0` SPI NOR dump via AnyZCam) and record its SHA-256 identity. Keep firmware dumps local.
2. **Author a declarative target profile (`targets/<target>.json`).** Run `python fenestra.py locate-profile --firmware inputs/new-main.bin` to bootstrap candidate offsets, then create `targets/<target>.json` following the schema loaded by [host/profile_registry.py](host/profile_registry.py) (`host/platform_profiles.py` is a thin compatibility façade). Record the model, firmware identity, image layout, module identity, `port` constants, `about` metadata, `zplugin` metadata, Safe Format / `DataService` NVM Guard / NOR specs, and native binding contracts. Validate all descriptors with `tests/test_profile_registry.py` and `host/verify_target_rom_contracts.py`.
3. **Implement a compliant `FxCorePort v4` thin Port.** Place only pure-data profile tables (`display_profile.c`, `hal_profile.c`, `ui_dispatch_profile.c`, `rtos.c`) and minimal AArch64 displaced hook trampolines (`startup_trampoline.S`, `ptp_trampoline.S`, `rtos_printf.S`) under `src/platform/<target>/`. All shared runtime logic stays in `BOOT.BIN` (`PORT_COMMON_SOURCES == ()`); verify the binary ELF ratchets (`<= 24 KiB`, `<= 25` Core IAT imports, `0` Core C functions) with `host/verify_architecture_boundaries.py --ratchet-check --core-elf ... --port-pair ...`. Report unsupported capabilities as unavailable rather than returning placeholder success, and never add camera-specific capture or trace hooks to Core or Ports.
4. **Build and replay-verify deliverables.** Build the Frozen Card Loader (`<= 8,192 B`, `data_bss = 0`, `simd_fp = 0`), shared `BOOT.BIN`, thin `P_<TAG6>.BIN`, and AnyZCam `.zplugin` bundle via `fenestra.py dist`, verify loader ceilings with `host/verify_frozen_loader.py`, and replay-verify emitted `.zplugin` files with `fenestra.py zplugin-inspect`.
5. **Bring up and validate in stages.** Verify static/ROM contracts, sanitizer/concurrency suites, Unicorn binary lifecycle/chaos, and QEMU full-system tests before hardware bring-up; separate offline verification from physical-device results (`physical_qualified: false` until verified on target hardware). Follow [Testing and compatibility](docs/validation.md) and [Debugging](docs/debugging.md).
6. **Validate modules and prepare clean-room distribution.** Build `examples/hello/` and `modules/demo/` for the new target, verify `verify_source.py --distribution`, and follow [Contributing and releases](docs/publication.md).

For a module targeting an already supported profile, begin with [Module development](docs/module-development.md) and [API reference](docs/api-reference.md). Pure EL0 SDK modules can be built once with `--portable` to run across all five supported camera firmwares.

## Documentation

- [AnyZCam installation and `.zplugin` deliverables](docs/anyzcam.md)
- [Installation, builds, and troubleshooting](docs/getting-started.md)
- [Architecture and resource lifetimes](docs/architecture.md)
- [Engineering lessons and permanent invariants](docs/engineering-lessons.md)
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

## Attribution, Prohibited Uses, and License

Fenestra is created and maintained by **R3tr0ooo and the Fenestra contributors** and is licensed under **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`PolyForm-Noncommercial-1.0.0`), together with the separate **[Commercial Photography Permission](EXCEPTIONS.md)** and **[NOTICE](NOTICE)**.

### Mandatory Attribution (Must Be Retained)

Any copy, redistribution, repackaged memory-card bundle, modified build, or derivative work based on Fenestra **must** preserve all original authorship, copyright, and license notices intact:

- Keep the unmodified [LICENSE](LICENSE) (or, where permitted by PolyForm without `EXCEPTIONS.md`, the verbatim PolyForm license URL), [EXCEPTIONS.md](EXCEPTIONS.md) (mandatory whenever redistributing with the commercial photography permission), and [NOTICE](NOTICE) files with every copy or distribution.
- Retain the mandatory `Required Notice:` line required by the PolyForm `Notices` clause:
  > `Required Notice: Fenestra (Copyright (c) 2026 R3tr0ooo and the Fenestra contributors). Not affiliated with or endorsed by Nikon or RED.`
- Preserve source-file attribution/copyright notices and the in-camera `About` (`0x7002`) contributors, copyright, license, and credits attribution.

### Strictly Prohibited Uses

The following activities are **not authorized** under [LICENSE](LICENSE) or [EXCEPTIONS.md](EXCEPTIONS.md):

- **Removing, stripping, replacing, or hiding attribution:** You may not delete, obscure, or tamper with contributor credits (`R3tr0ooo` and Fenestra contributors), copyright headers, `Required Notice:`, `NOTICE`, `LICENSE`, `EXCEPTIONS.md`, or the in-camera `About` attribution.
- **Commercial resale or distribution of the software:** You may not sell, resell, rent, lease, charge for access to, paywall, bundle for sale (including pre-loaded memory cards or paid download packs), or commercially distribute Fenestra, modified builds, or derivative `.wlm` modules incorporating Fenestra code.
- **Paid flashing, installation, or servicing:** You may not charge third parties for installing, flashing, activating, unlocking, configuring, or updating Fenestra on cameras.
- **Incompatible relicensing:** Derivative `.wlm` modules, patches, and adaptations that incorporate Fenestra project code remain governed by [PolyForm Noncommercial 1.0.0](LICENSE) and [EXCEPTIONS.md](EXCEPTIONS.md) with respect to that project code and may not be relicensed under commercial or incompatible terms.

Under the `Violations` clause of [PolyForm Noncommercial 1.0.0](LICENSE), violating these terms ends your licenses unless you stop all violations and take practical steps to correct past violations within 32 days of first written notice.

### Permitted Uses

- **Noncommercial use:** Personal, hobby, research, educational, and other noncommercial use, modification, and redistribution are permitted under [PolyForm Noncommercial 1.0.0](LICENSE) when all required notices are kept intact.
- **Commercial photography and filmmaking (`EXCEPTIONS.md`):** Installing, running, internally reproducing, and modifying Fenestra to operate cameras you own or operate and produce photographs, video, or audio (including paid assignments, employment, commercial filmmaking, and internal business production) is explicitly permitted. Output photographs, video, and audio created with the camera are not covered by Fenestra's license and require no Fenestra attribution.
- **Independent third-party modules & dependencies:** Independently authored `.wlm` modules that do **not** incorporate Fenestra project code remain under their authors' own rights. Separately licensed dependencies retain their own terms. No rights to Nikon or RED firmware, trademarks, or third-party materials are granted.
