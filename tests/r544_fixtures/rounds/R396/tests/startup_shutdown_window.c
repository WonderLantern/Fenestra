#include "fenestra_startup_service.h"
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
typedef struct {FxStartupService *s;unsigned activation,health_calls,stop_calls,cancel;FxResult ready,stopped;} Backend;
static FxResult activate_(void*p){Backend*b=p;b->activation++;return FX_OK;}
static FxResult health_(void*p){Backend*b=p;b->health_calls++;return b->ready;}
static uint64_t token_(void*p){(void)p;return UINT64_C(0x1234000012);}
static FxResult stop_(void*p,uint32_t ep){
 Backend*b=p;b->stop_calls++;
 assert(fx_startup_service_shutting_down(b->s)&&fx_sd_same_active(&b->s->shutdown_epoch,ep));
 if(b->cancel){b->cancel=0;assert(!fx_startup_service_cancel_shutdown(b->s));}
 return b->stopped;
}
int main(void){
 unsigned cases=0;
 for(unsigned i=0;i<512;i++)for(unsigned mode=0;mode<5;mode++){
  Card c={0};unsigned identity=110+i;record(&c,FX_STARTUP_CFG0,identity,i+1,3);
  FxStartupService s;Backend b={.s=&s,.ready=FX_BUSY,.stopped=FX_OK};
  FxStartupBackend be={&b,activate_,health_,stop_,token_};fx_startup_service_init(&s,identity,be);s.io=io(&c);
  fx_startup_service_tick(&s);
  assert(b.activation==1&&s.journal.phase==FX_STARTUP_ARMED&&s.phase==FX_STARTUP_ARMED&&c.present[FX_STARTUP_FLAG]);
  unsigned char flag[64];memcpy(flag,c.data[FX_STARTUP_FLAG],64);
  uint32_t ep=fx_startup_service_begin_shutdown(&s);b.ready=FX_OK;
  if(mode==0)b.stopped=FX_IO; // underlying stop failure
  if(mode==1)fx_startup_service_end_cleanup(&s,ep); // cleanup deadline expired
  if(mode==2)b.stopped=FX_BUSY; // legitimate stop retry
  if(mode==3)b.cancel=1; // native system cancel during stop callback
  fx_startup_service_tick(&s);assert(b.stop_calls==1);
  if(mode==0||mode==1){
   assert(fx_startup_service_shutdown_completed(&s,ep)&&s.journal.phase==FX_STARTUP_RUNNING);
   assert(s.error==(mode==0?FX_IO:FX_TIMEOUT)&&c.present[0]&&!memcmp(flag,c.data[0],64));
  }else if(mode==2||mode==3){
   assert(!fx_startup_service_shutdown_completed(&s,ep)&&s.journal.phase==FX_STARTUP_RUNNING&&c.present[0]&&!memcmp(flag,c.data[0],64));
   if(mode==3){assert(!fx_startup_service_shutting_down(&s));ep=fx_startup_service_begin_shutdown(&s);}
   b.stopped=FX_OK;fx_startup_service_tick(&s);
   assert(fx_startup_service_shutdown_completed(&s,ep)&&s.phase==FX_STARTUP_STOPPED&&!c.present[0]&&s.error==FX_OK);
  }else{
   assert(fx_startup_service_shutdown_completed(&s,ep)&&s.phase==FX_STARTUP_STOPPED&&!c.present[0]&&s.error==FX_OK);
  }
  cases++;
 }
 for(unsigned i=0;i<256;i++){
  Card c={0};record(&c,FX_STARTUP_CFG0,110,i+1,3);c.data[FX_STARTUP_CFG0][40]^=1;
  FxStartupService s;Backend b={.s=&s,.ready=FX_BUSY,.stopped=FX_OK};
  fx_startup_service_init(&s,110,(FxStartupBackend){&b,activate_,health_,stop_,token_});s.io=io(&c);
  fx_startup_service_tick(&s);assert(s.phase==FX_STARTUP_IO_ERROR&&s.error==FX_INTEGRITY);
  assert(fx_startup_service_request(&s,FX_START_RESET)==FX_OK);
  fx_startup_service_tick(&s);
  assert(s.phase==FX_STARTUP_READY&&s.error==FX_OK&&s.desired==FX_STARTUP_DEMO&&!s.command&&!s.config_error&&!b.activation&&s.automatic_attempted);
 }
 printf("PASS %u startup service shutdown health transition, stop IO/BUSY, closed cleanup and cancel controls; 256 corrupt journal explicit recovery through actual service\n",cases);
}
