#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS 1
#endif
#include "fenestra_overlay_ranges.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t *file(const char *path,uint32_t *size) {
    FILE *input=fopen(path,"rb");
    assert(input && !fseek(input,0,SEEK_END));
    long length=ftell(input);
    assert(length>0 && length<10000000 && !fseek(input,0,SEEK_SET));
    *size=(uint32_t)length;
    uint8_t *data=malloc(*size);
    assert(data && fread(data,1u,*size,input)==*size && !fclose(input));
    return data;
}

typedef struct {
    const uint8_t *data;
    uint64_t offset;
    uint32_t bytes,calls,behavior;
} Reader;

static FxResult read_source(void *context,uint64_t offset,void *destination,
                            uint32_t bytes,uint32_t *actual) {
    Reader *reader=context;
    ++reader->calls;
    *actual=0u;
    assert(offset>=reader->offset && offset-reader->offset<=reader->bytes);
    assert(bytes<=reader->bytes-(uint32_t)(offset-reader->offset));
    switch(reader->behavior) {
    case 1:return FX_BUSY;
    case 2:return FX_IO;
    case 3:return FX_OK; /* Invalid zero progress inside the declared source. */
    case 4:*actual=bytes+1u;return FX_OK;
    case 5:*actual=1u;return FX_BUSY;
    default:break;
    }
    if(bytes>137u)bytes=137u; /* Exercise arbitrary, short driver transfers. */
    memcpy(destination,reader->data+(size_t)(offset-reader->offset),bytes);
    *actual=bytes;
    return FX_OK;
}

static void verify_reader(const uint8_t *recipe,uint32_t recipe_bytes,
                          const FxOverlayRangeOriginal *source,const FxOverlayRangeView *mapped) {
    FxOverlayRangeOriginal geometry=*source;
    geometry.data=NULL;
    Reader reader={.data=source->data,.offset=source->offset,.bytes=source->bytes};
    FxOverlayRangeIO io={.context=&reader,.read=read_source};
    FxOverlayRangeView streamed;
    assert(fx_overlay_ranges_init_io(&streamed,recipe,recipe_bytes,&geometry,&io)==FX_OK);
    assert(fx_overlay_ranges_verify(&streamed)==FX_ARGUMENT);
    uint8_t scratch[257],actual[777],expected[777];
    assert(fx_overlay_ranges_verify_io(&streamed,(void *)recipe,1u)==FX_ARGUMENT);
    assert(fx_overlay_ranges_verify_io(&streamed,&streamed,1u)==FX_ARGUMENT);
    for(reader.behavior=1u;reader.behavior<=5u;++reader.behavior) {
        FxOverlayRangeView before=streamed;
        FxResult result=fx_overlay_ranges_verify_io(&streamed,scratch,sizeof(scratch));
        assert(result==(reader.behavior==1u?FX_BUSY:FX_IO));
        assert(!memcmp(&streamed,&before,sizeof(streamed)));
    }
    reader.behavior=0u;
    FxResult result;
    do {result=fx_overlay_ranges_verify_io(&streamed,scratch,sizeof(scratch));} while(result==FX_BUSY);
    assert(result==FX_OK);
    assert(fx_overlay_ranges_verify_io(&streamed,NULL,0u)==FX_OK);
    uint32_t received,expected_bytes;
    for(uint32_t at=0u;at<source->bytes;at+=received) {
        assert(fx_overlay_ranges_read(&streamed,at,actual,sizeof(actual),&received)==FX_OK && received);
        assert(fx_overlay_ranges_read(mapped,at,expected,sizeof(expected),&expected_bytes)==FX_OK);
        assert(received==expected_bytes && !memcmp(actual,expected,received));
    }
    /* A fully replaced request must avoid the unavailable original backend. */
    uint32_t offset,bytes;
    const uint8_t *replacement;
    assert(fx_overlay_ranges_fragment(&streamed,0u,&offset,&replacement,&bytes)==FX_OK);
    assert(bytes<sizeof(actual));
    reader.behavior=1u;
    uint32_t calls=reader.calls;
    assert(fx_overlay_ranges_read(&streamed,offset,actual,bytes,&received)==FX_OK);
    assert(received==bytes && !memcmp(actual,replacement,bytes) && reader.calls==calls);
    /* A retry starts at the accepted prefix, including replacement bytes. */
    assert(fx_overlay_ranges_read(&streamed,offset,actual,bytes+1u,&received)==FX_BUSY);
    assert(received==bytes && reader.calls==calls+1u);
    reader.behavior=0u;
    uint32_t tail=0u;
    assert(fx_overlay_ranges_read(&streamed,offset+received,actual+received,1u,&tail)==FX_OK);
    assert(tail==1u);
    assert(fx_overlay_ranges_read(mapped,offset,expected,bytes+1u,&expected_bytes)==FX_OK);
    assert(!memcmp(actual,expected,expected_bytes));
    assert(fx_overlay_ranges_read(&streamed,source->bytes,actual,1u,&received)==FX_OK && !received);
    assert(fx_overlay_ranges_read(&streamed,source->bytes+1u,actual,1u,&received)==FX_BOUNDS);
    assert(fx_overlay_ranges_init_io(&streamed,recipe,recipe_bytes,source,&io)==FX_ARGUMENT);
    assert(fx_overlay_ranges_init_io(&streamed,recipe,recipe_bytes,&geometry,NULL)==FX_ARGUMENT);
}
int main(int argc,char **argv) {
    assert(argc==5);
    uint32_t recipe_bytes,original_bytes;
    uint8_t *recipe=file(argv[1],&recipe_bytes),*original=file(argv[2],&original_bytes);
    FxOverlayRangeOriginal source={.data=original+4096u,.bytes=70000u,.offset=4096u};
    assert(original_bytes>source.bytes+4096u);
    memset(source.application_sha256,0x11u,32u);
    FxOverlayRangeView view;
    assert(fx_overlay_ranges_init(&view,recipe,recipe_bytes,&source)==FX_OK);
    uint32_t actual=0u;
    uint8_t buffer[777];
    assert(fx_overlay_ranges_read(&view,0u,buffer,sizeof(buffer),&actual)==FX_STATE);
    assert(fx_overlay_ranges_verify(&view)==FX_BUSY);
    assert(fx_overlay_ranges_verify(&view)==FX_OK && fx_overlay_ranges_verify(&view)==FX_OK);
    verify_reader(recipe,recipe_bytes,&source,&view);
    /* Rebase the same resource without padding the original backing file. */
    uint8_t *rebased=malloc(recipe_bytes);
    assert(rebased);
    memcpy(rebased,recipe,recipe_bytes);
    FxOverlayRangeOriginal relocated=source;
    relocated.offset=UINT64_C(0x10000161000);
    for(uint32_t i=0u;i<8u;++i)
        rebased[FX_RANGE_HEADER_BYTES+96u+i]=(uint8_t)(relocated.offset>>(8u*i));
    FxOverlayRangeView relocated_view;
    assert(fx_overlay_ranges_init(&relocated_view,rebased,recipe_bytes,&relocated)==FX_OK);
    FxResult relocated_result;
    do {relocated_result=fx_overlay_ranges_verify(&relocated_view);} while(relocated_result==FX_BUSY);
    assert(relocated_result==FX_OK);
    verify_reader(rebased,recipe_bytes,&relocated,&relocated_view);
    free(rebased);
    FILE *output=fopen(argv[3],"wb");
    assert(output);
    for(uint32_t at=0u;at<source.bytes;at+=actual) {
        assert(fx_overlay_ranges_read(&view,at,buffer,sizeof(buffer),&actual)==FX_OK && actual);
        assert(fwrite(buffer,1u,actual,output)==actual);
    }
    assert(!fclose(output));
    assert(fx_overlay_ranges_read(&view,source.bytes,buffer,sizeof(buffer),&actual)==FX_OK && !actual);
    assert(fx_overlay_ranges_read(&view,source.bytes+1u,buffer,1u,&actual)==FX_BOUNDS);
    assert(fx_overlay_ranges_read(&view,0u,original+4096u,1u,&actual)==FX_ARGUMENT);
    original[5000]^=1u;
    assert(fx_overlay_ranges_init(&view,recipe,recipe_bytes,&source)==FX_OK);
    FxResult result;
    do {result=fx_overlay_ranges_verify(&view);} while(result==FX_BUSY);
    assert(result==FX_INTEGRITY && fx_overlay_ranges_read(&view,0u,buffer,1u,&actual)==FX_STATE);
    original[5000]^=1u;

    memset(source.application_sha256,0x22u,32u);
    source.data=original+2048u;
    source.bytes=60000u;
    source.offset=2048u;
    assert(fx_overlay_ranges_init(&view,recipe,recipe_bytes,&source)==FX_OK);
    do {result=fx_overlay_ranges_verify(&view);} while(result==FX_BUSY);
    assert(result==FX_OK);
    verify_reader(recipe,recipe_bytes,&source,&view);
    output=fopen(argv[4],"wb");
    assert(output);
    for(uint32_t at=0u;at<source.bytes;at+=actual) {
        assert(fx_overlay_ranges_read(&view,at,buffer,sizeof(buffer),&actual)==FX_OK && actual);
        assert(fwrite(buffer,1u,actual,output)==actual);
    }
    assert(!fclose(output));
    memset(source.application_sha256,0x33u,32u);
    assert(fx_overlay_ranges_init(&view,recipe,recipe_bytes,&source)==FX_EMPTY);
    recipe[0]^=1u;
    assert(fx_overlay_ranges_init(&view,recipe,recipe_bytes,&source)==FX_INTEGRITY);
    free(recipe);
    free(original);
    return 0;
}
