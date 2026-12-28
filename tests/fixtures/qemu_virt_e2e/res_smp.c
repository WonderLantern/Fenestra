#include "fenestra_resident.h"
#include "fenestra_frame_broker.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#define FX_SMP_MAILBOX_ADDR UINT64_C(0xa074ff000)
#define FX_SMP_MAILBOX_MAGIC UINT32_C(0x4658534d)

typedef struct {
    _Atomic uint32_t magic;
    _Atomic uint32_t ready;
    _Atomic uint32_t stop_workers;
    _Atomic uint32_t ui_v2_ok;
    _Atomic uint64_t core2_fn;
    _Atomic uint64_t core3_fn;
    _Atomic uint64_t published_frames;
    _Atomic uint64_t latest_acquired;
    _Atomic uint64_t ordered_acquired;
    _Atomic uint64_t churn_cycles;
    _Atomic uint32_t stale_reject_ok;
    _Atomic uint32_t checksum_errors;
    _Atomic uint32_t core2_done;
    _Atomic uint32_t core3_done;
    _Atomic uint32_t shutdown_busy_seen;
    _Atomic uint32_t quiesced_ok;
} FxSmpResidentMailbox;

static volatile uint32_t g_ctor_cookie = 0u;
static FxFrameBroker g_broker;
static _Alignas(64) uint64_t g_frame_bufs[8][16];

__attribute__((constructor)) static void init_cookie(void) {
    g_ctor_cookie = UINT32_C(0xc7044242);
}

static FxSmpResidentMailbox *mailbox(void) {
    return (FxSmpResidentMailbox *)(uintptr_t)FX_SMP_MAILBOX_ADDR;
}

static void res_smp_core2_worker(void) {
    FxSmpResidentMailbox *mb = mailbox();
    uint32_t checked_stale = 0u;
    for (uint32_t iter = 0u; iter < 2000000u; ++iter) {
        if (atomic_load_explicit(&mb->stop_workers, memory_order_acquire) &&
            atomic_load_explicit(&mb->latest_acquired, memory_order_relaxed) >= 16u)
            break;
        FxFrameLease lease;
        memset(&lease, 0, sizeof(lease));
        FxResult r = fx_frame_broker_acquire(&g_broker, 0u, &lease);
        if (r == FX_OK) {
            const volatile uint64_t *p = (const volatile uint64_t *)(uintptr_t)lease.desc.address;
            uint64_t expect = lease.desc.sequence ^ UINT64_C(0x55aa55aa11223344);
            if (!p || p[0] != expect || p[15] != (expect ^ UINT64_C(0xf0f0f0f00f0f0f0f)))
                atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
            FxFrameLease dup = lease;
            if (fx_frame_broker_release(&g_broker, &lease) != FX_OK)
                atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
            if (!checked_stale) {
                if (fx_frame_broker_release(&g_broker, &dup) == FX_STALE)
                    atomic_store_explicit(&mb->stale_reject_ok, 1u, memory_order_release);
                else
                    atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
                checked_stale = 1u;
            }
            atomic_fetch_add_explicit(&mb->latest_acquired, 1u, memory_order_release);
        } else {
            if (atomic_load_explicit(&mb->core3_done, memory_order_acquire) &&
                atomic_load_explicit(&mb->latest_acquired, memory_order_acquire) >= 8u)
                break;
            __asm__ volatile("yield" ::: "memory");
        }
    }
    atomic_store_explicit(&mb->core2_done, 1u, memory_order_release);
}

static void res_smp_core3_worker(void) {
    FxSmpResidentMailbox *mb = mailbox();
    for (uint32_t iter = 0u; iter < 128u; ++iter) {
        if (atomic_load_explicit(&mb->stop_workers, memory_order_acquire) && iter >= 32u)
            break;
        uint32_t buf_idx = iter & 7u;
        uint64_t next_seq_hint = iter + 1u;
        volatile uint64_t *buf = g_frame_bufs[buf_idx];
        uint64_t actual_seq = 0u;
        /* Populate frame payload keyed by user_tag first; verify after publish too. */
        uint64_t tag = UINT64_C(0x99000000) | next_seq_hint;
        FxFrameDescriptor d;
        memset(&d, 0, sizeof(d));
        d.address = (uint64_t)(uintptr_t)buf;
        d.timestamp = (uint64_t)iter * 100u;
        d.user_tag = tag;
        d.bytes = sizeof(g_frame_bufs[0]);
        d.width = 64u;
        d.height = 2u;
        d.stride = 64u;
        d.format = 1u;
        /* Sequence assigned monotonically 1..N because Core 3 is sole producer. */
        uint64_t expect = next_seq_hint ^ UINT64_C(0x55aa55aa11223344);
        buf[0] = expect;
        buf[15] = expect ^ UINT64_C(0xf0f0f0f00f0f0f0f);
        __asm__ volatile("dmb ish" ::: "memory");
        FxResult pr = fx_frame_broker_publish(&g_broker, &d, &actual_seq);
        if (pr == FX_OK) {
            if (actual_seq != next_seq_hint)
                atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
            atomic_fetch_add_explicit(&mb->published_frames, 1u, memory_order_release);
        }

        FxFrameLease olease;
        memset(&olease, 0, sizeof(olease));
        if (fx_frame_broker_acquire(&g_broker, 1u, &olease) == FX_OK) {
            const volatile uint64_t *op = (const volatile uint64_t *)(uintptr_t)olease.desc.address;
            uint64_t oexp = olease.desc.sequence ^ UINT64_C(0x55aa55aa11223344);
            if (!op || op[0] != oexp)
                atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
            if (fx_frame_broker_release(&g_broker, &olease) != FX_OK)
                atomic_fetch_add_explicit(&mb->checksum_errors, 1u, memory_order_relaxed);
            atomic_fetch_add_explicit(&mb->ordered_acquired, 1u, memory_order_release);
        }

        if ((iter & 3u) == 0u) {
            if (fx_frame_broker_subscribe(&g_broker, 2u, FX_FRAME_POLICY_LATEST) == FX_OK) {
                FxFrameLease clease;
                memset(&clease, 0, sizeof(clease));
                if (fx_frame_broker_acquire(&g_broker, 2u, &clease) == FX_OK)
                    (void)fx_frame_broker_release(&g_broker, &clease);
                if (fx_frame_broker_unsubscribe(&g_broker, 2u) == FX_OK)
                    atomic_fetch_add_explicit(&mb->churn_cycles, 1u, memory_order_release);
            }
        }
        /* Under loaded TCG 4-vCPU hosts, Core 3 can publish all 128 frames before Core 2
         * receives a single timeslice (coalescing LATEST to 1 frame). Bound-pace every 8th
         * frame so Core 2 deterministically acquires >= 16 distinct frames across both cores. */
        if ((iter & 7u) == 7u) {
            uint64_t want = (uint64_t)((iter >> 3u) + 1u);
            for (uint32_t wait = 0u; wait < 200000u &&
                 !atomic_load_explicit(&mb->core2_done, memory_order_acquire) &&
                 atomic_load_explicit(&mb->latest_acquired, memory_order_acquire) < want; ++wait) {
                __asm__ volatile("yield" ::: "memory");
            }
        }
    }
    atomic_store_explicit(&mb->core3_done, 1u, memory_order_release);
}

static int verify_v2_ui_controls(const FxNativeBootstrap *b) {
    if (!b->request) return 0;
    static const char k_wide_label[] =
        "SMP FrameBroker V2 Wide UTF-8 Control Label [0123456789ABCDEF-GICv2-PA!=VA]";
    static const char k_wide_text[] =
        "Active 4-Core ARMv8-A EL1/EL0 Preemptive Runtime Verification Status OK!";
    static const char k_opt11[] =
        "Option-11 Extended V2 Choice Slot Beyond Legacy 8-Option Inline Window";

    FxServiceRequest req;
    FxServiceReply rep;
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_LIFECYCLE;
    req.arg[0] = FX_LIFE_CONFIGURE;
    req.arg[1] = FX_MODULE_SERVICE;
    if (b->request(b->context, &req, &rep) != FX_OK || rep.result != FX_OK)
        return 0;

    FxUiControl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.abi = FX_UI_CONTROL_ABI;
    ctrl.bytes = sizeof(ctrl);
    ctrl.id = 100u;
    ctrl.parent = 0u;
    ctrl.kind = FX_UI_CHOICE;
    ctrl.flags = FX_UI_ENABLED | FX_UI_VISIBLE;
    ctrl.value = 0u;
    ctrl.option_count = 12u;
    memcpy(ctrl.label, k_wide_label, sizeof(k_wide_label));
    memcpy(ctrl.text, k_wide_text, sizeof(k_wide_text));
    for (uint32_t i = 0u; i < FX_UI_OPTIONS; ++i) {
        ctrl.options[i][0] = 'M';
        ctrl.options[i][1] = 'o';
        ctrl.options[i][2] = 'd';
        ctrl.options[i][3] = 'e';
        ctrl.options[i][4] = '-';
        ctrl.options[i][5] = (char)('0' + i);
        ctrl.options[i][6] = '\0';
    }

    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI;
    req.arg[0] = FX_UI_PUT;
    req.bytes = sizeof(ctrl);
    memcpy(req.data, &ctrl, sizeof(ctrl));
    if (b->request(b->context, &req, &rep) != FX_OK || rep.result != FX_OK)
        return 0;

    FxUiOptionRequest oreq;
    memset(&oreq, 0, sizeof(oreq));
    oreq.control = 100u;
    oreq.index = 11u;
    memcpy(oreq.text, k_opt11, sizeof(k_opt11));
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI;
    req.arg[0] = FX_UI_SET_OPTION;
    req.bytes = sizeof(oreq);
    memcpy(req.data, &oreq, sizeof(oreq));
    if (b->request(b->context, &req, &rep) != FX_OK || rep.result != FX_OK)
        return 0;

    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI;
    req.arg[0] = FX_UI_QUERY;
    if (b->request(b->context, &req, &rep) != FX_OK || rep.result != FX_OK || rep.bytes < sizeof(FxUiInfo))
        return 0;
    const FxUiInfo *uinfo = (const FxUiInfo *)rep.data;
    if (!(uinfo->capabilities & FX_UI_CAP_V2_UTF8) || uinfo->text_bytes != FX_UI_TEXT)
        return 0;

    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI;
    req.arg[0] = FX_UI_GET;
    req.arg[1] = 100u;
    if (b->request(b->context, &req, &rep) != FX_OK || rep.result != FX_OK || rep.bytes < sizeof(FxUiControl))
        return 0;
    const FxUiControl *got = (const FxUiControl *)rep.data;
    if (got->abi != FX_UI_CONTROL_ABI || got->option_count != 12u)
        return 0;
    if (memcmp(got->label, k_wide_label, sizeof(k_wide_label)) != 0)
        return 0;
    if (memcmp(got->text, k_wide_text, sizeof(k_wide_text)) != 0)
        return 0;
    return 1;
}

static FxResult on_notify(void *ctx, uint32_t ev) {
    (void)ctx;
    if (ev == FX_RESIDENT_SHUTDOWN || ev == FX_RESIDENT_PANIC) {
        FxSmpResidentMailbox *mb = mailbox();
        atomic_store_explicit(&mb->stop_workers, 1u, memory_order_release);
        fx_frame_broker_close(&g_broker);
        if (!atomic_load_explicit(&mb->core2_done, memory_order_acquire) ||
            !atomic_load_explicit(&mb->core3_done, memory_order_acquire) ||
            !fx_frame_broker_quiesced(&g_broker)) {
            atomic_store_explicit(&mb->shutdown_busy_seen, 1u, memory_order_release);
            return FX_BUSY;
        }
        atomic_store_explicit(&mb->quiesced_ok, 1u, memory_order_release);
    }
    return FX_OK;
}

int fenestra_native_entry(const FxNativeBootstrap *b, FxNativeExports *out) {
    if (!b || !out || out->bytes < FX_NATIVE_EXPORTS_V1_BYTES) return -1;
    if (g_ctor_cookie != UINT32_C(0xc7044242)) return -2;
    if (fx_frame_broker_init(&g_broker, 8u, UINT64_C(0xfb022026)) != FX_OK) return -3;
    if (fx_frame_broker_subscribe(&g_broker, 0u, FX_FRAME_POLICY_LATEST) != FX_OK) return -4;
    if (fx_frame_broker_subscribe(&g_broker, 1u, FX_FRAME_POLICY_ORDERED) != FX_OK) return -5;
    if (!verify_v2_ui_controls(b)) return -6;

    FxSmpResidentMailbox *mb = mailbox();
    atomic_store_explicit(&mb->stop_workers, 0u, memory_order_relaxed);
    atomic_store_explicit(&mb->ui_v2_ok, 1u, memory_order_relaxed);
    atomic_store_explicit(&mb->core2_fn, (uint64_t)(uintptr_t)&res_smp_core2_worker, memory_order_relaxed);
    atomic_store_explicit(&mb->core3_fn, (uint64_t)(uintptr_t)&res_smp_core3_worker, memory_order_relaxed);
    atomic_store_explicit(&mb->magic, FX_SMP_MAILBOX_MAGIC, memory_order_release);
    atomic_store_explicit(&mb->ready, 1u, memory_order_release);

    out->abi = FX_RESIDENT_ABI;
    out->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    out->purpose = FX_MODULE_SERVICE;
    out->flags = 0u;
    out->context = &g_broker;
    out->notify = on_notify;
    return 0;
}
