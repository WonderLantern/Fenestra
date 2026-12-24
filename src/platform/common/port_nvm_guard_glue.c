#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "native_translation_impl.h"
#include "card_port_generated_data.h"

static const uint64_t fx_port_nvm_guard_masks[] = FX_PORT_NVM_MASKS;

static const FxNvmGuard fx_port_nvm_guard = {
    .active = fx_port_nvm_guard_active,
    .masks = fx_port_nvm_guard_masks,
    .mask_words = (uint32_t)(sizeof(fx_port_nvm_guard_masks) / sizeof(fx_port_nvm_guard_masks[0])),
    .fail_closed_above = 0u,
};

static const FxNvmReplaySpec fx_port_nvm_replay_specs[] = FX_PORT_NVM_REPLAY_SPECS;

#if FX_CORE_PORT_ABI == 2
static FxNvmVirtualStore fx_port_nvm_store;
static FxNvmVirtualStore *port_nvm_store(void) { return &fx_port_nvm_store; }
#else
static FxNvmVirtualStore *port_nvm_store(void) { return fx_core_nvm_store(); }
#endif

static uint64_t fx_port_nvm_now_ms(void) {
    uint64_t ticks = 0u, freq = 0u;
    __asm__ volatile("isb; mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=&r"(ticks), "=r"(freq));
    if (!freq || freq > UINT64_MAX / 1000u) return 0u;
    return (ticks / freq) * 1000u + ((ticks % freq) * 1000u) / freq;
}

static int fx_port_nvm_ram_writable(uintptr_t addr, uint32_t bytes) {
    if (!addr || !bytes || addr > UINTPTR_MAX - bytes) return 0;
    for (uint64_t at = (uint64_t)addr; at < (uint64_t)addr + bytes; ) {
        uint64_t par = fx_translation_probe((uintptr_t)at, FX_TRANSLATE_EL1_WRITE);
        uint64_t pa = par & UINT64_C(0x0000fffffffff000);
        if ((par & 1u) || pa < FX_PORT_NVM_RAM_LO || pa >= FX_PORT_NVM_RAM_HI) return 0;
        uint64_t step = 4096u - (at & 4095u);
        if (step > ((uint64_t)addr + bytes) - at) step = ((uint64_t)addr + bytes) - at;
        at += step;
    }
    return 1;
}

static const FxNvmVirtualIO fx_port_nvm_io = {
    .allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)FX_PORT_NVM_ALLOC,
    .release = (void (*)(void *))(uintptr_t)FX_PORT_NVM_RELEASE,
    .open = (int32_t (*)(const char *, uint32_t, uint32_t))(uintptr_t)FX_PORT_NVM_OPEN,
    .read = (uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(uintptr_t)FX_PORT_NVM_READ,
    .write = (uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *))(uintptr_t)FX_PORT_NVM_WRITE,
    .close = (uint32_t (*)(int32_t))(uintptr_t)FX_PORT_NVM_CLOSE,
    .unlink = (uint32_t (*)(const char *))(uintptr_t)FX_PORT_NVM_UNLINK,
    .mkdir = (uint32_t (*)(const char *))(uintptr_t)FX_PORT_NVM_MKDIR,
    .now_ms = fx_port_nvm_now_ms,
    .ram_writable = fx_port_nvm_ram_writable,
    .drive = FX_PORT_NVM_BOOT_DRIVE,
    .tag6 = FX_PORT_NVM_TAG6,
    .target_sha256 = FX_PORT_NVM_TARGET_SHA,
};

int fx_card_port_nvm_on_latch(void) {
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return (int)FX_STATE;
    uint32_t spec_n = (uint32_t)(sizeof(fx_port_nvm_replay_specs) / sizeof(fx_port_nvm_replay_specs[0]));
    FxResult r = fx_nvm_virtual_activate(store, &fx_port_nvm_io, fx_port_nvm_replay_specs, spec_n);
    int32_t (*delay_fn)(uint32_t) = (int32_t (*)(uint32_t))(uintptr_t)FX_PORT_NVM_TASK_DELAY;
    for (uint32_t wait = 0u; r == FX_BUSY && wait < 5000u; ++wait) {
        (void)delay_fn(1u);
        r = fx_nvm_virtual_activate(store, &fx_port_nvm_io, fx_port_nvm_replay_specs, spec_n);
    }
    return (int)r;
}

int fx_card_port_nvm_poll(uint64_t now_ms, int force_all) {
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return (int)FX_STATE;
    if (!now_ms && !force_all) now_ms = fx_port_nvm_now_ms();
    return (int)fx_nvm_virtual_poll_flush(store, now_ms, force_all);
}

int fx_card_port_nvm_clear(void) {
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return (int)FX_STATE;
    return (int)fx_nvm_virtual_clear(store,
        fx_port_nvm_replay_specs, (uint32_t)(sizeof(fx_port_nvm_replay_specs) / sizeof(fx_port_nvm_replay_specs[0])));
}

uint32_t fx_card_port_nvm_status(int clearing) {
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return FX_NVM_STATUS_NORMAL;
    return fx_nvm_virtual_status(store, fx_port_nvm_guard_active(), clearing);
}

int fx_card_port_nvm_should_block(uint32_t block_id) {
    return fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id);
}

int fx_card_port_nvm_write_schema(uint32_t block_id, const void *desc) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;
    FxNvmVirtualStore *store = port_nvm_store();
    if (store && desc) {
        const void *buf = *(const void *const *)desc;
        uint32_t bytes = *(const uint32_t *)((const uint8_t *)desc + 8u);
        (void)fx_nvm_virtual_write(store, block_id, buf, bytes);
    }
    return 1;
}

int fx_card_port_nvm_write_block(uint32_t block_id, const void *buf, uint32_t bytes) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;
    FxNvmVirtualStore *store = port_nvm_store();
    if (store) (void)fx_nvm_virtual_write(store, block_id, buf, bytes);
    return 1;
}

int fx_card_port_nvm_erase_block(uint32_t block_id) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;
    FxNvmVirtualStore *store = port_nvm_store();
    if (store) (void)fx_nvm_virtual_erase(store, block_id);
    return 1;
}

int fx_card_port_nvm_read_pre(uint32_t block_id) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;
    FxNvmVirtualStore *store = port_nvm_store();
    return store ? fx_nvm_virtual_is_erased(store, block_id) : 0;
}

uint32_t fx_card_port_nvm_read_schema_post(uint32_t block_id, void *desc, uint32_t orig_res) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id) || !desc) return orig_res;
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return orig_res;
    void *buf = *(void *const *)desc;
    uint32_t bytes = *(const uint32_t *)((const uint8_t *)desc + 8u);
    return fx_nvm_virtual_read(store, block_id, buf, bytes) ? 1u : orig_res;
}

uint32_t fx_card_port_nvm_read_block_post(uint32_t block_id, void *buf, uint32_t bytes, uint32_t orig_res) {
    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id) || !buf) return orig_res;
    FxNvmVirtualStore *store = port_nvm_store();
    if (!store) return orig_res;
    return fx_nvm_virtual_read(store, block_id, buf, bytes) ? 1u : orig_res;
}
