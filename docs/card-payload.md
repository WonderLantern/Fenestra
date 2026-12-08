# Experimental card boot payloads

Without modifying Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`), the optional `MAIN` loader (`loader_abi = 2`, `0x401fe000`) for ZR C1.10 and Z9 C5.32 intercepts `system_dispatch` early in boot. Card-mount prerequisite phases (`FastBoot`, `1stBoot`, and `Sysc` card-mount mailbox worker events) run unimpeded, while non-card-mount-dependent Stage-4 phases (`Create2nd`, `Initialize2nd`, `AllAppReadySyncHook`, `AppFirstStartCompleteSyncHook`, and `AppFirstStartComplete`) wait for card mount readiness (immediately bypassing in `0–5 ms` if `drive_status("A:")` reports an empty slot or mount error). Once mounted, the worker opens the target's deterministic firmware-tagged boot payload `A:\FENESTRA\BOOT_<TAG6>.BIN` read-only (`<TAG6>` = first 6 uppercase hex digits of `application_sha256`: `BOOT_606D61.BIN` on ZR C1.10, `BOOT_6380DE.BIN` on Z9 C5.32), verifies the transport header and bounds, copies the image into reserved application DDR, and calls its entry before `Create2nd` proceeds. A failed mount, timeout, missing file, malformed header, or failed read or close releases the boot barrier and leaves original dispatch in effect.

The payload owns initialization, additional files, dependencies, runtime hooks, and cleanup. A Fenestra payload can use the reported target to select a model Port. An independent payload can return immediately or start tasks it owns. Replacing a payload on the card works with the same loader, within the ABI and arena below.

## Boot image ABI 1

| File offset | Little-endian field |
| --- | --- |
| 0 | ASCII `FNB1` |
| 4 | Header length, 16 |
| 8 | Flat image length, 4–380,928 bytes |
| 12 | Four-byte-aligned entry offset from the start of the flat image |
| 16 | Flat AArch64 image bytes |

Link the image for `0x401a0000` or make it position-independent. The entry must point to a complete instruction within the image. Include initialized data in the image. The payload sets up any uninitialized storage, relocations, or runtime it needs. The loader strips the header before copying and releases the staging allocation before the call.

The entry uses AAPCS64 and has signature `void entry(const FxCardPayloadBoot *boot)`. See [the C declarations](../include/fenestra_card_payload.h). The runtime argument carries an ABI number and struct size, image and arena sizes, a target name, and the original application SHA-256 as platform metadata. It also exposes read-only card I/O and a synchronous copy service for page-aligned offsets inside the arena. Call the copy service serially on the entry task. The argument, its services and its I/O table are borrowed for the duration of the call. The payload owns any retained copies or task state.

The worker calls one entry per boot and cancels a pending handoff on normal shutdown. Once a payload has started, its shutdown behavior is its responsibility. A payload executes in the loader's native context. ABI checks establish file shape and memory bounds. Use a card containing a payload you prepared or trust.

## Local builds and AnyZCam `.zplugin` output

Build the card-boot loader from the target's unencrypted stock `MAIN`/`EG` image (or `128 MiB` `P0` SPI NOR dump). `card-loader` compiles the loader, replay-verifies and writes the AnyZCam `.zplugin` installer (`zr-fenestra-c110-loader.zplugin` or `z9-fenestra-c532-loader.zplugin`, touching only 2 × `128 KiB` NOR units), and records all digests in `build.json`. Pass `--emit-main` to additionally write the full patched `bootstrap.main` image, or use `python fenestra.py dist` to package both the loader `.zplugin` files and `card/FENESTRA/` in one command.

```sh
python fenestra.py card-loader --target z9-c532 --firmware inputs/original-main.bin --output build/z9-card-loader
clang --target=aarch64-none-elf -c examples/card_payload/return.S -o build/return.o
llvm-objcopy -O binary -j .text build/return.o build/return.raw
python fenestra.py card-payload --image build/return.raw --output build/BOOT_6380DE.BIN
```

The example's `ret` instruction is position-independent and exercises the entry/return convention. A C payload or a multi-section assembly payload should link first. For a linked flat image, pass the entry offset to `card-payload` as `--entry-offset`.

The public source tests exercise two unrelated instruction bodies, entry bounds, variable lengths, mount failure and timeout, missing files, and closing errors with synthetic I/O. Physical cold boot, card timing, and native multicore cache behavior require device qualification.

## Fenestra Core and camera Ports (multi-camera single-card layout)

Build the common Core once, then build the Port for each original application. Each `card-port` output emits per-firmware-tagged card files so multiple camera models and firmware versions coexist on a single memory card without overwriting each other's boot image, Port binary, or startup journal:

```sh
python fenestra.py card-core --output build/fenestra-card-core
python fenestra.py card-port --target zr-c110 --firmware inputs/zr-c110-main.bin --core build/fenestra-card-core --output build/zr-card
python fenestra.py card-port --target z9-c532 --firmware inputs/z9-c532-main.bin --core build/fenestra-card-core --output build/z9-card
```

Merging the `FENESTRA/` directories onto one shared card produces:

- `FENESTRA/BOOT_606D61.BIN` & `FENESTRA/PORTS/ZR-C110_606D61.BIN` (plus `boot_606D61.flag`, `startup_606D61.0/1`) for ZR C1.10
- `FENESTRA/BOOT_6380DE.BIN` & `FENESTRA/PORTS/Z9-C532_6380DE.BIN` (plus `boot_6380DE.flag`, `startup_6380DE.0/1`) for Z9 C5.32
- Target-specific `.wlm` / `.nor` modules alongside cross-camera portable EL0 SDK `.wlm` modules (`python fenestra.py module ... --portable`). During discovery, each camera loads its own target-pinned `.wlm` modules and portable EL0 `.wlm` modules while cleanly skipping foreign-target `.wlm` packages (and displaying them as `Incompatible` in the `Modules` UI rather than aborting directory enumeration).

The Core reads the Port identified by the loader's target string. It checks the Port's original-application identity, the digest of the running Core, its ABI, callback addresses, and profile boundaries before copying it. The Port verifies displaced instructions, installs single-word RAM branches, and publishes its own state. A missing, unsuitable or uninstalled Port leaves the original dispatch active. With a valid Port, the Fenestra menu retains normal Activate and card startup settings.

Port ABI 1 combines a native callback table with the shared Core's link addresses. A new compatible model supplies verified native bindings and a Port in the existing ABI, and uses the same Core build. A new Core binary needs corresponding Ports linked from that Core's new build receipt. Both updates happen on the card with the existing loader. Device boot, normal shutdown and multicore publication still require qualification.
