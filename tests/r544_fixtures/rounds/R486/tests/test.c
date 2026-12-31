#include "fenestra_native_apps.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
static FxNativeApps apps;
static FxNativeAppLink *links[22];
static unsigned n,prepared,selected_index;
FxNativeApps *fx_native_apps_domain(void){return &apps;}
static uint32_t nop(void *p){(void)p;return 1;}
static void *allocate(uint32_t bytes){return calloc(1,bytes);}
static uint32_t count(void *ctx){(void)ctx;return n;}
static FxResult entry(void *ctx,uint32_t i,const FxNativePage *parent,int selected,FxNativeAppEntry *out){
    (void)ctx;(void)parent;
    if(i>=n)return FX_EMPTY;
    *out=(FxNativeAppEntry){.text=100+i,.page=0x8000+i,.enabled=1,.links=&links[i]};
    if(selected){prepared++;selected_index=i;}
    return FX_OK;
}
static FxResult action(void *ctx,uint32_t i){(void)ctx;(void)i;assert(!"not an action row");return FX_STATE;}
int main(int argc,char **argv){
    assert(argc==2);unsigned seed=atoi(argv[1]);n=1+seed%22;
    unsigned char header[340]={0};FxNativeDescriptor desc={.header=(uintptr_t)header};
    FxNativePage stock={.identity=0x70010002,.descriptor=(uintptr_t)&desc};
    FxNativeRow row={0};stock.previous=(uintptr_t)&row;
    FxNativeEvent nav[FX_NATIVE_EVENTS]={0};
    for(unsigned i=0;i<5;i++)nav[i].event=i+1;nav[5].event=9;
    FxNativeMenuProfile profile={.page=&stock,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
    uintptr_t cb[5]={(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop};
    assert(fx_native_apps_init(&apps,&profile,cb,NULL,allocate,count,entry,action,10,11,12,13,14,15,16)==FX_OK);
    FxNativePage *p=fx_native_apps_page(&apps,FX_NATIVE_WONDER_PAGE);assert(p);
    assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[0])(p)==1);
    unsigned idx=seed%apps.root.count;
    const FxNativeEvent *event=(void*)apps.root.native.events[idx];
    assert(fx_native_apps_condition(p,&event[seed%4])==0&&fx_native_apps_pending(&apps));
    uint32_t target=UINT32_MAX;
    /* The GUI switched current page before deferred work was serviced. */
    assert(fx_native_apps_prepare_navigation(&apps,&stock,&target)==FX_EMPTY);
    assert(!target&&!fx_native_apps_pending(&apps)&&!prepared);
    assert(fx_native_apps_condition(p,&event[seed%4])==0&&fx_native_apps_pending(&apps));
    assert(fx_native_apps_prepare_navigation(&apps,p,&target)==FX_OK);
    assert(target==0x8000+idx&&!fx_native_apps_pending(&apps)&&prepared==1&&selected_index==idx);
    assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[1])(p)==1);
    printf("seed=%u PASS current-page switch discards pending navigation, new ordinary request selects the correct entry\n",seed);
}
