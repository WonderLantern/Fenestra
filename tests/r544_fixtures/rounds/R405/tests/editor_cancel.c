#include "internal/platform_ui_internal.h"
#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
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
int main(int argc,char**argv){assert(argc==2);unsigned seed=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);put(2,1,FX_UI_ACTION,0);FxUiControl edit={.abi=1,.bytes=sizeof edit,.id=3,.parent=1,.kind=FX_UI_EDIT,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.value=36,.label="Edit",.text="old text"};FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&edit,sizeof edit,&r)==FX_OK);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);
FxNativePage *root=fx_native_ui_page(&native,0x8000);
assert(root);curr=root;assert(fx_native_ui_open(&native,0x8000)==FX_OK);
assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
FxUiEvent ev;
static unsigned char eh[204];static FxNativeRow er;static FxNativeEditorDescriptor ed={.base={.flags=0x8000c010,.count=1},.hit_records=1,.hit_record_count=1};ed.base.header=(uintptr_t)eh;ed.base.rows=(uintptr_t)&er;static FxNativePage ep;ep.identity=2;ep.previous=(uintptr_t)&base;ep.descriptor=(uintptr_t)&ed;static FxNativeEvent events[1]={{.event=30}};FxNativeUiEditorProfile editor={.style=&ep,.events=events,.count=1,.accept=40,.cancel=41,.back=42,.initialize=(uintptr_t)keyboard_init,.read=(uintptr_t)keyboard_read,.ready=(uintptr_t)ready,.transition=(uintptr_t)transition,.current_page=(uintptr_t)current};native.editor_profile=&editor;
unsigned total=0,busy=0;
for(unsigned round=0;round<100;round++){
 assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
 assert(fx_native_ui_action(&native,2)==FX_OK);uint32_t picker=fx_native_ui_picker_id(&native);
 FxNativePage *k=fx_native_ui_page(&native,picker);assert(k);curr=k;
 uintptr_t *c=(void*)k->callbacks;assert(((uint32_t(*)(void*))c[0])(k)==1&&native.editor->opened);
 FxNativeEvent *e=native.editor->native.handlers;
 // Cancel or back through the actual generated native event condition.
 uint32_t(*condition)(void)=(void*)e[2+(round+seed)%2].condition;
 while(fx_ui_poll_event(&o,&ev)==FX_OK)assert(ev.event==FX_INPUT_FOCUS||ev.event==FX_INPUT_BLUR);
 unsigned filled=0;
 while(fx_ui_route(&o,2,FX_INPUT_ACTIVATE,0)==FX_OK){filled++;assert(filled<1000);}
 assert(filled);
 if((round+seed)%3!=0){
  for(unsigned press=0;press<(round+seed)%5+1;press++){
    assert(condition()==0&&!native.editor->completed&&native.editor->opened);
    busy++;
  }
 }
 assert(fx_ui_poll_event(&o,&ev)==FX_OK && ev.control==2 && ev.event==FX_INPUT_ACTIVATE);
 uint64_t old=ev.serial;
 assert(condition()==1&&native.editor->completed);assert(condition()==0);
 assert(((uint32_t(*)(void*))c[1])(k)==1&&!native.editor->opened);curr=root;
 unsigned actions=1,cancels=0;
 while(fx_ui_poll_event(&o,&ev)==FX_OK){assert(ev.serial>old);old=ev.serial;if(ev.event==FX_INPUT_ACTIVATE){assert(ev.control==2&&!cancels);actions++;}else if(ev.event==FX_INPUT_CANCEL){assert(ev.control==3&&actions==filled);cancels++;}else assert(ev.event==FX_INPUT_BLUR||ev.event==FX_INPUT_FOCUS);}
 assert(actions==filled&&cancels==1&&!atomic_load(&o.ui->ui_cancel_state));total++;
}
assert(fx_native_ui_close(&native,0x8000)==FX_OK);
printf("seed=%u PASS %u explicit editor cancel/back retry cases, %u blocked presses, exactly-once ordered cancel with no deferred duplicate\n",seed,total,busy);}
