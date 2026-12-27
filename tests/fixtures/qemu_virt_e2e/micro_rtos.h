#ifndef FX_QEMU_MICRO_RTOS_H
#define FX_QEMU_MICRO_RTOS_H

#include "fenestra.h"
#include "fenestra_mmu_context.h"
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

/* Memory-map constants (matching EXPEED 7 hardware SPI NOR + strict PA != VA page tables):
 *  - VA [0x40000000, 0x48000000) -> PA [0x40000000, 0x48000000) (SPI NOR XIP RO+Exec; shadow pages remap to DDR PA != VA)
 *  - VA [0x4c000000, 0x4f000000) -> PA [0x4c000000, 0x4f000000) (Micro-RTOS kernel + target blob)
 *  - VA [0x50000000, 0x68000000) -> COMPLETELY UNMAPPED (0) in all TTBR0_EL1 roots!
 *  - VA [0x68000000, 0x68001000) -> PA 0x58000000 (g_l1_a: Cores 0, 1, 3 TTBR0_EL1 root, strict PA != VA, RW+NX)
 *  - VA [0x68001000, 0x68002000) -> PA 0x58001000 (g_l1_b: Core 2 private TTBR0_EL1 root, strict PA != VA, RW+NX)
 *  - VA [0x68010000, 0x680b0000) -> PA 0x58010000 (160-page FxNativeMmuContext pool, strict PA != VA, RW+NX)
 *  - VA [0x69000000, 0x69200000) -> PA [0x50000000, 0x50200000) (Non-identity RO+Exec PA != VA control window)
 *  - VA [0xa00000000, 0xa10000000) -> PA [0xa00000000, 0xa10000000) (256 MiB EXPEED 7 DDR, RW+NX)
 */
#define RTOS_UART_DR         UINT64_C(0x09000000)
#define RTOS_GICD_BASE       UINT64_C(0x08000000)
#define RTOS_GICC_BASE       UINT64_C(0x08010000)
#define RTOS_TIMER_PPI_INTID 30u

#define RTOS_XIP_VA_BASE     UINT64_C(0x40000000)
#define RTOS_XIP_VA_END      UINT64_C(0x48000000)
#define RTOS_XIP_PA_BASE     UINT64_C(0x40000000)

#define RTOS_NONID_RO_VA     UINT64_C(0x69000000)
#define RTOS_NONID_RO_PA     UINT64_C(0x50000000)

#define RTOS_BLOB_ADDR       UINT64_C(0x4cf00000)

#define RTOS_PT_PA_L1_A      UINT64_C(0x58000000)
#define RTOS_PT_PA_L1_B      UINT64_C(0x58001000)
#define RTOS_PT_PA_POOL      UINT64_C(0x58010000)

#define RTOS_PT_VA_L1_A      UINT64_C(0x68000000)
#define RTOS_PT_VA_L1_B      UINT64_C(0x68001000)
#define RTOS_PT_VA_POOL      UINT64_C(0x68010000)
#define RTOS_POOL_PAGES      160u

#define RTOS_DDR_BASE        UINT64_C(0xa00000000)
#define RTOS_SOLID_DDR_PA    UINT64_C(0xa0fe00000)
#define RTOS_DDR_END         UINT64_C(0xa10000000)
#define RTOS_HEAP_BASE       UINT64_C(0xa08000000)
#define RTOS_HEAP_SIZE       UINT64_C(0x02000000)
#define RTOS_PAGE_ARRAY_BASE UINT64_C(0xa07000000)
#define RTOS_NVM_SCRATCH     UINT64_C(0xa06000000)
#define RTOS_WORK_RAM_BASE   UINT64_C(0xa07200000)
#define RTOS_SMP_MAILBOX_VA  UINT64_C(0xa074ff000)
#define RTOS_PTP_PAY_VA      UINT64_C(0xa07600000)
#define RTOS_PTP_HDR_VA      UINT64_C(0xa07680000)
#define RTOS_PTP_TX_VA       UINT64_C(0xa07700000)
#define RTOS_PTP_TX_CAP      UINT32_C(524288)
#define RTOS_PTP_HW_CAP      UINT32_C(262208)

#define RTOS_TCR_EL1_VAL     UINT64_C(0x200803519)
#define RTOS_MAIR_EL1_VAL    UINT64_C(0x00000000000004ff)

#define FX_CONTROL_VA        UINT64_C(0x401ff000)
#define FX_ARENA_VA          UINT64_C(0x401a0000)
#define FX_LOADER_VA         UINT64_C(0x401fd000)

/* BRK #imm16 trap opcodes */
enum {
    TRAP_ZERO = 1,
    TRAP_ONE,
    TRAP_HEAP_ALLOC,
    TRAP_HEAP_FREE,
    TRAP_TASK_CREATE,
    TRAP_TASK_RESUME,
    TRAP_TASK_DELAY,
    TRAP_DRIVE_INDEX,
    TRAP_DRIVE_STATUS,
    TRAP_CARD_OPEN,
    TRAP_CARD_READ,
    TRAP_CARD_WRITE,
    TRAP_CARD_CLOSE,
    TRAP_CARD_UNLINK,
    TRAP_CARD_RENAME,
    TRAP_CARD_MKDIR,
    TRAP_CARD_RMDIR,
    TRAP_CARD_DIR_OPEN,
    TRAP_CARD_DIR_NEXT,
    TRAP_CARD_DIR_CLOSE,
    TRAP_CTX_ATTR,
    TRAP_MMU_ATTR,
    TRAP_CTX_TRANSLATE,
    TRAP_MMU_INVALIDATE,
    TRAP_CTX_MAP_CONT,
    TRAP_CTX_UNMAP_CONT,
    TRAP_CTX_PROTECT_CONT,
    TRAP_SPIN_INIT,
    TRAP_SPIN_TRY,
    TRAP_SPIN_UNLOCK,
    TRAP_MUTEX_CREATE,
    TRAP_MUTEX_LOCK,
    TRAP_MUTEX_TRYLOCK,
    TRAP_MUTEX_UNLOCK,
    TRAP_EVENT_CREATE,
    TRAP_EVENT_SET,
    TRAP_EVENT_CLEAR,
    TRAP_EVENT_WAIT_5,
    TRAP_NOR_POST,
    TRAP_NOR_CLEAR,
    TRAP_NOR_WAIT_4,
    TRAP_NOR_INNER,
    TRAP_NOR_DESCRIBE,
    TRAP_GUI_CUR_PAGE,
    TRAP_GUI_FIND_ROW,
    TRAP_TEXT_MEASURE,
    TRAP_BOUNDS_GET,
    TRAP_TARGET_DIMS,
    TRAP_PTP_BUF,
    TRAP_PTP_LEN,
    TRAP_PTP_HDR,
    TRAP_PTP_RESP,
    TRAP_PTP_SEND,
    TRAP_FORMAT_CONT,
    TRAP_FORMAT_MBR_CONT,
    TRAP_NVM_WRITE_SCHEMA_CONT,
    TRAP_NVM_READ_SCHEMA_CONT,
    TRAP_NVM_WRITE_BLOCK_CONT,
    TRAP_NVM_READ_BLOCK_CONT,
    TRAP_NVM_ERASE_BLOCK_CONT,
    TRAP_UNWIND_RET0_BASE = 0x0200, /* 0x0200 + unwind_idx */
    TRAP_CORE1_YIELD      = 0x0ff0,
    TRAP_TASK_EXIT        = 0x0ff1
};

typedef struct {
    uint64_t x[31];
    uint64_t sp;
    uint64_t sp_el0;
    uint64_t tpidrro_el0;
    uint64_t cpacr;
    uint64_t vec_id;
    uint64_t elr;
    uint64_t spsr;
    uint64_t esr;
    uint64_t far;
    uint64_t fpcr;
    uint64_t fpsr;
    uint8_t  q[32][16];
} El1FullFrame;
_Static_assert(sizeof(El1FullFrame) == 848u, "El1FullFrame must match start.S 848-byte frame");

typedef struct {
    int32_t sp_delta;
    uint32_t count;
    struct {
        uint16_t reg_idx;
        int16_t  rel_off;
    } saved[16];
} FxPrologueUnwind;

typedef struct {
    uint32_t site;
    uint32_t before;
    uint32_t link;
    uint32_t reserved;
} FxRouteExpect;

typedef struct {
    uint32_t xip_offset;
    uint32_t byte_len;
    uint32_t data_offset;
    uint32_t reserved;
} FxXipSeedDesc;

typedef struct {
    char     path[96];
    uint32_t data_offset;
    uint32_t byte_len;
} FxInitialFileDesc;

#define FX_BLOB_MAGIC UINT32_C(0x46514534)

typedef struct {
    uint32_t magic;
    uint32_t synthetic_mode;
    char     target[24];
    char     model[32];
    char     tag6[16];
    uint8_t  app_sha256[32];
    uint32_t self_test_pa_deref_only;
    uint32_t boot_site;
    uint32_t solid_end;
    uint32_t nor_end;
    uint32_t nor_code_va;
    uint32_t nor_res1_rom_va;
    uint64_t mmu_ctx_va;
    uint64_t setup_descriptor;
    uint64_t setup_header;
    uint64_t setup_rows;
    uint64_t setup_events;
    uint64_t menu_nav_table;
    uint64_t page_roots;
    uint64_t font_map_root;
    uint64_t text_attr_root;
    uint64_t locale_index_addr;
    uint64_t text_count_addr;
    uint64_t gui_mutex;
    uint64_t font_engine_ptr;
    uint64_t dialog_desc_va;
    uint64_t dialog_rows_va;
    uint64_t modal_destructor_va;
    uint64_t ptp_state_va;
    uint64_t ptp_ops_buf_va;
    uint64_t nor_cpu_mutex_va;
    uint64_t nor_cpu_event_va;
    uint64_t nor_cpu_callback_va;
    uint64_t nor_guard_mutex_va;

    uint32_t setup_stock_row_count;
    uint32_t setup_page_id;
    uint32_t gui_title_child_id;
    uint32_t stock_text_count;
    uint32_t stock_language_count;
    uint32_t ptp_version_code;

    uint32_t evt_create_2nd;
    uint32_t evt_app_ready;
    uint32_t evt_shutdown;
    uint32_t evt_shutdown_cancel;

    uint64_t menu_page_site;
    uint64_t menu_text_site;
    uint64_t nor_ptr_site;
    uint64_t format_site;
    uint64_t format_mbr_site;
    uint64_t ptp_lookup_site;
    uint64_t ptp_ops_site;
    uint64_t nvm_write_site;
    uint64_t nvm_read_site;
    uint64_t nvm_erase_site;

    uint32_t nvm_bid0;
    uint32_t nvm_bid0_sz;
    uint64_t nvm_bid0_ram;

    uint32_t port_gate0_off;
    uint32_t port_mod_loaded_off;
    uint32_t port_owner_meta_off;
    uint32_t port_bin_bytes;

    /* Unwind table: 0=ctx_map, 1=ctx_unmap, 2=ctx_protect, 3=fmt, 4=fmt_mbr,
     * 5..9=nvm(ws,rs,wb,rb,eb), 10..31=displaced_16 & boot_loader_4 */
    uint32_t unwind_count;
    FxPrologueUnwind unwinds[32];

    uint32_t route_count;
    uint32_t routes_offset;
    uint32_t xip_seed_count;
    uint32_t xip_seeds_offset;
    uint32_t init_file_count;
    uint32_t init_files_offset;
    uint32_t nor_ddr_code_va;
    uint32_t port_iat_off;
    uint32_t core_iat0_sym_off;
    uint32_t core_set_easter_egg_off;
    uint32_t menu_stay_selector;
    uint32_t ptp_session_site;
    uint32_t is_zr_target;
} FxQemuTargetConfig;
_Static_assert(sizeof(FxPrologueUnwind) == 72u, "FxPrologueUnwind binary ABI");
_Static_assert(sizeof(FxQemuTargetConfig) == 2824u, "FxQemuTargetConfig binary ABI");

/* Assembly entrypoints (start.S) */
extern uint8_t g_core_stacks[4][65536];
void secondary_entry(uint64_t core_id);
int64_t psci_cpu_on(uint64_t fn, uint64_t cpu, uint64_t entry, uint64_t ctx);
void rtos_enable_mmu_asm(uint64_t ttbr0_pa, uint64_t tcr, uint64_t mair);
void rtos_disable_mmu_asm(void);
void rtos_nor_cb_tramp(void);
void rtos_task_exit_tramp(void);

/* UART & exit helpers */
void uart_puts(const char *s);
void uart_hex(uint64_t v);
void uart_dec(uint64_t v);
void semi_exit(uint64_t code) __attribute__((noreturn));
void rtos_fail(const char *msg, uint64_t detail) __attribute__((noreturn));

static inline uint32_t rtos_core_id(void) {
    uint64_t mp;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mp));
    return (uint32_t)(mp & 0xffu);
}

static inline void rtos_spin_lock(_Atomic uint32_t *lk) {
    while (atomic_exchange_explicit(lk, 1u, memory_order_acquire))
        __asm__ volatile("yield" ::: "memory");
}

static inline void rtos_spin_unlock(_Atomic uint32_t *lk) {
    atomic_store_explicit(lk, 0u, memory_order_release);
}

/* MMU engine (micro_rtos_mmu.c) */
void rtos_apply_xip_seeds_phys(const FxQemuTargetConfig *cfg);
void rtos_build_dual_pagetables_phys(const FxQemuTargetConfig *cfg);
void rtos_enable_core_mmu(uint32_t core_id);
void rtos_populate_mmu_context_ram(const FxQemuTargetConfig *cfg);
int  rtos_run_planted_pa_deref_control(uint32_t core_id, uint64_t unmapped_pa);
int32_t rtos_mmu_ctx_attributes(const FxNativeMmuContext *view, uint64_t va, uint32_t *attr_out);
int32_t rtos_mmu_ctx_translate(const FxNativeMmuContext *view, uint64_t va, uint64_t *pa_out);
int32_t rtos_mmu_ctx_map(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint64_t pa, uint32_t mode, uint32_t dev);
int32_t rtos_mmu_ctx_unmap(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint32_t flush);
int32_t rtos_mmu_ctx_protect(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint32_t mode);
void rtos_mmu_invalidate_all(void);

/* GICv2, Traps, FS, Heap & Scheduler (micro_rtos_traps.c) */
extern _Atomic uint32_t g_expect_data_abort[4];
extern _Atomic uint64_t g_caught_esr[4];
extern _Atomic uint64_t g_caught_far[4];
extern _Atomic uint64_t g_core_timer_irqs[4];
extern _Atomic uint32_t g_core1_sched_active;
extern _Atomic uint32_t g_drive_status_override;

void rtos_gic_init_distributor(void);
void rtos_gic_init_cpu_and_timer(uint32_t core_id);
void rtos_reset_runtime_services(const FxQemuTargetConfig *cfg, int reset_card_fs);
void rtos_seed_card_file(const char *path, const void *data, uint32_t len);
int  rtos_read_card_file(const char *path, const uint8_t **data_out, uint32_t *len_out);
int  rtos_card_file_exists(const char *path);
void rtos_set_oom_trigger(uint32_t stage_eq, uint32_t min_bytes, uint32_t max_bytes, uint32_t one_shot_min);
void rtos_set_about_work_va(uint64_t va, int fail_once);
void rtos_set_current_gui_page(uint64_t page_va);
void rtos_ptp_reset_tx(void);
uint32_t rtos_ptp_last_resp(void);
int  rtos_ptp_last_tx(const uint8_t **data_out, uint32_t *len_out);
uint32_t rtos_stock_format_calls(void);
uint32_t rtos_internal_nor_nvm_writes(void);
uint64_t rtos_pool1_live_bytes(void);
uint32_t rtos_heap_error_count(void);
uint32_t rtos_open_handle_count(void);
uint64_t rtos_first_core_runtime_addr(void);
uint32_t rtos_spawned_worker_count(void);
uint64_t rtos_spawned_worker_ptr(uint32_t idx);
uint32_t rtos_core1_current_task(void);
void rtos_core1_idle_loop(void);

#endif
