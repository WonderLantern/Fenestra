#include "fenestra_file_observer.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
static char drive='A';char fx_core_boot_drive(void){return drive;}
static void *memalloc(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void memfree(void*c,void*p){(void)c;free(p);}
int main(void){
 unsigned groups=0;
 for(unsigned trial=0;trial<512;trial++){
  FxCapacityRegistry r={0};FxCapacityDomain a={0},b={0};
  assert(fx_capacity_init(&r,(FxIndexMemory){NULL,memalloc,memfree},(FxAllocationObserver){0})==FX_OK);
  assert(fx_capacity_register(&r,&a,"camera.card.streams.a",4,7)==FX_OK);
  if(trial&1)assert(fx_capacity_register(&r,&b,"camera.card.streams.b",8,7)==FX_OK);
  FxFileObserver obs=fx_capacity_file_observer(&r);
  drive=(trial%3==0?'A':trial%3==1?'B':'C');
  FxCapacityClaim pre=fx_file_observe_open(obs,3);assert(!pre.domain);
  fx_capacity_publish(&r);
  FxCapacityDomain*d=(drive=='B'&&(trial&1))?&b:&a;
  FxCapacityClaim failed=fx_file_observe_open(obs,-19);assert(!failed.domain&&atomic_load(&d->failed)==1&&atomic_load(&d->last_error)==(uint32_t)-19);
  FxCapacityClaim c=fx_file_observe_open(obs,4);assert(c.domain==d&&atomic_load(&d->used)==1&&atomic_load(&d->peak)==1);
  FxCapacityClaim c2=fx_file_observe_open(obs,5);assert(c2.domain==d&&atomic_load(&d->used)==2);
  fx_file_observe_close(obs,&c,9);assert(c.domain==d&&c.retained&&atomic_load(&d->used)==2&&atomic_load(&d->retained)==1);
  fx_file_observe_retain(obs,&c2);assert(atomic_load(&d->retained)==2);
  // A descriptor's accounting stays with the original observer claim,
  // independent of a subsequent logical boot-drive indicator.
  drive='A';
  fx_file_observe_close(obs,&c,0);fx_file_observe_close(obs,&c2,0);
  assert(!c.domain&&!c2.domain&&!atomic_load(&d->used)&&!atomic_load(&d->retained)&&atomic_load(&d->released)==2&&atomic_load(&d->epoch)==3);
  assert(fx_capacity_destroy(&r)==FX_OK);groups++;
 }
 printf("PASS %u synthetic file observer open/close/error/retry and drive fallback cases\n",groups);
}
