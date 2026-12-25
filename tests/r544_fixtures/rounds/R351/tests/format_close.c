#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
enum{FEN=1,ROOT,CLIP,DCIM};
static unsigned mode,openmask,positions[8],clip,live,deleted,deleted_with_fcb;
static void*al(uint32_t n,uint32_t f){(void)f;return malloc(n);}
static void rel(void*p){free(p);}
static uint32_t op(const char*p,int32_t*fd){
 int f=!strcmp(p,"A:\\FENESTRA")?FEN:!strcmp(p,"A:\\")?ROOT:!strcmp(p,"A:\\CLIPDATA")?CLIP:!strcmp(p,"A:\\DCIM")?DCIM:0;
 assert(f);if(f==CLIP&&!clip)return FX_SAFE_FORMAT_MISSING;assert(!(openmask&(1u<<f)));openmask|=1u<<f;positions[f]=0;*fd=f;return 0;
}
static uint32_t next(int32_t fd,void*raw){
 assert(openmask&(1u<<fd));memset(raw,0,0x220);if(positions[fd]++)return FX_SAFE_FORMAT_DIR_END;
 if(fd==ROOT){strcpy(raw,"CLIPDATA");((unsigned char*)raw)[0x20e]=0x10;return 0;}
 if(fd==CLIP&&live){strcpy(raw,"VID.MOV");return 0;}
 return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t close_(int32_t fd){assert(openmask&(1u<<fd));if(fd==ROOT&&mode){if(mode==1)openmask&=~(1u<<fd);return 7;}openmask&=~(1u<<fd);return 0;}
static uint32_t un(const char*p){assert(!strcmp(p,"A:\\CLIPDATA\\VID.MOV")&&clip&&live);if(openmask)deleted_with_fcb++;live=0;deleted++;return 0;}
static uint32_t rm(const char*p){assert(!strcmp(p,"A:\\CLIPDATA")&&clip&&!live);if(openmask)deleted_with_fcb++;clip=0;return 0;}
static uint32_t mk(const char*p){(void)p;abort();}
int main(void){
 const char*roots[]={"A:\\CLIPDATA","A:\\DCIM"};
 FxSafeFormatIO io={.allocate=al,.release=rel,.dir_open=op,.dir_next=next,.dir_close=close_,.unlink=un,.rmdir=rm,.mkdir=mk,.media_dirs=roots,.media_dir_count=2,.boot_drive='A'};
 unsigned lost=0,retained=0,control=0;
 for(unsigned i=0;i<900;i++)for(mode=0;mode<3;mode++){
  openmask=deleted=deleted_with_fcb=0;clip=live=1;uint32_t status=99;
  assert(fx_safe_format_handle(&io,"A:",&status)==1&&status==0&&deleted==1&&!clip&&!live);
  if(mode==2){assert(openmask==(1u<<ROOT)&&deleted_with_fcb==2);retained++;}
  else{assert(!openmask&&!deleted_with_fcb);if(mode==1)lost++;else control++;}
 }
 printf("REPRO %u root attribute snapshot CLOSE-error/released and %u CLOSE-error/retained native directory FCB; both return success/delete, latter with active FCB. %u healthy controls.\n",lost,retained,control);
}
