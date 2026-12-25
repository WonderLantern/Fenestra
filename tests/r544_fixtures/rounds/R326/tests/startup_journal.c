#include "fenestra_startup.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
typedef struct {unsigned char data[3][64];unsigned present[3],call,fail,mutate;} Card;
static FxResult read_card(void *p,uint32_t id,uint8_t *out,uint32_t cap,uint32_t *n){
 Card *c=p; assert(id<3&&cap>=64); ++c->call;
 if(c->call==c->fail) return FX_IO;
 if(!c->present[id])return FX_EMPTY;
 memcpy(out,c->data[id],64);*n=64;
 if(c->mutate==c->call)out[40]^=1;
 return FX_OK;
}
static FxResult create_card(void *p,uint32_t id,const uint8_t *in,uint32_t n){
 Card *c=p; assert(id<3&&n==64);++c->call;
 if(c->call==c->fail)return FX_IO;
 if(c->present[id])return FX_IO;
 memcpy(c->data[id],in,n);c->present[id]=1;return FX_OK;
}
static FxResult remove_card(void *p,uint32_t id){
 Card *c=p; assert(id<3);++c->call;
 if(c->call==c->fail)return FX_IO;
 if(!c->present[id])return FX_EMPTY;
 if(c->call!=c->mutate)c->present[id]=0;
 return FX_OK;
}
static FxStartupIO io(Card*c){return (FxStartupIO){c,read_card,create_card,remove_card};}
static void put32(unsigned char*p,unsigned v){for(unsigned i=0;i<4;i++)p[i]=v>>(8*i);}
static unsigned crc32(const unsigned char *p){unsigned s=~0u;for(unsigned i=0;i<60;i++){s^=p[i];for(unsigned b=0;b<8;b++)s=(s&1)?(s>>1)^0xedb88320u:s>>1;}return ~s;}
static void record(Card*c,unsigned id,unsigned ident,unsigned gen,unsigned desired){
 unsigned char*p=c->data[id];memset(p,0,64);
 memcpy(p,id==0?"FXBOOT1":"FXCONF1",8);put32(p+8,ident);put32(p+12,gen);put32(p+16,desired);if(!id)put32(p+24,1);put32(p+60,crc32(p));c->present[id]=1;
}
static void inspect(Card*c,FxStartup*s,unsigned ident){FxStartupIO v=io(c);c->call=0;c->fail=0;fx_startup_init_profile(s,0,ident);assert(fx_startup_inspect(s,&v)==FX_OK);c->call=0;}
int main(void){
 unsigned normal=0,fault=0,conflict=0,reset=0,arm=0;
 for(unsigned k=0;k<180;k++){
  unsigned ident=110+k,gen=k+1;
  for(unsigned j=0;j<2;j++){
   Card seed={0};record(&seed,1+j,ident,gen,2);record(&seed,2-j,ident,gen-1?gen-1:1,2);record(&seed,0,ident,gen,2);
   if(gen==1)seed.present[2-j]=0;
   for(unsigned f=0;f<=7;f++){
    Card c=seed;FxStartup s;inspect(&c,&s,ident);assert(s.abnormal_flag&&s.desired==2);
    FxStartupIO v=io(&c);c.fail=f;
    FxResult r=fx_startup_configure(&s,&v,3);unsigned calls=c.call;
    if(f&&f<=calls){assert(r==FX_IO);assert(s.desired==2&&s.abnormal_flag);c.fail=0;c.call=0;assert(fx_startup_configure(&s,&v,3)==FX_OK);fault++;}
    else {assert(r==FX_OK);normal++;}
    assert(s.desired==3&&s.persisted_desired==3&&!s.abnormal_flag&&!c.present[0]);
    FxStartup after;inspect(&c,&after,ident);assert(after.desired==3&&!after.abnormal_flag);
   }
   // equal generation but differing legal configuration: fail closed
   Card c={0};record(&c,1,ident,gen,2);record(&c,2,ident,gen,3);
   FxStartup s;FxStartupIO v=io(&c);fx_startup_init_profile(&s,0,ident);
   assert(fx_startup_inspect(&s,&v)==FX_INTEGRITY&&s.phase==FX_STARTUP_IO_ERROR);conflict++;
   // explicitly reset corrupt journal with a stale flag retained; enable then clears it.
   c=(Card){0};record(&c,1,ident,gen,2);c.data[1][40]^=1;record(&c,0,ident,gen,3);
   fx_startup_init_profile(&s,0,ident);assert(fx_startup_inspect(&s,&v)==FX_INTEGRITY);
   assert(fx_startup_reset(&s,&v,2)==FX_OK&&c.present[0]&&s.abnormal_flag&&s.desired==2);
   assert(fx_startup_configure(&s,&v,3)==FX_OK&&!c.present[0]);reset++;
   // direct public arm path after stale flag suppression; persists off before clearing.
   c=(Card){0};record(&c,1,ident,gen,3);record(&c,0,ident,gen,3);
   inspect(&c,&s,ident);assert(s.desired==2&&s.persisted_desired==3);
   assert(fx_startup_arm(&s,&v,0x12345)==FX_OK&&s.owned&&s.activation==2&&s.persisted_desired==2);
   fx_startup_running(&s);assert(fx_startup_clean_shutdown(&s,&v,1)==FX_OK&&!c.present[0]);arm++;
  }
 }
 printf("PASS %u normal, %u single-IO fault/retry, %u generation conflict, %u reset/enable, %u suppressed auto arm/shutdown\n",normal,fault,conflict,reset,arm);
}
