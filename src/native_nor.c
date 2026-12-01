#include "fenestra_nor_sdk.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"

const FxNorApi fx_native_nor_api={
    .abi=1u,.bytes=sizeof(FxNorApi),.region=fx_overlay_ranges_region,
    .ranges_init=fx_overlay_ranges_init_io,.ranges_verify=fx_overlay_ranges_verify_io,
    .window_read=fx_nor_window_read,.view_init=fx_nor_view_init,
    .view_read=fx_nor_view_read,.view_apply=fx_nor_view_apply,.store_init=fx_nor_store_init,
    .publish=fx_nor_store_publish,.open=fx_nor_store_open,.read=fx_nor_lease_read,
    .apply=fx_nor_lease_apply,.close=fx_nor_store_close,.collect=fx_nor_store_collect,
    .image_begin=fx_nor_image_begin,.image_step=fx_nor_image_step,.image_borrow=fx_nor_image_borrow,
    .image_cancel=fx_nor_image_cancel,.image_finish=fx_nor_image_finish
};

FxResult fx_native_nor_read_words(void *context,uint64_t mapped,uint64_t physical,uint32_t *out,uint32_t count) {
    (void)context;
    if(!count || count>64u || ((mapped|physical)&3u))return FX_ARGUMENT;
    /* A CPU-visible shadow is not the original source. Check every touched
     * translation before the first access; never program a new mapping here.
     * Preserve the caller's PAR and DAIF through the shared translation helper. */
    uint64_t end=mapped+4u*count;
    for(uint64_t at=mapped;at<end;) {
        uint64_t par=fx_translation_probe(at,FX_TRANSLATE_EL1_READ);
        uint64_t actual=(par&UINT64_C(0x0000fffffffff000))|(at&4095u);
        if((par&1u) || actual!=physical+(at-mapped))return FX_STATE;
        uint64_t step=4096u-(at&4095u);
        if(step>end-at)step=end-at;
        at+=step;
    }
    const volatile uint32_t *source=(const volatile uint32_t *)(uintptr_t)mapped;
    for(uint32_t i=0u;i<count;++i)out[i]=source[i];
    return FX_OK;
}

FxResult fx_native_nor_resource(const FxNorNative *port,uint32_t operation,
    const FxNamedBinding *binding,FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,
    const FxServiceRequest *request,FxServiceReply *reply) {
    (void)binding;(void)token;
    if(!port || !owner || !owner->platform || !cookie)return FX_ARGUMENT;
    if(operation==FX_RESOURCE_ATTACH){*cookie=(uintptr_t)port;return FX_OK;}
    if(*cookie!=(uintptr_t)port)return FX_STALE;
    if(operation==FX_RESOURCE_DETACH){*cookie=0u;return FX_OK;}
    if(operation==FX_RESOURCE_PANIC)return FX_OK;
    if(operation!=FX_RESOURCE_CALL || !request || !reply)return FX_ARGUMENT;
    reply->bytes=0u;
    if(request->arg[2]==FX_NOR_QUERY) {
        if(request->bytes || request->arg[3])return FX_ARGUMENT;
        FxNorInfo info={.abi=1u,.bytes=sizeof(info),.operations=(1u<<FX_NOR_QUERY)|(1u<<FX_NOR_READ),
                        .max_transfer=FX_SERVICE_BYTES,.geometry=port->window.geometry};
        memcpy(info.application,owner->platform->identity,sizeof(info.application));
        memcpy(reply->data,&info,sizeof(info));reply->bytes=sizeof(info);return FX_OK;
    }
    if(request->arg[2]!=FX_NOR_READ)return FX_CAPABILITY;
    if(request->bytes!=sizeof(FxNorRead) || request->arg[3])return FX_ARGUMENT;
    FxNorRead read;memcpy(&read,request->data,sizeof(read));
    if(read.reserved || read.bytes>FX_SERVICE_BYTES)return FX_ARGUMENT;
    return fx_nor_window_read((void *)&port->window,read.offset,reply->data,read.bytes,&reply->bytes);
}
