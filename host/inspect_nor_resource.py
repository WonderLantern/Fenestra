"""Verify the ordinary resource pointer getter, independently per application.

The direct caller list describes reachability, NOT a persistence classification.
Modules select an exact read-only consumer; there is no wildcard override.
"""
import hashlib
import struct

BASE = 0x40160000
PROFILES = {
    'zr-c110': dict(getter=0x40f80fa4, inner=0x40f82cd0, descriptor=0x40f87680,
                    describe=0x40f80f24, describe_inner=0x40f8207c,
                    group=0x40f87664, bank_select=0x40f86214, limit=0x64, table=0xa029414a8),
    'z9-c532': dict(getter=0x40d700e0, inner=0x40d718ac, descriptor=0x40d76084,
                    describe=0x40d70060, describe_inner=0x40d7117c,
                    group=0x40d76068, bank_select=0x40d74a94, limit=0x5f, table=0xa029256b8),
}


def verify_nor_resource(target, data):
    p = PROFILES[target]

    def word(pc):
        if pc < BASE or pc - BASE + 4 > len(data):
            raise ValueError('truncated original resource reader')
        return struct.unpack_from('<I', data, pc - BASE)[0]

    def exact(pc, expected):
        if word(pc) != expected:
            raise ValueError(f'original resource reader differs at {pc:#x}')

    def branch(pc, destination, link):
        exact(pc, (0x94000000 if link else 0x14000000) |
              (((destination-pc)//4) & 0x3ffffff))

    cmp = 0x7100001f | p['limit'] << 10
    getter, inner, desc = (p[k] for k in ('getter', 'inner', 'descriptor'))
    for start in (getter, inner):
        for offset, value in enumerate((cmp, 0x54000069, 0xaa1f03e0, 0xd65f03c0)):
            exact(start + offset*4, value)
    branch(getter+16, inner, False)
    exact(inner+16, 0xf81f0ffe)  # STR LR,[SP,#-16]!
    branch(inner+20, desc, True)
    for offset, value in enumerate((0xf84107fe, 0xb4000040, 0xf9400800, 0xd65f03c0)):
        exact(inner+24+offset*4, value)
    exact(desc, cmp)
    exact(desc+4, 0x54000168)
    for lane, offset in enumerate((8, 12, 16, 24)):
        value = (p['table'] >> (16*lane)) & 65535
        exact(desc+offset, (0xd2800000 if lane == 0 else 0xf2800000) |
              lane << 21 | value << 5 | 8)
    for offset, value in {20:0x321c07e9,28:0x9ba92008,32:0xb9400109,
                          36:0x6b00013f,40:0x9a9f0100,44:0xd65f03c0,
                          48:0xaa1f03e0,52:0xd65f03c0}.items():
        exact(desc+offset, value)
    # Verify the data flow, not just the final stores: the helper writes the
    # resource size at +16 and selected bank size at +20 of its local result.
    # The wrapper splits that 64-bit pair to output +20 and +24. Its padding
    # at +28 is untouched. Bank selection can choose the alternate ROM bank.
    describe=p['describe']
    branch(describe+32, desc, True)
    branch(describe+56,p['describe_inner'],True)
    exact(describe+20,0x7100029f | p['limit'] << 10)
    for offset,value in {12:0xaa0103f3,40:0xf9400408,52:0xb9001268,
                         64:0x3dc007e0,72:0xf94013e9,76:0x3d8003e0,
                         80:0xf94007e8,84:0xd360fd2a,88:0xf9000668,
                         92:0xf94003e8,96:0x2902aa69,100:0xf9000268}.items():
        exact(describe+offset,value)
    helper=p['describe_inner']
    exact(helper+28,0x7100029f | p['limit'] << 10)
    branch(helper+48,desc,True)
    branch(helper+76,p['group'],True)
    branch(helper+168,p['bank_select'],True)
    for offset,value in {16:0xaa0103f3,72:0xb94026a0,88:0xf9400aa8,
                         92:0xaa1403f6,96:0xf9000268,100:0xb9401aa0,
                         104:0xb9001260,108:0xf8408ec8,112:0xb4000288,
                         148:0xf9400688,156:0xb8410ea8,172:0x7100041f,
                         176:0x9a96b294,180:0x14000004,192:0x91004295,
                         196:0xf9400288,204:0xf9000668,208:0xb94002a8,
                         212:0xb9001668}.items():
        exact(helper+offset,value)
    # Only direct BL callers can be selected. Tail wrappers would retain the
    # caller's LR and need a separate scope proof; do not treat them as BLs.
    callers=[]
    for offset in range(0, min(getter-BASE, len(data)) & ~3, 4):
        instruction=struct.unpack_from('<I',data,offset)[0]
        if instruction >> 26 != 0x25:
            continue
        delta=instruction & 0x3ffffff
        if delta & 0x2000000: delta-=0x4000000
        pc=BASE+offset
        if pc+delta*4==getter:callers.append(pc+4)
    # Later code is also an ordinary caller. Scan to the code/data boundary
    # determined by the initialized-data source (not the full embedded data).
    code_end=struct.unpack_from('<Q',data,0x8148)[0]
    if not getter-BASE < code_end <= len(data):raise ValueError('original data boundary differs')
    for offset in range(getter-BASE, code_end & ~3, 4):
        instruction=struct.unpack_from('<I',data,offset)[0]
        if instruction >> 26 != 0x25:continue
        delta=instruction & 0x3ffffff
        if delta & 0x2000000:delta-=0x4000000
        pc=BASE+offset
        if pc+delta*4==getter:callers.append(pc+4)
    if not callers:raise ValueError('no original resource pointer consumers')
    return dict(schema='fenestra.nor-resource/v1', **p, site=getter+16,
                before=data[getter+16-BASE:getter+20-BASE].hex(), callers=callers,
                reader_sha256=hashlib.sha256(data[inner-BASE:inner-BASE+40]).hexdigest(),
                descriptor_sha256=hashlib.sha256(data[describe-BASE:describe-BASE+128]).hexdigest(),
                descriptor_helper_sha256=hashlib.sha256(data[helper-BASE:helper-BASE+236]).hexdigest(),
                consumer_persistence_classified=False)
