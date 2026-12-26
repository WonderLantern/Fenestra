#include "fenestra_module_manager.h"
#include "fenestra_accounting.h"
#include "../../R50/tests/module_fixture.h"
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include <pthread.h>
#undef memcpy
#undef memset
#undef memcmp
#include <string.h>
static FxModuleManager m;
static FxAccountState ledger;
static FxAccountRow index_row,package_row;
static unsigned count=64,position,opens,closes,reads,renames,paused;
static uint8_t package[N];
static pthread_barrier_t entered,resume;
static unsigned seed;
static void*alloc(uint32_t n,uint32_t flags){assert(!flags&&n);return calloc(1,n);}
static void rel(void*p){free(p);}
static void*al(void*c,uint32_t n){(void)c;return alloc(n,0);}
static void fr(void*c,void*p){(void)c;rel(p);}
static FxResult op(void*c){(void)c;opens++;position=0;return FX_OK;}
static FxResult next(void*c,FxModuleDirectoryEntry*e){(void)c;if(paused&&position==1){pthread_barrier_wait(&entered);pthread_barrier_wait(&resume);}if(position==count)return FX_EMPTY;unsigned k=position++;memset(e,0,sizeof *e);snprintf(e->name,sizeof e->name,"%s-%03u.%s",k%3?"beta":"alpha",k,k%2?"wlm":"wlm.disabled");e->bytes=N;return FX_OK;}
static FxResult cl(void*c){(void)c;closes++;return FX_OK;}
static FxResult read_(void*c,const char*f,uint8_t*out,uint32_t cap,uint32_t*got){(void)c;assert(strstr(f,".wlm"));reads++;*got=cap<N?cap:N;memcpy(out,package,*got);return FX_OK;}
static FxResult rename_(void*c,const char*a,const char*b){(void)c;(void)a;(void)b;renames++;return FX_OK;}
static FxNamedBinding bind[]={
 {.name="rtos.memory.allocate",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)alloc},
 {.name="rtos.memory.release",.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1,.address=(uintptr_t)rel}};
static FxPlatform p={.abi=1,.count=2,.bindings=bind,.module_identity={7}};
static void*scan(void*p){(void)p;assert(fx_module_manager_scan(&m)==FX_OK);return 0;}
static void check_filter(const char *q,unsigned kind){
 unsigned total=0,expected[64];
 for(unsigned k=0;k<count;k++)if(kind==0||(kind==1&&k%3==0)||(kind==2&&k%3!=0)){expected[total++]=k;}
 assert(fx_module_manager_filter(&m,q,strlen(q)+1)==FX_OK&&m.filtered_count==total&&m.page==0&&!m.ui_pending);
 for(unsigned page=0;page<(total?((total+9)/10):1);page++){
  assert(fx_module_manager_page(&m,page)==FX_OK&&m.page==page);
  unsigned start=page*10,n=total-start;if(n>10)n=10;assert(m.view_count==n);
  for(unsigned j=0;j<n;j++){unsigned k=expected[start+j];char id[32];snprintf(id,sizeof id,"%s-%03u",k%3?"beta":"alpha",k);assert(!strcmp(m.entries[m.view_slots[j]].id,id));}
 }
}
int main(int argc,char**argv){seed=argc>1?atoi(argv[1]):1;make_wlm(package,fx_module_portable_identity,2);
 FxModuleManagerIO io={.directory={.open=op,.next=next,.close=cl,.read=read_},.rename=rename_,.memory={0,al,fr}};
 assert(fx_module_manager_init(&m,&p,&io,0)==FX_OK);
 assert(fx_module_manager_scan(&m)==FX_OK&&m.count==64&&!m.accounting_ready&&m.index.bytes);
 assert(fx_account_init(&ledger,1,seed,(FxIndexMemory){0,al,fr})==FX_OK);
 assert(fx_account_register_static(&ledger,&index_row,"module.indexes",FX_ACCOUNT_MANAGED,0)==FX_OK);
 assert(fx_account_register_static(&ledger,&package_row,"module.inspect",FX_ACCOUNT_MANAGED,0)==FX_OK);
 FxAllocationObserver a=fx_account_observer(&index_row),b=fx_account_observer(&package_row);
 count=31;paused=1;pthread_barrier_init(&entered,0,2);pthread_barrier_init(&resume,0,2);
 pthread_t t;assert(!pthread_create(&t,0,scan,0));pthread_barrier_wait(&entered);
 assert(fx_module_manager_account(&m,a,b)==FX_OK&&m.accounting_ready==2&&index_row.used==0);
 pthread_barrier_wait(&resume);assert(!pthread_join(t,0));paused=0;assert(m.count==31&&m.accounting_ready==3&&index_row.used==m.index.bytes&&index_row.retained==0);
 assert(fx_module_manager_account(&m,a,b)==FX_OK&&index_row.used==m.index.bytes);
 count=64;assert(fx_module_manager_scan(&m)==FX_OK&&m.count==64&&index_row.used==m.index.bytes);
 unsigned read_before=reads,open_before=opens;
 for(unsigned i=0;i<100;i++){check_filter(i%2?"ALPHA":"aLpHa",1);check_filter("bETa",2);check_filter("nonexistent",3);check_filter("",0);}
 assert(reads==read_before&&opens==open_before&&!renames&&closes==opens);
 fx_module_manager_shutdown(&m);assert(m.shutdown&&m.index.retained&&index_row.retained==m.index.bytes&&index_row.used==m.index.bytes);
 printf("seed=%u logical scan/retained accounting handoff and 400 independent filter/page projections PASS\n",seed);
}
