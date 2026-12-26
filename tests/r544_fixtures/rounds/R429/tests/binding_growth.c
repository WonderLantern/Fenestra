#include "fenestra_binding_store.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
static unsigned calls,fail_at,live;
static void *ma(void*c,uint32_t n){(void)c;if(++calls==fail_at)return NULL;void*p=malloc(n);if(p)live++;return p;}
static void mf(void*c,void*p){(void)c;assert(live);live--;free(p);}
int main(void){
 unsigned injected=0;
 for(unsigned trial=0;trial<128;trial++){
  FxBindingStore s={0};fx_binding_store_init(&s,(FxIndexMemory){NULL,ma,mf});
  FxBindingLease *leases[73]={0};
  uint64_t base=1+(uint64_t)trial*1000;
  for(unsigned i=0;i<8;i++)assert(fx_binding_store_take(&s,base+i,i%3,&leases[i])==FX_OK);
  unsigned used=s.used,old_live=live;
  // Ninth successful metadata lease needs hash table, chunk index, and chunk.
  // Fail each distinct allocation while preserving eight regular live leases.
  for(unsigned which=1;which<=3;which++){
   fail_at=calls+which;assert(fx_binding_store_take(&s,base+8,2,&leases[8])==FX_BUDGET);
   assert(!leases[8]&&s.active==8&&s.used==used&&live==old_live&&s.buckets==s.inline_buckets&&!s.lease_chunks);
   for(unsigned i=0;i<8;i++)assert(fx_binding_store_lease(&s,base+i)==leases[i]&&leases[i]->index==i%3);
   injected++;
  }
  fail_at=0;
  for(unsigned i=8;i<72;i++)assert(fx_binding_store_take(&s,base+i,i%3,&leases[i])==FX_OK);
  assert(s.chunks==4&&s.index_capacity==4&&s.active==72);
  FxBindingSlot **old=s.lease_chunks;uint32_t *buckets=s.buckets;used=s.used;old_live=live;
  fail_at=calls+2;assert(fx_binding_store_take(&s,base+72,0,&leases[72])==FX_BUDGET);
  assert(!leases[72]&&s.lease_chunks==old&&s.buckets==buckets&&s.used==used&&live==old_live&&s.active==72);
  for(unsigned i=0;i<72;i++)assert(fx_binding_store_lease(&s,base+i)==leases[i]);injected++;fail_at=0;
  assert(fx_binding_store_take(&s,base+72,0,&leases[72])==FX_OK&&s.chunks==5&&s.index_capacity==8);
  for(unsigned i=0;i<73;i++)assert(fx_binding_store_release(&s,leases[i])==FX_OK);
  assert(fx_binding_store_destroy(&s)==FX_OK&&!live);
 }
 printf("PASS %u legitimate bookkeeping lease initial/table/index growth allocation failure rollbacks; all previous tokens remain and retry succeeds\n",injected);
}
