#include "fenestra_frame_broker.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxFrameBroker b;
static unsigned char payload[64];
int main(void){
 unsigned trials=0;
 for(unsigned slots=1;slots<=64;slots++)for(unsigned policy=1;policy<=2;policy++)for(unsigned i=0;i<8;i++){
  unsigned id=i%FX_FRAME_BROKER_CONSUMERS;
  FxFrameDescriptor d={.address=(uintptr_t)payload,.bytes=sizeof payload,.timestamp=i};
  uint64_t epoch=3+trials*2;
  assert(fx_frame_broker_init(&b,slots,epoch)==FX_OK&&fx_frame_broker_subscribe(&b,id,policy)==FX_OK);
  uint64_t seq=0;FxFrameLease old,copy,current;
  assert(fx_frame_broker_publish(&b,&d,&seq)==FX_OK&&seq==1);
  assert(fx_frame_broker_acquire(&b,id,&old)==FX_OK);copy=old;
  assert(fx_frame_broker_release(&b,&old)==FX_OK);
  assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);
  fx_frame_broker_close(&b);assert(fx_frame_broker_quiesced(&b));
  // Ordinary legal reboot/epoch reuse; copied old lease must not release a new lease.
  assert(fx_frame_broker_init(&b,slots,epoch+1)==FX_OK&&fx_frame_broker_subscribe(&b,id,policy)==FX_OK);
  assert(fx_frame_broker_publish(&b,&d,&seq)==FX_OK&&seq==1&&fx_frame_broker_acquire(&b,id,&current)==FX_OK);
  assert(fx_frame_broker_release(&b,&copy)==FX_STALE&&fx_frame_broker_release(&b,&current)==FX_OK);
  assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);
  // Accelerated equivalent state of cyclic eviction after UINT64_MAX-3 publications,
  // every slot has its corresponding generation and last sequence, no outstanding leases.
  uint64_t near=UINT64_MAX-3;
  atomic_store(&b.sequence,near);atomic_store(&b.published,near);
  for(unsigned k=0;k<slots;k++){
   uint64_t count=(near-1-k)/slots+1;
   uint64_t last=(uint64_t)k+1+(count-1)*slots;
   uint64_t slot_gen=1+count%UINT64_C(0x3fffffff);
   b.slots[k].desc=d;b.slots[k].desc.sequence=last;
   atomic_store(&b.slots[k].slot_seq,last);
   atomic_store(&b.slots[k].state_word,(slot_gen<<34)|(UINT64_C(2)<<32));
   atomic_store(&b.slots[k].issued_word,slot_gen<<32);
  }
  assert(fx_frame_broker_subscribe(&b,id,policy)==FX_OK);
  assert(fx_frame_broker_acquire(&b,id,&current)==FX_OK&&current.desc.sequence==near);assert(fx_frame_broker_release(&b,&current)==FX_OK);
  for(unsigned k=0;k<2;k++){
   assert(fx_frame_broker_publish(&b,&d,&seq)==FX_OK&&seq==near+k+1);
   assert(fx_frame_broker_acquire(&b,id,&current)==FX_OK&&current.desc.sequence==seq);assert(fx_frame_broker_release(&b,&current)==FX_OK);
  }
  assert(seq==UINT64_MAX-1);
  assert(fx_frame_broker_acquire(&b,id,&current)==FX_EMPTY);
  uint64_t out=123;assert(fx_frame_broker_publish(&b,&d,&out)==FX_BUDGET&&out==123&&b.sequence==UINT64_MAX-1&&!b.producer_busy&&!b.active_ops);
  assert(fx_frame_broker_unsubscribe(&b,id)==FX_OK);fx_frame_broker_close(&b);assert(fx_frame_broker_quiesced(&b));
  trials++;
 }
 printf("PASS %u natural cross-epoch stale lease controls and accelerated coherent UINT64 terminal cursor/sequence boundary cases\n",trials);
}
