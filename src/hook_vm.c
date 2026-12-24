#include "internal/hook_vm.h"

typedef uint64_t (*HookVmNative)(uint64_t, uint64_t, uint64_t, uint64_t,
                                 uint64_t, uint64_t, uint64_t, uint64_t);

static FxResult instructions(const FxHookInstruction *p, uint32_t count) {
    if (count > FX_HOOK_STEPS) return FX_BOUNDS;
    for (uint32_t i = 0; i < count; ++i) {
        const FxHookInstruction *q = &p[i];
        if (q->op < FX_VM_CONSTANT || q->op > FX_VM_JUMP_ZERO || q->dst > 15u || q->a > 15u || q->b > 15u)
            return FX_ARGUMENT;
        if ((q->op == FX_VM_LOAD || q->op == FX_VM_STORE) &&
            q->b != 1u && q->b != 2u && q->b != 4u && q->b != 8u)
            return FX_ARGUMENT;
        if (q->op == FX_VM_SKIP_ZERO && q->value > count - i - 1u) return FX_BOUNDS;
        if (q->op == FX_VM_JUMP || q->op == FX_VM_JUMP_ZERO) {
            int64_t delta = (int64_t)q->value;
            int64_t target = (int64_t)(i + 1u) + delta;
            if (delta < -(int64_t)FX_HOOK_STEPS || delta > (int64_t)FX_HOOK_STEPS ||
                target < 0 || target > (int64_t)count)
                return FX_BOUNDS;
        }
    }
    return FX_OK;
}

FxResult fx_hook_program_check(const FxHookProgram *p) {
    if (!p || (p->abi != 1u && p->abi != 2u) ||
        (p->bytes != sizeof(FxHookProgram) && p->bytes != sizeof(FxHookProgramV1)) ||
        !p->table || !p->expected || (p->expected & 3u) || (p->offset & 7u))
        return FX_ARGUMENT;
    FxResult r = instructions(p->before, p->before_count);
    return r == FX_OK ? instructions(p->after, p->after_count) : r;
}

static FxResult vm_memory_op(const FxPlatformIO *io, const FxHookInstruction *q, uint64_t a, uint64_t r[16]) {
    if (a > UINT64_MAX - q->value || a + q->value > UINT64_MAX - q->b) return FX_BOUNDS;
    if (io->scalar) {
        uint64_t value = r[q->dst];
        FxResult result = io->scalar(io->context, a + q->value, q->b, &value, (uint32_t)(q->op == FX_VM_STORE));
        if (result != FX_OK) return result;
        if (q->op == FX_VM_LOAD) r[q->dst] = value;
        return FX_OK;
    }
    uint8_t data[8] = {0};
    if (q->op == FX_VM_LOAD) {
        if (!io->read) return FX_CAPABILITY;
        FxResult result = io->read(io->context, a + q->value, data, q->b);
        if (result != FX_OK) return result;
        r[q->dst] = 0;
        for (uint32_t n = 0; n < q->b; ++n) r[q->dst] |= (uint64_t)data[n] << (8u * n);
        return FX_OK;
    }
    if (!io->write) return FX_CAPABILITY;
    for (uint32_t n = 0; n < q->b; ++n) data[n] = (uint8_t)(r[q->dst] >> (8u * n));
    return io->write(io->context, a + q->value, data, q->b);
}

FxResult fxi_hook_vm_execute(const FxPlatformIO *io, const FxHookInstruction *p,
                             const uint64_t *targets, uint32_t count, uint64_t r[16]) {
    uint32_t fuel = 0u;
    for (uint32_t i = 0; i < count;) {
        if (++fuel > FX_HOOK_VM_FUEL) return FX_TIMEOUT;
        const FxHookInstruction *q = &p[i];
        uint64_t a = r[q->a], b = r[q->b];
        uint32_t next = i + 1u;
        switch (q->op) {
        case FX_VM_CONSTANT: r[q->dst] = q->value; break;
        case FX_VM_MOVE: r[q->dst] = a; break;
        case FX_VM_ADD: r[q->dst] = a + b; break;
        case FX_VM_SUBTRACT: r[q->dst] = a - b; break;
        case FX_VM_AND: r[q->dst] = a & b; break;
        case FX_VM_OR: r[q->dst] = a | b; break;
        case FX_VM_XOR: r[q->dst] = a ^ b; break;
        case FX_VM_SHIFT_LEFT: r[q->dst] = a << (b & 63u); break;
        case FX_VM_SHIFT_RIGHT: r[q->dst] = a >> (b & 63u); break;
        case FX_VM_EQUAL: r[q->dst] = (uint64_t)(a == b); break;
        case FX_VM_LESS: r[q->dst] = (uint64_t)(a < b); break;
        case FX_VM_LESS_SIGNED: r[q->dst] = (uint64_t)((int64_t)a < (int64_t)b); break;
        case FX_VM_SKIP_ZERO: if (!a) next = i + 1u + (uint32_t)q->value; break;
        case FX_VM_JUMP: next = (uint32_t)((int64_t)(i + 1u) + (int64_t)q->value); break;
        case FX_VM_JUMP_ZERO: if (!a) next = (uint32_t)((int64_t)(i + 1u) + (int64_t)q->value); break;
        case FX_VM_CALL: {
            HookVmNative fn = (HookVmNative)(uintptr_t)targets[i];
            r[q->dst] = fn(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]);
            break;
        }
        case FX_VM_RETURN: return FX_EMPTY;
        case FX_VM_LOAD:
        case FX_VM_STORE: {
            FxResult mr = vm_memory_op(io, q, a, r);
            if (mr != FX_OK) return mr;
            break;
        }
        default: return FX_INTEGRITY;
        }
        i = next;
    }
    return FX_OK;
}
