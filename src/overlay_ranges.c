#include "fenestra_overlay_ranges.h"
#include "fenestra_memory.h"

static uint32_t word(const uint8_t *p) {
    return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;
}
static uint64_t wide(const uint8_t *p) {
    return word(p)|(uint64_t)word(p+4)<<32;
}

/* Require canonical contiguous tables/data and sorted disjoint ranges.
 * Supports both FNR1 (32-bit offsets) and FNR2 (64-bit offsets/lengths). */
static FxResult check_recipe_v1(const uint8_t *p,uint64_t bytes) {
    if(bytes<FX_RANGE_HEADER_BYTES || bytes>UINT32_MAX || memcmp(p,"FNR1",4u) ||
       word(p+4)!=1u || (uint64_t)word(p+8)!=bytes)return FX_INTEGRITY;
    uint32_t total=(uint32_t)bytes;
    uint32_t versions=word(p+12);
    if(!versions || versions>(total-FX_RANGE_HEADER_BYTES)/FX_RANGE_VERSION_BYTES)return FX_BOUNDS;
    uint32_t cursor=FX_RANGE_HEADER_BYTES+versions*FX_RANGE_VERSION_BYTES;
    for(uint32_t i=0;i<versions;++i) {
        const uint8_t *v=p+FX_RANGE_HEADER_BYTES+i*FX_RANGE_VERSION_BYTES;
        uint32_t length=word(v+104),count=word(v+108),table=word(v+112);
        if(!length || wide(v+96)>UINT64_MAX-length || word(v+116) || !count ||
           table!=cursor || count>(total-cursor)/FX_RANGE_SEGMENT_BYTES)return FX_BOUNDS;
        cursor+=count*FX_RANGE_SEGMENT_BYTES;
        uint32_t previous=0u;
        for(uint32_t j=0;j<count;++j) {
            const uint8_t *segment=p+table+j*FX_RANGE_SEGMENT_BYTES;
            uint32_t start=word(segment),end=word(segment+4),data=word(segment+8),reserved=word(segment+12);
            if(start<previous || start>=end || end>length || reserved || data!=cursor ||
               end-start>total-cursor)return FX_BOUNDS;
            previous=end;
            cursor+=end-start;
        }
    }
    return cursor==total?FX_OK:FX_INTEGRITY;
}

static FxResult check_recipe_v2(const uint8_t *p,uint64_t bytes) {
    if(bytes<FX_RANGE_V2_HEADER_BYTES || memcmp(p,"FNR2",4u) ||
       word(p+4)!=2u || wide(p+8)!=bytes || word(p+20)!=0u)return FX_INTEGRITY;
    uint32_t versions=word(p+16);
    if(!versions || (uint64_t)versions>(bytes-FX_RANGE_V2_HEADER_BYTES)/FX_RANGE_V2_VERSION_BYTES)return FX_BOUNDS;
    uint64_t cursor=FX_RANGE_V2_HEADER_BYTES+(uint64_t)versions*FX_RANGE_V2_VERSION_BYTES;
    for(uint32_t i=0;i<versions;++i) {
        const uint8_t *v=p+FX_RANGE_V2_HEADER_BYTES+(uint64_t)i*FX_RANGE_V2_VERSION_BYTES;
        uint64_t offset=wide(v+96),length=wide(v+104),table=wide(v+112);
        uint32_t count=word(v+120),flags=word(v+124);
        uint64_t reserved=wide(v+128);
        if(!length || offset>UINT64_MAX-length || flags || reserved || !count ||
           table!=cursor || (uint64_t)count>(bytes-cursor)/FX_RANGE_V2_SEGMENT_BYTES)return FX_BOUNDS;
        cursor+=(uint64_t)count*FX_RANGE_V2_SEGMENT_BYTES;
        uint64_t previous=0u;
        for(uint32_t j=0;j<count;++j) {
            const uint8_t *segment=p+table+(uint64_t)j*FX_RANGE_V2_SEGMENT_BYTES;
            uint64_t start=wide(segment),end=wide(segment+8),data=wide(segment+16);
            if(start<previous || start>=end || end>length || data!=cursor ||
               end-start>bytes-cursor)return FX_BOUNDS;
            previous=end;
            cursor+=end-start;
        }
    }
    return cursor==bytes?FX_OK:FX_INTEGRITY;
}

static FxResult select_version(const uint8_t *recipe,uint64_t bytes,const uint8_t identity[32],
                               const uint8_t **version,uint32_t *fmt_out) {
    if(!recipe || !identity || bytes<4u || (uint64_t)(uintptr_t)recipe>UINTPTR_MAX-bytes)return FX_ARGUMENT;
    uint32_t fmt=0u;
    FxResult result=FX_INTEGRITY;
    if(!memcmp(recipe,"FNR1",4u)){fmt=1u;result=check_recipe_v1(recipe,bytes);}
    else if(!memcmp(recipe,"FNR2",4u)){fmt=2u;result=check_recipe_v2(recipe,bytes);}
    else return FX_INTEGRITY;
    if(result!=FX_OK)return result;
    const uint8_t *selected=NULL;
    uint32_t versions=(fmt==1u)?word(recipe+12):word(recipe+16);
    uint64_t hdr=(fmt==1u)?FX_RANGE_HEADER_BYTES:FX_RANGE_V2_HEADER_BYTES;
    uint64_t stride=(fmt==1u)?FX_RANGE_VERSION_BYTES:FX_RANGE_V2_VERSION_BYTES;
    for(uint32_t i=0;i<versions;++i) {
        const uint8_t *entry=recipe+hdr+(uint64_t)i*stride;
        if(memcmp(entry,identity,32u))continue;
        if(selected)return FX_INTEGRITY;
        selected=entry;
    }
    *version=selected;
    if(fmt_out)*fmt_out=fmt;
    return selected?FX_OK:FX_EMPTY;
}

static void version_geometry(const uint8_t *v,uint32_t fmt,
                             uint64_t *off_out,uint64_t *len_out,uint32_t *cnt_out,uint64_t *tbl_out) {
    if(fmt==1u) {
        *off_out=wide(v+96);
        *len_out=word(v+104);
        *cnt_out=word(v+108);
        *tbl_out=word(v+112);
    } else {
        *off_out=wide(v+96);
        *len_out=wide(v+104);
        *tbl_out=wide(v+112);
        *cnt_out=word(v+120);
    }
}

FxResult fx_overlay_ranges_region64(const void *recipe,uint64_t bytes,const uint8_t identity[32],
                                    FxOverlayRangeRegion64 *region) {
    if(!region)return FX_ARGUMENT;
    *region=(FxOverlayRangeRegion64){0};
    const uint8_t *version=NULL;
    uint32_t fmt=0u;
    FxResult result=select_version(recipe,bytes,identity,&version,&fmt);
    if(result!=FX_OK)return result;
    uint64_t off=0u,len=0u,tbl=0u;uint32_t cnt=0u;
    version_geometry(version,fmt,&off,&len,&cnt,&tbl);
    *region=(FxOverlayRangeRegion64){.offset=off,.bytes=len};
    return FX_OK;
}

FxResult fx_overlay_ranges_region(const void *recipe,uint32_t bytes,const uint8_t identity[32],
                                  FxOverlayRangeRegion *region) {
    if(!region)return FX_ARGUMENT;
    *region=(FxOverlayRangeRegion){0};
    FxOverlayRangeRegion64 r64={0};
    FxResult result=fx_overlay_ranges_region64(recipe,bytes,identity,&r64);
    if(result!=FX_OK)return result;
    if(r64.bytes>UINT32_MAX)return FX_BOUNDS;
    *region=(FxOverlayRangeRegion){.offset=r64.offset,.bytes=(uint32_t)r64.bytes};
    return FX_OK;
}

static FxResult init_view64(FxOverlayRangeView *view,const void *recipe,uint64_t bytes,
                            const FxOverlayRangeOriginal64 *source,const FxOverlayRangeIO *io) {
    if(!view)return FX_ARGUMENT;
    *view=(FxOverlayRangeView){0};
    if(!source || !source->bytes || source->offset>UINT64_MAX-source->bytes)return FX_ARGUMENT;
    if(io) {
        if(!io->read || source->data)return FX_ARGUMENT;
    } else if(!source->data || (uint64_t)(uintptr_t)source->data>UINTPTR_MAX-source->bytes)return FX_ARGUMENT;
    const uint8_t *version=NULL;
    uint32_t fmt=0u;
    FxResult result=select_version(recipe,bytes,source->application_sha256,&version,&fmt);
    if(result!=FX_OK)return result;
    uint64_t off=0u,len=0u,tbl=0u;uint32_t cnt=0u;
    version_geometry(version,fmt,&off,&len,&cnt,&tbl);
    if(off!=source->offset || len!=source->bytes)return FX_INTEGRITY;
    *view=(FxOverlayRangeView){
        .recipe=recipe,
        .recipe_bytes=bytes<=UINT32_MAX?(uint32_t)bytes:UINT32_MAX,
        .version=version,
        .original=source->data,
        .bytes=source->bytes<=UINT32_MAX?(uint32_t)source->bytes:UINT32_MAX,
        .segments=tbl<=UINT32_MAX?(uint32_t)tbl:UINT32_MAX,
        .segment_count=cnt,
        .original_offset=source->offset,
        .recipe_bytes64=bytes,
        .bytes64=source->bytes,
        .segments64=tbl,
        .verify_offset64=0u,
        .format_version=fmt,
    };
    if(io)view->io=*io;
    fx_sha256_init(&view->original_hash);
    fx_sha256_init(&view->result_hash);
    return FX_OK;
}

FxResult fx_overlay_ranges_init64(FxOverlayRangeView *view,const void *recipe,uint64_t bytes,
                                  const FxOverlayRangeOriginal64 *source) {
    return init_view64(view,recipe,bytes,source,NULL);
}

FxResult fx_overlay_ranges_init_io64(FxOverlayRangeView *view,const void *recipe,uint64_t bytes,
    const FxOverlayRangeOriginal64 *source,const FxOverlayRangeIO *io) {
    if(!io) {
        if(view)*view=(FxOverlayRangeView){0};
        return FX_ARGUMENT;
    }
    return init_view64(view,recipe,bytes,source,io);
}

FxResult fx_overlay_ranges_init(FxOverlayRangeView *view,const void *recipe,uint32_t bytes,
                                 const FxOverlayRangeOriginal *source) {
    if(!source){if(view)*view=(FxOverlayRangeView){0};return FX_ARGUMENT;}
    FxOverlayRangeOriginal64 s64={.data=source->data,.bytes=source->bytes,.offset=source->offset};
    memcpy(s64.application_sha256,source->application_sha256,32u);
    return init_view64(view,recipe,bytes,&s64,NULL);
}

FxResult fx_overlay_ranges_init_io(FxOverlayRangeView *view,const void *recipe,uint32_t bytes,
    const FxOverlayRangeOriginal *source,const FxOverlayRangeIO *io) {
    if(!source || !io){if(view)*view=(FxOverlayRangeView){0};return FX_ARGUMENT;}
    FxOverlayRangeOriginal64 s64={.data=source->data,.bytes=source->bytes,.offset=source->offset};
    memcpy(s64.application_sha256,source->application_sha256,32u);
    return init_view64(view,recipe,bytes,&s64,io);
}

static void seg_decode(const FxOverlayRangeView *view,uint32_t index,
                       uint64_t *start,uint64_t *end,uint64_t *data) {
    if(view->format_version==2u) {
        const uint8_t *s=view->recipe+view->segments64+(uint64_t)index*FX_RANGE_V2_SEGMENT_BYTES;
        *start=wide(s);*end=wide(s+8);*data=wide(s+16);
    } else {
        const uint8_t *s=view->recipe+view->segments64+(uint64_t)index*FX_RANGE_SEGMENT_BYTES;
        *start=word(s);*end=word(s+4);*data=word(s+8);
    }
}

/* Return one contiguous replacement span, or NULL for original bytes. Binary
 * search keeps seeks practical for recipes with many independent segments. */
static const uint8_t *span64(const FxOverlayRangeView *view,uint64_t at,uint64_t *length) {
    uint32_t low=0u,high=view->segment_count;
    while(low<high) {
        uint32_t mid=low+(high-low)/2u;
        uint64_t s=0u,e=0u,d=0u;
        seg_decode(view,mid,&s,&e,&d);
        if(e<=at)low=mid+1u;
        else high=mid;
    }
    uint64_t end=view->bytes64;
    if(low<view->segment_count) {
        uint64_t s=0u,e=0u,d=0u;
        seg_decode(view,low,&s,&e,&d);
        if(at>=s) {
            *length=e-at;
            return view->recipe+d+(at-s);
        }
        end=s;
    }
    *length=end-at;
    return NULL;
}

static FxResult verify_chunk(FxOverlayRangeView *view,const uint8_t *original,uint32_t bytes) {
    FxSha256 original_hash=view->original_hash,result_hash=view->result_hash;
    FxResult result=fx_sha256_update(&original_hash,original,bytes);
    if(result!=FX_OK)return result;
    uint32_t used=0u;
    while(used<bytes) {
        uint64_t count64=0u;
        const uint8_t *data=span64(view,view->verify_offset64+used,&count64);
        if(!data)data=original+used;
        uint32_t count=count64>(uint64_t)(bytes-used)?(bytes-used):(uint32_t)count64;
        result=fx_sha256_update(&result_hash,data,count);
        if(result!=FX_OK)return result;
        used+=count;
    }
    view->original_hash=original_hash;
    view->result_hash=result_hash;
    view->verify_offset64+=used;
    view->verify_offset=view->verify_offset64<=UINT32_MAX?(uint32_t)view->verify_offset64:UINT32_MAX;
    if(view->verify_offset64<view->bytes64)return FX_BUSY;
    uint8_t original_digest[32],output[32];
    fx_sha256_final(&view->original_hash,original_digest);
    fx_sha256_final(&view->result_hash,output);
    if(memcmp(original_digest,view->version+32u,32u) || memcmp(output,view->version+64u,32u)) {
        view->verified=2u;
        return FX_INTEGRITY;
    }
    view->verified=1u;
    return FX_OK;
}

FxResult fx_overlay_ranges_verify(FxOverlayRangeView *view) {
    if(!view || !view->version)return FX_STATE;
    if(view->verified==1u)return FX_OK;
    if(view->verified==2u)return FX_INTEGRITY;
    if(!view->original)return FX_ARGUMENT;
    uint64_t rem=view->bytes64-view->verify_offset64;
    uint32_t bytes=rem>FX_RANGE_VERIFY_STEP?FX_RANGE_VERIFY_STEP:(uint32_t)rem;
    return verify_chunk(view,view->original+view->verify_offset64,bytes);
}

static int destination_valid(const FxOverlayRangeView *view,void *destination,uint32_t bytes) {
    uintptr_t target=(uintptr_t)destination;
    if((!destination && bytes) || target>UINTPTR_MAX-bytes)return 0;
    if(!bytes)return 1;
    if(view->original && (uint64_t)target<(uint64_t)(uintptr_t)view->original+view->bytes64 &&
       (uint64_t)(uintptr_t)view->original<(uint64_t)target+bytes)return 0;
    return !((uint64_t)target<(uint64_t)(uintptr_t)view->recipe+view->recipe_bytes64 &&
             (uint64_t)(uintptr_t)view->recipe<(uint64_t)target+bytes) &&
           !(target<(uintptr_t)view+sizeof(*view) && (uintptr_t)view<target+bytes);
}

static FxResult read_original(const FxOverlayRangeView *view,uint64_t offset,void *destination,
                              uint32_t bytes,uint32_t *actual) {
    *actual=0u;
    if(view->original) {
        memcpy(destination,view->original+offset,bytes);
        *actual=bytes;
        return FX_OK;
    }
    uint32_t count=0u;
    FxResult result=view->io.read(view->io.context,view->original_offset+offset,destination,bytes,&count);
    if(count>bytes || (result!=FX_OK && count) || (result==FX_OK && !count))return FX_IO;
    if(result==FX_OK)*actual=count;
    return result;
}

FxResult fx_overlay_ranges_verify_io(FxOverlayRangeView *view,void *scratch,uint32_t scratch_bytes) {
    if(!view || !view->version)return FX_STATE;
    if(view->verified==1u)return FX_OK;
    if(view->verified==2u)return FX_INTEGRITY;
    if(!scratch_bytes || !destination_valid(view,scratch,scratch_bytes))return FX_ARGUMENT;
    uint64_t rem=view->bytes64-view->verify_offset64;
    uint32_t bytes=rem>FX_RANGE_VERIFY_STEP?FX_RANGE_VERIFY_STEP:(uint32_t)rem;
    if(bytes>scratch_bytes)bytes=scratch_bytes;
    uint32_t actual=0u;
    FxResult result=read_original(view,view->verify_offset64,scratch,bytes,&actual);
    if(result!=FX_OK)return result;
    return verify_chunk(view,scratch,actual);
}

FxResult fx_overlay_ranges_read64(const FxOverlayRangeView *view,uint64_t offset,
                                  void *destination,uint32_t bytes,uint32_t *actual) {
    if(actual)*actual=0u;
    if(!view || !actual || (!destination && bytes))return FX_ARGUMENT;
    if(view->verified!=1u)return FX_STATE;
    if(offset>view->bytes64)return FX_BOUNDS;
    uint64_t rem=view->bytes64-offset;
    if((uint64_t)bytes>rem)bytes=(uint32_t)rem;
    /* A caller cannot use read to overwrite its source recipe or original. */
    if(!destination_valid(view,destination,bytes))return FX_ARGUMENT;
    uint32_t copied=0u;
    while(copied<bytes) {
        uint64_t count64=0u;
        const uint8_t *data=span64(view,offset+copied,&count64);
        uint32_t count=count64>(uint64_t)(bytes-copied)?(bytes-copied):(uint32_t)count64;
        if(data)memcpy((uint8_t *)destination+copied,data,count);
        else {
            uint32_t received=0u;
            FxResult result=read_original(view,offset+copied,(uint8_t *)destination+copied,count,&received);
            if(result!=FX_OK) {
                *actual=copied;
                return result;
            }
            count=received;
        }
        copied+=count;
    }
    *actual=copied;
    return FX_OK;
}

FxResult fx_overlay_ranges_read(const FxOverlayRangeView *view,uint32_t offset,
                                void *destination,uint32_t bytes,uint32_t *actual) {
    return fx_overlay_ranges_read64(view,offset,destination,bytes,actual);
}

FxResult fx_overlay_ranges_fragment64(const FxOverlayRangeView *view,uint32_t index,
    uint64_t *offset,const uint8_t **data,uint64_t *bytes) {
    if(!view || !offset || !data || !bytes)return FX_ARGUMENT;
    if(view->verified!=1u)return FX_STATE;
    if(index>=view->segment_count)return FX_EMPTY;
    uint64_t s=0u,e=0u,d=0u;
    seg_decode(view,index,&s,&e,&d);
    *offset=s;
    *data=view->recipe+d;
    *bytes=e-s;
    return FX_OK;
}

FxResult fx_overlay_ranges_fragment(const FxOverlayRangeView *view,uint32_t index,
    uint32_t *offset,const uint8_t **data,uint32_t *bytes) {
    if(!offset || !bytes)return FX_ARGUMENT;
    uint64_t off64=0u,len64=0u;
    FxResult r=fx_overlay_ranges_fragment64(view,index,&off64,data,&len64);
    if(r!=FX_OK)return r;
    if(off64>UINT32_MAX || len64>UINT32_MAX)return FX_BOUNDS;
    *offset=(uint32_t)off64;
    *bytes=(uint32_t)len64;
    return FX_OK;
}
