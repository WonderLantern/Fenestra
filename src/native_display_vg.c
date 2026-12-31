#include "internal/native_display_internal.h"

extern uint32_t fx_native_vg_create_path(uintptr_t);

static uint32_t coordinate(uint32_t value) {
    if (!value) return 0u;
    uint32_t exponent = 31u - (uint32_t)__builtin_clz(value);
    return (127u + exponent) << 23 | ((value << (23u - exponent)) & 0x7fffffu);
}

static uint32_t palette(uint32_t rgb) {
    /* Panic page colors share the native renderer, without rain quantization. */
    if (rgb == 0xff6868u || rgb == 0xf0f0f0u || rgb == 0xb8b8b8u) return rgb;
    if (rgb == 0xd5ffe6u || rgb == 0xc1ffe5u || rgb == 0x54af88u || rgb == 0x3e8665u) return rgb;
    /* Sixteen intensity levels keep the rain smooth while allowing glyphs of
     * one color to share a single native path submission. */
    uint32_t level = (rgb >> 8) & 255u;
    level = (level + 7u) & ~15u;
    if (level > 240u) level = 240u;
    return (level / 14u) << 16 | level << 8 | level / 3u;
}

static void flush_path(FxNativeDisplay *d, uint32_t path, uint32_t rectangles) {
    if (!rectangles) return;
    FN(vgAppendPathData, void (*)(uint32_t, int32_t, const uint8_t *, const void *))
        (path, (int32_t)(rectangles * 5u), d->segments, d->coordinates); /* vgAppendPathData */
    FN(vgDrawPath, void (*)(uint32_t, uint32_t))(path, 2u); /* vgDrawPath(FILL) */
    FN(vgClearPath, void (*)(uint32_t, uint32_t))(path, 0xfffu); /* vgClearPath */
    d->rectangles += rectangles;
}

static void append_rectangle(FxNativeDisplay *d, uint32_t path, uint32_t *count,
                             uint32_t x, uint32_t y, uint32_t w, uint32_t h) {
    uint32_t vw = d->viewport[2] - d->viewport[0], vh = d->viewport[3] - d->viewport[1];
    uint32_t left = d->viewport[0] + x * vw / d->scene->width;
    uint32_t right = d->viewport[0] + (x + w) * vw / d->scene->width;
    uint32_t top = d->height - d->viewport[1] - y * vh / d->scene->height;
    uint32_t bottom = d->height - d->viewport[1] - (y + h) * vh / d->scene->height;
    if (left == right || top == bottom) return;
    const uint32_t vertices[8] = {coordinate(left), coordinate(bottom), coordinate(right), coordinate(bottom),
        coordinate(right), coordinate(top), coordinate(left), coordinate(top)};
    const uint8_t commands[5] = {2u, 4u, 4u, 4u, 0u};
    memcpy(d->coordinates + *count * 8u, vertices, sizeof(vertices));
    memcpy(d->segments + *count * 5u, commands, sizeof(commands));
    if (++*count == 128u) {
        flush_path(d, path, *count);
        *count = 0u;
    }
}

static uint32_t paths_run(FxNativeDisplay *d, uint32_t path, uint32_t paint, uint32_t previous_paint,
                          uint32_t rgb, uint32_t begin, uint32_t end) {
    uint32_t rgba[4];
    FN(native_rgba_float_conversion, void (*)(uint32_t, void *))((rgb << 8) | 255u, rgba);
    FN(vgSetParameterfv, void (*)(uint32_t, uint32_t, int32_t, const void *))(paint, 0x1a01u, 4, rgba);
    FN(vgSetPaint, void (*)(uint32_t, uint32_t))(paint, 2u);
    uint32_t count = 0u;
    for (uint32_t i = begin; i < end; ++i) {
        const FxDemoDraw *c = &d->scene->commands[i];
        if ((d->exact_colors ? c->rgb : palette(c->rgb)) != rgb) continue;
        if (c->kind == FX_SCENE_RECT) {
            append_rectangle(d, path, &count, c->x, c->y, c->glyph, c->scale);
            continue;
        }
        for (uint32_t row = 0; row < 7u; ++row) {
            uint32_t bits = fx_glyph((char)c->glyph, row), col = 0u;
            while (col < 5u) {
                if (!(bits & (1u << (4u - col)))) {
                    ++col;
                    continue;
                }
                uint32_t first = col++;
                while (col < 5u && (bits & (1u << (4u - col)))) ++col;
                append_rectangle(d, path, &count, c->x + first * c->scale, c->y + row * c->scale,
                    (col - first) * c->scale, c->scale);
            }
        }
    }
    flush_path(d, path, count);
    FN(vgSetPaint, void (*)(uint32_t, uint32_t))(previous_paint, 2u);
    return FN(vgGetError, uint32_t (*)(void))(); /* vgGetError */
}

void fxi_native_display_rectangle(FxNativeDisplay *d, uint32_t x, uint32_t y,
                                  uint32_t w, uint32_t h, uint32_t rgb) {
    /* Native half-open rectangle, native output size and constant RGBA paint.
     * The native service performs clipping, target selection, color conversion,
     * graphics queue submission and completion. */
    uint32_t left = x * d->width / d->scene->width, top = y * d->height / d->scene->height;
    uint32_t right = (x + w) * d->width / d->scene->width, bottom = (y + h) * d->height / d->scene->height;
    if (right <= left || bottom <= top) return;
    const uint16_t rect[4] = {(uint16_t)left, (uint16_t)top, (uint16_t)right, (uint16_t)bottom};
    const uint32_t size = d->width | (d->height << 16);
    const struct { uint32_t type, reserved; uint64_t color; } brush = {2u, 0u, (rgb << 8) | 255u};
    FN(native_constant_paint_rectangle, void (*)(const uint16_t *, const uint32_t *, const void *, void *))
        (rect, &size, &brush, 0);
    ++d->rectangles;
}

/* Positive bounded integer ratio -> IEEE754, round to nearest/even. Core
 * tasks need no FP register ownership; OpenVG reads the float-bit matrix. */
static uint32_t ratio(uint32_t n, uint32_t denominator) {
    int32_t e = (int32_t)__builtin_clz(denominator) - (int32_t)__builtin_clz(n);
    if (e >= 0 ? (uint64_t)n < ((uint64_t)denominator << e) : ((uint64_t)n << -e) < denominator) --e;
    uint64_t value = (uint64_t)n << (23 - e), q = value / denominator, r = value % denominator;
    if (r * 2u > denominator || (r * 2u == denominator && (q & 1u))) ++q;
    if (q == (UINT64_C(1) << 24)) {
        q >>= 1;
        ++e;
    }
    return (uint32_t)(e + 127) << 23 | ((uint32_t)q & 0x7fffffu);
}

/* OpenVG texture handle LRU cache (SL-21): eliminates per-frame vgCreateImage +
 * vgImageSubData + vgDestroyImage churn for repeated HUD icons / textures. */
uint64_t fx_vg_image_hash(const void *pixels, uint32_t width, uint32_t height, uint32_t stride, uint32_t format) {
    uint64_t h = UINT64_C(0xcbf29ce484222325);
    const uint64_t prime = UINT64_C(0x100000001b3);
    uint32_t meta[4] = {width, height, stride, format};
    const uint8_t *mp = (const uint8_t *)meta;
    for (uint32_t i = 0u; i < sizeof(meta); ++i) {
        h ^= mp[i];
        h *= prime;
    }
    if (!pixels || !width || !height) return h;
    const uint8_t *base = (const uint8_t *)pixels;
    uint32_t row_bytes = width * 4u;
    for (uint32_t y = 0u; y < height; ++y) {
        const uint8_t *row = base + (uint64_t)y * stride;
        for (uint32_t x = 0u; x < row_bytes; ++x) {
            h ^= row[x];
            h *= prime;
        }
    }
    return h;
}

uint32_t fx_vg_cache_lookup(FxVgImageCache *cache, uint64_t hash, uint32_t width, uint32_t height,
                            uint32_t stride, uint32_t format) {
    if (!cache) return 0u;
    for (uint32_t i = 0u; i < FX_VG_IMAGE_CACHE_SLOTS; ++i) {
        FxVgImageCacheEntry *e = &cache->entries[i];
        if (e->valid && e->hash == hash && e->width == width && e->height == height &&
            e->stride == stride && e->format == format) {
            e->last_used = ++cache->clock;
            ++cache->hits;
            return e->handle;
        }
    }
    ++cache->misses;
    return 0u;
}

uint32_t fx_vg_cache_insert(FxVgImageCache *cache, uint64_t hash, uint32_t width, uint32_t height,
                            uint32_t stride, uint32_t format, uint32_t handle) {
    if (!cache || !handle) return 0u;
    uint32_t slot = FX_VG_IMAGE_CACHE_SLOTS;
    for (uint32_t i = 0u; i < FX_VG_IMAGE_CACHE_SLOTS; ++i) {
        if (!cache->entries[i].valid) {
            slot = i;
            break;
        }
    }
    uint32_t evicted = 0u;
    if (slot == FX_VG_IMAGE_CACHE_SLOTS) {
        slot = 0u;
        uint32_t oldest = cache->entries[0].last_used;
        for (uint32_t i = 1u; i < FX_VG_IMAGE_CACHE_SLOTS; ++i) {
            if (cache->entries[i].last_used < oldest) {
                oldest = cache->entries[i].last_used;
                slot = i;
            }
        }
        evicted = cache->entries[slot].handle;
        ++cache->evictions;
    }
    cache->entries[slot] = (FxVgImageCacheEntry){
        .hash = hash, .handle = handle, .width = width, .height = height,
        .stride = stride, .format = format, .last_used = ++cache->clock, .valid = 1u
    };
    return evicted;
}

uint32_t fx_vg_cache_clear(FxVgImageCache *cache, void (*destroy_fn)(uint32_t)) {
    if (!cache) return 0u;
    uint32_t destroyed = 0u;
    for (uint32_t i = 0u; i < FX_VG_IMAGE_CACHE_SLOTS; ++i) {
        if (cache->entries[i].valid && cache->entries[i].handle) {
            if (destroy_fn) destroy_fn(cache->entries[i].handle);
            ++destroyed;
        }
        memset(&cache->entries[i], 0, sizeof(cache->entries[i]));
    }
    return destroyed;
}

void fxi_native_display_vg_destroy_wrapper(uint32_t handle) {
    if (handle && fx_native_display_profile.vgDestroyImage)
        FN(vgDestroyImage, void (*)(uint32_t))(handle);
}

static uint32_t image(FxNativeDisplay *d, const FxSceneCommand *c) {
    FxSceneImage source;
    memcpy(&source, d->scene->data + c->rgb, sizeof(source));
    uint32_t vw = d->viewport[2] - d->viewport[0], vh = d->viewport[3] - d->viewport[1];
    uint32_t left = d->viewport[0] + c->x * vw / d->scene->width;
    uint32_t right = d->viewport[0] + (c->x + c->glyph) * vw / d->scene->width;
    uint32_t top = d->height - d->viewport[1] - c->y * vh / d->scene->height;
    uint32_t bottom = d->height - d->viewport[1] - (c->y + c->scale) * vh / d->scene->height;
    if (left == right || top == bottom) return 0u;
    const uint8_t *pixels = d->scene->data + source.pixels;
    uint64_t hash = fx_vg_image_hash(pixels, source.width, source.height, source.stride, source.format);
    uint32_t handle = fx_vg_cache_lookup(&d->image_cache, hash, source.width, source.height, source.stride, source.format);
    uint32_t error = 0u;
    if (!handle) {
        handle = FN(vgCreateImage, uint32_t (*)(uint32_t, int32_t, int32_t, uint32_t))
            (193u, (int32_t)source.width, (int32_t)source.height, 1u); /* sABGR8888: RGBA bytes on LE */
        if (!handle) {
            error = FN(vgGetError, uint32_t (*)(void))();
            return error ? error : 0x1002u;
        }
        /* A negative source stride converts top-down module pixels to OpenVG's
         * bottom-up image coordinates without rewriting the retained snapshot. */
        FN(vgImageSubData, void (*)(uint32_t, const void *, int32_t, uint32_t, int32_t, int32_t, int32_t, int32_t))
            (handle, pixels + (source.height - 1u) * source.stride, -(int32_t)source.stride,
             193u, 0, 0, (int32_t)source.width, (int32_t)source.height);
        error = FN(vgGetError, uint32_t (*)(void))();
        if (error) {
            FN(vgDestroyImage, void (*)(uint32_t))(handle);
            (void)FN(vgGetError, uint32_t (*)(void))();
            return error;
        }
        uint32_t evicted = fx_vg_cache_insert(&d->image_cache, hash, source.width, source.height,
                                              source.stride, source.format, handle);
        if (evicted) FN(vgDestroyImage, void (*)(uint32_t))(evicted);
    }
    uint32_t previous[9], matrix[9] = {ratio(right - left, source.width), 0u, 0u, 0u,
        ratio(top - bottom, source.height), 0u, coordinate(left), coordinate(bottom), 0x3f800000u};
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1100u, 0x1401);
    FN(vgGetMatrix, void (*)(void *))(previous);
    FN(vgLoadMatrix, void (*)(const void *))(matrix);
    FN(vgDrawImage, void (*)(uint32_t))(handle);
    error = FN(vgGetError, uint32_t (*)(void))();
    FN(vgLoadMatrix, void (*)(const void *))(previous);
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1100u, 0x1400);
    uint32_t cleanup = FN(vgGetError, uint32_t (*)(void))();
    return error ? error : cleanup;
}

static uint32_t draw_utf8_text_cmd(FxNativeDisplay *d, uint32_t path, uint32_t paint,
                                   uint32_t previous_paint, const FxSceneCommand *c) {
    FxSceneText td;
    memcpy(&td, d->scene->data + c->rgb, sizeof(td));
    const uint8_t *utf8 = d->scene->data + td.text_offset;
    if (fx_native_display_profile.draw_utf8_text) {
        return FN(draw_utf8_text, uint32_t (*)(void *, const FxSceneCommand *, const FxSceneText *, const uint8_t *))
            (d, c, &td, utf8);
    }
    /* Portable OpenVG fallback when no platform vector-font callback is bound:
     * render ASCII glyphs directly and draw crisp placeholder glyph frames for
     * non-ASCII codepoints so UTF-8 text is never silently dropped (SL-20). */
    uint32_t scale = (td.font_px + 3u) / 7u;
    if (!scale) scale = 1u;
    if (scale > 32u) scale = 32u;
    uint32_t rgba[4];
    FN(native_rgba_float_conversion, void (*)(uint32_t, void *))((td.color_rgb << 8) | 255u, rgba);
    FN(vgSetParameterfv, void (*)(uint32_t, uint32_t, int32_t, const void *))(paint, 0x1a01u, 4, rgba);
    FN(vgSetPaint, void (*)(uint32_t, uint32_t))(paint, 2u);
    uint32_t count = 0u, col = 0u, step = 8u * scale, gw = 5u * scale, gh = 7u * scale;
    uint32_t max_w = c->glyph, max_h = c->scale;
    if (gh <= max_h) {
        for (uint32_t i = 0u; i < td.text_bytes;) {
            uint8_t b = utf8[i++];
            uint32_t off = col * step;
            if (off > max_w || gw > max_w - off) break;
            if (b >= 0x20u && b <= 0x7eu) {
                for (uint32_t row = 0u; row < 7u; ++row) {
                    uint32_t bits = fx_glyph((char)b, row), cx = 0u;
                    while (cx < 5u) {
                        if (!(bits & (1u << (4u - cx)))) {
                            ++cx;
                            continue;
                        }
                        uint32_t first = cx++;
                        while (cx < 5u && (bits & (1u << (4u - cx)))) ++cx;
                        append_rectangle(d, path, &count, c->x + off + first * scale,
                                         c->y + row * scale, (cx - first) * scale, scale);
                    }
                }
            } else {
                /* Skip UTF-8 continuation bytes and draw a visible 5x7 glyph box. */
                while (i < td.text_bytes && ((utf8[i] & 0xc0u) == 0x80u)) ++i;
                append_rectangle(d, path, &count, c->x + off, c->y, gw, scale);
                append_rectangle(d, path, &count, c->x + off, c->y + 6u * scale, gw, scale);
                append_rectangle(d, path, &count, c->x + off, c->y + scale, scale, 5u * scale);
                append_rectangle(d, path, &count, c->x + off + 4u * scale, c->y + scale, scale, 5u * scale);
            }
            ++col;
        }
    }
    flush_path(d, path, count);
    FN(vgSetPaint, void (*)(uint32_t, uint32_t))(previous_paint, 2u);
    return FN(vgGetError, uint32_t (*)(void))();
}

static void draw_scene_commands(FxNativeDisplay *d, const uint32_t colors[20], uint32_t color_count) {
    /* Reuse one OpenVG Path + Paint across all color runs in this frame (P2-1). */
    uint32_t shared_path = 0u, shared_paint = 0u, previous_paint = 0u;
    if (d->exact_colors) {
        /* Only adjacent equal colors merge. Overlapping commands retain the
         * module's order; arbitrary RGB is never quantized by this service. */
        for (uint32_t begin = 1u; begin < d->scene->count && !d->error;) {
            if (d->scene->commands[begin].kind == FX_SCENE_IMAGE) {
                d->error = image(d, &d->scene->commands[begin++]);
                continue;
            }
            if (!shared_path) {
                previous_paint = FN(vgGetPaint, uint32_t (*)(uint32_t))(2u);
                shared_path = fx_native_vg_create_path(fx_native_display_profile.vgCreatePath);
                shared_paint = FN(vgCreatePaint, uint32_t (*)(void))();
                if (!shared_path || !shared_paint) {
                    d->error = 1u;
                    break;
                }
                FN(vgSetParameteri, void (*)(uint32_t, uint32_t, int32_t))(shared_paint, 0x1a00u, 0x1b00);
            }
            if (d->scene->commands[begin].kind == FX_SCENE_TEXT_UTF8) {
                d->error = draw_utf8_text_cmd(d, shared_path, shared_paint, previous_paint,
                                              &d->scene->commands[begin++]);
                continue;
            }
            uint32_t end = begin + 1u, rgb = d->scene->commands[begin].rgb;
            while (end < d->scene->count && d->scene->commands[end].kind != FX_SCENE_IMAGE &&
                   d->scene->commands[end].kind != FX_SCENE_TEXT_UTF8 && d->scene->commands[end].rgb == rgb)
                ++end;
            d->error = paths_run(d, shared_path, shared_paint, previous_paint, rgb, begin, end);
            begin = end;
        }
    } else if (color_count) {
        previous_paint = FN(vgGetPaint, uint32_t (*)(uint32_t))(2u);
        shared_path = fx_native_vg_create_path(fx_native_display_profile.vgCreatePath);
        shared_paint = FN(vgCreatePaint, uint32_t (*)(void))();
        if (!shared_path || !shared_paint) d->error = 1u;
        else {
            FN(vgSetParameteri, void (*)(uint32_t, uint32_t, int32_t))(shared_paint, 0x1a00u, 0x1b00);
            for (uint32_t i = 0u; i < color_count && !d->error; ++i)
                d->error = paths_run(d, shared_path, shared_paint, previous_paint, colors[i], 1u, d->scene->count);
        }
    }
    if (shared_path) FN(vgDestroyPath, void (*)(uint32_t))(shared_path);
    if (shared_paint) FN(vgDestroyPaint, void (*)(uint32_t))(shared_paint);
}

static uint32_t draw_body(void *object, void *progress) {
    (void)progress;
    FxNativeDisplay *d = object; /* Owned base object is the first field. */
    d->error=0u;
    if(!d->scene->count) return 1u;
    fxi_native_display_bind(d);
    /* Full-surface draws use a 1x1 touch rectangle to ensure the native paint
     * service selects the surface before vgClear() performs the actual clear.
     * Transparent overlays with preserve_backdrop=1 skip both touch_rect and
     * vgClear() so underlying pixels stay intact (relying on bind(d) and the
     * host page's active graphics target; cache-hit target switching still
     * requires hardware/QEMU confirmation). */
    uint32_t transparent = d->scene->commands[0].scale == FX_SCENE_CLEAR_TRANSPARENT;
    uint32_t preserve = transparent && atomic_load_explicit(&d->preserve_backdrop, memory_order_acquire);
    if (!preserve) {
        const uint16_t touch_rect[4] = {0u, 0u, 1u, 1u};
        const uint32_t surface_size = d->width | (d->height << 16);
        if (transparent && fx_native_display_profile.native_transparent_clear_rectangle) {
            FN(native_transparent_clear_rectangle, void (*)(const uint16_t *, const uint32_t *, void *))
                (touch_rect, &surface_size, 0);
            ++d->rectangles;
        } else {
            const struct { uint32_t type, reserved; uint64_t color; } brush = {
                2u, 0u, (d->scene->commands[0].rgb << 8) | 255u};
            FN(native_constant_paint_rectangle, void (*)(const uint16_t *, const uint32_t *, const void *, void *))
                (touch_rect, &surface_size, &brush, 0);
            ++d->rectangles;
        }
    }
    uint32_t colors[20], color_count = 0u;
    for (uint32_t i = 1u; !d->exact_colors && i < d->scene->count; ++i) {
        uint32_t color = palette(d->scene->commands[i].rgb), j;
        for (j = 0u; j < color_count && colors[j] != color; ++j) {}
        if (j == color_count) {
            if (color_count >= 20u) {
                d->error = 2u;
                return 0u;
            }
            colors[color_count++] = color;
        }
    }
    FN(native_graphics_acquire, void (*)(void))(); /* Nikon graphics transaction lock */
    uint32_t scissor = FN(vgGeti, uint32_t (*)(uint32_t))(0x1131u);
    uint32_t matrix_mode = FN(vgGeti, uint32_t (*)(uint32_t))(0x1100u);
    uint32_t state_keys[5] = {0x1102u, 0x1104u, 0x1105u, 0x1130u, 0x1170u}, state_values[5];
    uint32_t state_defaults[5] = {1u, 0x2001u, 0x1f00u, 0u, 0u};
    for (uint32_t i = 0u; i < 5u; ++i) state_values[i] = FN(vgGeti, uint32_t (*)(uint32_t))(state_keys[i]);
    uint32_t old_clear[4], clear[4] = {0u, 0u, 0u, 0u};
    FN(vgGetfv, void (*)(uint32_t, int32_t, void *))(0x1121u, 4, old_clear);
    if (!transparent) {
        FN(native_rgba_float_conversion, void (*)(uint32_t, void *))
            ((d->scene->commands[0].rgb << 8) | 255u, clear);
    }
    /* The full-surface scene must not inherit a menu text box's clip. All
     * changed OpenVG state is restored within the original graphics lock. */
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, 0);
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1100u, 0x1400);
    uint32_t old_path_matrix[9], identity[9] = {0x3f800000u, 0u, 0u, 0u, 0x3f800000u, 0u, 0u, 0u, 0x3f800000u};
    FN(vgGetMatrix, void (*)(void *))(old_path_matrix);
    FN(vgLoadMatrix, void (*)(const void *))(identity);
    for (uint32_t i = 0u; i < 5u; ++i) FN(vgSeti, void (*)(uint32_t, int32_t))(state_keys[i], (int32_t)state_defaults[i]);
    FN(vgSetfv, void (*)(uint32_t, int32_t, const void *))(0x1121u, 4, clear);
    /* Upper layers in multi-module Z-order compositing preserve lower layers'
     * pixels when submitting a transparent clear (SL-21). */
    if (!preserve) {
        FN(vgClear, void (*)(int32_t, int32_t, int32_t, int32_t))(0, 0, (int32_t)d->width, (int32_t)d->height);
    }
    draw_scene_commands(d, colors, color_count);
    FN(vgSetfv, void (*)(uint32_t, int32_t, const void *))(0x1121u, 4, old_clear);
    FN(vgLoadMatrix, void (*)(const void *))(old_path_matrix);
    for (uint32_t i = 0u; i < 5u; ++i) FN(vgSeti, void (*)(uint32_t, int32_t))(state_keys[i], (int32_t)state_values[i]);
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1100u, (int32_t)matrix_mode);
    FN(vgSeti, void (*)(uint32_t, int32_t))(0x1131u, (int32_t)scissor);
    FN(native_graphics_release, void (*)(void))();
    if (d->error) return 0u;
    ++d->callbacks;
    return 1u;
}

uint32_t fxi_native_display_draw(void *object, void *progress) {
    FxNativeDisplay *d = object;
    if (!d->gate) return draw_body(object, progress);
    uint64_t ticket = atomic_load_explicit(d->gate, memory_order_acquire);
    if (!(ticket & 1u)) return 1u;
    /* Dekker StoreLoad pair with native_scene.c revoke()/submit() (P0-11). */
    atomic_fetch_add_explicit(&d->readers, 1u, memory_order_seq_cst);
    uint32_t result = 1u;
    if (atomic_load_explicit(d->gate, memory_order_seq_cst) == ticket &&
        fxi_native_display_is_current_locked(d))
        result = draw_body(object, progress);
    atomic_fetch_sub_explicit(&d->readers, 1u, memory_order_release);
    return result;
}

FxResult fxi_native_display_validate_demo(const FxDemoScene *s) {
    if (!s || !s->commands || s->width != 1280u || s->height != 800u ||
        s->capacity != FX_DEMO_DRAW_CAPACITY || !s->count || s->count > s->capacity)
        return FX_BOUNDS;
    uint32_t colors[20], color_count = 0u;
    for (uint32_t i = 0; i < s->count; ++i) {
        const FxDemoDraw *c = &s->commands[i];
        if (c->rgb > 0xffffffu) return FX_BOUNDS;
        if (c->kind == FX_DEMO_CLEAR) {
            if (i || c->x || c->y || c->glyph || c->scale) return FX_INTEGRITY;
        } else if (c->kind != FX_DEMO_GLYPH || c->glyph < 32u || c->glyph > 126u ||
                   c->scale < 1u || c->scale > 4u || c->x + 5u * c->scale > s->width ||
                   c->y + 7u * c->scale > s->height)
            return FX_BOUNDS;
        if (i) {
            uint32_t rgb = palette(c->rgb), j = 0u;
            while (j < color_count && colors[j] != rgb) ++j;
            if (j == color_count) {
                if (color_count == 20u) return FX_BOUNDS;
                colors[color_count++] = rgb;
            }
        }
    }
    return s->commands[0].kind == FX_DEMO_CLEAR ? FX_OK : FX_INTEGRITY;
}
