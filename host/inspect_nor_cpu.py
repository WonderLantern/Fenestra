"""Independently verify MMU mutator, spinlock, and NOR callback worker ABIs."""
import hashlib
import struct
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

BASE = 0x40160000
PROFILES = {
    'zr-c110': dict(
        mmu_unmap=0x40172380,
        mmu_map=0x40172b88,
        mmu_protect=0x401731c0,
        mmu_translate=0x40173098,
        mmu_attributes=0x40173104,
        mmu_invalidate=0x4016f1d0,
        spin_init=0x40173b9c,
        spin_try=0x40173c60,
        spin_unlock=0x40173d04,
        mutex=0xa030f0348,
        callback=0xa030f0340,
        event=0xa030f0334,
        mutex_lock=0x4017fd24,
        mutex_try_lock=0x40180004,
        mutex_unlock=0x401805a4,
        event_wait=0x4017bb8c,
        event_set=0x4017b5dc,
        event_set_irq=0x4017b79c,
        event_clear=0x4017b95c,
        event_clear_irq=0x4017ba74,
        is_irq=0x401834a8,
        post=0x40eb1e04,
        clear=0x40eb1e44,
        callback_wrapper=0x40eb2148,
        worker=0x40eb21e4,
        worker_callback_branch=0x40eb24e0,
        worker_cache_fn=0x40f40528,
        irq_disable=0x40e0a49c,
        irq_enable=0x40e0a4c8,
        peer_park_end=0x40eb26c8,
        alloc=0x40f41084,
        free=0x40f410c4,
        thunk_cache_1=0x40e015d8,
        thunk_cache_2=0x40e015f0,
        extra_protected=(
            (0x40e01590, 0x40e016c8),
            (0x413827fc, 0x41382860),
        ),
    ),
    'zr-c200': dict(
        mmu_unmap=0x40172380,
        mmu_map=0x40172b88,
        mmu_protect=0x401731c0,
        mmu_translate=0x40173098,
        mmu_attributes=0x40173104,
        mmu_invalidate=0x4016f1d0,
        spin_init=0x40173b9c,
        spin_try=0x40173c60,
        spin_unlock=0x40173d04,
        mutex=0xa031c2348,
        callback=0xa031c2340,
        event=0xa031c2334,
        mutex_lock=0x4017fd24,
        mutex_try_lock=0x40180004,
        mutex_unlock=0x401805a4,
        event_wait=0x4017bb8c,
        event_set=0x4017b5dc,
        event_set_irq=0x4017b79c,
        event_clear=0x4017b95c,
        event_clear_irq=0x4017ba74,
        is_irq=0x401834a8,
        post=0x40eb1d4c,
        clear=0x40eb1d8c,
        callback_wrapper=0x40eb2090,
        worker=0x40eb212c,
        worker_callback_branch=0x40eb2428,
        worker_cache_fn=0x40f40800,
        irq_disable=0x40e0a49c,
        irq_enable=0x40e0a4c8,
        peer_park_end=0x40eb2610,
        alloc=0x40f4135c,
        free=0x40f4139c,
        thunk_cache_1=0x40e015d8,
        thunk_cache_2=0x40e015f0,
        extra_protected=(
            (0x40e01590, 0x40e016c8),
            (0x41385320, 0x41385384),
        ),
    ),
    'z9-c532': dict(
        mmu_unmap=0x40172380,
        mmu_map=0x40172b88,
        mmu_protect=0x401731c0,
        mmu_translate=0x40173098,
        mmu_attributes=0x40173104,
        mmu_invalidate=0x4016f1d0,
        spin_init=0x40173b9c,
        spin_try=0x40173c60,
        spin_unlock=0x40173d04,
        mutex=0xa02f3faf8,
        callback=0xa02f3faf0,
        event=0xa02f3fae4,
        mutex_lock=0x4017fd24,
        mutex_try_lock=0x40180004,
        mutex_unlock=0x4018058c,
        event_wait=0x4017bb8c,
        event_set=0x4017b5dc,
        event_set_irq=0x4017b79c,
        event_clear=0x4017b95c,
        event_clear_irq=0x4017ba74,
        is_irq=0x40183490,
        post=0x40ca8470,
        clear=0x40ca84b0,
        callback_wrapper=0x40ca87b4,
        worker=0x40ca8850,
        worker_callback_branch=0x40ca8b4c,
        worker_cache_fn=0x40d2f990,
        irq_disable=0x40c09fdc,
        irq_enable=0x40c0a008,
        peer_park_end=0x40ca8d34,
        alloc=0x40d30458,
        free=0x40d30498,
        thunk_cache_1=0x40c015c0,
        thunk_cache_2=0x40c015d8,
        extra_protected=(
            (0x40c011fc, 0x40c01220),
            (0x40d314e8, 0x40d31660),
            (0x4118b754, 0x4118b7b0),
        ),
    ),
    'z9-c533': dict(
        mmu_unmap=0x40172380,
        mmu_map=0x40172b88,
        mmu_protect=0x401731c0,
        mmu_translate=0x40173098,
        mmu_attributes=0x40173104,
        mmu_invalidate=0x4016f1d0,
        spin_init=0x40173b9c,
        spin_try=0x40173c60,
        spin_unlock=0x40173d04,
        mutex=0xa02f3faf8,
        callback=0xa02f3faf0,
        event=0xa02f3fae4,
        mutex_lock=0x4017fd24,
        mutex_try_lock=0x40180004,
        mutex_unlock=0x4018058c,
        event_wait=0x4017bb8c,
        event_set=0x4017b5dc,
        event_set_irq=0x4017b79c,
        event_clear=0x4017b95c,
        event_clear_irq=0x4017ba74,
        is_irq=0x40183490,
        post=0x40ca8470,
        clear=0x40ca84b0,
        callback_wrapper=0x40ca87b4,
        worker=0x40ca8850,
        worker_callback_branch=0x40ca8b4c,
        worker_cache_fn=0x40d2f990,
        irq_disable=0x40c09fdc,
        irq_enable=0x40c0a008,
        peer_park_end=0x40ca8d34,
        alloc=0x40d30458,
        free=0x40d30498,
        thunk_cache_1=0x40c015c0,
        thunk_cache_2=0x40c015d8,
        extra_protected=(
            (0x40c011fc, 0x40c01220),
            (0x40d314e8, 0x40d31660),
            (0x4118b7bc, 0x4118b818),
        ),
    ),
    'z63-c201': dict(
        mmu_unmap=0x401744c0,
        mmu_map=0x40174ccc,
        mmu_protect=0x401752f4,
        mmu_translate=0x401751dc,
        mmu_attributes=0x40175248,
        mmu_attributes_err_off=0x8c,
        mmu_invalidate=0x401707c8,
        spin_init=0x40176b50,
        spin_try=0x40176c18,
        spin_try_offs=(0x50, 0x64, 0x84, 0xa4),
        spin_unlock=0x40176cc0,
        spin_unlock_offs=(0x08, 0x0c, 0x20, 0x34, 0x50),
        spin_unlock_alt=True,
        mutex=0xa03054d58,
        callback=0xa03054d50,
        event=0xa03054d44,
        mutex_lock=0x401854ac,
        mutex_try_lock=0x40185788,
        mutex_unlock=0x40185d18,
        event_wait=0x40180574,
        event_set=0x4017ffc4,
        event_set_irq=0x40180184,
        event_clear=0x40180344,
        event_clear_irq=0x4018045c,
        is_irq=0x40189440,
        post=0x40ca831c,
        clear=0x40ca835c,
        callback_wrapper=0x40ca8660,
        worker=0x40ca86fc,
        worker_callback_branch=0x40ca89f0,
        worker_cache_fn=0x40d32254,
        irq_disable=0x40c0a0dc,
        irq_enable=0x40c0a108,
        peer_park_end=0x40ca8c00,
        alloc=0x40d32d00,
        free=0x40d32d40,
        cw_layout='z63',
        extra_protected=(
            (0x416691a0, 0x416692b0),
            (0x41188a64, 0x41188ab0),
            (0x40c001ec, 0x40c00204),
        ),
    ),
}


def merge_byte_ranges(ranges):
    ordered = sorted((begin, end) for begin, end in ranges if end > begin)
    merged = []
    for begin, end in ordered:
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((begin, end))
    return merged


def merge_ranges(ranges):
    return merge_byte_ranges((begin & ~4095, (end + 4095) & ~4095) for begin, end in ranges if end > begin)


def verify_nor_cpu(target, data):
    p = PROFILES[target]
    decode = Cs(CS_ARCH_ARM64, CS_MODE_ARM)

    def word(pc):
        if pc < BASE or pc - BASE + 4 > len(data):
            raise ValueError('truncated native NOR CPU evidence')
        return struct.unpack_from('<I', data, pc - BASE)[0]

    def exact(pc, value):
        if word(pc) != value:
            raise ValueError(f'native NOR CPU instruction differs at {pc:#x}')

    def insn(pc, mnemonic, op_str):
        decoded = list(decode.disasm_lite(data[pc - BASE:pc - BASE + 4], pc))
        if len(decoded) != 1 or decoded[0][2] != mnemonic or decoded[0][3] != op_str:
            raise ValueError(f'native NOR CPU ABI differs at {pc:#x}')

    def branch(pc, destination, link):
        delta = destination - pc
        if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
            raise ValueError(f'out-of-range native NOR CPU branch at {pc:#x}')
        exact(pc, (0x94000000 if link else 0x14000000) | ((delta // 4) & 0x3ffffff))

    def mov64(pcs, addr, reg):
        for lane, pc in enumerate(pcs):
            value = (addr >> (16 * lane)) & 65535
            exact(pc, (0xd2800000 if lane == 0 else 0xf2800000) |
                  (lane << 21) | (value << 5) | reg)

    # 1. Verify MMU context mutators, queries, and invalidation.
    insn(p['mmu_unmap'], 'sub', 'sp, sp, #0x70')
    branch(p['mmu_unmap'] + 0x54, p['mmu_unmap'], True)
    insn(p['mmu_map'], 'sub', 'sp, sp, #0xa0')
    branch(p['mmu_map'] + 0x80, p['mmu_map'], True)
    insn(p['mmu_protect'], 'sub', 'sp, sp, #0x80')
    branch(p['mmu_protect'] + 0x68, p['mmu_protect'], True)
    insn(p['mmu_translate'], 'sub', 'sp, sp, #0x30')
    insn(p['mmu_translate'] + 0x58, 'mov', 'w0, #-0x1a')
    insn(p['mmu_attributes'], 'sub', 'sp, sp, #0x20')
    insn(p['mmu_attributes'] + p.get('mmu_attributes_err_off', 0x9c), 'mov', 'w0, #-0x1a')
    for off, (m, o) in ((0, ('dsb', 'sy')), (4, ('tlbi', 'vmalle1is')), (8, ('dsb', 'sy')),
                        (12, ('isb', '')), (16, ('ret', ''))):
        insn(p['mmu_invalidate'] + off, m, o)

    # 2. Verify native spinlock init/try-lock/unlock ABI (16-byte lock, -1009 contention).
    insn(p['spin_init'] + 0x0, 'cbz', f"x0, #{p['spin_init'] + 0x1c:#x}")
    insn(p['spin_init'] + 0x4, 'movi', 'd0, #0x000000000000ff')
    insn(p['spin_init'] + 0xc, 'str', 'd0, [x0]')
    insn(p['spin_init'] + 0x24, 'ret', '')

    ldxr_o, stxr_o, err_o, ret_o = p.get('spin_try_offs', (0x4c, 0x60, 0x80, 0xa0))
    insn(p['spin_try'] + 0x4, 'mrs', 'x9, daif')
    insn(p['spin_try'] + 0x8, 'msr', 'daifset, #2')
    insn(p['spin_try'] + 0xc, 'mrs', 'x8, mpidr_el1')
    insn(p['spin_try'] + 0x10, 'ldr', 'w10, [x0]')
    insn(p['spin_try'] + 0x24, 'add', 'w8, w8, #1')
    insn(p['spin_try'] + ldxr_o, 'ldxr', 'w1, [x0]')
    insn(p['spin_try'] + stxr_o, 'stxr', 'w3, w8, [x0]')
    insn(p['spin_try'] + err_o, 'mov', 'w8, #-0x3f1')
    insn(p['spin_try'] + ret_o, 'ret', '')

    u_mpidr, u_ldr, u_subs, u_free, u_ret = p.get('spin_unlock_offs', (0x08, 0x0c, 0x20, 0x34, 0x50))
    if p.get('spin_unlock_alt'):
        insn(p['spin_unlock'] + 0x04, 'mrs', 'x9, mpidr_el1')
        insn(p['spin_unlock'] + 0x08, 'ldr', 'w10, [x0]')
        insn(p['spin_unlock'] + 0x20, 'subs', 'w9, w9, #1')
        insn(p['spin_unlock'] + 0x34, 'mov', 'w0, #0xff')
        insn(p['spin_unlock'] + 0x50, 'ret', '')
    else:
        insn(p['spin_unlock'] + u_mpidr, 'mrs', 'x9, mpidr_el1')
        insn(p['spin_unlock'] + u_ldr, 'ldr', 'w10, [x8]')
        insn(p['spin_unlock'] + u_subs, 'subs', 'w9, w9, #1')
        insn(p['spin_unlock'] + u_free, 'mov', 'w0, #0xff')
        insn(p['spin_unlock'] + u_ret, 'ret', '')

    # 3. Verify NOR callback wrapper (and its stock store-before-lock race).
    cw = p['callback_wrapper']
    if p.get('cw_layout') == 'z63':
        insn(cw, 'str', 'x30, [sp, #-0x20]!')
        insn(cw + 4, 'stp', 'x20, x19, [sp, #0x10]')
        mov64((cw + 0x08, cw + 0x10, cw + 0x18, cw + 0x20), p['mutex'], 19)
        mov64((cw + 0x0c, cw + 0x14, cw + 0x1c, cw + 0x24), p['callback'], 9)
        insn(cw + 0x30, 'str', 'x0, [x9]')  # Stock store BEFORE mutex_lock!
        branch(cw + 0x38, p['mutex_lock'], True)
        mov64((cw + 0x3c, cw + 0x44, cw + 0x48, cw + 0x4c), p['event'], 20)
        insn(cw + 0x40, 'mov', 'w1, #0x4000')
        branch(cw + 0x54, p['post'], True)
        insn(cw + 0x60, 'mov', 'w1, #0x8000')
        insn(cw + 0x64, 'mov', 'w2, #1')
        branch(cw + 0x68, p['event_wait'], True)
        insn(cw + 0x70, 'mov', 'w1, #0x8000')
        branch(cw + 0x74, p['clear'], True)
        branch(cw + 0x7c, p['mutex_unlock'], True)
        insn(cw + 0x88, 'ret', '')
    else:
        insn(cw, 'str', 'x20, [sp, #-0x20]!')
        insn(cw + 4, 'stp', 'x19, x30, [sp, #0x10]')
        mov64((cw + 0x08, cw + 0x10, cw + 0x14, cw + 0x18), p['mutex'], 19)
        mov64((cw + 0x1c, cw + 0x20, cw + 0x24, cw + 0x2c), p['callback'], 9)
        insn(cw + 0x30, 'str', 'x0, [x9]')  # Stock store BEFORE mutex_lock!
        branch(cw + 0x38, p['mutex_lock'], True)
        mov64((cw + 0x3c, cw + 0x40, cw + 0x44, cw + 0x48), p['event'], 20)
        insn(cw + 0x4c, 'mov', 'w1, #0x4000')
        branch(cw + 0x54, p['post'], True)
        insn(cw + 0x5c, 'mov', 'w1, #0x8000')
        insn(cw + 0x60, 'mov', 'w2, #1')
        branch(cw + 0x68, p['event_wait'], True)
        insn(cw + 0x70, 'mov', 'w1, #0x8000')
        branch(cw + 0x74, p['clear'], True)
        branch(cw + 0x7c, p['mutex_unlock'], True)
        insn(cw + 0x88, 'ret', '')

    # 4. Verify post/clear helpers tail-call RTOS event primitives.
    branch(p['post'] + 0x10, p['is_irq'], True)
    branch(p['post'] + 0x28, p['event_set_irq'], False)
    branch(p['post'] + 0x3c, p['event_set'], False)
    branch(p['clear'] + 0x10, p['is_irq'], True)
    branch(p['clear'] + 0x28, p['event_clear_irq'], False)
    branch(p['clear'] + 0x38, p['event_clear'], False)

    # 5. Verify NOR worker callback dispatch (cache clean, indirect call, IRQ unmask, peer wake).
    cb = p['worker_callback_branch']
    insn(cb + 0x04, 'mov', 'w0, #0x40000000')
    insn(cb + 0x08, 'mov', 'w1, #0x8000000')
    branch(cb + 0x0c, p['worker_cache_fn'], True)
    insn(cb + 0x10, 'ldr', 'x8, [sp, #0x28]')
    insn(cb + 0x14, 'ldr', 'x8, [x8]')
    insn(cb + 0x1c, 'blr', 'x8')
    branch(cb + 0x20, p['irq_enable'], True)
    insn(p['irq_disable'] + (0x8 if p.get('cw_layout') == 'z63' else 0x4), 'msr', 'daifset, #2')
    insn(p['irq_enable'] + 0x0, 'msr', 'daifclr, #2')

    # 6. Collect all coordinator/worker/allocator ranges that XIP must never overwrite.
    raw_ranges = [
        (BASE, 0x40200000),  # Kernel MMU/spinlock/mutex/event/task + Loader + Core/Port arena
        (p['post'], p['peer_park_end']),
        (p['irq_disable'], p['irq_enable'] + 0x10),
        (p['worker_cache_fn'], p['worker_cache_fn'] + 0x80),
        (p['alloc'], p['free'] + 0x100),
        *([(p['thunk_cache_1'], p['thunk_cache_2'] + 0x20)] if 'thunk_cache_1' in p else []),
        *p.get('extra_protected', ()),
    ]
    protected = merge_ranges(raw_ranges)
    # Enforce bounded multi-hop CFG direct-branch XIP call closure (never falls past ret/b/br).
    def _branch_target(pc, w):
        op = w >> 26
        if op in (0x05, 0x25):  # b / bl
            disp = w & 0x3ffffff
            if disp & 0x2000000: disp -= 0x4000000
            return ('bl' if op == 0x25 else 'b', pc + disp * 4)
        if (w & 0xff000010) == 0x54000000:  # b.cond
            disp = (w >> 5) & 0x7ffff
            if disp & 0x40000: disp -= 0x80000
            return ('cond', pc + disp * 4)
        if (w & 0x7e000000) == 0x34000000:  # cbz / cbnz
            disp = (w >> 5) & 0x7ffff
            if disp & 0x40000: disp -= 0x80000
            return ('cond', pc + disp * 4)
        if (w & 0x7e000000) == 0x36000000:  # tbz / tbnz
            disp = (w >> 5) & 0x3fff
            if disp & 0x2000: disp -= 0x4000
            return ('cond', pc + disp * 4)
        return (None, None)
    def _decode_veneer(pc):
        # Match PC-relative AArch64 veneer: ldr x16, #off; adr x17, #off; add x16, x16, x17; br x16
        if pc - BASE + 16 > len(data):
            return None
        w0, w1, w2, w3 = word(pc), word(pc + 4), word(pc + 8), word(pc + 12)
        if (w0 & 0xff00001f) != 0x58000010 or (w1 & 0x9f00001f) != 0x10000011:
            return None
        if w2 != 0x8b110210 or w3 != 0xd61f0200:
            return None
        imm_ldr = (w0 >> 5) & 0x7ffff
        if imm_ldr & 0x40000:
            imm_ldr -= 0x80000
        lit_pc = pc + imm_ldr * 4
        if lit_pc < BASE or lit_pc - BASE + 8 > len(data):
            return None
        off_val = struct.unpack_from('<q', data, lit_pc - BASE)[0]
        imm_adr = (((w1 >> 5) & 0x7ffff) << 2) | ((w1 >> 29) & 0x3)
        if imm_adr & 0x100000:
            imm_adr -= 0x200000
        return (pc + 4 + imm_adr + off_val) & 0xffffffffffffffff

    visited = set()
    queue = []
    # Seed every instruction inside the known NOR worker and cache-helper spans.
    for span_lo, span_hi in ((p['post'], p['peer_park_end']), (p['worker_cache_fn'], p['worker_cache_fn'] + 0x80)):
        queue.append((span_lo, span_hi))
    while queue:
        lo, hi = queue.pop()
        is_callee = (hi == lo + 0x800)
        pc = lo
        closed = not is_callee
        while pc < hi and pc - BASE + 4 <= len(data):
            if pc in visited and is_callee:
                closed = True
                break
            visited.add(pc)
            w = word(pc)
            veneer_dst = _decode_veneer(pc)
            if veneer_dst is not None:
                if 0x40200000 <= veneer_dst < 0x50000000:
                    if not any(rlo <= veneer_dst < rhi for rlo, rhi in protected):
                        raise ValueError(f'{target} unprotected NOR worker XIP veneer target {veneer_dst:#x} from {pc:#x}')
                    if veneer_dst not in visited:
                        queue.append((veneer_dst, veneer_dst + 0x800))
                if is_callee:
                    closed = True
                    break
                pc += 16
                continue
            if w in (0xd65f03c0, 0xd65f0fff) or (w & 0xfffffc1f) == 0xd61f0000:  # ret/reta/br
                if is_callee:
                    closed = True
                    break
                pc += 4
                continue
            kind, dst = _branch_target(pc, w)
            if kind is not None and dst >= 0x40200000:
                if not any(rlo <= dst < rhi for rlo, rhi in protected):
                    raise ValueError(f'{target} unprotected NOR worker XIP target {dst:#x} from {pc:#x}')
                if kind in ('bl', 'b', 'cond') and dst not in visited:
                    if len(visited) >= 8192:
                        raise ValueError(f'{target} NOR worker CFG closure exceeded 8192 instructions at {dst:#x}')
                    queue.append((dst, dst + 0x800))
                if kind == 'b' and is_callee:
                    closed = True
                    break
            pc += 4
        if is_callee and not closed:
            raise ValueError(f'{target} NOR worker callee at {lo:#x} exceeded 0x800 byte CFG scan limit')

    return dict(
        schema='fenestra.nor-cpu/v1',
        mmu_unmap=p['mmu_unmap'],
        mmu_map=p['mmu_map'],
        mmu_protect=p['mmu_protect'],
        mmu_translate=p['mmu_translate'],
        mmu_attributes=p['mmu_attributes'],
        mmu_invalidate=p['mmu_invalidate'],
        mmu_unmap_before=data[p['mmu_unmap'] - BASE:p['mmu_unmap'] - BASE + 4].hex(),
        mmu_map_before=data[p['mmu_map'] - BASE:p['mmu_map'] - BASE + 4].hex(),
        mmu_protect_before=data[p['mmu_protect'] - BASE:p['mmu_protect'] - BASE + 4].hex(),
        spin_init=p['spin_init'],
        spin_try=p['spin_try'],
        spin_unlock=p['spin_unlock'],
        mutex=p['mutex'],
        callback=p['callback'],
        event=p['event'],
        mutex_lock=p['mutex_lock'],
        mutex_try_lock=p['mutex_try_lock'],
        mutex_unlock=p['mutex_unlock'],
        event_wait=p['event_wait'],
        post=p['post'],
        clear=p['clear'],
        callback_wrapper=cw,
        callback_wrapper_before=data[cw - BASE:cw - BASE + 4].hex(),
        ram_range=[0xa00000000, 0xa40000000],
        code_begin=0x40200000,
        protected_ranges=protected,
        callback_wrapper_sha256=hashlib.sha256(data[cw - BASE:cw - BASE + 0x8c]).hexdigest(),
    )
