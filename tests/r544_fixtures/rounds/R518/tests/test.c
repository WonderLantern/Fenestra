#include "fenestra_text.h"
#include <assert.h>
#include <string.h>
#include <stdio.h>
typedef struct{
 unsigned write_chunk,read_chunk,wfail,rfail,wclose,rclose;
 unsigned phase,pos,writes,reads,opens,closes;
 unsigned char store[256];
} Model;
static int32_t open_(void *c,const char *path,uint32_t mode){
 Model*m=c;assert(strcmp(path,FX_TEXT_PATH)==0);assert(mode==FX_TEXT_CREATE||mode==FX_TEXT_READ);
 assert(!m->phase);m->phase=mode;m->pos=0;m->opens++;return 7;
}
static uint32_t write_(void*c,int32_t fd,const void*buf,uint32_t n,uint32_t*done){
 Model*m=c;assert(fd==7&&m->phase==FX_TEXT_CREATE&&n);unsigned take=n<m->write_chunk?n:m->write_chunk;
 assert(m->pos+take<sizeof m->store);memcpy(m->store+m->pos,buf,take);m->pos+=take;*done=take;m->writes++;
 return m->wfail==m->writes?71u:0u;
}
static uint32_t read_(void*c,int32_t fd,void*buf,uint32_t n,uint32_t*done){
 Model*m=c;assert(fd==7&&m->phase==FX_TEXT_READ&&n);unsigned end=sizeof(FX_TEXT_CONTENT)-1u;
 unsigned left=end-m->pos,take=left<n?left:n;if(take>m->read_chunk)take=m->read_chunk;
 memcpy(buf,m->store+m->pos,take);m->pos+=take;*done=take;m->reads++;
 return m->rfail==m->reads?73u:0u;
}
static uint32_t close_(void*c,int32_t fd){
 Model*m=c;assert(fd==7&&m->phase);unsigned phase=m->phase;m->phase=0;m->closes++;
 return phase==FX_TEXT_CREATE?m->wclose:m->rclose;
}
int main(void){
 const unsigned len=sizeof(FX_TEXT_CONTENT)-1;unsigned passes=0,write_errors=0,read_errors=0;
 for(unsigned wc=1;wc<=len;wc+=3)for(unsigned rc=1;rc<=len;rc+=3){
   unsigned wn=(len+wc-1)/wc,rn=(len+rc-1)/rc+1;
   for(unsigned wf=0;wf<=wn;wf++){
    for(unsigned cf=0;cf<2;cf++){
     Model m={.write_chunk=wc,.read_chunk=rc,.wfail=wf,.wclose=cf?79:0};FxTextReport rep={.attempts=9};
     FxTextFiles fs={.context=&m,.open=open_,.write=write_,.read=read_,.close=close_};
     FxResult r=fx_text_write(&fs,&rep);assert(rep.attempts==10&&!m.phase);
     if(wf||cf){assert(r==FX_IO&&rep.state==FX_TEXT_FAILED&&rep.native_error==(wf?71u:79u)&&m.opens==1&&m.closes==1&&!m.reads);write_errors++;}
     else{assert(r==FX_OK&&rep.state==FX_TEXT_SAVED&&m.opens==2&&m.closes==2&&rep.bytes==len);passes++;}
    }
   }
   for(unsigned rf=1;rf<=rn;rf++)for(unsigned cf=0;cf<2;cf++){
      Model m={.write_chunk=wc,.read_chunk=rc,.rfail=rf,.rclose=cf?83:0};FxTextReport rep={0};
      FxTextFiles fs={.context=&m,.open=open_,.write=write_,.read=read_,.close=close_};
      assert(fx_text_write(&fs,&rep)==FX_IO&&rep.state==FX_TEXT_FAILED&&rep.native_error==73&&m.opens==2&&m.closes==2&&!m.phase);read_errors++;
   }
 }
 printf("PASS %u normal transfers, %u first-write/close failure controls, %u first-read/close failure controls\\n",passes,write_errors,read_errors);
}
