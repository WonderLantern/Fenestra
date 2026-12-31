#ifndef FENESTRA_PORT_WORKER_H
#define FENESTRA_PORT_WORKER_H
#include "port_common.h"
#include "fenestra_api.h"
#include "fenestra_exec.h"
#include "fenestra_accounting.h"
#include "fenestra_services.h"
#include "fenestra_worker_wait.h"

/* --- Owned EL0 module session --- */
FxResult fx_port_session_layout(uint32_t package_bytes,uint32_t image_bytes,FxExecLayout *);
FxResult fx_port_session_layout_stacks(uint32_t package_bytes,uint32_t image_bytes,FxModuleStacks,FxExecLayout *);
typedef struct FxPortModuleSession FxPortModuleSession;
FxResult fx_port_session_account(FxPortModuleSession *,FxAccountRow *);
FxResult fx_port_session_file_observer(FxPortModuleSession *,FxFileObserver);
typedef struct {
    void *api,*exchange,*kernel_stack;uint32_t exchange_bytes,stack_bytes;
    const FxModule *module;void *image;uint32_t image_bytes;
} FxPortSessionBuffers;
FxResult fx_port_session_init(void *allocation,uint32_t bytes,uint32_t package_bytes,uint32_t image_bytes,
                              FxPortModuleSession **,FxPortSessionBuffers *);
FxResult fx_port_session_init_stacks(void *allocation,uint32_t bytes,uint32_t package_bytes,uint32_t image_bytes,
                                     FxModuleStacks,FxPortModuleSession **,FxPortSessionBuffers *);
FxResult fx_port_session_load(FxPortModuleSession *,const char *native_path,const char *logical_path,
                              uint32_t module_bytes,const uint8_t *digest,uint64_t capabilities);
FxResult fx_port_session_load_preloaded(FxPortModuleSession *,const char *native_path,const char *logical_path,
                                        uint32_t module_bytes,const uint8_t *digest,uint64_t capabilities,
                                        uint8_t *preloaded,uint32_t preloaded_capacity,FxIndexMemory preloaded_mem);
FxResult fx_port_session_invoke(FxPortModuleSession *,uint32_t budget_ms,int *module_result);
FxResult fx_port_session_invoke_grace(FxPortModuleSession *,uint64_t deadline_ms,int *module_result);
int fx_port_session_pending(const FxPortModuleSession *);
FxResult fx_port_session_close(FxPortModuleSession *);
const FxPortExecDiagnostics *fx_port_session_diagnostics(const FxPortModuleSession *);

/* --- Native module worker lifecycle --- */
typedef struct FxPortModuleWorker FxPortModuleWorker;
enum {FX_PORT_WORKER_EMPTY,FX_PORT_WORKER_LOADING,FX_PORT_WORKER_ACTIVE,
      FX_PORT_WORKER_STOPPING,FX_PORT_WORKER_QUIESCED,FX_PORT_WORKER_FAULT,FX_PORT_WORKER_FINISHED};
uint32_t fx_port_worker_bytes(void);
FxResult fx_port_worker_start(void *worker_allocation,uint32_t worker_bytes,
                              void *session_allocation,uint32_t session_bytes,
                              const FxDiscoveredModule *,uint32_t owner,uint32_t generation,
                              uint32_t verified_capabilities,FxServiceBackend,
                              FxPortModuleWorker **out);
FxResult fx_port_worker_start_wait(void *worker_allocation,uint32_t worker_bytes,
                                   void *session_allocation,uint32_t session_bytes,
                                   const FxDiscoveredModule *,uint32_t owner,uint32_t generation,
                                   uint32_t verified_capabilities,FxServiceBackend,
                                   FxWorkerWait *ready_wait,FxPortModuleWorker **out);
FxResult fx_port_worker_start_preloaded(void *worker_allocation,uint32_t worker_bytes,
                                        void *session_allocation,uint32_t session_bytes,
                                        const FxDiscoveredModule *,uint32_t owner,uint32_t generation,
                                        uint32_t verified_capabilities,FxServiceBackend,
                                        FxWorkerWait *ready_wait,uint8_t *preloaded,
                                        uint32_t preloaded_capacity,FxIndexMemory preloaded_mem,
                                        FxPortModuleWorker **out);
FxResult fx_port_worker_action(FxPortModuleWorker *,uint32_t action);
void fx_port_worker_shutdown(FxPortModuleWorker *);
int fx_port_worker_quiesced(const FxPortModuleWorker *);
uint32_t fx_port_worker_phase(const FxPortModuleWorker *);
uint32_t fx_port_worker_error(const FxPortModuleWorker *);
const char *fx_port_worker_identity(const FxPortModuleWorker *);
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *);
int fx_port_worker_image_region(const FxPortModuleWorker *, const uint8_t **start, uint32_t *size,
                                uint32_t *entry_offset, uint32_t *package_bytes);

/* --- Stack-pivot trampoline & reusable EL0 worker pool (Wave-6) --- */
#if defined(__aarch64__)
void fx_port_call_on_stack(void (*fn)(void *),void *arg,void *stack_top);
#else
static inline void fx_port_call_on_stack(void (*fn)(void *),void *arg,void *stack_top) {
    (void)stack_top;
    if(fn)fn(arg);
}
#endif
FxResult fx_port_worker_init_pooled(void *worker_allocation,uint32_t worker_bytes,
                                    void *session_allocation,uint32_t session_bytes,
                                    const FxDiscoveredModule *,uint32_t owner,uint32_t generation,
                                    uint32_t verified_capabilities,FxServiceBackend,
                                    FxWorkerWait *ready_wait,uint8_t *preloaded,
                                    uint32_t preloaded_capacity,FxIndexMemory preloaded_mem,
                                    FxPortModuleWorker **out);
void fx_port_worker_run_inline(FxPortModuleWorker *,uint32_t auto_reclaim);
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *);
void *fx_port_worker_stack_top(const FxPortModuleWorker *);
void fx_port_worker_clear_magic(FxPortModuleWorker *);

enum { FX_PORT_POOL_SLOTS = 8u, FX_PORT_POOL_SHELL_STACK = 8192u };
typedef struct FxPortWorkerPool FxPortWorkerPool;
typedef struct {
    FxPortModuleWorker *worker;
    void *session_alloc;
    uint32_t session_bytes;
    FxPortServices *services;
    uint32_t auto_reclaim;
    uint32_t ui_registered;
    uint32_t slot_id;
    FxIndexMemory alloc_mem;
    void (*on_reclaim)(void *ctx,uint32_t slot_id,const char *id,uint32_t final_phase,uint32_t final_err,
                       int retain_svc,FxPortServices *services);
    void *on_reclaim_ctx;
} FxPortPoolJob;
typedef struct {
    uint32_t capacity,busy,tasks_created,jobs_completed,jobs_reclaimed;
} FxPortPoolStats;
/* Fail-closed predicate: returns nonzero if an owner holds any persistent
 * native/platform resource that must survive EL0 FX_LIFE_FINISH until shutdown. */
static inline int fx_port_owner_has_persistent_state(const FxPlatformOwner *ow) {
    if (!ow) return 0;
    return ow->nor_auto_cookie != 0u ||
           ow->binding_count != 0u ||
           ow->bindings.active != 0u ||
           atomic_load_explicit(&ow->bindings.declarations, memory_order_acquire) != 0u ||
           atomic_load_explicit(&ow->native_ui, memory_order_acquire) != 0u ||
           atomic_load_explicit(&ow->extensions, memory_order_acquire) != 0u ||
           atomic_load_explicit(&ow->tick_subscriptions, memory_order_acquire) != 0u ||
           ow->capacity_watches != 0 ||
           ow->native_resources != 0 ||
           atomic_load_explicit(&ow->provider_contexts, memory_order_acquire) != 0 ||
           atomic_load_explicit(&ow->ui_documents, memory_order_acquire) != 0;
}
static inline void fx_port_owner_unbind_worker(FxPlatformOwner *ow) {
    if (!ow) return;
    atomic_store_explicit(&ow->wake_callback, 0u, memory_order_seq_cst);
    ow->wake_context = 0;
    ow->module_image = 0;
    ow->module_bytes = 0u;
    ow->module_segment_count = 0u;
}
static inline void fx_port_copy_id(char dst[FX_MODULE_ID_BYTES], const char *src) {
    for (uint32_t k = 0u; k < FX_MODULE_ID_BYTES; ++k) dst[k] = 0;
    if (!src) return;
    for (uint32_t k = 0u; k + 1u < FX_MODULE_ID_BYTES && src[k]; ++k)
        dst[k] = src[k];
}

FxPortWorkerPool *fx_port_pool_create(uint32_t max_slots,FxIndexMemory mem,FxWorkerWait *done_wait);
FxResult fx_port_pool_submit(FxPortWorkerPool *pool,const FxPortPoolJob *job);
uint32_t fx_port_pool_busy_count(const FxPortWorkerPool *pool);
void fx_port_pool_stats(const FxPortWorkerPool *pool,FxPortPoolStats *out);
void fx_port_pool_shutdown(FxPortWorkerPool *pool);
void fx_port_pool_destroy(FxPortWorkerPool *pool);
#endif
