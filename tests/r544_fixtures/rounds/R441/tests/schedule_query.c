#include "fenestra_worker_wait.h"
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
static unsigned mode,creates,sets,clears,waits;
static int32_t create(const uint32_t*c){assert(c[0]==2&&!c[1]);creates++;return mode==1?-31:17;}
static int32_t set(int32_t id,uint32_t bits){assert(id==17&&bits==1);sets++;return mode==4?-93:0;}
static int32_t clear(int32_t id,uint32_t bits){assert(id==17&&bits==~1u);clears++;return mode==2?-72:0;}
static int32_t wait(int32_t id,uint32_t bits,uint32_t flags,uint32_t*out,int32_t ticks){assert(id==17&&bits==1&&flags==0x21&&ticks==7);waits++;*out=0;return mode==3?-81:-50;}
static int32_t irq(void){return 0;}
#define B(n,f) {.name=n,.address=(uintptr_t)f,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}
static FxNamedBinding bindings[]={B("rtos.event.create",create),B("rtos.event.set",set),B("rtos.event.set-irq",set),B("rtos.event.clear-keep",clear),B("rtos.event.wait",wait),B("rtos.context.is-irq",irq)};
static FxPlatform p={.abi=FX_PLATFORM_ABI,.count=6,.bindings=bindings};
static FxScheduleInfo query(FxPlatformOwner*o,uint64_t*cookie,uint64_t ticket,uint32_t err,int32_t code){
 FxServiceRequest q={.arg={0,0,FX_SCHEDULE_QUERY,0}};FxServiceReply a;memset(&a,0,sizeof a);
 assert(fx_schedule_resource(FX_RESOURCE_CALL,o,cookie,&q,&a)==FX_OK&&a.bytes==sizeof(FxScheduleInfo)&&a.value[0]==ticket&&a.value[1]==err&&(int64_t)a.value[3]==code);
 FxScheduleInfo info;memcpy(&info,a.data,sizeof info);assert(info.abi==1&&info.bytes==sizeof(info)&&info.operations==6&&info.features==7&&info.max_timeout_ticks==INT32_MAX);return info;
}
int main(void){
 unsigned cases=0;
 for(unsigned t=0;t<128;t++)for(mode=0;mode<5;mode++){
  FxWorkerWait s={0};FxPlatformOwner *o=calloc(1,sizeof(*o));assert(o);
  unsigned period=1+t%100;creates=sets=clears=waits=0;
  assert(fx_worker_wait_init(&s,&p,period)==FX_OK&&fx_worker_wait_bind(o,&s)==FX_OK);
  uint64_t cookie=0;assert(fx_schedule_resource(FX_RESOURCE_ATTACH,o,&cookie,NULL,NULL)==FX_OK);
  FxScheduleInfo info=query(o,&cookie,1,FX_OK,0);assert(!info.native_ready&&info.period_ms==period);
  fx_worker_wait_signal(&s);assert(!sets);info=query(o,&cookie,2,FX_OK,0);assert(!info.native_ready);
  uint32_t expired=0;FxResult r=fx_worker_wait_step(&s,2,7,&expired);
  if(mode==1){assert(r==FX_IO&&!expired);info=query(o,&cookie,2,FX_IO,-31);assert(!info.native_ready);}
  else if(mode==2){assert(r==FX_IO&&!expired);info=query(o,&cookie,2,FX_IO,-72);assert(info.native_ready);}
  else if(mode==3){assert(r==FX_IO&&!expired);info=query(o,&cookie,2,FX_IO,-81);assert(info.native_ready);}
  else{assert(r==FX_OK&&expired);info=query(o,&cookie,2,FX_OK,0);assert(info.native_ready);fx_worker_wait_signal(&s);
    info=query(o,&cookie,3,mode==4?FX_IO:FX_OK,mode==4?-93:0);assert(info.native_ready&&sets==1);}
  assert(creates==1&&fx_schedule_resource(FX_RESOURCE_DETACH,o,&cookie,NULL,NULL)==FX_OK&&!cookie);
  free(o);cases++;
 }
 printf("PASS %u schedule QUERY lifecycle cases, cold signal/ready/ticket/period and exact signed modeled native errors\n",cases);
}
