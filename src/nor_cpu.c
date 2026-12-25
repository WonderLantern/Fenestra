#include "fenestra_nor_cpu.h"
#include "fenestra_memory.h"

static FxResult page_query(FxNorCpuImage *j,uint32_t root,uint32_t page,uint64_t *pa,uint32_t *attributes) {
    return j->port.query(j->port.context,j->roots[root],j->page_address+(uint64_t)page*FX_NOR_CPU_PAGE,pa,attributes);
}
static FxResult verify_roots(FxNorCpuImage *j) {
    if(!j->root_count || j->root_count>FX_NOR_CPU_MAX_ROOTS)return FX_STALE;
    uint64_t live[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count=0u;
    FxResult result=j->port.roots(j->port.context,live,FX_NOR_CPU_MAX_ROOTS,&count);
    if(result!=FX_OK || count!=j->root_count)return result==FX_BUSY?FX_BUSY:FX_STALE;
    for(uint32_t r=0u;r<j->root_count;++r)if(live[r]!=j->roots[r])return FX_STALE;
    return FX_OK;
}
FxResult fx_nor_cpu_begin(FxNorCpuImage *j,FxNorCpuPort port,FxOverlayMemory memory,
    uint64_t address,const void *replacement,uint32_t bytes,const uint8_t expected[32]) {
    if(!j || !replacement || !bytes || !expected || !memory.reserve || !memory.release ||
       !port.roots || !port.query || !port.read || !port.physical || !port.unmap ||
       !port.map || !port.sync || !port.snapshot || !port.transaction || !port.target)return FX_ARGUMENT;
    if(j->phase || j->allocation.token)return FX_STATE;
    if(address>UINT64_MAX-bytes-(FX_NOR_CPU_PAGE-1u))return FX_BOUNDS;
    uint64_t first=address&~UINT64_C(4095),end=(address+bytes+4095u)&~UINT64_C(4095);
    if(end-first>UINT32_MAX || port.target(port.context,first,(uint32_t)(end-first))!=FX_OK)return FX_CAPABILITY;
    uint32_t roots=0u;FxResult result=port.roots(port.context,NULL,0u,&roots);
    if((result!=FX_OK && result!=FX_BUDGET) || !roots || roots>FX_NOR_CPU_MAX_ROOTS)
        return result==FX_OK?FX_CAPABILITY:result;
    uint32_t pages=(uint32_t)((end-first)/FX_NOR_CPU_PAGE);
    uint64_t required=(uint64_t)roots*sizeof(uint64_t)+(uint64_t)pages*sizeof(FxNorCpuPage)+
        (uint64_t)roots*pages*sizeof(FxNorCpuOld)+(end-first)+4095u;
    if(required>UINT32_MAX)return FX_BUDGET;
    *j=(FxNorCpuImage){.port=port,.memory=memory,.address=address,.page_address=first,
        .bytes=bytes,.pages=pages,.root_count=roots,.replacement=replacement,.phase=FX_NOR_CPU_PREPARING};
    result=memory.reserve(memory.context,(uint32_t)required,&j->allocation);
    if(result!=FX_OK){*j=(FxNorCpuImage){0};return result;}
    if(!j->allocation.data || ((uintptr_t)j->allocation.data&7u) || !j->allocation.token || j->allocation.capacity<required ||
       (uintptr_t)j->allocation.data>UINTPTR_MAX-j->allocation.capacity) {
        j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;return j->error=FX_INTEGRITY;
    }
    j->roots=(void *)j->allocation.data;
    j->page=(void *)(j->roots+roots);j->old=(void *)(j->page+pages);
    j->image=(void *)(((uintptr_t)(j->old+(uint64_t)roots*pages)+4095u)&~(uintptr_t)4095u);
    uint32_t actual=0u;result=port.roots(port.context,j->roots,roots,&actual);
    if(result!=FX_OK || actual!=roots){j->phase=FX_NOR_CPU_FAILED;return j->error=result==FX_OK?FX_STALE:result;}
    memset(j->old,0,(size_t)roots*pages*sizeof(*j->old));
    memcpy(j->expected,expected,32u);fx_sha256_init(&j->hash);return FX_OK;
}
typedef struct {
    FxNorCpuImage *job;
    uint32_t index;
    uint64_t address;
    uint8_t *image;
} PrepareSnapshot;
static FxResult prepare_snapshot(void *context) {
    PrepareSnapshot *ctx=context;FxNorCpuImage *j=ctx->job;uint32_t i=ctx->index;
    FxResult result=verify_roots(j);if(result!=FX_OK)return result;
    for(uint32_t r=0u;r<j->root_count;++r) {
        FxNorCpuOld *old=j->old+(uint64_t)r*j->pages+i;
        result=page_query(j,r,i,&old->physical,&old->attributes);if(result!=FX_OK)return result;
        if(old->physical&4095u)return FX_INTEGRITY;
        old->has_pte=0u;old->pte_attrs=0u;
        if(j->port.query_pte) {
            uint64_t raw_pte=0u;
            if(j->port.query_pte(j->port.context,j->roots[r],ctx->address,&raw_pte)==FX_OK) {
                old->pte_attrs=raw_pte;old->has_pte=1u;
            }
        }
        /* One shared VA must have identical original bytes across all roots.
         * Differing permissions are preserved per root. */
        if(r && old->physical!=j->old[i].physical)return FX_STALE;
    }
    return j->port.read(j->port.context,ctx->address,ctx->image,FX_NOR_CPU_PAGE);
}
static FxResult prepare(FxNorCpuImage *j,uint32_t i) {
    uint64_t address=j->page_address+(uint64_t)i*FX_NOR_CPU_PAGE;
    uint8_t *image=j->image+(uint64_t)i*FX_NOR_CPU_PAGE;
    PrepareSnapshot ctx={j,i,address,image};
    FxResult result=j->port.snapshot(j->port.context,prepare_snapshot,&ctx);
    if(result!=FX_OK)return result;
    result=j->port.physical(j->port.context,(uintptr_t)image,&j->page[i].physical);
    if(result!=FX_OK || (j->page[i].physical&4095u))return result==FX_OK?FX_INTEGRITY:result;
    uint64_t start=address>j->address?address:j->address,end=address+FX_NOR_CPU_PAGE;
    if(end>j->address+j->bytes)end=j->address+j->bytes;
    uint32_t skip=(uint32_t)(start-address),count=(uint32_t)(end-start);
    FxSha256 hash=j->hash;
    result=fx_sha256_update(&hash,image+skip,count);if(result!=FX_OK)return result;
    memcpy(image+skip,j->replacement+(start-j->address),count);
    result=j->port.sync(j->port.context,(uintptr_t)image,FX_NOR_CPU_PAGE,0u);
    if(result==FX_OK)j->hash=hash;
    return result;
}
FxResult fx_nor_cpu_step(FxNorCpuImage *j,uint32_t budget) {
    if(!j || budget<FX_NOR_CPU_PAGE)return FX_ARGUMENT;
    if(j->phase!=FX_NOR_CPU_PREPARING)return FX_STATE;
    uint32_t count=budget/FX_NOR_CPU_PAGE;if(count>16u)count=16u;
    while(count-- && j->prepared<j->pages) {
        FxResult result=prepare(j,j->prepared);
        if(result==FX_BUSY)return result;
        if(result==FX_CLOSE){j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;return j->error=FX_CLOSE;}
        if(result!=FX_OK){j->phase=FX_NOR_CPU_FAILED;return j->error=result;}
        ++j->prepared;
    }
    if(j->prepared!=j->pages)return FX_BUSY;
    uint8_t digest[32];fx_sha256_final(&j->hash,digest);
    if(memcmp(digest,j->expected,32u)){j->phase=FX_NOR_CPU_FAILED;return j->error=FX_INTEGRITY;}
    j->phase=FX_NOR_CPU_READY;return FX_OK;
}
static FxResult map_one(FxNorCpuImage *j,uint32_t root,uint32_t page,uint64_t pa,const FxNorCpuOld *old) {
    uint64_t va=j->page_address+(uint64_t)page*FX_NOR_CPU_PAGE;
    if(j->port.map_pte && old->has_pte)
        return j->port.map_pte(j->port.context,j->roots[root],va,pa,old->pte_attrs);
    return j->port.map(j->port.context,j->roots[root],va,pa,old->attributes);
}
static FxResult exchange(FxNorCpuImage *j,uint32_t root,uint32_t page,uint64_t pa,const FxNorCpuOld *old) {
    uint64_t va=j->page_address+(uint64_t)page*FX_NOR_CPU_PAGE;
    FxResult result=j->port.unmap(j->port.context,j->roots[root],va);
    if(result!=FX_OK)return result;
    result=j->port.sync(j->port.context,0u,0u,0u);if(result!=FX_OK)return result;
    return map_one(j,root,page,pa,old);
}
static FxResult rollback_entry(FxNorCpuImage *j,uint32_t root,uint32_t page,uint64_t wanted,const FxNorCpuOld *old) {
    uint64_t pa=0u;uint32_t cur_attr=0u;
    FxResult query=page_query(j,root,page,&pa,&cur_attr);
    if(query==FX_OK) {
        if(pa==wanted && cur_attr==old->attributes)return FX_OK;
        return exchange(j,root,page,wanted,old);
    }
    if(query==FX_EMPTY) {
        FxResult synced=j->port.sync(j->port.context,0u,0u,0u);
        if(synced!=FX_OK)return synced;
        return map_one(j,root,page,wanted,old);
    }
    return query;
}
static FxResult transaction(void *context) {
    FxNorCpuImage *j=context;uint32_t restoring=j->phase==FX_NOR_CPU_MAPPED;
    j->rollback_error=FX_OK;
    FxResult result=verify_roots(j);if(result!=FX_OK)return result;
    if(!restoring && j->port.free_tables) {
        uint64_t first_block=j->page_address>>21u;
        uint64_t last_block=(j->page_address+(uint64_t)(j->pages-1u)*FX_NOR_CPU_PAGE)>>21u;
        uint64_t needed=(last_block-first_block+1u)*(uint64_t)j->root_count;
        if((uint64_t)j->port.free_tables(j->port.context)<needed)return FX_BUDGET;
    }
    uint32_t need_any=0u;
    for(uint32_t r=0u;r<j->root_count;++r)for(uint32_t i=0u;i<j->pages;++i) {
        uint64_t pa=0u;uint32_t attributes=0u;result=page_query(j,r,i,&pa,&attributes);
        FxNorCpuOld *old=j->old+(uint64_t)r*j->pages+i;
        if(result!=FX_OK || pa!=(restoring?j->page[i].physical:old->physical) ||
           attributes!=old->attributes)return FX_STALE;
        old->touched=0u;
        uint64_t wanted=restoring?old->physical:j->page[i].physical;
        if(pa!=wanted)need_any=1u;
    }
    /* Batched break-before-make with peers parked: unmap all dirty PTEs
     * (skipping roots that share an already-unmapped L3 table), ONE TLBI,
     * then map all unmapped PTEs and ONE final I-cache/TLB sync (P1-15). */
    result=FX_OK;
    if(need_any) {
        for(uint32_t r=0u;r<j->root_count && result==FX_OK;++r)for(uint32_t i=0u;i<j->pages;++i) {
            FxNorCpuOld *old=j->old+(uint64_t)r*j->pages+i;
            uint64_t wanted=restoring?old->physical:j->page[i].physical;
            uint64_t pa=0u;uint32_t attr=0u;
            FxResult q=page_query(j,r,i,&pa,&attr);
            if(q==FX_EMPTY){old->touched=1u;continue;}
            if(q!=FX_OK){result=q;break;}
            if(pa==wanted && attr==old->attributes)continue;
            old->touched=1u;
            result=j->port.unmap(j->port.context,j->roots[r],j->page_address+(uint64_t)i*FX_NOR_CPU_PAGE);
            if(result!=FX_OK)break;
        }
        if(result==FX_OK)result=j->port.sync(j->port.context,0u,0u,0u);
        for(uint32_t r=0u;r<j->root_count && result==FX_OK;++r)for(uint32_t i=0u;i<j->pages;++i) {
            FxNorCpuOld *old=j->old+(uint64_t)r*j->pages+i;
            if(!old->touched)continue;
            uint64_t wanted=restoring?old->physical:j->page[i].physical;
            uint64_t pa=0u;uint32_t attr=0u;
            FxResult q=page_query(j,r,i,&pa,&attr);
            if(q==FX_OK && pa==wanted && attr==old->attributes)continue;
            if(q!=FX_EMPTY){result=q==FX_OK?FX_STALE:q;break;}
            result=map_one(j,r,i,wanted,old);
            if(result!=FX_OK)break;
        }
    }
    if(result==FX_OK)result=j->port.sync(j->port.context,0u,0u,1u);
    if(result!=FX_OK) {
        for(uint32_t r=j->root_count;r>0u;--r)for(uint32_t i=j->pages;i>0u;--i) {
            FxNorCpuOld *old=j->old+(uint64_t)(r-1u)*j->pages+i-1u;if(!old->touched)continue;
            uint64_t wanted=restoring?j->page[i-1u].physical:old->physical;
            FxResult rollback=rollback_entry(j,r-1u,i-1u,wanted,old);
            if(rollback!=FX_OK && j->rollback_error==FX_OK)j->rollback_error=rollback;
        }
        FxResult synced=j->port.sync(j->port.context,0u,0u,1u);
        if(synced!=FX_OK && j->rollback_error==FX_OK)j->rollback_error=synced;
        j->error=result;
        if(j->rollback_error!=FX_OK){j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;return FX_CLOSE;}
    }
    return result;
}
FxResult fx_nor_cpu_publish(FxNorCpuImage *j) {
    if(!j || j->phase!=FX_NOR_CPU_READY)return FX_STATE;
    FxResult result=j->port.transaction(j->port.context,transaction,j);
    if(result==FX_OK){j->phase=FX_NOR_CPU_MAPPED;j->escaped=1u;return FX_OK;}
    if(result==FX_CLOSE){j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;j->error=FX_CLOSE;return FX_CLOSE;}
    if(result!=FX_BUSY){j->phase=FX_NOR_CPU_FAILED;j->error=result;}
    return result;
}
FxResult fx_nor_cpu_restore(FxNorCpuImage *j) {
    if(!j || j->phase!=FX_NOR_CPU_MAPPED)return FX_STATE;
    FxResult result=j->port.transaction(j->port.context,transaction,j);
    if(result==FX_OK){j->phase=FX_NOR_CPU_RESTORED;return FX_OK;}
    if(result==FX_CLOSE){j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;j->error=FX_CLOSE;return FX_CLOSE;}
    /* Clean rollback back to replacement mapping keeps MAPPED and escaped=1. */
    j->error=result;
    return result;
}
FxResult fx_nor_cpu_cancel(FxNorCpuImage *j) {
    if(!j)return FX_ARGUMENT;
    if(j->phase==FX_NOR_CPU_UNCERTAIN)return FX_CLOSE;
    if(j->escaped)return FX_BUSY;
    if(!j->allocation.token){*j=(FxNorCpuImage){0};return FX_OK;}
    FxResult result=j->memory.release(j->memory.context,j->allocation.token);
    if(result!=FX_OK){j->phase=FX_NOR_CPU_UNCERTAIN;j->escaped=1u;return j->error=FX_CLOSE;}
    *j=(FxNorCpuImage){0};return FX_OK;
}
