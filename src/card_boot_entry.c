#include "card_boot_native.h"
#include "card_boot_profile.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#define NATIVE(address, type) ((type)(uintptr_t)(address))
#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define PHASE_W ((_Atomic uint32_t *)(uintptr_t)FX_BOOT_ALIAS_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define GATE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 4u))
#define DRIVE_W ((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 16u))
#ifndef FX_BOOT_DRIVES
#define FX_BOOT_DRIVES "AB"
#endif
#ifndef FX_BOOT_PAYLOAD_PATH
#define FX_BOOT_PAYLOAD_PATH FX_CARD_PAYLOAD_PATH
#endif

/* Early-Boot Card-Mount Blocking Loader (loader_abi = 2, zero Nikon LOADER edits):
 * - Card-mount prerequisites (FastBoot + 1stBoot + Sysc async mailbox worker
 *   events PowerOnBoot / StartUpCardMountUnMount / CardFirstMountReqested /
 *   CardInsert / CardMountComplete / CardMountError) never block here.
 * - As soon as the AppSeq NonReleasePhase thread reaches the earliest
 *   non-card-dependent stage (Create2nd, or any later Stage-4 boot event
 *   Initialize2nd / AllAppReadySyncHook / AppFirstStartCompleteSyncHook /
 *   AppFirstStartComplete), fx_card_boot_dispatch starts the card boot worker
 *   and blocks BEFORE fx_card_boot_original until:
 *     (a) no card / mount error (FX_CARD_MOUNT_FAILED -> instant bypass), or
 *     (b) BOOT.BIN + PORT.BIN are installed and early auto-activated .wlm/.nor
 *         modules finish activating (PHASE_R == READY), or
 *     (c) shutdown aborts boot (FX_BOOT_GATE_ABORT) or bounded timeout expires. */
enum {
    STARTED = 1u,
    SKIPPED = 2u,
    HANDED_OFF = 3u,
    READY = 4u,
    STACK_BYTES = 16384u,
    MOUNT_MS = 5000u,
    LOAD_MS = 5000u,
    BARRIER_MS = MOUNT_MS + LOAD_MS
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
    uint32_t mapped = 0u;
    FxResult result = fx_card_boot_ensure_ddr(destination, span, 1u);
    while (result == FX_OK && mapped < bytes) {
        result = fx_card_boot_map_alias(destination + mapped, alias + mapped);
        if (result != FX_OK) break;
        mapped += FX_BOOT_PAGE;
    }
    if (result == FX_OK) {
        memcpy((void *)alias, data, bytes);
        fx_card_boot_clean(alias, bytes);
        fx_card_boot_sync_instructions();
        if (memcmp((const void *)destination, data, bytes)) result = FX_INTEGRITY;
    }
    while (mapped) {
        mapped -= FX_BOOT_PAGE;
        FxResult cleanup = fx_card_boot_unmap_alias(alias + mapped);
        if (result == FX_OK) result = cleanup;
    }
    return result;
}

static FxResult stage(void *context, const void *data, uint32_t bytes) {
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != STARTED) return FX_INTERRUPTED;
    FxCardPayloadHeader *header = context;
    FxResult result = fx_card_payload_parse(data, bytes, FX_CARD_PAYLOAD_CAPACITY, header);
    if (result != FX_OK) return result;
    return copy_at(0u, (const uint8_t *)data + sizeof(*header), header->image_bytes);
}

static void worker(void *unused) {
    (void)unused;
    FxCardBootDrive drive_ctx = {'A'};
    const FxCardBootIO io = {
        .context = &drive_ctx,
        .mount_state = fx_card_boot_mount_state, .clock_ms = fx_card_boot_clock_ms,
        .wait_ms = fx_card_boot_wait_ms, .allocate = fx_card_boot_allocate, .release = fx_card_boot_release,
        .files = {.context = &drive_ctx, .open = fx_card_boot_open, .read = fx_card_boot_read_native, .close = fx_card_boot_close},
        .missing_file_error = UINT32_C(0x80000010)
    };
    FxCardPayloadHeader header;
    FxResult result = FX_EMPTY;
    const char *drives = FX_BOOT_DRIVES;
    for (size_t i = 0u; drives[i]; ++i) {
        drive_ctx.drive = drives[i];
        result = fx_card_boot_read(&io, FX_BOOT_PAYLOAD_PATH, FX_CARD_PAYLOAD_HEADER_BYTES + 4u,
            FX_CARD_PAYLOAD_CAPACITY + FX_CARD_PAYLOAD_HEADER_BYTES, MOUNT_MS, LOAD_MS, stage, &header);
        if (result == FX_OK) {
            atomic_store_explicit(DRIVE_W, FX_BOOT_DRIVE_MAGIC | (uint32_t)(uint8_t)drive_ctx.drive, memory_order_release);
            break;
        }
    }
    uint32_t expected = STARTED;
    if (result != FX_OK) {
        (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
        return;
    }
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) {
        (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
        return;
    }
    if (!atomic_compare_exchange_strong_explicit(PHASE_W, &expected, HANDED_OFF,
        memory_order_release, memory_order_relaxed))
        return;

    const FxCardPayloadBoot boot = {
        .abi = FX_CARD_PAYLOAD_ABI, .bytes = sizeof(boot), .io = &io, .target = FX_BOOT_TARGET,
        .application = fx_boot_application_sha, .image_bytes = header.image_bytes,
        .capacity = FX_CARD_PAYLOAD_CAPACITY, .copy = copy_at
    };
    NATIVE(FX_CARD_PAYLOAD_ADDRESS + header.entry_offset, FxCardPayloadEntry)(&boot);
    atomic_store_explicit(PHASE_W, READY, memory_order_release);
}

static void start(uint32_t gate_bits) {
    if (atomic_load_explicit(PHASE_R, memory_order_acquire)) {
        if (gate_bits) atomic_fetch_or_explicit(GATE_W, gate_bits, memory_order_release);
        return;
    }
    if (fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
    if (fx_card_boot_ensure_ddr(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_PAGE, 0u) != FX_OK) return;
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_OK) return;
    if (gate_bits) atomic_fetch_or_explicit(GATE_W, gate_bits, memory_order_release);
    uint32_t expected = 0u;
    if (!atomic_compare_exchange_strong_explicit(PHASE_W, &expected, STARTED,
            memory_order_release, memory_order_relaxed))
        return;
    void *allocation = fx_card_boot_allocate(0, STACK_BYTES + 15u);
    if (!allocation) { atomic_store(PHASE_W, SKIPPED); return; }
    const uintptr_t stack = ((uintptr_t)allocation + 15u) & ~(uintptr_t)15u;
    const BootTask task = {.entry = (uintptr_t)worker, .priority = 20u, .stack_bytes = STACK_BYTES, .stack = stack,
        .processor = 1u, .affinity = UINT32_MAX};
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
    uint32_t phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
    if (phase != STARTED && phase != HANDED_OFF) return;
    const uint64_t deadline = fx_card_boot_clock_ms(0) + BARRIER_MS;
    for (;;) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase != STARTED && phase != HANDED_OFF) return;
        if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) return;
        if (phase == STARTED && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) {
            atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
            uint32_t expected = STARTED;
            (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
            return;
        }
        if (fx_card_boot_clock_ms(0) >= deadline || fx_card_boot_wait_ms(0, 5u) != FX_OK) {
            atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
            uint32_t expected = STARTED;
            (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
            return;
        }
    }
}

uint64_t fx_card_boot_dispatch(void *message, uint32_t synchronous) {
    const uint32_t event = message ? *(const uint32_t *)((const uint8_t *)message + 32u) : UINT32_MAX;
    if (event == FX_BOOT_SHUTDOWN && atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u) {
        atomic_fetch_or_explicit(GATE_W, FX_BOOT_GATE_ABORT, memory_order_release);
        uint32_t expected = STARTED;
        (void)atomic_compare_exchange_strong(PHASE_W, &expected, SKIPPED);
    } else if (is_non_card_boot_stage(event)) {
        start(0u);
        barrier_wait();
    }
    const uint64_t result = fx_card_boot_original(message, synchronous);
    if (event == FX_BOOT_CARD_MOUNT) {
        start(0u);
    }
    return result;
}
