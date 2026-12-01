#include "fenestra_nor_sdk.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"

static FxResult read_words(void *context,uint64_t mapped,uint64_t physical,uint32_t *out,uint32_t count) {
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

FxResult fx_native_nor_resource(const FxNorGeometry *geometry,uint32_t operation,
    const FxNamedBinding *binding,FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,
    const FxServiceRequest *request,FxServiceReply *reply) {
    (void)binding;(void)token;
    if(!geometry || !owner || !owner->platform || !cookie)return FX_ARGUMENT;
    if(operation==FX_RESOURCE_ATTACH){*cookie=(uintptr_t)geometry;return FX_OK;}
    if(*cookie!=(uintptr_t)geometry)return FX_STALE;
    if(operation==FX_RESOURCE_DETACH){*cookie=0u;return FX_OK;}
    if(operation==FX_RESOURCE_PANIC)return FX_OK;
    if(operation!=FX_RESOURCE_CALL || !request || !reply)return FX_ARGUMENT;
    reply->bytes=0u;
    if(request->arg[2]==FX_NOR_QUERY) {
        if(request->bytes || request->arg[3])return FX_ARGUMENT;
        FxNorInfo info={.abi=1u,.bytes=sizeof(info),.operations=(1u<<FX_NOR_QUERY)|(1u<<FX_NOR_READ),
                        .max_transfer=FX_SERVICE_BYTES,.geometry=*geometry};
        memcpy(info.application,owner->platform->identity,sizeof(info.application));
        memcpy(reply->data,&info,sizeof(info));reply->bytes=sizeof(info);return FX_OK;
    }
    if(request->arg[2]!=FX_NOR_READ)return FX_CAPABILITY;
    if(request->bytes!=sizeof(FxNorRead) || request->arg[3])return FX_ARGUMENT;
    FxNorRead read;memcpy(&read,request->data,sizeof(read));
    if(read.reserved || read.bytes>FX_SERVICE_BYTES)return FX_ARGUMENT;
    FxNorWindow window={*geometry,{NULL,read_words}};
    return fx_nor_window_read(&window,read.offset,reply->data,read.bytes,&reply->bytes);
}
