#include "fenestra_video_configuration.h"
#include "fenestra_memory.h"
#include <stddef.h>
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
        if(!m.label[0] || !m.native_codec || !m.native_family || !m.stock_row)return FX_ARGUMENT;
        uint32_t n=0;while(n<sizeof(m.label) && m.label[n]) {
            if((uint8_t)m.label[n]<32u || (uint8_t)m.label[n]>126u)return FX_ARGUMENT;
            ++n;
        }
        if(n==sizeof(m.label))return FX_ARGUMENT;
        for(uint32_t j=0;j<i;++j)if(seen_ids[j]==m.profile.mode_id)return FX_ARGUMENT;
        seen_ids[i]=m.profile.mode_id;
        for(uint32_t j=0;j<FX_VIDEO_RECORDS;++j) {
            r=fx_record_check(&m.records[j]);if(r!=FX_OK)return r;
        }
    }
    return FX_OK;
}
