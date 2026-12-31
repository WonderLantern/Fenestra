#include "internal/native_display_internal.h"

FxResult fx_native_backdrop_open(FxNativePage *page) {
    if (!fx_native_page_modal(page)) return FX_EMPTY;
    FxNativeBackdrop *b = &((FxNativeMenu *)page)->backdrop;
    if (b->image) return b->surface == page->surface ? FX_OK : FX_STATE;
    if (!page->surface || !fx_native_display_profile.vgGetPixels ||
        !fx_native_display_profile.vgSetPixels)
        return FX_STATE;
    fxi_native_display_lock();
    FN(gui_bind_target, void (*)(void *))((void *)page->surface);
    uint32_t size = FN(gui_target_dimensions, uint32_t (*)(void *))((void *)page->surface);
    uint32_t width = size & 65535u, height = size >> 16;
    if (!width || !height || width > FX_SCENE_EXTENT || height > FX_SCENE_EXTENT) {
        fxi_native_display_unlock();
        return FX_BOUNDS;
    }
    FN(native_graphics_acquire, void (*)(void))();
    b->image = FN(vgCreateImage, uint32_t (*)(uint32_t, int32_t, int32_t, uint32_t))
        (193u, (int32_t)width, (int32_t)height, 1u);
    b->error = FN(vgGetError, uint32_t (*)(void))();
    if (b->image && !b->error) {
        FN(vgGetPixels, void (*)(uint32_t, int32_t, int32_t, int32_t, int32_t, int32_t, int32_t))
            (b->image, 0, 0, 0, 0, (int32_t)width, (int32_t)height);
        b->error = FN(vgGetError, uint32_t (*)(void))();
    }
    if (!b->image || b->error) {
        if (b->image) FN(vgDestroyImage, void (*)(uint32_t))(b->image);
        b->image = 0;
    } else {
        b->width = width;
        b->height = height;
        b->surface = page->surface;
    }
    FN(native_graphics_release, void (*)(void))();
    fxi_native_display_unlock();
    return b->image ? FX_OK : FX_IO;
}

FxResult fx_native_backdrop_restore(const FxNativePage *page) {
    if (!fx_native_page_modal(page)) return FX_EMPTY;
    FxNativeBackdrop *b = &((FxNativeMenu *)(uintptr_t)page)->backdrop;
    if (!b->image) return FX_EMPTY;
    if (b->surface != page->surface) return FX_STATE;
    /* Caller already owns GUI exclusion for the complete restore/draw/submit. */
    FN(gui_bind_target, void (*)(void *))((void *)page->surface);
    uint32_t size = FN(gui_target_dimensions, uint32_t (*)(void *))((void *)page->surface);
    if ((size & 65535u) != b->width || (size >> 16) != b->height) return FX_STATE;
    FN(native_graphics_acquire, void (*)(void))();
    uint32_t scissor = FN(vgGeti, uint32_t (*)(uint32_t))(0x1131u);
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, 0);
    FN(vgSetPixels, void (*)(int32_t, int32_t, uint32_t, int32_t, int32_t, int32_t, int32_t))
        (0, 0, b->image, 0, 0, (int32_t)b->width, (int32_t)b->height);
    b->error = FN(vgGetError, uint32_t (*)(void))();
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, (int32_t)scissor);
    FN(native_graphics_release, void (*)(void))();
    return b->error ? FX_IO : FX_OK;
}

void fx_native_backdrop_close(FxNativePage *page) {
    if (!fx_native_page_modal(page)) return;
    FxNativeBackdrop *b = &((FxNativeMenu *)page)->backdrop;
    if (!b->image) return;
    fxi_native_display_lock();
    FN(native_graphics_acquire, void (*)(void))();
    FN(vgDestroyImage, void (*)(uint32_t))(b->image);
    b->image = 0;
    b->surface = 0;
    FN(native_graphics_release, void (*)(void))();
    fxi_native_display_unlock();
}

void fxi_native_display_invalidate(void *object, uint32_t depth, uint32_t *budget) {
    if (!*budget || depth > 8u || !fxi_native_display_ram(object, 0xc0u)) return;
    --*budget;
    /* The profile's gui_mark_object_dirty is Nikon's CONTAINER child-dirty
     * operation (C1.10 403360d4 / C5.32 4032a030), not a base setter. Calling
     * it on a text/image leaf treats unrelated fields as a child list. Mark
     * this actual base object; recurse only through recognized native classes. */
    ((uint8_t *)object)[0x3cu] = 1u;
    uintptr_t callback = *(uintptr_t *)((uint8_t *)object + 0x48u);
    uint32_t offset, wrapped;
    if (callback == fx_native_display_profile.gui_draw_body ||
        (!callback && !*(uintptr_t *)((uint8_t *)object + 0xb0u))) {
        offset = 0xc8u;
        wrapped = 0u;
    } else if (callback == fx_native_display_profile.compound_draw ||
               callback == fx_native_display_profile.second_compound_draw) {
        offset = 0xd8u;
        wrapped = 1u;
    } else if (callback == fx_native_display_profile.row_draw) {
        /* Native row widgets contain cached image/text children, including
         * sidebar icons. Marking only the row cannot repaint those children. */
        offset = (uint32_t)fx_native_display_profile.row_children_offset;
        wrapped = 0u;
    } else
        return;
    if (!fxi_native_display_ram(object, offset + 32u)) return;
    void *list = (uint8_t *)object + offset;
    uint32_t count = FN(native_list_count, uint32_t (*)(void *))(list);
    if (count > 256u) return;
    void *cursor = FN(native_list_begin, void *(*)(void *))(list);
    for (uint32_t i = 0u; i < count && *budget; ++i) {
        void *child = FN(native_list_next, void *(*)(void *, void **))(list, &cursor);
        if (wrapped) {
            if (!fxi_native_display_ram(child, 8u)) return;
            child = *(void **)child;
        }
        fxi_native_display_invalidate(child, depth + 1u, budget);
    }
}

/* Native pages share menu surfaces. The category icons belong to an ancestor
 * page, outside the current Fenestra page's object lists. C1.10's own redraw
 * walks the parent at+8 from oldest to newest (403e8828..403e8888). */
FxResult fxi_native_display_restore_pages_ex(void *page, int clear_target) {
    void *pages[64];
    uint32_t count = 0u, budget = 1024u;
    while (page && count < 64u && fxi_native_display_ram(page, 96u)) {
        for (uint32_t i = 0u; i < count; ++i)
            if (pages[i] == page) return FX_INTEGRITY;
        pages[count++] = page;
        page = *(void **)((uint8_t *)page + 8u);
    }
    if (page) return FX_INTEGRITY; /* Reject cyclic, out-of-RAM, or >64-deep parent chain. */
    if (clear_target && count) {
        const FxNativePage *top = (const FxNativePage *)pages[0];
        FN(gui_bind_target, void (*)(void *))((void *)top->surface);
        uint32_t size = FN(gui_target_dimensions, uint32_t (*)(void *))((void *)top->surface);
        uint32_t width = size & 65535u, height = size >> 16;
        if (!width || !height || width > FX_SCENE_EXTENT || height > FX_SCENE_EXTENT) return FX_BOUNDS;
        /* Nikon rows do not paint their spacing or the area vacated by a keyboard.
         * Clear the native menu target, then restore stock chrome and widget trees.
         * The original graphics service owns target selection, clipping and paint. */
        const uint16_t rect[4] = {0u, 0u, (uint16_t)width, (uint16_t)height};
        const struct { uint32_t type, reserved; uint64_t color; } brush = {2u, 0u, 255u};
        FN(native_constant_paint_rectangle, void (*)(const uint16_t *, const uint32_t *, const void *, void *))
            (rect, &size, &brush, 0);
    }
    while (count) {
        page = pages[--count];
        for (uint32_t offset = 24u; offset <= 32u; offset += 8u) {
            void *surface = *(void **)((uint8_t *)page + offset);
            if (!fxi_native_display_ram(surface, 0x118u)) continue;
            fxi_native_display_invalidate(surface, 0u, &budget);
            if (!*(uintptr_t *)((uint8_t *)surface + 0x48u) && !*(uintptr_t *)((uint8_t *)surface + 0xb0u)) {
                /* The stock menu root owns children without a draw callback.
                 * The general object dispatcher deliberately skips that root. */
                if (fx_native_display_profile.gui_bind_target) FN(gui_bind_target, void (*)(void *))(surface);
                if (fx_native_display_profile.gui_draw_body)
                    (void)FN(gui_draw_body, uint32_t (*)(void *, void *))(surface, 0);
            } else if (fx_native_display_profile.native_object_dispatch) {
                (void)FN(native_object_dispatch, uint32_t (*)(void *, void *, void *))(surface, 0, 0);
            }
        }
    }
    return budget ? FX_OK : FX_BUDGET;
}

FxResult fx_native_menu_restore(const FxNativePage *page) {
    if (!page || !fxi_native_display_ram(page, sizeof(*page))) return FX_ARGUMENT;
    if (fx_native_page_modal(page)) return fx_native_backdrop_restore(page);
    if (!fxi_native_display_ram((void *)page->surface, 0x118u)) return FX_STATE;
    return fxi_native_display_restore_pages_ex((void *)(uintptr_t)page, 1);
}

void fxi_native_display_describe(FxNativeDisplay *d, void *object, uint32_t depth) {
    if (d->original_object_count >= FX_NATIVE_DISPLAY_MAX_OBJECTS || depth > 8u ||
        !fxi_native_display_ram(object, 0xc0u))
        return;
    for (uint32_t i = 0u; i < d->original_object_count; ++i)
        if (d->original_objects[i][0] == (uintptr_t)object) return;
    uint64_t *row = d->original_objects[d->original_object_count++];
    row[0] = (uintptr_t)object;
    row[1] = *(uint64_t *)object;
    row[2] = *(uintptr_t *)((uint8_t *)object + 0x48u);
    row[3] = *(uintptr_t *)((uint8_t *)object + 0xb0u);
    uint32_t offset, wrapped;
    if (row[2] == fx_native_display_profile.gui_draw_body) {
        offset = 0xc8u;
        wrapped = 0u;
    } else if (row[2] == fx_native_display_profile.compound_draw ||
               row[2] == fx_native_display_profile.second_compound_draw) {
        offset = 0xd8u;
        wrapped = 1u;
    } else if (row[2] == fx_native_display_profile.row_draw) {
        offset = (uint32_t)fx_native_display_profile.row_children_offset;
        wrapped = 0u;
    } else
        return;
    void *list = (uint8_t *)object + offset;
    uint32_t count = FN(native_list_count, uint32_t (*)(void *))(list);
    if (count > 256u) return;
    void *cursor = FN(native_list_begin, void *(*)(void *))(list);
    for (uint32_t i = 0u; i < count && d->original_object_count < FX_NATIVE_DISPLAY_MAX_OBJECTS; ++i) {
        void *child = FN(native_list_next, void *(*)(void *, void **))(list, &cursor);
        if (wrapped) {
            if (!fxi_native_display_ram(child, 8u)) return;
            child = *(void **)child;
        }
        fxi_native_display_describe(d, child, depth + 1u);
    }
}
