#include "fenestra_extensions.h"
#include "fenestra_native_context.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxExtensionDomain *domain;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return domain;}
static void*al(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void fr(void*c,void*p){(void)c;free(p);}
static unsigned fixture,mode,calls;
static uint64_t count,hz;
static FxResult read_clock(void*c,const FxNamedBinding*b,const uint64_t args[8],uint64_t*out){
 (void)c;assert(!strcmp(b->name,"core.context"));calls++;
 if(args[0]==FX_CONTEXT_COUNTER){if(mode==1)return FX_IO;*out=count;}
 else{assert(args[0]==FX_CONTEXT_FREQUENCY);if(mode==2)return FX_IO;*out=hz;}
 return FX_OK;
}
static FxNamedBinding binds[]={
 {.name="core.context",.address=(uintptr_t)&fixture,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},
 {.name="core.time",.address=(uintptr_t)&fixture,.bytes=1,.kind=FX_BIND_DEVICE,.abi=FX_CALL_DEVICE,.version=1,.flags=FX_BIND_PROVIDER}
};
static FxPlatform p={.abi=1,.count=2,.bindings=binds,.io={.resource=fx_extensions_resource,.call=read_clock}};
static FxPlatformOwner owner;
static uint64_t binding;
static FxServiceReply reply;
static FxResult req(unsigned op,uint64_t b,uint64_t sub,uint64_t token,const void*data,unsigned n){
 FxServiceRequest q={.operation=FX_S_PLATFORM,.bytes=n,.arg={op,b,sub,token}};if(n)memcpy(q.data,data,n);memset(&reply,0,sizeof reply);return fx_platform_dispatch(&owner,&q,&reply);
}
static FxResult wire(unsigned sub,uint64_t token,const void*data,unsigned n){return req(FX_BIND_CALL,binding,sub,token,data,n);}
static FxTimerInfo info(void){FxTimerInfo t;assert(reply.bytes==sizeof t);memcpy(&t,reply.data,sizeof t);return t;}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 domain=fx_extensions_create((FxIndexMemory){0,al,fr},2*1024*1024);assert(domain);p.io.context=domain;
 assert(fx_platform_init(&owner,&p,1,1,FX_SDK_CAPS)==FX_OK);
 char name[64]="core.time";assert(req(FX_BIND_OPEN,1,0,0,name,64)==FX_OK);binding=reply.value[0];assert(binding);
 for(unsigned i=0;i<1000;i++){
  owner.module_time_ms=1234+i;mode=i%5;calls=0;count=((uint64_t)seed<<35)+1000*i;hz=mode==3?0:mode==4?((uint64_t)1<<32):24000000;
  assert(wire(FX_TIME_QUERY,0,0,0)==FX_OK&&reply.value[1]==1000);
  if(mode==0){assert(calls==2&&reply.value[0]==(uint64_t)((__uint128_t)count*1000/hz)&&reply.value[2]==count&&reply.value[3]==hz);}
  else {assert(reply.value[0]==owner.module_time_ms&&calls==(mode==1?1:2));if(mode==4)assert(reply.value[2]==count&&reply.value[3]==hz);}
  assert(wire(FX_TIME_CREATE,0,0,0)==FX_OK);uint64_t id=reply.value[0];assert(id);
  uint64_t tick=100+seed+i;uint64_t period=i%3?1+i%17:0;
  FxTimerRequest arm={id,tick,period};assert(wire(FX_TIME_ARM,0,&arm,sizeof arm)==FX_OK&&atomic_load(&owner.tick_subscriptions)==1&&info().armed);
  fx_extensions_pulse(&owner,tick-1);assert(wire(FX_TIME_POLL,id,0,0)==FX_OK&&!info().expirations);
  fx_extensions_pulse(&owner,tick+period*4);assert(wire(FX_TIME_POLL,id,0,0)==FX_OK);
  FxTimerInfo z=info();assert(z.expirations==(period?5:1)&&z.armed==!!period&&atomic_load(&owner.tick_subscriptions)==!!period);
  assert(wire(FX_TIME_CANCEL,id,0,0)==FX_OK&&!info().armed&&!atomic_load(&owner.tick_subscriptions));
  assert(wire(FX_TIME_RELEASE,id,0,0)==FX_OK);assert(wire(FX_TIME_POLL,id,0,0)==FX_STALE);
 }
 assert(req(FX_BIND_CLOSE,binding,0,0,0,0)==FX_OK);
 printf("seed=%u 1000 clock-source/fallback and timer lifecycle cases PASS\n",seed);
}
