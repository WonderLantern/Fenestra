#ifndef FENESTRA_NVM_GUARD_H
#define FENESTRA_NVM_GUARD_H
#include <stdint.h>

/* Latched guard covering Nikon DataService persistent internal-NVM block IDs.
 * Once any enabled module begins loading during a boot, writes and erases
 * targeting covered DataService blocks succeed virtually without modifying
 * internal camera NVM for the remainder of that boot (including shutdown).
 * Uses an arbitrary-width 64-bit word bitmap so future camera generations with
 * block IDs >= 128 are represented without ABI changes. */
typedef struct {
    int (*active)(void);
    const uint64_t *masks; /* mask word w covers block IDs [w*64 .. w*64+63] */
    uint32_t mask_words;
    uint32_t fail_closed_above; /* non-zero: block block_id >= mask_words*64 when active */
} FxNvmGuard;

int fx_nvm_guard_should_block(const FxNvmGuard *guard, uint32_t block_id);

/* Provided by each platform port. fx_port_nvm_guard_latch() is monotonic for
 * the lifetime of the current boot (never cleared before reset/power-off). */
void fx_port_nvm_guard_latch(void);
int fx_port_nvm_guard_active(void);

#endif
