#include "fenestra_nor_redirect.h"
#include "fenestra_memory.h"
#include "fenestra_machine.h"

struct FxNorRedirectNode {
    FxNorRedirectNode *next;
    FxPlatformOwner *owner;
    FxNorRedirectSpec spec;
    _Atomic uint32_t enabled;
    _Atomic uint64_t hits;
    uint8_t data[];
};
typedef struct {
    FxNorRedirectRegistry *registry;
    const FxNorRedirectPort *port;
    FxPlatformOwner *owner;
    uint64_t token;
    void *(*allocate)(uint32_t,uint32_t);
    void (*release)(void *);
    FxNorRedirectNode *node;
    FxSha256 upload_hash,original_hash;
    uint32_t phase,uploaded,verified,cleaned;
    FxResult error;
} Session;

static int same_key(const FxNorRedirectSpec *a,const FxNorRedirectSpec *b) {
    return a->caller==b->caller && a->resource==b->resource;
}
static uint32_t bucket(uint32_t resource,uint64_t caller) {
    uint64_t key=(caller>>2)^((uint64_t)resource*UINT64_C(0x9e3779b97f4a7c15));
    key^=key>>32;key^=key>>16;
    return (uint32_t)key&(FX_NOR_REDIRECT_BUCKETS-1u);
}
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *r,uint32_t resource,
                                 uint64_t caller,uintptr_t original) {
    if(!r || !original)return original;
    for(FxNorRedirectNode *n=atomic_load_explicit(&r->head[bucket(resource,caller)],memory_order_acquire);n;n=n->next) {
        if(n->spec.resource!=resource || n->spec.caller!=caller)continue;
        /* The newest entry also acts as a tombstone. Never resurrect an older
         * publication after restore, owner stop, or source pointer change. */
        if(n->spec.original_pointer==original &&
           atomic_load_explicit(&n->enabled,memory_order_acquire) &&
           atomic_load_explicit(&n->owner->phase,memory_order_acquire)==FX_OWNER_RUNNING) {
            atomic_fetch_add_explicit(&n->hits,1u,memory_order_relaxed);
            return (uintptr_t)n->data;
        }
        return original;
    }
    return original;
}
static int enter(FxNorRedirectRegistry *r) {
    uint32_t zero=0u;
    return atomic_compare_exchange_strong_explicit(&r->writer,&zero,1u,memory_order_acquire,memory_order_relaxed);
}
static void leave(FxNorRedirectRegistry *r){atomic_store_explicit(&r->writer,0u,memory_order_release);}
static int reserve(FxNorRedirectRegistry *r,uint32_t bytes) {
    uint64_t used=atomic_load_explicit(&r->used,memory_order_relaxed);
    do {if(used>FX_NOR_REDIRECT_BUDGET || bytes>FX_NOR_REDIRECT_BUDGET-used)return 0;}
    while(!atomic_compare_exchange_weak_explicit(&r->used,&used,used+bytes,memory_order_acq_rel,memory_order_relaxed));
    return 1;
}
static void *allocate(Session *s,uint32_t bytes) {
    if(!reserve(s->registry,bytes))return NULL;
    void *p=s->allocate(bytes,0u);
    if(!p)atomic_fetch_sub_explicit(&s->registry->used,bytes,memory_order_relaxed);
    return p;
}
static void discard(Session *s) {
    if(s->node && s->phase!=FX_NOR_REDIRECT_PUBLISHED && s->phase!=FX_NOR_REDIRECT_RESTORED) {
        uint32_t bytes=(uint32_t)sizeof(*s->node)+s->node->spec.bytes;
        s->release(s->node);atomic_fetch_sub_explicit(&s->registry->used,bytes,memory_order_relaxed);
    }
    s->node=NULL;s->phase=FX_NOR_REDIRECT_IDLE;s->uploaded=s->verified=s->cleaned=0u;s->error=FX_OK;
}
static int caller_known(const FxNorRedirectPort *p,uint64_t caller) {
    uint32_t lo=0u,hi=p->caller_count;
    while(lo<hi){uint32_t mid=lo+(hi-lo)/2u;if(p->callers[mid]<caller)lo=mid+1u;else hi=mid;}
    return lo<p->caller_count && p->callers[lo]==caller;
}
static FxResult describe(const Session *s,uint32_t resource,FxNorRedirectDescription *out) {
    FxNorResourceInfo info={0};
    if(resource>s->port->max_resource)return FX_ARGUMENT;
    if(!s->port->describe(resource,&info) || !info.cache || !info.rom || !info.bytes ||
       info.offset>info.group_bytes || info.bytes>info.group_bytes-info.offset)return FX_STALE;
    const FxNorGeometry *g=&s->port->window->geometry;
    if(!g->bytes || g->mapped>UINT64_MAX-g->bytes || g->offset>UINT64_MAX-g->bytes)return FX_BOUNDS;
    if(info.rom<g->mapped || info.rom-g->mapped>g->bytes ||
       info.offset>g->bytes-(info.rom-g->mapped) ||
       info.bytes>g->bytes-(info.rom-g->mapped)-info.offset)return FX_BOUNDS;
    *out=(FxNorRedirectDescription){info.cache,g->offset+(info.rom-g->mapped)+info.offset,resource,info.bytes};
    return FX_OK;
}
static FxResult original_matches(const Session *s,const FxNorRedirectSpec *spec) {
    if(!spec->bytes || !caller_known(s->port,spec->caller))return FX_ARGUMENT;
    FxNorRedirectDescription info;
    FxResult result=describe(s,spec->resource,&info);if(result!=FX_OK)return result;
    if(spec->original_pointer!=info.original_pointer || spec->bytes!=info.bytes)return FX_STALE;
    if(spec->source_offset!=info.source_offset)return FX_BOUNDS;
    return FX_OK;
}
static FxResult begin(Session *s,const FxServiceRequest *q) {
    if(q->bytes!=sizeof(FxNorRedirectSpec))return FX_ARGUMENT;
    if(s->node)return FX_STATE;
    FxNorRedirectSpec spec;memcpy(&spec,q->data,sizeof(spec));
    if(spec.bytes>UINT32_MAX-(uint32_t)sizeof(FxNorRedirectNode))return FX_BOUNDS;
    FxResult result=original_matches(s,&spec);if(result!=FX_OK)return result;
    FxNorRedirectNode *n=allocate(s,(uint32_t)sizeof(*n)+spec.bytes);
    if(!n)return FX_BUDGET;
    memset(n,0,sizeof(*n));n->spec=spec;n->owner=s->owner;s->node=n;
    s->phase=FX_NOR_REDIRECT_UPLOADING;fx_sha256_init(&s->upload_hash);fx_sha256_init(&s->original_hash);
    return FX_OK;
}
static FxResult feed(Session *s,const FxServiceRequest *q) {
    if(s->phase!=FX_NOR_REDIRECT_UPLOADING || q->bytes<sizeof(FxNorRedirectFeed))return FX_STATE;
    FxNorRedirectFeed f;memcpy(&f,q->data,sizeof(f));
    if(!f.bytes || f.bytes!=q->bytes-sizeof(f) || f.offset!=s->uploaded ||
       f.bytes>s->node->spec.bytes-s->uploaded)return FX_BOUNDS;
    memcpy(s->node->data+s->uploaded,q->data+sizeof(f),f.bytes);
    fx_sha256_update(&s->upload_hash,q->data+sizeof(f),f.bytes);s->uploaded+=f.bytes;
    if(s->uploaded==s->node->spec.bytes) {
        uint8_t digest[32];fx_sha256_final(&s->upload_hash,digest);
        if(memcmp(digest,s->node->spec.replacement_sha256,32u))return FX_INTEGRITY;
        s->phase=FX_NOR_REDIRECT_VERIFYING;
    }
    return FX_OK;
}
static FxResult clean(Session *s) {
    if(s->cleaned==s->verified)return FX_OK;
    const FxPlatformIO *io=&s->owner->platform->io;
    FxResult result=io->cache(io->context,(uintptr_t)(s->node->data+s->cleaned),
                              s->verified-s->cleaned,FX_MACHINE_CLEAN);
    if(result==FX_OK)s->cleaned=s->verified;
    return result;
}
static FxResult verify(Session *s) {
    if(s->phase!=FX_NOR_REDIRECT_VERIFYING)return FX_STATE;
    /* Cache BUSY must retry the same pending prefix before reading more.
     * Accepted source hash progress is never replayed or published unclean. */
    uint32_t pending=s->verified-s->cleaned;
    FxResult cleaned=clean(s);if(cleaned!=FX_OK)return cleaned;
    uint8_t scratch[256];uint32_t budget=FX_RANGE_VERIFY_STEP-pending;
    FxResult result=FX_OK;
    while(s->verified<s->node->spec.bytes && budget) {
        uint32_t take=s->node->spec.bytes-s->verified,actual=0u;
        if(take>sizeof(scratch))take=sizeof(scratch);
        if(take>budget)take=budget;
        result=fx_nor_window_read((void *)s->port->window,s->node->spec.source_offset+s->verified,scratch,take,&actual);
        fx_sha256_update(&s->original_hash,scratch,actual);s->verified+=actual;budget-=actual;
        if(result!=FX_OK)break;
        if(!actual){result=FX_IO;break;}
    }
    if(result!=FX_OK && result!=FX_BUSY)return result;
    cleaned=clean(s);if(cleaned!=FX_OK)return cleaned;
    if(result!=FX_OK)return result;
    if(s->verified!=s->node->spec.bytes)return FX_BUSY;
    uint8_t digest[32];fx_sha256_final(&s->original_hash,digest);
    if(memcmp(digest,s->node->spec.original_sha256,32u))return FX_INTEGRITY;
    s->phase=FX_NOR_REDIRECT_READY;return FX_OK;
}
static FxResult commit(Session *s) {
    if(s->phase!=FX_NOR_REDIRECT_READY)return FX_STATE;
    FxResult result=original_matches(s,&s->node->spec);if(result!=FX_OK)return result;
    FxNorRedirectRegistry *r=s->registry;
    if(!enter(r))return FX_BUSY;
    uint32_t slot=bucket(s->node->spec.resource,s->node->spec.caller);
    FxNorRedirectNode *head=atomic_load_explicit(&r->head[slot],memory_order_acquire);
    /* One publication per caller/resource. Updates require restoring the old
     * handle first. A stale handle cannot withdraw another owner's entry. */
    for(FxNorRedirectNode *n=head;n;n=n->next)if(same_key(&n->spec,&s->node->spec)) {
        if(atomic_load_explicit(&n->enabled,memory_order_acquire) &&
           atomic_load_explicit(&n->owner->phase,memory_order_acquire)==FX_OWNER_RUNNING)result=FX_BUSY;
        break;
    }
    if(result==FX_OK) {
        s->node->next=head;atomic_store_explicit(&s->node->enabled,1u,memory_order_relaxed);
        atomic_store_explicit(&r->head[slot],s->node,memory_order_release);s->phase=FX_NOR_REDIRECT_PUBLISHED;
    }
    leave(r);return result;
}
static void restore(Session *s) {
    if(s->phase==FX_NOR_REDIRECT_PUBLISHED) {
        atomic_store_explicit(&s->node->enabled,0u,memory_order_release);s->phase=FX_NOR_REDIRECT_RESTORED;
    }
}
static uintptr_t function(FxPlatformOwner *o,const char *name) {
    const FxNamedBinding *b=fx_platform_find(o,name);
    return b && b->kind==FX_BIND_FUNCTION && b->abi==FX_CALL_U64_8?(uintptr_t)b->address:0u;
}
FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *registry,const FxNorRedirectPort *port,
    uint32_t op,FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,
    const FxServiceRequest *q,FxServiceReply *a) {
    if(!registry || !port || !port->window || !port->describe ||
       (port->caller_count && !port->callers) || !owner || !cookie)return FX_ARGUMENT;
    if(op==FX_RESOURCE_ATTACH) {
        uintptr_t alloc=function(owner,"rtos.memory.allocate"),free_fn=function(owner,"rtos.memory.release");
        if(!alloc || !free_fn || !owner->platform || !owner->platform->io.cache)return FX_CAPABILITY;
        Session setup={.registry=registry,.allocate=(void *(*)(uint32_t,uint32_t))alloc};
        Session *s=allocate(&setup,sizeof(*s));if(!s)return FX_BUDGET;
        memset(s,0,sizeof(*s));s->registry=registry;s->port=port;s->owner=owner;s->token=token;
        s->allocate=setup.allocate;s->release=(void (*)(void *))free_fn;*cookie=(uintptr_t)s;return FX_OK;
    }
    Session *s=(void *)(uintptr_t)*cookie;
    if(!s || s->registry!=registry || s->port!=port || s->owner!=owner || s->token!=token)return FX_STALE;
    if(op==FX_RESOURCE_DETACH || op==FX_RESOURCE_PANIC) {
        restore(s);
        if(op==FX_RESOURCE_DETACH) {
            discard(s);s->release(s);atomic_fetch_sub_explicit(&registry->used,sizeof(*s),memory_order_relaxed);*cookie=0u;
        }
        return FX_OK;
    }
    if(op!=FX_RESOURCE_CALL || !q || !a || q->arg[3] || q->bytes>FX_SERVICE_BYTES)return FX_ARGUMENT;
    a->bytes=0u;uint64_t command=q->arg[2];FxResult result;
    if(command!=FX_NOR_REDIRECT_BEGIN && command!=FX_NOR_REDIRECT_FEED &&
       command!=FX_NOR_REDIRECT_DESCRIBE && command!=FX_NOR_REDIRECT_CALLERS && q->bytes)return FX_ARGUMENT;
    if(command==FX_NOR_REDIRECT_QUERY) {
        FxNorRedirectInfo info={1u,sizeof(info),0x3ffu,FX_SERVICE_BYTES-sizeof(FxNorRedirectFeed),
            FX_NOR_REDIRECT_BUDGET,atomic_load_explicit(&registry->used,memory_order_relaxed)};
        memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);return FX_OK;
    }
    if(command==FX_NOR_REDIRECT_DESCRIBE || command==FX_NOR_REDIRECT_CALLERS) {
        if(q->bytes!=sizeof(FxNorRedirectIndex))return FX_ARGUMENT;
        FxNorRedirectIndex index;memcpy(&index,q->data,sizeof(index));if(index.reserved)return FX_ARGUMENT;
        if(command==FX_NOR_REDIRECT_DESCRIBE) {
            FxNorRedirectDescription description;
            result=describe(s,index.value,&description);if(result!=FX_OK)return result;
            memcpy(a->data,&description,sizeof(description));a->bytes=sizeof(description);return FX_OK;
        }
        if(index.value>port->caller_count)return FX_BOUNDS;
        uint32_t count=port->caller_count-index.value;
        if(count>FX_SERVICE_BYTES/sizeof(uint64_t))count=FX_SERVICE_BYTES/sizeof(uint64_t);
        if(count)memcpy(a->data,port->callers+index.value,count*sizeof(uint64_t));
        a->bytes=count*(uint32_t)sizeof(uint64_t);a->value[0]=port->caller_count;return FX_OK;
    }
    if(command==FX_NOR_REDIRECT_STATUS) {
        FxNorRedirectStatus status={1u,sizeof(status),s->phase,s->uploaded,s->verified,(uint32_t)s->error,
            s->node?atomic_load_explicit(&s->node->hits,memory_order_relaxed):0u};
        memcpy(a->data,&status,sizeof(status));a->bytes=sizeof(status);return FX_OK;
    }
    if(command==FX_NOR_REDIRECT_RESTORE){restore(s);return FX_OK;}
    if(command==FX_NOR_REDIRECT_CANCEL) {
        if(s->phase==FX_NOR_REDIRECT_PUBLISHED)return FX_BUSY;
        discard(s);return FX_OK;
    }
    if(atomic_load_explicit(&owner->phase,memory_order_acquire)!=FX_OWNER_RUNNING)return FX_STATE;
    if(command==FX_NOR_REDIRECT_BEGIN)result=begin(s,q);
    else if(command==FX_NOR_REDIRECT_FEED)result=feed(s,q);
    else if(command==FX_NOR_REDIRECT_VERIFY)result=verify(s);
    else if(command==FX_NOR_REDIRECT_COMMIT)result=commit(s);
    else return FX_CAPABILITY;
    if(result==FX_INTEGRITY || result==FX_IO || result==FX_CLOSE ||
       (command==FX_NOR_REDIRECT_VERIFY && result!=FX_OK && result!=FX_BUSY)) {
        s->error=result;s->phase=FX_NOR_REDIRECT_FAILED;
    }
    return result;
}
