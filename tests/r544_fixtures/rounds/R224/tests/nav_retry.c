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
static unsigned fail_alloc;static void *ui_al(uint32_t n){return fail_alloc?0:calloc(1,n);}
void fx_native_ui_refresh_owner(FxPlatformOwner *owner){assert(owner==&o);refreshes++;}
FxNativeUi *fx_native_ui_editor_input_owner(void){return &native;}
static const FxNativePage *current(void){return curr;}
static void keyboard_init(const FxNativeEditorConfig *p,void *page){assert(p->maximum==36&&p->rows==2&&page==curr);initialized++;}
static uint32_t keyboard_read(char *out){strcpy(out,"new text");return 1;}
static void ready(void *p,uint32_t r){assert(p==curr&&!r);}
static uint32_t transition(void *p){(void)p;return 1;}

static FxNativeEvent *select_event(FxNativePage*p,uint32_t id){
 FxNativeDescriptor*d=(void*)p->descriptor;FxNativeRow*rows=(void*)d->rows;uintptr_t*events=(void*)d->events;
 for(unsigned i=0;i<d->count;i++)if(rows[i].word[6]==id){FxNativeEvent*e=(void*)events[i];for(unsigned j=0;j<FX_NATIVE_EVENTS;j++)if((e[j].event&65535)==1)return e+j;}
 return 0;
}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,seed,1,FX_SDK_CAPS)==FX_OK);
 put(1,0,FX_UI_PAGE,0);put(2,1,FX_UI_ACTION,0);put(3,0,FX_UI_ACTION,0);
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_MAX_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_MAX_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);
 native.request_refresh=fx_native_ui_refresh_owner;
 FxNativePage *root=fx_native_ui_page(&native,native.page_base);assert(root);curr=root;assert(fx_native_ui_open(&native,native.page_base)==FX_OK);
 FxNativeEvent*go=select_event(root,native.row_base);assert(go&&go->next==native.page_base+1);
 assert(fx_native_ui_event(&native,root,go)==FX_BUSY&&native.navigation_pending==1&&refreshes==1);
 uint32_t dst=123;fail_alloc=1;assert(fx_native_ui_prepare_navigation(&native,root,&dst)==FX_EMPTY&&!dst&&native.navigation_pending==2&&native.recovery_notice==FX_NATIVE_UI_RECOVER_NAVIGATION);
 assert(fx_native_ui_order_page(&native,root)==FX_OK);
 FxNativeEvent*retry=select_event(root,native.row_base+FX_NATIVE_UI_NOTICE_ROW);assert(retry);
 fail_alloc=0;assert(fx_native_ui_event(&native,root,retry)==FX_BUSY&&native.navigation_pending==1&&refreshes==2);
 assert(fx_native_ui_prepare_navigation(&native,root,&dst)==FX_OK&&dst==native.page_base+1&&!native.navigation_pending&&!native.recovery_notice);
 assert(fx_native_ui_page(&native,dst));assert(fx_native_ui_order_page(&native,root)==FX_OK);
 go=select_event(root,native.row_base);assert(fx_native_ui_event(&native,root,go)==FX_BUSY&&native.navigation_pending==1);
 // A legal module hides the page after the native UI copied selection.
 FxServiceReply r;assert(ui(FX_UI_HIDE,1,0,0,0,&r)==FX_OK);
 assert(fx_native_ui_prepare_navigation(&native,root,&dst)==FX_EMPTY&&!dst&&!native.navigation_pending);
 printf("seed=%u native navigation valid select, transient allocation failure/retry, hidden target cancellation pass\n",seed);
}
