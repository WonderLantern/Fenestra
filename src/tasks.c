#include "fenestra_tasks.h"
#include "fenestra_memory.h"
/* Stable owner roots retain sessions. Only enqueue/claim/retire hold the
 * domain lock; allocation and native calls never do. Completion does not
 * reacquire the lock from the higher-priority original UI task.
 * Supports named multi-context queues and 8-deep per-session ticket queues (SL-28). */
typedef struct FxTaskOwner FxTaskOwner;
typedef struct FxTaskJob FxTaskJob;
struct FxTaskJob {
    FxTaskSession *session;
    FxTaskJob *previous,*next;
    uint64_t ticket;
    _Atomic uint32_t state;
    uint32_t call_bytes,enqueued,ctx_index;
    FxResult result;uintptr_t task;
    uint64_t values[2];FxNamedBinding binding;FxNativeCallFrame call;
};
struct FxTaskSession {
    FxTaskOwner *group;
    FxTaskSession *all_next,*free_next;
    FxTaskDomain *domain;FxPlatformOwner *owner;
    uint64_t token,next_ticket;
    _Atomic uint32_t closed;
    FxTaskJob jobs[FX_TASK_SESSION_QUEUE];
};
struct FxTaskOwner {
    FxProviderContext retained;FxTaskDomain *domain;
    FxTaskSession *all,*free;
    FxAllocationObserver observer;
};
static int enter(FxTaskDomain *d) {
    uint32_t zero=0u;
    return atomic_compare_exchange_strong_explicit(&d->lock,&zero,1u,memory_order_acquire,memory_order_relaxed);
}
static void leave(FxTaskDomain *d){atomic_store_explicit(&d->lock,0u,memory_order_release);}
static int ctx_name_eq(const char *a,const char *b) {
    for(uint32_t i=0u;i<FX_TASK_CONTEXT_BYTES;++i){if(a[i]!=b[i])return 0;if(!a[i])return 1;}
    return 0;
}
static int ctx_name_valid(const char *name) {
    if(!name || !name[0])return 0;
    for(uint32_t i=0u;i<FX_TASK_CONTEXT_BYTES;++i) {
        char c=name[i];if(!c)return i>0u;
        if(!((c>='a' && c<='z') || (c>='0' && c<='9') || c=='.' || c=='_' || c=='-'))return 0;
    }
    return 0;
}
static void ensure_default_context(FxTaskDomain *d) {
    if(!d->context_count) {
        memset(&d->contexts[0],0,sizeof(d->contexts[0]));
        memcpy(d->contexts[0].name,"original.ui",12u);
        d->contexts[0].registered=1u;
        __atomic_store_n(&d->context_count,1u,__ATOMIC_RELEASE);
    }
    uintptr_t legacy_task=atomic_load_explicit(&d->task,memory_order_acquire);
    if(legacy_task && !atomic_load_explicit(&d->contexts[0].task,memory_order_acquire))
        atomic_store_explicit(&d->contexts[0].task,legacy_task,memory_order_release);
}
static uint32_t find_context_locked(FxTaskDomain *d,const char *name) {
    ensure_default_context(d);
    for(uint32_t i=0u;i<d->context_count;++i)
        if(d->contexts[i].registered && ctx_name_eq(d->contexts[i].name,name))return i;
    return UINT32_MAX;
}
static int reserve(FxTaskDomain *d,uint32_t bytes) {
    uint32_t used=atomic_load_explicit(&d->requested_bytes,memory_order_relaxed);
    const uint32_t limit=FX_TASK_BUDGET-(uint32_t)sizeof(*d);
    while(used<=limit && bytes<=limit-used) {
        if(atomic_compare_exchange_weak_explicit(&d->requested_bytes,&used,used+bytes,memory_order_acq_rel,memory_order_relaxed)) {
            uint32_t peak=atomic_load_explicit(&d->peak_bytes,memory_order_relaxed);
            while(peak<used+bytes && !atomic_compare_exchange_weak_explicit(&d->peak_bytes,&peak,used+bytes,memory_order_relaxed,memory_order_relaxed)){}
            return 1;
        }
    }
    return 0;
}
static FxTaskOwner *group(FxPlatformOwner *owner,FxTaskDomain *domain) {
    for(FxProviderContext *p=atomic_load_explicit(&owner->provider_contexts,memory_order_acquire);p;p=p->next) {
        uint32_t n=0u;while(n<sizeof("core.tasks") && p->name[n]=="core.tasks"[n])++n;
        if(n==sizeof("core.tasks")) {FxTaskOwner *g=p->context;if(g->domain==domain)return g;}
    }
    return 0;
}
static void sync_legacy_head(FxTaskDomain *d) {
    atomic_store_explicit(&d->head,atomic_load_explicit(&d->contexts[0].head,memory_order_relaxed),memory_order_release);
    d->tail=d->contexts[0].tail;
}
static void remove_job(FxTaskJob *j) {
    if(!j->enqueued)return;
    FxTaskDomain *d=j->session->domain;
    FxTaskContextSlot *ctx=&d->contexts[j->ctx_index];
    if(j->previous)j->previous->next=j->next;
    else atomic_store_explicit(&ctx->head,(uintptr_t)j->next,memory_order_release);
    if(j->next)j->next->previous=j->previous;else ctx->tail=(uintptr_t)j->previous;
    j->previous=j->next=0;j->enqueued=0u;--d->queued;
    if(j->ctx_index==0u)sync_legacy_head(d);
}
static void enqueue(FxTaskJob *j,uint32_t ctx_index) {
    FxTaskDomain *d=j->session->domain;
    FxTaskContextSlot *ctx=&d->contexts[ctx_index];
    j->ctx_index=ctx_index;j->next=0;j->previous=(FxTaskJob *)ctx->tail;j->enqueued=1u;
    if(j->previous)j->previous->next=j;else atomic_store_explicit(&ctx->head,(uintptr_t)j,memory_order_release);
    ctx->tail=(uintptr_t)j;++d->queued;if(d->queued>d->queued_peak)d->queued_peak=d->queued;
    if(ctx_index==0u)sync_legacy_head(d);
}
FxResult fx_tasks_capture(FxTaskDomain *d,uintptr_t task) {
    if(!d || !task)return FX_ARGUMENT;
    uintptr_t zero=0u;
    if(atomic_compare_exchange_strong_explicit(&d->task,&zero,task,memory_order_release,memory_order_acquire) || zero==task) {
        if(enter(d)){ensure_default_context(d);atomic_store_explicit(&d->contexts[0].task,task,memory_order_release);leave(d);}
        return FX_OK;
    }
    return FX_STATE;
}
FxResult fx_tasks_register_context(FxTaskDomain *d,const char *name,uintptr_t task) {
    if(!d || !task || !ctx_name_valid(name))return FX_ARGUMENT;
    if(!enter(d))return FX_BUSY;
    ensure_default_context(d);
    for(uint32_t i=0u;i<d->context_count;++i) {
        if(d->contexts[i].registered && ctx_name_eq(d->contexts[i].name,name)) {
            uintptr_t cur=atomic_load_explicit(&d->contexts[i].task,memory_order_acquire);
            if(cur && cur!=task){leave(d);return FX_STATE;}
            atomic_store_explicit(&d->contexts[i].task,task,memory_order_release);
            if(i==0u)atomic_store_explicit(&d->task,task,memory_order_release);
            leave(d);return FX_OK;
        }
    }
    if(d->context_count>=FX_TASK_MAX_CONTEXTS){leave(d);return FX_BUDGET;}
    uint32_t new_idx=d->context_count;
    FxTaskContextSlot *slot=&d->contexts[new_idx];
    memset(slot,0,sizeof(*slot));
    uint32_t len=0u;while(name[len])++len;
    memcpy(slot->name,name,len+1u);
    atomic_store_explicit(&slot->task,task,memory_order_release);
    slot->registered=1u;
    __atomic_store_n(&d->context_count,new_idx+1u,__ATOMIC_RELEASE);
    leave(d);return FX_OK;
}
int fx_tasks_pending(const FxTaskDomain *d) {
    return d && (atomic_load_explicit(&d->head,memory_order_acquire)!=0u ||
                 atomic_load_explicit(&d->contexts[0].head,memory_order_acquire)!=0u);
}
int fx_tasks_pending_context(const FxTaskDomain *d,const char *name) {
    if(!d || !name)return 0;
    uint32_t count=__atomic_load_n(&d->context_count,__ATOMIC_ACQUIRE);
    for(uint32_t i=0u;i<count && i<FX_TASK_MAX_CONTEXTS;++i)
        if(d->contexts[i].registered && ctx_name_eq(d->contexts[i].name,name))
            return atomic_load_explicit(&d->contexts[i].head,memory_order_acquire)!=0u;
    return ctx_name_eq(name,"original.ui")?fx_tasks_pending(d):0;
}
FxResult fx_tasks_attach(FxTaskDomain *d,FxPlatformOwner *owner,uint64_t token,
    void *(*allocate)(void *,uint32_t),void (*release)(void *,void *),void *context,FxTaskSession **out) {
    if(!d || !owner || !token || !allocate || !release || !out)return FX_ARGUMENT;
    /* Caller holds owner.binding_lock, including publication and rollback. */
    FxTaskOwner *g=group(owner,d);
    FxAllocationObserver observer=g?g->observer:d->owner_account?d->owner_account(owner):(FxAllocationObserver){0};
    if(!enter(d))return FX_BUSY;
    ensure_default_context(d);
    if(g && g->free) {
        FxTaskSession *s=g->free;g->free=s->free_next;s->free_next=0;s->token=token;
        atomic_store_explicit(&s->closed,0u,memory_order_release);
        for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i){s->jobs[i].state=FX_TASK_IDLE;s->jobs[i].ticket=0u;s->jobs[i].session=s;}
        ++d->active_sessions;*out=s;leave(d);return FX_OK;
    }
    leave(d);
    uint32_t bytes=(uint32_t)sizeof(FxTaskSession)+(g?0u:(uint32_t)sizeof(FxTaskOwner));
    if(!reserve(d,bytes))return FX_BUDGET;
    FxTaskOwner *created=0;FxTaskSession *s=allocate(context,(uint32_t)sizeof(*s));
    FxResult result=FX_BUDGET;
    if(!s)goto failed;
    fx_allocation_observe(observer,(uint32_t)sizeof(*s),FX_ALLOC_REQUESTED);
    memset(s,0,sizeof(*s));
    for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i)s->jobs[i].session=s;
    if(!g) {
        created=allocate(context,(uint32_t)sizeof(*created));if(!created)goto failed;
        fx_allocation_observe(observer,(uint32_t)sizeof(*created),FX_ALLOC_REQUESTED);
        memset(created,0,sizeof(*created));created->domain=d;created->observer=observer;created->retained=(FxProviderContext){0,"core.tasks",created};g=created;
    }
    s->domain=d;s->owner=owner;s->group=g;s->token=token;
    if(!enter(d)){result=FX_BUSY;goto failed;}
    ensure_default_context(d);
    if(created) {
        result=fx_platform_retain_context(owner,&created->retained);
        if(result!=FX_OK){leave(d);goto failed;}
        fx_allocation_observe(observer,(uint32_t)sizeof(*created),FX_ALLOC_PUBLISHED);
        ++d->owner_groups;
    }
    fx_allocation_observe(observer,(uint32_t)sizeof(*s),FX_ALLOC_PUBLISHED);
    s->all_next=g->all;g->all=s;++d->sessions;++d->active_sessions;d->retained_bytes+=bytes;
    *out=s;leave(d);return FX_OK;
failed:
    if(created){release(context,created);fx_allocation_observe(observer,(uint32_t)sizeof(*created),FX_ALLOC_FREE_PENDING);}
    if(s){release(context,s);fx_allocation_observe(observer,(uint32_t)sizeof(*s),FX_ALLOC_FREE_PENDING);}
    atomic_fetch_sub_explicit(&d->requested_bytes,bytes,memory_order_release);return result;
}
static FxResult poll_slot(FxTaskDomain *d,uint32_t ctx_index,uintptr_t task) {
    if(!enter(d))return FX_BUSY;
    ensure_default_context(d);
    if(ctx_index>=d->context_count || !d->contexts[ctx_index].registered){leave(d);return FX_EMPTY;}
    FxTaskContextSlot *ctx=&d->contexts[ctx_index];
    if(!task || task!=atomic_load_explicit(&ctx->task,memory_order_acquire)){leave(d);return FX_EMPTY;}
    if(atomic_load_explicit(&ctx->running,memory_order_relaxed)){leave(d);return FX_BUSY;}
    FxTaskJob *j=(FxTaskJob *)atomic_load_explicit(&ctx->head,memory_order_relaxed);
    if(!j){leave(d);return FX_EMPTY;}
    remove_job(j);
    atomic_store_explicit(&j->state,FX_TASK_RUNNING,memory_order_release);
    j->task=task;
    FxPlatformOwner *owner=j->session->owner;
    atomic_store_explicit(&ctx->running,1u,memory_order_relaxed);
    if(ctx_index==0u)atomic_store_explicit(&d->running,1u,memory_order_relaxed);
    leave(d);
    FxResult r=owner->phase==FX_OWNER_RUNNING?
        fx_platform_invoke_native(owner,&j->binding,&j->call,j->call_bytes,j->values):FX_STATE;
    j->result=r;
    uint32_t completed=atomic_load_explicit(&d->completed,memory_order_relaxed);
    while(completed!=UINT32_MAX &&
          !atomic_compare_exchange_weak_explicit(&d->completed,&completed,completed+1u,
              memory_order_relaxed,memory_order_relaxed)) {}
    atomic_store_explicit(&j->state,FX_TASK_DONE,memory_order_release);
    atomic_store_explicit(&ctx->running,0u,memory_order_release);
    if(ctx_index==0u)atomic_store_explicit(&d->running,0u,memory_order_release);
    fx_platform_wake(owner);return FX_OK;
}
FxResult fx_tasks_poll(FxTaskDomain *d,uintptr_t task) {
    if(!d || !task)return FX_EMPTY;
    return poll_slot(d,0u,task);
}
FxResult fx_tasks_poll_context(FxTaskDomain *d,const char *name,uintptr_t task) {
    if(!d || !name || !task)return FX_EMPTY;
    if(!enter(d))return FX_BUSY;
    uint32_t idx=find_context_locked(d,name);
    leave(d);
    return idx==UINT32_MAX?FX_EMPTY:poll_slot(d,idx,task);
}
FxResult fx_tasks_poll_background(FxTaskDomain *d,uintptr_t task) {
    return fx_tasks_poll_context(d,"background",task);
}
static FxTaskJob *find_job(FxTaskSession *s,uint64_t ticket) {
    if(!ticket)return 0;
    for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i) {
        uint32_t st=atomic_load_explicit(&s->jobs[i].state,memory_order_acquire);
        if(st!=FX_TASK_IDLE && st!=FX_TASK_CLOSED && s->jobs[i].ticket==ticket)return &s->jobs[i];
    }
    return 0;
}
FxResult fx_tasks_resource(FxTaskSession *s,uint32_t op,FxPlatformOwner *owner,uint64_t token,
    const FxServiceRequest *q,FxServiceReply *a) {
    if(!s || s->owner!=owner || s->token!=token)return FX_STALE;
    FxTaskDomain *d=s->domain;if(!enter(d))return FX_BUSY;
    ensure_default_context(d);
    FxResult r=FX_OK;
    if(op==FX_RESOURCE_PANIC || op==FX_RESOURCE_DETACH) {
        int running_any=0;
        for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i)
            if(atomic_load_explicit(&s->jobs[i].state,memory_order_acquire)==FX_TASK_RUNNING)running_any=1;
        if(running_any)r=FX_BUSY;
        else if(!atomic_load_explicit(&s->closed,memory_order_acquire)) {
            for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i) {
                remove_job(&s->jobs[i]);
                atomic_store_explicit(&s->jobs[i].state,FX_TASK_CLOSED,memory_order_release);
            }
            atomic_store_explicit(&s->closed,1u,memory_order_release);
            --d->active_sessions;
            if(s->next_ticket!=UINT64_MAX){s->free_next=s->group->free;s->group->free=s;}
        }
    } else if(op!=FX_RESOURCE_CALL || !q || !a || atomic_load_explicit(&s->closed,memory_order_acquire))r=FX_STATE;
    else if(q->arg[2]==FX_TASK_POST) {
        if(q->bytes!=sizeof(FxTaskPost) || q->arg[3])r=FX_ARGUMENT;
        else if(s->next_ticket==UINT64_MAX)r=FX_BUDGET;
        else {
            FxTaskJob *free_slot=0;
            for(uint32_t i=0u;i<FX_TASK_SESSION_QUEUE;++i)
                if(atomic_load_explicit(&s->jobs[i].state,memory_order_acquire)==FX_TASK_IDLE){free_slot=&s->jobs[i];break;}
            if(!free_slot)r=FX_BUSY;
            else {
                FxTaskPost p;memcpy(&p,q->data,sizeof(p));
                uint32_t ctx_idx=p.reserved?UINT32_MAX:find_context_locked(d,p.context);
                if(ctx_idx==UINT32_MAX)r=FX_ARGUMENT;
                else {
                    FxNamedBinding b;r=fx_platform_prepare_native(owner,p.binding,p.call,p.call_bytes,&b);
                    if(r==FX_OK) {
                        free_slot->binding=b;free_slot->call_bytes=p.call_bytes;
                        memset(&free_slot->call,0,sizeof(free_slot->call));memcpy(&free_slot->call,p.call,p.call_bytes);
                        free_slot->values[0]=free_slot->values[1]=0u;free_slot->task=0u;free_slot->result=FX_BUSY;
                        free_slot->ticket=++s->next_ticket;
                        atomic_store_explicit(&free_slot->state,FX_TASK_QUEUED,memory_order_release);
                        enqueue(free_slot,ctx_idx);a->value[0]=free_slot->ticket;
                    }
                }
            }
        }
    } else if(q->bytes)r=FX_ARGUMENT;
    else if(q->arg[2]==FX_TASK_QUERY) {
        if(q->arg[3])r=FX_ARGUMENT;
        else {FxTaskInfo info={.abi=1u,.bytes=sizeof(info),.operations=0xfeu,.capacity=FX_TASK_SESSION_QUEUE,
                .task=atomic_load_explicit(&d->contexts[0].task,memory_order_acquire),.context="original.ui"};
            memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);a->value[0]=d->context_count;}
    } else if(q->arg[2]==FX_TASK_CONTEXTS) {
        uint32_t idx=(uint32_t)q->arg[3];
        if(q->arg[3]>=d->context_count || !d->contexts[idx].registered)r=FX_EMPTY;
        else {
            FxTaskInfo info={.abi=1u,.bytes=sizeof(info),.operations=0xfeu,.capacity=FX_TASK_SESSION_QUEUE,
                .task=atomic_load_explicit(&d->contexts[idx].task,memory_order_acquire)};
            memcpy(info.context,d->contexts[idx].name,FX_TASK_CONTEXT_BYTES);
            memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);a->value[0]=d->context_count;
        }
    } else if(q->arg[2]==FX_TASK_CAPACITY) {
        if(q->arg[3])r=FX_ARGUMENT;
        else {
            uint32_t requested=atomic_load_explicit(&d->requested_bytes,memory_order_acquire);
            uint32_t peak=atomic_load_explicit(&d->peak_bytes,memory_order_relaxed);if(peak<requested)peak=requested;
            uint32_t running_count=0u;
            for(uint32_t i=0u;i<d->context_count;++i)running_count+=atomic_load(&d->contexts[i].running);
            FxTaskCapacity c={.abi=1u,.bytes=sizeof(c),.budget=FX_TASK_BUDGET,.used=(uint32_t)sizeof(*d)+requested,
                .peak=(uint32_t)sizeof(*d)+peak,.reserved_bytes=requested-d->retained_bytes,
                .owner_groups=d->owner_groups,.sessions=d->sessions,.active_sessions=d->active_sessions,
                .queued=d->queued,.queued_peak=d->queued_peak,.running=running_count,.completed=atomic_load(&d->completed),
                .session_bytes=sizeof(*s),.domain_bytes=sizeof(*d)};
            memcpy(a->data,&c,sizeof(c));a->bytes=sizeof(c);
        }
    } else {
        FxTaskJob *j=find_job(s,q->arg[3]);
        if(!j)r=FX_STALE;
        else if(q->arg[2]==FX_TASK_STATUS) {
            uint32_t state=atomic_load_explicit(&j->state,memory_order_acquire);
            FxTaskStatus status={1u,sizeof(status),j->ticket,state,FX_BUSY,j->task,{0u,0u}};
            if(state==FX_TASK_DONE){status.result=(uint32_t)j->result;status.value[0]=j->values[0];status.value[1]=j->values[1];}
            memcpy(a->data,&status,sizeof(status));a->bytes=sizeof(status);
        } else if(q->arg[2]==FX_TASK_FETCH) {
            if(atomic_load_explicit(&j->state,memory_order_acquire)!=FX_TASK_DONE)r=FX_BUSY;
            else {a->value[0]=j->ticket;a->value[1]=(uint32_t)j->result;a->value[2]=j->values[0];a->value[3]=j->values[1];
                if(j->binding.abi==FX_CALL_AAPCS64){memcpy(a->data,&j->call,sizeof(j->call));a->bytes=sizeof(j->call);}
                j->ticket=0u;atomic_store_explicit(&j->state,FX_TASK_IDLE,memory_order_release);}
        } else if(q->arg[2]==FX_TASK_CANCEL) {
            if(atomic_load_explicit(&j->state,memory_order_acquire)==FX_TASK_RUNNING)r=FX_BUSY;
            else {remove_job(j);j->ticket=0u;atomic_store_explicit(&j->state,FX_TASK_IDLE,memory_order_release);}
        } else r=FX_ARGUMENT;
    }
    leave(d);return r;
}
