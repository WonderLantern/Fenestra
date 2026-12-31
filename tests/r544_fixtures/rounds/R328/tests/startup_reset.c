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
 unsigned foreign=0,readback_fail=0,retained=0,multi=0;
 for(unsigned k=0;k<900;k++){
  unsigned ident=110+k,gen=k+1;
  for(unsigned slot=1;slot<=2;slot++){
   Card c={0};record(&c,slot,ident+10000,gen,3);
   record(&c,3-slot,ident,gen,2);c.data[3-slot][40]^=1;
   Card before=c;
   FxStartup s;FxStartupIO v=io(&c);fx_startup_init_profile(&s,0,ident);
   assert(fx_startup_inspect(&s,&v)==FX_INTEGRITY);
   assert(fx_startup_reset(&s,&v,2)==FX_INTEGRITY);
   assert(!memcmp(c.data,before.data,sizeof c.data)&&!memcmp(c.present,before.present,sizeof c.present));foreign++;
   c=(Card){0};record(&c,slot,ident+10000,gen,3);record(&c,3-slot,ident,gen,2);
   inspect(&c,&s,ident);before=c;
   assert(fx_startup_configure(&s,&v,3)==FX_INTEGRITY);
   assert(s.desired==2&&s.persisted_desired==2&&!memcmp(c.data,before.data,sizeof c.data)&&!memcmp(c.present,before.present,sizeof c.present));foreign++;
  }
  // explicit reset on corrupted journal with valid foreign boot record must preserve all files.
  Card c={0};record(&c,0,ident+10000,gen,3);record(&c,1,ident,gen,2);c.data[1][40]^=1;Card before=c;
  FxStartup s;FxStartupIO v=io(&c);fx_startup_init_profile(&s,0,ident);
  assert(fx_startup_inspect(&s,&v)==FX_INTEGRITY);
  assert(fx_startup_reset(&s,&v,2)==FX_INTEGRITY);
  assert(!memcmp(c.data,before.data,sizeof c.data)&&!memcmp(c.present,before.present,sizeof c.present));foreign++;
  // configuration persisted, but unlink reports success without removing stale flag.
  c=(Card){0};record(&c,0,ident,gen,3);record(&c,1,ident,gen,2);
  inspect(&c,&s,ident);c.mutate=5; // read inactive, create, readback, read flag, unlink
  assert(fx_startup_configure(&s,&v,3)==FX_INTEGRITY);
  assert(s.desired==2&&s.persisted_desired==3&&s.abnormal_flag&&c.present[0]);
  c.mutate=0;c.call=0;
  assert(fx_startup_configure(&s,&v,3)==FX_OK&&!c.present[0]);retained++;
  // driver returns corrupt readback for first flag creation; startup must remain unarmed.
  c=(Card){0};record(&c,1,ident,gen,3);inspect(&c,&s,ident);
  c.mutate=2;assert(fx_startup_arm(&s,&v,gen)==FX_INTEGRITY&&!s.owned&&s.phase==FX_STARTUP_IO_ERROR);
  c.mutate=0;inspect(&c,&s,ident);assert(s.abnormal_flag&&! (s.desired&FX_STARTUP_AUTO));readback_fail++;
  // both corrupt slots + stale flag: explicit safe reset clears both slots but retains crash flag.
  c=(Card){0};record(&c,1,ident,gen,2);record(&c,2,ident,gen,3);record(&c,0,ident,gen,3);c.data[1][40]^=1;c.data[2][41]^=1;
  fx_startup_init_profile(&s,0,ident);assert(fx_startup_inspect(&s,&v)==FX_INTEGRITY);
  assert(fx_startup_reset(&s,&v,2)==FX_OK&&c.present[0]&&c.present[1]&&!c.present[2]);
  inspect(&c,&s,ident);assert(s.generation==1&&s.abnormal_flag&&s.desired==2);multi++;
 }
 printf("PASS %u foreign record preservation, %u retained flag unlink/readback retry, %u arm readback corruption fail closed, %u dual-corrupt recovery\n",foreign,retained,readback_fail,multi);
}
