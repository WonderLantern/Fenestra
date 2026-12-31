#include "fenestra_hud.h"
#include <stdio.h>
#include <string.h>
#include <assert.h>
static FxHudDocument doc;
static FxSceneCommand commands[512];
static FxHudAction input(unsigned kind,unsigned rev,unsigned x,unsigned y){
 FxHudAction a;FxHudInput i={.kind=kind,.revision=rev,.x=x,.y=y};assert(fx_hud_handle_input(&doc,&i,&a)==FX_OK);return a;
}
int main(void){
 for(unsigned i=0;i<512;i++){
  assert(fx_hud_init(&doc,320,240)==FX_OK);
  unsigned w=2+i%17,h=2+i%13,b=(w<h?w:h)/2+1;
  FxHudWidget thin={.id=1,.kind=FX_HUD_RECT,.layer=0,.x=1,.y=1,.w=w,.h=h,.border_px=b,.fg_rgb=0x112233,.flags=FX_HUD_FLAG_VISIBLE};
  FxHudWidget bar={.id=2,.kind=FX_HUD_BAR,.layer=1,.x=24,.y=8,.w=10,.h=10+i%23,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_VERTICAL,.fg_rgb=0x00ff00,.bg_rgb=0x002200,.focus_rgb=0xff1111,.max_value=10+i%23,.value=4,.peak_value=1};
  FxHudWidget button={.id=3,.kind=FX_HUD_BUTTON,.layer=2,.x=80,.y=80,.w=80,.h=40,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_ENABLED|FX_HUD_FLAG_FOCUSABLE,.label="OK",.scale=1};
  FxHudWidget transparent={.id=4,.kind=FX_HUD_LABEL,.layer=3,.x=80,.y=80,.w=80,.h=40,.flags=FX_HUD_FLAG_VISIBLE,.label="A",.scale=1};
  FxHudWidget offscreen={.id=5,.kind=FX_HUD_RECT,.layer=4,.x=320,.y=100,.w=12,.h=12,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED};
  assert(fx_hud_upsert(&doc,&thin)==FX_OK&&fx_hud_upsert(&doc,&bar)==FX_OK&&fx_hud_upsert(&doc,&button)==FX_OK&&fx_hud_upsert(&doc,&transparent)==FX_OK&&fx_hud_upsert(&doc,&offscreen)==FX_OK);
  assert(input(FX_HUD_INPUT_KEY_NEXT,doc.revision,0,0).widget_id==3);
  unsigned n=0;assert(fx_hud_compile(&doc,commands,512,&n)==FX_OK);
  FxScene scene={.width=320,.height=240,.capacity=512,.commands=commands,.count=n};assert(fx_scene_validate(&scene)==FX_OK);
  unsigned border=0,peak=0;
  for(unsigned j=0;j<n;j++){FxSceneCommand c=commands[j];if(c.kind==FX_SCENE_RECT&&c.rgb==thin.fg_rgb){assert(c.x==thin.x&&c.y==thin.y&&c.glyph==w&&c.scale==h);border++;}if(c.kind==FX_SCENE_RECT&&c.rgb==bar.focus_rgb){assert(c.x==bar.x&&c.y==bar.y+bar.h-2&&c.scale==2&&c.glyph==bar.w);peak++;}}
  assert(border==1&&peak==1);
  unsigned rev=doc.revision;assert(input(FX_HUD_INPUT_TOUCH_DOWN,rev,90,90).widget_id==3&&doc.pressed_id==3);
  // Visual-only telemetry changes preserve gesture layout generation.
  bar.value=5;assert(fx_hud_upsert(&doc,&bar)==FX_OK);
  assert(input(FX_HUD_INPUT_TOUCH_CANCEL,rev,90,90).kind==FX_HUD_ACTION_NONE&&!doc.pressed_id);
  rev=doc.revision;assert(input(FX_HUD_INPUT_TOUCH_DOWN,rev,90,90).widget_id==3);
  unsigned before=doc.revision;assert(input(FX_HUD_INPUT_TOUCH_DOWN,before,200,200).kind==FX_HUD_ACTION_NONE&&!doc.pressed_id&&doc.revision==before+1);
  assert(fx_hud_set_visible(&doc,3,0)==FX_OK);
  assert(input(FX_HUD_INPUT_TOUCH_DOWN,doc.revision,90,90).kind==FX_HUD_ACTION_NONE);
  assert(fx_hud_set_visible(&doc,3,1)==FX_OK);
  assert(input(FX_HUD_INPUT_TOUCH_DOWN,doc.revision,90,90).widget_id==3);
  assert(input(FX_HUD_INPUT_TOUCH_UP,doc.revision,90,90).kind==FX_HUD_ACTION_ACTIVATE);
  assert(fx_hud_remove(&doc,2)==FX_OK&&doc.count==4&&doc.widgets[1].id==3&&doc.widgets[2].id==4&&doc.widgets[3].id==5);
 }
 printf("PASS 512 HUD clipped/transparent layer, saturated borders, peak clamp, gesture cancel/outside replacement, hide/show and middle removal cases\n");
}
