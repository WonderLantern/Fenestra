# SDK, Core, and ABI Compatibility Policy (`Fenestra v1.0`)

This document defines the versioned compatibility contract across Fenestra Core, per-camera Ports, Card Loaders, `.wlm` module packages, and optional SDK libraries (`SDK-04`). All machine-checked constants are declared in [`include/fenestra_version.h`](../include/fenestra_version.h).

---

## 1. Versioned ABI matrix

| Surface | Constant / Schema | v1.0 Value | Compatibility Rule |
| --- | --- | --- | --- |
| Release version | `FX_VERSION_STRING` | `1.0.0` (`v1.0`) | SemVer (`MAJOR.MINOR.PATCH`) |
| SDK ABI | `FX_SDK_ABI_MAJOR` / `MINOR` (`FX_SDK_VERSION_AT_LEAST(maj, min)`) | `1.0` | Additive `1.x` minor updates preserve binary compatibility for existing `1.0` `.wlm` packages; breaking struct/opcode changes bump `MAJOR` |
| Card Loader handoff | `FX_LOADER_ABI_VER` / `FX_BOOT_PAYLOAD_ABI_VER` | `loader_abi = 3`, `FNB3+FPI1` (`24..256 B` extensible header + `24 B` `FPI1` PIE metadata, `144 B` `FxCardPayloadBoot`) | Stable across card-only Core/Port upgrades on v1.0 loaders (`<= 16 MiB` PIE DDR images + legacy flat fallback). Bit `0` (`FX_CARD_PAYLOAD_FLAG_PIE`) selects PIE DDR relocation + W^X RX/RW protection; unknown mandatory bits (`bits 1..15`) fail closed (`FX_CAPABILITY`); advisory upper flags (`bits 16..31`) and extra header metadata `[24..header_bytes)` are passed through via `header_extra`/`header_extra_bytes`; legacy `FNB1` and pre-release draft `FNB2` are rejected (`FX_INTEGRITY`). |
| Core ↔ Port pairing | `FX_CORE_PORT_ABI_VER` | `2` (`248 B` `FxCorePort`) + semantic `core_abi` SHA-256 + dynamic Core IAT + whole-image CRC-32 | **Semantically decoupled (`SL-33`).** `PORTS/P_<TAG6>.BIN` pins the semantic Core↔Port ABI digest (`fx_core_port_abi_digest()`) and resolves Core calls dynamically by 64-bit little-endian truncated `SHA-256("FXSYM:" + name)[0..8)` into a runtime IAT (`fx_core_port_resolve_iat()`). Updating `FENESTRA/BOOT.BIN` for Core bugfixes or additive exports requires **zero Port rebuilds** as long as `core_abi` and required exports match; breaking ABI changes or missing exports fail closed (`FX_INTEGRITY` / `FX_CAPABILITY`). |
| `.wlm` package container | `FX_MODULE_PACKAGE_MIN_VER`..`MAX_VER` | `v1`..`v4` (`128..256 B` extensible header) | `v1`/`v2`/`v3` EL0 modules (target-pinned or `--portable` via `PORTABLE_MODULE_IDENTITY`); `v4` target-pinned native EL1 resident modules + optional `FX_SEG_NOR_DECL` (`8`) `.nor` declarations. In `v2`..`v4`, `header_bytes` may extend to `144..256 B` (8-byte aligned, adding a lossless 64-bit advisory `optional_capabilities` mask and split mandatory/advisory `header_flags`); `body_sha256` covers `[128, end)` including extended header bytes. |
| EL0 Service ABI | `FX_SERVICE_ABI_VER` (`FX_SERVICE_ABI`) | `1` | Fixed `FxServiceExchange` (`768 B` payload), `FxServiceModule` sized by `base.bytes`, capability-gated via caller 32-bit `required_capabilities` mask (`bits 0..31`; `FX_SDK_CAPS` covers `bits 16..22`, bits `32..63` rejected as unsupported in `1.x`). `optional_capabilities` is a lossless 64-bit advisory mask across CLI, manifest, `.wlm`, C parser, and `FxDiscoveredModule` (unknown bits ignored by `1.x`). |
| EL1 Native Bootstrap | `FX_NATIVE_BOOTSTRAP_ABI_VER` | `1` (`128 B` bootstrap, `32 B` `FX_NATIVE_EXPORTS_V1_BYTES`) | Target-pinned `v4` modules must check `api->abi == 1` and `api->bytes >= sizeof(*api)`; runtime accepts prefix-compatible `exports.bytes` (`>= 32 && <= sizeof(FxNativeExports)`). |
| Shared SPSC Stream | `FX_STREAM_ABI_VER` (`FX_STREAM_ABI`) | `1` (`192 B` cache-line-split header, `32 B` frame) | Optional SDK library (`src/stream.c`): 3 × 64 B cache lines separating immutable metadata (`CL0`), producer atomics (`CL1`), and consumer atomics (`CL2`) to eliminate false sharing. Explicit SPSC ownership preserved independently of `FxFrameBroker`. |
| Audio Provider Library | `FX_AUDIO_ABI_VER` (`FX_AUDIO_ABI`) | `1` | Optional module-side library (`src/audio.c`). See [module-services.md](module-services.md) for `OPEN` continuation and `STOP`/`STATUS` fail-closed contracts. |
| Scene Graphics | `FX_SCENE_ABI_VER` (`FX_SCENE_ABI`) | `1` | `FxSceneSubmission` (`32 B`), opt-in `FxSceneImageSubmission` (`FX_SCENE_CAP_IMAGE`), and transparent alpha overlay clear (`FX_SCENE_CAP_ALPHA` / `FX_SCENE_CLEAR_TRANSPARENT`). |
| Multi-Consumer Frame Broker | `FX_FRAME_BROKER_ABI_VER` (`FX_FRAME_BROKER_ABI`) | `1` | Optional module-side zero-copy lease library (`include/fenestra_frame_broker.h`, `src/frame_broker.c`, `ROAD-02`). |
| Interactive Shooting HUD | `FX_HUD_ABI_VER` (`FX_HUD_ABI`) | `1` | Optional module-side HUD layout, z-layer compiler onto `FxScene` (with transparent clear when background is disabled), and touch/dial input router (`include/fenestra_hud.h`, `src/hud.c`, `ROAD-03`). |
| Module Manifest & Catalog | `FX_MANIFEST_ABI_VER` / `fenestra.module-manifest/v1` | `1` | Host-side dependency, conflict, and multi-target `feature_id` ↔ `package_id` resolver (`host/module_manifest.py`, `include/fenestra_manifest.h` with 64-byte service names, `ROAD-01` / `ROAD-04`). |

---

## 2. Rules for additive minor evolution (`1.x`)

1. **Struct extension rule:**
   - **Prefix-extensible structs** (`FxModuleServices` / `FxServiceModule`, `FxNativeBootstrap`, `FxNativeExports`, `FxCardPayloadBoot`, `FxUiControl`, `FxUiTextEvent` via `fx_sdk_text_event()`, and `FXI1` host identity metadata) may grow by appending new fields at the end while keeping earlier field offsets and semantics immutable. Producers set `bytes = sizeof(...)`; Core accepts `>= V1_BYTES && <= sizeof(...)` (zero-filling omitted trailing fields), and consumers inspect `bytes >= sizeof(*out)` before reading extension fields.
   - **Wrapper-extended wire structs** (`FxSceneSubmission` → `FxSceneImageSubmission`, `FxFileOpen` → `FxFileOriginalOpen`, `FxBindingInfo`) keep exact-size checks on each variant and add new variants via outer wrapper structs dispatched by `bytes` + capability flags.
2. **Capability-bit gating:** new EL0 service operations or optional providers must advertise a new capability bit (within `bits 0..31` in `1.x`, with `fx_modules_discover()` honoring the caller-supplied capability mask directly) or named binding version (`camera.<domain>.<service>` vN). Modules that do not require the new feature declare it under `--optional` or query at runtime and handle `FX_CAPABILITY` / `FX_EMPTY` cleanly.
3. **Portable EL0 guarantee:** a `--portable` `.wlm` built against SDK `1.0` targeting `PORTABLE_MODULE_IDENTITY` runs unmodified on `zr-c110`, `z9-c532`, and any Day-0 EXPEED 7 camera Port added in the `1.x` line without recompilation, provided required capability bits are supported.
4. **Target-pinned `v4` native guarantee:** native EL1 modules (`--native`) bind directly to a specific camera firmware's `module_identity` and named native bindings. Porting a `v4` module to a new camera body or firmware update requires rebuilding against that target's profile (and, if sharing a card, using a distinct `package_id` paired under the same logical `feature_id` in `fenestra.module-manifest/v1`).
5. **Deprecation policy:** no `1.0` public header symbol, service operation code, or manifest schema field may be removed within `1.x`. Deprecated APIs remain functional for at least one minor release with explicit compile-time/doc notices before removal in a future `2.0` major bump.

---

## 3. Standalone SDK export parity

`python fenestra.py export-sdk --output <dir>` exports the curated public SDK header allowlist (`PUBLIC_SDK_HEADERS` in `host/export_sdk.py`, excluding camera-private and internal Core/Port/Loader headers), `src/memory.c`, `src/stream.c`, `src/audio.c`, `src/frame_broker.c`, `src/hud.c`, `host/build_sdk_module.py`, `host/module_manifest.py`, `host/platform_profiles.py`, and this compatibility policy (`docs/compatibility.md`) with SHA-256 inventory verification (`SDK-INVENTORY.json`).
