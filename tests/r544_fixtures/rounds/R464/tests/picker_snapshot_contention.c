#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
#include <pthread.h>
#include <sched.h>
static void *al(uint32_t n,uint32_t flags){(void)flags;return malloc(n);}
static void fr(void *p){free(p);}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o){(void)o;return NULL;}
static FxPlatformOwner o;
static FxResult ui(unsigned op,unsigned a,unsigned b,const void *data,unsigned bytes,FxServiceReply *r){FxServiceRequest q={.operation=FX_S_UI,.bytes=bytes,.arg={op,a,b,0}};if(bytes)memcpy(q.data,data,bytes);memset(r,0,sizeof *r);return fx_platform_dispatch(&o,&q,r);}
static void put(unsigned id,unsigned parent,unsigned kind,unsigned root){FxUiControl c={.abi=1,.bytes=sizeof c,.id=id,.parent=parent,.kind=kind,.flags=FX_UI_ENABLED|FX_UI_VISIBLE|root,.label="item"};FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&c,sizeof c,&r)==FX_OK);}
static FxNativeUi native;static FxNativePage base;static unsigned char header[340];static FxNativeDescriptor desc;static FxNativeRow row;static FxNativeEvent nav[FX_NATIVE_EVENTS];
static FxNativePage *curr;static unsigned initialized,refreshes;
static void *ui_al(uint32_t n){return calloc(1,n);}
void fx_native_ui_refresh_owner(FxPlatformOwner *owner){assert(owner==&o);refreshes++;}
FxNativeUi *fx_native_ui_editor_input_owner(void){return &native;}
static const FxNativePage *current(void){return curr;}
static void keyboard_init(const FxNativeEditorConfig *p,void *page){assert(p->maximum==36&&p->rows==2&&page==curr);initialized++;}
static uint32_t keyboard_read(char *out){strcpy(out,"new text");return 1;}
static void ready(void *p,uint32_t r){assert(p==curr&&!r);}
static uint32_t transition(void *p){(void)p;return 1;}
static _Atomic unsigned stop_readers,reads,busy_reads;
static void *read_snapshot(void *arg){
 (void)arg;uint32_t last=0;
 while(!atomic_load(&stop_readers)){
  FxNativePickerView view;FxResult r=fx_native_ui_picker_snapshot(&native,&view);
  if(r==FX_OK){
   assert(view.control.id==2&&view.control.kind==FX_UI_CHOICE&&view.control.value<=1);
   assert(view.control.label[0]=='v'&&view.control.label[1]==(char)('0'+view.control.value)&&!view.control.label[2]);
   assert(!strcmp(view.control.options[0],"Alpha")&&!strcmp(view.control.options[1],"Beta"));
   assert(view.revision>=last);last=view.revision;atomic_fetch_add(&reads,1);
  }else{assert(r==FX_BUSY);atomic_fetch_add(&busy_reads,1);}
  sched_yield();
 }
 return NULL;
}
int main(int argc,char**argv){assert(argc==2);unsigned seed=atoi(argv[1]);FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,1,1,FX_SDK_CAPS)==FX_OK);
put(1,0,FX_UI_PAGE,FX_UI_ROOT);
 FxUiControl choice={.abi=1,.bytes=sizeof choice,.id=2,.parent=1,.kind=FX_UI_CHOICE,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.value=0,.option_count=2,.label="v0",.options={"Alpha","Beta"}};
 FxServiceReply r;assert(ui(FX_UI_PUT,0,0,&choice,sizeof choice,&r)==FX_OK);
desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);
FxNativePage *root=fx_native_ui_page(&native,0x8000);
assert(root);curr=root;assert(fx_native_ui_open(&native,0x8000)==FX_OK);
assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
FxUiEvent ev;
assert(fx_native_ui_action(&native,1)==FX_OK);
 uint32_t picker=fx_native_ui_picker_id(&native);FxNativePage *page=fx_native_ui_page(&native,picker);assert(page);curr=page;
 assert(fx_native_ui_open(&native,picker)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
 pthread_t th[4];for(unsigned i=0;i<4;i++)assert(!pthread_create(&th[i],NULL,read_snapshot,NULL));
 unsigned retry=0;
 for(unsigned i=0;i<10000;i++){
  choice.value=(i+1)%2;choice.label[1]='0'+choice.value;
  assert(ui(FX_UI_PUT,0,0,&choice,sizeof choice,&r)==FX_OK);
  unsigned changed=0,attempts=0;FxResult result;
  do{result=fx_native_ui_refresh_values(&native,&changed);if(result==FX_BUSY){retry++;sched_yield();}assert(++attempts<1000000);}while(result==FX_BUSY);
  assert(result==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
 }
 atomic_store(&stop_readers,1);for(unsigned i=0;i<4;i++)assert(!pthread_join(th[i],NULL));
 assert(atomic_load(&reads)>0&&!native.picker_readers[0]&&!native.picker_readers[1]);
 assert(fx_native_ui_close(&native,picker)==FX_OK);curr=root;assert(fx_native_ui_close(&native,0x8000)==FX_OK);
 printf("PASS 10000 actual picker publications with %u coherent normal snapshot reads, %u reader BUSY and %u writer retries\n",atomic_load(&reads),atomic_load(&busy_reads),retry);
}
