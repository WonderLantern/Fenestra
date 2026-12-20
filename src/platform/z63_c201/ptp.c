/* C2.01 original PTP dispatcher. Backend capabilities describe implemented
 * operations only; ZR-specific capture/Linux addresses never enter this port. */
#include "ptp.h"
#include "fenestra_memory.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_observation.h"
#include "z63_debug_identity.h"
#define FN(a,t) ((t)(uintptr_t)(a))
#define CAPS ((1u<<(FX_PTP_STATUS-1u))|(1u<<(FX_PTP_ECHO-1u))|(1u<<(FX_PTP_IDENTITY-1u))|(1u<<(FX_PTP_RTOS_MONITOR-1u))|(1u<<(FX_PTP_LINUX_BRIDGE-1u))|(1u<<(FX_PTP_OBSERVATION-1u)))
extern FxObservation *fx_z63_menu_observation(int create);
extern uint64_t fx_z63_menu_observation_boot(void);
extern uint64_t fx_z63_menu_observation_disconnect_epoch(int bump);
static uint64_t z63_obs_clock(void *ctx) {
    (void)ctx;uint64_t v=0u;__asm__ volatile("mrs %0,cntpct_el0":"=r"(v));return v;
}
static int z63_obs_read(void *ctx,uint64_t addr,uint32_t bytes,uint8_t *out,uint64_t *par) {
    (void)ctx;return fx_rtos_read(addr,bytes,out,par);
}
static FxObservationIO z63_obs_io(void) {
    uint64_t freq=0u;__asm__ volatile("mrs %0,cntfrq_el0":"=r"(freq));
    FxPtp *p=fx_z63_menu_ptp();
    uint32_t max_r=(p?fx_ptp_payload_limit(p):FX_PTP_PAYLOAD)-16u;
    FxObservationIO io={0,z63_obs_clock,z63_obs_read,freq?freq:UINT64_C(24000000),
        fx_z63_menu_observation_boot(),1u,fx_z63_menu_observation_disconnect_epoch(0),{0},
        0,0u,FX_OBS_IO_PARAMETERIZED,max_r,0u,0};
    memcpy(io.build,fx_z63_debug_build,32u);
    return io;
}
static void z63_ptp_disconnect(void) {
    (void)fx_z63_menu_observation_disconnect_epoch(1);
    fx_linux_revoke();
}
static const FxPtpIdentity identity={201u,CAPS,3u|FX_PTP_FLAG_CONTROL,"Nikon Z6III","C 2.01",
    fx_z63_debug_application,fx_z63_debug_module,fx_z63_debug_build};
extern const FxNativePtpDescriptor *fx_z63_ptp_original_lookup(uint32_t);
extern void fx_z63_ptp_original_session(uint32_t);
extern uint32_t fx_z63_ptp_original_operations(uint8_t *,uint32_t,const uint8_t *);
const FxNativePtpProfile fx_native_ptp_profile={
    fx_z63_menu_ptp,fx_z63_menu_ptp_active,
    FN(UINT64_C(0x40831300),uint8_t *(*)(void)),
    FN(UINT64_C(0x4083133c),uint32_t (*)(void)),
    FN(UINT64_C(0x408313e4),const uint8_t *(*)(void)),
    FN(UINT64_C(0x408313f0),void (*)(const uint8_t *,uint32_t,uint32_t,const void *,uint32_t)),
    FN(UINT64_C(0x408316c0),uint32_t (*)(const uint8_t *,const uint8_t *,uint32_t,uint32_t)),
    fx_z63_ptp_original_lookup,fx_z63_ptp_original_session,fx_z63_ptp_original_operations,z63_ptp_disconnect,
    (const volatile uint32_t *)(uintptr_t)UINT64_C(0xa04afda4c),
    (const uint8_t *)(uintptr_t)UINT64_C(0xa04afe2f0),0x200u};
void fx_z63_ptp_init(FxPtp *p) {fx_ptp_init_target(p,&identity);}
const FxNativePtpDescriptor *fx_z63_ptp_lookup(uint32_t op) {return fx_native_ptp_lookup(op);}
void fx_z63_ptp_session(uint32_t session) {fx_native_ptp_session(session);}
uint32_t fx_z63_ptp_operations(uint8_t *out,uint32_t capacity,const uint8_t *operations) {
    return fx_native_ptp_operations(out,capacity,operations);
}
static uint32_t backend(void *context,uint16_t op,const uint8_t *in,uint32_t bytes,
                        uint8_t *out,uint32_t *count) {
    (void)context;
    if(op==FX_PTP_ECHO) {memcpy(out,in,bytes);*count=bytes;return FX_PTP_OK;}
    if(op==FX_PTP_RTOS_MONITOR)return fx_rtos_debug(in,bytes,out,count);
    if(op==FX_PTP_LINUX_BRIDGE)return fx_linux_request(in,bytes,out,count);
    if(op==FX_PTP_OBSERVATION) {
        FxObservation *obs=fx_z63_menu_observation(1);
        if(!obs)return FX_PTP_BUSY;
        FxObservationIO io=z63_obs_io();
        return fx_observation_request(obs,&io,in,bytes,out,count);
    }
    if(op==FX_PTP_STATUS && !bytes) {
        memset(out,0,32u);fx_ptp_put32(out,201u);
        fx_ptp_put32(out+4,(uint32_t)fx_z63_menu_ptp_active());fx_ptp_put32(out+8,CAPS);
        *count=32u;return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}
void fx_z63_ptp_poll(void) {
    FxPtp *p=fx_z63_menu_ptp();if(!p)return;
    int enabled=fx_z63_menu_ptp_active() && atomic_load_explicit(&p->enabled,memory_order_acquire);
    fx_linux_tick(atomic_load_explicit(&p->backend_session,memory_order_acquire),
        atomic_load_explicit(&p->generation,memory_order_acquire),enabled);
    FxObservation *obs=fx_z63_menu_observation(0);
    if(obs) {
        FxObservationIO io=z63_obs_io();
        fx_observation_step(obs,&io,enabled);
    }
    if(!fx_z63_menu_ptp_active()) {
        if(atomic_load_explicit(&p->enabled,memory_order_acquire))fx_ptp_enable(p,0);
        return;
    }
    (void)fx_ptp_poll(p,backend,0);
}
