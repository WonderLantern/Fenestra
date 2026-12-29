#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_namespace.h"
#include "fenestra_platform_native.h"

FxResult fx_port_apps_flush_native(void) {
    if (!fx_port_menu_ui_ready()) return FX_EMPTY;
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b || !b->gui_lock_fn || !b->gui_unlock_fn) return FX_EMPTY;
    void *mutex = (void *)b->gui_mutex;
    FX_PORT_FN(b->gui_lock_fn, void (*)(void *))(mutex);
    FxNativePage *page = (FxNativePage *)hal->ui.current_page();
    uint32_t destination = 0u;
    FxResult result = fx_native_apps_prepare_navigation(fx_native_apps_domain(), page, &destination);
    FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
    if (destination) { (void)fx_port_menu_navigate(destination); return FX_OK; }
    return result;
}

static int flush_apply_structure(const FxPortHal *hal, FxNativeUi *ui, FxNativePage *page,
                                 const FxNativeDescriptor *d, const FxNativeRow *rows) {
    int ok = 1;
    for (uint32_t i = 0u; i < d->count; ++i) {
        uint32_t row = rows[i].word[6];
        int enabled = 1;
        int visible = fx_native_ui_row_visible(ui, page->identity >> 16, row);
        uint32_t value = fx_native_ui_value(ui, row, &enabled);
        if (fx_native_ui_trace(ui, 3u, 0u, fx_native_row_visibility(hal->ui.visibility, page, row, visible)) != FX_OK ||
            fx_native_ui_trace(ui, 4u, 0u, fx_native_row_arrow(hal->ui.visibility, page, row,
                visible && fx_native_ui_row_submenu(ui, row))) != FX_OK ||
            fx_native_ui_trace(ui, 5u, 0u, fx_native_row_value_visibility(hal->ui.visibility, page, row,
                visible && value)) != FX_OK)
            ok = 0;
    }
    if (ok && fx_native_ui_trace(ui, 6u, 0u, fx_native_ui_order_page(ui, page)) != FX_OK) ok = 0;
    if (ok && fx_native_ui_trace(ui, 7u, 0u, fx_native_row_reflow(hal->ui.layout, page)) != FX_OK) ok = 0;
    return ok;
}

static int flush_repaint_rows(const FxPortHal *hal, const FxPortBoardProfile *b,
                              FxNativeUi *ui, FxNativePage *page,
                              const FxNativeDescriptor *d, const FxNativeRow *rows,
                              uint32_t changed, uint32_t *painted) {
    uint32_t repaint_rows = fx_native_ui_repaint_rows(ui, page, changed);
    int ok = 1;
    for (uint32_t i = 0u; i < d->count && ok; ++i) {
        uint32_t row_id = rows[i].word[6];
        int enabled = 1;
        if (!(changed & FX_NATIVE_UI_STRUCTURE) && repaint_rows != UINT32_MAX &&
            (i >= 32u || !(repaint_rows & (1u << i))))
            continue;
        uint32_t value_id = fx_native_ui_value(ui, row_id, &enabled);
        if (fx_native_ui_trace(ui, 8u, row_id,
                fx_native_text_prepare(hal->ui.text, page, row_id, rows[i].word[0], value_id, enabled, ui)) != FX_OK) {
            ok = 0;
            continue;
        }
        void *row = FX_PORT_FN(b->gui_find_row, void *(*)(uint32_t, void *))(row_id, fx_native_page_rows(page));
        if (row) {
            FX_PORT_FN(b->gui_mark_dirty, void (*)(void *, uint32_t))(row, 1u);
            void *value = FX_PORT_FN(b->gui_row_child, void *(*)(void *, uint32_t))(row, b->gui_value_child_id);
            if (value) FX_PORT_FN(b->gui_mark_dirty, void (*)(void *, uint32_t))(value, 1u);
            *painted = 1u;
        }
    }
    return ok;
}

FxResult fx_port_ui_flush_owner(FxPlatformOwner *owner) {
    if (!fx_port_menu_ui_ready()) return FX_EMPTY;
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b || !b->gui_lock_fn || !b->gui_unlock_fn) return FX_EMPTY;
    void *mutex = (void *)b->gui_mutex;
    FX_PORT_FN(b->gui_lock_fn, void (*)(void *))(mutex);
    FxNativePage *page = (FxNativePage *)hal->ui.current_page();
    FxNativeUi *ui = page ? fx_native_ui_find_page(page->identity >> 16) : 0;
    if (ui && ui->owner == owner) {
        uint32_t destination = 0u;
        FxResult redirect = fx_native_ui_retirement_target(ui, page->identity >> 16, &destination);
        if (redirect == FX_EMPTY) redirect = fx_native_ui_prepare_navigation(ui, page, &destination);
        if (redirect != FX_EMPTY) {
            FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
            if (redirect != FX_OK) return redirect;
            (void)fx_port_menu_navigate(destination);
            fx_native_ui_refresh_owner(owner);
            return FX_OK;
        }
    }
    uint32_t changed = 0u;
    FxResult refreshed = ui && ui->owner == owner
        ? fx_native_ui_trace(ui, 1u, 0u, fx_native_ui_recover_values(ui, page->identity >> 16, &changed))
        : FX_EMPTY;
    int repaint = refreshed == FX_OK;
    uint32_t painted = 0u;
    if (repaint) {
        const FxNativeDescriptor *d = (const FxNativeDescriptor *)page->descriptor;
        const FxNativeRow *rows = (const FxNativeRow *)d->rows;
        if (changed & FX_NATIVE_UI_TITLE) {
            if (fx_native_ui_trace(ui, 2u, 0u, fx_native_title_prepare(hal->ui.title, page)) != FX_OK)
                repaint = 0;
            else
                painted = 1u;
        }
        if (repaint && (changed & FX_NATIVE_UI_STRUCTURE))
            repaint = flush_apply_structure(hal, ui, page, d, rows);
        if (repaint)
            repaint = flush_repaint_rows(hal, b, ui, page, d, rows, changed, &painted);
        if (repaint && painted) {
            FxNativeMenuDrawProfile draw = hal->ui.menu_draw;
            draw.restore = (changed & FX_NATIVE_UI_STRUCTURE)
                ? (uintptr_t)fx_native_menu_restore : (uintptr_t)fx_native_backdrop_restore;
            if (fx_native_ui_trace(ui, 9u, 0u, fx_native_menu_draw(&draw, page)) != FX_OK) repaint = 0;
        }
    }
    uint32_t revision = repaint ? ui->revision : 0u;
    if (repaint && painted)
        FX_PORT_FN(b->gui_compositor_submit, void (*)(void *, uint32_t, uint32_t))(
            (void *)b->gui_compositor_ctx, 3u, 7u);
    if (repaint) (void)fx_native_ui_trace(ui, 10u, 0u, fx_native_ui_presented(ui, revision));
    FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
    return repaint ? FX_OK : refreshed == FX_OK ? FX_BUSY : refreshed;
}

#ifndef FX_UNIVERSAL_CORE
FxResult fx_native_apps_flush_native(void) { return fx_port_apps_flush_native(); }
FxResult fx_native_ui_flush_owner(FxPlatformOwner *owner) { return fx_port_ui_flush_owner(owner); }
#endif

FxNativeUi *fx_port_module_ui(uint32_t index, int create) {
    (void)create;
    FxPortState *s = fx_port_state();
    if (!s) return 0;
    if (index == UINT32_MAX) {
        FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
        if (!m) return 0;
        int ready = atomic_load(&s->phase) == 2u;
        uint32_t mcnt = atomic_load_explicit(&s->modules, memory_order_acquire);
        fx_port_slot_read_enter(s);
        for (uint32_t i = 0u; i < mcnt; ++i) {
            FxResident *res = fx_port_slot_resident(s, i);
            if (res && fx_resident_phase(res) == FX_RESIDENT_LOADING) ready = 0;
            FxPortModuleWorker *w = fx_port_slot_worker(s, i);
            if (w && fx_port_worker_phase(w) == FX_PORT_WORKER_LOADING) ready = 0;
        }
        fx_port_slot_read_leave(s);
        if (ready) fx_module_manager_ready(&m->manager);
        return &m->ui;
    }
    return index < s->ui_count ? s->ui[index] : 0;
}

static FxResult ui_space_text(void *context, uint32_t required) {
    return fx_port_text_ensure(context, required) ? FX_OK : FX_BUDGET;
}

FxResult fx_port_ui_space_ready(FxPortState *s) {
    uint32_t mod_base = fx_port_module_text_base();
    return fx_native_ui_space_init(fx_port_core_ui_space(s), fx_port_core_ui_dispatch(s),
        (FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}, s, ui_space_text,
        FX_PORT_UI_PAGE_BASE, FX_NATIVE_EXTENSION_PAGE_LIMIT, mod_base,
        FX_PORT_MODULE_TEXT_STRIDE,
        mod_base + FX_NATIVE_UI_OWNERS * FX_PORT_MODULE_TEXT_STRIDE);
}

static void ui_pager_if_needed(FxPortState *s, FxNativeUi *u) {
    uint32_t count = 0u;
    int visible = 0;
    if (!u || u->source || fx_ui_presence(u->owner, &count, &visible) != FX_OK || count <= FX_UI_CONTROLS)
        return;
    if (fx_port_ui_space_ready(s) == FX_OK)
        (void)fx_native_ui_pager_enable(u, fx_port_core_ui_space(s));
}

static FxNativeUi *instance_ui(FxPortState *s, uint32_t index, const FxNativePage *parent) {
    FxPlatformOwner *owner = index < atomic_load_explicit(&s->modules, memory_order_acquire)
        ? fx_port_slot_owner(s, index) : 0;
    if (!owner || (owner->phase != FX_OWNER_RUNNING && owner->phase != FX_OWNER_FINISHED)) return 0;
    FxNativeUi *cached = (FxNativeUi *)atomic_load_explicit(&owner->native_ui, memory_order_acquire);
    if (cached) {
        uint32_t pinned = 0u;
        for (uint32_t i = 0u; i < FX_NATIVE_UI_PAGES; ++i) pinned |= cached->pinned[i];
        if (!pinned) { cached->profile.page = parent; cached->profile.back = parent->identity >> 16; }
        ui_pager_if_needed(s, cached);
        return cached;
    }
    if (!s->ui) {
        uint32_t count = s->capacity > FX_NATIVE_UI_OWNERS ? FX_NATIVE_UI_OWNERS : s->capacity;
        if (!count) return 0;
        s->ui = fx_port_allocate(count * (uint32_t)sizeof(*s->ui));
        if (!s->ui) return 0;
        memset(s->ui, 0, count * sizeof(*s->ui));
        s->ui_capacity = count;
        fx_retained_account(fx_shared_ui_account(fx_port_core_accounts(s)),
                            &s->ui_vector_accounted, count * (uint32_t)sizeof(*s->ui));
    }
    if (fx_port_ui_space_ready(s) != FX_OK) return 0;
    uint32_t slot = s->ui_count;
    uint32_t mod_base = fx_port_module_text_base();
    if (slot >= s->ui_capacity || !fx_port_text_ensure(s, mod_base + (slot + 1u) * FX_PORT_MODULE_TEXT_STRIDE))
        return 0;
    FxAllocationObserver observer = fx_platform_account_observer(owner, "ui.native");
    FxNativeUi *u = fx_port_allocate((uint32_t)sizeof(*u));
    if (!u) return 0;
    memset(u, 0, sizeof(*u));
    fx_allocation_observe(observer, (uint32_t)sizeof(*u), FX_ALLOC_REQUESTED);
    const FxPortHal *hal = fx_port_hal();
    FxNativeMenuProfile profile = fx_port_make_menu_profile(
        s, parent, fx_port_setup_template_row(s), parent->identity >> 16);
    uintptr_t close_cb = hal->menu.page_close_cb ? hal->menu.page_close_cb : (uintptr_t)fx_port_noop;
    uintptr_t callbacks[5] = {(uintptr_t)fx_port_page_opened, (uintptr_t)fx_native_ui_page_close,
                              close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
    uint32_t controls = 0u, primary_pages = FX_NATIVE_UI_PAGES;
    int visible = 0;
    if (fx_ui_presence(owner, &controls, &visible) == FX_OK && controls > FX_UI_CONTROLS) primary_pages = 2u;
    uint32_t physical = 0u;
    FxNativeUiSpace *space = fx_port_core_ui_space(s);
    if (fx_native_ui_space_take(space, primary_pages, &physical) != FX_OK) {
        fx_port_release(u);
        fx_allocation_observe(observer, (uint32_t)sizeof(*u), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    if (fx_native_ui_init(u, owner, &profile, fx_port_allocate, physical,
                          mod_base + slot * FX_PORT_MODULE_TEXT_STRIDE,
                          0x8000u + slot * 64u, fx_native_ui_actions_table(),
                          fx_native_ui_options_table(), callbacks) != FX_OK) {
        fx_native_ui_space_rollback(space, physical, primary_pages);
        fx_port_release(u);
        fx_allocation_observe(observer, (uint32_t)sizeof(*u), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    if (primary_pages == 2u) u->picker_page = physical + 1u;
    u->dialog = hal->ui.dialog;
    u->editor_profile = hal->ui.editor;
    u->reader_profile = hal->ui.reader;
    u->request_refresh = fx_native_ui_refresh_owner;
    if (fx_ui_dispatch_bind_page(fx_port_core_ui_dispatch(s), u) != FX_OK) {
        fx_native_ui_space_rollback(space, physical, primary_pages);
        fx_port_release(u);
        fx_allocation_observe(observer, (uint32_t)sizeof(*u), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    FxPortModuleWorker *iw = fx_port_slot_worker(s, index);
    FxResident *ir = fx_port_slot_resident(s, index);
    const char *ident = ir ? fx_resident_identity(ir) : (iw ? fx_port_worker_identity(iw) : 0);
    fx_native_ui_identity(u, ident);
    s->ui[slot] = u;
    s->ui_count = slot + 1u;
    atomic_store_explicit(&owner->native_ui, (uintptr_t)u, memory_order_release);
    fx_allocation_observe(observer, (uint32_t)sizeof(*u), FX_ALLOC_PUBLISHED);
    ui_pager_if_needed(s, u);
    return u;
}

static uint32_t apps_count(void *context) {
    FxPortState *s = context;
    uint32_t ph = atomic_load_explicit(&s->phase, memory_order_acquire);
    return (ph == 1u || ph == 2u) ? atomic_load_explicit(&s->modules, memory_order_acquire) : 0u;
}

static FxResult apps_entry(void *context, uint32_t index, const FxNativePage *parent,
                           int selected, FxNativeAppEntry *entry) {
    FxPortState *s = context;
    FxResult out = FX_EMPTY;
    fx_port_slot_read_enter(s);
    FxPlatformOwner *owner = index < atomic_load_explicit(&s->modules, memory_order_acquire)
        ? fx_port_slot_owner(s, index) : 0;
    if (owner && (owner->phase == FX_OWNER_RUNNING || owner->phase == FX_OWNER_FINISHED)) {
        uint32_t controls = 0u;
        int visible = 0;
        FxResult present = fx_ui_presence(owner, &controls, &visible);
        if (present != FX_OK) out = present;
        else if (controls && visible) {
            if (!parent) { memset(entry, 0, sizeof(*entry)); out = FX_OK; }
            else {
                FxNativeUi *u = instance_ui(s, index, parent);
                if (!u || (selected && !fx_native_ui_page(u, u->page_base))) out = FX_BUDGET;
                else if (!selected || fx_native_ui_root_visible(u)) {
                    *entry = (FxNativeAppEntry){
                        u->text_base + FX_NATIVE_UI_TEXTS, 0u, u->page_base,
                        !fx_startup_service_shutting_down(fx_port_core_startup(s)) &&
                            (owner->phase == FX_OWNER_RUNNING || owner->phase == FX_OWNER_FINISHED),
                        &u->app_links, u->observer
                    };
                    out = FX_OK;
                }
            }
        }
    }
    fx_port_slot_read_leave(s);
    return out;
}

static FxResult apps_action(void *context, uint32_t index) {
    FxPortState *s = context;
    fx_port_slot_read_enter(s);
    FxPortModuleWorker *w = index < atomic_load_explicit(&s->modules, memory_order_acquire)
        ? fx_port_slot_worker(s, index) : 0;
    FxResult r = w ? fx_port_worker_action(w, 1u) : FX_EMPTY;
    fx_port_slot_read_leave(s);
    return r;
}

FxNativePage *fx_port_apps_page(FxPortState *s, uint32_t page) {
    FxNativeApps *apps = atomic_load_explicit(&s->apps, memory_order_acquire);
    if (!apps) {
        apps = fx_port_core_apps_storage(s);
        const FxPortHal *hal = fx_port_hal();
        FxNativeMenuProfile profile = fx_port_make_menu_profile(
            s, fx_port_stock_page(2u, FX_PORT_SETUP_ID),
            fx_port_setup_template_row(s), FX_PORT_SETUP_ID);
        uintptr_t close_cb = hal->menu.page_close_cb ? hal->menu.page_close_cb : (uintptr_t)fx_port_noop;
        uintptr_t callbacks[5] = {(uintptr_t)fx_port_page_opened, (uintptr_t)fx_native_ui_page_close,
                                  close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
        if (fx_native_apps_init(apps, &profile, callbacks, s, fx_port_allocate, apps_count, apps_entry,
                apps_action, FX_PORT_TEXT_BASE + 1u, FX_PORT_TEXT_BASE + 21u, FX_PORT_TEXT_BASE + 22u,
                FX_PORT_TEXT_BASE + 5u, FX_PORT_TEXT_BASE + 4u, FX_PORT_TEXT_BASE + 24u,
                FX_PORT_TEXT_BASE + 25u) != FX_OK)
            return 0;
        apps->capture_task = fx_native_ui_capture_task;
        apps->embedded = 1u;
        apps->account = fx_shared_ui_account(fx_port_core_accounts(s));
        atomic_store_explicit(&s->apps, apps, memory_order_release);
        fx_native_apps_account_retained(apps);
    }
    return fx_native_apps_page(apps, page);
}

int fx_port_module_text(FxPortState *s, uint32_t id, const uint16_t **text, uint32_t *bytes) {
    if (fx_native_ui_pager_text(fx_port_core_ui_space(s), id, text, bytes)) return 1;
    uint32_t mod_base = fx_port_module_text_base();
    if (id < mod_base) return 0;
    uint32_t slot = (id - mod_base) / FX_PORT_MODULE_TEXT_STRIDE;
    uint32_t offset = (id - mod_base) % FX_PORT_MODULE_TEXT_STRIDE;
    FxNativeUi *u = fx_port_module_ui(slot, 0);
    static const uint16_t empty[] = u"";
    *text = empty;
    *bytes = 0u;
    if (!u) return 1;
    if (offset < FX_NATIVE_UI_TEXTS) { (void)fx_native_ui_text(u, id, text, bytes); return 1; }
    if (offset == FX_NATIVE_UI_TEXTS) {
        *text = u->contribution_title;
        uint32_t n = 0u;
        while (n < FX_UI_TEXT_V2 && (*text)[n]) ++n;
        *bytes = n * 2u;
    }
    return 1;
}

uint32_t fx_port_manage_modules(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (!s || fx_startup_service_shutting_down(fx_port_core_startup(s))) return 0u;
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (!m) {
        m = fx_port_allocate((uint32_t)sizeof(*m));
        if (!m) return 0u;
        FxNativeMenuProfile profile = fx_port_make_menu_profile(
            s, &fx_port_core_menu(s)->page, fx_port_setup_template_row(s), FX_PORT_FENESTRA_ID);
        uintptr_t callbacks[5] = {(uintptr_t)fx_port_page_opened, (uintptr_t)fx_native_ui_page_close,
                                  (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
        if (fx_native_modules_init(m, fx_platform_target(), &profile, fx_port_allocate,
                                   fx_port_ui_text_base(), 0x7d00u, callbacks,
                                   atomic_load(&s->activation) != 0u) != FX_OK) {
            fx_port_release(m);
            return 0u;
        }
        FxSharedAccounts *acc = fx_port_core_accounts(s);
        m->ui.retained_account = fx_shared_ui_account(acc);
        m->ui.editor_profile = fx_port_hal()->ui.editor;
        m->file_observer = fx_capacity_file_observer(fx_port_core_capacity(s));
        if (atomic_load_explicit(&acc->ready, memory_order_acquire))
            (void)fx_module_manager_account(&m->manager, fx_account_observer(&acc->indexes),
                                            fx_account_observer(&acc->inspect));
        atomic_store_explicit(&s->management, m, memory_order_release);
        fx_retained_account(fx_shared_ui_account(acc), &s->management_accounted, (uint32_t)sizeof(*m));
    }
    FxNativeUiDispatch *uid = fx_port_core_ui_dispatch(s);
    if (fx_ui_dispatch_register(uid, &m->manager.ui) != FX_OK ||
        fx_ui_dispatch_bind_page(uid, &m->ui) != FX_OK)
        return 0u;
    (void)fx_native_modules_open(m);
    return 1u;
}
