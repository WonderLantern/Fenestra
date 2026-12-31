#include "fenestra_hud.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxHudDocument doc,copy;
static FxSceneCommand good[1024],out[1024];
static unsigned char data[512],outdata[512];
int main(void){
 unsigned trials=0;
 for(unsigned seed=0;seed<128;seed++){
  assert(fx_hud_init(&doc,800,600)==FX_OK);
  fx_hud_set_background(&doc,seed&1,0x123456);
  FxHudWidget w={.id=1,.kind=FX_HUD_RECT,.layer=0,.x=10,.y=10,.w=40,.h=20,.border_px=1,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED,.fg_rgb=0xaa5522,.bg_rgb=0x112233};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=2,.kind=FX_HUD_LABEL,.layer=1,.x=60,.y=20,.w=100,.h=20,.scale=2,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED,.label="\xe4\xb8\xad\xe6\x96\x87"};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=3,.kind=FX_HUD_BAR,.layer=2,.x=10,.y=80,.w=40,.h=70,.border_px=1,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_VERTICAL,.value=37,.max_value=100,.peak_value=1,.fg_rgb=0xabcdef,.bg_rgb=0xfedcba,.focus_rgb=0x123456};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=4,.kind=FX_HUD_BAR,.layer=3,.x=55,.y=170,.w=70,.h=40,.border_px=1,.flags=FX_HUD_FLAG_VISIBLE,.value=37,.max_value=100,.peak_value=100,.fg_rgb=0x111111,.bg_rgb=0x222222,.focus_rgb=0x333333};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=5,.kind=FX_HUD_HISTOGRAM,.layer=4,.x=135,.y=220,.w=128,.h=80,.border_px=1,.max_value=64,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED,.fg_rgb=0x123123,.bg_rgb=0x212121,.focus_rgb=0xffffff};
  for(unsigned i=0;i<64;i++)w.bins[i]=64+(seed+i)%192;
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=6,.kind=FX_HUD_IMAGE,.layer=5,.x=300,.y=310,.w=20,.h=20,.value=0,.flags=FX_HUD_FLAG_VISIBLE};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  w=(FxHudWidget){.id=7,.kind=FX_HUD_BUTTON,.layer=6,.x=350,.y=350,.w=150,.h=30,.border_px=1,.scale=1,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_ENABLED|FX_HUD_FLAG_FOCUSABLE,.label="OK"};
  assert(fx_hud_upsert(&doc,&w)==FX_OK);
  assert(fx_hud_set_focus(&doc,7)==FX_OK);
  copy=doc;
  memset(data,0,512);
  FxSceneImage img={1,1,4,FX_SCENE_RGBA8,24,0};
  memcpy(data,&img,sizeof img);memset(data+24,255,4);
  unsigned n=0,bytes=28;
  assert(fx_hud_compile_ex(&doc,good,1024,&n,data,512,&bytes)==FX_OK);
  // CLEAR + 5 RECT + 2 LABEL + 7 VBAR + 7 HBAR + 69 HIST + 1 IMAGE + 7 BUTTON.
  assert(n==99&&bytes==50);
  assert(good[0].kind==FX_SCENE_CLEAR);
  assert(good[7].kind==FX_SCENE_TEXT_UTF8&&good[7].rgb==28);
  assert(good[9].x==10&&good[9].y==125&&good[9].glyph==40&&good[9].scale==25);
  assert(good[10].x==10&&good[10].y==148&&good[10].scale==2);
  assert(good[16].x==55&&good[16].glyph==25);
  assert(good[17].x==123&&good[17].glyph==2);
  assert(!memcmp(&doc,&copy,sizeof doc));
  for(unsigned cap=0;cap<n;cap++){
   memset(out,0x5a,sizeof out);memset(outdata,0,sizeof outdata);memcpy(outdata,data,28);
   unsigned got=0xabcd,used=28;
   assert(fx_hud_compile_ex(&doc,out,cap,&got,outdata,512,&used)==FX_BOUNDS);
   assert(got==0xabcd&&used==28&&!memcmp(&doc,&copy,sizeof doc));
   unsigned char sentinel[sizeof(FxSceneCommand)];memset(sentinel,0x5a,sizeof sentinel);
   for(unsigned i=cap;i<n+1;i++)assert(!memcmp(&out[i],sentinel,sizeof sentinel));
   assert(fx_hud_compile_ex(&doc,out,n,&got,outdata,bytes,&used)==FX_OK&&got==n&&used==bytes);
   assert(!memcmp(out,good,n*sizeof(*out))&&!memcmp(outdata,data,bytes));trials++;
  }
  for(unsigned cap=28;cap<bytes;cap++){
   unsigned got=0xabcd,used=28;memcpy(outdata,data,28);memset(outdata+28,0x5a,512-28);
   assert(fx_hud_compile_ex(&doc,out,n,&got,outdata,cap,&used)==FX_BOUNDS&&got==0xabcd&&used==28);
   for(unsigned i=cap;i<512;i++)assert(outdata[i]==0x5a);
   trials++;
  }
 }
 printf("PASS %u legal HUD output-capacity fail/retry cases across 128 full mixed-widget layouts\n",trials);
}
