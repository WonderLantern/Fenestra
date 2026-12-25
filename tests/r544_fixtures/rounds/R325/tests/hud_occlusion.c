#include "fenestra_hud.h"
#include <assert.h>
#include <stdio.h>
static FxHudDocument doc;
static FxHudAction a;
static FxResult event(unsigned kind,unsigned x,unsigned y){FxHudInput in={.kind=kind,.x=x,.y=y,.delta=1};return fx_hud_handle_input(&doc,&in,&a);}
static void setup(unsigned width,unsigned height,unsigned cut,unsigned kind){
 assert(fx_hud_init(&doc,80,80)==FX_OK);
 FxHudWidget btn={.id=1,.kind=FX_HUD_BUTTON,.layer=1,.x=5,.y=6,.w=width,.h=height,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_ENABLED|FX_HUD_FLAG_FOCUSABLE,.label="OK"};
 assert(fx_hud_upsert(&doc,&btn)==FX_OK);
 FxHudWidget o={.id=2,.kind=FX_HUD_RECT,.layer=2,.x=5,.y=6,.w=width,.h=height,.flags=FX_HUD_FLAG_VISIBLE|FX_HUD_FLAG_FILLED,.bg_rgb=0xffffff};
 if(kind!=0)o.w=cut;
 assert(fx_hud_upsert(&doc,&o)==FX_OK);
 if(kind!=0){o.id=3;o.x=5+cut+(kind==2);o.w=width-cut-(kind==2);o.layer=3;assert(fx_hud_upsert(&doc,&o)==FX_OK);}
}
int main(void){
 unsigned whole=0,split=0,hole=0;
 for(unsigned w=4;w<=33;w++)for(unsigned h=4;h<=33;h++){
   unsigned cut=w/2;
   setup(w,h,cut,0);
   for(unsigned y=6;y<6+h;y++)for(unsigned x=5;x<5+w;x++){assert(event(FX_HUD_INPUT_TOUCH_DOWN,x,y)==FX_OK&&!a.widget_id);}
   assert(fx_hud_set_focus(&doc,1)==FX_STATE);
   assert(event(FX_HUD_INPUT_KEY_NEXT,0,0)==FX_OK&&!a.widget_id);
   whole++;
   setup(w,h,cut,1);
   for(unsigned y=6;y<6+h;y++)for(unsigned x=5;x<5+w;x++){assert(event(FX_HUD_INPUT_TOUCH_DOWN,x,y)==FX_OK&&!a.widget_id);}
   FxResult r=fx_hud_set_focus(&doc,1);
   assert(r==FX_OK&&doc.focused_id==1); // observed contradiction, not expected contract
   assert(event(FX_HUD_INPUT_KEY_ACTIVATE,0,0)==FX_OK&&a.kind==FX_HUD_ACTION_ACTIVATE&&a.widget_id==1);
   assert(event(FX_HUD_INPUT_DIAL_STEP,0,0)==FX_OK&&a.kind==FX_HUD_ACTION_DIAL&&a.widget_id==1);
   assert(fx_hud_set_focus(&doc,0)==FX_OK);
   assert(event(FX_HUD_INPUT_KEY_NEXT,0,0)==FX_OK&&a.kind==FX_HUD_ACTION_FOCUS&&a.widget_id==1);
   split++;
   setup(w,h,cut,2);
   assert(event(FX_HUD_INPUT_TOUCH_DOWN,5+cut,6)==FX_OK&&a.kind==FX_HUD_ACTION_FOCUS&&a.widget_id==1);
   assert(event(FX_HUD_INPUT_TOUCH_UP,5+cut,6)==FX_OK&&a.kind==FX_HUD_ACTION_ACTIVATE&&a.widget_id==1);
   assert(fx_hud_set_focus(&doc,1)==FX_OK);
   assert(event(FX_HUD_INPUT_KEY_ACTIVATE,0,0)==FX_OK&&a.kind==FX_HUD_ACTION_ACTIVATE&&a.widget_id==1);
   hole++;
 }
 printf("REPRO %u/%u two-occluder fully hidden buttons keyboard/dial activated despite every pixel blocked; %u single-occluder and %u one-pixel visible controls correct\n",split,900,whole,hole);
}
