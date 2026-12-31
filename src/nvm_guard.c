#include "fenestra_nvm_guard.h"

int fx_nvm_guard_should_block(const FxNvmGuard *guard, uint32_t block_id) {
    if (!guard || !guard->active || !guard->active())
        return 0;
    uint32_t word = block_id >> 6u;
    if (word >= guard->mask_words || !guard->masks)
        return guard->fail_closed_above ? 1 : 0;
    return (int)((guard->masks[word] >> (block_id & 63u)) & UINT64_C(1));
}
