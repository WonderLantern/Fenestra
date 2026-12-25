#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
enum{N=400};
static char names[N][256];static unsigned char live[N],attrs[N];
static unsigned dcim,dcim_present,active,cursor,deleted,scans,mkdirs,alloc_fail,late_missing,open_count;
static int enable(void){return 1;}
static void*al(uint32_t n,uint32_t flags){(void)flags;if(alloc_fail)return NULL;return malloc(n);}
static void rel(void*p){free(p);}
static uint32_t open_(const char*path,int32_t*fd){
 assert(!active);
 if(!strcmp(path,"A:\\FENESTRA")){active=1;*fd=1;return 0;}
 if(!strcmp(path,"A:\\DCIM")){open_count++;if(!dcim_present)return FX_SAFE_FORMAT_MISSING;active=2;cursor=0;*fd=2;return 0;}
 assert(!"unexpected access outside permitted roots");return FX_SAFE_FORMAT_ERROR;
}
static void lfn(unsigned char*raw,const char*name){for(unsigned i=0;i<strlen(name);i++)raw[14+2*i]=(unsigned char)name[i];}
static uint32_t next_(int32_t fd,void*entry){
 assert(active==2&&fd==2);unsigned char *raw=entry;
 // FAT dot entries, legal volume label and regular files.
 if(cursor<3){memset(raw,0,0x220);if(cursor==0)strcpy((char*)raw,".");if(cursor==1)strcpy((char*)raw,"..");if(cursor==2)strcpy((char*)raw,"VOL");raw[0x20e]=cursor==2?8:16;cursor++;return 0;}
 while(cursor-3<N&&!live[cursor-3])cursor++;
 if(cursor-3==N)return FX_SAFE_FORMAT_DIR_END;
 unsigned i=cursor++-3;memset(raw,0,0x220);lfn(raw,names[i]);raw[0x20e]=attrs[i];scans++;return 0;
}
static uint32_t close_(int32_t fd){assert(fd==(int32_t)active);active=0;return 0;}
static unsigned idx(const char*path){
 assert(!strncmp(path,"A:\\DCIM\\",8)&&!active);
 for(unsigned i=0;i<N;i++)if(!strcmp(path+8,names[i]))return i;
 assert(!"unrelated target");return 0;
}
static uint32_t unlink_(const char*path){unsigned i=idx(path);assert(live[i]);if(attrs[i]&1)return 7;live[i]=0;deleted++;return 0;}
static uint32_t set_(const char*path,uint32_t attr){unsigned i=idx(path);assert(live[i]);attrs[i]=(unsigned char)attr;return 0;}
static uint32_t rmdir_(const char*path){(void)path;assert(!"DCIM root should remain");return 0;}
static uint32_t mkdir_(const char*path){assert(!strcmp(path,"A:\\DCIM")&&!dcim_present&&!active);mkdirs++;dcim_present=1;return 0;}
int main(void){
 const char*roots[]={"A:\\DCIM"};FxSafeFormatIO io={.enabled=enable,.allocate=al,.release=rel,.dir_open=open_,.dir_next=next_,.dir_close=close_,.unlink=unlink_,.rmdir=rmdir_,.mkdir=mkdir_,.setattr=set_,.media_dirs=roots,.media_dir_count=1,.boot_drive='A'};
 for(unsigned run=0;run<30;run++){
  unsigned nlen=200+run%56;dcim_present=1;active=deleted=scans=mkdirs=alloc_fail=open_count=0;
  for(unsigned i=0;i<N;i++){memset(names[i],'a'+(i+run)%26,nlen);char id[10];snprintf(id,sizeof id,"%06u",i);memcpy(names[i],id,6);names[i][nlen]=0;live[i]=1;attrs[i]=i%2?1:0;}
  uint32_t status=99;
  assert(fx_safe_format_handle(&io,"A:",&status)==1&&status==0&&deleted==N&&!active&&dcim_present&&!mkdirs);
  assert(open_count>=5&&scans>=N);for(unsigned i=0;i<N;i++)assert(!live[i]);
  dcim_present=0;deleted=0;assert(fx_safe_format_handle(&io,"A:",&status)==1&&status==0&&dcim_present&&mkdirs==1&&!deleted);
  alloc_fail=1;assert(fx_safe_format_handle(&io,"A:",&status)==1&&status==FX_SAFE_FORMAT_ERROR&&!deleted);
 }
 printf("PASS 12000 long LFN files across 30 batches with packed-name pool exhaustion/restart, 30 missing DCIM recreation and 30 allocation failure controls\n");
}
