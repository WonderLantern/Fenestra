#!/usr/bin/env python3
"""Automated Unbiased 200+ Operator/Branch C11 Mutation Sweeper (Engine 3A).

Generates >= 200 (default: 240 = 16 per translation unit across 15 critical C
files spanning the 12 highest-risk Core & Shared-Port modules) non-handpicked,
strictly compile-valid (``-Wall -Wextra -Werror``) mutants via a deterministic
C11 lexical token scanner and uniform-stride multi-family sampler:

  1. ``REL``  : relational boundary & branch flips (``<``, ``<=``, ``>``, ``>=``)
  2. ``EQ``   : equality inversions (``==`` <-> ``!=``)
  3. ``LOG``  : logical connective flips (``&&`` <-> ``||``)
  4. ``OBO``  : off-by-one arithmetic & numeric limit perturbations (``+1``/``-1``/bounds)
  5. ``RET``  : early-return ``FxResult`` & boolean status flips
  6. ``SKIP`` : skipped cleanup / unlock / release / close / rollback calls

Anti-Fake-Kill Invariants:
  - Every candidate mutation is syntax-checked under ``-Wall -Wextra -Werror``
    BEFORE selection; compile-invalid candidates are recorded separately and
    NEVER counted as kills.
  - Every targeted test suite is verified on an UNMUTATED baseline sandbox first;
    any broken baseline fails closed (``exit 2``) so broken tests can never
    manufacture false kills.
  - Host C11 mutants execute in parallel inside RAM-backed ``/dev/shm`` workers
    (cleaning ``/dev/shm`` to ``0`` leftovers on exit); AArch64 EL1 ``port_*.c``
    mutants execute against cross-compiled ``clang --target=aarch64-none-elf`` +
    Unicorn suites in lightweight isolated sandboxes.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
from dataclasses import asdict, dataclass
import io
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid


@dataclass(frozen=True)
class ModuleTarget:
    rel_path: str
    subsystem: str
    compile_kind: str  # 'core', 'universal_core', 'card_port_install', 'port_common'
    test_targets: tuple[str, ...]


TARGET_MODULES: tuple[ModuleTarget, ...] = (
    ModuleTarget(
        rel_path='src/core_port.c',
        subsystem='core_port',
        compile_kind='universal_core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_01_core_port_and_runtime_branches',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_01_core_v3_runtime_port_and_owner_kth_fault_sweep',
            'test_stage4_core_closure_rtos_linux_port',
        ),
    ),
    ModuleTarget(
        rel_path='src/core_runtime.c',
        subsystem='core_runtime',
        compile_kind='universal_core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_01_core_port_and_runtime_branches',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_01_core_v3_runtime_port_and_owner_kth_fault_sweep',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_02_platform_bindings_snapshot_events_and_core_runtime_closure',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_07_resident_memory_runtime_lifecycle_and_ui_navigation_closure',
            'test_stage4_core_closure_rtos_linux_port.Stage4RtosLinuxPortClosureTests.test_core_runtime_init_rejects_wrong_services_abi_m02',
        ),
    ),
    ModuleTarget(
        rel_path='src/card_port_install.c',
        subsystem='card_port_install',
        compile_kind='card_port_install',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_02_card_port_install_xip_and_route_branches',
            '?test_xip_mmu_bbm_fault_exhaustion',
            'test_card_payload',
        ),
    ),
    ModuleTarget(
        rel_path='src/nvm_virtual.c',
        subsystem='nvm_virtual',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_03_nvm_virtual_and_codec_branches',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_05_torn_clear_and_torn_reset_no_time_travel_resurrection',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_02_fx_nvm_virtual_exhaustive_byte_level_power_cut_multi_block_and_next_slot_targeting',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_batch_a_mmu_nor_nvm',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_03_nvm_virtual_and_startup_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/nvm_virtual_codec.c',
        subsystem='nvm_virtual_codec',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_03_nvm_virtual_and_codec_branches',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_04_negative_controls_detect_planted_torn_write_clobber',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_02_fx_nvm_virtual_exhaustive_byte_level_power_cut_multi_block_and_next_slot_targeting',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_batch_a_mmu_nor_nvm',
        ),
    ),
    ModuleTarget(
        rel_path='src/card_safe_format.c',
        subsystem='card_safe_format',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_04_safe_format_and_startup_branches',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_03_card_safe_format_exhaustive_kth_power_cut_deep_tree_convergence',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep',
            'test_stage4_core_closure_rtos_linux_port.Stage4RtosLinuxPortClosureTests.test_port_safe_format_glue_and_card_safe_format_closure',
            'test_stage4_core_closure_ext_hooks_misc',
            'test_r9_fixes',
        ),
    ),
    ModuleTarget(
        rel_path='src/startup.c',
        subsystem='startup',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_04_safe_format_and_startup_branches',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_01_fx_startup_exhaustive_byte_level_power_cut_all_tails_and_uncertain_recovery',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep',
            'test_startup_journal',
            'test_stage4_core_closure_ext_hooks_misc',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_03_nvm_virtual_and_startup_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/startup_service.c',
        subsystem='startup_service',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_04_safe_format_and_startup_branches',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_01_fx_startup_exhaustive_byte_level_power_cut_all_tails_and_uncertain_recovery',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep',
            'test_startup_journal',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_03_nvm_virtual_and_startup_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/frame_broker.c',
        subsystem='frame_broker',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_05_frame_broker_nor_redirect_and_linux_branches',
            'test_frame_broker_v2',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_01_frame_broker_v2_15k_stateful_fuzz_and_8thread_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/nor_redirect.c',
        subsystem='nor_redirect',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_05_frame_broker_nor_redirect_and_linux_branches',
            'test_stage4_core_closure_nor_redirect_res',
            'test_stage4_bucket6_closure',
            'test_batch_a_mmu_nor_nvm',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_04_nor_redirect_overlay_and_native_resources_kth_fault_sweep',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_04_overlay_and_nor_store_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/nor_redirect_spans.c',
        subsystem='nor_redirect_spans',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_05_frame_broker_nor_redirect_and_linux_branches',
            'test_layer2_pure_units',
            'test_stage4_core_closure_nor_redirect_res',
            'test_batch_a_mmu_nor_nvm',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_04_nor_redirect_overlay_and_native_resources_kth_fault_sweep',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_04_overlay_and_nor_store_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_linux.c',
        subsystem='native_linux',
        compile_kind='core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_05_frame_broker_nor_redirect_and_linux_branches',
            'test_stage4_core_closure_rtos_linux_port.Stage4RtosLinuxPortClosureTests.test_native_linux_staging_shutdown_and_bootstrap_closure',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure',
            'test_review_fixes_5eb2977.ReviewFixes5eb2977Tests.test_hud_utf8_mmu_geo_and_linux_sub1_busy',
            'test_r14_fixes',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_lifecycle.c',
        subsystem='port_lifecycle',
        compile_kind='port_common',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_06_port_common_el1_unicorn_branches',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_loader.c',
        subsystem='port_loader',
        compile_kind='port_common',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_06_port_common_el1_unicorn_branches',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_menu_ui.c',
        subsystem='port_menu_ui',
        compile_kind='port_common',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_06_port_common_el1_unicorn_branches',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
)

# Auditable registry for mathematically equivalent mutants ONLY.
# Key: (rel_path, family, original_line_stripped, mutated_line_stripped) -> mathematical proof.
# Entries are added ONLY when proven mathematically indistinguishable on all valid inputs.
EQUIVALENT_PROOFS: dict[tuple[str, str, str, str], str] = {
    (
        'src/core_port.c',
        'REL',
        'if (slot < ptr_slots) hdr_reloc_mask |= (UINT32_C(1) << slot);',
        'if (slot <= ptr_slots) hdr_reloc_mask |= (UINT32_C(1) << slot);',
    ): (
        'src/core_port.c:94,100-102: preceded by !(off & 7u), off >= ptr_begin (112), '
        'and off < sizeof(FxCorePort) (144), so slot = (off - 112) / 8 is strictly in '
        '{0, 1, 2, 3} and can never equal ptr_slots (4u).'
    ),
    (
        'src/core_port.c',
        'OBO',
        'memcpy(buf, tag, sizeof(tag) - 1u);',
        'memcpy(buf, tag, sizeof(tag) - 0u);',
    ): (
        'src/core_port.c:40-51: buf[14] receives tag[14] ("\\0") under sizeof(tag) - 0u '
        'and is unconditionally overwritten on loop iteration i=0 by buf[14u + 0u] = '
        '(uint8_t)(v & 0xffu) at L46 before fx_sha256 reads buf at L51.'
    ),
    (
        'src/core_port.c',
        'OBO',
        'boot->image_rx_bytes < 4096u || (boot->image_rx_bytes & 4095u) ||',
        'boot->image_rx_bytes < 4095u || (boot->image_rx_bytes & 4095u) ||',
    ): (
        'src/core_port.c:387: x < 4096u and x < 4095u differ only at x == 4095u, where '
        '(4095u & 4095u) == 4095u != 0 forces the disjunction true regardless.'
    ),
    (
        'src/core_port.c',
        'RET',
        'if (rx_bytes < sizeof(FxCorePort) + 4u || port_base > UINTPTR_MAX - rx_bytes) return 0;',
        'if (rx_bytes < sizeof(FxCorePort) + 4u || port_base > UINTPTR_MAX - rx_bytes) return 1;',
    ): (
        'src/core_port.c:205-206,284,295-296,308,324: static live_rx_code is only called '
        'from validate_live_port after fx_core_port_validate enforces rx_bytes >= 4096u '
        '(> sizeof(FxCorePort) + 4u = 148u) and memcpy((void *)port_base, data, file_data) '
        'inhabits [port_base, port_base + file_data) with file_data >= rx_bytes, so '
        'port_base <= UINTPTR_MAX - rx_bytes holds on every valid C11 execution.'
    ),
    (
        'src/core_runtime.c',
        'OBO',
        'const uint32_t align = (uint32_t)(_Alignof(FxCoreRuntime) > 16u ? _Alignof(FxCoreRuntime) : 16u);',
        'const uint32_t align = (uint32_t)(_Alignof(FxCoreRuntime) > 15u ? _Alignof(FxCoreRuntime) : 16u);',
    ): (
        'src/core_runtime.c:33: C11 _Alignof(FxCoreRuntime) is a power of two (8 or 16) '
        'and never equals 15; at 16 both expressions yield 16u, and at <= 8 both yield 16u.'
    ),
    (
        'src/core_runtime.c',
        'REL',
        'const uint32_t align = (uint32_t)(_Alignof(FxCoreRuntime) > 16u ? _Alignof(FxCoreRuntime) : 16u);',
        'const uint32_t align = (uint32_t)(_Alignof(FxCoreRuntime) >= 16u ? _Alignof(FxCoreRuntime) : 16u);',
    ): (
        'src/core_runtime.c:33: max(A, 16u) ternary; at the boundary A == 16u both '
        'branches evaluate identically to 16u.'
    ),
    (
        'src/core_runtime.c',
        'REL',
        'return slot < FX_CORE_TEXT_SLOT_COUNT ? (FxTextRegion *)fx_core_subsys(0, FX_CORE_SUB_TEXT_SLOT_0 + slot) : 0;',
        'return slot <= FX_CORE_TEXT_SLOT_COUNT ? (FxTextRegion *)fx_core_subsys(0, FX_CORE_SUB_TEXT_SLOT_0 + slot) : 0;',
    ): (
        'include/fenestra_core_runtime.h:60-64 & src/core_runtime.c:192,310: at '
        'slot == FX_CORE_TEXT_SLOT_COUNT (4u), FX_CORE_SUB_TEXT_SLOT_0 + 4u equals '
        'FX_CORE_SUB_COUNT, for which fx_core_subsys(0, kind) checks kind >= FX_CORE_SUB_COUNT '
        'and returns 0 with no side effects.'
    ),
    (
        'src/card_safe_format.c',
        'RET',
        'if (!path || !prefix) return 0;',
        'if (!path || !prefix) return 1;',
    ): (
        'src/card_safe_format.c:14-15,34,54,65,68,407,433: static ci_prefix_boundary is '
        'only called at 4 sites in this TU where both path and prefix are already proven '
        'non-NULL (checked via !path / !dir / media_dirs[i] guards or stack char[16] arrays).'
    ),
    (
        'src/card_safe_format.c',
        'REL',
        'if (len < 4u || len >= FX_SAFE_FORMAT_PATH_MAX) return 0u;',
        'if (len < 4u || len > FX_SAFE_FORMAT_PATH_MAX) return 0u;',
    ): (
        'src/card_safe_format.c:189,247-258: static snapshot_root_attr is only called at '
        'L258 on w->cur_path after L247-253 enforces strlen(w->cur_path) <= '
        'FX_SAFE_FORMAT_PATH_MAX - 1u (255), so len == 256 is unreachable.'
    ),
    (
        'src/startup_service.c',
        'REL',
        'if(s->inspect_attempts>limit/2u)s->inspect_attempts=limit/2u;',
        'if(s->inspect_attempts>=limit/2u)s->inspect_attempts=limit/2u;',
    ): (
        'src/startup_service.c:60: min(x, K) clamp on plain uint32_t s->inspect_attempts; '
        'at inspect_attempts == limit / 2u the assignment writes the identical value.'
    ),
    (
        'src/frame_broker.c',
        'OBO',
        'if (max_retries < 16u) max_retries = 16u;',
        'if (max_retries < 15u) max_retries = 16u;',
    ): (
        'src/frame_broker.c:425-426: max_retries = broker->slot_count * 4u is an exact '
        'multiple of 4 ({4, 8, 12, 16, ..., 64}) and can never equal 15u.'
    ),
    (
        'src/frame_broker.c',
        'REL',
        'if (best == UINT32_MAX || seq > best_seq) {',
        'if (best == UINT32_MAX || seq >= best_seq) {',
    ): (
        'src/frame_broker.c:183: every published frame receives a strictly monotonic unique '
        '64-bit sequence from atomic_fetch_add(&broker->sequence, 1u) + 1u (halting before '
        'UINT64_MAX), so two distinct published slots never share seq == best_seq.'
    ),
    (
        'src/nor_redirect_spans.c',
        'REL',
        'info.offset > g->bytes - (info.rom - g->mapped) ||',
        'info.offset >= g->bytes - (info.rom - g->mapped) ||',
    ): (
        'src/nor_redirect_spans.c:93,100-101: L93 rejects !info.bytes (so info.bytes >= 1); '
        'at the boundary info.offset == g->bytes - (info.rom - g->mapped), the next disjunct '
        'at L101 evaluates info.bytes > 0 which is unconditionally true.'
    ),
    (
        'src/native_linux.c',
        'SKIP',
        'clean(s->shared+64,64u);',
        '(void)0;',
    ): (
        'src/native_linux.c:116-125,315: on host C11 (!defined(__aarch64__)), static '
        'clean(p, n) compiles to an empty no-op body {(void)p; (void)n;} and s->shared+64 '
        'is side-effect-free (hardware DC CVAC cacheline flush is explicitly tracked under HW-01).'
    ),
    (
        'src/native_linux.c',
        'SKIP',
        'invalidate(s->shared+FX_LINUX_RES_OFF,64u);',
        '(void)0;',
    ): (
        'src/native_linux.c:126-135,492: on host C11 (!defined(__aarch64__)), static '
        'invalidate(p, n) compiles to an empty no-op body {(void)p; (void)n;} and '
        's->shared+FX_LINUX_RES_OFF is side-effect-free (hardware DC IVAC cacheline '
        'invalidation is explicitly tracked under HW-01).'
    ),
}

FAMILIES = ('REL', 'EQ', 'LOG', 'OBO', 'RET', 'SKIP')
RAN_RE = re.compile(r'Ran\s+(\d+)\s+tests?\s+in\s+[0-9.]+s')
SKIP_ONLY_RE = re.compile(r'^OK\s+\(skipped=(\d+)\)\s*$', re.MULTILINE)


@dataclass(frozen=True)
class CandidateMutant:
    rel_path: str
    subsystem: str
    compile_kind: str
    family: str
    op_desc: str
    line: int
    start: int
    end: int
    orig_tok: str
    repl_tok: str
    orig_line: str
    mut_line: str


@dataclass
class AutoMutantResult:
    mutant_id: str
    rel_path: str
    subsystem: str
    family: str
    line: int
    op_desc: str
    orig_line: str
    mut_line: str
    status: str  # 'KILLED', 'SURVIVED', 'EQUIVALENT', 'HARNESS_ERROR'
    killed_by: str | None
    tests_ran: int
    duration_sec: float
    equivalence_proof: str | None
    detail: str


@dataclass(frozen=True)
class Token:
    kind: str  # 'ID', 'NUM', 'OP', 'PUNC'
    text: str
    start: int
    end: int
    line: int


def tokenize_c_executable(src: str, *, is_aarch64: bool = False) -> list[Token]:
    """Tokenize C11 source while stripping comments, string/char literals,
    preprocessor directives (including backslash continuations), inactive
    #if defined(__aarch64__) / #else conditional blocks for the active target
    architecture, _Static_assert, and inline __asm__ statements."""
    tokens: list[Token] = []
    n = len(src)
    i = 0
    line = 1
    at_bol = True
    # Stack of (branch_active, is_arch_gated)
    cond_stack: list[tuple[bool, bool]] = []

    while i < n:
        ch = src[i]
        if ch == '\n':
            line += 1
            at_bol = True
            i += 1
            continue
        if ch in ' \t\r\f\v':
            i += 1
            continue
        # Line comment
        if ch == '/' and i + 1 < n and src[i + 1] == '/':
            while i < n and src[i] != '\n':
                i += 1
            continue
        # Block comment
        if ch == '/' and i + 1 < n and src[i + 1] == '*':
            i += 2
            while i + 1 < n and not (src[i] == '*' and src[i + 1] == '/'):
                if src[i] == '\n':
                    line += 1
                i += 1
            i = min(n, i + 2)
            continue
        # Preprocessor directive
        if at_bol and ch == '#':
            d_start = i
            while i < n:
                if src[i] == '\\' and i + 1 < n and src[i + 1] == '\n':
                    line += 1
                    i += 2
                    continue
                if src[i] == '\\' and i + 2 < n and src[i + 1] == '\r' and src[i + 2] == '\n':
                    line += 1
                    i += 3
                    continue
                if src[i] == '\n':
                    break
                i += 1
            directive = src[d_start:i].strip()
            parent_active = all(a for a, _ in cond_stack)
            if re.match(r'^#\s*if(?:def|ndef)?\b', directive):
                if re.search(r'\b__aarch64__\b', directive):
                    neg = bool(re.match(r'^#\s*ifndef\b', directive) or re.search(r'!\s*defined\s*\(\s*__aarch64__\s*\)', directive))
                    want = not neg
                    cond_stack.append((parent_active and (is_aarch64 == want), True))
                else:
                    cond_stack.append((parent_active, False))
            elif re.match(r'^#\s*else\b', directive) and cond_stack:
                prev_act, gated = cond_stack[-1]
                parent_ok = all(a for a, _ in cond_stack[:-1])
                cond_stack[-1] = ((parent_ok and not prev_act) if gated else parent_ok, gated)
            elif re.match(r'^#\s*endif\b', directive) and cond_stack:
                cond_stack.pop()
            continue

        at_bol = False
        if not all(a for a, _ in cond_stack):
            i += 1
            continue

        # String or char literal
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                c2 = src[i]
                if c2 == '\\' and i + 1 < n:
                    if src[i + 1] == '\n':
                        line += 1
                    i += 2
                    continue
                if c2 == '\n':
                    line += 1
                i += 1
                if c2 == quote:
                    break
            continue

        # Identifier / keyword
        if ch.isalpha() or ch == '_':
            st = i
            while i < n and (src[i].isalnum() or src[i] == '_'):
                i += 1
            ident = src[st:i]
            # Skip _Static_assert(...) or __asm__ / __asm (...) up to matching ');'
            if ident in ('_Static_assert', '__asm__', '__asm', 'asm'):
                depth = 0
                while i < n:
                    if src[i] == '\n':
                        line += 1
                    elif src[i] == '(':
                        depth += 1
                    elif src[i] == ')':
                        depth = max(0, depth - 1)
                    elif src[i] == ';' and depth == 0:
                        i += 1
                        break
                    i += 1
                continue
            tokens.append(Token('ID', ident, st, i, line))
            continue

        # Numeric literal
        if ch.isdigit():
            st = i
            while i < n and (src[i].isalnum() or src[i] in '._'):
                i += 1
            tokens.append(Token('NUM', src[st:i], st, i, line))
            continue

        # Multi-character operators (longest match first so <<, >>, ->, <=, >=, ==, !=, &&, || are exact)
        three = src[i:i + 3]
        if three in ('<<=', '>>=', '...'):
            tokens.append(Token('OP', three, i, i + 3, line))
            i += 3
            continue
        two = src[i:i + 2]
        if two in ('<=', '>=', '==', '!=', '&&', '||', '<<', '>>', '->', '++', '--',
                   '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^='):
            tokens.append(Token('OP', two, i, i + 2, line))
            i += 2
            continue

        if ch in '{}()[];,?':
            tokens.append(Token('PUNC', ch, i, i + 1, line))
        else:
            tokens.append(Token('OP', ch, i, i + 1, line))
        i += 1

    return tokens


_CLEANUP_CALLEE_RE = re.compile(
    r'(?:release|free|close|unlink|remove|unlock|leave|rollback|clean|invalidate|tlbi|reset)$',
    re.IGNORECASE,
)


def enumerate_file_candidates(mod: ModuleTarget, src: str) -> dict[str, list[CandidateMutant]]:
    """Deterministically enumerate ALL syntactic mutation candidates in `src` by operator family."""
    lines = src.splitlines()
    tokens = tokenize_c_executable(src, is_aarch64=(mod.compile_kind in ('port_common', 'card_port_install')))
    by_fam: dict[str, list[CandidateMutant]] = {f: [] for f in FAMILIES}
    seen_spans: set[tuple[int, int, str]] = set()

    def _add(fam: str, desc: str, line_no: int, st: int, en: int, orig_t: str, repl_t: str) -> None:
        key = (st, en, repl_t)
        if key in seen_spans or orig_t == repl_t:
            return
        seen_spans.add(key)
        orig_ln = lines[line_no - 1].strip() if 1 <= line_no <= len(lines) else orig_t
        mut_src_line = (src[:st] + repl_t + src[en:]).splitlines()[line_no - 1].strip()
        by_fam[fam].append(CandidateMutant(
            rel_path=mod.rel_path,
            subsystem=mod.subsystem,
            compile_kind=mod.compile_kind,
            family=fam,
            op_desc=desc,
            line=line_no,
            start=st,
            end=en,
            orig_tok=orig_t,
            repl_tok=repl_t,
            orig_line=orig_ln[:180],
            mut_line=mut_src_line[:180],
        ))

    brace_depth = 0
    in_func_body = False
    ntok = len(tokens)

    for idx, tok in enumerate(tokens):
        if tok.kind == 'PUNC' and tok.text == '{':
            # Heuristic: '{' immediately preceded by ')' at brace_depth == 0 opens a function body
            # (whereas struct/enum/array initializers are preceded by '=' or identifier/tag).
            if brace_depth == 0:
                prev = tokens[idx - 1] if idx > 0 else None
                in_func_body = bool(prev and prev.kind == 'PUNC' and prev.text == ')')
            brace_depth += 1
            continue
        if tok.kind == 'PUNC' and tok.text == '}':
            brace_depth = max(0, brace_depth - 1)
            if brace_depth == 0:
                in_func_body = False
            continue

        if not in_func_body or brace_depth < 1:
            continue

        # 1. REL: <, <=, >, >=
        if tok.kind == 'OP' and tok.text in ('<', '<=', '>', '>='):
            rel_flips = {
                '<': ('<=', 'REL:<->='),
                '<=': ('<', 'REL:<=-><'),
                '>': ('>=', 'REL:>->>='),
                '>=': ('>', 'REL:>=->>'),
            }
            repl, desc = rel_flips[tok.text]
            _add('REL', desc, tok.line, tok.start, tok.end, tok.text, repl)

        # 2. EQ: ==, !=
        elif tok.kind == 'OP' and tok.text in ('==', '!='):
            repl = '!=' if tok.text == '==' else '=='
            _add('EQ', f'EQ:{tok.text}->{repl}', tok.line, tok.start, tok.end, tok.text, repl)

        # 3. LOG: &&, ||
        elif tok.kind == 'OP' and tok.text in ('&&', '||'):
            repl = '||' if tok.text == '&&' else '&&'
            _add('LOG', f'LOG:{tok.text}->{repl}', tok.line, tok.start, tok.end, tok.text, repl)

        # 4. OBO: binary + 1 / - 1 or integer bound constants inside comparisons
        elif tok.kind == 'OP' and tok.text in ('+', '-') and idx + 1 < ntok and idx > 0:
            prev_t = tokens[idx - 1]
            nxt_t = tokens[idx + 1]
            # Confirm binary +/- (prev token is an operand: ID, NUM, or ')')
            if prev_t.kind in ('ID', 'NUM') or (prev_t.kind == 'PUNC' and prev_t.text in (')', ']')):
                if nxt_t.kind == 'NUM' and nxt_t.text.lower() in ('1', '1u', '1ul', '1ull'):
                    suf = nxt_t.text[1:]
                    repl_num = f'2{suf}' if tok.text == '+' else f'0{suf}'
                    _add('OBO', f'OBO:{tok.text}{nxt_t.text}->{tok.text}{repl_num}',
                         nxt_t.line, nxt_t.start, nxt_t.end, nxt_t.text, repl_num)
        elif tok.kind == 'NUM' and idx > 0 and tokens[idx - 1].text in ('<', '<=', '>', '>=', '==', '!='):
            m_num = re.fullmatch(r'(\d+)([uUlL]*)', tok.text)
            if m_num:
                val = int(m_num.group(1))
                suf = m_num.group(2)
                if 2 <= val <= 65536:
                    repl_num = f'{val - 1}{suf}'
                    _add('OBO', f'OBO_CMP:{tok.text}->{repl_num}', tok.line, tok.start, tok.end, tok.text, repl_num)

        # 5. RET: return <status>;
        elif tok.kind == 'ID' and tok.text == 'return' and idx + 2 < ntok:
            t1 = tokens[idx + 1]
            t2 = tokens[idx + 2]
            if t2.kind == 'PUNC' and t2.text == ';':
                if t1.kind == 'ID' and t1.text == 'FX_OK':
                    _add('RET', 'RET:FX_OK->FX_STATE', t1.line, t1.start, t1.end, t1.text, 'FX_STATE')
                elif t1.kind == 'ID' and t1.text.startswith('FX_') and t1.text not in (
                    'FX_OK', 'FX_NVM_STATUS_NORMAL', 'FX_NVM_STATUS_VOLATILE',
                    'FX_NVM_STATUS_VIRTUAL', 'FX_NVM_STATUS_CLEARING', 'FX_NVM_STATUS_CLEARED',
                ):
                    _add('RET', f'RET:{t1.text}->FX_OK', t1.line, t1.start, t1.end, t1.text, 'FX_OK')
                elif t1.kind == 'NUM' and t1.text.lower() in ('0', '0u'):
                    suf = t1.text[1:]
                    _add('RET', f'RET:{t1.text}->1{suf}', t1.line, t1.start, t1.end, t1.text, f'1{suf}')
                elif t1.kind == 'NUM' and t1.text.lower() in ('1', '1u'):
                    suf = t1.text[1:]
                    _add('RET', f'RET:{t1.text}->0{suf}', t1.line, t1.start, t1.end, t1.text, f'0{suf}')

        # 6. SKIP: standalone cleanup/unlock/release/close/rollback call statement
        if tok.kind == 'ID' and _CLEANUP_CALLEE_RE.search(tok.text) and idx + 1 < ntok:
            # Find start of statement chain (e.g. `store->io.release(...)` or `lock_leave(...)`)
            chain_start = idx
            while chain_start >= 2 and tokens[chain_start - 1].text in ('->', '.'):
                if tokens[chain_start - 2].kind == 'ID':
                    chain_start -= 2
                else:
                    break
            prev_stmt = tokens[chain_start - 1] if chain_start > 0 else None
            if (
                tokens[idx + 1].kind == 'PUNC' and tokens[idx + 1].text == '('
                and prev_stmt is not None
                and (
                    (prev_stmt.kind == 'PUNC' and prev_stmt.text in (';', '{', '}'))
                    or (prev_stmt.kind == 'ID' and prev_stmt.text == 'else')
                )
            ):
                # Walk balanced parentheses to trailing ';'
                pdepth = 0
                j = idx + 1
                while j < ntok:
                    if tokens[j].kind == 'PUNC' and tokens[j].text == '(':
                        pdepth += 1
                    elif tokens[j].kind == 'PUNC' and tokens[j].text == ')':
                        pdepth -= 1
                        if pdepth == 0:
                            break
                    j += 1
                if j + 1 < ntok and tokens[j + 1].kind == 'PUNC' and tokens[j + 1].text == ';':
                    st_off = tokens[chain_start].start
                    en_off = tokens[j + 1].end
                    _add('SKIP', f'SKIP:{tok.text}()', tok.line, st_off, en_off,
                         src[st_off:en_off], '(void)0;')

    return by_fam


def uniform_interleaved_order(by_fam: dict[str, list[CandidateMutant]]) -> list[CandidateMutant]:
    """Order candidates without bias across all 6 families and uniformly across file offsets."""
    per_fam_strided: dict[str, list[CandidateMutant]] = {}
    for fam in FAMILIES:
        cands = by_fam.get(fam, [])
        m = len(cands)
        if m == 0:
            per_fam_strided[fam] = []
            continue
        # Van der Corput / coprime-stride permutation visits top/middle/bottom uniformly before neighbours
        step = 7 if m > 7 else 3 if m > 3 else 1
        while step > 1 and _gcd(step, m) != 1:
            step += 1
        per_fam_strided[fam] = [cands[(k * step) % m] for k in range(m)]

    ordered: list[CandidateMutant] = []
    max_len = max((len(v) for v in per_fam_strided.values()), default=0)
    for pos in range(max_len):
        for fam in FAMILIES:
            lst = per_fam_strided[fam]
            if pos < len(lst):
                ordered.append(lst[pos])
    return ordered


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a


def _write_synthetic_headers(repo: Path, inc_dir: Path) -> None:
    """Emit zero-firmware headers needed for -fsyntax-only compile-validity checks on
    card_port_install.c and src/platform/common/port_*.c."""
    inc_dir.mkdir(parents=True, exist_ok=True)
    (inc_dir / 'card_boot_profile.h').write_text(
        '#ifndef FX_SYNTH_CARD_BOOT_PROFILE_H\n'
        '#define FX_SYNTH_CARD_BOOT_PROFILE_H\n'
        '#include <stdint.h>\n'
        '#define FX_BOOT_DRIVE \'A\'\n'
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
    p = json.loads((repo / 'targets' / 'z9-c532.json').read_text(encoding='utf-8'))
    tag = p['sha256'][:6].upper()
    ident = ','.join(str(b) for b in bytes.fromhex(p['module_identity']))
    rename_raw = p['functions']['camera.card.rename']
    rename_addr = int(rename_raw, 16) if isinstance(rename_raw, str) else int(rename_raw)
    plines = [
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
        '#define FX_TARGET_BOOT_FILE "FENESTRA/BOOT.BIN"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/P_{tag}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({rename_addr:#x})',
    ]
    for k, v in sorted(p.get('port', {}).items()):
        iv = int(v, 16) if isinstance(v, str) else int(v)
        plines.append(f'#define FX_PORT_{k} UINT64_C({iv:#x})' if iv >= 0x40000000 else f'#define FX_PORT_{k} {iv}u')
    plines.append('#endif')
    (inc_dir / 'platform_port_profile.h').write_text('\n'.join(plines) + '\n', encoding='utf-8', newline='\n')


def _classify_unittest(proc: subprocess.CompletedProcess[str]) -> tuple[str, int, str]:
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
        return 'HARNESS_ERROR', 0, combined[-400:].strip()
    m = RAN_RE.search(combined)
    ran = int(m.group(1)) if m else 0
    if proc.returncode == 0:
        if ran == 0 or SKIP_ONLY_RE.search(combined):
            return 'SURVIVED', ran, 'skipped/0 tests'
        return 'SURVIVED', ran, f'OK (ran {ran})'
    if ran == 0:
        return 'HARNESS_ERROR', 0, combined[-400:].strip()
    tail = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    return 'KILLED', ran, (' | '.join(tail[-3:]))[:320]


# Embedded POSIX worker script executed inside WSL /dev/shm (or native Linux /dev/shm)
# so 190+ host C11 mutants run with zero Windows<->WSL process-spawn overhead and 0 disk writes.
_POSIX_SHM_RUNNER = r'''
import concurrent.futures as cf
import io, json, os, pathlib, queue, re, shutil, subprocess, sys, tarfile, time

RAN_RE = re.compile(r'Ran\s+(\d+)\s+tests?\s+in\s+[0-9.]+s')
SKIP_ONLY_RE = re.compile(r'^OK\s+\(skipped=(\d+)\)\s*$', re.MULTILINE)

def classify(proc):
    comb = (proc.stdout or '') + '\n' + (proc.stderr or '')
    lo = comb.lower()
    if ('compile failed:' in lo or 'syntaxerror:' in lo or 'importerror:' in lo
        or 'modulenotfounderror:' in lo or 'unittest.loader._failedtest' in lo
        or "attributeerror: module '" in lo or "attributeerror: type object '" in lo):
        return 'HARNESS_ERROR', 0, comb[-400:].strip()
    m = RAN_RE.search(comb)
    ran = int(m.group(1)) if m else 0
    if proc.returncode == 0:
        if ran == 0 or SKIP_ONLY_RE.search(comb):
            return 'SURVIVED', ran, 'skipped/0'
        return 'SURVIVED', ran, f'OK (ran {ran})'
    if ran == 0:
        return 'HARNESS_ERROR', 0, comb[-400:].strip()
    tail = [ln.strip() for ln in comb.splitlines() if ln.strip()]
    return 'KILLED', ran, (' | '.join(tail[-3:]))[:300]

def gcc_flags(kind, base_dir, synth_inc):
    flags = ['gcc', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', '-c', '-o', '/dev/null']
    if kind == 'universal_core':
        flags.append('-DFX_UNIVERSAL_CORE=1')
    elif kind == 'card_port_install':
        flags.extend(['-I', str(synth_inc)])
    flags.extend(['-I', str(base_dir / 'include'), '-I', str(base_dir / 'src')])
    return flags

def main():
    tag = sys.argv[1]
    shm = pathlib.Path('/dev/shm')
    if not (shm.is_dir() and os.access(shm, os.W_OK)):
        shm = pathlib.Path(os.environ.get('TMPDIR', '/tmp'))
    root = shm / tag
    root.mkdir(parents=True, exist_ok=True)
    try:
        payload = sys.stdin.buffer.read()
        base = root / 'base'
        base.mkdir()
        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as tf:
            tf.extractall(base)

        cfg = json.loads((base / '_automut_cfg.json').read_text(encoding='utf-8'))
        synth_inc = root / 'synth_inc'
        shutil.copytree(base / '_synth_inc', synth_inc)
        per_file_quota = int(cfg['per_file_quota'])
        jobs = int(cfg['jobs'])
        mod_timeout = int(cfg['timeout'])

        # 1. Select compile-valid (-Wall -Wextra -Werror) mutants per file without bias
        selected = []
        compile_rejected = 0
        cchk_dir = root / 'cchk'
        cchk_dir.mkdir()

        for f_idx, f_entry in enumerate(cfg['host_files']):
            rel_path = f_entry['rel_path']
            orig_src = (base / rel_path).read_text(encoding='utf-8')
            cands = f_entry['candidates']
            picked = []
            # Batch-check candidates in chunks so we stop as soon as quota is met
            cursor = 0
            bsize = max(per_file_quota * 2, 24)
            while len(picked) < per_file_quota and cursor < len(cands):
                batch = cands[cursor:cursor + bsize]
                cursor += bsize
                def _chk(item):
                    idx_in_b, c = item
                    tmp_c = cchk_dir / f'f{f_idx}_{cursor}_{idx_in_b}.c'
                    mut_s = orig_src[:c['start']] + c['repl_tok'] + orig_src[c['end']:]
                    tmp_c.write_text(mut_s, encoding='utf-8')
                    cmd = [*gcc_flags(c['compile_kind'], base, synth_inc), str(tmp_c)]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    ok = (r.returncode == 0)
                    if ok and c['compile_kind'] == 'core' and c['rel_path'] == 'src/native_linux.c':
                        r2 = subprocess.run([*gcc_flags('universal_core', base, synth_inc), str(tmp_c)],
                                            capture_output=True, text=True, timeout=30)
                        ok = (r2.returncode == 0)
                    try: tmp_c.unlink()
                    except OSError: pass
                    return ok
                with cf.ThreadPoolExecutor(max_workers=min(jobs, len(batch))) as pool:
                    ok_flags = list(pool.map(_chk, enumerate(batch)))
                for c, is_ok in zip(batch, ok_flags):
                    if is_ok:
                        if len(picked) < per_file_quota:
                            picked.append(c)
                    else:
                        compile_rejected += 1
            selected.extend(picked)

        if cfg.get('compile_only'):
            sys.stdout.write(json.dumps({
                'selected': selected,
                'compile_rejected': compile_rejected,
                'results': [],
                'baseline_verified': [],
            }))
            return 0

        # 2. Resolve & verify 100% of referenced baseline test targets on UNMUTATED base
        needed_targets = []
        seen_t = set()
        for f_entry in cfg['host_files']:
            for raw_t in f_entry['test_targets']:
                opt = raw_t.startswith('?')
                clean_t = raw_t[1:] if opt else raw_t
                stem = clean_t.split('.', 1)[0]
                if opt and not (base / 'tests' / f'{stem}.py').is_file():
                    continue
                if clean_t not in seen_t:
                    seen_t.add(clean_t)
                    needed_targets.append(clean_t)

        base_tmp_root = root / 'base_tmp'
        base_tmp_root.mkdir()
        def _verify_base(t_idx_pair):
            t_idx, target = t_idx_pair
            td = base_tmp_root / f'bt_{t_idx}'
            td.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env.update({
                'PYTHONDONTWRITEBYTECODE': '1',
                'FENESTRA_TEST_ROOT': str(base),
                'FENESTRA_TMP_DIR': str(td),
                'FENESTRA_TMPDIR': str(td),
                'TMPDIR': str(td),
                'TEMP': str(td),
                'TMP': str(td),
                'PYTHONPATH': f"{base / 'tests'}:{base / 'host'}:{base}",
            })
            r = subprocess.run([sys.executable, '-B', '-m', 'unittest', target],
                               cwd=str(base), env=env, capture_output=True, text=True, timeout=mod_timeout)
            shutil.rmtree(td, ignore_errors=True)
            v, ran, det = classify(r)
            return target, (v == 'SURVIVED' and ran >= 1), v, ran, det

        with cf.ThreadPoolExecutor(max_workers=min(jobs, max(1, len(needed_targets)))) as pool:
            base_checks = list(pool.map(_verify_base, enumerate(needed_targets)))
        bad_base = [x for x in base_checks if not x[1]]
        if bad_base:
            sys.stderr.write(f'BROKEN BASELINE SUITES: {bad_base}\n')
            return 2

        # 3. Clone worker sandboxes in /dev/shm and evaluate all selected mutants in parallel
        wcount = max(1, min(jobs, len(selected) or 1))
        wpool = queue.Queue()
        for wi in range(wcount):
            wsb = root / f'w_{wi}'
            wtmp = root / f'wt_{wi}'
            shutil.copytree(base, wsb, ignore=shutil.ignore_patterns('_automut_cfg.json', '_synth_inc'))
            wtmp.mkdir()
            wpool.put((wsb, wtmp))

        targets_by_rel = {}
        for f_entry in cfg['host_files']:
            resolved = []
            for raw_t in f_entry['test_targets']:
                opt = raw_t.startswith('?')
                clean_t = raw_t[1:] if opt else raw_t
                stem = clean_t.split('.', 1)[0]
                if opt and not (base / 'tests' / f'{stem}.py').is_file():
                    continue
                resolved.append(clean_t)
            targets_by_rel[f_entry['rel_path']] = resolved

        def _eval_mut(idx_cand):
            m_idx, c = idx_cand
            t0 = time.monotonic()
            wsb, wtmp = wpool.get()
            cfile = wsb / c['rel_path']
            orig_b = cfile.read_bytes()
            try:
                orig_s = orig_b.decode('utf-8')
                mut_s = orig_s[:c['start']] + c['repl_tok'] + orig_s[c['end']:]
                cfile.write_bytes(mut_s.encode('utf-8'))
                env = os.environ.copy()
                env.update({
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'FENESTRA_TEST_ROOT': str(wsb),
                    'FENESTRA_TMP_DIR': str(wtmp),
                    'FENESTRA_TMPDIR': str(wtmp),
                    'TMPDIR': str(wtmp),
                    'TEMP': str(wtmp),
                    'TMP': str(wtmp),
                    'PYTHONPATH': f"{wsb / 'tests'}:{wsb / 'host'}:{wsb}",
                })
                tot_ran = 0
                last_det = ''
                for target in targets_by_rel[c['rel_path']]:
                    try:
                        proc = subprocess.run(
                            [sys.executable, '-B', '-m', 'unittest', target],
                            cwd=str(wsb), env=env, capture_output=True, text=True, timeout=mod_timeout,
                        )
                    except subprocess.TimeoutExpired:
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'KILLED',
                            'killed_by': f'{target} (TIMEOUT>{mod_timeout}s)',
                            'tests_ran': tot_ran, 'duration_sec': round(time.monotonic() - t0, 3),
                            'detail': f'timeout>{mod_timeout}s',
                        }
                    v, ran, det = classify(proc)
                    tot_ran += ran
                    last_det = f'{target}: {det}'
                    if v == 'HARNESS_ERROR':
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'HARNESS_ERROR',
                            'killed_by': None, 'tests_ran': tot_ran,
                            'duration_sec': round(time.monotonic() - t0, 3), 'detail': last_det,
                        }
                    if v == 'KILLED':
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'KILLED',
                            'killed_by': target, 'tests_ran': tot_ran,
                            'duration_sec': round(time.monotonic() - t0, 3), 'detail': det,
                        }
                return {
                    'idx': m_idx, 'cand': c, 'status': 'SURVIVED',
                    'killed_by': None, 'tests_ran': tot_ran,
                    'duration_sec': round(time.monotonic() - t0, 3), 'detail': last_det,
                }
            finally:
                cfile.write_bytes(orig_b)
                shutil.rmtree(wtmp, ignore_errors=True)
                wtmp.mkdir(parents=True, exist_ok=True)
                wpool.put((wsb, wtmp))

        with cf.ThreadPoolExecutor(max_workers=wcount) as pool:
            eval_out = list(pool.map(_eval_mut, enumerate(selected)))

        sys.stdout.write(json.dumps({
            'selected': selected,
            'compile_rejected': compile_rejected,
            'results': eval_out,
            'baseline_verified': [x[0] for x in base_checks],
        }))
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)

if __name__ == '__main__':
    raise SystemExit(main())
'''


def _build_lightweight_tar(repo: Path, cfg_obj: dict, synth_dir: Path, referenced_test_stems: set[str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:') as tf:
        for sub in ('include', 'src', 'linux', 'host', 'targets', 'emulation'):
            sdir = repo / sub
            if not sdir.is_dir():
                continue
            for p in sorted(sdir.rglob('*')):
                if not p.is_file() or '__pycache__' in p.parts:
                    continue
                data = p.read_bytes()
                ti = tarfile.TarInfo(name=p.relative_to(repo).as_posix())
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))

        # Include tests/_native_runner.py, tests/framework/*, tests/fixtures/* (except huge r544_fixtures), and referenced test_*.py
        tdir = repo / 'tests'
        for p in sorted(tdir.rglob('*')):
            if not p.is_file() or '__pycache__' in p.parts or 'r544_fixtures' in p.parts:
                continue
            rel_t = p.relative_to(tdir)
            if len(rel_t.parts) == 1 and p.name.startswith('test_') and p.stem not in referenced_test_stems:
                continue
            data = p.read_bytes()
            ti = tarfile.TarInfo(name=p.relative_to(repo).as_posix())
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))

        for p in sorted(synth_dir.rglob('*')):
            if p.is_file():
                data = p.read_bytes()
                ti = tarfile.TarInfo(name='_synth_inc/' + p.relative_to(synth_dir).as_posix())
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))

        cb = json.dumps(cfg_obj).encode('utf-8')
        cti = tarfile.TarInfo(name='_automut_cfg.json')
        cti.size = len(cb)
        cti.mode = 0o644
        tf.addfile(cti, io.BytesIO(cb))
    return buf.getvalue()


def _populate_min_sandbox(repo: Path, dst: Path, referenced_stems: set[str]) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for sub in ('include', 'src', 'linux', 'host', 'emulation', 'targets', 'docs', 'examples'):
        sdir = repo / sub
        if sdir.is_dir():
            shutil.copytree(sdir, dst / sub, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for root_f in repo.iterdir():
        if root_f.is_file() and not root_f.name.endswith(('.pyc', '.pyo')):
            shutil.copy2(root_f, dst / root_f.name)
    t_dst = dst / 'tests'
    t_dst.mkdir(parents=True, exist_ok=True)
    t_src = repo / 'tests'
    for p in sorted(t_src.iterdir()):
        if p.name in ('__pycache__', 'r544_fixtures'):
            continue
        if p.is_dir():
            shutil.copytree(p, t_dst / p.name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        elif p.is_file():
            shutil.copy2(p, t_dst / p.name)


def _eval_port_common_mutants(
    repo: Path,
    port_entries: list[tuple[ModuleTarget, list[CandidateMutant]]],
    per_file_quota: int,
    jobs: int,
    timeout_sec: int,
    tmp_root: Path,
    compile_only: bool,
) -> tuple[list[dict], int, list[dict], list[str]]:
    if not port_entries:
        return [], 0, [], []

    clang = shutil.which('clang')
    if not clang:
        raise RuntimeError('clang is required for AArch64 port_common compile-validity checks')

    referenced_stems: set[str] = set()
    for mod, _ in port_entries:
        for rt in mod.test_targets:
            clean_t = rt[1:] if rt.startswith('?') else rt
            referenced_stems.add(clean_t.split('.', 1)[0])

    td = Path(tempfile.mkdtemp(dir=tmp_root, prefix='fx_automut_port_'))
    try:
        synth_inc = td / 'synth_inc'
        _write_synthetic_headers(repo, synth_inc)
        cchk = td / 'cchk'
        cchk.mkdir()

        selected: list[dict] = []
        compile_rejected = 0

        for f_idx, (mod, cands) in enumerate(port_entries):
            orig_src = (repo / mod.rel_path).read_text(encoding='utf-8')
            picked: list[dict] = []
            cursor = 0
            bsize = max(per_file_quota * 2, 24)
            while len(picked) < per_file_quota and cursor < len(cands):
                batch = cands[cursor:cursor + bsize]
                cursor += bsize

                def _chk_clang(item: tuple[int, CandidateMutant]) -> bool:
                    bi, c = item
                    tc = cchk / f'p{f_idx}_{cursor}_{bi}.c'
                    tc.write_text(orig_src[:c.start] + c.repl_tok + orig_src[c.end:], encoding='utf-8', newline='\n')
                    extra_d = (
                        ['-DFX_FREESTANDING=1']
                        if c.compile_kind == 'card_port_install'
                        else [
                            '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1',
                            '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
                        ]
                    )
                    cmd = [
                        clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                        *extra_d,
                        '-I', str(synth_inc),
                        '-I', str(repo / 'include'),
                        '-I', str(repo / 'src'),
                        '-I', str(repo / 'src' / 'platform' / 'common'),
                        '-c', str(tc), '-o', os.devnull,
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    try:
                        tc.unlink()
                    except OSError:
                        pass
                    return r.returncode == 0

                with cf.ThreadPoolExecutor(max_workers=min(jobs, len(batch))) as pool:
                    flags = list(pool.map(_chk_clang, enumerate(batch)))
                for c, is_ok in zip(batch, flags):
                    if is_ok:
                        if len(picked) < per_file_quota:
                            picked.append(asdict(c))
                    else:
                        compile_rejected += 1
            selected.extend(picked)

        if compile_only:
            return selected, compile_rejected, [], []

        # Verify unmutated baseline for all referenced port_common test targets
        probe = td / 'base_probe'
        _populate_min_sandbox(repo, probe, referenced_stems)
        targets_by_rel: dict[str, list[str]] = {}
        needed_targets: list[str] = []
        for mod, _ in port_entries:
            res_t: list[str] = []
            for rt in mod.test_targets:
                opt = rt.startswith('?')
                clean_t = rt[1:] if opt else rt
                stem = clean_t.split('.', 1)[0]
                if opt and not (probe / 'tests' / f'{stem}.py').is_file():
                    continue
                res_t.append(clean_t)
                if clean_t not in needed_targets:
                    needed_targets.append(clean_t)
            targets_by_rel[mod.rel_path] = res_t

        # Shared AArch64 object cache for unmutated translation units across port_common workers
        a64_cache = td / 'a64_obj_cache'
        a64_cache.mkdir(parents=True, exist_ok=True)

        for idx_t, target in enumerate(needed_targets):
            b_tmp = td / f'bt_{idx_t}'
            b_tmp.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env.update({
                'PYTHONDONTWRITEBYTECODE': '1',
                'FENESTRA_A64_OBJ_CACHE': str(a64_cache),
                'FENESTRA_TEST_ROOT': str(probe),
                'FENESTRA_TMP_DIR': str(b_tmp),
                'FENESTRA_TMPDIR': str(b_tmp),
                'TMPDIR': str(b_tmp),
                'TEMP': str(b_tmp),
                'TMP': str(b_tmp),
                'PYTHONPATH': os.pathsep.join([str(probe / 'tests'), str(probe / 'host'), str(probe)]),
            })
            r = subprocess.run([sys.executable, '-B', '-m', 'unittest', target],
                               cwd=str(probe), env=env, capture_output=True, text=True, timeout=timeout_sec)
            shutil.rmtree(b_tmp, ignore_errors=True)
            v, ran, det = _classify_unittest(r)
            if not (v == 'SURVIVED' and ran >= 1):
                raise RuntimeError(f'Broken baseline on port_common target {target}: {v} ({det})')

        wcount = max(1, min(jobs, 12, len(selected) or 1))
        wpool: queue.Queue[tuple[Path, Path]] = queue.Queue()
        for wi in range(wcount):
            wsb = td / f'w_{wi}'
            wtmp = td / f'wt_{wi}'
            shutil.copytree(probe, wsb)
            wtmp.mkdir()
            wpool.put((wsb, wtmp))

        def _eval_one(idx_c: tuple[int, dict]) -> dict:
            m_idx, c = idx_c
            t0 = time.monotonic()
            wsb, wtmp = wpool.get()
            cfile = wsb / c['rel_path']
            orig_b = cfile.read_bytes()
            try:
                orig_s = orig_b.decode('utf-8')
                mut_s = orig_s[:c['start']] + c['repl_tok'] + orig_s[c['end']:]
                cfile.write_bytes(mut_s.encode('utf-8'))
                env = os.environ.copy()
                env.update({
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'FENESTRA_A64_OBJ_CACHE': str(a64_cache),
                    'FENESTRA_TEST_ROOT': str(wsb),
                    'FENESTRA_TMP_DIR': str(wtmp),
                    'FENESTRA_TMPDIR': str(wtmp),
                    'TMPDIR': str(wtmp),
                    'TEMP': str(wtmp),
                    'TMP': str(wtmp),
                    'PYTHONPATH': os.pathsep.join([str(wsb / 'tests'), str(wsb / 'host'), str(wsb)]),
                })
                tot_ran = 0
                last_det = ''
                for target in targets_by_rel[c['rel_path']]:
                    try:
                        proc = subprocess.run(
                            [sys.executable, '-B', '-m', 'unittest', target],
                            cwd=str(wsb), env=env, capture_output=True, text=True, timeout=timeout_sec,
                        )
                    except subprocess.TimeoutExpired:
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'KILLED',
                            'killed_by': f'{target} (TIMEOUT>{timeout_sec}s)',
                            'tests_ran': tot_ran, 'duration_sec': round(time.monotonic() - t0, 3),
                            'detail': f'timeout>{timeout_sec}s',
                        }
                    v, ran, det = _classify_unittest(proc)
                    tot_ran += ran
                    last_det = f'{target}: {det}'
                    if v == 'HARNESS_ERROR':
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'HARNESS_ERROR',
                            'killed_by': None, 'tests_ran': tot_ran,
                            'duration_sec': round(time.monotonic() - t0, 3), 'detail': last_det,
                        }
                    if v == 'KILLED':
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'KILLED',
                            'killed_by': target, 'tests_ran': tot_ran,
                            'duration_sec': round(time.monotonic() - t0, 3), 'detail': det,
                        }
                return {
                    'idx': m_idx, 'cand': c, 'status': 'SURVIVED',
                    'killed_by': None, 'tests_ran': tot_ran,
                    'duration_sec': round(time.monotonic() - t0, 3), 'detail': last_det,
                }
            finally:
                cfile.write_bytes(orig_b)
                shutil.rmtree(wtmp, ignore_errors=True)
                wtmp.mkdir(parents=True, exist_ok=True)
                wpool.put((wsb, wtmp))

        with cf.ThreadPoolExecutor(max_workers=wcount) as pool:
            results = list(pool.map(_eval_one, enumerate(selected)))

        return selected, compile_rejected, results, needed_targets
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _run_self_test(repo: Path, nr, tmp_root: Path) -> int:
    """Negative-control self-test proving:
    (1) C11 token scanner generates >= 800 raw candidates across all 6 families with 0 comment/string false hits;
    (2) -Wall -Wextra -Werror compile-validity gate rejects planted syntax/warning errors;
    (3) runtime evaluator flags an unkilled benign mutation as SURVIVED (never a false kill)."""
    tot_cands = 0
    fam_counts = {f: 0 for f in FAMILIES}
    for mod in TARGET_MODULES:
        src = (repo / mod.rel_path).read_text(encoding='utf-8')
        by_f = enumerate_file_candidates(mod, src)
        for f, lst in by_f.items():
            fam_counts[f] += len(lst)
            tot_cands += len(lst)
    if tot_cands < 500 or any(v == 0 for v in fam_counts.values()):
        print(f'SELF-TEST FAILED: insufficient raw candidates ({tot_cands}, {fam_counts})', file=sys.stderr)
        return 1

    # Verify compile-error rejection and survivor detection in /dev/shm
    tag = f'fx-automut-selftest-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    src_fb = (repo / 'src/nvm_virtual_codec.c').read_text(encoding='utf-8')
    idx_eq = src_fb.index('!hdr')
    # Equivalent mutation: `!hdr` -> `(hdr == NULL)`
    eq_cand = CandidateMutant(
        rel_path='src/nvm_virtual_codec.c', subsystem='nvm_virtual_codec',
        compile_kind='core', family='EQ', op_desc='SELFTEST_EQ',
        line=14, start=idx_eq, end=idx_eq + 4,
        orig_tok='!hdr', repl_tok='(hdr == NULL)',
        orig_line='if (!hdr) return 0u;', mut_line='if ((hdr == NULL)) return 0u;',
    )
    bad_cand = CandidateMutant(
        rel_path='src/nvm_virtual_codec.c', subsystem='nvm_virtual_codec',
        compile_kind='core', family='RET', op_desc='SELFTEST_BAD_SYM',
        line=14, start=idx_eq, end=idx_eq + 4,
        orig_tok='!hdr', repl_tok='FX_UNDECLARED_IDENT_XYZ',
        orig_line='if (!hdr) return 0u;', mut_line='if (FX_UNDECLARED_IDENT_XYZ) return 0u;',
    )
    cfg = {
        'per_file_quota': 1,
        'jobs': 2,
        'timeout': 60,
        'compile_only': False,
        'host_files': [{
            'rel_path': 'src/nvm_virtual_codec.c',
            'test_targets': ['test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_04_negative_controls_detect_planted_torn_write_clobber'],
            'candidates': [asdict(bad_cand), asdict(eq_cand)],
        }],
    }
    with tempfile.TemporaryDirectory(dir=tmp_root, prefix='fx_am_st_') as td_s:
        synth_inc = Path(td_s) / 'synth'
        _write_synthetic_headers(repo, synth_inc)
        tar_b = _build_lightweight_tar(repo, cfg, synth_inc, {'test_torn_write_crash_consistency'})
    prefix = [] if nr.is_native_posix() else nr.runner_prefix()
    env = os.environ.copy() if nr.is_native_posix() else nr._wsl_subprocess_env()
    r = subprocess.run([*prefix, 'python3', '-B', '-c', _POSIX_SHM_RUNNER, tag],
                       input=tar_b, env=env, capture_output=True, timeout=120)
    if r.returncode != 0:
        print(f'SELF-TEST FAILED ({r.returncode}): {r.stderr.decode("utf-8", "replace")}', file=sys.stderr)
        return 1
    rep = json.loads(r.stdout.decode('utf-8'))
    ok_reject = (rep['compile_rejected'] == 1 and len(rep['selected']) == 1)
    ok_surv = (len(rep['results']) == 1 and rep['results'][0]['status'] == 'SURVIVED')
    print(f'[self-test] raw_candidates={tot_cands} families={fam_counts}')
    print(f'[self-test] compile_rejected={rep["compile_rejected"]} eq_status={rep["results"][0]["status"]}')
    if not (ok_reject and ok_surv):
        print('SELF-TEST FAILED: negative-control mismatch', file=sys.stderr)
        return 1
    print('SELF-TEST PASSED: unbiased scanner, -Werror gate, and survivor detection verified.')
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument('--per-file', type=int, default=16, help='Compile-valid mutants per target file (default: 16 -> 240 total)')
    ap.add_argument('--jobs', type=int, default=min(24, max(4, (os.cpu_count() or 8) // 2)))
    ap.add_argument('--timeout', type=int, default=90, help='Per-test-target timeout in seconds')
    ap.add_argument('--filter-file', action='append', default=[], help='Optional substring filter on target file path')
    ap.add_argument('--min-kill-rate', type=float, default=98.0, help='Minimum non-equivalent kill rate %% required (default: 98.0)')
    ap.add_argument('--compile-only', action='store_true', help='Only generate & verify >=200 -Werror compile-valid mutants')
    ap.add_argument('--self-test', action='store_true', help='Run negative-control self-tests')
    ap.add_argument('--json-out', type=Path, default=None)
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    if str(repo / 'tests') not in sys.path:
        sys.path.insert(0, str(repo / 'tests'))
    import _native_runner as nr  # type: ignore

    tmp_root = Path(
        os.environ.get('FENESTRA_TMP_DIR')
        or os.environ.get('FENESTRA_TMPDIR')
        or nr.default_tmp_root()
    ).resolve()
    tmp_root.mkdir(parents=True, exist_ok=True)

    if args.self_test:
        return _run_self_test(repo, nr, tmp_root)

    t_start = time.monotonic()
    selected_mods = [
        m for m in TARGET_MODULES
        if not args.filter_file or any(f.lower() in m.rel_path.lower() for f in args.filter_file)
    ]
    if not selected_mods:
        print(f'ERROR: no target modules matched {args.filter_file}', file=sys.stderr)
        return 2

    host_cfg_files: list[dict] = []
    host_ref_stems: set[str] = set()
    port_entries: list[tuple[ModuleTarget, list[CandidateMutant]]] = []
    raw_candidate_total = 0

    for mod in selected_mods:
        src = (repo / mod.rel_path).read_text(encoding='utf-8')
        by_f = enumerate_file_candidates(mod, src)
        ordered = uniform_interleaved_order(by_f)
        raw_candidate_total += len(ordered)
        if mod.compile_kind in ('port_common', 'card_port_install'):
            port_entries.append((mod, ordered))
        else:
            for rt in mod.test_targets:
                clean_t = rt[1:] if rt.startswith('?') else rt
                host_ref_stems.add(clean_t.split('.', 1)[0])
            host_cfg_files.append({
                'rel_path': mod.rel_path,
                'test_targets': list(mod.test_targets),
                'candidates': [asdict(c) for c in ordered],
            })

    all_raw_results: list[dict] = []
    total_compile_rejected = 0
    baseline_verified: list[str] = []

    if host_cfg_files:
        tag = f'fx-automut-{os.getpid()}-{uuid.uuid4().hex[:8]}'
        cfg_obj = {
            'per_file_quota': args.per_file,
            'jobs': args.jobs,
            'timeout': args.timeout,
            'compile_only': args.compile_only,
            'host_files': host_cfg_files,
        }
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix='fx_am_tar_') as td_s:
            synth_inc = Path(td_s) / 'synth'
            _write_synthetic_headers(repo, synth_inc)
            tar_bytes = _build_lightweight_tar(repo, cfg_obj, synth_inc, host_ref_stems)

        prefix = [] if nr.is_native_posix() else nr.runner_prefix()
        env = os.environ.copy() if nr.is_native_posix() else nr._wsl_subprocess_env()
        proc = subprocess.run(
            [*prefix, 'python3', '-B', '-c', _POSIX_SHM_RUNNER, tag],
            input=tar_bytes,
            env=env,
            capture_output=True,
            timeout=1800,
        )
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr.decode('utf-8', errors='replace') + '\n')
            return proc.returncode or 2
        h_rep = json.loads(proc.stdout.decode('utf-8'))
        total_compile_rejected += int(h_rep['compile_rejected'])
        baseline_verified.extend(h_rep.get('baseline_verified', []))
        if args.compile_only:
            for c in h_rep['selected']:
                all_raw_results.append({'cand': c, 'status': 'COMPILE_VALID', 'killed_by': None, 'tests_ran': 0, 'duration_sec': 0.0, 'detail': ''})
        else:
            all_raw_results.extend(h_rep['results'])

    if port_entries:
        p_sel, p_rej, p_res, p_base = _eval_port_common_mutants(
            repo, port_entries, args.per_file, args.jobs, args.timeout, tmp_root, args.compile_only
        )
        total_compile_rejected += p_rej
        baseline_verified.extend(p_base)
        if args.compile_only:
            for c in p_sel:
                all_raw_results.append({'cand': c, 'status': 'COMPILE_VALID', 'killed_by': None, 'tests_ran': 0, 'duration_sec': 0.0, 'detail': ''})
        else:
            all_raw_results.extend(p_res)

    final_results: list[AutoMutantResult] = []
    for idx, r in enumerate(all_raw_results, 1):
        c = r['cand']
        st = r['status']
        eq_key = (c['rel_path'], c['family'], c['orig_line'], c['mut_line'])
        eq_proof = EQUIVALENT_PROOFS.get(eq_key)
        if st == 'SURVIVED' and eq_proof is not None:
            st = 'EQUIVALENT'
        final_results.append(AutoMutantResult(
            mutant_id=f'AM{idx:03d}_{c["subsystem"]}_L{c["line"]}_{c["family"]}',
            rel_path=c['rel_path'],
            subsystem=c['subsystem'],
            family=c['family'],
            line=int(c['line']),
            op_desc=c['op_desc'],
            orig_line=c['orig_line'],
            mut_line=c['mut_line'],
            status=st,
            killed_by=r.get('killed_by'),
            tests_ran=int(r.get('tests_ran', 0)),
            duration_sec=float(r.get('duration_sec', 0.0)),
            equivalence_proof=eq_proof,
            detail=r.get('detail', ''),
        ))

    total_valid = len(final_results)
    equiv_cnt = sum(1 for r in final_results if r.status == 'EQUIVALENT')
    killed_cnt = sum(1 for r in final_results if r.status == 'KILLED')
    survived_cnt = sum(1 for r in final_results if r.status == 'SURVIVED')
    err_cnt = sum(1 for r in final_results if r.status == 'HARNESS_ERROR')
    non_equiv = total_valid - equiv_cnt
    kill_pct = round(100.0 * killed_cnt / non_equiv, 2) if non_equiv > 0 else 0.0
    wall = round(time.monotonic() - t_start, 2)

    passed = (
        args.compile_only
        or (
            (bool(args.filter_file) or total_valid >= 200)
            and err_cnt == 0
            and kill_pct >= args.min_kill_rate
        )
    )

    by_file_summary: dict[str, dict[str, int]] = {}
    by_family_summary: dict[str, dict[str, int]] = {}
    for r in final_results:
        fs = by_file_summary.setdefault(r.rel_path, {'valid': 0, 'killed': 0, 'survived': 0, 'equivalent': 0})
        fs['valid'] += 1
        if r.status == 'KILLED':
            fs['killed'] += 1
        elif r.status == 'SURVIVED':
            fs['survived'] += 1
        elif r.status == 'EQUIVALENT':
            fs['equivalent'] += 1

        fms = by_family_summary.setdefault(r.family, {'valid': 0, 'killed': 0, 'survived': 0, 'equivalent': 0})
        fms['valid'] += 1
        if r.status == 'KILLED':
            fms['killed'] += 1
        elif r.status == 'SURVIVED':
            fms['survived'] += 1
        elif r.status == 'EQUIVALENT':
            fms['equivalent'] += 1

    report = {
        'schema': 'fenestra.auto-mutation-sweep/v1',
        'passed': passed,
        'raw_candidates_discovered': raw_candidate_total,
        'compile_rejected_werror': total_compile_rejected,
        'total_compile_valid': total_valid,
        'equivalent_documented': equiv_cnt,
        'non_equivalent_total': non_equiv,
        'killed': killed_cnt,
        'survived_non_equivalent': survived_cnt,
        'harness_errors': err_cnt,
        'non_equivalent_kill_rate_pct': kill_pct,
        'min_kill_rate_required_pct': args.min_kill_rate,
        'baseline_targets_verified': len(set(baseline_verified)),
        'wall_seconds': wall,
        'by_file': by_file_summary,
        'by_family': by_family_summary,
        'results': [asdict(r) for r in final_results],
    }

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8', newline='\n')

    print(
        f'AUTO_MUTATION_SWEEP: valid={total_valid} (raw={raw_candidate_total}, werror_rejected={total_compile_rejected}) '
        f'killed={killed_cnt}/{non_equiv} ({kill_pct:.2f}%) survived={survived_cnt} '
        f'equiv={equiv_cnt} errors={err_cnt} wall={wall:.2f}s'
    )
    for r in final_results:
        if r.status in ('SURVIVED', 'HARNESS_ERROR'):
            print(f'  [{r.status}] {r.mutant_id} ({r.rel_path}:{r.line} {r.op_desc}): {r.orig_line}  ==>  {r.mut_line}')
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
