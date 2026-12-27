#ifndef FENESTRA_CORE_PORT_H
#define FENESTRA_CORE_PORT_H

#define FX_CORE_PORT_ABI 4
#define FX_CORE_PORT_MAGIC 0x31504e46
#define FX_CORE_PORT_HEADER_BYTES 144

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

/* FxCorePort v4 (Wave-5 — true binary thin Port + Core-owned runtime shell):
 * - core_abi[32] pins the canonical semantic Core<->Port v4 descriptor ("FXPORT-ABI-v4:"),
 *   covering every immutable struct crossing Core<->Port via FxPortServicesV4 while all
 *   shared runtime logic (menu, lifecycle, loader, session, worker, observation, safe-format,
 *   NVM guard, platform bindings, card_port_install) lives inside BOOT.BIN Core.
 * - PIE fields describe [0..rx_bytes) RX, [rx_bytes..rx_bytes+rw_file_bytes)
 *   initialized .data, [..rx_bytes+rw_mem_bytes) .bss, compact 32-bit
 *   R_AARCH64_RELATIVE offsets, and dynamic Core IAT symbol hash resolution.
 * - Four PIE-relocated RX pointers: install, attach, dispatch, and immutable
 *   const FxPortServicesV4 *services locked read-only inside [144..rx_bytes). */
typedef struct {
    uint32_t magic,abi,header_bytes,crc32;
    uint8_t application[32],core_abi[32];
    uint32_t rx_bytes,rw_file_bytes,rw_mem_bytes,reloc_offset,reloc_count;
    uint32_t core_import_count,core_import_hashes_offset,core_iat_offset;
    uint64_t install,attach,dispatch,services;
} FxCorePort;

_Static_assert(sizeof(FxCoreExport)==16u,"Core export entry ABI");
_Static_assert(offsetof(FxCorePort,install)==112u,"Port v4 entry ABI");
_Static_assert(offsetof(FxCorePort,services)==136u,"Port v4 services ABI");
_Static_assert(sizeof(FxCorePort)==FX_CORE_PORT_HEADER_BYTES,"Port v4 header ABI");

/* IEEE 802.3 CRC-32 over a Port image skipping the 4-byte crc32 word at [12..16). */
uint32_t fx_core_port_crc32(const void *,uint32_t bytes);
/* Canonical semantic Core<->Port v4 ABI SHA-256 digest. */
void fx_core_port_abi_digest(uint8_t out[32]);
/* Validate an un-relocated PIE Port v4 file against application SHA-256 & core_abi. */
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
