#include "fenestra_slot_pool.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
static unsigned calls,fail_at,live;
static void *allocate(void*c,uint32_t n){(void)c;if(++calls==fail_at)return NULL;void*p=malloc(n);if(p)live++;return p;}
static void release(void*c,void*p){(void)c;assert(live);live--;free(p);}
int main(void){
 unsigned failures=0;
 const unsigned sizes[]={1,32,128,2048,4096,8192,16384,32768};
 for(unsigned trial=0;trial<128;trial++){
  FxSlotPool p={0};FxSlotBudget budget={.limit=8*1024*1024};unsigned bytes=sizes[trial%8];
  assert(fx_slot_pool_init(&p,(FxIndexMemory){NULL,allocate,release},&budget,bytes)==FX_OK);
  unsigned chunk=16;if(p.stride>4096){chunk=65536/p.stride;if(!chunk)chunk=1;if(chunk>16)chunk=16;}
  unsigned n=4*chunk;void *slots[65]={0};uint64_t tokens[65]={0},token=0;void*entry=NULL;
  fail_at=calls+2;assert(fx_slot_pool_take(&p,&entry,&token)==FX_BUDGET);
  assert(!entry&&!p.capacity&&!p.chunks&&!budget.used&&!live);failures++;fail_at=0;
  for(unsigned k=0;k<n;k++){assert(fx_slot_pool_take(&p,&slots[k],&tokens[k])==FX_OK);memset(slots[k],(unsigned char)(k+trial),bytes);}
  assert(p.chunk_count==4&&p.index_capacity==4&&p.used==n);
  unsigned before_live=live,before_used=budget.used,before_capacity=p.capacity,before_issued=p.issued;
  void **before_chunks=p.chunks;
  fail_at=calls+2;assert(fx_slot_pool_take(&p,&entry,&token)==FX_BUDGET);
  assert(!entry&&p.chunks==before_chunks&&p.capacity==before_capacity&&p.issued==before_issued&&p.used==n&&live==before_live&&budget.used==before_used);
  for(unsigned k=0;k<n;k++){assert(fx_slot_pool_get(&p,tokens[k])==slots[k]&&((unsigned char*)slots[k])[bytes-1]==(unsigned char)(k+trial));}
  failures++;fail_at=0;
  assert(fx_slot_pool_take(&p,&slots[n],&tokens[n])==FX_OK&&p.chunk_count==5&&p.index_capacity==8);
  for(unsigned k=0;k<=n;k++)assert(fx_slot_pool_get(&p,tokens[k])==slots[k]&&fx_slot_pool_release(&p,tokens[k])==FX_OK);
  assert(fx_slot_pool_destroy(&p)==FX_OK&&!budget.used&&!live);
 }
 printf("PASS %u legal slot pool initial/index-growth allocation failure rollbacks, stable existing tokens/payloads and retry\n",failures);
}
