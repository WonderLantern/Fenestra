#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned mode,cursor,reads,order;
static uint8_t config[16386],scratch[16385],id[32];
static const char *names[]={"alpha.wlm","beta.wlm","zeta.wlm","LOADORD.TXT"};
static FxResult op(void*p){(void)p;cursor=0;return FX_OK;}
static unsigned len(void){return mode==4?16385:16;}
static FxResult next(void*p,FxModuleDirectoryEntry*e){
 (void)p;if(cursor==4)return FX_EMPTY;unsigned x=(cursor++ + order)%4;strcpy(e->name,names[x]);e->bytes=x==3?len():1024;return FX_OK;
}
static FxResult cl(void*p){(void)p;return FX_OK;}
static FxResult rd(void*p,const char*file,uint8_t*out,uint32_t n,uint32_t*actual){
 (void)p;assert(!strcmp(file,"LOADORD.TXT")&&n==len());reads++;
 if(mode==1)return FX_IO;if(mode==2)return FX_CLOSE;
 unsigned m=mode==3?5:n;memcpy(out,config,m);*actual=m;return FX_OK;
}
static void *al(void*p,uint32_t n){(void)p;return malloc(n);}
static void fr(void*p,void*q){(void)p;free(q);}
int main(void){
 unsigned bad=0,pass=0; FxModuleDirectory io={NULL,op,next,cl,rd};
 for(unsigned k=0;k<180;k++)for(order=0;order<4;order++)for(mode=0;mode<5;mode++){
  memset(config,'#',sizeof config);memcpy(config,"zeta\nbeta\nalpha\n",16);reads=0;
  FxModuleInventory inv={0};
  FxResult rc=fx_modules_discover_accounted_ex(&io,id,0,scratch,sizeof scratch,&inv,(FxIndexMemory){NULL,al,fr},(FxAllocationObserver){0},(FxAllocationObserver){0},FX_DISCOVER_ENUMERATE_ONLY);
  assert(rc==FX_OK&&inv.count==3);
  if(mode==0){assert(!strcmp(inv.entries[0].id,"zeta")&&!strcmp(inv.entries[1].id,"beta")&&!strcmp(inv.entries[2].id,"alpha")&&reads==1);pass++;}
  else {
   if(mode==3)assert(!strcmp(inv.entries[0].id,"zeta")&&!strcmp(inv.entries[1].id,"alpha")&&!strcmp(inv.entries[2].id,"beta"));
   else assert(!strcmp(inv.entries[0].id,"alpha")&&!strcmp(inv.entries[1].id,"beta")&&!strcmp(inv.entries[2].id,"zeta"));
   assert(reads==(mode!=4));bad++;
  }
  fx_modules_destroy(&inv);
 }
 printf("REPRO %u legal production ENUMERATE_ONLY load order cases read/close/short/oversize returns OK but different order; %u healthy controls correct across directory order\n",bad,pass);
}
