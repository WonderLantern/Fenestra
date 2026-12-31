#include "fenestra_native_display.h"
#include "fenestra_native_menu.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
typedef struct{FxNativePage pages[64];_Alignas(8) unsigned char objects[128][512];} Arena;
static Arena arena;
static uint32_t draw_order[128],draw_count,dirty_count,paint_count,bind_count;
static unsigned obj_id(void*p){uintptr_t delta=(uintptr_t)p-(uintptr_t)arena.objects;assert(delta<sizeof arena.objects&&delta%512==0);return delta/512;}
static void bind_target(void*p){(void)obj_id(p);bind_count++;}
static uint32_t size(void*p){(void)obj_id(p);return 640u|(480u<<16);}
static void paint(const uint16_t*rect,const uint32_t*s,const void*brush,void*unused){(void)brush;(void)unused;assert(rect[0]==0&&rect[1]==0&&rect[2]==640&&rect[3]==480&&*s==(640u|(480u<<16)));paint_count++;}
static uint32_t dispatch(void*p,void*clip,void*unused){(void)clip;(void)unused;assert(draw_count<128);draw_order[draw_count++]=obj_id(p);return 0;}
static void dirty(void*p,uint32_t v){assert(v==1);(void)obj_id(p);dirty_count++;}
static uint32_t device(uint32_t v){assert(v==2);return 1;}
static void rectangle(uint32_t a,uint32_t b,uint32_t dev,void*p){assert(a==1&&b==1&&dev==1);((uint16_t*)p)[2]=640;((uint16_t*)p)[3]=480;}
static uint32_t empty(const void*p){(void)p;return 0;}
static uint32_t body(void*p,void*q){(void)p;(void)q;assert(!"known leaf must follow dispatch");return 0;}
static uint32_t listcount(void*p){(void)p;assert(!"known leaf must not be interpreted as container");return 0;}
const FxNativeDisplayProfile fx_native_display_profile={
 .ram_begin=(uintptr_t)&arena,.ram_end=(uintptr_t)(&arena+1),.gui_bind_target=(uintptr_t)bind_target,.gui_target_dimensions=(uintptr_t)size,.native_constant_paint_rectangle=(uintptr_t)paint,.native_object_dispatch=(uintptr_t)dispatch,.gui_draw_body=(uintptr_t)body,.compound_draw=1,.second_compound_draw=2,.row_draw=3,.row_children_offset=0x130,.native_list_count=(uintptr_t)listcount
};
static void setup(unsigned n){
 memset(&arena,0,sizeof arena);draw_count=dirty_count=paint_count=bind_count=0;
 for(unsigned i=0;i<n;i++){
  arena.pages[i].previous=i?(uintptr_t)&arena.pages[i-1]:0;
  arena.pages[i].surface=(uintptr_t)arena.objects[2*i];
  arena.pages[i].content=(uintptr_t)arena.objects[2*i+1];
  *(uintptr_t*)(arena.objects[2*i]+0x48)=0x10000;*(uintptr_t*)(arena.objects[2*i+1]+0x48)=0x10000;
 }
}
int main(void){
 unsigned pass=0,repro=0;
 for(unsigned i=0;i<30;i++)for(unsigned n=1;n<=64;n++){
  FxNativeMenuDrawProfile p={.dirty=(uintptr_t)dirty,.dispatch=(uintptr_t)dispatch,.device=(uintptr_t)device,.rectangle=(uintptr_t)rectangle,.empty=(uintptr_t)empty};
  setup(n);assert(fx_native_menu_draw(&p,&arena.pages[n-1])==FX_OK&&draw_count==2*n&&dirty_count==2*n&&!paint_count);
  for(unsigned j=0;j<2*n;j++)assert(draw_order[j]==j);
  setup(n);p.restore=(uintptr_t)fx_native_menu_restore;
  FxResult r=fx_native_menu_draw(&p,&arena.pages[n-1]);
  if(n<=8){assert(r==FX_OK&&paint_count==1&&draw_count==2*n);for(unsigned j=0;j<2*n;j++)assert(draw_order[j]==j&&arena.objects[j][0x3c]==1);pass++;}
  else {assert(r==FX_INTEGRITY&&paint_count==1&&draw_count==0&&!dirty_count);for(unsigned j=0;j<2*n;j++)assert(!arena.objects[j][0x3c]);repro++;}
 }
 printf("REPRO %u acyclic native previous chains (depth 9..64) normal redraw OK but structural redraw clears target then FX_INTEGRITY with zero draws; %u depth1..8 control cases pass. Native deep-ancestry reachability unverified.\n",repro,pass);
}
