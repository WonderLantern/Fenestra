#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned active,live,deleted,cursor;
static void*al(uint32_t n,uint32_t f){(void)f;return malloc(n);}
static void rel(void*p){free(p);}
static uint32_t open_(const char*p,int32_t*fd){
 assert(!active);
 if(!strcmp(p,"A:\\FENESTRA")){active=1;*fd=1;return 0;}
 if(!strcmp(p,"A:\\DCIM")||!strcmp(p,"A:\\DCIM\\")||!strcmp(p,"A:/DCIM/")||!strcmp(p,"A:/DCIM")){active=2;*fd=2;cursor=0;return 0;}
 assert(!"unexpected root");return FX_SAFE_FORMAT_ERROR;
}
static uint32_t next_(int32_t fd,void*raw){assert(fd==2&&active==2);if(!live||cursor++)return FX_SAFE_FORMAT_DIR_END;memset(raw,0,0x220);strcpy(raw,"IMG.NEF");return 0;}
static uint32_t close_(int32_t fd){assert(fd==(int32_t)active);active=0;return 0;}
static uint32_t unlink_(const char*p){assert(!active&&live&&(!strcmp(p,"A:\\DCIM\\IMG.NEF")||!strcmp(p,"A:/DCIM\\IMG.NEF")));live=0;deleted++;return 0;}
static uint32_t noop_(const char*p){(void)p;assert(!"unexpected mkdir/rmdir");return 0;}
int main(void){
 const char *roots[1];FxSafeFormatIO io={.allocate=al,.release=rel,.dir_open=open_,.dir_next=next_,.dir_close=close_,.unlink=unlink_,.rmdir=noop_,.mkdir=noop_,.media_dirs=roots,.media_dir_count=1,.boot_drive='A'};
 unsigned controls=0,defect=0;
 for(unsigned k=0;k<900;k++)for(unsigned mode=0;mode<4;mode++){
  roots[0]=(const char*[]){"A:\\DCIM","A:/DCIM","A:\\DCIM\\","A:/DCIM/"}[mode];
  live=1;deleted=active=0;uint32_t status=99;
  assert(fx_safe_format_handle(&io,"A:",&status)==1&&!active);
  if(mode<2){assert(status==0&&!live&&deleted==1);controls++;}
  else {assert(status==FX_SAFE_FORMAT_ERROR&&live&&!deleted);defect++;}
 }
 printf("REPRO %u valid root with trailing separator cases refuse media cleanup; %u equivalent no-trailing separator controls succeed; fail-closed, not shipped target regression\n",defect,controls);
}
