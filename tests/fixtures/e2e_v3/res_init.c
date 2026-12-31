#include "fenestra_resident.h"

static volatile uint32_t g_ctor_cookie = 0u;
static volatile uint32_t g_last_event = 0u;

__attribute__((constructor)) static void init_cookie(void) {
    g_ctor_cookie = 0xC7044242u;
}

static FxResult on_notify(void *ctx, uint32_t ev) {
    (void)ctx;
    g_last_event = ev;
    return FX_OK;
}

int fenestra_native_entry(const FxNativeBootstrap *b, FxNativeExports *out) {
    if (!b || !out || out->bytes < FX_NATIVE_EXPORTS_V1_BYTES) return -1;
    if (g_ctor_cookie != 0xC7044242u) return -2;
    out->abi = FX_RESIDENT_ABI;
    out->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    out->purpose = FX_MODULE_SERVICE;
    out->flags = 0u;
    out->context = (void *)&g_last_event;
    out->notify = on_notify;
    return 0;
}
