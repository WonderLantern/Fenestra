#ifndef FENESTRA_NOR_SDK_H
#define FENESTRA_NOR_SDK_H
#include "fenestra_platform.h"
#include "fenestra_nor.h"

/* camera.nor/v1, DEVICE: q.arg[2] selects QUERY or READ. QUERY takes no
 * payload. READ takes FxNorRead and returns a short, copied reply; advance
 * by reply.bytes. The profile owns geometry. There are no write operations.
 * The source is physical NOR; an already overlaid RAM alias is not accepted.
 * The RTOS/Port must keep the original window stable during each call. */
enum {FX_NOR_QUERY=1u,FX_NOR_READ};
typedef struct {uint64_t offset;uint32_t bytes,reserved;} FxNorRead;
typedef struct {
    uint32_t abi,bytes,operations,max_transfer;
    FxNorGeometry geometry;
    uint8_t application[32];
} FxNorInfo;
_Static_assert(sizeof(FxNorRead)==16u && sizeof(FxNorInfo)==80u,"NOR SDK wire layout");
FxResult fx_native_nor_resource(const FxNorGeometry *,uint32_t,const FxNamedBinding *,
    FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);
#endif
