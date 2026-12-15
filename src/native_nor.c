#include "fenestra_nor_sdk.h"
#include "fenestra_hooks.h"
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
    if(!out || !count || count>FX_NOR_READ_MAX_WORDS || ((mapped|physical)&3u))return FX_ARGUMENT;
    /* A CPU-visible shadow is not the original source. Pre-validate every page
     * translation before touching out so failures stay atomic without huge stack buffers. */
    FxHookRegistry *hooks=fx_native_hooks();
    uint32_t total=4u*count;
    for(uint32_t done=0u;done<total;) {
        uint64_t at=mapped+done,exp_pa=physical+done;
        uint32_t step=(uint32_t)(4096u-(at&4095u));
        if(step>total-done)step=total-done;
        uint64_t par=fx_translation_probe(at,FX_TRANSLATE_EL1_READ);
        if(par&1u)return FX_STATE;
        uint64_t actual=(par&UINT64_C(0x0000fffffffff000))|(at&4095u);
        if(actual!=exp_pa && !hooks)return FX_STATE;
        done+=step;
    }
    uint8_t *dst=(uint8_t *)out;
    for(uint32_t done=0u;done<total;) {
        uint64_t at=mapped+done,exp_pa=physical+done;
        uint32_t step=(uint32_t)(4096u-(at&4095u));
        if(step>total-done)step=total-done;
        uint64_t par=fx_translation_probe(at,FX_TRANSLATE_EL1_READ);
        if(par&1u)return FX_STATE;
        uint64_t actual=(par&UINT64_C(0x0000fffffffff000))|(at&4095u);
        if(actual==exp_pa) {
            const volatile uint32_t *source=(const volatile uint32_t *)(uintptr_t)at;
            uint32_t *word_dst=(uint32_t *)(dst+done);
            for(uint32_t i=0u;i<step/4u;++i)word_dst[i]=source[i];
        } else {
            FxResult r=fx_nor_redirect_read_original(&hooks->nor_pointers,at,exp_pa,dst+done,step);
            if(r!=FX_OK)return r;
        }
        done+=step;
    }
    return FX_OK;
}

static FxResult read_page_span(FxHookRegistry *hooks,uint64_t at,uint64_t exp_pa,uint8_t *dst,uint32_t step) {
    uint64_t par=fx_translation_probe(at,FX_TRANSLATE_EL1_READ);
    if(par&1u)return FX_STATE;
    uint64_t actual=(par&UINT64_C(0x0000fffffffff000))|(at&4095u);
    if(actual!=exp_pa) {
        if(!hooks)return FX_STATE;
        return fx_nor_redirect_read_original(&hooks->nor_pointers,at,exp_pa,dst,step);
    }
    uint32_t pos=0u;
    if((at&3u) && pos<step) {
        uint64_t aligned=at&~UINT64_C(3);
        uint32_t w=*(const volatile uint32_t *)(uintptr_t)aligned;
        for(uint32_t lane=(uint32_t)(at&3u);lane<4u && pos<step;++lane,++pos)
            dst[pos]=(uint8_t)(w>>(8u*lane));
    }
    while(step-pos>=4u) {
        uint32_t w=*(const volatile uint32_t *)(uintptr_t)(at+pos);
        dst[pos]=(uint8_t)w;dst[pos+1u]=(uint8_t)(w>>8);
        dst[pos+2u]=(uint8_t)(w>>16);dst[pos+3u]=(uint8_t)(w>>24);
        pos+=4u;
    }
    if(pos<step) {
        uint32_t w=*(const volatile uint32_t *)(uintptr_t)(at+pos);
        for(uint32_t lane=0u;pos<step;++lane,++pos)
            dst[pos]=(uint8_t)(w>>(8u*lane));
    }
    return FX_OK;
}

FxResult fx_native_nor_bulk_read(const void *context,uint64_t offset,void *destination,uint32_t bytes,uint32_t *actual) {
    if(actual)*actual=0u;
    const FxNorNative *port=context;
    if(!port || !actual || (!destination && bytes) || (uintptr_t)destination>UINTPTR_MAX-bytes)return FX_ARGUMENT;
    const FxNorGeometry *g=&port->window.geometry;
    const FxNorGuard *guard=&port->guard;
    if(!guard->mutex || !guard->try_lock || !guard->unlock)return FX_ARGUMENT;
    if(!g->bytes || ((g->mapped|g->physical|g->offset|g->bytes)&3u) ||
       g->mapped>UINT64_MAX-g->bytes || g->physical>UINT64_MAX-g->bytes ||
       g->offset>UINT64_MAX-g->bytes)return FX_ARGUMENT;
    if(offset<g->offset || offset-g->offset>g->bytes || bytes>g->bytes-(offset-g->offset))return FX_BOUNDS;
    if(bytes && ((uint64_t)(uintptr_t)destination<g->mapped+g->bytes &&
       g->mapped<(uint64_t)(uintptr_t)destination+bytes))return FX_ARGUMENT;
    uintptr_t dst_addr=(uintptr_t)destination,port_addr=(uintptr_t)port;
    if(bytes && dst_addr<port_addr+sizeof(*port) && port_addr<dst_addr+bytes)return FX_ARGUMENT;
    if(!bytes)return FX_OK;
    uint32_t take=bytes>FX_NOR_BULK_MAX_BYTES?FX_NOR_BULK_MAX_BYTES:bytes;
    int32_t mutex=*guard->mutex;
    if(mutex<=0)return FX_STATE;
    int32_t acquired=guard->try_lock(mutex);
    if(acquired)return acquired==-50?FX_BUSY:FX_STATE;
    FxHookRegistry *hooks=fx_native_hooks();
    uint64_t base_off=offset-g->offset;
    FxResult result=FX_OK;
    uint32_t done=0u;
    while(done<take) {
        uint64_t at=g->mapped+base_off+done,exp_pa=g->physical+base_off+done;
        uint32_t step=(uint32_t)(4096u-(at&4095u));
        if(step>take-done)step=take-done;
        result=read_page_span(hooks,at,exp_pa,(uint8_t *)destination+done,step);
        if(result!=FX_OK)break;
        done+=step;
    }
    if(guard->unlock(mutex))return FX_CLOSE;
    if(result==FX_OK)*actual=done;
    return result;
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
