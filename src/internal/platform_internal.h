#ifndef FENESTRA_INTERNAL_PLATFORM_H
#define FENESTRA_INTERNAL_PLATFORM_H
#include "fenestra_memory.h"
#include "fenestra_platform.h"
#include "platform_ui_internal.h"

/* Internal extended UTF-8 / 32-option storage layout (private to Core). */
struct FxUiControlExt {
    char label[FX_UI_TEXT_V2], text[FX_UI_TEXT_V2];
    char options[FX_UI_MAX_OPTIONS][FX_UI_TEXT_V2];
    uint32_t has_label, has_text, option_mask;
};

/* Internal cross-TU helpers for platform*.c (prefixed fxi_ so Core PIE export
 * extraction excludes them and core_abi_sha256 remains unchanged). */
int fxi_platform_text(const char *s, uint32_t bytes, int empty);
int fxi_platform_equal(const char *a, const char *b);
int fxi_ui_try_lock(FxPlatformOwner *s);
void fxi_ui_unlock(FxPlatformOwner *s);
int fxi_platform_bind_lock(FxPlatformOwner *s);
void fxi_platform_bind_unlock(FxPlatformOwner *s);
void fxi_ui_revision_next(FxPlatformOwner *s);

/* Binding store and FX_S_PLATFORM dispatch helpers (src/platform_bindings.c). */
void fxi_platform_binding_memory(FxPlatformOwner *s);
FxResult fxi_platform_handle_binding(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);

/* UI control storage and mutation helpers (src/platform_ui_store.c). */
void fxi_ui_utf8_copy_safe(char *dst, uint32_t dst_cap, const char *src, uint32_t src_cap);
FxUiControl *fxi_ui_control_at(const FxPlatformOwner *s, uint32_t index);
uint32_t *fxi_ui_control_revision(const FxPlatformOwner *s, uint32_t index);
const FxUiControlExt *fxi_ui_control_ext_const(const FxPlatformOwner *s, uint32_t index);
uint32_t fxi_ui_control_order(const FxPlatformOwner *s, uint32_t index);
uint32_t fxi_ui_control_index(FxPlatformOwner *s, uint32_t id);
FxUiControl *fxi_ui_control_any(FxPlatformOwner *s, uint32_t id);
FxUiControl *fxi_ui_control(FxPlatformOwner *s, uint32_t id);
FxResult fxi_ui_absent_control(FxPlatformOwner *s, uint32_t id);
uint32_t fxi_ui_retired_id(FxPlatformOwner *s, uint32_t id);
FxResult fxi_ui_put(FxPlatformOwner *s, const FxServiceRequest *q);
FxResult fxi_ui_hide(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ui_set_option_text(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ui_remove_controls(FxPlatformOwner *s, uint32_t id, FxServiceReply *a);
FxResult fxi_ui_reorder_controls(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ui_move_control(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
void fxi_ui_control_capacity(FxPlatformOwner *s, FxServiceReply *a);

/* Read-only UI snapshot, projection, and v2 text helpers (src/platform_ui_snapshot.c). */
FxResult fxi_ui_get(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ui_get_label_text_locked(FxPlatformOwner *s, uint32_t id,
                                      char label[FX_UI_TEXT_V2], char text_out[FX_UI_TEXT_V2]);
FxResult fxi_ui_get_option_text_locked(FxPlatformOwner *s, uint32_t id, uint32_t index,
                                       char out[FX_UI_TEXT_V2]);

/* UI event queue, routing, focus, snapshots, and FX_S_UI dispatch (src/platform_ui_events.c). */
uint32_t fxi_ui_event_capacity(const FxPlatformOwner *s);
FxUiEvent *fxi_ui_event(FxPlatformOwner *s, uint32_t index);
char *fxi_ui_event_text(FxPlatformOwner *s, uint32_t index);
void fxi_ui_flush_cancel(FxPlatformOwner *s);
uint32_t fxi_ui_purge_retired_events(FxPlatformOwner *s);
FxResult fxi_platform_handle_ui(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a);
#endif
