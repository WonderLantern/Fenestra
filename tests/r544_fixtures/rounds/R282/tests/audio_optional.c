#include "fenestra_audio.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
#include <pthread.h>
#include <sched.h>
static FxAudioDevice d;
static FxProviderClient a,b;
static FxStream ring;
static FxAudioInfo caps;
static FxAudioOpen req;
static FxStreamInfo available;
static unsigned qcalls,ocalls,scalls,tcalls,ccalls;
static FxResult oret,sret,tret,cret;
static _Atomic unsigned hold, entered;
static FxResult query(void*c,FxAudioInfo*i){
 (void)c; qcalls++; *i=caps;
 if(hold){entered=1;while(hold)sched_yield();}
 return FX_OK;
}
static FxResult lookup(void*c,uint64_t t,FxStreamInfo*i){
 (void)c; assert(t==7);*i=available;return FX_OK;
}
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*r){(void)c;assert(!memcmp(p,&req,sizeof req)&&r==&ring);ocalls++;return oret;}
static FxResult start(void*c){(void)c;scalls++;return sret;}
static FxResult stop(void*c){(void)c;tcalls++;return tret;}
static FxResult close_(void*c){(void)c;ccalls++;return cret;}
static FxResult call(FxProviderClient*c,unsigned op, const void*p,unsigned n){
 FxServiceReply r={0};return fx_audio_provider(&d,c,op,p,n,&r);
}
static void *query_async(void*p){(void)p;assert(call(&a,FX_AUDIO_QUERY,0,0)==FX_OK);return 0;}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned i=0;i<100;i++){
  a=(FxProviderClient){1,sizeof a,seed,i+1};b=(FxProviderClient){1,sizeof b,seed+1,i+1};
  caps=(FxAudioInfo){.directions=FX_AUDIO_CAPTURE,.formats=1u<<FX_AUDIO_S16,.channels_max=2,.rate_min=8000,.rate_max=48000,.period_min=16,.period_max=1024};
  req=(FxAudioOpen){.stream=7,.direction=FX_AUDIO_CAPTURE,.format={.rate=48000,.channels=2,.format=FX_AUDIO_S16,.period_frames=16+(i*7)%1000}};
  available=(FxStreamInfo){.owner=a.owner,.generation=a.generation,.address=(uintptr_t)&ring,.payload=4*req.format.period_frames};
  d=(FxAudioDevice){.driver={.query=query},.stream_lookup=lookup};
  qcalls=ocalls=scalls=tcalls=ccalls=0;oret=sret=tret=cret=FX_OK;
  // A discovery result can legitimately provide query only.
  assert(call(&a,FX_AUDIO_QUERY,0,0)==FX_OK);
  d.driver.open=open_;d.driver.close=close_;
  // A stream may be temporarily missing after a device was discovered.
  d.stream_lookup=0;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_CAPABILITY&&!d.owner);
  d.stream_lookup=lookup;
  // No registered stream can fit requested legal format at the present capacity.
  available.payload--;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_BOUNDS&&!d.owner&&!ocalls);
  available.payload++;
  // Driver retains hardware state on error: framework must keep ownership until CLOSE.
  oret=FX_IO;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_IO&&d.state==FX_AUDIO_FAILED&&d.owner==a.owner);
  cret=FX_BUSY;assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_BUSY&&d.state==FX_AUDIO_CLOSING&&d.owner==a.owner);
  cret=FX_OK;assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_OK&&d.state==FX_AUDIO_IDLE&&!d.owner);
  // OPEN/CLOSE alone is a valid device capability set.
  oret=FX_OK;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_OK&&d.state==FX_AUDIO_OPENED);
  assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_OK&&d.state==FX_AUDIO_IDLE);
  d.driver.start=start;d.driver.stop=stop;
  assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_OK);
  sret=FX_IO;assert(call(&a,FX_AUDIO_START,0,0)==FX_IO&&d.state==FX_AUDIO_FAILED&&d.owner==a.owner);
  assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_OK&&!d.owner);
  sret=FX_OK;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_OK);
  // STOP may be allowed before START, and START after STOP.
  assert(call(&a,FX_AUDIO_STOP,0,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);
  assert(call(&a,FX_AUDIO_START,0,0)==FX_OK&&d.state==FX_AUDIO_RUNNING);
  assert(call(&a,FX_AUDIO_STOP,0,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);
  assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_OK&&!d.owner);
  assert(ocalls==4&&scalls==2&&tcalls==2&&ccalls==5);
  // Real overlapping queries on two caller threads; retry must not lose provider lock.
  pthread_t th;hold=1;entered=0;assert(!pthread_create(&th,0,query_async,0));
  while(!entered)sched_yield();
  assert(call(&b,FX_AUDIO_QUERY,0,0)==FX_BUSY);
  hold=0;pthread_join(th,0);
  assert(call(&b,FX_AUDIO_QUERY,0,0)==FX_OK&&!d.lock);
 }
 printf("seed=%u 100 capability, retained failure, stop/restart and simultaneous query controls PASS\n",seed);
}
