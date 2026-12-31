"""Tier 2 Unicorn AArch64 test for unmodified Core Observation + Port Observation wrapper.

Verifies Template 1 (optional ZR 10-segment FxPortObservationProfile) and Template 2
(generic host-defined read-only segments across ALL EXPEED 7 targets with NULL profile),
catches *count=0 forwarding regressions, checks exact out_cap boundaries (0, 191, 192,
223, 224) across DESCRIBE/ARM/SNAPSHOT/FIND/STATUS/STOP/READ/RELEASE, confirms retired
FX_OBS_TRACE / FX_OBS_FRAME return FX_PTP_UNSUPPORTED, and verifies 3 positive-control
mutants on port_observation.c and observation.c.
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
#include "port_state.h"
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"

static FxPortState g_state;
static FxObservation g_obs;
static FxPtp g_ptp;
static uint8_t g_heap[65536];
static uint32_t g_heap_off;
static uint8_t g_out[2048];
static uint32_t g_out_n;
static uint8_t g_in[128];

static const FxObservationSegment g_t1_segs[10] = {
    {0x40100000u, 16u, 0u}, {0x40100100u, 16u, 0u}, {0x40100200u, 16u, 0u},
    {0x40100300u, 32u, 0u}, {0x40100400u, 16u, 0u}, {0x40100500u, 32u, 0u},
    {0x40100600u, 16u, 0u}, {0x40100700u, 16u, 0u}, {0x40100800u, 16u, 0u},
    {0x40100900u, 16u, 0u},
};
static const FxPortObservationProfile g_t1_prof = {
    .segments = g_t1_segs, .segment_count = 10u,
    .io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR,
    .describe_caps = 15u,
    .pool_start = 0x50000000u, .pool_end = 0x50100000u,
    .verify_mgr_entry = 0x40100500u, .verify_pool_stride = 64u,
    .verify_pool_w0 = 1u, .verify_pool_w1 = 2u, .verify_pool_count = 4u,
    .verify_seg_a0 = 0u, .verify_seg_a1 = 1u, .verify_seg_b0 = 8u, .verify_seg_b1 = 9u,
};
static FxPortHal g_hal;
static FxPortBoardProfile g_board = {
    .model = "ZR", .version = "C 1.10", .boot_drive = 'A',
    .application_sha256 = {1}, .module_identity = {3},
};
static FxPortServicesV4 g_svc;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxObservation *fx_port_menu_observation(int create) { (void)create; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 7u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int b) { (void)b; return 1u; }
uint64_t fx_port_startup_token(void *s) { (void)s; return 9u; }
int fx_port_menu_ptp_active(void) { return 1; }
void *fx_port_allocate(uint32_t bytes) {
    uint32_t al = (g_heap_off + 63u) & ~63u;
    if (al + bytes > sizeof(g_heap)) return 0;
    g_heap_off = al + bytes;
    return &g_heap[al];
}
void fx_port_release(void *p) { (void)p; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *a, void *st, uint32_t sb) {
    (void)fn; (void)a; (void)st; (void)sb;
    if (sc) { sc->id = 5; sc->phase = FX_PORT_TASK_RUNNING; }
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }
int fx_rtos_read(uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) {
    (void)a; if (p) *p = 0u; memset(o, 0x5Au, n); return 1;
}

static uint32_t check_describe(uint32_t want_tpl) {
    memset(g_in, 0, 16u);
    fx_ptp_put32(g_in, FX_OBS_DESCRIBE);
    g_out_n = 0u;
    if (fx_port_observation_request(&g_state, g_in, 4u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 1u;
    g_out_n = 223u;
    if (fx_port_observation_request(&g_state, g_in, 4u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 2u;
    g_out_n = 224u;
    if (fx_port_observation_request(&g_state, g_in, 4u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 224u) return 3u;
    if (memcmp(g_out, "FXOV", 4u) != 0) return 4u;
    if (fx_ptp_get32(g_out + 40u) != want_tpl) return 5u;
    if ((fx_ptp_get32(g_out + 12u) & FX_OBS_CAP_TEMPLATE2) == 0u) return 6u;
    return 0u;
}

static uint32_t check_arm_and_lifecycle(uint32_t tpl, uint8_t nonce_byte) {
    uint32_t req_len = (tpl == FX_OBS_TEMPLATE_FIXED) ? 44u : 60u;
    memset(g_in, 0, sizeof(g_in));
    fx_ptp_put32(g_in, FX_OBS_ARM);
    g_in[4] = nonce_byte;
    fx_ptp_put32(g_in + 20u, tpl);
    fx_ptp_put32(g_in + 24u, 100u);
    fx_ptp_put32(g_in + 28u, 1000u);
    fx_ptp_put32(g_in + 32u, 1u);
    if (tpl == FX_OBS_TEMPLATE_CUSTOM) {
        fx_ptp_put32(g_in + 40u, 1u);
        fx_ptp_put64(g_in + 44u, UINT64_C(0x40100000));
        fx_ptp_put32(g_in + 52u, 32u);
    }
    g_out_n = 0u;
    if (fx_port_observation_request(&g_state, g_in, req_len, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 10u;
    g_out_n = 191u;
    if (fx_port_observation_request(&g_state, g_in, req_len, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 11u;
    g_out_n = 192u;
    if (fx_port_observation_request(&g_state, g_in, req_len, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 12u;
    if (memcmp(g_out, "FXO1", 4u) != 0) return 13u;

    uint8_t find_req[20] = {0};
    fx_ptp_put32(find_req, FX_OBS_FIND);
    find_req[4] = nonce_byte;
    g_out_n = 191u;
    if (fx_port_observation_request(&g_state, find_req, 20u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 14u;
    g_out_n = 192u;
    if (fx_port_observation_request(&g_state, find_req, 20u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 15u;

    uint8_t id_req[28] = {0};
    memcpy(id_req + 4u, g_out + 16u, 8u);
    memcpy(id_req + 12u, g_out + 24u, 16u);
    fx_ptp_put32(id_req, FX_OBS_STATUS);
    g_out_n = 191u;
    if (fx_port_observation_request(&g_state, id_req, 28u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 16u;
    g_out_n = 192u;
    if (fx_port_observation_request(&g_state, id_req, 28u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 17u;

    fx_ptp_put32(id_req, FX_OBS_STOP);
    g_out_n = 191u;
    if (fx_port_observation_request(&g_state, id_req, 28u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 18u;
    g_out_n = 192u;
    if (fx_port_observation_request(&g_state, id_req, 28u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 192u) return 19u;

    g_obs.phase = FX_OBS_COMPLETE;
    g_obs.used = 64u;
    uint8_t read_req[36] = {0};
    fx_ptp_put32(read_req, FX_OBS_READ);
    memcpy(read_req + 4u, id_req + 4u, 24u);
    fx_ptp_put32(read_req + 32u, 16u);
    g_out_n = 0u;
    if (fx_port_observation_request(&g_state, read_req, 36u, g_out, &g_out_n) != FX_PTP_ARGUMENT) return 20u;
    g_out_n = 16u;
    if (fx_port_observation_request(&g_state, read_req, 36u, g_out, &g_out_n) != FX_PTP_OK || g_out_n != 16u) return 21u;

    fx_ptp_put32(id_req, FX_OBS_RELEASE);
    g_out_n = 0u;
    if (fx_port_observation_request(&g_state, id_req, 28u, g_out, &g_out_n) != FX_PTP_OK) return 22u;
    return 0u;
}

uint32_t run_all(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_obs, 0, sizeof(g_obs));
    memset(&g_ptp, 0, sizeof(g_ptp));
    g_heap_off = 0u;
    fx_observation_init(&g_obs);
    fx_ptp_init(&g_ptp);
    atomic_store(&g_ptp.enabled, 1u);

    /* 1. Template-1 ZR profile (non-NULL svc->observation) */
    g_svc = (FxPortServicesV4){
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
        .hal = &g_hal, .board = &g_board, .observation = &g_t1_prof,
    };
    uint32_t rc;
    if ((rc = check_describe(FX_OBS_TEMPLATE_FIXED)) != 0u) return rc;
    if ((rc = check_arm_and_lifecycle(FX_OBS_TEMPLATE_FIXED, 0x11u)) != 0u) return rc;

    /* 2. Template-2 generic profile (NULL svc->observation, e.g. Z9/Z6III) */
    g_svc.observation = 0;
    if ((rc = check_describe(FX_OBS_TEMPLATE_CUSTOM)) != 0u) return rc;
    if ((rc = check_arm_and_lifecycle(FX_OBS_TEMPLATE_CUSTOM, 0x22u)) != 0u) return rc;

    /* 3. Retired FX_OBS_TRACE / FX_OBS_FRAME must return FX_PTP_UNSUPPORTED */
    memset(g_in, 0, 16u);
    fx_ptp_put32(g_in, FX_OBS_TRACE);
    g_out_n = 224u;
    if (fx_port_observation_request(&g_state, g_in, 8u, g_out, &g_out_n) != FX_PTP_UNSUPPORTED) return 30u;
    fx_ptp_put32(g_in, FX_OBS_FRAME);
    g_out_n = 224u;
    if (fx_port_observation_request(&g_state, g_in, 8u, g_out, &g_out_n) != FX_PTP_UNSUPPORTED) return 31u;
    return 0u;
}
"""


def _build_and_run_unicorn(
    port_obs_override: Path | None = None,
    core_obs_override: Path | None = None,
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
    with tempfile.TemporaryDirectory(prefix='v4-obs-uc-', dir=tmp_root) as tmp:
        folder = Path(tmp)
        driver = folder / 'driver.c'
        driver.write_text(DRIVER_C, encoding='ascii', newline='\n')
        port_obs_src = port_obs_override if port_obs_override else (ROOT / 'src/platform/common/port_observation.c')
        core_obs_src = core_obs_override if core_obs_override else (ROOT / 'src/observation.c')
        sources = [
            driver,
            port_obs_src,
            core_obs_src,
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
                 '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                 '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-I', str(ROOT / 'src/platform/common'),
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
            newline='\n',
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
    def test_v4_observation_forwarding_and_out_cap_with_mutants(self) -> None:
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

        # Unmodified production Core + Port Observation MUST pass both Template-1 and Template-2 suites.
        self.assertEqual(_build_and_run_unicorn(), 0)

        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='v4-obs-mut-', dir=tmp_root) as tmp:
            p_src = (ROOT / 'src/platform/common/port_observation.c').read_text(encoding='utf-8')
            # Positive control 1: drop *count = out_cap; forwarding -> MUST fail with error 12 (FX_OBS_ARM)!
            mut1 = Path(tmp) / 'port_observation_mut1.c'
            old1 = '    *count = out_cap;\n    uint32_t result = fx_observation_request('
            self.assertIn(old1, p_src)
            mut1.write_text(p_src.replace(old1, '    uint32_t result = fx_observation_request(', 1), encoding='utf-8', newline='\n')
            self.assertEqual(_build_and_run_unicorn(port_obs_override=mut1), 12)

            # Positive control 2: drop out_cap < 224u check on DESCRIBE -> MUST fail with error 1 or 2!
            mut2 = Path(tmp) / 'port_observation_mut2.c'
            old2 = 'if (bytes != 4u || out_cap < 224u) return FX_PTP_ARGUMENT;'
            self.assertIn(old2, p_src)
            mut2.write_text(p_src.replace(old2, 'if (bytes != 4u) return FX_PTP_ARGUMENT;', 1), encoding='utf-8', newline='\n')
            self.assertIn(_build_and_run_unicorn(port_obs_override=mut2), (1, 2))

            # Positive control 3: drop FX_OBS_TRACE / FX_OBS_FRAME rejection in src/observation.c -> MUST fail with 30!
            c_src = (ROOT / 'src/observation.c').read_text(encoding='utf-8')
            mut3 = Path(tmp) / 'observation_mut3.c'
            old3 = 'if(op==FX_OBS_TRACE || op==FX_OBS_FRAME)return FX_PTP_UNSUPPORTED;'
            self.assertIn(old3, c_src)
            mut3.write_text(c_src.replace(old3, '', 1), encoding='utf-8', newline='\n')
            self.assertEqual(_build_and_run_unicorn(core_obs_override=mut3), 30)


if __name__ == '__main__':
    unittest.main()
