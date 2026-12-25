#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "fenestra_native_ui.h"
static uint32_t rng=123456789u;
static uint32_t random_word(void){rng=rng*1664525u+1013904223u;return rng;}
int main(void){
 FxNativeUi ui={0};ui.row_base=1000;
 FxNativeMenu menu={0};menu.descriptor.rows=(uintptr_t)menu.rows;menu.page.descriptor=(uintptr_t)&menu.descriptor;
 unsigned tested=0;
 for(unsigned i=0;i<4096;i++){
   unsigned ids[FX_UI_CONTROLS+FX_UI_OPTIONS];for(unsigned k=0;k<sizeof(ids)/sizeof(ids[0]);k++)ids[k]=k;
   for(unsigned k=sizeof(ids)/sizeof(ids[0])-1;k;k--){unsigned j=random_word()%(k+1);unsigned tmp=ids[k];ids[k]=ids[j];ids[j]=tmp;}
   uint32_t count=1+random_word()%(FX_UI_CONTROLS+FX_UI_OPTIONS);menu.descriptor.count=count;
   for(unsigned k=0;k<count;k++)menu.rows[k].word[6]=ui.row_base+ids[k];
   uint32_t changes=random_word()&((UINT32_C(1)<<(FX_UI_CONTROLS+FX_UI_OPTIONS))-1u);
   uint32_t expected=0;for(unsigned bit=0;bit<FX_UI_CONTROLS+FX_UI_OPTIONS;bit++)if(changes&(UINT32_C(1)<<bit))for(unsigned k=0;k<count;k++)if(ids[k]==bit)expected|=UINT32_C(1)<<k;
   assert(fx_native_ui_repaint_rows(&ui,&menu.page,changes)==expected);
   assert(fx_native_ui_repaint_rows(&ui,&menu.page,FX_NATIVE_UI_STRUCTURE|changes)==((UINT32_C(1)<<count)-1u));
   tested+=2;
 }
 printf("PASS %u native UI repaint-mask checks under independently permuted ordinary visible rows\n",tested);
}
