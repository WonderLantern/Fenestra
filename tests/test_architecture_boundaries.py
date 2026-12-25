"""Tier-0 architecture boundary & Frozen Card Loader verification tests (with positive-control mutants)."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOST_DIR = ROOT / 'host'
TESTS_DIR = Path(__file__).resolve().parent
for p in (HOST_DIR, TESTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import _native_runner as nr
import build_card_fenestra as bcf
import core_sources
import verify_architecture_boundaries as vab
import verify_frozen_loader as vfl
from unittest import mock

BASELINE = HOST_DIR / 'architecture_baseline.json'


def _run_vab(repo: Path, *extra: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = vab.main(['--repo', str(repo), '--baseline', str(BASELINE), *extra])
    return rc, buf.getvalue()


def _run_vfl(repo: Path, work_dir: Path, *extra: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = vfl.main(['--repo', str(repo), '--baseline', str(BASELINE), '--work-dir', str(work_dir), *extra])
    return rc, buf.getvalue()


class ArchitectureBoundariesTests(unittest.TestCase):
    work_root: Path
    repo_copy: Path

    @classmethod
    def setUpClass(cls) -> None:
        tmp_base = nr.default_tmp_root()
        cls.work_root = Path(tempfile.mkdtemp(prefix='fx-arch-test-', dir=str(tmp_base)))
        cls.repo_copy = cls.work_root / 'repo'
        cls.repo_copy.mkdir()
        for sub in ('include', 'src', 'linux', 'host', 'emulation'):
            shutil.copytree(ROOT / sub, cls.repo_copy / sub)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.work_root, ignore_errors=True)

    def _assert_rule_catches(self, rel: str, mutator, expected_rule: str) -> None:
        target = self.repo_copy / rel
        existed = target.exists()
        orig = target.read_bytes() if existed else None
        try:
            mutator(target)
            rc, out = _run_vab(self.repo_copy)
            self.assertEqual(rc, 1, f'{expected_rule} did not fail on {rel}:\n{out}')
            self.assertIn(f'[{expected_rule}]', out, f'missing [{expected_rule}] in:\n{out}')
        finally:
            if existed:
                target.write_bytes(orig)
            elif target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()

    def test_live_repo_passes_boundaries_and_ratchet(self) -> None:
        rc, out = _run_vab(ROOT, '--ratchet-check')
        self.assertEqual(rc, 0, f'live repo failed boundary/ratchet check:\n{out}')
        self.assertIn('ARCHITECTURE BOUNDARY PASS', out)

    def test_negative_controls_all_12_rules(self) -> None:
        # R-ARCH-01: include cycle
        cyc_a = self.repo_copy / 'src/_neg_cyc_a.h'
        cyc_b = self.repo_copy / 'src/_neg_cyc_b.h'
        try:
            cyc_a.write_text('#include "_neg_cyc_b.h"\n', encoding='ascii')
            cyc_b.write_text('#include "_neg_cyc_a.h"\n', encoding='ascii')
            rc, out = _run_vab(self.repo_copy)
            self.assertEqual(rc, 1, out)
            self.assertIn('[R-ARCH-01]', out)
        finally:
            cyc_a.unlink(missing_ok=True)
            cyc_b.unlink(missing_ok=True)

        # R-ARCH-02: Public SDK closure leak
        self._assert_rule_catches(
            'include/fenestra_canvas.h',
            lambda p: p.write_text('#include "fenestra_core_port.h"\n' + p.read_text(encoding='utf-8'), encoding='utf-8'),
            'R-ARCH-02',
        )

        # R-ARCH-03: Layer 2 pure unit adding inline asm + new camera header in global include/
        self._assert_rule_catches(
            'src/sha256.c',
            lambda p: p.write_text(p.read_text(encoding='utf-8') + '\nstatic void bad(void){__asm__ volatile("nop");}\n', encoding='utf-8'),
            'R-ARCH-03',
        )
        self._assert_rule_catches(
            'include/fenestra_z8_private.h',
            lambda p: p.write_text('#ifndef FX_Z8_PRIV\n#define FX_Z8_PRIV\n#endif\n', encoding='ascii'),
            'R-ARCH-03',
        )

        # R-ARCH-04: Frozen Card Loader .c modification
        self._assert_rule_catches(
            'src/card_boot_entry.c',
            lambda p: p.write_text(p.read_text(encoding='utf-8') + '\n/* neg */\n', encoding='utf-8'),
            'R-ARCH-04',
        )

        # R-ARCH-05: New C .inc textual merge
        bad_inc = self.repo_copy / 'src/_neg_bad.inc'
        try:
            bad_inc.write_text('/* neg */\n', encoding='ascii')
            self._assert_rule_catches(
                'src/ptp.c',
                lambda p: p.write_text('#include "_neg_bad.inc"\n' + p.read_text(encoding='utf-8'), encoding='utf-8'),
                'R-ARCH-05',
            )
        finally:
            bad_inc.unlink(missing_ok=True)

        # R-ARCH-06: Grandfathered god-file SLOC growth
        self._assert_rule_catches(
            'src/services.c',
            lambda p: p.write_text(p.read_text(encoding='utf-8') + '\nstatic int neg_extra(void){return 1;}\n', encoding='utf-8'),
            'R-ARCH-06',
        )

        # R-ARCH-07: Cloned camera directory exceeding 10% overlap
        cloned = self.repo_copy / 'src/platform/z8_c200'
        try:
            shutil.copytree(self.repo_copy / 'src/platform/z9_c532', cloned)
            rc, out = _run_vab(self.repo_copy)
            self.assertEqual(rc, 1, out)
            self.assertIn('[R-ARCH-07]', out)
        finally:
            shutil.rmtree(cloned, ignore_errors=True)

        # R-ARCH-08: New hardcoded multi-target dict in host/
        self._assert_rule_catches(
            'host/_neg_target_dict.py',
            lambda p: p.write_text("M = {'zr-c110': 1, 'z9-c532': 2}\n", encoding='ascii'),
            'R-ARCH-08',
        )

        # R-ARCH-09: Accidental Core ABI descriptor change
        self._assert_rule_catches(
            'src/core_port.c',
            lambda p: p.write_text(
                p.read_text(encoding='utf-8').replace('(uint32_t)sizeof(FxNvmReplaySpec)', '(uint32_t)sizeof(FxNvmReplaySpec), 42u', 1),
                encoding='utf-8',
            ),
            'R-ARCH-09',
        )

        # R-ARCH-10: Cross-camera relative header include
        self._assert_rule_catches(
            'src/platform/z63_c201/hal_profile.c',
            lambda p: p.write_text('#include "../zr_c110/zr_target_addrs.h"\n' + p.read_text(encoding='utf-8'), encoding='utf-8'),
            'R-ARCH-10',
        )

        # R-ARCH-11: Raw firmware hex address inside src/platform/common/ (including C suffix)
        common_dir = self.repo_copy / 'src/platform/common'
        common_existed = common_dir.exists()
        try:
            common_dir.mkdir(exist_ok=True)
            self._assert_rule_catches(
                'src/platform/common/_neg_raw.c',
                lambda p: p.write_text('unsigned long bad(void){return 0x40310000UL;}\n', encoding='ascii'),
                'R-ARCH-11',
            )
        finally:
            if not common_existed:
                shutil.rmtree(common_dir, ignore_errors=True)

        # R-ARCH-12: New host multi-line asm string-codegen emitter
        self._assert_rule_catches(
            'host/_neg_codegen.py',
            lambda p: p.write_text(
                "def emit():\n    return ['.section .text', '.p2align 2', '.global x', '.quad 0']\n",
                encoding='ascii',
            ),
            'R-ARCH-12',
        )

    def test_frozen_loader_simd_detector_and_static_locks(self) -> None:
        sample = '\n'.join([
            '401fe260: d5087820 \tat\ts1e1w, x0',
            '401fe268: d5087800 \tat\ts1e1r, x0',
            '401fe270: 54000040 \tb.eq\t0x401fe278',
            '401fe274: 1e670000 \tfmov\td0, x0',
            '401fe278: 3dc00000 \tldr\tq0, [x0]',
            '401fe27c: 4e010c00 \tdup\tv0.16b, w0',
            '401fe280: 1e212800 \tfadd\ts0, s0, s1',
        ])
        hits = vfl.detect_simd_fp_lines(sample)
        self.assertEqual(len(hits), 4, hits)

        # Static lock detects 1-byte frozen loader .c edit
        cbe = self.repo_copy / 'src/card_boot_entry.c'
        orig_cbe = cbe.read_bytes()
        try:
            cbe.write_bytes(orig_cbe + b'\n/* neg */\n')
            rc, out = _run_vfl(self.repo_copy, self.work_root, '--static-only')
            self.assertEqual(rc, 1, out)
            self.assertIn('frozen loader .c modified', out)
        finally:
            cbe.write_bytes(orig_cbe)

        # Static lock detects unapproved closure header edit
        fh = self.repo_copy / 'include/fenestra.h'
        orig_fh = fh.read_bytes()
        try:
            fh.write_bytes(orig_fh + b'\n/* neg */\n')
            rc, out = _run_vfl(self.repo_copy, self.work_root, '--static-only')
            self.assertEqual(rc, 1, out)
            self.assertIn('closure header modified', out)
        finally:
            fh.write_bytes(orig_fh)

    def test_frozen_loader_synthetic_build_and_negative_controls(self) -> None:
        required = ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-nm', 'llvm-objdump')
        if not all(shutil.which(t) for t in required):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('host LLVM AArch64 cross tools required')
            self.skipTest('host LLVM AArch64 cross tools unavailable')

        # 1. Live repo passes synthetic build (<=8192 B, .data+.bss==0, 0 SIMD/FP)
        rep_orig = self.work_root / 'orig_loader.json'
        rc, out = _run_vfl(ROOT, self.work_root, '--json-out', str(rep_orig))
        self.assertEqual(rc, 0, out)
        orig_sha = json.loads(rep_orig.read_text(encoding='utf-8'))['synthetic_build']['loader_sha256']

        # 2. Linker rejects nonzero .data global when --allow-loader-change is set
        cp = self.repo_copy / 'src/card_payload.c'
        orig_cp = cp.read_bytes()
        try:
            mut_data = orig_cp.replace(
                b'FxResult fx_card_payload_parse(',
                b'volatile int neg_data_global = 7;\nFxResult fx_card_payload_parse(',
                1,
            ).replace(
                b'if(!file || !out || bytes<sizeof(*out))return FX_ARGUMENT;',
                b'if(neg_data_global==99)return FX_IO;\n    if(!file || !out || bytes<sizeof(*out))return FX_ARGUMENT;',
                1,
            )
            cp.write_bytes(mut_data)
            rc, out = _run_vfl(self.repo_copy, self.work_root, '--allow-loader-change')
            self.assertEqual(rc, 1, out)
            self.assertIn('initialized storage', out)

            # 3. Real runtime code edit measurably shifts loader_sha256
            mut_code = orig_cp.replace(
                b'if(!file || !out || bytes<sizeof(*out))return FX_ARGUMENT;',
                b'if(!file || !out || bytes<sizeof(*out) || bytes==0x12345u)return FX_ARGUMENT;',
                1,
            )
            cp.write_bytes(mut_code)
            rep_mut = self.work_root / 'mut_loader.json'
            rc, out = _run_vfl(self.repo_copy, self.work_root, '--allow-loader-change', '--json-out', str(rep_mut))
            self.assertEqual(rc, 0, out)
            mut_sha = json.loads(rep_mut.read_text(encoding='utf-8'))['synthetic_build']['loader_sha256']
            self.assertNotEqual(mut_sha, orig_sha)
        finally:
            cp.write_bytes(orig_cp)

    def test_core_sources_parity_and_fxi_filter(self) -> None:
        self.assertEqual(bcf.SHARED, core_sources.CORE_SHARED_SOURCES)
        self.assertEqual(len(core_sources.CORE_SHARED_SOURCES), len(set(core_sources.CORE_SHARED_SOURCES)))
        for rel in (
            *core_sources.CORE_SHARED_SOURCES,
            *core_sources.EMBEDDED_CORE_SOURCES,
            *core_sources.PORT_COMMON_SOURCES,
        ):
            self.assertTrue((ROOT / rel).is_file(), f'missing source listed in core_sources.py: {rel}')
        self.assertTrue(core_sources.HOT_CORE_SOURCES.issubset(set(core_sources.CORE_SHARED_SOURCES)))

        # Verify defined_object_functions() excludes fxi_* internal linkage symbols while keeping fx_* exports
        fake_nm = '\n'.join([
            '0000000000000000 T fx_public_helper',
            '0000000000000010 T fxi_internal_split_helper',
            '0000000000000020 T fx_universal_core_start',
            '0000000000000030 t static_helper',
        ]) + '\n'
        with mock.patch.object(bcf, 'run', return_value=fake_nm):
            exports = bcf.defined_object_functions([Path('dummy.o')])
        self.assertEqual(exports, ['fx_public_helper'])


if __name__ == '__main__':
    unittest.main()
