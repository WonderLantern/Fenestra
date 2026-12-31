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

static unsigned prng;
static unsigned rand_(void){prng=prng*1664525+1013904223;return prng;}
static unsigned encode(unsigned cp,char *s,uint16_t *w){
 if(cp<128){s[0]=cp;w[0]=cp;return 1;} if(cp<2048){s[0]=0xc0|(cp>>6);s[1]=0x80|(cp&63);w[0]=cp;return 2;}
 if(cp<65536){s[0]=0xe0|(cp>>12);s[1]=0x80|((cp>>6)&63);s[2]=0x80|(cp&63);w[0]=cp;return 3;}
 s[0]=0xf0|(cp>>18);s[1]=0x80|((cp>>12)&63);s[2]=0x80|((cp>>6)&63);s[3]=0x80|(cp&63);cp-=65536;w[0]=0xd800+(cp>>10);w[1]=0xdc00+(cp&1023);return 4;
}
static void make(char*s,unsigned cap,uint16_t*w){
 unsigned n=0,m=0;memset(s,0,cap);memset(w,0,FX_UI_TEXT_V2*2);
 unsigned target=1+rand_()%(cap-1);
 while(n<target){unsigned p=rand_(),cp;switch((p>>16)&3){case 0:cp=32+p%95;break;case 1:cp=0x80+p%(0x800-0x80);break;case 2:cp=0xe000+p%0x2000;break;default:cp=0x10000+p%0x100000;break;}
 char b[4];uint16_t q[2];unsigned k=encode(cp,b,q);if(k>target-n)break;memcpy(s+n,b,k);n+=k;w[m++]=q[0];if(k==4)w[m++]=q[1];}
 if(!n){s[0]='a';w[0]='a';}
}

#include "fenestra_native_ui_pager.h"
static FxNativeUiSpace space;
static FxNativeUiDispatch domain;
static unsigned fail_alloc;static void*ma(void*c,uint32_t n){(void)c;return fail_alloc?0:calloc(1,n);}
static void mf(void*c,void*p){(void)c;free(p);}
static FxResult ensure(void*c,uint32_t n){(void)c;return n<65536?FX_OK:FX_BUDGET;}

static FxNativeUi *open_child(FxNativeUi*u,unsigned id){
 unsigned slot=0;while(slot<u->count&&u->controls[slot].id!=id)slot++;assert(slot&&slot<u->count);
 unsigned phys=u->source->destination(u,slot);FxNativePage*p=fx_native_ui_page(u,phys);assert(p);FxNativeUi*v=native.source->resolve(&native,phys);assert(v&&v!=u&&v->root_control==id&&v->page_base==phys);
 curr=p;assert(fx_native_ui_open(v,phys)==FX_OK&&fx_native_ui_presented(v,v->revision)==FX_OK);return v;
}
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,seed,1,FX_SDK_CAPS)==FX_OK);
 put(1,0,FX_UI_PAGE,FX_UI_ROOT);put(2,1,FX_UI_PAGE,0);put(3,2,FX_UI_PAGE,0);put(4,3,FX_UI_ACTION,0);put(5,2,FX_UI_ACTION,0);put(6,1,FX_UI_ACTION,0);
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_MAX_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_MAX_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;
 assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);
 assert(fx_native_ui_space_init(&space,&domain,(FxIndexMemory){0,ma,mf},0,ensure,0x9000,0x9800,500,512,4096)==FX_OK);
 assert(fx_native_ui_pager_enable(&native,&space)==FX_OK);native.request_refresh=fx_native_ui_refresh_owner;
 FxNativePage*root=fx_native_ui_page(&native,native.page_base);assert(root);curr=root;assert(fx_native_ui_open(&native,native.page_base)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK&&native.root_control==1);
 FxNativeUi *child=open_child(&native,2),*nested=open_child(child,3);
 uint32_t destination=0;assert(fx_native_ui_retirement_target(nested,nested->page_base,&destination)==FX_EMPTY);
 FxServiceReply r;assert(ui(FX_UI_REMOVE,3,0,0,0,&r)==FX_OK&&r.value[1]==2);
 assert(fx_native_ui_retirement_target(nested,nested->page_base,&destination)==FX_OK&&destination==child->page_base&&child->return_focus==3&&child->projection_pending==1);
 assert(fx_native_ui_close(nested,nested->page_base)==FX_OK);
 curr=&child->pages[0]->page;assert(ui(FX_UI_REMOVE,2,0,0,0,&r)==FX_OK&&r.value[1]==2);
 assert(fx_native_ui_retirement_target(child,child->page_base,&destination)==FX_OK&&destination==native.page_base&&native.return_focus==2);
 assert(fx_native_ui_close(child,child->page_base)==FX_OK);
 curr=root;assert(ui(FX_UI_REMOVE,1,0,0,0,&r)==FX_OK&&r.value[1]==2);
 assert(fx_native_ui_retirement_target(&native,native.page_base,&destination)==FX_OK&&destination==base.identity>>16);
 assert(fx_native_ui_close(&native,native.page_base)==FX_OK);
 printf("seed=%u three-level legal page retirement routes to nearest surviving explicit parent, then enclosing entry PASS\n",seed);
}
