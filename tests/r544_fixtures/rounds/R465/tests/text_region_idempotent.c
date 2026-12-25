#include "fenestra_text_regions.h"
#include <pthread.h>
#include <sched.h>
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define ROUNDS 32000
static FxTextRegions index_;
static FxTextRegion region;
static pthread_barrier_t begin,end;
static _Alignas(8) unsigned char text[256];
static unsigned retries[2];
static void *publisher(void*arg){
 unsigned id=(uintptr_t)arg;
 for(unsigned i=0;i<ROUNDS;i++){
  pthread_barrier_wait(&begin);
  FxResult r;do{r=fx_text_regions_add(&index_,&region,text,sizeof text);if(r==FX_BUSY){retries[id]++;sched_yield();}}while(r==FX_BUSY);
  assert(r==FX_OK);pthread_barrier_wait(&end);
 }
 return NULL;
}
int main(void){
 pthread_t a,b;assert(!pthread_barrier_init(&begin,NULL,3)&&!pthread_barrier_init(&end,NULL,3));assert(!pthread_create(&a,NULL,publisher,(void*)0)&&!pthread_create(&b,NULL,publisher,(void*)1));
 for(unsigned i=0;i<ROUNDS;i++){
  memset(&index_,0,sizeof index_);memset(&region,0,sizeof region);
  pthread_barrier_wait(&begin);pthread_barrier_wait(&end);
  assert(atomic_load(&index_.count)==1&&!atomic_load(&index_.writer)&&atomic_load(&region.domain)==(uintptr_t)&index_);
  assert(fx_text_regions_contains(&index_,(uintptr_t)text,sizeof text,NULL));
  assert(fx_text_regions_contains(&index_,(uintptr_t)text+96,8,NULL));
 }
 assert(!pthread_join(a,NULL)&&!pthread_join(b,NULL));pthread_barrier_destroy(&begin);pthread_barrier_destroy(&end);
 printf("PASS %u equal cooperative retained-region registration attempts, %u ordinary BUSY retries, exactly one publication and retained range\n",ROUNDS*2,retries[0]+retries[1]);
}
