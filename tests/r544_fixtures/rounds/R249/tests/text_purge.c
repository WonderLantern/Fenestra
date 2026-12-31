#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void *p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner *owner;
#define o (*owner)
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}

typedef struct{FxUiEvent e;char msg[128];} Expected;
static unsigned put(unsigned id,unsigned parent,unsigned kind){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_VISIBLE|FX_UI_ENABLED,.label="fixture",.value=kind==FX_UI_EDIT?36:0};FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);return r.value[0];}
static void drain_expected(const Expected *e){FxServiceReply r;assert(ui(FX_UI_POLL,0,0,0,0,&r)==FX_OK);FxUiEvent h;memcpy(&h,r.data,sizeof h);assert(h.control==e->e.control&&h.event==e->e.event&&h.value==e->e.value&&h.reserved==e->e.reserved);
 if(h.event==FX_INPUT_TEXT){assert(r.bytes==sizeof(FxUiTextEvent)&&!strcmp((const char*)r.data+sizeof h,e->msg));}else assert(r.bytes==sizeof h);}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
 for(unsigned t=0;t<128;t++){
  owner=calloc(1,sizeof *owner);assert(owner);
  assert(fx_platform_init(&o,&p,seed,t+1,FX_SDK_CAPS)==FX_OK);FxServiceReply r;
  unsigned rev[6]={0};rev[1]=put(1,0,FX_UI_PAGE);rev[2]=put(2,1,FX_UI_EDIT);rev[3]=put(3,0,FX_UI_EDIT);rev[4]=put(4,1,FX_UI_ACTION);rev[5]=put(5,0,FX_UI_ACTION);
  unsigned cap=FX_UI_EVENTS+(t%2?64:0);
  assert(ui(FX_UI_QUEUE,cap,0,0,0,&r)==FX_OK);
  FxUiControl view[6];for(unsigned i=1;i<=5;i++){assert(ui(FX_UI_GET,i,0,0,0,&r)==FX_OK);memcpy(&view[i],r.data,sizeof view[i]);}
  unsigned skip=(t*13+seed)%cap;
  for(unsigned i=0;i<skip;i++){assert(fx_ui_route_observed(&o,&view[5],rev[5],FX_INPUT_ACTIVATE,0)==FX_OK);assert(ui(FX_UI_POLL,0,0,0,0,&r)==FX_OK);}
  Expected e[512];assert(cap<=512);unsigned count=cap-2;
  for(unsigned i=0;i<count;i++){
   unsigned ids[]={2,3,4,5};unsigned id=ids[(i+t+seed)%4];unsigned kind=id<=3?FX_INPUT_TEXT:FX_INPUT_ACTIVATE;
   e[i]=(Expected){.e={.control=id,.event=kind,.reserved=rev[id]}};
   if(kind==FX_INPUT_TEXT){snprintf(e[i].msg,sizeof e[i].msg,"s%u-t%u-i%u",seed,t,i);e[i].e.value=strlen(e[i].msg);assert(fx_ui_route_text_observed(&o,&view[id],rev[id],e[i].msg,e[i].e.value+1)==FX_OK);}
   else assert(fx_ui_route_observed(&o,&view[id],rev[id],kind,0)==FX_OK);
  }
  uint64_t token;assert(fx_ui_focus_open(&o,2,&token)==FX_OK); // queued focus event belongs to removed subtree
  unsigned purged=1;for(unsigned i=0;i<count;i++)purged+=e[i].e.control==2||e[i].e.control==4;
  assert(ui(FX_UI_REMOVE,1,0,0,0,&r)==FX_OK&&r.value[1]==3&&r.value[2]==purged);
  FxUiFocus f;assert(fx_ui_focus_read(&o,&f)==FX_OK&&!f.control&&!f.foreground&&f.epoch==(token>>33)+1);
  for(unsigned i=0;i<count;i++)if(e[i].e.control==3||e[i].e.control==5)drain_expected(&e[i]);
  assert(ui(FX_UI_POLL,0,0,0,0,&r)==FX_EMPTY);
  assert(ui(FX_UI_QUEUE,FX_UI_EVENTS,0,0,0,&r)==FX_OK); // release any expanded queue
 }
 printf("seed=%u 128 wrapped inline/grown mixed event queue subtree-removal and focus controls pass\n",seed);
}
