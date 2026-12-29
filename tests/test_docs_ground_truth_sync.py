"""Automated documentation-to-code ground-truth sync & clean-room anti-drift gate."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))

import export_sdk  # noqa: E402
import profile_registry  # noqa: E402

ALL_TARGETS = ('zr-c110', 'zr-c200', 'z9-c532', 'z9-c533', 'z63-c201')

# Clean-room & internal-jargon tokens that must never appear in public documentation.
FORBIDDEN_CLEAN_ROOM_PATTERNS = (
    (r'(?<![A-Za-z0-9_])[CD]:[/\\]', 'workstation drive path'),
    (r'/mnt/[a-z]/', 'WSL mount path'),
    (r'Users[/\\]', 'user home path'),
    (r'Make-Z63', 'forbidden third-party reference'),
    (r'\bM6GA\b', 'forbidden third-party abbreviation'),
    (r'FENESTRA-UPSTREAM-DELTA', 'forbidden private delta file'),
    (r'pre-rollback', 'forbidden internal backup branch'),
    (r'\bR544\b', 'internal audit round jargon'),
    (r'\bWave-[4567]\b', 'internal sprint jargon'),
    (r'AGENTS\.local', 'local-only instruction file'),
    (r'@(?:coordinator|verifier|audit-triage|test-arch|mod-arch|monitor)\b', 'internal swarm mention'),
    (r'\b(?:audit-triage|test-arch|mod-arch)\b', 'internal swarm role name'),
    (r'\bswarm\b', 'internal swarm jargon'),
)

# Deleted flags, retired structs, stale ABI numbers, and wrong ROM VAs that must stay gone.
FORBIDDEN_STALE_PATTERNS = (
    (r'--no-native-capture', 'deleted zr-c110 build flag'),
    (r'--sensor-trace', 'deleted zr-c110 trace flag'),
    (r'--event-trace', 'deleted zr-c110 trace flag'),
    (r'\bFX_BOOT_RESET\b', 'deleted reset macro (use FX_START_RESET)'),
    (r'\bFxUiControlV2\b', 'deleted split UI struct (unified 672 B FxUiControl)'),
    (r'\bcapture_provider\b', 'deleted profile descriptor key'),
    (r'\bdemo_worker\.c\b', 'deleted demo worker file'),
    (r'legacy zr_c110/services\.c', 'deleted legacy zr_c110/services.c'),
    (r'\bPort ABI 2\b', 'stale Port ABI 2 (current is FxCorePort v4)'),
    (r'0x40f82db4', 'wrong ZR getter2_rom VA (actual 0x40f82cf8)'),
    (r'0x40d71990', 'wrong Z9 getter2_rom VA (actual 0x40d718d4)'),
    (r'\b330,372\b', 'stale v3 BOOT.BIN size'),
    (r'\b458,988\b', 'stale pre-perf BOOT.BIN size (current 467,280 B)'),
    (r'\b124,280\b', 'stale v3 P_606D61.BIN size'),
    (r'\b8,056\b', 'stale synthetic Frozen Loader size (current 8,048 B)'),
    (r'\b8,104\b', 'stale ZR/Z6III Frozen Loader size (current 8,136 B)'),
    (r'\b8,112\b', 'stale Z9 Frozen Loader size (current 8,144 B)'),
)


def _all_doc_files() -> list[Path]:
    docs = [ROOT / 'README.md', ROOT / 'NOTICE']
    docs.extend(sorted((ROOT / 'docs').glob('*.md')))
    return docs


class DocsGroundTruthSyncTests(unittest.TestCase):
    def test_01_clean_room_lf_and_no_stale_symbols(self) -> None:
        """All 20 public docs + NOTICE must be LF-only, clean-room safe, and free of deleted/stale symbols."""
        files = _all_doc_files()
        self.assertGreaterEqual(len(files), 20)
        hits: list[str] = []
        for path in files:
            rel = path.relative_to(ROOT).as_posix()
            raw = path.read_bytes()
            if b'\r\n' in raw:
                hits.append(f'{rel}: CRLF line ending')
            text = raw.decode('utf-8')
            for lineno, line in enumerate(text.splitlines(), 1):
                for pat, reason in (*FORBIDDEN_CLEAN_ROOM_PATTERNS, *FORBIDDEN_STALE_PATTERNS):
                    if re.search(pat, line, re.I):
                        hits.append(f'{rel}:{lineno}: {reason} ({pat})')
        self.assertEqual(hits, [], 'Clean-room / stale-symbol violations:\n' + '\n'.join(hits[:20]))

    def test_02_all_five_targets_and_relative_links_valid(self) -> None:
        """Key docs cover all 5 registered targets, cross-link engineering-lessons.md, and have 0 broken links."""
        registered = tuple(profile_registry.load_raw_profiles().keys())
        self.assertEqual(set(registered), set(ALL_TARGETS))

        five_target_docs = (
            'README.md',
            'docs/getting-started.md',
            'docs/anyzcam.md',
            'docs/card-payload.md',
            'docs/porting.md',
            'docs/nor-porting.md',
            'docs/file-substitution.md',
            'docs/debugging.md',
            'docs/validation.md',
            'docs/design-decisions.md',
            'docs/api-reference.md',
            'docs/compatibility.md',
            'docs/module-development.md',
            'docs/module-format.md',
            'docs/native-extensions.md',
            'docs/publication.md',
        )
        for rel in five_target_docs:
            text = (ROOT / rel).read_text(encoding='utf-8')
            for target in ALL_TARGETS:
                self.assertIn(target, text, f'{rel} is missing target {target}')

        # engineering-lessons.md must exist and be cross-linked from key architecture/process docs
        lessons = ROOT / 'docs/engineering-lessons.md'
        self.assertTrue(lessons.is_file(), 'docs/engineering-lessons.md missing')
        for rel in ('README.md', 'docs/architecture.md', 'docs/porting.md', 'docs/validation.md',
                    'docs/design-decisions.md', 'docs/publication.md'):
            self.assertIn('engineering-lessons.md', (ROOT / rel).read_text(encoding='utf-8'),
                          f'{rel} does not link docs/engineering-lessons.md')

        # Verify every relative markdown link across all markdown docs resolves to an existing file
        broken: list[str] = []
        for path in _all_doc_files():
            if path.suffix != '.md':
                continue
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding='utf-8')
            for m in re.finditer(r'\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)', text):
                target = m.group(1).strip()
                if target.startswith(('http://', 'https://', 'mailto:')):
                    continue
                if not (path.parent / target).exists():
                    broken.append(f'{rel} -> {target}')
        self.assertEqual(broken, [], 'Broken relative markdown links:\n' + '\n'.join(broken))

    def test_03_api_reference_five_target_function_matrix_and_sdk_headers(self) -> None:
        """docs/api-reference.md native-function table matches targets/*.json (86/86/85/85/80) exactly."""
        text = (ROOT / 'docs/api-reference.md').read_text(encoding='utf-8')
        profiles = profile_registry.load_raw_profiles()

        # Verify all 8 newly added exported SDK header index sections exist
        for hdr in (
            'fenestra_capture.h',
            'fenestra_frame_broker.h',
            'fenestra_hud.h',
            'fenestra_manifest.h',
            'fenestra_module_lifecycle.h',
            'fenestra_native_call.h',
            'fenestra_nor_file.h',
            'fenestra_nor_redirect.h',
        ):
            self.assertIn(f'### {hdr}', text, f'docs/api-reference.md missing section ### {hdr}')

        # Parse the Profile native function names markdown table
        sec_idx = text.index('## Profile native function names')
        table_lines = [
            ln.strip() for ln in text[sec_idx:].splitlines()
            if ln.strip().startswith('|')
        ]
        self.assertGreater(len(table_lines), 80)
        header_cells = [c.strip().strip('`') for c in table_lines[0].strip('|').split('|')]
        self.assertEqual(header_cells, ['Name', *ALL_TARGETS])

        doc_funcs: dict[str, set[str]] = {t: set() for t in ALL_TARGETS}
        seen_names: list[str] = []
        for row_ln in table_lines[2:]:
            cells = [c.strip() for c in row_ln.strip('|').split('|')]
            self.assertEqual(len(cells), 6, f'Non-uniform column count in row: {row_ln}')
            name = cells[0].strip('`')
            seen_names.append(name)
            for idx, target in enumerate(ALL_TARGETS):
                val = cells[idx + 1]
                self.assertIn(val, ('Available', 'Not registered'), f'Unexpected cell {val!r} in {row_ln}')
                if val == 'Available':
                    doc_funcs[target].add(name)

        self.assertEqual(len(seen_names), len(set(seen_names)), 'Duplicate rows in api-reference.md function table')
        expected_counts = {'zr-c110': 86, 'zr-c200': 86, 'z9-c532': 85, 'z9-c533': 85, 'z63-c201': 80}
        for target in ALL_TARGETS:
            actual_set = set(profiles[target]['functions'].keys())
            self.assertEqual(len(actual_set), expected_counts[target])
            self.assertEqual(doc_funcs[target], actual_set, f'Function matrix drift for {target}')

    def test_04_abi_constants_sdk_count_notice_and_honest_qualification(self) -> None:
        """Docs stay synchronized with AArch64 clang ABI/sizeof ground truth, 64 SDK headers, NOTICE, and honesty."""
        self.assertEqual(len(export_sdk.PUBLIC_SDK_HEADERS), 64)
        self.assertIn('include/fenestra_module_lifecycle.h', export_sdk.PUBLIC_SDK_HEADERS)

        compat = (ROOT / 'docs/compatibility.md').read_text(encoding='utf-8')
        mod_svc = (ROOT / 'docs/module-services.md').read_text(encoding='utf-8')
        card_doc = (ROOT / 'docs/card-payload.md').read_text(encoding='utf-8')
        debug_doc = (ROOT / 'docs/debugging.md').read_text(encoding='utf-8')
        nor_doc = (ROOT / 'docs/nor-porting.md').read_text(encoding='utf-8')
        notice = (ROOT / 'NOTICE').read_text(encoding='utf-8')

        self.assertIn('FX_FRAME_BROKER_ABI = 2', mod_svc)
        self.assertIn('672 B', mod_svc)
        self.assertIn('FX_UI_CONTROL_ABI = 2', mod_svc)
        self.assertIn('64-header', compat)
        self.assertIn('FxCorePort v4', card_doc)
        self.assertIn('FX_PTP_CAPABILITIES = 511', debug_doc)
        self.assertIn('262144', debug_doc)
        self.assertIn('0x40f82cf8', nor_doc)
        self.assertIn('0x40f84410', nor_doc)
        self.assertIn('0x40d718d4', nor_doc)
        self.assertIn('0x40d72fa4', nor_doc)
        self.assertIn('PolyForm-Noncommercial-1.0.0', notice)
        self.assertIn('EXCEPTIONS.md', notice)

        # Honest qualification boundary present in top-level, validation, and lessons docs
        for rel in ('README.md', 'docs/validation.md', 'docs/engineering-lessons.md'):
            self.assertIn('physical_qualified: false', (ROOT / rel).read_text(encoding='utf-8'),
                          f'{rel} must state physical_qualified: false honestly')

        # Ensure SOURCE-INVENTORY.json includes docs/engineering-lessons.md
        inv = json.loads((ROOT / 'SOURCE-INVENTORY.json').read_text(encoding='utf-8'))
        inv_paths = {row['path'] for row in inv['files']}
        self.assertIn('docs/engineering-lessons.md', inv_paths)

        # Compile-verify exact AArch64 ABI & sizeof() ground truth via clang (no regex parsing of headers)
        clang = shutil.which('clang')
        if not clang:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang required to verify AArch64 header ABI ground truth')
            self.skipTest('LLVM clang required to verify AArch64 header ABI ground truth')

        probe_c = (
            '#include "fenestra_core_port.h"\n'
            '#include "fenestra_frame_broker.h"\n'
            '#include "fenestra_ptp.h"\n'
            '#include "fenestra_about.h"\n'
            '#include "fenestra_module_lifecycle.h"\n'
            '#include "fenestra_load_sequence.h"\n'
            '#include "fenestra_sdk.h"\n'
            '_Static_assert(FX_CORE_PORT_ABI == 4u, "FX_CORE_PORT_ABI");\n'
            '_Static_assert(sizeof(FxCorePort) == 144u, "FxCorePort");\n'
            '_Static_assert(sizeof(FxCardPayloadBoot) == 144u, "FxCardPayloadBoot");\n'
            '_Static_assert(FX_FRAME_BROKER_ABI == 2u, "FX_FRAME_BROKER_ABI");\n'
            '_Static_assert(sizeof(FxFrameSlot) == 384u, "FxFrameSlot");\n'
            '_Static_assert(sizeof(FxFrameLease) == 96u, "FxFrameLease");\n'
            '_Static_assert(sizeof(FxFrameBroker) == 25728u, "FxFrameBroker");\n'
            '_Static_assert(FX_UI_CONTROL_ABI == 2u && sizeof(FxUiControl) == 672u, "FxUiControl");\n'
            '_Static_assert(FX_PTP_CAPABILITIES == 511u && FX_PTP_MAX_PAYLOAD == 262144u, "PTP");\n'
            '_Static_assert(FX_INDEX_CACHE_VERSION == 2u && sizeof(FxIndexCacheHeader) == 64u && sizeof(FxIndexCacheEntry) == 152u, "FXIC");\n'
            '_Static_assert(FX_PTP_BOOT_PERF_VERSION == 1u && FX_PTP_BOOT_PERF_BYTES == 200u, "FXP1");\n'
            '_Static_assert(sizeof(FxAboutEasterEgg) == 56u && sizeof(FxPortAboutInfo) == 48u, "About");\n'
        )
        rc = subprocess.run([
            clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding', '-fno-builtin',
            '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-fsyntax-only', '-x', 'c', '-',
        ], input=probe_c, text=True, capture_output=True, timeout=30)
        self.assertEqual(rc.returncode, 0, f'AArch64 ABI ground-truth probe failed:\n{rc.stderr}')

        # Preprocess FX_ABOUT_FENESTRA_COPYRIGHT directly and verify NOTICE stays byte-aligned
        pp = subprocess.run([
            clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding',
            '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-E', '-P', '-x', 'c', '-',
        ], input='#include "fenestra_about.h"\nFX_ABOUT_FENESTRA_COPYRIGHT\n',
            text=True, capture_output=True, timeout=30)
        self.assertEqual(pp.returncode, 0, f'copyright preprocess failed:\n{pp.stderr}')
        lines = [ln.strip() for ln in pp.stdout.splitlines() if ln.strip()]
        self.assertTrue(lines, 'no preprocessed copyright output')
        copyright_str = lines[-1].strip('"')
        self.assertIn(copyright_str, notice, f'NOTICE missing {copyright_str!r}')


if __name__ == '__main__':
    unittest.main()
