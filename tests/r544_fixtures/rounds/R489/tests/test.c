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
static FxPlatformOwner o;static unsigned maximum;static char expected[FX_UI_INPUT_TEXT];
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}
static void put(unsigned id,unsigned parent,unsigned kind,unsigned root){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE|root,.label="item"};if(kind==FX_UI_EDIT){c.value=maximum;strcpy(c.text,"original");}FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);}
static FxNativeUi native;static FxNativePage base;static unsigned char header[340];static FxNativeDescriptor desc;static FxNativeRow row;static FxNativeEvent nav[FX_NATIVE_EVENTS];
static FxNativePage *curr;static unsigned initialized,refreshes;
static void *ui_al(uint32_t n){return calloc(1,n);}
void fx_native_ui_refresh_owner(FxPlatformOwner *owner){assert(owner==&o);refreshes++;}
FxNativeUi *fx_native_ui_editor_input_owner(void){return &native;}
static const FxNativePage *current(void){return curr;}
static void keyboard_init(const FxNativeEditorConfig *p,void *page){assert(p->maximum==maximum&&p->rows==(maximum==36?2:3)&&page==curr&&strcmp((char*)(uintptr_t)p->initial,"original")==0);initialized++;}
static uint32_t keyboard_read(char *out){strcpy(out,expected);return 1;}
static void ready(void *p,uint32_t r){assert(p==curr&&!r);}
static uint32_t transition(void *p){(void)p;return 1;}
static unsigned pa_calls,fail_at_call,hit,live;static void *palloc(void *c,uint32_t n){(void)c;if(++pa_calls==fail_at_call){hit++;return NULL;}void *p=malloc(n);if(p)live++;return p;}
static void pfree(void *c,void *p){(void)c;assert(live);live--;free(p);}
static unsigned ensured,fail_ensure;
static FxResult ensure(void *c,uint32_t n){(void)c;if(fail_ensure){--fail_ensure;return FX_IO;}if(n>ensured)ensured=n;return FX_OK;}
int main(int argc,char**argv){assert(argc==2);unsigned mode=atoi(argv[1]);maximum=(mode&1)?36:54;unsigned length=mode%(maximum+1);memset(expected,'a'+mode%26,length);expected[length]=0;FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);unsigned did=100+mode;for(unsigned i=0;i<mode%8;i++)put(i+2,1,FX_UI_ACTION,0);put(did,1,FX_UI_EDIT,0);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;


unsigned char edheader[204]={0};FxNativeRow edrow={0};unsigned hit_record=0;FxNativeEditorDescriptor eddesc={.base={.flags=0x8000c010,.count=1,.header=(uintptr_t)edheader,.rows=(uintptr_t)&edrow},.hit_records=(uintptr_t)&hit_record,.hit_record_count=1};
FxNativePage style={.identity=0x70020002,.previous=(uintptr_t)&base,.descriptor=(uintptr_t)&eddesc};
FxNativeEvent ev[2]={{.event=11,.callback=(uintptr_t)transition},{.event=12,.callback=(uintptr_t)transition}};
FxNativeUiEditorProfile editor={.style=&style,.events=ev,.count=2,.accept=13,.cancel=14,.back=15,.initialize=(uintptr_t)keyboard_init,.read=(uintptr_t)keyboard_read,.ready=(uintptr_t)ready,.transition=(uintptr_t)transition,.current_page=(uintptr_t)current};
native.editor_profile=&editor;
FxNativePage*root=fx_native_ui_page(&native,0x8000);assert(root);
curr=root;assert(fx_native_ui_open(&native,0x8000)==FX_OK);
unsigned slot=UINT32_MAX;for(unsigned i=0;i<native.count;i++)if(native.controls[i].id==did)slot=i;assert(slot!=UINT32_MAX);
assert(fx_native_ui_action(&native,slot)==FX_OK);
uint32_t pid=fx_native_ui_picker_id(&native);FxNativePage*picker=fx_native_ui_page(&native,pid);assert(picker&&native.editor);curr=picker;
assert(((uint32_t(*)(void*))((uintptr_t*)picker->callbacks)[0])(picker)==1);assert(initialized==1);
FxUiTextEvent event;uint32_t bytes;while(fx_ui_poll_message(&o,&event,sizeof event,&bytes)==FX_OK){}
unsigned choice=mode%3;
FxNativeEvent *action=&native.editor->native.handlers[editor.count+choice];
assert(action->next==0x8000&&action->condition&&action->callback);
assert(((uint32_t(*)(void))action->condition)()==1);
assert(((uint32_t(*)(void*))action->callback)(picker)==1);
assert(fx_ui_poll_message(&o,&event,sizeof event,&bytes)==FX_OK);
assert(event.event.control==did&&event.event.event==(choice?FX_INPUT_CANCEL:FX_INPUT_TEXT));
if(!choice){assert(event.event.value==strlen(expected)&&strcmp(event.text,expected)==0);}
assert(fx_ui_poll_message(&o,&event,sizeof event,&bytes)==FX_EMPTY);
assert(((uint32_t(*)(void*))((uintptr_t*)picker->callbacks)[1])(picker)==1);
curr=root;assert(fx_native_ui_close(&native,0x8000)==FX_OK);
printf("seed=%u maximum=%u action=%u PASS ordinary keyboard native callback chain exact text or cancel\n",mode,maximum,choice);
}
