#include "fenestra_ui_document.h"
#include "fenestra_extensions.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static unsigned live;
static void *al(uint32_t n,uint32_t f){(void)f;void*p=calloc(1,n);if(p)live++;return p;}
static void fr(void*p){assert(live);live--;free(p);}
static FxResult native(void*c,const FxNamedBinding*b,const uint64_t a[8],uint64_t*out){(void)c;if(!strcmp(b->name,"rtos.memory.allocate")){*out=(uintptr_t)al(a[0],a[1]);return *out?FX_OK:FX_BUDGET;}assert(!strcmp(b->name,"rtos.memory.release"));fr((void*)(uintptr_t)a[0]);return FX_OK;}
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
int main(void){
 unsigned cases=0,chunks=0;
 for(unsigned trial=0;trial<96;trial++){
 FxPlatformOwner *o=calloc(1,sizeof(*o));assert(o&&fx_platform_init(o,&platform,1,1,0)==FX_OK);uint64_t cookie=0;
 assert(fx_ui_document_resource(NULL,FX_RESOURCE_ATTACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK);
 FxUiDocumentInfo info;assert(query(o,&cookie,&info)==FX_OK&&info.abi==1&&info.bytes==sizeof(info)&&info.maximum==FX_UI_DOCUMENT_BYTES&&info.documents==FX_UI_DOCUMENT_MAX_SLOTS&&info.chunk_bytes==FX_SERVICE_BYTES-sizeof(FxUiDocumentRequest));
 unsigned n=info.chunk_bytes*(trial%5)+(trial%3==0?0:trial%3==1?1:info.chunk_bytes-1);
 char*text=malloc(n?n:1);assert(text);for(unsigned i=0;i<n;i++)text[i]='a'+(i+trial)%26;
 FxServiceReply a;FxUiDocumentRequest req={.control=1,.bytes=n};
 FxUiControl control={.abi=1,.bytes=sizeof(control),.id=1,.kind=FX_UI_DOCUMENT,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.label="Document"};
 FxServiceRequest u={.operation=FX_S_UI,.bytes=sizeof(control),.arg={FX_UI_PUT}};memcpy(u.data,&control,sizeof control);assert(fx_platform_dispatch(o,&u,&a)==FX_OK);
 assert(op(o,&cookie,FX_DOCUMENT_BEGIN,req,NULL,&a)==FX_OK);uint64_t token=a.value[0];
 for(unsigned i=0;i<n;){unsigned b=n-i;if(b>info.chunk_bytes)b=info.chunk_bytes;req=(FxUiDocumentRequest){.control=1,.token=token,.offset=i,.bytes=b};assert(op(o,&cookie,FX_DOCUMENT_WRITE,req,text+i,&a)==FX_OK&&a.value[0]==i+b);i+=b;chunks++;}
 req=(FxUiDocumentRequest){.control=1,.token=token};assert(op(o,&cookie,FX_DOCUMENT_COMMIT,req,NULL,&a)==FX_OK);
 FxUiDocument *doc=NULL;assert(fx_ui_document_acquire(o,1,&doc)==FX_OK&&fx_ui_document_bytes(doc)==n&&(!n||!memcmp(fx_ui_document_text(doc),text,n)));fx_ui_document_release(doc);
 FxUiDocumentInfo after;assert(query(o,&cookie,&after)==FX_OK&&!memcmp(&after,&info,sizeof(info)));
 req=(FxUiDocumentRequest){.control=1};assert(op(o,&cookie,FX_DOCUMENT_CLEAR,req,NULL,&a)==FX_OK);
 assert(fx_ui_document_resource(NULL,FX_RESOURCE_DETACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK&&!cookie);
 // The state belongs to the controller lifetime; release only after all fixture operations end.
 void*state=atomic_load(&o->ui_documents);assert(state&&live==1);fr(state);free(text);free(o);assert(!live);cases++;
 }
 printf("PASS %u document capability negotiations with %u legal advertised-size chunks; exact content and stable QUERY metadata\n",cases,chunks);
}
