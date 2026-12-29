#include "port_worker.h"
#include "fenestra_exec.h"
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include "fenestra_module_load_buffer.h"
#include "port_hal.h"
#include "../../native_translation_impl.h"
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
#include "fenestra_core_port.h"
#endif
#include <stdatomic.h>
#define FN(a,t) ((t)(uintptr_t)(a))
#define PACKAGE FX_NATIVE_MODULE_PACKAGE_LIMIT
#define IMAGE FX_NATIVE_MODULE_IMAGE_LIMIT
#define EXCHANGE FX_SERVICE_EXCHANGE_BYTES
#define SESSION_MAGIC UINT32_C(0x46504d53)
_Static_assert(sizeof(FxServiceExchange)<=FX_SERVICE_EXCHANGE_BYTES,"service wire fits copied exchange pages");
extern const uint8_t __fx_core_code_begin[],__fx_core_code_end[];
static uintptr_t align(uintptr_t n){return (n+4095u)&~(uintptr_t)4095u;}
#if !defined(FX_UNIVERSAL_CORE) && !defined(FX_CARD_PORT_INPUTS)
static uintptr_t code_begin(void){return (uintptr_t)__fx_core_code_begin;}
static uintptr_t code_end(void){return align((uintptr_t)__fx_core_code_end);}
#endif
enum {EMPTY,STAGED,READY,FAILED,CLOSED};
struct FxPortModuleSession {
    FxPortExecContext exec;FxPortModuleStage stage;FxExecArena arena;
    FxPortAddressSpace private_space,user_space;FxLease lease;
    uintptr_t base,end,private_root,user_root;
    uint8_t *api,*exchange,*native_stack,*user_stack,*image;
    FxModuleLoadBuffer load_buffer;
    uint64_t (*private_tables)[512],(*user_tables)[512];volatile uint64_t *image_leaf;
    FxExecLayout layout;
    uint64_t deadline;uint32_t phase,operation,busy,closed,retained,reserved;
    int module_result;
};
_Static_assert(offsetof(FxPortModuleSession,exec)==0,"trusted architecture context prefix");
FxResult fx_port_session_account(FxPortModuleSession *s,FxAccountRow *row) {
    if(!s || s->busy)return FX_STATE;
    return fx_module_load_buffer_account(&s->load_buffer,row);
}
FxResult fx_port_session_file_observer(FxPortModuleSession *s,FxFileObserver observer) {
    if(!s || s->busy || s->closed || s->phase!=EMPTY)return FX_STATE;
    s->stage.file_observer=observer;return FX_OK;
}
static int overlaps(uintptr_t a,size_t an,uintptr_t b,size_t bn) {
    return a>UINTPTR_MAX-an || b>UINTPTR_MAX-bn || (a<b+bn && b<a+an);
}
static uint64_t now(void) {
    uint64_t count,freq;
    __asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(count),"=r"(freq));
    if(!freq || freq>UINT32_MAX)return UINT64_MAX;
    return count/freq*1000u+count%freq*1000u/freq;
}
static FxResult fail(FxPortModuleSession *s,FxResult error) {
    s->closed=1u;s->phase=FAILED;s->retained=1u;
    if(!s->exec.diagnostics.error)s->exec.diagnostics.error=(uint32_t)error;
    (void)fx_panic(&s->stage.loader.runtime,error,s->exec.diagnostics.elr);
    return error;
}
static int resolve_page(void *context,uintptr_t va,uint32_t flags,uint64_t *out_pa) {
    FxPortModuleSession *s=context;
    const FxPortBoardProfile *bp=fx_port_board();
    int is_heap=(va>=s->base && va<=s->end-4096u);
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    int is_rx=(!(flags&FX_PORT_MAP_WRITE) &&
               ((va>=b.core_rx_begin && va<b.core_rx_end) || (va>=b.port_rx_begin && va<b.port_rx_end)));
    int is_rw=(!(flags&FX_PORT_MAP_EXECUTE) && !(flags&FX_PORT_MAP_USER) &&
               ((va>=b.core_rw_begin && va<b.core_rw_end) || (va>=b.port_rw_begin && va<b.port_rw_end)));
    int is_code=is_rx || is_rw;
#else
    int is_code=(!(flags&FX_PORT_MAP_WRITE) && va>=code_begin() && va<code_end());
#endif
    if(!is_heap && !is_code)return 0;
    uint64_t par=fx_translation_probe(va,(flags&FX_PORT_MAP_WRITE)?FX_TRANSLATE_EL1_WRITE:FX_TRANSLATE_EL1_READ);
    if((par&1u) || (par>>56)!=255u)return 0;
    uint64_t pa=par&FX_EXEC_PA_MASK;
    if(is_heap && pa!=va)return 0;
    if(is_code && pa!=va && (!bp || pa<bp->ddr_min || pa>=bp->ddr_max))return 0;
    if(out_pa)*out_pa=pa;
    return 1;
}
static int identity(void *context,uintptr_t va,uint32_t flags) {
    uint64_t pa=0u;
    return resolve_page(context,va,flags,&pa) && pa==va;
}
static volatile uint64_t *private_leaf(const FxPortModuleSession *s,uintptr_t va) {
    uint64_t *table=s->private_tables[0];
    for(uint32_t shift=30u;shift>12u;shift-=9u) {
        uint64_t pte=table[(va>>shift)&511u];uintptr_t p=(uintptr_t)(pte&FX_EXEC_PA_MASK);
        if((pte&3u)!=3u || p<(uintptr_t)s->private_tables ||
           p>=(uintptr_t)s->private_tables+(uintptr_t)s->private_space.used*4096u)return 0;
        table=(uint64_t *)p;
    }
    return &table[(va>>12)&511u];
}
static volatile uint64_t *image_leaf(FxPortModuleSession *s) {
    return private_leaf(s,(uintptr_t)s->image);
}
static int user_identity(void *context,uintptr_t va,uint32_t flags) {
    const FxPortModuleSession *s=context; (void)flags;
    if(!s || s->private_space.sealed!=1u || (va&4095u) ||
       va<s->base || va>s->end-4096u || va==(uintptr_t)s->native_stack-4096u)return 0;
    volatile uint64_t *pte=private_leaf(s,va);
    return pte && ((*pte)&3u)==3u && ((*pte)&FX_EXEC_PA_MASK)==(uint64_t)va;
}
static uint32_t count_span_tables(const uintptr_t begins[4],const uintptr_t ends[4],uint32_t count) {
    uint64_t l2_keys[32],l3_keys[64];
    uint32_t l2_n=0u,l3_n=0u;
    for(uint32_t i=0u;i<count;++i) {
        if(ends[i]<=begins[i])continue;
        uint64_t first_l2=(uint64_t)begins[i]>>30u,last_l2=(uint64_t)(ends[i]-1u)>>30u;
        for(uint64_t k=first_l2;k<=last_l2;++k) {
            int seen=0;
            for(uint32_t j=0u;j<l2_n;++j)if(l2_keys[j]==k){seen=1;break;}
            if(!seen && l2_n<32u)l2_keys[l2_n++]=k;
        }
        uint64_t first_l3=(uint64_t)begins[i]>>21u,last_l3=(uint64_t)(ends[i]-1u)>>21u;
        for(uint64_t k=first_l3;k<=last_l3;++k) {
            int seen=0;
            for(uint32_t j=0u;j<l3_n;++j)if(l3_keys[j]==k){seen=1;break;}
            if(!seen && l3_n<64u)l3_keys[l3_n++]=k;
        }
    }
    return l2_n+l3_n;
}
static uint32_t live_image_table_count(void) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    if(b.core_rx_end<=b.core_rx_begin && b.port_rx_end<=b.port_rx_begin)return 0u;
    uintptr_t bs[4]={b.core_rx_begin,b.core_rw_begin,b.port_rx_begin,b.port_rw_begin};
    uintptr_t es[4]={b.core_rx_end,b.core_rw_end,b.port_rx_end,b.port_rw_end};
    return count_span_tables(bs,es,4u);
#else
    uintptr_t bs[4]={code_begin(),0u,0u,0u},es[4]={code_end(),0u,0u,0u};
    return count_span_tables(bs,es,1u);
#endif
}
FxResult fx_port_session_layout(uint32_t package,uint32_t image,FxExecLayout *layout) {
    return fx_port_session_layout_stacks(package,image,
        (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT,FX_MODULE_STACK_DEFAULT},layout);
}
FxResult fx_port_session_layout_stacks(uint32_t package,uint32_t image,FxModuleStacks stacks,FxExecLayout *layout) {
    if(package>PACKAGE || image>IMAGE)return FX_BOUNDS;
    uint32_t img_tables=live_image_table_count();
    return img_tables
        ? fx_exec_layout_images((uint32_t)sizeof(FxPortModuleSession),package,image,EXCHANGE,0u,stacks,img_tables,layout)
        : fx_exec_layout_stacks((uint32_t)sizeof(FxPortModuleSession),package,image,EXCHANGE,0u,stacks,layout);
}
FxResult fx_port_session_init(void *allocation,uint32_t bytes,uint32_t package,uint32_t image,
                              FxPortModuleSession **out,FxPortSessionBuffers *buffers) {
    return fx_port_session_init_stacks(allocation,bytes,package,image,
        (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT,FX_MODULE_STACK_DEFAULT},out,buffers);
}
FxResult fx_port_session_init_stacks(void *allocation,uint32_t bytes,uint32_t package,uint32_t image,
                                     FxModuleStacks stacks,FxPortModuleSession **out,FxPortSessionBuffers *buffers) {
    FxExecLayout layout;FxResult planned=fx_port_session_layout_stacks(package,image,stacks,&layout);
    if(planned!=FX_OK)return planned;
    const FxPortBoardProfile *bp=fx_port_board();
    if(!bp || !allocation || !out || *out || !buffers || bytes<layout.bytes+4096u || bytes>layout.bytes+8192u ||
       (uintptr_t)allocation<bp->ddr_min ||
       (uintptr_t)allocation>bp->ddr_max-bytes ||
       overlaps((uintptr_t)allocation,bytes,(uintptr_t)out,sizeof(*out)) ||
       overlaps((uintptr_t)allocation,bytes,(uintptr_t)buffers,sizeof(*buffers)) ||
       overlaps((uintptr_t)out,sizeof(*out),(uintptr_t)buffers,sizeof(*buffers)))return FX_ARGUMENT;
    uintptr_t base=align((uintptr_t)allocation),end=base+layout.bytes;
    if(end>(uintptr_t)allocation+bytes)return FX_BOUNDS;
    FxPortModuleSession *s=(FxPortModuleSession *)base;
    if(s->exec.diagnostics.magic==SESSION_MAGIC && s->exec.diagnostics.version==1u)return FX_BUSY;
    memset(s,0,sizeof(*s));s->base=base;s->end=end;s->layout=layout;
    s->private_tables=(uint64_t (*)[512])(base+layout.private_tables);
    s->user_tables=(uint64_t (*)[512])(base+layout.user_tables);
    s->native_stack=(uint8_t *)(base+layout.native_stack);s->api=(uint8_t *)(base+layout.api);
    s->exchange=(uint8_t *)(base+layout.exchange);s->user_stack=(uint8_t *)(base+layout.user_stack);
    s->image=(uint8_t *)(base+layout.image);
    memset(s->native_stack,0,layout.native_stack_bytes);
    memset(s->user_stack,0,layout.user_stack_bytes);
    memset(s->api,0,4096u);memset(s->exchange,0,EXCHANGE);
    s->exec.diagnostics.magic=SESSION_MAGIC;s->exec.diagnostics.version=1u;
    *buffers=(FxPortSessionBuffers){s->api,s->exchange,s->native_stack,EXCHANGE,layout.native_stack_bytes,&s->stage.loader.module,s->image,layout.image_bytes};
    *out=s;return FX_OK;
}
#if defined(FX_UNIVERSAL_CORE)
/* Boot-once cached Core+Port (va, pa) translation table in BOOT.BIN static .bss:
 * lives inside [core_rw_begin, core_rw_end), which is ALWAYS mapped RW in both
 * stock TTBR0_EL1 and every s->private_root (never on stock heap, preventing
 * EL1 Data Aborts when user_view() executes under s->private_root!).
 * Guarded to FX_UNIVERSAL_CORE so standalone NOR XIP builds & Frozen Loader stay 0-.bss. */
enum { FX_PORT_IMG_PA_CACHE_MAX = 512u };
typedef struct {
    FxImageBounds bounds;
    uint64_t stock_ttbr0;
    uint32_t seg_off[4],seg_pages[4],total_pages;
    uint64_t pa[FX_PORT_IMG_PA_CACHE_MAX];
} FxPortImagePaCache;
static FxPortImagePaCache g_img_pa_cache_buf;
static _Atomic uint32_t g_img_pa_cache_state; /* 0=empty, 1=building, 2=ready */
static uint64_t read_current_ttbr0(void) {
#if defined(__aarch64__)
    uint64_t t=0u;
    __asm__ volatile("mrs %0,ttbr0_el1":"=r"(t));
    return t;
#else
    return 0u;
#endif
}
static int on_private_root(const FxPortModuleSession *s,uint64_t cur) {
    return s && s->private_root &&
           (cur&FX_EXEC_PA_MASK)==((uint64_t)s->private_root&FX_EXEC_PA_MASK);
}
static int img_cache_ttbr0_ok(const FxPortModuleSession *s,const FxPortImagePaCache *c) {
    uint64_t cur=read_current_ttbr0();
    return cur==c->stock_ttbr0 || on_private_root(s,cur);
}
static const FxPortImagePaCache *get_or_build_img_cache(FxPortModuleSession *s,const FxImageBounds *b) {
    uint32_t st=atomic_load_explicit(&g_img_pa_cache_state,memory_order_acquire);
    if(st==2u) {
        return (memcmp(&g_img_pa_cache_buf.bounds,b,sizeof(*b))==0 &&
                img_cache_ttbr0_ok(s,&g_img_pa_cache_buf)) ? &g_img_pa_cache_buf : 0;
    }
    /* Populate strictly on stock TTBR0_EL1, never while executing on s->private_root. */
    uint64_t cur_ttbr0=read_current_ttbr0();
    if(st!=0u || on_private_root(s,cur_ttbr0))return 0;
    uintptr_t bs[4]={b->core_rx_begin,b->core_rw_begin,b->port_rx_begin,b->port_rw_begin};
    uintptr_t es[4]={b->core_rx_end,b->core_rw_end,b->port_rx_end,b->port_rw_end};
    uint32_t fl[4]={FX_PORT_MAP_READ|FX_PORT_MAP_EXECUTE,FX_PORT_MAP_READ|FX_PORT_MAP_WRITE,
                    FX_PORT_MAP_READ|FX_PORT_MAP_EXECUTE,FX_PORT_MAP_READ|FX_PORT_MAP_WRITE};
    uint32_t total=0u;
    for(uint32_t i=0u;i<4u;++i) {
        if(es[i]>bs[i]) {
            uint64_t pgs=(uint64_t)(es[i]-bs[i])/4096u;
            if(pgs>FX_PORT_IMG_PA_CACHE_MAX-total)return 0;
            total+=(uint32_t)pgs;
        }
    }
    uint32_t exp=0u;
    if(!atomic_compare_exchange_strong_explicit(&g_img_pa_cache_state,&exp,1u,memory_order_acq_rel,memory_order_acquire))
        return 0;
    memset(&g_img_pa_cache_buf,0,sizeof(g_img_pa_cache_buf));
    g_img_pa_cache_buf.bounds=*b;g_img_pa_cache_buf.stock_ttbr0=cur_ttbr0;g_img_pa_cache_buf.total_pages=total;
    uint32_t pos=0u;
    for(uint32_t i=0u;i<4u;++i) {
        g_img_pa_cache_buf.seg_off[i]=pos;
        if(es[i]<=bs[i])continue;
        uint32_t n=(uint32_t)((es[i]-bs[i])/4096u);
        g_img_pa_cache_buf.seg_pages[i]=n;
        for(uint32_t p=0u;p<n;++p) {
            if(!resolve_page(s,bs[i]+(uintptr_t)p*4096u,fl[i],&g_img_pa_cache_buf.pa[pos+p])) {
                atomic_store_explicit(&g_img_pa_cache_state,0u,memory_order_release);
                return 0;
            }
        }
        pos+=n;
    }
    atomic_store_explicit(&g_img_pa_cache_state,2u,memory_order_release);
    return &g_img_pa_cache_buf;
}
/* Caller verified g_img_pa_cache_state==2, bounds match, and TTBR0_EL1 once
 * at map_port_images() entry, avoiding per-page mrs ttbr0_el1 overhead. */
static int resolve_cached_page(void *context,uintptr_t va,uint32_t flags,uint64_t *out_pa) {
    const FxPortImagePaCache *c=&g_img_pa_cache_buf;
    uintptr_t bs[4]={c->bounds.core_rx_begin,c->bounds.core_rw_begin,c->bounds.port_rx_begin,c->bounds.port_rw_begin};
    uintptr_t es[4]={c->bounds.core_rx_end,c->bounds.core_rw_end,c->bounds.port_rx_end,c->bounds.port_rw_end};
    for(uint32_t i=0u;i<4u;++i) {
        if(va>=bs[i] && va<es[i]) {
            int rx_seg=(i==0u || i==2u);
            if(rx_seg && (flags&FX_PORT_MAP_WRITE))return 0;
            if(!rx_seg && (flags&(FX_PORT_MAP_EXECUTE|FX_PORT_MAP_USER)))return 0;
            uint32_t idx=(uint32_t)((va-bs[i])/4096u);
            if(idx<c->seg_pages[i]){if(out_pa)*out_pa=c->pa[c->seg_off[i]+idx];return 1;}
        }
    }
    return resolve_page(context,va,flags,out_pa);
}
#endif
static FxResult map_rx_span(FxPortAddressSpace *space,uintptr_t begin,uintptr_t end,
                            uintptr_t trampoline,int (*resolver)(void *,uintptr_t,uint32_t,uint64_t *)) {
    uint32_t rx=FX_PORT_MAP_READ|FX_PORT_MAP_EXECUTE;
    if(!trampoline || trampoline<begin || trampoline>=end)
        return fx_port_space_map_resolved(space,begin,(uint32_t)(end-begin),rx,resolver);
    FxResult r=FX_OK;
    if(trampoline>begin)r=fx_port_space_map_resolved(space,begin,(uint32_t)(trampoline-begin),rx,resolver);
    if(r==FX_OK)r=fx_port_space_map_resolved(space,trampoline,4096u,rx|FX_PORT_MAP_USER,resolver);
    if(r==FX_OK && trampoline+4096u<end)
        r=fx_port_space_map_resolved(space,trampoline+4096u,(uint32_t)(end-(trampoline+4096u)),rx,resolver);
    return r;
}
static FxResult map_port_images(FxPortModuleSession *s,FxPortAddressSpace *space,uintptr_t trampoline) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    FxResult r=FX_OK;
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    if(b.core_rx_end<=b.core_rx_begin || b.port_rx_end<=b.port_rx_begin)return FX_CAPABILITY;
    if(trampoline) {
        int in_core=(trampoline>=b.core_rx_begin && trampoline<=b.core_rx_end-4096u);
        int in_port=(trampoline>=b.port_rx_begin && trampoline<=b.port_rx_end-4096u);
        if((trampoline&4095u) || (!in_core && !in_port))return FX_CAPABILITY;
    }
    int (*resolver)(void *,uintptr_t,uint32_t,uint64_t *)=resolve_page;
#if defined(FX_UNIVERSAL_CORE)
    if(get_or_build_img_cache(s,&b))resolver=resolve_cached_page;
#else
    (void)s;
#endif
    r=map_rx_span(space,b.core_rx_begin,b.core_rx_end,trampoline,resolver);
    if(r==FX_OK && b.core_rw_end>b.core_rw_begin)
        r=fx_port_space_map_resolved(space,b.core_rw_begin,(uint32_t)(b.core_rw_end-b.core_rw_begin),FX_PORT_MAP_READ|FX_PORT_MAP_WRITE,resolver);
    if(r==FX_OK)r=map_rx_span(space,b.port_rx_begin,b.port_rx_end,trampoline,resolver);
    if(r==FX_OK && b.port_rw_end>b.port_rw_begin)
        r=fx_port_space_map_resolved(space,b.port_rw_begin,(uint32_t)(b.port_rw_end-b.port_rw_begin),FX_PORT_MAP_READ|FX_PORT_MAP_WRITE,resolver);
    return r;
#else
    (void)s;
    uintptr_t cbegin=code_begin(),cend=code_end();
    if(cend<=cbegin)return FX_CAPABILITY;
    if(trampoline && ((trampoline&4095u) || trampoline<cbegin || trampoline>cend-4096u))return FX_CAPABILITY;
    return map_rx_span(space,cbegin,cend,trampoline,resolve_page);
#endif
}
static FxResult user_view(FxPortModuleSession *s) {
    uint32_t ucnt=s->layout.user_table_count?s->layout.user_table_count:s->layout.tables;
    FxResult r=fx_port_space_init(&s->user_space,s->user_tables,ucnt,s,user_identity);
    if(r!=FX_OK)return r;
    uintptr_t trampoline=(uintptr_t)fx_port_user_return;
    if(trampoline&4095u)return FX_CAPABILITY;
    uintptr_t run_va=0u; uint32_t run_flags=0u;
    for(uintptr_t va=s->base;va<s->end;va+=4096u) {
        int skip=(va==(uintptr_t)s->native_stack-4096u || va==(uintptr_t)s->user_stack-4096u ||
                  va==(uintptr_t)s->user_stack+s->layout.user_stack_bytes);
        uint32_t flags=FX_PORT_MAP_READ|FX_PORT_MAP_WRITE;
        if(!skip) {
            if(va==(uintptr_t)s->api)flags=FX_PORT_MAP_READ|FX_PORT_MAP_USER;
            else if((va>=(uintptr_t)s->exchange && va<(uintptr_t)s->exchange+EXCHANGE) ||
                    (va>=(uintptr_t)s->user_stack && va<(uintptr_t)s->user_stack+s->layout.user_stack_bytes))flags|=FX_PORT_MAP_USER;
            else if(va>=(uintptr_t)s->image && va<(uintptr_t)s->image+s->layout.image_bytes) {
                uint64_t pte=s->arena.expected[(va-(uintptr_t)s->image)/4096u];
                if(!pte)skip=1;
                else {
                    flags=FX_PORT_MAP_READ|FX_PORT_MAP_USER;
                    if(!(pte&(UINT64_C(1)<<7)))flags|=FX_PORT_MAP_WRITE;
                    if(!(pte&FX_EXEC_PXN))flags|=FX_PORT_MAP_EXECUTE;
                }
            }
        }
        if(skip || (run_va && flags!=run_flags)) {
            if(run_va){r=fx_port_space_map(&s->user_space,run_va,(uint32_t)(va-run_va),run_flags);if(r!=FX_OK)return r;run_va=0u;}
            if(skip)continue;
        }
        if(!run_va){run_va=va;run_flags=flags;}
    }
    if(run_va){r=fx_port_space_map(&s->user_space,run_va,(uint32_t)(s->end-run_va),run_flags);if(r!=FX_OK)return r;}
    r=map_port_images(s,&s->user_space,trampoline);
    if(r!=FX_OK)return r;
    return fx_port_space_seal(&s->user_space,&s->user_root);
}
static int operation(FxPortExecContext *context) {
    FxPortModuleSession *s=(FxPortModuleSession *)context;FxResult r;
    if(s->operation==0u) {
        r=fx_exec_bind(&s->arena,(uintptr_t)s->image,(uintptr_t)s->image,s->layout.image_bytes,s->image_leaf,
            (FxExecStorage){(uint64_t *)(s->base+s->layout.expected),(uint64_t *)(s->base+s->layout.staging),s->layout.image_bytes/4096u});
        if(r==FX_OK)r=fx_loader_activate_mapped(&s->stage.loader,&s->arena,now());
        if(r==FX_OK)r=user_view(s);
        if(r==FX_OK)r=fx_execution_idle(&s->stage.loader.runtime,now());
        return (int)r;
    }
    uint64_t clock=now();if(clock==UINT64_MAX)return FX_CAPABILITY;
    if(clock>=s->deadline)return FX_TIMEOUT;
    r=fx_exec_live(&s->arena);if(r!=FX_OK)return (int)r;
    r=fx_heartbeat(&s->stage.loader.runtime,clock);if(r!=FX_OK)return (int)r;
    s->module_result=fx_port_user_call((uintptr_t)s->image+s->stage.loader.module.entry_offset,
        s->api,s->user_root,(uintptr_t)s->user_stack+s->layout.user_stack_bytes,&s->exec);
    if(s->exec.continuation[34])return FX_INTERRUPTED;
    clock=now();
    r=fx_release(&s->stage.loader.runtime,s->lease,clock);
    if(r==FX_OK)r=fx_execution_idle(&s->stage.loader.runtime,clock);
    return (int)r;
}
static int worker_stack(const FxPortModuleSession *s) {
    uintptr_t sp;__asm__ volatile("mov %0,sp":"=r"(sp));
    /* The private view contains only this owned native stack. Check while
     * the original tables are active, before entering the architectural gate.
     * Reserve room for nested plan/walk/exception frames, not just the SP. */
    return !(sp&15u) && sp>=(uintptr_t)s->native_stack+8192u &&
           sp<=(uintptr_t)s->native_stack+s->layout.native_stack_bytes;
}
static void *load_allocate(void *context,uint32_t bytes) {
    /* The original Heap pool (index 1) holds temporary, non-executable file
     * bytes. Retained sessions/images keep the separate General pool. */
    const FxPortBoardProfile *bp=fx_port_board();
    (void)context;
    return (bp && bp->heap_allocate)?FN(bp->heap_allocate,void *(*)(uint32_t,uint32_t))(bytes,1u):0;
}
static void load_release(void *context,void *data) {
    const FxPortBoardProfile *bp=fx_port_board();
    (void)context;
    if(bp && bp->heap_release && data)FN(bp->heap_release,void (*)(void *))(data);
}
static FxResult session_finish_load(FxPortModuleSession *s,uint64_t caps,FxResult r) {
    FxResult cleanup=fx_module_load_buffer_finish(&s->load_buffer,&s->stage.file,&s->stage.loader.card,r);
    if(r==FX_OK)r=cleanup;
    if(r==FX_OK)r=fx_loader_source_released(&s->stage.loader);
    if(r==FX_OK && (s->stage.loader.module.stacks.native_bytes!=s->layout.native_stack_bytes ||
                   s->stage.loader.module.stacks.user_bytes!=s->layout.user_stack_bytes))r=FX_INTEGRITY;
    uint32_t pcnt=s->layout.private_table_count?s->layout.private_table_count:s->layout.tables;
    if(r==FX_OK)r=fx_port_space_init(&s->private_space,s->private_tables,pcnt,s,identity);
    if(r==FX_OK)r=fx_port_space_map(&s->private_space,s->base,(uint32_t)((uintptr_t)s->native_stack-4096u-s->base),FX_PORT_MAP_READ|FX_PORT_MAP_WRITE);
    if(r==FX_OK)r=fx_port_space_map(&s->private_space,(uintptr_t)s->native_stack,(uint32_t)(s->end-(uintptr_t)s->native_stack),FX_PORT_MAP_READ|FX_PORT_MAP_WRITE);
    if(r==FX_OK)r=map_port_images(s,&s->private_space,0u);
    if(r==FX_OK) {s->image_leaf=image_leaf(s);if(!s->image_leaf)r=FX_CAPABILITY;}
    if(r==FX_OK)r=fx_port_space_seal(&s->private_space,&s->private_root);
    s->exec.simd_enabled=(((s->stage.loader.module.required_capabilities|s->stage.loader.module.optional_capabilities)&caps&FX_SDK_SIMD)!=0u)?1u:0u;
    if(r==FX_OK){s->phase=STAGED;s->operation=0u;r=fx_port_exec_call(&s->exec,s->private_root,operation);}
    if(r==FX_OK && !s->exec.diagnostics.faults)s->phase=READY;else r=fail(s,r==FX_OK?FX_INTEGRITY:r);
    s->busy=0u;return r;
}
FxResult fx_port_session_load(FxPortModuleSession *s,const char *native_path,const char *logical_path,
                              uint32_t bytes,const uint8_t *digest,uint64_t caps) {
    if(!s || s->closed || s->busy || s->phase!=EMPTY)return FX_STATE;
    if(!worker_stack(s))return fail(s,FX_CAPABILITY);
    s->busy=1u;uint64_t clock=now();
    FxResult r=clock==UINT64_MAX?FX_CAPABILITY:fx_module_load_buffer_open(&s->load_buffer,
        (FxIndexMemory){0,load_allocate,load_release},s->layout.package_bytes);
    if(r==FX_OK)r=fx_port_module_stage(&s->stage,native_path,logical_path,bytes,digest,caps,
        s->load_buffer.data,s->load_buffer.bytes,s->load_buffer.data,s->layout.package_bytes,s->image,s->layout.image_bytes,clock);
    return session_finish_load(s,caps,r);
}
static void release_preloaded(uint8_t *preloaded,FxIndexMemory mem) {
    if(preloaded && mem.release)mem.release(mem.context,preloaded);
}
FxResult fx_port_session_load_preloaded(FxPortModuleSession *s,const char *native_path,const char *logical_path,
                                        uint32_t bytes,const uint8_t *digest,uint64_t caps,
                                        uint8_t *preloaded,uint32_t preloaded_capacity,FxIndexMemory preloaded_mem) {
    if(!preloaded)return fx_port_session_load(s,native_path,logical_path,bytes,digest,caps);
    if(!s || s->closed || s->busy || s->phase!=EMPTY){release_preloaded(preloaded,preloaded_mem);return FX_STATE;}
    if(!preloaded_mem.release || preloaded_capacity<bytes || bytes<=128u || bytes>FX_CARD_LIMIT){
        release_preloaded(preloaded,preloaded_mem);return FX_ARGUMENT;
    }
    if(!worker_stack(s)){release_preloaded(preloaded,preloaded_mem);return fail(s,FX_CAPABILITY);}
    s->busy=1u;uint64_t clock=now();
    if(s->load_buffer.data || s->load_buffer.retained){
        release_preloaded(preloaded,preloaded_mem);s->busy=0u;return fail(s,FX_BUSY);
    }
    s->load_buffer.memory=preloaded_mem;s->load_buffer.data=preloaded;s->load_buffer.bytes=preloaded_capacity;
    if(preloaded_capacity>s->load_buffer.peak)s->load_buffer.peak=preloaded_capacity;
    if(s->load_buffer.account)(void)fx_account_acquire(s->load_buffer.account,preloaded_capacity,1u,0u);
    FxResult r=clock==UINT64_MAX?FX_CAPABILITY:fx_port_module_stage_memory(&s->stage,native_path,logical_path,bytes,
        digest,caps,preloaded,preloaded_capacity,s->image,s->layout.image_bytes,clock);
    return session_finish_load(s,caps,r);
}
static FxResult session_invoke_ex(FxPortModuleSession *s,uint32_t budget,uint64_t grace_deadline,int has_grace,int *result) {
    if(!s || !result || (!has_grace && (!budget || budget>FX_MODULE_BUDGET_MAX)))return FX_ARGUMENT;
    *result=0;if(s->closed || s->busy || s->phase!=READY)return FX_STATE;
    if(!worker_stack(s))return fail(s,FX_CAPABILITY);
    const FxModuleServices *api=(const FxModuleServices *)s->api;
    if(api->abi!=FX_ABI || api->bytes<sizeof(*api) || api->bytes>4096u || api->context || api->log)return fail(s,FX_ARGUMENT);
    uint64_t clock=now();if(clock==UINT64_MAX || (!has_grace && clock>UINT64_MAX-budget))return fail(s,FX_CAPABILITY);
    if(has_grace && clock>=grace_deadline)return FX_TIMEOUT;
    s->busy=1u;FxResult r=FX_OK;
    int acquired=0,op_entered=0;
    if(!s->exec.continuation[34]) {
        r=fx_execution_resume(&s->stage.loader.runtime,clock);
        if(r==FX_OK){r=fx_acquire(&s->stage.loader.runtime,s->stage.loader.runtime.generation,clock,&s->lease);acquired=(r==FX_OK);}
        s->deadline=has_grace?grace_deadline:clock+budget;
    } else if(has_grace) {
        s->deadline=grace_deadline;
    }
    s->operation=1u;
    if(r==FX_OK){op_entered=1;r=fx_port_exec_call(&s->exec,s->private_root,operation);}
    if(r==FX_OK && s->exec.diagnostics.faults)r=FX_INTEGRITY;
    if(r==FX_OK)*result=s->module_result;
    else if(has_grace && op_entered && r==FX_TIMEOUT && s->stage.loader.runtime.phase!=FX_PANIC) {
        if(acquired && !s->exec.continuation[34]) {
            uint64_t rel_clock=now();
            FxResult cr=rel_clock==UINT64_MAX?FX_CAPABILITY:fx_release(&s->stage.loader.runtime,s->lease,rel_clock);
            if(cr==FX_OK)cr=fx_execution_idle(&s->stage.loader.runtime,rel_clock);
            if(cr!=FX_OK)r=fail(s,cr);
        }
    } else if(r!=FX_INTERRUPTED)r=fail(s,r);
    s->busy=0u;return r;
}
FxResult fx_port_session_invoke(FxPortModuleSession *s,uint32_t budget,int *result) {
    return session_invoke_ex(s,budget,0u,0,result);
}
FxResult fx_port_session_invoke_grace(FxPortModuleSession *s,uint64_t deadline_ms,int *result) {
    return session_invoke_ex(s,0u,deadline_ms,1,result);
}
int fx_port_session_pending(const FxPortModuleSession *s){return s && s->exec.continuation[34]!=0;}
FxResult fx_port_session_close(FxPortModuleSession *s) {
    if(!s)return FX_ARGUMENT;
    if(s->busy)return FX_BUSY;
    s->closed=1u;s->retained=1u;if(s->phase!=FAILED)s->phase=CLOSED;
    return FX_OK; /* Admission closed; native services/DMA still require their own stop ACK. */
}
const uint32_t fx_native_load_buffer_metadata[]={0x46584c42u,1u,
    offsetof(FxPortModuleSession,load_buffer),offsetof(FxModuleLoadBuffer,data),offsetof(FxModuleLoadBuffer,bytes),
    offsetof(FxModuleLoadBuffer,peak),offsetof(FxModuleLoadBuffer,released_bytes),offsetof(FxModuleLoadBuffer,releases),
    offsetof(FxModuleLoadBuffer,retained),offsetof(FxPortModuleSession,layout)+offsetof(FxExecLayout,bytes),
    offsetof(FxPortModuleSession,layout)+offsetof(FxExecLayout,package_bytes),sizeof(FxModuleLoadBuffer),
    offsetof(FxPortModuleSession,stage)+offsetof(FxPortModuleStage,loader)+offsetof(FxLoader,runtime)+offsetof(FxRuntime,reserved_bytes),
    offsetof(FxPortModuleSession,stage)+offsetof(FxPortModuleStage,loader)+offsetof(FxLoader,source_reserved),
    offsetof(FxPortModuleSession,stage)+offsetof(FxPortModuleStage,loader)+offsetof(FxLoader,card)+offsetof(FxCardReceipt,verified)};
const FxPortExecDiagnostics *fx_port_session_diagnostics(const FxPortModuleSession *s){return s?&s->exec.diagnostics:0;}
