# SDK, Core, and ABI Compatibility Policy (`Fenestra v1.0`)

This document defines the versioned compatibility contract across Fenestra Core, per-camera Ports, Card Loaders, `.wlm` module packages, and optional SDK libraries (`SDK-04`). All machine-checked constants are declared in [`include/fenestra_version.h`](../include/fenestra_version.h).

---

## 1. Versioned ABI matrix

| Surface | Constant / Schema | v1.0 Value | Compatibility Rule |
| --- | --- | --- | --- |
| Release version | `FX_VERSION_STRING` | `1.0.0` (`v1.0`) | SemVer (`MAJOR.MINOR.PATCH`) |
| SDK ABI | `FX_SDK_ABI_MAJOR` / `MINOR` (`FX_SDK_VERSION_AT_LEAST(maj, min)`) | `1.0` | Additive `1.x` minor updates preserve binary compatibility for existing `1.0` `.wlm` packages; breaking struct/opcode changes bump `MAJOR` |
| Card Loader handoff | `FX_LOADER_ABI_VER` / `FX_BOOT_PAYLOAD_ABI_VER` | `loader_abi = 2`, `FNB2` (`payload_abi = 1`) | Stable across card-only Core/Port upgrades on v1.0 loaders (`c9639d5+`). Legacy `FNB1` and pre-`c9639d5` draft CRCs are rejected (`FX_INTEGRITY`). |
| Core ↔ Port pairing | `FX_CORE_PORT_ABI_VER` | `1` + full `core_sha256` | **Strict lockstep.** Updating `FENESTRA/BOOT.BIN` requires matching `FENESTRA/PORTS/P_<TAG6>.BIN` from the same build. Port-only updates require no `BOOT.BIN` change when `core_sha256` is unchanged. |
| `.wlm` package container | `FX_MODULE_PACKAGE_MIN_VER`..`MAX_VER` | `v1`..`v4` | `v1`/`v2`/`v3` EL0 modules (target-pinned or `--portable` via `PORTABLE_MODULE_IDENTITY`); `v4` target-pinned native EL1 resident modules + optional `.nor` declarations. |
| EL0 Service ABI | `FX_SERVICE_ABI_VER` (`FX_SERVICE_ABI`) | `1` | Fixed `FxServiceExchange` (`768 B` payload), `FxServiceModule` sized by `base.bytes`, capability-gated via `FX_SDK_CAPS` (`bits 16..22`). |
| EL1 Native Bootstrap | `FX_NATIVE_BOOTSTRAP_ABI_VER` | `1` (`128 B` bootstrap, `32 B` exports) | Target-pinned `v4` modules must check `api->abi == 1` and `api->bytes >= sizeof(*api)` before use. |
| Shared SPSC Stream | `FX_STREAM_ABI_VER` (`FX_STREAM_ABI`) | `1` (`128 B` header, `32 B` frame) | Optional SDK library (`src/stream.c`); explicit SPSC ownership preserved independently of `FxFrameBroker`. |
| Audio Provider Library | `FX_AUDIO_ABI_VER` (`FX_AUDIO_ABI`) | `1` | Optional module-side library (`src/audio.c`). See [module-services.md](module-services.md) for `OPEN` continuation and `STOP`/`STATUS` fail-closed contracts. |
| Scene Graphics | `FX_SCENE_ABI_VER` (`FX_SCENE_ABI`) | `1` | `FxSceneSubmission` (`32 B`) and opt-in `FxSceneImageSubmission` (gated by `FX_SCENE_CAP_IMAGE` + `base.bytes`). |
| Multi-Consumer Frame Broker | `FX_FRAME_BROKER_ABI_VER` (`FX_FRAME_BROKER_ABI`) | `1` | Optional module-side zero-copy lease library (`include/fenestra_frame_broker.h`, `src/frame_broker.c`, `ROAD-02`). |
| Interactive Shooting HUD | `FX_HUD_ABI_VER` (`FX_HUD_ABI`) | `1` | Optional module-side HUD layout, z-layer compiler onto `FxScene`, and touch/dial input router (`include/fenestra_hud.h`, `src/hud.c`, `ROAD-03`). |
| Module Manifest & Catalog | `FX_MANIFEST_ABI_VER` / `fenestra.module-manifest/v1` | `1` | Host-side dependency, conflict, and multi-target `feature_id` ↔ `package_id` resolver (`host/module_manifest.py`, `include/fenestra_manifest.h`, `ROAD-01` / `ROAD-04`). |

---

## 2. Rules for additive minor evolution (`1.x`)

1. **Struct extension rule:** every public ABI struct carrying a `bytes` field (`FxModuleServices`, `FxNativeBootstrap`, `FxSceneSubmission`, `FxModuleIdentityRecord`, etc.) may grow only by appending new fields at the end while keeping earlier field offsets and semantics immutable. Consumers must inspect `bytes` before reading fields introduced in later minor revisions.
2. **Capability-bit gating:** new EL0 service operations or optional providers must advertise a new capability bit or named binding version (`camera.<domain>.<service>` vN). Modules that do not require the new feature declare it under `--optional` or query at runtime and handle `FX_CAPABILITY` / `FX_EMPTY` cleanly.
3. **Portable EL0 guarantee:** a `--portable` `.wlm` built against SDK `1.0` targeting `PORTABLE_MODULE_IDENTITY` runs unmodified on `zr-c110`, `z9-c532`, and any Day-0 EXPEED 7 camera Port added in the `1.x` line without recompilation, provided required capability bits are supported.
4. **Target-pinned `v4` native guarantee:** native EL1 modules (`--native`) bind directly to a specific camera firmware's `module_identity` and named native bindings. Porting a `v4` module to a new camera body or firmware update requires rebuilding against that target's profile (and, if sharing a card, using a distinct `package_id` paired under the same logical `feature_id` in `fenestra.module-manifest/v1`).
5. **Deprecation policy:** no `1.0` public header symbol, service operation code, or manifest schema field may be removed within `1.x`. Deprecated APIs remain functional for at least one minor release with explicit compile-time/doc notices before removal in a future `2.0` major bump.

---

## 3. Standalone SDK export parity

`python fenestra.py export-sdk --output <dir>` exports all public `include/*.h` headers, `src/memory.c`, `src/stream.c`, `src/audio.c`, `src/frame_broker.c`, `src/hud.c`, `host/build_sdk_module.py`, `host/module_manifest.py`, `host/platform_profiles.py`, and this compatibility policy (`docs/compatibility.md`) with SHA-256 inventory verification (`SDK-INVENTORY.json`).
