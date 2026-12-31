// Independent trusted adapter fixture: no physical filesystem calls.
#include "native_modules.c"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static unsigned present,fail_close,opens,closes,renames,dircloses;
static int32_t op(const char*p,uint32_t f,uint32_t a){assert(!f&&!a);opens++;if(!strcmp(p,"A:\\FENESTRA\\fixture.wlm"))return present?7:(int32_t)0x80000010;assert(!strcmp(p,"A:\\FENESTRA\\fixture.wlm.disabled")||!strcmp(p,"A:\\FENESTRA\\fixture.off"));return (int32_t)0x80000010;}
static uint32_t cl(int32_t fd){assert(fd==7);closes++;return fail_close?0x80000007:0;}
static uint32_t rn(const char*a,const char*b){assert(!strcmp(a,"A:\\FENESTRA\\fixture.wlm.disabled")&&!strcmp(b,"A:\\FENESTRA\\fixture.wlm")&&!present);renames++;present=1;return 0;}
static uint32_t dc(int32_t fd){assert(fd==8);dircloses++;return fail_close?0x80000008:0;}
#define B(n,f) {.name=n,.address=(uintptr_t)f,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}
static FxNamedBinding bindings[]={B("camera.card.open",op),B("camera.card.close",cl),B("camera.card.rename",rn),B("camera.card.directory.close",dc)};
static FxPlatform p={.abi=FX_PLATFORM_ABI,.count=4,.bindings=bindings};
int main(void){
 FxNativeModules*m=calloc(1,sizeof(*m));assert(m);char from[FX_MODULE_FILE_BYTES]="fixture.wlm.disabled",to[FX_MODULE_FILE_BYTES]="fixture.wlm";
 for(unsigned i=0;i<128;i++)for(unsigned mode=0;mode<3;mode++){
  memset(m,0,sizeof(*m));m->manager.ui.platform=&p;opens=closes=renames=dircloses=0;present=1;fail_close=mode!=0;
  if(mode==2){m->directory=8;assert(close_directory(m)==FX_CLOSE&&m->directory==-1&&m->poisoned&&dircloses==1);}
  else{
   assert(rename_module(m,from,to)== (mode==0?FX_INTEGRITY:FX_CLOSE));
   assert(opens==1&&closes==1&&!renames&&!!m->poisoned==(mode!=0));
  }
  present=0;fail_close=0;
  if(mode==0)assert(rename_module(m,from,to)==FX_OK&&opens==5&&renames==1);
  else{unsigned before=opens;assert(rename_module(m,from,to)==FX_CLOSE&&opens==before&&!renames);}
 }
 free(m);printf("PASS 384 native module adapter modeled destination-conflict/close-uncertainty and safe retry controls; zero actual disk operations\n");
}
