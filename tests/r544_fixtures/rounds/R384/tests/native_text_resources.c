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


static void refresh(FxPlatformOwner *owner){assert(owner==&o);}
static void expect(uint32_t id,const char *str){
 const uint16_t *w=NULL;uint32_t bytes=0;
 assert(fx_native_ui_text(&native,id,&w,&bytes)&&w);
 assert(bytes==strlen(str)*2u);
 for(unsigned i=0;i<strlen(str);i++)assert(w[i]==(uint8_t)str[i]);
 assert(w[bytes/2]==0);
}
static void published(unsigned id,unsigned kind,unsigned value,const char *label,const char *text){
 FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.value=value};
 strcpy(c.label,label);strcpy(c.text,text);
 if(kind==FX_UI_CHOICE){c.option_count=2;strcpy(c.options[0],"Still");strcpy(c.options[1],"Video");}
 FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);
}
static unsigned slot(unsigned id){for(unsigned i=0;i<native.count;i++)if(native.controls[i].id==id)return i;assert(0);return 0;}
static void check(unsigned id,const char *label,const char *value){
 unsigned i=slot(id);uint32_t b=native.text_base;
 expect(b+i,label);expect(b+FX_UI_CONTROLS+i,value);
 expect(b+FX_NATIVE_UI_ROW_LABELS+i,label);
 int enabled=0;uint32_t v=fx_native_ui_value(&native,native.row_base+i,&enabled);
 assert(v==b+FX_NATIVE_UI_ROW_VALUES+i&&enabled);
 expect(v,value);
}
int main(void){
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
 assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
 published(1,FX_UI_SWITCH,0,"Enable","unused");
 published(2,FX_UI_CHOICE,0,"Mode","");
 published(3,FX_UI_ACTION,0,"Save","Ready");
 published(4,FX_UI_ACTION,0,"Reset","");
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t cb[5];for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,fx_native_ui_actions,fx_native_ui_options,cb)==FX_OK);
 native.request_refresh=refresh;
 assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);
 curr=fx_native_ui_page(&native,native.page_base);assert(curr);
 assert(fx_native_ui_open(&native,native.page_base)==FX_OK);
 assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
 for(unsigned n=0;n<512;n++){
  unsigned v=n&1;char label[32],state[32];snprintf(label,sizeof label,"Enable %u",n);snprintf(state,sizeof state,"Ready %u",n);
  published(1,FX_UI_SWITCH,v,label,"unused");
  published(2,FX_UI_CHOICE,v,"Mode","");
  published(3,FX_UI_ACTION,0,"Save",state);
  unsigned changes;assert(fx_native_ui_refresh_values(&native,&changes)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
  check(1,label,v?"On":"Off");
  check(2,"Mode",v?"Video":"Still");
  check(3,"Save",state);
  check(4,"Reset"," ");
  for(unsigned i=native.count;i<FX_UI_CONTROLS;i++){
   expect(native.text_base+i," ");
   expect(native.text_base+FX_NATIVE_UI_ROW_LABELS+i," ");
   int enabled=1;uint32_t tid=fx_native_ui_value(&native,native.row_base+i,&enabled);assert(!enabled&&tid==native.text_base+FX_NATIVE_UI_ROW_VALUES+i);expect(tid," ");
  }
  expect(native.text_base+FX_NATIVE_UI_BACK_TEXT,"Back");
  expect(native.text_base+FX_NATIVE_UI_NOTICE_TEXT,"UI unavailable; Retry");
 }
 printf("PASS 512 native label/value refresh rounds, generated ordinary and reserved row resource IDs, Back and Retry text; independent expected strings\n");
 return 0;
}
