#include "internal/platform_internal.h"
#include "fenestra_core_runtime.h"
#include "fenestra_extensions.h"

#if defined(__STDC_HOSTED__) && __STDC_HOSTED__ && !defined(FX_FREESTANDING)
extern void *calloc(size_t, size_t);
extern void free(void *);
typedef struct FxHostUiNode {
    struct FxHostUiNode *next;
    FxOwnerUi ui;
} FxHostUiNode;
static FxHostUiNode *fxi_host_ui_nodes;
static _Atomic uint32_t fxi_host_ui_lock;

static void host_ui_lock(void) {
    uint32_t z = 0u;
    while (!atomic_compare_exchange_weak_explicit(&fxi_host_ui_lock, &z, 1u,
            memory_order_acquire, memory_order_relaxed))
        z = 0u;
}

static void host_ui_unlock(void) {
    atomic_store_explicit(&fxi_host_ui_lock, 0u, memory_order_release);
}

static FxOwnerUi *fxi_owner_ui_alloc(FxPlatformOwner *s, uint32_t *kind_out, void **raw_out) {
    (void)s;
    FxHostUiNode *node = (FxHostUiNode *)calloc(1u, sizeof(*node));
    if (!node) return 0;
    host_ui_lock();
    node->next = fxi_host_ui_nodes;
    fxi_host_ui_nodes = node;
    host_ui_unlock();
    *kind_out = 1u;
    *raw_out = node;
    return &node->ui;
}

static void fxi_owner_ui_free(FxPlatformOwner *s, FxOwnerUi *ui, uint32_t kind) {
    (void)s;
    if (!ui || kind != 1u) return;
    FxHostUiNode *target = (FxHostUiNode *)((uint8_t *)ui - offsetof(FxHostUiNode, ui));
    int found = 0;
    host_ui_lock();
    FxHostUiNode **link = &fxi_host_ui_nodes;
    while (*link) {
        if (*link == target) {
            *link = target->next;
            found = 1;
            break;
        }
        link = &(*link)->next;
    }
    host_ui_unlock();
    if (found) free(target);
}
#else
static FxOwnerUi *fxi_owner_ui_alloc(FxPlatformOwner *s, uint32_t *kind_out, void **raw_out) {
    void *raw = 0;
    uint32_t need = (uint32_t)sizeof(FxOwnerUi) + 16u;
    if (s->bindings.memory.allocate && s->bindings.memory.release) {
        raw = s->bindings.memory.allocate(s->bindings.memory.context, need);
        if (raw) *kind_out = 2u;
    } else {
        const FxPortServicesV4 *svc = fx_core_services();
        if (svc && svc->callbacks.allocate && svc->callbacks.release) {
            raw = svc->callbacks.allocate(need, 0u);
            if (raw) *kind_out = 3u;
        } else if (svc && svc->board && svc->board->heap_allocate && svc->board->heap_release) {
            raw = ((void *(*)(uint32_t, uint32_t))(uintptr_t)svc->board->heap_allocate)(need, 0u);
            if (raw) *kind_out = 3u;
        }
    }
    if (!raw) return 0;
    FxOwnerUi *ui = (FxOwnerUi *)(((uintptr_t)raw + 15u) & ~(uintptr_t)15u);
    memset(ui, 0, sizeof(*ui));
    *raw_out = raw;
    return ui;
}

static void fxi_owner_ui_free(FxPlatformOwner *s, FxOwnerUi *ui, uint32_t kind) {
    if (!ui) return;
    void *raw = ui->ui_raw_alloc ? ui->ui_raw_alloc : (void *)ui;
    if (kind == 2u && s && s->bindings.memory.release) {
        s->bindings.memory.release(s->bindings.memory.context, raw);
    } else if (kind == 3u) {
        const FxPortServicesV4 *svc = fx_core_services();
        if (svc && svc->callbacks.release) svc->callbacks.release(raw);
        else if (svc && svc->board && svc->board->heap_release)
            ((void (*)(void *))(uintptr_t)svc->board->heap_release)(raw);
    }
}
#endif

_Static_assert(sizeof(FxUiEvent) == 24u, "UI event wire ABI remains unchanged");
_Static_assert(sizeof(FxUiTextEvent) == 152u && sizeof(FxUiTextEvent) <= FX_SERVICE_BYTES, "UI text wire ABI");
_Static_assert(sizeof(FxUiStatus) == 40u, "UI submission status wire ABI");

FxResult fx_platform_bind_module(FxPlatformOwner *o, const FxModule *m, void *image, uint32_t capacity) {
    if (!o || !o->platform || !m || !image || !m->prepared || !m->bytes || m->bytes > capacity ||
        m->bytes > (m->entry_abi == FX_MODULE_ENTRY_NATIVE ? FX_RESIDENT_IMAGE_LIMIT : FX_MODULE_MEMORY_LIMIT) ||
        !m->segment_count || m->segment_count > FX_MODULE_SEGMENTS ||
        (uintptr_t)image > UINTPTR_MAX - m->bytes)
        return FX_ARGUMENT;
    if (o->module_image || o->phase != FX_OWNER_RUNNING) return FX_STATE;
    for (uint32_t i = 0; i < m->segment_count; ++i) {
        const FxSegment *s = &m->segments[i];
        if (!s->memory_bytes || s->image_offset >= m->bytes || s->memory_bytes > m->bytes - s->image_offset ||
            !(s->flags & FX_READ) || (s->flags & ~FX_SEG_FLAG_MASK) ||
            ((s->flags & FX_SEG_NOR_DECL) && (s->flags & FX_SEG_PERM_MASK) != FX_READ) ||
            (s->flags & (FX_WRITE | FX_EXECUTE)) == (FX_WRITE | FX_EXECUTE))
            return FX_BOUNDS;
        for (uint32_t j = 0; j < i; ++j) {
            const FxSegment *p = &m->segments[j];
            if (s->image_offset < p->image_offset + p->memory_bytes &&
                p->image_offset < s->image_offset + s->memory_bytes)
                return FX_BOUNDS;
        }
    }
    memcpy(o->module_segments, m->segments, m->segment_count * sizeof(FxSegment));
    o->module_bytes = m->bytes;
    o->module_entry_abi = m->entry_abi;
    o->module_segment_count = m->segment_count;
    o->module_image = image;
    /* Automatically activate any external .nor files declared via FX_SEG_NOR_DECL
     * segments as soon as the module is bound, before module entry runs (P0-05). */
    int has_nor = 0;
    for (uint32_t i = 0u; i < m->segment_count; ++i) {
        if ((m->segments[i].flags & FX_SEG_NOR_DECL) != 0u) {
            has_nor = 1;
            break;
        }
    }
    if (has_nor) {
        const FxNamedBinding *b = fx_platform_find(o, "camera.nor.redirect");
        FxResult auto_r = (b && (b->flags & FX_BIND_PROVIDER) && o->platform->io.resource)
                              ? o->platform->io.resource(o->platform->io.context, FX_RESOURCE_AUTO_APPLY, b, o,
                                                         0u, &o->nor_auto_cookie, 0, 0)
                              : FX_CAPABILITY;
        if (auto_r != FX_OK) {
            o->module_image = 0;
            o->module_bytes = 0u;
            o->module_segment_count = 0u;
            return auto_r;
        }
    }
    return FX_OK;
}
FxResult fx_platform_module_range(FxPlatformOwner *o, uint64_t address, uint32_t bytes, uint32_t write_to_module) {
    if (!o || !bytes || write_to_module > 1u) return FX_ARGUMENT;
    if (!o->module_image || o->phase != FX_OWNER_RUNNING) return FX_STATE;
    uint64_t base = (uintptr_t)o->module_image;
    if (address < base || address - base >= o->module_bytes || bytes > o->module_bytes - (address - base))
        return FX_BOUNDS;
    uint32_t at = (uint32_t)(address - base), remaining = bytes;
    /* A validated range may span adjacent permitted segments, but never
     * image holes, text writes or another owner's allocation. No partial IO. */
    while (remaining) {
        const FxSegment *found = 0;
        for (uint32_t i = 0; i < o->module_segment_count; ++i) {
            const FxSegment *s = &o->module_segments[i];
            if (at >= s->image_offset && at - s->image_offset < s->memory_bytes) {
                found = s;
                break;
            }
        }
        if (!found || (write_to_module && (!(found->flags & FX_WRITE) || (found->flags & FX_EXECUTE))))
            return FX_BOUNDS;
        uint32_t step = found->memory_bytes - (at - found->image_offset);
        if (step > remaining) step = remaining;
        at += step;
        remaining -= step;
    }
    return FX_OK;
}
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t address, void *data, uint32_t bytes,
                                     uint32_t write_to_module) {
    if (!data) return FX_ARGUMENT;
    FxResult r = fx_platform_module_range(o, address, bytes, write_to_module);
    if (r != FX_OK) return r;
    uint8_t *p = (uint8_t *)(uintptr_t)address;
    if (write_to_module) memmove(p, data, bytes);
    else memmove(data, p, bytes);
    return FX_OK;
}
int fxi_platform_text(const char *s, uint32_t bytes, int empty) {
    uint32_t n = 0;
    while (n < bytes && s[n]) ++n;
    if (n == bytes || (!empty && !n)) return 0;
    for (uint32_t i = 0; i < n;) {
        uint32_t c = (uint8_t)s[i++], extra = 0, minimum = 0;
        if (c < 128u) continue;
        if (c >= 0xc2u && c < 0xe0u) {
            c &= 31u;
            extra = 1;
            minimum = 128u;
        } else if (c >= 0xe0u && c < 0xf0u) {
            c &= 15u;
            extra = 2;
            minimum = 2048u;
        } else if (c >= 0xf0u && c < 0xf5u) {
            c &= 7u;
            extra = 3;
            minimum = 65536u;
        } else
            return 0;
        if (extra > n - i) return 0;
        for (uint32_t j = 0; j < extra; ++j) {
            uint32_t b = (uint8_t)s[i++];
            if ((b & 192u) != 128u) return 0;
            c = (c << 6) | (b & 63u);
        }
        if (c < minimum || c > 0x10ffffu || (c >= 0xd800u && c <= 0xdfffu)) return 0;
    }
    return 1;
}
int fxi_platform_equal(const char *a, const char *b) {
    for (uint32_t i = 0; i < 64u; ++i) {
        if (a[i] != b[i]) return 0;
        if (!a[i]) return 1;
    }
    return 0;
}
int fxi_ui_try_lock(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui) return 0;
    uint32_t z = 0u;
    return atomic_compare_exchange_strong_explicit(&ui->ui_lock, &z, 1u, memory_order_acquire,
                                                   memory_order_relaxed);
}
void fxi_ui_unlock(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui) return;
    uint32_t revision = atomic_load_explicit(&s->revision, memory_order_relaxed);
    if (ui->ui_presence_revision != revision) {
        uint32_t visible = 0u;
        if (ui->ui_root_index)
            visible = (fxi_ui_control_at(s, ui->ui_root_index - 1u)->flags & FX_UI_VISIBLE) != 0u;
        else
            visible = ui->ui_visible_count != 0u;
        ui->ui_presence_revision = revision;
        atomic_store_explicit(&ui->ui_presence, ui->control_count | (visible << 31), memory_order_release);
    }
    atomic_store_explicit(&ui->ui_lock, 0u, memory_order_release);
}
int fxi_platform_bind_lock(FxPlatformOwner *s) {
    uint32_t z = 0u;
    return atomic_compare_exchange_strong_explicit(&s->binding_lock, &z, 1u, memory_order_acquire,
                                                   memory_order_relaxed);
}
void fxi_platform_bind_unlock(FxPlatformOwner *s) {
    atomic_store_explicit(&s->binding_lock, 0u, memory_order_release);
}
void fxi_ui_revision_next(FxPlatformOwner *s) {
    if (++s->revision == 0u) ++s->revision; /* Zero remains the legacy event stamp. */
}
FxResult fx_platform_init(FxPlatformOwner *s, const FxPlatform *p, uint32_t owner, uint32_t generation,
                          uint32_t caps) {
    if (!s || !p || p->abi != FX_PLATFORM_ABI || !p->bindings || !p->count || p->count > FX_PLATFORM_MAX_BINDINGS ||
        !owner || owner > 65535u || !generation)
        return FX_ARGUMENT;
    if (s->platform) return FX_BUSY;
    for (uint32_t i = 0; i < p->count; ++i) {
        const FxNamedBinding *b = &p->bindings[i];
        if (!b->name || !fxi_platform_text(b->name, 64u, 0) || b->kind < 1u || b->kind > 4u || !b->version ||
            !b->address || b->address > UINT64_MAX - b->bytes)
            return FX_INTEGRITY;
        for (uint32_t j = 0; j < i; ++j)
            if (fxi_platform_equal(b->name, p->bindings[j].name)) return FX_INTEGRITY;
    }
    FxOwnerUi *prebound = s->ui;
    memset(s, 0, sizeof(*s));
    s->ui = prebound;
    s->platform = p;
    s->owner = owner;
    s->generation = generation;
    s->capabilities = caps;
    s->kind = FX_MODULE_EXTENSION;
    s->phase = FX_OWNER_RUNNING;
    fx_binding_store_init(&s->bindings, (FxIndexMemory){0});
    fxi_platform_binding_memory(s);
    uint32_t alloc_kind = 0u;
    void *raw_ui = 0;
    FxOwnerUi *ui = prebound;
    if (ui) {
        void *owner_raw = ui->owner_raw_alloc;
        memset(ui, 0, sizeof(*ui));
        ui->owner_raw_alloc = owner_raw;
    } else {
        ui = fxi_owner_ui_alloc(s, &alloc_kind, &raw_ui);
        if (!ui) {
            memset(s, 0, sizeof(*s));
            s->ui = prebound;
            return FX_BUDGET;
        }
        s->ui = ui;
    }
    ui->ui_alloc_kind = alloc_kind;
    ui->ui_raw_alloc = raw_ui;
    ui->ui_event_memory = s->bindings.memory;
    ui->ui_control_memory = s->bindings.memory;
    ui->ui_control_budget = FX_UI_CONTROL_BUDGET;
    atomic_init(&ui->ui_event_capacity, FX_UI_EVENTS);
    return FX_OK;
}
void fx_platform_destroy(FxPlatformOwner *s) {
    if (!s) return;
    typedef struct { void (*destroy_owner)(FxPlatformOwner *); } FxOwnerDocCleanup;
    FxOwnerDocCleanup *docs = (FxOwnerDocCleanup *)atomic_load_explicit(&s->ui_documents, memory_order_acquire);
    if (docs && docs->destroy_owner) docs->destroy_owner(s);
    FxOwnerUi *ui = s->ui;
    uint32_t kind = ui ? ui->ui_alloc_kind : 0u;
    if (ui) {
        fxi_ui_controls_teardown(s);
        if (ui->ui_event_buffer && ui->ui_event_memory.release) {
            ui->ui_event_memory.release(ui->ui_event_memory.context, ui->ui_event_buffer);
            fx_allocation_observe(ui->ui_event_observer, ui->ui_event_bytes, FX_ALLOC_FREE_PUBLISHED);
            ui->ui_event_buffer = 0;
            ui->ui_event_bytes = 0u;
        }
    }
    FxIndexMemory bind_mem = s->bindings.memory;
    if (s->bindings.bucket_count) {
        s->bindings.active = 0u;
        (void)fx_binding_store_destroy(&s->bindings);
    }
    s->bindings.memory = bind_mem;
    if (ui) {
        if (kind == 0u) {
            void *owner_raw = ui->owner_raw_alloc;
            memset(ui, 0, sizeof(*ui));
            ui->owner_raw_alloc = owner_raw;
        } else {
            fxi_owner_ui_free(s, ui, kind);
            ui = 0;
        }
    }
    memset(s, 0, sizeof(*s));
    s->ui = ui;
}
void fx_platform_destroy_ui(FxPlatformOwner *s) {
    fx_platform_destroy(s);
}
FxResult fx_platform_retain_context(FxPlatformOwner *s, FxProviderContext *node) {
    if (!s || !s->platform || !node || !node->context || !node->name || !fxi_platform_text(node->name, 64u, 0))
        return FX_ARGUMENT;
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    FxProviderContext *head = atomic_load_explicit(&s->provider_contexts, memory_order_acquire);
    for (FxProviderContext *at = head; at; at = at->next)
        if (at == node || at->context == node->context) return FX_STATE;
    node->next = head;
    return atomic_compare_exchange_strong_explicit(&s->provider_contexts, &head, node, memory_order_release,
                                                   memory_order_relaxed)
               ? FX_OK
               : FX_BUSY;
}
static FxResult platform_lifecycle_schedule(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3]) return FX_ARGUMENT;
    if (q->arg[1] && (q->arg[1] < FX_MODULE_PERIOD_MIN || q->arg[1] > FX_MODULE_PERIOD_MAX))
        return FX_ARGUMENT;
    if (q->arg[2] && (q->arg[2] < FX_MODULE_BUDGET_MIN || q->arg[2] > FX_MODULE_BUDGET_MAX))
        return FX_ARGUMENT;
    if (q->arg[1]) atomic_store_explicit(&s->period_ms, (uint32_t)q->arg[1], memory_order_release);
    if (q->arg[2]) atomic_store_explicit(&s->budget_ms, (uint32_t)q->arg[2], memory_order_release);
    uint32_t pms = atomic_load_explicit(&s->period_ms, memory_order_acquire);
    uint32_t bms = atomic_load_explicit(&s->budget_ms, memory_order_acquire);
    a->value[0] = pms ? pms : FX_MODULE_PERIOD_DEFAULT;
    a->value[1] = bms ? bms : FX_MODULE_BUDGET_DEFAULT;
    return FX_OK;
}
static FxResult platform_lifecycle_finish(FxPlatformOwner *s) {
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    /* A native hook may report Panic without taking ui_lock. Never
     * let a late FINISH overwrite that terminal fault. */
    uint32_t running = FX_OWNER_RUNNING;
    if (!atomic_compare_exchange_strong(&s->phase, &running, FX_OWNER_FINISHED)) {
        fxi_ui_unlock(s);
        return FX_STATE;
    }
    /* FINISH makes retained controls read-only, including an already
     * open native picker. Publish this as a real UI revision before
     * the worker ceases issuing service requests. */
    FxOwnerUi *ui = fxi_owner_ui(s);
    for (uint32_t i = 0; i < ui->control_count; ++i)
        fxi_ui_control_at(s, i)->flags &= ~(uint32_t)FX_UI_ENABLED;
    fxi_ui_revision_next(s);
    for (uint32_t i = 0; i < ui->control_count; ++i) *fxi_ui_control_revision(s, i) = s->revision;
    fxi_ui_unlock(s);
    return FX_OK;
}
static FxResult platform_lifecycle(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    uint32_t op = (uint32_t)q->arg[0];
    if (op == FX_LIFE_QUERY) {
        if (q->bytes || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
        a->value[0] = s->kind;
        a->value[1] = s->phase;
        a->value[2] = s->binding_count;
        a->value[3] = ui ? (uint64_t)atomic_load(&ui->ui_references) + atomic_load(&ui->ui_page_references) : 0u;
        return FX_OK;
    }
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (op == FX_LIFE_SCHEDULE) return platform_lifecycle_schedule(s, q, a);
    if (op == FX_LIFE_CONFIGURE) {
        if (q->bytes) return FX_ARGUMENT;
        if (q->arg[2] && (q->arg[2] < FX_MODULE_PERIOD_MIN || q->arg[2] > FX_MODULE_PERIOD_MAX))
            return FX_ARGUMENT;
        if (q->arg[3] && (q->arg[3] < FX_MODULE_BUDGET_MIN || q->arg[3] > FX_MODULE_BUDGET_MAX))
            return FX_ARGUMENT;
        if (q->arg[1]) {
            if (s->configured || s->binding_count || (ui && ui->control_count) ||
                q->arg[1] < FX_MODULE_APP || q->arg[1] > FX_MODULE_SERVICE)
                return FX_STATE;
            s->kind = (uint32_t)q->arg[1];
            s->configured = 1u;
        } else if (!q->arg[2] && !q->arg[3])
            return FX_STATE;
        if (q->arg[2]) atomic_store_explicit(&s->period_ms, (uint32_t)q->arg[2], memory_order_release);
        if (q->arg[3]) atomic_store_explicit(&s->budget_ms, (uint32_t)q->arg[3], memory_order_release);
        return FX_OK;
    }
    if (op == FX_LIFE_FINISH && !q->bytes && !q->arg[1] && !q->arg[2] && !q->arg[3] &&
        s->kind == FX_MODULE_APP)
        return platform_lifecycle_finish(s);
    return FX_STATE;
}
FxResult fx_platform_dispatch(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (!s || !s->platform || !q || !a || q->bytes > FX_SERVICE_BYTES || q->arg[0] > UINT32_MAX)
        return FX_ARGUMENT;
    if (q->operation == FX_S_LIFECYCLE) return platform_lifecycle(s, q, a);
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (q->operation == FX_S_PLATFORM) {
        if (!fxi_platform_bind_lock(s)) return FX_BUSY;
        FxResult r = s->phase == FX_OWNER_RUNNING ? fxi_platform_handle_binding(s, q, a) : FX_STATE;
        fxi_platform_bind_unlock(s);
        return r;
    }
    if (q->operation == FX_S_UI) return fxi_platform_handle_ui(s, q, a);
    return FX_CAPABILITY;
}
static FxResult stop_detach_leases(FxPlatformOwner *s, uint32_t panic) {
    FxResult result = fx_extensions_stop(s);
    for (uint32_t i = 0; i < s->bindings.lease_capacity; ++i) {
        if (!panic && atomic_load(&s->phase) == FX_OWNER_FAULT) {
            result = FX_STATE;
            break;
        }
        FxBindingLease *l = fx_binding_store_lease_at(&s->bindings, i);
        if (!l) continue;
        const FxNamedBinding *b = fx_platform_binding(s, l->index);
        if (b->kind == FX_BIND_HOOK || b->kind == FX_BIND_DEVICE) {
            FxResult r = panic && l->panic_status ? (FxResult)(l->panic_status - 1u)
                             : s->platform->io.resource(s->platform->io.context,
                                                        panic ? FX_RESOURCE_PANIC : FX_RESOURCE_DETACH,
                                                        b, s, l->token, &l->cookie, 0, 0);
            if (panic) {
                /* Do not lose contended notifications or repeat providers
                 * that already replied. Visit every lease even when one is
                 * busy; BUSY takes precedence until all pending work replies.
                 * A permanent error is retained, not blindly retried. */
                if (r != FX_BUSY) l->panic_status = (uint32_t)r + 1u;
                if (r == FX_BUSY || result == FX_OK) result = r;
                continue;
            }
            /* The in-flight callback can fault even when detach returns OK.
             * Keep its lease and every remaining lease for fault reporting;
             * an acknowledged native side effect is not rolled back here. */
            if (atomic_load(&s->phase) == FX_OWNER_FAULT) {
                result = FX_STATE;
                break;
            }
            if (r != FX_OK) {
                if (r == FX_BUDGET) r = FX_BUSY;
                uint32_t zero = 0u;
                if (r != FX_BUSY)
                    (void)atomic_compare_exchange_strong(&s->first_error, &zero, (uint32_t)r);
                if (result == FX_OK || r == FX_CLOSE || (result == FX_BUSY && r != FX_BUSY))
                    result = r;
                continue;
            }
        }
        if (!panic) {
            (void)fx_binding_store_release(&s->bindings, l);
            --s->binding_count;
        }
    }
    if (!panic && s->nor_auto_cookie) {
        const FxNamedBinding *b = fx_platform_find(s, "camera.nor.redirect");
        FxResult r = (b && (b->flags & FX_BIND_PROVIDER) && s->platform->io.resource)
                         ? s->platform->io.resource(s->platform->io.context, FX_RESOURCE_AUTO_RESTORE, b, s,
                                                    0u, &s->nor_auto_cookie, 0, 0)
                         : FX_STATE;
        if (r == FX_BUDGET) r = FX_BUSY;
        if (atomic_load(&s->phase) == FX_OWNER_FAULT) result = FX_STATE;
        else if (r != FX_OK) {
            uint32_t zero = 0u;
            if (r != FX_BUSY) (void)atomic_compare_exchange_strong(&s->first_error, &zero, (uint32_t)r);
            if (result == FX_OK || r == FX_CLOSE || (result == FX_BUSY && r != FX_BUSY)) result = r;
        }
    }
    return result;
}
FxResult fx_platform_stop(FxPlatformOwner *s, uint32_t panic) {
    if (!s || !s->platform) return FX_ARGUMENT;
    uint32_t phase = atomic_load(&s->phase);
    if (phase == FX_OWNER_QUIESCED) return FX_OK;
    int wake_edge = 0;
    if (panic) {
        /* Latch before attempting either lock: native callbacks can report a
         * fault while the GUI or a resource call owns them. BUSY defers only
         * provider notification, never publication of the fault itself. */
        int latched = fx_owner_latch_fault(s, FX_STATE);
        if (!latched) return FX_OK;
        wake_edge = (latched == 1);
    } else {
        if (phase == FX_OWNER_FAULT) return FX_STATE;
        if (!fxi_ui_try_lock(s)) return FX_BUSY;
        phase = atomic_load(&s->phase);
        for (;;) {
            if (phase == FX_OWNER_FAULT || phase == FX_OWNER_QUIESCED) {
                fxi_ui_unlock(s);
                return phase == FX_OWNER_FAULT ? FX_STATE : FX_OK;
            }
            if (phase == FX_OWNER_STOPPING) break;
            if (atomic_compare_exchange_strong(&s->phase, &phase, FX_OWNER_STOPPING)) {
                wake_edge = 1;
                break;
            }
        }
        fxi_ui_unlock(s);
    }
    if(wake_edge)fx_platform_wake(s);
    if (!fxi_platform_bind_lock(s)) return FX_BUSY;
    FxResult result = stop_detach_leases(s, panic);
    fxi_platform_bind_unlock(s);
    if (panic) return result; /* Retain image, callbacks and uncertain native IO. */
    if (result != FX_OK) return result;
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (ui && atomic_load(&ui->ui_references)) return FX_BUSY;
    /* Published GUI storage and core callbacks are retained through reboot.
     * A concurrent fault takes precedence over successful ordinary cleanup. */
    phase = FX_OWNER_STOPPING;
    if (atomic_compare_exchange_strong(&s->phase, &phase, FX_OWNER_QUIESCED) || phase == FX_OWNER_QUIESCED)
        return FX_OK;
    return FX_STATE;
}
FxResult fx_platform_notify_locked(FxPlatformOwner *s, uint64_t token, uint32_t event, uint32_t value) {
    if (!s || s->phase != FX_OWNER_RUNNING) return FX_STATE;
    FxBindingLease *l = fx_binding_store_lease(&s->bindings, token);
    if (!l || l->attached != 1u) return FX_STALE;
    if (fx_platform_binding(s, l->index)->kind != FX_BIND_HOOK) return FX_CAPABILITY;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxOwnerUi *ui = fxi_owner_ui(s);
    fxi_ui_flush_cancel(s);
    FxResult r = FX_OK;
    if (s->phase != FX_OWNER_RUNNING) r = FX_STATE;
    else if (ui->event_count == fxi_ui_event_capacity(s) || ui->event_serial == UINT64_MAX) {
        atomic_fetch_add(&ui->dropped_inputs, 1u);
        r = FX_BUSY;
    } else {
        *fxi_ui_event(s, (ui->event_head + ui->event_count) % fxi_ui_event_capacity(s)) =
            (FxUiEvent){++ui->event_serial, 0u, event, value, (uint32_t)(token & 65535u)};
        ++ui->event_count;
    }
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_platform_notify(FxPlatformOwner *s, uint64_t token, uint32_t event, uint32_t value) {
    if (!s || s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (!fxi_platform_bind_lock(s)) return FX_BUSY;
    FxResult r = fx_platform_notify_locked(s, token, event, value);
    fxi_platform_bind_unlock(s);
    if (r == FX_OK) fx_platform_wake(s);
    return r;
}
