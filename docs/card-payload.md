# Card boot loader, Core, and Port ABI

Without modifying Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`), the `MAIN` card-boot loader (`loader_abi = 2`, reserved at `0x401fd000..0x401ff000`, `<= 8 KiB`, currently `7,004` bytes with `1,188` bytes headroom on both ZR C1.10 and Z9 C5.32, followed by the `0x401ff000..0x40200000` control page) intercepts `system_dispatch` (`0x40f760e4` ZR / `0x40d65a98` Z9) early in boot. Card-mount prerequisite phases (`FastBoot`, `1stBoot`, and the `Sysc` asynchronous mailbox worker's `PowerOnBoot`, `StartUpCardMountUnMount`, `CardFirstMountReqested`, `CardInsert`, `CardMountComplete`, and `CardMountError` events) run unimpeded, while non-card-mount-dependent Stage-4 phases (`Create2nd`, `Initialize2nd`, `AllAppReadySyncHook`, `AppFirstStartCompleteSyncHook`, and `AppFirstStartComplete`) wait on the slot 0 (`"A:"`) boot barrier (immediately bypassing in `0–5 ms` if `"A:"` reports empty or mount error `0x88000105`).

**Slot 0 (`"A:"`) exclusive boot:** Fenestra boots exclusively from physical slot 0 (`"A:"` on ZR C1.10 and Z9 C5.32; new ports may configure a single verified uppercase drive letter `boot_drive` in `PROFILES` and pass it dynamically through `FxCardPayloadBoot.boot_drive`). The loader rejects `boot_drives` multi-slot configurations and never probes, opens, or waits on slot 1 (`"B:"`). If slot 0 is absent, unmounted, missing `BOOT.BIN`, corrupt, or missing a matching Port, the camera proceeds directly with stock boot without falling back to slot 1. Ordinary dual-card shooting and explicit `"B:"` file I/O remain unaffected.

Before writing `FX_BOOT_CONTROL_ADDRESS` (`0x401ff000`) or staging payload bytes into `[0x401a0000, 0x401fd000)`, `fx_card_boot_ensure_ddr()` remaps any SPI NOR XIP (`PA == VA`) pages to 4 KiB-aligned DDR backing on real hardware (acting as a no-op when already RAM-mapped in QEMU; target physical DDR bounds default to `[0xa00000000, 0xa80000000)` and can be overridden per profile via `ddr_range`). On startup, the loader advertises `loader_abi = 2` and its `FX_CARD_BOOT_FLAG_*` capability mask at control page `+28` / `+32`. Once slot 0 is mounted, the worker opens `A:\FENESTRA\BOOT.BIN` read-only, validates the `FNB3` header (base `24 B`, extensible up to `256 B`), bounds, mandatory flags, and IEEE CRC-32 checksum over `[0, 20)` followed by `[24, file_bytes)` (covering the base header, any optional extension bytes `[24, header_bytes)`, and the entire flat image), copies the flat image starting at `+header_bytes` into reserved application DDR (with readback comparison), records the fixed slot 0 compatibility marker (`0x46584441`, `'A'`) at `FX_BOOT_CONTROL_ADDRESS + 16` (`0x401ff010`), transitions `phase` to `HANDED_OFF`, and invokes the entry before `Create2nd` proceeds. Fenestra Core (`fx_universal_core_start`) reads runtime layout/drive metadata from `FxCardPayloadBoot` (with v1 48-byte prefix fallback), opens `<boot_drive>:\FENESTRA\PORTS\P_<TAG6>.BIN`, validates identity and Core SHA-256, installs the Port routes, and runs early attach (publishing early zero-`.bss` `State *` at `+8`, inspecting `B_<TAG6>.FLG` and `S_<TAG6>.0/1`, and auto-activating enabled `.wlm` / `.nor` modules before Stage-4 subsystems start; Setup Menu GUI pages bind lazily once `stock_page` and `font_map` initialize).

## Boot control page, failure semantics, and commit linearization

`FX_BOOT_CONTROL_ADDRESS` (`0x401ff000`, read-only alias; writable alias at `0x70000000`) records exact lifecycle state so standalone payload return (`phase == READY`) is cleanly distinguished from Fenestra Port installation and early-attach settlement:

| Offset | Field | Semantics |
| ---: | --- | --- |
| `+0` | `phase` (`u32`) | `0` idle, `1` `STARTED`, `2` `SKIPPED`, `3` `HANDED_OFF`, `4` `READY` (payload `entry()` returned; does **not** by itself guarantee Fenestra Port installation or attach success) |
| `+4` | `gate` (`u32`) | Bitmask: `1` `AFTER`, `2` `ATTACHED`, `4` `ABORT`, `8` `READY` (early attach returned `FX_OK`), `16` `COMMITTING` (route patch critical section), `32` `COMMITTED` (`fx_card_port_phase == 1`; does **not** by itself guarantee early module activation settled — check `READY` / `core_stage`), `64` `ROLLBACK_FAILED` (post-write cleanup/abort failed and at least one route could not be reverted), `128` `COMMIT_UNCERTAIN` (`request_abort()` wait exhausted its 400-poll bound or delay failed while `COMMITTING` was still held) |
| `+8` | `port_state` (`u64`) | Early zero-`.bss` heap `State *` published by Port |
| `+16` | `boot_drive` (`u32`) | Fixed slot 0 compatibility marker (`0x46584400 \| 'A'`) once `BOOT.BIN` loads; `0` before |
| `+20` | `core_stage` (`u32`) | `0` `NONE` (standalone non-Fenestra payload), `1` `LOADER_READ`, `2` `CORE_ENTERED`, `3` `PORT_READ`, `4` `PORT_VALIDATE`, `5` `PORT_COPY`, `6` `PORT_INSTALL`, `7` `PORT_ATTACH`, `8` `COMPLETE` (routes committed **and** essential early attach returned `FX_OK`), `9` `ATTACH_DEFERRED` (`attach()` returned `FX_TIMEOUT` or `FX_INTERRUPTED`) |
| `+24` | `core_result` (`u32`) | `FxResult` recorded at `core_stage` (`0` = `FX_OK`, or `FX_EMPTY`, `FX_INTEGRITY`, `FX_BOUNDS`, `FX_INTERRUPTED`, `FX_CLOSE`, `FX_IO`, `FX_TIMEOUT`, `FX_ARGUMENT`, `FX_BUDGET`, `FX_BUSY`, `FX_CAPABILITY`, `FX_STATE`) |
| `+28` | `loader_abi` (`u32`) | Loader runtime ABI version (`FX_BOOT_LOADER_ABI = 2`; `0` on pre-negotiation draft loaders) |
| `+32` | `loader_flags` (`u32`) | Loader capability bitmask: bit 0 `EARLY_BARRIER`, bit 1 `COMMIT_LINEAR`, bit 2 `FNB3_EXT_HDR`, bit 3 `CONTROL_VER` (`0x0000000f` on v1.0) |

**Diagnostic temporal semantics (`R5-03`):** `phase`, `core_stage`, `core_result`, and `FX_BOOT_GATE_READY` are **latched early-boot attempt diagnostics** describing the outcome of the loader worker's single early-boot handoff and attach pass — they are **not** a continuously updated runtime health heartbeat. For example, if early attach times out (`FX_BOOT_STAGE_ATTACH_DEFERRED` / `FX_TIMEOUT`, `FX_BOOT_GATE_READY` clear) and delayed GUI binding succeeds later in the session, these control-page fields remain latched at the early-boot outcome. Inspect live runtime state inside the Fenestra menu or decoupled PTP status query rather than treating `core_stage` as live health.

Exact failure and cancellation transitions:

- **No card before worker spawn** (`start()` sees `FX_CARD_MOUNT_FAILED`): returns immediately with `phase == 0` (stock boot, no `ABORT` bit needed).
- **Worker read/header/CRC/close failure** (`fx_card_boot_read()` returns non-`FX_OK`): records `core_stage = LOADER_READ` and `core_result = result`, transitions `phase` `STARTED → SKIPPED` via CAS, and returns (no `ABORT` bit is forced on benign missing-file/empty paths).
- **Barrier timeout, mount drop during `STARTED`, wait error, or `SHUTDOWN`**: invokes `request_abort()`, which linearizes against `FX_BOOT_GATE_COMMITTING` (bounded wait up to 400 × 5 ms) and atomically sets `FX_BOOT_GATE_ABORT` via CAS; transitions `STARTED → SKIPPED` if handoff has not occurred. If the worker already transitioned to `COMMITTED` before a non-shutdown barrier timeout, `request_abort(0)` returns without forcing `ABORT` (note that `COMMITTED` alone means routes are published; inspect `FX_BOOT_GATE_READY` and `core_stage` to distinguish completed vs still-settling early attach). If the 400-poll bound expires or `wait_ms` fails while `FX_BOOT_GATE_COMMITTING` is still held, `request_abort()` asserts `FX_BOOT_GATE_ABORT | FX_BOOT_GATE_COMMIT_UNCERTAIN` rather than treating setting `ABORT` as confirmation that the native worker has stopped. Both `barrier_wait()` and `fx_card_port_wait_boot()` enforce an independent iteration cap (`BARRIER_MS / 5 + 1 = 2001` polls) so a stalled timer or `cntfrq_el0 == 0` still terminates cleanly.
- **Port install commit & rollback (`fx_card_port_install()`)**: preflights all aliases, branch ranges, and `route->before` preimages before writing any instruction. Right before patching route 0, it atomically CAS-transitions `gate` to `FX_BOOT_GATE_COMMITTING` only if `FX_BOOT_GATE_ABORT` is clear (returning `FX_INTERRUPTED` with zero bytes modified if already aborted). It re-checks `FX_BOOT_GATE_ABORT` right after writing/cleaning routes (while page aliases are still open) and again after unmapping `ROUTE_ALIASES` before publishing `fx_card_port_phase = 1`. On any post-write unmap failure or mid-`COMMITTING` abort, it reverts every patched route back to `route->before` (re-mapping already-closed page aliases if needed); if any site still differs from `route->before`, it sets `FX_BOOT_GATE_ROLLBACK_FAILED` instead of masquerading as clean stock state. Only when all routes are written, unmapped, and unaborted does it publish `fx_card_port_phase = 1` and clear `COMMITTING` while setting `COMMITTED`.
- **Port early attach status (`fx_card_port_attach() -> FxResult`)**: `fx_card_port_attach()` propagates alias-setup errors, `FX_INTERRUPTED` (pre-set `ABORT`), `FX_BUSY` (already attached), `FX_BUDGET` (`State` allocation failure), startup task create/resume failures (`FX_CAPABILITY` / `FX_BUDGET`), delay failure (`FX_IO`), and early-wait expiry (`FX_TIMEOUT`), setting `FX_BOOT_GATE_READY` **only** when returning `FX_OK`. Legal degraded states (`Enable: Off`, `Safe mode`, missing/corrupt journal waiting for manual `Reset settings`, isolated per-module failure, and lazy GUI binding prior to `AllAppReadySyncHook`) return `FX_OK`. `core_port.c` records `FX_BOOT_STAGE_ATTACH_DEFERRED` on `FX_TIMEOUT`/`FX_INTERRUPTED`, `FX_BOOT_STAGE_PORT_ATTACH` on other errors, and `FX_BOOT_STAGE_COMPLETE / FX_OK` strictly when `attach()` returns `FX_OK`.
- **Port missing / identity mismatch / install failure after handoff**: `fx_universal_core_start()` records the failing `core_stage` and `core_result` before returning, after which the loader publishes `phase = READY` (meaning `entry()` returned; inspect `core_stage == COMPLETE && core_result == FX_OK` and `gate & (FX_BOOT_GATE_COMMITTED | FX_BOOT_GATE_READY)` to confirm active, settled Fenestra installation).

## Boot image ABI 1 (`FNB3` extensible header with IEEE CRC-32)

The payload owns initialization, additional files, dependencies, runtime hooks, and cleanup. Independent custom payloads remain unrestricted (no signing or keys required); the `FNB3` header adds a forward-compatible extensible header (`header_bytes` in `24..256`, 4-byte aligned), a split mandatory/advisory `flags` word, and a lightweight 4-byte IEEE 802.3 CRC-32 (`0xedb88320`, single pass covering `[0, 20)` followed by `[24, file_bytes)` — protecting the entire base header, any optional extension bytes `[24, header_bytes)`, and the entire flat image) to detect accidental truncation, partial writes, image bit flips, or aligned in-range `entry_offset` corruption before execution (note: this is an accidental-corruption check, not cryptographic signing; execution timing has not been profiled on target hardware):

| File offset | Little-endian field |
| --- | --- |
| 0 | ASCII `FNB3` (`0x33424e46`) |
| 4 | Header length `header_bytes`: `24..256` (4-byte aligned; v1.0 emits `24`) |
| 8 | Flat image length, 4–380,928 bytes |
| 12 | Four-byte-aligned entry offset from the start of the flat image |
| 16 | `flags` (`u32`): bits `0..15` mandatory (unknown bits fail closed with `FX_CAPABILITY`); bits `16..31` advisory metadata flags ignored by older loaders |
| 20 | IEEE 802.3 CRC-32 of `[0, 20)` followed by `[24, file_bytes)` (skips only `[20, 24)`) |
| `24..header_bytes` | Optional future extension metadata (0 bytes in v1.0; covered by `crc32` and skipped by v1.0 loaders) |
| `header_bytes` | Flat AArch64 image bytes |

Rejection behavior (covered by `tests/card_payload_fixture.c` and `tests/test_card_payload.py`):

- Truncated or oversized file (`header_bytes > file_bytes`, `image_bytes != file_bytes - header_bytes`, `< 4`, `> 380,928`, or misaligned/out-of-range `entry_offset`) → `FX_BOUNDS`.
- Equal-length single-bit or multi-bit corruption in `[0, 20)` (including `entry_offset` or `flags` flips), CRC-32 word `[20, 24)`, optional extension bytes `[24, header_bytes)`, or flat image bytes `[header_bytes, file_bytes)` → `FX_INTEGRITY` (checked before mandatory flags so corrupted flags report `FX_INTEGRITY`).
- Unknown mandatory flag bit (`flags & 0x0000ffff != 0`) with a valid CRC-32 → `FX_CAPABILITY`.
- Wrong magic (including legacy `FNB1` `0x31424e46` and pre-release draft `FNB2` `0x32424e46`), `header_bytes < 24`, `header_bytes > 256`, or unaligned `header_bytes` → `FX_INTEGRITY`.
- **Clean v1.0 `FNB3` freeze boundary:** bumping the wire magic to `FNB3` cleanly separates the finalized v1.0 release from all pre-release `FNB1`/`FNB2` drafts (which cannot be mixed with v1.0 loaders). Once flashed with the v1.0 `FNB3` card-loader `.zplugin`, future `1.x` extensions can append advisory header metadata `[24, header_bytes)` and negotiate loader features at runtime without forcing a NOR re-flash.

Link the image for `0x401a0000` or make it position-independent. The entry must point to a complete instruction within the image. Include initialized data in the image. The payload sets up any uninitialized storage, relocations, or runtime it needs. The loader strips the full `header_bytes` header before copying and releases the staging allocation before the call.

The entry uses AAPCS64 and has signature `void entry(const FxCardPayloadBoot *boot)`. See [the C declarations](../include/fenestra_card_payload.h). The runtime argument (`104 B` in v1.0, backward-compatible with the `48 B` v1 prefix via `boot->bytes`) carries `abi`, `bytes`, read-only slot 0 card `io`, `target`, original `application` SHA-256, `image_bytes`, `capacity`, synchronous page-aligned arena `copy`, v1.0 runtime negotiation fields (`loader_abi`, `loader_flags`, `arena_address`, `control_address`, `alias_address`, `boot_drive`), and borrowed `FNB3` extension-header passthrough (`extra_header`, `extra_header_bytes`). Call `copy` serially on the entry task. The argument, its services, extension header, and I/O table are borrowed for the duration of the call. The payload owns any retained copies or task state.

## Local builds and AnyZCam `.zplugin` output

Build the card-boot loader from the target's unencrypted stock `MAIN`/`EG` image (or `128 MiB` `P0` SPI NOR dump). `card-loader` compiles the loader, replay-verifies and writes the AnyZCam `.zplugin` installer (`zr-fenestra-c110-loader.zplugin` or `z9-fenestra-c532-loader.zplugin`, touching only 2 × `128 KiB` NOR units), and records all digests and headroom in `build.json`. Pass `--emit-main` to additionally write the full patched `bootstrap.main` image, or use `python fenestra.py dist` to atomically package both loader `.zplugin` files and the shared `card/FENESTRA/` directory in one command.

```sh
python fenestra.py card-loader --target z9-c532 --firmware inputs/original-main.bin --output build/z9-card-loader
clang --target=aarch64-none-elf -c examples/card_payload/return.S -o build/return.o
llvm-objcopy -O binary -j .text build/return.o build/return.raw
python fenestra.py card-payload --image build/return.raw --output build/BOOT.BIN
```

## Fenestra Core and camera Ports (shared Core, multi-camera card)

Build the common Core once, then build the Port for each original application. All supported targets share **one** byte-identical `FENESTRA/BOOT.BIN` on the card alongside strict `8.3` per-firmware-tagged Port and journal files:

```sh
python fenestra.py card-core --output build/fenestra-card-core
python fenestra.py card-port --target zr-c110 --firmware inputs/zr-c110-main.bin --core build/fenestra-card-core --output build/zr-card
python fenestra.py card-port --target z9-c532 --firmware inputs/z9-c532-main.bin --core build/fenestra-card-core --output build/z9-card
```

Merging onto one shared card (inserted into **slot 0 `"A:"`**, exFAT or FAT32):

```text
FENESTRA/
  BOOT.BIN                 # Single shared FNB3 Core (253,672 B image / 253,696 B file)
  PORTS/
    P_606D61.BIN           # ZR C1.10 Port (109,400 B; 17,576 B headroom in 126,976 B; 79 routes)
    P_6380DE.BIN           # Z9 C5.32 Port (80,152 B; 46,824 B headroom in 126,976 B; 50 routes)
  B_606D61.FLG             # ZR C1.10 startup flag (created at activation)
  S_606D61.0 / S_606D61.1  # ZR C1.10 dual-slot startup journal
  B_6380DE.FLG             # Z9 C5.32 startup flag
  S_6380DE.0 / S_6380DE.1  # Z9 C5.32 dual-slot startup journal
```

- Target-specific `.wlm` / `.nor` modules coexist with cross-camera portable EL0 SDK `.wlm` modules (`--portable`; keep stems `<= 8` chars for FAT32).
- On FAT32 cards where Nikon's driver rejects `.wlm.disabled` (`0x80001001`), disabled modules are transparently mapped to `<stem>.off` **strictly inside direct children of `A:\FENESTRA\`** across `enumerate`, `open`, `rename`, and `unlink` (`src/native_modules.c` and `include/fenestra_port_card_shim.h`). Public `camera.card.*` bindings remain bound to raw stock firmware functions so ordinary `.off` files anywhere on `A:` or `B:` are never rewritten.
- If both `<id>.wlm` and `<id>.wlm.disabled` exist simultaneously in `A:\FENESTRA\`, both `fx_module_manager_scan()` and actual activation discovery (`fx_modules_discover_accounted()`) isolate only that conflicting identity **regardless of directory enumeration order** (activating neither copy) and continue discovering all remaining valid modules. Single corrupt or incompatible `.wlm` packages are likewise isolated during activation discovery; only global directory/read/close I/O or allocation failures abort the scan.
- During build and `dist`, `validate_unique_firmware_tags()` rejects any colliding 24-bit `<TAG6>` across registered profiles.

## In-camera Safe Format card protection (media-cleanup mode)

Safe Format is deliberately defined as a **Fenestra-preserving media-cleanup mode** — it is **not** equivalent to rebuilding the filesystem, repairing corrupt FAT/exFAT metadata, or rewriting the MBR/partition table. Card Ports (`zr-c110` and `z9-c532`) hook both stock `PrFILE2` format entrypoints (preimage-pinned in `host/inspect_card_format.py`): logical partition format (`cmd 0x18`: `0x402e91e8` ZR / `0x402dd304` Z9) and MBR + partition format (`cmd 0x1e`: `0x402edf40` ZR / `0x402e19ac` Z9), because Nikon's in-camera format dispatcher invokes `cmd 0x1e` / `cmd 0x18` depending on card geometry/type and letting either run unguarded on an active Fenestra card would wipe `A:\FENESTRA\`.

- **Activation & fail-closed probe (`src/card_safe_format.c`):** intercepts whenever the target drive is slot 0 (`"A:"`) and the Fenestra Setup menu `Safe format` toggle is `On` (default `On`). It opens `A:\FENESTRA` strictly to check presence: stock pass-through is allowed **only** when `dir_open("A:\\FENESTRA")` returns explicit `FX_SAFE_FORMAT_MISSING` (`0x80000010`). Any other open error (e.g. FCB exhaustion, transient I/O error), invalid handle (`fd < 0`), or non-zero `dir_close()` fails closed (returns a non-zero FS error and **never** falls through to destructive stock format).
- **Behavior when intercepted:** iteratively clears all files and subdirectories (clearing FAT `ATTR_READ_ONLY` `0x01` on locked/protected photos and videos via pinned `setattr`; if `unlink` still fails after clearing attributes, performs a best-effort `setattr` restoration of the file's original FAT attributes before returning the original `unlink` error) inside the target's allowed media folders (`A:\DCIM`, `A:\CLIPDATA` on ZR, `A:\MISC`), holding at most one directory FCB open at a time, enforces an explicit deny list for `A:\FENESTRA`, `A:\SAPPLED.BIN`, `..` traversal, and non-media paths, verifies `A:\DCIM` exists at the end (calling `mkdir` on `FX_SAFE_FORMAT_MISSING`, validating `fd >= 0` and checking `dir_close()`, propagating any error rather than reporting false success), and returns `0` (`OK`). Any failure during cleanup returns a non-zero FS status and **never** falls back to stock format.
- **Storage profile & partial cleanup:** matches Fenestra's ASCII storage profile (usable ASCII SFN, or ASCII UTF-16LE LFN `<= 63` chars). If a PC-created non-ASCII or `> 63`-char LFN entry lacks an ASCII SFN inside a media directory, Safe Format aborts with a non-zero error without touching `A:\FENESTRA\` or falling back to stock format; deletions completed before the failing entry are irreversible.
- **True format pass-through:** slot 1 (`"B:"`), switching `Safe format` to `Off` in the Fenestra menu (the explicit entry point for repairing a card or rebuilding partitions/filesystem metadata), and cards verified to have no `A:\FENESTRA\` (`FX_SAFE_FORMAT_MISSING`) pass straight through to the unmodified stock format routine.
- **Boundary:** low-level formatting done on a PC or any separate hardware NVMe block-erase path executed outside `PrFILE2` `cmd 0x18`/`0x1e` (as well as end-to-end camera menu prompts/calls for both `cmd 0x18` and `cmd 0x1e`) requires physical-device qualification.

## Latched stock `DataService` internal-NVM persistence guard (`FEN-CASE-0001`)

To prevent module-driven writes to Nikon's persistent `DataService` groups (such as non-stock video codecs/resolutions relying on volatile extension RAM tables, `FEN-CASE-0001`) from flushing into internal camera Flash and looping the next boot (with the card removed, `Enable: Off`, or the module disabled), Card Ports (`zr-c110` and `z9-c532`) hook all three low-level internal-NVM mutation primitives (preimage-pinned and cross-checked against each firmware's `0x7b`-entry `DataService` block table in `host/inspect_nvm_guard.py`, and automatically included in `fx_card_nor_cpu_protected`):

| Target | `write_schema` | `write_block` | `erase_block` | Block table (`0x7b` × `0x20`) | Guarded `DataService` block IDs |
| --- | --- | --- | --- | --- | --- |
| `zr-c110` | `0x40f82b60` | `0x40f82168` | `0x40f82c34` | `0x442e69f8` | 11 IDs (`0x03, 0x08, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x4e, 0x51, 0x57, 0x59`; `1,352,796 B`, incl. Movie group `0x0f` in `0x11`) |
| `z9-c532` | `0x40d7173c` | `0x40d71268` | `0x40d71810` | `0x433ba1c8` | 9 IDs (`0x07, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x4b, 0x4f, 0x53`; `836,336 B`, incl. Movie group `0x0f` in `0x0f`) |

- **Monotonic boot latch & UI indicator (`src/nvm_guard.c`, `include/fenestra_nvm_guard.h`):** `fx_port_nvm_guard_latch()` is invoked with release ordering + `dmb ish` strictly before the first enabled, capability-compatible `.wlm` begins loading (covering both native `v4` residents and EL0 workers) and is **never** cleared before reset/power-off — staying active through shutdown `DataService_Save()` even if a module later faults or stops. Both Card Ports expose a read-only `Settings` row reading `fx_port_nvm_guard_active()` directly (`Volatile` when latched, `Normal` otherwise).
- **Behavior when latched:** calls targeting a masked `DataService` block ID return `1` (stock success boolean) without touching internal Flash, covering mid-session saves, PTP saves, and power-off flushes (including sudden battery pull resilience). Live RAM remains fully writable for the active session, non-`DataService` blocks pass through unchanged, and read paths (`DataService_LoadAll` / lazy group loads) are untouched.
- **Stock-boot pass-through:** when no enabled compatible `.wlm` loads (`Enable: Off`, `Safe mode`, or all modules disabled), `nvm_guard_latched` stays `0` and internal NVM saves/erases execute unmodified stock code. Switch `Enable` to `Next Off` and reboot whenever you want to persist ordinary stock camera settings permanently.
- **Boundary:** validated offline via disassembly, 16-byte preimage + live block-table matching (`host/inspect_nvm_guard.py`), and host C mask tests (`tests/test_nvm_guard.py`). Privileged EL1 code issuing raw SPI Flash controller commands beneath the stock NVM API sits outside this boundary, standalone embedded `.zplugin` images do not wire these Card Port routes, and on-camera runtime behavior requires physical-device qualification.

Port ABI 1 combines a native callback table with the shared Core's link addresses (exact lockstep pairing via full Core SHA-256 plus whole-image IEEE CRC-32 validation of the loaded Port binary in `fx_core_port_validate()`). Updating `BOOT.BIN` requires corresponding `PORTS/P_<TAG6>.BIN` binaries from the same build (when `BOOT.BIN` is unchanged, copying only updated `PORTS/P_<TAG6>.BIN` files suffices). Both updates happen on the card with the existing loader. Device boot, normal shutdown, Safe Format, decoupled `USB Debug`, `DataService` NVM guard, and multicore publication still require physical hardware qualification.
