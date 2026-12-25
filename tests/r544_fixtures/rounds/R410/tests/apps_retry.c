#include "fenestra_native_apps.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>
#include <string.h>
static FxNativeApps *apps;static FxNativeAppLink *links[2];
static unsigned mode,opened,closed,selected,actions;
static void *allocations[128];static unsigned nalloc;
FxNativeApps *fx_native_apps_domain(void){return apps;}
static void *allocate_(uint32_t n){void*p=calloc(1,n);assert(p&&nalloc<128);allocations[nalloc++]=p;return p;}
static uint32_t on_open(void*p){assert(p);opened++;return 1;}
static uint32_t on_close(void*p){assert(p);closed++;return 1;}
static uint32_t noop_(void*p){assert(p);return 1;}
static uint32_t count(void*c){(void)c;return mode==3?0:1;}
static FxResult entry(void*c,uint32_t i,const FxNativePage*p,int select,FxNativeAppEntry*out){
 (void)c;(void)p;assert(i==0);if(mode==3)return FX_EMPTY;
 if(select){selected++;if(mode==1)return FX_BUDGET;if(mode==2)return FX_BUSY;}
 *out=(FxNativeAppEntry){.text=10,.enabled=1,.page=mode==4?801:800,.links=&links[mode==4]};return FX_OK;
}
static FxResult action(void*c,uint32_t i){(void)c;(void)i;actions++;return FX_OK;}
static void enter(FxNativePage*p){assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[0])(p));}
static void leave(FxNativePage*p){assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[1])(p));}
static const FxNativeEvent *event(FxNativePage*p,unsigned i){FxNativeDescriptor*d=(void*)p->descriptor;assert(i<d->count);return (void*)((uintptr_t*)d->events)[i];}
int main(void){
 FxNativePage base={.identity=0x70010002};unsigned char hdr[340]={0};FxNativeDescriptor desc={.header=(uintptr_t)hdr};base.descriptor=(uintptr_t)&desc;
 FxNativeRow row={0};FxNativeEvent nav[FX_NATIVE_EVENTS]={{.event=1},{.event=2},{.event=3},{.event=4},{.event=5},{.event=9}};
 FxNativeMenuProfile profile={.page=&base,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
 uintptr_t cb[5]={(uintptr_t)on_open,(uintptr_t)on_close,(uintptr_t)noop_,(uintptr_t)noop_,(uintptr_t)noop_};
 for(unsigned trial=0;trial<128;trial++){
  apps=calloc(1,sizeof(*apps));assert(apps);mode=0;links[0]=links[1]=NULL;nalloc=0;
  assert(fx_native_apps_init(apps,&profile,cb,NULL,allocate_,count,entry,action,11,12,13,14,15,16,17)==FX_OK);
  uint32_t source=fx_native_apps_page_id(0),dest;
  FxNativePage *p=fx_native_apps_page(apps,source);assert(p);enter(p);
  assert(!fx_native_apps_condition(p,event(p,0))&&fx_native_apps_pending(apps));
  mode=2;assert(fx_native_apps_prepare_navigation(apps,p,&dest)==FX_BUSY&&fx_native_apps_pending(apps));
  mode=1;assert(fx_native_apps_prepare_navigation(apps,p,&dest)==FX_OK&&dest==source&&!fx_native_apps_pending(apps));
  leave(p);assert(fx_native_apps_page(apps,source)==p&&apps->root.notice);enter(p);
  int enabled=1;assert(fx_native_apps_value(apps,p,0x7b13,&enabled)==0&&!enabled);
  enabled=0;assert(fx_native_apps_value(apps,p,0x7b14,&enabled)==0&&enabled);
  assert(!fx_native_apps_condition(p,event(p,1))&&fx_native_apps_pending(apps));
  assert(fx_native_apps_prepare_navigation(apps,p,&dest)==FX_EMPTY&&!dest&&apps->root.notice);
  assert(!fx_native_apps_condition(p,event(p,1))&&fx_native_apps_pending(apps));
  mode=(trial%3==0)?0:(trial%3==1)?3:4;
  assert(fx_native_apps_prepare_navigation(apps,p,&dest)==FX_OK&&dest==(mode==0?800:source));
  assert(!fx_native_apps_pending(apps));leave(p);
  if(mode!=0){assert(fx_native_apps_page(apps,source)==p&&!apps->root.notice);enter(p);
    if(mode==4){assert(!fx_native_apps_condition(p,event(p,0)));assert(fx_native_apps_prepare_navigation(apps,p,&dest)==FX_OK&&dest==801);}
    leave(p);
  }
  for(unsigned i=0;i<nalloc;i++)free(allocations[i]);free(apps);
 }
 assert(!actions&&opened==closed);printf("PASS 128 native Apps navigation budget-notice/repeated-retry/fresh-list cases, exact old/new destination selection\n");
}
