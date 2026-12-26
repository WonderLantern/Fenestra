#include "fenestra_module_manager.h"
#include "internal/platform_ui_internal.h"
#include "module_fixture.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define NMOD 45
static FxModuleManager m;
static unsigned cursor,open_count,close_count,read_count,rename_count,opened;
static unsigned enabled[NMOD];
static uint8_t pkg[N];
static const char*prefix[]={"alpha","beta","gamma"};
static void name_for(char *s,unsigned idx,int ext){snprintf(s,FX_MODULE_FILE_BYTES,"%s%02u%s",prefix[idx/15],idx%15,ext?(enabled[idx]?".wlm":".wlm.disabled"):"");}
static int id_for(const char *s){
 char expected[FX_MODULE_FILE_BYTES];
 for(unsigned i=0;i<NMOD;i++){name_for(expected,i,1);if(!strcmp(s,expected))return i;}
 return -1;
}
static FxResult open_(void*c){(void)c;assert(!opened);opened=1;cursor=0;open_count++;return FX_OK;}
static FxResult next(void*c,FxModuleDirectoryEntry*e){(void)c;assert(opened);if(cursor==NMOD)return FX_EMPTY;memset(e,0,sizeof *e);name_for(e->name,cursor++,1);e->bytes=N;return FX_OK;}
static FxResult close_(void*c){(void)c;assert(opened);opened=0;close_count++;return FX_OK;}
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
 assert(fx_module_manager_init(&m,&platform,&io,0)==FX_OK);assert(fx_module_manager_scan(&m)==FX_OK&&m.count==NMOD&&read_count==NMOD&&open_count==1&&close_count==1);row("alpha00");
 // Real queued text during legal activation/loading, manager.ready request while lock busy.
 assert(fx_module_manager_freeze(&m)==FX_OK&&m.loading);search("GaMmA");
 fx_module_manager_tick(&m);assert(m.loading&&!m.filter[0]);
 atomic_store(&m.lock,1);fx_module_manager_ready(&m);assert(m.ready_requested);atomic_store(&m.lock,0);
 fx_module_manager_tick(&m);assert(!m.loading&&!m.ready_requested&&!strcmp(m.filter,"GaMmA")&&m.filtered_count==15);row("gamma00");
 unsigned queued_dropped=0;
 for(unsigned i=0;i<100;i++){
  assert(fx_module_manager_filter(&m,"",1)==FX_OK);row("alpha00");unsigned before=rename_count;unsigned reads_before=read_count;
  // Both native input events were valid against original visible controls when queued.
  search(i%2?"BeTa":"bEtA");input(4,FX_INPUT_CHANGE,0);fx_module_manager_tick(&m);
  assert(m.filtered_count==15&&m.page==0&&rename_count==before&&read_count==reads_before);row("beta00");queued_dropped++;
  input(4,FX_INPUT_CHANGE,0);fx_module_manager_tick(&m);assert(!enabled[15]&&rename_count==before+1);
  input(4,FX_INPUT_CHANGE,1);fx_module_manager_tick(&m);assert(enabled[15]&&rename_count==before+2&&read_count==reads_before+1);
  input(FX_MANAGER_NEXT,FX_INPUT_ACTIVATE,0);input(4,FX_INPUT_CHANGE,0);fx_module_manager_tick(&m);
  assert(m.page==1&&m.view_count==5&&rename_count==before+2);row("beta10");queued_dropped++;
  input(FX_MANAGER_PREVIOUS,FX_INPUT_ACTIVATE,0);fx_module_manager_tick(&m);row("beta00");
  input(4,FX_INPUT_CHANGE,0);
  // Model ordinary concurrent UI reader holding its own lock during manager's legal filter.
  atomic_store(&fxi_owner_ui(&m.ui)->ui_lock,1);assert(fx_module_manager_filter(&m,"gamma",6)==FX_OK&&m.ui_pending);
  atomic_store(&fxi_owner_ui(&m.ui)->ui_lock,0);fx_module_manager_tick(&m);
  assert(!m.ui_pending&&rename_count==before+2&&enabled[30]);row("gamma00");queued_dropped++;
  assert(fx_module_manager_filter(&m,"☃",4)==FX_OK&&m.filtered_count==0&&!m.view_count);
  assert(fx_module_manager_filter(&m,"",1)==FX_OK&&m.filtered_count==NMOD);
 }
 assert(open_count==1&&close_count==1&&!opened&&rename_count==200&&read_count==NMOD+100);
 printf("seed=%u 100 actual manager queued search/paging/toggle/projection contention cycles, %u stale queued toggles rejected PASS\n",seed,queued_dropped);
}
