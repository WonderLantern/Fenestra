#include "fenestra_hud.h"
#include "fenestra_memory.h"

static int find_widget(const FxHudDocument *doc, uint32_t id) {
    for (uint32_t i = 0u; i < doc->count; ++i)
        if (doc->widgets[i].id == id)
            return (int)i;
    return -1;
}

static int widget_interactive(const FxHudWidget *w) {
    return (w->flags & FX_HUD_FLAG_VISIBLE) &&
           (w->flags & FX_HUD_FLAG_ENABLED) &&
           (w->flags & FX_HUD_FLAG_FOCUSABLE);
}

static int widget_opaque(const FxHudWidget *w) {
    if (!(w->flags & FX_HUD_FLAG_VISIBLE))
        return 0;
    if (w->kind == FX_HUD_BUTTON || w->kind == FX_HUD_BAR || w->kind == FX_HUD_IMAGE)
        return 1;
    return (w->flags & FX_HUD_FLAG_FILLED) != 0u;
}

static int widget_clipped_rect(const FxHudDocument *doc, const FxHudWidget *w,
                               uint32_t *x0, uint32_t *y0, uint32_t *x1, uint32_t *y1) {
    if (!w->w || !w->h || w->x >= doc->width || w->y >= doc->height)
        return 0;
    uint32_t cw = (w->w > doc->width - w->x) ? (doc->width - w->x) : w->w;
    uint32_t ch = (w->h > doc->height - w->y) ? (doc->height - w->y) : w->h;
    if (!cw || !ch)
        return 0;
    *x0 = w->x;
    *y0 = w->y;
    *x1 = (uint32_t)w->x + cw;
    *y1 = (uint32_t)w->y + ch;
    return 1;
}

typedef struct {
    uint32_t x0, y0, x1, y1;
} HudRect;

static int widget_fully_occluded(const FxHudDocument *doc, uint32_t idx) {
    const FxHudWidget *w = &doc->widgets[idx];
    uint32_t x0, y0, x1, y1;
    if (!widget_clipped_rect(doc, w, &x0, &y0, &x1, &y1))
        return 1;
    HudRect rects[FX_HUD_MAX_WIDGETS];
    uint32_t ys[2u * FX_HUD_MAX_WIDGETS + 2u];
    uint32_t m = 0u, ny = 0u;
    ys[ny++] = y0;
    ys[ny++] = y1;
    uint32_t count = doc->count < FX_HUD_MAX_WIDGETS ? doc->count : FX_HUD_MAX_WIDGETS;
    for (uint32_t j = 0u; j < count; ++j) {
        if (j == idx)
            continue;
        const FxHudWidget *o = &doc->widgets[j];
        if (o->layer < w->layer || (o->layer == w->layer && j < idx))
            continue;
        if (!widget_opaque(o))
            continue;
        uint32_t ox0, oy0, ox1, oy1;
        if (!widget_clipped_rect(doc, o, &ox0, &oy0, &ox1, &oy1))
            continue;
        if (ox1 <= x0 || ox0 >= x1 || oy1 <= y0 || oy0 >= y1)
            continue;
        if (ox0 < x0) ox0 = x0;
        if (oy0 < y0) oy0 = y0;
        if (ox1 > x1) ox1 = x1;
        if (oy1 > y1) oy1 = y1;
        if (ox0 == x0 && oy0 == y0 && ox1 == x1 && oy1 == y1)
            return 1;
        rects[m++] = (HudRect){ox0, oy0, ox1, oy1};
        ys[ny++] = oy0;
        ys[ny++] = oy1;
    }
    if (!m)
        return 0;
    for (uint32_t i = 1u; i < m; ++i) {
        HudRect key = rects[i];
        uint32_t k = i;
        while (k > 0u && rects[k - 1u].x0 > key.x0) {
            rects[k] = rects[k - 1u];
            --k;
        }
        rects[k] = key;
    }
    for (uint32_t i = 1u; i < ny; ++i) {
        uint32_t key = ys[i];
        uint32_t k = i;
        while (k > 0u && ys[k - 1u] > key) {
            ys[k] = ys[k - 1u];
            --k;
        }
        ys[k] = key;
    }
    uint32_t uniq = 0u;
    for (uint32_t i = 0u; i < ny; ++i) {
        if (!uniq || ys[i] != ys[uniq - 1u])
            ys[uniq++] = ys[i];
    }
    for (uint32_t s = 0u; s + 1u < uniq; ++s) {
        uint32_t ya = ys[s], yb = ys[s + 1u];
        uint32_t covered = x0;
        for (uint32_t k = 0u; k < m; ++k) {
            if (rects[k].y0 <= ya && rects[k].y1 >= yb) {
                if (rects[k].x0 > covered)
                    return 0;
                if (rects[k].x1 > covered) {
                    covered = rects[k].x1;
                    if (covered >= x1)
                        break;
                }
            }
        }
        if (covered < x1)
            return 0;
    }
    return 1;
}

static int widget_focusable(const FxHudDocument *doc, uint32_t idx) {
    const FxHudWidget *w = &doc->widgets[idx];
    uint32_t x0, y0, x1, y1;
    return widget_interactive(w) &&
           widget_clipped_rect(doc, w, &x0, &y0, &x1, &y1) &&
           !widget_fully_occluded(doc, idx);
}

static void clear_gesture(FxHudDocument *doc) {
    doc->pressed_id = 0u;
    doc->gesture_revision = 0u;
    doc->gesture_layout = 0u;
}

static void reconcile_active_targets(FxHudDocument *doc) {
    if (doc->focused_id) {
        int fidx = find_widget(doc, doc->focused_id);
        if (fidx < 0 || !widget_focusable(doc, (uint32_t)fidx))
            doc->focused_id = 0u;
    }
    if (doc->pressed_id) {
        int pidx = find_widget(doc, doc->pressed_id);
        if (pidx < 0 || !widget_focusable(doc, (uint32_t)pidx))
            clear_gesture(doc);
    }
}

static int emit(FxSceneCommand *out, uint32_t capacity, uint32_t *used, FxSceneCommand cmd) {
    if (*used >= capacity)
        return 0;
    out[(*used)++] = cmd;
    return 1;
}

static int emit_rect_clipped(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *used,
                             uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint32_t rgb) {
    if (!w || !h || x >= doc->width || y >= doc->height)
        return 1;
    uint32_t cw = (w > doc->width - x) ? (doc->width - x) : w;
    uint32_t ch = (h > doc->height - y) ? (doc->height - y) : h;
    if (!cw || !ch)
        return 1;
    FxSceneCommand cmd = {FX_SCENE_RECT, (uint16_t)x, (uint16_t)y, (uint16_t)cw, ch, rgb & 0xffffffu};
    return emit(out, capacity, used, cmd);
}

static int emit_border(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *used,
                       uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint32_t b, uint32_t rgb) {
    if (!b || !w || !h)
        return 1;
    if (b * 2u >= w || b * 2u >= h)
        return emit_rect_clipped(doc, out, capacity, used, x, y, w, h, rgb);
    return emit_rect_clipped(doc, out, capacity, used, x, y, w, b, rgb) &&
           emit_rect_clipped(doc, out, capacity, used, x, y + h - b, w, b, rgb) &&
           emit_rect_clipped(doc, out, capacity, used, x, y + b, b, h - 2u * b, rgb) &&
           emit_rect_clipped(doc, out, capacity, used, x + w - b, y + b, b, h - 2u * b, rgb);
}

static int has_non_ascii(const char *text, uint32_t *len_out) {
    uint32_t n = 0u;
    int non_ascii = 0;
    while (n < FX_HUD_LABEL_MAX && text[n]) {
        if ((uint8_t)text[n] >= 0x80u) non_ascii = 1;
        ++n;
    }
    if (len_out) *len_out = n;
    return non_ascii;
}

static int emit_label_ex(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *used,
                         uint8_t *data_buf, uint32_t data_cap, uint32_t *data_used,
                         uint32_t x, uint32_t y, uint32_t max_w, uint32_t max_h,
                         uint32_t scale, uint32_t rgb, const char *text) {
    if (!scale)
        scale = 1u;
    if (scale > 32u)
        scale = 32u;
    uint32_t glyph_w = 5u * scale;
    uint32_t glyph_h = 7u * scale;
    uint32_t step = 8u * scale;
    if (x >= doc->width || y >= doc->height)
        return 1;
    uint32_t avail_w = doc->width - x;
    uint32_t avail_h = doc->height - y;
    if (max_w && max_w < avail_w)
        avail_w = max_w;
    if (max_h && max_h < avail_h)
        avail_h = max_h;
    uint32_t text_len = 0u;
    int non_ascii = has_non_ascii(text, &text_len);
    if (!text_len)
        return 1;
    /* Emit FX_SCENE_TEXT_UTF8 when a data buffer is provided and label contains
     * non-ASCII / CJK UTF-8 so Unicode text is never silently dropped (SL-20). */
    if (non_ascii && data_buf && data_used) {
        if (!avail_w || !avail_h)
            return 1;
        uint32_t desc_off = (*data_used + 3u) & ~3u;
        uint32_t str_off = desc_off + (uint32_t)sizeof(FxSceneText);
        if (str_off < desc_off || str_off > data_cap || text_len > data_cap - str_off)
            return 0;
        FxSceneText td = { str_off, text_len, rgb & 0xffffffu, glyph_h > 512u ? 512u : glyph_h };
        memcpy(data_buf + desc_off, &td, sizeof(td));
        memcpy(data_buf + str_off, text, text_len);
        *data_used = str_off + text_len;
        FxSceneCommand cmd = { FX_SCENE_TEXT_UTF8, (uint16_t)x, (uint16_t)y,
                               (uint16_t)(avail_w > 65535u ? 65535u : avail_w), avail_h, desc_off };
        return emit(out, capacity, used, cmd);
    }
    if (glyph_h > avail_h)
        return 1;
    uint32_t col = 0u;
    for (uint32_t i = 0u; i < text_len; ++i) {
        uint8_t ch = (uint8_t)text[i];
        if (ch < 0x20u || ch > 0x7eu)
            continue;
        uint32_t off = col * step;
        if (off > avail_w || glyph_w > avail_w - off)
            break;
        uint32_t gx = x + off;
        FxSceneCommand cmd = {FX_SCENE_GLYPH, (uint16_t)gx, (uint16_t)y, (uint16_t)ch, scale, rgb & 0xffffffu};
        if (!emit(out, capacity, used, cmd))
            return 0;
        ++col;
    }
    return 1;
}

FxResult fx_hud_init(FxHudDocument *doc, uint32_t width, uint32_t height) {
    if (!doc || !width || !height || width > FX_SCENE_EXTENT || height > FX_SCENE_EXTENT)
        return FX_ARGUMENT;
    memset(doc, 0, sizeof(*doc));
    doc->abi = FX_HUD_ABI;
    doc->bytes = (uint32_t)sizeof(*doc);
    doc->width = width;
    doc->height = height;
    doc->clear_enabled = 1u;
    doc->revision = 1u;
    doc->layout_revision = 1u;
    return FX_OK;
}

void fx_hud_clear(FxHudDocument *doc) {
    if (!doc || doc->abi != FX_HUD_ABI)
        return;
    doc->count = 0u;
    doc->focused_id = 0u;
    clear_gesture(doc);
    ++doc->layout_revision;
    ++doc->revision;
}

void fx_hud_set_background(FxHudDocument *doc, int enabled, uint32_t rgb) {
    if (!doc || doc->abi != FX_HUD_ABI)
        return;
    doc->clear_enabled = enabled ? 1u : 0u;
    doc->clear_rgb = rgb & 0xffffffu;
    ++doc->revision;
}

FxResult fx_hud_upsert(FxHudDocument *doc, const FxHudWidget *widget) {
    if (!doc || doc->abi != FX_HUD_ABI || !widget || !widget->id ||
        widget->kind < FX_HUD_RECT || widget->kind > FX_HUD_BUTTON ||
        widget->layer >= FX_HUD_MAX_LAYERS)
        return FX_ARGUMENT;
    if (widget->kind == FX_HUD_HISTOGRAM && widget->max_value > FX_HUD_BINS_MAX)
        return FX_BOUNDS;
    int idx = find_widget(doc, widget->id);
    int layout_changed = 0;
    if (idx < 0) {
        if (doc->count >= FX_HUD_MAX_WIDGETS)
            return FX_BUDGET;
        idx = (int)(doc->count++);
        layout_changed = 1;
    } else {
        const FxHudWidget *prev = &doc->widgets[idx];
        if (prev->kind != widget->kind || prev->layer != widget->layer ||
            prev->x != widget->x || prev->y != widget->y ||
            prev->w != widget->w || prev->h != widget->h ||
            prev->flags != widget->flags)
            layout_changed = 1;
    }
    doc->widgets[idx] = *widget;
    {
        uint32_t nul_at = FX_HUD_LABEL_MAX - 1u;
        for (uint32_t i = 0u; i + 1u < FX_HUD_LABEL_MAX; ++i) {
            if (doc->widgets[idx].label[i] == '\0') {
                nul_at = i;
                break;
            }
        }
        /* Keep the longest valid UTF-8 prefix without stripping valid bytes
         * that precede an orphan continuation byte (e.g. "a\x80" -> "a"). */
        uint32_t end = 0u;
        while (end < nul_at) {
            uint8_t fb = (uint8_t)doc->widgets[idx].label[end];
            if (fb < 0x80u) {
                ++end;
                continue;
            }
            uint32_t want = (fb >= 0xf0u && fb <= 0xf4u) ? 4u :
                            (fb >= 0xe0u && fb <= 0xefu) ? 3u :
                            (fb >= 0xc2u && fb <= 0xdfu) ? 2u : 0u;
            if (!want || want > nul_at - end)
                break;
            int ok = 1;
            uint32_t cp = fb & (want == 2u ? 0x1fu : want == 3u ? 0x0fu : 0x07u);
            for (uint32_t k = 1u; k < want; ++k) {
                uint8_t cb = (uint8_t)doc->widgets[idx].label[end + k];
                if ((cb & 0xc0u) != 0x80u) {
                    ok = 0;
                    break;
                }
                cp = (cp << 6) | (cb & 0x3fu);
            }
            uint32_t min_cp = (want == 2u) ? 0x80u : (want == 3u) ? 0x800u : 0x10000u;
            if (!ok || cp < min_cp || cp > 0x10ffffu || (cp >= 0xd800u && cp <= 0xdfffu))
                break;
            end += want;
        }
        doc->widgets[idx].label[end] = '\0';
    }
    if (layout_changed) {
        ++doc->layout_revision;
        reconcile_active_targets(doc);
    }
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_remove(FxHudDocument *doc, uint32_t id) {
    if (!doc || doc->abi != FX_HUD_ABI || !id)
        return FX_ARGUMENT;
    int idx = find_widget(doc, id);
    if (idx < 0)
        return FX_EMPTY;
    for (uint32_t i = (uint32_t)idx; i + 1u < doc->count; ++i)
        doc->widgets[i] = doc->widgets[i + 1u];
    --doc->count;
    ++doc->layout_revision;
    reconcile_active_targets(doc);
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_set_visible(FxHudDocument *doc, uint32_t id, int visible) {
    if (!doc || doc->abi != FX_HUD_ABI || !id)
        return FX_ARGUMENT;
    int idx = find_widget(doc, id);
    if (idx < 0)
        return FX_EMPTY;
    uint32_t before = doc->widgets[idx].flags;
    if (visible)
        doc->widgets[idx].flags |= FX_HUD_FLAG_VISIBLE;
    else
        doc->widgets[idx].flags &= ~(uint32_t)FX_HUD_FLAG_VISIBLE;
    if (doc->widgets[idx].flags != before) {
        ++doc->layout_revision;
        reconcile_active_targets(doc);
    }
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_set_focus(FxHudDocument *doc, uint32_t id) {
    if (!doc || doc->abi != FX_HUD_ABI)
        return FX_ARGUMENT;
    if (!id) {
        doc->focused_id = 0u;
        ++doc->revision;
        return FX_OK;
    }
    int idx = find_widget(doc, id);
    if (idx < 0)
        return FX_EMPTY;
    if (!widget_focusable(doc, (uint32_t)idx))
        return FX_STATE;
    doc->focused_id = id;
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_compile_ex(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *count_out,
                           uint8_t *data_buf, uint32_t data_capacity, uint32_t *data_bytes_out) {
    if (!doc || doc->abi != FX_HUD_ABI || !out || !count_out)
        return FX_ARGUMENT;
    if (data_buf && !data_bytes_out)
        return FX_ARGUMENT;
    uint32_t used = 0u;
    uint32_t data_used = data_bytes_out ? *data_bytes_out : 0u;
    if (data_buf && data_used > data_capacity)
        return FX_BOUNDS;
    {
        FxSceneCommand clr = doc->clear_enabled
                                 ? (FxSceneCommand){FX_SCENE_CLEAR, 0u, 0u, 0u, 0u, doc->clear_rgb & 0xffffffu}
                                 : (FxSceneCommand){FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u};
        if (!emit(out, capacity, &used, clr))
            return FX_BOUNDS;
    }
    for (uint32_t layer = 0u; layer < FX_HUD_MAX_LAYERS; ++layer) {
        for (uint32_t i = 0u; i < doc->count; ++i) {
            const FxHudWidget *w = &doc->widgets[i];
            if (w->layer != layer || !(w->flags & FX_HUD_FLAG_VISIBLE))
                continue;
            int focused = (w->id == doc->focused_id);
            int pressed = (w->id == doc->pressed_id);
            if (w->kind == FX_HUD_RECT) {
                if ((w->flags & FX_HUD_FLAG_FILLED) &&
                    !emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->bg_rgb))
                    return FX_BOUNDS;
                if (w->border_px &&
                    !emit_border(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->border_px, w->fg_rgb))
                    return FX_BOUNDS;
            } else if (w->kind == FX_HUD_LABEL) {
                if ((w->flags & FX_HUD_FLAG_FILLED) &&
                    !emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->bg_rgb))
                    return FX_BOUNDS;
                if (!emit_label_ex(doc, out, capacity, &used, data_buf, data_capacity, &data_used,
                                   w->x, w->y, w->w, w->h, w->scale, w->fg_rgb, w->label))
                    return FX_BOUNDS;
            } else if (w->kind == FX_HUD_BAR) {
                if (!emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->bg_rgb))
                    return FX_BOUNDS;
                if (w->w && w->h) {
                    uint32_t denom = w->max_value ? w->max_value : 100u;
                    uint32_t val = (w->value > denom) ? denom : w->value;
                    if (w->flags & FX_HUD_FLAG_VERTICAL) {
                        uint32_t fh = (uint32_t)(((uint64_t)w->h * val) / denom);
                        if (fh && !emit_rect_clipped(doc, out, capacity, &used, w->x, (uint32_t)w->y + w->h - fh, w->w, fh, w->fg_rgb))
                            return FX_BOUNDS;
                        if (w->peak_value) {
                            uint32_t pv = (w->peak_value > denom) ? denom : w->peak_value;
                            uint32_t ph = (uint32_t)(((uint64_t)w->h * pv) / denom);
                            uint32_t line_h = w->h < 2u ? w->h : 2u;
                            uint32_t py = ph ? ((uint32_t)w->y + w->h - ph) : ((uint32_t)w->y + w->h - line_h);
                            if (py + line_h > (uint32_t)w->y + w->h)
                                py = (uint32_t)w->y + w->h - line_h;
                            if (!emit_rect_clipped(doc, out, capacity, &used, w->x, py, w->w, line_h, w->focus_rgb))
                                return FX_BOUNDS;
                        }
                    } else {
                        uint32_t fw = (uint32_t)(((uint64_t)w->w * val) / denom);
                        if (fw && !emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, fw, w->h, w->fg_rgb))
                            return FX_BOUNDS;
                        if (w->peak_value) {
                            uint32_t pv = (w->peak_value > denom) ? denom : w->peak_value;
                            uint32_t pw = (uint32_t)(((uint64_t)w->w * pv) / denom);
                            uint32_t line_w = w->w < 2u ? w->w : 2u;
                            uint32_t px = pw ? ((uint32_t)w->x + pw - 1u) : (uint32_t)w->x;
                            if (px + line_w > (uint32_t)w->x + w->w)
                                px = (uint32_t)w->x + w->w - line_w;
                            if (!emit_rect_clipped(doc, out, capacity, &used, px, w->y, line_w, w->h, w->focus_rgb))
                                return FX_BOUNDS;
                        }
                    }
                }
                if (w->border_px &&
                    !emit_border(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->border_px, w->focus_rgb))
                    return FX_BOUNDS;
            } else if (w->kind == FX_HUD_HISTOGRAM) {
                if ((w->flags & FX_HUD_FLAG_FILLED) &&
                    !emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->bg_rgb))
                    return FX_BOUNDS;
                uint32_t bins = w->max_value;
                if (bins > FX_HUD_BINS_MAX)
                    bins = FX_HUD_BINS_MAX;
                if (bins && w->w && w->h) {
                    for (uint32_t b = 0u; b < bins; ++b) {
                        uint32_t x0 = (uint32_t)w->x + (uint32_t)(((uint64_t)w->w * b) / bins);
                        uint32_t x1 = (uint32_t)w->x + (uint32_t)(((uint64_t)w->w * (b + 1u)) / bins);
                        uint32_t bw = (x1 > x0) ? (x1 - x0) : 1u;
                        uint32_t bh = (uint32_t)(((uint64_t)w->h * w->bins[b]) / 255u);
                        if (bh && !emit_rect_clipped(doc, out, capacity, &used, x0, (uint32_t)w->y + w->h - bh, bw, bh, w->fg_rgb))
                            return FX_BOUNDS;
                    }
                }
                if (w->border_px &&
                    !emit_border(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->border_px, w->focus_rgb))
                    return FX_BOUNDS;
            } else if (w->kind == FX_HUD_IMAGE) {
                if (w->w && w->h && w->x < doc->width && w->y < doc->height) {
                    uint32_t cw = (w->w > doc->width - w->x) ? (doc->width - w->x) : w->w;
                    uint32_t ch = (w->h > doc->height - w->y) ? (doc->height - w->y) : w->h;
                    if (cw && ch) {
                        FxSceneCommand img = {FX_SCENE_IMAGE, w->x, w->y, (uint16_t)cw, ch, w->value};
                        if (!emit(out, capacity, &used, img))
                            return FX_BOUNDS;
                    }
                }
            } else if (w->kind == FX_HUD_BUTTON) {
                uint32_t fill = pressed ? w->focus_rgb : w->bg_rgb;
                uint32_t bcol = (focused || pressed) ? w->focus_rgb : w->fg_rgb;
                uint32_t bpx = w->border_px ? w->border_px : 2u;
                if (!emit_rect_clipped(doc, out, capacity, &used, w->x, w->y, w->w, w->h, fill))
                    return FX_BOUNDS;
                if (!emit_border(doc, out, capacity, &used, w->x, w->y, w->w, w->h, bpx, bcol))
                    return FX_BOUNDS;
                uint32_t inset = bpx + 2u;
                if (w->w > inset + bpx && w->h > inset + bpx) {
                    if (!emit_label_ex(doc, out, capacity, &used, data_buf, data_capacity, &data_used,
                                       (uint32_t)w->x + inset, (uint32_t)w->y + inset,
                                       w->w - inset - bpx, w->h - inset - bpx, w->scale, w->fg_rgb, w->label))
                        return FX_BOUNDS;
                }
            }
        }
    }
    *count_out = used;
    if (data_bytes_out)
        *data_bytes_out = data_used;
    return FX_OK;
}

FxResult fx_hud_compile(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *count_out) {
    return fx_hud_compile_ex(doc, out, capacity, count_out, 0, 0u, 0);
}

static uint32_t hit_test_topmost(const FxHudDocument *doc, uint16_t x, uint16_t y) {
    if (x >= doc->width || y >= doc->height)
        return 0u;
    for (int layer = (int)FX_HUD_MAX_LAYERS - 1; layer >= 0; --layer) {
        for (int i = (int)doc->count - 1; i >= 0; --i) {
            const FxHudWidget *w = &doc->widgets[i];
            if ((int)w->layer != layer || !(w->flags & FX_HUD_FLAG_VISIBLE))
                continue;
            uint32_t x0, y0, x1, y1;
            if (!widget_clipped_rect(doc, w, &x0, &y0, &x1, &y1))
                continue;
            if ((uint32_t)x >= x0 && (uint32_t)y >= y0 &&
                (uint32_t)x < x1 && (uint32_t)y < y1) {
                if (widget_interactive(w))
                    return w->id;
                if (widget_opaque(w))
                    return 0u;
            }
        }
    }
    return 0u;
}

static uint32_t step_focus(const FxHudDocument *doc, int dir) {
    uint32_t ids[FX_HUD_MAX_WIDGETS];
    uint32_t n = 0u;
    int cur_pos = -1;
    for (uint32_t layer = 0u; layer < FX_HUD_MAX_LAYERS; ++layer) {
        for (uint32_t i = 0u; i < doc->count; ++i) {
            const FxHudWidget *w = &doc->widgets[i];
            if (w->layer == layer && widget_focusable(doc, i)) {
                if (w->id == doc->focused_id)
                    cur_pos = (int)n;
                ids[n++] = w->id;
            }
        }
    }
    if (!n)
        return 0u;
    if (cur_pos < 0)
        return (dir >= 0) ? ids[0] : ids[n - 1u];
    uint32_t next = (dir >= 0) ? (((uint32_t)cur_pos + 1u) % n) : (((uint32_t)cur_pos + n - 1u) % n);
    return ids[next];
}

FxResult fx_hud_handle_input(FxHudDocument *doc, const FxHudInput *input, FxHudAction *action_out) {
    if (!doc || doc->abi != FX_HUD_ABI || !input || !action_out)
        return FX_ARGUMENT;
    memset(action_out, 0, sizeof(*action_out));
    action_out->revision = doc->revision;

    if (input->kind == FX_HUD_INPUT_TOUCH_CANCEL) {
        uint32_t was_pressed = doc->pressed_id;
        uint32_t saved_grev = doc->gesture_revision;
        uint32_t saved_glay = doc->gesture_layout;
        int rev_ok = !input->revision || input->revision == doc->revision ||
                     (was_pressed && doc->layout_revision == saved_glay && input->revision == saved_grev);
        if (was_pressed) {
            clear_gesture(doc);
            ++doc->revision;
            action_out->revision = doc->revision;
        }
        return rev_ok ? FX_OK : FX_STALE;
    }

    if (input->kind == FX_HUD_INPUT_TOUCH_UP) {
        uint32_t was_pressed = doc->pressed_id;
        uint32_t saved_grev = doc->gesture_revision;
        uint32_t saved_glay = doc->gesture_layout;
        int layout_intact = was_pressed && (doc->layout_revision == saved_glay);
        int rev_ok = 1;
        if (input->revision) {
            if (was_pressed)
                rev_ok = layout_intact &&
                         (input->revision == doc->revision || input->revision == saved_grev);
            else
                rev_ok = (input->revision == doc->revision);
        }
        if (!rev_ok) {
            /* Always release any in-flight pressed state on stale TOUCH_UP so
             * interactive buttons cannot get stuck pressed (HUD-03). */
            if (was_pressed) {
                clear_gesture(doc);
                ++doc->revision;
                action_out->revision = doc->revision;
            }
            return FX_STALE;
        }
        uint32_t hit = hit_test_topmost(doc, input->x, input->y);
        clear_gesture(doc);
        if (was_pressed) {
            ++doc->revision;
            action_out->revision = doc->revision;
        }
        if (layout_intact && hit == was_pressed) {
            action_out->kind = FX_HUD_ACTION_ACTIVATE;
            action_out->widget_id = hit;
            action_out->revision = doc->revision;
        }
        return FX_OK;
    }

    if (input->revision && input->revision != doc->revision)
        return FX_STALE;

    if (input->kind == FX_HUD_INPUT_TOUCH_DOWN) {
        uint32_t was_pressed = doc->pressed_id;
        uint32_t hit = hit_test_topmost(doc, input->x, input->y);
        if (hit) {
            doc->pressed_id = hit;
            doc->focused_id = hit;
            doc->gesture_revision = input->revision ? input->revision : doc->revision;
            doc->gesture_layout = doc->layout_revision;
            ++doc->revision;
            action_out->kind = FX_HUD_ACTION_FOCUS;
            action_out->widget_id = hit;
            action_out->revision = doc->revision;
        } else {
            clear_gesture(doc);
            if (was_pressed) {
                ++doc->revision;
                action_out->revision = doc->revision;
            }
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_KEY_NEXT || input->kind == FX_HUD_INPUT_KEY_PREV) {
        uint32_t next = step_focus(doc, input->kind == FX_HUD_INPUT_KEY_NEXT ? 1 : -1);
        if (next) {
            doc->focused_id = next;
            ++doc->revision;
            action_out->kind = FX_HUD_ACTION_FOCUS;
            action_out->widget_id = next;
            action_out->revision = doc->revision;
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_DIAL_STEP) {
        if (!doc->focused_id)
            return FX_OK;
        int idx = find_widget(doc, doc->focused_id);
        if (idx >= 0 && widget_focusable(doc, (uint32_t)idx)) {
            action_out->kind = FX_HUD_ACTION_DIAL;
            action_out->widget_id = doc->focused_id;
            action_out->delta = input->delta;
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_KEY_ACTIVATE) {
        if (!doc->focused_id)
            return FX_OK;
        int idx = find_widget(doc, doc->focused_id);
        if (idx >= 0 && widget_focusable(doc, (uint32_t)idx)) {
            action_out->kind = FX_HUD_ACTION_ACTIVATE;
            action_out->widget_id = doc->focused_id;
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_KEY_DISMISS) {
        if (doc->pressed_id) {
            clear_gesture(doc);
            ++doc->revision;
            action_out->revision = doc->revision;
        }
        action_out->kind = FX_HUD_ACTION_DISMISS;
        return FX_OK;
    }
    return FX_ARGUMENT;
}
