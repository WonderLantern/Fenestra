#include "fenestra_core_port.h"
#include "fenestra_port_services.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_menu.h"
#include "fenestra_memory.h"
#include <stddef.h>

_Static_assert(FX_CORE_PORT_ABI == 4u && FX_PORT_SERVICES_ABI == 4u, "FxCorePort v4 ABI constant sync");
_Static_assert(sizeof(FxNativePage) < 256u && sizeof(FxNativeDescriptor) < 256u &&
               sizeof(FxNativeRow) < 256u && sizeof(FxNativeEvent) < 256u,
               "stock Nikon GUI struct sizes fit in 8-bit lanes");

/* Canonical semantic Core<->Port v4 ABI descriptor (25 uint32_t words = 100 B,
 * read directly from Core's ELF by host/build_card_fenestra.py). Covers every
 * immutable data-profile struct crossing Core<->Port v4 while all runtime state
 * and logic stay inside BOOT.BIN. */
const uint32_t fx_core_abi_descriptor[] = {
    FX_CORE_PORT_ABI,
    (uint32_t)sizeof(FxCorePort),
    (uint32_t)sizeof(FxCardPayloadBoot),
    (uint32_t)sizeof(FxImageBounds),
    (uint32_t)sizeof(FxPortServicesV4),
    (uint32_t)sizeof(FxPortCoreCallbacks),
    (uint32_t)sizeof(FxPortHal),
    (uint32_t)sizeof(FxPortBoardProfile),
    (uint32_t)sizeof(FxPortAboutInfo),
    (uint32_t)sizeof(FxAboutEasterEgg),
    (uint32_t)sizeof(FxPortInstallSpec),
    (uint32_t)sizeof(FxPortRoute),
    (uint32_t)sizeof(FxPortSafeFormatSpec),
    (uint32_t)sizeof(FxPortNvmSpec),
    (uint32_t)sizeof(FxPortNorBoardSpec),
    (uint32_t)sizeof(FxPortObservationProfile),
    (uint32_t)sizeof(FxNamedBinding),
    (uint32_t)sizeof(FxNativeDisplayProfile),
    (uint32_t)sizeof(FxNativeUiDispatchProfile),
    (uint32_t)sizeof(FxNativePtpProfile),
    (uint32_t)sizeof(FxNativeLinuxProfile),
    (uint32_t)sizeof(FxNativeRtosProfile),
    (uint32_t)sizeof(FxNorCpuNativeProfile),
    (uint32_t)sizeof(FxNvmReplaySpec),
    (uint32_t)((sizeof(FxNativePage) & 0xffu) |
               ((sizeof(FxNativeDescriptor) & 0xffu) << 8u) |
               ((sizeof(FxNativeRow) & 0xffu) << 16u) |
               ((sizeof(FxNativeEvent) & 0xffu) << 24u))
};

void fx_core_port_abi_digest(uint8_t out[32]) {
    static const char tag[] = "FXPORT-ABI-v4:";
    uint8_t buf[sizeof(tag) - 1u + sizeof(fx_core_abi_descriptor)];
    memcpy(buf, tag, sizeof(tag) - 1u);
    uint32_t count = (uint32_t)(sizeof(fx_core_abi_descriptor) / sizeof(fx_core_abi_descriptor[0]));
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t v = fx_core_abi_descriptor[i];
        uint32_t off = (uint32_t)(sizeof(tag) - 1u) + i * 4u;
        buf[off + 0u] = (uint8_t)(v & 0xffu);
        buf[off + 1u] = (uint8_t)((v >> 8u) & 0xffu);
        buf[off + 2u] = (uint8_t)((v >> 16u) & 0xffu);
        buf[off + 3u] = (uint8_t)((v >> 24u) & 0xffu);
    }
    fx_sha256(buf, (uint32_t)sizeof(buf), out);
}

static int pie_rx_offset(uint64_t off, uint32_t rx_bytes) {
    return !(off & 3u) && off >= sizeof(FxCorePort) && off <= rx_bytes - 4u;
}

static int pie_rx_struct(uint64_t off, uint32_t size, uint32_t rx_bytes) {
    return !(off & 7u) && off >= sizeof(FxCorePort) && off <= rx_bytes && size <= rx_bytes - off;
}

#if defined(__aarch64__) && defined(__clang__) && \
    (!defined(__BYTE_ORDER__) || __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)
#if __has_builtin(__builtin_arm_rsr64)
#define FX_CORE_PORT_HW_CRC32 1
typedef uint64_t FxPortCrcWord64 __attribute__((__may_alias__));
__attribute__((target("crc"), noinline))
static uint32_t crc32_hw_chunk(uint32_t crc, const uint8_t *p, uint32_t bytes) {
    while (bytes && ((uintptr_t)p & 7u)) { crc = __builtin_arm_crc32b(crc, *p++); --bytes; }
    for (; bytes >= 8u; p += 8u, bytes -= 8u) crc = __builtin_arm_crc32d(crc, *(const FxPortCrcWord64 *)(const void *)p);
    while (bytes--) crc = __builtin_arm_crc32b(crc, *p++);
    return crc;
}
#endif
#endif

static uint32_t crc32_chunk(uint32_t crc, const uint8_t *p, uint32_t bytes) {
#ifdef FX_CORE_PORT_HW_CRC32
    if (bytes && ((__builtin_arm_rsr64("id_aa64isar0_el1") >> 16u) & 15u))
        return crc32_hw_chunk(crc, p, bytes);
#endif
    static const uint32_t tbl[16] = {
        UINT32_C(0x00000000), UINT32_C(0x1db71064), UINT32_C(0x3b6e20c8), UINT32_C(0x26d930ac),
        UINT32_C(0x76dc4190), UINT32_C(0x6b6b51f4), UINT32_C(0x4db26158), UINT32_C(0x5005713c),
        UINT32_C(0xedb88320), UINT32_C(0xf00f9344), UINT32_C(0xd6d6a3e8), UINT32_C(0xcb61b38c),
        UINT32_C(0x9b64c2b0), UINT32_C(0x86d3d2d4), UINT32_C(0xa00ae278), UINT32_C(0xbdbdf21c)
    };
    for (uint32_t i = 0u; i < bytes; ++i) {
        crc ^= p[i];
        crc = (crc >> 4u) ^ tbl[crc & 15u];
        crc = (crc >> 4u) ^ tbl[crc & 15u];
    }
    return crc;
}

uint32_t fx_core_port_crc32(const void *data, uint32_t bytes) {
    const uint8_t *p = (const uint8_t *)data;
    if (!p || bytes < sizeof(FxCorePort)) return 0u;
    uint32_t crc = crc32_chunk(UINT32_C(0xffffffff), p, 12u);
    return ~crc32_chunk(crc, p + 16u, bytes - 16u);
}

static FxResult validate_relocs_and_entries(const uint8_t *raw, const FxCorePort *port,
                                            uint32_t file_data, uint32_t total_mem) {
    const uint8_t *rel = raw + port->reloc_offset;
    const uint32_t ptr_begin = (uint32_t)offsetof(FxCorePort, install);
    const uint32_t ptr_slots = 4u;
    uint32_t hdr_reloc_mask = 0u, prev = 0u;
    for (uint32_t i = 0u; i < port->reloc_count; ++i) {
        uint32_t off;
        uint64_t addend;
        memcpy(&off, rel + (size_t)i * 4u, 4u);
        if ((off & 7u) || off < ptr_begin || off > file_data - 8u || (i && off <= prev))
            return FX_INTEGRITY;
        memcpy(&addend, raw + off, 8u);
        if (addend > total_mem)
            return FX_BOUNDS;
        prev = off;
        if (off < sizeof(FxCorePort)) {
            uint32_t slot = (off - ptr_begin) / 8u;
            if (slot < ptr_slots) hdr_reloc_mask |= (UINT32_C(1) << slot);
        }
    }
    if (hdr_reloc_mask != 0xFu) return FX_INTEGRITY;
    if (!pie_rx_offset(port->install, port->rx_bytes) ||
        !pie_rx_offset(port->attach, port->rx_bytes) ||
        !pie_rx_offset(port->dispatch, port->rx_bytes) ||
        !pie_rx_struct(port->services, (uint32_t)sizeof(FxPortServicesV4), port->rx_bytes))
        return FX_BOUNDS;
    FxPortServicesV4 svc_hdr;
    memcpy(&svc_hdr, raw + port->services, sizeof(svc_hdr));
    if (svc_hdr.abi != FX_PORT_SERVICES_ABI || svc_hdr.bytes < sizeof(FxPortServicesV4))
        return FX_INTEGRITY;
    return FX_OK;
}

FxResult fx_core_port_validate(const void *data, uint32_t file_bytes,
                               const uint8_t application[32], const uint8_t core_abi[32]) {
    if (!data || !application || !core_abi ||
        file_bytes < sizeof(FxCorePort) + 8u || file_bytes > FX_CARD_READ_MAX)
        return FX_ARGUMENT;
    FxCorePort port;
    memcpy(&port, data, sizeof(port));
    if (port.magic != FX_CORE_PORT_MAGIC || port.abi != FX_CORE_PORT_ABI ||
        port.header_bytes != sizeof(port) ||
        port.crc32 != fx_core_port_crc32(data, file_bytes) ||
        memcmp(port.application, application, 32u) || memcmp(port.core_abi, core_abi, 32u))
        return FX_INTEGRITY;
    if (port.rx_bytes < 4096u || (port.rx_bytes & 4095u) || port.rx_bytes > FX_CARD_PIE_MAX_BYTES ||
        (port.rw_file_bytes & 3u) || port.rw_file_bytes > port.rw_mem_bytes ||
        port.rw_mem_bytes > FX_CARD_PIE_MAX_BYTES - port.rx_bytes)
        return FX_BOUNDS;
    uint32_t total_mem = (port.rx_bytes + port.rw_mem_bytes + 4095u) & ~4095u;
    if (!total_mem || total_mem > FX_CARD_PIE_MAX_BYTES) return FX_BOUNDS;
    uint32_t file_data = port.rx_bytes + port.rw_file_bytes;
    if (port.reloc_offset != file_data || port.reloc_offset > file_bytes) return FX_BOUNDS;
    uint32_t rem = file_bytes - port.reloc_offset;
    if ((rem & 3u) || port.reloc_count != rem / 4u) return FX_BOUNDS;
    if (port.core_import_count > 65536u) return FX_BOUNDS;
    uint32_t iat_bytes = port.core_import_count * 8u;
    if (iat_bytes) {
        if ((port.core_import_hashes_offset & 7u) || port.core_import_hashes_offset < sizeof(FxCorePort) ||
            port.core_import_hashes_offset > port.rx_bytes ||
            iat_bytes > port.rx_bytes - port.core_import_hashes_offset)
            return FX_BOUNDS;
        if ((port.core_iat_offset & 7u) || port.core_iat_offset < port.rx_bytes ||
            port.core_iat_offset > port.rx_bytes + port.rw_mem_bytes ||
            iat_bytes > (port.rx_bytes + port.rw_mem_bytes) - port.core_iat_offset)
            return FX_BOUNDS;
    }
    return validate_relocs_and_entries((const uint8_t *)data, &port, file_data, total_mem);
}

FxResult fx_core_port_resolve_iat(const FxCoreExport *exports, uint32_t export_count,
                                  const uint64_t *import_hashes, uint32_t import_count,
                                  const void **iat_out) {
    if (!import_count) return FX_OK;
    if (!exports || !export_count || !import_hashes || !iat_out) return FX_ARGUMENT;
    for (uint32_t i = 1u; i < export_count; ++i) {
        if (exports[i].hash <= exports[i - 1u].hash) return FX_INTEGRITY;
    }
    for (uint32_t i = 0u; i < import_count; ++i) {
        uint64_t want = import_hashes[i];
        uint32_t lo = 0u, hi = export_count;
        const void *found = 0;
        while (lo < hi) {
            uint32_t mid = lo + (hi - lo) / 2u;
            if (exports[mid].hash == want) { found = exports[mid].addr; break; }
            if (exports[mid].hash < want) lo = mid + 1u;
            else hi = mid;
        }
        if (!found) return FX_CAPABILITY;
        iat_out[i] = found;
    }
    return FX_OK;
}

#if defined(FX_UNIVERSAL_CORE)
#include "fenestra_boot_control.h"
#include <stdatomic.h>

/* Writable Core .data globals (unlocked by SL-04 PIE DDR). */
const FxCorePort *fx_active_port = 0;
static FxImageBounds fx_runtime_bounds = {0};
static char fx_active_boot_drive = 'A';

extern const FxCoreExport fx_core_exports[];
extern const uint32_t fx_core_export_count;

char fx_core_boot_drive(void) {
    return fx_active_boot_drive;
}

void fx_core_image_bounds(FxImageBounds *out) {
    if (out) *out = fx_runtime_bounds;
}

static void record_boot_status(uintptr_t control_alias, uint32_t stage, FxResult result) {
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 20u), stage, memory_order_release);
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 24u), (uint32_t)result, memory_order_release);
    atomic_fetch_add_explicit((_Atomic uint32_t *)(control_alias + 36u), 1u, memory_order_release);
}

static int live_rx_code(uintptr_t ptr, uintptr_t port_base, uint32_t rx_bytes) {
    if (rx_bytes < sizeof(FxCorePort) + 4u || port_base > UINTPTR_MAX - rx_bytes) return 0;
    return !(ptr & 3u) && ptr >= port_base + sizeof(FxCorePort) && ptr <= port_base + rx_bytes - 4u;
}

static int live_rx_obj(const void *ptr, uint32_t size, uintptr_t port_base, uint32_t rx_bytes) {
    uintptr_t a = (uintptr_t)ptr;
    if (!ptr || (a & 7u) || rx_bytes < sizeof(FxCorePort) || port_base > UINTPTR_MAX - rx_bytes)
        return 0;
    return a >= port_base + sizeof(FxCorePort) && a <= port_base + rx_bytes &&
           size <= (port_base + rx_bytes) - a;
}

static int live_opt_code(uintptr_t ptr, uintptr_t port_base, uint32_t rx_bytes) {
    return !ptr || live_rx_code(ptr, port_base, rx_bytes);
}

static int live_opt_obj(const void *ptr, uint32_t size, uintptr_t port_base, uint32_t rx_bytes) {
    return !ptr || live_rx_obj(ptr, size, port_base, rx_bytes);
}

static int live_rw_u32(const void *ptr, uintptr_t port_base, uint32_t rx_bytes, uint32_t total_mem) {
    uintptr_t a = (uintptr_t)ptr;
    if (!ptr || (a & 3u) || total_mem <= rx_bytes || port_base > UINTPTR_MAX - total_mem) return 0;
    return a >= port_base + rx_bytes && a <= port_base + total_mem - 4u;
}

static int validate_live_callbacks(uintptr_t port_base, uint32_t rx_bytes, const FxPortCoreCallbacks *cb) {
    return live_opt_code((uintptr_t)cb->allocate, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->release, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->module_fault, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->module_loaded, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->apps_flush_native, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->ui_flush_owner, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->delay_ms, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->now_ms, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->ram_writable, port_base, rx_bytes) &&
           live_opt_code((uintptr_t)cb->patch_ddr, port_base, rx_bytes) &&
           live_opt_obj(cb->card_io, (uint32_t)sizeof(FxCardIO), port_base, rx_bytes) &&
           live_opt_obj(cb->startup_io, (uint32_t)sizeof(FxStartupIO), port_base, rx_bytes) &&
           live_opt_obj(cb->nvm_io, (uint32_t)sizeof(FxNvmVirtualIO), port_base, rx_bytes) &&
           live_opt_obj(cb->observation_io, (uint32_t)sizeof(FxObservationIO), port_base, rx_bytes);
}

static int validate_live_services(uintptr_t port_base, uint32_t rx_bytes, uint32_t total_mem, const FxPortServicesV4 *svc) {
    if (!live_rx_obj(svc, (uint32_t)sizeof(*svc), port_base, rx_bytes)) return 0;
    if (svc->abi != FX_PORT_SERVICES_ABI || svc->bytes < sizeof(*svc)) return 0;
    if (!validate_live_callbacks(port_base, rx_bytes, &svc->callbacks)) return 0;
    if (!live_rx_obj(svc->hal, (uint32_t)sizeof(FxPortHal), port_base, rx_bytes) ||
        !live_rx_obj(svc->board, (uint32_t)sizeof(FxPortBoardProfile), port_base, rx_bytes))
        return 0;
    int has_heap = (svc->callbacks.allocate && svc->callbacks.release) ||
                   (svc->board->heap_allocate && svc->board->heap_release);
    if (!has_heap) return 0;
    if (svc->install) {
        if (!live_rx_obj(svc->install, (uint32_t)sizeof(FxPortInstallSpec), port_base, rx_bytes)) return 0;
        if (!svc->install->route_count || svc->install->route_count > FX_PORT_MAX_ROUTES ||
            !live_rx_obj(svc->install->routes, svc->install->route_count * (uint32_t)sizeof(FxPortRoute), port_base, rx_bytes) ||
            !live_rw_u32(svc->install->phase_word, port_base, rx_bytes, total_mem))
            return 0;
    }
    if (!live_opt_obj(svc->safe_format, (uint32_t)sizeof(FxPortSafeFormatSpec), port_base, rx_bytes) ||
        !live_opt_obj(svc->nvm, (uint32_t)sizeof(FxPortNvmSpec), port_base, rx_bytes) ||
        !live_opt_obj(svc->nor_board, (uint32_t)sizeof(FxPortNorBoardSpec), port_base, rx_bytes) ||
        !live_opt_obj(svc->observation, (uint32_t)sizeof(FxPortObservationProfile), port_base, rx_bytes))
        return 0;
    if (svc->rom_binding_count) {
        if (svc->rom_binding_count > 1024u ||
            !live_rx_obj(svc->rom_bindings, svc->rom_binding_count * (uint32_t)sizeof(FxNamedBinding), port_base, rx_bytes))
            return 0;
    }
    return live_rx_obj(svc->display_ui.display, (uint32_t)sizeof(FxNativeDisplayProfile), port_base, rx_bytes) &&
           live_rx_obj(svc->display_ui.ui_dispatch, (uint32_t)sizeof(FxNativeUiDispatchProfile), port_base, rx_bytes) &&
           live_rx_obj(svc->display_ui.font, (uint32_t)sizeof(FxNativeFontProfile), port_base, rx_bytes) &&
           live_rx_obj(svc->comm.ptp, (uint32_t)sizeof(FxNativePtpProfile), port_base, rx_bytes) &&
           live_rx_obj(svc->comm.linux_ipc, (uint32_t)sizeof(FxNativeLinuxProfile), port_base, rx_bytes) &&
           live_rx_obj(svc->comm.rtos, (uint32_t)sizeof(FxNativeRtosProfile), port_base, rx_bytes) &&
           live_opt_obj(svc->comm.startup_files, (uint32_t)sizeof(FxStartupFileProfile), port_base, rx_bytes) &&
           live_opt_obj(svc->nor.nor_cpu, (uint32_t)sizeof(FxNorCpuNativeProfile), port_base, rx_bytes);
}

static int validate_live_port(uintptr_t port_base, uint32_t rx_bytes, uint32_t total_mem) {
    const FxCorePort *live = (const FxCorePort *)port_base;
    const FxPortServicesV4 *svc = (const FxPortServicesV4 *)(uintptr_t)live->services;
    return live_rx_code((uintptr_t)live->install, port_base, rx_bytes) &&
           live_rx_code((uintptr_t)live->attach, port_base, rx_bytes) &&
           live_rx_code((uintptr_t)live->dispatch, port_base, rx_bytes) &&
           validate_live_services(port_base, rx_bytes, total_mem, svc);
}

static void clear_active_port(void) {
    fx_runtime_bounds.port_rx_begin = 0u;
    fx_runtime_bounds.port_rx_end = 0u;
    fx_runtime_bounds.port_rw_begin = 0u;
    fx_runtime_bounds.port_rw_end = 0u;
    fx_core_runtime_bind(0, 0);
    atomic_store_explicit((_Atomic uintptr_t *)&fx_active_port, 0u, memory_order_release);
}

typedef struct {
    const FxCardPayloadBoot *boot;
    uintptr_t control_alias;
    uint8_t core_abi[32];
    uint64_t read_start_tick;
} CoreLoad;

static FxResult publish(void *context, const void *data, uint32_t bytes) {
    const CoreLoad *load = context;
    uint64_t port_read_ticks = fx_load_ticks_now() - load->read_start_tick;
    record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_VALIDATE, FX_OK);
    FxResult result = fx_core_port_validate(data, bytes, load->boot->application, load->core_abi);
    if (result != FX_OK) { record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_VALIDATE, result); return result; }

    FxCorePort hdr;
    memcpy(&hdr, data, sizeof(hdr));
    uint32_t total_mem = (hdr.rx_bytes + hdr.rw_mem_bytes + 4095u) & ~4095u;
    uint32_t file_data = hdr.rx_bytes + hdr.rw_file_bytes;

    record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_COPY, FX_OK);
    void *raw = load->boot->io->allocate(load->boot->io->context, total_mem + 4095u);
    if (!raw) { record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_COPY, FX_BUDGET); return FX_BUDGET; }
    uintptr_t port_base = ((uintptr_t)raw + 4095u) & ~(uintptr_t)4095u;
    memcpy((void *)port_base, data, file_data);
    if (total_mem > file_data) memset((void *)(port_base + file_data), 0, total_mem - file_data);

    result = fx_card_pie_relocate((uint8_t *)port_base, file_data, (uint64_t)port_base,
                                  (const uint8_t *)data + hdr.reloc_offset, hdr.reloc_count);
    if (result == FX_OK && hdr.core_import_count) {
        result = fx_core_port_resolve_iat(
            fx_core_exports, fx_core_export_count,
            (const uint64_t *)(port_base + hdr.core_import_hashes_offset),
            hdr.core_import_count,
            (const void **)(port_base + hdr.core_iat_offset));
    }
    if (result == FX_OK && !validate_live_port(port_base, hdr.rx_bytes, total_mem))
        result = FX_INTEGRITY;
    if (result != FX_OK) {
        load->boot->io->release(load->boot->io->context, raw);
        record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_VALIDATE, result);
        return result;
    }

    result = load->boot->protect_rx(port_base, hdr.rx_bytes, total_mem - hdr.rx_bytes);
    if (result != FX_OK) {
        record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_COPY, result);
        return result;
    }

    const FxCorePort *live = (const FxCorePort *)port_base;
    const FxPortServicesV4 *svc = (const FxPortServicesV4 *)(uintptr_t)live->services;
    if (!validate_live_port(port_base, hdr.rx_bytes, total_mem)) {
        record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_VALIDATE, FX_INTEGRITY);
        return FX_INTEGRITY;
    }

    fx_runtime_bounds.port_rx_begin = port_base;
    fx_runtime_bounds.port_rx_end = port_base + hdr.rx_bytes;
    fx_runtime_bounds.port_rw_begin = port_base + hdr.rx_bytes;
    fx_runtime_bounds.port_rw_end = port_base + total_mem;
    atomic_store_explicit((_Atomic uintptr_t *)&fx_active_port, port_base, memory_order_release);

    result = fx_core_runtime_init(svc);
    if (result != FX_OK) {
        clear_active_port();
        record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_INSTALL, result);
        return result;
    }
    FxLoadTiming *lt = fx_core_load_timing();
    if (lt) {
        lt->cntfrq_hz = fx_load_frq_hz();
        lt->port_read_ticks = port_read_ticks;
        lt->hw_crc32_used = fx_load_hw_crc32_present();
    }

    record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_INSTALL, FX_OK);
    uint64_t t_inst = fx_load_ticks_now();
    result = ((FxResult (*)(const FxCardPayloadBoot *))(uintptr_t)live->install)(load->boot);
    if (lt) lt->port_install_ticks = fx_load_ticks_now() - t_inst;
    if (result != FX_OK) {
        clear_active_port();
        record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_INSTALL, result);
        return result;
    }
    record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_ATTACH, FX_OK);
    result = ((FxResult (*)(void))(uintptr_t)live->attach)();
    if (result == FX_TIMEOUT || result == FX_INTERRUPTED) {
        record_boot_status(load->control_alias, FX_BOOT_STAGE_ATTACH_DEFERRED, result);
        return result;
    }
    if (result != FX_OK) { record_boot_status(load->control_alias, FX_BOOT_STAGE_PORT_ATTACH, result); return result; }
    record_boot_status(load->control_alias, FX_BOOT_STAGE_COMPLETE, FX_OK);
    return FX_OK;
}

void fx_universal_core_start(const FxCardPayloadBoot *boot) {
    if (!boot) return;
    uintptr_t control_alias = FX_BOOT_ALIAS_ADDRESS;
    uintptr_t control_ro = FX_BOOT_CONTROL_ADDRESS;
    char boot_drive = 'A';
    if (boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address && !(boot->alias_address & 3u))
        control_alias = (uintptr_t)boot->alias_address;
    if (boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->control_address && !(boot->control_address & 3u))
        control_ro = (uintptr_t)boot->control_address;
    if (boot->abi != FX_CARD_PAYLOAD_ABI || boot->bytes < FX_CARD_BOOT_V3_MIN_BYTES) {
        record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_ARGUMENT);
        return;
    }
    if ((boot->alias_address & 3u) || (boot->control_address & 3u) || (boot->arena_address & 7u)) {
        record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_ARGUMENT);
        return;
    }
    if (boot->boot_drive) {
        if (boot->boot_drive < (uint32_t)'A' || boot->boot_drive > (uint32_t)'Z') {
            record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_ARGUMENT);
            return;
        }
        boot_drive = (char)boot->boot_drive;
    }
    record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_OK);
    if (!(boot->loader_flags & FX_CARD_BOOT_FLAG_PIE_DDR) || !boot->protect_rx ||
        !boot->image_base || (boot->image_base & 4095u) ||
        boot->image_rx_bytes < 4096u || (boot->image_rx_bytes & 4095u) ||
        boot->image_mem_bytes < boot->image_rx_bytes || (boot->image_mem_bytes & 4095u)) {
        record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_CAPABILITY);
        return;
    }
    if (!boot->io || !boot->copy || !boot->application || !boot->target || !boot->target[0]) {
        record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_ARGUMENT);
        return;
    }
    fx_active_boot_drive = boot_drive;
    fx_runtime_bounds.core_rx_begin = (uintptr_t)boot->image_base;
    fx_runtime_bounds.core_rx_end = (uintptr_t)boot->image_base + boot->image_rx_bytes;
    fx_runtime_bounds.core_rw_begin = (uintptr_t)boot->image_base + boot->image_rx_bytes;
    fx_runtime_bounds.core_rw_end = (uintptr_t)boot->image_base + boot->image_mem_bytes;

    #define PORT_SUBDIR ":\\FENESTRA\\PORTS\\"
    char path[64];
    path[0] = boot_drive;
    memcpy(path + 1u, PORT_SUBDIR, sizeof(PORT_SUBDIR) - 1u);
    uint32_t end = 1u + (uint32_t)(sizeof(PORT_SUBDIR) - 1u);
    #undef PORT_SUBDIR
    for (const char *p = boot->target; *p; ++p) {
        if (end > sizeof(path) - sizeof(".BIN") - 1u) {
            record_boot_status(control_alias, FX_BOOT_STAGE_CORE_ENTERED, FX_BOUNDS);
            return;
        }
        path[end++] = *p;
    }
    memcpy(path + end, ".BIN", sizeof(".BIN"));
    CoreLoad load = {.boot = boot, .control_alias = control_alias, .read_start_tick = fx_load_ticks_now()};
    fx_core_port_abi_digest(load.core_abi);
    record_boot_status(control_alias, FX_BOOT_STAGE_PORT_READ, FX_OK);
    FxResult result = fx_card_boot_read(boot->io, path, sizeof(FxCorePort) + 8u, FX_CARD_READ_MAX,
                                        25u, 5000u, publish, &load);
    if (result != FX_OK && atomic_load_explicit(
            (const _Atomic uint32_t *)(control_ro + 20u), memory_order_acquire)
            == FX_BOOT_STAGE_PORT_READ) {
        record_boot_status(control_alias, FX_BOOT_STAGE_PORT_READ, result);
    }
}
#endif
