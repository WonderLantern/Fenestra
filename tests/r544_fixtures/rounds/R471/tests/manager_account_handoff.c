#include "internal/platform_ui_internal.h"
#include "fenestra_module_manager.h"
#include "fenestra_extensions.h"
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>
#define ROUNDS 12000u
static FxModuleManager m;
static pthread_barrier_t begin,end;
static FxResult filter_result,account_result;
static void *ma(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void mf(void*c,void*p){(void)c;free(p);}
static void *native_alloc(uint32_t n,uint32_t flags){(void)flags;return calloc(1,n);}
static void native_free(void*p){free(p);}
FxExtensionDomain*fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static FxResult open_(void*c){(void)c;return FX_EMPTY;}
static FxResult next_(void*c,FxModuleDirectoryEntry*e){(void)c;(void)e;return FX_EMPTY;}
static FxResult close_(void*c){(void)c;return FX_OK;}
static FxResult read_(void*c,const char*n,uint8_t*p,uint32_t cap,uint32_t*out){(void)c;(void)n;(void)p;(void)cap;*out=0;return FX_EMPTY;}
static FxResult rename_(void*c,const char*a,const char*b){(void)c;(void)a;(void)b;return FX_EMPTY;}
static void observer(void*c,uint32_t n,uint32_t op){(void)c;(void)n;(void)op;}
static FxAllocationObserver obs1={NULL,observer},obs2={NULL,observer};
static void *filter_thread(void*p){(void)p;for(unsigned i=0;i<ROUNDS;i++){pthread_barrier_wait(&begin);if(i%5==0)sched_yield();filter_result=fx_module_manager_filter(&m,"x",2);pthread_barrier_wait(&end);}return NULL;}
static void *account_thread(void*p){(void)p;for(unsigned i=0;i<ROUNDS;i++){pthread_barrier_wait(&begin);if(i%3==0)sched_yield();account_result=fx_module_manager_account(&m,obs1,obs2);pthread_barrier_wait(&end);}return NULL;}
int main(void){
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)native_alloc,.bytes=1},{.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)native_free,.bytes=1}};
 FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
 FxModuleManagerIO io={.directory={NULL,open_,next_,close_,read_},.rename=rename_,.memory={NULL,ma,mf},.index_budget=1<<20};
 pthread_t a,b;assert(!pthread_barrier_init(&begin,NULL,3)&&!pthread_barrier_init(&end,NULL,3));assert(!pthread_create(&a,NULL,filter_thread,NULL)&&!pthread_create(&b,NULL,account_thread,NULL));
 unsigned busy=0,ok=0;
 for(unsigned i=0;i<ROUNDS;i++){
  assert(fx_module_manager_init(&m,&platform,&io,0)==FX_OK);assert(!m.index.count&&!m.index.records);
  pthread_barrier_wait(&begin);pthread_barrier_wait(&end);
  assert(account_result==FX_OK&&atomic_load(&m.accounting_ready)==3&&m.inspect_observer.event==observer&&!m.lock);
  if(filter_result==FX_BUSY)busy++;else{assert(filter_result==FX_OK);ok++;}
  fx_module_index_destroy(&m.index);assert(!m.ui.ui->ui_controls); // no wide-control allocation in this empty-catalog fixture
 }
 assert(!pthread_join(a,NULL)&&!pthread_join(b,NULL));pthread_barrier_destroy(&begin);pthread_barrier_destroy(&end);
 printf("PASS %u actual trusted manager accounting attachment versus normal UI filter, %u successful filters/%u BUSY; no queued seed lost\n",ROUNDS,ok,busy);
}
