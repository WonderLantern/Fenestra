#include "fenestra_frame_broker.h"
#include <pthread.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sched.h>
#include <string.h>
#define FRAMES 40000u
#define CONSUMERS 8u
static FxFrameBroker broker;
static uint64_t immutable_backing[FRAMES];
static _Atomic unsigned done;
static uint64_t consumed[CONSUMERS],last[CONSUMERS],busy[CONSUMERS];
static unsigned seed;
static void*consumer(void*p){
 uintptr_t id=(uintptr_t)p;assert(fx_frame_broker_subscribe(&broker,id,id%2?FX_FRAME_POLICY_LATEST:FX_FRAME_POLICY_ORDERED)==FX_OK);
 while(!atomic_load_explicit(&done,memory_order_acquire)){
  FxFrameLease l={0};FxResult r=fx_frame_broker_acquire(&broker,id,&l);
  if(r!=FX_OK){assert(r==FX_EMPTY||r==FX_BUSY||r==FX_BUDGET);busy[id]++;sched_yield();continue;}
  assert(l.epoch==seed+1&&l.consumer_id==id&&l.desc.sequence>last[id]&&l.desc.bytes==8&&l.desc.address>=(uintptr_t)immutable_backing&&l.desc.address<(uintptr_t)(immutable_backing+FRAMES));
  assert(*(const uint64_t*)(uintptr_t)l.desc.address==l.desc.user_tag&&l.desc.timestamp==l.desc.user_tag+seed);
  last[id]=l.desc.sequence;consumed[id]++;
  // Retain occasional lease across real producer/consumer scheduling.
  if((l.desc.user_tag+id)%11==0)sched_yield();
  assert(*(const uint64_t*)(uintptr_t)l.desc.address==l.desc.user_tag);
  FxFrameLease stale=l;assert(fx_frame_broker_release(&broker,&l)==FX_OK);assert(fx_frame_broker_release(&broker,&stale)==FX_STALE);
 }
 assert(fx_frame_broker_unsubscribe(&broker,id)==FX_OK);return 0;
}
int main(int argc,char**argv){
 seed=argc>1?atoi(argv[1]):1;unsigned slots=seed%3==0?64:seed%3==1?2:8;
 assert(fx_frame_broker_init(&broker,slots,seed+1)==FX_OK);
 pthread_t threads[CONSUMERS];for(uintptr_t i=0;i<CONSUMERS;i++)assert(!pthread_create(&threads[i],0,consumer,(void*)i));
 // Wait until all consumers are published before producing.
 for(unsigned i=0;i<CONSUMERS;i++)while((atomic_load(&broker.consumers[i].reg_state)&3)!=2)sched_yield();
 uint64_t published=0,dropped=0;
 for(unsigned i=0;i<FRAMES;i++){
  immutable_backing[i]=0x100000000ull+i;
  FxFrameDescriptor d={.address=(uintptr_t)&immutable_backing[i],.timestamp=immutable_backing[i]+seed,.user_tag=immutable_backing[i],.bytes=8,.width=1,.height=1,.stride=8};uint64_t seq=0;
  FxResult r=fx_frame_broker_publish(&broker,&d,&seq);
  if(r==FX_OK)assert(seq==++published);else{assert(r==FX_BUSY);dropped++;}
  if(i%16==0)sched_yield();
 }
 atomic_store_explicit(&done,1,memory_order_release);for(unsigned i=0;i<CONSUMERS;i++)assert(!pthread_join(threads[i],0));
 fx_frame_broker_close(&broker);assert(fx_frame_broker_quiesced(&broker)&&atomic_load(&broker.published)==published&&published+dropped==FRAMES);
 uint64_t total=0;for(unsigned i=0;i<CONSUMERS;i++){assert(consumed[i]>0&&last[i]<=published);total+=consumed[i];}
 printf("seed=%u slots=%u published=%llu skipped=%llu leases=%llu 8 concurrent ordered/latest consumers PASS\n",seed,slots,(unsigned long long)published,(unsigned long long)dropped,(unsigned long long)total);
}
