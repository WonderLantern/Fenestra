#!/usr/bin/env python3
"""Automated portable 24-mutant kill-rate verification gate for Fenestra v3.

Applies 24 realistic, subtle C semantic mutations across Core, Shared Port,
and Linux translation units inside isolated temporary worker sandboxes (never
modifying --repo in place). Enforces two strict anti-fake-kill invariants:

1. Compile-Validity Gate: Every mutated translation unit must compile cleanly
   under strict C11 ``-Wall -Wextra -Werror`` before any test result is counted.
   Compile errors are reported as ``COMPILE_ERROR`` (invalid mutant, exit != 0)
   and NEVER counted as kills.
2. Runtime Execution Kill Gate: A mutant is counted as ``KILLED`` only when a
   real test suite executes (``Ran N tests`` with ``N >= 1``, zero harness
   compile/import errors) and fails via assertion, sanitizer, or emulator trap.

Requires 100% (24/24) kill rate to exit 0.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time


SANDBOX_SKIP_ROOTS = frozenset({
    '.git',
    'build',
    'dist',
    '__pycache__',
    '.pytest_cache',
    '.mypy_cache',
    '.venv',
    'venv',
})

RAN_RE = re.compile(r'Ran\s+(\d+)\s+tests?\s+in\s+[0-9.]+s')
SKIP_ONLY_RE = re.compile(r'^OK\s+\(skipped=(\d+)\)\s*$', re.MULTILINE)


@dataclass(frozen=True)
class MutantSpec:
    mutant_id: str
    subsystem: str
    rel_path: str
    description: str
    target: str
    replacement: str
    test_modules: tuple[str, ...]
    compile_kind: str = 'core'  # 'core', 'universal_core', 'port_common', 'linux'


MUTANTS: tuple[MutantSpec, ...] = (
    MutantSpec(
        mutant_id='M01_core_port_crc32_bypass',
        subsystem='core_port',
        rel_path='src/core_port.c',
        description='Bypass whole-image CRC-32 verification in fx_core_port_validate',
        target='port.crc32 != fx_core_port_crc32(data, file_bytes) ||',
        replacement='(fx_core_port_crc32(data, file_bytes) && 0) ||',
        test_modules=(
            'tests.test_card_fenestra',
            'tests.test_stage4_core_closure_rtos_linux_port',
        ),
        compile_kind='universal_core',
    ),
    MutantSpec(
        mutant_id='M02_core_runtime_services_abi_bypass',
        subsystem='core_runtime',
        rel_path='src/core_runtime.c',
        description='Accept arbitrary non-zero FxPortServicesV4 ABI version in services_valid',
        target='if (!svc || svc->abi != FX_PORT_SERVICES_ABI || svc->bytes < (uint32_t)sizeof(FxPortServicesV4))',
        replacement='if (!svc || svc->abi == 0u || svc->bytes < (uint32_t)sizeof(FxPortServicesV4))',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_01_core_v3_runtime_port_and_owner_kth_fault_sweep',
            '?test_v3_hardening_fixes',
            'test_stage4_core_closure_rtos_linux_port',
        ),
        compile_kind='universal_core',
    ),
    MutantSpec(
        mutant_id='M03_port_lifecycle_boot_abort_precedence',
        subsystem='port_lifecycle',
        rel_path='src/platform/common/port_lifecycle.c',
        description='Require both shutting_down AND boot_aborted in wait_boot_ready breaking R95 abort precedence',
        target='if (fx_startup_service_shutting_down(startup) || fx_card_port_boot_aborted())',
        replacement='if (fx_startup_service_shutting_down(startup) && fx_card_port_boot_aborted())',
        test_modules=(
            'test_r544_stage2_port_symmetry.R544Stage2PortSymmetryTests.test_r95_boot_settled_vs_abort_precedence_all_5_targets',
            'test_stage4_port_common_el1_unicorn',
            'test_loader_lifecycle',
            'test_review_fixes_1f4ef6a',
            'test_review_fixes_e033e54',
        ),
        compile_kind='port_common',
    ),
    MutantSpec(
        mutant_id='M04_port_loader_close_error_swallow',
        subsystem='port_loader',
        rel_path='src/platform/common/port_loader.c',
        description='Swallow native CARD_CLOSE failure in single_open_close (R20-01)',
        target='if (closed) return FX_CLOSE;',
        replacement='if (closed) return FX_OK;',
        test_modules=(
            'test_r544_stage2_port_symmetry.R544Stage2PortSymmetryTests.test_r20_01_single_open_close_propagates_error_all_5_targets',
            'test_stage4_port_common_el1_unicorn',
        ),
        compile_kind='port_common',
    ),
    MutantSpec(
        mutant_id='M05_port_menu_ui_rollback_skip_zero',
        subsystem='port_menu_ui',
        rel_path='src/platform/common/port_menu_ui.c',
        description='Skip zeroing unpublished core menu on rollback_menu_attach breaking retry (R77-79)',
        target='memset(fx_port_core_menu(s), 0, sizeof(FxNativeMenu));',
        replacement='(void)fx_port_core_menu(s);',
        test_modules=(
            'test_r544_stage2_port_symmetry.R544Stage2PortSymmetryTests.test_r77_79_transactional_menu_attach_retry_all_5_targets',
            'test_stage4_port_common_el1_unicorn',
        ),
        compile_kind='port_common',
    ),
    MutantSpec(
        mutant_id='M06_port_about_ui_reader_dir_flip',
        subsystem='port_about_ui',
        rel_path='src/platform/common/port_about_ui.c',
        description='Invert Next/Previous direction flag when updating About reader row enablement',
        target='int enabled = fx_about_reader_enabled(ab, row_id == FX_ABOUT_READER_NEXT ? 1u : 0u);',
        replacement='int enabled = fx_about_reader_enabled(ab, row_id == FX_ABOUT_READER_NEXT ? 0u : 1u);',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_08_port_common_and_mutant_blindspots_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_r17_perf_and_about.PerfAndAboutTests.test_zr_about_reader_nonrecursive_lock',
            'test_stage4_port_common_host_ui',
            'test_port_common_shell',
        ),
        compile_kind='port_common',
    ),
    MutantSpec(
        mutant_id='M07_services_stop_event_drop_when_full',
        subsystem='services',
        rel_path='src/services.c',
        description='Reject high-priority FX_EVENT_STOP with FX_BUSY when service queue is full (R15-05)',
        target='if(s->events_count==FX_SERVICE_EVENTS)--s->events_count;',
        replacement='if(s->events_count==FX_SERVICE_EVENTS)return FX_BUSY;',
        test_modules=(
            'test_r544_stage2_port_symmetry.R544Stage2PortSymmetryTests.test_r15_05_full_event_queue_delivers_stop_all_5_targets',
            'test_r14_fixes',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M08_startup_missing_uncertain_sentinel',
        subsystem='startup',
        rel_path='src/startup.c',
        description='Omit FX_STARTUP_PERSISTED_UNCERTAIN sentinel before config slot create/readback',
        target=(
            '    record(next,0,s->generation+1u,desired,0,s->record_identity);\n'
            '    s->persisted_desired=FX_STARTUP_PERSISTED_UNCERTAIN;'
        ),
        replacement='    record(next,0,s->generation+1u,desired,0,s->record_identity);',
        test_modules=(
            'tests.test_r544_stage1_persist_io',
            'tests.test_startup_journal',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M09_nvm_virtual_uncertain_fallback',
        subsystem='nvm_virtual',
        rel_path='src/nvm_virtual_codec.c',
        description='Allow dual-slot NVM replay to silently fall back when one slot has uncertain I/O error',
        target=(
            '    if (st0 == FX_NVM_LOAD_UNCERTAIN || st1 == FX_NVM_LOAD_UNCERTAIN)\n'
            '        return -2;'
        ),
        replacement=(
            '    if (st0 == FX_NVM_LOAD_UNCERTAIN && st1 == FX_NVM_LOAD_UNCERTAIN)\n'
            '        return -2;'
        ),
        test_modules=(
            'tests.test_layer2_pure_units',
            'tests.test_stage4_core_closure_resident_platform_nvm',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M10_safe_format_utf16_truncate_wide',
        subsystem='card_safe_format',
        rel_path='src/card_safe_format.c',
        description='Truncate >0xFF UTF-16LE LFN code units instead of failing closed on narrow PrFILE2',
        target="if (ch < 0x20u || ch == 0x7fu || ch == '\\\\' || ch == '/' || ch > 0xffu) return 0;",
        replacement="if (ch < 0x20u || ch == 0x7fu || ch == '\\\\' || ch == '/') return 0;",
        test_modules=(
            'test_r9_fixes',
            'test_r544_stage1_persist_io',
            'test_v10_r3_hardening',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M11_frame_broker_dekker_recheck_skip',
        subsystem='frame_broker',
        rel_path='src/frame_broker.c',
        description='Bypass post-pin seq_cst gen_state Dekker recheck in pin_slot_lease',
        target=(
            '    if (gs2 != best_gs) {\n'
            '        unpin_slot_lease(slot, claimed, tok);\n'
            '        return FX_EMPTY;\n'
            '    }'
        ),
        replacement=(
            '    if (0 && gs2 != best_gs) {\n'
            '        unpin_slot_lease(slot, claimed, tok);\n'
            '        return FX_EMPTY;\n'
            '    }'
        ),
        test_modules=(
            'tests.test_frame_broker_v2',
            'tests.test_wsl_sanitizers',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M12_platform_finish_overwrites_fault',
        subsystem='platform',
        rel_path='src/platform.c',
        description='Replace CAS FX_OWNER_RUNNING->FX_OWNER_FINISHED with unconditional store clobbering FAULT',
        target=(
            '    uint32_t running = FX_OWNER_RUNNING;\n'
            '    if (!atomic_compare_exchange_strong(&s->phase, &running, FX_OWNER_FINISHED)) {\n'
            '        fxi_ui_unlock(s);\n'
            '        return FX_STATE;\n'
            '    }'
        ),
        replacement='    atomic_store(&s->phase, FX_OWNER_FINISHED);',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_08_port_common_and_mutant_blindspots_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_r9_fixes.R9FixesTests.test_owner_fault_not_clobbered_by_life_finish_m12',
            'test_r9_fixes',
            'test_r544_stage1_ui_concurrency',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M13_platform_ui_store_utf8_midseq_cut',
        subsystem='platform_ui_store',
        rel_path='src/platform_ui_store.c',
        description='Skip UTF-8 continuation-byte backoff in fxi_ui_utf8_copy_safe',
        target='while (n > 0u && (((uint8_t)src[n] & 0xc0u) == 0x80u)) --n;',
        replacement='(void)0;',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_03_platform_owner_ui_672b_module_manager_and_ui_doc_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_review_fixes_b4870e7.ReviewFixesB4870e7Tests.test_m13_utf8_backoff_and_m18_mapping_reclaim_tail',
            'test_r544_stage1_ui_concurrency',
            'test_stage4_core_closure_resident_platform_nvm',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M14_platform_ui_events_choice_stale_rev',
        subsystem='platform_ui_events',
        rel_path='src/platform_ui_events.c',
        description='Allow stale observed FX_UI_CHOICE revision to overwrite control value when has_v2 is set',
        target='same = (cur_rev == revision);',
        replacement='same = (cur_rev == revision) || has_v2;',
        test_modules=(
            'tests.test_r544_stage1_ui_concurrency',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M15_nor_redirect_overlap_off_by_one',
        subsystem='nor_redirect_spans',
        rel_path='src/nor_redirect_spans.c',
        description='Introduce 1-byte boundary off-by-one in fxi_nor_range_overlaps',
        target='return an && bn && a < b + bn && b < a + an;',
        replacement='return an && bn && a + 1u < b + bn && b + 1u < a + an;',
        test_modules=(
            'test_layer2_pure_units',
            'test_nor_redirect',
            'test_batch_a_mmu_nor_nvm',
            'test_review_fixes_e033e54',
            'test_stage4_core_closure_nor_redirect_res',
            'test_wsl_sanitizers',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M16_nor_dma_xlate_discontiguous_allow',
        subsystem='nor_redirect_dma',
        rel_path='src/nor_redirect_dma.c',
        description='Accept discontiguous physical DMA pages in fxi_nor_dma_xlate_contiguous',
        target='return hi >= lo && (hi - lo) == (len - 1u);',
        replacement='return hi >= lo;',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_04_nor_redirect_overlay_and_native_resources_kth_fault_sweep',
            'test_layer2_pure_units',
            'test_nor_redirect',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M17_hooks_v1_upload_target_retry_desync',
        subsystem='hooks',
        rel_path='src/hooks.c',
        description='Leave upload_target at v1 size after FxHookProgramV1 up-conversion breaking install retry',
        target=(
            '        s->upload_target=(uint32_t)sizeof(*u);\n'
            '        s->uploaded=(uint32_t)sizeof(*u);'
        ),
        replacement='        s->uploaded=(uint32_t)sizeof(*u);',
        test_modules=(
            'tests.test_r544_stage1_ui_concurrency',
            'tests.test_stage4_core_closure_ext_hooks_misc',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M18_native_res_mapping_reclaim_stop_on_unmapped',
        subsystem='native_res_mapping',
        rel_path='src/native_res_mapping.c',
        description='Abort multi-page MMU reclaim on first unmapped page (-26) skipping mapped tail pages',
        target='if (qr == -26) { off += 4096u; continue; }',
        replacement='if (qr == -26) { break; }',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_08_port_common_and_mutant_blindspots_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_review_fixes_b4870e7.ReviewFixesB4870e7Tests.test_m13_utf8_backoff_and_m18_mapping_reclaim_tail',
            'test_stage4_core_closure_nor_redirect_res',
            'test_r544_stage2_core',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M19_native_rtos_done_erases_cancel',
        subsystem='native_rtos',
        rel_path='src/native_rtos.c',
        description='Allow worker completion to overwrite FX_RTOS_REVOKED/EXPIRED with FX_RTOS_DONE',
        target=(
            '        (void)atomic_compare_exchange_strong_explicit(&s->phase,&expected,FX_RTOS_DONE,\n'
            '            memory_order_release,memory_order_relaxed);'
        ),
        replacement=(
            '        (void)expected;\n'
            '        atomic_store_explicit(&s->phase,FX_RTOS_DONE,memory_order_release);'
        ),
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_stage4_core_closure_rtos_linux_port',
            'test_model_debug_bridges',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M20_extensions_logs_grow_rewind_oldest',
        subsystem='extensions_streams',
        rel_path='src/extensions_streams.c',
        description='Allow logs_configure capacity growth to rewind oldest_log below dropped sequence floor',
        target=(
            '        if (keep_from < oldest_cur)\n'
            '            keep_from = oldest_cur;'
        ),
        replacement='        (void)0;',
        test_modules=(
            'test_r544_stage1_ui_concurrency',
            'test_batch_b_runtime_video_ui',
            'test_r9_fixes',
            'test_r14_fixes',
            'test_native_extensions',
            'test_stage4_core_closure_ext_hooks_misc',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M21_native_display_restore_deep_chain_allow',
        subsystem='native_display_restore',
        rel_path='src/native_display_restore.c',
        description='Silently truncate >64-deep or out-of-RAM GUI parent page chains instead of FX_INTEGRITY',
        target='if (page) return FX_INTEGRITY; /* Reject cyclic, out-of-RAM, or >64-deep parent chain. */',
        replacement='(void)page;',
        test_modules=(
            'test_r544_stage2_defensive',
            'test_review_fixes_1f4ef6a',
            'test_review_fixes_e033e54',
            'test_r14_fixes',
            'test_r17_perf_and_about',
            'test_r544_stage1_ui_concurrency',
            'test_batch_b_runtime_video_ui',
            'test_wsl_sanitizers',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M22_native_ui_repaint_32row_mask_drop_bit31',
        subsystem='native_ui_values',
        rel_path='src/native_ui_values.c',
        description='Drop bit 31 from 32-row structure repaint bitmask in fx_native_ui_repaint_rows',
        target='return d->count >= 32u ? UINT32_MAX : (1u << d->count) - 1u;',
        replacement='return d->count >= 32u ? 0x7fffffffu : (1u << d->count) - 1u;',
        test_modules=(
            '?test_systematic_fault_injection.SystematicFaultInjectionTests.test_08_port_common_and_mutant_blindspots_kth_fault_sweep',
            '?test_systematic_fault_injection',
            'test_r17_perf_and_about.PerfAndAboutTests.test_native_ui_repaint_rows_32_row_full_mask_m22',
            'test_stage4_port_common_host_ui',
            'test_r544_stage1_ui_concurrency',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M23_mmu_geometry_keep_contiguous_bit52',
        subsystem='mmu_geometry',
        rel_path='src/mmu_geometry.c',
        description='Retain ARMv8 Contiguous hint bit 52 when splitting L1/L2 block descriptors to child PTEs',
        target='uint64_t attrs = block_entry & ~(FXI_MMU_PA_MASK | UINT64_C(3) | (UINT64_C(1) << 52u));',
        replacement='uint64_t attrs = block_entry & ~(FXI_MMU_PA_MASK | UINT64_C(3));',
        test_modules=(
            'tests.test_layer2_pure_units',
            'tests.test_batch_a_mmu_nor_nvm',
        ),
        compile_kind='core',
    ),
    MutantSpec(
        mutant_id='M24_linux_overlay_recipe_unescape_nul_allow',
        subsystem='linux_overlay_recipe',
        rel_path='linux/overlay_recipe.c',
        description='Allow embedded octal \\000 NUL escape in /proc/self/mountinfo path parser',
        target="if (ch == '\\0') { errno = EILSEQ; return -1; }",
        replacement='(void)0;',
        test_modules=(
            'tests.test_profile_registry',
        ),
        compile_kind='linux',
    ),
)


@dataclass
class MutantResult:
    mutant_id: str
    subsystem: str
    rel_path: str
    description: str
    status: str  # KILLED, SURVIVED, COMPILE_ERROR, PATCH_ERROR, HARNESS_ERROR
    compile_valid: bool
    killed_by: str | None
    tests_ran: int
    duration_sec: float
    detail: str


def _ignore_copy(_dir: str, names: list[str]) -> set[str]:
    skip = {'__pycache__', '.pytest_cache', '.mypy_cache', '.git', 'build', 'dist'}
    return {n for n in names if n in skip or n.endswith(('.pyc', '.pyo'))}


def _write_zero_firmware_port_profile(repo: Path, prof_dir: Path) -> Path:
    """Emit zero-firmware platform_port_profile.h from targets/z9-c532.json outside sandbox."""
    prof_dir.mkdir(parents=True, exist_ok=True)
    p = json.loads((repo / 'targets' / 'z9-c532.json').read_text(encoding='utf-8'))
    sha_hex = p['sha256']
    tag = sha_hex[:6].upper()
    ident = ','.join(str(b) for b in bytes.fromhex(p['module_identity']))
    rename_addr = int(p['functions']['camera.card.rename'], 16) if isinstance(p['functions']['camera.card.rename'], str) else int(p['functions']['camera.card.rename'])
    lines = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        f'#define FX_TARGET_TAG "{tag}"',
        f'#define FX_TARGET_MODEL {json.dumps(p["model"])}',
        f'#define FX_TARGET_VERSION {json.dumps(p["version"])}',
        f'#define FX_PORT_TARGET_IDENTITY {{{ident}}}',
        "#define FX_TARGET_BOOT_DRIVE 'A'",
        '#define FX_TARGET_RECORD_IDENTITY UINT32_C(0x12345678)',
        '#define FX_PORT_DDR_MIN UINT64_C(0x40000000)',
        '#define FX_PORT_DDR_MAX UINT64_C(0xc0000000)',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/BOOT.BIN"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/P_{tag}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({rename_addr:#x})',
    ]
    for k, v in sorted(p.get('port', {}).items()):
        iv = int(v, 16) if isinstance(v, str) else int(v)
        if iv >= 0x40000000:
            lines.append(f'#define FX_PORT_{k} UINT64_C({iv:#x})')
        else:
            lines.append(f'#define FX_PORT_{k} {iv}u')
    lines.append('#endif')
    (prof_dir / 'platform_port_profile.h').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    return prof_dir


def _populate_sandbox(repo: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for src in repo.iterdir():
        if src.name in SANDBOX_SKIP_ROOTS or src.name.endswith(('.pyc', '.pyo')):
            continue
        dst = dest / src.name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=_ignore_copy)
        else:
            shutil.copy2(src, dst)


def _check_compile_valid(sandbox: Path, port_prof_dir: Path, spec: MutantSpec, native_runner) -> tuple[bool, str]:
    """Verify the mutated C translation unit compiles cleanly with -Wall -Wextra -Werror."""
    c_file = sandbox / spec.rel_path
    clang = shutil.which('clang')

    if spec.compile_kind == 'linux':
        cmd = [
            'gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-I', native_runner.to_runner_path(sandbox / 'include'),
            '-I', native_runner.to_runner_path(sandbox / 'linux'),
            '-fsyntax-only',
            native_runner.to_runner_path(c_file),
        ]
        res = native_runner.run_cmd(cmd, capture_output=True, text=True, timeout=60)
        ok = res.returncode == 0
        return ok, (res.stdout + '\n' + res.stderr).strip()

    extra_defs = [
        '-DFX_FREESTANDING=1',
        '-DFX_PLATFORM_PROFILE=1',
        '-DFX_NATIVE_SCENE=1',
        '-DFX_NATIVE_TASKS=1',
        '-DFX_NATIVE_UI_INPUT=1',
    ]
    if spec.compile_kind == 'universal_core':
        extra_defs.append('-DFX_UNIVERSAL_CORE=1')
    elif spec.compile_kind == 'port_common':
        extra_defs.append('-DFX_CARD_PORT_INPUTS=1')

    if clang:
        inc_args = [
            '-I', str(sandbox / 'include'),
            '-I', str(sandbox / 'src'),
            '-I', str(sandbox / 'src' / 'platform' / 'common'),
        ]
        if spec.compile_kind == 'port_common':
            inc_args.extend(['-I', str(port_prof_dir)])
        cmd = [
            clang, '--target=aarch64-none-elf',
            '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
            *extra_defs,
            *inc_args,
            '-fsyntax-only',
            str(c_file),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        ok = res.returncode == 0
        return ok, (res.stdout + '\n' + res.stderr).strip()

    # Fallback when clang is absent: use cross aarch64-linux-gnu-gcc or host gcc via _native_runner
    compiler = 'aarch64-linux-gnu-gcc' if spec.compile_kind == 'port_common' else 'gcc'
    inc_args = [
        '-I', native_runner.to_runner_path(sandbox / 'include'),
        '-I', native_runner.to_runner_path(sandbox / 'src'),
        '-I', native_runner.to_runner_path(sandbox / 'src' / 'platform' / 'common'),
    ]
    if spec.compile_kind == 'port_common':
        inc_args.extend(['-I', native_runner.to_runner_path(port_prof_dir)])
    cmd = [
        compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
        *extra_defs,
        *inc_args,
        '-fsyntax-only',
        native_runner.to_runner_path(c_file),
    ]
    res = native_runner.run_cmd(cmd, capture_output=True, text=True, timeout=60)
    ok = res.returncode == 0
    return ok, (res.stdout + '\n' + res.stderr).strip()


def _classify_unittest_run(proc: subprocess.CompletedProcess[str]) -> tuple[str, int, str]:
    """Return ('KILLED' | 'SURVIVED' | 'HARNESS_ERROR', tests_ran, summary_line)."""
    combined = (proc.stdout or '') + '\n' + (proc.stderr or '')
    lower = combined.lower()
    if (
        'compile failed:' in lower
        or 'syntaxerror:' in lower
        or 'importerror:' in lower
        or 'modulenotfounderror:' in lower
        or 'unittest.loader._failedtest' in lower
        or "attributeerror: module '" in lower
        or "attributeerror: type object '" in lower
    ):
        return 'HARNESS_ERROR', 0, combined[-600:].strip()

    m = RAN_RE.search(combined)
    ran = int(m.group(1)) if m else 0
    if proc.returncode == 0:
        if ran == 0 or SKIP_ONLY_RE.search(combined):
            return 'SURVIVED', ran, 'suite skipped or ran 0 tests'
        return 'SURVIVED', ran, f'OK (ran {ran} tests)'

    if ran == 0:
        return 'HARNESS_ERROR', 0, combined[-600:].strip()

    tail_lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    summary = ' | '.join(tail_lines[-4:]) if tail_lines else f'exit={proc.returncode}'
    return 'KILLED', ran, summary[:400]


_BASELINE_CACHE: dict[str, bool] = {}
_BASELINE_LOCK = threading.Lock()
BASELINE_BROKEN_NOTES: set[str] = set()


def _baseline_passes(mod: str, repo: Path, work_root: Path, env_template: dict[str, str], timeout_sec: int) -> bool:
    """Return True iff test target `mod` passes (>=1 test, rc==0) on an UNMUTATED sandbox.

    Uses a dedicated unmutated probe sandbox under `work_root` under `_BASELINE_LOCK`
    so worker sandboxes are never transiently unmutated and baseline results are cached
    deterministically across workers.
    """
    with _BASELINE_LOCK:
        if mod in _BASELINE_CACHE:
            return _BASELINE_CACHE[mod]
        probe = work_root / '_baseline_probe'
        probe_tmp = work_root / '_baseline_tmp'
        if not probe.exists():
            _populate_sandbox(repo, probe)
        probe_tmp.mkdir(parents=True, exist_ok=True)
        env = env_template.copy()
        env['FENESTRA_TEST_ROOT'] = str(probe)
        env['FENESTRA_TMP_DIR'] = str(probe_tmp)
        env['FENESTRA_TMPDIR'] = str(probe_tmp)
        env['TMPDIR'] = str(probe_tmp)
        env['TEMP'] = str(probe_tmp)
        env['TMP'] = str(probe_tmp)
        py_paths = [str(probe / 'tests'), str(probe / 'host'), str(probe)]
        if env.get('PYTHONPATH'):
            py_paths.append(env['PYTHONPATH'])
        env['PYTHONPATH'] = os.pathsep.join(py_paths)
        try:
            proc = subprocess.run(
                [sys.executable, '-B', '-m', 'unittest', mod],
                cwd=str(probe),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            verdict, ran, _ = _classify_unittest_run(proc)
            ok = verdict == 'SURVIVED' and ran >= 1
        except subprocess.TimeoutExpired:
            ok = False
        finally:
            shutil.rmtree(probe_tmp, ignore_errors=True)
        _BASELINE_CACHE[mod] = ok
        return ok


def _evaluate_one_mutant(
    spec: MutantSpec,
    repo: Path,
    work_root: Path,
    worker_pool: queue.Queue[ tuple[Path, Path] ],
    port_prof_dir: Path,
    native_runner,
    timeout_sec: int,
    auto_discover: bool = False,
) -> MutantResult:
    t0 = time.monotonic()
    sandbox, worker_tmp = worker_pool.get()
    c_file = sandbox / spec.rel_path
    orig_bytes = c_file.read_bytes()
    try:
        orig_text = orig_bytes.decode('utf-8')
        occurrences = orig_text.count(spec.target)
        if occurrences != 1:
            return MutantResult(
                mutant_id=spec.mutant_id,
                subsystem=spec.subsystem,
                rel_path=spec.rel_path,
                description=spec.description,
                status='PATCH_ERROR',
                compile_valid=False,
                killed_by=None,
                tests_ran=0,
                duration_sec=round(time.monotonic() - t0, 3),
                detail=f'expected exact 1 occurrence of target snippet in {spec.rel_path}, found {occurrences}',
            )

        mutated_text = orig_text.replace(spec.target, spec.replacement, 1)
        c_file.write_bytes(mutated_text.encode('utf-8'))

        comp_ok, comp_msg = _check_compile_valid(sandbox, port_prof_dir, spec, native_runner)
        if not comp_ok:
            return MutantResult(
                mutant_id=spec.mutant_id,
                subsystem=spec.subsystem,
                rel_path=spec.rel_path,
                description=spec.description,
                status='COMPILE_ERROR',
                compile_valid=False,
                killed_by=None,
                tests_ran=0,
                duration_sec=round(time.monotonic() - t0, 3),
                detail=comp_msg[:600],
            )

        env = os.environ.copy()
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['FENESTRA_TEST_ROOT'] = str(sandbox)
        env['FENESTRA_TMP_DIR'] = str(worker_tmp)
        env['FENESTRA_TMPDIR'] = str(worker_tmp)
        env['TMPDIR'] = str(worker_tmp)
        env['TEMP'] = str(worker_tmp)
        env['TMP'] = str(worker_tmp)
        py_paths = [str(sandbox / 'tests'), str(sandbox / 'host'), str(sandbox)]
        if env.get('PYTHONPATH'):
            py_paths.append(env['PYTHONPATH'])
        env['PYTHONPATH'] = os.pathsep.join(py_paths)

        total_ran = 0
        last_detail = ''
        tried_bases: set[str] = set()
        queue_mods: list[str] = []
        for raw_mod in spec.test_modules:
            optional = raw_mod.startswith('?')
            clean_mod = raw_mod[1:] if optional else raw_mod
            mod = clean_mod[6:] if clean_mod.startswith('tests.') else clean_mod
            base_stem = mod.split('.', 1)[0]
            if optional and not (sandbox / 'tests' / f'{base_stem}.py').is_file():
                continue
            queue_mods.append(mod)
            tried_bases.add(base_stem)

        idx = 0
        auto_expanded = False
        while idx < len(queue_mods):
            mod = queue_mods[idx]
            idx += 1
            cmd = [sys.executable, '-B', '-m', 'unittest', mod]
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(sandbox),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                )
            except subprocess.TimeoutExpired:
                # Infinite loop / deadlock induced by compile-valid mutant counts as a runtime kill,
                # but only when the same suite completes on the unmutated tree.
                if not _baseline_passes(mod, repo, work_root, os.environ, timeout_sec):
                    BASELINE_BROKEN_NOTES.add(mod)
                    last_detail = f'{mod}: BASELINE_FAIL (excluded; times out without mutation)'
                    continue
                return MutantResult(
                    mutant_id=spec.mutant_id,
                    subsystem=spec.subsystem,
                    rel_path=spec.rel_path,
                    description=spec.description,
                    status='KILLED',
                    compile_valid=True,
                    killed_by=f'{mod} (TIMEOUT>{timeout_sec}s)',
                    tests_ran=total_ran,
                    duration_sec=round(time.monotonic() - t0, 3),
                    detail=f'Runtime timeout after {timeout_sec}s in {mod}',
                )

            verdict, ran, detail = _classify_unittest_run(proc)
            total_ran += ran
            last_detail = f'{mod}: {detail}'
            if verdict in ('HARNESS_ERROR', 'KILLED') and not _baseline_passes(
                    mod, repo, work_root, os.environ, timeout_sec):
                # The suite also fails on the UNMUTATED tree: never count it as a kill.
                BASELINE_BROKEN_NOTES.add(mod)
                last_detail = f'{mod}: BASELINE_FAIL (excluded; fails without mutation)'
                verdict = 'SKIP_BASELINE_FAIL'
            if verdict == 'HARNESS_ERROR':
                return MutantResult(
                    mutant_id=spec.mutant_id,
                    subsystem=spec.subsystem,
                    rel_path=spec.rel_path,
                    description=spec.description,
                    status='HARNESS_ERROR',
                    compile_valid=True,
                    killed_by=None,
                    tests_ran=total_ran,
                    duration_sec=round(time.monotonic() - t0, 3),
                    detail=last_detail,
                )
            if verdict == 'KILLED':
                return MutantResult(
                    mutant_id=spec.mutant_id,
                    subsystem=spec.subsystem,
                    rel_path=spec.rel_path,
                    description=spec.description,
                    status='KILLED',
                    compile_valid=True,
                    killed_by=mod,
                    tests_ran=total_ran,
                    duration_sec=round(time.monotonic() - t0, 3),
                    detail=detail,
                )

            if idx == len(queue_mods) and not auto_expanded and auto_discover and spec.subsystem != 'selftest':
                auto_expanded = True
                c_name = Path(spec.rel_path).name
                for tf in sorted((sandbox / 'tests').glob('test_*.py')):
                    stem = tf.stem
                    if stem in tried_bases:
                        continue
                    try:
                        txt = tf.read_text(encoding='utf-8', errors='ignore')
                    except OSError:
                        continue
                    if c_name in txt or spec.subsystem in txt:
                        tried_bases.add(stem)
                        queue_mods.append(stem)

        return MutantResult(
            mutant_id=spec.mutant_id,
            subsystem=spec.subsystem,
            rel_path=spec.rel_path,
            description=spec.description,
            status='SURVIVED',
            compile_valid=True,
            killed_by=None,
            tests_ran=total_ran,
            duration_sec=round(time.monotonic() - t0, 3),
            detail=last_detail,
        )
    finally:
        c_file.write_bytes(orig_bytes)
        shutil.rmtree(worker_tmp, ignore_errors=True)
        worker_tmp.mkdir(parents=True, exist_ok=True)
        worker_pool.put((sandbox, worker_tmp))


def _run_self_test(repo: Path, work_root: Path, port_prof_dir: Path, native_runner, timeout_sec: int) -> int:
    """Negative-control self-test proving both COMPILE_ERROR rejection and SURVIVED detection."""
    sandbox = work_root / 'selftest_worker'
    worker_tmp = work_root / 'selftest_tmp'
    _populate_sandbox(repo, sandbox)
    worker_tmp.mkdir(parents=True, exist_ok=True)
    pool: queue.Queue[tuple[Path, Path]] = queue.Queue()
    pool.put((sandbox, worker_tmp))

    bad_compile = MutantSpec(
        mutant_id='SELFTEST_COMPILE_ERROR',
        subsystem='selftest',
        rel_path='src/mmu_geometry.c',
        description='Deliberate syntax error must be flagged COMPILE_ERROR and never KILLED',
        target='if (!out_entries) return FX_ARGUMENT;',
        replacement='if (!out_entries) return FX_DOES_NOT_EXIST_SYMBOL;',
        test_modules=('tests.test_layer2_pure_units',),
        compile_kind='core',
    )
    equivalent_noop = MutantSpec(
        mutant_id='SELFTEST_EQUIVALENT_SURVIVOR',
        subsystem='selftest',
        rel_path='src/mmu_geometry.c',
        description='Equivalent benign mutation must be flagged SURVIVED',
        target='if (!out_entries) return FX_ARGUMENT;',
        replacement='if (out_entries == 0) return FX_ARGUMENT;',
        test_modules=('test_layer2_pure_units.Layer2PureUnitTests',),
        compile_kind='core',
    )

    r_bad = _evaluate_one_mutant(bad_compile, repo, work_root, pool, port_prof_dir, native_runner, timeout_sec)
    r_eq = _evaluate_one_mutant(equivalent_noop, repo, work_root, pool, port_prof_dir, native_runner, timeout_sec)
    ok = (r_bad.status == 'COMPILE_ERROR' and not r_bad.compile_valid and r_eq.status == 'SURVIVED')
    print(f'[self-test] compile-error check: status={r_bad.status} compile_valid={r_bad.compile_valid}')
    print(f'[self-test] survivor check:      status={r_eq.status} tests_ran={r_eq.tests_ran}')
    if not ok:
        print('SELF-TEST FAILED: mutation runner failed negative-control checks', file=sys.stderr)
        return 1
    print('SELF-TEST PASSED: compile errors rejected and surviving mutants detected.')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--repo',
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help='Repository root (read-only; never modified in place)',
    )
    parser.add_argument(
        '--work-dir',
        type=Path,
        default=None,
        help='Isolated working directory for temporary mutant sandboxes',
    )
    parser.add_argument(
        '--jobs',
        type=int,
        default=min(6, os.cpu_count() or 4),
        help='Parallel mutant worker count (default: min(6, cpu_count))',
    )
    parser.add_argument(
        '--mutant',
        action='append',
        default=[],
        help='Run only matching mutant ID substring(s) (repeatable)',
    )
    parser.add_argument(
        '--timeout',
        type=int,
        default=180,
        help='Per-test-module timeout in seconds (default: 180)',
    )
    parser.add_argument(
        '--json-out',
        type=Path,
        default=None,
        help='Optional path to write machine-readable JSON mutation report',
    )
    parser.add_argument(
        '--keep-work-dir',
        action='store_true',
        help='Preserve --work-dir on exit for inspection',
    )
    parser.add_argument(
        '--auto-discover',
        action='store_true',
        help='If targeted modules do not kill a mutant, scan remaining tests referencing the mutated file',
    )
    parser.add_argument(
        '--self-test',
        action='store_true',
        help='Run negative-control self-tests proving compile-error rejection and survivor detection',
    )
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    if not (repo / 'include').is_dir() or not (repo / 'src').is_dir() or not (repo / 'tests').is_dir():
        print(f'ERROR: invalid --repo root: {repo}', file=sys.stderr)
        return 2

    if str(repo / 'tests') not in sys.path:
        sys.path.insert(0, str(repo / 'tests'))
    import _native_runner as native_runner  # type: ignore

    selected = list(MUTANTS)
    if args.mutant:
        selected = [
            m for m in MUTANTS
            if any(tok.lower() in m.mutant_id.lower() for tok in args.mutant)
        ]
        if not selected:
            print(f'ERROR: no mutants matched filter {args.mutant}', file=sys.stderr)
            return 2

    base_tmp = native_runner.default_tmp_root()
    created_temp_obj: tempfile.TemporaryDirectory[str] | None = None
    if args.work_dir is not None:
        work_root = args.work_dir.resolve()
        if work_root == repo or repo in work_root.parents:
            print(f'ERROR: --work-dir ({work_root}) must be outside --repo ({repo})', file=sys.stderr)
            return 2
        work_root.mkdir(parents=True, exist_ok=True)
    else:
        created_temp_obj = tempfile.TemporaryDirectory(dir=base_tmp, prefix='fx-mutants-')
        work_root = Path(created_temp_obj.name).resolve()

    _BASELINE_CACHE.clear()
    BASELINE_BROKEN_NOTES.clear()
    t_start = time.monotonic()
    try:
        port_prof_dir = _write_zero_firmware_port_profile(repo, work_root / '_port_profile_inc')
        if args.self_test:
            return _run_self_test(repo, work_root, port_prof_dir, native_runner, args.timeout)

        worker_count = max(1, min(args.jobs, len(selected)))
        worker_pool: queue.Queue[tuple[Path, Path]] = queue.Queue()
        worker_dirs: list[Path] = []
        for idx in range(worker_count):
            sb = work_root / f'worker_{idx}'
            wtmp = work_root / f'tmp_{idx}'
            if sb.exists():
                shutil.rmtree(sb)
            _populate_sandbox(repo, sb)
            wtmp.mkdir(parents=True, exist_ok=True)
            worker_dirs.extend([sb, wtmp])
            worker_pool.put((sb, wtmp))

        results_by_id: dict[str, MutantResult] = {}
        try:
            with ThreadPoolExecutor(max_workers=worker_count) as ex:
                futs = {
                    ex.submit(_evaluate_one_mutant, m, repo, work_root, worker_pool, port_prof_dir, native_runner, args.timeout, args.auto_discover): m
                    for m in selected
                }
                for fut in as_completed(futs):
                    res = fut.result()
                    results_by_id[res.mutant_id] = res
        finally:
            if not args.keep_work_dir:
                for d in (*worker_dirs, work_root / '_baseline_probe', work_root / '_baseline_tmp'):
                    shutil.rmtree(d, ignore_errors=True)

        ordered = [results_by_id[m.mutant_id] for m in selected]
        killed = sum(1 for r in ordered if r.status == 'KILLED')
        survived = sum(1 for r in ordered if r.status == 'SURVIVED')
        compile_errors = sum(1 for r in ordered if r.status == 'COMPILE_ERROR')
        other_errors = sum(1 for r in ordered if r.status not in ('KILLED', 'SURVIVED', 'COMPILE_ERROR'))
        total = len(ordered)
        wall_sec = round(time.monotonic() - t_start, 3)

        report = {
            'total_mutants': total,
            'killed': killed,
            'survived': survived,
            'compile_errors': compile_errors,
            'other_errors': other_errors,
            'kill_rate_percent': round((100.0 * killed / total), 2) if total else 0.0,
            'all_compile_valid': compile_errors == 0 and other_errors == 0,
            'passed': killed == total and compile_errors == 0 and other_errors == 0,
            'wall_seconds': wall_sec,
            'baseline_broken_suites_excluded': sorted(BASELINE_BROKEN_NOTES),
            'results': [asdict(r) for r in ordered],
        }

        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(
                json.dumps(report, indent=2) + '\n',
                encoding='utf-8',
                newline='\n',
            )

        for r in ordered:
            killer = f' by {r.killed_by}' if r.killed_by else ''
            print(f'[{r.status:13s}] {r.mutant_id} ({r.rel_path}, {r.duration_sec:.2f}s){killer}')
            if r.status != 'KILLED':
                print(f'               detail: {r.detail}')

        print(
            f'SUMMARY: killed={killed}/{total} ({report["kill_rate_percent"]:.2f}%) '
            f'survived={survived} compile_errors={compile_errors} other_errors={other_errors} '
            f'wall={wall_sec:.2f}s'
        )
        if BASELINE_BROKEN_NOTES:
            print('BASELINE_FAIL suites excluded (fail WITHOUT mutation): ' + ', '.join(sorted(BASELINE_BROKEN_NOTES)))
        return 0 if report['passed'] else 1
    finally:
        if created_temp_obj is not None and not args.keep_work_dir:
            created_temp_obj.cleanup()
        elif args.work_dir is not None and not args.keep_work_dir:
            shutil.rmtree(args.work_dir, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
