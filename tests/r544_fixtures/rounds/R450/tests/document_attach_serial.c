#include "fenestra_ui_document.h"
#include "fenestra_extensions.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
#include <pthread.h>
#include <sched.h>
static unsigned live;static _Atomic unsigned entered,release_writer;static _Thread_local int writer;
static void *al(uint32_t n,uint32_t f){(void)f;void*p=calloc(1,n);if(p)live++;return p;}
static void fr(void*p){assert(live);live--;free(p);}
static FxResult native(void*c,const FxNamedBinding*b,const uint64_t a[8],uint64_t*out){(void)c;if(!strcmp(b->name,"rtos.memory.allocate")){if(writer){atomic_store(&entered,1);while(!atomic_load(&release_writer))sched_yield();}*out=(uintptr_t)al(a[0],a[1]);return *out?FX_OK:FX_BUDGET;}assert(!strcmp(b->name,"rtos.memory.release"));fr((void*)(uintptr_t)a[0]);return FX_OK;}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="core.ui.document",.address=(uintptr_t)fx_ui_document_resource,.bytes=1,.kind=FX_BIND_DEVICE,.abi=FX_CALL_DEVICE,.version=1}};
static FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=3,.bindings=bindings,.io={.call=native,.resource=fx_ui_document_resource}};
static FxPlatformOwner *owner;static uint64_t first;
static FxResult open_(FxServiceReply*a){
 FxServiceRequest q={.operation=FX_S_PLATFORM,.arg={FX_BIND_OPEN,1,1,0},.bytes=64};strcpy((char*)q.data,"core.ui.document");memset(a,0,sizeof(*a));return fx_platform_dispatch(owner,&q,a);
}
static void *thread_(void*p){(void)p;writer=1;FxServiceReply reply;assert(open_(&reply)==FX_OK);first=reply.value[0];writer=0;return NULL;}
static void close_(uint64_t token){FxServiceRequest q={.operation=FX_S_PLATFORM,.arg={FX_BIND_CLOSE,token,0,0}};FxServiceReply a;assert(fx_platform_dispatch(owner,&q,&a)==FX_OK);}
int main(void){
 for(unsigned trial=0;trial<128;trial++){
  owner=calloc(1,sizeof(*owner));assert(owner&&fx_platform_init(owner,&platform,1,1,FX_SDK_CAPS)==FX_OK);
  atomic_store(&entered,0);atomic_store(&release_writer,0);first=0;
  pthread_t th;assert(!pthread_create(&th,NULL,thread_,NULL));unsigned spins=0;while(!atomic_load(&entered)){sched_yield();assert(++spins<10000000);}
  // Only the first real production-style resource attach is executing at
  // this point; its legitimate allocation is temporarily paused.
  FxServiceReply reply;assert(open_(&reply)==FX_BUSY&&!reply.value[0]&&!atomic_load(&owner->ui_documents));
  atomic_store(&release_writer,1);assert(!pthread_join(th,NULL)&&first&&live==1);
  void*state=atomic_load(&owner->ui_documents);assert(state);
  assert(open_(&reply)==FX_OK&&reply.value[0]!=first&&atomic_load(&owner->ui_documents)==state&&live==1);
  close_(reply.value[0]);close_(first);assert(!owner->binding_count&&live==1);
  fr(state);free(owner);assert(!live);
 }
 printf("PASS 128 public ordinary document lease attachment serialization controls; transient BUSY, one retained state, second lease retry, exact cleanup\n");
}
