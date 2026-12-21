#include "fenestra_nor_cpu_native.h"
#include "fenestra_hooks.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#ifdef FX_UNIVERSAL_CORE
#include "fenestra_core_port.h"
#endif

#if defined(__aarch64__)
static inline void cpu_yield(void){__asm__ volatile("yield":::"memory");}
static inline void cpu_dmb(void){__asm__ volatile("dmb sy":::"memory");}
static inline void cpu_dsb(void){__asm__ volatile("dsb sy":::"memory");}
static inline void cpu_dsb_ishst(void){__asm__ volatile("dsb ishst":::"memory");}
static inline void cpu_ic_sync(void){__asm__ volatile("ic ialluis; dsb ish; isb":::"memory");}
static inline uint64_t cpu_ctr(void){uint64_t c;__asm__ volatile("mrs %0,ctr_el0":"=r"(c));return c;}
static inline void cpu_dc_cvac(uintptr_t at){__asm__ volatile("dc cvac,%0"::"r"(at):"memory");}
static inline uint64_t cpu_irq_fiq_save(void){
    uint64_t daif;
    __asm__ volatile("mrs %0,daif; msr daifset,#3":"=r"(daif)::"memory");
    return daif;
}
static inline void cpu_daif_restore(uint64_t daif){
    __asm__ volatile("msr daif,%0"::"r"(daif):"memory");
}
#else
static inline void cpu_yield(void){}
static inline void cpu_dmb(void){}
static inline void cpu_dsb(void){}
static inline void cpu_dsb_ishst(void){}
static inline void cpu_ic_sync(void){}
static inline uint64_t cpu_ctr(void){return 0x40000u;}
static inline void cpu_dc_cvac(uintptr_t at){(void)at;}
static inline uint64_t cpu_irq_fiq_save(void){return 0u;}
static inline void cpu_daif_restore(uint64_t daif){(void)daif;}
#endif

static FxNorCpuNativeState *state(void) {
    FxHookRegistry *r=fx_native_hooks();return r?&r->nor_cpu:NULL;
}
FxNativeL3Pool *fx_native_mmu_l3_pool(void) {
    FxNorCpuNativeState *s=state();
    if(!s)return NULL;
    uint32_t z=0u;
    (void)atomic_compare_exchange_strong_explicit(
        &s->l3_pool.max_tables,&z,FX_MMU_L3_DEFAULT_MAX_TABLES,
        memory_order_release,memory_order_relaxed);
    return &s->l3_pool;
}
static void ensure_spinlock_ready(FxNorCpuNativeState *s) {
    if(atomic_load_explicit(&s->enabled,memory_order_acquire)==2u)return;
    uint64_t saved=cpu_irq_fiq_save();
    uint32_t expected=0u;
    if(atomic_compare_exchange_strong_explicit(&s->enabled,&expected,1u,
            memory_order_acq_rel,memory_order_acquire)) {
        /* Initialize Nikon's 16-byte recursive spinlock using general registers
         * only (owner=0xff unlocked, depth=0, saved_daif=0), avoiding stock
         * spin_init's SIMD movi d0 instruction in non-SIMD contexts. */
        uint64_t lo=UINT64_C(0xff),hi=0u;
        memcpy(s->lock,&lo,sizeof(lo));
        memcpy(s->lock+8u,&hi,sizeof(hi));
        cpu_dsb();
        atomic_store_explicit(&s->enabled,2u,memory_order_release);
    } else {
        while(atomic_load_explicit(&s->enabled,memory_order_acquire)!=2u)cpu_yield();
    }
    cpu_daif_restore(saved);
}
uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *),FxNativeMmuContext *source,FxNativeMmuContext *view) {
    FxNorCpuNativeState *s=state();if(!s || !spin_try)return 0u;
    ensure_spinlock_ready(s);
    atomic_fetch_add_explicit(&s->writers,1u,memory_order_acq_rel);
    uint64_t saved=0u;
    int32_t result;
    for(;;) {
        saved=cpu_irq_fiq_save();
        result=spin_try(s->lock);
        if(result!=-1009)break;
        cpu_daif_restore(saved);
        cpu_yield();
    }
    if(result) {
        cpu_daif_restore(saved);
        atomic_fetch_sub_explicit(&s->writers,1u,memory_order_release);
        return (uint64_t)(int64_t)result;
    }
    /* Refresh view-copy pool bitmap under the unified MMU spinlock so
     * concurrent NOR, hook-page, resident, or mapping splits never double-allocate. */
    if(view && source && view!=source && view->pool==source->pool)
        memcpy(view->allocated,source->allocated,sizeof(view->allocated));
    return 1u|(saved&UINT64_C(0x3c0));
}
int64_t fx_native_mmu_lock_leave(uint64_t token,int32_t (*spin_unlock)(void *),FxNativeMmuContext *source,const FxNativeMmuContext *view) {
    if(!token)return 0;
    FxNorCpuNativeState *s=state();
    if(view && source && view!=source && view->pool==source->pool) {
        memcpy(source->allocated,view->allocated,sizeof(source->allocated));
        cpu_dsb_ishst();
    }
    int32_t result=0;
    if((token&1u) && s && spin_unlock)result=spin_unlock(s->lock);
    cpu_daif_restore(token&UINT64_C(0x3c0));
    if(s)atomic_fetch_sub_explicit(&s->writers,1u,memory_order_release);
    return result;
}
uint64_t fx_native_nor_mmu_enter(const FxNorCpuNativeProfile *p,FxNativeMmuContext *ctx) {
    if(!p)return 0u;
    return fx_native_mmu_lock_enter(p->spin_try,p->mmu,ctx);
}
int64_t fx_native_nor_mmu_leave(uint64_t token,const FxNorCpuNativeProfile *p,FxNativeMmuContext *ctx) {
    if(!token)return 0;
    return fx_native_mmu_lock_leave(token,p?p->spin_unlock:NULL,p?p->mmu:NULL,ctx);
}
static FxResult callback_submit(void (*cb)(void),const FxNorCpuNativeProfile *p,int32_t *native_error) {
    if(native_error)*native_error=-17;
    if(!p || !p->mutex || !p->event || !p->callback || !p->mutex_lock ||
       !p->mutex_unlock || !p->post || !p->wait || !p->clear)return FX_STATE;
    int32_t mutex=*p->mutex,event=*p->event;
    if(mutex<=0 || event<=0)return FX_STATE;
    int32_t err=p->mutex_lock(mutex);
    if(err){if(native_error)*native_error=err;return FX_IO;}
    /* Stock wrapper writes the shared callback slot BEFORE acquiring mutex,
     * creating an overwrite race. All routed callers now store under mutex. */
    *p->callback=cb;cpu_dmb();
    err=p->post(event,0x4000u);
    if(err){
        *p->callback=NULL;cpu_dmb();
        (void)p->mutex_unlock(mutex);
        if(native_error)*native_error=err;
        return FX_IO;
    }
    uint32_t received=0u;
    err=p->wait(event,0x8000u,1u,&received);
    if(err || !(received&0x8000u)){if(native_error)*native_error=err?err:-1;return FX_CLOSE;}
    err=p->clear(event,0x8000u);
    if(err){(void)p->mutex_unlock(mutex);if(native_error)*native_error=err;return FX_CLOSE;}
    err=p->mutex_unlock(mutex);
    if(err){if(native_error)*native_error=err;return FX_CLOSE;}
    if(native_error)*native_error=0;
    return FX_OK;
}
FxResult fx_native_nor_callback_request(void (*cb)(void),const FxNorCpuNativeProfile *p) {
    if(!cb)return FX_ARGUMENT;
    return callback_submit(cb,p,NULL);
}
int32_t fx_native_nor_callback_wrapper(void (*cb)(void),const FxNorCpuNativeProfile *p) {
    int32_t err=-1;
    FxResult r=callback_submit(cb,p,&err);
    return r==FX_OK?0:(err?err:-1);
}
static void callback(void) {
    FxNorCpuNativeState *s=state();if(!s || !s->body || !s->profile)return;
    const FxNorCpuNativeProfile *p=s->profile;
    ensure_spinlock_ready(s);
    uint64_t saved=cpu_irq_fiq_save();
    int32_t acquired=p->spin_try(s->lock);
    if(acquired) {
        cpu_daif_restore(saved);
        s->result=acquired==-1009?FX_BUSY:FX_IO;
    } else {
        s->result=s->body(s->argument);
        if(p->spin_unlock(s->lock))s->result=FX_CLOSE;
        cpu_daif_restore(saved);
    }
    atomic_store_explicit(&s->ran,1u,memory_order_release);
}
static FxResult native_transaction(void *context,FxResult (*body)(void *),void *argument) {
    const FxNorCpuNativeProfile *p=context;FxNorCpuNativeState *s=state();
    if(!s || !p || !body)return FX_STATE;
    uint32_t zero=0u;
    if(!atomic_compare_exchange_strong_explicit(&s->request,&zero,1u,memory_order_acquire,memory_order_relaxed))return FX_BUSY;
    s->body=body;s->argument=argument;s->profile=p;atomic_store_explicit(&s->ran,0u,memory_order_relaxed);
    FxResult result=fx_native_nor_callback_request(callback,p);
    if(result==FX_OK && !atomic_load_explicit(&s->ran,memory_order_acquire))result=FX_CLOSE;
    if(result==FX_OK)result=s->result;
    /* An uncertain wait keeps the complete job and callback reachable. */
    if(result!=FX_CLOSE) {s->body=NULL;s->argument=NULL;atomic_store_explicit(&s->request,0u,memory_order_release);}
    return result;
}
static FxResult native_snapshot(void *context,FxResult (*body)(void *),void *argument) {
    const FxNorCpuNativeProfile *p=context;FxNorCpuNativeState *s=state();
    if(!s || !p || !body || !p->mutex || !p->mutex_try_lock || !p->mutex_unlock || !p->spin_try || !p->spin_unlock)return FX_STATE;
    ensure_spinlock_ready(s);
    int32_t mutex=*p->mutex;
    if(mutex<=0)return FX_STATE;
    /* Strict canonical lock order matching NOR worker: NOR mutex -> MMU spinlock. */
    int32_t mres=p->mutex_try_lock(mutex);
    if(mres)return mres==-50?FX_BUSY:FX_STATE;
    uint64_t saved=cpu_irq_fiq_save();
    int32_t sres=p->spin_try(s->lock);
    if(sres) {
        cpu_daif_restore(saved);
        if(p->mutex_unlock(mutex))return FX_CLOSE;
        return sres==-1009?FX_BUSY:FX_IO;
    }
    FxResult result=body(argument);
    int32_t su=p->spin_unlock(s->lock);
    cpu_daif_restore(saved);
    int32_t mu=p->mutex_unlock(mutex);
    if(su || mu)return FX_CLOSE;
    return result;
}
static FxResult roots(void *context,uint64_t *out,uint32_t capacity,uint32_t *required) {
    const FxNorCpuNativeProfile *p=context;const FxNativeMmuContext *m=p->mmu;
    uint64_t unique[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count=0u;
    FxResult r=fx_native_mmu_collect_roots_locked(m,unique,&count);
    if(r!=FX_OK)return r;
    *required=count;
    if(capacity<count)return FX_BUDGET;
    if(!out)return FX_ARGUMENT;
    for(uint32_t i=0u;i<count;++i)out[i]=unique[i];
    return FX_OK;
}
static FxResult view(const FxNorCpuNativeProfile *p,uint64_t root,FxNativeMmuContext *out) {
    uint64_t current[FX_NOR_CPU_MAX_ROOTS];uint32_t count=0u;
    FxResult result=roots((void *)p,current,FX_NOR_CPU_MAX_ROOTS,&count);if(result!=FX_OK)return result;
    uint32_t found=0u;for(uint32_t i=0u;i<count;++i)if(current[i]==root)found=1u;
    if(!found)return FX_STALE;
    *out=*p->mmu;out->root=(uintptr_t)root;out->private_roots=0u;out->pages=fx_native_mmu_view_pages(out);return FX_OK;
}
static FxResult query(void *context,uint64_t root,uint64_t va,uint64_t *pa,uint32_t *attributes) {
    const FxNorCpuNativeProfile *p=context;FxNativeMmuContext v;
    FxResult result=view(p,root,&v);if(result!=FX_OK)return result;
    int32_t code=p->translate(&v,va,pa,-1);
    if(code)return code==-26?FX_EMPTY:FX_IO;
    code=p->attributes(&v,va,attributes,-1);
    if(code)return code==-26?FX_EMPTY:FX_IO;
    return FX_OK;
}
static FxResult read_page(void *context,uint64_t va,void *destination,uint32_t bytes) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !bytes || va>UINT64_MAX-bytes)return FX_ARGUMENT;
    FxNativeMmuContext v;
    if(view(p,p->mmu->root,&v)!=FX_OK)return FX_STALE;
    for(uint64_t at=va;at<va+bytes;) {
        uint64_t page=at&~(uint64_t)(FX_NOR_CPU_PAGE-1u),expected_pa=0u;
        if(p->translate(&v,page,&expected_pa,-1))return FX_STATE;
        uint64_t par=fx_translation_probe(at,FX_TRANSLATE_EL1_READ);
        uint64_t live_pa=par&UINT64_C(0x0000fffffffff000);
        if((par&1u) || live_pa!=expected_pa)return FX_STATE;
        uint64_t step=FX_NOR_CPU_PAGE-(at&(FX_NOR_CPU_PAGE-1u));
        if(step>(va+bytes)-at)step=(va+bytes)-at;
        at+=step;
    }
    if((((uintptr_t)va | (uintptr_t)destination | bytes) & 7u) == 0u) {
        const volatile uint64_t *src64=(const volatile uint64_t *)(uintptr_t)va;
        uint64_t *dst64=(uint64_t *)destination;
        for(uint32_t i=0u;i<bytes/8u;++i)dst64[i]=src64[i];
    } else {
        const volatile uint8_t *source=(const volatile uint8_t *)(uintptr_t)va;
        for(uint32_t i=0u;i<bytes;++i)((uint8_t *)destination)[i]=source[i];
    }
    return FX_OK;
}
static uint32_t free_tables(void *context) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !p->mmu)return 0u;
    FxNativeL3Pool *pool=fx_native_mmu_l3_pool();
    if(pool)return fx_native_l3_pool_available(pool);
    uint32_t total=fx_native_mmu_view_pages(p->mmu),free_count=0u;
    for(uint32_t i=0u;i<total;++i) {
        if(!(p->mmu->allocated[i>>3u]&(1u<<(i&7u))))++free_count;
    }
    return free_count;
}
static FxResult physical(void *context,uintptr_t address,uint64_t *out) {
    const FxNorCpuNativeProfile *p=context;uint64_t par=fx_translation_probe(address,FX_TRANSLATE_EL1_READ);
    uint64_t pa=par&UINT64_C(0x0000fffffffff000);
    if((par&1u) || (address&4095u) || pa<p->ram_begin || pa>=p->ram_end || FX_NOR_CPU_PAGE>p->ram_end-pa)return FX_CAPABILITY;
    *out=pa;return FX_OK;
}
static FxResult prepare_tables(void *context,uint32_t need_tables,
    void *(*alloc_fn)(uint32_t,uint32_t),void (*free_fn)(void *)) {
    FxNativeL3Pool *pool=fx_native_mmu_l3_pool();
    if(!pool || !need_tables)return FX_OK;
    return fx_native_l3_pool_ensure(pool,need_tables,alloc_fn,free_fn,physical,context);
}
static int is_ddr_pa(void *context,uint64_t pa,uint32_t bytes) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !bytes || p->ram_end<=p->ram_begin)return 0;
    return pa>=p->ram_begin && pa<p->ram_end && (uint64_t)bytes<=p->ram_end-pa;
}
static FxResult patch_ddr(void *context,uint64_t va,uint64_t pa,const void *src,uint32_t bytes) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !is_ddr_pa(context,pa,bytes))return FX_CAPABILITY;
    FxNativeMmuGeometry geo;
    FxResult gr=fx_native_mmu_geometry(&geo);
    if(gr!=FX_OK)return gr;
    return fx_native_mmu_patch_ddr_in_place(p->mmu,fx_native_mmu_l3_pool(),&geo,
        va,pa,src,bytes,NULL,NULL,p->invalidate);
}
static FxResult query_pte(void *context,uint64_t root,uint64_t va,uint64_t *pte_out) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !p->mmu || !pte_out)return FX_ARGUMENT;
    FxNativeMmuGeometry geo;
    FxResult gr=fx_native_mmu_geometry(&geo);
    if(gr!=FX_OK)return gr;
    uint64_t *ptr=NULL;
    FxResult wr=fx_native_mmu_walk_locked(p->mmu,fx_native_mmu_l3_pool(),&geo,
        root,va,NULL,NULL,&ptr,NULL,NULL);
    if(wr!=FX_OK)return wr;
    *pte_out=*ptr;
    return FX_OK;
}
static FxResult map_pte(void *context,uint64_t root,uint64_t va,uint64_t pa,uint64_t pte_attrs) {
    const FxNorCpuNativeProfile *p=context;
    FxNativeL3Pool *pool=fx_native_mmu_l3_pool();
    if(!p || !p->mmu || !pool || (pa&4095u))return FX_ARGUMENT;
    FxNativeMmuGeometry geo;
    FxResult gr=fx_native_mmu_geometry(&geo);
    if(gr!=FX_OK)return gr;
    uint64_t *pte=NULL;
    FxResult er=fx_native_mmu_ensure_l3_locked(p->mmu,pool,&geo,root,va,0,NULL,NULL,p->invalidate,&pte);
    if(er!=FX_OK)return er;
    uint64_t attrs=pte_attrs & ~(FX_MMU_PA_MASK | UINT64_C(3) | (UINT64_C(1) << 52u));
    fx_native_mmu_write_pte_locked(pte,attrs | (pa & FX_MMU_PA_MASK) | UINT64_C(3));
    return FX_OK;
}
static FxResult map(void *context,uint64_t root,uint64_t va,uint64_t pa,uint32_t attributes) {
    const FxNorCpuNativeProfile *p=context;FxNativeMmuContext v;
    FxResult result=view(p,root,&v);if(result!=FX_OK)return result;
    int32_t code=p->map(&v,va,FX_NOR_CPU_PAGE,pa,attributes&0x9fffffffu,0u,-1);
    memcpy(p->mmu->allocated,v.allocated,sizeof(v.allocated));return code?FX_IO:FX_OK;
}
static FxResult unmap(void *context,uint64_t root,uint64_t va) {
    const FxNorCpuNativeProfile *p=context;
    FxNativeL3Pool *pool=fx_native_mmu_l3_pool();
    if(p && p->mmu && pool && fx_native_l3_pool_total(pool)) {
        FxNativeMmuGeometry geo;
        if(fx_native_mmu_geometry(&geo)==FX_OK) {
            uint64_t *pte=NULL;
            FxResult er=fx_native_mmu_ensure_l3_locked(p->mmu,pool,&geo,root,va,0,NULL,NULL,p->invalidate,&pte);
            if(er==FX_OK) {
                fx_native_mmu_write_pte_locked(pte,0u);
                cpu_dsb_ishst();
                return FX_OK;
            }
            if(er!=FX_CAPABILITY)return er;
        }
    }
    FxNativeMmuContext v;
    FxResult result=view(p,root,&v);if(result!=FX_OK)return result;
    int32_t code=p->unmap(&v,va,FX_NOR_CPU_PAGE,1u,-1);
    memcpy(p->mmu->allocated,v.allocated,sizeof(v.allocated));cpu_dsb_ishst();return code?FX_IO:FX_OK;
}
static FxResult sync(void *context,uintptr_t ram,uint32_t bytes,uint32_t instructions) {
    const FxNorCpuNativeProfile *p=context;
    if(bytes) {
        uint64_t ctr=cpu_ctr();uintptr_t line=(uintptr_t)4u<<((ctr>>16u)&15u);
        for(uintptr_t at=ram&~(line-1u);at<ram+bytes;at+=line)cpu_dc_cvac(at);
    }
    cpu_dsb();
    if(!ram)p->invalidate();
    if(instructions)cpu_ic_sync();
    return FX_OK;
}
static int overlaps(uint64_t a,uint64_t an,uint64_t b,uint64_t bn) {
    return an && bn && a<b+bn && b<a+an;
}
static int range_is_ddr_backed(const FxNorCpuNativeProfile *p,uint64_t va,uint32_t bytes) {
    if(!p || !bytes || p->ram_end<=p->ram_begin || va>UINT64_MAX-bytes)return 0;
#if defined(__aarch64__)
    for(uint64_t at=va;at<va+bytes;) {
        uint64_t par=fx_translation_probe((uintptr_t)at,FX_TRANSLATE_EL1_READ);
        uint64_t pa=par&FX_MMU_PA_MASK;
        if((par&1u) || pa<p->ram_begin || pa>=p->ram_end || FX_NOR_CPU_PAGE>p->ram_end-pa)return 0;
        uint64_t step=FX_NOR_CPU_PAGE-(at&(FX_NOR_CPU_PAGE-1u));
        if(step>(va+bytes)-at)step=(va+bytes)-at;
        at+=step;
    }
    return 1;
#else
    (void)va;
    return 0;
#endif
}
static FxResult check_protected_and_self(const FxNorCpuNativeProfile *p,uint64_t va,uint32_t bytes,int page_round) {
    uint64_t chk_va=va;
    uint32_t chk_len=bytes;
    if(page_round) {
        if(va>UINT64_MAX-bytes-(FX_NOR_CPU_PAGE-1u))return FX_CAPABILITY;
        uint64_t first=va&~UINT64_C(4095);
        uint64_t end=(va+bytes+4095u)&~UINT64_C(4095);
        if(end<first || end-first>UINT32_MAX)return FX_CAPABILITY;
        chk_va=first;
        chk_len=(uint32_t)(end-first);
    }
    for(uint32_t i=0u;i<p->protected_count;++i) {
        const FxNorCpuRange *r=p->protected_ranges+i;
        if(r->end>r->begin && overlaps(chk_va,chk_len,r->begin,r->end-r->begin))return FX_CAPABILITY;
    }
    uint64_t stack_page=((uint64_t)(uintptr_t)&va)&~UINT64_C(4095);
    if(overlaps(chk_va,chk_len,stack_page,FX_NOR_CPU_PAGE))return FX_CAPABILITY;
    if(overlaps(chk_va,chk_len,(uint64_t)(uintptr_t)p,sizeof(*p)))return FX_CAPABILITY;
    FxNorCpuNativeState *s=state();
    if(s && overlaps(chk_va,chk_len,(uint64_t)(uintptr_t)s,sizeof(*s)))return FX_CAPABILITY;
    return FX_OK;
}
static FxResult target(void *context,uint64_t va,uint32_t bytes) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !bytes || va>UINT64_MAX-bytes)return FX_CAPABILITY;
    if(va<p->code_begin || p->code_end<=p->code_begin || va+bytes>p->code_end)return FX_CAPABILITY;
    /* DDR-backed .text/cave patches in-place at exact byte granularity so a
     * .nor patch can coexist on the same 4 KiB page as a Fenestra hook (SL-06).
     * True SPI NOR shadow pages swap whole 4 KiB pages and remain page-guarded. */
    int ddr=range_is_ddr_backed(p,va,bytes);
    return check_protected_and_self(p,va,bytes,!ddr);
}
static FxResult target_live_data(void *context,uint64_t va,uint32_t bytes) {
    const FxNorCpuNativeProfile *p=context;
    if(!p || !bytes || va>UINT64_MAX-bytes || p->ram_end<=p->ram_begin)return FX_CAPABILITY;
    if(va<p->ram_begin || va>=p->ram_end || (uint64_t)bytes>p->ram_end-va)return FX_CAPABILITY;
#ifdef FX_UNIVERSAL_CORE
    {
        FxImageBounds img={0};
        fx_core_image_bounds(&img);
        if(img.core_rx_end>img.core_rx_begin && overlaps(va,bytes,img.core_rx_begin,img.core_rx_end-img.core_rx_begin))return FX_CAPABILITY;
        if(img.core_rw_end>img.core_rw_begin && overlaps(va,bytes,img.core_rw_begin,img.core_rw_end-img.core_rw_begin))return FX_CAPABILITY;
        if(img.port_rx_end>img.port_rx_begin && overlaps(va,bytes,img.port_rx_begin,img.port_rx_end-img.port_rx_begin))return FX_CAPABILITY;
        if(img.port_rw_end>img.port_rw_begin && overlaps(va,bytes,img.port_rw_begin,img.port_rw_end-img.port_rw_begin))return FX_CAPABILITY;
    }
#endif
    if(p->mmu && overlaps(va,bytes,(uint64_t)(uintptr_t)p->mmu,sizeof(*p->mmu)))return FX_CAPABILITY;
    if(p->mmu && p->mmu->root && overlaps(va,bytes,(uint64_t)p->mmu->root,FX_NOR_CPU_PAGE))return FX_CAPABILITY;
    if(p->mmu && p->mmu->private_roots) {
        for(uint32_t i=0u;i<3u;++i) {
            if(p->mmu->roots[i] && overlaps(va,bytes,(uint64_t)p->mmu->roots[i],FX_NOR_CPU_PAGE))
                return FX_CAPABILITY;
        }
    }
    if(p->mmu && p->mmu->pool) {
        uint64_t pbytes=(uint64_t)(p->mmu->pages?p->mmu->pages:160u)*FX_NOR_CPU_PAGE;
        if(overlaps(va,bytes,(uint64_t)p->mmu->pool,pbytes))return FX_CAPABILITY;
    }
    FxNativeL3Pool *pool=fx_native_mmu_l3_pool();
    if(pool) {
        for(const FxNativeL3Chunk *c=atomic_load_explicit(&pool->chunks,memory_order_acquire);c;c=c->next) {
            if(overlaps(va,bytes,(uint64_t)(uintptr_t)c,sizeof(*c)))return FX_CAPABILITY;
            if(c->raw_alloc && c->alloc_bytes && overlaps(va,bytes,(uint64_t)(uintptr_t)c->raw_alloc,c->alloc_bytes))
                return FX_CAPABILITY;
            for(uint32_t i=0u;i<c->count;++i) {
                if(c->entries[i].va && overlaps(va,bytes,c->entries[i].va,FX_NOR_CPU_PAGE))
                    return FX_CAPABILITY;
            }
        }
    }
    return check_protected_and_self(p,va,bytes,0);
}
FxNorCpuPort fx_native_nor_cpu_port(const FxNorCpuNativeProfile *p) {
    return (FxNorCpuPort){(void *)p,roots,query,read_page,physical,unmap,map,sync,
        native_snapshot,native_transaction,target,free_tables,
        prepare_tables,is_ddr_pa,patch_ddr,target_live_data,query_pte,map_pte};
}
FxNorCpuPort fx_native_nor_cpu_make_port(const void *p) {
    return fx_native_nor_cpu_port((const FxNorCpuNativeProfile *)p);
}
