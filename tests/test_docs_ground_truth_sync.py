"""Automated documentation-to-code bidirectional ground-truth sync & clean-room anti-drift gate."""
from __future__ import annotations

import ast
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
# Camera slots A: and B: are valid; workstation drives C: through Z: are forbidden.
FORBIDDEN_CLEAN_ROOM_PATTERNS = (
    (r'(?<![A-Za-z0-9_])[C-Z]:[/\\]', 'workstation drive path'),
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

# Deleted flags, retired structs, stale ABI numbers, and wrong ROM VAs/env vars that must stay gone.
FORBIDDEN_STALE_PATTERNS = (
    (r'--no-native-capture', 'deleted zr-c110 build flag'),
    (r'--sensor-trace', 'deleted zr-c110 trace flag'),
    (r'--event-trace', 'deleted zr-c110 trace flag'),
    (r'\bFX_BOOT_RESET\b', 'deleted reset macro (use FX_START_RESET)'),
    (r'\bcapture_provider\b', 'deleted profile descriptor key'),
    (r'\bdemo_worker\.c\b', 'deleted demo worker file'),
    (r'legacy zr_c110/services\.c', 'deleted legacy zr_c110/services.c'),
    (r'\bPort ABI 2\b', 'stale Port ABI 2 (current is FxCorePort v4)'),
    (r'0x40f82db4', 'wrong ZR getter2_rom VA (actual 0x40f82cf8)'),
    (r'0x40d71990', 'wrong Z9 getter2_rom VA (actual 0x40d718d4)'),
    (r'\b330,372\b', 'stale v3 BOOT.BIN size'),
    (r'\b458,988\b', 'stale pre-perf BOOT.BIN size (current 467,304 B)'),
    (r'\b467,280\b', 'stale pre-hardening BOOT.BIN size (current 467,304 B)'),
    (r'\b467,288\b', 'stale pre-contributors/hardening BOOT.BIN size (current 467,304 B)'),
    (r'\b124,280\b', 'stale v3 P_606D61.BIN size'),
    (r'\b8,056\b', 'stale synthetic Frozen Loader size (current 8,048 B)'),
    (r'\b8,104\b', 'stale ZR/Z6III Frozen Loader size (current 8,136 B)'),
    (r'\b8,112\b', 'stale Z9 Frozen Loader size (current 8,144 B)'),
    (r'\bFENESTRA_PTP_DETACH_KERNEL_DRIVER\b', 'wrong env var name (actual FENESTRA_PTP_DETACH_KERNEL)'),
)


def _all_doc_files() -> list[Path]:
    docs = [ROOT / 'README.md', ROOT / 'NOTICE']
    docs.extend(sorted((ROOT / 'docs').glob('*.md')))
    return docs


def _require_clang(tc: unittest.TestCase) -> str:
    clang = shutil.which('clang')
    if not clang:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('LLVM clang required to verify AArch64 header/AST ground truth')
        tc.skipTest('LLVM clang required to verify AArch64 header/AST ground truth')
    return clang


def _markdown_section(text: str, heading: str) -> str:
    m = re.search(r'^' + re.escape(heading) + r'\s*$', text, re.M)
    if not m:
        raise AssertionError(f'Missing heading {heading!r}')
    level = len(heading) - len(heading.lstrip('#'))
    rest = text[m.end():]
    nxt = re.search(r'^#{1,' + str(level) + r'}\s+', rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def _markdown_table_rows(section: str) -> list[list[str]]:
    lines = [ln.strip() for ln in section.splitlines() if ln.strip().startswith('|')]
    if len(lines) < 3:
        return []
    rows: list[list[str]] = []
    for ln in lines[2:]:
        cells = [c.strip() for c in ln.strip('|').split('|')]
        rows.append(cells)
    return rows


def _extract_tool_row(doc_text: str, tool_key: str) -> str:
    for ln in doc_text.splitlines():
        s = ln.strip()
        if s.startswith('|') and re.match(r'^\|\s*`' + re.escape(tool_key) + r'`\s*\|', s):
            return s
    raise AssertionError(f'Missing table row for `{tool_key}`')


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
                if re.search(r'\bFxUiControlV2\b', line):
                    if rel != 'docs/api-reference.md' or 'deprecated typedef alias' not in line.lower():
                        hits.append(f'{rel}:{lineno}: FxUiControlV2 allowed only as deprecated typedef alias note')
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

        lessons = ROOT / 'docs/engineering-lessons.md'
        self.assertTrue(lessons.is_file(), 'docs/engineering-lessons.md missing')
        for rel in ('README.md', 'docs/architecture.md', 'docs/porting.md', 'docs/validation.md',
                    'docs/design-decisions.md', 'docs/publication.md'):
            self.assertIn('engineering-lessons.md', (ROOT / rel).read_text(encoding='utf-8'),
                          f'{rel} does not link docs/engineering-lessons.md')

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

    def test_03_api_reference_64_headers_ast_and_five_target_matrix(self) -> None:
        """All 64 PUBLIC_SDK_HEADERS AST types/funcs, 10 C libs, 10 host scripts, and 5-target matrix stay synced."""
        text = (ROOT / 'docs/api-reference.md').read_text(encoding='utf-8')
        profiles = profile_registry.load_raw_profiles()

        self.assertEqual(len(export_sdk.PUBLIC_SDK_HEADERS), 64)
        hdr_names = [Path(h).name for h in export_sdk.PUBLIC_SDK_HEADERS]
        parts = re.split(r'^###\s+([A-Za-z0-9_.-]+\.h)\s*$', text, flags=re.M)
        sections = {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}
        missing_hdrs = [h for h in hdr_names if h not in sections]
        self.assertEqual(missing_hdrs, [], f'docs/api-reference.md missing SDK header sections: {missing_hdrs}')

        # Verify all 10 exported standalone SDK C libraries and 10 host scripts are documented
        mod_dev = (ROOT / 'docs/module-development.md').read_text(encoding='utf-8')
        sdk_c_libs = sorted(f for f in export_sdk.FILES if f.startswith('src/') and f.endswith('.c'))
        self.assertEqual(len(sdk_c_libs), 10)
        self.assertEqual([lib for lib in sdk_c_libs if lib not in mod_dev], [])

        compat = (ROOT / 'docs/compatibility.md').read_text(encoding='utf-8')
        sdk_host_scripts = sorted(Path(f).name for f in export_sdk.FILES if f.startswith('host/') and f.endswith('.py'))
        self.assertEqual(len(sdk_host_scripts), 10)
        self.assertEqual([sc for sc in sdk_host_scripts if sc not in compat], [])

        # Clang AST verification: every Fx* type and fx_* function in all 64 PUBLIC_SDK_HEADERS
        # must appear inside THAT header's own ### <header> section in docs/api-reference.md.
        clang = _require_clang(self)
        inc_src = ''.join(f'#include "{h}"\n' for h in hdr_names)
        ast_rc = subprocess.run(
            [
                clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding', '-fno-builtin',
                '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'),
                '-Xclang', '-ast-dump=json', '-fsyntax-only', '-x', 'c', '-',
            ],
            input=inc_src, text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(ast_rc.returncode, 0, f'Clang AST dump over 64 SDK headers failed:\n{ast_rc.stderr}')
        tu = json.loads(ast_rc.stdout)
        decls_by_hdr: dict[str, set[str]] = {h: set() for h in hdr_names}
        last_file = ''
        for top in tu.get('inner', []):
            if top.get('loc', {}).get('file'):
                last_file = top['loc']['file']
            bname = Path(last_file).name if last_file else ''
            if bname not in decls_by_hdr:
                continue
            kind = top.get('kind')
            name = top.get('name', '')
            if (kind in ('TypedefDecl', 'RecordDecl') and name.startswith('Fx')) or (
                kind == 'FunctionDecl' and name.startswith('fx_')
            ):
                decls_by_hdr[bname].add(name)

        missing_ast: list[str] = []
        for h in hdr_names:
            sec = sections[h]
            for sym in sorted(decls_by_hdr[h]):
                if not re.search(r'\b' + re.escape(sym) + r'\b', sec):
                    missing_ast.append(f'{h}: {sym}')
        self.assertEqual(missing_ast, [], 'docs/api-reference.md missing Clang AST SDK symbols:\n' + '\n'.join(missing_ast[:30]))

        # Parse the Profile native function names markdown table
        sec_idx = text.index('## Profile native function names')
        table_lines = [ln.strip() for ln in text[sec_idx:].splitlines() if ln.strip().startswith('|')]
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

    def test_04_bidirectional_markdown_tables_vs_aarch64_clang_abi(self) -> None:
        """Bidirectionally parse documented byte offsets & sizeofs from markdown and compile-verify via AArch64 clang."""
        compat = (ROOT / 'docs/compatibility.md').read_text(encoding='utf-8')
        mod_svc = (ROOT / 'docs/module-services.md').read_text(encoding='utf-8')
        mod_fmt = (ROOT / 'docs/module-format.md').read_text(encoding='utf-8')
        card_doc = (ROOT / 'docs/card-payload.md').read_text(encoding='utf-8')
        debug_doc = (ROOT / 'docs/debugging.md').read_text(encoding='utf-8')
        porting_doc = (ROOT / 'docs/porting.md').read_text(encoding='utf-8')
        arch_doc = (ROOT / 'docs/architecture.md').read_text(encoding='utf-8')
        nor_doc = (ROOT / 'docs/nor-porting.md').read_text(encoding='utf-8')
        notice = (ROOT / 'NOTICE').read_text(encoding='utf-8')

        self.assertIn('FX_FRAME_BROKER_ABI = 2', mod_svc)
        self.assertIn('672 B', mod_svc)
        self.assertIn('FX_UI_CONTROL_ABI = 2', mod_svc)
        self.assertIn('64-header', compat)
        self.assertIn('FxCorePort v4', card_doc)
        self.assertIn('FX_PTP_CAPABILITIES = 511', debug_doc)
        self.assertIn('262144', debug_doc)
        self.assertIn('0x80000000 | FX_PTP_*', debug_doc)
        self.assertIn('0x40f82cf8', nor_doc)
        self.assertIn('0x40f84410', nor_doc)
        self.assertIn('0x40d718d4', nor_doc)
        self.assertIn('0x40d72fa4', nor_doc)
        self.assertIn('PolyForm-Noncommercial-1.0.0', notice)
        self.assertIn('EXCEPTIONS.md', notice)

        for rel in ('README.md', 'docs/validation.md', 'docs/engineering-lessons.md'):
            self.assertIn('physical_qualified: false', (ROOT / rel).read_text(encoding='utf-8'),
                          f'{rel} must state physical_qualified: false honestly')

        inv = json.loads((ROOT / 'SOURCE-INVENTORY.json').read_text(encoding='utf-8'))
        self.assertIn('docs/engineering-lessons.md', {row['path'] for row in inv['files']})

        # Dynamically generate C11 _Static_assert checks directly from parsed markdown tables.
        checks: list[str] = []

        # 1. docs/card-payload.md -> FxCorePort (18 fields)
        fnp1_rows = _markdown_table_rows(_markdown_section(card_doc, '### `FNP1` (`FxCorePort`) Binary Header Layout (`144 B`, little-endian)'))
        self.assertEqual(len(fnp1_rows), 18, f'Expected 18 FxCorePort rows, got {len(fnp1_rows)}')
        for off_s, sz_s, _ty, fld_s, _sem in fnp1_rows:
            off = int(off_s.strip('`').lstrip('+'))
            sz = int(sz_s.strip('`'))
            fld = fld_s.strip('`')
            checks.append(f'_Static_assert(offsetof(FxCorePort, {fld}) == {off}u && sizeof(((FxCorePort *)0)->{fld}) == {sz}u, "FNP1.{fld}");')

        # 2. docs/card-payload.md -> FxAboutEasterEgg (8 fields) & FxPortAboutInfo (7 fields)
        about_rows = _markdown_table_rows(_markdown_section(card_doc, '### `FxAboutEasterEgg` (`56 B`) and `FxPortAboutInfo` (`48 B`) Binary Layouts'))
        self.assertEqual(len(about_rows), 15, f'Expected 15 About struct rows, got {len(about_rows)}')
        for st_s, off_s, sz_s, _ty, fld_s in about_rows:
            st = re.search(r'`(Fx[A-Za-z0-9_]+)`', st_s).group(1)
            off = int(off_s.strip('`').lstrip('+'))
            sz = int(sz_s.strip('`'))
            fld = fld_s.strip('`').split()[0].strip('`')
            checks.append(f'_Static_assert(offsetof({st}, {fld}) == {off}u && sizeof((({st} *)0)->{fld}) == {sz}u, "{st}.{fld}");')

        # 3. docs/module-format.md -> FxIndexCacheHeader (8 fields) & FxIndexCacheEntry (15 fields)
        fxic_hdr_rows = _markdown_table_rows(_markdown_section(mod_fmt, '### `FxIndexCacheHeader` (`64 B`, little-endian)'))
        self.assertEqual(len(fxic_hdr_rows), 8)
        for off_s, sz_s, _ty, fld_s, _sem in fxic_hdr_rows:
            off = int(off_s.strip('`').lstrip('+'))
            sz = int(sz_s.strip('`'))
            fld = fld_s.strip('`')
            checks.append(f'_Static_assert(offsetof(FxIndexCacheHeader, {fld}) == {off}u && sizeof(((FxIndexCacheHeader *)0)->{fld}) == {sz}u, "FXIC_HDR.{fld}");')

        fxic_ent_rows = _markdown_table_rows(_markdown_section(mod_fmt, '### `FxIndexCacheEntry` (`152 B` each, little-endian, starting at offset `64`)'))
        self.assertEqual(len(fxic_ent_rows), 15)
        for off_s, sz_s, _ty, fld_s, _sem in fxic_ent_rows:
            off = int(off_s.strip('`').lstrip('+'))
            sz = int(sz_s.strip('`'))
            fld = fld_s.strip('`')
            checks.append(f'_Static_assert(offsetof(FxIndexCacheEntry, {fld}) == {off}u && sizeof(((FxIndexCacheEntry *)0)->{fld}) == {sz}u, "FXIC_ENT.{fld}");')

        # 4. docs/porting.md -> FxPortServicesV4 Boundary Struct Reference (10 structs)
        port_rows = _markdown_table_rows(_markdown_section(porting_doc, '### `FxPortServicesV4` Boundary Struct Reference (`include/fenestra_port_services.h`)'))
        self.assertEqual(len(port_rows), 10)
        for st_s, sz_s, _flds in port_rows:
            st = st_s.strip('`')
            sz = int(re.search(r'(\d+)', sz_s).group(1))
            checks.append(f'_Static_assert(sizeof({st}) == {sz}u, "porting.md sizeof({st})");')

        # 5. docs/architecture.md -> FxCorePort v4 ABI Contract Structs (12 structs)
        arch_rows = _markdown_table_rows(_markdown_section(arch_doc, '### `FxCorePort v4` ABI Contract Structs (`"FXPORT-ABI-v4:"`)'))
        self.assertEqual(len(arch_rows), 12)
        for st_s, sz_s, _role in arch_rows:
            st = st_s.strip('`')
            sz = int(sz_s.strip('`'))
            checks.append(f'_Static_assert(sizeof({st}) == {sz}u, "architecture.md sizeof({st})");')

        # 6. docs/debugging.md -> FXP1 200-byte contiguous layout verification
        fxp1_rows = _markdown_table_rows(_markdown_section(debug_doc, '### `FXP1` Boot-Performance Telemetry (`op = 3`, `"PERF"` -> `200 B`)'))
        self.assertEqual(len(fxp1_rows), 32)
        cursor = 0
        for off_s, sz_s, _ty, _fld, _sem in fxp1_rows:
            off = int(off_s.strip('`').lstrip('+'))
            sz = int(sz_s.strip('`'))
            self.assertEqual(off, cursor, f'FXP1 offset gap/mismatch at {off_s}')
            cursor += sz
        self.assertEqual(cursor, 200)

        clang = _require_clang(self)
        probe_c = (
            '#include <stddef.h>\n'
            '#include "fenestra_boot_control.h"\n'
            '#include "fenestra_core_port.h"\n'
            '#include "fenestra_port_services.h"\n'
            '#include "fenestra_frame_broker.h"\n'
            '#include "fenestra_ptp.h"\n'
            '#include "fenestra_about.h"\n'
            '#include "fenestra_module_lifecycle.h"\n'
            '#include "fenestra_load_sequence.h"\n'
            '#include "fenestra_sdk.h"\n'
            '_Static_assert(FX_CORE_PORT_ABI == 4u && FX_CORE_PORT_MAGIC == 0x31504e46u && FX_CORE_PORT_HEADER_BYTES == 144u, "FNP1");\n'
            '_Static_assert(FX_FRAME_BROKER_ABI == 2u && sizeof(FxFrameSlot) == 384u && sizeof(FxFrameLease) == 96u && sizeof(FxFrameBroker) == 25728u, "FB");\n'
            '_Static_assert(FX_UI_CONTROL_ABI == 2u && sizeof(FxUiControl) == 672u, "UI");\n'
            '_Static_assert(FX_PTP_CAPABILITIES == 511u && FX_PTP_MAX_PAYLOAD == 262144u, "PTP");\n'
            '_Static_assert(FX_INDEX_CACHE_VERSION == 2u && sizeof(FxIndexCacheHeader) == 64u && sizeof(FxIndexCacheEntry) == 152u, "FXIC");\n'
            '_Static_assert(FX_PTP_BOOT_PERF_VERSION == 1u && FX_PTP_BOOT_PERF_BYTES == 200u, "FXP1");\n'
            '_Static_assert(FX_ABOUT_LOGO_DATA_BYTES == 1048u && FX_BOOT_GATE_BARRIER_EXPIRED == 256u, "Misc");\n'
            + '\n'.join(checks) + '\n'
        )
        rc = subprocess.run(
            [
                clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding', '-fno-builtin',
                '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-fsyntax-only', '-x', 'c', '-',
            ],
            input=probe_c, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(rc.returncode, 0, f'Bidirectional markdown-to-AArch64-clang ABI check failed:\n{rc.stderr}')

        pp = subprocess.run(
            [
                clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding',
                '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-E', '-P', '-x', 'c', '-',
            ],
            input='#include "fenestra_about.h"\nFX_ABOUT_FENESTRA_COPYRIGHT\n',
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(pp.returncode, 0, f'copyright preprocess failed:\n{pp.stderr}')
        lines = [ln.strip() for ln in pp.stdout.splitlines() if ln.strip()]
        self.assertTrue(lines, 'no preprocessed copyright output')
        self.assertIn(lines[-1].strip('"'), notice)

    @staticmethod
    def _extract_argparse_flags(script_rel: str) -> set[str]:
        tree = ast.parse((ROOT / script_rel).read_text(encoding='utf-8'))
        flags: set[str] = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'add_argument'):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith('-'):
                        flags.add(arg.value)
        return flags

    @staticmethod
    def _extract_fenestra_subcommands_and_flags() -> dict[str, set[str]]:
        tree = ast.parse((ROOT / 'fenestra.py').read_text(encoding='utf-8'))
        var_to_sub: dict[str, str] = {}
        sub_flags: dict[str, set[str]] = {}
        for node in ast.walk(tree):
            # Capture top-level manual dispatch: if sys.argv[1:2] == ['module']:
            if isinstance(node, ast.Compare) and len(node.comparators) == 1:
                comp = node.comparators[0]
                if (isinstance(comp, ast.List) and len(comp.elts) == 1
                        and isinstance(comp.elts[0], ast.Constant)
                        and comp.elts[0].value == 'module'):
                    sub_flags['module'] = DocsGroundTruthSyncTests._extract_argparse_flags('host/build_sdk_module.py')
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                val = node.value
                if (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute)
                        and val.func.attr == 'add_parser' and val.args
                        and isinstance(val.args[0], ast.Constant) and isinstance(val.args[0].value, str)):
                    sname = val.args[0].value
                    var_to_sub[node.targets[0].id] = sname
                    sub_flags.setdefault(sname, set())
        # Collect per-subcommand flags (direct subparser calls AND `for var in (sub1, sub2, ...):` loops)
        loop_targets: dict[str, list[str]] = {}
        for node in ast.walk(tree):
            if (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                    and isinstance(node.iter, (ast.Tuple, ast.List))):
                members = [
                    var_to_sub[e.id] for e in node.iter.elts
                    if isinstance(e, ast.Name) and e.id in var_to_sub
                ]
                if members:
                    loop_targets[node.target.id] = members
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'add_argument' and isinstance(node.func.value, ast.Name)):
                vid = node.func.value.id
                targets_for_call = [var_to_sub[vid]] if vid in var_to_sub else loop_targets.get(vid, [])
                for sname in targets_for_call:
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith('-'):
                            sub_flags[sname].add(arg.value)
        return sub_flags

    @staticmethod
    def _assert_flags_in_scope(flags: set[str], scope_text: str, label: str, missing: list[str]) -> None:
        for flag in sorted(flags):
            if not re.search(r'(?<![A-Za-z0-9_-])' + re.escape(flag) + r'(?![A-Za-z0-9_-])', scope_text):
                missing.append(f'{label}: {flag}')

    def test_05_per_tool_cli_subcommands_flags_choices_and_positionals(self) -> None:
        """All 17 fenestra.py subcommands and 24 host CLI tools are documented in isolated per-tool scopes."""
        sub_flags = self._extract_fenestra_subcommands_and_flags()
        self.assertEqual(len(sub_flags), 17, f'Expected 17 fenestra.py subcommands, found {sorted(sub_flags)}')
        self.assertIn('module', sub_flags)

        getting_started = (ROOT / 'docs/getting-started.md').read_text(encoding='utf-8')
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        mod_dev = (ROOT / 'docs/module-development.md').read_text(encoding='utf-8')
        debug_doc = (ROOT / 'docs/debugging.md').read_text(encoding='utf-8')
        file_sub = (ROOT / 'docs/file-substitution.md').read_text(encoding='utf-8')
        val_doc = (ROOT / 'docs/validation.md').read_text(encoding='utf-8')

        missing: list[str] = []
        # 1. Every fenestra.py subcommand must appear in README.md and have its OWN isolated row in getting-started.md
        cli_sec = _markdown_section(getting_started, '## 7. Complete `fenestra.py` CLI Reference (17 Subcommands & All Flags)')
        self._assert_flags_in_scope(self._extract_argparse_flags('fenestra.py'), cli_sec, 'fenestra.py', missing)
        for sub, sflags in sorted(sub_flags.items()):
            self.assertIn(f'`{sub}`', readme, f'README.md missing fenestra.py subcommand {sub}')
            row = _extract_tool_row(cli_sec, sub)
            self._assert_flags_in_scope(sflags, row, f'fenestra.py {sub}', missing)

        # 2. Isolated section checks in docs/module-development.md (zero cross-tool crosstalk)
        sec_build = _markdown_section(mod_dev, '### `fenestra.py module` / `host/build_sdk_module.py` (and exported SDK `build_module.py`)')
        self._assert_flags_in_scope(self._extract_argparse_flags('host/build_sdk_module.py'), sec_build, 'host/build_sdk_module.py', missing)

        sec_pack = _markdown_section(mod_dev, '### `host/pack_module.py` (low-level ELF-to-`.wlm` packer)')
        self._assert_flags_in_scope(self._extract_argparse_flags('host/pack_module.py'), sec_pack, 'host/pack_module.py', missing)
        # Verify pack_module.py choices & required positionals (prevents H-2 regressions)
        for tok in ('`<elf>`', '`<output>`', '`{legacy,services,native}`', '`{resident,oneshot,on-demand,dormant}`'):
            plain = tok.strip('`')
            self.assertIn(plain, sec_pack, f'docs/module-development.md pack_module.py section missing {plain}')

        sec_sym = _markdown_section(mod_dev, '### `host/symbolize_module.py` (offline module fault symbolizer)')
        self._assert_flags_in_scope(self._extract_argparse_flags('host/symbolize_module.py'), sec_sym, 'host/symbolize_module.py', missing)

        # 3. Isolated per-tool table rows in docs/debugging.md
        for script_rel in (
            'host/ptp_client.py', 'host/ptp_rtos.py', 'host/ptp_linux.py',
            'host/ptp_observe.py', 'host/ptp_remote.py', 'host/build_linux_agent.py',
        ):
            row = _extract_tool_row(debug_doc, script_rel)
            self._assert_flags_in_scope(self._extract_argparse_flags(script_rel), row, script_rel, missing)

        # 4. Isolated sections in docs/file-substitution.md
        sec_ov = _markdown_section(file_sub, '## Linux files (`fenestra-file-overlay`)')
        self._assert_flags_in_scope(self._extract_argparse_flags('host/build_linux_overlay.py'), sec_ov, 'host/build_linux_overlay.py', missing)
        sec_nor = _markdown_section(file_sub, '### Offline NOR layout inspection (all 5 targets)')
        self._assert_flags_in_scope(self._extract_argparse_flags('host/inspect_nor_layout.py'), sec_nor, 'host/inspect_nor_layout.py', missing)

        # 5. Isolated per-tool table rows in docs/validation.md
        cov_internal_skip = {'--worker-module', '--worker-out', '--worker-a64-dir', '--skip-' + 'r544-batch'}
        for script_rel in (
            'verify_source.py',
            'host/verify_frozen_loader.py',
            'host/verify_architecture_boundaries.py',
            'host/verify_test_quality.py',
            'host/verify_target_rom_contracts.py',
            'host/run_coverage_ledger.py',
            'host/run_auto_mutation_sweep.py',
            'host/verify_mutation_kill_rate.py',
            'host/run_binary_e2e.py',
            'host/run_binary_chaos_preempt.py',
            'host/run_qemu_virt_full_binary_e2e.py',
            'host/verify_dist.py',
            'host/run_tests_parallel.py',
        ):
            row = _extract_tool_row(val_doc, script_rel)
            flags = self._extract_argparse_flags(script_rel)
            if script_rel == 'host/run_coverage_ledger.py':
                flags = flags - cov_internal_skip
            self._assert_flags_in_scope(flags, row, script_rel, missing)

        self.assertEqual(missing, [], 'Undocumented per-tool CLI flags:\n' + '\n'.join(missing))

    def test_06_target_schema_fxp1_and_13_core_headers_constants_complete(self) -> None:
        """All 37 targets/*.json keys, 27 FXP1 fields, and 100% of 13 core header constants are documented."""
        porting = (ROOT / 'docs/porting.md').read_text(encoding='utf-8')
        raw_profiles = profile_registry.load_raw_profiles()
        all_target_keys = sorted({k for doc in raw_profiles.values() for k in doc.keys()})
        self.assertEqual(len(all_target_keys), 37, f'Unexpected targets/*.json key count: {len(all_target_keys)}')
        optional_override_keys = (
            'boot_drive', 'data_header_offsets', 'namespace_base',
            'boot_max_drive_index', 'boot_alias_address',
            'port_version', 'port_author', 'port_copyright',
        )
        missing_keys = [k for k in (*all_target_keys, *optional_override_keys) if f'`{k}`' not in porting]
        self.assertEqual(missing_keys, [], f'docs/porting.md missing targets/*.json keys: {missing_keys}')

        clang = _require_clang(self)
        core_headers = (
            'fenestra.h',
            'fenestra_boot_control.h',
            'fenestra_module_lifecycle.h',
            'fenestra_load_sequence.h',
            'fenestra_ptp.h',
            'fenestra_about.h',
            'fenestra_frame_broker.h',
            'fenestra_module.h',
            'fenestra_scene.h',
            'fenestra_core_port.h',
            'fenestra_resident.h',
            'fenestra_port_services.h',
            'fenestra_version.h',
        )
        inc_src = ''.join(f'#include "{h}"\n' for h in core_headers)
        clang_base = [
            clang, '--target=aarch64-none-elf', '-std=c11', '-ffreestanding', '-fno-builtin',
            '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'),
        ]

        pp = subprocess.run(
            [*clang_base, '-E', '-dD', '-x', 'c', '-'],
            input=inc_src, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(pp.returncode, 0, f'clang -E -dD failed:\n{pp.stderr}')
        macros_by_hdr: dict[str, set[str]] = {h: set() for h in core_headers}
        cur_file = ''
        for ln in pp.stdout.splitlines():
            m_line = re.match(r'^#\s+\d+\s+"([^"]+)"', ln)
            if m_line:
                cur_file = Path(m_line.group(1)).name
                continue
            m_def = re.match(r'^#define\s+(FX_[A-Z0-9_]+)\b', ln)
            if m_def and cur_file in macros_by_hdr and m_def.group(1) != 'FX_AB_TXT':
                macros_by_hdr[cur_file].add(m_def.group(1))

        ast_rc = subprocess.run(
            [*clang_base, '-Xclang', '-ast-dump=json', '-fsyntax-only', '-x', 'c', '-'],
            input=inc_src, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(ast_rc.returncode, 0, f'clang AST dump failed:\n{ast_rc.stderr}')
        tu = json.loads(ast_rc.stdout)
        enums_by_hdr: dict[str, set[str]] = {h: set() for h in core_headers}
        timing_fields: list[str] = []

        def _walk_ast(node: dict, inherited_file: str) -> None:
            loc_file = node.get('loc', {}).get('file') or inherited_file
            bname = Path(loc_file).name if loc_file else ''
            kind = node.get('kind')
            if kind == 'EnumConstantDecl' and bname in enums_by_hdr:
                name = node.get('name', '')
                if name.startswith('FX_'):
                    enums_by_hdr[bname].add(name)
            elif kind == 'RecordDecl' and bname == 'fenestra_load_sequence.h':
                fields = [c.get('name', '') for c in node.get('inner', []) if c.get('kind') == 'FieldDecl']
                if 'cntfrq_hz' in fields:
                    timing_fields.extend(f for f in fields if f and f != 'reserved')
            for child in node.get('inner', []):
                _walk_ast(child, loc_file)

        last_file = ''
        for top in tu.get('inner', []):
            if top.get('loc', {}).get('file'):
                last_file = top['loc']['file']
            _walk_ast(top, last_file)

        self.assertEqual(len(timing_fields), 27, f'Unexpected FxLoadTiming field count: {timing_fields}')
        debug_doc = (ROOT / 'docs/debugging.md').read_text(encoding='utf-8')
        missing_timing = [f for f in timing_fields if f'`{f}`' not in debug_doc]
        self.assertEqual(missing_timing, [], f'docs/debugging.md missing FXP1 FxLoadTiming fields: {missing_timing}')

        all_docs_text = '\n'.join(p.read_text(encoding='utf-8') for p in _all_doc_files())
        card_doc = (ROOT / 'docs/card-payload.md').read_text(encoding='utf-8')
        missing_consts: list[str] = []
        for hdr in core_headers:
            syms = sorted(macros_by_hdr[hdr] | enums_by_hdr[hdr])
            self.assertGreater(len(syms), 0, f'No constants extracted from {hdr}')
            target_text = (
                card_doc if hdr in ('fenestra_about.h', 'fenestra_core_port.h', 'fenestra_boot_control.h')
                else debug_doc if hdr in ('fenestra_ptp.h', 'fenestra_load_sequence.h')
                else all_docs_text
            )
            for sym in syms:
                if not re.search(r'\b' + re.escape(sym) + r'\b', target_text):
                    missing_consts.append(f'{hdr}: {sym}')
        self.assertEqual(missing_consts, [], 'Undocumented core header constants:\n' + '\n'.join(missing_consts))

    def test_07_reverse_identifier_existence_no_hallucinated_symbols(self) -> None:
        """Every FX_*, Fx*, and fx_* identifier cited across all 20 public docs must exist in the codebase."""
        git = shutil.which('git')
        if not git:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('git required for --no-index codebase symbol scan')
            self.skipTest('git required for --no-index codebase symbol scan')

        rc = subprocess.run(
            [
                git, 'grep', '--no-index', '-h', '-o', '-E',
                r'\b(FX_[A-Z0-9_]+|Fx[A-Z][A-Za-z0-9_]*|fx_[a-z0-9_]+)\b',
                '--', 'include', 'src', 'linux', 'host',
            ],
            cwd=str(ROOT), text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(rc.returncode, 0, f'git grep --no-index failed:\n{rc.stderr}')
        code_syms = {ln.strip() for ln in rc.stdout.splitlines() if ln.strip()}
        self.assertGreater(len(code_syms), 1500)

        hallucinated: list[str] = []
        for path in _all_doc_files():
            rel = path.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                for tok in re.findall(r'\b(?:FX_[A-Z0-9_]+|Fx[A-Z][A-Za-z0-9_]*|fx_[a-z0-9_]+)\b', line):
                    if tok.endswith('_'):
                        continue
                    if tok not in code_syms:
                        hallucinated.append(f'{rel}:{lineno}: {tok}')
        self.assertEqual(hallucinated, [], 'Nonexistent/hallucinated code identifiers in docs:\n' + '\n'.join(hallucinated[:30]))


if __name__ == '__main__':
    unittest.main()
