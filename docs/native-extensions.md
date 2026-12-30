# Native resident extensions (`v4`)

Native execution (`--native`, `.wlm` v4, `entry_abi == 2`) is an optional entry ABI for extensions that own RTOS tasks, callbacks, hooks, or device protocols. Execution ABI and purpose (`APP` / `EXTENSION` / `SERVICE`) are independent. Both EL0 and EL1 modules share slot-0 card discovery, module enable settings, `INDEX.FXC`, and WonderLantern pages.

## Entry and publication

```c
int fenestra_native_entry(const FxNativeBootstrap *api, FxNativeExports *exports);
```

Core calls `fenestra_native_entry` **once during early boot (when `Enable` is active)** on the loader RTOS task and stock mappings. Initialization must return; create an owned RTOS task for long-running resident loops. Native initialization runs without an EL0 sandbox or per-call service trampoline and must preserve calling-convention registers (`-mgeneral-regs-only` by default unless the target task/callback contract explicitly preserves FP/SIMD).

- **Stable ABI contract (`FxCorePort v4` compatible):** Check `api->abi == 1` (`FX_RESIDENT_ABI`) and `api->bytes >= sizeof(*api)` (`128 B` `FxNativeBootstrap`) and populate `FxNativeExports` (`FX_NATIVE_EXPORTS_V1_BYTES = 32 B`, prefix-extensible; mandatory flags masked by `FX_NATIVE_EXPORTS_FLAG_MANDATORY_MASK`) with a valid purpose (`FX_MODULE_APP`, `FX_MODULE_EXTENSION`, or `FX_MODULE_SERVICE`), optional `context` and `notify` (receiving `FX_RESIDENT_SHUTDOWN` or fault notifications), and `flags = 0`. Return `0` on success.
- **Tiered early-boot classification:** All `v4` (`entry_abi == 2`, `FX_MODULE_ENTRY_NATIVE`) packages are automatically tagged `FX_INDEX_CACHE_FLAG_EARLY` (`boot_flags` bit `0`) and run in Phase A before `boot_settled = 1` so early hooks, callbacks, and `.nor` overlays install before Stage-4 camera subsystems initialize.
- **Constructors:** `v4` native packages (`entry_abi == 2` only) support `FX_MODULE_HEADER_FLAG_INIT_ARRAY` (up to `FX_MODULE_INIT_ARRAY_MAX = 1024` constructors invoked by `fx_module_run_init_array()` prior to `fenestra_native_entry`).
- **Memory publication:** Core validates the v4 package and target, allocates private heap memory (up to `FX_NATIVE_MODULE_PACKAGE_LIMIT = 64 MiB` package / `FX_RESIDENT_IMAGE_LIMIT = 128 MiB` image / `FX_RESIDENT_RELOCATIONS = 262,144` relocations), applies ascending `R_AARCH64_RELATIVE` relocations, seals RX/RO/RW permissions under the unified IRQ+FIQ-masked MMU spinlock (`fx_native_mmu_lock_enter/leave`), and synchronizes instruction caches. W+X segments are rejected.

## Bootstrap services

| Member | Contract |
| --- | --- |
| `resolve` | Resolve a named profile or owner-declared binding (address, kind, version, call ABI). |
| `request` | Optional synchronous adapter for copied services, UI, and binding declaration (`FX_BUSY` on concurrent use; never call from IRQ). |
| `fault` | Record first error and 64-bit detail; trigger per-module fault isolation (`FX_RESIDENT_PANIC` without taking down other modules or USB/PTP). |
| `publish` / `unpublish` | Publish a named/versioned native provider or stop new calls and drain active callers. |
| `find_provider` | Match a provider's version interval and required feature bits. |
| `stream` | Resolve a registered shared-stream token and its owner/clock information. |

Direct native calls invoke resolved profile bindings directly in the required task/IRQ context. Missing profile bindings can be declared through `FX_BIND_DECLARE` once preimage and ABI are independently verified.

## Hooks, 4-tier lifecycle, and mechanical fail-closed EL1 reclamation

Native code may install callbacks, atomic pointer hooks (`fenestra_native_hook.h`), interrupt handlers, or device adapters. Stock firmware readers are not reference-counted, so any published hook, callback, or extension **must stay pinned until reboot**.

`v4` native modules support declarative `--lifecycle-tier` (`resident`, `oneshot`, `dormant`; `on-demand` dynamic launching applies to EL0 service-ABI modules):

- **`resident` (default):** stays loaded until power-off; `notify(context, FX_RESIDENT_SHUTDOWN / FX_RESIDENT_PANIC)` polls quiescence (`FX_BUSY` retries, `FX_OK` acknowledges).
- **`oneshot` (mechanical fail-closed EL1 reclamation gate, `src/resident.c`):** after `fenestra_native_entry` completes and the module stops cleanly, Core **never trusts the declared tier alone**. `fx_resident_reclaim_eligible(r, hooks)` returns `1` **only** when every condition holds mechanically:
  1. `fx_resident_phase(r) == FX_RESIDENT_STOPPED` (not running, stopping, or faulted),
  2. `fx_hooks_owner_count(hooks, &r->owner) == 0` (scanning permanently pinned `state >= 3` hook cells safely with `acquire` ordering),
  3. `extensions == 0`, `native_ui == 0`, `tick_subscriptions == 0`, `capacity_watches == NULL`, `native_resources == NULL`, `provider_contexts == NULL`,
  4. `bindings.active == 0 && bindings.declarations == 0`.
  When eligible, `fx_resident_reclaim()` drains Dekker `slot_readers == 0`, restores DDR `FX_READ | FX_WRITE` permissions on the image before freeing, destroys owner state, and reclaims 100% of module memory. If **any** hook, callback, UI handle, extension, or binding remains active, reclamation is skipped fail-closed and storage stays safely pinned until reboot.
- **`dormant`:** skipped at boot (`0` reads on `INDEX.FXC` hit, `0 B` RAM).

## Build and use (all 5 targets)

Native `v4` modules bind to an exact firmware target (`zr-c110` and `zr-c200` expose `86` profile native functions; `z9-c532` and `z9-c533` expose `85`, omitting `native.string.length`; `z63-c201` exposes `80`, omitting `native.string.length` and the 5 `camera.sensor.*` bindings — see [API reference](api-reference.md)); `python fenestra.py module` is an equivalent shorthand for `python host/build_sdk_module.py`:

```sh
python host/build_sdk_module.py examples/native-resident/module.c --native --id nat_zrc110 --target zr-c110 --output-dir build/native-zr-c110
python host/build_sdk_module.py examples/native-resident/module.c --native --id nat_zrc200 --target zr-c200 --output-dir build/native-zr-c200
python host/build_sdk_module.py examples/native-resident/module.c --native --id nat_z9532  --target z9-c532 --output-dir build/native-z9-c532
python host/build_sdk_module.py examples/native-resident/module.c --native --id nat_z9533  --target z9-c533 --output-dir build/native-z9-c533
python host/build_sdk_module.py examples/native-resident/module.c --native --id nat_z63    --target z63-c201 --output-dir build/native-z63-c201
```

Export the standalone firmware-free SDK (`64` public headers + `10` standalone libraries) via `python fenestra.py export-sdk --output <new-directory>`. External C/C++17 sources (`--source`), `--simd-source`, static `.a` archives (`--library`), `--include-dir`, `--nor`, `--lifecycle-tier`, and `--debug` (for `host/symbolize_module.py`) are supported.

## Privilege ceiling and future roadmap

Rootless card-loaded Fenestra executes `v4` native modules at **Non-Secure EL1**, matching the stock Nikon RTOS kernel and drivers (cold boot drops EL3 -> EL2 -> EL1 with no `VBAR_EL3`/`VBAR_EL2` vectors installed). Native code shares the firmware fault domain; avoiding unintended internal Flash writes or DMA corruption is a module responsibility. Exposing EL2 (Hypervisor / Stage-2) privilege requires a cold-boot EL3/EL2 stub and remains deferred outside v1.0 (`physical_qualified: false`).
