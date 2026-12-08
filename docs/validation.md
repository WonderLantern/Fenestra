# Testing and compatibility

## Host tests

Install the dependencies and run from the source root:

```sh
python -B -m unittest discover -s tests -v
python -B verify_source.py
```

Unit tests (84 total: 82 cross-platform plus 2 Linux mount-namespace VFS tests, alongside an AArch64 static `fenestra-file-overlay` build in Linux CI) cover `.zplugin` v6/v7 round trips, `FNB2` IEEE CRC-32 payloads, `card_port_install` concurrent abort linearization and cleanup-failure rollback, bounded clock-stall waits, slot 0-only Port card shim symmetry (`open`/`rename`/`unlink`/`dir_next`), `FS-05` duplicate `.wlm`/`.wlm.disabled` conflict isolation, `ABI-01` v1–v4 strictly ascending relocation validation, startup journal `fx_startup_reset` recovery with foreign-identity protection, atomic `dist` staging, USB Debug `op=9` binary loader, in-camera Safe Format media wipe & deny-list protection, NOR redirection, content digests, and host PTP protocols. `verify_source.py` compares files with the distribution inventory. In a freshly extracted tree without local outputs, add `--distribution` to reject unlisted files as well.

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

Test native initialization, the inactive state, manual activation, module loading, fault recovery, and normal shutdown separately. Compare original and candidate firmware using the same device model, inputs, and configuration. Observe task creation, callback order, control registers, and menu responses. Check flash operations independently. See the [porting guide](porting.md) for the full platform workflow.

Function-level instruction tests, full-system emulation, and hardware tests address different behaviors. Emulation does not replace hardware testing of interrupts, cache coherence, DMA, power, or storage.

## Compatibility limits

- Supported firmware identities are ZR C1.10 and Z9 C5.32. Other versions require independent profiles.
- Complete physical-hardware runtime qualification across all camera subsystems is ongoing.
- Auto activate defaults to off, but existing card settings may enable automatic loading. Startup journal `write → close → reopen → readback` confirms filesystem-visible bytes, not physical power-loss flash durability without hardware verification of the native card driver and controller write cache (`STORE-01`). If all present journal slots are corrupt, `fx_startup_reset()` provides explicit recovery without touching valid foreign-identity records.
- Module capacity depends on format/parser ceilings (`include/fenestra_module.h`), available camera RAM, tasks, and retained resources. See the module format and lifecycle documentation.
- In-camera Safe Format intercepts `PrFILE2` `cmd 0x18` (logical format) and `cmd 0x1e` (MBR+partition format) on slot 0 (`"A:"`); physical hardware verification of end-to-end camera menu format flows and any separate NVMe low-level erase path is required during device qualification.
- Published native callbacks can retain module code. Disabling a module takes effect at the next boot; general hot unloading is not supported.
- USB, remote debugging over SSH, and the Linux agent also depend on host drivers, network conditions, target ABI, and device permissions.
