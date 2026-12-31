#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* Purely in-memory card model. Never calls actual filesystem IO. */
static unsigned mode,active,cursor,dcim,child,parent_file,child_file,dcim_opens,child_opens,mkdirs,unlinks,removed,allocs,frees;
static int enable(void){return 1;}
static void*al(uint32_t n,uint32_t f){(void)f;allocs++;return malloc(n);}
static void fr(void*p){frees++;free(p);}
static uint32_t open_(const char *p,int32_t *fd){
 assert(!active);cursor=0;
 if(!strcmp(p,"A:\\FENESTRA")){active=1;*fd=1;return 0;}
 if(!strcmp(p,"A:\\DCIM")){
  dcim_opens++;
  if(mode==1&&dcim_opens==2){dcim=child=parent_file=child_file=0;return FX_SAFE_FORMAT_MISSING;}
  if(mode==2&&dcim_opens==5)return 73; // final DCIM re-check after healthy child cleanup
  if(!dcim)return FX_SAFE_FORMAT_MISSING;
  active=2;*fd=2;return 0;
 }
 if(!strcmp(p,"A:\\DCIM\\100TEST")){
  child_opens++;
  if(mode==0&&child_opens==1){child=child_file=0;return FX_SAFE_FORMAT_MISSING;}
  if(!child)return FX_SAFE_FORMAT_MISSING;
  active=3;*fd=3;return 0;
 }
 assert(!"unexpected out-of-model directory");return FX_SAFE_FORMAT_ERROR;
}
static void item(void*raw,const char*n,unsigned a){memset(raw,0,0x220);strcpy(raw,n);((uint8_t*)raw)[0x20e]=a;}
static uint32_t next_(int32_t fd,void *raw){
 assert(active==(unsigned)fd);
 if(active==2){
  while(cursor<2){unsigned i=cursor++;if(!i&&child){item(raw,"100TEST",16);return 0;}if(i==1&&parent_file){item(raw,"PHOTO.JPG",0);return 0;}}
 }else if(active==3&&cursor++==0&&child_file){item(raw,"CLIP.JPG",0);return 0;}
 return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t close_(int32_t fd){assert(active==(unsigned)fd);active=0;return 0;}
static uint32_t unlink_(const char*p){
 assert(!active);
 if(!strcmp(p,"A:\\DCIM\\PHOTO.JPG")){assert(parent_file);parent_file=0;}
 else if(!strcmp(p,"A:\\DCIM\\100TEST\\CLIP.JPG")){assert(child_file);child_file=0;}
 else assert(!"unexpected target");
 unlinks++;return 0;
}
static uint32_t rmdir_(const char*p){assert(!active&&!strcmp(p,"A:\\DCIM\\100TEST")&&child&&!child_file);removed++;child=0;return 0;}
static uint32_t mkdir_(const char*p){assert(!active&&!strcmp(p,"A:\\DCIM")&&!dcim);mkdirs++;dcim=1;return 0;}
int main(void){
 const char *roots[]={"A:\\DCIM"};
 FxSafeFormatIO io={.enabled=enable,.allocate=al,.release=fr,.dir_open=open_,.dir_next=next_,.dir_close=close_,.unlink=unlink_,.rmdir=rmdir_,.mkdir=mkdir_,.media_dirs=roots,.media_dir_count=1,.boot_drive='A'};
 unsigned cases=0;
 for(unsigned i=0;i<512;i++)for(mode=0;mode<4;mode++){
  dcim=child=parent_file=child_file=1;active=cursor=dcim_opens=child_opens=mkdirs=unlinks=removed=allocs=frees=0;
  uint32_t status=999;assert(fx_safe_format_handle(&io,"A:",&status)==1&&!active&&allocs==1&&frees==1);
  assert(status==(mode==2?73:0));
  assert(dcim&&!child&&!parent_file&&!child_file&&mkdirs==(mode==1));
  assert(unlinks==(mode==1?0:mode==0?1:2));
  assert(removed==(mode>=2));
  cases++;
 }
 printf("PASS %u simulated media directory disappearance and final verification IO controls; no real card access or unrelated target\n",cases);
}
