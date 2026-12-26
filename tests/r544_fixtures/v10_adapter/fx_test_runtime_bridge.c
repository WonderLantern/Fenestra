/* Reusable host-test runtime bridge for v10_final (Track C C1-C5 readiness).
 *
 * Pre-C4 (Core ABI v2): provides a minimal no-op bridge stub so fixtures can link
 * unconditionally without breaking 00c83d8 / Stage-2 builds.
 * Post-C4 (Core ABI v3, FX_CORE_PORT_ABI >= 3): binds a host-owned FxCoreRuntime
 * and FxPortServicesV3 table via fx_core_runtime_bind() so the 10 host-stub R544
 * fixtures (R166, R186, R194, R231, R243, R263, R327, R337, R341, R347) can bind
 * their existing mock callbacks without weak-symbol or Port-header hacks.
 */
#include "fenestra_core_port.h"
#include "fenestra_hooks.h"
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef struct FxTestRuntimeBridge {
    uint32_t abi_version;
    void *(*alloc_fn)(uint32_t bytes, uint32_t flags);
    void (*free_fn)(void *ptr);
    void *hooks_storage;
    void *scene_layers_storage;
    void *services_storage;
    void *runtime_storage;
} FxTestRuntimeBridge;

static FxTestRuntimeBridge g_fx_test_bridge = {0};

#if defined(FX_CORE_PORT_ABI) && (FX_CORE_PORT_ABI >= 3u)
extern void fx_core_runtime_bind(void *runtime, const void *services);
#endif

void fx_test_runtime_bridge_reset(void) {
    memset(&g_fx_test_bridge, 0, sizeof(g_fx_test_bridge));
#ifdef FX_CORE_PORT_ABI
    g_fx_test_bridge.abi_version = FX_CORE_PORT_ABI;
#endif
}

void fx_test_runtime_bridge_bind(const FxTestRuntimeBridge *cfg) {
    if (!cfg) {
        fx_test_runtime_bridge_reset();
        return;
    }
    g_fx_test_bridge = *cfg;
#ifdef FX_CORE_PORT_ABI
    g_fx_test_bridge.abi_version = FX_CORE_PORT_ABI;
#endif
#if defined(FX_CORE_PORT_ABI) && (FX_CORE_PORT_ABI >= 3u)
    if (g_fx_test_bridge.runtime_storage || g_fx_test_bridge.services_storage) {
        fx_core_runtime_bind(g_fx_test_bridge.runtime_storage, g_fx_test_bridge.services_storage);
    }
#endif
}

const FxTestRuntimeBridge *fx_test_runtime_bridge_current(void) {
    return &g_fx_test_bridge;
}

#include "fenestra_native_scene.h"
static FxSceneLayerRegistry g_fx_test_bridge_scene_layers;
__attribute__((weak)) FxSceneLayerRegistry *fx_core_scene_layers(void) {
    return g_fx_test_bridge.scene_layers_storage
        ? (FxSceneLayerRegistry *)g_fx_test_bridge.scene_layers_storage
        : &g_fx_test_bridge_scene_layers;
}

__attribute__((weak)) int fx_core_has_patch_ddr(void) { return 0; }
__attribute__((weak)) FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) {
    (void)a; (void)e; (void)n; return FX_CAPABILITY;
}
