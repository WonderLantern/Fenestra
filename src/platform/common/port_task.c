#include "port_common.h"
#include "fenestra_module.h"
#include "port_hal.h"
#define FN(a,t) ((t)(uintptr_t)(a))
#define MAGIC UINT32_C(0x46505453)
typedef struct {
    uint32_t attributes,reserved;uintptr_t context,entry;
    uint32_t priority,reserved2;uint64_t stack_bytes;uintptr_t stack;
    uint32_t processor,affinity;
} Task;
_Static_assert(sizeof(Task)==56,"EXPEED 7 original task creation record");
_Static_assert(offsetof(Task,entry)==16 && offsetof(Task,stack_bytes)==32 && offsetof(Task,affinity)==52,"EXPEED 7 task argument offsets");
FxResult fx_port_task_start_ex(FxPortTaskScope *s,void (*entry)(void *),void *context,void *stack,uint32_t bytes,
                               uint32_t priority,uint32_t processor,uint32_t affinity) {
    if(!s || !entry || ((uintptr_t)entry&3u) || !stack || ((uintptr_t)stack&15u) ||
       bytes<4096u || bytes>FX_MODULE_STACK_MAX || (bytes&15u) || (uintptr_t)stack>UINTPTR_MAX-bytes ||
       priority<1u || priority>255u || processor>3u)return FX_ARGUMENT;
    if(s->magic || s->phase || s->id || s->stack || s->stack_bytes)return FX_BUSY;
    const FxPortBoardProfile *b=fx_port_board();
    if(!b || !b->task_create || !b->task_resume)return FX_CAPABILITY;
    *s=(FxPortTaskScope){MAGIC,FX_PORT_TASK_EMPTY,0u,0u,-1,0u,(uintptr_t)stack,bytes};
    Task task={0u,0u,(uintptr_t)context,(uintptr_t)entry,priority,0u,bytes,(uintptr_t)stack,processor,affinity};
    int32_t id=FN(b->task_create,int32_t (*)(const Task *))(&task);
    if(id<1){s->native_error=(uint32_t)id;s->phase=FX_PORT_TASK_FAILED;return FX_IO;}
    s->id=id;s->phase=FX_PORT_TASK_CREATED;
    int32_t result=FN(b->task_resume,int32_t (*)(int32_t))(id);
    if(result){s->native_error=(uint32_t)result;s->phase=FX_PORT_TASK_FAILED;return FX_IO;}
    s->phase=FX_PORT_TASK_RUNNING;return FX_OK;
}
FxResult fx_port_task_start(FxPortTaskScope *s,void (*entry)(void *),void *context,void *stack,uint32_t bytes) {
    return fx_port_task_start_ex(s,entry,context,stack,bytes,28u,1u,UINT32_MAX);
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    const FxPortBoardProfile *b=fx_port_board();
    if(!ticks)return FX_ARGUMENT;
    if(!b || !b->task_delay)return FX_CAPABILITY;
    while(ticks) {
        uint32_t step=ticks>1000u?1000u:ticks;
        if(FN(b->task_delay,int32_t (*)(uint32_t))(step))return FX_IO;
        ticks-=step;
    }
    return FX_OK;
}
