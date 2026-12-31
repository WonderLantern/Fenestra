#include "fenestra_services.h"
#include "fenestra_platform.h"

static uint32_t g_seq = 0u;

static uint64_t lcg_jump(uint64_t state, uint64_t steps) {
    uint64_t cur_mult = UINT64_C(6364136223846793005);
    uint64_t cur_plus = UINT64_C(1442695040888963407);
    uint64_t acc_mult = 1u;
    uint64_t acc_plus = 0u;
    while (steps > 0u) {
        if (steps & 1u) {
            acc_mult *= cur_mult;
            acc_plus = acc_plus * cur_mult + cur_plus;
        }
        cur_plus = (cur_mult + 1u) * cur_plus;
        cur_mult *= cur_mult;
        steps >>= 1u;
    }
    return acc_mult * state + acc_plus;
}

__attribute__((noinline))
static uint64_t lcg_preemptible_spin(uint64_t seed, uint64_t *total_steps_out) {
    uint64_t s0 = seed;
    uint64_t s1 = seed ^ UINT64_C(0xa5a5a5a55a5a5a5a);
    const uint64_t m = UINT64_C(6364136223846793005);
    const uint64_t c = UINT64_C(1442695040888963407);
    uint64_t start_cnt = 0u, frq = 0u;
    __asm__ volatile("mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=r"(start_cnt), "=r"(frq));
    if (!frq) frq = UINT64_C(62500000);
    /* Spin in EL0 for ~6 ms of architectural timer (>> 1 ms GICv2 PPI-30 tick, << 100 ms budget)
     * so hardware GICv2 timer IRQs preempt EL0 multiple times regardless of host TCG speed. */
    const uint64_t target_ticks = frq / 160u;
    uint64_t total_steps = 0u;
    for (;;) {
        for (uint32_t i = 0u; i < 8192u; ++i) {
            s0 = s0 * m + c;
            s1 = s1 * m + c;
            __asm__ volatile("" : "+r"(s0), "+r"(s1) :: "memory");
        }
        total_steps += 8192u;
        uint64_t cur_cnt = 0u;
        __asm__ volatile("mrs %0, cntpct_el0" : "=r"(cur_cnt));
        if ((cur_cnt - start_cnt) >= target_ticks && total_steps >= 16384u)
            break;
    }
    *total_steps_out = total_steps;
    if (s1 != lcg_jump(seed ^ UINT64_C(0xa5a5a5a55a5a5a5a), total_steps))
        return 0u;
    return s0;
}

int fenestra_module_entry(const FxServiceModule *api) {
    if (!api || !api->exchange) return -1;
    FxServiceExchange *ex = api->exchange;
    ++g_seq;
    for (uint32_t i = 0u; i < sizeof(ex->request); ++i)
        ((uint8_t *)&ex->request)[i] = 0u;
    ex->request.sequence = g_seq;
    ex->request.generation = api->generation;
    if (api->event == FX_EVENT_STOP) {
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_FINISH;
    } else if (g_seq == 1u) {
        const uint64_t seed = UINT64_C(0x123456789abcdef0);
        uint64_t steps = 0u;
        uint64_t got = lcg_preemptible_spin(seed, &steps);
        if (!steps || got != lcg_jump(seed, steps))
            return -77;
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_CONFIGURE;
        ex->request.arg[1] = FX_MODULE_SERVICE;
    } else {
        ex->request.operation = FX_S_EVENT;
    }
    return 0;
}
