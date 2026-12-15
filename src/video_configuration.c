#include "fenestra_video_configuration.h"
#include "fenestra_memory.h"
#include <stddef.h>
static int valid_utf8_label(const char *s,uint32_t capacity) {
    if(!s || !capacity || !s[0])return 0;
    uint32_t i=0u;
    while(i<capacity && s[i]) {
        uint8_t b=(uint8_t)s[i++];
        if(b<0x20u || b==0x7fu)return 0;
        if(b<0x80u)continue;
        uint32_t cp=0u,extra=0u,min_cp=0u;
        if(b>=0xc2u && b<=0xdfu){cp=b&0x1fu;extra=1u;min_cp=0x80u;}
        else if(b>=0xe0u && b<=0xefu){cp=b&0x0fu;extra=2u;min_cp=0x800u;}
        else if(b>=0xf0u && b<=0xf4u){cp=b&0x07u;extra=3u;min_cp=0x10000u;}
        else return 0;
        if(extra>=capacity-i)return 0;
        for(uint32_t k=0u;k<extra;++k) {
            uint8_t c=(uint8_t)s[i++];
            if((c&0xc0u)!=0x80u)return 0;
            cp=(cp<<6u)|(c&0x3fu);
        }
        if(cp<min_cp || cp>0x10ffffu || (cp>=0xd800u && cp<=0xdfffu))return 0;
    }
    return i>0u && i<capacity;
}
FxResult fx_video_configuration_check(const void *data,uint32_t bytes) {
    if(!data || bytes<sizeof(FxVideoConfigurationData))return FX_ARGUMENT;
    FxVideoConfigurationData hdr;
    memcpy(&hdr,data,sizeof(hdr));
    if((hdr.abi!=FX_VIDEO_CONFIGURATION_ABI && hdr.abi!=FX_VIDEO_LEGACY_ABI) || hdr.bytes!=bytes ||
       !hdr.count || hdr.count>FX_VIDEO_MAX_MODES || hdr.reserved)return FX_ARGUMENT;
    if(hdr.abi==FX_VIDEO_LEGACY_ABI) {
        if(hdr.count>FX_VIDEO_MODES || bytes!=sizeof(FxVideoConfiguration))return FX_ARGUMENT;
    } else if(bytes!=fx_video_configuration_bytes(hdr.count))return FX_ARGUMENT;
    const uint8_t *base=(const uint8_t *)data+offsetof(FxVideoConfigurationData,modes);
    uint32_t seen_ids[FX_VIDEO_MAX_MODES];
    for(uint32_t i=0;i<hdr.count;++i) {
        FxVideoConfigurationMode m;
        memcpy(&m,base+(size_t)i*sizeof(m),sizeof(m));
        FxResult r=fx_capture_profile_check(&m.profile);if(r!=FX_OK)return r;
        /* Target-specific table bounds (e.g. ZR C1.10 row_template < 109 and
         * quick_template < 17) are enforced by each camera's Port adapter, not
         * in shared Core (P1-22). */
        if(!m.native_codec || !m.native_family || !m.stock_row)return FX_ARGUMENT;
        if(!valid_utf8_label(m.label,(uint32_t)sizeof(m.label)))return FX_ARGUMENT;
        for(uint32_t j=0;j<i;++j)if(seen_ids[j]==m.profile.mode_id)return FX_ARGUMENT;
        seen_ids[i]=m.profile.mode_id;
        for(uint32_t j=0;j<FX_VIDEO_RECORDS;++j) {
            r=fx_record_check(&m.records[j]);if(r!=FX_OK)return r;
        }
    }
    return FX_OK;
}
