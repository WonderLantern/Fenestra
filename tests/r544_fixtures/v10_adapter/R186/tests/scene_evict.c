#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include "fenestra_native_ui.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxHookRegistry registry;FxHookRegistry *fx_native_hooks(void){return &registry;}
static FxSceneLayerRegistry scene_layers;FxSceneLayerRegistry *fx_core_scene_layers(void){return &scene_layers;}
static FxNativeDisplay *evict_target;static unsigned faults,sync_fail,sync_count,display_fail;static FxResult present_fail;static unsigned detach_fail;
static FxPlatformOwner owners[9];static unsigned refs[9];static FxNativeUi ui[9];static unsigned current_id=100;static uint8_t pages[9][128];static unsigned attach_count,detach_count;
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void*p){free(p);}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8},{.name="rtos.memory.release",.address=(uintptr_t)fr,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8}};
const FxNamedBinding *fx_platform_find(const FxPlatformOwner*o,const char*n){(void)o;for(unsigned i=0;i<2;i++)if(!strcmp(n,bindings[i].name))return &bindings[i];return NULL;}
FxResult fx_platform_retain_context(FxPlatformOwner *o,FxProviderContext *p){p->next=atomic_load(&o->provider_contexts);atomic_store(&o->provider_contexts,p);return FX_OK;}
FxResult fx_ui_reference(FxPlatformOwner*o,int retain){assert(o->owner>=1&&o->owner<=9);if(retain)refs[o->owner-1]++;else{assert(refs[o->owner-1]);refs[o->owner-1]--;}return FX_OK;}
FxResult fx_ui_page_slot(FxPlatformOwner *o,uint32_t n,uint32_t*slot){if(n!=1||!o->owner)return FX_STATE;*slot=0;return FX_OK;}
FxResult fx_ui_poll_message(FxPlatformOwner*o,void *p,uint32_t n,uint32_t*bytes){(void)o;(void)p;(void)n;*bytes=0;return FX_EMPTY;}
static FxSceneCommand commands[2]={{.kind=FX_SCENE_CLEAR,.rgb=0x112233},{.kind=FX_SCENE_RECT,.x=5,.y=7,.glyph=20,.scale=25,.rgb=0xaabbcc}};
FxResult fx_platform_module_transfer(FxPlatformOwner *o,uint64_t a,void *b,uint32_t n,uint32_t w){(void)o;assert(a==(uintptr_t)commands&&n==sizeof commands&&!w);memcpy(b,commands,n);return FX_OK;}
void fx_native_module_fault(FxPlatformOwner*o,FxResult f){(void)o;(void)f;faults++;}
uint32_t fx_native_display_capabilities(void){return FX_SCENE_CAP_GLOBAL|FX_SCENE_CAP_PAGE|FX_SCENE_CAP_MULTI_LAYER;}
uint32_t fx_native_display_global_ready(void){return 1;}
uint32_t fx_native_display_is_current(const FxNativeDisplay*d){return d->attached&&(!d->page||d->page==(void*)pages[current_id-100]);}
void *fx_native_display_current_page(uint32_t id){return id==current_id?pages[id-100]:NULL;}
void *fx_native_display_current_page_id(uint32_t *id){(void)id;assert(0);return NULL;}
FxResult fx_native_display_attach(FxNativeDisplay*d,void*page,const FxDemoScene*s){assert((!page||page==(void*)pages[current_id-100])&&s&&!d->attached);attach_count++;if(display_fail)return FX_BUDGET;d->attached=1;d->page=page;d->scene=s;return FX_OK;}
FxResult fx_native_display_present(FxNativeDisplay*d,const FxDemoScene*s){assert(d->attached&&(*d->gate&1)&&s&&s->count==2);if(present_fail)return present_fail;d->frames++;return FX_OK;}
void fx_native_display_detach(FxNativeDisplay*d){detach_count++;if(!detach_fail)d->attached=0;}
FxResult fx_native_display_sync_global_order(uint32_t(*collect)(void*,FxNativeDisplay**,uint32_t),void(*evict)(void*,FxNativeDisplay*),void*ctx){FxNativeDisplay*d[8];uint32_t n=collect(ctx,d,8);for(unsigned i=0;i<n;i++)assert(d[i]->preserve_backdrop==(i>0));sync_count++;
 if(evict_target){FxNativeDisplay*target=evict_target;evict_target=0;unsigned found=0;for(unsigned i=0;i<n;i++)if(d[i]==target)found++;assert(found==1);atomic_store(&target->attached,0u);evict(ctx,target);return FX_IO;}
 if(sync_fail){sync_fail--;return FX_IO;}return FX_OK;}
static uint64_t cookies[9];static FxServiceReply a;
static FxResult ctl(unsigned i,unsigned op){return fx_native_scene_resource(NULL,op,NULL,&owners[i],i+1,&cookies[i],NULL,NULL);}
static FxResult call(unsigned i,unsigned op,unsigned z){FxServiceRequest q={.arg={0,0,op,z}};if(op==FX_SCENE_SUBMIT){FxSceneSubmission s={.abi=1,.bytes=sizeof s,.page=FX_SCENE_GLOBAL_PAGE,.width=640,.height=480,.count=2,.commands=(uintptr_t)commands};q.bytes=sizeof(s);memcpy(q.data,&s,sizeof s);}memset(&a,0,sizeof a);return fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,&owners[i],i+1,&cookies[i],&q,&a);}
static FxResult resource(FxPlatformOwner *o,uint64_t token,uint64_t *c,uint32_t op){return fx_native_scene_resource(NULL,op,NULL,o,token,c,NULL,NULL);}
static FxResult frame(FxPlatformOwner *o,uint64_t token,uint64_t *c,uint32_t page){FxSceneSubmission s={.abi=1,.bytes=sizeof s,.page=page,.width=640,.height=480,.count=2,.commands=(uintptr_t)commands};FxServiceRequest q={.arg={0,0,FX_SCENE_SUBMIT,0},.bytes=sizeof(s)};memcpy(q.data,&s,sizeof s);memset(&a,0,sizeof a);return fx_native_scene_resource(NULL,FX_RESOURCE_CALL,NULL,o,token,c,&q,&a);}
static void verify(FxNativeSceneState *const *expected,unsigned n){
 FxNativeSceneLayerSnapshot snapshot;assert(fx_native_scene_layers_snapshot(&snapshot)==FX_OK&&snapshot.count==n);
 unsigned mask=0;for(unsigned j=0;j<n;j++){assert(snapshot.layers[j]==expected[j]&&expected[j]->display.preserve_backdrop==(j>0)&&expected[j]->layer_slot&&expected[j]->display.attached);mask|=1u<<(expected[j]->layer_slot-1);}
 assert(scene_layers.slot_mask==mask);
}
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 FxNativeSceneState*s[9];for(unsigned i=0;i<9;i++){owners[i].owner=i+1;owners[i].generation=seed;owners[i].phase=FX_OWNER_RUNNING;assert(ctl(i,FX_RESOURCE_ATTACH)==FX_OK);s[i]=(void*)(uintptr_t)cookies[i];assert(call(i,FX_SCENE_SET_ZORDER,i*10)==FX_OK);}
 for(unsigned i=0;i<8;i++)assert(call(i,FX_SCENE_SUBMIT,0)==FX_OK);
 verify(s,8);unsigned slot=s[3]->layer_slot;
 assert(call(8,FX_SCENE_SUBMIT,0)==FX_BUDGET);verify(s,8);
 // A valid zorder update attempts stock reinsertion, which fails for a different existing layer.
 evict_target=&s[3]->display;assert(call(1,FX_SCENE_SET_ZORDER,99)==FX_IO);
 FxNativeSceneState*remaining[]={s[0],s[1],s[2],s[4],s[5],s[6],s[7]};verify(remaining,7);
 assert(s[1]->z_order==10&&!s[3]->layer_slot&&!s[3]->display.attached&&!(s[3]->gate&1)&&!s[3]->display.preserve_backdrop);
 assert(!s[3]->error&&!fx_native_scene_needs_poll(&owners[3]));
 assert(call(8,FX_SCENE_SUBMIT,0)==FX_OK&&s[8]->layer_slot==slot);
 FxNativeSceneState*after[]={s[0],s[1],s[2],s[4],s[5],s[6],s[7],s[8]};verify(after,8);
 assert(call(3,FX_SCENE_SUBMIT,0)==FX_BUDGET);verify(after,8);
 // On the next legal reorder, the moving layer itself is evicted because insert failed.
 evict_target=&s[8]->display;assert(call(8,FX_SCENE_SET_ZORDER,1)==FX_IO);verify(remaining,7);
 assert(!s[8]->layer_slot&&!(s[8]->gate&1u)&&!s[8]->display.attached);
 assert(call(3,FX_SCENE_SUBMIT,0)==FX_OK&&s[3]->layer_slot==slot);
 verify(s,8);
 for(unsigned i=0;i<9;i++)assert(ctl(i,FX_RESOURCE_DETACH)==FX_OK&&!cookies[i]&&!refs[i]);
 verify(s,0);
 // Separate reset after all layers have detached; test-only reset is not a live teardown.
 fx_native_scene_layers_reset();assert(!scene_layers.count&&!scene_layers.slot_mask&&!scene_layers.seq);
 printf("seed=%u real layer eviction, z rollback, capacity and slot reuse PASS\n",seed);
}
