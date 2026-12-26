#include "fenestra_audio.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
static FxAudioDevice d;
static FxProviderClient a,b;
static FxStream ring;
static FxAudioOpen req;
static FxAudioControl ctl={1,0,17};
static pthread_barrier_t entered,released;
static unsigned fault_op,blocked_op,active_op,callback_count;
static FxResult io_ret;
static FxResult gate(unsigned op){
  callback_count++;
  if(blocked_op==op){pthread_barrier_wait(&entered);pthread_barrier_wait(&released);}
  return fault_op==op?io_ret:FX_OK;
}
static FxResult query(void*c,FxAudioInfo*i){(void)c;*i=(FxAudioInfo){.directions=FX_AUDIO_CAPTURE,.formats=1<<FX_AUDIO_S16,.channels_max=2,.rate_min=48000,.rate_max=48000,.period_min=64,.period_max=64};return gate(FX_AUDIO_QUERY);}
static FxResult lookup(void*c,uint64_t token,FxStreamInfo*i){(void)c;assert(token==req.stream);*i=(FxStreamInfo){.owner=a.owner,.generation=a.generation,.address=(uintptr_t)&ring,.payload=256};return FX_OK;}
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*s){(void)c;assert(s==&ring&&!memcmp(p,&req,sizeof req));return gate(FX_AUDIO_OPEN);}
static FxResult start_(void*c){(void)c;return gate(FX_AUDIO_START);}
static FxResult stop_(void*c){(void)c;return gate(FX_AUDIO_STOP);}
static FxResult close_(void*c){(void)c;return gate(FX_AUDIO_CLOSE);}
static FxResult status_(void*c,FxAudioStatus*s){(void)c;s->frames=100;return gate(FX_AUDIO_STATUS);}
static FxResult control_(void*c,const FxAudioControl*p){(void)c;assert(!memcmp(p,&ctl,sizeof ctl));return gate(FX_AUDIO_CONTROL);}
static FxResult call(FxProviderClient *owner,unsigned op,FxServiceReply *out){
  memset(out,0,sizeof *out);
  return fx_audio_provider(&d,owner,op,op==FX_AUDIO_OPEN?(void*)&req:op==FX_AUDIO_CONTROL?(void*)&ctl:NULL,op==FX_AUDIO_OPEN?sizeof req:op==FX_AUDIO_CONTROL?sizeof ctl:0,out);
}
static FxResult result;static FxServiceReply reply;
static void *worker(void*x){(void)x;result=call(&a,active_op,&reply);return NULL;}
int main(void){
  const unsigned order[]={FX_AUDIO_QUERY,FX_AUDIO_OPEN,FX_AUDIO_START,FX_AUDIO_STATUS,FX_AUDIO_CONTROL,FX_AUDIO_STOP,FX_AUDIO_CLOSE};
  unsigned total=0;
  pthread_barrier_init(&entered,NULL,2);pthread_barrier_init(&released,NULL,2);
  for(unsigned i=0;i<128;i++) {
    a=(FxProviderClient){1,sizeof a,11,i+1};b=(FxProviderClient){1,sizeof b,12,i+1};
    req=(FxAudioOpen){.stream=i+1,.direction=FX_AUDIO_CAPTURE,.format={48000,2,FX_AUDIO_S16,64}};
    d=(FxAudioDevice){.driver={.query=query,.open=open_,.start=start_,.stop=stop_,.close=close_,.status=status_,.control=control_},.stream_lookup=lookup};
    for(unsigned k=0;k<7;k++){
      active_op=blocked_op=order[k];fault_op=99;pthread_t t;FxServiceReply b_reply;
      assert(pthread_create(&t,NULL,worker,NULL)==0);pthread_barrier_wait(&entered);
      // While one callback is in flight both owners make a legal read-only query.
      unsigned before=callback_count;
      assert(call(&a,FX_AUDIO_QUERY,&b_reply)==FX_BUSY&&!b_reply.bytes);
      assert(call(&b,FX_AUDIO_QUERY,&b_reply)==FX_BUSY&&!b_reply.bytes);
      assert(callback_count==before);
      pthread_barrier_wait(&released);assert(!pthread_join(t,NULL));assert(result==FX_OK&&!d.lock);
      blocked_op=99;
      assert(call(&b,FX_AUDIO_QUERY,&b_reply)==FX_OK&&b_reply.bytes==sizeof(FxAudioInfo));
      if(active_op==FX_AUDIO_CONTROL){
        fault_op=FX_AUDIO_CONTROL;io_ret=FX_IO;
        assert(call(&a,FX_AUDIO_CONTROL,&b_reply)==FX_IO&&d.state==FX_AUDIO_RUNNING&&d.owner==a.owner&&!d.lock);
        fault_op=99;assert(call(&a,FX_AUDIO_CONTROL,&b_reply)==FX_OK);
      }
      total++;
    }
    assert(!d.owner&&!d.stream&&d.state==FX_AUDIO_IDLE);
  }
  pthread_barrier_destroy(&entered);pthread_barrier_destroy(&released);
  printf("PASS %u real pthread callback overlaps; both owners' legal QUERY rejected during operation and recovered; control IO preserves running state\n",total);
}
