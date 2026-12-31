#include "fenestra_native_display.h"
#include "fenestra_hooks.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static _Alignas(8) uint8_t arena[32768];static void *surface=arena+512,*view_a=arena+1024,*view_b=arena+2048,*view_ptr;
static FxHookRegistry hooks;static unsigned use_registry=1;
FxHookRegistry *fx_native_hooks(void){return use_registry?&hooks:NULL;}
static unsigned gui,visible,enabled,initializations,submissions,clears,fail_rem,fail_ins,evictions;
static void *list[8];static unsigned count,dimension_mode,rectangle_mode,duplicate;
static uint32_t dim(void*p){assert(gui&&p);if(dimension_mode==1)return 0;if(dimension_mode==2)return 9000|(480u<<16);return 640|(480u<<16);}
static void lock_(void*p){(void)p;assert(!gui);gui=1;}
static void unlock_(void*p){(void)p;assert(gui);gui=0;}
static void *menu_page=arena;static void *page(void){return menu_page;}
static uint32_t vid(void*p){assert(p==view_a||p==view_b);return 55;}
static uint32_t vst(void*p){assert(p==view_a||p==view_b);return 1;}
static void*global(void*p,uint32_t index){assert(!p&&index==2&&gui);return surface;}
static uint32_t dev(void){return 3;}
static uint32_t target(uint32_t i){assert(i==2);return 7;}
static uint32_t rect(uint32_t a,uint32_t b,uint32_t c,void*out){assert(a==3&&b==1&&c==7);uint16_t r[4]={10,20,630,460};if(rectangle_mode==1)return 0;if(rectangle_mode==2)r[2]=5;if(rectangle_mode==3)r[2]=650;memcpy(out,r,sizeof r);return 1;}
static void bind(void*p){assert(gui&&p);}
static void base(void*p){assert(gui&&p);}
static uint32_t render(void*s,void*a,void*b){assert(gui&&s==surface&&!a&&!b);return 1;}
static void surface_init(void*s,const void*desc){assert(gui&&s==surface);const uint8_t*d=desc;assert(*(uint32_t*)d==0x7fdf&&*(uint32_t*)(d+0x70)==3&&*(uint32_t*)(d+0x78)==7);*(uintptr_t*)((uint8_t*)s+0xb0)=(uintptr_t)render;memcpy((uint8_t*)s+0x108,d+0x70,12);initializations++;}
static uint32_t ins(void*s,void*p){assert(gui&&s==surface&&count<8);if(fail_ins){fail_ins--;return 0;}for(unsigned i=0;i<count;i++)assert(list[i]!=p);list[count++]=p;return 1;}
static uint32_t rem(void*s,void*p){assert(gui&&s==surface);if(fail_rem){fail_rem--;return 0;}for(unsigned i=0;i<count;i++)if(list[i]==p){memmove(list+i,list+i+1,(--count-i)*sizeof(void*));return 1;}return 0;}
static void *find(uint32_t id,void*s){assert(gui&&s==surface);if(duplicate)return arena+3072;for(unsigned i=0;i<count;i++)if(*(uint32_t*)list[i]==id)return list[i];return NULL;}
static uint32_t getvis(void*s){assert(s==surface&&gui);return visible;}
static void setvis(void*s,uint32_t v){assert(s==surface&&gui);visible=v;}
static uint32_t geten(uint32_t a,uint32_t b,uint32_t c){assert(a==3&&b==1&&c==7&&gui);return enabled;}
static void seten(uint32_t a,uint32_t b,uint32_t c,uint32_t e){assert(a==3&&b==1&&c==7&&gui);enabled=e;}

static void *row_obj[8],*leaf_obj[8][3];static unsigned nrows,leaves[8],dispatched;
static uint32_t body_cb(void*p,void*q){(void)p;(void)q;return 1;}
static uint32_t row_cb(void*p,void*q){(void)p;(void)q;return 1;}
static uint32_t leaf_cb(void*p,void*q){(void)p;(void)q;return 1;}
static uint32_t compound_cb(void*p,void*q){(void)p;(void)q;return 1;}
static uint32_t dispatch(void*p,void*a,void*b){assert(gui&&p==surface&&!a&&!b);dispatched++;return 1;}
static uint32_t list_count(void*p){if(p==(char*)surface+0xc8)return nrows;for(unsigned i=0;i<nrows;i++)if(p==(char*)row_obj[i]+0xd0)return leaves[i];return 0;}
static void *list_begin(void*p){(void)p;return (void*)0;}
static void *list_next(void*p,void**q){
 unsigned i=(unsigned)(uintptr_t)*q;*q=(void*)(uintptr_t)(i+1);
 if(p==(char*)surface+0xc8){assert(i<nrows);return row_obj[i];}
 for(unsigned j=0;j<nrows;j++)if(p==(char*)row_obj[j]+0xd0){assert(i<leaves[j]);return leaf_obj[j][i];}
 assert(0);return NULL;
}
static void sub(void*p,uint32_t a,uint32_t b){assert(!gui&&p==(void*)1&&a==3&&b==7);submissions++;}
static void paint(const uint16_t*r,const uint32_t*s,const void*b,void*x){(void)r;(void)s;(void)b;(void)x;assert(gui);clears++;}
uint32_t fx_native_vg_create_path(uintptr_t p){(void)p;return 0;}
static unsigned graphics,destroyed,seen[3];
static void acquire_graphics(void){assert(gui&&!graphics);graphics=1;}
static void release_graphics(void){assert(gui&&graphics);graphics=0;}
static void destroy(uint32_t handle){assert(gui&&graphics&&handle>=101&&handle<=102);assert(!seen[handle-100]);seen[handle-100]=1;destroyed++;}
const FxNativeDisplayProfile fx_native_display_profile={.ram_begin=(uintptr_t)arena,.ram_end=(uintptr_t)(arena+sizeof arena),.current_view_pointer=(uintptr_t)&view_ptr,.native_view_id=(uintptr_t)vid,.native_view_state=(uintptr_t)vst,.shooting_view_id=55,.native_current_page=(uintptr_t)page,.native_mutex_acquire=(uintptr_t)lock_,.native_mutex_release=(uintptr_t)unlock_,.gui_bind_target=(uintptr_t)bind,.gui_base_initialize=(uintptr_t)base,.gui_target_dimensions=(uintptr_t)dim,.gui_object_insert=(uintptr_t)ins,.gui_object_remove=(uintptr_t)rem,.native_menu_find_row_by_id=(uintptr_t)find,.gui_extended_draw_body=(uintptr_t)render,.gui_draw_body=(uintptr_t)body_cb,.row_draw=(uintptr_t)row_cb,.compound_draw=(uintptr_t)compound_cb,.second_compound_draw=(uintptr_t)compound_cb,.row_children_offset=0xd0,.native_object_dispatch=(uintptr_t)dispatch,.native_list_count=(uintptr_t)list_count,.native_list_begin=(uintptr_t)list_begin,.native_list_next=(uintptr_t)list_next,.native_constant_paint_rectangle=(uintptr_t)paint,.native_menu_compositor_submit=(uintptr_t)sub,.native_menu_progress=1,.native_global_surface=(uintptr_t)global,.global_surface_index=2,.native_global_target=(uintptr_t)target,.native_graphics_current_device=(uintptr_t)dev,.native_graphics_acquire=(uintptr_t)acquire_graphics,.native_graphics_release=(uintptr_t)release_graphics,.vgDestroyImage=(uintptr_t)destroy,.native_graphics_backing_rectangle=(uintptr_t)rect,.gui_surface_initialize=(uintptr_t)surface_init,.gui_get_visible=(uintptr_t)getvis,.gui_set_visible=(uintptr_t)setvis,.native_graphics_target_enabled=(uintptr_t)geten,.native_graphics_target_enable=(uintptr_t)seten};
static FxDemoDraw cmd={.kind=FX_DEMO_CLEAR,.rgb=0};static FxDemoScene scene={.width=1280,.height=800,.count=1,.capacity=FX_DEMO_DRAW_CAPACITY,.commands=&cmd};
static FxNativeDisplay a,b;static _Atomic uint64_t ga=1,gb=1;
static void reset(void){memset(arena,0,sizeof arena);memset(&hooks,0,sizeof hooks);memset(&a,0,sizeof a);memset(&b,0,sizeof b);a.gate=&ga;b.gate=&gb;a.object_id=0x7fd1;b.object_id=0x7fd2;gui=visible=enabled=initializations=submissions=clears=fail_rem=fail_ins=evictions=count=0;view_ptr=view_a;}
static uint32_t collect(void*c,FxNativeDisplay**out,uint32_t n){assert(gui&&n>=2);if(c){out[0]=&b;out[1]=&a;}else{out[0]=&a;out[1]=&b;}return 2;}
static void evict(void*c,FxNativeDisplay*d){(void)c;assert(gui&&!d->attached);evictions++;}

static void set_callback(void*p,uintptr_t f){*(uintptr_t*)((char*)p+0x48)=f;}
int main(void){
 unsigned checks=0;
 for(unsigned trial=0;trial<512;trial++){
  reset();use_registry=0;dimension_mode=rectangle_mode=duplicate=0;dispatched=0;
  nrows=1+trial%8;
  *(void**)((char*)menu_page+32)=surface;
  set_callback(surface,(uintptr_t)body_cb);
  unsigned objects=1+nrows;
  for(unsigned i=0;i<nrows;i++){
   row_obj[i]=arena+4096+i*1024;set_callback(row_obj[i],(uintptr_t)row_cb);leaves[i]=1+(trial+i)%3;
   for(unsigned j=0;j<leaves[i];j++){leaf_obj[i][j]=arena+16384+i*1024+j*320;set_callback(leaf_obj[i][j],(uintptr_t)leaf_cb);objects++;}
  }
  assert(fx_native_display_attach(&a,menu_page,&scene)==FX_OK&&a.attached&&count==1);
  assert(a.original_object_count==objects);
  unsigned at=0;assert(a.original_objects[at++][0]==(uintptr_t)surface);
  for(unsigned i=0;i<nrows;i++){
   assert(a.original_objects[at++][0]==(uintptr_t)row_obj[i]);
   for(unsigned j=0;j<leaves[i];j++)assert(a.original_objects[at++][0]==(uintptr_t)leaf_obj[i][j]);
  }
  fx_native_display_detach(&a);
  assert(!gui&&!a.attached&&!count&&dispatched==1);
  assert(*((uint8_t*)surface+0x3c)==1);
  for(unsigned i=0;i<nrows;i++){
   assert(*((uint8_t*)row_obj[i]+0x3c)==1);
   for(unsigned j=0;j<leaves[i];j++)assert(*((uint8_t*)leaf_obj[i][j]+0x3c)==1);
  }
  checks+=objects;
 }
 printf("PASS 512 ordinary synthetic GUI row/leaf trees, %u expected exact snapshot and dirty restoration object checks\n",checks);
}
