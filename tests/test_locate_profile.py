"""Offline synthetic and local-firmware tests for host/locate_profile.py."""
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

from build_card_loader import _is_pc_independent_sp_stp
from locate_profile import BASE, SYSC_EVENT_NAMES, compare_against_target, locate_profile


def _bl(pc: int, target: int, *, link: bool = True) -> int:
    delta = (target - pc) // 4
    return (0x94000000 if link else 0x14000000) | (delta & 0x03ffffff)


def _mov64_words(val: int, reg: int) -> list[int]:
    return [
        (0xd2800000 if lane == 0 else 0xf2800000) | (lane << 21) | (((val >> (16 * lane)) & 0xffff) << 5) | reg
        for lane in range(4)
    ]


def _build_synthetic_expeed7_main(*, font_hi: int = 0x72a841a8, sysc_first: int = 0xa9bc63f9) -> tuple[bytes, dict]:
    # Build a compact 1.25 MiB synthetic EXPEED 7 MAIN image starting at 0x40160000.
    # Keep [0x401a0000, 0x40200000) (offset 0x40000..0xa0000) strictly zeroed!
    size = 0x140000
    buf = bytearray(size)

    def put_u32(va: int, *words: int) -> None:
        off = va - BASE
        struct.pack_into(f'<{len(words)}I', buf, off, *words)

    def put_bytes(va: int, raw: bytes) -> None:
        off = va - BASE
        buf[off:off + len(raw)] = raw

    # 1. NOR layout table at offset 0x100000 (VA 0x40260000) + string table at 0x100200
    nor_off = 0x100000
    labels = b'LOADER\0SOLID\0SNOR_USER\0'
    buf[0x100200:0x100200 + len(labels)] = labels
    str_base = 0xa02a00000
    # 3 * 40-byte records + zero sentinel:
    # (mapped_start:u64, bytes:u64, attr:u64, name_ptr:u64, physical_mapped:u64)
    recs = [
        (0x40000000, 0x00160000, 4, str_base + 0, 0x40000000),
        (0x40160000, 0x05ea0000, 2, str_base + 7, 0x40160000),
        (0x46000000, 0x02000000, 4, str_base + 13, 0x46000000),
        (0, 0, 0, 0, 0),
    ]
    for i, r in enumerate(recs):
        struct.pack_into('<5Q', buf, nor_off + i * 40, *r)

    # 2. Sysc dispatch at 0x40210000 + Sysc table at 0x40262000 + strings at 0x40263000
    sysc_fn = 0x40210000
    sysc_tbl = 0x40262000
    str_cursor = 0x40263000
    ordered_sysc = list(SYSC_EVENT_NAMES.keys())
    for idx, name in enumerate(ordered_sysc):
        raw = name.encode('ascii') + b'\x00'
        put_bytes(str_cursor, raw)
        struct.pack_into('<IIQ', buf, (sysc_tbl - BASE) + idx * 0x58, idx + 1, 0, str_cursor)
        str_cursor = (str_cursor + len(raw) + 7) & ~7
    max_id = len(ordered_sysc)
    m21 = _mov64_words(sysc_tbl, 21)
    put_u32(
        sysc_fn,
        sysc_first, 0xa9015bf7, 0xa90253f5, 0xa9037bf3,
        0xaa0003f3, 0x2a0103f4, 0xb9802268,
        0x7100011f | (max_id << 10),
        0x540005ac,
        0x52800b09,
        m21[0], m21[1], 0x9b097d09, m21[2], m21[3], 0xb8696aa9,
    )

    # 3. Native page array (12 pages, with gap at page 5) at offset 0x110000
    pages_off = 0x110000
    for page in range(1, 13):
        if page == 5:
            continue
        kind = 2 if page <= 9 else (3 if page == 10 else 5)
        struct.pack_into('<I', buf, pages_off + (page - 1) * 96, (page << 16) | kind)

    # 4. Card filesystem: loop at 0x40212050, drive_status=0x40212400, drive_index=0x40212460, err=0x40211048
    fcb_loop = 0x40212050
    put_u32(fcb_loop, 0xf1007abf, 0x54ffff43)
    d_stat, d_idx = 0x40212400, 0x40212460
    err_va = 0x40211048
    probe_va = err_va - 0x48
    put_u32(probe_va, _bl(probe_va, d_idx))
    put_u32(probe_va + 16, _bl(probe_va + 16, d_stat))
    put_u32(err_va - 0x28, _bl(err_va - 0x28, fcb_loop - 0x50))
    put_u32(err_va, 0x52812035, 0x72b00015)

    # 5. NOR resource: limit=0x40, descriptor=0x40213400, describe_inner=0x40213500, describe=0x40213000
    limit = 0x40
    res_tbl = 0xa02940000
    desc_fn = 0x40213400
    desc_in = 0x40213500
    describe = 0x40213000
    m8_tbl = _mov64_words(res_tbl, 8)
    put_u32(desc_fn, 0x7100001f | (limit << 10), 0x54000168, m8_tbl[0], m8_tbl[1], m8_tbl[2], 0x321c07e9, m8_tbl[3])
    put_u32(describe + 20, 0x7100029f | (limit << 10))
    put_u32(describe + 32, _bl(describe + 32, desc_fn))
    put_u32(describe + 56, _bl(describe + 56, desc_in))
    put_u32(describe + 88, 0xf9000668, 0xf94003e8, 0x2902aa69, 0xf9000268)

    getter = 0x40213100
    inner = 0x40213300
    put_u32(getter, 0x7100001f | (limit << 10), 0x54000069, 0xaa1f03e0, 0xd65f03c0, _bl(getter + 16, inner, link=False))

    copy_va = 0x40214000
    copy_sub = 0x40214400
    copy_xlate = 0x40214600
    copy_wait = 0x40214700
    put_bytes(copy_va + 0x14, bytes.fromhex(
        'f303022af40301aaf50300aa02098052e0430091e1031f2a'
        '1600a8921700a8d2f6fedff25801c0d21701c0f2'
    ))
    put_u32(copy_va + 0x254, _bl(copy_va + 0x254, copy_sub))
    put_u32(copy_sub + 0x38, _bl(copy_sub + 0x38, copy_xlate))
    put_u32(copy_sub + 0xd4, _bl(copy_sub + 0xd4, copy_wait))

    # 6. RTOS & menu globals
    mmu_map = 0x4016eb68
    mmu_ctx = 0xa059aa3a0
    mmu_ctx_map = 0x40172b88
    m10 = _mov64_words(mmu_ctx, 10)
    put_u32(mmu_map, m10[0], m10[1], m10[2], 0xaa0203e8, 0xaa0103e9, 0xf2e0000a, 0x531e7865, 0x12017464)
    put_u32(mmu_map + 0x34, _bl(mmu_map + 0x34, mmu_ctx_map, link=False))

    alloc_va = 0x40215000
    is_irq = 0x401834a8
    m8_heap = _mov64_words(0xa03417170, 8)
    put_u32(alloc_va, 0xa9bf7bf3, m8_heap[0], m8_heap[1], m8_heap[2],
            0x2a0103e9, 0xf2e00008, 0xd37be929, 0x2a0003e1, 0xf8696908, 0xaa0803e0)
    put_u32(alloc_va + 0x30, _bl(alloc_va + 0x30, is_irq))

    delay_va = 0x40187b18
    put_bytes(delay_va, bytes.fromhex('f75bbda9f55301a9f37b02a928423bd5f303002a087d4092090179b2'))
    cur_task = 0x401865f0
    put_bytes(cur_task, bytes.fromhex('8ad038d54a0140f94a0940f9'))

    page_get = 0x40215200
    page_roots = 0xa034dfc20
    m8_pr = _mov64_words(page_roots, 8)
    put_u32(page_get, 0x7100181f, 0x54000148, m8_pr[0], m8_pr[1], m8_pr[2], m8_pr[3],
            0x12003c29, 0x321b07ea, 0xf8605908, 0x9baa2120, 0xd65f03c0)

    text_get = 0x40215300
    text_cnt = 0xa028232bc
    text_off = 0xa030fafb0
    text_pool = 0xa030fafa0
    m8_tc = _mov64_words(text_cnt, 8)
    m9_to = _mov64_words(text_off, 9)
    m10_tp = _mov64_words(text_pool, 10)
    put_u32(text_get,
            m9_to[0], m8_tc[0], m9_to[1], m8_tc[1],
            0xf2c00149, 0xf2c00148, 0xf2e00009, 0xf2e00008,
            m10_tp[0], 0xf9400129, m10_tp[1], 0xb9400108, 0xf2c0014a, 0xf2e0000a)

    # 7. 5 UI main loops & 9 font mutex pairs
    ui_wait, ui_poll, ui_grp, ui_ew = 0x40216000, 0x40216100, 0x40216200, 0x40216300
    expected_loops = []
    for i in range(5):
        w_site = 0x40217020 + i * 0x100
        p_site = w_site + 0x40
        put_u32(w_site - 8, _bl(w_site - 8, ui_grp))
        put_u32(w_site, _bl(w_site, ui_wait), 0x2a0003e2)
        put_u32(w_site + 16, _bl(w_site + 16, ui_ew))
        put_u32(p_site - 4, 0x910043e0)  # add x0, sp, #0x10
        put_u32(p_site, _bl(p_site, ui_poll))
        expected_loops.append((w_site, p_site))

    f_lock, f_unlock = 0x40218000, 0x40218040
    expected_fonts = []
    for i, req_low in enumerate(range(0x32, 0x3b)):
        enter = 0x40219040 + i * 0x80
        put_u32(enter - 24, 0x52800008 | (req_low << 5), font_hi)
        put_u32(enter, _bl(enter, f_lock), 0x321f03e0)
        put_u32(enter + 20, 0x321f03e0, 0xd503201f, _bl(enter + 28, f_unlock))
        expected_fonts.append(enter)

    expected = dict(
        nor_layout_offset=nor_off,
        system_dispatch=sysc_fn,
        drive_probe=probe_va,
        drive_index=d_idx,
        drive_status=d_stat,
        describe=describe,
        getter=getter,
        copy=copy_va,
        copy_submit=copy_sub,
        mmu_map=mmu_map,
        mmu_context=mmu_ctx,
        heap_allocate=alloc_va,
        heap_release=alloc_va + 0x40,
        task_delay=delay_va,
        current_task=cur_task,
        menu_page_get=page_get,
        menu_text_get=text_get,
        page_roots=page_roots,
        loops=expected_loops,
        font_enter=expected_fonts,
    )
    return bytes(buf), expected


class LocateProfileTests(unittest.TestCase):
    def test_synthetic_expeed7_profile_locator(self):
        image, exp = _build_synthetic_expeed7_main()
        loc = locate_profile(image)
        self.assertTrue(loc['rx_reservation_zeroed'])
        self.assertEqual(loc['nor_layout']['nor_layout_offset'], exp['nor_layout_offset'])
        self.assertEqual(loc['sysc_dispatch']['system_dispatch'], exp['system_dispatch'])
        self.assertEqual(loc['native_pages']['stop'], 13)
        self.assertEqual(loc['native_pages']['gaps'], [5])
        self.assertEqual(loc['card_filesystem']['drive_probe'], exp['drive_probe'])
        self.assertEqual(loc['card_filesystem']['drive_index'], exp['drive_index'])
        self.assertEqual(loc['card_filesystem']['drive_status'], exp['drive_status'])
        self.assertEqual(loc['nor_resource']['describe'], exp['describe'])
        self.assertEqual(loc['nor_resource']['getter'], exp['getter'])
        self.assertEqual(loc['nor_resource']['copy'], exp['copy'])
        self.assertEqual(loc['nor_resource']['copy_submit'], exp['copy_submit'])
        self.assertEqual(loc['rtos_and_menu']['mmu_map'], exp['mmu_map'])
        self.assertEqual(loc['rtos_and_menu']['mmu_context'], exp['mmu_context'])
        self.assertEqual(loc['rtos_and_menu']['heap_allocate'], exp['heap_allocate'])
        self.assertEqual(loc['rtos_and_menu']['heap_release'], exp['heap_release'])
        self.assertEqual(loc['rtos_and_menu']['task_delay'], exp['task_delay'])
        self.assertEqual(loc['rtos_and_menu']['current_task'], exp['current_task'])
        self.assertEqual(loc['rtos_and_menu']['menu_page_get'], exp['menu_page_get'])
        self.assertEqual(loc['rtos_and_menu']['menu_text_get'], exp['menu_text_get'])
        self.assertEqual(loc['rtos_and_menu']['page_roots'], exp['page_roots'])
        self.assertEqual(loc['ui_dispatch']['loops'], exp['loops'])
        self.assertEqual(loc['font_locks']['enter'], exp['font_enter'])

    def test_synthetic_cross_model_variants(self):
        # Z8/Z5II 0x4201 font-mutex high halfword + Z6III stp x30, x25, [sp, #-0x40]! prologue
        image, exp = _build_synthetic_expeed7_main(font_hi=0x72a84028, sysc_first=0xa9bc67fe)
        loc = locate_profile(image)
        self.assertEqual(loc['sysc_dispatch']['system_dispatch'], exp['system_dispatch'])
        self.assertEqual(loc['font_locks']['enter'], exp['font_enter'])
        self.assertTrue(_is_pc_independent_sp_stp(0xa9bc63f9))
        self.assertTrue(_is_pc_independent_sp_stp(0xa9bc67fe))
        self.assertFalse(_is_pc_independent_sp_stp(0xd503201f))
        self.assertFalse(_is_pc_independent_sp_stp(0xa98463f9))  # positive offset
        self.assertFalse(_is_pc_independent_sp_stp(0xa9bc7fff))  # sp/xzr register

    def test_pinned_local_firmwares_if_present(self):
        candidates = [
            ('zr-c110', ROOT.parent / 'c110-fwtool/official-components/components/eg2210_0110k0.b'),
            ('z9-c532', ROOT.parent.parent / 'z9-update-20261023/candidate02/original-main.bin'),
            ('z9-c532', ROOT.parent / 'z9-update-20261023/candidate02/original-main.bin'),
        ]
        tested = 0
        seen = set()
        for target, path in candidates:
            if target in seen or not path.is_file():
                continue
            seen.add(target)
            with self.subTest(target=target):
                loc = locate_profile(path.read_bytes())
                cmp_res = compare_against_target(loc, target)
                self.assertTrue(cmp_res['matched'])
                self.assertGreaterEqual(cmp_res['verified_fields'], 55)
                tested += 1
        if tested == 0:
            self.skipTest('no local pinned firmware images present')


if __name__ == '__main__':
    unittest.main()
