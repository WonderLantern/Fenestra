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

    call(spec['create_call'], 0x4017f8dc)
    pointer(spec['store'], 8)
    exact(spec['store'][-1] + 4, 0xb9000100)  # STR W0,[X8]
    # Each wrapper takes the same mutex before posting its event, waits for
    # worker completion, then unlocks it. No read calls these write wrappers.
    rows = []
    layouts = ((0x10, 22, 0x38, 0xbc, 0xe0),
               (0x10, 21, 0x34, 0xa4, 0xc8),
               (0x10, 22, 0x38, 0xbc, 0xe0),
               (0x0c, 21, 0x2c, 0x74, 0x98),
               (0x08, 19, 0x38, 0x68, 0x7c))
    for start, (move, register, lock, wait, unlock) in zip(spec['requests'], layouts):
        # Stack initialization interrupts the address-construction chain.
        gaps = (0, 8, 12, 16)
        pointer(tuple(start + move + n for n in gaps), register)
        call(start + lock, 0x4017fd24)
        call(start + wait, 0x4017bb8c)
        call(start + unlock, spec['unlock'])
        rows.append(dict(entry=hex(start), lock=hex(start + lock),
                         completion_wait=hex(start + wait), unlock=hex(start + unlock)))
    # Both independently pinned kernel functions return these same values.
    exact(0x40180148, 0x1280062a)  # MOV W10,#-50 (another owner)
    exact(0x40180150, 0x12800508)  # MOV W8,#-41 (already owned by this task)
    exact(0x40180178, 0x2a1f03e0)  # MOV W0,WZR (acquired)
    return dict(schema='fenestra.nor-access/v1', request_mutex=hex(spec['mutex']),
                try_lock=hex(0x40180004), unlock=hex(spec['unlock']),
                request_wrappers=rows, coverage='normal RTOS NOR request worker',
                independent_updater_and_diagnostics_covered=False)
