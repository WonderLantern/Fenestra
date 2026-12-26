#include "fenestra_core_port.h"
#include "fenestra_port_services.h"
#include <assert.h>
#include <string.h>

enum { RX_BYTES=4096, RW_FILE_BYTES=16, RW_MEM_BYTES=64, RELOC_COUNT=4, IMPORT_COUNT=3 };
enum { FILE_DATA=RX_BYTES+RW_FILE_BYTES, PORT_BYTES=FILE_DATA+RELOC_COUNT*4 };

static void make_port_image(uint8_t buf[PORT_BYTES], FxCorePort *out_hdr) {
    memset(buf, 0x3cu, PORT_BYTES);
    FxCorePort port = {
        .magic = FX_CORE_PORT_MAGIC, .abi = FX_CORE_PORT_ABI, .header_bytes = sizeof(port),
        .crc32 = 0u,
        .rx_bytes = RX_BYTES, .rw_file_bytes = RW_FILE_BYTES, .rw_mem_bytes = RW_MEM_BYTES,
        .reloc_offset = FILE_DATA, .reloc_count = RELOC_COUNT,
        .core_import_count = IMPORT_COUNT, .core_import_hashes_offset = 1024u, .core_iat_offset = RX_BYTES + 16u,
        .install = 256u, .attach = 264u, .dispatch = 272u, .services = 512u
    };
    memset(port.application, 0xa5, sizeof(port.application));
    fx_core_port_abi_digest(port.core_abi);
    FxPortServicesV3 svc;
    memset(&svc, 0, sizeof(svc));
    svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = (uint32_t)sizeof(svc);
    memcpy(buf + port.services, &svc, sizeof(svc));
    uint32_t relocs[RELOC_COUNT];
    for (uint32_t i = 0u; i < RELOC_COUNT; ++i) relocs[i] = (uint32_t)offsetof(FxCorePort, install) + i * 8u;
    memcpy(buf + FILE_DATA, relocs, sizeof(relocs));
    memcpy(buf, &port, sizeof(port));
    port.crc32 = fx_core_port_crc32(buf, PORT_BYTES);
    memcpy(buf, &port, sizeof(port));
    if (out_hdr) *out_hdr = port;
}

static void restamp(uint8_t buf[PORT_BYTES], const FxCorePort *hdr) {
    FxCorePort copy = *hdr;
    copy.crc32 = 0u;
    memcpy(buf, &copy, sizeof(copy));
    copy.crc32 = fx_core_port_crc32(buf, PORT_BYTES);
    memcpy(buf, &copy, sizeof(copy));
}

int main(void) {
    uint8_t buf[PORT_BYTES];
    FxCorePort original;
    make_port_image(buf, &original);
    const FxCorePort *view = (const FxCorePort *)(const void *)buf;
    assert(sizeof(FxCorePort) == 144u);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_OK);
    assert(fx_core_port_validate(view, PORT_BYTES, original.core_abi, original.core_abi) == FX_INTEGRITY);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.application) == FX_INTEGRITY);
    assert(fx_core_port_validate(view, sizeof(original), original.application, original.core_abi) == FX_ARGUMENT);

    /* Body bit-flip outside header MUST be rejected by whole-image CRC-32 (P0-01). */
    buf[300] ^= 0x01u;
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_INTEGRITY);
    buf[300] ^= 0x01u;
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_OK);

    /* Corrupted CRC-32 field itself MUST be rejected. */
    FxCorePort port = original;
    port.crc32 ^= 1u;
    memcpy(buf, &port, sizeof(port));
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_INTEGRITY);

    /* Restamped header with invalid ABI or bounds MUST fail closed on the exact check. */
    port = original; ++port.abi; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_INTEGRITY);
    port = original; port.install = 0u; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    port = original; port.dispatch = RX_BYTES; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    /* Services pointer misaligned, zero, or overflowing RX MUST fail closed with FX_BOUNDS. */
    port = original; port.services = 0u; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    port = original; port.services += 4u; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    port = original; port.services = RX_BYTES - 8u; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    /* Bad FxPortServicesV3 ABI version inside RX MUST fail closed with FX_INTEGRITY. */
    make_port_image(buf, &original);
    buf[original.services] ^= 1u;
    restamp(buf, &original);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_INTEGRITY);
    /* IAT outside RW or misaligned MUST fail closed. */
    make_port_image(buf, &original);
    port = original; port.core_iat_offset = RX_BYTES - 8u; restamp(buf, &port);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_BOUNDS);
    /* Unaligned relocation offset MUST fail closed with FX_INTEGRITY. */
    make_port_image(buf, &original);
    uint32_t bad_rel = 113u;
    memcpy(buf + FILE_DATA, &bad_rel, 4u);
    restamp(buf, &original);
    assert(fx_core_port_validate(view, PORT_BYTES, original.application, original.core_abi) == FX_INTEGRITY);

    /* Dynamic IAT resolution (SL-33): sorted binary search resolves hits & fails closed on miss/unsorted. */
    static const int a = 1, b = 2, c = 3;
    FxCoreExport exports[3] = {{UINT64_C(0x10), &a}, {UINT64_C(0x50), &b}, {UINT64_C(0x90), &c}};
    uint64_t want[2] = {UINT64_C(0x90), UINT64_C(0x10)};
    const void *iat[2] = {0, 0};
    assert(fx_core_port_resolve_iat(exports, 3u, want, 2u, iat) == FX_OK);
    assert(iat[0] == &c && iat[1] == &a);
    want[1] = UINT64_C(0x77);
    assert(fx_core_port_resolve_iat(exports, 3u, want, 2u, iat) == FX_CAPABILITY);
    FxCoreExport unsorted[2] = {{UINT64_C(0x50), &b}, {UINT64_C(0x10), &a}};
    want[1] = UINT64_C(0x10);
    assert(fx_core_port_resolve_iat(unsorted, 2u, want, 2u, iat) == FX_INTEGRITY);
    return 0;
}
