#ifndef FENESTRA_STARTUP_UI_H
#define FENESTRA_STARTUP_UI_H
#include "fenestra_startup.h"
#include <stdint.h>

/* Canonical boot-time Enable row state precedence shared by all camera Ports.
 * Header-only so Core (BOOT.BIN) carries zero UI presentation code while ZR,
 * Z9, and future Day-0 ports render identical composite state semantics. */
typedef enum {
    FX_ENABLE_OFF = 0u,
    FX_ENABLE_NEXT_ON,
    FX_ENABLE_SAFE_MODE,
    FX_ENABLE_LOADING,
    FX_ENABLE_ON,
    FX_ENABLE_NEXT_OFF,
    FX_ENABLE_ERROR,
    FX_ENABLE_SAVE_ERROR,
    FX_ENABLE_SAVING,
    FX_ENABLE_CARD_ERROR,
    FX_ENABLE_CHECKING_CARD,
    FX_ENABLE_STOPPING
} FxEnableState;

static inline int fx_startup_enable_interactive(int shutdown, uint32_t boot_phase) {
    return !shutdown &&
           (boot_phase == FX_STARTUP_READY ||
            boot_phase == FX_STARTUP_ARMED ||
            boot_phase == FX_STARTUP_RUNNING);
}

static inline FxEnableState fx_startup_enable_state(
    int shutdown,
    uint32_t boot_phase,
    uint32_t desired,
    uint32_t abnormal_flag,
    int saving,
    uint32_t config_error,
    int modules_loading,
    int modules_active,
    int modules_error) {
    if (shutdown)
        return FX_ENABLE_STOPPING;
    if (boot_phase == FX_STARTUP_UNCHECKED)
        return FX_ENABLE_CHECKING_CARD;
    if (boot_phase == FX_STARTUP_IO_ERROR)
        return FX_ENABLE_CARD_ERROR;
    if (saving)
        return FX_ENABLE_SAVING;
    if (config_error != (uint32_t)FX_OK)
        return FX_ENABLE_SAVE_ERROR;
    if (modules_error)
        return (desired & FX_STARTUP_AUTO) ? FX_ENABLE_ERROR : FX_ENABLE_NEXT_OFF;
    if (modules_active)
        return (desired & FX_STARTUP_AUTO) ? FX_ENABLE_ON : FX_ENABLE_NEXT_OFF;
    if (modules_loading || boot_phase == FX_STARTUP_ARMED)
        return FX_ENABLE_LOADING;
    /* Evaluate abnormal_flag strictly before desired AUTO so a partial
     * recovery failure (config written, boot.flag unlink failed) never claims
     * Next On while the next boot will still enter Safe mode (START-01). */
    if (abnormal_flag)
        return FX_ENABLE_SAFE_MODE;
    return (desired & FX_STARTUP_AUTO) ? FX_ENABLE_NEXT_ON : FX_ENABLE_OFF;
}

#endif
