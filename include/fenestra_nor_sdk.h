#ifndef FENESTRA_NOR_SDK_H
#define FENESTRA_NOR_SDK_H
#include "fenestra_platform.h"
#include "fenestra_nor.h"

/* camera.nor/v1, DEVICE: q.arg[2] selects QUERY or READ. QUERY takes no
 * payload. READ takes FxNorRead and returns a short, copied reply; advance
 * by reply.bytes. The profile owns geometry. There are no write operations.
 * The source is physical NOR; an already overlaid RAM alias is not accepted.
 * Reads poll the original worker's request mutex, then check the mapping.
 * They return BUSY on contention, without issuing controller commands. */
enum {FX_NOR_QUERY=1u,FX_NOR_READ};
typedef struct {uint64_t offset;uint32_t bytes,reserved;} FxNorRead;
typedef struct {
    uint32_t abi,bytes,operations,max_transfer;
    FxNorGeometry geometry;
    uint8_t application[32];
} FxNorInfo;
_Static_assert(sizeof(FxNorRead)==16u && sizeof(FxNorInfo)==80u,"NOR SDK wire layout");
/* Port-owned, immutable for the entire boot. camera.nor.window/v1 exposes
 * window as a read-only native TABLE (not a portable wire payload). Native
 * adapters may borrow it as FxOverlayRangeIO {window,fx_nor_window_read};
 * all modules then verify/compose against the same original provider. */
#define FX_NOR_BULK_MAX_BYTES (256u * 1024u)
#define FX_NOR_READ_MAX_WORDS 1024u
typedef struct {FxNorWindow window;FxNorGuard guard;} FxNorNative;
FxResult fx_native_nor_read_words(void *,uint64_t,uint64_t,uint32_t *,uint32_t);
FxResult fx_native_nor_bulk_read(const void *,uint64_t offset,void *destination,uint32_t bytes,uint32_t *actual);
/* camera.nor.api/v1: read-only native TABLE. The SDK binding descriptor
 * exposes its address; check abi and bytes before using its typed callbacks.
 * This is the native AArch64 C ABI, not a serialized host message. Append
 * future fields; never change existing signatures in version 1. Both Ports
 * expose this same Core table, so modules need not link a private NOR stack. */
typedef struct {
    uint32_t abi,bytes;
    FxResult (*region)(const void *,uint32_t,const uint8_t [32],FxOverlayRangeRegion *);
    FxResult (*ranges_init)(FxOverlayRangeView *,const void *,uint32_t,const FxOverlayRangeOriginal *,const FxOverlayRangeIO *);
    FxResult (*ranges_verify)(FxOverlayRangeView *,void *,uint32_t);
    FxResult (*window_read)(void *,uint64_t,void *,uint32_t,uint32_t *);
    FxResult (*view_init)(FxNorView *,FxOverlayRangeIO,uint64_t,uint64_t,const uint8_t [32],
                         const FxOverlayRangeView *const *,uint32_t,FxNorFragment *,uint32_t,uint32_t *);
    FxResult (*view_read)(const FxNorView *,uint64_t,void *,uint32_t,uint32_t *);
    FxResult (*view_apply)(const FxNorView *,uint64_t,void *,uint32_t);
    FxResult (*store_init)(FxNorStore *,FxOverlayRangeIO,uint64_t,uint64_t);
    FxResult (*publish)(FxNorStore *,uint64_t,FxNorSnapshot *,uint64_t *);
    FxResult (*open)(FxNorStore *,FxNorReadLease *);
    FxResult (*read)(const FxNorReadLease *,uint64_t,void *,uint32_t,uint32_t *);
    FxResult (*apply)(const FxNorReadLease *,uint64_t,void *,uint32_t);
    FxResult (*close)(FxNorReadLease *);
    FxResult (*collect)(FxNorStore *,FxNorSnapshot *);
    FxResult (*image_begin)(FxNorImage *,FxNorStore *,uint64_t,uint32_t,FxOverlayMemory);
    FxResult (*image_step)(FxNorImage *,uint32_t);
    FxResult (*image_borrow)(FxNorImage *,const uint8_t **,uint32_t *);
    FxResult (*image_cancel)(FxNorImage *);
    FxResult (*image_finish)(FxNorImage *);
} FxNorApi;
extern const FxNorApi fx_native_nor_api;
_Static_assert(sizeof(FxNorWindow)==48u && sizeof(FxNorApi)==160u,"native NOR API layout");
FxResult fx_native_nor_resource(const FxNorNative *,uint32_t,const FxNamedBinding *,
    FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
