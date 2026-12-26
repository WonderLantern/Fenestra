#include "fenestra_audio.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static FxAudioDevice d;static FxProviderClient a,b;
static FxStream ring;
static unsigned qcalls,lcalls,ocalls,starts,stops,closes,statuses,controls;
static FxResult qerr,lerr,oerr,serr,terr,cerr,sterr,cterr;
static FxResult query(void*c,FxAudioInfo*i){(void)c;qcalls++;if(qerr)return qerr;*i=(FxAudioInfo){.directions=15,.formats=30,.channels_max=8,.rate_min=8000,.rate_max=192000,.period_min=16,.period_max=1024,.name="fixture"};return FX_OK;}
static FxResult lookup(void*c,uint64_t t,FxStreamInfo*i){(void)c;assert(t==7);lcalls++;if(lerr)return lerr;*i=(FxStreamInfo){.owner=a.owner,.generation=a.generation,.address=(uintptr_t)&ring,.payload=32768};return FX_OK;}
static FxAudioOpen requested;
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*r){(void)c;assert(!memcmp(p,&requested,sizeof *p)&&r==&ring&&d.owner==a.owner&&d.state==FX_AUDIO_OPENING);ocalls++;return oerr;}
static FxResult start(void*c){(void)c;assert(d.state==FX_AUDIO_STARTING);starts++;return serr;}
static FxResult stop(void*c){(void)c;assert(d.state==FX_AUDIO_STOPPING);stops++;return terr;}
static FxResult close_(void*c){(void)c;assert(d.state==FX_AUDIO_CLOSING);closes++;return cerr;}
static FxResult status(void*c,FxAudioStatus*s){(void)c;statuses++;if(sterr)return sterr;s->frames=333;s->state=1234;memset(&s->format,0,sizeof s->format);return FX_OK;}
static FxResult control(void*c,const FxAudioControl*v){(void)c;assert(v->key==5&&v->index==3&&v->value==-10);controls++;return cterr;}
static FxServiceReply r;
static FxResult call(FxProviderClient*c,uint32_t op,const void*p,unsigned n){memset(&r,0,sizeof r);FxResult result=fx_audio_provider(&d,c,op,p,n,&r);assert(!d.lock);return result;}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned t=0;t<100;t++){
  a=(FxProviderClient){1,sizeof a,seed,t+1};b=(FxProviderClient){1,sizeof b,seed+1,t+1};
  d=(FxAudioDevice){.driver={0,query,open_,start,stop,close_,status,control},.stream_lookup=lookup};
  qcalls=lcalls=ocalls=starts=stops=closes=statuses=controls=0;qerr=lerr=oerr=serr=terr=cerr=sterr=cterr=FX_OK;
  requested=(FxAudioOpen){.stream=7,.direction=1u<<(t%4),.format={.rate=8000+1000*t,.channels=1+t%8,.format=1+t%4,.period_frames=16+(t*31)%1000}};
  qerr=FX_IO;assert(call(&a,FX_AUDIO_QUERY,0,0)==FX_IO&&!r.bytes);assert(call(&a,FX_AUDIO_OPEN,&requested,sizeof requested)==FX_IO&&!d.owner&&!lcalls);
  qerr=FX_OK;assert(call(&a,FX_AUDIO_QUERY,0,0)==FX_OK&&r.bytes==sizeof(FxAudioInfo));FxAudioInfo info;memcpy(&info,r.data,sizeof info);assert(info.operations==127&&info.abi==1);
  lerr=FX_BUSY;assert(call(&a,FX_AUDIO_OPEN,&requested,sizeof requested)==FX_BUSY&&!d.owner&&!ocalls);
  lerr=FX_OK;oerr=FX_BUSY;assert(call(&a,FX_AUDIO_OPEN,&requested,sizeof requested)==FX_BUSY&&d.owner==a.owner&&d.state==FX_AUDIO_OPENING);
  unsigned q0=qcalls,l0=lcalls;qerr=lerr=FX_IO;
  assert(call(&b,FX_AUDIO_OPEN,&requested,sizeof requested)==FX_BUSY&&ocalls==1);
  oerr=FX_OK;assert(call(&a,FX_AUDIO_OPEN,&requested,sizeof requested)==FX_OK&&d.state==FX_AUDIO_OPENED&&qcalls==q0&&lcalls==l0);
  serr=FX_BUSY;assert(call(&a,FX_AUDIO_START,0,0)==FX_BUSY&&d.state==FX_AUDIO_STARTING);
  serr=FX_OK;assert(call(&a,FX_AUDIO_START,0,0)==FX_OK&&d.state==FX_AUDIO_RUNNING);
  sterr=FX_IO;assert(call(&a,FX_AUDIO_STATUS,0,0)==FX_IO&&!r.bytes&&d.state==FX_AUDIO_RUNNING);
  sterr=FX_OK;assert(call(&a,FX_AUDIO_STATUS,0,0)==FX_OK&&r.bytes==sizeof(FxAudioStatus));FxAudioStatus st;memcpy(&st,r.data,sizeof st);assert(st.state==FX_AUDIO_RUNNING&&st.frames==333&&!memcmp(&st.format,&requested.format,sizeof st.format));
  FxAudioControl ctl={5,3,-10};cterr=FX_BUSY;assert(call(&a,FX_AUDIO_CONTROL,&ctl,sizeof ctl)==FX_BUSY);cterr=FX_OK;assert(call(&a,FX_AUDIO_CONTROL,&ctl,sizeof ctl)==FX_OK);
  terr=FX_IO;assert(call(&a,FX_AUDIO_STOP,0,0)==FX_IO&&d.state==FX_AUDIO_STOPPING&&d.owner==a.owner);
  terr=FX_OK;assert(call(&a,FX_AUDIO_STOP,0,0)==FX_OK&&d.state==FX_AUDIO_STOPPED);
  cerr=FX_CLOSE;assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_CLOSE&&d.state==FX_AUDIO_CLOSING&&d.owner==a.owner&&d.stream==&ring);
  cerr=FX_OK;assert(call(&a,FX_AUDIO_CLOSE,0,0)==FX_OK&&d.state==FX_AUDIO_IDLE&&!d.owner&&!d.stream&&qcalls==q0&&lcalls==l0);
 }
 printf("seed=%u 100 asynchronous audio provider lifetime and driver failure controls PASS\n",seed);
}
