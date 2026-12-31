#include "fenestra_platform.h"
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#define N 120
static void*al(uint32_t n,uint32_t f){assert(!f&&n);return calloc(1,n);}
static void fr(void*p){free(p);}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)al},{.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)fr}};
static FxPlatform p={.abi=1,.count=2,.bindings=bindings};
static FxPlatformOwner owner;
static uint32_t order[2][N],counts[2],visible[2][N],prng;
static FxResult req(unsigned op,uint32_t a,const void*d,unsigned n,FxServiceReply*r){
 FxServiceRequest q={.operation=FX_S_UI,.bytes=n,.arg={op,a,0,0}};if(n)memcpy(q.data,d,n);memset(r,0,sizeof *r);return fx_platform_dispatch(&owner,&q,r);
}
static void put(uint32_t id,uint32_t parent,uint32_t kind,uint32_t flags){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=flags};snprintf(c.label,sizeof c.label,"row %u",id);FxServiceReply r;assert(req(FX_UI_PUT,0,&c,sizeof c,&r)==FX_OK);}
static unsigned next_(void){prng^=prng<<13;prng^=prng>>17;prng^=prng<<5;return prng;}
static void validate(unsigned g){
 FxUiControl parent,rows[FX_UI_CONTROLS];uint32_t count,total,revision,versions[FX_UI_CONTROLS],want[N],wn=0;uint8_t perm[FX_UI_CONTROLS];
 for(unsigned i=0;i<counts[g];i++)if(visible[g][order[g][i]-(1000+g*1000)])want[wn++]=order[g][i];
 for(unsigned first=0;first<=wn;first+=FX_UI_CONTROLS){assert(fx_ui_project_page(&owner,2+g,first,&parent,rows,FX_UI_CONTROLS,&count,&total,&revision,versions,perm)==FX_OK);
  assert(parent.id==2+g&&total==wn&&count==(wn-first>FX_UI_CONTROLS?FX_UI_CONTROLS:wn-first));
  for(unsigned i=0;i<count;i++){assert(perm[i]<count&&rows[perm[i]].id==want[first+i]);if(i)assert(rows[i-1].id<rows[i].id);}
 }
}
int main(int argc,char**argv){prng=argc>1?atoi(argv[1]):1;unsigned seed=prng;
 assert(N*4<=FX_SERVICE_BYTES);assert(fx_platform_init(&owner,&p,1,seed,FX_SDK_CAPS)==FX_OK);
 put(1,0,FX_UI_PAGE,FX_UI_ROOT|FX_UI_VISIBLE|FX_UI_ENABLED);
 put(2,1,FX_UI_PAGE,FX_UI_VISIBLE|FX_UI_ENABLED);put(3,1,FX_UI_PAGE,FX_UI_VISIBLE|FX_UI_ENABLED);
 // Interleave creation order across parents, exercising logical reorder independently of slots.
 for(unsigned i=0;i<N;i++)for(unsigned g=0;g<2;g++){uint32_t id=1000+g*1000+i;visible[g][i]=(i%5!=0);put(id,2+g,FX_UI_ACTION,FX_UI_ENABLED|(visible[g][i]?FX_UI_VISIBLE:0));order[g][counts[g]++]=id;}
 FxServiceReply r;
 for(unsigned step=0;step<200;step++){
  unsigned g=step&1;
  if(step%5==0&&counts[g]>30){unsigned at=next_()%counts[g];uint32_t id=order[g][at];assert(req(FX_UI_REMOVE,id,0,0,&r)==FX_OK&&r.value[1]==1);memmove(order[g]+at,order[g]+at+1,(counts[g]-at-1)*4);counts[g]--;}
  unsigned before=owner.revision;
  assert(req(FX_UI_REORDER,2+g,order[g],counts[g]*4,&r)==FX_OK&&owner.revision==before&&r.value[0]==before);
  uint32_t old[N];memcpy(old,order[g],counts[g]*4);
  for(unsigned i=counts[g]-1;i;i--){unsigned j=next_()%(i+1);uint32_t tmp=order[g][i];order[g][i]=order[g][j];order[g][j]=tmp;}
  int changed=memcmp(old,order[g],counts[g]*4)!=0;
  assert(req(FX_UI_REORDER,2+g,order[g],counts[g]*4,&r)==FX_OK&&owner.revision==before+(unsigned)changed);
  validate(g);validate(g^1);
 }
 uint32_t rootorder[]={3,2};assert(req(FX_UI_REORDER,1,rootorder,8,&r)==FX_OK);FxUiControl pp,rr[2];uint32_t got,total,rev;uint8_t o[2];
 assert(fx_ui_project_page(&owner,1,0,&pp,rr,2,&got,&total,&rev,0,o)==FX_OK&&got==2&&total==2&&rr[o[0]].id==3&&rr[o[1]].id==2);
 printf("seed=%u 200 legal reorder/retire operations, parent-isolation and every physical viewport PASS\n",seed);
}
