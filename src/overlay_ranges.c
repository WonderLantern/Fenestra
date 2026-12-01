#include "fenestra_overlay_ranges.h"
#include "fenestra_memory.h"

static uint32_t word(const uint8_t *p) {
    return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;
}
static uint64_t wide(const uint8_t *p) {
    return word(p)|(uint64_t)word(p+4)<<32;
}

/* Require canonical contiguous tables/data and sorted disjoint ranges. Each
 * version can use different coordinates, size, hashes and replacement bytes. */
static FxResult check_recipe(const uint8_t *p,uint32_t bytes) {
    if(bytes<FX_RANGE_HEADER_BYTES || memcmp(p,"FNR1",4u) ||
       word(p+4)!=1u || word(p+8)!=bytes)return FX_INTEGRITY;
    uint32_t versions=word(p+12);
    if(!versions || versions>(bytes-FX_RANGE_HEADER_BYTES)/FX_RANGE_VERSION_BYTES)return FX_BOUNDS;
    uint32_t cursor=FX_RANGE_HEADER_BYTES+versions*FX_RANGE_VERSION_BYTES;
    for(uint32_t i=0;i<versions;++i) {
        const uint8_t *v=p+FX_RANGE_HEADER_BYTES+i*FX_RANGE_VERSION_BYTES;
        uint32_t length=word(v+104),count=word(v+108),table=word(v+112);
        if(!length || wide(v+96)>UINT64_MAX-length || word(v+116) || !count ||
           table!=cursor || count>(bytes-cursor)/FX_RANGE_SEGMENT_BYTES)return FX_BOUNDS;
        cursor+=count*FX_RANGE_SEGMENT_BYTES;
        uint32_t previous=0u;
        for(uint32_t j=0;j<count;++j) {
            const uint8_t *segment=p+table+j*FX_RANGE_SEGMENT_BYTES;
            uint32_t start=word(segment),end=word(segment+4),data=word(segment+8),reserved=word(segment+12);
            if(start<previous || start>=end || end>length || reserved || data!=cursor ||
               end-start>bytes-cursor)return FX_BOUNDS;
            previous=end;
            cursor+=end-start;
        }
    }
    return cursor==bytes?FX_OK:FX_INTEGRITY;
}

static FxResult select_version(const uint8_t *recipe,uint32_t bytes,const uint8_t identity[32],
                               const uint8_t **version) {
    if(!recipe || !identity || (uintptr_t)recipe>UINTPTR_MAX-bytes)return FX_ARGUMENT;
    FxResult result=check_recipe(recipe,bytes);
    if(result!=FX_OK)return result;
    const uint8_t *selected=NULL;
    for(uint32_t i=0;i<word(recipe+12);++i) {
        const uint8_t *entry=recipe+FX_RANGE_HEADER_BYTES+i*FX_RANGE_VERSION_BYTES;
        if(memcmp(entry,identity,32u))continue;
        if(selected)return FX_INTEGRITY;
        selected=entry;
    }
    *version=selected;
    return selected?FX_OK:FX_EMPTY;
}

FxResult fx_overlay_ranges_region(const void *recipe,uint32_t bytes,const uint8_t identity[32],
                                  FxOverlayRangeRegion *region) {
    if(!region)return FX_ARGUMENT;
    *region=(FxOverlayRangeRegion){0};
    const uint8_t *version;
    FxResult result=select_version(recipe,bytes,identity,&version);
    if(result!=FX_OK)return result;
    *region=(FxOverlayRangeRegion){.offset=wide(version+96),.bytes=word(version+104)};
    return FX_OK;
}

static FxResult init_view(FxOverlayRangeView *view,const void *recipe,uint32_t bytes,
                          const FxOverlayRangeOriginal *source,const FxOverlayRangeIO *io) {
    if(!view)return FX_ARGUMENT;
    *view=(FxOverlayRangeView){0};
    if(!source || !source->bytes || source->offset>UINT64_MAX-source->bytes)return FX_ARGUMENT;
    if(io) {
        if(!io->read || source->data)return FX_ARGUMENT;
    } else if(!source->data || (uintptr_t)source->data>UINTPTR_MAX-source->bytes)return FX_ARGUMENT;
    const uint8_t *version;
    FxResult result=select_version(recipe,bytes,source->application_sha256,&version);
    if(result!=FX_OK)return result;
    if(wide(version+96)!=source->offset || word(version+104)!=source->bytes)return FX_INTEGRITY;
    *view=(FxOverlayRangeView){.recipe=recipe,.recipe_bytes=bytes,.version=version,
        .original=source->data,.bytes=source->bytes,.segments=word(version+112),
        .segment_count=word(version+108),.original_offset=source->offset};
    if(io)view->io=*io;
    fx_sha256_init(&view->original_hash);
    fx_sha256_init(&view->result_hash);
    return FX_OK;
}

FxResult fx_overlay_ranges_init(FxOverlayRangeView *view,const void *recipe,uint32_t bytes,
                                 const FxOverlayRangeOriginal *source) {
    return init_view(view,recipe,bytes,source,NULL);
}

FxResult fx_overlay_ranges_init_io(FxOverlayRangeView *view,const void *recipe,uint32_t bytes,
    const FxOverlayRangeOriginal *source,const FxOverlayRangeIO *io) {
    if(!io) {
        if(view)*view=(FxOverlayRangeView){0};
        return FX_ARGUMENT;
    }
    return init_view(view,recipe,bytes,source,io);
}

/* Return one contiguous replacement span, or NULL for original bytes. Binary
 * search keeps seeks practical for recipes with many independent segments. */
static const uint8_t *span(const FxOverlayRangeView *view,uint32_t at,uint32_t *length) {
    uint32_t low=0u,high=view->segment_count;
    while(low<high) {
        uint32_t mid=low+(high-low)/2u;
        const uint8_t *segment=view->recipe+view->segments+mid*FX_RANGE_SEGMENT_BYTES;
        if(word(segment+4)<=at)low=mid+1u;
        else high=mid;
    }
    uint32_t end=view->bytes;
    if(low<view->segment_count) {
        const uint8_t *segment=view->recipe+view->segments+low*FX_RANGE_SEGMENT_BYTES;
        uint32_t start=word(segment);
        if(at>=start) {
            *length=word(segment+4)-at;
            return view->recipe+word(segment+8)+(at-start);
        }
        end=start;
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
        uint32_t count;
        const uint8_t *data=span(view,view->verify_offset+used,&count);
        if(!data)data=original+used;
        if(count>bytes-used)count=bytes-used;
        result=fx_sha256_update(&result_hash,data,count);
        if(result!=FX_OK)return result;
        used+=count;
    }
    view->original_hash=original_hash;
    view->result_hash=result_hash;
    view->verify_offset+=used;
    if(view->verify_offset<view->bytes)return FX_BUSY;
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
    uint32_t bytes=view->bytes-view->verify_offset;
    if(bytes>FX_RANGE_VERIFY_STEP)bytes=FX_RANGE_VERIFY_STEP;
    return verify_chunk(view,view->original+view->verify_offset,bytes);
}

static int destination_valid(const FxOverlayRangeView *view,void *destination,uint32_t bytes) {
    uintptr_t target=(uintptr_t)destination;
    if((!destination && bytes) || target>UINTPTR_MAX-bytes)return 0;
    if(!bytes)return 1;
    if(view->original && target<(uintptr_t)view->original+view->bytes &&
       (uintptr_t)view->original<target+bytes)return 0;
    return !(target<(uintptr_t)view->recipe+view->recipe_bytes && (uintptr_t)view->recipe<target+bytes) &&
           !(target<(uintptr_t)view+sizeof(*view) && (uintptr_t)view<target+bytes);
}

static FxResult read_original(const FxOverlayRangeView *view,uint32_t offset,void *destination,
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
    uint32_t bytes=view->bytes-view->verify_offset;
    if(bytes>FX_RANGE_VERIFY_STEP)bytes=FX_RANGE_VERIFY_STEP;
    if(bytes>scratch_bytes)bytes=scratch_bytes;
    uint32_t actual=0u;
    FxResult result=read_original(view,view->verify_offset,scratch,bytes,&actual);
    if(result!=FX_OK)return result;
    return verify_chunk(view,scratch,actual);
}

FxResult fx_overlay_ranges_read(const FxOverlayRangeView *view,uint32_t offset,
                                void *destination,uint32_t bytes,uint32_t *actual) {
    if(actual)*actual=0u;
    if(!view || !actual || (!destination && bytes))return FX_ARGUMENT;
    if(view->verified!=1u)return FX_STATE;
    if(offset>view->bytes)return FX_BOUNDS;
    if(bytes>view->bytes-offset)bytes=view->bytes-offset;
    /* A caller cannot use read to overwrite its source recipe or original. */
    if(!destination_valid(view,destination,bytes))return FX_ARGUMENT;
    uint32_t copied=0u;
    while(copied<bytes) {
        uint32_t count;
        const uint8_t *data=span(view,offset+copied,&count);
        if(count>bytes-copied)count=bytes-copied;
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

FxResult fx_overlay_ranges_fragment(const FxOverlayRangeView *view,uint32_t index,
    uint32_t *offset,const uint8_t **data,uint32_t *bytes) {
    if(!view || !offset || !data || !bytes)return FX_ARGUMENT;
    if(view->verified!=1u)return FX_STATE;
    if(index>=view->segment_count)return FX_EMPTY;
    const uint8_t *entry=view->recipe+view->segments+index*FX_RANGE_SEGMENT_BYTES;
    *offset=word(entry);
    *data=view->recipe+word(entry+8);
    *bytes=word(entry+4)-*offset;
    return FX_OK;
}
