#include "fenestra_module_manager.h"
#include "fenestra_extensions.h"
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>
#define ROUNDS 12000u
static FxModuleManager m;
static pthread_barrier_t begin,end;
static FxResult filter_result,account_result;
static void *ma(void*c,uint32_t n){(void)c;return calloc(1,n);}
static void mf(void*c,void*p){(void)c;free(p);}
static void *native_alloc(uint32_t n,uint32_t flags){(void)flags;return calloc(1,n);}
static void native_free(void*p){free(p);}
FxExtensionDomain*fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static FxResult open_(void*c){(void)c;return FX_EMPTY;}
static FxResult next_(void*c,FxModuleDirectoryEntry*e){(void)c;(void)e;return FX_EMPTY;}
static FxResult close_(void*c){(void)c;return FX_OK;}
static FxResult read_(void*c,const char*n,uint8_t*p,uint32_t cap,uint32_t*out){(void)c;(void)n;(void)p;(void)cap;*out=0;return FX_EMPTY;}
static FxResult rename_(void*c,const char*a,const char*b){(void)c;(void)a;(void)b;return FX_EMPTY;}
int main(void){
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)native_alloc,.bytes=1},{.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)native_free,.bytes=1}};
 FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};
 FxModuleManagerIO io={.directory={NULL,open_,next_,close_,read_},.rename=rename_,.memory={NULL,ma,mf},.index_budget=1<<20};

 assert(fx_module_manager_init(&m,&platform,&io,0)==FX_OK);
 unsigned verified=0;
 for(unsigned i=0;i<1024;i++){
    unsigned cp=0x10000u+((i*104729u)%0x100000u);
    char q[8]={'x',(char)(0xf0u|(cp>>18)),(char)(0x80u|((cp>>12)&63u)),(char)(0x80u|((cp>>6)&63u)),(char)(0x80u|(cp&63u)),'y',0};
    assert(fx_module_manager_filter(&m,q,7)==FX_OK);
    assert(!strcmp(m.filter,q)&&m.page==0);
    FxUiControl controls[FX_UI_CONTROLS];unsigned count=0,rev=0;
    assert(fx_ui_snapshot(&m.ui,controls,FX_UI_CONTROLS,&count,&rev)==FX_OK);
    unsigned found=0;
    for(unsigned j=0;j<count;j++)if(controls[j].id==FX_MANAGER_SEARCH){assert(!strcmp(controls[j].text,q));found++;}
    assert(found==1);verified++;
 }
 assert(fx_module_manager_filter(&m,"",1)==FX_OK && !m.filter[0]);
 fx_module_index_destroy(&m.index);
 printf("PASS %u supplementary-plane UTF-8 normal module-list search queries, full round-trip to native UI search value and reset\n",verified);
}
