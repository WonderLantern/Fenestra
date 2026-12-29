#include "port_state.h"
#include "fenestra_memory.h"
extern __attribute__((weak)) FxLoadTiming *fx_port_core_load_timing(FxPortState *s);

#if defined(__aarch64__)
static uint64_t ptp_now_ms(void) {
    uint64_t cnt = 0u, hz = 0u;
    __asm__ volatile("mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=r"(cnt), "=r"(hz));
    if (!hz || hz > UINT64_MAX / 1000u) return 0u;
    return (cnt / hz) * 1000u + ((cnt % hz) * 1000u) / hz;
}
#else
static uint64_t ptp_now_ms(void) { return 0u; }
#endif

static int32_t sf_card_open(const char *path, uint32_t flags, uint32_t attr) {
    return fx_port_card_open(path, flags, attr);
}

static uint32_t sf_card_unlink(const char *path) {
    return fx_port_card_unlink(path);
}

const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->comm.startup_files) return svc->comm.startup_files;
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !s) return 0;
    FxStartupFiles *sf = fx_port_core_startup_files(s);
    if (sf && sf->profile) return sf->profile;
    FxStartupFileProfile *p = fx_port_allocate((uint32_t)sizeof(*p));
    if (!p) return 0;
    *p = (FxStartupFileProfile){
        sf_card_open,
        FX_PORT_FN(b->card_read, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *)),
        FX_PORT_FN(b->card_write, uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *)),
        FX_PORT_FN(b->card_close, uint32_t (*)(int32_t)),
        sf_card_unlink,
        {b->boot_flag_path, b->startup_slot0_path, b->startup_slot1_path},
        UINT32_C(0x80000010)
    };
    return p;
}

static int ptp_ext_lock_acquire(FxPortState *s, int wait) {
    if (!s) return 0;
    uint32_t expected = 0u;
    if (atomic_compare_exchange_strong_explicit(&s->ptp_ext_lock, &expected, 1u,
            memory_order_acquire, memory_order_relaxed))
        return 1;
    if (!wait) return 0;
    const FxPortBoardProfile *b = fx_port_board();
    uint32_t limit = (b && b->task_delay) ? 500u : 65536u;
    for (uint32_t i = 0u; i < limit; ++i) {
        if (b && b->task_delay) (void)FX_PORT_FN(b->task_delay, int32_t (*)(uint32_t))(1u);
        expected = 0u;
        if (atomic_compare_exchange_weak_explicit(&s->ptp_ext_lock, &expected, 1u,
                memory_order_acquire, memory_order_relaxed))
            return 1;
    }
    return 0;
}

static void ptp_ext_unlock(FxPortState *s) {
    atomic_store_explicit(&s->ptp_ext_lock, 0u, memory_order_release);
}

static uint32_t ptp_ext_max_payload(void) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxNativePtpProfile *prof = svc ? svc->comm.ptp : 0;
    if (!prof || !prof->capacity) return 0u;
    /* Query ONLY capacity() (pure constant getter on all EXPEED 7 ROMs);
     * NEVER call payload() outside active USB PTP callback. */
    uint32_t hw_cap = prof->capacity();
    if (hw_cap <= FX_PTP_FRAME) return 0u;
    uint32_t max_pay = hw_cap - FX_PTP_HEADER;
    if (max_pay > FX_PTP_MAX_PAYLOAD) max_pay = FX_PTP_MAX_PAYLOAD;
    max_pay &= ~63u;
    return max_pay > FX_PTP_PAYLOAD ? max_pay : 0u;
}

static void ptp_ensure_buffers_impl(FxPortState *s, int wait) {
    if (!s || atomic_load_explicit(&s->ptp_ext_attached, memory_order_acquire) ||
        atomic_load_explicit(&s->ptp_ext_tried, memory_order_acquire))
        return;
    FxPtp *p = fx_port_core_ptp(s);
    if (!p) return;
    if (!ptp_ext_lock_acquire(s, wait)) return;
    if (s->ptp_ext_slab || atomic_load_explicit(&s->ptp_ext_tried, memory_order_acquire)) {
        ptp_ext_unlock(s);
        return;
    }
    uint32_t max_pay = ptp_ext_max_payload();
    if (!max_pay) {
        atomic_store_explicit(&s->ptp_ext_tried, 1u, memory_order_release);
        ptp_ext_unlock(s);
        return;
    }
    static const uint32_t ladder[3] = { FX_PTP_MAX_PAYLOAD, 65536u, 16384u };
    uint32_t prev_pay = UINT32_MAX;
    for (uint32_t i = 0u; i < 3u; ++i) {
        uint32_t pay = ladder[i] < max_pay ? ladder[i] : max_pay;
        pay &= ~63u;
        if (pay <= FX_PTP_PAYLOAD) break;
        if (pay >= prev_pay) continue;
        prev_pay = pay;
        uint32_t stride = (FX_PTP_HEADER + pay + 63u) & ~63u;
        uint32_t total = stride * 3u + 64u;
        void *slab = fx_port_allocate(total);
        if (!slab) continue;
        uintptr_t base = ((uintptr_t)slab + 63u) & ~(uintptr_t)63u;
        uint8_t *req = (uint8_t *)base;
        uint8_t *resp = (uint8_t *)(base + stride);
        uint8_t *comp = (uint8_t *)(base + stride * 2u);
        uint32_t rc = fx_ptp_attach_buffers(p, req, resp, comp, pay);
        if (rc == FX_PTP_OK) {
            s->ptp_ext_slab = slab;
            s->ptp_ext_payload = pay;
            atomic_store_explicit(&s->ptp_ext_attached, 1u, memory_order_release);
            atomic_store_explicit(&s->ptp_ext_tried, 1u, memory_order_release);
            ptp_ext_unlock(s);
            return;
        }
        if (rc == FX_PTP_BUSY) {
            ptp_ext_unlock(s);
            fx_port_release(slab);
            return; /* retry on next poll */
        }
        fx_port_release(slab);
    }
    /* Graceful OOM fallback: stay on built-in 1,024 B buffers. */
    atomic_store_explicit(&s->ptp_ext_tried, 1u, memory_order_release);
    ptp_ext_unlock(s);
}

void fx_port_ptp_ensure_buffers(FxPortState *s) {
    ptp_ensure_buffers_impl(s, 1);
}

static void ptp_try_detach_buffers_impl(FxPortState *s, int wait) {
    if (!s || !atomic_load_explicit(&s->ptp_ext_detach_pending, memory_order_acquire)) return;
    FxPtp *p = fx_port_core_ptp(s);
    if (!p || atomic_load_explicit(&p->enabled, memory_order_acquire)) {
        atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
        return;
    }
    if (!ptp_ext_lock_acquire(s, wait)) return;
    if (!atomic_load_explicit(&s->ptp_ext_detach_pending, memory_order_acquire) ||
        atomic_load_explicit(&p->enabled, memory_order_acquire)) {
        atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
        ptp_ext_unlock(s);
        return;
    }
    if (!s->ptp_ext_slab) {
        atomic_store_explicit(&s->ptp_ext_attached, 0u, memory_order_release);
        atomic_store_explicit(&s->ptp_ext_tried, 0u, memory_order_release);
        atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
        ptp_ext_unlock(s);
        return;
    }
    uintptr_t expected_req = ((uintptr_t)s->ptp_ext_slab + 63u) & ~(uintptr_t)63u;
    uint8_t *detached_req = 0;
    if (fx_ptp_detach_buffers(p, &detached_req, 0, 0) == FX_PTP_OK) {
        void *slab = (detached_req && (uintptr_t)detached_req == expected_req) ? s->ptp_ext_slab : 0;
        s->ptp_ext_slab = 0;
        s->ptp_ext_payload = 0u;
        atomic_store_explicit(&s->ptp_ext_attached, 0u, memory_order_release);
        atomic_store_explicit(&s->ptp_ext_tried, 0u, memory_order_release);
        atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
        ptp_ext_unlock(s);
        if (slab) fx_port_release(slab);
        return;
    }
    ptp_ext_unlock(s);
}

void fx_port_ptp_try_detach_buffers(FxPortState *s) {
    ptp_try_detach_buffers_impl(s, 1);
}

void fx_port_ptp_set_enabled(FxPortState *s, int enabled) {
    if (!s) return;
    FxPtp *p = fx_port_core_ptp(s);
    if (!p) return;
    if (enabled) {
        if (ptp_ext_lock_acquire(s, 1)) {
            atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
            if (!s->ptp_ext_slab)
                atomic_store_explicit(&s->ptp_ext_tried, 0u, memory_order_release);
            ptp_ext_unlock(s);
        } else {
            atomic_store_explicit(&s->ptp_ext_detach_pending, 0u, memory_order_release);
        }
        fx_port_ptp_ensure_buffers(s);
        fx_ptp_enable(p, 1);
    } else {
        fx_ptp_enable(p, 0);
        fx_port_observation_cancel(s, FX_OBS_LOCAL_REVOKE);
        fx_linux_revoke();
        atomic_store_explicit(&s->ptp_ext_detach_pending, 1u, memory_order_release);
        fx_port_ptp_try_detach_buffers(s);
    }
}

void fx_port_ptp_disconnect(void) {
    (void)fx_port_menu_observation_disconnect_epoch(1);
    fx_linux_revoke();
}

void fx_port_ptp_init(FxPtp *p) {
    const FxPortHal *hal = fx_port_hal();
    fx_ptp_init_target(p, hal ? hal->comm.ptp_identity : 0);
}

const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op) {
    return fx_native_ptp_lookup(op);
}

void fx_port_ptp_session(uint32_t session) {
    fx_native_ptp_session(session);
}

uint32_t fx_port_ptp_operations(uint8_t *out, uint32_t capacity, const uint8_t *operations) {
    return fx_native_ptp_operations(out, capacity, operations);
}

static uint32_t sat_add_u32(uint32_t a, uint32_t b) {
    return a > UINT32_MAX - b ? UINT32_MAX : a + b;
}

static int port_debug_region(FxPortState *s, uint32_t id, const uint8_t **start, uint32_t *size) {
    if (!s || !id) return 0;
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    if (!count || id > 2u * count) return 0;
    uint32_t slot = (id - 1u) / 2u;
    uint32_t kind = (id - 1u) % 2u;
    /* Odd package IDs are retired holes; source scratch has been released. */
    if (kind != 1u) return 0;
    FxPortModuleWorker *w = fx_port_slot_worker(s, slot);
    if (w) {
        return fx_port_worker_image_region(w, start, size, 0, 0);
    }
    FxResident *res = fx_port_slot_resident(s, slot);
    if (res) {
        if (fx_resident_phase(res) != FX_RESIDENT_RUNNING) return 0;
        FxPlatformOwner *owner = fx_resident_owner(res);
        if (!owner || !owner->module_image || !owner->module_bytes ||
            owner->module_bytes > 128u * 1024u * 1024u)
            return 0;
        *start = owner->module_image;
        *size = owner->module_bytes;
        return 1;
    }
    return 0;
}

static uint32_t ptp_boot_perf(FxPortState *s, uint8_t *out, uint32_t out_cap, uint32_t *count) {
    if (out_cap < FX_PTP_BOOT_PERF_BYTES) return FX_PTP_ARGUMENT;
    if (!s) return FX_PTP_CLOSED;
    FxLoadTiming z = {0};
    const FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    if (!lt) lt = &z;
    FxStartupFiles *sf = fx_port_core_startup_files(s);
    uint32_t skipped = lt->blind_opens_skipped + (sf ? atomic_load_explicit(&sf->dir_hint.skipped, memory_order_relaxed) : 0u);
    uint64_t ticks[18] = {
        lt->cntfrq_hz ? lt->cntfrq_hz : fx_load_frq_hz(), lt->port_read_ticks, lt->port_install_ticks, lt->dir_scan_ticks,
        lt->startup_inspect_ticks, lt->startup_arm_ticks, lt->cache_load_ticks, lt->nvm_latch_ticks, lt->text_bank_ticks,
        lt->discover_ticks, lt->preflight_ticks, lt->io_ticks, lt->start_ticks, lt->wait_ticks,
        lt->early_load_ticks, lt->deferred_load_ticks, lt->cache_save_ticks, lt->boot_settled_tick};
    uint32_t cnts[10] = {
        lt->modules_enumerated, lt->modules_accepted, lt->single_open_hits, lt->early_modules, lt->deferred_modules,
        lt->cache_hit, lt->hw_crc32_used ? lt->hw_crc32_used : fx_load_hw_crc32_present(), lt->single_read_hits, skipped, 0u};
    memset(out, 0, FX_PTP_BOOT_PERF_BYTES); memcpy(out, "FXP1", 4u);
    fx_ptp_put32(out + 4u, FX_PTP_BOOT_PERF_VERSION); fx_ptp_put32(out + 8u, FX_PTP_BOOT_PERF_BYTES);
    for (uint32_t i = 0u; i < 18u; ++i) fx_ptp_put64(out + 16u + i * 8u, ticks[i]);
    for (uint32_t i = 0u; i < 10u; ++i) fx_ptp_put32(out + 160u + i * 4u, cnts[i]);
    *count = FX_PTP_BOOT_PERF_BYTES; return FX_PTP_OK;
}

static uint32_t ptp_diagnostics(FxPortState *s, const FxPortHal *hal, const uint8_t *in, uint32_t bytes,
                                uint8_t *out, uint32_t *count) {
    uint32_t out_cap = *count;
    *count = 0u;
    if (bytes == 4u && in && memcmp(in, "PERF", 4u) == 0) return ptp_boot_perf(s, out, out_cap, count);
    if (bytes || out_cap < 128u) return FX_PTP_ARGUMENT;
    if (!s) return FX_PTP_CLOSED;
    uint32_t mod_count = atomic_load_explicit(&s->modules, memory_order_acquire);
    uint32_t invocations = 0u, ctx_checks = 0u, ctx_errors = 0u, el0_entries = 0u, el0_exits = 0u, faults = 0u, outstanding = 0u;
    uint32_t mod_bytes = 0u, pkg_bytes = 0u, entry_offset = 0u; uint64_t esr = 0u, elr = 0u, far = 0u;
    int fault_captured = 0, entry_captured = 0;
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < mod_count; ++i) {
        FxPortModuleWorker *w = fx_port_slot_worker(s, i);
        if (w) {
            uint32_t wph = fx_port_worker_phase(w);
            if (wph == FX_PORT_WORKER_ACTIVE || wph == FX_PORT_WORKER_LOADING) ++outstanding;
            const FxPortExecDiagnostics *d = fx_port_worker_diagnostics(w);
            if (d) {
                const FxPortExecContext *ec = (const FxPortExecContext *)d;
                invocations = sat_add_u32(invocations, d->invocations); ctx_checks = sat_add_u32(ctx_checks, d->context_checks);
                ctx_errors = sat_add_u32(ctx_errors, d->context_errors); el0_entries = sat_add_u32(el0_entries, ec->user_entries);
                el0_exits = sat_add_u32(el0_exits, ec->user_exits); faults = sat_add_u32(faults, d->faults);
                if (!fault_captured && (d->faults || d->esr || d->elr || d->far)) { esr = d->esr; elr = d->elr; far = d->far; fault_captured = 1; }
            }
            const uint8_t *st = 0; uint32_t sz = 0u, eoff = 0u, pbytes = 0u;
            if (fx_port_worker_image_region(w, &st, &sz, &eoff, &pbytes)) {
                mod_bytes = sat_add_u32(mod_bytes, sz); pkg_bytes = sat_add_u32(pkg_bytes, pbytes);
                if (!entry_captured) { entry_offset = eoff; entry_captured = 1; }
            }
        } else {
            FxResident *res = fx_port_slot_resident(s, i);
            if (res) {
                uint32_t rph = fx_resident_phase(res);
                if (rph == FX_RESIDENT_RUNNING || rph == FX_RESIDENT_LOADING) ++outstanding;
                if (rph == FX_RESIDENT_FAULT) faults = sat_add_u32(faults, 1u);
                FxPlatformOwner *owner = fx_resident_owner(res);
                if (owner && owner->module_bytes) mod_bytes = sat_add_u32(mod_bytes, owner->module_bytes);
            } else if (s->finished && atomic_load_explicit(&s->finished[i].ready, memory_order_acquire) != 0u) {
                const FxPortFinishedSlot *f = &s->finished[i];
                invocations = sat_add_u32(invocations, f->invocations); ctx_checks = sat_add_u32(ctx_checks, f->ctx_checks);
                ctx_errors = sat_add_u32(ctx_errors, f->ctx_errors); el0_entries = sat_add_u32(el0_entries, f->el0_entries);
                el0_exits = sat_add_u32(el0_exits, f->el0_exits); faults = sat_add_u32(faults, f->faults);
                if (!fault_captured && (f->faults || f->esr || f->elr || f->far)) { esr = f->esr; elr = f->elr; far = f->far; fault_captured = 1; }
                if (f->mod_bytes) {
                    mod_bytes = sat_add_u32(mod_bytes, f->mod_bytes); pkg_bytes = sat_add_u32(pkg_bytes, f->pkg_bytes);
                    if (!entry_captured) { entry_offset = f->entry_offset; entry_captured = 1; }
                }
            }
        }
    }
    fx_port_slot_read_leave(s);
    FxPtp *p = fx_port_core_ptp(s);
    memset(out, 0, 128u); memcpy(out, "FXD1", 4u);
    fx_ptp_put32(out + 4u, 1u); fx_ptp_put32(out + 8u, 128u);
    fx_ptp_put32(out + 12u, atomic_load_explicit(&s->phase, memory_order_acquire)); fx_ptp_put64(out + 16u, ptp_now_ms());
    fx_ptp_put32(out + 24u, atomic_load_explicit(&s->error, memory_order_acquire)); fx_ptp_put32(out + 28u, (uint32_t)s->task.id);
    fx_ptp_put32(out + 32u, atomic_load_explicit(&s->activation, memory_order_acquire)); fx_ptp_put32(out + 36u, invocations);
    fx_ptp_put32(out + 40u, ctx_checks); fx_ptp_put32(out + 44u, ctx_errors);
    fx_ptp_put32(out + 48u, el0_entries); fx_ptp_put32(out + 52u, el0_exits);
    fx_ptp_put32(out + 56u, faults); fx_ptp_put32(out + 60u, mod_count);
    fx_ptp_put64(out + 64u, esr); fx_ptp_put64(out + 72u, elr); fx_ptp_put64(out + 80u, far);
    fx_ptp_put32(out + 88u, atomic_load_explicit(&s->text_bank, memory_order_acquire) ? 1u : 0u);
    fx_ptp_put32(out + 92u, p ? atomic_load_explicit(&p->generation, memory_order_acquire) : 0u);
    fx_ptp_put32(out + 96u, outstanding); fx_ptp_put32(out + 100u, mod_bytes);
    fx_ptp_put32(out + 104u, entry_offset); fx_ptp_put32(out + 108u, pkg_bytes);
    fx_ptp_put32(out + 112u, hal ? hal->comm.ptp_capabilities : FX_PTP_CAPABILITIES);
    *count = 128u; return FX_PTP_OK;
}

static uint32_t ptp_regions(FxPortState *s, const uint8_t *in, uint32_t bytes,
                            uint8_t *out, uint32_t *count) {
    uint32_t out_cap = *count;
    *count = 0u;
    if (!s) return FX_PTP_CLOSED;
    uint32_t mod_count = atomic_load_explicit(&s->modules, memory_order_acquire);
    uint32_t total = 2u * mod_count;
    if (bytes == 4u) {
        uint32_t cursor = fx_ptp_get32(in);
        if (cursor > total || total > 131068u || out_cap < FX_PTP_PAYLOAD) return FX_PTP_ARGUMENT;
        /* Clamp FXR3 rows/page to <= 31 to match host/ptp_client.py geometry invariant. */
        const uint32_t max_rows = (FX_PTP_PAYLOAD - 32u) / 32u;
        memset(out, 0, FX_PTP_PAYLOAD);
        memcpy(out, "FXR3", 4u);
        fx_ptp_put32(out + 4u, 3u);
        fx_ptp_put32(out + 12u, 32u);
        fx_ptp_put32(out + 16u, total);
        uint32_t rows = 0u;
        fx_port_slot_read_enter(s);
        while (cursor < total && rows < max_rows) {
            uint32_t id = ++cursor;
            const uint8_t *start = 0;
            uint32_t size = 0u;
            if (!port_debug_region(s, id, &start, &size)) continue;
            uint32_t kind = (id - 1u) % 2u;
            uint8_t *row = out + 32u + rows++ * 32u;
            fx_ptp_put32(row, id);
            fx_ptp_put32(row + 4u, 1u);
            fx_ptp_put32(row + 8u, size);
            fx_ptp_put32(row + 12u, kind);
            fx_ptp_put64(row + 16u, (uintptr_t)start);
            fx_ptp_put32(row + 24u, (id - 1u) / 2u + 1u);
            fx_ptp_put32(row + 28u, kind);
        }
        fx_port_slot_read_leave(s);
        fx_ptp_put32(out + 8u, rows);
        fx_ptp_put32(out + 20u, cursor < total ? cursor : UINT32_MAX);
        *count = 32u + rows * 32u;
        return FX_PTP_OK;
    }
    if (bytes || total > 8u || out_cap < 16u + total * 32u) return FX_PTP_ARGUMENT;
    memset(out, 0, 16u + total * 32u);
    memcpy(out, "FXR2", 4u);
    fx_ptp_put32(out + 4u, 2u);
    fx_ptp_put32(out + 12u, 32u);
    uint32_t rows = 0u;
    fx_port_slot_read_enter(s);
    for (uint32_t id = 1u; id <= total; ++id) {
        const uint8_t *start = 0;
        uint32_t size = 0u;
        if (!port_debug_region(s, id, &start, &size)) continue;
        uint32_t kind = (id - 1u) % 2u;
        uint8_t *row = out + 16u + rows++ * 32u;
        fx_ptp_put32(row, id);
        fx_ptp_put32(row + 4u, 1u);
        fx_ptp_put32(row + 8u, size);
        fx_ptp_put32(row + 12u, kind);
        fx_ptp_put64(row + 16u, (uintptr_t)start);
        fx_ptp_put32(row + 24u, (id - 1u) / 2u + 1u);
        fx_ptp_put32(row + 28u, kind);
    }
    fx_port_slot_read_leave(s);
    fx_ptp_put32(out + 8u, rows);
    *count = 16u + rows * 32u;
    return FX_PTP_OK;
}

static uint32_t ptp_read_region(FxPortState *s, const uint8_t *in, uint32_t bytes,
                                uint8_t *out, uint32_t *count) {
    uint32_t out_cap = *count;
    *count = 0u;
    if (!s) return FX_PTP_CLOSED;
    if (bytes != 12u) return FX_PTP_ARGUMENT;
    uint32_t id = fx_ptp_get32(in);
    uint32_t offset = fx_ptp_get32(in + 4u);
    uint32_t n = fx_ptp_get32(in + 8u);
    uint32_t max_n = out_cap < FX_PTP_MAX_PAYLOAD ? out_cap : FX_PTP_MAX_PAYLOAD;
    const uint8_t *start = 0;
    uint32_t size = 0u;
    fx_port_slot_read_enter(s);
    if (!n || n > max_n || !port_debug_region(s, id, &start, &size) ||
        offset > size || n > size - offset) {
        fx_port_slot_read_leave(s);
        return FX_PTP_ARGUMENT;
    }
    memcpy(out, start + offset, n);
    fx_port_slot_read_leave(s);
    *count = n;
    return FX_PTP_OK;
}

static uint32_t ptp_backend(void *context, uint16_t op, const uint8_t *in, uint32_t bytes,
                            uint8_t *out, uint32_t *count) {
    (void)context;
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    FxPortState *s = fx_port_state();
    if (op == FX_PTP_ECHO) {
        if (bytes > *count) return FX_PTP_ARGUMENT;
        memcpy(out, in, bytes);
        *count = bytes;
        return FX_PTP_OK;
    }
    if (op == FX_PTP_DIAGNOSTICS) return ptp_diagnostics(s, hal, in, bytes, out, count);
    if (op == FX_PTP_REGIONS) return ptp_regions(s, in, bytes, out, count);
    if (op == FX_PTP_READ_REGION) return ptp_read_region(s, in, bytes, out, count);
    if (op == FX_PTP_RTOS_MONITOR) return fx_rtos_debug(in, bytes, out, count);
    if (op == FX_PTP_LINUX_BRIDGE) return fx_linux_request(in, bytes, out, count);
    if (op == FX_PTP_OBSERVATION) return fx_port_observation_request(s, in, bytes, out, count);
    if (op == FX_PTP_STATUS && !bytes) {
        if (*count < 32u) return FX_PTP_ARGUMENT;
        memset(out, 0, 32u);
        fx_ptp_put32(out, b ? b->ptp_version_code : 0u);
        fx_ptp_put32(out + 4u, (uint32_t)fx_port_menu_ptp_active());
        fx_ptp_put32(out + 8u, hal ? hal->comm.ptp_capabilities : FX_PTP_CAPABILITIES);
        *count = 32u;
        return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

void fx_port_ptp_poll(void) {
    FxPtp *p = fx_port_menu_ptp();
    if (!p) return;
    FxPortState *s = fx_port_state();
    int active = fx_port_menu_ptp_active();
    int enabled = active && atomic_load_explicit(&p->enabled, memory_order_acquire);
    uint64_t session = atomic_load_explicit(&p->backend_session, memory_order_acquire);
    uint32_t generation = atomic_load_explicit(&p->generation, memory_order_acquire);
    fx_linux_tick(session, generation, enabled);
    if (!active) {
        if (atomic_load_explicit(&p->enabled, memory_order_acquire)) {
            fx_port_ptp_set_enabled(s, 0);
        } else {
            if (!fx_linux_quiesced() || !fx_rtos_quiesced() || !fx_port_observation_quiesced(s)) {
                fx_port_observation_cancel(s, FX_OBS_LOCAL_REVOKE);
                fx_linux_revoke();
            }
            if (s && atomic_load_explicit(&s->ptp_ext_attached, memory_order_acquire)) {
                atomic_store_explicit(&s->ptp_ext_detach_pending, 1u, memory_order_release);
                ptp_try_detach_buffers_impl(s, 0);
            }
        }
        return;
    }
    if (enabled) {
        if (s && !atomic_load_explicit(&s->ptp_ext_attached, memory_order_acquire) &&
            !atomic_load_explicit(&s->ptp_ext_tried, memory_order_acquire))
            ptp_ensure_buffers_impl(s, 0);
    } else if (s) {
        if (atomic_load_explicit(&s->ptp_ext_attached, memory_order_acquire))
            atomic_store_explicit(&s->ptp_ext_detach_pending, 1u, memory_order_release);
        ptp_try_detach_buffers_impl(s, 0);
    }
    (void)fx_ptp_poll(p, ptp_backend, 0);
    if (s && atomic_load_explicit(&s->ptp_ext_detach_pending, memory_order_acquire))
        ptp_try_detach_buffers_impl(s, 0);
}
