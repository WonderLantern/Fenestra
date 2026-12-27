#include "port_state.h"
#include "fenestra_memory.h"

/* Core Fenestra Author easter egg: NULL by default (row is non-enterable).
 * Standalone NOR-embedded XIP builds forbid .data/.bss, so store inside heap
 * FxPortState there while PIE Core / hosted builds also keep a pre-init slot. */
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
static _Atomic(const FxAboutEasterEgg *) g_fenestra_easter_egg;
#endif

const FxAboutEasterEgg *fx_about_get_fenestra_easter_egg(void) {
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    return atomic_load_explicit(&g_fenestra_easter_egg, memory_order_seq_cst);
#else
    FxPortState *s = fx_port_state();
    return s ? atomic_load_explicit(&s->fenestra_egg, memory_order_seq_cst) : 0;
#endif
}

static uint32_t about_open_fenestra(void *);
static uint32_t about_open_fenestra_author(void *);
static uint32_t about_open_port(void *);
static uint32_t about_open_port_author(void *);
static uint32_t about_open_license(void *);
static uint32_t about_open_credits(void *);
static uint32_t about_page_opened(void *);
static uint32_t about_page_closed(void *);
static uint32_t about_reader_opened(void *);
static uint32_t about_reader_closed(void *);
static uint32_t about_reader_prev(void *);
static uint32_t about_reader_next(void *);

static void sync_easter_egg_row(FxAboutState *ab, uint32_t row_id, const FxAboutEasterEgg *egg) {
    if (!ab || !atomic_load_explicit(&ab->initialized, memory_order_acquire)) return;
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b) return;
    int active = fx_about_easter_egg_active(egg);
    uint64_t target = active ? (uint64_t)FX_NATIVE_ABOUT_READER_PAGE : (uint64_t)b->menu_stay_selector;
    for (uint32_t i = 0u; i < ab->menu.descriptor.count && i < FX_NATIVE_ROWS; ++i) {
        if (ab->menu.rows[i].word[6] != row_id) continue;
        for (uint32_t j = 0u; j < FX_NATIVE_EVENTS; ++j) {
            uint32_t ev = (uint32_t)(ab->menu.handlers[i][j].event & 65535u);
            if (ev == hal->menu.nav_terminal) break;
            for (uint32_t k = 0u; k < 4u; ++k) {
                if (ev == hal->menu.nav_select_events[k]) {
                    __atomic_store_n(&ab->menu.handlers[i][j].next, target, __ATOMIC_SEQ_CST);
                    break;
                }
            }
        }
        break;
    }
}

static void sync_fenestra_egg(FxAboutState *ab) {
    if (!ab || !atomic_load_explicit(&ab->initialized, memory_order_acquire)) return;
    for (;;) {
        const FxAboutEasterEgg *cur = fx_about_get_fenestra_easter_egg();
        __atomic_store_n(&ab->fenestra_egg, cur, __ATOMIC_SEQ_CST);
        sync_easter_egg_row(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR, cur);
        if (fx_about_get_fenestra_easter_egg() == cur) break;
    }
}

void fx_about_set_fenestra_easter_egg(const FxAboutEasterEgg *egg) {
    FxPortState *s = fx_port_state();
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    atomic_store_explicit(&g_fenestra_easter_egg, egg, memory_order_seq_cst);
#else
    if (s) atomic_store_explicit(&s->fenestra_egg, egg, memory_order_seq_cst);
#endif
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_seq_cst) : 0;
    sync_fenestra_egg(ab);
}

static FxAboutState *about_register(FxPortState *s, FxAboutState *ab) {
    if (!s || !ab) return 0;
    FxTextRegion *slot = fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_ABOUT);
    return slot && fx_native_text_regions_add(fx_port_core_text_regions(s),
                                              slot, ab, sizeof(*ab)) == FX_OK ? ab : 0;
}

FxAboutState *fx_port_about_ensure(FxPortState *s) {
    if (!s) return 0;
    FxAboutState *ab = atomic_load_explicit(&s->about, memory_order_acquire);
    if (ab) return about_register(s, ab);
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b) return 0;
    ab = fx_port_allocate((uint32_t)sizeof(*ab));
    if (!ab) return 0;
    memset(ab, 0, sizeof(*ab));
    FxNativeMenuProfile profile = fx_port_make_menu_profile(
        s, &fx_port_core_menu(s)->page, fx_port_setup_template_row(s), FX_PORT_FENESTRA_ID);
    uintptr_t row_actions[FX_ABOUT_ROW_COUNT] = {
        (uintptr_t)about_open_fenestra,
        (uintptr_t)about_open_fenestra_author,
        (uintptr_t)about_open_port,
        (uintptr_t)about_open_port_author,
        (uintptr_t)about_open_license,
        (uintptr_t)about_open_credits,
        (uintptr_t)fx_port_noop
    };
    uintptr_t close_cb = hal->menu.page_close_cb ? hal->menu.page_close_cb : (uintptr_t)fx_port_noop;
    uintptr_t list_cb[5] = {(uintptr_t)about_page_opened, (uintptr_t)about_page_closed,
                            close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
    uintptr_t reader_cb[5] = {(uintptr_t)about_reader_opened, (uintptr_t)about_reader_closed,
                              close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
    if (fx_about_build_pages_v4(ab, &profile, hal->ui.dialog, hal->ui.reader, fx_port_about_text_base(),
                                FX_PORT_TEXT_BASE + 21u, FX_PORT_TEXT_BASE + 22u, FX_PORT_TEXT_BASE + 4u,
                                row_actions, (uintptr_t)about_reader_prev, (uintptr_t)about_reader_next,
                                list_cb, reader_cb, fx_about_get_fenestra_easter_egg(), b->about.easter_egg,
                                b->model, &b->about) != FX_OK) {
        fx_port_release(ab);
        return 0;
    }
    FxAboutState *zero = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->about, &zero, ab,
            memory_order_seq_cst, memory_order_acquire)) {
        fx_port_release(ab);
        ab = zero;
    }
    sync_fenestra_egg(ab);
    return about_register(s, ab);
}

static uint32_t about_select(uint32_t kind) {
    FxPortState *s = fx_port_state();
    const FxPortBoardProfile *b = fx_port_board();
    const FxPortServicesV4 *svc = fx_core_services();
    FxAboutState *ab = fx_port_about_ensure(s);
    if (!ab || !b) return 0u;
    FxPortAboutInfo pa = b->about;
    if (!pa.route_count && svc && svc->install) pa.route_count = svc->install->route_count;
    fx_about_select_doc_v4(ab, kind, b->model, b->version, b->record_identity, &pa);
    return 1u;
}

static uint32_t about_open_fenestra(void *p) { (void)p; return about_select(FX_ABOUT_DOC_FENESTRA); }
static uint32_t about_open_port(void *p) { (void)p; return about_select(FX_ABOUT_DOC_PORT); }
static uint32_t about_open_license(void *p) { (void)p; return about_select(FX_ABOUT_DOC_LICENSE); }
static uint32_t about_open_credits(void *p) { (void)p; return about_select(FX_ABOUT_DOC_CREDITS); }

static uint32_t about_open_fenestra_author(void *p) {
    (void)p;
    const FxAboutEasterEgg *egg = fx_about_get_fenestra_easter_egg();
    if (!fx_about_easter_egg_active(egg)) return 0u;
    FxAboutState *ab = fx_port_about_ensure(fx_port_state());
    return ab && fx_about_select_easter_egg(ab, egg) ? 1u : 0u;
}

static uint32_t about_open_port_author(void *p) {
    (void)p;
    const FxPortBoardProfile *b = fx_port_board();
    const FxAboutEasterEgg *egg = b ? b->about.easter_egg : 0;
    if (!fx_about_easter_egg_active(egg)) return 0u;
    FxAboutState *ab = fx_port_about_ensure(fx_port_state());
    return ab && fx_about_select_easter_egg(ab, egg) ? 1u : 0u;
}

static uint32_t about_page_opened(void *context) {
    FxPortState *s = fx_port_state();
    const FxPortBoardProfile *b = fx_port_board();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (ab && atomic_load_explicit(&ab->initialized, memory_order_acquire)) {
        sync_fenestra_egg(ab);
        const FxAboutEasterEgg *pegg = b ? b->about.easter_egg : 0;
        __atomic_store_n(&ab->port_egg, pegg, __ATOMIC_RELEASE);
        sync_easter_egg_row(ab, FX_ABOUT_ROW_PORT_AUTHOR, pegg);
    }
    (void)fx_port_page_opened(context);
    if (ab && atomic_load_explicit(&ab->initialized, memory_order_acquire))
        (void)fx_native_display_attach(&ab->display, &ab->menu.page, &ab->logo.scene);
    return 1u;
}

static uint32_t about_page_closed(void *context) {
    (void)context;
    FxPortState *s = fx_port_state();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (ab && atomic_load_explicit(&ab->initialized, memory_order_acquire))
        fx_native_display_detach(&ab->display);
    return 1u;
}

static uint32_t about_reader_opened(void *context) {
    FxPortState *s = fx_port_state();
    const FxPortBoardProfile *b = fx_port_board();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (ab && b && atomic_load_explicit(&ab->initialized, memory_order_acquire)) {
        (void)fx_native_backdrop_open(&ab->reader.page);
        const FxAboutEasterEgg *egg = (ab->doc_kind == FX_ABOUT_DOC_EASTER_EGG) ? ab->active_egg : 0;
        if (egg) {
            if (egg->on_open) egg->on_open(egg->ctx);
            if (egg->scene && fx_native_display_attach(&ab->egg_display, &ab->reader.page, egg->scene) == FX_OK)
                ab->egg_scene_attached = 1u;
        }
        if (b->gui_lock_fn && b->gui_unlock_fn) {
            void *mutex = (void *)b->gui_mutex;
            FX_PORT_FN(b->gui_lock_fn, void (*)(void *))(mutex);
            if (ab->pending) (void)fx_about_reader_refresh(ab, fx_port_hal()->ui.reader);
            FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
        }
    }
    return fx_port_page_opened(context);
}

static uint32_t about_reader_closed(void *context) {
    FxPortState *s = fx_port_state();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (ab && atomic_load_explicit(&ab->initialized, memory_order_acquire)) {
        if (ab->egg_scene_attached) {
            fx_native_display_detach(&ab->egg_display);
            ab->egg_scene_attached = 0u;
        }
        const FxAboutEasterEgg *egg = ab->active_egg;
        ab->active_egg = 0;
        if (egg && egg->on_close) egg->on_close(egg->ctx);
    }
    fx_native_backdrop_close((FxNativePage *)context);
    return 1u;
}

static uint32_t about_reader_step(uint32_t option) {
    FxPortState *s = fx_port_state();
    const FxPortBoardProfile *b = fx_port_board();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (!ab || !b || !b->gui_lock_fn || !b->gui_unlock_fn ||
        !atomic_load_explicit(&ab->initialized, memory_order_acquire))
        return 1u;
    const FxPortHal *hal = fx_port_hal();
    void *mutex = (void *)b->gui_mutex;
    FX_PORT_FN(b->gui_lock_fn, void (*)(void *))(mutex);
    if (hal->ui.current_page() == &ab->reader.page &&
        fx_about_reader_step(ab, option) &&
        fx_about_reader_refresh(ab, hal->ui.reader) == FX_OK) {
        (void)fx_native_title_prepare(hal->ui.title, &ab->reader.page);
        const FxNativeDescriptor *d = (const FxNativeDescriptor *)ab->reader.page.descriptor;
        const FxNativeRow *rows = (const FxNativeRow *)d->rows;
        int repaint = 1;
        for (uint32_t i = 0u; i < d->count; ++i) {
            uint32_t row_id = rows[i].word[6];
            int enabled = fx_about_reader_enabled(ab, row_id == FX_ABOUT_READER_NEXT ? 1u : 0u);
            if (fx_native_text_prepare(hal->ui.text, &ab->reader.page, row_id, rows[i].word[0],
                                       0u, enabled, 0) != FX_OK) {
                repaint = 0;
                break;
            }
            void *row = FX_PORT_FN(b->gui_find_row, void *(*)(uint32_t, void *))(
                row_id, fx_native_page_rows(&ab->reader.page));
            if (row) FX_PORT_FN(b->gui_mark_dirty, void (*)(void *, uint32_t))(row, 1u);
        }
        if (repaint) {
            FxNativeMenuDrawProfile draw = hal->ui.menu_draw;
            draw.restore = (uintptr_t)fx_native_backdrop_restore;
            if (fx_native_menu_draw(&draw, &ab->reader.page) == FX_OK)
                FX_PORT_FN(b->gui_compositor_submit, void (*)(void *, uint32_t, uint32_t))(
                    (void *)b->gui_compositor_ctx, 3u, 7u);
        }
    }
    FX_PORT_FN(b->gui_unlock_fn, void (*)(void *))(mutex);
    return 1u;
}

static uint32_t about_reader_prev(void *p) { (void)p; return about_reader_step(0u); }
static uint32_t about_reader_next(void *p) { (void)p; return about_reader_step(1u); }
uint32_t fx_port_about_open_action(void *p) { (void)p; return fx_port_about_ensure(fx_port_state()) ? 1u : 0u; }

void fx_port_font_enter(const void *request) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxNativeFontProfile *fp = svc ? svc->display_ui.font : 0;
    if (!fp) return;
    FxPortState *s = fx_port_state();
    int enabled = s && atomic_load_explicit(&s->menu_attached, memory_order_acquire);
    fx_native_font_enter(enabled ? fx_port_core_font(s) : 0, fp,
                         enabled ? fx_port_core_text_regions(s) : 0, request);
}

uint32_t fx_port_font_line_metrics(uintptr_t engine, uintptr_t layout, int32_t dimensions[2]) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxNativeFontProfile *fp = svc ? svc->display_ui.font : 0;
    if (!fp) return 0u;
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    return fx_native_font_line_metrics(s ? fx_port_core_font(s) : 0, fp,
                                       engine, layout, dimensions);
}

void fx_port_font_leave(void) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxNativeFontProfile *fp = svc ? svc->display_ui.font : 0;
    if (!fp) return;
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    fx_native_font_leave(s ? fx_port_core_font(s) : 0, fp);
}
