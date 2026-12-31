#include "fenestra.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned char data[65537],output[65553];
typedef struct{unsigned size,split,mode,pos,reads,opened,closed;} State;
static int open_(void*v,const char*path,uint64_t*size){
 State*s=v;assert(!strcmp(path,"fixture.dat")&&!s->opened);s->opened++;
 if(s->mode==1)return -1;
 *size=s->size+(s->mode==2);return 0;
}
static int read_(void*v,uint8_t*dst,uint32_t n,uint32_t*actual){
 State*s=v;assert(s->opened==1&&!s->closed&&n&&n<=65536);s->reads++;
 if(s->reads==2&&(s->mode==3||s->mode==6)){*actual=0;return -1;}
 if(s->reads==2&&s->mode==4){*actual=0;return 0;}
 unsigned count=s->size-s->pos;if(count>n)count=n;if(count>s->split)count=s->split;
 memcpy(dst,data+s->pos,count);s->pos+=count;*actual=count;return 0;
}
static int close_(void*v){State*s=v;assert(s->opened==1&&!s->closed);s->closed++;return s->mode==5||s->mode==6?-1:0;}
int main(void){
 const uint8_t abc[32]={0xba,0x78,0x16,0xbf,0x8f,0x01,0xcf,0xea,0x41,0x41,0x40,0xde,0x5d,0xae,0x22,0x23,0xb0,0x03,0x61,0xa3,0x96,0x17,0x7a,0x9c,0xb4,0x10,0xff,0x61,0xf2,0x00,0x15,0xad};
 unsigned trials=0;
 for(unsigned i=0;i<512;i++)for(unsigned mode=0;mode<7;mode++){
  State s={.size=3+(i*127)%65535,.split=1+(i%511),.mode=mode};
  if(s.split>=s.size)s.split=s.size-1;
  for(unsigned j=0;j<s.size;j++)data[j]=(uint8_t)(13*j+i);
  memset(output,0xa5,sizeof output);
  FxCardIO io={&s,open_,read_,close_};FxCardReceipt out={0};
  FxResult expected=mode==0?FX_OK:mode==2||mode==4?FX_BOUNDS:mode==5?FX_CLOSE:FX_IO;
  assert(fx_card_read_unpinned(&io,"fixture.dat",s.size,output,sizeof output,&out)==expected);
  assert(out.primary==expected&&out.cleanup==(mode>=5?FX_CLOSE:FX_OK)&&s.opened==1&&s.closed==(mode!=1)&&out.read_calls==s.reads);
  if(mode==0){assert(out.bytes==s.size&&!out.verified&&!memcmp(output,data,s.size));}
  else{assert(!out.bytes&&!out.verified);for(unsigned k=0;k<s.size;k++)assert(!output[k]);}
  for(unsigned k=s.size;k<sizeof output;k++)assert(output[k]==0xa5);
  // A clean new request after each failed/healthy independent session.
  memcpy(data,"abc",3);s=(State){.size=3,.split=1+(i&1)};
  assert(fx_card_read(&io,"fixture.dat",3,abc,output,sizeof output,&out)==FX_OK&&out.verified&&out.bytes==3&&!memcmp(output,"abc",3));
  trials++;
 }
 printf("PASS %u read-only card staging cases with independent SHA-256 known-answer control, positive short reads, mid-read error/EOF, close and combined failures exact; no real card access\n",trials);
}
