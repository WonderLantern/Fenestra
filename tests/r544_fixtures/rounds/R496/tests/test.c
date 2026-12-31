#include "fenestra_native_display.h"
#include "fenestra_hooks.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static _Alignas(8) uint8_t arena[8192];static void *surface=arena+512,*view_a=arena+1024,*view_b=arena+2048,*view_ptr;
static FxHookRegistry hooks;static unsigned use_registry=1;
FxHookRegistry *fx_native_hooks(void){return use_registry?&hooks:NULL;}
static unsigned gui,visible,enabled,initializations,submissions,clears,fail_rem,fail_ins,evictions;
static void *list[8];static unsigned count,dimension_mode,rectangle_mode,duplicate;
static uint32_t dim(void*p){assert(gui&&p);if(dimension_mode==1)return 0;if(dimension_mode==2)return 9000|(480u<<16);return 640|(480u<<16);}
static void lock_(void*p){(void)p;assert(!gui);gui=1;}
static void unlock_(void*p){(void)p;assert(gui);gui=0;}
static void *menu_page;static void *page(void){return menu_page;}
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
static uint32_t list_count(void*p){(void)p;return 0;}
static void *list_begin(void*p){(void)p;return 0;}
static void *list_next(void*p,void**q){(void)p;(void)q;return 0;}
static void sub(void*p,uint32_t a,uint32_t b){assert(!gui&&p==(void*)1&&a==3&&b==7);submissions++;}
static unsigned transparent_calls,global_mode;
static void transparent(const uint16_t*r,const uint32_t*s,void*x){
 assert(gui&&!x&&r[0]==0&&r[1]==0&&*s==(640u|(480u<<16)));
 assert(r[2]==(global_mode?1u:640u)&&r[3]==(global_mode?1u:480u));transparent_calls++;
}
static void paint(const uint16_t*r,const uint32_t*s,const void*b,void*x){(void)r;(void)s;(void)b;(void)x;assert(gui);clears++;}
uint32_t fx_native_vg_create_path(uintptr_t p){(void)p;return 0;}
static unsigned graphics,destroyed,seen[3];
static void acquire_graphics(void){assert(gui&&!graphics);graphics=1;}
static void release_graphics(void){assert(gui&&graphics);graphics=0;}
static void destroy(uint32_t handle){assert(gui&&graphics&&handle>=101&&handle<=102);assert(!seen[handle-100]);seen[handle-100]=1;destroyed++;}
const FxNativeDisplayProfile fx_native_display_profile={.ram_begin=(uintptr_t)arena,.ram_end=(uintptr_t)(arena+sizeof arena),.current_view_pointer=(uintptr_t)&view_ptr,.native_view_id=(uintptr_t)vid,.native_view_state=(uintptr_t)vst,.shooting_view_id=55,.native_current_page=(uintptr_t)page,.native_mutex_acquire=(uintptr_t)lock_,.native_mutex_release=(uintptr_t)unlock_,.gui_bind_target=(uintptr_t)bind,.gui_base_initialize=(uintptr_t)base,.gui_target_dimensions=(uintptr_t)dim,.gui_object_insert=(uintptr_t)ins,.gui_object_remove=(uintptr_t)rem,.native_menu_find_row_by_id=(uintptr_t)find,.gui_extended_draw_body=(uintptr_t)render,.native_list_count=(uintptr_t)list_count,.native_list_begin=(uintptr_t)list_begin,.native_list_next=(uintptr_t)list_next,.native_constant_paint_rectangle=(uintptr_t)paint,.native_transparent_clear_rectangle=(uintptr_t)transparent,.native_menu_compositor_submit=(uintptr_t)sub,.native_menu_progress=1,.native_global_surface=(uintptr_t)global,.global_surface_index=2,.native_global_target=(uintptr_t)target,.native_graphics_current_device=(uintptr_t)dev,.native_graphics_acquire=(uintptr_t)acquire_graphics,.native_graphics_release=(uintptr_t)release_graphics,.vgDestroyImage=(uintptr_t)destroy,.native_graphics_backing_rectangle=(uintptr_t)rect,.gui_surface_initialize=(uintptr_t)surface_init,.gui_get_visible=(uintptr_t)getvis,.gui_set_visible=(uintptr_t)setvis,.native_graphics_target_enabled=(uintptr_t)geten,.native_graphics_target_enable=(uintptr_t)seten};
static FxDemoDraw cmd={.kind=FX_DEMO_CLEAR,.rgb=0};static FxDemoScene scene={.width=1280,.height=800,.count=1,.capacity=FX_DEMO_DRAW_CAPACITY,.commands=&cmd};
static FxNativeDisplay a,b;static _Atomic uint64_t ga=1,gb=1;
static void reset(void){memset(arena,0,sizeof arena);memset(&hooks,0,sizeof hooks);memset(&a,0,sizeof a);memset(&b,0,sizeof b);a.gate=&ga;b.gate=&gb;a.object_id=0x7fd1;b.object_id=0x7fd2;gui=visible=enabled=initializations=submissions=clears=fail_rem=fail_ins=evictions=count=0;view_ptr=view_a;}
static uint32_t collect(void*c,FxNativeDisplay**out,uint32_t n){assert(gui&&n>=2);if(c){out[0]=&b;out[1]=&a;}else{out[0]=&a;out[1]=&b;}return 2;}
static void evict(void*c,FxNativeDisplay*d){(void)c;assert(gui&&!d->attached);evictions++;}

static uint32_t single(void*ctx,FxNativeDisplay**out,uint32_t n){(void)ctx;assert(gui&&n>=1);out[0]=&a;return 1;}
int main(void){
 unsigned checks=0;
 for(unsigned trial=0;trial<256;trial++){
  reset();use_registry=1;dimension_mode=rectangle_mode=duplicate=0;transparent_calls=0;global_mode=0;
  menu_page=arena;*(void**)((char*)menu_page+32)=surface;
  assert(fx_native_display_attach(&a,menu_page,&scene)==FX_OK);
  fx_native_display_detach(&a);
  assert(transparent_calls==1&&!gui&&!count&&!a.attached);checks++;
  reset();use_registry=1;dimension_mode=rectangle_mode=duplicate=0;transparent_calls=0;global_mode=1;menu_page=NULL;
  visible=trial%2;enabled=(trial/2)%2;unsigned v=visible,e=enabled;
  assert(fx_native_display_attach_global(&a,&scene)==FX_OK&&a.attached&&count==1);
  fail_ins=1;
  assert(fx_native_display_sync_global_order(single,evict,NULL)==FX_IO);
  assert(transparent_calls==1&&evictions==1&&!gui&&!count&&!a.attached&&visible==v&&enabled==e);checks++;
  /* The next ordinary attachment must remain usable. */
  assert(fx_native_display_attach_global(&a,&scene)==FX_OK);fx_native_display_detach(&a);
  assert(!gui&&!count&&!a.attached&&visible==v&&enabled==e);
 }
 printf("PASS %u ordinary per-page transparent detach and global display insertion refusal/recovery cases\n",checks);
}
