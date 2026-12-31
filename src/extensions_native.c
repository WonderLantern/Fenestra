#include "fenestra_extensions.h"
#include "fenestra_module_bus.h"
static int same_name(const char *a, const char *b) {
    for (uint32_t i = 0u; i < 64u; ++i) {
        if (a[i] != b[i])
            return 0;
        if (!a[i])
            return 1;
    }
    return 0;
}
static uintptr_t platform_fn(const FxPlatform *p, const char *name) {
    if (!p || !p->bindings)
        return 0u;
    for (uint32_t i = 0u; i < p->count; ++i) {
        const FxNamedBinding *b = &p->bindings[i];
        if (b->kind == FX_BIND_FUNCTION && b->abi == FX_CALL_U64_8 && same_name(b->name, name))
            return b->address;
    }
    return 0u;
}
static void *allocate(void *context, uint32_t bytes) {
    uintptr_t fn = platform_fn((const FxPlatform *)context, "rtos.memory.allocate");
    return fn ? ((void *(*)(uint32_t, uint32_t))fn)(bytes, 0u) : 0;
}
static void release(void *context, void *memory) {
    uintptr_t fn = platform_fn((const FxPlatform *)context, "rtos.memory.release");
    if (fn)
        ((void (*)(void *))fn)(memory);
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *owner) {
    FxModuleBus *bus = fx_native_module_bus();
    if (!bus || !owner)
        return 0;
    uintptr_t domain = atomic_load_explicit(&bus->extensions, memory_order_acquire);
    if (domain)
        return (void *)domain;
    /* Prefer the bus's stateless target allocator so the global extension domain
     * never captures an ephemeral FxPlatformOwner pointer. Fall back to the
     * immutable static FxPlatform descriptor when a unit test omits bus init. */
    FxIndexMemory mem = {0};
    FxResult mr = fx_module_bus_memory(bus, &mem);
    if (mr == FX_BUSY)
        return 0;
    if (mr != FX_OK || !mem.allocate || !mem.release) {
        if (!owner->platform || !platform_fn(owner->platform, "rtos.memory.allocate") ||
            !platform_fn(owner->platform, "rtos.memory.release"))
            return 0;
        mem = (FxIndexMemory){(void *)owner->platform, allocate, release};
    }
    FxExtensionDomain *created = fx_extensions_create(mem, 4u * 1024u * 1024u);
    if (!created)
        return 0;
    uintptr_t zero = 0u;
    if (atomic_compare_exchange_strong_explicit(&bus->extensions, &zero, (uintptr_t)created,
                                                memory_order_release, memory_order_acquire))
        return created;
    mem.release(mem.context, created);
    return (void *)zero;
}
