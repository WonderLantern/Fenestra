#include "fenestra_video_configuration.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* Pure in-memory descriptor validation. No target code or device access. */
static void label(char out[48],uint32_t cp,unsigned prefix){
    memset(out,0,48);memset(out,'x',prefix);
    out[prefix]=0xf0u|(cp>>18);
    out[prefix+1]=0x80u|((cp>>12)&63u);
    out[prefix+2]=0x80u|((cp>>6)&63u);
    out[prefix+3]=0x80u|(cp&63u);
}
static void metadata(FxVideoConfigurationMode *m,uint32_t index){
    m->profile=(FxCaptureProfile){.abi=FX_CAPTURE_ABI,.bytes=sizeof(FxCaptureProfile),.mode_id=index+1,.codec=FX_CAPTURE_CODEC_H264,
      .source={1920,1080},.stored={1920,1080},.active_source={0,0,1920,1080},.active_stored={0,0,1920,1080},.fps_num=30,.fps_den=1,
      .file_bytes_per_second=1000000,.preview={640,360},.preview_source={0,0,1920,1080}};
    m->native_codec=1;m->native_family=1;m->stock_row=1;
    for(unsigned j=0;j<FX_VIDEO_RECORDS;++j)m->records[j]=(FxRecordProgram){.abi=1,.bytes=4,.count=1,.edit={{.offset=0,.width=1,.before=0,.after=0}}};
}
int main(void){
    const uint32_t codepoints[]={0x10000,0x10348,0x1f600,0x20000,0x2a6df,0x10fffd};
    unsigned checks=0;
    for(unsigned count=1;count<=64;count++){
        uint32_t size=fx_video_configuration_bytes(count);
        FxVideoConfigurationData *d=calloc(1,size);assert(d);
        d->abi=FX_VIDEO_CONFIGURATION_ABI;d->bytes=size;d->count=count;
        for(unsigned i=0;i<count;i++)metadata(&d->modes[i],i);
        for(unsigned n=0;n<sizeof codepoints/sizeof *codepoints;n++){
            for(unsigned i=0;i<count;i++)label(d->modes[i].label,codepoints[n],(i+n)%2?0:43);
            assert(fx_video_configuration_check(d,size)==FX_OK);checks++;
        }
        free(d);
    }
    printf("PASS %u valid supplementary-plane UTF-8 display label descriptor checks across 1–64 modes\n",checks);
}
