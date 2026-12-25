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
 for(unsigned k=0;k<180;k++){
  arm(0,1024,k); uint64_t tokens[128],sp=0x10000+16*k;
  for(unsigned i=0;i<128;i++){
   uint8_t *r=add(1,FX_ET_ENTRY,0,0,i+1,sp);
   tokens[i]=p64(r+64);assert(tokens[i]&&!p64(r+72));if(i)assert(tokens[i]>tokens[i-1]);
  }
  assert(s.scopes==128);
  uint8_t *r=add(1,FX_ET_ENTRY,0,0,129,sp);assert(!p64(r+64)&&(p32(r+136)&FX_ET_SCOPE_UNKNOWN)&&s.scopes==128);
  unsigned release=k%128;
  r=add(1,FX_ET_EXIT,0,0,release+1,sp);assert(p64(r+64)==tokens[release]&&s.scopes==127);
  r=add(1,FX_ET_ENTRY,0,0,129,sp);assert(p64(r+64)&&s.scopes==128);
  r=add(1,FX_ET_EXIT,0,0,129,sp);assert(p64(r+64)&&s.scopes==127);
  for(unsigned i=0;i<128;i++)if(i!=release){r=add(1,FX_ET_EXIT,0,0,i+1,sp);assert(p64(r+64)==tokens[i]);}
  assert(!s.scopes);stop();
  for(unsigned mode=0;mode<5;mode++){
   arm(mode==4?FX_OBS_ALLOW_DISCONNECT:0,1024,k);
   // callback admitted/pinned just before an asynchronous stop; finalization must defer
   assert(fx_event_trace_begin(&s,1));
   if(mode==0){io.activation++;}
   if(mode==1){io.frequency++;}
   if(mode==2){io.connection++;}
   if(mode==3){now=s.deadline;}
   if(mode==4){io.connection++;fx_event_trace_step(&s,&io,1);assert(s.phase==FX_OBS_ARMED&&atomic_load(&s.accepting));fx_event_trace_cancel(&s,FX_OBS_HOST_STOP);}
   fx_event_trace_step(&s,&io,1);
   assert(s.phase==FX_OBS_STOPPING&&!fx_event_trace_quiesced(&s));
   FxEventInput x={.template_id=1,.kind=FX_ET_ENTRY,.thread=1,.entry_sp=sp};
   fx_event_trace_append(&s,&io,&x,1);assert(!s.records&&fx_event_trace_quiesced(&s));
   fx_event_trace_step(&s,&io,1);
   assert((s.phase==(unsigned[]){FX_OBS_CANCELLED,FX_OBS_FAULT,FX_OBS_CANCELLED,FX_OBS_EXPIRED,FX_OBS_COMPLETE}[mode]));
   assert((s.reason==(unsigned[]){FX_OBS_LOCAL_REVOKE,FX_OBS_SOURCE_ERROR,FX_OBS_DISCONNECTED,FX_OBS_LIMIT_TIME,FX_OBS_HOST_STOP}[mode]));
  }
 }
 printf("PASS 180 complete scope-table capacity/reclamation and 900 pinned callback asynchronous stop/identity/frequency/disconnect/time controls\n");
}
