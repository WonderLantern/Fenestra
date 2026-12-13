#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_memory.h"
#include "fenestra_version.h"
#include <stdatomic.h>

_Static_assert(FX_BOOT_LOADER_ABI == FX_LOADER_ABI_VER, "loader ABI constant sync");
_Static_assert(FX_CARD_PAYLOAD_ABI == FX_BOOT_PAYLOAD_ABI_VER, "payload ABI constant sync");

#define NATIVE(address, type) ((type)(uintptr_t)(address))
#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define PHASE_W ((_Atomic uint32_t *)(uintptr_t)FX_BOOT_ALIAS_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define GATE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 4u))
#define DRIVE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 16u))
#define STAGE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 20u))
#define RESULT_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 24u))
#define LOADER_ABI_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 28u))
#define LOADER_FLAGS_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 32u))
#define LOADER_FLAGS (FX_CARD_BOOT_FLAG_EARLY_BARRIER | FX_CARD_BOOT_FLAG_COMMIT_LINEAR | \
                      FX_CARD_BOOT_FLAG_FNB3_EXT_HDR | FX_CARD_BOOT_FLAG_CONTROL_VER)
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

/* Early-Boot Card-Mount Blocking Loader (loader_abi = 2, zero Nikon LOADER edits):
 * - Single-owner start() invoked only from the AppSeq NonReleasePhase thread on
 *   the earliest non-card-dependent Stage-4 event (Create2nd..AppFirstStartComplete),
 *   eliminating concurrent BBM unmap/split-brain races on FX_BOOT_CONTROL_ADDRESS.
 * - Card-mount prerequisites (FastBoot + 1stBoot + Sysc async mailbox worker)
 *   run unimpeded; PHASE_R reads are guarded by AT probe fx_card_boot_control_ready(). */
enum {
    STARTED = 1u,
    SKIPPED = 2u,
    HANDED_OFF = 3u,
    READY = 4u,
    STACK_BYTES = FX_BOOT_STACK_BYTES,
    MOUNT_MS = 5000u,
    LOAD_MS = 5000u,
    BARRIER_MS = MOUNT_MS + LOAD_MS,
    BARRIER_POLL_MS = 5u,
    BARRIER_MAX_ITERS = (BARRIER_MS / BARRIER_POLL_MS) + 1u,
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

static FxResult copy_at(uint32_t offset, const void *data, uint32_t bytes) {
    if (!data || !bytes || (offset & (FX_BOOT_PAGE - 1u)) ||
        offset >= FX_CARD_PAYLOAD_CAPACITY || bytes > FX_CARD_PAYLOAD_CAPACITY - offset)
        return FX_BOUNDS;
    const uintptr_t destination = FX_CARD_PAYLOAD_ADDRESS + offset;
    const uintptr_t alias = FX_BOOT_ALIAS_ADDRESS + FX_BOOT_PAGE;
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
} StageContext;

static FxResult stage(void *context, const void *data, uint32_t bytes) {
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != STARTED) return FX_INTERRUPTED;
    StageContext *ctx = context;
    FxResult result = fx_card_payload_parse(data, bytes, FX_CARD_PAYLOAD_CAPACITY, &ctx->header);
    if (result != FX_OK) return result;
    ctx->extra_bytes = ctx->header.header_bytes - FX_CARD_PAYLOAD_HEADER_BYTES;
    if (ctx->extra_bytes)
        memcpy(ctx->extra, (const uint8_t *)data + FX_CARD_PAYLOAD_HEADER_BYTES, ctx->extra_bytes);
    return copy_at(0u, (const uint8_t *)data + ctx->header.header_bytes, ctx->header.image_bytes);
}

/* Linearize abort against fx_card_port_install()'s FX_BOOT_GATE_COMMITTING section. */
static void request_abort(int force_after_commit) {
    for (uint32_t i = 0u; i < COMMIT_WAIT_MAX_ITERS; ++i) {
        uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (g & FX_BOOT_GATE_ABORT) return;
        if (g & FX_BOOT_GATE_COMMITTED) {
            if (force_after_commit)
                atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
            return;
        }
        if (g & FX_BOOT_GATE_COMMITTING) {
            if (fx_card_boot_wait_ms(0, BARRIER_POLL_MS) != FX_OK) break;
            continue;
        }
        if (atomic_compare_exchange_strong_explicit(
                GATE_W, &g, g | FX_BOOT_GATE_ABORT,
                memory_order_acq_rel, memory_order_acquire))
            return;
    }
    uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (g & FX_BOOT_GATE_COMMITTED) {
        if (force_after_commit)
            atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
        return;
    }
    uint32_t bits = FX_BOOT_GATE_ABORT |
                    ((g & FX_BOOT_GATE_COMMITTING) ? FX_BOOT_GATE_COMMIT_UNCERTAIN : 0u);
    atomic_fetch_or_explicit(GATE_W, bits, memory_order_release);
}

static void worker(void *unused) {
    (void)unused;
    FxCardBootDrive drive_ctx = {(char)FX_BOOT_DRIVE};
    const FxCardBootIO io = {
        .context = &drive_ctx,
        .mount_state = fx_card_boot_mount_state, .clock_ms = fx_card_boot_clock_ms,
        .wait_ms = fx_card_boot_wait_ms, .allocate = fx_card_boot_allocate, .release = fx_card_boot_release,
        .files = {.context = &drive_ctx, .open = fx_card_boot_open, .read = fx_card_boot_read_native, .close = fx_card_boot_close},
        .missing_file_error = FX_BOOT_MISSING_ERROR
    };
    StageContext staged;
    staged.extra_bytes = 0u;
    atomic_store_explicit(STAGE_W, FX_BOOT_STAGE_LOADER_READ, memory_order_release);
    FxResult result = fx_card_boot_read(&io, FX_BOOT_PAYLOAD_PATH, FX_CARD_PAYLOAD_HEADER_BYTES + 4u,
        FX_CARD_PAYLOAD_CAPACITY + FX_CARD_PAYLOAD_HEADER_MAX, MOUNT_MS, LOAD_MS, stage, &staged);
    atomic_store_explicit(RESULT_W, (uint32_t)result, memory_order_release);
    if (result == FX_OK) {
        atomic_store_explicit(DRIVE_W, FX_BOOT_DRIVE_MAGIC | (uint32_t)(uint8_t)FX_BOOT_DRIVE, memory_order_release);
    }
    uint32_t expected = STARTED;
    if (result != FX_OK) {
        (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
        return;
    }
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) {
        atomic_store_explicit(RESULT_W, (uint32_t)FX_INTERRUPTED, memory_order_release);
        (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
        return;
    }
    if (!atomic_compare_exchange_strong_explicit(PHASE_W, &expected, HANDED_OFF,
        memory_order_release, memory_order_relaxed))
        return;

    /* Reset Core stage/result so standalone non-Fenestra payloads read as STAGE_NONE / FX_OK
     * while Fenestra Core records exact Port validation/install/attach diagnostics. */
    atomic_store_explicit(STAGE_W, FX_BOOT_STAGE_NONE, memory_order_release);
    atomic_store_explicit(RESULT_W, (uint32_t)FX_OK, memory_order_release);
    const FxCardPayloadBoot boot = {
        .abi = FX_CARD_PAYLOAD_ABI, .bytes = sizeof(boot), .io = &io, .target = FX_BOOT_TARGET,
        .application = fx_boot_application_sha, .image_bytes = staged.header.image_bytes,
        .capacity = FX_CARD_PAYLOAD_CAPACITY, .copy = copy_at,
        .loader_abi = FX_BOOT_LOADER_ABI, .loader_flags = LOADER_FLAGS,
        .arena_address = FX_CARD_PAYLOAD_ADDRESS, .control_address = FX_BOOT_CONTROL_ADDRESS,
        .alias_address = FX_BOOT_ALIAS_ADDRESS, .boot_drive = (uint32_t)(uint8_t)FX_BOOT_DRIVE,
        .payload_flags = staged.header.flags,
        .header_extra = staged.extra_bytes ? staged.extra : 0,
        .header_extra_bytes = staged.extra_bytes,
        .reserved = 0u
    };
    NATIVE(FX_CARD_PAYLOAD_ADDRESS + staged.header.entry_offset, FxCardPayloadEntry)(&boot);
    atomic_store_explicit(PHASE_W, READY, memory_order_release);
}

static void start(uint32_t gate_bits) {
    if (fx_card_boot_control_ready() && atomic_load_explicit(PHASE_R, memory_order_acquire)) {
        if (gate_bits && fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) == FX_OK)
            atomic_fetch_or_explicit(GATE_W, gate_bits, memory_order_release);
        return;
    }
    if (fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
    if (fx_card_boot_ensure_ddr(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_PAGE, 0u) != FX_OK) return;
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_OK) return;
    atomic_store_explicit(LOADER_ABI_W, FX_BOOT_LOADER_ABI, memory_order_release);
    atomic_store_explicit(LOADER_FLAGS_W, LOADER_FLAGS, memory_order_release);
    if (gate_bits) atomic_fetch_or_explicit(GATE_W, gate_bits, memory_order_release);
    uint32_t expected = 0u;
    if (!atomic_compare_exchange_strong_explicit(PHASE_W, &expected, STARTED,
            memory_order_release, memory_order_relaxed))
        return;
    void *allocation = fx_card_boot_allocate(0, STACK_BYTES + 15u);
    if (!allocation) { atomic_store(PHASE_W, SKIPPED); return; }
    const uintptr_t stack = ((uintptr_t)allocation + 15u) & ~(uintptr_t)15u;
    const BootTask task = {.entry = (uintptr_t)worker, .priority = FX_BOOT_TASK_PRIORITY,
        .stack_bytes = STACK_BYTES, .stack = stack,
        .processor = FX_BOOT_TASK_PROCESSOR, .affinity = UINT32_MAX};
    const int32_t id = NATIVE(FX_BOOT_TASK_CREATE, int32_t (*)(const BootTask *))(&task);
    if (id < 1) fx_card_boot_release(0, allocation);
    /* Once created, the original RTOS may retain its task stack. */
    if (id < 1 || NATIVE(FX_BOOT_TASK_RESUME, int32_t (*)(int32_t))(id)) atomic_store(PHASE_W, SKIPPED);
}

static int is_non_card_boot_stage(uint32_t event) {
    return event == FX_BOOT_CREATE_2ND || event == FX_BOOT_INIT_2ND ||
           event == FX_BOOT_ALL_APP_READY || event == FX_BOOT_APP_READY_SYNC ||
           event == FX_BOOT_APP_READY;
}

static void barrier_wait(void) {
    if (!fx_card_boot_control_ready()) return;
    uint32_t phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
    if (phase != STARTED && phase != HANDED_OFF) return;
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & (FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED))
        return;
    const uint64_t began = fx_card_boot_clock_ms(0);
    /* Independent iteration cap bounds the wait even if cntfrq_el0 == 0 or clock stalls. */
    for (uint32_t iter = 0u; iter < BARRIER_MAX_ITERS; ++iter) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase != STARTED && phase != HANDED_OFF) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) return;
        if (phase == STARTED && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) {
            request_abort(0);
            uint32_t expected = STARTED;
            (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
            return;
        }
        uint64_t now = fx_card_boot_clock_ms(0);
        if ((now >= began && (now - began) >= BARRIER_MS) ||
            fx_card_boot_wait_ms(0, BARRIER_POLL_MS) != FX_OK) {
            break;
        }
    }
    atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
    request_abort(0);
    uint32_t expected = STARTED;
    (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
}

uint64_t fx_card_boot_dispatch(void *message, uint32_t synchronous) {
    const uint32_t event = message ? *(const uint32_t *)((const uint8_t *)message + FX_BOOT_EVENT_OFFSET) : UINT32_MAX;
    if (event == FX_BOOT_SHUTDOWN && fx_card_boot_control_ready() &&
        atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u) {
        if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) == FX_OK) {
            request_abort(1);
            uint32_t expected = STARTED;
            (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
        }
    } else if (is_non_card_boot_stage(event)) {
        /* Single-owner AppSeq thread initializes 0x401ff000 and spawns worker. */
        start(0u);
        barrier_wait();
    }
    return fx_card_boot_original(message, synchronous);
}
