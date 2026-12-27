/* Core-owned read-only Observation worker supporting Template 1 (optional
 * per-target pure-data FxPortObservationProfile) and Template 2 (generic
 * host-defined 1..16 read-only segments across ALL EXPEED 7 targets). */
#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_native_rtos.h"

struct FxPortObservationState {
    _Atomic uint32_t created;
    _Atomic int32_t task;
    uint64_t activation_epoch;
    FxPortState *owner_state;
    _Alignas(16) uint8_t stack[16384];
};

static uint64_t obs_clock(void *context) {
    (void)context;
#if defined(__aarch64__)
    uint64_t value = 1u;
    __asm__ volatile("mrs %0,cntpct_el0" : "=r"(value));
    return value ? value : 1u;
#else
    return 1u;
#endif
}

static uint64_t obs_freq(void) {
#if defined(__aarch64__)
    uint64_t hz = 0u;
    __asm__ volatile("mrs %0,cntfrq_el0" : "=r"(hz));
    return (hz && hz <= UINT64_C(10000000000)) ? hz : UINT64_C(24000000);
#else
    return UINT64_C(24000000);
#endif
}

static int obs_read_normal(void *context, uint64_t address, uint32_t bytes,
                           uint8_t *out, uint64_t *par) {
    (void)context;
    return fx_rtos_read(address, bytes, out, par);
}

static int obs_verify_profile(const uint8_t *const *payloads, uint32_t count) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxPortObservationProfile *prof = svc ? svc->observation : 0;
    if (!prof || count != prof->segment_count || count < 10u) return 0;
    const uint8_t *pool = payloads[3];
    const uint8_t *manager = payloads[5];
    int ok = fx_ptp_get32(pool) == prof->verify_pool_w0 &&
             fx_ptp_get32(pool + 4u) == prof->verify_pool_w1 &&
             fx_ptp_get32(pool + 8u) == prof->verify_pool_stride &&
             fx_ptp_get32(pool + 12u) == prof->verify_pool_count &&
             fx_ptp_get64(pool + 16u) == prof->pool_start &&
             fx_ptp_get32(pool + 24u) == 1u &&
             fx_ptp_get32(pool + 28u) == 7u &&
             fx_ptp_get32(manager) == 1u &&
             fx_ptp_get64(manager + 16u) == prof->verify_mgr_entry;
    int eq = 1;
    if (prof->verify_seg_a0 < count && prof->verify_seg_a1 < count &&
        prof->segments[prof->verify_seg_a0].bytes == prof->segments[prof->verify_seg_a1].bytes) {
        if (memcmp(payloads[prof->verify_seg_a0], payloads[prof->verify_seg_a1],
                   prof->segments[prof->verify_seg_a0].bytes) != 0)
            eq = 0;
    }
    if (prof->verify_seg_b0 < count && prof->verify_seg_b1 < count &&
        prof->segments[prof->verify_seg_b0].bytes == prof->segments[prof->verify_seg_b1].bytes) {
        if (memcmp(payloads[prof->verify_seg_b0], payloads[prof->verify_seg_b1],
                   prof->segments[prof->verify_seg_b0].bytes) != 0)
            eq = 0;
    }
    return (ok ? 1 : 0) | (eq ? 2 : 0);
}

static FxObservationIO obs_build_io(FxPortState *s, FxPortObservationState *os) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxPortHal *hal = svc ? svc->hal : 0;
    const FxPortObservationProfile *prof = svc ? svc->observation : 0;
    FxPtp *p = fx_port_core_ptp(s);
    uint32_t p_lim = p ? fx_ptp_payload_limit(p) : FX_PTP_PAYLOAD;
    uint32_t max_r = p_lim > 16u ? p_lim - 16u : 0u;
    FxObservationIO io = {
        .context = os,
        .clock = obs_clock,
        .read = obs_read_normal,
        .frequency = obs_freq(),
        .boot = fx_port_menu_observation_boot(),
        .activation = os->activation_epoch ? os->activation_epoch : 1u,
        .connection = fx_port_menu_observation_disconnect_epoch(0),
        .build = {0},
        .segments = prof ? prof->segments : 0,
        .segment_count = prof ? prof->segment_count : 0u,
        .io_flags = prof ? prof->io_flags : 0u,
        .max_read_bytes = max_r,
        .reserved_io = 0u,
        .verify = (prof && (prof->io_flags & FX_OBS_IO_VERIFY_PAIR)) ? obs_verify_profile : 0,
    };
    if (hal && hal->comm.ptp_identity && hal->comm.ptp_identity->build)
        memcpy(io.build, hal->comm.ptp_identity->build, 32u);
    else if (svc && svc->board)
        memcpy(io.build, svc->board->application_sha256, 32u);
    return io;
}

static int obs_admitted(FxPortState *s) {
    FxPtp *p = fx_port_core_ptp(s);
    return p && fx_port_menu_ptp_active() && atomic_load_explicit(&p->enabled, memory_order_acquire);
}

static void obs_worker(void *argument) {
    FxPortObservationState *os = (FxPortObservationState *)argument;
    FxPortState *s = os->owner_state;
    for (;;) {
        FxObservation *rec = fx_port_menu_observation(0);
        if (rec) {
            FxObservationIO current = obs_build_io(s, os);
            fx_observation_step(rec, &current, obs_admitted(s));
        }
        (void)fx_port_task_delay_ticks(10u);
    }
}

static FxPortObservationState *obs_ensure_state(FxPortState *s) {
    if (!s) return 0;
    FxPortObservationState *os = __atomic_load_n(&s->obs_state, __ATOMIC_ACQUIRE);
    if (os) return os;
    FxPortObservationState *fresh = (FxPortObservationState *)fx_port_allocate((uint32_t)sizeof(*fresh));
    if (!fresh) return 0;
    memset(fresh, 0, sizeof(*fresh));
    fresh->owner_state = s;
    uint64_t act = fx_port_startup_token(s);
    fresh->activation_epoch = act ? act : 1u;
    FxPortObservationState *expected = 0;
    if (!__atomic_compare_exchange_n(&s->obs_state, &expected, fresh, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        fx_port_release(fresh);
        return expected;
    }
    return fresh;
}

static int obs_start_worker(FxPortObservationState *os) {
    if (!os) return 0;
    if (atomic_load_explicit(&os->task, memory_order_acquire) > 0) return 1;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&os->created, &zero, 1u,
            memory_order_acq_rel, memory_order_acquire))
        return atomic_load_explicit(&os->task, memory_order_acquire) > 0;
    FxPortTaskScope scope = {0};
    FxResult r = fx_port_task_start(&scope, obs_worker, os, os->stack, (uint32_t)sizeof(os->stack));
    if (r != FX_OK) {
        if (scope.id > 0) {
            atomic_store_explicit(&os->task, -scope.id, memory_order_release);
        } else {
            atomic_store_explicit(&os->created, 0u, memory_order_release);
        }
        return 0;
    }
    atomic_store_explicit(&os->task, scope.id, memory_order_release);
    return 1;
}

static uint32_t obs_t1_record_bytes(const FxPortObservationProfile *prof) {
    if (!prof || !prof->segments || !prof->segment_count || prof->segment_count > FX_OBS_MAX_SEGMENTS)
        return 0u;
    uint32_t total = 128u;
    for (uint32_t i = 0u; i < prof->segment_count; ++i) total += 48u + prof->segments[i].bytes;
    return total;
}

uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *in, uint32_t bytes,
                                     uint8_t *out, uint32_t *count) {
    uint32_t out_cap = *count;
    *count = 0u;
    if (!s) return FX_PTP_CLOSED;
    if (bytes < 4u) return FX_PTP_ARGUMENT;
    FxObservation *rec = fx_port_menu_observation(1);
    FxPortObservationState *os = obs_ensure_state(s);
    if (!rec || !os) return FX_PTP_BUSY;
    uint32_t op = fx_ptp_get32(in);
    FxObservationIO current = obs_build_io(s, os);
    if (op == FX_OBS_DESCRIBE) {
        if (bytes != 4u || out_cap < 224u) return FX_PTP_ARGUMENT;
        const FxPortServicesV4 *svc = fx_core_services();
        const FxPortBoardProfile *b = svc ? svc->board : 0;
        const FxPortObservationProfile *prof = svc ? svc->observation : 0;
        uint32_t caps = (prof ? prof->describe_caps : 13u) | FX_OBS_CAP_TEMPLATE2;
        uint32_t seg_count = prof ? prof->segment_count : 0u;
        uint32_t rec_bytes = obs_t1_record_bytes(prof);
        memset(out, 0, 224u);
        memcpy(out, "FXOV", 4u);
        fx_ptp_put32(out + 4u, 1u);
        fx_ptp_put32(out + 8u, 224u);
        fx_ptp_put32(out + 12u, caps);
        fx_ptp_put32(out + 16u, current.max_read_bytes ? current.max_read_bytes : 1008u);
        fx_ptp_put32(out + 20u, FX_OBS_BYTES);
        fx_ptp_put32(out + 24u, FX_OBS_MAX_DURATION_MS);
        fx_ptp_put32(out + 28u, seg_count);
        fx_ptp_put32(out + 32u, FX_OBS_RECORDS);
        fx_ptp_put32(out + 36u, FX_OBS_JOBS);
        fx_ptp_put32(out + 40u, prof ? FX_OBS_TEMPLATE_FIXED : FX_OBS_TEMPLATE_CUSTOM);
        fx_ptp_put32(out + 44u, rec_bytes);
        fx_ptp_put64(out + 48u, current.boot);
        fx_ptp_put64(out + 56u, current.activation);
        if (b) {
            memcpy(out + 64u, b->application_sha256, 32u);
            memcpy(out + 128u, b->module_identity, 32u);
        }
        memcpy(out + 96u, current.build, 32u);
        fx_ptp_put32(out + 160u, 1u); /* read-only */
        fx_ptp_put32(out + 164u, 1u); /* one retained capture */
        if (prof) {
            fx_ptp_put64(out + 168u, prof->pool_start);
            fx_ptp_put64(out + 176u, prof->pool_end);
        }
        *count = 224u;
        return FX_PTP_OK;
    }
    *count = out_cap;
    uint32_t result = fx_observation_request(rec, &current, in, bytes, out, count);
    if (result == FX_PTP_OK && (op == FX_OBS_ARM || op == FX_OBS_SNAPSHOT) && !obs_start_worker(os)) {
        rec->error = FX_PTP_UNSUPPORTED;
        fx_observation_cancel(rec, FX_OBS_SOURCE_ERROR);
        fx_observation_step(rec, &current, 0);
        *count = 0u;
        return FX_PTP_UNSUPPORTED;
    }
    return result;
}

void fx_port_observation_cancel(FxPortState *s, uint32_t reason) {
    (void)s;
    FxObservation *obs = fx_port_menu_observation(0);
    if (obs) fx_observation_cancel(obs, reason);
}

int fx_port_observation_quiesced(FxPortState *s) {
    (void)s;
    FxObservation *obs = fx_port_menu_observation(0);
    return !obs || fx_observation_quiesced(obs);
}
