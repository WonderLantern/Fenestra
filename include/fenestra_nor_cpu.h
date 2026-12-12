#ifndef FENESTRA_NOR_CPU_H
#define FENESTRA_NOR_CPU_H
#include "fenestra_overlay.h"

#define FX_NOR_CPU_PAGE 4096u
#define FX_NOR_CPU_MAX_ROOTS 8u
enum {FX_NOR_CPU_EMPTY,FX_NOR_CPU_PREPARING,FX_NOR_CPU_READY,
      FX_NOR_CPU_MAPPED,FX_NOR_CPU_RESTORED,FX_NOR_CPU_FAILED,FX_NOR_CPU_UNCERTAIN};
typedef struct {
    void *context;
    FxResult (*roots)(void *,uint64_t *,uint32_t,uint32_t *);
    /* query() returns FX_EMPTY specifically when VA is currently unmapped
     * (e.g. native -26), and FX_IO or FX_STALE for other query failures. */
    FxResult (*query)(void *,uint64_t root,uint64_t va,uint64_t *physical,uint32_t *attributes);
    FxResult (*read)(void *,uint64_t va,void *,uint32_t);
    FxResult (*physical)(void *,uintptr_t,uint64_t *);
    FxResult (*unmap)(void *,uint64_t root,uint64_t va);
    FxResult (*map)(void *,uint64_t root,uint64_t va,uint64_t physical,uint32_t attributes);
    FxResult (*sync)(void *,uintptr_t ram,uint32_t bytes,uint32_t instructions);
    /* Executes body once serialized against native MMU writers and the NOR
     * worker during prepare-phase root queries and page reads. */
    FxResult (*snapshot)(void *,FxResult (*body)(void *),void *);
    /* Executes body once with all native table writers excluded, peer CPUs
     * parked, and this CPU's IRQs masked. No module callback is passed here. */
    FxResult (*transaction)(void *,FxResult (*body)(void *),void *);
    /* Excludes retained Core/Port/Loader, stacks and coordination code. */
    FxResult (*target)(void *,uint64_t va,uint32_t bytes);
    /* Optional: reports free MMU L3 table pool pages before splitting 2 MiB blocks. */
    uint32_t (*free_tables)(void *);
} FxNorCpuPort;
typedef struct {uint64_t physical;uint32_t attributes,touched;} FxNorCpuOld;
typedef struct {uint64_t physical;} FxNorCpuPage;
typedef struct {
    FxNorCpuPort port;FxOverlayMemory memory;FxOverlayAllocation allocation;
    uint64_t address,page_address;uint32_t bytes,pages,root_count,prepared,phase;
    uint64_t *roots;FxNorCpuOld *old;FxNorCpuPage *page;uint8_t *image;
    const uint8_t *replacement;uint8_t expected[32];FxSha256 hash;
    FxResult error,rollback_error;uint32_t escaped;
} FxNorCpuImage;
/* Replacement bytes are immutable and retained with this job until reboot
 * after first publication. The job itself and its Port have the same lifetime.
 * No original data is written; only complete owned RAM pages are mapped. */
FxResult fx_nor_cpu_begin(FxNorCpuImage *,FxNorCpuPort,FxOverlayMemory,
    uint64_t address,const void *replacement,uint32_t bytes,const uint8_t original_sha256[32]);
FxResult fx_nor_cpu_step(FxNorCpuImage *,uint32_t budget);
FxResult fx_nor_cpu_publish(FxNorCpuImage *);
FxResult fx_nor_cpu_restore(FxNorCpuImage *);
FxResult fx_nor_cpu_cancel(FxNorCpuImage *);
#endif
