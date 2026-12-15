#ifndef FENESTRA_CORE_PORT_H
#define FENESTRA_CORE_PORT_H

#define FX_CORE_PORT_ABI 2
#define FX_CORE_PORT_MAGIC 0x31504e46

/* Function slots use AAPCS64. Profile slots point to immutable structures.
 * Change either kind of slot only with an ABI revision. */
#define FX_CORE_PORT_IMPORTS(X) \
    X(fx_native_hooks,0) \
    X(fx_native_module_fault,1) \
    X(fx_native_apps_domain,2) \
    X(fx_native_mappings,4) \
    X(fx_native_module_loaded,6) \
    X(fx_native_module_bus,8) \
    X(fx_native_ui_dispatch_domain,10) \
    X(fx_native_apps_flush_native,12) \
    X(fx_native_ui_flush_owner,13)
#define FX_CORE_PORT_PROFILES(X) \
    X(fx_native_display_profile,fx_core_port_display,FxNativeDisplayProfile,3) \
    X(fx_native_linux_profile,fx_core_port_linux,FxNativeLinuxProfile,5) \
    X(fx_native_ptp_profile,fx_core_port_ptp,FxNativePtpProfile,7) \
    X(fx_native_rtos_profile,fx_core_port_rtos,FxNativeRtosProfile,9) \
    X(fx_native_ui_dispatch_profile,fx_core_port_ui,FxNativeUiDispatchProfile,11)
#define FX_CORE_PORT_IMPORT_COUNT 14
#define FX_CORE_PORT_IMPORT_OFFSET 136
#define FX_CORE_PORT_HEADER_BYTES 248

#ifndef __ASSEMBLER__
#include "fenestra_card_payload.h"

typedef struct {
    uint64_t hash;
    const void *addr;
} FxCoreExport;

typedef struct {
    uintptr_t core_rx_begin, core_rx_end;
    uintptr_t core_rw_begin, core_rw_end;
    uintptr_t port_rx_begin, port_rx_end;
    uintptr_t port_rw_begin, port_rw_end;
} FxImageBounds;

/* FxCorePort v2 (SL-04 PIE DDR + SL-33 semantic ABI decoupling):
 * - core_abi[32] pins the semantic Core<->Port interface (ABI version + struct
 *   sizes), NOT Core's binary SHA-256, so Core bugfixes need zero Port rebuilds.
 * - PIE fields describe [0..rx_bytes) RX, [rx_bytes..rx_bytes+rw_file_bytes)
 *   initialized .data, [..rx_bytes+rw_mem_bytes) .bss, compact 32-bit
 *   R_AARCH64_RELATIVE offsets, and dynamic Core IAT symbol hash resolution. */
typedef struct {
    uint32_t magic,abi,header_bytes,crc32;
    uint8_t application[32],core_abi[32];
    uint32_t rx_bytes,rw_file_bytes,rw_mem_bytes,reloc_offset,reloc_count;
    uint32_t core_import_count,core_import_hashes_offset,core_iat_offset;
    uint64_t install,attach,dispatch;
    uint64_t imports[FX_CORE_PORT_IMPORT_COUNT];
} FxCorePort;

_Static_assert(sizeof(FxCoreExport)==16u,"Core export entry ABI");
_Static_assert(offsetof(FxCorePort,imports)==FX_CORE_PORT_IMPORT_OFFSET,"Port imports ABI");
_Static_assert(sizeof(FxCorePort)==FX_CORE_PORT_HEADER_BYTES,"Port header ABI");

/* IEEE 802.3 CRC-32 over a Port image skipping the 4-byte crc32 word at [12..16). */
uint32_t fx_core_port_crc32(const void *,uint32_t bytes);
/* Canonical semantic Core<->Port ABI SHA-256 digest (SL-33). */
void fx_core_port_abi_digest(uint8_t out[32]);
/* Validate an un-relocated PIE Port file against application SHA-256 & core_abi. */
FxResult fx_core_port_validate(const void *data,uint32_t file_bytes,
                               const uint8_t application[32],const uint8_t core_abi[32]);
/* Resolve sorted Core export hashes into Port's runtime IAT (fail-closed on miss). */
FxResult fx_core_port_resolve_iat(const FxCoreExport *exports,uint32_t export_count,
                                  const uint64_t *import_hashes,uint32_t import_count,
                                  const void **iat_out);
/* Query live PIE DDR RX/RW bounds for both Core and Port. */
void fx_core_image_bounds(FxImageBounds *out);
void fx_universal_core_start(const FxCardPayloadBoot *);
#endif
#endif
