#include "fenestra_nvm_virtual.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
enum { N=32, IDS=64, TRIALS=256 };
static unsigned present[IDS+1][2], opened[IDS+1][2], deleted[IDS+1][2], live, total_open, total_delete;
static void *alloc_(uint32_t n,uint32_t flags){(void)flags;void *p=malloc(n);if(p)live++;return p;}
static void free_(void *p){assert(live);live--;free(p);}
static unsigned parse(const char *path, unsigned *slot){
  const char *leaf=strrchr(path,'\\'); assert(leaf);
  unsigned id=0; int n=0;
  assert(sscanf(leaf,"\\B_%x.%u%n",&id,slot,&n)==2);
  assert(leaf[n]==0&&id>0&&id<=IDS&&*slot<=1);
  return id;
}
static int32_t open_(const char *p,uint32_t flags,uint32_t attr){
  (void)flags;(void)attr; unsigned s,id=parse(p,&s);
  opened[id][s]++;total_open++;
  return present[id][s]?(int32_t)(2*id+s):(int32_t)0x80000010u;
}
static uint32_t read_(int32_t fd,void*p,uint32_t n,uint32_t *a){(void)fd;(void)p;(void)n;*a=0;return 0;}
static uint32_t write_(int32_t fd,const void*p,uint32_t n,uint32_t*a,void*r){(void)fd;(void)p;(void)r;*a=n;return 0;}
static uint32_t close_(int32_t fd){assert(fd>0);return 0;}
static uint32_t unlink_(const char *p){unsigned s,id=parse(p,&s);assert(present[id][s]);present[id][s]=0;deleted[id][s]++;total_delete++;return 0;}
int main(void){
 unsigned tested=0;
 for(unsigned trial=0;trial<TRIALS;trial++){
  FxNvmVirtualStore st={0};FxNvmVirtualIO io={.allocate=alloc_,.release=free_,.open=open_,.read=read_,.write=write_,.close=close_,.unlink=unlink_,.drive='A',.tag6="123abc"};
  assert(fx_nvm_virtual_activate(&st,&io,NULL,0)==FX_OK);
  unsigned tracked=1+trial%N, overlap=trial%(tracked+1), specs_n=N;
  FxNvmReplaySpec specs[N]; unsigned char seen[IDS+1]={0};
  unsigned char data[8]={1,2,3,4,5,6,7,8}, got[8]={0};
  memset(present,0,sizeof present);memset(opened,0,sizeof opened);memset(deleted,0,sizeof deleted);
  for(unsigned k=1;k<=tracked;k++){assert(fx_nvm_virtual_write(&st,k,data,sizeof data));assert(fx_nvm_virtual_read(&st,k,got,sizeof got)&&!memcmp(got,data,sizeof data));seen[k]=1;}
  for(unsigned k=0;k<specs_n;k++){
    unsigned id=k<overlap?k+1:tracked+k-overlap+1;
    assert(id<=IDS);specs[k]=(FxNvmReplaySpec){.block_id=id,.bytes=sizeof data};seen[id]=1;
  }
  for(unsigned k=1;k<=IDS;k++)for(unsigned s=0;s<2;s++)present[k][s]=((trial+k+s)%3)!=0;
  unsigned prior[IDS+1][2];memcpy(prior,present,sizeof prior);
  assert(fx_nvm_virtual_clear(&st,specs,specs_n)==FX_OK);
  assert(live==0);
  assert(atomic_load(&st.dirty_count)==0);
  assert(fx_nvm_virtual_status(&st,1,0)==FX_NVM_STATUS_CLEARED);
  for(unsigned k=1;k<=IDS;k++)for(unsigned s=0;s<2;s++){
     assert(opened[k][s]==seen[k]);
     assert(deleted[k][s]==(seen[k]&&prior[k][s]));
     assert(present[k][s]==(prior[k][s]&&!seen[k]));
     tested++;
  }
  for(unsigned k=1;k<=tracked;k++)assert(!fx_nvm_virtual_read(&st,k,got,sizeof got));
 }
 printf("PASS %u ordinary synthetic settings-clear sessions, %u exact tracked/untracked record checks, %u mock opens, %u mock deletes, no filesystem or hardware I/O\n",TRIALS,tested,total_open,total_delete);
}
