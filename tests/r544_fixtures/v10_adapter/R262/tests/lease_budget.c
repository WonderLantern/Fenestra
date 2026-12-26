#include "fenestra_frame_broker.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
static FxFrameBroker b;
static uint64_t backing;
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned j=0;j<1000;j++){
  unsigned slots=1+(j%64);assert(fx_frame_broker_init(&b,slots,(uint64_t)seed*1000+j+1)==FX_OK);
  FxFrameDescriptor d={.address=(uintptr_t)&backing,.bytes=8,.width=1,.height=1,.stride=8};
  assert(fx_frame_broker_publish(&b,&d,0)==FX_OK);
  /* Wave 7D v2 lifts R15-06: >32 sequential subscribe/acquire/release cycles on one published frame MUST succeed with unique 64-bit tokens. */
  uint64_t prev_tok=0;
  for(unsigned i=0;i<64;i++){
   unsigned id=(i+seed)%16;FxFrameLease l;
   assert(fx_frame_broker_subscribe(&b,id,FX_FRAME_POLICY_LATEST)==FX_OK);
   assert(fx_frame_broker_acquire(&b,id,&l)==FX_OK&&l.lease_token>prev_tok);
   prev_tok=l.lease_token;
   assert(fx_frame_broker_release(&b,&l)==FX_OK&&fx_frame_broker_unsubscribe(&b,id)==FX_OK);
  }
  /* Simultaneous concurrent cap: 32 un-released leases succeed, 33rd returns FX_BUDGET, and releasing 1 recovers FX_OK. */
  FxFrameLease held[FX_FRAME_BROKER_MAX_LEASES];
  for(unsigned i=0;i<FX_FRAME_BROKER_MAX_LEASES;i++){
   unsigned id=i%FX_FRAME_BROKER_CONSUMERS;
   assert(fx_frame_broker_subscribe(&b,id,FX_FRAME_POLICY_LATEST)==FX_OK);
   assert(fx_frame_broker_acquire(&b,id,&held[i])==FX_OK&&held[i].lease_token>prev_tok);
   prev_tok=held[i].lease_token;
   assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);
  }
  FxFrameLease extra;
  assert(fx_frame_broker_subscribe(&b,0,FX_FRAME_POLICY_LATEST)==FX_OK);
  assert(fx_frame_broker_acquire(&b,0,&extra)==FX_BUDGET);
  assert(fx_frame_broker_release(&b,&held[0])==FX_OK);
  assert(fx_frame_broker_acquire(&b,0,&extra)==FX_OK&&extra.lease_token>prev_tok);
  assert(fx_frame_broker_release(&b,&extra)==FX_OK);
  for(unsigned i=1;i<FX_FRAME_BROKER_MAX_LEASES;i++)assert(fx_frame_broker_release(&b,&held[i])==FX_OK);
  assert(fx_frame_broker_publish(&b,&d,0)==FX_OK&&fx_frame_broker_acquire(&b,0,&extra)==FX_OK&&extra.desc.sequence==2);
  assert(fx_frame_broker_release(&b,&extra)==FX_OK&&fx_frame_broker_unsubscribe(&b,0)==FX_OK);
  fx_frame_broker_close(&b);assert(fx_frame_broker_quiesced(&b));
 }
 printf("seed=%u 1000 capacities/v2 unlimited sequential reuse + 32-concurrent cap + recovery PASS\n",seed);
}
