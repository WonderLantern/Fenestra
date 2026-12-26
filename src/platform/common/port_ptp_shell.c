#include "port_state.h"
#include "fenestra_memory.h"

/* Shared startup file I/O profile parameterized entirely by platform_port_profile.h. */
const FxStartupFileProfile fx_port_startup_file_profile = {
    fx_port_card_open,
    FX_PORT_FN(FX_PORT_CARD_READ, uint32_t (*)(int32_t, void *, uint32_t, uint32_t *)),
    FX_PORT_FN(FX_PORT_CARD_WRITE, uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *)),
    FX_PORT_FN(FX_PORT_CARD_CLOSE, uint32_t (*)(int32_t)),
    fx_port_card_unlink,
    {FX_TARGET_BOOT_FLAG_PATH, FX_TARGET_STARTUP_SLOT0_PATH, FX_TARGET_STARTUP_SLOT1_PATH},
    UINT32_C(0x80000010)
};

void fx_port_ptp_disconnect(void) {
    (void)fx_port_menu_observation_disconnect_epoch(1);
    const FxPortHal *hal = fx_port_hal();
    if (hal->features && hal->features->on_ptp_disconnect)
        hal->features->on_ptp_disconnect(fx_port_state());
    fx_linux_revoke();
}

void fx_port_ptp_init(FxPtp *p) {
    fx_ptp_init_target(p, fx_port_hal()->comm.ptp_identity);
}

const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op) {
    return fx_native_ptp_lookup(op);
}

void fx_port_ptp_session(uint32_t session) {
    fx_native_ptp_session(session);
}

uint32_t fx_port_ptp_operations(uint8_t *out, uint32_t capacity, const uint8_t *operations) {
    return fx_native_ptp_operations(out, capacity, operations);
}

static uint32_t ptp_backend(void *context, uint16_t op, const uint8_t *in, uint32_t bytes,
                            uint8_t *out, uint32_t *count) {
    (void)context;
    const FxPortHal *hal = fx_port_hal();
    if (hal->features && hal->features->ptp_backend_extra) {
        int handled = 0;
        uint32_t r = hal->features->ptp_backend_extra(fx_port_state(), op, in, bytes, out, count, &handled);
        if (handled) return r;
    }
    if (op == FX_PTP_ECHO) {
        memcpy(out, in, bytes);
        *count = bytes;
        return FX_PTP_OK;
    }
    if (op == FX_PTP_RTOS_MONITOR) return fx_rtos_debug(in, bytes, out, count);
    if (op == FX_PTP_LINUX_BRIDGE) return fx_linux_request(in, bytes, out, count);
    if (op == FX_PTP_OBSERVATION) return FX_PTP_UNSUPPORTED;
    if (op == FX_PTP_STATUS && !bytes) {
        memset(out, 0, 32u);
        fx_ptp_put32(out, FX_PORT_PTP_VERSION_CODE);
        fx_ptp_put32(out + 4u, (uint32_t)fx_port_menu_ptp_active());
        fx_ptp_put32(out + 8u, hal->comm.ptp_capabilities);
        *count = 32u;
        return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

void fx_port_ptp_poll(void) {
    FxPtp *p = fx_port_menu_ptp();
    if (!p) return;
    const FxPortHal *hal = fx_port_hal();
    FxPortState *s = fx_port_state();
    int active = fx_port_menu_ptp_active();
    int enabled = active && atomic_load_explicit(&p->enabled, memory_order_acquire);
    uint64_t session = atomic_load_explicit(&p->backend_session, memory_order_acquire);
    uint32_t generation = atomic_load_explicit(&p->generation, memory_order_acquire);
    fx_linux_tick(session, generation, enabled);
    if (hal->features && hal->features->on_ptp_tick)
        hal->features->on_ptp_tick(s, session, generation, enabled);
    if (!active) {
        int extra_busy = (hal->features && hal->features->extra_quiesced)
            ? !hal->features->extra_quiesced(s) : 0;
        if (atomic_load_explicit(&p->enabled, memory_order_acquire)) {
            fx_ptp_enable(p, 0);
            if (hal->features && hal->features->on_ptp_revoke)
                hal->features->on_ptp_revoke(s);
            fx_linux_revoke();
        } else if (!fx_linux_quiesced() || !fx_rtos_quiesced() || extra_busy) {
            if (hal->features && hal->features->on_ptp_revoke)
                hal->features->on_ptp_revoke(s);
            fx_linux_revoke();
        }
        return;
    }
    (void)fx_ptp_poll(p, ptp_backend, 0);
}
