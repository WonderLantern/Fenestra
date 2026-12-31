#include "fenestra_capacity.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
static void *allocate(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void release_(void*c,void*p){(void)c;free(p);}
int main(void){
 unsigned tested=0;
 for(uint64_t k=1;k<=1024;k++){
    FxCapacityRegistry reg={0};FxCapacityDomain domain={0};
    assert(fx_capacity_init(&reg,(FxIndexMemory){NULL,allocate,release_},(FxAllocationObserver){0})==FX_OK);
    assert(fx_capacity_register(&reg,&domain,"fixture.capacity",0,0)==FX_OK);
    assert(fx_capacity_seed(&domain,UINT64_MAX-k,0)==FX_OK);fx_capacity_publish(&reg);
    FxCapacityClaim ok=fx_capacity_acquire(&domain,k);assert(ok.domain==&domain&&ok.units==k);
    FxCapacityInfo info;fx_capacity_info(&domain,&info);assert(info.used==UINT64_MAX&&!(info.flags&FX_CAPACITY_INVALID));
    FxCapacityClaim refused=fx_capacity_acquire(&domain,1);assert(!refused.domain);
    fx_capacity_info(&domain,&info);assert(info.used==UINT64_MAX&&(info.flags&FX_CAPACITY_INVALID));
    fx_capacity_release(&ok,0);fx_capacity_info(&domain,&info);assert(info.used==UINT64_MAX-k&&info.epoch==2&&info.released==1);
    assert(fx_capacity_destroy(&reg)==FX_BUSY);tested++;
 }
 printf("PASS %u synthetic 64-bit advisory counter upper-bound and retained-state checks\\n",tested);
}
