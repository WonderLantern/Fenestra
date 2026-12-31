#include "fenestra_nvm_virtual.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxNvmVirtualStore s;
static unsigned mode,opens,closes,unlinks,mkdirs,failalloc,write_interrupt,sz,blk,probe_open;
static unsigned char data[512],newer[512],files[2][1024];static unsigned len[2],pos;static int fd_active;
static void *al(uint32_t n,uint32_t f){(void)f;if(failalloc){--failalloc;return NULL;}return malloc(n);}
static void fr(void*p){free(p);}
static uint32_t mkdir_(const char*p){assert(!strcmp(p,"B:\\FENESTRA\\NVM")||!strcmp(p,"B:\\FENESTRA\\NVM\\A1B2C3"));mkdirs++;return mode?1:0;}
static int ix(const char*p){char expected[64];for(unsigned k=0;k<2;k++){snprintf(expected,sizeof expected,"B:\\FENESTRA\\NVM\\A1B2C3\\B_%04X.%u",blk,k);if(!strcmp(expected,p))return k;}assert(0);return -1;}
static int32_t open_(const char*p,uint32_t f,uint32_t a){(void)a;assert(!fd_active);
 if(strstr(p,"FXCHK.0")){assert(f==0x301&&!strcmp(p,"B:\\FENESTRA\\NVM\\A1B2C3\\FXCHK.0"));opens++;if(mode==2)return -5;probe_open=1;return fd_active=7;}
 int k=ix(p);if(!f&&!len[k])return (int32_t)0x80000010u;assert(f==0||f==0x301);pos=0;if(f)len[k]=0;return fd_active=10+k;
}
static uint32_t close_(int32_t fd){assert(fd==fd_active);fd_active=0;if(fd==7){closes++;return mode==3?1:0;}return 0;}
static uint32_t unlink_(const char*p){if(strstr(p,"FXCHK.0")){assert(probe_open);unlinks++;probe_open=0;return mode==4?1:0;}int k=ix(p);len[k]=0;return 0;}
static uint32_t read_(int32_t fd,void*p,uint32_t n,uint32_t*a){assert(fd==fd_active&&fd>=10);unsigned k=fd-10;unsigned count=len[k]-pos;if(count>n)count=n;if(count>29)count=29;memcpy(p,files[k]+pos,count);pos+=count;*a=count;return 0;}
static uint32_t write_(int32_t fd,const void*p,uint32_t n,uint32_t*a,void*r){(void)r;assert(fd==fd_active&&fd>=10);if(write_interrupt){write_interrupt=0;assert(fx_nvm_virtual_write(&s,blk,newer,sz));assert(fx_nvm_virtual_poll_flush(&s,500,1)==FX_BUSY);}unsigned k=fd-10;unsigned count=n>31?31:n;assert(pos+count<=sizeof files[k]);memcpy(files[k]+pos,p,count);pos+=count;len[k]=pos;*a=count;return 0;}
static uint64_t now_(void){return 0;}
int main(void){
 for(unsigned i=0;i<100;i++)for(mode=0;mode<5;mode++){
  memset(&s,0,sizeof s);memset(len,0,sizeof len);opens=closes=unlinks=mkdirs=probe_open=fd_active=0;sz=1+(i*71%sizeof data);blk=0x100+i*571;assert(blk<=65535);
  for(unsigned k=0;k<sz;k++){data[k]=k*13+i;newer[k]=data[k]^0xff;}
  FxNvmVirtualIO io={.allocate=al,.release=fr,.open=open_,.read=read_,.write=write_,.close=close_,.unlink=unlink_,.mkdir=mkdir_,.now_ms=now_,.drive='B',.tag6="a1b2c3"};
  assert(fx_nvm_virtual_activate(&s,&io,NULL,0)==FX_OK);assert(mkdirs==2&&opens==(mode!=0)&&closes==(mode!=0&&mode!=2)&&unlinks==closes&&!fd_active);
  assert(fx_nvm_virtual_status(&s,1,0)==(mode<=1?FX_NVM_STATUS_VIRTUAL:FX_NVM_STATUS_VOLATILE));
  assert(fx_nvm_virtual_activate(&s,&io,NULL,0)==FX_OK&&mkdirs==2);
  assert(fx_nvm_virtual_write(&s,blk,data,sz));failalloc=1;assert(fx_nvm_virtual_poll_flush(&s,400,1)==FX_BUDGET);assert(s.dirty_count==1&&s.write_errors==1&&!fd_active&&!len[0]&&!len[1]);
  write_interrupt=1;assert(fx_nvm_virtual_poll_flush(&s,500,1)==FX_OK&&!s.dirty_count&&!write_interrupt&&!fd_active);
  assert(len[0]==sizeof(FxNvmRecordHeader)+sz&&len[1]==len[0]);
  FxNvmRecordHeader a,b;memcpy(&a,files[1],sizeof a);memcpy(&b,files[0],sizeof b);assert(a.generation==1&&b.generation==2&&a.block_id==blk&&b.block_id==blk);
  assert(!memcmp(files[1]+sizeof a,data,sz)&&!memcmp(files[0]+sizeof b,newer,sz));
  unsigned char buf[512];assert(fx_nvm_virtual_read(&s,blk,buf,sz)&&!memcmp(buf,newer,sz));
  assert(fx_nvm_virtual_clear(&s,NULL,0)==FX_OK&&!len[0]&&!len[1]&&!s.dirty_count);
 }
 printf("PASS 500 NVM probe/open/close/unlink outcomes, four-digit FAT names, snapshot allocation recovery, concurrent fixed-size writes during card IO, BUSY nested flush and generation checks\n");return 0;
}
