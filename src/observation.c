/* Fixed read-only configuration recorder. No native calls, sensor transactions,
 * media persistence or PTP-session ownership; every source copy is bounded. */
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "fenestra_sha256.h"
static const FxObservationSegment *t1_segments(const FxObservationIO *io,uint32_t *count_out) {
    if(!(io->io_flags&FX_OBS_IO_PARAMETERIZED) || !io->segments) {
        *count_out=0u;
        return 0;
    }
    uint32_t c=io->segment_count;
    if(c>FX_OBS_MAX_SEGMENTS)c=FX_OBS_MAX_SEGMENTS;
    *count_out=c;
    return io->segments;
}
static uint32_t record_size_of(const FxObservationSegment *segs,uint32_t count) {
    if(!count || !segs || count>FX_OBS_MAX_SEGMENTS)return 0u;
    uint64_t total=128u;
    for(uint32_t i=0u;i<count;++i) {
        if(!segs[i].bytes || segs[i].bytes>FX_PTP_MAX_PAYLOAD-16u ||
           segs[i].address>UINT64_MAX-segs[i].bytes)return 0u;
        total+=48u+(uint64_t)segs[i].bytes;
        if(total>FX_OBS_BYTES)return 0u;
    }
    return (uint32_t)total;
}
static const FxObservationSegment *active_segments_for(const FxObservation *s,const FxObservationIO *io,uint32_t *count_out) {
    if(s && s->template_id==FX_OBS_TEMPLATE_CUSTOM) {
        uint32_t c=s->custom_count;
        if(!c || c>FX_OBS_MAX_SEGMENTS){*count_out=0u;return 0;}
        *count_out=c;
        return s->custom_segments;
    }
    return t1_segments(io,count_out);
}
static uint32_t record_size_for(const FxObservation *s,const FxObservationIO *io) {
    uint32_t count=0u;
    const FxObservationSegment *segs=active_segments_for(s,io,&count);
    return record_size_of(segs,count);
}
static uint64_t ticks_for_ms(uint64_t freq,uint32_t ms) {
    return (freq/1000u)*ms + ((freq%1000u)*ms)/1000u;
}
static int lock(FxObservation *s) {
    uint32_t zero=0;return atomic_compare_exchange_strong_explicit(&s->lock,&zero,1u,
        memory_order_acquire,memory_order_relaxed);
}
static void unlock(FxObservation *s) {atomic_store_explicit(&s->lock,0u,memory_order_release);}
static int terminal(uint32_t phase) {return phase>=FX_OBS_COMPLETE;}
void fx_observation_init(FxObservation *s) {memset(s,0,sizeof(*s));}
static uint64_t capture_id(const FxObservation *s,const FxObservationIO *io,const uint8_t nonce[16]) {
    /* Counter boot stamps can repeat after a cold start. Bind the opaque
     * identity to the one-use host nonce as well as its local namespace. */
    uint8_t scope[24],digest[32];FxSha256 hash;
    fx_ptp_put64(scope,io->boot);fx_ptp_put64(scope+8,io->activation);
    fx_ptp_put64(scope+16,(uint64_t)s->jobs+1u);
    fx_sha256_init(&hash);(void)fx_sha256_update(&hash,"FXOBS-ID1",9u);
    (void)fx_sha256_update(&hash,nonce,16u);(void)fx_sha256_update(&hash,scope,sizeof(scope));
    (void)fx_sha256_update(&hash,io->build,32u);fx_sha256_final(&hash,digest);
    uint64_t id=fx_ptp_get64(digest);return id?id:1u;
}
void fx_observation_cancel(FxObservation *s,uint32_t reason) {
    if(!s)return;
    uint32_t zero=0;(void)atomic_compare_exchange_strong_explicit(&s->stop,&zero,reason,
        memory_order_release,memory_order_relaxed);
}
void fx_observation_abort_arm(FxObservation *s) {
    if(!s)return;
    for(uint32_t i=0u;i<1024u;++i) {
        if(lock(s)) {
            if(s->phase==FX_OBS_ARMED) {
                s->phase=FX_OBS_IDLE;
                s->id=0u;s->reason=0u;s->error=0u;s->records=0u;s->used=0u;
                memset(s->nonce,0,sizeof(s->nonce));
                if(s->jobs) {
                    --s->jobs;
                    memset(s->nonces[s->jobs%FX_OBS_JOBS],0,16u);
                }
                atomic_store_explicit(&s->stop,0u,memory_order_release);
            }
            unlock(s);
            return;
        }
    }
}
static void finish(FxObservation *s,uint32_t phase,uint32_t reason,uint64_t now) {
    s->phase=FX_OBS_STOPPING;s->reason=reason;s->end=now;
    if(s->used>FX_OBS_BYTES)s->used=0u;
    FxSha256 hash;fx_sha256_init(&hash);
    (void)fx_sha256_update(&hash,s->data,s->used);
    fx_sha256_final(&hash,s->digest);
    s->phase=phase;
}
static void sample(FxObservation *s,const FxObservationIO *io) {
    uint32_t seg_count=0u;
    const FxObservationSegment *segs=active_segments_for(s,io,&seg_count);
    uint32_t rec_bytes=record_size_of(segs,seg_count);
    if(!seg_count || !rec_bytes || s->used>FX_OBS_BYTES || rec_bytes>FX_OBS_BYTES-s->used) {
        s->error=FX_PTP_INTEGRITY;fx_observation_cancel(s,FX_OBS_SOURCE_ERROR);return;
    }
    uint32_t tpl=s->template_id?s->template_id:FX_OBS_TEMPLATE_FIXED;
    uint8_t *record=s->data+s->used,*payloads[FX_OBS_MAX_SEGMENTS];
    memset(payloads,0,sizeof(payloads));
    memset(record,0,rec_bytes);
    memcpy(record,"FXOR",4);fx_ptp_put32(record+4,1u);fx_ptp_put32(record+8,rec_bytes);
    fx_ptp_put32(record+12,s->records);fx_ptp_put64(record+16,s->id);
    fx_ptp_put64(record+24,s->boot);fx_ptp_put64(record+32,s->activation);
    fx_ptp_put64(record+40,io->clock(io->context));fx_ptp_put64(record+56,s->frequency);
    fx_ptp_put32(record+64,1u); /* periodic software-context trigger, never REC */
    fx_ptp_put32(record+68,tpl);fx_ptp_put32(record+72,seg_count);
    memcpy(record+96,io->build,32u);
    uint32_t offset=128u,errors=0;
    for(uint32_t i=0;i<seg_count;++i) {
        uint8_t *h=record+offset,*p=h+48u;uint64_t par=1;
        payloads[i]=p;fx_ptp_put64(h,segs[i].address);fx_ptp_put32(h+8,segs[i].bytes);
        fx_ptp_put64(h+16,io->clock(io->context));
        int copied=!atomic_load_explicit(&s->stop,memory_order_acquire) &&
            io->read(io->context,segs[i].address,segs[i].bytes,p,&par);
        fx_ptp_put32(h+12,copied?segs[i].bytes:0u);
        fx_ptp_put64(h+24,io->clock(io->context));fx_ptp_put64(h+32,par);
        fx_ptp_put32(h+40,copied?0u:1u);if(!copied)++errors;
        offset+=48u+segs[i].bytes;
    }
    fx_ptp_put64(record+48,io->clock(io->context));fx_ptp_put32(record+76,errors);
    int verified=1;
    uint32_t consistent=(!errors?1u:0u);
    if(tpl==FX_OBS_TEMPLATE_FIXED && io->verify) {
        int verify_rc=io->verify((const uint8_t *const *)payloads,seg_count);
        verified=(io->io_flags&FX_OBS_IO_VERIFY_PAIR)?((verify_rc&1)!=0):(verify_rc!=0);
        consistent=(io->io_flags&FX_OBS_IO_VERIFY_PAIR)
            ?(!errors && (verify_rc&2)!=0?1u:0u)
            :(!errors?1u:0u);
    }
    fx_ptp_put32(record+80,consistent);
    s->used+=offset;++s->records;
    if(errors || !verified) {
        s->error=FX_PTP_INTEGRITY;fx_observation_cancel(s,FX_OBS_SOURCE_ERROR);
    }
}
void fx_observation_step(FxObservation *s,const FxObservationIO *io,int allowed) {
    if(!lock(s))return;
    if(s->phase!=FX_OBS_ARMED && s->phase!=FX_OBS_RUNNING){unlock(s);return;}
    if(!allowed || s->boot!=io->boot || s->activation!=io->activation)
        fx_observation_cancel(s,FX_OBS_LOCAL_REVOKE);
    if(!(s->flags&FX_OBS_ALLOW_DISCONNECT) && s->connection!=io->connection)
        fx_observation_cancel(s,FX_OBS_DISCONNECTED);
    uint64_t now=io->clock(io->context);uint32_t reason=atomic_load_explicit(&s->stop,memory_order_acquire);
    if(reason) {finish(s,reason==FX_OBS_SOURCE_ERROR?FX_OBS_FAULT:FX_OBS_CANCELLED,reason,now);unlock(s);return;}
    if(now>=s->deadline){finish(s,FX_OBS_EXPIRED,FX_OBS_LIMIT_TIME,now);unlock(s);return;}
    if(now<s->next){unlock(s);return;}
    s->phase=FX_OBS_RUNNING;
    uint32_t rec_bytes=record_size_for(s,io);
    if(!rec_bytes || s->used>FX_OBS_BYTES) {
        s->error=FX_PTP_INTEGRITY;finish(s,FX_OBS_FAULT,FX_OBS_SOURCE_ERROR,now);unlock(s);return;
    }
    if(rec_bytes>FX_OBS_BYTES-s->used) {
        finish(s,FX_OBS_COMPLETE,FX_OBS_LIMIT_BYTES,now);unlock(s);return;
    }
    sample(s,io);now=io->clock(io->context);
    reason=atomic_load_explicit(&s->stop,memory_order_acquire);
    if(reason)finish(s,reason==FX_OBS_SOURCE_ERROR?FX_OBS_FAULT:FX_OBS_CANCELLED,reason,now);
    else if(s->records>=s->maximum)finish(s,FX_OBS_COMPLETE,FX_OBS_LIMIT_COUNT,now);
    else if(now>=s->deadline)finish(s,FX_OBS_EXPIRED,FX_OBS_LIMIT_TIME,now);
    else {
        uint64_t delay=ticks_for_ms(s->frequency,s->period_ms);
        s->next=now>UINT64_MAX-delay?UINT64_MAX:now+delay; /* no catch-up burst */
    }
    unlock(s);
}
int fx_observation_quiesced(FxObservation *s) {
    if(!lock(s))return 0;
    int quiet=s->phase==FX_OBS_IDLE || terminal(s->phase);unlock(s);return quiet;
}
static void status(const FxObservation *s,const FxObservationIO *io,uint8_t *out,uint32_t *n) {
    memset(out,0,FX_OBS_STATUS_BYTES);memcpy(out,"FXO1",4);fx_ptp_put32(out+4,1u);
    fx_ptp_put32(out+8,FX_OBS_STATUS_BYTES);fx_ptp_put32(out+12,s->phase);
    fx_ptp_put64(out+16,s->id);fx_ptp_put64(out+24,s->boot);fx_ptp_put64(out+32,s->activation);
    memcpy(out+40,s->nonce,16u);
    fx_ptp_put32(out+56,s->template_id?s->template_id:FX_OBS_TEMPLATE_FIXED);
    fx_ptp_put32(out+60,s->flags);
    fx_ptp_put32(out+64,s->period_ms);fx_ptp_put32(out+68,s->duration_ms);
    fx_ptp_put32(out+72,s->maximum);fx_ptp_put32(out+76,s->records);
    fx_ptp_put32(out+80,s->used);fx_ptp_put32(out+84,FX_OBS_BYTES);
    fx_ptp_put32(out+88,s->reason);fx_ptp_put32(out+92,s->error);
    fx_ptp_put64(out+96,s->start);fx_ptp_put64(out+104,s->end);
    fx_ptp_put64(out+112,s->frequency);
    if(terminal(s->phase))memcpy(out+128,s->digest,32u);
    memcpy(out+160,io->build,32u);*n=FX_OBS_STATUS_BYTES;
}
static int ticket(const FxObservation *s,const FxObservationIO *io,const uint8_t *in) {
    return s->phase!=FX_OBS_IDLE && fx_ptp_get64(in)==s->id &&
        fx_ptp_get64(in+8)==s->boot && fx_ptp_get64(in+16)==s->activation &&
        s->boot==io->boot && s->activation==io->activation;
}
static int custom_segments_equal(const FxObservationSegment *a,const FxObservationSegment *b,uint32_t count) {
    for(uint32_t i=0u;i<count;++i)
        if(a[i].address!=b[i].address || a[i].bytes!=b[i].bytes)return 0;
    return 1;
}
static uint32_t obs_handle_describe(const FxObservationIO *io,uint32_t bytes,uint8_t *out,uint32_t out_cap,uint32_t *n) {
    if(bytes || out_cap<224u)return FX_PTP_ARGUMENT;
    uint32_t seg_count=0u;
    const FxObservationSegment *t1=t1_segments(io,&seg_count);
    uint32_t rec_sz=record_size_of(t1,seg_count);
    uint32_t max_r=io->max_read_bytes?io->max_read_bytes:1008u;
    memset(out,0,224u);memcpy(out,"FXOV",4u);fx_ptp_put32(out+4,1u);fx_ptp_put32(out+8,224u);
    fx_ptp_put32(out+12,13u|FX_OBS_CAP_TEMPLATE2); /* read-only recorder + generic Template 2 */
    fx_ptp_put32(out+16,max_r);fx_ptp_put32(out+20,FX_OBS_BYTES);fx_ptp_put32(out+24,FX_OBS_MAX_DURATION_MS);
    fx_ptp_put32(out+28,10u);fx_ptp_put32(out+32,FX_OBS_RECORDS);fx_ptp_put32(out+36,FX_OBS_JOBS);
    fx_ptp_put32(out+40,seg_count?FX_OBS_TEMPLATE_FIXED:FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(out+44,rec_sz);
    fx_ptp_put64(out+48,io->boot);fx_ptp_put64(out+56,io->activation);
    memcpy(out+96,io->build,32u);fx_ptp_put32(out+160,1u);fx_ptp_put32(out+164,1u);
    *n=224u;return FX_PTP_OK;
}
static int obs_parse_template(const FxObservationIO *io,const uint8_t *in,uint32_t bytes,
                              uint32_t template_id,uint32_t extra,
                              FxObservationSegment parsed[FX_OBS_MAX_SEGMENTS],uint32_t *count_out) {
    *count_out=0u;
    if(template_id==FX_OBS_TEMPLATE_FIXED) {
        if(bytes!=40u || extra!=0u)return 0;
        uint32_t seg_count=0u;
        const FxObservationSegment *t1=t1_segments(io,&seg_count);
        uint32_t rec_bytes=record_size_of(t1,seg_count);
        return seg_count && rec_bytes && rec_bytes<=FX_OBS_BYTES;
    }
    if(!extra || extra>FX_OBS_MAX_SEGMENTS || bytes!=40u+extra*16u)return 0;
    for(uint32_t i=0u;i<extra;++i) {
        const uint8_t *sp=in+40u+i*16u;
        parsed[i].address=fx_ptp_get64(sp);
        parsed[i].bytes=fx_ptp_get32(sp+8u);
        parsed[i].reserved=fx_ptp_get32(sp+12u);
        if(parsed[i].reserved!=0u)return 0;
    }
    uint32_t rec_bytes=record_size_of(parsed,extra);
    if(!rec_bytes || rec_bytes>FX_OBS_BYTES)return 0;
    *count_out=extra;return 1;
}
static uint32_t obs_handle_arm(FxObservation *s,const FxObservationIO *io,uint32_t op,
                               const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t out_cap,uint32_t *n) {
    if(bytes<40u || out_cap<FX_OBS_STATUS_BYTES)return FX_PTP_ARGUMENT;
    uint32_t template_id=fx_ptp_get32(in+16),period=fx_ptp_get32(in+20),duration=fx_ptp_get32(in+24),
        maximum=fx_ptp_get32(in+28),flags=fx_ptp_get32(in+32),extra=fx_ptp_get32(in+36);
    uint8_t nonzero=0;for(uint32_t i=0;i<16u;++i)nonzero|=in[i];
    if(!nonzero || (template_id!=FX_OBS_TEMPLATE_FIXED && template_id!=FX_OBS_TEMPLATE_CUSTOM) ||
       period<100u || period>FX_OBS_MAX_DURATION_MS || !duration || duration>FX_OBS_MAX_DURATION_MS ||
       !maximum || maximum>FX_OBS_RECORDS || flags>FX_OBS_ALLOW_DISCONNECT ||
       (op==FX_OBS_SNAPSHOT && (maximum!=1u || flags)))return FX_PTP_ARGUMENT;
    FxObservationSegment parsed_segs[FX_OBS_MAX_SEGMENTS];
    uint32_t parsed_count=0u;
    if(!obs_parse_template(io,in,bytes,template_id,extra,parsed_segs,&parsed_count))return FX_PTP_ARGUMENT;
    if(s->phase!=FX_OBS_IDLE && !memcmp(s->nonce,in,16u)) {
        if(s->boot!=io->boot || s->activation!=io->activation)return FX_PTP_STALE;
        if(s->template_id!=template_id || s->period_ms!=period || s->duration_ms!=duration ||
           s->maximum!=maximum || s->flags!=flags)return FX_PTP_ARGUMENT;
        if(template_id==FX_OBS_TEMPLATE_CUSTOM &&
           (s->custom_count!=parsed_count || !custom_segments_equal(s->custom_segments,parsed_segs,parsed_count)))
            return FX_PTP_ARGUMENT;
        status(s,io,out,n);return FX_PTP_OK;
    }
    uint32_t ring_n=s->jobs<FX_OBS_JOBS?s->jobs:FX_OBS_JOBS;
    for(uint32_t i=0;i<ring_n;++i)if(!memcmp(s->nonces[i],in,16u))return FX_PTP_STALE;
    if(s->phase!=FX_OBS_IDLE)return FX_PTP_BUSY;
    uint64_t now=io->clock(io->context),span=ticks_for_ms(io->frequency,duration);
    if(!span || now>UINT64_MAX-span)return FX_PTP_ARGUMENT;
    uint64_t id=capture_id(s,io,in);
    if(id==s->id)return FX_PTP_INTEGRITY;
    s->id=id;memcpy(s->nonce,in,16u);memcpy(s->nonces[s->jobs%FX_OBS_JOBS],in,16u);++s->jobs;
    s->boot=io->boot;s->activation=io->activation;s->frequency=io->frequency;s->connection=io->connection;
    s->template_id=template_id;s->custom_count=parsed_count;
    if(parsed_count)memcpy(s->custom_segments,parsed_segs,parsed_count*sizeof(parsed_segs[0]));
    s->period_ms=period;s->duration_ms=duration;s->maximum=maximum;s->flags=flags;
    s->records=0;s->used=0;s->error=0;s->reason=0;s->start=now;s->end=0;
    s->next=now;s->deadline=now+span;memset(s->digest,0,sizeof(s->digest));
    atomic_store(&s->stop,0u);s->phase=FX_OBS_ARMED;status(s,io,out,n);return FX_PTP_OK;
}
static uint32_t obs_handle_ticket_op(FxObservation *s,const FxObservationIO *io,uint32_t op,
                                     const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t out_cap,uint32_t *n) {
    if(bytes!=(op==FX_OBS_READ?32u:24u))return FX_PTP_ARGUMENT;
    if(!ticket(s,io,in))return FX_PTP_STALE;
    if(op==FX_OBS_STATUS){if(out_cap<FX_OBS_STATUS_BYTES)return FX_PTP_ARGUMENT;status(s,io,out,n);return FX_PTP_OK;}
    if(op==FX_OBS_STOP){if(out_cap<FX_OBS_STATUS_BYTES)return FX_PTP_ARGUMENT;fx_observation_cancel(s,FX_OBS_HOST_STOP);status(s,io,out,n);return FX_PTP_OK;}
    if(!terminal(s->phase))return FX_PTP_BUSY;
    if(op==FX_OBS_RELEASE){s->phase=FX_OBS_IDLE;return FX_PTP_OK;}
    uint32_t at=fx_ptp_get32(in+24),count=fx_ptp_get32(in+28);
    uint32_t max_r=io->max_read_bytes?io->max_read_bytes:1008u;
    if(!out_cap || s->used>FX_OBS_BYTES)return FX_PTP_ARGUMENT;
    if(max_r>out_cap)max_r=out_cap;
    if(!count || count>max_r || at>s->used || count>s->used-at)return FX_PTP_ARGUMENT;
    memcpy(out,s->data+at,count);*n=count;return FX_PTP_OK;
}
uint32_t fx_observation_request(FxObservation *s,const FxObservationIO *io,
    const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *n) {
    uint32_t out_cap=*n;*n=0;
    if(bytes<4u || !io->clock || !io->read || !io->frequency ||
       io->frequency>UINT64_C(10000000000) || !io->boot || !io->activation)return FX_PTP_ARGUMENT;
    uint32_t op=fx_ptp_get32(in);in+=4u;bytes-=4u;
    if(op==FX_OBS_TRACE || op==FX_OBS_FRAME)return FX_PTP_UNSUPPORTED;
    if(!lock(s))return FX_PTP_BUSY;
    uint32_t result=FX_PTP_ARGUMENT;
    if(op==FX_OBS_DESCRIBE)result=obs_handle_describe(io,bytes,out,out_cap,n);
    else if(op==FX_OBS_ARM || op==FX_OBS_SNAPSHOT)result=obs_handle_arm(s,io,op,in,bytes,out,out_cap,n);
    else if(op==FX_OBS_FIND) {
        if(bytes==16u && out_cap>=FX_OBS_STATUS_BYTES) {
            if(s->phase==FX_OBS_IDLE || memcmp(s->nonce,in,16u) ||
               s->boot!=io->boot || s->activation!=io->activation)result=FX_PTP_STALE;
            else {status(s,io,out,n);result=FX_PTP_OK;}
        }
    } else if(op>=FX_OBS_STATUS && op<=FX_OBS_RELEASE) {
        result=obs_handle_ticket_op(s,io,op,in,bytes,out,out_cap,n);
    }
    unlock(s);return result;
}
