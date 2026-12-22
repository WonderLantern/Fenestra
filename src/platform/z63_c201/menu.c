#include "fenestra_native_ui_editor.h"
#ifdef FX_CARD_PORT_INPUTS
#include "fenestra_core_port.h"
#endif
extern const uint8_t __fx_core_code_begin[],__fx_core_code_end[];
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_font.h"
#include "fenestra_native_apps.h"
/* C2.01 native front end. All persistent code/data is immutable; ownership
 * lives in ordinary Nikon heap RAM. No ZR addresses or startup event IDs. */
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_startup_ui.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_text.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_visibility.h"
#include "fenestra_native_title.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_modules.h"
#include "fenestra_module_bus.h"
#include "fenestra_hooks.h"
#include "fenestra_native_mapping.h"
#include "module_worker.h"
#include "fenestra_resident.h"
#include "fenestra_resources.h"
#include "fenestra_native_scene.h"
#include "menu_data.h"
#include "services.h"
#include "fenestra_accounting_service.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_native_namespace.h"
#include "fenestra_about.h"
#include "fenestra_load_sequence.h"
#include "fenestra_worker_wait.h"
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include "ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_observation.h"
#include "fenestra_native_display.h"
#include "platform_port_profile.h"
#include "fenestra_port_card_shim.h"
#define FN(a, t) ((t)(uintptr_t)(a))
#define SETUP FX_PORT_SETUP_PAGE_ID
#define FENESTRA FX_NATIVE_FENESTRA_PAGE
#define WONDER FX_NATIVE_WONDER_PAGE
#define TEXT FX_PORT_STOCK_TEXT_COUNT
#define UI_PAGE_BASE FX_NATIVE_MODULE_PAGE_BASE
#define UI_TEXT_BASE (TEXT + 26u)
#define ABOUT_TEXT_BASE (UI_TEXT_BASE+FX_NATIVE_UI_TEXTS)
#define MODULE_TEXT_BASE (ABOUT_TEXT_BASE+FX_ABOUT_TEXT_COUNT)
#define MODULE_TEXT_STRIDE (FX_NATIVE_UI_TEXTS+2u)
#define TEXT_COUNT (MODULE_TEXT_BASE-TEXT)
#define LANGUAGES FX_PORT_STOCK_LANGUAGE_COUNT
#define MAGIC UINT32_C(0x465a364d)
typedef struct {
    FxNativeDescriptor setup;
    uint32_t magic;
    _Atomic uint32_t installed, menu_attached, menu_claiming, safe_format_off, nvm_guard_latched, clear_nvm_requested;
    _Atomic uint32_t activation, phase, error;
    FxNativeRow rows[FX_PORT_SETUP_STOCK_ROW_COUNT + 2u];
    uintptr_t events[FX_PORT_SETUP_STOCK_ROW_COUNT + 2u];
    FxNativeEvent entry_events[2][18];
    FxNativeEvent navigation[18];
    FxNativeMenu core, wonder;
    _Atomic(FxNativeTextBank *) text_bank;
    _Atomic uint32_t text_lock;
    FxZ63TaskScope task;
    _Atomic(void *) task_stack;
    uint8_t scratch[16385];
    FxZ63ModuleWorker **workers;
    FxZ63Services **services;uint32_t capacity;
    FxResident **residents;FxPlatformOwner **owners;
    FxNativeUi **ui;uint32_t ui_count,ui_capacity;
    _Atomic(FxNativeApps *) apps;
    _Atomic(FxNativeModules *) management;
    _Atomic(FxAboutState *) about;
    _Atomic uint32_t management_accounted,ui_vector_accounted;
    _Atomic uint32_t stack_accounted;
    _Atomic(FxModuleBus *) bus;
    FxHookRegistry hooks;
    FxNativeMappingRegistry mappings;
    FxNativeUiDispatch ui_dispatch;FxNativeUiSpace ui_space;

    _Atomic uint32_t modules;
    FxStartupService startup;
    FxStartupFiles startup_files;
    FxPtp ptp;
    FxRtos rtos;
    FxLinuxBridge linux;
    _Atomic(FxObservation *) observation;
    _Atomic uint64_t observation_boot,observation_disconnect;
    FxNativeFont font_scope;
    FxTextRegions text_regions;FxTextRegion state_text_region,image_text_region,core_text_region,about_text_region;
    FxSharedAccounts accounting;
    FxCapacityRegistry capacity_registry;FxNativeCapacityDomains capacity_domains;
    FxNativeApps apps_storage;
    _Atomic uint32_t boot_settled, task_start_error, loader_started;
    FxWorkerWait loader_wait;
    FxLoadTiming load_timing;

} State;
static FxNativePage *stock(uint32_t group, uint32_t id) {
    if (group > 6u)
        return 0;
    uintptr_t root = ((volatile uintptr_t *)(uintptr_t)FX_PORT_PAGE_ROOTS)[group];
    return root ? (FxNativePage *)(root + (id & 65535u) * sizeof(FxNativePage)) : 0;
}
static void *map_allocate(void *context,uint32_t bytes){(void)context;return FN(FX_PORT_HEAP_ALLOCATE,void *(*)(uint32_t,uint32_t))(bytes,0u);}
static void map_release(void *context,void *memory){(void)context;FN(FX_PORT_HEAP_RELEASE,void (*)(void *))(memory);}
static int text_ensure(State *s,uint32_t required) {
    if(!s || !atomic_load_explicit(&s->menu_attached,memory_order_acquire))return 0;
    uint32_t locked=0u;
    for(uint32_t tries=0u;tries<500u;++tries) {
        uint32_t expected=0u;
        if(atomic_compare_exchange_strong_explicit(&s->text_lock,&expected,1u,memory_order_acquire,memory_order_relaxed)) {
            locked=1u;break;
        }
        (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(1u);
    }
    if(!locked)return 0;
    if(!atomic_load_explicit(&s->menu_attached,memory_order_acquire)) {
        atomic_store_explicit(&s->text_lock,0u,memory_order_release);
        return 0;
    }
    FxNativeTextBank *old=atomic_load_explicit(&s->text_bank,memory_order_acquire),*bank=0;
    FxResult grow=fx_native_text_bank_grow((FxIndexMemory){0,map_allocate,map_release},old,required,&bank);
    if(grow!=FX_OK) {
        atomic_store_explicit(&s->text_lock,0u,memory_order_release);
        return 0;
    }
    if(bank==old) {
        atomic_store_explicit(&s->text_lock,0u,memory_order_release);
        return 1;
    }
    __asm__ volatile("dmb ish":::"memory");
    *(volatile uintptr_t *)(uintptr_t)FX_PORT_FONT_MAP_ROOT=(uintptr_t)bank->fonts;
    *(volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT=(uintptr_t)bank->attributes;
    __asm__ volatile("dmb ish":::"memory");
    atomic_store_explicit(&s->text_bank,bank,memory_order_seq_cst);
    atomic_store_explicit(&s->text_lock,0u,memory_order_release);
    fx_retained_account(fx_shared_text_account(&s->accounting),&bank->accounted,bank->bytes);return 1;
}
#ifdef FX_CARD_PORT_INPUTS
extern uintptr_t fx_card_port_state_get(void);
extern uintptr_t fx_card_port_state_publish(uintptr_t);
#endif
static State *state(void) {
#ifdef FX_CARD_PORT_INPUTS
    uintptr_t early = fx_card_port_state_get();
    if (early && !(early & 7u) && early >= FX_PORT_DDR_MIN && early <= FX_PORT_DDR_MAX - sizeof(State)) {
        State *s = (State *)early;
        if (s->magic == MAGIC && atomic_load_explicit(&s->installed, memory_order_acquire))
            return s;
    }
#endif
    FxNativePage *p = stock(2u, SETUP);
    if (!p || (uintptr_t)p < FX_PORT_DDR_MIN || (uintptr_t)p > FX_PORT_DDR_MAX - sizeof(FxNativePage) ||
        p->descriptor == FX_PORT_SETUP_DESCRIPTOR)
        return 0;
    uintptr_t a = p->descriptor;
    if ((a & 7u) || a < FX_PORT_DDR_MIN || a > FX_PORT_DDR_MAX - sizeof(State))
        return 0;
    __asm__ volatile("dmb ish" ::: "memory");
    State *s = (State *)a;
    return s->magic == MAGIC && atomic_load_explicit(&s->installed, memory_order_acquire) ? s : 0;
}
static int menu_ui_ready(void) {
    State *s = state();
    return s && atomic_load_explicit(&s->menu_attached, memory_order_acquire) != 0u;
}
static void *allocate(uint32_t n) { return FN(FX_PORT_HEAP_ALLOCATE, void *(*)(uint32_t, uint32_t))(n, 0u); }
FxPtp *fx_z63_menu_ptp(void) {State *s=state();return s?&s->ptp:0;}
FxRtos *fx_z63_menu_rtos(void) {State *s=state();return s?&s->rtos:0;}
FxLinuxBridge *fx_z63_menu_linux(void) {State *s=state();return s?&s->linux:0;}
FxObservation *fx_z63_menu_observation(int create) {
    State *s=state();if(!s)return 0;
    FxObservation *obs=atomic_load_explicit(&s->observation,memory_order_acquire);
    if(obs || !create)return obs;
    FxObservation *fresh=allocate((uint32_t)sizeof(*fresh));
    if(!fresh)return 0;
    fx_observation_init(fresh);
    FxObservation *expected=0;
    if(!atomic_compare_exchange_strong_explicit(&s->observation,&expected,fresh,memory_order_acq_rel,memory_order_acquire)) {
        FN(FX_PORT_HEAP_RELEASE,void (*)(void *))(fresh);
        return expected;
    }
    uint64_t t=1u;
    __asm__ volatile("mrs %0,cntpct_el0":"=r"(t));
    atomic_store_explicit(&s->observation_boot,t?t:1u,memory_order_release);
    return fresh;
}
uint64_t fx_z63_menu_observation_boot(void) {
    State *s=state();if(!s)return 1u;
    uint64_t b=atomic_load_explicit(&s->observation_boot,memory_order_acquire);
    return b?b:1u;
}
uint64_t fx_z63_menu_observation_disconnect_epoch(int bump) {
    State *s=state();if(!s)return 0u;
    if(bump)return atomic_fetch_add_explicit(&s->observation_disconnect,1u,memory_order_acq_rel)+1u;
    return atomic_load_explicit(&s->observation_disconnect,memory_order_acquire);
}
int fx_z63_menu_ptp_active(void) {
    State *s=state();return s && !fx_startup_service_shutting_down(&s->startup);
}
int fx_port_nvm_guard_latch(void) {
    State *s=state();
    if(!s)return FX_STATE;
    for(uint32_t spins=0u;spins<6000u;++spins) {
        uint32_t cur=atomic_load_explicit(&s->nvm_guard_latched,memory_order_acquire);
        if(cur==1u)return FX_OK;
        if(cur==2u){(void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(1u);continue;}
        uint32_t zero=0u;
        if(atomic_compare_exchange_weak_explicit(&s->nvm_guard_latched,&zero,2u,
                memory_order_acq_rel,memory_order_acquire)) {
            int rc=FX_OK;
#ifdef FX_CARD_PORT_INPUTS
            rc=fx_card_port_nvm_on_latch();
#endif
            if(rc!=FX_OK) {
                atomic_store_explicit(&s->nvm_guard_latched,0u,memory_order_release);
                return rc;
            }
            __asm__ volatile("dmb ish":::"memory");
            atomic_store_explicit(&s->nvm_guard_latched,1u,memory_order_release);
            return FX_OK;
        }
    }
    return FX_BUSY;
}
int fx_port_nvm_guard_active(void) {
    State *s=state();
    return s && atomic_load_explicit(&s->nvm_guard_latched,memory_order_acquire)==1u;
}
void fx_native_module_fault(FxPlatformOwner *owner,FxResult error) {
    if(error==FX_OK)error=FX_INTEGRITY;
    int latched=fx_owner_latch_fault(owner,error);
    if(!latched)return;
    State *s=state();if(!s || !owner)return;
    uint32_t count=atomic_load_explicit(&s->modules,memory_order_acquire);
    int found=0,stop_edge=0;
    for(uint32_t i=0u;i<count;++i) {
        if(s->owners && s->owners[i]==owner) {
            found=1;
            if(s->residents && s->residents[i])
                stop_edge=fx_resident_request_stop_edge(s->residents[i],1u);
            else if(s->workers && s->workers[i])
                fx_z63_worker_shutdown(s->workers[i]);
            break;
        }
    }
    if(latched==1 || stop_edge || !found) {
        uintptr_t cb=atomic_load_explicit(&owner->wake_callback,memory_order_acquire);
        if(cb && owner->wake_context==&s->loader_wait) {
            fx_platform_wake(owner);
        } else {
            if(s->loader_wait.initialized)fx_worker_wait_signal(&s->loader_wait);
            if(cb)fx_platform_wake(owner);
        }
    }
}
FxHookRegistry *fx_native_hooks(void) {State *s=state();return s?&s->hooks:0;}
FxAccountState *fx_native_shared_accounts(void){State *s=state();return s && atomic_load_explicit(&s->accounting.ready,memory_order_acquire)?&s->accounting.state:0;}
FxCapacityRegistry *fx_native_capacity_registry(void){State *s=state();return s && atomic_load_explicit(&s->capacity_registry.ready,memory_order_acquire)?&s->capacity_registry:0;}
FxNativeMappingRegistry *fx_native_mappings(void) {State *s=state();return s?&s->mappings:0;}
FxModuleBus *fx_native_module_bus(void) {
    State *s=state();if(!s)return 0;
    FxModuleBus *b=atomic_load_explicit(&s->bus,memory_order_acquire);if(b)return b;
    b=allocate((uint32_t)sizeof(*b));if(!b)return 0;memset(b,0,sizeof(*b));
    if(atomic_load_explicit(&s->accounting.ready,memory_order_acquire))b->metadata=fx_account_observer(&s->accounting.bus);
    b->owner_queue=fx_account_bus_queues;fx_allocation_observe(b->metadata,(uint32_t)sizeof(*b),FX_ALLOC_REQUESTED);
    if(fx_module_bus_init(b,(FxIndexMemory){0,map_allocate,map_release})!=FX_OK){FxAllocationObserver observer=b->metadata;map_release(0,b);fx_allocation_observe(observer,(uint32_t)sizeof(*b),FX_ALLOC_FREE_PENDING);return 0;}
    FxModuleBus *zero=0;
    if(!atomic_compare_exchange_strong_explicit(&s->bus,&zero,b,memory_order_release,memory_order_acquire)){FxAllocationObserver observer=b->metadata;map_release(0,b);fx_allocation_observe(observer,(uint32_t)sizeof(*b),FX_ALLOC_FREE_PENDING);return zero;}
    fx_allocation_observe(b->metadata,(uint32_t)sizeof(*b),FX_ALLOC_PUBLISHED);
    return b;
}
static uint32_t noop(void *p) {
    (void)p;
    return 1u;
}
static FxNativeUi *module_ui(uint32_t, int);
extern void *fx_z63_current_page(void);
uint64_t fx_z63_menu_navigate(uint32_t page);
static const FxNativeLayoutProfile ui_layout={
    (uintptr_t)fx_z63_current_page,
    (uintptr_t)FN(0x403c0d9c,uint32_t (*)(void *,uint32_t)),
    (uintptr_t)FN(0x403c0eac,void (*)(void *,uint32_t,uint32_t)),
    (uintptr_t)FN(0x403c0ffc,void (*)(void *,uint32_t,uint32_t)),
    (uintptr_t)FN(0x403c0e14,void (*)(void *)),
    (uintptr_t)FN(0x403bf82c,void (*)(void *)),
    (uintptr_t)FN(0x403bfaf0,void (*)(void *)),
    (uintptr_t)FN(0x403c1290,void (*)(void *)),
    (uintptr_t)FN(0x403bfd54,void (*)(void *))};
static const FxNativeVisibilityProfile ui_visibility={
    (uintptr_t)fx_z63_current_page,
    (uintptr_t)FN(FX_PORT_GUI_FIND_ROW,void *(*)(uint32_t,void *)),
    (uintptr_t)FN(0x404054c8,void (*)(void *,uint32_t)),
    UINT64_C(0x4032b3dc),(uintptr_t)FN(FX_PORT_GUI_ROW_CHILD,void *(*)(void *,uint32_t)),FX_PORT_GUI_ROW_STRIDE,FX_PORT_GUI_ARROW_CHILD_ID,FX_PORT_GUI_VALUE_CHILD_ID};
static const FxNativeTextProfile ui_text_profile = {
    (uintptr_t)fx_z63_current_page,FX_PORT_GUI_FIND_ROW,FX_PORT_GUI_ROW_CHILD,0x404054a8u,0x404054e8u,
    0x40337910u,0x4032b3dcu,FX_PORT_GUI_VALUE_CHILD_ID,FX_PORT_GUI_ROW_STRIDE,FX_PORT_GUI_VALUE_STRIDE,0x404056b0u,0x4032a814u,0x4032a6fcu};
static const FxNativeEvent ui_editor_events[]={
    {0x2b0u,0x4052f0a8u,0x0u,0u},
    {0x2b1u,0x4052f0acu,0x0u,0u},
    {0x2b2u,0x4052f0b0u,0x0u,0u},
    {0x2b3u,0x4052f0b4u,0x0u,0u},
    {0x2cau,0x4052f0c0u,0x0u,0u},
    {0x2cbu,0x4052f0c4u,0x0u,0u},
    {0x2ccu,0x4052f0c4u,0x403c2d14u,0u},
    {0x2cdu,0x4052f0c0u,0x403c2d14u,0u},
    {0x2dbu,0x4052f0fcu,0x0u,0u},
    {0x2deu,0x4052f100u,0x0u,0u},
    {0x334u,0x4052f108u,0x0u,0u},
    {0x336u,0x4052f10cu,0x0u,0u},
};
static const FxNativeUiEditorProfile ui_editor_profile={
    (const FxNativePage *)(uintptr_t)UINT64_C(0xa029140d0),ui_editor_events,
    12u,0x2dcu,0x2abu,0x338u,
    0x4063cc9cu,0x4063f0b8u,0x40534e74u,0x403c3384u,(uintptr_t)fx_z63_current_page};
static const FxNativeUiReaderProfile ui_reader_profile={{(uintptr_t)fx_z63_current_page,FX_PORT_GUI_FIND_ROW,0x40337910u,FX_PORT_GUI_MARK_DIRTY,0x40332accu,0x4033082cu,FX_PORT_GUI_TITLE_CHILD_ID},0x4032a814u,0x4032a6fcu,720u,480u};
static const FxNativeTitleProfile ui_title={(uintptr_t)fx_z63_current_page,FX_PORT_GUI_FIND_ROW,0x40337910u,FX_PORT_GUI_MARK_DIRTY,0x40332accu,0x4033082cu,FX_PORT_GUI_TITLE_CHILD_ID};
static const FxNativeDialogStyle ui_dialog={
    (const FxNativeDescriptor *)(uintptr_t)UINT64_C(0xa028c17c0),
    (const FxNativeRow *)(uintptr_t)UINT64_C(0x43b35004),340u,2u};
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void){State *s=state();return s?&s->ui_dispatch:0;}
const uint32_t fx_native_ui_dispatch_metadata[10]={0x46585544u,2u,offsetof(State,ui_dispatch),sizeof(FxNativeUiDispatch),
    offsetof(FxNativeUiDispatch,task),offsetof(FxNativeUiDispatch,pending),offsetof(FxNativeUiDispatch,running),
    offsetof(FxNativeUiDispatch,submitted),offsetof(FxNativeUiDispatch,completed),offsetof(FxNativeUiDispatch,last_task)};
FxResult fx_native_apps_flush_native(void) {
    if(!menu_ui_ready())return FX_EMPTY;
    void *mutex=(void *)(uintptr_t)FX_PORT_GUI_MUTEX;
    FN(FX_PORT_GUI_LOCK_FN,void (*)(void *))(mutex);
    FxNativePage *page=(FxNativePage *)fx_z63_current_page();uint32_t destination=0u;
    FxResult result=fx_native_apps_prepare_navigation(fx_native_apps_domain(),page,&destination);
    FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
    if(destination){(void)fx_z63_menu_navigate(destination);return FX_OK;}
    return result;
}
FxResult fx_native_ui_flush_owner(FxPlatformOwner *owner) {
    if(!menu_ui_ready())return FX_EMPTY;
    void *mutex=(void *)(uintptr_t)FX_PORT_GUI_MUTEX;
    FN(FX_PORT_GUI_LOCK_FN,void (*)(void *))(mutex);
    FxNativePage *page=(FxNativePage *)fx_z63_current_page();
    FxNativeUi *ui=page?fx_native_ui_find_page(page->identity>>16):0;
    if(ui && ui->owner==owner) {
        uint32_t destination=0u;FxResult redirect=fx_native_ui_retirement_target(ui,page->identity>>16,&destination);
        if(redirect==FX_EMPTY)redirect=fx_native_ui_prepare_navigation(ui,page,&destination);
        if(redirect!=FX_EMPTY) {
            FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
            if(redirect!=FX_OK)return redirect;
            (void)fx_z63_menu_navigate(destination);
            fx_native_ui_refresh_owner(owner);return FX_OK;
        }
    }
    uint32_t changed=0u;
    FxResult refreshed=ui && ui->owner==owner?fx_native_ui_trace(ui,1u,0u,fx_native_ui_recover_values(ui,page->identity>>16,&changed)):FX_EMPTY;
    int repaint=refreshed==FX_OK;
    uint32_t painted=0u;
    if(repaint) {
        const FxNativeDescriptor *d=(const FxNativeDescriptor *)page->descriptor;
        const FxNativeRow *rows=(const FxNativeRow *)d->rows;
        if(changed&FX_NATIVE_UI_TITLE) {
            if(fx_native_ui_trace(ui,2u,0u,fx_native_title_prepare(&ui_title,page))!=FX_OK)repaint=0;
            else painted=1u;
        }
        if(changed&FX_NATIVE_UI_STRUCTURE) {
            for(uint32_t i=0;i<d->count;++i) {
                uint32_t row=rows[i].word[6];int enabled=1;
                int visible=fx_native_ui_row_visible(ui,page->identity>>16,row);
                uint32_t value=fx_native_ui_value(ui,row,&enabled);
                if(fx_native_ui_trace(ui,3u,0u,fx_native_row_visibility(&ui_visibility,page,rows[i].word[6],
                    visible))!=FX_OK ||
                   fx_native_ui_trace(ui,4u,0u,fx_native_row_arrow(&ui_visibility,page,rows[i].word[6],
                    visible && fx_native_ui_row_submenu(ui,rows[i].word[6])))!=FX_OK ||
                   fx_native_ui_trace(ui,5u,0u,fx_native_row_value_visibility(&ui_visibility,page,row,visible && value))!=FX_OK)repaint=0;
            }
            if(repaint && fx_native_ui_trace(ui,6u,0u,fx_native_ui_order_page(ui,page))!=FX_OK)repaint=0;
            if(repaint && fx_native_ui_trace(ui,7u,0u,fx_native_row_reflow(&ui_layout,page))!=FX_OK)repaint=0;
        }
        uint32_t repaint_rows=fx_native_ui_repaint_rows(ui,page,changed);
        for(uint32_t i=0;i<d->count && repaint;++i) {
            uint32_t row_id=rows[i].word[6];int enabled=1;
            if(!(changed&FX_NATIVE_UI_STRUCTURE) && repaint_rows!=UINT32_MAX && (i>=32u || !(repaint_rows&(1u<<i))))continue;
            uint32_t value_id=fx_native_ui_value(ui,row_id,&enabled);
            if(fx_native_ui_trace(ui,8u,row_id,fx_native_text_prepare(&ui_text_profile,page,row_id,rows[i].word[0],value_id,enabled,ui))!=FX_OK) {
                repaint=0;continue;
            }
            void *row=FN(FX_PORT_GUI_FIND_ROW,void *(*)(uint32_t,void *))(row_id,fx_native_page_rows(page));
            if(row) {
                FN(FX_PORT_GUI_MARK_DIRTY,void (*)(void *,uint32_t))(row,1u);
                void *value=FN(FX_PORT_GUI_ROW_CHILD,void *(*)(void *,uint32_t))(row,FX_PORT_GUI_VALUE_CHILD_ID);
                if(value)FN(FX_PORT_GUI_MARK_DIRTY,void (*)(void *,uint32_t))(value,1u);
                painted=1u;
            }
        }
        if(repaint && painted) {
            FxNativeMenuDrawProfile draw={0x4040a4b0u,0x40332240u,0x40404a08u,0x404087acu,0x40c79d80u,FX_PORT_GUI_FIND_ROW,FX_PORT_GUI_TITLE_CHILD_ID,(uintptr_t)fx_native_backdrop_restore};
            if(changed&FX_NATIVE_UI_STRUCTURE)draw.restore=(uintptr_t)fx_native_menu_restore;
            if(fx_native_ui_trace(ui,9u,0u,fx_native_menu_draw(&draw,page))!=FX_OK)repaint=0;
        }
    }
    uint32_t revision=repaint?ui->revision:0u;
    if(repaint && painted)FN(FX_PORT_GUI_COMPOSITOR_SUBMIT,void (*)(void *,uint32_t,uint32_t))
        ((void *)(uintptr_t)FX_PORT_GUI_COMPOSITOR_CTX,3u,7u);
    if(repaint)(void)fx_native_ui_trace(ui,10u,0u,fx_native_ui_presented(ui,revision));
    FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
    return repaint?FX_OK:refreshed==FX_OK?FX_BUSY:refreshed;
}
static int z63_id_equal(const char *a,const char *b) {
    if(!a || !b)return 0;
    for(uint32_t i=0u;i<FX_MODULE_ID_BYTES;++i){if(a[i]!=b[i])return 0;if(!a[i])return 1;}
    return 1;
}
uint32_t fx_native_module_loaded(const char *id) {
    State *s=state();if(!s || atomic_load(&s->phase)!=2u)return 0u;
    uint32_t count=atomic_load_explicit(&s->modules,memory_order_acquire);
    for(uint32_t i=0;i<count;++i)if(s->residents[i] && z63_id_equal(fx_resident_identity(s->residents[i]),id))
        return fx_resident_phase(s->residents[i])==FX_RESIDENT_RUNNING?1u:0u;
    for(uint32_t i=0;i<count;++i)if(s->workers[i] && z63_id_equal(fx_z63_worker_identity(s->workers[i]),id)) {
        uint32_t phase=fx_z63_worker_phase(s->workers[i]);
        return phase==FX_Z63_WORKER_ACTIVE || phase==FX_Z63_WORKER_FINISHED?1u:0u;
    }
    return 0u;
}
static uint32_t page_opened(void *context) {
    FxNativePage *page = context;
    State *s = state();
    if (!s || !page)
        return 1u;
    if(page==&s->core.page && atomic_load(&s->startup.phase)==FX_STARTUP_IO_ERROR)
        atomic_store(&s->startup.inspect_requested,1u);
    (void)fx_native_ui_page_open(page);
    FxNativeUi *u = fx_native_ui_find_page(page->identity >> 16);
    if(u && !fx_native_ui_page_matches(u,page))return 1u;
    /* Original C2.01 value object uses child 0x4dc0 and row children +0x128;
     * other models' child IDs are deliberately not reused. */
    const FxNativeDescriptor *d = (const FxNativeDescriptor *)page->descriptor;
    const FxNativeRow *rows = (const FxNativeRow *)d->rows;
    for (uint32_t i = 0; i < d->count; ++i) {
        uint32_t row = rows[i].word[6], value = 0;
        int enabled = 1;
        if(u) {
            int visible=fx_native_ui_row_visible(u,page->identity>>16,row);
            (void)fx_native_row_visibility(&ui_visibility,page,row,visible);
            (void)fx_native_row_arrow(&ui_visibility,page,row,visible && fx_native_ui_row_submenu(u,row));
            uint32_t value_id=fx_native_ui_value(u,row,&enabled);
            (void)fx_native_row_value_visibility(&ui_visibility,page,row,visible && value_id);
        }
        if (u)
            value = fx_native_ui_value(u, row, &enabled);
        else if(row>=0x7b00u && row<=0x7b14u)value=fx_native_apps_value(s->apps,page,row,&enabled);
        else if(row==FX_ABOUT_ROW_OVERVIEW)value=ABOUT_TEXT_BASE+6u;
        else if(row==FX_ABOUT_READER_PREV){FxAboutState *ab=atomic_load_explicit(&s->about,memory_order_acquire);enabled=fx_about_reader_enabled(ab,0u);}
        else if(row==FX_ABOUT_READER_NEXT){FxAboutState *ab=atomic_load_explicit(&s->about,memory_order_acquire);enabled=fx_about_reader_enabled(ab,1u);}
        else if(row==0x7ff5u) {
            value=TEXT+10u;
            uint32_t phase=atomic_load(&s->startup.phase);
            enabled=fx_startup_enable_interactive(fx_startup_service_shutting_down(&s->startup),phase);
        } else if(row==0x7ff7u) {
            value=TEXT+(atomic_load(&s->ptp.enabled)?14u:15u);
            enabled=fx_z63_menu_ptp_active();
#ifdef FX_CARD_PORT_INPUTS
        } else if(row==0x7ff8u) {
            value=TEXT+(!atomic_load(&s->safe_format_off)?14u:15u);
            enabled=1;
        } else if(row==0x7ffau) {
            uint32_t nst=fx_card_port_nvm_status((int)atomic_load_explicit(&s->clear_nvm_requested,memory_order_acquire));
            value=TEXT+(nst==FX_NVM_STATUS_VIRTUAL?6u:nst==FX_NVM_STATUS_CLEARING?8u:
                        nst==FX_NVM_STATUS_CLEARED?9u:nst==FX_NVM_STATUS_VOLATILE?3u:13u);
            enabled=0;
        } else if(row==0x7ffbu) {
            enabled=!fx_startup_service_shutting_down(&s->startup) &&
                fx_port_nvm_guard_active() && !atomic_load_explicit(&s->clear_nvm_requested,memory_order_acquire);
#endif
        } else if(row==0x7ff9u) {
            enabled=!fx_startup_service_shutting_down(&s->startup) &&
                atomic_load(&s->startup.phase)==FX_STARTUP_IO_ERROR &&
                atomic_load(&s->startup.error)==(uint32_t)FX_INTEGRITY;
        }
        (void)fx_native_text_prepare(&ui_text_profile, page, row, rows[i].word[0], value, enabled,u);
    }
    if(u)(void)fx_native_row_reflow(&ui_layout,page);
    return 1u;
}
static void refresh_core(State *s) {
    if(!s || !atomic_load_explicit(&s->menu_attached,memory_order_acquire))return;
    /* C2.01 uses this exact Nikon GUI mutex with these lock/unlock
     * functions. Draw the current content directly: the stock page-family
     * helper can repaint a different ancestor when extensions own the leaf.
     * A worker must acquire that exclusion before touching cached GUI text;
     * changing phase alone leaves the already rendered Ready string stale. */
    void *mutex=(void *)(uintptr_t)FX_PORT_GUI_MUTEX;
    FN(FX_PORT_GUI_LOCK_FN,void (*)(void *))(mutex);
    int repaint=fx_z63_current_page()==&s->core.page;
    if(repaint) {
        (void)page_opened(&s->core.page);
        void *content=(void *)s->core.page.content;
        const FxNativeDescriptor *d=(const FxNativeDescriptor *)s->core.page.descriptor;
        const FxNativeRow *rows=(const FxNativeRow *)d->rows;
        for(uint32_t i=0;i<d->count;++i) {
            void *row=FN(FX_PORT_GUI_FIND_ROW,void *(*)(uint32_t,void *))(rows[i].word[6],content);
            if(!row)continue;
            FN(FX_PORT_GUI_MARK_DIRTY,void (*)(void *,uint32_t))(row,1u);
            if(rows[i].word[6]==0x7ff5u || rows[i].word[6]==0x7ff7u || rows[i].word[6]==0x7ff8u || rows[i].word[6]==0x7ffau) {
                void *value=FN(FX_PORT_GUI_ROW_CHILD,void *(*)(void *,uint32_t))(row,FX_PORT_GUI_VALUE_CHILD_ID);
                if(value)FN(FX_PORT_GUI_MARK_DIRTY,void (*)(void *,uint32_t))(value,1u);
            }
        }
        /* Like module UI, use Nikon's dispatcher to bind each original
         * target. A lower painter assumes a prior binding; drawing ancestors
         * into that target can erase cached labels on the current leaf. */
        void *canvases[2]={(void *)s->core.page.surface,(void *)s->core.page.content};
        for(uint32_t i=0;i<2u;++i)if(canvases[i]) {
            FN(0x4040a4b0,void (*)(void *,uint32_t))(canvases[i],1u);
            (void)FN(0x40332240,uint32_t (*)(void *,void *,void *))(canvases[i],0,0);
        }
    }
    if(repaint)FN(FX_PORT_GUI_COMPOSITOR_SUBMIT,void (*)(void *,uint32_t,uint32_t))
        ((void *)(uintptr_t)FX_PORT_GUI_COMPOSITOR_CTX,3u,7u);
    FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
}
static FxNativeUi *module_ui(uint32_t index,int create) {
    (void)create;State *s=state();if(!s)return 0;
    if(index==UINT32_MAX) {
        if(!s->management)return 0;int ready=atomic_load(&s->phase)==2u;
        for(uint32_t i=0;i<atomic_load(&s->modules);++i) {
            if(s->residents[i] && fx_resident_phase(s->residents[i])==FX_RESIDENT_LOADING)ready=0;
            if(s->workers[i] && fx_z63_worker_phase(s->workers[i])==FX_Z63_WORKER_LOADING)ready=0;
        }
        if(ready)fx_module_manager_ready(&s->management->manager);
        return &s->management->ui;
    }
    return index<s->ui_count?s->ui[index]:0;
}
static FxResult ui_space_text(void *context,uint32_t required) {
    return text_ensure(context,required)?FX_OK:FX_BUDGET;
}
static FxResult ui_space_ready(State *s) {
    return fx_native_ui_space_init(&s->ui_space,&s->ui_dispatch,(FxIndexMemory){0,map_allocate,map_release},
        s,ui_space_text,UI_PAGE_BASE,FX_NATIVE_EXTENSION_PAGE_LIMIT,MODULE_TEXT_BASE,MODULE_TEXT_STRIDE,
        MODULE_TEXT_BASE+FX_NATIVE_UI_OWNERS*MODULE_TEXT_STRIDE);
}
static void ui_pager_if_needed(State *s,FxNativeUi *u) {
    uint32_t count=0u;int visible=0;
    if(!u || u->source || fx_ui_presence(u->owner,&count,&visible)!=FX_OK || count<=FX_UI_CONTROLS)return;
    if(ui_space_ready(s)==FX_OK)(void)fx_native_ui_pager_enable(u,&s->ui_space);
}
static FxNativeUi *instance_ui(State *s,uint32_t index,const FxNativePage *parent) {
    FxPlatformOwner *owner=index<atomic_load_explicit(&s->modules,memory_order_acquire) && s->owners[index]?s->owners[index]:0;
    if(!owner || (owner->phase!=FX_OWNER_RUNNING && owner->phase!=FX_OWNER_FINISHED))return 0;
    FxNativeUi *cached=(FxNativeUi *)atomic_load_explicit(&owner->native_ui,memory_order_acquire);
    if(cached) {
        uint32_t pinned=0u;for(uint32_t i=0u;i<FX_NATIVE_UI_PAGES;++i)pinned|=cached->pinned[i];
        if(!pinned){cached->profile.page=parent;cached->profile.back=parent->identity>>16;}
        ui_pager_if_needed(s,cached);return cached;
    }
    if(!s->ui) {
        uint32_t count=s->capacity;if(count>FX_NATIVE_UI_OWNERS)count=FX_NATIVE_UI_OWNERS;
        if(!count)return 0;s->ui=allocate(count*(uint32_t)sizeof(*s->ui));if(!s->ui)return 0;
        memset(s->ui,0,count*sizeof(*s->ui));s->ui_capacity=count;
        fx_retained_account(fx_shared_ui_account(&s->accounting),&s->ui_vector_accounted,count*(uint32_t)sizeof(*s->ui));
    }
    if(ui_space_ready(s)!=FX_OK)return 0;
    uint32_t slot=s->ui_count;if(slot>=s->ui_capacity ||
        !text_ensure(s,MODULE_TEXT_BASE+(slot+1u)*MODULE_TEXT_STRIDE))return 0;
    FxAllocationObserver observer=fx_platform_account_observer(owner,"ui.native");
    FxNativeUi *u=allocate((uint32_t)sizeof(*u));if(!u)return 0;memset(u,0,sizeof(*u));
    fx_allocation_observe(observer,(uint32_t)sizeof(*u),FX_ALLOC_REQUESTED);
    FxNativeMenuProfile profile={parent,&s->rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX+2u],s->navigation,
        0x3f2u,0x2b2u,{0x2b3u,0x2b8u,0x2ccu,0x2dbu},FX_PORT_MENU_STAY_SELECTOR,parent->identity>>16};
    uintptr_t callbacks[5]={(uintptr_t)page_opened,(uintptr_t)fx_native_ui_page_close,UINT64_C(0x403c32c8),(uintptr_t)noop,(uintptr_t)noop};
    uint32_t controls=0u,primary_pages=FX_NATIVE_UI_PAGES;int visible=0;
    if(fx_ui_presence(owner,&controls,&visible)==FX_OK && controls>FX_UI_CONTROLS)primary_pages=2u;
    uint32_t physical=0u;
    if(fx_native_ui_space_take(&s->ui_space,primary_pages,&physical)!=FX_OK){map_release(0,u);fx_allocation_observe(observer,(uint32_t)sizeof(*u),FX_ALLOC_FREE_PENDING);return 0;}
    if(fx_native_ui_init(u,owner,&profile,allocate,physical,
        MODULE_TEXT_BASE+slot*MODULE_TEXT_STRIDE,0x8000u+slot*64u,fx_native_ui_actions_table(),fx_native_ui_options_table(),callbacks)!=FX_OK){fx_native_ui_space_rollback(&s->ui_space,physical,primary_pages);map_release(0,u);fx_allocation_observe(observer,(uint32_t)sizeof(*u),FX_ALLOC_FREE_PENDING);return 0;}
    if(primary_pages==2u)u->picker_page=physical+1u;
    u->dialog=&ui_dialog;u->editor_profile=&ui_editor_profile;u->reader_profile=&ui_reader_profile;
    u->request_refresh=fx_native_ui_refresh_owner;
    if(fx_ui_dispatch_bind_page(&s->ui_dispatch,u)!=FX_OK){fx_native_ui_space_rollback(&s->ui_space,physical,primary_pages);map_release(0,u);fx_allocation_observe(observer,(uint32_t)sizeof(*u),FX_ALLOC_FREE_PENDING);return 0;}
    fx_native_ui_identity(u,(s->residents[index]?fx_resident_identity(s->residents[index]):fx_z63_worker_identity(s->workers[index])));
    s->ui[slot]=u;s->ui_count=slot+1u;
    atomic_store_explicit(&owner->native_ui,(uintptr_t)u,memory_order_release);
    fx_allocation_observe(observer,(uint32_t)sizeof(*u),FX_ALLOC_PUBLISHED);ui_pager_if_needed(s,u);return u;
}

FxNativeApps *fx_native_apps_domain(void){State *s=state();return s?s->apps:0;}
static uint32_t apps_count(void *context){State *s=context;return atomic_load(&s->phase)==2u?atomic_load_explicit(&s->modules,memory_order_acquire):0u;}
static FxResult apps_entry(void *context,uint32_t index,const FxNativePage *parent,int selected,FxNativeAppEntry *entry) {
    State *s=context;FxPlatformOwner *owner=index<atomic_load_explicit(&s->modules,memory_order_acquire) && s->owners[index]?s->owners[index]:0;if(!owner)return FX_EMPTY;
    if(owner->phase!=FX_OWNER_RUNNING && owner->phase!=FX_OWNER_FINISHED)return FX_EMPTY;
    uint32_t controls=0u;int visible=0;FxResult present=fx_ui_presence(owner,&controls,&visible);if(present!=FX_OK)return present;
    if(controls && !visible)return FX_EMPTY;
    int legacy=0;if(!controls)return FX_EMPTY;
    if(!parent){memset(entry,0,sizeof(*entry));return FX_OK;}
    FxNativeUi *u=instance_ui(s,index,parent);if(!u)return FX_BUDGET;
    if(selected && controls && !fx_native_ui_page(u,u->page_base))return FX_BUDGET;
    if(selected && controls && !fx_native_ui_root_visible(u))return FX_EMPTY;
    *entry=(FxNativeAppEntry){u->text_base+FX_NATIVE_UI_TEXTS,legacy?u->text_base+FX_NATIVE_UI_TEXTS+1u:0u,
        legacy?(uint32_t)u->profile.stay:u->page_base,
        !fx_startup_service_shutting_down(&s->startup) && (owner->phase==FX_OWNER_RUNNING || (!legacy && owner->phase==FX_OWNER_FINISHED)),&u->app_links,u->observer};
    return FX_OK;
}
static FxResult apps_action(void *context,uint32_t index){State *s=context;return index<atomic_load(&s->modules) && s->workers[index]?fx_z63_worker_action(s->workers[index],1u):FX_EMPTY;}
static FxNativePage *apps_page(State *s,uint32_t page) {
    if(!s->apps) {
        FxNativeApps *apps=&s->apps_storage;
    FxNativeMenuProfile profile={stock(2u,SETUP),&s->rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX+2u],s->navigation,
        0x3f2u,0x2b2u,{0x2b3u,0x2b8u,0x2ccu,0x2dbu},FX_PORT_MENU_STAY_SELECTOR,SETUP};
    uintptr_t callbacks[5]={(uintptr_t)page_opened,(uintptr_t)fx_native_ui_page_close,UINT64_C(0x403c32c8),(uintptr_t)noop,(uintptr_t)noop};
        if(fx_native_apps_init(apps,&profile,callbacks,s,allocate,apps_count,apps_entry,apps_action,
            TEXT+1u,TEXT+21u,TEXT+22u,TEXT+5u,TEXT+4u,TEXT+24u,TEXT+25u)!=FX_OK)return 0;
        apps->capture_task=fx_native_ui_capture_task;
        apps->embedded=1u;apps->account=fx_shared_ui_account(&s->accounting);atomic_store_explicit(&s->apps,apps,memory_order_release);fx_native_apps_account_retained(apps);
    }
    FxNativePage *result=fx_native_apps_page(s->apps,page);
    return result;
}
static int module_text(State *s,uint32_t id,const uint16_t **text,uint32_t *bytes) {
    (void)s;
    if(fx_native_ui_pager_text(&s->ui_space,id,text,bytes))return 1;
    if(id<MODULE_TEXT_BASE)return 0;
    uint32_t slot=(id-MODULE_TEXT_BASE)/MODULE_TEXT_STRIDE,offset=(id-MODULE_TEXT_BASE)%MODULE_TEXT_STRIDE;
    FxNativeUi *u=module_ui(slot,0);static const uint16_t empty[]=u"";*text=empty;*bytes=0u;
    if(!u)return 1;
    if(offset<FX_NATIVE_UI_TEXTS){(void)fx_native_ui_text(u,id,text,bytes);return 1;}
    if(offset==FX_NATIVE_UI_TEXTS) {
        *text=u->contribution_title;uint32_t n=0u;while(n<FX_UI_TEXT_V2 && (*text)[n])++n;*bytes=n*2u;
    }
    return 1;
}

typedef struct {
    int32_t fd;
    FxFileObserver observer;
} Directory;
static FxResult dir_open(void *context) {
    Directory *d = context;
    d->fd = -1;
    char dir[12] = "A:\\FENESTRA";
    dir[0] = fx_port_active_drive();
    uint32_t r = fx_port_card_dir_open(dir, &d->fd);
    return r == UINT32_C(0x80000010) ? FX_EMPTY : r || d->fd < 0 ? FX_IO : FX_OK;
}
static uint32_t u32(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
static FxResult dir_next(void *context, FxModuleDirectoryEntry *out) {
    Directory *d = context;
    uint8_t data[0x220] __attribute__((aligned(8))) = {0};
    uint32_t r = fx_port_card_dir_next(d->fd, data);
    if (r == UINT32_C(0x80000030))
        return FX_EMPTY;
    if (r)
        return FX_IO;
    memset(out, 0, sizeof(*out));
    out->attributes = data[0x20e];
    out->bytes = (uint64_t)u32(data + 0x218) | (uint64_t)u32(data + 0x21c) << 32;
    fx_port_decode_module_dirent_name(data, out->name, FX_MODULE_FILE_BYTES);
    return FX_OK;
}
static FxResult dir_close(void *context) {
    Directory *d = context;
    uint32_t r = FN(FX_PORT_CARD_DIR_CLOSE, uint32_t (*)(int32_t))(d->fd);
    d->fd = -1;
    return r ? FX_CLOSE : FX_OK;
}
static FxResult module_read(void *context, const char *file, uint8_t *out, uint32_t capacity,
                            uint32_t *bytes) {
    Directory *directory=context;
    *bytes = 0;
    if (!fx_service_name(file, FX_MODULE_FILE_BYTES, 1) || !capacity || capacity > FX_NATIVE_MODULE_PACKAGE_LIMIT+1u)
        return FX_ARGUMENT;
    char path[96] = "A:\\FENESTRA\\";
    path[0] = fx_port_active_drive();
    uint32_t n = 0;
    while (n < FX_MODULE_FILE_BYTES && file[n])
        ++n;
    memcpy(path + 12u, file, n + 1u);
    int32_t fd = fx_port_card_open(path, 0, 0);
    FxCapacityClaim claim=fx_file_observe_open(directory->observer,fd);
    if (fd < 0)
        return FX_IO;
    uint32_t error = 0, calls = 0u;
    while (*bytes < capacity) {
        if (++calls > FX_READ_CALL_LIMIT * 64u) { error = 1; break; }
        uint32_t done = 0, room = capacity - *bytes;
        error = FN(FX_PORT_CARD_READ, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(fd, out + *bytes, room,
                                                                                    &done);
        if (error || done > room) {
            error = 1;
            break;
        }
        *bytes += done;
        if (!done)
            break;
    }
    uint32_t closed = FN(FX_PORT_CARD_CLOSE, uint32_t (*)(int32_t))(fd);
    fx_file_observe_close(directory->observer,&claim,closed);
    return closed ? FX_CLOSE : error ? FX_IO : FX_OK;
}
static void *index_allocate(void *context,uint32_t bytes){(void)context;return allocate(bytes);}
static void index_release(void *context,void *memory){(void)context;FN(FX_PORT_HEAP_RELEASE,void (*)(void *))(memory);}
typedef struct {
    Directory *dir;
    const char *file;
    int32_t fd;
    FxCapacityClaim claim;
    uint8_t hdr[FX_MODULE_HEADER_MAX];
    uint32_t hdr_bytes;
} SingleOpenCtx;
static void single_open_close(SingleOpenCtx *sc) {
    if(sc->fd>=0) {
        uint32_t closed=FN(FX_PORT_CARD_CLOSE,uint32_t (*)(int32_t))(sc->fd);
        fx_file_observe_close(sc->dir->observer,&sc->claim,closed);
        sc->fd=-1;
    }
}
static FxResult single_open_preflight(SingleOpenCtx *sc,Directory *dir,FxDiscoveredModule *entry,
                                      const uint8_t firmware[32],uint64_t capabilities) {
    memset(sc,0,sizeof(*sc));sc->dir=dir;sc->file=entry->file;sc->fd=-1;
    if(!fx_service_name(entry->file,FX_MODULE_FILE_BYTES,1) ||
       entry->bytes<=FX_MODULE_HEADER || entry->bytes>FX_NATIVE_MODULE_PACKAGE_LIMIT)return FX_ARGUMENT;
    char path[96]="A:\\FENESTRA\\";
    path[0]=fx_port_active_drive();
    uint32_t n=0;while(n<FX_MODULE_FILE_BYTES && entry->file[n])++n;
    memcpy(path+12u,entry->file,n+1u);
    sc->fd=fx_port_card_open(path,0,0);
    sc->claim=fx_file_observe_open(dir->observer,sc->fd);
    if(sc->fd<0)return FX_IO;
    uint32_t want=entry->bytes<FX_MODULE_HEADER_MAX?entry->bytes:FX_MODULE_HEADER_MAX;
    uint32_t calls=0u;
    while(sc->hdr_bytes<want) {
        if(++calls>FX_READ_CALL_LIMIT){single_open_close(sc);return FX_IO;}
        uint32_t done=0u,room=want-sc->hdr_bytes;
        uint32_t err=FN(FX_PORT_CARD_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *))(sc->fd,sc->hdr+sc->hdr_bytes,room,&done);
        if(err || done>room){single_open_close(sc);return FX_IO;}
        if(!done)break;
        sc->hdr_bytes+=done;
    }
    if(sc->hdr_bytes<FX_MODULE_HEADER){single_open_close(sc);return FX_BOUNDS;}
    FxModule meta;
    FxResult chk=fx_module_preflight_metadata(sc->hdr,sc->hdr_bytes,entry->bytes,firmware,capabilities,&meta,0);
    if(chk!=FX_OK || (meta.entry_abi!=FX_MODULE_ENTRY_SERVICES && meta.entry_abi!=FX_MODULE_ENTRY_NATIVE) ||
       (meta.required_capabilities&~capabilities)!=0u) {
        single_open_close(sc);
        return chk!=FX_OK?chk:FX_CAPABILITY;
    }
    entry->image_bytes=meta.bytes;entry->required=(uint32_t)meta.required_capabilities;
    entry->optional=meta.optional_capabilities;entry->stacks=meta.stacks;entry->entry_abi=meta.entry_abi;
    entry->period_ms=meta.period_ms?meta.period_ms:FX_MODULE_PERIOD_DEFAULT;
    entry->budget_ms=meta.budget_ms?meta.budget_ms:FX_MODULE_BUDGET_DEFAULT;
    entry->preflight_only=1u;
    return FX_OK;
}
static int single_open_same_name(const char *a,const char *b) {
    if(!a || !b)return 0;
    for(uint32_t i=0u;i<FX_MODULE_FILE_BYTES;++i){if(a[i]!=b[i])return 0;if(!a[i])return 1;}
    return 0;
}
static FxResult single_open_read(void *context,const char *file,uint8_t *out,uint32_t capacity,uint32_t *bytes) {
    SingleOpenCtx *sc=context;*bytes=0u;
    if(sc->fd<0 || !single_open_same_name(file,sc->file) || capacity<sc->hdr_bytes)
        return module_read(sc->dir,file,out,capacity,bytes);
    memcpy(out,sc->hdr,sc->hdr_bytes);*bytes=sc->hdr_bytes;
    uint32_t error=0u,calls=0u;
    while(*bytes<capacity) {
        if(++calls>FX_READ_CALL_LIMIT*64u){error=1u;break;}
        uint32_t done=0u,room=capacity-*bytes;
        error=FN(FX_PORT_CARD_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *))(sc->fd,out+*bytes,room,&done);
        if(error || done>room){error=1u;break;}
        *bytes+=done;
        if(!done)break;
    }
    uint32_t closed=FN(FX_PORT_CARD_CLOSE,uint32_t (*)(int32_t))(sc->fd);
    fx_file_observe_close(sc->dir->observer,&sc->claim,closed);
    sc->fd=-1;
    return closed?FX_CLOSE:error?FX_IO:FX_OK;
}
typedef struct {State *state;FxZ63ModuleWorker *worker;FxPlatformOwner *owner;uint64_t ticket;} LoadWait;
static int load_cancelled(void *context){LoadWait *wait=context;return fx_startup_service_shutting_down(&wait->state->startup);}
static FxResult load_yield(void *context){
    LoadWait *wait=context;
    if(wait->state->loader_wait.initialized) {
        uint32_t expired=0u;
        if(fx_worker_wait_step(&wait->state->loader_wait,wait->ticket,10u,&expired)==FX_OK)return FX_OK;
    }
    return fx_z63_task_delay_ticks(1u);
}
static FxResult load_poll(void *context) {
    LoadWait *wait=context;
    if(wait->state->loader_wait.initialized)wait->ticket=fx_worker_wait_ticket(&wait->state->loader_wait);
    uint32_t phase=fx_z63_worker_phase(wait->worker);
    if(phase==FX_Z63_WORKER_LOADING)return FX_BUSY;
    if(phase==FX_Z63_WORKER_FAULT) {
        FxResult error=(FxResult)fx_z63_worker_error(wait->worker);
        if(error==FX_OK)error=FX_INTEGRITY;
        fx_native_module_fault(wait->owner,error);return error;
    }
    return phase==FX_Z63_WORKER_ACTIVE || phase==FX_Z63_WORKER_FINISHED?FX_OK:FX_STATE;
}
/* Thin wrapper keeps resident owners isolated from fx_schedule_resource(). */
static void resident_wake(void *context) { fx_worker_wait_signal(context); }
static FxResult resident_owner_ready(void *context,FxPlatformOwner *owner) {
    State *s=context;owner->capacity=&s->capacity_registry;
    if(s->loader_wait.initialized) {
        owner->wake_context=&s->loader_wait;
        atomic_store_explicit(&owner->wake_callback,(uintptr_t)resident_wake,memory_order_release);
    }
    return fx_ui_dispatch_register(&s->ui_dispatch,owner);
}
static void load_once(State *s) {
    if(!atomic_load_explicit(&s->accounting.ready,memory_order_acquire)) {
        (void)fx_shared_accounts_init(&s->accounting,(FxIndexMemory){0,map_allocate,map_release},(uint32_t)sizeof(*s),(uint32_t)sizeof(s->ui_dispatch.tasks));
        fx_linux_account(&s->linux,fx_account_observer(fx_shared_account_row(&s->accounting.state,"debug.linux")));
        fx_linux_account_packets(&s->linux,(FxIndexMemory){0,map_allocate,map_release},
            fx_account_observer(fx_shared_account_row(&s->accounting.state,"debug.linux.packets")),
            fx_account_observer(fx_shared_account_row(&s->accounting.state,"debug.linux.metadata")));
        if(ui_space_ready(s)==FX_OK)(void)fx_platform_capacity_init(&s->capacity_registry,&s->capacity_domains,(FxIndexMemory){0,map_allocate,map_release},
            fx_account_observer(fx_shared_account_row(&s->accounting.state,"capacity.metadata")),&s->ui_space);
        /* Initialize loader_wait strictly after capacity_registry so its RTOS event
         * flag is always accounted under rtos.events (never leaked at early boot). */
        if(!s->loader_wait.initialized) {
            (void)fx_worker_wait_init(&s->loader_wait,fx_platform_target(),10u);
            s->loader_wait.event_capacity=fx_capacity_find(&s->capacity_registry,"rtos.events");
        }
        s->hooks.page_observer=fx_account_observer(&s->accounting.pages);s->hooks.owner_account=fx_account_hook_storage;
        s->ui_dispatch.tasks.owner_account=fx_account_task_storage;
        /* Snapshot still-live immutable generations only, after Activate.
         * Publication callbacks share these tags with the GUI writer. */
        for(const FxNativeTextBank *b=atomic_load_explicit(&s->text_bank,memory_order_seq_cst);b;b=b->previous)
            fx_retained_account(fx_shared_text_account(&s->accounting),(_Atomic uint32_t *)&b->accounted,b->bytes);
        fx_native_apps_account_retained(atomic_load_explicit(&s->apps,memory_order_seq_cst));
        FxNativeModules *m=atomic_load_explicit(&s->management,memory_order_seq_cst);
        if(m){fx_retained_account(fx_shared_ui_account(&s->accounting),&s->management_accounted,(uint32_t)sizeof(*m));fx_native_ui_account_retained(&m->ui);
            (void)fx_module_manager_account(&m->manager,fx_account_observer(&s->accounting.indexes),fx_account_observer(&s->accounting.inspect));}
        if(atomic_load_explicit(&s->task_stack,memory_order_seq_cst))
            fx_retained_account(fx_shared_loader_account(&s->accounting),&s->stack_accounted,65536u+16u);
        atomic_fetch_or(&s->accounting.state.flags,FX_ACCOUNT_SEEDED);
    }
    FxModuleInventory inventory={0};
    Directory directory = {.fd=-1,.observer=fx_capacity_file_observer(&s->capacity_registry)};
    FxModuleDirectory io = {&directory, dir_open, dir_next, dir_close, module_read};
    const FxPlatform *platform = fx_platform_target();
    s->load_timing=(FxLoadTiming){.cntfrq_hz=fx_load_frq_hz()};
    uint64_t t_disc=fx_load_ticks_now();
    FxResult r = fx_modules_discover_accounted_ex(&io, platform->module_identity, FX_SDK_CAPS, s->scratch, sizeof(s->scratch),
        &inventory,(FxIndexMemory){0,index_allocate,index_release},fx_account_observer(&s->accounting.indexes),fx_account_observer(&s->accounting.inspect),FX_DISCOVER_ENUMERATE_ONLY);
    s->load_timing.discover_ticks=fx_load_ticks_now()-t_disc;
    s->load_timing.modules_enumerated=inventory.count;
    if(r==FX_OK && inventory.count>FX_MODULE_OWNER_LIMIT)r=FX_BUDGET;
    if(r==FX_OK && inventory.count) {
        uint32_t bytes=inventory.count*4u*(uint32_t)sizeof(uintptr_t);
        s->workers=allocate(bytes);
        if(!s->workers)r=FX_BUDGET;
        else {FxAllocationObserver observer=fx_account_observer(&s->accounting.loader);
            fx_allocation_observe(observer,bytes,FX_ALLOC_REQUESTED);
            memset(s->workers,0,bytes);s->services=(FxZ63Services **)(s->workers+inventory.count);
            s->residents=(FxResident **)(s->services+inventory.count);s->owners=(FxPlatformOwner **)(s->residents+inventory.count);s->capacity=inventory.count;
            fx_allocation_observe(observer,bytes,FX_ALLOC_PUBLISHED);}
    }
    if (r != FX_OK && r != FX_EMPTY) {
        atomic_store(&s->error, (uint32_t)r);
        atomic_store(&s->phase, 3u);
    } else {
        for (uint32_t i = 0; i < inventory.count && !fx_startup_service_shutting_down(&s->startup); ++i) {
            FxDiscoveredModule *entry = &inventory.entries[i];
            if (!entry->enabled) {
                atomic_store_explicit(&s->modules,i+1u,memory_order_release);
                continue;
            }
            SingleOpenCtx sc;
            uint64_t t_pre=fx_load_ticks_now();
            FxResult pre_r=single_open_preflight(&sc,&directory,entry,platform->module_identity,FX_SDK_CAPS);
            s->load_timing.preflight_ticks+=fx_load_ticks_now()-t_pre;
            if(pre_r!=FX_OK) {
                atomic_store_explicit(&s->modules,i+1u,memory_order_release);
                continue;
            }
            int nvm_rc=fx_port_nvm_guard_latch();
            if(nvm_rc!=FX_OK) {
                single_open_close(&sc);
                atomic_store(&s->error,(uint32_t)nvm_rc);
                atomic_store(&s->phase,3u);
                break;
            }
            ++s->load_timing.modules_accepted;
            if(entry->entry_abi==FX_MODULE_ENTRY_NATIVE) {
                FxResidentHost host=fx_native_resident_host(platform);host.context=s;host.prepare_owner=resident_owner_ready;
                FxModuleDirectory single_io={&sc,dir_open,dir_next,dir_close,single_open_read};
                uint64_t t_res=fx_load_ticks_now();
                FxResult mod_r=fx_resident_start(&s->residents[i],platform,entry,i+1u,1u,&single_io,host);
                s->load_timing.start_ticks+=fx_load_ticks_now()-t_res;
                single_open_close(&sc);
                if(mod_r==FX_OK)++s->load_timing.single_open_hits;
                if(s->residents[i])s->owners[i]=fx_resident_owner(s->residents[i]);
                atomic_store_explicit(&s->modules,i+1u,memory_order_release);
                if(s->residents[i] && (mod_r!=FX_OK || atomic_load_explicit(&s->owners[i]->phase,memory_order_acquire)==FX_OWNER_FAULT)) {
                    fx_resident_request_stop(s->residents[i],1u);
                    if(s->loader_wait.initialized)fx_worker_wait_signal(&s->loader_wait);
                }
                continue;
            }
            single_open_close(&sc);
            FxExecLayout layout;
            FxResult mod_r=fx_z63_session_layout_stacks(entry->bytes,entry->image_bytes,entry->stacks,&layout);
            if(mod_r!=FX_OK){atomic_store_explicit(&s->modules,i+1u,memory_order_release);continue;}
            uint32_t bytes = fx_z63_worker_bytes(), session_bytes = layout.bytes + 4096u;
            void *w = allocate(bytes), *session = allocate(session_bytes);
            FxZ63Services *services = allocate((uint32_t)sizeof(*services));
            if (!w || !session || !services) {
                /* Nothing has been initialized, registered or handed to a
                 * task. These allocations have no escaping references. */
                if(w)index_release(0,w);
                if(session)index_release(0,session);
                if(services)index_release(0,services);
                atomic_store_explicit(&s->modules,i+1u,memory_order_release);
                continue;
            }
            memset(w, 0, bytes);
            /* Zero header/tables/stacks/api/exchange up to layout.image; skip multi-MB image zeroing (O5). */
            uintptr_t sbase=((uintptr_t)session+4095u)&~(uintptr_t)4095u;
            memset(session, 0, (size_t)(sbase-(uintptr_t)session)+(size_t)layout.image);
            memset(services, 0, sizeof(*services));
            uint32_t caps = (entry->required | entry->optional) & FX_SDK_CAPS;
            s->owners[i]=&services->platform;
            s->services[i]=services; /* Retain failed-start ownership as well. */
            mod_r=fx_runtime_accounts_init(&services->accounting,i+1u,1u,(FxIndexMemory){0,map_allocate,map_release});
            if(mod_r==FX_OK)services->accounting.state.shared=&s->accounting.state;
            if(mod_r==FX_OK)(void)fx_account_acquire(&services->accounting.allocation,(uint64_t)bytes+session_bytes+sizeof(*services),3u,1u);
            if(mod_r==FX_OK)mod_r = fx_z63_services_init(services, i + 1u, 1u, caps);
            if(mod_r==FX_OK)services->platform.accounting=&services->accounting.state;
            if(mod_r==FX_OK)services->platform.capacity=&s->capacity_registry;
            if(mod_r==FX_OK)fx_account_owner_bind(&services->platform);
            if(mod_r==FX_OK)mod_r=fx_ui_dispatch_register(&s->ui_dispatch,&services->platform);
            if (mod_r != FX_OK) {
                atomic_store_explicit(&s->modules,i+1u,memory_order_release);
                fx_native_module_fault(&services->platform, mod_r);
                continue;
            }
            uint64_t t_st=fx_load_ticks_now();
            mod_r = fx_z63_worker_start_wait(w, bytes, session, session_bytes, entry, i + 1u, 1u, caps,
                                    (FxServiceBackend){services, fx_z63_service_call, fx_z63_service_stop},
                                    &s->loader_wait, &s->workers[i]);
            s->load_timing.start_ticks+=fx_load_ticks_now()-t_st;
            atomic_store_explicit(&s->modules,i+1u,memory_order_release);
            if(mod_r!=FX_OK) {
                fx_native_module_fault(&services->platform, mod_r);
                continue;
            }
            /* Package scratch has been released before ACTIVE. Keep startup
             * scratch bounded even when two large native reads would overlap. */
            LoadWait wait={s,s->workers[i],&services->platform,0u};
            uint64_t t_wt=fx_load_ticks_now();
            mod_r=fx_load_sequence_wait((FxLoadSequence){&wait,load_poll,load_yield,load_cancelled});
            s->load_timing.wait_ticks+=fx_load_ticks_now()-t_wt;
            if(mod_r==FX_INTERRUPTED && fx_startup_service_shutting_down(&s->startup))break;
        }
        uint32_t loading=1u;
        (void)atomic_compare_exchange_strong(&s->phase,&loading,2u);
    }
    /* Every started worker owns a copied descriptor and identity. */
    fx_modules_destroy(&inventory);
    if(!fx_startup_service_shutting_down(&s->startup))refresh_core(s);
}
static FxResult start_modules(void *context) {
    State *s=context;
    if(fx_startup_service_shutting_down(&s->startup))return FX_STATE;
    if(s->management) {
        FxResult r=fx_module_manager_freeze(&s->management->manager);
        if(r!=FX_OK)return r;
    }
    uint32_t zero=0;
    if(!atomic_compare_exchange_strong(&s->activation,&zero,1u))return FX_STATE;
    atomic_store(&s->phase,1u);
    load_once(s);
    return atomic_load(&s->phase)==2u?FX_OK:FX_IO;
}
static FxResult startup_health(void *context) {
    State *s=context;
    uint32_t mphase=atomic_load_explicit(&s->phase,memory_order_acquire);
    if(mphase<2u)return FX_BUSY;
    if(mphase>2u) {
        uint32_t err=atomic_load_explicit(&s->error,memory_order_acquire);
        return err?(FxResult)err:FX_IO;
    }
    int pending=0;
    for(uint32_t i=0;i<atomic_load(&s->modules);++i) {
        if(s->residents[i]) {
            uint32_t phase=fx_resident_phase(s->residents[i]);
            if(phase==FX_RESIDENT_LOADING)pending=1;
            continue;
        }
        if(!s->workers[i])continue;
        uint32_t phase=fx_z63_worker_phase(s->workers[i]);
        if(phase==FX_Z63_WORKER_LOADING)pending=1;
    }
    return pending?FX_BUSY:FX_OK;
}
static FxResult startup_stop(void *context, uint32_t ep) {
    State *s=context;
    if(!fx_sd_same_active(&s->startup.shutdown_epoch,ep))
        return FX_BUSY;
    if(s->management)fx_module_manager_shutdown(&s->management->manager);
    fx_ptp_enable(&s->ptp,0);
    FxObservation *obs=fx_z63_menu_observation(0);
    if(obs)fx_observation_cancel(obs,FX_OBS_LOCAL_REVOKE);
    fx_linux_revoke();
    int pending=!fx_rtos_quiesced() || !fx_linux_quiesced() || (obs && !fx_observation_quiesced(obs));
    for(uint32_t i=0;i<atomic_load(&s->modules);++i) {
        if(s->residents[i]) {
            FxResident *res=s->residents[i];
            fx_resident_request_stop(res,0u);
            FxResult pr=fx_resident_poll(res);
            FxPlatformOwner *ro=fx_resident_owner(res);
            fx_native_scene_poll(ro);
            uint32_t rph=fx_resident_phase(res);
            if(pr==FX_BUSY || fx_native_scene_needs_poll(ro) || (rph!=FX_RESIDENT_STOPPED && rph!=FX_RESIDENT_FAULT))pending=1;
            continue;
        }
        if(!s->workers[i])continue;
        fx_z63_worker_shutdown(s->workers[i]);
        if(s->services && s->services[i] && fx_native_scene_needs_poll(&s->services[i]->platform))
            pending=1;
        if(!fx_z63_worker_quiesced(s->workers[i]))pending=1;
    }
    if(pending)return FX_BUSY;
#ifdef FX_CARD_PORT_INPUTS
    if(atomic_load_explicit(&s->nvm_guard_latched,memory_order_acquire)==1u) {
        if(!fx_sd_cleanup_open(&s->startup.shutdown_epoch,ep))
            return FX_TIMEOUT;
        int nvm_rc=FX_BUSY;
        for(uint32_t i=0u;i<250u && fx_sd_cleanup_open(&s->startup.shutdown_epoch,ep);++i) {
            nvm_rc=fx_card_port_nvm_poll(0u, 1);
            if(nvm_rc!=FX_BUSY)break;
            (void)fx_z63_task_delay_ticks(2u);
        }
        if(nvm_rc==FX_BUSY)return FX_TIMEOUT;
        if(nvm_rc!=FX_OK)return (FxResult)nvm_rc;
    }
#endif
    return FX_OK;
}
static uint64_t startup_token(void *context) {
    (void)context;uint64_t counter;__asm__ volatile("mrs %0,cntpct_el0":"=r"(counter));return counter;
}
#ifdef FX_CARD_PORT_INPUTS
extern int fx_card_port_boot_aborted(void);
extern int fx_card_port_card_mounted(void);
extern void fx_card_port_wait_boot(void);
#endif
static void loader(void *context) {
    State *s = context;
    uint32_t last_ptp_exec = 0u, ptp_hot = 0u, last_sd_ep = 0u;
    for (;;) {
        uint64_t loop_ticket = fx_worker_wait_ticket(&s->loader_wait);
#ifdef FX_CARD_PORT_INPUTS
        int card_mounted = fx_card_port_card_mounted();
#else
        /* Standalone embedded boot has no separate card-mount barrier; wait
         * through the bounded inspect_attempts window before settling on FX_IO. */
        int card_mounted = 0;
#endif
        uint32_t old_phase=atomic_load(&s->startup.phase),old_desired=atomic_load(&s->startup.desired),
            old_error=atomic_load(&s->startup.error),old_abnormal=atomic_load(&s->startup.abnormal_flag),
            old_cfg_err=atomic_load(&s->startup.config_error),old_cmd=atomic_load(&s->startup.command),
            old_mphase=atomic_load(&s->phase),old_nvm=
#ifdef FX_CARD_PORT_INPUTS
                fx_card_port_nvm_status((int)atomic_load_explicit(&s->clear_nvm_requested,memory_order_acquire));
#else
                (uint32_t)fx_port_nvm_guard_active();
#endif
        fx_startup_service_tick(&s->startup);
#ifdef FX_CARD_PORT_INPUTS
        int sd_now=fx_startup_service_shutting_down(&s->startup);
        if(!sd_now && atomic_exchange_explicit(&s->clear_nvm_requested,0u,memory_order_acq_rel)) {
            if(fx_card_port_nvm_clear()==FX_BUSY)
                atomic_store_explicit(&s->clear_nvm_requested,1u,memory_order_release);
        }
        if(atomic_load_explicit(&s->nvm_guard_latched,memory_order_acquire)==1u) {
            uint32_t sd_ep=atomic_load_explicit(&s->startup.shutdown_epoch,memory_order_acquire);
            if(!fx_sd_is_active_word(sd_ep) && (!sd_ep || card_mounted))
                (void)fx_card_port_nvm_poll(0u, 0);
        }
#endif
        if (!atomic_load_explicit(&s->boot_settled, memory_order_relaxed)) {
            uint32_t cur_phase = atomic_load_explicit(&s->startup.phase, memory_order_acquire);
            if (cur_phase == FX_STARTUP_READY || cur_phase == FX_STARTUP_RUNNING ||
                (cur_phase == FX_STARTUP_IO_ERROR &&
                 (card_mounted || s->startup.journal.error != FX_IO || s->startup.inspect_attempts >= 100u))) {
                s->startup.automatic_attempted = 1u;
                atomic_store_explicit(&s->boot_settled, 1u, memory_order_release);
            }
        }
        fx_z63_ptp_poll();
        uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
        uint64_t n_cnt,hz_cnt;__asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(n_cnt),"=r"(hz_cnt));
        uint64_t now_ms=hz_cnt?(n_cnt/hz_cnt*1000u+n_cnt%hz_cnt*1000u/hz_cnt):0u;
        int shutting_now=fx_startup_service_shutting_down(&s->startup);
        uint32_t res_period=s->loader_wait.period_ms?s->loader_wait.period_ms:10u;
        int loop_yield=0;
        for(uint32_t i=0u;i<count;++i)if(s->residents[i]) {
            if(fx_resident_step(s->residents[i],now_ms,res_period,shutting_now,
                hz_cnt?fx_platform_pulse:0,fx_native_scene_poll,fx_native_module_fault))
                loop_yield=1;
        }
        for (uint32_t i = 0; i < count; ++i)
            if (s->workers[i]) {
                if (fx_startup_service_shutting_down(&s->startup))
                    fx_z63_worker_shutdown(s->workers[i]);
                if (fx_z63_worker_phase(s->workers[i]) == FX_Z63_WORKER_FAULT) {
                    fx_native_module_fault(&s->services[i]->platform,(FxResult)fx_z63_worker_error(s->workers[i]));
                }
            }
        uint32_t cur_sd_ep=atomic_load_explicit(&s->startup.shutdown_epoch,memory_order_acquire);
        if(!fx_startup_service_shutting_down(&s->startup) &&
           (cur_sd_ep!=last_sd_ep || old_phase!=atomic_load(&s->startup.phase) || old_desired!=atomic_load(&s->startup.desired) ||
            old_error!=atomic_load(&s->startup.error) || old_abnormal!=atomic_load(&s->startup.abnormal_flag) ||
            old_cfg_err!=atomic_load(&s->startup.config_error) || old_cmd!=atomic_load(&s->startup.command) ||
            old_mphase!=atomic_load(&s->phase) || old_nvm!=
#ifdef FX_CARD_PORT_INPUTS
            fx_card_port_nvm_status((int)atomic_load_explicit(&s->clear_nvm_requested,memory_order_acquire))
#else
            (uint32_t)fx_port_nvm_guard_active()
#endif
            ))refresh_core(s);
        if(!fx_startup_service_shutting_down(&s->startup))last_sd_ep=cur_sd_ep;
        uint32_t delay = 10u;
        if (fx_z63_menu_ptp_active() && atomic_load_explicit(&s->ptp.enabled, memory_order_acquire)) {
            uint32_t execs = s->ptp.executions;
            if (execs != last_ptp_exec) { last_ptp_exec = execs; ptp_hot = 200u; }
            else if (ptp_hot) --ptp_hot;
            delay = ptp_hot ? 1u : 10u;
        } else {
            ptp_hot = 0u;
        }
        if(loop_yield) {
            (void)fx_z63_task_delay_ticks(1u);
        } else if(s->loader_wait.initialized) {
            uint32_t expired=0u;
            if(fx_worker_wait_step(&s->loader_wait,loop_ticket,delay,&expired)!=FX_OK)
                (void)fx_z63_task_delay_ticks(delay);
        } else (void)fx_z63_task_delay_ticks(delay);
    }
}
static uint32_t enable_toggle(void *p) {
    (void)p;State *s=state();
    if(!s || fx_startup_service_shutting_down(&s->startup))return 1u;
    uint32_t phase=atomic_load(&s->startup.phase);
    if(!fx_startup_enable_interactive(0,phase))return 1u;
    uint32_t cmd=(atomic_load(&s->startup.desired)&FX_STARTUP_AUTO)?FX_START_AUTO_OFF:FX_START_AUTO_ON;
    (void)fx_startup_service_request(&s->startup,cmd);
    refresh_core(s);
    return 1u;
}
static uint32_t reset_settings(void *p) {
    (void)p;State *s=state();
    if(!s)return 0u;
    if(atomic_load(&s->startup.phase)!=FX_STARTUP_IO_ERROR ||
       atomic_load(&s->startup.error)!=(uint32_t)FX_INTEGRITY)
        return 1u;
    (void)fx_startup_service_request(&s->startup,FX_START_RESET);
    refresh_core(s);
    return 1u;
}
static uint32_t usb_toggle(void *p) {
    (void)p;State *s=state();if(!s || !fx_z63_menu_ptp_active())return 1u;
    int next=!atomic_load(&s->ptp.enabled);
    fx_ptp_enable(&s->ptp,next);
    if(!next){FxObservation *obs=fx_z63_menu_observation(0);if(obs)fx_observation_cancel(obs,FX_OBS_LOCAL_REVOKE);fx_linux_revoke();}
    refresh_core(s);return 1u;
}
#ifdef FX_CARD_PORT_INPUTS
int fx_port_safe_format_enabled(void) {
    State *s=state();
    return !s || !atomic_load_explicit(&s->safe_format_off,memory_order_acquire);
}
static uint32_t safe_format_toggle(void *p) {
    (void)p;State *s=state();if(!s)return 1u;
    uint32_t next=atomic_load_explicit(&s->safe_format_off,memory_order_acquire)?0u:1u;
    atomic_store_explicit(&s->safe_format_off,next,memory_order_release);
    refresh_core(s);return 1u;
}
static uint32_t clear_nvm_action(void *p) {
    (void)p;State *s=state();
    if(s && !fx_startup_service_shutting_down(&s->startup) && fx_port_nvm_guard_active()) {
        atomic_store_explicit(&s->clear_nvm_requested,1u,memory_order_release);
        refresh_core(s);
    }
    return 1u;
}
#endif
static uint32_t page_opened(void *context);
static uint32_t about_open_overview(void *);
static uint32_t about_open_version(void *);
static uint32_t about_open_license(void *);
static uint32_t about_open_credits(void *);
static uint32_t about_open_more(void *);
static uint32_t about_page_opened(void *);
static uint32_t about_page_closed(void *);
static uint32_t about_reader_opened(void *);
static uint32_t about_reader_closed(void *);
static uint32_t about_reader_prev(void *);
static uint32_t about_reader_next(void *);
static FxAboutState *about_register(State *s,FxAboutState *ab) {
    if(!s || !ab)return 0;
    return fx_native_text_regions_add(&s->text_regions,&s->about_text_region,ab,sizeof(*ab))==FX_OK?ab:0;
}
static FxAboutState *about_ensure(State *s) {
    if(!s)return 0;
    FxAboutState *ab=atomic_load_explicit(&s->about,memory_order_acquire);
    if(ab)return about_register(s,ab);
    ab=allocate((uint32_t)sizeof(*ab));if(!ab)return 0;
    memset(ab,0,sizeof(*ab));
    const FxNativeRow *rows=(const FxNativeRow *)s->setup.rows;
    FxNativeMenuProfile profile={&s->core.page,&rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX],s->navigation,0x3f2u,0x2b2u,
        {0x2b3u,0x2b8u,0x2ccu,0x2dbu},FX_PORT_MENU_STAY_SELECTOR,FENESTRA};
    uintptr_t row_actions[6]={(uintptr_t)about_open_overview,(uintptr_t)about_open_version,
        (uintptr_t)about_open_license,(uintptr_t)about_open_credits,(uintptr_t)about_open_more,(uintptr_t)noop};
    uintptr_t list_cb[5]={(uintptr_t)about_page_opened,(uintptr_t)about_page_closed,UINT64_C(0x403c32c8),(uintptr_t)noop,(uintptr_t)noop};
    uintptr_t reader_cb[5]={(uintptr_t)about_reader_opened,(uintptr_t)about_reader_closed,UINT64_C(0x403c32c8),(uintptr_t)noop,(uintptr_t)noop};
    if(fx_about_build_pages(ab,&profile,&ui_dialog,&ui_reader_profile,ABOUT_TEXT_BASE,
            TEXT+21u,TEXT+22u,TEXT+4u,row_actions,(uintptr_t)about_reader_prev,(uintptr_t)about_reader_next,
            list_cb,reader_cb)!=FX_OK){map_release(0,ab);return 0;}
    FxAboutState *zero=0;
    if(!atomic_compare_exchange_strong_explicit(&s->about,&zero,ab,memory_order_acq_rel,memory_order_acquire)) {
        map_release(0,ab);
        return about_register(s,zero);
    }
    return about_register(s,ab);
}
static uint32_t about_select(uint32_t kind) {
    State *s=state();FxAboutState *ab=about_ensure(s);if(!ab)return 0u;
    fx_about_select_doc(ab,kind,FX_TARGET_MODEL,FX_TARGET_VERSION,FX_TARGET_RECORD_IDENTITY);
    return 1u;
}
static uint32_t about_open_overview(void *p){(void)p;return about_select(FX_ABOUT_DOC_OVERVIEW);}
static uint32_t about_open_version(void *p){(void)p;return about_select(FX_ABOUT_DOC_VERSION);}
static uint32_t about_open_license(void *p){(void)p;return about_select(FX_ABOUT_DOC_LICENSE);}
static uint32_t about_open_credits(void *p){(void)p;return about_select(FX_ABOUT_DOC_CREDITS);}
static uint32_t about_open_more(void *p){(void)p;return about_select(FX_ABOUT_DOC_MORE);}
static uint32_t about_page_opened(void *context) {
    (void)page_opened(context);
    State *s=state();FxAboutState *ab=s?atomic_load_explicit(&s->about,memory_order_acquire):0;
    if(ab && atomic_load_explicit(&ab->initialized,memory_order_acquire))
        (void)fx_native_display_attach(&ab->display,&ab->menu.page,&ab->logo.scene);
    return 1u;
}
static uint32_t about_page_closed(void *context) {
    (void)context;
    State *s=state();FxAboutState *ab=s?atomic_load_explicit(&s->about,memory_order_acquire):0;
    if(ab && atomic_load_explicit(&ab->initialized,memory_order_acquire))
        fx_native_display_detach(&ab->display);
    return 1u;
}
static uint32_t about_reader_opened(void *context) {
    State *s=state();FxAboutState *ab=s?atomic_load_explicit(&s->about,memory_order_acquire):0;
    if(ab && atomic_load_explicit(&ab->initialized,memory_order_acquire)) {
        (void)fx_native_backdrop_open(&ab->reader.page);
        if(ab->pending) {
            void *mutex=(void *)(uintptr_t)FX_PORT_GUI_MUTEX;
            FN(FX_PORT_GUI_LOCK_FN,void (*)(void *))(mutex);
            (void)fx_about_reader_refresh(ab,&ui_reader_profile);
            FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
        }
    }
    return page_opened(context);
}
static uint32_t about_reader_closed(void *context) {
    fx_native_backdrop_close((FxNativePage *)context);
    return 1u;
}
static uint32_t about_reader_step(uint32_t option) {
    State *s=state();FxAboutState *ab=s?atomic_load_explicit(&s->about,memory_order_acquire):0;
    if(!ab || !atomic_load_explicit(&ab->initialized,memory_order_acquire))return 1u;
    void *mutex=(void *)(uintptr_t)FX_PORT_GUI_MUTEX;
    FN(FX_PORT_GUI_LOCK_FN,void (*)(void *))(mutex);
    if(fx_z63_current_page()==&ab->reader.page &&
       (ab->pending || fx_about_reader_step(ab,option))) {
        FxResult rr=fx_about_reader_refresh(ab,&ui_reader_profile);
        if(rr!=FX_BUSY && rr!=FX_STATE) {
            (void)fx_native_title_prepare(&ui_title,&ab->reader.page);
            const FxNativeDescriptor *d=(const FxNativeDescriptor *)ab->reader.page.descriptor;
            const FxNativeRow *rows=(const FxNativeRow *)d->rows;
            for(uint32_t i=0u;i<d->count;++i) {
                uint32_t row_id=rows[i].word[6];
                int enabled=fx_about_reader_enabled(ab,row_id==FX_ABOUT_READER_NEXT?1u:0u);
                (void)fx_native_text_prepare(&ui_text_profile,&ab->reader.page,row_id,rows[i].word[0],0u,enabled,0);
                void *row=FN(FX_PORT_GUI_FIND_ROW,void *(*)(uint32_t,void *))(row_id,fx_native_page_rows(&ab->reader.page));
                if(row)FN(FX_PORT_GUI_MARK_DIRTY,void (*)(void *,uint32_t))(row,1u);
            }
            FxNativeMenuDrawProfile draw={0x4040a4b0u,0x40332240u,0x40404a08u,0x404087acu,0x40c79d80u,FX_PORT_GUI_FIND_ROW,FX_PORT_GUI_TITLE_CHILD_ID,(uintptr_t)fx_native_backdrop_restore};
            if(fx_native_menu_draw(&draw,&ab->reader.page)==FX_OK)
                FN(FX_PORT_GUI_COMPOSITOR_SUBMIT,void (*)(void *,uint32_t,uint32_t))
                    ((void *)(uintptr_t)FX_PORT_GUI_COMPOSITOR_CTX,3u,7u);
        }
    }
    FN(FX_PORT_GUI_UNLOCK_FN,void (*)(void *))(mutex);
    return 1u;
}
static uint32_t about_reader_prev(void *p){(void)p;return about_reader_step(0u);}
static uint32_t about_reader_next(void *p){(void)p;return about_reader_step(1u);}
static uint32_t open_about(void *p){(void)p;return about_ensure(state())?1u:0u;}
static uint32_t manage_modules(void *p) {
    (void)p;State *s=state();if(!s || fx_startup_service_shutting_down(&s->startup))return 0u;
    if(!s->management) {
        FxNativeModules *m=allocate((uint32_t)sizeof(*m));if(!m)return 0u;
        FxNativeMenuProfile profile={&s->core.page,&s->rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX+2u],
            s->navigation,
            0x3f2u,0x2b2u,{0x2b3u,0x2b8u,0x2ccu,0x2dbu},FX_PORT_MENU_STAY_SELECTOR,FENESTRA};
        uintptr_t callbacks[5]={(uintptr_t)page_opened,(uintptr_t)fx_native_ui_page_close,
            (uintptr_t)noop,(uintptr_t)noop,(uintptr_t)noop};
        if(fx_native_modules_init(m,fx_platform_target(),&profile,allocate,
            UI_TEXT_BASE,0x7d00u,callbacks,
            atomic_load(&s->activation)!=0u)!=FX_OK){map_release(0,m);return 0u;}
        m->ui.retained_account=fx_shared_ui_account(&s->accounting);
        m->ui.editor_profile=&ui_editor_profile;
        m->file_observer=fx_capacity_file_observer(&s->capacity_registry);
        if(atomic_load_explicit(&s->accounting.ready,memory_order_acquire))
            (void)fx_module_manager_account(&m->manager,fx_account_observer(&s->accounting.indexes),fx_account_observer(&s->accounting.inspect));
        atomic_store_explicit(&s->management,m,memory_order_release);
        fx_retained_account(fx_shared_ui_account(&s->accounting),&s->management_accounted,(uint32_t)sizeof(*m));
    }
    if(fx_ui_dispatch_register(&s->ui_dispatch,&s->management->manager.ui)!=FX_OK ||
       fx_ui_dispatch_bind_page(&s->ui_dispatch,&s->management->ui)!=FX_OK)return 0u;
    (void)fx_native_modules_open(s->management);return 1u;
}
static void ensure_loader_started(State *s) {
    if (!s) return;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->loader_started, &zero, 1u,
            memory_order_acq_rel, memory_order_acquire))
        return;
    void *stack=allocate(65536u+16u);atomic_store_explicit(&s->task_stack,stack,memory_order_release);
    if(stack && atomic_load_explicit(&s->accounting.ready,memory_order_acquire))
        fx_retained_account(fx_shared_loader_account(&s->accounting),&s->stack_accounted,65536u+16u);
    FxResult started=stack?fx_z63_task_start(&s->task,loader,s,
        (void *)(((uintptr_t)stack+15u)&~(uintptr_t)15u),65536u):FX_BUDGET;
    if(started!=FX_OK) {
        atomic_store_explicit(&s->task_start_error,(uint32_t)started,memory_order_release);
        atomic_store(&s->startup.error,(uint32_t)started);
        atomic_store(&s->startup.phase,FX_STARTUP_IO_ERROR);
        atomic_store_explicit(&s->boot_settled,1u,memory_order_release);
    }
}
static State *ensure_early_state(void) {
    State *existing = state();
    if (existing)
        return existing;
    State *s = allocate((uint32_t)sizeof(*s));
    if (!s)
        return 0;
    memset(s, 0, sizeof(*s));
    fx_startup_service_init(&s->startup,FX_TARGET_RECORD_IDENTITY,
        (FxStartupBackend){s,start_modules,startup_health,startup_stop,startup_token});
    extern const FxStartupFileProfile fx_z63_startup_file_profile;
    s->startup_files=(FxStartupFiles){.profile=&fx_z63_startup_file_profile,
        .shutdown_epoch=&s->startup.shutdown_epoch,
        .observer=fx_capacity_file_observer(&s->capacity_registry)};
#ifdef FX_CARD_PORT_INPUTS
    FxImageBounds img={0};
    fx_core_image_bounds(&img);
    if(fx_startup_files(&s->startup.io,&s->startup_files)!=FX_OK ||
       fx_text_regions_add(&s->text_regions,&s->state_text_region,s,sizeof(*s))!=FX_OK ||
       fx_text_regions_add(&s->text_regions,&s->image_text_region,(const void *)img.port_rx_begin,
           img.port_rx_end-img.port_rx_begin)!=FX_OK ||
       fx_text_regions_add(&s->text_regions,&s->core_text_region,(const void *)img.core_rx_begin,
           img.core_rx_end-img.core_rx_begin)!=FX_OK) {
        map_release(0,s);
        return 0;
    }
#else
    if(fx_startup_files(&s->startup.io,&s->startup_files)!=FX_OK ||
       fx_text_regions_add(&s->text_regions,&s->state_text_region,s,sizeof(*s))!=FX_OK ||
       fx_text_regions_add(&s->text_regions,&s->image_text_region,__fx_core_code_begin,
           (uintptr_t)__fx_core_code_end-(uintptr_t)__fx_core_code_begin)!=FX_OK) {
        map_release(0,s);
        return 0;
    }
#endif
    fx_z63_ptp_init(&s->ptp);
    s->ui_dispatch.text_regions=&s->text_regions;
    s->magic = MAGIC;
    atomic_store_explicit(&s->installed, 1u, memory_order_release);
#ifdef FX_CARD_PORT_INPUTS
    uintptr_t published = fx_card_port_state_publish((uintptr_t)s);
    if (published != (uintptr_t)s) {
        map_release(0, s);
        return (State *)published;
    }
#endif
    return s;
}
static void try_install_menu(void) {
    State *s = state();
    if (s && atomic_load_explicit(&s->menu_attached, memory_order_acquire))
        return;
    FxNativePage *p = stock(2u, SETUP);
    if (!p || p->descriptor != FX_PORT_SETUP_DESCRIPTOR)
        return;
    const FxNativeDescriptor *d = (const FxNativeDescriptor *)p->descriptor;
    if (d->count != FX_PORT_SETUP_STOCK_ROW_COUNT || d->header != FX_PORT_SETUP_HEADER ||
        d->rows != FX_PORT_SETUP_ROWS || d->events != FX_PORT_SETUP_EVENTS)
        return;
    const FxNativeRow *rows = (const FxNativeRow *)d->rows;
    if (rows[0].word[0] != FX_PORT_SETUP_FIRST_TEXT_ID ||
        rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX].word[0] != FX_PORT_SETUP_TEMPLATE_TEXT_ID)
        return;
    const uint8_t *font = *(const uint8_t *volatile *)(uintptr_t)FX_PORT_FONT_MAP_ROOT;
    const uintptr_t *attributes = *(const uintptr_t *volatile *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT;
    if (!font || !attributes)
        return;
    for (uint32_t i = 0; i < LANGUAGES; ++i)
        if (!attributes[i])
            return;
    if (!s) s = ensure_early_state();
    if (!s) return;
    uint32_t claim = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->menu_claiming, &claim, 1u, memory_order_acq_rel, memory_order_acquire))
        return;
    s->setup = *d;
    const FxNativeEvent *orig_nav = (const FxNativeEvent *)(uintptr_t)FX_PORT_MENU_NAV_TABLE;
    /* C2.01 stock table has 56 entries; compact checked prefix + terminal 0x3f2 into 18-slot bound. */
    memcpy(s->navigation, orig_nav, 14u * sizeof(*orig_nav));
    s->navigation[14] = orig_nav[55];
    if (s->navigation[14].event != 0x3f2u) {
        atomic_store(&s->menu_claiming, 0u);
        return;
    }
    const FxNativeEvent *nav = s->navigation;
    FxNativeMenuProfile profile = {p, &rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX], nav, 0x3f2u, 0x2b2u,
                                   {0x2b3u, 0x2b8u, 0x2ccu, 0x2dbu}, FX_PORT_MENU_STAY_SELECTOR, SETUP};
    uintptr_t callbacks[5] = {(uintptr_t)page_opened, (uintptr_t)fx_native_ui_page_close, UINT64_C(0x403c32c8),
                              (uintptr_t)noop, (uintptr_t)noop};
    FxNativeEntry core[] = {{TEXT + 12u, 0x7ff5u, 0, 1, (uintptr_t)enable_toggle, profile.stay},
#ifdef FX_CARD_PORT_INPUTS
                            {TEXT + 2u, 0x7ffau, 0, 1, (uintptr_t)noop, profile.stay},
#endif
                            {TEXT + 11u, 0x7ff4u, 1, 0, (uintptr_t)manage_modules, FX_NATIVE_MANAGER_PAGE_BASE},
                            {TEXT + 20u, 0x7ff7u, 0, 1, (uintptr_t)usb_toggle, profile.stay},
#ifdef FX_CARD_PORT_INPUTS
                            {TEXT + 23u, 0x7ff8u, 0, 1, (uintptr_t)safe_format_toggle, profile.stay},
                            {TEXT + 7u, 0x7ffbu, 0, 0, (uintptr_t)clear_nvm_action, profile.stay},
#endif
                            {TEXT + 16u, 0x7ff9u, 0, 0, (uintptr_t)reset_settings, profile.stay},
                            {ABOUT_TEXT_BASE, 0x7ffcu, 1, 0, (uintptr_t)open_about, FX_NATIVE_ABOUT_PAGE},
                            {TEXT + 4u, 0x7ff3u, 0, 0, (uintptr_t)noop, profile.back}};
    FxNativeEntry wonder[] = {{TEXT + 5u, 0x7fc0u, 0, 0, (uintptr_t)noop, profile.stay},
                              {TEXT + 4u, 0x7ff3u, 0, 0, (uintptr_t)noop, profile.back}};
    if (fx_native_menu_build(&s->core, &profile, FENESTRA, TEXT, core,
                             (uint32_t)(sizeof(core) / sizeof(core[0])), callbacks) != FX_OK ||
        fx_native_menu_build(&s->wonder, &profile, WONDER, TEXT + 1u, wonder, 2u, callbacks) != FX_OK) {
        atomic_store(&s->menu_claiming, 0u);
        return;
    }
    memcpy(s->rows + 2u, rows, FX_PORT_SETUP_STOCK_ROW_COUNT * sizeof(*rows));
    memcpy(s->events + 2u, (const void *)d->events, FX_PORT_SETUP_STOCK_ROW_COUNT * sizeof(uintptr_t));
    for (uint32_t r = 0; r < 2u; ++r) {
        s->rows[r] = rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX];
        s->rows[r].word[0] = TEXT + r;
        s->rows[r].word[2] = 65535u;
        s->rows[r].word[6] = 0x7ff0u + r;
        if(fx_native_menu_link(s->entry_events[r],nav,profile.terminal,profile.select_events,
                               (uintptr_t)noop,r?WONDER:FENESTRA)!=FX_OK) {
            atomic_store(&s->menu_claiming, 0u);
            return;
        }
        s->events[r] = (uintptr_t)s->entry_events[r];
    }
    s->setup.rows = (uintptr_t)s->rows;
    s->setup.events = (uintptr_t)s->events;
    s->setup.count = (uint16_t)(FX_PORT_SETUP_STOCK_ROW_COUNT + 2u);
    uint32_t tlock = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->text_lock, &tlock, 1u, memory_order_acquire, memory_order_relaxed)) {
        atomic_store_explicit(&s->menu_claiming, 0u, memory_order_release);
        return;
    }
    FxNativeTextBank *bank=0;
    if(fx_native_text_bank_create((FxIndexMemory){0,map_allocate,map_release},font,attributes,TEXT,
        LANGUAGES,TEXT+TEXT_COUNT,font[FX_PORT_SETUP_TEMPLATE_TEXT_ID],
        ((const uint8_t *)attributes[1])[FX_PORT_SETUP_FIRST_TEXT_ID],&bank)!=FX_OK) {
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        atomic_store_explicit(&s->menu_claiming, 0u, memory_order_release);
        return;
    }
    uintptr_t prev_font_root = *(volatile uintptr_t *)(uintptr_t)FX_PORT_FONT_MAP_ROOT;
    uintptr_t prev_attr_root = *(volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT;
    __asm__ volatile("dmb ish" ::: "memory");
    *(volatile uintptr_t *)(uintptr_t)FX_PORT_FONT_MAP_ROOT = (uintptr_t)bank->fonts;
    *(volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT = (uintptr_t)bank->attributes;
    __asm__ volatile("dmb ish" ::: "memory");
    atomic_store_explicit(&s->text_bank, bank, memory_order_release);
    uintptr_t expected_desc = FX_PORT_SETUP_DESCRIPTOR;
    if (!atomic_compare_exchange_strong_explicit((_Atomic uintptr_t *)&p->descriptor, &expected_desc, (uintptr_t)s,
            memory_order_release, memory_order_acquire)) {
        atomic_store_explicit(&s->text_bank, 0, memory_order_release);
        *(volatile uintptr_t *)(uintptr_t)FX_PORT_FONT_MAP_ROOT = prev_font_root;
        *(volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_ATTR_ROOT = prev_attr_root;
        __asm__ volatile("dmb ish" ::: "memory");
        /* Retain bank intentionally: root pointers were already published above;
         * releasing without a global GUI quiesce barrier would risk UAF. */
        atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
        atomic_store_explicit(&s->menu_claiming, 0u, memory_order_release);
        return;
    }
    atomic_store_explicit(&s->menu_attached, 1u, memory_order_release);
    __asm__ volatile("dmb ish" ::: "memory");
    atomic_store_explicit(&s->text_lock, 0u, memory_order_release);
    if(atomic_load_explicit(&s->accounting.ready,memory_order_acquire))
        fx_retained_account(fx_shared_text_account(&s->accounting),&bank->accounted,bank->bytes);
    ensure_loader_started(s);
}
FxNativePage *fx_z63_menu_page(uint32_t group, uint32_t id) {
    id &= 65535u;
    State *s = state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire))
        s = 0;
    if (group == 2u && id >= FENESTRA && id < FX_NATIVE_EXTENSION_PAGE_LIMIT && !s)
        return 0;
    if (group == 2u && s) {
        if(id>=FX_NATIVE_MANAGER_PAGE_BASE && id<FX_NATIVE_MANAGER_PAGE_BASE+FX_NATIVE_UI_PAGES) {
            FxNativeUi *u=module_ui(UINT32_MAX,0);return u?fx_native_ui_page(u,id):0;
        }
        if (id >= UI_PAGE_BASE && id < FX_NATIVE_EXTENSION_PAGE_LIMIT) {
            FxNativeUi *u = fx_ui_dispatch_find_page(&s->ui_dispatch,id);
            return u ? fx_native_ui_page(u, id) : 0;
        }
        if (id == FENESTRA)
            return &s->core.page;
        if (id == FX_NATIVE_ABOUT_PAGE) {
            FxAboutState *ab = about_ensure(s);
            return ab ? &ab->menu.page : 0;
        }
        if (id == FX_NATIVE_ABOUT_READER_PAGE) {
            FxAboutState *ab = atomic_load_explicit(&s->about, memory_order_acquire);
            return ab && atomic_load_explicit(&ab->initialized, memory_order_acquire) ? &ab->reader.page : 0;
        }
        if(fx_native_apps_is_page(id))return apps_page(s,id);
        if(id>=FENESTRA && id<FX_NATIVE_EXTENSION_PAGE_LIMIT)return 0;

    }
    return stock(group, id);
}
static void fx_z63_menu_text_impl(int32_t language, int32_t id, const uint16_t **text, uint32_t *bytes) {
    State *s = state();
    if (s && !atomic_load_explicit(&s->menu_attached, memory_order_acquire))
        s = 0;
    if(s && id>=(int32_t)MODULE_TEXT_BASE && module_text(s,(uint32_t)id,text,bytes))return;
    if(s && id>=(int32_t)ABOUT_TEXT_BASE && id<(int32_t)(ABOUT_TEXT_BASE+FX_ABOUT_TEXT_COUNT)) {
        FxAboutState *ab=atomic_load_explicit(&s->about,memory_order_acquire);
        if(fx_about_menu_text(ab,(uint32_t)id-ABOUT_TEXT_BASE,text,bytes))return;
    }
    if(s && id>=(int32_t)UI_TEXT_BASE && id<(int32_t)(UI_TEXT_BASE+FX_NATIVE_UI_TEXTS)) {
        FxNativeUi *u=module_ui(UINT32_MAX,0);if(fx_native_ui_text(u,(uint32_t)id,text,bytes))return;
        static const uint16_t empty[]=u"";*text=empty;*bytes=0u;return;
    }
    if (s && id >= (int32_t)TEXT && id < (int32_t)(TEXT + 26u)) {
        const uint16_t *v = u"";
        uint32_t n = 0;
#define LABEL(t)                                                                                             \
    do {                                                                                                     \
        static const uint16_t x[] = u##t;                                                                    \
        v = x;                                                                                               \
        n = (uint32_t)sizeof(x) - 2u;                                                                        \
    } while (0)
        switch ((uint32_t)id - TEXT) {
        case 0:
            LABEL("Fenestra");
            break;
        case 1:
            LABEL("WonderLantern");
            break;
        case 2:
            LABEL("Settings");
            break;
        case 3:
            LABEL("Volatile");
            break;
        case 4:
            LABEL("Back");
            break;
        case 5:
            LABEL("No loaded modules");
            break;
#ifdef FX_CARD_PORT_INPUTS
        case 6:LABEL("Virtual");break;
        case 7:LABEL("Clear virtual NVM");break;
        case 8:LABEL("Clearing");break;
        case 9:LABEL("Cleared");break;
#endif
        case 11:
            LABEL("Modules");
            break;
        case 12:LABEL("Enable");break;
        case 13:LABEL("Normal");break;
        case 14:LABEL("On");break;
        case 15:LABEL("Off");break;
        case 16:LABEL("Reset settings");break;
        case 20:LABEL("USB Debug");break;
        case 21:LABEL("Previous");break;
        case 22:LABEL("Next");break;
#ifdef FX_CARD_PORT_INPUTS
        case 23:LABEL("Safe format");break;
#endif
        case 24:LABEL("UI resources unavailable");break;
        case 25:LABEL("Retry");break;
        case 10: {
            uint32_t boot=atomic_load(&s->startup.phase);
            uint32_t desired=atomic_load(&s->startup.desired);
            uint32_t act=atomic_load(&s->activation);
            uint32_t mphase=atomic_load(&s->phase);
            uint32_t cmd=atomic_load(&s->startup.command);
            FxEnableState st=fx_startup_enable_state(
                fx_startup_service_shutting_down(&s->startup),
                boot,desired,atomic_load(&s->startup.abnormal_flag),
                cmd==FX_START_AUTO_ON || cmd==FX_START_AUTO_OFF || cmd==FX_START_RESET,
                atomic_load(&s->startup.config_error),
                act && mphase<2u,act && mphase==2u,act && mphase>=3u);
            switch(st) {
            case FX_ENABLE_STOPPING:LABEL("Stopping");break;
            case FX_ENABLE_CHECKING_CARD:LABEL("Checking card");break;
            case FX_ENABLE_CARD_ERROR:LABEL("Card error");break;
            case FX_ENABLE_SAVING:LABEL("Saving");break;
            case FX_ENABLE_SAVE_ERROR:LABEL("Save error");break;
            case FX_ENABLE_ERROR:LABEL("Error");break;
            case FX_ENABLE_LOADING:LABEL("Loading");break;
            case FX_ENABLE_ON:LABEL("On");break;
            case FX_ENABLE_NEXT_OFF:LABEL("Next Off");break;
            case FX_ENABLE_SAFE_MODE:LABEL("Safe mode");break;
            case FX_ENABLE_NEXT_ON:LABEL("Next On");break;
            default:LABEL("Off");break;
            }
            break;
        }
        default:
            LABEL("Module");
            break;
        }
#undef LABEL
        *text = v;
        *bytes = n;
        return;
    }
    if ((uint32_t)language >= LANGUAGES) language = 0;
    int32_t count = *(volatile int32_t *)(uintptr_t)FX_PORT_TEXT_COUNT_ADDR;
    uint32_t index = (count > 0 && (uint32_t)id < (uint32_t)count) ? (uint32_t)id : 0u;
    const uint32_t *offsets = ((const uint32_t *const *)(uintptr_t)(*(
        volatile uintptr_t *)(uintptr_t)FX_PORT_TEXT_OFFSETS_ROOT))[language];
    const uint8_t *pool = ((const uint8_t *const *)(uintptr_t)(*(volatile uintptr_t *)(uintptr_t)
        FX_PORT_TEXT_POOL_ROOT))[language];
    if (!offsets || !pool) { static const uint16_t empty[] = u""; *text = empty; *bytes = 0u; return; }
    *text = (const uint16_t *)(const void *)(pool + (int32_t)offsets[index]);
    *bytes = offsets[index + 1u] - offsets[index];
}
const uint32_t fx_native_font_index_metadata[]={0x46584649u,1u,
    offsetof(State,text_regions),offsetof(State,font_scope),sizeof(FxTextRegions),
    offsetof(FxTextRegions,root),offsetof(FxTextRegions,count),offsetof(FxTextRegion,begin),offsetof(FxTextRegion,end),
    offsetof(FxTextRegionBranch,child),offsetof(FxTextRegionBranch,prefix),offsetof(FxTextRegionBranch,bit),
    offsetof(FxNativeFont,error),sizeof(uintptr_t)*8u};
const FxNativeFontProfile fx_z63_font_profile={FX_PORT_FONT_LOCK_FN,FX_PORT_FONT_UNLOCK_FN,FX_PORT_FONT_ENGINE_PTR,FX_PORT_FONT_SELECT_FN,FX_PORT_FONT_PREPARE_FN,FX_PORT_FONT_FALLBACK_DATA,FX_PORT_FONT_FALLBACK_BYTES,FX_PORT_FONT_MEASURE_FN,FX_PORT_FONT_SET_LAYOUT_FN};
void fx_z63_font_enter(const void *request) {
    State *s=state();
    int enabled=s && atomic_load_explicit(&s->menu_attached,memory_order_acquire);
    fx_native_font_enter(enabled?&s->font_scope:0,&fx_z63_font_profile,enabled?&s->text_regions:0,request);
}
uint32_t fx_z63_font_line_metrics(uintptr_t engine,uintptr_t layout,int32_t dimensions[2]) {
    State *s=state();
    if(s && !atomic_load_explicit(&s->menu_attached,memory_order_acquire))s=0;
    return fx_native_font_line_metrics(s?&s->font_scope:0,&fx_z63_font_profile,engine,layout,dimensions);
}
void fx_z63_font_leave(void) {
    State *s=state();
    if(s && !atomic_load_explicit(&s->menu_attached,memory_order_acquire))s=0;
    fx_native_font_leave(s?&s->font_scope:0,&fx_z63_font_profile);
}
void fx_z63_menu_text(int32_t language,int32_t id,const uint16_t **text,uint32_t *bytes) {
    fx_z63_menu_text_impl(language,id,text,bytes);

}

extern uint64_t fx_z63_system_original(void *, uint32_t);
#ifdef FX_CARD_PORT_INPUTS
extern void fx_card_port_notify_shutdown(void);
extern void fx_card_port_cancel_shutdown(void);
static FxResult wait_boot_ready(void) {
    State *s = state();
    if (!s) return FX_STATE;
    uint32_t start_err = atomic_load_explicit(&s->task_start_error, memory_order_acquire);
    if (start_err) return (FxResult)start_err;
    uint64_t start = 0u, hz = 0u;
    __asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0" : "=r"(start), "=r"(hz));
    uint64_t budget = hz ? (hz * 8u) : 0u;
    for (uint32_t step = 0u; step < 1600u; ++step) {
        if (atomic_load_explicit(&s->boot_settled, memory_order_acquire)) {
            start_err = atomic_load_explicit(&s->task_start_error, memory_order_acquire);
            return start_err ? (FxResult)start_err : FX_OK;
        }
        if (fx_startup_service_shutting_down(&s->startup) ||
            fx_card_port_boot_aborted())
            return FX_INTERRUPTED;
        if (budget) {
            uint64_t cur = 0u;
            __asm__ volatile("mrs %0,cntpct_el0" : "=r"(cur));
            if (cur - start >= budget) return FX_TIMEOUT;
        }
        if (fx_z63_task_delay_ticks(5u) != FX_OK) return FX_IO;
    }
    return FX_TIMEOUT;
}
FxResult fx_z63_card_port_attach(void) {
    State *s = ensure_early_state();
    if (!s) return FX_BUDGET;
    ensure_loader_started(s);
    FxResult r = wait_boot_ready();
    /* GUI binding may legally defer until AllAppReadySyncHook / AppFirstStartComplete. */
    try_install_menu();
    return r;
}
#endif
extern uint64_t fx_z63_navigate_original(uint32_t);
uint64_t fx_z63_menu_navigate(uint32_t page) {
    if(page>=FENESTRA && page<FX_NATIVE_EXTENSION_PAGE_LIMIT)
        return FN(FX_PORT_MENU_NAVIGATE_GROUP,uint64_t (*)(uint32_t,uint32_t))(2u,page);
    return fx_z63_navigate_original(page);
}
uint64_t fx_z63_system_dispatch(void *message, uint32_t sync) {
    uint32_t event = message ? *(const uint32_t *)((const uint8_t *)message + 32u) : UINT32_MAX;
    if (event == FX_PORT_EVT_SHUTDOWN) {
#ifdef FX_CARD_PORT_INPUTS
        fx_card_port_notify_shutdown();
#endif
        State *s = state();
        if (s) {
            /* Single-owner shutdown: Sysc transitions epoch and waits; only loader runs
             * startup_stop(), forced NVM flush, clean_shutdown(), and publishes done_epoch. */
            uint32_t ep = fx_startup_service_begin_shutdown(&s->startup);
            if (atomic_load_explicit(&s->loader_started, memory_order_acquire) &&
                !atomic_load_explicit(&s->task_start_error, memory_order_acquire)) {
                for (uint32_t i = 0u; i < 60u && !fx_startup_service_shutdown_completed(&s->startup, ep); ++i) {
                    if (!fx_sd_same_active(&s->startup.shutdown_epoch, ep)) break;
                    (void)fx_z63_task_delay_ticks(33u);
                }
            }
            fx_startup_service_end_cleanup(&s->startup, ep);
        }
    } else if (event == FX_PORT_EVT_SHUTDOWN_CANCEL) {
#ifdef FX_CARD_PORT_INPUTS
        fx_card_port_cancel_shutdown();
#endif
        State *s = state();
        if (s && fx_startup_service_shutting_down(&s->startup))
            (void)fx_startup_service_cancel_shutdown(&s->startup);
    }
#ifdef FX_CARD_PORT_INPUTS
    /* Block all non-card-mount-dependent Stage-4 boot events (Create2nd,
     * Initialize2nd, AllAppReadySyncHook, AppFirstStartCompleteSyncHook,
     * AppFirstStartComplete) until card mounting and Fenestra early boot
     * (.wlm / .nor activation) finish. Never block on Sysc mailbox card-mount
     * worker events or shutdown. */
    if (event == FX_PORT_EVT_CREATE_2ND || event == FX_PORT_EVT_INIT_2ND ||
        event == FX_PORT_EVT_ALL_APP_READY || event == FX_PORT_EVT_APP_READY_SYNC ||
        event == FX_PORT_EVT_APP_READY)
        fx_card_port_wait_boot();
#endif
    uint64_t r = fx_z63_system_original(message, sync);
#ifdef FX_CARD_PORT_INPUTS
    if (event == FX_PORT_EVT_ALL_APP_READY || event == FX_PORT_EVT_APP_READY_SYNC ||
        event == FX_PORT_EVT_APP_READY)
        try_install_menu();
#else
    /* Independently decoded C2.01 table: AppFirstStartComplete=20. */
    if (event == FX_PORT_EVT_APP_READY)
        try_install_menu();
#endif
    if (event == FX_PORT_EVT_CARD_MOUNT) {
        State *s = state();
        if (s) atomic_store(&s->startup.inspect_requested,1u);
    }
    return r;
}
const uint32_t fx_z63_menu_metadata[] = {MAGIC,
                                        4u,
                                        sizeof(State),
                                        offsetof(State, magic),
                                        offsetof(State, phase),
                                        offsetof(State, activation),
                                        offsetof(State, error),
                                        offsetof(State, modules),
                                        offsetof(State, workers),
                                        offsetof(State, services),offsetof(State,management),offsetof(State,bus),offsetof(State,ui),offsetof(FxPlatformOwner,native_ui)};
const uint32_t fx_z63_startup_metadata[]={UINT32_C(0x46585336),2u,offsetof(State,startup),
    offsetof(FxStartupService,phase),offsetof(FxStartupService,desired),offsetof(FxStartupService,error),
    offsetof(FxStartupService,shutdown_epoch),offsetof(FxStartupService,shutdown_done_epoch),
    offsetof(FxStartupService,abnormal_flag),
    offsetof(State,startup_files)+offsetof(FxStartupFiles,native_error)};
const uint32_t fx_z63_ptp_metadata[]={UINT32_C(0x46585036),1u,offsetof(State,ptp),sizeof(FxPtp),
    offsetof(FxPtp,enabled),offsetof(FxPtp,generation),offsetof(FxPtp,executions)};
