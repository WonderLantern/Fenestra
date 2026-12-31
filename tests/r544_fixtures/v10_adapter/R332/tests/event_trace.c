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
static uint8_t out[1024], req[80];
static pthread_barrier_t enter_bar, exit_bar;
static _Atomic int hold_clock;
static int g_verify_rc = 3;

static uint64_t clock_fn(void *p) {
    (void)p;
    if (atomic_load(&hold_clock)) {
        pthread_barrier_wait(&enter_bar);
        pthread_barrier_wait(&exit_bar);
    }
    return now;
}

static int read_fn(void *p, uint64_t addr, uint32_t bytes, uint8_t *dst, uint64_t *par) {
    (void)p;
    if (par) *par = (addr & ~UINT64_C(0xfff)) | 0x400u;
    for (uint32_t i = 0u; i < bytes; ++i) dst[i] = (uint8_t)((addr + i) & 0xffu);
    return 1;
}

static int verify_fn(const uint8_t *const *payloads, uint32_t count) {
    (void)payloads;
    return count == 2u ? g_verify_rc : 0;
}

static void *step_thread(void *p) {
    (void)p;
    fx_observation_step(&s, &io, 1);
    return NULL;
}

static void fill_arm_t1(uint32_t seed, uint32_t period_ms, uint32_t duration_ms, uint32_t maximum, uint32_t flags) {
    memset(req, 0, sizeof(req));
    fx_ptp_put32(req, FX_OBS_ARM);
    fx_ptp_put32(req + 4u, seed + 1u);
    req[19u] = 0x32u;
    fx_ptp_put32(req + 20u, FX_OBS_TEMPLATE_FIXED);
    fx_ptp_put32(req + 24u, period_ms);
    fx_ptp_put32(req + 28u, duration_ms);
    fx_ptp_put32(req + 32u, maximum);
    fx_ptp_put32(req + 36u, flags);
    fx_ptp_put32(req + 40u, 0u);
}

static void fill_arm_t2(uint32_t seed, uint64_t addr0, uint32_t bytes0, uint64_t addr1, uint32_t bytes1) {
    memset(req, 0, sizeof(req));
    fx_ptp_put32(req, FX_OBS_ARM);
    fx_ptp_put32(req + 4u, seed + 1u);
    req[19u] = 0x52u;
    fx_ptp_put32(req + 20u, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(req + 24u, 100u);
    fx_ptp_put32(req + 28u, 1000u);
    fx_ptp_put32(req + 32u, 4u);
    fx_ptp_put32(req + 36u, 0u);
    fx_ptp_put32(req + 40u, 2u);
    fx_ptp_put64(req + 44u, addr0);
    fx_ptp_put32(req + 52u, bytes0);
    fx_ptp_put64(req + 60u, addr1);
    fx_ptp_put32(req + 68u, bytes1);
}

static void send_ticket_op(uint32_t op, uint64_t cid, uint32_t expect_rc) {
    uint8_t tq[28];
    fx_ptp_put32(tq, op);
    fx_ptp_put64(tq + 4u, cid);
    fx_ptp_put64(tq + 12u, io.boot);
    fx_ptp_put64(tq + 20u, io.activation);
    uint32_t n = sizeof(out);
    assert(fx_observation_request(&s, &io, tq, sizeof(tq), out, &n) == expect_rc);
}

int main(void) {
    static const FxObservationSegment t1_segs[2] = {
        {UINT64_C(0x40100000), 32u, 0u},
        {UINT64_C(0x40101000), 16u, 0u},
    };
    const uint32_t t1_rec_bytes = 128u + (48u + 32u) + (48u + 16u);

    for (uint32_t k = 0u; k < 900u; ++k) {
        fx_observation_init(&s);
        now = 1000u + (uint64_t)k * 1000u;
        memset(&io, 0, sizeof(io));
        io.clock = clock_fn;
        io.read = read_fn;
        io.verify = verify_fn;
        io.frequency = 1000000u;
        io.boot = 3u;
        io.activation = 5u;
        io.connection = 7u;
        io.segments = t1_segs;
        io.segment_count = 2u;
        io.io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR;
        io.max_read_bytes = 512u;
        g_verify_rc = (k & 1u) ? 3 : 1;

        /* 1. Arm Template-1 capture and verify deterministic header/id/framing. */
        fill_arm_t1(k, 100u, 2000u, 4u, 0u);
        uint32_t n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 44u, out, &n) == FX_PTP_OK);
        assert(n == FX_OBS_STATUS_BYTES && memcmp(out, "FXO1", 4u) == 0 && s.phase == FX_OBS_ARMED);
        uint64_t cid1 = fx_ptp_get64(out + 16u);
        assert(cid1 != 0u);

        /* 2. True concurrent authorized step holds s.lock in its clock callback. */
        pthread_t th;
        pthread_barrier_init(&enter_bar, NULL, 2);
        pthread_barrier_init(&exit_bar, NULL, 2);
        atomic_store(&hold_clock, 1);
        assert(pthread_create(&th, NULL, step_thread, NULL) == 0);
        pthread_barrier_wait(&enter_bar);

        /* While s.lock is held: request() MUST return FX_PTP_BUSY and quiesced() MUST return 0. */
        send_ticket_op(FX_OBS_STATUS, cid1, FX_PTP_BUSY);
        assert(fx_observation_quiesced(&s) == 0);

        atomic_store(&hold_clock, 0);
        pthread_barrier_wait(&exit_bar);
        assert(pthread_join(th, NULL) == 0);
        pthread_barrier_destroy(&exit_bar);
        pthread_barrier_destroy(&enter_bar);

        assert(s.records == 1u && s.used == t1_rec_bytes && s.phase == FX_OBS_RUNNING);
        assert(memcmp(s.data, "FXOR", 4u) == 0 && fx_ptp_get32(s.data + 8u) == t1_rec_bytes);
        assert(fx_ptp_get32(s.data + 80u) == ((k & 1u) ? 1u : 0u));

        /* 3. Verify-failure (rc=0) transitions to FX_OBS_FAULT / FX_OBS_SOURCE_ERROR. */
        now = s.next;
        g_verify_rc = 0;
        fx_observation_step(&s, &io, 1);
        assert(s.phase == FX_OBS_FAULT && s.reason == FX_OBS_SOURCE_ERROR && s.error == FX_PTP_INTEGRITY);
        assert(fx_observation_quiesced(&s) == 1);

        /* READ bounded check + uint32 wraparound rejection, then RELEASE. */
        uint8_t rd[36];
        fx_ptp_put32(rd, FX_OBS_READ);
        fx_ptp_put64(rd + 4u, cid1);
        fx_ptp_put64(rd + 12u, io.boot);
        fx_ptp_put64(rd + 20u, io.activation);
        fx_ptp_put32(rd + 28u, UINT32_MAX - 4u);
        fx_ptp_put32(rd + 32u, 16u);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, rd, sizeof(rd), out, &n) == FX_PTP_ARGUMENT);
        fx_ptp_put32(rd + 28u, 0u);
        fx_ptp_put32(rd + 32u, t1_rec_bytes);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, rd, sizeof(rd), out, &n) == FX_PTP_OK && n == t1_rec_bytes);
        assert(memcmp(out, s.data, t1_rec_bytes) == 0);
        send_ticket_op(FX_OBS_RELEASE, cid1, FX_PTP_OK);
        assert(s.phase == FX_OBS_IDLE);

        /* 4. Template-2 custom multi-segment capture + idempotent replay vs mutated-param rejection + stale nonce. */
        fill_arm_t2(k, UINT64_C(0x40200000) + k * 16u, 24u, UINT64_C(0x40210000), 16u);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 76u, out, &n) == FX_PTP_OK);
        uint64_t cid2 = fx_ptp_get64(out + 16u);
        assert(cid2 != 0u && cid2 != cid1);
        /* Idempotent replay with identical params succeeds with same cid2. */
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 76u, out, &n) == FX_PTP_OK && fx_ptp_get64(out + 16u) == cid2);
        /* Mutating custom segment bytes with same active nonce MUST return FX_PTP_ARGUMENT. */
        fx_ptp_put32(req + 68u, 20u);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 76u, out, &n) == FX_PTP_ARGUMENT);
        /* Step once, cancel, quiesce, release, verify nonce replay returns FX_PTP_STALE. */
        fx_observation_step(&s, &io, 1);
        assert(s.records == 1u && s.phase == FX_OBS_RUNNING);
        fx_observation_cancel(&s, FX_OBS_HOST_STOP);
        fx_observation_step(&s, &io, 1);
        assert(s.phase == FX_OBS_CANCELLED && s.reason == FX_OBS_HOST_STOP && fx_observation_quiesced(&s));
        send_ticket_op(FX_OBS_RELEASE, cid2, FX_PTP_OK);
        fill_arm_t2(k, UINT64_C(0x40200000) + k * 16u, 24u, UINT64_C(0x40210000), 16u);
        n = sizeof(out);
        assert(fx_observation_request(&s, &io, req, 76u, out, &n) == FX_PTP_STALE);
    }

    printf("PASS 900 Core observation Template-1/Template-2 captures, verify gates, and true-thread lock contention sequences\n");
    return 0;
}
