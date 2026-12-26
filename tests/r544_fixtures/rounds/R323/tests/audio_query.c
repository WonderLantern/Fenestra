#include "fenestra_audio.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxAudioDevice d;
static FxAudioOpen req;
static FxProviderClient a={1,sizeof a,23,18},b={1,sizeof b,25,18};
static FxServiceReply out;
static FxStream ring;
static unsigned queried, opened, closed, started, stopped;
static FxResult qret,oret,sret;
static FxResult query(void*c,FxAudioInfo*i){(void)c;queried++;*i=(FxAudioInfo){.abi=500,.bytes=1,.operations=0xffffffff,.directions=FX_AUDIO_MONITOR|FX_AUDIO_SYNTHETIC,.formats=1<<FX_AUDIO_S24,.channels_max=2,.rate_min=48000,.rate_max=48000,.period_min=32,.period_max=32,.flags=19,.name="independent"};return qret;}
static FxResult lookup(void*c,uint64_t token,FxStreamInfo*i){(void)c;assert(token==req.stream);*i=(FxStreamInfo){.owner=a.owner,.generation=a.generation,.address=(uintptr_t)&ring,.payload=192};return FX_OK;}
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*s){(void)c;assert(!memcmp(p,&req,sizeof req)&&s==&ring);opened++;return oret;}
static FxResult start_(void*c){(void)c;started++;return sret;}
static FxResult stop_(void*c){(void)c;stopped++;return FX_OK;}
static FxResult close_(void*c){(void)c;closed++;return FX_OK;}
static FxResult status(void*c,FxAudioStatus*s){(void)c;s->frames=22;return FX_OK;}
static FxResult control(void*c,const FxAudioControl*p){(void)c;(void)p;return FX_OK;}
static FxResult call(FxProviderClient*u,unsigned op,const void*arg,unsigned n){memset(&out,0,sizeof out);return fx_audio_provider(&d,u,op,arg,n,&out);}
int main(void){
 unsigned count=0;
 for(unsigned mask=0;mask<32;mask++)for(unsigned trial=0;trial<30;trial++){
  unsigned has_open=mask&1, has_start=(mask&2)&&has_open, has_stop=(mask&4)&&has_open;
  if(has_start&&!has_stop)continue; // legal provider only
  d=(FxAudioDevice){.driver={.query=query,.open=has_open?open_:NULL,.close=has_open?close_:NULL,.start=has_start?start_:NULL,.stop=has_stop?stop_:NULL,.status=mask&8?status:NULL,.control=mask&16?control:NULL},.stream_lookup=lookup};
  queried=opened=closed=started=stopped=0;qret=FX_IO;oret=FX_OK;sret=FX_OK;
  assert(call(&a,FX_AUDIO_QUERY,NULL,0)==FX_IO&&!d.owner&&!d.lock&&!out.bytes);
  qret=FX_OK;assert(call(&a,FX_AUDIO_QUERY,NULL,0)==FX_OK&&out.bytes==sizeof(FxAudioInfo));
  FxAudioInfo info;memcpy(&info,out.data,sizeof info);
  unsigned want=1u|(has_open?((1u<<FX_AUDIO_OPEN)|(1u<<FX_AUDIO_CLOSE)):0)|(has_start?1u<<FX_AUDIO_START:0)|(has_stop?1u<<FX_AUDIO_STOP:0)|(mask&8?1u<<FX_AUDIO_STATUS:0)|(mask&16?1u<<FX_AUDIO_CONTROL:0);
  assert(info.abi==FX_AUDIO_ABI&&info.bytes==sizeof info&&info.operations==want&&info.flags==19&&!strcmp(info.name,"independent"));
  req=(FxAudioOpen){.stream=6+trial,.direction=trial&1?FX_AUDIO_MONITOR:FX_AUDIO_SYNTHETIC,.format={48000,2,FX_AUDIO_S24,32}};
  if(has_open){
    oret=FX_IO;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_IO&&d.state==FX_AUDIO_FAILED&&d.owner==a.owner);
    assert(call(&b,FX_AUDIO_QUERY,NULL,0)==FX_OK&&d.owner==a.owner);qret=FX_IO;
    assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_OK&&!d.owner&&!d.stream);
    qret=FX_OK;oret=FX_OK;assert(call(&a,FX_AUDIO_OPEN,&req,sizeof req)==FX_OK);
    if(has_start){sret=FX_IO;assert(call(&a,FX_AUDIO_START,NULL,0)==FX_IO&&d.state==FX_AUDIO_FAILED&&d.owner==a.owner);}
    else if(has_stop){assert(call(&a,FX_AUDIO_STOP,NULL,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);}
    assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_OK&&d.state==FX_AUDIO_IDLE&&!d.owner&&!d.stream&&closed==2);
  }
  count++;
 }
 printf("PASS %u legal partial Audio capability profiles, query normalization/IO and open/start failed owner recovery\n",count);
}
