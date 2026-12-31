#include "fenestra_native_display.h"
#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static _Alignas(8) uint8_t arena[8192];static void *surface=arena+512,*view_a=arena+1024,*view_b=arena+2048,*view_ptr;
static FxHookRegistry hooks;
FxHookRegistry *fx_native_hooks(void){return &hooks;}
static FxSceneLayerRegistry scene_layers;
FxSceneLayerRegistry *fx_core_scene_layers(void){return &scene_layers;}
static unsigned gui,visible,enabled,initializations,submissions,clears,fail_rem,fail_ins,evictions;
static void *list[8];static unsigned count;
static uint32_t dim(void*p){assert(gui&&p);return 640|(480u<<16);}
static void lock_(void*p){(void)p;assert(!gui);gui=1;}
static void unlock_(void*p){(void)p;assert(gui);gui=0;}
static void *page(void){return NULL;}
static uint32_t vid(void*p){assert(p==view_a||p==view_b);return 55;}
static uint32_t vst(void*p){assert(p==view_a||p==view_b);return 1;}
static void*global(void*p,uint32_t index){assert(!p&&index==2&&gui);return surface;}
static uint32_t dev(void){return 3;}
static uint32_t target(uint32_t i){assert(i==2);return 7;}
static uint32_t rect(uint32_t a,uint32_t b,uint32_t c,void*out){assert(a==3&&b==1&&c==7);uint16_t r[4]={10,20,630,460};memcpy(out,r,sizeof r);return 1;}
static void bind(void*p){assert(gui&&p);}
static void base(void*p){assert(gui&&p);}
static uint32_t render(void*s,void*a,void*b){assert(gui&&s==surface&&!a&&!b);for(unsigned i=0;i<count;i++){uint8_t*p=list[i];if(p[0x3c]){uint32_t(*draw)(void*,void*)=(void*)*(uintptr_t*)(p+0x48);assert(draw);p[0x3c]=0;if(!draw(p,0))return 0;}}return 1;}
static void surface_init(void*s,const void*desc){assert(gui&&s==surface);const uint8_t*d=desc;assert(*(uint32_t*)d==0x7fdf&&*(uint32_t*)(d+0x70)==3&&*(uint32_t*)(d+0x78)==7);*(uintptr_t*)((uint8_t*)s+0xb0)=(uintptr_t)render;memcpy((uint8_t*)s+0x108,d+0x70,12);initializations++;}
static uint32_t ins(void*s,void*p){assert(gui&&s==surface&&count<8);if(fail_ins){fail_ins--;return 0;}for(unsigned i=0;i<count;i++)assert(list[i]!=p);list[count++]=p;return 1;}
static uint32_t rem(void*s,void*p){assert(gui&&s==surface);if(fail_rem){fail_rem--;return 0;}for(unsigned i=0;i<count;i++)if(list[i]==p){memmove(list+i,list+i+1,(--count-i)*sizeof(void*));return 1;}return 0;}
static void *find(uint32_t id,void*s){assert(gui&&s==surface);for(unsigned i=0;i<count;i++)if(*(uint32_t*)list[i]==id)return list[i];return NULL;}
static uint32_t getvis(void*s){assert(s==surface&&gui);return visible;}
static void setvis(void*s,uint32_t v){assert(s==surface&&gui);visible=v;}
static uint32_t geten(uint32_t a,uint32_t b,uint32_t c){assert(a==3&&b==1&&c==7&&gui);return enabled;}
static void seten(uint32_t a,uint32_t b,uint32_t c,uint32_t e){assert(a==3&&b==1&&c==7&&gui);enabled=e;}
static uint32_t list_count(void*p){(void)p;return 0;}
static void *list_begin(void*p){(void)p;return 0;}
static void *list_next(void*p,void**q){(void)p;(void)q;return 0;}
static void sub(void*p,uint32_t a,uint32_t b){assert(!gui&&p==(void*)1&&a==3&&b==7);submissions++;}
static void paint(const uint16_t*r,const uint32_t*s,const void*b,void*x){(void)r;(void)s;(void)b;(void)x;assert(gui);clears++;}
static unsigned native_transparent;static uint32_t submitted_rgb[64],submitted_count;static void trans_clear(const uint16_t*r,const uint32_t*s,void*p){assert(gui&&!p&&r[0]==0&&r[1]==0&&r[2]==1&&r[3]==1&&*s==(640u|(480u<<16)));native_transparent++;}
static unsigned graphics,vg_error,fail_upload,fail_draw,fail_path,fail_backdrop,created,destroyed,uploads,images_drawn,rects_drawn,path_draws,clear_calls,back_get,back_set;
static uint32_t modes[7],old_modes[7],clear_color[4],old_color[4],pathmat[9],imagemat[9],old_path[9],old_image[9],paint_id=77;
static uint32_t keys[7]={0x1131,0x1100,0x1102,0x1104,0x1105,0x1130,0x1170};
static void ga_(void){assert(gui&&!graphics);graphics=1;}
static void gr_(void){assert(gui&&graphics);graphics=0;}
static unsigned ki(uint32_t key){for(unsigned i=0;i<7;i++)if(keys[i]==key)return i;abort();}
static uint32_t geti(uint32_t k){assert(graphics);return modes[ki(k)];}
static void seti(uint32_t k,int32_t v){assert(graphics);modes[ki(k)]=(uint32_t)v;}
static void getfv(uint32_t k,int32_t n,void*out){assert(graphics&&k==0x1121&&n==4);memcpy(out,clear_color,16);}
static void setfv(uint32_t k,int32_t n,const void*in){assert(graphics&&k==0x1121&&n==4);memcpy(clear_color,in,16);}
static void getm(void*out){assert(graphics);memcpy(out,modes[1]==0x1401?imagemat:pathmat,36);}
static void loadm(const void*in){assert(graphics);memcpy(modes[1]==0x1401?imagemat:pathmat,in,36);}
static void rgba(uint32_t rgb,void*out){uint32_t*x=out;for(unsigned i=0;i<4;i++)x[i]=(rgb>>(24-8*i))&255;}
static void clear_(int32_t x,int32_t y,int32_t w,int32_t h){assert(graphics&&!x&&!y&&w==640&&h==480&&!modes[0]);clear_calls++;}
static uint32_t err(void){unsigned e=vg_error;vg_error=0;return e;}
uint32_t fx_native_vg_create_path(uintptr_t p){(void)p;assert(graphics);return fail_path?0:11;}
static uint32_t paint_create(void){assert(graphics);return 12;}
static void path_destroy(uint32_t p){assert(graphics&&p==11);}
static void paint_destroy(uint32_t p){assert(graphics&&p==12);}
static uint32_t getpaint(uint32_t n){assert(graphics&&n==2);return paint_id;}
static void setpaint(uint32_t p,uint32_t n){assert(graphics&&n==2);paint_id=p;}
static void parami(uint32_t p,uint32_t k,int32_t v){assert(graphics&&p==12&&k==0x1a00&&v==0x1b00);}
static void paramfv(uint32_t p,uint32_t k,int32_t n,const void*v){assert(graphics&&p==12&&k==0x1a01&&n==4&&v);const uint32_t*c=v;assert(submitted_count<64);submitted_rgb[submitted_count++]=(c[0]<<16)|(c[1]<<8)|c[2];}
static void append_(uint32_t p,int32_t n,const uint8_t*s,const void*v){assert(graphics&&p==11&&n>0&&n%5==0&&n<=640&&s&&v);rects_drawn+=n/5;}
static void drawpath(uint32_t p,uint32_t n){assert(graphics&&p==11&&n==2);path_draws++;}
static void clearpath(uint32_t p,uint32_t n){assert(graphics&&p==11&&n==0xfff);}
static uint32_t image_create(uint32_t fmt,int32_t w,int32_t h,uint32_t q){assert(graphics&&fmt==193&&w>0&&h>0&&q==1);created++;return 100+created;}
static void image_destroy(uint32_t h){assert(graphics&&h>100);destroyed++;}
static uint8_t *pixelbase;
static void upload(uint32_t h,const void*p,int32_t stride,uint32_t fmt,int32_t x,int32_t y,int32_t w,int32_t hh){assert(graphics&&h>100&&p==pixelbase+8&&stride==-8&&fmt==193&&!x&&!y&&w==2&&hh==2);uploads++;if(fail_upload)vg_error=0x1002;}
static void drawimage(uint32_t h){assert(graphics&&h>100&&modes[1]==0x1401);images_drawn++;if(fail_draw)vg_error=0x1002;}
static void getpixels(uint32_t h,int32_t a,int32_t b,int32_t c,int32_t d,int32_t w,int32_t hh){assert(graphics&&h>100&&!a&&!b&&!c&&!d&&w==640&&hh==480);back_get++;if(fail_backdrop)vg_error=0x1002;}
static void setpixels(int32_t a,int32_t b,uint32_t h,int32_t c,int32_t d,int32_t w,int32_t hh){assert(graphics&&h>100&&!a&&!b&&!c&&!d&&w==640&&hh==480&&!modes[0]);back_set++;if(fail_backdrop)vg_error=0x1002;}
static void state_init(void){for(unsigned i=0;i<7;i++)old_modes[i]=modes[i]=0x30+i;old_modes[1]=modes[1]=0x1402;for(unsigned i=0;i<4;i++)old_color[i]=clear_color[i]=0x80+i;for(unsigned i=0;i<9;i++){old_path[i]=pathmat[i]=0x100+i;old_image[i]=imagemat[i]=0x200+i;}}
static void state_check(void){assert(!graphics&&!gui&&!memcmp(old_modes,modes,sizeof modes)&&!memcmp(old_color,clear_color,sizeof clear_color)&&!memcmp(old_path,pathmat,sizeof pathmat)&&!memcmp(old_image,imagemat,sizeof imagemat)&&paint_id==77);}

const FxNativeDisplayProfile fx_native_display_profile={.ram_begin=(uintptr_t)arena,.ram_end=(uintptr_t)(arena+sizeof arena),.current_view_pointer=(uintptr_t)&view_ptr,.native_view_id=(uintptr_t)vid,.native_view_state=(uintptr_t)vst,.shooting_view_id=55,.native_current_page=(uintptr_t)page,.native_mutex_acquire=(uintptr_t)lock_,.native_mutex_release=(uintptr_t)unlock_,.gui_bind_target=(uintptr_t)bind,.gui_base_initialize=(uintptr_t)base,.gui_target_dimensions=(uintptr_t)dim,.gui_object_insert=(uintptr_t)ins,.gui_object_remove=(uintptr_t)rem,.native_menu_find_row_by_id=(uintptr_t)find,.gui_extended_draw_body=(uintptr_t)render,.native_list_count=(uintptr_t)list_count,.native_list_begin=(uintptr_t)list_begin,.native_list_next=(uintptr_t)list_next,.native_constant_paint_rectangle=(uintptr_t)paint,.native_transparent_clear_rectangle=(uintptr_t)trans_clear,.native_menu_compositor_submit=(uintptr_t)sub,.native_menu_progress=1,.native_global_surface=(uintptr_t)global,.global_surface_index=2,.native_global_target=(uintptr_t)target,.native_graphics_current_device=(uintptr_t)dev,.native_graphics_backing_rectangle=(uintptr_t)rect,.gui_surface_initialize=(uintptr_t)surface_init,.gui_get_visible=(uintptr_t)getvis,.gui_set_visible=(uintptr_t)setvis,.native_graphics_target_enabled=(uintptr_t)geten,.native_graphics_target_enable=(uintptr_t)seten,.native_graphics_acquire=(uintptr_t)ga_,.native_graphics_release=(uintptr_t)gr_,.native_rgba_float_conversion=(uintptr_t)rgba,.vgGeti=(uintptr_t)geti,.vgSeti=(uintptr_t)seti,.vgGetfv=(uintptr_t)getfv,.vgSetfv=(uintptr_t)setfv,.vgGetMatrix=(uintptr_t)getm,.vgLoadMatrix=(uintptr_t)loadm,.vgClear=(uintptr_t)clear_,.vgGetError=(uintptr_t)err,.vgCreatePaint=(uintptr_t)paint_create,.vgDestroyPaint=(uintptr_t)paint_destroy,.vgDestroyPath=(uintptr_t)path_destroy,.vgGetPaint=(uintptr_t)getpaint,.vgSetPaint=(uintptr_t)setpaint,.vgSetParameteri=(uintptr_t)parami,.vgSetParameterfv=(uintptr_t)paramfv,.vgAppendPathData=(uintptr_t)append_,.vgDrawPath=(uintptr_t)drawpath,.vgClearPath=(uintptr_t)clearpath,.vgCreateImage=(uintptr_t)image_create,.vgDestroyImage=(uintptr_t)image_destroy,.vgImageSubData=(uintptr_t)upload,.vgDrawImage=(uintptr_t)drawimage,.vgGetPixels=(uintptr_t)getpixels,.vgSetPixels=(uintptr_t)setpixels};
static FxDemoDraw cmd={.kind=FX_DEMO_CLEAR,.rgb=0};static FxDemoScene scene={.width=1280,.height=800,.count=1,.capacity=FX_DEMO_DRAW_CAPACITY,.commands=&cmd};
static FxNativeDisplay a,b;static _Atomic uint64_t ga=1,gb=1;
static void reset(void){memset(arena,0,sizeof arena);memset(&hooks,0,sizeof hooks);memset(&scene_layers,0,sizeof scene_layers);memset(&a,0,sizeof a);memset(&b,0,sizeof b);a.gate=&ga;b.gate=&gb;a.object_id=0x7fd1;b.object_id=0x7fd2;gui=visible=enabled=initializations=submissions=clears=fail_rem=fail_ins=evictions=count=0;view_ptr=view_a;}
static uint32_t collect(void*c,FxNativeDisplay**out,uint32_t n){assert(gui&&n>=2);if(c){out[0]=&b;out[1]=&a;}else{out[0]=&a;out[1]=&b;}return 2;}
static void evict(void*c,FxNativeDisplay*d){(void)c;assert(gui&&!d->attached);evictions++;}
static FxSceneCommand commands[FX_DEMO_DRAW_CAPACITY];
int main(void){
 reset();state_init();a.exact_colors=1;
 FxDemoScene s={640,480,FX_DEMO_DRAW_CAPACITY,2,commands,0,0,0};
 commands[0]=(FxSceneCommand){FX_SCENE_CLEAR,0,0,0,FX_SCENE_CLEAR_TRANSPARENT,0};commands[1]=(FxSceneCommand){FX_SCENE_RECT,10,20,30,40,0x123456};
 assert(fx_native_display_attach_global(&a,&s)==FX_OK);assert(fx_native_display_present(&a,&s)==FX_OK&&native_transparent==1&&clear_calls==1&&clears==0);state_check();
 a.preserve_backdrop=1;assert(fx_native_display_present(&a,&s)==FX_OK&&native_transparent==1&&clear_calls==1);state_check();fx_native_display_detach(&a);state_check();
 // Legacy quantized painter: special reserved colors plus ordinary green intensity.
 reset();state_init();a.exact_colors=0;submitted_count=0;s.width=1280;s.height=800;s.count=20;
 commands[0]=(FxSceneCommand){FX_SCENE_CLEAR,0,0,0,0,0};
 const uint32_t palette_special[]={0xff6868,0xf0f0f0,0xb8b8b8,0xd5ffe6,0xc1ffe5,0x54af88,0x3e8665};
 uint32_t expected[19];for(unsigned i=0;i<19;i++){uint32_t rgb,paint;if(i<7)rgb=paint=palette_special[i];else{unsigned level=(i-7)*16;rgb=0x221100|(level<<8);rgb=(0x220000|(level<<8)|0x44);paint=(level/14<<16)|(level<<8)|(level/3);}expected[i]=paint;commands[i+1]=(FxSceneCommand){FX_SCENE_GLYPH,100+i*10,100,'A',1,rgb};}
 assert(fx_native_display_attach_global(&a,&s)==FX_OK);
 assert(fx_native_display_present(&a,&s)==FX_OK&&submitted_count==19&&!memcmp(expected,submitted_rgb,sizeof expected));state_check();
 fail_path=1;assert(fx_native_display_present(&a,&s)==FX_IO);state_check();fail_path=0;
 fx_native_display_detach(&a);state_check();
 puts("native transparent nonpreserving/preserving clears and legacy quantized color groups passed");
}
