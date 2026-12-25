#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui_editor.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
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

static unsigned prng;
static unsigned rand_(void){prng=prng*1664525+1013904223;return prng;}
static unsigned encode(unsigned cp,char *s,uint16_t *w){
 if(cp<128){s[0]=cp;w[0]=cp;return 1;} if(cp<2048){s[0]=0xc0|(cp>>6);s[1]=0x80|(cp&63);w[0]=cp;return 2;}
 if(cp<65536){s[0]=0xe0|(cp>>12);s[1]=0x80|((cp>>6)&63);s[2]=0x80|(cp&63);w[0]=cp;return 3;}
 s[0]=0xf0|(cp>>18);s[1]=0x80|((cp>>12)&63);s[2]=0x80|((cp>>6)&63);s[3]=0x80|(cp&63);cp-=65536;w[0]=0xd800+(cp>>10);w[1]=0xdc00+(cp&1023);return 4;
}
static void make(char*s,unsigned cap,uint16_t*w){
 unsigned n=0,m=0;memset(s,0,cap);memset(w,0,FX_UI_TEXT_V2*2);
 unsigned target=1+rand_()%(cap-1);
 while(n<target){unsigned p=rand_(),cp;switch((p>>16)&3){case 0:cp=32+p%95;break;case 1:cp=0x80+p%(0x800-0x80);break;case 2:cp=0xe000+p%0x2000;break;default:cp=0x10000+p%0x100000;break;}
 char b[4];uint16_t q[2];unsigned k=encode(cp,b,q);if(k>target-n)break;memcpy(s+n,b,k);n+=k;w[m++]=q[0];if(k==4)w[m++]=q[1];}
 if(!n){s[0]='a';w[0]='a';}
}

#include "fenestra_native_ui_pager.h"
static FxNativeUiSpace space;
static FxNativeUiDispatch domain;
static unsigned fail_alloc;static void*ma(void*c,uint32_t n){(void)c;return fail_alloc?0:calloc(1,n);}
static void mf(void*c,void*p){(void)c;free(p);}
static FxResult ensure(void*c,uint32_t n){(void)c;return n<65536?FX_OK:FX_BUDGET;}

static FxNativeUi *open_child(FxNativeUi*u,unsigned id){
 unsigned slot=0;while(slot<u->count&&u->controls[slot].id!=id)slot++;assert(slot&&slot<u->count);
 unsigned phys=u->source->destination(u,slot);FxNativePage*p=fx_native_ui_page(u,phys);assert(p);FxNativeUi*v=native.source->resolve(&native,phys);assert(v&&v!=u&&v->root_control==id&&v->page_base==phys);
 curr=p;assert(fx_native_ui_open(v,phys)==FX_OK&&fx_native_ui_presented(v,v->revision)==FX_OK);return v;
}
static void set_option(unsigned index,const char*label){
 FxUiOptionRequest q={.control=2,.index=index};strcpy(q.text,label);FxServiceReply r;assert(ui(FX_UI_SET_OPTION,0,0,&q,sizeof q,&r)==FX_OK);
}
static void check_option(unsigned i,const char*expected){
 const uint16_t*w=0;uint32_t n=0;assert(fx_native_ui_text(&native,native.text_base+2*FX_UI_CONTROLS+i,&w,&n));unsigned len=strlen(expected);assert(n==2*len);for(unsigned j=0;j<len;j++)assert(w[j]==(uint8_t)expected[j]);
}
static void drain(void){FxUiTextEvent e;uint32_t n;while(fx_ui_poll_message(&o,&e,sizeof e,&n)==FX_OK){}}
int main(int argc,char**argv){unsigned seed=argc>1?atoi(argv[1]):1;
 FxNamedBinding bindings[]={{.name="rtos.memory.allocate",.address=(uintptr_t)al,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1},{.name="rtos.memory.release",.address=(uintptr_t)fr,.bytes=1,.kind=FX_BIND_FUNCTION,.abi=FX_CALL_U64_8,.version=1}};
 FxPlatform p={.abi=FX_PLATFORM_ABI,.count=2,.bindings=bindings};assert(fx_platform_init(&o,&p,seed,1,FX_SDK_CAPS)==FX_OK);
 FxServiceRequest life={.operation=FX_S_LIFECYCLE,.arg={FX_LIFE_CONFIGURE,FX_MODULE_APP}};FxServiceReply reply;assert(fx_platform_dispatch(&o,&life,&reply)==FX_OK);
 put(1,0,FX_UI_PAGE,FX_UI_ROOT);
 FxUiControlV2 choice={.abi=2,.bytes=sizeof choice,.id=2,.parent=1,.kind=FX_UI_CHOICE,.flags=FX_UI_ENABLED|FX_UI_VISIBLE,.option_count=32,.label="Select finite mode"};
 for(unsigned i=0;i<8;i++)snprintf(choice.options[i],sizeof choice.options[i],"Inline %02u",i);
 assert(ui(FX_UI_PUT,0,0,&choice,sizeof choice,&reply)==FX_OK);
 char labels[32][128];for(unsigned i=0;i<32;i++){snprintf(labels[i],sizeof labels[i],"Option %02u with extended complete text",i);set_option(i,labels[i]);}
 desc.header=(uintptr_t)header;base.descriptor=(uintptr_t)&desc;base.identity=0x70010002;base.previous=(uintptr_t)&row;
 nav[0].event=1;nav[1].event=2;nav[2].event=3;nav[3].event=4;nav[4].event=5;nav[5].event=9;
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t a[FX_UI_CONTROLS],opt[FX_UI_MAX_OPTIONS],cb[5];for(unsigned i=0;i<FX_UI_CONTROLS;i++)a[i]=10+i;for(unsigned i=0;i<FX_UI_MAX_OPTIONS;i++)opt[i]=70+i;for(unsigned i=0;i<5;i++)cb[i]=100+i;
 assert(fx_native_ui_init(&native,&o,&profile,ui_al,0x8000,500,100,a,opt,cb)==FX_OK);native.picker_page=0x8100;
 FxNativePage*root=fx_native_ui_page(&native,native.page_base);assert(root);curr=root;assert(fx_native_ui_open(&native,native.page_base)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
 for(unsigned round=0;round<100;round++){
  assert(fx_native_ui_action(&native,1)==FX_OK);
  FxNativePage*picker=fx_native_ui_page(&native,native.picker_page);assert(picker);curr=picker;
  assert(fx_native_ui_open(&native,native.picker_page)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
  FxNativePickerView view;assert(fx_native_ui_picker_snapshot(&native,&view)==FX_OK&&view.control.option_count==32);
  for(unsigned i=0;i<32;i++)check_option(i,labels[i]);
  unsigned changed=0,index=8+(round+seed)%24;
  snprintf(labels[index],sizeof(labels[index]),"Extended option %02u round %03u seed %02u",index,round,seed);set_option(index,labels[index]);
  assert(fx_native_ui_refresh_values(&native,&changed)==FX_OK&&(changed&FX_NATIVE_UI_STRUCTURE));
  check_option(index,labels[index]);assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
  assert(fx_native_ui_picker_snapshot(&native,&view)==FX_OK&&view.revision==native.control_revisions[native.editing]);
  drain();int enabled=0;assert(fx_native_ui_value(&native,native.row_base+FX_UI_CONTROLS+index,&enabled)==0&&enabled);
  assert(fx_native_ui_option(&native,index)==FX_OK);
  FxUiTextEvent ev;uint32_t bytes;assert(fx_ui_poll_message(&o,&ev,sizeof ev,&bytes)==FX_OK&&ev.event.control==2&&ev.event.event==FX_INPUT_CHANGE&&ev.event.value==index);
  assert(fx_native_ui_close(&native,native.picker_page)==FX_OK);curr=root;drain();
 }
 assert(fx_native_ui_action(&native,1)==FX_OK);curr=fx_native_ui_page(&native,native.picker_page);assert(curr&&fx_native_ui_open(&native,native.picker_page)==FX_OK&&fx_native_ui_presented(&native,native.revision)==FX_OK);
 life.arg[0]=FX_LIFE_FINISH;life.arg[1]=0;assert(fx_platform_dispatch(&o,&life,&reply)==FX_OK);
 unsigned changed;assert(fx_native_ui_refresh_values(&native,&changed)==FX_OK&&(changed&FX_NATIVE_UI_STRUCTURE));
 assert(fx_native_ui_presented(&native,native.revision)==FX_OK);
 for(unsigned i=0;i<32;i++){int enabled=1;assert(fx_native_ui_value(&native,native.row_base+FX_UI_CONTROLS+i,&enabled)==0&&!enabled);}
 printf("seed=%u 100 full 32-option picker open/update/revision/high-index selection controls and terminal FINISH pass\n",seed);
}
