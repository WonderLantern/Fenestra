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

static int emit_label(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *used,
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
    if (glyph_h > avail_h)
        return 1;
    uint32_t col = 0u;
    for (uint32_t i = 0u; i < FX_HUD_LABEL_MAX && text[i]; ++i) {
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
    return FX_OK;
}

void fx_hud_clear(FxHudDocument *doc) {
    if (!doc || doc->abi != FX_HUD_ABI)
        return;
    doc->count = 0u;
    doc->focused_id = 0u;
    doc->pressed_id = 0u;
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
    if (idx < 0) {
        if (doc->count >= FX_HUD_MAX_WIDGETS)
            return FX_BUDGET;
        idx = (int)(doc->count++);
    }
    doc->widgets[idx] = *widget;
    doc->widgets[idx].label[FX_HUD_LABEL_MAX - 1u] = '\0';
    if (!widget_interactive(&doc->widgets[idx])) {
        if (doc->focused_id == widget->id)
            doc->focused_id = 0u;
        if (doc->pressed_id == widget->id)
            doc->pressed_id = 0u;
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
    if (doc->focused_id == id)
        doc->focused_id = 0u;
    if (doc->pressed_id == id)
        doc->pressed_id = 0u;
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_set_visible(FxHudDocument *doc, uint32_t id, int visible) {
    if (!doc || doc->abi != FX_HUD_ABI || !id)
        return FX_ARGUMENT;
    int idx = find_widget(doc, id);
    if (idx < 0)
        return FX_EMPTY;
    if (visible)
        doc->widgets[idx].flags |= FX_HUD_FLAG_VISIBLE;
    else {
        doc->widgets[idx].flags &= ~(uint32_t)FX_HUD_FLAG_VISIBLE;
        if (doc->focused_id == id)
            doc->focused_id = 0u;
        if (doc->pressed_id == id)
            doc->pressed_id = 0u;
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
    if (!widget_interactive(&doc->widgets[idx]))
        return FX_STATE;
    doc->focused_id = id;
    ++doc->revision;
    return FX_OK;
}

FxResult fx_hud_compile(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *count_out) {
    if (!doc || doc->abi != FX_HUD_ABI || !out || !count_out)
        return FX_ARGUMENT;
    uint32_t used = 0u;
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
                if (!emit_label(doc, out, capacity, &used, w->x, w->y, w->w, w->h, w->scale, w->fg_rgb, w->label))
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
                    if (!emit_label(doc, out, capacity, &used, (uint32_t)w->x + inset, (uint32_t)w->y + inset,
                                    w->w - inset - bpx, w->h - inset - bpx, w->scale, w->fg_rgb, w->label))
                        return FX_BOUNDS;
                }
            }
        }
    }
    *count_out = used;
    return FX_OK;
}

static int widget_opaque(const FxHudWidget *w) {
    if (!(w->flags & FX_HUD_FLAG_VISIBLE))
        return 0;
    if (w->kind == FX_HUD_BUTTON || w->kind == FX_HUD_BAR || w->kind == FX_HUD_IMAGE)
        return 1;
    return (w->flags & FX_HUD_FLAG_FILLED) != 0u;
}

static uint32_t hit_test_topmost(const FxHudDocument *doc, uint16_t x, uint16_t y) {
    for (int layer = (int)FX_HUD_MAX_LAYERS - 1; layer >= 0; --layer) {
        for (int i = (int)doc->count - 1; i >= 0; --i) {
            const FxHudWidget *w = &doc->widgets[i];
            if ((int)w->layer != layer || !(w->flags & FX_HUD_FLAG_VISIBLE))
                continue;
            if (x >= w->x && y >= w->y &&
                (uint32_t)x < (uint32_t)w->x + w->w &&
                (uint32_t)y < (uint32_t)w->y + w->h) {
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
            if (w->layer == layer && widget_interactive(w)) {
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
    if (input->revision && input->revision != doc->revision)
        return FX_STALE;
    action_out->revision = doc->revision;

    if (input->kind == FX_HUD_INPUT_TOUCH_DOWN) {
        uint32_t was_pressed = doc->pressed_id;
        uint32_t hit = hit_test_topmost(doc, input->x, input->y);
        doc->pressed_id = hit;
        if (hit) {
            doc->focused_id = hit;
            ++doc->revision;
            action_out->kind = FX_HUD_ACTION_FOCUS;
            action_out->widget_id = hit;
            action_out->revision = doc->revision;
        } else if (was_pressed) {
            ++doc->revision;
            action_out->revision = doc->revision;
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_TOUCH_UP) {
        uint32_t hit = hit_test_topmost(doc, input->x, input->y);
        uint32_t was_pressed = doc->pressed_id;
        doc->pressed_id = 0u;
        if (was_pressed)
            ++doc->revision;
        if (was_pressed && hit == was_pressed) {
            action_out->kind = FX_HUD_ACTION_ACTIVATE;
            action_out->widget_id = hit;
            action_out->revision = doc->revision;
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
        if (idx >= 0 && widget_interactive(&doc->widgets[idx])) {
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
        if (idx >= 0 && widget_interactive(&doc->widgets[idx])) {
            action_out->kind = FX_HUD_ACTION_ACTIVATE;
            action_out->widget_id = doc->focused_id;
        }
        return FX_OK;
    }
    if (input->kind == FX_HUD_INPUT_KEY_DISMISS) {
        if (doc->pressed_id) {
            doc->pressed_id = 0u;
            ++doc->revision;
            action_out->revision = doc->revision;
        }
        action_out->kind = FX_HUD_ACTION_DISMISS;
        return FX_OK;
    }
    return FX_ARGUMENT;
}
