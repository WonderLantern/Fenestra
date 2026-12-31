#include "fenestra_module_manager.h"
#include "module_fixture.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define NMOD 45
static FxModuleManager m;
static unsigned cursor,open_count,close_count,read_count,rename_count,opened;
static unsigned enabled[NMOD],removed[NMOD],fault_mode;
static uint8_t pkg[N];
static const char*prefix[]={"alpha","beta","gamma"};
static void name_for(char *s,unsigned idx,int ext){snprintf(s,FX_MODULE_FILE_BYTES,"%s%02u%s",prefix[idx/15],idx%15,ext?(enabled[idx]?".wlm":".wlm.disabled"):"");}
static int id_for(const char *s){
 char expected[FX_MODULE_FILE_BYTES];
 for(unsigned i=0;i<NMOD;i++){name_for(expected,i,1);if(!strcmp(s,expected))return i;}
 return -1;
}
static FxResult open_(void*c){(void)c;assert(!opened);opened=1;cursor=0;open_count++;return FX_OK;}
static FxResult next(void*c,FxModuleDirectoryEntry*e){(void)c;assert(opened);if(fault_mode==1&&cursor>=10)return FX_BUSY;while(cursor<NMOD&&removed[cursor])cursor++;if(cursor==NMOD)return FX_EMPTY;if(fault_mode==1&&cursor>=10)return FX_BUSY;memset(e,0,sizeof *e);name_for(e->name,cursor++,1);e->bytes=N;return FX_OK;}
static FxResult close_(void*c){(void)c;assert(opened);close_count++;if(fault_mode==2)return FX_CLOSE;opened=0;return FX_OK;}
static FxResult read_(void*c,const char*f,uint8_t*p,uint32_t cap,uint32_t*n){(void)c;assert(id_for(f)>=0&&cap>=N);read_count++;memcpy(p,pkg,N);*n=N;return FX_OK;}
static FxResult rename_(void*c,const char*a,const char*b){
 (void)c;int id=id_for(a);assert(id>=0&&!opened);enabled[id]=!enabled[id];char expected[FX_MODULE_FILE_BYTES];name_for(expected,id,1);assert(!strcmp(b,expected));rename_count++;return FX_OK;
}
static uint32_t current(void*c,const char*id){(void)c;return id[0]=='a';}
static void*al(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void fr(void*c,void*p){(void)c;free(p);}
static void*heap(uint32_t n,uint32_t f){(void)f;return calloc(1,n);}
static void release(void*p){free(p);}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)heap,.bytes=1},{.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)release,.bytes=1}};
static FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
static FxUiControl get(unsigned id,uint32_t*rev){
 FxServiceRequest q={.operation=FX_S_UI,.arg={FX_UI_GET,id}};FxServiceReply r;
 assert(fx_platform_dispatch(&m.ui,&q,&r)==FX_OK&&r.bytes==sizeof(FxUiControl));FxUiControl c;memcpy(&c,r.data,sizeof c);*rev=r.value[0];return c;
}
static void input(unsigned id,unsigned ev,unsigned value){uint32_t rev;FxUiControl c=get(id,&rev);assert(fx_ui_route_observed(&m.ui,&c,rev,ev,value)==FX_OK);}
static void search(const char*s){uint32_t rev;FxUiControl c=get(FX_MANAGER_SEARCH,&rev);assert(fx_ui_route_text_observed(&m.ui,&c,rev,s,strlen(s)+1)==FX_OK);}
static void row(const char*s){assert(m.view_count&&strcmp(m.rows[0].id,s)==0);}
int main(int argc,char**argv){
 unsigned seed=argc>1?atoi(argv[1]):1;
 for(unsigned i=0;i<NMOD;i++)enabled[i]=1;
 make_wlm(pkg,fx_module_portable_identity,2);put64(pkg+108,FX_SDK_QUERY);fx_sha256(pkg+128,N-128,pkg+56);
 FxModuleManagerIO io={.directory={0,open_,next,close_,read_},.rename=rename_,.current=current,.memory={0,al,fr},.index_budget=1<<20};
 assert(fx_module_manager_init(&m,&platform,&io,0)==FX_OK);assert(fx_module_manager_scan(&m)==FX_OK&&m.count==NMOD&&read_count==NMOD&&open_count==1&&close_count==1);
 assert(fx_module_manager_freeze(&m)==FX_OK);fx_module_manager_ready(&m);assert(m.activated&&!m.loading);row("alpha00");
 for(unsigned round=0;round<100;round++){
  FxManagedModule *prior=m.entries;unsigned opens_before=open_count,closes_before=close_count;
  unsigned idx=(round+seed)%15;
  removed[idx]=!removed[idx];int wanted=!removed[idx];
  unsigned slot;assert(fx_module_index_find(&m.index,m.entries[idx].id,&slot)==FX_OK);
  unsigned prior_present=m.entries[slot].present;assert(prior_present!=wanted);
  fault_mode=1;input(3,FX_INPUT_ACTIVATE,0);fx_module_manager_tick(&m);
  assert(m.entries==prior&&m.count==NMOD&&m.entries[slot].present==prior_present&&m.scan_requested&&m.error==FX_BUSY&&open_count==opens_before+1&&close_count==closes_before+1&&!opened);
  fault_mode=0;fx_module_manager_tick(&m);
  assert(!m.scan_requested&&!m.error&&m.count==NMOD&&open_count==opens_before+2&&close_count==closes_before+2&&!opened);
  char id[FX_MODULE_FILE_BYTES];name_for(id,idx,0);assert(fx_module_index_find(&m.index,id,&slot)==FX_OK&&m.entries[slot].present==wanted&&m.entries[slot].current);
  if(idx<10){uint32_t rev;FxUiControl c=get(4+idx,&rev);assert(c.flags&FX_UI_VISIBLE);assert(!!(c.flags&FX_UI_ENABLED)==wanted);if(!wanted)assert(!strcmp(c.text,"Not on card"));}
 }
 // Uncertain directory close is a legitimate native I/O failure. Keep the last committed snapshot and reject new IO.
 FxManagedModule *prior=m.entries;removed[15]=1;unsigned slot;assert(fx_module_index_find(&m.index,"beta00",&slot)==FX_OK&&m.entries[slot].present);
 fault_mode=2;unsigned opens_before=open_count;input(3,FX_INPUT_ACTIVATE,0);fx_module_manager_tick(&m);
 assert(m.uncertain&&m.error==FX_CLOSE&&m.entries==prior&&m.entries[slot].present&&opened&&open_count==opens_before+1);
 uint32_t rev;FxUiControl refresh=get(3,&rev);assert((refresh.flags&FX_UI_VISIBLE)&&!(refresh.flags&FX_UI_ENABLED));
 assert(fx_module_manager_scan(&m)==FX_CLOSE&&open_count==opens_before+1);
 assert(fx_module_manager_filter(&m,"beta",5)==FX_OK&&m.filtered_count==15);
 printf("seed=%u 100 transient directory retry/snapshot/retained identity controls plus close-uncertainty passed\n",seed);
}
