#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "internal/platform_ui_internal.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static void *al(uint32_t n,uint32_t flags);
static void fr(void *p);
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner *owner;
#define o (*owner)
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}


static unsigned mode,allocs,frees;static void *last_new;
static void *al(uint32_t n,uint32_t flags){(void)flags;allocs++;if(mode==1)return 0;void*p=malloc(n);last_new=p;if(mode==2)assert(fx_owner_latch_fault(&o,FX_IO)==1);return p;}
static void fr(void*p){assert(p);frees++;free(p);}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
 for(unsigned t=0;t<90;t++){
  owner=calloc(1,sizeof *owner);assert(owner);mode=0;assert(fx_platform_init(&o,&p,seed,t+1,FX_SDK_CAPS)==FX_OK);FxServiceReply r;
  FxUiControl c={.abi=1,.bytes=sizeof c,.id=1,.kind=FX_UI_EDIT,.flags=FX_UI_VISIBLE|FX_UI_ENABLED,.label="fixture",.value=36};
  assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);uint32_t rev=r.value[0];
  unsigned cap=(t&1)?32:16;assert(ui(FX_UI_QUEUE,cap,0,0,0,&r)==FX_OK);
  for(unsigned i=0;i<cap/2;i++)assert(fx_ui_route_text_observed(&o,&c,rev,"hello",6)==FX_OK);
  FxOwnerUi *oui=fxi_owner_ui(&o);
  FxUiTextEvent *old=oui->ui_event_buffer;uint32_t old_bytes=oui->ui_event_bytes,count=oui->event_count,head=oui->event_head,ac=allocs,frc=frees;
  mode=t%3;FxResult x=ui(FX_UI_QUEUE,cap*2,0,0,0,&r);
  assert(allocs==ac+1);
  if(mode==0){assert(x==FX_OK&&oui->ui_event_buffer!=old&&atomic_load(&oui->ui_event_capacity)==cap*2&&frees==frc+(old!=0));}
  else {
   assert(x==(mode==1?FX_BUDGET:FX_STATE)&&oui->ui_event_buffer==old&&oui->ui_event_bytes==old_bytes&&atomic_load(&oui->ui_event_capacity)==cap&&oui->event_head==head&&oui->event_count==count);
   assert(frees==frc+(mode==2));if(mode==2){assert(o.phase==FX_OWNER_FAULT&&o.first_error==FX_IO);continue;}
  }
  mode=0;for(unsigned i=0;i<count;i++){assert(ui(FX_UI_POLL,0,0,0,0,&r)==FX_OK&&r.bytes==sizeof(FxUiTextEvent));FxUiTextEvent e;memcpy(&e,r.data,sizeof e);assert(e.event.control==1&&e.event.reserved==rev&&!strcmp(e.text,"hello"));}
  assert(ui(FX_UI_QUEUE,16,0,0,0,&r)==FX_OK);
 }
 printf("seed=%u 90 native allocator failure/fault-during-queue-growth/normal controls PASS\n",seed);
}
