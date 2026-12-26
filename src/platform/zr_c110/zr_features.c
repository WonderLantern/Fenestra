/* Nikon ZR optional feature hooks (observation, capture, sensor/event trace).
 * Keeps src/platform/common/ free of ZR-specific macros and extensions. */
#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_c110_observation.h"
#ifdef FX_C110_CAPTURE_EXPERIMENT
#include "fenestra_c110_capture_menu.h"
_Static_assert(FX_PORT_STOCK_TEXT_COUNT + 26u == FX_C110_CAPTURE_TEXT0,
               "ZR capture text base must immediately follow core menu text IDs");
#endif
#ifdef FX_C110_SENSOR_TRACE
#include "sensor_trace_native.h"
#endif
#ifdef FX_C110_EVENT_TRACE
#include "event_trace_native.h"
#include "frame_sample_native.h"
#endif

typedef struct FxZrFeatureState {
    FxC110Observation observation;
#ifdef FX_C110_CAPTURE_EXPERIMENT
    _Atomic(FxC110CaptureMenu *) capture;
    _Atomic uint32_t capture_init;
#endif
#ifdef FX_C110_SENSOR_TRACE
    _Atomic(FxSensorTrace *) sensor_trace;
    _Atomic uint32_t sensor_trace_created;
#endif
#ifdef FX_C110_EVENT_TRACE
    _Atomic(FxEventTrace *) event_trace;
    _Atomic uint32_t event_trace_created;
#endif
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

static void zr_free_capture(FxZrFeatureState *fs);
static void zr_free_sensor_trace(FxZrFeatureState *fs);
static void zr_free_event_trace(FxZrFeatureState *fs);

static void zr_on_state_free(FxPortState *s) {
    if (!s || !s->feature_state) return;
    FxZrFeatureState *fs = (FxZrFeatureState *)s->feature_state;
    if (atomic_load_explicit(&fs->observation.task, memory_order_acquire) > 0)
        return;
    zr_free_sensor_trace(fs);
    zr_free_event_trace(fs);
    zr_free_capture(fs);
    fx_port_release(fs);
    s->feature_state = 0;
}

static int zr_check_attach_prereqs(FxPortState *s) {
    (void)s;
    return *(volatile uint32_t *)(uintptr_t)FX_PORT_LOCALE_INDEX_ADDR < FX_PORT_LANGUAGES;
}

static FxNativePage *zr_lookup_page(FxPortState *s, uint32_t group, uint32_t id, int *handled) {
    (void)s;
#ifdef FX_C110_CAPTURE_EXPERIMENT
    if (group == 2u && id == 285u) {
        FxNativePage *p = fx_port_stock_page(group, id);
        fx_c110_capture_menu_attach(p);
        *handled = 1;
        return p;
    }
#else
    (void)group;
    (void)id;
    (void)handled;
#endif
    return 0;
}

static int zr_lookup_text(FxPortState *s, int32_t id, const uint16_t **text, uint32_t *bytes) {
    (void)s;
#ifdef FX_C110_CAPTURE_EXPERIMENT
    if (id >= (int32_t)FX_C110_CAPTURE_TEXT0 &&
        id < (int32_t)(FX_C110_CAPTURE_TEXT0 + FX_VIDEO_MAX_MODES)) {
        FxC110CaptureMenu *capture = fx_c110_capture_menu();
        uint32_t index = (uint32_t)id - FX_C110_CAPTURE_TEXT0;
        static const uint16_t empty[] = u"";
        *text = empty;
        *bytes = 0u;
        if (capture && atomic_load_explicit(&capture->ready, memory_order_acquire) &&
            index < capture->hooks.configuration->count) {
            *text = capture->labels[index];
            uint32_t len = 0u;
            while (len < 47u && (*text)[len]) ++len;
            *bytes = len * 2u;
        }
        return 1;
    }
#else
    (void)id;
    (void)text;
    (void)bytes;
#endif
    return 0;
}

static void zr_on_shutdown_stop(FxPortState *s) {
    (void)s;
    fx_c110_observation_cancel(FX_OBS_LOCAL_REVOKE);
#ifdef FX_C110_CAPTURE_EXPERIMENT
    fx_c110_capture_stop();
#endif
}

static int zr_extra_quiesced(FxPortState *s) {
    (void)s;
    return fx_c110_observation_quiesced()
#ifdef FX_C110_CAPTURE_EXPERIMENT
           && fx_c110_capture_stopped()
#endif
           ;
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

static void zr_on_loader_tick(FxPortState *s) {
    (void)s;
#ifdef FX_C110_CAPTURE_EXPERIMENT
    if (fx_c110_capture_poll()) fx_c110_capture_stop();
#endif
}

const FxPortFeatureHooks fx_zr_feature_hooks = {
    .on_state_init = zr_on_state_init,
    .on_state_free = zr_on_state_free,
    .check_attach_prereqs = zr_check_attach_prereqs,
    .lookup_page = zr_lookup_page,
    .lookup_text = zr_lookup_text,
    .on_shutdown_stop = zr_on_shutdown_stop,
    .extra_quiesced = zr_extra_quiesced,
    .on_ptp_disconnect = zr_on_ptp_disconnect,
    .on_ptp_revoke = zr_on_ptp_revoke,
    .ptp_backend_extra = zr_ptp_backend_extra,
    .on_loader_tick = zr_on_loader_tick,
};

FxC110Observation *fx_c110_menu_observation(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    return fs ? &fs->observation : 0;
}

uint64_t fx_c110_observation_activation(void) {
    FxPortState *s = fx_port_state();
    return s ? fx_port_startup_token(s) : 0u;
}

int fx_c110_menu_modules_active(void) {
    FxPortState *s = fx_port_state();
    return s && atomic_load_explicit(&s->phase, memory_order_acquire) == 2u &&
           !fx_startup_service_shutting_down(fx_port_core_startup(s));
}

int fx_c110_menu_ui_ready(void) { return fx_port_menu_ui_ready(); }

void fx_c110_menu_observer_fault(FxResult error) {
    (void)error;
    if (fx_port_state()) fx_c110_observation_cancel(FX_OBS_SOURCE_ERROR);
}

#ifdef FX_C110_CAPTURE_EXPERIMENT
static void zr_free_capture(FxZrFeatureState *fs) {
    FxC110CaptureMenu *cap = atomic_exchange_explicit(&fs->capture, 0, memory_order_acq_rel);
    if (cap && !atomic_load_explicit(&cap->text_region.domain, memory_order_acquire) &&
        !atomic_load_explicit(&cap->ready, memory_order_acquire)) {
        if (cap->hooks.configuration) fx_port_release(cap->hooks.configuration);
        fx_port_release(cap);
    }
}

FxC110CaptureMenu *fx_c110_capture_menu(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    return fs ? atomic_load_explicit(&fs->capture, memory_order_acquire) : 0;
}

FxC110CaptureMenu *fx_c110_capture_create(void) {
    FxPortState *s = fx_port_state();
    FxZrFeatureState *fs = zr_fs(s);
    if (!fs || !fx_c110_menu_modules_active()) return 0;
    for (;;) {
        FxC110CaptureMenu *cur = atomic_load_explicit(&fs->capture, memory_order_acquire);
        if (cur) return cur;
        if (atomic_load_explicit(&fs->capture_init, memory_order_acquire) == 1u)
            continue;
        uint32_t zero = 0u;
        if (!atomic_compare_exchange_weak_explicit(&fs->capture_init, &zero, 1u,
                memory_order_acq_rel, memory_order_acquire))
            continue;
        cur = atomic_load_explicit(&fs->capture, memory_order_acquire);
        if (cur) {
            atomic_store_explicit(&fs->capture_init, 2u, memory_order_release);
            return cur;
        }
        FxAllocationObserver obs = fx_account_observer(
            fx_shared_account_row(&fx_port_core_accounts(s)->state, "video.adapter"));
        FxC110CaptureMenu *created = fx_port_allocate((uint32_t)sizeof(*created));
        if (!created) {
            atomic_store_explicit(&fs->capture_init, 0u, memory_order_release);
            return 0;
        }
        memset(created, 0, sizeof(*created));
        created->allocation_observer = obs;
        fx_allocation_observe(obs, (uint32_t)sizeof(*created), FX_ALLOC_REQUESTED);
        if (fx_native_text_regions_add(fx_port_core_text_regions(s), &created->text_region,
                                       created, sizeof(*created)) != FX_OK) {
            fx_port_release(created);
            fx_allocation_observe(obs, (uint32_t)sizeof(*created), FX_ALLOC_FREE_PENDING);
            atomic_store_explicit(&fs->capture_init, 0u, memory_order_release);
            return 0;
        }
        fx_allocation_observe(obs, (uint32_t)sizeof(*created), FX_ALLOC_PUBLISHED);
        atomic_store_explicit(&fs->capture, created, memory_order_release);
        atomic_store_explicit(&fs->capture_init, 2u, memory_order_release);
        return created;
    }
}

const uint32_t fx_c110_capture_menu_metadata[] = {
    0x4658434du, 2u, (uint32_t)offsetof(FxZrFeatureState, capture),
    (uint32_t)(offsetof(FxC110CaptureMenu, hooks) + offsetof(FxC110CaptureHooks, mode)),
    (uint32_t)(offsetof(FxC110CaptureMenu, hooks) + offsetof(FxC110CaptureHooks, fault)),
    (uint32_t)offsetof(FxC110CaptureMenu, revision), (uint32_t)offsetof(FxC110CaptureMenu, ready),
    (uint32_t)offsetof(FxC110CaptureMenu, stopping), (uint32_t)offsetof(FxC110CaptureMenu, stop_ack),
    (uint32_t)offsetof(FxC110CaptureMenu, menu_attached), (uint32_t)offsetof(FxC110CaptureMenu, last_result)
};
#else
static void zr_free_capture(FxZrFeatureState *fs) { (void)fs; }
#endif

#ifdef FX_C110_SENSOR_TRACE
static void zr_free_sensor_trace(FxZrFeatureState *fs) {
    FxSensorTrace *st = atomic_exchange_explicit(&fs->sensor_trace, 0, memory_order_acq_rel);
    if (st && fx_sensor_trace_quiesced(st)) fx_port_release(st);
}

FxSensorTrace *fx_c110_menu_sensor_trace(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    return fs ? atomic_load_explicit(&fs->sensor_trace, memory_order_acquire) : 0;
}

FxSensorTrace *fx_c110_menu_sensor_trace_create(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    if (!fs) return 0;
    FxSensorTrace *trace = atomic_load_explicit(&fs->sensor_trace, memory_order_acquire);
    if (trace) return trace;
    FxSensorTrace *fresh = fx_port_allocate((uint32_t)sizeof(*fresh));
    if (!fresh) return 0;
    fx_sensor_trace_init(fresh);
    FxSensorTrace *expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&fs->sensor_trace, &expected, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_release(fresh);
        return expected;
    }
    atomic_store_explicit(&fs->sensor_trace_created, 1u, memory_order_release);
    return fresh;
}

const uint32_t fx_c110_sensor_trace_owner_metadata[] = {
    0x4658544fu, 1u, (uint32_t)offsetof(FxZrFeatureState, sensor_trace),
    (uint32_t)offsetof(FxZrFeatureState, sensor_trace_created)
};
#else
static void zr_free_sensor_trace(FxZrFeatureState *fs) { (void)fs; }
#endif

#ifdef FX_C110_EVENT_TRACE
static void zr_free_event_trace(FxZrFeatureState *fs) {
    FxEventTrace *et = atomic_exchange_explicit(&fs->event_trace, 0, memory_order_acq_rel);
    if (et && fx_event_trace_quiesced(et) &&
        !atomic_load_explicit(&et->frame.accepting, memory_order_acquire) &&
        !atomic_load_explicit(&et->frame.lock, memory_order_acquire))
        fx_port_release(et);
}

FxEventTrace *fx_c110_menu_event_trace(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    return fs ? atomic_load_explicit(&fs->event_trace, memory_order_acquire) : 0;
}

FxEventTrace *fx_c110_menu_event_trace_create(void) {
    FxZrFeatureState *fs = zr_fs(fx_port_state());
    if (!fs) return 0;
    FxEventTrace *trace = atomic_load_explicit(&fs->event_trace, memory_order_acquire);
    if (trace) return trace;
    FxEventTrace *fresh = fx_port_allocate((uint32_t)sizeof(*fresh));
    if (!fresh) return 0;
    fx_event_trace_init(fresh);
    FxEventTrace *expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&fs->event_trace, &expected, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_release(fresh);
        return expected;
    }
    atomic_store_explicit(&fs->event_trace_created, 1u, memory_order_release);
    return fresh;
}

const uint32_t fx_c110_event_trace_owner_metadata[] = {
    0x4658454fu, 1u, (uint32_t)offsetof(FxZrFeatureState, event_trace),
    (uint32_t)offsetof(FxZrFeatureState, event_trace_created)
};
#else
static void zr_free_event_trace(FxZrFeatureState *fs) { (void)fs; }
#endif
