#include "fenestra_native_text.h"
#include <sys/mman.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
static FxNativePage *page;
static void *row_obj,*val_obj,*content;
static FxNativeUi *ui;
static unsigned count,fail_on,release_count,disabled_row,disabled_val,set_id,last_align;
static int16_t right;
static void*current(void){return page;}
static void*row_lookup(uint32_t id,void*p){assert(id==ui->row_base&&p==content);return row_obj;}
static void*value_lookup(void*p,uint32_t child){assert(p==row_obj&&child==42);return val_obj;}
static void disable(void*p,uint32_t v){assert(v<=1);if(p==row_obj)disabled_row=v;else{assert(p==val_obj);disabled_val=v;}}
static void set_text(void*p,uint32_t id,uint32_t source){assert(p==val_obj&&source==2);set_id=id;}
static uint32_t release_text(void*p){assert(p==row_obj||p==val_obj);release_count++;return 1;}
static void align_(void*p,uint32_t a){assert(p==val_obj);last_align=a;}
static void row_draw(void){}
static void bounds(void*p,int16_t*b){assert(p==row_obj||p==val_obj);b[0]=0;b[1]=0;b[2]=right;b[3]=32;}
static int units(const uint16_t*s){int n=0;while(*s){if(*s>=0xd800&&*s<=0xdbff){assert(s[1]>=0xdc00&&s[1]<=0xdfff);s++;}else assert(*s<0xdc00||*s>0xdfff);n++;s++;}return n*7;}
static uint32_t measure(void*p,int16_t*d){assert(p==row_obj||p==val_obj);if(++count==fail_on)return 0;d[0]=units(p==row_obj?ui->row_labels[0]:ui->row_values[0]);d[1]=14;return 1;}
int main(void){
 char*mem=mmap((void*)0xa00200000ULL,0x10000,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED_NOREPLACE,-1,0);assert(mem!=MAP_FAILED);
 page=(void*)mem;row_obj=mem+0x1000;val_obj=mem+0x2000;content=mem+0x3000;page->content=(uintptr_t)content;
 ui=calloc(1,sizeof(*ui));assert(ui);ui->row_base=100;ui->text_base=200;
 ((uintptr_t*)((char*)row_obj+0x48))[0]=(uintptr_t)row_draw;
 uint32_t label=ui->text_base+FX_NATIVE_UI_ROW_LABELS,value=ui->text_base+FX_NATIVE_UI_ROW_VALUES;
 ((uint32_t*)row_obj)[2]=label;((uint32_t*)row_obj)[3]=2;
 FxNativeTextProfile p={.current_page=(uintptr_t)current,.row_lookup=(uintptr_t)row_lookup,.value_lookup=(uintptr_t)value_lookup,.set_disabled=(uintptr_t)disable,.set_text=(uintptr_t)set_text,.release_text=(uintptr_t)release_text,.row_draw=(uintptr_t)row_draw,.value_child=42,.row_bytes=0x100,.value_bytes=0x100,.set_alignment=(uintptr_t)align_,.measure=(uintptr_t)measure,.bounds=(uintptr_t)bounds};
 unsigned failure=0,recovery=0,narrow=0;
 for(unsigned trial=0;trial<128;trial++){
  memset(ui->labels[0],0,sizeof(ui->labels[0]));memset(ui->values[0],0,sizeof(ui->values[0]));
  unsigned nl=8+trial%17,nv=6+(trial*5)%19;
  for(unsigned i=0;i<nl;i++)ui->labels[0][i]='A'+i%26;
  for(unsigned i=0;i<nv;i++)ui->values[0][i]='a'+i%26;
  ui->labels[0][2]=0xd83d;ui->labels[0][3]=0xde00;
  right=42+trial%100;int width=right-16;
  for(unsigned f=1;f<=2;f++){
   count=0;fail_on=f;
   assert(fx_native_text_prepare(&p,page,ui->row_base,label,value,trial%2,ui)==FX_STATE);
   assert(count==2 && release_count>0 && set_id==value && last_align==2);
   failure++;
   count=0;fail_on=0;
   assert(fx_native_text_prepare(&p,page,ui->row_base,label,value,trial%2,ui)==FX_OK);
   int l=units(ui->row_labels[0]),r=units(ui->row_values[0]);assert(l+r<=width-((l&&r)?16:0));
   assert(!disabled_row==(trial%2!=0) && disabled_row==disabled_val);
   assert(ui->labels[0][2]==0xd83d&&ui->labels[0][3]==0xde00&&ui->values[0][0]=='a');recovery++;
  }
  right=32;count=0;fail_on=0;assert(fx_native_text_prepare(&p,page,ui->row_base,label,value,1,ui)==FX_OK&&!count);
  assert(!memcmp(ui->row_labels[0],ui->labels[0],sizeof(ui->labels[0]))&&!memcmp(ui->row_values[0],ui->values[0],sizeof(ui->values[0])));narrow++;
 }
 printf("PASS %u transient measurement errors, %u fresh source recovery and %u narrow-layout controls\n",failure,recovery,narrow);
 free(ui);munmap(mem,0x10000);
}
