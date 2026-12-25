"""Tier 2 Unicorn AArch64 test for real unmodified zr_c110 observation/trace/frame wrappers.

Catches the 5a492c8 *n=0 forwarding regression and verifies exact out_cap boundary checks
(0, 191, 192, 223, 224) across FX_OBS_DESCRIBE, FX_OBS_ARM/FIND/STATUS/STOP/READ/RELEASE,
FX_OBS_TRACE, FX_OBS_FRAME, and operation 10 (event trace), verifies lazy *_create() is NOT
called on rejected out_cap / invalid ops / uncreated STATUS, and includes positive-control
mutants on observation.c (*n=0), sensor_trace_native.c (dropped out_cap<192u), and
frame_debug.c (dropped pre-create op==1 source/geometry guard).
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from _native_runner import default_tmp_root

ROOT = Path(__file__).resolve().parents[1]


def _find_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    out = subprocess.check_output([nm, '-n', str(elf)], text=True)
    syms: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


DRIVER_C = r"""
#include "fenestra_c110_observation.h"
#include "fenestra_c110_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "sensor_trace_native.h"
#include "event_trace_native.h"
#include "frame_sample_native.h"
#include "c110_debug_identity.h"

const uint8_t fx_c110_debug_base[32] = {1};
const uint8_t fx_c110_debug_package[32] = {2};
const uint8_t fx_c110_debug_identity[32] = {3};

static FxC110Observation g_obs;
static FxSensorTrace g_st;
static FxEventTrace g_et;
static FxPtp g_ptp;
static uint8_t g_out[2048];
static uint32_t g_out_n;
static uint8_t g_in[128];

static uint32_t g_st_creates, g_et_creates;
static int g_st_created, g_et_created;

FxC110Observation *fx_c110_menu_observation(void) { return &g_obs; }
FxSensorTrace *fx_c110_menu_sensor_trace(void) { return g_st_created ? &g_st : 0; }
FxSensorTrace *fx_c110_menu_sensor_trace_create(void) { ++g_st_creates; g_st_created = 1; return &g_st; }
FxEventTrace *fx_c110_menu_event_trace(void) { return g_et_created ? &g_et : 0; }
FxEventTrace *fx_c110_menu_event_trace_create(void) { ++g_et_creates; g_et_created = 1; return &g_et; }
FxPtp *fx_c110_menu_ptp(void) { return &g_ptp; }
int fx_c110_menu_ptp_active(void) { return 1; }
uint64_t fx_c110_observation_activation(void) { return 7u; }
int fx_c110_rtos_read_normal(uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) {
    (void)a; *p = 0u; memset(o, 0x5au, n); return 1;
}
int fx_c110_rtos_read_native(uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) {
    (void)a; *p = 0u; memset(o, 0xa5u, n); return 1;
}

static uint32_t check_describe_obs(void) {
    memset(g_in, 0, 16u);
    fx_ptp_put32(g_in, FX_OBS_DESCRIBE);
    g_out_n = 0u;
    if (fx_c110_observation_request(g_in, 4u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 1u;
    g_out_n = 223u;
    if (fx_c110_observation_request(g_in, 4u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 2u;
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 4u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 224u) return 3u;
    if (memcmp(g_out, "FXOV", 4u) != 0) return 4u;
    return 0u;
}

static uint32_t check_arm_obs(void) {
    memset(g_in, 0, 44u);
    fx_ptp_put32(g_in, FX_OBS_ARM);
    g_in[4] = 0x11u;
    fx_ptp_put32(g_in + 20u, 1u);
    fx_ptp_put32(g_in + 24u, 100u);
    fx_ptp_put32(g_in + 28u, 1000u);
    fx_ptp_put32(g_in + 32u, 1u);
    g_out_n = 0u;
    if (fx_c110_observation_request(g_in, 44u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 10u;
    g_out_n = 191u;
    if (fx_c110_observation_request(g_in, 44u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 11u;
    g_out_n = 192u;
    /* ARM forwards out_cap=192 cleanly; run_all() pre-sets g_obs.task = 1 to bypass task creation. */
    if (fx_c110_observation_request(g_in, 44u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 12u;
    if (memcmp(g_out, "FXO1", 4u) != 0) return 13u;
    uint8_t id_req[28] = {0};
    /* FIND with out_cap=191 fails, out_cap=192 succeeds. */
    uint8_t find_req[20] = {0};
    fx_ptp_put32(find_req, FX_OBS_FIND);
    find_req[4] = 0x11u;
    g_out_n = 191u;
    if (fx_c110_observation_request(find_req, 20u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 14u;
    g_out_n = 192u;
    if (fx_c110_observation_request(find_req, 20u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 15u;
    /* Extract capture id + token for STATUS/STOP/READ/RELEASE checks. */
    memcpy(id_req + 4u, g_out + 16u, 8u);
    memcpy(id_req + 12u, g_out + 24u, 16u);
    fx_ptp_put32(id_req, FX_OBS_STATUS);
    g_out_n = 191u;
    if (fx_c110_observation_request(id_req, 28u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 16u;
    g_out_n = 192u;
    if (fx_c110_observation_request(id_req, 28u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 17u;
    fx_ptp_put32(id_req, FX_OBS_STOP);
    g_out_n = 191u;
    if (fx_c110_observation_request(id_req, 28u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 18u;
    g_out_n = 192u;
    if (fx_c110_observation_request(id_req, 28u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 19u;
    /* Transition STOPPING -> COMPLETE so FX_OBS_READ tests out_cap==0 rather than FX_PTP_BUSY. */
    g_obs.recorder.phase = FX_OBS_COMPLETE;
    uint8_t read_req[36] = {0};
    fx_ptp_put32(read_req, FX_OBS_READ);
    memcpy(read_req + 4u, id_req + 4u, 24u);
    fx_ptp_put32(read_req + 32u, 16u);
    g_out_n = 0u;
    if (fx_c110_observation_request(read_req, 36u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 110u;
    fx_ptp_put32(id_req, FX_OBS_RELEASE);
    g_out_n = 0u;
    if (fx_c110_observation_request(id_req, 28u, g_out, &g_out_n) != FX_PTP_OK) return 111u;
    return 0u;
}

static uint32_t check_trace_sensor(void) {
    memset(g_in, 0, 48u);
    fx_ptp_put32(g_in, FX_OBS_TRACE);
    fx_ptp_put32(g_in + 4u, FX_ST_DESCRIBE);
    g_out_n = 223u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 20u;
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 224u) return 21u;
    if (memcmp(g_out, "FXTD", 4u) != 0) return 22u;

    memset(g_in, 0, 48u);
    fx_ptp_put32(g_in, FX_OBS_TRACE);
    fx_ptp_put32(g_in + 4u, FX_ST_ARM);
    g_in[8] = 0x22u;
    fx_ptp_put32(g_in + 24u, 1000u);
    fx_ptp_put32(g_in + 28u, 4u);
    g_out_n = 191u;
    if (fx_c110_observation_request(g_in, 40u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 23u;
    /* Rejecting short out_cap MUST NOT lazily allocate FxSensorTrace (MEDIUM-2)! */
    if (g_st_creates != 0u) return 26u;
    g_out_n = 192u;
    if (fx_c110_observation_request(g_in, 40u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 24u;
    if (memcmp(g_out, "FXTC", 4u) != 0) return 25u;
    return 0u;
}

static uint32_t check_event_trace(void) {
    memset(g_in, 0, 56u);
    fx_ptp_put32(g_in, 10u);
    fx_ptp_put32(g_in + 4u, 0u);
    g_out_n = 223u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 30u;
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 224u) return 31u;
    if (memcmp(g_out, "FXED", 4u) != 0) return 32u;

    memset(g_in, 0, 56u);
    fx_ptp_put32(g_in, 10u);
    fx_ptp_put32(g_in + 4u, 1u);
    g_in[8] = 0x33u;
    fx_ptp_put32(g_in + 24u, 1000u);
    fx_ptp_put32(g_in + 28u, 4u);
    fx_ptp_put64(g_in + 40u, 1u);
    g_out_n = 191u;
    if (fx_c110_observation_request(g_in, 48u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 33u;
    if (g_et_creates != 0u) return 36u;
    g_out_n = 192u;
    if (fx_c110_observation_request(g_in, 48u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 34u;
    if (memcmp(g_out, "FXEC", 4u) != 0) return 35u;
    return 0u;
}

static uint32_t check_frame_debug(void) {
    memset(g_in, 0, 72u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 0u);
    g_out_n = 191u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 40u;
    g_out_n = 192u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 41u;
    if (memcmp(g_out, "FXFD", 4u) != 0) return 42u;

    g_et_created = 0; g_et_creates = 0u;
    memset(g_in, 0, 72u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 99u);
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_UNSUPPORTED) return 48u;
    if (g_et_creates != 0u) return 49u;
    /* Uncreated op=2 (STATUS) must return FX_PTP_STALE without allocating FxEventTrace (MEDIUM-4). */
    memset(g_in, 0, 72u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 2u);
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 8u, g_out, &g_out_n) != FX_PTP_STALE) return 50u;
    if (g_et_creates != 0u) return 51u;
    /* Invalid op=1 (source=99, valid w/h/bpp) must return FX_PTP_ARGUMENT without allocating FxEventTrace (MEDIUM-4). */
    memset(g_in, 0, 72u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 1u);
    fx_ptp_put32(g_in + 32u, 99u);
    fx_ptp_put32(g_in + 44u, 1u);
    fx_ptp_put32(g_in + 48u, 1u);
    fx_ptp_put32(g_in + 60u, 16u);
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 68u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 52u;
    if (g_et_creates != 0u) return 53u;
    memset(g_in, 0, 72u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 1u);
    g_in[8] = 0x44u;
    fx_ptp_put32(g_in + 24u, 100u);
    fx_ptp_put32(g_in + 32u, 1u);
    fx_ptp_put32(g_in + 56u, 16u);
    g_out_n = 223u;
    if (fx_c110_observation_request(g_in, 68u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 43u;
    if (g_et_creates != 0u) return 49u;
    g_out_n = 224u;
    if (fx_c110_observation_request(g_in, 68u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 224u) return 44u;
    if (memcmp(g_out, "FXFC", 4u) != 0) return 45u;

    /* READ beyond s->used (0 right after ARM) must fail with FX_PTP_ARGUMENT. */
    memset(g_in, 0, 44u);
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    fx_ptp_put32(g_in + 4u, 3u);
    fx_ptp_put32(g_in + 32u, 0u);
    fx_ptp_put32(g_in + 36u, 16u);
    g_out_n = 16u;
    if (fx_c110_observation_request(g_in, 40u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 54u;
    /* READ with out_cap=0 must fail with FX_PTP_ARGUMENT, not copy 16 bytes! */
    g_et.frame.used = 64u;
    g_out_n = 0u;
    if (fx_c110_observation_request(g_in, 40u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 46u;
    g_out_n = 16u;
    if (fx_c110_observation_request(g_in, 40u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 16u) return 47u;
    return 0u;
}

uint32_t run_all(void) {
    memset(&g_obs, 0, sizeof(g_obs));
    memset(&g_st, 0, sizeof(g_st));
    memset(&g_et, 0, sizeof(g_et));
    memset(&g_ptp, 0, sizeof(g_ptp));
    fx_c110_observation_init(&g_obs);
    atomic_store(&g_ptp.enabled, 1u);
    g_st_creates = g_et_creates = 0u;
    g_st_created = g_et_created = 0;
    /* Directly set task=1 to bypass RTOS task creation (only forwarding/out_cap are under test). */
    atomic_store(&g_obs.task, 1);
    uint32_t rc;
    if ((rc = check_describe_obs()) != 0u) return rc;
    if ((rc = check_arm_obs()) != 0u) return rc;
    if ((rc = check_trace_sensor()) != 0u) return rc;
    if ((rc = check_event_trace()) != 0u) return rc;
    if ((rc = check_frame_debug()) != 0u) return rc;
    return 0u;
}
"""


def _build_and_run_unicorn(
    obs_c_override: Path | None = None,
    sensor_c_override: Path | None = None,
    frame_c_override: Path | None = None,
) -> int:
    import unicorn as uc_mod
    import unicorn.arm64_const as uc_arm64

    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    objcopy = _find_tool('llvm-objcopy')
    nm = _find_tool('llvm-nm')
    assert clang and lld and objcopy and nm
    tmp_root = default_tmp_root()
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='zr-obs-uc-', dir=tmp_root) as tmp:
        folder = Path(tmp)
        driver = folder / 'driver.c'
        driver.write_text(DRIVER_C, encoding='ascii')
        ident_h = folder / 'c110_debug_identity.h'
        ident_h.write_text(
            '#ifndef C110_DBG_ID_H\n#define C110_DBG_ID_H\n#include <stdint.h>\n'
            'extern const uint8_t fx_c110_debug_base[32];\n'
            'extern const uint8_t fx_c110_debug_package[32];\n'
            'extern const uint8_t fx_c110_debug_identity[32];\n#endif\n',
            encoding='ascii',
        )
        (folder / 'c110_event_config.h').write_text(
            '#include <stdint.h>\n'
            '#define FX_C110_EVENT_MASK UINT64_C(0x1)\n'
            'static const struct {uint64_t pc;uint32_t template_id,event,kind,depth;} fx_event_sites[]={{0u,0u,0u,0u,0u}};\n',
            encoding='ascii',
        )
        obs_src = obs_c_override if obs_c_override else (ROOT / 'src/platform/zr_c110/observation.c')
        st_src = sensor_c_override if sensor_c_override else (ROOT / 'src/platform/zr_c110/sensor_trace_native.c')
        fd_src = frame_c_override if frame_c_override else (ROOT / 'src/platform/zr_c110/frame_debug.c')
        sources = [
            driver,
            obs_src,
            fd_src,
            st_src,
            ROOT / 'src/platform/zr_c110/sensor_trace.c',
            ROOT / 'src/platform/zr_c110/event_trace_native.c',
            ROOT / 'src/platform/zr_c110/event_trace.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, src in enumerate(sources):
            obj = folder / f'o{idx}.o'
            subprocess.run(
                [clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                 '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                 '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                 '-ffunction-sections', '-fdata-sections',
                 '-DFX_FREESTANDING=1', '-DFX_C110_SENSOR_TRACE=1', '-DFX_C110_EVENT_TRACE=1',
                 '-I', str(folder), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-I', str(ROOT / 'src/platform/zr_c110'),
                 '-c', str(src), '-o', str(obj)],
                cwd=ROOT, check=True, timeout=60,
            )
            objs.append(str(obj))
        ld_script = folder / 'link.ld'
        ld_script.write_text(
            'SECTIONS {\n'
            '  . = 0x40000000;\n'
            '  .text : { *(.text*) }\n'
            '  .rodata : { *(.rodata*) }\n'
            '  .data : { *(.data*) }\n'
            '  .bss (NOLOAD) : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n'
            '}\n',
            encoding='ascii',
        )
        elf = folder / 'obs.elf'
        raw_bin = folder / 'obs.bin'
        subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
             '--undefined=run_all', *objs, '-o', str(elf)],
            cwd=ROOT, check=True, timeout=60,
        )
        subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
        syms = _nm_symbols(nm, elf)
        image = raw_bin.read_bytes()
        bss_end = syms['__bss_end']
        code_base = 0x40000000
        map_size = max(0x400000, ((bss_end - code_base) + 0xfff) & ~0xfff)
        stack_base = 0x60000000
        stop = 0x50000000
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, map_size)
        uc.mem_write(code_base, image)
        uc.mem_map(stack_base, 0x40000)
        uc.mem_map(stop, 0x1000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x3e000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
        uc.emu_start(syms['run_all'], stop, count=2000000)
        return int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))


class ZrObsUnicornTests(unittest.TestCase):
    def test_zr_observation_forwarding_and_out_cap_with_mutant(self) -> None:
        if not (_find_tool('clang') and _find_tool('ld.lld') and _find_tool('llvm-objcopy') and _find_tool('llvm-nm')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('AArch64 clang/lld toolchain missing')
            self.skipTest('AArch64 clang/lld toolchain missing')
        try:
            import unicorn  # noqa: F401
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('unicorn not installed')
            self.skipTest('unicorn not installed')

        # Fixed unmodified production files MUST pass all 5 sub-handler boundary suites.
        self.assertEqual(_build_and_run_unicorn(None), 0)

        # Positive control 1: reintroduce 5a492c8 *n=0 before forwarding -> MUST fail with error 12 (FX_OBS_ARM)!
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='zr-obs-mut-', dir=tmp_root) as tmp:
            mut = Path(tmp) / 'observation.c'
            src = (ROOT / 'src/platform/zr_c110/observation.c').read_text(encoding='utf-8')
            old_line = 'uint32_t out_cap=*n;FxC110Observation *s=fx_c110_menu_observation();'
            self.assertIn(old_line, src)
            mut.write_text(src.replace(old_line, 'uint32_t out_cap=*n;*n=0;FxC110Observation *s=fx_c110_menu_observation();', 1), encoding='utf-8')
            self.assertEqual(_build_and_run_unicorn(obs_c_override=mut), 12)

            # Positive control 2: drop out_cap<192u before sensor_trace_create() -> MUST fail with error 26!
            mut_st = Path(tmp) / 'sensor_trace_native.c'
            st_src = (ROOT / 'src/platform/zr_c110/sensor_trace_native.c').read_text(encoding='utf-8')
            st_old = 'if(bytes!=36u || out_cap<192u || '
            self.assertIn(st_old, st_src)
            mut_st.write_text(st_src.replace(st_old, 'if(bytes!=36u || ', 1), encoding='utf-8')
            self.assertEqual(_build_and_run_unicorn(sensor_c_override=mut_st), 26)

            # Positive control 3: drop pre-create op==1 source/geometry guard in fx_c110_frame_request() -> MUST fail with 53!
            mut_fd = Path(tmp) / 'frame_debug.c'
            fd_src = (ROOT / 'src/platform/zr_c110/frame_debug.c').read_text(encoding='utf-8')
            fd_head, fd_tail = fd_src.split('uint32_t fx_c110_frame_request(', 1)
            fd_old = 'if((source!=1u && source!=2u) || '
            self.assertIn(fd_old, fd_tail)
            mut_fd.write_text(fd_head + 'uint32_t fx_c110_frame_request(' + fd_tail.replace(fd_old, 'if(0 && ', 1), encoding='utf-8')
            self.assertEqual(_build_and_run_unicorn(frame_c_override=mut_fd), 53)


if __name__ == '__main__':
    unittest.main()
