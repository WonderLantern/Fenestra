#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include "fenestra_native_ui.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxHookRegistry registry;FxHookRegistry *fx_native_hooks(void){return &registry;}
static FxSceneLayerRegistry scene_layers;FxSceneLayerRegistry *fx_core_scene_layers(void){return &scene_layers;}
static unsigned faults,sync_fail,sync_count,display_fail,cap_image,alloc_fail,transfer_fail,alloc_count,free_count;
static FxPlatformOwner owners[9];static unsigned refs[9];static FxNativeUi ui[9];static unsigned current_id=100;static uint8_t pages[9][128];static unsigned attach_count,detach_count;
static void *al(uint32_t n,uint32_t flags){(void)flags;alloc_count++;if(alloc_fail&&!--alloc_fail)return NULL;return malloc(n);}
static void fr(void*p){free_count++;free(p);}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8},{.name="rtos.memory.release",.address=(uintptr_t)fr,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8}};
const FxNamedBinding *fx_platform_find(const FxPlatformOwner*o,const char*n){(void)o;for(unsigned i=0;i<2;i++)if(!strcmp(n,bindings[i].name))return &bindings[i];return NULL;}
FxResult fx_platform_retain_context(FxPlatformOwner *o,FxProviderContext *p){p->next=atomic_load(&o->provider_contexts);atomic_store(&o->provider_contexts,p);return FX_OK;}
FxResult fx_ui_reference(FxPlatformOwner*o,int retain){assert(o->owner>=1&&o->owner<=9);if(retain)refs[o->owner-1]++;else{assert(refs[o->owner-1]);refs[o->owner-1]--;}return FX_OK;}
FxResult fx_ui_page_slot(FxPlatformOwner *o,uint32_t n,uint32_t*slot){if(n!=1||!o->owner)return FX_STATE;*slot=0;return FX_OK;}
FxResult fx_ui_poll_message(FxPlatformOwner*o,void *p,uint32_t n,uint32_t*bytes){(void)o;(void)p;(void)n;*bytes=0;return FX_EMPTY;}
static uint8_t data[128];static FxSceneCommand commands[2]={{.kind=FX_SCENE_CLEAR,.rgb=0x112233},{.kind=FX_SCENE_RECT,.x=5,.y=7,.glyph=20,.scale=25,.rgb=0xaabbcc}};
FxResult fx_platform_module_transfer(FxPlatformOwner *o,uint64_t a,void *b,uint32_t n,uint32_t w){(void)o;assert(!w);if(a==(uintptr_t)commands){assert(n==sizeof commands);memcpy(b,commands,n);return FX_OK;}assert(a==(uintptr_t)data&&n==sizeof data);if(transfer_fail)return FX_IO;memcpy(b,data,n);return FX_OK;}
void fx_native_module_fault(FxPlatformOwner*o,FxResult f){(void)o;(void)f;faults++;}
uint32_t fx_native_display_capabilities(void){return FX_SCENE_CAP_GLOBAL|FX_SCENE_CAP_PAGE|FX_SCENE_CAP_MULTI_LAYER|(cap_image?FX_SCENE_CAP_IMAGE:0);}
uint32_t fx_native_display_global_ready(void){return 1;}
uint32_t fx_native_display_is_current(const FxNativeDisplay*d){return d->attached&&(!d->page||d->page==(void*)pages[current_id-100]);}
void *fx_native_display_current_page(uint32_t id){return id==current_id?pages[id-100]:NULL;}
void *fx_native_display_current_page_id(uint32_t *id){(void)id;assert(0);return NULL;}
FxResult fx_native_display_attach(FxNativeDisplay*d,void*page,const FxDemoScene*s){assert((!page||page==(void*)pages[current_id-100])&&s&&!d->attached);attach_count++;if(display_fail)return FX_BUDGET;d->attached=1;d->page=page;d->scene=s;return FX_OK;}
FxResult fx_native_display_present(FxNativeDisplay*d,const FxDemoScene*s){assert(d->attached&&(*d->gate&1)&&s&&s->count==2);d->frames++;return FX_OK;}
void fx_native_display_detach(FxNativeDisplay*d){detach_count++;d->attached=0;}
FxResult fx_native_display_sync_global_order(uint32_t(*collect)(void*,FxNativeDisplay**,uint32_t),void(*evict)(void*,FxNativeDisplay*),void*ctx){(void)evict;FxNativeDisplay*d[8];uint32_t n=collect(ctx,d,8);for(unsigned i=0;i<n;i++)assert(d[i]->preserve_backdrop==(i>0));sync_count++;if(sync_fail){sync_fail--;return FX_IO;}return FX_OK;}
static uint64_t cookies[9];static FxServiceReply a;
static FxResult ctl(unsigned i,unsigned op){return fx_native_scene_resource(NULL,op,NULL,&owners[i],i+1,&cookies[i],NULL,NULL);}
static FxResult call(unsigned i,unsigned op,unsigned z){FxServiceRequest q={.arg={0,0,op,z}};if(op==FX_SCENE_SUBMIT){FxSceneSubmission s={.abi=1,.bytes=sizeof s,.page=FX_SCENE_GLOBAL_PAGE,.width=640,.height=480,.count=2,.commands=(uintptr_t)commands};q.bytes=sizeof(s);memcpy(q.data,&s,sizeof s);}memset(&a,0,sizeof a);return fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,&owners[i],i+1,&cookies[i],&q,&a);}
static FxResult resource(FxPlatformOwner *o,uint64_t token,uint64_t *c,uint32_t op){return fx_native_scene_resource(NULL,op,NULL,o,token,c,NULL,NULL);}
static FxResult frame(FxPlatformOwner *o,uint64_t token,uint64_t *c,uint32_t page){FxSceneSubmission s={.abi=1,.bytes=sizeof s,.page=page,.width=640,.height=480,.count=2,.commands=(uintptr_t)commands};FxServiceRequest q={.arg={0,0,FX_SCENE_SUBMIT,0},.bytes=sizeof(s)};memcpy(q.data,&s,sizeof s);memset(&a,0,sizeof a);return fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,o,token,c,&q,&a);}
static FxResult image_frame(FxPlatformOwner *o,uint64_t token,uint64_t*c,uint32_t page,unsigned text){
 FxSceneImageSubmission s={.base={.abi=1,.bytes=sizeof s,.page=page,.width=640,.height=480,.count=2,.commands=(uintptr_t)commands},.data=(uintptr_t)data,.data_bytes=sizeof data};
 memset(data,0,sizeof data);if(text){FxSceneText t={.text_offset=24,.text_bytes=3,.color_rgb=0x112233,.font_px=12};memcpy(data,&t,sizeof t);data[24]='a';data[25]='b';data[26]='c';commands[1]=(FxSceneCommand){.kind=FX_SCENE_TEXT_UTF8,.x=5,.y=7,.glyph=20,.scale=25,.rgb=0};}
 else{FxSceneImage im={.width=2,.height=2,.stride=12,.format=FX_SCENE_RGBA8,.pixels=24};memcpy(data,&im,sizeof im);memset(data+24,0xAB,20);commands[1]=(FxSceneCommand){.kind=FX_SCENE_IMAGE,.x=5,.y=7,.glyph=20,.scale=25,.rgb=0};}
 FxServiceRequest q={.arg={0,0,FX_SCENE_SUBMIT,0},.bytes=sizeof s};memcpy(q.data,&s,sizeof s);memset(&a,0,sizeof a);return fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,o,token,c,&q,&a);}

int main(void){
 unsigned pass=0;
 for(unsigned k=0;k<180;k++)for(unsigned mode=0;mode<5;mode++){
  memset(owners,0,sizeof owners);memset(ui,0,sizeof ui);memset(refs,0,sizeof refs);memset(cookies,0,sizeof cookies);memset(&registry,0,sizeof registry);memset(&scene_layers,0,sizeof scene_layers);
  alloc_fail=transfer_fail=alloc_count=free_count=faults=attach_count=detach_count=0;cap_image=1;
  FxPlatformOwner*o=&owners[0];o->owner=1;ui[0].owner=o;ui[0].page_base=100;atomic_store(&o->native_ui,(uintptr_t)&ui[0]);
  uint64_t x=0;
  assert(resource(o,1,&x,FX_RESOURCE_ATTACH)==FX_OK);
  FxNativeSceneState*s=(void*)(uintptr_t)x;FxNativeSceneBudget*budget=s->budget;
  assert(budget->used==sizeof(*budget)+sizeof(*s)&&budget->contexts==1);
  if(mode==1){alloc_fail=1;assert(image_frame(o,1,&x,1,0)==FX_BUDGET);}
  if(mode==2){alloc_fail=2;assert(image_frame(o,1,&x,1,0)==FX_BUDGET);}
  if(mode==3){transfer_fail=1;assert(image_frame(o,1,&x,1,0)==FX_IO);}
  if(mode==4){cap_image=0;assert(image_frame(o,1,&x,1,0)==FX_CAPABILITY);}
  assert(!s->registered&&!s->display.attached&&!s->store.frames&&!atomic_load(&budget->active));
  if(mode>=3)assert(budget->used>sizeof(*budget)+sizeof(*s)&&s->store.scene[s->store.front^1u].data&&s->store.scene[s->store.front^1u].commands);
  FxServiceRequest q={.arg={0,0,FX_SCENE_CAPACITY,0}};memset(&a,0,sizeof a);
  assert(fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,o,1,&x,&q,&a)==FX_OK&&a.bytes==sizeof(FxSceneCapacity));
  assert(resource(o,1,&x,FX_RESOURCE_DETACH)==FX_OK&&!x&&budget->contexts==0&&budget->used==sizeof(*budget)&&!refs[0]&&!budget->published);
  // budget context has reboot lifetime; only the host fixture resets the entire target.
  free(budget);pass++;
 }
 printf("PASS %u prepublication detach controls, transfer/unsupported-image/allocator failure, pending command/data storage and capacity accounting reclaimed\n",pass);
}
