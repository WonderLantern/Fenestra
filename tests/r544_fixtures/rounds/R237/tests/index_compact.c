#include "fenestra_module_index.h"
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
typedef struct {unsigned fail,allocs,frees;uint64_t pending,retained;} C;
static void*al(void*p,uint32_t n){C*c=p;if(c->fail)return 0;c->allocs++;return calloc(1,n);}
static void fr(void*p,void*q){C*c=p;c->frees++;free(q);}
static void observed(void*p,uint32_t bytes,uint32_t op){C*c=p;
 if(op==FX_ALLOC_REQUESTED)c->pending+=bytes;
 else if(op==FX_ALLOC_PUBLISHED){assert(c->pending>=bytes);c->pending-=bytes;c->retained+=bytes;}
 else if(op==FX_ALLOC_FREE_PENDING){assert(c->pending>=bytes);c->pending-=bytes;}
 else if(op==FX_ALLOC_FREE_PUBLISHED){assert(c->retained>=bytes);c->retained-=bytes;}
 else assert(0);
}
typedef struct {char id[32];uint64_t value;} Rec;
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned i=0;i<1000;i++){
 C c={0};FxModuleIndex s;assert(fx_module_index_init(&s,(FxIndexMemory){&c,al,fr},sizeof(Rec),1<<20)==FX_OK);
 assert(fx_module_index_account(&s,(FxAllocationObserver){.context=&c,.event=observed})==FX_OK);
 unsigned capacity=32u<<(i%5),count=i%(capacity/4+1);
 assert(fx_module_index_reserve(&s,capacity)==FX_OK&&s.capacity==capacity);
 for(unsigned j=0;j<count;j++){char name[32];snprintf(name,sizeof name,"item_%u_%u",seed,j);unsigned slot;assert(fx_module_index_add(&s,name,&slot)==FX_OK&&slot==j);((Rec*)s.records)[slot].value=(((uint64_t)seed)<<48)|i*1000+j;}
 fx_module_index_retain(&s);assert(!c.pending&&c.retained==s.bytes);
 void*old=s.records;uint32_t old_bytes=s.bytes;
 if(count){c.fail=1;assert(fx_module_index_shrink(&s)==FX_BUDGET&&s.records==old&&s.capacity==capacity&&c.retained==old_bytes);c.fail=0;}
 assert(fx_module_index_shrink(&s)==FX_OK);
 if(count){unsigned expected=16;while(expected<count)expected*=2;assert(s.capacity==expected&&s.count==count&&s.retained&&c.retained==s.bytes&&!c.pending);
 for(unsigned j=0;j<count;j++){char name[32];snprintf(name,sizeof name,"item_%u_%u",seed,j);unsigned slot;assert(fx_module_index_find(&s,name,&slot)==FX_OK&&slot==j&&((Rec*)s.records)[slot].value==((((uint64_t)seed)<<48)|i*1000+j));}}
 else assert(!s.records&&!s.bytes&&!c.retained);
 fx_module_index_destroy(&s);assert(c.allocs==c.frees&&!c.pending&&!c.retained);
 }
 printf("seed=%u 1000 retained index shrink/fault transaction and lookup oracle cases pass\n",seed);
}
