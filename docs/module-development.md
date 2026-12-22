# Module development

## Create a module

Start with `examples/hello/module.c`. It creates a native PAGE and ACTION and receives input through the shared event queue. `modules/demo/sdk.c` also demonstrates display binding, capability queries, pages, foreground focus and batched animation frames.

Sources (`.c`, `.cpp`/`.cc` freestanding C++, and `.S`/`.s` AArch64 assembly), additional files (`--source`), static archives (`--library`), extra headers (`--include-dir`), and `--output-dir` may live either inside `modules/<name>/` / `examples/<name>/` or in an external project directory (both in-tree `python fenestra.py module` and the exported standalone SDK `build_module.py` support external paths and `--overwrite`). The packer handles `SHT_RELR` packed relocations, `PT_GNU_RELRO` read-only data promotion, and `.init_array` constructors (`FX_MODULE_HEADER_FLAG_INIT_ARRAY`, up to `1024` constructors, native resident `entry_abi == 2` only), accepts full 32-bit `--required` capability masks (including `FX_SDK_ACCELERATOR` bit 23 and `FX_SDK_SUBSTITUTION` bit 24), and supports configurable scheduling hints (`--period-ms 8..5000`, `--budget-ms 10..2000`). Module outputs are built in a sibling staging directory and published only after packaging, preflight validation (evaluating every registered target in sorted order under `preflight_targets` for `--portable` builds), and `module.json` succeed (pass `--timeout <seconds>` if a large translation unit needs more than the 60 s default). See [SDK, Core, and ABI compatibility policy](compatibility.md) for the formal `1.x` compatibility contract and version macros (`FX_SDK_VERSION_AT_LEAST`).

```sh
python fenestra.py module examples/hello/module.c --id hello --portable --output-dir build/hello-portable
python fenestra.py module examples/hello/module.c --id hello --target zr-c110 --output-dir build/hello-zr
python fenestra.py module examples/hello/module.c --id hello --target z9-c532 --output-dir build/hello-z9
python fenestra.py module modules/demo/sdk.c --id demo --target zr-c110 --output-dir build/demo-zr
python fenestra.py module modules/demo/sdk.c --id demo --target z9-c532 --output-dir build/demo-z9
```

Pass `--nor <relpath.nor>` (repeatable) to declare external `.nor` substitution files alongside a target-pinned module — or alongside a `--portable` module when pairing with a multi-target FNOR v2 `.nor` file (`FX_NOR_FILE_FLAG_MULTI_TARGET`) — or emit a standalone `.nor`-carrier `.wlm` (automatically carrying `FX_SDK_QUERY = 0x10000`) with `python fenestra.py nor-module --target <target> --nor <relpath.nor> [--pin <local.nor>] [--optional] --output <out.wlm>`. Pass `--overwrite` to atomically replace an existing `--output-dir`. Outputs include `.wlm`, an intermediate ELF and `module.json`. The JSON file records the build; it is not a runtime module catalog. The camera discovers modules from the card directory without that file (optional `A:\FENESTRA\LOADORD.TXT` controls deterministic activation order when specific modules must initialize first).

## Entry contract

```c
int fenestra_module_entry(const FxModuleServices *base);
```

The entry is invoked repeatedly during the module's lifetime. Use static storage for state that must survive calls. Check `base`, structure size, `service_abi` and required capabilities before accessing services. Platform-specific structures require their declared layouts.

A typical state machine:

1. Query capabilities and request named bindings. Submit a request and return.
2. On the next entry, use `fx_sdk_take` to retrieve the matching sequence's reply.
3. Create the module page and controls, completing each request before submitting the next.
4. Retrieve input with `fx_sdk_events`, or yield through scheduling/wait services.
5. Declare EXTENSION or SERVICE through lifecycle services when needed, and terminate according to resource ownership rules.

Success from `fx_sdk_submit` means local submission succeeded; the reply's `result` is the service result. On `FX_BUSY`, normally retain the current phase and retry later without duplicating a non-idempotent operation. `FX_EMPTY` means there is no input available.

## Named interfaces

`fx_sdk_open(&client, api, "camera.display.scene", 1)` requests version 1 of the scene service. The returned handle belongs to the current owner/generation. Read the descriptor before using it. Handles from other module instances are not valid persistent configuration values.

Functions, tables, hooks, devices and resources share a name-resolution boundary but have different operation ABIs. Consult the [API reference](api-reference.md) and headers. Integer handles do not make their operation parameters interchangeable.

For a new platform capability, define a general data structure and operation contract, then implement the profile adapter. Platforms without that capability must return an explicit unavailable result. Feature modules should use these contracts rather than module-specific core opcodes.

## UI

- Represent choices and switches with `FxUiControl` kind/value fields, rather than changing action titles to simulate state.
- Assign stable control IDs, parents and flags. Module settings belong in WonderLantern.
- Check control revision after rebuilding controls so delayed input cannot affect a replacement control.
- Stop expensive drawing when the page is not foreground. Track focus epochs, not just whether a FOCUS event was once received.
- Use logical layouts, paging and capacity queries for large menus.
- Use document/edit services for long text and follow their UTF-8 and message-length rules.

## Large modules, memory and tasks

The format and parser ceilings (`include/fenestra_module.h`) accept packages up to 64 MiB, loaded images up to 64 MiB (EL0) or 128 MiB (EL1 v4), at most 64 segments (`FX_MODULE_SEGMENTS`), and at most 262,144 strictly ascending relocations (`FX_MODULE_RELOCATIONS`). Practical size is still bounded by available camera RAM at runtime. Discovery runs header-only preflight (`<= 256 B/file`) during enumeration and verifies full-file SHA-256 in a single pass on load; active instances still consume owners, stacks, heap, stock tasks and retained resources.

Request a v3 package when explicit stack sizes are needed:

```sh
python fenestra.py module examples/hello/module.c --id hello --target zr-c110 --native-stack-bytes 131072 --user-stack-bytes 131072 --output-dir build/hello-large-stack
```

Native stacks range from 32 KiB to 8 MiB (with an unmapped 4 KiB guard page separating `user_tables` and `native_stack`); user stacks range from 4 KiB to 8 MiB (`FX_MODULE_STACK_MAX`). Both use 4 KiB alignment (`host/build_sdk_module.py` and the exported standalone `build_module.py` accept the exact same flags). v1/v2 default to 64 KiB for each stack; v4 native resident packages must leave both stack fields `0`. Use `--simd` for code that requires full SIMD context preservation; the capability requirement lets incompatible cores reject it.

Store large data in allocated buffers or card files and access it through block reads or mapping services. Model weights need not occupy static `.wlm` segments. Keep asynchronous task data alive until the task completes. Closing a page does not permit reclamation of resources retained by an owner.

## Module manifests and multi-camera card resolution

While the camera discovers `.wlm` files directly from `A:\FENESTRA\` with zero runtime catalog overhead, multi-module and multi-camera card deployments can emit and check `fenestra.module-manifest/v1` descriptors (`host/module_manifest.py`, `include/fenestra_manifest.h`, `ROAD-01` / `ROAD-04`). Manifests decouple a stable cross-camera logical `feature_id` (e.g. `com.example.raw`) from the flat on-card `package_id` stem (e.g. `raw_zr` vs `raw_z9`), allowing target-pinned packages for different cameras to coexist cleanly on one shared card while rejecting same-target collisions, missing dependencies, version mismatches, conflicts, dependency cycles, missing `.nor` overlays, and incompatible SDK versions/capabilities:

```sh
python fenestra.py module examples/hello/module.c --id hello --portable \
  --feature-id com.example.hello --version 1.0.0 \
  --provides example.hello.v1 --emit-manifest --output-dir build/hello-portable
python fenestra.py manifest build/manifests --target zr-c110 --card-dir build/card/FENESTRA
```

## Distribution

Copy `build/<name>/<id>.wlm` to `FENESTRA/` on your **slot 0 (`"A:"`)** memory card. IDs are at most 31 characters (`FX_MODULE_ID_MAX`), use lowercase letters, digits, underscores, hyphens and `~` (for FAT32 8.3 short-name aliases), and exclude Windows reserved device names (`con`, `prn`, `aux`, `nul`, `com1`–`com9`, `lpt1`–`lpt9`); keep IDs `<= 8` characters if the card is formatted as FAT32 (`8.3` short names) to keep the on-card ID stable. Optional `A:\FENESTRA\LOADORD.TXT` lists one module ID per line for deterministic activation priority ahead of alphabetical order. Because `A:\FENESTRA\` is a flat directory without an on-card catalog, when placing target-pinned builds of the same feature for multiple cameras on one shared card, give them distinct IDs (for example `cap_zr.wlm` and `cap_z9.wlm`, keeping stems `<= 8` chars for FAT32; FAT32 8.3 `~`-mangled stems such as `debugb~1.wlm` are accepted) — or ship a single `--portable` EL0 module. Enable or disable through module management or the `.wlm` / `.wlm.disabled` suffix (on FAT32 cards, the module catalog transparently maps direct children of `A:\FENESTRA\` to `<id>.off` across enumerate/open/rename/unlink without affecting ordinary `.off` files in `card.files`). If both `<id>.wlm` and `<id>.wlm.disabled` are present simultaneously, both Module Manager and early-boot discovery (`fx_modules_discover_accounted()`) isolate that identity regardless of directory enumeration order (marking it `FX_INTEGRITY` in Module Manager and activating neither copy) while keeping all unrelated valid modules usable. Single corrupt or incompatible packages are likewise isolated during discovery; only global directory/read/close I/O or allocation failures abort the entire scan. No additional discovery catalog is required.

**Do not rely on internal Nikon NVM to persist module-driven settings:** on card-boot ports (`zr-c110`, `z9-c532`, and `z63-c201`), Fenestra latches `fx_port_nvm_guard_latch()` right before the first enabled compatible `.wlm` loads, suppressing internal-Flash writes/erases for Nikon `DataService` blocks (`FEN-CASE-0001`) and redirecting them into the isolated per-firmware Card-Backed Virtual NVM Shadow Store (`A:\FENESTRA\NVM\<TAG6>\`). While camera settings persist across Fenestra-enabled reboots via Virtual NVM, standalone modules should still store module-owned configuration on the memory card (under their own file or settings binding) and re-apply extension-backed modes cleanly after loading.

Document the SDK version, target profile, capabilities, memory requirements, license and supported features. Supply module source as part of the project distribution workflow. Firmware tables and external weights must be provided separately by users where required; do not bundle vendor resources, device logs or serial numbers in public source.

## Testing

Check package format and target identity first, then the message state machine, input, foreground transitions, resource exhaustion and owner termination. QEMU can exercise scheduling, ABI and menu paths. Sensor output, effective RAW depth, cache/DMA behavior and throughput require hardware measurements. Validate a feature's actual output rather than its menu label or container dimensions alone.
