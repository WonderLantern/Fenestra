#include "port_state.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_scene.h"
#include "fenestra_resources.h"

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
extern int fx_card_port_nvm_poll(uint64_t now_ms, int force_all);
#endif
__attribute__((weak)) void fx_port_dir_snapshot_capture_io(FxPortState *s, const FxModuleDirectory *io, const FxStartupIO *startup_io);
__attribute__((weak)) int fx_port_dir_snapshot_bind_io(const FxPortState *s, const FxModuleDirectory *live_io, void *ctx_storage, uint32_t ctx_bytes, FxModuleDirectory *out_io);
__attribute__((weak)) int fx_port_dir_snapshot_index_present(const FxPortState *s);
__attribute__((weak)) void fx_port_dir_snapshot_free(FxPortState *s);
__attribute__((weak)) int fx_port_lifecycle_cache_hydrate(const FxIndexCacheEntry *cache, uint32_t cache_cnt, FxDiscoveredModule *entry, uint32_t *tier, uint32_t *mask, uint32_t *boot_flags);
__attribute__((weak)) int fx_port_lifecycle_stop_retained(FxPortState *s);

enum { FX_LOADER_SINGLE_READ_MAX = 262144u, FX_LOADER_PRELOAD_BUDGET = 4u * 1024u * 1024u,
       FX_LOADER_PREFLIGHT_MAX = 2048u, FX_LOADER_MAX_INFLIGHT = 4u };

typedef struct { int32_t fd; FxFileObserver observer; } Directory;
static uint32_t u32_le(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static FxResult dir_open(void *c) {
    Directory *d = c; d->fd = -1; char dir[12] = "A:\\FENESTRA"; dir[0] = fx_port_active_drive();
    uint32_t r = fx_port_card_dir_open(dir, &d->fd);
    return r == UINT32_C(0x80000010) ? FX_EMPTY : (r || d->fd < 0 ? FX_IO : FX_OK);
}
static FxResult dir_next(void *c, FxModuleDirectoryEntry *out) {
    Directory *d = c; uint8_t data[0x220] __attribute__((aligned(8))) = {0}; uint32_t r = fx_port_card_dir_next(d->fd, data);
    if (r == UINT32_C(0x80000030)) return FX_EMPTY;
    if (r) return FX_IO;
    memset(out, 0, sizeof(*out)); out->attributes = data[0x20e];
    out->bytes = (uint64_t)u32_le(data + 0x218) | (uint64_t)u32_le(data + 0x21c) << 32;
    fx_port_decode_module_dirent_name(data, out->name, FX_MODULE_FILE_BYTES); return FX_OK;
}
static FxResult dir_close(void *c) {
    Directory *d = c; const FxPortBoardProfile *b = fx_port_board();
    uint32_t r = (b && b->card_dir_close) ? FX_PORT_FN(b->card_dir_close, uint32_t (*)(int32_t))(d->fd) : 1u;
    d->fd = -1; return r ? FX_CLOSE : FX_OK;
}
static uint32_t card_read_loop(int32_t fd, uint8_t *out, uint32_t target, uint32_t *bytes, uint32_t max_calls) {
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->card_read) return 1u;
    for (uint32_t calls = 0u; *bytes < target;) {
        if (++calls > max_calls) return 1u;
        uint32_t done = 0u, room = target - *bytes;
        if (FX_PORT_FN(b->card_read, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(fd, out + *bytes, room, &done) || done > room) return 1u;
        *bytes += done; if (!done) break;
    }
    return 0u;
}
static FxResult module_read(void *context, const char *file, uint8_t *out, uint32_t capacity, uint32_t *bytes) {
    Directory *dir = context; const FxPortBoardProfile *b = fx_port_board(); *bytes = 0u;
    if (!b || !b->card_close || !fx_service_name(file, FX_MODULE_FILE_BYTES, 1) || !capacity || capacity > FX_NATIVE_MODULE_PACKAGE_LIMIT + 1u) return FX_ARGUMENT;
    char path[96] = "A:\\FENESTRA\\"; path[0] = fx_port_active_drive();
    uint32_t n = 0u; while (n < FX_MODULE_FILE_BYTES && file[n]) ++n;
    memcpy(path + 12u, file, n + 1u);
    int32_t fd = fx_port_card_open(path, 0, 0); FxCapacityClaim claim = fx_file_observe_open(dir->observer, fd);
    if (fd < 0) return FX_IO;
    uint32_t err = card_read_loop(fd, out, capacity, bytes, FX_READ_CALL_LIMIT * 64u);
    uint32_t closed = FX_PORT_FN(b->card_close, uint32_t (*)(int32_t))(fd);
    fx_file_observe_close(dir->observer, &claim, closed); return closed ? FX_CLOSE : (err ? FX_IO : FX_OK);
}
static void *loader_heap1_alloc(void *c, uint32_t n) { const FxPortBoardProfile *b = fx_port_board(); (void)c; return (b && b->heap_allocate) ? FX_PORT_FN(b->heap_allocate, void *(*)(uint32_t, uint32_t))(n, 1u) : 0; }
static void loader_heap1_free(void *c, void *m) { const FxPortBoardProfile *b = fx_port_board(); (void)c; if (b && b->heap_release && m) FX_PORT_FN(b->heap_release, void (*)(void *))(m); }

typedef struct { Directory *dir; const char *file; const uint8_t *data; uint32_t bytes; } MemModuleCtx;
static FxResult mem_dir_noop(void *c) { (void)c; return FX_OK; }
static FxResult mem_dir_next(void *c, FxModuleDirectoryEntry *o) { (void)c; (void)o; return FX_EMPTY; }
static int mem_same_name(const char *a, const char *b) {
    if (!a || !b) return 0;
    for (uint32_t i = 0u; i < FX_MODULE_FILE_BYTES; ++i) { if (a[i] != b[i]) return 0; if (!a[i]) return 1; }
    return 1;
}
static FxResult mem_dir_read(void *c, const char *f, uint8_t *out, uint32_t cap, uint32_t *got) {
    const MemModuleCtx *m = c;
    if (!m || !f) { if (got) *got = 0u; return FX_ARGUMENT; }
    if (!mem_same_name(f, m->file)) return module_read(m->dir, f, out, cap, got);
    if (!m->data || cap < m->bytes) { if (got) *got = 0u; return FX_BOUNDS; }
    memcpy(out, m->data, m->bytes); if (got) *got = m->bytes;
    return FX_OK;
}
static FxResult read_full_file(Directory *dir, const char *file, uint32_t expected, uint8_t **out_buf, uint32_t *out_cap) {
    *out_buf = 0; *out_cap = 0u; uint32_t cap = expected + 1u, got = 0u; uint8_t *buf = loader_heap1_alloc(0, cap);
    if (!buf) return FX_BUDGET;
    FxResult r = module_read(dir, file, buf, cap, &got);
    if (r != FX_OK || got != expected) { loader_heap1_free(0, buf); return r != FX_OK ? r : FX_BOUNDS; }
    buf[expected] = 0u; *out_buf = buf; *out_cap = cap; return FX_OK;
}
static int preflight_in_memory(const uint8_t *buf, uint32_t got, FxDiscoveredModule *entry, const uint8_t fw[32], uint32_t *tier, uint32_t *mask, uint32_t *bflags) {
    FxModule meta; FxResult chk = fx_module_preflight_metadata(buf, got, entry->bytes, fw, FX_SDK_CAPS, &meta, 0);
    if (chk != FX_OK || (meta.entry_abi != FX_MODULE_ENTRY_SERVICES && meta.entry_abi != FX_MODULE_ENTRY_NATIVE) || (meta.required_capabilities & ~(uint64_t)FX_SDK_CAPS) != 0u) return 0;
    entry->image_bytes = meta.bytes; entry->required = (uint32_t)meta.required_capabilities;
    entry->optional = meta.optional_capabilities; entry->stacks = meta.stacks; entry->entry_abi = meta.entry_abi;
    entry->period_ms = meta.period_ms ? meta.period_ms : FX_MODULE_PERIOD_DEFAULT;
    entry->budget_ms = meta.budget_ms ? meta.budget_ms : FX_MODULE_BUDGET_DEFAULT;
    entry->preflight_only = 1u; *tier = fx_module_header_lifecycle(buf, got, mask); *bflags = fx_module_classify_boot_flags(buf, got, &meta); return 1;
}
static FxResult preflight_header_only(Directory *dir, FxDiscoveredModule *entry, const uint8_t fw[32], uint32_t *tier, uint32_t *mask, uint32_t *bflags) {
    uint8_t hdr[FX_LOADER_PREFLIGHT_MAX]; uint32_t got = 0u, want = entry->bytes < FX_LOADER_PREFLIGHT_MAX ? entry->bytes : FX_LOADER_PREFLIGHT_MAX;
    FxResult r = module_read(dir, entry->file, hdr, want, &got);
    if (r != FX_OK) return r;
    return got < FX_MODULE_HEADER ? FX_BOUNDS : (preflight_in_memory(hdr, got, entry, fw, tier, mask, bflags) ? FX_OK : FX_INTEGRITY);
}

typedef struct { uint32_t slot_id; } LoaderInflight;
typedef struct { LoaderInflight items[FX_LOADER_MAX_INFLIGHT]; uint32_t count; } LoaderBatch;
typedef struct { FxPortState *state; LoaderBatch *batch; uint32_t target_max; uint64_t ticket; } BatchWait;

static int load_cancelled(void *c) { return fx_startup_service_shutting_down(fx_port_core_startup(((BatchWait *)c)->state)); }
static FxResult load_yield(void *c) {
    BatchWait *w = c; FxWorkerWait *lw = fx_port_core_loader_wait(w->state); uint32_t ex = 0u;
    if (atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u &&
        fx_worker_wait_step(lw, w->ticket, 10u, &ex) == FX_OK) return FX_OK;
    return fx_port_task_delay_ticks(1u);
}
static FxResult load_poll(void *c) {
    BatchWait *wait = c; FxPortState *s = wait->state; FxWorkerWait *lw = fx_port_core_loader_wait(s);
    if (atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) wait->ticket = fx_worker_wait_ticket(lw);
    uint32_t dst = 0u; fx_port_slot_read_enter(s);
    for (uint32_t k = 0u; k < wait->batch->count; ++k) {
        LoaderInflight item = wait->batch->items[k]; FxPortModuleWorker *w = fx_port_slot_worker(s, item.slot_id);
        if (!w) continue;
        uint32_t ph = fx_port_worker_phase(w);
        if (ph == FX_PORT_WORKER_LOADING) { wait->batch->items[dst++] = item; continue; }
        if (ph == FX_PORT_WORKER_FAULT) {
            FxResult err = (FxResult)fx_port_worker_error(w); FxPlatformOwner *ow = fx_port_slot_owner(s, item.slot_id);
            if (ow) fx_native_module_fault(ow, err == FX_OK ? FX_INTEGRITY : err);
        }
    }
    fx_port_slot_read_leave(s); wait->batch->count = dst;
    return dst > wait->target_max ? FX_BUSY : FX_OK;
}
static int drain_inflight(FxPortState *s, LoaderBatch *batch, uint32_t target_max) {
    if (!batch || batch->count <= target_max) return 0;
    FxLoadTiming *lt = fx_port_core_load_timing(s); BatchWait wait = {s, batch, target_max, 0u};
    uint64_t t_wt = fx_load_ticks_now();
    FxResult r = fx_load_sequence_wait((FxLoadSequence){&wait, load_poll, load_yield, load_cancelled});
    lt->wait_ticks += fx_load_ticks_now() - t_wt;
    return r == FX_INTERRUPTED && fx_startup_service_shutting_down(fx_port_core_startup(s));
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire), *exp = 0;
    if (p) return p;
    FxPortWorkerPool *fresh = fx_port_pool_create(FX_PORT_POOL_SLOTS, (FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}, fx_port_core_loader_wait(s));
    if (!fresh) return 0;
    if (!atomic_compare_exchange_strong_explicit(&s->worker_pool, &exp, fresh, memory_order_acq_rel, memory_order_acquire)) { fx_port_pool_destroy(fresh); return exp; }
    return fresh;
}
static void port_on_pool_reclaim(void *ctx, uint32_t slot_id, const char *id, uint32_t final_phase,
                                 uint32_t final_err, int retain_svc, FxPortServices *svc) {
    FxPortState *s = ctx; (void)svc; if (!s || slot_id >= s->capacity) return;
    FxPortModuleWorker *w = fx_port_slot_worker(s, slot_id);
    fx_port_finished_record(s, slot_id, w, id, final_phase, final_err);
    if (s->workers) __atomic_store_n(&s->workers[slot_id], (FxPortModuleWorker *)0, __ATOMIC_SEQ_CST);
    if (!retain_svc) {
        if (s->owners) __atomic_store_n(&s->owners[slot_id], (FxPlatformOwner *)0, __ATOMIC_SEQ_CST);
        if (s->services) __atomic_store_n(&s->services[slot_id], (FxPortServices *)0, __ATOMIC_SEQ_CST);
    }
    while (atomic_load_explicit(&s->slot_readers, memory_order_seq_cst) != 0u) (void)fx_port_task_delay_ticks(1u);
    FxWorkerWait *lw = fx_port_core_loader_wait(s); if (lw && atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(lw);
}
static void resident_wake(void *c) { fx_worker_wait_signal(c); }
static FxResult resident_owner_ready(void *c, FxPlatformOwner *owner) {
    FxPortState *s = c; FxWorkerWait *lw = fx_port_core_loader_wait(s); owner->capacity = fx_port_core_capacity(s);
    if (atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) { owner->wake_context = lw; atomic_store_explicit(&owner->wake_callback, (uintptr_t)resident_wake, memory_order_release); }
    return fx_ui_dispatch_register(fx_port_core_ui_dispatch(s), owner);
}
static void seed_accounting(FxPortState *s) {
    FxSharedAccounts *acc = fx_port_core_accounts(s);
    if (atomic_load_explicit(&acc->ready, memory_order_acquire)) return;
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxNativeUiDispatch *uid = fx_port_core_ui_dispatch(s); FxCapacityRegistry *cap = fx_port_core_capacity(s); FxWorkerWait *lw = fx_port_core_loader_wait(s);
    (void)fx_shared_accounts_init(acc, mem, (uint32_t)sizeof(*s), (uint32_t)sizeof(uid->tasks));
    fx_linux_account(fx_port_core_linux(s), fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux")));
    fx_linux_account_packets(fx_port_core_linux(s), mem, fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux.packets")), fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux.metadata")));
    if (fx_port_ui_space_ready(s) == FX_OK) (void)fx_platform_capacity_init(cap, fx_port_core_capacity_domains(s), mem, fx_account_observer(fx_shared_account_row(&acc->state, "capacity.metadata")), fx_port_core_ui_space(s));
    if (!atomic_load_explicit(&lw->initialized, memory_order_acquire)) (void)fx_worker_wait_init(lw, fx_platform_target(), 10u);
    lw->event_capacity = fx_capacity_find(cap, "rtos.events");
    fx_port_core_hooks(s)->page_observer = fx_account_observer(&acc->pages);
    fx_port_core_hooks(s)->owner_account = fx_account_hook_storage; uid->tasks.owner_account = fx_account_task_storage;
    for (const FxNativeTextBank *b = atomic_load_explicit(&s->text_bank, memory_order_seq_cst); b; b = b->previous)
        fx_retained_account(fx_shared_text_account(acc), (_Atomic uint32_t *)&b->accounted, b->bytes);
    fx_native_apps_account_retained(atomic_load_explicit(&s->apps, memory_order_seq_cst));
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_seq_cst);
    if (m) {
        fx_retained_account(fx_shared_ui_account(acc), &s->management_accounted, (uint32_t)sizeof(*m));
        fx_native_ui_account_retained(&m->ui);
        (void)fx_module_manager_account(&m->manager, fx_account_observer(&acc->indexes), fx_account_observer(&acc->inspect));
    }
    if (atomic_load_explicit(&s->task_stack, memory_order_seq_cst)) fx_retained_account(fx_shared_loader_account(acc), &s->stack_accounted, 65536u + 16u);
    atomic_fetch_or(&acc->state.flags, FX_ACCOUNT_SEEDED);
}
static void advance_modules(FxPortState *s, uint32_t slot) {
    uint32_t cur = atomic_load_explicit(&s->modules, memory_order_acquire);
    while (slot + 1u > cur && !atomic_compare_exchange_weak_explicit(&s->modules, &cur, slot + 1u, memory_order_release, memory_order_acquire)) {}
}
static int start_worker_module(FxPortState *s, uint32_t i, FxDiscoveredModule *entry,
                               uint8_t *preloaded, uint32_t preloaded_capacity, LoaderBatch *batch) {
    FxIndexMemory h1 = {0, loader_heap1_alloc, loader_heap1_free}, mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxExecLayout layout; FxResult mod_r = fx_port_session_layout_stacks(entry->bytes, entry->image_bytes, entry->stacks, &layout);
    if (mod_r != FX_OK) { if (preloaded) loader_heap1_free(0, preloaded); advance_modules(s, i); return 0; }
    uint32_t bytes = fx_port_worker_bytes(), session_bytes = layout.bytes + 4096u;
    void *w = fx_port_allocate(bytes), *session = fx_port_allocate(session_bytes);
    FxPortServices *services = fx_port_allocate((uint32_t)sizeof(*services));
    if (!w || !session || !services) {
        if (preloaded) loader_heap1_free(0, preloaded);
        if (w) fx_port_release(w);
        if (session) fx_port_release(session);
        if (services) fx_port_release(services);
        advance_modules(s, i); return 0;
    }
    memset(w, 0, bytes); memset(services, 0, sizeof(*services));
    memset((void *)(((uintptr_t)session + 4095u) & ~(uintptr_t)4095u), 0, (size_t)layout.private_tables);
    uint32_t caps = (entry->required | (uint32_t)entry->optional) & FX_SDK_CAPS;
    mod_r = fx_runtime_accounts_init(&services->accounting, i + 1u, 1u, mem);
    if (mod_r == FX_OK) { services->accounting.state.shared = &fx_port_core_accounts(s)->state; mod_r = fx_port_services_init(services, i + 1u, 1u, caps); }
    if (mod_r == FX_OK) {
        services->platform.accounting = &services->accounting.state; services->platform.capacity = fx_port_core_capacity(s); fx_account_owner_bind(&services->platform);
        if (caps & FX_SDK_MENU) mod_r = fx_ui_dispatch_register(fx_port_core_ui_dispatch(s), &services->platform);
    }
    if (mod_r != FX_OK) {
        if (preloaded) loader_heap1_free(0, preloaded);
        fx_platform_destroy_ui(&services->platform); (void)fx_account_destroy(&services->accounting.state);
        fx_port_release(services); fx_port_release(session); fx_port_release(w); advance_modules(s, i); return 0;
    }
    __atomic_store_n(&s->owners[i], &services->platform, __ATOMIC_RELEASE); __atomic_store_n(&s->services[i], services, __ATOMIC_RELEASE);
    (void)fx_account_acquire(&services->accounting.allocation, (uint64_t)bytes + session_bytes + sizeof(*services), 3u, 1u);
    FxLoadTiming *lt = fx_port_core_load_timing(s); uint64_t t_st = fx_load_ticks_now();
    FxServiceBackend backend = {services, fx_port_service_call, fx_port_service_stop}; int pooled = 0;
    if (!(caps & FX_SDK_MENU)) {
        FxPortWorkerPool *pool = fx_port_ensure_worker_pool(s); FxPortModuleWorker *pw = 0;
        if (pool) {
            mod_r = fx_port_worker_init_pooled(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps, backend, fx_port_core_loader_wait(s), preloaded, preloaded_capacity, h1, &pw);
            pooled = 1;
            if (mod_r == FX_OK) {
                __atomic_store_n(&s->workers[i], pw, __ATOMIC_RELEASE); advance_modules(s, i);
                FxPortPoolJob job = {pw, session, session_bytes, services, 1u, 0u, i, mem, port_on_pool_reclaim, s};
                if (fx_port_pool_submit(pool, &job) != FX_OK) mod_r = fx_port_worker_launch_standalone(pw);
            } else preloaded = 0;
        }
    }
    if (!pooled) mod_r = preloaded
        ? fx_port_worker_start_preloaded(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps, backend, fx_port_core_loader_wait(s), preloaded, preloaded_capacity, h1, &s->workers[i])
        : fx_port_worker_start_wait(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps, backend, fx_port_core_loader_wait(s), &s->workers[i]);
    lt->start_ticks += fx_load_ticks_now() - t_st;
    if (mod_r != FX_OK && !fx_port_slot_worker(s, i)) { (void)fx_account_release(&services->accounting.allocation, (uint64_t)bytes + session_bytes, 2u, 1u); fx_port_release(session); fx_port_release(w); }
    advance_modules(s, i);
    if (mod_r != FX_OK) { fx_native_module_fault(&services->platform, mod_r); return 0; }
    if (batch && batch->count < FX_LOADER_MAX_INFLIGHT) { batch->items[batch->count++] = (LoaderInflight){i}; return 0; }
    LoaderBatch one = {.items = {{i}}, .count = 1u}; return drain_inflight(s, &one, 0u);
}

static void loader_fail(FxPortState *s, FxResult err) { atomic_store(&s->error, (uint32_t)err); atomic_store(&s->phase, 3u); }
typedef struct { FxDiscoveredModule entry; uint8_t *preloaded; uint32_t preloaded_cap, tier, trigger_mask, boot_flags; uint8_t active, launched; } BootPlanItem;
struct FxPortBootPlan {
    BootPlanItem *items; FxIndexCacheEntry *scanned;
    uint32_t count, early_count, deferred_count, scanned_cnt, next_deferred;
    uint64_t dir_fp; uint8_t target_sha[32], cache_hit, nvm_latched;
    LoaderBatch deferred_batch;
};
static int plan_entry_one(FxPortState *s, Directory *dir, const FxPlatform *plat, FxPortBootPlan *plan, const FxIndexCacheEntry *cached, uint32_t cached_cnt, uint32_t i, const FxDiscoveredModule *src, uint32_t *preload_used) {
    BootPlanItem *it = &plan->items[i]; it->entry = *src;
    if (!it->entry.enabled) { advance_modules(s, i); return 0; }
    if (plan->cache_hit) {
        if (fx_port_lifecycle_try_cached(s, cached, cached_cnt, i, &it->entry)) return 0;
        if (fx_port_lifecycle_cache_hydrate && fx_port_lifecycle_cache_hydrate(cached, cached_cnt, &it->entry, &it->tier, &it->trigger_mask, &it->boot_flags)) {
            it->active = 1u; if (it->boot_flags & FX_INDEX_CACHE_FLAG_EARLY) ++plan->early_count; else ++plan->deferred_count;
            return 0;
        }
    }
    FxLoadTiming *lt = fx_port_core_load_timing(s); uint64_t t_pre = fx_load_ticks_now();
    FxResult pre_r = FX_OK; uint8_t *buf = 0; uint32_t bcap = 0u;
    if (it->entry.bytes <= FX_LOADER_SINGLE_READ_MAX) {
        pre_r = read_full_file(dir, it->entry.file, it->entry.bytes, &buf, &bcap);
        if (pre_r == FX_OK) {
            ++lt->single_open_hits; ++lt->single_read_hits;
            if (!preflight_in_memory(buf, it->entry.bytes, &it->entry, plat->module_identity, &it->tier, &it->trigger_mask, &it->boot_flags)) { loader_heap1_free(0, buf); buf = 0; pre_r = FX_INTEGRITY; }
        } else if (pre_r == FX_BUDGET) pre_r = preflight_header_only(dir, &it->entry, plat->module_identity, &it->tier, &it->trigger_mask, &it->boot_flags);
    } else pre_r = preflight_header_only(dir, &it->entry, plat->module_identity, &it->tier, &it->trigger_mask, &it->boot_flags);
    lt->preflight_ticks += fx_load_ticks_now() - t_pre;
    if (pre_r == FX_CLOSE) { if (buf) loader_heap1_free(0, buf); loader_fail(s, FX_CLOSE); return 1; }
    if (pre_r != FX_OK) { if (buf) loader_heap1_free(0, buf); advance_modules(s, i); return 0; }
    fx_port_lifecycle_record_scan(plan->scanned, &plan->scanned_cnt, &it->entry, it->tier, it->trigger_mask);
    if (plan->scanned && plan->scanned_cnt) plan->scanned[plan->scanned_cnt - 1u].boot_flags = it->boot_flags;
    if (it->tier == FX_MODULE_TIER_DORMANT || it->tier == FX_MODULE_TIER_ON_DEMAND) {
        if (buf) loader_heap1_free(0, buf);
        if (it->tier == FX_MODULE_TIER_ON_DEMAND) (void)fx_port_lifecycle_register_ondemand(s, &it->entry, it->trigger_mask);
        advance_modules(s, i); return 0;
    }
    if (buf) {
        if (*preload_used + bcap <= FX_LOADER_PRELOAD_BUDGET) { it->preloaded = buf; it->preloaded_cap = bcap; *preload_used += bcap; }
        else loader_heap1_free(0, buf);
    }
    it->active = 1u; if (it->boot_flags & FX_INDEX_CACHE_FLAG_EARLY) ++plan->early_count; else ++plan->deferred_count;
    return 0;
}
static int launch_planned_item(FxPortState *s, FxPortBootPlan *plan, uint32_t i, LoaderBatch *batch) {
    BootPlanItem *it = &plan->items[i];
    if (!it->active || it->launched) return 0;
    it->launched = 1u;
    if (!plan->nvm_latched) {
        uint64_t t_nvm = fx_load_ticks_now();
        int nvm_rc = fx_port_nvm_guard_latch();
        fx_port_core_load_timing(s)->nvm_latch_ticks += fx_load_ticks_now() - t_nvm;
        if (nvm_rc != FX_OK) { loader_fail(s, (FxResult)nvm_rc); return 1; }
        plan->nvm_latched = 1u;
    }
    FxLoadTiming *lt = fx_port_core_load_timing(s); const FxPlatform *plat = fx_platform_target();
    Directory dir = {.fd = -1, .observer = fx_capacity_file_observer(fx_port_core_capacity(s))};
    uint8_t *pre = it->preloaded; uint32_t pcap = it->preloaded_cap; it->preloaded = 0; it->preloaded_cap = 0u;
    if (plan->cache_hit && !pre && it->entry.bytes <= FX_LOADER_SINGLE_READ_MAX) {
        FxResult rr = read_full_file(&dir, it->entry.file, it->entry.bytes, &pre, &pcap);
        if (rr == FX_CLOSE) { loader_fail(s, FX_CLOSE); return 1; }
        if (rr != FX_OK && rr != FX_BUDGET) { advance_modules(s, i); return 0; }
        if (pre) { ++lt->single_open_hits; ++lt->single_read_hits; }
    }
    ++lt->modules_accepted;
    if (it->entry.entry_abi == FX_MODULE_ENTRY_NATIVE) {
        FxResidentHost host = fx_native_resident_host(plat); host.context = s; host.prepare_owner = resident_owner_ready;
        MemModuleCtx mctx = {&dir, it->entry.file, pre, it->entry.bytes};
        FxModuleDirectory mio = pre ? (FxModuleDirectory){&mctx, mem_dir_noop, mem_dir_next, mem_dir_noop, mem_dir_read}
                                    : (FxModuleDirectory){&dir, dir_open, dir_next, dir_close, module_read};
        uint64_t t_res = fx_load_ticks_now(); FxResident *res = 0;
        FxResult mod_r = fx_resident_start(&res, plat, &it->entry, i + 1u, 1u, &mio, host);
        lt->start_ticks += fx_load_ticks_now() - t_res;
        if (pre) loader_heap1_free(0, pre);
        FxPlatformOwner *ro = res ? fx_resident_owner(res) : 0;
        if (res) { __atomic_store_n(&s->residents[i], res, __ATOMIC_RELEASE); __atomic_store_n(&s->owners[i], ro, __ATOMIC_RELEASE); }
        advance_modules(s, i);
        if (res && (mod_r != FX_OK || atomic_load_explicit(&ro->phase, memory_order_acquire) == FX_OWNER_FAULT)) {
            fx_resident_request_stop(res, 1u); FxWorkerWait *lw = fx_port_core_loader_wait(s);
            if (atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(lw);
        }
        if (mod_r == FX_CLOSE) { loader_fail(s, FX_CLOSE); return 1; }
        if (it->tier == FX_MODULE_TIER_ONESHOT && mod_r == FX_OK) fx_port_lifecycle_try_reclaim_el1(s, i, it->entry.id);
        return 0;
    }
    if (batch && batch->count >= FX_LOADER_MAX_INFLIGHT && drain_inflight(s, batch, FX_LOADER_MAX_INFLIGHT - 1u)) { if (pre) loader_heap1_free(0, pre); return 1; }
    return start_worker_module(s, i, &it->entry, pre, pcap, batch);
}
void fx_port_boot_plan_abort(FxPortState *s, FxPortBootPlan *plan, int mark_phase_done) {
    if (plan) {
        if (plan->items) {
            for (uint32_t i = 0u; i < plan->count; ++i)
                if (plan->items[i].preloaded) { loader_heap1_free(0, plan->items[i].preloaded); plan->items[i].preloaded = 0; }
            fx_port_release(plan->items);
        }
        if (plan->scanned) fx_port_release(plan->scanned);
        fx_port_release(plan);
    }
    if (!s) return;
    if (s->boot_plan == plan) s->boot_plan = 0;
    if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
    if (mark_phase_done) { uint32_t loading = 1u; (void)atomic_compare_exchange_strong(&s->phase, &loading, 2u); }
}
void fx_port_dir_snapshot_capture(FxPortState *s) {
    if (!s || !fx_port_dir_snapshot_capture_io) return;
    Directory dir = {.fd = -1, .observer = fx_capacity_file_observer(fx_port_core_capacity(s))};
    FxModuleDirectory io = {&dir, dir_open, dir_next, dir_close, module_read}; FxStartupService *st = fx_port_core_startup(s);
    fx_port_dir_snapshot_capture_io(s, &io, st ? &st->io : 0);
}
FxPortBootPlan *fx_port_boot_plan_begin(FxPortState *s, uint32_t *early_out, uint32_t *deferred_out) {
    if (early_out) *early_out = 0u; if (deferred_out) *deferred_out = 0u; seed_accounting(s);
    FxSharedAccounts *acc = fx_port_core_accounts(s); FxLoadTiming *lt = fx_port_core_load_timing(s);
    FxModuleInventory inv = {0}; Directory dir = {.fd = -1, .observer = fx_capacity_file_observer(fx_port_core_capacity(s))};
    FxModuleDirectory io = {&dir, dir_open, dir_next, dir_close, module_read}, snap_io = {0};
    uintptr_t snap_ctx[4]; const FxModuleDirectory *use_io = &io; const FxPlatform *plat = fx_platform_target();
    if (fx_port_dir_snapshot_bind_io && fx_port_dir_snapshot_bind_io(s, &io, snap_ctx, (uint32_t)sizeof(snap_ctx), &snap_io)) use_io = &snap_io;
    lt->cntfrq_hz = fx_load_frq_hz(); lt->hw_crc32_used = fx_load_hw_crc32_present();
    lt->discover_ticks = lt->preflight_ticks = lt->io_ticks = lt->start_ticks = lt->wait_ticks = 0u;
    lt->cache_load_ticks = lt->nvm_latch_ticks = lt->early_load_ticks = lt->deferred_load_ticks = lt->cache_save_ticks = 0u;
    lt->modules_enumerated = lt->modules_accepted = lt->single_open_hits = lt->single_read_hits = lt->early_modules = lt->deferred_modules = lt->cache_hit = lt->blind_opens_skipped = 0u;
    uint64_t t_disc = fx_load_ticks_now(); FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxResult r = fx_modules_discover_accounted_ex(use_io, plat->module_identity, FX_SDK_CAPS, s->scratch, sizeof(s->scratch), &inv, mem, fx_account_observer(&acc->indexes), fx_account_observer(&acc->inspect), FX_DISCOVER_ENUMERATE_ONLY);
    lt->discover_ticks = fx_load_ticks_now() - t_disc; lt->modules_enumerated = inv.count;
    if (r == FX_OK && inv.count > FX_MODULE_OWNER_LIMIT) r = FX_BUDGET;
    if (r == FX_OK && inv.count) {
        uint32_t pb = inv.count * 4u * (uint32_t)sizeof(uintptr_t), bytes = pb + inv.count * (uint32_t)sizeof(FxPortFinishedSlot);
        s->workers = fx_port_allocate(bytes);
        if (!s->workers) r = FX_BUDGET;
        else {
            FxAllocationObserver obs = fx_account_observer(&acc->loader); fx_allocation_observe(obs, bytes, FX_ALLOC_REQUESTED);
            memset(s->workers, 0, bytes); s->services = (FxPortServices **)(s->workers + inv.count);
            s->residents = (FxResident **)(s->services + inv.count); s->owners = (FxPlatformOwner **)(s->residents + inv.count);
            s->finished = (FxPortFinishedSlot *)((uint8_t *)s->workers + pb); s->capacity = inv.count; fx_allocation_observe(obs, bytes, FX_ALLOC_PUBLISHED);
        }
    }
    if (r != FX_OK && r != FX_EMPTY) { fx_modules_destroy(&inv); if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s); loader_fail(s, r); return 0; }
    FxPortBootPlan *plan = fx_port_allocate((uint32_t)sizeof(*plan));
    if (!plan) { fx_modules_destroy(&inv); if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s); loader_fail(s, FX_BUDGET); return 0; }
    memset(plan, 0, sizeof(*plan)); plan->count = inv.count; memcpy(plan->target_sha, plat->module_identity, 32u);
    plan->dir_fp = fx_index_cache_fingerprint(inv.entries, inv.count);
    FxIndexCacheEntry *cached = 0; uint32_t cached_cnt = 0u, preload_used = 0u;
    if (inv.count > 0u && fx_port_dir_snapshot_index_present && fx_port_dir_snapshot_index_present(s) == 0) ++lt->blind_opens_skipped;
    uint64_t t_cl = fx_load_ticks_now();
    int hit = (inv.count > 0u && fx_port_lifecycle_cache_load(s, inv.entries, inv.count, plat->module_identity, &cached, &cached_cnt) == FX_OK);
    lt->cache_load_ticks += fx_load_ticks_now() - t_cl; lt->cache_hit = hit ? 1u : 0u; plan->cache_hit = hit ? 1u : 0u;
    if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
    if (inv.count > 0u) {
        plan->items = fx_port_allocate(inv.count * (uint32_t)sizeof(BootPlanItem));
        if (!plan->items) { if (cached) fx_port_release(cached); fx_modules_destroy(&inv); fx_port_boot_plan_abort(s, plan, 0); loader_fail(s, FX_BUDGET); return 0; }
        memset(plan->items, 0, inv.count * (uint32_t)sizeof(BootPlanItem));
        if (!hit && inv.count <= FX_INDEX_CACHE_MAX) plan->scanned = fx_port_allocate(inv.count * (uint32_t)sizeof(*plan->scanned));
    }
    FxStartupService *startup = fx_port_core_startup(s); int failed = 0;
    for (uint32_t i = 0u; i < inv.count && !fx_startup_service_shutting_down(startup); ++i)
        if (plan_entry_one(s, &dir, plat, plan, cached, cached_cnt, i, &inv.entries[i], &preload_used)) { failed = 1; break; }
    if (cached) fx_port_release(cached); fx_modules_destroy(&inv);
    if (failed) { fx_port_boot_plan_abort(s, plan, 0); return 0; }
    lt->early_modules = plan->early_count; lt->deferred_modules = plan->deferred_count;
    if (early_out) *early_out = plan->early_count; if (deferred_out) *deferred_out = plan->deferred_count;
    return plan;
}
int fx_port_boot_plan_run_early(FxPortState *s, FxPortBootPlan *plan) {
    if (!s || !plan || !plan->early_count) return 0;
    FxStartupService *startup = fx_port_core_startup(s); LoaderBatch batch = {0};
    for (uint32_t i = 0u; i < plan->count && !fx_startup_service_shutting_down(startup); ++i) {
        if (!plan->items[i].active || !(plan->items[i].boot_flags & FX_INDEX_CACHE_FLAG_EARLY)) continue;
        if (launch_planned_item(s, plan, i, &batch)) break;
    }
    return drain_inflight(s, &batch, 0u);
}
int fx_port_boot_plan_step_deferred(FxPortState *s, FxPortBootPlan *plan) {
    if (!s || !plan) return 0;
    FxStartupService *startup = fx_port_core_startup(s); uint32_t launched = 0u;
    while (plan->next_deferred < plan->count && launched < FX_LOADER_MAX_INFLIGHT && !fx_startup_service_shutting_down(startup)) {
        uint32_t i = plan->next_deferred++;
        if (!plan->items[i].active || (plan->items[i].boot_flags & FX_INDEX_CACHE_FLAG_EARLY)) continue;
        ++launched; if (launch_planned_item(s, plan, i, &plan->deferred_batch)) break;
    }
    if (plan->next_deferred < plan->count && !fx_startup_service_shutting_down(startup) && atomic_load(&s->phase) != 3u) return 1;
    (void)drain_inflight(s, &plan->deferred_batch, 0u);
    uint32_t loading = 1u; (void)atomic_compare_exchange_strong(&s->phase, &loading, 2u);
    if (!fx_startup_service_shutting_down(startup) && atomic_load(&s->phase) == 2u && plan->scanned && plan->scanned_cnt) {
        uint64_t t_cs = fx_load_ticks_now();
        fx_port_lifecycle_cache_save(s, plan->scanned, plan->scanned_cnt, plan->target_sha, plan->dir_fp);
        fx_port_core_load_timing(s)->cache_save_ticks += fx_load_ticks_now() - t_cs;
    }
    fx_port_boot_plan_abort(s, plan, 0);
    if (!fx_startup_service_shutting_down(startup)) fx_port_refresh_core(s);
    return 0;
}
void fx_port_load_once(FxPortState *s) {
    FxPortBootPlan *plan = fx_port_boot_plan_begin(s, 0, 0);
    if (!plan) return;
    (void)fx_port_boot_plan_run_early(s, plan);
    while (fx_port_boot_plan_step_deferred(s, plan)) {}
}
FxResult fx_port_start_modules(void *context) {
    FxPortState *s = context; if (fx_startup_service_shutting_down(fx_port_core_startup(s))) return FX_STATE;
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (m) { FxResult r = fx_module_manager_freeze(&m->manager); if (r != FX_OK) return r; }
    uint32_t zero = 0u; if (!atomic_compare_exchange_strong(&s->activation, &zero, 1u)) return FX_STATE;
    atomic_store(&s->phase, 1u); fx_port_load_once(s);
    return atomic_load(&s->phase) == 2u ? FX_OK : FX_IO;
}
FxResult fx_port_startup_health(void *context) {
    FxPortState *s = context; uint32_t mphase = atomic_load_explicit(&s->phase, memory_order_acquire);
    if (mphase < 2u) return FX_BUSY;
    if (mphase > 2u) { uint32_t err = atomic_load_explicit(&s->error, memory_order_acquire); return err ? (FxResult)err : FX_IO; }
    int pending = 0; fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < atomic_load(&s->modules); ++i) {
        FxResident *res = fx_port_slot_resident(s, i);
        if (res) { if (fx_resident_phase(res) == FX_RESIDENT_LOADING) pending = 1; continue; }
        FxPortModuleWorker *w = fx_port_slot_worker(s, i);
        if (w && fx_port_worker_phase(w) == FX_PORT_WORKER_LOADING) pending = 1;
    }
    fx_port_slot_read_leave(s); return pending ? FX_BUSY : FX_OK;
}
FxResult fx_port_startup_stop(void *context, uint32_t ep) {
    FxPortState *s = context; FxStartupService *startup = fx_port_core_startup(s);
    if (!fx_sd_same_active(&startup->shutdown_epoch, ep)) return FX_BUSY;
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (m) fx_module_manager_shutdown(&m->manager);
    fx_port_ptp_set_enabled(s, 0); fx_port_lifecycle_shutdown(s);
    int pending = !fx_rtos_quiesced() || !fx_linux_quiesced() || !fx_port_observation_quiesced(s), pool_busy = 0;
    FxPortWorkerPool *pool = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (pool) { fx_port_pool_shutdown(pool); FxPortPoolStats pst; fx_port_pool_stats(pool, &pst); if (pst.busy) { pool_busy = 1; pending = 1; } }
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < atomic_load(&s->modules); ++i) {
        FxResident *res = fx_port_slot_resident(s, i);
        if (res) {
            fx_resident_request_stop(res, 0u); FxResult pr = fx_resident_poll(res); FxPlatformOwner *ro = fx_resident_owner(res);
            fx_native_scene_poll(ro); uint32_t rph = fx_resident_phase(res);
            if (pr == FX_BUSY || fx_native_scene_needs_poll(ro) || (rph != FX_RESIDENT_STOPPED && rph != FX_RESIDENT_FAULT)) pending = 1;
            continue;
        }
        FxPortModuleWorker *w = fx_port_slot_worker(s, i); FxPortServices *svc = fx_port_slot_service(s, i);
        if (w) { fx_port_worker_shutdown(w); if ((svc && fx_native_scene_needs_poll(&svc->platform)) || !fx_port_worker_quiesced(w)) pending = 1; }
        else if (svc && !pool_busy && fx_port_stop_retained_service(svc)) pending = 1;
    }
    fx_port_slot_read_leave(s);
    if (!pool_busy && fx_port_lifecycle_stop_retained && fx_port_lifecycle_stop_retained(s)) pending = 1;
    if (pending) return FX_BUSY;
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->nvm && atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire) == 1u) {
        if (!fx_sd_cleanup_open(&startup->shutdown_epoch, ep)) return FX_TIMEOUT;
        int nvm_rc = FX_BUSY;
        for (uint32_t i = 0u; i < 250u && fx_sd_cleanup_open(&startup->shutdown_epoch, ep); ++i) {
            nvm_rc = fx_card_port_nvm_poll(0u, 1); if (nvm_rc != FX_BUSY) break;
            (void)fx_port_task_delay_ticks(2u);
        }
        return nvm_rc == FX_BUSY ? FX_TIMEOUT : (FxResult)nvm_rc;
    }
#endif
    return FX_OK;
}
uint64_t fx_port_startup_token(void *context) { (void)context; uint64_t c; __asm__ volatile("mrs %0,cntpct_el0" : "=r"(c)); return c; }
