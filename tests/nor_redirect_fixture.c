#include "fenestra_nor_redirect.h"
#include "fenestra_machine.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static unsigned allocations,frees,source_reads,describes;
static uint8_t original[80000],cache[80000],replacement[80000];
static uint64_t source_pointer=0x80000000u;
static uint32_t read_busy;
static FxResult read_error=FX_OK;
static unsigned cleaned_bytes;
static uint32_t clean_busy;
static uintptr_t pending_address;
static uint32_t pending_bytes;
static void *alloc(uint32_t n,uint32_t flags){assert(!flags);++allocations;return malloc(n);}
static void release(void *p){++frees;free(p);}
static const FxNamedBinding bindings[]={
    {"rtos.memory.allocate",FX_BIND_FUNCTION,FX_CALL_U64_8,1,0,0,0,(uintptr_t)alloc,{0}},
    {"rtos.memory.release",FX_BIND_FUNCTION,FX_CALL_U64_8,1,0,0,0,(uintptr_t)release,{0}}
};
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o,const char *name) {
    (void)o;for(unsigned i=0;i<2;++i)if(!strcmp(bindings[i].name,name))return &bindings[i];return NULL;
}
static FxResult words(void *context,uint64_t mapped,uint64_t physical,uint32_t *out,uint32_t count) {
    (void)context;assert(mapped==physical && mapped>=0x40000000u && count<=64);
    ++source_reads;if(read_busy){--read_busy;return FX_BUSY;}
    if(read_error!=FX_OK)return read_error;
    assert(mapped-0x40000000u+count*4<=sizeof(original)+32u);
    for(uint32_t i=0;i<count*4u;++i) {
        uint64_t at=mapped-0x40000000u+i;
        ((uint8_t *)out)[i]=at>=13u && at-13u<sizeof(original)?original[at-13u]:0x5au;
    }
    return FX_OK;
}
static uint32_t describe(uint32_t id,FxNorResourceInfo *info) {
    ++describes;if(id!=7)return 0;
    *info=(FxNorResourceInfo){source_pointer,0x40000000u,13,sizeof(original),sizeof(original)+32u,0};return 1;
}
static void digest(const void *p,size_t n,uint8_t out[32]) {
    FxSha256 h;fx_sha256_init(&h);assert(fx_sha256_update(&h,p,n)==FX_OK);fx_sha256_final(&h,out);
}
static FxNorRedirectRegistry registry;
static const uint64_t callers[]={0x40200004,0x40201004};
static const FxNorWindow window={{0x40000000u,0x40000000u,0,sizeof(original)+32u},{NULL,words}};
static const FxNorRedirectPort port={&window,describe,callers,2,100};
static FxResult clean(void *context,uint64_t address,uint32_t bytes,uint32_t op) {
    (void)context;assert(address && bytes && bytes<=FX_RANGE_VERIFY_STEP && op==FX_MACHINE_CLEAN);
    if(pending_address){assert(address==pending_address && bytes==pending_bytes);pending_address=0;}
    if(clean_busy){--clean_busy;pending_address=(uintptr_t)address;pending_bytes=bytes;return FX_BUSY;}
    cleaned_bytes+=bytes;return FX_OK;
}
static const FxPlatform platform={.io={.cache=clean}};
static FxPlatformOwner owner={.platform=&platform,.owner=1,.generation=1,.phase=FX_OWNER_RUNNING};
static FxPlatformOwner other={.platform=&platform,.owner=2,.generation=1,.phase=FX_OWNER_RUNNING};
static FxServiceReply reply;
static FxResult invoke(FxPlatformOwner *o,uint64_t *cookie,uint32_t command,const void *data,uint32_t bytes) {
    FxServiceRequest q={.bytes=bytes};q.arg[2]=command;if(bytes)memcpy(q.data,data,bytes);
    return fx_nor_redirect_resource(&registry,&port,FX_RESOURCE_CALL,o,17,cookie,&q,&reply);
}
static void attach(FxPlatformOwner *o,uint64_t *cookie) {
    assert(fx_nor_redirect_resource(&registry,&port,FX_RESOURCE_ATTACH,o,17,cookie,NULL,NULL)==FX_OK);
}
static void detach(FxPlatformOwner *o,uint64_t *cookie) {
    assert(fx_nor_redirect_resource(&registry,&port,FX_RESOURCE_DETACH,o,17,cookie,NULL,NULL)==FX_OK);
    assert(!*cookie);
}
static FxNorRedirectSpec spec;
static void upload(FxPlatformOwner *o,uint64_t *cookie) {
    assert(invoke(o,cookie,FX_NOR_REDIRECT_BEGIN,&spec,sizeof(spec))==FX_OK);
    for(uint32_t offset=0;offset<sizeof(replacement);) {
        uint8_t block[FX_SERVICE_BYTES];uint32_t n=(uint32_t)sizeof(replacement)-offset;
        if(n>sizeof(block)-sizeof(FxNorRedirectFeed))n=sizeof(block)-sizeof(FxNorRedirectFeed);
        FxNorRedirectFeed f={offset,n};memcpy(block,&f,sizeof(f));memcpy(block+sizeof(f),replacement+offset,n);
        assert(invoke(o,cookie,FX_NOR_REDIRECT_FEED,block,n+sizeof(f))==FX_OK);offset+=n;
    }
}
static void verified(FxPlatformOwner *o,uint64_t *cookie) {
    FxResult r;do{r=invoke(o,cookie,FX_NOR_REDIRECT_VERIFY,NULL,0);}while(r==FX_BUSY);assert(r==FX_OK);
}
int main(void) {
    for(unsigned i=0;i<sizeof(original);++i)original[i]=(uint8_t)(i*31);
    memcpy(cache,original,sizeof(cache));memcpy(replacement,original,sizeof(replacement));
    memcpy(replacement+3,"changed",7);memcpy(replacement+65534,"boundary",8);
    spec=(FxNorRedirectSpec){.caller=callers[0],.resource=7,.bytes=sizeof(original),.original_pointer=source_pointer,.source_offset=13};
    digest(original,sizeof(original),spec.original_sha256);digest(replacement,sizeof(replacement),spec.replacement_sha256);
    uint64_t a=0,b=0;attach(&owner,&a);attach(&other,&b);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_QUERY,NULL,0)==FX_OK);
    FxNorRedirectInfo capabilities;memcpy(&capabilities,reply.data,sizeof(capabilities));assert(capabilities.operations==0x3ff);
    FxNorRedirectIndex index={7,0};
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_DESCRIBE,&index,sizeof(index))==FX_OK);
    FxNorRedirectDescription description;memcpy(&description,reply.data,sizeof(description));
    assert(description.original_pointer==source_pointer && description.source_offset==13 && description.bytes==sizeof(original));
    index.value=0;assert(invoke(&owner,&a,FX_NOR_REDIRECT_CALLERS,&index,sizeof(index))==FX_OK);
    assert(reply.bytes==sizeof(callers) && reply.value[0]==2 && !memcmp(reply.data,callers,sizeof(callers)));
    index.value=2;assert(invoke(&owner,&a,FX_NOR_REDIRECT_CALLERS,&index,sizeof(index))==FX_OK && !reply.bytes);
    index.value=3;assert(invoke(&owner,&a,FX_NOR_REDIRECT_CALLERS,&index,sizeof(index))==FX_BOUNDS);
    index.value=0;index.reserved=1;assert(invoke(&owner,&a,FX_NOR_REDIRECT_CALLERS,&index,sizeof(index))==FX_ARGUMENT);
    assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer)==source_pointer);
    spec.caller=0;assert(invoke(&owner,&a,FX_NOR_REDIRECT_BEGIN,&spec,sizeof(spec))==FX_ARGUMENT);spec.caller=callers[0];
    spec.bytes--;assert(invoke(&owner,&a,FX_NOR_REDIRECT_BEGIN,&spec,sizeof(spec))==FX_STALE);spec.bytes++;
    upload(&owner,&a);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_STATE);
    read_busy=1;assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_BUSY);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_BUSY); /* bounded 64 KiB */
    clean_busy=1;
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_BUSY);
    unsigned busy_reads=source_reads;
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_STATE);
    verified(&owner,&a);assert(source_reads==busy_reads && !pending_address);
    assert(cleaned_bytes==sizeof(original));
    source_pointer+=4096;assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_STALE);source_pointer-=4096;
    atomic_store(&registry.writer,1);assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_BUSY);atomic_store(&registry.writer,0);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_OK);
    unsigned before_reads=source_reads,before_alloc=allocations,before_describe=describes;
    uintptr_t first=fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer);
    assert(first!=source_pointer && !memcmp((void *)first,replacement,sizeof(replacement)));
    assert(fx_nor_redirect_resolve(&registry,7,callers[1],source_pointer)==source_pointer);
    assert(fx_nor_redirect_resolve(&registry,8,callers[0],source_pointer)==source_pointer);
    assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer+8)==source_pointer+8);
    assert(!fx_nor_redirect_resolve(&registry,7,callers[0],0));
    assert(before_reads==source_reads && before_alloc==allocations && before_describe==describes);
    upload(&other,&b);clean_busy=1;verified(&other,&b);
    assert(!pending_address && cleaned_bytes==2*sizeof(original));
    assert(invoke(&other,&b,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_BUSY);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_CANCEL,NULL,0)==FX_BUSY);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_RESTORE,NULL,0)==FX_OK);
    assert(invoke(&other,&b,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_OK);
    uintptr_t second=fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer);assert(second!=first && second!=source_pointer);
    /* A stale restored handle cannot remove another owner's current pointer. */
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_RESTORE,NULL,0)==FX_OK);
    detach(&owner,&a);assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer)==second);
    atomic_store(&other.phase,FX_OWNER_STOPPING);
    assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer)==source_pointer);
    assert(!memcmp((void *)first,replacement,sizeof(replacement)) && !memcmp((void *)second,replacement,sizeof(replacement)));
    assert(!memcmp(cache,original,sizeof(cache))); /* no original cache mutation */
    detach(&other,&b);assert(allocations-frees==2); /* only escaped RAM remains */
    assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer)==source_pointer);
    /* Independent consumers (including hash collisions) coexist. Restoring
     * one must not disable another, even when they have the same owner. */
    attach(&owner,&a);attach(&owner,&b);
    upload(&owner,&a);verified(&owner,&a);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_OK);
    spec.caller=callers[1];upload(&owner,&b);verified(&owner,&b);
    assert(invoke(&owner,&b,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_OK);
    uintptr_t separate=fx_nor_redirect_resolve(&registry,7,callers[1],source_pointer);
    assert(separate!=source_pointer && !memcmp((void *)separate,replacement,sizeof(replacement)));
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_RESTORE,NULL,0)==FX_OK);
    assert(fx_nor_redirect_resolve(&registry,7,callers[0],source_pointer)==source_pointer);
    assert(fx_nor_redirect_resolve(&registry,7,callers[1],source_pointer)==separate);
    detach(&owner,&a);detach(&owner,&b);spec.caller=callers[0];
    attach(&owner,&a);upload(&owner,&a);original[32]^=1;
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_BUSY);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_INTEGRITY);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_COMMIT,NULL,0)==FX_STATE);
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_CANCEL,NULL,0)==FX_OK);detach(&owner,&a);
    original[32]^=1;attach(&owner,&a);upload(&owner,&a);read_error=FX_CLOSE;
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_CLOSE);
    read_error=FX_OK;before_reads=source_reads;
    assert(invoke(&owner,&a,FX_NOR_REDIRECT_VERIFY,NULL,0)==FX_STATE);
    assert(before_reads==source_reads);detach(&owner,&a);
    assert(allocations-frees==4);return 0;
}
