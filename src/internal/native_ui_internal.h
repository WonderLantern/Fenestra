#ifndef FENESTRA_INTERNAL_NATIVE_UI_H
#define FENESTRA_INTERNAL_NATIVE_UI_H
#include "fenestra_memory.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_ui_callbacks.h"
#include "internal/platform_internal.h"

/* Core-internal native UI helpers (prefixed fxi_ so Core PIE export extraction
 * excludes them and core_abi_sha256 remains unchanged). */
void fxi_native_ui_utf16(uint16_t out[FX_UI_TEXT_V2], const char *in);
FxResult fxi_native_ui_copied_layout(FxNativeUi *u, FxUiControl *out, uint32_t *count,
                                     uint32_t *revision, uint32_t *versions, uint8_t *order);
FxResult fxi_native_ui_snapshot(FxNativeUi *u);
uint32_t fxi_native_ui_picker_count(const FxUiControl *c);
FxResult fxi_native_ui_picker_stage(FxNativeUi *u, const FxUiControl *c,
                                    uint32_t revision, uint32_t ui_revision);
void fxi_native_ui_picker_publish(FxNativeUi *u);
void fxi_native_ui_picker_labels_locked(FxNativeUi *u, const FxUiControl *c, uint32_t *changed_out);
void fxi_native_ui_recovery_clear(FxNativeUi *u);
void fxi_native_ui_recovery_note(FxNativeUi *u, uint32_t page, uint32_t kind, FxResult error);
#endif
