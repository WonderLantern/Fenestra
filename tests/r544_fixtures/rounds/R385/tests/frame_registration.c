#include "fenestra_frame_broker.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#define WORKERS 8
#define ROUNDS 12000
static FxFrameBroker b;
static pthread_barrier_t start,finish;
static unsigned id,policy;
static FxResult results[WORKERS];
static unsigned char frame_data[128];
static void *worker(void*p){unsigned k=(uintptr_t)p;for(unsigned i=0;i<ROUNDS;i++){
 pthread_barrier_wait(&start);
 results[k]=fx_frame_broker_subscribe(&b,id,policy);
 pthread_barrier_wait(&finish);
 }return NULL;}
int main(void){
 pthread_t t[WORKERS];unsigned normal=0,closing=0;
 assert(!pthread_barrier_init(&start,NULL,WORKERS+1)&&!pthread_barrier_init(&finish,NULL,WORKERS+1));
 for(unsigned j=0;j<WORKERS;j++)assert(!pthread_create(&t[j],NULL,worker,(void*)(uintptr_t)j));
 for(unsigned i=0;i<ROUNDS;i++){
  // Every caller from previous generation has stopped before reinit.
  assert(fx_frame_broker_init(&b,1+i%64,i+1)==FX_OK);
  id=i%FX_FRAME_BROKER_CONSUMERS;policy=1+i%2;
  pthread_barrier_wait(&start);
  if(i&1)fx_frame_broker_close(&b);
  pthread_barrier_wait(&finish);
  unsigned ok=0,busy=0,closed=0;
  for(unsigned j=0;j<WORKERS;j++){
   if(results[j]==FX_OK)ok++;
   else if(results[j]==FX_BUSY)busy++;
   else if(results[j]==FX_STATE)closed++;
   else assert(0);
  }
  assert(ok<=1&&ok+busy+closed==WORKERS&&!b.active_ops);
  if(i&1){
   assert(b.closed&&fx_frame_broker_quiesced(&b));closing++;
  }else{
   assert(ok==1&&busy==WORKERS-1&&!closed);
   FxFrameDescriptor d={.address=(uintptr_t)frame_data,.bytes=sizeof frame_data,.timestamp=i};
   uint64_t seq;FxFrameLease lease;
   assert(fx_frame_broker_publish(&b,&d,&seq)==FX_OK&&seq==1);
   assert(fx_frame_broker_acquire(&b,id,&lease)==FX_OK&&lease.desc.address==d.address&&lease.desc.sequence==1);
   assert(fx_frame_broker_release(&b,&lease)==FX_OK);
   assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);
   assert(fx_frame_broker_subscribe(&b,id,3-policy)==FX_OK);
   assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);
   fx_frame_broker_close(&b);assert(fx_frame_broker_quiesced(&b));normal++;
  }
 }
 for(unsigned j=0;j<WORKERS;j++)assert(!pthread_join(t[j],NULL));
 pthread_barrier_destroy(&start);pthread_barrier_destroy(&finish);
 printf("PASS %u simultaneous registration elections, %u simultaneous register/close races, all actual pthreads; winner lifecycle, re-subscribe and quiescence verified\n",normal,closing);
}
