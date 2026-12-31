#ifndef FENESTRA_INTERNAL_HOOK_VM_H
#define FENESTRA_INTERNAL_HOOK_VM_H
#include "fenestra_hooks.h"

/* Pure Layer-2 hook VM bytecode execution (src/hook_vm.c).
 * Prefixed fxi_ so Core PIE export extraction excludes it. */
FxResult fxi_hook_vm_execute(const FxPlatformIO *io, const FxHookInstruction *p,
                             const uint64_t *targets, uint32_t count, uint64_t r[16]);
#endif
