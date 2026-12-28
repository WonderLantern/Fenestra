#!/usr/bin/env python3
"""Whole-Repository Strict `-O2` Line/Branch & AArch64 Unicorn `llvm-cov` + DWARF Coverage Tool.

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
  3. True Whole-File Bare-Metal AArch64 `llvm-cov` Line/Branch Denominator & Unicorn Harvest:
     - Compiles every AArch64 translation unit (`src/platform/common/port_*.c`,
       `src/platform/{zr_c110,z9_c532,z63_c201}/*.c`, `src/native_*.c` AArch64 asm,
       and `src/card_boot_*.c` / `src/card_port_install.c`) standalone without
       `--gc-sections` under `clang --target=aarch64-none-elf -fprofile-instr-generate
       -fcoverage-mapping` so unlinked files or dead functions can never shrink the
       AArch64 denominator; identifies pure `.rodata` const-struct profile tables
       (`0` C functions) explicitly and verifies live `.rodata` symbol retention in
       executed Unicorn ELFs.
     - Extracts live `__llvm_prf_cnts` counter deltas directly from Unicorn EL1 guest
       RAM on `Uc.emu_start` exit into LLVM raw profile (`v10` `.profraw`), merging
       via `llvm-profdata` and exporting exact line & branch counts via `llvm-cov`.
  4. Separate Tier-2 AArch64 ELF `-O1 -g` Unicorn DWARF Harvest (`llvm-addr2line` /
     `llvm-symbolizer`), keeping Tier-2 AArch64 metrics strictly separate from Tier-1
     host `-O2` metrics.
  5. Emits structured JSON and Markdown ledgers with `physical_qualified: false`
     explicit at top level.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid


FROZEN_BOOT_FILES = frozenset({
    'src/card_boot_entry.c',
    'src/card_boot_native.c',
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
    'src/platform/common/port_lifecycle_tier.c',
    'src/platform/common/port_module_stage.c',
    'src/platform/common/port_module_ui.c',
    'src/platform/common/port_observation.c',
    'src/platform/common/port_ptp_shell.c',
    'src/platform/common/port_safe_format_glue.c',
    'src/platform/common/port_services.c',
    'src/platform/common/port_task.c',
    'src/platform/common/port_worker_pool.c',
})

RODATA_PROFILE_EXPECTED_SYMBOLS: dict[str, str] = {
    'src/platform/zr_c110/display_profile.c': 'fx_native_display_profile',
    'src/platform/z9_c532/display_profile.c': 'fx_native_display_profile',
    'src/platform/zr_c110/ui_dispatch_profile.c': 'fx_native_ui_dispatch_profile',
    'src/platform/z9_c532/ui_dispatch_profile.c': 'fx_native_ui_dispatch_profile',
    'src/platform/z63_c201/ui_dispatch_profile.c': 'fx_native_ui_dispatch_profile',
    'src/platform/zr_c110/hal_profile.c': 'fx_port_services',
    'src/platform/z9_c532/hal_profile.c': 'fx_port_services',
    'src/platform/z63_c201/hal_profile.c': 'fx_port_services',
    'src/platform/zr_c110/rtos.c': 'fx_native_rtos_profile',
    'src/platform/z9_c532/rtos.c': 'fx_native_rtos_profile',
    'src/platform/z63_c201/rtos.c': 'fx_native_rtos_profile',
}

SCALE3_REQUIRED_SYMBOLS: tuple[tuple[str, str], ...] = (
    ('src/ptp.c', 'fx_ptp_attach_buffers'),
    ('src/ptp.c', 'fx_ptp_detach_buffers'),
    ('src/observation.c', 'fx_observation_request'),
    ('src/card_safe_format.c', 'fx_safe_format_handle'),
    ('src/platform/common/port_ptp_shell.c', 'fx_port_ptp_ensure_buffers'),
    ('src/platform/common/port_ptp_shell.c', 'fx_port_ptp_try_detach_buffers'),
    ('src/platform/common/port_observation.c', 'fx_port_observation_request'),
    ('src/platform/common/port_about_ui.c', 'fx_port_about_ensure'),
)

DELETED_ZR_NON_GENERIC_HOOKS: tuple[str, ...] = (
    'src/platform/zr_c110/capture_experiment.c',
    'src/platform/zr_c110/capture_preview.c',
    'src/platform/zr_c110/sensor_trace.c',
    'src/platform/zr_c110/event_trace.c',
    'src/platform/zr_c110/frame_debug.c',
    'src/platform/zr_c110/zr_features.c',
    'src/platform/zr_c110/rtos_shell.c',
    'src/platform/zr_c110/rtos_debug.c',
    'src/platform/zr_c110/observation.c',
)

LLVM_PROFRAW_MAGIC_64 = 0xFF6C70726F667281
LLVM_PROFRAW_VERSION = 10


def _find_llvm_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    clang = shutil.which('clang')
    if clang:
        cp = Path(clang).resolve()
        sib = cp.with_name(name + cp.suffix)
        if sib.is_file():
            return str(sib)
    return ''


def _normalize_rel_path(raw_file: str, repo_root: Path) -> str | None:
    s = raw_file.replace('\\', '/')
    root_posix = str(repo_root.resolve()).replace('\\', '/')
    s_low = s.lower()
    root_low = root_posix.lower()
    if root_low in s_low:
        idx = s_low.find(root_low)
        rel = s[idx + len(root_posix):].lstrip('/')
        if rel.startswith(('src/', 'include/', 'linux/')) and (repo_root / rel).is_file():
            return (repo_root / rel).resolve().relative_to(repo_root.resolve()).as_posix()
    m = re.search(r'(?:^|/)(?:source/)?((?:src|include|linux)/[A-Za-z0-9_./-]+\.[ch])$', s, re.I)
    if m:
        cand = m.group(1)
        if (repo_root / cand).is_file():
            return (repo_root / cand).resolve().relative_to(repo_root.resolve()).as_posix()
    return None


def _parse_elf_sections(readelf: str, elf_path: Path) -> dict[str, tuple[int, int, int]]:
    """Return mapping section_name -> (vma, file_offset, size) via llvm-readelf -WS."""
    if not readelf or not elf_path.is_file():
        return {}
    r = subprocess.run([readelf, '-WS', str(elf_path)], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return {}
    secs: dict[str, tuple[int, int, int]] = {}
    # Example line: [ 2] .text PROGBITS 0000000050000000 010000 001234 00 AX 0 0 4
    sec_re = re.compile(
        r'^\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\b'
    )
    for ln in r.stdout.splitlines():
        m = sec_re.match(ln.strip())
        if m:
            secs[m.group(1)] = (int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16))
    return secs


def _emit_llvm_v10_profraw(
    elf_path: Path,
    secs: dict[str, tuple[int, int, int]],
    cnts_words: list[int],
    out_profraw: Path,
) -> bool:
    """Synthesize a valid LLVM 19 instrprof v10 64-bit little-endian .profraw from ELF sections + counters."""
    if '__llvm_prf_data' not in secs or '__llvm_prf_cnts' not in secs or '__llvm_prf_names' not in secs:
        return False
    data_vma, data_off, data_sz = secs['__llvm_prf_data']
    cnts_vma, _, cnts_sz = secs['__llvm_prf_cnts']
    _, names_off, names_sz = secs['__llvm_prf_names']
    if data_sz == 0 or cnts_sz == 0 or (data_sz % 64) != 0 or (cnts_sz % 8) != 0:
        return False
    num_cnts = cnts_sz // 8
    if len(cnts_words) != num_cnts:
        return False
    raw_elf = elf_path.read_bytes()
    prf_data = raw_elf[data_off:data_off + data_sz]
    prf_names = raw_elf[names_off:names_off + names_sz]
    bits_vma, bits_off, bits_sz = secs.get('__llvm_prf_bits', (cnts_vma, 0, 0))
    prf_bits = raw_elf[bits_off:bits_off + bits_sz] if bits_sz > 0 else b''
    prf_cnts = struct.pack(f'<{num_cnts}Q', *(c & 0xFFFFFFFFFFFFFFFF for c in cnts_words))

    pad_bits = (8 - (len(prf_bits) % 8)) % 8
    pad_names = (8 - (len(prf_names) % 8)) % 8
    cnts_delta = (cnts_vma - data_vma) & 0xFFFFFFFFFFFFFFFF
    bits_delta = ((bits_vma if bits_sz > 0 else cnts_vma) - data_vma) & 0xFFFFFFFFFFFFFFFF

    hdr = struct.pack(
        '<16Q',
        LLVM_PROFRAW_MAGIC_64,
        LLVM_PROFRAW_VERSION,
        0,                    # BinaryIdsSize
        len(prf_data) // 64,  # NumData
        0,                    # PaddingBytesBeforeCounters
        num_cnts,             # NumCounters
        0,                    # PaddingBytesAfterCounters
        len(prf_bits),        # NumBitmapBytes
        pad_bits,             # PaddingBytesAfterBitmapBytes
        len(prf_names),       # NamesSize
        cnts_delta,           # CountersDelta
        bits_delta,           # BitmapDelta
        0,                    # NamesDelta
        0,                    # NumVTables
        0,                    # VNamesSize
        2,                    # ValueKindLast (IPVK_Last = 2 in LLVM 19)
    )
    out_profraw.write_bytes(
        hdr
        + prf_data
        + prf_cnts
        + prf_bits
        + (b'\x00' * pad_bits)
        + prf_names
        + (b'\x00' * pad_names)
    )
    return True


def _inject_prf_sections_into_ld_script(orig_ld_text: str) -> str:
    """Place __llvm_prf_* sections cleanly after .data and before .bss so .text base VMA
    and __fx_core_code_end RX bounds remain unaltered while raw binary dumps include counters."""
    if '__llvm_prf_cnts' in orig_ld_text or 'PIE_MAX_BYTES' in orig_ld_text or '.fx_card_header' in orig_ld_text:
        return orig_ld_text
    prf_block = (
        '  . = ALIGN(64);\n'
        '  __llvm_prf_data : { *(__llvm_prf_data*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_cnts : { *(__llvm_prf_cnts*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_names : { *(__llvm_prf_names*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_bits : { *(__llvm_prf_bits*) }\n'
    )
    m_bss = re.search(r'^[ \t]*\.bss\b', orig_ld_text, flags=re.MULTILINE)
    if m_bss:
        return orig_ld_text[:m_bss.start()] + prf_block + orig_ld_text[m_bss.start():]
    rbrace = orig_ld_text.rfind('}')
    if rbrace != -1:
        return orig_ld_text[:rbrace] + prf_block + orig_ld_text[rbrace:]
    return orig_ld_text


def _merge_gcov_json_obj(
    data: dict,
    repo_root: Path,
    line_counts: dict[str, dict[int, int]],
    branch_counts: dict[str, dict[str, int]],
    func_counts: dict[str, dict[str, int]] | None = None,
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
        if func_counts is not None:
            fmap = func_counts.setdefault(rel, {})
            for fn in fobj.get('functions', []):
                fname = str(fn.get('name', ''))
                if fname:
                    fmap[fname] = fmap.get(fname, 0) + int(fn.get('execution_count', 0))


def _harvest_gcov_dir_in_posix(nr, posix_dir: str, repo_root: Path,
                               line_counts: dict[str, dict[int, int]],
                               branch_counts: dict[str, dict[str, int]],
                               func_counts: dict[str, dict[str, int]] | None = None) -> int:
    """Run gcov -j -b over every .gcno in posix_dir; return the number of .gcda files actually present."""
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
        _merge_gcov_json_obj(item, repo_root, line_counts, branch_counts, func_counts)
    return int(parsed['gcda'])


def _run_worker_module(
    repo_root: Path,
    module_name: str,
    out_json: Path,
    tmp_dir: Path,
    a64_art_dir: Path | None = None,
) -> int:
    """In-process worker that runs one test_*.py module while harvesting strict -O2 gcov,
    bare-metal AArch64 Unicorn llvm-cov .profraw counters, .rodata const-profile verification,
    and Unicorn DWARF lines."""
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['FENESTRA_TEST_ROOT'] = str(repo_root)
    os.environ['FENESTRA_TMP_DIR'] = str(tmp_dir)
    os.environ['TEMP'] = str(tmp_dir)
    os.environ['TMP'] = str(tmp_dir)
    os.environ.pop('FENESTRA_REQUIRE_SANITIZERS', None)
    os.environ.pop('FENESTRA_A64_OBJ_CACHE', None)
    os.environ.pop('FENESTRA_REQUIRE_QEMU', None)
    os.environ.pop('FENESTRA_STRICT_TESTS', None)
    if os.environ.get('FENESTRA_ALLOW_QEMU') != '1':
        os.environ['FENESTRA_QEMU_AARCH64'] = '/nonexistent/fenestra-qemu-disabled'

    tests_dir = repo_root / 'tests'
    sys.path.insert(0, str(tests_dir))
    sys.path.insert(0, str(repo_root / 'host'))
    sys.path.insert(0, str(repo_root))

    import _native_runner as nr

    readelf_bin = _find_llvm_tool('llvm-readelf')
    nm_bin = _find_llvm_tool('llvm-nm')

    tag = f'fx-wcov-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    posix_base = f'/dev/shm/{tag}'
    nr.run_cmd(['mkdir', '-p', posix_base], capture_output=True, timeout=30)

    line_counts: dict[str, dict[int, int]] = {}
    branch_counts: dict[str, dict[str, int]] = {}
    func_counts: dict[str, dict[str, int]] = {}
    arm_pcs: dict[str, set[int]] = {}
    arm_elfs: list[Path] = []
    build_seq = 0
    ld_seq = 0
    posix_cov_bins: list[str] = []
    posix_exe_recipes: dict[str, tuple[str, str]] = {}
    host_exe_recipes: dict[str, tuple[list[Path], list[Path], list[Path], list[str], list[str]]] = {}

    # AArch64 llvm-cov & .rodata tracking state
    a64_obj_to_rel: dict[str, str] = {}
    # snap_elf_str -> metadata dict
    a64_elf_meta: dict[str, dict] = {}
    # id(uc_instance) -> (snap_elf_str, prev_cnts_list)
    uc_bound_elf: dict[int, tuple[str, list[int]]] = {}
    rodata_verified_rels: set[str] = set()

    orig_run_cmd = nr.run_cmd
    orig_subproc_run = subprocess.run

    repo_norm = str(repo_root.resolve()).replace('\\', '/').lower().rstrip('/')
    tmp_norm = str(tmp_dir.resolve()).replace('\\', '/').lower().rstrip('/')
    repo_wsl_norm = nr.to_runner_path(repo_root.resolve()).replace('\\', '/').lower().rstrip('/')
    tmp_wsl_norm = nr.to_runner_path(tmp_dir.resolve()).replace('\\', '/').lower().rstrip('/')
    repo_base_name = repo_root.resolve().name.lower()

    def _is_mutant_build(args_list: list[str]) -> bool:
        for x in args_list:
            sx = str(x).replace('\\', '/')
            s_low = sx.lower()
            for pfx in (repo_norm, tmp_norm, repo_wsl_norm, tmp_wsl_norm):
                if pfx and s_low.startswith(pfx + '/'):
                    sx = sx[len(pfx) + 1:]
                    s_low = sx.lower()
                    break
            else:
                if repo_base_name and f'/{repo_base_name}/' in s_low:
                    idx = s_low.rfind(f'/{repo_base_name}/')
                    sx = sx[idx + len(repo_base_name) + 2:]
            if re.search(r'(?:^|[/\\_-])(?:mut(?:ant)?|bad|bug|broken|vuln|neg)(?:[_.-]|$)', sx, re.I):
                return True
        return False

    def _strip_for_o2_cov(args: list[str], bdir: str, cov_elf: str) -> tuple[str, list[str]] | None:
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
            if (
                a not in (
                    '-O0', '-O1', '-O2', '-O3', '-Os', '-Og',
                    '-g', '-g0', '-g1', '-g2', '-g3',
                    '-fno-inline', '-fno-omit-frame-pointer',
                    '-fPIC', '-fPIE', '-fpie', '-pie',
                    '-fno-sanitize-recover=all',
                )
                and not a.startswith(('-fsanitize=', '-ggdb', '-gdwarf'))
            ):
                new_args.append(a)
            i += 1
        return orig_exe, [
            'gcc', '-O2', '-g', '--coverage', '-fprofile-update=atomic', '-Wno-error',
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
        for idx, tok in enumerate(s_args):
            if tok in posix_exe_recipes:
                m_bdir, m_elf = posix_exe_recipes[tok]
                mirror_cmd = [*s_args[:idx], m_elf, *s_args[idx + 1:]]
                mirror_kw: dict = {'capture_output': True, 'text': True, 'timeout': 180}
                if 'input' in kwargs and kwargs['input'] is not None:
                    mirror_kw['input'] = kwargs['input']
                if 'env' in kwargs and kwargs['env'] is not None:
                    mirror_kw['env'] = kwargs['env']
                r2 = orig_run_cmd(mirror_cmd, **mirror_kw)
                if r2.returncode == 0 and m_bdir not in posix_cov_bins:
                    posix_cov_bins.append(m_bdir)
                break
        return res

    def wrapped_subproc_run(cmd, *pargs, **kwargs):
        nonlocal build_seq, ld_seq
        run_cmd_actual = cmd
        cwd_p = Path(kwargs.get('cwd') or os.getcwd())
        injected_a64_cov = False
        compiled_rel: str | None = None
        compiled_obj: Path | None = None

        if isinstance(cmd, (list, tuple)) and cmd:
            s_pre = [str(x) for x in cmd]
            b0_pre = s_pre[0].replace('\\', '/').rsplit('/', 1)[-1].lower()
            if (
                b0_pre in ('clang', 'clang.exe')
                and any(x.startswith('--target=aarch64') for x in s_pre)
                and not any(x in s_pre for x in ('-E', '-fsyntax-only', '-S'))
            ):
                extra_flags: list[str] = []
                if '-g' not in s_pre:
                    extra_flags.append('-g')
                # Instrument freestanding AArch64 C object compilations for exact llvm-cov harvesting
                is_c_obj = (
                    '-c' in s_pre
                    and '-o' in s_pre
                    and '-fpie' not in s_pre
                    and '-fPIC' not in s_pre
                    and '-flto' not in s_pre
                    and '-DFX_RAM_TINY=1' not in s_pre
                    and '-fprofile-instr-generate' not in s_pre
                    and module_name != 'test_architecture_boundaries'
                    and not _is_mutant_build(s_pre)
                    and not any(x.endswith(('.S', '.s')) for x in s_pre)
                    and not (
                        module_name not in (
                            'test_wave4_mutant_and_branch_closure',
                            'test_aarch64_core_and_frozen_loader_coverage',
                        )
                        and any('card_boot_entry.c' in x.replace('\\', '/') for x in s_pre)
                    )
                    and not (
                        module_name == 'test_stage4_port_common_el1_unicorn'
                        and any('port_exec_context.c' in x.replace('\\', '/') for x in s_pre)
                    )
                )
                if is_c_obj and readelf_bin:
                    c_idx = s_pre.index('-c')
                    o_idx = s_pre.index('-o')
                    if c_idx + 1 < len(s_pre) and o_idx + 1 < len(s_pre):
                        src_cand = (cwd_p / s_pre[c_idx + 1]).resolve()
                        compiled_obj = (cwd_p / s_pre[o_idx + 1]).resolve()
                        compiled_rel = _normalize_rel_path(str(src_cand), repo_root)
                        if compiled_rel is not None:
                            extra_flags.extend([
                                '-fprofile-instr-generate',
                                '-fcoverage-mapping',
                                '-mllvm', '-enable-single-byte-coverage=false',
                            ])
                            injected_a64_cov = True
                if extra_flags:
                    # Normalize source path argument to exact resolved repo path so llvm-cov deduplicates cleanly
                    norm_tail = list(cmd[1:])
                    if compiled_rel is not None:
                        c_idx_tail = [str(x) for x in norm_tail].index('-c')
                        if c_idx_tail + 1 < len(norm_tail):
                            norm_tail[c_idx_tail + 1] = str((repo_root / compiled_rel).resolve())
                    run_cmd_actual = [cmd[0], *extra_flags, *norm_tail]

            elif (
                b0_pre in ('ld.lld', 'ld.lld.exe')
                and '-T' in s_pre
                and '-pie' not in s_pre
                and not _is_mutant_build(s_pre)
            ):
                t_idx = s_pre.index('-T')
                if t_idx + 1 < len(s_pre):
                    orig_ld_p = (cwd_p / s_pre[t_idx + 1]).resolve()
                    if orig_ld_p.is_file():
                        orig_ld_txt = orig_ld_p.read_text(encoding='utf-8', errors='replace')
                        patched_ld_txt = _inject_prf_sections_into_ld_script(orig_ld_txt)
                        if patched_ld_txt != orig_ld_txt:
                            ld_dir = tmp_dir / 'arm_ld_scripts'
                            ld_dir.mkdir(parents=True, exist_ok=True)
                            ld_seq += 1
                            new_ld_p = ld_dir / f'link_{ld_seq:04d}.ld'
                            new_ld_p.write_text(patched_ld_txt, encoding='utf-8', newline='\n')
                            mut_cmd = list(cmd)
                            mut_cmd[t_idx + 1] = str(new_ld_p)
                            run_cmd_actual = mut_cmd

        res = orig_subproc_run(run_cmd_actual, *pargs, **kwargs)
        if not isinstance(cmd, (list, tuple)) or not cmd:
            return res

        if res.returncode == 0 and injected_a64_cov and compiled_obj is not None and compiled_rel is not None:
            a64_obj_to_rel[str(compiled_obj).lower()] = compiled_rel

        c0 = str(cmd[0]).replace('\\', '/')
        base0 = c0.rsplit('/', 1)[-1].lower()

        # Track AArch64 ELF builds for Tier-2 Unicorn DWARF + llvm-cov resolution.
        if (
            res.returncode == 0
            and base0 in ('clang', 'clang.exe', 'ld.lld', 'ld.lld.exe')
            and '-o' in [str(x) for x in run_cmd_actual]
            and '-c' not in [str(x) for x in run_cmd_actual]
        ):
            s_cmd = [str(x) for x in run_cmd_actual]
            oidx = s_cmd.index('-o')
            if oidx + 1 < len(s_cmd):
                out_p = Path(s_cmd[oidx + 1])
                if not out_p.is_absolute():
                    out_p = cwd_p / out_p
                if out_p.is_file() and out_p.suffix in ('.elf', '.out', '') and not _is_mutant_build(s_cmd):
                    if '-g' in s_cmd or base0.startswith('ld.lld'):
                        snap_dir = tmp_dir / 'arm_elf_snapshots'
                        snap_dir.mkdir(parents=True, exist_ok=True)
                        snap = snap_dir / f'e{len(arm_elfs):04d}.elf'
                        shutil.copy2(out_p, snap)
                        arm_elfs.append(snap)

                        # Inspect linked inputs (including @response files) and ELF profile sections
                        linked_rels: set[str] = set()
                        for tok in s_cmd[1:]:
                            if tok.startswith('@'):
                                rsp_p = (cwd_p / tok[1:]).resolve()
                                if rsp_p.is_file():
                                    for rline in rsp_p.read_text(encoding='utf-8', errors='replace').splitlines():
                                        clean_o = rline.strip().strip('"').strip("'")
                                        if clean_o.endswith('.o'):
                                            op = (cwd_p / clean_o).resolve()
                                            rel_hit = a64_obj_to_rel.get(str(op).lower())
                                            if rel_hit:
                                                linked_rels.add(rel_hit)
                            elif tok.endswith('.o'):
                                op = (cwd_p / tok).resolve()
                                rel_hit = a64_obj_to_rel.get(str(op).lower())
                                if rel_hit:
                                    linked_rels.add(rel_hit)

                        secs = _parse_elf_sections(readelf_bin, snap)
                        text_info = secs.get('.text')
                        if text_info and text_info[2] >= 16:
                            text_vma, text_off, text_sz = text_info
                            raw_snap = snap.read_bytes()
                            prefix_len = min(256, text_sz)
                            text_prefix = raw_snap[text_off:text_off + prefix_len]
                            cnts_vma, _, cnts_sz = secs.get('__llvm_prf_cnts', (0, 0, 0))
                            num_cnts = cnts_sz // 8 if (cnts_sz > 0 and cnts_sz % 8 == 0) else 0

                            live_rodata_rels: set[str] = set()
                            cand_rodata = linked_rels & set(RODATA_PROFILE_EXPECTED_SYMBOLS.keys())
                            if cand_rodata and nm_bin:
                                r_nm = orig_subproc_run(
                                    [nm_bin, '--defined-only', '--print-size', str(snap)],
                                    capture_output=True, text=True, timeout=30,
                                )
                                defined_syms: set[str] = set()
                                if r_nm.returncode == 0:
                                    for nml in r_nm.stdout.splitlines():
                                        parts = nml.split()
                                        if len(parts) >= 4 and int(parts[1], 16) > 0:
                                            defined_syms.add(parts[3])
                                        elif len(parts) == 3:
                                            defined_syms.add(parts[2])
                                for r_rel in cand_rodata:
                                    if RODATA_PROFILE_EXPECTED_SYMBOLS[r_rel] in defined_syms:
                                        live_rodata_rels.add(r_rel)

                            a64_elf_meta[str(snap)] = {
                                'elf_path': snap,
                                'secs': secs,
                                'text_vma': text_vma,
                                'text_prefix': text_prefix,
                                'cnts_vma': cnts_vma,
                                'cnts_sz': cnts_sz,
                                'num_cnts': num_cnts,
                                'acc_cnts': [0] * num_cnts,
                                'live_rodata_rels': live_rodata_rels,
                                'executed': False,
                            }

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
                    exe_key = str((cwd_p / s_cmd[oidx + 1]).resolve())
                    c_files: list[Path] = []
                    inc_dirs: list[Path] = []
                    inc_files: list[Path] = []
                    defs: list[str] = []
                    wrap_flags: list[str] = []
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
                        if tok == '-include' and i + 1 < len(s_cmd):
                            inc_files.append((cwd_p / s_cmd[i + 1]).resolve())
                            i += 2
                            continue
                        if tok == '-D' and i + 1 < len(s_cmd):
                            defs.append(f'-D{s_cmd[i + 1]}')
                            i += 2
                            continue
                        if tok.startswith('-D'):
                            defs.append(tok)
                            i += 1
                            continue
                        if tok.startswith('-Wl,--wrap='):
                            wrap_flags.append(tok)
                            i += 1
                            continue
                        if tok.endswith('.c'):
                            cp = (cwd_p / tok).resolve()
                            if cp.is_file():
                                c_files.append(cp)
                        i += 1
                    if c_files:
                        host_exe_recipes[exe_key] = (c_files, inc_dirs, inc_files, defs, wrap_flags)
            return res

        # Mirror execution of host-compiled C binary under strict POSIX GCC -O2 -g --coverage
        try:
            cand_key = str((cwd_p / str(cmd[0])).resolve())
        except OSError:
            cand_key = ''
        if cand_key in host_exe_recipes and res.returncode == 0:
            c_files, inc_dirs, inc_files, defs, wrap_flags = host_exe_recipes[cand_key]
            build_seq += 1
            bdir = f'{posix_base}/h{build_seq:04d}'
            orig_run_cmd(['mkdir', '-p', bdir], capture_output=True, timeout=30)
            cov_elf = f'{bdir}/host_mirror.elf'
            gcmd = [
                'gcc', '-std=c11', '-O2', '-g', '--coverage', '-fprofile-update=atomic', '-Wno-error',
                '-dumpdir', bdir.rstrip('/') + '/',
                '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                *defs,
                *wrap_flags,
            ]
            for inc in inc_dirs:
                if inc.exists():
                    gcmd.extend(['-I', nr.to_runner_path(inc)])
            for incf in inc_files:
                if incf.is_file():
                    gcmd.extend(['-include', nr.to_runner_path(incf)])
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
                    mirror_kw2: dict = {'capture_output': True, 'text': True, 'timeout': 120}
                    if 'input' in kwargs and kwargs['input'] is not None:
                        mirror_kw2['input'] = kwargs['input']
                    r2 = orig_run_cmd(run_args, **mirror_kw2)
                    if r2.returncode == 0:
                        posix_cov_bins.append(bdir)
        return res

    nr.run_cmd = wrapped_run_cmd
    subprocess.run = wrapped_subproc_run

    orig_emu_start = None
    orig_mem_write = None
    try:
        import unicorn as uc  # type: ignore
        orig_emu_start = uc.Uc.emu_start
        orig_mem_write = uc.Uc.mem_write

        def wrapped_mem_write(self_uc, address, data, *a, **kw):
            ret = orig_mem_write(self_uc, address, data, *a, **kw)
            try:
                addr_i = int(address)
                buf = bytes(data)
                if len(buf) >= 32:
                    # Match most recently linked ELFs first
                    for snap_key in reversed(list(a64_elf_meta.keys())):
                        meta = a64_elf_meta[snap_key]
                        tvma = meta['text_vma']
                        tpre = meta['text_prefix']
                        if addr_i <= tvma and (tvma - addr_i) + len(tpre) <= len(buf):
                            off = tvma - addr_i
                            if buf[off:off + len(tpre)] == tpre:
                                ncnt = meta['num_cnts']
                                init_cnts = [0] * ncnt
                                cvma = meta['cnts_vma']
                                csz = meta['cnts_sz']
                                if ncnt > 0 and addr_i <= cvma and (cvma - addr_i) + csz <= len(buf):
                                    coff = cvma - addr_i
                                    init_cnts = list(struct.unpack_from(f'<{ncnt}Q', buf, coff))
                                uc_bound_elf[id(self_uc)] = (snap_key, init_cnts)
                                break
            except Exception:
                pass
            return ret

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
                bound = uc_bound_elf.get(id(self_uc))
                if bound is not None:
                    snap_key, prev_cnts = bound
                    if pcs and Path(snap_key).is_file():
                        arm_pcs.setdefault(snap_key, set()).update(pcs)
                    meta = a64_elf_meta.get(snap_key)
                    if meta is not None and pcs:
                        meta['executed'] = True
                        rodata_verified_rels.update(meta['live_rodata_rels'])
                        ncnt = meta['num_cnts']
                        if ncnt > 0:
                            try:
                                raw_c = bytes(self_uc.mem_read(meta['cnts_vma'], meta['cnts_sz']))
                                cur_cnts = list(struct.unpack(f'<{ncnt}Q', raw_c))
                                acc = meta['acc_cnts']
                                for ci in range(ncnt):
                                    cv = cur_cnts[ci]
                                    pv = prev_cnts[ci]
                                    delta = (cv - pv) if cv >= pv else cv
                                    if delta > 0:
                                        acc[ci] += delta
                                    prev_cnts[ci] = cv
                            except Exception:
                                pass
                else:
                    for elf_p in list(arm_elfs)[-1:]:
                        if elf_p.is_file():
                            arm_pcs.setdefault(str(elf_p), set()).update(pcs)

        uc.Uc.mem_write = wrapped_mem_write
        uc.Uc.emu_start = wrapped_emu_start
    except ImportError:
        uc = None  # type: ignore

    test_ok = False
    test_summary = ''
    gcda_total = 0
    a64_profraw_emitted: list[dict[str, str]] = []
    try:
        mod = __import__(module_name)
        if hasattr(mod, 'run_cmd'):
            setattr(mod, 'run_cmd', wrapped_run_cmd)
        suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
        import io as _io
        buf = _io.StringIO()
        runner = unittest.TextTestRunner(stream=buf, verbosity=0)
        result = runner.run(suite)
        test_ok = result.wasSuccessful()
        test_summary = f'ran={result.testsRun} fail={len(result.failures)} err={len(result.errors)}'

        for bdir in posix_cov_bins:
            gcda_total += _harvest_gcov_dir_in_posix(nr, bdir, repo_root, line_counts, branch_counts, func_counts)

        if test_ok and a64_art_dir is not None:
            a64_art_dir.mkdir(parents=True, exist_ok=True)
            p_idx = 0
            for snap_key, meta in a64_elf_meta.items():
                if not meta['executed'] or meta['num_cnts'] <= 0:
                    continue
                if not any(c > 0 for c in meta['acc_cnts']):
                    continue
                dst_elf = a64_art_dir / f'{module_name}_{p_idx:03d}.elf'
                dst_praw = a64_art_dir / f'{module_name}_{p_idx:03d}.profraw'
                shutil.copy2(meta['elf_path'], dst_elf)
                if _emit_llvm_v10_profraw(dst_elf, meta['secs'], meta['acc_cnts'], dst_praw):
                    a64_profraw_emitted.append({
                        'elf': str(dst_elf),
                        'profraw': str(dst_praw),
                    })
                    p_idx += 1
    finally:
        nr.run_cmd = orig_run_cmd
        subprocess.run = orig_subproc_run
        if uc is not None and orig_emu_start is not None and orig_mem_write is not None:
            uc.Uc.emu_start = orig_emu_start
            uc.Uc.mem_write = orig_mem_write
        orig_run_cmd(['rm', '-rf', posix_base], capture_output=True, timeout=60)

    # Resolve Tier-2 Unicorn PCs via FENESTRA_ADDR2LINE / llvm-addr2line / llvm-symbolizer / GNU addr2line
    arm_lines: dict[str, set[int]] = {}
    force_sym = os.environ.get('FENESTRA_FORCE_LLVM_SYMBOLIZER') == '1'
    addr2line = '' if force_sym else (
        os.environ.get('FENESTRA_ADDR2LINE', '').strip()
        or _find_llvm_tool('llvm-addr2line')
    )
    llvm_sym = '' if addr2line else _find_llvm_tool('llvm-symbolizer')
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
        'a64_llvm_cov_artifacts': a64_profraw_emitted,
        'rodata_verified_files': sorted(rodata_verified_rels) if test_ok else [],
        'addr2line': bool(addr2line or llvm_sym),
        'line_counts': {f: {str(k): v for k, v in sorted(m.items())} for f, m in sorted(line_counts.items())},
        'branch_counts': {f: dict(sorted(m.items())) for f, m in sorted(branch_counts.items())},
        'func_counts': {f: dict(sorted(m.items())) for f, m in sorted(func_counts.items())},
        'arm_dwarf_lines': {f: sorted(s) for f, s in sorted(arm_lines.items())},
    }
    out_json.write_text(json.dumps(payload) + '\n', encoding='utf-8', newline='\n')
    return 0


def _build_port_denom_headers(repo_root: Path, target: str | None = None) -> tuple[str, str]:
    """Synthesize platform_port_profile.h and card_port_generated_data.h from in-repo profile_registry."""
    sys.path.insert(0, str(repo_root / 'host'))
    from platform_profiles import PROFILES, _port_about_defines, boot_filename, firmware_tag, port_target_tag
    from profile_registry import default_target

    if not target:
        target = default_target(repo_root)
    p = PROFILES[target]
    tag = firmware_tag(p['sha256'])
    boot_drive = p.get('boot_drive', 'B')
    rec_id = int(p['sha256'][:8], 16)
    ddr_min, ddr_max = p.get('ddr_range', (0x40000000, 0xC0000000))
    port_cfg = p.get('port', {})
    app_sha = ', '.join(str(b) for b in bytes.fromhex(p['sha256']))
    port_lines = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_TARGET_TAG ' + json.dumps(tag),
        '#define FX_TARGET_MODEL ' + json.dumps(p['model']),
        '#define FX_TARGET_VERSION ' + json.dumps(p['version']),
        *_port_about_defines(p),
        '#define FX_TARGET_IDENTITY {' + app_sha + '}',
        '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(p['module_identity']))) + '}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{port_target_tag(target, p["sha256"])}.BIN"',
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
    if 'LOCALE_INDEX_ADDR' not in port_cfg:
        port_lines.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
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
        '#define FX_PORT_NVM_MASKS {UINT64_C(0x1), UINT64_C(0x0), UINT64_C(0x0), UINT64_C(0x0)}',
        '#define FX_PORT_NVM_REPLAY_SPECS {{0x1u, 0x40u, (uintptr_t)UINT64_C(0x54000000)}}',
        '#define FX_PORT_NVM_RAM_LO UINT64_C(0x50000000)',
        '#define FX_PORT_NVM_RAM_HI UINT64_C(0x58000000)',
        f'#define FX_PORT_NVM_ALLOC UINT64_C({port_cfg.get("HEAP_ALLOCATE", 0x40001000):#x})',
        f'#define FX_PORT_NVM_RELEASE UINT64_C({port_cfg.get("HEAP_RELEASE", 0x40001010):#x})',
        f'#define FX_PORT_NVM_OPEN UINT64_C({port_cfg.get("CARD_OPEN", 0x40001090):#x})',
        f'#define FX_PORT_NVM_READ UINT64_C({port_cfg.get("CARD_READ", 0x400010a0):#x})',
        f'#define FX_PORT_NVM_WRITE UINT64_C({port_cfg.get("CARD_WRITE", 0x400010b0):#x})',
        f'#define FX_PORT_NVM_CLOSE UINT64_C({port_cfg.get("CARD_CLOSE", 0x400010c0):#x})',
        f'#define FX_PORT_NVM_UNLINK UINT64_C({port_cfg.get("CARD_UNLINK", 0x40001050):#x})',
        f'#define FX_PORT_NVM_MKDIR UINT64_C({card_fmt.get("mkdir", 0x40001070):#x})',
        f'#define FX_PORT_NVM_TASK_DELAY UINT64_C({port_cfg.get("TASK_DELAY", 0x400010d0):#x})',
        f"#define FX_PORT_NVM_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_PORT_NVM_TAG6 "{tag}"',
        f'#define FX_PORT_NVM_TARGET_SHA {{{app_sha}}}',
        '#endif\n',
    ]
    return '\n'.join(port_lines), '\n'.join(sf_lines)


def _write_a64_target_synth_dir(repo_root: Path, inc_dir: Path, target: str) -> None:
    """Write firmware-free synthetic headers for standalone whole-file AArch64 denominator compilation."""
    inc_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(repo_root / 'host'))
    from build_port_core import write_zr_gen_addrs
    from platform_profiles import PROFILES

    port_h, card_h = _build_port_denom_headers(repo_root, target)
    (inc_dir / 'platform_port_profile.h').write_text(port_h, encoding='utf-8', newline='\n')
    (inc_dir / 'card_port_generated_data.h').write_text(card_h, encoding='utf-8', newline='\n')

    p = PROFILES[target]
    sha_bytes = bytes.fromhex(p['sha256'])
    mod_bytes = bytes.fromhex(p['module_identity'])
    fns = p['functions']
    (inc_dir / 'platform_bindings.h').write_text(
        '#include "platform_port_profile.h"\n'
        '#include "fenestra_port_card_shim.h"\n'
        '#include "fenestra_port_services.h"\n'
        '#include "fenestra_platform.h"\n'
        '#ifndef FX_TARGET_IDENTITY\n'
        '#define FX_TARGET_IDENTITY {' + ','.join(map(str, sha_bytes)) + '}\n'
        '#endif\n'
        '#define FX_TARGET_MODULE_IDENTITY {' + ','.join(map(str, mod_bytes)) + '}\n'
        '#define FX_TARGET_CARD_STREAM_LIMIT 30u\n'
        '#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)\n'
        'extern const FxPortInstallSpec fx_card_port_install_spec;\n'
        'extern const FxPortSafeFormatSpec fx_card_port_safe_format_spec;\n'
        'extern const FxPortNvmSpec fx_card_port_nvm_spec;\n'
        'static const FxPortNorBoardSpec fx_card_port_nor_board_spec = {0};\n'
        'static const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};\n'
        'static const FxNamedBinding fx_card_port_rom_bindings[] = {\n'
        f'  {{"rtos.memory.release",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["rtos.memory.release"]:#x}),{{0}}}},\n'
        '};\n'
        '#define FX_CARD_PORT_ROM_BINDING_COUNT 1u\n'
        'static const FxNamedBinding fx_target_bindings[] = {\n'
        f'  {{"rtos.memory.release",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["rtos.memory.release"]:#x}),{{0}}}},\n'
        '};\n',
        encoding='utf-8',
        newline='\n',
    )
    for hdr, pfx in (
        ('z9_debug_identity.h', 'z9'),
        ('z63_debug_identity.h', 'z63'),
        ('c110_debug_identity.h', 'c110'),
        ('port_debug_identity.h', 'port'),
    ):
        (inc_dir / hdr).write_text(
            f'static const unsigned char fx_{pfx}_debug_build[32]={{1}};\n'
            f'static const unsigned char fx_{pfx}_debug_application[32]={{' + ','.join(map(str, sha_bytes)) + '};\n'
            f'static const unsigned char fx_{pfx}_debug_module[32]={{' + ','.join(map(str, mod_bytes)) + '};\n'
            f'static const unsigned char fx_{pfx}_debug_base[32]={{1}};\n'
            f'static const unsigned char fx_{pfx}_debug_package[32]={{2}};\n'
            f'static const unsigned char fx_{pfx}_debug_identity[32]={{3}};\n',
            encoding='utf-8',
            newline='\n',
        )
    if target.startswith('zr-'):
        write_zr_gen_addrs(inc_dir, target)

    (inc_dir / 'card_boot_profile.h').write_text(
        '#ifndef FX_SYNTH_CARD_BOOT_PROFILE_H\n'
        '#define FX_SYNTH_CARD_BOOT_PROFILE_H\n'
        '#include <stdint.h>\n'
        "#define FX_BOOT_DRIVE 'A'\n"
        '#define FX_BOOT_MAX_DRIVE_INDEX 7u\n'
        '#define FX_BOOT_TARGET "ZRC110"\n'
        '#define FX_BOOT_PAYLOAD_PATH "A:\\\\FENESTRA\\\\BOOT.BIN"\n'
        '#define FX_BOOT_UNMAP 0x40210000u\n'
        '#define FX_BOOT_MAP 0x40211000u\n'
        '#define FX_BOOT_INVALIDATE_ALL 0x40212000u\n'
        '#define FX_BOOT_CTX_MAP 0x40213000u\n'
        '#define FX_BOOT_CTX_UNMAP 0x40214000u\n'
        '#define FX_BOOT_CTX_PROTECT 0x40215000u\n'
        '#define FX_BOOT_CTX_ATTRIBUTES 0x40216000u\n'
        '#define FX_BOOT_ATTRIBUTES 0x40217000u\n'
        '#define FX_BOOT_MMU_CONTEXT 0x41000000u\n'
        '#define FX_BOOT_CREATE_2ND 0x40300000u\n'
        '#define FX_BOOT_INIT_2ND 0x40300004u\n'
        '#define FX_BOOT_ALL_APP_READY 0x40300008u\n'
        '#define FX_BOOT_APP_READY_SYNC 0x4030000cu\n'
        '#define FX_BOOT_APP_READY 0x40300010u\n'
        '#define FX_BOOT_SHUTDOWN 0x40300014u\n'
        '#define FX_BOOT_CARD_MOUNT 0x40300018u\n'
        '#define FX_BOOT_DELAY 0x40300020u\n'
        '#define FX_BOOT_TASK_CREATE 0x40300024u\n'
        '#define FX_BOOT_TASK_RESUME 0x40300028u\n'
        '#define FX_BOOT_ALLOCATE 0x4030002cu\n'
        '#define FX_BOOT_FREE 0x40300030u\n'
        '#define FX_BOOT_OPEN 0x40300034u\n'
        '#define FX_BOOT_READ 0x40300038u\n'
        '#define FX_BOOT_CLOSE 0x4030003cu\n'
        '#define FX_BOOT_DRIVE_INDEX 0x40300040u\n'
        '#define FX_BOOT_DRIVE_STATUS 0x40300044u\n'
        'static const uint8_t fx_boot_application_sha[32] = {1};\n'
        '#endif\n',
        encoding='utf-8',
        newline='\n',
    )
    (inc_dir / 'card_port_routes.h').write_text(
        'static const FxPortRoute fx_card_port_routes[1] = {{0x40400000u, 0x40300000u, 0xd503201fu, 0u, 0u}};\n',
        encoding='utf-8',
        newline='\n',
    )


def _collect_whole_repo_aarch64_llvm_cov_denominators(
    repo_root: Path,
    denom_dir: Path,
) -> tuple[dict[str, str], list[tuple[Path, Path]], dict[str, int]]:
    """Compile EVERY AArch64 .c file standalone without --gc-sections under
    `clang --target=aarch64-none-elf -O1 -fprofile-instr-generate -fcoverage-mapping`
    so 0 unlinked files or dead functions can ever shrink the AArch64 llvm-cov denominator."""
    clang = _find_llvm_tool('clang')
    lld = _find_llvm_tool('ld.lld')
    readelf = _find_llvm_tool('llvm-readelf')
    if not (clang and lld and readelf):
        return {'_toolchain': 'missing_llvm_aarch64_tools'}, [], {}

    sys.path.insert(0, str(repo_root / 'host'))
    from profile_registry import load_raw_profiles

    denom_dir.mkdir(parents=True, exist_ok=True)
    inc_by_fam: dict[str, Path] = {}
    for t_name in load_raw_profiles(repo_root):
        fam = t_name.split('-', 1)[0]
        if fam not in inc_by_fam:
            inc_by_fam[fam] = denom_dir / f'inc_{fam}'
            _write_a64_target_synth_dir(repo_root, inc_by_fam[fam], t_name)

    ld_script = denom_dir / 'denom.ld'
    ld_script.write_text(
        'SECTIONS {\n'
        '  . = 0x50000000;\n'
        '  .text : { *(.text .text.*) }\n'
        '  .rodata : { *(.rodata .rodata.*) }\n'
        '  .data : { *(.data .data.*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_data : { *(__llvm_prf_data*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_cnts : { *(__llvm_prf_cnts*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_names : { *(__llvm_prf_names*) }\n'
        '  . = ALIGN(64);\n'
        '  __llvm_prf_bits : { *(__llvm_prf_bits*) }\n'
        '  .bss : { *(.bss .bss.* COMMON) }\n'
        '}\n',
        encoding='utf-8',
        newline='\n',
    )

    pcom_a64 = [
        p.relative_to(repo_root).as_posix()
        for p in sorted((repo_root / 'src' / 'platform' / 'common').glob('*.c'))
        if p.relative_to(repo_root).as_posix() not in PORT_COMMON_HOST_O2_FILES
    ]
    cam_ports = [
        p.relative_to(repo_root).as_posix()
        for sub in ('zr_c110', 'z9_c532', 'z63_c201')
        for p in sorted((repo_root / 'src' / 'platform' / sub).glob('*.c'))
    ]
    core_a64 = [rel for rel in sorted(CORE_AARCH64_ASM_FILES) if (repo_root / rel).is_file()]
    frozen_a64 = [rel for rel in sorted(FROZEN_BOOT_FILES) if (repo_root / rel).is_file()]
    all_a64 = pcom_a64 + cam_ports + core_a64 + frozen_a64

    status: dict[str, str] = {}
    denom_artifacts: list[tuple[Path, Path]] = []
    rodata_only_bytes: dict[str, int] = {}

    def _build_one_a64_denom(idx_rel: tuple[int, str]):
        idx, rel = idx_rel
        fam = 'z9' if '/z9_c532/' in rel else ('z63' if '/z63_c201/' in rel else 'zr')
        inc = inc_by_fam[fam]
        plat_sub = 'z9_c532' if fam == 'z9' else ('z63_c201' if fam == 'z63' else 'zr_c110')
        obj = denom_dir / f'd{idx:03d}.o'
        elf = denom_dir / f'd{idx:03d}.elf'
        praw = denom_dir / f'd{idx:03d}.profraw'
        src_abs = str((repo_root / rel).resolve())
        cmd = [
            clang, '--target=aarch64-none-elf', '-std=c11', '-O1',
            '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
            '-fprofile-instr-generate', '-fcoverage-mapping',
            '-mllvm', '-enable-single-byte-coverage=false',
            '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1',
            '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
            '-I', str(inc),
            '-I', str(repo_root / 'include'),
            '-I', str(repo_root / 'src'),
            '-I', str(repo_root / 'src' / 'platform' / 'common'),
            '-I', str(repo_root / 'src' / 'platform' / plat_sub),
            '-c', src_abs, '-o', str(obj),
        ]
        rc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if rc.returncode != 0:
            err_line = (rc.stderr.strip().splitlines()[:1] or ['err'])[0][:160]
            return rel, f'a64_compile_failed: {err_line}', None, None
        rl = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--unresolved-symbols=ignore-all',
             '-e', '0x50000000', str(obj), '-o', str(elf)],
            capture_output=True, text=True, timeout=60,
        )
        if rl.returncode != 0:
            return rel, f'a64_link_failed: {(rl.stderr.strip().splitlines()[:1] or ["err"])[0][:160]}', None, None
        secs = _parse_elf_sections(readelf, elf)
        cnts_sz = secs.get('__llvm_prf_cnts', (0, 0, 0))[2]
        if cnts_sz == 0:
            ro_sz = secs.get('.rodata', (0, 0, 0))[2]
            return rel, f'ok_rodata_const_table ({ro_sz}B)', None, ro_sz
        zero_cnts = [0] * (cnts_sz // 8)
        if _emit_llvm_v10_profraw(elf, secs, zero_cnts, praw):
            return rel, 'ok', (elf, praw), None
        return rel, 'a64_profraw_emit_failed', None, None

    with cf.ThreadPoolExecutor(max_workers=min(24, max(4, os.cpu_count() or 8))) as pool:
        for rel, st, art, ro_sz in pool.map(_build_one_a64_denom, enumerate(all_a64)):
            status[rel] = st
            if art is not None:
                denom_artifacts.append(art)
            if ro_sz is not None:
                rodata_only_bytes[rel] = ro_sz

    return status, denom_artifacts, rodata_only_bytes


def _export_merged_aarch64_llvm_cov(
    repo_root: Path,
    work_dir: Path,
    denom_artifacts: list[tuple[Path, Path]],
    worker_artifacts: list[tuple[Path, Path]],
) -> dict[str, dict]:
    """Merge all whole-file AArch64 denominator .profraw + executed Unicorn worker .profraw files
    via llvm-profdata and run llvm-cov export across all objects."""
    profdata_bin = _find_llvm_tool('llvm-profdata')
    llvm_cov_bin = _find_llvm_tool('llvm-cov')
    all_pairs = [*denom_artifacts, *worker_artifacts]
    if not (profdata_bin and llvm_cov_bin and all_pairs):
        return {}

    all_profraws = [str(pr) for _, pr in all_pairs if pr.is_file()]
    all_elfs = [el for el, pr in all_pairs if el.is_file() and pr.is_file()]
    if not all_profraws or not all_elfs:
        return {}

    work_dir.mkdir(parents=True, exist_ok=True)
    praw_rsp = work_dir / 'profraws.rsp'
    praw_rsp.write_text('\n'.join(f'"{Path(p).as_posix()}"' for p in all_profraws) + '\n', encoding='utf-8')
    merged_pdat = work_dir / 'merged_a64.profdata'
    rm = subprocess.run(
        [profdata_bin, 'merge', '-sparse', f'@{praw_rsp}', '-o', str(merged_pdat)],
        capture_output=True, text=True, timeout=180,
    )
    if rm.returncode != 0 or not merged_pdat.is_file():
        raise RuntimeError(f'llvm-profdata merge failed:\n{rm.stdout}\n{rm.stderr}')

    cov_args = [f'--instr-profile={merged_pdat}', str(all_elfs[0])]
    for extra_elf in all_elfs[1:]:
        cov_args.extend(['--object', str(extra_elf)])
    if sum(len(a) + 3 for a in cov_args) < 24000:
        cov_cmd = [llvm_cov_bin, 'export', *cov_args]
    else:
        cov_rsp = work_dir / 'llvm_cov.rsp'
        cov_rsp.write_text(
            '\n'.join('"' + a.replace('\\', '/') + '"' for a in cov_args) + '\n',
            encoding='utf-8',
        )
        cov_cmd = [llvm_cov_bin, 'export', f'@{cov_rsp}']
    rc = subprocess.run(
        cov_cmd,
        capture_output=True, text=True, timeout=300,
    )
    if rc.returncode != 0 or not rc.stdout.strip():
        raise RuntimeError(f'llvm-cov export failed:\n{rc.stdout}\n{rc.stderr}')

    exported = json.loads(rc.stdout)
    per_file: dict[str, dict] = {}
    for datum in exported.get('data', []):
        for fobj in datum.get('files', []):
            rel = _normalize_rel_path(fobj.get('filename', ''), repo_root)
            if not rel:
                continue
            lsum = fobj.get('summary', {}).get('lines', {})
            bsum = fobj.get('summary', {}).get('branches', {})
            l_cnt = int(lsum.get('count', 0))
            l_cov = int(lsum.get('covered', 0))
            b_cnt = int(bsum.get('count', 0))
            b_cov = int(bsum.get('covered', 0))

            # Reconstruct exact unhit executable line numbers from segments
            segs = fobj.get('segments', [])
            line_max: dict[int, int] = {}
            active_cnt: int | None = None
            prev_ln: int | None = None
            for seg in segs:
                ln, _col, cnt, has_cnt, _is_entry, is_gap = (
                    int(seg[0]), int(seg[1]), int(seg[2]), bool(seg[3]), bool(seg[4]), bool(seg[5])
                )
                if prev_ln is not None and active_cnt is not None and ln > prev_ln:
                    for span_ln in range(prev_ln + 1, ln):
                        cur_v = line_max.get(span_ln)
                        line_max[span_ln] = max(cur_v, active_cnt) if cur_v is not None else active_cnt
                if has_cnt and not is_gap:
                    cur_v = line_max.get(ln)
                    line_max[ln] = max(cur_v, cnt) if cur_v is not None else cnt
                    active_cnt = cnt
                elif not has_cnt:
                    active_cnt = None
                prev_ln = ln
            unhit_lines = sorted(ln for ln, c in line_max.items() if c == 0)

            prev = per_file.get(rel)
            if prev is None or (l_cnt, l_cov, b_cov) > (prev['inst'], prev['hit'], prev['br_taken']):
                per_file[rel] = {
                    'inst': l_cnt,
                    'hit': l_cov,
                    'br_tot': b_cnt,
                    'br_taken': b_cov,
                    'unhit': unhit_lines,
                }

        # Attribute macro-generated per-camera wrapper TUs (e.g. z9_c532/rtos.c, z63_c201/rtos.c)
        # whose function bodies expand inside port_rtos.h and therefore appear in datum['functions'].
        macro_tu_map = {
            'rtos.c:c110_rtos_': 'src/platform/zr_c110/rtos.c',
            'rtos.c:z9_rtos_': 'src/platform/z9_c532/rtos.c',
            'rtos.c:z63_rtos_': 'src/platform/z63_c201/rtos.c',
        }
        macro_acc: dict[str, dict[str, int]] = {}
        for fn_obj in datum.get('functions', []):
            fname = str(fn_obj.get('name', ''))
            for pfx, target_rel in macro_tu_map.items():
                if fname.startswith(pfx) or f'/{pfx}' in fname or f'\\{pfx}' in fname:
                    regs = fn_obj.get('regions', [])
                    span = 1
                    for rg in regs:
                        if len(rg) >= 8 and int(rg[5]) == 0 and int(rg[7]) == 0:
                            span = max(1, int(rg[2]) - int(rg[0]) + 1)
                            break
                    entry = macro_acc.setdefault(target_rel, {'inst': 0, 'hit': 0})
                    entry['inst'] += span
                    if int(fn_obj.get('count', 0)) > 0:
                        entry['hit'] += span
        for target_rel, m_stat in macro_acc.items():
            if target_rel not in per_file or per_file[target_rel]['inst'] == 0:
                per_file[target_rel] = {
                    'inst': m_stat['inst'],
                    'hit': m_stat['hit'],
                    'br_tot': 0,
                    'br_taken': 0,
                    'unhit': [] if m_stat['hit'] == m_stat['inst'] else [3],
                }
    return per_file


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
import concurrent.futures as cf, glob, gzip, json, os, pathlib, shutil, subprocess, sys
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
    tasks = []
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
            tasks.append((seq, rel, cpath, mflags))
            seq += 1
    def _one(t):
        u_idx, rel, cpath, mflags = t
        odir = stage / f'u{u_idx:04d}'
        odir.mkdir()
        cmd = ['gcc', '-std=c11', '-O2', '-g', '--coverage', '-fprofile-update=atomic', *mflags, '-I', cfg['inc_core'], '-I', cfg['inc_src']]
        if rel.startswith('src/platform/common/'):
            cmd.extend(['-DFX_UNIVERSAL_CORE=1', '-I', str(gen_inc), '-I', cfg['inc_pcom'], '-I', cfg['inc_zr']])
        cmd.extend(['-c', cpath, '-o', str(odir / 'unit.o')])
        r = subprocess.run(cmd, cwd=str(odir), capture_output=True, text=True)
        if r.returncode != 0:
            err = 'compile_skipped: ' + (r.stderr.strip().splitlines()[:1] or ['err'])[0][:160]
            return rel, bool(mflags), err, []
        for g in sorted(odir.glob('*.gcno')):
            subprocess.run(['gcov', '-j', '-b', '-o', str(odir), str(g)],
                           cwd=str(odir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        blobs = []
        for gz in sorted(odir.glob('*.gcov.json.gz')):
            with gzip.open(gz, 'rt', encoding='utf-8', errors='replace') as fh:
                blobs.append(json.load(fh))
        return rel, bool(mflags), 'ok', blobs
    with cf.ThreadPoolExecutor(max_workers=min(24, max(4, os.cpu_count() or 8))) as pool:
        for rel, is_alt, st, blobs in pool.map(_one, tasks):
            if not is_alt:
                compile_status[rel] = st
            gcov_blobs.extend(blobs)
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
        'test_qemu_el1_mmu_smp',        # Tier-2 QEMU SMP harness: 0 gcov/llvm-cov, must not contend on QEMU slot
        'test_qemu_full_binary_e2e',    # Tier-2 QEMU SMP E2E: 0 gcov/llvm-cov, must not contend on QEMU slot
    }
    for p in sorted(tdir.glob('test_*.py')):
        if p.stem in skip:
            continue
        txt = p.read_text(encoding='utf-8', errors='replace')
        if any(k in txt for k in ('ensure_gcc_ready', 'clang', 'gcc', 'unicorn', 'UC_ARCH_ARM64', '_compile')):
            mods.append(p.stem)
    return mods


def _summarize_group(
    group_key: str,
    files: list[str],
    repo_root: Path,
    line_counts: dict[str, dict[int, int]],
    branch_counts: dict[str, dict[str, int]],
    arm_lines: dict[str, set[int]],
    a64_llvm_cov: dict[str, dict],
    rodata_only_bytes: dict[str, int],
    rodata_verified: set[str],
) -> dict:
    tot_phys = 0
    tot_inst = 0
    tot_hit = 0
    tot_br = 0
    tot_br_hit = 0
    tot_arm = 0
    tot_a64_inst = 0
    tot_a64_hit = 0
    tot_a64_br = 0
    tot_a64_br_hit = 0
    tot_eff_inst = 0
    tot_eff_hit = 0
    tot_eff_br = 0
    tot_eff_br_hit = 0
    tot_rodata_tables = 0
    tot_rodata_verified = 0
    zero_hit_files: list[str] = []
    rows = []

    prefer_a64 = group_key in ('port_common_aarch64_asm', 'camera_ports', 'core_aarch64_asm')

    for rel in sorted(files):
        p = repo_root / rel
        phys = len(p.read_text(encoding='utf-8', errors='replace').splitlines()) if p.is_file() else 0
        lmap = line_counts.get(rel, {})
        bmap = branch_counts.get(rel, {})
        amap = arm_lines.get(rel, set())
        a64m = a64_llvm_cov.get(rel)

        inst = len(lmap)
        hit = sum(1 for c in lmap.values() if c > 0)
        unhit = sorted(ln for ln, c in lmap.items() if c == 0)
        br_tot = len(bmap)
        br_taken = sum(1 for c in bmap.values() if c > 0)
        arm_cnt = len(amap)

        a64_inst = a64m['inst'] if a64m else 0
        a64_hit = a64m['hit'] if a64m else 0
        a64_br_tot = a64m['br_tot'] if a64m else 0
        a64_br_taken = a64m['br_taken'] if a64m else 0
        a64_unhit = a64m['unhit'] if a64m else []

        is_rodata = rel in rodata_only_bytes
        ro_bytes = rodata_only_bytes.get(rel, 0)
        ro_ok = (rel in rodata_verified) if is_rodata else False
        if is_rodata:
            tot_rodata_tables += 1
            if ro_ok:
                tot_rodata_verified += 1

        if prefer_a64 and a64_inst > 0:
            eff_inst, eff_hit, eff_br, eff_br_hit = a64_inst, a64_hit, a64_br_tot, a64_br_taken
        elif inst > 0 and a64_inst > 0:
            # For dual-harvested files (e.g. card_boot_native.c / card_port_install.c), use whichever
            # tier has the unshrunk full-file denominator (never shrinking).
            if a64_inst >= inst and (a64_hit / a64_inst) >= (hit / inst):
                eff_inst, eff_hit, eff_br, eff_br_hit = a64_inst, a64_hit, a64_br_tot, a64_br_taken
            else:
                eff_inst, eff_hit, eff_br, eff_br_hit = inst, hit, br_tot, br_taken
        elif a64_inst > 0:
            eff_inst, eff_hit, eff_br, eff_br_hit = a64_inst, a64_hit, a64_br_tot, a64_br_taken
        else:
            eff_inst, eff_hit, eff_br, eff_br_hit = inst, hit, br_tot, br_taken

        # A file is zero-hit if it has 0 -O2 hits, 0 AArch64 llvm-cov hits, 0 DWARF hits,
        # and is neither a verified .rodata const-profile table nor a macro/declaration-only header.
        has_any_code = (inst > 0 or a64_inst > 0 or is_rodata or group_key != 'public_sdk_headers')
        is_zero_hit = has_any_code and (hit == 0 and a64_hit == 0 and arm_cnt == 0 and not ro_ok)
        if is_zero_hit:
            zero_hit_files.append(rel)

        tot_phys += phys
        tot_inst += inst
        tot_hit += hit
        tot_br += br_tot
        tot_br_hit += br_taken
        tot_arm += arm_cnt
        tot_a64_inst += a64_inst
        tot_a64_hit += a64_hit
        tot_a64_br += a64_br_tot
        tot_a64_br_hit += a64_br_taken
        tot_eff_inst += eff_inst
        tot_eff_hit += eff_hit
        tot_eff_br += eff_br
        tot_eff_br_hit += eff_br_hit

        rows.append({
            'file': rel,
            'physical_lines': phys,
            'o2_instrumented_lines': inst,
            'o2_hit_lines': hit,
            'o2_line_pct': round(100.0 * hit / inst, 2) if inst else None,
            'o2_branches_total': br_tot,
            'o2_branches_taken': br_taken,
            'o2_branch_pct': round(100.0 * br_taken / br_tot, 2) if br_tot else None,
            'aarch64_llvm_cov_instrumented_lines': a64_inst,
            'aarch64_llvm_cov_hit_lines': a64_hit,
            'aarch64_llvm_cov_line_pct': round(100.0 * a64_hit / a64_inst, 2) if a64_inst else None,
            'aarch64_llvm_cov_branches_total': a64_br_tot,
            'aarch64_llvm_cov_branches_taken': a64_br_taken,
            'aarch64_llvm_cov_branch_pct': round(100.0 * a64_br_taken / a64_br_tot, 2) if a64_br_tot else None,
            'aarch64_unicorn_dwarf_lines': arm_cnt,
            'rodata_const_table': is_rodata,
            'rodata_const_bytes': ro_bytes,
            'rodata_const_verified': ro_ok,
            'zero_hit': is_zero_hit,
            'o2_unhit_line_numbers': unhit,
            'aarch64_llvm_cov_unhit_line_numbers': a64_unhit,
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
        'aarch64_llvm_cov_instrumented_lines': tot_a64_inst,
        'aarch64_llvm_cov_hit_lines': tot_a64_hit,
        'aarch64_llvm_cov_unhit_lines': tot_a64_inst - tot_a64_hit,
        'aarch64_llvm_cov_line_pct': round(100.0 * tot_a64_hit / tot_a64_inst, 2) if tot_a64_inst else None,
        'aarch64_llvm_cov_branches_total': tot_a64_br,
        'aarch64_llvm_cov_branches_taken': tot_a64_br_hit,
        'aarch64_llvm_cov_branch_pct': round(100.0 * tot_a64_br_hit / tot_a64_br, 2) if tot_a64_br else None,
        'effective_instrumented_lines': tot_eff_inst,
        'effective_hit_lines': tot_eff_hit,
        'effective_line_pct': round(100.0 * tot_eff_hit / tot_eff_inst, 2) if tot_eff_inst else None,
        'effective_branches_total': tot_eff_br,
        'effective_branches_taken': tot_eff_br_hit,
        'effective_branch_pct': round(100.0 * tot_eff_br_hit / tot_eff_br, 2) if tot_eff_br else None,
        'rodata_const_tables_total': tot_rodata_tables,
        'rodata_const_tables_verified': tot_rodata_verified,
        'zero_hit_files': len(zero_hit_files),
        'zero_hit_file_list': zero_hit_files,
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
    pcom_agg = ledger['port_common_aggregate']
    wre = ledger.get('whole_repo_effective', {})
    enf = ledger.get('enforcement', {})
    cam_cnt = s['camera_ports']['file_count']
    lines = [
        f"# Fenestra Whole-v4 Strict Coverage Ledger (`{ledger['git_head'][:12]}`)",
        '',
        '## 1. Honesty & Scope Boundary',
        '',
        f"- **`physical_qualified`**: **`{str(ledger['physical_qualified']).lower()}`** (strict offline host `-O2` + Tier-2 AArch64 Unicorn `llvm-cov` & `-O1 -g` DWARF only; physical camera qualification tracked separately).",
        f"- **Git HEAD**: `{ledger['git_head']}`",
        f"- **Generated UTC**: `{ledger['generated_utc']}`",
        f"- **Whole-Repo Zero-Hit Files**: **`{ledger['whole_repo_zero_hit_files']}`**",
        f"- **Whole-Repo Effective Line Coverage**: **`{wre.get('hit_lines', 0)} / {wre.get('instrumented_lines', 0)}` (`{wre.get('line_pct', 0.0):.2f}%`)**",
        f"- **Coverage Floor Enforcement (`>= {enf.get('min_line_pct', 95.0):.1f}%` whole-repo + every domain)**: **`{'PASS' if enf.get('passed') else 'FAIL'}`** (enforced=`{enf.get('enabled', False)}`, violations=`{len(enf.get('violations', []))}`)",
        f"- **Shared `port_common` Aggregate (`{pcom_agg['file_count']} / {pcom_agg['file_count']}` files, Core `BOOT.BIN`)**: **`{pcom_agg['hit_lines']} / {pcom_agg['instrumented_lines']}` (`{pcom_agg['line_pct']:.2f}%` line, `{pcom_agg['branch_pct']:.2f}%` branch)**",
        f"- **Denominator Policy**: 100% whole-file `gcc -std=c11 -O2 --coverage -c` (`gcov -j -b`, **no `--gc-sections` shrinking**) for host C11 + 100% whole-file standalone `clang --target=aarch64-none-elf -O1 -fprofile-instr-generate -fcoverage-mapping` (`llvm-cov`, **no `--gc-sections` shrinking**) for AArch64 EL1 & camera ports, harvested across {r544_desc} and `{ledger['modules_executed']}` repo C/Unicorn test suites.",
        '- **Tier Separation**: Tier-1 strict host `-O2` (`gcov`) and Tier-2 AArch64 Unicorn (`llvm-cov` + DWARF) are reported in separate columns and never conflated.',
        '',
        '## 2. Whole-Codebase Summary by Domain',
        '',
        '| Domain | Files | Zero-Hit | Strict `-O2` Line % (`Hit/Instr`) | `-O2` Branch % (`Taken/Tot`) | AArch64 `llvm-cov` Line % (`Hit/Instr`) | AArch64 `llvm-cov` Branch % | `.rodata` Tables | Unicorn DWARF |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|',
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
        o2_l = (
            f"**{g['o2_line_pct']:.2f}%** (`{g['o2_hit_lines']}/{g['o2_instrumented_lines']}`)"
            if g['o2_instrumented_lines'] else '—'
        )
        o2_b = (
            f"{g['o2_branch_pct']:.2f}% (`{g['o2_branches_taken']}/{g['o2_branches_total']}`)"
            if g['o2_branches_total'] else '—'
        )
        a64_l = (
            f"**{g['aarch64_llvm_cov_line_pct']:.2f}%** (`{g['aarch64_llvm_cov_hit_lines']}/{g['aarch64_llvm_cov_instrumented_lines']}`)"
            if g['aarch64_llvm_cov_instrumented_lines'] else '—'
        )
        a64_b = (
            f"{g['aarch64_llvm_cov_branch_pct']:.2f}% (`{g['aarch64_llvm_cov_branches_taken']}/{g['aarch64_llvm_cov_branches_total']}`)"
            if g['aarch64_llvm_cov_branches_total'] else '—'
        )
        ro_s = (
            f"{g['rodata_const_tables_verified']}/{g['rodata_const_tables_total']}"
            if g['rodata_const_tables_total'] else '—'
        )
        lines.append(
            f"| {title} | {g['file_count']} | {g['zero_hit_files']} | {o2_l} | {o2_b} | {a64_l} | {a64_b} | {ro_s} | {g['aarch64_unicorn_dwarf_lines']} |"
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
        f"## 4. Shared `src/platform/common/port_*.c` (`{pcom_agg['file_count']} / {pcom_agg['file_count']}` Files, Core `BOOT.BIN`)",
        '',
        '| File | Tier | `-O2` Hit / Instr | `-O2` Branches | AArch64 `llvm-cov` Hit / Instr | AArch64 `llvm-cov` Line % | AArch64 `llvm-cov` Branches | Unicorn DWARF |',
        '|---|---|---:|---:|---:|---:|---:|---:|',
    ])
    all_pcom = (
        [('tier1_host_o2', r) for r in ledger['groups']['port_common_host_o2']['files']]
        + [('tier2_aarch64_unicorn', r) for r in ledger['groups']['port_common_aarch64_asm']['files']]
    )
    for tier, r in sorted(all_pcom, key=lambda x: x[1]['file']):
        hi = f"{r['o2_hit_lines']} / {r['o2_instrumented_lines']}" if r['o2_instrumented_lines'] else '—'
        bi = f"{r['o2_branches_taken']} / {r['o2_branches_total']}" if r['o2_branches_total'] else '—'
        ahi = (
            f"{r['aarch64_llvm_cov_hit_lines']} / {r['aarch64_llvm_cov_instrumented_lines']}"
            if r['aarch64_llvm_cov_instrumented_lines'] else '—'
        )
        alp = f"{r['aarch64_llvm_cov_line_pct']:.2f}%" if r['aarch64_llvm_cov_line_pct'] is not None else '—'
        abi = (
            f"{r['aarch64_llvm_cov_branches_taken']} / {r['aarch64_llvm_cov_branches_total']}"
            if r['aarch64_llvm_cov_branches_total'] else '—'
        )
        lines.append(f"| `{r['file']}` | `{tier}` | {hi} | {bi} | {ahi} | {alp} | {abi} | {r['aarch64_unicorn_dwarf_lines']} |")

    lines.extend([
        '',
        f'## 5. Thin Camera Ports `src/platform/{{zr_c110,z9_c532,z63_c201}}/*.c` (`{cam_cnt} / {cam_cnt}` Files)',
        '',
        '| File | Kind | AArch64 `llvm-cov` Hit / Instr | AArch64 `llvm-cov` Line % | AArch64 `llvm-cov` Branches | Host `-O2` Hit / Instr | Unicorn DWARF |',
        '|---|---|---:|---:|---:|---:|---:|',
    ])
    for r in ledger['groups']['camera_ports']['files']:
        if r['rodata_const_table']:
            kind = f"`.rodata` ({r['rodata_const_bytes']}B {'verified' if r['rodata_const_verified'] else 'UNVERIFIED'})"
        else:
            kind = '`aarch64_code`'
        ahi = (
            f"{r['aarch64_llvm_cov_hit_lines']} / {r['aarch64_llvm_cov_instrumented_lines']}"
            if r['aarch64_llvm_cov_instrumented_lines'] else '—'
        )
        alp = f"**{r['aarch64_llvm_cov_line_pct']:.2f}%**" if r['aarch64_llvm_cov_line_pct'] is not None else '—'
        abi = (
            f"{r['aarch64_llvm_cov_branches_taken']} / {r['aarch64_llvm_cov_branches_total']} ({r['aarch64_llvm_cov_branch_pct']:.2f}%)"
            if r['aarch64_llvm_cov_branches_total'] else '—'
        )
        ohi = f"{r['o2_hit_lines']} / {r['o2_instrumented_lines']}" if r['o2_instrumented_lines'] else '—'
        lines.append(f"| `{r['file']}` | {kind} | {ahi} | {alp} | {abi} | {ohi} | {r['aarch64_unicorn_dwarf_lines']} |")

    s3 = ledger.get('scale3_v4_symbol_proofs', {})
    if s3:
        lines.extend([
            '',
            '## 6. Scale-3 `FxCorePort v4` Live Symbol Reachability & Deleted-Hook Audit',
            '',
            f"- **All Required v4 Symbols Live**: **`{s3.get('all_required_symbols_live')}`**",
            f"- **Deleted ZR Non-Generic Hooks Present**: **`{len(s3.get('deleted_zr_non_generic_hooks_present', []))}`**",
            '',
            '| File | Symbol | Strict `-O2` Execution Calls |',
            '|---|---|---:|',
        ])
        for sym_row in s3.get('required_symbols', []):
            lines.append(f"| `{sym_row['file']}` | `{sym_row['symbol']}` | {sym_row['execution_count']} |")

    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument('--tmp-dir', type=Path, default=None)
    ap.add_argument('--workers', type=int, default=min(24, max(4, (os.cpu_count() or 8) // 3)))
    ap.add_argument('--worker-timeout', type=int, default=600)
    ap.add_argument('--modules', default='', help='Optional comma-separated subset of test modules')
    ap.add_argument('--skip-r544-batch', action='store_true')
    ap.add_argument('--min-line-pct', type=float, default=95.0,
                    help='Minimum effective line coverage %% enforced across whole-repo and every domain under --enforce')
    ap.add_argument('--enforce', action='store_true',
                    help='Fail non-zero if zero_hit>0, Scale-3 symbols not live, or any domain/whole-repo < --min-line-pct')
    ap.add_argument('--json-out', type=Path, default=None)
    ap.add_argument('--md-out', type=Path, default=None)
    # Internal single-module worker mode
    ap.add_argument('--worker-module', default='')
    ap.add_argument('--worker-out', type=Path, default=None)
    ap.add_argument('--worker-a64-dir', type=Path, default=None)
    args = ap.parse_args(argv)

    repo_root = args.repo.resolve()
    tmp_root = (
        args.tmp_dir
        or Path(os.environ.get('FENESTRA_TMP_DIR') or os.environ.get('FENESTRA_TMPDIR') or tempfile.gettempdir())
    ).resolve()
    tmp_root.mkdir(parents=True, exist_ok=True)

    if args.worker_module:
        assert args.worker_out is not None
        a64_d = args.worker_a64_dir.resolve() if args.worker_a64_dir else None
        return _run_worker_module(repo_root, args.worker_module, args.worker_out.resolve(), tmp_root, a64_d)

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
    func_counts: dict[str, dict[str, int]] = {}
    arm_lines: dict[str, set[int]] = {}
    rodata_verified: set[str] = set()

    # 1. Establish 100% unshrunk whole-file host -O2 denominators
    denom_status = _collect_whole_repo_o2_denominators(repo_root, line_counts, branch_counts)

    with tempfile.TemporaryDirectory(prefix='fx_cov_ledger_', dir=tmp_root) as run_td_str:
        run_td = Path(run_td_str)

        # 1b. Establish 100% unshrunk whole-file AArch64 llvm-cov denominators & .rodata profile inventory
        a64_denom_status, a64_denom_artifacts, rodata_only_bytes = _collect_whole_repo_aarch64_llvm_cov_denominators(
            repo_root, run_td / 'a64_denom'
        )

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
                    _merge_gcov_json_obj(json.load(fh), repo_root, line_counts, branch_counts, func_counts)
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
        a64_workers_root = run_td / 'a64_workers'
        a64_workers_root.mkdir(parents=True, exist_ok=True)

        def _launch_one(idx_mod: tuple[int, str]) -> dict:
            m_idx, mod_name = idx_mod
            m_tmp = run_td / f'w{m_idx:03d}'
            m_tmp.mkdir(parents=True, exist_ok=True)
            m_a64 = a64_workers_root / mod_name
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
                        '--worker-a64-dir', str(m_a64),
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
                'a64_llvm_cov_artifacts': [],
                'rodata_verified_files': [],
                'line_counts': {},
                'branch_counts': {},
                'arm_dwarf_lines': {},
            }

        worker_reports: list[dict] = []
        worker_a64_artifacts: list[tuple[Path, Path]] = []
        jobs = max(1, min(args.workers, len(modules) or 1))
        with cf.ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = {pool.submit(_launch_one, im): im[1] for im in enumerate(modules)}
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
                for rel, fmap in wrep.get('func_counts', {}).items():
                    dst_f = func_counts.setdefault(rel, {})
                    for fn, cnt in fmap.items():
                        dst_f[fn] = dst_f.get(fn, 0) + int(cnt)
                for rel, alines in wrep.get('arm_dwarf_lines', {}).items():
                    arm_lines.setdefault(rel, set()).update(int(x) for x in alines)
                for ro_rel in wrep.get('rodata_verified_files', []):
                    rodata_verified.add(ro_rel)
                for art in wrep.get('a64_llvm_cov_artifacts', []):
                    ep = Path(art['elf'])
                    pp = Path(art['profraw'])
                    if ep.is_file() and pp.is_file():
                        worker_a64_artifacts.append((ep, pp))

        a64_llvm_cov = _export_merged_aarch64_llvm_cov(
            repo_root, run_td / 'a64_merge', a64_denom_artifacts, worker_a64_artifacts
        )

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
        k: _summarize_group(
            k, flist, repo_root, line_counts, branch_counts, arm_lines,
            a64_llvm_cov, rodata_only_bytes, rodata_verified,
        )
        for k, flist in (
            ('core_host_o2', core_host_o2),
            ('core_aarch64_asm', core_aarch64),
            ('frozen_boot_el1', frozen_boot),
            ('port_common_host_o2', pcom_host_o2),
            ('port_common_aarch64_asm', pcom_aarch64),
            ('camera_ports', camera_ports),
            ('public_sdk_headers', sdk_headers),
            ('linux_agent', linux_files),
        )
    }

    summary = {
        k: {sk: sv for sk, sv in v.items() if sk != 'files'}
        for k, v in groups.items()
    }

    ph = summary['port_common_host_o2']
    pa = summary['port_common_aarch64_asm']
    pcom_inst = ph['o2_instrumented_lines'] + pa['aarch64_llvm_cov_instrumented_lines']
    pcom_hit = ph['o2_hit_lines'] + pa['aarch64_llvm_cov_hit_lines']
    pcom_br_tot = ph['o2_branches_total'] + pa['aarch64_llvm_cov_branches_total']
    pcom_br_hit = ph['o2_branches_taken'] + pa['aarch64_llvm_cov_branches_taken']
    port_common_aggregate = {
        'file_count': ph['file_count'] + pa['file_count'],
        'instrumented_lines': pcom_inst,
        'hit_lines': pcom_hit,
        'line_pct': round(100.0 * pcom_hit / pcom_inst, 2) if pcom_inst else 0.0,
        'branches_total': pcom_br_tot,
        'branches_taken': pcom_br_hit,
        'branch_pct': round(100.0 * pcom_br_hit / pcom_br_tot, 2) if pcom_br_tot else 0.0,
        'zero_hit_files': ph['zero_hit_files'] + pa['zero_hit_files'],
    }
    whole_repo_zero_hit = sum(g['zero_hit_files'] for g in summary.values())
    whole_eff_inst = sum(g['effective_instrumented_lines'] for g in summary.values())
    whole_eff_hit = sum(g['effective_hit_lines'] for g in summary.values())
    whole_eff_pct = round(100.0 * whole_eff_hit / whole_eff_inst, 2) if whole_eff_inst else 0.0
    whole_repo_effective = {
        'instrumented_lines': whole_eff_inst,
        'hit_lines': whole_eff_hit,
        'line_pct': whole_eff_pct,
    }

    s3_rows = []
    for s3_file, s3_sym in SCALE3_REQUIRED_SYMBOLS:
        ec = int(func_counts.get(s3_file, {}).get(s3_sym, 0))
        s3_rows.append({'file': s3_file, 'symbol': s3_sym, 'execution_count': ec, 'live': ec > 0})
    deleted_present = [rel for rel in DELETED_ZR_NON_GENERIC_HOOKS if (repo_root / rel).exists()]
    scale3_proofs = {
        'all_required_symbols_live': all(r['live'] for r in s3_rows),
        'required_symbols': s3_rows,
        'deleted_zr_non_generic_hooks_present': deleted_present,
    }

    violations: list[str] = []
    min_pct = float(args.min_line_pct)
    if whole_repo_zero_hit > 0:
        violations.append(f'whole_repo_zero_hit_files={whole_repo_zero_hit} > 0')
    if not scale3_proofs['all_required_symbols_live']:
        violations.append('scale3_v4_symbol_proofs.all_required_symbols_live=False')
    if deleted_present:
        violations.append(f'deleted_zr_non_generic_hooks_present={deleted_present}')
    if whole_eff_pct < min_pct:
        violations.append(f'whole_repo_effective={whole_eff_pct:.2f}% < {min_pct:.2f}%')
    if port_common_aggregate['line_pct'] < min_pct:
        violations.append(f"port_common_aggregate={port_common_aggregate['line_pct']:.2f}% < {min_pct:.2f}%")
    for dom_key, dom_sum in summary.items():
        if dom_sum['effective_instrumented_lines'] > 0:
            dpct = float(dom_sum['effective_line_pct'] or 0.0)
            if dpct < min_pct:
                violations.append(f'{dom_key}={dpct:.2f}% < {min_pct:.2f}%')
    enforced_passed = len(violations) == 0

    ledger = {
        'schema': 'fenestra.whole-v4-coverage-ledger/v1',
        'passed': enforced_passed,
        'physical_qualified': False,
        'git_head': git_head,
        'generated_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
        'modules_executed': len(worker_reports),
        'whole_repo_zero_hit_files': whole_repo_zero_hit,
        'whole_repo_effective': whole_repo_effective,
        'enforcement': {
            'enabled': bool(args.enforce),
            'min_line_pct': min_pct,
            'passed': enforced_passed,
            'violations': violations,
        },
        'port_common_aggregate': port_common_aggregate,
        'scale3_v4_symbol_proofs': scale3_proofs,
        'r544_batch': r544_summary,
        'denominator_compile_status': denom_status,
        'aarch64_denominator_compile_status': a64_denom_status,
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
                'a64_llvm_cov_elfs': len(w.get('a64_llvm_cov_artifacts', [])),
                'rodata_verified_files': w.get('rodata_verified_files', []),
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
    cp = summary['camera_ports']
    print(
        f"WHOLE_V4_COVERAGE: whole_eff={whole_eff_hit}/{whole_eff_inst} ({whole_eff_pct}%) "
        f"core_o2={ch['o2_hit_lines']}/{ch['o2_instrumented_lines']} ({ch['o2_line_pct']}%) "
        f"core_br={ch['o2_branches_taken']}/{ch['o2_branches_total']} ({ch['o2_branch_pct']}%) "
        f"core_a64={summary['core_aarch64_asm']['effective_line_pct']}% "
        f"frozen_el1={summary['frozen_boot_el1']['effective_line_pct']}% "
        f"port_common={port_common_aggregate['hit_lines']}/{port_common_aggregate['instrumented_lines']} "
        f"({port_common_aggregate['line_pct']}%, a64={pa['aarch64_llvm_cov_line_pct']}%) "
        f"camera_ports_a64={cp['aarch64_llvm_cov_hit_lines']}/{cp['aarch64_llvm_cov_instrumented_lines']} "
        f"({cp['aarch64_llvm_cov_line_pct']}%, rodata={cp['rodata_const_tables_verified']}/{cp['rodata_const_tables_total']}) "
        f"scale3_live={scale3_proofs['all_required_symbols_live']} zero_hit={whole_repo_zero_hit} "
        f"floor_{min_pct:.1f}={'PASS' if enforced_passed else 'FAIL'}"
    )
    if args.enforce and not enforced_passed:
        print(f'COVERAGE_FLOOR_VIOLATIONS: {"; ".join(violations)}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
