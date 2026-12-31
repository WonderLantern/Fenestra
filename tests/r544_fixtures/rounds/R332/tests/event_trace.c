#include "event_trace.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdio.h>
#include <pthread.h>
#include <string.h>
static FxEventTrace s;
static FxObservationIO io;
static uint64_t now;
static uint8_t out[1024],req[44];
static pthread_barrier_t enter,exit_bar;
static _Atomic int hold_clock;
static uint64_t clock_fn(void*p){(void)p;if(atomic_load(&hold_clock)){pthread_barrier_wait(&enter);pthread_barrier_wait(&exit_bar);}return now;}
static uint32_t p32(const uint8_t*b){return (uint32_t)b[0]|(uint32_t)b[1]<<8|(uint32_t)b[2]<<16|(uint32_t)b[3]<<24;}
static uint64_t p64(const uint8_t*b){return p32(b)|(uint64_t)p32(b+4)<<32;}
static void w32(uint8_t*b,uint32_t u){for(unsigned i=0;i<4;i++)b[i]=u>>(i*8);}
static void w64(uint8_t*b,uint64_t u){w32(b,u);w32(b+4,u>>32);}
static void arm(unsigned flags,unsigned maximum,unsigned seed){
 fx_event_trace_init(&s);now=1000;io=(FxObservationIO){.clock=clock_fn,.frequency=1000000,.boot=3,.activation=5,.connection=7};
 memset(req,0,44);w32(req,1);w32(req+4,seed+1);w32(req+20,1000);w32(req+24,maximum);w32(req+28,flags);w64(req+36,0xffffffffu);
 unsigned n=sizeof out;assert(fx_event_trace_request(&s,&io,0xffffffffu,req,44,out,&n)==FX_PTP_OK&&n==192&&s.phase==FX_OBS_ARMED);
}
static uint8_t *add(unsigned type,unsigned kind,unsigned event,unsigned flags,uint64_t thread,uint64_t sp){
 FxEventInput x={.template_id=type,.kind=kind,.event=event,.flags=flags,.thread=thread,.entry_sp=sp,.begin=now,.end=now+1};
 assert(fx_event_trace_begin(&s,type));unsigned prev=s.records;
 fx_event_trace_append(&s,&io,&x,1);assert(s.records==prev+1);return s.data+(size_t)prev*FX_ET_RECORD;
}
static void *step(void*p){(void)p;fx_event_trace_step(&s,&io,1);return NULL;}
static void stop(void){
 fx_event_trace_cancel(&s,FX_OBS_HOST_STOP);fx_event_trace_step(&s,&io,1);assert(s.phase==FX_OBS_COMPLETE&&fx_event_trace_quiesced(&s));
}
int main(void){
 for(unsigned k=0;k<900;k++){
  arm(0,1024,k);
  uint64_t a=101+k,b=1001+k,sp=0x10000+16*k;
  // nested original calls, independent threads, exact SP matching and known tail return
  uint8_t*r=add(1,FX_ET_ENTRY,0,0,a,sp);uint64_t parent=p64(r+64);assert(parent&&!p64(r+72));
  r=add(2,FX_ET_ENTRY,0,0,b,sp);uint64_t other=p64(r+64);assert(other&&other!=parent&&!p64(r+72));
  r=add(3,FX_ET_ENTRY,0,0,a,sp-64);uint64_t child=p64(r+64);assert(p64(r+72)==parent);
  r=add(3,FX_ET_EXIT,0,0,a,sp-64);assert(p64(r+64)==child&&p64(r+72)==parent);
  r=add(1,FX_ET_TAIL,0,0,a,sp);assert(p64(r+64)==parent);
  r=add(12,FX_ET_ENTRY,0,0,a,sp);uint64_t batch=p64(r+64);assert(p64(r+72)==parent);
  r=add(12,FX_ET_EXIT,0,0,a,sp);assert(p64(r+64)==batch&&s.scopes==1);
  r=add(2,FX_ET_EXIT,0,0,b,sp);assert(p64(r+64)==other&&s.scopes==0);
  // Orphan replacement on same-stack re-entry, and unknown context cannot invent scopes.
  r=add(1,FX_ET_ENTRY,0,0,a,sp);parent=p64(r+64);
  r=add(1,FX_ET_ENTRY,0,0,a,sp);assert(p64(r+64)!=parent&&(p32(r+136)&FX_ET_ORPHAN)&&s.orphans==1);
  r=add(1,FX_ET_STAGE,0,FX_ET_CONTEXT_UNKNOWN,0,sp);assert(!p64(r+64)&&(p32(r+136)&FX_ET_SCOPE_UNKNOWN));
  // True concurrent authorized step holds trace lock in its native clock callback.
  pthread_t t;pthread_barrier_init(&enter,NULL,2);pthread_barrier_init(&exit_bar,NULL,2);
  atomic_store(&hold_clock,1);assert(!pthread_create(&t,NULL,step,NULL));pthread_barrier_wait(&enter);
  FxEventInput dropped={.template_id=1,.kind=FX_ET_STAGE,.thread=a,.entry_sp=sp};
  assert(fx_event_trace_begin(&s,1));unsigned n=s.records;fx_event_trace_append(&s,&io,&dropped,1);assert(s.records==n&&atomic_load(&s.dropped)==1);
  atomic_store(&hold_clock,0);pthread_barrier_wait(&exit_bar);assert(!pthread_join(t,NULL));pthread_barrier_destroy(&exit_bar);pthread_barrier_destroy(&enter);
  r=add(1,FX_ET_EXIT,0,0,a,sp);assert(!p64(r+64)&&(p32(r+136)&(FX_ET_GAP|FX_ET_SCOPE_UNKNOWN))==(FX_ET_GAP|FX_ET_SCOPE_UNKNOWN)&&s.scopes==0&&s.orphans==2);
  stop();
  // Wait-for-record-start: only template15 permitted before legitimate start, no unknown-source synthetic activation.
  arm(FX_ET_WAIT_REC_START,10,k);
  assert(!fx_event_trace_begin(&s,1));
  r=add(15,FX_ET_STAGE,10,FX_ET_REC_START|FX_ET_CONTEXT_UNKNOWN,0,sp);
  assert(!(p32(r+136)&FX_ET_REC_START)&&!atomic_load(&s.rec_started));
  r=add(15,FX_ET_ENTRY,0,0,a,sp);assert(p64(r+64));
  r=add(15,FX_ET_STAGE,10,FX_ET_REC_START,a,sp);
  assert((p32(r+136)&FX_ET_REC_START)&&atomic_load(&s.rec_started));
  r=add(1,FX_ET_ENTRY,0,0,a,sp-64);assert(p64(r+72));
  stop();
 }
 printf("PASS 900 independent event-scope/tail/thread/gap/orphan traces and true-thread lock contention; 900 record-start gate sequences\n");
}
