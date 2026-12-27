#include "port_state.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"
#include "fenestra_platform_native.h"
#include <stdatomic.h>

enum {
    FX_PORT_ON_DEMAND_MAX = 64u,
    FX_ONDEMAND_INACTIVE  = 0u,
    FX_ONDEMAND_LOADING   = 1u,
    FX_ONDEMAND_ACTIVE    = 2u
};

typedef struct {
    char id[FX_MODULE_ID_BYTES];
    char file[FX_MODULE_FILE_BYTES];
    uint64_t optional;
    uint32_t bytes, image_bytes, required, entry_abi, period_ms, budget_ms;
    FxModuleStacks stacks;
    uint32_t trigger_mask, generation;
    _Atomic uint32_t state;
    uint32_t reserved;
    _Atomic(FxPortModuleWorker *) active_worker;
} FxPortOnDemandSlot;
_Static_assert(sizeof(FxPortOnDemandSlot) <= 256u, "compact on-demand stub <= 256B");

struct FxPortLifecycleCtrl {
    _Atomic uint32_t count;
    _Atomic uint32_t shutting_down;
    _Atomic uint32_t slot_readers;
    _Atomic uint32_t last_usb_enabled;
    _Atomic uint32_t loads, unloads, cache_hits, cache_misses;
    FxPortOnDemandSlot slots[FX_PORT_ON_DEMAND_MAX];
};

static FxPortLifecycleCtrl *lifecycle_ensure(FxPortState *s) {
    if (!s) return 0;
    FxPortLifecycleCtrl *c = atomic_load_explicit(&s->lifecycle_ctrl, memory_order_acquire);
    if (c) return c;
    FxPortLifecycleCtrl *fresh = fx_port_allocate((uint32_t)sizeof(*fresh));
    if (!fresh) return 0;
    memset(fresh, 0, sizeof(*fresh));
    FxPortLifecycleCtrl *exp = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->lifecycle_ctrl, &exp, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_release(fresh);
        return exp;
    }
    return fresh;
}

static void ondemand_on_reclaim(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err) {
    FxPortLifecycleCtrl *c = ctx; (void)id; (void)ph; (void)err;
    if (!c || slot_id >= FX_PORT_ON_DEMAND_MAX) return;
    FxPortOnDemandSlot *sl = &c->slots[slot_id];
    atomic_store_explicit(&sl->active_worker, 0, memory_order_seq_cst);
    while (atomic_load_explicit(&c->slot_readers, memory_order_seq_cst) != 0u)
        (void)fx_port_task_delay_ticks(1u);
    atomic_fetch_add_explicit(&c->unloads, 1u, memory_order_relaxed);
    atomic_store_explicit(&sl->state, FX_ONDEMAND_INACTIVE, memory_order_release);
}

FxResult fx_port_lifecycle_register_ondemand(FxPortState *s, const FxDiscoveredModule *entry, uint32_t trigger_mask) {
    if (!s || !entry || !entry->file[0] || !entry->id[0]) return FX_ARGUMENT;
    FxPortLifecycleCtrl *c = lifecycle_ensure(s);
    if (!c) return FX_BUDGET;
    uint32_t idx = atomic_load_explicit(&c->count, memory_order_acquire);
    if (idx >= FX_PORT_ON_DEMAND_MAX) return FX_BUDGET;
    FxPortOnDemandSlot *sl = &c->slots[idx];
    memset(sl, 0, sizeof(*sl));
    memcpy(sl->id, entry->id, FX_MODULE_ID_BYTES);
    memcpy(sl->file, entry->file, FX_MODULE_FILE_BYTES);
    sl->optional = entry->optional;
    sl->bytes = entry->bytes;
    sl->image_bytes = entry->image_bytes;
    sl->required = entry->required;
    sl->entry_abi = entry->entry_abi;
    sl->period_ms = entry->period_ms ? entry->period_ms : FX_MODULE_PERIOD_DEFAULT;
    sl->budget_ms = entry->budget_ms ? entry->budget_ms : FX_MODULE_BUDGET_DEFAULT;
    sl->stacks = entry->stacks;
    if (!fx_module_stacks_valid_v6(sl->stacks))
        sl->stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    sl->trigger_mask = (trigger_mask & FX_TRIGGER_KNOWN_MASK) ? (trigger_mask & FX_TRIGGER_KNOWN_MASK) : FX_TRIGGER_MENU_OPEN;
    sl->generation = 0u;
    atomic_store_explicit(&sl->state, FX_ONDEMAND_INACTIVE, memory_order_release);
    atomic_store_explicit(&c->count, idx + 1u, memory_order_release);
    return FX_OK;
}

static int launch_ondemand_slot(FxPortState *s, FxPortLifecycleCtrl *c, uint32_t idx) {
    FxPortOnDemandSlot *sl = &c->slots[idx];
    if (sl->entry_abi != FX_MODULE_ENTRY_SERVICES || !sl->image_bytes) return 0;
    FxPortWorkerPool *pool = fx_port_ensure_worker_pool(s);
    if (!pool) return 0;
    FxDiscoveredModule dm;
    memset(&dm, 0, sizeof(dm));
    memcpy(dm.id, sl->id, FX_MODULE_ID_BYTES);
    memcpy(dm.file, sl->file, FX_MODULE_FILE_BYTES);
    dm.bytes = sl->bytes; dm.image_bytes = sl->image_bytes;
    dm.required = sl->required; dm.optional = sl->optional;
    dm.enabled = 1u; dm.preflight_only = 1u;
    dm.entry_abi = sl->entry_abi; dm.stacks = sl->stacks;
    dm.period_ms = sl->period_ms; dm.budget_ms = sl->budget_ms;
    FxExecLayout layout;
    if (fx_port_session_layout_stacks(dm.bytes, dm.image_bytes, dm.stacks, &layout) != FX_OK) return 0;
    uint32_t wbytes = fx_port_worker_bytes(), sbytes = layout.bytes + 4096u;
    void *w = fx_port_allocate(wbytes), *sess = fx_port_allocate(sbytes);
    FxPortServices *svc = fx_port_allocate((uint32_t)sizeof(*svc));
    if (!w || !sess || !svc) {
        if (w) fx_port_release(w);
        if (sess) fx_port_release(sess);
        if (svc) fx_port_release(svc);
        return 0;
    }
    memset(w, 0, wbytes);
    uintptr_t sbase = ((uintptr_t)sess + 4095u) & ~(uintptr_t)4095u;
    memset(sess, 0, (size_t)(sbase - (uintptr_t)sess) + (size_t)layout.image);
    memset(svc, 0, sizeof(*svc));
    uint32_t caps = (dm.required | (uint32_t)dm.optional) & (FX_SDK_CAPS & ~FX_SDK_MENU);
    uint32_t gen = ++sl->generation;
    uint32_t owner_id = 0x8000u + idx + 1u;
    FxIndexMemory mem = {0, fx_port_map_allocate, fx_port_map_release};
    FxResult r = fx_runtime_accounts_init(&svc->accounting, owner_id, gen, mem);
    if (r == FX_OK) svc->accounting.state.shared = &fx_port_core_accounts(s)->state;
    if (r == FX_OK) r = fx_port_services_init(svc, owner_id, gen, caps);
    if (r == FX_OK) {
        svc->platform.accounting = &svc->accounting.state;
        svc->platform.capacity = fx_port_core_capacity(s);
        fx_account_owner_bind(&svc->platform);
    }
    FxPortModuleWorker *pw = 0;
    if (r == FX_OK) {
        (void)fx_account_acquire(&svc->accounting.allocation, (uint64_t)wbytes + sbytes + sizeof(*svc), 3u, 1u);
        FxServiceBackend be = {svc, fx_port_service_call, fx_port_service_stop};
        r = fx_port_worker_init_pooled(w, wbytes, sess, sbytes, &dm, owner_id, gen, caps,
            be, fx_port_core_loader_wait(s), 0, 0u, (FxIndexMemory){0}, &pw);
    }
    if (r == FX_OK) {
        /* Publish ACTIVE before submit so a fast worker completing ondemand_on_reclaim()
         * cannot have its INACTIVE reset overwritten after submit returns. */
        atomic_store_explicit(&sl->state, FX_ONDEMAND_ACTIVE, memory_order_release);
        atomic_store_explicit(&sl->active_worker, pw, memory_order_seq_cst);
        FxPortPoolJob job = {pw, sess, sbytes, svc, 1u, 0u, idx, mem, ondemand_on_reclaim, c};
        r = fx_port_pool_submit(pool, &job);
        if (r == FX_OK) {
            atomic_fetch_add_explicit(&c->loads, 1u, memory_order_relaxed);
            return 1;
        }
        atomic_store_explicit(&sl->active_worker, 0, memory_order_seq_cst);
        while (atomic_load_explicit(&c->slot_readers, memory_order_seq_cst) != 0u)
            (void)fx_port_task_delay_ticks(1u);
        fx_port_worker_clear_magic(pw);
        (void)fx_account_release(&svc->accounting.allocation, (uint64_t)wbytes + sbytes + sizeof(*svc), 3u, 1u);
    }
    fx_platform_destroy(&svc->platform);
    (void)fx_account_destroy(&svc->accounting.state);
    fx_port_release(svc); fx_port_release(sess); fx_port_release(w);
    return 0;
}

uint32_t fx_port_lifecycle_trigger(FxPortState *s, uint32_t trigger_mask) {
    FxPortLifecycleCtrl *c = s ? atomic_load_explicit(&s->lifecycle_ctrl, memory_order_acquire) : 0;
    if (!c || !trigger_mask || atomic_load_explicit(&c->shutting_down, memory_order_acquire)) return 0u;
    uint32_t n = atomic_load_explicit(&c->count, memory_order_acquire), launched = 0u;
    for (uint32_t i = 0u; i < n; ++i) {
        FxPortOnDemandSlot *sl = &c->slots[i];
        if (!(sl->trigger_mask & trigger_mask)) continue;
        uint32_t expected = FX_ONDEMAND_INACTIVE;
        if (!atomic_compare_exchange_strong_explicit(&sl->state, &expected, FX_ONDEMAND_LOADING,
                memory_order_acq_rel, memory_order_acquire))
            continue;
        if (launch_ondemand_slot(s, c, i)) ++launched;
        else atomic_store_explicit(&sl->state, FX_ONDEMAND_INACTIVE, memory_order_release);
    }
    return launched;
}

uint32_t fx_port_lifecycle_leave(FxPortState *s, uint32_t trigger_mask) {
    FxPortLifecycleCtrl *c = s ? atomic_load_explicit(&s->lifecycle_ctrl, memory_order_acquire) : 0;
    if (!c || !trigger_mask) return 0u;
    uint32_t n = atomic_load_explicit(&c->count, memory_order_acquire), signalled = 0u;
    atomic_fetch_add_explicit(&c->slot_readers, 1u, memory_order_seq_cst);
    for (uint32_t i = 0u; i < n; ++i) {
        FxPortOnDemandSlot *sl = &c->slots[i];
        if (!(sl->trigger_mask & trigger_mask)) continue;
        FxPortModuleWorker *w = atomic_load_explicit(&sl->active_worker, memory_order_acquire);
        if (w) { fx_port_worker_shutdown(w); ++signalled; }
    }
    atomic_fetch_sub_explicit(&c->slot_readers, 1u, memory_order_seq_cst);
    return signalled;
}

void fx_port_lifecycle_poll(FxPortState *s) {
    if (!s) return;
    FxPortLifecycleCtrl *c = atomic_load_explicit(&s->lifecycle_ctrl, memory_order_acquire);
    if (!c || atomic_load_explicit(&c->count, memory_order_acquire) == 0u) return;
    uint32_t pend = atomic_exchange_explicit(&s->pending_triggers, 0u, memory_order_acq_rel);
    if (pend) (void)fx_port_lifecycle_trigger(s, pend);
    FxPtp *ptp = fx_port_core_ptp(s);
    uint32_t usb_now = (ptp && atomic_load_explicit(&ptp->enabled, memory_order_acquire)) ? 1u : 0u;
    uint32_t usb_prev = atomic_exchange_explicit(&c->last_usb_enabled, usb_now, memory_order_acq_rel);
    if (usb_now && !usb_prev) (void)fx_port_lifecycle_trigger(s, FX_TRIGGER_USB_CONNECTED);
    else if (!usb_now && usb_prev) (void)fx_port_lifecycle_leave(s, FX_TRIGGER_USB_CONNECTED);
}

void fx_port_lifecycle_shutdown(FxPortState *s) {
    FxPortLifecycleCtrl *c = s ? atomic_load_explicit(&s->lifecycle_ctrl, memory_order_acquire) : 0;
    if (!c) return;
    atomic_store_explicit(&c->shutting_down, 1u, memory_order_seq_cst);
    (void)fx_port_lifecycle_leave(s, FX_TRIGGER_KNOWN_MASK);
}

FxResult fx_port_lifecycle_cache_load(FxPortState *s, const FxDiscoveredModule *inv, uint32_t inv_count,
                                      const uint8_t target_sha[32], FxIndexCacheEntry **out_entries,
                                      uint32_t *out_count) {
    if (out_entries) *out_entries = 0;
    if (out_count) *out_count = 0u;
    if (!s || !inv || !inv_count || !target_sha || !out_entries || !out_count) return FX_EMPTY;
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->card_read || !b->card_close) return FX_EMPTY;
    char path[24] = "A:\\FENESTRA\\INDEX.FXC";
    path[0] = fx_port_active_drive();
    int32_t fd = fx_port_card_open(path, 0u, 0u);
    if (fd < 0) return FX_EMPTY;
    uint32_t max_bytes = (uint32_t)sizeof(FxIndexCacheHeader) + FX_INDEX_CACHE_MAX * (uint32_t)sizeof(FxIndexCacheEntry);
    uint8_t *raw = fx_port_allocate(max_bytes);
    uint32_t got = 0u, read_err = 0u;
    if (raw) {
        while (got < max_bytes) {
            uint32_t chunk = 0u;
            uint32_t err = FX_PORT_FN(b->card_read, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(
                fd, raw + got, max_bytes - got, &chunk);
            if (err || chunk > max_bytes - got) { read_err = 1u; break; }
            got += chunk;
            if (!chunk) break;
        }
    }
    (void)FX_PORT_FN(b->card_close, uint32_t (*)(int32_t))(fd);
    if (!raw || read_err || got < (uint32_t)sizeof(FxIndexCacheHeader)) {
        if (raw) fx_port_release(raw);
        return FX_EMPTY;
    }
    FxIndexCacheEntry *entries = fx_port_allocate(FX_INDEX_CACHE_MAX * (uint32_t)sizeof(*entries));
    if (!entries) { fx_port_release(raw); return FX_EMPTY; }
    uint64_t fp = fx_index_cache_fingerprint(inv, inv_count);
    uint32_t cnt = 0u;
    FxResult dr = fx_index_cache_decode(raw, got, target_sha, fp, entries, FX_INDEX_CACHE_MAX, &cnt);
    fx_port_release(raw);
    if (dr != FX_OK) { fx_port_release(entries); return FX_EMPTY; }
    FxPortLifecycleCtrl *c = lifecycle_ensure(s);
    if (c) atomic_fetch_add_explicit(&c->cache_hits, 1u, memory_order_relaxed);
    *out_entries = entries;
    *out_count = cnt;
    return FX_OK;
}

void fx_port_lifecycle_cache_save(FxPortState *s, const FxIndexCacheEntry *entries, uint32_t count,
                                  const uint8_t target_sha[32], uint64_t dir_fp) {
    if (!s || !entries || !count || count > FX_INDEX_CACHE_MAX || !target_sha) return;
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->card_write || !b->card_close) return;
    uint32_t cap = (uint32_t)sizeof(FxIndexCacheHeader) + count * (uint32_t)sizeof(FxIndexCacheEntry);
    uint8_t *buf = fx_port_allocate(cap);
    if (!buf) return;
    uint32_t bytes = 0u;
    if (fx_index_cache_encode(entries, count, target_sha, dir_fp, buf, cap, &bytes) == FX_OK && bytes) {
        char path[24] = "A:\\FENESTRA\\INDEX.FXC";
        path[0] = fx_port_active_drive();
        int32_t fd = fx_port_card_open(path, 0x301u, 0u);
        if (fd >= 0) {
            uint32_t pos = 0u;
            while (pos < bytes) {
                uint32_t wrote = 0u;
                uint32_t err = FX_PORT_FN(b->card_write, uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *))(
                    fd, buf + pos, bytes - pos, &wrote, 0);
                if (err || !wrote || wrote > bytes - pos) break;
                pos += wrote;
            }
            (void)FX_PORT_FN(b->card_close, uint32_t (*)(int32_t))(fd);
        }
    }
    fx_port_release(buf);
}

int fx_port_lifecycle_try_cached(FxPortState *s, const FxIndexCacheEntry *cache, uint32_t cache_cnt,
                                 uint32_t i, FxDiscoveredModule *entry) {
    if (!cache || !cache_cnt || !entry || !entry->enabled) return 0;
    const FxIndexCacheEntry *hit = fx_index_cache_find(cache, cache_cnt, entry->file, entry->bytes);
    if (!hit) return 0;
    if (hit->lifecycle_tier == FX_MODULE_TIER_DORMANT) {
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
        return 1;
    }
    if (hit->lifecycle_tier == FX_MODULE_TIER_ON_DEMAND) {
        entry->image_bytes = hit->image_bytes; entry->entry_abi = hit->entry_abi;
        entry->required = hit->required; entry->period_ms = hit->period_ms;
        entry->budget_ms = hit->budget_ms; entry->preflight_only = 1u;
        (void)fx_port_lifecycle_register_ondemand(s, entry, hit->trigger_mask);
        atomic_store_explicit(&s->modules, i + 1u, memory_order_release);
        return 1;
    }
    return 0;
}

void fx_port_lifecycle_record_scan(FxIndexCacheEntry *scan_out, uint32_t *scan_cnt,
                                   const FxDiscoveredModule *entry, uint32_t tier, uint32_t mask) {
    if (!scan_out || !scan_cnt || *scan_cnt >= FX_INDEX_CACHE_MAX || !entry) return;
    FxIndexCacheEntry *ce = &scan_out[(*scan_cnt)++];
    memset(ce, 0, sizeof(*ce));
    memcpy(ce->id, entry->id, FX_MODULE_ID_BYTES);
    memcpy(ce->file, entry->file, FX_MODULE_FILE_BYTES);
    ce->bytes = entry->bytes; ce->image_bytes = entry->image_bytes;
    ce->entry_abi = entry->entry_abi; ce->required = entry->required;
    ce->lifecycle_tier = tier; ce->trigger_mask = mask;
    ce->period_ms = entry->period_ms; ce->budget_ms = entry->budget_ms;
}

void fx_port_lifecycle_try_reclaim_el1(FxPortState *s, uint32_t i, const char *id) {
    if (!s || i >= s->capacity) return;
    FxResident *res = fx_port_slot_resident(s, i);
    if (!res) return;
    fx_resident_request_stop(res, 0u);
    for (uint32_t tries = 0u; tries < 200u && fx_resident_poll(res) == FX_BUSY; ++tries)
        (void)fx_port_task_delay_ticks(1u);
    if (!fx_resident_reclaim_eligible(res, fx_port_core_hooks(s))) return;
    if (s->finished && id && id[0]) {
        fx_port_copy_id(s->finished[i].id, id);
        atomic_store_explicit(&s->finished[i].ready, 1u, memory_order_release);
    }
    __atomic_store_n(&s->residents[i], (FxResident *)0, __ATOMIC_SEQ_CST);
    __atomic_store_n(&s->owners[i], (FxPlatformOwner *)0, __ATOMIC_SEQ_CST);
    while (atomic_load_explicit(&s->slot_readers, memory_order_seq_cst) != 0u)
        (void)fx_port_task_delay_ticks(1u);
    (void)fx_resident_reclaim(res, fx_port_core_hooks(s));
}
