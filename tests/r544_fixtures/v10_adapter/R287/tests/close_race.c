#include "fenestra_frame_broker.h"
#include <pthread.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sched.h>
#include <string.h>
#define N 4
#define ROUNDS 1000
static FxFrameBroker b;
static pthread_barrier_t begin,after_acquire,release,done;
static FxFrameLease leases[N];
static FxResult result[N],pub_result;
static uint64_t backing[2]={0x1234,0x5678};
static unsigned seed,round_no;
static FxFrameDescriptor descriptor(unsigned i){return (FxFrameDescriptor){.address=(uintptr_t)&backing[i],.user_tag=backing[i],.bytes=8,.width=1,.height=1,.stride=8};}
static void bar(pthread_barrier_t*p){int rc=pthread_barrier_wait(p);assert(rc==0||rc==PTHREAD_BARRIER_SERIAL_THREAD);}
static void*consumer(void*x){
 unsigned id=(uintptr_t)x;
 for(unsigned r=0;r<ROUNDS;r++){
  bar(&begin);
  if((r+id+seed)%4==0)sched_yield();
  memset(&leases[id],0,sizeof leases[id]);result[id]=fx_frame_broker_acquire(&b,id,&leases[id]);
  FxResult res=result[id];assert(res==FX_OK||res==FX_STATE||res==FX_EMPTY||res==FX_BUSY);
  if(res==FX_OK){FxFrameLease *l=&leases[id];assert(l->epoch==(uint64_t)r+1&&l->consumer_id==id&&l->desc.sequence>=1&&l->desc.sequence<=2);assert(l->desc.user_tag==*(const uint64_t*)(uintptr_t)l->desc.address);}
  bar(&after_acquire);bar(&release);
  if(res==FX_OK)assert(fx_frame_broker_release(&b,&leases[id])==FX_OK);
  bar(&done);
 }
 return 0;
}
static void*producer(void*x){(void)x;
 for(unsigned r=0;r<ROUNDS;r++){bar(&begin);if((r+seed)%4==0)sched_yield();
  FxFrameDescriptor d=descriptor(1);uint64_t seq=0;pub_result=fx_frame_broker_publish(&b,&d,&seq);
  assert(pub_result==FX_OK||pub_result==FX_STATE||pub_result==FX_BUSY);if(pub_result==FX_OK)assert(seq==2);
  bar(&after_acquire);bar(&release);bar(&done);
 }
 return 0;
}
int main(int argc,char**argv){
 seed=argc>1?atoi(argv[1]):1;
 pthread_t ts[N+1];pthread_barrier_init(&begin,0,N+2);pthread_barrier_init(&after_acquire,0,N+2);pthread_barrier_init(&release,0,N+2);pthread_barrier_init(&done,0,N+2);
 for(uintptr_t i=0;i<N;i++)assert(!pthread_create(&ts[i],0,consumer,(void*)i));assert(!pthread_create(&ts[N],0,producer,0));
 unsigned before_close=0,after_close=0,reg_busy=0,reg_ok=0,unsub_busy=0,retained=0;
 for(unsigned r=0;r<ROUNDS;r++){
  round_no=r;assert(fx_frame_broker_init(&b,1u+(seed+r)%64,r+1)==FX_OK);
  for(unsigned i=0;i<N;i++)assert(fx_frame_broker_subscribe(&b,i,FX_FRAME_POLICY_ORDERED)==FX_OK);
  FxFrameDescriptor d=descriptor(0);uint64_t seq;assert(fx_frame_broker_publish(&b,&d,&seq)==FX_OK&&seq==1);
  unsigned victim=(r+seed)%N;FxResult ur=FX_OK,rr=FX_OK;
  bar(&begin);
  if((seed+r)%3==0)sched_yield();
  if(r%2==0)fx_frame_broker_close(&b);
  else{
   /* Wave 7D v2 spec §4.3: unsubscribe() returns FX_BUSY if victim's acquire_busy!=0 (reverting UNSUBSCRIBING->READY). */
   ur=fx_frame_broker_unsubscribe(&b,victim);assert(ur==FX_OK||ur==FX_BUSY);
   if(ur==FX_OK){
    rr=fx_frame_broker_subscribe(&b,victim,FX_FRAME_POLICY_LATEST);assert(rr==FX_OK||rr==FX_BUSY);
    if(rr==FX_OK)reg_ok++;else reg_busy++;
   }else{
    unsub_busy++;
   }
  }
  bar(&after_acquire); /* All API invocations finished, held leases still retained. */
  unsigned n=0;for(unsigned i=0;i<N;i++)n+=result[i]==FX_OK;
  if(r%2==0){before_close+=n;after_close+=N-n;assert(fx_frame_broker_quiesced(&b)==!n);}
  else if(ur==FX_BUSY){
   assert(fx_frame_broker_unsubscribe(&b,victim)==FX_OK);
   assert(fx_frame_broker_subscribe(&b,victim,FX_FRAME_POLICY_LATEST)==FX_OK);
   reg_ok++;
  }else if(rr==FX_BUSY){assert(fx_frame_broker_subscribe(&b,victim,FX_FRAME_POLICY_LATEST)==FX_OK);reg_ok++;}
  retained+=n;
  bar(&release);bar(&done); /* no caller touches b until next begin, safe to inspect/reinitialize */
  if(r%2){assert((atomic_load(&b.consumers[victim].reg_state)&3)==2&&atomic_load(&b.consumers[victim].policy)==FX_FRAME_POLICY_LATEST);
   FxFrameLease l={0};FxResult r2=fx_frame_broker_acquire(&b,victim,&l);assert(r2==FX_OK||r2==FX_EMPTY);if(r2==FX_OK)assert(fx_frame_broker_release(&b,&l)==FX_OK);
   fx_frame_broker_close(&b);
  }
  assert(fx_frame_broker_quiesced(&b)&&!b.active_ops&&!b.producer_busy);
 }
 for(unsigned i=0;i<N+1;i++)assert(!pthread_join(ts[i],0));
 printf("seed=%u close success=%u closed/empty=%u unsub_busy=%u re-register initial busy=%u success=%u retained leases=%u; %u close/unsubscribe races passed\n",seed,before_close,after_close,unsub_busy,reg_busy,reg_ok,retained,ROUNDS);
}
