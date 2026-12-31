#include "fenestra_audio.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxAudioDevice d;
static FxProviderClient a,b;
static FxStream ring;
static FxAudioOpen p;
static FxAudioInfo caps;
static unsigned query_calls,lookup_calls,open_calls,start_calls,stop_calls,close_calls,control_calls,status_calls;
static FxResult qret,lret,oret,sret,tret,cret,stret;
static FxResult query(void*c,FxAudioInfo*i){(void)c;query_calls++;*i=caps;return qret;}
static FxResult lookup(void*c,uint64_t token,FxStreamInfo*i){(void)c;assert(token==p.stream);lookup_calls++;*i=(FxStreamInfo){.owner=a.owner,.generation=a.generation,.address=(uintptr_t)&ring,.payload=4*p.format.period_frames*p.format.channels};return lret;}
static FxResult open_(void*c,const FxAudioOpen*x,FxStream*r){(void)c;assert(!memcmp(x,&p,sizeof p)&&r==&ring);open_calls++;return oret;}
static FxResult start_(void*c){(void)c;start_calls++;return sret;}
static FxResult stop_(void*c){(void)c;stop_calls++;return tret;}
static FxResult close_(void*c){(void)c;close_calls++;return cret;}
static FxResult status(void*c,FxAudioStatus*s){(void)c;status_calls++;s->frames=400;s->overruns=3;s->underruns=7;s->timestamp=12345;s->state=999;s->format.rate=0;return stret;}
static FxResult control(void*c,const FxAudioControl*x){(void)c;assert(x->key==17&&x->index==4&&x->value==-123);control_calls++;return FX_OK;}
static FxServiceReply out;
static FxResult call(FxProviderClient*c,unsigned op,const void*arg,unsigned n){memset(&out,0,sizeof out);return fx_audio_provider(&d,c,op,arg,n,&out);}
int main(void){
 for(unsigned i=0;i<1000;i++){
  a=(FxProviderClient){1,sizeof a,7,i+1};b=(FxProviderClient){1,sizeof b,8,i+1};
  caps=(FxAudioInfo){.formats=(1<<FX_AUDIO_S16)|(1<<FX_AUDIO_S24)|(1<<FX_AUDIO_S32)|(1<<FX_AUDIO_F32),.directions=FX_AUDIO_CAPTURE|FX_AUDIO_PLAYBACK,.channels_max=8,.rate_min=8000,.rate_max=96000,.period_min=16,.period_max=1024};
  p=(FxAudioOpen){.stream=190+i,.direction=i%2?FX_AUDIO_CAPTURE:FX_AUDIO_PLAYBACK,.format={.rate=8000+(i*17%88001),.channels=1+i%8,.format=FX_AUDIO_S16+i%4,.period_frames=16+i%1009}};
  d=(FxAudioDevice){.driver={.query=query,.open=open_,.start=start_,.stop=stop_,.close=close_,.status=status,.control=control},.stream_lookup=lookup};
  query_calls=lookup_calls=open_calls=start_calls=stop_calls=close_calls=control_calls=status_calls=0;qret=FX_IO;lret=FX_OK;
  assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_IO&&!d.owner&&open_calls==0);
  qret=FX_OK;lret=FX_EMPTY;assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_EMPTY&&!d.owner&&open_calls==0);
  lret=FX_OK;oret=FX_BUSY;assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_BUSY&&d.state==FX_AUDIO_OPENING&&d.owner==a.owner);
  unsigned q0=query_calls,l0=lookup_calls;qret=FX_IO;lret=FX_IO;
  FxAudioOpen changed=p;changed.stream+=100000;
  assert(call(&a,FX_AUDIO_OPEN,&changed,sizeof changed)==FX_BUSY&&d.state==FX_AUDIO_OPENING&&d.owner==a.owner);
  assert(open_calls==1&&query_calls==q0&&lookup_calls==l0);
  FxProviderClient reincarnated=a;reincarnated.generation++;
  assert(call(&reincarnated,FX_AUDIO_OPEN,&p,sizeof p)==FX_BUSY&&open_calls==1);
  for(unsigned j=0;j<3;j++){assert(call(&b,FX_AUDIO_OPEN,&p,sizeof p)==FX_BUSY);assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_BUSY&&d.owner==a.owner);}
  if(i%2){
    oret=FX_IO;
    assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_IO&&d.state==FX_AUDIO_FAILED&&d.owner==a.owner&&d.stream==&ring);
    cret=FX_OK;assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_OK&&d.state==FX_AUDIO_IDLE&&!d.owner);
    qret=lret=FX_OK;oret=FX_OK;
    assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_OK&&d.state==FX_AUDIO_OPENED&&query_calls==q0+1&&lookup_calls==l0+1);
   } else {oret=FX_OK;assert(call(&a,FX_AUDIO_OPEN,&p,sizeof p)==FX_OK&&d.state==FX_AUDIO_OPENED&&query_calls==q0&&lookup_calls==l0);}
  sret=FX_BUSY;assert(call(&a,FX_AUDIO_START,NULL,0)==FX_BUSY&&d.state==FX_AUDIO_STARTING);
  assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_STATE&&d.owner==a.owner&&d.state==FX_AUDIO_STARTING);
  sret=FX_OK;assert(call(&a,FX_AUDIO_START,NULL,0)==FX_OK&&d.state==FX_AUDIO_RUNNING);
  assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_STATE&&d.owner==a.owner&&d.state==FX_AUDIO_RUNNING);
  stret=FX_IO;assert(call(&a,FX_AUDIO_STATUS,NULL,0)==FX_IO&&d.state==FX_AUDIO_RUNNING&&d.owner);
  stret=FX_OK;assert(call(&a,FX_AUDIO_STATUS,NULL,0)==FX_OK);FxAudioStatus st;memcpy(&st,out.data,sizeof st);assert(st.state==FX_AUDIO_RUNNING&&st.frames==400&&st.timestamp==12345&&st.overruns==3&&st.underruns==7&&!memcmp(&st.format,&p.format,sizeof st.format));
  FxAudioControl ctl={17,4,-123};assert(call(&a,FX_AUDIO_CONTROL,&ctl,sizeof ctl)==FX_OK&&control_calls==1);
  tret=FX_IO;assert(call(&a,FX_AUDIO_STOP,NULL,0)==FX_IO&&d.state==FX_AUDIO_STOPPING&&d.owner);
  assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_STATE&&d.owner==a.owner&&d.state==FX_AUDIO_STOPPING);
  tret=FX_BUSY;assert(call(&a,FX_AUDIO_STOP,NULL,0)==FX_BUSY&&d.state==FX_AUDIO_STOPPING);
  assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_STATE&&d.owner==a.owner&&d.state==FX_AUDIO_STOPPING);
  tret=FX_OK;assert(call(&a,FX_AUDIO_STOP,NULL,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);
  sret=FX_OK;assert(call(&a,FX_AUDIO_START,NULL,0)==FX_OK&&d.state==FX_AUDIO_RUNNING);
  assert(call(&a,FX_AUDIO_STOP,NULL,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);
  cret=FX_IO;assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_IO&&d.state==FX_AUDIO_CLOSING&&d.owner);
  cret=FX_BUSY;assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_BUSY&&d.state==FX_AUDIO_CLOSING);
  cret=FX_OK;assert(call(&a,FX_AUDIO_CLOSE,NULL,0)==FX_OK&&d.state==FX_AUDIO_IDLE&&!d.owner&&!d.stream&&!d.lock);
  assert(open_calls==5+i%2&&start_calls==3&&stop_calls==4&&close_calls==3+i%2&&status_calls==2);
 }
 puts("PASS 1000 documented blocked CLOSE during STARTING/RUNNING/STOPPING and restart-after-STOP cases; exact driver calls and retained ownership");return 0;
}
