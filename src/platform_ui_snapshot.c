#include "internal/platform_internal.h"

FxResult fx_ui_page_index(FxPlatformOwner *s, uint32_t id, uint32_t *index) {
    if (!s || !index || !id) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult result = FX_CAPABILITY;
    uint32_t i = fxi_ui_control_index(s, id);
    if (i != UINT32_MAX) {
        const FxUiControl *c = fxi_ui_control_at(s, i);
        if (c->flags & FX_UI_RETIRED) result = FX_STALE;
        else if (c->kind == FX_UI_PAGE && (c->flags & FX_UI_VISIBLE)) {
            *index = i;
            result = FX_OK;
        }
    }
    fxi_ui_unlock(s);
    return result;
}
FxResult fx_ui_page_slot(FxPlatformOwner *s, uint32_t id, uint32_t *slot) {
    if (!s || !slot || !id) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxUiControl *c = fxi_ui_control(s, id);
    FxResult r = FX_CAPABILITY;
    if (c && c->kind == FX_UI_PAGE && (c->flags & FX_UI_VISIBLE)) {
        *slot = (c->flags & FX_UI_ROOT) ? 0u : fxi_ui_control_index(s, c->id) + 1u;
        r = FX_OK;
    }
    if (!c && fxi_ui_control_any(s, id)) r = FX_STALE;
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_retired_parent_slot(FxPlatformOwner *s, uint32_t id, uint32_t *slot) {
    if (!s || !slot) return FX_ARGUMENT;
    if (!id) return FX_EMPTY;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    FxUiControl *c = fxi_ui_control_any(s, id);
    FxResult r = FX_EMPTY;
    if (c && (c->flags & FX_UI_RETIRED)) {
        r = FX_INTEGRITY;
        for (uint32_t i = 0; i <= ui->control_count; ++i) {
            if (!c->parent) {
                *slot = UINT32_MAX;
                r = FX_OK;
                break;
            }
            c = fxi_ui_control_any(s, c->parent);
            if (!c || c->kind != FX_UI_PAGE) break;
            if (!(c->flags & FX_UI_RETIRED)) {
                *slot = (c->flags & FX_UI_ROOT) ? 0u : fxi_ui_control_index(s, c->id) + 1u;
                r = FX_OK;
                break;
            }
        }
    }
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_presence(FxPlatformOwner *s, uint32_t *count, int *visible) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !count || !visible) return FX_ARGUMENT;
    uint32_t summary = atomic_load_explicit(&ui->ui_presence, memory_order_acquire);
    *count = summary & UINT32_C(0x7fffffff);
    *visible = (summary >> 31) != 0u;
    return FX_OK;
}
FxResult fx_ui_snapshot_range(FxPlatformOwner *s, uint32_t first, FxUiControl *out, uint32_t capacity,
                              uint32_t *count, uint32_t *total, uint32_t *revision,
                              uint32_t *versions, uint32_t *order) {
    if (!s || !count || !total || !revision || (capacity && !out)) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (first > ui->control_count) {
        fxi_ui_unlock(s);
        return FX_BOUNDS;
    }
    uint32_t n = ui->control_count - first;
    if (n > capacity) n = capacity;
    for (uint32_t i = 0u; i < n; ++i) {
        uint32_t index = first + i;
        out[i] = *fxi_ui_control_at(s, index);
        if (versions) versions[i] = *fxi_ui_control_revision(s, index);
        if (order) order[i] = fxi_ui_control_order(s, index);
    }
    *count = n;
    *total = ui->control_count;
    *revision = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
FxResult fx_ui_snapshot(FxPlatformOwner *s, FxUiControl *out, uint32_t capacity, uint32_t *count,
                        uint32_t *revision) {
    return fx_ui_snapshot_versioned(s, out, capacity, count, revision, 0);
}
FxResult fx_ui_project_page(FxPlatformOwner *s, uint32_t parent, uint32_t first, FxUiControl *parent_copy,
                            FxUiControl *out, uint32_t capacity, uint32_t *count, uint32_t *total,
                            uint32_t *revision, uint32_t *versions, uint8_t *order) {
    if (!s || !parent_copy || !count || !total || !revision || capacity > FX_UI_CONTROLS || (capacity && !out))
        return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    FxUiControl *p = 0;
    if (parent) {
        p = fxi_ui_control(s, parent);
        if (!p) {
            FxResult result = fxi_ui_absent_control(s, parent);
            fxi_ui_unlock(s);
            return result;
        }
        if (p->kind != FX_UI_PAGE) {
            fxi_ui_unlock(s);
            return FX_ARGUMENT;
        }
    } else {
        for (uint32_t i = 0u; i < ui->control_count; ++i) {
            FxUiControl *at = fxi_ui_control_at(s, i);
            if ((at->flags & (FX_UI_ROOT | FX_UI_RETIRED)) == FX_UI_ROOT) {
                p = at;
                parent = at->id;
                break;
            }
        }
    }
    uint32_t selected[FX_UI_CONTROLS], display[FX_UI_CONTROLS], n = 0u, all = 0u;
    for (uint32_t i = 0u; i < ui->control_count; ++i) {
        uint32_t slot = fxi_ui_control_order(s, i);
        if (slot >= ui->control_count) {
            fxi_ui_unlock(s);
            return FX_INTEGRITY;
        }
        const FxUiControl *c = fxi_ui_control_at(s, slot);
        if (c->parent != parent || (c->flags & (FX_UI_VISIBLE | FX_UI_RETIRED)) != FX_UI_VISIBLE) continue;
        if (all++ >= first && n < capacity) {
            selected[n] = display[n] = slot;
            ++n;
        }
    }
    for (uint32_t i = 1u; i < n; ++i) {
        uint32_t slot = selected[i], j = i;
        while (j && selected[j - 1u] > slot) {
            selected[j] = selected[j - 1u];
            --j;
        }
        selected[j] = slot;
    }
    FxUiControl wrapper = {.abi = 1u, .bytes = sizeof(wrapper), .kind = FX_UI_PAGE,
        .flags = FX_UI_ROOT | (all ? FX_UI_VISIBLE : 0u)};
    *parent_copy = p ? *p : wrapper;
    for (uint32_t i = 0u; i < n; ++i) {
        out[i] = *fxi_ui_control_at(s, selected[i]);
        if (versions) versions[i] = *fxi_ui_control_revision(s, selected[i]);
        if (order) {
            uint32_t j = 0u;
            while (j < n && selected[j] != display[i]) ++j;
            order[i] = (uint8_t)j;
        }
    }
    *count = n;
    *total = all;
    *revision = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
FxResult fx_ui_snapshot_selected(FxPlatformOwner *s, const FxUiControl *selected, uint32_t count,
                                 FxUiControl *out, uint32_t *versions, uint32_t *revision) {
    if (!s || !selected || !out || !versions || !revision || count > FX_UI_CONTROLS) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t index = selected[i].id ? fxi_ui_control_index(s, selected[i].id) : UINT32_MAX;
        if (selected[i].id && index == UINT32_MAX) {
            fxi_ui_unlock(s);
            return FX_INTEGRITY;
        }
        out[i] = selected[i].id ? *fxi_ui_control_at(s, index) : selected[i];
        versions[i] = selected[i].id ? *fxi_ui_control_revision(s, index) : s->revision;
    }
    *revision = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
FxResult fx_ui_snapshot_versioned(FxPlatformOwner *s, FxUiControl *out, uint32_t capacity, uint32_t *count,
                                  uint32_t *revision, uint32_t control_revisions[FX_UI_CONTROLS]) {
    return fx_ui_snapshot_layout(s, out, capacity, count, revision, control_revisions, 0);
}
FxResult fx_ui_snapshot_layout(FxPlatformOwner *s, FxUiControl *out, uint32_t capacity, uint32_t *count,
                               uint32_t *revision, uint32_t control_revisions[FX_UI_CONTROLS],
                               uint8_t order[FX_UI_CONTROLS]) {
    if (!s || !out || !count || !revision) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (capacity < ui->control_count) {
        fxi_ui_unlock(s);
        return FX_BOUNDS;
    }
    /* The byte-order compatibility API cannot encode wide slot indices. */
    if (order && ui->control_count > 256u) {
        fxi_ui_unlock(s);
        return FX_BOUNDS;
    }
    for (uint32_t i = 0u; i < ui->control_count; ++i) {
        out[i] = *fxi_ui_control_at(s, i);
        if (control_revisions) control_revisions[i] = *fxi_ui_control_revision(s, i);
        if (order) order[i] = (uint8_t)fxi_ui_control_order(s, i);
    }
    *count = ui->control_count;
    *revision = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
FxResult fx_ui_snapshot_layout_u16(FxPlatformOwner *s, FxUiControl *out, uint32_t capacity, uint32_t *count,
                                   uint32_t *revision, uint32_t *control_revisions, uint16_t *order) {
    if (!s || !out || !count || !revision) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (capacity < ui->control_count) {
        fxi_ui_unlock(s);
        return FX_BOUNDS;
    }
    if (order && ui->control_count > 65535u) {
        fxi_ui_unlock(s);
        return FX_BOUNDS;
    }
    for (uint32_t i = 0u; i < ui->control_count; ++i) {
        out[i] = *fxi_ui_control_at(s, i);
        if (control_revisions) control_revisions[i] = *fxi_ui_control_revision(s, i);
        if (order) order[i] = (uint16_t)fxi_ui_control_order(s, i);
    }
    *count = ui->control_count;
    *revision = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
static void fill_control_v2(const FxPlatformOwner *s, uint32_t slot, FxUiControlV2 *out) {
    const FxUiControl *c = fxi_ui_control_at(s, slot);
    const FxUiControlExt *ext = fxi_ui_control_ext_const(s, slot);
    memset(out, 0, sizeof(*out));
    out->abi = 2u;
    out->bytes = (uint32_t)sizeof(*out);
    out->id = c->id;
    out->parent = c->parent;
    out->kind = c->kind;
    out->flags = c->flags;
    out->value = c->value;
    out->option_count = c->option_count;
    if (ext && ext->has_label)
        fxi_ui_utf8_copy_safe(out->label, sizeof(out->label), ext->label, sizeof(ext->label));
    else
        fxi_ui_utf8_copy_safe(out->label, sizeof(out->label), c->label, sizeof(c->label));
    if (ext && ext->has_text)
        fxi_ui_utf8_copy_safe(out->text, sizeof(out->text), ext->text, sizeof(ext->text));
    else
        fxi_ui_utf8_copy_safe(out->text, sizeof(out->text), c->text, sizeof(c->text));
    uint32_t n = c->option_count < FX_UI_OPTIONS ? c->option_count : FX_UI_OPTIONS;
    for (uint32_t i = 0u; i < n; ++i) {
        if (ext && (ext->option_mask & (1u << i)))
            fxi_ui_utf8_copy_safe(out->options[i], FX_UI_OPTION_TEXT_V2, ext->options[i], FX_UI_TEXT_V2);
        else
            fxi_ui_utf8_copy_safe(out->options[i], FX_UI_OPTION_TEXT_V2, c->options[i], 32u);
    }
}
FxResult fxi_ui_get(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || !q->arg[1] || q->arg[1] > UINT32_MAX || (q->arg[2] != 0u && q->arg[2] != 2u) || q->arg[3])
        return FX_ARGUMENT;
    FxUiControl *c = fxi_ui_control(s, (uint32_t)q->arg[1]);
    if (!c) return fxi_ui_absent_control(s, (uint32_t)q->arg[1]);
    uint32_t slot = fxi_ui_control_index(s, c->id);
    if (q->arg[2] == 2u) {
        FxUiControlV2 v2;
        fill_control_v2(s, slot, &v2);
        memcpy(a->data, &v2, sizeof(v2));
        a->bytes = sizeof(v2);
    } else {
        memcpy(a->data, c, sizeof(*c));
        a->bytes = sizeof(*c);
    }
    a->value[0] = *fxi_ui_control_revision(s, slot);
    a->value[1] = s->revision;
    a->value[2] = fxi_owner_ui(s)->event_serial;
    return FX_OK;
}
FxResult fxi_ui_get_label_text_locked(FxPlatformOwner *s, uint32_t id,
                                      char label[FX_UI_TEXT_V2], char text_out[FX_UI_TEXT_V2]) {
    if (!s || !id || (!label && !text_out)) return FX_ARGUMENT;
    uint32_t idx = fxi_ui_control_index(s, id);
    if (idx == UINT32_MAX) return FX_EMPTY;
    const FxUiControl *c = fxi_ui_control_at(s, idx);
    const FxUiControlExt *ext = fxi_ui_control_ext_const(s, idx);
    if (label) {
        if (ext && ext->has_label) fxi_ui_utf8_copy_safe(label, FX_UI_TEXT_V2, ext->label, FX_UI_TEXT_V2);
        else fxi_ui_utf8_copy_safe(label, FX_UI_TEXT_V2, c->label, sizeof(c->label));
    }
    if (text_out) {
        if (ext && ext->has_text) fxi_ui_utf8_copy_safe(text_out, FX_UI_TEXT_V2, ext->text, FX_UI_TEXT_V2);
        else fxi_ui_utf8_copy_safe(text_out, FX_UI_TEXT_V2, c->text, sizeof(c->text));
    }
    return FX_OK;
}
FxResult fxi_ui_get_option_text_locked(FxPlatformOwner *s, uint32_t id, uint32_t index,
                                       char out[FX_UI_TEXT_V2]) {
    if (!s || !id || !out || index >= FX_UI_MAX_OPTIONS) return FX_ARGUMENT;
    uint32_t idx = fxi_ui_control_index(s, id);
    if (idx == UINT32_MAX) return FX_EMPTY;
    const FxUiControl *c = fxi_ui_control_at(s, idx);
    if (c->kind != FX_UI_CHOICE || index >= c->option_count) return FX_BOUNDS;
    const FxUiControlExt *ext = fxi_ui_control_ext_const(s, idx);
    if (ext && (ext->option_mask & (1u << index)))
        fxi_ui_utf8_copy_safe(out, FX_UI_TEXT_V2, ext->options[index], FX_UI_TEXT_V2);
    else if (index < FX_UI_OPTIONS)
        fxi_ui_utf8_copy_safe(out, FX_UI_TEXT_V2, c->options[index], 32u);
    else
        out[0] = '\0';
    return FX_OK;
}
FxResult fx_ui_get_label_text(FxPlatformOwner *s, uint32_t id,
                              char label[FX_UI_TEXT_V2], char text_out[FX_UI_TEXT_V2]) {
    if (!s || !id || (!label && !text_out)) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = fxi_ui_get_label_text_locked(s, id, label, text_out);
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_get_option_text(FxPlatformOwner *s, uint32_t id, uint32_t index, char out[FX_UI_TEXT_V2]) {
    if (!s || !id || !out || index >= FX_UI_MAX_OPTIONS) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = fxi_ui_get_option_text_locked(s, id, index, out);
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_get_control_v2(FxPlatformOwner *s, uint32_t id, FxUiControlV2 *out) {
    if (!s || !id || !out) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    uint32_t idx = fxi_ui_control_index(s, id);
    if (idx == UINT32_MAX) {
        fxi_ui_unlock(s);
        return FX_EMPTY;
    }
    fill_control_v2(s, idx, out);
    fxi_ui_unlock(s);
    return FX_OK;
}
