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
put(1,0,FX_UI_PAGE,FX_UI_ROOT);put(2,1,FX_UI_PAGE,0);put(3,2,FX_UI_PAGE,0);put(4,1,FX_UI_SWITCH,0);FxServiceReply r;
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);
FxNativePage *root=fx_native_ui_page(&native,0x8000);assert(root);
uint32_t slot2,slot3,destination=0;
assert(fx_ui_page_slot(&o,2,&slot2)==FX_OK&&fx_ui_page_slot(&o,3,&slot3)==FX_OK);
unsigned mode=(seed-1)%3;
if(mode==0){
 FxNativePage *p=fx_native_ui_page(&native,native.page_base+slot3);assert(p);
 assert(ui(FX_UI_REMOVE,3,0,NULL,0,&r)==FX_OK);
 assert(fx_native_ui_retirement_target(&native,p->identity>>16,&destination)==FX_OK&&destination==native.page_base+slot2);
}else if(mode==1){
 assert(ui(FX_UI_REMOVE,1,0,NULL,0,&r)==FX_OK);
 assert(fx_native_ui_retirement_target(&native,root->identity>>16,&destination)==FX_OK&&destination==(base.identity>>16));
}else{
 unsigned slot=0;while(slot<native.count&&native.controls[slot].id!=4)slot++;assert(slot<native.count);
 assert(fx_native_ui_action(&native,slot)==FX_OK);
 unsigned picker=fx_native_ui_picker_id(&native);FxNativePage *p=fx_native_ui_page(&native,picker);assert(p);
 assert(ui(FX_UI_REMOVE,4,0,NULL,0,&r)==FX_OK);
 assert(fx_native_ui_retirement_target(&native,picker,&destination)==FX_OK&&destination==native.page_base);
}
printf("seed=%u PASS legacy native retirement mode=%u, destination=%u, no stale target reuse\n",seed,mode,destination);
}
