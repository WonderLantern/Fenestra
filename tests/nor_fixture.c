#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS 1
#endif
#include "fenestra_nor.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t *read_file(const char *name,uint32_t *bytes) {
    FILE *f=fopen(name,"rb");assert(f && !fseek(f,0,SEEK_END));
    long n=ftell(f);assert(n>0 && n<1000000 && !fseek(f,0,SEEK_SET));
    uint8_t *data=malloc((size_t)n);assert(data && fread(data,1u,(size_t)n,f)==(size_t)n && !fclose(f));
    *bytes=(uint32_t)n;return data;
}
typedef struct {
    FxNorGeometry geometry;
    const uint8_t *data;
    uint64_t fail_at;
    uint32_t calls;
} Bus;
static FxResult words(void *context,uint64_t mapped,uint64_t physical,uint32_t *out,uint32_t count) {
    Bus *bus=context;
    ++bus->calls;
    assert(count && count<=64u && !(mapped&3u) && !(physical&3u));
    assert(mapped>=bus->geometry.mapped && mapped-bus->geometry.mapped+4u*count<=bus->geometry.bytes);
    assert(physical-bus->geometry.physical==mapped-bus->geometry.mapped);
    if(bus->fail_at && mapped>=bus->fail_at)return FX_BUSY;
    const uint8_t *p=bus->data+(size_t)(mapped-bus->geometry.mapped);
    for(uint32_t i=0u;i<count;++i)
        out[i]=(uint32_t)p[4u*i]|(uint32_t)p[4u*i+1u]<<8|(uint32_t)p[4u*i+2u]<<16|(uint32_t)p[4u*i+3u]<<24;
    return FX_OK;
}
static int32_t lock_result,unlock_result,held;
static uint32_t unlocked;
static int32_t try_lock(int32_t id) {
    assert(id==7 && !held);
    if(!lock_result)held=id;
    return lock_result;
}
static int32_t unlock(int32_t id) {
    assert(id==7 && held==id);++unlocked;held=0;
    return unlock_result;
}
static FxResult guarded_backend(void *context,uint64_t mapped,uint64_t physical,uint32_t *out,uint32_t count) {
    assert(held==7);return words(context,mapped,physical,out,count);
}
typedef struct {uint8_t *data;uint32_t allocations,releases,fail_release;} Arena;
static FxResult reserve_image(void *context,uint32_t bytes,FxOverlayAllocation *out) {
    Arena *arena=context;assert(!arena->data);
    arena->data=malloc(bytes);assert(arena->data);++arena->allocations;
    *out=(FxOverlayAllocation){arena->data,bytes,arena->allocations};return FX_OK;
}
static FxResult release_image(void *context,uint64_t token) {
    Arena *arena=context;assert(token==arena->allocations && arena->data);++arena->releases;
    if(arena->fail_release)return FX_IO;
    free(arena->data);arena->data=NULL;return FX_OK;
}
static void prepare(FxOverlayRangeView *out,const uint8_t *recipe,uint32_t bytes,
                    const uint8_t identity[32],FxOverlayRangeIO io) {
    FxOverlayRangeRegion region;
    assert(fx_overlay_ranges_region(recipe,bytes,identity,&region)==FX_OK);
    FxOverlayRangeOriginal source={.offset=region.offset,.bytes=region.bytes};
    memcpy(source.application_sha256,identity,32u);
    assert(fx_overlay_ranges_init_io(out,recipe,bytes,&source,&io)==FX_OK);
    uint8_t scratch[511];FxResult status;
    do {status=fx_overlay_ranges_verify_io(out,scratch,sizeof(scratch));}while(status==FX_BUSY);
    assert(status==FX_OK);
}
int main(int argc,char **argv) {
    assert(argc==5);
    uint32_t original_bytes,a_bytes,b_bytes;
    uint8_t *original=read_file(argv[1],&original_bytes),*a=read_file(argv[2],&a_bytes),*b=read_file(argv[3],&b_bytes);
    const uint64_t base=UINT64_C(0x10000160000);
    Bus bus={.geometry={UINT64_C(0x10000000),UINT64_C(0x40000000),base,original_bytes},.data=original};
    FxNorWindow window={bus.geometry,{&bus,words}};
    FxOverlayRangeIO io={&window,fx_nor_window_read};
    uint8_t identity[32];memset(identity,0x11,sizeof(identity));
    FxOverlayRangeView av,bv;prepare(&av,a,a_bytes,identity,io);prepare(&bv,b,b_bytes,identity,io);
    const FxOverlayRangeView *recipes[]={&bv,&av};
    FxNorFragment fragments[3];FxNorView view;
    uint32_t needed=0u;
    assert(fx_nor_view_init(&view,io,base,original_bytes,identity,recipes,2u,NULL,0u,&needed)==FX_BUDGET);
    assert(needed==3u && !view.original.read);
    assert(fx_nor_view_init(&view,io,base,original_bytes,identity,recipes,2u,fragments,3u,&needed)==FX_OK);
    assert(fragments[0].offset==base+8190u && fragments[1].offset==base+9000u && fragments[2].offset==base+69628u);
    uint8_t buffer[777],applied[777];uint32_t actual=0u;
    FILE *f=fopen(argv[4],"wb");assert(f);
    for(uint32_t at=0u;at<original_bytes;at+=actual) {
        uint32_t size=original_bytes-at;if(size>sizeof(buffer))size=sizeof(buffer);
        assert(fx_nor_view_read(&view,base+at,buffer,size,&actual)==FX_OK && actual==size);
        memcpy(applied,original+at,size);
        assert(fx_nor_view_apply(&view,base+at,applied,size)==FX_OK && !memcmp(buffer,applied,size));
        assert(fwrite(buffer,1u,size,f)==size);
    }
    assert(!fclose(f));
    uint32_t calls=bus.calls;
    assert(fx_nor_view_read(&view,base+original_bytes,buffer,0u,&actual)==FX_OK && !actual);
    assert(fx_nor_view_read(&view,base-1u,buffer,1u,&actual)==FX_BOUNDS && !actual);
    assert(fx_nor_view_read(&view,base+original_bytes,buffer,1u,&actual)==FX_BOUNDS && !actual);
    assert(bus.calls==calls);
    /* A fully replaced span works without touching the unavailable backing. */
    bus.fail_at=window.geometry.mapped;
    assert(fx_nor_view_read(&view,base+8190u,buffer,4u,&actual)==FX_OK && actual==4u && !memcmp(buffer,"ABCD",4u));
    assert(bus.calls==calls);
    assert(fx_nor_view_read(&view,base+8190u,buffer,5u,&actual)==FX_BUSY && actual==4u);
    bus.fail_at=window.geometry.mapped+256u;
    assert(fx_nor_view_read(&view,base,buffer,600u,&actual)==FX_BUSY && actual==256u);
    assert(!memcmp(buffer,original,actual));
    bus.fail_at=0u;
    uint32_t tail;
    assert(fx_nor_view_read(&view,base+actual,buffer+actual,600u-actual,&tail)==FX_OK && tail==344u);
    assert(!memcmp(buffer,original,600u));
    assert(fx_nor_view_apply(&view,base,fragments,1u)==FX_ARGUMENT);
    assert(fx_nor_view_apply(&view,base,a,1u)==FX_ARGUMENT);
    assert(fx_nor_view_read(&view,base,(void *)fragments[1].data,1u,&actual)==FX_ARGUMENT);
    /* A second snapshot excludes B; readers of the first retain B. */
    FxNorView next;FxNorFragment next_fragments[2];
    assert(fx_nor_view_init(&next,io,base,original_bytes,identity,recipes+1,1u,next_fragments,2u,&needed)==FX_OK);
    assert(fx_nor_view_read(&next,base+9000u,buffer,4u,&actual)==FX_OK && !memcmp(buffer,original+9000u,4u));
    assert(fx_nor_view_read(&view,base+9000u,buffer,4u,&actual)==FX_OK && !memcmp(buffer,"WXYZ",4u));
    const FxOverlayRangeView *conflict[]={&av,&av};FxNorFragment duplicates[4];FxNorView rejected;
    assert(fx_nor_view_init(&rejected,io,base,original_bytes,identity,conflict,2u,duplicates,4u,&needed)==FX_INTEGRITY);
    assert(!rejected.original.read);
    identity[0]^=1u;
    assert(fx_nor_view_init(&rejected,io,base,original_bytes,identity,recipes,2u,duplicates,4u,&needed)==FX_INTEGRITY);
    identity[0]^=1u;
    /* No arbitrary access past the last aligned source word. */
    assert(fx_nor_window_read(&window,base+original_bytes-1u,buffer,1u,&actual)==FX_OK && actual==1u);
    assert(buffer[0]==original[original_bytes-1u]);
    window.geometry.mapped=(uintptr_t)original;
    assert(fx_nor_window_read(&window,base+8190u,original,4u,&actual)==FX_ARGUMENT);
    assert(fx_nor_view_read(&view,base+8190u,original,4u,&actual)==FX_ARGUMENT);
    assert(fx_nor_view_apply(&view,base+8190u,original,4u)==FX_ARGUMENT);
    window.geometry=bus.geometry;
    /* The actual native poll contract: no backend access while another task
     * owns the controller; every successful acquisition releases on all paths. */
    int32_t mutex=7;
    FxNorGuard guard={&mutex,try_lock,unlock,{&bus,guarded_backend}};
    FxNorWindow locked={bus.geometry,{&guard,fx_nor_guarded_words}};
    calls=bus.calls;lock_result=-50;
    assert(fx_nor_window_read(&locked,base,buffer,4u,&actual)==FX_BUSY && !actual);
    assert(bus.calls==calls && !unlocked);
    lock_result=-41;
    assert(fx_nor_window_read(&locked,base,buffer,4u,&actual)==FX_STATE && !actual);
    assert(bus.calls==calls && !unlocked);
    lock_result=0;bus.fail_at=bus.geometry.mapped;
    assert(fx_nor_window_read(&locked,base,buffer,4u,&actual)==FX_BUSY && !actual);
    assert(!held && unlocked==1u);
    bus.fail_at=0u;unlock_result=-1;memset(buffer,0x55,4u);
    assert(fx_nor_window_read(&locked,base,buffer,4u,&actual)==FX_CLOSE && !actual);
    assert(!held && unlocked==2u && buffer[0]==0x55);
    unlock_result=0;
    assert(fx_nor_window_read(&locked,base,buffer,4u,&actual)==FX_OK && actual==4u);
    assert(!held && unlocked==3u && !memcmp(buffer,original,4u));
    /* A native resource keeps one lease across all of its reads, including
     * a later original callback. Publication never silently switches it. */
    FxNorStore store,other;
    assert(fx_nor_store_init(&store,io,base,original_bytes)==FX_OK);
    assert(fx_nor_store_init(&other,io,base,original_bytes)==FX_OK);
    FxNorSnapshot first_snapshot={.view=&view},second_snapshot={.view=&next};
    FxNorReadLease old={0},fresh={0},absent={0};uint64_t revision=0u;
    assert(fx_nor_store_open(&store,&absent)==FX_EMPTY);
    assert(fx_nor_store_publish(&store,1u,&first_snapshot,&revision)==FX_OK && revision==2u);
    assert(fx_nor_store_open(&store,&old)==FX_OK);
    assert(fx_nor_store_publish(&other,1u,&first_snapshot,&revision)==FX_STATE && revision==1u);
    assert(fx_nor_store_publish(&store,1u,&second_snapshot,&revision)==FX_STALE && revision==2u);
    assert(fx_nor_store_publish(&store,2u,&second_snapshot,&revision)==FX_OK && revision==3u);
    assert(fx_nor_store_open(&store,&fresh)==FX_OK);
    assert(fx_nor_store_collect(&store,&first_snapshot)==FX_BUSY);
    assert(fx_nor_lease_read(&old,base+9000u,buffer,4u,&actual)==FX_OK && !memcmp(buffer,"WXYZ",4u));
    assert(fx_nor_lease_read(&fresh,base+9000u,buffer,4u,&actual)==FX_OK && !memcmp(buffer,original+9000u,4u));
    assert(fx_nor_lease_apply(&old,base+9000u,buffer,4u)==FX_OK && !memcmp(buffer,"WXYZ",4u));
    assert(fx_nor_lease_apply(&old,base,&old,1u)==FX_ARGUMENT);
    assert(fx_nor_store_publish(&store,3u,NULL,&revision)==FX_OK && revision==4u);
    assert(fx_nor_store_open(&store,&absent)==FX_EMPTY);
    assert(fx_nor_store_collect(&store,&second_snapshot)==FX_BUSY);
    FxNorReadLease copied=old;
    assert(fx_nor_store_close(&copied)==FX_STALE && first_snapshot.readers==1u);
    atomic_store(&store.gate,1u);
    assert(fx_nor_store_close(&old)==FX_BUSY && old.self==&old);
    assert(fx_nor_store_open(&store,&absent)==FX_BUSY);
    atomic_store(&store.gate,0u);
    assert(fx_nor_store_close(&old)==FX_OK && fx_nor_store_close(&old)==FX_STALE);
    assert(fx_nor_store_collect(&store,&first_snapshot)==FX_OK && !first_snapshot.store);
    assert(fx_nor_store_collect(&other,&second_snapshot)==FX_STALE);
    assert(fx_nor_store_close(&fresh)==FX_OK);
    assert(fx_nor_store_collect(&store,&second_snapshot)==FX_OK && !store.snapshots);
    /* Pointer consumers get a complete owned RAM image, never the original
     * XIP pointer. BUSY resumes an accepted prefix; borrowed storage survives
     * module selection changes and cancellation until native completion. */
    Arena arena={0};FxOverlayMemory memory={&arena,reserve_image,release_image};
    FxNorImage materialized={0};const uint8_t *data=NULL;uint32_t size=0u;
    assert(fx_nor_image_begin(&materialized,&store,base+8000u,2000u,memory)==FX_EMPTY && !arena.allocations);
    assert(fx_nor_store_publish(&store,4u,&first_snapshot,&revision)==FX_OK && revision==5u);
    assert(fx_nor_image_begin(&materialized,&store,base+8000u,2000u,memory)==FX_OK);
    bus.fail_at=window.geometry.mapped+8256u;
    assert(fx_nor_image_step(&materialized,2000u)==FX_BUSY && materialized.copied>0u);
    assert(fx_nor_image_borrow(&materialized,&data,&size)==FX_STATE && !data && !size);
    bus.fail_at=0u;
    FxResult progress;
    do {progress=fx_nor_image_step(&materialized,511u);}while(progress==FX_BUSY);
    assert(progress==FX_OK);
    assert(fx_nor_store_publish(&store,5u,&second_snapshot,&revision)==FX_OK && revision==6u);
    assert(fx_nor_store_collect(&store,&first_snapshot)==FX_BUSY);
    assert(fx_nor_image_borrow(&materialized,&data,&size)==FX_OK && size==2000u);
    assert(data!=original+8000u && !memcmp(data+190u,"ABCD",4u) && !memcmp(data+1000u,"WXYZ",4u));
    assert(fx_nor_image_cancel(&materialized)==FX_BUSY && !arena.releases);
    atomic_store(&store.gate,1u);
    assert(fx_nor_image_finish(&materialized)==FX_BUSY && arena.releases==1u && !arena.data);
    atomic_store(&store.gate,0u);
    assert(fx_nor_image_finish(&materialized)==FX_OK && arena.releases==1u);
    assert(fx_nor_store_collect(&store,&first_snapshot)==FX_OK);
    /* An uncertain RAM release must not be retried or make its snapshot
     * collectible. Keep evidence/ownership until a real recovery decision. */
    assert(fx_nor_image_begin(&materialized,&store,base+8000u,2000u,memory)==FX_OK);
    arena.fail_release=1u;
    assert(fx_nor_image_cancel(&materialized)==FX_CLOSE && arena.releases==2u);
    assert(fx_nor_image_cancel(&materialized)==FX_CLOSE && arena.releases==2u);
    assert(fx_nor_store_publish(&store,6u,NULL,&revision)==FX_OK);
    assert(fx_nor_store_collect(&store,&second_snapshot)==FX_BUSY);
    /* Test allocator's final process cleanup; production does not do this. */
    free(arena.data);
    free(a);free(b);free(original);return 0;
}
