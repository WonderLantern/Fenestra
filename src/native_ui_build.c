#include "internal/native_ui_internal.h"
#include "internal/platform_ui_internal.h"

static int build_picker_entries(FxNativeUi *u, const FxNativeDialogStyle *dialog,
                                FxNativeEntry entries[FX_NATIVE_ROWS], uint32_t *count_out, uint32_t *title_out) {
    if (u->editing >= u->count) return 0;
    const FxUiControl *c = &u->controls[u->editing];
    if (fxi_native_ui_picker_stage(u, c, u->control_revisions[u->editing], u->revision) != FX_OK) return 0;
    int need_lock = (c->kind == FX_UI_CHOICE && c->id && u->owner);
    if (need_lock && !fxi_ui_try_lock(u->owner)) {
        u->picker_staged = 0u;
        return 0;
    }
    fxi_native_ui_picker_labels_locked(u, c, 0);
    if (need_lock) fxi_ui_unlock(u->owner);
    uint32_t title = u->text_base + u->editing;
    if (dialog) title += FX_UI_CONTROLS;
    *title_out = title;
    /* Stable option objects exist before publication; live changes only
     * update their copied text and original native participation. */
    uint32_t count = *count_out;
    for (uint32_t i = 0; i < (dialog ? 2u : FX_UI_MAX_OPTIONS); ++i) {
        entries[count++] = (FxNativeEntry){u->text_base + 2u * FX_UI_CONTROLS + i,
                                           u->row_base + FX_UI_CONTROLS + i,
                                           0,
                                           0,
                                           u->options[i],
                                           c->kind == FX_UI_DOCUMENT ? u->profile.stay : u->profile.back};
    }
    *count_out = count;
    return 1;
}

static void build_list_entries(FxNativeUi *u, uint32_t slot, FxNativeEntry entries[FX_NATIVE_ROWS],
                               uint32_t *count_out, uint32_t *title_out) {
    uint32_t title = u->text_base;
    if (slot)
        title = u->text_base + slot - 1u;
    else if (u->source)
        title = u->text_base;
    else if (u->root_control) {
        for (uint32_t i = 0; i < u->count; ++i)
            if (u->controls[i].id == u->root_control) title = u->text_base + i;
    } else {
        for (uint32_t i = 0; i < u->count; ++i)
            if (!(u->controls[i].flags & FX_UI_RETIRED) && !u->controls[i].parent) {
                title = u->text_base + i;
                break;
            }
    }
    *title_out = title;
    /* Nikon's own pages retain fixed row identities and toggle native
     * visibility. Reserve every control slot before publishing this page,
     * so later module controls never replace a live widget/list/page. */
    uint32_t count = *count_out;
    for (uint32_t i = 0; i < FX_UI_CONTROLS; ++i) {
        if (u->source && !i) continue; /* Copied parent is a title, never a row. */
        const FxUiControl *c = i < u->count ? &u->controls[i] : 0;
        uint64_t next = u->profile.stay;
        uint32_t submenu = !c || u->source ? 1u : 0u; /* Paged slots may later bind a different kind. */
        if (c && c->kind == FX_UI_PAGE) {
            next = u->source && u->source->destination ? u->source->destination(u, i) : u->page_base + i + 1u;
            submenu = 1u;
        }
        if (c && (c->kind == FX_UI_CHOICE || c->kind == FX_UI_SWITCH || c->kind == FX_UI_DIALOG ||
                  c->kind == FX_UI_EDIT || c->kind == FX_UI_DOCUMENT)) {
            next = fx_native_ui_picker_id(u);
            submenu = 1u;
        }
        entries[count++] = (FxNativeEntry){
            u->text_base + FX_NATIVE_UI_ROW_LABELS + i, u->row_base + i,
            submenu, 1u, /* A status may become nonempty while this row is open. */
            u->actions[i], next};
    }
    *count_out = count;
}

static void build_page_finalize(FxNativeUi *u, FxNativeMenu *menu, const FxNativeMenuProfile *profile,
                                const FxNativeEntry entries[FX_NATIVE_ROWS], uint32_t count,
                                int picker, uint32_t focused) {
    /* Selection can navigate only after its copied intent was accepted.
     * A notification callback's return value is not a navigation condition. */
    for (uint32_t row = 0u; row < count; ++row)
        if (entries[row].row != u->row_base + FX_NATIVE_UI_BACK_ROW)
            for (uint32_t e = 0u; e < FX_NATIVE_EVENTS; ++e) {
                uint32_t event = (uint32_t)menu->handlers[row][e].event & 65535u;
                if (event == profile->terminal) break;
                for (uint32_t k = 0u; k < 4u; ++k)
                    if (event == profile->select_events[k]) {
                        menu->handlers[row][e].condition = entries[row].action;
                        menu->handlers[row][e].callback = u->callbacks[4];
                    }
            }
    if (picker) {
        /* Initial data is published before original page-open/draw. Input is
         * still excluded by pinned until the native page actually opens. */
        fxi_native_ui_picker_publish(u);
        uint64_t active = atomic_load(&u->picker_active);
        menu->page.selected = u->controls[u->editing].kind == FX_UI_DOCUMENT
                                  ? 1u
                                  : (uint16_t)u->picker_views[active & 1u].control.value;
    } else if (focused) {
        for (uint32_t i = 0; i < count; ++i)
            if (entries[i].row == focused) {
                menu->page.selected = (uint16_t)i;
                break;
            }
    } else {
        /* A short list otherwise leaves its hidden parent row in the native
         * viewport. Start at the first actual visible descriptor identity. */
        uint32_t first = count - 1u;
        for (uint32_t i = 0u; i < u->count; ++i) {
            uint32_t identity = u->row_base + u->order[i];
            if (fx_native_ui_row_visible(u, menu->page.identity >> 16, identity)) {
                for (uint32_t row = 0u; row < count; ++row)
                    if (menu->rows[row].word[6] == identity) {
                        first = row;
                        break;
                    }
                break;
            }
        }
        menu->page.selected = 0u;
        menu->page.tail = first;
    }
}

/* One construction frame regardless of parent depth. Native task stacks must
 * not carry a full row/event staging array for every logical ancestor. */
static FxNativePage *build_page(FxNativeUi *u, uint32_t slot, const FxNativePage *parent) {
    if (slot == FX_NATIVE_UI_PAGES - 1u && u->editing < u->count && u->controls[u->editing].kind == FX_UI_EDIT)
        return fx_native_ui_editor_page(u, parent);
    if (slot == FX_NATIVE_UI_PAGES - 1u && u->editing < u->count &&
        u->controls[u->editing].kind == FX_UI_DOCUMENT && fx_native_ui_reader_begin(u) != FX_OK)
        return 0;
    FxNativeMenu *menu = u->pages[slot];
    /* Native choice pages return to the same control. Preserve its stable
     * row identity across a rebuild; a hidden preceding row can change its
     * index, so retaining only selected would focus a different control. */
    uint32_t focused = 0;
    if (menu && fx_native_page_row_index(&menu->page) < menu->descriptor.count)
        focused = menu->rows[fx_native_page_row_index(&menu->page)].word[6];
    int picker = slot == FX_NATIVE_UI_PAGES - 1u;
    const FxNativeDialogStyle *dialog = picker && u->editing < u->count &&
        (u->controls[u->editing].kind == FX_UI_DIALOG || u->controls[u->editing].kind == FX_UI_DOCUMENT)
            ? u->dialog : 0;
    FxNativeEntry entries[FX_NATIVE_ROWS];
    uint32_t count = 0, title = u->text_base;
    if (picker) {
        if (!build_picker_entries(u, dialog, entries, &count, &title)) return 0;
    } else {
        build_list_entries(u, slot, entries, &count, &title);
    }
    if (!dialog && u->request_refresh)
        entries[count++] = (FxNativeEntry){u->text_base + FX_NATIVE_UI_NOTICE_TEXT,
            u->row_base + FX_NATIVE_UI_NOTICE_ROW, 0u, 0u, u->actions[0], u->profile.stay};
    /* A native Back row also makes an empty/finished page navigable. */
    if (!dialog)
        entries[count++] = (FxNativeEntry){u->text_base + FX_NATIVE_UI_BACK_TEXT,
            u->row_base + FX_NATIVE_UI_BACK_ROW, 0, 0, u->callbacks[4], u->profile.back};
    if (!menu) {
        menu = fx_native_ui_allocate(u, (uint32_t)sizeof(*menu));
        if (!menu) return 0;
        u->pages[slot] = menu;
        fx_native_ui_keep(u, &u->page_accounted[slot], (uint32_t)sizeof(*menu));
    }
    memset(menu, 0, sizeof(*menu));
    FxNativeMenuProfile profile = u->profile;
    profile.page = parent;
    profile.back = profile.page->identity >> 16;
    /* These were prepared before resolving the logical parent. */
    for (uint32_t i = 0; i < count; ++i)
        if (entries[i].next == u->profile.back) entries[i].next = profile.back;
    if (fx_native_menu_build_style(menu, &profile, fx_native_ui_page_id(u, slot), title,
                                   entries, count, u->callbacks, dialog) != FX_OK)
        return 0;
    if (picker && u->controls[u->editing].kind == FX_UI_DOCUMENT &&
        fx_native_menu_reader_layout(menu, u->reader_profile->width, u->reader_profile->height) != FX_OK)
        return 0;
    build_page_finalize(u, menu, &profile, entries, count, picker, focused);
    if (fx_native_ui_order_page(u, &menu->page) != FX_OK) return 0;
    return &menu->page;
}

FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t page) {
    if (u && u->source && u->source->page) return u->source->page(u, page);
    return fx_native_ui_view_page(u, page);
}

static int resolve_page_chain(FxNativeUi *u, uint32_t slot, uint8_t chain[FX_NATIVE_UI_PAGES],
                              uint32_t *count_out, const FxNativePage **parent_out) {
    uint32_t count = 0u, seen = 0u;
    const FxNativePage *parent = u->profile.page;
    for (;;) {
        if (seen & (1u << slot)) return 0;
        seen |= 1u << slot;
        if (u->pages[slot] && (u->pinned[slot] || (u->source && !slot))) {
            parent = &u->pages[slot]->page;
            break;
        }
        int picker = slot == FX_NATIVE_UI_PAGES - 1u;
        if (picker) {
            if (u->editing >= u->count) return 0;
        } else if (slot) {
            if (slot > u->count || u->controls[slot - 1u].kind != FX_UI_PAGE ||
                (u->controls[slot - 1u].flags & FX_UI_ROOT))
                return 0;
        } else if (u->root_control) {
            for (uint32_t i = 0; i < u->count; ++i)
                if (u->controls[i].id == u->root_control && !(u->controls[i].flags & FX_UI_VISIBLE)) return 0;
        }
        chain[count++] = (uint8_t)slot;
        if (!slot) break;
        uint32_t id = picker ? u->controls[u->editing].parent : u->controls[slot - 1u].parent;
        slot = 0u;
        if (id) {
            uint32_t i = 0u;
            while (i < u->count && u->controls[i].id != id) ++i;
            if (i == u->count) return 0;
            /* ROOT remains the native root even after its identity retires. */
            if (!(u->controls[i].flags & FX_UI_ROOT)) slot = i + 1u;
        }
    }
    *count_out = count;
    *parent_out = parent;
    return 1;
}

FxNativePage *fx_native_ui_view_page(FxNativeUi *u, uint32_t page) {
    uint32_t slot = fx_native_ui_slot(u, page);
    if (!u || !u->owner || slot >= FX_NATIVE_UI_PAGES) return 0;
    FxOwnerUi *oui = fxi_owner_ui(u->owner);
    if (slot == FX_NATIVE_UI_PAGES - 1u && oui && atomic_load_explicit(&oui->ui_cancel_state, memory_order_acquire))
        return 0;
    if (slot == FX_NATIVE_UI_PAGES - 1u && fx_native_ui_editor_current(u)) return &u->editor->native.page;
    FxNativeMenu *cached = u->pages[slot];
    if (cached && u->pinned[slot]) return &cached->page;
    if (fxi_native_ui_snapshot(u) != FX_OK) return cached ? &cached->page : 0;
    cached = u->pages[slot];
    if (u->source && !slot && cached) {
        /* Nikon history retains this exact list object, even while closed.
         * Only copied rows/programs change; never reset its widget pointers. */
        return fx_native_ui_order_page(u, &cached->page) == FX_OK ? &cached->page : 0;
    }
    uint8_t chain[FX_NATIVE_UI_PAGES];
    uint32_t count = 0u;
    const FxNativePage *parent = 0;
    if (!resolve_page_chain(u, slot, chain, &count, &parent)) return 0;
    while (count) {
        parent = build_page(u, chain[--count], parent);
        if (!parent) return 0;
    }
    return (FxNativePage *)parent;
}

FxResult fx_native_ui_retirement_target(FxNativeUi *u, uint32_t page, uint32_t *destination) {
    if (u && u->source && u->source->retirement) return u->source->retirement(u, page, destination);
    uint32_t index = fx_native_ui_slot(u, page);
    if (!u || !u->owner || !destination || index >= FX_NATIVE_UI_PAGES) return FX_ARGUMENT;
    uint32_t id = (uint32_t)u->focus_tokens[index];
    if (!id) {
        if (index == FX_NATIVE_UI_PAGES - 1u) id = u->editing < u->count ? u->controls[u->editing].id : 0u;
        else if (index) id = index <= u->count ? u->controls[index - 1u].id : 0u;
        else id = u->root_control;
    }
    uint32_t slot;
    FxResult r = fx_ui_retired_parent_slot(u->owner, id, &slot);
    if (r == FX_OK) {
        if (slot == UINT32_MAX) *destination = u->profile.page->identity >> 16;
        else if (slot < FX_NATIVE_UI_PAGES - 1u) *destination = u->page_base + slot;
        else r = FX_INTEGRITY;
    }
    return r;
}

static void order_page_update_focus(FxNativeUi *u, FxNativePage *page, FxNativeMenu *m,
                                    uint32_t id, uint32_t count, uint32_t focused, uint32_t changed) {
    if (changed) {
        uint32_t selected = count - 1u, first = UINT32_MAX;
        for (uint32_t i = 0; i < count; ++i)
            if (fx_native_ui_row_visible(u, id, m->rows[i].word[6])) {
                if (first == UINT32_MAX) first = i;
                if (m->rows[i].word[6] == focused) {
                    first = i;
                    break;
                }
            }
        if (first != UINT32_MAX) selected = first;
        page->selected = 0u;
        page->tail = (page->tail & ~UINT64_C(0xffff)) | selected;
    }
    if (u->recovery_focus && u->recovery_page == id) {
        for (uint32_t i = 0u; i < count; ++i)
            if (m->rows[i].word[6] == u->row_base + FX_NATIVE_UI_NOTICE_ROW) {
                page->selected = 0u;
                page->tail = (page->tail & ~UINT64_C(0xffff)) | i;
                break;
            }
    } else if (u->recovery_restore) {
        if (u->source) fx_native_ui_window_restore(u, u->recovery_return);
        else
            for (uint32_t i = 0u; i < count; ++i)
                if (m->rows[i].word[6] == (uint32_t)u->recovery_return &&
                    fx_native_ui_row_visible(u, id, m->rows[i].word[6])) {
                    page->selected = 0u;
                    page->tail = (page->tail & ~UINT64_C(0xffff)) | i;
                    break;
                }
    }
}

FxResult fx_native_ui_order_page(FxNativeUi *u, FxNativePage *page) {
    if (!u || !page || !u->owner) return FX_ARGUMENT;
    uint32_t id = page->identity >> 16;
    uint32_t index = fx_native_ui_slot(u, id);
    if (index >= FX_NATIVE_UI_PAGES) return FX_ARGUMENT;
    if (index == FX_NATIVE_UI_PAGES - 1u) {
        u->layout_revisions[index] = u->revision;
        return FX_OK;
    }
    FxNativeMenu *m = u->pages[index];
    if (!m || page != &m->page || m->descriptor.rows != (uintptr_t)m->rows ||
        m->descriptor.events != (uintptr_t)m->events ||
        !m->descriptor.count || m->descriptor.count > FX_NATIVE_ROWS || u->count > FX_UI_CONTROLS)
        return FX_STATE;
    uint8_t desired[FX_NATIVE_ROWS];
    uint32_t count = 0u, seen = 0u;
    for (uint32_t i = 0; i < u->count; ++i) {
        uint32_t slot = u->order[i];
        if (slot >= u->count || (seen & (1u << slot))) return FX_INTEGRITY;
        seen |= 1u << slot;
        if (u->source && !slot) continue;
        if (u->source || !(u->controls[slot].flags & FX_UI_RETIRED)) desired[count++] = (uint8_t)slot;
    }
    for (uint32_t i = u->count; i < FX_UI_CONTROLS; ++i) desired[count++] = (uint8_t)i;
    if (u->request_refresh) desired[count++] = FX_NATIVE_UI_NOTICE_ROW;
    desired[count++] = FX_NATIVE_UI_BACK_ROW; /* Retained native Back identity. */
    uint32_t focus = fx_native_page_row_index(page), focused = focus < m->descriptor.count ? m->rows[focus].word[6] : 0u;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t row = u->row_base + desired[i], j = 0u;
        while (j < m->descriptor.count && m->rows[j].word[6] != row) ++j;
        if (j == m->descriptor.count) return FX_STATE; /* No partial mutation on invalid input. */
    }
    uint32_t changed = m->descriptor.count != count;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t row = u->row_base + desired[i], j = i;
        while (j < m->descriptor.count && m->rows[j].word[6] != row) ++j;
        if (j != i) {
            FxNativeRow saved = m->rows[i];
            m->rows[i] = m->rows[j];
            m->rows[j] = saved;
            uintptr_t events = m->events[i];
            m->events[i] = m->events[j];
            m->events[j] = events;
            FxNativeRowProgram *program = m->programs[i];
            m->programs[i] = m->programs[j];
            m->programs[j] = program;
            changed = 1u;
        }
    }
    m->descriptor.count = (uint16_t)count;
    u->layout_revisions[index] = u->revision;
    order_page_update_focus(u, page, m, id, count, focused, changed);
    return FX_OK;
}
