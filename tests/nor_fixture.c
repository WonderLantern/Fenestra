#define _CRT_SECURE_NO_WARNINGS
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
    free(a);free(b);free(original);return 0;
}
