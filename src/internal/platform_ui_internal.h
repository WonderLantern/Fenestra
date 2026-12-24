#ifndef FENESTRA_INTERNAL_PLATFORM_UI_H
#define FENESTRA_INTERNAL_PLATFORM_UI_H
#include "fenestra_platform.h"

/* Core-internal UI subobject for FxPlatformOwner (Track C3).
 * Transitional seam: before C3c extracts the 36 UI fields out of
 * FxPlatformOwner into a separately allocated struct FxOwnerUi, fxi_owner_ui()
 * maps directly onto the owner itself so C3a/C3b stay 100% buildable. */
#ifdef FX_OWNER_UI_SEPARATE
struct FxOwnerUi {
    uint32_t control_count;
    uint64_t event_serial;
    FxUiControl controls[FX_UI_CONTROLS];
    uint32_t control_revisions[FX_UI_CONTROLS];
    FxUiEvent events[FX_UI_EVENTS];
    uint32_t event_head, event_count;
    _Atomic uint32_t ui_lock, dropped_inputs, ui_references;
    _Atomic uint64_t ui_focus;
    _Atomic uint32_t ui_page_references;
    uint8_t ui_order[FX_UI_CONTROLS];
    _Atomic uint64_t ui_submission;
    char event_text[FX_UI_EVENTS][FX_UI_INPUT_TEXT];
    _Atomic uint32_t ui_cancel_state;
    FxUiEvent ui_cancel;
    _Atomic uintptr_t ui_dispatch_domain;
    uintptr_t ui_dispatch_registered_next, ui_dispatch_ready_next;
    _Atomic uint32_t ui_dispatch_queued;
    _Atomic uint32_t ui_presence;
    uint32_t ui_presence_revision;
    FxIndexMemory ui_event_memory;
    FxUiTextEvent *ui_event_buffer;
    _Atomic uint32_t ui_event_capacity;
    uint32_t ui_event_bytes, ui_event_peak;
    FxAllocationObserver ui_event_observer;
    FxUiControlStore *ui_controls;
    FxIndexMemory ui_control_memory;
    uint32_t ui_control_budget;
    uint32_t ui_root_index, ui_live_top_level, ui_visible_count;
    FxUiControlExt *ui_inline_ext[FX_UI_CONTROLS];
};

static inline FxOwnerUi *fxi_owner_ui(const FxPlatformOwner *o) {
    return o ? o->ui : 0;
}
#else
typedef FxPlatformOwner FxOwnerUi;

static inline FxOwnerUi *fxi_owner_ui(const FxPlatformOwner *o) {
    return (FxOwnerUi *)o;
}
#endif

#endif
