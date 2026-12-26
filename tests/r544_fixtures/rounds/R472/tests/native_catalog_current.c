#include "fenestra_native_modules.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_extensions.h"
#include "module_fixture.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned cursor,opened,position,alpha_present,loaded_calls,refreshes;
static uint8_t pkg[N];
static FxNativeModules m;
static void *heap(uint32_t n,uint32_t flags){(void)flags;return calloc(1,n);}
static void *ui_heap(uint32_t n){return calloc(1,n);}
static void release(void*p){free(p);}
static uint32_t dopen(const char*p,int32_t*fd){assert(!strcmp(p,"A:\\FENESTRA")&&!opened);cursor=0;*fd=8;opened=1;return 0;}
static uint32_t dnext(int32_t fd,void*out){
 assert(fd==8&&opened);if(cursor==0&&!alpha_present)cursor++;
 if(cursor>=2)return 0x80000030;const char*name=cursor++==0?"alpha.wlm.disabled":"beta.wlm";uint8_t*d=out;memset(d,0,0x220);
 for(unsigned i=0;name[i];i++)d[14+2*i]=name[i];put32(d+0x218,N);return 0;
}
static uint32_t dclose(int32_t fd){assert(fd==8&&opened);opened=0;return 0;}
static int32_t op(const char*p,uint32_t flags,uint32_t arg){assert(!flags&&!arg&&!strcmp(p,"A:\\FENESTRA\\beta.wlm"));position=0;return 7;}
static uint32_t read_(int32_t fd,void*out,uint32_t n,uint32_t*done){assert(fd==7);if(n>N-position)n=N-position;memcpy(out,pkg+position,n);position+=n;*done=n;return 0;}
static uint32_t close_(int32_t fd){assert(fd==7);return 0;}
static uint32_t rename_(const char*a,const char*b){(void)a;(void)b;assert(0);return 1;}
uint32_t fx_native_module_loaded(const char*id){loaded_calls++;assert(!strcmp(id,"alpha")||!strcmp(id,"beta"));return !strcmp(id,"alpha");}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
void fx_native_ui_refresh_owner(FxPlatformOwner*o){assert(o==&m.manager.ui);refreshes++;}
FxNativeUi *fx_native_ui_editor_input_owner(void){return NULL;}
static uint32_t noop_(void*p){(void)p;return 1;}
const uintptr_t fx_native_ui_actions[FX_UI_CONTROLS]={[0 ... FX_UI_CONTROLS-1]=(uintptr_t)noop_};
const uintptr_t fx_native_ui_options[FX_UI_MAX_OPTIONS]={[0 ... FX_UI_MAX_OPTIONS-1]=(uintptr_t)noop_};
#define B(n,f) {.name=n,.address=(uintptr_t)f,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}
static FxNamedBinding bindings[]={B("rtos.memory.allocate",heap),B("rtos.memory.release",release),B("camera.card.directory.open",dopen),B("camera.card.directory.next",dnext),B("camera.card.directory.close",dclose),B("camera.card.open",op),B("camera.card.read",read_),B("camera.card.close",close_),B("camera.card.rename",rename_)};
static FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=9,.bindings=bindings};
static FxUiControl get(unsigned id){FxServiceRequest q={.operation=FX_S_UI,.arg={FX_UI_GET,id}};FxServiceReply r;assert(fx_platform_dispatch(&m.manager.ui,&q,&r)==FX_OK);FxUiControl c;memcpy(&c,r.data,sizeof c);return c;}
int main(void){
 make_wlm(pkg,fx_module_portable_identity,2);put64(pkg+108,FX_SDK_QUERY);fx_sha256(pkg+128,N-128,pkg+56);
 FxNativePage base={.identity=0x70010002};unsigned char hdr[340]={0};FxNativeDescriptor desc={.header=(uintptr_t)hdr};base.descriptor=(uintptr_t)&desc;FxNativeRow row={0};FxNativeEvent nav[FX_NATIVE_EVENTS]={{.event=1},{.event=2},{.event=3},{.event=4},{.event=5},{.event=9}};
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t cb[5];for(unsigned i=0;i<5;i++)cb[i]=(uintptr_t)noop_;
 assert(fx_native_modules_init(&m,&platform,&profile,ui_heap,500,100,cb,1)==FX_OK);
 for(unsigned trial=0;trial<128;trial++){
  alpha_present=1;assert(fx_native_modules_open(&m)==FX_OK);fx_module_manager_ready(&m.manager);
  unsigned a,b;assert(fx_module_index_find(&m.manager.index,"alpha",&a)==FX_OK&&fx_module_index_find(&m.manager.index,"beta",&b)==FX_OK);
  assert(m.manager.entries[a].present&&m.manager.entries[a].current&&!m.manager.entries[a].enabled&&m.manager.entries[b].present&&!m.manager.entries[b].current&&m.manager.entries[b].enabled);
  assert(fx_module_manager_filter(&m.manager,"alpha",6)==FX_OK);FxUiControl c=get(4);assert((c.flags&FX_UI_VISIBLE)&&!strcmp(c.text,"Not checked"));
  assert(fx_module_manager_filter(&m.manager,"beta",5)==FX_OK);c=get(4);assert(!strcmp(c.text,"After restart"));
  alpha_present=0;assert(fx_native_modules_open(&m)==FX_OK&&fx_module_index_find(&m.manager.index,"alpha",&a)==FX_OK&&!m.manager.entries[a].present&&m.manager.entries[a].current);
  assert(fx_module_manager_filter(&m.manager,"alpha",6)==FX_OK);c=get(4);assert((c.flags&FX_UI_VISIBLE)&&!(c.flags&FX_UI_ENABLED)&&!strcmp(c.text,"Not on card"));
 }
 printf("PASS 128 actual native catalog/current-loaded adapter cycles, card membership and retained session identity independent, %u native-model current queries\n",loaded_calls);
}
