#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_memory.h"
#include "fenestra_version.h"
#include <stdatomic.h>

_Static_assert(FX_BOOT_LOADER_ABI == FX_LOADER_ABI_VER, "loader ABI constant sync");
_Static_assert(FX_CARD_PAYLOAD_ABI == FX_BOOT_PAYLOAD_ABI_VER, "payload ABI constant sync");

#define NATIVE(address, type) ((type)(uintptr_t)(address))
#define CTRL_W(alias, off) ((_Atomic uint32_t *)((alias) + (off)))
#define CTRL_U64_W(alias, off) ((_Atomic uint64_t *)((alias) + (off)))
#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define PROGRESS_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_PROGRESS_ADDRESS)
#define POWER_ON_R ((const _Atomic uint64_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 48u))
#define LOADER_FLAGS (FX_CARD_BOOT_FLAG_EARLY_BARRIER | FX_CARD_BOOT_FLAG_COMMIT_LINEAR | \
                      FX_CARD_BOOT_FLAG_FNB3_EXT_HDR | FX_CARD_BOOT_FLAG_CONTROL_VER | \
                      FX_CARD_BOOT_FLAG_PIE_DDR | FX_CARD_BOOT_FLAG_MULTI_ROOT | \
                      FX_CARD_BOOT_FLAG_PROGRESS_LEASE)
#ifndef FX_BOOT_DDR_MIN
#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)
#endif
#ifndef FX_BOOT_DDR_MAX
#define FX_BOOT_DDR_MAX UINT64_C(0xa40000000)
#endif
#ifndef FX_BOOT_PAYLOAD_PATH
#define FX_BOOT_PAYLOAD_PATH FX_CARD_PAYLOAD_PATH
#endif
#ifndef FX_BOOT_STACK_BYTES
#define FX_BOOT_STACK_BYTES 32768u
#endif
#ifndef FX_BOOT_TASK_PRIORITY
#define FX_BOOT_TASK_PRIORITY 20u
#endif
#ifndef FX_BOOT_TASK_PROCESSOR
#define FX_BOOT_TASK_PROCESSOR 1u
#endif
#ifndef FX_BOOT_MISSING_ERROR
#define FX_BOOT_MISSING_ERROR UINT32_C(0x80000010)
#endif
#ifndef FX_BOOT_EVENT_OFFSET
#define FX_BOOT_EVENT_OFFSET 32u
#endif
#ifndef FX_BOOT_POWER_ON
#define FX_BOOT_POWER_ON (FX_BOOT_APP_READY + 1u)
#endif
#ifndef FX_BOOT_CARD_INSERT
#define FX_BOOT_CARD_INSERT (FX_BOOT_CARD_MOUNT - 2u)
#endif
#ifndef FX_BOOT_CARD_MOUNT_ERR
#define FX_BOOT_CARD_MOUNT_ERR (FX_BOOT_CARD_MOUNT + 1u)
#endif

/* Two-Tier Card-Mount Loader (loader_abi = 3, zero Nikon LOADER edits):
 * - Supports both PIE DDR Core (FNB3 + FPI1, up to 16 MiB) and legacy flat payloads.
 * - Pre-power PENDING passes through Step-4 & early hooks with 0 work / 0 MMU touches;
 *   Step-4 READY waits <= 600 ms (< 2000 ms AppSeq w25 watchdog) without aborting;
 *   post-Step-6 readiness and slot-0 CARD_MOUNT complete full progress-lease wait.
 * - Serializes control-page init via Sysc lock; blocks mid-session hot-insert via
 *   slot-0 CardInsert / CardMountError + PowerOnBoot window latch (CTRL+48). */
enum {
    STARTED = 1u,
    SKIPPED = 2u,
    HANDED_OFF = 3u,
    READY = 4u,
    STACK_BYTES = FX_BOOT_STACK_BYTES,
    STEP4_BARRIER_MS = 600u,
    POWER_WINDOW_MS = 10000u,
    MOUNT_MS = 5000u,
    LOAD_MS = 5000u,
    BARRIER_IDLE_MS = MOUNT_MS + LOAD_MS,
    BARRIER_HARD_MS = 30000u,
    BARRIER_POLL_MS = 2u,
    STEP4_BARRIER_ITERS = (STEP4_BARRIER_MS / BARRIER_POLL_MS) + 1u,
    BARRIER_IDLE_ITERS = (BARRIER_IDLE_MS / BARRIER_POLL_MS) + 1u,
    BARRIER_HARD_ITERS = (BARRIER_HARD_MS / BARRIER_POLL_MS) + 1u,
    COMMIT_WAIT_MAX_ITERS = 400u
};
typedef struct {
    uint32_t attributes, reserved;
    uintptr_t context, entry;
    uint32_t priority, reserved2;
    uint64_t stack_bytes;
    uintptr_t stack;
    uint32_t processor, affinity;
} BootTask;
_Static_assert(sizeof(BootTask) == 56, "original task ABI");

extern uint64_t fx_card_boot_original(void *message, uint32_t synchronous);

static void bump_progress(void *unused) {
    (void)unused;
    uintptr_t alias = fx_card_boot_active_alias();
    if (alias) atomic_fetch_add_explicit(CTRL_W(alias, 36u), 1u, memory_order_release);
}

static FxResult copy_at(uint32_t offset, const void *data, uint32_t bytes) {
    if (!data || !bytes || (offset & (FX_BOOT_PAGE - 1u)) ||
        offset >= FX_CARD_PAYLOAD_CAPACITY || bytes > FX_CARD_PAYLOAD_CAPACITY - offset)
        return FX_BOUNDS;
    const uintptr_t destination = FX_CARD_PAYLOAD_ADDRESS + offset;
    const uintptr_t alias = fx_card_boot_active_alias() + FX_BOOT_PAGE;
    const uint32_t span = (bytes + FX_BOOT_PAGE - 1u) & ~(FX_BOOT_PAGE - 1u);

    /* Fast path on cold XIP boot: migrate and write directly into DDR without
     * alias map/unmap churn or redundant zeroing/cleaning (P1-03). */
    FxResult direct = fx_card_boot_ensure_ddr_data(destination, span, 1u, data, bytes);
    if (direct == FX_OK)
        return memcmp((const void *)destination, data, bytes) ? FX_INTEGRITY : FX_OK;
    if (direct != FX_BUSY)
        return direct;

    /* Already DDR-backed (e.g. QEMU or repeated write): batch raw alias maps
     * with a single TLB invalidation on map and a single invalidation on unmap. */
    uint32_t mapped = 0u;
    FxResult result = FX_OK;
    while (mapped < bytes) {
        result = fx_card_boot_map_alias_raw(destination + mapped, alias + mapped);
        if (result != FX_OK) break;
        mapped += FX_BOOT_PAGE;
    }
    if (mapped) fx_card_boot_invalidate_tlb();
    if (result == FX_OK) {
        memcpy((void *)alias, data, bytes);
        fx_card_boot_clean(alias, bytes);
        fx_card_boot_sync_instructions();
        if (memcmp((const void *)destination, data, bytes)) result = FX_INTEGRITY;
    }
    if (mapped) {
        while (mapped) {
            mapped -= FX_BOOT_PAGE;
            FxResult cleanup = fx_card_boot_unmap_alias_raw(alias + mapped);
            if (result == FX_OK) result = cleanup;
        }
        fx_card_boot_invalidate_tlb();
    }
    return result;
}

typedef struct {
    FxCardPayloadHeader header;
    uint8_t extra[FX_CARD_PAYLOAD_HEADER_MAX - FX_CARD_PAYLOAD_HEADER_BYTES];
    uint32_t extra_bytes;
    uintptr_t image_base;
    uint32_t image_rx_bytes, image_mem_bytes;
} StageContext;

static FxResult stage(void *context, const void *data, uint32_t bytes) {
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != STARTED) return FX_INTERRUPTED;
    bump_progress(0);
    StageContext *ctx = context;
    FxResult result = fx_card_payload_parse(data, bytes, FX_CARD_READ_MAX, &ctx->header);
    if (result != FX_OK) return result;
    ctx->extra_bytes = ctx->header.header_bytes - FX_CARD_PAYLOAD_HEADER_BYTES;
    if (ctx->extra_bytes)
        memcpy(ctx->extra, (const uint8_t *)data + FX_CARD_PAYLOAD_HEADER_BYTES, ctx->extra_bytes);

    const uint8_t *payload = (const uint8_t *)data + ctx->header.header_bytes;
    if ((ctx->header.flags & FX_CARD_PAYLOAD_FLAG_PIE) != 0u) {
        FxCardPieHeader pie;
        memcpy(&pie, ctx->extra, sizeof(pie));
        uint32_t total_mem = (pie.rx_bytes + pie.rw_mem_bytes + FX_BOOT_PAGE - 1u) & ~(FX_BOOT_PAGE - 1u);
        uint32_t file_data = pie.rx_bytes + pie.rw_file_bytes;
        void *raw = fx_card_boot_allocate(0, total_mem + FX_BOOT_PAGE - 1u);
        if (!raw) return FX_BUDGET;
        uintptr_t base = ((uintptr_t)raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        memcpy((void *)base, payload, file_data);
        if (total_mem > file_data)
            memset((void *)(base + file_data), 0, total_mem - file_data);
        result = fx_card_pie_relocate((uint8_t *)base, file_data, (uint64_t)base,
                                      payload + pie.reloc_offset, pie.reloc_count);
        if (result != FX_OK) {
            fx_card_boot_release(0, raw);
            return result;
        }
        /* Do not release raw if protect_rx fails halfway: pages in [base..base+rx_bytes)
         * may already be RO, and RTOS free() writes free-list links into the payload. */
        result = fx_card_boot_protect_rx(base, pie.rx_bytes, total_mem - pie.rx_bytes);
        if (result != FX_OK) return result;
        ctx->image_base = base;
        ctx->image_rx_bytes = pie.rx_bytes;
        ctx->image_mem_bytes = total_mem;
        bump_progress(0);
        return FX_OK;
    }

    if (ctx->header.image_bytes > FX_CARD_PAYLOAD_CAPACITY) return FX_BOUNDS;
    result = copy_at(0u, payload, ctx->header.image_bytes);
    if (result == FX_OK) {
        ctx->image_base = (uintptr_t)FX_CARD_PAYLOAD_ADDRESS;
        ctx->image_rx_bytes = ctx->header.image_bytes;
        ctx->image_mem_bytes = ctx->header.image_bytes;
        bump_progress(0);
    }
    return result;
}

/* Linearize abort against fx_card_port_install()'s FX_BOOT_GATE_COMMITTING section,
 * then transition STARTED -> SKIPPED if worker has not yet handed off. */
static void request_abort(uintptr_t alias, int force_after_commit) {
    _Atomic uint32_t *gate_w = CTRL_W(alias, 4u);
    uint32_t g = 0u;
    for (uint32_t i = 0u; i < COMMIT_WAIT_MAX_ITERS; ++i) {
        g = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (g & FX_BOOT_GATE_ABORT) goto skip;
        if (g & FX_BOOT_GATE_COMMITTED) goto committed;
        if (g & FX_BOOT_GATE_COMMITTING) {
            if (fx_card_boot_wait_ms(0, BARRIER_POLL_MS) != FX_OK) break;
            continue;
        }
        if (atomic_compare_exchange_strong_explicit(
                gate_w, &g, g | FX_BOOT_GATE_ABORT,
                memory_order_acq_rel, memory_order_acquire))
            goto skip;
    }
    g = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (g & FX_BOOT_GATE_COMMITTED) {
committed:
        if (force_after_commit)
            atomic_fetch_or_explicit(gate_w, FX_BOOT_GATE_ABORT, memory_order_release);
    } else {
        uint32_t bits = FX_BOOT_GATE_ABORT |
                        ((g & FX_BOOT_GATE_COMMITTING) ? FX_BOOT_GATE_COMMIT_UNCERTAIN : 0u);
        atomic_fetch_or_explicit(gate_w, bits, memory_order_release);
    }
skip:;
    uint32_t expected = STARTED;
    (void)atomic_compare_exchange_strong(CTRL_W(alias, 0u), &expected, SKIPPED);
}

static FxCardMountState worker_mount_state(void *ctx) {
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
        return FX_CARD_MOUNT_FAILED;
    return fx_card_boot_mount_state(ctx);
}

static const FxCardBootIO boot_io = {
    .context = 0,
    .mount_state = worker_mount_state, .clock_ms = fx_card_boot_clock_ms,
    .wait_ms = fx_card_boot_wait_ms, .allocate = fx_card_boot_allocate, .release = fx_card_boot_release,
    .progress = bump_progress,
    .files = {.context = 0, .open = fx_card_boot_open, .read = fx_card_boot_read_native, .close = fx_card_boot_close},
    .missing_file_error = FX_BOOT_MISSING_ERROR
};

static void worker(void *unused) {
    (void)unused;
    const uintptr_t alias = fx_card_boot_active_alias();
    StageContext staged;
    memset(&staged, 0, sizeof(staged));
    atomic_store_explicit(CTRL_W(alias, 20u), FX_BOOT_STAGE_LOADER_READ, memory_order_release);
    bump_progress(0);
    FxResult result = fx_card_boot_read(&boot_io, FX_BOOT_PAYLOAD_PATH, FX_CARD_PAYLOAD_HEADER_BYTES + 4u,
        FX_CARD_READ_MAX, MOUNT_MS, LOAD_MS, stage, &staged);
    atomic_store_explicit(CTRL_W(alias, 24u), (uint32_t)result, memory_order_release);
    if (result == FX_OK) {
        atomic_store_explicit(CTRL_W(alias, 16u), FX_BOOT_DRIVE_MAGIC | (uint32_t)(uint8_t)FX_BOOT_DRIVE, memory_order_release);
        if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) {
            result = FX_INTERRUPTED;
            atomic_store_explicit(CTRL_W(alias, 24u), (uint32_t)result, memory_order_release);
        }
    }
    uint32_t expected = STARTED;
    if (result != FX_OK) {
        (void)atomic_compare_exchange_strong(CTRL_W(alias, 0u), &expected, SKIPPED);
        return;
    }
    if (!atomic_compare_exchange_strong_explicit(CTRL_W(alias, 0u), &expected, HANDED_OFF,
        memory_order_release, memory_order_relaxed))
        return;

    /* Reset Core stage/result so standalone non-Fenestra payloads read as STAGE_NONE / FX_OK
     * while Fenestra Core records exact Port validation/install/attach diagnostics. */
    atomic_store_explicit(CTRL_W(alias, 20u), FX_BOOT_STAGE_NONE, memory_order_release);
    atomic_store_explicit(CTRL_W(alias, 24u), (uint32_t)FX_OK, memory_order_release);
    const FxCardPayloadBoot boot = {
        .abi = FX_CARD_PAYLOAD_ABI, .bytes = sizeof(boot), .io = &boot_io, .target = FX_BOOT_TARGET,
        .application = fx_boot_application_sha, .image_bytes = staged.header.image_bytes,
        .capacity = FX_CARD_PAYLOAD_CAPACITY, .copy = copy_at,
        .loader_abi = FX_BOOT_LOADER_ABI, .loader_flags = LOADER_FLAGS,
        .arena_address = FX_CARD_PAYLOAD_ADDRESS, .control_address = FX_BOOT_CONTROL_ADDRESS,
        .alias_address = alias, .boot_drive = (uint32_t)(uint8_t)FX_BOOT_DRIVE,
        .payload_flags = staged.header.flags,
        .header_extra = staged.extra_bytes ? staged.extra : 0,
        .header_extra_bytes = staged.extra_bytes,
        .reserved = 0u,
        .image_base = staged.image_base,
        .image_rx_bytes = staged.image_rx_bytes,
        .image_mem_bytes = staged.image_mem_bytes,
        .protect_rx = fx_card_boot_protect_rx,
        .ddr_min = FX_BOOT_DDR_MIN,
        .ddr_max = FX_BOOT_DDR_MAX
    };
    NATIVE(staged.image_base + staged.header.entry_offset, FxCardPayloadEntry)(&boot);
    atomic_store_explicit(CTRL_W(alias, 0u), READY, memory_order_release);
}

static uint32_t current_phase(void) {
    return fx_card_boot_control_ready()
        ? atomic_load_explicit(PHASE_R, memory_order_acquire) : 0u;
}

enum { CTRL_OP_NONE = 0u, CTRL_OP_POWER_ON = 1u, CTRL_OP_SKIP = 2u, CTRL_OP_START = 3u, CTRL_OP_STEP4 = 4u };

static uintptr_t control_transition(uint32_t op) {
    if (current_phase()) return 0u;
    if (op >= CTRL_OP_START && fx_card_boot_mount_state(0) != FX_CARD_MOUNT_READY)
        return 0u;
#ifdef FX_BOOT_SYSC_LOCK_OBJ
    NATIVE(FX_BOOT_SYSC_LOCK, void (*)(uintptr_t))((uintptr_t)FX_BOOT_SYSC_LOCK_OBJ);
#endif
    uintptr_t out = 0u;
    if (!current_phase() &&
        fx_card_boot_ensure_ddr(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_PAGE, 0u) == FX_OK) {
        uintptr_t alias = fx_card_boot_select_alias();
        if (alias && fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias) == FX_OK) {
            atomic_store_explicit(CTRL_U64_W(alias, 40u), (uint64_t)alias, memory_order_release);
            atomic_store_explicit(CTRL_W(alias, 28u), FX_BOOT_LOADER_ABI, memory_order_release);
            atomic_store_explicit(CTRL_W(alias, 32u), LOADER_FLAGS, memory_order_release);
            uint64_t pon = atomic_load_explicit(POWER_ON_R, memory_order_acquire);
            uint64_t now = fx_card_boot_clock_ms(0);
            if (op == CTRL_OP_POWER_ON) {
                if (!pon)
                    atomic_store_explicit(CTRL_U64_W(alias, 48u),
                        now | UINT64_C(1), memory_order_release);
            } else {
                uint32_t expected = 0u, next = SKIPPED;
                uint64_t t0 = pon & ~UINT64_C(1);
                if (op >= CTRL_OP_START && (!pon || now < t0 || (now - t0) <= POWER_WINDOW_MS))
                    next = STARTED;
                if (atomic_compare_exchange_strong_explicit(CTRL_W(alias, 0u), &expected, next,
                        memory_order_release, memory_order_relaxed) && next == STARTED)
                    out = alias;
            }
        }
    }
#ifdef FX_BOOT_SYSC_LOCK_OBJ
    NATIVE(FX_BOOT_SYSC_UNLOCK, void (*)(uintptr_t))((uintptr_t)FX_BOOT_SYSC_LOCK_OBJ);
#endif
    return out;
}

static int spawn_worker(uintptr_t alias) {
    void *allocation = fx_card_boot_allocate(0, STACK_BYTES + 15u);
    if (!allocation) { atomic_store(CTRL_W(alias, 0u), SKIPPED); return 0; }
    const uintptr_t stack = ((uintptr_t)allocation + 15u) & ~(uintptr_t)15u;
    const BootTask task = {.entry = (uintptr_t)worker, .priority = FX_BOOT_TASK_PRIORITY,
        .stack_bytes = STACK_BYTES, .stack = stack,
        .processor = FX_BOOT_TASK_PROCESSOR, .affinity = UINT32_MAX};
    const int32_t id = NATIVE(FX_BOOT_TASK_CREATE, int32_t (*)(const BootTask *))(&task);
    if (id < 1) fx_card_boot_release(0, allocation);
    /* Once created, the original RTOS may retain its task stack. */
    if (id < 1 || NATIVE(FX_BOOT_TASK_RESUME, int32_t (*)(int32_t))(id)) {
        atomic_store(CTRL_W(alias, 0u), SKIPPED);
        return 0;
    }
    return 1;
}

static void barrier_wait(int step4_only) {
    uint32_t phase = current_phase();
    if (phase != STARTED && phase != HANDED_OFF) return;
    const uintptr_t alias = fx_card_boot_active_alias();
    const uint64_t began = fx_card_boot_clock_ms(0);
    uint64_t last_progress_ms = began;
    uint32_t last_seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
    uint32_t idle_iters = 0u;
    const uint32_t hard_ms = step4_only ? STEP4_BARRIER_MS : BARRIER_HARD_MS;
    const uint32_t hard_lim = step4_only ? STEP4_BARRIER_ITERS : BARRIER_HARD_ITERS;
    /* Progress-lease wait (SL-10): renews idle lease while progress_seq advances,
     * still bounded by independent idle and hard iteration/time caps. */
    for (uint32_t iter = 0u; iter < hard_lim; ++iter) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase != STARTED && phase != HANDED_OFF) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) return;
        if (phase == STARTED && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) {
            request_abort(alias, 0);
            return;
        }
        uint64_t now = fx_card_boot_clock_ms(0);
        uint32_t seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
        if (seq != last_seq) {
            last_seq = seq;
            last_progress_ms = now;
            idle_iters = 0u;
        } else {
            ++idle_iters;
        }
        if (idle_iters >= BARRIER_IDLE_ITERS ||
            (now >= last_progress_ms && (now - last_progress_ms) >= BARRIER_IDLE_MS) ||
            (now >= began && (now - began) >= hard_ms) ||
            fx_card_boot_wait_ms(0, BARRIER_POLL_MS) != FX_OK) {
            break;
        }
    }
    if (step4_only) return;
    atomic_fetch_or_explicit(CTRL_W(alias, 4u), FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
    request_abort(alias, 0);
}

uint64_t fx_card_boot_dispatch(void *message, uint32_t synchronous) {
    if (message) {
        const uint32_t event = *(const uint32_t *)((const uint8_t *)message + FX_BOOT_EVENT_OFFSET);
        const uint32_t slot = *(const uint32_t *)((const uint8_t *)message + FX_BOOT_EVENT_OFFSET + 8u);
        uint32_t op = CTRL_OP_NONE;
        if (event == FX_BOOT_SHUTDOWN) {
            if (current_phase()) {
                uintptr_t alias = fx_card_boot_active_alias();
                if (fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, alias))
                    request_abort(alias, 1);
            }
        } else if (event == FX_BOOT_POWER_ON) {
            op = CTRL_OP_POWER_ON;
        } else if ((event == FX_BOOT_CARD_INSERT || event == FX_BOOT_CARD_MOUNT_ERR) && slot == 0u) {
            op = CTRL_OP_SKIP;
        } else if (event == FX_BOOT_CREATE_2ND || event == FX_BOOT_INIT_2ND) {
            op = CTRL_OP_STEP4;
        } else if (event == FX_BOOT_ALL_APP_READY || event == FX_BOOT_APP_READY_SYNC ||
                   event == FX_BOOT_APP_READY || (event == FX_BOOT_CARD_MOUNT && slot == 0u)) {
            op = CTRL_OP_START;
        }
        if (op != CTRL_OP_NONE) {
            uintptr_t alias = control_transition(op);
            int started = alias ? spawn_worker(alias) : 0;
            if (op == CTRL_OP_START || (op == CTRL_OP_STEP4 && started))
                barrier_wait(op == CTRL_OP_STEP4);
        }
    }
    return fx_card_boot_original(message, synchronous);
}
