#ifndef FENESTRA_NATIVE_RTOS_H
#define FENESTRA_NATIVE_RTOS_H
#include "fenestra_ptp.h"
#include "fenestra_native_call.h"
#include <stddef.h>
#define FX_RTOS_OUTPUT 65536u
#define FX_RTOS_BIN_SLOTS 16u
#define FX_RTOS_BIN_MAX_BYTES (16u * 1024u * 1024u)
#define FX_RTOS_COMMAND_BYTES 2048u
#define FX_RTOS_OP_RECOVER 10u
#define FX_RTOS_OP_CALL_EXT 11u
#define FX_RTOS_OP_CALL_EXT_RESULT 12u
enum { FX_RTOS_IDLE,FX_RTOS_QUEUED,FX_RTOS_RUNNING,FX_RTOS_DONE,
       FX_RTOS_EXPIRED,FX_RTOS_REVOKED };
enum { FX_RTOS_BIN_EMPTY=0u,FX_RTOS_BIN_RW=1u,FX_RTOS_BIN_RX=2u,FX_RTOS_BIN_DIRTY=3u };
enum { FX_RTOS_BIN_INFO=0u,FX_RTOS_BIN_ALLOC=1u,FX_RTOS_BIN_PREPARE=2u,FX_RTOS_BIN_FREE=3u };
typedef struct {
    void *raw;
    uint64_t address;
    uint32_t span,bytes,orig_attr,state;
} FxRtosBinary;
typedef struct {
    _Atomic uint32_t phase,closed,output_lock,output_bytes,dropped,worker_busy;
    uint32_t job,generation,timeout_ms,kind;
    int32_t task;
    _Atomic uint32_t rejected; /* CPACR_EL1 preflight rejection; occupies prior 4 B hole at offset 44. */
    uint64_t session,deadline,result,address,args[8];
    FxNativeCallFrame ext_call;
    char command[FX_RTOS_COMMAND_BYTES];
    uint8_t output[FX_RTOS_OUTPUT];
    FxRtosBinary binaries[FX_RTOS_BIN_SLOTS];
    uint8_t stack[32768] __attribute__((aligned(16)));
} FxRtos;
typedef struct {
    uint32_t attributes,reserved;uintptr_t context,entry;
    uint32_t priority,reserved2;uint64_t stack_bytes;uintptr_t stack;
    uint32_t processor,affinity;
} FxRtosNativeTask;
_Static_assert(sizeof(FxRtosNativeTask)==56 && offsetof(FxRtosNativeTask,entry)==16 &&
    offsetof(FxRtosNativeTask,stack)==40 && offsetof(FxRtosNativeTask,affinity)==52,"native task ABI");
_Static_assert(offsetof(FxRtos,rejected)==44u && offsetof(FxRtos,session)==48u,"FxRtos rejected padding ABI");
typedef struct {
    FxRtos *(*state)(void);
    FxPtp *(*ptp)(void);
    void (*command)(const char *,char *);
    int32_t (*format)(char *,uint64_t,const char *,const void *);
    int32_t (*create)(const FxRtosNativeTask *);
    int32_t (*resume)(int32_t);
    int32_t (*delay)(uint32_t);
    /* Optional programmable USB debug binary-staging callbacks (op = 9). */
    void *(*allocate)(uint32_t,uint32_t);
    void (*release)(void *);
    int32_t (*mmu_attributes)(uint64_t,uint32_t *);
    int32_t (*mmu_protect)(uint64_t,uint64_t,uint32_t);
    void (*mmu_invalidate)(void);
    /* Pure-data ROM MMU addresses used by Core when mmu_attributes/mmu_protect are NULL (v4). */
    uintptr_t mmu_ctx,spin_try,spin_unlock,ctx_attributes,ctx_protect;
} FxNativeRtosProfile;
extern const FxNativeRtosProfile fx_native_rtos_profile;
uint32_t fx_rtos_debug(const uint8_t *,uint32_t,uint8_t *,uint32_t *);
uint32_t fx_rtos_request(const uint8_t *,uint32_t,uint8_t *,uint32_t *);
uint32_t fx_rtos_vprintf(const char *,const void *,uintptr_t);
void fx_rtos_revoke(void);
int fx_rtos_quiesced(void);
/* One iteration, also called by the dedicated task. It never executes a job
 * from the USB callback or the core polling task. */
void fx_rtos_worker_step(FxRtos *);
int fx_rtos_read(uint64_t,uint32_t,uint8_t *,uint64_t *);
#endif
