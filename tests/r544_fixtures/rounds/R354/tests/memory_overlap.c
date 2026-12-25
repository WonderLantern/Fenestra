#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdint.h>
static _Alignas(64) uint8_t src[1024],a[1024],b[1024];
int main(void){
 unsigned move_count=0,cmp_count=0;
 for(unsigned align=0;align<8;align++)for(unsigned n=0;n<=256;n++){
  for(int delta=-64;delta<=64;delta++){
   unsigned off=256+align,dst=off+delta;
   for(unsigned i=0;i<1024;i++)src[i]=a[i]=(uint8_t)(i*13u^(i>>3)^n^align);
   // Independent snapshot oracle for all overlap directions, entire canary region checked.
   for(unsigned i=0;i<n;i++)a[dst+i]=src[off+i];
   memcpy(b,src,sizeof b);
   assert(fx_memmove(b+dst,b+off,n)==b+dst&&!memcmp(a,b,sizeof a));move_count++;
  }
  for(unsigned other=0;other<8;other++){
   for(unsigned i=0;i<n;i++)a[128+align+i]=b[128+other+i]=(uint8_t)(i*17u^n);
   assert(fx_memcmp(a+128+align,b+128+other,n)==0);cmp_count++;
   for(unsigned j=0;j<n;j++){
    unsigned at=128+other+j;uint8_t prev=b[at];b[at]=prev^0x80;
    int expected=(int)prev-(int)b[at];int found=fx_memcmp(a+128+align,b+128+other,n);
    assert(found==expected);b[at]=prev;cmp_count++;
   }
  }
 }
 printf("PASS %u independent memmove full-canary overlap cases, %u exact memcmp aligned/misaligned first-difference cases\n",move_count,cmp_count);
}
