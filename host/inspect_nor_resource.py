"""Verify the ordinary resource pointer getter, independently per application.

The direct caller list describes reachability, NOT a persistence classification.
Modules select an exact read-only consumer; there is no wildcard override.
"""
import hashlib
import struct

BASE = 0x40160000
PROFILES = {
    'zr-c110': dict(getter=0x40f80fa4, getter2=0x40f80fb8, getter2_check=0x40f84d7c,
                    getter2_rom=0x40f82cf8, inner=0x40f82cd0, descriptor=0x40f87680,
                    describe=0x40f80f24, describe_inner=0x40f8207c,
                    group=0x40f87664, bank_select=0x40f86214, limit=0x64, table=0xa029414a8,
                    copy=0x40eb4694, copy_submit=0x40eb4a30, copy_xlate=0x40eb54d4,
                    copy_wait=0x40eb4600, copy_event_wait=0x40f40980,
                    latched=[
                        (0x64, 0x41145810, 0x4114581c, True, 0x41355460, 0x413628a0, 0xa057b0340),
                        (0x5a, 0x41145838, 0x41145840, True, 0x41361a1c, 0x4136f3e8, 0xa057b0eb0),
                        (0x0c, 0x41145844, 0x4114584c, True, 0x41361a20, 0x4136f400, 0xa057b0ea0),
                        (0x62, 0x41145850, 0x4114585c, False, 0x41361a18, 0x4136f3d0, 0xa057b0ea8),
                    ]),
    'zr-c200': dict(getter=0x40f826bc, getter2=0x40f826d0, getter2_check=0x40f86494,
                    getter2_rom=0x40f84410, inner=0x40f843e8, descriptor=0x40f88d98,
                    describe=0x40f8263c, describe_inner=0x40f83794,
                    group=0x40f88d7c, bank_select=0x40f8792c, limit=0x64, table=0xa02942208,
                    copy=0x40eb45dc, copy_submit=0x40eb4978, copy_xlate=0x40eb541c,
                    copy_wait=0x40eb4548, copy_event_wait=0x40f40c58,
                    latched=[
                        (0x64, 0x411477e4, 0x411477f0, True, 0x41357f14, 0x41365390, 0xa058db040),
                        (0x5a, 0x4114780c, 0x41147814, True, 0x4136450c, 0x41371f0c, 0xa058dbbb0),
                        (0x0c, 0x41147818, 0x41147820, True, 0x41364510, 0x41371f24, 0xa058dbba0),
                        (0x62, 0x41147824, 0x41147830, False, 0x41364508, 0x41371ef4, 0xa058dbba8),
                    ]),
    'z9-c532': dict(getter=0x40d700e0, getter2=0x40d700f4, getter2_check=0x40d739e4,
                    getter2_rom=0x40d718d4, inner=0x40d718ac, descriptor=0x40d76084,
                    describe=0x40d70060, describe_inner=0x40d7117c,
                    group=0x40d76068, bank_select=0x40d74a94, limit=0x5f, table=0xa029256b8,
                    copy=0x40caad00, copy_submit=0x40cab09c, copy_xlate=0x40cabb40,
                    copy_wait=0x40caac6c, copy_event_wait=0x40d2fd54,
                    latched=[
                        (0x5f, 0x40f5c910, 0x40f5c918, True, 0x4115cbf4, 0x4116c430, 0xa04c22980),
                        (0x55, 0x40f5c91c, 0x40f5c924, True, 0x4116a4b4, 0x4117bbe4, 0xa04c23258),
                        (0x0b, 0x40f5c928, 0x40f5c930, True, 0x4116a4b8, 0x4117bbfc, 0xa04c23248),
                        (0x5d, 0x40f5c934, 0x40f5c93c, True, 0x4116a4b0, 0x4117bbcc, 0xa04c23250),
                    ]),
    'z9-c533': dict(getter=0x40d700e0, getter2=0x40d700f4, getter2_check=0x40d739e4,
                    getter2_rom=0x40d718d4, inner=0x40d718ac, descriptor=0x40d76084,
                    describe=0x40d70060, describe_inner=0x40d7117c,
                    group=0x40d76068, bank_select=0x40d74a94, limit=0x5f, table=0xa029256b8,
                    copy=0x40caad00, copy_submit=0x40cab09c, copy_xlate=0x40cabb40,
                    copy_wait=0x40caac6c, copy_event_wait=0x40d2fd54,
                    latched=[
                        (0x5f, 0x40f5c978, 0x40f5c980, True, 0x4115cc5c, 0x4116c498, 0xa04c22980),
                        (0x55, 0x40f5c984, 0x40f5c98c, True, 0x4116a51c, 0x4117bc4c, 0xa04c23258),
                        (0x0b, 0x40f5c990, 0x40f5c998, True, 0x4116a520, 0x4117bc64, 0xa04c23248),
                        (0x5d, 0x40f5c99c, 0x40f5c9a4, True, 0x4116a518, 0x4117bc34, 0xa04c23250),
                    ]),
    'z63-c201': dict(getter=0x40d71858, getter2=0x40d7186c, getter2_check=0x40d750ac,
                     getter2_rom=0x40d72fa4, inner=0x40d72f7c, descriptor=0x40d7782c,
                     describe=0x40d717dc, describe_inner=0x40d72868,
                     group=0x40d77810, bank_select=0x40d76144, limit=0x63, table=0xa0292da40,
                     copy=0x40caab5c, copy_submit=0x40caaf20, copy_xlate=0x40cab97c,
                     copy_wait=0x40caaac8, copy_event_wait=0x40d32618,
                     layout='z63',
                     latched=[
                         (0x63, 0x40f3f9e8, 0x40f3f9f0, True, 0x4115f39c, 0x4116d0a0, 0xa04ce57f0),
                         (0x59, 0x40f3f9f4, 0x40f3f9fc, True, 0x4116c214, 0x41179f78, 0xa04ce6360),
                         (0x0b, 0x40f3fa00, 0x40f3fa08, True, 0x4116c218, 0x41179f90, 0xa04ce6350),
                         (0x61, 0x40f3fa0c, 0x40f3fa1c, False, 0x4116c210, 0x41179f60, 0xa04ce6358),
                     ],
                     direct_latched=[
                         (0x1f, 0x40d7b67c, 0x40d7b680, 0x40d7b658, 0xa0362d8a8),
                         (0x24, 0x40d7b700, 0x40d7b704, 0x40d7b6dc, 0xa0362d878),
                         (0x23, 0x40d7b804, 0x40d7b808, 0x40d7b7e0, 0xa0362d888),
                         (0x27, 0x40d7b884, 0x40d7b888, 0x40d7b860, 0xa0362d898),
                     ]),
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
    z63_layout = p.get('layout') == 'z63'
    getter, getter2, inner, desc = (p[k] for k in ('getter', 'getter2', 'inner', 'descriptor'))
    for offset, value in enumerate((cmp, 0x54000069, 0xaa1f03e0, 0xd65f03c0)):
        exact(getter + offset*4, value)
    branch(getter+16, inner, False)
    if z63_layout:
        # Z6III inner places `str x30, [sp, #-0x10]!` before the limit check.
        exact(inner, 0xf81f0ffe)
        for offset, value in enumerate((cmp, 0x54000069, 0xaa1f03e0)):
            exact(inner + 4 + offset*4, value)
        exact(inner+16, 0x14000004)
        branch(inner+20, desc, True)
        for offset, value in enumerate((0xb4000040, 0xf9400800, 0xf84107fe, 0xd65f03c0)):
            exact(inner+24+offset*4, value)
        exact(getter2+0x00, 0xa9bf4ffe)  # stp x30, x19, [sp, #-0x10]!
        exact(getter2+0x04, cmp)
        exact(getter2+0x1c, 0x2a0003f3)  # mov w19, w0
        branch(getter2+0x20, p['getter2_check'], True)
        exact(getter2+0x24, 0x36000080)  # tbz w0, #0, +0x10
        exact(getter2+0x2c, 0xa8c14ffe)  # ldp x30, x19, [sp], #0x10
        branch(getter2+0x30, inner, False)
        branch(getter2+0x3c, p['getter2_rom'], False)
        site2_off, site3_off = 0x30, 0x3c
    else:
        for offset, value in enumerate((cmp, 0x54000069, 0xaa1f03e0, 0xd65f03c0)):
            exact(inner + offset*4, value)
        # Verify the second public resource getter's cache-vs-ROM dispatch and tail B to inner.
        exact(getter2+0x00, 0xa9bf7bf3)  # stp x19, x30, [sp, #-0x10]!
        exact(getter2+0x08, 0x7100027f | p['limit'] << 10)  # cmp w19, #limit
        branch(getter2+0x24, p['getter2_check'], True)
        exact(getter2+0x28, 0x36000080)  # tbz w0, #0, +0x10
        exact(getter2+0x30, 0xa8c17bf3)  # ldp x19, x30, [sp], #0x10
        branch(getter2+0x34, inner, False)
        branch(getter2+0x40, p['getter2_rom'], False)
        exact(inner+16, 0xf81f0ffe)  # STR LR,[SP,#-16]!
        branch(inner+20, desc, True)
        for offset, value in enumerate((0xf84107fe, 0xb4000040, 0xf9400800, 0xd65f03c0)):
            exact(inner+24+offset*4, value)
        site2_off, site3_off = 0x34, 0x40
    exact(desc, cmp)
    exact(desc+4, 0x54000168)
    desc_lanes = ((8, 16, 20, 24), {12: 0x52800609}) if z63_layout else ((8, 12, 16, 24), {20: 0x321c07e9})
    for lane, offset in enumerate(desc_lanes[0]):
        value = (p['table'] >> (16*lane)) & 65535
        exact(desc+offset, (0xd2800000 if lane == 0 else 0xf2800000) |
              lane << 21 | value << 5 | 8)
    for offset, value in {**desc_lanes[1], 28:0x9ba92008,32:0xb9400109,
                          36:0x6b00013f,40:0x9a9f0100,44:0xd65f03c0,
                          48:0xaa1f03e0,52:0xd65f03c0}.items():
        exact(desc+offset, value)
    # Verify the data flow, not just the final stores: the helper writes the
    # resource size at +16 and selected bank size at +20 of its local result.
    # The wrapper splits that 64-bit pair to output +20 and +24. Its padding
    # at +28 is untouched. Bank selection can choose the alternate ROM bank.
    describe=p['describe']
    helper=p['describe_inner']
    if z63_layout:
        exact(describe+12, cmp)
        branch(describe+28, desc, True)
        branch(describe+52, helper, True)
        for offset,value in {20:0xaa0103f3,36:0xf9400408,48:0xb9001268,
                             60:0x3dc007e0,68:0xf94013e9,72:0x3d8003e0,
                             76:0xf94007e8,80:0xd360fd2a,84:0xf9000668,
                             88:0xf94003e8,92:0x2902aa69,96:0xf9000268}.items():
            exact(describe+offset,value)
        exact(helper+24,0x7100029f | p['limit'] << 10)
        branch(helper+48,desc,True)
        branch(helper+76,p['group'],True)
        branch(helper+164,p['bank_select'],True)
        for offset,value in {16:0x2a0003f4,44:0xaa0103f3,72:0xb94026a0,
                             88:0xaa0003f4,92:0xaa1403f6,
                             96:0xf9000268,100:0xb9401aa0,104:0xb9001260,
                             108:0xf8408ec8,112:0xb4000208,168:0x37f80040,
                             172:0x35000040,176:0xaa1403f6,180:0xf94002c8,
                             188:0xf9000668,192:0xb9401288,196:0xb9001668}.items():
            exact(helper+offset,value)
    else:
        branch(describe+32, desc, True)
        branch(describe+56,helper,True)
        exact(describe+20,0x7100029f | p['limit'] << 10)
        for offset,value in {12:0xaa0103f3,40:0xf9400408,52:0xb9001268,
                             64:0x3dc007e0,72:0xf94013e9,76:0x3d8003e0,
                             80:0xf94007e8,84:0xd360fd2a,88:0xf9000668,
                             92:0xf94003e8,96:0x2902aa69,100:0xf9000268}.items():
            exact(describe+offset,value)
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
    # Verify the common synchronous DMA copier's public ABI and completion
    # chain independently; destination=x0, source=x1, count=w2, zero=success.
    from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
    decode=Cs(CS_ARCH_ARM64,CS_MODE_ARM)
    def instruction(pc,expected):
        decoded=list(decode.disasm_lite(data[pc-BASE:pc-BASE+4],pc))
        if len(decoded)!=1 or decoded[0][2:]!=expected:
            raise ValueError(f'original NOR copier ABI differs at {pc:#x}')
    copy=p['copy'];submit=p['copy_submit'];wait=p['copy_wait'];xlate=p['copy_xlate']
    if z63_layout:
        instruction(copy,('sub','sp, sp, #0x90'))
        for offset,expected in {0x14:('mov','x9, #0x40000000'),0x18:('mov','w19, w2'),
                                0x1c:('mov','x20, x1'),0x20:('mov','x21, x0'),
                                0x24:('movk','x8, #0xfff7, lsl #32'),0x28:('movk','x9, #8, lsl #32'),
                                0x38:('mov','x11, #0xa00000000'),0x284:('mov','w19, #3'),
                                0x288:('mov','w0, w19'),0x29c:('ret','')}.items():
            instruction(copy+offset,expected)
        branch(copy+0x254,submit,True)
        for offset,expected in {0x00:('str','x30, [sp, #-0x40]!'),0x10:('mov','w8, w3'),
                                0x14:('mov','x23, x2'),0x1c:('mov','x22, x1'),
                                0x28:('mov','x20, x4'),0x2c:('mov','w21, w3'),
                                0x30:('mov','w19, w0'),0x9c:('stp','w23, w0, [x20, #4]'),
                                0xa0:('str','w9, [x20]'),0xec:('mov','w19, #3'),
                                0x104:('ret','')}.items():
            instruction(submit+offset,expected)
        for off in (0x38, 0x4c, 0x64, 0x78):
            branch(submit+off,xlate,True)
        branch(submit+0xd4,wait,True)
        branch(wait+0x64,p['copy_event_wait'],True)
        instruction(wait+0x68,('ldr','d0, [x21, #0x10]'))
        instruction(wait+0x74,('cmp','w8, #8'))
        instruction(wait+0x7c,('cset','w0, ne'))
        copy_len = 0x2a0
    else:
        instruction(copy,('sub','sp, sp, #0xa0'))
        for offset,expected in {20:('mov','w19, w2'),24:('mov','x20, x1'),28:('mov','x21, x0'),
                                0x30:('mov','x23, #0x40000000'),0x38:('mov','x24, #0xa00000000'),
                                0x3c:('movk','x23, #8, lsl #32'),
                                0x284:('mov','w19, #3'),0x288:('mov','w0, w19'),0x2a0:('ret','')}.items():
            instruction(copy+offset,expected)
        branch(copy+0x254,submit,True)
        # Verify unified synchronous DMA copy_submit(channel, dst, src, bytes, desc) ABI.
        for offset,expected in {0x00:('str','x24, [sp, #-0x40]!'),0x10:('mov','w21, w3'),
                                0x1c:('mov','x23, x2'),0x24:('mov','x22, x1'),
                                0x30:('mov','x20, x4'),0x34:('mov','w19, w0'),
                                0xa0:('str','w0, [x20, #8]'),0xa4:('stp','w9, w23, [x20]'),
                                0xec:('mov','w19, #3'),0x104:('ret','')}.items():
            instruction(submit+offset,expected)
        for off in (0x38, 0x4c, 0x64, 0x78):
            branch(submit+off,xlate,True)
        branch(submit+0xd4,wait,True)
        branch(wait+0x64,p['copy_event_wait'],True)
        instruction(wait+0x68,('ldr','d0, [x21, #0x10]'))
        instruction(wait+0x70,('cmp','w8, #8'))
        instruction(wait+0x78,('cset','w0, ne'))
        copy_len = 0x2a4
    # Verify early-boot latched CMOS sensor resource pointer slots so global
    # SNOR_USER overrides atomically update already-latched BSS pointers too.
    latched_slots=[]
    for rid,call_pc,set_pc,set_link,thunk,setter,slot in p['latched']:
        instruction(call_pc, ('mov', f'w0, #{rid:#x}'))
        branch(call_pc+4, getter2, True)
        branch(set_pc, thunk, set_link)
        branch(thunk, setter, False)
        for lane in range(4):
            val=(slot >> (16*lane)) & 65535
            exact(setter+lane*4, (0xd2800000 if lane==0 else 0xf2800000) | (lane << 21) | (val << 5) | 8)
        exact(setter+16, 0xf9000100)  # str x0, [x8]
        exact(setter+20, 0xd65f03c0)  # ret
        latched_slots.append(dict(resource=rid, slot=slot))
    for rid,call_pc,call_bl,mov_pc,slot in p.get('direct_latched', ()):
        instruction(call_pc, ('mov', f'w0, #{rid:#x}'))
        branch(call_bl, getter2, True)
        # Verify the preceding primary-path mov/movk x20 sequence loads the exact slot.
        for lane in range(4):
            val=(slot >> (16*lane)) & 65535
            exact(mov_pc+lane*4, (0xd2800000 if lane==0 else 0xf2800000) | (lane << 21) | (val << 5) | 20)
        exact(mov_pc+16, 0xf9000280)  # str x0, [x20]
        exact(call_bl+4, 0xf9000280)  # str x0, [x20]
        latched_slots.append(dict(resource=rid, slot=slot))
    # Only direct BL callers can be selected. Tail wrappers would retain the
    # caller's LR and need a separate scope proof; do not treat them as BLs.
    callers=[];copy_callers=[]
    # Scan to the code/data boundary
    # determined by the initialized-data source (not the full embedded data).
    code_end=struct.unpack_from('<Q',data,0x8148)[0]
    if not getter-BASE < code_end <= len(data):raise ValueError('original data boundary differs')
    for offset in range(0, code_end & ~3, 4):
        word_value=struct.unpack_from('<I',data,offset)[0]
        if word_value >> 26 != 0x25:continue
        delta=word_value & 0x3ffffff
        if delta & 0x2000000:delta-=0x4000000
        pc=BASE+offset
        if pc+delta*4 in (getter,getter2):callers.append(pc+4)
        if pc+delta*4==copy:copy_callers.append(pc+4)
    if not callers:raise ValueError('no original resource pointer consumers')
    # Independently verify the uncached DDR alias window [0x840000000, 0x8c0000000)
    # checked by stock NOR copy(): mov #-0x40000001; movk #0xfff7, lsl #32 and
    # mov #0x40000000; movk #8, lsl #32.
    copy_head = struct.unpack_from('<20I', data, copy - BASE)
    base_lo = {w & 0x1F for w in copy_head if (w & 0xFFFFFFE0) == 0xD2A80000}   # mov x*, #0x40000000
    base_hi = {w & 0x1F for w in copy_head if (w & 0xFFFFFFE0) == 0xF2C00100}   # movk x*, #8, lsl #32
    neg_lo = {w & 0x1F for w in copy_head if (w & 0xFFFFFFE0) == 0x92A80000}    # mov x*, #-0x40000001
    neg_hi = {w & 0x1F for w in copy_head if (w & 0xFFFFFFE0) == 0xF2DFFEE0}    # movk x*, #0xfff7, lsl #32
    if not ((base_lo & base_hi) and (neg_lo & neg_hi)):
        raise ValueError(f'{target} NOR copy uncached DDR window check (0x840000000) differs')
    from platform_profiles import PROFILES as PLATFORM_PROFILES
    ddr_min, ddr_max = PLATFORM_PROFILES.get(target, {}).get('ddr_range', (0xa00000000, 0xa40000000))
    return dict(schema='fenestra.nor-resource/v1', **{k:v for k,v in p.items() if k not in ('latched','direct_latched','layout')},
                latched_slots=latched_slots,
                site=getter+16,
                before=data[getter+16-BASE:getter+20-BASE].hex(),
                site2=getter2+site2_off,
                before2=data[getter2+site2_off-BASE:getter2+site2_off+4-BASE].hex(),
                site3=getter2+site3_off,
                before3=data[getter2+site3_off-BASE:getter2+site3_off+4-BASE].hex(),
                callers=callers,
                copy_before=data[copy-BASE:copy-BASE+4].hex(),
                copy_submit_before=data[submit-BASE:submit-BASE+4].hex(),
                copy_callers=copy_callers,
                copy_sha256=hashlib.sha256(data[copy-BASE:copy-BASE+copy_len]).hexdigest(),
                copy_submit_sha256=hashlib.sha256(data[submit-BASE:submit-BASE+0x108]).hexdigest(),
                copy_ram=[ddr_min, ddr_max],
                copy_alt_ram=[0x840000000, 0x8c0000000],
                reader_sha256=hashlib.sha256(data[inner-BASE:inner-BASE+40]).hexdigest(),
                descriptor_sha256=hashlib.sha256(data[describe-BASE:describe-BASE+128]).hexdigest(),
                descriptor_helper_sha256=hashlib.sha256(data[helper-BASE:helper-BASE+236]).hexdigest(),
                consumer_persistence_classified=False)
