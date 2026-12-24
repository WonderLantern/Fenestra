#ifndef FENESTRA_CORE_PORT_PROFILES_H
#define FENESTRA_CORE_PORT_PROFILES_H
#include <stdint.h>

#ifdef FX_UNIVERSAL_CORE
#include "fenestra_core_runtime.h"
#define fx_native_display_profile (*fx_core_services()->display_ui.display)
#define fx_native_linux_profile (*fx_core_services()->comm.linux_ipc)
#define fx_native_ptp_profile (*fx_core_services()->comm.ptp)
#define fx_native_rtos_profile (*fx_core_services()->comm.rtos)
#define fx_native_ui_dispatch_profile (*fx_core_services()->display_ui.ui_dispatch)
#endif

static inline int fx_native_ram_contains(const void *ptr, uint32_t bytes, uintptr_t alignment) {
#ifdef FX_UNIVERSAL_CORE
    const FxPortServicesV3 *svc = fx_core_services();
    const FxNativeDisplayProfile *profile = svc ? svc->display_ui.display : 0;
    if (!profile) return 0;
    uint64_t begin = profile->ram_begin, end = profile->ram_end;
#elif defined(FX_PORT_DDR_MIN) && defined(FX_PORT_DDR_MAX)
    uint64_t begin = FX_PORT_DDR_MIN, end = FX_PORT_DDR_MAX;
#else
    uint64_t begin = UINT64_C(0xa00000000), end = UINT64_C(0xa40000000);
#endif
    uintptr_t address = (uintptr_t)ptr;
    return ptr && !(address & (alignment - 1u)) && address >= begin &&
        address <= end && bytes <= end - address;
}
#endif
