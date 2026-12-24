#ifndef FENESTRA_PORT_HAL_H
#define FENESTRA_PORT_HAL_H
#include "fenestra_native_menu.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_visibility.h"
#include "fenestra_native_text.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_font.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui_dispatch.h"

typedef struct FxPortState FxPortState;

/* Optional camera-specific feature extension hooks (NULL on Z9/Z6III;
 * populated by ZR in Track B5a for capture/trace/observation extensions). */
typedef struct FxPortFeatureHooks {
    int (*on_state_init)(FxPortState *s);
    void (*on_state_free)(FxPortState *s);
    int (*check_attach_prereqs)(FxPortState *s);
    uint32_t (*extra_menu_entries)(FxPortState *s, const FxNativeMenuProfile *profile,
                                   FxNativeEntry *out, uint32_t capacity);
    FxNativePage *(*lookup_page)(FxPortState *s, uint32_t group, uint32_t id, int *handled);
    int (*lookup_text)(FxPortState *s, int32_t id, const uint16_t **text, uint32_t *bytes);
    uint32_t (*row_value)(FxPortState *s, const FxNativePage *page, uint32_t row_id,
                          int *enabled, int *handled);
    void (*on_page_closed)(FxPortState *s, FxNativePage *page);
    void (*on_modules_started)(FxPortState *s);
    void (*on_shutdown_stop)(FxPortState *s);
    int (*extra_quiesced)(FxPortState *s);
    void (*on_ptp_disconnect)(FxPortState *s);
    void (*on_ptp_revoke)(FxPortState *s);
    void (*on_ptp_tick)(FxPortState *s, uint64_t session, uint32_t generation, int enabled);
    uint32_t (*ptp_backend_extra)(FxPortState *s, uint16_t op, const uint8_t *in,
                                  uint32_t bytes, uint8_t *out, uint32_t *count, int *handled);
    void (*on_loader_tick)(FxPortState *s);
} FxPortFeatureHooks;

/* Grouped immutable display/UI HAL bundle (v3-ready). */
typedef struct FxPortDisplayUiBundle {
    void *(*current_page)(void);
    const FxNativeLayoutProfile *layout;
    const FxNativeVisibilityProfile *visibility;
    const FxNativeTextProfile *text;
    const FxNativeUiEditorProfile *editor;
    const FxNativeUiReaderProfile *reader;
    const FxNativeTitleProfile *title;
    const FxNativeDialogStyle *dialog;
    FxNativeMenuDrawProfile menu_draw;
} FxPortDisplayUiBundle;

/* Grouped immutable menu & navigation HAL bundle. */
typedef struct FxPortMenuBundle {
    uint32_t state_magic;
    uint32_t startup_meta_magic;
    uint32_t ptp_meta_magic;
    uint32_t nav_terminal;
    uint32_t nav_back_event;
    uint32_t nav_select_events[4];
    /* Non-zero when stock navigation table exceeds 18 entries (e.g. Z6III):
     * copy nav_compact_prefix entries + entry at nav_compact_terminal_index. */
    uint32_t nav_compact_prefix;
    uint32_t nav_compact_terminal_index;
    uintptr_t page_close_cb;
    uintptr_t entry_link_action; /* 0 = use common noop callback */
    uint32_t setup_row_id_fenestra;
    uint32_t setup_row_id_wonder;
    uint32_t feature_text_slots; /* Extra text IDs reserved after +26 before manager UI (e.g. ZR capture). */
} FxPortMenuBundle;

/* Grouped immutable comm / identity / displaced-trampoline HAL bundle. */
typedef struct FxPortCommBundle {
    uint32_t ptp_capabilities;
    const FxPtpIdentity *ptp_identity;
    uint64_t (*system_original)(void *message, uint32_t sync);
    uint64_t (*navigate_original)(uint32_t page);
    const FxNativePtpDescriptor *(*ptp_original_lookup)(uint32_t op);
    void (*ptp_original_session)(uint32_t session);
    uint32_t (*ptp_original_operations)(uint8_t *out, uint32_t capacity, const uint8_t *operations);
} FxPortCommBundle;

/* Single immutable per-camera HAL descriptor implemented in src/platform/<cam>/hal_profile.c. */
typedef struct FxPortHal {
    FxPortMenuBundle menu;
    FxPortDisplayUiBundle ui;
    FxPortCommBundle comm;
    const FxPortFeatureHooks *features;
} FxPortHal;

extern const FxPortHal *fx_port_hal(void);

#endif
