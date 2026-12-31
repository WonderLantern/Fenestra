#include "fenestra_audio.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxAudioDevice dev;
static FxStream stream;
static FxProviderClient client={.abi=1,.bytes=sizeof client,.owner=1,.generation=2},other={.abi=1,.bytes=sizeof other,.owner=1,.generation=3};
static FxServiceReply out;
static FxResult query_r,open_r,start_r,stop_r,close_r,status_r,control_r,lookup_r;
static unsigned query_n,lookup_n,open_n,start_n,stop_n,close_n,status_n,ctl_n;
static FxAudioOpen req;
static FxResult query(void*c,FxAudioInfo*i){assert(c==&dev);query_n++;i->directions=15;i->formats=30;i->rate_min=8000;i->rate_max=192000;i->channels_max=8;i->period_min=1;i->period_max=2048;return query_r;}
static FxResult lookup(void*c,uint64_t token,FxStreamInfo*s){assert(c==&dev&&token==7);lookup_n++;s->address=(uintptr_t)&stream;s->owner=client.owner;s->generation=client.generation;s->payload=65536;return lookup_r;}
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*s){assert(c==&dev&&s==&stream&&!memcmp(p,&req,sizeof req));open_n++;return open_r;}
static FxResult start(void*c){assert(c==&dev);start_n++;return start_r;}
static FxResult stop(void*c){assert(c==&dev);stop_n++;return stop_r;}
static FxResult close_(void*c){assert(c==&dev);close_n++;return close_r;}
static FxResult status(void*c,FxAudioStatus*s){assert(c==&dev);status_n++;s->state=0xffffffff;s->frames=1234;s->format.rate=0;return status_r;}
static FxResult control(void*c,const FxAudioControl*p){assert(c==&dev&&p->key==1&&p->value==-1);ctl_n++;return control_r;}
static FxResult call(unsigned op,const void*p,unsigned n){memset(&out,0,sizeof out);FxResult r=fx_audio_provider(&dev,&client,op,p,n,&out);assert(!dev.lock);return r;}
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned i=0;i<1000;i++){
  unsigned format=i%4+1,direction=1u<<((i/4)%4);memset(&dev,0,sizeof dev);dev.driver=(FxAudioDriver){&dev,query,open_,start,stop,close_,status,control};dev.stream_lookup=lookup;dev.lookup_context=&dev;
  req=(FxAudioOpen){.stream=7,.direction=direction,.format={.rate=8000+(seed+i)%184001,.channels=i%8+1,.format=format,.period_frames=1+(i%2048)}};
  query_r=open_r=start_r=stop_r=close_r=status_r=control_r=lookup_r=FX_OK;query_n=lookup_n=open_n=start_n=stop_n=close_n=status_n=ctl_n=0;
  assert(call(FX_AUDIO_QUERY,0,0)==FX_OK);FxAudioInfo info;memcpy(&info,out.data,sizeof info);assert(info.operations==127&&info.abi==1);
  if(i&1){query_r=FX_IO;assert(call(FX_AUDIO_OPEN,&req,sizeof req)==FX_IO&&!dev.owner&&!open_n);query_r=FX_OK;}
  if(i&2){lookup_r=FX_IO;assert(call(FX_AUDIO_OPEN,&req,sizeof req)==FX_IO&&!dev.owner&&!open_n);lookup_r=FX_OK;}
  open_r=FX_BUSY;assert(call(FX_AUDIO_OPEN,&req,sizeof req)==FX_BUSY&&dev.owner==client.owner&&dev.state==FX_AUDIO_OPENING&&dev.stream==&stream);
  query_r=lookup_r=FX_IO;unsigned q=query_n,l=lookup_n;
  open_r=(i&4)?FX_IO:FX_OK;assert(call(FX_AUDIO_OPEN,&req,sizeof req)==open_r&&query_n==q&&lookup_n==l&&open_n==2);
  assert(fx_audio_provider(&dev,&other,FX_AUDIO_STATUS,0,0,&out)==FX_BUSY);
  if(open_r==FX_OK){
   start_r=FX_BUSY;assert(call(FX_AUDIO_START,0,0)==FX_BUSY&&dev.state==FX_AUDIO_STARTING);start_r=(i&8)?FX_IO:FX_OK;assert(call(FX_AUDIO_START,0,0)==start_r&&start_n==2);
   if(start_r==FX_OK){FxAudioControl c={.key=1,.value=-1};control_r=(i&16)?FX_IO:FX_OK;assert(call(FX_AUDIO_CONTROL,&c,sizeof c)==control_r&&ctl_n==1);stop_r=FX_BUSY;assert(call(FX_AUDIO_STOP,0,0)==FX_BUSY&&dev.state==FX_AUDIO_STOPPING);stop_r=FX_IO;assert(call(FX_AUDIO_STOP,0,0)==FX_IO&&dev.state==FX_AUDIO_STOPPING);stop_r=FX_OK;assert(call(FX_AUDIO_STOP,0,0)==FX_OK&&dev.state==FX_AUDIO_STOPPED&&stop_n==3);}
  }
  status_r=FX_IO;assert(call(FX_AUDIO_STATUS,0,0)==FX_IO);status_r=FX_OK;assert(call(FX_AUDIO_STATUS,0,0)==FX_OK);FxAudioStatus st;memcpy(&st,out.data,sizeof st);assert(st.state==dev.state&&st.frames==1234&&!memcmp(&st.format,&req.format,sizeof st.format));
  close_r=FX_BUSY;assert(call(FX_AUDIO_CLOSE,0,0)==FX_BUSY&&dev.state==FX_AUDIO_CLOSING&&dev.owner&&dev.stream==&stream);close_r=FX_IO;assert(call(FX_AUDIO_CLOSE,0,0)==FX_IO&&dev.owner);close_r=FX_OK;assert(call(FX_AUDIO_CLOSE,0,0)==FX_OK&&!dev.owner&&!dev.generation&&!dev.stream&&dev.state==FX_AUDIO_IDLE&&close_n==3);
 }
 printf("seed=%u 1000 legal generic audio driver asynchronous lifecycles PASS\n",seed);
}
