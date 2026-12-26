#include "fenestra_platform.h"
#include "internal/platform_ui_internal.h"
#include "../../fx_ui_control_v2_compat.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxPlatformOwner owner;
static void* allocs[4096];static unsigned allocations,frees,tracked;
static void* allocate(uint32_t n,uint32_t flags){(void)flags;void*p=calloc(1,n);assert(p&&tracked<4096);allocs[tracked++]=p;allocations++;return p;}
static void release(void*p){for(unsigned i=0;i<tracked;i++)if(allocs[i]==p){allocs[i]=0;frees++;free(p);return;}assert(0);}
static uint64_t dummy;
static FxNamedBinding binds[]={
 {.name="dummy",.kind=FX_BIND_TABLE,.abi=FX_CALL_BYTES,.version=1,.flags=FX_BIND_READ,.bytes=8},
 {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.bytes=4},
 {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.bytes=4}
};
static FxPlatform platform={.abi=FX_PLATFORM_ABI,.model="independent",.firmware="fixture",.bindings=binds};
static FxServiceRequest q;static FxServiceReply a;
static FxResult put(const FxUiControlV2*c){memset(&q,0,sizeof q);q.operation=FX_S_UI;q.arg[0]=FX_UI_PUT;q.bytes=sizeof *c;memcpy(q.data,c,sizeof *c);memset(&a,0,sizeof a);return fx_platform_dispatch(&owner,&q,&a);}
static FxUiControlCapacity capacity(void){memset(&q,0,sizeof q);q.operation=FX_S_UI;q.arg[0]=FX_UI_CONTROL_CAPACITY;memset(&a,0,sizeof a);assert(fx_platform_dispatch(&owner,&q,&a)==FX_OK&&a.bytes==sizeof(FxUiControlCapacity));FxUiControlCapacity c;memcpy(&c,a.data,sizeof c);return c;}
int main(void){
 assert(fx_test_ui_control_is_unified_672());
 binds[0].address=(uintptr_t)&dummy;binds[1].address=(uintptr_t)allocate;binds[2].address=(uintptr_t)release;
 for(unsigned mode=0;mode<2;mode++){
  memset(&owner,0,sizeof owner);platform.count=mode?3:1;assert(fx_platform_init(&owner,&platform,1,mode+1,0)==FX_OK);
  FxOwnerUi *oui=fxi_owner_ui(&owner);
  FxUiControlV2 root={.abi=2,.bytes=sizeof root,.id=1,.kind=FX_UI_PAGE,.flags=FX_UI_ROOT|FX_UI_VISIBLE|FX_UI_ENABLED,.label="root"};
  assert(put(&root)==FX_OK);
  FxUiControlV2 c={.abi=2,.bytes=sizeof c,.id=2,.parent=1,.kind=FX_UI_CHOICE,.flags=FX_UI_VISIBLE|FX_UI_ENABLED,.label="short",.option_count=2,.options={"a","b"}};
  assert(put(&c)==FX_OK);
  FxUiControlV2 before;assert(fx_ui_get_control_v2(&owner,2,&before)==FX_OK);
  memset(c.label,'x',100);c.label[100]=0;
  /* Track C5a unified FxUiControl (672 B, FX_UI_TEXT=128) holds 100-byte labels inline;
   * option_count > FX_UI_OPTIONS triggers heap FxUiControlExt allocation for the same OOM/budget oracle. */
  c.option_count=FX_UI_OPTIONS+1u;
  for(unsigned k=0;k<FX_UI_OPTIONS;k++)snprintf(c.options[k],FX_UI_OPTION_TEXT,"opt%u",k);
  if(!mode){unsigned revision=owner.revision,ac=allocations;assert(put(&c)==FX_BUDGET&&owner.revision==revision&&allocations==ac&&oui->control_count==2);FxUiControlV2 after;assert(fx_ui_get_control_v2(&owner,2,&after)==FX_OK&&!memcmp(&before,&after,sizeof before));continue;}
  unsigned filled=0;
  for(unsigned id=3;id<5000;id++){
   c.id=id;unsigned revision=owner.revision,controls=oui->control_count;
   FxResult r=put(&c);
   if(r==FX_BUDGET){assert(owner.revision==revision&&oui->control_count==controls);break;}
   assert(r==FX_OK);filled++;
  }
  FxUiControlCapacity cap=capacity();assert(filled>100&&filled<4997&&cap.used<=cap.limit);
  c.id=2;unsigned revision=owner.revision,controls=oui->control_count,ac=allocations;
  FxResult r=put(&c);
  if(r==FX_BUDGET){
    assert(owner.revision==revision&&oui->control_count==controls);
    FxUiControlV2 after;assert(fx_ui_get_control_v2(&owner,2,&after)==FX_OK&&!memcmp(&before,&after,sizeof before));
  }else assert(r==FX_OK);
  printf("budget exhaustion %u wide controls, used=%llu/%llu, old inline-to-wide update=%d, calls delta=%u\n",filled,(unsigned long long)cap.used,(unsigned long long)cap.limit,r,allocations-ac);
  for(unsigned i=0;i<tracked;i++)if(allocs[i])free(allocs[i]);
 }
 puts("PASS allocator absent and normal documented UI graph budget exhaustion preserve old revisions/controls");
}
