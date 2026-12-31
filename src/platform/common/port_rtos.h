#ifndef FENESTRA_PORT_RTOS_H
#define FENESTRA_PORT_RTOS_H
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "port_state.h"

/* Shared RTOS profile constructor for camera ports.
 * Under FX_CARD_PORT_INPUTS (v4 thin Card Port), emits pure data with zero C
 * wrapper functions and zero Core IAT imports; Core performs MMU queries and
 * protection directly using the ROM addresses in FxNativeRtosProfile. */
#ifdef FX_CARD_PORT_INPUTS
#define FX_PORT_DEFINE_RTOS_PROFILE(prefix, mmu_ctx_addr, spin_try_addr, spin_unlock_addr, \
                                    ctx_attr_addr, ctx_prot_addr, fmt_addr, vsn_addr, \
                                    task_create_addr, task_exit_addr, task_delay_addr, \
                                    alloc_addr, free_addr, flush_addr) \
    const FxNativeRtosProfile fx_native_rtos_profile = { \
        0, 0, \
        FX_PORT_FN((fmt_addr), void (*)(const char *, char *)), \
        FX_PORT_FN((vsn_addr), int32_t (*)(char *, uint64_t, const char *, const void *)), \
        FX_PORT_FN((task_create_addr), int32_t (*)(const FxRtosNativeTask *)), \
        FX_PORT_FN((task_exit_addr), int32_t (*)(int32_t)), \
        FX_PORT_FN((task_delay_addr), int32_t (*)(uint32_t)), \
        FX_PORT_FN((alloc_addr), void *(*)(uint32_t, uint32_t)), \
        FX_PORT_FN((free_addr), void (*)(void *)), \
        0, \
        0, \
        FX_PORT_FN((flush_addr), void (*)(void)), \
        (uintptr_t)(mmu_ctx_addr), \
        (uintptr_t)(spin_try_addr), \
        (uintptr_t)(spin_unlock_addr), \
        (uintptr_t)(ctx_attr_addr), \
        (uintptr_t)(ctx_prot_addr) \
    }
#else
#define FX_PORT_DEFINE_RTOS_PROFILE(prefix, mmu_ctx_addr, spin_try_addr, spin_unlock_addr, \
                                    ctx_attr_addr, ctx_prot_addr, fmt_addr, vsn_addr, \
                                    task_create_addr, task_exit_addr, task_delay_addr, \
                                    alloc_addr, free_addr, flush_addr) \
    static int32_t prefix##_rtos_mmu_protect(uint64_t va, uint64_t bytes, uint32_t attr) { \
        return fx_native_mmu_protect_all_roots( \
            (FxNativeMmuContext *)(uintptr_t)(mmu_ctx_addr), \
            FX_PORT_FN((spin_try_addr), int32_t (*)(void *)), \
            FX_PORT_FN((spin_unlock_addr), int32_t (*)(void *)), \
            FX_PORT_FN((ctx_prot_addr), int32_t (*)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t)), \
            va, bytes, attr); \
    } \
    static int32_t prefix##_rtos_mmu_attributes(uint64_t va, uint32_t *attr) { \
        return fx_native_mmu_query_attr_locked( \
            (FxNativeMmuContext *)(uintptr_t)(mmu_ctx_addr), \
            FX_PORT_FN((spin_try_addr), int32_t (*)(void *)), \
            FX_PORT_FN((spin_unlock_addr), int32_t (*)(void *)), \
            FX_PORT_FN((ctx_attr_addr), int32_t (*)(void *, uint64_t, uint32_t *, int32_t)), \
            va, attr); \
    } \
    const FxNativeRtosProfile fx_native_rtos_profile = { \
        fx_port_menu_rtos, fx_port_menu_ptp, \
        FX_PORT_FN((fmt_addr), void (*)(const char *, char *)), \
        FX_PORT_FN((vsn_addr), int32_t (*)(char *, uint64_t, const char *, const void *)), \
        FX_PORT_FN((task_create_addr), int32_t (*)(const FxRtosNativeTask *)), \
        FX_PORT_FN((task_exit_addr), int32_t (*)(int32_t)), \
        FX_PORT_FN((task_delay_addr), int32_t (*)(uint32_t)), \
        FX_PORT_FN((alloc_addr), void *(*)(uint32_t, uint32_t)), \
        FX_PORT_FN((free_addr), void (*)(void *)), \
        prefix##_rtos_mmu_attributes, \
        prefix##_rtos_mmu_protect, \
        FX_PORT_FN((flush_addr), void (*)(void)), \
        (uintptr_t)(mmu_ctx_addr), \
        (uintptr_t)(spin_try_addr), \
        (uintptr_t)(spin_unlock_addr), \
        (uintptr_t)(ctx_attr_addr), \
        (uintptr_t)(ctx_prot_addr) \
    }
#endif

#endif
