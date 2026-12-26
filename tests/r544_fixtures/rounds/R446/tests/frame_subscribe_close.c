#include "fenestra_frame_broker.h"
#include <pthread.h>
#include <assert.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#define ROUNDS 12000u
#define N 8u
static _Alignas(64) FxFrameBroker broker;
static pthread_barrier_t begin,end;
static FxResult results[N];static unsigned closing_first;
static void *subscribe_thread(void *arg){
 unsigned id=(uintptr_t)arg;
 for(unsigned i=0;i<ROUNDS;i++){
  pthread_barrier_wait(&begin);
  if((i+id)%7==0)sched_yield();
  results[id]=fx_frame_broker_subscribe(&broker,id,id%2?FX_FRAME_POLICY_ORDERED:FX_FRAME_POLICY_LATEST);
  pthread_barrier_wait(&end);
 }
 return NULL;
}
static void *close_thread(void *arg){
 (void)arg;for(unsigned i=0;i<ROUNDS;i++){pthread_barrier_wait(&begin);if(i%3==0)sched_yield();fx_frame_broker_close(&broker);pthread_barrier_wait(&end);}return NULL;
}
int main(void){
 pthread_t th[N],closer;
 assert(N<=FX_FRAME_BROKER_CONSUMERS&&!pthread_barrier_init(&begin,NULL,N+2)&&!pthread_barrier_init(&end,NULL,N+2));
 for(unsigned i=0;i<N;i++)assert(!pthread_create(&th[i],NULL,subscribe_thread,(void*)(uintptr_t)i));
 assert(!pthread_create(&closer,NULL,close_thread,NULL));
 unsigned success=0,rejected=0;
 for(unsigned i=0;i<ROUNDS;i++){
  assert(fx_frame_broker_init(&broker,2,1+i)==FX_OK);
  pthread_barrier_wait(&begin);pthread_barrier_wait(&end);
  assert(fx_frame_broker_quiesced(&broker)&&!atomic_load(&broker.active_ops));
  for(unsigned j=0;j<N;j++){
   if(results[j]==FX_OK){assert(fx_frame_broker_unsubscribe(&broker,j)==FX_OK);success++;}
   else{assert(results[j]==FX_STATE);rejected++;}
  }
  assert(fx_frame_broker_quiesced(&broker));
 }
 for(unsigned i=0;i<N;i++)assert(!pthread_join(th[i],NULL));assert(!pthread_join(closer,NULL));
 pthread_barrier_destroy(&begin);pthread_barrier_destroy(&end);
 printf("PASS %u orderly subscribe-vs-close races across distinct consumer IDs, %u successful-before-close vs %u closed outcomes, all quiescent\n",ROUNDS*N,success,rejected);
}
