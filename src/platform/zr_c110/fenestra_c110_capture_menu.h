#ifndef FENESTRA_C110_CAPTURE_MENU_H
#define FENESTRA_C110_CAPTURE_MENU_H
#include "fenestra_c110_capture_hooks.h"
#include "fenestra_platform.h"
#include "fenestra_c110_capture_quick.h"
#include "fenestra_allocation_observer.h"
#include "fenestra_text_regions.h"

enum { FX_C110_CAPTURE_TEXT0=3505u,FX_C110_CAPTURE_TEXT1=3506u,
       FX_C110_CAPTURE_ROW0=0x7f00u,FX_C110_CAPTURE_ROW1=0x7f01u };
/* Verified ZR C1.10 codec property table (0x405943ac/0x405943f0, 0x42c30810/0x42c30830). */
static inline int fx_c110_codec_props(uint32_t native_codec,uint32_t *family_key,uint32_t *rate_key) {
    uint32_t fk=0u,rk=0u;
    switch(native_codec) {
        case 1u: fk=0x07000f02u; rk=0x07000f03u; break; /* H.264 8-bit */
        case 2u: fk=0x07000f3fu; rk=0x07000f40u; break; /* H.265 8-bit */
        case 3u: fk=0x07000f41u; rk=0x07000f42u; break; /* H.265 10-bit */
        case 4u: fk=0x07000f43u; rk=0x07000f44u; break; /* ProRes 422 HQ */
        case 5u: fk=0x05000f4fu; rk=0x05000f51u; break; /* ProRes RAW HQ */
        case 6u: fk=0x05000f4eu; rk=0x05000f50u; break; /* N-RAW */
        case 7u: fk=0x05000f6du; rk=0x05000f6eu; break; /* R3D NE */
        default: return 0;
    }
    if(family_key)*family_key=fk;
    if(rate_key)*rate_key=rk;
    return 1;
}
static inline int fx_c110_codec_matches(uint32_t codec,uint32_t native_codec) {
    return (codec==FX_CAPTURE_CODEC_H264 && native_codec==1u) ||
           (codec==FX_CAPTURE_CODEC_H265_8 && native_codec==2u) ||
           (codec==FX_CAPTURE_CODEC_H265_10 && native_codec==3u) ||
           (codec==FX_CAPTURE_CODEC_PRORES && native_codec==4u) ||
           (codec==FX_CAPTURE_CODEC_PRORES_RAW && native_codec==5u) ||
           (codec==FX_CAPTURE_CODEC_NRAW && native_codec==6u) ||
           (codec==FX_CAPTURE_CODEC_R3D && native_codec==7u);
}
static inline int fx_c110_is_capture_property(uint32_t key) {
    if(key==0x06000f06u)return 1;
    for(uint32_t c=1u;c<=7u;++c) {
        uint32_t fk=0u,rk=0u;
        if(fx_c110_codec_props(c,&fk,&rk) && (key==fk || key==rk))return 1;
    }
    return 0;
}
typedef struct { uint32_t word[11]; } FxC110CaptureRow;
typedef struct { uint64_t event,callback,condition,next; } FxC110CaptureEvent;
typedef struct {
    uint32_t flags,reserved;
    uint64_t header,rows,events;
    uint16_t count,geometry[15];
} FxC110CaptureDescriptor;
typedef struct {
    FxC110CaptureHooks hooks;
    _Atomic uintptr_t owner;
    _Atomic uint32_t gate,revision,ready,stopping,stop_ack,selecting;
    FxC110CaptureDescriptor descriptor;
    FxC110CaptureRow rows[109u+FX_VIDEO_MAX_MODES];
    uint64_t events[109u+FX_VIDEO_MAX_MODES];
    FxC110CaptureEvent custom_events[FX_VIDEO_MAX_MODES][16];
    uint64_t callbacks[5];
    uint32_t menu_attached,last_result,uploaded,upload_bytes,configuration_capacity;
    uint16_t labels[FX_VIDEO_MAX_MODES][48];
    FxC110CaptureQuick quick;
    /* Shared native adapter and its upload outlive any service handle. */
    FxAllocationObserver allocation_observer;
    uint32_t configuration_accounted;
    FxTextRegion text_region;
} FxC110CaptureMenu;
/* Owned native State accessor, never a module-supplied pointer. */
FxC110CaptureMenu *fx_c110_capture_menu(void);
FxC110CaptureMenu *fx_c110_capture_create(void); /* Normal activated worker only. */
void fx_c110_capture_menu_attach(void *);
uint64_t fx_c110_capture_page_init(void *);
uint64_t fx_c110_capture_resolution(void *);
uint64_t fx_c110_capture_lookup(const void *,uint32_t,uint32_t,uint32_t,uint32_t);
uint64_t fx_c110_capture_initialize(const void *);
uint64_t fx_c110_capture_restart(const void *);
uint64_t fx_c110_capture_build(const void *);
uint64_t fx_c110_capture_job(const void *);
uint64_t fx_c110_capture_properties(const uint32_t *,const uint32_t *,uint32_t);
uint64_t fx_c110_capture_property(uint32_t,uint32_t);
const FxVideoConfigurationMode *fx_c110_capture_mode(const FxC110CaptureMenu *,uint32_t);
FxResult fx_c110_capture_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
void fx_c110_capture_stop(void);
uint32_t fx_c110_capture_poll(void);
int fx_c110_capture_stopped(void);
#endif
