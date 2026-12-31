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
  uint32_t seen=0;
  for(unsigned i=0;i<32;i++){
   unsigned id=(i+seed)%16;FxFrameLease l;assert(fx_frame_broker_subscribe(&b,id,FX_FRAME_POLICY_LATEST)==FX_OK&&fx_frame_broker_acquire(&b,id,&l)==FX_OK&&! (seen&l.lease_token));seen|=l.lease_token;
   assert(fx_frame_broker_release(&b,&l)==FX_OK&&fx_frame_broker_unsubscribe(&b,id)==FX_OK);
  }
  assert(seen==0xffffffffU);
  FxFrameLease l;assert(fx_frame_broker_subscribe(&b,0,FX_FRAME_POLICY_LATEST)==FX_OK);
  assert(fx_frame_broker_acquire(&b,0,&l)==FX_BUDGET); // monotonic issued token exhaustion, no active leases left
  assert(fx_frame_broker_publish(&b,&d,0)==FX_OK&&fx_frame_broker_acquire(&b,0,&l)==FX_OK&&l.desc.sequence==2);
  assert(fx_frame_broker_release(&b,&l)==FX_OK&&fx_frame_broker_unsubscribe(&b,0)==FX_OK);
  fx_frame_broker_close(&b);assert(fx_frame_broker_quiesced(&b));
 }
 printf("seed=%u 1000 capacities/token exhaustion/new publication recovery controls PASS\n",seed);
}
