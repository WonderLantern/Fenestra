#ifndef FENESTRA_INTERNAL_NATIVE_RESOURCES_INTERNAL_H
#define FENESTRA_INTERNAL_NATIVE_RESOURCES_INTERNAL_H
#include "fenestra_resources.h"
#include "fenestra_capacity.h"
#include "fenestra_slot_pool.h"
#include "fenestra_memory.h"

typedef struct {
    void *address;
    uint64_t token;
    uint32_t bytes, released, escaped;
    FxCapacityClaim claim;
} FxResBuffer;

typedef struct {
    int32_t fd;
    uint32_t uncertain, mode, directory;
    uint64_t id;
    FxCapacityClaim claim;
} FxResFile;

typedef struct {
    int32_t id;
    uint32_t released, escaped, uncertain;
    uint64_t token;
    uintptr_t context, set, set_irq;
    FxPlatformOwner *owner;
    FxCapacityClaim claim;
} FxResEvent;

typedef struct FxNativeMappingLease FxResMapping;
struct FxNativeMappingLease {
    FxResMapping *next;
    uint64_t token, address, physical, bytes;
    uintptr_t table;
    uint32_t released, root;
    uint64_t writer_lock;
    FxCapacityClaim claim;
};

typedef struct {
    uint32_t revoked;
    uint64_t buffer_bytes;
    FxSlotBudget budget;
    FxSlotPool buffer, file, event, mapping;
    FxAccountRow *metadata, *buffers, *files, *events, *mappings;
} FxResState;

/* Shared resource-pool helpers owned by src/native_resources.c. */
uintptr_t fxi_res_native(const FxPlatformOwner *o, const char *name);
FxResult fxi_res_slot(FxPlatformOwner *o, FxSlotPool *pool, void **out, uint64_t *token);
FxResult fxi_res_retain_object(FxSlotPool *pool, uint64_t token, FxAccountRow *row, uint64_t bytes);
FxResult fxi_res_release_object(FxSlotPool *pool, uint64_t token, FxAccountRow *row, uint64_t bytes);
void fxi_res_acquired(FxAccountRow *row, uint64_t bytes);
FxResult fxi_res_close_file(FxPlatformOwner *o, FxResState *s, FxResFile *f, FxServiceReply *a);

/* Card file path normalization & extended file operations (src/native_res_files.c). */
int fxi_res_card_path(char out[280], const char name[64]);
FxResult fxi_res_extended_file_call(FxPlatformOwner *o, FxResState *s,
                                    const FxServiceRequest *q, FxServiceReply *a);

/* MMU mapping lease service (src/native_res_mapping.c). */
FxResult fxi_res_mapping_call(FxPlatformOwner *o, FxResState *s,
                              const FxServiceRequest *q, FxServiceReply *a);

/* RTOS event service & IRQ mailbox (src/native_res_events.c). */
FxResult fxi_res_event_delete(FxPlatformOwner *o, FxResState *s, FxResEvent *e, FxServiceReply *a);
FxResult fxi_res_event_call(FxPlatformOwner *o, FxResState *s,
                            const FxServiceRequest *q, FxServiceReply *a);
#endif
