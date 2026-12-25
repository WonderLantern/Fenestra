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

#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
static FxHookRegistry registry;FxHookRegistry *fx_native_hooks(void){return &registry;}
static FxSceneLayerRegistry scene_layers;FxSceneLayerRegistry *fx_core_scene_layers(void){return &scene_layers;}
static unsigned image_cap,display_fail,detach_fail,present_fail,faults,attach_count,detach_count;
static uint32_t actual_page;
void fx_native_module_fault(FxPlatformOwner*own,FxResult f){assert(own==&o&&f!=FX_OK);faults++;}
uint32_t fx_native_display_capabilities(void){return FX_SCENE_CAP_PAGE|FX_SCENE_CAP_GLOBAL|FX_SCENE_CAP_MULTI_LAYER|(image_cap?FX_SCENE_CAP_IMAGE:0);}
uint32_t fx_native_display_global_ready(void){return 1;}
uint32_t fx_native_display_is_current(const FxNativeDisplay*d){return d->attached&&(!d->page||d->page==curr);}
void *fx_native_display_current_page(uint32_t id){return id==actual_page?curr:0;}
void *fx_native_display_current_page_id(uint32_t *id){*id=actual_page;return curr;}
FxResult fx_native_display_attach(FxNativeDisplay*d,void*page,const FxDemoScene*s){assert((!page||page==curr)&&s&&!d->attached);attach_count++;if(display_fail)return FX_BUDGET;d->attached=1;d->page=page;d->scene=s;return FX_OK;}
FxResult fx_native_display_present(FxNativeDisplay*d,const FxDemoScene*s){assert(d->attached&&(*d->gate&1)&&s&&s->count==2);if(present_fail)return FX_IO;d->frames++;return FX_OK;}
void fx_native_display_detach(FxNativeDisplay*d){detach_count++;if(!detach_fail)d->attached=0;}
FxResult fx_native_display_sync_global_order(uint32_t(*collect)(void*,FxNativeDisplay**,uint32_t),void(*evict)(void*,FxNativeDisplay*),void*ctx){(void)collect;(void)evict;(void)ctx;return FX_OK;}
static _Alignas(4096) uint8_t module_image[4096];
static uint64_t cookie;static FxServiceReply reply;
static FxResult scene(unsigned logical,int images){
 FxSceneCommand *cmd=(void*)module_image;cmd[0]=(FxSceneCommand){.kind=FX_SCENE_CLEAR,.rgb=0x123456};cmd[1]=(FxSceneCommand){.kind=images?FX_SCENE_IMAGE:FX_SCENE_RECT,.x=5,.y=7,.glyph=20,.scale=25,.rgb=images?0:0xff};
 FxSceneImageSubmission s={.base={.abi=1,.bytes=images?sizeof s:sizeof s.base,.page=logical,.width=640,.height=480,.count=2,.commands=(uintptr_t)cmd},.data=(uintptr_t)(module_image+512),.data_bytes=40};
 FxSceneImage im={2,2,8,FX_SCENE_RGBA8,24,0};memcpy(module_image+512,&im,sizeof im);memset(module_image+536,0xA5,16);
 FxServiceRequest q={.arg={0,0,FX_SCENE_SUBMIT,0},.bytes=s.base.bytes};memcpy(q.data,&s,q.bytes);memset(&reply,0,sizeof reply);
 return fx_native_scene_resource(0,FX_RESOURCE_CALL,0,&o,1,&cookie,&q,&reply);
}
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,seed,1,FX_SDK_CAPS)==FX_OK);
 FxModule m={.bytes=sizeof module_image,.prepared=1,.segment_count=1,.entry_abi=FX_MODULE_ENTRY_SERVICES,.segments={{.image_offset=0,.memory_bytes=sizeof module_image,.flags=FX_READ|FX_WRITE}}};assert(fx_platform_bind_module(&o,&m,module_image,sizeof module_image)==FX_OK);
 put(1,0,FX_UI_PAGE,FX_UI_ROOT);put(2,1,FX_UI_PAGE,0);put(3,1,FX_UI_PAGE,0);put(4,2,FX_UI_ACTION,0);put(5,3,FX_UI_ACTION,0);
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_MAX_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_MAX_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8001;
 assert(fx_ui_dispatch_register(&domain,&o)==FX_OK&&fx_ui_dispatch_bind_page(&domain,&native)==FX_OK);
 assert(fx_native_ui_space_init(&space,&domain,(FxIndexMemory){0,ma,mf},0,ensure,0x9000,0x9800,500,512,4096)==FX_OK);
 assert(fx_native_ui_pager_enable(&native,&space)==FX_OK);native.request_refresh=fx_native_ui_refresh_owner;atomic_store(&o.native_ui,(uintptr_t)&native);
 FxNativePage*root=fx_native_ui_page(&native,native.page_base);assert(root);curr=root;assert(fx_native_ui_open(&native,native.page_base)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
 FxNativeUi *child=open_child(&native,2);actual_page=child->page_base;
 assert(fx_native_scene_resource(0,FX_RESOURCE_ATTACH,0,&o,1,&cookie,0,0)==FX_OK);FxNativeSceneState*s=(void*)(uintptr_t)cookie;assert(s);
 assert(scene(2,0)==FX_OK&&s->display.attached&&s->page==actual_page&&s->store.frames==1&&attach_count==1);
 assert(scene(2,1)==FX_CAPABILITY&&s->store.frames==1&&s->display.attached&&(s->gate&1));
 image_cap=1;assert(scene(2,1)==FX_OK&&s->store.frames==2&&s->display.attached);
 assert(fx_native_ui_close(child,child->page_base)==FX_OK);curr=root;
 FxNativeUi *child2=open_child(&native,3);actual_page=child2->page_base;
 assert(scene(2,0)==FX_STATE&&s->store.frames==2); // stale current page, legal delayed submission
 detach_fail=1;assert(scene(3,0)==FX_BUSY&&s->store.frames==2&&s->display.attached);detach_fail=0;
 display_fail=1;assert(scene(3,0)==FX_BUDGET&&!s->display.attached&&s->store.frames==2);display_fail=0;
 assert(scene(3,0)==FX_OK&&s->store.frames==3&&s->page==actual_page&&s->display.page==curr);
 present_fail=1;assert(scene(3,0)==FX_IO&&faults==1&&!s->display.attached&&s->store.frames==3);
 assert(fx_native_scene_resource(0,FX_RESOURCE_DETACH,0,&o,1,&cookie,0,0)==FX_OK&&!cookie);
 printf("seed=%u actual paged scene resolution, image capability, delayed current-page and display failure boundaries PASS\n",seed);return 0;
}
