#ifndef FENESTRA_STARTUP_H
#define FENESTRA_STARTUP_H
#include "fenestra.h"
#define FX_STARTUP_RECORD 64u
#define FX_STARTUP_AUTO 1u
#define FX_STARTUP_DEMO 2u
enum { FX_STARTUP_UNCHECKED,FX_STARTUP_READY,FX_STARTUP_IO_ERROR,
       FX_STARTUP_ARMED,FX_STARTUP_RUNNING,FX_STARTUP_STOPPED };
enum { FX_STARTUP_FLAG,FX_STARTUP_CFG0,FX_STARTUP_CFG1 };
typedef struct {
    void *context;
    /* EMPTY means positively absent, never a mount/IO/permission failure. */
    FxResult (*read)(void *,uint32_t,uint8_t *,uint32_t,uint32_t *);
    FxResult (*create)(void *,uint32_t,const uint8_t *,uint32_t);
    FxResult (*remove)(void *,uint32_t);
} FxStartupIO;
typedef struct {
    uint32_t phase,desired,persisted_desired,activation,generation,slot,abnormal_flag,owned;
    FxResult error;
    uint64_t token;
    uint8_t owned_record[FX_STARTUP_RECORD];
    uint32_t record_identity;
} FxStartup;
/* Optional bounded diagnostic sink. Implementations may ignore failures. */
typedef void (*FxStartupDiagFn)(void *context, const char *stage, FxResult result, uint64_t time_ms);
void fx_startup_init(FxStartup *,int default_auto);
/* Existing C110 records retain identity110. Other platforms must opt in to
 * their own identity so a shared card cannot enable another camera's config. */
void fx_startup_init_profile(FxStartup *,int default_auto,uint32_t record_identity);
FxResult fx_startup_inspect(FxStartup *,const FxStartupIO *);
/* Persists any config slot change before unlinking stale B_<TAG6>.FLG so a
 * failed slot write never strips crash protection. If slot persistence succeeds
 * but stale-flag removal fails, returns that error while persisted_desired
 * already reflects the committed slot, desired remains unchanged (un-armed),
 * and abnormal_flag remains set (retrying is safe and idempotent). UI/callers
 * should read state from the struct fields rather than inferring slot status
 * solely from the return code. */
FxResult fx_startup_configure(FxStartup *,const FxStartupIO *,uint32_t desired);
/* Explicit recovery when all present journal slots are corrupt (never overwrites
 * a valid foreign-identity record). Transitions FX_STARTUP_IO_ERROR -> READY. */
FxResult fx_startup_reset(FxStartup *,const FxStartupIO *,uint32_t desired);
FxResult fx_startup_arm(FxStartup *,const FxStartupIO *,uint64_t token);
void fx_startup_running(FxStartup *);
FxResult fx_startup_clean_shutdown(FxStartup *,const FxStartupIO *,int quiesced);
#endif
