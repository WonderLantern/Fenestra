#include "card_boot_native.h"
#ifndef FX_PORT_INSTALL_TEST
#include "card_boot_profile.h"
#endif
#include <stdatomic.h>

typedef struct {
    uint32_t site,before,link,gate;
} FxPortRoute;

#ifndef FX_PORT_INSTALL_TEST
#include "card_port_routes.h"
#define FX_ROUTE_SITE_PTR(s) ((uintptr_t)(s))
#define FX_ROUTE_ALIAS_PTR(base, idx) ((base) + (idx) * FX_BOOT_PAGE)
#define FX_ROUTE_WRITE_PTR(alias_base, off) ((alias_base) + (off))
#define FX_PHASE_ALIAS_ADDR (FX_BOOT_ALIAS_ADDRESS + ((FX_CARD_PAYLOAD_CAPACITY + FX_BOOT_PAGE + 0xffffu) & ~0xffffu))
#define FX_ROUTE_ALIASES_ADDR (FX_PHASE_ALIAS_ADDR + FX_BOOT_PAGE)
#define ROUTE_COUNT (sizeof(fx_card_port_routes)/sizeof(fx_card_port_routes[0]))
#else
#include "card_port_install_test_defs.h"
#endif

#ifndef FX_PORT_INSTALL_TEST
extern const _Atomic uint32_t fx_card_port_phase;
#else
extern _Atomic uint32_t fx_card_port_phase;
#endif

#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define GATE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 4u))
#define STATE_R ((const _Atomic uintptr_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 8u))
#define STATE_W ((_Atomic uintptr_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 8u))

static void gate_finish_commit(uint32_t set_bits) {
    uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
    for (;;) {
        uint32_t next = (g & ~(uint32_t)FX_BOOT_GATE_COMMITTING) | set_bits;
        if (atomic_compare_exchange_weak_explicit(
                GATE_W, &g, next, memory_order_acq_rel, memory_order_acquire))
            return;
    }
}

FxResult fx_card_port_install(void) {
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
        return FX_INTERRUPTED;
    const uintptr_t phase = (uintptr_t)&fx_card_port_phase;
    const uintptr_t phase_page = phase & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    if (atomic_load_explicit(&fx_card_port_phase, memory_order_acquire))
        return FX_STATE;
    FxResult result = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS);
    if (result != FX_OK) return result;
    result = fx_card_boot_map_alias(phase_page, FX_PHASE_ALIAS_ADDR);
    if (result != FX_OK) return result;

    uintptr_t page_va[ROUTE_COUNT];
    uintptr_t page_alias[ROUTE_COUNT];
    uint8_t page_open[ROUTE_COUNT];
    size_t route_page[ROUTE_COUNT];
    uintptr_t route_off[ROUTE_COUNT];
    uint32_t branches[ROUTE_COUNT];
    size_t mapped = 0u;

    for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
        const FxPortRoute *route = &fx_card_port_routes[i];
        uintptr_t site_ptr = FX_ROUTE_SITE_PTR(route->site);
        uintptr_t page = site_ptr & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        int64_t delta = (int64_t)route->gate - (int64_t)route->site;
        if ((delta & 3) || delta < -(INT64_C(1) << 27) || delta >= (INT64_C(1) << 27) ||
            *(const volatile uint32_t *)site_ptr != route->before) {
            result = FX_INTEGRITY;
            break;
        }
        size_t pi = mapped;
        for (size_t k = 0u; k < mapped; ++k) {
            if (page_va[k] == page) { pi = k; break; }
        }
        if (pi == mapped) {
            uintptr_t alias = FX_ROUTE_ALIAS_PTR(FX_ROUTE_ALIASES_ADDR, mapped);
            result = fx_card_boot_map_alias(page, alias);
            if (result != FX_OK) break;
            page_va[mapped] = page;
            page_alias[mapped] = alias;
            page_open[mapped] = 1u;
            ++mapped;
        }
        route_page[i] = pi;
        route_off[i] = site_ptr - page;
        if (*(const volatile uint32_t *)FX_ROUTE_WRITE_PTR(page_alias[pi], route_off[i]) != route->before) {
            result = FX_INTEGRITY;
            break;
        }
        branches[i] = (route->link ? UINT32_C(0x94000000) : UINT32_C(0x14000000)) |
                      ((uint32_t)(delta / 4) & UINT32_C(0x3ffffff));
    }

    int committing = 0;
    if (result == FX_OK) {
        /* Atomically enter COMMITTING only if ABORT has not been set. */
        uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
        for (;;) {
            if (g & FX_BOOT_GATE_ABORT) {
                result = FX_INTERRUPTED;
                break;
            }
            if (atomic_compare_exchange_weak_explicit(
                    GATE_W, &g, g | FX_BOOT_GATE_COMMITTING,
                    memory_order_acq_rel, memory_order_acquire)) {
                committing = 1;
                break;
            }
        }
    }

    int written = 0;
    if (result == FX_OK && committing) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[route_page[i]], route_off[i]);
            atomic_store_explicit((_Atomic uint32_t *)dst, branches[i], memory_order_relaxed);
        }
        for (size_t k = 0u; k < mapped; ++k)
            fx_card_boot_clean(page_alias[k], FX_BOOT_PAGE);
        fx_card_boot_sync_instructions();
        written = 1;
        /* If a barrier wait timeout/failure asserted ABORT while COMMITTING was held,
         * cancel BEFORE unmapping so every route alias is still open for immediate rollback. */
        if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
            result = FX_INTERRUPTED;
    }

    if (result == FX_OK) {
        for (size_t k = mapped; k > 0u; --k) {
            size_t idx = k - 1u;
            FxResult cleanup = fx_card_boot_unmap_alias(page_alias[idx]);
            if (cleanup == FX_OK) {
                page_open[idx] = 0u;
            } else {
                result = cleanup;
                break;
            }
        }
        /* Re-check ABORT after unmap before publishing fx_card_port_phase = 1 (R4-01). */
        if (result == FX_OK &&
            (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)) {
            result = FX_INTERRUPTED;
        }
    }

    uint32_t finish_bits = 0u;
    if (result != FX_OK && written) {
        /* Revert every patched route back to route->before on post-write failure. */
        int dirty[ROUTE_COUNT];
        for (size_t k = 0u; k < mapped; ++k) dirty[k] = 0;
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            size_t pi = route_page[i];
            if (!page_open[pi]) {
                if (fx_card_boot_map_alias(page_va[pi], page_alias[pi]) == FX_OK)
                    page_open[pi] = 1u;
            }
            if (page_open[pi]) {
                uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[pi], route_off[i]);
                atomic_store_explicit((_Atomic uint32_t *)dst, fx_card_port_routes[i].before,
                                      memory_order_relaxed);
                dirty[pi] = 1;
            }
        }
        for (size_t k = 0u; k < mapped; ++k) {
            if (dirty[k]) fx_card_boot_clean(page_alias[k], FX_BOOT_PAGE);
        }
        fx_card_boot_sync_instructions();
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t site_ptr = FX_ROUTE_SITE_PTR(fx_card_port_routes[i].site);
            if (*(const volatile uint32_t *)site_ptr != fx_card_port_routes[i].before)
                finish_bits |= FX_BOOT_GATE_ROLLBACK_FAILED;
        }
    }

    for (size_t k = mapped; k > 0u; --k) {
        size_t idx = k - 1u;
        if (page_open[idx]) {
            (void)fx_card_boot_unmap_alias(page_alias[idx]);
            page_open[idx] = 0u;
        }
    }

    if (result == FX_OK && committing) {
        const uintptr_t address = FX_ROUTE_WRITE_PTR(FX_PHASE_ALIAS_ADDR, phase - phase_page);
        atomic_store_explicit((_Atomic uint32_t *)address, 1u, memory_order_release);
        fx_card_boot_clean(address, 4u);
        fx_card_boot_sync_instructions();
        finish_bits |= FX_BOOT_GATE_COMMITTED;
        /* Publication owns these retained routes for the rest of the boot. */
    }
    if (committing)
        gate_finish_commit(finish_bits);
    (void)fx_card_boot_unmap_alias(FX_PHASE_ALIAS_ADDR);
    return result;
}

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
    const uint64_t began = fx_card_boot_clock_ms(0);
    /* Independent iteration cap bounds the wait even if cntfrq_el0 == 0 or clock stalls. */
    for (uint32_t iter = 0u; iter < 2001u; ++iter) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT)) return;
        if (phase == 1u && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
        if ((fx_card_boot_clock_ms(0) - began) >= 10000u) return;
        if (fx_card_boot_wait_ms(0, 5u) != FX_OK) return;
    }
}

#if !defined(FX_PORT_INSTALL_TEST) || defined(FX_PORT_INSTALL_TEST_ATTACH)
FxResult fx_card_port_attach(void) {
    /* Early-boot Port attach (called directly from BOOT.BIN worker as soon as
     * Port routes are installed — even when CardMountComplete arrived before
     * Create2nd): atomically claim FX_BOOT_GATE_ATTACHED, bootstrap early
     * State + auto-activated .wlm/.nor modules immediately without waiting
     * for AppFirstStartComplete, and signal FX_BOOT_GATE_READY only when
     * essential early initialization succeeds cleanly (R4-02). */
    FxResult r = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS);
    if (r != FX_OK) return r;
    uint32_t state = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (state & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (state & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    uint32_t prev = atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ATTACHED, memory_order_acq_rel);
    if (prev & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (prev & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
#ifdef FX_PORT_INSTALL_TEST_ATTACH
    extern FxResult fx_test_port_attach_hook(void);
    r = fx_test_port_attach_hook();
#elif FX_BOOT_ZR
    extern FxResult fx_c110_card_port_attach(void);
    r = fx_c110_card_port_attach();
#else
    extern FxResult fx_z9_card_port_attach(void);
    r = fx_z9_card_port_attach();
#endif
    if (r == FX_OK)
        atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_READY, memory_order_release);
    return r;
}
#endif
