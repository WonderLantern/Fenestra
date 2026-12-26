#include "internal/platform_internal.h"

static FxBindingLease *lease(FxPlatformOwner *s, uint64_t token) {
    return fx_binding_store_lease(&s->bindings, token);
}
static uintptr_t binding_allocator(const FxPlatformOwner *s, const char *name) {
    const FxNamedBinding *b = fx_platform_find(s, name);
    return b && b->kind == FX_BIND_FUNCTION && b->abi == FX_CALL_U64_8 ? (uintptr_t)b->address : 0u;
}
static void *binding_allocate(void *context, uint32_t bytes) {
    uintptr_t fn = binding_allocator(context, "rtos.memory.allocate");
    return ((void *(*)(uint32_t, uint32_t))fn)(bytes, 0u);
}
static void binding_release(void *context, void *p) {
    ((void (*)(void *))binding_allocator(context, "rtos.memory.release"))(p);
}
void fxi_platform_binding_memory(FxPlatformOwner *s) {
    if (!s->bindings.memory.allocate && binding_allocator(s, "rtos.memory.allocate") &&
        binding_allocator(s, "rtos.memory.release"))
        s->bindings.memory = (FxIndexMemory){s, binding_allocate, binding_release};
}
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *s, uint32_t index) {
    if (!s || !s->platform) return 0;
    if (index < s->platform->count) return &s->platform->bindings[index];
    index -= s->platform->count;
    return fx_binding_store_declaration(&s->bindings, index);
}
static uint32_t binding_total(const FxPlatformOwner *s) {
    return s->platform->count + atomic_load_explicit(&s->bindings.declarations, memory_order_acquire);
}
static const FxNamedBinding *find_binding(const FxPlatformOwner *s, const char *name, uint32_t *index) {
    for (uint32_t i = 0; i < s->platform->count; ++i) {
        const FxNamedBinding *b = &s->platform->bindings[i];
        if (fxi_platform_equal(b->name, name)) {
            if (index) *index = i;
            return b;
        }
    }
    uint32_t declared = 0u;
    const FxNamedBinding *b = fx_binding_store_find(&s->bindings, name, &declared, 0);
    if (b && index) *index = s->platform->count + declared;
    return b;
}
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *s, const char *name) {
    return s && s->platform && name ? find_binding(s, name, 0) : 0;
}
const FxNamedBinding *fx_platform_open_binding(const FxPlatformOwner *s, uint64_t token) {
    FxBindingLease *l = fx_binding_store_lease(&s->bindings, token);
    return l && l->attached == 1u ? fx_platform_binding(s, l->index) : 0;
}
static FxResult declare_binding(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes != sizeof(FxBindingInfo) || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    if (!(s->capabilities & FX_SDK_NATIVE)) return FX_CAPABILITY;
    FxBindingInfo d;
    memcpy(&d, q->data, sizeof(d));
    if (!fxi_platform_text(d.name, 64u, 0) || !d.version || d.reserved || d.available || !d.address ||
        (d.flags & ~7u) || (d.capabilities & ~s->capabilities) || d.address > UINT64_MAX - d.bytes)
        return FX_ARGUMENT;
    if (d.kind == FX_BIND_FUNCTION) {
        if ((d.abi != FX_CALL_U64_8 && d.abi != FX_CALL_AAPCS64) || d.bytes ||
            (d.flags & ~(uint32_t)FX_BIND_ESCAPE) || (d.address & 3u))
            return FX_ARGUMENT;
    } else if (d.kind == FX_BIND_TABLE) {
        if (d.abi != FX_CALL_BYTES || !d.bytes || !(d.flags & (FX_BIND_READ | FX_BIND_WRITE)))
            return FX_ARGUMENT;
    } else
        return FX_CAPABILITY; /* A declaration is not a native callback installer. */
    if (fx_platform_find(s, d.name)) return FX_STATE;
    FxNamedBinding declared = {.name = d.name, .kind = d.kind, .abi = d.abi, .version = d.version,
        .flags = d.flags, .capabilities = d.capabilities, .bytes = d.bytes, .address = d.address};
    memcpy(declared.original, d.original, 16u);
    uint32_t index = 0u;
    fxi_platform_binding_memory(s);
    FxResult r = fx_binding_store_declare(&s->bindings, &declared, &index);
    if (r == FX_OK) a->value[0] = s->platform->count + index;
    return r;
}
FxResult fx_platform_prepare_native(FxPlatformOwner *s, uint64_t handle, const void *data, uint32_t bytes,
                                    FxNamedBinding *out) {
    if (!s || !data || !out) return FX_ARGUMENT;
    FxBindingLease *l = lease(s, handle);
    if (!l || l->attached != 1u) return FX_STALE;
    const FxNamedBinding *b = fx_platform_binding(s, l->index);
    if (!b || b->kind != FX_BIND_FUNCTION) return FX_CAPABILITY;
    if (b->abi == FX_CALL_U64_8) {
        if (bytes != 64u || !s->platform->io.call) return FX_CAPABILITY;
    } else if (b->abi == FX_CALL_AAPCS64) {
        if (bytes != sizeof(FxNativeCallFrame) || !s->platform->io.call_frame) return FX_CAPABILITY;
        FxNativeCallFrame frame;
        memcpy(&frame, data, sizeof(frame));
        FxResult r = fx_native_call_frame_check(&frame);
        if (r != FX_OK) return r;
    } else
        return FX_CAPABILITY;
    *out = *b;
    return FX_OK;
}
FxResult fx_platform_invoke_native(FxPlatformOwner *s, const FxNamedBinding *b, void *data, uint32_t bytes,
                                   uint64_t result[2]) {
    if (!s || !b || !data || !result || b->kind != FX_BIND_FUNCTION) return FX_ARGUMENT;
    result[0] = result[1] = 0u;
    if (b->abi == FX_CALL_AAPCS64) {
        if (bytes != sizeof(FxNativeCallFrame) || !s->platform->io.call_frame) return FX_CAPABILITY;
        FxNativeCallFrame *frame = data;
        FxResult r = fx_native_call_frame_check(frame);
        if (r != FX_OK) return r;
        memset(frame->result, 0, sizeof(frame->result));
        memset(frame->vector_result, 0, sizeof(frame->vector_result));
        r = s->platform->io.call_frame(s->platform->io.context, b, frame);
        if (r == FX_OK) {
            result[0] = frame->result[0];
            result[1] = frame->result[1];
        }
        return r;
    }
    if (b->abi != FX_CALL_U64_8 || bytes != 64u || !s->platform->io.call) return FX_CAPABILITY;
    return s->platform->io.call(s->platform->io.context, b, data, &result[0]);
}
static FxResult binding_capacity(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    fxi_platform_binding_memory(s);
    FxBindingStore *store = &s->bindings;
    FxBindingCapacity info = {.abi = 1u, .bytes = sizeof(info), .lease_slots = store->lease_capacity,
        .active_leases = store->active,
        .declaration_slots = FX_BINDING_INLINE_DECLARATIONS + store->declaration_blocks * FX_BINDING_CHUNK,
        .declarations = atomic_load(&store->declarations), .budget = store->budget, .used = store->used,
        .peak = store->peak, .identities_remaining = (uint32_t)(FX_BINDING_IDENTITIES - s->next_token),
        .inline_leases = FX_BINDING_INLINE_LEASES, .inline_declarations = FX_BINDING_INLINE_DECLARATIONS,
        .profile_bindings = s->platform->count, .allocator_available = (uint32_t)(store->memory.allocate != 0)};
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}
static FxResult binding_info(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    FxPlatformInfo info = {.abi = FX_PLATFORM_ABI, .bytes = sizeof(info), .binding_count = binding_total(s),
        .capabilities = s->capabilities, .ui_controls = FX_UI_CONTROLS, .ui_events = fxi_ui_event_capacity(s),
        .owner = s->owner, .generation = s->generation};
    memcpy(info.identity, s->platform->identity, 32u);
    memcpy(a->value, s->platform->module_identity, 32u);
    const char *names[2] = {s->platform->model, s->platform->firmware};
    char *dest[2] = {info.model, info.firmware};
    const uint32_t limits[2] = {sizeof(info.model), sizeof(info.firmware)};
    for (uint32_t i = 0; i < 2u; ++i)
        if (names[i])
            for (uint32_t j = 0; j + 1u < limits[i] && names[i][j]; ++j) dest[i][j] = names[i][j];
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}
static FxResult binding_enumerate(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[2] || q->arg[3] || q->arg[1] > UINT32_MAX) return FX_ARGUMENT;
    if (q->arg[1] >= binding_total(s)) return FX_EMPTY;
    const FxNamedBinding *b = fx_platform_binding(s, (uint32_t)q->arg[1]);
    FxBindingInfo info = {.kind = b->kind, .abi = b->abi, .version = b->version, .flags = b->flags,
        .capabilities = b->capabilities, .bytes = b->bytes,
        .available = (b->capabilities & ~s->capabilities) ? 0u :
            (b->kind == FX_BIND_HOOK || b->kind == FX_BIND_DEVICE) ? (s->platform->io.resource ? 1u : 0u) :
            b->kind == FX_BIND_FUNCTION ?
                (b->abi == FX_CALL_AAPCS64 ? (s->platform->io.call_frame ? 1u : 0u) :
                 (s->platform->io.call ? 1u : 0u)) : 1u};
    for (uint32_t i = 0; i < 63u && b->name[i]; ++i) info.name[i] = b->name[i];
    memcpy(info.original, b->original, 16u);
    if ((b->flags & FX_BIND_ESCAPE) && (s->capabilities & FX_SDK_NATIVE)) info.address = b->address;
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}
static FxResult binding_open(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[2] > 1u || q->arg[3] || q->bytes != 64u || !fxi_platform_text((const char *)q->data, 64u, 0))
        return FX_ARGUMENT;
    uint32_t index = 0u;
    const FxNamedBinding *b = find_binding(s, (const char *)q->data, &index);
    if (!b) return FX_CAPABILITY;
    if ((b->capabilities & ~s->capabilities) || (q->arg[1] && q->arg[1] != b->version)) return FX_CAPABILITY;
    FxBindingLease *l = q->arg[2] ? 0 : fx_binding_store_existing(&s->bindings, index);
    if (l) {
        a->value[0] = l->token;
        a->value[1] = b->kind;
        a->value[2] = b->abi;
        return l->attached == 1u ? FX_OK : FX_STATE;
    }
    if (s->next_token == FX_BINDING_IDENTITIES) return FX_BUDGET;
    fxi_platform_binding_memory(s);
    uint64_t token = ((uint64_t)s->owner << 48) | ((uint64_t)s->generation << 16) | (s->next_token + 1u);
    FxResult reserved = fx_binding_store_take(&s->bindings, token, index, &l);
    if (reserved != FX_OK) return reserved;
    ++s->next_token;
    ++s->binding_count;
    FxResult attached = FX_OK;
    if (b->kind == FX_BIND_HOOK || b->kind == FX_BIND_DEVICE) {
        attached = s->platform->io.resource
                       ? s->platform->io.resource(s->platform->io.context, FX_RESOURCE_ATTACH, b, s,
                                                  l->token, &l->cookie, q, a)
                       : FX_CAPABILITY;
        /* A nonzero cookie after failure represents uncertain native
         * ownership. Keep it pinned until an acknowledged detach. */
        if (attached != FX_OK && !l->cookie) {
            (void)fx_binding_store_release(&s->bindings, l);
            --s->binding_count;
            return attached;
        }
    }
    l->attached = attached == FX_OK ? 1u : 2u;
    a->value[0] = l->token;
    a->value[1] = b->kind;
    a->value[2] = b->abi;
    a->value[3] = b->flags;
    return attached;
}
static FxResult binding_describe(FxPlatformOwner *s, const FxNamedBinding *b, const FxServiceRequest *q,
                                 FxServiceReply *a) {
    if (q->bytes || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    a->value[0] = b->kind;
    a->value[1] = b->abi;
    a->value[2] = b->version;
    a->value[3] = b->bytes;
    memcpy(a->data, b->original, 16u);
    a->bytes = 16u;
    if ((b->flags & FX_BIND_ESCAPE) && (s->capabilities & FX_SDK_NATIVE)) {
        memcpy(a->data + 16u, &b->address, 8u);
        a->bytes = 24u;
    }
    return FX_OK;
}
static FxResult binding_close(FxPlatformOwner *s, FxBindingLease *l, const FxNamedBinding *b,
                              const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    if (b->kind == FX_BIND_HOOK || b->kind == FX_BIND_DEVICE) {
        FxResult r = s->platform->io.resource(s->platform->io.context, FX_RESOURCE_DETACH, b, s, l->token,
                                              &l->cookie, q, a);
        if (r != FX_OK) return r;
    }
    FxResult released = fx_binding_store_release(&s->bindings, l);
    if (released == FX_OK) --s->binding_count;
    return released;
}
static FxResult binding_table_io(FxPlatformOwner *s, const FxNamedBinding *b, uint32_t op,
                                 const FxServiceRequest *q, FxServiceReply *a) {
    uint64_t offset = q->arg[2], count = q->arg[3];
    if (b->kind != FX_BIND_TABLE || count > FX_SERVICE_BYTES || !count || offset > b->bytes ||
        count > b->bytes - offset)
        return FX_BOUNDS;
    if (op == FX_BIND_COPY) {
        if (!(b->flags & FX_BIND_READ) || !s->platform->io.read) return FX_CAPABILITY;
        FxResult r = s->platform->io.read(s->platform->io.context, b->address + offset, a->data, (uint32_t)count);
        if (r == FX_OK) a->bytes = (uint32_t)count;
        return r;
    }
    if (!(b->flags & FX_BIND_WRITE) || !s->platform->io.write) return FX_CAPABILITY;
    if (q->bytes != count) return FX_ARGUMENT;
    return s->platform->io.write(s->platform->io.context, b->address + offset, q->data, (uint32_t)count);
}
static FxResult binding_call(FxPlatformOwner *s, FxBindingLease *l, const FxNamedBinding *b,
                             const FxServiceRequest *q, FxServiceReply *a) {
    if (b->kind == FX_BIND_HOOK || b->kind == FX_BIND_DEVICE)
        return s->platform->io.resource(s->platform->io.context, FX_RESOURCE_CALL, b, s, l->token, &l->cookie, q, a);
    FxNamedBinding snapshot;
    FxResult result = fx_platform_prepare_native(s, l->token, q->data, q->bytes, &snapshot);
    if (result != FX_OK) return result;
    FxNativeCallFrame frame;
    memcpy(&frame, q->data, q->bytes);
    uint64_t values[2];
    result = fx_platform_invoke_native(s, &snapshot, &frame, q->bytes, values);
    a->value[0] = values[0];
    a->value[1] = values[1];
    if (result == FX_OK && snapshot.abi == FX_CALL_AAPCS64) {
        memcpy(a->data, &frame, sizeof(frame));
        a->bytes = sizeof(frame);
    }
    return result;
}
FxResult fxi_platform_handle_binding(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    uint32_t op = (uint32_t)q->arg[0];
    if (op == FX_BIND_DECLARE) return declare_binding(s, q, a);
    if (op == FX_BIND_CAPACITY) return binding_capacity(s, q, a);
    if (op == FX_BIND_INFO) return binding_info(s, q, a);
    if (op == FX_BIND_ENUMERATE) return binding_enumerate(s, q, a);
    if (op == FX_BIND_OPEN) return binding_open(s, q, a);
    FxBindingLease *l = lease(s, q->arg[1]);
    if (!l) return FX_STALE;
    const FxNamedBinding *b = fx_platform_binding(s, l->index);
    if (op == FX_BIND_DESCRIBE) return binding_describe(s, b, q, a);
    if (op == FX_BIND_CLOSE) return binding_close(s, l, b, q, a);
    if (l->attached != 1u) return FX_STATE;
    if (op == FX_BIND_COPY || op == FX_BIND_STORE) return binding_table_io(s, b, op, q, a);
    if (op != FX_BIND_CALL) return FX_ARGUMENT;
    return binding_call(s, l, b, q, a);
}
