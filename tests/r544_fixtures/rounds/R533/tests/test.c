#include "fenestra_tasks.h"
#include "fenestra_extensions.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned call_count,fail_at,live;
static void *allocate(void*c,uint32_t n){(void)c;call_count++;if(call_count==fail_at)return NULL;void*p=calloc(1,n);if(p)live++;return p;}
static void release_(void*c,void*p){(void)c;assert(p&&live);live--;free(p);}
static void *native_alloc(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void native_free(void*p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static FxTaskInfo query(FxTaskSession*s,FxPlatformOwner*o,unsigned op,unsigned idx,uint64_t*count){
 FxServiceRequest q={.arg={0,0,op,idx}};FxServiceReply a={0};
 assert(fx_tasks_resource(s,FX_RESOURCE_CALL,o,1,&q,&a)==FX_OK);
 assert(a.bytes==sizeof(FxTaskInfo));FxTaskInfo info;memcpy(&info,a.data,sizeof info);
 assert(info.abi==1&&info.bytes==sizeof info&&info.capacity==FX_TASK_SESSION_QUEUE&&info.operations==0xfe);
 *count=a.value[0];return info;
}
int main(int argc,char**argv){
 assert(argc==2);unsigned seed=atoi(argv[1]);
 FxTaskDomain d={0};FxPlatformOwner o={0};FxTaskSession*s=NULL;
 FxNamedBinding b[]={{.name="rtos.memory.allocate",.address=(uintptr_t)native_alloc,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)native_free,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=b};assert(fx_platform_init(&o,&p,1,1,0)==FX_OK);
 assert(!fx_tasks_pending_context(&d,"original.ui")&&!fx_tasks_pending_context(&d,"background"));
 if(seed%3){fail_at=1+seed%2;assert(fx_tasks_attach(&d,&o,1,allocate,release_,NULL,&s)==FX_BUDGET&&!live&&!atomic_load(&d.requested_bytes));}
 fail_at=0;assert(fx_tasks_attach(&d,&o,1,allocate,release_,NULL,&s)==FX_OK&&s);
 uint64_t count;FxTaskInfo q=query(s,&o,FX_TASK_QUERY,0,&count);assert(count==1&&!q.task&&!strcmp(q.context,"original.ui"));
 uintptr_t ui_task=1000+seed;assert(fx_tasks_capture(&d,ui_task)==FX_OK);
 unsigned additional=seed%8;
 char names[8][32];
 for(unsigned i=0;i<additional;i++){snprintf(names[i],32,"fixture.context.%u",i);assert(fx_tasks_register_context(&d,names[i],ui_task+1+i)==FX_OK);}
 q=query(s,&o,FX_TASK_QUERY,0,&count);assert(count==1+additional&&q.task==ui_task&&!strcmp(q.context,"original.ui"));
 for(unsigned i=0;i<=additional;i++){
    q=query(s,&o,FX_TASK_CONTEXTS,i,&count);assert(count==1+additional&&q.task==ui_task+i&&!strcmp(q.context,i?names[i-1]:"original.ui"));
    assert(!fx_tasks_pending_context(&d,q.context));
 }
 assert(fx_tasks_resource(s,FX_RESOURCE_DETACH,&o,1,NULL,NULL)==FX_OK&&!d.active_sessions);
 printf("seed=%u PASS cold task query, %u registered context metadata identities, allocation/retry and detach\\n",seed,1+additional);
}
