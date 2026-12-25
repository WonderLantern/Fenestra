#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_pager.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void *p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner o;
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}
static void put(unsigned id,unsigned parent,unsigned kind,unsigned root){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE|root,.label="item"};FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);}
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
static unsigned pa_calls,fail_at_call,hit;static void *palloc(void *c,uint32_t n){(void)c;if(++pa_calls==fail_at_call){hit++;return NULL;}return malloc(n);}
static void pfree(void *c,void *p){(void)c;free(p);}
static unsigned ensured,fail_ensure;
static FxResult ensure(void *c,uint32_t n){(void)c;if(fail_ensure){--fail_ensure;return FX_IO;}if(n>ensured)ensured=n;return FX_OK;}
int main(int argc,char**argv){assert(argc==2);unsigned mode=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);for(unsigned i=0;i<400;i++)put(i+2,1,FX_UI_ACTION,0);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;
FxNativeUiDispatch domain={0};FxNativeUiSpace space={0};FxIndexMemory m={0,palloc,pfree};assert(fx_native_ui_space_init(&space,&domain,m,NULL,ensure,0x8000,0x9000,500,FX_NATIVE_UI_TEXTS+2,6000)==FX_OK);uint32_t baseid;assert(fx_native_ui_space_take(&space,2,&baseid)==FX_OK&&baseid==0x8000);assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);assert(fx_native_ui_pager_enable(&native,&space)==FX_OK);
unsigned id=baseid,index=0,visits=0,hit=0;uint32_t saved[40],previous_text=0;
while(1){
 FxNativeUiSpaceInfo before,after;FxNativeUiPagerInfo pi;
 assert(fx_native_ui_space_info(&space,&before)==FX_OK&&fx_native_ui_pager_info(&native,&pi)==FX_OK);
 FxNativePage *page=NULL;
 if(id!=baseid){
  fail_ensure=1;
  page=fx_native_ui_page(&native,id);
  assert(!page&&!fail_ensure&&fx_native_ui_space_info(&space,&after)==FX_OK&&after.page_next==before.page_next&&after.text_next==before.text_next);
  // Physical route was previously published by a parent, but view and text
  // must not be exposed until ensure_text succeeds.
  assert(fx_ui_dispatch_find_page(&domain,id)==&native&&!native.source->resolve(&native,id));
  hit++;
 }
 page=fx_native_ui_page(&native,id);assert(page);
 FxNativeUi*v=native.source->resolve(&native,id);assert(v&&fx_native_ui_page_matches(v,page));
 assert(fx_native_ui_open(v,id)==FX_OK);
 if(id!=baseid){
  assert(v->text_base==before.text_next&&v->text_base>previous_text);
  assert(fx_native_ui_space_info(&space,&after)==FX_OK&&after.text_next==before.text_next+FX_NATIVE_UI_TEXTS+2);
  previous_text=v->text_base;
 }
 saved[visits++]=id;
 for(unsigned j=1;j<v->count;j++){const FxUiControl*c=&v->controls[v->order[j]];if(c->id){assert(c->id==index+2);index++;}}
 unsigned next=0;
 for(unsigned j=1;j<v->count;j++)if(!v->controls[j].id&&v->controls[j].kind==FX_UI_PAGE){assert(fx_native_ui_action(v,j)==FX_OK);next=v->source->destination(v,j);}
 assert(fx_native_ui_close(v,id)==FX_OK);if(!next)break;id=next;assert(visits<40);
}
assert(index==400&&visits==29&&hit==28);
FxNativeUiPagerInfo pi;assert(fx_native_ui_pager_info(&native,&pi)==FX_OK&&pi.nodes==29);
unsigned prior=ensured;for(unsigned i=0;i<visits;i++)assert(fx_native_ui_page(&native,saved[i])&&native.source->resolve(&native,saved[i]));assert(ensured==prior);
printf("seed=%u PASS %u genuine text ensure failures before view publication; 400 items, stable page IDs, text cursor only advanced on successful retry\n",mode,hit);
}
