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
 unsigned bad=0,healthy=0,fail_before=0,same_retry=0;
 for(unsigned k=0;k<900;k++)for(unsigned original=2;original<=3;original++)for(unsigned mode=0;mode<4;mode++){
  unsigned ident=110+k,new_value=original^1u;Card c={0};record(&c,1,ident,k+1,original);FxStartup s;inspect(&c,&s,ident);FxStartupIO v=io(&c);
  c.fail=mode==1||mode==3?3:mode==2?2:0;
  FxResult r=fx_startup_configure(&s,&v,new_value);
  assert(r==(mode?FX_IO:FX_OK));
  c.fail=0;c.call=0;
  unsigned next=mode==3?new_value:original;
  assert(fx_startup_configure(&s,&v,next)==FX_OK&&s.desired==next);
  unsigned calls=c.call;
  FxStartup after;inspect(&c,&after,ident);
  if(mode==1){assert(after.desired==new_value&&next==original&&calls==0);bad++;}
  else {assert(after.desired==next);if(mode==0)healthy++;else if(mode==2)fail_before++;else same_retry++;}
 }
 printf("REPRO %u committed-but-readback-error followed by reverse selection OK/no write/reboot opposite; %u healthy and %u create-before-write-fail and %u same-desired retry controls correct\n",bad,healthy,fail_before,same_retry);
}
