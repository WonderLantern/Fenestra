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
    'zr-c200': dict(mutex=0xa031c2348, create_call=0x40eb1af4,
        store=(0x40eb1af8, 0x40eb1b00, 0x40eb1b04, 0x40eb1b08),
        requests=(0x40eb1c50, 0x40eb1dc8, 0x40eb1eac, 0x40eb1fa8, 0x40eb2090),
        unlock=0x401805a4),
    'z9-c532': dict(mutex=0xa02f3faf8, create_call=0x40ca8218,
        store=(0x40ca821c, 0x40ca8224, 0x40ca8228, 0x40ca822c),
        requests=(0x40ca8374, 0x40ca84ec, 0x40ca85d0, 0x40ca86cc, 0x40ca87b4),
        unlock=0x4018058c),
    'z9-c533': dict(mutex=0xa02f3faf8, create_call=0x40ca8218,
        store=(0x40ca821c, 0x40ca8224, 0x40ca8228, 0x40ca822c),
        requests=(0x40ca8374, 0x40ca84ec, 0x40ca85d0, 0x40ca86cc, 0x40ca87b4),
        unlock=0x4018058c),
    'z63-c201': dict(mutex=0xa03054d58, create_call=0x40ca80c4,
        create_target=0x40185064, lock=0x401854ac, event_wait=0x40180574,
        try_lock=0x40185788, try_lock_checks=((0x401858d0, 0x12800628), (0x401858d4, 0x12800509), (0x401858fc, 0x2a1f03e0)),
        store=(0x40ca80c8, 0x40ca80d0, 0x40ca80d4, 0x40ca80d8),
        requests=(0x40ca8220, 0x40ca8398, 0x40ca847c, 0x40ca8578, 0x40ca8660),
        layouts=((0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 16, 24)),
                 (0x10, 21, 0x34, 0xa4, 0xc8, (0, 8, 16, 24)),
                 (0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 16, 24)),
                 (0x0c, 21, 0x2c, 0x74, 0x98, (0, 8, 16, 20)),
                 (0x08, 19, 0x38, 0x68, 0x7c, (0, 8, 16, 24))),
        unlock=0x40185d18),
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

    call(spec['create_call'], spec.get('create_target', 0x4017f8dc))
    pointer(spec['store'], 8)
    exact(spec['store'][-1] + 4, 0xb9000100)  # STR W0,[X8]
    # Each wrapper takes the same mutex before posting its event, waits for
    # worker completion, then unlocks it. No read calls these write wrappers.
    rows = []
    layouts = spec.get('layouts', ((0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 12, 16)),
                                   (0x10, 21, 0x34, 0xa4, 0xc8, (0, 8, 12, 16)),
                                   (0x10, 22, 0x38, 0xbc, 0xe0, (0, 8, 12, 16)),
                                   (0x0c, 21, 0x2c, 0x74, 0x98, (0, 8, 12, 16)),
                                   (0x08, 19, 0x38, 0x68, 0x7c, (0, 8, 12, 16))))
    lock_fn = spec.get('lock', 0x4017fd24)
    wait_fn = spec.get('event_wait', 0x4017bb8c)
    try_lock_fn = spec.get('try_lock', 0x40180004)
    for start, (move, register, lock, wait, unlock, gaps) in zip(spec['requests'], layouts):
        # Stack initialization interrupts the address-construction chain.
        pointer(tuple(start + move + n for n in gaps), register)
        call(start + lock, lock_fn)
        call(start + wait, wait_fn)
        call(start + unlock, spec['unlock'])
        rows.append(dict(entry=hex(start), lock=hex(start + lock),
                         completion_wait=hex(start + wait), unlock=hex(start + unlock)))
    # Both independently pinned kernel functions return these same values.
    checks = spec.get('try_lock_checks', ((0x40180148, 0x1280062a), (0x40180150, 0x12800508), (0x40180178, 0x2a1f03e0)))
    for pc, insn in checks:
        exact(pc, insn)
    return dict(schema='fenestra.nor-access/v1', request_mutex=hex(spec['mutex']),
                try_lock=hex(try_lock_fn), unlock=hex(spec['unlock']),
                request_wrappers=rows, coverage='normal RTOS NOR request worker',
                independent_updater_and_diagnostics_covered=False)
