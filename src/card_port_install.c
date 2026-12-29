/* Core-owned Card-Boot route installer, boot-control state bridge, and shutdown barrier.
 * Parameterized at runtime via FxPortInstallSpec (production) or host test macros
 * (FX_PORT_INSTALL_TEST), sharing one unified state machine with zero duplication. */
#include "fenestra_boot_control.h"
#include <stdatomic.h>

enum { FX_VENEER_WORDS = 6u, FX_VENEER_BYTES = 24u };
enum { INST_MOUNT_PENDING = 0, INST_MOUNT_READY = 1, INST_MOUNT_FAILED = 2 };

#ifndef FX_PORT_INSTALL_TEST
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"

extern FxResult fxi_card_port_xip_swap_mmu_page_spec(const FxPortInstallSpec *spec, uintptr_t page);
extern FxResult fx_port_card_port_attach(void);

#define INST_FN(addr, type) ((type)(uintptr_t)(addr))
#define PHYS_MASK UINT64_C(0x0000fffffffff000)

static const FxPortInstallSpec *active_install_spec(void) {
    const FxPortServicesV4 *svc = fx_core_services();
    return svc ? svc->install : 0;
}

#if defined(__aarch64__)
static uint64_t inst_irq_save(void) { uint64_t d; __asm__ volatile("mrs %0,daif; msr daifset,#3" : "=r"(d) :: "memory"); return d; }
static void inst_irq_restore(uint64_t d) { __asm__ volatile("msr daif,%0" :: "r"(d) : "memory"); }
static void op_clean(uintptr_t alias, uint32_t bytes) {
    uint64_t ctr;
    __asm__ volatile("mrs %0,ctr_el0" : "=r"(ctr));
    uintptr_t line = (uintptr_t)4u << ((ctr >> 16u) & 15u);
    uintptr_t end = alias + bytes;
    for (uintptr_t p = alias & ~(line - 1u); p < end; p += line)
        __asm__ volatile("dc cvau,%0" :: "r"(p) : "memory");
}
static void op_sync_icache(void) { __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb" ::: "memory"); }
static void op_sync_icache_page(uintptr_t page) {
    uint64_t ctr; __asm__ volatile("mrs %0,ctr_el0" : "=r"(ctr));
    uintptr_t line = (uintptr_t)4u << (ctr & 15u), end = page + FX_BOOT_PAGE;
    __asm__ volatile("dsb ish" ::: "memory");
    for (uintptr_t p = page; p < end; p += line) __asm__ volatile("ic ivau,%0" :: "r"(p) : "memory");
    __asm__ volatile("dsb ish; isb" ::: "memory");
}
static uint64_t op_clock_ms(const FxPortInstallSpec *spec) {
    (void)spec;
    uint64_t ticks, frequency;
    __asm__ volatile("isb; mrs %0,cntpct_el0; mrs %1,cntfrq_el0" : "=&r"(ticks), "=r"(frequency));
    if (!frequency || frequency > UINT64_MAX / 1000u) return 0u;
    return (ticks / frequency) * 1000u + ((ticks % frequency) * 1000u) / frequency;
}
#else
static uint64_t inst_irq_save(void) { return 0u; }
static void inst_irq_restore(uint64_t d) { (void)d; }
static void op_clean(uintptr_t alias, uint32_t bytes) { (void)alias; (void)bytes; }
static void op_sync_icache(void) {}
static void op_sync_icache_page(uintptr_t page) { (void)page; }
static uint64_t op_clock_ms(const FxPortInstallSpec *spec) { (void)spec; return 0u; }
#endif

static void *op_alloc(const FxPortInstallSpec *s, uint32_t n) { return (s && s->heap_allocate) ? INST_FN(s->heap_allocate, void *(*)(uint32_t, uint32_t))(n, 0u) : 0; }
static void op_free(const FxPortInstallSpec *s, void *p) { if (p && s && s->heap_release) INST_FN(s->heap_release, void (*)(void *))(p); }
static FxResult op_wait_ms(const FxPortInstallSpec *s, uint32_t t) { return (!s || !s->task_delay) ? FX_IO : (INST_FN(s->task_delay, int32_t (*)(uint32_t))(t) ? FX_IO : FX_OK); }
static void op_invalidate_tlb(const FxPortInstallSpec *s) { if (s && s->invalidate_all) INST_FN(s->invalidate_all, void (*)(void))(); }
static uint64_t inst_probe_ddr_pa(const FxPortInstallSpec *spec, uintptr_t va, uint64_t access) {
    uint64_t r = fx_translation_probe(va, access), pa = r & PHYS_MASK;
    return (!(r & 1u) && pa >= spec->ddr_min && pa < spec->ddr_max) ? pa : 0u;
}
static uintptr_t op_active_alias(const FxPortInstallSpec *spec) {
    if (spec->control_address && spec->alias_slot_address &&
        inst_probe_ddr_pa(spec, spec->control_address, FX_TRANSLATE_EL1_READ) != 0u) {
        uint64_t stored = atomic_load_explicit((const _Atomic uint64_t *)spec->alias_slot_address, memory_order_acquire);
        if (stored && !(stored & (FX_BOOT_PAGE - 1u))) return (uintptr_t)stored;
    }
    return spec->alias_address;
}
static int op_alias_live(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return 0;
    uint64_t src = inst_probe_ddr_pa(spec, address, FX_TRANSLATE_EL1_READ);
    return src && src == inst_probe_ddr_pa(spec, alias, FX_TRANSLATE_EL1_WRITE);
}
static int op_mount_state(const FxPortInstallSpec *spec) {
    if (!spec || !spec->drive_index || !spec->drive_status) return INST_MOUNT_PENDING;
    const char dspec[3] = {spec->boot_drive ? (char)spec->boot_drive : 'A', ':', '\0'};
    uint32_t drive = INST_FN(spec->drive_index, uint32_t (*)(const char *))(dspec);
    uint32_t max_idx = spec->max_drive_index ? spec->max_drive_index : 7u;
    if ((drive & UINT32_C(0x80000000)) || drive > max_idx) return INST_MOUNT_PENDING;
    uint32_t status = INST_FN(spec->drive_status, uint32_t (*)(uint32_t))(drive);
    if (status == 0u) return INST_MOUNT_READY;
    uint32_t d = status - UINT32_C(0x80001002);
    return (d == 0u || d == 1u || d == 3u) ? INST_MOUNT_PENDING : INST_MOUNT_FAILED;
}

enum { INST_MMU_ATTR = 0u, INST_MMU_MAP = 1u, INST_MMU_UNMAP = 2u, INST_MMU_PROTECT = 3u };

static int32_t inst_ctx_op_one(const FxPortInstallSpec *spec, uint32_t op, FxNativeMmuContext *src,
                               uintptr_t root, uintptr_t va, uint64_t len, uint64_t pa,
                               uint32_t a, uint32_t *attr_io) {
    FxNativeMmuContext view = *src;
    uint32_t before[5];
    for (uint32_t k = 0u; k < 5u; ++k)
        before[k] = __atomic_load_n((const uint32_t *)(const void *)&src->allocated[k * 4u], __ATOMIC_RELAXED);
    view.root = root; view.private_roots = 0u; view.pages = fx_native_mmu_view_pages(src);
    uint32_t mode = a & UINT32_C(0x9fffffff);
    if (op == INST_MMU_PROTECT && (mode & 0x20u)) {
        if (mode & 4u) mode &= ~0x20u; else if (mode & 8u) mode &= ~8u;
    }
    int32_t st = -1;
    if (op == INST_MMU_ATTR)
        st = INST_FN(spec->ctx_attributes, int32_t (*)(void *, uint64_t, uint32_t *, int32_t))(&view, va, attr_io, -1);
    else if (op == INST_MMU_MAP)
        st = INST_FN(spec->ctx_map, int32_t (*)(void *, uint64_t, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))(&view, va, len, pa, mode, (a >> 30u) & 1u, -1);
    else if (op == INST_MMU_UNMAP)
        st = INST_FN(spec->ctx_unmap, int32_t (*)(void *, uint64_t, uint64_t, uint32_t, int32_t))(&view, va, len, 1u, -1);
    else
        st = INST_FN(spec->ctx_protect, int32_t (*)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))(&view, va, len, mode, 0u, -1);
    if (op != INST_MMU_ATTR && !(spec->phase_word && atomic_load_explicit(spec->phase_word, memory_order_acquire))) {
        for (uint32_t k = 0u; k < 5u; ++k) {
            uint32_t after = __atomic_load_n((const uint32_t *)(const void *)&view.allocated[k * 4u], __ATOMIC_RELAXED);
            uint32_t added = after & ~before[k];
            if (added) __atomic_fetch_or((uint32_t *)(void *)&src->allocated[k * 4u], added, __ATOMIC_RELEASE);
        }
    }
    return st;
}

static int32_t inst_mmu_op(const FxPortInstallSpec *spec, uint32_t op, uintptr_t va,
                           uint64_t len, uint64_t pa, uint32_t a, uint32_t *attr_io) {
    FxNativeMmuContext *src = (FxNativeMmuContext *)spec->mmu_context;
    if (!src || !src->root || (src->root & (FX_BOOT_PAGE - 1u))) return -1;
    uintptr_t roots[4] = {src->root};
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
    uint32_t n = (op == INST_MMU_ATTR) ? 1u : count, prev_attrs[4] = {0};
    if (has_ctx && op == INST_MMU_PROTECT && n > 1u) {
        for (uint32_t i = 0u; i < n; ++i)
            if (inst_ctx_op_one(spec, INST_MMU_ATTR, src, roots[i], va, 0u, 0u, 0u, &prev_attrs[i])) return -1;
    }
    int32_t err = 0;
    for (uint32_t i = 0u; i < n; ++i) {
        int32_t st = -1;
        if (has_ctx) st = inst_ctx_op_one(spec, op, src, roots[i], va, len, pa, a, attr_io);
        else if (count == 1u) {
            if (op == INST_MMU_ATTR && spec->boot_attributes) st = INST_FN(spec->boot_attributes, int32_t (*)(uintptr_t, uint32_t *))(va, attr_io);
            else if (op == INST_MMU_MAP && spec->boot_map) st = INST_FN(spec->boot_map, int32_t (*)(uintptr_t, uint64_t, uint64_t, uint32_t))(va, len, pa, a);
            else if (op == INST_MMU_UNMAP && spec->boot_unmap) st = INST_FN(spec->boot_unmap, int32_t (*)(uintptr_t, uint64_t))(va, len);
        }
        if (!st) continue;
        if (op == INST_MMU_UNMAP) { if (!err) err = st; continue; }
        if (has_ctx) {
            for (uint32_t rb = i; rb > 0u; --rb) {
                int32_t rbs = inst_ctx_op_one(spec, op == INST_MMU_MAP ? INST_MMU_UNMAP : INST_MMU_PROTECT,
                    src, roots[rb - 1u], va, len, 0u, op == INST_MMU_MAP ? 0u : prev_attrs[rb - 1u], 0);
                if (rbs) st = rbs;
            }
        }
        return st;
    }
    return err;
}

static FxResult op_map_alias_raw(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    uint64_t physical = inst_probe_ddr_pa(spec, address, FX_TRANSLATE_EL1_READ);
    if (!physical || !(fx_translation_probe(address, FX_TRANSLATE_EL1_WRITE) & 1u)) return FX_CAPABILITY;
    if (!(fx_translation_probe(alias, FX_TRANSLATE_EL1_READ) & 1u)) return FX_BUSY;
    uint32_t attr = 0u;
    if (inst_mmu_op(spec, INST_MMU_ATTR, address, 0u, 0u, 0u, &attr)) return FX_CAPABILITY;
    return inst_mmu_op(spec, INST_MMU_MAP, alias, FX_BOOT_PAGE, physical, attr & ~3u, 0) ? FX_IO : FX_OK;
}
static FxResult op_unmap_alias_raw(const FxPortInstallSpec *spec, uintptr_t alias) { return inst_mmu_op(spec, INST_MMU_UNMAP, alias, FX_BOOT_PAGE, 0u, 0u, 0) ? FX_CLOSE : FX_OK; }
static FxResult op_unmap_alias(const FxPortInstallSpec *spec, uintptr_t alias) { FxResult r = op_unmap_alias_raw(spec, alias); op_invalidate_tlb(spec); return r; }
static FxResult op_map_alias(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    FxResult r = op_map_alias_raw(spec, address, alias);
    if (r != FX_OK) return r;
    op_invalidate_tlb(spec);
    if (op_alias_live(spec, address, alias)) return FX_OK;
    return op_unmap_alias(spec, alias) != FX_OK ? FX_CLOSE : FX_CAPABILITY;
}
static FxResult op_ensure_alias(const FxPortInstallSpec *spec, uintptr_t address, uintptr_t alias) {
    if ((address | alias) & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    if (op_alias_live(spec, address, alias)) return FX_OK;
    FxResult r = op_map_alias(spec, address, alias);
    return (r == FX_BUSY && op_alias_live(spec, address, alias)) ? FX_OK : r;
}
static int op_is_mmu_prim_page(const FxPortInstallSpec *spec, uintptr_t page) {
    const uintptr_t p[6] = {spec->boot_unmap, spec->boot_map, spec->invalidate_all,
                            spec->ctx_map, spec->ctx_unmap, spec->ctx_protect};
    for (size_t g = 0u; g < 6u; ++g) if (p[g] && (p[g] & ~(uintptr_t)(FX_BOOT_PAGE - 1u)) == page) return 1;
    return 0;
}
static FxResult op_remap_xip_irq(const FxPortInstallSpec *spec, uintptr_t page, uint64_t pa, uint32_t attr,
                                 uint64_t fb_pa, uint32_t fb_attr, int has_fb, int *release_safe) {
    uint64_t daif = inst_irq_save();
    FxResult res = FX_IO;
    if (!inst_mmu_op(spec, INST_MMU_UNMAP, page, FX_BOOT_PAGE, 0u, 0u, 0)) {
        op_invalidate_tlb(spec);
        if (!inst_mmu_op(spec, INST_MMU_MAP, page, FX_BOOT_PAGE, pa, attr, 0)) res = FX_OK;
        else if (has_fb && inst_mmu_op(spec, INST_MMU_MAP, page, FX_BOOT_PAGE, fb_pa, fb_attr, 0) != 0) *release_safe = 0;
        op_invalidate_tlb(spec);
        op_sync_icache_page(page);
    }
    inst_irq_restore(daif);
    return res;
}
#define OP_HAS_XIP_SLAB 1
#define OP_ROUTE_SITE_PTR(site) ((uintptr_t)(site))
#define OP_ROUTE_ALIAS_BASE(ctrl_al) ((ctrl_al) + UINT32_C(0x10000))
#define OP_ROUTE_ALIAS_PTR(base, idx) ((base) + (idx) * FX_BOOT_PAGE)
#define OP_ROUTE_WRITE_PTR(al, off) ((al) + (off))
#define OP_REQUIRE_BOOT_COPY 1
#define OP_ATTACH_HOOK() fx_port_card_port_attach()
#define OP_ENABLE_ATTACH 1
#else
/* Host unit-test adapter (FX_PORT_INSTALL_TEST) driving the EXACT production state machine. */
typedef struct { uint64_t gate; uint32_t site, before, link, reserved; } FxPortRoute;
#include "card_port_install_test_defs.h"
#define FX_PORT_MAX_ROUTES 256u
typedef struct { const FxPortRoute *routes; uint32_t route_count; _Atomic uint32_t *phase_word; uintptr_t control_address, progress_address; } FxPortInstallSpec;
extern _Atomic uint32_t fx_card_port_phase;
static const FxPortInstallSpec *active_install_spec(void) {
    static FxPortInstallSpec s;
    s = (FxPortInstallSpec){fx_card_port_routes, ROUTE_COUNT, &fx_card_port_phase,
                            (uintptr_t)FX_BOOT_CONTROL_ADDRESS, (uintptr_t)FX_BOOT_PROGRESS_ADDRESS};
    return &s;
}
static uintptr_t op_active_alias(const FxPortInstallSpec *spec) {
    (void)spec;
#ifdef FX_ACTIVE_ALIAS
    return FX_ACTIVE_ALIAS();
#else
    return (uintptr_t)FX_BOOT_ALIAS_ADDRESS;
#endif
}
static int op_alias_live(const FxPortInstallSpec *s, uintptr_t a, uintptr_t b) { (void)s; return fx_card_boot_alias_live(a, b); }
static FxResult op_ensure_alias(const FxPortInstallSpec *s, uintptr_t a, uintptr_t b) { (void)s; return fx_card_boot_ensure_alias(a, b); }
static FxResult op_map_alias(const FxPortInstallSpec *s, uintptr_t a, uintptr_t b) { (void)s; return fx_card_boot_map_alias(a, b); }
static FxResult op_map_alias_raw(const FxPortInstallSpec *s, uintptr_t a, uintptr_t b) { (void)s; return fx_card_boot_map_alias(a, b); }
static FxResult op_unmap_alias_raw(const FxPortInstallSpec *s, uintptr_t a) { (void)s; return fx_card_boot_unmap_alias(a); }
static void op_invalidate_tlb(const FxPortInstallSpec *s) { (void)s; }
#define OP_HAS_XIP_SLAB 0
static void op_clean(uintptr_t a, uint32_t n) { fx_card_boot_clean(a, n); }
static void op_sync_icache(void) { fx_card_boot_sync_instructions(); }
static uint64_t op_clock_ms(const FxPortInstallSpec *s) { (void)s; return fx_card_boot_clock_ms(0); }
static FxResult op_wait_ms(const FxPortInstallSpec *s, uint32_t ms) { (void)s; return fx_card_boot_wait_ms(0, ms); }
static int op_mount_state(const FxPortInstallSpec *s) {
    (void)s; FxCardMountState st = fx_card_boot_mount_state(0);
    return st == FX_CARD_MOUNT_READY ? INST_MOUNT_READY : (st == FX_CARD_MOUNT_FAILED ? INST_MOUNT_FAILED : INST_MOUNT_PENDING);
}
#define OP_ROUTE_SITE_PTR(site) FX_ROUTE_SITE_PTR(site)
#ifdef FX_ROUTE_ALIASES_BASE
#define OP_ROUTE_ALIAS_BASE(ctrl_al) FX_ROUTE_ALIASES_BASE(ctrl_al)
#else
#define OP_ROUTE_ALIAS_BASE(ctrl_al) ((void)(ctrl_al), FX_ROUTE_ALIASES_ADDR)
#endif
#define OP_ROUTE_ALIAS_PTR(base, idx) FX_ROUTE_ALIAS_PTR((base), (idx))
#define OP_ROUTE_WRITE_PTR(al, off) FX_ROUTE_WRITE_PTR((al), (off))
#define OP_REQUIRE_BOOT_COPY 0
#ifdef FX_PORT_INSTALL_TEST_ATTACH
extern FxResult fx_test_port_attach_hook(void);
#define OP_ATTACH_HOOK() fx_test_port_attach_hook()
#define OP_ENABLE_ATTACH 1
#else
#define OP_ENABLE_ATTACH 0
#endif
#endif

typedef struct {
    uintptr_t page_va[FX_PORT_MAX_ROUTES], page_alias[FX_PORT_MAX_ROUTES];
    uint64_t page_orig_pa[FX_PORT_MAX_ROUTES], slab_pas[FX_PORT_MAX_ROUTES];
    uint32_t page_orig_attr[FX_PORT_MAX_ROUTES], slab_attrs[FX_PORT_MAX_ROUTES];
    uint8_t page_open[FX_PORT_MAX_ROUTES], page_xip[FX_PORT_MAX_ROUTES];
    uint16_t route_page[FX_PORT_MAX_ROUTES], route_off[FX_PORT_MAX_ROUTES], migrated_idx[FX_PORT_MAX_ROUTES];
    uint32_t branches[FX_PORT_MAX_ROUTES];
    uint32_t veneers[FX_PORT_MAX_ROUTES * FX_VENEER_WORDS];
} FxInstallScratch;

static FxInstallScratch *alloc_scratch(const FxPortInstallSpec *spec) {
#ifdef FX_PORT_INSTALL_TEST
    (void)spec; static FxInstallScratch test_scratch; return &test_scratch;
#else
    return (FxInstallScratch *)op_alloc(spec, (uint32_t)sizeof(FxInstallScratch));
#endif
}
static void free_scratch(const FxPortInstallSpec *spec, FxInstallScratch *sc) {
#ifdef FX_PORT_INSTALL_TEST
    (void)spec; (void)sc;
#else
    op_free(spec, sc);
#endif
}

static void gate_finish_commit(const FxPortInstallSpec *spec, uintptr_t alias, uint32_t set_bits) {
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(alias + 4u);
    uint32_t g = atomic_load_explicit(gate_r, memory_order_acquire);
    while (!atomic_compare_exchange_weak_explicit(
        gate_w, &g, (g & ~(uint32_t)FX_BOOT_GATE_COMMITTING) | set_bits,
        memory_order_acq_rel, memory_order_acquire)) {}
}

static FxResult inst_build_veneers(const FxPortInstallSpec *spec, const FxCardPayloadBoot *boot, FxInstallScratch *sc) {
    const uint32_t veneer_bytes = (uint32_t)(spec->route_count * FX_VENEER_BYTES);
    if (veneer_bytes > boot->capacity) return FX_BOUNDS;
    for (size_t i = 0u; i < spec->route_count; ++i) {
        uint64_t target = spec->routes[i].gate;
        if (!target || (target & 3u)) return FX_INTEGRITY;
        uint32_t *v = &sc->veneers[i * FX_VENEER_WORDS];
        v[0] = UINT32_C(0xa9bf47f0); v[1] = UINT32_C(0x58000070);
        v[2] = UINT32_C(0xd61f0200); v[3] = UINT32_C(0xd503201f);
        v[4] = (uint32_t)(target & UINT32_C(0xffffffff));
        v[5] = (uint32_t)(target >> 32);
    }
    return boot->copy(0u, sc->veneers, veneer_bytes);
}

static FxResult inst_collect_routes(const FxPortInstallSpec *spec, FxInstallScratch *sc,
                                    uintptr_t ctrl_alias, uintptr_t veneer_base, int use_veneers,
                                    size_t *unique_out) {
    size_t unique_pages = 0u;
    const uintptr_t aliases_base = OP_ROUTE_ALIAS_BASE(ctrl_alias);
    for (size_t i = 0u; i < spec->route_count; ++i) {
        const FxPortRoute *route = &spec->routes[i];
        uintptr_t site_ptr = OP_ROUTE_SITE_PTR(route->site);
        uintptr_t page = site_ptr & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        int64_t dest = use_veneers ? (int64_t)(veneer_base + i * FX_VENEER_BYTES) : (int64_t)route->gate;
        int64_t delta = dest - (int64_t)route->site;
        if ((delta & 3) || delta < -(INT64_C(1) << 27) || delta >= (INT64_C(1) << 27) ||
            *(const volatile uint32_t *)site_ptr != route->before)
            return FX_INTEGRITY;
        size_t pi = unique_pages;
        for (size_t k = 0u; k < unique_pages; ++k) if (sc->page_va[k] == page) { pi = k; break; }
        if (pi == unique_pages) {
            sc->page_va[unique_pages] = page;
            sc->page_alias[unique_pages] = OP_ROUTE_ALIAS_PTR(aliases_base, unique_pages);
            sc->page_open[unique_pages] = 0u;
            ++unique_pages;
        }
        sc->route_page[i] = (uint16_t)pi;
        sc->route_off[i] = (uint16_t)(site_ptr - page);
        sc->branches[i] = (route->link ? UINT32_C(0x94000000) : UINT32_C(0x14000000)) |
                          ((uint32_t)(delta / 4) & UINT32_C(0x3ffffff));
    }
    *unique_out = unique_pages;
    return FX_OK;
}

#if OP_HAS_XIP_SLAB
static FxResult inst_migrate_xip_pages(const FxPortInstallSpec *spec, FxInstallScratch *sc, size_t unique_pages) {
    size_t xip_need = 0u;
    for (size_t i = 0u; i < unique_pages; ++i) {
        uintptr_t page = sc->page_va[i];
        sc->page_xip[i] = 0u;
        if (page & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
        if (inst_probe_ddr_pa(spec, page, FX_TRANSLATE_EL1_READ)) continue;
        sc->page_xip[i] = op_is_mmu_prim_page(spec, page) ? 2u : 1u;
        if (sc->page_xip[i] == 1u) ++xip_need;
    }
    void *slab_raw = 0; uintptr_t slab_base = 0u;
    if (xip_need > 0u) {
        slab_raw = op_alloc(spec, (uint32_t)xip_need * FX_BOOT_PAGE + (FX_BOOT_PAGE - 1u));
        if (!slab_raw) return FX_BUDGET;
        slab_base = ((uintptr_t)slab_raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        for (size_t s = 0u; s < xip_need; ++s) {
            uintptr_t ddr = slab_base + s * FX_BOOT_PAGE;
            sc->slab_pas[s] = inst_probe_ddr_pa(spec, ddr, FX_TRANSLATE_EL1_WRITE);
            if (!sc->slab_pas[s] || inst_mmu_op(spec, INST_MMU_ATTR, ddr, 0u, 0u, 0u, &sc->slab_attrs[s])) {
                op_free(spec, slab_raw); return FX_CAPABILITY;
            }
        }
    }
    FxResult result = FX_OK; size_t slot = 0u, migrated_cnt = 0u; int release_safe = 1;
    for (size_t i = 0u; i < unique_pages && result == FX_OK; ++i) {
        uintptr_t page = sc->page_va[i];
        if (sc->page_xip[i] == 2u) { result = fxi_card_port_xip_swap_mmu_page_spec(spec, page); continue; }
        if (sc->page_xip[i] != 1u) continue;
        uint64_t orig_par = fx_translation_probe(page, FX_TRANSLATE_EL1_READ); uint32_t orig_attr = 0u;
        if ((orig_par & 1u) || inst_mmu_op(spec, INST_MMU_ATTR, page, 0u, 0u, 0u, &orig_attr)) { result = FX_CAPABILITY; break; }
        uint64_t orig_pa = orig_par & PHYS_MASK; uintptr_t ddr = slab_base + slot * FX_BOOT_PAGE;
        memcpy((void *)ddr, (const void *)page, FX_BOOT_PAGE); op_clean(ddr, FX_BOOT_PAGE);
        result = op_remap_xip_irq(spec, page, sc->slab_pas[slot], (sc->slab_attrs[slot] & ~3u) | 3u, orig_pa, orig_attr, 1, &release_safe);
        ++slot;
        if (result == FX_OK) { sc->page_orig_pa[i] = orig_pa; sc->page_orig_attr[i] = orig_attr; sc->migrated_idx[migrated_cnt++] = (uint16_t)i; }
    }
    if (result != FX_OK && slab_raw) {
        for (size_t m = migrated_cnt; m > 0u; --m) {
            size_t idx = sc->migrated_idx[m - 1u];
            if (op_remap_xip_irq(spec, sc->page_va[idx], sc->page_orig_pa[idx], sc->page_orig_attr[idx], 0u, 0u, 0, &release_safe) != FX_OK) release_safe = 0;
        }
        if (release_safe) op_free(spec, slab_raw);
    }
    return result;
}
#endif

static FxResult inst_map_and_verify(const FxPortInstallSpec *spec, FxInstallScratch *sc,
                                    size_t unique_pages, size_t *mapped_out) {
    FxResult result = FX_OK;
#if OP_HAS_XIP_SLAB
    result = inst_migrate_xip_pages(spec, sc, unique_pages);
#endif
    size_t mapped = 0u;
    for (size_t k = 0u; result == FX_OK && k < unique_pages; ++k) {
        result = op_map_alias_raw(spec, sc->page_va[k], sc->page_alias[k]);
        if (result == FX_OK) { sc->page_open[k] = 1u; ++mapped; }
    }
    if (mapped) op_invalidate_tlb(spec);
    for (size_t i = 0u; result == FX_OK && i < spec->route_count; ++i) {
        if (*(const volatile uint32_t *)OP_ROUTE_WRITE_PTR(sc->page_alias[sc->route_page[i]], sc->route_off[i]) !=
            spec->routes[i].before)
            result = FX_INTEGRITY;
    }
    *mapped_out = mapped;
    return result;
}

static uint32_t inst_rollback(const FxPortInstallSpec *spec, FxInstallScratch *sc) {
    for (size_t i = 0u; i < spec->route_count; ++i) {
        size_t pi = sc->route_page[i];
        if (sc->page_open[pi] == 0u) {
            if (op_map_alias(spec, sc->page_va[pi], sc->page_alias[pi]) == FX_OK) sc->page_open[pi] = 1u;
        } else if (sc->page_open[pi] == 2u) {
            sc->page_open[pi] = (op_ensure_alias(spec, sc->page_va[pi], sc->page_alias[pi]) == FX_OK) ? 1u : 0u;
        }
        if (sc->page_open[pi] == 1u) {
            uintptr_t dst = OP_ROUTE_WRITE_PTR(sc->page_alias[pi], sc->route_off[i]);
            atomic_store_explicit((_Atomic uint32_t *)dst, spec->routes[i].before, memory_order_relaxed);
            op_clean(dst, 4u);
        }
    }
    op_sync_icache();
    uint32_t bits = 0u;
    for (size_t i = 0u; i < spec->route_count; ++i)
        if (*(const volatile uint32_t *)OP_ROUTE_SITE_PTR(spec->routes[i].site) != spec->routes[i].before)
            bits |= FX_BOOT_GATE_ROLLBACK_FAILED;
    return bits;
}

static FxResult inst_commit_phase(const FxPortInstallSpec *spec, FxInstallScratch *sc,
                                  uintptr_t ctrl_alias, size_t mapped, int *committing_out, int *written_out) {
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(ctrl_alias + 4u);
    uint32_t g = atomic_load_explicit(gate_r, memory_order_acquire);
    for (;;) {
        if (g & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
        if (atomic_compare_exchange_weak_explicit(gate_w, &g, g | FX_BOOT_GATE_COMMITTING,
                memory_order_acq_rel, memory_order_acquire)) { *committing_out = 1; break; }
    }
    for (size_t i = 0u; i < spec->route_count; ++i) {
        uintptr_t dst = OP_ROUTE_WRITE_PTR(sc->page_alias[sc->route_page[i]], sc->route_off[i]);
        atomic_store_explicit((_Atomic uint32_t *)dst, sc->branches[i], memory_order_relaxed);
        op_clean(dst, 4u);
    }
    op_sync_icache();
    *written_out = 1;
    if (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    int any_unmapped = 0;
    FxResult result = FX_OK;
    for (size_t k = mapped; k > 0u; --k) {
        size_t idx = k - 1u;
        FxResult cleanup = op_unmap_alias_raw(spec, sc->page_alias[idx]);
        if (cleanup == FX_OK) { sc->page_open[idx] = 0u; any_unmapped = 1; }
        else { sc->page_open[idx] = 2u; result = cleanup; break; }
    }
    if (any_unmapped || result != FX_OK) op_invalidate_tlb(spec);
    if (result == FX_OK && (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT))
        return FX_INTERRUPTED;
    return result;
}

FxResult fx_card_port_install(const FxCardPayloadBoot *boot) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->routes || !spec->route_count || spec->route_count > FX_PORT_MAX_ROUTES ||
        !spec->phase_word || !spec->control_address)
        return FX_ARGUMENT;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    if (atomic_load_explicit(gate_r, memory_order_acquire) & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (atomic_load_explicit(spec->phase_word, memory_order_acquire)) return FX_STATE;
    const uintptr_t ctrl_alias = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address)
        ? (uintptr_t)boot->alias_address : op_active_alias(spec);
    FxResult result = op_ensure_alias(spec, spec->control_address, ctrl_alias);
    if (result != FX_OK) return result;
    const int use_veneers = (boot && boot->copy != 0);
    if (OP_REQUIRE_BOOT_COPY && !use_veneers) return FX_ARGUMENT;
    const uintptr_t veneer_base = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->arena_address)
        ? (uintptr_t)boot->arena_address : (uintptr_t)FX_CARD_PAYLOAD_ADDRESS;
    FxInstallScratch *sc = alloc_scratch(spec);
    if (!sc) return FX_BUDGET;
    size_t unique_pages = 0u, mapped = 0u;
    int committing = 0, written = 0;
    if (use_veneers) result = inst_build_veneers(spec, boot, sc);
    if (result == FX_OK) result = inst_collect_routes(spec, sc, ctrl_alias, veneer_base, use_veneers, &unique_pages);
    if (result == FX_OK) result = inst_map_and_verify(spec, sc, unique_pages, &mapped);
    if (result == FX_OK) result = inst_commit_phase(spec, sc, ctrl_alias, mapped, &committing, &written);
    uint32_t finish_bits = (result != FX_OK && written) ? inst_rollback(spec, sc) : 0u;
    int any_cleanup = 0;
    for (size_t k = mapped; k > 0u; --k) {
        if (sc->page_open[k - 1u]) {
            (void)op_unmap_alias_raw(spec, sc->page_alias[k - 1u]);
            sc->page_open[k - 1u] = 0u; any_cleanup = 1;
        }
    }
    if (any_cleanup) op_invalidate_tlb(spec);
    if (result == FX_OK && committing) {
        atomic_store_explicit(spec->phase_word, 1u, memory_order_release);
        op_sync_icache();
        finish_bits |= FX_BOOT_GATE_COMMITTED;
    }
    if (committing) gate_finish_commit(spec, ctrl_alias, finish_bits);
    free_scratch(spec, sc);
    return result;
}

uintptr_t fx_card_port_state_get(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    return (spec && spec->control_address) ? atomic_load_explicit((const _Atomic uintptr_t *)(spec->control_address + 8u), memory_order_acquire) : 0u;
}
uintptr_t fx_card_port_state_publish(uintptr_t candidate) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return 0u;
    uintptr_t current = fx_card_port_state_get();
    if (current || !candidate) return current;
    uintptr_t alias = op_active_alias(spec), expected = 0u;
    if (op_ensure_alias(spec, spec->control_address, alias) != FX_OK) return 0u;
    return atomic_compare_exchange_strong_explicit((_Atomic uintptr_t *)(alias + 8u), &expected, candidate, memory_order_acq_rel, memory_order_acquire) ? candidate : expected;
}
static _Atomic uint32_t g_shutdown_aborted, g_shutdown_requested;
void fx_card_port_notify_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 1u, memory_order_release);
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return;
    uintptr_t alias = op_active_alias(spec);
    if (atomic_load_explicit((const _Atomic uint32_t *)spec->control_address, memory_order_acquire) && op_alias_live(spec, spec->control_address, alias)) {
        if (!(atomic_fetch_or_explicit((_Atomic uint32_t *)(alias + 4u), FX_BOOT_GATE_ABORT, memory_order_acq_rel) & FX_BOOT_GATE_ABORT))
            atomic_store_explicit(&g_shutdown_aborted, 1u, memory_order_release);
    }
}
void fx_card_port_cancel_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 0u, memory_order_release);
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address || !atomic_exchange_explicit(&g_shutdown_aborted, 0u, memory_order_acq_rel)) return;
    uintptr_t alias = op_active_alias(spec);
    if (atomic_load_explicit((const _Atomic uint32_t *)spec->control_address, memory_order_acquire) && op_alias_live(spec, spec->control_address, alias))
        atomic_fetch_and_explicit((_Atomic uint32_t *)(alias + 4u), ~(uint32_t)FX_BOOT_GATE_ABORT, memory_order_release);
}
int fx_card_port_boot_aborted(void) {
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire)) return 1;
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return 0;
    if (atomic_load_explicit((const _Atomic uint32_t *)(spec->control_address + 4u), memory_order_acquire) & FX_BOOT_GATE_ABORT) return 1;
    return op_mount_state(spec) == INST_MOUNT_FAILED;
}
int fx_card_port_card_mounted(void) { const FxPortInstallSpec *spec = active_install_spec(); return spec ? (op_mount_state(spec) == INST_MOUNT_READY) : 0; }

void fx_card_port_wait_boot(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return;
    const _Atomic uint32_t *phase_r = (const _Atomic uint32_t *)spec->control_address;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    const _Atomic uint32_t *progress_r = (const _Atomic uint32_t *)(spec->progress_address ? spec->progress_address : (spec->control_address + 36u));
    uint32_t phase = atomic_load_explicit(phase_r, memory_order_acquire);
    if (phase == 0u || phase == 2u || phase == 4u || atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) ||
        (atomic_load_explicit(gate_r, memory_order_acquire) & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)))
        return;
    const uint64_t began = op_clock_ms(spec);
    uint64_t last_progress_ms = began;
    uint32_t last_seq = atomic_load_explicit(progress_r, memory_order_acquire), idle_iters = 0u;
    for (uint32_t iter = 0u; iter < 6001u; ++iter) {
        phase = atomic_load_explicit(phase_r, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u || atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) ||
            (atomic_load_explicit(gate_r, memory_order_acquire) & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) ||
            (phase == 1u && op_mount_state(spec) == INST_MOUNT_FAILED))
            return;
        uint64_t now = op_clock_ms(spec);
        uint32_t seq = atomic_load_explicit(progress_r, memory_order_acquire);
        if (seq != last_seq) { last_seq = seq; last_progress_ms = now; idle_iters = 0u; } else ++idle_iters;
        if (idle_iters >= 2001u || (now >= last_progress_ms && (now - last_progress_ms) >= 10000u) ||
            (now >= began && (now - began) >= 30000u))
            break;
        if (op_wait_ms(spec, 5u) != FX_OK) break;
    }
    uintptr_t alias = op_active_alias(spec);
    if (op_ensure_alias(spec, spec->control_address, alias) == FX_OK)
        atomic_fetch_or_explicit((_Atomic uint32_t *)(alias + 4u), FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
}

#if OP_ENABLE_ATTACH
FxResult fx_card_port_attach(void) {
    const FxPortInstallSpec *spec = active_install_spec();
    if (!spec || !spec->control_address) return FX_STATE;
    uintptr_t alias = op_active_alias(spec);
    FxResult r = op_ensure_alias(spec, spec->control_address, alias);
    if (r != FX_OK) return r;
    const _Atomic uint32_t *gate_r = (const _Atomic uint32_t *)(spec->control_address + 4u);
    _Atomic uint32_t *gate_w = (_Atomic uint32_t *)(alias + 4u);
    uint32_t state = atomic_load_explicit(gate_r, memory_order_acquire);
    if (state & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (state & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    uint32_t prev = atomic_fetch_or_explicit(gate_w, FX_BOOT_GATE_ATTACHED, memory_order_acq_rel);
    if (prev & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (prev & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    r = OP_ATTACH_HOOK();
    if (r == FX_OK) atomic_fetch_or_explicit(gate_w, FX_BOOT_GATE_READY, memory_order_release);
    return r;
}
#endif
