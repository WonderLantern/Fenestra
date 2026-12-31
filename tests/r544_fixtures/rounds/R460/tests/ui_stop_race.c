#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#define ROUNDS 24000
static FxPlatformOwner owner;static FxPlatform platform;static pthread_barrier_t begin,end;static FxServiceRequest q;static FxResult writer_result,stop_result;
static void*ma(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void mf(void*p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static void *writer(void*p){(void)p;for(unsigned i=0;i<ROUNDS;i++){pthread_barrier_wait(&begin);if(i%3==0)sched_yield();FxServiceReply reply;writer_result=fx_platform_dispatch(&owner,&q,&reply);pthread_barrier_wait(&end);}return NULL;}
static void *stopper(void*p){(void)p;for(unsigned i=0;i<ROUNDS;i++){pthread_barrier_wait(&begin);if(i%5==0)sched_yield();do{stop_result=fx_platform_stop(&owner,0);if(stop_result==FX_BUSY)sched_yield();}while(stop_result==FX_BUSY);pthread_barrier_wait(&end);}return NULL;}
int main(void){
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)ma,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)mf,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 platform=(FxPlatform){.abi=1,.count=2,.bindings=bindings};
 FxUiControl c={.abi=1,.bytes=sizeof c,.id=1,.kind=FX_UI_ACTION,.flags=FX_UI_VISIBLE | FX_UI_ENABLED,.label="Ordinary action"};
 q=(FxServiceRequest){.operation=FX_S_UI,.bytes=sizeof(c),.arg={FX_UI_PUT}};memcpy(q.data,&c,sizeof c);
 assert(!pthread_barrier_init(&begin,NULL,3)&&!pthread_barrier_init(&end,NULL,3));
 pthread_t a,b;assert(!pthread_create(&a,NULL,writer,NULL)&&!pthread_create(&b,NULL,stopper,NULL));
 unsigned accepted=0,busy=0,closed=0;
 for(unsigned i=0;i<ROUNDS;i++){
  memset(&owner,0,sizeof(owner));assert(fx_platform_init(&owner,&platform,1,i+1,FX_SDK_CAPS)==FX_OK);
  FxServiceReply reply;assert(fx_platform_dispatch(&owner,&q,&reply)==FX_OK);
  pthread_barrier_wait(&begin);pthread_barrier_wait(&end);
  assert(stop_result==FX_OK&&owner.phase==FX_OWNER_QUIESCED);
  if(writer_result==FX_OK)accepted++;else if(writer_result==FX_BUSY)busy++;else{assert(writer_result==FX_STATE);closed++;}
  assert(fx_platform_dispatch(&owner,&q,&reply)==FX_STATE);
 }
 assert(!pthread_join(a,NULL)&&!pthread_join(b,NULL));pthread_barrier_destroy(&begin);pthread_barrier_destroy(&end);
 printf("PASS %u ordinary UI publication vs owner stop races; %u completed/%u busy/%u closed; all post-stop publication blocked\n",ROUNDS,accepted,busy,closed);
}
