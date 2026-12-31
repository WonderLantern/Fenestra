#include "fenestra_nor_redirect_port.h"
#include "fenestra_core_runtime.h"
#include "native_translation_impl.h"

uintptr_t fx_native_nor_redirect_pointer(uint32_t resource, uintptr_t original) {
    return fx_nor_redirect_resolve(fx_core_nor_redirect(), resource, original);
}
FxResult fx_native_nor_redirect_resource(const FxNorRedirectPort *port, uint32_t operation,
    FxPlatformOwner *owner, uint64_t token, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    FxNorRedirectRegistry *nor = fx_core_nor_redirect();
    if (!nor) return FX_STATE;
    return fx_nor_redirect_resource(nor, port, operation, owner, token, cookie, q, a);
}
uint32_t fx_native_nor_copy_submit(uint32_t channel, uint64_t dst, uint64_t src,
    uint32_t bytes, void *desc, const FxNorCopySubmitPort *port) {
    if (port && (!port->base.source || !port->base.destination)) {
        FxNorCopySubmitPort local = *port;
        if (!local.base.source) local.base.source = fx_native_nor_source;
        if (!local.base.destination) local.base.destination = fx_native_nor_destination;
        return fx_nor_redirect_copy_submit(fx_core_nor_redirect(), &local, channel, dst, src, bytes, desc);
    }
    return fx_nor_redirect_copy_submit(fx_core_nor_redirect(), port, channel, dst, src, bytes, desc);
}
static int in_window(uintptr_t address, uint32_t bytes, uint64_t begin, uint64_t end) {
    return end > begin && address >= begin && address < end && bytes <= end - address;
}
FxResult fx_native_nor_destination(const FxNorCopyPort *p, uintptr_t address, uint32_t bytes) {
    /* Accept cached DDR and its uncached DDR alias; never Flash/MMIO outputs. */
    if (!p || !bytes) return FX_CAPABILITY;
    if (in_window(address, bytes, p->ram_begin, p->ram_end) ||
        in_window(address, bytes, p->alt_ram_begin, p->alt_ram_end)) return FX_OK;
    return FX_CAPABILITY;
}
static int pa_in_any_window(const FxNorCopyPort *p, uint64_t pa, uint32_t bytes) {
    return in_window((uintptr_t)pa, bytes, p->ram_begin, p->ram_end) ||
           in_window((uintptr_t)pa, bytes, p->alt_ram_begin, p->alt_ram_end);
}
FxResult fx_native_nor_source(const FxNorCopyPort *p, uintptr_t address, uint32_t bytes, uint64_t *source, uint32_t *actual) {
    *source = 0u; *actual = 0u;
    if (!p || !bytes || address > UINTPTR_MAX - bytes) return FX_ARGUMENT;
    uint64_t par = fx_translation_probe(address, FX_TRANSLATE_EL1_READ);
    uint64_t physical = (par & UINT64_C(0x0000fffffffff000)) | (address & 4095u);
    uint32_t take = (uint32_t)(4096u - (address & 4095u));
    if (take > bytes) take = bytes;
    if ((par & 1u) || !pa_in_any_window(p, physical, take))
        return FX_CAPABILITY;
    /* Coalesce consecutive physically contiguous 4 KiB RAM pages into one DMA burst (P1-15). */
    while (take < bytes) {
        uintptr_t next_va = address + take;
        uint32_t step = bytes - take;
        if (step > 4096u) step = 4096u;
        uint64_t next_par = fx_translation_probe(next_va, FX_TRANSLATE_EL1_READ);
        uint64_t next_pa = next_par & UINT64_C(0x0000fffffffff000);
        if ((next_par & 1u) || next_pa != physical + take ||
            !pa_in_any_window(p, next_pa, step))
            break;
        take += step;
    }
    *source = physical; *actual = take; return FX_OK;
}
