#include "fenestra_transfers.h"
#include "fenestra_accounting.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
static unsigned fail_next,live;
static void *ma(void*c,uint32_t n){(void)c;if(fail_next){--fail_next;return NULL;}void*p=calloc(1,n);if(p)live++;return p;}
static void mf(void*c,void*p){(void)c;assert(live);live--;free(p);}
int main(void){
 for(unsigned trial=0;trial<128;trial++){
  FxIndexMemory mem={NULL,ma,mf};FxAccountState a={0};FxAccountRow *requests=NULL,*meta=NULL;
  assert(fx_account_init(&a,1,1,mem)==FX_OK&&fx_account_get(&a,"fixture.requests",FX_ACCOUNT_MANAGED,0,&requests)==FX_OK&&fx_account_get(&a,"fixture.metadata",FX_ACCOUNT_MANAGED,0,&meta)==FX_OK);
  FxTransfers t={0};assert(fx_transfers_init(&t,mem,fx_account_observer(requests),fx_account_observer(meta),sizeof(FxTransferBlock)*2)==FX_OK);
  unsigned char buffers[FX_TRANSFER_INLINE+2][32]={{0}};FxTransferClaim c[FX_TRANSFER_INLINE];unsigned expected=0;
  for(unsigned i=0;i<FX_TRANSFER_INLINE;i++){unsigned len=1+(trial+i)%32;c[i]=fx_transfers_begin(&t,(uintptr_t)buffers[i],len);assert(c[i].slot);expected+=len;}
  assert(atomic_load(&requests->used)==expected&&atomic_load(&requests->retained)==expected);
  fail_next=1;FxTransferClaim untracked=fx_transfers_begin(&t,(uintptr_t)buffers[FX_TRANSFER_INLINE],17);assert(!untracked.slot&&untracked.bytes==17&&!fail_next);
  FxAccountInfo info;fx_account_info(&a,&info);assert(info.flags&FX_ACCOUNT_PARTIAL&&info.flags&FX_ACCOUNT_METADATA_FAILED&&!(info.flags&FX_ACCOUNT_INVALID));
  assert(atomic_load(&requests->used)==expected+17&&atomic_load(&requests->retained)==expected+17&&atomic_load(&t.untracked)==1);
  // The locally owned synthetic request is immediately freed; observer
  // cancel accounts that known release without inventing metadata.
  fx_transfers_cancel(&t,&untracked);assert(!untracked.bytes&&atomic_load(&requests->used)==expected&&atomic_load(&requests->retained)==expected);
  FxTransferClaim recovered=fx_transfers_begin(&t,(uintptr_t)buffers[FX_TRANSFER_INLINE+1],19);assert(recovered.slot);
  FxTransferClaim finish=fx_transfers_claim(&t,(uintptr_t)buffers[FX_TRANSFER_INLINE+1]);assert(finish.slot==recovered.slot);fx_transfers_complete(&t,&finish);
  for(unsigned i=0;i<FX_TRANSFER_INLINE;i++){finish=fx_transfers_claim(&t,(uintptr_t)buffers[i]);assert(finish.slot==c[i].slot);fx_transfers_complete(&t,&finish);}
  assert(!atomic_load(&requests->used)&&!atomic_load(&requests->retained)&&!atomic_load(&requests->units));
  // Reboot-lifetime block: fixture ends only after all live records completed.
  FxTransferBlock *b=atomic_load(&t.blocks);assert(b&&!b->next);mf(NULL,b);fx_allocation_observe(fx_account_observer(meta),sizeof(*b),FX_ALLOC_FREE_PUBLISHED);
  assert(fx_account_destroy(&a)==FX_OK&&!live);
 }
 printf("PASS 128 legitimate transfer tracking metadata failures with accounting PARTIAL, exact known cancellation and normal recovery\n");
}
