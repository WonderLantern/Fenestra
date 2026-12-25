#include "fenestra_native_apps.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
static FxNativeApps apps;
static FxNativeAppLink *links[FX_NATIVE_UI_OWNERS];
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
    assert(argc==2);unsigned seed=atoi(argv[1]);n=seed;assert(n<=FX_NATIVE_UI_OWNERS);
    unsigned char header[340]={0};FxNativeDescriptor desc={.header=(uintptr_t)header};
    FxNativePage stock={.identity=0x70010002,.descriptor=(uintptr_t)&desc};
    FxNativeRow row={0};stock.previous=(uintptr_t)&row;
    FxNativeEvent nav[FX_NATIVE_EVENTS]={0};
    for(unsigned i=0;i<5;i++)nav[i].event=i+1;nav[5].event=9;
    FxNativeMenuProfile profile={.page=&stock,.row=&row,.navigation=nav,.terminal=9,.back_event=5,.select_events={1,2,3,4},.stay=1,.back=2};
    uintptr_t cb[5]={(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop,(uintptr_t)nop};
    assert(fx_native_apps_init(&apps,&profile,cb,NULL,allocate,count,entry,action,10,11,12,13,14,15,16)==FX_OK);

    unsigned pages=n?(n+FX_NATIVE_APP_ROWS-1)/FX_NATIVE_APP_ROWS:1;
    unsigned visited=0,navchecks=0;
    for(unsigned ordinal=0;ordinal<pages;ordinal++){
        uint32_t id=fx_native_apps_page_id(ordinal);
        FxNativePage *p=fx_native_apps_page(&apps,id);assert(p);
        assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[0])(p)==1);
        FxNativeAppFrame *f=apps.current[ordinal];
        unsigned expected=n-visited;if(expected>FX_NATIVE_APP_ROWS)expected=FX_NATIVE_APP_ROWS;
        assert(f->count==expected && f->more==(ordinal+1<pages));
        for(unsigned j=0;j<expected;j++)assert(f->indices[j]==visited+j);
        visited+=expected;
        unsigned back=0,prev=0,next=0;
        for(unsigned j=0;j<f->native.descriptor.count;j++){
            uint32_t rowid=f->native.rows[j].word[6],dest=0;
            if(rowid==0x7b10u){prev++;assert(ordinal);dest=fx_native_apps_page_id(ordinal-1);}
            if(rowid==0x7b11u){next++;assert(ordinal+1<pages);dest=fx_native_apps_page_id(ordinal+1);}
            if(rowid==0x7b12u){back++;dest=profile.back;}
            if(dest){
               const FxNativeEvent *e=(void*)f->native.events[j];
               for(unsigned k=0;k<4;k++){
                  assert(e[k].next==dest&&e[k].callback);
                  assert(((uint32_t(*)(void*))e[k].callback)(p)==1);
                  navchecks++;
               }
            }
        }
        assert(back==1&&prev==(ordinal>0)&&next==(ordinal+1<pages));
        assert(!fx_native_apps_pending(&apps)&&!prepared);
        assert(((uint32_t(*)(void*))((uintptr_t*)p->callbacks)[1])(p)==1);
    }
    assert(visited==n);
    printf("catalog=%u pages=%u PASS %u exact previous/next/back callbacks\n",n,pages,navchecks);
}
