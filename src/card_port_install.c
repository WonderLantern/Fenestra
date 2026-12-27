#include "fenestra_boot_control.h"
#include <stdatomic.h>

enum { FX_VENEER_WORDS = 6u, FX_VENEER_BYTES = 24u };

#ifndef FX_PORT_INSTALL_TEST
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"

#define INST_FN(addr, type) ((type)(uintptr_t)(addr))
#define PHYS_MASK UINT64_C(0x0000fffffffff000)
#define FX_XIP_SWAP_ATTRS UINT64_C(0x31c)
#define FX_XIP_PTE_RO (UINT64_C(1) << 7)
#define FX_XIP_PTE_AF (UINT64_C(1) << 10)
#define FX_XIP_PTE_CONTIG (UINT64_C(1) << 52)
#define FX_XIP_PTE_PXN (UINT64_C(1) << 53)

static const FxPortInstallSpec *active_install_spec(void) {
    const FxPortServicesV4 *svc = fx_core_services();
    return svc ? svc->install : 0;
}

#if defined(__aarch64__)
static uint64_t xip_bbm_enter(void) { uint64_t d; __asm__ volatile("mrs %0,daif; msr daifset,#3" : "=r"(d) :: "memory"); return d; }
static void xip_bbm_tlbi(void) { __asm__ volatile("dsb ishst; tlbi vmalle1is; dsb ish; isb" ::: "memory"); }
static void xip_bbm_leave(uint64_t d) { __asm__ volatile("msr daif,%0" :: "r"(d) : "memory"); }
static uint64_t xip_read_tcr(void) { uint64_t v; __asm__ volatile("mrs %0,tcr_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mmfr0(void) { uint64_t v; __asm__ volatile("mrs %0,id_aa64mmfr0_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mair(void) { uint64_t v; __asm__ volatile("mrs %0,mair_el1" : "=r"(v)); return v; }
static void inst_clean(uintptr_t alias, uint32_t bytes) {
    uint64_t ctr;
    __asm__ volatile("mrs %0,ctr_el0" : "=r"(ctr));
    uintptr_t line = (uintptr_t)4u << ((ctr >> 16u) & 15u);
    uintptr_t end = alias + bytes;
    for (uintptr_t p = alias & ~(line - 1u); p < end; p += line)
        __asm__ volatile("dc cvau,%0" :: "r"(p) : "memory");
}
static void inst_sync_instructions(void) { __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb" ::: "memory"); }
static uint64_t inst_clock_ms(void) {
    uint64_t ticks, frequency;
    __asm__ volatile("isb; mrs %0,cntpct_el0; mrs %1,cntfrq_el0" : "=&r"(ticks), "=r"(frequency));
    if (!frequency || frequency > UINT64_MAX / 1000u) return 0u;
    return (ticks / frequency) * 1000u + ((ticks % frequency) * 1000u) / frequency;
}
#else
static uint64_t g_xip_host_tcr = UINT64_C(0x200803519), g_xip_host_mmfr0 = UINT64_C(2), g_xip_host_mair = UINT64_C(0xff);
static uint32_t g_xip_host_tlbi_count = 0u;
static void (*g_xip_host_before_enter_hook)(void) = 0;
void fxi_card_port_set_host_mmu_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair) { g_xip_host_tcr = tcr; g_xip_host_mmfr0 = mmfr0; g_xip_host_mair = mair; }
void fxi_card_port_set_host_toctou_hook(void (*fn)(void)) { g_xip_host_before_enter_hook = fn; }
uint32_t fxi_card_port_host_tlbi_count(void) { return g_xip_host_tlbi_count; }
static uint64_t xip_bbm_enter(void) { if (g_xip_host_before_enter_hook) g_xip_host_before_enter_hook(); return 0u; }
static void xip_bbm_tlbi(void) { ++g_xip_host_tlbi_count; }
static void xip_bbm_leave(uint64_t d) { (void)d; }
static uint64_t xip_read_tcr(void) { return g_xip_host_tcr; }
static uint64_t xip_read_mmfr0(void) { return g_xip_host_mmfr0; }
static uint64_t xip_read_mair(void) { return g_xip_host_mair; }
static void inst_clean(uintptr_t alias, uint32_t bytes) { (void)alias; (void)bytes; }
static void inst_sync_instructions(void) {}
static uint64_t inst_clock_ms(void) { return 0u; }
static FxResult xip_swap_mmu_page(const FxPortInstallSpec *spec, uintptr_t page);
FxResult fxi_card_port_xip_swap_mmu_page(uintptr_t page) {
    const FxPortInstallSpec *spec = active_install_spec();
    return spec ? xip_swap_mmu_page(spec, page) : FX_STATE;
}
#endif

static void *inst_alloc(const FxPortInstallSpec *spec, uint32_t bytes) {
    return (spec && spec->heap_allocate)
        ? INST_FN(spec->heap_allocate, void *(*)(uint32_t, uint32_t))(bytes, 0u) : 0;
}

static void inst_free(const FxPortInstallSpec *spec, void *ptr) {
    if (ptr && spec && spec->heap_release)
        INST_FN(spec->heap_release, void (*)(void *))(ptr);
}

static FxResult inst_wait_ms(const FxPortInstallSpec *spec, uint32_t ticks) {
    if (!spec || !spec->task_delay) return FX_IO;
    return INST_FN(spec->task_delay, int32_t (*)(uint32_t))(ticks) ? FX_IO : FX_OK;
}

static void inst_invalidate_tlb(const FxPortInstallSpec *spec) {
    if (spec && spec->invalidate_all)
        INST_FN(spec->invalidate_all, void (*)(void))();
}

static uint64_t inst_probe_ddr_pa(const FxPortInstallSpec *spec, uintptr_t va, uint64_t access) {
    uint64_t r = fx_translation_probe(va, access);
    uint64_t pa = r & PHYS_MASK;
    return (!(r & 1u) && pa >= spec->ddr_min && pa < spec->ddr_max) ? pa : 0u;
}

static uint32_t inst_count_ddr_pages(const FxPortInstallSpec *spec, uintptr_t va, uint32_t bytes, uint64_t access) {
    uint32_t ddr = 0u;
    for (uint32_t off = 0u; off < bytes; off += FX_BOOT_PAGE)
        if (inst_probe_ddr_pa(spec, va + off, access)) ++ddr;
    return ddr;
}

static uintptr_t inst_active_alias(const FxPortInstallSpec *spec) {
    if (spec->control_address && spec->alias_slot_address &&
        inst_probe_ddr_pa(spec, spec->control_address, FX_TRANSLATE_EL1_READ) != 0u) {
        uint64_t stored = atomic_load_explicit(
            (const _Atomic uint64_t *)spec->alias_slot_address, memory_order_acquire);
        if (stored && !(stored & (FX_BOOT_PAGE - 1u))) return (uintptr_t)stored;
    }
    return spec->alias_address;
}

static int inst_is_aliased(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    uint64_t src = inst_probe_ddr_pa(spec, address, FX_TRANSLATE_EL1_READ);
    return src && src == inst_probe_ddr_pa(spec, alias, FX_TRANSLATE_EL1_WRITE);
}

static int inst_alias_live(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return 0;
    return inst_is_aliased(spec, address, alias);
}

enum { INST_MOUNT_PENDING = 0, INST_MOUNT_READY = 1, INST_MOUNT_FAILED = 2 };

static int inst_mount_state(const FxPortInstallSpec *spec) {
    if (!spec || !spec->drive_index || !spec->drive_status) return INST_MOUNT_PENDING;
    char letter = spec->boot_drive ? (char)spec->boot_drive : 'A';
    const char dspec[3] = {letter, ':', '\0'};
    uint32_t drive = INST_FN(spec->drive_index, uint32_t (*)(const char *))(dspec);
    uint32_t max_idx = spec->max_drive_index ? spec->max_drive_index : 7u;
    if ((drive & UINT32_C(0x80000000)) || drive > max_idx) return INST_MOUNT_PENDING;
    uint32_t status = INST_FN(spec->drive_status, uint32_t (*)(uint32_t))(drive);
    if (status == 0u) return INST_MOUNT_READY;
    uint32_t d = status - UINT32_C(0x80001002);
    if (d == 0u || d == 1u || d == 3u) return INST_MOUNT_PENDING;
    return INST_MOUNT_FAILED;
}

enum { INST_MMU_ATTR = 0u, INST_MMU_MAP = 1u, INST_MMU_UNMAP = 2u, INST_MMU_PROTECT = 3u };

static uint32_t inst_norm_protect_mode(uint32_t a) {
    uint32_t mode = a & UINT32_C(0x9fffffff);
    if (mode & 0x20u) {
        if (mode & 4u) mode &= ~0x20u;
        else if (mode & 8u) mode &= ~8u;
    }
    return mode;
}

static int32_t inst_ctx_op_one(const FxPortInstallSpec *spec, uint32_t op, FxNativeMmuContext *src,
                               uintptr_t root, uintptr_t va, uint64_t len, uint64_t pa,
                               uint32_t a, uint32_t *attr_io) {
    FxNativeMmuContext view = *src;
    uint32_t before[5];
    _Static_assert(sizeof(view.allocated) == sizeof(before), "allocated bitmap size");
    _Static_assert((offsetof(FxNativeMmuContext, allocated) % 4u) == 0u, "allocated bitmap alignment");
    for (uint32_t k = 0u; k < 5u; ++k)
        before[k] = __atomic_load_n((const uint32_t *)(const void *)&src->allocated[k * 4u], __ATOMIC_RELAXED);
    view.root = root;
    view.private_roots = 0u;
    view.pages = fx_native_mmu_view_pages(src);
    uint32_t mode = (op == INST_MMU_PROTECT) ? inst_norm_protect_mode(a) : (a & UINT32_C(0x9fffffff));
    uint32_t dev = (a >> 30u) & 1u;
    int32_t st;
    if (op == INST_MMU_ATTR)
        st = INST_FN(spec->ctx_attributes, int32_t (*)(void *, uint64_t, uint32_t *, int32_t))(&view, va, attr_io, -1);
    else if (op == INST_MMU_MAP)
        st = INST_FN(spec->ctx_map, int32_t (*)(void *, uint64_t, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))(&view, va, len, pa, mode, dev, -1);
    else if (op == INST_MMU_UNMAP)
        st = INST_FN(spec->ctx_unmap, int32_t (*)(void *, uint64_t, uint64_t, uint32_t, int32_t))(&view, va, len, 1u, -1);
    else
        st = INST_FN(spec->ctx_protect, int32_t (*)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))(&view, va, len, mode, 0u, -1);
    if (op != INST_MMU_ATTR) {
        /* C-03: Once phase_word != 0, ctx_* is hooked by fx_card_nor_mmu_*_gate,
         * which writes back view.allocated under the unified MMU spinlock. */
        int hooked = spec->phase_word && atomic_load_explicit(spec->phase_word, memory_order_acquire) != 0u;
        if (!hooked) {
            for (uint32_t k = 0u; k < 5u; ++k) {
                uint32_t after = __atomic_load_n((const uint32_t *)(const void *)&view.allocated[k * 4u], __ATOMIC_RELAXED);
                uint32_t added = after & ~before[k];
                if (added) __atomic_fetch_or((uint32_t *)(void *)&src->allocated[k * 4u], added, __ATOMIC_RELEASE);
            }
        }
    }
    return st;
}

static int32_t inst_mmu_op(const FxPortInstallSpec *spec, uint32_t op, uintptr_t va,
                           uint64_t len, uint64_t pa, uint32_t a, uint32_t *attr_io) {
    FxNativeMmuContext *src = (FxNativeMmuContext *)spec->mmu_context;
    if (!src || !src->root || (src->root & (FX_BOOT_PAGE - 1u))) return -1;
    uintptr_t roots[4];
    roots[0] = src->root;
    uint32_t count = 1u;
    if (src->private_roots) {
        for (uint32_t i = 0u; i < 3u; ++i) {
            uintptr_t r = src->roots[i];
            if (!r) continue;
            if (r & (FX_BOOT_PAGE - 1u)) return -1;
            uint32_t dup = 0u;
            for (uint32_t j = 0u; j < count; ++j) if (roots[j] == r) dup = 1u;
            if (!dup) roots[count++] = r;
        }
    }
    int has_ctx = spec->ctx_map && spec->ctx_unmap && spec->ctx_protect && spec->ctx_attributes;
    uint32_t n = (op == INST_MMU_ATTR) ? 1u : count;
    uint32_t prev_attrs[4] = {0};
    if (has_ctx && op == INST_MMU_PROTECT && n > 1u) {
        for (uint32_t i = 0u; i < n; ++i)
            if (inst_ctx_op_one(spec, INST_MMU_ATTR, src, roots[i], va, 0u, 0u, 0u, &prev_attrs[i])) return -1;
    }
    int32_t err = 0;
    for (uint32_t i = 0u; i < n; ++i) {
        int32_t st = -1;
        if (has_ctx) {
            st = inst_ctx_op_one(spec, op, src, roots[i], va, len, pa, a, attr_io);
        } else {
            if (count > 1u) return -1;
            if (op == INST_MMU_ATTR && spec->boot_attributes)
                st = INST_FN(spec->boot_attributes, int32_t (*)(uintptr_t, uint32_t *))(va, attr_io);
            else if (op == INST_MMU_MAP && spec->boot_map)
                st = INST_FN(spec->boot_map, int32_t (*)(uintptr_t, uint64_t, uint64_t, uint32_t))(va, len, pa, a);
            else if (op == INST_MMU_UNMAP && spec->boot_unmap)
                st = INST_FN(spec->boot_unmap, int32_t (*)(uintptr_t, uint64_t))(va, len);
        }
        if (st) {
            if (op == INST_MMU_UNMAP) { if (!err) err = st; }
            else {
                if (has_ctx) {
                    for (uint32_t rb = i; rb > 0u; --rb) {
                        int32_t rbs = inst_ctx_op_one(spec,
                            op == INST_MMU_MAP ? INST_MMU_UNMAP : INST_MMU_PROTECT,
                            src, roots[rb - 1u], va, len, 0u,
                            op == INST_MMU_MAP ? 0u : prev_attrs[rb - 1u], 0);
                        if (rbs) st = rbs;
                    }
                }
                return st;
            }
        }
    }
    return err;
}

static FxResult inst_map_alias_raw(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    uint64_t physical = inst_probe_ddr_pa(spec, address, FX_TRANSLATE_EL1_READ);
    if (!physical || !(fx_translation_probe(address, FX_TRANSLATE_EL1_WRITE) & 1u)) return FX_CAPABILITY;
    if (!(fx_translation_probe(alias, FX_TRANSLATE_EL1_READ) & 1u)) return FX_BUSY;
    uint32_t attributes = 0u;
    if (inst_mmu_op(spec, INST_MMU_ATTR, address, 0u, 0u, 0u, &attributes)) return FX_CAPABILITY;
    return inst_mmu_op(spec, INST_MMU_MAP, alias, FX_BOOT_PAGE, physical, attributes & ~3u, 0) ? FX_IO : FX_OK;
}

static FxResult inst_unmap_alias_raw(const FxPortInstallSpec *spec, uintptr_t alias) {
    return inst_mmu_op(spec, INST_MMU_UNMAP, alias, FX_BOOT_PAGE, 0u, 0u, 0) ? FX_CLOSE : FX_OK;
}

static FxResult inst_unmap_alias(const FxPortInstallSpec *spec, uintptr_t alias) {
    FxResult r = inst_unmap_alias_raw(spec, alias);
    inst_invalidate_tlb(spec);
    return r;
}

static FxResult inst_map_alias(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    FxResult r = inst_map_alias_raw(spec, address, alias);
    if (r != FX_OK) return r;
    inst_invalidate_tlb(spec);
    if (inst_is_aliased(spec, address, alias)) return FX_OK;
    return inst_unmap_alias(spec, alias) != FX_OK ? FX_CLOSE : FX_CAPABILITY;
}

static FxResult inst_ensure_alias(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    if (inst_is_aliased(spec, address, alias)) return FX_OK;
    FxResult r = inst_map_alias(spec, address, alias);
    if (r != FX_BUSY) return r;
    return inst_is_aliased(spec, address, alias) ? FX_OK : FX_BUSY;
}

static FxNativeL3Pool g_xip_l3_pool;
FxNativeL3Pool *fxi_card_port_xip_l3_pool(void) { return &g_xip_l3_pool; }

static int xip_mair_is_normal(uint64_t pte, uint64_t mair) {
    uint64_t attr = (mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu;
    return (attr & 0xf0u) != 0u && (attr & 0x0fu) != 0u;
}

static int xip_mair_is_wbwa(uint64_t pte, uint64_t mair) {
    return ((mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu) == 0xffu;
}

static int xip_source_pte_ok(uint64_t pte, uint32_t level, uint64_t mair, int in_ddr) {
    if ((level != 2u && level != 3u) || !(pte & FX_XIP_PTE_AF) || !(pte & FX_XIP_PTE_RO)) return 0;
    if ((pte & FX_XIP_PTE_PXN) || (!in_ddr && (pte & FX_XIP_PTE_CONTIG))) return 0;
    return xip_mair_is_normal(pte, mair);
}

static int xip_ddr_leaf_ok(const FxPortInstallSpec *spec, uint64_t pte, uint64_t ddr_pa,
                           uint64_t xip_pa, uint64_t mair) {
    if (!(pte & FX_XIP_PTE_AF) || (pte & FX_XIP_PTE_RO) || !xip_mair_is_wbwa(pte, mair)) return 0;
    if (ddr_pa < spec->ddr_min || ddr_pa >= spec->ddr_max || ddr_pa == xip_pa) return 0;
    return 1;
}

typedef struct {
    const FxPortInstallSpec *spec;
    const FxNativeMmuContext *mmu;
    const FxNativeMmuGeometry *geo;
    uint64_t root0, mair;
} FxXipPoolCtx;

static void *xip_pool_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    return inst_alloc(active_install_spec(), bytes);
}

static void xip_pool_free(void *ptr) {
    inst_free(active_install_spec(), ptr);
}

static FxResult xip_pool_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa_out) {
    const FxXipPoolCtx *c = (const FxXipPoolCtx *)ctx;
    uint64_t *pte = NULL, pa = 0u;
    uint32_t lvl = 0u;
    if (fx_native_mmu_walk_locked(c->mmu, &g_xip_l3_pool, c->geo, c->root0, (uint64_t)va, NULL, NULL, &pte, &pa, &lvl) != FX_OK ||
        !xip_ddr_leaf_ok(c->spec, *pte, pa, 0u, c->mair))
        return FX_CAPABILITY;
    *pa_out = pa;
    return FX_OK;
}

static void xip_return_l3_pa(uint64_t pa) {
    for (FxNativeL3Chunk *c = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire); c; c = c->next)
        for (uint32_t i = 0u; i < c->count; ++i)
            if (c->entries[i].pa == pa && c->entries[i].in_use) {
                c->entries[i].in_use = 0u;
                atomic_fetch_add_explicit(&g_xip_l3_pool.counts, 1u, memory_order_acq_rel);
                return;
            }
}

static void xip_reclaim_unused_chunks(FxNativeL3Chunk *prev_head) {
    for (;;) {
        FxNativeL3Chunk *head = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire);
        if (!head || head == prev_head) return;
        for (uint32_t i = 0u; i < head->count; ++i)
            if (head->entries[i].in_use) return;
        atomic_store_explicit(&g_xip_l3_pool.chunks, head->next, memory_order_release);
        atomic_fetch_sub_explicit(&g_xip_l3_pool.counts, ((uint64_t)head->count << 32u) | head->count, memory_order_acq_rel);
        xip_pool_free(head->raw_alloc);
        xip_pool_free(head);
    }
}

static void xip_rollback_splits_locked(uint64_t *const *l2_slots, const uint64_t *l2_origs,
                                       const uint64_t *l3_pas, uint32_t split_count) {
    if (!split_count) return;
    for (uint32_t s = split_count; s > 0u; --s) fx_native_mmu_write_pte_locked(l2_slots[s - 1u], 0u);
    xip_bbm_tlbi();
    for (uint32_t s = split_count; s > 0u; --s) fx_native_mmu_write_pte_locked(l2_slots[s - 1u], l2_origs[s - 1u]);
    xip_bbm_tlbi();
    inst_sync_instructions();
    for (uint32_t s = 0u; s < split_count; ++s) xip_return_l3_pa(l3_pas[s]);
}

static FxResult xip_precheck_roots(const FxPortInstallSpec *spec, const FxNativeMmuContext *mmu,
                                   const FxNativeMmuGeometry *geo, uint64_t mair,
                                   uint64_t roots[FX_NOR_CPU_MAX_ROOTS], uint32_t *count_out,
                                   uint64_t *xip_pa_out, uint32_t *need_l3_out) {
    uint64_t *l2_seen[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u, need_l3 = 0u;
    uint64_t xip_pa = 0u;
    if (fx_native_mmu_collect_roots_locked(mmu, roots, &count) != FX_OK || !count)
        return FX_CAPABILITY;
    for (uint32_t i = 0u; i < count; ++i) {
        uint64_t *pte = NULL, pa = 0u;
        uint32_t level = 0u;
        if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, geo, roots[i], *xip_pa_out,
                                      NULL, NULL, &pte, &pa, &level) != FX_OK ||
            !xip_source_pte_ok(*pte, level, mair, pa >= spec->ddr_min && pa < spec->ddr_max) ||
            (i && pa != xip_pa))
            return FX_CAPABILITY;
        xip_pa = pa;
        if (level == 2u) {
            uint32_t j = 0u;
            while (j < need_l3 && l2_seen[j] != pte) ++j;
            if (j == need_l3) l2_seen[need_l3++] = pte;
        }
    }
    *count_out = count;
    *xip_pa_out = xip_pa;
    *need_l3_out = need_l3;
    return FX_OK;
}

static int xip_page_hosts_mmu_primitive(const FxPortInstallSpec *spec, uintptr_t page) {
    const uintptr_t prims[6] = {
        spec->boot_unmap, spec->boot_map, spec->invalidate_all,
        spec->ctx_map, spec->ctx_unmap, spec->ctx_protect
    };
    for (size_t g = 0u; g < 6u; ++g)
        if (prims[g] && (prims[g] & ~(uintptr_t)(FX_BOOT_PAGE - 1u)) == page) return 1;
    return 0;
}

static FxResult xip_swap_mmu_page(const FxPortInstallSpec *spec, uintptr_t page) {
    if (page & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    const FxNativeMmuContext *mmu = (const FxNativeMmuContext *)spec->mmu_context;
    const uint64_t mair = xip_read_mair();
    FxNativeMmuGeometry geo = {0};
    if (!mmu || fx_native_mmu_geometry_from_regs(xip_read_tcr(), xip_read_mmfr0(), mair, &geo) != FX_OK)
        return FX_CAPABILITY;
    uint64_t pre_roots[FX_NOR_CPU_MAX_ROOTS], xip_pa = (uint64_t)page;
    uint32_t pre_count = 0u, need_l3 = 0u;
    if (xip_precheck_roots(spec, mmu, &geo, mair, pre_roots, &pre_count, &xip_pa, &need_l3) != FX_OK)
        return FX_CAPABILITY;
    if (xip_pa >= spec->ddr_min && xip_pa < spec->ddr_max)
        return FX_OK;

    void *raw = inst_alloc(spec, 2u * FX_BOOT_PAGE - 1u);
    if (!raw) return FX_BUDGET;
    const uintptr_t ddr = ((uintptr_t)raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    uint64_t *leaf = NULL, ddr_pa = 0u;
    uint32_t leaf_level = 0u;
    if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, &geo, pre_roots[0], ddr,
                                  NULL, NULL, &leaf, &ddr_pa, &leaf_level) != FX_OK ||
        !xip_ddr_leaf_ok(spec, *leaf, ddr_pa, xip_pa, mair)) {
        inst_free(spec, raw);
        return FX_CAPABILITY;
    }
    const uint64_t pre_leaf = *leaf;
    FxNativeL3Chunk *const prev_head = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire);
    if (need_l3) {
        uint32_t avail = fx_native_l3_pool_available(&g_xip_l3_pool);
        uint32_t ask = need_l3 <= avail ? need_l3 : avail;
        if (ask) {
            FxXipPoolCtx pctx = {spec, mmu, &geo, pre_roots[0], mair};
            FxResult pr = fx_native_l3_pool_ensure(&g_xip_l3_pool, ask,
                xip_pool_alloc, xip_pool_free, xip_pool_va_to_pa, &pctx);
            if (pr != FX_OK) {
                xip_reclaim_unused_chunks(prev_head);
                inst_free(spec, raw);
                return pr;
            }
        }
    }
    memcpy((void *)ddr, (const void *)page, FX_BOOT_PAGE);
    inst_clean(ddr, FX_BOOT_PAGE);

    uint64_t roots[FX_NOR_CPU_MAX_ROOTS], olds[FX_NOR_CPU_MAX_ROOTS], news[FX_NOR_CPU_MAX_ROOTS];
    uint64_t *ptes[FX_NOR_CPU_MAX_ROOTS], *split_l2[FX_NOR_CPU_MAX_ROOTS];
    uint64_t split_orig[FX_NOR_CPU_MAX_ROOTS], split_pa[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u, unique = 0u, splits = 0u;
    FxResult tx_err = FX_OK;
    const uint64_t daif = xip_bbm_enter();
    if (fx_native_mmu_collect_roots_locked(mmu, roots, &count) != FX_OK ||
        count != pre_count || *leaf != pre_leaf) {
        tx_err = FX_CAPABILITY;
    }
    for (uint32_t i = 0u; i < count && tx_err == FX_OK; ++i) {
        if (roots[i] != pre_roots[i]) { tx_err = FX_CAPABILITY; break; }
        uint64_t *pte = NULL, pa = 0u;
        uint32_t level = 0u, k = 0u;
        if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, &geo, roots[i], page,
                                      NULL, NULL, &pte, &pa, &level) != FX_OK ||
            pa != xip_pa || !xip_source_pte_ok(*pte, level, mair, 0)) {
            tx_err = FX_CAPABILITY;
            break;
        }
        if (level == 2u) {
            uint64_t *l2_slot = pte, l2_orig = *pte, *l3_pte = NULL;
            FxResult sr = fx_native_mmu_ensure_l3_locked(
                mmu, &g_xip_l3_pool, &geo, roots[i], page, 0, NULL, NULL, xip_bbm_tlbi, &l3_pte);
            if (sr != FX_OK) {
                tx_err = (sr == FX_BUDGET) ? FX_BUDGET : FX_CAPABILITY;
                break;
            }
            split_l2[splits] = l2_slot;
            split_orig[splits] = l2_orig;
            split_pa[splits] = (*l2_slot) & FX_MMU_PA_MASK;
            ++splits;
            pte = l3_pte;
            if (!pte || !xip_source_pte_ok(*pte, 3u, mair, 0) || ((*pte) & FX_MMU_PA_MASK) != xip_pa) {
                tx_err = FX_CAPABILITY;
                break;
            }
        }
        while (k < unique && ptes[k] != pte) ++k;
        if (k == unique) {
            ptes[unique] = pte;
            olds[unique] = *pte;
            news[unique] = (olds[unique] & ~(FX_MMU_PA_MASK | FX_XIP_SWAP_ATTRS)) |
                           (ddr_pa & FX_MMU_PA_MASK) | (pre_leaf & FX_XIP_SWAP_ATTRS) | FX_XIP_PTE_RO;
            ++unique;
        }
    }
    if (tx_err != FX_OK) {
        xip_rollback_splits_locked(split_l2, split_orig, split_pa, splits);
        xip_bbm_leave(daif);
        xip_reclaim_unused_chunks(prev_head);
        inst_free(spec, raw);
        return tx_err;
    }
    for (uint32_t k = 0u; k < unique; ++k) fx_native_mmu_write_pte_locked(ptes[k], 0u);
    xip_bbm_tlbi();
    for (uint32_t k = 0u; k < unique; ++k) fx_native_mmu_write_pte_locked(ptes[k], news[k]);
    xip_bbm_tlbi();
    inst_sync_instructions();
    xip_bbm_leave(daif);
    return FX_OK;
}

static FxResult inst_ensure_ddr_copy(const FxPortInstallSpec *spec, uintptr_t page) {
    if (page & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    if (inst_probe_ddr_pa(spec, page, FX_TRANSLATE_EL1_READ)) return FX_OK;
    if (xip_page_hosts_mmu_primitive(spec, page)) return xip_swap_mmu_page(spec, page);
    uint32_t orig_attr = 0u;
    if (inst_mmu_op(spec, INST_MMU_ATTR, page, 0u, 0u, 0u, &orig_attr)) return FX_CAPABILITY;
    void *raw = inst_alloc(spec, 2u * FX_BOOT_PAGE - 1u);
    if (!raw) return FX_BUDGET;
    uintptr_t ddr = ((uintptr_t)raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    uint32_t ddr_attr = 0u;
    if (inst_count_ddr_pages(spec, ddr, FX_BOOT_PAGE, FX_TRANSLATE_EL1_WRITE) != 1u ||
        inst_mmu_op(spec, INST_MMU_ATTR, ddr, 0u, 0u, 0u, &ddr_attr)) {
        inst_free(spec, raw);
        return FX_CAPABILITY;
    }
    memcpy((void *)ddr, (const void *)page, FX_BOOT_PAGE);
    inst_clean(ddr, FX_BOOT_PAGE);
    uint64_t daif = xip_bbm_enter();
    FxResult res = FX_IO;
    int release_raw = 1;
    if (!inst_mmu_op(spec, INST_MMU_UNMAP, page, FX_BOOT_PAGE, 0u, 0u, 0)) {
        inst_invalidate_tlb(spec);
        uint32_t perm = (ddr_attr & ~3u) | 3u;
        uint64_t run_pa = fx_translation_probe(ddr, FX_TRANSLATE_EL1_READ) & PHYS_MASK;
        if (!inst_mmu_op(spec, INST_MMU_MAP, page, FX_BOOT_PAGE, run_pa, perm, 0)) {
            res = FX_OK;
        } else {
            int32_t rb = inst_mmu_op(spec, INST_MMU_MAP, page, FX_BOOT_PAGE, (uint64_t)page, orig_attr, 0);
            release_raw = (rb == 0);
            res = FX_IO;
        }
        inst_invalidate_tlb(spec);
        inst_sync_instructions();
    }
    xip_bbm_leave(daif);
    if (res != FX_OK && release_raw) inst_free(spec, raw);
    return res;
}

typedef struct {
    uintptr_t page_va[FX_PORT_MAX_ROUTES];
    uintptr_t page_alias[FX_PORT_MAX_ROUTES];
    uint8_t page_open[FX_PORT_MAX_ROUTES];
    uint16_t route_page[FX_PORT_MAX_ROUTES];
    uint16_t route_off[FX_PORT_MAX_ROUTES];
    uint32_t branches[FX_PORT_MAX_ROUTES];
    uint32_t veneers[FX_PORT_MAX_ROUTES * FX_VENEER_WORDS];
} FxInstallScratch;

static void gate_finish_commit(const FxPortInstallSpec *spec, uintptr_t alias, uint32_t set_bits) {
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(alias + 4u);
    uint32_t g = atomic_load_explicit(gate_r, memory_order_acquire);
    for (;;) {
        uint32_t next = (g & ~(uint32_t)FX_BOOT_GATE_COMMITTING) | set_bits;
        if (atomic_compare_exchange_weak_explicit(gate_w, &g, next, memory_order_acq_rel, memory_order_acquire))
            return;
    }
}

FxResult fx_card_port_install(const FxCardPayloadBoot *boot) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->routes || !spec->route_count || spec->route_count > FX_PORT_MAX_ROUTES ||
        !spec->phase_word || !spec->control_address)
        return FX_ARGUMENT;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    if (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT)
        return FX_INTERRUPTED;
    if (atomic_load_explicit(spec->phase_word, memory_order_acquire))
        return FX_STATE;
    const uintptr_t ctrl_alias = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address)
        ? (uintptr_t)boot->alias_address : inst_active_alias(spec);
    FxResult result = inst_ensure_alias(spec, spec->control_address, ctrl_alias);
    if (result != FX_OK) return result;
    if (!boot || !boot->copy) return FX_ARGUMENT;
    const uintptr_t veneer_base = (boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->arena_address)
        ? (uintptr_t)boot->arena_address : (uintptr_t)FX_CARD_PAYLOAD_ADDRESS;
    const size_t route_count = spec->route_count;
    const uint32_t veneer_bytes = (uint32_t)(route_count * FX_VENEER_BYTES);
    if (veneer_bytes > boot->capacity) return FX_BOUNDS;
    FxInstallScratch *sc = (FxInstallScratch *)inst_alloc(spec, (uint32_t)sizeof(*sc));
    if (!sc) return FX_BUDGET;

    for (size_t i = 0u; i < route_count; ++i) {
        uint64_t target = spec->routes[i].gate;
        if (!target || (target & 3u)) { inst_free(spec, sc); return FX_INTEGRITY; }
        uint32_t *v = &sc->veneers[i * FX_VENEER_WORDS];
        v[0] = UINT32_C(0xa9bf47f0);
        v[1] = UINT32_C(0x58000070);
        v[2] = UINT32_C(0xd61f0200);
        v[3] = UINT32_C(0xd503201f);
        v[4] = (uint32_t)(target & UINT32_C(0xffffffff));
        v[5] = (uint32_t)(target >> 32);
    }
    result = boot->copy(0u, sc->veneers, veneer_bytes);
    if (result != FX_OK) { inst_free(spec, sc); return result; }

    size_t unique_pages = 0u, mapped = 0u;
    const uintptr_t route_aliases_base = ctrl_alias + UINT32_C(0x10000);
    for (size_t i = 0u; i < route_count; ++i) {
        const FxPortRoute *route = &spec->routes[i];
        uintptr_t site_ptr = (uintptr_t)route->site;
        uintptr_t page = site_ptr & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        int64_t dest = (int64_t)(veneer_base + i * FX_VENEER_BYTES);
        int64_t delta = dest - (int64_t)route->site;
        if ((delta & 3) || delta < -(INT64_C(1) << 27) || delta >= (INT64_C(1) << 27) ||
            *(const volatile uint32_t *)site_ptr != route->before) {
            result = FX_INTEGRITY;
            break;
        }
        size_t pi = unique_pages;
        for (size_t k = 0u; k < unique_pages; ++k) {
            if (sc->page_va[k] == page) { pi = k; break; }
        }
        if (pi == unique_pages) {
            sc->page_va[unique_pages] = page;
            sc->page_alias[unique_pages] = route_aliases_base + unique_pages * FX_BOOT_PAGE;
            sc->page_open[unique_pages] = 0u;
            ++unique_pages;
        }
        sc->route_page[i] = (uint16_t)pi;
        sc->route_off[i] = (uint16_t)(site_ptr - page);
        sc->branches[i] = (route->link ? UINT32_C(0x94000000) : UINT32_C(0x14000000)) |
                          ((uint32_t)(delta / 4) & UINT32_C(0x3ffffff));
    }

    if (result == FX_OK && unique_pages) {
        for (size_t i = 0u; i < unique_pages && result == FX_OK; ++i)
            result = inst_ensure_ddr_copy(spec, sc->page_va[i]);
    }
    if (result == FX_OK) {
        for (size_t k = 0u; k < unique_pages; ++k) {
            result = inst_map_alias_raw(spec, sc->page_va[k], sc->page_alias[k]);
            if (result != FX_OK) break;
            sc->page_open[k] = 1u;
            ++mapped;
        }
    }
    if (mapped) inst_invalidate_tlb(spec);
    if (result == FX_OK) {
        for (size_t i = 0u; i < route_count; ++i) {
            if (*(const volatile uint32_t *)(sc->page_alias[sc->route_page[i]] + sc->route_off[i]) !=
                spec->routes[i].before) {
                result = FX_INTEGRITY;
                break;
            }
        }
    }

    int committing = 0;
    if (result == FX_OK) {
        _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(ctrl_alias + 4u);
        uint32_t g = atomic_load_explicit(gate_r, memory_order_acquire);
        for (;;) {
            if (g & FX_BOOT_GATE_ABORT) { result = FX_INTERRUPTED; break; }
            if (atomic_compare_exchange_weak_explicit(
                    gate_w, &g, g | FX_BOOT_GATE_COMMITTING,
                    memory_order_acq_rel, memory_order_acquire)) {
                committing = 1;
                break;
            }
        }
    }

    int written = 0;
    if (result == FX_OK && committing) {
        for (size_t i = 0u; i < route_count; ++i) {
            uintptr_t dst = sc->page_alias[sc->route_page[i]] + sc->route_off[i];
            atomic_store_explicit((_Atomic uint32_t *)dst, sc->branches[i], memory_order_relaxed);
            inst_clean(dst, 4u);
        }
        inst_sync_instructions();
        written = 1;
        if (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT)
            result = FX_INTERRUPTED;
    }

    if (result == FX_OK) {
        int any_unmapped = 0;
        for (size_t k = mapped; k > 0u; --k) {
            size_t idx = k - 1u;
            FxResult cleanup = inst_unmap_alias_raw(spec, sc->page_alias[idx]);
            if (cleanup == FX_OK) {
                sc->page_open[idx] = 0u;
                any_unmapped = 1;
            } else {
                sc->page_open[idx] = 2u;
                result = cleanup;
                break;
            }
        }
        if (any_unmapped || result != FX_OK) inst_invalidate_tlb(spec);
        if (result == FX_OK && (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT))
            result = FX_INTERRUPTED;
    }

    uint32_t finish_bits = 0u;
    if (result != FX_OK && written) {
        for (size_t i = 0u; i < route_count; ++i) {
            size_t pi = sc->route_page[i];
            if (sc->page_open[pi] == 0u) {
                if (inst_map_alias(spec, sc->page_va[pi], sc->page_alias[pi]) == FX_OK)
                    sc->page_open[pi] = 1u;
            } else if (sc->page_open[pi] == 2u) {
                sc->page_open[pi] = (inst_ensure_alias(spec, sc->page_va[pi], sc->page_alias[pi]) == FX_OK) ? 1u : 0u;
            }
            if (sc->page_open[pi] == 1u) {
                uintptr_t dst = sc->page_alias[pi] + sc->route_off[i];
                atomic_store_explicit((_Atomic uint32_t *)dst, spec->routes[i].before, memory_order_relaxed);
                inst_clean(dst, 4u);
            }
        }
        inst_sync_instructions();
        for (size_t i = 0u; i < route_count; ++i) {
            if (*(const volatile uint32_t *)(uintptr_t)spec->routes[i].site != spec->routes[i].before)
                finish_bits |= FX_BOOT_GATE_ROLLBACK_FAILED;
        }
    }

    int any_cleanup = 0;
    for (size_t k = mapped; k > 0u; --k) {
        size_t idx = k - 1u;
        if (sc->page_open[idx]) {
            (void)inst_unmap_alias_raw(spec, sc->page_alias[idx]);
            sc->page_open[idx] = 0u;
            any_cleanup = 1;
        }
    }
    if (any_cleanup) inst_invalidate_tlb(spec);

    if (result == FX_OK && committing) {
        atomic_store_explicit(spec->phase_word, 1u, memory_order_release);
        inst_sync_instructions();
        finish_bits |= FX_BOOT_GATE_COMMITTED;
    }
    if (committing)
        gate_finish_commit(spec, ctrl_alias, finish_bits);
    inst_free(spec, sc);
    return result;
}

uintptr_t fx_card_port_state_get(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return 0u;
    return atomic_load_explicit((const _Atomic uintptr_t *)(spec->control_address + 8u), memory_order_acquire);
}

uintptr_t fx_card_port_state_publish(uintptr_t candidate) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return 0u;
    uintptr_t current = fx_card_port_state_get();
    if (current || !candidate) return current;
    uintptr_t alias = inst_active_alias(spec);
    if (inst_ensure_alias(spec, spec->control_address, alias) != FX_OK) return 0u;
    uintptr_t expected = 0u;
    if (atomic_compare_exchange_strong_explicit(
            (_Atomic uintptr_t *)(alias + 8u), &expected, candidate,
            memory_order_acq_rel, memory_order_acquire))
        return candidate;
    return expected;
}

static _Atomic uint32_t g_shutdown_aborted;
static _Atomic uint32_t g_shutdown_requested;

void fx_card_port_notify_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 1u, memory_order_release);
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return;
    uintptr_t alias = inst_active_alias(spec);
    if (atomic_load_explicit((const _Atomic uint32_t *)spec->control_address, memory_order_acquire) != 0u &&
        inst_alias_live(spec, spec->control_address, alias)) {
        uint32_t prev = atomic_fetch_or_explicit((_Atomic uint32_t *)(alias + 4u), FX_BOOT_GATE_ABORT, memory_order_acq_rel);
        if (!(prev & FX_BOOT_GATE_ABORT))
            atomic_store_explicit(&g_shutdown_aborted, 1u, memory_order_release);
    }
}

void fx_card_port_cancel_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 0u, memory_order_release);
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return;
    uintptr_t alias = inst_active_alias(spec);
    if (!atomic_exchange_explicit(&g_shutdown_aborted, 0u, memory_order_acq_rel)) return;
    if (atomic_load_explicit((const _Atomic uint32_t *)spec->control_address, memory_order_acquire) != 0u &&
        inst_alias_live(spec, spec->control_address, alias))
        atomic_fetch_and_explicit((_Atomic uint32_t *)(alias + 4u), ~(uint32_t)FX_BOOT_GATE_ABORT, memory_order_release);
}

int fx_card_port_boot_aborted(void) {
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return 1;
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return 0;
    if ((atomic_load_explicit((const _Atomic uint32_t *)(spec->control_address + 4u), memory_order_acquire) & FX_BOOT_GATE_ABORT) != 0u)
        return 1;
    return inst_mount_state(spec) == INST_MOUNT_FAILED;
}

int fx_card_port_card_mounted(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    return spec ? (inst_mount_state(spec) == INST_MOUNT_READY) : 0;
}

void fx_card_port_wait_boot(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return;
    const _Atomic uint32_t *phase_r = (const _Atomic uint32_t *)spec->control_address;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    const _Atomic uint32_t *progress_r = (const _Atomic uint32_t *)(spec->progress_address ? spec->progress_address : (spec->control_address + 36u));
    uint32_t phase = atomic_load_explicit(phase_r, memory_order_acquire);
    if (phase == 0u || phase == 2u || phase == 4u) return;
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
    if (atomic_load_explicit(gate_r, memory_order_acquire) &
        (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED))
        return;
    const uint64_t began = inst_clock_ms();
    uint64_t last_progress_ms = began;
    uint32_t last_seq = atomic_load_explicit(progress_r, memory_order_acquire);
    uint32_t idle_iters = 0u;
    for (uint32_t iter = 0u; iter < 6001u; ++iter) {
        phase = atomic_load_explicit(phase_r, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u) return;
        if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
        uint32_t gate = atomic_load_explicit(gate_r, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) return;
        if (phase == 1u && inst_mount_state(spec) == INST_MOUNT_FAILED) return;
        uint64_t now = inst_clock_ms();
        uint32_t seq = atomic_load_explicit(progress_r, memory_order_acquire);
        if (seq != last_seq) { last_seq = seq; last_progress_ms = now; idle_iters = 0u; }
        else ++idle_iters;
        if (idle_iters >= 2001u ||
            (now >= last_progress_ms && (now - last_progress_ms) >= 10000u) ||
            (now >= began && (now - began) >= 30000u))
            break;
        if (inst_wait_ms(spec, 5u) != FX_OK) break;
    }
    uintptr_t alias = inst_active_alias(spec);
    if (inst_ensure_alias(spec, spec->control_address, alias) == FX_OK)
        atomic_fetch_or_explicit((_Atomic uint32_t *)(alias + 4u), FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
}

extern FxResult fx_port_card_port_attach(void);
FxResult fx_card_port_attach(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return FX_STATE;
    uintptr_t alias = inst_active_alias(spec);
    FxResult r = inst_ensure_alias(spec, spec->control_address, alias);
    if (r != FX_OK) return r;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(alias + 4u);
    uint32_t state = atomic_load_explicit(gate_r, memory_order_acquire);
    if (state & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (state & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    uint32_t prev = atomic_fetch_or_explicit(gate_w, FX_BOOT_GATE_ATTACHED, memory_order_acq_rel);
    if (prev & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (prev & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    r = fx_port_card_port_attach();
    if (r == FX_OK)
        atomic_fetch_or_explicit(gate_w, FX_BOOT_GATE_READY, memory_order_release);
    return r;
}
#else
/* Host unit-test compilation mode (FX_PORT_INSTALL_TEST): preserves exact mock interface. */
typedef struct {
    uint64_t gate;
    uint32_t site,before,link,reserved;
} FxPortRoute;
#include "card_port_install_test_defs.h"
#ifndef FX_ACTIVE_ALIAS
#define FX_ACTIVE_ALIAS() ((uintptr_t)FX_BOOT_ALIAS_ADDRESS)
#endif
#ifndef FX_ROUTE_ALIASES_BASE
#define FX_ROUTE_ALIASES_BASE(alias) FX_ROUTE_ALIASES_ADDR
#endif
#define FX_MIGRATE_ROUTE_PAGE(va) ((void)(va), FX_OK)
#define FX_MAP_ALIAS_BATCH(va, al) fx_card_boot_map_alias((va), (al))
#define FX_UNMAP_ALIAS_BATCH(al) fx_card_boot_unmap_alias(al)
#define FX_INVALIDATE_BATCH(cond) ((void)(cond))

extern _Atomic uint32_t fx_card_port_phase;

#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define STATE_R ((const _Atomic uintptr_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 8u))
#define PROGRESS_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_PROGRESS_ADDRESS)
#define GATE_W(alias) ((_Atomic uint32_t *)((alias) + 4u))
#define STATE_W(alias) ((_Atomic uintptr_t *)((alias) + 8u))

static void gate_finish_commit(uintptr_t alias, uint32_t set_bits) {
    uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
    for (;;) {
        uint32_t next = (g & ~(uint32_t)FX_BOOT_GATE_COMMITTING) | set_bits;
        if (atomic_compare_exchange_weak_explicit(
                GATE_W(alias), &g, next, memory_order_acq_rel, memory_order_acquire))
            return;
    }
}

FxResult fx_card_port_install(const FxCardPayloadBoot *boot) {
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
        return FX_INTERRUPTED;
    if (atomic_load_explicit(&fx_card_port_phase, memory_order_acquire))
        return FX_STATE;
    const uintptr_t ctrl_alias = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address)
        ? (uintptr_t)boot->alias_address : FX_ACTIVE_ALIAS();
    FxResult result = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, ctrl_alias);
    if (result != FX_OK) return result;
    const int use_veneers = (boot && boot->copy != 0);
    const uintptr_t veneer_base = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->arena_address)
        ? (uintptr_t)boot->arena_address : (uintptr_t)FX_CARD_PAYLOAD_ADDRESS;
    if (use_veneers) {
        const uint32_t veneer_bytes = (uint32_t)(ROUTE_COUNT * FX_VENEER_BYTES);
        if (veneer_bytes > boot->capacity) return FX_BOUNDS;
        uint32_t veneers[ROUTE_COUNT * FX_VENEER_WORDS];
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uint64_t target = fx_card_port_routes[i].gate;
            if (!target || (target & 3u)) return FX_INTEGRITY;
            uint32_t *v = &veneers[i * FX_VENEER_WORDS];
            v[0] = UINT32_C(0xa9bf47f0);
            v[1] = UINT32_C(0x58000070);
            v[2] = UINT32_C(0xd61f0200);
            v[3] = UINT32_C(0xd503201f);
            v[4] = (uint32_t)(target & UINT32_C(0xffffffff));
            v[5] = (uint32_t)(target >> 32);
        }
        result = boot->copy(0u, veneers, veneer_bytes);
        if (result != FX_OK) return result;
    }

    uintptr_t page_va[ROUTE_COUNT];
    uintptr_t page_alias[ROUTE_COUNT];
    uint8_t page_open[ROUTE_COUNT];
    uint16_t route_page[ROUTE_COUNT];
    uint16_t route_off[ROUTE_COUNT];
    uint32_t branches[ROUTE_COUNT];
    size_t unique_pages = 0u, mapped = 0u;
    const uintptr_t route_aliases_base = FX_ROUTE_ALIASES_BASE(ctrl_alias);
    for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
        const FxPortRoute *route = &fx_card_port_routes[i];
        uintptr_t site_ptr = FX_ROUTE_SITE_PTR(route->site);
        uintptr_t page = site_ptr & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        int64_t dest = use_veneers ? (int64_t)(veneer_base + i * FX_VENEER_BYTES) : (int64_t)route->gate;
        int64_t delta = dest - (int64_t)route->site;
        if ((delta & 3) || delta < -(INT64_C(1) << 27) || delta >= (INT64_C(1) << 27) ||
            *(const volatile uint32_t *)site_ptr != route->before) {
            result = FX_INTEGRITY;
            break;
        }
        size_t pi = unique_pages;
        for (size_t k = 0u; k < unique_pages; ++k) if (page_va[k] == page) { pi = k; break; }
        if (pi == unique_pages) {
            page_va[unique_pages] = page;
            page_alias[unique_pages] = FX_ROUTE_ALIAS_PTR(route_aliases_base, unique_pages);
            page_open[unique_pages] = 0u;
            ++unique_pages;
        }
        route_page[i] = (uint16_t)pi;
        route_off[i] = (uint16_t)(site_ptr - page);
        branches[i] = (route->link ? UINT32_C(0x94000000) : UINT32_C(0x14000000)) |
                      ((uint32_t)(delta / 4) & UINT32_C(0x3ffffff));
    }
    if (result == FX_OK && unique_pages) {
        for (size_t i = 0u; i < unique_pages && result == FX_OK; ++i)
            result = FX_MIGRATE_ROUTE_PAGE(page_va[i]);
    }
    if (result == FX_OK) {
        for (size_t k = 0u; k < unique_pages; ++k) {
            result = FX_MAP_ALIAS_BATCH(page_va[k], page_alias[k]);
            if (result != FX_OK) break;
            page_open[k] = 1u;
            ++mapped;
        }
    }
    FX_INVALIDATE_BATCH(mapped != 0u);
    if (result == FX_OK) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            if (*(const volatile uint32_t *)FX_ROUTE_WRITE_PTR(page_alias[route_page[i]], route_off[i]) !=
                fx_card_port_routes[i].before) {
                result = FX_INTEGRITY;
                break;
            }
        }
    }
    int committing = 0;
    if (result == FX_OK) {
        uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
        for (;;) {
            if (g & FX_BOOT_GATE_ABORT) { result = FX_INTERRUPTED; break; }
            if (atomic_compare_exchange_weak_explicit(
                    GATE_W(ctrl_alias), &g, g | FX_BOOT_GATE_COMMITTING,
                    memory_order_acq_rel, memory_order_acquire)) {
                committing = 1;
                break;
            }
        }
    }
    int written = 0;
    if (result == FX_OK && committing) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[route_page[i]], route_off[i]);
            atomic_store_explicit((_Atomic uint32_t *)dst, branches[i], memory_order_relaxed);
            fx_card_boot_clean(dst, 4u);
        }
        fx_card_boot_sync_instructions();
        written = 1;
        if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
            result = FX_INTERRUPTED;
    }
    if (result == FX_OK) {
        int any_unmapped = 0;
        for (size_t k = mapped; k > 0u; --k) {
            size_t idx = k - 1u;
            FxResult cleanup = FX_UNMAP_ALIAS_BATCH(page_alias[idx]);
            if (cleanup == FX_OK) { page_open[idx] = 0u; any_unmapped = 1; }
            else { page_open[idx] = 2u; result = cleanup; break; }
        }
        FX_INVALIDATE_BATCH(any_unmapped || result != FX_OK);
        if (result == FX_OK && (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT))
            result = FX_INTERRUPTED;
    }
    uint32_t finish_bits = 0u;
    if (result != FX_OK && written) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            size_t pi = route_page[i];
            if (page_open[pi] == 0u) {
                if (fx_card_boot_map_alias(page_va[pi], page_alias[pi]) == FX_OK) page_open[pi] = 1u;
            } else if (page_open[pi] == 2u) {
                page_open[pi] = (fx_card_boot_ensure_alias(page_va[pi], page_alias[pi]) == FX_OK) ? 1u : 0u;
            }
            if (page_open[pi] == 1u) {
                uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[pi], route_off[i]);
                atomic_store_explicit((_Atomic uint32_t *)dst, fx_card_port_routes[i].before, memory_order_relaxed);
                fx_card_boot_clean(dst, 4u);
            }
        }
        fx_card_boot_sync_instructions();
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t site_ptr = FX_ROUTE_SITE_PTR(fx_card_port_routes[i].site);
            if (*(const volatile uint32_t *)site_ptr != fx_card_port_routes[i].before)
                finish_bits |= FX_BOOT_GATE_ROLLBACK_FAILED;
        }
    }
    int any_cleanup = 0;
    for (size_t k = mapped; k > 0u; --k) {
        size_t idx = k - 1u;
        if (page_open[idx]) {
            (void)fx_card_boot_unmap_alias(page_alias[idx]);
            page_open[idx] = 0u;
            any_cleanup = 1;
        }
    }
    (void)any_cleanup;
    if (result == FX_OK && committing) {
        atomic_store_explicit(&fx_card_port_phase, 1u, memory_order_release);
        fx_card_boot_sync_instructions();
        finish_bits |= FX_BOOT_GATE_COMMITTED;
    }
    if (committing) gate_finish_commit(ctrl_alias, finish_bits);
    return result;
}

uintptr_t fx_card_port_state_get(void) { return atomic_load_explicit(STATE_R, memory_order_acquire); }
uintptr_t fx_card_port_state_publish(uintptr_t candidate) {
    uintptr_t current = fx_card_port_state_get();
    if (current || !candidate) return current;
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias) != FX_OK) return 0u;
    uintptr_t expected = 0u;
    if (atomic_compare_exchange_strong_explicit(STATE_W(alias), &expected, candidate,
            memory_order_acq_rel, memory_order_acquire))
        return candidate;
    return expected;
}

static _Atomic uint32_t g_shutdown_aborted;
static _Atomic uint32_t g_shutdown_requested;
void fx_card_port_notify_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 1u, memory_order_release);
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u &&
        fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, alias)) {
        uint32_t prev = atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_ABORT, memory_order_acq_rel);
        if (!(prev & FX_BOOT_GATE_ABORT))
            atomic_store_explicit(&g_shutdown_aborted, 1u, memory_order_release);
    }
}
void fx_card_port_cancel_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 0u, memory_order_release);
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (!atomic_exchange_explicit(&g_shutdown_aborted, 0u, memory_order_acq_rel)) return;
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u &&
        fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, alias))
        atomic_fetch_and_explicit(GATE_W(alias), ~(uint32_t)FX_BOOT_GATE_ABORT, memory_order_release);
}
int fx_card_port_boot_aborted(void) {
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return 1;
    if ((atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) != 0u) return 1;
    return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED;
}
int fx_card_port_card_mounted(void) { return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_READY; }
void fx_card_port_wait_boot(void) {
    uint32_t phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
    if (phase == 0u || phase == 2u || phase == 4u) return;
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
    if (atomic_load_explicit(GATE_R, memory_order_acquire) &
        (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED))
        return;
    const uint64_t began = fx_card_boot_clock_ms(0);
    uint64_t last_progress_ms = began;
    uint32_t last_seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
    uint32_t idle_iters = 0u;
    for (uint32_t iter = 0u; iter < 6001u; ++iter) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u) return;
        if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) return;
        if (phase == 1u && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
        uint64_t now = fx_card_boot_clock_ms(0);
        uint32_t seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
        if (seq != last_seq) { last_seq = seq; last_progress_ms = now; idle_iters = 0u; }
        else ++idle_iters;
        if (idle_iters >= 2001u ||
            (now >= last_progress_ms && (now - last_progress_ms) >= 10000u) ||
            (now >= began && (now - began) >= 30000u))
            break;
        if (fx_card_boot_wait_ms(0, 5u) != FX_OK) break;
    }
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias) == FX_OK)
        atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
}
#ifdef FX_PORT_INSTALL_TEST_ATTACH
FxResult fx_card_port_attach(void) {
    uintptr_t alias = FX_ACTIVE_ALIAS();
    FxResult r = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias);
    if (r != FX_OK) return r;
    uint32_t state = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (state & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (state & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    uint32_t prev = atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_ATTACHED, memory_order_acq_rel);
    if (prev & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (prev & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    extern FxResult fx_test_port_attach_hook(void);
    r = fx_test_port_attach_hook();
    if (r == FX_OK) atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_READY, memory_order_release);
    return r;
}
#endif
#endif
