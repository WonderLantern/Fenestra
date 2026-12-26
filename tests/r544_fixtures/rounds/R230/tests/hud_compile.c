#include "fenestra_hud.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
static FxHudDocument d;
static FxSceneCommand cmd[512];
static uint8_t data[1024];
static void rect(unsigned i,unsigned x,unsigned y,unsigned w,unsigned h,unsigned rgb){assert(cmd[i].kind==FX_SCENE_RECT&&cmd[i].x==x&&cmd[i].y==y&&cmd[i].glyph==w&&cmd[i].scale==h&&cmd[i].rgb==rgb);}
static void valid(unsigned n,unsigned bytes){FxScene s={.width=d.width,.height=d.height,.capacity=512,.count=n,.commands=cmd,.data=data,.data_bytes=bytes,.data_capacity=sizeof data};assert(fx_scene_validate(&s)==FX_OK);}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned i=0;i<1000;i++){
  unsigned n=0,bytes=0,kind=1+i%6;
  assert(fx_hud_init(&d,320,240)==FX_OK);fx_hud_set_background(&d,0,0);
  FxHudWidget w={.id=1,.kind=kind,.layer=1,.x=10,.y=20,.w=120,.h=100,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED|FX_HUD_FLAG_ENABLED|FX_HUD_FLAG_FOCUSABLE,.fg_rgb=0x112233,.bg_rgb=0x223344,.focus_rgb=0x334455,.scale=1};
  if(kind==FX_HUD_BAR){w.value=(i+seed)%101;w.peak_value=1+(i*5+seed)%100;w.max_value=100;if(i&1)w.flags|=FX_HUD_FLAG_VERTICAL;}
  if(kind==FX_HUD_HISTOGRAM){w.max_value=24;for(unsigned j=0;j<24;j++)w.bins[j]=1+(i+j+seed)%255;}
  if(kind==FX_HUD_IMAGE){FxSceneImage im={1,1,4,FX_SCENE_RGBA8,sizeof(FxSceneImage),0};memcpy(data,&im,sizeof im);memset(data+sizeof im,255,4);bytes=sizeof(im)+4;w.x=300;w.y=230;w.value=0;}
  if(kind==FX_HUD_LABEL||kind==FX_HUD_BUTTON)strcpy(w.label,i%2?"你好é🎞":"abc");
  assert(fx_hud_upsert(&d,&w)==FX_OK);unsigned initial=bytes;
  assert(fx_hud_compile_ex(&d,cmd,512,&n,data,sizeof data,&bytes)==FX_OK&&n>=2&&cmd[0].kind==FX_SCENE_CLEAR&&cmd[0].scale==FX_SCENE_CLEAR_TRANSPARENT);
  valid(n,bytes);
  if(kind==FX_HUD_RECT){assert(n==2);rect(1,10,20,120,100,w.bg_rgb);}
  if(kind==FX_HUD_BAR){rect(1,10,20,120,100,w.bg_rgb);unsigned k=2;
   if(w.flags&FX_HUD_FLAG_VERTICAL){unsigned h=w.h*w.value/100;if(h)rect(k++,10,20+w.h-h,w.w,h,w.fg_rgb);unsigned ph=w.h*w.peak_value/100;unsigned y=ph?20+w.h-ph:20+w.h-2;if(y+2>20+w.h)y=20+w.h-2;rect(k++,10,y,w.w,2,w.focus_rgb);}
   else {unsigned a=w.w*w.value/100;if(a)rect(k++,10,20,a,w.h,w.fg_rgb);unsigned pw=w.w*w.peak_value/100;unsigned x=pw?10+pw-1:10;if(x+2>130)x=128;rect(k++,x,20,2,w.h,w.focus_rgb);}assert(k==n);
  }
  if(kind==FX_HUD_HISTOGRAM){rect(1,10,20,120,100,w.bg_rgb);unsigned k=2;for(unsigned j=0;j<24;j++){unsigned h=100*w.bins[j]/255;if(h)rect(k++,10+5*j,120-h,5,h,w.fg_rgb);}assert(k==n);}
  if(kind==FX_HUD_IMAGE)assert(n==2&&cmd[1].kind==FX_SCENE_IMAGE&&cmd[1].x==300&&cmd[1].y==230&&cmd[1].glyph==20&&cmd[1].scale==10);
  if(kind==FX_HUD_LABEL||kind==FX_HUD_BUTTON){
   unsigned seen=0;for(unsigned j=1;j<n;j++)if(cmd[j].kind==FX_SCENE_TEXT_UTF8){FxSceneText t;memcpy(&t,data+cmd[j].rgb,sizeof t);assert(t.text_bytes==strlen(w.label)&&!memcmp(data+t.text_offset,w.label,t.text_bytes)&&t.color_rgb==w.fg_rgb&&t.font_px==7);seen++;}
   assert(seen==(i%2));if(i%2){unsigned sz=initial,count=999;assert(fx_hud_compile_ex(&d,cmd,512,&count,data,initial+1,&sz)==FX_BOUNDS&&sz==initial&&count==999);}
  }
  for(unsigned cap=0;cap<n;cap++){unsigned sz=initial,count=777;assert(fx_hud_compile_ex(&d,cmd,cap,&count,data,sizeof data,&sz)==FX_BOUNDS&&sz==initial&&count==777);}
 }
 printf("seed=%u 1000 independent HUD compile geometry/UTF8/capacity oracle cases pass\n",seed);
}
