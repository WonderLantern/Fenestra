#include "fenestra_hud.h"
#include <stdio.h>
#include <string.h>
#include <assert.h>
static FxHudDocument doc;static FxSceneCommand commands[128];static uint8_t data[512];
int main(void){
 const char *labels[]={"A\xe4\xb8\xad""B","a\xc3\xa9""z","L\xf0\x9f\x98\x80""R","X\xe6\x96\x87""Y"};
 const char *ascii[]={"AB","az","LR","XY"};
 for(unsigned i=0;i<128;i++){
  assert(fx_hud_init(&doc,320,240)==FX_OK);
  unsigned scale=1+i%3;FxHudWidget w={.id=1,.kind=FX_HUD_LABEL,.layer=1,.x=10,.y=10,.w=220,.h=40,.scale=scale,.flags=FX_HUD_FLAG_VISIBLE,.fg_rgb=0x223344};
  strcpy(w.label,labels[i%4]);assert(fx_hud_upsert(&doc,&w)==FX_OK);
  unsigned n=0;assert(fx_hud_compile(&doc,commands,128,&n)==FX_OK&&n==3);
  assert(commands[0].kind==FX_SCENE_CLEAR);
  for(unsigned j=0;j<2;j++)assert(commands[j+1].kind==FX_SCENE_GLYPH&&commands[j+1].glyph==(uint8_t)ascii[i%4][j]);
  FxScene scene={.width=320,.height=240,.capacity=128,.commands=commands,.count=n};assert(fx_scene_validate(&scene)==FX_OK);
  unsigned used=0;assert(fx_hud_compile_ex(&doc,commands,128,&n,data,sizeof data,&used)==FX_OK&&n==2&&commands[1].kind==FX_SCENE_TEXT_UTF8);
  FxSceneText td;memcpy(&td,data+commands[1].rgb,sizeof td);assert(td.text_bytes==strlen(w.label)&&!memcmp(data+td.text_offset,w.label,td.text_bytes));
  scene.count=n;scene.data=data;scene.data_capacity=sizeof data;scene.data_bytes=used;assert(fx_scene_validate(&scene)==FX_OK);
 }
 printf("PASS 128 documented optional HUD legacy ASCII vs extended Unicode output controls, exact preserved UTF-8 in extended mode\n");
}
