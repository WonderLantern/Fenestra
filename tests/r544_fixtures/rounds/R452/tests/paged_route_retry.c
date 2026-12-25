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
static unsigned pa_calls,fail_at_call,hit,program_calls,fail_program,live;static void *palloc(void *c,uint32_t n){(void)c;if(++pa_calls==fail_at_call){hit++;return NULL;}if(n==sizeof(FxNativeRowProgram)&&++program_calls==fail_program){hit++;return NULL;}void*p=malloc(n);if(p)live++;return p;}
static void pfree(void *c,void *p){(void)c;assert(live);live--;free(p);}
static unsigned ensured,fail_ensure;
static FxResult ensure(void *c,uint32_t n){(void)c;if(fail_ensure){--fail_ensure;return FX_IO;}if(n>ensured)ensured=n;return FX_OK;}
int main(int argc,char**argv){assert(argc==2);unsigned mode=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);for(unsigned i=0;i<40;i++)put(i+2,1,FX_UI_ACTION,0);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;
FxNativeUiDispatch domain={0};FxNativeUiSpace space={0};FxIndexMemory m={0,palloc,pfree};assert(fx_native_ui_space_init(&space,&domain,m,NULL,ensure,0x8000,0x9000,500,FX_NATIVE_UI_TEXTS+2,6000)==FX_OK);uint32_t baseid;assert(fx_native_ui_space_take(&space,2,&baseid)==FX_OK&&baseid==0x8000);assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);assert(fx_native_ui_pager_enable(&native,&space)==FX_OK);
FxNativePage *page=fx_native_ui_page(&native,baseid);assert(page);curr=page;
assert(fx_native_ui_open(&native,baseid)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
FxNativeMenu *menu=native.pages[0];assert(menu);
unsigned original_count=native.count,original_revision=native.revision,original_live=live;
uint32_t original_ids[FX_UI_CONTROLS];uintptr_t original_events[FX_NATIVE_ROWS];for(unsigned i=0;i<native.count;i++)original_ids[i]=native.controls[i].id;memcpy(original_events,menu->events,sizeof original_events);
FxNativeUiPagerInfo before,after;assert(fx_native_ui_pager_info(&native,&before)==FX_OK);
FxServiceReply reply;assert(ui(FX_UI_REMOVE,2,0,NULL,0,&reply)==FX_OK);put(100,1,FX_UI_ACTION,0);
unsigned ordinal=1+(mode-1)%3;fail_program=program_calls+ordinal;
uint32_t changed=0;assert(fx_native_ui_refresh_values(&native,&changed)==FX_BUDGET&&hit==1);
assert(native.revision==original_revision&&native.count==original_count&&live==original_live&&!memcmp(original_events,menu->events,sizeof original_events));
for(unsigned i=0;i<native.count;i++)assert(native.controls[i].id==original_ids[i]);
assert(fx_native_ui_pager_info(&native,&after)==FX_OK&&after.used==before.used);
fail_program=0;assert(fx_native_ui_refresh_values(&native,&changed)==FX_OK&&changed);
assert(fx_native_ui_order_page(&native,page)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
FxUiEvent ev;while(fx_ui_poll_event(&o,&ev)==FX_OK){}
unsigned selected=UINT32_MAX;
for(unsigned row=0;row<menu->descriptor.count;row++){unsigned slot=menu->rows[row].word[6]-native.row_base;if(slot<native.count&&native.controls[slot].id&&native.controls[slot].kind==FX_UI_ACTION&&menu->programs[row]){selected=row;break;}}
assert(selected!=UINT32_MAX);uint32_t expected=menu->programs[selected]->control;
assert(expected!=2&&fx_native_ui_event(&native,page,(void*)menu->events[selected])==FX_OK);
assert(fx_ui_poll_event(&o,&ev)==FX_OK&&ev.control==expected&&ev.event==FX_INPUT_ACTIVATE);
assert(fx_native_ui_close(&native,baseid)==FX_OK);
printf("seed=%u PASS route-program allocation failure at ordinal %u, previous projection retained and exact new action after retry\n",mode,ordinal);
}
