#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "fenestra_platform.h"

uint32_t fx_ptp_get32(const uint8_t *p) {
    return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;
}
uint64_t fx_ptp_get64(const uint8_t *p) { return fx_ptp_get32(p)|(uint64_t)fx_ptp_get32(p+4)<<32; }
void fx_ptp_put32(uint8_t *p,uint32_t n) {
    for(uint32_t i=0;i<4u;++i) p[i]=(uint8_t)(n>>(8u*i));
}
void fx_ptp_put64(uint8_t *p,uint64_t n) { fx_ptp_put32(p,(uint32_t)n);fx_ptp_put32(p+4,(uint32_t)(n>>32)); }
uint32_t fx_ptp_crc(const uint8_t *p,uint32_t bytes) {
    uint32_t c=UINT32_MAX;
    for(uint32_t i=0;i<bytes;++i) {
        c^=i>=28u && i<32u?0u:p[i];
        for(uint32_t b=0;b<8u;++b) c=(c>>1)^((0u-(c&1u))&0xedb88320u);
    }
    return ~c;
}
static int lock(FxPtp *p) {
    uint32_t expected=0;
    return p && atomic_compare_exchange_strong_explicit(&p->locked,&expected,1u,
        memory_order_acquire,memory_order_relaxed);
}
static void unlock(FxPtp *p) { atomic_store_explicit(&p->locked,0u,memory_order_release); }
static uint32_t payload_limit(const FxPtp *p) {
    if(!p)return FX_PTP_PAYLOAD;
    uint32_t ext=atomic_load_explicit(&p->ext_payload,memory_order_acquire);
    return (ext>=FX_PTP_PAYLOAD && ext<=FX_PTP_MAX_PAYLOAD &&
            p->ext_request && p->ext_response && p->ext_completion) ? ext : FX_PTP_PAYLOAD;
}
static uint32_t frame_limit(const FxPtp *p) { return FX_PTP_HEADER + payload_limit(p); }
static uint8_t *req_buf(FxPtp *p) {
    return atomic_load_explicit(&p->ext_payload,memory_order_acquire) && p->ext_request ? p->ext_request : p->request;
}
static uint8_t *resp_buf(FxPtp *p) {
    return atomic_load_explicit(&p->ext_payload,memory_order_acquire) && p->ext_response ? p->ext_response : p->response;
}
static uint8_t *comp_buf(FxPtp *p) {
    return atomic_load_explicit(&p->ext_payload,memory_order_acquire) && p->ext_completion ? p->ext_completion : p->completion;
}
uint32_t fx_ptp_payload_limit(const FxPtp *p) {
    if(!p)return FX_PTP_PAYLOAD;
    uint32_t ext=atomic_load_explicit(&p->ext_payload,memory_order_acquire);
    return (ext>=FX_PTP_PAYLOAD && ext<=FX_PTP_MAX_PAYLOAD) ? ext : FX_PTP_PAYLOAD;
}
static int ranges_overlap(const void *a,const void *b,uint32_t bytes) {
    uintptr_t pa=(uintptr_t)a,pb=(uintptr_t)b;
    if(pa>UINTPTR_MAX-bytes || pb>UINTPTR_MAX-bytes)return 1;
    return !(pa+bytes<=pb || pb+bytes<=pa);
}
static void reset(FxPtp *p,uint32_t generation);
static uint32_t publish(FxPtp *p);

uint32_t fx_ptp_attach_buffers(FxPtp *p,uint8_t *request_buf,uint8_t *response_buf,
                               uint8_t *completion_buf,uint32_t payload_bytes) {
    if(!p || !request_buf || !response_buf || !completion_buf ||
       payload_bytes<FX_PTP_PAYLOAD || payload_bytes>FX_PTP_MAX_PAYLOAD || (payload_bytes&63u))
        return FX_PTP_ARGUMENT;
    uint32_t fl=FX_PTP_HEADER+payload_bytes;
    if(ranges_overlap(request_buf,response_buf,fl) ||
       ranges_overlap(request_buf,completion_buf,fl) ||
       ranges_overlap(response_buf,completion_buf,fl))
        return FX_PTP_ARGUMENT;
    /* Pre-zero unattached caller buffers outside p->locked to avoid ms-scale lock holds on 256 KiB slabs. */
    memset(request_buf,0,fl);
    memset(response_buf,0,fl);
    memset(completion_buf,0,fl);
    if(!lock(p)) return FX_PTP_BUSY;
    uint32_t g=atomic_load_explicit(&p->generation,memory_order_acquire);
    if(atomic_load_explicit(&p->completed,memory_order_acquire) &&
       (p->completion_generation!=g || !atomic_load_explicit(&p->enabled,memory_order_acquire))) {
        (void)publish(p);
    }
    if(g!=p->observed_generation && p->job!=FX_PTP_RUNNING &&
       !atomic_load_explicit(&p->completed,memory_order_acquire)) {
        reset(p,g);
    }
    if(atomic_load_explicit(&p->ext_payload,memory_order_acquire)!=0u ||
       p->ext_request || p->ext_response || p->ext_completion ||
       p->job==FX_PTP_QUEUED || p->job==FX_PTP_RUNNING || p->job==FX_PTP_DONE ||
       atomic_load_explicit(&p->completed,memory_order_acquire)) {
        unlock(p);return FX_PTP_BUSY;
    }
    p->ext_request=request_buf;p->ext_response=response_buf;p->ext_completion=completion_buf;
    atomic_store_explicit(&p->ext_payload,payload_bytes,memory_order_release);
    unlock(p);return FX_PTP_OK;
}
uint32_t fx_ptp_detach_buffers(FxPtp *p,uint8_t **request_out,uint8_t **response_out,
                               uint8_t **completion_out) {
    if(request_out)*request_out=0;
    if(response_out)*response_out=0;
    if(completion_out)*completion_out=0;
    if(!p)return FX_PTP_ARGUMENT;
    if(!lock(p))return FX_PTP_BUSY;
    if(atomic_load_explicit(&p->enabled,memory_order_acquire)) {
        unlock(p);return FX_PTP_BUSY;
    }
    if(atomic_load_explicit(&p->completed,memory_order_acquire))
        (void)publish(p);
    uint32_t g=atomic_load_explicit(&p->generation,memory_order_acquire);
    if(g!=p->observed_generation && p->job!=FX_PTP_RUNNING)
        reset(p,g);
    if(p->job==FX_PTP_QUEUED || p->job==FX_PTP_RUNNING || p->job==FX_PTP_DONE ||
       atomic_load_explicit(&p->completed,memory_order_acquire)) {
        unlock(p);return FX_PTP_BUSY;
    }
    uint32_t cur=atomic_load_explicit(&p->ext_payload,memory_order_acquire);
    uint8_t *req=p->ext_request,*resp=p->ext_response,*comp=p->ext_completion;
    atomic_store_explicit(&p->ext_payload,0u,memory_order_release);
    p->ext_request=0;p->ext_response=0;p->ext_completion=0;
    unlock(p);
    /* Scrub detached buffers outside p->locked before returning ownership to caller. */
    if(cur && req && resp && comp) {
        uint32_t fl=FX_PTP_HEADER+cur;
        memset(req,0,fl);memset(resp,0,fl);memset(comp,0,fl);
    }
    if(request_out)*request_out=req;
    if(response_out)*response_out=resp;
    if(completion_out)*completion_out=comp;
    return FX_PTP_OK;
}
/* Call only after the worker relinquishes RUNNING storage. */
static void clear_buffers(FxPtp *p) {
    uint32_t fl=frame_limit(p);
    uint32_t rb=p->request_bytes,sb=p->response_bytes,cb=p->completion_bytes;
    p->request_bytes=p->response_bytes=p->completion_bytes=0;
    if(rb)memset(req_buf(p),0,rb<=fl?rb:fl);
    if(sb)memset(resp_buf(p),0,sb<=fl?sb:fl);
    if(cb)memset(comp_buf(p),0,cb<=fl?cb:fl);
    atomic_store_explicit(&p->completed,0u,memory_order_release);
}
static void reset(FxPtp *p,uint32_t generation) {
    p->observed_generation=generation;p->session=0;p->request_id=0;
    p->job=FX_PTP_IDLE;p->cancel_requested=0u;clear_buffers(p);
}
static uint32_t sync_gate(FxPtp *p) {
    uint32_t g=atomic_load_explicit(&p->generation,memory_order_acquire);
    /* A running backend owns its copied request. Do not reuse that slot until
     * it returns; in particular a reconnect cannot race a second execution. */
    if(g!=p->observed_generation) {
        if(p->job==FX_PTP_RUNNING) return FX_PTP_BUSY;
        reset(p,g);
    }
    return atomic_load_explicit(&p->enabled,memory_order_acquire) && g!=UINT32_MAX?
        FX_PTP_OK:FX_PTP_CLOSED;
}
void fx_ptp_init_target(FxPtp *p,const FxPtpIdentity *identity) {
    memset(p,0,sizeof(*p));atomic_init(&p->enabled,0u);
    atomic_init(&p->generation,1u);atomic_init(&p->locked,0u);atomic_init(&p->completed,0u);
    p->observed_generation=1u;
    atomic_init(&p->backend_session,0u);
    atomic_init(&p->ext_payload,0u);
    p->identity=identity;
}
void fx_ptp_init(FxPtp *p) {fx_ptp_init_target(p,0);}
static void string(uint8_t *out,const char *text,uint32_t bytes) {
    if(text)for(uint32_t i=0;i+1u<bytes && text[i];++i)out[i]=(uint8_t)text[i];
}
uint32_t fx_ptp_identity(const FxPtp *p,const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *count) {
    (void)in;
    if(!p || !out || !count)return FX_PTP_ARGUMENT;
    uint32_t capacity=*count;*count=0;
    if(bytes)return FX_PTP_ARGUMENT;
    const FxPtpIdentity *id=p->identity;
    if(!id || !(id->capabilities&(1u<<(FX_PTP_IDENTITY-1u))) ||
       !id->model || !id->revision || !id->application || !id->module_target || !id->build)return FX_PTP_UNSUPPORTED;
    if(capacity<FX_PTP_IDENTITY_BYTES)return FX_PTP_ARGUMENT;
    memset(out,0,FX_PTP_IDENTITY_BYTES);memcpy(out,"FXI1",4u);
    fx_ptp_put32(out+4,1u);fx_ptp_put32(out+8,FX_PTP_IDENTITY_BYTES);
    fx_ptp_put32(out+12,FX_PTP_VERSION);fx_ptp_put32(out+16,FX_SERVICE_ABI);
    fx_ptp_put32(out+20,FX_PLATFORM_ABI);fx_ptp_put32(out+24,1u);
    fx_ptp_put32(out+28,id->capabilities);fx_ptp_put32(out+32,id->firmware);
    fx_ptp_put32(out+36,FX_ABI);fx_ptp_put32(out+40,id->flags);
    memcpy(out+64,id->application,32u);memcpy(out+96,id->module_target,32u);memcpy(out+128,id->build,32u);
    string(out+160,id->model,48u);string(out+208,id->revision,32u);
    *count=FX_PTP_IDENTITY_BYTES;return FX_PTP_OK;
}
void fx_ptp_disconnect(FxPtp *p) {
    if(!p) return;
    uint32_t old=atomic_load_explicit(&p->generation,memory_order_relaxed);
    while(old!=UINT32_MAX && !atomic_compare_exchange_weak_explicit(&p->generation,&old,old+1u,
        memory_order_acq_rel,memory_order_relaxed)) {}
    /* Clear queued/completed storage immediately when possible. A running
     * backend owns its copies and can publish only into the old generation. */
    if(lock(p)) {
        if(p->job!=FX_PTP_RUNNING)reset(p,atomic_load_explicit(&p->generation,memory_order_acquire));
        unlock(p);
    }
}
void fx_ptp_enable(FxPtp *p,int enable) {
    if(!p) return;
    atomic_store_explicit(&p->enabled,0u,memory_order_release);
    fx_ptp_disconnect(p);
    if(enable && atomic_load_explicit(&p->generation,memory_order_acquire)!=UINT32_MAX)
        atomic_store_explicit(&p->enabled,1u,memory_order_release);
}
uint32_t fx_ptp_hello(FxPtp *p,uint8_t out[64]) {
    if(!out) return FX_PTP_ARGUMENT;
    if(!lock(p)) return FX_PTP_BUSY;
    uint32_t r=sync_gate(p);
    if(r==FX_PTP_OK && (p->job==FX_PTP_QUEUED || p->job==FX_PTP_RUNNING)) r=FX_PTP_BUSY;
    if(r==FX_PTP_OK && p->session_sequence==UINT32_MAX) r=FX_PTP_CLOSED;
    if(r==FX_PTP_OK) {
        reset(p,p->observed_generation);
        p->session=((uint64_t)p->observed_generation<<32)|++p->session_sequence;
        atomic_store_explicit(&p->backend_session,p->session,memory_order_release);
        memset(out,0,64u);memcpy(out,"FXP2",4u);
        fx_ptp_put32(out+4,FX_PTP_VERSION);fx_ptp_put64(out+8,p->session);
        const FxPtpIdentity *id=p->identity;
        fx_ptp_put32(out+16,payload_limit(p));fx_ptp_put32(out+20,id?id->capabilities:0u);
        fx_ptp_put32(out+24,id?id->firmware:0u);fx_ptp_put32(out+28,1u); /* one retained job */
        /* A new handshake has no running Linux agent. Native RTOS RAM writes
         * and explicit Linux bootstrap are privileged debugging capabilities. */
        fx_ptp_put32(out+36,id?(id->flags&(1u|FX_PTP_FLAG_CONTROL)):0u);
        string(out+40,id?id->model:"Fenestra",24u);
    }
    unlock(p);return r;
}
uint32_t fx_ptp_submit(FxPtp *p,const uint8_t *in,uint32_t bytes) {
    if(!in || bytes<FX_PTP_HEADER || bytes>FX_PTP_MAX_FRAME || memcmp(in,"FXP2",4u) ||
       in[4]!=FX_PTP_VERSION || in[5] || fx_ptp_get32(in+20)!=bytes-FX_PTP_HEADER ||
       fx_ptp_get32(in+24)!=0u || !fx_ptp_get32(in+16)) return FX_PTP_ARGUMENT;
    if(fx_ptp_crc(in,bytes)!=fx_ptp_get32(in+28)) return FX_PTP_INTEGRITY;
    if(!lock(p)) return FX_PTP_BUSY;
    if(bytes>frame_limit(p)) { unlock(p); return FX_PTP_ARGUMENT; }
    uint32_t r=sync_gate(p),id=fx_ptp_get32(in+16);
    if(r==FX_PTP_OK && (!p->session || fx_ptp_get64(in+8)!=p->session)) r=FX_PTP_STALE;
    if(r==FX_PTP_OK && id==p->request_id) {
        r=p->job!=FX_PTP_CANCELLED && p->job!=FX_PTP_RELEASED &&
            bytes==p->request_bytes && !memcmp(in,req_buf(p),bytes)?FX_PTP_OK:FX_PTP_STALE;
    } else if(r==FX_PTP_OK) {
        if(id<p->request_id) r=FX_PTP_STALE;
        else if(p->job==FX_PTP_QUEUED || p->job==FX_PTP_RUNNING) r=FX_PTP_BUSY;
        else {
            uint32_t fl=frame_limit(p);
            uint32_t old_req=p->request_bytes<=fl?p->request_bytes:fl;
            uint32_t old_resp=p->response_bytes<=fl?p->response_bytes:fl;
            memcpy(req_buf(p),in,bytes);
            if(old_req>bytes) memset(req_buf(p)+bytes,0,old_req-bytes);
            if(old_resp) memset(resp_buf(p),0,old_resp);
            p->request_bytes=bytes;p->request_id=id;
            p->response_bytes=0;p->cancel_requested=0u;p->job=FX_PTP_QUEUED;
        }
    }
    if(r!=FX_PTP_OK && p->rejected!=UINT32_MAX) ++p->rejected;
    unlock(p);return r;
}
uint32_t fx_ptp_fetch(FxPtp *p,uint64_t session,uint32_t id,uint32_t offset,
                      uint8_t *out,uint32_t capacity,uint32_t *bytes) {
    if(bytes) *bytes=0;
    if(!out || !bytes || !capacity || capacity>FX_PTP_MAX_FRAME) return FX_PTP_ARGUMENT;
    if(!lock(p)) return FX_PTP_BUSY;
    if(capacity>frame_limit(p)) { unlock(p); return FX_PTP_ARGUMENT; }
    uint32_t r=sync_gate(p);
    if(r==FX_PTP_OK && (!session || session!=p->session || !id || id!=p->request_id)) r=FX_PTP_STALE;
    if(r==FX_PTP_OK && (p->job==FX_PTP_CANCELLED || p->job==FX_PTP_RELEASED))r=FX_PTP_STALE;
    if(r==FX_PTP_OK && p->job!=FX_PTP_DONE) r=FX_PTP_BUSY;
    if(r==FX_PTP_OK && offset>p->response_bytes) r=FX_PTP_ARGUMENT;
    if(r==FX_PTP_OK) {
        uint32_t n=p->response_bytes-offset;if(n>capacity) n=capacity;
        memcpy(out,resp_buf(p)+offset,n);*bytes=n;
    }
    unlock(p);return r;
}
/* Runs in the USB task, never behind a queued/running backend. Cancellation
 * prevents queued execution; for RUNNING it only discards the eventual result.
 * Tombstones retain request_id so a lost acknowledgement cannot replay work. */
uint32_t fx_ptp_control(FxPtp *p,uint64_t session,uint32_t id,uint32_t action,
                        uint8_t out[FX_PTP_CONTROL_BYTES]) {
    if(!out || action>FX_PTP_JOB_RELEASE)return FX_PTP_ARGUMENT;
    if(!lock(p))return FX_PTP_BUSY;
    uint32_t r=sync_gate(p);
    if(r==FX_PTP_OK && (!session || session!=p->session || !id || id!=p->request_id))r=FX_PTP_STALE;
    if(r==FX_PTP_OK && action==FX_PTP_JOB_CANCEL) {
        if(p->job!=FX_PTP_RELEASED) {
            p->cancel_requested=1u;
            if(p->job!=FX_PTP_RUNNING){clear_buffers(p);p->job=FX_PTP_CANCELLED;}
        }
    } else if(r==FX_PTP_OK && action==FX_PTP_JOB_RELEASE) {
        if(p->job==FX_PTP_RUNNING || p->job==FX_PTP_QUEUED)r=FX_PTP_BUSY;
        else {clear_buffers(p);p->job=FX_PTP_RELEASED;}
    }
    if(r==FX_PTP_OK) {
        memset(out,0,FX_PTP_CONTROL_BYTES);memcpy(out,"FXC1",4u);
        fx_ptp_put32(out+4,1u);fx_ptp_put32(out+8,id);fx_ptp_put32(out+12,p->job);
        fx_ptp_put32(out+16,p->cancel_requested);fx_ptp_put32(out+20,p->response_bytes);
        fx_ptp_put64(out+24,session);
    }
    unlock(p);return r;
}
static uint32_t publish(FxPtp *p) {
    uint32_t r=FX_PTP_OK;
    if(p->completion_generation!=atomic_load_explicit(&p->generation,memory_order_acquire) ||
       !atomic_load_explicit(&p->enabled,memory_order_acquire)) {
        if(p->discarded!=UINT32_MAX) ++p->discarded;
        reset(p,atomic_load_explicit(&p->generation,memory_order_acquire));
        r=FX_PTP_CLOSED;
    } else if(p->cancel_requested) {
        if(p->discarded!=UINT32_MAX)++p->discarded;
        clear_buffers(p);p->job=FX_PTP_CANCELLED;
    } else {
        uint32_t fl=frame_limit(p);
        uint32_t cb=p->completion_bytes<=fl?p->completion_bytes:fl;
        uint32_t old_resp=p->response_bytes<=fl?p->response_bytes:fl;
        memcpy(resp_buf(p),comp_buf(p),cb);
        if(old_resp>cb) memset(resp_buf(p)+cb,0,old_resp-cb);
        p->response_bytes=cb;p->job=FX_PTP_DONE;
        if(cb)memset(comp_buf(p),0,cb);
        p->completion_bytes=0u;
    }
    atomic_store_explicit(&p->completed,0u,memory_order_release);
    return r;
}
uint32_t fx_ptp_poll(FxPtp *p,FxPtpBackend backend,void *context) {
    if(!backend) return FX_PTP_ARGUMENT;
    if(!lock(p)) return FX_PTP_BUSY;
    if(atomic_load_explicit(&p->completed,memory_order_acquire)) {
        uint32_t result=publish(p);unlock(p);return result;
    }
    uint32_t r=sync_gate(p);
    if(r!=FX_PTP_OK || p->job!=FX_PTP_QUEUED) { unlock(p);return r; }
    uint32_t pl=payload_limit(p);
    uint32_t generation=p->observed_generation,bytes=p->request_bytes,n=pl;
    uint8_t stack_in[FX_PTP_FRAME],stack_out[FX_PTP_FRAME];
    const uint8_t *input;
    uint8_t *output;
    int using_ext=0;
    if(atomic_load_explicit(&p->ext_payload,memory_order_acquire) &&
       p->ext_request && p->ext_response && p->ext_completion) {
        input=p->ext_request;
        output=p->ext_completion;
        using_ext=1;
    } else {
        memcpy(stack_in,p->request,bytes);
        input=stack_in;
        output=stack_out;
    }
    p->job=FX_PTP_RUNNING;
    if(p->executions!=UINT32_MAX) ++p->executions;
    unlock(p);
    if(!using_ext) memset(output,0,sizeof(stack_out));
    else memset(output,0,FX_PTP_HEADER);
    uint16_t op=(uint16_t)((uint16_t)input[6]|(uint16_t)((uint16_t)input[7]<<8));
    r=op==FX_PTP_IDENTITY?fx_ptp_identity(p,input+FX_PTP_HEADER,bytes-FX_PTP_HEADER,output+FX_PTP_HEADER,&n):
        backend(context,op,input+FX_PTP_HEADER,bytes-FX_PTP_HEADER,output+FX_PTP_HEADER,&n);
    if(n>pl) { r=FX_PTP_INTEGRITY;n=0; }
    if(r!=FX_PTP_OK) {
        if(using_ext) memset(output+FX_PTP_HEADER,0,pl);
        n=0;
    }
    memcpy(output,input,FX_PTP_HEADER);fx_ptp_put32(output+20,n);
    fx_ptp_put32(output+24,0x80000000u|r);
    fx_ptp_put32(output+28,fx_ptp_crc(output,FX_PTP_HEADER+n));
    /* Never spin: a preempted lower-priority USB owner must be able to run.
     * Completion survives contention and the next poll publishes it once. */
    if(!using_ext) memcpy(p->completion,output,FX_PTP_HEADER+n);
    p->completion_bytes=FX_PTP_HEADER+n;p->completion_generation=generation;
    atomic_store_explicit(&p->completed,1u,memory_order_release);
    if(!lock(p)) return FX_PTP_BUSY;
    r=publish(p);
    unlock(p);return r;
}
