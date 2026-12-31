#include "fenestra_capacity.h"
#include "fenestra_extensions.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
static unsigned fail,live,wakes,offset,misaligned_released;static void *raw,*shifted;
static void *alloc_(void *ctx,uint32_t n){(void)ctx;if(fail){fail--;raw=calloc(1,n+8);assert(raw);shifted=(char*)raw+offset;live++;return shifted;}void*p=calloc(1,n);if(p)live++;return p;}
static void release_(void *ctx,void*p){(void)ctx;assert(live);live--;if(p==shifted){assert(raw);free(raw);raw=shifted=NULL;misaligned_released++;}else free(p);}
static void *native_alloc(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void native_free(void*p){free(p);}
static void wake_(void*ctx){(*(unsigned*)ctx)++;}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxResult call(FxPlatformOwner*o,uint64_t*cookie,unsigned op,uint64_t idx,const char*name,uint64_t observed,FxServiceReply*a){
 FxServiceRequest q={.arg={0,0,op,idx}};if(name){FxCapacityRequest request={.observed=observed};strcpy(request.name,name);memcpy(q.data,&request,sizeof(request));q.bytes=sizeof(request);}memset(a,0,sizeof(*a));return fx_capacity_resource(NULL,FX_RESOURCE_CALL,NULL,o,1,cookie,&q,a);
}
int main(void){
 unsigned checked=0,failed=0;
 for(unsigned trial=0;trial<256;trial++){
  FxCapacityRegistry r={0};FxCapacityDomain domain[32]={0};char names[32][64]={{0}};
  FxPlatformOwner *o=calloc(1,sizeof(*o));assert(o);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)native_alloc,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)native_free,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
  assert(fx_platform_init(o,&platform,1,1,0)==FX_OK);
  o->capacity=&r;o->wake_context=&wakes;atomic_store(&o->wake_callback,(uintptr_t)wake_);
  assert(fx_capacity_init(&r,(FxIndexMemory){NULL,alloc_,release_},(FxAllocationObserver){0})==FX_OK);
  unsigned n=1+trial%32;for(unsigned i=0;i<n;i++){
   // Names deliberately not monotonic; enumeration is by stable publication ID.
   snprintf(names[i],64,"fixture.queue.%02u",(i*13+trial)%32);
   assert(fx_capacity_register(&r,&domain[i],names[i],i+1,0)==FX_OK);
  }
  fx_capacity_publish(&r);uint64_t cookie=0;
  assert(fx_capacity_resource(NULL,FX_RESOURCE_ATTACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK);
  uint64_t index=0;FxServiceReply a;
  for(unsigned i=0;i<n;i++){
   assert(call(o,&cookie,FX_CAPACITY_ENUM,index,NULL,0,&a)==FX_OK);
   FxCapacityInfo info;memcpy(&info,a.data,sizeof(info));
   assert(info.id==i+1&&a.value[0]==i+1&&a.bytes==sizeof(info)&&!strcmp(info.name,names[i])&&info.limit==i+1&&info.epoch==1);
   index=info.id;checked++;
  }
  assert(call(o,&cookie,FX_CAPACITY_ENUM,index,NULL,0,&a)==FX_EMPTY);
  unsigned j=trial%n;
  assert(call(o,&cookie,FX_CAPACITY_QUERY,0,names[j],0,&a)==FX_OK&&a.value[0]==1);
  unsigned old_wake=wakes,old_used=atomic_load(&r.metadata_used);offset=1+trial%7;unsigned old_released=misaligned_released;fail=1;
  assert(call(o,&cookie,FX_CAPACITY_WATCH,0,names[j],1,&a)==FX_BUDGET&&!fail&&wakes==old_wake);
  assert(misaligned_released==old_released+1&&!raw&&!shifted);assert(atomic_load(&r.metadata_used)==old_used&&!domain[j].active_watches&&atomic_load(&r.flags)&FX_CAPACITY_METADATA_FAILED);failed++;
  assert(call(o,&cookie,FX_CAPACITY_WATCH,0,names[j],1,&a)==FX_OK&&a.value[1]==1&&domain[j].active_watches==1);
  FxCapacityClaim claim=fx_capacity_acquire(&domain[j],2);assert(claim.domain==&domain[j]);
  fx_capacity_release(&claim,0);assert(wakes==old_wake+1&&!domain[j].active_watches);
  assert(call(o,&cookie,FX_CAPACITY_QUERY,0,names[j],0,&a)==FX_OK&&a.value[0]==2);
  assert(fx_capacity_resource(NULL,FX_RESOURCE_DETACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK&&!cookie);
  assert(fx_capacity_destroy(&r)==FX_OK&&!live&&!o->capacity_watches);free(o);
 }
 printf("PASS: %u stable-ID catalog entries and %u watch adapter alignment refusal/retry cases, exact wake/metadata retirement\n",checked,failed);
}
