#include "fenestra_text_fit.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
typedef struct {uint16_t s[2][FX_UI_TEXT_V2];} Text;
static uint32_t rng=476123u;
static uint32_t random_word(void){rng=rng*1664525u+1013904223u;return rng;}
static int glyph(uint32_t cp){return cp=='.'?2:1+(cp%7);}
static uint32_t get(const uint16_t *s,unsigned *i) {
    uint32_t cp=s[(*i)++];
    if(cp>=0xd800&&cp<=0xdbff){uint32_t lo=s[(*i)++];assert(lo>=0xdc00&&lo<=0xdfff);return 0x10000+((cp-0xd800)<<10)+lo-0xdc00;}
    assert(cp<0xdc00||cp>0xdfff);return cp;
}
static int32_t measure(void *ctx,uint32_t col){
    Text *t=ctx;int w=0;
    for(unsigned i=0;i<FX_UI_TEXT_V2&&t->s[col][i];)w+=glyph(get(t->s[col],&i));
    return w;
}
static unsigned add(uint16_t *s,unsigned i,uint32_t cp){
    if(cp<=0xffff){s[i++]=(uint16_t)cp;return i;}
    cp-=0x10000;s[i++]=0xd800+(cp>>10);s[i++]=0xdc00+(cp&1023);return i;
}
static void expected(uint16_t *out,const uint16_t *original,int limit,int orig_width){
    if(orig_width<=limit){memcpy(out,original,FX_UI_TEXT_V2*sizeof(uint16_t));return;}
    if(limit<6)return;
    unsigned accepted=0;int width=0;
    for(unsigned i=0;original[i];){
      unsigned next=i;uint32_t cp=get(original,&next);int w=glyph(cp);
      if(width+w+6>limit||next+3>=FX_UI_TEXT_V2)break;
      width+=w;accepted=next;i=next;
    }
    memcpy(out,original,accepted*sizeof(uint16_t));out[accepted]=out[accepted+1]=out[accepted+2]='.';
}
int main(void){
    unsigned cases=0,ellipsis=0;
    for(unsigned k=0;k<20000;k++){
      Text actual={0},ref={0};
      for(unsigned col=0;col<2;col++){
        unsigned goal=random_word()%128;
        for(unsigned i=0;i<goal;){
          uint32_t r=random_word();uint32_t cp=(r&2)&&i+1<goal?0x10000+(r%0x40000):'A'+r%26; i=add(actual.s[col],i,cp);
        }
      }
      int width=1+random_word()%1024,gap=random_word()%width;
      int l=measure(&actual,0),r=measure(&actual,1);
      int space=width-((l&&r)?gap:0);
      if(l+r<=space)ref=actual;
      else{
        int rlimit=r<=space/2?r:space/2;
        if(l<space-rlimit)rlimit=space-l;
        expected(ref.s[0],actual.s[0],space-rlimit,l);
        expected(ref.s[1],actual.s[1],rlimit,r);
        ellipsis++;
      }
      assert(fx_text_fit_pair(actual.s[0],actual.s[1],width,gap,measure,&actual)==FX_OK);
      for(unsigned col=0;col<2;col++){
        unsigned i=0;while(actual.s[col][i]||ref.s[col][i]){assert(i<FX_UI_TEXT_V2&&actual.s[col][i]==ref.s[col][i]);i++;}
      }
      int la=measure(&actual,0),ra=measure(&actual,1);
      assert(la+ra+((la&&ra)?gap:0)<=width);cases++;
    }
    printf("PASS %u independent mixed UTF16 presentation fitting cases, %u constraining layouts\n",cases,ellipsis);
}
