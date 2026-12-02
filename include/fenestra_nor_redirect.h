#ifndef FENESTRA_NOR_REDIRECT_H
#define FENESTRA_NOR_REDIRECT_H
#include "fenestra_nor_sdk.h"

/* camera.nor.redirect/v1. A scoped resource-pointer override, not a global
 * address-space overlay. The caller is the return PC of an original direct
 * BL to the resource getter. No wildcard caller or resource is accepted.
 * A module must select a read-only consumer, not a settings/update consumer.
 * Payload is a complete resource image assembled using the range API; its
 * byte ranges and content remain module-defined. */
enum {FX_NOR_REDIRECT_QUERY,FX_NOR_REDIRECT_BEGIN,FX_NOR_REDIRECT_FEED,
      FX_NOR_REDIRECT_VERIFY,FX_NOR_REDIRECT_COMMIT,FX_NOR_REDIRECT_RESTORE,
      FX_NOR_REDIRECT_CANCEL,FX_NOR_REDIRECT_STATUS,
      FX_NOR_REDIRECT_DESCRIBE,FX_NOR_REDIRECT_CALLERS};
enum {FX_NOR_REDIRECT_IDLE,FX_NOR_REDIRECT_UPLOADING,FX_NOR_REDIRECT_VERIFYING,
      FX_NOR_REDIRECT_READY,FX_NOR_REDIRECT_PUBLISHED,FX_NOR_REDIRECT_RESTORED,
      FX_NOR_REDIRECT_FAILED};
#ifndef FX_NOR_REDIRECT_BUDGET
#define FX_NOR_REDIRECT_BUDGET (UINT64_C(128)*1024u*1024u)
#endif
#ifndef FX_NOR_REDIRECT_BUCKETS
#define FX_NOR_REDIRECT_BUCKETS 64u
#endif
_Static_assert(FX_NOR_REDIRECT_BUCKETS &&
    !(FX_NOR_REDIRECT_BUCKETS&(FX_NOR_REDIRECT_BUCKETS-1u)),"NOR redirect buckets must be a power of two");
typedef struct {
    uint64_t caller,original_pointer,source_offset;
    uint32_t resource,bytes;
    uint8_t original_sha256[32],replacement_sha256[32];
} FxNorRedirectSpec;
typedef struct {uint32_t offset,bytes;} FxNorRedirectFeed;
/* DESCRIBE takes a resource ID; CALLERS takes a starting list index.
 * Both return copied data. Callers are reachable sites, not safety approvals. */
typedef struct {uint32_t value,reserved;} FxNorRedirectIndex;
typedef struct {
    uint64_t original_pointer,source_offset;
    uint32_t resource,bytes;
} FxNorRedirectDescription;
typedef struct {
    uint32_t abi,bytes,operations,max_feed;
    uint64_t budget,used;
} FxNorRedirectInfo;
typedef struct {
    uint32_t abi,bytes,phase,uploaded,verified,error;
    uint64_t hits;
} FxNorRedirectStatus;
_Static_assert(sizeof(FxNorRedirectSpec)==96u && sizeof(FxNorRedirectStatus)==32u,"NOR redirect wire");
_Static_assert(sizeof(FxNorRedirectIndex)==8u && sizeof(FxNorRedirectDescription)==24u,"NOR redirect query wire");

/* The independently verified original descriptor getter writes bytes 0..27.
 * Resource length and selected bank length are distinct 32-bit fields.
 * The caller zeroes padding before invoking it.
 * cache is a shared original pointer; it is never changed by this adapter. */
typedef struct {
    uint64_t cache,rom;
    uint32_t offset,bytes,group_bytes,padding;
} FxNorResourceInfo;
typedef struct {
    const FxNorWindow *window;
    uint32_t (*describe)(uint32_t,FxNorResourceInfo *);
    const uint64_t *callers;
    uint32_t caller_count,max_resource;
} FxNorRedirectPort;

typedef struct FxNorRedirectNode FxNorRedirectNode;
typedef struct {
    _Atomic(FxNorRedirectNode *) head[FX_NOR_REDIRECT_BUCKETS];
    _Atomic uint32_t writer;
    _Atomic uint64_t used;
} FxNorRedirectRegistry;
/* Registry, published nodes, owner and returned RAM all survive to reboot.
 * Restore/stop closes future resolution, never frees an escaped pointer.
 * Reader performs no allocation, lock, source read, hash or native call. */
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *,uint32_t resource,
                                 uint64_t caller,uintptr_t original);
FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *,const FxNorRedirectPort *,
    uint32_t,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
uintptr_t fx_native_nor_redirect_pointer(uint32_t,uint64_t,uintptr_t);
FxResult fx_native_nor_redirect_resource(const FxNorRedirectPort *,uint32_t,
    FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
