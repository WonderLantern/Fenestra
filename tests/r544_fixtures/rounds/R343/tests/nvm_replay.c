#include "fenestra_nvm_virtual.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxNvmVirtualStore s;
static unsigned latest,mode,phase,hit,blk,sz,pos;
static int active;
static unsigned char files[2][1024],original[512],newest[512],replacement[512],ram[512];static unsigned len[2];
static unsigned crc_step(unsigned crc,const void *data,unsigned n){const unsigned char*p=data;for(unsigned i=0;i<n;i++){crc^=p[i];for(unsigned b=0;b<8;b++)crc=(crc&1)?(crc>>1)^0xedb88320u:crc>>1;}return crc;}
static void rec(unsigned slot,unsigned gen,const unsigned char*data,const FxNvmVirtualIO*io){FxNvmRecordHeader h={.magic={'F','N','V','M'},.version=1,.header_bytes=72,.generation=gen,.block_id=blk,.payload_bytes=sz};memcpy(h.target_sha256,io->target_sha256,32);h.crc32=~crc_step(crc_step(~0u,&h,offsetof(FxNvmRecordHeader,crc32)),data,sz);memcpy(files[slot],&h,sizeof h);memcpy(files[slot]+sizeof h,data,sz);len[slot]=sizeof h+sz;}
static int idx(const char*p){char name[64];for(unsigned i=0;i<2;i++){snprintf(name,sizeof name,"A:\\FENESTRA\\NVM\\ABC123\\B_%04X.%u",blk,i);if(!strcmp(name,p))return i;}abort();}
static void *al(uint32_t n,uint32_t flags){(void)flags;if(phase==0&&mode==4&&active==(int)(10+latest)&&!hit){hit++;return NULL;}return malloc(n);}
static void fr(void*p){free(p);}
static uint32_t mk(const char*p){(void)p;return 0;}
static int32_t op(const char*p,uint32_t f,uint32_t attr){(void)attr;assert(!active);int i=idx(p);if(phase==0&&mode==1&&(unsigned)i==latest&&!f&&!hit){hit++;return -7;}if(!f&&!len[i])return (int32_t)0x80000010u;assert(f==0||f==0x301);if(f)len[i]=0;pos=0;return active=10+i;}
static uint32_t rd(int32_t fd,void*p,uint32_t n,uint32_t*got){assert(fd==active);unsigned i=fd-10;if(phase==0&&mode==2&&i==latest&&!hit){hit++;return 3;}unsigned m=len[i]-pos;if(m>n)m=n;memcpy(p,files[i]+pos,m);pos+=m;*got=m;return 0;}
static uint32_t wr(int32_t fd,const void*p,uint32_t n,uint32_t*put,void*q){(void)q;assert(fd==active&&phase==1);unsigned i=fd-10;assert(pos+n<=sizeof files[i]);memcpy(files[i]+pos,p,n);pos+=n;len[i]=pos;*put=n;return 0;}
static uint32_t cl(int32_t fd){assert(fd==active);active=0;if(phase==0&&mode==3&&fd==(int)(10+latest)&&!hit){hit++;return 8;}return 0;}
static uint32_t un(const char*p){len[idx(p)]=0;return 0;}
int main(void){
 unsigned defect=0,control=0;
 for(unsigned k=0;k<180;k++)for(latest=0;latest<2;latest++)for(mode=0;mode<5;mode++){
  memset(&s,0,sizeof s);active=hit=phase=0;blk=0x100+k;sz=1+k%511;
  for(unsigned i=0;i<sz;i++){original[i]=i+k;newest[i]=original[i]^0x55;replacement[i]=original[i]^0xaa;}
  FxNvmVirtualIO io={.allocate=al,.release=fr,.open=op,.read=rd,.write=wr,.close=cl,.unlink=un,.mkdir=mk,.drive='A',.tag6="ABC123",.target_sha256={1,2,3}};
  rec(latest,2,newest,&io);rec(latest^1,1,original,&io);
  FxNvmReplaySpec spec={blk,sz,(uintptr_t)ram};
  assert(fx_nvm_virtual_activate(&s,&io,&spec,1)==FX_OK&&s.slot_count==1&&s.card_healthy==1);
  assert(hit==(mode!=0));assert(!memcmp(ram,mode?original:newest,sz));
  assert(s.slots[0].generation==(mode?1:2));
  phase=1;assert(fx_nvm_virtual_write(&s,blk,replacement,sz)&&fx_nvm_virtual_poll_flush(&s,500,1)==FX_OK);
  FxNvmRecordHeader hdr;unsigned dst=mode?latest:latest^1;memcpy(&hdr,files[dst],sizeof hdr);assert(hdr.generation==(mode?2:3)&&!memcmp(files[dst]+sizeof hdr,replacement,sz));assert(hdr.crc32==~crc_step(crc_step(~0u,&hdr,offsetof(FxNvmRecordHeader,crc32)),replacement,sz));
  if(mode)defect++;else control++;
  assert(fx_nvm_virtual_clear(&s,NULL,0)==FX_OK);
 }
 printf("REPRO %u latest valid slot read/open/close/allocation uncertainty returns healthy old replay and overwrites latest with same generation; %u healthy controls pick newest and commit next generation\n",defect,control);
}
