#include "fenestra_exec.h"
#include "fenestra_memory.h"

static int geometry(uint64_t va, uint64_t pa, uint32_t capacity) {
    return capacity != 0u && capacity <= FX_EXEC_PAGES * FX_EXEC_PAGE &&
           capacity % FX_EXEC_PAGE == 0u && (va | pa) % FX_EXEC_PAGE == 0u &&
           va < (UINT64_C(1) << 48) && capacity <= (UINT64_C(1) << 48) - va &&
           pa < (UINT64_C(1) << 48) && capacity <= (UINT64_C(1) << 48) - pa;
}
FxResult fx_exec_plan(const FxModule *m,uint64_t va,uint64_t pa,uint32_t capacity,
                      uint64_t *out,uint32_t available) {
    if(!m || !out || !geometry(va,pa,capacity) || available<capacity/FX_EXEC_PAGE)return FX_ARGUMENT;
    if(!m->prepared || m->abi!=FX_ABI || m->isa!=FX_ISA_AARCH64 || !m->segment_count ||
       m->segment_count>FX_MODULE_SEGMENTS || !m->bytes || m->bytes>capacity ||
       m->entry_offset>=m->bytes || m->entry_offset%4u)return FX_STATE;
    uint32_t seen_entry=0u;
    /* Validate completely before changing output. Comparing segment page ranges
     * avoids a maximum-size automatic plan on the original RTOS task stack. */
    for(uint32_t i=0;i<m->segment_count;++i) {
        const FxSegment *a=&m->segments[i];
        uint32_t perms=a->flags&FX_SEG_PERM_MASK;
        if(!a->memory_bytes || a->image_offset>=m->bytes || a->memory_bytes>m->bytes-a->image_offset ||
           a->file_bytes>a->memory_bytes || (a->flags&~FX_SEG_FLAG_MASK) ||
           ((a->flags&FX_SEG_NOR_DECL) && perms!=FX_READ) ||
           (perms!=FX_READ && perms!=(FX_READ|FX_WRITE) &&
            perms!=(FX_READ|FX_EXECUTE)))return FX_BOUNDS;
        uint32_t first=a->image_offset/FX_EXEC_PAGE,last=(a->image_offset+a->memory_bytes-1u)/FX_EXEC_PAGE;
        for(uint32_t j=0;j<i;++j) {
            const FxSegment *b=&m->segments[j];
            if((a->flags&FX_SEG_PERM_MASK)!=(b->flags&FX_SEG_PERM_MASK) && first<=(b->image_offset+b->memory_bytes-1u)/FX_EXEC_PAGE &&
               b->image_offset/FX_EXEC_PAGE<=last)return FX_INTEGRITY;
        }
        if((a->flags&FX_EXECUTE) && m->entry_offset>=a->image_offset &&
           m->entry_offset-a->image_offset<a->file_bytes)seen_entry=1u;
    }
    if(!seen_entry)return FX_INTEGRITY;
    memset(out,0,(size_t)(capacity/FX_EXEC_PAGE)*sizeof(*out));
    for(uint32_t i=0;i<m->segment_count;++i) {
        const FxSegment *a=&m->segments[i];uint32_t last=(a->image_offset+a->memory_bytes-1u)/FX_EXEC_PAGE;
        for(uint32_t page=a->image_offset/FX_EXEC_PAGE;page<=last;++page) {
            uint64_t pte=(pa+(uint64_t)page*FX_EXEC_PAGE)|FX_EXEC_RW_XN;
            if(!(a->flags&FX_WRITE))pte|=UINT64_C(2)<<6;
            if(a->flags&FX_EXECUTE)pte&=~FX_EXEC_PXN;
            out[page]=pte;
        }
    }
    return FX_OK;
}
static uint32_t page_up(uint32_t bytes){return (bytes+4095u)&~4095u;}
FxResult fx_exec_layout_images(uint32_t metadata,uint32_t package,uint32_t image,uint32_t exchange,
                        uint32_t extra,FxModuleStacks stacks,uint32_t image_tables,FxExecLayout *out) {
    if(!out || !metadata || metadata>1048576u || package<=FX_MODULE_HEADER || package>FX_CARD_LIMIT ||
       !image || image>FX_MODULE_MEMORY_LIMIT || !exchange || exchange>65536u || (exchange&4095u) ||
       extra>FX_MODULE_MEMORY_LIMIT || (extra&4095u) || !fx_module_stacks_valid_v6(stacks) ||
       image_tables>128u)return FX_ARGUMENT;
    /* Exact per-space table budget: 1 L1 + live Core/Port image tables + session L2/L3 crossings. */
    uint32_t base_tables=1u+(image_tables?image_tables:6u)+2u;
    FxExecLayout p={0};p.tables=base_tables+2u;p.image_bytes=page_up(image);p.package_bytes=package;
    p.native_stack_bytes=stacks.native_bytes;p.user_stack_bytes=stacks.user_bytes;
    for(uint32_t attempt=0;attempt<16u;++attempt) {
        uint32_t at=page_up(metadata);
        p.private_tables=at;at+=p.tables*4096u;p.user_tables=at;at+=p.tables*4096u+4096u;
        p.native_stack=at;at+=stacks.native_bytes;p.api=at;at+=4096u;p.exchange=at;at+=exchange;
        p.extra=at;at+=extra+4096u;p.user_stack=at;at+=stacks.user_bytes+4096u;
        /* Package/file scratch is temporary and never part of either owned view. */
        p.package=p.file=0u;
        p.expected=at;at+=p.image_bytes/4096u*8u;p.staging=at;at+=p.image_bytes/4096u*8u;
        p.image=page_up(at);p.bytes=p.image+p.image_bytes;
        uint32_t tables=base_tables+(p.bytes+2097151u)/2097152u+1u;
        if(tables>256u)return FX_BUDGET;
        if(tables==p.tables){p.private_table_count=tables;p.user_table_count=tables;*out=p;return FX_OK;}
        p.tables=tables;
    }
    return FX_BUDGET;
}
FxResult fx_exec_layout(uint32_t metadata,uint32_t package,uint32_t image,uint32_t exchange,
                        uint32_t extra,FxExecLayout *out) {
    return fx_exec_layout_stacks(metadata,package,image,exchange,extra,
        (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT,FX_MODULE_STACK_DEFAULT},out);
}
FxResult fx_exec_layout_stacks(uint32_t metadata,uint32_t package,uint32_t image,uint32_t exchange,
                        uint32_t extra,FxModuleStacks stacks,FxExecLayout *out) {
    /* Unmeasured fallback reserves 22 image tables (for hypothetical 16+16 MiB Core+Port, SL-25);
     * live callers use fx_exec_layout_images() with exact fx_core_image_bounds() count (<=8/space). */
    return fx_exec_layout_images(metadata,package,image,exchange,extra,stacks,22u,out);
}

#if defined(__aarch64__) || defined(FX_EXEC_UNIT_TEST)
#ifdef FX_EXEC_UNIT_TEST
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair);
int fx_exec_test_translated(uint64_t va, uint64_t pa);
#else
#include "native_translation_impl.h"
#endif
enum { FX_EXEC_MAX_TABLES = 4096u };

static int mair_wbwa_index(uint64_t mair) {
    for (int i = 0; i < 8; ++i) {
        if (((mair >> (i * 8)) & 0xffu) == 0xffu) return i;
    }
    return -1;
}
static uint64_t rw_xn_for_mair(uint64_t mair) {
    int idx = mair_wbwa_index(mair);
    uint64_t slot = idx > 0 ? (uint64_t)idx : 0u;
    return (FX_EXEC_RW_XN & ~(UINT64_C(7) << 2)) | (slot << 2);
}
static unsigned start_shift_for_tcr(uint64_t tcr) {
    uint32_t t0sz = (uint32_t)(tcr & 63u);
    return t0sz <= 24u ? 39u : 30u;
}
static uint64_t va_limit_for_tcr(uint64_t tcr) {
    uint32_t t0sz = (uint32_t)(tcr & 63u);
    return UINT64_C(1) << (64u - t0sz);
}
static FxResult context(uint64_t *root, uint64_t *tcr, uint64_t *mair) {
#ifdef FX_EXEC_UNIT_TEST
    uint64_t el = 4u, control = 1u;
    fx_exec_test_sysregs(&el, &control, root, tcr, mair);
#else
    uint64_t el, control;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(el));
    if (el != 4u) return FX_CAPABILITY;
    __asm__ volatile("mrs %0, sctlr_el1; mrs %1, ttbr0_el1; mrs %2, tcr_el1; mrs %3, mair_el1"
                     : "=r"(control), "=r"(*root), "=r"(*tcr), "=r"(*mair));
#endif
    if (el != 4u) return FX_CAPABILITY;
    uint32_t t0sz = (uint32_t)(*tcr & 63u);
    /* Support 4 KiB granule 3-level (31..39-bit) and 4-level (40..48-bit) VA spaces,
     * require 4 KiB-aligned TTBR0_EL1.BADDR (ignoring CnP bit 0 and ASID [63:48]),
     * and accept any WBWA (0xff) MAIR_EL1 attribute index (SL-25). */
    if (!(control & 1u) || (*root & UINT64_C(0xffe)) != 0u ||
        t0sz < 16u || t0sz > 33u || (*tcr & (UINT64_C(3) << 14)) ||
        (*tcr & (UINT64_C(1) << 7)) || (*tcr & (UINT64_C(1) << 37)) || mair_wbwa_index(*mair) < 0)
        return FX_CAPABILITY;
    return FX_OK;
}
/* Probe using the CPU, before dereferencing a physical table address. Device
 * memory and non-identity aliases are not admissible table access backends. */
static int translated(uint64_t va, uint64_t pa) {
#ifdef FX_EXEC_UNIT_TEST
    return fx_exec_test_translated(va, pa);
#else
    uint64_t par = fx_translation_probe(va, FX_TRANSLATE_EL1_READ);
    return !(par & 1u) && (par & FX_EXEC_PA_MASK) == pa && (par >> 56) == 255u;
#endif
}
static int table_readable(uint64_t pa) { return translated(pa, pa); }
static FxResult leaf_for(uint64_t root, uint64_t tcr, uint64_t va, volatile uint64_t **leaf) {
    uint64_t table = root & FX_EXEC_PA_MASK, entry;
    unsigned shift;
    if (va >= va_limit_for_tcr(tcr)) return FX_BOUNDS;
    for (shift = start_shift_for_tcr(tcr); shift > 12u; shift -= 9u) {
        if (!table_readable(table)) return FX_CAPABILITY;
        entry = ((volatile uint64_t *)(uintptr_t)table)[(va >> shift) & 511u];
        /* Accept benign hierarchical table attrs (e.g. NSTable/UXNTable), but
         * fail closed if PXNTable (bit 59) or APTable[1] (bit 62) would force
         * EL1 execute-never or read-only across the arena's child L3 pages. */
        if ((entry & 3u) != 3u ||
            (entry & ((UINT64_C(1) << 59) | (UINT64_C(1) << 62))) != 0u)
            return FX_CAPABILITY;
        table = entry & FX_EXEC_PA_MASK;
    }
    if (!table_readable(table)) return FX_CAPABILITY;
    *leaf = (volatile uint64_t *)(uintptr_t)(table + ((va >> 12) & 511u) * 8u);
    return FX_OK;
}
static int overlap(uint64_t a, uint64_t size, const FxExecArena *arena) {
    return a < arena->physical_base + arena->capacity && arena->physical_base < a + size;
}
static FxResult aliases_walk(const FxExecArena *a, uint64_t table_pa, unsigned shift,
                             uint32_t entries, uint64_t va_prefix, uint32_t *tables) {
    const volatile uint64_t *tbl = (const volatile uint64_t *)(uintptr_t)table_pa;
    if (shift == 12u) {
        const uint64_t pa_begin = a->physical_base;
        const uint64_t pa_end = pa_begin + a->capacity;
        const uint64_t va_delta = a->virtual_base - pa_begin;
        for (uint32_t i = 0u; i < entries; ++i) {
            uint64_t e = tbl[i];
            if (!(e & 1u)) continue;
            if ((e & 3u) != 3u) return FX_INTEGRITY;
            uint64_t p = e & FX_EXEC_PA_MASK;
            if (p >= pa_begin && p < pa_end && (va_prefix | ((uint64_t)i << 12)) != p + va_delta)
                return FX_INTEGRITY;
        }
        return FX_OK;
    }
    for (uint32_t i = 0u; i < entries; ++i) {
        uint64_t e = tbl[i];
        if (!(e & 1u)) continue;
        uint64_t p = e & FX_EXEC_PA_MASK;
        if ((e & 3u) == 1u) {
            if (shift == 39u) return FX_INTEGRITY;
            uint64_t bpa = p & ~((UINT64_C(1) << shift) - 1u);
            if (overlap(bpa, UINT64_C(1) << shift, a)) return FX_INTEGRITY;
            continue;
        }
        if ((e & 3u) != 3u || ++(*tables) > FX_EXEC_MAX_TABLES || !table_readable(p))
            return FX_CAPABILITY;
        FxResult r = aliases_walk(a, p, shift - 9u, 512u, va_prefix | ((uint64_t)i << shift), tables);
        if (r != FX_OK) return r;
    }
    return FX_OK;
}
/* A bounded walk proves there is no other writable/executable virtual alias
 * of the reserved backing range in this TTBR0. TTBR1 must be disabled below. */
static FxResult aliases(const FxExecArena *a) {
    uint64_t root = a->ttbr0 & FX_EXEC_PA_MASK;
    uint32_t tables = 1u;
    if (!table_readable(root) || !(a->tcr & (UINT64_C(1) << 23))) return FX_CAPABILITY;
    uint32_t t0sz = (uint32_t)(a->tcr & 63u);
    unsigned start_shift = start_shift_for_tcr(a->tcr);
    unsigned root_bits = (64u - t0sz) - start_shift;
    uint32_t root_entries = root_bits >= 9u ? 512u : (1u << root_bits);
    return aliases_walk(a, root, start_shift, root_entries, 0u, &tables);
}
static volatile uint64_t *entry(const FxExecArena *a,uint32_t page) {
    uint32_t n=(uint32_t)((a->virtual_base>>12)&511u)+page;
    return a->leaf_tables[n/512u]+n%512u;
}
static void invalidate(FxExecArena *a) {
    uint32_t i; uint64_t va;
    for (i = 0; i < a->pages; ++i) *entry(a,i) = 0u;
#ifdef FX_EXEC_UNIT_TEST
    (void)va;
#else
    __asm__ volatile("dsb ishst" : : : "memory");
    for (i = 0; i < a->pages; ++i) {
        va = (a->virtual_base + (uint64_t)i * FX_EXEC_PAGE) >> 12;
        __asm__ volatile("tlbi vaae1is, %0" : : "r"(va) : "memory");
    }
    __asm__ volatile("dsb ish; isb" : : : "memory");
#endif
}
static void visible_exec_segments(const FxExecArena *a, const FxModule *module) {
#ifdef FX_EXEC_UNIT_TEST
    (void)a; (void)module;
#else
    uint64_t ctr;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uint64_t dline = 4u << ((ctr >> 16) & 15u);
    uint64_t iline = 4u << (ctr & 15u);
    for (uint32_t i = 0u; i < module->segment_count; ++i) {
        const FxSegment *seg = &module->segments[i];
        if (!(seg->flags & FX_EXECUTE)) continue;
        uint64_t start = a->virtual_base + seg->image_offset;
        uint64_t end = start + seg->memory_bytes;
        for (uint64_t addr = start & ~(dline - 1u); addr < end; addr += dline)
            __asm__ volatile("dc cvau, %0" : : "r"(addr) : "memory");
    }
    __asm__ volatile("dsb ish" : : : "memory");
    for (uint32_t i = 0u; i < module->segment_count; ++i) {
        const FxSegment *seg = &module->segments[i];
        if (!(seg->flags & FX_EXECUTE)) continue;
        uint64_t start = a->virtual_base + seg->image_offset;
        uint64_t end = start + seg->memory_bytes;
        for (uint64_t addr = start & ~(iline - 1u); addr < end; addr += iline)
            __asm__ volatile("ic ivau, %0" : : "r"(addr) : "memory");
    }
    __asm__ volatile("dsb ish; isb" : : : "memory");
#endif
}
#endif

static int storage_ok(uint64_t va,uint32_t capacity,const FxExecArena *arena,FxExecStorage storage) {
    uint32_t pages=capacity/FX_EXEC_PAGE;uintptr_t a=(uintptr_t)storage.expected,b=(uintptr_t)storage.staging;
    size_t n=(size_t)pages*8u;uintptr_t owner=(uintptr_t)arena;
    if(!a || !b || ((a|b)&7u) || storage.pages<pages || a>UINTPTR_MAX-n || b>UINTPTR_MAX-n)return 0;
    if((a<b+n && b<a+n) || (a<va+capacity && va<a+n) || (b<va+capacity && va<b+n) ||
       (a<owner+sizeof(*arena) && owner<a+n) || (b<owner+sizeof(*arena) && owner<b+n))return 0;
    return 1;
}
FxResult fx_exec_bind(FxExecArena *out,uint64_t va,uint64_t pa,uint32_t capacity,
                      volatile uint64_t *leaf,FxExecStorage storage) {
    if(!out || !leaf || !geometry(va,pa,capacity) || ((uintptr_t)leaf&7u) ||
       !storage_ok(va,capacity,out,storage))return FX_ARGUMENT;
    if(out->bound || out->published)return FX_STATE;
#if defined(__aarch64__) || defined(FX_EXEC_UNIT_TEST)
    FxExecArena a={0};volatile uint64_t *actual;FxResult result;
    a.virtual_base=va;a.physical_base=pa;a.capacity=capacity;a.pages=capacity/FX_EXEC_PAGE;a.leaf=leaf;
    a.expected=storage.expected;a.staging=storage.staging;a.storage_pages=storage.pages;
    result=context(&a.ttbr0,&a.tcr,&a.mair);if(result!=FX_OK)return result;
    uint64_t limit=va_limit_for_tcr(a.tcr);
    if(va>=limit || capacity>limit-va)return FX_BOUNDS;
    for(uint32_t page=0;page<a.pages;) {
        uint64_t address=va+(uint64_t)page*FX_EXEC_PAGE;
        result=leaf_for(a.ttbr0,a.tcr,address,&actual);if(result!=FX_OK)return result;
        if(!page && actual!=leaf)return FX_INTEGRITY;
        uint32_t offset=(uint32_t)((address>>12)&511u);
        a.leaf_tables[a.leaf_table_count++]=actual-offset;
        /* Plan buffers are ordinary private RAM, never table descriptors. */
        uintptr_t table=(uintptr_t)(actual-offset),ea=(uintptr_t)a.expected,sa=(uintptr_t)a.staging;
        size_t n=(size_t)a.pages*8u;
        if((ea<table+4096u && table<ea+n) || (sa<table+4096u && table<sa+n))return FX_INTEGRITY;
        page+=512u-offset;
    }
    result=aliases(&a);if(result!=FX_OK)return result;
    uint64_t rw_xn=rw_xn_for_mair(a.mair);
    for(uint32_t i=0;i<a.pages;++i) {
        uint64_t wanted=(pa+(uint64_t)i*FX_EXEC_PAGE)|rw_xn;
        if(*entry(&a,i)!=wanted || !translated(va+(uint64_t)i*FX_EXEC_PAGE,pa+(uint64_t)i*FX_EXEC_PAGE))return FX_INTEGRITY;
    }
    for(uint32_t i=0;i<a.pages;++i)a.expected[i]=(pa+(uint64_t)i*FX_EXEC_PAGE)|rw_xn;
    a.bound=1u;*out=a;return FX_OK;
#else
    return FX_CAPABILITY;
#endif
}
FxResult fx_exec_live(const FxExecArena *a) {
    if (a == NULL || a->bound != 1u || a->published > 1u || a->leaf == NULL || ((uintptr_t)a->leaf & 7u) ||
        a->pages != a->capacity / FX_EXEC_PAGE || !geometry(a->virtual_base, a->physical_base, a->capacity) ||
        !storage_ok(a->virtual_base,a->capacity,a,(FxExecStorage){a->expected,a->staging,a->storage_pages}) ||
        a->leaf_table_count!=(((uint32_t)((a->virtual_base>>12)&511u)+a->pages-1u)/512u+1u)) return FX_STATE;
#if defined(__aarch64__) || defined(FX_EXEC_UNIT_TEST)
    uint64_t root, tcr, mair; volatile uint64_t *actual; FxResult result; uint32_t i;
    result = context(&root, &tcr, &mair); if (result != FX_OK) return result;
    if (root != a->ttbr0 || tcr != a->tcr || mair != a->mair) return FX_STALE;
    for(i=0;i<a->pages;) {
        uint64_t va=a->virtual_base+(uint64_t)i*FX_EXEC_PAGE;uint32_t slot=(uint32_t)((va>>12)&511u);
        result=leaf_for(root,tcr,va,&actual);if(result!=FX_OK)return result;
        if(actual!=entry(a,i))return FX_STALE;
        i+=512u-slot;
    }
    for(i=0;i<a->pages;++i)if(*entry(a,i)!=a->expected[i])return FX_INTEGRITY;
    return FX_OK;
#else
    return FX_CAPABILITY;
#endif
}
FxResult fx_exec_publish(FxExecArena *a, const FxModule *module) {
    FxResult result;
    if (a == NULL || !a->bound || a->published) return FX_STATE;
    result = fx_exec_live(a); if (result != FX_OK) return result;
    result = fx_exec_plan(module,a->virtual_base,a->physical_base,a->capacity,a->staging,a->storage_pages);
    if(result!=FX_OK)return result;
#if defined(__aarch64__) || defined(FX_EXEC_UNIT_TEST)
    uint32_t i;
    int mair_idx = mair_wbwa_index(a->mair);
    if (mair_idx < 0) return FX_CAPABILITY;
    if (mair_idx > 0) {
        uint64_t slot = (uint64_t)mair_idx << 2;
        for (i = 0; i < a->pages; ++i)
            if (a->staging[i]) a->staging[i] = (a->staging[i] & ~(UINT64_C(7) << 2)) | slot;
    }
    result = aliases(a); if (result != FX_OK) return result;
    visible_exec_segments(a, module); invalidate(a);
    for (i = 0; i < a->pages; ++i) *entry(a,i) = a->staging[i];
#ifndef FX_EXEC_UNIT_TEST
    __asm__ volatile("dsb ishst; isb" : : : "memory");
#endif
    memcpy(a->expected,a->staging,(size_t)a->pages*8u); a->published = 1; return FX_OK;
#else
    return FX_CAPABILITY;
#endif
}
FxResult fx_exec_revoke(FxExecArena *a) {
    FxResult result = fx_exec_live(a);
    if (result != FX_OK) return result;
#if defined(__aarch64__) || defined(FX_EXEC_UNIT_TEST)
    result = aliases(a); if (result != FX_OK) return result;
    invalidate(a); memset(a->expected,0,(size_t)a->pages*8u); a->published = a->bound = 0;
    return FX_OK;
#else
    return FX_CAPABILITY;
#endif
}
