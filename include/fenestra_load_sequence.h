#ifndef FENESTRA_LOAD_SEQUENCE_H
#define FENESTRA_LOAD_SEQUENCE_H
#include "fenestra.h"
/* The controller waits only for retained image preparation, not module INIT
 * work or a user's APP lifetime. Yield uses the normal profile task delay.
 * No allocation, lock-held wait, new deadline or native task cancellation. */
typedef struct {
    void *context;
    FxResult (*poll)(void *);
    FxResult (*yield)(void *);
    int (*cancelled)(void *);
} FxLoadSequence;
typedef struct {
    uint64_t cntfrq_hz;
    uint64_t discover_ticks;
    uint64_t preflight_ticks;
    uint64_t io_ticks;
    uint64_t start_ticks;
    uint64_t wait_ticks;
    uint32_t modules_enumerated;
    uint32_t modules_accepted;
    uint32_t single_open_hits;
    uint32_t reserved;
} FxLoadTiming;
static inline uint64_t fx_load_ticks_now(void) {
#if defined(__aarch64__)
    uint64_t count = 0u;
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(count));
    return count;
#else
    return 0u;
#endif
}
static inline uint64_t fx_load_frq_hz(void) {
#if defined(__aarch64__)
    uint64_t hz = 0u;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
    return hz;
#else
    return 0u;
#endif
}
static inline FxResult fx_load_sequence_wait(FxLoadSequence sequence) {
    if(!sequence.poll || !sequence.yield || !sequence.cancelled)return FX_ARGUMENT;
    for(;;) {
        if(sequence.cancelled(sequence.context))return FX_INTERRUPTED;
        FxResult result=sequence.poll(sequence.context);
        if(result!=FX_BUSY)return result;
        result=sequence.yield(sequence.context);
        if(result!=FX_OK)return result;
    }
}
#endif
