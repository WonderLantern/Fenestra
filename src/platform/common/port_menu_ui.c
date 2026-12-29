#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_startup_ui.h"
#include "fenestra_native_namespace.h"
#include "fenestra_native_ui_callbacks.h"
extern __attribute__((weak)) FxLoadTiming *fx_port_core_load_timing(FxPortState *s);

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
extern uint32_t fx_card_port_nvm_status(int clearing);

static int has_card_tools(void) {
#if defined(FX_UNIVERSAL_CORE)
    const FxPortServicesV4 *svc = fx_core_services();
    return svc && (svc->safe_format || svc->nvm || svc->install);
#else
    return 1;
#endif
}
#endif

int fx_port_text_ensure(FxPortState *s, uint32_t required) {
    const FxPortBoardProfile *b = fx_port_board();
    if (!s || !b || !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) return 0;
    uint32_t locked = 0u;
    for (uint32_t tries = 0u; tries < 500u; ++tries) {
        uint32_t expected = 0u;
        if (atomic_compare_exchange_strong_explicit(&s->text_lock, &expected, 1u,
                memory_order_acquire, memory_order_relaxed)) {
            locked = 1u;
            break;
        }
        if (b->task_delay) (void)FX_PORT_FN(b->task_delay, int32_t (*)(uint32_t))(1u);
    }
    if (!locked) return 0;
    if (!atomic_load_explicit(&s->menu_attached, memory_order_acquire)) {
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        return 0;
    }
    FxNativeTextBank *old = atomic_load_explicit(&s->text_bank, memory_order_acquire), *bank = 0;
    FxResult grow = fx_native_text_bank_grow((FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release},
                                             old, required, &bank);
    if (grow != FX_OK) {
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        return 0;
    }
    if (bank == old) {
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        return 1;
    }
    __asm__ volatile("dmb ish" ::: "memory");
    *(volatile uintptr_t *)b->font_map_root = (uintptr_t)bank->fonts;
    *(volatile uintptr_t *)b->text_attr_root = (uintptr_t)bank->attributes;
    __asm__ volatile("dmb ish" ::: "memory");
    atomic_store_explicit(&s->text_bank, bank, memory_order_seq_cst);
    atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
    fx_retained_account(fx_shared_text_account(fx_port_core_accounts(s)), &bank->accounted, bank->bytes);
    return 1;
}

static uint32_t resolve_row_value(FxPortState *s, const FxNativePage *page, uint32_t row, int *enabled) {
    const FxPortBoardProfile *b = fx_port_board();
    FxStartupService *startup = fx_port_core_startup(s);
    if (row >= 0x7b00u && row <= 0x7b14u)
        return fx_native_apps_value(atomic_load_explicit(&s->apps, memory_order_acquire), page, row, enabled);
    if (row == FX_ABOUT_ROW_FENESTRA) return fx_port_about_text_base() + 8u;
    if (row == FX_ABOUT_ROW_FENESTRA_AUTHOR) {
        *enabled = fx_about_easter_egg_active(fx_about_get_fenestra_easter_egg());
        return fx_port_about_text_base() + 9u;
    }
    if (row == FX_ABOUT_ROW_PORT) return fx_port_about_text_base() + 10u;
    if (row == FX_ABOUT_ROW_PORT_AUTHOR) {
        *enabled = fx_about_easter_egg_active(b ? b->about.easter_egg : 0);
        return fx_port_about_text_base() + 11u;
    }
    if (row == FX_ABOUT_READER_PREV) {
        *enabled = fx_about_reader_enabled(atomic_load_explicit(&s->about, memory_order_acquire), 0u);
        return 0u;
    }
    if (row == FX_ABOUT_READER_NEXT) {
        *enabled = fx_about_reader_enabled(atomic_load_explicit(&s->about, memory_order_acquire), 1u);
        return 0u;
    }
    if (row == 0x7ff5u) {
        *enabled = fx_startup_enable_interactive(fx_startup_service_shutting_down(startup), atomic_load(&startup->phase));
        return FX_PORT_TEXT_BASE + 10u;
    }
    if (row == 0x7ff7u) {
        *enabled = fx_port_menu_ptp_active();
        return FX_PORT_TEXT_BASE + (atomic_load(&fx_port_core_ptp(s)->enabled) ? 14u : 15u);
    }
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    if (has_card_tools()) {
        if (row == 0x7ff8u) {
            *enabled = 1;
            return FX_PORT_TEXT_BASE + (!atomic_load(&s->safe_format_off) ? 14u : 15u);
        }
        if (row == 0x7ffau) {
            const FxPortServicesV4 *svc = fx_core_services();
            uint32_t nst = (svc && svc->nvm)
                ? fx_card_port_nvm_status((int)atomic_load_explicit(&s->clear_nvm_requested, memory_order_acquire))
                : FX_NVM_STATUS_NORMAL;
            *enabled = 0;
            return FX_PORT_TEXT_BASE + (nst == FX_NVM_STATUS_VIRTUAL ? 6u : nst == FX_NVM_STATUS_CLEARING ? 8u :
                                        nst == FX_NVM_STATUS_CLEARED ? 9u : nst == FX_NVM_STATUS_VOLATILE ? 3u : 13u);
        }
        if (row == 0x7ffbu) {
            *enabled = !fx_startup_service_shutting_down(startup) && fx_port_nvm_guard_active() &&
                       !atomic_load_explicit(&s->clear_nvm_requested, memory_order_acquire);
            return 0u;
        }
    }
#endif
    if (row == 0x7ff9u) {
        *enabled = !fx_startup_service_shutting_down(startup) &&
                   atomic_load(&startup->phase) == FX_STARTUP_IO_ERROR &&
                   atomic_load(&startup->error) == (uint32_t)FX_INTEGRITY;
    }
    return 0u;
}

uint32_t fx_port_page_opened(void *context) {
    FxNativePage *page = context;
    FxPortState *s = fx_port_state();
    if (!s || !page) return 1u;
    FxStartupService *startup = fx_port_core_startup(s);
    if (page == &fx_port_core_menu(s)->page && atomic_load(&startup->phase) == FX_STARTUP_IO_ERROR)
        atomic_store(&startup->inspect_requested, 1u);
    (void)fx_native_ui_page_open(page);
    FxNativeUi *u = fx_native_ui_find_page(page->identity >> 16);
    if (u && !fx_native_ui_page_matches(u, page)) return 1u;
    const FxPortHal *hal = fx_port_hal();
    const FxNativeDescriptor *d = (const FxNativeDescriptor *)page->descriptor;
    const FxNativeRow *rows = (const FxNativeRow *)d->rows;
    for (uint32_t i = 0u; i < d->count; ++i) {
        uint32_t row = rows[i].word[6], value = 0u;
        int enabled = 1;
        if (u) {
            int visible = fx_native_ui_row_visible(u, page->identity >> 16, row);
            (void)fx_native_row_visibility(hal->ui.visibility, page, row, visible);
            (void)fx_native_row_arrow(hal->ui.visibility, page, row, visible && fx_native_ui_row_submenu(u, row));
            uint32_t value_id = fx_native_ui_value(u, row, &enabled);
            (void)fx_native_row_value_visibility(hal->ui.visibility, page, row, visible && value_id);
            value = value_id;
        } else {
            value = resolve_row_value(s, page, row, &enabled);
            if (row == FX_ABOUT_ROW_FENESTRA_AUTHOR || row == FX_ABOUT_ROW_PORT_AUTHOR)
                (void)fx_native_row_arrow(hal->ui.visibility, page, row, enabled);
        }
        (void)fx_native_text_prepare(hal->ui.text, page, row, rows[i].word[0], value, enabled, u);
    }
    if (u) (void)fx_native_row_reflow(hal->ui.layout, page);
    atomic_fetch_or_explicit(&s->pending_triggers, FX_TRIGGER_MENU_OPEN, memory_order_release);
    return 1u;
}

void fx_port_refresh_core(FxPortState *s) {
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!s || !hal || !b || !b->gui_lock_fn || !b->gui_unlock_fn ||
        !atomic_load_explicit(&s->menu_attached, memory_order_acquire))
        return;
    FxNativeMenu *core_menu = fx_port_core_menu(s);
    void *mutex = (void *)b->gui_mutex;
    FX_PORT_FN(b->gui_lock_fn, void (*)(void *))(mutex);
    int repaint = hal->ui.current_page() == &core_menu->page;
    if (repaint) {
        (void)fx_port_page_opened(&core_menu->page);
        void *content = (void *)core_menu->page.content;
        const FxNativeDescriptor *d = (const FxNativeDescriptor *)core_menu->page.descriptor;
        const FxNativeRow *rows = (const FxNativeRow *)d->rows;
        for (uint32_t i = 0u; i < d->count; ++i) {
            void *row = FX_PORT_FN(b->gui_find_row, void *(*)(uint32_t, void *))(rows[i].word[6], content);
            if (!row) continue;
            FX_PORT_FN(b->gui_mark_dirty, void (*)(void *, uint32_t))(row, 1u);
            uint32_t rid = rows[i].word[6];
            if (rid == 0x7ff5u || rid == 0x7ff7u || rid == 0x7ff8u || rid == 0x7ffau) {
                void *value = FX_PORT_FN(b->gui_row_child, void *(*)(void *, uint32_t))(row, b->gui_value_child_id);
                if (value) FX_PORT_FN(b->gui_mark_dirty, void (*)(void *, uint32_t))(value, 1u);
            }
        }
        void *canvases[2] = {(void *)core_menu->page.surface, (void *)core_menu->page.content};
        for (uint32_t i = 0u; i < 2u; ++i)
            if (canvases[i]) {
                FX_PORT_FN(hal->ui.menu_draw.dirty, void (*)(void *, uint32_t))(canvases[i], 1u);
                (void)FX_PORT_FN(hal->ui.menu_draw.dispatch, uint32_t (*)(void *, void *, void *))(canvases[i], 0, 0);
            }
        FX_PORT_FN(b->gui_compositor_submit, void (*)(void *, uint32_t, uint32_t))(
            (void *)b->gui_compositor_ctx, 3u, 7u);
    }
    FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
}

static uint32_t enable_toggle(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (!s) return 1u;
    FxStartupService *startup = fx_port_core_startup(s);
    if (fx_startup_service_shutting_down(startup)) return 1u;
    if (!fx_startup_enable_interactive(0, atomic_load(&startup->phase))) return 1u;
    uint32_t cmd = (atomic_load(&startup->desired) & FX_STARTUP_AUTO) ? FX_START_AUTO_OFF : FX_START_AUTO_ON;
    (void)fx_startup_service_request(startup, cmd);
    fx_port_refresh_core(s);
    return 1u;
}

static uint32_t reset_settings(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (!s) return 0u;
    FxStartupService *startup = fx_port_core_startup(s);
    if (atomic_load(&startup->phase) != FX_STARTUP_IO_ERROR ||
        atomic_load(&startup->error) != (uint32_t)FX_INTEGRITY)
        return 1u;
    (void)fx_startup_service_request(startup, FX_START_RESET);
    fx_port_refresh_core(s);
    return 1u;
}

static uint32_t usb_toggle(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (!s || !fx_port_menu_ptp_active()) return 1u;
    FxPtp *ptp = fx_port_core_ptp(s);
    int next = !atomic_load(&ptp->enabled);
    fx_port_ptp_set_enabled(s, next);
    fx_port_refresh_core(s);
    return 1u;
}

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
static uint32_t safe_format_toggle(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (!s) return 1u;
    uint32_t next = atomic_load_explicit(&s->safe_format_off, memory_order_acquire) ? 0u : 1u;
    atomic_store_explicit(&s->safe_format_off, next, memory_order_release);
    fx_port_refresh_core(s);
    return 1u;
}

static uint32_t clear_nvm_action(void *p) {
    (void)p;
    FxPortState *s = fx_port_state();
    if (s && !fx_startup_service_shutting_down(fx_port_core_startup(s)) && fx_port_nvm_guard_active()) {
        atomic_store_explicit(&s->clear_nvm_requested, 1u, memory_order_release);
        fx_port_refresh_core(s);
    }
    return 1u;
}
#endif

static int prepare_nav_table(FxPortState *s, const FxPortHal *hal, const FxPortBoardProfile *b) {
    if (!hal->menu.nav_compact_prefix) return 1;
    const FxNativeEvent *orig_nav = (const FxNativeEvent *)b->menu_nav_table;
    uint32_t pfx = hal->menu.nav_compact_prefix;
    if (!orig_nav || pfx >= 18u) return 0;
    memcpy(s->navigation, orig_nav, pfx * sizeof(*orig_nav));
    s->navigation[pfx] = orig_nav[hal->menu.nav_compact_terminal_index];
    return (s->navigation[pfx].event & 65535u) == hal->menu.nav_terminal;
}

static int build_core_and_setup(FxPortState *s, const FxPortHal *hal, const FxPortBoardProfile *b,
                                FxNativePage *p, const FxNativeDescriptor *d, const FxNativeRow *rows) {
    if (b->setup_stock_row_count > FX_PORT_MAX_SETUP_ROWS ||
        b->setup_template_row_index >= b->setup_stock_row_count)
        return 0;
    if (!prepare_nav_table(s, hal, b)) return 0;
    s->setup = *d;
    FxNativeMenuProfile profile = fx_port_make_menu_profile(
        s, p, &rows[b->setup_template_row_index], b->setup_page_id);
    uintptr_t close_cb = hal->menu.page_close_cb ? hal->menu.page_close_cb : (uintptr_t)fx_port_noop;
    uintptr_t callbacks[5] = {(uintptr_t)fx_port_page_opened, (uintptr_t)fx_native_ui_page_close,
                              close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    int card_tools = has_card_tools();
#endif
    uint32_t tb = b->stock_text_count;
    FxNativeEntry core[10];
    uint32_t core_count = 0u;
    core[core_count++] = (FxNativeEntry){tb + 12u, 0x7ff5u, 0u, 1u, (uintptr_t)enable_toggle, profile.stay};
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    if (card_tools)
        core[core_count++] = (FxNativeEntry){tb + 2u, 0x7ffau, 0u, 1u, (uintptr_t)fx_port_noop, profile.stay};
#endif
    core[core_count++] = (FxNativeEntry){tb + 11u, 0x7ff4u, 1u, 0u, (uintptr_t)fx_port_manage_modules, FX_NATIVE_MANAGER_PAGE_BASE};
    core[core_count++] = (FxNativeEntry){tb + 20u, 0x7ff7u, 0u, 1u, (uintptr_t)usb_toggle, profile.stay};
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    if (card_tools) {
        core[core_count++] = (FxNativeEntry){tb + 23u, 0x7ff8u, 0u, 1u, (uintptr_t)safe_format_toggle, profile.stay};
        core[core_count++] = (FxNativeEntry){tb + 7u, 0x7ffbu, 0u, 0u, (uintptr_t)clear_nvm_action, profile.stay};
    }
#endif
    core[core_count++] = (FxNativeEntry){tb + 16u, 0x7ff9u, 0u, 0u, (uintptr_t)reset_settings, profile.stay};
    core[core_count++] = (FxNativeEntry){fx_port_about_text_base(), 0x7ffcu, 1u, 0u, (uintptr_t)fx_port_about_open_action, FX_NATIVE_ABOUT_PAGE};
    core[core_count++] = (FxNativeEntry){tb + 4u, 0x7ff3u, 0u, 0u, (uintptr_t)fx_port_noop, profile.back};
    FxNativeEntry wonder[2] = {
        {tb + 5u, 0x7fc0u, 0u, 0u, (uintptr_t)fx_port_noop, profile.stay},
        {tb + 4u, 0x7ff3u, 0u, 0u, (uintptr_t)fx_port_noop, profile.back}
    };
    if (fx_native_menu_build(fx_port_core_menu(s), &profile, FX_PORT_FENESTRA_ID, tb,
                             core, core_count, callbacks) != FX_OK ||
        fx_native_menu_build(fx_port_core_wonder(s), &profile, FX_PORT_WONDER_ID, tb + 1u,
                             wonder, 2u, callbacks) != FX_OK)
        return 0;
    memcpy(s->rows + 2u, rows, b->setup_stock_row_count * sizeof(*rows));
    memcpy(s->events + 2u, (const void *)d->events, b->setup_stock_row_count * sizeof(uintptr_t));
    uintptr_t link_act = hal->menu.entry_link_action ? hal->menu.entry_link_action : (uintptr_t)fx_port_noop;
    for (uint32_t r = 0u; r < 2u; ++r) {
        s->rows[r] = rows[b->setup_template_row_index];
        s->rows[r].word[0] = tb + r;
        s->rows[r].word[2] = 65535u;
        s->rows[r].word[6] = r ? hal->menu.setup_row_id_wonder : hal->menu.setup_row_id_fenestra;
        if (fx_native_menu_link(s->entry_events[r], profile.navigation, profile.terminal,
                                profile.select_events, link_act,
                                r ? FX_PORT_WONDER_ID : FX_PORT_FENESTRA_ID) != FX_OK)
            return 0;
        s->events[r] = (uintptr_t)s->entry_events[r];
    }
    s->setup.rows = (uintptr_t)s->rows;
    s->setup.events = (uintptr_t)s->events;
    s->setup.count = (uint16_t)(b->setup_stock_row_count + 2u);
    return 1;
}

static void rollback_menu_attach(FxPortState *s, int created_unanchored) {
    /* R77-79: zero unpublished core/wonder menus so fx_native_menu_build does not
     * return FX_BUSY on subsequent retry after a transient alloc or CAS failure. */
    memset(fx_port_core_menu(s), 0, sizeof(FxNativeMenu));
    memset(fx_port_core_wonder(s), 0, sizeof(FxNativeMenu));
    memset(&s->setup, 0, sizeof(s->setup));
    atomic_store_explicit(&s->menu_claiming, 0u, memory_order_release);
    fx_port_release_unanchored_state(s, created_unanchored);
}

void fx_port_try_install_menu(void) {
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b) return;
    FxPortState *s = fx_port_state();
    if (s && atomic_load_explicit(&s->menu_attached, memory_order_acquire)) return;
    FxNativePage *p = fx_port_stock_page(2u, b->setup_page_id);
    if (!p || p->descriptor != b->setup_descriptor) return;
    const FxNativeDescriptor *d = (const FxNativeDescriptor *)p->descriptor;
    if (d->count != b->setup_stock_row_count || b->setup_stock_row_count > FX_PORT_MAX_SETUP_ROWS ||
        d->header != b->setup_header || d->rows != b->setup_rows || d->events != b->setup_events)
        return;
    const FxNativeRow *rows = (const FxNativeRow *)d->rows;
    if (rows[0].word[0] != b->setup_first_text_id ||
        rows[b->setup_template_row_index].word[0] != b->setup_template_text_id)
        return;
    const uint8_t *font = *(const uint8_t *volatile *)b->font_map_root;
    const uintptr_t *attributes = *(const uintptr_t *volatile *)b->text_attr_root;
    if (!font || !attributes) return;
    for (uint32_t i = 0u; i < b->stock_language_count; ++i)
        if (!attributes[i]) return;
    if (b->locale_index_addr && *(const volatile uint32_t *)b->locale_index_addr >= b->stock_language_count)
        return;
    int created = (s == 0);
    if (!s) s = fx_port_ensure_early_state();
    if (!s) return;
    uint32_t claim = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->menu_claiming, &claim, 1u, memory_order_acq_rel, memory_order_acquire)) { fx_port_release_unanchored_state(s, created); return; }
    if (!build_core_and_setup(s, hal, b, p, d, rows)) { rollback_menu_attach(s, created); return; }
    uint32_t tlock = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->text_lock, &tlock, 1u, memory_order_acquire, memory_order_relaxed)) { rollback_menu_attach(s, created); return; }
    uint32_t initial_extra = fx_port_text_count();
    if (initial_extra < FX_PORT_TEXT_INITIAL_ROOM) initial_extra = FX_PORT_TEXT_INITIAL_ROOM;
    if (b->stock_text_count <= FX_NATIVE_TEXT_LIMIT && initial_extra > FX_NATIVE_TEXT_LIMIT - b->stock_text_count)
        initial_extra = FX_NATIVE_TEXT_LIMIT - b->stock_text_count;
    FxNativeTextBank *bank = 0; uint64_t t_tb = fx_load_ticks_now();
    FxResult tbr = fx_native_text_bank_create((FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}, font, attributes,
        b->stock_text_count, b->stock_language_count, b->stock_text_count + initial_extra,
        font[b->setup_template_text_id], ((const uint8_t *)attributes[1])[b->setup_first_text_id], &bank);
    FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    if (lt) lt->text_bank_ticks += fx_load_ticks_now() - t_tb;
    if (tbr != FX_OK) { atomic_store_explicit(&s->text_lock, 0u, memory_order_release); rollback_menu_attach(s, created); return; }
    uintptr_t prev_font_root = *(volatile uintptr_t *)b->font_map_root;
    uintptr_t prev_attr_root = *(volatile uintptr_t *)b->text_attr_root;
    __asm__ volatile("dmb ish" ::: "memory");
    *(volatile uintptr_t *)b->font_map_root = (uintptr_t)bank->fonts;
    *(volatile uintptr_t *)b->text_attr_root = (uintptr_t)bank->attributes;
    __asm__ volatile("dmb ish" ::: "memory");
    atomic_store_explicit(&s->text_bank, bank, memory_order_release);
    uintptr_t expected_desc = b->setup_descriptor;
    if (!atomic_compare_exchange_strong_explicit((_Atomic uintptr_t *)&p->descriptor, &expected_desc,
            (uintptr_t)s, memory_order_release, memory_order_acquire)) {
        atomic_store_explicit(&s->text_bank, 0, memory_order_release);
        *(volatile uintptr_t *)b->font_map_root = prev_font_root;
        *(volatile uintptr_t *)b->text_attr_root = prev_attr_root;
        __asm__ volatile("dmb ish" ::: "memory");
        fx_native_text_bank_destroy((FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}, bank);
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        rollback_menu_attach(s, created); return;
    }
    atomic_store_explicit(&s->menu_attached, 1u, memory_order_release);
    __asm__ volatile("dmb ish" ::: "memory");
    atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
    FxSharedAccounts *acc = fx_port_core_accounts(s);
    if (atomic_load_explicit(&acc->ready, memory_order_acquire))
        fx_retained_account(fx_shared_text_account(acc), &bank->accounted, bank->bytes);
    fx_port_ensure_loader_started(s);
}

FxNativePage *fx_port_menu_page(uint32_t group, uint32_t id) {
    id &= 65535u;
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    if (group == 2u && id >= FX_PORT_FENESTRA_ID && id < FX_NATIVE_EXTENSION_PAGE_LIMIT && !s)
        return 0;
    if (group == 2u && s) {
        if (id >= FX_NATIVE_MANAGER_PAGE_BASE && id < FX_NATIVE_MANAGER_PAGE_BASE + FX_NATIVE_UI_PAGES) {
            FxNativeUi *u = fx_port_module_ui(UINT32_MAX, 0);
            return u ? fx_native_ui_page(u, id) : 0;
        }
        if (id >= FX_PORT_UI_PAGE_BASE && id < FX_NATIVE_EXTENSION_PAGE_LIMIT) {
            FxNativeUi *u = fx_ui_dispatch_find_page(fx_port_core_ui_dispatch(s), id);
            return u ? fx_native_ui_page(u, id) : 0;
        }
        if (id == FX_PORT_FENESTRA_ID) return &fx_port_core_menu(s)->page;
        if (id == FX_NATIVE_ABOUT_PAGE) {
            FxAboutState *ab = fx_port_about_ensure(s);
            return ab ? &ab->menu.page : 0;
        }
        if (id == FX_NATIVE_ABOUT_READER_PAGE) {
            FxAboutState *ab = atomic_load_explicit(&s->about, memory_order_acquire);
            return ab && atomic_load_explicit(&ab->initialized, memory_order_acquire) ? &ab->reader.page : 0;
        }
        if (fx_native_apps_is_page(id)) return fx_port_apps_page(s, id);
        if (id >= FX_PORT_FENESTRA_ID && id < FX_NATIVE_EXTENSION_PAGE_LIMIT) return 0;
    }
    return fx_port_stock_page(group, id);
}

static void core_enable_label(FxPortState *s, const uint16_t **text, uint32_t *bytes) {
    FxStartupService *startup = fx_port_core_startup(s);
    uint32_t cmd = atomic_load(&startup->command);
    uint32_t act = atomic_load(&s->activation), mphase = atomic_load(&s->phase);
    FxEnableState st = fx_startup_enable_state(
        fx_startup_service_shutting_down(startup), atomic_load(&startup->phase),
        atomic_load(&startup->desired), atomic_load(&startup->abnormal_flag),
        cmd == FX_START_AUTO_ON || cmd == FX_START_AUTO_OFF || cmd == FX_START_RESET,
        atomic_load(&startup->config_error), act && mphase < 2u, act && mphase == 2u, act && mphase >= 3u);
    static const uint16_t s_off[] = u"Off", s_non[] = u"Next On", s_on[] = u"On";
    static const uint16_t s_noff[] = u"Next Off", s_load[] = u"Loading", s_stop[] = u"Stopping";
    static const uint16_t s_chk[] = u"Checking card", s_sav[] = u"Saving", s_safe[] = u"Safe mode";
    static const uint16_t s_cerr[] = u"Card error", s_serr[] = u"Save error", s_err[] = u"Error";
    static const struct { const uint16_t *p; uint32_t n; } tab[] = {
        [FX_ENABLE_OFF] = {s_off, sizeof(s_off) - 2u}, [FX_ENABLE_NEXT_ON] = {s_non, sizeof(s_non) - 2u},
        [FX_ENABLE_ON] = {s_on, sizeof(s_on) - 2u}, [FX_ENABLE_NEXT_OFF] = {s_noff, sizeof(s_noff) - 2u},
        [FX_ENABLE_LOADING] = {s_load, sizeof(s_load) - 2u}, [FX_ENABLE_STOPPING] = {s_stop, sizeof(s_stop) - 2u},
        [FX_ENABLE_CHECKING_CARD] = {s_chk, sizeof(s_chk) - 2u}, [FX_ENABLE_SAVING] = {s_sav, sizeof(s_sav) - 2u},
        [FX_ENABLE_SAFE_MODE] = {s_safe, sizeof(s_safe) - 2u}, [FX_ENABLE_CARD_ERROR] = {s_cerr, sizeof(s_cerr) - 2u},
        [FX_ENABLE_SAVE_ERROR] = {s_serr, sizeof(s_serr) - 2u}, [FX_ENABLE_ERROR] = {s_err, sizeof(s_err) - 2u},
    };
    uint32_t idx = ((uint32_t)st < (uint32_t)(sizeof(tab) / sizeof(tab[0])) && tab[st].p) ? (uint32_t)st : (uint32_t)FX_ENABLE_OFF;
    *text = tab[idx].p;
    *bytes = tab[idx].n;
}

static void core_menu_label(FxPortState *s, uint32_t offset, const uint16_t **text, uint32_t *bytes) {
    if (offset == 10u) { core_enable_label(s, text, bytes); return; }
    static const uint16_t t0[] = u"Fenestra", t1[] = u"WonderLantern", t2[] = u"Settings",
        t3[] = u"Volatile", t4[] = u"Back", t5[] = u"No loaded modules", t6[] = u"Virtual",
        t7[] = u"Clear virtual NVM", t8[] = u"Clearing", t9[] = u"Cleared", t11[] = u"Modules",
        t12[] = u"Enable", t13[] = u"Normal", t14[] = u"On", t15[] = u"Off",
        t16[] = u"Reset settings", t20[] = u"USB Debug", t21[] = u"Previous", t22[] = u"Next",
        t23[] = u"Safe format", t24[] = u"UI resources unavailable", t25[] = u"Retry", tdef[] = u"Module";
    static const struct { const uint16_t *p; uint32_t n; } tab[26] = {
        [0] = {t0, sizeof(t0) - 2u}, [1] = {t1, sizeof(t1) - 2u}, [2] = {t2, sizeof(t2) - 2u},
        [3] = {t3, sizeof(t3) - 2u}, [4] = {t4, sizeof(t4) - 2u}, [5] = {t5, sizeof(t5) - 2u},
        [6] = {t6, sizeof(t6) - 2u}, [7] = {t7, sizeof(t7) - 2u}, [8] = {t8, sizeof(t8) - 2u},
        [9] = {t9, sizeof(t9) - 2u}, [11] = {t11, sizeof(t11) - 2u}, [12] = {t12, sizeof(t12) - 2u},
        [13] = {t13, sizeof(t13) - 2u}, [14] = {t14, sizeof(t14) - 2u}, [15] = {t15, sizeof(t15) - 2u},
        [16] = {t16, sizeof(t16) - 2u}, [20] = {t20, sizeof(t20) - 2u}, [21] = {t21, sizeof(t21) - 2u},
        [22] = {t22, sizeof(t22) - 2u}, [23] = {t23, sizeof(t23) - 2u}, [24] = {t24, sizeof(t24) - 2u},
        [25] = {t25, sizeof(t25) - 2u},
    };
    if (offset < 26u && tab[offset].p) { *text = tab[offset].p; *bytes = tab[offset].n; return; }
    *text = tdef; *bytes = sizeof(tdef) - 2u;
}

void fx_port_menu_text(int32_t language, int32_t id, const uint16_t **text, uint32_t *bytes) {
    static const uint16_t empty[] = u"";
    const FxPortBoardProfile *b = fx_port_board();
    if (!b) { *text = empty; *bytes = 0u; return; }
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    uint32_t ui_base = fx_port_ui_text_base(), about_base = fx_port_about_text_base(), mod_base = fx_port_module_text_base();
    if (s && id >= (int32_t)mod_base && fx_port_module_text(s, (uint32_t)id, text, bytes)) return;
    if (s && id >= (int32_t)about_base && id < (int32_t)(about_base + FX_ABOUT_TEXT_COUNT)) {
        if (fx_about_menu_text(atomic_load_explicit(&s->about, memory_order_acquire), (uint32_t)id - about_base, text, bytes))
            return;
    }
    if (s && id >= (int32_t)ui_base && id < (int32_t)(ui_base + FX_NATIVE_UI_TEXTS)) {
        if (fx_native_ui_text(fx_port_module_ui(UINT32_MAX, 0), (uint32_t)id, text, bytes)) return;
        *text = empty; *bytes = 0u; return;
    }
    if (s && id >= (int32_t)b->stock_text_count && id < (int32_t)(b->stock_text_count + 26u)) {
        core_menu_label(s, (uint32_t)id - b->stock_text_count, text, bytes);
        return;
    }
    if ((uint32_t)language >= b->stock_language_count) language = 0;
    int32_t count = *(volatile int32_t *)b->text_count_addr;
    uint32_t index = (count > 0 && (uint32_t)id < (uint32_t)count) ? (uint32_t)id : 0u;
    const uint32_t *offsets = ((const uint32_t *const *)(uintptr_t)(*(volatile uintptr_t *)b->text_offsets_root))[language];
    const uint8_t *pool = ((const uint8_t *const *)(uintptr_t)(*(volatile uintptr_t *)b->text_pool_root))[language];
    if (!offsets || !pool) { *text = empty; *bytes = 0u; return; }
    *text = (const uint16_t *)(const void *)(pool + (int32_t)offsets[index]);
    *bytes = offsets[index + 1u] - offsets[index];
}

uint64_t fx_port_menu_navigate(uint32_t page) {
    const FxPortBoardProfile *b = fx_port_board();
    if (b && page >= FX_PORT_FENESTRA_ID && page < FX_NATIVE_EXTENSION_PAGE_LIMIT)
        return FX_PORT_FN(b->menu_navigate_group, uint64_t (*)(uint32_t, uint32_t))(2u, page);
    return fx_port_hal()->comm.navigate_original(page);
}
