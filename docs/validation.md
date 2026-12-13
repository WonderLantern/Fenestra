# Testing and compatibility

## Host tests

Install the dependencies and run from the source root:

```sh
python -B -m unittest discover -s tests -v
python -B verify_source.py
```

Unit tests (108 total in the main `unittest` suite, with Linux CI installing `clang`/`lld` so cross-platform SDK compilation tests execute on both Ubuntu and Windows — macOS host tooling is not CI-gated in v1.0 — plus a separate privileged Linux mount-namespace step re-running the 2 VFS tests from the same suite alongside an AArch64 static `fenestra-file-overlay` build) cover `.zplugin` v6/v7 round trips, `FNB3` extensible-header (`24..256 B`) IEEE CRC-32 payloads (`[0, 20)` + `[24, file_bytes)`, advisory upper flags vs fail-closed mandatory lower flags, extra-header tampering, aligned in-range `entry_offset` corruption, and `FNB1`/`FNB2` rejection), `FxCardPayloadBoot` `88 B` runtime layout/drive negotiation (`boot_drive`, `arena_address`, `control_address`, `alias_address`, and `48 B` v1 prefix fallback) plus Day-0 `ddr_range` generation, `card_boot_entry` control-page `+28/+32` `loader_abi`/`loader_flags` publication and `request_abort()` `COMMITTING` wait bound / wait failure / `FX_BOOT_GATE_COMMIT_UNCERTAIN` handling, `card_port_install` pre-commit and mid-`COMMITTING` abort rollback plus cleanup-failure `FX_BOOT_GATE_ROLLBACK_FAILED`, `card_port_attach` status propagation (setting `FX_BOOT_GATE_READY` only on `FX_OK`), bounded clock-stall waits, prefix-extensible ABI checks (`FxNativeExports`, `FxUiControl`, `fx_sdk_text_event`), `fx_modules_discover` caller capability-mask passthrough, host `FXI1` forward-reserved metadata compatibility, slot 0-only Port card shim `FS-02` symmetry across exFAT `.wlm.disabled` and FAT32 `.off` (`open`/`rename`/`unlink`/dirent translation), `FS-05` order-independent duplicate `.wlm`/`.wlm.disabled` and per-package conflict isolation in both Module Manager and actual `fx_modules_discover_accounted()` early-boot discovery, `ABI-01` Host-vs-C differential relocation validation across v1–v4, boot-time-only startup journal semantics (`FX_START_AUTO_ON`/`OFF` next-boot toggle without mid-session activation, `Safe mode` flag clear, partial-recovery `START-01` preservation + `Save error` / `Saving` shared UI precedence in `fenestra_startup_ui.h`, late post-settle inspection without activation, and `fx_startup_reset()` / `FX_START_RESET` recovery preserving `B_<TAG6>.FLG` with `FX_IO` refusal and foreign-identity protection), latched stock `DataService` internal-NVM guard evaluation and `host/inspect_nvm_guard.py` preimage + block-table mismatch rejection (`tests/test_nvm_guard.py`), decoupled `USB Debug` single-polling-owner source contracts, centralized `BUILD-10` target descriptors and `BUILD-12` embedded failure cleanup, atomic `dist` staging, USB Debug `op=9` binary loader (including `FX_RTOS_BIN_DIRTY` state + TLB invalidation on partial `mmu_protect` failure during `PREPARE` or `FREE`, `closed`-state refusal on `ALLOC`/`PREPARE`/`FREE`, per-page uniform writable `mmu_attributes` check, and post-submit slot retention in `load_exec()`), in-camera Safe Format media cleanup (including fail-closed `A:\FENESTRA` probe errors, best-effort `FS-14` FAT attribute restoration on failed `unlink`, final `A:\DCIM` open/close error propagation, non-ASCII OEM SFN fallback to valid ASCII UTF-16LE LFN, and non-ASCII / >63-char LFN refusal), audio provider lifecycle pairing plus `OPENING` continuation (`AUDIO-03`), permanent `STOP` fail-closed (`AUDIO-04`), and `STATUS` error propagation (`AUDIO-05`), optional zero-copy multi-consumer `FxFrameBroker` (`ROAD-02`), optional interactive shooting `FxHudDocument` compiler & input router validated end-to-end through `fx_scene_validate()` (`ROAD-03` + `COMPAT-07`), host `fenestra.module-manifest/v1` multi-target resolver (`ROAD-01`/`ROAD-04`), multi-target `--portable` preflight (`SDK-01`), SDK ABI macros (`SDK-04`), atomic sibling-dir staging and Windows reserved-ID / CLI validation in `export_sdk.py` and `build_sdk_module.py`, NOR redirection, content digests, and host PTP protocols. `verify_source.py` compares files with the distribution inventory. In a freshly extracted tree without local outputs, add `--distribution` to reject unlisted files as well.

## Core and AnyZCam `.zplugin` builds

Install LLVM and the Python dependencies, then supply the unencrypted stock `MAIN`/`EG` application image (or `128 MiB` `P0` SPI NOR dump) matching each target profile:

```sh
python fenestra.py dist \
  --firmware zr-c110=inputs/zr-original-application.bin \
  --firmware z9-c532=inputs/z9-original-application.bin \
  --output build/verify-dist
python fenestra.py zplugin-inspect build/verify-dist/plugins/zr-fenestra-c110-loader.zplugin \
  --target zr-c110 --original inputs/zr-original-application.bin
python fenestra.py zplugin-inspect build/verify-dist/plugins/z9-fenestra-c532-loader.zplugin \
  --target z9-c532 --original inputs/z9-original-application.bin
```

You can also run standalone embedded builds directly via `python fenestra.py build --target <target> --firmware <path> --output <dir>`. The builder checks input identity, binding windows, branch targets, linked-region sizes, compiler dependencies, Unicorn page/navigation execution, and full SAPLUGIN v6 CRC-32 / SHA-256 replay. Output directories must not already exist. Different LLVM versions may emit different machine code while still satisfying all ABI and reconstruction checks. See [AnyZCam installation and `.zplugin` deliverables](anyzcam.md) for installation and rollback verification.

## Platform tests

Test native initialization, the inactive state, boot-time `Enable` activation, module loading, fault recovery, and normal shutdown separately. Compare original and candidate firmware using the same device model, inputs, and configuration. Observe task creation, callback order, control registers, and menu responses. Check flash operations independently. See the [porting guide](porting.md) for the full platform workflow.

Function-level instruction tests, full-system emulation, and hardware tests address different behaviors. Emulation does not replace hardware testing of interrupts, cache coherence, DMA, power, or storage.

## Compatibility limits

- Supported firmware identities are ZR C1.10 and Z9 C5.32. Other versions require independent profiles.
- Complete physical-hardware runtime qualification across all camera subsystems is ongoing.
- Fenestra `Enable` (boot-time module activation) defaults to `Off`, with no mid-session manual activation (existing card settings may enable early-boot loading). `USB Debug` is decoupled and may be enabled independently while inactive or in `Safe mode`. Startup journal `write → close → reopen → readback` confirms filesystem-visible bytes, not physical power-loss flash durability without hardware verification of the native card driver and controller write cache (`STORE-01`). If all present journal slots are corrupt (`FX_INTEGRITY`), select `Reset settings` in the Fenestra menu (which dispatches `fx_startup_reset()` with `Enable: Off`, refuses raw `FX_IO` errors, and refuses to touch valid foreign-identity config or boot-flag records) or delete `A:\FENESTRA\S_<TAG6>.0` and `S_<TAG6>.1` offline on a host computer.
- In card-boot mode, loading any enabled compatible `.wlm` monotonically latches the stock `DataService` internal-NVM persistence guard for the remainder of that boot (including shutdown), returning virtual success (`1`) on writes/erases to masked `DataService` block IDs (`11` on `zr-c110`, `9` on `z9-c532`) so volatile extension-backed settings cannot persist and loop the next boot (`FEN-CASE-0001`). Switch `Enable` to `Next Off` and reboot to permanently persist ordinary stock camera settings. Direct raw SPI Flash commands from privileged EL1 code sit outside this guard; see [design-decisions.md](design-decisions.md).
- Module capacity depends on format/parser ceilings (`include/fenestra_module.h`), available camera RAM, tasks, and retained resources. See the module format and lifecycle documentation.
- In-camera Safe Format (`Safe format: On`, default in card-boot mode) is a Fenestra-preserving media-cleanup mode — not a filesystem repair or partition formatter — intercepting `PrFILE2` `cmd 0x18` (logical format) and `cmd 0x1e` (MBR+partition format) on slot 0 (`"A:"`). Switch `Safe format` to `Off` when a true stock format is required. Media cleanup follows the ASCII storage profile (ASCII SFN or ASCII UTF-16LE LFN `<= 63` chars); encountering a non-ASCII or overlong LFN without a usable ASCII SFN stops cleanup and returns a non-zero error without falling back to stock format (deletions completed prior to the failing entry are irreversible). Physical hardware verification of end-to-end camera menu format flows and any separate NVMe low-level erase path is required during device qualification.
- Published native callbacks can retain module code. Disabling a module takes effect at the next boot; general hot unloading is not supported.
- USB, remote debugging over SSH, and the Linux agent also depend on host drivers, network conditions, target ABI, and device permissions.
