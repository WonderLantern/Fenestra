#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_text_regions.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void *p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner o;
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}
static void put(unsigned id,unsigned parent,unsigned kind,unsigned root){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE|root,.label=""};snprintf(c.label,sizeof c.label,"item-%u",id);FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);}
static FxNativeUi native;static FxNativePage base;static unsigned char header[340];static FxNativeDescriptor desc;static FxNativeRow row;static FxNativeEvent nav[FX_NATIVE_EVENTS];
static FxNativePage *curr;static unsigned initialized,refreshes;
static void *ui_al(uint32_t n){return calloc(1,n);}
void fx_native_ui_refresh_owner(FxPlatformOwner *owner){assert(owner==&o);refreshes++;}
FxNativeUi *fx_native_ui_editor_input_owner(void){return &native;}
static const FxNativePage *current(void){return curr;}
static void keyboard_init(const FxNativeEditorConfig *p,void *page){assert(p->maximum==36&&p->rows==2&&page==curr);initialized++;}
static uint32_t keyboard_read(char *out){strcpy(out,"new text");return 1;}
static void ready(void *p,uint32_t r){assert(p==curr&&!r);}
static uint32_t transition(void *p){(void)p;return 1;}
static unsigned pa_calls,fail_at_call,hit,live;static void *palloc(void *c,uint32_t n){(void)c;if(++pa_calls==fail_at_call){hit++;return NULL;}void *p=malloc(n);if(p)live++;return p;}
static void pfree(void *c,void *p){(void)c;assert(live);live--;free(p);}
static unsigned ensured,fail_ensure;
static FxResult ensure(void *c,uint32_t n){(void)c;if(fail_ensure){--fail_ensure;return FX_IO;}if(n>ensured)ensured=n;return FX_OK;}
int main(int argc,char**argv){assert(argc==2);unsigned mode=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
unsigned depth=1+mode%4,remove_depth=(mode/4)%(depth+1);put(1,0,FX_UI_PAGE,FX_UI_ROOT);
for(unsigned d=1;d<=depth;d++){for(unsigned j=0;j<15+(mode+d)%17;j++)put(100+d*100+j,d,FX_UI_ACTION,0);put(d+1,d,FX_UI_PAGE,0);}
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;
FxNativeUiDispatch domain={0};FxNativeUiSpace space={0};FxIndexMemory m={0,palloc,pfree};assert(fx_native_ui_space_init(&space,&domain,m,NULL,ensure,0x8000,0x9000,500,FX_NATIVE_UI_TEXTS+2,6000)==FX_OK);uint32_t baseid;assert(fx_native_ui_space_take(&space,2,&baseid)==FX_OK&&baseid==0x8000);assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);assert(fx_native_ui_pager_enable(&native,&space)==FX_OK);
FxTextRegions regions={0};native.text_regions=&regions;assert(fx_native_text_regions_add(&regions,&native.text_region,&native,sizeof native)==FX_OK);
FxNativePage *root=fx_native_ui_page(&native,baseid);assert(root&&fx_native_ui_open(&native,baseid)==FX_OK);


 FxNativeUi *views[64]={&native};uint32_t physical[64]={baseid};unsigned last=0;
 uint32_t actual_parent[5]={0};
 for(unsigned d=1;d<=depth;d++){
  for(unsigned window=0;window<5;window++){
   FxNativeUi *v=views[last];unsigned child=UINT32_MAX,next_slot=UINT32_MAX;
   for(unsigned i=1;i<v->count;i++){
    if(v->controls[i].id==d+1)child=i;
    if(!v->controls[i].id&&v->controls[i].kind==FX_UI_PAGE)next_slot=i;
   }
   unsigned selected=child==UINT32_MAX?next_slot:child;
   assert(selected!=UINT32_MAX&&fx_native_ui_action(v,selected)==FX_OK);
   uint32_t next=v->source->destination(v,selected);assert(next);
   FxNativePage *page=fx_native_ui_page(v,next);assert(page);
   if(child!=UINT32_MAX)actual_parent[d]=physical[last];
   ++last;assert(last<64);
   views[last]=v->source->resolve(v,next);physical[last]=next;
   assert(views[last]&&fx_native_ui_open(views[last],next)==FX_OK);
   if(child!=UINT32_MAX)break;
  }
  assert(actual_parent[d]);
 }
 FxServiceReply reply;assert(ui(FX_UI_REMOVE,remove_depth+1,0,NULL,0,&reply)==FX_OK);
 uint32_t dest=0;FxResult result=fx_native_ui_retirement_target(views[last],physical[last],&dest);
 assert(result==FX_OK);
 assert(dest==(remove_depth==0?(base.identity>>16):remove_depth==1?baseid:actual_parent[remove_depth]));
 for(unsigned x=last+1;x>0;x--)assert(fx_native_ui_close(views[x-1],physical[x-1])==FX_OK);
 printf("seed=%u depth=%u retire=%u windows=%u PASS physical nearest-live-parent history including following pages\n",mode,depth,remove_depth,last+1);
}
