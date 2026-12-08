#include "card_boot_native.h"
#include "card_boot_profile.h"
#include <stdatomic.h>

typedef struct {
    uint32_t site,before,link,gate;
} FxPortRoute;

#include "card_port_routes.h"

#define ROUTE_COUNT (sizeof(fx_card_port_routes)/sizeof(fx_card_port_routes[0]))
#define PHASE_ALIAS (FX_BOOT_ALIAS_ADDRESS+0x60000u)
#define ROUTE_ALIASES (PHASE_ALIAS+FX_BOOT_PAGE)
extern const _Atomic uint32_t fx_card_port_phase;

FxResult fx_card_port_install(void) {
    if(atomic_load_explicit((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS+4u),
                            memory_order_acquire)&FX_BOOT_GATE_ABORT)return FX_INTERRUPTED;
    const uintptr_t phase=(uintptr_t)&fx_card_port_phase;
    const uintptr_t phase_page=phase&~(uintptr_t)(FX_BOOT_PAGE-1u);
    if(atomic_load_explicit(&fx_card_port_phase,memory_order_acquire))return FX_STATE;
    FxResult result=fx_card_boot_map_alias(phase_page,PHASE_ALIAS);
    if(result!=FX_OK)return result;

    uintptr_t aliases[ROUTE_COUNT];
    uint32_t branches[ROUTE_COUNT];
    uintptr_t previous_page=0u,alias=0u;
    size_t mapped=0u;
    for(size_t i=0;i<ROUTE_COUNT;++i) {
        const FxPortRoute *route=&fx_card_port_routes[i];
        uintptr_t page=route->site&~(uintptr_t)(FX_BOOT_PAGE-1u);
        int64_t delta=(int64_t)route->gate-(int64_t)route->site;
        if((delta&3) || delta<-(INT64_C(1)<<27) || delta>=(INT64_C(1)<<27) ||
           *(const volatile uint32_t *)(uintptr_t)route->site!=route->before) {
            result=FX_INTEGRITY;
            break;
        }
        if(page!=previous_page) {
            alias=ROUTE_ALIASES+mapped*FX_BOOT_PAGE;
            result=fx_card_boot_map_alias(page,alias);
            if(result!=FX_OK)break;
            previous_page=page;
            ++mapped;
        }
        aliases[i]=alias+(route->site-page);
        if(*(const volatile uint32_t *)aliases[i]!=route->before) {
            result=FX_INTEGRITY;
            break;
        }
        branches[i]=(route->link?UINT32_C(0x94000000):UINT32_C(0x14000000))|
            ((uint32_t)(delta/4)&UINT32_C(0x3ffffff));
    }
    if(result==FX_OK) {
        for(size_t i=0;i<ROUTE_COUNT;++i)
            atomic_store_explicit((_Atomic uint32_t *)aliases[i],branches[i],memory_order_relaxed);
        for(size_t i=0;i<mapped;++i)fx_card_boot_clean(ROUTE_ALIASES+i*FX_BOOT_PAGE,FX_BOOT_PAGE);
        fx_card_boot_sync_instructions();
    }
    while(mapped) {
        --mapped;
        FxResult cleanup=fx_card_boot_unmap_alias(ROUTE_ALIASES+mapped*FX_BOOT_PAGE);
        if(result==FX_OK)result=cleanup;
    }
    if(result==FX_OK) {
        const uintptr_t address=PHASE_ALIAS+(phase-phase_page);
        atomic_store_explicit((_Atomic uint32_t *)address,1u,memory_order_release);
        fx_card_boot_clean(address,4u);
        fx_card_boot_sync_instructions();
        /* Publication owns these retained routes for the rest of the boot. */
    }
    (void)fx_card_boot_unmap_alias(PHASE_ALIAS);
    return result;
}

#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define GATE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 4u))
#define STATE_R ((const _Atomic uintptr_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 8u))
#define STATE_W ((_Atomic uintptr_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 8u))

uintptr_t fx_card_port_state_get(void) {
    return atomic_load_explicit(STATE_R, memory_order_acquire);
}

uintptr_t fx_card_port_state_publish(uintptr_t candidate) {
    uintptr_t current = fx_card_port_state_get();
    if (current || !candidate) return current;
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_OK) return 0u;
    uintptr_t expected = 0u;
    if (atomic_compare_exchange_strong_explicit(STATE_W, &expected, candidate,
            memory_order_acq_rel, memory_order_acquire)) {
        return candidate;
    }
    return expected;
}

void fx_card_port_notify_shutdown(void) {
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u &&
        fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) == FX_OK)
        atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
}

int fx_card_port_boot_aborted(void) {
    if ((atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) != 0u)
        return 1;
    return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED;
}

int fx_card_port_card_mounted(void) {
    return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_READY;
}

void fx_card_port_wait_boot(void) {
    uint32_t phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
    if (phase == 0u || phase == 2u || phase == 4u) return;
    const uint64_t deadline = fx_card_boot_clock_ms(0) + 10000u;
    for (;;) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT)) return;
        if (phase == 1u && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
        if (fx_card_boot_clock_ms(0) >= deadline) return;
        if (fx_card_boot_wait_ms(0, 5u) != FX_OK) return;
    }
}

void fx_card_port_attach(void) {
    /* Early-boot Port attach (called directly from BOOT.BIN worker as soon as
     * Port routes are installed — even when CardMountComplete arrived before
     * Create2nd): atomically claim FX_BOOT_GATE_ATTACHED, bootstrap early
     * State + auto-activated .wlm/.nor modules immediately without waiting
     * for AppFirstStartComplete, and signal FX_BOOT_GATE_READY. */
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_OK) return;
    uint32_t state = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (state & (FX_BOOT_GATE_ATTACHED | FX_BOOT_GATE_ABORT)) return;
    if (atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ATTACHED, memory_order_acq_rel) &
        (FX_BOOT_GATE_ATTACHED | FX_BOOT_GATE_ABORT))
        return;
#if FX_BOOT_ZR
    extern void fx_c110_card_port_attach(void);
    fx_c110_card_port_attach();
#else
    extern void fx_z9_card_port_attach(void);
    fx_z9_card_port_attach();
#endif
    atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_READY, memory_order_release);
}
