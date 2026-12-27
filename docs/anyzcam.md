# AnyZCam installation and `.zplugin` deliverables

Fenestra installs through **[AnyZCam](https://github.com/AnyZcam)** ([anyz.cam](https://anyz.cam)) — **ZFlashKit** (desktop GUI) or **ZFlashCli** (command-line utility) paired with **ZFlashCore** (`SAPPLED.BIN`).

Every Fenestra build and installation deliverable is produced directly from an unencrypted stock `MAIN`/`EG` image (or a `128 MiB` `P0` SPI NOR dump) as a keyless SAPLUGIN `.zplugin` diff—no firmware update containers or secret keys are involved.

## 1. Deliverable modes

Running `python fenestra.py dist` produces two AnyZCam installation modes under `<output>/`:

### A. Card-boot mode (recommended)

- **NOR plugin** (`plugins/<model>-fenestra-<ver>-loader.zplugin`):
  - `zr-fenestra-c110-loader.zplugin` (`Nikon ZR`, `C 1.10`)
  - `zr-fenestra-c200-loader.zplugin` (`Nikon ZR`, `C 2.00`)
  - `z9-fenestra-c532-loader.zplugin` (`Nikon Z9`, `C 5.32`)
  - `z9-fenestra-c533-loader.zplugin` (`Nikon Z9`, `C 5.33`)
  - `z6iii-fenestra-c201-loader.zplugin` (`Nikon Z6III`, `C 2.01`)
- **Card runtime directory** (`card/FENESTRA/`):
  - `FENESTRA/BOOT.BIN` — single shared byte-identical `FNB3+FPI1` PIE DDR Core payload (`<= 16 MiB`, extensible 24–256 B header + IEEE CRC-32) used by all five targets
  - `FENESTRA/PORTS/P_606D61.BIN` (`zr-c110`, thin Port `<= 24 KiB`)
  - `FENESTRA/PORTS/P_3816AE.BIN` (`zr-c200`, thin Port `<= 24 KiB`)
  - `FENESTRA/PORTS/P_6380DE.BIN` (`z9-c532`, thin Port `<= 24 KiB`)
  - `FENESTRA/PORTS/P_21EE53.BIN` (`z9-c533`, thin Port `<= 24 KiB`)
  - `FENESTRA/PORTS/P_D78E4D.BIN` (`z63-c201`, thin Port `<= 24 KiB`)
  - Optional `.wlm` modules (target-pinned or `--portable` EL0 modules; keep stems `<= 8` chars for FAT32) and `.nor` overlays

Why card-boot mode is recommended:

1. **Minimal NOR footprint**: touches only **2 × 128 KiB SPI NOR erase units** inside `MAIN` (`0x401fd000..0x401ff000` `<= 8 KiB` `loader_abi = 3` reservation — currently `8,056` bytes synthetic / `8,104`–`8,112` bytes across all 5 stock EXPEED 7 ROMs with `80`–`88` bytes headroom and `0` SIMD/FP instructions across ZR, Z9, and Z6III, followed by the `0x401ff000..0x40200000` control page — plus one 4-byte branch at `system_dispatch`), with **zero modifications** to Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`).
2. **Card-only upgrades & Core/Port decoupling**: updating Fenestra Core, camera Ports, `.wlm` modules, or `.nor` overlays only requires copying files to `FENESTRA/` on the slot 0 (`"A:"`) memory card—no re-flashing required. Under `FxCorePort` v4 (`"FXPORT-ABI-v4:"`) semantic ABI decoupling and pure-data thin Ports (`<= 24 KiB`, `<= 25` Core IAT imports), Core bugfixes and additive exports in `BOOT.BIN` require **zero Port rebuilds** as long as `core_abi` and required exports match.
3. **Single-card multi-camera coexistence (exFAT & FAT32, slot 0 `"A:"` exclusive)**: one shared `BOOT.BIN` paired with strict `8.3` per-firmware `<TAG6>` Port and journal filenames (`<TAG6>` = first 6 uppercase hex digits of `application_sha256`) lets one card move between ZR C1.10/C2.00, Z9 C5.32/C5.33, and Z6III C2.01 without duplicate Core files or collisions. In dual-card bodies, Fenestra boots exclusively from physical slot 0 (`"A:"`) so slot 1 (`"B:"`) never introduces a competing installation (ordinary dual-card shooting and explicit `"B:"` I/O stay enabled).
4. **In-camera Safe Format protection (media-cleanup mode)**: on slot 0 (`"A:"`), when `Safe format` is `On` (default, toggleable in the Fenestra menu) and `A:\FENESTRA\` exists (probe errors fail closed rather than falling through), in-camera format (`PrFILE2` `cmd 0x18` and `cmd 0x1e`) wipes only media directories (`A:\DCIM`, `A:\CLIPDATA` on ZR, `A:\MISC`, including read-only locked photos/videos) and verifies/recreates empty `A:\DCIM`, preserving `A:\FENESTRA\` and `A:\SAPPLED.BIN`. It does not rebuild filesystem metadata or partitions; switch `Safe format` to `Off` for true stock formatting. Slot 1 (`"B:"`) and cards confirmed without `A:\FENESTRA\` pass straight through to stock format.
5. **Latched `DataService` NVM guard + Card-Backed Virtual NVM**: in card-boot mode, as soon as any enabled `.wlm` begins loading during early boot, writes and erases targeting Nikon's persistent `DataService` internal-NVM blocks are suppressed from touching internal Flash for the rest of that boot including shutdown (`FEN-CASE-0001`). Changes are persisted asynchronously (and synchronously on shutdown) to atomic A/B CRC-32 files under `A:\FENESTRA\NVM\<TAG6>\` and replayed at early boot, so settings survive Fenestra-enabled reboots without ever risking a stock/cardless boot loop. The read-only `Settings` menu row displays `Virtual` (or `Volatile` if card storage degrades, `Normal` on clean stock boots), and `Clear virtual NVM` resets the card store cleanly. To persist ordinary stock camera settings permanently into internal Flash, switch `Enable` to `Next Off` and reboot first.
6. **Fail-safe stock fallback**: booting without a card in slot 0 (or without valid `FENESTRA/BOOT.BIN` and matching `PORTS/P_<TAG6>.BIN`) bypasses the loader barrier cleanly and runs stock firmware without probing slot 1.

### B. Standalone embedded mode

- **NOR plugin** (`plugins/<model>-fenestra-<ver>.zplugin`):
  - `zr-fenestra-c110.zplugin` (`Nikon ZR`, `C 1.10`)
  - `zr-fenestra-c200.zplugin` (`Nikon ZR`, `C 2.00`)
  - `z9-fenestra-c532.zplugin` (`Nikon Z9`, `C 5.32`)
  - `z9-fenestra-c533.zplugin` (`Nikon Z9`, `C 5.33`)
  - `z6iii-fenestra-c201.zplugin` (`Nikon Z6III`, `C 2.01`)

Embeds the compiled Fenestra core directly into the stock `MAIN` RX reservation (`0x401a0000`) and patches the declared native hook sites. `.wlm` modules, `.nor` overlays, and startup settings (`B_<TAG6>.FLG`, `S_<TAG6>.0/1`) still reside in `FENESTRA/` on the memory card.

### C. Delivery mode comparison (`manifest.json` capabilities)

| Feature | Card-boot (`*-loader.zplugin` + `FENESTRA/`) | Standalone Embedded (`*.zplugin`) |
| --- | --- | --- |
| NOR erase units touched (`128 KiB`) | **2** | 14 (`z9-c532` / `z63-c201`) / 25 (`zr-c110`) |
| Card-only Core/Port upgrades | **Yes** | No (re-flash `.zplugin`) |
| In-camera `Safe format` protection (`safe_format_protection`) | **Yes** (default `On`) | **No** (`false` in `manifest.json`) |
| Latched `DataService` NVM guard + Virtual NVM (`nvm_persistence_guard`) | **Yes** (`Settings: Virtual / Volatile / Normal` + `Clear virtual NVM`) | **No** (`false` in `manifest.json`) |
| Unified `SOLID + SNOR_USER` `.nor` redirect | **Yes** | Read-only `camera.nor` only |
| Decoupled `USB Debug` + boot-time `Enable` | **Yes** | **Yes** |

Standalone embedded mode intentionally omits Card Port format and NVM-guard hooks (`safe_format_protection: false`, `nvm_persistence_guard: false` in `manifest.json` and `zplugin.json`). Use **Card-boot mode** whenever running modules that modify camera video/shooting settings or when you want in-camera Safe Format protection.

## 2. Memory card requirements for AnyZCam service boot

To boot AnyZCam `ZFlashCore` (`SAPPLED.BIN`) on Nikon EXPEED 7 bodies:

- **Partition scheme**: **MBR** (Master Boot Record), `<= 2 TB`, 512–2048 B logical sector size, formatted as **FAT32** or **exFAT**. If a card uses GPT, **ZFlashKit** (`Prepare Card`) or [`cardtool add-mbr`](https://github.com/AnyZcam/cardtool) converts GPT to MBR non-destructively without reformatting.
- **CFexpress generation (Z9 / Z8 / Z6III / ZR)**: use a **CFexpress 2.0 (PCIe 3.0)** Type B card (`<= 2 TB`). Nikon's early service boot ROM does **not** enumerate CFexpress 4.0 (PCIe 4.0) cards or 4 TB cards.
- **Card slot**: insert the prepared card into **Slot 1** (primary CFexpress Type B slot).

Once the loader `.zplugin` is installed, normal daily Fenestra card-boot operation reads exclusively from physical slot 0 (`"A:"`, `A:\FENESTRA\...`) via Nikon's standard RTOS filesystem driver and works with both exFAT and FAT32 cards supported by stock camera firmware. Slot 1 (`"B:"`) is never scanned for Fenestra boot payloads, while remaining fully available for normal shooting and explicit `"B:"` file I/O.

## 3. Installing and reverting with AnyZCam

### Using ZFlashKit (GUI)

1. Download **ZFlashKit** from [github.com/AnyZcam/ZFlashKit](https://github.com/AnyZcam/ZFlashKit) or [anyz.cam](https://anyz.cam).
2. Use a fully charged battery. Insert a compatible MBR memory card into your computer and click **Prepare Card** in ZFlashKit to write `SAPPLED.BIN`.
3. Insert the card into the camera, connect the camera to the computer via USB, and follow ZFlashKit's on-screen prompt to enter AnyZCam service mode (`USB VID:PID 1209:0001`).
4. Select **Install Plugin** and choose the matching `*-loader.zplugin` (`zr-fenestra-c110-loader.zplugin`, `zr-fenestra-c200-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, `z9-fenestra-c533-loader.zplugin`, or `z6iii-fenestra-c201-loader.zplugin`, or the corresponding standalone embedded `.zplugin`).
5. Power off the camera, copy the `FENESTRA/` folder (`card/FENESTRA/*`) to the root of your memory card, and power on normally.

### Using ZFlashCli (CLI)

```sh
# Inspect camera identity and NAND rollback history
ZFlashCli info

# Install the Fenestra card-boot loader (or standalone .zplugin)
ZFlashCli install dist/plugins/zr-fenestra-c110-loader.zplugin
```

### One-click atomic Revert

Before erasing or programming any SPI NOR sector, `ZFlashCore` verifies every preimage CRC-32 against live flash and records an exact inverse archive of all touched `128 KiB` NOR erase units inside a dedicated 24 MiB NAND journal (`SAPHIST2`). To restore 100% stock firmware bytes without keys or external backups:

- **ZFlashKit**: boot into AnyZCam service mode and click **Revert**.
- **ZFlashCli**: run `ZFlashCli revert`.

## 4. Building and verifying `.zplugin` deliverables locally

All build commands—as well as `locate-profile` and `zplugin-inspect --target <target> --original <path>`—accept any of three unencrypted stock application inputs:

1. Raw `MAIN` / `EG` application image (`88,157,349` bytes for `zr-c110`, `89,067,221` bytes for `zr-c200`, `81,823,629` bytes for `z9-c532` and `z9-c533`, `88,830,367` bytes for `z63-c201`)
2. Full `128 MiB` (`134,217,728` bytes) `P0` SPI NOR dump (automatically slices `PATCH_EG` at `0x00160000`, e.g. from `ZFlashCli dump P0`)
3. `EG + 2-byte` big-endian CCITT CRC-16 member

### Build the full multi-camera AnyZCam distribution

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-c110-main.bin \
  --firmware zr-c200=inputs/zr-c200-main.bin \
  --firmware z9-c532=inputs/z9-c532-main.bin \
  --firmware z9-c533=inputs/z9-c533-main.bin \
  --firmware z63-c201=inputs/eg2010_0201i0.bi \
  --output build/dist
```

Pass `--no-embedded` to emit only the lightweight `*-loader.zplugin` files plus the shared `card/FENESTRA/` directory.

### Inspect and replay-verify a `.zplugin` offline

```sh
python fenestra.py zplugin-inspect build/dist/plugins/zr-fenestra-c110-loader.zplugin \
  --target zr-c110 \
  --original inputs/zr-c110-main.bin
```

`zplugin-inspect` validates the `ZPLUGIN\0` wire header, body SHA-256, maximal non-overlapping changed-byte runs, per-record preimage and replacement IEEE CRC-32 values, touched `128 KiB` SPI NOR erase units, and full post-patch image SHA-256 reconstruction.

### Pack custom SAPLUGIN v6 or v7 multi-region bundles

`host/zplugin.py` implements the complete AnyZCam [SAPLUGIN v6 / v7 specification](https://github.com/AnyZcam/zplugin-examples/blob/main/docs/SAPLUGIN-SCHEMA.md):

- **SAPLUGIN v6** (`version = 6`): 256-byte header (`ZPLUGIN\0`), `count * 32-byte` CRC-32 diff records (`nor-eg` region `1` or `nand-nisi` region `2`, both accounting touched eraseblocks in `128 KiB` / `0x20000` units), contiguous replacement literals, and streaming body SHA-256. `build_zplugin` refuses accidental 0-record `.zplugin` outputs by default (`allow_empty=False`).
- **SAPLUGIN v7** (`version = 7`): 128-byte bundle envelope + `24-byte` region-sorted directory combining 1–3 standalone v6 members for atomic multi-region installation; `inspect_zplugin` also supports dict-keyed `original`/`expected_patched` maps (by region name or ID) for offline multi-region replay verification:

```sh
python fenestra.py zplugin --target zr-c110 --original inputs/zr-c110-main.bin --patched build/custom-main.bin --output build/zr-custom-c110.zplugin
python fenestra.py zplugin --bundle build/zr-eg-c110.zplugin build/zr-nisi-c110.zplugin --output build/zr-bundle-c110.zplugin
```
