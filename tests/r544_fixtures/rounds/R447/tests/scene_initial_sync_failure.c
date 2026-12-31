#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include "fenestra_native_ui.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned has_registry;static FxHookRegistry registry;FxHookRegistry *fx_native_hooks(void){return has_registry?&registry:NULL;}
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
uint32_t fx_native_display_capabilities(void){return FX_SCENE_CAP_GLOBAL|FX_SCENE_CAP_PAGE|(has_registry?FX_SCENE_CAP_MULTI_LAYER:0)|(cap_image?FX_SCENE_CAP_IMAGE:0);}
uint32_t fx_native_display_global_ready(void){return 1;}
uint32_t fx_native_display_is_current(const FxNativeDisplay*d){return d->attached&&(!d->page||d->page==(void*)pages[current_id-100]);}
void *fx_native_display_current_page(uint32_t id){return id==current_id?pages[id-100]:NULL;}
void *fx_native_display_current_page_id(uint32_t *id){(void)id;assert(0);return NULL;}
FxResult fx_native_display_attach(FxNativeDisplay*d,void*page,const FxDemoScene*s){assert((!page||page==(void*)pages[current_id-100])&&s&&!d->attached);assert(d->object_id>=0x7fe0u&&d->object_id<0x7fe8u);attach_count++;if(display_fail)return FX_BUDGET;d->attached=1;d->page=page;d->scene=s;return FX_OK;}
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

static void verify_order(unsigned count){
 FxNativeSceneLayerSnapshot snap;assert(fx_native_scene_layers_snapshot(&snap)==FX_OK&&snap.count==count);
 unsigned mask=0;for(unsigned i=0;i<count;i++){
   FxNativeSceneState *s=snap.layers[i];assert(s->layer_slot>=1&&s->layer_slot<=8&&!(mask&(1u<<(s->layer_slot-1))));
   mask|=1u<<(s->layer_slot-1);assert(s->display.preserve_backdrop==(i>0));
   if(i){FxNativeSceneState*prev=snap.layers[i-1];assert(prev->z_order<s->z_order||(prev->z_order==s->z_order&&prev->reg_seq<s->reg_seq));}
 }
 assert(mask<256u);
}
int main(void){
 unsigned n=0;
 for(unsigned trial=0;trial<128;trial++){
  has_registry=1;memset(owners,0,sizeof owners);memset(ui,0,sizeof ui);memset(refs,0,sizeof refs);memset(cookies,0,sizeof cookies);memset(&registry,0,sizeof registry);
  alloc_fail=transfer_fail=alloc_count=free_count=faults=attach_count=detach_count=sync_count=0;cap_image=1;
  for(unsigned j=0;j<2;j++){owners[j].owner=j+1;ui[j].owner=&owners[j];ui[j].page_base=100;atomic_store(&owners[j].native_ui,(uintptr_t)&ui[j]);assert(ctl(j,FX_RESOURCE_ATTACH)==FX_OK);}
  FxNativeSceneState *first=(void*)(uintptr_t)cookies[0],*second=(void*)(uintptr_t)cookies[1];
  assert(call(0,FX_SCENE_SET_ZORDER,trial%16)==FX_OK&&call(0,FX_SCENE_SUBMIT,0)==FX_OK);verify_order(1);
  assert(call(1,FX_SCENE_SET_ZORDER,(trial+1)%16)==FX_OK);
  sync_fail=1;assert(call(1,FX_SCENE_SUBMIT,0)==FX_IO&&!sync_fail);
  verify_order(1);FxNativeSceneLayerSnapshot snap;assert(fx_native_scene_layers_snapshot(&snap)==FX_OK&&snap.layers[0]==first&&first->display.attached&&!second->display.attached&&!second->layer_slot&&!second->store.frames&&!faults);
  assert(call(1,FX_SCENE_SUBMIT,0)==FX_OK&&second->display.attached&&second->store.frames==1);verify_order(2);
  assert(ctl(1,FX_RESOURCE_DETACH)==FX_OK&&!cookies[1]&&!refs[1]);verify_order(1);
  assert(ctl(0,FX_RESOURCE_DETACH)==FX_OK&&!cookies[0]&&!refs[0]);verify_order(0);
  assert(!faults&&attach_count==3&&detach_count==3);n++;
 }
 printf("PASS %u initial overlay attach followed by modeled sync refusal; existing layer retained, failed new layer rolls back, retry succeeds\n",n);
}
