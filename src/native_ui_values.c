#include "internal/native_ui_internal.h"
#include "internal/platform_ui_internal.h"

/* Text was bounded/validated at publication. Decode UTF-8 into owned native
 * UTF-16 storage; never pass module pointers to Nikon's GUI. */
void fxi_native_ui_utf16(uint16_t out[FX_UI_TEXT_V2], const char *in) {
    uint32_t i = 0, n = 0;
    while (in[i] && n < FX_UI_TEXT_V2 - 1u) {
        uint32_t c = (uint8_t)in[i++], extra = 0;
        if (c >= 0xf0u) {
            c &= 7u;
            extra = 3u;
        } else if (c >= 0xe0u) {
            c &= 15u;
            extra = 2u;
        } else if (c >= 0xc0u) {
            c &= 31u;
            extra = 1u;
        }
        uint32_t truncated = 0u;
        for (uint32_t j = 0; j < extra; ++j) {
            uint8_t b = (uint8_t)in[i];
            if (!b) {
                truncated = 1u;
                break;
            }
            ++i;
            c = (c << 6) | (b & 63u);
        }
        if (truncated) break;
        if (c >= 0x10000u) {
            /* Surrogate pair requires 2 UTF-16 code units plus trailing NUL (P1-19). */
            if (n + 2u > FX_UI_TEXT_V2 - 1u) break;
            c -= 0x10000u;
            out[n++] = (uint16_t)(0xd800u + (c >> 10));
            out[n++] = (uint16_t)(0xdc00u + (c & 1023u));
        } else
            out[n++] = (uint16_t)c;
    }
    out[n] = 0;
}

static void copy_cstr(char dst[FX_UI_TEXT_V2], const char *src, size_t max_src) {
    size_t n = 0u;
    while (n < FX_UI_TEXT_V2 - 1u && n < max_src && src[n]) {
        dst[n] = src[n];
        ++n;
    }
    dst[n] = '\0';
}

static void fetch_control_strings_locked(FxNativeUi *u, const FxUiControl *c,
                                         char label_out[FX_UI_TEXT_V2], char value_out[FX_UI_TEXT_V2]) {
    if (c->id && u->owner) {
        if (fxi_ui_get_label_text_locked(u->owner, c->id, label_out, value_out) != FX_OK) {
            copy_cstr(label_out, c->label, sizeof(c->label));
            copy_cstr(value_out, c->text, sizeof(c->text));
        }
    } else {
        copy_cstr(label_out, c->label, sizeof(c->label));
        copy_cstr(value_out, c->text, sizeof(c->text));
    }
    if (c->kind == FX_UI_DIALOG && !value_out[0]) memcpy(value_out, label_out, FX_UI_TEXT_V2);
    if (c->kind == FX_UI_SWITCH) copy_cstr(value_out, c->value ? "On" : "Off", 4u);
    if (c->kind == FX_UI_CHOICE) {
        if (!c->id || !u->owner ||
            fxi_ui_get_option_text_locked(u->owner, c->id, c->value, value_out) != FX_OK)
            copy_cstr(value_out, c->value < FX_UI_OPTIONS ? c->options[c->value] : "", FX_UI_OPTION_TEXT);
    }
}

static void apply_control_strings(FxNativeUi *u, uint32_t i,
                                  const char label[FX_UI_TEXT_V2], const char value[FX_UI_TEXT_V2],
                                  int *label_changed, int *value_changed) {
    uint16_t next[FX_UI_TEXT_V2];
    memset(next, 0, sizeof(next));
    fxi_native_ui_utf16(next, label);
    if (label_changed) *label_changed = memcmp(next, u->labels[i], sizeof(next)) != 0;
    memcpy(u->labels[i], next, sizeof(next));
    memcpy(u->row_labels[i], next, sizeof(next));
    memset(next, 0, sizeof(next));
    fxi_native_ui_utf16(next, value);
    if (value_changed) *value_changed = memcmp(next, u->values[i], sizeof(next)) != 0;
    memcpy(u->values[i], next, sizeof(next));
    memcpy(u->row_values[i], next, sizeof(next));
}

FxResult fxi_native_ui_copied_layout(FxNativeUi *u, FxUiControl *out, uint32_t *count,
                                     uint32_t *revision, uint32_t *versions, uint8_t *order) {
    return u->source && u->source->snapshot
               ? u->source->snapshot(u, out, count, revision, versions, order)
               : fx_ui_snapshot_layout(u->owner, out, FX_UI_CONTROLS, count, revision, versions, order);
}

FxResult fxi_native_ui_snapshot(FxNativeUi *u) {
    FxResult r;
    if (u->source && u->count) {
        uint32_t changed = 0u;
        r = fx_native_ui_refresh_values(u, &changed);
        return r == FX_EMPTY ? FX_OK : r;
    }
    uint32_t count = 0u, revision = 0u;
    r = fxi_native_ui_copied_layout(u, u->pending, &count, &revision, u->pending_control_revisions, u->pending_order);
    if (r != FX_OK) return r;
    if (count && u->owner && !fxi_ui_try_lock(u->owner)) return FX_BUSY;
    char label_buf[FX_UI_TEXT_V2], value_buf[FX_UI_TEXT_V2];
    for (uint32_t i = 0u; i < count; ++i) {
        fetch_control_strings_locked(u, &u->pending[i], label_buf, value_buf);
        apply_control_strings(u, i, label_buf, value_buf, 0, 0);
    }
    if (count && u->owner) fxi_ui_unlock(u->owner);
    memcpy(u->controls, u->pending, count * sizeof(*u->controls));
    memcpy(u->control_revisions, u->pending_control_revisions, count * sizeof(*u->control_revisions));
    memcpy(u->order, u->pending_order, count);
    u->count = count;
    u->revision = revision;
    u->root_control = 0u;
    for (uint32_t i = 0u; i < u->count; ++i) {
        const FxUiControl *c = &u->controls[i];
        if ((c->flags & (FX_UI_ROOT | FX_UI_RETIRED)) == FX_UI_ROOT) u->root_control = c->id;
    }
    return FX_OK;
}

uint32_t fxi_native_ui_picker_count(const FxUiControl *c) {
    return c->kind == FX_UI_CHOICE ? c->option_count
               : (c->kind == FX_UI_SWITCH || c->kind == FX_UI_DIALOG || c->kind == FX_UI_DOCUMENT) ? 2u : 0u;
}

FxResult fxi_native_ui_picker_stage(FxNativeUi *u, const FxUiControl *c, uint32_t revision, uint32_t ui_revision) {
    if (!revision || !fxi_native_ui_picker_count(c)) return FX_STATE;
    uint64_t active = atomic_load(&u->picker_active);
    if (active && u->picker_views[active & 1u].revision == revision &&
        !memcmp(&u->picker_views[active & 1u].control, c, sizeof(*c))) {
        u->picker_staged = 0u;
        return FX_OK;
    }
    uint32_t bank = active ? ((uint32_t)active & 1u) ^ 1u : 0u;
    if (atomic_load(&u->picker_readers[bank])) return FX_BUSY;
    if (active > UINT64_MAX - 2u) return FX_BUDGET;
    u->picker_views[bank] = (FxNativePickerView){.control = *c, .revision = revision};
    u->picker_staged = ((active & ~UINT64_C(1)) + 2u) | bank;
    u->picker_staged_revision = ui_revision;
    return FX_OK;
}

void fxi_native_ui_picker_publish(FxNativeUi *u) {
    if (u->picker_staged) {
        atomic_store(&u->picker_active, u->picker_staged);
        u->picker_staged = 0u;
    }
}

FxResult fx_native_ui_picker_snapshot(FxNativeUi *u, FxNativePickerView *out) {
    if (!u || !u->owner || !out) return FX_ARGUMENT;
    for (uint32_t attempt = 0; attempt < 4u; ++attempt) {
        uint64_t active = atomic_load(&u->picker_active);
        if (!active) return FX_STATE;
        uint32_t bank = (uint32_t)active & 1u;
        atomic_fetch_add(&u->picker_readers[bank], 1u);
        if (atomic_load(&u->picker_active) == active) {
            *out = u->picker_views[bank];
            atomic_fetch_sub(&u->picker_readers[bank], 1u);
            return FX_OK;
        }
        atomic_fetch_sub(&u->picker_readers[bank], 1u);
    }
    FxOwnerUi *oui = fxi_owner_ui(u->owner);
    if (oui) atomic_fetch_add(&oui->dropped_inputs, 1u);
    return FX_BUSY;
}

void fxi_native_ui_picker_labels_locked(FxNativeUi *u, const FxUiControl *c, uint32_t *changed_out) {
    uint32_t changed = 0u, count = fxi_native_ui_picker_count(c);
    if (count > FX_UI_MAX_OPTIONS) count = FX_UI_MAX_OPTIONS;
    char text_buf[FX_UI_TEXT_V2];
    uint16_t next[FX_UI_TEXT_V2];
    for (uint32_t i = 0u; i < FX_UI_MAX_OPTIONS; ++i) {
        if (i < count) {
            if (c->kind == FX_UI_CHOICE) {
                if (!c->id || !u->owner ||
                    fxi_ui_get_option_text_locked(u->owner, c->id, i, text_buf) != FX_OK)
                    copy_cstr(text_buf, i < FX_UI_OPTIONS ? c->options[i] : "", FX_UI_OPTION_TEXT);
            } else if (c->kind == FX_UI_SWITCH)
                copy_cstr(text_buf, i ? "On" : "Off", 4u);
            else if (c->kind == FX_UI_DOCUMENT)
                copy_cstr(text_buf, i ? "Next" : "Previous", 9u);
            else
                copy_cstr(text_buf, i ? "Cancel" : "OK", 7u);
        } else {
            text_buf[0] = '\0';
        }
        memset(next, 0, sizeof(next));
        fxi_native_ui_utf16(next, text_buf);
        if (memcmp(next, u->option_text[i], sizeof(next))) {
            if (i < FX_UI_OPTIONS) changed |= 1u << (FX_UI_CONTROLS + i);
            else changed |= FX_NATIVE_UI_STRUCTURE;
        }
        memcpy(u->option_text[i], next, sizeof(next));
    }
    if (changed_out) *changed_out = changed;
}

void fxi_native_ui_recovery_clear(FxNativeUi *u) {
    if (u->recovery_notice) {
        u->recovery_notice = 0u;
        u->recovery_dirty = 1u;
        u->recovery_restore = 1u;
    }
    u->recovery_focus = 0u;
    u->recovery_error = FX_OK;
}

void fxi_native_ui_recovery_note(FxNativeUi *u, uint32_t page, uint32_t kind, FxResult error) {
    if (u->recovery_notice == FX_NATIVE_UI_RECOVER_NAVIGATION && kind == FX_NATIVE_UI_RECOVER_UPDATE)
        kind = FX_NATIVE_UI_RECOVER_NAVIGATION;
    if (u->recovery_notice != kind || u->recovery_page != page || u->recovery_error != error) {
        if (!u->recovery_notice && kind == FX_NATIVE_UI_RECOVER_UPDATE) {
            FxNativeMenu *m = u->pages[fx_native_ui_slot(u, page)];
            uint32_t at = fx_native_page_row_index(&m->page);
            u->recovery_return = u->source ? fx_native_ui_window_focus(u)
                                           : (at < m->descriptor.count ? m->rows[at].word[6]
                                                                       : u->row_base + FX_NATIVE_UI_BACK_ROW);
        }
        u->recovery_notice = kind;
        u->recovery_page = page;
        u->recovery_error = error;
        u->recovery_dirty = u->recovery_focus = 1u;
        u->recovery_restore = 0u;
    }
}

uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t row, int *enabled) {
    if (!u || !enabled || row < u->row_base) return 0;
    if (row == u->row_base + FX_NATIVE_UI_NOTICE_ROW) {
        *enabled = u->owner->phase == FX_OWNER_RUNNING;
        return 0u;
    }
    uint32_t i = row - u->row_base;
    if (i >= FX_UI_CONTROLS && i < FX_UI_CONTROLS + FX_UI_MAX_OPTIONS && u->editing < u->count) {
        *enabled = (u->controls[u->editing].flags & (FX_UI_ENABLED | FX_UI_VISIBLE)) ==
                       (FX_UI_ENABLED | FX_UI_VISIBLE) &&
                   i - FX_UI_CONTROLS < fxi_native_ui_picker_count(&u->controls[u->editing]) &&
                   u->owner->phase == FX_OWNER_RUNNING;
        if (fx_native_ui_reader_current(u)) *enabled = *enabled && fx_native_ui_reader_enabled(u, i - FX_UI_CONTROLS);
        return 0; /* Picker labels have no separate value column. */
    }
    if (i >= u->count) {
        if (i < FX_UI_CONTROLS) {
            *enabled = 0; /* Reserved rows have resolved, empty value resources. */
            return u->text_base + FX_NATIVE_UI_ROW_VALUES + i;
        }
        return 0; /* Back remains navigable after FINISH. */
    }
    *enabled = (u->controls[i].flags & FX_UI_ENABLED) != 0 && u->owner->phase == FX_OWNER_RUNNING;
    if ((u->controls[i].kind == FX_UI_DIALOG || u->controls[i].kind == FX_UI_DOCUMENT) && u->dialog) return 0u;
    return u->text_base + FX_NATIVE_UI_ROW_VALUES + i;
}

static void apply_pending_controls_locked(FxNativeUi *u, uint32_t count, uint32_t picker, uint32_t *changed_rows) {
    char label_buf[FX_UI_TEXT_V2], value_buf[FX_UI_TEXT_V2];
    for (uint32_t i = 0u; i < count; ++i) {
        const FxUiControl *next = &u->pending[i];
        int rev_changed = (i >= u->count) || (u->control_revisions[i] != u->pending_control_revisions[i]);
        u->control_revisions[i] = u->pending_control_revisions[i];
        if (!rev_changed && !memcmp(&u->controls[i], next, sizeof(*next))) continue;
        fetch_control_strings_locked(u, next, label_buf, value_buf);
        int label_changed = 0, value_changed = 0;
        apply_control_strings(u, i, label_buf, value_buf, &label_changed, &value_changed);
        if (i < u->count && label_changed) u->title_pending = 1u;
        if (picker && i == u->editing && next->kind == FX_UI_DIALOG && value_changed) u->title_pending = 1u;
        u->controls[i] = *next;
        *changed_rows |= 1u << i;
    }
}

static FxResult refresh_analyze_structural(FxNativeUi *u, uint32_t count, uint32_t picker,
                                           uint32_t reproject, uint32_t revision, uint32_t all_options,
                                           uint32_t *structural_out, uint32_t *option_mask_out) {
    if (count < u->count && !u->source) return FX_STATE;
    uint32_t structural = reproject || u->structure_pending || count != u->count ||
                          memcmp(u->order, u->pending_order, count);
    for (uint32_t i = 0; i < count && i < u->count; ++i) {
        const FxUiControl *old = &u->controls[i], *next = &u->pending[i];
        if (old->id != next->id || old->parent != next->parent || old->kind != next->kind ||
            ((old->flags ^ next->flags) & FX_UI_ROOT)) {
            if (!u->source) return FX_STATE;
            structural = 1u;
        }
        if ((old->flags ^ next->flags) & (FX_UI_VISIBLE | FX_UI_RETIRED)) structural = 1u;
    }
    uint32_t option_mask = 0u;
    if (picker) {
        if (u->editing >= count) return FX_STATE;
        const FxUiControl *old = &u->controls[u->editing], *next = &u->pending[u->editing];
        FxResult r = fxi_native_ui_picker_stage(u, next, u->pending_control_revisions[u->editing], revision);
        if (r != FX_OK) return r; /* Neither logical native snapshot nor text changed. */
        if (fxi_native_ui_picker_count(old) != fxi_native_ui_picker_count(next)) structural = 1u;
        if (((old->flags ^ next->flags) & (FX_UI_ENABLED | FX_UI_VISIBLE)) ||
            u->owner->phase != FX_OWNER_RUNNING) {
            option_mask = all_options;
            if (fxi_native_ui_picker_count(next) > FX_UI_OPTIONS) structural = 1u;
        }
    }
    *structural_out = structural;
    *option_mask_out = option_mask;
    return FX_OK;
}

static void refresh_update_legacy_routes(FxNativeUi *u, uint32_t count) {
    /* Paged slots already committed immutable replacement programs.
     * Legacy slots keep their original one-identity-per-slot contract. */
    for (uint32_t p = 0; !u->source && p < FX_NATIVE_UI_PAGES - 1u; ++p)
        if (u->pages[p]) {
            FxNativeMenu *m = u->pages[p];
            for (uint32_t i = 0; i < count; ++i) {
                uint32_t kind = u->controls[i].kind;
                uint64_t next = (u->controls[i].flags & FX_UI_RETIRED)
                                    ? u->profile.stay
                                    : kind == FX_UI_PAGE
                                          ? (u->source && u->source->destination ? u->source->destination(u, i)
                                                                                 : u->page_base + i + 1u)
                                          : kind == FX_UI_ACTION ? u->profile.stay : fx_native_ui_picker_id(u);
                for (uint32_t row = 0; row < m->descriptor.count; ++row)
                    if (m->rows[row].word[6] == u->row_base + i)
                        m->rows[row].word[4] = (m->rows[row].word[4] & ~UINT32_C(0x40)) |
                                               (kind == FX_UI_ACTION ? 0u : 0x40u);
                for (uint32_t e = 0; e < FX_NATIVE_EVENTS; ++e) {
                    uint32_t event = (uint32_t)m->handlers[i][e].event & 65535u;
                    for (uint32_t k = 0; k < 4u; ++k)
                        if (event == u->profile.select_events[k]) m->handlers[i][e].next = next;
                }
            }
        }
}

FxResult fx_native_ui_refresh_values(FxNativeUi *u, uint32_t *changed_rows) {
    if (!u || !u->owner || !changed_rows) return FX_ARGUMENT;
    *changed_rows = 0u;
    /* The editor owns a session snapshot; late PUT is applied after close.
     * Never run ordinary list reflow/title mutation on a keyboard descriptor. */
    if (fx_native_ui_editor_current(u)) return FX_EMPTY;
    if (fx_native_ui_reader_current(u)) return fx_native_ui_reader_refresh(u, changed_rows);
    uint32_t picker = u->pinned[FX_NATIVE_UI_PAGES - 1u];
    uint32_t all_options = ((1u << FX_UI_OPTIONS) - 1u) << FX_UI_CONTROLS, option_mask = 0u;
    uint32_t count, revision;
    FxResult r = fxi_native_ui_copied_layout(u, u->pending, &count, &revision,
                                             u->pending_control_revisions, u->pending_order);
    if (r != FX_OK) return r;
    uint32_t reproject = u->source && !picker && u->projection_pending;
    uint32_t unsubmitted = atomic_load_explicit(&u->presented_revision, memory_order_acquire) != u->revision;
    if (!unsubmitted) u->structure_pending = u->title_pending = u->picker_rows_pending = 0u;
    if (revision == u->revision && !reproject) {
        if (!unsubmitted) return FX_EMPTY;
        uint32_t wide_picker = picker && u->editing < u->count &&
                               fxi_native_ui_picker_count(&u->controls[u->editing]) > FX_UI_OPTIONS;
        *changed_rows = (u->count ? (1u << u->count) - 1u : 0u) | (picker ? all_options : 0u) |
                        ((u->structure_pending || wide_picker) ? FX_NATIVE_UI_STRUCTURE : 0u) |
                        (u->title_pending ? FX_NATIVE_UI_TITLE : 0u);
        return FX_OK;
    }
    uint32_t structural = 0u;
    r = refresh_analyze_structural(u, count, picker, reproject, revision, all_options, &structural, &option_mask);
    if (r != FX_OK) return r;
    FxNativeRowProgram *programs[FX_UI_CONTROLS];
    r = fx_native_ui_routes_prepare(u, count, programs);
    if (r != FX_OK) {
        u->picker_staged = 0u;
        return r;
    }
    uint64_t focus = !picker && structural ? (reproject ? u->return_focus : fx_native_ui_window_focus(u)) : 0u;
    if (!fxi_ui_try_lock(u->owner)) {
        fx_native_ui_routes_abort(u, programs);
        u->picker_staged = 0u;
        return FX_BUSY;
    }
    if (picker) {
        uint32_t picker_changed = 0u;
        fxi_native_ui_picker_labels_locked(u, &u->pending[u->editing], &picker_changed);
        option_mask |= picker_changed;
    }
    apply_pending_controls_locked(u, count, picker, changed_rows);
    fxi_ui_unlock(u->owner);
    fx_native_ui_routes_commit(u, programs);
    for (uint32_t i = count; i < u->count; ++i) {
        memset(&u->controls[i], 0, sizeof(u->controls[i]));
        u->control_revisions[i] = 0u;
        memset(u->labels[i], 0, sizeof(u->labels[i]));
        memset(u->values[i], 0, sizeof(u->values[i]));
        memset(u->row_labels[i], 0, sizeof(u->row_labels[i]));
        memset(u->row_values[i], 0, sizeof(u->row_values[i]));
    }
    u->count = count;
    u->revision = revision;
    memcpy(u->order, u->pending_order, count);
    u->root_control = 0u;
    for (uint32_t i = 0; i < count; ++i)
        if ((u->controls[i].flags & (FX_UI_ROOT | FX_UI_RETIRED)) == FX_UI_ROOT) u->root_control = u->controls[i].id;
    if (!picker && structural) fx_native_ui_window_restore(u, focus);
    if (reproject) u->projection_pending = 2u;
    u->picker_rows_pending |= option_mask;
    if (structural) {
        u->structure_pending = 1u;
        refresh_update_legacy_routes(u, count);
    }
    if (unsubmitted) *changed_rows = u->count ? (1u << u->count) - 1u : 0u;
    *changed_rows |= u->picker_rows_pending | (structural ? FX_NATIVE_UI_STRUCTURE : 0u) |
                     (u->title_pending ? FX_NATIVE_UI_TITLE : 0u);
    /* A successful no-op publication may advance the acknowledgement without
     * painting. An earlier failed submission must instead retry every row. */
    return FX_OK;
}

FxResult fx_native_ui_recover_values(FxNativeUi *u, uint32_t page, uint32_t *changed) {
    FxResult result = fx_native_ui_refresh_values(u, changed);
    if (!u || !u->request_refresh || !changed) return result;
    uint32_t slot = fx_native_ui_slot(u, page);
    if (slot >= FX_NATIVE_UI_PAGES - 1u || !u->pinned[slot] || !u->pages[slot]) return result;
    if (result == FX_BUDGET) fxi_native_ui_recovery_note(u, page, FX_NATIVE_UI_RECOVER_UPDATE, result);
    else if (result == FX_OK || result == FX_EMPTY) {
        if (u->recovery_notice == FX_NATIVE_UI_RECOVER_UPDATE) fxi_native_ui_recovery_clear(u);
    } else
        return result;
    if (u->recovery_dirty) {
        *changed |= FX_NATIVE_UI_STRUCTURE | FX_NATIVE_UI_NOTICE;
        return FX_OK;
    }
    return result == FX_BUDGET ? FX_EMPTY : result;
}

uint32_t fx_native_ui_repaint_rows(const FxNativeUi *u, const FxNativePage *page, uint32_t changes) {
    if (!u || !page || !page->descriptor) return 0u;
    const FxNativeDescriptor *d = (const FxNativeDescriptor *)page->descriptor;
    if (!d->rows || !d->count || d->count > FX_NATIVE_ROWS) return 0u;
    if ((changes & FX_NATIVE_UI_STRUCTURE) || d->count > 32u)
        return d->count >= 32u ? UINT32_MAX : (1u << d->count) - 1u;
    const FxNativeRow *rows = (const FxNativeRow *)d->rows;
    uint32_t result = 0u;
    for (uint32_t i = 0; i < d->count && i < 32u; ++i) {
        uint32_t index = rows[i].word[6] - u->row_base;
        if (index < FX_UI_CONTROLS + FX_UI_OPTIONS && (changes & (1u << index))) result |= 1u << i;
    }
    return result;
}

int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **out, uint32_t *bytes) {
    if (!u || !out || !bytes || id < u->text_base || id >= u->text_base + FX_NATIVE_UI_TEXTS) return 0;
    if (fx_native_ui_reader_text(u, id, out, bytes)) return 1;
    uint32_t n = id - u->text_base;
    const uint16_t *value = 0;
    if (n < FX_UI_CONTROLS) {
        /* A reserved native widget still resolves its label at construction.
         * Supply a completed blank, rather than an unavailable empty resource. */
        static const uint16_t blank[] = u" ";
        value = n < u->count ? u->labels[n] : blank;
    } else if (n < 2u * FX_UI_CONTROLS)
        value = u->values[n - FX_UI_CONTROLS];
    else if (n < 2u * FX_UI_CONTROLS + FX_UI_MAX_OPTIONS)
        value = u->option_text[n - 2u * FX_UI_CONTROLS];
    else if (n < FX_NATIVE_UI_ROW_VALUES)
        value = u->row_labels[n - FX_NATIVE_UI_ROW_LABELS];
    else if (n < FX_NATIVE_UI_BACK_TEXT)
        value = u->row_values[n - FX_NATIVE_UI_ROW_VALUES];
    else if (n == FX_NATIVE_UI_BACK_TEXT) {
        static const uint16_t back[] = u"Back";
        value = back;
    } else {
        static const uint16_t retry[] = u"UI unavailable; Retry";
        value = retry;
    }
    uint32_t len = 0;
    /* Native shaping treats an empty resource as unfinished and can retain
     * stale value pixels. A resolved blank is still visually empty; the
     * public control snapshot and its logical text remain unchanged. */
    static const uint16_t empty[] = u" ";
    if (!value[0]) value = empty;
    while (len < FX_UI_TEXT_V2 && value[len]) ++len;
    *out = value;
    *bytes = len * 2u;
    return 1;
}
