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
enum {
    FX_PTP_BOOT_PERF_VERSION = 1u,
    FX_PTP_BOOT_PERF_BYTES   = 200u
};
typedef struct {
    uint64_t cntfrq_hz;
    uint64_t discover_ticks;
    uint64_t preflight_ticks;
    uint64_t io_ticks;
    uint64_t start_ticks;
    uint64_t wait_ticks;
    uint64_t port_read_ticks;
    uint64_t port_install_ticks;
    uint64_t dir_scan_ticks;
    uint64_t startup_inspect_ticks;
    uint64_t startup_arm_ticks;
    uint64_t cache_load_ticks;
    uint64_t nvm_latch_ticks;
    uint64_t text_bank_ticks;
    uint64_t early_load_ticks;
    uint64_t deferred_load_ticks;
    uint64_t cache_save_ticks;
    uint64_t boot_settled_tick;
    uint32_t modules_enumerated;
    uint32_t modules_accepted;
    uint32_t single_open_hits;
    uint32_t early_modules;
    uint32_t deferred_modules;
    uint32_t cache_hit;
    uint32_t hw_crc32_used;
    uint32_t single_read_hits;
    uint32_t blind_opens_skipped;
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
static inline uint32_t fx_load_hw_crc32_present(void) {
#if defined(__aarch64__) && defined(__clang__)
    return ((__builtin_arm_rsr64("id_aa64isar0_el1") >> 16) & 0xFu) != 0u ? 1u : 0u;
#elif defined(__aarch64__)
    uint64_t isar0 = 0u;
    __asm__ volatile("mrs %0, id_aa64isar0_el1" : "=r"(isar0));
    return ((isar0 >> 16) & 0xFu) != 0u ? 1u : 0u;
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
