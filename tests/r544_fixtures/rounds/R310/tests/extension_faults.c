#include "fenestra_extensions.h"
#include "fenestra_native_context.h"
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
typedef struct { unsigned fail,allocs,frees; uint64_t counter,hz; unsigned clkfail; void (*during)(void *); void *context; } Heap;
static void *alloc(void *v,uint32_t n) {Heap*h=v;if(h->fail){h->fail--;return NULL;} if(h->during){void(*fn)(void*)=h->during;h->during=NULL;fn(h->context);} void*p=calloc(1,n); if(p)h->allocs++;return p;}
static void release(void *v,void*p){Heap*h=v;h->frees++;free(p);}
static FxResult call(void*v,const FxNamedBinding*b,const uint64_t a[8],uint64_t*r){Heap*h=v;(void)b;if(a[0]==FX_CONTEXT_COUNTER){if(h->clkfail==1)return FX_IO;*r=h->counter;} else {assert(a[0]==FX_CONTEXT_FREQUENCY);if(h->clkfail==2)return FX_IO;*r=h->hz;}return FX_OK;}
static const FxNamedBinding cbind={.name="core.context"};
const FxNamedBinding *fx_platform_find(const FxPlatformOwner*o,const char*n){return o->platform&&o->platform->io.call&&!strcmp(n,"core.context")?&cbind:NULL;}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
FxResult fx_platform_module_range(FxPlatformOwner*o,uint64_t a,uint32_t n,uint32_t w){(void)o;(void)a;(void)n;(void)w;return FX_BOUNDS;}
FxResult fx_platform_module_transfer(FxPlatformOwner*o,uint64_t a,void*p,uint32_t n,uint32_t w){(void)o;(void)a;(void)p;(void)n;(void)w;return FX_BOUNDS;}
static FxResult req(FxExtensionDomain*d,FxPlatformOwner*o,uint64_t*cookie,const char*name,uint64_t cmd,uint64_t token,const void*data,uint32_t bytes,FxServiceReply*r){
 FxNamedBinding b={.name=name}; FxServiceRequest q={0}; q.arg[2]=cmd;q.arg[3]=token;q.bytes=bytes;if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof(*r));return fx_extensions_resource(d,FX_RESOURCE_CALL,&b,o,0,cookie,&q,r);
}
static FxResult attach(FxExtensionDomain*d,FxPlatformOwner*o,uint64_t*c){FxNamedBinding b={.name="core.providers"};return fx_extensions_resource(d,FX_RESOURCE_ATTACH,&b,o,0,c,NULL,NULL);}
static FxResult provider(void*v,const FxProviderClient*c,uint64_t op,const void*p,uint32_t n,FxServiceReply*r){(void)v;(void)c;(void)p;(void)n;r->value[0]=op;return FX_OK;}
typedef struct {FxExtensionDomain*d; FxPlatformOwner*o; FxProviderDeclaration *p;uint64_t token;} Race;
static void publish(void*v){Race*x=v;assert(fx_provider_publish(x->d,x->o,x->p,&x->token)==FX_OK);}
int main(void){
 Heap h={0};FxIndexMemory m={&h,alloc,release};FxPlatform plat={.io={.context=&h,.call=call}};
 FxPlatformOwner *a=calloc(1,sizeof(*a)),*b=calloc(1,sizeof(*b));assert(a&&b);a->owner=1;b->owner=2;a->phase=b->phase=FX_OWNER_RUNNING;a->platform=b->platform=&plat;
 h.fail=1;assert(!fx_extensions_create(m,1000000));FxExtensionDomain*d=fx_extensions_create(m,1000000);assert(d);uint64_t ca=0,cb=0;
 h.fail=1;assert(attach(d,a,&ca)==FX_BUDGET);assert(!ca);assert(attach(d,a,&ca)==FX_OK);assert(attach(d,b,&cb)==FX_OK);
 FxServiceReply r;assert(req(d,a,&ca,"core.providers",FX_PROVIDER_QUERY,0,NULL,0,&r)==FX_OK);uint64_t base=r.value[2];
 FxProviderDeclaration p={.name="test.provider",.version=1,.call=provider};uint64_t token=0;
 h.fail=1;assert(fx_provider_publish(d,a,&p,&token)==FX_BUDGET);assert(req(d,a,&ca,"core.providers",FX_PROVIDER_QUERY,0,NULL,0,&r)==FX_OK&&r.value[2]==base);
 Race race={d,b,&p,0};h.during=publish;h.context=&race;assert(fx_provider_publish(d,a,&p,&token)==FX_BUSY);assert(race.token);
 assert(req(d,a,&ca,"core.providers",FX_PROVIDER_QUERY,0,NULL,0,&r)==FX_OK);uint64_t used=r.value[2];assert(used>base);
 FxProviderLookup l={.name="test.provider",.minimum=1,.maximum=1};FxProviderInfo info;assert(fx_provider_lookup(d,&l,&info)==FX_OK&&info.owner==2&&info.token==race.token);
 assert(fx_provider_remove(d,b,race.token)==FX_OK);assert(fx_provider_publish(d,a,&p,&token)==FX_OK&&token>race.token);
 assert(req(d,a,&ca,"core.providers",FX_PROVIDER_QUERY,0,NULL,0,&r)==FX_OK&&r.value[2]==used);
 // Legitimate allocations fail and recover without altering live state or leaking reserved budget.
 h.fail=1;assert(req(d,a,&ca,"core.time",FX_TIME_CREATE,0,NULL,0,&r)==FX_BUDGET);
 assert(req(d,a,&ca,"core.time",FX_TIME_CREATE,0,NULL,0,&r)==FX_OK);uint64_t timer=r.value[0];
 FxTimerRequest tr={timer,UINT64_MAX-5,3};assert(req(d,a,&ca,"core.time",FX_TIME_ARM,0,&tr,sizeof(tr),&r)==FX_OK);
 fx_extensions_pulse(a,UINT64_MAX);assert(req(d,a,&ca,"core.time",FX_TIME_POLL,timer,NULL,0,&r)==FX_OK);FxTimerInfo ti;memcpy(&ti,r.data,sizeof(ti));assert(ti.expirations==2&&!ti.armed&&a->tick_subscriptions==0);
 assert(req(d,a,&ca,"core.time",FX_TIME_RELEASE,timer,NULL,0,&r)==FX_OK);
 assert(req(d,a,&ca,"core.time",FX_TIME_CREATE,0,NULL,0,&r)==FX_OK&&r.value[0]>timer);
 // Actual time conversion and fallback when native clock errors/returns zero.
 a->module_time_ms=123;h.counter=9000000;h.hz=3000000;
 for(unsigned i=0;i<5;i++){h.clkfail=i<3?i:0;h.hz=i==3?0:i==4?UINT64_C(1)<<32:3000000;
 assert(req(d,a,&ca,"core.time",FX_TIME_QUERY,0,NULL,0,&r)==FX_OK);assert(r.value[0]==(i==0?3000:123));}
 h.fail=1;assert(req(d,a,&ca,"core.logs",FX_LOG_QUERY,0,NULL,0,&r)==FX_BUDGET);
 assert(req(d,a,&ca,"core.logs",FX_LOG_CONFIGURE,16,NULL,0,&r)==FX_OK);
 FxLogWrite w={.level=FX_LOG_INFO,.bytes=4,.text="test"};assert(req(d,a,&ca,"core.logs",FX_LOG_WRITE,0,&w,sizeof(w),&r)==FX_OK);
 h.fail=1;assert(req(d,a,&ca,"core.logs",FX_LOG_CONFIGURE,32,NULL,0,&r)==FX_BUDGET);
 assert(req(d,a,&ca,"core.logs",FX_LOG_READ,1,NULL,0,&r)==FX_OK);FxLogRecord lr;memcpy(&lr,r.data,sizeof(lr));assert(lr.sequence==1&&lr.bytes==4&&!memcmp(lr.text,"test",4));
 assert(req(d,a,&ca,"core.logs",FX_LOG_CONFIGURE,32,NULL,0,&r)==FX_OK);
 assert(fx_extensions_stop(a)==FX_OK);assert(fx_extensions_stop(b)==FX_OK);
 printf("PASS provider competing publication, budget rollback/reuse, timer overflow and allocation retry, five clock modes, log allocation/resize retry; allocations=%u frees=%u retained=reboot lifetime\n",h.allocs,h.frees);
 return 0;
}
