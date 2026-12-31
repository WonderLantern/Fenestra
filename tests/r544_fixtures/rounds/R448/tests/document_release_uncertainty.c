#include "fenestra_ui_document.h"
#include "fenestra_extensions.h"
#include "fenestra_accounting.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static unsigned live,fail_free;static void*uncertain;static FxAccountRow *row;
static void *al(uint32_t n,uint32_t f){(void)f;void*p=calloc(1,n);if(p)live++;return p;}
static void fr(void*p){assert(live);live--;free(p);}
static FxResult native(void*c,const FxNamedBinding*b,const uint64_t a[8],uint64_t*out){(void)c;if(!strcmp(b->name,"rtos.memory.allocate")){*out=(uintptr_t)al(a[0],a[1]);return *out?FX_OK:FX_BUDGET;}assert(!strcmp(b->name,"rtos.memory.release"));if(fail_free){fail_free--;uncertain=(void*)(uintptr_t)a[0];return FX_IO;}fr((void*)(uintptr_t)a[0]);return FX_OK;}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner*o){(void)o;return NULL;}
static FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
static FxPlatform platform={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings,.io={.call=native}};
static FxResult query(FxPlatformOwner*o,uint64_t*cookie,FxUiDocumentInfo*out){
 FxServiceRequest q={.arg={0,0,FX_DOCUMENT_QUERY,0}};FxServiceReply a;memset(&a,0,sizeof a);
 FxResult r=fx_ui_document_resource(NULL,FX_RESOURCE_CALL,NULL,o,1,cookie,&q,&a);if(r==FX_OK){assert(a.bytes==sizeof(*out));memcpy(out,a.data,sizeof(*out));}return r;
}
static FxResult op(FxPlatformOwner*o,uint64_t*cookie,unsigned cmd,FxUiDocumentRequest req,const char*data,FxServiceReply*out){
 FxServiceRequest q={.arg={0,0,cmd,0},.bytes=sizeof req};memcpy(q.data,&req,sizeof req);if(cmd==FX_DOCUMENT_WRITE){memcpy(q.data+sizeof req,data,req.bytes);q.bytes+=req.bytes;}memset(out,0,sizeof(*out));
 return fx_ui_document_resource(NULL,FX_RESOURCE_CALL,NULL,o,1,cookie,&q,out);
}
static void *ma(void*c,uint32_t n){(void)c;return al(n,0);}
static void mf(void*c,void*p){(void)c;fr(p);}
static FxAllocationObserver obs(FxPlatformOwner*o,const char*name){(void)o;assert(!strcmp(name,"ui.documents"));return fx_account_observer(row);}
int main(void){
 unsigned total=0;
 for(unsigned trial=0;trial<128;trial++){
  FxAccountState account={0};row=NULL;assert(fx_account_init(&account,1,1,(FxIndexMemory){NULL,ma,mf})==FX_OK&&fx_account_get(&account,"ui.documents",FX_ACCOUNT_MANAGED,0,&row)==FX_OK);
  FxPlatformOwner*o=calloc(1,sizeof(*o));assert(o&&fx_platform_init(o,&platform,1,1,FX_SDK_CAPS)==FX_OK);o->account_observer=obs;
  FxUiControl control={.abi=1,.bytes=sizeof(control),.id=1,.kind=FX_UI_DOCUMENT,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.label="Document"};
  FxServiceRequest u={.operation=FX_S_UI,.bytes=sizeof(control),.arg={FX_UI_PUT}};FxServiceReply a;memcpy(u.data,&control,sizeof control);assert(fx_platform_dispatch(o,&u,&a)==FX_OK);
  uint64_t cookie=0;assert(fx_ui_document_resource(NULL,FX_RESOURCE_ATTACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK);
  uint64_t base=atomic_load(&row->used);assert(base&&row->retained==base);
  FxUiDocumentRequest req={.control=1,.bytes=1+trial%60};assert(op(o,&cookie,FX_DOCUMENT_BEGIN,req,NULL,&a)==FX_OK);uint64_t token=a.value[0];uint64_t delta=atomic_load(&row->used)-base;
  assert(delta>req.bytes&&row->retained==base);
  fail_free=1;req=(FxUiDocumentRequest){.control=1,.token=token};assert(op(o,&cookie,FX_DOCUMENT_ABORT,req,NULL,&a)==FX_OK&&!fail_free&&uncertain);
  assert(row->used==base+delta&&row->retained==base+delta);
  // A later independent legal staging allocation/abort still works; the
  // uncertain original native free remains conservatively accounted.
  req=(FxUiDocumentRequest){.control=1,.bytes=19};assert(op(o,&cookie,FX_DOCUMENT_BEGIN,req,NULL,&a)==FX_OK);token=a.value[0];
  req=(FxUiDocumentRequest){.control=1,.token=token};assert(op(o,&cookie,FX_DOCUMENT_ABORT,req,NULL,&a)==FX_OK);
  assert(row->used==base+delta&&row->retained==base+delta);
  assert(fx_ui_document_resource(NULL,FX_RESOURCE_DETACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK&&!cookie);
  // Explicit fixture-only release at proven end of lifetime.
  fr(uncertain);uncertain=NULL;fx_allocation_observe(fx_account_observer(row),(uint32_t)delta,FX_ALLOC_FREE_PUBLISHED);
  fr(atomic_load(&o->ui_documents));fx_allocation_observe(fx_account_observer(row),(uint32_t)base,FX_ALLOC_FREE_PUBLISHED);
  assert(!row->used&&!row->retained&&fx_account_destroy(&account)==FX_OK&&!live);free(o);total++;
 }
 printf("PASS %u normal document staging aborts with modeled native release uncertainty: retained accounting stays exact, independent later abort succeeds\n",total);
}
