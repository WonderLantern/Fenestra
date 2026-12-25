#include "fenestra_module_manager.h"
#include "module_fixture.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define NMOD 45
static FxModuleManager m;
static unsigned cursor,open_count,close_count,read_count,rename_count,opened;
static unsigned enabled[NMOD],removed[NMOD],fault_mode;static FxResult fail_read;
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
static FxResult read_(void*c,const char*f,uint8_t*p,uint32_t cap,uint32_t*n){(void)c;assert(id_for(f)>=0&&cap>=N);read_count++;if(fail_read&&id_for(f)==0){FxResult r=fail_read;fail_read=FX_OK;return r;}memcpy(p,pkg,N);*n=N;return FX_OK;}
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
 for(unsigned i=0;i<NMOD;i++)enabled[i]=1;enabled[0]=0;
 make_wlm(pkg,fx_module_portable_identity,2);put64(pkg+108,FX_SDK_QUERY);fx_sha256(pkg+128,N-128,pkg+56);
 FxModuleManagerIO io={.directory={0,open_,next,close_,read_},.rename=rename_,.current=current,.memory={0,al,fr},.index_budget=1<<20};
 assert(fx_module_manager_init(&m,&platform,&io,0)==FX_OK);assert(fx_module_manager_scan(&m)==FX_OK&&m.count==NMOD&&read_count==NMOD-1&&open_count==1&&close_count==1);
 unsigned slot;assert(fx_module_index_find(&m.index,"alpha00",&slot)==FX_OK&&!m.entries[slot].enabled&&!m.entries[slot].error);
 FxResult failure=seed%3==0?FX_BUDGET:seed%3==1?FX_IO:FX_CLOSE;
 fail_read=failure;assert(fx_module_manager_enable(&m,slot,1)==failure&&!fail_read&&!rename_count&&!enabled[0]&&m.error==failure);
 assert(!m.entries[slot].enabled&&!m.entries[slot].valid);
 if(failure==FX_BUDGET){assert(!m.entries[slot].error&&!m.uncertain);assert(fx_module_manager_enable(&m,slot,1)==FX_OK&&enabled[0]&&rename_count==1);}
 else if(failure==FX_IO){assert(m.entries[slot].error==FX_IO&&!m.uncertain);assert(fx_module_manager_scan(&m)==FX_OK&&fx_module_index_find(&m.index,"alpha00",&slot)==FX_OK&&!m.entries[slot].error);assert(fx_module_manager_enable(&m,slot,1)==FX_OK&&enabled[0]&&rename_count==1);}
 else{assert(m.entries[slot].error==FX_CLOSE&&m.uncertain);assert(fx_module_manager_scan(&m)==FX_CLOSE&&!rename_count);}
 unsigned other;assert(fx_module_index_find(&m.index,"beta00",&other)==FX_OK&&m.entries[other].valid&&m.entries[other].enabled);
 printf("seed=%u PASS parked module enabling reread refusal/recovery, no erroneous rename, unrelated valid entry retained\n",seed);
}
