#ifndef FENESTRA_NVM_GUARD_H
#define FENESTRA_NVM_GUARD_H
#include <stdint.h>

/* Latched guard covering Nikon DataService persistent internal-NVM block IDs.
 * Once any enabled module begins loading during a boot, writes and erases
 * targeting covered DataService blocks are captured by the card-backed Virtual
 * NVM shadow store (falling back to volatile RAM-only blocking if card I/O is
 * unavailable) without modifying internal camera Flash for the remainder of
 * that boot (including shutdown).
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
 * the lifetime of the current boot (never cleared before reset/power-off).
 * Returns 0 (FX_OK) only when the guard is latched and active; callers MUST
 * fail closed and abort module loading on any non-zero return. */
int fx_port_nvm_guard_latch(void);
int fx_port_nvm_guard_active(void);

#ifdef FX_CARD_PORT_INPUTS
/* Card-port Virtual NVM lifecycle hooks (implemented in generated card_nvm_guard_port.c). */
int fx_card_port_nvm_on_latch(void);
int fx_card_port_nvm_poll(uint64_t now_ms, int force_all);
int fx_card_port_nvm_clear(void);
uint32_t fx_card_port_nvm_status(int clearing);
#endif

#endif
