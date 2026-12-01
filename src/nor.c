#include "fenestra_nor.h"
#include "fenestra_memory.h"

static int overlap(const void *a,size_t an,const void *b,size_t bn) {
    uintptr_t x=(uintptr_t)a,y=(uintptr_t)b;
    if(x>UINTPTR_MAX-an || y>UINTPTR_MAX-bn)return 1;
    return an && bn && x<y+bn && y<x+an;
}

FxResult fx_nor_window_read(void *context,uint64_t offset,void *destination,
                           uint32_t bytes,uint32_t *actual) {
    if(actual)*actual=0u;
    const FxNorWindow *window=context;
    if(!window || !actual || (!destination && bytes) || !window->access.words ||
       (uintptr_t)destination>UINTPTR_MAX-bytes)return FX_ARGUMENT;
    const FxNorGeometry *g=&window->geometry;
    if(!g->bytes || ((g->mapped|g->physical|g->offset|g->bytes)&3u) ||
       g->mapped>UINT64_MAX-g->bytes || g->physical>UINT64_MAX-g->bytes ||
       g->offset>UINT64_MAX-g->bytes)return FX_ARGUMENT;
    if(offset<g->offset || offset-g->offset>g->bytes || bytes>g->bytes-(offset-g->offset))return FX_BOUNDS;
    if(bytes && ((uint64_t)(uintptr_t)destination<g->mapped+g->bytes &&
       g->mapped<(uint64_t)(uintptr_t)destination+bytes))return FX_ARGUMENT;
    if(overlap(destination,bytes,window,sizeof(*window)))return FX_ARGUMENT;
    uint32_t words[64];
    if(bytes) {
        uint64_t at=offset-g->offset;
        uint32_t skip=(uint32_t)(at&3u),take=bytes-*actual;
        if(take>sizeof(words)-skip)take=(uint32_t)sizeof(words)-skip;
        uint32_t count=(skip+take+3u)/4u;
        FxResult result=window->access.words(window->access.context,g->mapped+(at&~UINT64_C(3)),
            g->physical+(at&~UINT64_C(3)),words,count);
        if(result!=FX_OK)return result;
        for(uint32_t i=0u;i<take;++i) {
            uint32_t lane=skip+i;
            ((uint8_t *)destination)[*actual+i]=(uint8_t)(words[lane/4u]>>(8u*(lane&3u)));
        }
        *actual=take;
    }
    return FX_OK;
}

static void exchange(FxNorFragment *a,FxNorFragment *b) {
    FxNorFragment value=*a;*a=*b;*b=value;
}
static void sift(FxNorFragment *items,uint32_t root,uint32_t count) {
    while(root<count/2u) {
        uint32_t child=root*2u+1u;
        if(child+1u<count && items[child].offset<items[child+1u].offset)++child;
        if(items[root].offset>=items[child].offset)return;
        exchange(items+root,items+child);root=child;
    }
}
static void sort(FxNorFragment *items,uint32_t count) {
    for(uint32_t i=count/2u;i>0u;--i)sift(items,i-1u,count);
    for(uint32_t n=count;n>1u;--n){exchange(items,items+n-1u);sift(items,0u,n-1u);}
}

FxResult fx_nor_view_init(FxNorView *out,FxOverlayRangeIO original,uint64_t offset,uint64_t bytes,
    const uint8_t application[32],const FxOverlayRangeView *const *recipes,uint32_t count,
    FxNorFragment *storage,uint32_t capacity,uint32_t *required) {
    if(required)*required=0u;
    if(!out)return FX_ARGUMENT;
    *out=(FxNorView){0};
    if(!required || !original.read || !application || !bytes || offset>UINT64_MAX-bytes ||
       (count && !recipes) || (capacity && !storage) ||
       ((size_t)capacity*sizeof(*storage))/sizeof(*storage)!=capacity ||
       (uintptr_t)storage>UINTPTR_MAX-(size_t)capacity*sizeof(*storage))return FX_ARGUMENT;
    if(overlap(storage,(size_t)capacity*sizeof(*storage),out,sizeof(*out)))return FX_ARGUMENT;
    if(overlap(storage,(size_t)capacity*sizeof(*storage),recipes,(size_t)count*sizeof(*recipes)))return FX_ARGUMENT;
    uint32_t total=0u;
    for(uint32_t i=0u;i<count;++i) {
        const FxOverlayRangeView *v=recipes[i];
        if(!v || v->verified!=1u || !v->version)return FX_STATE;
        if(memcmp(v->version,application,32u) || v->original ||
           v->io.read!=original.read || v->io.context!=original.context)return FX_INTEGRITY;
        if(v->original_offset<offset || v->original_offset-offset>bytes ||
           v->bytes>bytes-(v->original_offset-offset))return FX_BOUNDS;
        if(v->segment_count>UINT32_MAX-total)return FX_BUDGET;
        total+=v->segment_count;
        if(overlap(storage,(size_t)capacity*sizeof(*storage),v->recipe,v->recipe_bytes) ||
           overlap(storage,(size_t)capacity*sizeof(*storage),v,sizeof(*v)))return FX_ARGUMENT;
    }
    *required=total;
    if(total>capacity)return FX_BUDGET;
    uint32_t used=0u;
    for(uint32_t i=0u;i<count;++i)for(uint32_t j=0u;j<recipes[i]->segment_count;++j) {
        uint32_t start,length;const uint8_t *data;
        FxResult result=fx_overlay_ranges_fragment(recipes[i],j,&start,&data,&length);
        if(result!=FX_OK)return result;
        storage[used++]=(FxNorFragment){.offset=recipes[i]->original_offset+start,.bytes=length,
            .recipe_bytes=recipes[i]->recipe_bytes,.data=data,.recipe=recipes[i]->recipe};
    }
    sort(storage,total);
    for(uint32_t i=1u;i<total;++i)
        if(storage[i].offset<storage[i-1u].offset+storage[i-1u].bytes)return FX_INTEGRITY;
    *out=(FxNorView){original,offset,bytes,storage,total};
    return FX_OK;
}

static FxResult check_read(const FxNorView *view,uint64_t offset,void *destination,uint32_t bytes) {
    if(!view || !view->original.read || (!destination && bytes) ||
       (uintptr_t)destination>UINTPTR_MAX-bytes)return FX_ARGUMENT;
    if(offset<view->offset || offset-view->offset>view->bytes ||
       bytes>view->bytes-(offset-view->offset))return FX_BOUNDS;
    if(view->original.read==fx_nor_window_read) {
        const FxNorWindow *window=view->original.context;
        if(!window)return FX_STATE;
        const FxNorGeometry *g=&window->geometry;
        if(bytes && ((uint64_t)(uintptr_t)destination<g->mapped+g->bytes &&
           g->mapped<(uint64_t)(uintptr_t)destination+bytes))return FX_ARGUMENT;
    }
    if(overlap(destination,bytes,view,sizeof(*view)) ||
       overlap(destination,bytes,view->fragments,(size_t)view->count*sizeof(*view->fragments)))return FX_ARGUMENT;
    /* Recipes can be reused by other snapshots. Never mutate any borrowed
     * replacement through an output alias, including fragments not read now. */
    for(uint32_t i=0u;i<view->count;++i)
        if(overlap(destination,bytes,view->fragments[i].recipe,view->fragments[i].recipe_bytes))return FX_ARGUMENT;
    return FX_OK;
}
static uint32_t first(const FxNorView *view,uint64_t offset) {
    uint32_t low=0u,high=view->count;
    while(low<high) {
        uint32_t mid=low+(high-low)/2u;
        if(view->fragments[mid].offset+view->fragments[mid].bytes<=offset)low=mid+1u;
        else high=mid;
    }
    return low;
}

FxResult fx_nor_view_read(const FxNorView *view,uint64_t offset,void *destination,
                         uint32_t bytes,uint32_t *actual) {
    if(!actual)return FX_ARGUMENT;
    *actual=0u;
    FxResult result=check_read(view,offset,destination,bytes);
    if(result!=FX_OK)return result;
    uint32_t index=first(view,offset);
    while(*actual<bytes) {
        uint64_t at=offset+*actual;
        uint32_t length=bytes-*actual;
        const FxNorFragment *part=index<view->count?view->fragments+index:NULL;
        if(part && at>=part->offset) {
            uint32_t used=(uint32_t)(at-part->offset);
            if(length>part->bytes-used)length=part->bytes-used;
            memcpy((uint8_t *)destination+*actual,part->data+used,length);
            if(used+length==part->bytes)++index;
        } else {
            if(part && part->offset-at<length)length=(uint32_t)(part->offset-at);
            uint32_t received=0u;
            result=view->original.read(view->original.context,at,(uint8_t *)destination+*actual,length,&received);
            if(received>length || (result==FX_OK && !received) || (result!=FX_OK && received))return FX_IO;
            *actual+=received;
            if(result!=FX_OK)return result;
            continue;
        }
        *actual+=length;
    }
    return FX_OK;
}

FxResult fx_nor_view_apply(const FxNorView *view,uint64_t offset,void *destination,uint32_t bytes) {
    FxResult result=check_read(view,offset,destination,bytes);
    if(result!=FX_OK)return result;
    uint64_t end=offset+bytes;
    for(uint32_t i=first(view,offset);i<view->count && view->fragments[i].offset<end;++i) {
        const FxNorFragment *part=view->fragments+i;
        uint64_t start=part->offset>offset?part->offset:offset,stop=part->offset+part->bytes;
        if(stop>end)stop=end;
        memcpy((uint8_t *)destination+(size_t)(start-offset),part->data+(size_t)(start-part->offset),(size_t)(stop-start));
    }
    return FX_OK;
}
