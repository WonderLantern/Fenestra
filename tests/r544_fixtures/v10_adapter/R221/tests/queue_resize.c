#include "fenestra_platform.h"
#include "internal/platform_ui_internal.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxPlatformOwner s;
static unsigned fail_alloc,allocs,frees;
static void*allocate(void*c,uint32_t n){(void)c;if(fail_alloc)return 0;allocs++;return calloc(1,n);}
static void release(void*c,void*p){(void)c;frees++;free(p);}
static int dummy;static FxNamedBinding b={.name="fixture.table",.address=(uintptr_t)&dummy,.bytes=sizeof dummy,.kind=FX_BIND_TABLE,.abi=FX_CALL_BYTES,.version=1,.flags=FX_BIND_READ};static FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=1,.bindings=&b};
static FxUiControl edit={.abi=1,.bytes=sizeof(FxUiControl),.id=1,.kind=FX_UI_EDIT,.flags=FX_UI_VISIBLE|FX_UI_ENABLED,.value=100,.label="Name"};
static FxUiControl action={.abi=1,.bytes=sizeof(FxUiControl),.id=2,.kind=FX_UI_ACTION,.flags=FX_UI_VISIBLE|FX_UI_ENABLED,.label="Action"};
static uint32_t edit_revision,act_revision;
static FxResult req(unsigned op,uint64_t v,const void*data,unsigned n,FxServiceReply*r){FxServiceRequest q={.operation=FX_S_UI,.bytes=n,.arg={op,v}};if(n)memcpy(q.data,data,n);memset(r,0,sizeof *r);return fx_platform_dispatch(&s,&q,r);}
static FxResult resize(unsigned n){FxServiceReply r;return req(FX_UI_QUEUE,n,0,0,&r);}
static FxUiQueueInfo query(void){FxServiceReply r;assert(!req(FX_UI_QUEUE,0,0,0,&r)&&r.bytes==sizeof(FxUiQueueInfo));FxUiQueueInfo inf;memcpy(&inf,r.data,sizeof inf);return inf;}
static void put(unsigned i, unsigned seed){if(i%2){char txt[32];snprintf(txt,sizeof txt,"é-%u-%u",seed,i);assert(fx_ui_route_text_observed(&s,&edit,edit_revision,txt,strlen(txt)+1)==FX_OK);}else assert(fx_ui_route_observed(&s,&action,act_revision,FX_INPUT_ACTIVATE,i)==FX_OK);}
static void pop(unsigned i,unsigned seed){FxUiTextEvent e;uint32_t n=0;assert(fx_ui_poll_message(&s,&e,sizeof e,&n)==FX_OK);assert(e.event.serial==i+1);if(i%2){char txt[32];snprintf(txt,sizeof txt,"é-%u-%u",seed,i);assert(n==sizeof e&&e.event.control==1&&e.event.event==FX_INPUT_TEXT&&e.event.value==strlen(txt)&&e.event.reserved==edit_revision&&!strcmp(e.text,txt));}else assert(n==sizeof(FxUiEvent)&&e.event.control==2&&e.event.event==FX_INPUT_ACTIVATE&&e.event.value==i&&e.event.reserved==act_revision);}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned loop=0;loop<1000;loop++){
  fail_alloc=allocs=frees=0;memset(&s,0,sizeof s);assert(fx_platform_init(&s,&platform,1,1,FX_SDK_CAPS)==FX_OK);
  fxi_owner_ui(&s)->ui_event_memory=(FxIndexMemory){0,allocate,release};
  FxServiceReply r;assert(req(FX_UI_PUT,0,&edit,sizeof edit,&r)==FX_OK);edit_revision=r.value[0];
  assert(req(FX_UI_PUT,0,&action,sizeof action,&r)==FX_OK);act_revision=r.value[0];
  for(unsigned i=0;i<16;i++)put(i,seed);
  for(unsigned i=0;i<7;i++)pop(i,seed);
  for(unsigned i=16;i<23;i++)put(i,seed); // wrapped inline ring full
  fail_alloc=1;assert(resize(32)==FX_BUDGET&&query().capacity==16&&query().count==16);fail_alloc=0;
  assert(resize(32)==FX_OK&&query().capacity==32&&query().count==16&&allocs==1);
  for(unsigned i=23;i<39;i++)put(i,seed);
  assert(resize(16)==FX_BUSY&&query().count==32);
  for(unsigned i=7;i<29;i++)pop(i,seed);
  for(unsigned i=39;i<45;i++)put(i,seed); // wrapped dynamic ring
  assert(query().count==16&&resize(64)==FX_OK&&query().capacity==64&&frees==1);
  assert(resize(16)==FX_OK&&query().capacity==16&&frees==2);
  for(unsigned i=29;i<45;i++)pop(i,seed);
  assert(query().count==0&&query().dropped==0&&allocs==frees);
 }
 printf("seed=%u 1000 wrapped mixed text/action queue resizes and OOM preserving FIFO pass\n",seed);
}
