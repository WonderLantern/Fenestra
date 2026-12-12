#include "fenestra_nvm_guard.h"

int fx_nvm_guard_should_block(const FxNvmGuard *guard, uint32_t block_id) {
    if (!guard || !guard->active || !guard->active())
        return 0;
    if (block_id < 64u)
        return (int)((guard->mask_lo >> block_id) & UINT64_C(1));
    if (block_id < 128u)
        return (int)((guard->mask_hi >> (block_id - 64u)) & UINT64_C(1));
    return 0;
}
