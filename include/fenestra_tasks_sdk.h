#ifndef FENESTRA_TASKS_SDK_H
#define FENESTRA_TASKS_SDK_H
#include "fenestra_sdk.h"
#include "fenestra_tasks.h"
static inline FxResult fx_sdk_task_post(FxSdkClient *c,const FxServiceModule *a,uint64_t tasks,
    uint64_t function,const void *arguments,uint32_t bytes) {
    if(!arguments || (bytes!=64u && bytes!=sizeof(FxNativeCallFrame)))return FX_ARGUMENT;
    FxTaskPost p=FX_ZERO_INIT;
    static const char ctx[]="original.ui";
    for(uint32_t i=0;i<sizeof(ctx)-1u;++i)p.context[i]=ctx[i];
    p.binding=function;p.call_bytes=bytes;
    const uint8_t *source=(const uint8_t *)arguments;for(uint32_t i=0;i<bytes;++i)p.call[i]=source[i];
    return fx_sdk_platform(c,a,FX_BIND_CALL,tasks,FX_TASK_POST,0u,&p,sizeof(p));
}
static inline FxResult fx_sdk_task(FxSdkClient *c,const FxServiceModule *a,uint64_t tasks,uint32_t operation,uint64_t ticket) {
    return fx_sdk_platform(c,a,FX_BIND_CALL,tasks,operation,ticket,0,0u);
}
#endif
