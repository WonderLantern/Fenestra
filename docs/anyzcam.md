# AnyZCam installation and `.zplugin` deliverables

Fenestra installs through **[AnyZCam](https://github.com/AnyZcam)** ([anyz.cam](https://anyz.cam)) — **ZFlashKit** (desktop GUI) or **ZFlashCli** (command-line utility) paired with **ZFlashCore** (`SAPPLED.BIN`).

Every Fenestra build and installation deliverable is produced directly from an unencrypted stock `MAIN`/`EG` image (or a `128 MiB` `P0` SPI NOR dump) as a keyless SAPLUGIN `.zplugin` diff — no firmware update containers or secret keys are involved. Offline verification and replay checks do not replace physical camera testing (`physical_qualified: false`).

## 1. Deliverable modes & exact 5-target lookup

Running `python fenestra.py dist` produces two AnyZCam installation modes under `<output>/`:

### A. Card-boot mode (recommended)

- **NOR plugin** (`plugins/<model>-fenestra-<ver>-loader.zplugin`):
  - `zr-fenestra-c110-loader.zplugin` (`Nikon ZR`, `C 1.10`)
  - `zr-fenestra-c200-loader.zplugin` (`Nikon ZR`, `C 2.00`)
  - `z9-fenestra-c532-loader.zplugin` (`Nikon Z9`, `C 5.32`)
  - `z9-fenestra-c533-loader.zplugin` (`Nikon Z9`, `C 5.33`)
  - `z6iii-fenestra-c201-loader.zplugin` (`Nikon Z6III`, `C 2.01`)
- **Card runtime directory** (`card/FENESTRA/`):
  - `FENESTRA/BOOT.BIN` — single shared byte-identical `FNB3+FPI1` PIE DDR universal Core (`467,280 B`, `866` dynamic exports, `0` dead exports, `<= 16 MiB` DDR ceiling, `FxCorePort v4` `core_abi_sha256 = 29107a6f00b285b5c412e02740a1e482e1f20909751a599a98a1414c836d1bba`)
  - `FENESTRA/PORTS/P_<TAG6>.BIN` — thin pure-data per-firmware PIE DDR Ports (`21,308–21,328 B`, `<= 24 KiB` ceiling, `22` Core IAT imports `<= 25`, `52` routes, `1,248 B` veneer island, `0` Core C functions)
  - `FENESTRA/INDEX.FXC` — auto-generated validated module catalog cache (`"FXIC"` v2, `64 B` header + `152 B` entries, IEEE CRC-32 + `target_sha256` + 64-bit directory fingerprint + `boot_flags`)
  - Optional `.wlm` modules (target-pinned or `--portable` EL0 modules; keep stems `<= 8` chars for FAT32; supports `--lifecycle-tier {resident,oneshot,on-demand,dormant}`) and `.nor` overlays

#### 5-Target Identity, Binary Size, and Headroom Summary

| Target | Stock `MAIN`/`EG` | `<TAG6>` | `record_identity` | `module_identity` | Frozen Loader (`<= 8,192 B`) | Thin Port (`P_<TAG6>.BIN`) |
| --- | ---: | --- | --- | --- | --- | --- |
| `zr-c110` | `88,157,349 B` | `606D61` | `0x6e` | `43bf4f5f...84e546` *(legacy C1.10 pin)* | `8,136 B` (`+56 B`, `data_bss=0`, `simd_fp=0`) | `21,328 B` (`22` imports, `52` routes) |
| `zr-c200` | `89,067,221 B` | `3816AE` | `0xc8` | `= application_sha256` | `8,136 B` (`+56 B`, `data_bss=0`, `simd_fp=0`) | `21,328 B` (`22` imports, `52` routes) |
| `z9-c532` | `81,823,629 B` | `6380DE` | `0x90532` | `= application_sha256` | `8,144 B` (`+48 B`, `data_bss=0`, `simd_fp=0`) | `21,308 B` (`22` imports, `52` routes) |
| `z9-c533` | `81,823,629 B` | `21EE53` | `0x90533` | `= application_sha256` | `8,144 B` (`+48 B`, `data_bss=0`, `simd_fp=0`) | `21,308 B` (`22` imports, `52` routes) |
| `z63-c201` | `88,830,367 B` | `D78E4D` | `0x99db9` | `= application_sha256` | `8,136 B` (`+56 B`, `data_bss=0`, `simd_fp=0`) | `21,328 B` (`22` imports, `52` routes) |

Why card-boot mode is recommended:

1. **Minimal NOR footprint**: touches only **2 × 128 KiB SPI NOR erase units** inside `MAIN` (`0x401fd000..0x401ff000` Frozen Card Loader `loader_abi = 3`, `0x401ff000..0x40200000` control page, plus one 4-byte branch at `system_dispatch`), with **zero modifications** to Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`).
2. **Card-only upgrades & Core/Port decoupling**: updating Fenestra Core (including 4-tier lifecycle, `INDEX.FXC`, reusable worker pooling, and bugfixes in `BOOT.BIN`), camera Ports, `.wlm` modules, or `.nor` overlays requires only copying files to `A:\FENESTRA\` — **zero NOR re-flashing** and **zero Port rebuilds** whenever `FxCorePort v4` `core_abi_sha256` and required exports are preserved. See [Engineering lessons and permanent invariants](engineering-lessons.md).
3. **Single-card multi-camera coexistence (exFAT & FAT32, slot 0 `"A:"` exclusive)**: one shared `BOOT.BIN` paired with strict `8.3` per-firmware `<TAG6>` Port, flag, journal, and Virtual NVM paths lets one card move seamlessly across ZR C 1.10/C 2.00, Z9 C 5.32/C 5.33, and Z6III C 2.01 without duplicate Core files or collisions. Slot 1 (`"B:"`) is never scanned for Fenestra boot payloads while ordinary dual-card shooting and explicit `"B:"` I/O remain enabled.
4. **In-camera Safe Format protection (media-cleanup mode)**: on slot 0 (`"A:"`), when `Safe format` is `On` (default) and `A:\FENESTRA\` exists (probe errors fail closed), in-camera format (`PrFILE2` `cmd 0x18` and `cmd 0x1e`) wipes only allowed media folders (`A:\DCIM`, `A:\CLIPDATA` on ZR, `A:\MISC`) and recreates empty `A:\DCIM`, preserving `A:\FENESTRA\` and `A:\SAPPLED.BIN`. Switch `Safe format` to `Off` for true stock formatting.
5. **Latched `DataService` NVM guard + Card-Backed Virtual NVM**: loading any enabled compatible `.wlm` monotonically latches internal-NVM protection through shutdown so volatile module settings never poison internal camera Flash, persisting changes instead to atomic A/B CRC-32 files under `A:\FENESTRA\NVM\<TAG6>\` (surfaced via `Settings` and `Clear virtual NVM`). Switch `Enable` to `Next Off` and reboot whenever you want to persist stock settings into internal Flash.
6. **Fail-safe stock fallback**: booting without a card in slot 0 (or without valid `BOOT.BIN` and matching `P_<TAG6>.BIN`) bypasses the loader barrier cleanly and runs unmodified stock firmware.

### B. Standalone embedded mode

- **NOR plugin** (`plugins/<model>-fenestra-<ver>.zplugin`): `zr-fenestra-c110.zplugin`, `zr-fenestra-c200.zplugin`, `z9-fenestra-c532.zplugin`, `z9-fenestra-c533.zplugin`, `z6iii-fenestra-c201.zplugin`.
- Embeds the compiled Fenestra core directly into the stock `MAIN` RX reservation (`0x401a0000`) and patches declared native hook sites. `.wlm` modules, `.nor` overlays, and startup journals still reside in `A:\FENESTRA\`.

### C. Delivery mode comparison (`manifest.json` capabilities)

| Feature | Card-boot (`*-loader.zplugin` + `FENESTRA/`) | Standalone Embedded (`*.zplugin`) |
| --- | --- | --- |
| NOR erase units touched (`128 KiB`) | **2** | 14 (all 5 targets) |
| Card-only Core/Port upgrades | **Yes** | No (re-flash `.zplugin`) |
| In-camera `Safe format` protection (`safe_format_protection`) | **Yes** (default `On`) | **No** (`false` in `manifest.json`) |
| Latched `DataService` NVM guard + Virtual NVM (`nvm_persistence_guard`) | **Yes** (`Settings: Virtual / Volatile / Normal` + `Clear virtual NVM`) | **No** (`false` in `manifest.json`) |
| Unified `SOLID + SNOR_USER` `.nor` redirect | **Yes** | Read-only `camera.nor` only |
| Decoupled 9/9 `USB Debug`, 7-row `About`, & boot-time `Enable` | **Yes** | **Yes** |

Use **Card-boot mode** whenever running modules that modify camera settings or when you want Safe Format and card-only Core upgrades.

## 2. Memory card requirements for AnyZCam service boot

To boot AnyZCam `ZFlashCore` (`SAPPLED.BIN`) on Nikon EXPEED 7 bodies:

- **Partition scheme**: **MBR**, `<= 2 TB`, 512–2048 B logical sector size, formatted as **FAT32** or **exFAT**. Convert GPT to MBR non-destructively via **ZFlashKit** (`Prepare Card`) or [`cardtool add-mbr`](https://github.com/AnyZcam/cardtool).
- **CFexpress generation**: use a **CFexpress 2.0 (PCIe 3.0)** Type B card (`<= 2 TB`); early service boot ROM does not enumerate CFexpress 4.0 (PCIe 4.0) or 4 TB cards.
- **Card slot**: insert the prepared card into **Slot 1** (primary CFexpress Type B slot).

Once the loader `.zplugin` is installed, daily Fenestra card-boot operation reads exclusively from physical slot 0 (`"A:"`, `A:\FENESTRA\...`) on any exFAT or FAT32 card supported by stock firmware.

## 3. Installing and reverting with AnyZCam

### Using ZFlashKit (GUI)

1. Download **ZFlashKit** from [github.com/AnyZcam/ZFlashKit](https://github.com/AnyZcam/ZFlashKit) or [anyz.cam](https://anyz.cam).
2. Use a fully charged battery. Click **Prepare Card** in ZFlashKit to write `SAPPLED.BIN`.
3. Insert the card into the camera, connect via USB, and enter AnyZCam service mode (`USB VID:PID 1209:0001`).
4. Select **Install Plugin** and choose the matching `*-loader.zplugin` (or standalone embedded `.zplugin`).
5. Power off, copy `card/FENESTRA/*` to `FENESTRA/` on your slot 0 memory card, and power on normally.

### Using ZFlashCli (CLI)

```sh
ZFlashCli info
ZFlashCli install dist/plugins/zr-fenestra-c200-loader.zplugin
```

### One-click atomic Revert

Before programming any SPI NOR sector, `ZFlashCore` verifies every preimage CRC-32 against live flash and records an exact inverse archive of all touched `128 KiB` NOR units in the 24 MiB NAND journal (`SAPHIST2`). Restore 100% stock firmware bytes anytime via **ZFlashKit -> Revert** or `ZFlashCli revert`.

## 4. Building and verifying `.zplugin` deliverables locally

All build commands, `locate-profile`, and `zplugin-inspect --target <target> --original <path>` accept three unencrypted stock application inputs:

1. Raw `MAIN`/`EG` image (`88,157,349 B` `zr-c110`, `89,067,221 B` `zr-c200`, `81,823,629 B` `z9-c532` / `z9-c533`, `88,830,367 B` `z63-c201`)
2. Full `128 MiB` (`134,217,728 B`) `P0` SPI NOR dump (automatically slices `PATCH_EG` at `0x00160000`)
3. `EG + 2-byte` big-endian CCITT CRC-16 member

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/z63-c201-main.bin \
  --output build/dist

python fenestra.py zplugin-inspect build/dist/plugins/zr-fenestra-c200-loader.zplugin \
  --target zr-c200 \
  --original inputs/zr-c200-main.bin
```

Pass `--no-embedded` to emit only the lightweight `*-loader.zplugin` files plus the shared `card/FENESTRA/` directory.

### Pack custom SAPLUGIN v6 or v7 multi-region bundles

`host/zplugin.py` implements the AnyZCam [SAPLUGIN v6 / v7 specification](https://github.com/AnyZcam/zplugin-examples/blob/main/docs/SAPLUGIN-SCHEMA.md) (v6: 256 B `ZPLUGIN\0` header + `count × 32 B` CRC-32 diff records over `128 KiB` units + body SHA-256, rejecting empty 0-record plugins by default; v7: 128 B bundle envelope combining `1..64` v6 members):

```sh
python fenestra.py zplugin --target zr-c200 --original inputs/zr-c200-main.bin --patched build/custom-main.bin --output build/zr-custom-c200.zplugin
python fenestra.py zplugin --bundle build/zr-eg-c200.zplugin build/zr-nisi-c200.zplugin --output build/zr-bundle-c200.zplugin
```
