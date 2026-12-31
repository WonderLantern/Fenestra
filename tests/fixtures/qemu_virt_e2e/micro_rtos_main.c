#include "micro_rtos.h"
#include "fenestra_boot_control.h"
#include "fenestra_memory.h"
#include "fenestra_ptp.h"
#include "port_state.h"

uint8_t g_core_stacks[4][65536] __attribute__((aligned(64)));

/* --- UART, CRC-32 & Semihosting Exit --- */
static _Atomic uint32_t g_uart_lock = 0u;

void uart_puts(const char *s) {
    rtos_spin_lock(&g_uart_lock);
    volatile uint32_t *dr = (volatile uint32_t *)(uintptr_t)RTOS_UART_DR;
    while (*s)
        *dr = (uint32_t)(uint8_t)*s++;
    rtos_spin_unlock(&g_uart_lock);
}

void uart_hex(uint64_t v) {
    static const char d[] = "0123456789abcdef";
    char buf[19];
    buf[0] = '0';
    buf[1] = 'x';
    for (int i = 0; i < 16; ++i)
        buf[2 + i] = d[(v >> (60 - i * 4)) & 15u];
    buf[18] = '\0';
    uart_puts(buf);
}

void uart_dec(uint64_t v) {
    char tmp[24];
    int n = 0;
    if (v == 0u) {
        uart_puts("0");
        return;
    }
    while (v > 0u && n < 22) {
        tmp[n++] = (char)('0' + (v % 10u));
        v /= 10u;
    }
    char out[24];
    for (int i = 0; i < n; ++i)
        out[i] = tmp[n - 1 - i];
    out[n] = '\0';
    uart_puts(out);
}

void semi_exit(uint64_t code) {
    uint64_t args[2] = { 0x20026ULL, code };
    register uint64_t x0 __asm__("x0") = 0x20ULL;
    register uint64_t x1 __asm__("x1") = (uint64_t)(uintptr_t)args;
    __asm__ volatile("hlt #0xf000" :: "r"(x0), "r"(x1) : "memory");
    for (;;)
        __asm__ volatile("wfi");
}

void rtos_fail(const char *msg, uint64_t detail) {
    uart_puts("QEMU_FULL_E2E_FAIL: ");
    uart_puts(msg);
    uart_puts(" detail=");
    uart_hex(detail);
    uart_puts("\n");
    semi_exit(1u);
}

static uint32_t crc32_calc(uint32_t init, const void *data, size_t len) {
    uint32_t crc = ~init;
    const uint8_t *p = (const uint8_t *)data;
    for (size_t i = 0u; i < len; ++i) {
        crc ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            crc = (crc >> 1u) ^ (0xedb88320u & (uint32_t)-(int32_t)(crc & 1u));
    }
    return ~crc;
}

static inline uint64_t now_ms(void) {
    uint64_t cnt, frq;
    __asm__ volatile("mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=r"(cnt), "=r"(frq));
    if (!frq) frq = 62500000ULL;
    return (cnt / frq) * 1000ULL + ((cnt % frq) * 1000ULL) / frq;
}

static void sleep_ms(uint32_t ms) {
    uint64_t t0 = now_ms();
    while (now_ms() - t0 < ms)
        __asm__ volatile("yield" ::: "memory");
}

/* --- Multi-Core Synchronization State --- */
enum {
    SMP_PHASE_INIT = 0,
    SMP_PHASE_PARK_REBOOT,
    SMP_PHASE_WARM_PREBOOT2,
    SMP_PHASE_RUN_BOOT2,
    SMP_PHASE_RUN_RESIDENT_SMP,
    SMP_PHASE_VERIFY_POST_SHUTDOWN
};

static _Atomic uint32_t g_sec_booted[4];
static _Atomic uint32_t g_sec_pa_deref_ok[4];
static _Atomic uint32_t g_smp_phase = SMP_PHASE_INIT;
static _Atomic uint32_t g_sec_ack_park[4];
static _Atomic uint32_t g_core2_warmed = 0u;
static _Atomic uint64_t g_core2_pre_nor_word = 0u;
static _Atomic uint64_t g_core2_pre_ddr_word = 0u;
static _Atomic uint64_t g_core2_live_nor_word = 0u;
static _Atomic uint64_t g_core2_live_ddr_word = 0u;
static _Atomic uint64_t g_core2_live_res_word = 0u;
static _Atomic uint64_t g_core2_post_nor_word = 0u;
static _Atomic uint64_t g_core2_post_ddr_word = 0u;
static _Atomic uint32_t g_core2_smp_done = 0u;
static _Atomic uint32_t g_core3_smp_done = 0u;

typedef struct {
    _Atomic uint32_t magic;
    _Atomic uint32_t ready;
    _Atomic uint32_t stop_workers;
    _Atomic uint32_t ui_v2_ok;
    _Atomic uint64_t core2_fn;
    _Atomic uint64_t core3_fn;
    _Atomic uint64_t published_frames;
    _Atomic uint64_t latest_acquired;
    _Atomic uint64_t ordered_acquired;
    _Atomic uint64_t churn_cycles;
    _Atomic uint32_t stale_reject_ok;
    _Atomic uint32_t checksum_errors;
    _Atomic uint32_t core2_done;
    _Atomic uint32_t core3_done;
    _Atomic uint32_t shutdown_busy_seen;
    _Atomic uint32_t quiesced_ok;
} FxSmpResidentMailboxView;

void secondary_main(uint64_t core_id) {
    const FxQemuTargetConfig *cfg = (const FxQemuTargetConfig *)(uintptr_t)RTOS_BLOB_ADDR;
    uint32_t cid = (uint32_t)core_id;
    rtos_enable_core_mmu(cid);
    rtos_gic_init_cpu_and_timer(cid);

    /* Planted PA == VA negative control on secondary cores (Core 2 tests 0x58001000 g_l1_b PA!) */
    uint64_t my_ttbr_pa = (cid == 2u) ? RTOS_PT_PA_L1_B : RTOS_PT_PA_L1_A;
    int ok = rtos_run_planted_pa_deref_control(cid, my_ttbr_pa);
    atomic_store_explicit(&g_sec_pa_deref_ok[cid], (uint32_t)ok, memory_order_release);

    /* Unmask hardware IRQs at EL1h! */
    __asm__ volatile("msr daifclr, #2; isb" ::: "memory");
    atomic_store_explicit(&g_sec_booted[cid], 1u, memory_order_release);

    if (cid == 1u) {
        for (;;) {
            if (atomic_load_explicit(&g_smp_phase, memory_order_acquire) == SMP_PHASE_PARK_REBOOT) {
                atomic_store_explicit(&g_sec_ack_park[1], 1u, memory_order_release);
                while (atomic_load_explicit(&g_smp_phase, memory_order_acquire) == SMP_PHASE_PARK_REBOOT)
                    __asm__ volatile("yield" ::: "memory");
                atomic_store_explicit(&g_sec_ack_park[1], 0u, memory_order_release);
            }
            if (atomic_load_explicit(&g_core1_sched_active, memory_order_acquire))
                __asm__ volatile("brk #0x0ff0" ::: "memory");
            __asm__ volatile("yield" ::: "memory");
        }
    }

    if (cid == 2u) {
        /* Core 2 runs exclusively on distinct private TTBR0_EL1 root g_l1_b (PA 0x58001000)!
         * NEVER executes local TLBI or IC flush during Boot 2: relies 100% on Core 0/1 broadcasts! */
        for (;;) {
            uint32_t ph = atomic_load_explicit(&g_smp_phase, memory_order_acquire);
            if (ph == SMP_PHASE_PARK_REBOOT) {
                atomic_store_explicit(&g_sec_ack_park[2], 1u, memory_order_release);
                while (atomic_load_explicit(&g_smp_phase, memory_order_acquire) == SMP_PHASE_PARK_REBOOT)
                    __asm__ volatile("yield" ::: "memory");
                atomic_store_explicit(&g_sec_ack_park[2], 0u, memory_order_release);
            } else if (ph == SMP_PHASE_WARM_PREBOOT2 && !atomic_load_explicit(&g_core2_warmed, memory_order_relaxed)) {
                uint64_t pre_nor = *(const volatile uint64_t *)(uintptr_t)cfg->nor_code_va;
                uint64_t pre_ddr = cfg->nor_ddr_code_va
                    ? *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va : 0u;
                /* Warm I-cache on unpatched menu_page_site (preimage ret or stock prologue) */
                volatile uint32_t pre_insn = *(const volatile uint32_t *)(uintptr_t)cfg->menu_page_site;
                (void)pre_insn;
                atomic_store_explicit(&g_core2_pre_nor_word, pre_nor, memory_order_relaxed);
                atomic_store_explicit(&g_core2_pre_ddr_word, pre_ddr, memory_order_relaxed);
                atomic_store_explicit(&g_core2_warmed, 1u, memory_order_release);
            } else if (ph == SMP_PHASE_RUN_RESIDENT_SMP && !atomic_load_explicit(&g_core2_smp_done, memory_order_relaxed)) {
                /* 1) Read live .nor SOLID XIP shadow page & SOLID DDR in-place page through private g_l1_b! */
                uint64_t live_nor = *(const volatile uint64_t *)(uintptr_t)cfg->nor_code_va;
                uint64_t live_ddr = cfg->nor_ddr_code_va
                    ? *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va : 0u;
                atomic_store_explicit(&g_core2_live_nor_word, live_nor, memory_order_relaxed);
                atomic_store_explicit(&g_core2_live_ddr_word, live_ddr, memory_order_relaxed);
                /* 2) Call live patched XIP veneer nor_ptr_site(1) through private g_l1_b! */
                uint64_t (*nor_fn)(uint64_t) = (uint64_t (*)(uint64_t))(uintptr_t)cfg->nor_ptr_site;
                uint64_t rptr = nor_fn(1u);
                uint64_t rword = rptr ? *(const volatile uint64_t *)(uintptr_t)rptr : 0u;
                atomic_store_explicit(&g_core2_live_res_word, rword, memory_order_relaxed);
                /* 3) Execute relocated ABI-2 Resident FxFrameBroker LATEST consumer in DDR via g_l1_b! */
                FxSmpResidentMailboxView *mb = (FxSmpResidentMailboxView *)(uintptr_t)RTOS_SMP_MAILBOX_VA;
                uint64_t fn2 = atomic_load_explicit(&mb->core2_fn, memory_order_acquire);
                if (fn2)
                    ((void (*)(void))(uintptr_t)fn2)();
                atomic_store_explicit(&g_core2_smp_done, 1u, memory_order_release);
            } else if (ph == SMP_PHASE_VERIFY_POST_SHUTDOWN && atomic_load_explicit(&g_core2_post_nor_word, memory_order_relaxed) == 0u) {
                uint64_t post_nor = *(const volatile uint64_t *)(uintptr_t)cfg->nor_code_va;
                uint64_t post_ddr = cfg->nor_ddr_code_va
                    ? *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va : 0u;
                atomic_store_explicit(&g_core2_post_ddr_word, post_ddr, memory_order_relaxed);
                atomic_store_explicit(&g_core2_post_nor_word, post_nor, memory_order_release);
            }
            __asm__ volatile("yield" ::: "memory");
        }
    }

    /* Core 3: FxFrameBroker SMP producer + ORDERED consumer + dynamic churn under timer IRQs */
    for (;;) {
        uint32_t ph = atomic_load_explicit(&g_smp_phase, memory_order_acquire);
        if (ph == SMP_PHASE_PARK_REBOOT) {
            atomic_store_explicit(&g_sec_ack_park[3], 1u, memory_order_release);
            while (atomic_load_explicit(&g_smp_phase, memory_order_acquire) == SMP_PHASE_PARK_REBOOT)
                __asm__ volatile("yield" ::: "memory");
            atomic_store_explicit(&g_sec_ack_park[3], 0u, memory_order_release);
        } else if (ph == SMP_PHASE_RUN_RESIDENT_SMP && !atomic_load_explicit(&g_core3_smp_done, memory_order_relaxed)) {
            FxSmpResidentMailboxView *mb = (FxSmpResidentMailboxView *)(uintptr_t)RTOS_SMP_MAILBOX_VA;
            uint64_t fn3 = atomic_load_explicit(&mb->core3_fn, memory_order_acquire);
            if (fn3)
                ((void (*)(void))(uintptr_t)fn3)();
            atomic_store_explicit(&g_core3_smp_done, 1u, memory_order_release);
        }
        __asm__ volatile("yield" ::: "memory");
    }
}

/* --- Stock GUI / PTP / NOR RAM Initialization & Cold Power-Cycle --- */
static void init_stock_ddr_structures(const FxQemuTargetConfig *cfg) {
    /* Reset dual page tables FIRST so any RO+Exec DDR heap pages from a previous boot become RW+NX! */
    rtos_populate_mmu_context_ram(cfg);

    /* Zero working DDR slices used across boots */
    memset((void *)(uintptr_t)RTOS_NVM_SCRATCH, 0, 0x400000u);
    memset((void *)(uintptr_t)RTOS_PAGE_ARRAY_BASE, 0, 0x100000u);
    memset((void *)(uintptr_t)RTOS_WORK_RAM_BASE, 0, 0x300000u);
    memset((void *)(uintptr_t)RTOS_HEAP_BASE, 0, 0x600000u); /* first 6 MiB of heap fast-zero */

    /* Stock NOR resource 1 RAM cache */
    memcpy((void *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00150000)), "STOCK_NOR_RES01!", 16u);

    /* Populate SETUP_DESCRIPTOR -> SETUP_HEADER / SETUP_ROWS / SETUP_EVENTS */
    uint64_t sdesc = cfg->setup_descriptor;
    *(uint64_t *)(uintptr_t)(sdesc + 0u)  = 0u;
    *(uint64_t *)(uintptr_t)(sdesc + 8u)  = cfg->setup_header;
    *(uint64_t *)(uintptr_t)(sdesc + 16u) = cfg->setup_rows;
    *(uint64_t *)(uintptr_t)(sdesc + 24u) = cfg->setup_events;
    *(uint16_t *)(uintptr_t)(sdesc + 32u) = (uint16_t)cfg->setup_stock_row_count;

    *(uint64_t *)(uintptr_t)(cfg->page_roots + 16u) = 0u;
    uint64_t setup_page_va = RTOS_PAGE_ARRAY_BASE + (uint64_t)cfg->setup_page_id * 96ULL;
    *(uint32_t *)(uintptr_t)(setup_page_va + 0u)  = (cfg->setup_page_id << 16u) | 2u;
    *(uint64_t *)(uintptr_t)(setup_page_va + 80u) = sdesc;

    /* Dialog descriptor & About Reader modal title widget */
    uint64_t dhdr = RTOS_WORK_RAM_BASE + UINT64_C(0x00170000);
    *(uint32_t *)(uintptr_t)(dhdr + 4u)  = 30u;
    *(uint32_t *)(uintptr_t)(dhdr + 72u) = 31u;
    *(uint32_t *)(uintptr_t)(cfg->dialog_desc_va + 0u)  = UINT32_C(0x80000008);
    *(uint64_t *)(uintptr_t)(cfg->dialog_desc_va + 8u)  = dhdr;
    *(uint64_t *)(uintptr_t)(cfg->dialog_desc_va + 16u) = cfg->dialog_rows_va;
    *(uint64_t *)(uintptr_t)(cfg->dialog_desc_va + 24u) = cfg->menu_nav_table;
    *(uint16_t *)(uintptr_t)(cfg->dialog_desc_va + 32u) = 2u;

    uint64_t mtitle = RTOS_WORK_RAM_BASE + UINT64_C(0x00172000);
    *(uint32_t *)(uintptr_t)(mtitle + 0u)    = cfg->gui_title_child_id;
    *(uint32_t *)(uintptr_t)(mtitle + 12u)   = 2u;
    *(uint64_t *)(uintptr_t)(mtitle + 0x58u) = cfg->modal_destructor_va;
    int16_t *mrect = (int16_t *)(uintptr_t)(mtitle + 0xd0u);
    mrect[0] = 0; mrect[1] = 0; mrect[2] = 260; mrect[3] = 110;

    /* Font map & 30-language attribute tables */
    uint64_t font_tbl = RTOS_WORK_RAM_BASE + UINT64_C(0x00090000);
    uint64_t attr_root = RTOS_WORK_RAM_BASE + UINT64_C(0x00098000);
    *(uint64_t *)(uintptr_t)cfg->font_map_root = font_tbl;
    *(uint64_t *)(uintptr_t)cfg->text_attr_root = attr_root;
    if (cfg->locale_index_addr)
        *(uint32_t *)(uintptr_t)cfg->locale_index_addr = 0u;
    *(uint32_t *)(uintptr_t)cfg->text_count_addr = cfg->stock_text_count;
    for (uint32_t lang = 0u; lang < cfg->stock_language_count; ++lang)
        *(uint64_t *)(uintptr_t)(attr_root + (uint64_t)lang * 8ULL) =
            RTOS_WORK_RAM_BASE + UINT64_C(0x000a0000) + (uint64_t)lang * UINT64_C(0x1800);

    /* Stock PTP state & operations buffer */
    uint32_t *ptp_ops = (uint32_t *)(uintptr_t)cfg->ptp_ops_buf_va;
    ptp_ops[0] = 2u;
    ((uint16_t *)(void *)(ptp_ops + 1))[0] = 0x1001u;
    ((uint16_t *)(void *)(ptp_ops + 1))[1] = 0x1002u;
    *(uint32_t *)(uintptr_t)cfg->ptp_state_va = 1u;

    /* Stock NOR CPU mutex & event IDs */
    *(uint32_t *)(uintptr_t)cfg->nor_cpu_mutex_va = 1u;
    *(uint32_t *)(uintptr_t)cfg->nor_cpu_event_va = 1u;
    *(uint64_t *)(uintptr_t)cfg->nor_cpu_callback_va = 0u;
    *(uint32_t *)(uintptr_t)cfg->nor_guard_mutex_va = 1u;
    if (cfg->gui_mutex)
        *(uint32_t *)(uintptr_t)cfg->gui_mutex = 2u;
}

static void cold_power_cycle(const FxQemuTargetConfig *cfg, int reset_card_fs) {
    atomic_store_explicit(&g_core1_sched_active, 0u, memory_order_release);
    atomic_store_explicit(&g_smp_phase, SMP_PHASE_PARK_REBOOT, memory_order_release);
    for (uint32_t c = 1u; c <= 3u; ++c) {
        while (!atomic_load_explicit(&g_sec_ack_park[c], memory_order_acquire))
            __asm__ volatile("yield" ::: "memory");
    }
    rtos_reset_runtime_services(cfg, reset_card_fs);
    init_stock_ddr_structures(cfg);
    __asm__ volatile("dsb sy" ::: "memory");
    atomic_store_explicit(&g_smp_phase, SMP_PHASE_INIT, memory_order_release);
    for (uint32_t c = 1u; c <= 3u; ++c) {
        while (atomic_load_explicit(&g_sec_ack_park[c], memory_order_acquire))
            __asm__ volatile("yield" ::: "memory");
    }
}

/* --- Target Binary Invocation Helpers --- */
static uint64_t dispatch_system_event(const FxQemuTargetConfig *cfg, uint32_t event_id) {
    uint64_t msg_va = RTOS_WORK_RAM_BASE + UINT64_C(0x00180000);
    memset((void *)(uintptr_t)msg_va, 0, 64u);
    *(uint32_t *)(uintptr_t)(msg_va + 32u) = event_id;
    uint64_t (*fn)(uint64_t, uint64_t) = (uint64_t (*)(uint64_t, uint64_t))(uintptr_t)cfg->boot_site;
    return fn(msg_va, 0u);
}

static uint64_t find_menu_row_cb(uint64_t page_va, uint32_t row_id) {
    uint64_t desc_va = *(const uint64_t *)(uintptr_t)(page_va + 80u);
    uint64_t rows_va = *(const uint64_t *)(uintptr_t)(desc_va + 16u);
    uint64_t evts_va = *(const uint64_t *)(uintptr_t)(desc_va + 24u);
    uint16_t cnt     = *(const uint16_t *)(uintptr_t)(desc_va + 32u);
    for (uint32_t r = 0u; r < cnt; ++r) {
        uint32_t rid = *(const uint32_t *)(uintptr_t)(rows_va + (uint64_t)r * 44ULL + 24u);
        if (rid == row_id) {
            uint64_t handlers = *(const uint64_t *)(uintptr_t)(evts_va + (uint64_t)r * 8ULL);
            for (uint32_t h = 0u; h < 24u; ++h) {
                uint32_t ev = *(const uint32_t *)(uintptr_t)(handlers + (uint64_t)h * 32ULL + 0u);
                uint64_t cb = *(const uint64_t *)(uintptr_t)(handlers + (uint64_t)h * 32ULL + 8u);
                if (ev == 0x3fdu || ev == 0x3feu || ev == 0x3cau || ev == 0x3f2u)
                    break;
                if (cb >= RTOS_DDR_BASE)
                    return cb;
            }
        }
    }
    rtos_fail("menu_row_cb_not_found", row_id);
}

static uint64_t find_menu_row_next(uint64_t page_va, uint32_t row_id) {
    uint64_t desc_va = *(const uint64_t *)(uintptr_t)(page_va + 80u);
    uint64_t rows_va = *(const uint64_t *)(uintptr_t)(desc_va + 16u);
    uint64_t evts_va = *(const uint64_t *)(uintptr_t)(desc_va + 24u);
    uint16_t cnt     = *(const uint16_t *)(uintptr_t)(desc_va + 32u);
    for (uint32_t r = 0u; r < cnt; ++r) {
        uint32_t rid = *(const uint32_t *)(uintptr_t)(rows_va + (uint64_t)r * 44ULL + 24u);
        if (rid == row_id) {
            uint64_t handlers = *(const uint64_t *)(uintptr_t)(evts_va + (uint64_t)r * 8ULL);
            for (uint32_t h = 0u; h < 24u; ++h) {
                uint32_t ev  = *(const uint32_t *)(uintptr_t)(handlers + (uint64_t)h * 32ULL + 0u);
                uint64_t cb  = *(const uint64_t *)(uintptr_t)(handlers + (uint64_t)h * 32ULL + 8u);
                uint64_t nxt = *(const uint64_t *)(uintptr_t)(handlers + (uint64_t)h * 32ULL + 24u);
                if (ev == 0x3fdu || ev == 0x3feu || ev == 0x3cau || ev == 0x3f2u)
                    break;
                if (cb >= RTOS_DDR_BASE)
                    return nxt;
            }
        }
    }
    rtos_fail("menu_row_next_not_found", row_id);
}

static void verify_zero_routes_mutated(const FxQemuTargetConfig *cfg) {
    const uint8_t *blob = (const uint8_t *)(uintptr_t)RTOS_BLOB_ADDR;
    const FxRouteExpect *routes = (const FxRouteExpect *)(blob + cfg->routes_offset);
    for (uint32_t i = 0u; i < cfg->route_count; ++i) {
        if (routes[i].site == cfg->boot_site) continue;
        uint32_t got = *(const volatile uint32_t *)(uintptr_t)routes[i].site;
        if (got != routes[i].before)
            rtos_fail("unexpected_route_mutation", routes[i].site);
    }
}

static void pack_fnvm_record(const FxQemuTargetConfig *cfg, uint32_t bid, uint64_t gen,
                             const uint8_t *payload, uint32_t plen, int corrupt_crc, uint8_t *out) {
    memset(out, 0, 72u);
    memcpy(out + 0u, "FNVM", 4u);
    *(uint32_t *)(void *)(out + 4u)  = 1u;
    *(uint32_t *)(void *)(out + 8u)  = 72u;
    *(uint32_t *)(void *)(out + 12u) = 0u;
    memcpy(out + 16u, cfg->app_sha256, 32u);
    *(uint64_t *)(void *)(out + 48u) = gen;
    *(uint32_t *)(void *)(out + 56u) = bid;
    *(uint32_t *)(void *)(out + 60u) = plen;
    uint32_t c = crc32_calc(0u, out, 64u);
    c = crc32_calc(c, payload, plen);
    if (corrupt_crc) c ^= UINT32_C(0xdeadbeef);
    *(uint32_t *)(void *)(out + 64u) = c;
    *(uint32_t *)(void *)(out + 68u) = 0u;
    memcpy(out + 72u, payload, plen);
}

static void make_nvm_slot_path(const char *tag6, uint32_t bid, uint32_t slot, char out[96]) {
    static const char hex[] = "0123456789ABCDEF";
    const char *pfx = "A:\\FENESTRA\\NVM\\";
    size_t o = 0u;
    while (pfx[o]) { out[o] = pfx[o]; ++o; }
    for (size_t i = 0u; tag6[i]; ++i) out[o++] = tag6[i];
    out[o++] = '\\';
    out[o++] = 'B';
    out[o++] = '_';
    if (bid > 0xffu)
        out[o++] = hex[(bid >> 8u) & 0xfu];
    out[o++] = hex[(bid >> 4u) & 0xfu];
    out[o++] = hex[bid & 0xfu];
    out[o++] = '.';
    out[o++] = (char)('0' + slot);
    out[o] = '\0';
}

static void make_tag_file_path(const char *prefix, const char *tag6, const char *suffix, char out[96]) {
    size_t o = 0u;
    for (size_t i = 0u; prefix[i]; ++i) out[o++] = prefix[i];
    for (size_t i = 0u; tag6[i]; ++i) out[o++] = tag6[i];
    for (size_t i = 0u; suffix[i]; ++i) out[o++] = suffix[i];
    out[o] = '\0';
}

/* --- Main 4-Core SMP Full-Binary E2E Campaign --- */
void kernel_main(void) {
    const FxQemuTargetConfig *cfg = (const FxQemuTargetConfig *)(uintptr_t)RTOS_BLOB_ADDR;
    if (cfg->magic != FX_BLOB_MAGIC)
        rtos_fail("bad_blob_magic", cfg->magic);

    /* 1. Seed identity XIP RAM (PA 0x40000000+) & build dual page tables whose roots/pool are PA != VA */
    rtos_apply_xip_seeds_phys(cfg);
    rtos_build_dual_pagetables_phys(cfg);
    rtos_enable_core_mmu(0u);
    rtos_gic_init_distributor();
    rtos_gic_init_cpu_and_timer(0u);

    /* 2. Planted PA == VA negative controls on Core 0:
     *    - Reading TTBR0_EL1 PA (0x58000000) MUST trigger real hardware Data Abort (EC=0x25)!
     *    - Reading mmu->pool PA (0x58010000) MUST trigger real hardware Data Abort (EC=0x25)!
     *    - Reading non-identity RO+Exec PA (0x501fd000, mapped only at VA 0x691fd000) MUST fault (EC=0x25),
     *      while reading its mapped VA (0x691fd000) MUST succeed! */
    if (!rtos_run_planted_pa_deref_control(0u, RTOS_PT_PA_L1_A))
        rtos_fail("core0_pa_deref_ttbr0_did_not_fault", RTOS_PT_PA_L1_A);
    if (!rtos_run_planted_pa_deref_control(0u, RTOS_PT_PA_POOL))
        rtos_fail("core0_pa_deref_pool_did_not_fault", RTOS_PT_PA_POOL);
    if (!rtos_run_planted_pa_deref_control(0u, RTOS_NONID_RO_PA + UINT64_C(0x001fd000)))
        rtos_fail("core0_pa_deref_nonid_ro_did_not_fault", RTOS_NONID_RO_PA + UINT64_C(0x001fd000));
    if (memcmp((const void *)(uintptr_t)(RTOS_NONID_RO_VA + UINT64_C(0x001fd000)), "PA!=VAOK", 8u) != 0)
        rtos_fail("core0_nonid_ro_va_read_mismatch", RTOS_NONID_RO_VA + UINT64_C(0x001fd000));

    if (cfg->self_test_pa_deref_only) {
        uart_puts("QEMU_PA_NE_VA_NEGATIVE_CONTROL_OK\n");
        semi_exit(0u);
    }

    rtos_reset_runtime_services(cfg, 1);
    init_stock_ddr_structures(cfg);
    __asm__ volatile("dsb sy; msr daifclr, #2; isb" ::: "memory");

    /* 3. Wake Secondary SMP Cores 1, 2, 3 via PSCI CPU_ON (0xC4000003) */
    for (uint64_t cpu = 1u; cpu <= 3u; ++cpu) {
        int64_t rc = psci_cpu_on(UINT64_C(0xc4000003), cpu, (uint64_t)(uintptr_t)&secondary_entry, cpu);
        if (rc != 0)
            rtos_fail("psci_cpu_on_failed", (uint64_t)rc);
    }
    for (uint32_t cpu = 1u; cpu <= 3u; ++cpu) {
        uint64_t t0 = now_ms();
        while (!atomic_load_explicit(&g_sec_booted[cpu], memory_order_acquire)) {
            if (now_ms() - t0 > 3000ULL)
                rtos_fail("secondary_boot_timeout", cpu);
            __asm__ volatile("yield" ::: "memory");
        }
        if (!atomic_load_explicit(&g_sec_pa_deref_ok[cpu], memory_order_acquire))
            rtos_fail("secondary_pa_deref_did_not_fault", cpu);
    }

    /* 4. Phase 1 & 2: Adversarial corrupted P_*.BIN + Mid-Init OOM fail-closed checks in hardware! */
    char port_path[96];
    {
        const uint8_t *blob = (const uint8_t *)(uintptr_t)RTOS_BLOB_ADDR;
        const FxInitialFileDesc *ifiles = (const FxInitialFileDesc *)(blob + cfg->init_files_offset);
        /* Init file 1 is always A:\FENESTRA\PORTS\P_<TAG6>.BIN */
        memcpy(port_path, ifiles[1].path, sizeof(port_path));
        const uint8_t *orig_port = blob + ifiles[1].data_offset;
        uint32_t port_len = ifiles[1].byte_len;

        /* 4a. Corrupted P_*.BIN payload byte (bad CRC-32) -> must fail closed at STAGE_PORT_VALIDATE */
        uint8_t *bad_buf = (uint8_t *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00200000));
        memcpy(bad_buf, orig_port, port_len);
        bad_buf[160] ^= 0x5au;
        rtos_seed_card_file(port_path, bad_buf, port_len);
        atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
        (void)dispatch_system_event(cfg, cfg->evt_create_2nd);
        uint32_t stg = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u);
        uint32_t res = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 24u);
        uint32_t gate = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 4u);
        if (stg != FX_BOOT_STAGE_PORT_VALIDATE || res != FX_INTEGRITY || (gate & FX_BOOT_GATE_COMMITTED))
            rtos_fail("fuzz_bad_crc32_did_not_fail_closed", ((uint64_t)stg << 32u) | res);
        verify_zero_routes_mutated(cfg);

        /* 4b. Mid-init OOM on thin P_*.BIN (~21 KiB) DDR copy -> fails closed at STAGE_PORT_COPY */
        cold_power_cycle(cfg, 1);
        rtos_set_oom_trigger(FX_BOOT_STAGE_PORT_COPY, 16384u, 0u, 0u);
        atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
        (void)dispatch_system_event(cfg, cfg->evt_create_2nd);
        stg = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u);
        res = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 24u);
        gate = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 4u);
        if (stg != FX_BOOT_STAGE_PORT_COPY || res != FX_BUDGET || (gate & FX_BOOT_GATE_COMMITTED))
            rtos_fail("oom_port_copy_did_not_fail_closed", ((uint64_t)stg << 32u) | res);
        verify_zero_routes_mutated(cfg);

        /* 4c. Mid-init OOM on FxCoreRuntime (~248 KiB) -> fails closed at STAGE_PORT_INSTALL */
        cold_power_cycle(cfg, 1);
        rtos_set_oom_trigger(FX_BOOT_STAGE_PORT_COPY, 200000u, 340000u, 0u);
        atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
        (void)dispatch_system_event(cfg, cfg->evt_create_2nd);
        stg = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u);
        res = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 24u);
        gate = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 4u);
        if (stg != FX_BOOT_STAGE_PORT_INSTALL || res != FX_BUDGET || (gate & FX_BOOT_GATE_COMMITTED))
            rtos_fail("oom_core_runtime_did_not_fail_closed", ((uint64_t)stg << 32u) | res);
        verify_zero_routes_mutated(cfg);
    }

    /* 5. Phase 3A (Boot 1): Realistic two-tier cold boot (pre-power PENDING 0-wait -> PowerOnBoot
     *    -> slot-0 CARD_MOUNT READY) -> Setup Menu OOM rollback + retry -> Enable toggle -> Shutdown */
    cold_power_cycle(cfg, 1);
    atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
    atomic_store_explicit(&g_drive_status_override, UINT32_C(0x80001003), memory_order_release);
    (void)dispatch_system_event(cfg, cfg->evt_create_2nd);
    (void)dispatch_system_event(cfg, cfg->evt_app_ready);
    if (*(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 0u) != 0u ||
        rtos_spawned_task_count() != 0u)
        rtos_fail("boot1_pending_should_not_start",
                  *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 0u));
    (void)dispatch_system_event(cfg, cfg->evt_app_ready + 1u); /* PowerOnBoot */
    if (*(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 0u) != 0u ||
        (*(const volatile uint64_t *)(uintptr_t)(FX_CONTROL_VA + 48u) & 1ULL) == 0ULL)
        rtos_fail("boot1_power_on_ctrl48_missing",
                  *(const volatile uint64_t *)(uintptr_t)(FX_CONTROL_VA + 48u));
    atomic_store_explicit(&g_drive_status_override, 0u, memory_order_release);
    (void)dispatch_system_event(cfg, cfg->evt_app_ready + 5u); /* Slot-0 CARD_MOUNT */
    if (*(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u) != FX_BOOT_STAGE_COMPLETE ||
        *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 24u) != FX_OK)
        rtos_fail("boot1_did_not_complete", *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u));
    uint64_t boot1_state = *(const volatile uint64_t *)(uintptr_t)(FX_CONTROL_VA + 8u);
    uint64_t setup_page_va = RTOS_PAGE_ARRAY_BASE + (uint64_t)cfg->setup_page_id * 96ULL;

    /* Pause Core-1 loader() and wait until Core 1 is parked in Task 0 BEFORE publishing page_roots[2] */
    atomic_store_explicit(&g_core1_sched_active, 0u, memory_order_release);
    while (rtos_core1_current_task() != 0u)
        __asm__ volatile("yield" ::: "memory");
    *(uint64_t *)(uintptr_t)(cfg->page_roots + 16u) = RTOS_PAGE_ARRAY_BASE;
    rtos_set_oom_trigger(0u, 0u, 0u, 2048u);
    (void)dispatch_system_event(cfg, cfg->evt_app_ready);
    if (*(const uint64_t *)(uintptr_t)(setup_page_va + 80u) != cfg->setup_descriptor)
        rtos_fail("boot1_setup_oom_did_not_rollback", *(const uint64_t *)(uintptr_t)(setup_page_va + 80u));
    (void)dispatch_system_event(cfg, cfg->evt_app_ready);
    if (*(const uint64_t *)(uintptr_t)(setup_page_va + 80u) != boot1_state)
        rtos_fail("boot1_setup_retry_failed", *(const uint64_t *)(uintptr_t)(setup_page_va + 80u));
    atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);

    uint64_t (*menu_page_fn)(uint64_t, uint64_t) =
        (uint64_t (*)(uint64_t, uint64_t))(uintptr_t)cfg->menu_page_site;
    uint64_t p1_fen = menu_page_fn(2u, 0x7000u);
    uint64_t enable_cb1 = find_menu_row_cb(p1_fen, 0x7ff5u);
    ((void (*)(uint64_t))(uintptr_t)enable_cb1)(0u);
    sleep_ms(15u);

    char s_slot0[96], s_slot1[96], b_flg[96];
    make_tag_file_path("A:\\FENESTRA\\S_", cfg->tag6, ".0", s_slot0);
    make_tag_file_path("A:\\FENESTRA\\S_", cfg->tag6, ".1", s_slot1);
    make_tag_file_path("A:\\FENESTRA\\B_", cfg->tag6, ".FLG", b_flg);
    if (!rtos_card_file_exists(s_slot0) && !rtos_card_file_exists(s_slot1))
        rtos_fail("boot1_startup_journal_missing", 0u);
    (void)dispatch_system_event(cfg, cfg->evt_shutdown);
    sleep_ms(15u);

    /* 6. Phase 3B (Boot 2): Cold reboot preserving card S_<TAG6>.0 + pre-seeded Virtual NVM A/B slots! */
    cold_power_cycle(cfg, 0);

    /* Pre-seed Virtual NVM A/B slots (.0 valid gen 1, .1 corrupt CRC-32 gen 2) using DDR scratch */
    uint8_t *replay_expect = (uint8_t *)(uintptr_t)(RTOS_NVM_SCRATCH + UINT64_C(0x00400000));
    uint8_t *nvm_rec_buf   = (uint8_t *)(uintptr_t)(RTOS_NVM_SCRATCH + UINT64_C(0x00500000));
    uint8_t *ff_buf        = (uint8_t *)(uintptr_t)(RTOS_NVM_SCRATCH + UINT64_C(0x00700000));
    uint8_t *final_nvm     = (uint8_t *)(uintptr_t)(RTOS_NVM_SCRATCH + UINT64_C(0x00800000));
    uint32_t bsz = cfg->nvm_bid0_sz;
    if (!bsz || bsz > (UINT32_C(0x00100000) - 72u)) rtos_fail("nvm_bid0_sz_too_large", bsz);
    for (uint32_t i = 0u; i < bsz; ++i)
        replay_expect[i] = (uint8_t)"REPLAY_OK_GEN01!"[i & 15u];
    char nvm_s0_path[96], nvm_s1_path[96];
    make_nvm_slot_path(cfg->tag6, cfg->nvm_bid0, 0u, nvm_s0_path);
    make_nvm_slot_path(cfg->tag6, cfg->nvm_bid0, 1u, nvm_s1_path);
    pack_fnvm_record(cfg, cfg->nvm_bid0, 1u, replay_expect, bsz, 0, nvm_rec_buf);
    rtos_seed_card_file(nvm_s0_path, nvm_rec_buf, 72u + bsz);
    memset(ff_buf, 0xff, bsz);
    pack_fnvm_record(cfg, cfg->nvm_bid0, 2u, ff_buf, bsz, 1, nvm_rec_buf);
    rtos_seed_card_file(nvm_s1_path, nvm_rec_buf, 72u + bsz);

    /* Warm Core 2 (private TTBR0 g_l1_b!) TLB & I-cache BEFORE Boot 2 patches routes or .nor! */
    atomic_store_explicit(&g_core2_warmed, 0u, memory_order_relaxed);
    atomic_store_explicit(&g_core2_smp_done, 0u, memory_order_relaxed);
    atomic_store_explicit(&g_core3_smp_done, 0u, memory_order_relaxed);
    atomic_store_explicit(&g_core2_post_nor_word, 0u, memory_order_relaxed);
    atomic_store_explicit(&g_smp_phase, SMP_PHASE_WARM_PREBOOT2, memory_order_release);
    while (!atomic_load_explicit(&g_core2_warmed, memory_order_acquire))
        __asm__ volatile("yield" ::: "memory");
    uint64_t expect_stock_solid_word = 0u, expect_stock_ddr_word = 0u;
    memcpy(&expect_stock_solid_word, "STOCK_SOLID_XIP!", 8u);
    memcpy(&expect_stock_ddr_word,   "STOCK_SOLID_DDR!", 8u);
    if (atomic_load_explicit(&g_core2_pre_nor_word, memory_order_acquire) != expect_stock_solid_word)
        rtos_fail("core2_pre_nor_word_mismatch", atomic_load_explicit(&g_core2_pre_nor_word, memory_order_acquire));
    if (cfg->nor_ddr_code_va &&
        atomic_load_explicit(&g_core2_pre_ddr_word, memory_order_acquire) != expect_stock_ddr_word)
        rtos_fail("core2_pre_ddr_word_mismatch", atomic_load_explicit(&g_core2_pre_ddr_word, memory_order_acquire));

    /* Execute Boot 2 via unmodified 0x401fd000 Frozen Card Loader while Core 1 scheduler runs concurrently! */
    atomic_store_explicit(&g_smp_phase, SMP_PHASE_RUN_BOOT2, memory_order_release);
    atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
    (void)dispatch_system_event(cfg, cfg->evt_create_2nd);

    uint32_t boot_phase = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 0u);
    uint32_t boot_gate  = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 4u);
    uint64_t port_state = *(const volatile uint64_t *)(uintptr_t)(FX_CONTROL_VA + 8u);
    uint32_t boot_stage = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 20u);
    uint32_t boot_res   = *(const volatile uint32_t *)(uintptr_t)(FX_CONTROL_VA + 24u);
    if (boot_phase != 4u || boot_stage != FX_BOOT_STAGE_COMPLETE || boot_res != FX_OK ||
        !(boot_gate & FX_BOOT_GATE_COMMITTED))
        rtos_fail("boot2_incomplete", ((uint64_t)boot_stage << 32u) | boot_res);
    uint64_t core_rt_addr = rtos_first_core_runtime_addr();
    if (!port_state || !core_rt_addr || (core_rt_addr & 15ULL) != 0ULL)
        rtos_fail("boot2_alignment_bad", core_rt_addr);

    /* Wait for Core 1 port_loader to finish loading LOADORD.TXT modules (res_smp, nor_mod, el0_good, el0_bad, el0_dabort) */
    uint64_t gate0_target = *(const volatile uint64_t *)(uintptr_t)(FX_ARENA_VA + 16u);
    uint64_t reloc_port_base = gate0_target - cfg->port_gate0_off;
    uint64_t reloc_core_base =
        *(const volatile uint64_t *)(uintptr_t)(reloc_port_base + cfg->port_iat_off)
        - cfg->core_iat0_sym_off;
    uint32_t (*fn_mod_loaded)(const char *) =
        (uint32_t (*)(const char *))(uintptr_t)(reloc_core_base + cfg->port_mod_loaded_off);
    void (*fn_set_easter_egg)(const void *) =
        (void (*)(const void *))(uintptr_t)(reloc_core_base + cfg->core_set_easter_egg_off);

    const uint32_t *owner_meta = (const uint32_t *)(uintptr_t)(reloc_core_base + cfg->port_owner_meta_off);
    if (owner_meta[0] != UINT32_C(0x46584c4f))
        rtos_fail("owner_metadata_magic_bad", owner_meta[0]);
    uint32_t session_off = owner_meta[2];

    FxPortState *ps = (FxPortState *)(uintptr_t)port_state;
    uint64_t el0_good_irqs = 0u;
    uint32_t el0_good_entries = 0u, el0_good_exits = 0u;
    uint32_t saw_el0_svc_fault = 0u, saw_el0_dabort_fault = 0u;

    uint64_t wait_t0 = now_ms();
    while (now_ms() - wait_t0 < 4000ULL) {
        if (atomic_load_explicit(&ps->phase, memory_order_acquire) == 2u &&
            fn_mod_loaded("res_smp") == 1u &&
            fn_mod_loaded("nor_mod") == 1u &&
            fn_mod_loaded("el0_good") == 1u) {
            uint32_t mcnt = atomic_load_explicit(&ps->modules, memory_order_acquire);
            el0_good_irqs = 0u; el0_good_entries = 0u; el0_good_exits = 0u;
            saw_el0_svc_fault = 0u; saw_el0_dabort_fault = 0u;
            fx_port_slot_read_enter(ps);
            for (uint32_t si = 0u; si < mcnt; ++si) {
                uint32_t faults = 0u, ctx_er = 0u, u_ent = 0u, u_ext = 0u;
                uint64_t esr = 0u, far = 0u, hw_irq = 0u;
                int have_diag = 0;
                FxPortModuleWorker *w = fx_port_slot_worker(ps, si);
                if (w) {
                    uint64_t sptr = *(const uint64_t *)(uintptr_t)((uintptr_t)w + session_off);
                    if (sptr) {
                        const FxPortExecContext *ec = (const FxPortExecContext *)(uintptr_t)sptr;
                        faults = ec->diagnostics.faults;
                        esr    = ec->diagnostics.esr;
                        far    = ec->diagnostics.far;
                        ctx_er = ec->diagnostics.context_errors;
                        u_ent  = ec->user_entries;
                        u_ext  = ec->user_exits;
                        hw_irq = ec->continuation[35];
                        have_diag = 1;
                    }
                } else if (ps->finished &&
                           atomic_load_explicit(&ps->finished[si].ready, memory_order_acquire) != 0u) {
                    const FxPortFinishedSlot *f = &ps->finished[si];
                    faults = f->faults;
                    esr    = f->esr;
                    far    = f->far;
                    ctx_er = f->ctx_errors;
                    u_ent  = f->el0_entries;
                    u_ext  = f->el0_exits;
                    hw_irq = f->hw_irq;
                    have_diag = 1;
                }
                if (!have_diag) continue;
                if (ctx_er != 0u) {
                    fx_port_slot_read_leave(ps);
                    rtos_fail("el0_sysreg_context_drift", ctx_er);
                }
                if (faults == 0u && u_ent > el0_good_entries) {
                    el0_good_entries = u_ent;
                    el0_good_exits   = u_ext;
                    el0_good_irqs    = hw_irq;
                } else if (faults > 0u) {
                    uint32_t ec_code = (uint32_t)(esr >> 26u);
                    if (ec_code == 0x15u && (esr & 0xffffu) == 0xdeadu)
                        saw_el0_svc_fault = 1u;
                    else if (ec_code == 0x24u && far == FX_CONTROL_VA)
                        saw_el0_dabort_fault = 1u;
                }
            }
            fx_port_slot_read_leave(ps);
            if (el0_good_entries >= 2u && el0_good_exits >= 2u && el0_good_irqs > 0u &&
                saw_el0_svc_fault && saw_el0_dabort_fault)
                break;
        }
        sleep_ms(5u);
    }

    if (!rtos_card_file_exists(b_flg))
        rtos_fail("boot2_b_flg_missing", 0u);
    if (fn_mod_loaded("res_smp") != 1u || fn_mod_loaded("nor_mod") != 1u ||
        fn_mod_loaded("el0_good") != 1u || fn_mod_loaded("el0_bad") != 0u ||
        fn_mod_loaded("el0_dabort") != 0u)
        rtos_fail("boot2_module_states_unexpected",
                  (fn_mod_loaded("res_smp") << 16u) | (fn_mod_loaded("nor_mod") << 12u) |
                  (fn_mod_loaded("el0_good") << 8u) | (fn_mod_loaded("el0_bad") << 4u) |
                  fn_mod_loaded("el0_dabort"));

    /* Verify all 24-byte veneers at 0x401a0000 and B/BL at every stock ROM route site */
    const uint8_t *blob = (const uint8_t *)(uintptr_t)RTOS_BLOB_ADDR;
    const FxRouteExpect *routes = (const FxRouteExpect *)(blob + cfg->routes_offset);
    for (uint32_t i = 0u; i < cfg->route_count; ++i) {
        uint64_t v_va = FX_ARENA_VA + (uint64_t)i * 24ULL;
        if (*(const volatile uint32_t *)(uintptr_t)v_va != UINT32_C(0xa9bf47f0) ||
            *(const volatile uint32_t *)(uintptr_t)(v_va + 8u) != UINT32_C(0xd61f0200))
            rtos_fail("veneer_missing", v_va);
        uint32_t pw = *(const volatile uint32_t *)(uintptr_t)routes[i].site;
        uint32_t want_top = routes[i].link ? 0x25u : 0x05u;
        if ((pw >> 26u) != want_top)
            rtos_fail("route_branch_bad", routes[i].site);
    }

    if (el0_good_entries < 2u || el0_good_exits < 2u)
        rtos_fail("el0_good_did_not_run_turns", el0_good_entries);
    if (el0_good_irqs == 0u)
        rtos_fail("el0_good_zero_hw_timer_irq_preemptions", 0u);
    if (!saw_el0_svc_fault)
        rtos_fail("el0_bad_svc_fault_not_captured", 0u);
    if (!saw_el0_dabort_fault)
        rtos_fail("el0_dabort_ec24_not_captured", 0u);

    /* 7. Release Cores 2 (private g_l1_b!) & 3 to verify .nor SOLID shadow page + FxFrameBroker v2 SMP! */
    FxSmpResidentMailboxView *mb = (FxSmpResidentMailboxView *)(uintptr_t)RTOS_SMP_MAILBOX_VA;
    if (atomic_load_explicit(&mb->magic, memory_order_acquire) != UINT32_C(0x4658534d) ||
        !atomic_load_explicit(&mb->ready, memory_order_acquire) ||
        !atomic_load_explicit(&mb->ui_v2_ok, memory_order_acquire))
        rtos_fail("res_smp_mailbox_or_v2_ui_failed", atomic_load_explicit(&mb->ui_v2_ok, memory_order_acquire));

    atomic_store_explicit(&g_smp_phase, SMP_PHASE_RUN_RESIDENT_SMP, memory_order_release);
    uint64_t smp_t0 = now_ms();
    while (!atomic_load_explicit(&g_core2_smp_done, memory_order_acquire) ||
           !atomic_load_explicit(&g_core3_smp_done, memory_order_acquire)) {
        if (now_ms() - smp_t0 > 4000ULL)
            rtos_fail("resident_smp_timeout", 0u);
        sleep_ms(2u);
    }

    uint64_t expect_nor_shadow_word = 0u, expect_nor_ddr_word = 0u, expect_nor_res_word = 0u;
    memcpy(&expect_nor_shadow_word, "NOR_SHADOW_PAGE!", 8u);
    memcpy(&expect_nor_ddr_word,    "NOR_INPLACE_DDR!", 8u);
    memcpy(&expect_nor_res_word,    "FENESTRA_NOR_OK!", 8u);
    if (atomic_load_explicit(&g_core2_live_nor_word, memory_order_acquire) != expect_nor_shadow_word)
        rtos_fail("core2_private_root_nor_shadow_mismatch",
                  atomic_load_explicit(&g_core2_live_nor_word, memory_order_acquire));
    if (cfg->nor_ddr_code_va) {
        if (*(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va != expect_nor_ddr_word)
            rtos_fail("core0_nor_solid_ddr_inplace_mismatch",
                      *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va);
        if (atomic_load_explicit(&g_core2_live_ddr_word, memory_order_acquire) != expect_nor_ddr_word)
            rtos_fail("core2_private_root_nor_ddr_inplace_mismatch",
                      atomic_load_explicit(&g_core2_live_ddr_word, memory_order_acquire));
    }
    if (atomic_load_explicit(&g_core2_live_res_word, memory_order_acquire) != expect_nor_res_word)
        rtos_fail("core2_private_root_nor_res_mismatch",
                  atomic_load_explicit(&g_core2_live_res_word, memory_order_acquire));
    uint64_t fb_chk = atomic_load_explicit(&mb->checksum_errors, memory_order_acquire);
    uint64_t fb_stale = atomic_load_explicit(&mb->stale_reject_ok, memory_order_acquire);
    uint64_t fb_pub = atomic_load_explicit(&mb->published_frames, memory_order_acquire);
    uint64_t fb_lat = atomic_load_explicit(&mb->latest_acquired, memory_order_acquire);
    uint64_t fb_ord = atomic_load_explicit(&mb->ordered_acquired, memory_order_acquire);
    uint64_t fb_chu = atomic_load_explicit(&mb->churn_cycles, memory_order_acquire);
    if (fb_chk != 0u || !fb_stale || fb_pub < 32u || fb_lat < 8u || fb_ord < 16u || fb_chu < 8u)
        rtos_fail("frame_broker_smp_verification_failed",
                  (fb_chk << 48u) | ((fb_stale & 1u) << 44u) | ((fb_pub & 0xFFFu) << 32u) |
                  ((fb_lat & 0xFFFu) << 20u) | ((fb_ord & 0xFFFu) << 8u) | (fb_chu & 0xFFu));

    /* 8. Phase 4: Attach Setup Menu on Boot 2 + Verify Setup / Fenestra (0x7000) / WonderLantern (0x7001) */
    *(uint64_t *)(uintptr_t)(cfg->page_roots + 16u) = RTOS_PAGE_ARRAY_BASE;
    (void)dispatch_system_event(cfg, cfg->evt_app_ready);
    uint64_t att_t0 = now_ms();
    while (*(const volatile uint64_t *)(uintptr_t)(setup_page_va + 80u) != port_state &&
           (now_ms() - att_t0 < 1000ULL))
        sleep_ms(2u);
    if (*(const volatile uint64_t *)(uintptr_t)(setup_page_va + 80u) != port_state)
        rtos_fail("boot2_setup_attach_failed", *(const volatile uint64_t *)(uintptr_t)(setup_page_va + 80u));
    uint64_t p_setup  = menu_page_fn(2u, cfg->setup_page_id);
    uint64_t p_fen    = menu_page_fn(2u, 0x7000u);
    uint64_t p_wonder = menu_page_fn(2u, 0x7001u);
    if (!p_setup || !p_fen || !p_wonder)
        rtos_fail("boot2_menu_pages_null", 0u);

    /* 9. Virtual NVM corrupt-slot fallback replay + live write/read + 320ms debounced flush + erase! */
    if (memcmp((const void *)(uintptr_t)cfg->nvm_bid0_ram, replay_expect, bsz) != 0)
        rtos_fail("nvm_corrupt_fallback_replay_failed", 0u);

    uint32_t (*nvm_wr_fn)(uint32_t, uint64_t, uint32_t) =
        (uint32_t (*)(uint32_t, uint64_t, uint32_t))(uintptr_t)cfg->nvm_write_site;
    uint32_t (*nvm_rd_fn)(uint32_t, uint64_t, uint32_t) =
        (uint32_t (*)(uint32_t, uint64_t, uint32_t))(uintptr_t)cfg->nvm_read_site;
    uint32_t (*nvm_er_fn)(uint32_t) =
        (uint32_t (*)(uint32_t))(uintptr_t)cfg->nvm_erase_site;

    uint8_t *wbuf = (uint8_t *)(uintptr_t)RTOS_NVM_SCRATCH;
    uint8_t *rbuf = (uint8_t *)(uintptr_t)(RTOS_NVM_SCRATCH + UINT64_C(0x00200000));
    for (uint32_t i = 0u; i < bsz; ++i)
        wbuf[i] = (uint8_t)"LIVE_V3_NVM_UPD!"[i & 15u];
    memset(rbuf, 0, bsz);
    if (nvm_wr_fn(cfg->nvm_bid0, (uint64_t)(uintptr_t)wbuf, bsz) != 1u ||
        nvm_rd_fn(cfg->nvm_bid0, (uint64_t)(uintptr_t)rbuf, bsz) != 1u ||
        memcmp(rbuf, wbuf, bsz) != 0 ||
        rtos_internal_nor_nvm_writes() != 0u)
        rtos_fail("nvm_live_write_read_failed", rtos_internal_nor_nvm_writes());

    /* Real hardware CNTPCT_EL0 >300ms debounce while Core 1 port_loader flushes dirty block to .1! */
    sleep_ms(360u);
    const uint8_t *flushed_s1 = NULL;
    uint32_t flushed_s1_len = 0u;
    if (!rtos_read_card_file(nvm_s1_path, &flushed_s1, &flushed_s1_len) ||
        flushed_s1_len != 72u + bsz || memcmp(flushed_s1 + 72u, wbuf, bsz) != 0)
        rtos_fail("nvm_debounced_flush_failed", flushed_s1_len);

    if (nvm_er_fn(cfg->nvm_bid0) != 1u ||
        nvm_rd_fn(cfg->nvm_bid0, (uint64_t)(uintptr_t)rbuf, bsz) != 0u ||
        rtos_internal_nor_nvm_writes() != 0u)
        rtos_fail("nvm_erase_failed", 0u);

    for (uint32_t i = 0u; i < bsz; ++i) {
        final_nvm[i] = (uint8_t)"SHUTDOWN_NVM_OK!"[i & 15u];
        wbuf[i] = final_nvm[i];
    }
    (void)nvm_wr_fn(cfg->nvm_bid0, (uint64_t)(uintptr_t)wbuf, bsz);

    /* 10. Phase 5A: About 7-row (0x7002) + License Reader (0x7003) + Author easter-egg contract */
    uint64_t about_open_cb = find_menu_row_cb(p_fen, 0x7ffcu);
    if ((((uint32_t (*)(uint64_t))(uintptr_t)about_open_cb)(0u)) != 1u)
        rtos_fail("about_open_failed", 0u);
    uint64_t p_about  = menu_page_fn(2u, 0x7002u);
    uint64_t p_reader = menu_page_fn(2u, 0x7003u);
    if (!p_about || !p_reader)
        rtos_fail("about_or_reader_null", 0u);
    uint64_t about_desc = *(const uint64_t *)(uintptr_t)(p_about + 80u);
    if (*(const uint16_t *)(uintptr_t)(about_desc + 32u) != 7u)
        rtos_fail("about_row_count_not_7", *(const uint16_t *)(uintptr_t)(about_desc + 32u));

    /* Verify default-empty Author rows (0x7fe1 & 0x7fe3) stay on About and return 0! */
    const uint32_t author_rids[2] = { 0x7fe1u, 0x7fe3u };
    for (uint32_t ai = 0u; ai < 2u; ++ai) {
        if (find_menu_row_next(p_about, author_rids[ai]) != 0x7003u)
            rtos_fail("about_contrib_row_not_reader", author_rids[ai]);
        uint64_t acb = find_menu_row_cb(p_about, author_rids[ai]);
        if ((((uint32_t (*)(uint64_t))(uintptr_t)acb)(0u)) != 1u)
            rtos_fail("about_contrib_action_failed", author_rids[ai]);
    }

    *(uint64_t *)(uintptr_t)(p_reader + 24u) = RTOS_WORK_RAM_BASE + UINT64_C(0x00171000);
    uint64_t license_cb = find_menu_row_cb(p_about, 0x7fe4u);
    ((void (*)(uint64_t))(uintptr_t)license_cb)(0u);

    /* Locate FxAboutState.doc_buf ("PolyForm Noncommercial") -> work is 8392 B before doc_buf */
    const uint8_t *ascan = (const uint8_t *)(uintptr_t)p_about;
    uint64_t found_work_va = 0u;
    for (uint32_t off = 8392u; off < 0x38000u - 24u; ++off) {
        if (memcmp(ascan + off, "PolyForm Noncommercial", 22u) == 0) {
            found_work_va = p_about + off - 8392u;
            break;
        }
    }
    if (!found_work_va)
        rtos_fail("about_doc_buf_not_found", p_about);

    rtos_set_about_work_va(found_work_va, 1); /* inject 1 transient text_measure failure! */
    rtos_set_current_gui_page(p_reader);
    uint64_t rdr_cbs = *(const uint64_t *)(uintptr_t)(p_reader + 40u);
    uint64_t rdr_open  = *(const uint64_t *)(uintptr_t)(rdr_cbs + 0u);
    uint64_t rdr_close = *(const uint64_t *)(uintptr_t)(rdr_cbs + 8u);
    uint64_t prev_cb = find_menu_row_cb(p_reader, 0x7fe7u);
    uint64_t next_cb = find_menu_row_cb(p_reader, 0x7fe8u);

    ((void (*)(uint64_t))(uintptr_t)rdr_open)(p_reader);
    ((void (*)(uint64_t))(uintptr_t)next_cb)(0u);

    uint64_t rdr_desc = *(const uint64_t *)(uintptr_t)(p_reader + 80u);
    uint64_t rdr_hdr  = *(const uint64_t *)(uintptr_t)(rdr_desc + 8u);
    uint32_t rdr_tid  = *(const uint32_t *)(uintptr_t)(rdr_hdr + 0x44u);
    uint64_t *out_tp  = (uint64_t *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00184000));
    uint32_t *out_tl  = (uint32_t *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00184008));
    void (*menu_text_fn)(uint64_t, uint32_t, uint64_t *, uint32_t *) =
        (void (*)(uint64_t, uint32_t, uint64_t *, uint32_t *))(uintptr_t)cfg->menu_text_site;

    menu_text_fn(0u, rdr_tid, out_tp, out_tl);
    uint8_t p1_snap[128];
    uint32_t p1_len = *out_tl < 128u ? *out_tl : 128u;
    memcpy(p1_snap, (const void *)(uintptr_t)(*out_tp), p1_len);
    /* UTF-16LE "PolyForm" starts with 'P',0,'o',0,'l',0,'y',0 */
    int has_poly = 0;
    for (uint32_t i = 0u; i + 8u <= p1_len; i += 2u) {
        if (p1_snap[i] == 'P' && p1_snap[i + 2u] == 'o' && p1_snap[i + 4u] == 'l' && p1_snap[i + 6u] == 'y') {
            has_poly = 1;
            break;
        }
    }
    if (!has_poly)
        rtos_fail("about_p1_missing_polyform", p1_len);

    ((void (*)(uint64_t))(uintptr_t)next_cb)(0u);
    menu_text_fn(0u, rdr_tid, out_tp, out_tl);
    uint32_t p2_len = *out_tl < 128u ? *out_tl : 128u;
    if (p2_len == p1_len && memcmp((const void *)(uintptr_t)(*out_tp), p1_snap, p1_len) == 0)
        rtos_fail("about_p2_did_not_advance", p2_len);

    ((void (*)(uint64_t))(uintptr_t)prev_cb)(0u);
    menu_text_fn(0u, rdr_tid, out_tp, out_tl);
    if ((*out_tl < 128u ? *out_tl : 128u) != p1_len ||
        memcmp((const void *)(uintptr_t)(*out_tp), p1_snap, p1_len) != 0)
        rtos_fail("about_prev_did_not_restore_p1", *out_tl);

    ((void (*)(uint64_t))(uintptr_t)rdr_close)(p_reader);

    /* Positive FxAboutEasterEgg check: populate, enter, render UTF-16 body, close, reset to NULL! */
    struct {
        const char *title;
        const char *body;
        uint32_t body_bytes, reserved;
        void (*on_open)(void *);
        void (*on_close)(void *);
        void *ctx;
        const void *scene;
    } test_egg = { "Fenestra Easter Egg", "Hidden window unlocked.", 23u, 0u, NULL, NULL, NULL, NULL };
    fn_set_easter_egg(&test_egg);
    if (find_menu_row_next(p_about, 0x7fe1u) != 0x7003u)
        rtos_fail("about_easter_egg_next_not_reader", find_menu_row_next(p_about, 0x7fe1u));
    uint64_t egg_cb = find_menu_row_cb(p_about, 0x7fe1u);
    if ((((uint32_t (*)(uint64_t))(uintptr_t)egg_cb)(0u)) != 1u)
        rtos_fail("about_easter_egg_action_failed", 0u);
    ((void (*)(uint64_t))(uintptr_t)rdr_open)(p_reader);
    menu_text_fn(0u, rdr_tid, out_tp, out_tl);
    const uint8_t *egg_u16 = (const uint8_t *)(uintptr_t)(*out_tp);
    uint32_t egg_u16_len = *out_tl;
    int has_hidden = 0;
    for (uint32_t i = 0u; i + 12u <= egg_u16_len; i += 2u) {
        if (egg_u16[i] == 'H' && egg_u16[i + 2u] == 'i' && egg_u16[i + 4u] == 'd' &&
            egg_u16[i + 6u] == 'd' && egg_u16[i + 8u] == 'e' && egg_u16[i + 10u] == 'n') {
            has_hidden = 1;
            break;
        }
    }
    if (!has_hidden)
        rtos_fail("about_easter_egg_text_missing", egg_u16_len);
    ((void (*)(uint64_t))(uintptr_t)rdr_close)(p_reader);
    fn_set_easter_egg(NULL);
    if (find_menu_row_next(p_about, 0x7fe1u) != 0x7003u)
        rtos_fail("about_easter_egg_reset_not_reader", find_menu_row_next(p_about, 0x7fe1u));
    if ((((uint32_t (*)(uint64_t))(uintptr_t)egg_cb)(0u)) != 1u)
        rtos_fail("about_contrib_fallback_action_failed", 0u);
    menu_text_fn(0u, rdr_tid, out_tp, out_tl);
    const uint8_t *fb_u16 = (const uint8_t *)(uintptr_t)(*out_tp);
    uint32_t fb_u16_len = *out_tl;
    int has_r3 = 0;
    for (uint32_t i = 0u; i + 16u <= fb_u16_len; i += 2u) {
        if (fb_u16[i] == 'R' && fb_u16[i + 2u] == '3' && fb_u16[i + 4u] == 't' && fb_u16[i + 6u] == 'r') {
            has_r3 = 1;
            break;
        }
    }
    if (!has_r3)
        rtos_fail("about_contrib_fallback_missing_r3tr0ooo", fb_u16_len);
    rtos_set_current_gui_page(0u);

    /* 11. Phase 5B: Safe Format + Toggle-Off Passthrough */
    rtos_seed_card_file("A:\\DCIM\\100NIKON\\DSC_0001.NEF", "RAW_IMAGE_DATA", 14u);
    rtos_seed_card_file("A:\\USERDATA\\KEEP_ME.TXT", "USER_NOTES_SAFE", 15u);
    char *drv_str = (char *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00185000));
    memcpy(drv_str, "A:\\", 4u);
    uint32_t (*fmt_fn)(const char *)     = (uint32_t (*)(const char *))(uintptr_t)cfg->format_site;
    uint32_t (*fmt_mbr_fn)(const char *) = (uint32_t (*)(const char *))(uintptr_t)cfg->format_mbr_site;
    if (fmt_fn(drv_str) != 0u || fmt_mbr_fn(drv_str) != 0u ||
        rtos_card_file_exists("A:\\DCIM\\100NIKON\\DSC_0001.NEF") ||
        !rtos_card_file_exists("A:\\FENESTRA\\BOOT.BIN") ||
        !rtos_card_file_exists("A:\\USERDATA\\KEEP_ME.TXT") ||
        rtos_stock_format_calls() != 0u)
        rtos_fail("safe_format_failed", rtos_stock_format_calls());

    uint64_t sf_toggle_cb = find_menu_row_cb(p_fen, 0x7ff8u);
    ((void (*)(uint64_t))(uintptr_t)sf_toggle_cb)(0u);
    (void)fmt_fn(drv_str);
    if (rtos_stock_format_calls() != 1u)
        rtos_fail("safe_format_toggle_off_failed", rtos_stock_format_calls());
    ((void (*)(uint64_t))(uintptr_t)sf_toggle_cb)(0u);

    /* 12. Phase 5C: Scale-4 Full 9/9 PTP Parity + 262,144 B Negotiated Payload + Template-2 Observation */
    uint64_t usb_toggle_cb = find_menu_row_cb(p_fen, 0x7ff7u);
    ((void (*)(uint64_t))(uintptr_t)usb_toggle_cb)(0u);
    uint32_t (*ptp_ops_fn)(uint64_t, uint32_t, uint64_t) =
        (uint32_t (*)(uint64_t, uint32_t, uint64_t))(uintptr_t)cfg->ptp_ops_site;
    uint64_t (*ptp_lookup_fn)(uint32_t) =
        (uint64_t (*)(uint32_t))(uintptr_t)cfg->ptp_lookup_site;

    uint64_t ops_out = RTOS_WORK_RAM_BASE + UINT64_C(0x00186000);
    uint32_t ops_bytes = ptp_ops_fn(ops_out, 128u, cfg->ptp_ops_buf_va);
    uint32_t ops_cnt = *(const uint32_t *)(uintptr_t)ops_out;
    const uint16_t *ops_arr = (const uint16_t *)(uintptr_t)(ops_out + 4u);
    uint32_t seen_mask = 0u;
    for (uint32_t i = 0u; i < ops_cnt && i < 32u; ++i) {
        if (ops_arr[i] == FX_PTP_HELLO)   seen_mask |= 1u;
        if (ops_arr[i] == FX_PTP_SUBMIT)  seen_mask |= 2u;
        if (ops_arr[i] == FX_PTP_FETCH)   seen_mask |= 4u;
        if (ops_arr[i] == FX_PTP_CONTROL) seen_mask |= 8u;
    }
    if (!ops_bytes || seen_mask != 15u)
        rtos_fail("ptp_operations_missing_vendor", seen_mask);

    uint64_t desc_hello  = ptp_lookup_fn(FX_PTP_HELLO);
    uint64_t desc_submit = ptp_lookup_fn(FX_PTP_SUBMIT);
    uint64_t desc_fetch  = ptp_lookup_fn(FX_PTP_FETCH);
    void (*exec_hello)(uint64_t, uint64_t)  = (void (*)(uint64_t, uint64_t))(uintptr_t)(*(const uint64_t *)(uintptr_t)(desc_hello + 48u));
    void (*exec_submit)(uint64_t, uint64_t) = (void (*)(uint64_t, uint64_t))(uintptr_t)(*(const uint64_t *)(uintptr_t)(desc_submit + 48u));
    void (*exec_fetch)(uint64_t, uint64_t)  = (void (*)(uint64_t, uint64_t))(uintptr_t)(*(const uint64_t *)(uintptr_t)(desc_fetch + 48u));

    uint8_t *req_q   = (uint8_t *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00186200));
    uint8_t *ptp_pay = (uint8_t *)(uintptr_t)RTOS_PTP_PAY_VA;
    uint8_t *ptp_inc = (uint8_t *)(uintptr_t)RTOS_PTP_HDR_VA;

    const uint8_t *tx_data = NULL;
    uint32_t tx_len = 0u;
    for (uint32_t hi = 0u; hi < 20u; ++hi) {
        rtos_ptp_reset_tx();
        *(uint32_t *)(void *)(req_q + 0u) = 12u;
        *(uint16_t *)(void *)(req_q + 4u) = 1u;
        *(uint16_t *)(void *)(req_q + 6u) = FX_PTP_HELLO;
        *(uint32_t *)(void *)(req_q + 8u) = 1u + hi;
        exec_hello(desc_hello, (uint64_t)(uintptr_t)req_q);
        if (rtos_ptp_last_resp() != 0x2019u) break;
        sleep_ms(2u);
    }
    if (rtos_ptp_last_resp() != 0x2001u || !rtos_ptp_last_tx(&tx_data, &tx_len) || tx_len != 64u)
        rtos_fail("ptp_hello_failed", rtos_ptp_last_resp());
    uint64_t ptp_sid   = *(const uint64_t *)(const void *)(tx_data + 8u);
    uint32_t ptp_limit = *(const uint32_t *)(const void *)(tx_data + 16u);
    uint32_t ptp_caps  = *(const uint32_t *)(const void *)(tx_data + 20u);
    if (ptp_limit != 262144u || ptp_caps != 511u)
        rtos_fail("ptp_hello_v4_contract_bad", ((uint64_t)ptp_limit << 16u) | ptp_caps);

    uint32_t ptp_req_seq = 0u;
    uint32_t ptp_status_word = 0u;
    const uint8_t *ptp_body = NULL;
    uint32_t ptp_body_len = 0u;

    #define DO_PTP_OP(OP_CODE, IN_PTR, IN_LEN, WANT_STATUS) do { \
        uint32_t _rid = ++ptp_req_seq; \
        uint32_t _plen = (IN_LEN); \
        memset(ptp_pay, 0, 32u); \
        memcpy(ptp_pay + 0u, "FXP2", 4u); \
        *(uint16_t *)(void *)(ptp_pay + 4u)  = 2u; \
        *(uint16_t *)(void *)(ptp_pay + 6u)  = (uint16_t)(OP_CODE); \
        *(uint64_t *)(void *)(ptp_pay + 8u)  = ptp_sid; \
        *(uint32_t *)(void *)(ptp_pay + 16u) = _rid; \
        *(uint32_t *)(void *)(ptp_pay + 20u) = _plen; \
        if (_plen && (IN_PTR)) memcpy(ptp_pay + 32u, (IN_PTR), _plen); \
        *(uint32_t *)(void *)(ptp_pay + 28u) = crc32_calc(0u, ptp_pay, 32u + _plen); \
        uint32_t _txid = 100u + _rid * 2u; \
        for (uint32_t _si = 0u; _si < 20u; ++_si) { \
            rtos_ptp_reset_tx(); \
            *(uint32_t *)(void *)(req_q + 0u) = 12u; \
            *(uint16_t *)(void *)(req_q + 4u) = 1u; \
            *(uint16_t *)(void *)(req_q + 6u) = FX_PTP_SUBMIT; \
            *(uint32_t *)(void *)(req_q + 8u) = _txid; \
            *(uint32_t *)(void *)(ptp_inc + 0u) = 12u + 32u + _plen; \
            *(uint16_t *)(void *)(ptp_inc + 4u) = 2u; \
            *(uint16_t *)(void *)(ptp_inc + 6u) = FX_PTP_SUBMIT; \
            *(uint32_t *)(void *)(ptp_inc + 8u) = _txid; \
            exec_submit(desc_submit, (uint64_t)(uintptr_t)req_q); \
            if (rtos_ptp_last_resp() != 0x2019u) break; \
            sleep_ms(2u); \
        } \
        if (rtos_ptp_last_resp() != 0x2001u) rtos_fail("ptp_submit_failed", (OP_CODE)); \
        uint32_t _fetched = 0u; \
        for (uint32_t _pi = 0u; _pi < 40u; ++_pi) { \
            sleep_ms(3u); \
            rtos_ptp_reset_tx(); \
            *(uint32_t *)(void *)(req_q + 0u)  = 32u; \
            *(uint16_t *)(void *)(req_q + 4u)  = 1u; \
            *(uint16_t *)(void *)(req_q + 6u)  = FX_PTP_FETCH; \
            *(uint32_t *)(void *)(req_q + 8u)  = _txid + 1u; \
            *(uint64_t *)(void *)(req_q + 12u) = ptp_sid; \
            *(uint32_t *)(void *)(req_q + 20u) = _rid; \
            *(uint32_t *)(void *)(req_q + 24u) = 0u; \
            *(uint32_t *)(void *)(req_q + 28u) = ptp_limit + 32u; \
            exec_fetch(desc_fetch, (uint64_t)(uintptr_t)req_q); \
            if (rtos_ptp_last_resp() == 0x2001u && rtos_ptp_last_tx(&tx_data, &tx_len) && tx_len >= 32u) { \
                ptp_status_word = *(const uint32_t *)(const void *)(tx_data + 24u); \
                if (ptp_status_word == (UINT32_C(0x80000000) | (uint32_t)(WANT_STATUS))) { \
                    ptp_body_len = *(const uint32_t *)(const void *)(tx_data + 20u); \
                    ptp_body = tx_data + 32u; \
                    _fetched = 1u; \
                    break; \
                } \
            } \
        } \
        if (!_fetched) rtos_fail("ptp_fetch_failed", ((uint64_t)(OP_CODE) << 32u) | ptp_status_word); \
    } while (0)

    /* Op 1: STATUS */
    DO_PTP_OP(FX_PTP_STATUS, NULL, 0u, FX_PTP_OK);
    if (ptp_body_len < 12u || *(const uint32_t *)(const void *)(ptp_body + 0u) != cfg->ptp_version_code ||
        *(const uint32_t *)(const void *)(ptp_body + 8u) != 511u)
        rtos_fail("ptp_status_mismatch", *(const uint32_t *)(const void *)(ptp_body + 8u));

    /* Op 2: ECHO (8,192 B > 4,096 B live negotiated large frame!) */
    uint8_t *big_echo = (uint8_t *)(uintptr_t)(RTOS_WORK_RAM_BASE + UINT64_C(0x00190000));
    for (uint32_t ei = 0u; ei < 8192u; ++ei) big_echo[ei] = (uint8_t)((ei * 29u + 7u) & 0xffu);
    DO_PTP_OP(FX_PTP_ECHO, big_echo, 8192u, FX_PTP_OK);
    if (ptp_body_len != 8192u || memcmp(ptp_body, big_echo, 8192u) != 0)
        rtos_fail("ptp_echo_8k_mismatch", ptp_body_len);

    /* Op 3: DIAGNOSTICS (FXD1) — verifies live + reclaimed EL0 fault/exec telemetry survives pool reclaim! */
    DO_PTP_OP(FX_PTP_DIAGNOSTICS, NULL, 0u, FX_PTP_OK);
    if (ptp_body_len != 128u || memcmp(ptp_body, "FXD1", 4u) != 0 ||
        *(const uint32_t *)(const void *)(ptp_body + 48u) < 2u ||
        *(const uint32_t *)(const void *)(ptp_body + 52u) < 2u ||
        *(const uint32_t *)(const void *)(ptp_body + 56u) < 2u ||
        *(const uint64_t *)(const void *)(ptp_body + 64u) == 0u ||
        *(const uint32_t *)(const void *)(ptp_body + 112u) != 511u)
        rtos_fail("ptp_diag_mismatch",
                  ((uint64_t)(*(const uint32_t *)(const void *)(ptp_body + 56u)) << 32u) | ptp_body_len);

    /* Op 4 & 5: MODULE_REGIONS (FXR3) + READ_REGION (> 1,024 B) */
    uint32_t reg_cursor = 0u;
    DO_PTP_OP(FX_PTP_REGIONS, &reg_cursor, 4u, FX_PTP_OK);
    if (ptp_body_len < 64u || memcmp(ptp_body, "FXR3", 4u) != 0)
        rtos_fail("ptp_regions_mismatch", ptp_body_len);
    uint32_t first_reg_id = *(const uint32_t *)(const void *)(ptp_body + 32u);
    uint32_t first_reg_sz = *(const uint32_t *)(const void *)(ptp_body + 40u);
    uint32_t rreq[3] = { first_reg_id, 0u, first_reg_sz < 4096u ? first_reg_sz : 4096u };
    DO_PTP_OP(FX_PTP_READ_REGION, rreq, 12u, FX_PTP_OK);
    if (ptp_body_len != rreq[2])
        rtos_fail("ptp_read_region_mismatch", ptp_body_len);

    /* Op 6: LINUX_BRIDGE (FXB1 v3) */
    uint32_t lb_op0 = 0u;
    DO_PTP_OP(FX_PTP_LINUX_BRIDGE, &lb_op0, 4u, FX_PTP_OK);
    if (ptp_body_len != 48u || memcmp(ptp_body, "FXB1", 4u) != 0 ||
        *(const uint32_t *)(const void *)(ptp_body + 4u) != 3u)
        rtos_fail("ptp_linux_bridge_mismatch", ptp_body_len);

    /* Op 7: RTOS_MONITOR (FXT1 + binary_loader + 4,096 B single-shot RAM read) */
    uint32_t rt_op0 = 0u;
    DO_PTP_OP(FX_PTP_RTOS_MONITOR, &rt_op0, 4u, FX_PTP_OK);
    if (ptp_body_len != 96u || memcmp(ptp_body, "FXT1", 4u) != 0 ||
        ((*(const uint32_t *)(const void *)(ptp_body + 8u)) & 192u) != 192u)
        rtos_fail("ptp_rtos_monitor_mismatch", ptp_body_len);
    struct __attribute__((packed)) { uint32_t op; uint64_t addr; uint32_t cnt; } rt_rd = {
        2u, RTOS_WORK_RAM_BASE + UINT64_C(0x00150000), 4096u
    };
    DO_PTP_OP(FX_PTP_RTOS_MONITOR, &rt_rd, (uint32_t)sizeof(rt_rd), FX_PTP_OK);
    if (ptp_body_len != 4096u || memcmp(ptp_body, "STOCK_NOR_RES01!", 16u) != 0)
        rtos_fail("ptp_rtos_read_4k_mismatch", ptp_body_len);

    /* Op 8: OBSERVATION (FXOV describe + Template-2 live ARM -> COMPLETE -> READ -> RELEASE) */
    uint32_t obs_op0 = 0u;
    DO_PTP_OP(FX_PTP_OBSERVATION, &obs_op0, 4u, FX_PTP_OK);
    uint32_t obs_tpl_want = cfg->is_zr_target ? 1u : 2u;
    if (ptp_body_len != 224u || memcmp(ptp_body, "FXOV", 4u) != 0 ||
        ((*(const uint32_t *)(const void *)(ptp_body + 12u)) & 256u) == 0u ||
        *(const uint32_t *)(const void *)(ptp_body + 16u) != 262128u ||
        *(const uint32_t *)(const void *)(ptp_body + 28u) != 10u ||
        *(const uint32_t *)(const void *)(ptp_body + 40u) != obs_tpl_want)
        rtos_fail("ptp_obs_describe_mismatch", *(const uint32_t *)(const void *)(ptp_body + 40u));
    struct __attribute__((packed)) {
        uint32_t op;
        uint8_t nonce[16];
        uint32_t tpl, period_ms, dur_ms, max_rec, allow_disc, seg_cnt;
        uint64_t seg_addr;
        uint32_t seg_len, seg_rsv;
    } obs_arm = {
        2u, {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16},
        2u, 100u, 1000u, 1u, 1u, 1u,
        RTOS_WORK_RAM_BASE + UINT64_C(0x00150000), 16u, 0u
    };
    DO_PTP_OP(FX_PTP_OBSERVATION, &obs_arm, (uint32_t)sizeof(obs_arm), FX_PTP_OK);
    if (ptp_body_len != 192u || memcmp(ptp_body, "FXO1", 4u) != 0)
        rtos_fail("ptp_obs_arm_failed", ptp_body_len);
    uint8_t obs_ticket[24];
    memcpy(obs_ticket, ptp_body + 16u, 24u);
    uint32_t obs_done = 0u, obs_bytes = 0u;
    for (uint32_t oi = 0u; oi < 40u; ++oi) {
        sleep_ms(10u);
        uint8_t st_req[28];
        *(uint32_t *)(void *)st_req = 3u;
        memcpy(st_req + 4u, obs_ticket, 24u);
        DO_PTP_OP(FX_PTP_OBSERVATION, st_req, 28u, FX_PTP_OK);
        uint32_t ph = *(const uint32_t *)(const void *)(ptp_body + 12u);
        if (ph == 4u) { /* FX_OBS_COMPLETE */
            obs_bytes = *(const uint32_t *)(const void *)(ptp_body + 80u);
            obs_done = 1u;
            break;
        }
    }
    if (!obs_done || obs_bytes != 192u)
        rtos_fail("ptp_obs_t2_did_not_complete", obs_bytes);
    uint8_t rd_req[36];
    *(uint32_t *)(void *)rd_req = 4u;
    memcpy(rd_req + 4u, obs_ticket, 24u);
    *(uint32_t *)(void *)(rd_req + 28u) = 0u;
    *(uint32_t *)(void *)(rd_req + 32u) = obs_bytes;
    DO_PTP_OP(FX_PTP_OBSERVATION, rd_req, 36u, FX_PTP_OK);
    if (ptp_body_len != 192u || memcmp(ptp_body, "FXOR", 4u) != 0 ||
        memcmp(ptp_body + 128u + 48u, "STOCK_NOR_RES01!", 16u) != 0)
        rtos_fail("ptp_obs_t2_read_mismatch", ptp_body_len);
    uint8_t rel_req[28];
    *(uint32_t *)(void *)rel_req = 6u;
    memcpy(rel_req + 4u, obs_ticket, 24u);
    DO_PTP_OP(FX_PTP_OBSERVATION, rel_req, 28u, FX_PTP_OK);

    /* Op 9: IDENTITY */
    DO_PTP_OP(FX_PTP_IDENTITY, NULL, 0u, FX_PTP_OK);
    if (ptp_body_len < 64u)
        rtos_fail("ptp_identity_short", ptp_body_len);

    /* Op 10 negative control: MUST return FX_PTP_UNSUPPORTED (2) */
    DO_PTP_OP(10u, NULL, 0u, FX_PTP_UNSUPPORTED);
    #undef DO_PTP_OP

    /* Toggle USB Debug OFF to verify clean slab detach before Phase 6 shutdown! */
    ((void (*)(uint64_t))(uintptr_t)usb_toggle_cb)(0u);
    sleep_ms(15u);

    /* 13. Phase 6: Module Manager (0x704a) -> EVT_SHUTDOWN -> Mid-Stop EVT_SHUTDOWN_CANCEL -> Resume -> Final EVT_SHUTDOWN! */
    uint64_t mgr_open_cb = find_menu_row_cb(p_fen, 0x7ff4u);
    ((void (*)(uint64_t))(uintptr_t)mgr_open_cb)(0u);
    if (!menu_page_fn(2u, 0x704au))
        rtos_fail("module_manager_open_failed", 0u);

    /* Freeze Core 1 scheduler briefly so EVT_SHUTDOWN_CANCEL arrives mid-stop before workers finish quiescing! */
    atomic_store_explicit(&g_core1_sched_active, 0u, memory_order_release);
    (void)dispatch_system_event(cfg, cfg->evt_shutdown);
    (void)dispatch_system_event(cfg, cfg->evt_shutdown_cancel);
    atomic_store_explicit(&g_core1_sched_active, 1u, memory_order_release);
    sleep_ms(10u);
    if (!menu_page_fn(2u, 0x704au))
        rtos_fail("module_manager_resume_after_cancel_failed", 0u);

    /* Final full clean EVT_SHUTDOWN */
    (void)dispatch_system_event(cfg, cfg->evt_shutdown);
    uint64_t sd_t0 = now_ms();
    while (rtos_card_file_exists(b_flg) && (now_ms() - sd_t0 < 3000ULL))
        sleep_ms(5u);

    if (rtos_card_file_exists(b_flg))
        rtos_fail("shutdown_did_not_unlink_b_flg", 0u);
    if (!atomic_load_explicit(&mb->quiesced_ok, memory_order_acquire))
        rtos_fail("res_smp_frame_broker_did_not_quiesce", 0u);

    /* Verify .nor revocations across BOTH roots (Core 0 g_l1_a AND Core 2 private g_l1_b!) */
    uint64_t (*nor_fn)(uint64_t) = (uint64_t (*)(uint64_t))(uintptr_t)cfg->nor_ptr_site;
    if (nor_fn(1u) != (RTOS_WORK_RAM_BASE + UINT64_C(0x00150000)))
        rtos_fail("shutdown_did_not_revoke_nor_resource", nor_fn(1u));
    if (*(const volatile uint64_t *)(uintptr_t)cfg->nor_code_va != expect_stock_solid_word)
        rtos_fail("shutdown_did_not_revoke_nor_solid_page_core0",
                  *(const volatile uint64_t *)(uintptr_t)cfg->nor_code_va);
    if (cfg->nor_ddr_code_va &&
        *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va != expect_stock_ddr_word)
        rtos_fail("shutdown_did_not_revoke_nor_ddr_inplace_core0",
                  *(const volatile uint64_t *)(uintptr_t)cfg->nor_ddr_code_va);

    atomic_store_explicit(&g_smp_phase, SMP_PHASE_VERIFY_POST_SHUTDOWN, memory_order_release);
    uint64_t c2_t0 = now_ms();
    while (atomic_load_explicit(&g_core2_post_nor_word, memory_order_acquire) == 0u) {
        if (now_ms() - c2_t0 > 2000ULL)
            rtos_fail("core2_post_shutdown_verify_timeout", 0u);
        __asm__ volatile("yield" ::: "memory");
    }
    if (atomic_load_explicit(&g_core2_post_nor_word, memory_order_acquire) != expect_stock_solid_word)
        rtos_fail("shutdown_did_not_revoke_nor_solid_page_core2_private_root",
                  atomic_load_explicit(&g_core2_post_nor_word, memory_order_acquire));
    if (cfg->nor_ddr_code_va &&
        atomic_load_explicit(&g_core2_post_ddr_word, memory_order_acquire) != expect_stock_ddr_word)
        rtos_fail("shutdown_did_not_revoke_nor_ddr_inplace_core2_private_root",
                  atomic_load_explicit(&g_core2_post_ddr_word, memory_order_acquire));

    /* Verify synchronous final dirty Virtual NVM flush + zero Pool-1 / handle / heap leaks! */
    const uint8_t *s0_d = NULL, *s1_d = NULL;
    uint32_t s0_l = 0u, s1_l = 0u;
    int s0_ok = rtos_read_card_file(nvm_s0_path, &s0_d, &s0_l) && s0_l == 72u + bsz &&
                memcmp(s0_d + 72u, final_nvm, bsz) == 0;
    int s1_ok = rtos_read_card_file(nvm_s1_path, &s1_d, &s1_l) && s1_l == 72u + bsz &&
                memcmp(s1_d + 72u, final_nvm, bsz) == 0;
    if (!s0_ok && !s1_ok)
        rtos_fail("shutdown_final_nvm_flush_missing", 0u);
    if (rtos_pool1_live_bytes() != 0u || rtos_heap_error_count() != 0u || rtos_open_handle_count() != 0u)
        rtos_fail("resource_leak_detected",
                  (rtos_pool1_live_bytes() << 16u) | (rtos_heap_error_count() << 8u) | rtos_open_handle_count());

    /* Verify all 4 SMP cores took real hardware GICv2 Generic Timer IRQs! */
    for (uint32_t c = 0u; c < 4u; ++c) {
        if (atomic_load_explicit(&g_core_timer_irqs[c], memory_order_relaxed) == 0u)
            rtos_fail("zero_timer_irqs_on_core", c);
    }

    /* Emit machine-readable JSON telemetry line to PL011 UART! */
    uart_puts("QEMU_FULL_E2E_JSON: {");
    uart_puts("\"target\":\""); uart_puts(cfg->target); uart_puts("\",");
    uart_puts("\"pa_ne_va_verified\":true,");
    uart_puts("\"private_roots\":2,");
    uart_puts("\"routes_patched\":"); uart_dec(cfg->route_count); uart_puts(",");
    uart_puts("\"el0_entries\":"); uart_dec(el0_good_entries); uart_puts(",");
    uart_puts("\"el0_exits\":"); uart_dec(el0_good_exits); uart_puts(",");
    uart_puts("\"el0_hw_irq_preemptions\":"); uart_dec(el0_good_irqs); uart_puts(",");
    uart_puts("\"el0_svc_fault_ec15\":true,");
    uart_puts("\"el0_dabort_fault_ec24\":true,");
    uart_puts("\"frame_broker_published\":"); uart_dec(atomic_load_explicit(&mb->published_frames, memory_order_relaxed)); uart_puts(",");
    uart_puts("\"frame_broker_latest\":"); uart_dec(atomic_load_explicit(&mb->latest_acquired, memory_order_relaxed)); uart_puts(",");
    uart_puts("\"frame_broker_ordered\":"); uart_dec(atomic_load_explicit(&mb->ordered_acquired, memory_order_relaxed)); uart_puts(",");
    uart_puts("\"frame_broker_churn\":"); uart_dec(atomic_load_explicit(&mb->churn_cycles, memory_order_relaxed)); uart_puts(",");
    uart_puts("\"ui_v2_utf8_verified\":true,");
    uart_puts("\"nor_solid_page_remap_and_revoke\":true,");
    uart_puts("\"nor_solid_ddr_inplace_and_revoke\":true,");
    uart_puts("\"two_tier_cold_boot_verified\":true,");
    uart_puts("\"about_7row_and_easter_egg_verified\":true,");
    uart_puts("\"ptp_vendor_ops_verified\":9,");
    uart_puts("\"ptp_negotiated_payload_limit\":262144,");
    uart_puts("\"pool1_leaked_bytes\":0,");
    uart_puts("\"open_handles\":0,");
    uart_puts("\"core_timer_irqs\":[");
    uart_dec(atomic_load_explicit(&g_core_timer_irqs[0], memory_order_relaxed)); uart_puts(",");
    uart_dec(atomic_load_explicit(&g_core_timer_irqs[1], memory_order_relaxed)); uart_puts(",");
    uart_dec(atomic_load_explicit(&g_core_timer_irqs[2], memory_order_relaxed)); uart_puts(",");
    uart_dec(atomic_load_explicit(&g_core_timer_irqs[3], memory_order_relaxed)); uart_puts("]}\n");

    semi_exit(0u);
}
