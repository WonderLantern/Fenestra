#include "native_display.c"
#if defined(__has_include) && __has_include("internal/native_display_internal.h")
#include "native_display_vg.c"
#include "native_display_restore.c"
#define describe fxi_native_display_describe
#define invalidate fxi_native_display_invalidate
#endif
#include <assert.h>
#include <stdio.h>
#include <string.h>
typedef struct {uint32_t n,pad;void**entries;} List;
typedef struct{_Alignas(8) unsigned char objects[512][512];void*items[512][256];void*wrapped[512];} Arena;
static Arena arena;
static FxNativeDisplay disp;
static void*ob(unsigned i){return arena.objects[i];}
static void mk(unsigned i,uintptr_t cb,unsigned n,unsigned off){
 *(uintptr_t*)(arena.objects[i]+0x48)=cb;
 // Unrecognized leaf callback is nonzero, so no implicit root handling.
 if(n){List*l=(List*)(arena.objects[i]+off);l->n=n;l->entries=arena.items[i];}
 *(uint64_t*)ob(i)=0x12340000u+i;
}
static void set(unsigned i,unsigned j,unsigned child,int wrap){if(wrap){arena.wrapped[child]=ob(child);arena.items[i][j]=&arena.wrapped[child];}else arena.items[i][j]=ob(child);}
static uint32_t count(void*p){return ((List*)p)->n;}
static void*begin(void*p){return ((List*)p)->entries;}
static void*next(void*p,void**ptr){(void)p;void**a=*ptr;*ptr=a+1;return *a;}
const FxNativeDisplayProfile fx_native_display_profile={
 .ram_begin=(uintptr_t)&arena,.ram_end=(uintptr_t)(&arena+1),
 .gui_draw_body=1,.compound_draw=2,.second_compound_draw=3,.row_draw=4,.row_children_offset=0x130,
 .native_list_count=(uintptr_t)count,.native_list_begin=(uintptr_t)begin,.native_list_next=(uintptr_t)next
};
int main(void){
 for(unsigned trial=0;trial<900;trial++){
  memset(&arena,0,sizeof arena);memset(&disp,0,sizeof disp);
  mk(0,1,2,0xc8);mk(1,2,2,0xd8);mk(2,4,3,0x130);mk(3,3,1,0xd8);mk(4,9,0,0);mk(5,9,0,0);mk(6,9,0,0);mk(7,9,0,0);
  set(0,0,1,0);set(0,1,2,0);set(1,0,3,1);set(1,1,4,1);set(3,0,5,1);set(2,0,4,0);set(2,1,6,0);set(2,2,7,0);
  unsigned exp[]={0,1,3,5,4,2,6,7};describe(&disp,ob(0),0);assert(disp.original_object_count==8);
  for(unsigned i=0;i<8;i++){assert(disp.original_objects[i][0]==(uintptr_t)ob(exp[i]));assert(disp.original_objects[i][1]==0x12340000u+exp[i]);}
  unsigned budget=1024;invalidate(ob(0),0,&budget);assert(budget==1015);for(unsigned i=0;i<8;i++)assert(arena.objects[i][0x3c]==1);
  memset(&arena,0,sizeof arena);memset(&disp,0,sizeof disp);
  // Legal native rows with many children: description de-duplicates and caps while actual invalidate has separate budget.
  unsigned fanout=65+trial%192;mk(0,4,fanout,0x130);
  for(unsigned i=1;i<=fanout;i++){mk(i,9,0,0);set(0,i-1,i,0);}
  describe(&disp,ob(0),0);assert(disp.original_object_count==64);
  for(unsigned i=0;i<64;i++)assert(disp.original_objects[i][0]==(uintptr_t)ob(i));
  budget=1024;invalidate(ob(0),0,&budget);assert(budget==1023-fanout);
  for(unsigned i=0;i<=fanout;i++)assert(arena.objects[i][0x3c]==1);
 }
 printf("PASS 900 shared-descendant mixed class graphs plus 900 capacity-saturating native row graphs: snapshot dedup/order, actual invalidation every node and distinct budget\n");
}
