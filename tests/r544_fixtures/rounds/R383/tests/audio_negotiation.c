#include "fenestra_audio.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
/* Independent mock: a legal stream and request negotiated against QUERY.
   The driver may change its advertised hardware capability before OPEN. */
static FxAudioDevice d;
static FxAudioInfo actual;
static FxAudioOpen req;
static FxProviderClient owner;
static FxStream ring;
static FxServiceReply out;
static unsigned queries,lookups,opens,closes;
static FxResult lookup_result;
static uint32_t stream_payload;
static FxResult query(void *c,FxAudioInfo *o){(void)c;queries++;*o=actual;return FX_OK;}
static FxResult lookup(void *c,uint64_t token,FxStreamInfo *o){
 (void)c;lookups++;assert(token==req.stream);
 if(lookup_result!=FX_OK)return lookup_result;
 *o=(FxStreamInfo){.owner=owner.owner,.generation=owner.generation,.address=(uintptr_t)&ring,.payload=stream_payload};
 return FX_OK;
}
static FxResult open_(void*c,const FxAudioOpen*p,FxStream*s){(void)c;opens++;assert(s==&ring&&!memcmp(p,&req,sizeof req));return FX_OK;}
static FxResult close_(void*c){(void)c;closes++;return FX_OK;}
static FxResult call(unsigned op,void*p,unsigned n){memset(&out,0,sizeof out);return fx_audio_provider(&d,&owner,op,p,n,&out);}
int main(void){
 unsigned cases=0;
 for(unsigned i=0;i<512;i++)for(unsigned change=0;change<10;change++){
  owner=(FxProviderClient){.abi=1,.bytes=sizeof owner,.owner=i+1,.generation=i+2};
  uint32_t format=1+(i%4), sample=format==1?2:format==2?3:4;
  uint32_t direction=1u<<(i%4), channels=2+i%5,rate=24000+i%27,period=128+i%79;
  FxAudioInfo baseline={.directions=direction,.formats=(1u<<format),.rate_min=rate-1,.rate_max=rate+1,.channels_max=channels,.period_min=period-1,.period_max=period+1};
  actual=baseline;req=(FxAudioOpen){.stream=i+5,.direction=direction,.format={rate,channels,format,period}};
  stream_payload=channels*period*sample;lookup_result=FX_OK;queries=lookups=opens=closes=0;
  d=(FxAudioDevice){.driver={.query=query,.open=open_,.close=close_},.stream_lookup=lookup};
  assert(call(FX_AUDIO_QUERY,0,0)==FX_OK&&out.bytes==sizeof(FxAudioInfo));
  FxAudioInfo offered;memcpy(&offered,out.data,sizeof offered);
  assert(offered.formats==baseline.formats&&offered.directions==baseline.directions&&offered.rate_min<=rate&&offered.rate_max>=rate&&offered.channels_max>=channels&&offered.period_min<=period&&offered.period_max>=period);
  FxResult expect=FX_ARGUMENT;
  switch(change){
   case 0: actual.formats=1u<<((format%4)+1);break;
   case 1: actual.directions=direction==1?2:1;break;
   case 2: actual.channels_max=channels-1;break;
   case 3: actual.rate_min=rate+1;break;
   case 4: actual.rate_max=rate-1;break;
   case 5: actual.period_min=period+1;break;
   case 6: actual.period_max=period-1;break;
   case 7: lookup_result=FX_IO;expect=FX_IO;break;
   case 8: lookup_result=FX_EMPTY;expect=FX_EMPTY;break;
   case 9: expect=FX_OK;break;
  }
  FxResult r=call(FX_AUDIO_OPEN,&req,sizeof req);assert(r==expect&&!d.lock);
  if(change<9){
   assert(!d.owner&&!d.generation&&!d.stream&&d.state==FX_AUDIO_IDLE&&opens==0&&closes==0&&!out.bytes);
   assert(lookups==(change>=7));
   actual=baseline;lookup_result=FX_OK;
   assert(call(FX_AUDIO_OPEN,&req,sizeof req)==FX_OK);
  }
  assert(d.owner==owner.owner&&d.generation==owner.generation&&d.state==FX_AUDIO_OPENED&&d.stream==&ring&&opens==1);
  assert(call(FX_AUDIO_CLOSE,0,0)==FX_OK&&!d.lock&&!d.owner&&!d.stream&&!d.generation&&d.state==FX_AUDIO_IDLE&&closes==1);
  cases++;
 }
 printf("PASS %u documented legal negotiated audio OPEN cases, seven capability drift modes, two stream lookup errors and stable control; all recover without lost ownership\n",cases);
}
