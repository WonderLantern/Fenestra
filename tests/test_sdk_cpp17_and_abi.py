"""Regression tests for Wave 7A: C++17 SDK headers, link closure, and R75 canvas alignment."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'host'))

import export_sdk  # noqa: E402
import module_header  # noqa: E402


def _strip_comments_and_braces(text: str) -> str:
    no_c = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    no_c = re.sub(r'//.*', '', no_c)
    out: list[str] = []
    depth = 0
    for ch in no_c:
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return ''.join(out)


def _extract_top_level_fx_decls(header_path: Path) -> list[str]:
    flat = _strip_comments_and_braces(header_path.read_text(encoding='utf-8'))
    names: list[str] = []
    for m in re.finditer(r'(?:^|[;\n])\s*(?:extern\s+)?[^;]*?\b(fx_[a-zA-Z0-9_]+)\s*\([^;()]*\)\s*;', flat):
        stmt = m.group(0)
        if 'static ' in stmt or 'typedef ' in stmt or '(*' in stmt:
            continue
        names.append(m.group(1))
    return names


class SdkCpp17AndAbiTests(unittest.TestCase):
    def test_all_64_public_sdk_headers_compile_c11_and_cpp17_werror(self) -> None:
        clang = shutil.which('clang')
        if not clang:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang required for freestanding AArch64 header compilation')
            self.skipTest('LLVM clang required for freestanding AArch64 header compilation')

        headers = list(export_sdk.PUBLIC_SDK_HEADERS)
        self.assertEqual(len(headers), 64)
        self.assertIn('include/fenestra_module_lifecycle.h', headers)
        self.assertNotIn('include/fenestra_nor_cpu.h', headers)

        common = [
            clang, '--target=aarch64-none-elf', '-O2',
            '-ffreestanding', '-fno-builtin', '-mstrict-align',
            '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
            '-fpie', '-DFX_FREESTANDING=1', '-mgeneral-regs-only',
            '-I', str(ROOT / 'include'),
            '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-fsyntax-only',
        ]
        c_flags = [*common, '-std=c11', '-x', 'c', '-']
        cpp_flags = [
            *common, '-std=c++17', '-fno-exceptions', '-fno-rtti',
            '-fno-threadsafe-statics', '-x', 'c++', '-',
        ]

        def check_one(rel: str) -> tuple[str, str | None, str | None]:
            inc = rel.split('/', 1)[1]
            src = f'#include "{inc}"\n'
            rc = subprocess.run(c_flags, input=src, text=True, capture_output=True, timeout=30)
            rcpp = subprocess.run(cpp_flags, input=src, text=True, capture_output=True, timeout=30)
            return (
                rel,
                rc.stderr.strip() if rc.returncode != 0 else None,
                rcpp.stderr.strip() if rcpp.returncode != 0 else None,
            )

        workers = min(16, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(check_one, headers))

        c_fails = [(h, e) for h, e, _ in results if e]
        cpp_fails = [(h, e) for h, _, e in results if e]
        self.assertEqual(c_fails, [], f'C11 -Werror header failures ({len(c_fails)}): {c_fails[:3]}')
        self.assertEqual(cpp_fails, [], f'C++17 -Werror header failures ({len(cpp_fails)}): {cpp_fails[:3]}')

    def test_freestanding_cpp17_module_builds_with_sdk_headers(self) -> None:
        if not (shutil.which('clang') and shutil.which('ld.lld')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang + ld.lld required for AArch64 C++17 module build')
            self.skipTest('LLVM clang + ld.lld required for AArch64 C++17 module build')

        with tempfile.TemporaryDirectory(prefix='fenestra-cpp17-mod-') as tmp:
            td = Path(tmp)
            mod_cpp = td / 'cpp17_sdk_mod.cpp'
            mod_cpp.write_text(
                '#include "fenestra_sdk.h"\n'
                '#include "fenestra_bus_sdk.h"\n'
                '#include "fenestra_canvas.h"\n'
                '#include "fenestra_critical_sdk.h"\n'
                '#include "fenestra_document_sdk.h"\n'
                '#include "fenestra_extensions_sdk.h"\n'
                '#include "fenestra_mmu_sdk.h"\n'
                '#include "fenestra_mutex_sdk.h"\n'
                '#include "fenestra_native_sdk.h"\n'
                '#include "fenestra_semaphore_sdk.h"\n'
                '#include "fenestra_tasks_sdk.h"\n'
                '#include "fenestra_ui_list_sdk.h"\n'
                '\n'
                'static FxSdkClient g_client = {0u, 0u};\n'
                'extern "C" int fenestra_module_entry(const FxServiceModule *api) {\n'
                '    uint8_t yyuv[34] = {0};\n'
                '    uint8_t alpha[16] = {0};\n'
                '    FxCanvas cv = {4u, 2u, yyuv, alpha, 17u, 4u};\n'
                '    if (fx_canvas_valid(&cv)) fx_clear(&cv, 0x204060u);\n'
                '    uint8_t g = fx_glyph(\'A\', 0u);\n'
                '    if (!api) return (int)g;\n'
                '    (void)fx_sdk_memory_allocate(&g_client, api, 1u, 64u, 0u);\n'
                '    (void)fx_sdk_bus_poll(&g_client, api, 1u, 2u);\n'
                '    (void)fx_sdk_log_write(&g_client, api, 1u, 1u, "ok");\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8',
            )
            out_dir = td / 'out_cpp17'
            cmd = [
                sys.executable, '-B', str(ROOT / 'host/build_sdk_module.py'),
                str(mod_cpp), '--id', 'cpp17_sdk_mod', '--portable',
                '--output-dir', str(out_dir),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertTrue((out_dir / 'cpp17_sdk_mod.wlm').is_file())

    def test_exported_sdk_extern_link_closure_has_no_orphans(self) -> None:
        # 1) Every non-static fx_* declaration across all 63 PUBLIC_SDK_HEADERS must be defined in src/.
        decls: dict[str, list[str]] = {}
        for rel in export_sdk.PUBLIC_SDK_HEADERS:
            for name in _extract_top_level_fx_decls(ROOT / rel):
                decls.setdefault(name, []).append(rel)

        defined: set[str] = set()
        for p in (ROOT / 'src').rglob('*'):
            if p.suffix in ('.c', '.inc'):
                # test-quality: allow-static-contract (orphan SDK extern symbol definition scan across src/)
                txt = re.sub(r'/\*.*?\*/', '', p.read_text(encoding='utf-8', errors='replace'), flags=re.S)
                for m in re.finditer(r'\b(fx_[a-zA-Z0-9_]+)\s*\([^;{}]*\)\s*\{', txt):
                    defined.add(m.group(1))
            elif p.suffix == '.S':
                # test-quality: allow-static-contract (orphan SDK extern .global symbol scan across .S)
                txt = p.read_text(encoding='utf-8', errors='replace')
                for m in re.finditer(r'\.global\s+(fx_[a-zA-Z0-9_]+)', txt):
                    defined.add(m.group(1))

        orphans = {k: v for k, v in sorted(decls.items()) if k not in defined}
        self.assertEqual(orphans, {}, f'Orphan SDK extern declarations without definitions: {orphans}')
        self.assertNotIn('fx_video_plan', decls)

        # 2) Real AArch64 compile + ld.lld --no-undefined link closure of all 10 exported SDK .c libraries.
        clang = shutil.which('clang')
        lld = shutil.which('ld.lld')
        if not (clang and lld):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang + ld.lld required for SDK library link closure test')
            self.skipTest('LLVM clang + ld.lld required for SDK library link closure test')

        sdk_lib_headers = (
            'include/fenestra_memory.h',
            'include/fenestra_stream.h',
            'include/fenestra_audio.h',
            'include/fenestra_frame_broker.h',
            'include/fenestra_hud.h',
            'include/fenestra_sha256.h',
            'include/fenestra_overlay_ranges.h',
            'include/fenestra_capture.h',
            'include/fenestra_records.h',
            'include/fenestra_video_configuration.h',
        )
        sdk_syms: list[str] = ['fx_sha256']
        for rel in sdk_lib_headers:
            for sym in _extract_top_level_fx_decls(ROOT / rel):
                if sym not in sdk_syms:
                    sdk_syms.append(sym)
        sdk_c_files = sorted(f for f in export_sdk.FILES if f.endswith('.c'))

        with tempfile.TemporaryDirectory(prefix='fenestra-sdk-link-') as tmp:
            td = Path(tmp)
            probe_c = td / 'sdk_link_probe.c'
            lines = ['#include "fenestra.h"']
            lines += [f'#include "{rel.split("/", 1)[1]}"' for rel in sdk_lib_headers]
            lines.append('const void * const fx_sdk_probe_refs[] = {')
            for sym in sdk_syms:
                lines.append(f'    (const void *)(uintptr_t)&{sym},')
            lines.append('};')
            lines.append('void _start(void) { (void)fx_sdk_probe_refs; }')
            probe_c.write_text('\n'.join(lines) + '\n', encoding='utf-8')

            cflags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                '-ffreestanding', '-fno-builtin', '-mstrict-align',
                '-mgeneral-regs-only', '-fpie', '-DFX_FREESTANDING=1',
                '-I', str(ROOT / 'include'), '-Wall', '-Wextra', '-Werror',
            ]
            objs: list[Path] = []
            for idx, src in enumerate([probe_c, *(ROOT / f for f in sdk_c_files)]):
                obj = td / f'u{idx}.o'
                r = subprocess.run([*cflags, '-c', str(src), '-o', str(obj)],
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, f'Compile failed for {src}: {r.stderr}')
                objs.append(obj)
            out_elf = td / 'sdk_closure.elf'
            lnk = subprocess.run(
                [lld, '-m', 'aarch64elf', '-pie', '--no-dynamic-linker', '--no-undefined',
                 '-e', '_start', *map(str, objs), '-o', str(out_elf)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(lnk.returncode, 0, f'SDK link closure failed: {lnk.stderr}')

    def test_canvas_clear_odd_stride_alignment_ub_and_glyphs(self) -> None:
        clang = shutil.which('clang')
        clangxx = shutil.which('clang++')
        if not (clang and clangxx):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('clang and clang++ required for alignment sanitizer canvas test')
            self.skipTest('clang and clang++ required for alignment sanitizer canvas test')

        test_src = r'''
#include "fenestra_canvas.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int check_clear_case(uint32_t width, uint32_t height, uint32_t color_stride, uint32_t base_offset) {
    uint8_t raw[1024];
    uint8_t alpha[256];
    memset(raw, 0xA5, sizeof(raw));
    memset(alpha, 0x5A, sizeof(alpha));
    uint8_t *buf = raw + 16u + base_offset;
    FxCanvas c;
    c.width = width;
    c.height = height;
    c.yyuv = buf;
    c.alpha = alpha;
    c.color_stride = color_stride;
    c.alpha_stride = width;
    if (!fx_canvas_valid(&c)) {
        fprintf(stderr, "fx_canvas_valid rejected valid canvas stride=%u\n", color_stride);
        return 1;
    }
    uint32_t rgb = 0x336699u;
    uint32_t packed = fx_yyuv(rgb);
    uint8_t exp[4] = {
        (uint8_t)(packed & 0xffu),
        (uint8_t)((packed >> 8) & 0xffu),
        (uint8_t)((packed >> 16) & 0xffu),
        (uint8_t)((packed >> 24) & 0xffu),
    };
    fx_clear(&c, rgb);

    for (uint32_t i = 0; i < 16u + base_offset; ++i) {
        if (raw[i] != 0xA5u) {
            fprintf(stderr, "pre-canary corrupted at %u\n", i);
            return 2;
        }
    }
    for (uint32_t y = 0; y < height; ++y) {
        const uint8_t *row = buf + (uint64_t)y * color_stride;
        for (uint32_t x = 0; x < width / 2u; ++x) {
            for (uint32_t b = 0; b < 4u; ++b) {
                if (row[x * 4u + b] != exp[b]) {
                    fprintf(stderr, "pixel mismatch y=%u x=%u b=%u got=%02x exp=%02x\n",
                            y, x, b, row[x * 4u + b], exp[b]);
                    return 3;
                }
            }
        }
        for (uint32_t pad = width * 2u; pad < color_stride; ++pad) {
            if (row[pad] != 0xA5u) {
                fprintf(stderr, "stride padding corrupted y=%u pad=%u\n", y, pad);
                return 4;
            }
        }
    }
    uint32_t used_end = 16u + base_offset + height * color_stride;
    for (uint32_t i = used_end; i < sizeof(raw); ++i) {
        if (raw[i] != 0xA5u) {
            fprintf(stderr, "post-canary corrupted at %u\n", i);
            return 5;
        }
    }
    return 0;
}

int main(void) {
    /* Odd stride (17) and 2-byte stride (18) and unaligned base (+1, +2, +3): all valid per fx_canvas_valid */
    if (check_clear_case(8u, 4u, 17u, 0u) != 0) return 10;
    if (check_clear_case(8u, 4u, 18u, 0u) != 0) return 11;
    if (check_clear_case(8u, 4u, 16u, 1u) != 0) return 12;
    if (check_clear_case(8u, 4u, 17u, 3u) != 0) return 13;

    /* Golden glyph checks across uppercase, lowercase, digits, symbols, and out-of-range rows */
    if (fx_glyph('A', 0u) != 14u || fx_glyph('A', 3u) != 31u || fx_glyph('A', 6u) != 17u) return 20;
    if (fx_glyph('Z', 0u) != 31u || fx_glyph('Z', 6u) != 31u) return 21;
    if (fx_glyph('0', 0u) != 14u || fx_glyph('9', 6u) != 14u) return 22;
    if (fx_glyph('a', 2u) != 14u || fx_glyph('z', 6u) != 31u) return 23;
    if (fx_glyph('*', 3u) != 31u || fx_glyph('#', 2u) != 31u || fx_glyph(':', 1u) != 12u) return 24;
    if (fx_glyph(' ', 0u) != 0u || fx_glyph('A', 7u) != 0u || fx_glyph('A', 99u) != 0u) return 25;
    if (fx_glyph((char)0xC1, 0u) != fx_glyph('A', 0u)) return 26;
    puts("CANVAS_OK");
    return 0;
}
'''

        with tempfile.TemporaryDirectory(prefix='fenestra-canvas-ub-') as tmp:
            td = Path(tmp)
            for lang, cc, ext, std_flags in (
                ('c11', clang, '.c', ['-std=c11']),
                ('cpp17', clangxx, '.cpp', ['-std=c++17']),
            ):
                src = td / f'canvas_test{ext}'
                exe = td / f'canvas_test_{lang}{".exe" if os.name == "nt" else ""}'
                src.write_text(test_src, encoding='utf-8')
                comp = subprocess.run(
                    [
                        cc, *std_flags, '-O2', '-Wall', '-Wextra', '-Werror',
                        '-D_CRT_SECURE_NO_WARNINGS',
                        '-fsanitize=alignment,undefined', '-fsanitize-trap=alignment,undefined',
                        '-I', str(ROOT / 'include'), str(src), '-o', str(exe),
                    ],
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(comp.returncode, 0, f'{lang} compile failed: {comp.stderr}')
                run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 0, f'{lang} canvas run failed (rc={run.returncode}): {run.stderr}')
                self.assertIn('CANVAS_OK', run.stdout)

    def test_period_ms_and_budget_ms_cli_in_tree_and_exported_sdk(self) -> None:
        """Wave 7B (R279-281): --period-ms (8..5000) and --budget-ms (10..2000) in fenestra.py module & build_module.py."""
        if not (shutil.which('clang') and shutil.which('ld.lld')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang + ld.lld required for module build CLI test')
            self.skipTest('LLVM clang + ld.lld required for module build CLI test')

        with tempfile.TemporaryDirectory(prefix='fenestra-sched-cli-') as tmp:
            td = Path(tmp)
            mod_c = td / 'sched_mod.c'
            mod_c.write_text(
                '#include "fenestra_sdk.h"\n'
                'int fenestra_module_entry(const FxServiceModule *api) { return api ? 0 : -1; }\n',
                encoding='utf-8',
            )

            # 1) In-tree `python fenestra.py module` with valid hints
            out1 = td / 'out_in_tree'
            r1 = subprocess.run(
                [
                    sys.executable, '-B', str(ROOT / 'fenestra.py'), 'module',
                    str(mod_c), '--id', 'sched_mod', '--portable',
                    '--period-ms', '16', '--budget-ms', '250',
                    '--output-dir', str(out1),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            wlm1 = (out1 / 'sched_mod.wlm').read_bytes()
            pf1 = module_header.validate_package(wlm1, module_header.PORTABLE_IDENTITY)
            self.assertEqual(pf1['period_ms'], 16)
            self.assertEqual(pf1['budget_ms'], 250)
            self.assertTrue(pf1['header_flags'] & module_header.HEADER_FLAG_SCHEDULE)
            rep1 = json.loads((out1 / 'module.json').read_text(encoding='utf-8'))
            self.assertEqual(rep1['preflight']['period_ms'], 16)
            self.assertEqual(rep1['preflight']['budget_ms'], 250)

            # 2) Boundary min & max values
            for label, p_val, b_val in (('min', 8, 10), ('max', 5000, 2000)):
                out_b = td / f'out_{label}'
                rb = subprocess.run(
                    [
                        sys.executable, '-B', str(ROOT / 'fenestra.py'), 'module',
                        str(mod_c), '--id', f'sched_{label}', '--portable',
                        '--period-ms', str(p_val), '--budget-ms', str(b_val),
                        '--output-dir', str(out_b),
                    ],
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
                pfb = module_header.validate_package(
                    (out_b / f'sched_{label}.wlm').read_bytes(),
                    module_header.PORTABLE_IDENTITY,
                )
                self.assertEqual(pfb['period_ms'], p_val)
                self.assertEqual(pfb['budget_ms'], b_val)

            # 3) Exported standalone SDK `build_module.py`
            sdk_dir = td / 'exported_sdk'
            export_sdk.export(sdk_dir)
            out_sdk = td / 'out_exported_sdk'
            r_sdk = subprocess.run(
                [
                    sys.executable, '-B', str(sdk_dir / 'build_module.py'),
                    str(mod_c), '--id', 'sched_sdk', '--portable',
                    '--period-ms', '20', '--budget-ms', '150',
                    '--output-dir', str(out_sdk),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r_sdk.returncode, 0, r_sdk.stdout + r_sdk.stderr)
            pfs = module_header.validate_package(
                (out_sdk / 'sched_sdk.wlm').read_bytes(),
                module_header.PORTABLE_IDENTITY,
            )
            self.assertEqual(pfs['period_ms'], 20)
            self.assertEqual(pfs['budget_ms'], 150)

            # 4) Out-of-range scheduling hints must fail closed
            for bad_args in (
                ['--period-ms', '0'],
                ['--period-ms', '7'],
                ['--period-ms', '5001'],
                ['--budget-ms', '0'],
                ['--budget-ms', '9'],
                ['--budget-ms', '2001'],
            ):
                r_bad = subprocess.run(
                    [
                        sys.executable, '-B', str(ROOT / 'fenestra.py'), 'module',
                        str(mod_c), '--id', 'sched_bad', '--portable',
                        *bad_args, '--output-dir', str(td / 'out_bad'),
                    ],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertNotEqual(r_bad.returncode, 0, f'Expected rejection for {bad_args}')


if __name__ == '__main__':
    unittest.main()
