#include "fenestra_ui_document.h"
#include "fenestra_native_ui_reader.h"
#include <sys/mman.h>
#include "fenestra_extensions.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static unsigned live,fail_free,retained_history;static void*uncertain;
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
static char *arena;static unsigned arena_pos;static FxNativePage *curr;static void *body;static unsigned refreshes;
static void *ui_alloc(uint32_t n){unsigned at=(arena_pos+7u)&~7u;assert(at+n<0x400000);arena_pos=at+n;void*p=arena+at;memset(p,0,n);return p;}
static void *current(void){return curr;}
static void *lookup(uint32_t id,void *surface){assert(id==123&&surface==(void*)curr->surface);return body;}
static uint32_t release_(void*p){assert(p==body);return 1;}
static void dirty_(void*p,uint32_t n){assert(p==body&&n==1);}
static void destructor_(void){}
static void bounds_(void*p,int16_t*out){assert(p==body);memcpy(out,(char*)body+0xd0,8);}
static FxNativeUi *view;
static uint32_t measure_(void*p,int16_t*out){assert(p==body&&view->reader->measuring);out[0]=view->reader->work.units*8;out[1]=16;return 1;}
void fx_native_ui_refresh_owner(FxPlatformOwner*o){assert(o==view->owner);refreshes++;}
FxNativeUi*fx_native_ui_editor_input_owner(void){return view;}
static uint32_t noop_(void*p){(void)p;return 1;}
static int message(const uint16_t*s,const char*t){while(*s&&*t)if(*s++!=(uint8_t)*t++)return 0;return !*s&&!*t;}
static void observer(void*c,uint32_t bytes,uint32_t op){(void)c;if(bytes==sizeof(FxReaderHistory)&&op==FX_ALLOC_PUBLISHED)retained_history++;}
int main(void){
 arena=mmap((void*)0xa02000000ULL,0x400000,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED_NOREPLACE,-1,0);assert(arena!=MAP_FAILED);
 FxPlatformOwner *o=calloc(1,sizeof(*o));assert(o&&fx_platform_init(o,&platform,1,1,0)==FX_OK);uint64_t cookie=0;
 assert(fx_ui_document_resource(NULL,FX_RESOURCE_ATTACH,NULL,o,1,&cookie,NULL,NULL)==FX_OK);
 FxServiceReply a;FxUiControl ctrl={.abi=1,.bytes=sizeof(ctrl),.id=1,.kind=FX_UI_DOCUMENT,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.label="Document"};
 FxServiceRequest q={.operation=FX_S_UI,.bytes=sizeof(ctrl),.arg={FX_UI_PUT}};memcpy(q.data,&ctrl,sizeof ctrl);assert(fx_platform_dispatch(o,&q,&a)==FX_OK);
 const char text[]="ABCDEFGHIJ";unsigned n=sizeof(text)-1;
 FxUiDocumentRequest req={.control=1,.bytes=n};assert(op(o,&cookie,FX_DOCUMENT_BEGIN,req,NULL,&a)==FX_OK);uint64_t token=a.value[0];
 req=(FxUiDocumentRequest){.control=1,.bytes=n,.token=token};assert(op(o,&cookie,FX_DOCUMENT_WRITE,req,text,&a)==FX_OK);
 req=(FxUiDocumentRequest){.control=1,.token=token};assert(op(o,&cookie,FX_DOCUMENT_COMMIT,req,NULL,&a)==FX_OK);
 FxNativePage base={.identity=0x70010002};unsigned char hdr[340]={0};FxNativeDescriptor desc={.header=(uintptr_t)hdr};base.descriptor=(uintptr_t)&desc;
 FxNativeRow row={0};FxNativeEvent nav[FX_NATIVE_EVENTS]={{.event=1},{.event=2},{.event=3},{.event=4},{.event=5},{.event=9}};
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t acts[FX_UI_CONTROLS],opts[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)acts[i]=(uintptr_t)noop_;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opts[i]=(uintptr_t)noop_;for(unsigned i=0;i<5;i++)cb[i]=(uintptr_t)noop_;
 view=calloc(1,sizeof(*view));assert(view);
 assert(fx_native_ui_init(view,o,&profile,ui_alloc,0x8000,500,100,acts,opts,cb)==FX_OK);
 ((uint32_t*)hdr)[1]=30;((uint32_t*)hdr)[18]=31;FxNativeDescriptor modal_desc={.flags=0x80000008,.header=(uintptr_t)hdr};FxNativeRow dr[2]={{0}};FxNativeDialogStyle style={.descriptor=&modal_desc,.rows=dr,.header_bytes=272,.row_count=2};view->dialog=&style;
 FxNativeUiReaderProfile reader={.title={.current_page=(uintptr_t)current,.lookup=(uintptr_t)lookup,.release_text=(uintptr_t)release_,.mark_dirty=(uintptr_t)dirty_,.destructor=(uintptr_t)destructor_,.modal_destructor=(uintptr_t)destructor_,.modal_id=123},.measure=(uintptr_t)measure_,.bounds=(uintptr_t)bounds_,.width=240,.height=240};view->reader_profile=&reader;view->observer=(FxAllocationObserver){NULL,observer};
 FxNativePage *root=fx_native_ui_page(view,view->page_base);assert(root);curr=root;assert(fx_native_ui_open(view,view->page_base)==FX_OK);
 void *surface=ui_alloc(0x200);body=ui_alloc(0x200);
 unsigned total=0;
 for(unsigned trial=0;trial<32;trial++){
  assert(fx_native_ui_presented(view,view->revision)==FX_OK);assert(fx_native_ui_action(view,0)==FX_OK);
  unsigned pid=fx_native_ui_picker_id(view);FxNativePage *page=fx_native_ui_page(view,pid);assert(page);curr=page;page->surface=(uintptr_t)surface;
  FxNativeDescriptor *pd=(void*)page->descriptor;const uint32_t *ph=(void*)pd->header;
  ((uint32_t*)body)[0]=123;((uint32_t*)body)[2]=ph[0x44/4];((uint32_t*)body)[3]=2;*(uintptr_t*)((char*)body+0x58)=(uintptr_t)destructor_;
  int16_t *rect=(void*)((char*)body+0xd0);rect[0]=rect[1]=0;rect[2]=40;rect[3]=30;
  assert(fx_native_ui_open(view,pid)==FX_OK);
  uint32_t changed=0;assert(fx_native_ui_reader_refresh(view,&changed)==FX_OK&&message(view->reader->display,"ABCDE")&&fx_native_ui_reader_enabled(view,1));
  assert(fx_native_ui_reader_option(view,1)==FX_OK&&fx_native_ui_reader_refresh(view,&changed)==FX_OK&&message(view->reader->display,"FGHIJ")&&view->reader->history);
  unsigned old=retained_history;fail_free=1;
  assert(fx_native_ui_reader_option(view,0)==FX_OK&&fx_native_ui_reader_refresh(view,&changed)==FX_OK&&message(view->reader->display,"ABCDE")&&!view->reader->history);
  assert(!fail_free&&uncertain&&retained_history==old+1&&fx_native_ui_reader_enabled(view,1)&&!fx_native_ui_reader_enabled(view,0));
  fr(uncertain);uncertain=NULL;
  assert(fx_native_ui_reader_option(view,1)==FX_OK&&fx_native_ui_reader_refresh(view,&changed)==FX_OK&&message(view->reader->display,"FGHIJ"));
  assert(fx_native_ui_reader_option(view,0)==FX_OK&&fx_native_ui_reader_refresh(view,&changed)==FX_OK&&message(view->reader->display,"ABCDE"));
  assert(fx_native_ui_close(view,pid)==FX_OK);curr=root;FxUiEvent ev;while(fx_ui_poll_event(o,&ev)==FX_OK){}
  total++;
 }
 assert(fx_native_ui_close(view,view->page_base)==FX_OK);
 printf("PASS %u ordinary reader back-navigation cases under modeled native history release uncertainty, visible page/retry intact; conservative observer event\n",total);
}
