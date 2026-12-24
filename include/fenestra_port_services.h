#ifndef FENESTRA_PORT_SERVICES_H
#define FENESTRA_PORT_SERVICES_H
#include "fenestra_file_card.h"
#include "fenestra_native_display.h"
#include "fenestra_native_font.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_observation.h"
#include "fenestra_platform.h"
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"

#define FX_PORT_SERVICES_ABI 3u

typedef struct {
    /* DDR heap & timing primitives (allows Core to allocate all opaque runtime state). */
    void    *(*allocate)(uint32_t bytes, uint32_t flags);
    void     (*release)(void *ptr);
    int32_t  (*delay_ms)(uint32_t ms);
    uint64_t (*now_ms)(void);
    int      (*ram_writable)(uintptr_t addr, uint32_t bytes);

    /* Port lifecycle & GUI-mutex-locked callbacks (the 4 true Port behaviors). */
    void     (*module_fault)(FxPlatformOwner *owner, FxResult error);
    uint32_t (*module_loaded)(const char *id);
    FxResult (*apps_flush_native)(void);
    FxResult (*ui_flush_owner)(FxPlatformOwner *owner);

    /* Hardware DDR instruction patcher (decoupled from FxHookRegistry in Track C2). */
    FxResult (*patch_ddr)(void *context, uintptr_t address, uint32_t expected_insn, uint32_t new_insn);
    void     *patch_context;

    /* Optional Port I/O vtables for Core-owned Startup / NVM / Observation. */
    const FxCardIO        *card_io;
    const FxStartupIO     *startup_io;
    const FxNvmVirtualIO  *nvm_io;
    const FxObservationIO *observation_io;
} FxPortCoreCallbacks;

typedef struct {
    const FxNativeDisplayProfile    *display;
    const FxNativeUiDispatchProfile *ui_dispatch;
    const FxNativeFontProfile       *font;
} FxPortServiceDisplayUi;

typedef struct {
    const FxNativePtpProfile   *ptp;
    const FxNativeLinuxProfile *linux_ipc;
    const FxNativeRtosProfile  *rtos;
    const FxStartupFileProfile *startup_files;
} FxPortServiceComm;

typedef struct {
    const FxNorCpuNativeProfile *nor_cpu;
} FxPortServiceNor;

typedef struct {
    uint32_t abi;    /* FX_PORT_SERVICES_ABI (3u) */
    uint32_t bytes;  /* sizeof(FxPortServicesV3) */
    FxPortCoreCallbacks    callbacks;
    FxPortServiceDisplayUi display_ui;
    FxPortServiceComm      comm;
    FxPortServiceNor       nor;
} FxPortServicesV3;

#endif
