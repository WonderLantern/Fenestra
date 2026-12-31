#include "fenestra_nvm_virtual.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
static FxNvmVirtualStore s;
static unsigned mode,opens,closes,unlinks,mkdirs,failalloc,write_interrupt,sz,blk,probe_open;
static unsigned char data[512],newer[512],files[2][1024];static unsigned len[2],pos;static int fd_active;
static pthread_barrier_t paused,resume; static _Atomic int suspend_alloc;
static void *al(uint32_t n,uint32_t f){(void)f;if(atomic_exchange(&suspend_alloc,0)){pthread_barrier_wait(&paused);pthread_barrier_wait(&resume);}if(failalloc){--failalloc;return NULL;}return malloc(n);}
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

static void*flush_thread(void *p){int force=(int)(uintptr_t)p;return (void*)(uintptr_t)fx_nvm_virtual_poll_flush(&s,500,force);}
int main(void){
 unsigned trials=0;
 for(unsigned i=0;i<300;i++)for(unsigned force=0;force<2;force++){
  memset(&s,0,sizeof s);memset(len,0,sizeof len);mode=0;opens=closes=unlinks=mkdirs=probe_open=fd_active=0;sz=10+i%200;blk=0x100+i;
  unsigned bigger=sz+111;
  for(unsigned k=0;k<sz;k++)data[k]=(unsigned char)(k*13+i);
  for(unsigned k=0;k<bigger;k++)newer[k]=(unsigned char)(k*7+19+i);
  FxNvmVirtualIO io={.allocate=al,.release=fr,.open=open_,.read=read_,.write=write_,.close=close_,.unlink=unlink_,.mkdir=mkdir_,.now_ms=now_,.drive='B',.tag6="a1b2c3"};
  assert(fx_nvm_virtual_activate(&s,&io,NULL,0)==FX_OK&&fx_nvm_virtual_write(&s,blk,data,sz));
  pthread_barrier_init(&paused,NULL,2);pthread_barrier_init(&resume,NULL,2);atomic_store(&suspend_alloc,1);
  pthread_t t;assert(!pthread_create(&t,NULL,flush_thread,(void*)(uintptr_t)force));
  pthread_barrier_wait(&paused);
  assert(fx_nvm_virtual_write(&s,blk,newer,bigger));
  assert(fx_nvm_virtual_poll_flush(&s,500,0)==FX_BUSY);
  pthread_barrier_wait(&resume);void*res;assert(!pthread_join(t,&res)&&(uintptr_t)res==FX_OK);
  pthread_barrier_destroy(&paused);pthread_barrier_destroy(&resume);
  if(!force){assert(s.dirty_count==1&&!len[1]&&!len[0]);assert(fx_nvm_virtual_poll_flush(&s,501,1)==FX_OK);}
  assert(!s.dirty_count&&!len[0]&&len[1]==sizeof(FxNvmRecordHeader)+bigger);
  FxNvmRecordHeader h;memcpy(&h,files[1],sizeof h);assert(h.generation==2&&h.payload_bytes==bigger);
  assert(!memcmp(files[1]+sizeof h,newer,bigger));
  unsigned char buf[512];assert(fx_nvm_virtual_read(&s,blk,buf,bigger)&&!memcmp(buf,newer,bigger));
  assert(fx_nvm_virtual_clear(&s,NULL,0)==FX_OK);trials++;
 }
 printf("PASS %u true-thread dirty NVM size expansion during snapshot allocation, non-forced deferral/forced retry, exact generation and bytes\n",trials);
}
