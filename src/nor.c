#include "fenestra_nor.h"
#include "fenestra_memory.h"

FxResult fx_nor_guarded_words(void *context,uint64_t mapped,uint64_t physical,
                            uint32_t *out,uint32_t count) {
    const FxNorGuard *guard=context;
    if(!guard || !guard->mutex || !guard->try_lock || !guard->unlock ||
       !guard->access.words || !out || !count || count>64u || ((mapped|physical)&3u))return FX_ARGUMENT;
    int32_t mutex=*guard->mutex;
    if(mutex<=0)return FX_STATE;
    int32_t acquired=guard->try_lock(mutex);
    /* Original RTOS poll: -50 other owner; -41 self-owned (nonrecursive),
     * -25 IRQ/CPU-locked context. Only contention permits a later retry. */
    if(acquired)return acquired==-50?FX_BUSY:FX_STATE;
    FxResult result=guard->access.words(guard->access.context,mapped,physical,out,count);
    return guard->unlock(mutex)?FX_CLOSE:result;
}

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
    while(*actual<bytes) {
        uint64_t at=(offset-g->offset)+*actual;
        uint32_t skip=(uint32_t)(at&3u),take=bytes-*actual;
        if(take>sizeof(words)-skip)take=(uint32_t)sizeof(words)-skip;
        uint32_t count=(skip+take+3u)/4u;
        FxResult result=window->access.words(window->access.context,g->mapped+(at&~UINT64_C(3)),
            g->physical+(at&~UINT64_C(3)),words,count);
        if(result!=FX_OK) {
            /* Never swallow FX_CLOSE (uncertain NOR unlock) into partial FX_OK (R21-02). */
            if(result==FX_CLOSE) { *actual=0u; return FX_CLOSE; }
            /* Preserve exact single-chunk partial contract: report error with actual=0 if first chunk failed. */
            if(*actual) return FX_OK;
            return result;
        }
        for(uint32_t i=0u;i<take;++i) {
            uint32_t lane=skip+i;
            ((uint8_t *)destination)[*actual+i]=(uint8_t)(words[lane/4u]>>(8u*(lane&3u)));
        }
        *actual+=take;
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
    for(uint32_t i=0u;i<view->count;++i) {
        if(i && view->fragments[i].recipe==view->fragments[i-1u].recipe)continue;
        if(overlap(destination,bytes,view->fragments[i].recipe,view->fragments[i].recipe_bytes))return FX_ARGUMENT;
    }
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

static int enter(FxNorStore *store) {
    uint32_t expected=0u;
    return atomic_compare_exchange_strong_explicit(&store->gate,&expected,1u,
        memory_order_acquire,memory_order_relaxed);
}
static void leave(FxNorStore *store) {
    atomic_store_explicit(&store->gate,0u,memory_order_release);
}
FxResult fx_nor_store_init(FxNorStore *store,FxOverlayRangeIO original,uint64_t offset,uint64_t bytes) {
    if(!store || !original.read || !bytes || offset>UINT64_MAX-bytes)return FX_ARGUMENT;
    *store=(FxNorStore){.original=original,.offset=offset,.bytes=bytes,.revision=1u};
    atomic_init(&store->gate,0u);return FX_OK;
}
FxResult fx_nor_store_publish(FxNorStore *store,uint64_t expected,FxNorSnapshot *snapshot,uint64_t *revision) {
    if(!store || !revision || !store->original.read)return FX_ARGUMENT;
    if(!enter(store))return FX_BUSY;
    FxResult result=FX_OK;
    *revision=store->revision;
    if(expected!=store->revision){result=FX_STALE;goto done;}
    if(snapshot==store->current)goto done;
    if(store->revision==UINT64_MAX){result=FX_BUDGET;goto done;}
    if(snapshot) {
        const FxNorView *view=snapshot->view;
        if(!view) {
            result=FX_STATE;goto done;
        }
        if(view->original.read!=store->original.read || view->original.context!=store->original.context ||
           view->offset!=store->offset || view->bytes!=store->bytes) {result=FX_INTEGRITY;goto done;}
        FxNorStore *unowned=NULL;
        if(!atomic_compare_exchange_strong_explicit(&snapshot->store,&unowned,store,
            memory_order_acq_rel,memory_order_acquire)){result=FX_STATE;goto done;}
        if(snapshot->readers || snapshot->previous || snapshot->next) {
            atomic_store_explicit(&snapshot->store,NULL,memory_order_release);result=FX_STATE;goto done;
        }
        snapshot->next=store->snapshots;
        if(snapshot->next)snapshot->next->previous=snapshot;
        store->snapshots=snapshot;
    }
    store->current=snapshot;*revision=++store->revision;
done:
    leave(store);return result;
}
FxResult fx_nor_store_open(FxNorStore *store,FxNorReadLease *lease) {
    if(!store || !lease || !store->original.read)return FX_ARGUMENT;
    if(lease->self || lease->store || lease->snapshot)return FX_STATE;
    if(!enter(store))return FX_BUSY;
    FxResult result=FX_EMPTY;
    FxNorSnapshot *snapshot=store->current;
    if(snapshot) {
        if(snapshot->readers==UINT32_MAX)result=FX_BUDGET;
        else {
            ++snapshot->readers;*lease=(FxNorReadLease){lease,store,snapshot};result=FX_OK;
        }
    }
    leave(store);return result;
}
static FxResult lease_output(const FxNorReadLease *lease,void *destination,uint32_t bytes) {
    if(!lease || lease->self!=lease || !lease->store || !lease->snapshot)return FX_STALE;
    if(overlap(destination,bytes,lease,sizeof(*lease)) ||
       overlap(destination,bytes,lease->store,sizeof(*lease->store)) ||
       overlap(destination,bytes,lease->snapshot,sizeof(*lease->snapshot)))return FX_ARGUMENT;
    return FX_OK;
}
FxResult fx_nor_lease_read(const FxNorReadLease *lease,uint64_t offset,void *destination,
                         uint32_t bytes,uint32_t *actual) {
    if(!actual)return FX_ARGUMENT;
    *actual=0u;
    FxResult result=lease_output(lease,destination,bytes);
    return result==FX_OK?fx_nor_view_read(lease->snapshot->view,offset,destination,bytes,actual):result;
}
FxResult fx_nor_lease_apply(const FxNorReadLease *lease,uint64_t offset,void *destination,uint32_t bytes) {
    FxResult result=lease_output(lease,destination,bytes);
    return result==FX_OK?fx_nor_view_apply(lease->snapshot->view,offset,destination,bytes):result;
}
FxResult fx_nor_store_close(FxNorReadLease *lease) {
    if(!lease || lease->self!=lease || !lease->store || !lease->snapshot)return FX_STALE;
    FxNorStore *store=lease->store;
    if(!enter(store))return FX_BUSY;
    FxResult result=FX_STATE;
    if(lease->snapshot->store==store && lease->snapshot->readers) {
        --lease->snapshot->readers;*lease=(FxNorReadLease){0};result=FX_OK;
    }
    leave(store);return result;
}
FxResult fx_nor_store_collect(FxNorStore *store,FxNorSnapshot *snapshot) {
    if(!store || !snapshot || !store->original.read)return FX_ARGUMENT;
    if(!enter(store))return FX_BUSY;
    FxResult result=FX_OK;
    if(snapshot->store!=store)result=FX_STALE;
    else if(snapshot==store->current || snapshot->readers)result=FX_BUSY;
    else {
        if(snapshot->previous)snapshot->previous->next=snapshot->next;
        else store->snapshots=snapshot->next;
        if(snapshot->next)snapshot->next->previous=snapshot->previous;
        snapshot->previous=NULL;snapshot->next=NULL;
        atomic_store_explicit(&snapshot->store,NULL,memory_order_release);
    }
    leave(store);return result;
}

static FxResult image_close(FxNorImage *image) {
    if(image->phase==FX_NOR_IMAGE_UNCERTAIN)return FX_CLOSE;
    image->phase=FX_NOR_IMAGE_CLOSING;
    if(image->allocation.token) {
        FxResult result=image->memory.release(image->memory.context,image->allocation.token);
        if(result!=FX_OK) {image->phase=FX_NOR_IMAGE_UNCERTAIN;image->failure=result;return FX_CLOSE;}
        image->allocation=(FxOverlayAllocation){0};
    }
    FxResult result=fx_nor_store_close(&image->lease);
    if(result==FX_OK)*image=(FxNorImage){0};
    return result;
}
FxResult fx_nor_image_begin(FxNorImage *image,FxNorStore *store,uint64_t offset,uint32_t bytes,FxOverlayMemory memory) {
    if(!image || !store || !bytes || !memory.reserve || !memory.release)return FX_ARGUMENT;
    if(image->phase || image->lease.self || image->allocation.token)return FX_STATE;
    if(offset<store->offset || offset-store->offset>store->bytes ||
       bytes>store->bytes-(offset-store->offset))return FX_BOUNDS;
    FxResult result=fx_nor_store_open(store,&image->lease);
    if(result!=FX_OK)return result;
    image->offset=offset;image->bytes=bytes;image->memory=memory;image->phase=FX_NOR_IMAGE_COPYING;
    FxOverlayAllocation allocation={0};
    result=memory.reserve(memory.context,bytes,&allocation);
    if(result!=FX_OK) {
        /* Failed reserve owns nothing by the allocator contract. A contended
         * close is retained in the job, which the caller must cancel later. */
        image->failure=result;
        FxResult closed=image_close(image);
        return closed==FX_OK?result:closed;
    }
    image->allocation=allocation;
    if(!allocation.token || !allocation.data || allocation.capacity<bytes ||
       (uintptr_t)allocation.data>UINTPTR_MAX-allocation.capacity ||
       overlap(allocation.data,allocation.capacity,image,sizeof(*image)) ||
       lease_output(&image->lease,allocation.data,allocation.capacity)!=FX_OK ||
       check_read(image->lease.snapshot->view,offset,allocation.data,bytes)!=FX_OK) {
        /* An invalid allocator output has uncertain ownership. In particular
         * do not call release on a purported allocation aliasing the source. */
        image->phase=FX_NOR_IMAGE_UNCERTAIN;image->failure=FX_INTEGRITY;return FX_INTEGRITY;
    }
    return FX_OK;
}
FxResult fx_nor_image_step(FxNorImage *image,uint32_t budget) {
    if(!image || !budget)return FX_ARGUMENT;
    if(image->phase!=FX_NOR_IMAGE_COPYING)return FX_STATE;
    uint32_t take=image->bytes-image->copied;
    if(take>budget)take=budget;
    if(take>FX_RANGE_VERIFY_STEP)take=FX_RANGE_VERIFY_STEP;
    uint32_t actual=0u;
    FxResult result=fx_nor_lease_read(&image->lease,image->offset+image->copied,
        image->allocation.data+image->copied,take,&actual);
    image->copied+=actual;
    if(result!=FX_OK && result!=FX_BUSY) {
        image->failure=result;image->phase=FX_NOR_IMAGE_FAILED;return result;
    }
    if(image->copied!=image->bytes)return FX_BUSY;
    image->phase=FX_NOR_IMAGE_READY;return FX_OK;
}
FxResult fx_nor_image_borrow(FxNorImage *image,const uint8_t **data,uint32_t *bytes) {
    if(data)*data=NULL;
    if(bytes)*bytes=0u;
    if(!image || !data || !bytes)return FX_ARGUMENT;
    if(image->phase!=FX_NOR_IMAGE_READY)return FX_STATE;
    /* CPU publication only. A noncoherent accelerator still needs the native
     * cache-clean/map/submit sequence before its pointer escapes. */
    atomic_thread_fence(memory_order_release);
    image->phase=FX_NOR_IMAGE_BORROWED;*data=image->allocation.data;*bytes=image->bytes;return FX_OK;
}
FxResult fx_nor_image_cancel(FxNorImage *image) {
    if(!image)return FX_ARGUMENT;
    if(image->phase==FX_NOR_IMAGE_EMPTY)return FX_OK;
    if(image->phase==FX_NOR_IMAGE_BORROWED)return FX_BUSY;
    return image_close(image);
}
FxResult fx_nor_image_finish(FxNorImage *image) {
    if(!image)return FX_ARGUMENT;
    if(image->phase!=FX_NOR_IMAGE_BORROWED && image->phase!=FX_NOR_IMAGE_CLOSING &&
       image->phase!=FX_NOR_IMAGE_UNCERTAIN)return FX_STATE;
    return image_close(image);
}
