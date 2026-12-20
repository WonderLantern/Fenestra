"""Automated structural and instruction-signature profile locator for EXPEED 7 MAIN images.

Scans an uncompressed Nikon EXPEED 7 application image (starting at SOLID
0x40160000) using architecture-level structural invariants rather than firmware
hashes, producing a machine-readable porting template and optional exact
verification against an existing target profile.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

from inspect_nor_layout import decode_layout
from platform_profiles import BASE, PROFILES, boot_filename, firmware_tag

RX_RESERVATION_START = 0x401a0000
RX_RESERVATION_END = 0x40200000

SYSC_EVENT_NAMES = {
    'eSyscCommandId_Create2nd': 'EVT_CREATE_2ND',
    'eSyscCommandId_Initialize2nd': 'EVT_INIT_2ND',
    'eSyscCommandId_BSShutdown': 'EVT_BS_SHUTDOWN',
    'eSyscCommandId_BSShutdownCancel': 'EVT_SHUTDOWN_CANCEL',
    'eSyscCommandId_BSShutdownSyncHook': 'EVT_BS_SHUTDOWN_SYNC',
    'eSyscCommandId_AllAppReadySyncHook': 'EVT_ALL_APP_READY',
    'eSyscCommandId_AppFirstStartCompleteSyncHook': 'EVT_APP_READY_SYNC',
    'eSyscCommandId_AppFirstStartComplete': 'EVT_APP_READY',
    'eSyscCommandId_CardMountComplete': 'EVT_CARD_MOUNT',
}


def _find_4aligned(data: bytes, needle: bytes) -> list[int]:
    hits: list[int] = []
    pos = data.find(needle)
    while pos != -1:
        if (pos & 3) == 0:
            hits.append(pos)
        pos = data.find(needle, pos + 1)
    return hits


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from('<I', data, off)[0]


def _decode_branch(pc: int, word: int, *, link: bool | None = None) -> int | None:
    top = word >> 26
    if link is True and top != 0x25:
        return None
    if link is False and top != 0x05:
        return None
    if link is None and top not in (0x05, 0x25):
        return None
    disp = word & 0x03ffffff
    if disp & (1 << 25):
        disp -= 1 << 26
    return pc + disp * 4


def _decode_mov64(words: list[int], reg: int) -> int | None:
    acc = 0
    seen_movz = False
    for w in words:
        if (w & 0x1f) != reg:
            continue
        op = w & 0xff800000
        shift = ((w >> 21) & 3) * 16
        imm = (w >> 5) & 0xffff
        if op == 0xd2800000:
            acc = imm << shift
            seen_movz = True
        elif op == 0xf2800000 and seen_movz:
            acc = (acc & ~(0xffff << shift)) | (imm << shift)
    return acc if seen_movz else None


def _read_cstring(data: bytes, va: int, base: int, limit: int = 128) -> str | None:
    off = va - base
    if off < 0 or off >= len(data):
        return None
    end = data.find(b'\x00', off, min(len(data), off + limit))
    if end == -1:
        return None
    raw = data[off:end]
    if not raw or any(b < 0x20 or b > 0x7e for b in raw):
        return None
    return raw.decode('ascii')


def locate_nor_layout(data: bytes, base: int = BASE) -> dict:
    needle = struct.pack('<2Q', 0x40000000, 0x160000)
    matches = []
    pos = data.find(needle)
    while pos != -1:
        if (pos & 7) == 0:
            try:
                rows = decode_layout(data, pos, base)
                matches.append((pos, rows))
            except ValueError:
                pass
        pos = data.find(needle, pos + 8)
    if len(matches) != 1:
        raise ValueError(f'expected unique NOR layout table, found {len(matches)}')
    off, rows = matches[0]
    return dict(nor_layout_offset=off, partitions=rows)


def _is_sp_stp_prologue(word: int) -> bool:
    return (
        (word & 0xffc003e0) == 0xa98003e0
        and (word & 0x00200000) != 0
        and (word & 0x1f) != 31
        and ((word >> 10) & 0x1f) != 31
    )


def _locate_sysc_dispatch_via_table(data: bytes, base: int) -> tuple[int, int, int]:
    str_off = data.find(b'eSyscCommandId_Create2nd\x00')
    if str_off < 0:
        raise ValueError('expected eSyscCommandId_Create2nd string')
    str_va = base + str_off
    needle = struct.pack('<Q', str_va)
    tables: set[int] = set()
    pos = data.find(needle)
    while pos != -1:
        if (pos & 7) == 0 and pos >= 8:
            rec_off = pos - 8
            ev_id = _u32(data, rec_off)
            if ev_id < 0x100:
                t_off = rec_off
                while t_off >= 0x58:
                    prev_name = _read_cstring(data, struct.unpack_from('<Q', data, t_off - 0x58 + 8)[0], base)
                    if not prev_name or not prev_name.startswith('eSyscCommandId_'):
                        break
                    t_off -= 0x58
                tables.add(base + t_off)
        pos = data.find(needle, pos + 8)
    if len(tables) != 1:
        raise ValueError(f'expected unique Sysc event table, found {len(tables)}')
    table_va = next(iter(tables))
    low16 = table_va & 0xffff
    mid16 = (table_va >> 16) & 0xffff
    # Find mov w<r>, #0x58 (0x52800b00..0x52800b1e) referencing table_va after ldrsw [x?, #0x20] + cmp #max_id.
    candidates: list[tuple[int, int]] = []
    pos = data.find(b'\x0b\x80\x52')
    while pos != -1:
        scan = pos - 1
        if scan >= 0x38 and (scan & 3) == 0 and scan + 0x40 <= len(data):
            w = _u32(data, scan)
            if (w & 0xffffffe0) == 0x52800b00:
                win = list(struct.unpack_from('<20I', data, scan - 0x10))
                has_table = False
                for reg in range(31):
                    if any((x & 0xffe0001f) == (0x52800000 | reg) or (x & 0xffe0001f) == (0xd2800000 | reg) for x in win):
                        if _decode_mov64(win, reg) == table_va:
                            has_table = True
                            break
                if not has_table and table_va < (1 << 32):
                    for reg in range(31):
                        lo = any((x & 0x7fffffe0) == (0x52800000 | (low16 << 5)) and (x & 0x1f) == reg for x in win)
                        hi = any((x & 0x7fffffe0) == (0x72a00000 | (mid16 << 5)) and (x & 0x1f) == reg for x in win)
                        if lo and hi:
                            has_table = True
                            break
                if has_table:
                    ldr_off = None
                    max_id = None
                    for back in range(4, 0x34, 4):
                        bw = _u32(data, scan - back)
                        if max_id is None and (bw & 0xffc0001f) == 0x7100001f:
                            max_id = (bw >> 10) & 0xfff
                        if (bw & 0xfffffc00) == 0xb9802000:
                            ldr_off = scan - back
                            break
                    if ldr_off is not None and max_id is not None and max_id >= len(SYSC_EVENT_NAMES):
                        for back in range(4, 0x34, 4):
                            p_off = ldr_off - back
                            if p_off >= 0 and _is_sp_stp_prologue(_u32(data, p_off)):
                                candidates.append((p_off, max_id))
                                break
        pos = data.find(b'\x0b\x80\x52', pos + 1)
    if len(candidates) != 1:
        raise ValueError(f'expected unique system_dispatch via Sysc table, found {len(candidates)}')
    p_off, max_id = candidates[0]
    return base + p_off, table_va, max_id


def locate_sysc_dispatch(data: bytes, base: int = BASE) -> dict:
    sig = struct.pack(
        '<7I',
        0xa9bc63f9,  # stp x25, x24, [sp, #-0x40]!
        0xa9015bf7,  # stp x23, x22, [sp, #0x10]
        0xa90253f5,  # stp x21, x20, [sp, #0x20]
        0xa9037bf3,  # stp x19, x30, [sp, #0x30]
        0xaa0003f3,  # mov x19, x0
        0x2a0103f4,  # mov w20, w1
        0xb9802268,  # ldrsw x8, [x19, #0x20]
    )
    hits = _find_4aligned(data, sig)
    if len(hits) == 1:
        off = hits[0]
        pc = base + off
        cmp_w = _u32(data, off + 0x1c)
        stride_w = _u32(data, off + 0x24)
        if (cmp_w & 0xffc003ff) != 0x7100011f or stride_w != 0x52800b09:
            raise ValueError('system_dispatch table bound/stride encoding differs')
        max_id = (cmp_w >> 10) & 0xfff
        words = list(struct.unpack_from('<8I', data, off + 0x24))
        table_va = _decode_mov64(words, 21)
        if table_va is None:
            raise ValueError('unable to decode Sysc table base x21')
    elif len(hits) == 0:
        pc, table_va, max_id = _locate_sysc_dispatch_via_table(data, base)
    else:
        raise ValueError(f'expected unique system_dispatch prologue, found {len(hits)}')
    events: dict[str, int] = {}
    all_events: list[dict] = []
    for idx in range(max_id + 1):
        rec_off = (table_va - base) + idx * 0x58
        if rec_off < 0 or rec_off + 0x18 > len(data):
            break
        ev_id = _u32(data, rec_off)
        name_va = struct.unpack_from('<Q', data, rec_off + 8)[0]
        name = _read_cstring(data, name_va, base)
        if name and name.startswith('eSyscCommandId_'):
            all_events.append(dict(id=ev_id, name=name))
            if name in SYSC_EVENT_NAMES:
                events[SYSC_EVENT_NAMES[name]] = ev_id
    missing = sorted(set(SYSC_EVENT_NAMES.values()) - set(events))
    if missing:
        raise ValueError('missing required Sysc events: ' + ', '.join(missing))
    return dict(
        system_dispatch=pc,
        table_address=table_va,
        max_event_id=max_id,
        port_events=events,
        named_count=len(all_events),
    )


def locate_native_pages(data: bytes) -> dict:
    # Page 1 is always kind 2 -> first u32 == (1 << 16) | 2 == 0x00010002,
    # followed 96 bytes later by Page 2 ((2 << 16) | kind in {2, 3, 5}).
    needle = struct.pack('<I', 0x00010002)
    candidates = []
    pos = data.find(needle)
    while pos != -1:
        if (pos & 7) == 0 and pos + 96 * 16 <= len(data):
            w2 = _u32(data, pos + 96)
            if (w2 >> 16) == 2 and (w2 & 0xffff) in (2, 3, 5):
                # Walk consecutive 96-byte page descriptors until invalid record.
                kinds: dict[int, int] = {}
                gaps: list[int] = []
                page = 1
                last_valid_page = 0
                cur = pos
                while cur + 96 <= len(data) and page < 0x7000:
                    ident = _u32(data, cur)
                    if ident == 0:
                        # Allow bounded internal zero gaps only if followed by matching page IDs.
                        gaps.append(page)
                    else:
                        k = ident & 0xffff
                        if (ident >> 16) != page or k not in (2, 3, 5):
                            break
                        kinds[k] = kinds.get(k, 0) + 1
                        last_valid_page = page
                    page += 1
                    cur += 96
                if last_valid_page >= 8:
                    # Trim any trailing zero slots beyond last_valid_page.
                    stop = last_valid_page + 1
                    valid_gaps = [g for g in gaps if g < stop]
                    kinds[0] = len(valid_gaps)
                    if not kinds[0]:
                        del kinds[0]
                    candidates.append(dict(first=pos, stop=stop, kinds=kinds, gaps=valid_gaps))
        pos = data.find(needle, pos + 4)
    if len(candidates) != 1:
        raise ValueError(f'expected unique native page descriptor array, found {len(candidates)}')
    return candidates[0]


def locate_card_filesystem(data: bytes, base: int = BASE) -> dict:
    # Range-based FCB allocation loop tail (SL-33): cmp x<n>, #imm (16..128); b.lo/b.ne -0x18.
    err_sig = struct.pack('<2I', 0x52812035, 0x72b00015)  # mov w21, #0x80000901
    err_offs = [off for off in _find_4aligned(data, err_sig) if off >= 0x48]
    loop_candidates: list[tuple[int, int]] = []
    for branch_word in (0x54ffff43, 0x54ffff41):  # b.lo -0x18, b.ne -0x18
        for br_off in _find_4aligned(data, struct.pack('<I', branch_word)):
            if br_off < 4:
                continue
            cmp_w = _u32(data, br_off - 4)
            # 64-bit CMP Xn, #imm12 (sh=0): top bits 0xffc0001f == 0xf100001f
            if (cmp_w & 0xffc0001f) == 0xf100001f:
                imm = (cmp_w >> 10) & 0xfff
                if 16 <= imm <= 128:
                    loop_candidates.append((br_off - 4, imm))
    matched_loops = []
    for loop_off, fcb_count in loop_candidates:
        loop_va = base + loop_off
        matched = []
        for off in err_offs:
            if _decode_branch(base + off - 0x28, _u32(data, off - 0x28), link=True) != loop_va - 0x50:
                continue
            probe_va = base + off - 0x48
            d_idx = _decode_branch(probe_va, _u32(data, off - 0x48), link=True)
            d_stat = _decode_branch(probe_va + 16, _u32(data, off - 0x38), link=True)
            if d_idx is not None and d_stat is not None and d_idx != d_stat:
                matched.append((base + off, probe_va, d_idx, d_stat))
        if matched and len({(m[2], m[3]) for m in matched}) == 1:
            matched_loops.append((loop_va, fcb_count, matched[0]))
    if len(matched_loops) != 1:
        raise ValueError(f'expected unique FCB allocation loop (16..128 streams), found {len(matched_loops)}')
    loop_va, fcb_count, (err_va, probe_va, drive_index, drive_status) = matched_loops[0]
    return dict(
        fcb_loop=loop_va,
        fcb_count=fcb_count,
        fcb_error=err_va,
        drive_probe=probe_va,
        drive_index=drive_index,
        drive_status=drive_status,
    )


def locate_nor_resource(data: bytes, base: int = BASE) -> dict:
    # 1. Resource describe tail: ldp w9, w10, [x19, #0x14]; str x8, [x19]
    desc_tail = struct.pack('<4I', 0xf9000668, 0xf94003e8, 0x2902aa69, 0xf9000268)
    hits = _find_4aligned(data, desc_tail)
    if len(hits) != 1 or hits[0] < 88:
        raise ValueError(f'expected unique NOR resource describe function, found {len(hits)}')
    # Layout A (ZR/Z9): tail at +0x58, cmp w20 at +0x14, desc_fn at +0x20, desc_inner at +0x38.
    # Layout B (Z6III): tail at +0x54, cmp w0  at +0x0c, desc_fn at +0x1c, desc_inner at +0x34.
    describe_off = None
    limit = None
    descriptor_fn = None
    describe_inner = None
    for tail_rel, cmp_rel, desc_rel, inner_rel, cmp_mask in (
        (0x58, 0x14, 0x20, 0x38, 0x7100029f),
        (0x54, 0x0c, 0x1c, 0x34, 0x7100001f),
    ):
        cand_off = hits[0] - tail_rel
        cmp_w = _u32(data, cand_off + cmp_rel)
        if (cmp_w & 0xffc003ff) != cmp_mask:
            continue
        d_fn = _decode_branch(base + cand_off + desc_rel, _u32(data, cand_off + desc_rel), link=True)
        d_in = _decode_branch(base + cand_off + inner_rel, _u32(data, cand_off + inner_rel), link=True)
        if d_fn is not None and d_in is not None:
            describe_off = cand_off
            limit = (cmp_w >> 10) & 0xfff
            descriptor_fn = d_fn
            describe_inner = d_in
            break
    if describe_off is None or limit is None or descriptor_fn is None or describe_inner is None:
        raise ValueError('NOR resource describe limit check or helper branches differ')
    describe_va = base + describe_off
    desc_words = list(struct.unpack_from('<8I', data, descriptor_fn - base))
    table_va = _decode_mov64(desc_words[2:], 8)
    # 2. Resource getter right after describe: cmp w0, #limit; b.ls +12; mov x0, xzr; ret; b inner
    getter_sig = struct.pack('<4I', 0x7100001f | (limit << 10), 0x54000069, 0xaa1f03e0, 0xd65f03c0)
    g_hits = [
        off for off in _find_4aligned(data, getter_sig)
        if off + 20 <= len(data) and (_u32(data, off + 16) >> 26) == 0x05
    ]
    if len(g_hits) != 1:
        raise ValueError(f'expected unique NOR resource getter, found {len(g_hits)}')
    getter_off = g_hits[0]
    getter_va = base + getter_off
    inner_va = _decode_branch(getter_va + 16, _u32(data, getter_off + 16), link=False)
    getter2_va = getter_va + 20
    # 3. Common synchronous DMA copier body (ZR/Z9 exact prologue signature, or
    #    Z6III/newer compiler variant via xlate+submit+wait structural pattern).
    copy_sig = bytes.fromhex(
        'f303022af40301aaf50300aa02098052e0430091e1031f2a'
        '1600a8921700a8d2f6fedff25801c0d21701c0f2'
    )
    c_hits = _find_4aligned(data, copy_sig)
    if len(c_hits) == 1 and c_hits[0] >= 0x14:
        copy_off = c_hits[0] - 0x14
        copy_va = base + copy_off
        copy_submit = _decode_branch(copy_va + 0x254, _u32(data, copy_off + 0x254), link=True)
        if copy_submit is None:
            raise ValueError('NOR DMA copy_submit branch differs')
        sub_off = copy_submit - base
        copy_xlate = _decode_branch(copy_submit + 0x38, _u32(data, sub_off + 0x38), link=True)
        copy_wait = _decode_branch(copy_submit + 0xd4, _u32(data, sub_off + 0xd4), link=True)
        if copy_xlate is None or copy_wait is None:
            raise ValueError('NOR DMA copy_xlate/copy_wait branches differ')
    else:
        # Alternate compiler layout (e.g. Z6III C2.01): locate copy_xlate via
        # `tst x2, #0xf00000000; str wzr, [sp, #0xc]`, then its unique caller
        # copy_submit (4x bl copy_xlate + bl copy_wait), and copy entry above it.
        xlate_pat = struct.pack('<2I', 0xf2600c5f, 0xb9000fff)
        x_matches = []
        for xoff in _find_4aligned(data, xlate_pat):
            if xoff < 8:
                continue
            if _u32(data, xoff - 4) == 0xf81f0ffe:  # str x30, [sp, #-0x10]!
                x_matches.append(base + xoff - 4)
        sub_cands = []
        for xva in x_matches:
            for soff in range(max(0, xva - base - 0x1000), xva - base, 4):
                if _decode_branch(base + soff, _u32(data, soff), link=True) == xva:
                    # Check 4 calls within +0x44 window (0x38, +0x4c, +0x64, +0x78)
                    if (_decode_branch(base + soff + 0x14, _u32(data, soff + 0x14), link=True) == xva and
                        _decode_branch(base + soff + 0x2c, _u32(data, soff + 0x2c), link=True) == xva and
                        _decode_branch(base + soff + 0x40, _u32(data, soff + 0x40), link=True) == xva):
                        sub_va = base + soff - 0x38
                        wait_va = _decode_branch(sub_va + 0xd4, _u32(data, sub_va - base + 0xd4), link=True)
                        if wait_va is not None:
                            sub_cands.append((sub_va, xva, wait_va))
        if len(sub_cands) != 1:
            raise ValueError(f'expected unique NOR DMA copy function, found {len(c_hits)} exact / {len(sub_cands)} structural')
        copy_submit, copy_xlate, copy_wait = sub_cands[0]
        # Scan backward before copy_submit for `sub sp, sp, #0x90` whose +0x254 calls copy_submit.
        copy_va = None
        for coff in range(max(0, copy_submit - base - 0x800), copy_submit - base, 4):
            if (_u32(data, coff) == 0xd10243ff and
                _decode_branch(base + coff + 0x254, _u32(data, coff + 0x254), link=True) == copy_submit):
                copy_va = base + coff
                break
        if copy_va is None:
            raise ValueError('NOR DMA copy entry calling copy_submit not found before copy_submit')
    return dict(
        limit=limit,
        table=table_va,
        describe=describe_va,
        describe_inner=describe_inner,
        descriptor=descriptor_fn,
        getter=getter_va,
        getter2=getter2_va,
        inner=inner_va,
        copy=copy_va,
        copy_submit=copy_submit,
        copy_xlate=copy_xlate,
        copy_wait=copy_wait,
    )


def locate_rtos_and_menu_globals(data: bytes, base: int = BASE) -> dict:
    # 1. rtos.mmu.map body:
    #    Layout A (ZR/Z9): ctx in x10, B context.map at +0x34, unmap +0x38, protect -0x5c.
    #    Layout B (Z6III): ctx in x9,  B context.map at +0x30, unmap +0x34, protect -0x5c.
    mmu_matches: list[tuple[int, int, int, int, int]] = []
    mmu_sig_a = struct.pack('<5I', 0xaa0203e8, 0xaa0103e9, 0xf2e0000a, 0x531e7865, 0x12017464)
    for off in (o - 0x0c for o in _find_4aligned(data, mmu_sig_a) if o >= 0x0c):
        words = list(struct.unpack_from('<8I', data, off))
        ctx = _decode_mov64(words, 10)
        target = _decode_branch(base + off + 0x34, _u32(data, off + 0x34), link=False)
        if ctx is not None and target is not None:
            mmu_matches.append((off, ctx, target, 0x38, -0x5c))
    if not mmu_matches:
        mmu_sig_b = struct.pack('<2I', 0x12017464, 0x531e7865)
        for off in (o - 0x1c for o in _find_4aligned(data, mmu_sig_b) if o >= 0x1c):
            words = list(struct.unpack_from('<8I', data, off))
            ctx = _decode_mov64(words, 9)
            target = _decode_branch(base + off + 0x30, _u32(data, off + 0x30), link=False)
            if ctx is not None and target is not None:
                mmu_matches.append((off, ctx, target, 0x34, -0x5c))
    if len(mmu_matches) != 1:
        raise ValueError(f'expected unique rtos.mmu.map and rtos.mmu.context, found {len(mmu_matches)}')
    mmu_map_off, mmu_ctx_va, mmu_context_map, unmap_delta, protect_delta = mmu_matches[0]

    # 2. rtos.memory.allocate (Layout A ZR/Z9, Layout B Z6III with stp x30,x19 & x8/x9 swapped)
    alloc_sig_a = struct.pack('<6I', 0x2a0103e9, 0xf2e00008, 0xd37be929, 0x2a0003e1, 0xf8696908, 0xaa0803e0)
    a_hits = [off - 0x10 for off in _find_4aligned(data, alloc_sig_a) if off >= 0x10 and _u32(data, off - 0x10) == 0xa9bf7bf3]
    if not a_hits:
        alloc_sig_b = struct.pack('<5I', 0x2a0003e1, 0xf2e00008, 0xf8696908, 0xaa0803e0, 0x00000000)[:-4]
        a_hits = [
            off - 0x18 for off in _find_4aligned(data, alloc_sig_b)
            if off >= 0x18 and _u32(data, off - 0x18) == 0xa9bf4ffe and _u32(data, off - 0x08) == 0xd37be929
        ]
    if len(a_hits) != 1:
        raise ValueError(f'expected unique rtos.memory.allocate, found {len(a_hits)}')
    alloc_va = base + a_hits[0]
    release_va = alloc_va + 0x40
    is_irq_va = _decode_branch(alloc_va + 0x30, _u32(data, a_hits[0] + 0x30), link=True)

    # 3. rtos.task.delay & current_task
    delay_sig_a = bytes.fromhex('f75bbda9f55301a9f37b02a928423bd5f303002a087d4092090179b2')
    delay_sig_b = bytes.fromhex('fe5fbda9f65701a9f44f02a928423bd5087d4092090179b229421bd589d038d5295140b928421bd5')
    d_hits = _find_4aligned(data, delay_sig_a) or [
        off for off in _find_4aligned(data, delay_sig_b)
        if off + 56 <= len(data) and _u32(data, off + 52) == 0x12801015
    ]
    if len(d_hits) != 1:
        raise ValueError(f'expected unique rtos.task.delay, found {len(d_hits)}')
    task_delay_va = base + d_hits[0]

    cur_task_sig = bytes.fromhex('8ad038d54a0140f94a0940f9')
    ct_hits = _find_4aligned(data, cur_task_sig)
    if len(ct_hits) != 1:
        raise ValueError(f'expected unique current_task accessor, found {len(ct_hits)}')
    current_task_va = base + ct_hits[0]

    # 4. camera.menu.page.get
    page_tail_a = struct.pack('<5I', 0x12003c29, 0x321b07ea, 0xf8605908, 0x9baa2120, 0xd65f03c0)
    p_hits = [
        off - 0x18 for off in _find_4aligned(data, page_tail_a)
        if off >= 0x18 and struct.unpack_from('<2I', data, off - 0x18) == (0x7100181f, 0x54000148)
    ]
    if not p_hits:
        page_tail_b = struct.pack('<3I', 0xf8605908, 0x9b0a2120, 0xd65f03c0)
        p_hits = [
            off - 0x20 for off in _find_4aligned(data, page_tail_b)
            if off >= 0x20 and struct.unpack_from('<2I', data, off - 0x20) == (0x7100181f, 0x54000148)
            and _u32(data, off - 0x14) == 0x92403c29 and _u32(data, off - 0x0c) == 0x52800c0a
        ]
    if len(p_hits) != 1:
        raise ValueError(f'expected unique camera.menu.page.get, found {len(p_hits)}')
    page_get_va = base + p_hits[0]
    page_roots_va = _decode_mov64(list(struct.unpack_from('<7I', data, p_hits[0] + 8)), 8)

    # 5. camera.menu.text.get
    text_mid_a = struct.pack('<4I', 0xf2c00149, 0xf2c00148, 0xf2e00009, 0xf2e00008)
    t_hits = [
        off - 0x10 for off in _find_4aligned(data, text_mid_a)
        if off >= 0x10 and off + 0x28 <= len(data)
        and _u32(data, off + 0x14) == 0xf9400129 and _u32(data, off + 0x1c) == 0xb9400108
    ]
    text_layout_b = False
    if not t_hits:
        text_mid_b = struct.pack('<4I', 0xf2c00148, 0xf2c00149, 0xf2e00008, 0xf2e00009)
        t_hits = [
            off - 0x10 for off in _find_4aligned(data, text_mid_b)
            if off >= 0x10 and off + 0x38 <= len(data)
            and _u32(data, off + 0x18) == 0xf9400108 and _u32(data, off + 0x20) == 0xb9400129
            and (lambda w: (o := _decode_mov64(w, 8)) is not None and (p := _decode_mov64(w, 10)) is not None and o - p == 0x10)(
                list(struct.unpack_from('<14I', data, off - 0x10))
            )
        ]
        text_layout_b = bool(t_hits)
    if len(t_hits) != 1:
        raise ValueError(f'expected unique camera.menu.text.get, found {len(t_hits)}')
    t_words = list(struct.unpack_from('<14I', data, t_hits[0]))
    text_get_va = base + t_hits[0]
    if text_layout_b:
        text_offsets_va = _decode_mov64(t_words, 8)
        text_count_va = _decode_mov64(t_words, 9)
        text_pool_va = _decode_mov64(t_words, 10)
    else:
        text_count_va = _decode_mov64(t_words, 8)
        text_offsets_va = _decode_mov64(t_words, 9)
        text_pool_va = _decode_mov64(t_words, 10)
    if None in (text_count_va, text_offsets_va, text_pool_va):
        raise ValueError('failed to decode camera.menu.text.get root addresses')

    return dict(
        mmu_map=base + mmu_map_off,
        mmu_unmap=base + mmu_map_off + unmap_delta,
        mmu_protect=base + mmu_map_off + protect_delta,
        mmu_context_map=mmu_context_map,
        mmu_context=mmu_ctx_va,
        heap_allocate=alloc_va,
        heap_release=release_va,
        context_is_irq=is_irq_va,
        task_delay=task_delay_va,
        current_task=current_task_va,
        menu_page_get=page_get_va,
        menu_text_get=text_get_va,
        page_roots=page_roots_va,
        text_count_addr=text_count_va,
        text_pool_root=text_pool_va,
        font_map_root=text_pool_va + 8,
        text_offsets_root=text_offsets_va,
        text_attr_root=text_offsets_va + 8,
    )


def locate_ui_dispatch_and_fonts(data: bytes, base: int = BASE) -> dict:
    # 1. UI main loops: bl event_group at wait-8, bl wait at wait, mov w2, w0 (0x2a0003e2) at wait+4, bl event_wait at wait+16
    mov_w2_w0 = bytes.fromhex('e203002a')
    ui_candidates: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for off in _find_4aligned(data, mov_w2_w0):
        wait_off = off - 4
        if wait_off < 8 or wait_off + 0x100 > len(data):
            continue
        wait_va = base + wait_off
        ev_grp = _decode_branch(wait_va - 8, _u32(data, wait_off - 8), link=True)
        wait_fn = _decode_branch(wait_va, _u32(data, wait_off), link=True)
        ev_wait = _decode_branch(wait_va + 16, _u32(data, wait_off + 16), link=True)
        if None in (ev_grp, wait_fn, ev_wait):
            continue
        # Scan forward up to 0xd0 bytes for ADD X0, SP, #imm followed by optional zero stores and BL poll
        for delta in range(24, 0xd0, 4):
            p_off = wait_off + delta
            if p_off + 4 > len(data):
                break
            poll_fn = _decode_branch(base + p_off, _u32(data, p_off), link=True)
            if poll_fn is None:
                continue
            # Check preceding stack array setup
            ok = False
            for back in range(4, 40, 4):
                s_off = p_off - back
                if s_off <= wait_off + 16:
                    break
                sw = _u32(data, s_off)
                if (sw & 0xffc003ff) == 0x910003e0:
                    ok = True
                    break
                if (sw & 0xffc003ff) not in (0x390003ff, 0x790003ff, 0xb90003ff, 0xf90003ff, 0x3d8003e0) and (sw & 0xffc07fff) not in (0xa9007fff, 0xad0003e0):
                    break
            if ok:
                key = (wait_fn, ev_grp, ev_wait)
                ui_candidates.setdefault(key, []).append((wait_va, base + p_off, poll_fn))
                break
    # Range-based UI dispatch cluster matching (SL-33: >= 3 loops instead of rigid == 5).
    ui_groups = [
        (key, rows) for key, rows in ui_candidates.items()
        if 3 <= len(rows) <= 16 and len({r[2] for r in rows}) == 1
    ]
    if len(ui_groups) > 1:
        ui_groups.sort(key=lambda item: len(item[1]), reverse=True)
        if len(ui_groups[0][1]) > len(ui_groups[1][1]):
            ui_groups = [ui_groups[0]]
    if len(ui_groups) != 1:
        raise ValueError(f'expected unique UI dispatch cluster (3..16 loops), found {len(ui_groups)}')
    (wait_fn, ev_grp, ev_wait), rows = ui_groups[0]
    poll_fn = rows[0][2]
    loops = [(w, p) for w, p, _ in rows]

    # 2. Paired font mutex requests (SL-33: range 6..32 sites instead of rigid == 9):
    #    preceding movz/movk w<r> builds 0x42xx0032..0x42xx003a, then
    #    bl lock; (orr w0, wzr, #2 | movz w0, #2); ...; same at +20; bl unlock at +28
    font_clusters: dict[tuple[int, int], list[int]] = {}
    for bit2_word in (0x321f03e0, 0x52800040):  # orr w0, wzr, #2 | movz w0, #2
        for off in _find_4aligned(data, struct.pack('<I', bit2_word)):
            enter_off = off - 4
            if enter_off < 48 or enter_off + 32 > len(data):
                continue
            if _u32(data, enter_off + 20) != bit2_word:
                continue
            prev = struct.unpack_from('<12I', data, enter_off - 48)
            # Accept known 0x420d/0x4201 high halves as well as future EXPEED 7 0x42xx classes,
            # in any scratch register (w8 on ZR/Z9, w9 on Z6III).
            hi_regs = {w & 0x1f for w in prev if (w & 0xffffe000) == 0x72a84000}
            if not hi_regs:
                continue
            low_reqs = [
                (w >> 5) & 0xffff
                for w in prev
                if (w & 0xffe00000) == 0x52800000 and (w & 0x1f) in hi_regs
            ]
            if not low_reqs or not (0x32 <= low_reqs[-1] <= 0x3a):
                continue
            enter_va = base + enter_off
            lock_fn = _decode_branch(enter_va, _u32(data, enter_off), link=True)
            unlock_fn = _decode_branch(enter_va + 28, _u32(data, enter_off + 28), link=True)
            if lock_fn is not None and unlock_fn is not None and lock_fn != unlock_fn:
                font_clusters.setdefault((lock_fn, unlock_fn), []).append(enter_va)
    matched_fonts = [(pair, sites) for pair, sites in font_clusters.items() if 6 <= len(sites) <= 32]
    if len(matched_fonts) > 1:
        matched_fonts.sort(key=lambda item: len(item[1]), reverse=True)
        if len(matched_fonts[0][1]) > len(matched_fonts[1][1]):
            matched_fonts = [matched_fonts[0]]
    if len(matched_fonts) != 1:
        raise ValueError(f'expected unique font mutex cluster (6..32 sites), found {len(matched_fonts)}')
    (font_lock, font_unlock), font_enters = matched_fonts[0]

    return dict(
        ui_dispatch=dict(
            wait=wait_fn,
            poll=poll_fn,
            event_group=ev_grp,
            event_wait=ev_wait,
            loops=loops,
        ),
        font_locks=dict(
            lock=font_lock,
            unlock=font_unlock,
            enter=font_enters,
        ),
    )


def locate_profile(data: bytes, *, base: int = BASE) -> dict:
    sha256_hex = hashlib.sha256(data).hexdigest()
    tag = firmware_tag(sha256_hex)
    res_start = RX_RESERVATION_START - base
    res_end = RX_RESERVATION_END - base
    reservation_clean = (
        0 <= res_start < res_end <= len(data)
        and not any(data[res_start:res_end])
    )
    nor = locate_nor_layout(data, base)
    sysc = locate_sysc_dispatch(data, base)
    pages = locate_native_pages(data)
    card = locate_card_filesystem(data, base)
    nor_res = locate_nor_resource(data, base)
    globals_info = locate_rtos_and_menu_globals(data, base)
    ui_font = locate_ui_dispatch_and_fonts(data, base)
    untrimmed_nor = len(data) in (0x4000000 - 0x160000, 0x8000000 - 0x160000, 0x10000000 - 0x160000) or (
        len(data) >= 0x100000 and data[-0x100000:] == b'\xff' * 0x100000
    )
    out = dict(
        schema='fenestra.located-profile/v1',
        base=base,
        application_bytes=len(data),
        application_sha256=sha256_hex,
        firmware_tag=tag,
        boot_file=f'FENESTRA/{boot_filename(sha256_hex)}',
        rx_reservation_zeroed=reservation_clean,
        untrimmed_nor_slice=untrimmed_nor,
        nor_layout=nor,
        sysc_dispatch=sysc,
        native_pages=pages,
        card_filesystem=card,
        nor_resource=nor_res,
        rtos_and_menu=globals_info,
        ui_dispatch=ui_font['ui_dispatch'],
        font_locks=ui_font['font_locks'],
    )
    if untrimmed_nor:
        out['application_sha256_warning'] = (
            'input appears to be an untrimmed full NOR slice; pass the standalone EG '
            'application binary to compute pinned application_bytes/application_sha256/firmware_tag'
        )
    return out


def compare_against_target(located: dict, target: str) -> dict:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'emulation'))
    from build_card_loader import BOOT_DRIVE
    from displaced import SITES
    from inspect_nor_resource import PROFILES as NOR_RES_PROFILES
    from native_font_sites import PROFILES as FONT_PROFILES
    from native_ui_dispatch_sites import PROFILES as UI_PROFILES

    if target not in PROFILES:
        raise ValueError('unknown target ' + target)
    p = PROFILES[target]
    port = p['port']
    checks: list[tuple[str, object, object]] = [
        ('bytes', located['application_bytes'], p['bytes']),
        ('sha256', located['application_sha256'], p['sha256']),
        ('rx_reservation_zeroed', located['rx_reservation_zeroed'], True),
        ('nor_layout_offset', located['nor_layout']['nor_layout_offset'], p['nor_layout_offset']),
        ('native_pages.first', located['native_pages']['first'], p['native_pages']['first']),
        ('native_pages.stop', located['native_pages']['stop'], p['native_pages']['stop']),
        ('native_pages.kinds', located['native_pages']['kinds'], p['native_pages']['kinds']),
    ]
    [sys_orig] = [addr for sym, addr in SITES[target].items() if sym.endswith('_system_original')]
    checks.append(('system_dispatch', located['sysc_dispatch']['system_dispatch'], sys_orig))
    loc_ev = located['sysc_dispatch']['port_events']
    for k, expected in port.items():
        if k == 'EVT_SHUTDOWN':
            checks.append(('port.EVT_SHUTDOWN', expected, loc_ev.get('EVT_BS_SHUTDOWN')))
        elif k.startswith('EVT_'):
            checks.append((f'port.{k}', loc_ev.get(k), expected))
    probe, d_idx, d_stat = BOOT_DRIVE[target]
    checks += [
        ('card.drive_probe', located['card_filesystem']['drive_probe'], probe),
        ('card.drive_index', located['card_filesystem']['drive_index'], d_idx),
        ('card.drive_status', located['card_filesystem']['drive_status'], d_stat),
    ]
    nr = NOR_RES_PROFILES[target]
    for k in ('limit', 'table', 'describe', 'describe_inner', 'descriptor', 'getter', 'getter2',
              'inner', 'copy', 'copy_submit', 'copy_xlate', 'copy_wait'):
        checks.append((f'nor_resource.{k}', located['nor_resource'][k], nr[k]))

    rm = located['rtos_and_menu']
    fn = p['functions']
    checks += [
        ('rtos.mmu.map', rm['mmu_map'], fn['rtos.mmu.map']),
        ('rtos.mmu.unmap', rm['mmu_unmap'], fn['rtos.mmu.unmap']),
        ('rtos.mmu.protect', rm['mmu_protect'], fn['rtos.mmu.protect']),
        ('rtos.mmu.context.map', rm['mmu_context_map'], fn['rtos.mmu.context.map']),
        ('rtos.mmu.context', rm['mmu_context'], p['tables']['rtos.mmu.context'][0]),
        ('rtos.memory.allocate', rm['heap_allocate'], port['HEAP_ALLOCATE']),
        ('rtos.memory.release', rm['heap_release'], port['HEAP_RELEASE']),
        ('rtos.context.is-irq', rm['context_is_irq'], fn['rtos.context.is-irq']),
        ('rtos.task.delay', rm['task_delay'], port['TASK_DELAY']),
        ('camera.menu.page.get', rm['menu_page_get'], fn['camera.menu.page.get']),
        ('camera.menu.text.get', rm['menu_text_get'], fn['camera.menu.text.get']),
        ('port.PAGE_ROOTS', rm['page_roots'], port['PAGE_ROOTS']),
        ('port.TEXT_COUNT_ADDR', rm['text_count_addr'], port['TEXT_COUNT_ADDR']),
        ('port.TEXT_POOL_ROOT', rm['text_pool_root'], port['TEXT_POOL_ROOT']),
        ('port.FONT_MAP_ROOT', rm['font_map_root'], port['FONT_MAP_ROOT']),
        ('port.TEXT_OFFSETS_ROOT', rm['text_offsets_root'], port['TEXT_OFFSETS_ROOT']),
        ('port.TEXT_ATTR_ROOT', rm['text_attr_root'], port['TEXT_ATTR_ROOT']),
    ]
    uip = UI_PROFILES[target]
    checks += [
        ('ui.current_task', rm['current_task'], uip['current_task']),
        ('ui.wait', located['ui_dispatch']['wait'], uip['wait']),
        ('ui.poll', located['ui_dispatch']['poll'], uip['poll']),
        ('ui.event_group', located['ui_dispatch']['event_group'], uip['event_group']),
        ('ui.event_wait', located['ui_dispatch']['event_wait'], uip['event_wait']),
        ('ui.loops', [tuple(x) for x in located['ui_dispatch']['loops']], uip['loops']),
    ]
    fp = FONT_PROFILES[target]
    checks += [
        ('font.lock', located['font_locks']['lock'], fp['lock']),
        ('font.unlock', located['font_locks']['unlock'], fp['unlock']),
        ('font.enter', located['font_locks']['enter'], fp['enter']),
    ]
    mismatches = [
        dict(field=name, located=got, expected=exp)
        for name, got, exp in checks
        if got != exp
    ]
    if mismatches:
        raise ValueError(f'located profile differs from {target}: {mismatches}')
    return dict(target=target, verified_fields=len(checks), matched=True)


def _hex_json(obj):
    if isinstance(obj, dict):
        return {str(k): _hex_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_hex_json(v) for v in obj]
    if isinstance(obj, int) and not isinstance(obj, bool) and obj >= 0x1000:
        return hex(obj)
    return obj


def normalize_locate_firmware(raw: bytes, compare_target: str | None = None) -> bytes:
    """Normalize raw EG, EG+CRC16, or 128 MiB P0 NOR dump into an EG slice starting at 0x40160000."""
    from binascii import crc_hqx
    if compare_target and compare_target in PROFILES:
        target_bytes = PROFILES[compare_target]['bytes']
        if len(raw) >= 0x160000 + target_bytes and raw[0x160000 + 0x8140:0x160000 + 0x8148] == struct.pack('<Q', 3):
            return raw[0x160000:0x160000 + target_bytes]
        if len(raw) == target_bytes + 2 and crc_hqx(raw, 0) == 0:
            return raw[:-2]
        return raw
    if len(raw) >= 0x4000000 and raw[0x160000 + 0x8140:0x160000 + 0x8148] == struct.pack('<Q', 3):
        raw = raw[0x160000:]
    if len(raw) > 0x8160 and raw[0x8140:0x8148] == struct.pack('<Q', 3) and crc_hqx(raw, 0) == 0:
        raw = raw[:-2]
    return raw


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path, required=True, help='EXPEED 7 MAIN binary, EG+CRC16, or 128 MiB P0 NOR dump')
    parser.add_argument('--compare-target', choices=tuple(PROFILES), help='cross-check every located address against an existing target profile')
    parser.add_argument('--output', type=Path, help='optional JSON output path')
    args = parser.parse_args(argv)
    data = normalize_locate_firmware(args.firmware.resolve(strict=True).read_bytes(), args.compare_target)
    located = locate_profile(data)
    if args.compare_target:
        located['comparison'] = compare_against_target(located, args.compare_target)
    rendered = json.dumps(_hex_json(located), indent=2)
    if args.output:
        from file_io import atomic_new
        atomic_new(args.output, (rendered + '\n').encode('utf-8'))
    print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
