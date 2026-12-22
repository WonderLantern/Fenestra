#include "fenestra_native_scene.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_namespace.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_menu.h"
#include "fenestra_module_manager.h"
#include "fenestra_hooks.h"
#include "fenestra_memory.h"

#include <stddef.h>
/* Target-neutral, read-only layout for owned laboratory observation. */
const uint32_t fx_native_scene_metadata[]={0x46585343u,3u,
    offsetof(FxPlatformOwner,provider_contexts),offsetof(FxProviderContext,next),
    offsetof(FxProviderContext,name),offsetof(FxProviderContext,context),
    offsetof(FxNativeSceneBudget,head),offsetof(FxNativeSceneState,next),
    offsetof(FxNativeSceneState,gate),offsetof(FxNativeSceneState,page),
    offsetof(FxNativeSceneState,retired),offsetof(FxNativeSceneState,error),
    offsetof(FxNativeSceneState,display)+offsetof(FxNativeDisplay,attached),
    offsetof(FxNativeSceneState,display)+offsetof(FxNativeDisplay,frames),
    offsetof(FxNativeSceneState,display)+offsetof(FxNativeDisplay,readers),
    offsetof(FxNativeSceneState,store)+offsetof(FxSceneStore,frames),
    offsetof(FxNativeSceneBudget,active)};
/* Published nodes and their code/data are never recycled before reboot.
 * GUI callbacks only follow immutable next links and atomic page/gate. */
static FxNativeSceneBudget *scene_budget(FxPlatformOwner *owner) {
    static const char name[]="camera.display.scenes";
    for(FxProviderContext *node=atomic_load_explicit(&owner->provider_contexts,memory_order_acquire);node;node=node->next) {
        if(!node->name)continue;
        uint32_t i=0u;while(i<sizeof(name) && node->name[i]==name[i])++i;
        if(i==sizeof(name))return node->context;
    }
    return 0;
}
static uintptr_t function(FxPlatformOwner *o,const char *name) {
    const FxNamedBinding *b=fx_platform_find(o,name);
    return b && b->kind==FX_BIND_FUNCTION && b->abi==FX_CALL_U64_8?(uintptr_t)b->address:0;
}
static void retained_allocation(FxNativeSceneState *s,uint32_t bit,uint32_t bytes) {
    if(!(s->retained_mask&bit)){s->retained_mask|=bit;fx_allocation_observe(s->observer,bytes,FX_ALLOC_PUBLISHED);}
}
static void retain_storage(FxNativeSceneState *s) {
    retained_allocation(s,1u,(uint32_t)sizeof(*s));
    for(uint32_t i=0u;i<2u;++i) {
        if(s->store.scene[i].commands)retained_allocation(s,2u<<i,s->store.scene[i].capacity*(uint32_t)sizeof(FxSceneCommand));
        if(s->store.scene[i].data)retained_allocation(s,8u<<i,s->store.scene[i].data_capacity);
    }
}
static void *request_storage(FxPlatformOwner *owner,FxNativeSceneBudget *budget,uint32_t bytes) {
    if(bytes>FX_NATIVE_SCENE_BUDGET-budget->used)return 0;
    void *p=((void *(*)(uint32_t,uint32_t))function(owner,"rtos.memory.allocate"))(bytes,0u);
    if(p){budget->used+=bytes;if(budget->peak<budget->used)budget->peak=budget->used;
        fx_allocation_observe(budget->observer,bytes,FX_ALLOC_REQUESTED);}
    return p;
}
static void release_storage(FxNativeSceneState *s,void *p,uint32_t bytes,uint32_t bit) {
    FxAllocationObserver observer=s->observer;uint32_t retained=s->retained_mask&bit;s->retained_mask&=~bit;
    FxNativeSceneBudget *budget=s->budget;
    ((void (*)(void *))function(s->owner,"rtos.memory.release"))(p);
    budget->used-=bytes;
    fx_allocation_observe(observer,bytes,retained?FX_ALLOC_FREE_PUBLISHED:FX_ALLOC_FREE_PENDING);
}
static FxSceneLayerRegistry *layer_registry(void) {
    FxHookRegistry *hooks = fx_native_hooks();
    return hooks ? &hooks->scene_layers : 0;
}
static void layer_lock(FxSceneLayerRegistry *r) {
    uint32_t z = 0u;
    while (!atomic_compare_exchange_weak_explicit(&r->lock, &z, 1u, memory_order_acquire, memory_order_relaxed)) {
        z = 0u;
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
    }
}
static void layer_unlock(FxSceneLayerRegistry *r) {
    atomic_store_explicit(&r->lock, 0u, memory_order_release);
}
static void layer_sort_locked(FxSceneLayerRegistry *r) {
    for (uint32_t i = 1u; i < r->count; ++i) {
        FxNativeSceneState *cur = (FxNativeSceneState *)r->layers[i];
        uint32_t j = i;
        while (j > 0u) {
            FxNativeSceneState *prev = (FxNativeSceneState *)r->layers[j - 1u];
            if (prev->z_order < cur->z_order ||
                (prev->z_order == cur->z_order && prev->reg_seq <= cur->reg_seq))
                break;
            r->layers[j] = prev;
            --j;
        }
        r->layers[j] = cur;
    }
    for (uint32_t i = 0u; i < r->count; ++i)
        atomic_store_explicit(&((FxNativeSceneState *)r->layers[i])->display.preserve_backdrop,
                              (i > 0u) ? 1u : 0u, memory_order_release);
}
static uint32_t layer_collect_cb(void *ctx,FxNativeDisplay **out,uint32_t capacity) {
    FxSceneLayerRegistry *r=ctx;
    if(!r || !out || !capacity)return 0u;
    layer_lock(r);
    uint32_t n=r->count<capacity?r->count:capacity;
    for(uint32_t i=0u;i<n;++i)out[i]=&((FxNativeSceneState *)r->layers[i])->display;
    layer_unlock(r);
    return n;
}
/* Called strictly under GUI_MUTEX when gui_object_insert() fails for a layer
 * during reorder so r->layers[], slot_mask, preserve_backdrop, gate, and
 * budget->active stay consistent (GUI_MUTEX -> layer_lock, H-05). */
static void revoke(FxNativeSceneState *s);
static void layer_evict_cb(void *ctx,FxNativeDisplay *evicted) {
    FxSceneLayerRegistry *r=ctx;
    if(!r || !evicted)return;
    FxNativeSceneState *found=0;
    layer_lock(r);
    for(uint32_t i=0u;i<r->count;++i) {
        FxNativeSceneState *s=(FxNativeSceneState *)r->layers[i];
        if(&s->display==evicted) {
            found=s;
            for(uint32_t j=i+1u;j<r->count;++j)
                r->layers[j-1u]=r->layers[j];
            --r->count;
            break;
        }
    }
    if(found) {
        if(found->layer_slot && found->layer_slot<=FX_SCENE_MAX_LAYERS) {
            r->slot_mask &= ~(1u<<(found->layer_slot-1u));
            found->layer_slot=0u;
        }
        atomic_store_explicit(&found->display.preserve_backdrop,0u,memory_order_release);
        layer_sort_locked(r);
    }
    layer_unlock(r);
    if(found) {
        revoke(found);
        if(found->budget) {
            FxNativeSceneState *exp=found;
            (void)atomic_compare_exchange_strong_explicit(&found->budget->active,&exp,0,
                memory_order_release,memory_order_relaxed);
        }
    }
}
static FxResult sync_global_order(FxSceneLayerRegistry *r) {
    if(!r)return FX_OK;
    return fx_native_display_sync_global_order(layer_collect_cb,layer_evict_cb,r);
}
static FxResult layer_register(FxNativeSceneState *s) {
    FxSceneLayerRegistry *r = layer_registry();
    if (!r) {
        s->layer_slot = 1u;
        s->display.object_id = 0x7fe0u;
        atomic_store_explicit(&s->display.preserve_backdrop, 0u, memory_order_release);
        return FX_OK;
    }
    layer_lock(r);
    for (uint32_t i = 0u; i < r->count; ++i) {
        if (r->layers[i] == s) {
            layer_sort_locked(r);
            layer_unlock(r);
            return FX_OK;
        }
    }
    if (r->count >= FX_SCENE_MAX_LAYERS) {
        layer_unlock(r);
        return FX_BUDGET;
    }
    uint32_t slot = 0u;
    while (slot < FX_SCENE_MAX_LAYERS && (r->slot_mask & (1u << slot))) ++slot;
    if (slot >= FX_SCENE_MAX_LAYERS) {
        layer_unlock(r);
        return FX_BUDGET;
    }
    r->slot_mask |= (1u << slot);
    s->layer_slot = slot + 1u;
    s->display.object_id = 0x7fe0u + slot;
    if (!s->reg_seq) s->reg_seq = ++r->seq;
    r->layers[r->count++] = s;
    layer_sort_locked(r);
    layer_unlock(r);
    /* Caller (submit) invokes sync_global_order() once s->display is attached (H-05). */
    return FX_OK;
}
static void layer_unregister(FxNativeSceneState *s) {
    FxSceneLayerRegistry *r = layer_registry();
    if (!r) {
        s->layer_slot = 0u;
        atomic_store_explicit(&s->display.preserve_backdrop, 0u, memory_order_release);
        return;
    }
    int changed = 0, has_layers = 0;
    layer_lock(r);
    for (uint32_t i = 0u; i < r->count; ++i) {
        if (r->layers[i] == s) {
            for (uint32_t j = i + 1u; j < r->count; ++j)
                r->layers[j - 1u] = r->layers[j];
            --r->count;
            changed = 1;
            break;
        }
    }
    if (s->layer_slot && s->layer_slot <= FX_SCENE_MAX_LAYERS) {
        r->slot_mask &= ~(1u << (s->layer_slot - 1u));
        s->layer_slot = 0u;
    }
    atomic_store_explicit(&s->display.preserve_backdrop, 0u, memory_order_release);
    layer_sort_locked(r);
    has_layers = (r->count > 0u);
    layer_unlock(r);
    if (changed && has_layers) (void)sync_global_order(r);
}
FxResult fx_native_scene_layers_snapshot(FxNativeSceneLayerSnapshot *out) {
    if (!out) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    FxSceneLayerRegistry *r = layer_registry();
    if (!r) return FX_OK;
    layer_lock(r);
    out->count = r->count;
    for (uint32_t i = 0u; i < r->count; ++i)
        out->layers[i] = (FxNativeSceneState *)r->layers[i];
    layer_unlock(r);
    return FX_OK;
}
void fx_native_scene_layers_reset(void) {
    FxSceneLayerRegistry *r = layer_registry();
    if (!r) return;
    layer_lock(r);
    memset(r->layers, 0, sizeof(r->layers));
    r->count = 0u;
    r->slot_mask = 0u;
    r->seq = 0u;
    layer_unlock(r);
}
static void revoke(FxNativeSceneState *s) {
    uint64_t old=atomic_load_explicit(&s->gate,memory_order_acquire),next;
    do {next=old>=UINT64_MAX-2u?UINT64_MAX-1u:(old|1u)+1u;}
    while(!atomic_compare_exchange_weak_explicit(&s->gate,&old,next,memory_order_seq_cst,memory_order_seq_cst));
}
void fx_native_scene_closed(FxPlatformOwner *owner,uint32_t page) {
    if(!owner)return;
    FxNativeSceneBudget *budget=scene_budget(owner);if(!budget)return;
    FxNativeSceneState *s=atomic_load_explicit(&budget->active,memory_order_acquire);
    if(s && atomic_load_explicit(&s->page,memory_order_acquire)==page){revoke(s);fx_platform_wake(owner);}
}
static FxResult hide(FxNativeSceneState *s) {
    revoke(s);
    if(atomic_load_explicit(&s->display.readers,memory_order_seq_cst))return FX_BUSY;
    fx_native_display_detach(&s->display);
    if(atomic_load_explicit(&s->display.attached,memory_order_acquire))return FX_BUSY;
    layer_unregister(s);
    FxNativeSceneState *expected=s;
    (void)atomic_compare_exchange_strong_explicit(&s->budget->active,&expected,0,memory_order_release,memory_order_relaxed);
    return FX_OK;
}
int fx_native_scene_needs_poll(FxPlatformOwner *owner) {
    if(!owner)return 0;
    FxNativeSceneBudget *budget=scene_budget(owner);if(!budget)return 0;
    FxNativeSceneState *active=atomic_load_explicit(&budget->active,memory_order_acquire);
    for(FxNativeSceneState *at=atomic_load_explicit(&budget->head,memory_order_acquire);at;at=at->next) {
        if((atomic_load_explicit(&at->display.attached,memory_order_acquire) || active==at) &&
           (atomic_load_explicit(&at->retired,memory_order_acquire) ||
            !(atomic_load_explicit(&at->gate,memory_order_acquire)&1u) ||
            !fx_native_display_is_current(&at->display)))
            return 1;
    }
    return 0;
}
void fx_native_scene_poll(FxPlatformOwner *owner) {
    if(!owner || !owner->owner || owner->owner>FX_MODULE_OWNER_LIMIT)return;
    FxNativeSceneBudget *budget=scene_budget(owner);if(!budget)return;
    for(FxNativeSceneState *at=atomic_load_explicit(&budget->head,memory_order_acquire);at;at=at->next) {
        if((atomic_load_explicit(&at->display.attached,memory_order_acquire) ||
            atomic_load_explicit(&budget->active,memory_order_acquire)==at) &&
           (atomic_load_explicit(&at->retired,memory_order_acquire) ||
            !(atomic_load_explicit(&at->gate,memory_order_acquire)&1u) ||
            !fx_native_display_is_current(&at->display))) {
            (void)hide(at);
        }
    }
}
static FxResult publish(FxNativeSceneState *s,uint32_t page) {
    if(s->registered){atomic_store_explicit(&s->page,page,memory_order_release);return FX_OK;}
    FxResult r=FX_OK;
    if(!s->reference){r=fx_ui_reference(s->owner,1);if(r!=FX_OK)return r;s->reference=1u;}
    atomic_store_explicit(&s->page,page,memory_order_relaxed);
    /* One serialized worker owns each owner. GUI may read but never inserts. */
    s->next=atomic_load_explicit(&s->budget->head,memory_order_relaxed);
    atomic_store_explicit(&s->budget->head,s,memory_order_release);
    ++s->budget->published;
    s->registered=1u;
    retain_storage(s);
    return FX_OK;
}
static FxResult prepare_storage(FxNativeSceneState *s,uint32_t count,uint32_t data_bytes) {
    uint32_t bank=s->store.front^1u;FxScene *next=&s->store.scene[bank];
    uint32_t capacity=next->capacity;
    if(capacity<count){capacity=16u;while(capacity<count)capacity*=2u;}
    uint32_t command_bytes=capacity*(uint32_t)sizeof(FxSceneCommand);
    FxSceneCommand *commands=0;uint8_t *data=0;
    if(capacity>next->capacity) {
        commands=request_storage(s->owner,s->budget,command_bytes);if(!commands)return FX_BUDGET;
    }
    if(data_bytes>next->data_capacity) {
        data=request_storage(s->owner,s->budget,data_bytes);
        if(!data){if(commands)release_storage(s,commands,command_bytes,0u);return FX_BUDGET;}
    }
    /* Both allocations exist before replacing the non-front bank. The gate
     * is revoked and all display readers have left; no callback sees a freed bank. */
    if(commands) {
        uint32_t bit=2u<<bank;
        if(next->commands)release_storage(s,next->commands,next->capacity*(uint32_t)sizeof(FxSceneCommand),bit);
        next->commands=commands;next->capacity=capacity;
        if(s->registered)retained_allocation(s,bit,command_bytes);
    }
    if(data) {
        uint32_t bit=8u<<bank;
        if(next->data)release_storage(s,next->data,next->data_capacity,bit);
        next->data=data;next->data_capacity=data_bytes;
        if(s->registered)retained_allocation(s,bit,data_bytes);
    }
    return FX_OK;
}
static void restore_gate(FxNativeSceneState *s,uint64_t disabled,uint64_t enabled) {
    (void)atomic_compare_exchange_strong_explicit(&s->gate,&disabled,enabled,memory_order_release,memory_order_relaxed);
}
static void release_active(FxNativeSceneState *s) {
    FxNativeSceneState *expected=s;
    (void)atomic_compare_exchange_strong_explicit(&s->budget->active,&expected,0,
        memory_order_release,memory_order_relaxed);
}
static FxResult submit(FxNativeSceneState *s,const FxServiceRequest *q,FxServiceReply *a) {
    if((q->bytes!=sizeof(FxSceneSubmission) && q->bytes!=sizeof(FxSceneImageSubmission)) || q->arg[3])return FX_ARGUMENT;
    FxSceneSubmission request;memcpy(&request,q->data,sizeof(request));
    if(request.bytes!=q->bytes)return FX_ARGUMENT;
    if(request.abi!=FX_SCENE_ABI || !request.page)return FX_ARGUMENT;
    if(!request.count || request.count>FX_SCENE_COMMANDS || !request.width || !request.height ||
       request.width>FX_SCENE_EXTENT || request.height>FX_SCENE_EXTENT)return FX_BOUNDS;
    FxSceneImageSubmission images={0};
    if(q->bytes==sizeof(images)) {
        memcpy(&images,q->data,sizeof(images));
        if(images.reserved || request.abi!=FX_SCENE_ABI)return FX_ARGUMENT;
        if(!images.data_bytes || images.data_bytes>FX_SCENE_DATA_BYTES)return FX_BOUNDS;
    }
    uint32_t page=request.page;void *native_page=0;FxResult result;
    if(page==FX_SCENE_GLOBAL_PAGE) {
        if(!(fx_native_display_capabilities()&FX_SCENE_CAP_GLOBAL))return FX_CAPABILITY;
        if(!fx_native_display_global_ready())return FX_STATE;
    } else {
        uint32_t slot;result=fx_ui_page_slot(s->owner,request.page,&slot);if(result!=FX_OK)return result;
        FxNativeUi *ui=(FxNativeUi *)atomic_load_explicit(&s->owner->native_ui,memory_order_acquire);
        if(!ui || ui->owner!=s->owner)return FX_STATE;
        if(ui->source) {
            /* Paged UI allocates dynamic physical IDs; resolve the active
             * physical page via the pager instead of ui->page_base+slot (P0-14b). */
            uint32_t cur_id=0u;
            native_page=fx_native_display_current_page_id(&cur_id);
            if(!native_page || !ui->source->resolve)return FX_STATE;
            FxNativeUi *view=ui->source->resolve(ui,cur_id);
            if(!view || view->owner!=s->owner || cur_id!=view->page_base ||
               view->root_control!=request.page)return FX_STATE;
            page=cur_id;
        } else {
            page=ui->page_base+slot;
            native_page=fx_native_display_current_page(page);if(!native_page)return FX_STATE;
        }
    }
    /* Per-page scenes remain exclusive per owner; global shooting overlays
     * support up to FX_SCENE_MAX_LAYERS (8) Z-ordered concurrent layers (SL-21). */
    FxNativeSceneState *active=atomic_load_explicit(&s->budget->active,memory_order_acquire);
    int claimed_active=0;
    if(page!=FX_SCENE_GLOBAL_PAGE) {
        if(active && active!=s)return FX_BUSY;
        if(!active) {
            FxNativeSceneState *expected=0;
            if(atomic_compare_exchange_strong_explicit(&s->budget->active,&expected,s,
                    memory_order_acq_rel,memory_order_acquire))
                claimed_active=1;
            else if(expected!=s)
                return FX_BUSY;
        }
    }
    uint64_t old=atomic_load_explicit(&s->gate,memory_order_acquire),disabled=old&~UINT64_C(1);
    if(old>=UINT64_MAX-2u){if(claimed_active)release_active(s);return FX_BUDGET;}
    if(!atomic_compare_exchange_strong_explicit(&s->gate,&old,disabled,memory_order_seq_cst,memory_order_seq_cst)){if(claimed_active)release_active(s);return FX_BUSY;}
    if(atomic_load_explicit(&s->display.readers,memory_order_seq_cst)){restore_gate(s,disabled,old);if(claimed_active)release_active(s);return FX_BUSY;}
    result=prepare_storage(s,request.count,images.data_bytes);
    if(result!=FX_OK){restore_gate(s,disabled,old);if(claimed_active)release_active(s);return result;}
    if(images.data_bytes)result=fx_scene_stage_images(&s->store,s->owner,&images);
    else result=fx_scene_stage(&s->store,s->owner,&request);
    if(result==FX_OK && images.data_bytes) {
        /* Require FX_SCENE_CAP_IMAGE specifically when FX_SCENE_IMAGE is present
         * so profiles without vgCreateImage cannot dereference NULL; FX_SCENE_TEXT_UTF8
         * retains its portable OpenVG fallback when draw_utf8_text is unbound. */
        uint32_t caps=fx_native_display_capabilities();
        const FxScene *staged=fx_scene_candidate(&s->store);
        for(uint32_t i=0u;staged && i<staged->count;++i) {
            if(staged->commands[i].kind==FX_SCENE_IMAGE && !(caps&FX_SCENE_CAP_IMAGE)) {
                s->store.ready=0u;
                result=FX_CAPABILITY;break;
            }
        }
    }
    if(result!=FX_OK){restore_gate(s,disabled,old);if(claimed_active)release_active(s);return result;}
    int detached=0;
    if(atomic_load_explicit(&s->display.attached,memory_order_acquire) && (s->display.page!=native_page || !fx_native_display_is_current(&s->display))) {
        fx_native_display_detach(&s->display);
        if(atomic_load_explicit(&s->display.attached,memory_order_acquire)) {
            restore_gate(s,disabled,old);
            if(claimed_active)release_active(s);
            return FX_BUSY;
        }
        detached=1;
        layer_unregister(s);
    }
    if(page==FX_SCENE_GLOBAL_PAGE)release_active(s);
    if(page==FX_SCENE_GLOBAL_PAGE) {
        result=layer_register(s);
        if(result!=FX_OK){if(!detached)restore_gate(s,disabled,old);if(claimed_active || detached)release_active(s);return result;}
    } else {
        layer_unregister(s);
        s->display.object_id=0x7fe0u;
    }
    result=publish(s,page);if(result!=FX_OK){if(page==FX_SCENE_GLOBAL_PAGE)layer_unregister(s);if(!detached)restore_gate(s,disabled,old);if(claimed_active || detached)release_active(s);return result;}
    const FxScene *candidate=fx_scene_candidate(&s->store);
    int was_attached=atomic_load_explicit(&s->display.attached,memory_order_acquire)!=0u;
    if(!was_attached)result=fx_native_display_attach(&s->display,native_page,candidate);
    if(result!=FX_OK) {
        if(page==FX_SCENE_GLOBAL_PAGE)layer_unregister(s);
        release_active(s);
        return result;
    }
    if(page==FX_SCENE_GLOBAL_PAGE && !was_attached && atomic_load_explicit(&s->display.attached,memory_order_acquire)) {
        FxSceneLayerRegistry *r=layer_registry();
        if(r) {
            FxResult rr=sync_global_order(r);
            if((rr!=FX_OK && rr!=FX_CAPABILITY) || !atomic_load_explicit(&s->display.attached,memory_order_acquire)) {
                (void)hide(s);
                return rr!=FX_OK?rr:FX_IO;
            }
        }
    }
    s->display.scene=candidate;
    uint64_t expected=disabled;
    if(!atomic_compare_exchange_strong_explicit(&s->gate,&expected,disabled|1u,memory_order_seq_cst,memory_order_relaxed)) {
        (void)hide(s);
        return FX_STATE;
    }
    result=fx_native_display_present(&s->display,candidate);
    if(result==FX_OK) {
        fx_scene_commit(&s->store);a->value[0]=s->store.frames;
        (void)fx_ui_poll_message(s->owner,a->data,sizeof(a->data),&a->bytes);
    } else {
        (void)hide(s);
        if(result!=FX_STATE){s->error=(uint32_t)result;fx_native_module_fault(s->owner,result);}
    }
    return result;
}
FxResult fx_native_scene_resource(void *context,uint32_t op,const FxNamedBinding *b,FxPlatformOwner *owner,uint64_t token,
    uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {
    (void)context;(void)b;
    if(!owner || !owner->owner || owner->owner>FX_MODULE_OWNER_LIMIT || !cookie)return FX_ARGUMENT;
    if(op==FX_RESOURCE_ATTACH) {
        uintptr_t allocate=function(owner,"rtos.memory.allocate"),release=function(owner,"rtos.memory.release");
        if(!allocate || !release)return FX_CAPABILITY;
        FxNativeSceneBudget *budget=scene_budget(owner);
        if(!budget) {
            budget=((void *(*)(uint32_t,uint32_t))allocate)((uint32_t)sizeof(*budget),0u);if(!budget)return FX_BUDGET;
            memset(budget,0,sizeof(*budget));budget->observer=fx_platform_account_observer(owner,"scene.storage");
            budget->retained=(FxProviderContext){.name="camera.display.scenes",.context=budget};
            atomic_init(&budget->head,0);atomic_init(&budget->active,0);
            FxResult result=fx_platform_retain_context(owner,&budget->retained);
            if(result!=FX_OK){((void (*)(void *))release)(budget);return result;}
            budget->used=budget->peak=sizeof(*budget);
            fx_allocation_observe(budget->observer,(uint32_t)sizeof(*budget),FX_ALLOC_REQUESTED);
            fx_allocation_observe(budget->observer,(uint32_t)sizeof(*budget),FX_ALLOC_PUBLISHED);
        }
        FxNativeSceneState *s=request_storage(owner,budget,(uint32_t)sizeof(*s));if(!s)return FX_BUDGET;
        memset(s,0,sizeof(*s));s->owner=owner;s->token=token;s->observer=budget->observer;s->budget=budget;++budget->contexts;
        s->z_order=128u;
        fx_scene_init(&s->store,0,0);
        atomic_init(&s->gate,0u);atomic_init(&s->page,0u);atomic_init(&s->retired,0u);
        atomic_init(&s->display.attached,0u);atomic_init(&s->display.preserve_backdrop,0u);atomic_init(&s->display.readers,0u);
        s->display.gate=&s->gate;s->display.exact_colors=1u;*cookie=(uintptr_t)s;return FX_OK;
    }
    FxNativeSceneState *s=(FxNativeSceneState *)(uintptr_t)*cookie;
    if(!s || s->owner!=owner || s->token!=token)return FX_STALE;
    if(op==FX_RESOURCE_PANIC){atomic_store_explicit(&s->retired,1u,memory_order_release);revoke(s);retain_storage(s);return FX_OK;}
    if(op==FX_RESOURCE_DETACH) {
        atomic_store_explicit(&s->retired,1u,memory_order_release);FxResult result=hide(s);if(result!=FX_OK)return result;
        if(s->reference){result=fx_ui_reference(owner,0);if(result!=FX_OK)return result;s->reference=0u;}
        if(!s->registered) {
            uintptr_t release=function(owner,"rtos.memory.release");if(!release)return FX_CAPABILITY;
            for(uint32_t i=0u;i<2u;++i) {
                if(s->store.scene[i].data)release_storage(s,s->store.scene[i].data,s->store.scene[i].data_capacity,8u<<i);
                if(s->store.scene[i].commands)release_storage(s,s->store.scene[i].commands,s->store.scene[i].capacity*(uint32_t)sizeof(FxSceneCommand),2u<<i);
            }
            --s->budget->contexts;
            release_storage(s,s,(uint32_t)sizeof(*s),1u);
        }
        *cookie=0u;return FX_OK;
    }
    if(op!=FX_RESOURCE_CALL || !q || !a || atomic_load_explicit(&s->retired,memory_order_acquire) || s->error)return FX_STATE;
    if(q->arg[2]==FX_SCENE_SUBMIT)return submit(s,q,a);
    if(q->arg[2]==FX_SCENE_SET_ZORDER) {
        if(q->bytes || q->arg[3]>255u)return FX_ARGUMENT;
        FxSceneLayerRegistry *r=layer_registry();
        if(!r){s->z_order=(uint32_t)q->arg[3];a->value[0]=0u;a->value[1]=UINT32_MAX;return FX_OK;}
        layer_lock(r);
        uint32_t old_z=s->z_order;
        uint32_t new_z=(uint32_t)q->arg[3];
        s->z_order=new_z;
        layer_sort_locked(r);
        uint32_t pos=UINT32_MAX;
        for(uint32_t i=0u;i<r->count;++i)if(r->layers[i]==s){pos=i;break;}
        int need_sync=(pos!=UINT32_MAX && new_z!=old_z);
        a->value[0]=r->count;
        a->value[1]=pos;
        layer_unlock(r);
        if(need_sync) {
            FxResult rr=sync_global_order(r);
            if(rr!=FX_OK && rr!=FX_CAPABILITY) {
                int resync=0;
                layer_lock(r);
                int still_registered=0;
                for(uint32_t i=0u;i<r->count;++i)if(r->layers[i]==s){still_registered=1;break;}
                if(s->z_order==new_z) {
                    s->z_order=old_z;
                    layer_sort_locked(r);
                    resync=(still_registered && r->count>0u);
                }
                uint32_t rb_pos=UINT32_MAX;
                for(uint32_t i=0u;i<r->count;++i)if(r->layers[i]==s){rb_pos=i;break;}
                a->value[0]=r->count;
                a->value[1]=rb_pos;
                layer_unlock(r);
                if(resync)(void)sync_global_order(r);
                return rr;
            }
        }
        return FX_OK;
    }
    if(q->bytes || q->arg[3])return FX_ARGUMENT;
    if(q->arg[2]==FX_SCENE_HIDE)return hide(s);
    if(q->arg[2]==FX_SCENE_QUERY) {
        uint32_t caps=fx_native_display_capabilities();
        FxSceneInfo info={FX_SCENE_ABI,sizeof(info),FX_SCENE_COMMANDS,FX_SCENE_EXTENT,
            14u|((caps&FX_SCENE_CAP_IMAGE)?16u:0u)|((caps&FX_SCENE_CAP_TEXT_UTF8)?32u:0u),1u,
            FX_NATIVE_SCENE_BUDGET/(uint32_t)sizeof(*s),caps|FX_SCENE_CAP_CAPACITY};
        memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);return FX_OK;
    }
    if(q->arg[2]==FX_SCENE_STATUS) {
        a->value[0]=s->store.frames;a->value[1]=atomic_load_explicit(&s->display.attached,memory_order_acquire);
        a->value[2]=atomic_load(&s->gate)&1u;a->value[3]=s->error;return FX_OK;
    }
    if(q->arg[2]==FX_SCENE_CAPACITY) {
        FxNativeSceneBudget *budget=s->budget;
        FxSceneCapacity info={FX_SCENE_ABI,sizeof(info),FX_SCENE_CAPACITY_PARTIAL,0u,
            FX_NATIVE_SCENE_BUDGET,budget->used,budget->peak,budget->contexts,budget->published,sizeof(*s)};
        memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);return FX_OK;
    }
    return FX_ARGUMENT;
}
