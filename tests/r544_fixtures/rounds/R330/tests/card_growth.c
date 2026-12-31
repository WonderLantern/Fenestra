#include "fenestra_card_payload.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct {unsigned size,at,chunk,allocs,frees,live,fail,accepted,opened,closed,progress,seed;uint64_t clock;} Fixture;
static unsigned char pattern(unsigned seed,unsigned i){return (unsigned char)((i*131u)^(i>>7)^(i>>17)^seed);}
static FxCardMountState mount(void *p){(void)p;return FX_CARD_MOUNT_READY;}
static uint64_t clk(void*p){return ((Fixture*)p)->clock;}
static FxResult wait(void*p,uint32_t ms){((Fixture*)p)->clock+=ms;return FX_OK;}
static void *a(void*p,uint32_t bytes){Fixture*f=p;f->allocs++;if(f->allocs==f->fail)return NULL;void*q=malloc(bytes);assert(q);f->live++;return q;}
static void r(void*p,void*q){Fixture*f=p;assert(f->live);f->live--;f->frees++;free(q);}
static void progress(void*p){((Fixture*)p)->progress++;}
static int32_t open_file(void*p,const char*name,uint32_t flags){Fixture*f=p;assert(!strcmp(name,FX_CARD_PAYLOAD_PATH)&&flags==FX_TEXT_READ);f->opened++;return 7;}
static uint32_t read_file(void*p,int32_t fd,void*out,uint32_t n,uint32_t*actual){
 Fixture*f=p;assert(fd==7&&n<=524288&&f->at<=f->size);
 unsigned x=f->size-f->at;if(x>n)x=n;if(x>f->chunk)x=f->chunk;
 for(unsigned i=0;i<x;i++)((unsigned char*)out)[i]=pattern(f->seed,f->at+i);
 f->at+=x;*actual=x;f->clock++;return 0;
}
static uint32_t close_file(void*p,int32_t fd){Fixture*f=p;assert(fd==7);f->closed++;return 0;}
static FxResult accept(void*p,const void*data,uint32_t n){Fixture*f=p;assert(n==f->size);for(unsigned i=0;i<n;i++)assert(((const unsigned char*)data)[i]==pattern(f->seed,i));f->accepted++;return FX_OK;}
static FxResult invoke(Fixture*f,unsigned max){FxCardBootIO io={.context=f,.mount_state=mount,.clock_ms=clk,.wait_ms=wait,.allocate=a,.release=r,.progress=progress,.files={.context=f,.open=open_file,.read=read_file,.close=close_file}};return fx_card_boot_read(&io,FX_CARD_PAYLOAD_PATH,1,max,100,10000,accept,f);}
int main(void){
 unsigned controls=0,failures=0,oversized=0;
 for(unsigned bits=19;bits<=24;bits++)for(int delta=-1;delta<=1;delta++){
  unsigned max=(1u<<bits);if(delta>0&&max==FX_CARD_READ_MAX)continue;max+=delta;
  for(unsigned j=0;j<3;j++){
   unsigned chunk=(unsigned[]){65536,17111,32767}[j];
   Fixture f={.size=max,.chunk=chunk,.seed=max^j};assert(invoke(&f,max)==FX_OK);
   assert(f.accepted==1&&f.opened==1&&f.closed==1&&f.live==0&&f.allocs==f.frees&&f.at==max);
   controls++;unsigned total=f.allocs;
   for(unsigned fail=1;fail<=total;fail++){
    f=(Fixture){.size=max,.chunk=chunk,.seed=max^j,.fail=fail};
    assert(invoke(&f,max)==FX_BUDGET);assert(f.allocs==fail&&f.frees+1==f.allocs&&!f.live&&!f.accepted&&f.closed==1);failures++;
   }
   f=(Fixture){.size=max+1,.chunk=chunk,.seed=max^j};
   assert(invoke(&f,max)==FX_BOUNDS);assert(!f.accepted&&f.closed==1&&!f.live&&f.allocs==f.frees);oversized++;
  }
 }
 printf("PASS %u exact payload boundaries, %u actual allocation failure/release checks, %u oversized EOF guards\n",controls,failures,oversized);
}
