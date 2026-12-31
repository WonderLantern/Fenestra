#include "fenestra.h"
#include <assert.h>
#include <stdio.h>
int main(void){
 unsigned n=0;
 for(unsigned d=1;d<=256;d++)for(unsigned i=0;i<8;i++){
  FxRuntime r;uint64_t bytes=4096+256*i,now=UINT64_MAX-d+1;
  fx_init(&r,1,bytes);assert(fx_begin(&r,1,bytes,now,d)==FX_ARGUMENT);
  assert(r.phase==FX_DISABLED&&r.first_fault.reason==FX_ARGUMENT&&r.first_fault.detail==d&&!r.reserved_bytes&&fx_release_allowed(&r));
  // Legal owner admission/lease release with original clock advancing exactly to deadline.
  uint64_t t=1000+i;fx_init(&r,1,bytes);assert(fx_begin(&r,1,bytes,t,d)==FX_OK&&fx_prepared(&r,t)==FX_OK&&fx_publish(&r,t)==FX_OK);
  FxLease l,c;assert(fx_acquire(&r,1,t,&l)==FX_OK);c=l;
  assert(fx_release(&r,l,t+d)==FX_TIMEOUT&&r.phase==FX_PANIC&&r.first_fault.detail==t+d&&r.outstanding==1&&r.reserved_bytes==bytes);
  // Legitimate retention-release cleanup after a timeout.
  assert(fx_release(&r,c,t+d)==FX_OK&&!r.outstanding&&r.reserved_bytes==bytes&&!fx_release_allowed(&r));
  assert(fx_release(&r,c,t+d)==FX_STALE&&!r.outstanding&&r.first_fault.reason==FX_TIMEOUT);
  n+=2;
 }
 printf("PASS %u actual runtime admission positive-duration initial overflow and lease release on exact deadline/retained panic cleanup cases\n",n);
}
