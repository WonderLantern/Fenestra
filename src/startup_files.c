#include "fenestra_startup_files.h"
#include "fenestra_shutdown_epoch.h"
static FxResult read_record(void *context,uint32_t id,uint8_t *data,uint32_t capacity,uint32_t *bytes) {
    FxStartupFiles *s=context;
    if(!bytes)return FX_ARGUMENT;
    *bytes=0;
    if(id>FX_STARTUP_CFG1 || !data || capacity!=65u)return FX_ARGUMENT;
    const FxStartupFileProfile *p=s->profile;
    if(atomic_load_explicit(&s->dir_hint.valid,memory_order_acquire) &&
       !(atomic_load_explicit(&s->dir_hint.present_mask,memory_order_acquire)&(1u<<id))) {
        atomic_store(&s->native_error,p->missing);
        atomic_fetch_add_explicit(&s->dir_hint.skipped,1u,memory_order_relaxed);
        return FX_EMPTY;
    }
    int32_t fd=p->open(p->paths[id],0u,0u);
    FxCapacityClaim claim=fx_file_observe_open(s->observer,fd);
    atomic_store(&s->native_error,fd<0?(uint32_t)fd:0u);
    if((uint32_t)fd==p->missing)return FX_EMPTY;
    if(fd<0)return FX_IO;
    FxResult result=FX_OK;
    uint32_t calls=0u;
    /* Short successful reads are legal, including on the original backend. */
    while(*bytes<capacity) {
        if(++calls>FX_READ_CALL_LIMIT*64u){result=FX_IO;break;}
        uint32_t done=0,room=capacity-*bytes;
        uint32_t r=p->read(fd,data+*bytes,room,&done);
        if(r || done>room){atomic_store(&s->native_error,r);result=r?FX_IO:FX_INTEGRITY;break;}
        *bytes+=done;
        if(!done)break;
    }
    uint32_t closed=p->close(fd);if(closed)atomic_store(&s->native_error,closed);
    fx_file_observe_close(s->observer,&claim,closed);
    return closed?FX_CLOSE:result;
}
static int files_shutting_down(const FxStartupFiles *s) {
    return fx_sd_is_active(s->shutdown_epoch);
}
static int files_remove_blocked(const FxStartupFiles *s,uint32_t id) {
    uint32_t expected=atomic_load_explicit(&s->clean_shutdown_epoch,memory_order_acquire);
    if(expected)
        return id!=FX_STARTUP_FLAG || !fx_sd_cleanup_open(s->shutdown_epoch,expected);
    uint32_t ep=atomic_load_explicit(s->shutdown_epoch,memory_order_acquire);
    return (ep&FX_SD_ACTIVE) && (id!=FX_STARTUP_FLAG || !(ep&FX_SD_CLEANUP));
}
static FxResult create_record(void *context,uint32_t id,const uint8_t *data,uint32_t bytes) {
    FxStartupFiles *s=context;
    if(files_shutting_down(s))return FX_STATE;
    if(id>FX_STARTUP_CFG1 || !data || bytes!=FX_STARTUP_RECORD)return FX_ARGUMENT;
    atomic_store_explicit(&s->dir_hint.valid,0u,memory_order_release);
    const FxStartupFileProfile *p=s->profile;
    int32_t fd=p->open(p->paths[id],0x101u,0u);
    FxCapacityClaim claim=fx_file_observe_open(s->observer,fd);
    atomic_store(&s->native_error,fd<0?(uint32_t)fd:0u);
    if(fd<0)return FX_IO;
    uint32_t written=0u,calls=0u,r=0u;
    while(written<bytes) {
        if(++calls>FX_READ_CALL_LIMIT*64u){r=1u;break;}
        uint32_t done=0u,room=bytes-written;
        r=p->write(fd,data+written,room,&done,0);
        if(r || !done || done>room)break;
        written+=done;
    }
    uint32_t closed=p->close(fd);atomic_store(&s->native_error,closed?closed:r);
    fx_file_observe_close(s->observer,&claim,closed);
    return closed?FX_CLOSE:(r || written!=bytes)?FX_IO:FX_OK;
}
static FxResult remove_record(void *context,uint32_t id) {
    FxStartupFiles *s=context;
    if(id>FX_STARTUP_CFG1)return FX_ARGUMENT;
    if(files_remove_blocked(s,id))return FX_TIMEOUT;
    atomic_store_explicit(&s->dir_hint.valid,0u,memory_order_release);
    uint32_t r=s->profile->remove(s->profile->paths[id]);atomic_store(&s->native_error,r);
    return r?FX_IO:FX_OK;
}
FxResult fx_startup_files(FxStartupIO *io,FxStartupFiles *s) {
    if(!io || !s || !s->profile || !s->shutdown_epoch)return FX_ARGUMENT;
    const FxStartupFileProfile *p=s->profile;
    if(!p->open || !p->read || !p->write || !p->close || !p->remove)return FX_ARGUMENT;
    for(uint32_t i=0;i<3u;++i)if(!p->paths[i])return FX_ARGUMENT;
    *io=(FxStartupIO){s,read_record,create_record,remove_record};return FX_OK;
}
void fx_startup_files_set_clean_epoch(const FxStartupIO *io,uint32_t ep) {
    if(io && io->remove==remove_record && io->context) {
        FxStartupFiles *f=io->context;
        atomic_store_explicit(&f->clean_shutdown_epoch,ep,memory_order_release);
    }
}
void fx_startup_files_set_dir_hint(const FxStartupIO *io,uint32_t present_mask) {
    if(io && io->read==read_record && io->context) {
        FxStartupFiles *f=io->context;
        atomic_store_explicit(&f->dir_hint.present_mask,present_mask&7u,memory_order_relaxed);
        atomic_store_explicit(&f->dir_hint.valid,1u,memory_order_release);
    }
}
void fx_startup_files_clear_dir_hint(const FxStartupIO *io) {
    if(io && io->read==read_record && io->context) {
        FxStartupFiles *f=io->context;
        atomic_store_explicit(&f->dir_hint.valid,0u,memory_order_release);
    }
}
