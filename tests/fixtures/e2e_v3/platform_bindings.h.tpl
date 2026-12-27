#include "platform_port_profile.h"
#ifdef FX_CARD_PORT_INPUTS
#include "fenestra_port_services.h"
static const FxNorLatchedSlot fx_port_nor_latched_slots[]={{{latched_entries}}};
static const FxPortNorBoardSpec fx_port_nor_board_spec={{
    .nor_origin=UINT64_C({origin}),.nor_length=UINT64_C({nor_len}),
    .request_mutex=(uintptr_t)UINT64_C({mutex_slot}),
    .try_lock=(uintptr_t)UINT64_C({try_lock}),
    .unlock=(uintptr_t)UINT64_C({unlock}),
    .describe=(uintptr_t)UINT64_C({res_describe}),
    .max_resource={res_limit}u,.latched_count={latched_count}u,
    .code_begin=UINT64_C({code_begin}),.code_end=UINT64_C({solid_end}),
    .latched_slots=fx_port_nor_latched_slots,
}};
static const FxNamedBinding fx_port_rom_bindings[]={{
{rom_bindings}
}};
#define FX_PORT_ROM_BINDING_COUNT ((uint32_t)(sizeof(fx_port_rom_bindings)/sizeof(fx_port_rom_bindings[0])))
#else
#include "fenestra_port_card_shim.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_native_editor.h"
extern int64_t fx_native_event_signal(uintptr_t,uint32_t);
extern int64_t fx_native_irq_mailbox(uintptr_t,uintptr_t);
extern FxResult fx_account_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
extern FxResult fx_capacity_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#ifdef FX_NATIVE_SCENE
extern FxResult fx_native_scene_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
#ifdef FX_NATIVE_UI_INPUT
extern FxResult fx_native_ui_text_input(uint32_t,const char *,uint32_t);
extern FxResult fx_ui_document_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
#ifdef FX_NATIVE_TASKS
extern FxResult fx_native_tasks_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
static const FxNorNative fx_target_nor={{.window={{{{UINT64_C({origin}),UINT64_C({origin}),0u,UINT64_C({nor_len})}},{{(void *)&fx_target_nor.guard,fx_nor_guarded_words}}}},.guard={{(const volatile int32_t *)UINT64_C({mutex_slot}),(int32_t (*)(int32_t))UINT64_C({try_lock}),(int32_t (*)(int32_t))UINT64_C({unlock}),{{NULL,fx_native_nor_read_words}}}}}};
static const FxNorApi fx_target_nor_api={{.abi=1u,.bytes=sizeof(FxNorApi),.region=fx_overlay_ranges_region,.ranges_init=fx_overlay_ranges_init_io,.ranges_verify=fx_overlay_ranges_verify_io,.window_read=fx_nor_window_read,.view_init=fx_nor_view_init,.view_read=fx_nor_view_read,.view_apply=fx_nor_view_apply,.store_init=fx_nor_store_init,.publish=fx_nor_store_publish,.open=fx_nor_store_open,.read=fx_nor_lease_read,.apply=fx_nor_lease_apply,.close=fx_nor_store_close,.collect=fx_nor_store_collect,.image_begin=fx_nor_image_begin,.image_step=fx_nor_image_step,.image_borrow=fx_nor_image_borrow,.image_cancel=fx_nor_image_cancel,.image_finish=fx_nor_image_finish}};
static FxResult fx_target_nor_resource(void *c,uint32_t op,const FxNamedBinding *b,FxPlatformOwner *o,uint64_t t,uint64_t *k,const FxServiceRequest *q,FxServiceReply *a){{(void)c;return fx_native_nor_resource(&fx_target_nor,op,b,o,t,k,q,a);}}
#ifdef FX_CARD_NOR_REDIRECT
#include "fenestra_nor_redirect_port.h"
#include "fenestra_nor_cpu_native.h"
extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;
static const FxNorLatchedSlot fx_target_nor_latched_slots[]={{{latched_entries}}};
static const FxNorRedirectPort fx_target_nor_redirect={{&fx_target_nor.window,(uint32_t (*)(uint32_t,FxNorResourceInfo *))UINT64_C({res_describe}),{res_limit}u,fx_native_nor_cpu_make_port,&fx_card_nor_cpu_profile,UINT64_C({code_begin}),UINT64_C({solid_end}),fx_target_nor_latched_slots,{latched_count}u,fx_native_nor_bulk_read,&fx_target_nor}};
static FxResult fx_target_nor_redirect_resource(void *c,uint32_t op,const FxNamedBinding *b,FxPlatformOwner *o,uint64_t t,uint64_t *k,const FxServiceRequest *q,FxServiceReply *a){{(void)c;(void)b;return fx_native_nor_redirect_resource(&fx_target_nor_redirect,op,o,t,k,q,a);}}
#endif
static const FxNamedBinding fx_target_bindings[]={{
{{"camera.nor",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_target_nor_resource,{{0}}}},
{{"camera.nor.window",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,sizeof(FxNorWindow),(uintptr_t)&fx_target_nor.window,{{0}}}},
{{"camera.nor.api",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,sizeof(FxNorApi),(uintptr_t)&fx_target_nor_api,{{0}}}},
#ifdef FX_CARD_NOR_REDIRECT
{{"camera.nor.redirect",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING|FX_SDK_NATIVE,0,(uintptr_t)fx_target_nor_redirect_resource,{{0}}}},
#endif
{dynamic_bindings}
#ifdef FX_NATIVE_SCENE
{{"camera.display.scene",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_native_scene_resource,{{0}}}},
#endif
#ifdef FX_NATIVE_UI_INPUT
{{"camera.ui.input.text",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_ui_text_input,{{0}}}},
{{"core.ui.document",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_ui_document_resource,{{0}}}},
#endif
#ifdef FX_NATIVE_TASKS
{{"core.tasks",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_NATIVE,0,(uintptr_t)fx_native_tasks_resource,{{0}}}},
#endif
}};
#endif
#define FX_TARGET_IDENTITY {{{app_sha_csv}}}
#define FX_TARGET_MODULE_IDENTITY {{{mod_id_csv}}}
#define FX_TARGET_CARD_STREAM_LIMIT 30u
#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)
