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
static unsigned pa_calls,fail_at_call,hit,live;static void *palloc(void *c,uint32_t n){(void)c;if(++pa_calls==fail_at_call){hit++;return NULL;}void *p=malloc(n);if(p)live++;return p;}
static void pfree(void *c,void *p){(void)c;assert(live);live--;free(p);}
static unsigned ensured,fail_ensure;
static FxResult ensure(void *c,uint32_t n){(void)c;if(fail_ensure){--fail_ensure;return FX_IO;}if(n>ensured)ensured=n;return FX_OK;}
int main(int argc,char**argv){assert(argc==2);unsigned mode=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);unsigned n=2+mode%12;for(unsigned i=0;i<n;i++)put(i+2,1,FX_UI_ACTION,0);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;

FxNativePage*root=fx_native_ui_page(&native,0x8000);assert(root);
assert(fx_native_ui_open(&native,0x8000)==FX_OK);

FxNativeMenu*m=native.pages[0];assert(m);
uint32_t wanted[12];for(unsigned i=0;i<n;i++)wanted[i]=i+2;
unsigned focus=2+mode%n;
unsigned focusrow=UINT32_MAX;
for(unsigned i=0;i<m->descriptor.count;i++)if(m->rows[i].word[6]==native.row_base+focus-1)focusrow=i;
assert(focusrow!=UINT32_MAX);
root->selected=0;root->tail=(root->tail&~UINT64_C(0xffff))|focusrow;
uint32_t rng=mode+1;
for(unsigned i=n-1;i>0;i--){rng=rng*1664525u+1013904223u;unsigned j=rng%(i+1);uint32_t t=wanted[i];wanted[i]=wanted[j];wanted[j]=t;}
int same=1;for(unsigned i=0;i<n;i++)if(wanted[i]!=i+2)same=0;
if(same){uint32_t t=wanted[0];wanted[0]=wanted[1];wanted[1]=t;}
FxServiceReply reply;assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
assert(ui(FX_UI_REORDER,1,0,wanted,n*sizeof(uint32_t),&reply)==FX_OK);
uint32_t changes=0;assert(fx_native_ui_refresh_values(&native,&changes)==FX_OK);assert(changes&FX_NATIVE_UI_STRUCTURE);
assert(fx_native_ui_order_page(&native,root)==FX_OK);
unsigned observed=0;
for(unsigned i=0;i<m->descriptor.count;i++){
 uint32_t row=m->rows[i].word[6];
 if(row>=native.row_base+1&&row<native.row_base+1+n){
    assert(observed<n);assert(row-native.row_base+1==wanted[observed++]);
 }
}
assert(observed==n);
assert(m->rows[fx_native_page_row_index(root)].word[6]==native.row_base+focus-1);
assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
assert(fx_native_ui_close(&native,0x8000)==FX_OK);
printf("seed=%u PASS %u reordered ordinary visible rows, stable focused control\n",mode,n);
}
