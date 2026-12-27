#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static FxObservation s;
static FxObservationIO io;
static uint64_t now;
static uint8_t out[1024], req[44u + (FX_OBS_MAX_SEGMENTS + 1u) * 16u];
static pthread_barrier_t enter_bar, exit_bar;
static _Atomic int hold_read;
static int g_fail_read = 0;

static uint64_t clock_fn(void *p) {
    (void)p;
    return now;
}

static int read_fn(void *p, uint64_t addr, uint32_t bytes, uint8_t *dst, uint64_t *par) {
    (void)p;
    if (atomic_load(&hold_read)) {
        pthread_barrier_wait(&enter_bar);
        pthread_barrier_wait(&exit_bar);
    }
    if (g_fail_read) return 0;
    if (par) *par = (addr & ~UINT64_C(0xfff)) | 0x400u;
    memset(dst, 0x5au, bytes);
    return 1;
}

static void *step_thread(void *p) {
    (void)p;
    fx_observation_step(&s, &io, 1);
    return NULL;
}

static void init_io(void) {
    now = 1000u;
    g_fail_read = 0;
    atomic_store(&hold_read, 0);
    memset(&io, 0, sizeof(io));
    io.clock = clock_fn;
    io.read = read_fn;
    io.frequency = 1000000u;
    io.boot = 3u;
    io.activation = 5u;
    io.connection = 7u;
    io.max_read_bytes = 512u;
}

static uint64_t arm_custom(uint32_t nonce_hi, uint32_t nonce_lo, uint32_t seg_bytes,
                           uint32_t maximum, uint32_t flags, uint32_t expect_rc) {
    memset(req, 0, 60u);
    fx_ptp_put32(req, FX_OBS_ARM);
    fx_ptp_put32(req + 4u, nonce_lo);
    fx_ptp_put32(req + 8u, nonce_hi);
    req[19u] = 0x33u;
    fx_ptp_put32(req + 20u, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(req + 24u, 100u);
    fx_ptp_put32(req + 28u, 10000u);
    fx_ptp_put32(req + 32u, maximum);
    fx_ptp_put32(req + 36u, flags);
    fx_ptp_put32(req + 40u, 1u);
    fx_ptp_put64(req + 44u, UINT64_C(0x40300000));
    fx_ptp_put32(req + 52u, seg_bytes);
    uint32_t n = sizeof(out);
    uint32_t rc = fx_observation_request(&s, &io, req, 60u, out, &n);
    assert(rc == expect_rc);
    if (rc == FX_PTP_OK) {
        assert(n == FX_OBS_STATUS_BYTES && s.phase == FX_OBS_ARMED);
        return fx_ptp_get64(out + 16u);
    }
    return 0u;
}

static void release_job(uint64_t cid) {
    uint8_t tq[28];
    fx_ptp_put32(tq, FX_OBS_RELEASE);
    fx_ptp_put64(tq + 4u, cid);
    fx_ptp_put64(tq + 12u, io.boot);
    fx_ptp_put64(tq + 20u, io.activation);
    uint32_t n = sizeof(out);
    assert(fx_observation_request(&s, &io, tq, sizeof(tq), out, &n) == FX_PTP_OK && s.phase == FX_OBS_IDLE);
}

int main(void) {
    for (uint32_t k = 0u; k < 180u; ++k) {
        /* 1. Complete 128-slot circular nonce-ring capacity & eviction reclamation + 8-segment cap. */
        fx_observation_init(&s);
        init_io();
        uint64_t prev_cid = 0u;
        for (uint32_t i = 0u; i < FX_OBS_JOBS; ++i) {
            uint64_t cid = arm_custom(k + 1u, i + 1u, 16u, 1u, 0u, FX_PTP_OK);
            assert(cid != 0u && cid != prev_cid);
            prev_cid = cid;
            fx_observation_step(&s, &io, 1);
            assert(s.phase == FX_OBS_COMPLETE && s.reason == FX_OBS_LIMIT_COUNT);
            release_job(cid);
            now += 10u;
        }
        assert(s.jobs == FX_OBS_JOBS);
        /* Slot 0 and slot 127 are both present in the full 128-entry ring -> FX_PTP_STALE. */
        (void)arm_custom(k + 1u, 1u, 16u, 1u, 0u, FX_PTP_STALE);
        (void)arm_custom(k + 1u, FX_OBS_JOBS, 16u, 1u, 0u, FX_PTP_STALE);

        /* Job 129 evicts slot 0 (nonce_lo=1), while nonce_lo=2..129 stay STALE! */
        uint64_t cid129 = arm_custom(k + 1u, FX_OBS_JOBS + 1u, 16u, 1u, 0u, FX_PTP_OK);
        fx_observation_step(&s, &io, 1);
        assert(s.phase == FX_OBS_COMPLETE);
        release_job(cid129);
        assert(s.jobs == FX_OBS_JOBS + 1u);
        (void)arm_custom(k + 1u, 2u, 16u, 1u, 0u, FX_PTP_STALE);
        (void)arm_custom(k + 1u, FX_OBS_JOBS + 1u, 16u, 1u, 0u, FX_PTP_STALE);
        /* Reclaimed slot 0 (nonce_lo=1) can now be re-armed cleanly! */
        uint64_t cid_reclaim = arm_custom(k + 1u, 1u, 16u, 1u, 0u, FX_PTP_OK);
        fx_observation_step(&s, &io, 1);
        release_job(cid_reclaim);

        /* Verify FX_OBS_MAX_SEGMENTS (8 accepted, 9 rejected) + FX_OBS_LIMIT_BYTES saturation. */
        memset(req, 0, sizeof(req));
        fx_ptp_put32(req, FX_OBS_ARM);
        fx_ptp_put32(req + 4u, 9001u);
        fx_ptp_put32(req + 8u, k + 1u);
        req[19u] = 0x33u;
        fx_ptp_put32(req + 20u, FX_OBS_TEMPLATE_CUSTOM);
        fx_ptp_put32(req + 24u, 100u);
        fx_ptp_put32(req + 28u, 10000u);
        fx_ptp_put32(req + 32u, 1u);
        fx_ptp_put32(req + 40u, FX_OBS_MAX_SEGMENTS + 1u);
        for (uint32_t si = 0u; si < FX_OBS_MAX_SEGMENTS + 1u; ++si) {
            fx_ptp_put64(req + 44u + si * 16u, UINT64_C(0x40300000) + si * 32u);
            fx_ptp_put32(req + 52u + si * 16u, 16u);
        }
        uint32_t n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 44u + (FX_OBS_MAX_SEGMENTS + 1u) * 16u, out, &n) == FX_PTP_ARGUMENT);
        fx_ptp_put32(req + 40u, FX_OBS_MAX_SEGMENTS);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 44u + FX_OBS_MAX_SEGMENTS * 16u, out, &n) == FX_PTP_OK);
        uint64_t cid8 = fx_ptp_get64(out + 16u);
        fx_observation_step(&s, &io, 1);
        assert(s.phase == FX_OBS_COMPLETE && s.records == 1u);
        release_job(cid8);

        /* 2. 5-mode asynchronous stop / identity / read-fault / disconnect / time controls (900 total). */
        for (uint32_t mode = 0u; mode < 5u; ++mode) {
            fx_observation_init(&s);
            init_io();
            (void)arm_custom(k + 1000u, mode + 1u, 32u, 8u, mode == 4u ? FX_OBS_ALLOW_DISCONNECT : 0u, FX_PTP_OK);

            if (mode == 0u) {
                io.activation++;
                fx_observation_step(&s, &io, 1);
            } else if (mode == 1u) {
                g_fail_read = 1;
                fx_observation_step(&s, &io, 1);
            } else if (mode == 2u) {
                io.connection++;
                fx_observation_step(&s, &io, 1);
            } else if (mode == 3u) {
                now = s.deadline;
                fx_observation_step(&s, &io, 1);
            } else {
                /* ALLOW_DISCONNECT survives connection change, then async cancel while pinned in read_fn! */
                io.connection++;
                fx_observation_step(&s, &io, 1);
                assert(s.phase == FX_OBS_RUNNING && s.records == 1u);
                now = s.next;
                pthread_t th;
                pthread_barrier_init(&enter_bar, NULL, 2);
                pthread_barrier_init(&exit_bar, NULL, 2);
                atomic_store(&hold_read, 1);
                assert(pthread_create(&th, NULL, step_thread, NULL) == 0);
                pthread_barrier_wait(&enter_bar);
                assert(fx_observation_quiesced(&s) == 0);
                fx_observation_cancel(&s, FX_OBS_HOST_STOP);
                atomic_store(&hold_read, 0);
                pthread_barrier_wait(&exit_bar);
                assert(pthread_join(th, NULL) == 0);
                pthread_barrier_destroy(&exit_bar);
                pthread_barrier_destroy(&enter_bar);
            }

            static const uint32_t want_phase[5] = {
                FX_OBS_CANCELLED, FX_OBS_FAULT, FX_OBS_CANCELLED, FX_OBS_EXPIRED, FX_OBS_CANCELLED
            };
            static const uint32_t want_reason[5] = {
                FX_OBS_LOCAL_REVOKE, FX_OBS_SOURCE_ERROR, FX_OBS_DISCONNECTED, FX_OBS_LIMIT_TIME, FX_OBS_HOST_STOP
            };
            assert(s.phase == want_phase[mode]);
            assert(s.reason == want_reason[mode]);
            assert(fx_observation_quiesced(&s) == 1);
        }
    }

    printf("PASS 180 complete 128-slot nonce-ring capacity/reclamation cycles and 900 asynchronous stop/identity/fault/disconnect/time controls\n");
    return 0;
}
