#ifndef FENESTRA_VERSION_H
#define FENESTRA_VERSION_H

#define FX_VERSION_MAJOR  1
#define FX_VERSION_MINOR  0
#define FX_VERSION_PATCH  0
#define FX_VERSION_STRING "1.0.0"
#define FX_RELEASE_TAG    "v1.0"

/* Formal SDK / Core / optional-library ABI version contract (SDK-04).
 * Additive minor extensions must remain gated by capability bits or struct
 * `bytes` sizes so existing compiled .wlm packages keep working unchanged. */
#define FX_SDK_ABI_MAJOR             1u
#define FX_SDK_ABI_MINOR             0u
#define FX_LOADER_ABI_VER            3u
#define FX_BOOT_PAYLOAD_ABI_VER      1u /* FNB3 (24..256 B extensible header + optional FPI1 PIE + IEEE CRC-32) */
#define FX_CORE_PORT_ABI_VER         3u
#define FX_MODULE_PACKAGE_MIN_VER    1u
#define FX_MODULE_PACKAGE_MAX_VER    4u
#define FX_SERVICE_ABI_VER           1u
#define FX_NATIVE_BOOTSTRAP_ABI_VER  1u
#define FX_STREAM_ABI_VER            1u
#define FX_AUDIO_ABI_VER             1u
#define FX_SCENE_ABI_VER             1u
#define FX_FRAME_BROKER_ABI_VER      2u
#define FX_HUD_ABI_VER               1u
#define FX_MANIFEST_ABI_VER          1u

#define FX_SDK_VERSION_AT_LEAST(maj, min) \
    ((FX_SDK_ABI_MAJOR > (maj)) || ((FX_SDK_ABI_MAJOR == (maj)) && (FX_SDK_ABI_MINOR >= (min))))

#endif
