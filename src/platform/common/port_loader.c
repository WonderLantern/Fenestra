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

typedef struct { int32_t fd; FxFileObserver observer; } Directory;
static uint32_t u32_le(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static FxResult dir_open(void *context) {
    Directory *d = context; d->fd = -1;
    char dir[12] = "A:\\FENESTRA"; dir[0] = fx_port_active_drive();
    uint32_t r = fx_port_card_dir_open(dir, &d->fd);
    return r == UINT32_C(0x80000010) ? FX_EMPTY : r || d->fd < 0 ? FX_IO : FX_OK;
}
static FxResult dir_next(void *context, FxModuleDirectoryEntry *out) {
    Directory *d = context; uint8_t data[0x220] __attribute__((aligned(8))) = {0};
    uint32_t r = fx_port_card_dir_next(d->fd, data);
    if (r == UINT32_C(0x80000030)) return FX_EMPTY;
    if (r) return FX_IO;
    memset(out, 0, sizeof(*out)); out->attributes = data[0x20e];
    out->bytes = (uint64_t)u32_le(data + 0x218) | (uint64_t)u32_le(data + 0x21c) << 32;
    fx_port_decode_module_dirent_name(data, out->name, FX_MODULE_FILE_BYTES);
    return FX_OK;
}
static FxResult dir_close(void *context) {
    Directory *d = context; const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->card_dir_close) { d->fd = -1; return FX_CLOSE; }
    uint32_t r = FX_PORT_FN(b->card_dir_close, uint32_t (*)(int32_t))(d->fd); d->fd = -1;
    return r ? FX_CLOSE : FX_OK;
}
static uint32_t card_read_loop(int32_t fd, uint8_t *out, uint32_t target, uint32_t *bytes, uint32_t max_calls) {
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->card_read) return 1u;
    for (uint32_t calls = 0u; *bytes < target;) {
        if (++calls > max_calls) return 1u;
        uint32_t done = 0u, room = target - *bytes;
        uint32_t err = FX_PORT_FN(b->card_read, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(fd, out + *bytes, room, &done);
        if (err || done > room) return 1u;
        *bytes += done; if (!done) break;
    }
    return 0u;
}
static FxResult module_read(void *context, const char *file, uint8_t *out, uint32_t capacity, uint32_t *bytes) {
    Directory *directory = context; const FxPortBoardProfile *b = fx_port_board(); *bytes = 0u;
    if (!b || !b->card_close || !fx_service_name(file, FX_MODULE_FILE_BYTES, 1) || !capacity || capacity > FX_NATIVE_MODULE_PACKAGE_LIMIT + 1u) return FX_ARGUMENT;
    char path[96] = "A:\\FENESTRA\\"; path[0] = fx_port_active_drive();
    uint32_t n = 0u; while (n < FX_MODULE_FILE_BYTES && file[n]) ++n;
    memcpy(path + 12u, file, n + 1u);
    int32_t fd = fx_port_card_open(path, 0, 0);
    FxCapacityClaim claim = fx_file_observe_open(directory->observer, fd);
    if (fd < 0) return FX_IO;
    uint32_t error = card_read_loop(fd, out, capacity, bytes, FX_READ_CALL_LIMIT * 64u);
    uint32_t closed = FX_PORT_FN(b->card_close, uint32_t (*)(int32_t))(fd);
    fx_file_observe_close(directory->observer, &claim, closed);
    return closed ? FX_CLOSE : error ? FX_IO : FX_OK;
}
typedef struct { Directory *dir; const char *file; int32_t fd; FxCapacityClaim claim; uint8_t hdr[FX_MODULE_HEADER_MAX]; uint32_t hdr_bytes, tier, trigger_mask; } SingleOpenCtx;
/* R20-01: propagate native CARD_CLOSE failure (FX_CLOSE) instead of silently swallowing it. */
static FxResult single_open_close(SingleOpenCtx *sc) {
    if (sc->fd >= 0) {
        const FxPortBoardProfile *b = fx_port_board();
        uint32_t closed = (b && b->card_close) ? FX_PORT_FN(b->card_close, uint32_t (*)(int32_t))(sc->fd) : 1u;
        fx_file_observe_close(sc->dir->observer, &sc->claim, closed); sc->fd = -1;
        if (closed) return FX_CLOSE;
    }
    return FX_OK;
}
static FxResult single_open_preflight(SingleOpenCtx *sc, Directory *dir, FxDiscoveredModule *entry, const uint8_t firmware[32], uint64_t capabilities) {
    memset(sc, 0, sizeof(*sc)); sc->dir = dir; sc->file = entry->file; sc->fd = -1;
    if (!fx_service_name(entry->file, FX_MODULE_FILE_BYTES, 1) || entry->bytes <= FX_MODULE_HEADER || entry->bytes > FX_NATIVE_MODULE_PACKAGE_LIMIT) return FX_ARGUMENT;
    char path[96] = "A:\\FENESTRA\\"; path[0] = fx_port_active_drive();
    uint32_t n = 0u; while (n < FX_MODULE_FILE_BYTES && entry->file[n]) ++n;
    memcpy(path + 12u, entry->file, n + 1u);
    sc->fd = fx_port_card_open(path, 0, 0); sc->claim = fx_file_observe_open(dir->observer, sc->fd);
    if (sc->fd < 0) return FX_IO;
    uint32_t want = entry->bytes < FX_MODULE_HEADER_MAX ? entry->bytes : FX_MODULE_HEADER_MAX;
    if (card_read_loop(sc->fd, sc->hdr, want, &sc->hdr_bytes, FX_READ_CALL_LIMIT)) { FxResult cr = single_open_close(sc); return cr != FX_OK ? cr : FX_IO; }
    if (sc->hdr_bytes < FX_MODULE_HEADER) { FxResult cr = single_open_close(sc); return cr != FX_OK ? cr : FX_BOUNDS; }
    FxModule meta; FxResult chk = fx_module_preflight_metadata(sc->hdr, sc->hdr_bytes, entry->bytes, firmware, capabilities, &meta, 0);
    if (chk != FX_OK || (meta.entry_abi != FX_MODULE_ENTRY_SERVICES && meta.entry_abi != FX_MODULE_ENTRY_NATIVE) || (meta.required_capabilities & ~capabilities) != 0u) {
        FxResult cr = single_open_close(sc); return cr != FX_OK ? cr : (chk != FX_OK ? chk : FX_CAPABILITY);
    }
    entry->image_bytes = meta.bytes; entry->required = (uint32_t)meta.required_capabilities;
    entry->optional = meta.optional_capabilities; entry->stacks = meta.stacks; entry->entry_abi = meta.entry_abi;
    entry->period_ms = meta.period_ms ? meta.period_ms : FX_MODULE_PERIOD_DEFAULT;
    entry->budget_ms = meta.budget_ms ? meta.budget_ms : FX_MODULE_BUDGET_DEFAULT;
    entry->preflight_only = 1u;
    sc->tier = fx_module_header_lifecycle(sc->hdr, sc->hdr_bytes, &sc->trigger_mask);
    return FX_OK;
}
static int single_open_same_name(const char *a, const char *b) {
    if (!a || !b) return 0;
    for (uint32_t i = 0u; i < FX_MODULE_FILE_BYTES; ++i) { if (a[i] != b[i]) return 0; if (!a[i]) return 1; }
    return 0;
}
static FxResult single_open_read(void *context, const char *file, uint8_t *out, uint32_t capacity, uint32_t *bytes) {
    SingleOpenCtx *sc = context; *bytes = 0u;
    if (sc->fd < 0 || !single_open_same_name(file, sc->file) || capacity < sc->hdr_bytes) return module_read(sc->dir, file, out, capacity, bytes);
    memcpy(out, sc->hdr, sc->hdr_bytes); *bytes = sc->hdr_bytes;
    uint32_t error = card_read_loop(sc->fd, out, capacity, bytes, FX_READ_CALL_LIMIT * 64u);
    FxResult cr = single_open_close(sc);
    return cr != FX_OK ? cr : (error ? FX_IO : FX_OK);
}

enum { FX_LOADER_MAX_INFLIGHT = 4u };
typedef struct { uint32_t slot_id; } LoaderInflight;
typedef struct { LoaderInflight items[FX_LOADER_MAX_INFLIGHT]; uint32_t count; } LoaderBatch;
typedef struct { FxPortState *state; LoaderBatch *batch; uint32_t target_max; uint64_t ticket; } BatchWait;

static void *loader_heap1_alloc(void *context, uint32_t bytes) {
    const FxPortBoardProfile *b = fx_port_board(); (void)context;
    return (b && b->heap_allocate) ? FX_PORT_FN(b->heap_allocate, void *(*)(uint32_t, uint32_t))(bytes, 1u) : 0;
}
static void loader_heap1_free(void *context, void *memory) {
    const FxPortBoardProfile *b = fx_port_board(); (void)context;
    if (b && b->heap_release && memory) FX_PORT_FN(b->heap_release, void (*)(void *))(memory);
}
static int load_cancelled(void *context) { return fx_startup_service_shutting_down(fx_port_core_startup(((BatchWait *)context)->state)); }
static FxResult load_yield(void *context) {
    BatchWait *wait = context; FxWorkerWait *lw = fx_port_core_loader_wait(wait->state);
    if (lw->initialized) { uint32_t expired = 0u; if (fx_worker_wait_step(lw, wait->ticket, 10u, &expired) == FX_OK) return FX_OK; }
    return fx_port_task_delay_ticks(1u);
}
static FxResult load_poll(void *context) {
    BatchWait *wait = context; FxPortState *s = wait->state; FxWorkerWait *lw = fx_port_core_loader_wait(s);
    if (lw->initialized) wait->ticket = fx_worker_wait_ticket(lw);
    uint32_t dst = 0u;
    fx_port_slot_read_enter(s);
    for (uint32_t k = 0u; k < wait->batch->count; ++k) {
        LoaderInflight item = wait->batch->items[k];
        FxPortModuleWorker *w = fx_port_slot_worker(s, item.slot_id);
        if (!w) continue; /* Already completed FX_LIFE_FINISH and 100% reclaimed by worker pool. */
        uint32_t phase = fx_port_worker_phase(w);
        if (phase == FX_PORT_WORKER_LOADING) { wait->batch->items[dst++] = item; continue; }
        if (phase == FX_PORT_WORKER_FAULT) {
            FxResult error = (FxResult)fx_port_worker_error(w);
            FxPlatformOwner *ow = fx_port_slot_owner(s, item.slot_id);
            if (ow) fx_native_module_fault(ow, error == FX_OK ? FX_INTEGRITY : error);
        }
    }
    fx_port_slot_read_leave(s);
    wait->batch->count = dst;
    return dst > wait->target_max ? FX_BUSY : FX_OK;
}
static int drain_inflight(FxPortState *s, LoaderBatch *batch, uint32_t target_max) {
    if (!batch || batch->count <= target_max) return 0;
    FxLoadTiming *lt = fx_port_core_load_timing(s);
    BatchWait wait = {s, batch, target_max, 0u};
    uint64_t t_wt = fx_load_ticks_now();
    FxResult r = fx_load_sequence_wait((FxLoadSequence){&wait, load_poll, load_yield, load_cancelled});
    lt->wait_ticks += fx_load_ticks_now() - t_wt;
    return r == FX_INTERRUPTED && fx_startup_service_shutting_down(fx_port_core_startup(s));
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (p) return p;
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxPortWorkerPool *fresh = fx_port_pool_create(FX_PORT_POOL_SLOTS, mem, fx_port_core_loader_wait(s));
    if (!fresh) return 0;
    FxPortWorkerPool *exp = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->worker_pool, &exp, fresh, memory_order_acq_rel, memory_order_acquire)) {
        fx_port_pool_destroy(fresh); return exp;
    }
    return fresh;
}
static void port_on_pool_reclaim(void *ctx, uint32_t slot_id, const char *id, uint32_t final_phase, uint32_t final_err) {
    FxPortState *s = ctx;
    if (!s || slot_id >= s->capacity) return;
    FxPortModuleWorker *w = fx_port_slot_worker(s, slot_id);
    FxPortServices *svc = fx_port_slot_service(s, slot_id);
    fx_port_finished_record(s, slot_id, w, id, final_phase, final_err);
    if (s->workers) __atomic_store_n(&s->workers[slot_id], (FxPortModuleWorker *)0, __ATOMIC_SEQ_CST);
    if (!svc || !fx_port_owner_has_persistent_state(&svc->platform)) {
        if (s->owners) __atomic_store_n(&s->owners[slot_id], (FxPlatformOwner *)0, __ATOMIC_SEQ_CST);
        if (s->services) __atomic_store_n(&s->services[slot_id], (FxPortServices *)0, __ATOMIC_SEQ_CST);
    }
    while (atomic_load_explicit(&s->slot_readers, memory_order_seq_cst) != 0u) (void)fx_port_task_delay_ticks(1u);
    FxWorkerWait *lw = fx_port_core_loader_wait(s); if (lw && lw->initialized) fx_worker_wait_signal(lw);
}

static void resident_wake(void *context) { fx_worker_wait_signal(context); }

static FxResult resident_owner_ready(void *context, FxPlatformOwner *owner) {
    FxPortState *s = context;
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    owner->capacity = fx_port_core_capacity(s);
    if (lw->initialized) {
        owner->wake_context = lw;
        atomic_store_explicit(&owner->wake_callback, (uintptr_t)resident_wake, memory_order_release);
    }
    return fx_ui_dispatch_register(fx_port_core_ui_dispatch(s), owner);
}

static void seed_accounting(FxPortState *s) {
    FxSharedAccounts *acc = fx_port_core_accounts(s);
    if (atomic_load_explicit(&acc->ready, memory_order_acquire)) return;
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxNativeUiDispatch *uid = fx_port_core_ui_dispatch(s);
    FxCapacityRegistry *cap = fx_port_core_capacity(s);
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    (void)fx_shared_accounts_init(acc, mem, (uint32_t)sizeof(*s), (uint32_t)sizeof(uid->tasks));
    fx_linux_account(fx_port_core_linux(s), fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux")));
    fx_linux_account_packets(fx_port_core_linux(s), mem,
        fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux.packets")),
        fx_account_observer(fx_shared_account_row(&acc->state, "debug.linux.metadata")));
    if (fx_port_ui_space_ready(s) == FX_OK)
        (void)fx_platform_capacity_init(cap, fx_port_core_capacity_domains(s), mem,
            fx_account_observer(fx_shared_account_row(&acc->state, "capacity.metadata")), fx_port_core_ui_space(s));
    if (!lw->initialized) { (void)fx_worker_wait_init(lw, fx_platform_target(), 10u); lw->event_capacity = fx_capacity_find(cap, "rtos.events"); }
    fx_port_core_hooks(s)->page_observer = fx_account_observer(&acc->pages);
    fx_port_core_hooks(s)->owner_account = fx_account_hook_storage;
    uid->tasks.owner_account = fx_account_task_storage;
    for (const FxNativeTextBank *b = atomic_load_explicit(&s->text_bank, memory_order_seq_cst); b; b = b->previous)
        fx_retained_account(fx_shared_text_account(acc), (_Atomic uint32_t *)&b->accounted, b->bytes);
    fx_native_apps_account_retained(atomic_load_explicit(&s->apps, memory_order_seq_cst));
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_seq_cst);
    if (m) {
        fx_retained_account(fx_shared_ui_account(acc), &s->management_accounted, (uint32_t)sizeof(*m));
        fx_native_ui_account_retained(&m->ui);
        (void)fx_module_manager_account(&m->manager, fx_account_observer(&acc->indexes), fx_account_observer(&acc->inspect));
    }
    if (atomic_load_explicit(&s->task_stack, memory_order_seq_cst))
        fx_retained_account(fx_shared_loader_account(acc), &s->stack_accounted, 65536u + 16u);
    atomic_fetch_or(&acc->state.flags, FX_ACCOUNT_SEEDED);
}

static int start_worker_module(FxPortState *s, uint32_t i, FxDiscoveredModule *entry,
                               uint8_t *preloaded, uint32_t preloaded_capacity, LoaderBatch *batch) {
    FxIndexMemory h1 = {0, loader_heap1_alloc, loader_heap1_free};
    FxExecLayout layout;
    FxResult mod_r = fx_port_session_layout_stacks(entry->bytes, entry->image_bytes, entry->stacks, &layout);
    if (mod_r != FX_OK) {
        if (preloaded) loader_heap1_free(0, preloaded);
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
        return 0;
    }
    uint32_t bytes = fx_port_worker_bytes(), session_bytes = layout.bytes + 4096u;
    void *w = fx_port_allocate(bytes), *session = fx_port_allocate(session_bytes);
    FxPortServices *services = fx_port_allocate((uint32_t)sizeof(*services));
    if (!w || !session || !services) {
        if (preloaded) loader_heap1_free(0, preloaded);
        if (w) fx_port_release(w);
        if (session) fx_port_release(session);
        if (services) fx_port_release(services);
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0;
    }
    memset(w, 0, bytes);
    uintptr_t sbase = ((uintptr_t)session + 4095u) & ~(uintptr_t)4095u;
    memset(session, 0, (size_t)(sbase - (uintptr_t)session) + (size_t)layout.image);
    memset(services, 0, sizeof(*services));
    uint32_t caps = (entry->required | entry->optional) & FX_SDK_CAPS;
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    mod_r = fx_runtime_accounts_init(&services->accounting, i + 1u, 1u, mem);
    if (mod_r == FX_OK) services->accounting.state.shared = &fx_port_core_accounts(s)->state;
    if (mod_r == FX_OK) mod_r = fx_port_services_init(services, i + 1u, 1u, caps);
    if (mod_r == FX_OK) {
        services->platform.accounting = &services->accounting.state;
        services->platform.capacity = fx_port_core_capacity(s);
        fx_account_owner_bind(&services->platform);
        if (caps & FX_SDK_MENU) mod_r = fx_ui_dispatch_register(fx_port_core_ui_dispatch(s), &services->platform);
    }
    if (mod_r != FX_OK) {
        if (preloaded) loader_heap1_free(0, preloaded);
        fx_platform_destroy_ui(&services->platform); (void)fx_account_destroy(&services->accounting.state);
        fx_port_release(services); fx_port_release(session); fx_port_release(w);
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0;
    }
    __atomic_store_n(&s->owners[i], &services->platform, __ATOMIC_RELEASE);
    __atomic_store_n(&s->services[i], services, __ATOMIC_RELEASE);
    (void)fx_account_acquire(&services->accounting.allocation, (uint64_t)bytes + session_bytes + sizeof(*services), 3u, 1u);
    FxLoadTiming *lt = fx_port_core_load_timing(s);
    uint64_t t_st = fx_load_ticks_now();
    FxServiceBackend backend = {services, fx_port_service_call, fx_port_service_stop};
    int pooled = 0;
    if (!(caps & FX_SDK_MENU)) {
        FxPortWorkerPool *pool = fx_port_ensure_worker_pool(s);
        if (pool) {
            FxPortModuleWorker *pw = 0;
            mod_r = fx_port_worker_init_pooled(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps,
                backend, fx_port_core_loader_wait(s), preloaded, preloaded_capacity, h1, &pw);
            if (mod_r == FX_OK) {
                __atomic_store_n(&s->workers[i], pw, __ATOMIC_RELEASE);
                atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
                FxPortPoolJob job = {pw, session, session_bytes, services, 1u, 0u, i, mem, port_on_pool_reclaim, s};
                if (fx_port_pool_submit(pool, &job) == FX_OK) pooled = 1;
                else { mod_r = fx_port_worker_launch_standalone(pw); pooled = 1; }
            } else { preloaded = 0; pooled = 1; }
        }
    }
    if (!pooled) {
        mod_r = preloaded
            ? fx_port_worker_start_preloaded(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps,
                backend, fx_port_core_loader_wait(s), preloaded, preloaded_capacity, h1, &s->workers[i])
            : fx_port_worker_start_wait(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps,
                backend, fx_port_core_loader_wait(s), &s->workers[i]);
    }
    lt->start_ticks += fx_load_ticks_now() - t_st;
    if (mod_r != FX_OK && !fx_port_slot_worker(s, i)) {
        (void)fx_account_release(&services->accounting.allocation, (uint64_t)bytes + session_bytes, 2u, 1u);
        fx_port_release(session); fx_port_release(w);
    }
    atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
    if (mod_r != FX_OK) { fx_native_module_fault(&services->platform, mod_r); return 0; }
    if (batch && batch->count < FX_LOADER_MAX_INFLIGHT) { batch->items[batch->count++] = (LoaderInflight){i}; return 0; }
    LoaderBatch one = {.items = {{i}}, .count = 1u};
    return drain_inflight(s, &one, 0u);
}

static void loader_fail(FxPortState *s, FxResult err) {
    atomic_store(&s->error, (uint32_t)err);
    atomic_store(&s->phase, 3u);
}
static int load_one_entry(FxPortState *s, Directory *dir, const FxPlatform *platform,
                          uint32_t i, FxDiscoveredModule *entry, LoaderBatch *batch,
                          FxIndexCacheEntry *scan_out, uint32_t *scan_cnt) {
    FxLoadTiming *lt = fx_port_core_load_timing(s);
    if (!entry->enabled) { atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0; }
    SingleOpenCtx sc; uint64_t t_pre = fx_load_ticks_now();
    FxResult pre_r = single_open_preflight(&sc, dir, entry, platform->module_identity, FX_SDK_CAPS);
    lt->preflight_ticks += fx_load_ticks_now() - t_pre;
    if (pre_r == FX_CLOSE) { loader_fail(s, FX_CLOSE); return 1; }
    if (pre_r != FX_OK) { atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0; }
    fx_port_lifecycle_record_scan(scan_out, scan_cnt, entry, sc.tier, sc.trigger_mask);
    if (sc.tier == FX_MODULE_TIER_DORMANT || sc.tier == FX_MODULE_TIER_ON_DEMAND) {
        FxResult cr = single_open_close(&sc);
        if (cr != FX_OK) { loader_fail(s, cr); return 1; }
        if (sc.tier == FX_MODULE_TIER_ON_DEMAND) (void)fx_port_lifecycle_register_ondemand(s, entry, sc.trigger_mask);
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0;
    }
    int nvm_rc = fx_port_nvm_guard_latch();
    if (nvm_rc != FX_OK) { FxResult cr = single_open_close(&sc); loader_fail(s, cr != FX_OK ? cr : (FxResult)nvm_rc); return 1; }
    ++lt->modules_accepted;
    if (entry->entry_abi == FX_MODULE_ENTRY_NATIVE) {
        FxResidentHost host = fx_native_resident_host(platform);
        host.context = s; host.prepare_owner = resident_owner_ready;
        FxModuleDirectory single_io = {&sc, dir_open, dir_next, dir_close, single_open_read};
        uint64_t t_res = fx_load_ticks_now();
        FxResident *res = 0; FxResult mod_r = fx_resident_start(&res, platform, entry, i + 1u, 1u, &single_io, host);
        lt->start_ticks += fx_load_ticks_now() - t_res;
        FxResult cr = single_open_close(&sc);
        if (mod_r == FX_OK && cr == FX_OK) ++lt->single_open_hits;
        FxPlatformOwner *ro = res ? fx_resident_owner(res) : 0;
        if (res) { __atomic_store_n(&s->residents[i], res, __ATOMIC_RELEASE); __atomic_store_n(&s->owners[i], ro, __ATOMIC_RELEASE); }
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
        if (res && (mod_r != FX_OK || cr != FX_OK || atomic_load_explicit(&ro->phase, memory_order_acquire) == FX_OWNER_FAULT)) {
            fx_resident_request_stop(res, 1u);
            FxWorkerWait *lw = fx_port_core_loader_wait(s);
            if (lw->initialized) fx_worker_wait_signal(lw);
        }
        if (cr == FX_CLOSE || mod_r == FX_CLOSE) { loader_fail(s, FX_CLOSE); return 1; }
        if (sc.tier == FX_MODULE_TIER_ONESHOT && mod_r == FX_OK && cr == FX_OK)
            fx_port_lifecycle_try_reclaim_el1(s, i, entry->id);
        return 0;
    }
    if (batch && batch->count >= FX_LOADER_MAX_INFLIGHT && drain_inflight(s, batch, FX_LOADER_MAX_INFLIGHT - 1u)) {
        (void)single_open_close(&sc); return 1;
    }
    uint32_t pre_cap = entry->bytes + 1u;
    uint8_t *preloaded = loader_heap1_alloc(0, pre_cap);
    if (preloaded) {
        uint32_t got = 0u;
        FxResult rr = single_open_read(&sc, entry->file, preloaded, pre_cap, &got);
        if (rr == FX_CLOSE) { loader_heap1_free(0, preloaded); loader_fail(s, FX_CLOSE); return 1; }
        if (rr != FX_OK || got != entry->bytes) {
            loader_heap1_free(0, preloaded);
            atomic_store_explicit(&s->modules, i + 1u, memory_order_release); return 0;
        }
        preloaded[entry->bytes] = 0u; ++lt->single_open_hits;
    } else {
        FxResult cr = single_open_close(&sc);
        if (cr != FX_OK) { loader_fail(s, cr); return 1; }
        pre_cap = 0u;
    }
    return start_worker_module(s, i, entry, preloaded, pre_cap, batch);
}

void fx_port_load_once(FxPortState *s) {
    seed_accounting(s);
    FxSharedAccounts *acc = fx_port_core_accounts(s);
    FxLoadTiming *lt = fx_port_core_load_timing(s);
    FxModuleInventory inventory = {0};
    Directory directory = {.fd = -1, .observer = fx_capacity_file_observer(fx_port_core_capacity(s))};
    FxModuleDirectory io = {&directory, dir_open, dir_next, dir_close, module_read};
    const FxPlatform *platform = fx_platform_target();
    *lt = (FxLoadTiming){.cntfrq_hz = fx_load_frq_hz()};
    uint64_t t_disc = fx_load_ticks_now();
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxResult r = fx_modules_discover_accounted_ex(&io, platform->module_identity, FX_SDK_CAPS,
        s->scratch, sizeof(s->scratch), &inventory, mem,
        fx_account_observer(&acc->indexes), fx_account_observer(&acc->inspect), FX_DISCOVER_ENUMERATE_ONLY);
    lt->discover_ticks = fx_load_ticks_now() - t_disc; lt->modules_enumerated = inventory.count;
    if (r == FX_OK && inventory.count > FX_MODULE_OWNER_LIMIT) r = FX_BUDGET;
    if (r == FX_OK && inventory.count) {
        uint32_t ptr_bytes = inventory.count * 4u * (uint32_t)sizeof(uintptr_t);
        uint32_t bytes = ptr_bytes + inventory.count * (uint32_t)sizeof(FxPortFinishedSlot);
        s->workers = fx_port_allocate(bytes);
        if (!s->workers) r = FX_BUDGET;
        else {
            FxAllocationObserver observer = fx_account_observer(&acc->loader);
            fx_allocation_observe(observer, bytes, FX_ALLOC_REQUESTED);
            memset(s->workers, 0, bytes);
            s->services = (FxPortServices **)(s->workers + inventory.count);
            s->residents = (FxResident **)(s->services + inventory.count);
            s->owners = (FxPlatformOwner **)(s->residents + inventory.count);
            s->finished = (FxPortFinishedSlot *)((uint8_t *)s->workers + ptr_bytes);
            s->capacity = inventory.count; fx_allocation_observe(observer, bytes, FX_ALLOC_PUBLISHED);
        }
    }
    if (r != FX_OK && r != FX_EMPTY) { loader_fail(s, r); }
    else {
        FxStartupService *startup = fx_port_core_startup(s); LoaderBatch batch = {0};
        FxIndexCacheEntry *cached = 0, *scanned = 0; uint32_t cached_cnt = 0u, scanned_cnt = 0u;
        int hit = (inventory.count > 0u && fx_port_lifecycle_cache_load(s, inventory.entries, inventory.count, platform->module_identity, &cached, &cached_cnt) == FX_OK);
        if (!hit && inventory.count > 0u && inventory.count <= FX_INDEX_CACHE_MAX) scanned = fx_port_allocate(inventory.count * (uint32_t)sizeof(*scanned));
        for (uint32_t i = 0u; i < inventory.count && !fx_startup_service_shutting_down(startup); ++i) {
            if (hit && fx_port_lifecycle_try_cached(s, cached, cached_cnt, i, &inventory.entries[i])) continue;
            if (load_one_entry(s, &directory, platform, i, &inventory.entries[i], &batch, scanned, &scanned_cnt)) break;
        }
        (void)drain_inflight(s, &batch, 0u);
        if (cached) fx_port_release(cached);
        if (scanned) {
            if (!fx_startup_service_shutting_down(startup) && scanned_cnt) fx_port_lifecycle_cache_save(s, scanned, scanned_cnt, platform->module_identity, fx_index_cache_fingerprint(inventory.entries, inventory.count));
            fx_port_release(scanned);
        }
        uint32_t loading = 1u; (void)atomic_compare_exchange_strong(&s->phase, &loading, 2u);
    }
    fx_modules_destroy(&inventory);
    if (!fx_startup_service_shutting_down(fx_port_core_startup(s))) fx_port_refresh_core(s);
}
FxResult fx_port_start_modules(void *context) {
    FxPortState *s = context;
    if (fx_startup_service_shutting_down(fx_port_core_startup(s))) return FX_STATE;
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (m) { FxResult r = fx_module_manager_freeze(&m->manager); if (r != FX_OK) return r; }
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong(&s->activation, &zero, 1u)) return FX_STATE;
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
    fx_port_ptp_set_enabled(s, 0);
    fx_port_lifecycle_shutdown(s);
    int pending = !fx_rtos_quiesced() || !fx_linux_quiesced() || !fx_port_observation_quiesced(s), pool_busy = 0;
    FxPortWorkerPool *pool = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (pool) {
        fx_port_pool_shutdown(pool); FxPortPoolStats pst; fx_port_pool_stats(pool, &pst);
        if (pst.busy) { pool_busy = 1; pending = 1; }
    }
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < atomic_load(&s->modules); ++i) {
        FxResident *res = fx_port_slot_resident(s, i);
        if (res) { fx_resident_request_stop(res, 0u);
            FxResult pr = fx_resident_poll(res); FxPlatformOwner *ro = fx_resident_owner(res);
            fx_native_scene_poll(ro); uint32_t rph = fx_resident_phase(res);
            if (pr == FX_BUSY || fx_native_scene_needs_poll(ro) || (rph != FX_RESIDENT_STOPPED && rph != FX_RESIDENT_FAULT)) pending = 1;
            continue;
        }
        FxPortModuleWorker *w = fx_port_slot_worker(s, i); FxPortServices *svc = fx_port_slot_service(s, i);
        if (w) { fx_port_worker_shutdown(w);
            if ((svc && fx_native_scene_needs_poll(&svc->platform)) || !fx_port_worker_quiesced(w)) pending = 1;
        } else if (svc && !pool_busy && fx_port_stop_retained_service(svc)) pending = 1;
    }
    fx_port_slot_read_leave(s);
    if (pending) return FX_BUSY;
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->nvm && atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire) == 1u) {
        if (!fx_sd_cleanup_open(&startup->shutdown_epoch, ep)) return FX_TIMEOUT;
        int nvm_rc = FX_BUSY;
        for (uint32_t i = 0u; i < 250u && fx_sd_cleanup_open(&startup->shutdown_epoch, ep); ++i) {
            nvm_rc = fx_card_port_nvm_poll(0u, 1);
            if (nvm_rc != FX_BUSY) break;
            (void)fx_port_task_delay_ticks(2u);
        }
        if (nvm_rc == FX_BUSY) return FX_TIMEOUT;
        if (nvm_rc != FX_OK) return (FxResult)nvm_rc;
    }
#endif
    return FX_OK;
}

uint64_t fx_port_startup_token(void *context) {
    (void)context;
    uint64_t counter;
    __asm__ volatile("mrs %0,cntpct_el0" : "=r"(counter));
    return counter;
}
