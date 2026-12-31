"""Full-stack AArch64 binary system emulator for Fenestra v3 (BOOT.BIN + P_<TAG6>.BIN + .wlm/.nor).

Executes the actual linked production AArch64 binaries inside Unicorn ARM64:
  - Frozen Card Loader at 0x401fd000 (src/card_boot_entry.c + card_boot_native.c)
  - Shared PIE DDR Universal Core BOOT.BIN (FNB3 + FPI1, ABI v3)
  - Per-firmware PIE DDR Port P_<TAG6>.BIN (FNP1, ABI v3, 24-byte veneers at 0x401a0000)
  - Real compiled & packaged .wlm modules (ABI 1 EL0 Services + ABI 2 Native Resident INIT_ARRAY)
    and external FNOR .nor resource substitution overlays

Supports two modes with zero embedded local paths or copyrighted firmware bytes:
  1. Stock-ROM mode (--firmware <target>=<path>, --firmware-dir <dir>, or FENESTRA_FW_<TARGET>):
     Builds against and maps the real stock camera firmware payload at 0x40160000.
  2. Portable zero-firmware mode (--synthetic):
     Synthesizes clean target preimages from declarative targets/*.json metadata, links real PIE
     BOOT.BIN + P_<TAG6>.BIN + Loader + .wlm/.nor binaries, and executes the identical 6-phase
     hardware-architectural lifecycle for standalone CI / git-archive verification.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import argparse
import ctypes
import gc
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
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'emulation') not in sys.path:
    sys.path.insert(0, str(ROOT / 'emulation'))

import build_card_fenestra as bcf
import build_card_loader as bcl
import build_port_core as bpc
from card_payload import ADDRESS as ARENA_ADDRESS, CAPACITY as ARENA_CAPACITY, PIE_MAX_BYTES
from core_sources import CORE_SHARED_SOURCES, EMBEDDED_CORE_SOURCES, PORT_COMMON_SOURCES
from displaced import SITES as DISPLACED_SITES
from file_io import sha
from module_header import HEADER_FLAG_INIT_ARRAY
import native_font_sites as nfs
import native_ui_dispatch_sites as nuds
from nor_file import pack_nor
from pack_module import pack as pack_wlm, pack_nor_module
import platform_profiles as pp
from profile_registry import (
    builder_specs,
    card_format_specs,
    nor_cpu_profiles,
    nor_resource_profiles,
    nvm_guard_specs,
)
import verify_target_rom_contracts as rom_audit

BASE = pp.BASE
LOADER_ADDR = bcl.LOADER
CONTROL_ADDR = bcl.CONTROL
RESERVATION_END = bcl.RESERVATION_END
ALIAS_DEFAULT = 0x70000000
PAGE = 4096

DDR_MIN = 0xA00000000
DDR_MAX = 0xA40000000
HEAP_BASE = 0xA08000000
HEAP_SIZE = 0x02000000  # 32 MiB deterministic DDR heap
ROM_DDR_PA_BASE = 0xA10000000
ROM_DDR_MAX_SIZE = 0x08000000  # 128 MiB physical DDR backing for SOLID RO+EXEC pages
PAGE_ARRAY_BASE = 0xA07000000
PAGE_ARRAY_SIZE = 0x00100000
NVM_SCRATCH_BASE = 0xA06000000
NVM_SCRATCH_SIZE = 0x00400000  # 2x 2 MiB (FX_NVM_VIRTUAL_MAX_BLOCK_BYTES) scratch buffers
WORK_RAM_BASE = 0xA07200000
WORK_RAM_SIZE = 0x00300000
PTP_BUF_BASE = 0xA07600000
PTP_BUF_SIZE = 0x00100000  # 1 MiB dedicated host PTP buffer (>256 KiB payload)
FG_STACK_TOP = WORK_RAM_BASE + 0x00080000
HALT_ADDR = WORK_RAM_BASE + 0x001FE000
SVC_TRAMP_ADDR = WORK_RAM_BASE + 0x001FD000
HW_L1_ROOT_VA = WORK_RAM_BASE + 0x00200000
HW_POOL_BASE_VA = HW_L1_ROOT_VA + 0x1000

CNTFRQ_HZ = 62_500_000

# FxResult codes (include/fenestra.h:12-16)
FX_OK = 0
FX_ARGUMENT = 1
FX_STATE = 2
FX_CAPABILITY = 3
FX_BUDGET = 4
FX_BUSY = 5
FX_STALE = 6
FX_TIMEOUT = 7
FX_IO = 8
FX_BOUNDS = 9
FX_INTEGRITY = 10
FX_CLOSE = 11
FX_EMPTY = 12
FX_INTERRUPTED = 13

# Boot control stages (include/fenestra_boot_control.h)
FX_BOOT_STAGE_PORT_VALIDATE = 4
FX_BOOT_STAGE_PORT_COPY = 5
FX_BOOT_STAGE_PORT_INSTALL = 6
FX_BOOT_STAGE_COMPLETE = 8
FX_BOOT_GATE_COMMITTED = 32

# PTP constants (include/fenestra_ptp.h)
FX_PTP_HELLO = 0x95E0
FX_PTP_SUBMIT = 0x95E1
FX_PTP_FETCH = 0x95E2
FX_PTP_CONTROL = 0x95E3
FX_PTP_OK = 0
FX_PTP_UNSUPPORTED = 5
FX_PTP_STATUS = 1
FX_PTP_ECHO = 2
FX_PTP_DIAGNOSTICS = 3
FX_PTP_REGIONS = 4
FX_PTP_READ_REGION = 5
FX_PTP_LINUX_BRIDGE = 6
FX_PTP_RTOS_MONITOR = 7
FX_PTP_OBSERVATION = 8
FX_PTP_IDENTITY = 9
PTP_HW_CAPACITY = 262208  # 262144 B negotiated payload + 64 B headroom

# SDK capabilities (include/fenestra_services.h)
FX_SDK_QUERY = 1 << 16
FX_SDK_NATIVE = 1 << 19
FX_SDK_MENU = 1 << 20
FX_SDK_BINDING = 1 << 21


def _default_tmp_root() -> Path:
    for env_key in ('FENESTRA_TMP_DIR', 'FENESTRA_TMPDIR', 'TMPDIR', 'TEMP', 'TMP'):
        raw = os.environ.get(env_key, '').strip()
        if raw:
            p = Path(raw)
            p.mkdir(parents=True, exist_ok=True)
            return p
    fallback = Path(tempfile.gettempdir()) / 'fenestra-e2e'
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _analyze_prologue(words: list[int] | tuple[int, ...]) -> tuple[int, list[tuple[int, int]]]:
    """Parse an AArch64 prologue window: returns (final_sp_offset, [(reg_idx, offset_from_orig_sp), ...])."""
    cur_off = 0
    saved: list[tuple[int, int]] = []
    for w in words:
        # SUB SP, SP, #imm12{, LSL #12}
        if (w & 0xFF8003FF) == 0xD10003FF:
            imm12 = (w >> 10) & 0xFFF
            sh = (w >> 22) & 1
            cur_off -= imm12 << (12 if sh else 0)
        # Pre-indexed 64-bit GP STP Xt1, Xt2, [SP, #simm7]!
        elif (w & 0xFFC003E0) == 0xA98003E0:
            simm7 = (w >> 15) & 0x7F
            if simm7 & 0x40:
                simm7 -= 0x80
            cur_off += simm7 * 8
            saved.append((w & 0x1F, cur_off))
            saved.append(((w >> 10) & 0x1F, cur_off + 8))
        # Signed-offset 64-bit GP STP Xt1, Xt2, [SP, #simm7]
        elif (w & 0xFFC003E0) == 0xA90003E0:
            simm7 = (w >> 15) & 0x7F
            if simm7 & 0x40:
                simm7 -= 0x80
            base_off = cur_off + simm7 * 8
            saved.append((w & 0x1F, base_off))
            saved.append(((w >> 10) & 0x1F, base_off + 8))
        # Pre-indexed 32-bit GP STP Wt1, Wt2, [SP, #simm7]!
        elif (w & 0xFFC003E0) == 0x298003E0:
            simm7 = (w >> 15) & 0x7F
            if simm7 & 0x40:
                simm7 -= 0x80
            cur_off += simm7 * 4
        # Pre-indexed FP/SIMD STP Dt1/Qt1, Dt2/Qt2, [SP, #simm7]!
        elif (w & 0x3FC003E0) == 0x2D8003E0:
            opc = (w >> 30) & 3
            scale = 4 << opc
            simm7 = (w >> 15) & 0x7F
            if simm7 & 0x40:
                simm7 -= 0x80
            cur_off += simm7 * scale
        # Pre-indexed 64-bit GP STR Xt, [SP, #simm9]!
        elif (w & 0xFFE00FE0) == 0xF8000FE0:
            simm9 = (w >> 12) & 0x1FF
            if simm9 & 0x100:
                simm9 -= 0x200
            cur_off += simm9
            saved.append((w & 0x1F, cur_off))
        # Pre-indexed 32-bit GP STR Wt, [SP, #simm9]!
        elif (w & 0xFFE00FE0) == 0xB8000FE0:
            simm9 = (w >> 12) & 0x1FF
            if simm9 & 0x100:
                simm9 -= 0x200
            cur_off += simm9
        # Unsigned-offset 64-bit GP STR Xt, [SP, #uimm12]
        elif (w & 0xFFC003E0) == 0xF90003E0:
            uimm = ((w >> 10) & 0xFFF) * 8
            saved.append((w & 0x1F, cur_off + uimm))
    return cur_off, saved


def _recompute_port_crc32(buf: bytearray | bytes) -> int:
    return zlib.crc32(buf[16:], zlib.crc32(buf[:12])) & 0xFFFFFFFF


def _target_solid_and_nor_end(target: str, rom: bytes | None) -> tuple[int, int]:
    if rom is not None:
        layout = rom_audit.decode_layout(rom, pp.PROFILES[target]['nor_layout_offset'], BASE)
        [solid_end] = [r['mapped_end'] for r in layout if r['name'] == 'SOLID']
        return solid_end, layout[-1]['mapped_end']
    if target.startswith('zr-'):
        return 0x46400000, 0x48000000
    return 0x45980000, 0x48000000


def _target_dialog_addrs(target: str) -> tuple[int, int]:
    spec = builder_specs(ROOT)[target]
    if target.startswith('zr-'):
        am = spec['addr_map']
        return int(am['DIALOG_DESC']), int(am['DIALOG_ROWS'])
    if target.startswith('z9-'):
        return 0xA028BE460, 0x42E9B81C
    return 0xA028C17C0, 0x43B35004


def _target_modal_destructor(target: str) -> int:
    spec = builder_specs(ROOT)[target]
    if target.startswith('zr-'):
        return int(spec['addr_map']['RDR_TITLE_B'])
    if target.startswith('z9-'):
        return 0x40324BF0
    return 0x4033082C


def _target_ptp_profile_addrs(target: str) -> dict[str, int]:
    spec = builder_specs(ROOT)[target]
    if target.startswith('zr-'):
        am = spec['addr_map']
        return {
            'buf_fn': int(am['PTP_BUF_FN']),
            'len_fn': int(am['PTP_LEN_FN']),
            'hdr_fn': int(am['PTP_HDR_FN']),
            'send_fn': int(am['PTP_SEND_FN']),
            'recv_fn': int(am['PTP_RECV_FN']),
            'state_ptr': int(am['PTP_STATE_PTR']),
            'ops_buf': int(am['PTP_RESP_BUF']),
        }
    if target.startswith('z9-'):
        return {
            'buf_fn': 0x407E337C, 'len_fn': 0x407E33B8, 'hdr_fn': 0x407E3460,
            'send_fn': 0x407E346C, 'recv_fn': 0x407E375C,
            'state_ptr': 0xA04A756C4, 'ops_buf': 0xA04A75F48,
        }
    return {
        'buf_fn': 0x40831300, 'len_fn': 0x4083133C, 'hdr_fn': 0x408313E4,
        'send_fn': 0x408313F0, 'recv_fn': 0x408316C0,
        'state_ptr': 0xA04AFDA4C, 'ops_buf': 0xA04AFE2F0,
    }


def _target_ui_aux_fns(target: str) -> list[int]:
    """Collect all target-specific GUI/reader/layout/display/OpenVG/USB helper function VAs."""
    import re
    prof = pp.PROFILES[target]
    pt = prof['port']
    spec = builder_specs(ROOT)[target]
    rodata_vas = {
        pt.get('SETUP_HEADER', 0), pt.get('SETUP_ROWS', 0), pt.get('SETUP_EVENTS', 0),
        pt.get('MENU_NAV_TABLE', 0), pt.get('FONT_FALLBACK_DATA', 0), _target_dialog_addrs(target)[1],
    }
    addrs = [
        pt['GUI_LOCK_FN'], pt['GUI_UNLOCK_FN'], pt['GUI_CURRENT_PAGE'],
        pt['GUI_FIND_ROW'], pt['GUI_ROW_CHILD'], pt['GUI_MARK_DIRTY'],
        pt['GUI_COMPOSITOR_SUBMIT'], pt['MENU_NAVIGATE_GROUP'], pt['MENU_BACK_CALLBACK'],
        pt['FONT_LOCK_FN'], pt['FONT_UNLOCK_FN'], pt['FONT_SELECT_FN'],
        pt['FONT_PREPARE_FN'], pt['FONT_MEASURE_FN'], pt['FONT_SET_LAYOUT_FN'],
        *prof['functions'].values(),
    ]
    for k, v in spec.get('addr_map', {}).items():
        if isinstance(v, int) and 0x40160000 <= v < 0x42000000 and (v & 3) == 0 and not k.endswith('_CONT'):
            addrs.append(v)
    plat_dir = ROOT / spec['platform_dir']
    for c_path in plat_dir.glob('*.c'):
        for m in re.finditer(r'0x4[01][0-9a-fA-F]{6}(?![0-9a-fA-F])', c_path.read_text(encoding='utf-8')):
            v = int(m.group(0), 16)
            if (v & 3) == 0:
                addrs.append(v)
    return [a for a in dict.fromkeys(addrs) if a and a not in rodata_vas]


def build_synthetic_artifacts(target: str, core_dir: Path, out_dir: Path) -> dict:
    """Build genuine v3 P_<TAG6>.BIN and 0x401fd000 Frozen Card Loader using zero firmware bytes."""
    prof = pp.PROFILES[target]
    desc = pp.target_build_descriptor(target)
    spec = builder_specs(ROOT)[target]
    core, boot_payload = bcf.read_core(core_dir)
    solid_end, nor_end = _target_solid_and_nor_end(target, None)
    tag = pp.firmware_tag(prof['sha256'])
    boot_drive = prof.get('boot_drive', 'A')
    ddr_min, ddr_max = prof.get('ddr_range', (DDR_MIN, DDR_MAX))
    rec_id = desc.get('record_identity') or int(prof['sha256'][:8], 16)

    out_dir.mkdir(parents=True, exist_ok=True)
    bind_dir = out_dir / 'bindings'
    bind_dir.mkdir(exist_ok=True)

    # 1. Generate card_boot_profile.h + boot_trampoline.S + link real Frozen Card Loader at 0x401fd000
    [boot_site] = [addr for sym, addr in DISPLACED_SITES[target].items() if sym.endswith('_system_original')]
    probe, lookup, status = prof['card_boot_hooks']
    pt = prof['port']
    boot_fields = {k: prof['functions'][v] for k, v in bcl.NATIVE.items()}
    boot_fields.update(
        CREATE_2ND=pt['EVT_CREATE_2ND'], INIT_2ND=pt['EVT_INIT_2ND'],
        ALL_APP_READY=pt['EVT_ALL_APP_READY'], APP_READY_SYNC=pt['EVT_APP_READY_SYNC'],
        APP_READY=pt['EVT_APP_READY'], SHUTDOWN=pt['EVT_SHUTDOWN'], CARD_MOUNT=pt['EVT_CARD_MOUNT'],
        POWER_ON=pt.get('EVT_POWER_ON', pt['EVT_APP_READY'] + 1),
        CARD_INSERT=pt.get('EVT_CARD_INSERT', pt['EVT_CARD_MOUNT'] - 2),
        CARD_MOUNT_ERR=pt.get('EVT_CARD_MOUNT_ERR', pt['EVT_CARD_MOUNT'] + 1),
        DRIVE_INDEX=lookup, DRIVE_STATUS=status,
        MMU_CONTEXT=prof['tables']['rtos.mmu.context'][0],
    )
    app_sha_bytes = bytes.fromhex(prof['sha256'])
    mod_id_bytes = bytes.fromhex(prof['module_identity'])
    port_tag = pp.port_target_tag(target, prof['sha256'])
    boot_name = pp.boot_filename(prof['sha256'])
    first_boot_word = 0xA9BF7BFD  # stp x29, x30, [sp, #-16]!
    (out_dir / 'card_boot_profile.h').write_text(
        '#include <stdint.h>\n'
        + ''.join(f'#define FX_BOOT_{k} {v:#x}\n' for k, v in boot_fields.items())
        + f'#define FX_BOOT_DDR_MIN UINT64_C({ddr_min:#x})\n'
        + f'#define FX_BOOT_DDR_MAX UINT64_C({ddr_max:#x})\n'
        + f"#define FX_BOOT_DRIVE '{boot_drive}'\n"
        + f'#define FX_BOOT_TARGET "{port_tag}"\n'
        + f'#define FX_BOOT_PAYLOAD_PATH "{boot_drive}:\\\\FENESTRA\\\\{boot_name}"\n'
        + 'static const uint8_t fx_boot_application_sha[32]={'
        + ','.join(map(str, app_sha_bytes)) + '};\n',
        encoding='ascii',
    )
    e2e_fix = ROOT / 'tests/fixtures/e2e_v3'
    boot_tramp = out_dir / 'boot_trampoline.S'
    boot_tramp.write_text(
        (e2e_fix / 'boot_trampoline.S.tpl').read_text(encoding='ascii').format(
            first_boot_word=f'{first_boot_word:#x}',
        ),
        encoding='ascii',
    )
    loader_bin = bcl.link_loader(out_dir, boot_tramp, boot_site + 4)

    # 2. Generate declarative platform_port_profile.h + platform_bindings.h + debug_identity + displaced .inc
    port_version = prof.get('port_version', '1.0.0')
    port_author = prof.get('port_author', 'R3tr0ooo')
    port_copyright = prof.get('port_copyright', f'Copyright (c) 2026 {port_author}')
    port_hdr = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        f'#define FX_TARGET_TAG {json.dumps(tag)}',
        f'#define FX_TARGET_MODEL {json.dumps(prof["model"])}',
        f'#define FX_TARGET_VERSION {json.dumps(prof["version"])}',
        f'#define FX_TARGET_PORT_VERSION {json.dumps(port_version)}',
        f'#define FX_TARGET_PORT_AUTHOR {json.dumps(port_author)}',
        f'#define FX_TARGET_PORT_COPYRIGHT {json.dumps(port_copyright)}',
        '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, mod_id_bytes)) + '}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{boot_name}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{port_tag}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({prof["functions"]["camera.card.rename"]:#x})',
    ]
    for k, v in sorted(pt.items()):
        port_hdr.append(f'#define FX_PORT_{k} UINT64_C({v:#x})' if v >= 0x40000000 else f'#define FX_PORT_{k} {v}u')
    port_hdr.append('#endif')
    (bind_dir / 'platform_port_profile.h').write_text('\n'.join(port_hdr) + '\n', encoding='ascii')

    res_prof = nor_resource_profiles()[target]
    ncpu_prof = nor_cpu_profiles()[target]
    latched_entries = ','.join(
        f'{{{row["resource"]}u,0u,(uintptr_t)UINT64_C({row["slot"]:#x})}}'
        for row in res_prof.get('latched_slots', ())
    )
    origin = 0x40000000
    nor_len = nor_end - origin
    rom_bind: list[str] = []
    for fn_name, fn_addr in sorted(prof['functions'].items()):
        rom_bind.append(
            f'{{{json.dumps(fn_name)},FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fn_addr:#x}),{{0x1f,0x20,0x03,0xd5}}}},'
        )
    for tbl_name, (tbl_addr, tbl_sz) in sorted(prof['tables'].items()):
        rom_bind.append(
            f'{{{json.dumps(tbl_name)},FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,{tbl_sz},UINT64_C({tbl_addr:#x}),{{0}}}},'
        )
    dyn_bind: list[str] = list(rom_bind)
    dyn_bind.extend([
        '{"camera.ui.editor.page.build",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_editor_build,{0}},',
        '{"rtos.irq.mailbox",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_irq_mailbox,{0}},',
        '{"rtos.event.signal",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_event_signal,{0}},',
        '{"core.context",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_context,{0}},',
        '{"core.translation",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_translation,{0}},',
        '{"core.resources",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_account_resource,{0}},',
        '{"core.capacity",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_capacity_resource,{0}},',
    ])
    for pname in ('core.providers', 'core.streams', 'core.logs', 'core.time', 'core.self'):
        dyn_bind.append(f'{{"{pname}",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_extensions_resource,{{0}}}},')
    for dname, kind, abi, cap in (
        ('core.schedule', 'DEVICE', 'DEVICE', 'QUERY'),
        ('core.critical', 'DEVICE', 'DEVICE', 'NATIVE'),
        ('rtos.mappings', 'DEVICE', 'DEVICE', 'NATIVE'),
        ('rtos.events', 'DEVICE', 'DEVICE', 'NATIVE'),
        ('core.machine', 'DEVICE', 'DEVICE', 'NATIVE'),
        ('core.memory', 'DEVICE', 'DEVICE', 'MEMORY'),
        ('card.files', 'DEVICE', 'DEVICE', 'FILES'),
        ('core.hooks', 'HOOK', 'EVENTS', 'NATIVE'),
        ('core.tick', 'HOOK', 'EVENTS', 'QUERY'),
        ('core.services', 'DEVICE', 'DEVICE', 'BINDING'),
    ):
        dyn_bind.append(f'{{{json.dumps(dname)},FX_BIND_{kind},FX_CALL_{abi},1,0,FX_SDK_{cap},0,1,{{0}}}},')
    bind_tpl = (e2e_fix / 'platform_bindings.h.tpl').read_text(encoding='ascii')
    (bind_dir / 'platform_bindings.h').write_text(
        bind_tpl.format(
            origin=f'{origin:#x}',
            nor_len=f'{nor_len:#x}',
            mutex_slot=f'{DDR_MIN + 0x100:#x}',
            try_lock=f'{prof["functions"]["rtos.mutex.try-lock"]:#x}',
            unlock=f'{prof["functions"]["rtos.mutex.unlock"]:#x}',
            latched_entries=latched_entries or '{0u,0u,0u}',
            res_describe=f'{res_prof["describe"]:#x}',
            res_limit=res_prof['limit'],
            code_begin=f'{ncpu_prof.get("code_begin", 0x40200000):#x}',
            solid_end=f'{solid_end:#x}',
            latched_count=len(res_prof.get('latched_slots', ())),
            rom_bindings='\n'.join(rom_bind),
            dynamic_bindings='\n'.join(dyn_bind),
            app_sha_csv=','.join(map(str, app_sha_bytes)),
            mod_id_csv=','.join(map(str, mod_id_bytes)),
        ),
        encoding='ascii',
    )

    hdr_name = desc['debug_identity_header']
    arr_build, arr_app, arr_mod = spec['debug_identity_arrays']
    synth_build_id = hashlib.sha256(f'synth-v4:{target}'.encode('ascii')).digest()
    (out_dir / hdr_name).write_text(
        f'static const unsigned char {arr_build}[32]={{{",".join(map(str, synth_build_id))}}};\n'
        f'static const unsigned char {arr_app}[32]={{{",".join(map(str, app_sha_bytes))}}};\n'
        f'static const unsigned char {arr_mod}[32]={{{",".join(map(str, mod_id_bytes))}}};\n',
        encoding='ascii',
    )
    if target.startswith('zr-'):
        bpc.write_zr_gen_addrs(out_dir, target)

    for label, address in DISPLACED_SITES[target].items():
        words = (first_boot_word, 0xD503201F, 0xD503201F, 0xD503201F) if address == boot_site else (0xD503201F,) * 4
        raw16 = struct.pack('<4I', *words)
        (out_dir / f'{label}.inc').write_text('.byte ' + ','.join(map(str, raw16)) + '\n', encoding='ascii')

    # 3. Assemble synthetic route list + card_port_generated_data.h + card_port.S
    fmt_spec = dict(card_format_specs()[target])
    nvm_spec = dict(nvm_guard_specs()[target])
    nvm_masks = rom_audit.inspect_nvm_guard.__globals__['block_id_masks'](tuple(sorted(nvm_spec['block_ids'])))
    nvm_spec['masks'] = nvm_masks
    # Assign deterministic synthetic replay RAM slots inside WORK_RAM_BASE + 0x100000
    nvm_spec['replay_blocks'] = tuple(
        (bid, WORK_RAM_BASE + 0x100000 + idx * 0x100, 32)
        for idx, bid in enumerate(sorted(nvm_spec['block_ids'])[:8])
    )

    hooks = bpc.standard_core_hooks(target) if spec['mode'] == 'standard-core' else {
        **spec['menu_hooks'], **nuds.sites(target), **nfs.sites(target),
    }
    link_sites = set(nuds.sites(target)) | set(nfs.sites(target))
    base_routes = []
    synthetic_preimages: dict[int, int] = {}
    for site_va, sym_name in sorted(hooks.items()):
        is_link = site_va in link_sites
        if site_va == boot_site:
            pre_word = first_boot_word
        elif is_link:
            # Self-branch BL +0 (valid BL encoding 0x94000001 to next insn)
            pre_word = 0x94000001
        else:
            pre_word = 0xD65F03C0  # ret (accepted by original_flow_pie & safe no-op fallback)
        synthetic_preimages[site_va] = pre_word
        base_routes.append({
            'site': site_va,
            'symbol': sym_name,
            'link': is_link,
            'before': struct.pack('<I', pre_word).hex(),
        })

    z63_res = res_prof.get('layout') == 'z63'
    res_site1 = res_prof['getter'] + 16
    res_site2 = res_prof['getter2'] + (0x30 if z63_res else 0x34)
    res_site3 = res_prof['getter2'] + (0x3C if z63_res else 0x40)
    res_before1 = struct.pack('<I', 0x14000000 | (((res_prof['inner'] - res_site1) // 4) & 0x3FFFFFF)).hex()
    res_before2 = struct.pack('<I', 0x14000000 | (((res_prof['inner'] - res_site2) // 4) & 0x3FFFFFF)).hex()
    res_before3 = struct.pack('<I', 0x14000000 | (((res_prof['getter2_rom'] - res_site3) // 4) & 0x3FFFFFF)).hex()
    copy_sub_word = 0xF81C0FFE if z63_res else 0xA9BC7BFD  # str x30,[sp,#-0x40]! or stp x29,x30,[sp,#-0x40]!
    cw_word = 0xF81E0FFE if ncpu_prof.get('cw_layout') == 'z63' else 0xF81E0FF4
    mmu_unmap_word = 0xD101C3FF    # sub sp, sp, #0x70
    mmu_map_word = 0xD10283FF      # sub sp, sp, #0xa0
    mmu_protect_word = 0xD10203FF  # sub sp, sp, #0x80

    resource_dict = {
        'site': res_site1, 'before': res_before1,
        'site2': res_site2, 'before2': res_before2,
        'site3': res_site3, 'before3': res_before3,
        'inner': res_prof['inner'], 'getter2_rom': res_prof['getter2_rom'],
        'describe': res_prof['describe'],
        'copy_submit': res_prof['copy_submit'],
        'copy_submit_before': struct.pack('<I', copy_sub_word).hex(),
        'copy_xlate': res_prof['copy_xlate'],
        'copy_ram': (DDR_MIN, DDR_MAX),
        'copy_alt_ram': (DDR_MIN, DDR_MAX),
    }
    nor_cpu_dict = {
        'callback_wrapper': ncpu_prof['callback_wrapper'],
        'callback_wrapper_before': struct.pack('<I', cw_word).hex(),
        'mmu_unmap': ncpu_prof['mmu_unmap'],
        'mmu_unmap_before': struct.pack('<I', mmu_unmap_word).hex(),
        'mmu_map': ncpu_prof['mmu_map'],
        'mmu_map_before': struct.pack('<I', mmu_map_word).hex(),
        'mmu_protect': ncpu_prof['mmu_protect'],
        'mmu_protect_before': struct.pack('<I', mmu_protect_word).hex(),
        'mmu_translate': ncpu_prof['mmu_translate'],
        'mmu_attributes': ncpu_prof['mmu_attributes'],
        'mmu_invalidate': ncpu_prof['mmu_invalidate'],
        'spin_init': ncpu_prof['spin_init'],
        'spin_try': ncpu_prof['spin_try'],
        'spin_unlock': ncpu_prof['spin_unlock'],
        'mutex': ncpu_prof['mutex'],
        'event': ncpu_prof['event'],
        'callback': ncpu_prof['callback'],
        'mutex_lock': ncpu_prof['mutex_lock'],
        'mutex_try_lock': prof['functions']['rtos.mutex.try-lock'],
        'mutex_unlock': ncpu_prof['mutex_unlock'],
        'post': ncpu_prof['post'],
        'clear': ncpu_prof['clear'],
        'event_wait': ncpu_prof['event_wait'],
        'ram_range': (DDR_MIN, DDR_MAX),
        'code_begin': ncpu_prof.get('code_begin', 0x40200000),
    }
    extra_routes = [
        {'site': resource_dict['site'], 'symbol': 'fx_card_nor_pointer_gate', 'link': False, 'before': resource_dict['before']},
        {'site': resource_dict['site2'], 'symbol': 'fx_card_nor_pointer_gate', 'link': False, 'before': resource_dict['before2']},
        {'site': resource_dict['site3'], 'symbol': 'fx_card_nor_rom_pointer_gate', 'link': False, 'before': resource_dict['before3']},
        {'site': resource_dict['copy_submit'], 'symbol': 'fx_card_nor_copy_submit_gate', 'link': False, 'before': resource_dict['copy_submit_before']},
        {'site': nor_cpu_dict['callback_wrapper'], 'symbol': 'fx_card_nor_callback_gate', 'link': False, 'before': nor_cpu_dict['callback_wrapper_before']},
        {'site': nor_cpu_dict['mmu_unmap'], 'symbol': 'fx_card_nor_mmu_unmap_gate', 'link': False, 'before': nor_cpu_dict['mmu_unmap_before']},
        {'site': nor_cpu_dict['mmu_map'], 'symbol': 'fx_card_nor_mmu_map_gate', 'link': False, 'before': nor_cpu_dict['mmu_map_before']},
        {'site': nor_cpu_dict['mmu_protect'], 'symbol': 'fx_card_nor_mmu_protect_gate', 'link': False, 'before': nor_cpu_dict['mmu_protect_before']},
        {'site': fmt_spec['format_site'], 'symbol': 'fx_card_safe_format_gate', 'link': False, 'before': fmt_spec['format_before']},
        {'site': fmt_spec['format_mbr_site'], 'symbol': 'fx_card_safe_format_mbr_gate', 'link': False, 'before': fmt_spec['format_mbr_before']},
        {'site': nvm_spec['write_schema_site'], 'symbol': 'fx_card_nvm_write_schema_gate', 'link': False, 'before': nvm_spec['write_schema_before']},
        {'site': nvm_spec['read_schema_site'], 'symbol': 'fx_card_nvm_read_schema_gate', 'link': False, 'before': nvm_spec['read_schema_before']},
        {'site': nvm_spec['write_block_site'], 'symbol': 'fx_card_nvm_write_block_gate', 'link': False, 'before': nvm_spec['write_block_before']},
        {'site': nvm_spec['read_block_site'], 'symbol': 'fx_card_nvm_read_block_gate', 'link': False, 'before': nvm_spec['read_block_before']},
        {'site': nvm_spec['erase_block_site'], 'symbol': 'fx_card_nvm_erase_block_gate', 'link': False, 'before': nvm_spec['erase_block_before']},
    ]
    all_routes = sorted([*base_routes, *extra_routes], key=lambda r: r['site'])
    for row in all_routes:
        synthetic_preimages[row['site']] = int.from_bytes(bytes.fromhex(row['before']), 'little')

    plan_stub = {'target': target, 'application_sha256': prof['sha256'], 'routes': base_routes}
    info = {
        'target': target, 'resource': resource_dict, 'nor_cpu': nor_cpu_dict,
        'card_fmt': fmt_spec, 'nvm_guard': nvm_spec,
        'code_end': solid_end, 'nor_end': nor_end,
        'routes': all_routes,
        'protected': [(r['site'], r['site'] + 16) for r in all_routes],
    }
    card_port_s, card_port_specs_c, _dispatch_sym, _route_cnt = bcf.make_port_source(
        out_dir, plan_stub, core, None, boot_site, info=info,
    )

    # 4. Compile thin v4 Port-only objects (zero Core/common C runtime!) + IAT + link genuine v4 P_<TAG6>.BIN
    plat_dir = spec['platform_dir']
    port_sources = [f'{plat_dir}/{s}' for s in spec['platform_sources']]
    cc = shutil.which('clang')
    if not cc:
        raise RuntimeError('clang is required')
    extra_defs = ('-DFX_ZR_TARGET_GEN_HEADER=1',) if target.startswith('zr-') else ()

    def _compile_nat(idx_rel: tuple[int, str]) -> Path:
        idx, rel_src = idx_rel
        obj_p = out_dir / f'nat-{idx:03d}.o'
        src_p = ROOT / rel_src
        if src_p.suffix == '.S':
            cmd = [
                cc, '--target=aarch64-none-elf', *extra_defs,
                '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src/platform/common'),
                '-I', str(ROOT / plat_dir), '-I', str(bind_dir), '-I', str(out_dir),
                '-c', str(src_p), '-o', str(obj_p),
            ]
        else:
            opt = pp.native_optimization(rel_src)
            cmd = [
                cc, '--target=aarch64-none-elf', '-std=c11', opt, '-fpie', '-fvisibility=hidden',
                '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                '-DFX_CARD_NOR_REDIRECT=1', '-DFX_CARD_PORT_INPUTS=1',
                *extra_defs,
                '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                '-I', str(ROOT / 'src/platform/common'), '-I', str(ROOT / plat_dir),
                '-I', str(bind_dir), '-I', str(out_dir),
                '-c', str(src_p), '-o', str(obj_p),
            ]
        subprocess.run(cmd, cwd=ROOT, check=True, timeout=120)
        return obj_p

    with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as ex:
        native_objs = list(ex.map(_compile_nat, enumerate(port_sources)))

    port_c_objs = bcf.compile_pie_sources(
        out_dir, 'port',
        (card_port_s, card_port_specs_c),
        defines=('FX_CARD_PORT_INPUTS=1',),
    )
    all_objs = [*port_c_objs, *native_objs]
    iat_src, imported_syms = bcf.build_port_iat_source(out_dir, core['exports'], all_objs)
    iat_obj = bcf.compile_pie_sources(out_dir, 'iat', (iat_src,))
    pfx = spec['symbol_prefix']
    roots = [
        '--undefined=fx_port_services',
        '--undefined=fx_native_display_profile',
        '--undefined=fx_native_ui_dispatch_profile',
        '--undefined=fx_native_ptp_profile',
        '--undefined=fx_native_linux_profile',
        '--undefined=fx_native_rtos_profile',
        f'--undefined={pfx}_rtos_printf',
        f'--undefined={pfx}_menu_metadata',
        f'--undefined={pfx}_startup_metadata',
        f'--undefined={pfx}_ptp_metadata',
        '--undefined=fx_core_import_hashes',
        '--undefined=fx_core_iat',
    ]
    elf, pie, table = bcf.link_pie(
        out_dir, 'port', (*all_objs, *iat_obj), 'fx_card_port_install',
        flags=tuple(dict.fromkeys(roots)),
        tail_rx='__fx_core_code_begin = 0; __fx_core_code_end = .; __fx_c110_code_end = .;',
    )
    hashes_off = table['fx_core_import_hashes'][0] if imported_syms else 0
    iat_off = table['fx_core_iat'][0] if imported_syms else 0
    reloc_bytes = b''.join(struct.pack('<I', off) for off in pie['relocs'])
    patched = bytearray(pie['image']) + bytearray(reloc_bytes)
    struct.pack_into(
        '<8I', patched, 80,
        pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
        len(pie['image']), len(pie['relocs']),
        len(imported_syms), hashes_off, iat_off,
    )
    port_crc = _recompute_port_crc32(patched)
    struct.pack_into('<I', patched, 12, port_crc)
    port_image = bytes(patched)
    if len(port_image) > bcf.PORT_MAX_THIN_BYTES:
        raise AssertionError(f'synthetic thin Port {target} size {len(port_image)} > {bcf.PORT_MAX_THIN_BYTES}')
    if len(imported_syms) > bcf.PORT_MAX_THIN_IMPORTS:
        raise AssertionError(f'synthetic thin Port {target} imports {len(imported_syms)} > {bcf.PORT_MAX_THIN_IMPORTS}')

    return {
        'target': target,
        'synthetic': True,
        'boot_site': boot_site,
        'boot_bin': boot_payload,
        'port_bin': port_image,
        'port_core_imports': len(imported_syms),
        'loader_bin': loader_bin,
        'core_report': core,
        'core_table': bcf.symbols(core_dir / 'main.elf'),
        'port_table': table,
        'info': info,
        'synthetic_preimages': synthetic_preimages,
        'rom_bytes': None,
    }


def build_real_rom_artifacts(target: str, firmware_path: Path, core_dir: Path, out_dir: Path) -> dict:
    """Build production v4 P_<TAG6>.BIN and 0x401fd000 Frozen Card Loader from a real stock ROM."""
    prof, original = pp.load(target, firmware_path)
    core, boot_payload = bcf.read_core(core_dir)
    port_out = out_dir / 'port'
    loader_out = out_dir / 'loader'
    bcf.build_port(target, firmware_path, core_dir, port_out, overwrite=True)
    port_file = port_out / 'FENESTRA/PORTS' / (pp.port_target_tag(target, prof['sha256']) + '.BIN')
    port_image = port_file.read_bytes()
    port_table = bcf.symbols(port_out / 'port.elf')
    plan = json.loads((port_out / 'native/port-inputs.json').read_bytes())
    info = bcf._inspect_port_tables(plan, original)

    loader_out.mkdir(parents=True, exist_ok=True)
    boot_site, boot_tramp = bcl.native_inputs(target, prof, original, loader_out)
    loader_bin = bcl.link_loader(loader_out, boot_tramp, boot_site + 4)
    port_hdr = bcf.HEADER.unpack_from(port_image)
    return {
        'target': target,
        'synthetic': False,
        'boot_site': boot_site,
        'boot_bin': boot_payload,
        'port_bin': port_image,
        'port_core_imports': port_hdr[11],
        'loader_bin': loader_bin,
        'core_report': core,
        'core_table': bcf.symbols(core_dir / 'main.elf'),
        'port_table': port_table,
        'info': info,
        'synthetic_preimages': {},
        'rom_bytes': original,
    }


def build_test_wlm_packages(target: str, work_dir: Path, nor_patch_offset: int, orig_nor_bytes: bytes) -> dict:
    """Compile and pack real AArch64 ABI-1 EL0, ABI-2 Native Resident INIT_ARRAY, and .nor modules."""
    cc = shutil.which('clang')
    ld = shutil.which('ld.lld')
    if not cc or not ld:
        raise RuntimeError('clang and ld.lld are required')
    prof = pp.PROFILES[target]
    target_mod_id = bytes.fromhex(prof['module_identity'])
    target_app_sha = bytes.fromhex(prof['sha256'])
    wdir = work_dir / f'wlms_{target}'
    wdir.mkdir(parents=True, exist_ok=True)

    e2e_fix = ROOT / 'tests/fixtures/e2e_v3'

    # 1. Native Resident (ABI 2) with .init_array constructor proof
    res_c = e2e_fix / 'res_init.c'
    res_ld = e2e_fix / 'res.ld'
    res_o, res_elf = wdir / 'res.o', wdir / 'res.elf'
    subprocess.run([
        cc, '--target=aarch64-none-elf', '-std=c11', '-O1', '-fpie', '-ffreestanding', '-fno-builtin',
        '-mgeneral-regs-only', '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-c', str(res_c), '-o', str(res_o),
    ], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(res_ld), str(res_o), '-o', str(res_elf),
    ], check=True, timeout=60)
    res_wlm = pack_wlm(
        res_elf.read_bytes(), target_mod_id, FX_SDK_QUERY | FX_SDK_NATIVE,
        entry_abi=2, header_flags=HEADER_FLAG_INIT_ARRAY,
    )

    # 2. Healthy EL0 Services daemon (ABI 1): configures FX_MODULE_SERVICE on first call, polls events, finishes on STOP
    el0_c = e2e_fix / 'el0_good.c'
    el0_ld = e2e_fix / 'el0.ld'
    el0_o, el0_elf = wdir / 'el0_good.o', wdir / 'el0_good.elf'
    subprocess.run([
        cc, '--target=aarch64-none-elf', '-std=c11', '-O1', '-fpie', '-ffreestanding', '-fno-builtin',
        '-mgeneral-regs-only', '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'), '-c', str(el0_c), '-o', str(el0_o),
    ], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(el0_ld), str(el0_o), '-o', str(el0_elf),
    ], check=True, timeout=60)
    el0_good_wlm = pack_wlm(el0_elf.read_bytes(), target_mod_id, FX_SDK_QUERY, entry_abi=1)

    # 3. Faulting EL0 Services module (ABI 1): executes unauthorized SVC #0xDEAD from EL0
    bad_s = e2e_fix / 'el0_bad.S'
    bad_o, bad_elf = wdir / 'el0_bad.o', wdir / 'el0_bad.elf'
    subprocess.run([cc, '--target=aarch64-none-elf', '-c', str(bad_s), '-o', str(bad_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-z', 'max-page-size=4096',
        '-T', str(el0_ld), str(bad_o), '-o', str(bad_elf),
    ], check=True, timeout=60)
    el0_bad_wlm = pack_wlm(bad_elf.read_bytes(), target_mod_id, FX_SDK_QUERY, entry_abi=1)

    # 4. External FNOR .nor resource patch + pure NOR-patch .wlm
    nor_replacement = b'FENESTRA_NOR_OK!'
    patch_nor = pack_nor(target_app_sha, [(nor_patch_offset, nor_replacement, orig_nor_bytes)])
    nor_mod_wlm = pack_nor_module(
        target_mod_id, [{'path': 'PATCH.NOR', 'sha256': hashlib.sha256(patch_nor).digest()}],
        capabilities=FX_SDK_QUERY | FX_SDK_BINDING | FX_SDK_NATIVE,
    )

    return {
        'res_init.wlm': res_wlm,
        'el0_good.wlm': el0_good_wlm,
        'el0_bad.wlm': el0_bad_wlm,
        'nor_mod.wlm': nor_mod_wlm,
        'PATCH.NOR': patch_nor,
        'nor_replacement': nor_replacement,
    }


class FullBinaryUnicornVM:
    """Hardware-architectural Unicorn ARM64 system VM for Loader + BOOT.BIN + P_*.BIN + .wlm/.nor."""

    def __init__(self, artifacts: dict, *, solid_xip: bool = False) -> None:
        import unicorn as uc_mod
        import unicorn.arm64_const as a64
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

        self._uc_mod = uc_mod
        self._a64 = a64
        self._cs = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        self.artifacts = artifacts
        self.solid_xip = solid_xip
        self.target: str = artifacts['target']
        self.synthetic: bool = artifacts['synthetic']
        self.prof: dict = pp.PROFILES[self.target]
        self.port: dict = self.prof['port']
        self.info: dict = artifacts['info']
        self.boot_site: int = artifacts['boot_site']
        self.solid_end, self.nor_end = _target_solid_and_nor_end(self.target, artifacts['rom_bytes'])

        self.uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        self.uc.reg_write(a64.UC_ARM64_REG_PSTATE, 0x3C5)  # EL1h (CurrentEL == 4, DAIF masked)
        self.uc.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
        self.uc.reg_write(a64.UC_ARM64_REG_MAIR_EL1, 0xFF)
        self.uc.reg_write(a64.UC_ARM64_REG_TTBR0_EL1, HW_L1_ROOT_VA)
        self.uc.reg_write(a64.UC_ARM64_REG_VBAR_EL1, WORK_RAM_BASE + 0x001F0000)
        self._virt_sysregs: dict[str, int] = {
            'tcr': 0x200803519,
            'mmfr0': 2,
            'mair': 0xFF,
            'sctlr': 0x30C5183D,
        }

        # Virtual MMU state: va_page -> (pa_page, prot_mask)
        # prot_mask: 1=READ, 2=WRITE, 4=EXEC
        self._uc_mapped: set[int] = set()
        self._mmu: dict[int, tuple[int, int]] = {}
        self._hw_pt_synced: dict[int, int] = {}
        self._hw_pool_next_idx = 2  # pool page 0 = L2[0x40000000..0x80000000), page 1 = L3[0x40000000..0x40200000)
        self._dirty_rom_vas: set[int] = set()
        self._at_hooked_pages: set[int] = set()
        self._eret_pcs: set[int] = set()
        self._traps: dict[int, tuple[str, object]] = {}

        # Deterministic virtual generic timer (62.5 MHz)
        self.virtual_ticks = CNTFRQ_HZ * 10

        # EL0 hypervisor gate state & page-table audit stats
        self._in_el0 = False
        self._saved_sp_el1 = 0
        self.el0_entries_verified = 0
        self.el0_pt_checks_passed = 0

        # DDR heap & OOM fault injection
        self.heap_ptr = HEAP_BASE
        self.live_allocs: dict[int, int] = {}
        self.fail_alloc_on_call: int = 0  # 1-based allocator call index to fail
        self.fail_next_alloc_min: int = 0
        self.alloc_call_count = 0
        self.core_runtime_addrs: list[int] = []

        # Virtual PrFILE2 filesystem (case-insensitive uppercase paths)
        self.card_mounted = True
        self.card_mount_pending = False
        self.card_files: dict[str, bytes] = {}
        self.card_dirs: set[str] = {'A:', 'A:\\FENESTRA', 'A:\\FENESTRA\\PORTS'}
        self._fds: dict[int, tuple[str, int, bool]] = {}
        self._dir_fds: dict[int, tuple[list[tuple[str, int, int]], int]] = {}
        self._next_fd = 16
        self.stock_format_passthrough_calls = 0
        self.internal_nor_nvm_writes = 0

        # GUI / Reader / PTP runtime state
        self.current_gui_page: int = 0
        self.fail_next_text_measure = False
        self.ptp_tx_payloads: list[bytes] = []
        self.ptp_last_resp_code: int = 0
        self.ptp_incoming_hdr: bytes = b''
        self.ptp_payload_addr = PTP_BUF_BASE
        self.ptp_incoming_addr = PTP_BUF_BASE + 0x00080000

        # Cooperative RTOS tasks
        self.bg_tasks: list[dict] = []
        self._in_bg = False
        self._step_bg_on_delay = False
        self._fg_yielded = False
        self._next_pc_override: int | None = None
        self._pending_host_op = None
        self._next_event_id = 2
        self._yield_bg_ret = 0

        self._init_address_space_and_rom()
        self._init_stock_ram_and_gui()
        self._install_hypervisor_traps()
        self.uc.hook_add(uc_mod.UC_HOOK_INTR, self._on_intr)

    def _ensure_uc_pages(self, addr: int, size: int, prot: int = 7) -> None:
        uc_mod = self._uc_mod
        start = addr & ~0xFFF
        end = (addr + size + 0xFFF) & ~0xFFF
        p = start
        while p < end:
            if p in self._uc_mapped:
                self.uc.mem_protect(p, PAGE, prot)
                p += PAGE
                continue
            run_s = p
            while p < end and p not in self._uc_mapped:
                self._uc_mapped.add(p)
                p += PAGE
            self.uc.mem_map(run_s, p - run_s, prot)

    def _map_mmu(self, va: int, size: int, pa: int, prot: int) -> None:
        self._ensure_uc_pages(va, size, prot)
        for off in range(0, (size + 0xFFF) & ~0xFFF, PAGE):
            self._mmu[(va + off) & ~0xFFF] = ((pa + off) & ~0xFFF, prot)

    def _apply_pa_mapping(self, va: int, length: int, pa: int, prot: int) -> None:
        uc_mod = self._uc_mod
        for off in range(0, (length + 0xFFF) & ~0xFFF, PAGE):
            src_pa = (pa + off) & ~0xFFF
            dst_va = (va + off) & ~0xFFF
            if HEAP_BASE <= src_pa < HEAP_BASE + HEAP_SIZE and dst_va != src_pa:
                if dst_va in self._uc_mapped:
                    self._uc_mapped.remove(dst_va)
                    self.uc.mem_unmap(dst_va, PAGE)
                host_ptr = self._heap_host_ptr + (src_pa - HEAP_BASE)
                self.uc.mem_map_ptr(dst_va, PAGE, prot, host_ptr)
                self._uc_mapped.add(dst_va)
                self._mmu[dst_va] = (src_pa, prot)
                if prot & uc_mod.UC_PROT_EXEC:
                    raw_code = bytes(self.uc.mem_read(dst_va, PAGE))
                    patched_code = self._instrument_code_span(dst_va, raw_code, trap_eret=(dst_va >= DDR_MIN))
                    if patched_code != raw_code:
                        self.uc.mem_write(dst_va, patched_code)
                continue
            if ROM_DDR_PA_BASE <= src_pa < ROM_DDR_PA_BASE + self._rom_buf_size and dst_va != src_pa:
                if dst_va in self._uc_mapped:
                    self._uc_mapped.remove(dst_va)
                    self.uc.mem_unmap(dst_va, PAGE)
                rom_off = src_pa - ROM_DDR_PA_BASE
                host_ptr = self._rom_host_ptr + rom_off
                self.uc.mem_map_ptr(dst_va, PAGE, prot, host_ptr)
                self._uc_mapped.add(dst_va)
                self._mmu[dst_va] = (src_pa, prot)
                self._dirty_rom_vas.add(BASE + rom_off)
                continue
            if src_pa in self._uc_mapped and src_pa != dst_va:
                data = bytes(self.uc.mem_read(src_pa, PAGE))
                self._ensure_uc_pages(dst_va, PAGE, uc_mod.UC_PROT_ALL)
                self.uc.mem_write(dst_va, data)
            else:
                self._ensure_uc_pages(dst_va, PAGE, prot)
            if prot & uc_mod.UC_PROT_EXEC:
                raw_code = bytes(self.uc.mem_read(dst_va, PAGE))
                patched_code = self._instrument_code_span(dst_va, raw_code, trap_eret=(dst_va >= DDR_MIN))
                if patched_code != raw_code:
                    self.uc.mem_write(dst_va, patched_code)
            self._map_mmu(dst_va, PAGE, src_pa, prot)

    def _prot_to_arm64_pte(self, pa: int, prot: int, *, level3: bool = True) -> int:
        # MAIR idx 0 = 0xFF (WBWA), AF=1 (bit 10), SH=3 (bits 9:8), AP[2]=1 if RO (bit 7), UXN=1 (bit 54), PXN=1 if !EXEC (bit 53)
        desc = (pa & 0x0000FFFFFFFFF000) | (1 << 10) | (3 << 8) | (1 << 54) | (3 if level3 else 1)
        if not (prot & self._uc_mod.UC_PROT_WRITE):
            desc |= (1 << 7)
        if not (prot & self._uc_mod.UC_PROT_EXEC):
            desc |= (1 << 53)
        return desc

    def _arm64_pte_to_prot(self, desc: int) -> int:
        uc_mod = self._uc_mod
        prot = uc_mod.UC_PROT_READ
        if not (desc & (1 << 7)):
            prot |= uc_mod.UC_PROT_WRITE
        if not (desc & (1 << 53)):
            prot |= uc_mod.UC_PROT_EXEC
        return prot

    def _init_hw_kernel_pagetables(self) -> None:
        # L1[1] -> [0x40000000, 0x80000000) via L2 table at HW_POOL_BASE_VA
        # L1[40] -> [0xA00000000, 0xA40000000) 1 GiB RW NX DDR block
        l2_va = HW_POOL_BASE_VA
        l3_0_va = HW_POOL_BASE_VA + 0x1000
        self._w64(HW_L1_ROOT_VA + 1 * 8, l2_va | 3)
        rw_nx = self._uc_mod.UC_PROT_READ | self._uc_mod.UC_PROT_WRITE
        self._w64(HW_L1_ROOT_VA + 40 * 8, self._prot_to_arm64_pte(0xA00000000, rw_nx, level3=False))
        # L2[0] ([0x40000000, 0x40200000)) pre-split to L3 at l3_0_va; L2[1..63] ([0x40200000, 0x48000000)) 2 MiB blocks
        self._w64(l2_va + 0, l3_0_va | 3)
        rx_prot = self._uc_mod.UC_PROT_READ | self._uc_mod.UC_PROT_EXEC
        for pg_i in range(512):
            va = 0x40000000 + pg_i * PAGE
            pa, prot = self._mmu.get(va, (va, rx_prot))
            pte = self._prot_to_arm64_pte(pa, prot, level3=True)
            self._w64(l3_0_va + pg_i * 8, pte)
            self._hw_pt_synced[va] = pte
        for blk_i in range(1, 64):
            va = 0x40000000 + blk_i * 0x200000
            pa = va if self.solid_xip else (ROM_DDR_PA_BASE + (va - BASE))
            self._w64(l2_va + blk_i * 8, self._prot_to_arm64_pte(pa, rx_prot, level3=False))

    def _mirror_ctx_to_hw_pt(self, va: int, length: int) -> None:
        """Keep HW_L1_ROOT_VA L2/L3 entries for [0x40000000, 0x48000000) consistent with stock CTX_MAP/UNMAP/PROTECT."""
        l2_va = HW_POOL_BASE_VA
        start = max(0x40000000, va & ~0xFFF)
        end = min(0x48000000, (va + length + 0xFFF) & ~0xFFF)
        for pg in range(start, end, PAGE):
            l2_idx = (pg - 0x40000000) >> 21
            l2e = self._r64(l2_va + l2_idx * 8)
            if (l2e & 3) == 1:
                if self._hw_pool_next_idx >= 158:
                    return
                new_l3 = HW_POOL_BASE_VA + self._hw_pool_next_idx * PAGE
                bit_idx = self._hw_pool_next_idx
                self._hw_pool_next_idx += 1
                b_addr = self.mmu_ctx_va + 0x14 + (bit_idx // 8)
                cur_b = self.uc.mem_read(b_addr, 1)[0]
                self.uc.mem_write(b_addr, bytes([cur_b | (1 << (bit_idx & 7))]))
                blk_pa = l2e & 0x0000FFFFFFE00000
                blk_prot = self._arm64_pte_to_prot(l2e)
                for k in range(512):
                    sub_va = 0x40000000 + (l2_idx << 21) + k * PAGE
                    sub_pa, sub_prot = self._mmu.get(sub_va, (blk_pa + k * PAGE, blk_prot))
                    sub_pte = self._prot_to_arm64_pte(sub_pa, sub_prot, level3=True)
                    self._w64(new_l3 + k * 8, sub_pte)
                    self._hw_pt_synced[sub_va] = sub_pte
                self._w64(l2_va + l2_idx * 8, new_l3 | 3)
                l3_va = new_l3
            elif (l2e & 3) == 3:
                l3_va = l2e & 0x0000FFFFFFFFF000
            else:
                continue
            l3_idx = (pg >> 12) & 0x1FF
            ent = self._mmu.get(pg)
            new_pte = 0 if ent is None else self._prot_to_arm64_pte(ent[0], ent[1], level3=True)
            self._w64(l3_va + l3_idx * 8, new_pte)
            self._hw_pt_synced[pg] = new_pte

    def _sync_hw_l3_tables(self) -> None:
        """Scan split L3 tables under L1[1] ([0x40000000, 0x48000000)) and apply any direct guest PTE updates."""
        l2_va = HW_POOL_BASE_VA
        for l2_idx in range(64):
            l2e = self._r64(l2_va + l2_idx * 8)
            if (l2e & 3) != 3:
                continue
            l3_pa = l2e & 0x0000FFFFFFFFF000
            if l3_pa not in self._uc_mapped:
                continue
            raw = self.uc.mem_read(l3_pa, PAGE)
            ptes = struct.unpack('<512Q', raw)
            base_2m = 0x40000000 + (l2_idx << 21)
            for k, pte in enumerate(ptes):
                va = base_2m + (k << 12)
                prev = self._hw_pt_synced.get(va)
                if prev == pte:
                    continue
                self._hw_pt_synced[va] = pte
                if (pte & 3) == 0:
                    self._unmap_mmu(va, PAGE)
                elif (pte & 3) == 3:
                    pa = pte & 0x0000FFFFFFFFF000
                    prot = self._arm64_pte_to_prot(pte)
                    self._apply_pa_mapping(va, PAGE, pa, prot)
        self._flush_dirty_rom_tbs()

    def _flush_dirty_rom_tbs(self) -> None:
        if not self._dirty_rom_vas:
            return
        ctl_rm = getattr(self.uc, 'ctl_remove_cache', None)
        if ctl_rm is not None:
            for orig_va in list(self._dirty_rom_vas):
                ctl_rm(orig_va, orig_va + PAGE)
        self._dirty_rom_vas.clear()

    def _unmap_mmu(self, va: int, size: int) -> None:
        for off in range(0, (size + 0xFFF) & ~0xFFF, PAGE):
            pg = (va + off) & ~0xFFF
            self._mmu.pop(pg, None)
            if pg in self._uc_mapped:
                self._uc_mapped.remove(pg)
                self.uc.mem_unmap(pg, PAGE)
        self._flush_dirty_rom_tbs()

    def _unwind_prologue(self, u, spec: tuple[int, list[tuple[int, int]]]) -> None:
        a64 = self._a64
        cur_off, saved = spec
        orig_sp = u.reg_read(a64.UC_ARM64_REG_SP) - cur_off
        for r_idx, rel_off in saved:
            if 19 <= r_idx <= 30:
                val = self._r64(orig_sp + rel_off)
                if r_idx == 29:
                    rid = a64.UC_ARM64_REG_FP
                elif r_idx == 30:
                    rid = a64.UC_ARM64_REG_LR
                else:
                    rid = getattr(a64, f'UC_ARM64_REG_X{r_idx}')
                u.reg_write(rid, val)
        u.reg_write(a64.UC_ARM64_REG_SP, orig_sp)

    def _map_rom_span(self, va: int, size: int, prot: int) -> None:
        start = va & ~0xFFF
        end = (va + size + 0xFFF) & ~0xFFF
        aligned_sz = end - start
        if self.solid_xip:
            self._map_mmu(start, aligned_sz, start, prot)
            return
        p = start
        while p < end:
            # Keep 0x401a0000..0x401fd000 and 0x401ff000 on cold non-DDR XIP PAs!
            if (ARENA_ADDRESS <= p < LOADER_ADDR) or p == CONTROL_ADDR:
                run_e = min(end, LOADER_ADDR if p < LOADER_ADDR else (CONTROL_ADDR + PAGE))
                self._map_mmu(p, run_e - p, p, prot)
                p = run_e
                continue
            if p in self._uc_mapped:
                run_s = p
                while p < end and p in self._uc_mapped and not ((ARENA_ADDRESS <= p < LOADER_ADDR) or p == CONTROL_ADDR):
                    self._mmu[p] = (ROM_DDR_PA_BASE + (p - BASE), prot)
                    p += PAGE
                self.uc.mem_protect(run_s, p - run_s, prot)
            else:
                run_s = p
                while p < end and p not in self._uc_mapped and not ((ARENA_ADDRESS <= p < LOADER_ADDR) or p == CONTROL_ADDR):
                    self._uc_mapped.add(p)
                    self._mmu[p] = (ROM_DDR_PA_BASE + (p - BASE), prot)
                    p += PAGE
                self.uc.mem_map_ptr(run_s, p - run_s, prot, self._rom_host_ptr + (run_s - BASE))

    def _w16(self, addr: int, val: int) -> None:
        self.uc.mem_write(addr, struct.pack('<H', val & 0xFFFF))

    def _w32(self, addr: int, val: int) -> None:
        self.uc.mem_write(addr, struct.pack('<I', val & 0xFFFFFFFF))

    def _w64(self, addr: int, val: int) -> None:
        self.uc.mem_write(addr, struct.pack('<Q', val & 0xFFFFFFFFFFFFFFFF))

    def _r16(self, addr: int) -> int:
        return struct.unpack('<H', self.uc.mem_read(addr, 2))[0]

    def _r32(self, addr: int) -> int:
        return struct.unpack('<I', self.uc.mem_read(addr, 4))[0]

    def _r64(self, addr: int) -> int:
        return struct.unpack('<Q', self.uc.mem_read(addr, 8))[0]

    def _read_cstr(self, addr: int, limit: int = 256) -> str:
        raw = bytes(self.uc.mem_read(addr, limit))
        idx = raw.find(0)
        return raw[:idx if idx >= 0 else limit].decode('latin-1')

    def _instrument_code_span(self, base_va: int, code_bytes: bytes, *, trap_eret: bool = False) -> bytes:
        """Attach AT S1E1* + CNTPCT_EL0 instruction hooks, and optionally trap ERET for EL0 gate."""
        uc_mod = self._uc_mod
        a64 = self._a64
        patched = bytearray(code_bytes)
        at_opcodes = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)

        for off in range(0, len(patched) - 3, 4):
            pc = base_va + off
            pg = pc & ~0xFFF
            w = struct.unpack_from('<I', patched, off)[0]
            if trap_eret and w == 0xD69F03E0:
                self._eret_pcs.add(pc)
                struct.pack_into('<I', patched, off, 0xD421FFC0)  # brk #0xffe
                continue
            if pg in self._at_hooked_pages:
                continue
            if (w & 0xFFFFFFE0) in at_opcodes:
                rt = w & 0x1F
                is_write = (w & 0xFFFFFFE0) in (0xD5087820, 0xD5087860)
                rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
                struct.pack_into('<I', patched, off, 0xD503201F)  # nop (emulated at pc)

                def _on_at(u, address, size, ud, _r=rid, _wr=is_write):
                    va_q = u.reg_read(_r) if _r is not None else 0
                    entry = self._mmu.get(va_q & ~0xFFF)
                    if entry is None or (_wr and not (entry[1] & 2)):
                        u.reg_write(a64.UC_ARM64_REG_PAR_EL1, 1)
                    else:
                        u.reg_write(a64.UC_ARM64_REG_PAR_EL1, (0xFF << 56) | entry[0])

                self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_at, begin=pc, end=pc)
            elif (w & 0xFFFFFFE0) == 0xD53BE000:  # mrs Xt, cntfrq_el0
                rt = w & 0x1F
                struct.pack_into('<I', patched, off, 0xD503201F)  # nop (emulated at pc)
                if rt < 31:
                    rid = getattr(a64, f'UC_ARM64_REG_X{rt}')

                    def _on_frq(u, address, size, ud, _r=rid):
                        u.reg_write(_r, CNTFRQ_HZ)

                    self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_frq, begin=pc, end=pc)
            elif (w & 0xFFFFFFE0) == 0xD53BE020:  # mrs Xt, cntpct_el0
                rt = w & 0x1F
                struct.pack_into('<I', patched, off, 0xD503201F)  # nop (emulated at pc)
                if rt < 31:
                    rid = getattr(a64, f'UC_ARM64_REG_X{rt}')

                    def _on_cnt(u, address, size, ud, _r=rid):
                        self.virtual_ticks += 625  # +10 us per poll
                        u.reg_write(_r, self.virtual_ticks)

                    self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_cnt, begin=pc, end=pc)
            elif (w & 0xFFFFFFE0) in (0xD5382040, 0xD5380700, 0xD538A200, 0xD5381000):  # mrs Xt, tcr/mmfr0/mair/sctlr_el1
                rt = w & 0x1F
                reg_key = {0xD5382040: 'tcr', 0xD5380700: 'mmfr0', 0xD538A200: 'mair', 0xD5381000: 'sctlr'}[w & 0xFFFFFFE0]
                struct.pack_into('<I', patched, off, 0xD503201F)
                if rt < 31:
                    rid = getattr(a64, f'UC_ARM64_REG_X{rt}')

                    def _on_mrs_sysreg(u, address, size, ud, _r=rid, _k=reg_key):
                        u.reg_write(_r, self._virt_sysregs[_k])

                    self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_mrs_sysreg, begin=pc, end=pc)
            elif (w & 0xFFFFFFE0) in (0xD5182040, 0xD518A200, 0xD5181000):  # msr tcr/mair/sctlr_el1, Xt
                rt = w & 0x1F
                reg_key = {0xD5182040: 'tcr', 0xD518A200: 'mair', 0xD5181000: 'sctlr'}[w & 0xFFFFFFE0]
                struct.pack_into('<I', patched, off, 0xD503201F)
                rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None

                def _on_msr_sysreg(u, address, size, ud, _r=rid, _k=reg_key):
                    self._virt_sysregs[_k] = u.reg_read(_r) if _r is not None else 0

                self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_msr_sysreg, begin=pc, end=pc)
            elif (w & 0xFFF8F000) == 0xD5088000:  # tlbi * (sync direct hardware L3 PTE writes outside emu_start)
                struct.pack_into('<I', patched, off, 0xD503201F)

                def _on_tlbi(u, address, size, ud, _next=pc + 4):
                    self._pending_host_op = self._sync_hw_l3_tables
                    self._next_pc_override = _next
                    u.emu_stop()

                self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_tlbi, begin=pc, end=pc)

        for off in range(0, len(patched), PAGE):
            self._at_hooked_pages.add((base_va + off) & ~0xFFF)
        return bytes(patched)

    def _init_address_space_and_rom(self) -> None:
        uc_mod = self._uc_mod
        # Map 32 MiB physical DDR heap backed by a host ctypes buffer for zero-hook hardware PA aliasing
        self._heap_buf = (ctypes.c_uint8 * HEAP_SIZE)()
        self._heap_host_ptr = ctypes.addressof(self._heap_buf)
        self.uc.mem_map_ptr(HEAP_BASE, HEAP_SIZE, uc_mod.UC_PROT_ALL, self._heap_host_ptr)
        for off in range(0, HEAP_SIZE, PAGE):
            pg = HEAP_BASE + off
            self._uc_mapped.add(pg)
            self._mmu[pg] = (pg, uc_mod.UC_PROT_ALL)

        rom = self.artifacts['rom_bytes']
        rom_span = ((len(rom) + 0xFFF) & ~0xFFF) if rom is not None else (self.nor_end - BASE)
        self._rom_buf_size = max(rom_span, self.nor_end - BASE)
        self._rom_buf = (ctypes.c_uint8 * self._rom_buf_size)()
        self._rom_host_ptr = ctypes.addressof(self._rom_buf)

        self._map_mmu(NVM_SCRATCH_BASE, NVM_SCRATCH_SIZE, NVM_SCRATCH_BASE, uc_mod.UC_PROT_ALL)
        self._map_mmu(PAGE_ARRAY_BASE, PAGE_ARRAY_SIZE, PAGE_ARRAY_BASE, uc_mod.UC_PROT_ALL)
        self._map_mmu(WORK_RAM_BASE, WORK_RAM_SIZE, WORK_RAM_BASE, uc_mod.UC_PROT_ALL)
        self._map_mmu(PTP_BUF_BASE, PTP_BUF_SIZE, PTP_BUF_BASE, uc_mod.UC_PROT_ALL)
        self._w32(HALT_ADDR, 0xD421FFE0)  # brk #0xfff

        # Map SNOR_USER test page for external PATCH.NOR resource 1 substitution
        self.nor_res1_rom_va = self.solid_end + 0x1000
        self.nor_res1_chip_off = self.nor_res1_rom_va - 0x40000000
        self.nor_res1_cache_va = WORK_RAM_BASE + 0x00150000
        self.nor_res1_orig_bytes = b'STOCK_NOR_RES01!'
        self._map_mmu(self.nor_res1_rom_va, PAGE, self.nor_res1_rom_va, uc_mod.UC_PROT_READ)
        self.uc.mem_write(self.nor_res1_rom_va, self.nor_res1_orig_bytes)
        self.uc.mem_write(self.nor_res1_cache_va, self.nor_res1_orig_bytes)

        if rom is not None:
            if not self.solid_xip:
                ctypes.memmove(self._rom_host_ptr, rom, len(rom))
            self._map_rom_span(BASE, rom_span, uc_mod.UC_PROT_READ | uc_mod.UC_PROT_EXEC)
            if self.solid_xip:
                self.uc.mem_write(BASE, rom)
            else:
                # Ensure XIP arena pages also hold stock ROM zero/bytes
                arena_off = ARENA_ADDRESS - BASE
                self.uc.mem_write(ARENA_ADDRESS, rom[arena_off:arena_off + (LOADER_ADDR - ARENA_ADDRESS)])
        else:
            # Sparse synthetic ROM pages for arena/loader/control + routes + .rodata tables
            self._map_mmu(ARENA_ADDRESS, RESERVATION_END - ARENA_ADDRESS, ARENA_ADDRESS,
                          uc_mod.UC_PROT_READ | uc_mod.UC_PROT_EXEC)
            for site_va, pre_word in self.artifacts['synthetic_preimages'].items():
                self._map_rom_span(site_va & ~0xFFF, PAGE * 2, uc_mod.UC_PROT_ALL)
                self._w32(site_va, pre_word)
                self._map_rom_span(site_va & ~0xFFF, PAGE * 2, uc_mod.UC_PROT_READ | uc_mod.UC_PROT_EXEC)

        # Install real Frozen Card Loader at 0x401fd000 and branch from boot_site -> 0x401fd000
        loader_img = self._instrument_code_span(LOADER_ADDR, self.artifacts['loader_bin'])
        self._map_rom_span(LOADER_ADDR, CONTROL_ADDR - LOADER_ADDR, uc_mod.UC_PROT_ALL)
        self.uc.mem_write(LOADER_ADDR, loader_img)
        self._map_rom_span(LOADER_ADDR, CONTROL_ADDR - LOADER_ADDR, uc_mod.UC_PROT_READ | uc_mod.UC_PROT_EXEC)

        # Patch boot_site to branch to 0x401fd000 (exact installed Frozen Loader state on camera)
        boot_pg = self.boot_site & ~0xFFF
        self._map_rom_span(boot_pg, PAGE, uc_mod.UC_PROT_ALL)
        self.uc.mem_write(self.boot_site, bcl.branch(self.boot_site, LOADER_ADDR))
        self._map_rom_span(boot_pg, PAGE, uc_mod.UC_PROT_READ | uc_mod.UC_PROT_EXEC)
        # Ensure 0x401ff000 starts as XIP read-only zero page (PA = 0x401ff000, non-DDR!)
        self._ensure_uc_pages(CONTROL_ADDR, PAGE, uc_mod.UC_PROT_ALL)
        self.uc.mem_write(CONTROL_ADDR, b'\x00' * PAGE)
        self._map_mmu(CONTROL_ADDR, PAGE, CONTROL_ADDR, uc_mod.UC_PROT_READ)

    def _init_stock_ram_and_gui(self) -> None:
        uc_mod = self._uc_mod
        pt = self.port
        # 1. Native MMU context table (FxNativeMmuContext, 88 bytes) + valid 39-bit L1->L2->L3 tables
        mmu_ctx_va, mmu_ctx_sz = self.prof['tables']['rtos.mmu.context']
        self._map_mmu(mmu_ctx_va & ~0xFFF, max(PAGE, mmu_ctx_sz), mmu_ctx_va & ~0xFFF, uc_mod.UC_PROT_ALL)
        self.mmu_ctx_va = mmu_ctx_va
        self._w64(mmu_ctx_va + 0x00, HW_L1_ROOT_VA)   # root
        self._w64(mmu_ctx_va + 0x08, HW_POOL_BASE_VA)  # pool
        self._w32(mmu_ctx_va + 0x10, 160)              # pages
        self._w32(mmu_ctx_va + 0x14, 0x03)             # pool pages 0 & 1 allocated
        self._w64(mmu_ctx_va + 0x28, HW_L1_ROOT_VA)    # physical_root
        self._w64(mmu_ctx_va + 0x30, HW_POOL_BASE_VA)  # physical_pool
        self._init_hw_kernel_pagetables()

        # 2. NVM replay PreparePhase RAM addresses
        for _bid, ram_va, sz in self.info['nvm_guard']['replay_blocks']:
            span = ((ram_va & 0xFFF) + sz + 0xFFF) & ~0xFFF
            self._map_mmu(ram_va & ~0xFFF, max(PAGE, span), ram_va & ~0xFFF, uc_mod.UC_PROT_ALL)

        # 3. Stock GUI / Setup / Dialog / Font / PTP RAM & .rodata structures
        dialog_desc_va, dialog_rows_va = _target_dialog_addrs(self.target)
        ptp_addrs = _target_ptp_profile_addrs(self.target)
        for va, sz in (
            (pt['SETUP_DESCRIPTOR'], 0x100),
            (pt['PAGE_ROOTS'], 0x100),
            (pt['FONT_MAP_ROOT'], 0x100),
            (pt['TEXT_ATTR_ROOT'], 0x100),
            (pt['LOCALE_INDEX_ADDR'], 0x40),
            (pt['TEXT_COUNT_ADDR'], 0x40),
            (pt['GUI_MUTEX'], 0x100),
            (pt['FONT_ENGINE_PTR'], 0x100),
            (dialog_desc_va, 0x100),
            (ptp_addrs['state_ptr'], 0x40),
            (ptp_addrs['ops_buf'], 0x400),
            (self.info['nor_cpu']['mutex'], 0x40),
            (self.info['nor_cpu']['event'], 0x40),
            (self.info['nor_cpu']['callback'], 0x40),
        ):
            if va:
                self._map_mmu(va & ~0xFFF, ((sz + 0x1FFF) & ~0xFFF), va & ~0xFFF, uc_mod.UC_PROT_ALL)

        if self.synthetic:
            for va, sz in (
                (pt['SETUP_HEADER'], 0x200),
                (pt['SETUP_ROWS'], pt['SETUP_STOCK_ROW_COUNT'] * 44 + 0x100),
                (pt['SETUP_EVENTS'], pt['SETUP_STOCK_ROW_COUNT'] * 8 + 0x100),
                (pt['MENU_NAV_TABLE'], 0x1000),
                (dialog_rows_va, 0x100),
                (pt['FONT_FALLBACK_DATA'], 0x1000),
            ):
                if va:
                    self._map_mmu(va & ~0xFFF, ((sz + 0x1FFF) & ~0xFFF), va & ~0xFFF, uc_mod.UC_PROT_ALL)
            self._w32(pt['SETUP_ROWS'] + 0, pt['SETUP_FIRST_TEXT_ID'])
            tmpl_off = pt['SETUP_TEMPLATE_ROW_INDEX'] * 44
            self._w32(pt['SETUP_ROWS'] + tmpl_off + 0, pt['SETUP_TEMPLATE_TEXT_ID'])
            self._w32(pt['SETUP_ROWS'] + tmpl_off + 4, 0xFFFF)
            self._w32(pt['SETUP_ROWS'] + tmpl_off + 16, 0x101080)
            nav_va = pt['MENU_NAV_TABLE']
            for i in range(pt['SETUP_STOCK_ROW_COUNT']):
                self._w64(pt['SETUP_EVENTS'] + i * 8, nav_va)
            [hal_off] = [
                off for nm, (off, sz, _) in self.artifacts['port_table'].items()
                if nm.endswith('_hal') and sz >= 64
            ]
            nav_term, nav_back, nav_sel0 = struct.unpack_from('<III', self.artifacts['port_bin'], hal_off + 12)
            comp_pfx, comp_term_idx = struct.unpack_from('<II', self.artifacts['port_bin'], hal_off + 36)
            self._w64(nav_va + 0, nav_sel0)
            self._w64(nav_va + 32, nav_back)
            if comp_pfx:
                self._w64(nav_va + comp_pfx * 32, nav_term)
                self._w64(nav_va + comp_term_idx * 32, nav_term)
            else:
                self._w64(nav_va + 64, nav_term)

        # Populate DDR SETUP_DESCRIPTOR -> SETUP_HEADER / SETUP_ROWS / SETUP_EVENTS
        sdesc = pt['SETUP_DESCRIPTOR']
        self._w64(sdesc + 0, 0)
        self._w64(sdesc + 8, pt['SETUP_HEADER'])
        self._w64(sdesc + 16, pt['SETUP_ROWS'])
        self._w64(sdesc + 24, pt['SETUP_EVENTS'])
        self._w16(sdesc + 32, pt['SETUP_STOCK_ROW_COUNT'])

        # Leave DDR PAGE_ROOTS[2] = 0 at early CREATE_2ND cold boot (lazy GUI binding before EVT_APP_READY)
        self._w64(pt['PAGE_ROOTS'] + 2 * 8, 0)
        self.setup_page_va = PAGE_ARRAY_BASE + pt['SETUP_PAGE_ID'] * 96
        self._w32(self.setup_page_va + 0, (pt['SETUP_PAGE_ID'] << 16) | 2)
        self._w64(self.setup_page_va + 80, sdesc)

        # Populate DDR dialog descriptor (flags=0x80000008, header background=30, text=31)
        dialog_hdr_va = WORK_RAM_BASE + 0x00170000
        self._w32(dialog_hdr_va + 4, 30)
        self._w32(dialog_hdr_va + 72, 31)
        self._w32(dialog_desc_va + 0, 0x80000008)
        self._w64(dialog_desc_va + 8, dialog_hdr_va)
        self._w64(dialog_desc_va + 16, dialog_rows_va)
        self._w64(dialog_desc_va + 24, pt['MENU_NAV_TABLE'])
        self._w16(dialog_desc_va + 32, 2)

        # Populate dummy modal surface & title widget for About Reader (0x7003) pagination
        self.modal_surface_va = WORK_RAM_BASE + 0x00171000
        self.modal_title_obj_va = WORK_RAM_BASE + 0x00172000
        self._w32(self.modal_title_obj_va + 0, pt['GUI_TITLE_CHILD_ID'])
        self._w32(self.modal_title_obj_va + 12, 2)
        self._w64(self.modal_title_obj_va + 0x58, _target_modal_destructor(self.target))
        # Compact modal body rectangle (260x110) so License doc paginates across multiple pages
        self.uc.mem_write(self.modal_title_obj_va + 0xD0, struct.pack('<4h', 0, 0, 260, 110))

        # Populate stock font map & 30 language attribute tables in DDR
        font_tbl_va = WORK_RAM_BASE + 0x00090000
        attr_root_va = WORK_RAM_BASE + 0x00098000
        self._w64(pt['FONT_MAP_ROOT'], font_tbl_va)
        self._w64(pt['TEXT_ATTR_ROOT'], attr_root_va)
        if pt['LOCALE_INDEX_ADDR']:
            self._w32(pt['LOCALE_INDEX_ADDR'], 0)
        self._w32(pt['TEXT_COUNT_ADDR'], pt['STOCK_TEXT_COUNT'])
        for lang in range(pt['STOCK_LANGUAGE_COUNT']):
            ltbl = WORK_RAM_BASE + 0x000A0000 + lang * 0x1800
            self._w64(attr_root_va + lang * 8, ltbl)

        # Populate stock PTP AUINT16 OperationsSupported array (count=2: 0x1001, 0x1002)
        self.ptp_ops_buf_va = ptp_addrs['ops_buf']
        self.uc.mem_write(self.ptp_ops_buf_va, struct.pack('<IHH', 2, 0x1001, 0x1002))
        self.ptp_state_va = ptp_addrs['state_ptr']
        self._w32(self.ptp_state_va, 1)
        # Initialize stock NOR CPU stop-the-world mutex & event IDs (> 0), NOR guard mutex, and callback thunk
        self._w32(self.info['nor_cpu']['mutex'], 1)
        self._w32(self.info['nor_cpu']['event'], 1)
        self._nor_guard_mutex_va = DDR_MIN + 0x100
        self._nor_access_traps: list[tuple[int, str]] = []
        if not self.synthetic and self.artifacts['rom_bytes'] is not None:
            from inspect_nor_access import verify_nor_access
            na = verify_nor_access(self.target, self.artifacts['rom_bytes'])
            self._nor_guard_mutex_va = int(str(na['request_mutex']), 0)
            _sysc_obj, sysc_lock_fn, sysc_unlock_fn = bcl.extract_sysc_lock(
                self.artifacts['rom_bytes'], self.boot_site
            )
            self._nor_access_traps = [
                (int(str(na['try_lock']), 0), 'NOR_TRY_LOCK'),
                (int(str(na['unlock']), 0), 'NOR_UNLOCK'),
                (sysc_lock_fn, 'SYSC_LOCK'),
                (sysc_unlock_fn, 'SYSC_UNLOCK'),
            ]
        self._map_mmu(self._nor_guard_mutex_va & ~0xFFF, PAGE, self._nor_guard_mutex_va & ~0xFFF, uc_mod.UC_PROT_ALL)
        self._w32(self._nor_guard_mutex_va, 1)
        self._nor_cb_tramp = WORK_RAM_BASE + 0x001FC000
        self.uc.mem_write(self._nor_cb_tramp, struct.pack(
            '<5I',
            0xA9BF7BFD,  # stp x29, x30, [sp, #-16]!
            0xD63F0200,  # blr x16
            0xD2800000,  # mov x0, #0
            0xA8C17BFD,  # ldp x29, x30, [sp], #16
            0xD65F03C0,  # ret
        ))

    def _add_trap(self, va: int, name: str, fn) -> None:
        if not va:
            return
        pg = va & ~0xFFF
        prev_prot = self._mmu.get(pg, (pg, 5))[1]
        self._ensure_uc_pages(pg, PAGE, self._uc_mod.UC_PROT_ALL)
        idx = (len(self._traps) + 1) & 0xFFFF
        self._w32(va, 0xD4200000 | (idx << 5))
        if pg in self._mmu:
            self._ensure_uc_pages(pg, PAGE, prev_prot)
        self._traps[va] = (name, fn)

    def _norm_card_path(self, raw: str) -> str:
        p = raw.replace('/', '\\').strip().upper()
        while '\\\\' in p:
            p = p.replace('\\\\', '\\')
        return p.rstrip('\\') if len(p) > 2 else p

    def seed_card_file(self, path: str, data: bytes) -> None:
        norm = self._norm_card_path(path)
        parts = norm.split('\\')
        for i in range(1, len(parts)):
            self.card_dirs.add('\\'.join(parts[:i]))
        self.card_files[norm] = bytes(data)

    def _install_hypervisor_traps(self) -> None:
        a64 = self._a64
        uc_mod = self._uc_mod
        pt = self.port
        fns = self.prof['functions']
        route_sites = {r['site'] for r in self.info['routes']}

        def trap_alloc(u) -> int:
            sz = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.alloc_call_count += 1
            if self.fail_alloc_on_call and self.alloc_call_count == self.fail_alloc_on_call:
                return 0
            if self.fail_next_alloc_min and sz >= self.fail_next_alloc_min:
                self.fail_next_alloc_min = 0
                return 0
            aligned = (self.heap_ptr + 63) & ~63
            if aligned + max(sz, 16) > HEAP_BASE + HEAP_SIZE:
                return 0
            self.heap_ptr = aligned + max(sz, 16)
            self.live_allocs[aligned] = sz
            # Track FxCoreRuntime (~248 KiB) allocations to verify 16-byte alignment
            if 200_000 <= sz <= 320_000:
                self.core_runtime_addrs.append(aligned)
            return aligned

        def trap_free(u) -> int:
            ptr = u.reg_read(a64.UC_ARM64_REG_X0)
            self.live_allocs.pop(ptr, None)
            return 0

        def trap_task_create(u) -> int:
            tp = u.reg_read(a64.UC_ARM64_REG_X0)
            ctx = self._r64(tp + 8)
            entry = self._r64(tp + 16)
            sbytes = self._r64(tp + 32)
            stack = self._r64(tp + 40)
            tid = len(self.bg_tasks) + 1
            self.bg_tasks.append({
                'tid': tid, 'entry': entry, 'ctx': ctx,
                'sp': (stack + sbytes) & ~0xF,
                'started': False, 'regs': None, 'done': False,
            })
            return tid

        def trap_task_delay(u) -> int:
            ticks = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.virtual_ticks += max(1, min(ticks, 5000)) * (CNTFRQ_HZ // 1000)
            if self._in_bg:
                self._yield_bg_ret = 0
                return -999999
            return 0

        def trap_drive_index(u) -> int:
            spec = self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0))
            return 0 if spec.upper().startswith('A:') else 0x80000001

        def trap_drive_status(u) -> int:
            drv = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            if drv == 0 and self.card_mount_pending:
                return 0x80001003
            return 0 if (drv == 0 and self.card_mounted) else 0x80001001

        def trap_card_open(u) -> int:
            path = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            flags = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            if flags != 0:
                parts = path.split('\\')
                for i in range(1, len(parts)):
                    self.card_dirs.add('\\'.join(parts[:i]))
                self.card_files[path] = b''
            elif path not in self.card_files:
                return 0x80000010
            fd = self._next_fd
            self._next_fd += 1
            self._fds[fd] = (path, 0, flags != 0)
            return fd

        def trap_card_read(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            dst = u.reg_read(a64.UC_ARM64_REG_X1)
            room = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            got_p = u.reg_read(a64.UC_ARM64_REG_X3)
            if fd not in self._fds:
                if got_p:
                    self._w32(got_p, 0)
                return 1
            path, off, wr = self._fds[fd]
            data = self.card_files.get(path, b'')
            chunk = data[off:off + room]
            if chunk:
                u.mem_write(dst, chunk)
            self._fds[fd] = (path, off + len(chunk), wr)
            if got_p:
                self._w32(got_p, len(chunk))
            return 0

        def trap_card_write(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            src = u.reg_read(a64.UC_ARM64_REG_X1)
            sz = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            done_p = u.reg_read(a64.UC_ARM64_REG_X3)
            if fd not in self._fds:
                if done_p:
                    self._w32(done_p, 0)
                return 1
            path, off, wr = self._fds[fd]
            chunk = bytes(u.mem_read(src, sz))
            buf = bytearray(self.card_files.get(path, b''))
            if off > len(buf):
                buf.extend(b'\x00' * (off - len(buf)))
            buf[off:off + len(chunk)] = chunk
            self.card_files[path] = bytes(buf)
            self._fds[fd] = (path, off + len(chunk), wr)
            if done_p:
                self._w32(done_p, len(chunk))
            return 0

        def trap_card_close(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self._fds.pop(fd, None)
            return 0

        def trap_card_unlink(u) -> int:
            path = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            return 0 if self.card_files.pop(path, None) is not None else 0x80000010

        def trap_card_rename(u) -> int:
            src = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            dst = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X1)))
            if src not in self.card_files:
                return 0x80000010
            self.card_files[dst] = self.card_files.pop(src)
            return 0

        def trap_card_mkdir(u) -> int:
            d = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            parts = d.split('\\')
            for i in range(1, len(parts) + 1):
                self.card_dirs.add('\\'.join(parts[:i]))
            return 0

        def trap_card_rmdir(u) -> int:
            d = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            prefix = d + '\\'
            if any(k.startswith(prefix) for k in self.card_files) or any(k.startswith(prefix) for k in self.card_dirs):
                return 0x80000020
            self.card_dirs.discard(d)
            return 0

        def trap_card_dir_open(u) -> int:
            dir_p = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            fd_out = u.reg_read(a64.UC_ARM64_REG_X1)
            if dir_p not in self.card_dirs and not any(k.startswith(dir_p + '\\') for k in self.card_files):
                self._w32(fd_out, 0xFFFFFFFF)
                return 0x80000010
            prefix = dir_p + '\\'
            children: dict[str, tuple[int, int]] = {}
            for fp, data in sorted(self.card_files.items()):
                if fp.startswith(prefix):
                    rest = fp[len(prefix):]
                    if '\\' not in rest:
                        children[rest] = (0x20, len(data))
                    else:
                        sub = rest.split('\\', 1)[0]
                        children.setdefault(sub, (0x10, 0))
            for dp in sorted(self.card_dirs):
                if dp.startswith(prefix):
                    rest = dp[len(prefix):]
                    if rest and '\\' not in rest:
                        children.setdefault(rest, (0x10, 0))
            rows = [(name, attr, sz) for name, (attr, sz) in sorted(children.items())]
            dfd = self._next_fd
            self._next_fd += 1
            self._dir_fds[dfd] = (rows, 0)
            self._w32(fd_out, dfd)
            return 0

        def trap_card_dir_next(u) -> int:
            dfd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            buf = u.reg_read(a64.UC_ARM64_REG_X1)
            if dfd not in self._dir_fds:
                return 0x80000030
            rows, cur = self._dir_fds[dfd]
            if cur >= len(rows):
                return 0x80000030
            name, attr, sz = rows[cur]
            self._dir_fds[dfd] = (rows, cur + 1)
            ent = bytearray(0x220)
            nb = name.encode('ascii')
            ent[:min(len(nb), 12)] = nb[:12]
            for idx, ch in enumerate(name):
                struct.pack_into('<H', ent, 14 + idx * 2, ord(ch))
            ent[0x20E] = attr
            struct.pack_into('<Q', ent, 0x218, sz)
            u.mem_write(buf, bytes(ent))
            return 0

        def trap_card_dir_close(u) -> int:
            dfd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self._dir_fds.pop(dfd, None)
            return 0

        # MMU context handlers: note mmu_map/mmu_unmap/mmu_protect are route sites!
        # We trap at site + 4 and unwind the single `sub sp, sp, #imm` first instruction!
        def _mmu_mode_to_uc_prot(mode: int) -> int:
            # Stock Nikon MMU mode bits: bit 0 = RO (1=RO, 0=RW), bit 1 = EXEC (2=EXEC)
            ro = bool(mode & 1)
            ex = bool(mode & 2)
            p = uc_mod.UC_PROT_READ
            if not ro:
                p |= uc_mod.UC_PROT_WRITE
            if ex:
                p |= uc_mod.UC_PROT_EXEC
            return p

        def _sync_alias_write_from_pa(va: int, length: int, pa: int, prot: int) -> None:
            self._apply_pa_mapping(va, length, pa, prot)
            if 0x40000000 <= va < 0x48000000:
                self._mirror_ctx_to_hw_pt(va, length)

        def trap_ctx_attr(u) -> int:
            va = u.reg_read(a64.UC_ARM64_REG_X1)
            out_p = u.reg_read(a64.UC_ARM64_REG_X2)
            ent = self._mmu.get(va & ~0xFFF)
            if ent is None:
                return -0x1A
            _, prot = ent
            mode = 0x100 | (0 if (prot & 2) else 1) | (2 if (prot & 4) else 0)
            if out_p:
                self._w32(out_p, mode)
            return 0

        ncpu = self.info['nor_cpu']
        unmap_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_unmap_before']), 'little')])
        map_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_map_before']), 'little')])
        prot_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(ncpu['mmu_protect_before']), 'little')])

        def trap_ctx_map_cont(u) -> int:
            self._unwind_prologue(u, map_spec)
            va = u.reg_read(a64.UC_ARM64_REG_X1)
            length = u.reg_read(a64.UC_ARM64_REG_X2)
            pa = u.reg_read(a64.UC_ARM64_REG_X3)
            mode = u.reg_read(a64.UC_ARM64_REG_X4) & 0xFFFFFFFF
            self._pending_host_op = lambda: _sync_alias_write_from_pa(va, length, pa, _mmu_mode_to_uc_prot(mode))
            return -888888

        def trap_ctx_unmap_cont(u) -> int:
            self._unwind_prologue(u, unmap_spec)
            va = u.reg_read(a64.UC_ARM64_REG_X1)
            length = u.reg_read(a64.UC_ARM64_REG_X2)

            def _do_unmap():
                self._unmap_mmu(va, length)
                if 0x40000000 <= va < 0x48000000:
                    self._mirror_ctx_to_hw_pt(va, length)

            self._pending_host_op = _do_unmap
            return -888888

        def trap_ctx_protect_cont(u) -> int:
            self._unwind_prologue(u, prot_spec)
            va = u.reg_read(a64.UC_ARM64_REG_X1)
            length = u.reg_read(a64.UC_ARM64_REG_X2)
            mode = u.reg_read(a64.UC_ARM64_REG_X3) & 0xFFFFFFFF
            prot = _mmu_mode_to_uc_prot(mode)

            def _do_prot():
                for off in range(0, (length + 0xFFF) & ~0xFFF, PAGE):
                    pg = (va + off) & ~0xFFF
                    pa = self._mmu.get(pg, (pg, prot))[0]
                    _sync_alias_write_from_pa(pg, PAGE, pa, prot)

            self._pending_host_op = _do_prot
            return -888888

        def trap_ctx_translate(u) -> int:
            va = u.reg_read(a64.UC_ARM64_REG_X1)
            out_p = u.reg_read(a64.UC_ARM64_REG_X2)
            ent = self._mmu.get(va & ~0xFFF)
            if ent is None:
                return -0x1A
            if out_p:
                self._w64(out_p, ent[0] | (va & 0xFFF))
            return 0

        # Nikon recursive 16-byte spinlocks (owner=byte[0], depth=u32[1]; 0xff = unlocked)
        def trap_spin_init(u) -> int:
            p = u.reg_read(a64.UC_ARM64_REG_X0)
            if p:
                self._w64(p, 0xFF)
                self._w64(p + 8, 0)
            return 0

        def trap_spin_try(u) -> int:
            p = u.reg_read(a64.UC_ARM64_REG_X0)
            if not p:
                return -1009
            owner = self._r32(p) & 0xFF
            depth = self._r32(p + 4)
            if owner == 0xFF:
                self._w32(p, 0)
                self._w32(p + 4, 1)
                return 0
            if owner == 0:
                self._w32(p + 4, depth + 1)
                return 0
            return -1009

        def trap_spin_unlock(u) -> int:
            p = u.reg_read(a64.UC_ARM64_REG_X0)
            if p:
                depth = self._r32(p + 4)
                if depth <= 1:
                    self._w32(p, 0xFF)
                    self._w32(p + 4, 0)
                else:
                    self._w32(p + 4, depth - 1)
            return 0

        def trap_event_create(u) -> int:
            eid = self._next_event_id
            self._next_event_id += 1
            return eid

        def trap_event_set(u) -> int:
            ev_id = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            bits = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            if ev_id == 1 and (bits & 0x4000):
                cb = self._r64(self.info['nor_cpu']['callback'])
                if cb:
                    u.reg_write(a64.UC_ARM64_REG_X16, cb)
                    return -777777
            return 0

        def trap_event_wait(u) -> int:
            ev_id = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            mask = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            out_p = u.reg_read(a64.UC_ARM64_REG_X3)
            if ev_id == 1:
                if out_p:
                    self._w32(out_p, mask)
                return 0
            ticks = u.reg_read(a64.UC_ARM64_REG_X4) & 0xFFFFFFFF
            ms = 10 if (ticks == 0 or ticks >= 0x80000000) else min(ticks, 1000)
            self.virtual_ticks += ms * (CNTFRQ_HZ // 1000)
            if out_p:
                self._w32(out_p, 0)
            if self._in_bg:
                self._yield_bg_ret = (-50) & 0xFFFFFFFFFFFFFFFF
                return -999999
            return (-50) & 0xFFFFFFFFFFFFFFFF

        # NOR resource inner reader & describe
        res_info = self.info['resource']

        def trap_nor_inner(u) -> int:
            rid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            return self.nor_res1_cache_va if rid == 1 else 0

        def trap_nor_describe(u) -> int:
            rid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            out_p = u.reg_read(a64.UC_ARM64_REG_X1)
            if rid != 1 or not out_p:
                return 0
            # FxNorResourceInfo: cache, rom, offset (within group = 0), bytes, group_bytes, padding
            u.mem_write(out_p, struct.pack(
                '<QQIIII',
                self.nor_res1_cache_va, self.nor_res1_rom_va,
                0, len(self.nor_res1_orig_bytes),
                len(self.nor_res1_orig_bytes), 0,
            ))
            return 1

        # Safe Format pass-through continuations (format_site + 4, format_mbr_site + 4)
        fmt_info = self.info['card_fmt']
        fmt_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(fmt_info['format_before']), 'little')])
        mbr_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(fmt_info['format_mbr_before']), 'little')])

        def _make_format_cont(spec_p):
            def _fn(u) -> int:
                self._unwind_prologue(u, spec_p)
                self.stock_format_passthrough_calls += 1
                return 0
            return _fn

        # NVM guard pass-through continuations (write/read/erase_site + 4)
        nvm_info = self.info['nvm_guard']
        self.stock_nor_nvm_blocks: dict[int, bytes] = {}
        for pfx in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
            site = nvm_info[f'{pfx}_site']
            nvm_p_spec = _analyze_prologue([int.from_bytes(bytes.fromhex(nvm_info[f'{pfx}_before']), 'little')])

            def _make_nvm_cont(kind: str, spec_p):
                def _fn(u) -> int:
                    self._unwind_prologue(u, spec_p)
                    bid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                    if kind in ('write_block', 'write_schema', 'erase_block'):
                        self.internal_nor_nvm_writes += 1
                        if kind == 'write_block':
                            buf = u.reg_read(a64.UC_ARM64_REG_X1)
                            n = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
                            self.stock_nor_nvm_blocks[bid] = bytes(u.mem_read(buf, n))
                        return 1
                    if kind == 'read_block':
                        buf = u.reg_read(a64.UC_ARM64_REG_X1)
                        n = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
                        raw_b = self.stock_nor_nvm_blocks.get(bid, b'\xAA' * n)[:n]
                        u.mem_write(buf, raw_b.ljust(n, b'\x00'))
                        return 1
                    return 1
                return _fn

            self._add_trap(site + 4, f'NVM_{pfx.upper()}_CONT', _make_nvm_cont(pfx, nvm_p_spec))

        # 16-byte displaced hook continuations (site + 16) + boot_site + 4 Frozen Loader continuation
        for label, site_va in DISPLACED_SITES[self.target].items():
            # Read original 16B window before boot_site + 0 was patched to branch to 0x401fd000
            if not self.synthetic and self.artifacts['rom_bytes'] is not None:
                rom_off = site_va - BASE
                words4 = list(struct.unpack_from('<4I', self.artifacts['rom_bytes'], rom_off))
            elif site_va == self.boot_site:
                words4 = [0xA9BF7BFD, 0xD503201F, 0xD503201F, 0xD503201F]
            else:
                words4 = [0xD503201F] * 4
            spec16 = _analyze_prologue(words4)

            def _make_disp_cont(spec_p):
                def _fn(u) -> int:
                    self._unwind_prologue(u, spec_p)
                    return 0
                return _fn

            self._add_trap(site_va + 16, f'DISP_CONT_{label}', _make_disp_cont(spec16))
            if site_va == self.boot_site:
                spec4 = _analyze_prologue(words4[:1])
                self._add_trap(site_va + 4, 'BOOT_LOADER_ORIG_CONT', _make_disp_cont(spec4))

        # GUI / Reader / PTP helper stubs
        def trap_current_page(u) -> int:
            return self.current_gui_page

        def trap_find_row(u) -> int:
            wid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            if wid == 0x7FE0:
                return 0
            if wid == pt['GUI_TITLE_CHILD_ID'] and self.current_gui_page:
                desc = self._r64(self.current_gui_page + 80)
                if desc:
                    hdr = self._r64(desc + 8)
                    res = self._r32(hdr + 0x44) if hdr else 0
                    self._w32(self.modal_title_obj_va + 8, res)
                return self.modal_title_obj_va
            return WORK_RAM_BASE + 0x00173000

        def trap_text_measure(u) -> int:
            out_p = u.reg_read(a64.UC_ARM64_REG_X1)
            if self.fail_next_text_measure:
                self.fail_next_text_measure = False
                return 0
            w_px, h_px = 180, 28
            work_va = getattr(self, '_about_work_va', 0)
            if work_va:
                units = min(self._r32(work_va + 4096), 2048)
                raw_u16 = bytes(u.mem_read(work_va, units * 2)).decode('utf-16-le', errors='replace')
                lines = raw_u16.split('\n')
                max_cols = max((len(ln) for ln in lines), default=1)
                w_px = min(32000, max_cols * 9)
                h_px = min(32000, len(lines) * 26)
            self._w16(out_p + 0, w_px)
            self._w16(out_p + 2, h_px)
            return 1

        def trap_bounds_get(u) -> int:
            out_p = u.reg_read(a64.UC_ARM64_REG_X1)
            if out_p:
                u.mem_write(out_p, struct.pack('<4h', 0, 0, 260, 110))
            return 0

        ptp_addrs = _target_ptp_profile_addrs(self.target)

        def trap_ptp_buf(u) -> int:
            return self.ptp_payload_addr

        def trap_ptp_len(u) -> int:
            return PTP_HW_CAPACITY

        def trap_ptp_hdr(u) -> int:
            return self.ptp_incoming_addr

        def trap_ptp_resp(u) -> int:
            self.ptp_last_resp_code = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            return 0

        def trap_ptp_send(u) -> int:
            ptr = u.reg_read(a64.UC_ARM64_REG_X1)
            n = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            self.ptp_tx_payloads.append(bytes(u.mem_read(ptr, n)))
            return 1

        def trap_zero(u) -> int:
            return 0

        def trap_one(u) -> int:
            return 1

        # Register core RTOS / PrFILE2 / MMU traps (skipping any site that is a hooked route entry!)
        core_traps = [
            (pt['HEAP_ALLOCATE'], 'HEAP_ALLOCATE', trap_alloc),
            (pt['HEAP_RELEASE'], 'HEAP_RELEASE', trap_free),
            (pt['TASK_CREATE'], 'TASK_CREATE', trap_task_create),
            (pt['TASK_RESUME'], 'TASK_RESUME', trap_zero),
            (pt['TASK_DELAY'], 'TASK_DELAY', trap_task_delay),
            (self.prof['card_boot_hooks'][1], 'DRIVE_INDEX', trap_drive_index),
            (self.prof['card_boot_hooks'][2], 'DRIVE_STATUS', trap_drive_status),
            (pt['CARD_OPEN'], 'CARD_OPEN', trap_card_open),
            (pt['CARD_READ'], 'CARD_READ', trap_card_read),
            (pt['CARD_WRITE'], 'CARD_WRITE', trap_card_write),
            (pt['CARD_CLOSE'], 'CARD_CLOSE', trap_card_close),
            (pt['CARD_UNLINK'], 'CARD_UNLINK', trap_card_unlink),
            (fns['camera.card.rename'], 'CARD_RENAME', trap_card_rename),
            (fmt_info['mkdir'], 'CARD_MKDIR', trap_card_mkdir),
            (fmt_info['rmdir'], 'CARD_RMDIR', trap_card_rmdir),
            (fmt_info['setattr'], 'CARD_SETATTR', trap_zero),
            (pt['CARD_DIR_OPEN'], 'CARD_DIR_OPEN', trap_card_dir_open),
            (pt['CARD_DIR_NEXT'], 'CARD_DIR_NEXT', trap_card_dir_next),
            (pt['CARD_DIR_CLOSE'], 'CARD_DIR_CLOSE', trap_card_dir_close),
            (fns['rtos.mmu.context.attributes'], 'CTX_ATTR', trap_ctx_attr),
            (fns['rtos.mmu.attributes'], 'MMU_ATTR', trap_ctx_attr),
            (ncpu['mmu_translate'], 'CTX_TRANSLATE', trap_ctx_translate),
            (fns['rtos.mmu.invalidate-all'], 'INVALIDATE_ALL', lambda u: (self._flush_dirty_rom_tbs() or 0)),
            (ncpu['mmu_invalidate'], 'MMU_INVALIDATE', lambda u: (self._flush_dirty_rom_tbs() or 0)),
            (ncpu['mmu_map'] + 4, 'CTX_MAP_CONT', trap_ctx_map_cont),
            (ncpu['mmu_unmap'] + 4, 'CTX_UNMAP_CONT', trap_ctx_unmap_cont),
            (ncpu['mmu_protect'] + 4, 'CTX_PROTECT_CONT', trap_ctx_protect_cont),
            (ncpu['spin_init'], 'SPIN_INIT', trap_spin_init),
            (ncpu['spin_try'], 'SPIN_TRY', trap_spin_try),
            (ncpu['spin_unlock'], 'SPIN_UNLOCK', trap_spin_unlock),
            (res_info['inner'], 'NOR_INNER', trap_nor_inner),
            (res_info['getter2_rom'], 'NOR_ROM_INNER', trap_nor_inner),
            (res_info['describe'], 'NOR_DESCRIBE', trap_nor_describe),
            (fmt_info['format_site'] + 4, 'FORMAT_CONT', _make_format_cont(fmt_spec)),
            (fmt_info['format_mbr_site'] + 4, 'FORMAT_MBR_CONT', _make_format_cont(mbr_spec)),
            (ptp_addrs['buf_fn'], 'PTP_BUF', trap_ptp_buf),
            (ptp_addrs['len_fn'], 'PTP_LEN', trap_ptp_len),
            (ptp_addrs['hdr_fn'], 'PTP_HDR', trap_ptp_hdr),
            (ptp_addrs['send_fn'], 'PTP_RESP', trap_ptp_resp),
            (ptp_addrs['recv_fn'], 'PTP_SEND', trap_ptp_send),
        ]
        for va, nm, fn in core_traps:
            if va and va not in route_sites:
                self._add_trap(va, nm, fn)

        # Register RTOS sync primitives & UI helpers
        for fn_key in (
            'rtos.mutex.create', 'rtos.mutex.delete', 'rtos.mutex.lock', 'rtos.mutex.try-lock',
            'rtos.mutex.lock-timeout', 'rtos.mutex.unlock',
            'rtos.semaphore.create', 'rtos.semaphore.delete', 'rtos.semaphore.signal',
            'rtos.semaphore.wait', 'rtos.semaphore.poll', 'rtos.semaphore.wait-timeout',
            'rtos.event.create', 'rtos.event.delete', 'rtos.event.set',
            'rtos.event.clear-keep', 'rtos.event.wait', 'rtos.context.is-irq',
        ):
            va = fns.get(fn_key, 0)
            if va and va not in route_sites and va not in self._traps:
                if fn_key == 'rtos.event.create':
                    ret_fn = trap_event_create
                elif fn_key == 'rtos.event.set':
                    ret_fn = trap_event_set
                elif fn_key == 'rtos.event.wait':
                    ret_fn = trap_event_wait
                elif fn_key.endswith('.create'):
                    ret_fn = trap_one
                else:
                    ret_fn = trap_zero
                self._add_trap(va, fn_key, ret_fn)

        for va, nm in self._nor_access_traps:
            if va and va not in route_sites and va not in self._traps:
                self._add_trap(va, nm, trap_zero)

        def trap_target_dims(u) -> int:
            return (480 << 16) | 720

        # Ensure target-specific reader/display measure, bounds, dims, insert, & current_page helpers are trapped first
        if self.target.startswith('zr-'):
            am = builder_specs(ROOT)[self.target]['addr_map']
            self._add_trap(int(am['GUI_TEXT_MEASURE']), 'ZR_READER_MEASURE', trap_text_measure)
            self._add_trap(int(am['GUI_BOUNDS_GET']), 'ZR_READER_BOUNDS', trap_bounds_get)
            self._add_trap(int(am['GUI_TARGET_DIMS']), 'ZR_TARGET_DIMS', trap_target_dims)
            self._add_trap(int(am['GUI_OBJ_INSERT']), 'ZR_OBJ_INSERT', trap_one)
            self._add_trap(int(am['UI_CUR_PAGE']), 'ZR_UI_CUR_PAGE', trap_current_page)
            self._add_trap(int(am['GUI_FIND_ROW']), 'ZR_DISP_FIND_ROW', trap_find_row)
        elif self.target.startswith('z9-'):
            self._add_trap(0x4031E87C, 'Z9_READER_MEASURE', trap_text_measure)
            self._add_trap(0x4031E758, 'Z9_READER_BOUNDS', trap_bounds_get)
            self._add_trap(0x4031E824, 'Z9_TARGET_DIMS', trap_target_dims)
            self._add_trap(0x403EBD54, 'Z9_OBJ_INSERT', trap_one)
            self._add_trap(0x403D6D38, 'Z9_UI_CUR_PAGE', trap_current_page)
            self._add_trap(0x403EBD58, 'Z9_DISP_FIND_ROW', trap_find_row)
        else:
            self._add_trap(0x4032A814, 'Z63_READER_MEASURE', trap_text_measure)
            self._add_trap(0x4032A6FC, 'Z63_READER_BOUNDS', trap_bounds_get)
            self._add_trap(0x4032A7BC, 'Z63_TARGET_DIMS', trap_target_dims)
            self._add_trap(0x404047A8, 'Z63_OBJ_INSERT', trap_one)
            self._add_trap(0x403EE214, 'Z63_UI_CUR_PAGE_ROOT', trap_current_page)
            self._add_trap(0x404047AC, 'Z63_DISP_FIND_ROW', trap_find_row)

        for aux_va in _target_ui_aux_fns(self.target):
            if aux_va in route_sites or aux_va in self._traps:
                continue
            if aux_va == pt['GUI_CURRENT_PAGE']:
                self._add_trap(aux_va, 'GUI_CURRENT_PAGE', trap_current_page)
            elif aux_va == pt['GUI_FIND_ROW']:
                self._add_trap(aux_va, 'GUI_FIND_ROW', trap_find_row)
            elif aux_va in (pt.get('FONT_MEASURE_FN'), fns.get('camera.ui.text.measure')):
                self._add_trap(aux_va, 'TEXT_MEASURE', trap_text_measure)
            elif aux_va == fns.get('camera.ui.bounds.get'):
                self._add_trap(aux_va, 'BOUNDS_GET', trap_bounds_get)
            else:
                self._add_trap(aux_va, f'AUX_{aux_va:#x}', trap_zero)

    def _verify_el0_user_page_table(self, ttbr0: int, elr: int, sp_el0: int, api_va: int) -> None:
        """Walk the live AArch64 39-bit 3-level (L1->L2->L3) user page table built by port_module_session.c."""
        root_pa = ttbr0 & 0x0000FFFFFFFFF000
        if root_pa < DDR_MIN or root_pa >= DDR_MAX:
            raise AssertionError(f'EL0 TTBR0 root outside DDR: {ttbr0:#x}')

        def walk_l3(va: int) -> int:
            tbl = root_pa
            for shift in (30, 21):
                idx = (va >> shift) & 0x1FF
                pte = self._r64(tbl + idx * 8)
                if (pte & 3) != 3:
                    return 0
                tbl = pte & 0x0000FFFFFFFFF000
            return self._r64(tbl + ((va >> 12) & 0x1FF) * 8)

        for label, va in (('ELR', elr), ('SP_EL0-16', sp_el0 - 16), ('API', api_va)):
            pte = walk_l3(va)
            # Bit 6 is AP[1] (EL0 user accessible = 1)
            if (pte & 3) != 3 or not (pte & (1 << 6)):
                raise AssertionError(f'EL0 user page table missing AP[1] user mapping for {label} ({va:#x}): pte={pte:#x}')
        # Confirm kernel native_stack / session header (api_va - 2*PAGE or saved_sp_el1) is NOT user-accessible!
        kern_pte = walk_l3(self._saved_sp_el1)
        if (kern_pte & 3) == 3 and (kern_pte & (1 << 6)):
            raise AssertionError(f'EL0 user page table leaked AP[1]=1 on kernel SP_EL1 ({self._saved_sp_el1:#x})!')
        self.el0_pt_checks_passed += 1

    def _on_intr(self, u, intno: int, user_data) -> None:
        a64 = self._a64
        pc = u.reg_read(a64.UC_ARM64_REG_PC)
        if pc == HALT_ADDR:
            u.emu_stop()
            return
        if pc in self._eret_pcs:
            self._saved_sp_el1 = u.reg_read(a64.UC_ARM64_REG_SP)
            elr = u.reg_read(a64.UC_ARM64_REG_ELR_EL1)
            sp_el0 = u.reg_read(a64.UC_ARM64_REG_SP_EL0)
            ttbr0 = u.reg_read(a64.UC_ARM64_REG_TTBR0_EL1)
            api_va = u.reg_read(a64.UC_ARM64_REG_X0)
            self._verify_el0_user_page_table(ttbr0, elr, sp_el0, api_va)
            self.el0_entries_verified += 1
            self._in_el0 = True
            u.reg_write(a64.UC_ARM64_REG_SP, sp_el0)
            self._next_pc_override = elr
            u.emu_stop()
            return
        if intno == 2 and self._in_el0:
            insn = self._r32(pc - 4)
            if (insn & 0xFFE0001F) == 0xD4000001:  # SVC #imm16 from EL0
                imm16 = (insn >> 5) & 0xFFFF
                esr = (0x15 << 26) | (1 << 25) | imm16
                vbar = u.reg_read(a64.UC_ARM64_REG_VBAR_EL1)
                sp_el0_now = u.reg_read(a64.UC_ARM64_REG_SP)
                self._in_el0 = False
                u.reg_write(a64.UC_ARM64_REG_SP_EL0, sp_el0_now)
                u.reg_write(a64.UC_ARM64_REG_SP, self._saved_sp_el1)
                u.reg_write(a64.UC_ARM64_REG_ESR_EL1, esr)
                u.reg_write(a64.UC_ARM64_REG_ELR_EL1, pc)
                tramp = struct.pack(
                    '<IIIIQ',
                    0xD2800005,  # movz x5, #0 (SPSR_EL1 = EL0t)
                    0xD5184005,  # msr spsr_el1, x5
                    0x58000045,  # ldr x5, [pc, #8]
                    0xD61F00A0,  # br x5
                    vbar + 0x400,
                )
                u.mem_write(SVC_TRAMP_ADDR, tramp)
                self._next_pc_override = SVC_TRAMP_ADDR
                u.emu_stop()
                return

        trap = self._traps.get(pc)
        if trap is None:
            lr = u.reg_read(a64.UC_ARM64_REG_LR)
            raise RuntimeError(f'{self.target}: unexpected interrupt {intno} at PC={pc:#x} LR={lr:#x} el0={self._in_el0}')
        name, fn = trap
        ret = fn(u)
        lr = u.reg_read(a64.UC_ARM64_REG_LR)
        if ret == -777777:
            u.reg_write(a64.UC_ARM64_REG_PC, self._nor_cb_tramp)
            return
        if ret == -888888:
            u.reg_write(a64.UC_ARM64_REG_X0, 0)
            self._next_pc_override = lr
            u.emu_stop()
            return
        if ret == -999999:
            u.reg_write(a64.UC_ARM64_REG_X0, self._yield_bg_ret & 0xFFFFFFFFFFFFFFFF)
            self._next_pc_override = lr
            u.emu_stop()
            return
        if name == 'TASK_DELAY' and not self._in_bg and self._step_bg_on_delay:
            u.reg_write(a64.UC_ARM64_REG_X0, 0)
            self._next_pc_override = lr
            self._fg_yielded = True
            u.emu_stop()
            return
        u.reg_write(a64.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
        u.reg_write(a64.UC_ARM64_REG_PC, lr)

    def _save_regs(self) -> dict[int, int]:
        a64 = self._a64
        rids = [
            *(getattr(a64, f'UC_ARM64_REG_X{i}') for i in range(29)),
            a64.UC_ARM64_REG_FP, a64.UC_ARM64_REG_LR, a64.UC_ARM64_REG_SP,
            a64.UC_ARM64_REG_PC, a64.UC_ARM64_REG_NZCV,
        ]
        return {r: self.uc.reg_read(r) for r in rids}

    def _load_regs(self, saved: dict[int, int]) -> None:
        for r, v in saved.items():
            self.uc.reg_write(r, v)

    def _run_until_halt_or_yield(self, start_pc: int, max_slices: int = 1024) -> int:
        a64 = self._a64
        cur = start_pc
        for _ in range(max_slices):
            self._next_pc_override = None
            self._pending_host_op = None
            self.uc.emu_start(cur, HALT_ADDR, count=1_500_000)
            if self._pending_host_op is not None:
                op = self._pending_host_op
                self._pending_host_op = None
                op()
                cur = self._next_pc_override or self.uc.reg_read(a64.UC_ARM64_REG_PC)
                continue
            if not self._in_bg and self._fg_yielded:
                return self._next_pc_override or self.uc.reg_read(a64.UC_ARM64_REG_PC)
            if self._next_pc_override is not None:
                cur = self._next_pc_override
                if self._in_bg and not self._in_el0 and cur != SVC_TRAMP_ADDR:
                    # BG task yielded at TASK_DELAY
                    return cur
                continue
            pc_now = self.uc.reg_read(a64.UC_ARM64_REG_PC)
            if pc_now == HALT_ADDR:
                return HALT_ADDR
            cur = pc_now
        raise RuntimeError(f'{self.target}: execution slice limit exceeded near {cur:#x}')

    def call_va(self, va: int, *args: int, step_bg: bool = False) -> int:
        a64 = self._a64
        self._in_bg = False
        self._step_bg_on_delay = step_bg
        for i, val in enumerate(args):
            self.uc.reg_write(getattr(a64, f'UC_ARM64_REG_X{i}'), val & 0xFFFFFFFFFFFFFFFF)
        self.uc.reg_write(a64.UC_ARM64_REG_SP, FG_STACK_TOP)
        self.uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
        cur_pc = va
        for _ in range(400):
            self._fg_yielded = False
            next_pc = self._run_until_halt_or_yield(cur_pc)
            if not self._fg_yielded:
                break
            saved_fg = self._save_regs()
            saved_fg[a64.UC_ARM64_REG_PC] = next_pc
            self.step_all_bg_tasks()
            self._load_regs(saved_fg)
            self._in_bg = False
            self._step_bg_on_delay = step_bg
            cur_pc = next_pc
        self._step_bg_on_delay = False
        return self.uc.reg_read(a64.UC_ARM64_REG_X0)

    def step_bg_task(self, idx: int) -> None:
        if idx >= len(self.bg_tasks):
            return
        t = self.bg_tasks[idx]
        if t['done']:
            return
        a64 = self._a64
        self._in_bg = True
        if not t['started']:
            t['started'] = True
            self.uc.reg_write(a64.UC_ARM64_REG_X0, t['ctx'])
            self.uc.reg_write(a64.UC_ARM64_REG_SP, t['sp'])
            self.uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            start_pc = t['entry']
        else:
            self._load_regs(t['regs'])
            start_pc = t['regs'][a64.UC_ARM64_REG_PC]
        end_pc = self._run_until_halt_or_yield(start_pc)
        saved = self._save_regs()
        saved[a64.UC_ARM64_REG_PC] = end_pc
        t['regs'] = saved
        if end_pc == HALT_ADDR:
            t['done'] = True
        self._in_bg = False

    def step_all_bg_tasks(self, rounds: int = 1) -> None:
        for _ in range(rounds):
            n = len(self.bg_tasks)
            for idx in range(n):
                self.step_bg_task(idx)

    def dispatch_system_event(self, event_id: int, *, step_bg: bool = True) -> int:
        msg_va = WORK_RAM_BASE + 0x00180000
        self.uc.mem_write(msg_va, b'\x00' * 64)
        self._w32(msg_va + 32, event_id)
        return self.call_va(self.boot_site, msg_va, 0, step_bg=step_bg)


def run_adversarial_port_fuzzing(artifacts: dict) -> list[dict]:
    """Drive actual AArch64 BOOT.BIN fx_core_port_validate + publish against 12 adversarial P_*.BIN mutations."""
    prof = pp.PROFILES[artifacts['target']]
    port_tag = pp.port_target_tag(artifacts['target'], prof['sha256'])
    port_card_path = f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN'
    base_port = bytearray(artifacts['port_bin'])
    hdr = bcf.HEADER.unpack_from(base_port)
    rx_bytes, rw_file_bytes, _rw_mem, reloc_off, reloc_cnt, imp_cnt, hashes_off, _iat_off = hdr[6:14]
    services_off = hdr[17]

    def restamp(m: bytearray) -> bytes:
        struct.pack_into('<I', m, 12, _recompute_port_crc32(m))
        return bytes(m)

    cases: list[tuple[str, bytes, tuple[int, ...]]] = []

    # 1. Corrupted magic
    m = bytearray(base_port)
    struct.pack_into('<I', m, 0, 0xDEADBEEF)
    cases.append(('corrupted_magic', restamp(m), (FX_INTEGRITY,)))

    # 2. Wrong ABI version (v2 instead of v3)
    m = bytearray(base_port)
    struct.pack_into('<I', m, 4, 2)
    cases.append(('wrong_abi_v2', restamp(m), (FX_INTEGRITY,)))

    # 3. Corrupted payload byte (CRC-32 mismatch)
    m = bytearray(base_port)
    m[bcf.HEADER.size + 16] ^= 0x5A
    cases.append(('bad_crc32', bytes(m), (FX_INTEGRITY,)))

    # 4. Wrong application SHA-256
    m = bytearray(base_port)
    m[16] ^= 0xFF
    cases.append(('wrong_application_sha256', restamp(m), (FX_INTEGRITY,)))

    # 5. Wrong Core semantic ABI SHA-256
    m = bytearray(base_port)
    m[48] ^= 0xFF
    cases.append(('wrong_core_abi_sha256', restamp(m), (FX_INTEGRITY,)))

    # 6. Unaligned rx_bytes
    m = bytearray(base_port)
    struct.pack_into('<I', m, 80, rx_bytes + 4)
    cases.append(('unaligned_rx_bytes', restamp(m), (FX_BOUNDS,)))

    # 7. Out-of-bounds relocation target offset
    m = bytearray(base_port)
    struct.pack_into('<I', m, reloc_off + (reloc_cnt - 1) * 4, rx_bytes + rw_file_bytes + 64)
    cases.append(('reloc_offset_oob', restamp(m), (FX_INTEGRITY,)))

    # 8. Unsorted / duplicate relocation table
    m = bytearray(base_port)
    first_rel = struct.unpack_from('<I', m, reloc_off)[0]
    struct.pack_into('<I', m, reloc_off + 4, first_rel)
    cases.append(('reloc_unsorted_duplicate', restamp(m), (FX_INTEGRITY,)))

    # 9. Missing mandatory header relocation slot (remove slot 0 = FxCorePort.install from reloc table)
    m = bytearray(base_port[:reloc_off]) + bytearray(base_port[reloc_off + 4:])
    struct.pack_into('<I', m, 96, reloc_cnt - 1)
    cases.append(('reloc_missing_header_slot', restamp(m), (FX_INTEGRITY,)))

    # 10. Unaligned FxCorePort.services offset
    m = bytearray(base_port)
    struct.pack_into('<Q', m, 136, services_off + 4)
    cases.append(('unaligned_services_offset', restamp(m), (FX_BOUNDS,)))

    # 11. Truncated FxPortServicesV3.bytes field
    m = bytearray(base_port)
    struct.pack_into('<I', m, services_off + 4, 16)
    cases.append(('truncated_services_v3', restamp(m), (FX_INTEGRITY,)))

    # 12. Unknown 64-bit Core IAT import hash (valid header & CRC, fails closed in fx_core_port_resolve_iat)
    if imp_cnt > 0:
        m = bytearray(base_port)
        struct.pack_into('<Q', m, hashes_off, 0xCAFEBABEDEADC0DE)
        cases.append(('unknown_core_iat_hash', restamp(m), (FX_CAPABILITY,)))

    results = []
    for case_name, mutated_port, allowed_codes in cases:
        vm = FullBinaryUnicornVM(artifacts)
        vm.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
        vm.seed_card_file(port_card_path, mutated_port)
        vm.dispatch_system_event(vm.port['EVT_CREATE_2ND'], step_bg=True)
        stage = vm._r32(CONTROL_ADDR + 20)
        res = vm._r32(CONTROL_ADDR + 24)
        gate = vm._r32(CONTROL_ADDR + 4)
        del vm
        gc.collect()
        if stage != FX_BOOT_STAGE_PORT_VALIDATE or res not in allowed_codes or (gate & FX_BOOT_GATE_COMMITTED):
            raise AssertionError(
                f'{artifacts["target"]} fuzz case {case_name} did not fail closed: '
                f'stage={stage} res={res} expected={allowed_codes} gate={gate:#x}'
            )
        results.append({'case': case_name, 'stage': stage, 'result': res, 'passed': True})
    return results


def run_oom_mid_init_checks(artifacts: dict) -> list[dict]:
    """Verify OOM on P_*.BIN copy and OOM on FxCoreRuntime alloc fail closed with zero route patches."""
    prof = pp.PROFILES[artifacts['target']]
    port_tag = pp.port_target_tag(artifacts['target'], prof['sha256'])
    port_card_path = f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN'

    # Baseline clean run up to Stage 8 to discover exact allocator call indices for Port copy & FxCoreRuntime
    probe_vm = FullBinaryUnicornVM(artifacts)
    probe_vm.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
    probe_vm.seed_card_file(port_card_path, artifacts['port_bin'])

    port_size_min = len(artifacts['port_bin']) - 4096
    results = []
    for label, min_sz, exp_stage in (
        ('oom_port_pie_ddr_copy', max(65536, port_size_min), FX_BOOT_STAGE_PORT_COPY),
        ('oom_fx_core_runtime_init', 240_000, FX_BOOT_STAGE_PORT_INSTALL),
    ):
        vm = FullBinaryUnicornVM(artifacts)
        vm.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
        vm.seed_card_file(port_card_path, artifacts['port_bin'])
        if label == 'oom_port_pie_ddr_copy':
            # Fail after BOOT.BIN itself has loaded (BOOT.BIN is ~350 KiB; Port copy is next >64 KiB alloc after stage>=4)
            orig_alloc = vm._traps[vm.port['HEAP_ALLOCATE']][1]

            def _fail_port_copy(u, _orig=orig_alloc, _vm=vm):
                if _vm._r32(CONTROL_ADDR + 20) == FX_BOOT_STAGE_PORT_COPY:
                    return 0
                return _orig(u)

            vm._traps[vm.port['HEAP_ALLOCATE']] = ('HEAP_ALLOCATE', _fail_port_copy)
        else:
            vm.fail_next_alloc_min = min_sz
            # Arm only once BOOT.BIN enters stage >= 5 so BOOT.BIN load itself succeeds
            vm.fail_next_alloc_min = 0
            orig_alloc = vm._traps[vm.port['HEAP_ALLOCATE']][1]
            armed = [True]

            def _fail_rt(u, _orig=orig_alloc, _vm=vm):
                sz = u.reg_read(vm._a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                if armed[0] and _vm._r32(CONTROL_ADDR + 20) >= FX_BOOT_STAGE_PORT_COPY and 200_000 <= sz <= 320_000:
                    armed[0] = False
                    return 0
                return _orig(u)

            vm._traps[vm.port['HEAP_ALLOCATE']] = ('HEAP_ALLOCATE', _fail_rt)

        vm.dispatch_system_event(vm.port['EVT_CREATE_2ND'], step_bg=True)
        stage = vm._r32(CONTROL_ADDR + 20)
        res = vm._r32(CONTROL_ADDR + 24)
        gate = vm._r32(CONTROL_ADDR + 4)
        # Confirm zero veneers committed and stock routes unpatched
        non_boot_patched = sum(
            1 for r in vm.info['routes']
            if r['site'] != vm.boot_site and vm._r32(r['site']) != int.from_bytes(bytes.fromhex(r['before']), 'little')
        )
        del vm
        gc.collect()
        if stage != exp_stage or res != FX_BUDGET or (gate & FX_BOOT_GATE_COMMITTED) or non_boot_patched != 0:
            raise AssertionError(
                f'{artifacts["target"]} {label} failed: stage={stage} (want {exp_stage}) '
                f'res={res} (want {FX_BUDGET}) gate={gate:#x} patched={non_boot_patched}'
            )
        results.append({'case': label, 'stage': stage, 'result': res, 'routes_mutated': non_boot_patched, 'passed': True})
    del probe_vm
    return results


def run_cold_xip_probe(artifacts: dict) -> str:
    """Probe pure Cold-XIP SOLID route migration (PA == VA < 0xa00000000) and verify clean fail-closed or fix."""
    prof = pp.PROFILES[artifacts['target']]
    port_tag = pp.port_target_tag(artifacts['target'], prof['sha256'])
    vm = FullBinaryUnicornVM(artifacts, solid_xip=True)
    vm.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
    vm.seed_card_file(f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN', artifacts['port_bin'])
    vm.dispatch_system_event(vm.port['EVT_CREATE_2ND'], step_bg=True)
    stage = vm._r32(CONTROL_ADDR + 20)
    res = vm._r32(CONTROL_ADDR + 24)
    gate = vm._r32(CONTROL_ADDR + 4)
    non_boot_patched = sum(
        1 for r in vm.info['routes']
        if r['site'] != vm.boot_site and vm._r32(r['site']) != int.from_bytes(bytes.fromhex(r['before']), 'little')
    )
    del vm
    gc.collect()
    if stage == FX_BOOT_STAGE_COMPLETE and res == FX_OK and (gate & FX_BOOT_GATE_COMMITTED):
        return 'PASS_COLD_XIP_MIGRATED'
    if stage == FX_BOOT_STAGE_PORT_INSTALL and res == FX_CAPABILITY and not (gate & FX_BOOT_GATE_COMMITTED) and non_boot_patched == 0:
        return 'FAIL_CLOSED_STAGE6_FX_CAPABILITY_GUARDED_CTX_MAP'
    raise AssertionError(
        f'{artifacts["target"]} cold-XIP probe unexpected state: stage={stage} res={res} '
        f'gate={gate:#x} patched={non_boot_patched}'
    )


class UnicornPtpTransport:
    """Adapter exposing live Unicorn AArch64 PTP veneers to unmodified host/ptp_*.py clients."""

    def __init__(self, vm: FullBinaryUnicornVM, ptp_lookup_site: int, req_q_va: int) -> None:
        self.vm = vm
        self.req_q_va = req_q_va
        self._tx_id = 1
        self._descs: dict[int, tuple[int, int]] = {}
        for op in (FX_PTP_HELLO, FX_PTP_SUBMIT, FX_PTP_FETCH, FX_PTP_CONTROL):
            desc = vm.call_va(ptp_lookup_site, op)
            if not desc:
                raise AssertionError(f'{vm.target}: ptp_lookup({op:#x}) returned NULL')
            self._descs[op] = (desc, vm._r64(desc + 48))

    def _next_tx(self) -> int:
        tid = self._tx_id
        self._tx_id += 1
        return tid

    def read(self, opcode: int, params: tuple[int, ...] = (), max_bytes: int = 0) -> bytes:
        from ptp_client import PtpError
        del max_bytes
        desc, fn = self._descs[opcode]
        tx_id = self._next_tx()
        pkt = struct.pack('<IHHI', 12 + len(params) * 4, 1, opcode, tx_id)
        for p in params:
            pkt += struct.pack('<I', p & 0xFFFFFFFF)
        self.vm.ptp_tx_payloads.clear()
        self.vm.uc.mem_write(self.req_q_va, pkt)
        self.vm.call_va(fn, desc, self.req_q_va)
        if self.vm.ptp_last_resp_code == 0x2019:
            self.vm.step_all_bg_tasks(rounds=3)
            raise PtpError(0x2019)
        if self.vm.ptp_last_resp_code != 0x2001:
            raise PtpError(self.vm.ptp_last_resp_code)
        return self.vm.ptp_tx_payloads[-1] if self.vm.ptp_tx_payloads else b''

    def write(self, opcode: int, params: tuple[int, ...] = (), data: bytes = b'') -> None:
        from ptp_client import PtpError
        desc, fn = self._descs[opcode]
        tx_id = self._next_tx()
        pkt = struct.pack('<IHHI', 12 + len(params) * 4, 1, opcode, tx_id)
        for p in params:
            pkt += struct.pack('<I', p & 0xFFFFFFFF)
        self.vm.uc.mem_write(self.vm.ptp_payload_addr, bytes(data))
        self.vm.uc.mem_write(self.req_q_va, pkt)
        self.vm.uc.mem_write(
            self.vm.ptp_incoming_addr,
            struct.pack('<IHHI', 12 + len(data), 2, opcode, tx_id),
        )
        self.vm.call_va(fn, desc, self.req_q_va)
        if self.vm.ptp_last_resp_code != 0x2001:
            raise PtpError(self.vm.ptp_last_resp_code)
        self.vm.step_all_bg_tasks(rounds=4)


def run_full_lifecycle_target(artifacts: dict, work_dir: Path) -> dict:
    """Run the complete 6-phase binary E2E lifecycle on one camera target."""
    t0 = time.monotonic()
    target = artifacts['target']
    prof = pp.PROFILES[target]
    tag = pp.firmware_tag(prof['sha256'])
    port_tag = pp.port_target_tag(target, prof['sha256'])

    # Phase 0, 1 & 2: Cold-XIP SOLID probe + Adversarial binary fuzzing + OOM mid-init checks
    cold_xip_status = run_cold_xip_probe(artifacts)
    fuzz_results = run_adversarial_port_fuzzing(artifacts)
    oom_results = run_oom_mid_init_checks(artifacts)

    # Phase 3A (Boot 1): Fresh card cold boot (Enable: Off) -> Setup Menu OOM rollback + retry -> Toggle Enable (Next On) -> Clean Shutdown
    vm1 = FullBinaryUnicornVM(artifacts)
    wlms = build_test_wlm_packages(target, work_dir, vm1.nor_res1_chip_off, vm1.nor_res1_orig_bytes)

    vm1.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
    vm1.seed_card_file(f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN', artifacts['port_bin'])
    vm1.seed_card_file('A:\\FENESTRA\\LOADORD.TXT', b'res_init.wlm\nnor_mod.wlm\nel0_good.wlm\nel0_bad.wlm\n')
    for fname in ('res_init.wlm', 'nor_mod.wlm', 'el0_good.wlm', 'el0_bad.wlm', 'PATCH.NOR'):
        vm1.seed_card_file(f'A:\\FENESTRA\\{fname}', wlms[fname])

    # Realistic cold-boot sequence: pre-power PENDING passes through Step-4 & early hooks with 0 tasks,
    # PowerOnBoot stamps CTRL+48 with phase==0, then slot-0 CARD_MOUNT (READY) completes full boot!
    vm1.card_mount_pending = True
    for pre_ev in (
        vm1.port['EVT_CREATE_2ND'],
        vm1.port['EVT_INIT_2ND'],
        vm1.port['EVT_ALL_APP_READY'],
        vm1.port['EVT_APP_READY'],
    ):
        vm1.dispatch_system_event(pre_ev, step_bg=False)
    if vm1._r32(CONTROL_ADDR + 0) != 0 or vm1.bg_tasks:
        raise AssertionError(f'{target}: pre-power PENDING spawned work or mutated phase={vm1._r32(CONTROL_ADDR + 0)}')
    vm1.dispatch_system_event(vm1.port.get('EVT_POWER_ON', vm1.port['EVT_APP_READY'] + 1), step_bg=False)
    if vm1._r32(CONTROL_ADDR + 0) != 0 or (vm1._r64(CONTROL_ADDR + 48) & 1) == 0:
        raise AssertionError(
            f'{target}: PowerOnBoot did not stamp CTRL+48 with phase==0: '
            f'phase={vm1._r32(CONTROL_ADDR + 0)} pon={vm1._r64(CONTROL_ADDR + 48):#x}'
        )
    vm1.card_mount_pending = False
    vm1.dispatch_system_event(vm1.port['EVT_CARD_MOUNT'], step_bg=True)
    if vm1._r32(CONTROL_ADDR + 20) != FX_BOOT_STAGE_COMPLETE or vm1._r32(CONTROL_ADDR + 24) != FX_OK:
        raise AssertionError(f'{target}: Boot 1 cold CARD_MOUNT did not reach COMPLETE')
    boot1_state_va = vm1._r64(CONTROL_ADDR + 8)

    # Stock GUI publishes PAGE_ROOTS[2] right before EVT_APP_READY; verify transient OOM rollback (R77-79) + retry!
    vm1._w64(vm1.port['PAGE_ROOTS'] + 2 * 8, PAGE_ARRAY_BASE)
    vm1.fail_next_alloc_min = 2048
    vm1.dispatch_system_event(vm1.port['EVT_APP_READY'], step_bg=False)
    if vm1._r64(vm1.setup_page_va + 80) != vm1.port['SETUP_DESCRIPTOR']:
        raise AssertionError(f'{target}: Setup descriptor mutated despite transient text-bank OOM!')
    vm1.dispatch_system_event(vm1.port['EVT_APP_READY'], step_bg=True)
    if vm1._r64(vm1.setup_page_va + 80) != boot1_state_va:
        raise AssertionError(f'{target}: Setup menu failed to attach cleanly on retry!')

    def _find_row_cb_on(v: FullBinaryUnicornVM, page_va: int, row_id: int) -> int:
        desc_va = v._r64(page_va + 80)
        rows_va = v._r64(desc_va + 16)
        evts_va = v._r64(desc_va + 24)
        cnt = v._r16(desc_va + 32)
        for r_i in range(cnt):
            rid = v._r32(rows_va + r_i * 44 + 24)
            if rid == row_id:
                handlers_va = v._r64(evts_va + r_i * 8)
                for h_i in range(24):
                    ev = v._r32(handlers_va + h_i * 32 + 0)
                    cb = v._r64(handlers_va + h_i * 32 + 8)
                    if ev in (0x3FD, 0x3FE, 0x3CA, 0x3F2):
                        break
                    if cb >= DDR_MIN:
                        return cb
        raise AssertionError(f'{target}: row_id {row_id:#x} not found in page {page_va:#x}')

    p1_fenestra = vm1.call_va(vm1.prof['functions']['camera.menu.page.get'], 2, 0x7000)
    enable_cb1 = _find_row_cb_on(vm1, p1_fenestra, 0x7FF5)
    vm1.call_va(enable_cb1, 0)  # Toggle Enable: Off -> Next On (writes real S_<TAG6>.0 journal on card!)
    vm1.step_all_bg_tasks(rounds=4)
    if f'A:\\FENESTRA\\S_{tag}.0' not in vm1.card_files and f'A:\\FENESTRA\\S_{tag}.1' not in vm1.card_files:
        raise AssertionError(f'{target}: Boot 1 Enable toggle did not persist S_{tag}.0/.1 startup journal!')
    vm1.dispatch_system_event(vm1.port['EVT_SHUTDOWN'], step_bg=True)
    persisted_card_files = dict(vm1.card_files)
    del vm1
    gc.collect()

    # Phase 3B (Boot 2): Reboot with persisted S_<TAG6>.0 journal + pre-seeded Virtual NVM A/B slots!
    vm = FullBinaryUnicornVM(artifacts)
    for cpath, cbytes in persisted_card_files.items():
        vm.seed_card_file(cpath, cbytes)

    # Pre-seed Virtual NVM A/B slots for first replayable block:
    #   .0 = valid generation 1 (payload b"REPLAY_OK_GEN01!...")
    #   .1 = CORRUPTED CRC-32 generation 2 (must be rejected & quarantined/ignored, falling back to .0!)
    bid0, bid0_ram, bid0_sz = vm.info['nvm_guard']['replay_blocks'][0]
    replay_payload = (b'REPLAY_OK_GEN01!' * ((bid0_sz // 16) + 1))[:bid0_sz]
    app_sha_raw = bytes.fromhex(prof['sha256'])

    def _pack_fnvm(block_id: int, gen: int, payload: bytes, *, corrupt_crc: bool = False) -> bytes:
        hdr_prefix = struct.pack('<4s3I32sQ2I', b'FNVM', 1, 72, 0, app_sha_raw, gen, block_id, len(payload))
        crc = zlib.crc32(payload, zlib.crc32(hdr_prefix)) & 0xFFFFFFFF
        if corrupt_crc:
            crc ^= 0xDEADBEEF
        return hdr_prefix + struct.pack('<2I', crc, 0) + payload

    nvm_dir = f'A:\\FENESTRA\\NVM\\{tag}'
    nvm_b0_base = f'{nvm_dir}\\B_{bid0:02X}' if bid0 <= 0xFF else f'{nvm_dir}\\B_{bid0:03X}'
    vm.seed_card_file(f'{nvm_b0_base}.0', _pack_fnvm(bid0, 1, replay_payload, corrupt_crc=False))
    vm.seed_card_file(f'{nvm_b0_base}.1', _pack_fnvm(bid0, 2, b'\xFF' * bid0_sz, corrupt_crc=True))

    # Execute Boot 2 cold boot via 0x401fd000 Frozen Card Loader (auto-activates LOADORD.TXT modules & latches NVM!)
    vm.dispatch_system_event(vm.port['EVT_CREATE_2ND'], step_bg=True)
    vm.step_all_bg_tasks(rounds=16)

    boot_phase = vm._r32(CONTROL_ADDR + 0)
    boot_gate = vm._r32(CONTROL_ADDR + 4)
    port_state_va = vm._r64(CONTROL_ADDR + 8)
    boot_stage = vm._r32(CONTROL_ADDR + 20)
    boot_result = vm._r32(CONTROL_ADDR + 24)
    if boot_phase != 4 or boot_stage != FX_BOOT_STAGE_COMPLETE or boot_result != FX_OK or not (boot_gate & FX_BOOT_GATE_COMMITTED):
        raise AssertionError(
            f'{target}: cold boot did not reach COMPLETE: phase={boot_phase} stage={boot_stage} '
            f'result={boot_result} gate={boot_gate:#x}'
        )
    if not port_state_va or not vm.core_runtime_addrs or (vm.core_runtime_addrs[0] & 0xF) != 0:
        raise AssertionError(f'{target}: invalid state/runtime alignment: state={port_state_va:#x} rt={vm.core_runtime_addrs}')
    if f'A:\\FENESTRA\\B_{tag}.FLG' not in vm.card_files:
        raise AssertionError(f'{target}: Boot 2 armed session did not create B_{tag}.FLG crash-guard flag!')

    # Verify all 24-byte veneers at 0x401a0000 and live B/BL instructions at every stock ROM route site!
    route_count = len(vm.info['routes'])
    for idx, r in enumerate(vm.info['routes']):
        v_addr = ARENA_ADDRESS + idx * 24
        if vm._r32(v_addr) != 0xA9BF47F0 or vm._r32(v_addr + 8) != 0xD61F0200:
            raise AssertionError(f'{target}: missing 24B veneer at {v_addr:#x} for route #{idx}')
        patched_word = vm._r32(r['site'])
        op_top = patched_word >> 26
        expected_top = 0x25 if r['link'] else 0x05
        if op_top != expected_top:
            raise AssertionError(f'{target}: route {r["site"]:#x} ({r["symbol"]}) not patched to B/BL: {patched_word:#x}')

    # Phase 4: Stock GUI publishes PAGE_ROOTS[2] -> Attach Setup Menu on Boot 2
    vm._w64(vm.port['PAGE_ROOTS'] + 2 * 8, PAGE_ARRAY_BASE)
    vm.dispatch_system_event(vm.port['EVT_APP_READY'], step_bg=True)
    if vm._r64(vm.setup_page_va + 80) != port_state_va:
        raise AssertionError(f'{target}: Boot 2 Setup menu failed to attach!')

    # Call live patched stock ROM menu_page veneer for Setup, Fenestra (0x7000), WonderLantern (0x7001)
    menu_page_site = vm.prof['functions']['camera.menu.page.get']
    menu_text_site = vm.prof['functions']['camera.menu.text.get']
    p_setup = vm.call_va(menu_page_site, 2, vm.port['SETUP_PAGE_ID'])
    p_fenestra = vm.call_va(menu_page_site, 2, 0x7000)
    p_wonder = vm.call_va(menu_page_site, 2, 0x7001)
    if not p_setup or not p_fenestra or not p_wonder:
        raise AssertionError(f'{target}: menu_page veneer returned NULL: {p_setup:#x} {p_fenestra:#x} {p_wonder:#x}')

    def _find_menu_row_callback(page_va: int, row_id: int) -> int:
        return _find_row_cb_on(vm, page_va, row_id)

    # Locate relocated Port base from veneer 0's target pointer, and Core base via fx_core_iat[0]!
    gate0_target = vm._r64(ARENA_ADDRESS + 16)
    port_table = artifacts['port_table']
    core_table = artifacts['core_table']
    gate0_off = port_table['fx_card_port_gate_0'][0]
    relocated_port_base = gate0_target - gate0_off
    port_hdr = bcf.HEADER.unpack_from(artifacts['port_bin'])
    hashes_off, iat_off = port_hdr[12], port_hdr[13]
    first_hash = struct.unpack_from('<Q', artifacts['port_bin'], hashes_off)[0]
    first_sym = next(nm for nm, hx in artifacts['core_report']['exports'].items() if int(hx, 16) == first_hash)
    relocated_core_base = vm._r64(relocated_port_base + iat_off) - core_table[first_sym][0]
    fn_mod_loaded = relocated_core_base + core_table['fx_native_module_loaded'][0]
    fn_set_easter_egg = relocated_core_base + core_table['fx_about_set_fenestra_easter_egg'][0]

    def _is_module_loaded(mod_id_str: str) -> int:
        s_va = WORK_RAM_BASE + 0x00181000
        vm.uc.mem_write(s_va, mod_id_str.encode('ascii') + b'\x00')
        return vm.call_va(fn_mod_loaded, s_va) & 0xFFFFFFFF

    res_loaded = _is_module_loaded('res_init')
    nor_loaded = _is_module_loaded('nor_mod')
    el0_good_loaded = _is_module_loaded('el0_good')
    el0_bad_loaded = _is_module_loaded('el0_bad')
    if res_loaded != 1 or nor_loaded != 1 or el0_good_loaded != 1 or el0_bad_loaded != 0:
        raise AssertionError(
            f'{target}: unexpected module states: res_init={res_loaded} nor_mod={nor_loaded} '
            f'el0_good={el0_good_loaded} el0_bad={el0_bad_loaded}'
        )
    if vm.el0_entries_verified < 2 or vm.el0_pt_checks_passed < 2:
        raise AssertionError(f'{target}: EL0 user gate did not execute real ERET/TTBR0 checks: {vm.el0_entries_verified}')

    # Verify live .nor resource 1 redirect through patched stock ROM nor_resource['site'] veneer!
    nor_ptr_site = vm.info['resource']['site']
    redirected_ptr = vm.call_va(nor_ptr_site, 1)
    redirected_bytes = bytes(vm.uc.mem_read(redirected_ptr, 16))
    if redirected_bytes != wlms['nor_replacement']:
        raise AssertionError(f'{target}: .nor pointer gate returned {redirected_bytes!r}, expected {wlms["nor_replacement"]!r}')

    # Verify Virtual NVM corrupt-slot fallback & PreparePhase RAM replay + live NVM write/read/erase veneers!
    replayed_ram = bytes(vm.uc.mem_read(bid0_ram, bid0_sz))
    if replayed_ram != replay_payload:
        raise AssertionError(f'{target}: Virtual NVM failed corrupt-newest-slot fallback replay into PreparePhase RAM!')

    nvm_write_site = vm.info['nvm_guard']['write_block_site']
    nvm_read_site = vm.info['nvm_guard']['read_block_site']
    nvm_erase_site = vm.info['nvm_guard']['erase_block_site']
    wbuf_va = NVM_SCRATCH_BASE
    rbuf_va = NVM_SCRATCH_BASE + 0x00200000
    new_nvm_data = (b'LIVE_V3_NVM_UPD!' * ((bid0_sz // 16) + 1))[:bid0_sz]
    vm.uc.mem_write(wbuf_va, new_nvm_data)
    vm.uc.mem_write(rbuf_va, b'\x00' * bid0_sz)
    w_rc = vm.call_va(nvm_write_site, bid0, wbuf_va, bid0_sz) & 0xFFFFFFFF
    r_rc = vm.call_va(nvm_read_site, bid0, rbuf_va, bid0_sz) & 0xFFFFFFFF
    if w_rc != 1 or r_rc != 1 or bytes(vm.uc.mem_read(rbuf_va, bid0_sz)) != new_nvm_data or vm.internal_nor_nvm_writes != 0:
        raise AssertionError(f'{target}: live NVM write/read veneer failed or leaked to internal NOR!')
    # Advance virtual timer > 300ms debounce and step loader so dirty block flushes to alternating card slot!
    vm.virtual_ticks += CNTFRQ_HZ  # +1000 ms
    vm.step_all_bg_tasks(rounds=4)
    slot1_flushed = vm.card_files.get(f'{nvm_b0_base}.1', b'')
    if len(slot1_flushed) != 72 + bid0_sz or slot1_flushed[72:] != new_nvm_data:
        raise AssertionError(f'{target}: debounced loader A/B flush did not overwrite corrupt .1 slot with valid record!')
    # Erase guarded block via patched erase_block_site veneer -> read_block_site returns 0 (erased)
    e_rc = vm.call_va(nvm_erase_site, bid0) & 0xFFFFFFFF
    r_after_erase = vm.call_va(nvm_read_site, bid0, rbuf_va, bid0_sz) & 0xFFFFFFFF
    if e_rc != 1 or r_after_erase != 0 or vm.internal_nor_nvm_writes != 0:
        raise AssertionError(f'{target}: live NVM erase veneer failed: e_rc={e_rc} r_after={r_after_erase}')
    # Write final persistent payload before shutdown flush verification
    final_nvm_data = (b'SHUTDOWN_NVM_OK!' * ((bid0_sz // 16) + 1))[:bid0_sz]
    vm.uc.mem_write(wbuf_va, final_nvm_data)
    vm.call_va(nvm_write_site, bid0, wbuf_va, bid0_sz)

    # Phase 5A: About Page 7-row (0x7002) + License Reader (0x7003) + Author easter-egg contract
    about_open_cb = _find_menu_row_callback(p_fenestra, 0x7FFC)
    if (vm.call_va(about_open_cb, 0) & 0xFFFFFFFF) != 1:
        raise AssertionError(f'{target}: fx_port_about_open_action failed')
    p_about = vm.call_va(menu_page_site, 2, 0x7002)
    p_reader = vm.call_va(menu_page_site, 2, 0x7003)
    if not p_about or not p_reader:
        raise AssertionError(f'{target}: About/Reader pages missing: {p_about:#x} {p_reader:#x}')
    about_desc = vm._r64(p_about + 80)
    about_row_cnt = vm._r16(about_desc + 32)
    if about_row_cnt != 7:
        raise AssertionError(f'{target}: About page expected 7 rows, got {about_row_cnt}')

    def _find_row_select_next(v: FullBinaryUnicornVM, page_va: int, row_id: int) -> int:
        desc_va = v._r64(page_va + 80)
        rows_va = v._r64(desc_va + 16)
        evts_va = v._r64(desc_va + 24)
        cnt = v._r16(desc_va + 32)
        for r_i in range(cnt):
            if v._r32(rows_va + r_i * 44 + 24) == row_id:
                handlers_va = v._r64(evts_va + r_i * 8)
                for h_i in range(24):
                    ev = v._r32(handlers_va + h_i * 32 + 0)
                    cb = v._r64(handlers_va + h_i * 32 + 8)
                    nxt = v._r64(handlers_va + h_i * 32 + 24)
                    if ev in (0x3FD, 0x3FE, 0x3CA, 0x3F2):
                        break
                    if cb >= DDR_MIN:
                        return nxt
        raise AssertionError(f'{target}: row_id {row_id:#x} handler not found on {page_va:#x}')

    # Verify default-empty Fenestra Contributors (0x7fe1) & Port Contributors (0x7fe3) rows
    # ALWAYS navigate to reader (0x7003) and open the Contributors list when no easter egg is active!
    vm._w64(p_reader + 24, vm.modal_surface_va)
    rdr_desc = vm._r64(p_reader + 80)
    rdr_hdr = vm._r64(rdr_desc + 8)
    rdr_text_id = vm._r32(rdr_hdr + 0x44)
    out_txt_ptr = WORK_RAM_BASE + 0x00184000
    out_txt_len = WORK_RAM_BASE + 0x00184008
    for author_rid, expected_hdr in ((0x7FE1, 'Fenestra Contributors'), (0x7FE3, 'Port Contributors')):
        if _find_row_select_next(vm, p_about, author_rid) != 0x7003:
            raise AssertionError(f'{target}: contributors row {author_rid:#x} should route to reader 0x7003')
        author_cb = _find_menu_row_callback(p_about, author_rid)
        if (vm.call_va(author_cb, 0) & 0xFFFFFFFF) != 1:
            raise AssertionError(f'{target}: contributors row {author_rid:#x} action should return 1')
        vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
        contrib_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
        if expected_hdr not in contrib_utf16 or '- R3tr0ooo' not in contrib_utf16:
            raise AssertionError(f'{target}: contributors list {author_rid:#x} mismatch: {contrib_utf16!r}')

    # Select multi-page License document (row 0x7fe4)
    license_cb = _find_menu_row_callback(p_about, 0x7FE4)
    vm.call_va(license_cb, 0)
    # Locate FxAboutState.work (8392 bytes before doc_buf "PolyForm Noncommercial") for accurate shaper metrics
    about_scan = bytes(vm.uc.mem_read(p_about, 0x38000))
    doc_off = about_scan.find(b'PolyForm Noncommercial')
    if doc_off < 8392:
        raise AssertionError(f'{target}: failed to locate FxAboutState.doc_buf inside {p_about:#x}')
    vm._about_work_va = p_about + doc_off - 8392
    vm.current_gui_page = p_reader
    rdr_cbs_va = vm._r64(p_reader + 40)
    rdr_open_cb = vm._r64(rdr_cbs_va + 0)
    rdr_close_cb = vm._r64(rdr_cbs_va + 8)
    prev_btn_cb = _find_menu_row_callback(p_reader, 0x7FE7)
    next_btn_cb = _find_menu_row_callback(p_reader, 0x7FE8)

    # Inject 1 transient text-measure failure on reader open -> verify retry via Next button recovers!
    vm.fail_next_text_measure = True
    vm.call_va(rdr_open_cb, p_reader)
    vm.call_va(next_btn_cb, 0)  # retries initial pagination and lands on page 1 (offset 0)

    # Read UTF-16 body text via live patched stock ROM menu_text veneer!
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    p1_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    if 'PolyForm' not in p1_utf16:
        raise AssertionError(f'{target}: About Reader page 1 text mismatch: {p1_utf16!r}')

    # Step Next -> page 2, then Prev -> back to page 1, then close Reader!
    vm.call_va(next_btn_cb, 0)
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    p2_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    vm.call_va(prev_btn_cb, 0)
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    p1_back_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    if p1_back_utf16 != p1_utf16:
        raise AssertionError(f'{target}: About Reader Prev did not restore page 1!')
    vm.call_va(rdr_close_cb, p_reader)

    # Positive FxAboutEasterEgg checks: BOTH Fenestra Author (0x7fe1) AND Port Author (0x7fe3)
    # including live AArch64 on_open(ctx) and on_close(ctx) callback execution!
    egg_base = WORK_RAM_BASE + 0x00188000
    egg_title_va = egg_base + 0x100
    egg_body_va = egg_base + 0x140
    egg_open_fn_va = egg_base + 0x200
    egg_close_fn_va = egg_base + 0x220
    egg_ctx_va = egg_base + 0x240
    # AArch64 stubs: on_open(ctx) increments *(uint32_t*)(ctx+0), on_close(ctx) increments *(uint32_t*)(ctx+4)
    # and records last ctx in *(uint64_t*)(ctx+8)
    on_open_code = struct.pack('<5I', 0xB9400001, 0x11000421, 0xB9000001, 0xF9000400, 0xD65F03C0)
    on_close_code = struct.pack('<5I', 0xB9400401, 0x11000421, 0xB9000401, 0xF9000800, 0xD65F03C0)
    vm.uc.mem_write(egg_open_fn_va, on_open_code)
    vm.uc.mem_write(egg_close_fn_va, on_close_code)
    vm.uc.mem_write(egg_ctx_va, b'\x00' * 32)
    egg_title = b'Fenestra Easter Egg\x00'
    egg_body = b'Hidden window unlocked.\x00'
    vm.uc.mem_write(egg_title_va, egg_title)
    vm.uc.mem_write(egg_body_va, egg_body)
    # FxAboutEasterEgg: title, body, body_bytes, reserved, on_open, on_close, ctx, scene
    vm.uc.mem_write(
        egg_base,
        struct.pack('<QQIIQQQQ', egg_title_va, egg_body_va, len(egg_body) - 1, 0,
                    egg_open_fn_va, egg_close_fn_va, egg_ctx_va, 0),
    )
    vm.call_va(fn_set_easter_egg, egg_base)
    if _find_row_select_next(vm, p_about, 0x7FE1) != 0x7003:
        raise AssertionError(f'{target}: populated FxAboutEasterEgg did not enable 0x7fe1 -> 0x7003')
    egg_row_cb = _find_menu_row_callback(p_about, 0x7FE1)
    if (vm.call_va(egg_row_cb, 0) & 0xFFFFFFFF) != 1:
        raise AssertionError(f'{target}: populated FxAboutEasterEgg action returned 0')
    vm.call_va(rdr_open_cb, p_reader)
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    egg_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    if 'Hidden window unlocked.' not in egg_utf16:
        raise AssertionError(f'{target}: FxAboutEasterEgg reader text mismatch: {egg_utf16!r}')
    if vm._r32(egg_ctx_va) != 1 or vm._r64(egg_ctx_va + 8) != egg_ctx_va:
        raise AssertionError(f'{target}: Fenestra easter egg on_open(ctx) did not fire properly')
    vm.call_va(rdr_close_cb, p_reader)
    if vm._r32(egg_ctx_va + 4) != 1 or vm._r64(egg_ctx_va + 16) != egg_ctx_va:
        raise AssertionError(f'{target}: Fenestra easter egg on_close(ctx) did not fire properly')
    vm.call_va(fn_set_easter_egg, 0)
    if _find_row_select_next(vm, p_about, 0x7FE1) != 0x7003:
        raise AssertionError(f'{target}: resetting FxAboutEasterEgg to NULL broke 0x7fe1 -> 0x7003')
    if (vm.call_va(egg_row_cb, 0) & 0xFFFFFFFF) != 1:
        raise AssertionError(f'{target}: resetting FxAboutEasterEgg to NULL did not fall back to list')
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    fallback_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    if 'Fenestra Contributors' not in fallback_utf16 or '- R3tr0ooo' not in fallback_utf16:
        raise AssertionError(f'{target}: resetting FxAboutEasterEgg to NULL did not restore Contributors list: {fallback_utf16!r}')

    # Positive Port Author Easter Egg (0x7fe3): populate board->about.easter_egg, sync via about_page_opened, open/close, restore!
    fn_port_board = relocated_core_base + core_table['fx_port_board'][0]
    board_va = vm.call_va(fn_port_board)
    port_egg_slot_va = board_va + 576  # offsetof(FxPortBoardProfile, about.easter_egg)
    port_egg_va = egg_base + 0x300
    port_title_va = egg_base + 0x380
    port_body_va = egg_base + 0x3c0
    port_ctx_va = egg_base + 0x440
    port_title = b'Port Author Easter Egg\x00'
    port_body = b'Port secret unlocked via board.about.easter_egg.\x00'
    vm.uc.mem_write(port_title_va, port_title)
    vm.uc.mem_write(port_body_va, port_body)
    vm.uc.mem_write(port_ctx_va, b'\x00' * 32)
    vm.uc.mem_write(
        port_egg_va,
        struct.pack('<QQIIQQQQ', port_title_va, port_body_va, len(port_body) - 1, 0,
                    egg_open_fn_va, egg_close_fn_va, port_ctx_va, 0),
    )
    about_cbs_va = vm._r64(p_about + 40)
    about_open_cb = vm._r64(about_cbs_va + 0)
    about_close_cb = vm._r64(about_cbs_va + 8)
    saved_port_egg = vm._r64(port_egg_slot_va)
    vm._w64(port_egg_slot_va, port_egg_va)
    try:
        vm.call_va(about_open_cb, p_about)
        vm.call_va(about_close_cb, p_about)
        if _find_row_select_next(vm, p_about, 0x7FE3) != 0x7003:
            raise AssertionError(f'{target}: populated Port Author easter egg did not enable 0x7fe3 -> 0x7003')
        port_egg_row_cb = _find_menu_row_callback(p_about, 0x7FE3)
        if (vm.call_va(port_egg_row_cb, 0) & 0xFFFFFFFF) != 1:
            raise AssertionError(f'{target}: populated Port Author easter egg action returned 0')
        vm.call_va(rdr_open_cb, p_reader)
        vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
        pegg_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
        if 'Port secret unlocked' not in pegg_utf16:
            raise AssertionError(f'{target}: Port Author easter egg reader text mismatch: {pegg_utf16!r}')
        if vm._r32(port_ctx_va) != 1 or vm._r64(port_ctx_va + 8) != port_ctx_va:
            raise AssertionError(f'{target}: Port Author easter egg on_open(ctx) did not fire properly')
        vm.call_va(rdr_close_cb, p_reader)
        if vm._r32(port_ctx_va + 4) != 1 or vm._r64(port_ctx_va + 16) != port_ctx_va:
            raise AssertionError(f'{target}: Port Author easter egg on_close(ctx) did not fire properly')
    finally:
        vm._w64(port_egg_slot_va, saved_port_egg)
        vm.call_va(about_open_cb, p_about)
        vm.call_va(about_close_cb, p_about)
    if _find_row_select_next(vm, p_about, 0x7FE3) != 0x7003:
        raise AssertionError(f'{target}: resetting Port Contributors easter egg to NULL broke 0x7fe3 -> 0x7003')
    port_row_cb = _find_menu_row_callback(p_about, 0x7FE3)
    if (vm.call_va(port_row_cb, 0) & 0xFFFFFFFF) != 1:
        raise AssertionError(f'{target}: resetting Port Contributors easter egg to NULL did not fall back to list')
    vm.call_va(menu_text_site, 0, rdr_text_id, out_txt_ptr, out_txt_len)
    pfallback_utf16 = bytes(vm.uc.mem_read(vm._r64(out_txt_ptr), vm._r32(out_txt_len))).decode('utf-16-le', errors='replace')
    if 'Port Contributors' not in pfallback_utf16 or '- R3tr0ooo' not in pfallback_utf16:
        raise AssertionError(f'{target}: resetting Port Contributors easter egg to NULL did not restore list: {pfallback_utf16!r}')
    vm.current_gui_page = 0

    # Phase 5B: Safe Format (0x18 / 0x1e) via live patched stock ROM veneers
    vm.seed_card_file('A:\\DCIM\\100NIKON\\DSC_0001.NEF', b'RAW_IMAGE_DATA')
    vm.seed_card_file('A:\\USERDATA\\KEEP_ME.TXT', b'USER_NOTES_SAFE')
    drive_str_va = WORK_RAM_BASE + 0x00185000
    vm.uc.mem_write(drive_str_va, b'A:\\\x00')
    fmt_site = vm.info['card_fmt']['format_site']
    fmt_mbr_site = vm.info['card_fmt']['format_mbr_site']
    sf_rc1 = vm.call_va(fmt_site, drive_str_va) & 0xFFFFFFFF
    sf_rc2 = vm.call_va(fmt_mbr_site, drive_str_va) & 0xFFFFFFFF
    if (sf_rc1 != 0 or sf_rc2 != 0 or 'A:\\DCIM\\100NIKON\\DSC_0001.NEF' in vm.card_files
            or 'A:\\FENESTRA\\BOOT.BIN' not in vm.card_files
            or 'A:\\USERDATA\\KEEP_ME.TXT' not in vm.card_files
            or vm.stock_format_passthrough_calls != 0):
        raise AssertionError(f'{target}: Safe Format veneer failed to protect FENESTRA/USERDATA or scrub DCIM!')
    # Toggle Safe Format OFF (row 0x7ff8) -> confirm pass-through to stock format -> toggle back ON
    sf_toggle_cb = _find_menu_row_callback(p_fenestra, 0x7FF8)
    vm.call_va(sf_toggle_cb, 0)
    vm.call_va(fmt_site, drive_str_va)
    if vm.stock_format_passthrough_calls != 1:
        raise AssertionError(f'{target}: Safe Format toggle-off did not pass through to stock format!')
    vm.call_va(sf_toggle_cb, 0)

    # Phase 5C: Scale-2 Full 9/9 PTP Host-Client Parity + >1 KiB Negotiated Payload + OOM Fallback + Detach
    from ptp_client import BackendError, Client
    from ptp_linux import LinuxBridge
    from ptp_observe import Observation
    from ptp_rtos import RtosDebug

    usb_toggle_cb = _find_menu_row_callback(p_fenestra, 0x7FF7)
    live_bytes_before_usb = sum(vm.live_allocs.values())
    vm.call_va(usb_toggle_cb, 0)  # Enable USB Debug -> allocates 256 KiB*3 ext buffer slab!
    vm.step_all_bg_tasks(rounds=2)
    ptp_routes = {r['symbol']: r['site'] for r in vm.info['routes']}
    ptp_lookup_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_lookup'))
    ptp_session_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_session'))
    ptp_ops_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_operations'))

    ops_out_va = WORK_RAM_BASE + 0x00186000
    ops_bytes = vm.call_va(ptp_ops_site, ops_out_va, 128, vm.ptp_ops_buf_va) & 0xFFFFFFFF
    ops_cnt = vm._r32(ops_out_va)
    ops_list = list(struct.unpack(f'<{ops_cnt}H', vm.uc.mem_read(ops_out_va + 4, ops_cnt * 2)))
    if ops_bytes == 0 or not {FX_PTP_HELLO, FX_PTP_SUBMIT, FX_PTP_FETCH, FX_PTP_CONTROL}.issubset(set(ops_list)):
        raise AssertionError(f'{target}: ptp_operations veneer missing vendor opcodes: {ops_list}')

    req_q_va = WORK_RAM_BASE + 0x00186200
    transport = UnicornPtpTransport(vm, ptp_lookup_site, req_q_va)
    client = Client(transport, timeout=5)
    hello = client.hello()  # Exercises HELLO + Op 9 IDENTITY automatically!
    if (hello['capabilities'] != 511 or hello['payload_limit'] != 262144
            or not hello['identity_available'] or hello['model'] != prof['model']):
        raise AssertionError(f'{target}: PTP HELLO contract mismatch: {hello}')

    # Op 1: STATUS
    status_resp = client.query(FX_PTP_STATUS)
    got_ptp_ver, got_active, got_caps = struct.unpack_from('<3I', status_resp, 0)
    if got_ptp_ver != vm.port['PTP_VERSION_CODE'] or got_active != 1 or got_caps != 511:
        raise AssertionError(f'{target}: PTP STATUS mismatch: ver={got_ptp_ver} active={got_active} caps={got_caps}')

    # Op 2: ECHO (> 4,096 B live negotiated large frame!)
    large_echo = bytes((i * 37 + 13) & 0xFF for i in range(8192))
    if client.query(FX_PTP_ECHO, large_echo) != large_echo:
        raise AssertionError(f'{target}: 8,192 B PTP ECHO mismatch')

    # Op 3: DIAGNOSTICS (FXD1)
    diag = client.diagnostics()
    if diag['capabilities'] != 511 or diag['el0_entries'] < 2 or diag['el0_exits'] < 2 or diag['faults'] < 1:
        raise AssertionError(f'{target}: PTP DIAGNOSTICS mismatch: {diag}')

    # Op 4 & 5: MODULE_REGIONS (FXR3) + READ_REGION (> 1,024 B read)
    regions = client.regions()
    if not regions:
        raise AssertionError(f'{target}: PTP MODULE_REGIONS returned empty list')
    r0 = regions[0]
    read_len = min(r0['size'], 4096)
    reg_bytes = client.read_region(r0['id'], 0, read_len)
    if len(reg_bytes) != read_len or reg_bytes != bytes(vm.uc.mem_read(int(r0['address'], 16), read_len)):
        raise AssertionError(f'{target}: PTP READ_REGION mismatch for region {r0}')

    # Op 6: LINUX_BRIDGE (FXB1 v3)
    lbridge = LinuxBridge(client)
    lb_st = lbridge.status()
    if lb_st['version'] != 3:
        raise AssertionError(f'{target}: PTP LINUX_BRIDGE status unexpected: {lb_st}')

    # Op 7: RTOS_MONITOR (FXT1 + binary_loader + 4,096 B single-shot RAM read)
    rtos_dbg = RtosDebug(client)
    rtos_regs = rtos_dbg.registers()
    if not rtos_regs['binary_loader'] or not rtos_regs['recoverable']:
        raise AssertionError(f'{target}: PTP RTOS_MONITOR missing binary_loader/recoverable: {rtos_regs}')
    rtos_probe = rtos_dbg.read(WORK_RAM_BASE + 0x00150000, 4096)
    if rtos_probe[:16] != bytes(vm.uc.mem_read(WORK_RAM_BASE + 0x00150000, 16)):
        raise AssertionError(f'{target}: 4,096 B RTOS_MONITOR read mismatch')

    # Op 8: OBSERVATION (FXOV + Template-2 live ARM -> disconnect survival -> COMPLETE -> export -> decode -> release)
    obs = Observation(client)
    obs_desc = obs.describe()
    want_tpl = 1 if target.startswith('zr-') else 2
    if (obs_desc['template'] != want_tpl or obs_desc['maximum_hz'] != 10
            or obs_desc['chunk_bytes'] != 262128 or not obs_desc['available']['generic_segments']):
        raise AssertionError(f'{target}: PTP OBSERVATION describe mismatch: {obs_desc}')
    obs_nonce = hashlib.sha256(f'obs-e2e:{target}'.encode('ascii')).digest()[:16]
    obs_ticket = obs.arm(
        obs_nonce, period_ms=100, duration_ms=1000, maximum=1, allow_disconnect=True,
        segments=[(WORK_RAM_BASE + 0x00150000, 16)],
    )
    # Simulate USB disconnect -> verify allow_disconnect=True survives while obs_worker captures sample!
    vm.call_va(ptp_session_site, 0)
    vm.virtual_ticks += CNTFRQ_HZ // 2
    vm.step_all_bg_tasks(rounds=6)
    client_re = Client(transport, timeout=5)
    client_re.hello()
    obs_re = Observation(client_re)
    obs_re.describe()
    found_ticket = obs_re.find(obs_nonce)
    if found_ticket['phase'] != 'COMPLETE' or found_ticket['records'] != 1:
        raise AssertionError(f'{target}: Template-2 observation did not complete across disconnect: {found_ticket}')
    obs_out = work_dir / f'obs_export_{target}.bin'
    if obs_out.exists():
        obs_out.unlink()
    exported = obs_re.export(found_ticket, obs_out)
    if len(exported['records']) != 1 or bytes.fromhex(exported['records'][0]['segments'][0]['raw_hex']) != b'STOCK_NOR_RES01!':
        raise AssertionError(f'{target}: Template-2 observation exported payload mismatch: {exported}')
    obs_re.release(found_ticket)

    # Op 9: Direct IDENTITY verification
    ident = client_re.identity()
    if ident['model'] != prof['model'] or ident['capabilities'] != 511:
        raise AssertionError(f'{target}: PTP IDENTITY mismatch: {ident}')

    # Capability Truth negative control: op 10 MUST return FX_PTP_UNSUPPORTED (2)
    client_re.submit(10)
    try:
        client_re.fetch()
        raise AssertionError(f'{target}: op 10 unexpectedly succeeded')
    except BackendError as exc:
        if exc.code != FX_PTP_UNSUPPORTED:
            raise AssertionError(f'{target}: op 10 returned {exc.code}, expected FX_PTP_UNSUPPORTED ({FX_PTP_UNSUPPORTED})')

    # Verify USB Debug OFF detaches & frees 786 KiB slab, then OOM falls back to 1,024 B!
    live_bytes_with_slab = sum(vm.live_allocs.values())
    vm.call_va(usb_toggle_cb, 0)  # USB Debug OFF
    vm.step_all_bg_tasks(rounds=3)
    live_bytes_after_off = sum(vm.live_allocs.values())
    if live_bytes_with_slab - live_bytes_after_off < 700_000:
        raise AssertionError(
            f'{target}: USB Debug OFF did not detach & free ext PTP slab '
            f'(before={live_bytes_before_usb} on={live_bytes_with_slab} off={live_bytes_after_off})'
        )
    # Inject OOM on all 3 ladder allocations (>= 40 KiB) -> USB Debug ON falls back cleanly to 1,024 B!
    orig_alloc = vm._traps[vm.port['HEAP_ALLOCATE']][1]
    oom_armed = [True]

    def _fail_ptp_slab(u, _orig=orig_alloc, _vm=vm):
        sz = u.reg_read(_vm._a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        if oom_armed[0] and sz >= 40_000:
            return 0
        return _orig(u)

    vm._traps[vm.port['HEAP_ALLOCATE']] = ('HEAP_ALLOCATE', _fail_ptp_slab)
    vm.call_va(usb_toggle_cb, 0)  # USB Debug ON under OOM
    vm.step_all_bg_tasks(rounds=2)
    oom_armed[0] = False
    vm._traps[vm.port['HEAP_ALLOCATE']] = ('HEAP_ALLOCATE', orig_alloc)
    client_oom = Client(transport, timeout=5)
    h_oom = client_oom.hello()
    if h_oom['payload_limit'] != 1024 or client_oom.query(FX_PTP_ECHO, b'OOM_1K_OK') != b'OOM_1K_OK':
        raise AssertionError(f'{target}: PTP OOM fallback failed: {h_oom}')
    vm.call_va(usb_toggle_cb, 0)  # USB Debug OFF cleanly before shutdown
    vm.step_all_bg_tasks(rounds=2)

    # Phase 6: Open Module Manager (0x704a) -> SHUTDOWN -> SHUTDOWN_CANCEL resume -> Final SHUTDOWN quiescence
    mgr_open_cb = _find_menu_row_callback(p_fenestra, 0x7FF4)
    vm.call_va(mgr_open_cb, 0)
    p_mgr_before = vm.call_va(menu_page_site, 2, 0x704A)
    if not p_mgr_before:
        raise AssertionError(f'{target}: Module Manager page 0x704a failed to open')

    # Begin SHUTDOWN without stepping BG to completion, then cancel via EVT_SHUTDOWN_CANCEL!
    vm.dispatch_system_event(vm.port['EVT_SHUTDOWN'], step_bg=False)
    vm.dispatch_system_event(vm.port['EVT_SHUTDOWN_CANCEL'], step_bg=True)
    p_mgr_resumed = vm.call_va(menu_page_site, 2, 0x704A)
    if not p_mgr_resumed:
        raise AssertionError(f'{target}: Module Manager failed to resume after SHUTDOWN_CANCEL (R96-97)!')

    # Final full SHUTDOWN: workers & residents quiesce, .nor overlay revokes, dirty Virtual NVM flushes synchronously!
    vm.dispatch_system_event(vm.port['EVT_SHUTDOWN'], step_bg=True)
    vm.step_all_bg_tasks(rounds=8)

    post_sd_nor_ptr = vm.call_va(nor_ptr_site, 1)
    if post_sd_nor_ptr != vm.nor_res1_cache_va:
        raise AssertionError(f'{target}: .nor pointer override was not revoked on clean SHUTDOWN!')
    if f'A:\\FENESTRA\\B_{tag}.FLG' in vm.card_files:
        raise AssertionError(f'{target}: clean SHUTDOWN did not remove B_{tag}.FLG crash-guard flag!')

    # Confirm final synchronous NVM flush landed on alternating A/B slot
    s0 = vm.card_files.get(f'{nvm_b0_base}.0', b'')
    s1 = vm.card_files.get(f'{nvm_b0_base}.1', b'')
    if final_nvm_data not in (s0[72:], s1[72:]):
        raise AssertionError(f'{target}: final dirty Virtual NVM payload was not flushed during SHUTDOWN!')

    elapsed_s = round(time.monotonic() - t0, 3)
    return {
        'target': target,
        'model': prof['model'],
        'version': prof['version'],
        'firmware_tag': tag,
        'mode': 'synthetic-zero-firmware' if artifacts['synthetic'] else 'stock-rom-binary',
        'boot_bytes': len(artifacts['boot_bin']),
        'port_bytes': len(artifacts['port_bin']),
        'port_core_imports': artifacts['port_core_imports'],
        'loader_bytes': len(artifacts['loader_bin']),
        'routes_patched': route_count,
        'veneer_island_bytes': route_count * 24,
        'core_runtime_aligned_16b': (vm.core_runtime_addrs[0] & 0xF) == 0,
        'cold_xip_solid_probe': cold_xip_status,
        'adversarial_fuzz_cases': len(fuzz_results),
        'oom_mid_init_cases': len(oom_results),
        'el0_eret_svc_roundtrips': vm.el0_entries_verified,
        'el0_user_pagetable_audits': vm.el0_pt_checks_passed,
        'modules_verified': {
            'res_init_abi2_init_array': True,
            'nor_mod_fnor_redirect_and_revoke': True,
            'el0_good_abi1_services': True,
            'el0_bad_fault_isolated': True,
        },
        'virtual_nvm_ab_and_corrupt_recovery': True,
        'about_7row_and_easter_egg_verified': p2_utf16 != p1_utf16,
        'safe_format_protected': True,
        'ptp_vendor_ops_verified': 9,
        'ptp_negotiated_payload_limit': hello['payload_limit'],
        'ptp_oom_fallback_payload_limit': h_oom['payload_limit'],
        'ptp_obs_template': obs_desc['template'],
        'shutdown_cancel_and_final_quiesce': True,
        'elapsed_seconds': elapsed_s,
    }


def render_e2e_markdown(report: dict) -> str:
    lines = [
        '# Fenestra v3 Full-Binary Offline System E2E Report',
        '',
        f"- **Schema**: `{report['schema']}`",
        f"- **Execution Mode**: `{report['mode']}`",
        f"- **Targets Verified**: `{len(report['targets'])}` (`{', '.join(report['targets'])}`)",
        f"- **Shared Core (`BOOT.BIN`)**: `{report['core']['boot_bytes']}` B (`export_count={report['core']['export_count']}`, `core_abi_sha256={report['core']['core_abi_sha256'][:16]}...`)",
        '',
        '## Per-Target Full-Binary Lifecycle Matrix',
        '',
        '| Target | Tag | Mode | `P_<TAG6>.BIN` | Routes / Veneers | Cold-XIP BBM | Fuzz / OOM | EL0 `ERET` + PT Walks | `.wlm` (ABI1 + ABI2 `INIT_ARRAY` + `.nor` + Fault) | NVM A/B + SafeFmt + About + PTP + Shutdown | Time |',
        '|---|---|---|---:|---:|---|---:|---:|---|---|---:|',
    ]
    for t, r in report['targets'].items():
        lines.append(
            f"| `{t}` | `{r['firmware_tag']}` | `{r['mode']}` | `{r['port_bytes']}` B | "
            f"`{r['routes_patched']}` (`{r['veneer_island_bytes']}` B) | "
            f"`{r['cold_xip_solid_probe']}` | "
            f"`{r['adversarial_fuzz_cases']}` / `{r['oom_mid_init_cases']}` PASS | "
            f"`{r['el0_eret_svc_roundtrips']}` / `{r['el0_user_pagetable_audits']}` PASS | "
            f"4/4 PASS | PASS | `{r['elapsed_seconds']:.2f}s` |"
        )
    lines.append('')
    return '\n'.join(lines)


def run_campaign(
    *,
    targets: list[str] | None = None,
    firmware_map: dict[str, Path] | None = None,
    synthetic: bool = False,
    require_all_targets: bool = False,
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

    def _execute_in(base_tmp: Path) -> dict:
        core_dir = base_tmp / 'core'
        core_summary = bcf.build_core(core_dir, overwrite=True)
        target_reports: dict[str, dict] = {}
        for t in selected:
            t_dir = base_tmp / f'target_{t}'
            if synthetic:
                arts = build_synthetic_artifacts(t, core_dir, t_dir)
            else:
                assert firmware_map is not None
                arts = build_real_rom_artifacts(t, firmware_map[t], core_dir, t_dir)
            target_reports[t] = run_full_lifecycle_target(arts, base_tmp)
        return {
            'schema': 'fenestra.binary-e2e-report/v1',
            'mode': 'synthetic-zero-firmware' if synthetic else 'stock-rom-binary',
            'physical_qualified': False,
            'core': core_summary,
            'targets': target_reports,
        }

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return _execute_in(work_dir)
    with tempfile.TemporaryDirectory(prefix='fx_bin_e2e_', dir=_default_tmp_root()) as td:
        return _execute_in(Path(td))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Run Fenestra v3 full-binary Unicorn ARM64 E2E verification.')
    ap.add_argument('--target', action='append', default=[], help='Specific target(s) to run (default: all 5).')
    ap.add_argument('--firmware', action='append', default=[], metavar='TARGET=PATH',
                    help='Stock firmware path (TARGET=PATH or auto-detected PATH; repeatable).')
    ap.add_argument('--firmware-dir', help='Directory to scan for stock firmware images by SHA-256.')
    ap.add_argument('--synthetic', action='store_true',
                    help='Run portable zero-firmware synthetic-ROM full-binary PIE build & Unicorn E2E.')
    ap.add_argument('--require-all-targets', action='store_true',
                    help='Fail closed unless all selected targets are verified.')
    ap.add_argument('--json-out', help='Write machine-readable JSON E2E report to this path.')
    ap.add_argument('--markdown-out', help='Write Markdown E2E summary report to this path.')
    args = ap.parse_args(argv)

    fw_map = {} if args.synthetic else rom_audit.resolve_firmware_inputs(args.firmware, args.firmware_dir)
    report = run_campaign(
        targets=args.target or None,
        firmware_map=fw_map,
        synthetic=args.synthetic,
        require_all_targets=args.require_all_targets,
    )
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8', newline='\n')
    if args.markdown_out:
        mp = Path(args.markdown_out)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(render_e2e_markdown(report), encoding='utf-8', newline='\n')
    print(
        f"BINARY_E2E PASS: mode={report['mode']} "
        f"targets={len(report['targets'])} ({','.join(report['targets'])})"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
