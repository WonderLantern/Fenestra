#include "fenestra_module_bus.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static void *allocate(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void release_(void*c,void*p){(void)c;free(p);}
static FxResult find(FxModuleBus*b,FxPlatformOwner*o,unsigned op,const char*n,uint32_t version,FxServiceReply*a){
 FxEndpointRequest r={.version=version};strcpy(r.name,n);FxServiceRequest q={.arg={0,0,op,0},.bytes=sizeof r};memcpy(q.data,&r,sizeof r);memset(a,0,sizeof *a);return fx_module_bus_call(b,o,&q,a);
}
int main(void){
 unsigned total=0;
 for(unsigned trial=0;trial<128;trial++){
   FxModuleBus b={0};FxPlatformOwner a={.owner=1,.generation=trial+1,.phase=FX_OWNER_RUNNING},c={.owner=2,.generation=trial+2,.phase=FX_OWNER_RUNNING};
   assert(fx_module_bus_init(&b,(FxIndexMemory){NULL,allocate,release_})==FX_OK);
   char name[64];snprintf(name,sizeof name,"fixture.catalog.%u",trial);uint64_t ids[32];unsigned n=1+trial%32;FxServiceReply r;
   for(unsigned i=0;i<n;i++){
     FxPlatformOwner *own=i%2?&a:&c,*other=i%2?&c:&a;
     assert(find(&b,own,FX_BUS_PUBLISH,name,i+1,&r)==FX_OK);ids[i]=r.value[0];assert(ids[i]&&r.value[1]==own->owner&&r.value[2]==own->generation);
     assert(find(&b,own,FX_BUS_PUBLISH,name,i+1,&r)==FX_OK&&r.value[0]==ids[i]);
     assert(find(&b,other,FX_BUS_LOOKUP,name,i+1,&r)==FX_OK&&r.value[0]==ids[i]&&r.value[1]==own->owner);
     assert(find(&b,other,FX_BUS_PUBLISH,name,i+1,&r)==FX_BUSY);
   }
   assert(fx_module_bus_stop(&b,&a)==FX_OK);
   for(unsigned i=0;i<n;i++){
      if(i%2){assert(find(&b,&c,FX_BUS_LOOKUP,name,i+1,&r)==FX_EMPTY);assert(find(&b,&c,FX_BUS_PUBLISH,name,i+1,&r)==FX_OK&&r.value[0]!=ids[i]);}
      else assert(find(&b,&c,FX_BUS_LOOKUP,name,i+1,&r)==FX_OK&&r.value[0]==ids[i]);
      assert(r.value[1]==c.owner&&r.value[2]==c.generation);total++;
   }
   assert(fx_module_bus_stop(&b,&c)==FX_OK);assert(fx_module_bus_destroy(&b)==FX_OK);
 }
 printf("PASS %u ordinary versioned endpoint publication/idempotence and owner handover controls\n",total);
}
