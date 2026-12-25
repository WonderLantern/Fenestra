#include "fenestra_native_ui_dispatch.h"
#include "fenestra_extensions.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>

static FxNativeUiDispatch domain;
static uintptr_t group=0x1234;
static unsigned signal_count,alloc_count,free_count,fail_after,group_online=1;
static unsigned calls;
static uint64_t expect[2][8];
static unsigned used[2],pos[2];
static _Thread_local unsigned current;
static pthread_barrier_t entered,resume;
static int block_call;
static FxPlatformOwner owners[2];
static void *al(uint32_t n,uint32_t flags){assert(!flags);if(fail_after&&!--fail_after)return 0;void*p=calloc(1,n);assert(p);alloc_count++;return p;}
static void fr(void*p){free_count++;free(p);}
static void *event_group(void){return group_online?&group:0;}
static void event_set(void*p,uint32_t mask){assert(p==&group&&mask==0x80);signal_count++;}
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile={.event_group=(uintptr_t)event_group,.event_set=(uintptr_t)event_set,.wake_mask=0x80};
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void){return &domain;}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return 0;}
static FxResult native(void*c,const FxNamedBinding*b,const uint64_t args[8],uint64_t*out){
 (void)c;assert(!strcmp(b->name,"fixture.calc"));
 if(block_call){pthread_barrier_wait(&entered);pthread_barrier_wait(&resume);}
 else {assert(pos[current]<used[current]&&args[0]==expect[current][pos[current]++]);}
 calls++;*out=args[0]^args[7];return FX_OK;
}
static unsigned dummy;
static FxNamedBinding bindings[]={
 {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)al},
 {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)fr},
 {.name="core.tasks",.kind=FX_BIND_DEVICE,.abi=FX_CALL_DEVICE,.version=1,.address=(uintptr_t)&dummy},
 {.name="fixture.calc",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)&dummy}
};
static FxPlatform profile={.abi=1,.count=4,.bindings=bindings,.io={.call=native,.resource=fx_native_tasks_resource}};
static FxResult call(unsigned o,unsigned op,uint64_t a,uint64_t b,uint64_t c,const void*p,uint32_t n,FxServiceReply*r){
 FxServiceRequest q={.operation=FX_S_PLATFORM,.bytes=n,.arg={op,a,b,c}};
 if(n)memcpy(q.data,p,n);
 memset(r,0,sizeof(*r));return fx_platform_dispatch(&owners[o],&q,r);
}
static FxResult open_(unsigned o,const char*name,uint64_t *token){
 char s[64]={0};strcpy(s,name);FxServiceReply r;FxResult x=call(o,FX_BIND_OPEN,1,0,0,s,64,&r);*token=r.value[0];return x;
}
static uint64_t handles[2],func[2];
static FxTaskCapacity cap(unsigned o){
 FxServiceReply r;FxTaskCapacity got;
 assert(call(o,FX_BIND_CALL,handles[o],FX_TASK_CAPACITY,0,0,0,&r)==FX_OK&&r.bytes==sizeof got);
 memcpy(&got,r.data,sizeof got);assert(got.abi==1&&got.used<=got.peak&&got.peak<=got.budget&&!got.reserved_bytes);return got;
}
static FxResult post(unsigned o,unsigned ctx,uint64_t v,uint64_t *ticket){
 FxTaskPost p={.binding=func[o],.call_bytes=64};
 strcpy(p.context,ctx?"background":"original.ui");
 uint64_t arg[8]={v,0,0,0,0,0,0,0xABCD};memcpy(p.call,arg,sizeof arg);
 FxServiceReply r;FxResult x=call(o,FX_BIND_CALL,handles[o],FX_TASK_POST,0,&p,sizeof p,&r);*ticket=r.value[0];return x;
}
static FxResult task(unsigned o,unsigned op,uint64_t t,FxServiceReply*r){return call(o,FX_BIND_CALL,handles[o],op,t,0,0,r);}
static void *pollthread(void*p){(void)p;assert(fx_tasks_poll(&domain.tasks,0x1111)==FX_OK);return 0;}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;FxServiceReply r;FxTaskDomain *d=&domain.tasks;
 assert(fx_tasks_capture(d,0x1111)==FX_OK);
 assert(fx_tasks_register_context(d,"background",0x2222)==FX_OK);
 char name[32];for(unsigned k=2;k<8;k++){snprintf(name,sizeof name,"ctx.%u",k);assert(fx_tasks_register_context(d,name,0x1000+k)==FX_OK);}
 assert(fx_tasks_register_context(d,"ctx.extra",0x3333)==FX_BUDGET);
 assert(fx_tasks_register_context(d,"background",0x2222)==FX_OK);
 for(unsigned o=0;o<2;o++){
  assert(fx_platform_init(&owners[o],&profile,o+1,seed,FX_SDK_CAPS)==FX_OK);
  assert(open_(o,"fixture.calc",&func[o])==FX_OK);
  // first/second independent allocation failure of a new owner group.
  fail_after=1;assert(open_(o,"core.tasks",&handles[o])==FX_BUDGET&&!handles[o]);
  unsigned f=free_count;fail_after=2;assert(open_(o,"core.tasks",&handles[o])==FX_BUDGET&&!handles[o]&&free_count==f+1);
  assert(open_(o,"core.tasks",&handles[o])==FX_OK);
 }
 assert(cap(0).sessions==2&&cap(0).active_sessions==2&&cap(0).owner_groups==2);
 for(unsigned k=0;k<8;k++){
  FxTaskInfo info;assert(task(0,FX_TASK_CONTEXTS,k,&r)==FX_OK&&r.bytes==sizeof info&&r.value[0]==8);
  memcpy(&info,r.data,sizeof info);assert(info.task==(k==0?0x1111:k==1?0x2222:0x1000+k)&&info.capacity==8);
 }
 uint64_t last[2]={0,0};
 for(unsigned z=0;z<1000;z++){
  uint64_t ticks[2][8],values[2][8];unsigned contexts[2][8],cancel[2][8];
  used[0]=used[1]=pos[0]=pos[1]=0;
  unsigned sc=signal_count;
  group_online=0;uint64_t no;assert(post(0,0,1,&no)==FX_STATE&&!no&&signal_count==sc&&!cap(0).queued);group_online=1;
  for(unsigned i=0;i<8;i++)for(unsigned o=0;o<2;o++){
   unsigned ctx=(i+o+z+seed)&1; uint64_t value=((uint64_t)seed<<32)|(z<<8)|(o<<4)|i;
   contexts[o][i]=ctx;values[o][i]=value;cancel[o][i]=(i+o+z)%5==0;
   assert(post(o,ctx,value,&ticks[o][i])==FX_OK&&ticks[o][i]>last[o]);last[o]=ticks[o][i];
  }
  assert(cap(0).queued==16&&signal_count==sc+16);
  assert(post(1,0,123,&no)==FX_BUSY&&!no&&signal_count==sc+16);
  for(unsigned i=0;i<8;i++)for(unsigned o=0;o<2;o++){
   unsigned cx=contexts[o][i];
   if(cancel[o][i]){assert(task(o,FX_TASK_CANCEL,ticks[o][i],&r)==FX_OK);continue;}
   expect[cx][used[cx]++]=values[o][i];
   assert(task(o,FX_TASK_STATUS,ticks[o][i],&r)==FX_OK);
   FxTaskStatus status;memcpy(&status,r.data,sizeof status);assert(status.state==FX_TASK_QUEUED&&status.ticket==ticks[o][i]);
   assert(task(o,FX_TASK_FETCH,ticks[o][i],&r)==FX_BUSY);
  }
  assert(cap(0).queued==used[0]+used[1]);
  for(unsigned ctx=0;ctx<2;ctx++){
   current=ctx;
   assert(fx_tasks_poll_context(d,ctx?"background":"original.ui",0x9999)==FX_EMPTY);
   for(unsigned j=0;j<used[ctx];j++){
    assert(fx_tasks_pending_context(d,ctx?"background":"original.ui"));
    assert((ctx?fx_tasks_poll_background(d,0x2222):fx_tasks_poll(d,0x1111))==FX_OK);
   }
   assert(!fx_tasks_pending_context(d,ctx?"background":"original.ui")&&pos[ctx]==used[ctx]);
  }
  for(unsigned i=0;i<8;i++)for(unsigned o=0;o<2;o++){
   if(cancel[o][i]){assert(task(o,FX_TASK_STATUS,ticks[o][i],&r)==FX_STALE);continue;}
   assert(task(o,FX_TASK_FETCH,ticks[o][i],&r)==FX_OK&&r.value[0]==ticks[o][i]&&r.value[1]==FX_OK&&r.value[2]==(values[o][i]^0xABCD));
   assert(task(o,FX_TASK_FETCH,ticks[o][i],&r)==FX_STALE);
  }
  assert(!cap(0).queued&&cap(0).completed==calls);
  // Normal close and reopen returns retained session, never repeats a ticket.
  if(z%20==0){unsigned o=z/20%2;uint32_t count=cap(o).sessions;
   assert(call(o,FX_BIND_CLOSE,handles[o],0,0,0,0,&r)==FX_OK);
   assert(open_(o,"core.tasks",&handles[o])==FX_OK&&cap(o).sessions==count);
  }
 }
 // A legal callback is in-flight while A shuts down; B remains independently runnable.
 uint64_t ticket,other;assert(post(0,0,42,&ticket)==FX_OK&&post(1,1,99,&other)==FX_OK);
 block_call=1;pthread_barrier_init(&entered,0,2);pthread_barrier_init(&resume,0,2);
 pthread_t worker;assert(!pthread_create(&worker,0,pollthread,0));pthread_barrier_wait(&entered);
 assert(task(0,FX_TASK_STATUS,ticket,&r)==FX_OK);FxTaskStatus st;memcpy(&st,r.data,sizeof st);assert(st.state==FX_TASK_RUNNING&&st.task==0x1111);
 assert(task(0,FX_TASK_CANCEL,ticket,&r)==FX_BUSY);
 assert(fx_platform_stop(&owners[0],0)==FX_BUSY&&owners[0].phase==FX_OWNER_STOPPING);
 assert(cap(1).running==1&&cap(1).queued==1);
 pthread_barrier_wait(&resume);assert(!pthread_join(worker,0));block_call=0;
 assert(fx_platform_stop(&owners[0],0)==FX_OK&&owners[0].phase==FX_OWNER_QUIESCED&&cap(1).active_sessions==1);
 current=1;expect[1][0]=99;pos[1]=0;used[1]=1;
 assert(fx_tasks_poll_background(d,0x2222)==FX_OK);
 assert(task(1,FX_TASK_FETCH,other,&r)==FX_OK&&r.value[2]==(99^0xABCD));
 assert(fx_platform_stop(&owners[1],0)==FX_OK);
 printf("seed=%u 1000 two-owner 16-ticket batches, 8 contexts, %u completed native calls, allocation rollback and in-flight STOP PASS\n",seed,calls);
}
