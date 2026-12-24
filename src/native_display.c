#include "internal/native_display_internal.h"
/* Shared Nikon native GUI/render service binding. No MMIO, physical address
 * arithmetic, emulator register layout or owned scanout buffer is used.
 * The base-object/list/paint ABI is derived from this firmware's own menu
 * callers (403bc830..403bc8c4, 40331468..40331574, 40400358..403e8).
 * This is an internal, version-pinned ABI; it is not a public Nikon SDK. */

void fxi_native_display_lock(void) { FN(native_mutex_acquire, void (*)(void *))((void *)GUI_LOCK); }
void fxi_native_display_unlock(void) { FN(native_mutex_release, void (*)(void *))((void *)GUI_LOCK); }
static void lock(void) { fxi_native_display_lock(); }
static void unlock(void) { fxi_native_display_unlock(); }

int fxi_native_display_ram(const void *p, uint32_t bytes) {
    uintptr_t a = (uintptr_t)p;
    return !(a & 7u) && a >= fx_native_display_profile.ram_begin &&
        bytes <= fx_native_display_profile.ram_end - fx_native_display_profile.ram_begin &&
        a <= fx_native_display_profile.ram_end - bytes;
}

FxNativeView fx_native_current_view(void) {
    if (!fx_native_display_profile.current_view_pointer) return (FxNativeView){0, UINT32_MAX, UINT32_MAX};
    void *view = *(void *volatile *)(uintptr_t)fx_native_display_profile.current_view_pointer;
    if (!fxi_native_display_ram(view, 0x110u)) return (FxNativeView){0, UINT32_MAX, UINT32_MAX};
    uint32_t id = FN(native_view_id, uint32_t (*)(void *))(view);
    uint32_t state = FN(native_view_state, uint32_t (*)(void *))(view);
    return (FxNativeView){(uintptr_t)view, id, state};
}

static FxSceneLayerRegistry *display_layer_registry(void) {
    FxHookRegistry *hooks = fx_native_hooks();
    return hooks ? &hooks->scene_layers : 0;
}

uint32_t fx_native_display_capabilities(void) {
    return FX_SCENE_CAP_PAGE | FX_SCENE_CAP_ALPHA | FX_SCENE_CAP_MULTI_LAYER |
        (fx_native_display_profile.draw_utf8_text?FX_SCENE_CAP_TEXT_UTF8:0u) |
        (fx_native_display_profile.vgCreateImage && fx_native_display_profile.vgDestroyImage &&
         fx_native_display_profile.vgImageSubData && fx_native_display_profile.vgDrawImage &&
         fx_native_display_profile.vgLoadMatrix && fx_native_display_profile.vgGetMatrix ? FX_SCENE_CAP_IMAGE : 0u) |
        (fx_native_display_profile.current_view_pointer && fx_native_display_profile.native_global_surface &&
         fx_native_display_profile.native_graphics_backing_rectangle &&
         fx_native_display_profile.native_global_target && fx_native_display_profile.gui_surface_initialize &&
         fx_native_display_profile.native_graphics_current_device && fx_native_display_profile.native_graphics_target_enabled &&
         fx_native_display_profile.native_graphics_target_enable ? FX_SCENE_CAP_GLOBAL : 0u);
}

uint32_t fx_native_display_global_ready(void) {
    FxNativeView view = fx_native_current_view();
    return view.address && view.id == fx_native_display_profile.shooting_view_id && view.state == 1u;
}

/* A native application transition transfers the target as well as visibility.
 * The old module object may still need unlinking, but clearing that target now
 * would erase pixels the new application has already drawn (notably headers). */
static uint32_t owns_global_target(const FxNativeDisplay *d) {
    FxNativeView view = fx_native_current_view();
    const uint32_t *target = (const uint32_t *)((const uint8_t *)d->surface + 0x108u);
    return view.address == d->application && view.id == fx_native_display_profile.shooting_view_id &&
        !memcmp(target, d->target, sizeof(d->target)) &&
        target[0] == FN(native_graphics_current_device, uint32_t (*)(void))() &&
        target[2] == FN(native_global_target, uint32_t (*)(uint32_t))
            ((uint32_t)fx_native_display_profile.global_surface_index);
}

uint32_t fxi_native_display_is_current_locked(const FxNativeDisplay *d) {
    if (!d || !atomic_load_explicit(&d->attached, memory_order_acquire)) return 0u;
    if (d->global_overlay) {
        FxNativeView view = fx_native_current_view();
        const uint32_t *target = (const uint32_t *)((const uint8_t *)d->surface + 0x108u);
        uint16_t viewport[4];
        return owns_global_target(d) && view.state == 1u &&
            (FN(native_graphics_backing_rectangle, uint32_t (*)(uint32_t, uint32_t, uint32_t, void *))
                (target[0], target[1], target[2], viewport) & 1u) && !memcmp(viewport, d->viewport, sizeof(viewport));
    }
    return FN(native_current_page, void *(*)(void))() == d->page &&
        *(void **)((uint8_t *)d->page + 32u) == d->surface;
}

uint32_t fx_native_display_is_current(const FxNativeDisplay *d) {
    lock();
    uint32_t current = fxi_native_display_is_current_locked(d);
    unlock();
    return current;
}

void fxi_native_display_bind(FxNativeDisplay *d) {
    FN(gui_bind_target, void (*)(void *))(d->object);
}

static uint32_t global_baseline_tag(const void *surface, const uint32_t target[3]) {
    uint32_t h = UINT32_C(2166136261);
    uintptr_t s = (uintptr_t)surface;
    for (uint32_t i = 0u; i < (uint32_t)sizeof(s); ++i) h = (h ^ (uint8_t)(s >> (i * 8u))) * UINT32_C(16777619);
    for (uint32_t k = 0u; k < 3u; ++k)
        for (uint32_t i = 0u; i < 4u; ++i) h = (h ^ (uint8_t)(target[k] >> (i * 8u))) * UINT32_C(16777619);
    return h | UINT32_C(0x80000000);
}

/* Nikon lazily constructs this reserved foreground root. Its original callers
 * pass a copied 0x80-byte descriptor, including the native graphics tuple.
 * Use that constructor only for a wholly uninitialized root. No camera setting
 * service or ROM write is involved. An initialized foreign object is retained. */
static FxResult initialize_global(void *surface) {
    const uint8_t *bytes = surface;
    for (uint32_t i = 0u; i < 0x118u; ++i)
        if (bytes[i]) return FX_OK;
    uint32_t device = FN(native_graphics_current_device, uint32_t (*)(void))();
    uint32_t target = FN(native_global_target, uint32_t (*)(uint32_t))
        ((uint32_t)fx_native_display_profile.global_surface_index);
    uint16_t viewport[4];
    if (!(FN(native_graphics_backing_rectangle, uint32_t (*)(uint32_t, uint32_t, uint32_t, void *))
        (device, 1u, target, viewport) & 1u) || viewport[0] >= viewport[2] || viewport[1] >= viewport[3] ||
        viewport[2] > FX_SCENE_EXTENT || viewport[3] > FX_SCENE_EXTENT)
        return FX_CAPABILITY;
    _Alignas(8) uint8_t descriptor[0x80] = {0};
    *(uint32_t *)(void *)descriptor = 0x7fdfu;
    uint16_t *bounds = (uint16_t *)(void *)(descriptor + 0x10u);
    bounds[2] = viewport[2];
    bounds[3] = viewport[3];
    descriptor[0x20u] = 1u;
    uint32_t *binding = (uint32_t *)(void *)(descriptor + 0x70u);
    binding[0] = device;
    binding[1] = 1u;
    binding[2] = target;
    FN(gui_surface_initialize, void (*)(void *, const void *))(surface, descriptor);
    return FX_OK;
}

static FxResult attach_resolve_surface(FxNativeDisplay *d, void *page, void **surface_out) {
    void *current = FN(native_current_page, void *(*)(void))();
    void *surface;
    d->global_overlay = page ? 0u : 1u;
    if (page)
        surface = *(void **)((uint8_t *)page + 32u);
    else {
        FxNativeView view = fx_native_current_view();
        if (view.id != fx_native_display_profile.shooting_view_id || view.state != 1u) return FX_STATE;
        d->application = view.address;
        /* The profile names the initialized native foreground root. Its
         * backing allocation can be square: obtain the visible source rect
         * from Nikon's graphics service instead of treating it as LCD size. */
        surface = FN(native_global_surface, void *(*)(void *, uint32_t))
            (0, (uint32_t)fx_native_display_profile.global_surface_index);
    }
    if ((page && current != page) || !fxi_native_display_ram(surface, 0x118u)) return FX_STATE;
    if (d->global_overlay) {
        FxResult initialized = initialize_global(surface);
        if (initialized != FX_OK) return initialized;
        if (*(uintptr_t *)((uint8_t *)surface + 0xb0u) != fx_native_display_profile.gui_extended_draw_body ||
            *(uint32_t *)((uint8_t *)surface + 0x10cu) != 1u ||
            *(uint32_t *)((uint8_t *)surface + 0x108u) != FN(native_graphics_current_device, uint32_t (*)(void))() ||
            *(uint32_t *)((uint8_t *)surface + 0x110u) != FN(native_global_target, uint32_t (*)(uint32_t))
                ((uint32_t)fx_native_display_profile.global_surface_index))
            return FX_CAPABILITY;
    }
    *surface_out = surface;
    return FX_OK;
}

static FxResult attach_prepare_object(FxNativeDisplay *d, void *page, void *surface,
                                      const FxDemoScene *scene, uint32_t obj_id) {
    d->page = page;
    d->surface = surface;
    d->scene = scene;
    void *ancestors[8], *ancestor = page;
    uint32_t ancestor_count = 0u;
    while (ancestor_count < 8u && fxi_native_display_ram(ancestor, 96u)) {
        ancestors[ancestor_count++] = ancestor;
        ancestor = *(void **)((uint8_t *)ancestor + 8u);
    }
    while (ancestor_count) {
        ancestor = ancestors[--ancestor_count];
        fxi_native_display_describe(d, *(void **)((uint8_t *)ancestor + 24u), 0u);
        fxi_native_display_describe(d, *(void **)((uint8_t *)ancestor + 32u), 0u);
    }
    fxi_native_display_describe(d, surface, 0u);
    memset(d->object, 0, sizeof(d->object));
    *(uint32_t *)(void *)d->object = obj_id; /* Separate from every native menu row. */
    *(uintptr_t *)(void *)(d->object + 0x40u) = (uintptr_t)surface;
    FN(gui_base_initialize, void (*)(void *))(d->object);
    *(uintptr_t *)(void *)(d->object + 0x48u) = (uintptr_t)fxi_native_display_draw;
    d->object[0x28u] = d->object[0x3cu] = 1u;
    fxi_native_display_bind(d);
    uint32_t size = FN(gui_target_dimensions, uint32_t (*)(void *))(d->surface);
    d->width = size & 65535u;
    d->height = size >> 16;
    if (!d->width || !d->height || d->width > FX_SCENE_EXTENT || d->height > FX_SCENE_EXTENT) {
        d->error = 1u;
        return FX_CAPABILITY;
    }
    d->viewport[0] = d->viewport[1] = 0u;
    d->viewport[2] = (uint16_t)d->width;
    d->viewport[3] = (uint16_t)d->height;
    if (d->global_overlay) {
        const uint32_t *target = (const uint32_t *)((const uint8_t *)surface + 0x108u);
        memcpy(d->target, target, sizeof(d->target));
        /* Native composition rectangle within the backing allocation.
         * The paired getter at4034d770 describes logical output coordinates;
         * native callers obtain both (40338e70..40338e94). */
        uint32_t valid = FN(native_graphics_backing_rectangle, uint32_t (*)(uint32_t, uint32_t, uint32_t, void *))
            (target[0], target[1], target[2], d->viewport);
        if (!(valid & 1u) || d->viewport[0] >= d->viewport[2] || d->viewport[1] >= d->viewport[3] ||
            d->viewport[2] > d->width || d->viewport[3] > d->height) {
            d->error = 3u;
            return FX_CAPABILITY;
        }
    }
    uint16_t *rect = (uint16_t *)(void *)(d->object + 0x10u);
    rect[0] = rect[1] = 0u;
    rect[2] = (uint16_t)d->width;
    rect[3] = (uint16_t)d->height;
    return FX_OK;
}

FxResult fx_native_display_attach(FxNativeDisplay *d, void *page, const FxDemoScene *scene) {
    if (!d || atomic_load_explicit(&d->attached, memory_order_acquire) ||
        (page && !fxi_native_display_ram(page, 96u)) || !scene)
        return FX_STATE;
    if (!page && !(fx_native_display_capabilities() & FX_SCENE_CAP_GLOBAL)) return FX_CAPABILITY;
    lock();
    if(atomic_load_explicit(&d->attached,memory_order_relaxed)){unlock();return FX_STATE;}
    d->error=0u;
    void *surface = 0;
    FxResult sr = attach_resolve_surface(d, page, &surface);
    if (sr != FX_OK) {
        unlock();
        return sr;
    }
    uint32_t obj_id = d->object_id ? d->object_id : 0x7fe0u;
    if (d->gate && FN(native_menu_find_row_by_id, void *(*)(uint32_t, void *))(obj_id, surface)) {
        unlock();
        return FX_BUSY; /* Never insert a duplicate native object. */
    }
    sr = attach_prepare_object(d, page, surface, scene, obj_id);
    if (sr != FX_OK) {
        unlock();
        return sr;
    }
    /* Same list insertion API used by the original menu. No fixed RAM slot. */
    uint32_t added = FN(gui_object_insert, uint32_t (*)(void *, void *))(surface, d->object);
    uint32_t ok = added & 1u;
    if (ok && d->global_overlay) {
        FxSceneLayerRegistry *r = display_layer_registry();
        if (r) {
            if (r->global_attach_count == 0u || r->global_surface != surface) {
                uint32_t cur_vis = FN(gui_get_visible, uint32_t (*)(void *))(surface) & 1u;
                uint32_t cur_en = FN(native_graphics_target_enabled, uint32_t (*)(uint32_t, uint32_t, uint32_t))
                    (d->target[0], d->target[1], d->target[2]) & 1u;
                uint32_t tag = global_baseline_tag(surface, d->target);
                if(r->global_attach_count==0u && r->global_pad==tag) {
                    r->global_orig_visible &= cur_vis;
                    r->global_orig_target_enabled &= cur_en;
                } else {
                    r->global_orig_visible = cur_vis;
                    r->global_orig_target_enabled = cur_en;
                }
                r->global_pad = 0u;
                r->global_surface = surface;
            }
            d->original_visible = r->global_orig_visible;
            d->target_was_enabled = r->global_orig_target_enabled;
            ++r->global_attach_count;
        } else {
            d->original_visible = FN(gui_get_visible, uint32_t (*)(void *))(surface) & 1u;
            d->target_was_enabled = FN(native_graphics_target_enabled, uint32_t (*)(uint32_t, uint32_t, uint32_t))
                (d->target[0], d->target[1], d->target[2]);
        }
        FN(native_graphics_target_enable, void (*)(uint32_t, uint32_t, uint32_t, uint32_t))
            (d->target[0], d->target[1], d->target[2], 1u);
        FN(gui_set_visible, void (*)(void *, uint32_t))(surface, 1u);
    }
    if (ok) atomic_store_explicit(&d->attached, 1u, memory_order_release);
    unlock();
    return ok ? FX_OK : FX_BUDGET;
}

FxResult fx_native_display_attach_global(FxNativeDisplay *d, const FxDemoScene *scene) {
    return fx_native_display_attach(d, 0, scene);
}

void *fx_native_display_current_page(uint32_t expected_id) {
    lock();
    void *page = FN(native_current_page, void *(*)(void))();
    if (!fxi_native_display_ram(page, 96u) || (*(uint32_t *)page >> 16) != expected_id) page = 0;
    unlock();
    return page;
}

void *fx_native_display_current_page_id(uint32_t *page_id_out) {
    lock();
    void *page = FN(native_current_page, void *(*)(void))();
    if (!fxi_native_display_ram(page, 96u)) page = 0;
    else if (page_id_out) *page_id_out = *(uint32_t *)page >> 16;
    unlock();
    return page;
}

FxResult fx_native_display_present(FxNativeDisplay *d, const FxDemoScene *scene) {
    if (!d || !atomic_load_explicit(&d->attached, memory_order_acquire)) return FX_STATE;
    FxResult r = d->exact_colors ? fx_scene_validate(scene) : fxi_native_display_validate_demo(scene);
    if (r != FX_OK) return r;
    lock();
    if (!fxi_native_display_is_current_locked(d)) {
        unlock();
        return FX_STATE;
    }
    d->scene=scene;
    d->error=0u;
    d->object[0x3cu] = 1u;
    /* Original extended GUI renderer, under the native GUI mutex.
     * Native callbacks run only after private EL1 execution has returned. */
    uint32_t before = d->callbacks;
    uint32_t rendered = FN(gui_extended_draw_body, uint32_t (*)(void *, void *, void *))(d->surface, 0, 0);
    if (d->gate && !(atomic_load_explicit(d->gate, memory_order_acquire) & 1u)) r = FX_STATE;
    else if (!(rendered & 1u) || d->callbacks != before + 1u || d->error) r = FX_IO;
    else ++d->frames;
    unlock();
    if (r == FX_OK) {
        /* Native menu callers follow object drawing with this compositor
         * submission (403b6ef0..403b6f20, 4060ad6c..4060ad98). Drawing into a
         * Nikon surface alone does not publish it to the physical LCD path. */
        FN(native_menu_compositor_submit, void (*)(void *, uint32_t, uint32_t))
            ((void *)(uintptr_t)fx_native_display_profile.native_menu_progress, 3u, 7u);
    }
    return r;
}

static void clear_global_surface_locked(FxNativeDisplay *d, int has_rect_scene, int do_bind) {
    if (do_bind && fx_native_display_profile.gui_bind_target) fxi_native_display_bind(d);
    if (d->width && d->height) {
        if (has_rect_scene && d->scene && d->scene->width && d->scene->height &&
            fx_native_display_profile.native_constant_paint_rectangle) {
            fxi_native_display_rectangle(d, 0u, 0u, d->scene->width, d->scene->height, 0u);
        } else {
            const uint16_t touch_rect[4] = {0u, 0u, 1u, 1u};
            const uint32_t surface_size = d->width | (d->height << 16);
            if (fx_native_display_profile.native_transparent_clear_rectangle) {
                FN(native_transparent_clear_rectangle, void (*)(const uint16_t *, const uint32_t *, void *))
                    (touch_rect, &surface_size, 0);
            } else if (fx_native_display_profile.native_constant_paint_rectangle) {
                const struct { uint32_t type, reserved; uint64_t color; } brush = {2u, 0u, 0u};
                FN(native_constant_paint_rectangle, void (*)(const uint16_t *, const uint32_t *, const void *, void *))
                    (touch_rect, &surface_size, &brush, 0);
            }
        }
        if (fx_native_display_profile.native_graphics_acquire &&
            fx_native_display_profile.native_graphics_release &&
            fx_native_display_profile.vgGeti &&
            fx_native_display_profile.vgGetfv &&
            fx_native_display_profile.vgSeti &&
            fx_native_display_profile.vgSetfv &&
            fx_native_display_profile.vgClear &&
            fx_native_display_profile.vgGetError) {
            FN(native_graphics_acquire, void (*)(void))();
            uint32_t scissor = FN(vgGeti, uint32_t (*)(uint32_t))(0x1131u);
            uint32_t old_clear[4], transparent[4] = {0u, 0u, 0u, 0u};
            FN(vgGetfv, void (*)(uint32_t, int32_t, void *))(0x1121u, 4, old_clear);
            FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, 0);
            FN(vgSetfv, void (*)(uint32_t, int32_t, const void *))(0x1121u, 4, transparent);
            FN(vgClear, void (*)(int32_t, int32_t, int32_t, int32_t))(0, 0, (int32_t)d->width, (int32_t)d->height);
            FN(vgSetfv, void (*)(uint32_t, int32_t, const void *))(0x1121u, 4, old_clear);
            FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, (int32_t)scissor);
            if (FN(vgGetError, uint32_t (*)(void))()) d->error = 4u;
            FN(native_graphics_release, void (*)(void))();
        }
    }
}

static void finalize_global_surface_locked(FxNativeDisplay *d, FxSceneLayerRegistry *r) {
    uint32_t restore_vis = r ? r->global_orig_visible : d->original_visible;
    uint32_t restore_en = r ? r->global_orig_target_enabled : d->target_was_enabled;
    if (r) {
        r->global_surface = 0;
        r->global_pad = 0u;
    }
    if (fx_native_display_profile.ram_begin < fx_native_display_profile.ram_end &&
        fx_native_display_profile.native_list_count &&
        fx_native_display_profile.native_list_begin &&
        fx_native_display_profile.native_list_next) {
        uint32_t budget = 1024u;
        fxi_native_display_invalidate(d->surface, 0u, &budget);
    }
    if(fx_native_display_profile.gui_set_visible)
        FN(gui_set_visible, void (*)(void *, uint32_t))(d->surface, restore_vis);
    if (fx_native_display_profile.native_graphics_target_enable)
        FN(native_graphics_target_enable, void (*)(uint32_t, uint32_t, uint32_t, uint32_t))
            (d->target[0], d->target[1], d->target[2], restore_en);
    if (fx_native_display_profile.gui_extended_draw_body)
        (void)FN(gui_extended_draw_body, uint32_t (*)(void *, void *, void *))(d->surface, 0, 0);
}

static void clear_display_image_cache(FxNativeDisplay *d, int require_destroy_fn) {
    if ((!require_destroy_fn || fx_native_display_profile.vgDestroyImage) &&
        fx_native_display_profile.native_graphics_acquire &&
        fx_native_display_profile.native_graphics_release) {
        FN(native_graphics_acquire, void (*)(void))();
        (void)fx_vg_cache_clear(&d->image_cache, fxi_native_display_vg_destroy_wrapper);
        FN(native_graphics_release, void (*)(void))();
    } else {
        (void)fx_vg_cache_clear(&d->image_cache, 0);
    }
}

void fx_native_display_detach(FxNativeDisplay *d) {
    if (!d || !atomic_load_explicit(&d->attached, memory_order_acquire)) return;
    lock();
    if (atomic_load_explicit(&d->attached, memory_order_relaxed)) {
        FxSceneLayerRegistry *r = display_layer_registry();
        uint32_t owns_target = !d->global_overlay || owns_global_target(d);
        uint32_t last_global = d->global_overlay && (!r || r->global_attach_count <= 1u);
        if (owns_target && fx_native_display_profile.gui_bind_target) fxi_native_display_bind(d);
        const uint16_t rect[4] = {0u, 0u, (uint16_t)d->width, (uint16_t)d->height};
        const uint32_t size = d->width | (d->height << 16);
        if (d->global_overlay && owns_target && last_global) {
            /* Clear pixels while target is bound BEFORE object removal; finalize
             * global_surface/visibility/redraw STRICTLY AFTER removal succeeds (HIGH-1). */
            clear_global_surface_locked(d, 1, 0);
        } else if (!d->global_overlay &&
                   !atomic_load_explicit(&d->preserve_backdrop, memory_order_acquire) &&
                   fx_native_display_profile.native_transparent_clear_rectangle) {
            FN(native_transparent_clear_rectangle, void (*)(const uint16_t *, const uint32_t *, void *))(rect, &size, 0);
        }
        uint32_t obj_id = d->object_id ? d->object_id : 0x7fe0u;
        if (fx_native_display_profile.gui_object_remove)
            (void)FN(gui_object_remove, uint32_t (*)(void *, void *))(d->surface, d->object);
        if (fx_native_display_profile.native_menu_find_row_by_id &&
            FN(native_menu_find_row_by_id, void *(*)(uint32_t, void *))(obj_id, d->surface) == d->object) {
            unlock();
            return; /* Keep attached/pinned/global_surface/cache intact until removal is observed. */
        }
        clear_display_image_cache(d, 0);
        atomic_store_explicit(&d->attached, 0u, memory_order_release);
        if (d->global_overlay && r && r->global_attach_count) --r->global_attach_count;
        if (d->global_overlay) {
            if (last_global && owns_target) {
                finalize_global_surface_locked(d, r);
            } else if (last_global) {
                if (r) {
                    r->global_pad = global_baseline_tag(d->surface, d->target);
                    r->global_surface = 0;
                }
            } else if (owns_target) {
                if (fx_native_display_profile.ram_begin < fx_native_display_profile.ram_end &&
                    fx_native_display_profile.native_list_count &&
                    fx_native_display_profile.native_list_begin &&
                    fx_native_display_profile.native_list_next) {
                    uint32_t budget = 1024u;
                    fxi_native_display_invalidate(d->surface, 0u, &budget);
                }
                if (fx_native_display_profile.gui_extended_draw_body)
                    (void)FN(gui_extended_draw_body, uint32_t (*)(void *, void *, void *))(d->surface, 0, 0);
            }
        }
        if (fx_native_display_profile.native_current_page) {
            void *page = FN(native_current_page, void *(*)(void))();
            fxi_native_display_restore_pages_ex(page, 0);
        }
        ++d->restores;
    }
    unlock();
    if (fx_native_display_profile.native_menu_compositor_submit && fx_native_display_profile.native_menu_progress)
        FN(native_menu_compositor_submit, void (*)(void *, uint32_t, uint32_t))
            ((void *)(uintptr_t)fx_native_display_profile.native_menu_progress, 3u, 7u);
}

static FxResult reorder_reinsert_layers(FxNativeDisplay *const *layers, const uint8_t removed[FX_SCENE_MAX_LAYERS],
                                        uint32_t count, void *surface, FxSceneLayerRegistry *r,
                                        void (*on_evict)(void *ctx, FxNativeDisplay *evicted), void *ctx,
                                        uint32_t *surviving, FxNativeDisplay **last_failed_out) {
    FxResult err = FX_OK;
    *last_failed_out = 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (!removed[i]) continue;
        FxNativeDisplay *d = layers[i];
        if (!(FN(gui_object_insert, uint32_t (*)(void *, void *))(surface, d->object) & 1u)) {
            atomic_store_explicit(&d->attached, 0u, memory_order_release);
            clear_display_image_cache(d, 1);
            if (r && r->global_attach_count) --r->global_attach_count;
            if (on_evict) on_evict(ctx, d);
            *last_failed_out = d;
            err = FX_IO;
        } else {
            ++*surviving;
        }
    }
    return err;
}

static FxResult reorder_global_locked(FxNativeDisplay *const *layers, uint32_t count,
    void (*on_evict)(void *ctx, FxNativeDisplay *evicted), void *ctx, int *need_submit_out) {
    if (need_submit_out) *need_submit_out = 0;
    if (!layers || !count || !fx_native_display_profile.gui_object_remove ||
        !fx_native_display_profile.gui_object_insert)
        return FX_CAPABILITY;
    if (count > FX_SCENE_MAX_LAYERS) return FX_ARGUMENT;
    FxSceneLayerRegistry *r = display_layer_registry();
    void *surface = 0;
    uint8_t removed[FX_SCENE_MAX_LAYERS];
    memset(removed, 0, sizeof(removed));
    uint32_t surviving = 0u;
    FxResult err = FX_OK;
    for (uint32_t i = 0u; i < count; ++i) {
        FxNativeDisplay *d = layers[i];
        if (!d || !atomic_load_explicit(&d->attached, memory_order_acquire) || !d->global_overlay || !d->surface)
            continue;
        int dup = 0;
        for (uint32_t j = 0u; j < i; ++j)
            if (layers[j] == d) {
                dup = 1;
                break;
            }
        if (dup) continue;
        if (!surface) surface = d->surface;
        if (d->surface != surface) continue;
        /* Both gui_object_remove and gui_object_insert return 1 on success, 0 on failure. */
        if (FN(gui_object_remove, uint32_t (*)(void *, void *))(surface, d->object) & 1u)
            removed[i] = 1u;
        else {
            ++surviving;
            err = FX_IO;
        }
    }
    if (surface) {
        FxNativeDisplay *last_failed = 0;
        FxResult ins_err = reorder_reinsert_layers(layers, removed, count, surface, r,
                                                   on_evict, ctx, &surviving, &last_failed);
        if (ins_err != FX_OK) err = ins_err;
        uint32_t none_left = r ? (r->global_attach_count == 0u && surviving == 0u) : (surviving == 0u);
        if (last_failed && none_left) {
            uint32_t can_restore = 1u;
            if (fx_native_display_profile.current_view_pointer &&
                fx_native_display_profile.native_graphics_current_device &&
                fx_native_display_profile.native_global_target)
                can_restore = owns_global_target(last_failed);
            if (can_restore) {
                clear_global_surface_locked(last_failed, 0, 1);
                finalize_global_surface_locked(last_failed, r);
                if (fx_native_display_profile.native_current_page) {
                    void *page = FN(native_current_page, void *(*)(void))();
                    fxi_native_display_restore_pages_ex(page, 0);
                }
                if (need_submit_out &&
                    fx_native_display_profile.native_menu_compositor_submit &&
                    fx_native_display_profile.native_menu_progress)
                    *need_submit_out = 1;
            } else if (r) {
                r->global_pad=global_baseline_tag(last_failed->surface,last_failed->target);
                r->global_surface = 0;
            }
        }
    }
    return err;
}

/* Serialize global z-order changes directly under blocking GUI_MUTEX so no
 * spinlock ever spans an RTOS mutex (strict order: GUI_MUTEX -> layer_lock, H-05). */
FxResult fx_native_display_sync_global_order(
    uint32_t (*collect)(void *ctx, FxNativeDisplay **out, uint32_t capacity),
    void (*on_evict)(void *ctx, FxNativeDisplay *evicted),
    void *ctx) {
    if (!collect) return FX_ARGUMENT;
    if (!fx_native_display_profile.gui_object_remove ||
        !fx_native_display_profile.gui_object_insert)
        return FX_CAPABILITY;
    int need_submit = 0;
    lock();
    FxNativeDisplay *ordered[FX_SCENE_MAX_LAYERS];
    uint32_t n=collect(ctx,ordered,FX_SCENE_MAX_LAYERS);
    FxResult err=n?reorder_global_locked(ordered,n,on_evict,ctx,&need_submit):FX_OK;
    unlock();
    if (need_submit)
        FN(native_menu_compositor_submit, void (*)(void *, uint32_t, uint32_t))
            ((void *)(uintptr_t)fx_native_display_profile.native_menu_progress, 3u, 7u);
    return err;
}
