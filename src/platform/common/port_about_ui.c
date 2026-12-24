#include "port_state.h"
#include "fenestra_memory.h"

static uint32_t about_open_overview(void *);
static uint32_t about_open_version(void *);
static uint32_t about_open_license(void *);
static uint32_t about_open_credits(void *);
static uint32_t about_open_more(void *);
static uint32_t about_page_opened(void *);
static uint32_t about_page_closed(void *);
static uint32_t about_reader_opened(void *);
static uint32_t about_reader_closed(void *);
static uint32_t about_reader_prev(void *);
static uint32_t about_reader_next(void *);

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
    ab = fx_port_allocate((uint32_t)sizeof(*ab));
    if (!ab) return 0;
    memset(ab, 0, sizeof(*ab));
    const FxPortHal *hal = fx_port_hal();
    const FxNativeRow *rows = (const FxNativeRow *)s->setup.rows;
    FxNativeMenuProfile profile = fx_port_make_menu_profile(
        s, &fx_port_core_menu(s)->page, &rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX], FX_PORT_FENESTRA_ID);
    uintptr_t row_actions[6] = {
        (uintptr_t)about_open_overview, (uintptr_t)about_open_version,
        (uintptr_t)about_open_license, (uintptr_t)about_open_credits,
        (uintptr_t)about_open_more, (uintptr_t)fx_port_noop
    };
    uintptr_t close_cb = hal->menu.page_close_cb ? hal->menu.page_close_cb : (uintptr_t)fx_port_noop;
    uintptr_t list_cb[5] = {(uintptr_t)about_page_opened, (uintptr_t)about_page_closed,
                            close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
    uintptr_t reader_cb[5] = {(uintptr_t)about_reader_opened, (uintptr_t)about_reader_closed,
                              close_cb, (uintptr_t)fx_port_noop, (uintptr_t)fx_port_noop};
    if (fx_about_build_pages(ab, &profile, hal->ui.dialog, hal->ui.reader, fx_port_about_text_base(),
                             FX_PORT_TEXT_BASE + 21u, FX_PORT_TEXT_BASE + 22u, FX_PORT_TEXT_BASE + 4u,
                             row_actions, (uintptr_t)about_reader_prev, (uintptr_t)about_reader_next,
                             list_cb, reader_cb) != FX_OK) {
        fx_port_release(ab);
        return 0;
    }
    FxAboutState *zero = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->about, &zero, ab,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_release(ab);
        return about_register(s, zero);
    }
    return about_register(s, ab);
}

static uint32_t about_select(uint32_t kind) {
    FxAboutState *ab = fx_port_about_ensure(fx_port_state());
    if (!ab) return 0u;
    fx_about_select_doc(ab, kind, FX_TARGET_MODEL, FX_TARGET_VERSION, FX_TARGET_RECORD_IDENTITY);
    return 1u;
}

static uint32_t about_open_overview(void *p) { (void)p; return about_select(FX_ABOUT_DOC_OVERVIEW); }
static uint32_t about_open_version(void *p) { (void)p; return about_select(FX_ABOUT_DOC_VERSION); }
static uint32_t about_open_license(void *p) { (void)p; return about_select(FX_ABOUT_DOC_LICENSE); }
static uint32_t about_open_credits(void *p) { (void)p; return about_select(FX_ABOUT_DOC_CREDITS); }
static uint32_t about_open_more(void *p) { (void)p; return about_select(FX_ABOUT_DOC_MORE); }

static uint32_t about_page_opened(void *context) {
    (void)fx_port_page_opened(context);
    FxPortState *s = fx_port_state();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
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
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (ab && atomic_load_explicit(&ab->initialized, memory_order_acquire)) {
        (void)fx_native_backdrop_open(&ab->reader.page);
        void *mutex = (void *)(uintptr_t)FX_PORT_GUI_MUTEX;
        FX_PORT_FN(FX_PORT_GUI_LOCK_FN, void (*)(void *))(mutex);
        if (ab->pending) (void)fx_about_reader_refresh(ab, fx_port_hal()->ui.reader);
        FX_PORT_FN(FX_PORT_GUI_UNLOCK_FN, void (*)(void *))(mutex);
    }
    return fx_port_page_opened(context);
}

static uint32_t about_reader_closed(void *context) {
    fx_native_backdrop_close((FxNativePage *)context);
    return 1u;
}

static uint32_t about_reader_step(uint32_t option) {
    FxPortState *s = fx_port_state();
    FxAboutState *ab = s ? atomic_load_explicit(&s->about, memory_order_acquire) : 0;
    if (!ab || !atomic_load_explicit(&ab->initialized, memory_order_acquire)) return 1u;
    const FxPortHal *hal = fx_port_hal();
    void *mutex = (void *)(uintptr_t)FX_PORT_GUI_MUTEX;
    FX_PORT_FN(FX_PORT_GUI_LOCK_FN, void (*)(void *))(mutex);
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
            void *row = FX_PORT_FN(FX_PORT_GUI_FIND_ROW, void *(*)(uint32_t, void *))(
                row_id, fx_native_page_rows(&ab->reader.page));
            if (row) FX_PORT_FN(FX_PORT_GUI_MARK_DIRTY, void (*)(void *, uint32_t))(row, 1u);
        }
        if (repaint) {
            FxNativeMenuDrawProfile draw = hal->ui.menu_draw;
            draw.restore = (uintptr_t)fx_native_backdrop_restore;
            if (fx_native_menu_draw(&draw, &ab->reader.page) == FX_OK)
                FX_PORT_FN(FX_PORT_GUI_COMPOSITOR_SUBMIT, void (*)(void *, uint32_t, uint32_t))(
                    (void *)(uintptr_t)FX_PORT_GUI_COMPOSITOR_CTX, 3u, 7u);
        }
    }
    FX_PORT_FN(FX_PORT_GUI_UNLOCK_FN, void (*)(void *))(mutex);
    return 1u;
}

static uint32_t about_reader_prev(void *p) { (void)p; return about_reader_step(0u); }
static uint32_t about_reader_next(void *p) { (void)p; return about_reader_step(1u); }
uint32_t fx_port_about_open_action(void *p) { (void)p; return fx_port_about_ensure(fx_port_state()) ? 1u : 0u; }

const FxNativeFontProfile fx_port_font_profile = {
    FX_PORT_FONT_LOCK_FN, FX_PORT_FONT_UNLOCK_FN, FX_PORT_FONT_ENGINE_PTR,
    FX_PORT_FONT_SELECT_FN, FX_PORT_FONT_PREPARE_FN,
    FX_PORT_FONT_FALLBACK_DATA, FX_PORT_FONT_FALLBACK_BYTES,
    FX_PORT_FONT_MEASURE_FN, FX_PORT_FONT_SET_LAYOUT_FN
};

void fx_port_font_enter(const void *request) {
    FxPortState *s = fx_port_state();
    int enabled = s && atomic_load_explicit(&s->menu_attached, memory_order_acquire);
    fx_native_font_enter(enabled ? fx_port_core_font(s) : 0, &fx_port_font_profile,
                         enabled ? fx_port_core_text_regions(s) : 0, request);
}

uint32_t fx_port_font_line_metrics(uintptr_t engine, uintptr_t layout, int32_t dimensions[2]) {
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    return fx_native_font_line_metrics(s ? fx_port_core_font(s) : 0, &fx_port_font_profile,
                                       engine, layout, dimensions);
}

void fx_port_font_leave(void) {
    FxPortState *s = fx_port_state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire)) s = 0;
    fx_native_font_leave(s ? fx_port_core_font(s) : 0, &fx_port_font_profile);
}
