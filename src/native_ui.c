#include "internal/native_ui_internal.h"
#include "internal/platform_ui_internal.h"

void fx_native_ui_account_retained(FxNativeUi *u) {
    if (!u) return;
    for (uint32_t i = 0u; i < FX_NATIVE_UI_PAGES; ++i)
        if (atomic_load_explicit(&u->pages[i], memory_order_seq_cst))
            fx_native_ui_keep(u, &u->page_accounted[i], (uint32_t)sizeof(FxNativeMenu));
    if (atomic_load_explicit(&u->editor, memory_order_seq_cst))
        fx_native_ui_keep(u, &u->editor_accounted, (uint32_t)sizeof(FxNativeUiEditor));
    if (atomic_load_explicit(&u->reader, memory_order_seq_cst))
        fx_native_ui_keep(u, &u->reader_accounted, (uint32_t)sizeof(FxNativeUiReader));
}

/* Own layout, for read-only external validation of actual native row/event
 * identity. No firmware runtime path consumes this observation table. */
const uint32_t fx_native_ui_topology_metadata[10] = {0x46585554u, 2u,
    offsetof(FxNativeUi, page_base), offsetof(FxNativeUi, row_base), offsetof(FxNativeUi, order),
    offsetof(FxNativeUi, layout_revisions), offsetof(FxOwnerUi, ui_order),
    offsetof(FxNativeUi, actions), offsetof(FxNativeUi, profile) + offsetof(FxNativeMenuProfile, select_events),
    FX_UI_CONTROLS};

int fx_native_ui_page_matches(const FxNativeUi *u, const FxNativePage *page) {
    if (!u || !page) return 0;
    uint32_t slot = fx_native_ui_slot(u, page->identity >> 16);
    if (slot >= FX_NATIVE_UI_PAGES) return 0;
    if (slot == FX_NATIVE_UI_PAGES - 1u && fx_native_ui_editor_current(u))
        return page->descriptor == u->editor->native.page.descriptor;
    return u->pages[slot] && page->descriptor == (uintptr_t)&u->pages[slot]->descriptor;
}

FxResult fx_native_ui_presented(FxNativeUi *u, uint32_t revision) {
    if (!u || !u->owner || revision != u->revision) return FX_STALE;
    if (u->picker_staged && u->picker_staged_revision != revision) return FX_STALE;
    fxi_native_ui_picker_publish(u);
    atomic_store_explicit(&u->presented_revision, revision, memory_order_release);
    FxOwnerUi *oui = fxi_owner_ui(u->owner);
    if (!oui) return FX_STATE;
    uint64_t focus = atomic_load_explicit(&oui->ui_focus, memory_order_acquire);
    atomic_store_explicit(&oui->ui_submission, ((uint64_t)revision << 32) | (focus >> 33), memory_order_release);
    if (u->projection_pending == 2u && !u->pinned[FX_NATIVE_UI_PAGES - 1u]) {
        u->projection_pending = 0u;
        u->return_focus = 0u;
    }
    u->recovery_dirty = u->recovery_focus = u->recovery_restore = 0u;
    return FX_OK;
}

FxResult fx_native_ui_init(FxNativeUi *u, FxPlatformOwner *owner, const FxNativeMenuProfile *profile,
                           void *(*allocate)(uint32_t), uint32_t page, uint32_t text, uint32_t row,
                           const uintptr_t actions[FX_UI_CONTROLS], const uintptr_t options[FX_UI_OPTIONS],
                           const uintptr_t callbacks[5]) {
    if (!u || !owner || !profile || !allocate || !actions || !options || !callbacks || !page ||
        page > 65535u - FX_NATIVE_UI_PAGES || row > 65535u - FX_NATIVE_UI_NOTICE_ROW ||
        text > UINT32_MAX - FX_NATIVE_UI_TEXTS)
        return FX_ARGUMENT;
    if (u->owner) return FX_BUSY;
    memset(u, 0, sizeof(*u));
    u->owner = owner;
    u->profile = *profile;
    u->allocate = allocate;
    u->observer = fx_platform_account_observer(owner, "ui.native");
    u->page_base = page;
    u->text_base = text;
    u->row_base = row;
    u->editing = UINT32_MAX;
    memcpy(u->actions, actions, sizeof(u->actions));
    for (uint32_t i = 0u; i < FX_UI_MAX_OPTIONS; ++i)
        u->options[i] = i < FX_UI_OPTIONS ? options[i] : options[0];
    memcpy(u->callbacks, callbacks, sizeof(u->callbacks));
    return FX_OK;
}

void fx_native_ui_identity(FxNativeUi *u, const char *identity) {
    if (u && identity) fxi_native_ui_utf16(u->contribution_title, identity);
}

int fx_native_ui_root_visible(FxNativeUi *u) {
    if (!u || !u->owner) return 0;
    /* Use lock-free full-graph presence summary so >16 controls never fail
     * with FX_BOUNDS on the 16-slot snapshot buffer (P1-19). */
    uint32_t count = 0u;
    int visible = 0;
    if (fx_ui_presence(u->owner, &count, &visible) == FX_OK) return count == 0u ? 1 : visible;
    for (uint32_t i = 0; i < u->count; ++i)
        if ((u->controls[i].flags & (FX_UI_ROOT | FX_UI_RETIRED)) == FX_UI_ROOT)
            return (u->controls[i].flags & FX_UI_VISIBLE) != 0u;
    for (uint32_t i = 0; i < u->count; ++i)
        if ((u->controls[i].flags & (FX_UI_RETIRED | FX_UI_VISIBLE)) == FX_UI_VISIBLE) return 1;
    return u->count == 0u; /* Compatibility with a module's legacy action entry. */
}

static FxResult navigation_active(FxNativeUi *u) {
    uint32_t slot = u->navigation_slot;
    if (slot >= u->count || u->controls[slot].id != u->navigation_control ||
        u->controls[slot].kind != u->navigation_kind || u->controls[slot].parent != u->navigation_parent)
        return FX_STALE;
    return fx_ui_observed_active(u->owner, &u->controls[slot]);
}

FxResult fx_native_ui_prepare_navigation(FxNativeUi *u, const FxNativePage *page, uint32_t *destination) {
    if (!u || !page || !destination) return FX_ARGUMENT;
    *destination = 0u;
    if (!u->request_refresh || u->navigation_pending != 1u) return FX_EMPTY;
    if ((page->identity >> 16) != u->navigation_source || !fx_native_ui_page_matches(u, page) ||
        !u->pinned[fx_native_ui_slot(u, u->navigation_source)]) {
        u->navigation_pending = 0u;
        fxi_native_ui_recovery_clear(u);
        return FX_EMPTY;
    }
    FxResult active = navigation_active(u);
    if (active == FX_BUSY) return active;
    if (active != FX_OK) {
        u->navigation_pending = 0u;
        fxi_native_ui_recovery_clear(u);
        return FX_EMPTY;
    }
    FxNativePage *prepared = fx_native_ui_page(u, u->navigation_target);
    if (!prepared) {
        u->navigation_pending = 2u;
        fxi_native_ui_recovery_note(u, u->navigation_source, FX_NATIVE_UI_RECOVER_NAVIGATION, FX_BUDGET);
        return FX_EMPTY;
    }
    active = navigation_active(u);
    if (active == FX_BUSY) return active;
    if (active != FX_OK) {
        u->navigation_pending = 0u;
        fxi_native_ui_recovery_clear(u);
        return FX_EMPTY;
    }
    *destination = u->navigation_target;
    u->navigation_pending = 0u;
    fxi_native_ui_recovery_clear(u);
    return FX_OK;
}

FxResult fx_native_ui_action(FxNativeUi *u, uint32_t slot) {
    if (!u || slot >= u->count) return FX_ARGUMENT;
    if (u->owner->phase != FX_OWNER_RUNNING) return FX_STATE;
    FxUiControl *c = &u->controls[slot];
    if ((c->flags & (FX_UI_ENABLED | FX_UI_VISIBLE)) != (FX_UI_ENABLED | FX_UI_VISIBLE)) return FX_EMPTY;
    if (c->kind == FX_UI_ACTION)
        return fx_ui_route_observed(u->owner, c, u->control_revisions[slot], FX_INPUT_ACTIVATE, 0u);
    FxResult active = fx_ui_observed_active(u->owner, c);
    if (active != FX_OK) return active;
    /* Selecting a row does not prove the target page opened. Its original
     * native open callback publishes focus, even when this queue is full. */
    if (c->kind != FX_UI_PAGE) {
        FxOwnerUi *oui = fxi_owner_ui(u->owner);
        if (u->pinned[FX_NATIVE_UI_PAGES - 1u] ||
            (oui && atomic_load_explicit(&oui->ui_cancel_state, memory_order_acquire)))
            return FX_BUSY;
        if (u->source) {
            /* A fresh forward session cannot reuse another control's native
             * widget class; the old session remains allocated for late refs. */
            atomic_store(&u->pages[FX_NATIVE_UI_PAGES - 1u], 0);
            atomic_store(&u->page_accounted[FX_NATIVE_UI_PAGES - 1u], 0u);
        }
        u->editing = slot;
    }
    return FX_OK;
}

FxResult fx_native_ui_option(FxNativeUi *u, uint32_t option) {
    if (!u || u->editing >= u->count) return FX_STATE;
    if (!u->pinned[FX_NATIVE_UI_PAGES - 1u]) return FX_STALE;
    if (fx_native_ui_reader_current(u)) return fx_native_ui_reader_option(u, option);
    FxNativePickerView view;
    FxResult r = fx_native_ui_picker_snapshot(u, &view);
    if (r != FX_OK) return r;
    const FxUiControl *c = &view.control;
    if (c->kind == FX_UI_DIALOG) {
        if (option > 1u) return FX_ARGUMENT;
        r = fx_ui_route_observed(u->owner, c, view.revision, option ? FX_INPUT_CANCEL : FX_INPUT_ACCEPT, option);
    } else
        r = fx_ui_route_observed(u->owner, c, view.revision, FX_INPUT_CHANGE, option);
    if (r == FX_OK) u->picker_completed = 1u;
    return r;
}

static FxResult event_dispatch_row(FxNativeUi *u, uint32_t id, uint32_t slot, uint32_t ident,
                                   const FxNativeEvent *event) {
    uint32_t code = (uint32_t)event->event & 65535u, selection = 0u;
    for (uint32_t i = 0; i < 4u; ++i) selection |= code == u->profile.select_events[i];
    if (!selection) return FX_EMPTY;
    if (!fx_native_ui_row_visible(u, id, ident)) return FX_EMPTY;
    if (ident == u->row_base + FX_NATIVE_UI_NOTICE_ROW) {
        if (!u->request_refresh || !u->recovery_notice || u->owner->phase != FX_OWNER_RUNNING) return FX_STATE;
        if (u->recovery_notice == FX_NATIVE_UI_RECOVER_NAVIGATION) u->navigation_pending = 1u;
        u->request_refresh(u->owner);
        return FX_BUSY;
    }
    if (slot == FX_NATIVE_UI_PAGES - 1u) {
        if (ident < u->row_base + FX_UI_CONTROLS || ident - u->row_base - FX_UI_CONTROLS >= FX_UI_MAX_OPTIONS)
            return FX_STALE;
        return fx_native_ui_option(u, ident - u->row_base - FX_UI_CONTROLS);
    }
    if (ident < u->row_base || ident - u->row_base >= FX_UI_CONTROLS) return FX_STALE;
    uint32_t control = ident - u->row_base;
    FxResult result = fx_native_ui_action(u, control);
    if (result == FX_OK && u->request_refresh && u->controls[control].kind != FX_UI_ACTION) {
        u->navigation_pending = 1u;
        u->navigation_source = id;
        u->navigation_target = (uint32_t)event->next;
        u->navigation_slot = control;
        u->navigation_control = u->controls[control].id;
        u->navigation_kind = u->controls[control].kind;
        u->navigation_parent = u->controls[control].parent;
        u->recovery_return = u->source ? fx_native_ui_window_focus(u) : ident;
        u->request_refresh(u->owner);
        return FX_BUSY;
    }
    return result;
}

FxResult fx_native_ui_event(FxNativeUi *u, const FxNativePage *page, const FxNativeEvent *event) {
    if (!u || !u->owner || !page || !event) return FX_ARGUMENT;
    uint32_t id = page->identity >> 16;
    uint32_t slot = fx_native_ui_slot(u, id);
    if (slot >= FX_NATIVE_UI_PAGES) return FX_STALE;
    FxNativeMenu *menu = u->pages[slot];
    if (!menu || !u->pinned[slot] || page->descriptor != (uintptr_t)&menu->descriptor) return FX_STALE;
    if (menu->descriptor.events != (uintptr_t)menu->events || menu->descriptor.rows != (uintptr_t)menu->rows ||
        menu->descriptor.count > FX_NATIVE_ROWS)
        return FX_INTEGRITY;
    uintptr_t address = (uintptr_t)event, first = (uintptr_t)menu->handlers, last = first + sizeof(menu->handlers);
    for (uint32_t row = 0; row < menu->descriptor.count; ++row) {
        uintptr_t begin = menu->events[row];
        const FxNativeRowProgram *program = menu->programs[row];
        if (program) {
            uint32_t local = menu->rows[row].word[6] - u->row_base;
            if (!u->source || program->menu != menu || program->row != menu->rows[row].word[6] ||
                begin != (uintptr_t)program->events || local >= FX_UI_CONTROLS ||
                program->control != (local < u->count ? u->controls[local].id : 0u))
                return FX_INTEGRITY;
        } else if (begin < first || begin > last - FX_NATIVE_EVENTS * sizeof(*event) ||
                   (begin - first) % (FX_NATIVE_EVENTS * sizeof(*event)))
            return FX_INTEGRITY;
        if (address < begin || address >= begin + FX_NATIVE_EVENTS * sizeof(*event)) continue;
        if ((address - begin) % sizeof(*event)) return FX_ARGUMENT;
        return event_dispatch_row(u, id, slot, menu->rows[row].word[6], event);
    }
    return FX_STALE;
}

int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t row) {
    if (!u || row < u->row_base || row - u->row_base >= u->count) return 0;
    return u->controls[row - u->row_base].kind != FX_UI_ACTION;
}

int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t page, uint32_t row) {
    uint32_t slot = fx_native_ui_slot(u, page);
    if (!u || slot >= FX_NATIVE_UI_PAGES) return 0;
    if (row == u->row_base + FX_NATIVE_UI_BACK_ROW) return 1;
    if (row == u->row_base + FX_NATIVE_UI_NOTICE_ROW)
        return u->request_refresh && u->recovery_notice && u->recovery_page == page;
    uint32_t index = row - u->row_base;
    if (slot == FX_NATIVE_UI_PAGES - 1u)
        return u->editing < u->count && index >= FX_UI_CONTROLS &&
               index - FX_UI_CONTROLS < fxi_native_ui_picker_count(&u->controls[u->editing]) &&
               (u->controls[u->editing].flags & FX_UI_VISIBLE) != 0;
    if (index >= u->count) return 0;
    uint32_t parent = slot && slot <= u->count ? u->controls[slot - 1u].id : u->root_control;
    const FxUiControl *c = &u->controls[index];
    return c->parent == parent && (c->flags & FX_UI_VISIBLE) != 0;
}

FxResult fx_native_ui_open(FxNativeUi *u, uint32_t page) {
    uint32_t i = fx_native_ui_slot(u, page);
    if (!u || !u->owner || i >= FX_NATIVE_UI_PAGES) return FX_ARGUMENT;
    uint32_t control = u->root_control;
    if (i == FX_NATIVE_UI_PAGES - 1u) {
        FxOwnerUi *oui = fxi_owner_ui(u->owner);
        if (oui && atomic_load_explicit(&oui->ui_cancel_state, memory_order_acquire)) return FX_BUSY;
        if (u->editing >= u->count) return FX_STATE;
        control = u->controls[u->editing].id;
    } else if (i) {
        if (i > u->count || u->controls[i - 1u].kind != FX_UI_PAGE ||
            (u->controls[i - 1u].flags & FX_UI_ROOT))
            return FX_ARGUMENT;
        control = u->controls[i - 1u].id;
    }
    FxResult r = FX_OK;
    uint32_t retained = 0u;
    if (!u->pinned[i]) {
        r = fx_ui_page_reference(u->owner, 1);
        if (r != FX_OK) return r;
        retained = 1u;
        u->pinned[i] = 1u;
        if (i == FX_NATIVE_UI_PAGES - 1u) u->picker_completed = 0;
    }
    uint64_t previous_focus = u->focus_tokens[i];
    r = fx_ui_focus_open(u->owner, control, &u->focus_tokens[i]);
    if (r == FX_OK && i == FX_NATIVE_UI_PAGES - 1u &&
        u->controls[u->editing].kind == FX_UI_DOCUMENT && u->reader)
        u->reader->opened = 1u;
    if (r != FX_OK && retained) {
        u->pinned[i] = 0u;
        (void)fx_ui_page_reference(u->owner, 0);
    }
    if (r == FX_OK && (u->layout_revisions[i] != u->revision || previous_focus != u->focus_tokens[i])) {
        /* A pinned ancestor may have retained an older descriptor while a
         * child/picker was current. Its owning UI-loop commit must run even
         * when the worker has finished and sends no further publications. */
        if (u->layout_revisions[i] != u->revision) u->structure_pending = 1u;
        atomic_store_explicit(&u->presented_revision, 0u, memory_order_release);
    }
    return r;
}

FxResult fx_native_ui_close(FxNativeUi *u, uint32_t page) {
    uint32_t i = fx_native_ui_slot(u, page);
    if (!u || !u->owner || i >= FX_NATIVE_UI_PAGES) return FX_ARGUMENT;
    if (!u->pinned[i]) return FX_STALE;
    FxResult r = fx_ui_page_reference(u->owner, 0);
    if (r == FX_OK) {
        u->pinned[i] = 0;
        if (u->navigation_source == page || u->recovery_page == page) {
            u->navigation_pending = 0u;
            fxi_native_ui_recovery_clear(u);
        }
        if (u->source && i == FX_NATIVE_UI_PAGES - 1u && u->editing < u->count) {
            u->return_focus = u->controls[u->editing].id;
            u->projection_pending = 1u;
        }
        if (i == FX_NATIVE_UI_PAGES - 1u) {
            u->picker_staged = 0u;
            u->picker_rows_pending = 0u;
            fx_native_ui_reader_close(u);
        }
        if (u->focus_tokens[i]) {
            (void)fx_ui_focus_close(u->owner, u->focus_tokens[i]);
            u->focus_tokens[i] = 0u;
        }
        /* Native Left/Back closes the picker without selecting an option.
         * Report cancellation exactly once; a successful CHANGE/ACCEPT or
         * explicit Cancel option already delivered its own event. */
        if (i == FX_NATIVE_UI_PAGES - 1u && !u->picker_completed && u->editing < u->count &&
            u->owner->phase == FX_OWNER_RUNNING) {
            FxNativePickerView view;
            r = fx_native_ui_picker_snapshot(u, &view);
            if (r == FX_OK) r = fx_ui_defer_cancel(u->owner, &view.control, view.revision, view.control.value);
            if (r == FX_STALE || r == FX_STATE) r = FX_OK; /* Retired/terminal owner has no recipient. */
        }
        if (u->source) {
            if (i == FX_NATIVE_UI_PAGES - 1u) u->editing = UINT32_MAX;
            if (u->source->closed) u->source->closed(u, i);
            fx_native_ui_refresh_owner(u->owner);
        }
    }
    return r;
}
