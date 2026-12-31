# Card boot loader, Core, and Port ABI

Without modifying Nikon's `LOADER` partition (`[0x40000000, 0x40160000)`), the `MAIN` two-tier Frozen Card Loader (`loader_abi = 3`, reserved at `0x401fd000..0x401ff000`, hard ceiling `8,192 B`, currently `8,048 B` synthetic (`+144 B` headroom) / `8,136 B` on `zr-c110`, `zr-c200`, `z63-c201` (`+56 B` headroom) / `8,144 B` on `z9-c532`, `z9-c533` (`+48 B` headroom), `data_bss = 0`, `simd_fp = 0`, followed by the `0x401ff000..0x40200000` control page) intercepts `system_dispatch` (`0x40f760e4` `zr-c110` / `0x40f777fc` `zr-c200` / `0x40d65a98` `z9-c532` & `z9-c533` / `0x40d66ef0` `z63-c201`) early in boot.

Pre-power `DRIVE_STATUS` `PENDING` (`0x80001003` / `0x80001005`) passes straight through Step-4 (`Create2nd`, `Initialize2nd`, which run under Nikon's `2,000 ms` `AppSeq` cross-worker barrier) and early readiness hooks (`AllAppReadySyncHook`, `AppFirstStartCompleteSyncHook`, `AppFirstStartComplete`) with `0` wait cycles, `0` MMU/heap/task touches, and `phase == 0`. When `"A:"` is already `READY` at Step-4 (for example, warm reboot), the loader spawns the worker once and caps its Step-4 wait at `<= 600 ms` (`STEP4_BARRIER_MS = 600`, `STEP4_BARRIER_ITERS = 301` polls @ `BARRIER_POLL_MS = 2 ms`) without aborting an active worker, deferring full progress-lease completion to post-Step-6 readiness hooks. On cold boots where `"A:"` mounts after `PowerOnBoot`, `PowerOnBoot` stamps `CTRL+48` (`power_on_ms | 1`) under Nikon's stock `Sysc` benaphore (`FX_BOOT_SYSC_LOCK_OBJ`), and slot-0 (`[msg+40] == 0`) `CardMountComplete` spawns the worker and runs the full progress-lease barrier if within `10,000 ms` (`POWER_WINDOW_MS`) of `PowerOnBoot`. Mid-session hot-insertion is blocked by latching `SKIPPED` on slot-0 `CardInsert` / `CardMountError` (while `phase == 0`) and on any `CardMountComplete` past `POWER_WINDOW_MS`; slot-1 (`[msg+40] != 0`) events are ignored.

**Slot 0 (`"A:"`) exclusive boot:** Fenestra boots exclusively from physical slot 0 (`"A:"` on ZR, Z9, and Z6III; new ports may configure a single verified uppercase drive letter `boot_drive` in `targets/<target>.json` loaded via `host/profile_registry.py` and pass it dynamically through `FxCardPayloadBoot.boot_drive`). The loader rejects multi-slot configurations and never probes, opens, or waits on slot 1 (`"B:"`). If slot 0 is absent, unmounted, missing `BOOT.BIN`, corrupt, or missing a matching Port, the camera proceeds directly with stock boot without falling back to slot 1. Ordinary dual-card shooting and explicit `"B:"` file I/O remain unaffected.

Before writing `FX_BOOT_CONTROL_ADDRESS` (`0x401ff000`) or staging payload/veneer bytes into `[0x401a0000, 0x401fd000)`, control-page initialization (`fx_card_boot_ensure_ddr()`, `fx_card_boot_select_alias()`, `fx_card_boot_ensure_alias()`, metadata stores, and the `phase` CAS) is serialized under stock `Sysc` benaphore `FX_BOOT_SYSC_LOCK_OBJ` (auto-extracted and verified from `system_original` at build time, and released strictly before `allocate` / `TASK_CREATE` / `barrier_wait` / `fx_card_boot_original`). `fx_card_boot_ensure_ddr()` remaps SPI NOR XIP (`PA == VA`) pages to 4 KiB-aligned DDR backing across all active MMU roots (`private_roots != 0`; default physical DDR bounds `[0xa00000000, 0xa40000000)`, overridable per profile via `ddr_range`), and `fx_card_boot_select_alias()` dynamically selects an unmapped alias VA window (`0x70000000 + i*0x02000000`, stored at `CONTROL+40`).

On startup, the loader advertises `loader_abi = 3` and its `FX_CARD_BOOT_FLAG_*` capability mask (`0x0000007f`) at control page `+28` / `+32`. Once slot 0 is mounted, the worker opens `<boot_drive>:\FENESTRA\BOOT.BIN` read-only with `512 KiB` read chunks (`READ_CHUNK = 524288`, dynamic buffer growth starting at `512 KiB`, up to `16 MiB`) and progress-lease stall timeouts (**`10 s` idle stall** (`MOUNT_MS = 5000` + `LOAD_MS = 5000`, `BARRIER_IDLE_ITERS = 5001` polls @ `2 ms`, renewed whenever `CONTROL+36 progress_seq` advances) / **`30 s` hard cap** (`BARRIER_HARD_ITERS = 15001` polls @ `2 ms`)), validates the `FNB3` header (`24..256 B`), bounds, mandatory flags, and IEEE CRC-32 checksum (runtime-gated ARMv8 GPR `crc32x`/`crc32b` via `id_aa64isar0_el1` with software fallback, `0` SIMD/FP) over `[0, 20)` followed by `[24, file_bytes)`. For PIE payloads (`FX_CARD_PAYLOAD_FLAG_PIE` + `FPI1` header at `[24, 48)`), the loader allocates a 4 KiB-aligned DDR heap image (`<= 16 MiB`), applies `R_AARCH64_RELATIVE` relocations (`fx_card_pie_relocate()`), locks `[0, rx_bytes)` read-only executable and `[rx_bytes, total_mem)` read-write non-executable via `fx_card_boot_protect_rx()`, and passes runtime DDR bounds + `protect_rx` in `FxCardPayloadBoot` (`144 B`); legacy flat payloads (`<= 380,928 B`) still stage into `[0x401a0000, 0x401fd000)`. After recording the slot 0 drive marker (`0x46584400 | boot_drive`) at `CONTROL+16` and transitioning `phase` to `HANDED_OFF`, the loader invokes Core (`fx_universal_core_start`), which opens `<boot_drive>:\FENESTRA\PORTS\P_<TAG6>.BIN`, validates application SHA-256, semantic `core_abi` SHA-256 (`fx_core_port_abi_digest()`), and whole-image IEEE CRC-32, allocates and relocates the thin PIE DDR Port (`<= 24 KiB` ratified, `<= 16 MiB` format ceiling), resolves all Core function imports dynamically by little-endian truncated `SHA-256("FXSYM:" + name)[0..8)` (`fx_core_port_resolve_iat()`), locks Port W^X via `boot->protect_rx`, stages the compact 24-byte-per-route veneer island (`1,248 B` for `52` routes) into `[0x401a0000]` via `boot->copy`, installs the Port routes, and runs early attach.

## Boot control page, failure semantics, and commit linearization

`FX_BOOT_CONTROL_ADDRESS` (`0x401ff000`, read-only alias; writable alias dynamically selected at `0x70000000 + i*0x02000000` by `fx_card_boot_select_alias()` and stored at `CONTROL+40`) records exact lifecycle state so standalone payload return (`phase == READY`) is cleanly distinguished from Fenestra Port installation and early-attach settlement:

| Offset | Field | Semantics |
| ---: | --- | --- |
| `+0` | `phase` (`u32`) | `0` idle, `1` `STARTED`, `2` `SKIPPED`, `3` `HANDED_OFF`, `4` `READY` (payload `entry()` returned; does **not** by itself guarantee Fenestra Port installation or attach success) |
| `+4` | `gate` (`u32`) | Bitmask (`include/fenestra_boot_control.h`, page size `FX_BOOT_PAGE = 4096`): `1` `FX_BOOT_GATE_AFTER`, `2` `FX_BOOT_GATE_ATTACHED`, `4` `FX_BOOT_GATE_ABORT`, `8` `FX_BOOT_GATE_READY` (early attach returned `FX_OK`), `16` `FX_BOOT_GATE_COMMITTING` (route patch critical section), `32` `FX_BOOT_GATE_COMMITTED` (`fx_card_port_phase == 1`; inspect `READY` / `core_stage` for early-attach completion), `64` `FX_BOOT_GATE_ROLLBACK_FAILED` (post-write cleanup/abort failed and at least one route could not be reverted), `128` `FX_BOOT_GATE_COMMIT_UNCERTAIN` (`request_abort()` wait exhausted its 400-poll bound or delay failed while `COMMITTING` was still held), `256` `FX_BOOT_GATE_BARRIER_EXPIRED` (Step-4/barrier wait expired while worker remained active) |
| `+8` | `port_state` (`u64`) | Early zero-`.bss` heap `FxPortState *` published by Port |
| `+16` | `boot_drive` (`u32`) | `FX_BOOT_DRIVE_ADDRESS`: fixed slot 0 compatibility marker (`FX_BOOT_DRIVE_MAGIC = 0x46584400 \| 'A'`) once `BOOT.BIN` loads; `0` before |
| `+20` | `core_stage` (`u32`) | `FX_BOOT_STAGE_ADDRESS`: `0` `FX_BOOT_STAGE_NONE` (standalone non-Fenestra payload), `1` `FX_BOOT_STAGE_LOADER_READ`, `2` `FX_BOOT_STAGE_CORE_ENTERED`, `3` `FX_BOOT_STAGE_PORT_READ`, `4` `FX_BOOT_STAGE_PORT_VALIDATE`, `5` `FX_BOOT_STAGE_PORT_COPY`, `6` `FX_BOOT_STAGE_PORT_INSTALL`, `7` `FX_BOOT_STAGE_PORT_ATTACH`, `8` `FX_BOOT_STAGE_COMPLETE` (routes committed **and** essential early attach returned `FX_OK`), `9` `FX_BOOT_STAGE_ATTACH_DEFERRED` (`attach()` returned `FX_TIMEOUT` or `FX_INTERRUPTED`) |
| `+24` | `core_result` (`u32`) | `FX_BOOT_RESULT_ADDRESS`: `FxResult` recorded at `core_stage` (`0` = `FX_OK`, or `FX_EMPTY`, `FX_INTEGRITY`, `FX_BOUNDS`, `FX_INTERRUPTED`, `FX_CLOSE`, `FX_IO`, `FX_TIMEOUT`, `FX_ARGUMENT`, `FX_BUDGET`, `FX_BUSY`, `FX_CAPABILITY`, `FX_STATE`) |
| `+28` | `loader_abi` (`u32`) | `FX_BOOT_LOADER_ABI_ADDRESS`: loader runtime ABI version (`FX_BOOT_LOADER_ABI = 3`) |
| `+32` | `loader_flags` (`u32`) | `FX_BOOT_LOADER_FLAGS_ADDRESS`: loader capability bitmask: bit 0 `EARLY_BARRIER`, bit 1 `COMMIT_LINEAR`, bit 2 `FNB3_EXT_HDR`, bit 3 `CONTROL_VER`, bit 4 `PIE_DDR`, bit 5 `MULTI_ROOT`, bit 6 `PROGRESS_LEASE` (`0x0000007f` on v1.0) |
| `+36` | `progress_seq` (`u32`) | `FX_BOOT_PROGRESS_ADDRESS`: monotonic progress counter bumped during card reads and Core/Port staging to renew barrier stall leases (`10 s` idle / `30 s` hard cap) |
| `+40` | `alias_address` (`u64`) | `FX_BOOT_ALIAS_SLOT_ADDRESS`: dynamically probed writable alias VA window (`FX_BOOT_ALIAS_ADDRESS = 0x70000000` + `i*0x02000000`) selected by `fx_card_boot_select_alias()` |
| `+48` | `power_on_ms` (`u64`) | First `PowerOnBoot` timestamp (`clock_ms() \| 1`, `0` before `PowerOnBoot`); enforces `POWER_WINDOW_MS = 10000` and rejects mid-session hot-insertions |

**Diagnostic temporal semantics:** `phase`, `core_stage`, `core_result`, and `FX_BOOT_GATE_READY` are **latched early-boot attempt diagnostics** describing the single early-boot handoff and attach pass — not a continuously updated runtime health heartbeat. Inspect live runtime state inside the Fenestra menu or via decoupled PTP `FX_PTP_DIAGNOSTICS`.

Exact failure and cancellation transitions:

- **No card before worker spawn** (`start()` sees `FX_CARD_MOUNT_FAILED`): returns immediately with `phase == 0` (stock boot, no `ABORT` bit needed).
- **Worker read/header/CRC/close failure** (`fx_card_boot_read()` returns non-`FX_OK`): records `core_stage = LOADER_READ` and `core_result = result`, transitions `phase` `STARTED -> SKIPPED` via CAS, and returns.
- **Barrier timeout, mount drop during `STARTED`, wait error, or `SHUTDOWN`**: invokes `request_abort()`, which linearizes against `FX_BOOT_GATE_COMMITTING` (bounded wait up to `COMMIT_WAIT_MAX_ITERS = 400` × `2 ms`) and atomically sets `FX_BOOT_GATE_ABORT` via CAS; transitions `STARTED -> SKIPPED` if handoff has not occurred. If the worker already transitioned to `COMMITTED` before a non-shutdown barrier timeout, `request_abort(0)` returns without forcing `ABORT`. If the 400-poll bound expires or `wait_ms` fails while `COMMITTING` is still held, `request_abort()` asserts `FX_BOOT_GATE_ABORT | FX_BOOT_GATE_COMMIT_UNCERTAIN`. Both `barrier_wait()` (`BARRIER_IDLE_ITERS = 5001` / `BARRIER_HARD_ITERS = 15001` @ `2 ms`) and `fx_card_port_wait_boot()` (`2001` / `6001` @ `5 ms`) enforce the `10 s` idle / `30 s` hard progress-lease bounds so slow cards succeed while stalled timers or `cntfrq_el0 == 0` terminate cleanly.
- **Port install commit & rollback (`fx_card_port_install()`)**: preflights all aliases, branch ranges, and `route->before` preimages before writing any instruction. Right before patching route 0, it CAS-transitions `gate` to `FX_BOOT_GATE_COMMITTING` only if `FX_BOOT_GATE_ABORT` is clear (`FX_INTERRUPTED` with zero bytes modified if already aborted). It re-checks `ABORT` after patching and again after unmapping `ROUTE_ALIASES` before publishing `fx_card_port_phase = 1`. On any post-write failure or abort, it reverts every patched route back to `route->before`; if any site still differs, it sets `FX_BOOT_GATE_ROLLBACK_FAILED`.
- **Port early attach status (`fx_card_port_attach() -> FxResult`)**: propagates alias-setup errors, `FX_INTERRUPTED`, `FX_BUSY`, `FX_BUDGET`, startup task failures, `FX_IO`, and `FX_TIMEOUT`, setting `FX_BOOT_GATE_READY` **only** on `FX_OK`. Legal degraded states (`Enable: Off`, `Safe mode`, corrupt journal awaiting `Reset settings`, isolated module failure, lazy GUI binding) return `FX_OK`. `core_port.c` records `FX_BOOT_STAGE_ATTACH_DEFERRED` on `FX_TIMEOUT`/`FX_INTERRUPTED` and `FX_BOOT_STAGE_COMPLETE / FX_OK` strictly on `FX_OK`.

## Boot image ABI 1 (`FNB3` extensible header with IEEE CRC-32)

The payload owns initialization, additional files, dependencies, runtime hooks, and cleanup. Independent custom payloads remain unrestricted (no signing or keys required); the `FNB3` header provides a forward-compatible extensible header (`24..256 B`, 4-byte aligned), split mandatory/advisory `flags`, and a 4-byte IEEE 802.3 CRC-32 (`0xedb88320`, covering `[0, 20)` followed by `[24, file_bytes)`) for accidental-corruption detection:

| File offset | Little-endian field |
| --- | --- |
| `0` | ASCII `FNB3` (`0x33424e46`) |
| `4` | Header length `header_bytes`: `24..256` (4-byte aligned; `48` for `FNB3+FPI1` PIE payloads, `24` for legacy flat payloads) |
| `8` | Payload length: `4..16,777,216` bytes for `FNB3+FPI1` PIE DDR payloads (`4..380,928` bytes for legacy flat `[0x401a0000]` payloads) |
| `12` | Four-byte-aligned entry offset from the start of the RX image |
| `16` | `flags` (`u32`): bits `0..15` mandatory (bit `0` = `FX_CARD_PAYLOAD_FLAG_PIE`; unknown bits `1..15` fail closed with `FX_CAPABILITY`); bits `16..31` advisory metadata flags ignored by older loaders |
| `20` | IEEE 802.3 CRC-32 of `[0, 20)` followed by `[24, file_bytes)` (skips only `[20, 24)`) |
| `24..48` | `FPI1` (`0x31495046`) PIE descriptor when bit `0` is set: `magic`, `rx_bytes`, `rw_file_bytes`, `rw_mem_bytes`, `reloc_offset`, `reloc_count` |
| `header_bytes` | PIE `[0..rx_bytes)` RX + `[rx_bytes..rx_bytes+rw_file_bytes)` RW + compact 32-bit `R_AARCH64_RELATIVE` offsets (or legacy flat AArch64 image) |

Rejection behavior:

- Truncated/oversized file, misaligned/out-of-range `entry_offset`, or invalid `FPI1` bounds -> `FX_BOUNDS`.
- Single-bit or multi-bit corruption in `[0, 20)`, `[20, 24)`, `[24, header_bytes)`, or `[header_bytes, file_bytes)` -> `FX_INTEGRITY` (checked before mandatory flags).
- Unknown mandatory flag bit (`flags & 0x0000fffe != 0`) with valid CRC-32 -> `FX_CAPABILITY`.
- Wrong magic (including legacy `FNB1` / draft `FNB2`), `header_bytes < 24`, `header_bytes > 256`, or unaligned `header_bytes` -> `FX_INTEGRITY`.

The entry uses AAPCS64 with signature `void entry(const FxCardPayloadBoot *boot)` (`include/fenestra_card_payload.h`). The `144 B` argument (`loader_abi = 3`, prefix-compatible with `48 B` v1 and `88 B` minimal v2 / `104 B` v2-with-`header_extra` via `boot->bytes`) carries read-only slot 0 `io` (with `progress`), `target`, `application` SHA-256, `image_bytes`, `capacity`, synchronous veneer/arena `copy`, runtime negotiation fields (`loader_abi`, `loader_flags`, `arena_address`, `control_address`, `alias_address`, `boot_drive`, `payload_flags`), extension-header passthrough, and v3 PIE DDR bounds (`image_base`, `image_rx_bytes`, `image_mem_bytes`, `protect_rx`, `ddr_min`, `ddr_max`).

## Local builds and AnyZCam `.zplugin` output

Build the Frozen Card Loader from the target's unencrypted stock `MAIN`/`EG` image (or `128 MiB` `P0` SPI NOR dump). `card-loader` compiles the loader, replay-verifies and writes the AnyZCam `.zplugin` installer (`zr-fenestra-c110-loader.zplugin`, `zr-fenestra-c200-loader.zplugin`, `z9-fenestra-c532-loader.zplugin`, `z9-fenestra-c533-loader.zplugin`, or `z6iii-fenestra-c201-loader.zplugin`, touching only 2 × `128 KiB` NOR units), and records digests and headroom in `build.json`.

```sh
python fenestra.py card-loader --target z9-c533 --firmware inputs/z9-c533-main.bin --output build/z9-c533-loader
clang --target=aarch64-none-elf -c examples/card_payload/return.S -o build/return.o
llvm-objcopy -O binary -j .text build/return.o build/return.raw
python fenestra.py card-payload --image build/return.raw --output build/BOOT.BIN
```

## Fenestra Core and Thin Camera Ports (5-target shared card)

Build the universal Core once, then build each thin Port from its stock firmware image. All five supported targets share **one** byte-identical `FENESTRA/BOOT.BIN` alongside strict `8.3` per-firmware-tagged Port, flag, journal, and Virtual NVM paths:

```sh
python fenestra.py card-core --output build/fenestra-card-core
python fenestra.py card-port --target zr-c110 --firmware inputs/zr-c110-main.bin --core build/fenestra-card-core --output build/zr-c110-card
python fenestra.py card-port --target zr-c200 --firmware inputs/zr-c200-main.bin --core build/fenestra-card-core --output build/zr-c200-card
python fenestra.py card-port --target z9-c532 --firmware inputs/z9-c532-main.bin --core build/fenestra-card-core --output build/z9-c532-card
python fenestra.py card-port --target z9-c533 --firmware inputs/z9-c533-main.bin --core build/fenestra-card-core --output build/z9-c533-card
python fenestra.py card-port --target z63-c201 --firmware inputs/z63-c201-main.bin --core build/fenestra-card-core --output build/z63-c201-card
```

Merging onto one shared memory card (inserted into **slot 0 `"A:"`**, exFAT or FAT32):

```text
FENESTRA/
  BOOT.BIN                 # Universal FNB3+FPI1 PIE Core (467,288 B; 867 dynamic exports; <= 16 MiB DDR)
  INDEX.FXC                # Auto-generated validated module catalog cache ("FXIC" v2, 64 B hdr + 152 B entries)
  PORTS/
    P_606D61.BIN           # ZR C 1.10 thin PIE Port (21,328 B; 22 Core imports; 52 routes; 1,248 B veneer)
    P_3816AE.BIN           # ZR C 2.00 thin PIE Port (21,328 B; 22 Core imports; 52 routes; 1,248 B veneer)
    P_6380DE.BIN           # Z9 C 5.32 thin PIE Port (21,308 B; 22 Core imports; 52 routes; 1,248 B veneer)
    P_21EE53.BIN           # Z9 C 5.33 thin PIE Port (21,308 B; 22 Core imports; 52 routes; 1,248 B veneer)
    P_D78E4D.BIN           # Z6III C 2.01 thin PIE Port (21,328 B; 22 Core imports; 52 routes; 1,248 B veneer)
  B_<TAG6>.FLG             # Per-firmware startup flag (606D61 / 3816AE / 6380DE / 21EE53 / D78E4D)
  S_<TAG6>.0 / S_<TAG6>.1  # Per-firmware dual-slot startup journal
  NVM/<TAG6>/B_<XX>.0/.1   # Per-firmware Card-Backed Virtual NVM A/B CRC-32 shadow blocks
  LOADORD.TXT              # Optional explicit module load-order file
  <module>.wlm / .off      # Installed modules (enabled .wlm; disabled .wlm.disabled or FAT32 .off)
```

- Target-specific `.wlm` / `.nor` modules coexist with cross-camera portable EL0 SDK `.wlm` modules (`--portable`; keep stems `<= 8` chars for FAT32).
- On FAT32 cards where Nikon's driver rejects `.wlm.disabled` (`0x80001001`), disabled modules are transparently mapped to `<stem>.off` **strictly inside direct children of `A:\FENESTRA\`** across `enumerate`, `open`, `rename`, and `unlink`. Disabled `.off`/`.wlm.disabled` files trigger `0` file reads during activation discovery.
- If both `<id>.wlm` and `<id>.wlm.disabled` (or `<id>.off`) exist simultaneously in `A:\FENESTRA\`, both Module Manager and early-boot discovery isolate only that conflicting identity **regardless of directory enumeration order** and continue discovering all remaining valid modules.
- During build and `dist`, `validate_unique_firmware_tags()` rejects any colliding 24-bit `<TAG6>` across registered `targets/*.json` profiles.

## In-camera Safe Format card protection (media-cleanup mode)

Safe Format is a **Fenestra-preserving media-cleanup mode** — **not** a filesystem repair or partition formatter. All five Card Ports hook both stock `PrFILE2` format entrypoints (preimage-pinned in `host/inspect_card_format.py`):

| Target | Logical Format (`cmd 0x18`) | MBR + Partition Format (`cmd 0x1e`) | Allowed Media Dirs |
| --- | --- | --- | --- |
| `zr-c110` | `0x402e91e8` | `0x402edf40` | `DCIM`, `CLIPDATA`, `MISC` |
| `zr-c200` | `0x402e92d8` | `0x402ee030` | `DCIM`, `CLIPDATA`, `MISC` |
| `z9-c532` | `0x402dd304` | `0x402e19ac` | `DCIM`, `MISC` |
| `z9-c533` | `0x402dd304` | `0x402e19ac` | `DCIM`, `MISC` |
| `z63-c201` | `0x402e6b8c` | `0x402eb784` | `DCIM`, `MISC` |

- **Activation & fail-closed probe (`src/card_safe_format.c`):** intercepts whenever the target drive is slot 0 (`"A:"`) and `Safe format` is `On` (default `On`). Stock pass-through is allowed **only** when `dir_open("A:\\FENESTRA")` returns explicit `FX_SAFE_FORMAT_MISSING` (`0x80000010`); any other error fails closed without running destructive stock format.
- **Behavior when intercepted:** iteratively clears files and subdirectories (clearing FAT `ATTR_READ_ONLY` `0x01` via pinned `setattr` and restoring attributes on failed `unlink`) inside the target's allowed media folders while holding at most one directory FCB open, enforces an explicit deny list for `A:\FENESTRA`, `A:\SAPPLED.BIN`, `..` traversal, and non-media paths, ensures `A:\DCIM` exists (`mkdir` + verified open/close), and returns `0` (`OK`).
- **Storage profile & narrow PrFILE2 boundary:** prefers strict ASCII 8.3 SFNs and otherwise decodes full 255-code-unit UTF-16LE LFNs (`FX_SAFE_FORMAT_MAX_DEPTH = 32`, `NAME_MAX = 768`, `PATH_MAX = 1024`, `SafeFormatWork <= 64 KiB`, `SCAN_LIMIT = 65536`, `OP_LIMIT = 1048576`) as 1-byte ASCII/Latin-1, failing closed (`FX_SAFE_FORMAT_ERROR`) on any code unit `> 0xFF` (including CJK, emoji, or surrogates) without falling back to stock format.
- **True format pass-through:** slot 1 (`"B:"`), switching `Safe format` to `Off`, or cards verified absent of `A:\FENESTRA\` pass straight through to stock format. Low-level PC formatting or separate NVMe erase paths sit outside this hook; end-to-end camera menu format flows require physical hardware qualification (`physical_qualified: false`).

## Latched `DataService` NVM Guard & Card-Backed Virtual NVM

To prevent module-driven writes to Nikon's persistent `DataService` groups from flushing into internal camera Flash and looping the next boot — while preserving settings across Fenestra-enabled reboots — all five Card Ports hook all **five** low-level internal-NVM primitives (preimage-pinned and cross-checked against each firmware's block table in `host/inspect_nvm_guard.py`, and protected in `FxNorCpuNativeProfile.protected_ranges`):

| Target | `write_schema` / `read_schema` | `write_block` / `read_block` | `erase_block` | Block table (`count`) | Guarded `DataService` block IDs |
| --- | --- | --- | --- | --- | --- |
| `zr-c110` | `0x40f82b60` / `0x40f82a78` | `0x40f82168` / `0x40f8283c` | `0x40f82c34` | `0x442e69f8` (`0x7b` = 123) | 11 IDs (`0x03,0x08,0x0e,0x0f,0x10,0x11,0x12,0x4e,0x51,0x57,0x59`) |
| `zr-c200` | `0x40f84278` / `0x40f84190` | `0x40f83880` / `0x40f83f54` | `0x40f8434c` | `0x442f22a8` (`0x7b` = 123) | 11 IDs (`0x03,0x08,0x0e,0x0f,0x10,0x11,0x12,0x4e,0x51,0x57,0x59`) |
| `z9-c532` | `0x40d7173c` / `0x40d71654` | `0x40d71268` / `0x40d71418` | `0x40d71810` | `0x433ba1c8` (`0x7b` = 123) | 9 IDs (`0x07,0x0d,0x0e,0x0f,0x10,0x11,0x4b,0x4f,0x53`) |
| `z9-c533` | `0x40d7173c` / `0x40d71654` | `0x40d71268` / `0x40d71418` | `0x40d71810` | `0x433ba1c8` (`0x7b` = 123) | 9 IDs (`0x07,0x0d,0x0e,0x0f,0x10,0x11,0x4b,0x4f,0x53`) |
| `z63-c201` | `0x40d72e14` / `0x40d72d30` | `0x40d7294c` / `0x40d72b00` | `0x40d72ee4` | `0x440be158` (`0x85` = 133) | 11 IDs (`0x07,0x0d,0x0e,0x0f,0x10,0x11,0x4c,0x4f,0x54,0x56,0x58`) |

- **Monotonic boot latch & pre-scanned Virtual NVM (`src/nvm_guard.c`, `src/nvm_virtual.c`):** `fx_port_nvm_guard_latch()` latches monotonically (`release` + `dmb ish`) strictly before the first enabled compatible `.wlm` begins loading and is never cleared before power-off. `fx_nvm_virtual_activate()` pre-scans `<boot_drive>:\FENESTRA\NVM\<TAG6>\` once (`0` `FXCHK.0` probe writes, `0` blind FAT opens for absent slots), loads valid 72-byte `FNVM` A/B CRC-32 records (bound to full `target_sha256` with monotonic `generation` and `ERASED` tombstone support), and replays them into verified `PreparePhase` DDR buffers (`AT S1E1W` checked).
- **Hook-safe Shadow Cache & shutdown flush:** Masked writes/erases update only the lock-protected in-RAM Shadow Cache (`O(1)` `memcpy`, zero card I/O in hooks) and return `1`; masked reads run stock read first and overlay cached bytes (or return `0` on `ERASED`). The worker flushes dirty blocks after a `300 ms` debounce and synchronously while `FX_SD_CLEANUP` is open during shutdown; card failures degrade cleanly to `Volatile` while internal Flash remains protected.
- **UI indicator & stock pass-through:** All five Card Ports expose `Settings` (`Virtual` / `Volatile` / `Clearing` / `Cleared` / `Normal`) and `Clear virtual NVM`. When no enabled compatible `.wlm` loads (`Enable: Off`, `Safe mode`, or all modules disabled), `nvm_guard_latched` stays `0` and stock internal NVM executes unmodified.

## `FxCorePort v4` (`144 B`) semantic ABI decoupling

**`FxCorePort v4`** (`sizeof(FxCorePort) == FX_CORE_PORT_HEADER_BYTES == 144`, `FX_CORE_PORT_MAGIC = 0x31504e46` ASCII `"FNP1"`, `FX_CORE_PORT_ABI = 4`, `include/fenestra_core_port.h`) combines a thin pure-data PIE DDR Port binary (`<= 24 KiB`, `<= 25` Core IAT imports, `0` Core C functions), an immutable `FxPortServicesV4` (`264 B`) bundle (`FxPortHal`, `FxPortBoardProfile`, `FxPortAboutInfo`, `FxPortInstallSpec`, `FxPortSafeFormatSpec`, `FxPortNvmSpec`, `FxPortNorBoardSpec`, `FxPortObservationProfile`), a canonical 25-word (`100 B`) semantic `"FXPORT-ABI-v4:"` SHA-256 digest (`fx_core_port_abi_digest()`, `29107a6f00b285b5c412e02740a1e482e1f20909751a599a98a1414c836d1bba`), whole-image IEEE CRC-32 validation (`fx_core_port_validate()`), and a runtime-resolved 64-bit truncated `SHA-256("FXSYM:" + name)[0..8)` Core IAT (`fx_core_port_resolve_iat()`), while all mutable Core runtime structures live inside Core-allocated opaque `FxCoreRuntime`.

### `FNP1` (`FxCorePort`) Binary Header Layout (`144 B`, little-endian)

| Offset | Bytes | Type | Field | Semantics |
| ---: | ---: | --- | --- | --- |
| `+0` | `4` | `uint32_t` | `magic` | `FX_CORE_PORT_MAGIC` (`0x31504e46`, ASCII `"FNP1"`) |
| `+4` | `4` | `uint32_t` | `abi` | `FX_CORE_PORT_ABI` (`4`) |
| `+8` | `4` | `uint32_t` | `header_bytes` | `FX_CORE_PORT_HEADER_BYTES` (`144`) |
| `+12` | `4` | `uint32_t` | `crc32` | IEEE 802.3 CRC-32 over `[0, 12)` + `[16, file_bytes)` (`fx_core_port_crc32()`) |
| `+16` | `32` | `uint8_t[32]` | `application` | Exact stock `MAIN`/`EG` SHA-256 required by this Port |
| `+48` | `32` | `uint8_t[32]` | `core_abi` | Canonical `"FXPORT-ABI-v4:"` SHA-256 digest (`fx_core_port_abi_digest()`) |
| `+80` | `4` | `uint32_t` | `rx_bytes` | Read-only executable prefix length `[0, rx_bytes)` (4 KiB-aligned) |
| `+84` | `4` | `uint32_t` | `rw_file_bytes` | Initialized `.data` length `[rx_bytes, rx_bytes + rw_file_bytes)` |
| `+88` | `4` | `uint32_t` | `rw_mem_bytes` | Total `.data + .bss` RW length in DDR |
| `+92` | `4` | `uint32_t` | `reloc_offset` | File offset of compact 32-bit `R_AARCH64_RELATIVE` table |
| `+96` | `4` | `uint32_t` | `reloc_count` | Number of 32-bit relative relocation offsets |
| `+100` | `4` | `uint32_t` | `core_import_count` | Number of sorted 64-bit Core IAT imports (`<= 25` ratified) |
| `+104` | `4` | `uint32_t` | `core_import_hashes_offset` | File offset of sorted `uint64_t[core_import_count]` `SHA-256("FXSYM:"+name)[0..8)` table |
| `+108` | `4` | `uint32_t` | `core_iat_offset` | RW offset of runtime-populated `const void *[core_import_count]` IAT slots |
| `+112` | `8` | `uint64_t` | `install` | PIE-relocated Port `install()` entry pointer |
| `+120` | `8` | `uint64_t` | `attach` | PIE-relocated Port `attach()` entry pointer |
| `+128` | `8` | `uint64_t` | `dispatch` | PIE-relocated Port `dispatch()` entry pointer |
| `+136` | `8` | `uint64_t` | `services` | PIE-relocated pointer to immutable `const FxPortServicesV4` locked inside `[144, rx_bytes)` |

Updating `BOOT.BIN` for Core bugfixes, performance improvements, 4-tier lifecycle upgrades, or additive exports requires **zero Port rebuilds** and **zero NOR re-flashes** as long as `core_abi_sha256` and required exports match; Port-only updates likewise require no `BOOT.BIN` change.

## About Menu & Optional Easter Egg ABI (`include/fenestra_about.h`)

All five targets render an identical 7-row `About` menu (`FX_NATIVE_ABOUT_PAGE = 0x7002`, reader `FX_NATIVE_ABOUT_READER_PAGE = 0x7003`) driven by Core from `include/fenestra_about.h` and each Port's immutable `FxPortBoardProfile.about` (`FxPortAboutInfo`):

- **Identity & Limits:** `FX_ABOUT_VERSION_STRING = "1.0.0"`, `FX_ABOUT_FENESTRA_AUTHOR = "R3tr0ooo"`, `FX_ABOUT_FENESTRA_CONTRIBUTORS = FX_ABOUT_FENESTRA_AUTHOR`, `FX_ABOUT_FENESTRA_AUTHOR_FULL = "R3tr0ooo & Fenestra Contributors"`, `FX_ABOUT_FENESTRA_COPYRIGHT = "Copyright (c) 2026 R3tr0ooo and the Fenestra contributors"`, `FX_ABOUT_PORT_DEFAULT_COPYRIGHT = "Copyright (c) 2026 R3tr0ooo"`, `FX_ABOUT_TEXT_COUNT = 12`, `FX_ABOUT_ROW_COUNT = 7`, `FX_ABOUT_HISTORY_MAX = 16`, `FX_ABOUT_DOC_BYTES = 1792`, `FX_ABOUT_LOGO_SIZE = 16`, `FX_ABOUT_LOGO_DATA_BYTES = sizeof(FxSceneImage) + 16 * 16 * 4` (`1,048 B`).
- **Widget & Display Object IDs:** `FX_ABOUT_ROW_FENESTRA` (`0x7fe0`, alias `FX_ABOUT_ROW_OVERVIEW`), `FX_ABOUT_ROW_FENESTRA_CONTRIBUTORS` (`0x7fe1`, alias `FX_ABOUT_ROW_FENESTRA_AUTHOR`), `FX_ABOUT_ROW_PORT` (`0x7fe2`, alias `FX_ABOUT_ROW_VERSION`), `FX_ABOUT_ROW_PORT_CONTRIBUTORS` (`0x7fe3`, alias `FX_ABOUT_ROW_PORT_AUTHOR`), `FX_ABOUT_ROW_LICENSE` (`0x7fe4`), `FX_ABOUT_ROW_CREDITS` (`0x7fe5`), `FX_ABOUT_ROW_BACK` (`0x7fe6`), `FX_ABOUT_READER_PREV` (`0x7fe7`), `FX_ABOUT_READER_NEXT` (`0x7fe8`), `FX_ABOUT_LOGO_OBJ` (`0x7fd0`), `FX_ABOUT_EGG_OBJ` (`0x7fd1`).
- **Document Kinds:** `FX_ABOUT_DOC_FENESTRA` (`0`, alias `FX_ABOUT_DOC_OVERVIEW`), `FX_ABOUT_DOC_PORT` (`1`, alias `FX_ABOUT_DOC_VERSION`), `FX_ABOUT_DOC_LICENSE` (`2`), `FX_ABOUT_DOC_CREDITS` (`3`), `FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS` (`4`), `FX_ABOUT_DOC_PORT_CONTRIBUTORS` (`5`), `FX_ABOUT_DOC_EASTER_EGG` (`6`, alias `FX_ABOUT_DOC_MORE`), `FX_ABOUT_DOC_COUNT` (`7`).
- **Contributors Summary & Optional Easter Egg Dispatch (`fx_about_easter_egg_active()`):** Both `Fenestra Contributors` (`0x7fe1`) and `Port Contributors` (`0x7fe3`) are always enterable (`0x7002 -> 0x7003`). Contributor strings accept comma-, semicolon-, or newline-delimited lists: a single contributor renders verbatim (e.g. `R3tr0ooo`), while multiple contributors condense on the menu row to `<first> et al.`. When an active `FxAboutEasterEgg` (non-empty `body`, non-NULL `on_open`, or non-NULL `scene`) is registered, entering the row opens the easter egg; when `NULL` or empty (the default), entering opens the full paged Contributors list (`FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS` / `FX_ABOUT_DOC_PORT_CONTRIBUTORS`).

### `FxAboutEasterEgg` (`56 B`) and `FxPortAboutInfo` (`48 B`) Binary Layouts

| Struct | Offset | Bytes | Type | Field |
| --- | ---: | ---: | --- | --- |
| `FxAboutEasterEgg` (`56 B`) | `+0` | `8` | `const char *` | `title` |
| `FxAboutEasterEgg` | `+8` | `8` | `const char *` | `body` |
| `FxAboutEasterEgg` | `+16` | `4` | `uint32_t` | `body_bytes` |
| `FxAboutEasterEgg` | `+20` | `4` | `uint32_t` | `reserved` (`0`) |
| `FxAboutEasterEgg` | `+24` | `8` | `void (*)(void *)` | `on_open` |
| `FxAboutEasterEgg` | `+32` | `8` | `void (*)(void *)` | `on_close` |
| `FxAboutEasterEgg` | `+40` | `8` | `void *` | `ctx` |
| `FxAboutEasterEgg` | `+48` | `8` | `const FxDemoScene *` | `scene` |
| `FxPortAboutInfo` (`48 B`) | `+0` | `8` | `const char *` | `port_version` |
| `FxPortAboutInfo` | `+8` | `8` | `const char *` | `port_author` |
| `FxPortAboutInfo` | `+16` | `8` | `const char *` | `port_copyright` |
| `FxPortAboutInfo` | `+24` | `8` | `const char *` | `port_tag` |
| `FxPortAboutInfo` | `+32` | `4` | `uint32_t` | `route_count` |
| `FxPortAboutInfo` | `+36` | `4` | `uint32_t` | `reserved` (`0`) |
| `FxPortAboutInfo` | `+40` | `8` | `const FxAboutEasterEgg *` | `easter_egg` (`NULL` by default) |

Device boot, normal shutdown, Safe Format, decoupled `USB Debug`, `DataService` NVM guard, and multicore publication remain **`physical_qualified: false`** pending physical camera qualification.
