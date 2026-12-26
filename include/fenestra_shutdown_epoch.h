#ifndef FENESTRA_SHUTDOWN_EPOCH_H
#define FENESTRA_SHUTDOWN_EPOCH_H
#include <stdatomic.h>
#include <stdint.h>

/* Single-word atomic shutdown state machine:
 *   bits [31:2] = monotonic generation stepping by 4 (never 0 once started)
 *   bit 0       = ACTIVE (shutdown requested or completed without cancel)
 *   bit 1       = CLEANUP (cleanup window open for flag removal & NVM flush)
 *
 * Ownership:
 * - Sysc thread only transitions epoch via fx_sd_begin / fx_sd_cancel /
 *   fx_sd_end_cleanup and waits on fx_sd_completed. Sysc never polls NVM I/O
 *   or mutates startup journal state.
 * - The single startup/loader worker owns stop(), force NVM flush,
 *   clean_shutdown(), and publishing (ep & ~3u) to done_epoch. */
enum {
    FX_SD_ACTIVE = 1u,
    FX_SD_CLEANUP = 2u,
    FX_SD_STEP = 4u
};
#define FX_SD_GEN_MASK (~UINT32_C(3))

static inline uint32_t fx_sd_gen(uint32_t ep) { return ep & FX_SD_GEN_MASK; }
static inline int fx_sd_is_active_word(uint32_t ep) { return (int)(ep & FX_SD_ACTIVE); }
static inline int fx_sd_is_active(const _Atomic uint32_t *epoch) {
    return epoch && fx_sd_is_active_word(atomic_load_explicit(epoch, memory_order_acquire));
}
static inline int fx_sd_same_active(const _Atomic uint32_t *epoch, uint32_t ep) {
    if (!epoch || !ep) return 0;
    uint32_t cur = atomic_load_explicit(epoch, memory_order_acquire);
    return fx_sd_gen(cur) == fx_sd_gen(ep) && (cur & FX_SD_ACTIVE);
}
static inline int fx_sd_cleanup_open(const _Atomic uint32_t *epoch, uint32_t ep) {
    if (!epoch || !ep) return 0;
    uint32_t cur = atomic_load_explicit(epoch, memory_order_acquire);
    return fx_sd_gen(cur) == fx_sd_gen(ep) &&
        (cur & (FX_SD_ACTIVE | FX_SD_CLEANUP)) == (FX_SD_ACTIVE | FX_SD_CLEANUP);
}
static inline int fx_sd_completed(const _Atomic uint32_t *done_epoch, uint32_t ep) {
    return done_epoch && ep &&
        atomic_load_explicit(done_epoch, memory_order_acquire) == fx_sd_gen(ep);
}
static inline uint32_t fx_sd_begin(_Atomic uint32_t *epoch) {
    uint32_t ep = atomic_load_explicit(epoch, memory_order_acquire);
    while (!(ep & FX_SD_ACTIVE)) {
        uint32_t gen = fx_sd_gen(ep) + FX_SD_STEP;
        if (!gen) gen = FX_SD_STEP;
        uint32_t next = gen | FX_SD_ACTIVE | FX_SD_CLEANUP;
        if (atomic_compare_exchange_weak_explicit(epoch, &ep, next,
                memory_order_acq_rel, memory_order_acquire))
            return next;
    }
    return ep;
}
static inline int fx_sd_cancel(_Atomic uint32_t *epoch, const _Atomic uint32_t *done_epoch) {
    uint32_t ep = atomic_load_explicit(epoch, memory_order_acquire);
    while (ep & FX_SD_ACTIVE) {
        uint32_t next = fx_sd_gen(ep) + FX_SD_STEP;
        if (!next) next = FX_SD_STEP;
        if (atomic_compare_exchange_weak_explicit(epoch, &ep, next,
                memory_order_acq_rel, memory_order_acquire))
            return fx_sd_completed(done_epoch, ep);
    }
    return 0;
}
static inline void fx_sd_end_cleanup(_Atomic uint32_t *epoch, uint32_t ep) {
    if (!ep) return;
    uint32_t expected = fx_sd_gen(ep) | FX_SD_ACTIVE | FX_SD_CLEANUP;
    uint32_t closed = fx_sd_gen(ep) | FX_SD_ACTIVE;
    (void)atomic_compare_exchange_strong_explicit(epoch, &expected, closed,
        memory_order_acq_rel, memory_order_relaxed);
}
#endif
