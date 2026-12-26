#!/usr/bin/env python3
"""Whole-Repository Strict `-O2` Line/Branch & AArch64 Unicorn DWARF Coverage Tool.

Computes a zero-blind-spot, anti-shrinking-denominator coverage ledger over the
entire Fenestra v3 codebase:
  1. True Whole-File Strict `-O2` Denominator: compiles every host-compilable
     `src/*.c`, `src/platform/common/*.c`, and `linux/*.c` translation unit with
     `gcc -std=c11 -O2 --coverage -c` (without `--gc-sections`), extracting every
     instrumented line and branch from `gcov -j -b` so unreferenced functions or
     unlinked files can never shrink the denominator.
  2. Unified Parallel `-O2` Execution Harvest (`gcov -j -b` lines + branches):
     - Runs all active R544 independent C regression fixtures in `/dev/shm`.
     - Runs all C-compiling `tests/test_*.py` suites in parallel workers, capturing
       both POSIX/WSL `gcc` test binaries and host `clang`/`gcc` x86_64 C test
       binaries under strict `gcc -O2 --coverage -fprofile-update=atomic`.
  3. Separate Tier-2 AArch64 ELF `-O1 -g` Unicorn DWARF Harvest (`llvm-addr2line`):
     - Instruments Unicorn `Uc.emu_start` across AArch64 emulation suites to
       measure executed DWARF source lines in AArch64-assembly modules
       (`src/platform/common/port_*.c`, camera `src/platform/*/*.c`,
       `src/native_hook_pages.c`, `src/native_ui_dispatch.c`, `src/card_boot_*.c`),
       keeping Tier-2 DWARF strictly separate from Tier-1 `-O2` metrics.
  4. Emits structured JSON and Markdown ledgers with `physical_qualified: false`
     explicit at top level.
"""
from __future__ import annotations

import argparse
import atexit
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid


FROZEN_BOOT_FILES = frozenset({
    'src/card_boot_entry.c',
    'src/card_boot_native.c',
    'src/card_boot_sd.c',
    'src/card_boot_cfexpress.c',
    'src/card_port_install.c',
})

CORE_AARCH64_ASM_FILES = frozenset({
    'src/native_hook_pages.c',
    'src/native_rtos_monitor.c',
    'src/native_ui_dispatch.c',
    'src/platform_native.c',
})

PORT_COMMON_HOST_O2_FILES = frozenset({
    'src/platform/common/port_about_ui.c',
    'src/platform/common/port_address_space.c',
    'src/platform/common/port_card.c',
    'src/platform/common/port_module_stage.c',
    'src/platform/common/port_module_ui.c',
    'src/platform/common/port_ptp_shell.c',
    'src/platform/common/port_safe_format_glue.c',
    'src/platform/common/port_services.c',
    'src/platform/common/port_task.c',
})


def _normalize_rel_path(raw_file: str, repo_root: Path) -> str | None:
    s = raw_file.replace('\\', '/')
    root_posix = str(repo_root.resolve()).replace('\\', '/')
    if root_posix in s:
        idx = s.find(root_posix)
        rel = s[idx + len(root_posix):].lstrip('/')
        if rel.startswith(('src/', 'include/', 'linux/')):
            return rel
    m = re.search(r'(?:^|/)(?:source/)?((?:src|include|linux)/[A-Za-z0-9_./-]+\.[ch])$', s)
    if m:
        cand = m.group(1)
        if (repo_root / cand).is_file():
            return cand
    return None


def _merge_gcov_json_obj(
    data: dict,
    repo_root: Path,
    line_counts: dict[str, dict[int, int]],
    branch_counts: dict[str, dict[str, int]],
) -> None:
    for fobj in data.get('files', []):
        rel = _normalize_rel_path(fobj.get('file', ''), repo_root)
        if not rel:
            continue
        lmap = line_counts.setdefault(rel, {})
        bmap = branch_counts.setdefault(rel, {})
        for line in fobj.get('lines', []):
            if line.get('unexecuted_block') is None and 'line_number' not in line:
                continue
            ln = int(line['line_number'])
            cnt = int(line.get('count', 0))
            lmap[ln] = lmap.get(ln, 0) + cnt
            for b_idx, br in enumerate(line.get('branches', [])):
                bkey = f'{ln}:{b_idx}'
                bcnt = int(br.get('count', 0))
                bmap[bkey] = bmap.get(bkey, 0) + bcnt


def _harvest_gcov_dir_in_posix(nr, posix_dir: str, repo_root: Path,
                               line_counts: dict[str, dict[int, int]],
                               branch_counts: dict[str, dict[str, int]]) -> int:
    """Run gcov -j -b over every .gcno in posix_dir; return the number of .gcda files actually present
    (a real execution signal, unlike counting successful compiles)."""
    py_harvest = (
        "import glob, gzip, json, os, subprocess, sys\n"
        "d = sys.argv[1]\n"
        "if not os.path.isdir(d): sys.stdout.write(json.dumps({'gcda': 0, 'blobs': []})); sys.exit(0)\n"
        "os.chdir(d)\n"
        "gcdas = glob.glob('**/*.gcda', recursive=True)\n"
        "gcnos = sorted(glob.glob('**/*.gcno', recursive=True))\n"
        "for g in gcnos:\n"
        "    subprocess.run(['gcov', '-j', '-b', '-o', os.path.dirname(g) or '.', g],\n"
        "                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "out = []\n"
        "for gz in sorted(glob.glob('*.gcov.json.gz')):\n"
        "    with gzip.open(gz, 'rt', encoding='utf-8', errors='replace') as fh:\n"
        "        out.append(json.load(fh))\n"
        "sys.stdout.write(json.dumps({'gcda': len(gcdas), 'blobs': out}))\n"
    )
    r = nr.run_cmd(['python3', '-B', '-c', py_harvest, posix_dir], capture_output=True, text=True, timeout=180)
    if r.returncode != 0 or not r.stdout.strip():
        return 0
    parsed = json.loads(r.stdout)
    for item in parsed['blobs']:
        _merge_gcov_json_obj(item, repo_root, line_counts, branch_counts)
    return int(parsed['gcda'])


def _run_worker_module(repo_root: Path, module_name: str, out_json: Path, tmp_dir: Path) -> int:
    """In-process worker that runs one test_*.py module while harvesting strict -O2 gcov + Unicorn DWARF."""
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['FENESTRA_TEST_ROOT'] = str(repo_root)
    os.environ['FENESTRA_TMP_DIR'] = str(tmp_dir)
    os.environ['TEMP'] = str(tmp_dir)
    os.environ['TMP'] = str(tmp_dir)
    os.environ.pop('FENESTRA_REQUIRE_SANITIZERS', None)

    tests_dir = repo_root / 'tests'
    sys.path.insert(0, str(tests_dir))
    sys.path.insert(0, str(repo_root / 'host'))
    sys.path.insert(0, str(repo_root))

    import _native_runner as nr

    tag = f'fx-wcov-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    posix_base = f'/dev/shm/{tag}'
    nr.run_cmd(['mkdir', '-p', posix_base], capture_output=True, timeout=30)

    line_counts: dict[str, dict[int, int]] = {}
    branch_counts: dict[str, dict[str, int]] = {}
    arm_pcs: dict[str, set[int]] = {}
    arm_elfs: list[Path] = []
    build_seq = 0
    posix_cov_bins: list[str] = []
    posix_exe_recipes: dict[str, tuple[str, str]] = {}
    host_exe_recipes: dict[str, tuple[list[Path], list[Path], list[str]]] = {}

    orig_run_cmd = nr.run_cmd
    orig_subproc_run = subprocess.run

    def _is_mutant_build(args_list: list[str]) -> bool:
        return any(
            re.search(r'(?:^|[/\\_-])(?:mut(?:ant)?|bad|bug|broken|vuln|neg)(?:[_.-]|$)', str(x), re.I)
            for x in args_list
        )

    def _strip_for_o2_cov(args: list[str], bdir: str, cov_elf: str) -> tuple[str, list[str]] | None:
        """Build a sidecar gcc -O2 --coverage command from a test's own gcc link command:
        - Never mutates the test's own binary in-place (preserving its ASan/UBSan/-Werror checks).
        - Skips mutant/negative-control builds so mutated sources never enter the coverage ledger.
        - Strips -fsanitize=address/undefined (which otherwise inject unreachable UBSan trap lines
          into .gcno and inflate both line and branch denominators).
        - Preserves -fsanitize-coverage=trace-pc and -DFX_FAULT_ENABLE_TRACE_PC=1.
        - Forces .gcno/.gcda into bdir via -dumpdir so test temp-dir cleanup never deletes coverage data."""
        if not args or args[0] not in ('gcc', 'cc'):
            return None
        if any(f in args for f in ('-fsyntax-only', '-E', '-S', '-c', '-shared', '-fsanitize=thread')):
            return None
        if any(a.startswith('--target=aarch64') for a in args):
            return None
        if '-o' not in args or _is_mutant_build(args):
            return None
        oidx = args.index('-o')
        if oidx + 1 >= len(args):
            return None
        orig_exe = str(args[oidx + 1])
        new_args: list[str] = []
        i = 1
        while i < len(args):
            a = str(args[i])
            if a == '-o' and i + 1 < len(args):
                new_args.extend(['-o', cov_elf])
                i += 2
                continue
            if a not in ('-O0', '-O1', '-O2', '-O3', '-Os', '-Og', '-fno-sanitize-recover=all') and not a.startswith('-fsanitize='):
                new_args.append(a)
            i += 1
        return orig_exe, [
            'gcc', '-O2', '--coverage', '-fprofile-update=atomic', '-Wno-error',
            '-dumpdir', bdir.rstrip('/') + '/', *new_args,
        ]

    def wrapped_run_cmd(args: list[str], **kwargs):
        nonlocal build_seq
        res = orig_run_cmd(args, **kwargs)
        if res.returncode != 0 or not args:
            return res
        s_args = [str(x) for x in args]
        bdir = f'{posix_base}/b{build_seq + 1:04d}'
        cov_elf = f'{bdir}/posix_mirror.elf'
        built = _strip_for_o2_cov(s_args, bdir, cov_elf)
        if built is not None:
            orig_exe, cov_cmd = built
            build_seq += 1
            orig_run_cmd(['mkdir', '-p', bdir], capture_output=True, timeout=30)
            nr._sync_staged_args(nr._rewrite_tool_args(cov_cmd))
            comp = orig_run_cmd(cov_cmd, capture_output=True, text=True, timeout=180)
            if comp.returncode == 0:
                posix_exe_recipes[orig_exe] = (bdir, cov_elf)
            return res
        # Check if this command executed a tracked POSIX test binary (with or without env/asan prefix)
        for idx, tok in enumerate(s_args):
            if tok in posix_exe_recipes:
                m_bdir, m_elf = posix_exe_recipes[tok]
                r2 = orig_run_cmd([m_elf, *s_args[idx + 1:]], capture_output=True, text=True, timeout=180)
                if r2.returncode == 0 and m_bdir not in posix_cov_bins:
                    posix_cov_bins.append(m_bdir)
                break
        return res

    def wrapped_subproc_run(cmd, *pargs, **kwargs):
        nonlocal build_seq
        run_cmd_actual = cmd
        if isinstance(cmd, (list, tuple)) and cmd:
            s_pre = [str(x) for x in cmd]
            b0_pre = s_pre[0].replace('\\', '/').rsplit('/', 1)[-1].lower()
            if (
                b0_pre in ('clang', 'clang.exe')
                and any(x.startswith('--target=aarch64') for x in s_pre)
                and '-g' not in s_pre
                and not any(x in s_pre for x in ('-E', '-fsyntax-only'))
            ):
                run_cmd_actual = [cmd[0], '-g', *cmd[1:]]
        res = orig_subproc_run(run_cmd_actual, *pargs, **kwargs)
        if not isinstance(cmd, (list, tuple)) or not cmd:
            return res
        c0 = str(cmd[0]).replace('\\', '/')
        base0 = c0.rsplit('/', 1)[-1].lower()

        # Track AArch64 ELF debug builds for Tier-2 Unicorn DWARF resolution. Tests build ELFs inside
        # their own TemporaryDirectory (deleted before addr2line runs), so snapshot each ELF now.
        if base0 in ('clang', 'clang.exe', 'ld.lld', 'ld.lld.exe') and '-o' in [str(x) for x in run_cmd_actual]:
            s_cmd = [str(x) for x in run_cmd_actual]
            oidx = s_cmd.index('-o')
            if oidx + 1 < len(s_cmd):
                out_p = Path(s_cmd[oidx + 1])
                if not out_p.is_absolute():
                    out_p = Path(kwargs.get('cwd') or os.getcwd()) / out_p
                if out_p.is_file() and out_p.suffix in ('.elf', '.out', ''):
                    if '-g' in s_cmd or base0.startswith('ld.lld'):
                        snap_dir = tmp_dir / 'arm_elf_snapshots'
                        snap_dir.mkdir(parents=True, exist_ok=True)
                        snap = snap_dir / f'e{len(arm_elfs):04d}.elf'
                        shutil.copy2(out_p, snap)
                        arm_elfs.append(snap)

        # Intercept host clang/gcc x86_64 C test compilations -> mirror into strict GCC -O2 --coverage
        if base0 in ('clang', 'clang.exe', 'gcc', 'gcc.exe') and res.returncode == 0:
            s_cmd = [str(x) for x in cmd]
            if (
                '-o' in s_cmd
                and not _is_mutant_build(s_cmd)
                and not any(x in s_cmd for x in ('-fsyntax-only', '-E', '-S', '-c', '-shared', 'c++'))
                and not any(x.startswith('--target=') for x in s_cmd)
                and not any(x.endswith(('.cpp', '.cc', '.cxx', '.dll', '.so')) for x in s_cmd)
            ):
                oidx = s_cmd.index('-o')
                if oidx + 1 < len(s_cmd):
                    exe_key = str(Path(s_cmd[oidx + 1]).resolve())
                    c_files: list[Path] = []
                    inc_dirs: list[Path] = []
                    defs: list[str] = []
                    cwd_p = Path(kwargs.get('cwd') or os.getcwd())
                    i = 1
                    while i < len(s_cmd):
                        tok = s_cmd[i]
                        if tok == '-o':
                            i += 2
                            continue
                        if tok == '-I' and i + 1 < len(s_cmd):
                            inc_dirs.append((cwd_p / s_cmd[i + 1]).resolve())
                            i += 2
                            continue
                        if tok.startswith('-I') and len(tok) > 2:
                            inc_dirs.append((cwd_p / tok[2:]).resolve())
                            i += 1
                            continue
                        if tok == '-D' and i + 1 < len(s_cmd):
                            defs.append(f'-D{s_cmd[i + 1]}')
                            i += 2
                            continue
                        if tok.startswith('-D'):
                            defs.append(tok)
                            i += 1
                            continue
                        if tok.endswith('.c'):
                            cp = (cwd_p / tok).resolve()
                            if cp.is_file():
                                c_files.append(cp)
                        i += 1
                    if c_files:
                        host_exe_recipes[exe_key] = (c_files, inc_dirs, defs)
            return res

        # Mirror execution of host-compiled C binary under strict POSIX GCC -O2 --coverage
        try:
            cand_key = str(Path(c0).resolve())
        except OSError:
            cand_key = ''
        if cand_key in host_exe_recipes and res.returncode == 0:
            c_files, inc_dirs, defs = host_exe_recipes[cand_key]
            build_seq += 1
            bdir = f'{posix_base}/h{build_seq:04d}'
            orig_run_cmd(['mkdir', '-p', bdir], capture_output=True, timeout=30)
            cov_elf = f'{bdir}/host_mirror.elf'
            gcmd = [
                'gcc', '-std=c11', '-O2', '--coverage', '-fprofile-update=atomic', '-Wno-error',
                '-dumpdir', bdir.rstrip('/') + '/',
                '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                *defs,
            ]
            for inc in inc_dirs:
                if inc.exists():
                    gcmd.extend(['-I', nr.to_runner_path(inc)])
            valid_c = [nr.to_runner_path(cf_p) for cf_p in c_files if cf_p.is_file()]
            if valid_c:
                gcmd.extend(valid_c)
                gcmd.extend(['-pthread', '-lm', '-o', cov_elf])
                nr._sync_staged_args(nr._rewrite_tool_args(gcmd))
                comp = orig_run_cmd(
                    [
                        'python3', '-B', '-c',
                        'import os,sys; os.chdir(sys.argv[1]); os.execvp(sys.argv[2], sys.argv[2:])',
                        bdir, *gcmd,
                    ],
                    capture_output=True, text=True, timeout=120,
                )
                if comp.returncode == 0:
                    run_args = [cov_elf]
                    for raw_a in cmd[1:]:
                        sa = str(raw_a)
                        pa = Path(sa)
                        if len(sa) >= 2 and sa[1] == ':' and pa.exists():
                            run_args.append(nr.to_runner_path(pa))
                        else:
                            run_args.append(sa)
                    r2 = orig_run_cmd(run_args, capture_output=True, text=True, timeout=120)
                    if r2.returncode == 0:
                        posix_cov_bins.append(bdir)
        return res

    nr.run_cmd = wrapped_run_cmd
    subprocess.run = wrapped_subproc_run

    # Optional Tier-2 Unicorn PC hook when unicorn is installed
    try:
        import unicorn as uc  # type: ignore
        orig_emu_start = uc.Uc.emu_start

        def wrapped_emu_start(self_uc, begin, until, timeout=0, count=0):
            pcs: set[int] = set()
            def _hook_block(_u, address, size, _user_data):
                base_a = int(address)
                span_b = max(4, min(4096, int(size) if size else 4))
                for off in range(0, span_b, 4):
                    pcs.add(base_a + off)
            h = self_uc.hook_add(uc.UC_HOOK_BLOCK, _hook_block)
            try:
                return orig_emu_start(self_uc, begin, until, timeout=timeout, count=count)
            finally:
                try:
                    self_uc.hook_del(h)
                except Exception:
                    pass
                for elf_p in list(arm_elfs)[-1:]:
                    if elf_p.is_file():
                        arm_pcs.setdefault(str(elf_p), set()).update(pcs)

        uc.Uc.emu_start = wrapped_emu_start
    except ImportError:
        pass

    test_ok = False
    test_summary = ''
    gcda_total = 0
    try:
        mod = __import__(module_name)
        # Keep any imported reference to run_cmd hooked too!
        if hasattr(mod, 'run_cmd'):
            setattr(mod, 'run_cmd', wrapped_run_cmd)
        suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
        import io as _io
        buf = _io.StringIO()
        runner = unittest.TextTestRunner(stream=buf, verbosity=0)
        result = runner.run(suite)
        test_ok = result.wasSuccessful()
        test_summary = f'ran={result.testsRun} fail={len(result.failures)} err={len(result.errors)}'

        # Harvest all strict -O2 gcov directories accumulated by this worker
        for bdir in posix_cov_bins:
            gcda_total += _harvest_gcov_dir_in_posix(nr, bdir, repo_root, line_counts, branch_counts)
    finally:
        nr.run_cmd = orig_run_cmd
        subprocess.run = orig_subproc_run
        orig_run_cmd(['rm', '-rf', posix_base], capture_output=True, timeout=60)

    # Resolve Tier-2 Unicorn PCs via FENESTRA_ADDR2LINE / llvm-addr2line / llvm-symbolizer / GNU addr2line
    arm_lines: dict[str, set[int]] = {}
    force_sym = os.environ.get('FENESTRA_FORCE_LLVM_SYMBOLIZER') == '1'
    addr2line = '' if force_sym else (
        os.environ.get('FENESTRA_ADDR2LINE', '').strip()
        or shutil.which('llvm-addr2line')
        or ''
    )
    clang_path = shutil.which('clang')
    if not addr2line and not force_sym and clang_path:
        cp = Path(clang_path).resolve()
        sib = cp.with_name('llvm-addr2line' + cp.suffix)
        if sib.is_file():
            addr2line = str(sib)
    llvm_sym = ''
    if not addr2line:
        llvm_sym = shutil.which('llvm-symbolizer') or ''
        if not llvm_sym and clang_path:
            cp = Path(clang_path).resolve()
            sib_sym = cp.with_name('llvm-symbolizer' + cp.suffix)
            if sib_sym.is_file():
                llvm_sym = str(sib_sym)
    if not addr2line and not llvm_sym and not force_sym:
        addr2line = shutil.which('aarch64-linux-gnu-addr2line') or shutil.which('addr2line') or ''
    if arm_pcs:
        for elf_str, pcs in arm_pcs.items():
            elf_p = Path(elf_str)
            if not pcs or not elf_p.is_file():
                continue
            hex_addrs = '\n'.join(f'0x{pc:x}' for pc in sorted(pcs)) + '\n'
            if addr2line:
                r = orig_subproc_run(
                    [addr2line, '-e', str(elf_p)],
                    input=hex_addrs, capture_output=True, text=True, timeout=60,
                )
            elif llvm_sym:
                r = orig_subproc_run(
                    [llvm_sym, '--output-style=GNU', '--functions=none', '--no-inlines', f'--obj={elf_p}'],
                    input=hex_addrs, capture_output=True, text=True, timeout=60,
                )
            else:
                elf_runner = nr.to_runner_path(elf_p)
                nr._sync_staged_args([elf_runner])
                r = orig_run_cmd(
                    ['addr2line', '-e', elf_runner],
                    input=hex_addrs, capture_output=True, text=True, timeout=60,
                )
            if r.returncode == 0:
                for ln_txt in r.stdout.splitlines():
                    if ':' not in ln_txt:
                        continue
                    fpart, lpart = ln_txt.rsplit(':', 1)
                    lnum_m = re.match(r'^(\d+)', lpart.strip())
                    if not lnum_m:
                        continue
                    lnum = int(lnum_m.group(1))
                    if lnum <= 0:
                        continue
                    rel = _normalize_rel_path(fpart.strip(), repo_root)
                    if rel:
                        arm_lines.setdefault(rel, set()).add(lnum)

    payload = {
        'module': module_name,
        'test_ok': test_ok,
        'test_summary': test_summary,
        'o2_binaries_harvested': len(posix_cov_bins),
        'gcda_files_harvested': gcda_total,
        'arm_elfs_tracked': len(arm_elfs),
        'arm_pcs_total': sum(len(s) for s in arm_pcs.values()),
        'addr2line': bool(addr2line or llvm_sym),
        'line_counts': {f: {str(k): v for k, v in sorted(m.items())} for f, m in sorted(line_counts.items())},
        'branch_counts': {f: dict(sorted(m.items())) for f, m in sorted(branch_counts.items())},
        'arm_dwarf_lines': {f: sorted(s) for f, s in sorted(arm_lines.items())},
    }
    out_json.write_text(json.dumps(payload) + '\n', encoding='utf-8', newline='\n')
    return 0


def _build_port_denom_headers(repo_root: Path) -> tuple[str, str]:
    """Synthesize platform_port_profile.h and card_port_generated_data.h from in-repo PROFILES['zr_c110']
    so all 9 host-compilable src/platform/common/port_*.c files compile cleanly for whole-file -O2 denominators."""
    sys.path.insert(0, str(repo_root / 'host'))
    from platform_profiles import PROFILES, boot_filename, port_target_tag

    p = PROFILES['zr-c110']
    tag = 'ZR0110'
    boot_drive = p.get('boot_drive', 'B')
    rec_id = int(p['sha256'][:8], 16)
    ddr_min, ddr_max = p.get('ddr_range', (0x40000000, 0xC0000000))
    port_cfg = p.get('port', {})
    port_lines = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_TARGET_TAG ' + json.dumps(tag),
        '#define FX_TARGET_MODEL ' + json.dumps(p['model']),
        '#define FX_TARGET_VERSION ' + json.dumps(p['version']),
        '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(p['module_identity']))) + '}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{port_target_tag("zr-c110", p["sha256"])}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({p["functions"]["camera.card.rename"]:#x})',
    ]
    for k, v in sorted(port_cfg.items()):
        if v >= 0x40000000:
            port_lines.append(f'#define FX_PORT_{k} UINT64_C({v:#x})')
        else:
            port_lines.append(f'#define FX_PORT_{k} {v}u')
    port_lines.append('#endif\n')

    card_fmt = p.get('card_format', {})
    media_dirs = card_fmt.get('media_dirs', ('DCIM', 'NIKON'))
    media_lit = ', '.join(json.dumps(d) for d in media_dirs)
    sf_lines = [
        '#ifndef FX_CARD_PORT_GENERATED_DATA_H',
        '#define FX_CARD_PORT_GENERATED_DATA_H',
        f'#define FX_PORT_SF_ALLOC UINT64_C({port_cfg.get("HEAP_ALLOCATE", 0x40001000):#x})',
        f'#define FX_PORT_SF_RELEASE UINT64_C({port_cfg.get("HEAP_RELEASE", 0x40001010):#x})',
        f'#define FX_PORT_SF_DIR_OPEN UINT64_C({port_cfg.get("CARD_DIR_OPEN", 0x40001020):#x})',
        f'#define FX_PORT_SF_DIR_NEXT UINT64_C({port_cfg.get("CARD_DIR_NEXT", 0x40001030):#x})',
        f'#define FX_PORT_SF_DIR_CLOSE UINT64_C({port_cfg.get("CARD_DIR_CLOSE", 0x40001040):#x})',
        f'#define FX_PORT_SF_UNLINK UINT64_C({port_cfg.get("CARD_UNLINK", 0x40001050):#x})',
        f'#define FX_PORT_SF_RMDIR UINT64_C({card_fmt.get("rmdir", 0x40001060):#x})',
        f'#define FX_PORT_SF_MKDIR UINT64_C({card_fmt.get("mkdir", 0x40001070):#x})',
        f'#define FX_PORT_SF_SETATTR UINT64_C({card_fmt.get("setattr", 0x40001080):#x})',
        f'#define FX_PORT_SF_MEDIA_DIRS {{{media_lit}}}',
        f"#define FX_PORT_SF_BOOT_DRIVE '{boot_drive}'",
        '#endif\n',
    ]
    return '\n'.join(port_lines), '\n'.join(sf_lines)


def _collect_whole_repo_o2_denominators(
    repo_root: Path,
    line_counts: dict[str, dict[int, int]],
    branch_counts: dict[str, dict[str, int]],
) -> dict[str, str]:
    """Compile EVERY host-compilable .c file with `gcc -std=c11 -O2 --coverage -c` (no --gc-sections)
    and run `gcov -j -b` on the unexecuted .gcno so 0 unlinked files or dead functions shrink the denominator!"""
    sys.path.insert(0, str(repo_root / 'tests'))
    import _native_runner as nr

    candidates: list[Path] = []
    for p in sorted((repo_root / 'src').glob('*.c')):
        rel = p.relative_to(repo_root).as_posix()
        if rel not in FROZEN_BOOT_FILES and rel not in CORE_AARCH64_ASM_FILES:
            candidates.append(p)
    for rel in sorted(PORT_COMMON_HOST_O2_FILES):
        p = repo_root / rel
        if p.is_file():
            candidates.append(p)
    for p in sorted((repo_root / 'linux').glob('*.c')):
        candidates.append(p)

    port_prof_h, card_gen_h = _build_port_denom_headers(repo_root)
    inc_core = nr.to_runner_path(repo_root / 'include')
    inc_src = nr.to_runner_path(repo_root / 'src')
    inc_pcom = nr.to_runner_path(repo_root / 'src' / 'platform' / 'common')
    inc_zr = nr.to_runner_path(repo_root / 'src' / 'platform' / 'zr_c110')
    runner_files = [(p.relative_to(repo_root).as_posix(), nr.to_runner_path(p)) for p in candidates]
    nr._sync_staged_args([inc_core, inc_src, inc_pcom, inc_zr, *(rf for _, rf in runner_files)])

    tag = f'fx-denom-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    denom_py = r'''
import glob, gzip, json, os, pathlib, shutil, subprocess, sys
cfg = json.loads(sys.stdin.read())
base = pathlib.Path('/dev/shm')
if not (base.is_dir() and os.access(base, os.W_OK)):
    base = pathlib.Path(os.environ.get('TMPDIR', '/tmp'))
stage = base / cfg['tag']
stage.mkdir(parents=True, exist_ok=True)
gen_inc = stage / 'gen_inc'
gen_inc.mkdir(parents=True, exist_ok=True)
(gen_inc / 'platform_port_profile.h').write_text(cfg['port_prof_h'], encoding='utf-8')
(gen_inc / 'card_port_generated_data.h').write_text(cfg['card_gen_h'], encoding='utf-8')
compile_status = {}
gcov_blobs = []
try:
    seq = 0
    for rel, cpath in cfg['files']:
        modes = [[]]
        if rel in ('src/core_port.c', 'src/core_runtime.c'):
            modes.append(['-DFX_UNIVERSAL_CORE=1'])
        elif rel == 'src/platform.c':
            modes.append(['-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1'])
        elif rel == 'src/exec.c':
            modes.append(['-DFX_EXEC_UNIT_TEST=1'])
        for mflags in modes:
            odir = stage / f'u{seq:04d}'
            seq += 1
            odir.mkdir()
            cmd = ['gcc', '-std=c11', '-O2', '--coverage', *mflags, '-I', cfg['inc_core'], '-I', cfg['inc_src']]
            if rel.startswith('src/platform/common/'):
                cmd.extend(['-I', str(gen_inc), '-I', cfg['inc_pcom'], '-I', cfg['inc_zr']])
            cmd.extend(['-c', cpath, '-o', str(odir / 'unit.o')])
            r = subprocess.run(cmd, cwd=str(odir), capture_output=True, text=True)
            if r.returncode != 0:
                if not mflags:
                    compile_status[rel] = 'compile_skipped: ' + (r.stderr.strip().splitlines()[:1] or ['err'])[0][:160]
                continue
            if not mflags:
                compile_status[rel] = 'ok'
            for g in sorted(odir.glob('*.gcno')):
                subprocess.run(['gcov', '-j', '-b', '-o', str(odir), str(g)],
                               cwd=str(odir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for gz in sorted(odir.glob('*.gcov.json.gz')):
                with gzip.open(gz, 'rt', encoding='utf-8', errors='replace') as fh:
                    gcov_blobs.append(json.load(fh))
finally:
    shutil.rmtree(stage, ignore_errors=True)
sys.stdout.write(json.dumps({'status': compile_status, 'blobs': gcov_blobs}))
'''
    cfg_json = json.dumps({
        'tag': tag,
        'inc_core': inc_core,
        'inc_src': inc_src,
        'inc_pcom': inc_pcom,
        'inc_zr': inc_zr,
        'port_prof_h': port_prof_h,
        'card_gen_h': card_gen_h,
        'files': runner_files,
    })
    r = nr.run_cmd(['python3', '-B', '-c', denom_py], input=cfg_json, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f'Denominator pass failed:\n{r.stdout}\n{r.stderr}')
    parsed = json.loads(r.stdout)
    for blob in parsed['blobs']:
        _merge_gcov_json_obj(blob, repo_root, line_counts, branch_counts)
    return parsed['status']


def _discover_test_modules(repo_root: Path) -> list[str]:
    tdir = repo_root / 'tests'
    mods: list[str] = []
    skip = {
        'test_r544_independent_batch',  # harvested separately in 64-way batch step
    }
    for p in sorted(tdir.glob('test_*.py')):
        if p.stem in skip:
            continue
        txt = p.read_text(encoding='utf-8', errors='replace')
        if any(k in txt for k in ('ensure_gcc_ready', 'clang', 'gcc', 'unicorn', 'UC_ARCH_ARM64', '_compile')):
            mods.append(p.stem)
    return mods


def _summarize_group(
    files: list[str],
    repo_root: Path,
    line_counts: dict[str, dict[int, int]],
    branch_counts: dict[str, dict[str, int]],
    arm_lines: dict[str, set[int]],
) -> dict:
    tot_phys = 0
    tot_inst = 0
    tot_hit = 0
    tot_br = 0
    tot_br_hit = 0
    tot_arm = 0
    rows = []
    for rel in sorted(files):
        p = repo_root / rel
        phys = len(p.read_text(encoding='utf-8', errors='replace').splitlines()) if p.is_file() else 0
        lmap = line_counts.get(rel, {})
        bmap = branch_counts.get(rel, {})
        amap = arm_lines.get(rel, set())
        inst = len(lmap)
        hit = sum(1 for c in lmap.values() if c > 0)
        unhit = sorted(ln for ln, c in lmap.items() if c == 0)
        br_tot = len(bmap)
        br_taken = sum(1 for c in bmap.values() if c > 0)
        arm_cnt = len(amap)
        tot_phys += phys
        tot_inst += inst
        tot_hit += hit
        tot_br += br_tot
        tot_br_hit += br_taken
        tot_arm += arm_cnt
        rows.append({
            'file': rel,
            'physical_lines': phys,
            'o2_instrumented_lines': inst,
            'o2_hit_lines': hit,
            'o2_line_pct': round(100.0 * hit / inst, 2) if inst else None,
            'o2_branches_total': br_tot,
            'o2_branches_taken': br_taken,
            'o2_branch_pct': round(100.0 * br_taken / br_tot, 2) if br_tot else None,
            'aarch64_unicorn_dwarf_lines': arm_cnt,
            'o2_unhit_line_numbers': unhit,
        })
    return {
        'file_count': len(files),
        'physical_lines': tot_phys,
        'o2_instrumented_lines': tot_inst,
        'o2_hit_lines': tot_hit,
        'o2_unhit_lines': tot_inst - tot_hit,
        'o2_line_pct': round(100.0 * tot_hit / tot_inst, 2) if tot_inst else None,
        'o2_branches_total': tot_br,
        'o2_branches_taken': tot_br_hit,
        'o2_branch_pct': round(100.0 * tot_br_hit / tot_br, 2) if tot_br else None,
        'aarch64_unicorn_dwarf_lines': tot_arm,
        'files': rows,
    }


def _render_markdown(ledger: dict) -> str:
    s = ledger['summary']
    r544_desc = (
        f"R544 `{ledger['r544_batch']['active_rounds']}`-fixture batch"
        if ledger.get('r544_batch')
        else 'R544 batch skipped (`--skip-r544-batch`)'
    )
    lines = [
        f"# Fenestra Whole-v3 Strict Coverage Ledger (`{ledger['git_head'][:12]}`)",
        '',
        '## 1. Honesty & Scope Boundary',
        '',
        f"- **`physical_qualified`**: **`{str(ledger['physical_qualified']).lower()}`** (strict offline host `-O2` + Tier-2 AArch64 Unicorn `-O1 -g` DWARF only; physical camera qualification tracked separately).",
        f"- **Git HEAD**: `{ledger['git_head']}`",
        f"- **Generated UTC**: `{ledger['generated_utc']}`",
        f"- **Denominator Policy**: 100% whole-file `gcc -std=c11 -O2 --coverage -c` (`gcov -j -b`, **no `--gc-sections` shrinking**) + full test execution harvest across {r544_desc} and `{ledger['modules_executed']}` repo C/Unicorn test suites.",
        '- **Tier Separation**: Tier-2 AArch64 Unicorn `-O1 -g` DWARF line counts are reported in their own column and **never** merged into Tier-1 strict `-O2` line/branch percentages.',
        '',
        '## 2. Whole-Codebase Summary by Domain',
        '',
        '| Domain | Files | Physical Lines | Strict `-O2` Hit / Instr | Strict `-O2` Line % | `-O2` Branches Taken / Total | `-O2` Branch % | Tier-2 Unicorn DWARF Lines |',
        '|---|---:|---:|---:|---:|---:|---:|---:|',
    ]
    labels = [
        ('core_host_o2', 'Core (`src/*.c` host-compilable)'),
        ('core_aarch64_asm', 'Core (`src/*.c` AArch64 asm)'),
        ('frozen_boot_el1', 'Frozen Loader / EL1 Installer (`src/card_boot_*.c`)'),
        ('port_common_host_o2', 'Shared Port (`src/platform/common/*.c` host `-O2`)'),
        ('port_common_aarch64_asm', 'Shared Port (`src/platform/common/*.c` AArch64 EL1)'),
        ('camera_ports', 'Camera Ports (`src/platform/{zr,z9,z63}/*.c`)'),
        ('public_sdk_headers', 'Public SDK Headers (`include/*.h` inline code)'),
        ('linux_agent', 'Linux Agent & Tools (`linux/*.c`)'),
    ]
    for key, title in labels:
        g = s[key]
        lp = f"{g['o2_line_pct']:.2f}%" if g['o2_line_pct'] is not None else '— (AArch64/EL1)'
        bp = f"{g['o2_branch_pct']:.2f}%" if g['o2_branch_pct'] is not None else '—'
        hi = f"{g['o2_hit_lines']} / {g['o2_instrumented_lines']}" if g['o2_instrumented_lines'] else '—'
        bi = f"{g['o2_branches_taken']} / {g['o2_branches_total']}" if g['o2_branches_total'] else '—'
        lines.append(
            f"| {title} | {g['file_count']} | {g['physical_lines']} | {hi} | **{lp}** | {bi} | {bp} | {g['aarch64_unicorn_dwarf_lines']} |"
        )

    lines.extend([
        '',
        '## 3. Core (`src/*.c` Host `-O2`) Lowest-Coverage Files (Remaining Gaps)',
        '',
        '| File | `-O2` Hit / Instr | `-O2` Line % | Unhit Lines | `-O2` Branch % |',
        '|---|---:|---:|---:|---:|',
    ])
    core_files = sorted(
        ledger['groups']['core_host_o2']['files'],
        key=lambda r: (-(r['o2_instrumented_lines'] - r['o2_hit_lines']), r['file']),
    )
    for r in core_files[:35]:
        unhit_n = r['o2_instrumented_lines'] - r['o2_hit_lines']
        if unhit_n == 0:
            continue
        lp = f"{r['o2_line_pct']:.2f}%" if r['o2_line_pct'] is not None else '—'
        bp = f"{r['o2_branch_pct']:.2f}%" if r['o2_branch_pct'] is not None else '—'
        lines.append(f"| `{r['file']}` | {r['o2_hit_lines']} / {r['o2_instrumented_lines']} | {lp} | {unhit_n} | {bp} |")

    lines.extend([
        '',
        '## 4. Shared `src/platform/common/port_*.c` (`17 / 17` Files)',
        '',
        '| File | Tier | `-O2` Hit / Instr | `-O2` Line % | `-O2` Branches | Tier-2 Unicorn DWARF |',
        '|---|---|---:|---:|---:|---:|',
    ])
    all_pcom = (
        [('tier1_host_o2', r) for r in ledger['groups']['port_common_host_o2']['files']]
        + [('tier2_aarch64_unicorn', r) for r in ledger['groups']['port_common_aarch64_asm']['files']]
    )
    for tier, r in sorted(all_pcom, key=lambda x: x[1]['file']):
        hi = f"{r['o2_hit_lines']} / {r['o2_instrumented_lines']}" if r['o2_instrumented_lines'] else '—'
        lp = f"{r['o2_line_pct']:.2f}%" if r['o2_line_pct'] is not None else '—'
        bi = f"{r['o2_branches_taken']} / {r['o2_branches_total']}" if r['o2_branches_total'] else '—'
        lines.append(f"| `{r['file']}` | `{tier}` | {hi} | {lp} | {bi} | {r['aarch64_unicorn_dwarf_lines']} |")

    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument('--tmp-dir', type=Path, default=None)
    ap.add_argument('--workers', type=int, default=min(24, max(4, (os.cpu_count() or 8) // 3)))
    ap.add_argument('--worker-timeout', type=int, default=600)
    ap.add_argument('--modules', default='', help='Optional comma-separated subset of test modules')
    ap.add_argument('--skip-r544-batch', action='store_true')
    ap.add_argument('--json-out', type=Path, default=None)
    ap.add_argument('--md-out', type=Path, default=None)
    # Internal single-module worker mode
    ap.add_argument('--worker-module', default='')
    ap.add_argument('--worker-out', type=Path, default=None)
    args = ap.parse_args(argv)

    repo_root = args.repo.resolve()
    tmp_root = (
        args.tmp_dir
        or Path(os.environ.get('FENESTRA_TMP_DIR') or os.environ.get('FENESTRA_TMPDIR') or tempfile.gettempdir())
    ).resolve()
    tmp_root.mkdir(parents=True, exist_ok=True)

    if args.worker_module:
        assert args.worker_out is not None
        return _run_worker_module(repo_root, args.worker_module, args.worker_out.resolve(), tmp_root)

    git_head = 'archive'
    if (repo_root / '.git').exists():
        try:
            git_head = subprocess.check_output(
                ['git', '-C', str(repo_root), 'rev-parse', 'HEAD'], text=True, timeout=15
            ).strip()
        except Exception:
            pass

    line_counts: dict[str, dict[int, int]] = {}
    branch_counts: dict[str, dict[str, int]] = {}
    arm_lines: dict[str, set[int]] = {}

    # 1. Establish 100% unshrunk whole-file -O2 denominators
    denom_status = _collect_whole_repo_o2_denominators(repo_root, line_counts, branch_counts)

    with tempfile.TemporaryDirectory(prefix='fx_cov_ledger_', dir=tmp_root) as run_td_str:
        run_td = Path(run_td_str)

        # 2. Harvest active R544 independent C regression fixtures (-O2 lines + branches)
        r544_summary = None
        if not args.skip_r544_batch and (repo_root / 'tests' / 'r544_fixtures' / 'manifest.json').is_file():
            sys.path.insert(0, str(repo_root / 'tests'))
            import test_r544_independent_batch as r544_mod
            gcov_dir = run_td / 'r544_gcov'
            rep = r544_mod.execute_r544_portable_batch(gcov_dest=gcov_dir)
            gz_count = 0
            for gz in sorted(gcov_dir.rglob('*.gcov.json.gz')):
                gz_count += 1
                with gzip.open(gz, 'rt', encoding='utf-8', errors='replace') as fh:
                    _merge_gcov_json_obj(json.load(fh), repo_root, line_counts, branch_counts)
            r544_summary = {
                'active_rounds': len(rep['active_rounds']),
                'gcov_archives_merged': gz_count,
            }

        # 3. Run all C-compiling & Unicorn test_*.py modules in parallel subprocess workers
        if args.modules.strip():
            modules = [m.strip() for m in args.modules.split(',') if m.strip()]
        else:
            modules = _discover_test_modules(repo_root)

        wout_dir = run_td / 'workers'
        wout_dir.mkdir(parents=True, exist_ok=True)

        def _launch_one(mod_name: str) -> dict:
            m_tmp = run_td / f't_{mod_name}'
            m_tmp.mkdir(parents=True, exist_ok=True)
            out_j = wout_dir / f'{mod_name}.json'
            env = os.environ.copy()
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            env['FENESTRA_TEST_ROOT'] = str(repo_root)
            env['FENESTRA_TMP_DIR'] = str(m_tmp)
            env['FENESTRA_TMPDIR'] = str(m_tmp)
            env['TEMP'] = str(m_tmp)
            env['TMP'] = str(m_tmp)
            try:
                r = subprocess.run(
                    [
                        sys.executable, '-B', str(Path(__file__).resolve()),
                        '--repo', str(repo_root),
                        '--tmp-dir', str(m_tmp),
                        '--worker-module', mod_name,
                        '--worker-out', str(out_j),
                    ],
                    cwd=str(repo_root / 'tests'),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=args.worker_timeout,
                )
                rc_info = f'worker_rc={r.returncode}: {(r.stderr or "")[-200:]}'
            except subprocess.TimeoutExpired:
                rc_info = f'worker_timeout>{args.worker_timeout}s'
            finally:
                shutil.rmtree(m_tmp, ignore_errors=True)
            if out_j.is_file():
                return json.loads(out_j.read_text(encoding='utf-8'))
            return {
                'module': mod_name,
                'test_ok': False,
                'test_summary': rc_info,
                'o2_binaries_harvested': 0,
                'line_counts': {},
                'branch_counts': {},
                'arm_dwarf_lines': {},
            }

        worker_reports: list[dict] = []
        jobs = max(1, min(args.workers, len(modules) or 1))
        with cf.ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = {pool.submit(_launch_one, m): m for m in modules}
            for f in cf.as_completed(futs):
                wrep = f.result()
                worker_reports.append(wrep)
                for rel, lmap in wrep.get('line_counts', {}).items():
                    dst_l = line_counts.setdefault(rel, {})
                    for k_str, cnt in lmap.items():
                        ln = int(k_str)
                        dst_l[ln] = dst_l.get(ln, 0) + int(cnt)
                for rel, bmap in wrep.get('branch_counts', {}).items():
                    dst_b = branch_counts.setdefault(rel, {})
                    for bkey, cnt in bmap.items():
                        dst_b[bkey] = dst_b.get(bkey, 0) + int(cnt)
                for rel, alines in wrep.get('arm_dwarf_lines', {}).items():
                    arm_lines.setdefault(rel, set()).update(int(x) for x in alines)

    worker_reports.sort(key=lambda r: r['module'])

    # 4. Partition EVERY repository source file into transparent domain groups (zero omitted files!)
    all_core_c = [p.relative_to(repo_root).as_posix() for p in sorted((repo_root / 'src').glob('*.c'))]
    core_host_o2 = [f for f in all_core_c if f not in FROZEN_BOOT_FILES and f not in CORE_AARCH64_ASM_FILES]
    core_aarch64 = [f for f in all_core_c if f in CORE_AARCH64_ASM_FILES]
    frozen_boot = [f for f in all_core_c if f in FROZEN_BOOT_FILES]

    all_pcom_c = [p.relative_to(repo_root).as_posix() for p in sorted((repo_root / 'src' / 'platform' / 'common').glob('*.c'))]
    pcom_host_o2 = [f for f in all_pcom_c if f in PORT_COMMON_HOST_O2_FILES]
    pcom_aarch64 = [f for f in all_pcom_c if f not in PORT_COMMON_HOST_O2_FILES]

    camera_ports = [
        p.relative_to(repo_root).as_posix()
        for sub in ('zr_c110', 'z9_c532', 'z63_c201')
        for p in sorted((repo_root / 'src' / 'platform' / sub).glob('*.c'))
    ]
    sdk_headers = [p.relative_to(repo_root).as_posix() for p in sorted((repo_root / 'include').glob('*.h'))]
    linux_files = [p.relative_to(repo_root).as_posix() for p in sorted((repo_root / 'linux').glob('*.c'))]

    groups = {
        'core_host_o2': _summarize_group(core_host_o2, repo_root, line_counts, branch_counts, arm_lines),
        'core_aarch64_asm': _summarize_group(core_aarch64, repo_root, line_counts, branch_counts, arm_lines),
        'frozen_boot_el1': _summarize_group(frozen_boot, repo_root, line_counts, branch_counts, arm_lines),
        'port_common_host_o2': _summarize_group(pcom_host_o2, repo_root, line_counts, branch_counts, arm_lines),
        'port_common_aarch64_asm': _summarize_group(pcom_aarch64, repo_root, line_counts, branch_counts, arm_lines),
        'camera_ports': _summarize_group(camera_ports, repo_root, line_counts, branch_counts, arm_lines),
        'public_sdk_headers': _summarize_group(sdk_headers, repo_root, line_counts, branch_counts, arm_lines),
        'linux_agent': _summarize_group(linux_files, repo_root, line_counts, branch_counts, arm_lines),
    }

    summary = {
        k: {sk: sv for sk, sv in v.items() if sk != 'files'}
        for k, v in groups.items()
    }

    ledger = {
        'schema': 'fenestra.whole-v3-coverage-ledger/v1',
        'physical_qualified': False,
        'git_head': git_head,
        'generated_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
        'modules_executed': len(worker_reports),
        'r544_batch': r544_summary,
        'denominator_compile_status': denom_status,
        'summary': summary,
        'worker_modules': [
            {
                'module': w['module'],
                'test_ok': w['test_ok'],
                'test_summary': w['test_summary'],
                'o2_binaries_harvested': w['o2_binaries_harvested'],
                'gcda_files_harvested': w.get('gcda_files_harvested', 0),
                'arm_elfs_tracked': w.get('arm_elfs_tracked', 0),
                'arm_pcs_total': w.get('arm_pcs_total', 0),
            }
            for w in worker_reports
        ],
        'groups': groups,
    }

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(ledger, indent=2) + '\n', encoding='utf-8', newline='\n')
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(_render_markdown(ledger), encoding='utf-8', newline='\n')

    ch = summary['core_host_o2']
    ph = summary['port_common_host_o2']
    print(
        f"WHOLE_V3_COVERAGE: core_o2={ch['o2_hit_lines']}/{ch['o2_instrumented_lines']} ({ch['o2_line_pct']}%) "
        f"core_br={ch['o2_branches_taken']}/{ch['o2_branches_total']} ({ch['o2_branch_pct']}%) "
        f"port_common_o2={ph['o2_hit_lines']}/{ph['o2_instrumented_lines']} ({ph['o2_line_pct']}%)"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
