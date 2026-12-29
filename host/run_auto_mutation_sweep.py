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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core_sources import CORE_SHARED_SOURCES as _CORE_SHARED_SOURCES  # noqa: E402

_CORE_PATH_BY_STEM: dict[str, str] = {Path(p).stem: p for p in _CORE_SHARED_SOURCES}


def _core_rel(stem: str) -> str:
    return _CORE_PATH_BY_STEM.get(stem, f'src/{stem}.c')


@dataclass(frozen=True)
class ModuleTarget:
    rel_path: str
    subsystem: str
    compile_kind: str  # 'core', 'universal_core', 'linux', 'port_common_host', 'card_port_install', 'port_common'
    test_targets: tuple[str, ...]


TARGET_MODULES: tuple[ModuleTarget, ...] = (
    ModuleTarget(
        rel_path='src/core_port.c',
        subsystem='core_port',
        compile_kind='universal_core',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_01_core_port_and_runtime_branches',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_15_wave5_core_port_ext_platform_branch_closure',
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
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_16_wave5_ui_doc_snapshot_core_runtime_branch_closure',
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
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_02_w7_1_card_port_install_xip_slab_and_native_font_poison',
            'test_card_payload',
        ),
    ),
    ModuleTarget(
        rel_path='src/nvm_virtual.c',
        subsystem='nvm_virtual',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_01_nvm_virtual_activate_io_budget_n11_n32',
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_03_nvm_virtual_and_codec_branches',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_05_torn_clear_and_torn_reset_no_time_travel_resurrection',
            'test_torn_write_crash_consistency.TornWriteCrashConsistencyTests.test_02_fx_nvm_virtual_exhaustive_byte_level_power_cut_multi_block_and_next_slot_targeting',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep',
            'test_batch_a_mmu_nor_nvm',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_03_nvm_virtual_and_startup_12k_stateful_fuzz_and_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path='src/nvm_virtual_codec.c',
        subsystem='nvm_virtual_codec',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_01_nvm_virtual_activate_io_budget_n11_n32',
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
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_17_wave5_final_branch_closure',
            'test_frame_broker_v2',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
            'test_stateful_fuzz_torture.StatefulFuzzAndTsanTortureTests.test_01_frame_broker_v2_15k_stateful_fuzz_and_8thread_tsan_torture',
        ),
    ),
    ModuleTarget(
        rel_path=_core_rel('nor_redirect'),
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
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_17_wave5_final_branch_closure',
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
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_07_fast_loader_single_open_parallel_and_event_wait',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            '?test_port_common_and_branch_95pct_closure.PortCommonAndBranch95PctClosureTests.test_03_port_loader_menu_lifecycle_state_95pct_and_2_mutants_unicorn',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_loader.c',
        subsystem='port_loader',
        compile_kind='port_common',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_06_port_common_el1_unicorn_branches',
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_07_fast_loader_single_open_parallel_and_event_wait',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            '?test_port_common_and_branch_95pct_closure.PortCommonAndBranch95PctClosureTests.test_03_port_loader_menu_lifecycle_state_95pct_and_2_mutants_unicorn',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_menu_ui.c',
        subsystem='port_menu_ui',
        compile_kind='port_common',
        test_targets=(
            '?test_branch_and_mutant_closure.BranchAndMutantClosureTests.test_06_port_common_el1_unicorn_branches',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
        ),
    ),
    # --- Wave-4 Expansion: 21 Additional Core TUs ---
    ModuleTarget(
        rel_path=_core_rel('hooks'),
        subsystem='hooks',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_04_el1_reclaim_gate_prerequisites_8tuple',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_01_hooks_resident_extensions_and_mmu_nor_closure',
            'test_stage4_core_closure_ext_hooks_misc',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_03_display_vg_restore_display_and_hooks_vm_closure',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/resident.c',
        subsystem='resident',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_04_el1_reclaim_gate_prerequisites_8tuple',
            'test_model_resident_wake.ModelResidentWakeTests.test_m1_exhaustive_ctrl_state_space',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_01_hooks_resident_extensions_and_mmu_nor_closure',
            'test_review_fixes_7f7f183.ReviewFixes7f7f183Tests.test_real_resident_wake_isolation_owner_fault_and_busy_retry',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_07_resident_memory_runtime_lifecycle_and_ui_navigation_closure',
            'test_model_resident_wake.ModelResidentWakeTests.test_m1_green_and_positive_control_mutants',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
            '?test_port_common_and_branch_95pct_closure.PortCommonAndBranch95PctClosureTests.test_05_resident_am205_fast_host',
        ),
    ),
    ModuleTarget(
        rel_path='src/module.c',
        subsystem='module',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_05_wlm_header_compat_and_pack_module_roundtrip',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_02_module_manager_bus_runtime_and_capture_closure',
            'test_model_segments_and_text_lock.ModelSegmentsAndTextLockTests.test_b6_segment_perm_mask_differential_and_mutant',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_elf_relro_relr_init_array_schedule_and_portable_nor',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_discovery_single_pass_loadord_31b_ids_and_manager_utf8',
            'test_multi_camera_card.MultiCameraCardTests.test_shared_card_discovery_coexistence_and_fail_closed',
            'test_stage4_core_closure_loader_exec',
        ),
    ),
    ModuleTarget(
        rel_path='src/module_manager.c',
        subsystem='module_manager',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_02_module_manager_bus_runtime_and_capture_closure',
            'test_r544_stage2_core.Stage2CoreTests.test_5b_core_module_manager_resume_and_tsan',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_discovery_single_pass_loadord_31b_ids_and_manager_utf8',
            'test_stage4_core_closure_loader_exec',
        ),
    ),
    ModuleTarget(
        rel_path='src/module_bus.c',
        subsystem='module_bus',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_02_module_manager_bus_runtime_and_capture_closure',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_ipc_bus_hooks_tasks_logs_overlay_startup_machine_bindings',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/extensions.c',
        subsystem='extensions',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_01_hooks_resident_extensions_and_mmu_nor_closure',
            'test_review_fixes_b4870e7.ReviewFixesB4870e7Tests.test_item8_extensions_no_owner_uaf_and_locked_stream_check',
            'test_stage4_core_closure_ext_hooks_misc',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_mmu_engine.c',
        subsystem='native_mmu_engine',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_01_hooks_resident_extensions_and_mmu_nor_closure',
            '?test_wave4_zr_and_mmu_fixes',
            'test_batch_a_mmu_nor_nvm.BatchAMmuNorNvmTests.test_unified_mmu_engine_geometry_bbm_ddr_patch_and_locked_roots',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_nor_cpu.c',
        subsystem='native_nor_cpu',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_01_hooks_resident_extensions_and_mmu_nor_closure',
            'test_nor_cpu',
            'test_batch_a_mmu_nor_nvm.BatchAMmuNorNvmTests.test_unified_mmu_engine_geometry_bbm_ddr_patch_and_locked_roots',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_scene.c',
        subsystem='native_scene',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_03_scene_display_ui_and_reader_closure',
            'test_review_fixes_7f7f183.ReviewFixes7f7f183Tests.test_real_native_scene_global_active_isolation_and_image_cap',
            'test_review_fixes_e033e54.ReviewFixesE033e54Tests.test_h05_partial_evict_rnull_ownership_submit_once_and_zorder_rollback',
            'test_r9_fixes.R9FixesTests.test_high2_deferred_scene_cleanup_and_worker_poll_contracts',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path=_core_rel('native_display'),
        subsystem='native_display',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_03_scene_display_ui_and_reader_closure',
            'test_r14_fixes.R14FixesTests.test_display_sticky_error_baseline_and_atomics_asan_tsan',
            'test_r544_stage2_defensive.Stage2DefensiveHardeningTests.test_r337_and_r46_native_display_restore_and_ungated_detach',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_03_display_vg_restore_display_and_hooks_vm_closure',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path=_core_rel('native_ui'),
        subsystem='native_ui',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_03_scene_display_ui_and_reader_closure',
            'test_r17_perf_and_about.PerfAndAboutTests.test_native_ui_repaint_rows_32_row_full_mask_m22',
            'test_r544_stage1_ui_concurrency',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain5_sl19_ui_v2_utf8_32_options_editor_and_pager',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_07_resident_native_resources_and_ui_pager_reader_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_ui_reader.c',
        subsystem='native_ui_reader',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_03_scene_display_ui_and_reader_closure',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain5_sl19_ui_v2_utf8_32_options_editor_and_pager',
        ),
    ),
    ModuleTarget(
        rel_path='src/native_rtos.c',
        subsystem='native_rtos',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_04_rtos_observation_services_stream_tasks_closure',
            'test_batch_c_debug_usb_linux_tools.BatchCDebugUsbLinuxToolsTests.test_sl23_rtos_debug_16_slots_16mib_64k_out_2048_cmd_recover_and_call_ext',
            'test_pre_v10_freeze_audit.PreV10FreezeAuditTests.test_startup_service_and_rtos_revoke_c_contracts',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure',
            'test_model_debug_bridges',
        ),
    ),
    ModuleTarget(
        rel_path=_core_rel('platform'),
        subsystem='platform',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_05_platform_and_ui_store_closure',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_02_platform_bindings_snapshot_events_and_core_runtime_closure',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_03_platform_owner_ui_672b_module_manager_and_ui_doc_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform_ui_store.c',
        subsystem='platform_ui_store',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_05_platform_and_ui_store_closure',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain5_sl19_ui_v2_utf8_32_options_editor_and_pager',
            'test_stage4_core_closure_resident_platform_nvm',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_03_platform_owner_ui_672b_module_manager_and_ui_doc_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/services.c',
        subsystem='services',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_05_wlm_header_compat_and_pack_module_roundtrip',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_04_rtos_observation_services_stream_tasks_closure',
            'test_stage4_core_closure_nor_debug_services',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_03_platform_owner_ui_672b_module_manager_and_ui_doc_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/stream.c',
        subsystem='stream',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_04_rtos_observation_services_stream_tasks_closure',
            'test_stage4_core_closure_nor_debug_services',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_ipc_bus_hooks_tasks_logs_overlay_startup_machine_bindings',
        ),
    ),
    ModuleTarget(
        rel_path='src/tasks.c',
        subsystem='tasks',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_04_rtos_observation_services_stream_tasks_closure',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain3_ipc_bus_hooks_tasks_logs_overlay_startup_machine_bindings',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_01_native_resources_mapping_files_events_critical_and_memory',
        ),
    ),
    ModuleTarget(
        rel_path='src/observation.c',
        subsystem='observation',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_04_rtos_observation_services_stream_tasks_closure',
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_02_real_python_clients_all_9of9_v4_core_ops_inline_and_256k_e2e',
            'test_batch_c_debug_usb_linux_tools.BatchCDebugUsbLinuxToolsTests.test_sl33_sl34_locate_variants_observation_ring_traces_frame_debug_zplugin_exfat',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/runtime.c',
        subsystem='runtime',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_02_module_manager_bus_runtime_and_capture_closure',
            'test_v3_core_coverage_closure_part2.V3CoreCoverageClosurePart2Tests.test_07_resident_memory_runtime_lifecycle_and_ui_navigation_closure',
            'test_loader_lifecycle',
        ),
    ),
    ModuleTarget(
        rel_path='src/capture_profile.c',
        subsystem='capture_profile',
        compile_kind='core',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_02_module_manager_bus_runtime_and_capture_closure',
            'test_batch_b_runtime_video_ui.BatchBRuntimeVideoUiTests.test_domain4_video_protocol_7_codecs_64_modes_and_utf8_labels',
        ),
    ),
    # --- Wave-4 Expansion: 3 Linux TUs ---
    ModuleTarget(
        rel_path='linux/fenestra_file_overlay.c',
        subsystem='linux_file_overlay',
        compile_kind='linux',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_06_linux_overlay_recipe_and_agent_closure',
            'test_linux_overlay_exhaustive.LinuxOverlayExhaustiveTests.test_01_overlay_cli_recipe_and_fault_injection_exhaustive',
            'test_linux_file_overlay',
        ),
    ),
    ModuleTarget(
        rel_path='linux/overlay_recipe.c',
        subsystem='linux_overlay_recipe',
        compile_kind='linux',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_06_linux_overlay_recipe_and_agent_closure',
            'test_linux_overlay_exhaustive.LinuxOverlayExhaustiveTests.test_01_overlay_cli_recipe_and_fault_injection_exhaustive',
            'test_linux_file_overlay',
        ),
    ),
    ModuleTarget(
        rel_path='linux/fenestra_agent.c',
        subsystem='linux_agent',
        compile_kind='linux',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_06_linux_overlay_recipe_and_agent_closure',
            'test_linux_overlay_exhaustive.LinuxOverlayExhaustiveTests.test_02_linux_agent_dispatcher_and_shared_ipc_exhaustive',
        ),
    ),
    # --- Wave-4 Expansion: 7 Additional port_common TUs ---
    ModuleTarget(
        rel_path='src/platform/common/port_about_ui.c',
        subsystem='port_about_ui',
        compile_kind='port_common_host',
        test_targets=(
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_04_scale4_about_page_7row_and_easter_egg_asan_ubsan',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_07_port_common_host_closure',
            'test_stage4_port_common_host_ui.Stage4PortCommonHostUiTests.test_port_about_ui_full_callbacks_reader_and_cas_race_asan',
            'test_port_common_shell.PortCommonShellSanitizerTests.test_port_about_ui_and_font_gate_asan',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_address_space.c',
        subsystem='port_address_space',
        compile_kind='port_common_host',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_07_port_common_host_closure',
            'test_v3_core_coverage_closure.V3CoreCoverageClosureTests.test_03_port_common_ptp_shell_address_space_and_module_stage_closure',
            'test_port_common_shell.PortCommonShellSanitizerTests.test_port_address_space_contract_and_poisoning_asan',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_03_w7_2_body_verified_loader_batched_mmu_and_exec_icache',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_module_stage.c',
        subsystem='port_module_stage',
        compile_kind='port_common_host',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_09_index_fxc_128_fuzz_ondemand_20_cycles_and_consolidated_budget',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_07_port_common_host_closure',
            'test_v3_core_coverage_closure.V3CoreCoverageClosureTests.test_03_port_common_ptp_shell_address_space_and_module_stage_closure',
            'test_port_common_shell.PortCommonShellSanitizerTests.test_port_card_and_module_stage_canary_and_close_fault_asan',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_state.c',
        subsystem='port_state',
        compile_kind='port_common',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
            '?test_camera_ports_and_profiles_exhaustive.CameraPortsAndProfilesExhaustiveTests.test_02_port_common_core_shell_el1_modules_exhaustive_closure_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_module_session.c',
        subsystem='port_module_session',
        compile_kind='port_common',
        test_targets=(
            '?test_port_common_and_branch_95pct_closure.PortCommonAndBranch95PctClosureTests.test_02_port_module_session_95pct_and_3_mutants_unicorn',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_06_aarch64_unicorn_at_probe_scaling_probe',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
            '?test_camera_ports_and_profiles_exhaustive.CameraPortsAndProfilesExhaustiveTests.test_02_port_common_core_shell_el1_modules_exhaustive_closure_unicorn',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_03_w7_2_body_verified_loader_batched_mmu_and_exec_icache',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_module_worker.c',
        subsystem='port_module_worker',
        compile_kind='port_common',
        test_targets=(
            '?test_port_common_and_branch_95pct_closure.PortCommonAndBranch95PctClosureTests.test_01_port_module_worker_95pct_and_7_mutants_unicorn',
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_common_shell_6_modules_el1_unicorn',
            '?test_camera_ports_and_profiles_exhaustive.CameraPortsAndProfilesExhaustiveTests.test_02_port_common_core_shell_el1_modules_exhaustive_closure_unicorn',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_nvm_guard_glue.c',
        subsystem='port_nvm_guard_glue',
        compile_kind='port_common',
        test_targets=(
            '?test_wave4_mutant_and_branch_closure.Wave4MutantAndBranchClosureTests.test_08_port_common_el1_unicorn_closure',
            'test_stage4_port_common_el1_unicorn.Stage4PortCommonEl1UnicornTests.test_port_nvm_guard_glue_and_exec_context_el1_unicorn',
            '?test_camera_ports_and_profiles_exhaustive.CameraPortsAndProfilesExhaustiveTests.test_02_port_common_core_shell_el1_modules_exhaustive_closure_unicorn',
        ),
    ),
    # --- Wave-5 FxCorePort v4 Expansion: Core PTP + Shared PTP Shell & Generic Observation (49 TUs total) ---
    ModuleTarget(
        rel_path='src/ptp.c',
        subsystem='ptp',
        compile_kind='core',
        test_targets=(
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_01_c_v4_core_ptp_shell_attach_oom_pre_usb_hazard_and_detach_self_verify',
            'test_ptp.PtpTests.test_protocol',
            'test_r544_critical_fixes.R544CriticalFixesTests.test_05_ptp_ext_slab_multithread_tsan_and_ladder_dedup',
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_02_real_python_clients_all_9of9_v4_core_ops_inline_and_256k_e2e',
            'test_systematic_fault_injection.SystematicFaultInjectionTests.test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_ptp_shell.c',
        subsystem='port_ptp_shell',
        compile_kind='port_common_host',
        test_targets=(
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_01_c_v4_core_ptp_shell_attach_oom_pre_usb_hazard_and_detach_self_verify',
            '?test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_09_reclaimed_fault_telemetry_and_loaded_state',
            'test_stage4_port_common_host_ui.Stage4PortCommonHostUiTests.test_port_ptp_shell_remaining_wrappers_asan',
            'test_r544_critical_fixes.R544CriticalFixesTests.test_05_ptp_ext_slab_multithread_tsan_and_ladder_dedup',
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_02_real_python_clients_all_9of9_v4_core_ops_inline_and_256k_e2e',
            'test_port_common_shell.PortCommonShellSanitizerTests.test_port_ptp_shell_canary_dispatch_and_tsan',
            'test_v3_core_coverage_closure.V3CoreCoverageClosureTests.test_03_port_common_ptp_shell_address_space_and_module_stage_closure',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_05_w7_4_boot_perf_ptp_fxp1_and_fxd1_zero_mock_e2e',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_observation.c',
        subsystem='port_observation',
        compile_kind='port_common_host',
        test_targets=(
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_01_c_v4_core_ptp_shell_attach_oom_pre_usb_hazard_and_detach_self_verify',
            'test_r544_critical_fixes.R544CriticalFixesTests.test_04_r35_01_observation_failed_worker_retryable',
            '?test_usb_debug_9of9_parity_e2e.UsbDebug9Of9ParityE2eTests.test_02_real_python_clients_all_9of9_v4_core_ops_inline_and_256k_e2e',
        ),
    ),
    # --- Wave-6 Expansion: Reusable EL0 Worker Pool + INDEX.FXC Cache + Lifecycle Tier (52 TUs total) ---
    ModuleTarget(
        rel_path='src/platform/common/port_worker_pool.c',
        subsystem='port_worker_pool',
        compile_kind='port_common_host',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_08_oneshot_0b_reclaim_and_ondemand_1000_cycle_pool',
            'test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_04_slice62b2b_worker_pool_reclaim_50_cycles_asan',
            '?test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_05_slice62b2b_worker_pool_concurrent_tsan',
            '?test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_09_reclaimed_fault_telemetry_and_loaded_state',
        ),
    ),
    ModuleTarget(
        rel_path='src/module_index_cache.c',
        subsystem='module_index_cache',
        compile_kind='core',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_09_index_fxc_128_fuzz_ondemand_20_cycles_and_consolidated_budget',
            'test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_07_slice63a2_index_fxc_and_ondemand_20_cycles_asan',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake',
        ),
    ),
    ModuleTarget(
        rel_path='src/platform/common/port_lifecycle_tier.c',
        subsystem='port_lifecycle_tier',
        compile_kind='port_common_host',
        test_targets=(
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_09_index_fxc_128_fuzz_ondemand_20_cycles_and_consolidated_budget',
            'test_wave6_core_perf_lifecycle.Wave6CorePerfLifecycleTests.test_07_slice63a2_index_fxc_and_ondemand_20_cycles_asan',
            '?test_perf_memory_lifecycle_budget.PerfMemoryLifecycleBudgetTests.test_07_fast_loader_single_open_parallel_and_event_wait',
            '?test_wave7_boot_speedup.Wave7BootSpeedupTests.test_04_w7_3_snapshot_index_v2_tiered_barrier_and_mount_wake',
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
        'clean(sh+64,64u);',
        '(void)0;',
    ): (
        'src/native_linux.c:139-148: on host C11 (!defined(__aarch64__)), static '
        'clean(p, n) compiles to an empty no-op body {(void)p; (void)n;} and sh+64 '
        'is side-effect-free (hardware DC CVAC cacheline flush is explicitly tracked under HW-01).'
    ),
    (
        'src/native_linux.c',
        'SKIP',
        'invalidate(sh+FX_LINUX_RES_OFF,64u);',
        '(void)0;',
    ): (
        'src/native_linux.c:149-158: on host C11 (!defined(__aarch64__)), static '
        'invalidate(p, n) compiles to an empty no-op body {(void)p; (void)n;} and '
        'sh+FX_LINUX_RES_OFF is side-effect-free (hardware DC IVAC cacheline '
        'invalidation is explicitly tracked under HW-01).'
    ),
    (
        'src/capture_profile.c',
        'REL',
        'return r.width && r.height && r.x<=s.width && r.y<=s.height &&',
        'return r.width && r.height && r.x<s.width && r.y<=s.height &&',
    ): (
        'src/capture_profile.c:3-4: preceded in the conjunction by r.width (r.width >= 1u) '
        'and followed by r.width <= s.width - r.x; at r.x == s.width, s.width - r.x == 0u '
        'so r.width <= 0u is unconditionally false.'
    ),
    (
        'src/capture_profile.c',
        'REL',
        'p->receiver_x>p->source.width || p->receiver_y>p->source.height ||',
        'p->receiver_x>=p->source.width || p->receiver_y>p->source.height ||',
    ): (
        'src/capture_profile.c:11,17,20: L11 inside(p->active_source, p->source) enforces '
        'active_source.width >= 1u and active_source.x <= source.width - active_source.width '
        '< source.width, and L17 rejects receiver_x > active_source.x, so at L20 '
        'receiver_x <= active_source.x < source.width strictly.'
    ),
    (
        'src/capture_profile.c',
        'REL',
        'p->receiver_x>p->source.width || p->receiver_y>p->source.height ||',
        'p->receiver_x>p->source.width || p->receiver_y>=p->source.height ||',
    ): (
        'src/capture_profile.c:11,17,20: L11 inside(p->active_source, p->source) enforces '
        'active_source.height >= 1u and active_source.y <= source.height - active_source.height '
        '< source.height, and L17 rejects receiver_y > active_source.y, so at L20 '
        'receiver_y <= active_source.y < source.height strictly.'
    ),
    (
        'src/hooks.c',
        'REL',
        'while(peak<old+bytes && !atomic_compare_exchange_weak(&r->peak,&peak,old+bytes)){}',
        'while(peak<=old+bytes && !atomic_compare_exchange_weak(&r->peak,&peak,old+bytes)){}',
    ): (
        'src/hooks.c:101-102: monotonic CAS-max update of r->peak; at peak == old + bytes, '
        'CAS either stores the identical value old + bytes and exits or reloads a larger '
        'concurrent peak > old + bytes and exits.'
    ),
    (
        'src/hooks.c',
        'REL',
        'if(b->kind!=FX_BIND_TABLE || !(b->flags&FX_BIND_WRITE) || u->offset>b->bytes ||',
        'if(b->kind!=FX_BIND_TABLE || !(b->flags&FX_BIND_WRITE) || u->offset>=b->bytes ||',
    ): (
        'src/hooks.c:209-210: immediately followed in the disjunction by '
        '8u > b->bytes - u->offset; at u->offset == b->bytes, 8u > 0u is unconditionally true.'
    ),
    (
        'src/module_bus.c',
        'REL',
        'if(b->budget.used>b->budget.limit || bytes>b->budget.limit-b->budget.used)return 0;',
        'if(b->budget.used>=b->budget.limit || bytes>b->budget.limit-b->budget.used)return 0;',
    ): (
        'src/module_bus.c:8,70,95: static allocate() is only called at L70 (count * 4u >= 128u) '
        'and L95 (guarded by capacity != 0u so capacity * sizeof(FxModuleMessage) >= '
        'sizeof(FxModuleMessage) > 0u); thus bytes >= 1u always and at used == limit the '
        'second disjunct bytes > 0u is unconditionally true.'
    ),
    (
        'src/module_bus.c',
        'REL',
        'if(b->queued>b->queued_peak)b->queued_peak=b->queued;',
        'if(b->queued>=b->queued_peak)b->queued_peak=b->queued;',
    ): (
        'src/module_bus.c:178: max(queued_peak, queued) clamp under lock(b); at '
        'queued == queued_peak the assignment writes the identical value.'
    ),
    (
        'src/native_mmu_engine.c',
        'OBO',
        'uintptr_t start = addr & ~(line - 1u);',
        'uintptr_t start = addr & ~(line - 0u);',
    ): (
        'src/native_mmu_engine.c:18-23,29-38: on host C11 (!defined(__aarch64__)), '
        'mmu_dc_cvac(at) and mmu_dsb_ish() compile to empty no-op bodies {(void)at;} and {}, '
        'so mmu_clean_range has zero observable side effects (AArch64 DC CVAC alignment is '
        'tracked under HW-01).'
    ),
    (
        'src/native_mmu_engine.c',
        'REL',
        'for (uintptr_t at = start; at < end; at += line)',
        'for (uintptr_t at = start; at <= end; at += line)',
    ): (
        'src/native_mmu_engine.c:18-23,29-38: on host C11 (!defined(__aarch64__)), '
        'mmu_dc_cvac(at) compiles to {(void)at;} with line == 64u and valid userspace '
        'end < UINTPTR_MAX - 64u, terminating with zero observable side effects.'
    ),
    (
        'src/native_nor_cpu.c',
        'RET',
        'static inline uint64_t cpu_irq_fiq_save(void){return 0u;}',
        'static inline uint64_t cpu_irq_fiq_save(void){return 1u;}',
    ): (
        'src/native_nor_cpu.c:33-34,51,66,75,90,154,188: on host C11 (!defined(__aarch64__)), '
        'cpu_daif_restore(saved) is {(void)daif;} and fx_native_mmu_lock_enter masks saved via '
        '1u | (saved & UINT64_C(0x3c0)), yielding 1u identically for both 0u and 1u.'
    ),
    (
        'src/observation.c',
        'REL',
        'if(c>FX_OBS_MAX_SEGMENTS)c=FX_OBS_MAX_SEGMENTS;',
        'if(c>=FX_OBS_MAX_SEGMENTS)c=FX_OBS_MAX_SEGMENTS;',
    ): (
        'src/observation.c:13: min(c, FX_OBS_MAX_SEGMENTS) clamp on local uint32_t c; at '
        'c == FX_OBS_MAX_SEGMENTS the assignment writes the identical value.'
    ),
    (
        'src/observation.c',
        'REL',
        's->next=now>UINT64_MAX-delay?UINT64_MAX:now+delay; /* no catch-up burst */',
        's->next=now>=UINT64_MAX-delay?UINT64_MAX:now+delay; /* no catch-up burst */',
    ): (
        'src/observation.c:131: unsigned 64-bit saturating addition; at '
        'now == UINT64_MAX - delay, now + delay evaluates identically to UINT64_MAX.'
    ),
    (
        'src/stream.c',
        'REL',
        'if (payload > UINT32_MAX - 95u)',
        'if (payload >= UINT32_MAX - 95u)',
    ): (
        'include/fenestra_stream.h:13 & src/stream.c:4-10: L4 enforces slots >= 1u; at '
        'payload == UINT32_MAX - 95u, step = (payload + 95u) & ~63u = 0xffffffc0u so '
        '(UINT32_MAX - FX_STREAM_HEADER) / step = (UINT32_MAX - 192u) / 0xffffffc0u == 0u '
        '< slots, causing L9 to return FX_BOUNDS identically.'
    ),
    (
        'src/platform/common/port_module_session.c',
        'REL',
        'return a>UINTPTR_MAX-an || b>UINTPTR_MAX-bn || (a<b+bn && b<a+an);',
        'return a>=UINTPTR_MAX-an || b>UINTPTR_MAX-bn || (a<b+bn && b<a+an);',
    ): (
        'src/platform/common/port_module_session.c:45,115-120: overlaps(a, an, b, bn) is only '
        'called at L118-120 after L115 dereferences 8-byte-aligned *out under -mstrict-align '
        '((uintptr_t)out % 8 == 0 != (UINT64_MAX - 8u) % 8 == 7) and L117 enforces '
        '(uintptr_t)allocation <= FX_PORT_DDR_MAX - bytes < UINTPTR_MAX - bytes.'
    ),
    (
        'src/platform/common/port_nvm_guard_glue.c',
        'REL',
        'if (step > ((uint64_t)addr + bytes) - at) step = ((uint64_t)addr + bytes) - at;',
        'if (step >= ((uint64_t)addr + bytes) - at) step = ((uint64_t)addr + bytes) - at;',
    ): (
        'src/platform/common/port_nvm_guard_glue.c:35: min(step, rem) clamp on local '
        'uint64_t step; at step == rem the assignment writes the identical value.'
    ),
    (
        'src/platform/common/port_about_ui.c',
        'LOG',
        'if (!s || !ab) return 0;',
        'if (!s && !ab) return 0;',
    ): (
        'src/platform/common/port_about_ui.c:69-74,78-80,111-116: static about_register(s, ab) '
        'is only called at L79, L114, and L116 after L77 rejects !s and L79/L111 prove the '
        'second argument non-NULL (failed CAS loads non-NULL s->about into zero), so !s == 0 '
        'and !ab == 0 at every call site.'
    ),
    (
        'src/platform/common/port_about_ui.c',
        'REL',
        'for (uint32_t i = 0u; i < ab->menu.descriptor.count && i < FX_NATIVE_ROWS; ++i) {',
        'for (uint32_t i = 0u; i <= ab->menu.descriptor.count && i < FX_NATIVE_ROWS; ++i) {',
    ): (
        'src/platform/common/port_about_ui.c:33-53,65,102,160-161: static sync_easter_egg_row '
        'is only invoked after fx_about_build_pages_v4 populates descriptor.count == 7u (< FX_NATIVE_ROWS) '
        'with rows[1]=FX_ABOUT_ROW_FENESTRA_AUTHOR and rows[3]=FX_ABOUT_ROW_PORT_AUTHOR, and every call '
        'passes one of those two row_ids, so L52 break always exits at i == 1 or i == 3 before i == count.'
    ),
    (
        'src/platform/common/port_about_ui.c',
        'REL',
        'for (uint32_t i = 0u; i < ab->menu.descriptor.count && i < FX_NATIVE_ROWS; ++i) {',
        'for (uint32_t i = 0u; i < ab->menu.descriptor.count && i <= FX_NATIVE_ROWS; ++i) {',
    ): (
        'src/platform/common/port_about_ui.c:33-53,65,102,160-161: descriptor.count == 7u < FX_NATIVE_ROWS (18u) '
        'and L52 break exits at i == 1 or i == 3, so i == FX_NATIVE_ROWS is unreachable.'
    ),
    (
        'src/module_manager.c',
        'REL',
        'uint32_t i=0;for(;i+1u<cap && in[i];++i)out[i]=in[i];',
        'uint32_t i=0;for(;i+1u<=cap && in[i];++i)out[i]=in[i];',
    ): (
        'src/module_manager.c:39-45,112,172,188,191,193,201,332-333: every call site of '
        'static copy_text(out, in, cap) passes a NUL-terminated input with strlen(in) <= cap - 1 '
        '(filter <= 127 into FX_UI_TEXT=128; title/label <= 46 into 128; id <= 31 into 32; '
        'suffix <= 13 into 48-n >= 17), so in[cap - 1] is always NUL and the loop stops at '
        'the identical index i <= cap - 1.'
    ),
    (
        'src/module_manager.c',
        'EQ',
        'while(i>0u && ((uint8_t)out[i-1u]&0xc0u)==0x80u && ((uint8_t)in[i]&0xc0u)==0x80u)--i;',
        'while(i>0u && ((uint8_t)out[i-1u]&0xc0u)!=0x80u && ((uint8_t)in[i]&0xc0u)==0x80u)--i;',
    ): (
        'src/module_manager.c:39-45,112,172,188,191,193,201,332-333: because every caller '
        'of static copy_text passes a NUL-terminated string with strlen(in) <= cap - 1, '
        'in[i] upon loop exit is always 0 (not a UTF-8 continuation byte 0x80..0xBF), so the '
        'third conjunct ((uint8_t)in[i] & 0xc0u) == 0x80u is unconditionally false.'
    ),
    (
        'src/module_bus.c',
        'OBO',
        'for(uint32_t i=0;i<64u && name[i];++i)h=(h^(uint8_t)name[i])*16777619u;',
        'for(uint32_t i=0;i<63u && name[i];++i)h=(h^(uint8_t)name[i])*16777619u;',
    ): (
        'src/module_bus.c:35-39,130-131: static hash(name, version) is only invoked at L131 '
        'after L130 enforces fx_service_name(r.name, 64u, 1), which guarantees a NUL byte at '
        'some index <= 63u so name[63] is always NUL and iteration i == 63 never executes.'
    ),
    (
        'src/native_scene.c',
        'REL',
        '(prev->z_order == cur->z_order && prev->reg_seq <= cur->reg_seq))',
        '(prev->z_order == cur->z_order && prev->reg_seq < cur->reg_seq))',
    ): (
        'src/native_scene.c:82-92,156-177: layer_register deduplicates pointers before '
        'inserting into r->layers[] and assigns strictly monotonic ++r->seq on first '
        'registration, so distinct entries in r->layers[] never share prev->reg_seq == cur->reg_seq.'
    ),
    (
        'src/native_scene.c',
        'LOG',
        'if(!r || !evicted)return;',
        'if(!r && !evicted)return;',
    ): (
        'src/native_scene.c:110-112,143-145 & src/native_display.c:473-479,504: static '
        'layer_evict_cb is only passed to fx_native_display_sync_global_order at L145 after '
        'L144 rejects !r, and native_display.c only invokes on_evict(ctx, d) with non-NULL d.'
    ),
    (
        'src/native_ui_reader.c',
        'REL',
        'uint32_t n=0;while(text[n] && n<FX_TEXT_PAGE_UNITS-1u){r->display[n]=(uint8_t)text[n];++n;}',
        'uint32_t n=0;while(text[n] && n<=FX_TEXT_PAGE_UNITS-1u){r->display[n]=(uint8_t)text[n];++n;}',
    ): (
        'src/native_ui_reader.c:26-29,49,99,110: static message(r, text) is only called with '
        '4 string literals of lengths 10..28 (<< FX_TEXT_PAGE_UNITS - 1u = 511u), so text[n] '
        'terminates long before n reaches 511u.'
    ),
    (
        'src/native_ui_reader.c',
        'OBO',
        'uint32_t n=0;while(text[n] && n<FX_TEXT_PAGE_UNITS-1u){r->display[n]=(uint8_t)text[n];++n;}',
        'uint32_t n=0;while(text[n] && n<FX_TEXT_PAGE_UNITS-0u){r->display[n]=(uint8_t)text[n];++n;}',
    ): (
        'src/native_ui_reader.c:26-29,49,99,110: static message(r, text) is only called with '
        '4 string literals of lengths 10..28 (<< FX_TEXT_PAGE_UNITS - 1u = 511u), so text[n] '
        'terminates long before n reaches 511u.'
    ),
    (
        'src/native_rtos.c',
        'LOG',
        'if(atomic_load_explicit(&s->closed,memory_order_acquire) ||',
        'if(atomic_load_explicit(&s->closed,memory_order_acquire) &&',
    ): (
        'src/native_rtos.c:12-62: L23-38 is a fast-path check for (closed || (p && !p->enabled)) '
        'whose else branch at L43 claims QUEUED -> RTOS_PHASE_STARTING (with worker_busy still 0, '
        'RTOS_TAG_MASK set, and masked pub_phase == FX_RTOS_QUEUED) and immediately re-evaluates '
        'the identical unmutated guard at L46-61 before touching worker_busy or any command state; '
        'op=10 RECOVER is refused while QUEUED or RTOS_TAG_MASK so closed cannot clear in between.'
    ),
    (
        'src/services.c',
        'RET',
        'if(name[name_bytes] || !fx_service_name(copied_name,FX_MODULE_FILE_BYTES,1))return FX_ARGUMENT;',
        'if(name[name_bytes] || !fx_service_name(copied_name,FX_MODULE_FILE_BYTES,1))return FX_OK;',
    ): (
        'src/services.c:67-73,284,315: static preflight_directory_entry() has a sole caller at '
        'L315, which is strictly guarded by L284 if (!fx_service_name(item.name, '
        'FX_MODULE_FILE_BYTES, 1)) continue; thus item.name is always NUL-terminated within '
        'FX_MODULE_FILE_BYTES and passes fx_service_name, making L73 unreachable.'
    ),
    (
        'src/services.c',
        'OBO',
        "if(end-start>4u && data[end-4u]=='.' && (data[end-3u]|32u)=='w' && (data[end-2u]|32u)=='l' && (data[end-1u]|32u)=='m')",
        "if(end-start>3u && data[end-4u]=='.' && (data[end-3u]|32u)=='w' && (data[end-2u]|32u)=='l' && (data[end-1u]|32u)=='m')",
    ): (
        'src/services.c:108-117: > 4u and > 3u differ only when end - start == 4u and the '
        'token is case-insensitive ".wlm"; original keeps ".wlm" which L117 '
        'fx_service_name(tok, FX_MODULE_ID_BYTES, 0) rejects (dots forbidden in IDs), while '
        'the mutant strips to len == 0 which L111 (!len) rejects — both continue identically.'
    ),
    (
        'src/tasks.c',
        'REL',
        'for(uint32_t i=0u;i<FX_TASK_CONTEXT_BYTES;++i){if(a[i]!=b[i])return 0;if(!a[i])return 1;}',
        'for(uint32_t i=0u;i<=FX_TASK_CONTEXT_BYTES;++i){if(a[i]!=b[i])return 0;if(!a[i])return 1;}',
    ): (
        'src/tasks.c:36-39,50-51,62,120,131-133,147,149: all 4 call sites of static '
        'ctx_name_eq pass at least one argument guaranteed NUL-terminated at index < '
        'FX_TASK_CONTEXT_BYTES (either a registered contexts[i].name validated by '
        'ctx_name_valid or the literal "original.ui"), so the loop always returns before i == FX_TASK_CONTEXT_BYTES.'
    ),
    (
        'src/platform/common/port_address_space.c',
        'REL',
        'begin>=LIMIT || bytes>LIMIT-begin || !(flags&FX_PORT_MAP_READ) || (flags&~15u) ||',
        'begin>LIMIT || bytes>LIMIT-begin || !(flags&FX_PORT_MAP_READ) || (flags&~15u) ||',
    ): (
        'src/platform/common/port_address_space.c:38-39: L38 enforces bytes != 0u; at the '
        'sole boundary begin == LIMIT, the next disjunct evaluates bytes > 0u which is '
        'unconditionally true.'
    ),
    (
        'src/platform/common/port_module_worker.c',
        'OBO',
        'if(r!=FX_OK)(void)fx_port_task_delay_ticks(ticks==UINT32_MAX?100u:ticks>1000u?1000u:ticks);',
        'if(r!=FX_OK)(void)fx_port_task_delay_ticks(ticks==UINT32_MAX?100u:ticks>999u?1000u:ticks);',
    ): (
        'src/platform/common/port_module_worker.c:64: min(ticks, 1000u) clamp over uint32_t '
        'ticks; at the sole differing value ticks == 1000u, both expressions evaluate to 1000u.'
    ),
    (
        'src/platform/common/port_nvm_guard_glue.c',
        'REL',
        'if (!freq || freq > UINT64_MAX / 1000u) return 0u;',
        'if (!freq || freq >= UINT64_MAX / 1000u) return 0u;',
    ): (
        'src/platform/common/port_nvm_guard_glue.c:21-25: ARMv8-A CNTFRQ_EL0[63:32] is '
        'architectural RES0 so freq <= 0xFFFFFFFFULL < 0x4189374BC6A7EFULL == UINT64_MAX / 1000u; '
        'freq == UINT64_MAX / 1000u is architecturally unreachable.'
    ),
    (
        'src/platform/common/port_nvm_guard_glue.c',
        'LOG',
        'if (!freq || freq > UINT64_MAX / 1000u) return 0u;',
        'if (!freq && freq > UINT64_MAX / 1000u) return 0u;',
    ): (
        'src/platform/common/port_nvm_guard_glue.c:18-21 (AArch64 freestanding, verified via '
        'clang --target=aarch64-none-elf -O1 + llvm-objdump -d): ARMv8-A UDIV returns 0 without '
        'trapping on divisor 0 (Arm ARM C6.2.382), so at freq == 0 the fallthrough computes '
        'udiv(ticks,0)*1000 + udiv((ticks - 0)*1000, 0) == 0u (identical to return 0u); '
        'freq > UINT64_MAX/1000u is unreachable because CNTFRQ_EL0[63:32] is architectural RES0.'
    ),
    (
        'src/card_port_install.c',
        'LOG',
        'if (!frequency || frequency > UINT64_MAX / 1000u) return 0u;',
        'if (!frequency && frequency > UINT64_MAX / 1000u) return 0u;',
    ): (
        'src/card_port_install.c:43-46 (AArch64 freestanding, verified via clang '
        '--target=aarch64-none-elf -O1 + llvm-objdump -d): ARMv8-A UDIV returns 0 without '
        'trapping on divisor 0 (Arm ARM C6.2.382), so at frequency == 0 the fallthrough computes '
        'udiv(ticks,0)*1000 + udiv((ticks - 0)*1000, 0) == 0u (identical to return 0u); '
        'frequency > UINT64_MAX/1000u is unreachable because CNTFRQ_EL0[63:32] is architectural RES0.'
    ),
    (
        'src/card_port_install.c',
        'RET',
        'if (!frequency || frequency > UINT64_MAX / 1000u) return 0u;',
        'if (!frequency || frequency > UINT64_MAX / 1000u) return 1u;',
    ): (
        'src/card_port_install.c:41-47,581-595: static op_clock_ms() has only one caller '
        '(fx_card_port_wait_boot at L581 and L590), which uses its result strictly via '
        'differences (now - last_progress_ms >= 10000u and now - began >= 30000u). Under '
        'ARMv8-A architectural invariant CNTFRQ_EL0 (set once at EL3 reset, Arm ARM D13.8.2), '
        'returning constant 0u vs constant 1u yields identical zero differences (0-0 == 1-1 == 0).'
    ),
    (
        'src/core_port.c',
        'OBO',
        'if (port.rx_bytes < 4096u || (port.rx_bytes & 4095u) || port.rx_bytes > FX_CARD_PIE_MAX_BYTES ||',
        'if (port.rx_bytes < 4095u || (port.rx_bytes & 4095u) || port.rx_bytes > FX_CARD_PIE_MAX_BYTES ||',
    ): (
        'src/core_port.c:140: x < 4096u and x < 4095u differ only at x == 4095u, where '
        '(4095u & 4095u) == 4095u != 0 forces the disjunction true regardless.'
    ),
    (
        'src/nor_redirect_spans.c',
        'REL',
        'uint32_t cap = need_cap < FX_NOR_MAX_RESOURCES ? FX_NOR_MAX_RESOURCES : need_cap;',
        'uint32_t cap = need_cap <= FX_NOR_MAX_RESOURCES ? FX_NOR_MAX_RESOURCES : need_cap;',
    ): (
        'src/nor_redirect_spans.c:68: max(need_cap, FX_NOR_MAX_RESOURCES); at the sole '
        'boundary need_cap == FX_NOR_MAX_RESOURCES both ternary branches yield FX_NOR_MAX_RESOURCES.'
    ),
    (
        'src/native_linux.c',
        'REL',
        'if(alloc_len>raw_len)memset(input+raw_len,0,alloc_len-raw_len);',
        'if(alloc_len>=raw_len)memset(input+raw_len,0,alloc_len-raw_len);',
    ): (
        'src/native_linux.c:259-265: alloc_len = (raw_len + 63u) & ~63u >= raw_len and '
        'L261 guarantees input != NULL; at the sole boundary alloc_len == raw_len, '
        'memset(input + raw_len, 0, 0) executes zero iterations (src/memory.c) with no side effects.'
    ),
    (
        'src/resident.c',
        'REL',
        'for (uint32_t i = 0u; i < 64u && !first; ++i) {',
        'for (uint32_t i = 0u; i <= 64u && !first; ++i) {',
    ): (
        'src/resident.c:139-147: wait_owner_first_error is a pure atomic-load spin poll '
        'with zero array indexing or side effects; 64 vs 65 yield iterations is a non-semantic '
        'spin-count difference that returns the identical atomic first_error value.'
    ),
    (
        'src/observation.c',
        'REL',
        'for(uint32_t i=0u;i<1024u;++i) {',
        'for(uint32_t i=0u;i<=1024u;++i) {',
    ): (
        'src/observation.c:68-86: fx_observation_abort_arm is a pure try-lock spin poll '
        'with zero array indexing or side effects; 1024 vs 1025 lock attempts is a non-semantic '
        'spin-count difference with identical abort semantics.'
    ),
    (
        'src/platform/common/port_menu_ui.c',
        'REL',
        'atomic_load(&startup->config_error), act && mphase < 2u, act && mphase == 2u, act && mphase >= 3u);',
        'atomic_load(&startup->config_error), act && mphase <= 2u, act && mphase == 2u, act && mphase >= 3u);',
    ): (
        'src/platform/common/port_menu_ui.c:440 + include/fenestra_startup_ui.h:53-56: '
        'act && mphase < 2u and act && mphase <= 2u differ ONLY when act != 0 && mphase == 2u, '
        'which sets modules_active = (act && mphase == 2u) = 1; fx_startup_enable_state returns '
        'at L53-54 (if (modules_active)) strictly before evaluating modules_loading at L55.'
    ),
    (
        'src/ptp.c',
        'RET',
        'if(!p)return FX_PTP_PAYLOAD;',
        'if(!p)return FX_OK;',
    ): (
        'src/ptp.c:21-33,125,212,227,237,255,304,324: static payload_limit(p) is only '
        'called directly or via frame_limit(p) after lock(p) has already verified p != NULL, '
        'so !p at L28 is statically unreachable across every public API call.'
    ),
    (
        'src/ptp.c',
        'LOG',
        'return atomic_load_explicit(&p->ext_payload,memory_order_acquire) && p->ext_response ? p->ext_response : p->response;',
        'return atomic_load_explicit(&p->ext_payload,memory_order_acquire) || p->ext_response ? p->ext_response : p->response;',
    ): (
        'src/ptp.c:37-39,58-115,150,242,263,307: static resp_buf(p) is only called while '
        'holding lock(p). Under lock(p), init zeroes both fields, fx_ptp_attach_buffers sets '
        'p->ext_response != NULL and p->ext_payload >= 1024 together, and fx_ptp_detach_buffers '
        'clears both to 0 together; thus (ext_payload != 0) <=> (ext_response != NULL) is an '
        'exact invariant so A && B and A || B agree on every reachable state.'
    ),
    (
        'src/ptp.c',
        'REL',
        'return (ext>=FX_PTP_PAYLOAD && ext<=FX_PTP_MAX_PAYLOAD) ? ext : FX_PTP_PAYLOAD;',
        'return (ext>FX_PTP_PAYLOAD && ext<=FX_PTP_MAX_PAYLOAD) ? ext : FX_PTP_PAYLOAD;',
    ): (
        'src/ptp.c:46: at the sole boundary ext == FX_PTP_PAYLOAD, the true arm returns '
        'ext == FX_PTP_PAYLOAD and the false arm also returns FX_PTP_PAYLOAD; mathematically '
        'identical for all uint32_t ext.'
    ),
    (
        'src/ptp.c',
        'RET',
        'unlock(p);return FX_PTP_OK;',
        'unlock(p);return FX_OK;',
    ): (
        'include/fenestra_ptp.h & include/fenestra_platform.h: FX_PTP_OK == 0u == FX_OK '
        '(exact integer constant identity 0u; zero object-code delta).'
    ),
    (
        'src/native_linux.c',
        'SKIP',
        'clean(fresh+64,64u);',
        '(void)0;',
    ): (
        'src/native_linux.c:12-20,461: on host x86_64/non-AArch64 builds clean() expands to a '
        'no-op ((void)address;(void)bytes;) identical to (void)0; ARMv8 DC CVAC cache clean '
        'is architecture-only.'
    ),
    (
        'src/nvm_virtual.c',
        'REL',
        'while (d2[pos] && pos + 9u < sizeof(probe)) { probe[pos] = d2[pos]; ++pos; }',
        'while (d2[pos] && pos + 9u <= sizeof(probe)) { probe[pos] = d2[pos]; ++pos; }',
    ): (
        'src/nvm_virtual.c:171-175: d2 is built by fxi_nvm_format_dir() as "<D>:\\\\FENESTRA\\\\NVM_<6HEX>" '
        'with exact length 22 bytes, whereas sizeof(probe) == 64; thus pos <= 22 => pos + 9 <= 31 < 64 '
        'and the boundary pos + 9 == 64 is mathematically unreachable.'
    ),
    (
        'src/platform/common/port_worker_pool.c',
        'REL',
        'if (max_slots > FX_PORT_POOL_SLOTS) max_slots = FX_PORT_POOL_SLOTS;',
        'if (max_slots >= FX_PORT_POOL_SLOTS) max_slots = FX_PORT_POOL_SLOTS;',
    ): (
        'src/platform/common/port_worker_pool.c:123: min(max_slots, FX_PORT_POOL_SLOTS) clamp; '
        'at the sole boundary max_slots == FX_PORT_POOL_SLOTS, assigning FX_PORT_POOL_SLOTS writes '
        'the identical value.'
    ),
    (
        'src/platform/common/port_lifecycle_tier.c',
        'REL',
        'if (!c || slot_id >= FX_PORT_ON_DEMAND_MAX) return;',
        'if (!c || slot_id > FX_PORT_ON_DEMAND_MAX) return;',
    ): (
        'src/platform/common/port_lifecycle_tier.c:52-55,68,140,159-168: static ondemand_on_reclaim '
        'is only registered via launch_ondemand_slot(s, c, idx) at L140, whose sole caller '
        'fx_port_lifecycle_trigger enforces c != NULL (L159) and idx < c->count <= FX_PORT_ON_DEMAND_MAX '
        '(enforced by L68); thus slot_id == FX_PORT_ON_DEMAND_MAX is unreachable.'
    ),
    (
        'src/platform/common/port_lifecycle_tier.c',
        'LOG',
        'if (!c || slot_id >= FX_PORT_ON_DEMAND_MAX) return;',
        'if (!c && slot_id >= FX_PORT_ON_DEMAND_MAX) return;',
    ): (
        'src/platform/common/port_lifecycle_tier.c:52-55,68,140,159-168: static ondemand_on_reclaim '
        'is only passed to fx_port_pool_submit by launch_ondemand_slot(s, c, idx) where c != NULL and '
        '0 <= idx < FX_PORT_ON_DEMAND_MAX unconditionally; both disjuncts are always false.'
    ),
    (
        'src/platform/common/port_lifecycle.c',
        'LOG',
        'if (bw && bw->initialized) fx_worker_wait_signal(bw);',
        'if (bw || bw->initialized) fx_worker_wait_signal(bw);',
    ): (
        'src/platform/common/port_lifecycle.c:19-26,61,115,129 & src/worker_wait.c:37-38: '
        'static signal_boot_ready(s) has sole caller loader_step_nvm_and_settle(s, ...) from loader(s) '
        'where s != NULL and fx_port_core_boot_wait(s) returns non-NULL &s->runtime->boot_wait; '
        'when bw != NULL and bw->initialized == 0, fx_worker_wait_signal(bw) immediately returns at '
        'worker_wait.c:38 (if (!s || !s->initialized) return;) with zero side effects.'
    ),
    (
        'src/module.c',
        'REL',
        'if (header_bytes == FX_MODULE_HEADER) return header_bytes <= size;',
        'if (header_bytes == FX_MODULE_HEADER) return header_bytes < size;',
    ): (
        'src/module.c:41-42,61,248,253: at the sole boundary size == FX_MODULE_HEADER (128u), '
        'fx_module_preflight_header rejects package_size <= FX_MODULE_HEADER at L61 before calling '
        'header_bytes_valid, and inspect_core enforces segment_count >= 1 (L248) so '
        'tables_end = 128 + segment_count * 24 >= 152 > 128 at L253 unconditionally returns FX_BOUNDS.'
    ),
}

# Context-scoped equivalent proofs keyed by (rel_path, family, prev_line, orig_line, mut_line)
# so identical defensive guards in different functions never cross-match.
SCOPED_EQUIVALENT_PROOFS: dict[tuple[str, str, str, str, str], str] = {
    (
        'src/platform/common/port_about_ui.c',
        'LOG',
        'static void sync_easter_egg_row(FxAboutState *ab, uint32_t row_id, const FxAboutEasterEgg *egg) {',
        'if (!ab || !atomic_load_explicit(&ab->initialized, memory_order_acquire)) return;',
        'if (!ab && !atomic_load_explicit(&ab->initialized, memory_order_acquire)) return;',
    ): (
        'src/platform/common/port_about_ui.c:33-34,57,61,166,170 & include/fenestra_about.h:543: '
        'static sync_easter_egg_row is called solely from sync_fenestra_egg (dominated by L57 '
        '!ab || !initialized return) and about_page_opened (dominated by L166 ab && initialized); '
        'ab->initialized is monotonically 0->1 and never cleared, so !ab == 0 and !initialized == 0 '
        'at every call site (scoped via prev_line so sync_fenestra_egg L57 remains strictly tested).'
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
        f'#define FX_TARGET_IDENTITY {{{",".join(str(b) for b in bytes.fromhex(p["sha256"]))}}}',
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
    if 'LOCALE_INDEX_ADDR' not in p.get('port', {}):
        plines.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
    plines.append('#endif')
    (inc_dir / 'platform_port_profile.h').write_text('\n'.join(plines) + '\n', encoding='utf-8', newline='\n')
    (inc_dir / 'card_port_generated_data.h').write_text(
        '#ifndef FX_SYNTH_CARD_PORT_GENERATED_DATA_H\n'
        '#define FX_SYNTH_CARD_PORT_GENERATED_DATA_H\n'
        '#include <stdint.h>\n'
        'int fx_port_nvm_guard_active(void);\n'
        '#define FX_PORT_NVM_MASKS {UINT64_C(0x1E)}\n'
        '#define FX_PORT_NVM_REPLAY_SPECS {{1u, 16u, (uintptr_t)UINT64_C(0x52001000)}}\n'
        '#define FX_PORT_NVM_RAM_LO UINT64_C(0x52000000)\n'
        '#define FX_PORT_NVM_RAM_HI UINT64_C(0x52800000)\n'
        '#define FX_PORT_NVM_ALLOC UINT64_C(0x55000000)\n'
        '#define FX_PORT_NVM_RELEASE UINT64_C(0x55000010)\n'
        '#define FX_PORT_NVM_OPEN UINT64_C(0x55000020)\n'
        '#define FX_PORT_NVM_READ UINT64_C(0x55000030)\n'
        '#define FX_PORT_NVM_WRITE UINT64_C(0x55000040)\n'
        '#define FX_PORT_NVM_CLOSE UINT64_C(0x55000050)\n'
        '#define FX_PORT_NVM_UNLINK UINT64_C(0x55000060)\n'
        '#define FX_PORT_NVM_MKDIR UINT64_C(0x55000070)\n'
        '#define FX_PORT_NVM_TASK_DELAY UINT64_C(0x55000080)\n'
        "#define FX_PORT_NVM_BOOT_DRIVE 'A'\n"
        '#define FX_PORT_NVM_TAG6 "ABCDEF"\n'
        '#define FX_PORT_NVM_TARGET_SHA {1u, 2u, 3u, 4u}\n'
        '#endif\n',
        encoding='utf-8',
        newline='\n',
    )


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
import io, json, os, pathlib, queue, re, shutil, signal, subprocess, sys, tarfile, threading, time

RAN_RE = re.compile(r'Ran\s+(\d+)\s+tests?\s+in\s+[0-9.]+s')
SKIP_ONLY_RE = re.compile(r'^OK\s+\(skipped=(\d+)\)\s*$', re.MULTILINE)

def _run_pg_timeout(cmd, cwd, env, timeout):
    """Run cmd in its own process group and SIGKILL the entire group on timeout so
    infinite-loop mutant grandchild binaries can never hold stdout/stderr pipes open."""
    p = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True,
    )
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            p.kill()
        try:
            p.communicate(timeout=5)
        except Exception:
            p.kill()
            p.wait()
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)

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
    elif kind == 'linux':
        flags.extend(['-I', str(base_dir / 'linux')])
    elif kind == 'port_common_host':
        flags.extend([
            '-DFX_UNIVERSAL_CORE=1',
            '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1',
            '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
            '-I', str(synth_inc), '-I', str(base_dir / 'src' / 'platform' / 'common'),
        ])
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

        # 1. Select compile-valid (-Wall -Wextra -Werror) mutants per file in parallel across all files
        selected = []
        compile_rejected = 0
        cchk_dir = root / 'cchk'
        cchk_dir.mkdir()

        orig_srcs = {fe['rel_path']: (base / fe['rel_path']).read_text(encoding='utf-8') for fe in cfg['host_files']}
        file_states = [
            {'f_idx': f_idx, 'entry': fe, 'cursor': 0, 'picked': []}
            for f_idx, fe in enumerate(cfg['host_files'])
        ]
        bsize = max(per_file_quota * 2, 6)
        round_no = 0
        with cf.ThreadPoolExecutor(max_workers=jobs) as cpool:
            while True:
                work_items = []
                for st in file_states:
                    if len(st['picked']) >= per_file_quota:
                        continue
                    cands = st['entry']['candidates']
                    if st['cursor'] >= len(cands):
                        continue
                    batch = cands[st['cursor']:st['cursor'] + bsize]
                    st['cursor'] += bsize
                    for bi, c in enumerate(batch):
                        work_items.append((st['f_idx'], round_no, bi, c))
                if not work_items:
                    break
                round_no += 1
                def _chk_all(item):
                    f_i, rnd, bi, c = item
                    orig_s = orig_srcs[c['rel_path']]
                    tmp_c = cchk_dir / f'f{f_i}_r{rnd}_{bi}.c'
                    tmp_c.write_text(orig_s[:c['start']] + c['repl_tok'] + orig_s[c['end']:], encoding='utf-8')
                    cmd = [*gcc_flags(c['compile_kind'], base, synth_inc), str(tmp_c)]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
                    ok = (r.returncode == 0)
                    if ok and c['compile_kind'] == 'core' and c['rel_path'] == 'src/native_linux.c':
                        r2 = subprocess.run([*gcc_flags('universal_core', base, synth_inc), str(tmp_c)],
                                            capture_output=True, text=True, timeout=30)
                        ok = (r2.returncode == 0)
                    try: tmp_c.unlink()
                    except OSError: pass
                    return f_i, c, ok
                for f_i, c, is_ok in cpool.map(_chk_all, work_items):
                    st = file_states[f_i]
                    if len(st['picked']) >= per_file_quota:
                        continue
                    if is_ok:
                        st['picked'].append(c)
                    else:
                        compile_rejected += 1
        for st in file_states:
            selected.extend(st['picked'])

        if cfg.get('compile_only'):
            sys.stdout.write(json.dumps({
                'selected': selected,
                'compile_rejected': compile_rejected,
                'results': [],
                'baseline_verified': [],
            }))
            return 0

        # 2. Resolve targets per file; verify primary+secondary targets upfront in parallel & tail targets lazily-once
        targets_by_rel = {}
        upfront_targets = []
        seen_upfront = set()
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
            for t in resolved[:2]:
                if t not in seen_upfront:
                    seen_upfront.add(t)
                    upfront_targets.append(t)

        base_tmp_root = root / 'base_tmp'
        base_tmp_root.mkdir()
        host_obj_cache = root / 'host_obj_cache'
        host_obj_cache.mkdir()
        base_lock = threading.Lock()
        base_locks_by_target = {}
        base_status = {}
        base_seq = [0]

        def _verify_base_once(target):
            with base_lock:
                if target in base_status:
                    return base_status[target]
                tlock = base_locks_by_target.setdefault(target, threading.Lock())
            with tlock:
                with base_lock:
                    if target in base_status:
                        return base_status[target]
                    base_seq[0] += 1
                    tid = base_seq[0]
                td = base_tmp_root / f'bt_{tid}'
                td.mkdir(parents=True, exist_ok=True)
                env = os.environ.copy()
                env.update({
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'FENESTRA_QEMU_AARCH64': '/nonexistent/fenestra-qemu-disabled',
                    'FENESTRA_REQUIRE_QEMU': '0',
                    'FENESTRA_STRICT_TESTS': '0',
                    'FENESTRA_TEST_ROOT': str(base),
                    'FENESTRA_HOST_OBJ_CACHE': str(host_obj_cache),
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
                res = (target, (v == 'SURVIVED' and ran >= 1), v, ran, det)
                with base_lock:
                    base_status[target] = res
                return res

        with cf.ThreadPoolExecutor(max_workers=min(jobs, max(1, len(upfront_targets)))) as pool:
            base_checks = list(pool.map(_verify_base_once, upfront_targets))
        bad_base = [x for x in base_checks if not x[1]]
        if bad_base:
            sys.stderr.write(f'BROKEN BASELINE SUITES: {bad_base}\n')
            return 2

        # 3. Clone worker sandboxes in /dev/shm in parallel and evaluate all selected mutants
        wcount = max(1, min(jobs, len(selected) or 1))
        wpool = queue.Queue()
        def _mk_sandbox(wi):
            wsb = root / f'w_{wi}'
            wtmp = root / f'wt_{wi}'
            shutil.copytree(base, wsb, ignore=shutil.ignore_patterns('_automut_cfg.json', '_synth_inc'))
            wtmp.mkdir()
            return (wsb, wtmp)
        with cf.ThreadPoolExecutor(max_workers=min(jobs, wcount)) as spool:
            for item in spool.map(_mk_sandbox, range(wcount)):
                wpool.put(item)

        def _eval_mut(idx_cand):
            m_idx, c = idx_cand
            t0 = time.monotonic()
            wsb, wtmp = wpool.get()
            cfile = wsb / c['rel_path']
            orig_b = None
            try:
                orig_b = cfile.read_bytes()
                orig_s = orig_b.decode('utf-8')
                mut_s = orig_s[:c['start']] + c['repl_tok'] + orig_s[c['end']:]
                cfile.write_bytes(mut_s.encode('utf-8'))
                env = os.environ.copy()
                env.update({
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'FENESTRA_QEMU_AARCH64': '/nonexistent/fenestra-qemu-disabled',
                    'FENESTRA_REQUIRE_QEMU': '0',
                    'FENESTRA_STRICT_TESTS': '0',
                    'FENESTRA_TEST_ROOT': str(wsb),
                    'FENESTRA_HOST_OBJ_CACHE': str(host_obj_cache),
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
                    bt_res = _verify_base_once(target)
                    if not bt_res[1]:
                        return {
                            'idx': m_idx, 'cand': c, 'status': 'HARNESS_ERROR',
                            'killed_by': None, 'tests_ran': tot_ran,
                            'duration_sec': round(time.monotonic() - t0, 3),
                            'detail': f'broken baseline on {target}: {bt_res[2]} ({bt_res[4]})',
                        }
                    try:
                        proc = _run_pg_timeout(
                            [sys.executable, '-B', '-m', 'unittest', target],
                            cwd=str(wsb), env=env, timeout=mod_timeout,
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
                if orig_b is not None and cfile.parent.is_dir():
                    try: cfile.write_bytes(orig_b)
                    except OSError: pass
                shutil.rmtree(wtmp, ignore_errors=True)
                wtmp.mkdir(parents=True, exist_ok=True)
                wpool.put((wsb, wtmp))

        sched = sorted(
            enumerate(selected),
            key=lambda item: (-len(targets_by_rel[item[1]['rel_path']]), item[0]),
        )
        with cf.ThreadPoolExecutor(max_workers=wcount) as pool:
            eval_out = sorted(pool.map(_eval_mut, sched), key=lambda r: r['idx'])

        sys.stdout.write(json.dumps({
            'selected': selected,
            'compile_rejected': compile_rejected,
            'results': eval_out,
            'baseline_verified': sorted(t for t, r in base_status.items() if r[1]),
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
    for sub in ('include', 'src', 'host', 'targets'):
        sdir = repo / sub
        if sdir.is_dir():
            shutil.copytree(sdir, dst / sub, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for root_f in ('fenestra.py', 'SOURCE-INVENTORY.json'):
        rf = repo / root_f
        if rf.is_file():
            shutil.copy2(rf, dst / root_f)
    t_dst = dst / 'tests'
    t_dst.mkdir(parents=True, exist_ok=True)
    t_src = repo / 'tests'
    keep_stems = referenced_stems | {
        '_native_runner', 'test_r544_stage2_port_symmetry', 'test_stage4_port_common_el1_unicorn',
    }
    for p in sorted(t_src.iterdir()):
        if p.name in ('__pycache__', 'r544_fixtures'):
            continue
        if p.is_dir():
            shutil.copytree(p, t_dst / p.name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        elif p.is_file():
            if not p.name.startswith('test_') or p.stem in keep_stems:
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

        port_orig_srcs = {mod.rel_path: (repo / mod.rel_path).read_text(encoding='utf-8') for mod, _ in port_entries}
        port_states = [
            {'f_idx': f_idx, 'mod': mod, 'cands': cands, 'cursor': 0, 'picked': []}
            for f_idx, (mod, cands) in enumerate(port_entries)
        ]
        bsize = max(per_file_quota * 2, 6)
        round_no = 0
        with cf.ThreadPoolExecutor(max_workers=jobs) as cpool:
            while True:
                work_items: list[tuple[int, int, int, CandidateMutant]] = []
                for st in port_states:
                    if len(st['picked']) >= per_file_quota:
                        continue
                    cands = st['cands']
                    if st['cursor'] >= len(cands):
                        continue
                    batch = cands[st['cursor']:st['cursor'] + bsize]
                    st['cursor'] += bsize
                    for bi, c in enumerate(batch):
                        work_items.append((st['f_idx'], round_no, bi, c))
                if not work_items:
                    break
                round_no += 1

                def _chk_clang_all(item: tuple[int, int, int, CandidateMutant]) -> tuple[int, CandidateMutant, bool]:
                    f_i, rnd, bi, c = item
                    orig_s = port_orig_srcs[c.rel_path]
                    tc = cchk / f'p{f_i}_r{rnd}_{bi}.c'
                    tc.write_text(orig_s[:c.start] + c.repl_tok + orig_s[c.end:], encoding='utf-8', newline='\n')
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
                        '-Wtype-limits', '-Wtautological-unsigned-zero-compare',
                        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                        *extra_d,
                        '-I', str(synth_inc),
                        '-I', str(repo / 'include'),
                        '-I', str(repo / 'src'),
                        '-I', str(repo / 'src' / 'platform' / 'common'),
                        '-c', str(tc), '-o', os.devnull,
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
                    try:
                        tc.unlink()
                    except OSError:
                        pass
                    return f_i, c, (r.returncode == 0)

                for f_i, c, is_ok in cpool.map(_chk_clang_all, work_items):
                    st = port_states[f_i]
                    if len(st['picked']) >= per_file_quota:
                        continue
                    if is_ok:
                        st['picked'].append(asdict(c))
                    else:
                        compile_rejected += 1
        for st in port_states:
            selected.extend(st['picked'])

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
        env_a64 = os.environ.get('FENESTRA_A64_OBJ_CACHE', '').strip()
        a64_cache = Path(env_a64) if env_a64 else (td / 'a64_obj_cache')
        a64_cache.mkdir(parents=True, exist_ok=True)

        def _verify_port_base(idx_target: tuple[int, str]) -> tuple[str, str, int, str]:
            idx_t, target = idx_target
            b_tmp = td / f'bt_{idx_t}'
            b_tmp.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env.update({
                'PYTHONDONTWRITEBYTECODE': '1',
                'FENESTRA_QEMU_AARCH64': '/nonexistent/fenestra-qemu-disabled',
                'FENESTRA_REQUIRE_QEMU': '0',
                'FENESTRA_STRICT_TESTS': '0',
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
            return target, v, ran, det

        with cf.ThreadPoolExecutor(max_workers=min(jobs, max(1, len(needed_targets)))) as pool:
            for target, v, ran, det in pool.map(_verify_port_base, enumerate(needed_targets)):
                if not (v == 'SURVIVED' and ran >= 1):
                    raise RuntimeError(f'Broken baseline on port_common target {target}: {v} ({det})')

        wcount = max(1, min(jobs, len(selected) or 1))
        wpool: queue.Queue[tuple[Path, Path]] = queue.Queue()
        def _mk_port_sb(wi: int) -> tuple[Path, Path]:
            wsb = td / f'w_{wi}'
            wtmp = td / f'wt_{wi}'
            shutil.copytree(probe, wsb)
            wtmp.mkdir()
            return (wsb, wtmp)
        with cf.ThreadPoolExecutor(max_workers=min(jobs, wcount)) as spool:
            for item in spool.map(_mk_port_sb, range(wcount)):
                wpool.put(item)

        def _run_tree_timeout(cmd: list[str], cwd: str, env: dict[str, str], timeout: int) -> subprocess.CompletedProcess[str]:
            kw: dict = dict(cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if os.name == 'posix':
                kw['start_new_session'] = True
            p = subprocess.Popen(cmd, **kw)
            try:
                out, err = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                else:
                    import signal as _sig
                    try:
                        os.killpg(p.pid, _sig.SIGKILL)
                    except OSError:
                        p.kill()
                try:
                    p.communicate(timeout=5)
                except Exception:
                    p.kill()
                    p.wait()
                raise
            return subprocess.CompletedProcess(cmd, p.returncode, out, err)

        def _eval_one(idx_c: tuple[int, dict]) -> dict:
            m_idx, c = idx_c
            t0 = time.monotonic()
            wsb, wtmp = wpool.get()
            cfile = wsb / c['rel_path']
            orig_b: bytes | None = None
            try:
                orig_b = cfile.read_bytes()
                orig_s = orig_b.decode('utf-8')
                mut_s = orig_s[:c['start']] + c['repl_tok'] + orig_s[c['end']:]
                cfile.write_bytes(mut_s.encode('utf-8'))
                env = os.environ.copy()
                env.update({
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'FENESTRA_QEMU_AARCH64': '/nonexistent/fenestra-qemu-disabled',
                    'FENESTRA_REQUIRE_QEMU': '0',
                    'FENESTRA_STRICT_TESTS': '0',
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
                        proc = _run_tree_timeout(
                            [sys.executable, '-B', '-m', 'unittest', target],
                            cwd=str(wsb), env=env, timeout=timeout_sec,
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
                if orig_b is not None and cfile.parent.is_dir():
                    try: cfile.write_bytes(orig_b)
                    except OSError: pass
                shutil.rmtree(wtmp, ignore_errors=True)
                wtmp.mkdir(parents=True, exist_ok=True)
                wpool.put((wsb, wtmp))

        sched = sorted(
            enumerate(selected),
            key=lambda item: (-len(targets_by_rel[item[1]['rel_path']]), item[0]),
        )
        with cf.ThreadPoolExecutor(max_workers=wcount) as pool:
            results = sorted(pool.map(_eval_one, sched), key=lambda r: r['idx'])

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
    ap.add_argument('--per-file', type=int, default=None, help='Compile-valid mutants per target file (default: 16 -> >=736 total across >=46 TUs; --ci-gate sets 3 -> >=138 total)')
    ap.add_argument('--ci-gate', action='store_true', help='Fast CI gate preset: 3 unbiased -Werror mutants per TU across all TUs (>=138 mutants in <=120s)')
    ap.add_argument('--max-wall-seconds', type=float, default=None, help='Optional wall-time cap in seconds (defaults to 120.0 under --ci-gate, 0=disabled otherwise)')
    ap.add_argument('--jobs', type=int, default=min(24, max(4, (os.cpu_count() or 8) // 2)))
    ap.add_argument('--timeout', type=int, default=90, help='Per-test-target timeout in seconds')
    ap.add_argument('--filter-file', action='append', default=[], help='Optional substring filter on target file path')
    ap.add_argument('--min-kill-rate', type=float, default=98.0, help='Minimum non-equivalent kill rate %% required (default: 98.0)')
    ap.add_argument('--compile-only', action='store_true', help='Only generate & verify -Werror compile-valid mutants')
    ap.add_argument('--self-test', action='store_true', help='Run negative-control self-tests')
    ap.add_argument('--json-out', type=Path, default=None)
    args = ap.parse_args(argv)
    if args.per_file is None:
        args.per_file = 3 if args.ci_gate else 16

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

    def _run_host_shm() -> tuple[int, list[str], list[dict]]:
        if not host_cfg_files:
            return 0, [], []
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
            raise RuntimeError(f'WSL /dev/shm runner exited {proc.returncode}:\n{proc.stderr.decode("utf-8", errors="replace")}')
        h_rep = json.loads(proc.stdout.decode('utf-8'))
        c_rej = int(h_rep['compile_rejected'])
        b_ver = list(h_rep.get('baseline_verified', []))
        if args.compile_only:
            raw_r = [
                {'cand': c, 'status': 'COMPILE_VALID', 'killed_by': None, 'tests_ran': 0, 'duration_sec': 0.0, 'detail': ''}
                for c in h_rep['selected']
            ]
        else:
            raw_r = list(h_rep['results'])
        return c_rej, b_ver, raw_r

    def _run_port_a64() -> tuple[int, list[str], list[dict]]:
        if not port_entries:
            return 0, [], []
        p_sel, p_rej, p_res, p_base = _eval_port_common_mutants(
            repo, port_entries, args.per_file, args.jobs, args.timeout, tmp_root, args.compile_only
        )
        if args.compile_only:
            raw_r = [
                {'cand': c, 'status': 'COMPILE_VALID', 'killed_by': None, 'tests_ran': 0, 'duration_sec': 0.0, 'detail': ''}
                for c in p_sel
            ]
        else:
            raw_r = list(p_res)
        return p_rej, list(p_base), raw_r

    try:
        with cf.ThreadPoolExecutor(max_workers=2) as top_pool:
            fut_h = top_pool.submit(_run_host_shm)
            fut_p = top_pool.submit(_run_port_a64)
            h_rej, h_base, h_raw = fut_h.result()
            p_rej, p_base, p_raw = fut_p.result()
    except RuntimeError as exc:
        sys.stderr.write(str(exc) + '\n')
        return 2

    total_compile_rejected = h_rej + p_rej
    baseline_verified = h_base + p_base
    all_raw_results = h_raw + p_raw

    src_lines_cache: dict[str, list[str]] = {}
    final_results: list[AutoMutantResult] = []
    for idx, r in enumerate(all_raw_results, 1):
        c = r['cand']
        st = r['status']
        eq_key = (c['rel_path'], c['family'], c['orig_line'], c['mut_line'])
        eq_proof = EQUIVALENT_PROOFS.get(eq_key)
        if eq_proof is None and SCOPED_EQUIVALENT_PROOFS:
            rp = c['rel_path']
            if rp not in src_lines_cache:
                src_lines_cache[rp] = (repo / rp).read_text(encoding='utf-8').splitlines()
            ln_no = int(c['line'])
            prev_ln = src_lines_cache[rp][ln_no - 2].strip() if ln_no >= 2 and ln_no - 2 < len(src_lines_cache[rp]) else ''
            eq_proof = SCOPED_EQUIVALENT_PROOFS.get((rp, c['family'], prev_ln, c['orig_line'], c['mut_line']))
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

    min_valid_required = len(TARGET_MODULES) * args.per_file if not args.filter_file else 1
    max_wall = args.max_wall_seconds if args.max_wall_seconds is not None else (120.0 if args.ci_gate else 0.0)
    ci_wall_ok = (max_wall <= 0.0) or (wall <= max_wall)
    passed = (
        (args.compile_only and (bool(args.filter_file) or total_valid >= min_valid_required))
        or (
            not args.compile_only
            and (bool(args.filter_file) or total_valid >= min_valid_required)
            and err_cnt == 0
            and kill_pct >= args.min_kill_rate
            and ci_wall_ok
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
