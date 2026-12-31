#include "fenestra_extensions.h"
#include "fenestra_module_bus.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
enum {N=8};
static FxModuleBus bus;static pthread_barrier_t barrier;
static _Atomic unsigned allocs,frees,fail;
static int is_race;
static FxPlatformOwner owners[N];
static FxExtensionDomain *result[N];
// target boundary: one boot-owned bus, real module_bus implementation below.
FxModuleBus *fx_native_module_bus(void){return &bus;}
static void *alloc(void *p,uint32_t n){
 assert(p==&bus);atomic_fetch_add(&allocs,1);
 if(atomic_exchange(&fail,0))return NULL;
 void*q=malloc(n);assert(q);
 if(is_race)pthread_barrier_wait(&barrier);
 return q;
}
static void release(void*p,void*q){assert(p==&bus);atomic_fetch_add(&frees,1);free(q);}
static void *run(void *p){unsigned idx=(unsigned)(uintptr_t)p;for(unsigned i=0;i<1000000;i++){FxExtensionDomain*d=fx_native_extensions(&owners[idx]);if(d){result[idx]=d;return NULL;}sched_yield();}abort();}
static void reset(void){
 memset(&bus,0,sizeof bus);memset(owners,0,sizeof owners);memset(result,0,sizeof result);
 allocs=frees=fail=0;assert(fx_module_bus_init(&bus,(FxIndexMemory){&bus,alloc,release})==FX_OK);
 for(unsigned i=0;i<N;i++){owners[i].owner=i+1;owners[i].generation=1;owners[i].phase=FX_OWNER_RUNNING;}
}
int main(void){
 unsigned cnt=0;
 for(unsigned round=0;round<900;round++){
  reset();is_race=1;pthread_barrier_init(&barrier,NULL,N);pthread_t threads[N];
  for(unsigned i=0;i<N;i++)assert(!pthread_create(&threads[i],NULL,run,(void*)(uintptr_t)i));
  for(unsigned i=0;i<N;i++)assert(!pthread_join(threads[i],NULL));
  pthread_barrier_destroy(&barrier);is_race=0;
  assert(allocs==N&&frees==N-1&&result[0]);
  for(unsigned i=0;i<N;i++){assert(result[i]==result[0]);assert(fx_native_extensions(&owners[i])==result[0]);}
  assert(allocs==N&&frees==N-1);
  // fixture reboots here: no actual framework hot-unload.
  free(result[0]);cnt++;
  reset();fail=1;
  assert(fx_native_extensions(&owners[0])==NULL&&atomic_load(&bus.extensions)==0);
  FxExtensionDomain*d=fx_native_extensions(&owners[1]);assert(d&&fx_native_extensions(&owners[0])==d&&allocs==2&&frees==0);
  free(d);
 }
 printf("PASS %u eight-thread simultaneous domain allocations (one winner, seven releases), %u startup allocation failure/retry\n",cnt,cnt);
}
