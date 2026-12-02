#include "fenestra_nor_redirect.h"
#include "fenestra_hooks.h"

uintptr_t fx_native_nor_redirect_pointer(uint32_t resource,uint64_t caller,uintptr_t original) {
    FxHookRegistry *registry=fx_native_hooks();
    return fx_nor_redirect_resolve(registry?&registry->nor_pointers:NULL,resource,caller,original);
}
FxResult fx_native_nor_redirect_resource(const FxNorRedirectPort *port,uint32_t operation,
    FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {
    FxHookRegistry *registry=fx_native_hooks();
    if(!registry)return FX_STATE;
    return fx_nor_redirect_resource(&registry->nor_pointers,port,operation,owner,token,cookie,q,a);
}
