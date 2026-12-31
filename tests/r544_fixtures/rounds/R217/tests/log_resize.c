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
 {.name="core.logs",.address=(uintptr_t)&fixture,.bytes=1,.kind=FX_BIND_DEVICE,.abi=FX_CALL_DEVICE,.version=1,.flags=FX_BIND_PROVIDER}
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
 char name[64]="core.logs";assert(req(FX_BIND_OPEN,1,0,0,name,64)==FX_OK);binding=reply.value[0];assert(binding);
 FxLogInfo i;assert(wire(FX_LOG_QUERY,0,0,0)==FX_OK);memcpy(&i,reply.data,sizeof i);assert(i.oldest==1&&i.next==1&&i.capacity==FX_LOG_DEFAULT_CAPACITY);
 assert(wire(FX_LOG_CONFIGURE,16,0,0)==FX_OK&&reply.value[0]==16);
 for(unsigned j=1;j<=96;j++){FxLogWrite w={.level=j%4,.bytes=4};memcpy(w.text,&j,4);owner.module_time_ms=j*seed;assert(wire(FX_LOG_WRITE,0,&w,sizeof w)==FX_OK&&reply.value[0]==j);}
 assert(wire(FX_LOG_QUERY,0,0,0)==FX_OK);memcpy(&i,reply.data,sizeof i);assert(i.oldest==81&&i.next==97&&i.dropped==80);
 assert(wire(FX_LOG_READ,80,0,0)==FX_STALE);
 assert(wire(FX_LOG_CONFIGURE,16,0,0)==FX_OK&&reply.value[0]==16);
 assert(wire(FX_LOG_CONFIGURE,32,0,0)==FX_OK&&reply.value[0]==32);
 assert(wire(FX_LOG_QUERY,0,0,0)==FX_OK);memcpy(&i,reply.data,sizeof i);
 // R17 known bug: oldest jumps backward; records 65..80 have no valid contents.
 assert(i.oldest==65&&i.next==97&&i.dropped==80);
 for(unsigned seq=65;seq<=96;seq++){
  assert(wire(FX_LOG_READ,seq,0,0)==FX_OK);FxLogRecord r;memcpy(&r,reply.data,sizeof r);
  if(seq<81)assert(!r.sequence&&!r.bytes);
  else {unsigned value=0;memcpy(&value,r.text,4);assert(r.sequence==seq&&value==seq&&r.time_ms==seq*seed);}
 }
 for(unsigned seq=97;seq<=112;seq++){
  FxLogWrite w={.level=FX_LOG_INFO,.bytes=4};memcpy(w.text,&seq,4);assert(wire(FX_LOG_WRITE,0,&w,sizeof w)==FX_OK);
 }
 assert(wire(FX_LOG_QUERY,0,0,0)==FX_OK);memcpy(&i,reply.data,sizeof i);
 // Expected actual cumulative dropped remains80: 16 new writes filled free physical slots.
 // Framework increments by16 even though all 32 retained/new messages are now present.
 assert(i.dropped==96&&i.oldest==81&&i.next==113);
 for(unsigned seq=81;seq<=112;seq++){assert(wire(FX_LOG_READ,seq,0,0)==FX_OK);FxLogRecord r;memcpy(&r,reply.data,sizeof r);assert(r.sequence==seq);}
 assert(wire(FX_LOG_CONFIGURE,16,0,0)==FX_OK);assert(wire(FX_LOG_QUERY,0,0,0)==FX_OK);memcpy(&i,reply.data,sizeof i);
 assert(i.oldest==97&&i.next==113&&i.dropped==112);
 assert(req(FX_BIND_CLOSE,binding,0,0,0,0)==FX_OK);
 printf("seed=%u known R17 ghost records and additional loss-counter overcount reproduced; resize controls PASS\n",seed);
}
