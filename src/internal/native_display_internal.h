#ifndef FENESTRA_INTERNAL_NATIVE_DISPLAY_H
#define FENESTRA_INTERNAL_NATIVE_DISPLAY_H
#include "../core_port_profiles.h"
#include "fenestra_native_display.h"
#include "fenestra_native_scene.h"
#include "fenestra_memory.h"

#define FN(name, t) ((t)(uintptr_t)fx_native_display_profile.name)
#define GUI_LOCK fx_native_display_profile.gui_mutex

/* Core-internal display helpers (prefixed fxi_ so Core PIE export extraction
 * excludes them and core_abi_sha256 remains unchanged). */
void fxi_native_display_lock(void);
void fxi_native_display_unlock(void);
int fxi_native_display_ram(const void *p, uint32_t bytes);
uint32_t fxi_native_display_is_current_locked(const FxNativeDisplay *d);
void fxi_native_display_bind(FxNativeDisplay *d);

/* OpenVG rendering, LRU texture cache, and demo validation (src/native_display_vg.c). */
void fxi_native_display_rectangle(FxNativeDisplay *d, uint32_t x, uint32_t y,
                                  uint32_t w, uint32_t h, uint32_t rgb);
void fxi_native_display_vg_destroy_wrapper(uint32_t handle);
uint32_t fxi_native_display_draw(void *object, void *progress);
FxResult fxi_native_display_validate_demo(const FxDemoScene *s);

/* Modal backdrop capture/restore and native menu tree traversal (src/native_display_restore.c). */
void fxi_native_display_invalidate(void *object, uint32_t depth, uint32_t *budget);
FxResult fxi_native_display_restore_pages_ex(void *page, int clear_target);
void fxi_native_display_describe(FxNativeDisplay *d, void *object, uint32_t depth);
#endif
