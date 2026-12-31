#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_dispatch.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void *p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner o;
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}
static void put(unsigned id,unsigned parent,unsigned kind,unsigned root){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE|root,.label="item",.value=kind==FX_UI_EDIT?36:0};FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);}
static FxNativeUi native;static FxNativePage base;static unsigned char header[340];static FxNativeDescriptor desc;static FxNativeRow row;static FxNativeEvent nav[FX_NATIVE_EVENTS];
static FxNativePage *curr;static unsigned initialized,refreshes;
static unsigned fail_alloc;static void *ui_al(uint32_t n){return fail_alloc?0:calloc(1,n);}
void fx_native_ui_refresh_owner(FxPlatformOwner *owner){assert(owner==&o);refreshes++;}
static FxNativeUiDispatch domain;
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void){return &domain;}
void fx_native_ui_capture_task(void){}
static const FxNativePage *current(void){return curr;}
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile={.current_page=(uintptr_t)current};
static void keyboard_init(const FxNativeEditorConfig *p,void *page){assert(p->maximum==36&&p->rows==2&&page==curr);initialized++;}
static uint32_t keyboard_read(char *out){strcpy(out,"new text");return 1;}
static void ready(void *p,uint32_t r){assert(p==curr&&!r);}
static uint32_t transition(void *p){(void)p;return 1;}


static void poll_text(unsigned id,const char *value,uint32_t rev){
 FxServiceReply r;assert(ui(FX_UI_POLL,0,0,0,0,&r)==FX_OK);FxUiTextEvent e;assert(r.bytes==sizeof e);memcpy(&e,r.data,sizeof e);
 assert(e.event.control==id&&e.event.event==FX_INPUT_TEXT&&e.event.value==strlen(value)&&e.event.reserved==rev&&!strcmp(e.text,value));
}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,seed,1,FX_SDK_CAPS)==FX_OK);
 put(1,0,FX_UI_EDIT,0);put(2,0,FX_UI_EDIT,0);
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t cb[5];for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,fx_native_ui_actions,fx_native_ui_options,cb)==FX_OK);
 assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);
 FxNativePage *root=fx_native_ui_page(&native,native.page_base);assert(root);curr=root;assert(fx_native_ui_open(&native,native.page_base)==FX_OK);
 assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
 uint32_t slot1=0,slot2=0;for(unsigned i=0;i<native.count;i++){if(native.controls[i].id==1)slot1=i;if(native.controls[i].id==2)slot2=i;}
 assert(slot1!=slot2);FxServiceReply r;
 for(unsigned i=0;i<1000;i++){
  char val[36];snprintf(val,sizeof val,"seed-%u %u \xe6\xbe\xb3",seed,i);unsigned id=(i+seed)%2+1,slot=id==1?slot1:slot2;
  uint32_t rev=native.control_revisions[slot];assert(fx_native_ui_text_input(id,val,strlen(val)+1)==FX_OK);
  char copy[36];strcpy(copy,val);memset(val,0,sizeof val);poll_text(id,copy,rev);
 }
 uint32_t oldrev=native.control_revisions[slot1];
 FxUiControl changed={.abi=1,.bytes=sizeof changed,.id=1,.kind=FX_UI_EDIT,.value=36,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.label="updated"};
 assert(ui(FX_UI_PUT,0,0,&changed,sizeof changed,&r)==FX_OK);
 uint32_t rows=0;assert(fx_native_ui_refresh_values(&native,&rows)==FX_OK);
 assert(native.control_revisions[slot1]!=oldrev);
 assert(fx_native_ui_text_input(1,"pending",8)==FX_BUSY);
 assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
 assert(fx_native_ui_text_input(1,"committed",10)==FX_OK);
 poll_text(1,"committed",native.control_revisions[slot1]);
 assert(fx_native_ui_close(&native,native.page_base)==FX_OK);
 assert(fx_native_ui_text_input(1,"closed",7)==FX_STATE);
 printf("seed=%u 1000 copied UTF-8 native input events exact id/payload/revision PASS\n",seed);
 return 0;
}
