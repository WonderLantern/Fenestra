#include "fenestra_overlay_file.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static FxOverlay s;
static FxOverlayActor pub={9,1}, consumer={12,1};
static unsigned char original[17], replacement[17], arena[32];
static char expected[384];
static unsigned opens,reads,closes,reserves,releases,pos,mode;
static int32_t op(void *c,const char *path,uint32_t flags) {
 (void)c; assert(flags==FX_TEXT_READ && !strcmp(path,expected)); opens++;pos=0;
 return mode==1?-72:mode==2?-73:5;
}
static uint32_t rd(void*c,int32_t fd,void *buf,uint32_t bytes,uint32_t *out){
 (void)c;assert(fd==5);reads++;if(mode==3){*out=0;return 88;}
 unsigned n=17-pos;if(n>bytes)n=bytes;if(n>3)n=3;memcpy(buf,replacement+pos,n);pos+=n;*out=n;return 0;
}
static uint32_t cl(void*c,int32_t fd){(void)c;assert(fd==5);closes++;return mode==4?86:0;}
static FxResult reserve(void*c,uint32_t n,FxOverlayAllocation*a){(void)c;assert(n==17);reserves++;if(mode==5)return FX_BUDGET;*a=(FxOverlayAllocation){arena,17,57};return FX_OK;}
static FxResult release(void*c,uint64_t token){(void)c;assert(token==57);releases++;return FX_OK;}
static FxResult check(void*c,uint32_t id,FxOverlayActor a,uint64_t lease,const uint8_t*p,uint32_t n,const uint8_t sha[32]){
 (void)c;(void)sha;assert(id==3&&a.owner==pub.owner&&lease==17&&n==17);
 assert(!memcmp(p,replacement,17)||!memcmp(p,original,17));return FX_OK;
}
int main(void){
 for(unsigned j=0;j<17;j++){original[j]=j;replacement[j]=233-j;}
 const char *prefix[]={"A:\\FENESTRA\\","B:/FENESTRA/","A:/FENESTRA/"};
 const char *names[]={"root/normal.bin","aa\\bb/COM0.bin","a/b\\c/LPT0.bin","CONSOLE/inner.bin","auxiliary/hello.bin","dot.inside.bin/a.txt","a b.bin/d.bin","\xe4\xb8\xad\xe6\x96\x87/inner.bin","\xc2\xa2/\xe2\x82\xac\\\xf0\x9f\x90\xa6.bin"};
 unsigned total=0;
 for(unsigned p=0;p<3;p++)for(unsigned i=0;i<10;i++)for(mode=0;mode<6;mode++) {
  char maxname[256];memset(maxname,'x',255); for(unsigned k=15;k<255;k+=16)maxname[k]=k%3?'\\':'/';maxname[255]=0;
  const char *name=i<9?names[i]:maxname;
  snprintf(expected,sizeof expected,"%s%s",prefix[p],name);
  size_t plen=strlen(prefix[p]);for(size_t k=plen;expected[k];++k)if(expected[k]=='/'||expected[k]=='\\')expected[k]=prefix[p][plen-1];
  opens=reads=closes=reserves=releases=0;
  FxOverlayCardLoad job={0};
  FxOverlayTargetSpec t={.id=3,.publisher=9,.flags=FX_OVERLAY_SAME_SIZE,.max_bytes=17,.original_bytes=17,.original=original,.binding="test.asset"};
  fx_sha256(original,17,t.original_sha256);
  FxOverlayCardImage image={.target=3,.revision=1,.bytes=17};
  memcpy(image.original_sha256,t.original_sha256,32);fx_sha256(replacement,17,image.replacement_sha256);
  fx_overlay_init(&s,1,32,(FxOverlayMemory){NULL,reserve,release},(FxOverlayPolicy){NULL,check});
  assert(fx_overlay_register(&s,&t)==FX_OK&&fx_overlay_activate(&s)==FX_OK);
  FxOverlayCardSource source={.files={.open=op,.read=rd,.close=cl},.directory=prefix[p],.missing_error=(uint32_t)-72};
  FxResult r=fx_overlay_card_begin(&job,&s,pub,&source,name,&image);
  assert(opens==1);
  if(mode==1||mode==2){assert(r==(mode==1?FX_EMPTY:FX_IO)&&!job.open&&!reserves&&!closes);assert(fx_overlay_card_reset(&job)==FX_OK);}
  else if(mode==5){assert(r==FX_BUDGET&&closes==1&&!job.open&&reserves==1&&!releases);assert(fx_overlay_card_reset(&job)==FX_OK);}
  else {
    assert(r==FX_OK&&job.open&&reserves==1);
    unsigned steps=0;
    do {r=fx_overlay_bulk_step(&job.bulk);assert(++steps<=10);}while(r==FX_BUSY);
    if(mode==3){assert(r==FX_IO&&closes==1&&releases==1&&!job.open&&s.phase==FX_OVERLAY_ACTIVE);assert(fx_overlay_card_reset(&job)==FX_OK);}
    else if(mode==4){assert(r==FX_CLOSE&&s.phase==FX_OVERLAY_FAULT&&job.open&&closes==1&&!releases);assert(fx_overlay_card_reset(&job)==FX_BUSY);}
    else {
      assert(r==FX_OK&&steps==7&&!job.open&&closes==1&&reads==7);
      assert(fx_overlay_card_reset(&job)==FX_BUSY);
      assert(fx_overlay_publish(&s,pub,job.bulk.stage,1,17)==FX_OK);
      assert(fx_overlay_card_reset(&job)==FX_OK);
      uint64_t h=0;uint32_t n=0;unsigned char data[17];
      assert(fx_overlay_file_open(&s,consumer,"test.asset",&h,&n)==FX_OK&&n==17);
      assert(fx_overlay_read(&s,consumer,h,data,17,&n)==FX_OK&&n==17&&!memcmp(data,replacement,17));
      assert(fx_overlay_close(&s,consumer,h)==FX_OK);
      assert(fx_overlay_restore(&s,pub,3,2,17)==FX_OK&&releases==1&&!s.retained);
    }
  }
  total++;
 }
 printf("PASS %u legal nested card paths / mixed-separator normalization / missing, IO, partial read, uncertain-close and allocation-fault cases\n",total);
}
