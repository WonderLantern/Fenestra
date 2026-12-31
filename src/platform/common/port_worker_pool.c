#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_platform_native.h"
#include "fenestra_resident.h"
#include <stdatomic.h>

enum {
    FX_POOL_UNSTARTED = 0u,
    FX_POOL_STARTING  = 1u,
    FX_POOL_IDLE      = 2u,
    FX_POOL_CLAIMED   = 3u,
    FX_POOL_BUSY      = 4u,
    FX_POOL_STOPPING  = 5u,
    FX_POOL_STOPPED   = 6u
};

typedef struct {
    _Atomic uint32_t state;
    _Atomic(FxPortModuleWorker *) active_worker;
    FxPortTaskScope task;
    void *shell_stack_raw;
    FxWorkerWait job_wait;
    FxPortPoolJob job;
    FxPortWorkerPool *pool;
} FxPortPoolSlot;

struct FxPortWorkerPool {
    uint32_t capacity;
    FxWorkerWait *done_wait;
    FxIndexMemory mem;
    _Atomic uint32_t tasks_created;
    _Atomic uint32_t jobs_completed;
    _Atomic uint32_t jobs_reclaimed;
    _Atomic uint32_t shutting_down;
    _Atomic uint32_t shutdown_readers;
    FxPortPoolSlot slots[FX_PORT_POOL_SLOTS];
};

static void pool_run_trampoline(void *arg) {
    const FxPortPoolJob *job = arg;
    fx_port_worker_run_inline(job->worker, job->auto_reclaim);
}

static void reclaim_job_memory(const FxPortPoolJob *job, int can_free_services) {
    if (!job->alloc_mem.release) return;
    if (job->worker) {
        fx_port_worker_clear_magic(job->worker);
        job->alloc_mem.release(job->alloc_mem.context, job->worker);
    }
    if (job->session_alloc)
        job->alloc_mem.release(job->alloc_mem.context, job->session_alloc);
    if (job->services) {
        FxPlatformOwner *ow = &job->services->platform;
        uint64_t rel_bytes = (uint64_t)fx_port_worker_bytes() + job->session_bytes +
            (can_free_services ? sizeof(*job->services) : 0u);
        (void)fx_account_release(&job->services->accounting.allocation, rel_bytes,
            can_free_services ? 3u : 2u, 1u);
        if (can_free_services) {
            fx_platform_destroy(ow);
            (void)fx_account_destroy(&job->services->accounting.state);
            job->alloc_mem.release(job->alloc_mem.context, job->services);
        }
    }
}

static void pool_thread_main(void *arg) {
    FxPortPoolSlot *slot = arg;
    FxPortWorkerPool *pool = slot->pool;
    for (;;) {
        uint64_t tkt = fx_worker_wait_ticket(&slot->job_wait);
        uint32_t st = atomic_load_explicit(&slot->state, memory_order_seq_cst);
        if (st == FX_POOL_BUSY) {
            FxPortPoolJob job = slot->job;
            if (atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst))
                fx_port_worker_shutdown(job.worker);
            void *top = fx_port_worker_stack_top(job.worker);
            fx_port_call_on_stack(pool_run_trampoline, &job, top);
            /* Back on permanent outer 8 KiB shell_stack: session->native_stack is unused. */
            uint32_t final_phase = fx_port_worker_phase(job.worker);
            uint32_t final_err = fx_port_worker_error(job.worker);
            char id_copy[FX_MODULE_ID_BYTES];
            fx_port_copy_id(id_copy, fx_port_worker_identity(job.worker));
            int retain_svc = !job.auto_reclaim || job.ui_registered ||
                (job.services && fx_port_owner_has_persistent_state(&job.services->platform));
            if (job.auto_reclaim && job.services && retain_svc)
                fx_port_owner_unbind_worker(&job.services->platform);
            /* Dekker seq_cst fence against fx_port_pool_shutdown() before freeing worker. */
            atomic_store_explicit(&slot->active_worker, 0, memory_order_seq_cst);
            while (atomic_load_explicit(&pool->shutdown_readers, memory_order_seq_cst) != 0u)
                (void)fx_port_task_delay_ticks(1u);
            if (job.on_reclaim)
                job.on_reclaim(job.on_reclaim_ctx, job.slot_id, id_copy, final_phase, final_err,
                               retain_svc, job.services);
            if (job.auto_reclaim) {
                reclaim_job_memory(&job, !retain_svc);
                atomic_fetch_add_explicit(&pool->jobs_reclaimed, 1u, memory_order_relaxed);
            }
            atomic_fetch_add_explicit(&pool->jobs_completed, 1u, memory_order_relaxed);
            memset(&slot->job, 0, sizeof(slot->job));
            uint32_t next_st = atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)
                ? FX_POOL_STOPPED : FX_POOL_IDLE;
            atomic_store_explicit(&slot->state, next_st, memory_order_seq_cst);
            if (pool->done_wait) fx_worker_wait_signal(pool->done_wait);
            if (next_st == FX_POOL_STOPPED) return;
            continue;
        }
        /* Exit ONLY after winning CAS(STOPPING->STOPPED) or CAS(IDLE->STOPPED);
         * NEVER clobber a concurrent submitter's FX_POOL_CLAIMED slot. */
        if (st == FX_POOL_STOPPING ||
            (st == FX_POOL_IDLE && atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst))) {
            uint32_t expected = st;
            if (atomic_compare_exchange_strong_explicit(&slot->state, &expected, FX_POOL_STOPPED,
                    memory_order_seq_cst, memory_order_seq_cst)) {
                if (pool->done_wait) fx_worker_wait_signal(pool->done_wait);
                return;
            }
            continue;
        }
        uint32_t expired = 0u;
        if (fx_worker_wait_step(&slot->job_wait, tkt, 100u, &expired) != FX_OK)
            (void)fx_port_task_delay_ticks(1u);
    }
}

FxPortWorkerPool *fx_port_pool_create(uint32_t max_slots, FxIndexMemory mem, FxWorkerWait *done_wait) {
    if (!mem.allocate || !mem.release || !max_slots) return 0;
    if (max_slots > FX_PORT_POOL_SLOTS) max_slots = FX_PORT_POOL_SLOTS;
    FxPortWorkerPool *pool = mem.allocate(mem.context, (uint32_t)sizeof(*pool));
    if (!pool) return 0;
    memset(pool, 0, sizeof(*pool));
    pool->capacity = max_slots;
    pool->mem = mem;
    pool->done_wait = done_wait;
    for (uint32_t i = 0u; i < max_slots; ++i) pool->slots[i].pool = pool;
    return pool;
}

static FxResult start_pool_slot(FxPortWorkerPool *pool, FxPortPoolSlot *slot, const FxPortPoolJob *job) {
    if (atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)) {
        atomic_store_explicit(&slot->state, FX_POOL_STOPPED, memory_order_seq_cst);
        if (pool->done_wait) fx_worker_wait_signal(pool->done_wait);
        return FX_STATE;
    }
    void *raw = pool->mem.allocate(pool->mem.context, FX_PORT_POOL_SHELL_STACK + 16u);
    if (!raw) {
        uint32_t next = atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)
            ? FX_POOL_STOPPED : FX_POOL_UNSTARTED;
        atomic_store_explicit(&slot->state, next, memory_order_seq_cst);
        return FX_BUDGET;
    }
    memset(raw, 0, FX_PORT_POOL_SHELL_STACK + 16u);
    slot->shell_stack_raw = raw;
    (void)fx_worker_wait_init(&slot->job_wait, 0, 10u);
    slot->job = *job;
    atomic_store_explicit(&slot->active_worker, job->worker, memory_order_seq_cst);
    atomic_store_explicit(&slot->state, FX_POOL_BUSY, memory_order_seq_cst);
    void *aligned = (void *)(((uintptr_t)raw + 15u) & ~(uintptr_t)15u);
    FxResult r = atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)
        ? FX_STATE
        : fx_port_task_start(&slot->task, pool_thread_main, slot, aligned, FX_PORT_POOL_SHELL_STACK);
    if (r != FX_OK) {
        atomic_store_explicit(&slot->active_worker, 0, memory_order_seq_cst);
        while (atomic_load_explicit(&pool->shutdown_readers, memory_order_seq_cst) != 0u)
            (void)fx_port_task_delay_ticks(1u);
        memset(&slot->job, 0, sizeof(slot->job));
        slot->shell_stack_raw = 0;
        pool->mem.release(pool->mem.context, raw);
        uint32_t next = atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)
            ? FX_POOL_STOPPED : FX_POOL_UNSTARTED;
        atomic_store_explicit(&slot->state, next, memory_order_seq_cst);
        if (next == FX_POOL_STOPPED && pool->done_wait) fx_worker_wait_signal(pool->done_wait);
        return r;
    }
    atomic_fetch_add_explicit(&pool->tasks_created, 1u, memory_order_relaxed);
    fx_worker_wait_signal(&slot->job_wait);
    return FX_OK;
}

FxResult fx_port_pool_submit(FxPortWorkerPool *pool, const FxPortPoolJob *job) {
    if (!pool || !job || !job->worker) return FX_ARGUMENT;
    if (atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)) return FX_STATE;
    for (uint32_t i = 0u; i < pool->capacity; ++i) {
        FxPortPoolSlot *slot = &pool->slots[i];
        uint32_t expected = FX_POOL_IDLE;
        if (atomic_compare_exchange_strong_explicit(&slot->state, &expected, FX_POOL_CLAIMED,
                memory_order_seq_cst, memory_order_seq_cst)) {
            if (atomic_load_explicit(&pool->shutting_down, memory_order_seq_cst)) {
                atomic_store_explicit(&slot->state, FX_POOL_STOPPING, memory_order_seq_cst);
                fx_worker_wait_signal(&slot->job_wait);
                return FX_STATE;
            }
            slot->job = *job;
            atomic_store_explicit(&slot->active_worker, job->worker, memory_order_seq_cst);
            atomic_store_explicit(&slot->state, FX_POOL_BUSY, memory_order_seq_cst);
            fx_worker_wait_signal(&slot->job_wait);
            return FX_OK;
        }
    }
    for (uint32_t i = 0u; i < pool->capacity; ++i) {
        FxPortPoolSlot *slot = &pool->slots[i];
        uint32_t expected = FX_POOL_UNSTARTED;
        if (atomic_compare_exchange_strong_explicit(&slot->state, &expected, FX_POOL_STARTING,
                memory_order_seq_cst, memory_order_seq_cst))
            return start_pool_slot(pool, slot, job);
    }
    return FX_BUSY;
}

uint32_t fx_port_pool_busy_count(const FxPortWorkerPool *pool) {
    if (!pool) return 0u;
    uint32_t busy = 0u;
    for (uint32_t i = 0u; i < pool->capacity; ++i) {
        uint32_t st = atomic_load_explicit(&pool->slots[i].state, memory_order_acquire);
        if (st == FX_POOL_STARTING || st == FX_POOL_CLAIMED || st == FX_POOL_BUSY) ++busy;
    }
    return busy;
}

void fx_port_pool_stats(const FxPortWorkerPool *pool, FxPortPoolStats *out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    if (!pool) return;
    out->capacity = pool->capacity;
    out->busy = fx_port_pool_busy_count(pool);
    out->tasks_created = atomic_load_explicit(&pool->tasks_created, memory_order_relaxed);
    out->jobs_completed = atomic_load_explicit(&pool->jobs_completed, memory_order_relaxed);
    out->jobs_reclaimed = atomic_load_explicit(&pool->jobs_reclaimed, memory_order_relaxed);
}

void fx_port_pool_shutdown(FxPortWorkerPool *pool) {
    if (!pool) return;
    atomic_store_explicit(&pool->shutting_down, 1u, memory_order_seq_cst);
    atomic_fetch_add_explicit(&pool->shutdown_readers, 1u, memory_order_seq_cst);
    for (uint32_t i = 0u; i < pool->capacity; ++i) {
        FxPortPoolSlot *slot = &pool->slots[i];
        FxPortModuleWorker *w = atomic_load_explicit(&slot->active_worker, memory_order_seq_cst);
        if (w) fx_port_worker_shutdown(w);
        uint32_t idle = FX_POOL_IDLE;
        if (atomic_compare_exchange_strong_explicit(&slot->state, &idle, FX_POOL_STOPPING,
                memory_order_seq_cst, memory_order_seq_cst))
            fx_worker_wait_signal(&slot->job_wait);
        uint32_t unstarted = FX_POOL_UNSTARTED;
        (void)atomic_compare_exchange_strong_explicit(&slot->state, &unstarted, FX_POOL_STOPPED,
                memory_order_seq_cst, memory_order_seq_cst);
    }
    atomic_fetch_sub_explicit(&pool->shutdown_readers, 1u, memory_order_seq_cst);
}

void fx_port_pool_destroy(FxPortWorkerPool *pool) {
    if (!pool || !pool->mem.release) return;
    for (uint32_t i = 0u; i < pool->capacity; ++i) {
        uint32_t st = atomic_load_explicit(&pool->slots[i].state, memory_order_acquire);
        if (pool->slots[i].shell_stack_raw && (st == FX_POOL_UNSTARTED || st == FX_POOL_STOPPED)) {
            pool->mem.release(pool->mem.context, pool->slots[i].shell_stack_raw);
            pool->slots[i].shell_stack_raw = 0;
        }
    }
    FxIndexMemory mem = pool->mem;
    mem.release(mem.context, pool);
}
