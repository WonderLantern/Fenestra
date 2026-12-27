/* Transitional Nikon ZR observation + locale hook bridge (removed in FxCorePort v4). */
#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_c110_observation.h"

typedef struct FxZrFeatureState {
    FxC110Observation observation;
} FxZrFeatureState;

static FxZrFeatureState *zr_fs(FxPortState *s) {
    return s ? (FxZrFeatureState *)s->feature_state : 0;
}

static int zr_on_state_init(FxPortState *s) {
    FxZrFeatureState *fs = fx_port_allocate((uint32_t)sizeof(*fs));
    if (!fs) return 0;
    memset(fs, 0, sizeof(*fs));
    fx_c110_observation_init(&fs->observation);
    s->feature_state = fs;
    return 1;
}

static void zr_on_state_free(FxPortState *s) {
    if (!s || !s->feature_state) return;
    FxZrFeatureState *fs = (FxZrFeatureState *)s->feature_state;
    if (atomic_load_explicit(&fs->observation.task, memory_order_acquire) > 0)
        return;
    fx_port_release(fs);
    s->feature_state = 0;
}

static int zr_check_attach_prereqs(FxPortState *s) {
    (void)s;
    return *(volatile uint32_t *)(uintptr_t)FX_PORT_LOCALE_INDEX_ADDR < FX_PORT_LANGUAGES;
}

static void zr_on_shutdown_stop(FxPortState *s) {
    (void)s;
    fx_c110_observation_cancel(FX_OBS_LOCAL_REVOKE);
}

static int zr_extra_quiesced(FxPortState *s) {
    (void)s;
    return fx_c110_observation_quiesced();
}

static void zr_on_ptp_disconnect(FxPortState *s) {
    (void)s;
    fx_c110_observation_disconnect();
}

static void zr_on_ptp_revoke(FxPortState *s) {
    (void)s;
    fx_c110_observation_cancel(FX_OBS_LOCAL_REVOKE);
}

static uint32_t zr_ptp_backend_extra(FxPortState *s, uint16_t op, const uint8_t *in,
                                     uint32_t bytes, uint8_t *out, uint32_t *count, int *handled) {
    (void)s;
    if (op == FX_PTP_OBSERVATION) {
        *handled = 1;
        return fx_c110_observation_request(in, bytes, out, count);
    }
    return 0u;
}

const FxPortFeatureHooks fx_zr_feature_hooks = {
    .on_state_init = zr_on_state_init,
    .on_state_free = zr_on_state_free,
    .check_attach_prereqs = zr_check_attach_prereqs,
    .on_shutdown_stop = zr_on_shutdown_stop,
    .extra_quiesced = zr_extra_quiesced,
    .on_ptp_disconnect = zr_on_ptp_disconnect,
    .on_ptp_revoke = zr_on_ptp_revoke,
    .ptp_backend_extra = zr_ptp_backend_extra,
};

FxC110Observation *fx_c110_menu_observation(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    return fs ? &fs->observation : 0;
}

uint64_t fx_c110_observation_activation(void) {
    FxPortState *s = fx_port_state();
    return s ? fx_port_startup_token(s) : 0u;
}
