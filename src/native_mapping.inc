/* Stable owner storage backs the interval list. A partial failure keeps its
 * claim until RECLAIM. The registry lock also serializes shared pool bitmaps
 * used by selected-root views; original writers still need caller exclusion.
 * check_unmapped/owned release the MMU spinlock before mutate() re-acquires it
 * (brief TOCTOU window); MAP rollback verifies p_at == pa + off so concurrent
 * external mappings are never unmapped on failure. */
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#if defined(__aarch64__)
#include "fenestra_nor_cpu_native.h"
#endif
static uintptr_t mapping_state(FxPlatformOwner *o) {
    const FxNamedBinding *b=fx_platform_find(o,"rtos.mmu.context");
    return b && b->kind==FX_BIND_TABLE && b->bytes>=0x39u?(uintptr_t)b->address:0;
}
static uint32_t mapping_private(uintptr_t state) {return *(volatile uint8_t *)(state+0x38u);}
static FxResult mapping_error(FxServiceReply *a,int32_t code) {
    a->value[3]=(uint64_t)(int64_t)code;return code?FX_IO:FX_OK;
}
static void mapping_bounds(uint64_t *va_limit,uint64_t *pa_limit) {
    FxNativeMmuGeometry geo;
    if(fx_native_mmu_geometry(&geo)==FX_OK) {
        *va_limit=geo.va_limit;
        *pa_limit=geo.pa_limit;
    } else {
        *va_limit=UINT64_C(0x8000000000);
        *pa_limit=UINT64_C(0x10000000000);
    }
}
typedef struct {FxPlatformOwner *owner;uintptr_t state,table;uint32_t root;} MappingBackend;
static int mapping_root_capable(FxPlatformOwner *o) {
    const FxNamedBinding *b=fx_platform_find(o,"rtos.mmu.context");
    return b && b->bytes>=sizeof(FxNativeMmuContext) &&
        native(o,"rtos.mmu.context.map") && native(o,"rtos.mmu.context.unmap") &&
        native(o,"rtos.mmu.context.protect") && native(o,"rtos.mmu.context.translate") &&
        native(o,"rtos.mmu.context.attributes") && native(o,"rtos.mmu.invalidate-all");
}
static FxResult mapping_backend(FxPlatformOwner *o,uint32_t root,MappingBackend *b) {
    uintptr_t state=mapping_state(o);if(!state)return FX_CAPABILITY;
    if(root>3u && root!=FX_MAPPING_ROOT_ALL)return FX_ARGUMENT;
    *b=(MappingBackend){.owner=o,.state=state,.root=root};
    if(!root){memcpy(&b->table,(const void *)state,sizeof(b->table));return FX_OK;}
    if(!mapping_root_capable(o))return FX_CAPABILITY;
    if(root==FX_MAPPING_ROOT_ALL) {
        memcpy(&b->table,(const void *)state,sizeof(b->table));
        if(!b->table || (b->table&4095u))return FX_STATE;
        return FX_OK;
    }
    const FxNativeMmuContext *source=(const void *)state;
    b->table=source->roots[root-1u];
    if(!b->table || (b->table&4095u))return FX_STATE;
    return FX_OK;
}
static void mapping_view(const MappingBackend *b,FxNativeMmuContext *view) {
    *view=*(const FxNativeMmuContext *)b->state;
    view->root=b->table;view->private_roots=0;view->pages=fx_native_mmu_view_pages(view);
    /* Original operations use root/pool pointers and physical_pool. The view
     * is not installed in TTBR; physical_root is never used for these calls. */
}
static void mapping_commit(const MappingBackend *b,const FxNativeMmuContext *before,const FxNativeMmuContext *view) {
    /* Only OR newly allocated table bits back atomically so concurrent MMU
     * writers or NOR overlay splits are never clobbered. */
    FxNativeMmuContext *source=(void *)b->state;
    for(uint32_t k=0u;k<sizeof(source->allocated);++k) {
        uint8_t added=(uint8_t)(view->allocated[k]&~before->allocated[k]);
        if(added)__atomic_fetch_or(&source->allocated[k],added,__ATOMIC_RELEASE);
    }
}
static int32_t mapping_translate(const MappingBackend *b,uint64_t va,uint64_t *pa) {
    if(!b->root)return ((int32_t (*)(uint64_t,uint64_t *))native(b->owner,"rtos.mmu.translate"))(va,pa);
    FxNativeMmuContext view;mapping_view(b,&view);
    return ((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))native(b->owner,"rtos.mmu.context.translate"))(&view,va,pa,-1);
}
static int32_t mapping_attributes(const MappingBackend *b,uint64_t va,uint32_t *attributes) {
    if(!b->root)return ((int32_t (*)(uint64_t,uint32_t *))native(b->owner,"rtos.mmu.attributes"))(va,attributes);
    FxNativeMmuContext view;mapping_view(b,&view);
    return ((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))native(b->owner,"rtos.mmu.context.attributes"))(&view,va,attributes,-1);
}
static uint32_t mapping_protection_attributes(uint32_t attributes) {
    attributes&=0x9fffffffu;
    /* Same normalization as the independently checked original public
     * PROTECT wrapper; context.protect is below that wrapper. */
    if(attributes&0x20u) {
        if(attributes&4u)attributes&=~0x20u;
        else if(attributes&8u)attributes&=~8u;
    }
    return attributes;
}
static int32_t mapping_mutate_one(FxPlatformOwner *o,FxNativeMmuContext *view,uint32_t op,
                                  uint64_t va,uint64_t bytes,uint64_t pa,uint32_t attributes) {
    if(op==FX_MAPPING_MAP)return ((int32_t (*)(void *,uint64_t,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))native(o,"rtos.mmu.context.map"))(view,va,bytes,pa,attributes&0x9fffffffu,0u,-1);
    if(op==FX_MAPPING_PROTECT)return ((int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))native(o,"rtos.mmu.context.protect"))(view,va,bytes,mapping_protection_attributes(attributes),0u,-1);
    return ((int32_t (*)(void *,uint64_t,uint64_t,uint32_t,int32_t))native(o,"rtos.mmu.context.unmap"))(view,va,bytes,0u,-1);
}
static int32_t mapping_mutate(const MappingBackend *b,uint32_t op,uint64_t va,uint64_t bytes,uint64_t pa,uint32_t attributes) {
    FxNativeMmuContext view;int32_t code=0;
    if(b->root || mapping_root_capable(b->owner)) {
        FxNativeMmuContext before;
        mapping_view(b,&view);before=view;
        uint64_t tok=0u;
#if defined(__aarch64__)
        FxNativeMmuContext *source=(void *)b->state;
        uintptr_t spin_try=native(b->owner,"rtos.spinlock.try-lock");
        uintptr_t spin_unlock=native(b->owner,"rtos.spinlock.unlock");
        if(spin_try && spin_unlock) {
            tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,&view);
            if(tok>>63)return (int32_t)(int64_t)tok;
        }
#endif
        if(b->root==FX_MAPPING_ROOT_ALL) {
            FxNativeMmuContext *src=(void *)b->state;
            uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
            uint32_t rcount=0u;
            if(fx_native_mmu_collect_roots_locked(src,roots,&rcount)!=FX_OK) {
                code=-1;
            } else {
                uint32_t saved_attr[FX_NOR_CPU_MAX_ROOTS];
                uint8_t uniform_attr[FX_NOR_CPU_MAX_ROOTS];
                memset(saved_attr,0,sizeof(saved_attr));
                memset(uniform_attr,0,sizeof(uniform_attr));
                if(op==FX_MAPPING_PROTECT) {
                    uintptr_t attr_fn=native(b->owner,"rtos.mmu.context.attributes");
                    if(!attr_fn) {
                        code=-1;
                    } else {
                        for(uint32_t i=0u;i<rcount && !code;++i) {
                            view.root=(uintptr_t)roots[i];
                            view.private_roots=0u;
                            view.pages=fx_native_mmu_view_pages(src);
                            int32_t ar=((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attr_fn)(&view,va,&saved_attr[i],-1);
                            if(ar){code=ar;break;}
                            uniform_attr[i]=1u;
                            for(uint64_t off=4096u;off<bytes;off+=4096u) {
                                uint32_t pa_attr=0u;
                                ar=((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attr_fn)(&view,va+off,&pa_attr,-1);
                                if(ar){code=ar;break;}
                                if(pa_attr!=saved_attr[i]){uniform_attr[i]=0u;code=-1;break;}
                            }
                        }
                    }
                }
                uint32_t touched_roots=0u;
                for(uint32_t i=0u;i<rcount && (op==FX_MAPPING_RECLAIM || !code);++i) {
                    view.root=(uintptr_t)roots[i];
                    view.private_roots=0u;
                    view.pages=fx_native_mmu_view_pages(src);
                    if(op==FX_MAPPING_RECLAIM) {
                        /* Walk mapped pages per root instead of calling unmap once
                         * so an unmapped leading page (-26) never skips mapped tail pages. */
                        uintptr_t tr=native(b->owner,"rtos.mmu.context.translate");
                        int32_t root_err=0;
                        for(uint64_t off=0u;off<bytes && !root_err;) {
                            uint64_t p_at=0u;
                            int32_t qr=((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))tr)(&view,va+off,&p_at,-1);
                            if(qr==-26){off+=4096u;continue;}
                            if(qr){root_err=qr;break;}
                            uint64_t run=4096u;
                            while(off+run<bytes) {
                                uint64_t next_p=0u;
                                int32_t nq=((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))tr)(&view,va+off+run,&next_p,-1);
                                if(nq==-26)break;
                                if(nq){root_err=nq;break;}
                                run+=4096u;
                            }
                            if(root_err)break;
                            int32_t step=mapping_mutate_one(b->owner,&view,op,va+off,run,0u,0u);
                            if(step && step!=-26)root_err=step;
                            off+=run;
                        }
                        if(root_err && !code)code=root_err;
                    } else {
                        touched_roots=i+1u;
                        int32_t step=mapping_mutate_one(b->owner,&view,op,va,bytes,pa,attributes);
                        if(step)code=step;
                    }
                }
                if(code && op!=FX_MAPPING_RECLAIM) {
                    uintptr_t tr=native(b->owner,"rtos.mmu.context.translate");
                    for(uint32_t j=0u;j<touched_roots;++j) {
                        view.root=(uintptr_t)roots[j];
                        view.private_roots=0u;
                        view.pages=fx_native_mmu_view_pages(src);
                        if(op==FX_MAPPING_MAP) {
                            for(uint64_t off=0u;off<bytes;off+=4096u) {
                                uint64_t p_at=0u;
                                if(((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))tr)(&view,va+off,&p_at,-1)==0 &&
                                   p_at==pa+off)
                                    (void)mapping_mutate_one(b->owner,&view,FX_MAPPING_RECLAIM,va+off,4096u,0u,0u);
                            }
                        } else if(op==FX_MAPPING_PROTECT && uniform_attr[j]) {
                            (void)mapping_mutate_one(b->owner,&view,FX_MAPPING_PROTECT,va,bytes,0u,saved_attr[j]);
                        }
                    }
                }
            }
        } else {
            code=mapping_mutate_one(b->owner,&view,op,va,bytes,pa,attributes);
        }
#if defined(__aarch64__)
        if(tok) {
            int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,&view);
            if(!code && ur)code=(int32_t)ur;
            return code;
        }
#else
        (void)tok;
#endif
        mapping_commit(b,&before,&view);return code;
    }
    if(op==FX_MAPPING_MAP)return ((int32_t (*)(uint64_t,uint64_t,uint64_t,uint32_t))native(b->owner,"rtos.mmu.map"))(va,bytes,pa,attributes&0x9fffffffu);
    if(op==FX_MAPPING_PROTECT)return ((int32_t (*)(uint64_t,uint64_t,uint32_t))native(b->owner,"rtos.mmu.protect"))(va,bytes,(attributes&0x9fffffffu)|0x20000000u);
    return ((int32_t (*)(uint64_t,uint64_t))native(b->owner,"rtos.mmu.unmap"))(va,bytes);
}
static void mapping_invalidate(const MappingBackend *b,uint64_t address,uint64_t bytes) {
    /* The stock range helper uses VAE1IS with ASID zero. Selected roots or
     * ALL_ROOTS can be used with other ASIDs: use the stock VMALLE1IS sequence. */
    if(b->root)((void (*)(void))native(b->owner,"rtos.mmu.invalidate-all"))();
    else ((void (*)(uint64_t,uint64_t))native(b->owner,"rtos.mmu.invalidate"))(address,bytes);
}
static FxResult mapping_query_address(FxPlatformOwner *o,uint32_t root,const FxMappingRequest *r,FxServiceReply *a) {
    if(r->handle || r->physical || r->bytes || r->attributes)return FX_ARGUMENT;
    uint64_t va_limit=0u,pa_limit=0u;
    mapping_bounds(&va_limit,&pa_limit);
    if(r->address>=va_limit)return FX_BOUNDS;
    MappingBackend b;FxResult result=mapping_backend(o,root,&b);if(result!=FX_OK)return result;
    if(!root && (!native(o,"rtos.mmu.translate") || !native(o,"rtos.mmu.attributes")))return FX_CAPABILITY;
    uint64_t pa=0;int32_t code=mapping_translate(&b,r->address,&pa);if(code)return mapping_error(a,code);
    uint32_t attributes=0;code=mapping_attributes(&b,r->address,&attributes);
    if(!code){a->value[0]=pa;a->value[1]=attributes;}return mapping_error(a,code);
}
static FxResult mapping_hold(Resources *s,Mapping *m) {
    m->released=1u;fx_capacity_retain(&m->claim);
    return retain_object(&s->mapping,m->token,s->mappings,m->bytes);
}
static FxResult mapping_check_unmapped(const MappingBackend *b,uint64_t va,uint64_t bytes,FxServiceReply *a) {
    FxNativeMmuContext *source=(void *)b->state;
    uint64_t tok=0u;
    uintptr_t spin_try=0u,spin_unlock=0u;
#if defined(__aarch64__)
    if(b->root) {
        spin_try=native(b->owner,"rtos.spinlock.try-lock");
        spin_unlock=native(b->owner,"rtos.spinlock.unlock");
        if(spin_try && spin_unlock) {
            tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,NULL);
            if(tok>>63)return mapping_error(a,(int32_t)(int64_t)tok);
        }
    }
#endif
    FxResult res=FX_OK;
    if(b->root==FX_MAPPING_ROOT_ALL) {
        uint64_t roots[FX_NOR_CPU_MAX_ROOTS];uint32_t rcount=0u;
        FxResult cr=fx_native_mmu_collect_roots_locked(source,roots,&rcount);
        if(cr!=FX_OK)res=cr;
        for(uint32_t i=0u;res==FX_OK && i<rcount;++i) {
            MappingBackend rb=*b;rb.table=(uintptr_t)roots[i];rb.root=1u;
            for(uint64_t offset=0u;offset<bytes;offset+=4096u) {
                uint64_t pa=0u;int32_t code=mapping_translate(&rb,va+offset,&pa);
                if(!code){res=FX_BUSY;break;}
                if(code!=-26){res=mapping_error(a,code);break;}
            }
        }
    } else {
        for(uint64_t offset=0u;offset<bytes;offset+=4096u) {
            uint64_t pa=0u;int32_t code=mapping_translate(b,va+offset,&pa);
            if(!code){res=FX_BUSY;break;}
            if(code!=-26){res=mapping_error(a,code);break;}
        }
    }
#if defined(__aarch64__)
    if(tok && spin_unlock) {
        int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,NULL);
        if(res==FX_OK && ur)res=mapping_error(a,(int32_t)ur);
    }
#else
    (void)tok;(void)spin_try;(void)spin_unlock;
#endif
    return res;
}
static FxResult mapping_check_owned(const MappingBackend *b,const Mapping *m,uint32_t op,FxServiceReply *a) {
    FxNativeMmuContext *source=(void *)b->state;
    uint64_t tok=0u;
    uintptr_t spin_try=0u,spin_unlock=0u;
#if defined(__aarch64__)
    if(b->root) {
        spin_try=native(b->owner,"rtos.spinlock.try-lock");
        spin_unlock=native(b->owner,"rtos.spinlock.unlock");
        if(spin_try && spin_unlock) {
            tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,NULL);
            if(tok>>63)return mapping_error(a,(int32_t)(int64_t)tok);
        }
    }
#endif
    FxResult res=FX_OK;
    if(b->root==FX_MAPPING_ROOT_ALL) {
        uint64_t roots[FX_NOR_CPU_MAX_ROOTS];uint32_t rcount=0u;
        FxResult cr=fx_native_mmu_collect_roots_locked(source,roots,&rcount);
        if(cr!=FX_OK)res=cr;
        for(uint32_t i=0u;res==FX_OK && i<rcount;++i) {
            MappingBackend rb=*b;rb.table=(uintptr_t)roots[i];rb.root=1u;
            for(uint64_t offset=0u;offset<m->bytes;offset+=4096u) {
                uint64_t pa=0u;int32_t code=mapping_translate(&rb,m->address+offset,&pa);
                if(!code && pa!=m->physical+offset){res=FX_INTEGRITY;break;}
                if(code && (code!=-26 || op==FX_MAPPING_PROTECT)){res=mapping_error(a,code);break;}
            }
        }
    } else {
        for(uint64_t offset=0u;offset<m->bytes;offset+=4096u) {
            uint64_t pa=0u;int32_t code=mapping_translate(b,m->address+offset,&pa);
            if(!code && pa!=m->physical+offset){res=FX_INTEGRITY;break;}
            if(code && (code!=-26 || op==FX_MAPPING_PROTECT)){res=mapping_error(a,code);break;}
        }
    }
#if defined(__aarch64__)
    if(tok && spin_unlock) {
        int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,NULL);
        if(res==FX_OK && ur)res=mapping_error(a,(int32_t)ur);
    }
#else
    (void)tok;(void)spin_try;(void)spin_unlock;
#endif
    return res;
}
static FxResult mapping_locked(FxPlatformOwner *o,Resources *s,uint32_t op,uint32_t root,uint64_t writer_lock,const FxMappingRequest *r,FxServiceReply *a,FxNativeMappingRegistry *registry,Mapping *reserved,uint64_t handle,Mapping **completed) {
    uintptr_t invalidate=native(o,"rtos.mmu.invalidate");if(!invalidate || !native(o,"rtos.mmu.translate"))return FX_CAPABILITY;
    MappingBackend b;Mapping *m=0;FxResult result;
    uint64_t va_limit=0u,pa_limit=0u;
    mapping_bounds(&va_limit,&pa_limit);
    if(op==FX_MAPPING_MAP) {
        if(r->handle || !r->bytes || r->bytes>FX_MAPPING_MAX_BYTES || ((r->address|r->physical|r->bytes)&4095u) ||
           r->address>va_limit-r->bytes || r->physical>pa_limit-r->bytes)return FX_BOUNDS;
        result=mapping_backend(o,root,&b);if(result!=FX_OK)return result;
        if(!root && mapping_private(b.state))return FX_STATE;
        if(!root && !native(o,"rtos.mmu.map"))return FX_CAPABILITY;
        if(!reserved || !handle)return FX_STATE;
        for(m=registry->claims;m;m=m->next)
            if((m->table==b.table || m->root==FX_MAPPING_ROOT_ALL || root==FX_MAPPING_ROOT_ALL) &&
               r->address<m->address+m->bytes && m->address<r->address+r->bytes)return FX_BUSY;
        result=mapping_check_unmapped(&b,r->address,r->bytes,a);
        if(result!=FX_OK)return result;
        m=reserved;
        *m=(Mapping){.next=registry->claims,.token=handle,.address=r->address,.physical=r->physical,
                     .bytes=r->bytes,.table=b.table,.root=root,.writer_lock=writer_lock};
        registry->claims=m;
        m->claim=fx_capacity_acquire(fx_capacity_find(o->capacity,"mmu.claimed-bytes"),m->bytes);
        acquired(s->mappings,m->bytes);
        int32_t code=mapping_mutate(&b,op,r->address,r->bytes,r->physical,r->attributes);
        mapping_invalidate(&b,r->address,r->bytes);
        if(code){fx_capacity_failed(m->claim.domain,(uint32_t)code);(void)mapping_hold(s,m);}
        a->value[0]=m->token;a->value[1]=m->address;a->value[2]=m->bytes;
        return mapping_error(a,code);
    }
    m=fx_slot_pool_get(&s->mapping,r->handle);
    if(!m)return FX_STALE;
    if(r->address || r->physical || r->bytes || (op!=FX_MAPPING_PROTECT && r->attributes))return FX_ARGUMENT;
    if(op==FX_MAPPING_RELEASE)return mapping_hold(s,m);
    if(op!=FX_MAPPING_PROTECT && op!=FX_MAPPING_RECLAIM)return FX_ARGUMENT;
    if(m->released && op==FX_MAPPING_PROTECT)return FX_STALE;
    result=mapping_backend(o,m->root,&b);if(result!=FX_OK)return result;
    if(b.table!=m->table)return FX_INTEGRITY;
    if(!b.root && mapping_private(b.state))return FX_STATE;
    if(!b.root && !native(o,op==FX_MAPPING_PROTECT?"rtos.mmu.protect":"rtos.mmu.unmap"))return FX_CAPABILITY;
    result=mapping_check_owned(&b,m,op,a);
    if(result!=FX_OK)return result;
    int32_t code=0;
    if(op==FX_MAPPING_PROTECT || b.root==FX_MAPPING_ROOT_ALL)code=mapping_mutate(&b,op,m->address,m->bytes,0,r->attributes);
    else {
        /* Coalesce contiguous mapped runs so reclaim takes the MMU spinlock
         * once per contiguous range instead of once per 4 KiB page (P2-4). */
        uint64_t offset=0u;
        while(offset<m->bytes) {
            uint64_t pa=0;int32_t query=mapping_translate(&b,m->address+offset,&pa);
            if(query==-26){offset+=4096u;continue;}
            if(query){code=query;break;}
            uint64_t run=4096u;
            while(offset+run<m->bytes) {
                uint64_t next_pa=0;int32_t nq=mapping_translate(&b,m->address+offset+run,&next_pa);
                if(nq==-26)break;
                if(nq){code=nq;break;}
                run+=4096u;
            }
            if(code)break;
            code=mapping_mutate(&b,op,m->address+offset,run,0,0);
            if(code)break;
            offset+=run;
        }
    }
    mapping_invalidate(&b,m->address,m->bytes);
    if(!code && op==FX_MAPPING_RECLAIM)*completed=m;
    if(code){fx_capacity_release(&m->claim,(uint32_t)code);(void)mapping_hold(s,m);}
    return mapping_error(a,code);
}
static FxResult mapping_call(FxPlatformOwner *o,Resources *s,const FxServiceRequest *q,FxServiceReply *a) {
    uintptr_t state=mapping_state(o);if(!state)return FX_CAPABILITY;
    uint64_t op=q->arg[2],writer_lock=0;uint32_t root=0;
    if(op==FX_MAPPING_QUERY) {
        if(q->bytes || q->arg[3])return FX_ARGUMENT;
        FxMappingInfo info={.abi=1u,.bytes=sizeof(info),.operations=0x7eu,.capacity=fx_slot_pool_limit(&s->mapping),
            .max_bytes=FX_MAPPING_MAX_BYTES,.page_bytes=4096u,.private_roots=mapping_private(state)};
        if(mapping_root_capable(o))info.operations|=(1u<<FX_MAPPING_MAP_ROOT)|(1u<<FX_MAPPING_TRANSLATE_ROOT)|(1u<<FX_MAPPING_ALL_ROOTS);
        if(native(o,"rtos.spinlock.try-lock") && native(o,"rtos.spinlock.unlock"))
            info.operations|=(1u<<FX_MAPPING_MAP_LOCKED)|(1u<<FX_MAPPING_TRANSLATE_LOCKED);
        info.retained=s->mapping.retained;info.active=s->mapping.used-s->mapping.retained;
        memcpy(a->data,&info,sizeof(info));a->bytes=sizeof(info);return FX_OK;
    }
    FxMappingRequest r;
    if(op==FX_MAPPING_MAP_LOCKED || op==FX_MAPPING_TRANSLATE_LOCKED) {
        if(q->bytes!=sizeof(FxMappingLockedRequest) || q->arg[3])return FX_ARGUMENT;
        FxMappingLockedRequest selected;memcpy(&selected,q->data,sizeof(selected));
        if((selected.root>2u && selected.root!=UINT32_MAX && selected.root!=FX_MAPPING_ROOT_ALL) || selected.reserved ||
           !selected.writer_lock || (selected.writer_lock&7u))return FX_ARGUMENT;
        root=selected.root==UINT32_MAX?0u:selected.root==FX_MAPPING_ROOT_ALL?FX_MAPPING_ROOT_ALL:selected.root+1u;
        r=selected.mapping;writer_lock=selected.writer_lock;
        op=op==FX_MAPPING_MAP_LOCKED?FX_MAPPING_MAP:FX_MAPPING_TRANSLATE;
    } else if(op==FX_MAPPING_MAP_ROOT || op==FX_MAPPING_TRANSLATE_ROOT) {
        if(q->bytes!=sizeof(FxMappingRootRequest) || q->arg[3])return FX_ARGUMENT;
        FxMappingRootRequest selected;memcpy(&selected,q->data,sizeof(selected));
        if((selected.root>2u && selected.root!=FX_MAPPING_ROOT_ALL) || selected.reserved)return FX_ARGUMENT;
        root=selected.root==FX_MAPPING_ROOT_ALL?FX_MAPPING_ROOT_ALL:selected.root+1u;r=selected.mapping;
        op=op==FX_MAPPING_MAP_ROOT?FX_MAPPING_MAP:FX_MAPPING_TRANSLATE;
    } else {
        if(q->bytes!=sizeof(r) || q->arg[3])return FX_ARGUMENT;
        memcpy(&r,q->data,sizeof(r));
    }
    if(r.reserved || op<FX_MAPPING_MAP || op>FX_MAPPING_RECLAIM)return FX_ARGUMENT;
    if(op==FX_MAPPING_TRANSLATE && root==FX_MAPPING_ROOT_ALL)return FX_ARGUMENT;
    if(op==FX_MAPPING_TRANSLATE && !root && !writer_lock)return mapping_query_address(o,0,&r,a);
    uint32_t zero=0;FxNativeMappingRegistry *registry=fx_native_mappings();if(!registry)return FX_STATE;
    /* Heap growth must precede both native writer exclusion and the global
     * mapping claim lock. Failed prepublication attempts return this slot. */
    if(atomic_load_explicit(&registry->lock,memory_order_acquire))return FX_BUSY;
    Mapping *reserved=0;uint64_t handle=0u;
    if(op==FX_MAPPING_MAP) {
        void *item=0;FxResult prepared=resource_slot(o,&s->mapping,&item,&handle);if(prepared!=FX_OK)return prepared;reserved=item;
    }
    if(!atomic_compare_exchange_strong_explicit(&registry->lock,&zero,1u,memory_order_acquire,memory_order_relaxed)) {
        if(reserved)(void)fx_slot_pool_release(&s->mapping,handle);
        return FX_BUSY;
    }
    if(op==FX_MAPPING_PROTECT || op==FX_MAPPING_RECLAIM) {
        Mapping *m=fx_slot_pool_get(&s->mapping,r.handle);if(m)writer_lock=m->writer_lock;
    }
    FxMappingLockStatus status={.result=FX_STATE};FxResult result=FX_OK;
    Mapping *completed=0;FxCapacityClaim released_claim={0};
    uintptr_t acquire=0,release=0;
    if(writer_lock) {
        acquire=native(o,"rtos.spinlock.try-lock");release=native(o,"rtos.spinlock.unlock");
        if(!acquire || !release) {
            atomic_store_explicit(&registry->lock,0u,memory_order_release);
            if(reserved)(void)fx_slot_pool_release(&s->mapping,handle);
            return FX_CAPABILITY;
        }
        status.acquire=((int32_t (*)(uintptr_t))acquire)((uintptr_t)writer_lock);
    }
    if(status.acquire) {
        a->value[3]=(uint64_t)(int64_t)status.acquire;result=status.acquire==-1009?FX_BUSY:FX_IO;
    } else {
        result=op==FX_MAPPING_TRANSLATE?mapping_query_address(o,root,&r,a):
            mapping_locked(o,s,(uint32_t)op,root,writer_lock,&r,a,registry,reserved,handle,&completed);
        if(writer_lock) {
            status.result=(uint32_t)result;
            status.release=((int32_t (*)(uintptr_t))release)((uintptr_t)writer_lock);
            if(status.release) {
                if(!a->value[3])a->value[3]=(uint64_t)(int64_t)status.release;
                result=FX_IO;
                Mapping *uncertain=completed?completed:reserved && reserved->token?reserved:fx_slot_pool_get(&s->mapping,r.handle);
                if(uncertain){fx_capacity_release(&uncertain->claim,(uint32_t)status.release);(void)mapping_hold(s,uncertain);}
            }
        }
    }
    if(writer_lock){memcpy(a->data,&status,sizeof(status));a->bytes=sizeof(status);}
    /* Keep the identity and interval claim until the native writer unlock
     * has acknowledged completion. Never notify an RTOS waiter under either
     * native CPU exclusion or this registry's lock. */
    if(completed && !status.release) {
        Mapping **link=&registry->claims;while(*link && *link!=completed)link=&(*link)->next;
        if(*link)*link=completed->next;
        released_claim=completed->claim;
        (void)release_object(&s->mapping,completed->token,s->mappings,completed->bytes);
    }
    atomic_store_explicit(&registry->lock,0u,memory_order_release);
    if(reserved && !reserved->token)(void)fx_slot_pool_release(&s->mapping,handle);
    fx_capacity_release(&released_claim,0u);
    return result;
}
