#ifndef FENESTRA_PORT_COMMON_H
#define FENESTRA_PORT_COMMON_H
#include "fenestra.h"
#include "fenestra_simd.h"
#include "fenestra_file_card.h"
#include "fenestra_loader.h"
#include "fenestra_platform.h"
#include "fenestra_runtime_accounts.h"

/* --- Owned private 39-bit lower VA address space --- */
#define FX_PORT_TABLES 256u
#define FX_PORT_MAP_READ 1u
#define FX_PORT_MAP_WRITE 2u
#define FX_PORT_MAP_EXECUTE 4u
#define FX_PORT_MAP_USER 8u
typedef struct {
    uint64_t (*tables)[512];uint32_t used,capacity,sealed,reserved;
    void *context;int (*owned_identity)(void *,uintptr_t,uint32_t);
} FxPortAddressSpace;
FxResult fx_port_space_init(FxPortAddressSpace *,void *tables,uint32_t capacity,
                            void *context,int (*probe)(void *,uintptr_t,uint32_t));
FxResult fx_port_space_map(FxPortAddressSpace *,uintptr_t,uint32_t bytes,uint32_t flags);
FxResult fx_port_space_map_resolved(FxPortAddressSpace *,uintptr_t,uint32_t bytes,uint32_t flags,
                                    int (*resolve)(void *,uintptr_t,uint32_t,uint64_t *));
FxResult fx_port_space_seal(FxPortAddressSpace *,uintptr_t *root);

/* --- Owned EL1/EL0 architectural execution context --- */
#ifdef far
#undef far
#endif
typedef struct {
    uint32_t magic,version,phase,error,command;int32_t task_id;
    uint32_t frame,invocations,locked,targets;
    uint64_t pool;uint32_t faults,reserved;uint64_t esr,elr,far;
    uint32_t context_checks,context_errors;uint64_t before[9],after[9];
} FxPortExecDiagnostics;
typedef struct FxPortExecContext {
    FxPortExecDiagnostics diagnostics;
    uintptr_t trap_anchor,user_anchor;uint64_t last_spsr,last_elr;
    uint32_t user_entries,user_exits;uint64_t continuation[36];
    uint64_t simd_enabled,simd_reserved;
    _Alignas(16) FxSimdState module_simd;
    uint64_t before_control[2],after_control[2];
} FxPortExecContext;
_Static_assert(sizeof(FxPortExecDiagnostics)==232,"private gate diagnostic prefix");
_Static_assert(offsetof(FxPortExecContext,trap_anchor)==232 && offsetof(FxPortExecContext,user_anchor)==240,"trusted gate anchors");
_Static_assert(offsetof(FxPortExecContext,last_spsr)==248 && offsetof(FxPortExecContext,last_elr)==256,"exception state");
_Static_assert(offsetof(FxPortExecContext,user_entries)==264 && offsetof(FxPortExecContext,user_exits)==268,"EL0 invocation counters");
_Static_assert(offsetof(FxPortExecContext,continuation)==272,"interrupt continuation");
_Static_assert(offsetof(FxPortExecContext,simd_enabled)==FX_MODULE_SIMD_ENABLE_OFFSET,"SIMD capability offset");
_Static_assert(offsetof(FxPortExecContext,module_simd)==FX_MODULE_SIMD_OFFSET,"SIMD continuation offset");
FxResult fx_port_exec_call(FxPortExecContext *,uintptr_t owned_root,int (*operation)(FxPortExecContext *));
void fx_port_private_fault(FxPortExecContext *,uint64_t esr,uint64_t elr,uint64_t far,uint64_t argument);
int fx_port_user_call(uintptr_t entry,const void *api,uintptr_t owned_user_root,uintptr_t stack,FxPortExecContext *);
extern const uint8_t fx_port_user_return[];

/* --- Native RTOS task launcher --- */
typedef struct {
    uint32_t magic,phase,native_error,reserved;
    int32_t id;uint32_t padding;
    uintptr_t stack;uint64_t stack_bytes;
} FxPortTaskScope;
enum { FX_PORT_TASK_EMPTY,FX_PORT_TASK_CREATED,FX_PORT_TASK_RUNNING,FX_PORT_TASK_FAILED };
FxResult fx_port_task_start(FxPortTaskScope *,void (*entry)(void *),void *context,void *stack,uint32_t stack_bytes);
FxResult fx_port_task_start_ex(FxPortTaskScope *,void (*entry)(void *),void *context,void *stack,uint32_t stack_bytes,
                               uint32_t priority,uint32_t processor,uint32_t affinity);
FxResult fx_port_task_delay_ticks(uint32_t ticks);

/* --- Native card file reader scope --- */
typedef struct {
    uint32_t magic,uncertain,native_error;
    int32_t fd;
} FxPortCardScope;
FxResult fx_port_card_files(FxTextFiles *,FxPortCardScope *);

/* --- Module package staging scope --- */
typedef struct {
    FxLoader loader;FxFileCard file;FxPortCardScope native;
    uint32_t attempted;FxResult result;
    char module_path[80];uint8_t digest[32];
    FxFileObserver file_observer;
} FxPortModuleStage;
FxResult fx_port_module_stage(FxPortModuleStage *,const char *native_path,const char *module_path,
                              uint32_t bytes,const uint8_t *digest,uint64_t capabilities,
                              uint8_t *file_buffer,uint32_t file_capacity,
                              uint8_t *package,uint32_t package_capacity,
                              uint8_t *image,uint32_t image_capacity,uint64_t now);
FxResult fx_port_module_stage_memory(FxPortModuleStage *,const char *native_path,const char *module_path,
                                     uint32_t bytes,const uint8_t *digest,uint64_t capabilities,
                                     uint8_t *preloaded,uint32_t preloaded_capacity,
                                     uint8_t *image,uint32_t image_capacity,uint64_t now);

/* --- Native per-module platform services wrapper --- */
typedef struct { FxPlatformOwner platform;FxRuntimeAccounts accounting; } FxPortServices;
FxResult fx_port_services_init(FxPortServices *,uint32_t owner,uint32_t generation,uint32_t capabilities);
FxResult fx_port_service_call(void *,const FxServiceRequest *,FxServiceReply *);
FxResult fx_port_service_stop(void *,uint32_t panic);
#endif
