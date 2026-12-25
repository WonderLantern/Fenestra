#include "fenestra_platform.h"
#include "fenestra_binding_store.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
enum {N=16000,TRIALS=64};
static uint32_t rng=4612349u;
static uint32_t random_word(void){rng^=rng<<13;rng^=rng>>17;rng^=rng<<5;return rng;}
static void *allocate(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void release_(void*c,void*p){(void)c;free(p);}
int main(void){
 unsigned passed=0;
 uint32_t *values=malloc(N*sizeof(*values));char (*names)[64]=malloc(N*sizeof(*names));assert(values&&names);
 for(unsigned trial=0;trial<TRIALS;trial++){
   FxBindingStore store;fx_binding_store_init(&store,(FxIndexMemory){NULL,allocate,release_});
   for(unsigned i=0;i<N;i++){
     values[i]=i;snprintf(names[i],64,"fixture.telemetry.%u.%u.%08x",trial,i,random_word());
     FxNamedBinding d={.name=names[i],.kind=FX_BIND_TABLE,.version=1,.bytes=sizeof(values[i]),.address=(uintptr_t)&values[i]};
     uint32_t id=UINT32_MAX;assert(fx_binding_store_declare(&store,&d,&id)==FX_OK&&id==i);
   }
   for(unsigned j=0;j<N;j++){
     unsigned i=(j*7919u)%N;uint32_t id=UINT32_MAX,steps=0;
     const FxNamedBinding *d=fx_binding_store_find(&store,names[i],&id,&steps);
     assert(d&&id==i&&d->address==(uintptr_t)&values[i]&&d->bytes==sizeof values[i]&&!strcmp(d->name,names[i]));
     assert(d==fx_binding_store_declaration(&store,i)&&steps>0);
     passed++;
   }
   assert(fx_binding_store_destroy(&store)==FX_OK);
 }
 free(names);free(values);printf("PASS %u ordinary uniquely named trusted binding declarations and exact indexed/lookup metadata checks\n",passed);
}
