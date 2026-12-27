#include "core_port_profiles.h"
/* Privileged local USB debug. Native commands run on a dedicated Nikon task,
 * never on the USB/core worker. Explicitly cancelled tasks are retained while
 * native code may still hold locks. This is not a native-fault recovery sandbox. */
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#ifdef FX_UNIVERSAL_CORE
extern FxRtos *fx_port_menu_rtos(void) __attribute__((weak));
extern FxPtp *fx_port_menu_ptp(void) __attribute__((weak));
#endif
static FxRtos *rtos_state(void) {
    if (fx_native_rtos_profile.state) return fx_native_rtos_profile.state();
#ifdef FX_UNIVERSAL_CORE
    return fx_port_menu_rtos ? fx_port_menu_rtos() : 0;
#else
    return 0;
#endif
}
static FxPtp *rtos_ptp(void) {
    if (fx_native_rtos_profile.ptp) return fx_native_rtos_profile.ptp();
#ifdef FX_UNIVERSAL_CORE
    return fx_port_menu_ptp ? fx_port_menu_ptp() : 0;
#else
    return 0;
#endif
}
static int rtos_has_mmu_ops(void) {
    int has_attr = fx_native_rtos_profile.mmu_attributes != 0 ||
        (fx_native_rtos_profile.mmu_ctx && fx_native_rtos_profile.spin_try &&
         fx_native_rtos_profile.spin_unlock && fx_native_rtos_profile.ctx_attributes);
    int has_prot = fx_native_rtos_profile.mmu_protect != 0 ||
        (fx_native_rtos_profile.mmu_ctx && fx_native_rtos_profile.spin_try &&
         fx_native_rtos_profile.spin_unlock && fx_native_rtos_profile.ctx_protect);
    return has_attr && has_prot && fx_native_rtos_profile.mmu_invalidate != 0;
}
static int32_t rtos_mmu_attributes(uint64_t va, uint32_t *attr) {
    if (fx_native_rtos_profile.mmu_attributes) return fx_native_rtos_profile.mmu_attributes(va, attr);
    return fx_native_mmu_query_attr_locked(
        (FxNativeMmuContext *)fx_native_rtos_profile.mmu_ctx,
        (int32_t (*)(void *))fx_native_rtos_profile.spin_try,
        (int32_t (*)(void *))fx_native_rtos_profile.spin_unlock,
        (int32_t (*)(void *, uint64_t, uint32_t *, int32_t))fx_native_rtos_profile.ctx_attributes,
        va, attr);
}
static int32_t rtos_mmu_protect(uint64_t va, uint64_t bytes, uint32_t attr) {
    if (fx_native_rtos_profile.mmu_protect) return fx_native_rtos_profile.mmu_protect(va, bytes, attr);
    return fx_native_mmu_protect_all_roots(
        (FxNativeMmuContext *)fx_native_rtos_profile.mmu_ctx,
        (int32_t (*)(void *))fx_native_rtos_profile.spin_try,
        (int32_t (*)(void *))fx_native_rtos_profile.spin_unlock,
        (int32_t (*)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))fx_native_rtos_profile.ctx_protect,
        va, bytes, attr);
}
/* Transient lock-free transition tags packed into s->phase bits [8..9].
 * External op=4 status always masks to FX_RTOS_* (bits [0..7]); op=10,
 * op=5/7/9/11, and fx_rtos_revoke() refuse or skip while any tag is set so
 * phase/closed/rejected can never tear or be clobbered by a stale writer. */
#define RTOS_PHASE_MASK UINT32_C(0xff)
#define RTOS_TAG_BIN UINT32_C(0x400)
#define RTOS_TAG_MASK UINT32_C(0x700)
#define RTOS_PHASE_CLOSING (FX_RTOS_REVOKED | UINT32_C(0x100))
#define RTOS_PHASE_REJECTING (FX_RTOS_REVOKED | UINT32_C(0x200))
#define RTOS_PHASE_STARTING (FX_RTOS_QUEUED | UINT32_C(0x200))
#define RTOS_PHASE_EXPIRED_CLOSING (FX_RTOS_EXPIRED | UINT32_C(0x100))
#define RTOS_PHASE_RECOVERING (FX_RTOS_IDLE | UINT32_C(0x100))
void fx_rtos_worker_step(FxRtos *s) {
    uint32_t expected=FX_RTOS_QUEUED;
    FxPtp *p=rtos_ptp();
    if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
       (p && !atomic_load_explicit(&p->enabled,memory_order_acquire))) {
        /* Only a job that never set worker_busy=1 (and was not already closed)
         * may settle as rejected=1, closed=0 so shutdown sees quiesced==1. */
        int was_closed=atomic_load_explicit(&s->closed,memory_order_acquire)!=0u;
        uint32_t tag=was_closed?RTOS_PHASE_CLOSING:RTOS_PHASE_REJECTING;
        if(atomic_compare_exchange_strong_explicit(&s->phase,&expected,tag,
                memory_order_acq_rel,memory_order_acquire)) {
            if(!was_closed && atomic_load_explicit(&s->closed,memory_order_acquire)==0u) {
                atomic_store_explicit(&s->rejected,1u,memory_order_release);
            } else {
                atomic_store_explicit(&s->rejected,0u,memory_order_release);
                atomic_store_explicit(&s->closed,1u,memory_order_release);
            }
            atomic_store_explicit(&s->phase,FX_RTOS_REVOKED,memory_order_release);
        }
    } else {
        /* Claim QUEUED -> RTOS_PHASE_STARTING first so IDLE/DONE/REVOKED never
         * pulse worker_busy=1 every 10 ms; set worker_busy=1 before publishing
         * FX_RTOS_RUNNING so revoke()+op=10 cannot observe worker_busy==0. */
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&expected,RTOS_PHASE_STARTING,
                memory_order_acq_rel,memory_order_acquire))
            return;
        if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
           (p && !atomic_load_explicit(&p->enabled,memory_order_acquire))) {
            int was_closed=atomic_load_explicit(&s->closed,memory_order_acquire)!=0u;
            uint32_t st=RTOS_PHASE_STARTING;
            uint32_t tag=was_closed?RTOS_PHASE_CLOSING:RTOS_PHASE_REJECTING;
            if(atomic_compare_exchange_strong_explicit(&s->phase,&st,tag,
                    memory_order_acq_rel,memory_order_acquire)) {
                if(!was_closed && atomic_load_explicit(&s->closed,memory_order_acquire)==0u) {
                    atomic_store_explicit(&s->rejected,1u,memory_order_release);
                } else {
                    atomic_store_explicit(&s->rejected,0u,memory_order_release);
                    atomic_store_explicit(&s->closed,1u,memory_order_release);
                }
                atomic_store_explicit(&s->phase,FX_RTOS_REVOKED,memory_order_release);
            }
            return;
        }
        atomic_store_explicit(&s->worker_busy,1u,memory_order_release);
        uint32_t starting=RTOS_PHASE_STARTING;
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&starting,FX_RTOS_RUNNING,
                memory_order_acq_rel,memory_order_acquire)) {
            atomic_store_explicit(&s->worker_busy,0u,memory_order_release);
            return;
        }
        /* Debug jobs have no session or deadline admission policy. */
        if(s->kind==0u) {
            char *parameters=s->command;
            while(*parameters && *parameters!=' ' && *parameters!='\t')++parameters;
            if(*parameters)*parameters++=0;
            while(*parameters==' ' || *parameters=='\t')++parameters;
            fx_native_rtos_profile.command(s->command,parameters);
            s->result=0; /* parser has no command exit-code contract */
        } else if(s->kind==2u) {
#if defined(__aarch64__)
            if(s->ext_call.flags&FX_NATIVE_CALL_SIMD) {
                uint64_t cpacr;__asm__ volatile("mrs %0,cpacr_el1":"=r"(cpacr));
                if(!(cpacr&(UINT64_C(1)<<20))) {
                    memset(s->ext_call.result,0,sizeof(s->ext_call.result));
                    memset(s->ext_call.vector_result,0,sizeof(s->ext_call.vector_result));
                    s->result=0;
                    expected=FX_RTOS_RUNNING;
                    if(atomic_compare_exchange_strong_explicit(&s->phase,&expected,RTOS_PHASE_REJECTING,
                            memory_order_acq_rel,memory_order_acquire)) {
                        atomic_store_explicit(&s->rejected,1u,memory_order_release);
                        atomic_store_explicit(&s->worker_busy,0u,memory_order_release);
                        atomic_store_explicit(&s->phase,FX_RTOS_REVOKED,memory_order_release);
                    } else {
                        atomic_store_explicit(&s->worker_busy,0u,memory_order_release);
                    }
                    return;
                }
            }
            fx_native_aapcs64_ext(&s->ext_call,(uintptr_t)s->address,NULL,0u);
            s->result=s->ext_call.result[0];
#else
            memset(s->ext_call.result,0,sizeof(s->ext_call.result));
            memset(s->ext_call.vector_result,0,sizeof(s->ext_call.vector_result));
            s->result=((uint64_t (*)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t))
                (uintptr_t)s->address)(s->ext_call.integer[0],s->ext_call.integer[1],s->ext_call.integer[2],
                                     s->ext_call.integer[3],s->ext_call.integer[4],s->ext_call.integer[5],
                                     s->ext_call.integer[6],s->ext_call.integer[7]);
            s->ext_call.result[0]=s->result;
#endif
        } else {
            s->result=((uint64_t (*)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t))
                (uintptr_t)s->address)(s->args[0],s->args[1],s->args[2],s->args[3],
                                     s->args[4],s->args[5],s->args[6],s->args[7]);
        }
        atomic_store_explicit(&s->worker_busy,0u,memory_order_release);
        /* Completion cannot erase explicit cancellation. Closed jobs stay
         * paused until explicit op=10 recovery verifies worker_busy == 0. */
        expected=FX_RTOS_RUNNING;
        (void)atomic_compare_exchange_strong_explicit(&s->phase,&expected,FX_RTOS_DONE,
            memory_order_release,memory_order_relaxed);
    }
}
static void worker(void *argument) {
    for(;;) {fx_rtos_worker_step(argument);(void)fx_native_rtos_profile.delay(10u);}
}
void fx_rtos_revoke(void) {
    FxRtos *s=rtos_state();if(!s)return;
    uint32_t phase=atomic_load_explicit(&s->phase,memory_order_acquire);
    while(phase==FX_RTOS_QUEUED || phase==FX_RTOS_RUNNING || phase==RTOS_PHASE_STARTING) {
        int pre_native=(phase==FX_RTOS_QUEUED || phase==RTOS_PHASE_STARTING);
        int was_closed=atomic_load_explicit(&s->closed,memory_order_acquire)!=0u;
        uint32_t tag=(pre_native && !was_closed)?RTOS_PHASE_REJECTING:RTOS_PHASE_CLOSING;
        if(atomic_compare_exchange_weak_explicit(&s->phase,&phase,tag,
                memory_order_acq_rel,memory_order_acquire)) {
            if(pre_native && !was_closed && atomic_load_explicit(&s->closed,memory_order_acquire)==0u) {
                atomic_store_explicit(&s->rejected,1u,memory_order_release);
            } else {
                atomic_store_explicit(&s->rejected,0u,memory_order_release);
                atomic_store_explicit(&s->closed,1u,memory_order_release);
            }
            atomic_store_explicit(&s->phase,FX_RTOS_REVOKED,memory_order_release);
            return;
        }
    }
    /* Claim EXPIRED via transient tag too so op=10 cannot observe a lagging closed=1 write. */
    if(phase==FX_RTOS_EXPIRED &&
       atomic_compare_exchange_strong_explicit(&s->phase,&phase,RTOS_PHASE_EXPIRED_CLOSING,
            memory_order_acq_rel,memory_order_acquire)) {
        atomic_store_explicit(&s->closed,1u,memory_order_release);
        atomic_store_explicit(&s->phase,FX_RTOS_EXPIRED,memory_order_release);
    }
}
int fx_rtos_quiesced(void) {
    FxRtos *s=rtos_state();if(!s)return 1;
    uint32_t phase=atomic_load_explicit(&s->phase,memory_order_acquire);
    if((phase&RTOS_TAG_MASK) || atomic_load_explicit(&s->closed,memory_order_acquire))return 0;
    if(phase==FX_RTOS_IDLE || phase==FX_RTOS_DONE)return 1;
    return phase==FX_RTOS_REVOKED &&
           atomic_load_explicit(&s->rejected,memory_order_acquire) &&
           !atomic_load_explicit(&s->worker_busy,memory_order_acquire);
}
uint32_t fx_rtos_vprintf(const char *format,const void *ap,uintptr_t caller_sp) {
    FxRtos *s=rtos_state();if(!s || __atomic_load_n(&s->task,__ATOMIC_ACQUIRE)<=0)return 0;
    /* Stack ownership avoids capturing other native tasks or changing their
     * output selection. IRQ-stack output is not attributed to this command. */
    if(caller_sp<(uintptr_t)s->stack || caller_sp>=(uintptr_t)(s->stack+sizeof(s->stack)))return 0;
    uint32_t phase=atomic_load_explicit(&s->phase,memory_order_acquire)&RTOS_PHASE_MASK;
    if(phase!=FX_RTOS_RUNNING && phase!=FX_RTOS_EXPIRED && phase!=FX_RTOS_REVOKED)return 0;
    char text[512];memset(text,0,sizeof(text));
    (void)fx_native_rtos_profile.format
        (text,sizeof(text),format,ap);
    uint32_t length=0;while(length<sizeof(text)-1u && text[length])++length;
    uint32_t unlocked=0;
    if(!atomic_compare_exchange_strong_explicit(&s->output_lock,&unlocked,1u,memory_order_acquire,memory_order_relaxed)) {
        atomic_fetch_add(&s->dropped,1u);return 1;
    }
    uint32_t used=atomic_load_explicit(&s->output_bytes,memory_order_relaxed);
    uint32_t copy=length;if(copy>FX_RTOS_OUTPUT-used)copy=FX_RTOS_OUTPUT-used;
    memcpy(s->output+used,text,copy);
    if(copy!=length || length==sizeof(text)-1u)atomic_fetch_add(&s->dropped,1u);
    atomic_store_explicit(&s->output_bytes,used+copy,memory_order_release);
    atomic_store_explicit(&s->output_lock,0u,memory_order_release);
    return 1;
}
static uint32_t bin_crc32(const uint8_t *p,uint32_t bytes) {
    uint32_t crc=UINT32_C(0xffffffff);
    for(uint32_t i=0u;i<bytes;++i) {
        crc^=p[i];
        for(uint32_t b=0u;b<8u;++b)crc=(crc>>1u)^((crc&1u)?UINT32_C(0xedb88320):0u);
    }
    return ~crc;
}
static void bin_sync_icache(uint64_t address,uint32_t span) {
#if defined(__aarch64__)
    uint64_t ctr=0u;
    __asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
    uintptr_t line=(uintptr_t)4u<<((ctr>>16u)&15u);
    uintptr_t end=(uintptr_t)address+span;
    for(uintptr_t p=((uintptr_t)address)&~(line-1u);p<end;p+=line)
        __asm__ volatile("dc cvau,%0"::"r"(p):"memory");
    __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb":::"memory");
#else
    (void)address;(void)span;
#endif
}
static uint32_t bin_request(FxRtos *s,uint32_t phase,const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *n) {
    if(!fx_native_rtos_profile.allocate || !fx_native_rtos_profile.release || !rtos_has_mmu_ops())
        return FX_PTP_UNSUPPORTED;
    if(bytes<4u)return FX_PTP_ARGUMENT;
    uint32_t sub=fx_ptp_get32(in);in+=4u;bytes-=4u;
    if(sub==FX_RTOS_BIN_INFO) {
        if(bytes)return FX_PTP_ARGUMENT;
        uint32_t active=0u;
        for(uint32_t i=0u;i<FX_RTOS_BIN_SLOTS;++i)if(s->binaries[i].state!=FX_RTOS_BIN_EMPTY)++active;
        fx_ptp_put32(out,FX_RTOS_BIN_SLOTS);fx_ptp_put32(out+4u,FX_RTOS_BIN_MAX_BYTES);
        fx_ptp_put32(out+8u,4096u);fx_ptp_put32(out+12u,active);
        for(uint32_t i=0u;i<FX_RTOS_BIN_SLOTS;++i) {
            uint8_t *row=out+16u+i*24u;
            const FxRtosBinary *b=&s->binaries[i];
            fx_ptp_put64(row,b->address);fx_ptp_put32(row+8u,b->span);
            fx_ptp_put32(row+12u,b->bytes);fx_ptp_put32(row+16u,b->state);fx_ptp_put32(row+20u,0u);
        }
        *n=16u+FX_RTOS_BIN_SLOTS*24u;return FX_PTP_OK;
    }
    if(sub==FX_RTOS_BIN_ALLOC) {
        if(bytes!=4u)return FX_PTP_ARGUMENT;
        if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
           (phase!=FX_RTOS_IDLE && phase!=FX_RTOS_DONE))return FX_PTP_BUSY;
        uint32_t expected=phase;
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&expected,phase|RTOS_TAG_BIN,
                memory_order_acq_rel,memory_order_acquire))return FX_PTP_BUSY;
        uint32_t rc=FX_PTP_OK;
        uint32_t req=fx_ptp_get32(in);
        if(!req || req>FX_RTOS_BIN_MAX_BYTES){rc=FX_PTP_ARGUMENT;goto bin_done;}
        uint32_t slot=FX_RTOS_BIN_SLOTS;
        for(uint32_t i=0u;i<FX_RTOS_BIN_SLOTS;++i)
            if(s->binaries[i].state==FX_RTOS_BIN_EMPTY){slot=i;break;}
        if(slot==FX_RTOS_BIN_SLOTS){rc=FX_PTP_BUSY;goto bin_done;}
        uint32_t span=(req+4095u)&~4095u;
        void *raw=fx_native_rtos_profile.allocate(span+4096u,0u);
        if(!raw){rc=FX_PTP_BUSY;goto bin_done;}
        if((uintptr_t)raw>UINTPTR_MAX-4095u) {
            fx_native_rtos_profile.release(raw);rc=FX_PTP_UNSUPPORTED;goto bin_done;
        }
        uintptr_t aligned=((uintptr_t)raw+4095u)&~(uintptr_t)4095u;
        uint32_t orig_attr=0u;
        if(rtos_mmu_attributes((uint64_t)aligned,&orig_attr)!=0 || (orig_attr&1u)) {
            fx_native_rtos_profile.release(raw);rc=FX_PTP_UNSUPPORTED;goto bin_done;
        }
        for(uint32_t off=4096u;off<span;off+=4096u) {
            uint32_t page_attr=0u;
            if(rtos_mmu_attributes((uint64_t)aligned+off,&page_attr)!=0 ||
               (page_attr&UINT32_C(0x9fffffff))!=(orig_attr&UINT32_C(0x9fffffff))) {
                fx_native_rtos_profile.release(raw);rc=FX_PTP_UNSUPPORTED;goto bin_done;
            }
        }
        memset((void *)aligned,0,span);
        FxRtosBinary *b=&s->binaries[slot];
        b->raw=raw;b->address=(uint64_t)aligned;b->span=span;b->bytes=req;
        b->orig_attr=orig_attr;b->state=FX_RTOS_BIN_RW;
        fx_ptp_put32(out,slot);fx_ptp_put32(out+4u,span);fx_ptp_put64(out+8u,b->address);
        *n=16u;
    bin_done:
        atomic_store_explicit(&s->phase,phase,memory_order_release);
        return rc;
    }
    if(sub==FX_RTOS_BIN_PREPARE) {
        if(bytes!=12u)return FX_PTP_ARGUMENT;
        uint32_t slot=fx_ptp_get32(in),flags=fx_ptp_get32(in+4u),want_crc=fx_ptp_get32(in+8u);
        if(slot>=FX_RTOS_BIN_SLOTS || (flags&~3u))return FX_PTP_ARGUMENT;
        if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
           (phase!=FX_RTOS_IDLE && phase!=FX_RTOS_DONE))
            return FX_PTP_BUSY;
        uint32_t expected=phase;
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&expected,phase|RTOS_TAG_BIN,
                memory_order_acq_rel,memory_order_acquire))return FX_PTP_BUSY;
        uint32_t rc=FX_PTP_OK;
        FxRtosBinary *b=&s->binaries[slot];
        if(b->state==FX_RTOS_BIN_EMPTY){rc=FX_PTP_ARGUMENT;goto prep_done;}
        uint32_t actual_crc=bin_crc32((const uint8_t *)(uintptr_t)b->address,b->bytes);
        if((flags&1u) && actual_crc!=want_crc){rc=FX_PTP_ARGUMENT;goto prep_done;}
        uint32_t perm=(flags&2u)?2u:3u; /* bit 1: RWX (2); default: RX (3) */
        uint32_t attr=(b->orig_attr&UINT32_C(0x9ffffffc))|perm|UINT32_C(0x20000000);
        /* Clean D-cache to PoU and invalidate I-cache BEFORE dropping write
         * permission to RX so dc cvau never traps on restricted/XO mappings. */
        bin_sync_icache(b->address,b->span);
        if(rtos_mmu_protect(b->address,b->span,attr)!=0) {
            /* Mark dirty so callers do not execute a half-protected slot and
             * FREE must restore orig_attr across all roots before release(). */
            b->state=FX_RTOS_BIN_DIRTY;
            fx_native_rtos_profile.mmu_invalidate();
            rc=FX_PTP_UNSUPPORTED;goto prep_done;
        }
        fx_native_rtos_profile.mmu_invalidate();
        b->state=FX_RTOS_BIN_RX;
        fx_ptp_put64(out,b->address);fx_ptp_put32(out+8u,b->bytes);fx_ptp_put32(out+12u,actual_crc);
        *n=16u;
    prep_done:
        atomic_store_explicit(&s->phase,phase,memory_order_release);
        return rc;
    }
    if(sub==FX_RTOS_BIN_FREE) {
        if(bytes!=4u)return FX_PTP_ARGUMENT;
        uint32_t slot=fx_ptp_get32(in);
        if(slot>=FX_RTOS_BIN_SLOTS)return FX_PTP_ARGUMENT;
        /* Never free staged code while a debug worker job may still be executing it. */
        if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
           (phase!=FX_RTOS_IDLE && phase!=FX_RTOS_DONE))
            return FX_PTP_BUSY;
        uint32_t expected=phase;
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&expected,phase|RTOS_TAG_BIN,
                memory_order_acq_rel,memory_order_acquire))return FX_PTP_BUSY;
        uint32_t rc=FX_PTP_OK;
        FxRtosBinary *b=&s->binaries[slot];
        if(b->state==FX_RTOS_BIN_EMPTY){rc=FX_PTP_ARGUMENT;goto free_done;}
        if(b->state==FX_RTOS_BIN_RX || b->state==FX_RTOS_BIN_DIRTY) {
            uint32_t restore=(b->orig_attr&UINT32_C(0x9fffffff))|UINT32_C(0x20000000);
            if(rtos_mmu_protect(b->address,b->span,restore)!=0) {
                b->state=FX_RTOS_BIN_DIRTY;
                fx_native_rtos_profile.mmu_invalidate();
                rc=FX_PTP_UNSUPPORTED; /* Retain slot rather than returning RX pages to heap. */
                goto free_done;
            }
            fx_native_rtos_profile.mmu_invalidate();
        }
        fx_native_rtos_profile.release(b->raw);
        memset(b,0,sizeof(*b));
        *n=0u;
    free_done:
        atomic_store_explicit(&s->phase,phase,memory_order_release);
        return rc;
    }
    return FX_PTP_UNSUPPORTED;
}
static uint32_t ensure_worker_task(FxRtos *s) {
    int32_t cur=__atomic_load_n(&s->task,__ATOMIC_ACQUIRE);
    if(cur>0)return FX_PTP_OK;
    if(cur<0)return FX_PTP_UNSUPPORTED; /* Prior resume() failed; suspended task may still reference s->stack. */
    FxRtosNativeTask task={0,0,(uintptr_t)s,(uintptr_t)worker,28,0,sizeof(s->stack),(uintptr_t)s->stack,1,UINT32_MAX};
    int32_t tid=fx_native_rtos_profile.create(&task);
    if(tid<=0) {
        __atomic_store_n(&s->task,0,__ATOMIC_RELEASE);
        return FX_PTP_UNSUPPORTED;
    }
    __atomic_store_n(&s->task,tid,__ATOMIC_RELEASE);
    if(fx_native_rtos_profile.resume(tid)!=0) {
        /* Keep negative handle only: forbids reusing s->stack while keeping
         * phase==IDLE, fx_rtos_quiesced()==1, and op=9 binary cleanup usable. */
        __atomic_store_n(&s->task,-tid,__ATOMIC_RELEASE);
        return FX_PTP_UNSUPPORTED;
    }
    return FX_PTP_OK;
}
uint32_t fx_rtos_request(const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *n) {
    FxRtos *s=rtos_state();if(!s || bytes<4u)return FX_PTP_ARGUMENT;
    uint32_t op=fx_ptp_get32(in);in+=4u;bytes-=4u;
    uint32_t phase=atomic_load_explicit(&s->phase,memory_order_acquire);
    if(op==4u) {
        if(bytes)return FX_PTP_ARGUMENT;
        uint32_t pub_phase=phase&RTOS_PHASE_MASK;
        memset(out,0,64u);memcpy(out,"FXS1",4u);fx_ptp_put32(out+4,1u);
        fx_ptp_put32(out+8,3u);fx_ptp_put32(out+12,pub_phase);fx_ptp_put32(out+16,s->job);
        fx_ptp_put32(out+20,(uint32_t)__atomic_load_n(&s->task,__ATOMIC_ACQUIRE));
        /* result is read only after release/acquire completion. */
        if(pub_phase==FX_RTOS_DONE)fx_ptp_put64(out+24,s->result);
        fx_ptp_put32(out+32,atomic_load_explicit(&s->output_bytes,memory_order_acquire));
        fx_ptp_put32(out+36,atomic_load(&s->dropped));fx_ptp_put64(out+40,s->session);
        fx_ptp_put32(out+48,s->generation);fx_ptp_put32(out+52,atomic_load(&s->closed));
        fx_ptp_put32(out+56,s->timeout_ms);fx_ptp_put32(out+60,s->kind);*n=64u;return FX_PTP_OK;
    }
    if(op==6u) {
        if(bytes!=12u || fx_ptp_get32(in)!=s->job || !s->job)return FX_PTP_ARGUMENT;
        uint32_t at=fx_ptp_get32(in+4),count=fx_ptp_get32(in+8);
        uint32_t used=atomic_load_explicit(&s->output_bytes,memory_order_acquire);
        FxPtp *ptp_cur=rtos_ptp();
        uint32_t max_out=ptp_cur?fx_ptp_payload_limit(ptp_cur):FX_PTP_PAYLOAD;
        if(!count || count>max_out || at>used || count>used-at)return FX_PTP_ARGUMENT;
        memcpy(out,s->output+at,count);*n=count;return FX_PTP_OK;
    }
    if(op==7u) {
        if(bytes!=4u || fx_ptp_get32(in)!=s->job)return FX_PTP_ARGUMENT;
        uint32_t expected=FX_RTOS_DONE;
        if(atomic_load_explicit(&s->closed,memory_order_acquire) ||
           !atomic_compare_exchange_strong_explicit(&s->phase,&expected,FX_RTOS_IDLE,
                memory_order_acq_rel,memory_order_acquire))return FX_PTP_BUSY;
        *n=0;return FX_PTP_OK;
    }
    if(op==8u) {
        if(bytes!=4u || !s->job || fx_ptp_get32(in)!=s->job)return FX_PTP_ARGUMENT;
        if(phase&RTOS_TAG_MASK)return FX_PTP_BUSY;
        fx_rtos_revoke();*n=0;return FX_PTP_OK;
    }
    if(op==9u)return bin_request(s,phase,in,bytes,out,n);
    if(op==FX_RTOS_OP_RECOVER) {
        if(bytes)return FX_PTP_ARGUMENT;
        /* Recover closed/revoked state ONLY when the worker task is not inside native code (SL-23). */
        if(atomic_load_explicit(&s->worker_busy,memory_order_acquire) ||
           (phase&RTOS_TAG_MASK) || phase==FX_RTOS_QUEUED || phase==FX_RTOS_RUNNING)
            return FX_PTP_BUSY;
        uint32_t expected=phase;
        if(!atomic_compare_exchange_strong_explicit(&s->phase,&expected,RTOS_PHASE_RECOVERING,
                memory_order_acq_rel,memory_order_acquire))
            return FX_PTP_BUSY;
        atomic_store_explicit(&s->closed,0u,memory_order_release);
        atomic_store_explicit(&s->rejected,0u,memory_order_release);
        atomic_store_explicit(&s->phase,FX_RTOS_IDLE,memory_order_release);
        *n=0u;return FX_PTP_OK;
    }
    if(op==FX_RTOS_OP_CALL_EXT_RESULT) {
        if(bytes!=4u || !s->job || fx_ptp_get32(in)!=s->job)return FX_PTP_ARGUMENT;
        if(s->kind!=2u)return FX_PTP_ARGUMENT;
        if(phase!=FX_RTOS_DONE)return FX_PTP_BUSY;
        fx_ptp_put64(out,s->ext_call.result[0]);
        fx_ptp_put64(out+8u,s->ext_call.result[1]);
        memcpy(out+16u,s->ext_call.vector_result,64u);
        *n=80u;return FX_PTP_OK;
    }
    if(op==FX_RTOS_OP_CALL_EXT) {
        if(bytes!=12u+(uint32_t)sizeof(FxNativeCallFrame))return FX_PTP_ARGUMENT;
        if(phase!=FX_RTOS_IDLE || atomic_load(&s->closed))return FX_PTP_BUSY;
        uint64_t address=fx_ptp_get64(in);
        uint32_t timeout=fx_ptp_get32(in+8u);
        FxNativeCallFrame frame;
        memcpy(&frame,in+12u,sizeof(frame));
        if(frame.abi!=1u || frame.bytes!=sizeof(frame) || (frame.flags&~1u) || frame.reserved ||
           frame.stack_bytes>FX_NATIVE_STACK_BYTES || (frame.stack_bytes&15u))
            return FX_PTP_ARGUMENT;
        memset(frame.result,0,sizeof(frame.result));
        memset(frame.vector_result,0,sizeof(frame.vector_result));
        FxPtp *p=rtos_ptp();
        if(!p || !atomic_load_explicit(&p->enabled,memory_order_acquire))return FX_PTP_CLOSED;
        uint32_t task_rc=ensure_worker_task(s);
        if(task_rc!=FX_PTP_OK)return task_rc;
        s->address=address;s->ext_call=frame;
        s->session=atomic_load_explicit(&p->backend_session,memory_order_acquire);
        s->generation=atomic_load_explicit(&p->generation,memory_order_acquire);
        s->kind=2u;s->timeout_ms=timeout;s->result=0;s->deadline=0;
        atomic_store(&s->output_bytes,0u);atomic_store(&s->dropped,0u);
        if(++s->job==0u)++s->job;
        atomic_store_explicit(&s->rejected,0u,memory_order_release);
        atomic_store_explicit(&s->phase,FX_RTOS_QUEUED,memory_order_release);
        fx_ptp_put32(out,s->job);*n=4u;return FX_PTP_OK;
    }
    if(op!=5u)return FX_PTP_UNSUPPORTED;
    if(bytes<8u)return FX_PTP_ARGUMENT;
    uint32_t kind=fx_ptp_get32(in),timeout=fx_ptp_get32(in+4);in+=8u;bytes-=8u;
    if(kind>1u)return FX_PTP_ARGUMENT;
    if(phase!=FX_RTOS_IDLE || atomic_load(&s->closed))return FX_PTP_BUSY;
    if(kind==0u) {
        if(!bytes || bytes>=sizeof(s->command))return FX_PTP_ARGUMENT;
    } else {
        if(bytes!=72u)return FX_PTP_ARGUMENT;
    }
    FxPtp *p=fx_native_rtos_profile.ptp();
    if(!p || !atomic_load_explicit(&p->enabled,memory_order_acquire))return FX_PTP_CLOSED;
    uint32_t task_rc=ensure_worker_task(s);
    if(task_rc!=FX_PTP_OK)return task_rc;
    if(kind==0u) {
        memcpy(s->command,in,bytes);s->command[bytes]=0;
    } else {
        uint64_t address=fx_ptp_get64(in);
        s->address=address;
        for(uint32_t i=0;i<8u;++i)s->args[i]=fx_ptp_get64(in+8u+i*8u);
    }
    s->session=atomic_load_explicit(&p->backend_session,memory_order_acquire);
    s->generation=atomic_load_explicit(&p->generation,memory_order_acquire);
    s->kind=kind;s->timeout_ms=timeout;s->result=0;
    s->deadline=0; /* Timeout is metadata, never an automatic cancellation policy. */
    atomic_store(&s->output_bytes,0u);atomic_store(&s->dropped,0u);
    if(++s->job==0u)++s->job;
    atomic_store_explicit(&s->rejected,0u,memory_order_release);
    atomic_store_explicit(&s->phase,FX_RTOS_QUEUED,memory_order_release);
    fx_ptp_put32(out,s->job);*n=4u;return FX_PTP_OK;
}
const uint32_t fx_native_rtos_metadata[]={0x46585254u,1u,sizeof(FxRtos),
    offsetof(FxRtos,phase),offsetof(FxRtos,closed),offsetof(FxRtos,task),
    offsetof(FxRtos,stack),offsetof(FxRtos,output_bytes),offsetof(FxRtos,output),
    offsetof(FxRtos,job),offsetof(FxRtos,result),offsetof(FxRtos,command)};
