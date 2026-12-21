#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_memory.h"
#include "fenestra_mmu_context.h"
#include "native_translation_impl.h"
#include <stdatomic.h>

#define NATIVE(address,type) ((type)(uintptr_t)(address))

#ifndef FX_BOOT_MAX_DRIVE_INDEX
#define FX_BOOT_MAX_DRIVE_INDEX 7u
#endif
#ifndef FX_BOOT_MOUNT_PENDING_0
#define FX_BOOT_MOUNT_PENDING_0 UINT32_C(0x80001002)
#endif
#ifndef FX_BOOT_MOUNT_PENDING_1
#define FX_BOOT_MOUNT_PENDING_1 UINT32_C(0x80001003)
#endif
#ifndef FX_BOOT_MOUNT_PENDING_2
/* Verified in stock drive_status uninitialized path across EXPEED 7 firmwares:
 * ZR 0x40913678, Z9 0x408c066c, Z6III 0x4090cbac all execute
 * `add w0, w8, #2; ret` on w8 = 0x80001003, yielding 0x80001005. */
#define FX_BOOT_MOUNT_PENDING_2 UINT32_C(0x80001005)
#endif

static FxCardMountState single_drive_state(char letter) {
    const char spec[3]={letter,':','\0'};
    uint32_t drive=NATIVE(FX_BOOT_DRIVE_INDEX,uint32_t (*)(const char *))(spec);
    if((drive&UINT32_C(0x80000000)) || drive>FX_BOOT_MAX_DRIVE_INDEX)return FX_CARD_MOUNT_PENDING;
    uint32_t status=NATIVE(FX_BOOT_DRIVE_STATUS,uint32_t (*)(uint32_t))(drive);
    if(status==0u)return FX_CARD_MOUNT_READY;
    if(status==FX_BOOT_MOUNT_PENDING_0 || status==FX_BOOT_MOUNT_PENDING_1 ||
       status==FX_BOOT_MOUNT_PENDING_2)
        return FX_CARD_MOUNT_PENDING;
    return FX_CARD_MOUNT_FAILED;
}

/* Slot 0 exclusive boot: only query FX_BOOT_DRIVE; never probe or wait on secondary slots. */
FxCardMountState fx_card_boot_mount_state(void *context) {
    (void)context;
    return single_drive_state((char)FX_BOOT_DRIVE);
}

uint64_t fx_card_boot_clock_ms(void *unused) {
    (void)unused;
    uint64_t ticks,frequency;
    __asm__ volatile("isb; mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=&r"(ticks),"=r"(frequency));
    if(!frequency || frequency>UINT64_MAX/1000u)return 0u;
    return (ticks/frequency)*1000u+((ticks%frequency)*1000u)/frequency;
}

FxResult fx_card_boot_wait_ms(void *unused,uint32_t ticks) {
    (void)unused;
    return NATIVE(FX_BOOT_DELAY,int32_t (*)(uint32_t))(ticks)?FX_IO:FX_OK;
}

void *fx_card_boot_allocate(void *unused,uint32_t bytes) {
    (void)unused;
    return NATIVE(FX_BOOT_ALLOCATE,void *(*)(uint32_t,uint32_t))(bytes,0u);
}

void fx_card_boot_release(void *unused,void *memory) {
    (void)unused;
    NATIVE(FX_BOOT_FREE,void (*)(void *))(memory);
}

int32_t fx_card_boot_open(void *context,const char *path,uint32_t mode) {
    (void)context;
    if(mode!=FX_TEXT_READ || !path)return -1;
    /* Reject any non-slot-0 boot path during loader/Core bootstrap. */
    if(path[0]!=(char)FX_BOOT_DRIVE || path[1]!=':')return -1;
    return NATIVE(FX_BOOT_OPEN,int32_t (*)(const char *,uint32_t,uint32_t))(path,0u,0u);
}

uint32_t fx_card_boot_read_native(void *unused,int32_t fd,void *buffer,uint32_t bytes,uint32_t *actual) {
    (void)unused;
    return NATIVE(FX_BOOT_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *))(fd,buffer,bytes,actual);
}

uint32_t fx_card_boot_close(void *unused,int32_t fd) {
    (void)unused;
    return NATIVE(FX_BOOT_CLOSE,uint32_t (*)(int32_t))(fd);
}

#define PHYS_MASK UINT64_C(0x0000fffffffff000)

#ifndef FX_BOOT_DDR_MIN
#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)
#endif
#ifndef FX_BOOT_DDR_MAX
#define FX_BOOT_DDR_MAX UINT64_C(0xa40000000)
#endif

static int is_ddr_pa(uint64_t pa) {
    return pa>=FX_BOOT_DDR_MIN && pa<FX_BOOT_DDR_MAX;
}

#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static uint64_t boot_probe(uintptr_t va,uint64_t access) {
    return fx_translation_probe(va,access);
}

int fx_card_boot_control_ready(void) {
    uint64_t r=boot_probe(FX_BOOT_CONTROL_ADDRESS,FX_TRANSLATE_EL1_READ);
    return !(r&1u) && is_ddr_pa(r&PHYS_MASK);
}

uintptr_t fx_card_boot_active_alias(void) {
    if(fx_card_boot_control_ready()) {
        uint64_t stored=atomic_load_explicit(
            (const _Atomic uint64_t *)(uintptr_t)FX_BOOT_ALIAS_SLOT_ADDRESS,memory_order_acquire);
        if(stored && !(stored&(FX_BOOT_PAGE-1u)))return (uintptr_t)stored;
    }
    return (uintptr_t)FX_BOOT_ALIAS_ADDRESS;
}

static int is_aliased(uintptr_t address,uintptr_t alias) {
    uint64_t src=boot_probe(address,FX_TRANSLATE_EL1_READ);
    uint64_t dst=boot_probe(alias,FX_TRANSLATE_EL1_WRITE);
    return !(src&1u) && !(dst&1u) && is_ddr_pa(src&PHYS_MASK) && (src&PHYS_MASK)==(dst&PHYS_MASK);
}

int fx_card_boot_alias_live(uintptr_t address,uintptr_t alias) {
    if((address|alias)&(FX_BOOT_PAGE-1u))return 0;
    return is_aliased(address,alias);
}

uintptr_t fx_card_boot_select_alias(void) {
    if(fx_card_boot_control_ready()) {
        uint64_t stored=atomic_load_explicit(
            (const _Atomic uint64_t *)(uintptr_t)FX_BOOT_ALIAS_SLOT_ADDRESS,memory_order_acquire);
        if(stored && !(stored&(FX_BOOT_PAGE-1u)))return (uintptr_t)stored;
    }
    for(uint32_t i=0u;i<8u;++i) {
        uintptr_t cand=(uintptr_t)FX_BOOT_ALIAS_ADDRESS+(uintptr_t)i*UINT32_C(0x02000000);
        if(is_aliased(FX_BOOT_CONTROL_ADDRESS,cand))return cand;
        if((boot_probe(cand,FX_TRANSLATE_EL1_READ)&1u) &&
           (boot_probe(cand+FX_BOOT_PAGE,FX_TRANSLATE_EL1_READ)&1u) &&
           (boot_probe(cand+UINT32_C(0x10000),FX_TRANSLATE_EL1_READ)&1u) &&
           (boot_probe(cand+UINT32_C(0x50000),FX_TRANSLATE_EL1_READ)&1u) &&
           (boot_probe(cand+UINT32_C(0x100000),FX_TRANSLATE_EL1_READ)&1u))
            return cand;
    }
    return 0u;
}

void fx_card_boot_invalidate_tlb(void) {
    NATIVE(FX_BOOT_INVALIDATE_ALL,void (*)(void))();
}

enum { MMU_OP_ATTR=0u, MMU_OP_MAP=1u, MMU_OP_UNMAP=2u, MMU_OP_PROTECT=3u };

static uint64_t boot_irq_save(void) {
#if defined(__aarch64__)
    uint64_t daif;
    __asm__ volatile("mrs %0,daif; msr daifset,#3":"=r"(daif)::"memory");
    return daif;
#else
    return 0u;
#endif
}
static void boot_irq_restore(uint64_t daif) {
#if defined(__aarch64__)
    __asm__ volatile("msr daif,%0"::"r"(daif):"memory");
#else
    (void)daif;
#endif
}

#if defined(FX_BOOT_CTX_MAP) && defined(FX_BOOT_CTX_UNMAP) && defined(FX_BOOT_CTX_PROTECT) && defined(FX_BOOT_CTX_ATTRIBUTES)
static uint32_t norm_protect_mode(uint32_t a) {
    uint32_t mode=a&UINT32_C(0x9fffffff);
    if(mode&0x20u){if(mode&4u)mode&=~0x20u;else if(mode&8u)mode&=~8u;}
    return mode;
}
static int32_t ctx_op_one(uint32_t op,FxNativeMmuContext *src,uintptr_t root,
                          uintptr_t va,uint64_t len,uint64_t pa,uint32_t a,uint32_t *attr_io) {
    FxNativeMmuContext view=*src;
    uint32_t before[5];
    memcpy(before,src->allocated,sizeof(before));
    view.root=root;view.private_roots=0u;view.pages=fx_native_mmu_view_pages(src);
    uint32_t mode=(op==MMU_OP_PROTECT)?norm_protect_mode(a):(a&UINT32_C(0x9fffffff));
    uint32_t dev=(a>>30u)&1u;
    int32_t st;
    if(op==MMU_OP_ATTR)
        st=NATIVE(FX_BOOT_CTX_ATTRIBUTES,int32_t (*)(void *,uint64_t,uint32_t *,int32_t))(&view,va,attr_io,-1);
    else if(op==MMU_OP_MAP)
        st=NATIVE(FX_BOOT_CTX_MAP,int32_t (*)(void *,uint64_t,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))(&view,va,len,pa,mode,dev,-1);
    else if(op==MMU_OP_UNMAP)
        st=NATIVE(FX_BOOT_CTX_UNMAP,int32_t (*)(void *,uint64_t,uint64_t,uint32_t,int32_t))(&view,va,len,1u,-1);
    else
        st=NATIVE(FX_BOOT_CTX_PROTECT,int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))(&view,va,len,mode,0u,-1);
    if(op!=MMU_OP_ATTR) {
        /* Once fx_card_port_phase != 0, FX_BOOT_CTX_* is hooked by fx_card_nor_mmu_*_gate,
         * which already copies view.allocated back under the unified MMU spinlock.
         * Never XOR back: that flips concurrent 0->1 bits and deterministically undoes
         * hooked writes (C-03). Unhooked <2 MiB ops only set bits, so atomic OR is safe. */
        int hooked=0;
#ifdef FX_CARD_PORT_INPUTS
        extern _Atomic uint32_t fx_card_port_phase;
        hooked=(atomic_load_explicit(&fx_card_port_phase,memory_order_acquire)!=0u);
#endif
        if(!hooked) {
            uint32_t after[5];
            memcpy(after,view.allocated,sizeof(after));
            _Static_assert(sizeof(view.allocated)==sizeof(after),"allocated bitmap size");
            _Static_assert((offsetof(FxNativeMmuContext,allocated)%4u)==0u,"allocated bitmap alignment");
            for(uint32_t k=0u;k<5u;++k) {
                uint32_t added=after[k]&~before[k];
                if(added)__atomic_fetch_or((uint32_t *)(void *)&src->allocated[k*4u],added,__ATOMIC_RELEASE);
            }
        }
    }
    return st;
}
#endif

/* Unified multi-root MMU dispatcher (supports private_roots != 0, SL-09). */
static int32_t mmu_op(uint32_t op,uintptr_t va,uint64_t len,uint64_t pa,uint32_t *attr_io) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    if(!src->root || (src->root&(FX_BOOT_PAGE-1u)))return -1;
    uintptr_t roots[4]={src->root,0u,0u,0u};
    uint32_t count=1u;
    if(src->private_roots) {
        for(uint32_t i=0u;i<3u;++i) {
            uintptr_t r=src->roots[i];
            if(!r)continue;
            if(r&(FX_BOOT_PAGE-1u))return -1;
            uint32_t dup=0u;
            for(uint32_t j=0u;j<count;++j)if(roots[j]==r)dup=1u;
            if(!dup)roots[count++]=r;
        }
    }
    uint32_t n=(op==MMU_OP_ATTR)?1u:count;
    uint32_t a=attr_io?*attr_io:0u;
    uint32_t prev_attrs[4]={0u,0u,0u,0u};
#if defined(FX_BOOT_CTX_MAP) && defined(FX_BOOT_CTX_UNMAP) && defined(FX_BOOT_CTX_PROTECT) && defined(FX_BOOT_CTX_ATTRIBUTES)
    if(op==MMU_OP_PROTECT && n>1u) {
        for(uint32_t i=0u;i<n;++i)
            if(ctx_op_one(MMU_OP_ATTR,src,roots[i],va,0u,0u,0u,&prev_attrs[i]))return -1;
    }
#endif
    int32_t err=0;
    for(uint32_t i=0u;i<n;++i) {
#if defined(FX_BOOT_CTX_MAP) && defined(FX_BOOT_CTX_UNMAP) && defined(FX_BOOT_CTX_PROTECT) && defined(FX_BOOT_CTX_ATTRIBUTES)
        int32_t st=ctx_op_one(op,src,roots[i],va,len,pa,a,attr_io);
#else
        (void)prev_attrs;
        int32_t st=-1;
        if(count>1u)return -1;
        if(op==MMU_OP_ATTR)st=NATIVE(FX_BOOT_ATTRIBUTES,int32_t (*)(uintptr_t,uint32_t *))(va,attr_io);
        else if(op==MMU_OP_MAP)st=NATIVE(FX_BOOT_MAP,int32_t (*)(uintptr_t,uint64_t,uint64_t,uint32_t))(va,len,pa,a);
        else if(op==MMU_OP_UNMAP)st=NATIVE(FX_BOOT_UNMAP,int32_t (*)(uintptr_t,uint64_t))(va,len);
#ifdef FX_BOOT_PROTECT
        else if(op==MMU_OP_PROTECT)st=NATIVE(FX_BOOT_PROTECT,int32_t (*)(uintptr_t,uint64_t,uint32_t))(va,len,a);
#endif
#endif
        if(st) {
            if(op==MMU_OP_UNMAP){if(!err)err=st;}
            else {
#if defined(FX_BOOT_CTX_MAP) && defined(FX_BOOT_CTX_UNMAP) && defined(FX_BOOT_CTX_PROTECT) && defined(FX_BOOT_CTX_ATTRIBUTES)
                for(uint32_t rb=i;rb>0u;--rb) {
                    int32_t rbs=ctx_op_one(op==MMU_OP_MAP?MMU_OP_UNMAP:MMU_OP_PROTECT,src,roots[rb-1u],va,len,0u,
                                           prev_attrs[rb-1u],0);
                    if(rbs)st=rbs;
                }
#endif
                return st;
            }
        }
    }
    return err;
}

static int32_t mmu_attr_query(uintptr_t va,uint32_t *attr) { return mmu_op(MMU_OP_ATTR,va,0u,0u,attr); }
static int32_t mmu_map_all(uintptr_t va,uint64_t len,uint64_t pa,uint32_t attr) { return mmu_op(MMU_OP_MAP,va,len,pa,&attr); }
static int32_t mmu_unmap_all(uintptr_t va,uint64_t len) { return mmu_op(MMU_OP_UNMAP,va,len,0u,0); }
static int32_t mmu_protect_all(uintptr_t va,uint64_t len,uint32_t attr) { return mmu_op(MMU_OP_PROTECT,va,len,0u,&attr); }

static int overlaps_page(uintptr_t address,uint32_t bytes,uintptr_t target) {
    uintptr_t page=target&~(uintptr_t)(FX_BOOT_PAGE-1u);
    return page>=address && page<address+bytes;
}

/* Migrate a contiguous non-DDR range [address, address+bytes) to DDR backing.
 * Caller guarantees all pages in [address, address+bytes) are non-DDR. */
static FxResult migrate_span(uintptr_t address,uint32_t bytes,uint32_t executable,
                             const void *src_data,uint32_t src_bytes,int copy_existing) {
    if(copy_existing) {
        static const uintptr_t guarded[]={
            FX_BOOT_UNMAP,FX_BOOT_MAP,FX_BOOT_INVALIDATE_ALL
#ifdef FX_BOOT_CTX_MAP
            ,FX_BOOT_CTX_MAP,FX_BOOT_CTX_UNMAP,FX_BOOT_CTX_PROTECT
#endif
        };
        for(uint32_t g=0u;g<(uint32_t)(sizeof(guarded)/sizeof(guarded[0]));++g)
            if(overlaps_page(address,bytes,guarded[g]))return FX_CAPABILITY;
    }
    uint32_t orig_attr=0u;
    if(mmu_attr_query(address,&orig_attr))
        return FX_CAPABILITY;
    void *raw=fx_card_boot_allocate(0,bytes+FX_BOOT_PAGE-1u);
    if(!raw)return FX_BUDGET;
    uintptr_t ddr=((uintptr_t)raw+(FX_BOOT_PAGE-1u))&~(uintptr_t)(FX_BOOT_PAGE-1u);
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t w=boot_probe(ddr+off,FX_TRANSLATE_EL1_WRITE);
        if((w&1u) || !is_ddr_pa(w&PHYS_MASK)){fx_card_boot_release(0,raw);return FX_CAPABILITY;}
    }
    /* Query normal kernel DDR attributes from `ddr` (NOT SPI NOR XIP `address`)
     * to prevent mismatched cacheability/shareability aliasing (P1-02). */
    uint32_t ddr_attr=0u;
    if(mmu_attr_query(ddr,&ddr_attr)) {
        fx_card_boot_release(0,raw);return FX_CAPABILITY;
    }
    if(src_data) {
        memcpy((void *)ddr,src_data,src_bytes);
        if(src_bytes<bytes)memset((void *)(ddr+src_bytes),0,bytes-src_bytes);
    } else if(copy_existing) {
        memcpy((void *)ddr,(const void *)address,bytes);
    } else {
        memset((void *)ddr,0,bytes);
    }
    fx_card_boot_clean(ddr,bytes);
    uint64_t irq_state=boot_irq_save();
    if(mmu_unmap_all(address,bytes)) {
        boot_irq_restore(irq_state);
        fx_card_boot_release(0,raw);return FX_IO;
    }
    fx_card_boot_invalidate_tlb();
    uint32_t perm=(ddr_attr&~3u)|(executable?3u:1u);
    /* Coalesce physically contiguous DDR runs to minimize map calls. */
    for(uint32_t off=0u;off<bytes;) {
        uint64_t run_pa=boot_probe(ddr+off,FX_TRANSLATE_EL1_READ)&PHYS_MASK;
        uint32_t run_len=FX_BOOT_PAGE;
        while(off+run_len<bytes) {
            uint64_t next_pa=boot_probe(ddr+off+run_len,FX_TRANSLATE_EL1_READ)&PHYS_MASK;
            if(next_pa!=run_pa+run_len)break;
            run_len+=FX_BOOT_PAGE;
        }
        if(mmu_map_all(address+off,run_len,run_pa,perm)) {
            /* Unmap any already-remapped DDR prefix before restoring identity XIP PA (C-03). */
            int32_t rb=0;
            if(off>0u) {
                rb=mmu_unmap_all(address,off);
                fx_card_boot_invalidate_tlb();
            }
            if(!rb)rb=mmu_map_all(address,bytes,(uint64_t)address,orig_attr);
            fx_card_boot_invalidate_tlb();
            if(executable)fx_card_boot_sync_instructions();
            boot_irq_restore(irq_state);
            if(!rb)fx_card_boot_release(0,raw);
            return FX_IO;
        }
        off+=run_len;
    }
    fx_card_boot_invalidate_tlb();
    if(executable)fx_card_boot_sync_instructions();
    boot_irq_restore(irq_state);
    return FX_OK;
}

static FxResult ensure_ddr_common(uintptr_t address,uint32_t bytes,uint32_t executable,
                                  const void *src_data,uint32_t src_bytes,int copy_existing) {
    if(!bytes || ((address|bytes)&(FX_BOOT_PAGE-1u)) || (src_data && src_bytes>bytes))return FX_ARGUMENT;
    uint32_t ddr_pages=0u,total_pages=bytes/FX_BOOT_PAGE;
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t r=boot_probe(address+off,FX_TRANSLATE_EL1_READ);
        if(!(r&1u) && is_ddr_pa(r&PHYS_MASK))++ddr_pages;
    }
    if(ddr_pages==total_pages)return src_data?FX_BUSY:FX_OK;
    if(ddr_pages==0u)return migrate_span(address,bytes,executable,src_data,src_bytes,copy_existing);
    /* Mixed span: refuse direct src_data write so copy_at() falls back to
     * per-page alias writes without wiping XIP pages. */
    if(src_data)return FX_BUSY;
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t r=boot_probe(address+off,FX_TRANSLATE_EL1_READ);
        if(!(r&1u) && is_ddr_pa(r&PHYS_MASK))continue;
        FxResult mr=migrate_span(address+off,FX_BOOT_PAGE,executable,0,0u,copy_existing);
        if(mr!=FX_OK)return mr;
    }
    return FX_OK;
}

FxResult fx_card_boot_ensure_ddr(uintptr_t address,uint32_t bytes,uint32_t executable) {
    return ensure_ddr_common(address,bytes,executable,0,0u,0);
}

FxResult fx_card_boot_ensure_ddr_data(uintptr_t address,uint32_t bytes,uint32_t executable,
                                      const void *data,uint32_t data_bytes) {
    if(!data || !data_bytes)return FX_ARGUMENT;
    return ensure_ddr_common(address,bytes,executable,data,data_bytes,0);
}

FxResult fx_card_boot_ensure_ddr_copy(uintptr_t address,uint32_t bytes,uint32_t executable) {
    return ensure_ddr_common(address,bytes,executable,0,0u,1);
}

FxResult fx_card_boot_protect_rx(uintptr_t base,uint32_t rx_bytes,uint32_t rw_bytes) {
    if(!base || !rx_bytes || ((base|rx_bytes|rw_bytes)&(FX_BOOT_PAGE-1u)) ||
       rx_bytes>FX_CARD_PIE_MAX_BYTES || rw_bytes>FX_CARD_PIE_MAX_BYTES-rx_bytes)
        return FX_ARGUMENT;
    uint32_t total=rx_bytes+rw_bytes;
    if(base>UINTPTR_MAX-total)return FX_ARGUMENT;
    for(uint32_t off=0u;off<total;off+=FX_BOOT_PAGE) {
        uint64_t r=boot_probe(base+off,FX_TRANSLATE_EL1_READ);
        if((r&1u) || !is_ddr_pa(r&PHYS_MASK))return FX_CAPABILITY;
    }
    uint32_t ddr_attr=0u;
    if(mmu_attr_query(base,&ddr_attr))return FX_CAPABILITY;
    fx_card_boot_clean(base,total);
    int32_t st=mmu_protect_all(base,rx_bytes,(ddr_attr&~3u)|3u);
    if(!st && rw_bytes)st=mmu_protect_all(base+rx_bytes,rw_bytes,ddr_attr&~3u);
    fx_card_boot_invalidate_tlb();
    if(st)return FX_IO;
    fx_card_boot_sync_instructions();
    return FX_OK;
}

FxResult fx_card_boot_map_alias_raw(uintptr_t address,uintptr_t alias) {
    if((address|alias)&(FX_BOOT_PAGE-1u))return FX_ARGUMENT;
    uint64_t read=boot_probe(address,FX_TRANSLATE_EL1_READ);
    uint64_t physical=read&PHYS_MASK;
    if((read&1u) || !is_ddr_pa(physical) ||
       !(boot_probe(address,FX_TRANSLATE_EL1_WRITE)&1u))return FX_CAPABILITY;
    if(!(boot_probe(alias,FX_TRANSLATE_EL1_READ)&1u))return FX_BUSY;
    uint32_t attributes=0u;
    if(mmu_attr_query(address,&attributes))return FX_CAPABILITY;
    if(mmu_map_all(alias,FX_BOOT_PAGE,physical,attributes&~3u))return FX_IO;
    return FX_OK;
}

FxResult fx_card_boot_unmap_alias_raw(uintptr_t alias) {
    return mmu_unmap_all(alias,FX_BOOT_PAGE)?FX_CLOSE:FX_OK;
}

FxResult fx_card_boot_map_alias(uintptr_t address,uintptr_t alias) {
    FxResult r=fx_card_boot_map_alias_raw(address,alias);
    if(r!=FX_OK)return r;
    fx_card_boot_invalidate_tlb();
    if(is_aliased(address,alias))return FX_OK;
    return fx_card_boot_unmap_alias(alias)!=FX_OK?FX_CLOSE:FX_CAPABILITY;
}

FxResult fx_card_boot_ensure_alias(uintptr_t address,uintptr_t alias) {
    if((address|alias)&(FX_BOOT_PAGE-1u))return FX_ARGUMENT;
    /* Check existing writable DDR alias FIRST so post-boot private_roots activation
     * never blocks notify_shutdown() or state_publish() on an already-live alias (P1-02). */
    if(is_aliased(address,alias))return FX_OK;
    FxResult r=fx_card_boot_map_alias(address,alias);
    if(r!=FX_BUSY)return r;
    return is_aliased(address,alias)?FX_OK:FX_BUSY;
}

FxResult fx_card_boot_unmap_alias(uintptr_t alias) {
    FxResult r=fx_card_boot_unmap_alias_raw(alias);
    fx_card_boot_invalidate_tlb();
    return r;
}

void fx_card_boot_clean(uintptr_t alias,uint32_t bytes) {
    uint64_t ctr;
    __asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
    uintptr_t line=(uintptr_t)4u<<((ctr>>16u)&15u);
    uintptr_t end=alias+bytes;
    for(uintptr_t p=alias&~(line-1u);p<end;p+=line)
        __asm__ volatile("dc cvau,%0"::"r"(p):"memory");
}

void fx_card_boot_sync_instructions(void) {
    __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb":::"memory");
}
