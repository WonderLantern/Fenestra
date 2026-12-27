#include "micro_rtos.h"
#include "fenestra_memory.h"

_Atomic uint32_t g_expect_data_abort[4];
_Atomic uint64_t g_caught_esr[4];
_Atomic uint64_t g_caught_far[4];
_Atomic uint64_t g_core_timer_irqs[4];
_Atomic uint32_t g_core1_sched_active = 0u;
_Atomic uint32_t g_drive_status_override = 0u;

static const FxQemuTargetConfig *g_cfg = NULL;

/* --- GICv2 + Generic Physical Timer (PPI INTID 30) --- */
void rtos_gic_init_distributor(void) {
    volatile uint32_t *gicd_ctlr = (volatile uint32_t *)(uintptr_t)(RTOS_GICD_BASE + 0x000u);
    *gicd_ctlr = 0u;
    __asm__ volatile("dsb sy" ::: "memory");
    *gicd_ctlr = 3u;
    __asm__ volatile("dsb sy" ::: "memory");
}

static void rearm_core_timer(void) {
    uint64_t freq = 62500000ULL;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(freq));
    uint64_t tval = freq / 1000ULL; /* 1.0 ms (1 kHz) preemptive RTOS tick */
    if (tval < 1000ULL) tval = 1000ULL;
    uint64_t ctl = 1ULL;
    __asm__ volatile(
        "msr cntp_tval_el0, %0\n"
        "msr cntp_ctl_el0, %1\n"
        "isb\n"
        :: "r"(tval), "r"(ctl) : "memory"
    );
}

void rtos_gic_init_cpu_and_timer(uint32_t core_id) {
    (void)core_id;
    /* Banked per-CPU GICD registers for SGI/PPI 0..31 */
    volatile uint32_t *gicd_igroupr0   = (volatile uint32_t *)(uintptr_t)(RTOS_GICD_BASE + 0x080u);
    volatile uint32_t *gicd_isenabler0 = (volatile uint32_t *)(uintptr_t)(RTOS_GICD_BASE + 0x100u);
    volatile uint8_t  *gicd_ipriority  = (volatile uint8_t  *)(uintptr_t)(RTOS_GICD_BASE + 0x400u);
    volatile uint32_t *gicc_ctlr       = (volatile uint32_t *)(uintptr_t)(RTOS_GICC_BASE + 0x000u);
    volatile uint32_t *gicc_pmr        = (volatile uint32_t *)(uintptr_t)(RTOS_GICC_BASE + 0x004u);

    *gicd_igroupr0 = 0u;
    gicd_ipriority[RTOS_TIMER_PPI_INTID] = 0x80u;
    *gicd_isenabler0 = (1u << RTOS_TIMER_PPI_INTID);
    *gicc_pmr = 0xffu;
    *gicc_ctlr = 3u;
    __asm__ volatile("dsb sy; isb" ::: "memory");
    rearm_core_timer();
}

/* --- SMP Heap + Pool-1 Leak Accounting + OOM Fault Injection --- */
typedef struct {
    uint64_t addr;
    uint32_t bytes;
    uint32_t pool;
    uint32_t in_use;
} HeapRec;

static _Atomic uint32_t g_heap_lock = 0u;
static uint64_t g_heap_ptr = RTOS_HEAP_BASE;
static HeapRec  g_heap_recs[2048];
static uint32_t g_heap_rec_cnt = 0u;
static uint64_t g_pool1_live = 0u;
static uint32_t g_heap_errors = 0u;
static uint64_t g_first_core_rt_addr = 0u;

static uint32_t g_oom_stage_eq = 0u;
static uint32_t g_oom_min_bytes = 0u;
static uint32_t g_oom_max_bytes = 0u;
static uint32_t g_oom_oneshot_min = 0u;

void rtos_set_oom_trigger(uint32_t stage_eq, uint32_t min_bytes, uint32_t max_bytes, uint32_t one_shot_min) {
    rtos_spin_lock(&g_heap_lock);
    g_oom_stage_eq = stage_eq;
    g_oom_min_bytes = min_bytes;
    g_oom_max_bytes = max_bytes;
    g_oom_oneshot_min = one_shot_min;
    rtos_spin_unlock(&g_heap_lock);
}

static uint64_t do_heap_alloc(uint32_t sz, uint32_t pool_idx) {
    rtos_spin_lock(&g_heap_lock);
    if (g_oom_oneshot_min && sz >= g_oom_oneshot_min) {
        g_oom_oneshot_min = 0u;
        rtos_spin_unlock(&g_heap_lock);
        return 0u;
    }
    if (g_oom_stage_eq) {
        /* Read boot stage from 0x401ff000 + 20 if already DDR-backed */
        uint64_t par = 0u;
        __asm__ volatile("at s1e1r, %1; isb; mrs %0, par_el1" : "=r"(par) : "r"(FX_CONTROL_VA) : "memory");
        if (!(par & 1u) && (par & UINT64_C(0x0000fffffffff000)) >= RTOS_DDR_BASE) {
            uint32_t stg = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u);
            if (stg >= g_oom_stage_eq && sz >= g_oom_min_bytes && (!g_oom_max_bytes || sz <= g_oom_max_bytes)) {
                g_oom_stage_eq = 0u;
                rtos_spin_unlock(&g_heap_lock);
                return 0u;
            }
        }
    }
    uint64_t aligned = (g_heap_ptr + 63ULL) & ~63ULL;
    uint32_t take = sz < 16u ? 16u : sz;
    if (aligned + take > RTOS_HEAP_BASE + RTOS_HEAP_SIZE || g_heap_rec_cnt >= 2048u) {
        rtos_spin_unlock(&g_heap_lock);
        return 0u;
    }
    g_heap_ptr = aligned + take;
    g_heap_recs[g_heap_rec_cnt++] = (HeapRec){ aligned, sz, pool_idx, 1u };
    if (pool_idx == 1u)
        g_pool1_live += sz;
    if (!g_first_core_rt_addr && sz >= 200000u && sz <= 340000u)
        g_first_core_rt_addr = aligned;
    rtos_spin_unlock(&g_heap_lock);
    return aligned;
}

static void do_heap_free(uint64_t ptr) {
    if (!ptr) return;
    rtos_spin_lock(&g_heap_lock);
    int found = 0;
    for (uint32_t i = 0u; i < g_heap_rec_cnt; ++i) {
        if (g_heap_recs[i].addr == ptr) {
            found = 1;
            if (!g_heap_recs[i].in_use) {
                ++g_heap_errors; /* double free */
            } else {
                g_heap_recs[i].in_use = 0u;
                if (g_heap_recs[i].pool == 1u)
                    g_pool1_live -= g_heap_recs[i].bytes;
            }
            break;
        }
    }
    if (!found)
        ++g_heap_errors;
    rtos_spin_unlock(&g_heap_lock);
}

uint64_t rtos_pool1_live_bytes(void) { return g_pool1_live; }
uint32_t rtos_heap_error_count(void) { return g_heap_errors; }
uint64_t rtos_first_core_runtime_addr(void) { return g_first_core_rt_addr; }

/* --- Virtual PrFILE2 Card Filesystem (SMP-safe, 6 MiB Arena) --- */
#define MAX_FS_FILES 48u
#define MAX_FS_DIRS  32u
#define MAX_FS_FDS   32u
#define FS_STORE_BYTES (10u * 1024u * 1024u)

typedef struct {
    char     path[96];
    uint8_t *data;
    uint32_t len;
    uint32_t cap;
    uint32_t used;
} FsFile;

typedef struct {
    uint32_t in_use;
    uint32_t file_idx;
    uint32_t offset;
    uint32_t writable;
} FsFd;

typedef struct {
    uint32_t in_use;
    uint32_t count;
    uint32_t cursor;
    struct {
        char     name[48];
        uint32_t attr;
        uint32_t size;
    } entries[32];
} FsDirFd;

static _Atomic uint32_t g_fs_lock = 0u;
static uint8_t  g_fs_arena[FS_STORE_BYTES] __attribute__((aligned(64)));
static uint32_t g_fs_arena_bump = 0u;
static FsFile   g_fs_files[MAX_FS_FILES];
static char     g_fs_dirs[MAX_FS_DIRS][96];
static FsFd     g_fs_fds[MAX_FS_FDS];
static FsDirFd  g_fs_dir_fds[8];

static size_t cstr_len(const char *s, size_t lim) {
    size_t n = 0u;
    while (n < lim && s[n]) ++n;
    return n;
}

static int cstr_eq(const char *a, const char *b) {
    size_t i = 0u;
    while (a[i] && b[i]) {
        if (a[i] != b[i]) return 0;
        ++i;
    }
    return a[i] == '\0' && b[i] == '\0';
}

static int cstr_starts_with(const char *s, const char *pfx) {
    size_t i = 0u;
    while (pfx[i]) {
        if (s[i] != pfx[i]) return 0;
        ++i;
    }
    return 1;
}

static void norm_card_path(const char *raw, char out[96]) {
    size_t o = 0u;
    for (size_t i = 0u; raw[i] && o < 95u; ++i) {
        char c = raw[i];
        if (c == '/') c = '\\';
        if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
        if (c == '\\' && o > 0u && out[o - 1u] == '\\') continue;
        out[o++] = c;
    }
    while (o > 2u && out[o - 1u] == '\\') --o;
    out[o] = '\0';
}

static void add_dir_locked(const char *norm_dir) {
    if (!norm_dir[0]) return;
    for (uint32_t i = 0u; i < MAX_FS_DIRS; ++i)
        if (g_fs_dirs[i][0] && cstr_eq(g_fs_dirs[i], norm_dir))
            return;
    for (uint32_t i = 0u; i < MAX_FS_DIRS; ++i) {
        if (!g_fs_dirs[i][0]) {
            size_t n = cstr_len(norm_dir, 95u);
            memcpy(g_fs_dirs[i], norm_dir, n + 1u);
            return;
        }
    }
}

static void add_parent_dirs_locked(const char *norm_path, int include_self) {
    char tmp[96];
    size_t n = cstr_len(norm_path, 95u);
    memcpy(tmp, norm_path, n + 1u);
    for (size_t i = 2u; i < n; ++i) {
        if (tmp[i] == '\\') {
            tmp[i] = '\0';
            add_dir_locked(tmp);
            tmp[i] = '\\';
        }
    }
    if (include_self)
        add_dir_locked(tmp);
}

static int find_file_locked(const char *norm_path) {
    for (uint32_t i = 0u; i < MAX_FS_FILES; ++i)
        if (g_fs_files[i].used && cstr_eq(g_fs_files[i].path, norm_path))
            return (int)i;
    return -1;
}

static uint8_t *fs_alloc_locked(uint32_t cap) {
    uint32_t aligned = (g_fs_arena_bump + 15u) & ~15u;
    if (aligned + cap > FS_STORE_BYTES)
        rtos_fail("fs_arena_exhausted", cap);
    g_fs_arena_bump = aligned + cap;
    return &g_fs_arena[aligned];
}

static int set_file_locked(const char *raw_path, const void *data, uint32_t len) {
    char norm[96];
    norm_card_path(raw_path, norm);
    add_parent_dirs_locked(norm, 0);
    int idx = find_file_locked(norm);
    if (idx < 0) {
        for (uint32_t i = 0u; i < MAX_FS_FILES; ++i) {
            if (!g_fs_files[i].used) {
                idx = (int)i;
                break;
            }
        }
        if (idx < 0) rtos_fail("fs_files_exhausted", 0u);
        size_t pn = cstr_len(norm, 95u);
        memcpy(g_fs_files[idx].path, norm, pn + 1u);
        g_fs_files[idx].used = 1u;
    }
    if (len > g_fs_files[idx].cap || !g_fs_files[idx].data) {
        uint32_t new_cap = len < 4096u ? 4096u : ((len + 4095u) & ~4095u);
        uint8_t *nb = fs_alloc_locked(new_cap);
        if (g_fs_files[idx].data && g_fs_files[idx].len)
            memcpy(nb, g_fs_files[idx].data, g_fs_files[idx].len);
        g_fs_files[idx].data = nb;
        g_fs_files[idx].cap = new_cap;
    }
    if (data && len)
        memcpy(g_fs_files[idx].data, data, len);
    g_fs_files[idx].len = len;
    return idx;
}

void rtos_seed_card_file(const char *path, const void *data, uint32_t len) {
    rtos_spin_lock(&g_fs_lock);
    (void)set_file_locked(path, data, len);
    rtos_spin_unlock(&g_fs_lock);
}

int rtos_read_card_file(const char *path, const uint8_t **data_out, uint32_t *len_out) {
    char norm[96];
    norm_card_path(path, norm);
    rtos_spin_lock(&g_fs_lock);
    int idx = find_file_locked(norm);
    if (idx < 0) {
        rtos_spin_unlock(&g_fs_lock);
        return 0;
    }
    if (data_out) *data_out = g_fs_files[idx].data;
    if (len_out) *len_out = g_fs_files[idx].len;
    rtos_spin_unlock(&g_fs_lock);
    return 1;
}

int rtos_card_file_exists(const char *path) {
    return rtos_read_card_file(path, NULL, NULL);
}

uint32_t rtos_open_handle_count(void) {
    uint32_t open_cnt = 0u;
    rtos_spin_lock(&g_fs_lock);
    for (uint32_t i = 0u; i < MAX_FS_FDS; ++i)
        if (g_fs_fds[i].in_use) ++open_cnt;
    for (uint32_t i = 0u; i < 8u; ++i)
        if (g_fs_dir_fds[i].in_use) ++open_cnt;
    rtos_spin_unlock(&g_fs_lock);
    return open_cnt;
}

/* --- Recursive SMP Spinlocks, Mutexes, Event Flags & Core 1 Task Scheduler --- */
typedef struct {
    _Atomic uint32_t owner_key; /* 0 = free, else (core_id + 1) << 16 | (task_id + 1) */
    _Atomic uint32_t depth;
} RtosMutex;

typedef struct {
    _Atomic uint32_t bits;
} RtosEvent;

enum {
    TASK_UNUSED = 0,
    TASK_CREATED,
    TASK_READY,
    TASK_SLEEP_DELAY,
    TASK_SLEEP_EVENT,
    TASK_EXITED
};

typedef struct {
    uint32_t      state;
    El1FullFrame *frame;
    uint64_t      context_ptr;
    uint64_t      wake_cntpct;
    uint32_t      wait_ev;
    uint32_t      wait_mask;
    uint64_t      wait_out;
} RtosTask;

static _Atomic uint32_t g_sched_lock = 0u;
static RtosMutex g_mutexes[64];
static uint32_t  g_next_mutex_id = 8u;
static RtosEvent g_events[64];
static uint32_t  g_next_event_id = 2u;

static RtosTask  g_tasks[16];
static uint32_t  g_task_count = 0u;
static _Atomic uint32_t g_core1_cur_task = 0u;
static uint64_t  g_spawned_workers[16];
static uint32_t  g_spawned_worker_cnt = 0u;

uint32_t rtos_spawned_worker_count(void) { return g_spawned_worker_cnt; }
uint64_t rtos_spawned_worker_ptr(uint32_t idx) { return idx < g_spawned_worker_cnt ? g_spawned_workers[idx] : 0u; }
uint32_t rtos_core1_current_task(void) { return atomic_load_explicit(&g_core1_cur_task, memory_order_acquire); }

static inline uint64_t read_cntpct(void) {
    uint64_t v;
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(v));
    return v;
}

static inline uint64_t read_cntfrq(void) {
    uint64_t v;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
    return v ? v : 62500000ULL;
}

static uint32_t current_owner_key(uint32_t core_id) {
    uint32_t tid = (core_id == 1u) ? atomic_load_explicit(&g_core1_cur_task, memory_order_relaxed) : 0u;
    return ((core_id + 1u) << 16u) | (tid + 1u);
}

static int32_t mutex_try_acquire(uint32_t mid, uint32_t key) {
    if (mid >= 64u) return 0;
    uint32_t cur = atomic_load_explicit(&g_mutexes[mid].owner_key, memory_order_acquire);
    if (cur == key) {
        atomic_fetch_add_explicit(&g_mutexes[mid].depth, 1u, memory_order_relaxed);
        return 0;
    }
    uint32_t zero = 0u;
    if (atomic_compare_exchange_strong_explicit(&g_mutexes[mid].owner_key, &zero, key,
                                                memory_order_acquire, memory_order_relaxed)) {
        atomic_store_explicit(&g_mutexes[mid].depth, 1u, memory_order_relaxed);
        return 0;
    }
    return -50;
}

static int32_t mutex_release(uint32_t mid, uint32_t key) {
    if (mid >= 64u) return 0;
    uint32_t cur = atomic_load_explicit(&g_mutexes[mid].owner_key, memory_order_acquire);
    if (cur != key) return 0;
    uint32_t d = atomic_load_explicit(&g_mutexes[mid].depth, memory_order_relaxed);
    if (d <= 1u) {
        atomic_store_explicit(&g_mutexes[mid].depth, 0u, memory_order_relaxed);
        atomic_store_explicit(&g_mutexes[mid].owner_key, 0u, memory_order_release);
    } else {
        atomic_store_explicit(&g_mutexes[mid].depth, d - 1u, memory_order_relaxed);
    }
    return 0;
}

/* Thread-level helper functions redirected via tf->elr on Core 0 (IRQs enabled!) */
static int32_t core0_delay_thread_fn(uint64_t ticks) {
    uint64_t freq = read_cntfrq();
    uint64_t start = read_cntpct();
    uint64_t ms = (ticks == 0u) ? 1ULL : (ticks > 2ULL ? 2ULL : ticks);
    uint64_t delta = (freq / 1000ULL) * ms;
    while (read_cntpct() - start < delta)
        __asm__ volatile("yield" ::: "memory");
    return 0;
}

static int32_t core0_mutex_lock_thread_fn(uint64_t mid) {
    uint32_t key = current_owner_key(0u);
    while (mutex_try_acquire((uint32_t)(mid & 63u), key) != 0)
        __asm__ volatile("yield" ::: "memory");
    return 0;
}

static int32_t core0_event_wait_thread_fn(uint64_t ev_id, uint64_t mask, uint64_t mode, uint64_t out_p, int64_t ticks) {
    (void)mode;
    uint32_t eid = (uint32_t)(ev_id & 63u);
    uint32_t m = (uint32_t)mask;
    uint64_t freq = read_cntfrq();
    uint64_t start = read_cntpct();
    uint64_t ms = (ticks <= 0) ? 2ULL : ((uint64_t)ticks > 5ULL ? 5ULL : (uint64_t)ticks);
    uint64_t limit = (freq / 1000ULL) * ms;
    for (;;) {
        uint32_t b = atomic_load_explicit(&g_events[eid].bits, memory_order_acquire);
        if (b & m) {
            if (out_p) *(uint32_t *)(uintptr_t)out_p = b;
            return 0;
        }
        if (ticks == 0 || (read_cntpct() - start) >= limit) {
            if (out_p) *(uint32_t *)(uintptr_t)out_p = 0u;
            return -50;
        }
        __asm__ volatile("yield" ::: "memory");
    }
}

static El1FullFrame *core1_schedule_locked(El1FullFrame *cur_tf) {
    uint32_t cur = atomic_load_explicit(&g_core1_cur_task, memory_order_relaxed);
    g_tasks[cur].frame = cur_tf;
    if (!atomic_load_explicit(&g_core1_sched_active, memory_order_acquire) || g_task_count == 0u) {
        atomic_store_explicit(&g_core1_cur_task, 0u, memory_order_release);
        return g_tasks[0].frame;
    }
    uint64_t now = read_cntpct();
    for (uint32_t i = 1u; i <= g_task_count; ++i) {
        RtosTask *t = &g_tasks[i];
        if (t->state == TASK_SLEEP_DELAY && now >= t->wake_cntpct) {
            t->state = TASK_READY;
        } else if (t->state == TASK_SLEEP_EVENT) {
            uint32_t b = atomic_load_explicit(&g_events[t->wait_ev].bits, memory_order_acquire);
            if (b & t->wait_mask) {
                if (t->wait_out) *(uint32_t *)(uintptr_t)t->wait_out = b;
                t->frame->x[0] = 0u;
                t->state = TASK_READY;
            } else if (now >= t->wake_cntpct) {
                if (t->wait_out) *(uint32_t *)(uintptr_t)t->wait_out = 0u;
                t->frame->x[0] = (uint64_t)(int64_t)-50;
                t->state = TASK_READY;
            }
        }
    }
    uint32_t start = cur;
    for (uint32_t step = 1u; step <= g_task_count; ++step) {
        uint32_t cand = ((start + step - 1u) % g_task_count) + 1u;
        if (g_tasks[cand].state == TASK_READY) {
            atomic_store_explicit(&g_core1_cur_task, cand, memory_order_release);
            return g_tasks[cand].frame;
        }
    }
    atomic_store_explicit(&g_core1_cur_task, 0u, memory_order_release);
    return g_tasks[0].frame;
}

void rtos_core1_idle_loop(void) {
    /* Runs on Core 1 Task 0 with IRQs enabled (DAIF.I == 0) */
    for (;;) {
        if (atomic_load_explicit(&g_core1_sched_active, memory_order_acquire))
            __asm__ volatile("brk #0x0ff0" ::: "memory");
        __asm__ volatile("yield" ::: "memory");
    }
}

/* --- GUI / Reader / PTP / Safe Format / Virtual NVM State --- */
static uint64_t g_current_gui_page = 0u;
static uint64_t g_about_work_va = 0u;
static int      g_fail_next_measure = 0;

static uint32_t g_stock_fmt_calls = 0u;
static uint32_t g_internal_nor_writes = 0u;
static uint8_t  g_stock_nvm_blocks[16][256];
static uint8_t  g_stock_nvm_valid[16];

static uint32_t g_ptp_tx_len = 0u;
static uint32_t g_ptp_has_tx = 0u;
static uint32_t g_ptp_last_code = 0u;

void rtos_set_about_work_va(uint64_t va, int fail_once) {
    g_about_work_va = va;
    g_fail_next_measure = fail_once;
}
void rtos_set_current_gui_page(uint64_t page_va) { g_current_gui_page = page_va; }
void rtos_ptp_reset_tx(void) { g_ptp_has_tx = 0u; g_ptp_tx_len = 0u; }
uint32_t rtos_ptp_last_resp(void) { return g_ptp_last_code; }
int rtos_ptp_last_tx(const uint8_t **data_out, uint32_t *len_out) {
    if (!g_ptp_has_tx) return 0;
    *data_out = (const uint8_t *)(uintptr_t)RTOS_PTP_TX_VA;
    *len_out = g_ptp_tx_len;
    return 1;
}
uint32_t rtos_stock_format_calls(void) { return g_stock_fmt_calls; }
uint32_t rtos_internal_nor_nvm_writes(void) { return g_internal_nor_writes; }

void rtos_reset_runtime_services(const FxQemuTargetConfig *cfg, int reset_card_fs) {
    g_cfg = cfg;
    g_heap_ptr = RTOS_HEAP_BASE;
    g_heap_rec_cnt = 0u;
    g_pool1_live = 0u;
    g_heap_errors = 0u;
    g_first_core_rt_addr = 0u;
    g_oom_stage_eq = 0u;
    g_oom_min_bytes = 0u;
    g_oom_max_bytes = 0u;
    g_oom_oneshot_min = 0u;
    atomic_store_explicit(&g_drive_status_override, 0u, memory_order_release);

    memset(g_mutexes, 0, sizeof(g_mutexes));
    g_next_mutex_id = 8u;
    memset(g_events, 0, sizeof(g_events));
    g_next_event_id = 2u;

    memset(&g_tasks[1], 0, sizeof(g_tasks) - sizeof(g_tasks[0]));
    g_task_count = 0u;
    g_core1_cur_task = 0u;
    g_spawned_worker_cnt = 0u;

    g_current_gui_page = 0u;
    g_about_work_va = 0u;
    g_fail_next_measure = 0;
    g_stock_fmt_calls = 0u;
    g_internal_nor_writes = 0u;
    memset(g_stock_nvm_valid, 0, sizeof(g_stock_nvm_valid));
    g_ptp_has_tx = 0u;
    g_ptp_tx_len = 0u;
    g_ptp_last_code = 0u;

    memset(g_fs_fds, 0, sizeof(g_fs_fds));
    memset(g_fs_dir_fds, 0, sizeof(g_fs_dir_fds));

    if (reset_card_fs) {
        g_fs_arena_bump = 0u;
        memset(g_fs_files, 0, sizeof(g_fs_files));
        memset(g_fs_dirs, 0, sizeof(g_fs_dirs));
        add_dir_locked("A:");
        add_dir_locked("A:\\FENESTRA");
        add_dir_locked("A:\\FENESTRA\\PORTS");
        const uint8_t *blob = (const uint8_t *)(uintptr_t)RTOS_BLOB_ADDR;
        const FxInitialFileDesc *ifiles = (const FxInitialFileDesc *)(blob + cfg->init_files_offset);
        for (uint32_t i = 0u; i < cfg->init_file_count; ++i)
            (void)set_file_locked(ifiles[i].path, blob + ifiles[i].data_offset, ifiles[i].byte_len);
    }
}

static void unwind_prologue(El1FullFrame *tf, uint32_t unwind_idx) {
    if (!g_cfg || unwind_idx >= g_cfg->unwind_count)
        rtos_fail("bad_unwind_idx", unwind_idx);
    const FxPrologueUnwind *u = &g_cfg->unwinds[unwind_idx];
    uint64_t orig_sp = (uint64_t)((int64_t)tf->sp - (int64_t)u->sp_delta);
    for (uint32_t i = 0u; i < u->count; ++i) {
        uint32_t r = u->saved[i].reg_idx;
        if (r >= 19u && r <= 30u) {
            uint64_t addr = (uint64_t)((int64_t)orig_sp + (int64_t)u->saved[i].rel_off);
            tf->x[r] = *(const uint64_t *)(uintptr_t)addr;
        }
    }
    tf->sp = orig_sp;
}

/* --- Synchronous & IRQ Exception Handlers --- */
El1FullFrame *el1_irq_handler(El1FullFrame *tf) {
    uint32_t core = rtos_core_id();
    volatile uint32_t *gicc_iar  = (volatile uint32_t *)(uintptr_t)(RTOS_GICC_BASE + 0x00Cu);
    volatile uint32_t *gicc_eoir = (volatile uint32_t *)(uintptr_t)(RTOS_GICC_BASE + 0x010u);
    uint32_t iar = *gicc_iar;
    uint32_t intid = iar & 0x3ffu;
    if (intid == RTOS_TIMER_PPI_INTID) {
        atomic_fetch_add_explicit(&g_core_timer_irqs[core], 1u, memory_order_relaxed);
        rearm_core_timer();
    }
    if (intid < 1020u)
        *gicc_eoir = iar;
    return tf;
}

El1FullFrame *el1_unexpected_handler(El1FullFrame *tf) {
    uart_puts("UNEXP_VEC id="); uart_dec(tf->vec_id);
    uart_puts(" core="); uart_dec(rtos_core_id());
    uart_puts(" esr="); uart_hex(tf->esr);
    uart_puts(" elr="); uart_hex(tf->elr);
    uart_puts(" far="); uart_hex(tf->far);
    uart_puts("\n");
    semi_exit(98u);
}

El1FullFrame *el1_sync_handler(El1FullFrame *tf) {
    uint32_t core = rtos_core_id();
    uint32_t ec = (uint32_t)(tf->esr >> 26u);

    /* 1. Expected EL1 Data Abort for planted PA == VA negative control! */
    if (ec == 0x25u && atomic_load_explicit(&g_expect_data_abort[core], memory_order_acquire)) {
        atomic_store_explicit(&g_caught_esr[core], tf->esr, memory_order_relaxed);
        atomic_store_explicit(&g_caught_far[core], tf->far, memory_order_relaxed);
        atomic_store_explicit(&g_expect_data_abort[core], 0u, memory_order_release);
        tf->elr += 4u;
        return tf;
    }

    if (ec != 0x3cu) {
        uart_puts("EL1_SYNC_FAULT core="); uart_dec(core);
        uart_puts(" esr="); uart_hex(tf->esr);
        uart_puts(" elr="); uart_hex(tf->elr);
        uart_puts(" far="); uart_hex(tf->far);
        uart_puts(" lr="); uart_hex(tf->x[30]);
        uart_puts("\n");
        semi_exit(99u);
    }

    uint32_t trap_id = (uint32_t)(tf->esr & 0xffffu);
    uintptr_t orig_frame_end = (uintptr_t)tf + sizeof(El1FullFrame);

    /* Core 1 scheduler yield / task exit */
    if (trap_id == TRAP_CORE1_YIELD) {
        tf->elr += 4u;
        rtos_spin_lock(&g_sched_lock);
        El1FullFrame *next = core1_schedule_locked(tf);
        rtos_spin_unlock(&g_sched_lock);
        return next;
    }
    if (trap_id == TRAP_TASK_EXIT) {
        rtos_spin_lock(&g_sched_lock);
        if (core == 1u && g_core1_cur_task > 0u)
            g_tasks[g_core1_cur_task].state = TASK_EXITED;
        El1FullFrame *next = core1_schedule_locked(tf);
        rtos_spin_unlock(&g_sched_lock);
        return next;
    }

    /* Generic displaced prologue unwind + return 0 */
    if (trap_id >= TRAP_UNWIND_RET0_BASE && trap_id < TRAP_UNWIND_RET0_BASE + 32u) {
        unwind_prologue(tf, trap_id - TRAP_UNWIND_RET0_BASE);
        tf->x[0] = 0u;
        tf->elr = tf->x[30];
        goto out_relocate;
    }

    uint64_t ret = 0u;
    switch (trap_id) {
    case TRAP_ZERO:
        ret = 0u;
        break;
    case TRAP_ONE:
        ret = 1u;
        break;
    case TRAP_HEAP_ALLOC:
        ret = do_heap_alloc((uint32_t)tf->x[0], (uint32_t)tf->x[1]);
        break;
    case TRAP_HEAP_FREE:
        do_heap_free(tf->x[0]);
        ret = 0u;
        break;
    case TRAP_TASK_CREATE: {
        const uint64_t *tp = (const uint64_t *)(uintptr_t)tf->x[0];
        uint64_t ctx = tp[1];
        uint64_t entry = tp[2];
        uint64_t sbytes = tp[4];
        uint64_t stack = tp[5];
        rtos_spin_lock(&g_sched_lock);
        if (g_task_count >= 15u) rtos_fail("task_slots_full", 0u);
        uint32_t tid = ++g_task_count;
        uint64_t sp_top = (stack + sbytes) & ~UINT64_C(15);
        El1FullFrame *f = (El1FullFrame *)(uintptr_t)(sp_top - sizeof(El1FullFrame));
        memset(f, 0, sizeof(*f));
        f->x[0] = ctx;
        f->x[30] = (uint64_t)(uintptr_t)&rtos_task_exit_tramp;
        f->sp = sp_top;
        f->elr = entry;
        f->spsr = UINT64_C(0x345); /* EL1h, DAIF.I == 0 (hardware GICv2 timer IRQs enabled!) */
        f->cpacr = (UINT64_C(3) << 20u);
        g_tasks[tid] = (RtosTask){ TASK_CREATED, f, ctx, 0u, 0u, 0u, 0u };
        if (ctx >= RTOS_DDR_BASE && *(const uint32_t *)(uintptr_t)ctx == UINT32_C(0x46504d57) &&
            g_spawned_worker_cnt < 16u) {
            g_spawned_workers[g_spawned_worker_cnt++] = ctx;
        }
        rtos_spin_unlock(&g_sched_lock);
        ret = tid;
        break;
    }
    case TRAP_TASK_RESUME: {
        uint32_t tid = (uint32_t)tf->x[0];
        rtos_spin_lock(&g_sched_lock);
        if (tid >= 1u && tid <= g_task_count && g_tasks[tid].state == TASK_CREATED)
            g_tasks[tid].state = TASK_READY;
        rtos_spin_unlock(&g_sched_lock);
        ret = 0u;
        break;
    }
    case TRAP_TASK_DELAY: {
        uint32_t ticks = (uint32_t)tf->x[0];
        if (core == 1u && g_core1_cur_task > 0u) {
            tf->x[0] = 0u;
            tf->elr = tf->x[30];
            uint64_t step = (ticks == 0u) ? 1ULL : (ticks > 4u ? 4ULL : (uint64_t)ticks);
            rtos_spin_lock(&g_sched_lock);
            g_tasks[g_core1_cur_task].wake_cntpct = read_cntpct() + step * (read_cntfrq() / 10000ULL);
            g_tasks[g_core1_cur_task].state = TASK_SLEEP_DELAY;
            El1FullFrame *next = core1_schedule_locked(tf);
            rtos_spin_unlock(&g_sched_lock);
            return next;
        }
        tf->elr = (uint64_t)(uintptr_t)&core0_delay_thread_fn;
        return tf;
    }
    case TRAP_DRIVE_INDEX: {
        const char *spec = (const char *)(uintptr_t)tf->x[0];
        char c0 = spec ? spec[0] : '\0';
        if (c0 >= 'a' && c0 <= 'z') c0 = (char)(c0 - 'a' + 'A');
        ret = (spec && c0 == 'A' && spec[1] == ':') ? 0u : UINT32_C(0x80000001);
        break;
    }
    case TRAP_DRIVE_STATUS: {
        uint32_t ov = atomic_load_explicit(&g_drive_status_override, memory_order_acquire);
        ret = ((uint32_t)tf->x[0] == 0u) ? ov : UINT32_C(0x80001001);
        break;
    }
    case TRAP_CARD_OPEN: {
        char norm[96];
        norm_card_path((const char *)(uintptr_t)tf->x[0], norm);
        uint32_t flags = (uint32_t)tf->x[1];
        rtos_spin_lock(&g_fs_lock);
        int fidx = (flags != 0u) ? set_file_locked(norm, NULL, 0u) : find_file_locked(norm);
        int fd = -1;
        if (fidx >= 0) {
            for (uint32_t i = 0u; i < MAX_FS_FDS; ++i) {
                if (!g_fs_fds[i].in_use) {
                    g_fs_fds[i] = (FsFd){ 1u, (uint32_t)fidx, 0u, flags != 0u };
                    fd = (int)(i + 16u);
                    break;
                }
            }
        }
        rtos_spin_unlock(&g_fs_lock);
        ret = (fd >= 0) ? (uint64_t)(uint32_t)fd : UINT32_C(0x80000010);
        break;
    }
    case TRAP_CARD_READ: {
        uint32_t fd = (uint32_t)tf->x[0];
        uint8_t *dst = (uint8_t *)(uintptr_t)tf->x[1];
        uint32_t room = (uint32_t)tf->x[2];
        uint32_t *got_p = (uint32_t *)(uintptr_t)tf->x[3];
        rtos_spin_lock(&g_fs_lock);
        if (fd < 16u || fd - 16u >= MAX_FS_FDS || !g_fs_fds[fd - 16u].in_use) {
            rtos_spin_unlock(&g_fs_lock);
            if (got_p) *got_p = 0u;
            ret = 1u;
            break;
        }
        FsFd *h = &g_fs_fds[fd - 16u];
        FsFile *f = &g_fs_files[h->file_idx];
        uint32_t avail = (h->offset < f->len) ? (f->len - h->offset) : 0u;
        uint32_t n = avail < room ? avail : room;
        if (n && dst) memcpy(dst, f->data + h->offset, n);
        h->offset += n;
        rtos_spin_unlock(&g_fs_lock);
        if (got_p) *got_p = n;
        ret = 0u;
        break;
    }
    case TRAP_CARD_WRITE: {
        uint32_t fd = (uint32_t)tf->x[0];
        const uint8_t *src = (const uint8_t *)(uintptr_t)tf->x[1];
        uint32_t sz = (uint32_t)tf->x[2];
        uint32_t *done_p = (uint32_t *)(uintptr_t)tf->x[3];
        rtos_spin_lock(&g_fs_lock);
        if (fd < 16u || fd - 16u >= MAX_FS_FDS || !g_fs_fds[fd - 16u].in_use) {
            rtos_spin_unlock(&g_fs_lock);
            if (done_p) *done_p = 0u;
            ret = 1u;
            break;
        }
        FsFd *h = &g_fs_fds[fd - 16u];
        FsFile *f = &g_fs_files[h->file_idx];
        uint32_t end = h->offset + sz;
        if (end > f->cap) {
            uint32_t new_cap = f->cap ? f->cap * 2u : 4096u;
            while (new_cap < end) new_cap *= 2u;
            uint8_t *nb = fs_alloc_locked(new_cap);
            if (f->data && f->len) memcpy(nb, f->data, f->len);
            f->data = nb;
            f->cap = new_cap;
        }
        if (h->offset > f->len)
            memset(f->data + f->len, 0, h->offset - f->len);
        if (sz && src)
            memcpy(f->data + h->offset, src, sz);
        h->offset = end;
        if (end > f->len) f->len = end;
        rtos_spin_unlock(&g_fs_lock);
        if (done_p) *done_p = sz;
        ret = 0u;
        break;
    }
    case TRAP_CARD_CLOSE: {
        uint32_t fd = (uint32_t)tf->x[0];
        rtos_spin_lock(&g_fs_lock);
        if (fd >= 16u && fd - 16u < MAX_FS_FDS)
            g_fs_fds[fd - 16u].in_use = 0u;
        rtos_spin_unlock(&g_fs_lock);
        ret = 0u;
        break;
    }
    case TRAP_CARD_UNLINK: {
        char norm[96];
        norm_card_path((const char *)(uintptr_t)tf->x[0], norm);
        rtos_spin_lock(&g_fs_lock);
        int idx = find_file_locked(norm);
        if (idx >= 0) g_fs_files[idx].used = 0u;
        rtos_spin_unlock(&g_fs_lock);
        ret = (idx >= 0) ? 0u : UINT32_C(0x80000010);
        break;
    }
    case TRAP_CARD_RENAME: {
        char src_n[96], dst_n[96];
        norm_card_path((const char *)(uintptr_t)tf->x[0], src_n);
        norm_card_path((const char *)(uintptr_t)tf->x[1], dst_n);
        rtos_spin_lock(&g_fs_lock);
        int sidx = find_file_locked(src_n);
        if (sidx < 0) {
            rtos_spin_unlock(&g_fs_lock);
            ret = UINT32_C(0x80000010);
            break;
        }
        int didx = find_file_locked(dst_n);
        if (didx >= 0 && didx != sidx)
            g_fs_files[didx].used = 0u;
        add_parent_dirs_locked(dst_n, 0);
        size_t dn = cstr_len(dst_n, 95u);
        memcpy(g_fs_files[sidx].path, dst_n, dn + 1u);
        rtos_spin_unlock(&g_fs_lock);
        ret = 0u;
        break;
    }
    case TRAP_CARD_MKDIR: {
        char norm[96];
        norm_card_path((const char *)(uintptr_t)tf->x[0], norm);
        rtos_spin_lock(&g_fs_lock);
        add_parent_dirs_locked(norm, 1);
        rtos_spin_unlock(&g_fs_lock);
        ret = 0u;
        break;
    }
    case TRAP_CARD_RMDIR: {
        char norm[96], pfx[98];
        norm_card_path((const char *)(uintptr_t)tf->x[0], norm);
        size_t nl = cstr_len(norm, 95u);
        memcpy(pfx, norm, nl);
        pfx[nl] = '\\';
        pfx[nl + 1u] = '\0';
        rtos_spin_lock(&g_fs_lock);
        int nonempty = 0;
        for (uint32_t i = 0u; i < MAX_FS_FILES; ++i)
            if (g_fs_files[i].used && cstr_starts_with(g_fs_files[i].path, pfx))
                nonempty = 1;
        for (uint32_t i = 0u; i < MAX_FS_DIRS; ++i)
            if (g_fs_dirs[i][0] && cstr_starts_with(g_fs_dirs[i], pfx))
                nonempty = 1;
        if (!nonempty) {
            for (uint32_t i = 0u; i < MAX_FS_DIRS; ++i)
                if (g_fs_dirs[i][0] && cstr_eq(g_fs_dirs[i], norm))
                    g_fs_dirs[i][0] = '\0';
        }
        rtos_spin_unlock(&g_fs_lock);
        ret = nonempty ? UINT32_C(0x80000020) : 0u;
        break;
    }
    case TRAP_CARD_DIR_OPEN: {
        char norm[96], pfx[98];
        norm_card_path((const char *)(uintptr_t)tf->x[0], norm);
        uint32_t *fd_out = (uint32_t *)(uintptr_t)tf->x[1];
        size_t nl = cstr_len(norm, 95u);
        memcpy(pfx, norm, nl);
        pfx[nl] = '\\';
        pfx[nl + 1u] = '\0';
        rtos_spin_lock(&g_fs_lock);
        int exists = 0;
        for (uint32_t i = 0u; i < MAX_FS_DIRS; ++i)
            if (g_fs_dirs[i][0] && cstr_eq(g_fs_dirs[i], norm)) exists = 1;
        for (uint32_t i = 0u; i < MAX_FS_FILES; ++i)
            if (g_fs_files[i].used && cstr_starts_with(g_fs_files[i].path, pfx)) exists = 1;
        int slot = -1;
        if (exists) {
            for (uint32_t i = 0u; i < 8u; ++i)
                if (!g_fs_dir_fds[i].in_use) { slot = (int)i; break; }
        }
        if (!exists || slot < 0) {
            rtos_spin_unlock(&g_fs_lock);
            if (fd_out) *fd_out = 0xffffffffu;
            ret = UINT32_C(0x80000010);
            break;
        }
        FsDirFd *d = &g_fs_dir_fds[slot];
        memset(d, 0, sizeof(*d));
        d->in_use = 1u;
        for (uint32_t i = 0u; i < MAX_FS_FILES && d->count < 32u; ++i) {
            if (!g_fs_files[i].used || !cstr_starts_with(g_fs_files[i].path, pfx)) continue;
            const char *rest = g_fs_files[i].path + nl + 1u;
            size_t seg = 0u;
            while (rest[seg] && rest[seg] != '\\') ++seg;
            if (!seg || seg >= 48u) continue;
            char child[48];
            memcpy(child, rest, seg);
            child[seg] = '\0';
            uint32_t attr = rest[seg] == '\\' ? 0x10u : 0x20u;
            uint32_t sz = rest[seg] == '\\' ? 0u : g_fs_files[i].len;
            int dup = 0;
            for (uint32_t k = 0u; k < d->count; ++k)
                if (cstr_eq(d->entries[k].name, child)) { dup = 1; break; }
            if (!dup) {
                memcpy(d->entries[d->count].name, child, seg + 1u);
                d->entries[d->count].attr = attr;
                d->entries[d->count].size = sz;
                ++d->count;
            }
        }
        for (uint32_t i = 0u; i < MAX_FS_DIRS && d->count < 32u; ++i) {
            if (!g_fs_dirs[i][0] || !cstr_starts_with(g_fs_dirs[i], pfx)) continue;
            const char *rest = g_fs_dirs[i] + nl + 1u;
            size_t seg = 0u;
            while (rest[seg] && rest[seg] != '\\') ++seg;
            if (!seg || rest[seg] == '\\' || seg >= 48u) continue;
            int dup = 0;
            for (uint32_t k = 0u; k < d->count; ++k)
                if (cstr_eq(d->entries[k].name, rest)) { dup = 1; break; }
            if (!dup) {
                memcpy(d->entries[d->count].name, rest, seg + 1u);
                d->entries[d->count].attr = 0x10u;
                d->entries[d->count].size = 0u;
                ++d->count;
            }
        }
        rtos_spin_unlock(&g_fs_lock);
        if (fd_out) *fd_out = (uint32_t)(slot + 100u);
        ret = 0u;
        break;
    }
    case TRAP_CARD_DIR_NEXT: {
        uint32_t dfd = (uint32_t)tf->x[0];
        uint8_t *buf = (uint8_t *)(uintptr_t)tf->x[1];
        rtos_spin_lock(&g_fs_lock);
        if (dfd < 100u || dfd - 100u >= 8u || !g_fs_dir_fds[dfd - 100u].in_use) {
            rtos_spin_unlock(&g_fs_lock);
            ret = UINT32_C(0x80000030);
            break;
        }
        FsDirFd *d = &g_fs_dir_fds[dfd - 100u];
        if (d->cursor >= d->count) {
            rtos_spin_unlock(&g_fs_lock);
            ret = UINT32_C(0x80000030);
            break;
        }
        uint32_t cur = d->cursor++;
        memset(buf, 0, 0x220u);
        const char *nm = d->entries[cur].name;
        for (uint32_t k = 0u; nm[k] && k < 47u; ++k) {
            if (k < 12u) buf[k] = (uint8_t)nm[k];
            buf[14u + k * 2u] = (uint8_t)nm[k];
            buf[15u + k * 2u] = 0u;
        }
        buf[0x20eu] = (uint8_t)d->entries[cur].attr;
        *(uint64_t *)(void *)(buf + 0x218u) = d->entries[cur].size;
        rtos_spin_unlock(&g_fs_lock);
        ret = 0u;
        break;
    }
    case TRAP_CARD_DIR_CLOSE: {
        uint32_t dfd = (uint32_t)tf->x[0];
        rtos_spin_lock(&g_fs_lock);
        if (dfd >= 100u && dfd - 100u < 8u)
            g_fs_dir_fds[dfd - 100u].in_use = 0u;
        rtos_spin_unlock(&g_fs_lock);
        ret = 0u;
        break;
    }
    case TRAP_CTX_ATTR:
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_attributes(
            (const FxNativeMmuContext *)(uintptr_t)tf->x[0], tf->x[1], (uint32_t *)(uintptr_t)tf->x[2]);
        break;
    case TRAP_MMU_ATTR:
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_attributes(
            (const FxNativeMmuContext *)(uintptr_t)g_cfg->mmu_ctx_va, tf->x[0], (uint32_t *)(uintptr_t)tf->x[1]);
        break;
    case TRAP_CTX_TRANSLATE:
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_translate(
            (const FxNativeMmuContext *)(uintptr_t)tf->x[0], tf->x[1], (uint64_t *)(uintptr_t)tf->x[2]);
        break;
    case TRAP_MMU_INVALIDATE:
        rtos_mmu_invalidate_all();
        ret = 0u;
        break;
    case TRAP_CTX_MAP_CONT:
        unwind_prologue(tf, 0u);
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_map(
            (FxNativeMmuContext *)(uintptr_t)tf->x[0], tf->x[1], tf->x[2], tf->x[3],
            (uint32_t)tf->x[4], (uint32_t)tf->x[5]);
        break;
    case TRAP_CTX_UNMAP_CONT:
        unwind_prologue(tf, 1u);
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_unmap(
            (FxNativeMmuContext *)(uintptr_t)tf->x[0], tf->x[1], tf->x[2], (uint32_t)tf->x[3]);
        break;
    case TRAP_CTX_PROTECT_CONT:
        unwind_prologue(tf, 2u);
        ret = (uint64_t)(int64_t)rtos_mmu_ctx_protect(
            (FxNativeMmuContext *)(uintptr_t)tf->x[0], tf->x[1], tf->x[2], (uint32_t)tf->x[3]);
        break;
    case TRAP_SPIN_INIT: {
        uint64_t *p = (uint64_t *)(uintptr_t)tf->x[0];
        if (p) {
            __atomic_store_n(&p[0], UINT64_C(0xff), __ATOMIC_RELEASE);
            __atomic_store_n(&p[1], 0u, __ATOMIC_RELEASE);
        }
        ret = 0u;
        break;
    }
    case TRAP_SPIN_TRY: {
        /* Real SMP per-CPU recursive Nikon 16-byte spinlock: lo32=owner_core (0xff=free), hi32=depth */
        uint64_t *p = (uint64_t *)(uintptr_t)tf->x[0];
        if (!p) { ret = (uint64_t)(int64_t)-1009; break; }
        uint64_t cur = __atomic_load_n(p, __ATOMIC_ACQUIRE);
        uint32_t owner = (uint32_t)(cur & 0xffu);
        uint32_t depth = (uint32_t)(cur >> 32u);
        if (owner == core) {
            uint64_t next = ((uint64_t)(depth + 1u) << 32u) | (uint64_t)core;
            __atomic_store_n(p, next, __ATOMIC_RELEASE);
            ret = 0u;
        } else if (owner == 0xffu) {
            uint64_t expected = cur;
            uint64_t wanted = (UINT64_C(1) << 32u) | (uint64_t)core;
            if (__atomic_compare_exchange_n(p, &expected, wanted, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED))
                ret = 0u;
            else
                ret = (uint64_t)(int64_t)-1009;
        } else {
            ret = (uint64_t)(int64_t)-1009;
        }
        break;
    }
    case TRAP_SPIN_UNLOCK: {
        uint64_t *p = (uint64_t *)(uintptr_t)tf->x[0];
        if (p) {
            uint64_t cur = __atomic_load_n(p, __ATOMIC_ACQUIRE);
            uint32_t depth = (uint32_t)(cur >> 32u);
            if (depth <= 1u)
                __atomic_store_n(p, UINT64_C(0xff), __ATOMIC_RELEASE);
            else
                __atomic_store_n(p, ((uint64_t)(depth - 1u) << 32u) | (cur & 0xffu), __ATOMIC_RELEASE);
        }
        ret = 0u;
        break;
    }
    case TRAP_MUTEX_CREATE: {
        rtos_spin_lock(&g_sched_lock);
        uint32_t mid = g_next_mutex_id < 60u ? g_next_mutex_id++ : 59u;
        rtos_spin_unlock(&g_sched_lock);
        ret = mid;
        break;
    }
    case TRAP_MUTEX_TRYLOCK:
        ret = (uint64_t)(int64_t)mutex_try_acquire((uint32_t)(tf->x[0] & 63u), current_owner_key(core));
        break;
    case TRAP_MUTEX_LOCK: {
        uint32_t mid = (uint32_t)(tf->x[0] & 63u);
        uint32_t key = current_owner_key(core);
        if (mutex_try_acquire(mid, key) == 0) {
            ret = 0u;
            break;
        }
        if (core == 0u) {
            tf->elr = (uint64_t)(uintptr_t)&core0_mutex_lock_thread_fn;
            return tf;
        }
        if (core == 1u && g_core1_cur_task > 0u) {
            /* Keep tf->elr on this BRK so re-entry retries mutex_try_acquire cleanly! */
            rtos_spin_lock(&g_sched_lock);
            g_tasks[g_core1_cur_task].wake_cntpct = read_cntpct() + (read_cntfrq() / 5000ULL);
            g_tasks[g_core1_cur_task].state = TASK_SLEEP_DELAY;
            El1FullFrame *next = core1_schedule_locked(tf);
            rtos_spin_unlock(&g_sched_lock);
            return next;
        }
        while (mutex_try_acquire(mid, key) != 0)
            __asm__ volatile("yield" ::: "memory");
        ret = 0u;
        break;
    }
    case TRAP_MUTEX_UNLOCK:
        ret = (uint64_t)(int64_t)mutex_release((uint32_t)(tf->x[0] & 63u), current_owner_key(core));
        break;
    case TRAP_EVENT_CREATE: {
        rtos_spin_lock(&g_sched_lock);
        uint32_t eid = g_next_event_id < 63u ? g_next_event_id++ : 62u;
        atomic_store_explicit(&g_events[eid].bits, 0u, memory_order_relaxed);
        rtos_spin_unlock(&g_sched_lock);
        ret = eid;
        break;
    }
    case TRAP_EVENT_SET: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t bits = (uint32_t)tf->x[1];
        atomic_fetch_or_explicit(&g_events[eid].bits, bits, memory_order_release);
        if (eid == 1u && (bits & 0x4000u) && g_cfg && g_cfg->nor_cpu_callback_va) {
            uint64_t cb = *(const volatile uint64_t *)(uintptr_t)g_cfg->nor_cpu_callback_va;
            atomic_fetch_or_explicit(&g_events[eid].bits, 0x8000u, memory_order_release);
            if (cb) {
                tf->x[16] = cb;
                tf->elr = (uint64_t)(uintptr_t)&rtos_nor_cb_tramp;
                return tf;
            }
        }
        ret = 0u;
        break;
    }
    case TRAP_EVENT_CLEAR: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t keep_mask = (uint32_t)tf->x[1];
        atomic_fetch_and_explicit(&g_events[eid].bits, keep_mask, memory_order_acq_rel);
        ret = 0u;
        break;
    }
    case TRAP_EVENT_WAIT_5: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t mask = (uint32_t)tf->x[1];
        uint32_t mode = (uint32_t)tf->x[2];
        uint32_t *out_p = (uint32_t *)(uintptr_t)tf->x[3];
        int32_t tmout = (int32_t)(uint32_t)tf->x[4];
        uint32_t b = atomic_load_explicit(&g_events[eid].bits, memory_order_acquire);
        if (b & mask) {
            if (out_p) *out_p = b;
            ret = 0u;
            break;
        }
        if (tmout == 0) {
            if (out_p) *out_p = 0u;
            ret = (uint64_t)(int64_t)-50;
            break;
        }
        if (core == 1u && g_core1_cur_task > 0u) {
            tf->elr = tf->x[30];
            rtos_spin_lock(&g_sched_lock);
            RtosTask *t = &g_tasks[g_core1_cur_task];
            t->wait_ev = eid;
            t->wait_mask = mask;
            t->wait_out = (uint64_t)(uintptr_t)out_p;
            if (tmout < 0) {
                t->wake_cntpct = UINT64_MAX;
            } else {
                uint64_t ms = (uint32_t)tmout > 5u ? 5ULL : (uint64_t)(uint32_t)tmout;
                t->wake_cntpct = read_cntpct() + ms * (read_cntfrq() / 1000ULL);
            }
            t->state = TASK_SLEEP_EVENT;
            El1FullFrame *next = core1_schedule_locked(tf);
            rtos_spin_unlock(&g_sched_lock);
            return next;
        }
        (void)mode;
        tf->elr = (uint64_t)(uintptr_t)&core0_event_wait_thread_fn;
        return tf;
    }
    case TRAP_NOR_POST: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t bits = (uint32_t)tf->x[1];
        atomic_fetch_or_explicit(&g_events[eid].bits, bits | 0x8000u, memory_order_release);
        if (g_cfg && g_cfg->nor_cpu_callback_va) {
            uint64_t cb = *(const volatile uint64_t *)(uintptr_t)g_cfg->nor_cpu_callback_va;
            if (cb) {
                tf->x[16] = cb;
                tf->elr = (uint64_t)(uintptr_t)&rtos_nor_cb_tramp;
                return tf;
            }
        }
        ret = 0u;
        break;
    }
    case TRAP_NOR_CLEAR: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t clr_bits = (uint32_t)tf->x[1];
        atomic_fetch_and_explicit(&g_events[eid].bits, ~clr_bits, memory_order_acq_rel);
        ret = 0u;
        break;
    }
    case TRAP_NOR_WAIT_4: {
        uint32_t eid = (uint32_t)(tf->x[0] & 63u);
        uint32_t *out_p = (uint32_t *)(uintptr_t)tf->x[3];
        if (out_p)
            *out_p = atomic_load_explicit(&g_events[eid].bits, memory_order_acquire) | 0x8000u;
        ret = 0u;
        break;
    }
    case TRAP_NOR_INNER:
        ret = ((uint32_t)tf->x[0] == 1u) ? (RTOS_WORK_RAM_BASE + UINT64_C(0x00150000)) : 0u;
        break;
    case TRAP_NOR_DESCRIBE: {
        uint32_t rid = (uint32_t)tf->x[0];
        uint64_t *out_p = (uint64_t *)(uintptr_t)tf->x[1];
        if (rid != 1u || !out_p) {
            ret = 0u;
            break;
        }
        out_p[0] = RTOS_WORK_RAM_BASE + UINT64_C(0x00150000);
        out_p[1] = g_cfg->nor_res1_rom_va;
        uint32_t *u32p = (uint32_t *)(void *)(out_p + 2);
        u32p[0] = 0u;
        u32p[1] = 16u;
        u32p[2] = 16u;
        u32p[3] = 0u;
        ret = 1u;
        break;
    }
    case TRAP_FORMAT_CONT:
        unwind_prologue(tf, 3u);
        ++g_stock_fmt_calls;
        ret = 0u;
        break;
    case TRAP_FORMAT_MBR_CONT:
        unwind_prologue(tf, 4u);
        ++g_stock_fmt_calls;
        ret = 0u;
        break;
    case TRAP_NVM_WRITE_SCHEMA_CONT:
        unwind_prologue(tf, 5u);
        ++g_internal_nor_writes;
        ret = 1u;
        break;
    case TRAP_NVM_READ_SCHEMA_CONT:
        unwind_prologue(tf, 6u);
        ret = 1u;
        break;
    case TRAP_NVM_WRITE_BLOCK_CONT: {
        unwind_prologue(tf, 7u);
        ++g_internal_nor_writes;
        uint32_t bid = (uint32_t)tf->x[0] & 15u;
        const uint8_t *buf = (const uint8_t *)(uintptr_t)tf->x[1];
        uint32_t n = (uint32_t)tf->x[2];
        if (n > 256u) n = 256u;
        if (buf && n) memcpy(g_stock_nvm_blocks[bid], buf, n);
        g_stock_nvm_valid[bid] = 1u;
        ret = 1u;
        break;
    }
    case TRAP_NVM_READ_BLOCK_CONT: {
        unwind_prologue(tf, 8u);
        uint32_t bid = (uint32_t)tf->x[0] & 15u;
        uint8_t *buf = (uint8_t *)(uintptr_t)tf->x[1];
        uint32_t n = (uint32_t)tf->x[2];
        if (buf && n) {
            if (g_stock_nvm_valid[bid])
                memcpy(buf, g_stock_nvm_blocks[bid], n > 256u ? 256u : n);
            else
                memset(buf, 0xAA, n);
        }
        ret = 1u;
        break;
    }
    case TRAP_NVM_ERASE_BLOCK_CONT:
        unwind_prologue(tf, 9u);
        ++g_internal_nor_writes;
        ret = 1u;
        break;
    case TRAP_GUI_CUR_PAGE:
        ret = g_current_gui_page;
        break;
    case TRAP_GUI_FIND_ROW: {
        uint32_t wid = (uint32_t)tf->x[0];
        if (wid == 0x7fe0u) {
            ret = 0u;
        } else if (g_cfg && wid == g_cfg->gui_title_child_id && g_current_gui_page) {
            uint64_t modal_title = RTOS_WORK_RAM_BASE + UINT64_C(0x00172000);
            uint64_t desc = *(const uint64_t *)(uintptr_t)(g_current_gui_page + 80u);
            if (desc) {
                uint64_t hdr = *(const uint64_t *)(uintptr_t)(desc + 8u);
                uint32_t res = hdr ? *(const uint32_t *)(uintptr_t)(hdr + 0x44u) : 0u;
                *(uint32_t *)(uintptr_t)(modal_title + 8u) = res;
            }
            ret = modal_title;
        } else {
            ret = RTOS_WORK_RAM_BASE + UINT64_C(0x00173000);
        }
        break;
    }
    case TRAP_TEXT_MEASURE: {
        uint16_t *out_p = (uint16_t *)(uintptr_t)tf->x[1];
        if (g_fail_next_measure) {
            g_fail_next_measure = 0;
            ret = 0u;
            break;
        }
        uint32_t w_px = 180u, h_px = 28u;
        if (g_about_work_va) {
            uint32_t units = *(const uint32_t *)(uintptr_t)(g_about_work_va + 4096u);
            if (units > 2048u) units = 2048u;
            const uint16_t *u16 = (const uint16_t *)(uintptr_t)g_about_work_va;
            uint32_t lines = 1u, cur_col = 0u, max_col = 1u;
            for (uint32_t i = 0u; i < units; ++i) {
                if (u16[i] == 0x000au) {
                    if (cur_col > max_col) max_col = cur_col;
                    cur_col = 0u;
                    ++lines;
                } else {
                    ++cur_col;
                }
            }
            if (cur_col > max_col) max_col = cur_col;
            w_px = max_col * 9u;
            if (w_px > 32000u) w_px = 32000u;
            h_px = lines * 26u;
            if (h_px > 32000u) h_px = 32000u;
        }
        if (out_p) {
            out_p[0] = (uint16_t)w_px;
            out_p[1] = (uint16_t)h_px;
        }
        ret = 1u;
        break;
    }
    case TRAP_BOUNDS_GET: {
        int16_t *out_p = (int16_t *)(uintptr_t)tf->x[1];
        if (out_p) {
            out_p[0] = 0;
            out_p[1] = 0;
            out_p[2] = 260;
            out_p[3] = 110;
        }
        ret = 0u;
        break;
    }
    case TRAP_TARGET_DIMS:
        ret = (UINT64_C(480) << 16u) | UINT64_C(720);
        break;
    case TRAP_PTP_BUF:
        ret = RTOS_PTP_PAY_VA;
        break;
    case TRAP_PTP_LEN:
        ret = RTOS_PTP_HW_CAP;
        break;
    case TRAP_PTP_HDR:
        ret = RTOS_PTP_HDR_VA;
        break;
    case TRAP_PTP_RESP:
        g_ptp_last_code = (uint32_t)tf->x[1];
        ret = 0u;
        break;
    case TRAP_PTP_SEND: {
        const uint8_t *ptr = (const uint8_t *)(uintptr_t)tf->x[1];
        uint32_t n = (uint32_t)tf->x[2];
        if (n > RTOS_PTP_TX_CAP) n = RTOS_PTP_TX_CAP;
        if (ptr && n) memcpy((void *)(uintptr_t)RTOS_PTP_TX_VA, ptr, n);
        g_ptp_tx_len = n;
        g_ptp_has_tx = 1u;
        ret = 1u;
        break;
    }
    default:
        rtos_fail("unknown_trap_id", trap_id);
    }

    tf->x[0] = ret;
    tf->elr = tf->x[30];

out_relocate:
    if (tf->sp != orig_frame_end) {
        El1FullFrame copy = *tf;
        El1FullFrame *dst = (El1FullFrame *)(uintptr_t)(tf->sp - sizeof(El1FullFrame));
        *dst = copy;
        return dst;
    }
    return tf;
}
