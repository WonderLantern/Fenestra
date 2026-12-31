#include "core_port_profiles.h"
/* Normal original Linux IPC, activated only by a local USB Debug gate.
 * No boot hook, maintenance mode or external shell tooling. Original receive
 * dispatcher is always called; only its otherwise discarded text is copied.
 */
#include "fenestra_native_linux.h"
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#define POOL (fx_native_linux_profile.pool)
#define POOL_BYTES (fx_native_linux_profile.pool_bytes)
#define SHARED FX_LINUX_SHARED_BYTES
#ifdef FX_UNIVERSAL_CORE
extern FxLinuxBridge *fx_port_menu_linux(void) __attribute__((weak));
extern FxPtp *fx_port_menu_ptp(void) __attribute__((weak));
#endif
static FxLinuxBridge *linux_state(void) {
    if (fx_native_linux_profile.state) return fx_native_linux_profile.state();
#ifdef FX_UNIVERSAL_CORE
    return fx_port_menu_linux ? fx_port_menu_linux() : 0;
#else
    return 0;
#endif
}
static FxPtp *linux_ptp(void) {
    if (fx_native_linux_profile.ptp) return fx_native_linux_profile.ptp();
#ifdef FX_UNIVERSAL_CORE
    return fx_port_menu_ptp ? fx_port_menu_ptp() : 0;
#else
    return 0;
#endif
}
static uint8_t *shared_load(const FxLinuxBridge *s) {
    return __atomic_load_n(&s->shared,__ATOMIC_ACQUIRE);
}
static uint32_t stage_crc32(const uint8_t *p,uint32_t bytes) {
    uint32_t c=UINT32_C(0xffffffff);
    for(uint32_t i=0u;i<bytes;++i) {
        c^=p[i];
        for(uint32_t b=0u;b<8u;++b)c=(c>>1u)^((c&1u)?UINT32_C(0xedb88320):0u);
    }
    return ~c;
}
static char *dec_u64(char *p,uint64_t v) {
    char tmp[24];uint32_t n=0u;
    do { tmp[n++]=(char)('0'+(v%10u));v/=10u; } while(v);
    while(n)*p++=tmp[--n];
    return p;
}
void fx_linux_account(FxLinuxBridge *bridge,FxAllocationObserver observer) {
    if(bridge)bridge->observer=observer;
}
void fx_linux_account_packets(FxLinuxBridge *bridge,FxIndexMemory memory,FxAllocationObserver requests,FxAllocationObserver metadata) {
    if(bridge && !bridge->transfers.configured)(void)fx_transfers_init(&bridge->transfers,memory,requests,metadata,0u);
}
static char *append(char *p,const char *s) { while(*s)*p++=*s++;return p; }
static char *hex(char *p,uint64_t value,uint32_t digits) {
    for(uint32_t i=digits;i;--i)*p++="0123456789abcdef"[(value>>((i-1u)*4u))&15u];
    return p;
}
static uint32_t bootstrap(FxLinuxBridge *s,const uint8_t *in,uint32_t bytes,char *out) {
    if(bytes<8u)return 0;
    uint32_t stage=fx_ptp_get32(in),serial=fx_ptp_get32(in+4);in+=8;bytes-=8;
    if(stage>4u || !serial || bytes>512u || (stage!=1u && bytes) ||
       (stage==1u && (!bytes || bytes%4u)))return 0;
    if(stage==4u && (!s->stage_buf || !s->stage_bytes || s->stage_bytes!=s->stage_cap))return 0;
    for(uint32_t i=0;i<bytes;++i) {
        uint8_t c=in[i];
        if(!((c>='A'&&c<='Z')||(c>='a'&&c<='z')||(c>='0'&&c<='9')||c=='+'||c=='/'||c=='='))return 0;
    }
    char directory[40],*q=append(directory,"/tmp/fenestra-");q=hex(q,s->nonce,16);*q=0;
    char *p=append(out,"{\n");
    /* Every stage checks the mount; a skipped/failed init cannot redirect an
     * upload to rootfs. No client-supplied path or shell syntax is accepted. */
    p=append(p,"ok=0; while read a b c d; do [ \"$b:$c\" = /tmp:tmpfs ] && ok=1; done < /proc/mounts; [ \"$ok\" = 1 ] && [ ! -L /tmp ] && ");
    if(stage==0u) {
        p=append(p,"base64 -d </dev/null >/dev/null && (gzip -c </dev/null | gzip -dc >/dev/null) && (umask 077; mkdir ");
        p=append(p,directory);p=append(p,")");
    } else if(stage==4u) {
        /* Fast binary shared-memory bootstrap (SL-35): read gzipped ELF directly from staged POOL buffer. */
        uint64_t skip_pages=(uint64_t)(uintptr_t)s->stage_buf/4096u;
        uint64_t page_count=((uint64_t)s->stage_bytes+4095u)/4096u;
        p=append(p,"(umask 077; mkdir ");p=append(p,directory);
        p=append(p,") && cd ");p=append(p,directory);
        p=append(p," && dd if=/dev/oscom_memhelper bs=4096 skip=");p=dec_u64(p,skip_pages);
        p=append(p," count=");p=dec_u64(p,page_count);
        p=append(p," 2>/dev/null | head -c ");p=dec_u64(p,s->stage_bytes);
        p=append(p," | gzip -dc > agent && chmod 700 agent && ./agent ");p=hex(p,(uintptr_t)shared_load(s),16);
        *p++=' ';p=hex(p,s->nonce,16);p=append(p," ");p=append(p,fx_native_linux_profile.bootstrap_token);
        p=append(p," </dev/null >/dev/null 2>&1 &");
    } else {
        /* No client-supplied directory; stage1 is append-only data and
         * stage2 just decodes. Both always run in the foreground. */
        p=append(p,"[ ! -L ");p=append(p,directory);p=append(p," ] && cd ");p=append(p,directory);
        p=append(p," && ");
        if(stage==1u) {
            p=append(p,"[ ! -L agent.b64 ] && printf '%s' '");
            memcpy(p,in,bytes);p+=bytes;p=append(p,"' >> agent.b64");
        } else if(stage==2u) p=append(p,"[ ! -L agent ] && (base64 -d agent.b64 | gzip -dc > agent)");
        else {
            p=append(p,"chmod 700 agent && ./agent ");p=hex(p,(uintptr_t)shared_load(s),16);
            *p++=' ';p=hex(p,s->nonce,16);p=append(p," ");p=append(p,fx_native_linux_profile.bootstrap_token);p=append(p," </dev/null >/dev/null 2>&1 &");
        }
    }
    p=append(p,"\n}; r=$?; printf \"FXB");p=hex(p,s->nonce,16);p=hex(p,serial,8);
    p=append(p,"=%d\\n\" \"$r\"");
    return (uint32_t)(p-out);
}
static int take(FxLinuxBridge *s) {
    uint32_t expected=0;
    return atomic_compare_exchange_strong_explicit(&s->log_lock,&expected,1u,memory_order_acquire,memory_order_relaxed);
}
static void give(FxLinuxBridge *s) { atomic_store_explicit(&s->log_lock,0u,memory_order_release); }
#if defined(__aarch64__)
static uintptr_t dcache_line(void) {
    uint64_t ctr=0u;
    __asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
    uintptr_t line=(uintptr_t)4u<<((ctr>>16u)&15u);
    return line?line:64u;
}
/* Probe PAR_EL1 across every 4 KiB page covering [start, start + n - 1].
 * Skip D-cache invalidation only when every page translates cleanly as Device
 * ((attr & 0xf0) == 0x00) or Normal Inner+Outer Non-Cacheable (attr == 0x44). */
static int range_non_cacheable(uintptr_t start,uint32_t n) {
    if(!n || start>UINTPTR_MAX-(uintptr_t)(n-1u))return 0;
    uintptr_t first=start&~(uintptr_t)4095u;
    uintptr_t last=(start+(uintptr_t)(n-1u))&~(uintptr_t)4095u;
    for(uintptr_t page=first;;page+=4096u) {
        uint64_t par=fx_translation_probe((uint64_t)page,FX_TRANSLATE_EL1_READ);
        if(par&1u)return 0;
        uint8_t attr=(uint8_t)(par>>56u);
        if((attr&0xf0u)!=0x00u && attr!=0x44u)return 0;
        if(page==last)break;
    }
    return 1;
}
#endif
static void clean(uint8_t *p,uint32_t n) {
#if defined(__aarch64__)
    uintptr_t line=dcache_line();
    for(uintptr_t at=(uintptr_t)p&~(line-1u);at<(uintptr_t)p+n;at+=line)
        __asm__ volatile("dc cvac, %0"::"r"(at):"memory");
    __asm__ volatile("dsb sy":::"memory");
#else
    (void)p;(void)n;
#endif
}
static void invalidate(uint8_t *p,uint32_t n) {
#if defined(__aarch64__)
    uintptr_t line=dcache_line();
    for(uintptr_t at=(uintptr_t)p&~(line-1u);at<(uintptr_t)p+n;at+=line)
        __asm__ volatile("dc ivac, %0"::"r"(at):"memory");
    __asm__ volatile("dsb sy":::"memory");
#else
    (void)p;(void)n;
#endif
}
static void read_invalidate(uint8_t *p,uint32_t n) {
#if defined(__aarch64__)
    if(!n)return;
    if(range_non_cacheable((uintptr_t)p,n)) {
        __asm__ volatile("dsb sy":::"memory");
        return;
    }
    uintptr_t line=dcache_line();
    uintptr_t start=(uintptr_t)p,end=start+n;
    /* Stock OSCOM POOL across all 5 EXPEED 7 ROMs is 4 KiB-aligned/sized, has
     * 0 in-band allocator header bytes, pads every RTOS allocation to 64 B with
     * explicit clean(), and LaMainApp's 96 B RX ring stride shares 64 B lines
     * only with adjacent RX slots written NC by Linux: always issue dc ivac
     * (never dc civac, which would write stale dirty RTOS cache bytes over NC
     * DRAM on odd (offset & 63) == 32 or >= 64 B RX slots). */
    for(uintptr_t at=start&~(line-1u);at<end;at+=line)
        __asm__ volatile("dc ivac, %0"::"r"(at):"memory");
    __asm__ volatile("dsb sy":::"memory");
#else
    (void)p;(void)n;
#endif
}
/* Copy at most 96 bytes from stock OSCOM RX POOL line-by-line, stopping at the
 * first NUL so aligned <64 B fragments (<32 B on odd 32 B-offset ring slots)
 * never unnecessarily invalidate the trailing cache line. */
static uint32_t copy_rx_text(const uint8_t *text,uint8_t rx_buf[96]) {
#if defined(__aarch64__)
    uintptr_t line=dcache_line();
#else
    uintptr_t line=64u;
#endif
    uint32_t done=0u;
    while(done<96u) {
        uintptr_t cur=(uintptr_t)text+done;
        uintptr_t to_boundary=line-(cur&(line-1u));
        uint32_t step=96u-done;
        if((uintptr_t)step>to_boundary)step=(uint32_t)to_boundary;
        read_invalidate((uint8_t *)cur,step);
        for(uint32_t j=0u;j<step;++j) {
            uint8_t b=text[done+j];
            rx_buf[done+j]=b;
            if(!b)return done+j;
        }
        done+=step;
    }
    return done;
}
static uint32_t receive(uint32_t opcode,const uint8_t *payload) {
    FxLinuxBridge *s=linux_state();
    FxTransferClaim released={0};
    /* Original dispatch masks the low 16 bits. Op2 completes a command; op4
     * frees its packet. Claim before forwarding so an immediate allocator
     * reuse cannot retire the next generation's charge. No metadata allocation
     * or native wait takes place on the receiver path. */
    uint32_t op16=opcode&0xffffu;
    if(s && op16==fx_native_linux_profile.release_opcode) {
        uint32_t offset=fx_ptp_get32(payload);
        if((offset || fx_native_linux_profile.release_zero_offset) && offset<=POOL_BYTES-64u)
            released=fx_transfers_claim(&s->transfers,(uintptr_t)(POOL+offset));
    }
    if(s && op16==1u && (atomic_load_explicit(&s->command_running,memory_order_acquire)&1u)) {
        uint32_t offset=fx_ptp_get32(payload);
        if(offset<=POOL_BYTES-96u && take(s)) {
            const uint8_t *text=(const uint8_t *)(uintptr_t)(POOL+offset);
            _Alignas(64) uint8_t rx_buf[96];
            uint32_t len=copy_rx_text(text,rx_buf);
            /* LaMainApp prefixes EACH 88-byte fragment, including fragments
             * that split our marker. Strip only that per-packet prefix. */
            uint32_t first=(len>=7u && memcmp(rx_buf,"[Linux]",7u)==0)?7u:0u;
            for(uint32_t i=first;i<len;++i)s->log[(s->log_end++)%FX_USB_LOG]=rx_buf[i];
            give(s);
        } else atomic_fetch_add_explicit(&s->dropped,1u,memory_order_relaxed);
    }
    if(s && op16==2u) {
        atomic_fetch_add_explicit(&s->command_completions,1u,memory_order_relaxed);
        atomic_fetch_and_explicit(&s->command_running,~1u,memory_order_release);
    }
    uint32_t result=fx_native_linux_profile.receive(opcode,payload);
    if(s)fx_transfers_complete(&s->transfers,&released);
    return result;
}
static int install(FxLinuxBridge *s) {
    if(!*fx_native_linux_profile.ready ||
       *fx_native_linux_profile.pool_address!=POOL ||
       *fx_native_linux_profile.pool_size!=POOL_BYTES)return 0;
    _Atomic uintptr_t *callback=fx_native_linux_profile.callback;
    uintptr_t expected=(uintptr_t)fx_native_linux_profile.receive;
    if(!atomic_compare_exchange_strong_explicit(callback,&expected,(uintptr_t)receive,
            memory_order_acq_rel,memory_order_acquire) && expected!=(uintptr_t)receive)return 0;
    s->hooked=1u;return 1;
}
/* The stock send wrapper retries forever. Try its native recursive spinlock
 * once, enqueue once with wait=0, then notify while the lock is still owned.
 * Nested original queue calls cannot wait on another core in this window. */
static int send_command(const uint8_t *command,uint32_t bytes) {
    uintptr_t queue=*fx_native_linux_profile.queue;
    if(!fx_native_ram_contains((const void *)queue,16u,1u))return 0;
    uintptr_t block=*(volatile uintptr_t *)(queue+8u);
    if(block<POOL || block>=fx_native_linux_profile.queue_block_end)return 0;
    void *lock=(void *)(block+0x30u);
    /* Round TX packet allocation to a 64 B cache-line multiple to minimize
     * false sharing with adjacent RX DMA lines; true isolation still depends
     * on the native POOL allocator's base alignment (unverified on host). */
    uint32_t raw_len=bytes+4u,alloc_len=(raw_len+63u)&~63u;
    uint8_t *input=fx_native_linux_profile.allocate(alloc_len);
    if(!input)return 0;
    FxLinuxBridge *s=linux_state();
    FxTransferClaim owned=fx_transfers_begin(s?&s->transfers:0,(uintptr_t)input,alloc_len);
    memcpy(input,"sh ",3u);memcpy(input+3u,command,bytes);input[bytes+3u]=0;
    if(alloc_len>raw_len)memset(input+raw_len,0,alloc_len-raw_len);
    int32_t offset=fx_native_linux_profile.offset(input);
    if(offset<0 || fx_native_linux_profile.try_lock(lock)!=0) {
        fx_native_linux_profile.release(input);if(s)fx_transfers_cancel(&s->transfers,&owned);return 0;
    }
    uint8_t message[36];memset(message,0,sizeof(message));
    /* No reply requested: sequence is not entered in the native wait queue. */
    message[6]=3u;fx_ptp_put32(message+8,(uint32_t)offset);clean(input,alloc_len);
    int32_t result=fx_native_linux_profile.enqueue(queue,message,0u);
    int32_t nrc=(result==0)?fx_native_linux_profile.notify(queue):0;
    (void)fx_native_linux_profile.unlock(lock);
    if(result!=0){fx_native_linux_profile.release(input);if(s)fx_transfers_cancel(&s->transfers,&owned);return 0;}
    /* Once queued, LaMainApp owns input and frees it through original op4;
     * if notify fails (-1), the command remains queued so launch_possible must stay latched. */
    return nrc==0?1:-1;
}
static uint32_t dispatch_command(FxLinuxBridge *s,const uint8_t *in,uint32_t bytes,uint32_t may_launch) {
    uint32_t previous=atomic_load_explicit(&s->launch_possible,memory_order_seq_cst);
    if(may_launch)atomic_store_explicit(&s->launch_possible,1u,memory_order_seq_cst);
    int sent=send_command(in,bytes);
    if(sent<=0) {
        if(sent==0)atomic_store_explicit(&s->launch_possible,previous,memory_order_seq_cst);
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_BUSY;
    }
    return FX_PTP_OK;
}
static void reclaim_stage_if_quiesced(FxLinuxBridge *s);
void fx_linux_tick(uint64_t session,uint32_t generation,int enabled) {
    FxLinuxBridge *s=linux_state();if(!s)return;
    uint8_t *sh=shared_load(s);
    uint32_t cur_gen=__atomic_load_n(&s->generation,__ATOMIC_ACQUIRE);
    uint64_t cur_sess=__atomic_load_n(&s->session,__ATOMIC_ACQUIRE);
    if(sh && (!enabled || cur_gen!=generation || cur_sess!=session)) {
        atomic_store_explicit((_Atomic uint32_t *)(sh+72),1u,memory_order_seq_cst);
        clean(sh+64,64u);
    }
    if(sh && atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_acquire))
        reclaim_stage_if_quiesced(s);
    if(!enabled)return;
    if(!sh){
        __atomic_store_n(&s->generation,generation,__ATOMIC_RELEASE);
        __atomic_store_n(&s->session,session,__ATOMIC_RELEASE);
        return;
    }
    if(cur_gen!=generation || cur_sess!=session)return;
    uint64_t hb=__atomic_add_fetch(&s->heartbeat,1u,__ATOMIC_RELAXED);
    atomic_store_explicit((_Atomic uint64_t *)(sh+64),hb,memory_order_release);
    clean(sh+64,64u);
}
static int agent_quiesced(FxLinuxBridge *s) {
    uint8_t *sh=shared_load(s);
    if(!sh)return 1;
    invalidate(sh+FX_LINUX_STATUS_OFF,64u);
    uint32_t agent=atomic_load_explicit((_Atomic uint32_t *)(sh+FX_LINUX_STATUS_OFF+32u),memory_order_acquire);
    return agent==2u || (agent==0u && !atomic_load_explicit(&s->launch_possible,memory_order_seq_cst));
}
static void release_stage_locked(FxLinuxBridge *s) {
    uint8_t *raw=__atomic_load_n(&s->stage_raw,__ATOMIC_ACQUIRE);
    if(!raw)return;
    uint32_t old_span=((s->stage_cap+4095u)&~4095u)+4096u;
    fx_native_linux_profile.release(raw);
    fx_allocation_observe(s->observer,old_span,FX_ALLOC_FREE_PUBLISHED);
    __atomic_store_n(&s->stage_raw,0,__ATOMIC_SEQ_CST);
    s->stage_buf=0;s->stage_cap=0u;s->stage_bytes=0u;
}
static void reclaim_stage_if_quiesced(FxLinuxBridge *s) {
    if(!__atomic_load_n(&s->stage_raw,__ATOMIC_SEQ_CST))return;
    uint32_t zero=0u;
    if(!atomic_compare_exchange_strong_explicit(&s->command_running,&zero,2u,
            memory_order_seq_cst,memory_order_seq_cst))return;
    if(agent_quiesced(s))release_stage_locked(s);
    atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
}
void fx_linux_revoke(void) {
    fx_rtos_revoke();
    FxLinuxBridge *s=linux_state();if(!s)return;
    uint8_t *sh=shared_load(s);
    if(sh) {
        atomic_store_explicit((_Atomic uint32_t *)(sh+72),1u,memory_order_seq_cst);
        clean(sh+64,64u);
    }
    reclaim_stage_if_quiesced(s);
}
uint32_t fx_linux_ready(void) {
    FxLinuxBridge *s=linux_state();if(!s)return 0;
    uint8_t *sh=shared_load(s);if(!sh)return 0;
    invalidate(sh+FX_LINUX_STATUS_OFF,64u);
    return atomic_load_explicit((_Atomic uint32_t *)(sh+FX_LINUX_STATUS_OFF+32u),memory_order_acquire)==1u &&
        atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_acquire)==0u;
}
static void write_shared_header(uint8_t *sh,uint64_t nonce,int is_reinit) {
    if(is_reinit) {
        /* Preserve immutable header bytes [0..7]/[16..31] and never non-atomically
         * overwrite concurrent atomic words at +64 (heartbeat), +72 (revoke), or
         * +FX_LINUX_STATUS_OFF+32 (agent state). */
        memset(sh+32u,0,32u);
        memset(sh+76u,0,(FX_LINUX_STATUS_OFF+32u)-76u);
        atomic_store_explicit((_Atomic uint32_t *)(sh+FX_LINUX_STATUS_OFF+32u),0u,memory_order_release);
        memset(sh+FX_LINUX_STATUS_OFF+36u,0,SHARED-(FX_LINUX_STATUS_OFF+36u));
        fx_ptp_put64(sh+8,nonce);
    } else {
        memset(sh,0,SHARED);
        memcpy(sh,"FXL3",4u);fx_ptp_put32(sh+4,SHARED);
        fx_ptp_put64(sh+8,nonce);
        fx_ptp_put32(sh+16,FX_LINUX_REQ_OFF);
        fx_ptp_put32(sh+20,FX_LINUX_RES_OFF);
        fx_ptp_put32(sh+24,FX_LINUX_STATUS_OFF);
        fx_ptp_put32(sh+28,FX_LINUX_SLOT_CAP);
    }
    atomic_store_explicit((_Atomic uint64_t *)(sh+64),1u,memory_order_release);
}
static uint32_t linux_op_init(FxLinuxBridge *s,const uint8_t *in,uint32_t bytes,uint32_t *n) {
    if(bytes!=8u || !fx_ptp_get64(in))return FX_PTP_ARGUMENT;
    uint64_t nonce=fx_ptp_get64(in);
    if(!install(s))return FX_PTP_UNSUPPORTED;
    FxPtp *p=linux_ptp();
    if(!p || !atomic_load_explicit(&p->enabled,memory_order_seq_cst))return FX_PTP_CLOSED;
    uint32_t zero=0u;
    if(!atomic_compare_exchange_strong_explicit(&s->command_running,&zero,2u,
            memory_order_seq_cst,memory_order_seq_cst))return FX_PTP_BUSY;
    if(!atomic_load_explicit(&p->enabled,memory_order_seq_cst)) {
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_CLOSED;
    }
    uint32_t gen=atomic_load_explicit(&p->generation,memory_order_acquire);
    uint64_t sess=atomic_load_explicit(&p->backend_session,memory_order_acquire);
    uint8_t *sh=shared_load(s);
    if(sh) {
        invalidate(sh+FX_LINUX_STATUS_OFF,64u);
        if(s->nonce==nonce && !atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_acquire)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            *n=0;return FX_PTP_OK;
        }
        /* Never recycle memory while a former Linux process may map it. */
        if(!agent_quiesced(s)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            return FX_PTP_BUSY;
        }
        release_stage_locked(s);
        if(__atomic_load_n(&s->stage_raw,__ATOMIC_SEQ_CST)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            return FX_PTP_BUSY;
        }
        write_shared_header(sh,nonce,1);
        atomic_store_explicit(&s->launch_possible,0u,memory_order_seq_cst);
        s->nonce=nonce;s->sequence=0;
        __atomic_store_n(&s->heartbeat,1u,__ATOMIC_RELEASE);
        __atomic_store_n(&s->generation,gen,__ATOMIC_RELEASE);
        __atomic_store_n(&s->session,sess,__ATOMIC_RELEASE);
        atomic_store_explicit((_Atomic uint32_t *)(sh+72),0u,memory_order_seq_cst);
        if(!atomic_load_explicit(&p->enabled,memory_order_seq_cst) ||
           atomic_load_explicit(&p->generation,memory_order_seq_cst)!=gen) {
            atomic_store_explicit((_Atomic uint32_t *)(sh+72),1u,memory_order_seq_cst);
            clean(sh+64,64u);
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            return FX_PTP_CLOSED;
        }
        clean(sh,SHARED);
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        *n=0;return FX_PTP_OK;
    }
    /* A failed native span remains owned, but never gets replaced by
     * another allocation while its original ownership is uncertain. */
    if(s->allocation) {
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_INTEGRITY;
    }
    s->allocation=fx_native_linux_profile.allocate(SHARED+4096u);
    if(!s->allocation) {
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_BUSY;
    }
    fx_allocation_observe(s->observer,SHARED+4096u,FX_ALLOC_REQUESTED);
    fx_allocation_observe(s->observer,SHARED+4096u,FX_ALLOC_PUBLISHED);
    uintptr_t base=((uintptr_t)s->allocation+4095u)&~UINT64_C(4095);
    if(base<POOL || base>POOL+POOL_BYTES-SHARED) {
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_INTEGRITY;
    }
    uint8_t *fresh=(uint8_t *)base;
    write_shared_header(fresh,nonce,0);
    atomic_store_explicit(&s->launch_possible,0u,memory_order_seq_cst);
    s->nonce=nonce;s->sequence=0;
    __atomic_store_n(&s->heartbeat,1u,__ATOMIC_RELEASE);
    __atomic_store_n(&s->generation,gen,__ATOMIC_RELEASE);
    __atomic_store_n(&s->session,sess,__ATOMIC_RELEASE);
    clean(fresh,SHARED);
    /* Publish s->shared ONLY after full initialization & D-cache clean. */
    __atomic_store_n(&s->shared,fresh,__ATOMIC_RELEASE);
    if(!atomic_load_explicit(&p->enabled,memory_order_seq_cst) ||
       atomic_load_explicit(&p->generation,memory_order_seq_cst)!=gen) {
        atomic_store_explicit((_Atomic uint32_t *)(fresh+72),1u,memory_order_seq_cst);
        clean(fresh+64,64u);
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return FX_PTP_CLOSED;
    }
    atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
    *n=0;return FX_PTP_OK;
}
uint32_t fx_linux_request(const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *n) {
    FxLinuxBridge *s=linux_state();if(!s || bytes<4u)return FX_PTP_ARGUMENT;
    /* Note: *n is out-only (callers reuse it across commands; fx_ptp_poll provides >=1024 B). */
    *n=0u;
    uint32_t op=fx_ptp_get32(in);in+=4u;bytes-=4u;
    FxPtp *ptp_cur=linux_ptp();
    uint32_t max_payload=ptp_cur?fx_ptp_payload_limit(ptp_cur):FX_PTP_PAYLOAD;
    if(op==0u) {
        if(bytes)return FX_PTP_ARGUMENT;
        memset(out,0,48u);
        memcpy(out,"FXB1",4u);fx_ptp_put32(out+4,3u);fx_ptp_put32(out+8,s->hooked);
        fx_ptp_put32(out+12,fx_linux_ready());fx_ptp_put64(out+16,(uintptr_t)shared_load(s));
        fx_ptp_put64(out+24,s->nonce);fx_ptp_put32(out+32,atomic_load(&s->command_running));
        fx_ptp_put32(out+36,atomic_load(&s->command_completions));fx_ptp_put32(out+40,atomic_load(&s->dropped));
        fx_ptp_put32(out+44,s->sequence);*n=48u;return FX_PTP_OK;
    }
    if(op==1u) return linux_op_init(s,in,bytes,n);
    uint8_t *sh=shared_load(s);
    if(op==8u) { /* Fast binary shared-memory staging for Linux agent ELF (SL-35). */
        if(!s->hooked || !sh)return FX_PTP_CLOSED;
        if(bytes<4u)return FX_PTP_ARGUMENT;
        uint32_t sub=fx_ptp_get32(in);in+=4u;bytes-=4u;
        if(sub>2u)return FX_PTP_UNSUPPORTED;
        if((sub==0u && bytes!=4u) || (sub==1u && bytes<5u) || (sub==2u && bytes))return FX_PTP_ARGUMENT;
        /* Claim exclusive command_running state 2u (never log_lock) with seq_cst Dekker pair. */
        uint32_t zero=0u;
        if(!atomic_compare_exchange_strong_explicit(&s->command_running,&zero,2u,
                memory_order_seq_cst,memory_order_seq_cst))return FX_PTP_BUSY;
        if(atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_seq_cst)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            return FX_PTP_CLOSED;
        }
        if(!agent_quiesced(s)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
            return FX_PTP_BUSY;
        }
        uint32_t rc=FX_PTP_OK;
        if(sub==0u) {
            uint32_t total=fx_ptp_get32(in);
            uint32_t max_stage=POOL_BYTES/2u;
            if(max_stage>FX_LINUX_STAGE_MAX_BYTES)max_stage=FX_LINUX_STAGE_MAX_BYTES;
            if(!total || total>max_stage){rc=FX_PTP_ARGUMENT;goto stage_done;}
            uint8_t *old_raw=__atomic_load_n(&s->stage_raw,__ATOMIC_ACQUIRE);
            if(old_raw) {
                uint32_t old_span=((s->stage_cap+4095u)&~4095u)+4096u;
                fx_native_linux_profile.release(old_raw);
                fx_allocation_observe(s->observer,old_span,FX_ALLOC_FREE_PUBLISHED);
                __atomic_store_n(&s->stage_raw,0,__ATOMIC_SEQ_CST);
                s->stage_buf=0;s->stage_cap=0u;s->stage_bytes=0u;
            }
            uint32_t span=(total+4095u)&~4095u;
            uint8_t *raw=fx_native_linux_profile.allocate(span+4096u);
            if(!raw){rc=FX_PTP_BUSY;goto stage_done;}
            fx_allocation_observe(s->observer,span+4096u,FX_ALLOC_REQUESTED);
            uintptr_t base=((uintptr_t)raw+4095u)&~UINT64_C(4095);
            if(span>POOL_BYTES || base<POOL || base-POOL>POOL_BYTES-span) {
                fx_native_linux_profile.release(raw);
                fx_allocation_observe(s->observer,span+4096u,FX_ALLOC_FREE_PENDING);
                rc=FX_PTP_INTEGRITY;goto stage_done;
            }
            fx_allocation_observe(s->observer,span+4096u,FX_ALLOC_PUBLISHED);
            memset((void *)base,0,span);clean((uint8_t *)base,span);
            __atomic_store_n(&s->stage_raw,raw,__ATOMIC_SEQ_CST);
            s->stage_buf=(uint8_t *)base;s->stage_cap=total;s->stage_bytes=0u;
            fx_ptp_put64(out,(uint64_t)base);fx_ptp_put32(out+8u,total);*n=12u;
        } else if(sub==1u) {
            if(!s->stage_buf){rc=FX_PTP_ARGUMENT;goto stage_done;}
            uint32_t off=fx_ptp_get32(in);in+=4u;bytes-=4u;
            if(off>s->stage_bytes || off>s->stage_cap || bytes>s->stage_cap-off){rc=FX_PTP_ARGUMENT;goto stage_done;}
            memcpy(s->stage_buf+off,in,bytes);
            clean(s->stage_buf+off,bytes);
            if(off+bytes>s->stage_bytes)s->stage_bytes=off+bytes;
            fx_ptp_put32(out,s->stage_bytes);*n=4u;
        } else {
            if(!s->stage_buf || s->stage_bytes!=s->stage_cap){rc=FX_PTP_ARGUMENT;goto stage_done;}
            uint32_t crc=stage_crc32(s->stage_buf,s->stage_bytes);
            fx_ptp_put64(out,(uint64_t)(uintptr_t)s->stage_buf);
            fx_ptp_put32(out+8u,s->stage_bytes);fx_ptp_put32(out+12u,crc);*n=16u;
        }
    stage_done:
        atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);
        return rc;
    }
    if(op==2u || op==7u) { /* Original sh queue, raw or typed bootstrap. */
        if(!s->hooked || !sh)return FX_PTP_CLOSED;
        uint32_t zero=0u;
        if(!atomic_compare_exchange_strong_explicit(&s->command_running,&zero,1u,
                memory_order_seq_cst,memory_order_seq_cst))return FX_PTP_BUSY;
        if(atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_seq_cst)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);return FX_PTP_CLOSED;
        }
        char command[1024];
        uint32_t stage_id=(op==7u && bytes>=4u)?fx_ptp_get32(in):0u;
        /* Unconstrained raw shell (op==2) may map s->shared or stage_raw via
         * arbitrary quoting/variables/indirection; latch launch_possible
         * unconditionally (fail-closed) instead of relying on substring checks. */
        uint32_t may_launch=(op==7u)
            ?(uint32_t)(stage_id==3u || stage_id==4u)
            :1u;
        if(op==7u) {
            if(atomic_load_explicit(&s->launch_possible,memory_order_seq_cst)) {
                atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);return FX_PTP_CLOSED;
            }
            bytes=bootstrap(s,in,bytes,command);in=(const uint8_t *)command;
        }
        if(!bytes || bytes>1000u || (op==2u && bytes>900u)) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);return FX_PTP_ARGUMENT;
        }
        for(uint32_t i=0;i<bytes;++i)if(!in[i]) {
            atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);return FX_PTP_ARGUMENT;
        }
        if(!take(s)){atomic_store_explicit(&s->command_running,0u,memory_order_seq_cst);return FX_PTP_BUSY;}
        s->log_end=0;atomic_store(&s->dropped,0u);give(s);
        uint32_t drc=dispatch_command(s,in,bytes,may_launch);
        if(drc!=FX_PTP_OK)return drc;
        *n=0;return FX_PTP_OK;
    }
    if(op==3u) {
        if(bytes!=8u)return FX_PTP_ARGUMENT;
        if(!take(s))return FX_PTP_BUSY;
        uint64_t offset=fx_ptp_get64(in),base=s->log_end>FX_USB_LOG?s->log_end-FX_USB_LOG:0;
        if(offset<base || offset>s->log_end){give(s);return FX_PTP_STALE;}
        uint32_t log_cap=max_payload>32u?max_payload-32u:992u;
        uint32_t count=(uint32_t)(s->log_end-offset);if(count>log_cap)count=log_cap;
        fx_ptp_put64(out,base);fx_ptp_put64(out+8,s->log_end);fx_ptp_put32(out+16,atomic_load(&s->command_running)&1u);
        fx_ptp_put32(out+20,atomic_load(&s->dropped));fx_ptp_put32(out+24,count);
        for(uint32_t i=0;i<count;++i)out[32u+i]=s->log[(offset+i)%FX_USB_LOG];
        give(s);*n=32u+count;return FX_PTP_OK;
    }
    if(op==4u) {
        uint32_t req_cap=max_payload>4u?max_payload-4u:1020u;
        if(req_cap>FX_LINUX_SLOT_CAP)req_cap=FX_LINUX_SLOT_CAP;
        if(bytes<4u || bytes>req_cap || !fx_linux_ready())return FX_PTP_CLOSED;
        invalidate(sh+FX_LINUX_RES_OFF,64u);
        if(atomic_load((_Atomic uint32_t *)(sh+FX_LINUX_RES_OFF))!=s->sequence)return FX_PTP_BUSY;
        if(s->sequence==UINT32_MAX)return FX_PTP_CLOSED;
        memcpy(sh+FX_LINUX_REQ_OFF+8u,in,bytes);
        fx_ptp_put32(sh+FX_LINUX_REQ_OFF+4u,bytes);
        clean(sh+FX_LINUX_REQ_OFF,8u+bytes);
        atomic_store_explicit((_Atomic uint32_t *)(sh+FX_LINUX_REQ_OFF),++s->sequence,memory_order_release);
        clean(sh+FX_LINUX_REQ_OFF,64u);fx_ptp_put32(out,s->sequence);*n=4u;return FX_PTP_OK;
    }
    if(op==5u) {
        if(bytes!=4u || !sh || fx_ptp_get32(in)!=s->sequence || !s->sequence)return FX_PTP_STALE;
        /* Invalidate only the 64B header line first; invalidate the remaining
         * payload lines ONLY after observing matching sequence so speculative
         * pre-publication cache fills cannot leak stale payload bytes. */
        invalidate(sh+FX_LINUX_RES_OFF,64u);
        if(atomic_load_explicit((_Atomic uint32_t *)(sh+FX_LINUX_RES_OFF),memory_order_acquire)!=s->sequence)return FX_PTP_BUSY;
        uint32_t res_cap=max_payload<FX_LINUX_SLOT_CAP?max_payload:FX_LINUX_SLOT_CAP;
        uint32_t length=fx_ptp_get32(sh+FX_LINUX_RES_OFF+4u);if(length<8u || length>res_cap)return FX_PTP_INTEGRITY;
        if(length>56u)invalidate(sh+FX_LINUX_RES_OFF+64u,length-56u);
        memcpy(out,sh+FX_LINUX_RES_OFF+8u,length);*n=length;return FX_PTP_OK;
    }
    if(op==6u) {
        if(bytes)return FX_PTP_ARGUMENT;
        if(sh){
            atomic_store_explicit((_Atomic uint32_t *)(sh+72),1u,memory_order_seq_cst);
            clean(sh+64,64u);
            reclaim_stage_if_quiesced(s);
        }
        *n=0;return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

int fx_linux_quiesced(void) {
    FxLinuxBridge *s=linux_state();if(!s)return 1;
    if(atomic_load_explicit(&s->command_running,memory_order_seq_cst))return 0;
    uint8_t *raw=__atomic_load_n(&s->stage_raw,__ATOMIC_SEQ_CST);
    uint8_t *sh=shared_load(s);
    if(!sh)return raw==0 && !atomic_load_explicit(&s->command_running,memory_order_seq_cst);
    if(atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_seq_cst) && raw)return 0;
    int q=agent_quiesced(s);
    if(atomic_load_explicit(&s->command_running,memory_order_seq_cst))return 0;
    if(__atomic_load_n(&s->stage_raw,__ATOMIC_SEQ_CST) &&
       atomic_load_explicit((_Atomic uint32_t *)(sh+72),memory_order_seq_cst))return 0;
    return q;
}
