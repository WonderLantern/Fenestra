"""Check each original application's NOR request-mutex binding.

This describes the normal RTOS NOR worker, not a universal lock for early
boot, panic logging, an independent updater, or direct diagnostic commands.
No controller command or original image modification is performed.
"""
import struct

BASE = 0x40160000
PROFILES = {
    'zr-c110': dict(mutex=0xa030f0348, create_call=0x40eb1bac,
        store=(0x40eb1bb0, 0x40eb1bb8, 0x40eb1bbc, 0x40eb1bc0),
        requests=(0x40eb1d08, 0x40eb1e80, 0x40eb1f64, 0x40eb2060, 0x40eb2148),
        unlock=0x401805a4),
    'z9-c532': dict(mutex=0xa02f3faf8, create_call=0x40ca8218,
        store=(0x40ca821c, 0x40ca8224, 0x40ca8228, 0x40ca822c),
        requests=(0x40ca8374, 0x40ca84ec, 0x40ca85d0, 0x40ca86cc, 0x40ca87b4),
        unlock=0x4018058c),
    'z63-c201': dict(mutex=0xa03054d58, create_call=0x40ca80c4,
        create_fn=0x40185064, lock_fn=0x401854ac, try_lock_fn=0x40185788,
        wait_fn=0x40180574, unlock=0x40185d18,
        store=(0x40ca80c8, 0x40ca80d0, 0x40ca80d4, 0x40ca80d8),
        store_insn=0xb9000100,
        requests=(0x40ca8220, 0x40ca847c, 0x40ca8578, 0x40ca8628, 0x40ca8660),
        layouts=((0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 16, 24)),
                 (0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 16, 24)),
                 (0x0c, 21, 0x2c, 0x74, 0x98, (0, 8, 16, 20)),
                 (0x40, 19, 0x70, 0xa0, 0xb4, (0, 8, 16, 24)),
                 (0x08, 19, 0x38, 0x68, 0x7c, (0, 8, 16, 24))),
        err_checks=((0x401858d0, 0x12800628), (0x401858d4, 0x12800509), (0x401858fc, 0x2a1f03e0))),
}


def verify_nor_access(target, data):
    spec = PROFILES[target]

    def word(pc):
        if pc < BASE or pc - BASE + 4 > len(data):
            raise ValueError('truncated native NOR access evidence')
        return struct.unpack_from('<I', data, pc - BASE)[0]

    def exact(pc, value):
        if word(pc) != value:
            raise ValueError(f'native NOR access instruction differs at {pc:#x}')

    def call(pc, destination):
        delta = destination - pc
        if delta % 4 or not -(1 << 27) <= delta < 1 << 27:
            raise ValueError('invalid native NOR branch')
        exact(pc, 0x94000000 | ((delta // 4) & 0x3ffffff))

    def pointer(pcs, register):
        for lane, pc in enumerate(pcs):
            value = (spec['mutex'] >> (16 * lane)) & 65535
            exact(pc, (0xd2800000 if lane == 0 else 0xf2800000) |
                  lane << 21 | value << 5 | register)

    create_fn = spec.get('create_fn', 0x4017f8dc)
    lock_fn = spec.get('lock_fn', 0x4017fd24)
    try_lock_fn = spec.get('try_lock_fn', 0x40180004)
    wait_fn = spec.get('wait_fn', 0x4017bb8c)
    call(spec['create_call'], create_fn)
    pointer(spec['store'], 8)
    exact(spec['store'][-1] + 4, spec.get('store_insn', 0xb9000100))  # STR W0,[X8]
    # Each wrapper takes the same mutex before posting its event, waits for
    # worker completion, then unlocks it. No read calls these write wrappers.
    rows = []
    default_layouts = (
        (0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 12, 16)),
        (0x10, 21, 0x34, 0xa4, 0xc8, (0, 8, 12, 16)),
        (0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 12, 16)),
        (0x0c, 21, 0x2c, 0x74, 0x98, (0, 8, 12, 16)),
        (0x08, 19, 0x38, 0x68, 0x7c, (0, 8, 12, 16)),
    )
    for start, (move, register, lock, wait, unlock, gaps) in zip(spec['requests'], spec.get('layouts', default_layouts)):
        # Stack initialization interrupts the address-construction chain.
        pointer(tuple(start + move + n for n in gaps), register)
        call(start + lock, lock_fn)
        call(start + wait, wait_fn)
        call(start + unlock, spec['unlock'])
        rows.append(dict(entry=hex(start), lock=hex(start + lock),
                         completion_wait=hex(start + wait), unlock=hex(start + unlock)))
    # Independently pinned kernel functions return -50 (other owner), -41 (recursive), 0 (acquired).
    err_checks = spec.get('err_checks', ((0x40180148, 0x1280062a), (0x40180150, 0x12800508), (0x40180178, 0x2a1f03e0)))
    for pc, expected in err_checks:
        exact(pc, expected)
    return dict(schema='fenestra.nor-access/v1', request_mutex=hex(spec['mutex']),
                try_lock=hex(try_lock_fn), unlock=hex(spec['unlock']),
                request_wrappers=rows, coverage='normal RTOS NOR request worker',
                independent_updater_and_diagnostics_covered=False)
