#ifndef FENESTRA_NATIVE_SCENE_H
#define FENESTRA_NATIVE_SCENE_H
#include "fenestra_scene.h"
#include "fenestra_native_display.h"
#ifndef FX_SCENE_MAX_LAYERS
#define FX_SCENE_MAX_LAYERS 8u
#endif
typedef struct {
    _Atomic uint32_t lock;
    uint32_t count,slot_mask,reserved;
    uint64_t seq;
    void *layers[FX_SCENE_MAX_LAYERS];
    /* global_pad stores an optional un-restored baseline tag (bit 31 set | FNV-31 of
     * surface+target) when !owns_target prevents hardware restore; layout is unchanged. */
    uint32_t global_attach_count,global_orig_visible,global_orig_target_enabled,global_pad;
    void *global_surface;
} FxSceneLayerRegistry;
/* Internal retained provider state, not a module wire format. */
typedef struct FxNativeSceneState FxNativeSceneState;
#define FX_NATIVE_SCENE_BUDGET (64u*1024u*1024u)
typedef struct {
    FxProviderContext retained;FxAllocationObserver observer;
    _Atomic(FxNativeSceneState *) head,active;
    uint64_t used,peak,contexts,published;
} FxNativeSceneBudget;
struct FxNativeSceneState {
    FxPlatformOwner *owner;uint64_t token;
    _Atomic uint64_t gate;
    _Atomic uint32_t page;
    uint32_t registered,reference;
    _Atomic uint32_t retired;
    uint32_t error;
    FxSceneStore store;FxNativeDisplay display;
    FxAllocationObserver observer;uint32_t retained_mask;
    FxNativeSceneBudget *budget;FxNativeSceneState *next;
    uint32_t z_order,layer_slot; /* Multi-module Z-order compositor fields (SL-21). */
    uint64_t reg_seq;
};
typedef struct {
    uint32_t count;
    FxNativeSceneState *layers[FX_SCENE_MAX_LAYERS];
} FxNativeSceneLayerSnapshot;

FxResult fx_native_scene_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,
    uint64_t *,const FxServiceRequest *,FxServiceReply *);
void fx_native_scene_closed(FxPlatformOwner *,uint32_t native_page);
void fx_native_scene_poll(FxPlatformOwner *);
int fx_native_scene_needs_poll(FxPlatformOwner *);
FxResult fx_native_scene_layers_snapshot(FxNativeSceneLayerSnapshot *out);
void fx_native_scene_layers_reset(void);
#endif
