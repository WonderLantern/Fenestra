#include "fenestra_native_font.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static _Alignas(8) unsigned char engine_a[0x108],engine_b[0x108],request[0x28];
static uint16_t owned[8]={65,66,0},stock[8]={67,0};
static uintptr_t root;
static unsigned locks,opens,selects,fail_open,fail_selected;
static uintptr_t slot(uintptr_t e){return *(uintptr_t*)(e+0x100);}
static uintptr_t face(uintptr_t e){return e==(uintptr_t)engine_a?0x12345:0x23456;}
static void lock_(void){locks++;}
static void unlock_(void){assert(locks);locks--;}
static uintptr_t open_(uintptr_t e,uint32_t flag,uintptr_t data,uint32_t bytes){
 assert(locks&&(e==(uintptr_t)engine_a||e==(uintptr_t)engine_b)&&!flag&&data==123&&bytes==10);
 opens++;if(fail_open){fail_open--;return 0;}return face(e);
}
static uint32_t select_(uintptr_t e,uintptr_t f,uint32_t index){
 assert(locks&&index==3&&(e==(uintptr_t)engine_a||e==(uintptr_t)engine_b));
 selects++;
 if(fail_selected){fail_selected--;return 7;}
 *(uintptr_t*)(e+0x100)=f;return 0;
}
static void settext(const uint16_t*p){*(uintptr_t*)(request+0x20)=(uintptr_t)p;}
int main(void){
 unsigned tests=0;
 for(unsigned i=0;i<512;i++){
  FxNativeFont s={0};FxTextRegions r={0};FxTextRegion owned_node={0};
  assert(fx_text_regions_add(&r,&owned_node,owned,sizeof owned)==FX_OK);
  root=(uintptr_t)engine_a;*(uintptr_t*)(engine_a+0x100)=11+i;*(uintptr_t*)(engine_b+0x100)=2222+i;
  uintptr_t orig_a=slot((uintptr_t)engine_a),orig_b=slot((uintptr_t)engine_b);
  opens=selects=locks=0;
  FxNativeFontProfile p={.lock=(uintptr_t)lock_,.unlock=(uintptr_t)unlock_,.engine_root=(uintptr_t)&root,.open_font=(uintptr_t)open_,.select_font=(uintptr_t)select_,.fallback_data=123,.fallback_bytes=10};
  settext(owned);fail_open=1;
  fx_native_font_enter(&s,&p,&r,request);assert(s.error&&!s.face&&!s.active&&slot(root)==orig_a);
  fx_native_font_leave(&s,&p);assert(!locks&&!s.depth&&slot(root)==orig_a);
  // Retry after the real driver reports font-open recovery.
  fx_native_font_enter(&s,&p,&r,request);assert(!s.error&&s.active&&slot(root)==face(root));
  fx_native_font_leave(&s,&p);assert(!s.active&&slot(root)==orig_a);
  // Actual serialized engine replacement; the fallback face must be reopened,
  // never reusing old engine's font face.
  root=(uintptr_t)engine_b;fail_selected=1;
  fx_native_font_enter(&s,&p,&r,request);assert(s.error==7&&!s.active&&slot(root)==orig_b);
  fx_native_font_leave(&s,&p);assert(!locks&&slot(root)==orig_b);
  fx_native_font_enter(&s,&p,&r,request);assert(s.active&&slot(root)==face(root)&&slot((uintptr_t)engine_a)==orig_a);
  fx_native_font_leave(&s,&p);assert(slot(root)==orig_b&&!s.depth&&!locks);
  // Model a root change while an existing recursively-held request resumes.
  // Distinct original engine slots remain paired with their own handles.
  root=(uintptr_t)engine_a;fx_native_font_enter(&s,&p,&r,request);assert(slot(root)==face(root));
  root=(uintptr_t)engine_b;fx_native_font_enter(&s,&p,&r,request);
  assert(slot((uintptr_t)engine_a)==orig_a&&slot(root)==face(root)&&s.depth==2);
  fx_native_font_leave(&s,&p);fx_native_font_leave(&s,&p);
  assert(slot((uintptr_t)engine_a)==orig_a&&slot((uintptr_t)engine_b)==orig_b&&!s.depth&&!locks);
  settext(stock);fx_native_font_enter(&s,&p,&r,request);assert(!s.active&&slot(root)==orig_b);
  fx_native_font_leave(&s,&p);assert(!locks);
  tests++;
 }
 printf("PASS %u actual font-scope recovery and engine-handle replacement cases, transient open/select errors, recursive model; no native hardware claims\n",tests);
}
