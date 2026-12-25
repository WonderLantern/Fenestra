#include "internal/platform_internal.h"

/* Internal logical UI storage. All readers/writers hold owner->ui_lock.
 * Allocated control addresses and IDs never move or recycle. Only private
 * directory/hash arrays are replaced, after every allocation has succeeded.
 * Native descriptors use copied snapshots, never these private arrays. */
#define UI_CONTROL_CHUNK 16u

typedef struct {
    FxUiControl control;
    uint32_t revision, order, next;
    FxUiControlExt *ext;
} UiControlNode;
typedef struct { UiControlNode nodes[UI_CONTROL_CHUNK]; } UiControlBlock;
struct FxUiControlStore {
    FxIndexMemory memory;
    FxAllocationObserver observer;
    uint32_t used, peak, blocks, directory_capacity, bucket_count;
    UiControlBlock **directory;
    uint32_t *buckets;
    uint32_t inline_order[FX_UI_CONTROLS], inline_next[FX_UI_CONTROLS];
};

/* Read-only host observation of our stable control storage. Never consumed
 * by firmware runtime paths, and never exposes module-owned pointers. */
const uint32_t fx_ui_controls_metadata[15] = {0x46585543u, 2u, sizeof(FxOwnerUi),
    offsetof(FxOwnerUi, ui_controls), offsetof(FxOwnerUi, control_count),
    offsetof(FxOwnerUi, controls), sizeof(FxUiControl), FX_UI_CONTROLS, sizeof(FxUiControlStore),
    offsetof(FxUiControlStore, blocks), offsetof(FxUiControlStore, directory), UI_CONTROL_CHUNK,
    sizeof(UiControlNode), offsetof(UiControlNode, control), FX_UI_CONTROL_BUDGET};

static UiControlNode *ui_control_node(const FxPlatformOwner *s, uint32_t index) {
    index -= FX_UI_CONTROLS;
    return &fxi_owner_ui(s)->ui_controls->directory[index / UI_CONTROL_CHUNK]->nodes[index % UI_CONTROL_CHUNK];
}
FxUiControl *fxi_ui_control_at(const FxPlatformOwner *s, uint32_t index) {
    return index < FX_UI_CONTROLS ? (FxUiControl *)&fxi_owner_ui(s)->controls[index] : &ui_control_node(s, index)->control;
}
uint32_t *fxi_ui_control_revision(const FxPlatformOwner *s, uint32_t index) {
    return index < FX_UI_CONTROLS ? (uint32_t *)&fxi_owner_ui(s)->control_revisions[index] : &ui_control_node(s, index)->revision;
}
static FxUiControlExt **ui_control_ext_slot(FxPlatformOwner *s, uint32_t index) {
    return index < FX_UI_CONTROLS ? &fxi_owner_ui(s)->ui_inline_ext[index] : &ui_control_node(s, index)->ext;
}
const FxUiControlExt *fxi_ui_control_ext_const(const FxPlatformOwner *s, uint32_t index) {
    return index < FX_UI_CONTROLS ? fxi_owner_ui(s)->ui_inline_ext[index] : ui_control_node(s, index)->ext;
}
uint32_t fxi_ui_control_order(const FxPlatformOwner *s, uint32_t index) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui->ui_controls) return ui->ui_order[index];
    return index < FX_UI_CONTROLS ? ui->ui_controls->inline_order[index] : ui_control_node(s, index)->order;
}
static void ui_control_set_order(FxPlatformOwner *s, uint32_t index, uint32_t value) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (index < FX_UI_CONTROLS) {
        /* Compatibility shadow for old internal observation fixtures. Core
         * always reads the wide order after the first external block. */
        ui->ui_order[index] = (uint8_t)value;
        if (ui->ui_controls) ui->ui_controls->inline_order[index] = value;
    } else
        ui_control_node(s, index)->order = value;
}
static uint32_t *ui_control_next(FxPlatformOwner *s, uint32_t index) {
    return index < FX_UI_CONTROLS ? &fxi_owner_ui(s)->ui_controls->inline_next[index] : &ui_control_node(s, index)->next;
}
static uint32_t ui_control_hash(uint32_t x) {
    x ^= x >> 16;
    x *= UINT32_C(0x7feb352d);
    x ^= x >> 15;
    x *= UINT32_C(0x846ca68b);
    return x ^ (x >> 16);
}
uint32_t fxi_ui_control_index(FxPlatformOwner *s, uint32_t id) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui->ui_controls) {
        for (uint32_t i = 0u; i < ui->control_count; ++i)
            if (ui->controls[i].id == id) return i;
    } else {
        FxUiControlStore *store = ui->ui_controls;
        for (uint32_t at = store->buckets[ui_control_hash(id) & (store->bucket_count - 1u)]; at;) {
            uint32_t index = at - 1u;
            if (fxi_ui_control_at(s, index)->id == id) return index;
            at = *ui_control_next(s, index);
        }
    }
    return UINT32_MAX;
}
static void ui_control_insert(FxPlatformOwner *s, uint32_t index) {
    FxUiControlStore *store = fxi_owner_ui(s)->ui_controls;
    if (store) {
        uint32_t bucket = ui_control_hash(fxi_ui_control_at(s, index)->id) & (store->bucket_count - 1u);
        *ui_control_next(s, index) = store->buckets[bucket];
        store->buckets[bucket] = index + 1u;
    }
}
static void *ui_controls_allocate(FxPlatformOwner *s, FxUiControlStore *store, uint32_t bytes) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (store->used > ui->ui_control_budget || bytes > ui->ui_control_budget - store->used) return 0;
    void *p = store->memory.allocate(store->memory.context, bytes);
    if (p) {
        store->used += bytes;
        if (store->peak < store->used) store->peak = store->used;
        fx_allocation_observe(store->observer, bytes, FX_ALLOC_REQUESTED);
    }
    return p;
}
static void ui_controls_release(FxUiControlStore *store, void *p, uint32_t bytes, uint32_t published) {
    store->memory.release(store->memory.context, p);
    store->used -= bytes;
    fx_allocation_observe(store->observer, bytes, published ? FX_ALLOC_FREE_PUBLISHED : FX_ALLOC_FREE_PENDING);
}
static uint32_t ui_controls_slots(const FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    return FX_UI_CONTROLS + (ui->ui_controls ? ui->ui_controls->blocks * UI_CONTROL_CHUNK : 0u);
}
/* Normal worker only. Native input, focus, polling and retirement never
 * allocate. The simultaneous old/new index cost is included in the budget. */
static FxResult ui_controls_grow(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (ui->control_count < ui_controls_slots(s)) return FX_OK;
    FxUiControlStore *store = ui->ui_controls;
    uint32_t fresh = store == 0;
    if (fresh) {
        FxIndexMemory memory = ui->ui_control_memory;
        if (!memory.allocate || !memory.release) return FX_BUDGET;
        if (sizeof(*store) > ui->ui_control_budget) return FX_BUDGET;
        FxAllocationObserver observer = fx_platform_account_observer(s, "ui.controls");
        store = memory.allocate(memory.context, (uint32_t)sizeof(*store));
        if (!store) return FX_BUDGET;
        memset(store, 0, sizeof(*store));
        store->memory = memory;
        store->observer = observer;
        store->used = store->peak = (uint32_t)sizeof(*store);
        fx_allocation_observe(observer, (uint32_t)sizeof(*store), FX_ALLOC_REQUESTED);
        for (uint32_t i = 0u; i < FX_UI_CONTROLS; ++i) store->inline_order[i] = ui->ui_order[i];
    }
    uint32_t directory_capacity = store->directory_capacity, bucket_count = store->bucket_count;
    UiControlBlock **directory = store->directory;
    uint32_t *buckets = store->buckets;
    UiControlBlock *block = 0;
    FxResult result = FX_BUDGET;
    if (store->blocks == directory_capacity) {
        directory_capacity = directory_capacity ? directory_capacity * 2u : 4u;
        directory = ui_controls_allocate(s, store, directory_capacity * (uint32_t)sizeof(*directory));
        if (!directory) goto failed;
        memset(directory, 0, directory_capacity * sizeof(*directory));
        if (store->blocks) memcpy(directory, store->directory, store->blocks * sizeof(*directory));
    }
    uint32_t capacity = FX_UI_CONTROLS + (store->blocks + 1u) * UI_CONTROL_CHUNK;
    if (capacity > bucket_count / 2u) {
        bucket_count = bucket_count ? bucket_count * 2u : 64u;
        buckets = ui_controls_allocate(s, store, bucket_count * (uint32_t)sizeof(*buckets));
        if (!buckets) goto failed;
        memset(buckets, 0, bucket_count * sizeof(*buckets));
    }
    block = ui_controls_allocate(s, store, (uint32_t)sizeof(*block));
    if (!block) goto failed;
    memset(block, 0, sizeof(*block));
    if (atomic_load_explicit(&s->phase, memory_order_acquire) != FX_OWNER_RUNNING) {
        result = FX_STATE;
        goto failed;
    }
    /* No fallible operations below. Publish only complete private storage,
     * with ui_lock excluding every graph/snapshot/input reader. */
    if (fresh) {
        ui->ui_controls = store;
        fx_allocation_observe(store->observer, (uint32_t)sizeof(*store), FX_ALLOC_PUBLISHED);
    }
    directory[store->blocks] = block;
    fx_allocation_observe(store->observer, (uint32_t)sizeof(*block), FX_ALLOC_PUBLISHED);
    if (directory != store->directory) {
        if (store->directory)
            ui_controls_release(store, store->directory, store->directory_capacity * (uint32_t)sizeof(*directory), 1u);
        fx_allocation_observe(store->observer, directory_capacity * (uint32_t)sizeof(*directory), FX_ALLOC_PUBLISHED);
        store->directory = directory;
        store->directory_capacity = directory_capacity;
    }
    ++store->blocks;
    if (buckets != store->buckets) {
        uint32_t *old = store->buckets, old_count = store->bucket_count;
        store->buckets = buckets;
        store->bucket_count = bucket_count;
        for (uint32_t i = 0u; i < ui->control_count; ++i) ui_control_insert(s, i);
        fx_allocation_observe(store->observer, bucket_count * (uint32_t)sizeof(*buckets), FX_ALLOC_PUBLISHED);
        if (old) ui_controls_release(store, old, old_count * (uint32_t)sizeof(*old), 1u);
    }
    return FX_OK;
failed:
    if (block) ui_controls_release(store, block, (uint32_t)sizeof(*block), 0u);
    if (buckets && buckets != store->buckets)
        ui_controls_release(store, buckets, bucket_count * (uint32_t)sizeof(*buckets), 0u);
    if (directory && directory != store->directory)
        ui_controls_release(store, directory, directory_capacity * (uint32_t)sizeof(*directory), 0u);
    if (fresh) {
        FxIndexMemory memory = store->memory;
        FxAllocationObserver observer = store->observer;
        memory.release(memory.context, store);
        fx_allocation_observe(observer, (uint32_t)sizeof(*store), FX_ALLOC_FREE_PENDING);
    }
    return result;
}
static FxUiControlExt *ui_control_ext_ensure(FxPlatformOwner *s, uint32_t index) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    FxUiControlExt **slot = ui_control_ext_slot(s, index);
    if (*slot) return *slot;
    uint32_t bytes = (uint32_t)sizeof(FxUiControlExt);
    FxUiControlExt *ext = 0;
    if (ui->ui_controls) {
        ext = ui_controls_allocate(s, ui->ui_controls, bytes);
        if (!ext) return 0;
        memset(ext, 0, bytes);
        fx_allocation_observe(ui->ui_controls->observer, bytes, FX_ALLOC_PUBLISHED);
    } else {
        FxIndexMemory memory = ui->ui_control_memory;
        if (!memory.allocate || !memory.release || bytes > ui->ui_control_budget) return 0;
        FxAllocationObserver observer = fx_platform_account_observer(s, "ui.controls");
        ext = memory.allocate(memory.context, bytes);
        if (!ext) return 0;
        memset(ext, 0, bytes);
        fx_allocation_observe(observer, bytes, FX_ALLOC_REQUESTED);
        fx_allocation_observe(observer, bytes, FX_ALLOC_PUBLISHED);
    }
    *slot = ext;
    return ext;
}
FxUiControl *fxi_ui_control_any(FxPlatformOwner *s, uint32_t id) {
    uint32_t i = fxi_ui_control_index(s, id);
    return i == UINT32_MAX ? 0 : fxi_ui_control_at(s, i);
}
FxUiControl *fxi_ui_control(FxPlatformOwner *s, uint32_t id) {
    FxUiControl *c = fxi_ui_control_any(s, id);
    return c && !(c->flags & FX_UI_RETIRED) ? c : 0;
}
FxResult fxi_ui_absent_control(FxPlatformOwner *s, uint32_t id) {
    return fxi_ui_control_any(s, id) ? FX_STALE : FX_EMPTY;
}
uint32_t fxi_ui_retired_id(FxPlatformOwner *s, uint32_t id) {
    FxUiControl *c = fxi_ui_control_any(s, id);
    return c && (c->flags & FX_UI_RETIRED);
}
void fxi_ui_utf8_copy_safe(char *dst, uint32_t dst_cap, const char *src, uint32_t src_cap) {
    if (!dst || !dst_cap) return;
    uint32_t n = 0u;
    while (n < src_cap && src[n]) ++n;
    uint32_t lim = dst_cap - 1u;
    if (n > lim) {
        n = lim;
        /* Back up to a valid UTF-8 codepoint boundary so we never truncate mid-sequence. */
        while (n > 0u && (((uint8_t)src[n] & 0xc0u) == 0x80u)) --n;
    }
    if (n) memcpy(dst, src, n);
    memset(dst + n, 0, dst_cap - n);
}
static uint32_t str_len_bounded(const char *s, uint32_t cap) {
    uint32_t n = 0u;
    while (n < cap && s[n]) ++n;
    return n;
}
static FxResult ui_validate_control_fields(FxUiControl *c, const FxUiControlV2 *c2, int is_v2,
                                           const char *src_label, uint32_t src_label_cap,
                                           const char *src_text, uint32_t src_text_cap, uint32_t max_opts) {
    if (!c->id || c->kind < FX_UI_PAGE || c->kind > FX_UI_DOCUMENT || (c->flags & ~7u) ||
        !fxi_platform_text(src_label, src_label_cap, 0) || !fxi_platform_text(src_text, src_text_cap, 1) ||
        c->option_count > max_opts ||
        (c->kind == FX_UI_CHOICE && (!c->option_count || c->value >= c->option_count)) ||
        ((c->kind == FX_UI_SWITCH || c->kind == FX_UI_DIALOG) && c->value > 1u))
        return FX_ARGUMENT;
    if (c->kind == FX_UI_DOCUMENT && (c->value || c->option_count)) return FX_ARGUMENT;
    if (c->kind == FX_UI_EDIT) {
        uint32_t maximum = c->value ? c->value : 36u;
        if (maximum < 1u || maximum >= FX_UI_INPUT_TEXT || c->option_count) return FX_ARGUMENT;
        uint32_t n = 0;
        while (src_text[n]) {
            if ((uint8_t)src_text[n] < 32u || (uint8_t)src_text[n] == 127u) return FX_ARGUMENT;
            ++n;
        }
        if (n > maximum) return FX_ARGUMENT;
    }
    uint32_t inline_opts = c->option_count < FX_UI_OPTIONS ? c->option_count : FX_UI_OPTIONS;
    if (is_v2) {
        for (uint32_t i = 0u; i < inline_opts; ++i)
            if (!fxi_platform_text(c2->options[i], FX_UI_OPTION_TEXT_V2, 0)) return FX_ARGUMENT;
        fxi_ui_utf8_copy_safe(c->label, sizeof(c->label), c2->label, sizeof(c2->label));
        fxi_ui_utf8_copy_safe(c->text, sizeof(c->text), c2->text, sizeof(c2->text));
        for (uint32_t i = 0u; i < inline_opts; ++i)
            fxi_ui_utf8_copy_safe(c->options[i], 32u, c2->options[i], FX_UI_OPTION_TEXT_V2);
    } else {
        for (uint32_t i = 0; i < c->option_count; ++i)
            if (!fxi_platform_text(c->options[i], 32u, 0)) return FX_ARGUMENT;
    }
    return FX_OK;
}
static FxResult ui_decode_control(const FxServiceRequest *q, FxUiControl *c, FxUiControlV2 *c2, int *is_v2_out) {
    int is_v2 = (q->bytes == sizeof(FxUiControlV2));
    if (!is_v2 && (q->bytes < FX_UI_CONTROL_V1_BYTES || q->bytes > sizeof(FxUiControl))) return FX_ARGUMENT;
    memset(c, 0, sizeof(*c));
    memset(c2, 0, sizeof(*c2));
    const char *src_label = c->label, *src_text = c->text;
    uint32_t src_label_cap = sizeof(c->label), src_text_cap = sizeof(c->text), max_opts = FX_UI_OPTIONS;
    if (is_v2) {
        memcpy(c2, q->data, sizeof(*c2));
        if (c2->abi != 2u || c2->bytes != sizeof(*c2)) return FX_ARGUMENT;
        c->abi = FX_PLATFORM_ABI;
        c->bytes = (uint32_t)sizeof(*c);
        c->id = c2->id;
        c->parent = c2->parent;
        c->kind = c2->kind;
        c->flags = c2->flags;
        c->value = c2->value;
        c->option_count = c2->option_count;
        src_label = c2->label;
        src_text = c2->text;
        src_label_cap = sizeof(c2->label);
        src_text_cap = sizeof(c2->text);
        max_opts = FX_UI_MAX_OPTIONS;
    } else {
        memcpy(c, q->data, q->bytes);
        if (c->abi != FX_PLATFORM_ABI || c->bytes != q->bytes) return FX_ARGUMENT;
        c->bytes = (uint32_t)sizeof(*c);
    }
    *is_v2_out = is_v2;
    return ui_validate_control_fields(c, c2, is_v2, src_label, src_label_cap, src_text, src_text_cap, max_opts);
}
static FxResult ui_validate_hierarchy(FxPlatformOwner *s, const FxUiControl *c, const FxUiControl *existing) {
    if (existing && (existing->flags & FX_UI_RETIRED)) return FX_STALE;
    if (c->parent) {
        FxUiControl *p = fxi_ui_control(s, c->parent);
        if (!p || p->kind != FX_UI_PAGE || p->id == c->id) return FX_ARGUMENT;
    }
    if (existing && (existing->kind != c->kind || existing->parent != c->parent ||
                     ((existing->flags ^ c->flags) & FX_UI_ROOT)))
        return FX_STATE;
    if ((c->flags & FX_UI_ROOT) && (c->kind != FX_UI_PAGE || c->parent)) return FX_ARGUMENT;
    /* A direct root replaces only the implicit wrapper. Never orphan other
     * top-level controls or change a cached native page's slot identity. */
    FxOwnerUi *ui = fxi_owner_ui(s);
    if ((c->flags & FX_UI_ROOT) && ui->ui_live_top_level > (existing ? 1u : 0u)) return FX_STATE;
    if (!(c->flags & FX_UI_ROOT) && !c->parent && ui->ui_root_index) return FX_STATE;
    return FX_OK;
}
static int ui_control_needs_ext(const FxUiControl *c, const FxUiControlV2 *c2, int is_v2) {
    if (!is_v2) return 0;
    if (str_len_bounded(c2->label, sizeof(c2->label)) >= FX_UI_TEXT ||
        str_len_bounded(c2->text, sizeof(c2->text)) >= FX_UI_TEXT || c->option_count > FX_UI_OPTIONS)
        return 1;
    uint32_t inline_opts = c->option_count < FX_UI_OPTIONS ? c->option_count : FX_UI_OPTIONS;
    for (uint32_t i = 0u; i < inline_opts; ++i)
        if (str_len_bounded(c2->options[i], FX_UI_OPTION_TEXT_V2) >= 32u) return 1;
    return 0;
}
static void ui_ext_apply(FxUiControlExt *ext, const FxUiControl *c, const FxUiControlV2 *c2,
                         int is_v2, int is_update) {
    if (!ext) return;
    if (is_v2) {
        uint32_t inline_opts = c->option_count < FX_UI_OPTIONS ? c->option_count : FX_UI_OPTIONS;
        fxi_ui_utf8_copy_safe(ext->label, sizeof(ext->label), c2->label, sizeof(c2->label));
        fxi_ui_utf8_copy_safe(ext->text, sizeof(ext->text), c2->text, sizeof(c2->text));
        ext->has_label = 1u;
        ext->has_text = 1u;
        for (uint32_t i = 0u; i < inline_opts; ++i) {
            fxi_ui_utf8_copy_safe(ext->options[i], FX_UI_TEXT_V2, c2->options[i], FX_UI_OPTION_TEXT_V2);
            ext->option_mask |= (1u << i);
        }
        if (is_update) {
            for (uint32_t i = c->option_count; i < FX_UI_MAX_OPTIONS; ++i) {
                ext->options[i][0] = '\0';
                ext->option_mask &= ~(1u << i);
            }
        }
    } else if (is_update) {
        ext->has_label = 0u;
        ext->has_text = 0u;
        ext->option_mask = 0u;
    }
}
FxResult fxi_ui_put(FxPlatformOwner *s, const FxServiceRequest *q) {
    FxUiControl c;
    FxUiControlV2 c2;
    int is_v2 = 0;
    FxResult r = ui_decode_control(q, &c, &c2, &is_v2);
    if (r != FX_OK) return r;
    FxUiControl *existing = fxi_ui_control_any(s, c.id);
    r = ui_validate_hierarchy(s, &c, existing);
    if (r != FX_OK) return r;
    FxOwnerUi *ui = fxi_owner_ui(s);
    int need_ext = ui_control_needs_ext(&c, &c2, is_v2);
    /* Pre-check ext allocation before mutating control_count so OOM leaves state untouched. */
    if (need_ext && (!existing || !(*ui_control_ext_slot(s, fxi_ui_control_index(s, existing->id))))) {
        if (!ui->ui_control_memory.allocate || !ui->ui_control_memory.release) return FX_BUDGET;
        uint32_t cur_used = ui->ui_controls ? ui->ui_controls->used : 0u;
        if (cur_used > ui->ui_control_budget || sizeof(FxUiControlExt) > ui->ui_control_budget - cur_used)
            return FX_BUDGET;
    }
    uint32_t slot = 0u;
    if (!existing) {
        r = ui_controls_grow(s);
        if (r != FX_OK) return r;
        slot = ui->control_count;
        FxUiControlExt *ext = need_ext ? ui_control_ext_ensure(s, slot) : 0;
        if (need_ext && !ext) return FX_BUDGET;
        ui_control_set_order(s, slot, slot);
        existing = fxi_ui_control_at(s, ui->control_count++);
        *existing = c;
        ui_control_insert(s, slot);
        if (!c.parent) ++ui->ui_live_top_level;
        if (c.flags & FX_UI_ROOT) ui->ui_root_index = slot + 1u;
        if (c.flags & FX_UI_VISIBLE) ++ui->ui_visible_count;
        ui_ext_apply(ext, &c, &c2, is_v2, 0);
    } else {
        slot = fxi_ui_control_index(s, existing->id);
        FxUiControlExt *ext = *ui_control_ext_slot(s, slot);
        if (need_ext && !ext) {
            ext = ui_control_ext_ensure(s, slot);
            if (!ext) return FX_BUDGET;
        }
        uint32_t was_vis = (existing->flags & FX_UI_VISIBLE) != 0u;
        uint32_t now_vis = (c.flags & FX_UI_VISIBLE) != 0u;
        if (!was_vis && now_vis) ++ui->ui_visible_count;
        else if (was_vis && !now_vis) --ui->ui_visible_count;
        *existing = c;
        ui_ext_apply(ext, &c, &c2, is_v2, 1);
    }
    fxi_ui_revision_next(s);
    *fxi_ui_control_revision(s, slot) = s->revision;
    return FX_OK;
}
FxResult fxi_ui_set_option_text(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes != sizeof(FxUiOptionRequest) || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    FxUiOptionRequest req;
    memcpy(&req, q->data, sizeof(req));
    if (!req.control || req.flags || req.reserved || req.index >= FX_UI_MAX_OPTIONS ||
        !fxi_platform_text(req.text, FX_UI_TEXT_V2, 0))
        return FX_ARGUMENT;
    FxUiControl *c = fxi_ui_control(s, req.control);
    if (!c) return fxi_ui_absent_control(s, req.control);
    if (c->kind != FX_UI_CHOICE || req.index >= c->option_count) return FX_ARGUMENT;
    uint32_t slot = fxi_ui_control_index(s, c->id);
    FxUiControlExt *ext = ui_control_ext_ensure(s, slot);
    if (!ext) return FX_BUDGET;
    fxi_ui_utf8_copy_safe(ext->options[req.index], FX_UI_TEXT_V2, req.text, FX_UI_TEXT_V2);
    ext->option_mask |= (1u << req.index);
    if (req.index < FX_UI_OPTIONS) fxi_ui_utf8_copy_safe(c->options[req.index], 32u, req.text, FX_UI_TEXT_V2);
    fxi_ui_revision_next(s);
    *fxi_ui_control_revision(s, slot) = s->revision;
    a->value[0] = s->revision;
    return FX_OK;
}
/* Caller owns ui_lock. Logical retirement is atomic with queued-event purge;
 * storage/slot IDs remain retained for original callbacks until reboot. */
FxResult fxi_ui_remove_controls(FxPlatformOwner *s, uint32_t id, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    FxUiControl *c = fxi_ui_control(s, id);
    if (!c) return fxi_ui_absent_control(s, id);
    uint32_t count = 0u;
    fxi_ui_revision_next(s);
    /* PUT requires an existing parent and never permits reparenting. Thus
     * creation order is topological, including arbitrarily deep subtrees. */
    for (uint32_t i = 0; i < ui->control_count; ++i) {
        FxUiControl *at = fxi_ui_control_at(s, i);
        if (!(at->flags & FX_UI_RETIRED) && (at == c || fxi_ui_retired_id(s, at->parent))) {
            if (at->flags & FX_UI_VISIBLE) --ui->ui_visible_count;
            if (!at->parent) --ui->ui_live_top_level;
            if (ui->ui_root_index == i + 1u) ui->ui_root_index = 0u;
            at->flags = (at->flags & ~(uint32_t)(FX_UI_ENABLED | FX_UI_VISIBLE)) | FX_UI_RETIRED;
            *fxi_ui_control_revision(s, i) = s->revision;
            ++count;
        }
    }
    uint32_t purged = fxi_ui_purge_retired_events(s);
    uint64_t focus = atomic_load_explicit(&ui->ui_focus, memory_order_acquire);
    while (((focus >> 32) & 1u) && fxi_ui_retired_id(s, (uint32_t)focus)) {
        uint64_t epoch = focus >> 33, next = (epoch + (epoch < UINT32_C(0x7fffffff) ? 1u : 0u)) << 33;
        if (atomic_compare_exchange_weak_explicit(&ui->ui_focus, &focus, next, memory_order_acq_rel,
                                                  memory_order_acquire))
            break;
    }
    a->value[0] = s->revision;
    a->value[1] = count;
    a->value[2] = purged;
    return FX_OK;
}
FxResult fxi_ui_reorder_controls(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    uint32_t parent = (uint32_t)q->arg[1];
    if (q->arg[1] > UINT32_MAX || q->arg[2] || q->arg[3] || q->bytes % 4u) return FX_ARGUMENT;
    if (parent) {
        FxUiControl *p = fxi_ui_control(s, parent);
        if (!p) return fxi_ui_absent_control(s, parent);
        if (p->kind != FX_UI_PAGE) return FX_ARGUMENT;
    }
    uint32_t count = 0u;
    for (uint32_t i = 0; i < ui->control_count; ++i) {
        uint32_t at = fxi_ui_control_order(s, i);
        if (at >= ui->control_count) return FX_INTEGRITY;
        const FxUiControl *c = fxi_ui_control_at(s, at);
        if (c->parent == parent && !(c->flags & FX_UI_RETIRED)) ++count;
    }
    if (q->bytes != count * 4u) return FX_ARGUMENT;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t id;
        memcpy(&id, q->data + i * 4u, 4u);
        FxUiControl *c = fxi_ui_control(s, id);
        if (!c) return fxi_ui_absent_control(s, id);
        if (c->parent != parent) return FX_ARGUMENT;
        for (uint32_t j = 0u; j < i; ++j) {
            uint32_t other;
            memcpy(&other, q->data + j * 4u, 4u);
            if (other == id) return FX_ARGUMENT;
        }
    }
    uint32_t changed = 0u, next = 0u;
    /* Every rejection was resolved before the first write. No several-KiB
     * scratch arrays or 32-bit descendant/duplicate masks on native stacks. */
    for (uint32_t i = 0; i < ui->control_count; ++i) {
        uint32_t at = fxi_ui_control_order(s, i);
        const FxUiControl *c = fxi_ui_control_at(s, at);
        if (c->parent != parent || (c->flags & FX_UI_RETIRED)) continue;
        uint32_t id;
        memcpy(&id, q->data + next++ * 4u, 4u);
        uint32_t slot = fxi_ui_control_index(s, id);
        changed |= at != slot;
        ui_control_set_order(s, i, slot);
    }
    if (changed) fxi_ui_revision_next(s);
    a->value[0] = s->revision;
    return FX_OK;
}
FxResult fxi_ui_move_control(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (q->bytes || !q->arg[1] || q->arg[1] > UINT32_MAX || q->arg[2] > UINT32_MAX || q->arg[3])
        return FX_ARGUMENT;
    uint32_t id = (uint32_t)q->arg[1], before = (uint32_t)q->arg[2];
    FxUiControl *c = fxi_ui_control(s, id), *b = before ? fxi_ui_control(s, before) : 0;
    if (!c) return fxi_ui_absent_control(s, id);
    if (before && !b) return fxi_ui_absent_control(s, before);
    if (b && b->parent != c->parent) return FX_ARGUMENT;
    uint32_t from = UINT32_MAX, to = UINT32_MAX;
    for (uint32_t i = 0u; i < ui->control_count; ++i) {
        uint32_t index = fxi_ui_control_order(s, i);
        if (index >= ui->control_count) return FX_INTEGRITY;
        const FxUiControl *at = fxi_ui_control_at(s, index);
        if (at == c) from = i;
        if (b ? at == b : at->parent == c->parent && !(at->flags & FX_UI_RETIRED)) to = b ? i : i + 1u;
    }
    if (from == UINT32_MAX || to == UINT32_MAX) return FX_INTEGRITY;
    if (to > from) --to;
    uint32_t index = fxi_ui_control_order(s, from);
    if (to > from)
        for (uint32_t i = from; i < to; ++i) ui_control_set_order(s, i, fxi_ui_control_order(s, i + 1u));
    else
        for (uint32_t i = from; i > to; --i) ui_control_set_order(s, i, fxi_ui_control_order(s, i - 1u));
    ui_control_set_order(s, to, index);
    if (to != from) fxi_ui_revision_next(s);
    a->value[0] = s->revision;
    return FX_OK;
}
void fxi_ui_control_capacity(FxPlatformOwner *s, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    uint32_t live = 0u;
    for (uint32_t i = 0u; i < ui->control_count; ++i)
        live += (fxi_ui_control_at(s, i)->flags & FX_UI_RETIRED) == 0u;
    FxUiControlCapacity info = {.abi = 1u, .bytes = sizeof(info), .slots = ui_controls_slots(s),
        .identities = ui->control_count, .live = live, .retired = ui->control_count - live,
        .native_window = FX_UI_CONTROLS, .flags = FX_UI_CONTROL_NATIVE_BOUNDED,
        .used = ui->ui_controls ? ui->ui_controls->used : 0u,
        .peak = ui->ui_controls ? ui->ui_controls->peak : 0u, .limit = ui->ui_control_budget};
    if (ui->ui_control_memory.allocate && ui->ui_control_memory.release) info.flags |= FX_UI_CONTROL_ALLOCATOR;
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
}
FxResult fxi_ui_hide(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (q->bytes || !q->arg[1] || q->arg[1] > UINT32_MAX || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    FxUiControl *c = fxi_ui_control(s, (uint32_t)q->arg[1]);
    if (!c) return fxi_ui_absent_control(s, (uint32_t)q->arg[1]);
    if (c->flags & FX_UI_VISIBLE) --ui->ui_visible_count;
    c->flags &= ~(uint32_t)FX_UI_VISIBLE;
    fxi_ui_revision_next(s);
    *fxi_ui_control_revision(s, fxi_ui_control_index(s, c->id)) = s->revision;
    a->value[0] = s->revision;
    return FX_OK;
}
