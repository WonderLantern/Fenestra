# Module development

## Create a module

Start with `examples/hello/module.c`. It creates a native `PAGE` and `ACTION` and receives input through the shared event queue. `modules/demo/sdk.c` demonstrates display binding, capability queries, pages, foreground focus, and batched animation frames.

Sources (`.c`, freestanding C++17 `.cpp`/`.cc` with `extern "C"` entrypoints, and `.S`/`.s` AArch64 assembly), additional translation units (`--source`), SIMD-isolated translation units (`--simd-source`), static archives (`--library`), extra headers (`--include-dir`), and `--output-dir` may live either inside `modules/<name>/` / `examples/<name>/` or in an external project directory. In-tree `python fenestra.py module`, `python host/build_sdk_module.py`, and the exported standalone SDK `python build_module.py` all execute the same module builder and accept the exact same CLI flags and `--overwrite`.

The standalone firmware-free SDK exported via `python fenestra.py export-sdk --output build/sdk` ships **64** curated public headers (`PUBLIC_SDK_HEADERS` in `host/export_sdk.py`, including `include/fenestra_module_lifecycle.h` and `include/fenestra_version.h`) and **10** optional module-side C libraries (compiled directly into `.wlm` modules without enlarging `BOOT.BIN`):

| Exported Library Source | Paired Header(s) | Purpose |
| --- | --- | --- |
| `src/memory.c` | `fenestra_memory.h` | Freestanding `fx_memcpy`/`fx_memmove`/`fx_memset`/`fx_memcmp` + `fx_ram_*` helpers |
| `src/sha256.c` | `fenestra_sha256.h`, `fenestra.h` | Incremental `fx_sha256_init/update/final` and one-shot `fx_sha256` |
| `src/stream.c` | `fenestra_stream.h`, `fenestra_time.h` | SPSC lock-free `FxStream` ring (`192 B` cache-line-split header) & bounded cross-EL APIs |
| `src/audio.c` | `fenestra_audio.h` | Module-side PCM audio provider (`S16`/`S24`/`S32`/`F32`) |
| `src/frame_broker.c` | `fenestra_frame_broker.h` | Zero-copy multi-consumer `FxFrameBroker` v2 (`64` slots / `16` consumers / `32` leases) |
| `src/hud.c` | `fenestra_hud.h`, `fenestra_scene.h` | Interactive shooting HUD layout & touch/dial input (`128` widgets, `8` layers, `256` bins) |
| `src/overlay_ranges.c` | `fenestra_overlay_ranges.h` | `FNR1` (32-bit) & `FNR2` (64-bit) multi-version range substitution reader |
| `src/capture_profile.c` | `fenestra_capture.h` | Standalone capture geometry & raw-bandwidth validator (NOT compiled into Core `BOOT.BIN`) |
| `src/records.c` | `fenestra_records.h` | Bounded declarative byte-record patch interpreter (`FX_RECORD_BYTES`, `FX_RECORD_EDITS`) |
| `src/video_configuration.c` | `fenestra_video_configuration.h` | Generalized `camera.video.configuration` validator (`7` codecs, `<= 64` modes) |

The packer handles `SHT_RELR` packed relocations, `PT_GNU_RELRO` read-only data promotion, `.init_array` constructors (`FX_MODULE_HEADER_FLAG_INIT_ARRAY`, up to `1024` constructors, native resident `entry_abi == 2` only), full 32-bit `--required` capability masks (including `FX_SDK_SIMD = 0x400000` plus future reserved extension bits `FX_SDK_ACCELERATOR` bit 23 and `FX_SDK_SUBSTITUTION` bit 24 declared in internal `include/fenestra_extension_services.h`, not in the 64-header standalone SDK), `--optimize {2,s,z}`, scheduling hints (`--period-ms 8..5000`, `--budget-ms 10..2000`), and declarative 4-tier lifecycles (`--lifecycle-tier {resident,oneshot,on-demand,dormant}` + `--trigger-mask`). Module outputs build in a sibling staging directory and publish atomically only after packaging, preflight validation (across all five registered targets for `--portable`), and `module.json` succeed. See [SDK, Core, and ABI compatibility policy](compatibility.md) for the formal `1.x` compatibility contract and `FX_SDK_VERSION_AT_LEAST`.

```sh
python host/build_sdk_module.py examples/hello/module.c --id hello --portable --output-dir build/hello-portable
python host/build_sdk_module.py examples/hello/module.c --id hello --target zr-c110 --output-dir build/hello-zr-c110
python host/build_sdk_module.py examples/hello/module.c --id hello --target zr-c200 --output-dir build/hello-zr-c200
python host/build_sdk_module.py examples/hello/module.c --id hello --target z9-c532 --output-dir build/hello-z9-c532
python host/build_sdk_module.py examples/hello/module.c --id hello --target z9-c533 --output-dir build/hello-z9-c533
python host/build_sdk_module.py examples/hello/module.c --id hello --target z63-c201 --output-dir build/hello-z63-c201
python host/build_sdk_module.py modules/demo/sdk.c --id demo --portable --lifecycle-tier on-demand --trigger-mask menu-open --output-dir build/demo-od
```

- **External `.nor` overlays:** pass `--nor <relpath.nor>` (repeatable; optional `--nor-pin <local.nor>` and `--nor-optional`) on target-pinned modules — or on `--portable` modules paired with a multi-target FNOR v2 `.nor` file — or build a zero-polling `.nor`-carrier `.wlm` via `python fenestra.py nor-module --target <target> --nor <relpath.nor> [--pin <local.nor>] [--optional] [--lifecycle-tier oneshot] --output <out.wlm>`.
- **Optional FP/NEON isolation (`FX_SDK_SIMD = 0x400000`):** pass `--simd` if the entire module requires FP/NEON, or pass `--optional 0x400000 --simd-source <file.c>` so only the specified `.c`/`.cpp` SIMD kernels drop `-mgeneral-regs-only` while entry/runtime code and `src/memory.c` stay scalar and check `FX_SDK_SIMD` at runtime before calling into the SIMD unit.
- **Freestanding C++17 modules:** pass `.cpp`/`.cc` files directly to `host/build_sdk_module.py` or via `--source`. Declare `extern "C" int fenestra_module_entry(const FxModuleServices *base)` (or `fenestra_native_entry` for `--native`), compile without exceptions/RTTI (`-fno-exceptions -fno-rtti`), and include any of the 64 public C headers (guarded for C++17 consumption).

## Choosing a 4-tier lifecycle (`--lifecycle-tier`) & early-vs-deferred boot barrier

To keep multi-module cards (`N = 14..31`) fast and within camera RAM and `PrFILE2` 30-FCB budgets, pick the lightest lifecycle tier that fits your module (`include/fenestra_module_lifecycle.h`):

| Constant / Value | CLI Flag | When to Use | Boot & RAM Footprint |
| --- | --- | --- | --- |
| `FX_MODULE_TIER_RESIDENT` (`0`, default) | `--lifecycle-tier resident` | Background daemons, continuous hooks, always-on services | Loaded at boot; EL0 uses `<= 64 KiB` live-image page tables + `32 KiB` default (`16 KiB` min) EL1 stack; sending `FX_LIFE_FINISH` reclaims 100% EL0 RAM via the reusable worker pool |
| `FX_MODULE_TIER_ONESHOT` (`1`) | `--lifecycle-tier oneshot` | Pure `.nor` carriers, one-time configuration/init modules | Runs once at boot then reclaims (`0 B` steady EL0 RAM / `0` dedicated tasks; EL1 `oneshot` reclaims **only** when `fx_resident_reclaim_eligible()` mechanically verifies zero hooks/callbacks/extensions/UI/bindings) |
| `FX_MODULE_TIER_ON_DEMAND` (`2`) | `--lifecycle-tier on-demand --trigger-mask <triggers>` | Interactive tools, menu utilities, USB-only analyzers | **`0 B` module RAM at cold boot** (compact `<= 256 B` stub; `0` `.wlm` opens on `INDEX.FXC` hit); launched onto the reusable 8-slot worker pool on triggers and reclaimed back to `0 B` on trigger leave |
| `FX_MODULE_TIER_DORMANT` (`3`) | `--lifecycle-tier dormant` | Staged/inactive packages kept on card for manual use | Skipped at boot (`0` reads on `INDEX.FXC` hit, `0 B` RAM, `0` tasks) |

### Declarative trigger mask constants (`--trigger-mask`)

`--trigger-mask` is valid only with `--lifecycle-tier on-demand` (comma-separated names or hex `0x01..0x1f`; if omitted with `on-demand`, runtime defaults to `FX_TRIGGER_MENU_OPEN`):

| Constant | Bit / Mask | CLI Name | Meaning |
| --- | --- | --- | --- |
| `FX_TRIGGER_MENU_OPEN` | `1u << 0` (`0x01`) | `menu-open` | Launch when user opens Fenestra / WonderLantern menu |
| `FX_TRIGGER_PHOTO_MODE` | `1u << 1` (`0x02`) | `photo-mode` | Launch when entering still photography mode |
| `FX_TRIGGER_VIDEO_MODE` | `1u << 2` (`0x04`) | `video-mode` | Launch when entering video recording mode |
| `FX_TRIGGER_USB_CONNECTED` | `1u << 3` (`0x08`) | `usb-connected` | Launch when USB session connects |
| `FX_TRIGGER_LIVE_VIEW` | `1u << 4` (`0x10`) | `live-view` | Launch during active live view |
| `FX_TRIGGER_KNOWN_MASK` | `0x1f` | — | Validated known trigger bitmask |

### Tiered boot barrier classification (`FX_INDEX_CACHE_FLAG_EARLY`)

Core classifies every active module mechanically via `fx_module_classify_boot_flags()`:
- **Phase A (Early — blocks Nikon `Sysc` boot barrier before `boot_settled = 1`):** modules with `entry_abi == FX_MODULE_ENTRY_NATIVE` (`v4` EL1 native), `((required | optional) & FX_SDK_NATIVE) != 0`, or an `FX_SEG_NOR_DECL` (`FND1`) external `.nor` declaration segment.
- **Phase B (Deferred — runs asynchronously on the loader task after `boot_settled = 1`):** ordinary EL0 service-ABI modules (`FX_MODULE_ENTRY_SERVICES`) without `FX_SDK_NATIVE` or `.nor` declarations.
- **Zero-Early Instant Release:** when a card contains `early_modules == 0`, Core releases `boot_settled = 1` immediately (so camera boot completes without waiting on deferred EL0 loads), while strictly arming `B_<TAG6>.FLG` (`fx_startup_arm()`) and latching Virtual NVM (`fx_port_nvm_guard_latch()`) before any deferred module executes. Already-running Phase A / Phase B modules appear immediately in WonderLantern (`0x7001`) even while Phase B continues streaming remaining modules, whereas Module Manager (`0x704a`) stays frozen until Phase B completes (`s->phase == 2`).

## Complete Module Builder & Packer CLI Reference

### `fenestra.py module` / `host/build_sdk_module.py` (and exported SDK `build_module.py`)

| Flag | Description |
| --- | --- |
| `source` *(positional)* | Primary C / C++17 / AArch64 assembly source file |
| `--id <id>` | Required package stem (`<= 31` chars `[a-z0-9_-]`, `<= 8` recommended for FAT32; rejects Windows reserved names) |
| `--target <target>` | Pin to one registered target (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) |
| `--portable` | Build cross-camera target-independent EL0 SDK `.wlm` (`FX_MODULE_PORTABLE_IDENTITY_INIT`) |
| `--output-dir <dir>` | Destination directory (atomic sibling staging; fails if exists unless `--overwrite`) |
| `--overwrite` | Atomically replace an existing output directory (refuses dereferencing symlinks/junctions) |
| `--native` | Emit `v4` EL1 native resident `.wlm` (`entry_abi = 2`, `fenestra_native_entry`; incompatible with `--portable`) |
| `--source <file>` | Repeatable additional scalar `.c`/`.cpp`/`.cc`/`.S`/`.s` translation unit |
| `--simd` | Enable FP/NEON across the whole module and set `FX_SDK_SIMD` (`0x400000`) in `--required` |
| `--simd-source <file>` | Repeatable isolated `.c`/`.cpp` unit compiled with FP/NEON while entry/support stay `-mgeneral-regs-only` (pair with `--optional 0x400000`) |
| `--library <archive.a>` | Repeatable static archive linked with `--start-group ... --end-group` |
| `--include-dir <dir>` | Repeatable extra header include directory |
| `--required <mask>` | Required 32-bit capability mask (decimal or hex, e.g. `0x110000` for `FX_SDK_QUERY \| FX_SDK_MENU`) |
| `--optional <mask>` | Advisory 64-bit optional capability mask (stored at header `+128`, e.g. `0x400000` for optional `FX_SDK_SIMD`) |
| `--optimize {2,s,z}` | Compiler optimization level (`-O2`, `-Os`, `-Oz`) |
| `--debug` | Retain unstripped debug ELF (`module.elf`) alongside `.wlm` for `host/symbolize_module.py` |
| `--no-werror` | Downgrade compiler warnings from `-Werror` during local prototyping |
| `--clang <path>` / `--lld <path>` | Override `clang` or `ld.lld` executable path |
| `--timeout <sec>` | Subprocess compile/link timeout in seconds |
| `--native-stack-bytes <N>` | Emit `v3` header with custom EL1 service-dispatch stack (`16,384..8,388,608 B`, 4 KiB-aligned; default `32,768`) |
| `--user-stack-bytes <N>` | Emit `v3` header with custom EL0 user stack (`4,096..8,388,608 B`, 4 KiB-aligned; default `65,536`) |
| `--period-ms <ms>` | Advisory cooperative schedule period (`8..5000`, sets `FX_MODULE_HEADER_FLAG_SCHEDULE`) |
| `--budget-ms <ms>` | Advisory per-tick execution budget (`10..2000`, sets `FX_MODULE_HEADER_FLAG_SCHEDULE`) |
| `--lifecycle-tier {resident,oneshot,on-demand,dormant}` | Declarative 4-tier lifecycle (`FX_MODULE_HEADER_FLAG_LIFECYCLE`, header `+160`) |
| `--trigger-mask <mask>` | Trigger mask for `--lifecycle-tier on-demand` (`menu-open,photo-mode,video-mode,usb-connected,live-view` or hex) |
| `--nor <relpath.nor>` | Repeatable external `.nor` overlay path relative to `A:\FENESTRA\` (emits `FND1` `FX_SEG_NOR_DECL` segment) |
| `--nor-pin <local.nor>` | Repeatable local `.nor` file whose SHA-256 is pinned into the corresponding `FND1` entry (`FX_NOR_DECL_HAS_SHA256`) |
| `--nor-optional` | Mark declared `.nor` overlays `FX_NOR_DECL_OPTIONAL` (skip silently if absent on card) |
| `--emit-manifest` | Emit `fenestra.module-manifest/v1` JSON alongside `.wlm` and `module.json` |
| `--feature-id <id>` | Logical feature identifier for manifest (defaults to `--id`; must start with alphanumeric) |
| `--version <semver>` | Semantic module version string recorded in manifest (e.g. `1.0.0`) |
| `--provides <cap>` | Repeatable logical capability provided by this module |
| `--requires <cap>` | Repeatable required logical dependency for `fenestra.py manifest` resolution |
| `--conflicts <cap>` | Repeatable conflicting feature/capability ID |
| `--sdk-min <ver>` / `--sdk-max <ver>` | Half-open compatible Fenestra SDK version interval `[sdk_min, sdk_max)` recorded in manifest (`--sdk-min` inclusive, `--sdk-max` **exclusive**; `sdk_min >= sdk_max` is rejected) |

### `host/pack_module.py` (low-level ELF-to-`.wlm` packer)

Usage: `python host/pack_module.py [options] <elf> <output>` (required positional `elf` pre-linked AArch64 PIE ELF and `output` `.wlm` path):
- `--target {zr-c110,zr-c200,z9-c532,z9-c533,z63-c201}` or `--portable`: select target `module_identity` (`PORTABLE_MODULE_IDENTITY` for `--portable`).
- `--firmware-sha256 <hex>`: optional verification pin checked for exact equality against the selected `--target` / `--portable` identity (mismatches error out).
- `--entry-abi {legacy,services,native}` (default `legacy`), `--capabilities <mask>`, `--native-stack-bytes <N>`, `--user-stack-bytes <N>`, `--period-ms <ms>`, `--budget-ms <ms>`, `--lifecycle-tier {resident,oneshot,on-demand,dormant}`, `--trigger-mask <mask>`, `--nor <spec>`.

### `host/symbolize_module.py` (offline module fault symbolizer)

Resolves a fault PC (`elr` from `FX_PTP_DIAGNOSTICS`) against a debug ELF built with `--debug`: `--elf <module.elf>`, `--base <load_va>`, `--pc <fault_pc>`, `--timeout <sec>`.

## Entry contract

```c
int fenestra_module_entry(const FxModuleServices *base);
```

The entry is invoked repeatedly during the module's lifetime. Use static storage for state that must survive calls. Check `base`, `bytes`, `service_abi`, and required capabilities before accessing services.

1. Query capabilities and request named bindings (`fx_sdk_submit`), then return.
2. On the next entry, call `fx_sdk_take` to retrieve the matching sequence's reply.
3. Create the module page and controls, completing each request before submitting the next.
4. Retrieve input with `fx_sdk_events`, or yield through scheduling/wait services.
5. Declare `FX_MODULE_APP`, `FX_MODULE_EXTENSION`, or `FX_MODULE_SERVICE` through `FX_S_LIFECYCLE`, and emit `FX_LIFE_FINISH` when finished so the reusable worker pool reclaims 100% of module RAM.

`FX_OK` from `fx_sdk_submit` means local submission succeeded; inspect the reply's `result`. On `FX_BUSY`, retain state and retry later without duplicating non-idempotent work.

## Named interfaces, UI, and zero-copy pipelines

- Open named interfaces with `fx_sdk_open(&client, api, "camera.display.scene", 1)` and check descriptor kind/version/ABI before use.
- Submit unified `672 B` `FxUiControl` objects (`FX_UI_CONTROL_ABI = 2`) with stable control IDs, parents, and revisions. Check control revision after rebuilding controls and track focus epochs so expensive drawing stops when not foreground.
- Use `fenestra_ui_list_sdk.h` for large paged selections and `core.ui.document/v1` (growable up to `4 MiB`) for long text.
- For high-rate producer/consumer pipelines (frame analysis, HUD overlays, recorders), link `src/frame_broker.c` (`FxFrameBroker` v2, `FX_FRAME_BROKER_ABI = 2`) and/or `src/stream.c` (`FxStream`) directly in your module — zero Core arena overhead. See [Generic module services](module-services.md).

## Large modules, stacks, and memory

Format/parser ceilings (`include/fenestra_module.h`) accept packages up to `64 MiB` (`FX_NATIVE_MODULE_PACKAGE_LIMIT`), loaded images up to `64 MiB` (`FX_MODULE_MEMORY_LIMIT`, EL0) or `128 MiB` (`FX_RESIDENT_IMAGE_LIMIT`, EL1 `v4`), `64` segments (`FX_MODULE_SEGMENTS`), and `262,144` strictly ascending relocations (`FX_MODULE_RELOCATIONS`). Practical size remains bounded by free camera RAM.

Request a v3 package when custom stack sizes are needed:

```sh
python host/build_sdk_module.py examples/hello/module.c --id hello --target zr-c200 \
  --native-stack-bytes 32768 --user-stack-bytes 65536 --output-dir build/hello-v3
```

Native EL1 service-dispatch stacks default to **`32 KiB`** (`FX_MODULE_NATIVE_STACK_DEFAULT`) and accept `16 KiB..8 MiB` (`FX_MODULE_NATIVE_STACK_COMPACT_MIN = 16384`, 4 KiB-aligned, with an unmapped 4 KiB guard page separating `user_tables` and `native_stack`); EL0 user stacks default to `64 KiB` (`FX_MODULE_STACK_DEFAULT`) and accept `4 KiB..8 MiB` (`FX_MODULE_USER_STACK_MIN` .. `FX_MODULE_STACK_MAX`). `v4` native resident packages must leave both stack fields `0`.

## Module manifests and multi-camera card resolution

Use `fenestra.module-manifest/v1` (`host/module_manifest.py`, `include/fenestra_manifest.h`) to decouple a cross-camera logical `feature_id` from flat on-card `package_id` stems and validate dependencies, conflicts, `.nor` overlays, and SDK versions offline:

```sh
python host/build_sdk_module.py examples/hello/module.c --id hello --portable \
  --feature-id com.example.hello --version 1.0.0 \
  --provides example.hello.v1 --emit-manifest --output-dir build/hello-portable
python fenestra.py manifest build/manifests --target zr-c200 --card-dir build/card/FENESTRA --sdk-version 1.0.0
```

## Distribution

Copy `build/<name>/<id>.wlm` to `A:\FENESTRA\` on slot 0 (`"A:"`). IDs are at most 31 characters (`[a-z0-9_-]`), exclude Windows reserved device names (`con`, `prn`, `aux`, `nul`, `com1`–`com9`, `lpt1`–`lpt9`), and should be `<= 8` characters on FAT32 cards. Optional `A:\FENESTRA\LOADORD.TXT` specifies deterministic activation priority ahead of alphabetical order.

**Do not rely on internal Nikon NVM to persist module-driven settings:** across all five Card Ports (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`), Fenestra monotonically latches `fx_port_nvm_guard_latch()` before the first enabled compatible `.wlm` loads, suppressing internal-Flash writes/erases to Nikon `DataService` blocks and redirecting them into `A:\FENESTRA\NVM\<TAG6>\`. Modules should still persist module-owned configuration on the memory card and re-apply extension-backed modes cleanly on boot.

## Testing

Validate package format, target identity, lifecycle tier transitions, input handling, resource exhaustion, and shutdown quiescence offline (`physical_qualified: false` until verified on target camera hardware).
