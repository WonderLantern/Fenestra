#!/usr/bin/env python3
"""Portable 4-core bare-metal ARMv8-A EL1/EL0 SMP QEMU (-M virt) full-binary E2E harness.

Executes unmodified production AArch64 Fenestra v3 binaries on stock
``qemu-system-aarch64 -M virt -cpu cortex-a53 -smp 4`` with ZERO binary
instruction rewriting on production code and ZERO copyrighted firmware bytes
required in ``--synthetic`` mode (also supporting ``--firmware`` stock ROMs):

  1. True hardware Stage-1 ``TTBR0_EL1`` 39-bit L1/L2/L3 page tables. XIP
     ``VA [0x40000000, 0x48000000)`` is identity-mapped because production
     ``FxNorNative`` windows are generated with ``mapped == physical``
     (``host/platform_profiles.py``); the page-table roots and 160-page pool are
     strictly ``PA != VA`` (``VA [0x68000000, 0x680b0000) -> PA [0x58000000,
     0x580b0000)``), plus a non-identity RO+Exec control window
     ``VA [0x69000000, 0x69200000) -> PA [0x50000000, 0x50200000)``, EXPEED 7 high DDR
     ``[0xa00000000, 0xa10000000)`` via ``pc-dimm``, and ``VA [0x4f000000, 0x68000000)``
     unmapped in hardware) + dual distinct ``TTBR0_EL1`` roots (``private_roots = 1``
     on Core 2) + planted ``PA == VA`` dereference negative controls faulting with
     ``ESR_EL1.EC == 0x25``. Also models a stock SOLID-region page copied to DDR
     (``nor_ddr_code_va -> PA 0xa0fe00000``, ``0x...7cf`` RO+Exec leaf with ``L2_ddr[127]``
     unmapped) so ``.nor`` exercises BOTH XIP shadow-page remap AND DDR in-place
     Fallback path 2 (temporary RW scratch alias via ``FxNativeL3Pool``) on real hardware MMU.
  2. 4 active PSCI SMP cores + real GICv2 (``0x08000000``/``0x08010000``) + ARM
     Generic Timer (``CNTP`` PPI ``INTID 30``) preemptive IRQs asynchronously
     interrupting both EL1 tasks and EL0 ``.wlm`` execution through unmodified
     ``fx_port_private_irq`` -> ``user_call.S`` continuation resume.
  3. Full unmodified 2-boot binary lifecycle across all 5 camera profiles:
     ``0x401fd000`` Frozen Card Loader + ``BOOT.BIN`` + ``P_<TAG6>.BIN`` +
     ABI-1 EL0 ``.wlm`` (real ``ERET``, ``SVC #0x4652``, hardware timer IRQ
     preemptions, ``SVC #0xdead`` fault isolation, and EL0 Data Abort ``EC == 0x24``
     isolation) + ABI-2 Native Resident ``.wlm`` (``INIT_ARRAY`` + ``FxFrameBroker``
     v2 SMP across Cores 2 & 3 + V2 wide UTF-8 UI) + ``.nor`` live SOLID shadow-page
     MMU remap & resource redirect/revocation + Virtual NVM A/B + Safe Format +
     About Reader + PTP + ``EVT_SHUTDOWN -> EVT_SHUTDOWN_CANCEL -> EVT_SHUTDOWN``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'emulation') not in sys.path:
    sys.path.insert(0, str(ROOT / 'emulation'))
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import default_tmp_root, run_cmd, to_runner_path, tool_available
import build_card_fenestra as bcf
import build_card_loader as bcl
from displaced import SITES as DISPLACED_SITES
from module_header import HEADER_FLAG_INIT_ARRAY
from nor_file import pack_nor
from pack_module import pack as pack_wlm, pack_nor_module
import platform_profiles as pp
from profile_registry import builder_specs
import run_binary_e2e as b2e
import verify_target_rom_contracts as rom_audit

FIX_QEMU = ROOT / 'tests/fixtures/qemu_virt_e2e'
FIX_E2E = ROOT / 'tests/fixtures/e2e_v3'

FX_BLOB_MAGIC = 0x46514534
DDR_LIMIT = 0xA10000000

# Trap IDs matching tests/fixtures/qemu_virt_e2e/micro_rtos.h
TRAP_ZERO = 1
TRAP_ONE = 2
TRAP_HEAP_ALLOC = 3
TRAP_HEAP_FREE = 4
TRAP_TASK_CREATE = 5
TRAP_TASK_RESUME = 6
TRAP_TASK_DELAY = 7
TRAP_DRIVE_INDEX = 8
TRAP_DRIVE_STATUS = 9
TRAP_CARD_OPEN = 10
TRAP_CARD_READ = 11
TRAP_CARD_WRITE = 12
TRAP_CARD_CLOSE = 13
TRAP_CARD_UNLINK = 14
TRAP_CARD_RENAME = 15
TRAP_CARD_MKDIR = 16
TRAP_CARD_RMDIR = 17
TRAP_CARD_DIR_OPEN = 18
TRAP_CARD_DIR_NEXT = 19
TRAP_CARD_DIR_CLOSE = 20
TRAP_CTX_ATTR = 21
TRAP_MMU_ATTR = 22
TRAP_CTX_TRANSLATE = 23
TRAP_MMU_INVALIDATE = 24
TRAP_CTX_MAP_CONT = 25
TRAP_CTX_UNMAP_CONT = 26
TRAP_CTX_PROTECT_CONT = 27
TRAP_SPIN_INIT = 28
TRAP_SPIN_TRY = 29
TRAP_SPIN_UNLOCK = 30
TRAP_MUTEX_CREATE = 31
TRAP_MUTEX_LOCK = 32
TRAP_MUTEX_TRYLOCK = 33
TRAP_MUTEX_UNLOCK = 34
TRAP_EVENT_CREATE = 35
TRAP_EVENT_SET = 36
TRAP_EVENT_CLEAR = 37
TRAP_EVENT_WAIT_5 = 38
TRAP_NOR_POST = 39
TRAP_NOR_CLEAR = 40
TRAP_NOR_WAIT_4 = 41
TRAP_NOR_INNER = 42
TRAP_NOR_DESCRIBE = 43
TRAP_GUI_CUR_PAGE = 44
TRAP_GUI_FIND_ROW = 45
TRAP_TEXT_MEASURE = 46
TRAP_BOUNDS_GET = 47
TRAP_TARGET_DIMS = 48
TRAP_PTP_BUF = 49
TRAP_PTP_LEN = 50
TRAP_PTP_HDR = 51
TRAP_PTP_RESP = 52
TRAP_PTP_SEND = 53
TRAP_FORMAT_CONT = 54
TRAP_FORMAT_MBR_CONT = 55
TRAP_NVM_WRITE_SCHEMA_CONT = 56
TRAP_NVM_READ_SCHEMA_CONT = 57
TRAP_NVM_WRITE_BLOCK_CONT = 58
TRAP_NVM_READ_BLOCK_CONT = 59
TRAP_NVM_ERASE_BLOCK_CONT = 60
TRAP_UNWIND_RET0_BASE = 0x0200

FX_SDK_QUERY = 1 << 16
FX_SDK_NATIVE = 1 << 19
FX_SDK_MENU = 1 << 20
FX_SDK_BINDING = 1 << 21

CFG_HEAD_STRUCT = struct.Struct('<II24s32s16s32s6I22Q10I10QIIQ5I')
UNWIND_HEAD_STRUCT = struct.Struct('<iI')
UNWIND_PAIR_STRUCT = struct.Struct('<Hh')
CFG_TAIL_STRUCT = struct.Struct('<13I')


def _require_tools() -> tuple[str, str]:
    cc = shutil.which('clang')
    ld = shutil.which('ld.lld')
    if not cc or not ld:
        raise RuntimeError('clang and ld.lld are required on host for AArch64 guest builds')
    if not tool_available('qemu-system-aarch64'):
        raise RuntimeError('qemu-system-aarch64 is required (native or WSL runner)')
    return cc, ld


def build_micro_rtos_binaries(out_dir: Path) -> tuple[Path, Path]:
    """Compile the target-neutral 4-core AArch64 EL1 micro-RTOS ELF and 4 KiB pflash BIOS stub."""
    cc, ld = _require_tools()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 4 KiB pflash stub at PA 0x00000000 jumping to 0x4c000000 (enables acpi-ged for pc-dimm high DDR!)
    bios_stub = bytearray(4096)
    struct.pack_into('<IIQ', bios_stub, 0, 0x58000040, 0xD61F0000, 0x4C000000)
    bios_path = out_dir / 'pflash_stub.bin'
    bios_path.write_bytes(bios_stub)

    sources = (
        FIX_QEMU / 'start.S',
        FIX_QEMU / 'micro_rtos_mmu.c',
        FIX_QEMU / 'micro_rtos_traps.c',
        FIX_QEMU / 'micro_rtos_main.c',
        ROOT / 'src/memory.c',
    )
    objs: list[str] = []
    for idx, src in enumerate(sources):
        obj = out_dir / f'rtos_{idx}.o'
        cmd = [
            cc, '--target=aarch64-none-elf', '-mstrict-align',
            '-ffreestanding', '-fno-builtin',
            '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
            '-O2', '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            '-I', str(ROOT / 'src/platform/common'), '-I', str(FIX_QEMU),
        ]
        if src.suffix == '.c':
            cmd += ['-mgeneral-regs-only', '-std=c11', '-Wall', '-Wextra', '-Werror']
        cmd += ['-c', str(src), '-o', str(obj)]
        subprocess.run(cmd, cwd=ROOT, check=True, timeout=60)
        objs.append(str(obj))

    elf_path = out_dir / 'micro_rtos.elf'
    subprocess.run(
        [ld, '-m', 'aarch64elf', '-T', str(FIX_QEMU / 'micro_rtos.ld'), *objs, '-o', str(elf_path)],
        cwd=ROOT, check=True, timeout=60,
    )
    return bios_path, elf_path


def build_qemu_wlm_and_nor_packages(
    target: str,
    work_dir: Path,
    nor_code_off: int,
    orig_code_bytes: bytes,
    nor_ddr_code_off: int,
    orig_ddr_code_bytes: bytes,
    nor_res1_off: int,
    orig_res1_bytes: bytes,
) -> dict[str, bytes]:
    """Compile real AArch64 ABI-1 EL0 (IRQ-preempted + SVC fault + Data Abort) & ABI-2 SMP Resident .wlm/.nor."""
    cc, ld = _require_tools()
    prof = pp.PROFILES[target]
    target_mod_id = bytes.fromhex(prof['module_identity'])
    target_app_sha = bytes.fromhex(prof['sha256'])
    wdir = work_dir / f'qemu_wlms_{target}'
    wdir.mkdir(parents=True, exist_ok=True)

    c_flags = [
        cc, '--target=aarch64-none-elf', '-std=c11', '-O2', '-fpie',
        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
        '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
        '-Wall', '-Wextra', '-Werror', '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'),
    ]

    # 1. ABI-2 Native Resident SMP module linking unmodified src/frame_broker.c + src/memory.c
    res_objs = []
    for idx, src in enumerate((FIX_QEMU / 'res_smp.c', ROOT / 'src/frame_broker.c', ROOT / 'src/memory.c')):
        obj = wdir / f'res_{idx}.o'
        subprocess.run([*c_flags, '-c', str(src), '-o', str(obj)], check=True, timeout=60)
        res_objs.append(str(obj))
    res_elf = wdir / 'res_smp.elf'
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(FIX_E2E / 'res.ld'), *res_objs, '-o', str(res_elf),
    ], check=True, timeout=60)
    res_smp_wlm = pack_wlm(
        res_elf.read_bytes(), target_mod_id,
        FX_SDK_QUERY | FX_SDK_NATIVE | FX_SDK_MENU | FX_SDK_BINDING,
        entry_abi=2, header_flags=HEADER_FLAG_INIT_ARRAY,
    )

    # 2. ABI-1 EL0 Services daemon with hardware GICv2 timer preemption & LCG register-integrity check
    el0_o, el0_elf = wdir / 'el0_good.o', wdir / 'el0_good.elf'
    subprocess.run([*c_flags, '-c', str(FIX_QEMU / 'el0_irq_good.c'), '-o', str(el0_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(FIX_E2E / 'el0.ld'), str(el0_o), '-o', str(el0_elf),
    ], check=True, timeout=60)
    el0_good_wlm = pack_wlm(el0_elf.read_bytes(), target_mod_id, FX_SDK_QUERY, entry_abi=1)

    # 3. ABI-1 EL0 unauthorized SVC #0xdead negative control
    bad_o, bad_elf = wdir / 'el0_bad.o', wdir / 'el0_bad.elf'
    subprocess.run([cc, '--target=aarch64-none-elf', '-c', str(FIX_E2E / 'el0_bad.S'), '-o', str(bad_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-z', 'max-page-size=4096',
        '-T', str(FIX_E2E / 'el0.ld'), str(bad_o), '-o', str(bad_elf),
    ], check=True, timeout=60)
    el0_bad_wlm = pack_wlm(bad_elf.read_bytes(), target_mod_id, FX_SDK_QUERY, entry_abi=1)

    # 4. ABI-1 EL0 unauthorized EL1 VA read (0x401ff000) -> hardware Lower-EL Data Abort EC=0x24
    dab_o, dab_elf = wdir / 'el0_dabort.o', wdir / 'el0_dabort.elf'
    subprocess.run([cc, '--target=aarch64-none-elf', '-c', str(FIX_QEMU / 'el0_dabort.S'), '-o', str(dab_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-z', 'max-page-size=4096',
        '-T', str(FIX_E2E / 'el0.ld'), str(dab_o), '-o', str(dab_elf),
    ], check=True, timeout=60)
    el0_dabort_wlm = pack_wlm(dab_elf.read_bytes(), target_mod_id, FX_SDK_QUERY, entry_abi=1)

    # 5. External FNOR .nor patching a live SOLID XIP page (< solid_end -> 2-root MMU shadow remap),
    #    a DDR-backed SOLID RO+Exec page (< solid_end, PA 0xa0fe00000 -> DDR in-place Fallback path 2),
    #    AND SNOR_USER resource 1 (>= solid_end -> pointer gate substitution)!
    patch_nor = pack_nor(target_app_sha, [
        (nor_code_off, b'NOR_SHADOW_PAGE!', orig_code_bytes),
        (nor_ddr_code_off, b'NOR_INPLACE_DDR!', orig_ddr_code_bytes),
        (nor_res1_off, b'FENESTRA_NOR_OK!', orig_res1_bytes),
    ])
    nor_mod_wlm = pack_nor_module(
        target_mod_id, [{'path': 'PATCH.NOR', 'sha256': hashlib.sha256(patch_nor).digest()}],
        capabilities=FX_SDK_QUERY | FX_SDK_BINDING | FX_SDK_NATIVE,
    )

    return {
        'res_smp.wlm': res_smp_wlm,
        'nor_mod.wlm': nor_mod_wlm,
        'el0_good.wlm': el0_good_wlm,
        'el0_bad.wlm': el0_bad_wlm,
        'el0_dabort.wlm': el0_dabort_wlm,
        'PATCH.NOR': patch_nor,
    }


def _pack_unwind(spec: tuple[int, list[tuple[int, int]]]) -> bytes:
    cur_off, saved = spec
    kept = [(r, off) for r, off in saved if 19 <= r <= 30][:16]
    buf = bytearray(72)
    UNWIND_HEAD_STRUCT.pack_into(buf, 0, cur_off, len(kept))
    for i, (r_idx, rel_off) in enumerate(kept):
        UNWIND_PAIR_STRUCT.pack_into(buf, 8 + i * 4, r_idx, rel_off)
    return bytes(buf)


def _select_clean_solid_nor_page(
    solid_end: int,
    protected: list[tuple[int, int]],
    used_vas: set[int],
    *,
    min_va: int = 0x44500000,
) -> int:
    used_pages = {v & ~0xFFF for v in used_vas}
    for pg in range(min_va, solid_end - 0x10000, 0x1000):
        if pg in used_pages:
            continue
        if any(pg < b and (pg + 0x1000) > a for a, b in protected):
            continue
        return pg
    raise RuntimeError(f'no clean SOLID page found >= {min_va:#x} for .nor MMU test')


def build_target_blob(artifacts: dict, work_dir: Path, *, self_test_pa_only: bool = False) -> Path:
    """Pack FxQemuTargetConfig + routes + XIP preimage/BRK seeds + initial card files."""
    target = artifacts['target']
    synthetic = artifacts['synthetic']
    rom = artifacts['rom_bytes']
    prof = pp.PROFILES[target]
    pt = prof['port']
    fns = prof['functions']
    info = artifacts['info']
    ncpu = info['nor_cpu']
    res_info = info['resource']
    fmt_info = info['card_fmt']
    nvm_info = info['nvm_guard']
    boot_site = artifacts['boot_site']
    solid_end, nor_end = b2e._target_solid_and_nor_end(target, rom)
    tag = pp.firmware_tag(prof['sha256'])
    port_tag = pp.port_target_tag(target, prof['sha256'])

    dialog_desc_va, dialog_rows_va = b2e._target_dialog_addrs(target)
    modal_dtor_va = b2e._target_modal_destructor(target)
    ptp_addrs = b2e._target_ptp_profile_addrs(target)
    mmu_ctx_va = prof['tables']['rtos.mmu.context'][0]

    nor_guard_mutex_va = 0xA00000100
    nor_access_traps: list[tuple[int, int]] = []
    if not synthetic and rom is not None:
        from inspect_nor_access import verify_nor_access
        na = verify_nor_access(target, rom)
        nor_guard_mutex_va = int(str(na['request_mutex']), 0)
        _sysc_obj, sysc_lock_fn, sysc_unlock_fn = bcl.extract_sysc_lock(rom, boot_site)
        nor_access_traps = [
            (int(str(na['try_lock']), 0), TRAP_ZERO),
            (int(str(na['unlock']), 0), TRAP_ZERO),
            (sysc_lock_fn, TRAP_ZERO),
            (sysc_unlock_fn, TRAP_ZERO),
        ]

    # Build prologue unwind table (slots 0..9 fixed + displaced continuations 10..)
    unwinds: list[bytes] = [
        _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_map_before']), 'little')])),
        _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_unmap_before']), 'little')])),
        _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_protect_before']), 'little')])),
        _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(fmt_info['format_before']), 'little')])),
        _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(fmt_info['format_mbr_before']), 'little')])),
    ]
    for pfx in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
        unwinds.append(
            _pack_unwind(b2e._analyze_prologue([int.from_bytes(bytes.fromhex(nvm_info[f'{pfx}_before']), 'little')]))
        )

    trap_map: dict[int, int] = {}
    route_sites = {r['site'] for r in info['routes']}

    def add_trap(va: int, tid: int, *, allow_cont: bool = False) -> None:
        if not va:
            return
        if not allow_cont and va in route_sites:
            return
        if va not in trap_map:
            trap_map[va] = tid

    for _label, site_va in DISPLACED_SITES[target].items():
        if not synthetic and rom is not None:
            rom_off = site_va - b2e.BASE
            words4 = list(struct.unpack_from('<4I', rom, rom_off))
        elif site_va == boot_site:
            words4 = [0xA9BF7BFD, 0xD503201F, 0xD503201F, 0xD503201F]
        else:
            words4 = [0xD503201F] * 4
        u16_idx = len(unwinds)
        unwinds.append(_pack_unwind(b2e._analyze_prologue(words4)))
        add_trap(site_va + 16, TRAP_UNWIND_RET0_BASE + u16_idx, allow_cont=True)
        if site_va == boot_site:
            u4_idx = len(unwinds)
            unwinds.append(_pack_unwind(b2e._analyze_prologue(words4[:1])))
            add_trap(site_va + 4, TRAP_UNWIND_RET0_BASE + u4_idx, allow_cont=True)

    if len(unwinds) > 32:
        raise RuntimeError(f'{target}: unwind table overflow ({len(unwinds)} > 32)')

    # Continuation traps at hooked site + 4
    add_trap(ncpu['mmu_map'] + 4, TRAP_CTX_MAP_CONT, allow_cont=True)
    add_trap(ncpu['mmu_unmap'] + 4, TRAP_CTX_UNMAP_CONT, allow_cont=True)
    add_trap(ncpu['mmu_protect'] + 4, TRAP_CTX_PROTECT_CONT, allow_cont=True)
    add_trap(fmt_info['format_site'] + 4, TRAP_FORMAT_CONT, allow_cont=True)
    add_trap(fmt_info['format_mbr_site'] + 4, TRAP_FORMAT_MBR_CONT, allow_cont=True)
    add_trap(nvm_info['write_schema_site'] + 4, TRAP_NVM_WRITE_SCHEMA_CONT, allow_cont=True)
    add_trap(nvm_info['read_schema_site'] + 4, TRAP_NVM_READ_SCHEMA_CONT, allow_cont=True)
    add_trap(nvm_info['write_block_site'] + 4, TRAP_NVM_WRITE_BLOCK_CONT, allow_cont=True)
    add_trap(nvm_info['read_block_site'] + 4, TRAP_NVM_READ_BLOCK_CONT, allow_cont=True)
    add_trap(nvm_info['erase_block_site'] + 4, TRAP_NVM_ERASE_BLOCK_CONT, allow_cont=True)

    # Core RTOS / Card / MMU / NOR / PTP function traps
    for va, tid in (
        (pt['HEAP_ALLOCATE'], TRAP_HEAP_ALLOC),
        (pt['HEAP_RELEASE'], TRAP_HEAP_FREE),
        (pt['TASK_CREATE'], TRAP_TASK_CREATE),
        (pt['TASK_RESUME'], TRAP_TASK_RESUME),
        (pt['TASK_DELAY'], TRAP_TASK_DELAY),
        (prof['card_boot_hooks'][1], TRAP_DRIVE_INDEX),
        (prof['card_boot_hooks'][2], TRAP_DRIVE_STATUS),
        (pt['CARD_OPEN'], TRAP_CARD_OPEN),
        (pt['CARD_READ'], TRAP_CARD_READ),
        (pt['CARD_WRITE'], TRAP_CARD_WRITE),
        (pt['CARD_CLOSE'], TRAP_CARD_CLOSE),
        (pt['CARD_UNLINK'], TRAP_CARD_UNLINK),
        (fns['camera.card.rename'], TRAP_CARD_RENAME),
        (fmt_info['mkdir'], TRAP_CARD_MKDIR),
        (fmt_info['rmdir'], TRAP_CARD_RMDIR),
        (fmt_info['setattr'], TRAP_ZERO),
        (pt['CARD_DIR_OPEN'], TRAP_CARD_DIR_OPEN),
        (pt['CARD_DIR_NEXT'], TRAP_CARD_DIR_NEXT),
        (pt['CARD_DIR_CLOSE'], TRAP_CARD_DIR_CLOSE),
        (fns['rtos.mmu.context.attributes'], TRAP_CTX_ATTR),
        (fns['rtos.mmu.attributes'], TRAP_MMU_ATTR),
        (ncpu['mmu_translate'], TRAP_CTX_TRANSLATE),
        (fns['rtos.mmu.invalidate-all'], TRAP_MMU_INVALIDATE),
        (ncpu['mmu_invalidate'], TRAP_MMU_INVALIDATE),
        (ncpu['spin_init'], TRAP_SPIN_INIT),
        (ncpu['spin_try'], TRAP_SPIN_TRY),
        (ncpu['spin_unlock'], TRAP_SPIN_UNLOCK),
        (ncpu['mutex_lock'], TRAP_MUTEX_LOCK),
        (ncpu['mutex_try_lock'], TRAP_MUTEX_TRYLOCK),
        (ncpu['mutex_unlock'], TRAP_MUTEX_UNLOCK),
        (ncpu['post'], TRAP_NOR_POST),
        (ncpu['clear'], TRAP_NOR_CLEAR),
        (ncpu['event_wait'], TRAP_NOR_WAIT_4),
        (res_info['inner'], TRAP_NOR_INNER),
        (res_info['getter2_rom'], TRAP_NOR_INNER),
        (res_info['describe'], TRAP_NOR_DESCRIBE),
        (res_info['copy_xlate'], TRAP_ZERO),
        (ptp_addrs['buf_fn'], TRAP_PTP_BUF),
        (ptp_addrs['len_fn'], TRAP_PTP_LEN),
        (ptp_addrs['hdr_fn'], TRAP_PTP_HDR),
        (ptp_addrs['send_fn'], TRAP_PTP_RESP),
        (ptp_addrs['recv_fn'], TRAP_PTP_SEND),
        *nor_access_traps,
    ):
        add_trap(va, tid)

    for fn_key, tid in (
        ('rtos.mutex.create', TRAP_MUTEX_CREATE),
        ('rtos.mutex.delete', TRAP_ZERO),
        ('rtos.mutex.lock', TRAP_MUTEX_LOCK),
        ('rtos.mutex.try-lock', TRAP_MUTEX_TRYLOCK),
        ('rtos.mutex.lock-timeout', TRAP_MUTEX_LOCK),
        ('rtos.mutex.unlock', TRAP_MUTEX_UNLOCK),
        ('rtos.semaphore.create', TRAP_ONE),
        ('rtos.semaphore.delete', TRAP_ZERO),
        ('rtos.semaphore.signal', TRAP_ZERO),
        ('rtos.semaphore.signal-irq', TRAP_ZERO),
        ('rtos.semaphore.wait', TRAP_ZERO),
        ('rtos.semaphore.poll', TRAP_ZERO),
        ('rtos.semaphore.wait-timeout', TRAP_ZERO),
        ('rtos.event.create', TRAP_EVENT_CREATE),
        ('rtos.event.delete', TRAP_ZERO),
        ('rtos.event.set', TRAP_EVENT_SET),
        ('rtos.event.set-irq', TRAP_EVENT_SET),
        ('rtos.event.clear-keep', TRAP_EVENT_CLEAR),
        ('rtos.event.clear-keep-irq', TRAP_EVENT_CLEAR),
        ('rtos.event.wait', TRAP_EVENT_WAIT_5),
        ('rtos.context.is-irq', TRAP_ZERO),
    ):
        add_trap(fns.get(fn_key, 0), tid)

    if target.startswith('zr-'):
        am = builder_specs(ROOT)[target]['addr_map']
        add_trap(int(am['GUI_TEXT_MEASURE']), TRAP_TEXT_MEASURE)
        add_trap(int(am['GUI_BOUNDS_GET']), TRAP_BOUNDS_GET)
        add_trap(int(am['GUI_TARGET_DIMS']), TRAP_TARGET_DIMS)
        add_trap(int(am['GUI_OBJ_INSERT']), TRAP_ONE)
        add_trap(int(am['UI_CUR_PAGE']), TRAP_GUI_CUR_PAGE)
        add_trap(int(am['GUI_FIND_ROW']), TRAP_GUI_FIND_ROW)
    elif target.startswith('z9-'):
        add_trap(0x4031E87C, TRAP_TEXT_MEASURE)
        add_trap(0x4031E758, TRAP_BOUNDS_GET)
        add_trap(0x4031E824, TRAP_TARGET_DIMS)
        add_trap(0x403EBD54, TRAP_ONE)
        add_trap(0x403D6D38, TRAP_GUI_CUR_PAGE)
        add_trap(0x403EBD58, TRAP_GUI_FIND_ROW)
    else:
        add_trap(0x4032A814, TRAP_TEXT_MEASURE)
        add_trap(0x4032A6FC, TRAP_BOUNDS_GET)
        add_trap(0x4032A7BC, TRAP_TARGET_DIMS)
        add_trap(0x404047A8, TRAP_ONE)
        add_trap(0x403EE214, TRAP_GUI_CUR_PAGE)
        add_trap(0x404047AC, TRAP_GUI_FIND_ROW)

    for aux_va in b2e._target_ui_aux_fns(target):
        if aux_va == pt['GUI_CURRENT_PAGE']:
            add_trap(aux_va, TRAP_GUI_CUR_PAGE)
        elif aux_va == pt['GUI_FIND_ROW']:
            add_trap(aux_va, TRAP_GUI_FIND_ROW)
        elif aux_va in (pt.get('FONT_MEASURE_FN'), fns.get('camera.ui.text.measure')):
            add_trap(aux_va, TRAP_TEXT_MEASURE)
        elif aux_va == fns.get('camera.ui.bounds.get'):
            add_trap(aux_va, TRAP_BOUNDS_GET)
        else:
            add_trap(aux_va, TRAP_ZERO)

    nor_code_va = _select_clean_solid_nor_page(
        solid_end, info['protected'], set(trap_map) | route_sites,
    )
    nor_ddr_code_va = _select_clean_solid_nor_page(
        solid_end, info['protected'], set(trap_map) | route_sites | {nor_code_va},
        min_va=((nor_code_va >> 21) + 1) << 21,
    )
    nor_res1_rom_va = solid_end + 0x1000
    orig_code_bytes = b'STOCK_SOLID_XIP!'
    orig_ddr_code_bytes = b'STOCK_SOLID_DDR!'
    orig_res1_bytes = b'STOCK_NOR_RES01!'

    wlms = build_qemu_wlm_and_nor_packages(
        target, work_dir,
        nor_code_va - 0x40000000, orig_code_bytes,
        nor_ddr_code_va - 0x40000000, orig_ddr_code_bytes,
        nor_res1_rom_va - 0x40000000, orig_res1_bytes,
    )

    # Assemble XIP seeds (offsets relative to 0x40000000 -> loaded at identity PA 0x40000000 + off)
    xip_chunks: list[tuple[int, bytes]] = []
    if synthetic:
        for site_va, pre_word in sorted(artifacts['synthetic_preimages'].items()):
            xip_chunks.append((site_va - 0x40000000, struct.pack('<I', pre_word)))

        # Synthetic SETUP_ROWS, SETUP_EVENTS, MENU_NAV_TABLE .rodata structures in XIP
        srows_buf = bytearray(pt['SETUP_STOCK_ROW_COUNT'] * 44 + 64)
        struct.pack_into('<I', srows_buf, 0, pt['SETUP_FIRST_TEXT_ID'])
        tmpl_off = pt['SETUP_TEMPLATE_ROW_INDEX'] * 44
        struct.pack_into('<II', srows_buf, tmpl_off + 0, pt['SETUP_TEMPLATE_TEXT_ID'], 0xFFFF)
        struct.pack_into('<I', srows_buf, tmpl_off + 16, 0x101080)
        xip_chunks.append((pt['SETUP_ROWS'] - 0x40000000, bytes(srows_buf)))

        nav_va = pt['MENU_NAV_TABLE']
        sevts_buf = b''.join(struct.pack('<Q', nav_va) for _ in range(pt['SETUP_STOCK_ROW_COUNT']))
        xip_chunks.append((pt['SETUP_EVENTS'] - 0x40000000, sevts_buf))

        [hal_off] = [
            off for nm, (off, sz, _) in artifacts['port_table'].items()
            if nm.endswith('_hal') and sz >= 64
        ]
        nav_term, nav_back, nav_sel0 = struct.unpack_from('<III', artifacts['port_bin'], hal_off + 12)
        comp_pfx, comp_term_idx = struct.unpack_from('<II', artifacts['port_bin'], hal_off + 36)
        nav_slots = max(32, comp_pfx + 2, comp_term_idx + 2)
        nav_buf = bytearray(nav_slots * 32)
        struct.pack_into('<Q', nav_buf, 0, nav_sel0)
        struct.pack_into('<Q', nav_buf, 32, nav_back)
        if comp_pfx:
            struct.pack_into('<Q', nav_buf, comp_pfx * 32, nav_term)
            struct.pack_into('<Q', nav_buf, comp_term_idx * 32, nav_term)
        else:
            struct.pack_into('<Q', nav_buf, 64, nav_term)
        xip_chunks.append((nav_va - 0x40000000, bytes(nav_buf)))

    # Seed NOR test spans (SOLID XIP < solid_end, SOLID DDR < solid_end, and SNOR_USER >= solid_end)
    xip_chunks.append((nor_code_va - 0x40000000, orig_code_bytes))
    xip_chunks.append((nor_ddr_code_va - 0x40000000, orig_ddr_code_bytes))
    xip_chunks.append((nor_res1_rom_va - 0x40000000, orig_res1_bytes))

    # Seed BRK #trap_id instructions at all trapped stock ROM VAs
    for va, tid in sorted(trap_map.items()):
        if 0x40000000 <= va < 0x48000000:
            brk_insn = 0xD4200000 | ((tid & 0xFFFF) << 5)
            xip_chunks.append((va - 0x40000000, struct.pack('<I', brk_insn)))

    # Seed unmodified 0x401fd000 Frozen Card Loader, boot_site branch, and zeroed 0x401ff000 control page
    xip_chunks.append((bcl.LOADER - 0x40000000, artifacts['loader_bin']))
    xip_chunks.append((boot_site - 0x40000000, bcl.branch(boot_site, bcl.LOADER)))
    xip_chunks.append((bcl.CONTROL - 0x40000000, b'\x00' * 4096))

    # Initial SD card files (order matters: index 1 = P_<TAG6>.BIN for fuzz check)
    loadord = b'res_smp.wlm\nnor_mod.wlm\nel0_good.wlm\nel0_bad.wlm\nel0_dabort.wlm\n'
    init_files: list[tuple[str, bytes]] = [
        ('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin']),
        (f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN', artifacts['port_bin']),
        ('A:\\FENESTRA\\LOADORD.TXT', loadord),
        ('A:\\FENESTRA\\res_smp.wlm', wlms['res_smp.wlm']),
        ('A:\\FENESTRA\\nor_mod.wlm', wlms['nor_mod.wlm']),
        ('A:\\FENESTRA\\el0_good.wlm', wlms['el0_good.wlm']),
        ('A:\\FENESTRA\\el0_bad.wlm', wlms['el0_bad.wlm']),
        ('A:\\FENESTRA\\el0_dabort.wlm', wlms['el0_dabort.wlm']),
        ('A:\\FENESTRA\\PATCH.NOR', wlms['PATCH.NOR']),
    ]

    bid0, bid0_ram, bid0_sz = nvm_info['replay_blocks'][0]
    for ddr_va in (
        mmu_ctx_va, pt['SETUP_DESCRIPTOR'], pt['PAGE_ROOTS'], pt['FONT_MAP_ROOT'],
        pt['TEXT_ATTR_ROOT'], pt['LOCALE_INDEX_ADDR'], pt['TEXT_COUNT_ADDR'],
        pt['GUI_MUTEX'], pt['FONT_ENGINE_PTR'], dialog_desc_va, ptp_addrs['state_ptr'],
        ptp_addrs['ops_buf'], ncpu['mutex'], ncpu['event'], ncpu['callback'],
        nor_guard_mutex_va, bid0_ram,
    ):
        if ddr_va and ddr_va >= 0xA00000000 and ddr_va >= DDR_LIMIT:
            raise RuntimeError(f'{target}: DDR address {ddr_va:#x} exceeds 256 MiB pc-dimm ceiling {DDR_LIMIT:#x}')

    ptp_routes = {r['symbol']: r['site'] for r in info['routes']}
    ptp_lookup_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_lookup'))
    ptp_session_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_session'))
    ptp_ops_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_operations'))
    port_table = artifacts['port_table']
    core_table = artifacts['core_table']
    port_hdr = bcf.HEADER.unpack_from(artifacts['port_bin'])
    hashes_off, iat_off = port_hdr[12], port_hdr[13]
    first_hash = struct.unpack_from('<Q', artifacts['port_bin'], hashes_off)[0]
    first_sym = next(nm for nm, hx in artifacts['core_report']['exports'].items() if int(hx, 16) == first_hash)
    core_iat0_sym_off = core_table[first_sym][0]

    # Pack variable tables after 2824-byte FxQemuTargetConfig header
    payload = bytearray(2824)
    routes_off = len(payload)
    for r in info['routes']:
        before_u32 = int.from_bytes(bytes.fromhex(r['before']), 'little')
        if r['site'] == boot_site:
            before_u32 = int.from_bytes(bcl.branch(boot_site, bcl.LOADER), 'little')
        payload.extend(struct.pack('<4I', r['site'], before_u32, 1 if r['link'] else 0, 0))

    xip_seeds_off = len(payload)
    payload.extend(b'\x00' * (len(xip_chunks) * 16))
    seed_data_offs: list[int] = []
    for _off, data in xip_chunks:
        while len(payload) & 3:
            payload.append(0)
        seed_data_offs.append(len(payload))
        payload.extend(data)
    for idx, (x_off, data) in enumerate(xip_chunks):
        struct.pack_into('<4I', payload, xip_seeds_off + idx * 16, x_off, len(data), seed_data_offs[idx], 0)

    while len(payload) & 7:
        payload.append(0)
    init_files_off = len(payload)
    payload.extend(b'\x00' * (len(init_files) * 104))
    file_data_offs: list[int] = []
    for _p, fbytes in init_files:
        while len(payload) & 15:
            payload.append(0)
        file_data_offs.append(len(payload))
        payload.extend(fbytes)
    for idx, (fpath, fbytes) in enumerate(init_files):
        pb = fpath.encode('ascii')[:95]
        struct.pack_into('<96sII', payload, init_files_off + idx * 104, pb, file_data_offs[idx], len(fbytes))

    padded_unwinds = unwinds + [b'\x00' * 72] * (32 - len(unwinds))
    head_bytes = CFG_HEAD_STRUCT.pack(
        FX_BLOB_MAGIC,
        1 if synthetic else 0,
        target.encode('ascii'),
        prof['model'].encode('ascii'),
        tag.encode('ascii'),
        bytes.fromhex(prof['sha256']),
        1 if self_test_pa_only else 0,
        boot_site,
        solid_end,
        nor_end,
        nor_code_va,
        nor_res1_rom_va,
        mmu_ctx_va,
        pt['SETUP_DESCRIPTOR'],
        pt['SETUP_HEADER'],
        pt['SETUP_ROWS'],
        pt['SETUP_EVENTS'],
        pt['MENU_NAV_TABLE'],
        pt['PAGE_ROOTS'],
        pt['FONT_MAP_ROOT'],
        pt['TEXT_ATTR_ROOT'],
        pt['LOCALE_INDEX_ADDR'],
        pt['TEXT_COUNT_ADDR'],
        pt['GUI_MUTEX'],
        pt['FONT_ENGINE_PTR'],
        dialog_desc_va,
        dialog_rows_va,
        modal_dtor_va,
        ptp_addrs['state_ptr'],
        ptp_addrs['ops_buf'],
        ncpu['mutex'],
        ncpu['event'],
        ncpu['callback'],
        nor_guard_mutex_va,
        pt['SETUP_STOCK_ROW_COUNT'],
        pt['SETUP_PAGE_ID'],
        pt['GUI_TITLE_CHILD_ID'],
        pt['STOCK_TEXT_COUNT'],
        pt['STOCK_LANGUAGE_COUNT'],
        pt['PTP_VERSION_CODE'],
        pt['EVT_CREATE_2ND'],
        pt['EVT_APP_READY'],
        pt['EVT_SHUTDOWN'],
        pt['EVT_SHUTDOWN_CANCEL'],
        fns['camera.menu.page.get'],
        fns['camera.menu.text.get'],
        res_info['site'],
        fmt_info['format_site'],
        fmt_info['format_mbr_site'],
        ptp_lookup_site,
        ptp_ops_site,
        nvm_info['write_block_site'],
        nvm_info['read_block_site'],
        nvm_info['erase_block_site'],
        bid0,
        bid0_sz,
        bid0_ram,
        port_table['fx_card_port_gate_0'][0],
        core_table['fx_native_module_loaded'][0],
        core_table['fx_native_load_owner_metadata'][0],
        len(artifacts['port_bin']),
        len(unwinds),
    )
    tail_bytes = CFG_TAIL_STRUCT.pack(
        len(info['routes']), routes_off,
        len(xip_chunks), xip_seeds_off,
        len(init_files), init_files_off,
        nor_ddr_code_va,
        iat_off,
        core_iat0_sym_off,
        core_table['fx_about_set_fenestra_easter_egg'][0],
        pt['MENU_STAY_SELECTOR'],
        ptp_session_site,
        1 if target.startswith('zr-') else 0,
    )
    hdr_full = head_bytes + b''.join(padded_unwinds) + tail_bytes
    if len(hdr_full) != 2824:
        raise AssertionError(f'FxQemuTargetConfig size mismatch: {len(hdr_full)} != 2824')
    payload[:2824] = hdr_full

    blob_path = work_dir / f'target_blob_{target}.bin'
    blob_path.write_bytes(payload)
    return blob_path


def run_qemu_target(
    artifacts: dict,
    bios_path: Path,
    rtos_elf: Path,
    work_dir: Path,
    *,
    firmware_path: Path | None = None,
    self_test_pa_only: bool = False,
) -> dict:
    """Execute one target's full 4-core SMP lifecycle on stock qemu-system-aarch64 -M virt."""
    t0 = time.monotonic()
    target = artifacts['target']
    blob_path = build_target_blob(artifacts, work_dir, self_test_pa_only=self_test_pa_only)

    qemu_args = [
        'timeout', '45',
        'qemu-system-aarch64',
        '-M', 'virt',
        '-cpu', 'cortex-a53',
        '-smp', '4',
        '-bios', to_runner_path(bios_path),
        '-m', '512M,slots=2,maxmem=48G',
        '-object', 'memory-backend-ram,id=expeed_ddr,size=256M',
        '-device', 'pc-dimm,id=dimm0,memdev=expeed_ddr,addr=0xa00000000',
    ]
    if not artifacts['synthetic'] and firmware_path is not None:
        # Load real stock ROM at EXPEED 7 SPI NOR physical address 0x40160000
        qemu_args += [
            '-device', f'loader,file={to_runner_path(firmware_path)},addr=0x40160000,force-raw=on',
        ]
    qemu_args += [
        '-device', f'loader,file={to_runner_path(blob_path)},addr=0x4cf00000,force-raw=on',
        '-device', f'loader,file={to_runner_path(rtos_elf)}',
        '-nic', 'none',
        '-nographic',
        '-semihosting',
    ]

    res = run_cmd(qemu_args, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(
            f'QEMU 4-core full-binary E2E failed for {target} (rc={res.returncode}):\n'
            f'STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}'
        )

    if self_test_pa_only:
        if 'QEMU_PA_NE_VA_NEGATIVE_CONTROL_OK' not in res.stdout:
            raise AssertionError(f'Missing PA!=VA negative control marker:\n{res.stdout}')
        return {'target': target, 'self_test_pa_ne_va': True}

    telemetry = None
    for line in res.stdout.splitlines():
        if line.startswith('QEMU_FULL_E2E_JSON: '):
            telemetry = json.loads(line[len('QEMU_FULL_E2E_JSON: '):])
            break
    if telemetry is None:
        raise RuntimeError(f'Missing QEMU_FULL_E2E_JSON telemetry for {target}:\n{res.stdout}')

    prof = pp.PROFILES[target]
    telemetry.update({
        'model': prof['model'],
        'version': prof['version'],
        'firmware_tag': pp.firmware_tag(prof['sha256']),
        'mode': 'synthetic-zero-firmware' if artifacts['synthetic'] else 'stock-rom-binary',
        'boot_bytes': len(artifacts['boot_bin']),
        'port_bytes': len(artifacts['port_bin']),
        'port_core_imports': artifacts['port_core_imports'],
        'loader_bytes': len(artifacts['loader_bin']),
        'elapsed_seconds': round(time.monotonic() - t0, 3),
    })
    return telemetry


def run_campaign(
    *,
    targets: list[str] | None = None,
    firmware_map: dict[str, Path] | None = None,
    synthetic: bool = False,
    require_all_targets: bool = False,
    self_test_pa_only: bool = False,
    work_dir: Path | None = None,
) -> dict:
    selected = list(targets) if targets else sorted(pp.PROFILES, key=lambda k: pp.PROFILES[k].get('order', 999))
    for t in selected:
        if t not in pp.PROFILES:
            raise ValueError(f'unknown target {t!r}')
    if not synthetic:
        fw_map = firmware_map or {}
        if require_all_targets and any(t not in fw_map for t in selected):
            missing = [t for t in selected if t not in fw_map]
            raise ValueError(f'missing stock firmware images for required targets: {missing}')
        selected = [t for t in selected if t in fw_map]
        if not selected:
            raise ValueError('no firmware images supplied (pass --firmware/--firmware-dir or --synthetic)')

    def _exec(base_tmp: Path) -> dict:
        core_dir = base_tmp / 'core'
        core_summary = bcf.build_core(core_dir, overwrite=True)
        bios_path, rtos_elf = build_micro_rtos_binaries(base_tmp / 'rtos')
        reports: dict[str, dict] = {}
        # Run strictly 1 QEMU guest at a time (4 SMP vCPUs per guest)
        for t in selected:
            t_dir = base_tmp / f'target_{t}'
            if synthetic:
                arts = b2e.build_synthetic_artifacts(t, core_dir, t_dir)
                fw_p = None
            else:
                assert firmware_map is not None
                fw_p = firmware_map[t]
                arts = b2e.build_real_rom_artifacts(t, fw_p, core_dir, t_dir)
            reports[t] = run_qemu_target(
                arts, bios_path, rtos_elf, base_tmp,
                firmware_path=fw_p, self_test_pa_only=self_test_pa_only,
            )
        return {
            'schema': 'fenestra.qemu-virt-full-binary-e2e/v1',
            'machine': 'qemu-system-aarch64 -M virt -cpu cortex-a53 -smp 4',
            'mode': 'synthetic-zero-firmware' if synthetic else 'stock-rom-binary',
            'core': core_summary,
            'targets': reports,
        }

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return _exec(work_dir)
    with tempfile.TemporaryDirectory(prefix='fx_qemu_e2e_', dir=default_tmp_root()) as td:
        return _exec(Path(td))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Run Fenestra v3 4-core ARMv8-A QEMU (-M virt) full-binary E2E.')
    ap.add_argument('--target', action='append', default=[], help='Specific target(s) to run (default: all 5).')
    ap.add_argument('--firmware', action='append', default=[], metavar='TARGET=PATH',
                    help='Stock firmware path (TARGET=PATH or auto-detected PATH; repeatable).')
    ap.add_argument('--firmware-dir', help='Directory to scan for stock firmware images by SHA-256.')
    ap.add_argument('--synthetic', action='store_true',
                    help='Run portable zero-firmware 4-core QEMU -M virt full-binary E2E.')
    ap.add_argument('--require-all-targets', action='store_true',
                    help='Fail closed unless all selected targets are verified.')
    ap.add_argument('--self-test-pa-ne-va', action='store_true',
                    help='Run rapid planted PA==VA hardware Data Abort negative control.')
    ap.add_argument('--json-out', help='Write machine-readable JSON E2E report to this path.')
    args = ap.parse_args(argv)

    fw_map = {} if args.synthetic else rom_audit.resolve_firmware_inputs(args.firmware, args.firmware_dir)
    report = run_campaign(
        targets=args.target or None,
        firmware_map=fw_map,
        synthetic=args.synthetic,
        require_all_targets=args.require_all_targets,
        self_test_pa_only=args.self_test_pa_ne_va,
    )
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(
        f"QEMU_VIRT_FULL_BINARY_E2E PASS: mode={report['mode']} "
        f"targets={len(report['targets'])} ({','.join(report['targets'])})"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
