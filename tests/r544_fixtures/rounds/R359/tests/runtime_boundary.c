#include "fenestra.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
static void disabled(const FxRuntime*r,FxResult reason,uint64_t detail){
 assert(r->phase==FX_DISABLED&&r->attempted==1&&r->generation==0&&r->fault_count==1&&r->first_fault.reason==reason&&r->first_fault.detail==detail&&r->first_fault.phase==FX_BYPASS&&!r->reserved_bytes&&!r->outstanding&&fx_release_allowed(r));
}
int main(void){
 unsigned cases=0;
 for(unsigned bit=0;bit<64;bit++)for(unsigned n=0;n<32;n++){
  uint64_t cap=UINT64_C(1)<<bit, bytes=1+((uint64_t)n<<20), t=UINT64_MAX-100-4*n;
  FxRuntime r;
  fx_init(&r,~cap,bytes);assert(fx_begin(&r,cap,bytes,t,100)==FX_CAPABILITY);disabled(&r,FX_CAPABILITY,cap);
  fx_init(&r,~UINT64_C(0),bytes-1);assert(fx_begin(&r,cap,bytes,t,100)==FX_BUDGET);disabled(&r,FX_BUDGET,bytes);
  fx_init(&r,cap,bytes);assert(fx_begin(&r,cap,bytes,t,100)==FX_OK&&r.generation==1&&r.reserved_bytes==bytes);
  assert(fx_prepared(&r,t)==FX_OK&&fx_publish(&r,t)==FX_OK);
  FxLease l[FX_MAX_LEASES];for(unsigned i=0;i<FX_MAX_LEASES;i++)assert(fx_acquire(&r,1,t,&l[i])==FX_OK&&l[i].id==i+1);
  assert(fx_execution_idle(&r,t)==FX_BUSY);
  assert(fx_disable(&r,t,100)==FX_OK&&fx_confirm_quiesced(&r,1,t)==FX_OK);
  for(unsigned i=FX_MAX_LEASES;i>0;i--){assert(fx_release(&r,l[i-1],t)==FX_OK&&r.outstanding==i-1);assert(fx_release_allowed(&r)==(i==1));}
  assert(r.phase==FX_DISABLED&&!r.reserved_bytes);
  fx_init(&r,cap,bytes);assert(fx_begin(&r,cap,bytes,t,100)==FX_OK);
  assert(fx_prepared(&r,t+1)==FX_OK);
  if(n==0){
   assert(fx_publish(&r,t+1)==FX_BOUNDS&&r.phase==FX_PANIC&&r.reserved_bytes==bytes&&!fx_release_allowed(&r));
  }else{
   assert(fx_publish(&r,t+1)==FX_OK);
   // Valid long-idle schedule near an overflowing monotonic clock.
   assert(fx_execution_idle(&r,t+1)==FX_OK&&fx_poll(&r,UINT64_MAX-99)==FX_OK);
   assert(fx_execution_resume(&r,UINT64_MAX-99)==FX_BOUNDS&&r.phase==FX_PANIC&&r.reserved_bytes==bytes&&!fx_release_allowed(&r));
  }
  cases+=4;
 }
 printf("PASS %u runtime legal feature/budget refusal, 64-lease drain and clock deadline overflow controls\n",cases);
}
