# Module development

## Create a module

Start with `examples/hello/module.c`. It creates a native `PAGE` and `ACTION` and receives input through the shared event queue. `modules/demo/sdk.c` demonstrates display binding, capability queries, pages, foreground focus, and batched animation frames.

Sources (`.c`, `.cpp`/`.cc` freestanding C++17, and `.S`/`.s` AArch64 assembly), additional files (`--source`), SIMD-isolated translation units (`--simd-source`), static archives (`--library`), extra headers (`--include-dir`), and `--output-dir` may live either inside `modules/<name>/` / `examples/<name>/` or in an external project directory (both in-tree `python fenestra.py module` and the exported standalone SDK `build_module.py` accept the exact same flags and `--overwrite`). The standalone SDK exports **64** curated public headers (including `include/fenestra_module_lifecycle.h`) and **10** optional module-side C libraries.

The packer handles `SHT_RELR` packed relocations, `PT_GNU_RELRO` read-only data promotion, `.init_array` constructors (`FX_MODULE_HEADER_FLAG_INIT_ARRAY`, up to `1024` constructors, native resident `entry_abi == 2` only), full 32-bit `--required` capability masks (including `FX_SDK_SIMD = 0x400000`, `FX_SDK_ACCELERATOR` bit 23, and `FX_SDK_SUBSTITUTION` bit 24), `--optimize {2,s,z}`, scheduling hints (`--period-ms 8..5000`, `--budget-ms 10..2000`), and declarative 4-tier lifecycles (`--lifecycle-tier {resident,oneshot,on-demand,dormant}` + `--trigger-mask`). Module outputs build in a sibling staging directory and publish atomically only after packaging, preflight validation (across all five registered targets for `--portable`), and `module.json` succeed. See [SDK, Core, and ABI compatibility policy](compatibility.md) for the formal `1.x` compatibility contract and `FX_SDK_VERSION_AT_LEAST`.

```sh
python fenestra.py module examples/hello/module.c --id hello --portable --output-dir build/hello-portable
python fenestra.py module examples/hello/module.c --id hello --target zr-c110 --output-dir build/hello-zr-c110
python fenestra.py module examples/hello/module.c --id hello --target zr-c200 --output-dir build/hello-zr-c200
python fenestra.py module examples/hello/module.c --id hello --target z9-c532 --output-dir build/hello-z9-c532
python fenestra.py module examples/hello/module.c --id hello --target z9-c533 --output-dir build/hello-z9-c533
python fenestra.py module examples/hello/module.c --id hello --target z63-c201 --output-dir build/hello-z63-c201
python fenestra.py module modules/demo/sdk.c --id demo --portable --lifecycle-tier on-demand --trigger-mask menu-open --output-dir build/demo-od
```

- **External `.nor` overlays:** pass `--nor <relpath.nor>` (repeatable; optional `--nor-pin <local.nor>` and `--nor-optional`) on target-pinned modules — or on `--portable` modules paired with a multi-target FNOR v2 `.nor` file — or build a zero-polling `.nor`-carrier `.wlm` via `python fenestra.py nor-module --target <target> --nor <relpath.nor> [--lifecycle-tier oneshot] --output <out.wlm>`.
- **Optional FP/NEON isolation (`FX_SDK_SIMD = 0x400000`):** pass `--simd` if the entire module requires FP/NEON, or pass `--optional 0x400000 --simd-source <file.c>` so only the specified `.c`/`.cpp` SIMD kernels drop `-mgeneral-regs-only` while entry/runtime code and `src/memory.c` stay scalar and check `FX_SDK_SIMD` at runtime before calling into the SIMD unit.

## Choosing a 4-tier lifecycle (`--lifecycle-tier`)

To keep multi-module cards (`N = 14..31`) fast and within camera RAM and `PrFILE2` 30-FCB budgets, pick the lightest lifecycle tier that fits your module (`include/fenestra_module_lifecycle.h`):

| Tier | CLI Flag | When to Use | Boot & RAM Footprint |
| --- | --- | --- | --- |
| `resident` *(default)* | `--lifecycle-tier resident` | Background daemons, continuous hooks, always-on services | Loaded at boot; EL0 uses `<= 64 KiB` live-image page tables + `32 KiB` default (`16 KiB` min) EL1 stack; sending `FX_LIFE_FINISH` reclaims 100% EL0 RAM via the reusable worker pool |
| `oneshot` | `--lifecycle-tier oneshot` | Pure `.nor` carriers, one-time configuration/init modules | Runs once at boot then reclaims (`0 B` steady EL0 RAM / `0` dedicated tasks; EL1 `oneshot` reclaims **only** when the mechanical fail-closed gate verifies `active_hooks == 0 && active_callbacks == 0 && extensions == 0 && native_ui == 0 && bindings == 0`) |
| `on-demand` | `--lifecycle-tier on-demand --trigger-mask <triggers>` | Interactive tools, menu utilities, USB-only analyzers | **`0 B` module RAM at cold boot** (compact `<= 256 B` stub; `0` `.wlm` opens on `INDEX.FXC` hit); launched onto the reusable 8-slot worker pool on triggers (`menu-open`, `photo-mode`, `video-mode`, `usb-connected`, `live-view`, or hex mask `0x01..0x1f`) and reclaimed back to `0 B` on trigger leave |
| `dormant` | `--lifecycle-tier dormant` | Staged/inactive packages kept on card for manual use | Skipped at boot (`0` reads on `INDEX.FXC` hit, `0 B` RAM, `0` tasks) |

`--trigger-mask` is valid only with `--lifecycle-tier on-demand` (if omitted with `on-demand`, runtime defaults to `FX_TRIGGER_MENU_OPEN`).

## Entry contract

```c
int fenestra_module_entry(const FxModuleServices *base);
```

The entry is invoked repeatedly during the module's lifetime. Use static storage for state that must survive calls. Check `base`, `bytes`, `service_abi`, and required capabilities before accessing services.

1. Query capabilities and request named bindings (`fx_sdk_submit`), then return.
2. On the next entry, call `fx_sdk_take` to retrieve the matching sequence's reply.
3. Create the module page and controls, completing each request before submitting the next.
4. Retrieve input with `fx_sdk_events`, or yield through scheduling/wait services.
5. Declare `APP`, `EXTENSION`, or `SERVICE` through `FX_S_LIFECYCLE`, and emit `FX_LIFE_FINISH` when finished so the reusable worker pool reclaims 100% of module RAM.

`FX_OK` from `fx_sdk_submit` means local submission succeeded; inspect the reply's `result`. On `FX_BUSY`, retain state and retry later without duplicating non-idempotent work.

## Named interfaces and UI

- Open named interfaces with `fx_sdk_open(&client, api, "camera.display.scene", 1)` and check descriptor kind/version/ABI before use.
- Submit unified `672 B` `FxUiControl` objects (`FX_UI_CONTROL_ABI = 2`) with stable control IDs, parents, and revisions. Check control revision after rebuilding controls and track focus epochs so expensive drawing stops when not foreground.
- Use `fenestra_ui_list_sdk.h` for large paged selections and `core.ui.document/v1` (growable up to `4 MiB`) for long text.

## Large modules, stacks, and memory

Format/parser ceilings (`include/fenestra_module.h`) accept packages up to `64 MiB`, loaded images up to `64 MiB` (EL0) or `128 MiB` (EL1 `v4`), `64` segments, and `262,144` strictly ascending relocations. Practical size remains bounded by free camera RAM.

Request a v3 package when custom stack sizes are needed:

```sh
python fenestra.py module examples/hello/module.c --id hello --target zr-c200 \
  --native-stack-bytes 32768 --user-stack-bytes 65536 --output-dir build/hello-v3
```

Native EL1 service-dispatch stacks default to **`32 KiB`** (`FX_MODULE_NATIVE_STACK_DEFAULT`) and accept `16 KiB..8 MiB` (`FX_MODULE_NATIVE_STACK_COMPACT_MIN = 16384`, 4 KiB-aligned, with an unmapped 4 KiB guard page separating `user_tables` and `native_stack`); EL0 user stacks default to `64 KiB` and accept `4 KiB..8 MiB` (`FX_MODULE_STACK_MAX`). `v4` native resident packages must leave both stack fields `0`.

## Module manifests and multi-camera card resolution

Use `fenestra.module-manifest/v1` (`host/module_manifest.py`, `include/fenestra_manifest.h`) to decouple a cross-camera logical `feature_id` from flat on-card `package_id` stems and validate dependencies, conflicts, `.nor` overlays, and SDK versions offline:

```sh
python fenestra.py module examples/hello/module.c --id hello --portable \
  --feature-id com.example.hello --version 1.0.0 \
  --provides example.hello.v1 --emit-manifest --output-dir build/hello-portable
python fenestra.py manifest build/manifests --target zr-c200 --card-dir build/card/FENESTRA
```

## Distribution

Copy `build/<name>/<id>.wlm` to `A:\FENESTRA\` on slot 0 (`"A:"`). IDs are at most 31 characters (`[a-z0-9_-]`), exclude Windows reserved device names (`con`, `prn`, `aux`, `nul`, `com1`–`com9`, `lpt1`–`lpt9`), and should be `<= 8` characters on FAT32 cards. Optional `A:\FENESTRA\LOADORD.TXT` specifies deterministic activation priority ahead of alphabetical order.

**Do not rely on internal Nikon NVM to persist module-driven settings:** across all five Card Ports (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`), Fenestra monotonically latches `fx_port_nvm_guard_latch()` before the first enabled compatible `.wlm` loads, suppressing internal-Flash writes/erases to Nikon `DataService` blocks and redirecting them into `A:\FENESTRA\NVM\<TAG6>\`. Modules should still persist module-owned configuration on the memory card and re-apply extension-backed modes cleanly on boot.

## Testing

Validate package format, target identity, lifecycle tier transitions, input handling, resource exhaustion, and shutdown quiescence offline (`physical_qualified: false` until verified on target camera hardware).
