"""Tier-2 5-target AArch64 Unicorn Port Symmetry suite for R544 Stage 2.

Compiles unmodified Core + Port C translation units for all 5 camera targets
(zr-c110, zr-c200, z9-c532, z9-c533, z63-c201) using target profile metadata
from host/platform_profiles.py (zero firmware binaries, zero regex source
slicing, zero private host paths) and executes them in Unicorn AArch64:

  1. R77-79: Transactional Setup menu attach recovery after transient text-bank
     allocation failure or descriptor CAS mismatch across all 5 targets.
  2. R95: Simultaneous boot_settled + boot_aborted / shutdown precedence returns
     FX_INTERRUPTED identically across all 5 targets (with healthy FX_OK control).
  3. R96-97: SHUTDOWN -> SHUTDOWN_CANCEL resumes an already-opened Module Manager
     cleanly across all 5 targets.
  4. R15-05: Full 8-slot service event queue still guarantees FX_EVENT_STOP
     delivery via FX_S_EVENT across Core + all 5 Port targets.
  5. R20-01: single_open_close propagates native CARD_CLOSE errors (FX_CLOSE)
     instead of swallowing them as void across all 5 targets.
  6. Zero Hardcoding Drift: Real target identity/PTP metadata AND synthetic
     canary FX_PORT_TARGET_IDENTITY / FX_TARGET_MODEL / FX_TARGET_VERSION
     overrides are honored identically across all 5 targets.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest

from _native_runner import default_tmp_root

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT') or Path(__file__).resolve().parents[1]).resolve()
TMP_ROOT = default_tmp_root()

TARGETS = ('zr-c110', 'zr-c200', 'z9-c532', 'z9-c533', 'z63-c201')

CODE_BASE = 0x50000000
CODE_SIZE = 0x00400000  # 4 MiB flat ELF image
HALT_ADDR = 0x503FF000
STACK_BASE = 0x51000000
STACK_SIZE = 0x00080000  # 512 KiB main + bg stacks
HEAP_BASE = 0x52000000
HEAP_SIZE = 0x00800000  # 8 MiB synthetic DDR heap
PAGE_ARRAY_BASE = 0x53000000
PAGE_ARRAY_SIZE = 0x00040000  # 256 KiB stock FxNativePage[2] array
STOCK_TABLES_BASE = 0x54000000
STOCK_TABLES_SIZE = 0x00100000  # 1 MiB font_map / attr tables / scratch

FX_OK = 0
FX_STATE = 2
FX_BUSY = 3
FX_EMPTY = 4
FX_BOUNDS = 5
FX_INTEGRITY = 7
FX_IO = 8
FX_CLOSE = 9
FX_INTERRUPTED = 13

FX_EVENT_TICK = 2
FX_EVENT_STOP = 5
FX_STARTUP_AUTO = 1
FX_STARTUP_DEMO = 2
FX_NATIVE_FENESTRA_PAGE = 0x7000
FX_NATIVE_MANAGER_PAGE_BASE = 0x704A
FX_MODULE_HEADER = 128

# Exact ABI offsets from include/fenestra_native_menu.h
PAGE_DESC_OFF = 80
DESC_HEADER_OFF = 8
DESC_ROWS_OFF = 16
DESC_EVENTS_OFF = 24
DESC_COUNT_OFF = 32

LINK_SCRIPT = """SECTIONS {
  . = 0x50000000;
  __fx_core_code_begin = .;
  .text : { *(.text .text.*) }
  .rodata : { *(.rodata .rodata.*) }
  __fx_core_code_end = .;
  . = ALIGN(4096);
  .data : { *(.data .data.*) }
  . = ALIGN(4096);
  .bss : { *(.bss .bss.* COMMON) }
}
"""


def _find_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


_HOST_MOD_LOCK = threading.Lock()
_HOST_MOD_CACHE: dict[Path, tuple] = {}


def _load_host_modules(root: Path):
    with _HOST_MOD_LOCK:
        cached = _HOST_MOD_CACHE.get(root)
        if cached is not None:
            return cached
        host_dir = str(root / 'host')
        if host_dir not in sys.path:
            sys.path.insert(0, host_dir)
        for mod in ('platform_profiles', 'core_sources', 'build_c110_menu'):
            sys.modules.pop(mod, None)
        import platform_profiles as pp
        import core_sources as cs
        import build_c110_menu as bcm
        res = (pp, cs, bcm)
        _HOST_MOD_CACHE[root] = res
        return res


def _has_stage2_common_shell(root: Path, folder: str) -> bool:
    return (root / 'src/platform' / folder / 'hal_profile.c').is_file()


def _family(target: str) -> str:
    if target.startswith('zr-'):
        return 'zr'
    if target.startswith('z9-'):
        return 'z9'
    return 'z63'


def _port_folder(target: str) -> str:
    fam = _family(target)
    return {'zr': 'zr_c110', 'z9': 'z9_c532', 'z63': 'z63_c201'}[fam]


def _write_profile_headers(
    out: Path,
    root: Path,
    target: str,
    *,
    canary: dict[str, object] | None = None,
) -> dict:
    pp, _, bcm = _load_host_modules(root)
    p = dict(pp.PROFILES[target])
    model = str(canary['model']) if canary else p['model']
    version = str(canary['version']) if canary else p['version']
    mod_id_hex = str(canary['module_identity']) if canary else p['module_identity']
    tag = pp.firmware_tag(p['sha256'])
    boot_drive = p.get('boot_drive', 'A')
    # Expand DDR range to cover our Unicorn test RAM (0x50000000..0xa40000000)
    ddr_min = 0x50000000
    ddr_max = 0xA40000000
    rec_id = (
        int(canary['record_id'])
        if canary and 'record_id' in canary
        else (p.get('build', {}).get('record_identity') or int(p['sha256'][:8], 16))
    )
    port_dict = dict(p.get('port', {}))
    if canary and 'ptp_version_code' in canary and 'PTP_VERSION_CODE' in port_dict:
        port_dict['PTP_VERSION_CODE'] = int(canary['ptp_version_code'])

    mod_bytes = bytes.fromhex(mod_id_hex)
    sha_bytes = bytes.fromhex(p['sha256'])
    lines = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        f'#define FX_TARGET_TAG {json.dumps(tag)}',
        f'#define FX_TARGET_MODEL {json.dumps(model)}',
        f'#define FX_TARGET_VERSION {json.dumps(version)}',
        '#define FX_TARGET_IDENTITY {' + ','.join(map(str, sha_bytes)) + '}',
        '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, mod_bytes)) + '}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{pp.boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{pp.port_target_tag(target, p["sha256"])}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({p["functions"]["camera.card.rename"]:#x})',
    ]
    for k, v in sorted(port_dict.items()):
        if v >= 0x40000000:
            lines.append(f'#define FX_PORT_{k} UINT64_C({v:#x})')
        else:
            lines.append(f'#define FX_PORT_{k} {v}u')
    if 'LOCALE_INDEX_ADDR' not in port_dict:
        lines.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
    lines.append('#endif')
    (out / 'platform_port_profile.h').write_text('\n'.join(lines) + '\n', encoding='ascii')

    fns = p['functions']
    bind_entries = [
        f'{{"rtos.memory.release",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["rtos.memory.release"]:#x}),{{0}}}},',
        f'{{"camera.card.open",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.open"]:#x}),{{0}}}},',
        f'{{"camera.card.read",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.read"]:#x}),{{0}}}},',
        f'{{"camera.card.close",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.close"]:#x}),{{0}}}},',
        f'{{"camera.card.directory.open",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.directory.open"]:#x}),{{0}}}},',
        f'{{"camera.card.directory.next",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.directory.next"]:#x}),{{0}}}},',
        f'{{"camera.card.directory.close",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.directory.close"]:#x}),{{0}}}},',
        f'{{"camera.card.rename",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,UINT64_C({fns["camera.card.rename"]:#x}),{{0}}}},',
    ]
    bl = [
        '#include "platform_port_profile.h"',
        '#include "fenestra_port_card_shim.h"',
        '#include "fenestra_platform.h"',
        '#include "fenestra_port_services.h"',
        '#define FX_TARGET_MODULE_IDENTITY {' + ','.join(map(str, mod_bytes)) + '}',
        '#define FX_TARGET_CARD_STREAM_LIMIT 30u',
        '#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)',
        'static const FxPortNorBoardSpec fx_port_nor_board_spec = {0};',
        'static const FxNamedBinding fx_target_bindings[] = {',
        *bind_entries,
        '};',
        'static const FxNamedBinding fx_port_rom_bindings[] = {',
        *bind_entries,
        '};',
        '#define FX_PORT_ROM_BINDING_COUNT ((uint32_t)(sizeof(fx_port_rom_bindings) / sizeof(fx_port_rom_bindings[0])))',
    ]
    (out / 'platform_bindings.h').write_text('\n'.join(bl) + '\n', encoding='ascii')

    for hdr, pfx in (
        ('z9_debug_identity.h', 'z9'),
        ('z63_debug_identity.h', 'z63'),
        ('c110_debug_identity.h', 'c110'),
        ('port_debug_identity.h', 'port'),
    ):
        (out / hdr).write_text(
            f'static const unsigned char fx_{pfx}_debug_build[32]={{1}};\n'
            f'static const unsigned char fx_{pfx}_debug_application[32]={{'
            + ','.join(map(str, sha_bytes)) + '};\n'
            f'static const unsigned char fx_{pfx}_debug_module[32]={{'
            + ','.join(map(str, mod_bytes)) + '};\n'
            f'static const unsigned char fx_{pfx}_debug_base[32]={{1}};\n'
            f'static const unsigned char fx_{pfx}_debug_package[32]={{2}};\n'
            f'static const unsigned char fx_{pfx}_debug_identity[32]={{3}};\n',
            encoding='ascii',
        )
    if target.startswith('zr-'):
        bcm.write_zr_gen_addrs(out, target)
        (out / 'c110_demo_config.h').write_text(
            '#define FX_C110_MODULE_PATH "Fenestra core"\n'
            f'#define FX_C110_NATIVE_MODULE_PATH "{boot_drive}:\\\\FENESTRA\\\\demo.wlm"\n'
            '#define FX_C110_DEMO_PACKAGE_SIZE 0u\n'
            '#define FX_C110_DEMO_FRAME_LIMIT 0u\n'
            'static const unsigned char fx_c110_demo_package_sha[32]={0};\n'
            'static const unsigned char fx_c110_demo_firmware_sha[32]={'
            + ','.join(map(str, mod_bytes)) + '};\n',
            encoding='ascii',
        )
    return p


def _driver_c_for_target(target: str, stage2: bool) -> str:
    fam = _family(target)
    if stage2:
        # Stage-2 unified common shell stubs (also keeps family original trampolines if referenced)
        orig_prefix = {'zr': 'fx_c110', 'z9': 'fx_z9', 'z63': 'fx_z63'}[fam]
        extra_decls = f"""
extern uint64_t {orig_prefix}_system_original(void *m, uint32_t s);
uint64_t {orig_prefix}_system_original(void *m, uint32_t s) {{ (void)m; (void)s; return 0u; }}
uint64_t {orig_prefix}_navigate_original(uint32_t p) {{ (void)p; return 0u; }}
uint64_t {orig_prefix}_ptp_original_lookup(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_ptp_original_session(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_ptp_original_operations(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_rtos_original_printf(const char *fmt, ...) {{ (void)fmt; return 0u; }}
"""
    else:
        orig_prefix = {'zr': 'fx_c110', 'z9': 'fx_z9', 'z63': 'fx_z63'}[fam]
        extra_decls = f"""
uint64_t {orig_prefix}_system_original(void *m, uint32_t s) {{ (void)m; (void)s; return 0u; }}
uint64_t {orig_prefix}_navigate_original(uint32_t p) {{ (void)p; return 0u; }}
uint64_t {orig_prefix}_ptp_original_lookup(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_ptp_original_session(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_ptp_original_operations(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t {orig_prefix}_rtos_original_printf(const char *fmt, ...) {{ (void)fmt; return 0u; }}
uint32_t {orig_prefix}_private_call(uint64_t a, uint64_t b, uint64_t c, uint64_t d) {{ (void)a;(void)b;(void)c;(void)d; return 0u; }}
uint32_t {orig_prefix}_user_call(uint64_t a, uint64_t b, uint64_t c, uint64_t d) {{ (void)a;(void)b;(void)c;(void)d; return 0u; }}
const uint8_t {orig_prefix}_user_return[4] = {{0}};
uint64_t fx_c110_vg_call(uint64_t a, uint64_t b, uint64_t c, uint64_t d) {{ (void)a;(void)b;(void)c;(void)d; return 0u; }}
"""

    return f"""
#include "platform_port_profile.h"
#include "fenestra_services.h"
#include "fenestra_module_manager.h"
#include "fenestra_ptp.h"
#include "fenestra_core_port.h"
#include "fenestra_port_services.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdatomic.h>

volatile uint32_t drv_boot_aborted = 0u;
volatile uint32_t drv_card_mounted = 1u;
volatile uint32_t drv_nvm_latch_rc = FX_OK;
volatile uint32_t drv_shutdown_notified = 0u;
volatile uint32_t drv_shutdown_cancelled = 0u;
volatile uintptr_t drv_port_state = 0u;

const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {{0}};
const FxPortInstallSpec fx_card_port_install_spec = {{0}};
const FxPortSafeFormatSpec fx_card_port_safe_format_spec = {{0}};
const FxPortNvmSpec fx_card_port_nvm_spec = {{0}};
void fx_core_image_bounds(FxImageBounds *out) {{
    if (!out) return;
    memset(out, 0, sizeof(*out));
    out->core_rx_begin = UINT64_C(0x50000000);
    out->core_rx_end   = UINT64_C(0x50200000);
    out->port_rx_begin = UINT64_C(0x50000000);
    out->port_rx_end   = UINT64_C(0x50200000);
}}
void fx_card_port_wait_boot(void) {{}}
void fx_card_port_notify_shutdown(void) {{ drv_shutdown_notified = 1u; }}
void fx_card_port_cancel_shutdown(void) {{ drv_shutdown_cancelled = 1u; }}
int fx_card_port_boot_aborted(void) {{ return (int)drv_boot_aborted; }}
int fx_card_port_card_mounted(void) {{ return (int)drv_card_mounted; }}
uintptr_t fx_card_port_state_get(void) {{ return drv_port_state; }}
uintptr_t fx_card_port_state_publish(uintptr_t ptr) {{
    if (!drv_port_state) drv_port_state = ptr;
    return drv_port_state;
}}
int fx_card_port_nvm_on_latch(void) {{ return (int)drv_nvm_latch_rc; }}
int fx_card_port_nvm_poll(uint32_t a, int b) {{ (void)a; (void)b; return FX_OK; }}
int fx_card_port_nvm_clear(void) {{ return FX_OK; }}
uint32_t fx_card_port_nvm_status(int a) {{ (void)a; return 0u; }}
uint64_t fx_port_system_original(void *m, uint32_t s) {{ (void)m; (void)s; return 0u; }}
uint64_t fx_port_navigate_original(uint32_t p) {{ (void)p; return 0u; }}
uint64_t fx_port_ptp_original_lookup(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t fx_port_ptp_original_session(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t fx_port_ptp_original_operations(void *a, uint32_t b) {{ (void)a; (void)b; return 0u; }}
uint64_t fx_port_rtos_original_printf(const char *fmt, ...) {{ (void)fmt; return 0u; }}
{extra_decls}

/* R15-05 Core full-queue FX_EVENT_STOP behavioral test (compiled unmodified src/services.c) */
static FxResult dummy_be_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {{
    (void)c; (void)q; (void)a; return FX_CAPABILITY;
}}
static FxResult dummy_be_stop(void *c, uint32_t p) {{ (void)c; (void)p; return FX_OK; }}

uint32_t drv_test_r15_05_full_queue(void) {{
    static FxServiceOwner svc;
    fx_service_init(&svc, 1u, 1u, FX_SDK_QUERY, (FxServiceBackend){{0, dummy_be_call, dummy_be_stop}});
    for (uint32_t i = 0u; i < FX_SERVICE_EVENTS; ++i) {{
        if (fx_service_event(&svc, FX_EVENT_TICK, i + 1u) != FX_OK) return 10u + i;
    }}
    /* Queue is now 8/8 full. Enqueue FX_EVENT_STOP -- MUST NOT be silently dropped! */
    FxResult sr = fx_service_event(&svc, FX_EVENT_STOP, 0u);
    if (sr != FX_OK) return 100u + (uint32_t)sr;
    int saw_stop = 0;
    for (uint32_t seq = 1u; seq <= FX_SERVICE_EVENTS + 4u; ++seq) {{
        FxServiceRequest q;
        FxServiceReply a;
        memset(&q, 0, sizeof(q));
        memset(&a, 0, sizeof(a));
        q.sequence = seq;
        q.operation = FX_S_EVENT;
        q.generation = 1u;
        FxResult dr = fx_service_dispatch(&svc, &q, &a);
        if (dr == FX_EMPTY) break;
        if (dr != FX_OK) return 200u + (uint32_t)dr;
        if (a.value[0] == FX_EVENT_STOP) {{ if (seq == 1u) saw_stop = 1; break; }}
    }}
    return saw_stop ? 0u : 400u;
}}

/* Helper to probe FxModuleManager liveness via unmodified src/module_manager.c */
uint32_t drv_manager_page_probe(FxModuleManager *m) {{
    return (uint32_t)fx_module_manager_page(m, 0u);
}}

/* Helper to inspect FxPtp.identity via exact C ABI without offset guessing */
uint32_t drv_ptp_get_identity(const FxPtp *p, uint64_t out[4]) {{
    if (!p || !p->identity || !out) return 0u;
    out[0] = (uint64_t)p->identity->firmware;
    out[1] = (uint64_t)(uintptr_t)p->identity->model;
    out[2] = (uint64_t)(uintptr_t)p->identity->revision;
    out[3] = (uint64_t)(uintptr_t)p->identity->module_target;
    return 1u;
}}
"""


def _collect_target_sources(root: Path, target: str) -> tuple[list[Path], list[Path], bool]:
    _, cs, _ = _load_host_modules(root)
    fam = _family(target)
    folder = _port_folder(target)
    stage2 = _has_stage2_common_shell(root, folder)
    if stage2:
        core_list = [root / s for s in cs.EMBEDDED_CORE_SOURCES]
        common_dir = root / 'src/platform/common'
        port_dir = root / 'src/platform' / folder
        # Collect all .c files in common/ (excluding card_loader/glue if not needed) + port dir
        common_c = sorted(
            p for p in common_dir.glob('*.c')
            if not p.name.startswith(('port_safe_format_glue', 'port_nvm_guard_glue'))
        )
        port_c = sorted(
            p for p in port_dir.glob('*.c')
            if p.name not in (
                'capture_hooks.c', 'capture_menu.c', 'capture_projection.c', 'capture_quick.c',
                'sensor_trace.c', 'sensor_trace_native.c', 'event_trace.c', 'event_trace_native.c',
                'frame_debug.c',
            )
        )
        inc_dirs = [root / 'include', root / 'src', common_dir, port_dir]
        # Avoid duplicate startup_service.c if already in EMBEDDED_CORE_SOURCES
        seen: set[Path] = set()
        srcs: list[Path] = []
        for s in [*core_list, *common_c, *port_c]:
            rs = s.resolve()
            if rs not in seen:
                seen.add(rs)
                srcs.append(s)
        return srcs, inc_dirs, True

    if fam in ('z9', 'z63'):
        port_names = (
            'display_profile.c', 'menu.c', 'services.c', 'task.c', 'card.c', 'module_stage.c',
            'address_space.c', 'exec_context.c', 'module_session.c', 'module_worker.c',
            'ui_dispatch_profile.c', 'startup_files.c', 'ptp.c', 'rtos.c', 'usb_debug.c',
        )
        srcs = [
            *(root / s for s in cs.EMBEDDED_CORE_SOURCES),
            *(root / 'src/platform' / folder / s for s in port_names),
        ]
        inc_dirs = [root / 'include', root / 'src', root / 'src/platform' / folder]
        return srcs, inc_dirs, False

    # Legacy ZR (23ac10e)
    zr_names = (
        'services.c', 'startup.c', 'startup_files.c', 'menu.c',
        'ptp.c', 'ptp_device_info.c', 'usb_debug.c', 'rtos_debug.c',
        'observation.c', 'rtos_shell.c', 'demo_worker.c', 'display.c',
        'scene.c', 'display_profile.c', 'text.c', 'ui_dispatch_profile.c',
    )
    srcs = [
        *(root / s for s in cs.ZR_EMBEDDED_BASE_SOURCES),
        *(root / 'src/platform/zr_c110' / s for s in zr_names),
    ]
    inc_dirs = [root / 'include', root / 'src', root / 'src/platform/zr_c110']
    return srcs, inc_dirs, False


def _build_target_elf(
    work_dir: Path,
    root: Path,
    target: str,
    *,
    canary: dict[str, object] | None = None,
) -> dict:
    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    objcopy = _find_tool('llvm-objcopy')
    nm = _find_tool('llvm-nm')
    if not all((clang, lld, objcopy, nm)):
        raise unittest.SkipTest('LLVM AArch64 tools (clang, ld.lld, llvm-objcopy, llvm-nm) required')

    td = work_dir / (f'{target}_canary' if canary else target)
    td.mkdir(parents=True, exist_ok=True)
    profile = _write_profile_headers(td, root, target, canary=canary)
    srcs, inc_dirs, stage2 = _collect_target_sources(root, target)

    drv_c = td / 'driver.c'
    drv_c.write_text(_driver_c_for_target(target, stage2), encoding='ascii', newline='\n')
    all_srcs = [drv_c, *srcs]

    base_flags = [
        clang, '--target=aarch64-none-elf', '-std=c11', '-O1',
        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
        '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
        '-ffunction-sections', '-fdata-sections',
        '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
        '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
        '-DFX_CARD_PORT_INPUTS=1',
        *(('-DFX_ZR_TARGET_GEN_HEADER=1',) if target.startswith('zr-') else ()),
        '-I', str(td),
    ]
    for inc in inc_dirs:
        base_flags.extend(['-I', str(inc)])

    def _compile_one(idx_src: tuple[int, Path]) -> str:
        idx, src = idx_src
        obj = td / f'o{idx:03d}.o'
        flags = [f for f in base_flags if f != '-mgeneral-regs-only'] if src.suffix == '.S' else base_flags
        r = subprocess.run([*flags, '-c', str(src), '-o', str(obj)], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError(f'AArch64 compile failed for {target}/{src.name}:\n{r.stderr}')
        return str(obj)

    with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as ex:
        objs = list(ex.map(_compile_one, enumerate(all_srcs)))

    ld_script = td / 'link.ld'
    ld_script.write_text(LINK_SCRIPT, encoding='ascii', newline='\n')
    rsp = td / 'objs.rsp'
    rsp.write_text('\n'.join(f'"{Path(o).as_posix()}"' for o in objs) + '\n', encoding='ascii', newline='\n')

    # Keep all entry & driver symbols alive under --gc-sections
    fam = _family(target)
    pfx = {'zr': 'fx_c110', 'z9': 'fx_z9', 'z63': 'fx_z63'}[fam]
    keep_syms = [
        'drv_test_r15_05_full_queue', 'drv_manager_page_probe', 'drv_ptp_get_identity',
        'drv_boot_aborted', 'drv_card_mounted', 'drv_nvm_latch_rc', 'drv_port_state',
        'fx_module_manager_page', 'fx_module_manager_tick', 'fx_module_manager_shutdown',
        'fx_startup_configure', 'fx_startup_init_profile',
        f'{pfx}_card_port_attach', f'{pfx}_system_dispatch',
        f'{pfx}_menu_page', f'{pfx}_menu_text', f'{pfx}_ptp_init',
    ]
    if stage2:
        keep_syms.extend([
            'fx_port_card_port_attach', 'fx_port_system_dispatch', 'fx_port_menu_page',
            'fx_port_ptp_init', 'fx_port_module_stage', 'fx_port_menu_metadata',
            'fx_module_manager_resume',
        ])
    else:
        keep_syms.extend([f'{pfx}_menu_metadata', f'{pfx}_startup_metadata'])
        if fam in ('z9', 'z63'):
            keep_syms.append(f'{pfx}_module_stage')
        else:
            keep_syms.extend(['fx_c110_manager_ui_metadata', 'fx_c110_menu_try_attach', 'fx_c110_startup_request'])

    elf = td / 'port.elf'
    bin_path = td / 'port.bin'
    link_cmd = [
        lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
        '--unresolved-symbols=report-all',
        *[f'--undefined={s}' for s in keep_syms],
        f'@{rsp}', '-o', str(elf),
    ]
    lr = subprocess.run(link_cmd, capture_output=True, text=True, timeout=60)
    if lr.returncode != 0:
        # Retry dropping optional --undefined symbols that only exist in one layout
        defined_check = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(ld_script), f'@{rsp}', '-o', str(elf)],
            capture_output=True, text=True, timeout=60,
        )
        if defined_check.returncode != 0:
            raise AssertionError(
                f'AArch64 link failed for {target} (stage2={stage2}):\n{lr.stderr}\n{defined_check.stderr}'
            )
    subprocess.run([objcopy, '-O', 'binary', str(elf), str(bin_path)], check=True, timeout=30)
    syms: dict[str, int] = {}
    for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    obj_map = {src.name: Path(obj) for src, obj in zip(all_srcs, objs)}
    return {
        'target': target,
        'family': fam,
        'stage2': stage2,
        'profile': profile,
        'bin': bin_path.read_bytes(),
        'syms': syms,
        'dir': td,
        'obj_map': obj_map,
    }


class PortUnicornVM:
    """Deterministic AArch64 Unicorn emulator with cooperative BG task scheduler & fault injection."""

    def __init__(self, image: dict) -> None:
        import unicorn as uc_mod
        import unicorn.arm64_const as a64
        self._uc_mod = uc_mod
        self._a64 = a64
        self.image = image
        self.target: str = image['target']
        self.family: str = image['family']
        self.stage2: bool = image['stage2']
        self.profile: dict = image['profile']
        self.port: dict = self.profile['port']
        self.syms: dict[str, int] = image['syms']

        self.uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        self._mapped_pages: set[int] = set()
        self._stubs: dict[int, tuple[str, object]] = {}

        # Virtual memory regions
        self._map_range(CODE_BASE, CODE_SIZE)
        self._map_range(STACK_BASE, STACK_SIZE)
        self._map_range(HEAP_BASE, HEAP_SIZE)
        self._map_range(PAGE_ARRAY_BASE, PAGE_ARRAY_SIZE)
        self._map_range(STOCK_TABLES_BASE, STOCK_TABLES_SIZE)

        self.uc.mem_write(CODE_BASE, image['bin'])
        self.uc.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))  # brk #0xfff

        # Allocator state + fault injection
        self.heap_ptr = HEAP_BASE
        self.alloc_calls = 0
        self.alloc_sizes: list[int] = []
        self.alloc_fail_injected = 0
        self.fail_next_alloc = False
        self.fail_alloc_min_size = 0
        self.corrupt_setup_desc_on_alloc_min = 0
        self._corrupted_setup_desc = False

        # Virtual card filesystem + fault injection
        self.card_files: dict[str, bytes] = {}  # uppercase path -> bytes
        self.card_dir_entries: list[tuple[str, int]] = []  # (name, size)
        self._fds: dict[int, tuple[str, int]] = {}  # fd -> (path, offset)
        self._next_fd = 10
        self._dir_fds: dict[int, int] = {}  # dir_fd -> cursor
        self.open_history: list[str] = []
        self.close_calls = 0
        self.fail_card_close = False
        self.fail_card_close_paths: set[str] = set()

        # Cooperative background task (loader / startup worker)
        self.bg_tasks: list[dict] = []
        self._in_bg = False
        self._step_bg_on_delay = False

        # Setup stock Nikon RAM tables & ROM function traps
        self._init_stock_ram()
        self._install_rom_stubs()
        self.uc.hook_add(uc_mod.UC_HOOK_INTR, self._on_intr)

    def _map_range(self, addr: int, size: int) -> None:
        start = addr & ~0xFFF
        end = (addr + size + 0xFFF) & ~0xFFF
        page = start
        while page < end:
            if page in self._mapped_pages:
                page += 0x1000
                continue
            run_start = page
            while page < end and page not in self._mapped_pages:
                self._mapped_pages.add(page)
                page += 0x1000
            self.uc.mem_map(run_start, page - run_start)

    def _w32(self, addr: int, val: int) -> None:
        self.uc.mem_write(addr, struct.pack('<I', val & 0xFFFFFFFF))

    def _w64(self, addr: int, val: int) -> None:
        self.uc.mem_write(addr, struct.pack('<Q', val & 0xFFFFFFFFFFFFFFFF))

    def _r32(self, addr: int) -> int:
        return struct.unpack('<I', self.uc.mem_read(addr, 4))[0]

    def _r64(self, addr: int) -> int:
        return struct.unpack('<Q', self.uc.mem_read(addr, 8))[0]

    def _read_cstr(self, addr: int, limit: int = 256) -> str:
        raw = bytes(self.uc.mem_read(addr, limit))
        nul = raw.find(0)
        if nul >= 0:
            raw = raw[:nul]
        return raw.decode('latin-1')

    def _init_stock_ram(self) -> None:
        pt = self.port
        # Map all required Nikon RAM addresses
        ram_addrs = [
            (pt['SETUP_DESCRIPTOR'], 0x100),
            (pt['SETUP_HEADER'], 0x200),
            (pt['SETUP_ROWS'], pt['SETUP_STOCK_ROW_COUNT'] * 44 + 0x100),
            (pt['SETUP_EVENTS'], pt['SETUP_STOCK_ROW_COUNT'] * 8 + 0x100),
            (pt['MENU_NAV_TABLE'], 0x800),
            (pt['PAGE_ROOTS'], 0x100),
            (pt['FONT_MAP_ROOT'], 0x100),
            (pt['TEXT_ATTR_ROOT'], 0x100),
            (pt['LOCALE_INDEX_ADDR'], 0x40),
            (pt['TEXT_COUNT_ADDR'], 0x40),
            (pt['GUI_MUTEX'], 0x100),
            (pt['FONT_ENGINE_PTR'], 0x100),
        ]
        for a, sz in ram_addrs:
            if a:
                self._map_range(a, sz)

        # Populate FxNativeDescriptor at SETUP_DESCRIPTOR (flags=0, header=+8, rows=+16, events=+24, count=+32)
        desc_addr = pt['SETUP_DESCRIPTOR']
        self._w64(desc_addr + 0, 0)
        self._w64(desc_addr + DESC_HEADER_OFF, pt['SETUP_HEADER'])
        self._w64(desc_addr + DESC_ROWS_OFF, pt['SETUP_ROWS'])
        self._w64(desc_addr + DESC_EVENTS_OFF, pt['SETUP_EVENTS'])
        self.uc.mem_write(desc_addr + DESC_COUNT_OFF, struct.pack('<H', pt['SETUP_STOCK_ROW_COUNT']))

        # Populate SETUP_ROWS (44 bytes each: word[0..10])
        rows_addr = pt['SETUP_ROWS']
        self._w32(rows_addr + 0, pt['SETUP_FIRST_TEXT_ID'])
        tmpl_off = pt['SETUP_TEMPLATE_ROW_INDEX'] * 44
        self._w32(rows_addr + tmpl_off + 0, pt['SETUP_TEMPLATE_TEXT_ID'])

        # Populate SETUP_EVENTS pointers -> MENU_NAV_TABLE
        nav_addr = pt['MENU_NAV_TABLE']
        for i in range(pt['SETUP_STOCK_ROW_COUNT']):
            self._w64(pt['SETUP_EVENTS'] + i * 8, nav_addr)

        # Populate MENU_NAV_TABLE with 1 select event + 1 back event + terminal event (32 B each)
        if self.target == 'zr-c110':
            self._w64(nav_addr + 0, 0x2B7)
            self._w64(nav_addr + 32, 0x2B6)
            self._w64(nav_addr + 64, 0x3FD)
        elif self.target == 'zr-c200':
            self._w64(nav_addr + 0, 0x2B8)
            self._w64(nav_addr + 32, 0x2B7)
            self._w64(nav_addr + 64, 0x3FE)
        elif self.target == 'z63-c201':
            # Z6III copies orig_nav[0..13] and orig_nav[55] (terminal 0x3F2)
            self._w64(nav_addr + 0, 0x2B3)
            self._w64(nav_addr + 32, 0x2B2)
            self._w64(nav_addr + 14 * 32, 0x3F2)
            self._w64(nav_addr + 55 * 32, 0x3F2)
        else:
            # Z9 C5.32 / C5.33
            self._w64(nav_addr + 0, 0x298)
            self._w64(nav_addr + 32, 0x297)
            self._w64(nav_addr + 64, 0x3CA)

        # Populate PAGE_ROOTS[2] -> PAGE_ARRAY_BASE; Setup page at index SETUP_PAGE_ID (96 B each)
        self._w64(pt['PAGE_ROOTS'] + 2 * 8, PAGE_ARRAY_BASE)
        self.setup_page_addr = PAGE_ARRAY_BASE + pt['SETUP_PAGE_ID'] * 96
        self._w32(self.setup_page_addr + 0, (pt['SETUP_PAGE_ID'] << 16) | 2)
        self._w64(self.setup_page_addr + PAGE_DESC_OFF, desc_addr)

        # Populate FONT_MAP_ROOT & TEXT_ATTR_ROOT with valid stock tables
        self.stock_font_addr = STOCK_TABLES_BASE
        self.stock_attr_root_addr = STOCK_TABLES_BASE + 0x10000
        self._w64(pt['FONT_MAP_ROOT'], self.stock_font_addr)
        self._w64(pt['TEXT_ATTR_ROOT'], self.stock_attr_root_addr)
        if pt['LOCALE_INDEX_ADDR']:
            self._w32(pt['LOCALE_INDEX_ADDR'], 0)
        self._w32(pt['TEXT_COUNT_ADDR'], pt['STOCK_TEXT_COUNT'])
        lang_count = pt['STOCK_LANGUAGE_COUNT']
        for lang in range(lang_count):
            lang_tbl = STOCK_TABLES_BASE + 0x20000 + lang * 0x2000
            self._w64(self.stock_attr_root_addr + lang * 8, lang_tbl)

    def _register_stub(self, addr: int, name: str, fn) -> None:
        if not addr:
            return
        self._map_range(addr, 4)
        idx = len(self._stubs) + 1
        self.uc.mem_write(addr, struct.pack('<I', 0xD4200000 | ((idx & 0xFFFF) << 5)))
        self._stubs[addr] = (name, fn)

    def _install_rom_stubs(self) -> None:
        pt = self.port
        a64 = self._a64

        def stub_alloc(u) -> int:
            sz = u.reg_read(a64.UC_ARM64_REG_X0)
            self.alloc_calls += 1
            self.alloc_sizes.append(sz)
            if self.corrupt_setup_desc_on_alloc_min and sz >= self.corrupt_setup_desc_on_alloc_min and not self._corrupted_setup_desc:
                self._corrupted_setup_desc = True
                # Mutate p->descriptor right before CAS to simulate concurrent modification!
                self._w64(self.setup_page_addr + PAGE_DESC_OFF, 0xDEAD0000)
            if self.fail_next_alloc and sz >= self.fail_alloc_min_size:
                self.fail_next_alloc = False
                self.alloc_fail_injected += 1
                return 0
            aligned = (self.heap_ptr + 63) & ~63
            if aligned + sz > HEAP_BASE + HEAP_SIZE:
                return 0
            self.heap_ptr = aligned + max(sz, 16)
            return aligned

        def stub_free(u) -> int:
            return 0

        def stub_task_create(u) -> int:
            task_ptr = u.reg_read(a64.UC_ARM64_REG_X0)
            ctx = self._r64(task_ptr + 8)
            entry = self._r64(task_ptr + 16)
            stack_bytes = self._r64(task_ptr + 32)
            stack = self._r64(task_ptr + 40)
            tid = len(self.bg_tasks) + 1
            self.bg_tasks.append({
                'tid': tid, 'entry': entry, 'ctx': ctx,
                'sp': (stack + stack_bytes) & ~0xF,
                'started': False, 'regs': None, 'done': False,
            })
            return tid

        def stub_task_resume(u) -> int:
            return 0

        def stub_task_delay(u) -> int:
            if self._in_bg:
                # Yield cooperatively out of background loader task!
                return -999999  # sentinel handled in _on_intr
            return 0

        def stub_card_open(u) -> int:
            path_ptr = u.reg_read(a64.UC_ARM64_REG_X0)
            flags = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            path = self._read_cstr(path_ptr)
            self.open_history.append(path)
            key = path.upper()
            if flags != 0:
                # Create/write open (e.g. startup boot flag B_<TAG>.FLG)
                self.card_files[key] = b''
            elif key not in self.card_files:
                return 0x80000010  # FX_STARTUP_MISSING (native ENOENT)
            fd = self._next_fd
            self._next_fd += 1
            self._fds[fd] = (key, 0)
            return fd

        def stub_card_read(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            dst = u.reg_read(a64.UC_ARM64_REG_X1)
            room = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            got_ptr = u.reg_read(a64.UC_ARM64_REG_X3)
            if fd not in self._fds:
                self._w32(got_ptr, 0)
                return 1
            key, off = self._fds[fd]
            data = self.card_files[key]
            chunk = data[off:off + room]
            if chunk:
                u.mem_write(dst, chunk)
            self._fds[fd] = (key, off + len(chunk))
            self._w32(got_ptr, len(chunk))
            return 0

        def stub_card_write(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            src = u.reg_read(a64.UC_ARM64_REG_X1)
            size = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            done_ptr = u.reg_read(a64.UC_ARM64_REG_X3)
            if fd not in self._fds:
                self._w32(done_ptr, 0)
                return 1
            key, off = self._fds[fd]
            chunk = bytes(u.mem_read(src, size))
            buf = bytearray(self.card_files.get(key, b''))
            if off > len(buf):
                buf.extend(b'\x00' * (off - len(buf)))
            buf[off:off + len(chunk)] = chunk
            self.card_files[key] = bytes(buf)
            self._fds[fd] = (key, off + len(chunk))
            self._w32(done_ptr, len(chunk))
            return 0

        def stub_card_unlink(u) -> int:
            path = self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)).upper()
            self.card_files.pop(path, None)
            return 0

        def stub_card_close(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.close_calls += 1
            info = self._fds.pop(fd, None)
            if self.fail_card_close:
                if not self.fail_card_close_paths or (info and info[0] in self.fail_card_close_paths):
                    return 0x80000001
            return 0

        def stub_card_dir_open(u) -> int:
            fd_out = u.reg_read(a64.UC_ARM64_REG_X1)
            if not self.card_dir_entries:
                self._w32(fd_out, 0xFFFFFFFF)
                return 0x80000010  # FX_EMPTY
            dfd = self._next_fd
            self._next_fd += 1
            self._dir_fds[dfd] = 0
            self._w32(fd_out, dfd)
            return 0

        def stub_card_dir_next(u) -> int:
            dfd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            buf = u.reg_read(a64.UC_ARM64_REG_X1)
            cur = self._dir_fds.get(dfd, len(self.card_dir_entries))
            if cur >= len(self.card_dir_entries):
                return 0x80000030
            name, size = self.card_dir_entries[cur]
            self._dir_fds[dfd] = cur + 1
            entry = bytearray(0x220)
            nb = name.encode('ascii')
            entry[:len(nb)] = nb
            entry[0x20E] = 0x20  # archive file attribute
            struct.pack_into('<Q', entry, 0x218, size)
            u.mem_write(buf, bytes(entry))
            return 0

        def stub_card_dir_close(u) -> int:
            dfd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self._dir_fds.pop(dfd, None)
            return 0

        def stub_noop_zero(u) -> int:
            return 0

        self._register_stub(pt['HEAP_ALLOCATE'], 'HEAP_ALLOCATE', stub_alloc)
        self._register_stub(pt['HEAP_RELEASE'], 'HEAP_RELEASE', stub_free)
        self._register_stub(pt['TASK_CREATE'], 'TASK_CREATE', stub_task_create)
        self._register_stub(pt['TASK_RESUME'], 'TASK_RESUME', stub_task_resume)
        self._register_stub(pt['TASK_DELAY'], 'TASK_DELAY', stub_task_delay)
        self._register_stub(pt['CARD_OPEN'], 'CARD_OPEN', stub_card_open)
        self._register_stub(pt['CARD_READ'], 'CARD_READ', stub_card_read)
        self._register_stub(pt['CARD_WRITE'], 'CARD_WRITE', stub_card_write)
        self._register_stub(pt['CARD_CLOSE'], 'CARD_CLOSE', stub_card_close)
        self._register_stub(pt['CARD_UNLINK'], 'CARD_UNLINK', stub_card_unlink)
        self._register_stub(pt['CARD_DIR_OPEN'], 'CARD_DIR_OPEN', stub_card_dir_open)
        self._register_stub(pt['CARD_DIR_NEXT'], 'CARD_DIR_NEXT', stub_card_dir_next)
        self._register_stub(pt['CARD_DIR_CLOSE'], 'CARD_DIR_CLOSE', stub_card_dir_close)
        self._register_stub(self.profile['functions']['camera.card.rename'], 'CARD_RENAME', stub_noop_zero)
        for k in (
            'GUI_LOCK_FN', 'GUI_UNLOCK_FN', 'GUI_CURRENT_PAGE', 'GUI_FIND_ROW',
            'GUI_ROW_CHILD', 'GUI_MARK_DIRTY', 'GUI_COMPOSITOR_SUBMIT',
            'MENU_NAVIGATE_GROUP', 'FONT_LOCK_FN', 'FONT_UNLOCK_FN',
        ):
            if k in pt:
                self._register_stub(pt[k], k, stub_noop_zero)

    def _on_intr(self, u, intno: int, user_data) -> None:
        a64 = self._a64
        pc = u.reg_read(a64.UC_ARM64_REG_PC)
        if pc == HALT_ADDR:
            u.emu_stop()
            return
        entry = self._stubs.get(pc)
        if entry is None:
            raise RuntimeError(f'{self.target}: unexpected interrupt {intno} at PC={hex(pc)} LR={hex(u.reg_read(a64.UC_ARM64_REG_LR))}')
        name, fn = entry
        ret = fn(u)
        lr = u.reg_read(a64.UC_ARM64_REG_LR)
        if ret == -999999:
            # Yield from bg task at TASK_DELAY
            u.reg_write(a64.UC_ARM64_REG_X0, 0)
            u.reg_write(a64.UC_ARM64_REG_PC, lr)
            u.emu_stop()
            return
        if name == 'TASK_DELAY' and not self._in_bg and self._step_bg_on_delay:
            # Cooperatively yield foreground wait loop to let bg task progress
            u.reg_write(a64.UC_ARM64_REG_X0, 0)
            u.reg_write(a64.UC_ARM64_REG_PC, lr)
            self._fg_yielded = True
            u.emu_stop()
            return
        u.reg_write(a64.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
        u.reg_write(a64.UC_ARM64_REG_PC, lr)

    def _save_regs(self) -> dict[int, int]:
        a64 = self._a64
        reg_ids = [
            *(getattr(a64, f'UC_ARM64_REG_X{i}') for i in range(29)),
            a64.UC_ARM64_REG_FP, a64.UC_ARM64_REG_LR, a64.UC_ARM64_REG_SP,
            a64.UC_ARM64_REG_PC, a64.UC_ARM64_REG_NZCV,
        ]
        return {rid: self.uc.reg_read(rid) for rid in reg_ids}

    def _load_regs(self, saved: dict[int, int]) -> None:
        for rid, val in saved.items():
            self.uc.reg_write(rid, val)

    def call_fn(self, sym_or_addr: str | int, *args: int, step_bg: bool = False) -> int:
        a64 = self._a64
        addr = self.syms[sym_or_addr] if isinstance(sym_or_addr, str) else sym_or_addr
        self._in_bg = False
        self._step_bg_on_delay = step_bg
        self._fg_yielded = False
        for i, val in enumerate(args):
            self.uc.reg_write(getattr(a64, f'UC_ARM64_REG_X{i}'), val & 0xFFFFFFFFFFFFFFFF)
        self.uc.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + 0x40000)
        self.uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
        cur_pc = addr
        for _ in range(120):
            self._fg_yielded = False
            self.uc.emu_start(cur_pc, HALT_ADDR, timeout=5_000_000, count=2_000_000)
            if not self._fg_yielded:
                break
            saved_fg = self._save_regs()
            self.step_all_bg_tasks()
            self._load_regs(saved_fg)
            self._in_bg = False
            self._step_bg_on_delay = step_bg
            cur_pc = saved_fg[a64.UC_ARM64_REG_PC]
        self._step_bg_on_delay = False
        return self.uc.reg_read(a64.UC_ARM64_REG_X0)

    def step_bg_task(self, idx: int = 0) -> None:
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
        self.uc.emu_start(start_pc, HALT_ADDR, timeout=5_000_000, count=2_000_000)
        t['regs'] = self._save_regs()
        if t['regs'][a64.UC_ARM64_REG_PC] == HALT_ADDR:
            t['done'] = True
        self._in_bg = False

    def step_all_bg_tasks(self) -> None:
        # Snapshot length so newly spawned tasks step on the next round too
        n = len(self.bg_tasks)
        for idx in range(n):
            self.step_bg_task(idx)

    def dispatch_sys_event(self, event_id: int, step_bg: bool = False) -> int:
        msg_addr = STOCK_TABLES_BASE + 0xF0000
        self.uc.mem_write(msg_addr, bytes(64))
        self._w32(msg_addr + 32, event_id)
        sym = self._sym('system_dispatch')
        return self.call_fn(sym, msg_addr, 0, step_bg=step_bg)

    def _sym(self, role: str) -> str:
        if self.stage2:
            stage2_map = {
                'attach': 'fx_port_card_port_attach',
                'system_dispatch': 'fx_port_system_dispatch',
                'menu_page': 'fx_port_menu_page',
                'ptp_init': 'fx_port_ptp_init',
                'module_stage': 'fx_port_module_stage',
            }
            if stage2_map.get(role) in self.syms:
                return stage2_map[role]
        pfx = {'zr': 'fx_c110', 'z9': 'fx_z9', 'z63': 'fx_z63'}[self.family]
        legacy_map = {
            'attach': f'{pfx}_card_port_attach',
            'system_dispatch': f'{pfx}_system_dispatch',
            'menu_page': f'{pfx}_menu_page',
            'ptp_init': f'{pfx}_ptp_init',
            'module_stage': f'{pfx}_module_stage',
        }
        return legacy_map[role]


class R544Stage2PortSymmetryTests(unittest.TestCase):
    _tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    _images: dict[str, dict] = {}
    _canary_images: dict[str, dict] = {}

    @classmethod
    def setUpClass(cls) -> None:
        try:
            import unicorn  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest(f'unicorn Python package required: {exc}')
        if not all(_find_tool(t) for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-nm')):
            raise unittest.SkipTest('LLVM AArch64 tools required')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        cls._tmp_ctx = tempfile.TemporaryDirectory(prefix='fenestra-s2-sym-', dir=TMP_ROOT)
        work = Path(cls._tmp_ctx.name)
        with ThreadPoolExecutor(max_workers=len(TARGETS)) as ex:
            futs = [ex.submit(_build_target_elf, work, ROOT, t) for t in TARGETS]
            for f in futs:
                img = f.result()
                cls._images[img['target']] = img

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmp_ctx is not None:
            cls._tmp_ctx.cleanup()
            cls._tmp_ctx = None

    def _find_manage_modules_cb(self, vm: PortUnicornVM) -> int:
        """Read the built Fenestra page in Unicorn and locate the manage_modules action callback."""
        page_ptr = vm.call_fn(vm._sym('menu_page'), 2, FX_NATIVE_FENESTRA_PAGE)
        self.assertNotEqual(page_ptr, 0, f'{vm.target}: failed to locate Fenestra root page after attach')
        desc_ptr = vm._r64(page_ptr + PAGE_DESC_OFF)
        self.assertNotEqual(desc_ptr, 0, f'{vm.target}: Fenestra page has NULL descriptor')
        events_ptr = vm._r64(desc_ptr + DESC_EVENTS_OFF)
        count = struct.unpack('<H', vm.uc.mem_read(desc_ptr + DESC_COUNT_OFF, 2))[0]
        for r in range(count):
            ev_arr = vm._r64(events_ptr + r * 8)
            if not ev_arr:
                continue
            for j in range(18):
                ev_code = vm._r64(ev_arr + j * 32) & 0xFFFF
                nxt = vm._r64(ev_arr + j * 32 + 24)
                cb = vm._r64(ev_arr + j * 32 + 8)
                cond = vm._r64(ev_arr + j * 32 + 16)
                if nxt == FX_NATIVE_MANAGER_PAGE_BASE:
                    return cond if cond else cb
                if ev_code in (0x3CA, 0x3F2, 0x3FD, 0x3FE):
                    break
        self.fail(f'{vm.target}: manage_modules row not found in Fenestra menu (count={count})')
        return 0

    def _locate_manager_ptr(self, vm: PortUnicornVM) -> int:
        state_ptr = vm._r64(vm.syms['drv_port_state'])
        self.assertNotEqual(state_ptr, 0, f'{vm.target}: state not published')
        if vm.family == 'zr' and not vm.stage2:
            meta = vm.syms['fx_c110_manager_ui_metadata']
            mgmt_off = vm._r32(meta + 8)
            mgmt_ptr = vm._r64(state_ptr + mgmt_off)
            self.assertNotEqual(mgmt_ptr, 0, f'{vm.target}: management not created')
            # FxNativeModules has FxModuleManager manager at offset 0 (first field!)
            return mgmt_ptr
        # Z9 / Z6III legacy or Stage-2: fx_*_menu_metadata[10] = offsetof(State, management)
        for mname in ('fx_port_menu_metadata', 'fx_z9_menu_metadata', 'fx_z63_menu_metadata'):
            if mname in vm.syms:
                meta = vm.syms[mname]
                mgmt_off = vm._r32(meta + 10 * 4)
                mgmt_ptr = vm._r64(state_ptr + mgmt_off)
                self.assertNotEqual(mgmt_ptr, 0, f'{vm.target}: management not created')
                # FxNativeModules has FxModuleManager manager at offset 0 (first field!)
                return mgmt_ptr
        self.fail(f'{vm.target}: could not locate manager pointer metadata')
        return 0

    def test_r77_79_transactional_menu_attach_retry_all_5_targets(self) -> None:
        """R77-79: transient text_bank alloc or descriptor CAS failure must recover on retry across all 5 targets."""
        failures: list[str] = []
        for t in TARGETS:
            # Subcase A: transient text_bank allocation failure on attempt 1 -> retry succeeds
            vm = PortUnicornVM(self._images[t])
            # First call attach with failing text_bank alloc (text_bank > 16 KiB, State > 4 KiB; fail 2nd alloc!)
            # Let State allocate first via EVT_APP_READY with alloc #2 failing:
            vm.fail_next_alloc = True
            vm.fail_alloc_min_size = 1  # will fail State? No — allocate State cleanly first!
            vm.fail_next_alloc = False
            # Create early state cleanly via card_port_attach while setup descriptor temporarily unready
            saved_desc = vm._r64(vm.setup_page_addr + PAGE_DESC_OFF)
            vm._w64(vm.setup_page_addr + PAGE_DESC_OFF, 0)
            vm.call_fn(vm._sym('attach'), step_bg=True)
            vm._w64(vm.setup_page_addr + PAGE_DESC_OFF, saved_desc)

            # Attempt 1: fail the text_bank allocation inside try_install_menu / attach!
            vm.fail_next_alloc = True
            vm.fail_alloc_min_size = 1024
            vm.dispatch_sys_event(vm.port['EVT_APP_READY'])
            if vm.alloc_fail_injected != 1:
                failures.append(f'{t}[alloc]: harness did not reach text_bank allocation on attempt 1!')
                continue
            desc_after_fail = vm._r64(vm.setup_page_addr + PAGE_DESC_OFF)
            if desc_after_fail != saved_desc:
                failures.append(f'{t}[alloc]: setup descriptor mutated despite alloc failure ({hex(desc_after_fail)})')
                continue
            if vm._r64(vm.port['FONT_MAP_ROOT']) != vm.stock_font_addr:
                failures.append(f'{t}[alloc]: FONT_MAP_ROOT not preserved on alloc failure')
                continue

            # Attempt 2: retry with healthy allocator -> MUST attach cleanly!
            vm.fail_next_alloc = False
            vm.dispatch_sys_event(vm.port['EVT_APP_READY'])
            desc_after_retry = vm._r64(vm.setup_page_addr + PAGE_DESC_OFF)
            if desc_after_retry == saved_desc:
                failures.append(f'{t}[alloc]: R77-79 bricked after first text_bank alloc failure (retry failed to attach!)')
                continue

            # Subcase B: transient p->descriptor CAS mismatch -> rollback roots -> retry succeeds!
            vm2 = PortUnicornVM(self._images[t])
            vm2._w64(vm2.setup_page_addr + PAGE_DESC_OFF, 0)
            vm2.call_fn(vm2._sym('attach'), step_bg=True)
            vm2._w64(vm2.setup_page_addr + PAGE_DESC_OFF, saved_desc)
            vm2.corrupt_setup_desc_on_alloc_min = 4096
            vm2.dispatch_sys_event(vm2.port['EVT_APP_READY'])
            if not vm2._corrupted_setup_desc:
                failures.append(f'{t}[cas]: harness did not reach text_bank allocation before CAS!')
                continue
            if vm2._r64(vm2.port['FONT_MAP_ROOT']) != vm2.stock_font_addr:
                failures.append(f'{t}[cas]: FONT_MAP_ROOT not rolled back after CAS failure')
                continue
            vm2.corrupt_setup_desc_on_alloc_min = 0
            vm2._w64(vm2.setup_page_addr + PAGE_DESC_OFF, saved_desc)
            vm2.dispatch_sys_event(vm2.port['EVT_APP_READY'])
            if vm2._r64(vm2.setup_page_addr + PAGE_DESC_OFF) == saved_desc:
                failures.append(f'{t}[cas]: R77-79 bricked after descriptor CAS failure (retry failed to attach!)')
        self.assertEqual(failures, [], 'R77-79 symmetry failures:\n' + '\n'.join(failures))

    def test_r95_boot_settled_vs_abort_precedence_all_5_targets(self) -> None:
        """R95: simultaneous boot_settled + boot_aborted/shutdown returns FX_INTERRUPTED identically across all 5 targets."""
        failures: list[str] = []
        for t in TARGETS:
            # 1. Healthy control: boot settles, no abort -> FX_OK
            vm_ok = PortUnicornVM(self._images[t])
            rc_ok = vm_ok.call_fn(vm_ok._sym('attach'), step_bg=True) & 0xFFFFFFFF
            if rc_ok != FX_OK:
                failures.append(f'{t}[healthy]: expected FX_OK (0), got {rc_ok}')
                continue

            # 2. Race: boot already settled AND boot_aborted == 1 -> MUST return FX_INTERRUPTED!
            vm_ok._w32(vm_ok.syms['drv_boot_aborted'], 1)
            rc_abort = vm_ok.call_fn(vm_ok._sym('attach'), step_bg=True) & 0xFFFFFFFF
            if rc_abort != FX_INTERRUPTED:
                failures.append(
                    f'{t}[settled+abort]: R95 precedence drift -- expected FX_INTERRUPTED (13), got {rc_abort}'
                )
                continue

            # 3. Race: boot already settled AND shutting_down == 1 -> MUST return FX_INTERRUPTED!
            vm_ok._w32(vm_ok.syms['drv_boot_aborted'], 0)
            vm_ok.dispatch_sys_event(vm_ok.port['EVT_SHUTDOWN'], step_bg=True)
            rc_sd = vm_ok.call_fn(vm_ok._sym('attach'), step_bg=True) & 0xFFFFFFFF
            if rc_sd != FX_INTERRUPTED:
                failures.append(
                    f'{t}[settled+shutdown]: R95 precedence drift -- expected FX_INTERRUPTED (13), got {rc_sd}'
                )
        self.assertEqual(failures, [], 'R95 precedence failures:\n' + '\n'.join(failures))

    def test_r96_97_shutdown_cancel_resumes_module_manager_all_5_targets(self) -> None:
        """R96-97: SHUTDOWN -> SHUTDOWN_CANCEL must resume an already-opened Module Manager across all 5 targets."""
        failures: list[str] = []
        for t in TARGETS:
            vm = PortUnicornVM(self._images[t])
            # Attach + settle boot + bind Setup menu
            rc = vm.call_fn(vm._sym('attach'), step_bg=True) & 0xFFFFFFFF
            if rc != FX_OK:
                failures.append(f'{t}: initial attach failed rc={rc}')
                continue
            vm.dispatch_sys_event(vm.port['EVT_APP_READY'], step_bg=True)

            # Open Module Manager via the real Fenestra menu row callback
            manage_cb = self._find_manage_modules_cb(vm)
            opened = vm.call_fn(manage_cb, 0) & 0xFFFFFFFF
            if opened != 1:
                failures.append(f'{t}: manage_modules returned {opened}')
                continue
            mgr_ptr = self._locate_manager_ptr(vm)
            before = vm.call_fn('drv_manager_page_probe', mgr_ptr) & 0xFFFFFFFF
            if before == FX_STATE:
                failures.append(f'{t}: manager unexpectedly in FX_STATE before shutdown')
                continue

            # Trigger SHUTDOWN (stepping bg task so Z9/Z6III startup_stop also shuts down manager)
            vm.dispatch_sys_event(vm.port['EVT_SHUTDOWN'], step_bg=True)
            vm.step_all_bg_tasks()
            during = vm.call_fn('drv_manager_page_probe', mgr_ptr) & 0xFFFFFFFF
            if during != FX_STATE:
                failures.append(f'{t}: manager did not shut down on EVT_SHUTDOWN (rc={during})')
                continue

            # Trigger SHUTDOWN_CANCEL -> manager MUST resume!
            vm.dispatch_sys_event(vm.port['EVT_SHUTDOWN_CANCEL'], step_bg=True)
            vm.step_all_bg_tasks()
            after = vm.call_fn('drv_manager_page_probe', mgr_ptr) & 0xFFFFFFFF
            if after == FX_STATE:
                failures.append(
                    f'{t}: R96-97 Module Manager stuck in FX_STATE after SHUTDOWN_CANCEL!'
                )
        self.assertEqual(failures, [], 'R96-97 resume failures:\n' + '\n'.join(failures))

    def test_r15_05_full_event_queue_delivers_stop_all_5_targets(self) -> None:
        """R15-05: full 8-slot FxServiceOwner queue must still guarantee FX_EVENT_STOP via FX_S_EVENT on all 5 targets."""
        failures: list[str] = []
        for t in TARGETS:
            vm = PortUnicornVM(self._images[t])
            rc = vm.call_fn('drv_test_r15_05_full_queue') & 0xFFFFFFFF
            if rc != 0:
                failures.append(f'{t}: R15-05 full-queue FX_EVENT_STOP delivery failed (rc={rc})')
        self.assertEqual(failures, [], 'R15-05 failures:\n' + '\n'.join(failures))

    def test_r20_01_single_open_close_propagates_error_all_5_targets(self) -> None:
        """R20-01: single_open_close must propagate CARD_CLOSE error (FX_CLOSE) instead of silently swallowing it."""
        failures: list[str] = []
        for t in TARGETS:
            vm = PortUnicornVM(self._images[t])
            # Construct a real AUTO-enabled startup slot via target's own fx_startup_configure or valid slot record
            # Put 2 corrupt .wlm files in A:\FENESTRA\ and inject CARD_CLOSE failure on a.wlm!
            drive = vm.profile.get('boot_drive', 'A')
            tag = _load_host_modules(ROOT)[0].firmware_tag(vm.profile['sha256'])
            # Build valid 48-byte FXS1 startup slot with desired=FX_STARTUP_AUTO (1), gen=1
            rec_id = vm.profile.get('build', {}).get('record_identity') or int(vm.profile['sha256'][:8], 16)
            slot_bytes = self._make_startup_slot(rec_id, desired=(FX_STARTUP_AUTO | FX_STARTUP_DEMO), gen=1)
            vm.card_files[f'{drive}:\\FENESTRA\\S_{tag}.0'] = slot_bytes
            vm.card_files[f'{drive}:\\FENESTRA\\A.WLM'] = b'\x00' * 256
            vm.card_files[f'{drive}:\\FENESTRA\\B.WLM'] = b'\x00' * 256
            vm.card_dir_entries = [(f'S_{tag}.0', len(slot_bytes)), ('a.wlm', 256), ('b.wlm', 256)]
            vm.fail_card_close = True
            vm.fail_card_close_paths = {f'{drive}:\\FENESTRA\\A.WLM'}

            # Run boot/loader so it discovers a.wlm & b.wlm and runs single_open_preflight("a.wlm") -> single_open_close()
            vm.call_fn(vm._sym('attach'), step_bg=True)
            for _ in range(8):
                vm.step_all_bg_tasks()
            opened_a = any(p.upper().endswith('\\A.WLM') for p in vm.open_history)
            opened_b = any(p.upper().endswith('\\B.WLM') for p in vm.open_history)
            if not opened_a:
                failures.append(f'{t}: loader never reached single_open_preflight(a.wlm) (opens={vm.open_history})')
                continue
            if opened_b:
                failures.append(
                    f'{t}: R20-01 single_open_close swallowed CARD_CLOSE failure on a.wlm and opened b.wlm!'
                )
        self.assertEqual(failures, [], 'R20-01 close-error propagation failures:\n' + '\n'.join(failures))

    def test_zero_hardcoding_drift_identity_and_ptp_all_5_targets(self) -> None:
        """Zero hardcoding drift: real + canary FX_TARGET_MODEL/VERSION and FX_PORT_TARGET_IDENTITY across all 5 targets."""
        failures: list[str] = []
        # Pass 1: real profile values on pre-built 5-target ELFs
        for t in TARGETS:
            vm = PortUnicornVM(self._images[t])
            ptp_buf = HEAP_BASE + 0x700000
            out_buf = HEAP_BASE + 0x702000
            vm.uc.mem_write(ptp_buf, bytes(8192))
            vm.uc.mem_write(out_buf, bytes(64))
            vm.call_fn(vm._sym('ptp_init'), ptp_buf)
            ok = vm.call_fn('drv_ptp_get_identity', ptp_buf, out_buf) & 0xFFFFFFFF
            if ok != 1:
                failures.append(f'{t}[real]: ptp_init left identity NULL')
                continue
            model_ptr = vm._r64(out_buf + 8)
            ver_ptr = vm._r64(out_buf + 16)
            got_model = vm._read_cstr(model_ptr) if model_ptr else ''
            got_ver = vm._read_cstr(ver_ptr) if ver_ptr else ''
            if got_model != vm.profile['model'] or got_ver != vm.profile['version']:
                failures.append(
                    f'{t}[real]: PTP identity mismatch got=({got_model!r},{got_ver!r}) '
                    f'want=({vm.profile["model"]!r},{vm.profile["version"]!r})'
                )

        # Pass 2: Canary override rebuild proving ZERO hardcoded model/version/identity bytes!
        canary_id = 'cafebabe' * 8
        canary = {
            'model': 'CanaryCam',
            'version': 'C 9.99',
            'module_identity': canary_id,
            'ptp_version_code': 999,
            'record_id': 999,
        }
        work = Path(self._tmp_ctx.name)
        with ThreadPoolExecutor(max_workers=len(TARGETS)) as ex:
            futs = [ex.submit(_build_target_elf, work, ROOT, t, canary=canary) for t in TARGETS]
            canary_imgs = [f.result() for f in futs]

        for img in canary_imgs:
            t = img['target']
            vm = PortUnicornVM(img)
            ptp_buf = HEAP_BASE + 0x700000
            out_buf = HEAP_BASE + 0x702000
            vm.uc.mem_write(ptp_buf, bytes(8192))
            vm.uc.mem_write(out_buf, bytes(64))
            vm.call_fn(vm._sym('ptp_init'), ptp_buf)
            ok = vm.call_fn('drv_ptp_get_identity', ptp_buf, out_buf) & 0xFFFFFFFF
            got_model = vm._read_cstr(vm._r64(out_buf + 8)) if (ok == 1 and vm._r64(out_buf + 8)) else ''
            got_ver = vm._read_cstr(vm._r64(out_buf + 16)) if (ok == 1 and vm._r64(out_buf + 16)) else ''
            if got_model != 'CanaryCam' or got_ver != 'C 9.99':
                failures.append(
                    f'{t}[canary-ptp]: hardcoded model/version drift! got=({got_model!r},{got_ver!r}) want=("CanaryCam","C 9.99")'
                )
            # Check that canary module_identity bytes appear in .rodata and real stock identity does NOT
            canary_raw = bytes.fromhex(canary_id)
            stock_raw = bytes.fromhex(img['profile']['module_identity'])
            if canary_raw not in img['bin']:
                failures.append(f'{t}[canary-id]: FX_PORT_TARGET_IDENTITY canary missing from compiled AArch64 binary!')
            if stock_raw in img['bin'] and img['profile']['module_identity'] != img['profile']['sha256']:
                failures.append(f'{t}[canary-id]: stale stock module_identity still hardcoded in binary!')
            # Verify pure-data hal_profile.c carries canary identity (zero stock SHA) and
            # target-independent port_module_stage.c hardcodes NEITHER canary nor stock SHA!
            hal_obj = img['obj_map'].get('hal_profile.c')
            if hal_obj and hal_obj.is_file():
                hal_bytes = hal_obj.read_bytes()
                if canary_raw not in hal_bytes:
                    failures.append(f'{t}[canary-hal]: canary FX_PORT_TARGET_IDENTITY missing in hal_profile.c!')
                if stock_raw in hal_bytes and stock_raw != canary_raw and img['profile']['module_identity'] != img['profile']['sha256']:
                    failures.append(f'{t}[canary-hal]: hardcoded stock SHA bytes in hal_profile.c!')
            for ms_name in ('port_module_stage.c', 'module_stage.c'):
                ms_obj = img['obj_map'].get(ms_name)
                if ms_obj and ms_obj.is_file():
                    ms_bytes = ms_obj.read_bytes()
                    if stock_raw in ms_bytes and stock_raw != canary_raw:
                        failures.append(f'{t}[canary-module-stage]: hardcoded stock SHA bytes in {ms_name}!')
        self.assertEqual(failures, [], 'Hardcoding drift failures:\n' + '\n'.join(failures))

    @staticmethod
    def _make_startup_slot(record_id: int, desired: int, gen: int) -> bytes:
        import zlib
        # Exact 64-byte FXCONF1 record layout from src/startup.c:23-27
        buf = bytearray(64)
        buf[0:8] = b'FXCONF1\x00'
        struct.pack_into('<III', buf, 8, record_id & 0xFFFFFFFF, gen & 0xFFFFFFFF, desired & 0xFFFFFFFF)
        crc = zlib.crc32(bytes(buf[:60])) & 0xFFFFFFFF
        struct.pack_into('<I', buf, 60, crc)
        return bytes(buf)


if __name__ == '__main__':
    unittest.main()
