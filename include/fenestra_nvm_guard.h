#ifndef FENESTRA_NVM_GUARD_H
#define FENESTRA_NVM_GUARD_H
#include <stdint.h>

/* Latched guard covering Nikon DataService persistent internal-NVM block IDs.
 * Once any enabled module begins loading during a boot, writes and erases
 * targeting covered DataService blocks succeed virtually without modifying
 * internal camera NVM for the remainder of that boot (including shutdown). */
typedef struct {
    int (*active)(void);
    uint64_t mask_lo; /* block IDs 0..63 */
    uint64_t mask_hi; /* block IDs 64..127 */
} FxNvmGuard;

int fx_nvm_guard_should_block(const FxNvmGuard *guard, uint32_t block_id);

/* Provided by each platform port. fx_port_nvm_guard_latch() is monotonic for
 * the lifetime of the current boot (never cleared before reset/power-off). */
void fx_port_nvm_guard_latch(void);
int fx_port_nvm_guard_active(void);

#endif
