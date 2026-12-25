#include "fenestra_frame_broker.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sched.h>
#include <string.h>
#define N 8
#define ROUNDS 3000
static FxFrameBroker broker;
static pthread_barrier_t ready,done;
static FxFrameLease leases[N];
static FxResult results[N];
static uint64_t backing;
static unsigned distinct;
static void *consumer(void*p){
 uintptr_t id=(uintptr_t)p;
 for(unsigned t=0;t<ROUNDS;t++){
  pthread_barrier_wait(&ready);
  memset(&leases[id],0,sizeof leases[id]);results[id]=fx_frame_broker_acquire(&broker,distinct?id:0,&leases[id]);
  pthread_barrier_wait(&done);
 }
 return 0;
}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;distinct=argc>2?atoi(argv[2]):0;
 assert(fx_frame_broker_init(&broker,4,seed)==FX_OK);
 for(unsigned i=0;i<(distinct?N:1);i++)assert(fx_frame_broker_subscribe(&broker,i,FX_FRAME_POLICY_LATEST)==FX_OK);
 pthread_barrier_init(&ready,0,N+1);pthread_barrier_init(&done,0,N+1);pthread_t tasks[N];
 for(uintptr_t i=0;i<N;i++)assert(!pthread_create(&tasks[i],0,consumer,(void*)i));
 unsigned duplicate_rounds=0,maxacq=0;uint64_t duplicate_count=0;
 for(unsigned t=0;t<ROUNDS;t++){
  backing=t;FxFrameDescriptor d={.address=(uintptr_t)&backing,.bytes=8,.width=1,.height=1,.stride=8,.user_tag=t};uint64_t seq;
  for(unsigned k=0;k<5;k++)assert(fx_frame_broker_publish(&broker,&d,&seq)==FX_OK);
  pthread_barrier_wait(&ready);pthread_barrier_wait(&done);
  unsigned acq=0;uint64_t seen_tokens[N];
  for(unsigned i=0;i<N;i++){
   if(results[i]==FX_EMPTY||results[i]==FX_BUSY)continue;
   assert(results[i]==FX_OK&&leases[i].desc.sequence==seq&&leases[i].desc.user_tag==t&&leases[i].consumer_id==(distinct?i:0));
   assert(leases[i].lease_token!=0u);
   for(unsigned k=0;k<acq;k++)assert(seen_tokens[k]!=leases[i].lease_token);
   seen_tokens[acq++]=leases[i].lease_token;
   assert(fx_frame_broker_release(&broker,&leases[i])==FX_OK);
  }
  assert(acq>=1);
  if(distinct)assert(acq==N);
  else{assert(acq==1);if(acq>1){duplicate_rounds++;duplicate_count+=acq-1;}}
  if(acq>maxacq)maxacq=acq;
  FxFrameLease check;assert(fx_frame_broker_acquire(&broker,0,&check)==FX_EMPTY);
 }
 for(unsigned i=0;i<N;i++)assert(!pthread_join(tasks[i],0));
 for(unsigned i=0;i<(distinct?N:1);i++)assert(fx_frame_broker_unsubscribe(&broker,i)==FX_OK);
 fx_frame_broker_close(&broker);assert(fx_frame_broker_quiesced(&broker));
 uint64_t dropped=atomic_load(&broker.consumers[0].dropped);
 uint64_t ideal=ROUNDS*4ull;
 assert(duplicate_count==0&&dropped==ideal);
 printf("seed=%u distinct=%u rounds=%u duplicates=%llu max_acq=%u dropped=%llu ideal=%llu overcount=%llu\n",seed,distinct,ROUNDS,(unsigned long long)duplicate_count,maxacq,(unsigned long long)dropped,(unsigned long long)ideal,(unsigned long long)(dropped-ideal));return 0;
}
