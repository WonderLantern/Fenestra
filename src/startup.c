/* Card-only startup journal. Absence is accepted only after a successful
 * native filesystem query. Configuration uses two independently valid slots.
 * This policy never treats failed IO or an invalid flag as a clean shutdown. */
#include "fenestra_startup.h"
#include "fenestra_memory.h"
/* Valid desired masks occupy only bits 0..1; UINT32_MAX marks on-card slot
 * state uncertain after any attempted slot write/reset without changing ABI. */
#define FX_STARTUP_PERSISTED_UNCERTAIN UINT32_MAX
static uint32_t u32(const uint8_t *p) { return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24; }
static void p32(uint8_t *p,uint32_t v) { for(uint32_t i=0;i<4u;++i)p[i]=(uint8_t)(v>>(i*8u)); }
static uint32_t crc(const uint8_t *p) {
    uint32_t c=UINT32_MAX;
    for(uint32_t i=0;i<60u;++i){c^=p[i];for(uint32_t b=0;b<8u;++b)c=(c>>1)^((0u-(c&1u))&0xedb88320u);}
    return ~c;
}
static int valid_config(const uint8_t *p,uint32_t bytes,uint32_t identity) {
    if(bytes!=FX_STARTUP_RECORD || memcmp(p,"FXCONF1\0",8u) ||
       u32(p+8)!=identity || u32(p+60)!=crc(p))return 0;
    for(uint32_t i=32u;i<60u;++i)if(p[i])return 0;
    return u32(p+12)!=0u && !(u32(p+16)&~3u) && !u32(p+20) && !u32(p+24) && !u32(p+28);
}
static int is_foreign_record(const uint8_t *p,uint32_t bytes,int flag,uint32_t identity) {
    return bytes==FX_STARTUP_RECORD && !memcmp(p,flag?"FXBOOT1\0":"FXCONF1\0",8u) &&
           u32(p+60)==crc(p) && u32(p+8)!=identity;
}
static void record(uint8_t out[64],int flag,uint32_t generation,uint32_t desired,uint64_t token,uint32_t identity) {
    memset(out,0,64u);memcpy(out,flag?"FXBOOT1\0":"FXCONF1\0",8u);
    p32(out+8,identity);p32(out+12,generation);p32(out+16,desired);
    p32(out+24,(uint32_t)token);p32(out+28,(uint32_t)(token>>32));p32(out+60,crc(out));
}
static int io_valid(const FxStartupIO *io) { return io && io->read && io->create && io->remove; }
static FxResult failure(FxStartup *s,FxResult r) { s->error=r;return r; }
void fx_startup_init(FxStartup *s,int automatic) {
    fx_startup_init_profile(s,automatic,110u);
}
void fx_startup_init_profile(FxStartup *s,int automatic,uint32_t identity) {
    memset(s,0,sizeof(*s));
    s->desired=FX_STARTUP_DEMO|(automatic?FX_STARTUP_AUTO:0u);
    s->persisted_desired=s->desired;
    s->slot=UINT32_MAX;
    s->record_identity=identity;
}
static FxResult remove_flag_if_present(const FxStartupIO *io) {
    uint8_t data[65];uint32_t size=0;
    FxResult r=io->read(io->context,FX_STARTUP_FLAG,data,65u,&size);
    if(r==FX_EMPTY)return FX_OK;
    if(r!=FX_OK)return r;
    r=io->remove(io->context,FX_STARTUP_FLAG);
    if(r!=FX_OK)return r;
    r=io->read(io->context,FX_STARTUP_FLAG,data,65u,&size);
    return r==FX_EMPTY?FX_OK:(r==FX_OK?FX_INTEGRITY:r);
}
static FxResult write_config_slot(FxStartup *s,const FxStartupIO *io,uint32_t desired) {
    if(s->generation==UINT32_MAX)return failure(s,FX_BOUNDS);
    uint32_t slot=s->slot==0u?1u:0u,bytes=0;uint8_t old[65],next[64];
    FxResult r=io->read(io->context,FX_STARTUP_CFG0+slot,old,65u,&bytes);
    if(r==FX_OK) {
        /* Preserve valid foreign-identity records and unverified sole slots,
         * but recover cleanly from a torn/corrupt inactive slot when an active
         * slot (s->slot != UINT32_MAX) is already validated. */
        if(is_foreign_record(old,bytes,0,s->record_identity) ||
           (s->slot==UINT32_MAX && !valid_config(old,bytes,s->record_identity)))
            return failure(s,FX_INTEGRITY);
        r=io->remove(io->context,FX_STARTUP_CFG0+slot);if(r!=FX_OK)return failure(s,r);
    } else if(r!=FX_EMPTY)return failure(s,r);
    record(next,0,s->generation+1u,desired,0,s->record_identity);
    s->persisted_desired=FX_STARTUP_PERSISTED_UNCERTAIN;
    r=io->create(io->context,FX_STARTUP_CFG0+slot,next,64u);if(r!=FX_OK)return failure(s,r);
    r=io->read(io->context,FX_STARTUP_CFG0+slot,old,65u,&bytes);
    if(r!=FX_OK || bytes!=64u || memcmp(old,next,64u))return failure(s,r==FX_OK?FX_INTEGRITY:r);
    /* Commit persisted slot metadata only; callers advance s->desired once any
     * follow-up step (such as clearing stale boot.flag) also succeeds (START-01). */
    s->persisted_desired=desired;s->slot=slot;++s->generation;return FX_OK;
}
FxResult fx_startup_inspect(FxStartup *s,const FxStartupIO *io) {
    if(!s || !io_valid(io) || (s->phase!=FX_STARTUP_UNCHECKED && s->phase!=FX_STARTUP_IO_ERROR))return FX_STATE;
    uint8_t rows[2][65],flag[65];uint32_t sizes[2]={0,0},size=0;FxResult r;
    r=io->read(io->context,FX_STARTUP_FLAG,flag,65u,&size);
    int flag_present=r==FX_OK;
    if(r!=FX_OK && r!=FX_EMPTY){s->phase=FX_STARTUP_IO_ERROR;return failure(s,r);}
    uint32_t selected=UINT32_MAX;int invalid=0;
    for(uint32_t i=0;i<2u;++i) {
        r=io->read(io->context,FX_STARTUP_CFG0+i,rows[i],65u,&sizes[i]);
        if(r==FX_EMPTY)continue;
        if(r!=FX_OK){s->phase=FX_STARTUP_IO_ERROR;return failure(s,r);}
        if(!valid_config(rows[i],sizes[i],s->record_identity)){invalid=1;continue;}
        uint32_t generation=u32(rows[i]+12);
        if(selected!=UINT32_MAX && generation==u32(rows[selected]+12) && memcmp(rows[i],rows[selected],64u)) {
            s->phase=FX_STARTUP_IO_ERROR;return failure(s,FX_INTEGRITY);
        }
        if(selected==UINT32_MAX || generation>u32(rows[selected]+12))selected=i;
    }
    if(selected==UINT32_MAX && invalid) {
        s->phase=FX_STARTUP_IO_ERROR;return failure(s,FX_INTEGRITY);
    }
    if(selected!=UINT32_MAX){s->desired=u32(rows[selected]+16);s->generation=u32(rows[selected]+12);s->slot=selected;}
    s->persisted_desired=s->desired;
    /* A stale boot.flag suppresses early-boot activation until cleared by Enable. */
    if(flag_present) {
        s->abnormal_flag=1u;
        s->desired&=~FX_STARTUP_AUTO;
    } else {
        s->abnormal_flag=0u;
    }
    s->phase=FX_STARTUP_READY;s->error=FX_OK;return FX_OK;
}
FxResult fx_startup_configure(FxStartup *s,const FxStartupIO *io,uint32_t desired) {
    if(!s || !io_valid(io) || desired&~3u || s->phase==FX_STARTUP_UNCHECKED ||
       s->phase==FX_STARTUP_IO_ERROR || s->phase==FX_STARTUP_STOPPED)return FX_STATE;
    /* Persist any config slot change BEFORE unlinking stale boot.flag so a
     * failed slot write never strips crash protection. */
    if(desired!=s->persisted_desired) {
        FxResult r=write_config_slot(s,io,desired);
        if(r!=FX_OK)return r;
    }
    if((desired&FX_STARTUP_AUTO) && s->abnormal_flag) {
        if(!s->owned) {
            FxResult cleared=remove_flag_if_present(io);
            if(cleared!=FX_OK)return failure(s,cleared);
        }
        s->abnormal_flag=0u;
    }
    s->desired=desired;
    s->error=FX_OK;return FX_OK;
}
FxResult fx_startup_reset(FxStartup *s,const FxStartupIO *io,uint32_t desired) {
    if(!s || !io_valid(io) || desired&~3u ||
       (s->phase!=FX_STARTUP_IO_ERROR && s->phase!=FX_STARTUP_READY) || s->owned)
        return FX_STATE;
    uint8_t buf[65],next[64];uint32_t bytes=0u;
    int present[2]={0,0};
    uint32_t winner=UINT32_MAX,winner_gen=0u;
    /* First pass: verify no slot holds a valid foreign-identity record and identify
     * the higher-generation valid winner so older/invalid slots are deleted FIRST. */
    for(uint32_t i=0u;i<2u;++i) {
        FxResult r=io->read(io->context,FX_STARTUP_CFG0+i,buf,65u,&bytes);
        if(r==FX_EMPTY)continue;
        if(r!=FX_OK)return failure(s,r);
        if(is_foreign_record(buf,bytes,0,s->record_identity))return failure(s,FX_INTEGRITY);
        present[i]=1;
        if(valid_config(buf,bytes,s->record_identity)) {
            uint32_t g=u32(buf+12u);
            if(winner==UINT32_MAX || g>winner_gen){winner=i;winner_gen=g;}
        }
    }
    FxResult fr=io->read(io->context,FX_STARTUP_FLAG,buf,65u,&bytes);
    if(fr!=FX_OK && fr!=FX_EMPTY)return failure(s,fr);
    int flag_present=(fr==FX_OK);
    if(flag_present && is_foreign_record(buf,bytes,1,s->record_identity))
        return failure(s,FX_INTEGRITY);
    s->persisted_desired=FX_STARTUP_PERSISTED_UNCERTAIN;
    uint32_t first=(winner==0u)?1u:0u;
    for(uint32_t step=0u;step<2u;++step) {
        uint32_t idx=first^step;
        if(!present[idx])continue;
        FxResult r=io->remove(io->context,FX_STARTUP_CFG0+idx);
        if(r!=FX_OK)return failure(s,r);
        r=io->read(io->context,FX_STARTUP_CFG0+idx,buf,65u,&bytes);
        if(r!=FX_EMPTY)return failure(s,r==FX_OK?FX_INTEGRITY:r);
    }
    record(next,0,1u,desired,0u,s->record_identity);
    FxResult r=io->create(io->context,FX_STARTUP_CFG0,next,64u);
    if(r!=FX_OK)return failure(s,r);
    r=io->read(io->context,FX_STARTUP_CFG0,buf,65u,&bytes);
    if(r!=FX_OK || bytes!=64u || memcmp(buf,next,64u))return failure(s,r==FX_OK?FX_INTEGRITY:r);
    if(flag_present && (desired&FX_STARTUP_AUTO)) {
        r=remove_flag_if_present(io);
        if(r!=FX_OK)return failure(s,r);
        flag_present=0;
    }
    s->slot=0u;s->generation=1u;s->desired=desired;s->persisted_desired=desired;
    s->abnormal_flag=flag_present?1u:0u;s->phase=FX_STARTUP_READY;s->error=FX_OK;
    return FX_OK;
}
FxResult fx_startup_arm(FxStartup *s,const FxStartupIO *io,uint64_t token) {
    if(!s || !io_valid(io) || s->phase!=FX_STARTUP_READY || !token)return FX_STATE;
    if(s->abnormal_flag) {
        if(s->desired!=s->persisted_desired) {
            FxResult synced=write_config_slot(s,io,s->desired);
            if(synced!=FX_OK)return synced;
        }
        FxResult cleared=remove_flag_if_present(io);
        if(cleared!=FX_OK){s->phase=FX_STARTUP_IO_ERROR;return failure(s,cleared);}
        s->abnormal_flag=0u;
    }
    record(s->owned_record,1,s->generation,s->desired,token,s->record_identity);
    FxResult r=io->create(io->context,FX_STARTUP_FLAG,s->owned_record,64u);
    if(r!=FX_OK){s->phase=FX_STARTUP_IO_ERROR;return failure(s,r);}
    uint8_t readback[65];uint32_t bytes=0;
    r=io->read(io->context,FX_STARTUP_FLAG,readback,65u,&bytes);
    if(r!=FX_OK || bytes!=64u || memcmp(readback,s->owned_record,64u)) {
        s->phase=FX_STARTUP_IO_ERROR;return failure(s,r==FX_OK?FX_INTEGRITY:r);
    }
    s->token=token;s->owned=1u;s->activation=s->desired;s->phase=FX_STARTUP_ARMED;
    s->error=FX_OK;return FX_OK;
}
void fx_startup_running(FxStartup *s) { if(s && s->phase==FX_STARTUP_ARMED)s->phase=FX_STARTUP_RUNNING; }
FxResult fx_startup_clean_shutdown(FxStartup *s,const FxStartupIO *io,int quiesced) {
    if(!s || !io_valid(io) || !quiesced || !s->owned || s->phase!=FX_STARTUP_RUNNING)return FX_STATE;
    uint8_t readback[65];uint32_t bytes=0;FxResult r=io->read(io->context,FX_STARTUP_FLAG,readback,65u,&bytes);
    if(r!=FX_OK || bytes!=64u || memcmp(readback,s->owned_record,64u))return failure(s,r==FX_OK?FX_INTEGRITY:r);
    r=io->remove(io->context,FX_STARTUP_FLAG);if(r!=FX_OK)return failure(s,r);
    r=io->read(io->context,FX_STARTUP_FLAG,readback,65u,&bytes);
    if(r!=FX_EMPTY)return failure(s,r==FX_OK?FX_INTEGRITY:r);
    s->owned=0;s->phase=FX_STARTUP_STOPPED;s->error=FX_OK;return FX_OK;
}
