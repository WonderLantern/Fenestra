#include "fenestra_accounting.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
int main(void){
 unsigned cases=0;
 for(unsigned mode=0;mode<2;mode++)for(uint64_t delta=1;delta<=512;delta++){
    FxAccountState s={0};FxAccountRow row={0};
    assert(fx_account_init(&s,1,1,(FxIndexMemory){0})==FX_OK);
    uint32_t kind=mode?FX_ACCOUNT_MANAGED:FX_ACCOUNT_VIEW;
    assert(fx_account_register_static(&s,&row,"fixture.math",kind,0)==FX_OK);
    uint64_t total=UINT64_MAX-delta;
    assert(fx_account_acquire(&row,total,1,0)==FX_OK);
    assert(fx_account_acquire(&row,delta,1,0)==FX_OK);
    assert(atomic_load(&row.used)==UINT64_MAX&&atomic_load(&row.units)==2);
    assert(fx_account_acquire(&row,1,1,0)==FX_STATE);
    FxAccountInfo info;fx_account_info(&s,&info);assert(info.flags&FX_ACCOUNT_INVALID);
    assert(atomic_load(&row.used)==UINT64_MAX&&atomic_load(&row.units)==2);
    assert(fx_account_release(&row,delta,1,0)==FX_OK&&fx_account_release(&row,total,1,0)==FX_OK);
    fx_account_info(&s,&info);assert(info.used==0&&atomic_load(&row.used)==0&&atomic_load(&row.units)==0);
    cases++;
 }
 printf("PASS %u synthetic advisory 64-bit accounting boundary checks\n",cases);
}
