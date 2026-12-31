#include "fenestra_platform_native.h"
#include "fenestra_resources.h"
#include "fenestra_extensions.h"
#include "fenestra_machine.h"
#include "fenestra_native_context.h"
#include "native_translation_impl.h"
uint64_t fx_native_translation(uint64_t address,uint64_t access,uint64_t a2,uint64_t a3,
                               uint64_t a4,uint64_t a5,uint64_t a6,uint64_t a7) {
    (void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7;
    return fx_translation_probe(address,access);
}
uint64_t fx_native_context(uint64_t field,uint64_t a1,uint64_t a2,uint64_t a3,
                           uint64_t a4,uint64_t a5,uint64_t a6,uint64_t a7) {
    (void)a1;(void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7;
    uint64_t value;
#define CONTEXT(id,reg) case id:__asm__ volatile("mrs %0," #reg:"=r"(value));return value
    switch(field) {
        CONTEXT(FX_CONTEXT_TPIDR_EL1,tpidr_el1);
        CONTEXT(FX_CONTEXT_MPIDR_EL1,mpidr_el1);
        CONTEXT(FX_CONTEXT_CURRENT_EL,CurrentEL);
        CONTEXT(FX_CONTEXT_DAIF,DAIF);
        CONTEXT(FX_CONTEXT_SPSEL,SPSel);
        case FX_CONTEXT_SP:__asm__ volatile("mov %0,sp":"=r"(value));return value;
        CONTEXT(FX_CONTEXT_COUNTER,cntpct_el0);
        CONTEXT(FX_CONTEXT_FREQUENCY,cntfrq_el0);
        CONTEXT(FX_CONTEXT_TTBR0_EL1,ttbr0_el1);
        CONTEXT(FX_CONTEXT_TTBR1_EL1,ttbr1_el1);
        CONTEXT(FX_CONTEXT_SCTLR_EL1,sctlr_el1);
        CONTEXT(FX_CONTEXT_MAIR_EL1,mair_el1);
        CONTEXT(FX_CONTEXT_TCR_EL1,tcr_el1);
        CONTEXT(FX_CONTEXT_CPACR_EL1,cpacr_el1);
        default:return UINT64_MAX;
    }
#undef CONTEXT
}
static FxResult read_bytes(void *context, uint64_t address, void *out, uint32_t n) {
    (void)context;
    uint8_t *d = out;
    const volatile uint8_t *p = (const volatile uint8_t *)(uintptr_t)address;
    for (uint32_t i = 0; i < n; ++i)
        d[i] = p[i];
    return FX_OK;
}
static FxResult write_bytes(void *context, uint64_t address, const void *in, uint32_t n) {
    (void)context;
    const uint8_t *p = in;
    volatile uint8_t *d = (volatile uint8_t *)(uintptr_t)address;
    for (uint32_t i = 0; i < n; ++i)
        d[i] = p[i];
    __asm__ volatile("dsb sy" ::: "memory");
    return FX_OK;
}
static FxResult call(void *context, const FxNamedBinding *binding, const uint64_t a[8], uint64_t *value) {
    (void)context;
    typedef uint64_t (*Fn)(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);
    *value = ((Fn)(uintptr_t)binding->address)(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]);
    return FX_OK;
}
static FxResult scalar(void *context,uint64_t address,uint32_t bytes,uint64_t *value,uint32_t store) {
    (void)context;if(!value || (bytes!=1u && bytes!=2u && bytes!=4u && bytes!=8u) || (address&(bytes-1u)))return FX_BOUNDS;
#define ACCESS(t) do {volatile t *p=(volatile t *)(uintptr_t)address;if(store)*p=(t)*value;else *value=*p;} while(0)
    __asm__ volatile("dmb sy":::"memory");
    if(bytes==1u)ACCESS(uint8_t);else if(bytes==2u)ACCESS(uint16_t);else if(bytes==4u)ACCESS(uint32_t);else ACCESS(uint64_t);
    __asm__ volatile("dsb sy":::"memory");
#undef ACCESS
    return FX_OK;
}
static FxResult cache(void *context,uint64_t address,uint32_t bytes,uint32_t operation) {
    (void)context;
    if(operation==FX_MACHINE_QUERY) {
        if(!address || bytes!=sizeof(FxMachineInfo))return FX_ARGUMENT;
        uint64_t ctr;__asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
        FxMachineInfo *info=(void *)(uintptr_t)address;
        info->data_line=4u<<(uint32_t)((ctr>>16)&15u);info->instruction_line=4u<<(uint32_t)(ctr&15u);return FX_OK;
    }
    if(operation==FX_MACHINE_BARRIER){__asm__ volatile("dsb sy; isb":::"memory");return FX_OK;}
    if(!bytes || bytes>FX_MACHINE_MAX_RANGE || address>UINT64_MAX-bytes ||
       operation<FX_MACHINE_CLEAN || operation>FX_MACHINE_INSTRUCTIONS)return FX_BOUNDS;
    uint64_t ctr;__asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
    uint64_t line=UINT64_C(4)<<((ctr>>16)&15u),end=address+bytes;
    /* Invalidating partial dirty lines can destroy neighboring bytes. Native
     * DMA buffers must be aligned/owned at the queried data-cache line size. */
    if(operation==FX_MACHINE_INVALIDATE && ((address&(line-1u)) || (end&(line-1u))))return FX_BOUNDS;
    for(uint64_t at=address&~(line-1u);at<end;) {
        if(operation==FX_MACHINE_CLEAN)__asm__ volatile("dc cvac,%0"::"r"(at):"memory");
        else if(operation==FX_MACHINE_INVALIDATE)__asm__ volatile("dc ivac,%0"::"r"(at):"memory");
        else if(operation==FX_MACHINE_CLEAN_INVALIDATE)__asm__ volatile("dc civac,%0"::"r"(at):"memory");
        else __asm__ volatile("dc cvau,%0"::"r"(at):"memory");
        if(at>UINT64_MAX-line)break;at+=line;
    }
    __asm__ volatile("dsb sy":::"memory");
    if(operation==FX_MACHINE_INSTRUCTIONS) {
        line=UINT64_C(4)<<(ctr&15u);
        for(uint64_t at=address&~(line-1u);at<end;) {
            __asm__ volatile("ic ivau,%0"::"r"(at):"memory");
            if(at>UINT64_MAX-line)break;at+=line;
        }
        __asm__ volatile("dsb sy; isb":::"memory");
    }
    return FX_OK;
}
static FxResult resource(void *context,uint32_t op,const FxNamedBinding *b,FxPlatformOwner *owner,uint64_t token,
    uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {
    if(b->flags&FX_BIND_PROVIDER) {
        typedef FxResult (*Provider)(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
        return ((Provider)(uintptr_t)b->address)(context,op,b,owner,token,cookie,q,a);
    }
    return fx_native_resource(context,op,b,owner,token,cookie,q,a);
}
static FxResult call_frame(void *context,const FxNamedBinding *binding,FxNativeCallFrame *frame) {
    (void)context;
    if(frame->flags&FX_NATIVE_CALL_SIMD) {
        uint64_t cpacr;__asm__ volatile("mrs %0,cpacr_el1":"=r"(cpacr));
        /* FPEN=01 permits EL1 while trapping EL0, as the module entry gate
         * intentionally does. Both 01 and 11 allow this native EL1 call. */
        if(!(cpacr&(UINT64_C(1)<<20)))return FX_CAPABILITY;
    }
    fx_native_aapcs64(frame,(uintptr_t)binding->address);return FX_OK;
}
FxPlatformIO fx_platform_native_io(void) { return (FxPlatformIO){0, read_bytes, write_bytes, call, resource,scalar,cache,call_frame}; }
#if defined(FX_UNIVERSAL_CORE)
#include "internal/core_runtime_internal.h"
#include "fenestra_memory.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_native_editor.h"
#include "fenestra_native_ui_pager.h"
#include <stdatomic.h>

extern int64_t fx_native_irq_mailbox(uintptr_t, uintptr_t);
extern int64_t fx_native_event_signal(uintptr_t, uint32_t);
extern FxResult fx_account_resource(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
extern FxResult fx_capacity_resource(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
extern FxResult fx_native_scene_resource(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
extern FxResult fx_native_ui_text_input(uint32_t, const char *, uint32_t);
extern FxResult fx_ui_document_resource(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
extern FxResult fx_native_tasks_resource(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);

static const FxNorApi fx_core_nor_api = {
    .abi = 1u, .bytes = sizeof(FxNorApi), .region = fx_overlay_ranges_region,
    .ranges_init = fx_overlay_ranges_init_io, .ranges_verify = fx_overlay_ranges_verify_io,
    .window_read = fx_nor_window_read, .view_init = fx_nor_view_init,
    .view_read = fx_nor_view_read, .view_apply = fx_nor_view_apply, .store_init = fx_nor_store_init,
    .publish = fx_nor_store_publish, .open = fx_nor_store_open, .read = fx_nor_lease_read,
    .apply = fx_nor_lease_apply, .close = fx_nor_store_close, .collect = fx_nor_store_collect,
    .image_begin = fx_nor_image_begin, .image_step = fx_nor_image_step, .image_borrow = fx_nor_image_borrow,
    .image_cancel = fx_nor_image_cancel, .image_finish = fx_nor_image_finish
};

static FxResult fx_core_nor_resource(void *context, uint32_t op, const FxNamedBinding *binding,
                                     FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
                                     const FxServiceRequest *q, FxServiceReply *a) {
    (void)context;
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return FX_STATE;
    return fx_native_nor_resource(&rt->nor_native, op, binding, owner, token, cookie, q, a);
}

static FxResult fx_core_nor_redirect_resource(void *context, uint32_t op, const FxNamedBinding *binding,
                                              FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
                                              const FxServiceRequest *q, FxServiceReply *a) {
    (void)context; (void)binding;
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return FX_STATE;
    return fx_native_nor_redirect_resource(&rt->nor_redirect_port, op, owner, token, cookie, q, a);
}

static void *plat_alloc(const FxPortServicesV4 *svc, uint32_t bytes) {
    if (svc->callbacks.allocate) return svc->callbacks.allocate(bytes, 0u);
    if (svc->board && svc->board->heap_allocate)
        return ((void *(*)(uint32_t, uint32_t))(uintptr_t)svc->board->heap_allocate)(bytes, 0u);
    return 0;
}

static void plat_init_nor_ports(FxCoreRuntime *rt, const FxPortServicesV4 *svc) {
    const FxPortNorBoardSpec *nb = svc->nor_board;
    if (!nb) return;
    rt->nor_native = (FxNorNative){
        .window = {
            {nb->nor_origin, nb->nor_origin, 0u, nb->nor_length},
            {(void *)&rt->nor_native.guard, fx_nor_guarded_words}
        },
        .guard = {
            (const volatile int32_t *)nb->request_mutex,
            (int32_t (*)(int32_t))nb->try_lock,
            (int32_t (*)(int32_t))nb->unlock,
            {NULL, fx_native_nor_read_words}
        }
    };
    if (svc->nor.nor_cpu) {
        rt->nor_redirect_port = (FxNorRedirectPort){
            &rt->nor_native.window,
            (uint32_t (*)(uint32_t, FxNorResourceInfo *))nb->describe,
            nb->max_resource, fx_native_nor_cpu_make_port, svc->nor.nor_cpu,
            nb->code_begin, nb->code_end, nb->latched_slots, nb->latched_count,
            fx_native_nor_bulk_read, &rt->nor_native
        };
    }
}

static uint32_t plat_populate_builtins(FxCoreRuntime *rt, FxNamedBinding *dst, int has_nor, int has_redir) {
    uint32_t pos = 0u;
    if (has_nor) {
        dst[pos++] = (FxNamedBinding){"camera.nor", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_core_nor_resource, {0}};
        dst[pos++] = (FxNamedBinding){"camera.nor.window", FX_BIND_TABLE, FX_CALL_BYTES, 1u, FX_BIND_READ | FX_BIND_ESCAPE, FX_SDK_BINDING | FX_SDK_NATIVE, sizeof(FxNorWindow), (uintptr_t)&rt->nor_native.window, {0}};
        dst[pos++] = (FxNamedBinding){"camera.nor.api", FX_BIND_TABLE, FX_CALL_BYTES, 1u, FX_BIND_READ | FX_BIND_ESCAPE, FX_SDK_BINDING | FX_SDK_NATIVE, sizeof(FxNorApi), (uintptr_t)&fx_core_nor_api, {0}};
        if (has_redir)
            dst[pos++] = (FxNamedBinding){"camera.nor.redirect", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING | FX_SDK_NATIVE, 0u, (uintptr_t)fx_core_nor_redirect_resource, {0}};
    }
    return pos;
}

static const FxNamedBinding fx_core_tail_bindings[] = {
    {"camera.ui.editor.page.build", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_editor_build, {0}},
    {"rtos.irq.mailbox", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_irq_mailbox, {0}},
    {"rtos.event.signal", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_event_signal, {0}},
    {"core.context", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_context, {0}},
    {"core.translation", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_translation, {0}},
    {"core.providers", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_extensions_resource, {0}},
    {"core.streams", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_extensions_resource, {0}},
    {"core.logs", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_extensions_resource, {0}},
    {"core.time", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_extensions_resource, {0}},
    {"core.self", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING, 0u, (uintptr_t)fx_extensions_resource, {0}},
    {"core.schedule", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_QUERY, 0u, 1u, {0}},
    {"core.critical", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_NATIVE, 0u, 1u, {0}},
    {"rtos.mappings", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_NATIVE, 0u, 1u, {0}},
    {"rtos.events", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_NATIVE, 0u, 1u, {0}},
    {"core.machine", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_NATIVE, 0u, 1u, {0}},
    {"core.memory", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_MEMORY, 0u, 1u, {0}},
    {"card.files", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_FILES, 0u, 1u, {0}},
    {"core.hooks", FX_BIND_HOOK, FX_CALL_EVENTS, 1u, 0u, FX_SDK_NATIVE, 0u, 1u, {0}},
    {"core.tick", FX_BIND_HOOK, FX_CALL_EVENTS, 1u, 0u, FX_SDK_QUERY, 0u, 1u, {0}},
    {"core.services", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, 0u, FX_SDK_BINDING, 0u, 1u, {0}},
    {"core.resources", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_QUERY, 0u, (uintptr_t)fx_account_resource, {0}},
    {"core.capacity", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_QUERY, 0u, (uintptr_t)fx_capacity_resource, {0}},
#ifdef FX_NATIVE_SCENE
    {"camera.display.scene", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_MENU, 0u, (uintptr_t)fx_native_scene_resource, {0}},
#endif
#ifdef FX_NATIVE_UI_INPUT
    {"camera.ui.input.text", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_ui_text_input, {0}},
    {"core.ui.document", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_MENU, 0u, (uintptr_t)fx_ui_document_resource, {0}},
#endif
#ifdef FX_NATIVE_TASKS
    {"core.tasks", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_NATIVE, 0u, (uintptr_t)fx_native_tasks_resource, {0}},
#endif
};

const FxPlatform *fx_platform_target(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return 0;
    if (atomic_load_explicit(&rt->target_platform_state, memory_order_acquire) == 2u) return &rt->target_platform;
    for (;;) {
        uint32_t zero = 0u;
        if (atomic_compare_exchange_strong_explicit(&rt->target_platform_state, &zero, 1u,
                memory_order_acq_rel, memory_order_acquire))
            break;
        if (zero == 2u) return &rt->target_platform;
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
    }
    const FxPortServicesV4 *svc = rt->services ? rt->services : fx_core_services();
    const FxPortBoardProfile *b = svc ? svc->board : 0;
    if (!svc || !b) { atomic_store_explicit(&rt->target_platform_state, 0u, memory_order_release); return 0; }
    plat_init_nor_ports(rt, svc);
    uint32_t rom_n = svc->rom_bindings ? svc->rom_binding_count : 0u;
    uint32_t tail_n = (uint32_t)(sizeof(fx_core_tail_bindings) / sizeof(fx_core_tail_bindings[0]));
    int has_nor = svc->nor_board != 0, has_redir = has_nor && svc->nor.nor_cpu != 0;
    uint32_t total = (has_nor ? 3u : 0u) + (has_redir ? 1u : 0u) + rom_n + tail_n;
    FxNamedBinding *combined = (FxNamedBinding *)plat_alloc(svc, total * (uint32_t)sizeof(FxNamedBinding));
    if (!combined) { atomic_store_explicit(&rt->target_platform_state, 0u, memory_order_release); return 0; }
    uint32_t pos = plat_populate_builtins(rt, combined, has_nor, has_redir);
    if (rom_n) { memcpy(combined + pos, svc->rom_bindings, rom_n * sizeof(FxNamedBinding)); pos += rom_n; }
    memcpy(combined + pos, fx_core_tail_bindings, tail_n * sizeof(FxNamedBinding));
    pos += tail_n;
    rt->target_bindings = combined;
    rt->target_platform = (FxPlatform){
        FX_PLATFORM_ABI, pos, b->model, b->version, {0}, combined, fx_platform_native_io(), {0}
    };
    memcpy(rt->target_platform.identity, b->application_sha256, 32u);
    memcpy(rt->target_platform.module_identity, b->module_identity, 32u);
    atomic_store_explicit(&rt->target_platform_state, 2u, memory_order_release);
    return &rt->target_platform;
}

FxResult fx_platform_capacity_init(FxCapacityRegistry *r, FxNativeCapacityDomains *d, FxIndexMemory memory,
                                   FxAllocationObserver observer, FxNativeUiSpace *space) {
    if (!d || !space || !space->domain) return FX_ARGUMENT;
    const FxPortServicesV4 *svc = fx_core_services();
    const FxPortBoardProfile *b = svc ? svc->board : 0;
    uint32_t stream_limit = (b && b->card_stream_limit) ? b->card_stream_limit : 30u;
    uint32_t stream_exh = (b && b->card_stream_exhausted) ? b->card_stream_exhausted : UINT32_C(0x80000901);
    FxResult result = fx_capacity_init(r, memory, observer);
    char card_domain[32];
    fx_capacity_card_domain_name(card_domain);
    if (result == FX_OK) result = fx_capacity_register(r, &d->card, card_domain, stream_limit, stream_exh);
    if (result == FX_OK) result = fx_capacity_register(r, &d->buffers, "rtos.memory.buffers.bytes", 0u, 0u);
    if (result == FX_OK) result = fx_capacity_register(r, &d->events, "rtos.events", 0u, 0u);
    if (result == FX_OK) result = fx_capacity_register(r, &d->mappings, "mmu.claimed-bytes", 0u, 0u);
    if (result == FX_OK) d->mappings.flags |= FX_CAPACITY_VIEW;
    if (result == FX_OK) result = fx_capacity_register(r, &d->ui_pages, "ui.native.pages", space->limit - space->first, FX_BUDGET);
    if (result == FX_OK) result = fx_capacity_register(r, &d->ui_texts, "ui.native.text.ids", FX_NATIVE_TEXT_LIMIT - space->extra_text_base, FX_BUDGET);
    if (result == FX_OK) {
        d->ui_pages.flags |= FX_CAPACITY_KNOWN_LIMIT;
        d->ui_texts.flags |= FX_CAPACITY_KNOWN_LIMIT;
        result = fx_native_ui_space_observe(space, &d->ui_pages, &d->ui_texts);
    }
    if (result == FX_OK) fx_capacity_publish(r);
    return result;
}
#elif defined(FX_PLATFORM_PROFILE)
#include "platform_bindings.h"
#include "fenestra_native_ui_pager.h"
static const FxPlatform target = {FX_PLATFORM_ABI,
                                  sizeof(fx_target_bindings) / sizeof(fx_target_bindings[0]),
                                  FX_TARGET_MODEL,
                                  FX_TARGET_VERSION,
                                  FX_TARGET_IDENTITY,
                                  fx_target_bindings,
                                  {0, read_bytes, write_bytes, call, resource,scalar,cache,call_frame},
                                  FX_TARGET_MODULE_IDENTITY};
const FxPlatform *fx_platform_target(void) { return &target; }
FxResult fx_platform_capacity_init(FxCapacityRegistry *r,FxNativeCapacityDomains *d,FxIndexMemory memory,FxAllocationObserver observer,FxNativeUiSpace *space) {
    if(!d || !space || !space->domain)return FX_ARGUMENT;
    FxResult result=fx_capacity_init(r,memory,observer);
    char card_domain[32];
    fx_capacity_card_domain_name(card_domain);
    if(result==FX_OK)result=fx_capacity_register(r,&d->card,card_domain,FX_TARGET_CARD_STREAM_LIMIT,FX_TARGET_CARD_STREAM_EXHAUSTED);
    if(result==FX_OK)result=fx_capacity_register(r,&d->buffers,"rtos.memory.buffers.bytes",0u,0u);
    if(result==FX_OK)result=fx_capacity_register(r,&d->events,"rtos.events",0u,0u);
    if(result==FX_OK)result=fx_capacity_register(r,&d->mappings,"mmu.claimed-bytes",0u,0u);
    if(result==FX_OK)d->mappings.flags|=FX_CAPACITY_VIEW;
    if(result==FX_OK)result=fx_capacity_register(r,&d->ui_pages,"ui.native.pages",space->limit-space->first,FX_BUDGET);
    if(result==FX_OK)result=fx_capacity_register(r,&d->ui_texts,"ui.native.text.ids",FX_NATIVE_TEXT_LIMIT-space->extra_text_base,FX_BUDGET);
    if(result==FX_OK) {
        d->ui_pages.flags|=FX_CAPACITY_KNOWN_LIMIT;d->ui_texts.flags|=FX_CAPACITY_KNOWN_LIMIT;
        result=fx_native_ui_space_observe(space,&d->ui_pages,&d->ui_texts);
    }
    if(result==FX_OK)fx_capacity_publish(r);
    return result;
}
#endif
