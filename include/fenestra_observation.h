#ifndef FENESTRA_OBSERVATION_H
#define FENESTRA_OBSERVATION_H
#include <stdint.h>
#include <stdatomic.h>
#define FX_OBS_BYTES 524288u
#define FX_OBS_RECORDS 256u
#define FX_OBS_JOBS 128u
#define FX_OBS_SEGMENTS 10u
#define FX_OBS_MAX_SEGMENTS 16u
#define FX_OBS_MAX_DURATION_MS 300000u
#define FX_OBS_RECORD_BYTES 2154u
#define FX_OBS_STATUS_BYTES 192u
#define FX_OBS_IO_PARAMETERIZED 1u
#define FX_OBS_IO_VERIFY_PAIR 2u
#define FX_OBS_CAP_TEMPLATE2 256u
#define FX_OBS_TEMPLATE_FIXED 1u
#define FX_OBS_TEMPLATE_CUSTOM 2u
enum { FX_OBS_IDLE,FX_OBS_ARMED,FX_OBS_RUNNING,FX_OBS_STOPPING,FX_OBS_COMPLETE,
       FX_OBS_EXPIRED,FX_OBS_CANCELLED,FX_OBS_FAULT };
enum { FX_OBS_LIMIT_COUNT=1,FX_OBS_LIMIT_TIME,FX_OBS_HOST_STOP,FX_OBS_LOCAL_REVOKE,
       FX_OBS_DISCONNECTED,FX_OBS_SOURCE_ERROR,FX_OBS_LIMIT_BYTES };
enum { FX_OBS_DESCRIBE,FX_OBS_SNAPSHOT,FX_OBS_ARM,FX_OBS_STATUS,FX_OBS_READ,
       FX_OBS_STOP,FX_OBS_RELEASE,FX_OBS_FIND,FX_OBS_TRACE,FX_OBS_FRAME };
#define FX_OBS_ALLOW_DISCONNECT 1u
typedef struct {
    uint64_t address;
    uint32_t bytes,reserved;
} FxObservationSegment;
typedef struct {
    void *context;
    uint64_t (*clock)(void *);
    int (*read)(void *,uint64_t,uint32_t,uint8_t *,uint64_t *);
    uint64_t frequency,boot,activation,connection;
    uint8_t build[32];
    /* Optional target-neutral Template-1 profile (NULL -> Template 2 generic segments only). */
    const FxObservationSegment *segments;
    uint32_t segment_count,io_flags,max_read_bytes,reserved_io;
    int (*verify)(const uint8_t *const *payloads,uint32_t count);
} FxObservationIO;
typedef struct {
    _Atomic uint32_t lock,stop;
    uint32_t phase,reason,error,period_ms,duration_ms,maximum,flags,records,used,jobs;
    uint32_t template_id,custom_count;
    FxObservationSegment custom_segments[FX_OBS_MAX_SEGMENTS];
    uint64_t id,boot,activation,frequency,start,end,next,deadline,connection;
    uint8_t nonce[16],digest[32],nonces[FX_OBS_JOBS][16];
    uint8_t data[FX_OBS_BYTES];
} FxObservation;
void fx_observation_init(FxObservation *);
void fx_observation_cancel(FxObservation *,uint32_t);
void fx_observation_abort_arm(FxObservation *);
void fx_observation_step(FxObservation *,const FxObservationIO *,int);
int fx_observation_quiesced(FxObservation *);
uint32_t fx_observation_request(FxObservation *,const FxObservationIO *,
    const uint8_t *,uint32_t,uint8_t *,uint32_t *);
#endif
