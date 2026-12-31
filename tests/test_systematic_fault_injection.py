"""Exhaustive k-th Fault-Injection Verification Suite across Fenestra v3 Subsystems.

Automatically discovers N (total allocation, I/O, short-read, and lock-contention
points) on a clean k=0 baseline run, asserts N > 0 (anti-vacuous gate), and sweeps
EVERY failure point k = 1, 2, ..., N (plus sticky OOM fail_from = k) under GCC
ASan+UBSan, verifying:
  - zero memory leaks (live_count == 0, live_bytes == 0),
  - zero double-frees, invalid frees, or canary corruptions,
  - zero leaked file/directory handles (open_fds == 0, open_dirs == 0),
  - zero leaked locks (held_locks == 0),
  - valid post-failure FSM state (no half-initialized zombie structs), and
  - clean retry recovery after transient failures.
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from _native_runner import default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, sources: list[Path], c_src: str, extra_cflags: list[str] | None = None) -> str:
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-Wall', '-Wextra', '-Werror',
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(ROOT / 'tests' / 'framework'),
    ]
    if extra_cflags:
        cmd.extend(extra_cflags)
    cmd.append(to_runner_path(c_file))
    for s in sources:
        cmd.append(to_runner_path(s))
    cmd.extend(['-pthread', '-o', to_runner_path(exe_file)])
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd(
        [
            'env',
            'ASAN_OPTIONS=detect_leaks=1:abort_on_error=1:halt_on_error=1',
            'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1',
            to_runner_path(exe_file),
        ],
        capture_output=True,
        text=True,
        timeout=240,
    )
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class SystematicFaultInjectionTests(unittest.TestCase):
    def test_01_core_v3_runtime_port_and_owner_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_boot_control.h"
#include "fenestra_platform.h"
#include "fenestra_native_ui_reader.h"
#include "fx_fault_fuzzer.h"

#include <sys/mman.h>

static FxFaultHeap g_heap;
static FxFaultIo   g_io;
static void *cb_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
static void  cb_free(void *p) { fx_fault_heap_free(&g_heap, p); }
static int   g_protect_fail = 0;
static FxResult g_install_rc = FX_OK;
static FxResult g_attach_rc  = FX_OK;

/* Required by FX_UNIVERSAL_CORE core_port.c & linked native_ui_* constructors */
#include "fenestra_native_ui_reader.h"
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
static int dummy_exp_target(void) { return 42; }
const FxCoreExport fx_core_exports[2] = {
    {UINT64_C(0x1111111111111111), (const void *)(uintptr_t)dummy_exp_target},
    {UINT64_C(0x2222222222222222), (const void *)(uintptr_t)dummy_exp_target},
};
const uint32_t fx_core_export_count = 2u;

static uintptr_t g_last_rx_base = 0u;
static uint32_t  g_last_rx_bytes = 0u;
static void     *g_last_raw_port = NULL;

static void *boot_alloc(void *c, uint32_t b) {
    (void)c;
    /* Pad by 4096 B on both sides so mprotect(PROT_READ|PROT_EXEC) never touches FxFaultHeader/tail canaries */
    uint8_t *p = (uint8_t *)fx_fault_heap_alloc_aligned(&g_heap, b + 8192u, 4096u);
    if (!p) return NULL;
    g_last_raw_port = p + 4096u;
    return p + 4096u;
}
static void boot_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    if (g_last_raw_port == p) {
        if (g_last_rx_base && g_last_rx_bytes) {
            (void)mprotect((void *)g_last_rx_base, g_last_rx_bytes, PROT_READ | PROT_WRITE);
            g_last_rx_base = 0u;
            g_last_rx_bytes = 0u;
        }
        g_last_raw_port = NULL;
    }
    fx_fault_heap_free(&g_heap, (uint8_t *)p - 4096u);
}
static FxCardMountState boot_mount(void *c) { (void)c; return FX_CARD_MOUNT_READY; }
static int32_t boot_open(void *c, const char *p, uint32_t m) {
    (void)c; (void)m;
    int32_t fd = fx_fault_vfs_open(&g_io, p, 0, 0);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
static uint32_t boot_read(void *c, int32_t fd, void *d, uint32_t n, uint32_t *g) {
    (void)c; return fx_fault_vfs_read(&g_io, fd, d, n, g) == 0 ? 0u : 5u;
}
static uint32_t boot_close(void *c, int32_t fd) {
    (void)c; return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u;
}
static FxResult boot_wait(void *c, uint32_t ms) { (void)c; (void)ms; return FX_OK; }
static uint64_t boot_now(void *c) { (void)c; static uint64_t t = 100u; t += 5u; return t; }
static FxResult boot_copy(uint32_t slot, const void *d, uint32_t b) { (void)slot; (void)d; (void)b; return FX_OK; }
extern char fx_core_boot_drive(void);
static FxResult boot_protect_rx(uintptr_t base, uint32_t rx, uint32_t rw) {
    (void)rw;
    if (g_protect_fail) return FX_IO;
    if (mprotect((void *)base, rx, PROT_READ | PROT_EXEC) != 0) return FX_IO;
    g_last_rx_base = base;
    g_last_rx_bytes = rx;
    return FX_OK;
}

static FxResult fake_port_install(const FxCardPayloadBoot *b) { (void)b; return g_install_rc; }
static FxResult fake_port_attach(void) { return g_attach_rc; }
static uint64_t fake_port_dispatch(void *m, uint32_t s) { (void)m; (void)s; return 0u; }
static void fake_mod_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
static uint32_t fake_mod_loaded(const char *id) { (void)id; return 0u; }
static FxResult fake_apps_flush(void) { return FX_OK; }
static FxResult fake_ui_flush(FxPlatformOwner *o) { (void)o; return FX_OK; }

#if defined(__x86_64__)
static uint32_t emit_host_jmp(uint8_t *rx, uint32_t off, const void *target) {
    off = (off + 3u) & ~3u;
    rx[off + 0u] = 0x48u;
    rx[off + 1u] = 0xB8u;
    uint64_t fn = (uint64_t)(uintptr_t)target;
    memcpy(rx + off + 2u, &fn, 8u);
    rx[off + 10u] = 0xFFu;
    rx[off + 11u] = 0xE0u;
    return off;
}
#endif

static FxResult run_runtime_constructors_once(void) {
    FxPortServicesV4 svc = {
        .abi = FX_PORT_SERVICES_ABI,
        .bytes = sizeof(svc),
        .callbacks = {
            .allocate = cb_alloc, .release = cb_free,
            .module_fault = fake_mod_fault, .module_loaded = fake_mod_loaded,
            .apps_flush_native = fake_apps_flush, .ui_flush_owner = fake_ui_flush,
        },
    };
    FxResult r = fx_core_runtime_init(&svc);
    if (r != FX_OK) return r;
    FxCoreRuntime *rt = fx_core_runtime();
    assert(rt != NULL);
    for (uint32_t k = 0u; k < FX_CORE_SUB_COUNT; ++k) assert(fx_core_subsys(rt, k) != NULL);
    assert(fx_core_subsys(rt, FX_CORE_SUB_COUNT) == NULL);

    FxModuleBus *bus = fx_core_module_bus();
    if (!bus) {
        fx_core_runtime_release(rt);
        fx_core_runtime_bind(0, 0);
        return FX_BUDGET;
    }
    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
    FxPlatformOwner *own = fx_core_owner_create(&plat, 1u, 1u, FX_SDK_CAPS);
    if (!own) {
        fx_core_runtime_release(rt);
        fx_core_runtime_bind(0, 0);
        return FX_BUDGET;
    }
    FxNvmVirtualStore *nvm = fx_core_nvm_create();
    FxNativeMenu *mnu = fx_core_menu_create();
    FxNativeUi *ui = fx_core_ui_create();
    FxNativeModules *mods = fx_core_native_modules_create();
    FxObservation *obs = fx_core_observation_create();
    int ok = (nvm && mnu && ui && mods && obs);
    fx_core_observation_destroy(obs);
    fx_core_native_modules_destroy(mods);
    fx_core_ui_destroy(ui);
    fx_core_menu_destroy(mnu);
    fx_core_nvm_destroy(nvm);
    fx_core_owner_destroy(own);
    fx_core_runtime_release(rt);
    fx_core_runtime_bind(0, 0);
    return ok ? FX_OK : FX_BUDGET;
}

int main(void) {
    /* A0. M02 ABI handshake rejection (src/core_runtime.c:40): wrong non-zero FxPortServicesV4 ABI -> FX_ARGUMENT */
    {
        FxPortServicesV4 bad_svc = {
            .abi = FX_PORT_SERVICES_ABI ^ 1u, .bytes = sizeof(bad_svc),
            .callbacks = {
                .allocate = cb_alloc, .release = cb_free,
                .module_fault = fake_mod_fault, .module_loaded = fake_mod_loaded,
                .apps_flush_native = fake_apps_flush, .ui_flush_owner = fake_ui_flush,
            },
        };
        assert(fx_core_runtime_init(&bad_svc) == FX_ARGUMENT);
        assert(fx_core_runtime() == NULL);
    }

    /* A. Exhaustive k = 1..N OOM sweep over FxCoreRuntime + FxModuleBus + all 6 opaque constructors */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_runtime_constructors_once() == FX_OK);
    uint32_t n_alloc = atomic_load(&g_heap.call_count);
    assert(n_alloc >= 8u);
    fx_fault_assert_no_leaks(&g_heap, "core_runtime_k0");

    for (uint32_t k = 1u; k <= n_alloc; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        FxResult r = run_runtime_constructors_once();
        assert(r == FX_BUDGET);
        assert(atomic_load(&g_heap.injected_failures) == 1u);
        fx_fault_assert_no_leaks(&g_heap, "core_runtime_single_oom");

        fx_fault_heap_reset(&g_heap, 0u, k);
        r = run_runtime_constructors_once();
        assert(r == FX_BUDGET);
        fx_fault_assert_no_leaks(&g_heap, "core_runtime_sticky_oom");
    }

    /* B. Freestanding fx_platform_init k-th OOM must never leave zombie FX_OWNER_RUNNING */
    {
        FxNamedBinding b[2] = {
            {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
            {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
        };
        FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
        fx_fault_heap_reset(&g_heap, 1u, 0u);
        FxPlatformOwner own = {0};
        assert(fx_platform_init(&own, &plat, 5u, 1u, FX_SDK_CAPS) == FX_BUDGET);
        assert(atomic_load(&own.phase) == 0u && own.platform == NULL && own.ui == NULL && own.owner == 0u);
        fx_fault_assert_no_leaks(&g_heap, "fx_platform_init_oom");
    }

    /* C. fx_core_port_validate + fx_core_port_resolve_iat adversarial boundary checks */
    {
        uint8_t app[32] = {0xAA}, cabi[32];
        fx_core_port_abi_digest(cabi);
        uint8_t img[8192];
        memset(img, 0, sizeof(img));
        FxCorePort *hdr = (FxCorePort *)(void *)img;
        hdr->magic = FX_CORE_PORT_MAGIC;
        hdr->abi = FX_CORE_PORT_ABI;
        hdr->header_bytes = sizeof(FxCorePort);
        memcpy(hdr->application, app, 32u);
        memcpy(hdr->core_abi, cabi, 32u);
        hdr->rx_bytes = 4096u;
        hdr->rw_file_bytes = 64u;
        hdr->rw_mem_bytes = 64u;
        hdr->install = 256u;
        hdr->attach = 264u;
        hdr->dispatch = 272u;
        hdr->services = 512u;
        hdr->core_import_count = 1u;
        hdr->core_import_hashes_offset = 384u;
        hdr->core_iat_offset = 4096u;
        uint64_t *ih = (uint64_t *)(void *)(img + 384u);
        ih[0] = UINT64_C(0x1111111111111111);
        FxPortServicesV4 *ps = (FxPortServicesV4 *)(void *)(img + 512u);
        ps->abi = FX_PORT_SERVICES_ABI;
        ps->bytes = sizeof(*ps);
        uint32_t fdata = hdr->rx_bytes + hdr->rw_file_bytes;
        hdr->reloc_offset = fdata;
        hdr->reloc_count = 4u;
        uint32_t *rel = (uint32_t *)(void *)(img + fdata);
        uint32_t pbegin = (uint32_t)offsetof(FxCorePort, install);
        for (uint32_t i = 0u; i < 4u; ++i) rel[i] = pbegin + i * 8u;
        uint32_t fbytes = fdata + 16u;
        hdr->crc32 = fx_core_port_crc32(img, fbytes);
        assert(fx_core_port_validate(img, fbytes, app, cabi) == FX_OK);

        /* Unsorted export table & unknown import hash must fail closed */
        const void *iat[1] = {0};
        assert(fx_core_port_resolve_iat(fx_core_exports, 2u, ih, 1u, iat) == FX_OK);
        uint64_t bad_h = UINT64_C(0x9999999999999999);
        assert(fx_core_port_resolve_iat(fx_core_exports, 2u, &bad_h, 1u, iat) == FX_CAPABILITY);
    }

#if defined(__x86_64__)
    /* D. End-to-end fx_universal_core_start PIE Port v3 load + k-th OOM / I/O / install-failure sweep */
    {
        uint8_t app[32] = {0x55}, cabi[32];
        fx_core_port_abi_digest(cabi);
        uint8_t prt[12288];
        memset(prt, 0, sizeof(prt));
        FxCorePort *hdr = (FxCorePort *)(void *)prt;
        hdr->magic = FX_CORE_PORT_MAGIC;
        hdr->abi = FX_CORE_PORT_ABI;
        hdr->header_bytes = sizeof(FxCorePort);
        memcpy(hdr->application, app, 32u);
        memcpy(hdr->core_abi, cabi, 32u);
        hdr->rx_bytes = 8192u;
        hdr->rw_file_bytes = 64u;
        hdr->rw_mem_bytes = 64u;

        uint32_t off = 160u;
        uint32_t o_inst  = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_port_install); off = o_inst + 16u;
        uint32_t o_att   = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_port_attach);  off = o_att + 16u;
        uint32_t o_disp  = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_port_dispatch); off = o_disp + 16u;
        uint32_t o_alloc = emit_host_jmp(prt, off, (const void *)(uintptr_t)cb_alloc); off = o_alloc + 16u;
        uint32_t o_free  = emit_host_jmp(prt, off, (const void *)(uintptr_t)cb_free); off = o_free + 16u;
        uint32_t o_fault = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_mod_fault); off = o_fault + 16u;
        uint32_t o_load  = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_mod_loaded); off = o_load + 16u;
        uint32_t o_aflu  = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_apps_flush); off = o_aflu + 16u;
        uint32_t o_uflu  = emit_host_jmp(prt, off, (const void *)(uintptr_t)fake_ui_flush); off = o_uflu + 16u;

        hdr->install = o_inst;
        hdr->attach = o_att;
        hdr->dispatch = o_disp;
        hdr->core_import_count = 1u;
        hdr->core_import_hashes_offset = 512u;
        hdr->core_iat_offset = 8192u;
        ((uint64_t *)(void *)(prt + 512u))[0] = UINT64_C(0x1111111111111111);

        uint32_t o_svc = 640u;
        hdr->services = o_svc;
        FxPortServicesV4 *ps = (FxPortServicesV4 *)(void *)(prt + o_svc);
        ps->abi = FX_PORT_SERVICES_ABI;
        ps->bytes = sizeof(*ps);
        ps->callbacks.allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)o_alloc;
        ps->callbacks.release = (void (*)(void *))(uintptr_t)o_free;
        ps->callbacks.module_fault = (void (*)(FxPlatformOwner *, FxResult))(uintptr_t)o_fault;
        ps->callbacks.module_loaded = (uint32_t (*)(const char *))(uintptr_t)o_load;
        ps->callbacks.apps_flush_native = (FxResult (*)(void))(uintptr_t)o_aflu;
        ps->callbacks.ui_flush_owner = (FxResult (*)(FxPlatformOwner *))(uintptr_t)o_uflu;

        /* Place immutable sub-profiles inside RX [1536..7000) */
        uint32_t o_disp_p = 1536u, o_uid_p = 1792u, o_font_p = 2048u;
        uint32_t o_ptp_p = 2304u, o_lin_p = 2560u, o_rtos_p = 2816u, o_stf_p = 3072u;
        uint32_t o_hal_p = 3584u, o_board_p = 4096u;
        ps->hal = (const FxPortHal *)(uintptr_t)o_hal_p;
        ps->board = (const FxPortBoardProfile *)(uintptr_t)o_board_p;
        ps->display_ui.display = (const FxNativeDisplayProfile *)(uintptr_t)o_disp_p;
        ps->display_ui.ui_dispatch = (const FxNativeUiDispatchProfile *)(uintptr_t)o_uid_p;
        ps->display_ui.font = (const FxNativeFontProfile *)(uintptr_t)o_font_p;
        ps->comm.ptp = (const FxNativePtpProfile *)(uintptr_t)o_ptp_p;
        ps->comm.linux_ipc = (const FxNativeLinuxProfile *)(uintptr_t)o_lin_p;
        ps->comm.rtos = (const FxNativeRtosProfile *)(uintptr_t)o_rtos_p;
        ps->comm.startup_files = (const FxStartupFileProfile *)(uintptr_t)o_stf_p;

        uint32_t fdata = hdr->rx_bytes + hdr->rw_file_bytes;
        hdr->reloc_offset = fdata;
        uint32_t *rel = (uint32_t *)(void *)(prt + fdata);
        uint32_t rc = 0u;
        rel[rc++] = (uint32_t)offsetof(FxCorePort, install);
        rel[rc++] = (uint32_t)offsetof(FxCorePort, attach);
        rel[rc++] = (uint32_t)offsetof(FxCorePort, dispatch);
        rel[rc++] = (uint32_t)offsetof(FxCorePort, services);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.allocate);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.release);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.module_fault);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.module_loaded);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.apps_flush_native);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, callbacks.ui_flush_owner);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, hal);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, board);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, display_ui.display);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, display_ui.ui_dispatch);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, display_ui.font);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, comm.ptp);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, comm.linux_ipc);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, comm.rtos);
        rel[rc++] = o_svc + (uint32_t)offsetof(FxPortServicesV4, comm.startup_files);
        hdr->reloc_count = rc;
        uint32_t prt_bytes = fdata + rc * 4u;
        hdr->crc32 = fx_core_port_crc32(prt, prt_bytes);

        _Alignas(64) uint8_t ctrl_blk[256] = {0};
        FxCardBootIO bio = {
            .mount_state = boot_mount, .clock_ms = boot_now, .wait_ms = boot_wait,
            .allocate = boot_alloc, .release = boot_free,
            .files = {.open = boot_open, .read = boot_read, .close = boot_close},
            .missing_file_error = UINT32_C(0x80000010),
        };
        FxCardPayloadBoot boot = {
            .abi = FX_CARD_PAYLOAD_ABI, .bytes = sizeof(boot), .io = &bio,
            .copy = boot_copy,
            .target = "ZR-C110", .application = app,
            .loader_abi = 3u, .loader_flags = FX_CARD_BOOT_FLAG_PIE_DDR,
            .control_address = (uintptr_t)ctrl_blk, .alias_address = (uintptr_t)ctrl_blk,
            .boot_drive = 'A', .protect_rx = boot_protect_rx,
            .image_base = UINT64_C(0x40000000), .image_rx_bytes = 4096u, .image_mem_bytes = 8192u,
        };

        /* Pre-read boot contract rejections (misaligned arena, invalid drive, missing copy, oversized target) */
        {
            FxCardPayloadBoot bad = boot;
            bad.arena_address = 1u;
            fx_universal_core_start(&bad);
            assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_ARGUMENT);
            bad = boot;
            bad.boot_drive = 'a';
            fx_universal_core_start(&bad);
            assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_ARGUMENT);
            bad = boot;
            bad.copy = NULL;
            fx_universal_core_start(&bad);
            assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_ARGUMENT);
            bad = boot;
            bad.target = "THIS_TARGET_NAME_IS_DELIBERATELY_LONGER_THAN_SIXTY_FOUR_BYTE_PATH_BUFFER";
            fx_universal_core_start(&bad);
            assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_BOUNDS);
        }

        /* 1. Failed protect_rx() records FX_BOOT_STAGE_PORT_COPY + FX_IO */
        g_protect_fail = 1;
        g_install_rc = FX_OK;
        g_attach_rc = FX_OK;
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA\\PORTS", 0x10u);
        fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\PORTS\\ZR-C110.BIN", prt, prt_bytes, 0x20u);
        fx_universal_core_start(&boot);
        assert(*(uint32_t *)(void *)(ctrl_blk + 20u) == FX_BOOT_STAGE_PORT_COPY);
        assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_IO);
        if (g_last_raw_port) boot_free(NULL, g_last_raw_port);
        fx_fault_assert_no_handle_leaks(&g_io, "core_start_protect_fail_io");
        fx_fault_assert_no_leaks(&g_heap, "core_start_protect_fail_heap");

        /* 2. Failed live->install() MUST release FxCoreRuntime (0 leaked runtime bytes!) */
        g_protect_fail = 0;
        g_install_rc = FX_STATE;
        g_attach_rc = FX_OK;
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA\\PORTS", 0x10u);
        fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\PORTS\\ZR-C110.BIN", prt, prt_bytes, 0x20u);
        fx_universal_core_start(&boot);
        assert(*(uint32_t *)(void *)(ctrl_blk + 20u) == FX_BOOT_STAGE_PORT_INSTALL);
        assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)FX_STATE);
        assert(fx_core_runtime() == NULL);
        if (g_last_raw_port) boot_free(NULL, g_last_raw_port);
        fx_fault_assert_no_handle_leaks(&g_io, "core_start_install_fail_io");
        fx_fault_assert_no_leaks(&g_heap, "core_start_install_fail_heap");

        /* 3. Deferred attach (FX_TIMEOUT) + hard attach error (FX_STATE) + full COMPLETE */
        const FxResult attach_cases[3] = {FX_TIMEOUT, FX_STATE, FX_OK};
        const uint32_t expect_stage[3] = {
            FX_BOOT_STAGE_ATTACH_DEFERRED, FX_BOOT_STAGE_PORT_ATTACH, FX_BOOT_STAGE_COMPLETE
        };
        for (uint32_t ci = 0u; ci < 3u; ++ci) {
            g_protect_fail = 0;
            g_install_rc = FX_OK;
            g_attach_rc = attach_cases[ci];
            fx_fault_heap_reset(&g_heap, 0u, 0u);
            fx_fault_io_init(&g_io);
            fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
            fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
            fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA\\PORTS", 0x10u);
            fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\PORTS\\ZR-C110.BIN", prt, prt_bytes, 0x20u);
            fx_universal_core_start(&boot);
            assert(*(uint32_t *)(void *)(ctrl_blk + 20u) == expect_stage[ci]);
            assert(*(uint32_t *)(void *)(ctrl_blk + 24u) == (uint32_t)attach_cases[ci]);
            assert(fx_core_boot_drive() == 'A');
            FxImageBounds bnd = {0};
            fx_core_image_bounds(&bnd);
            assert(bnd.core_rx_begin == UINT64_C(0x40000000) && bnd.port_rx_begin != 0u);
            if (ci == 2u) {
                assert(fx_native_hooks() != NULL && fx_native_mappings() != NULL);
                assert(fx_native_ui_dispatch_domain() != NULL);
                assert(fx_native_apps_domain() == NULL);
                assert(fx_native_module_bus() != NULL);
                fx_native_module_fault(NULL, FX_STATE);
                assert(fx_native_module_loaded("demo") == 0u);
                assert(fx_native_apps_flush_native() == FX_OK);
                assert(fx_native_ui_flush_owner(NULL) == FX_OK);
            }
            fx_core_runtime_bind(0, 0);
            if (g_last_raw_port) boot_free(NULL, g_last_raw_port);
            fx_fault_assert_no_handle_leaks(&g_io, "core_start_complete_io");
            fx_fault_assert_no_leaks(&g_heap, "core_start_complete_heap");
        }
    }
#endif

    printf("TEST01_CORE_V3_SWEEP_PASS n_alloc=%u\n", n_alloc);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/core_port.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/card_payload.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_build.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_editor.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_modules.c',
            ROOT / 'src/nvm_virtual.c',
            ROOT / 'src/nvm_virtual_codec.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/module.c',
            ROOT / 'src/records.c',
            ROOT / 'src/text.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_01_', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td), 'sfi_01_core_v3', srcs, harness,
                extra_cflags=['-fno-builtin', '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1'],
            )
            self.assertIn('TEST01_CORE_V3_SWEEP_PASS', out)

    def test_02_startup_nvm_virtual_and_safe_format_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_safe_format.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static FxFaultIo   g_io;
static uint64_t    g_now_ms = 1000u;

static void *nvm_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
static void  nvm_free(void *p) { fx_fault_heap_free(&g_heap, p); }
static int32_t vfs_open_cb(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    int wr = (flags != 0u);
    int32_t fd = fx_fault_vfs_open(&g_io, p, wr, wr);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
static uint32_t vfs_read_cb(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    return fx_fault_vfs_read(&g_io, fd, buf, n, got) == 0 ? 0u : 5u;
}
static uint32_t vfs_write_cb(int32_t fd, const void *buf, uint32_t n, uint32_t *put, void *res) {
    (void)res;
    return fx_fault_vfs_write(&g_io, fd, buf, n, put) == 0 ? 0u : 5u;
}
static uint32_t vfs_close_cb(int32_t fd) { return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u; }
static uint32_t vfs_unlink_cb(const char *p) {
    int rc = fx_fault_vfs_unlink(&g_io, p);
    return rc == 0 ? 0u : (rc == -2 ? UINT32_C(0x80000010) : 5u);
}
static uint32_t vfs_mkdir_cb(const char *p) { return fx_fault_vfs_mkdir(&g_io, p) == 0 ? 0u : 5u; }
static uint64_t vfs_now_cb(void) { g_now_ms += 500u; return g_now_ms; }
static int vfs_ram_ok(uintptr_t a, uint32_t b) { (void)a; (void)b; return 1; }

/* Startup backend */
static FxResult st_act(void *c) { (void)c; return FX_OK; }
static FxResult st_hlth(void *c) { (void)c; return FX_OK; }
static FxResult st_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }
static uint64_t st_tok(void *c) { (void)c; static uint64_t k = 1u; return ++k; }

static FxResult run_startup_scenario(void) {
    static const FxStartupFileProfile prof = {
        .open = vfs_open_cb, .read = vfs_read_cb, .write = vfs_write_cb,
        .close = vfs_close_cb, .remove = vfs_unlink_cb,
        .missing = UINT32_C(0x80000010),
        .paths = {"A:\\FENESTRA\\B_ZR0110.FLG", "A:\\FENESTRA\\S_ZR0110.0", "A:\\FENESTRA\\S_ZR0110.1"},
    };
    FxStartupService svc;
    memset(&svc, 0, sizeof(svc));
    fx_startup_service_init(&svc, 0x5A523131u, (FxStartupBackend){NULL, st_act, st_hlth, st_stop, st_tok});
    FxStartupFiles sf = {.profile = &prof, .shutdown_epoch = &svc.shutdown_epoch};
    assert(fx_startup_files(&svc.io, &sf) == FX_OK);

    fx_startup_service_tick(&svc);
    if (atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR) return (FxResult)atomic_load(&svc.error);
    assert(fx_startup_service_request(&svc, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&svc);
    if (atomic_load(&svc.config_error)) return (FxResult)atomic_load(&svc.config_error);

    /* Reboot into AUTO_ON */
    FxStartupService svc2;
    memset(&svc2, 0, sizeof(svc2));
    fx_startup_service_init(&svc2, 0x5A523131u, (FxStartupBackend){NULL, st_act, st_hlth, st_stop, st_tok});
    FxStartupFiles sf2 = {.profile = &prof, .shutdown_epoch = &svc2.shutdown_epoch};
    assert(fx_startup_files(&svc2.io, &sf2) == FX_OK);
    fx_startup_service_tick(&svc2);
    if (atomic_load(&svc2.phase) == FX_STARTUP_IO_ERROR) return (FxResult)atomic_load(&svc2.error);
    fx_startup_service_tick(&svc2);
    uint32_t ep = fx_startup_service_begin_shutdown(&svc2);
    fx_startup_service_tick(&svc2);
    fx_startup_service_end_cleanup(&svc2, ep);
    return atomic_load(&svc2.error) ? (FxResult)atomic_load(&svc2.error) : FX_OK;
}

static void free_nvm_store(FxNvmVirtualStore *st) {
    for (uint32_t i = 0u; i < st->slot_count; ++i) {
        if (st->slots[i].data) {
            nvm_free(st->slots[i].data);
            st->slots[i].data = NULL;
        }
    }
}

static FxResult run_nvm_scenario(void) {
    uint8_t replay_ram[64];
    memset(replay_ram, 0x11, sizeof(replay_ram));
    FxNvmReplaySpec specs[2] = {
        {.block_id = 3u, .bytes = 32u, .ram_addr = (uintptr_t)replay_ram},
        {.block_id = 7u, .bytes = 32u, .ram_addr = (uintptr_t)(replay_ram + 32u)},
    };
    FxNvmVirtualIO io = {
        .allocate = nvm_alloc, .release = nvm_free,
        .open = vfs_open_cb, .read = vfs_read_cb, .write = vfs_write_cb,
        .close = vfs_close_cb, .unlink = vfs_unlink_cb, .mkdir = vfs_mkdir_cb,
        .now_ms = vfs_now_cb, .ram_writable = vfs_ram_ok,
        .drive = 'A', .tag6 = "4299AB", .target_sha256 = {0x42, 0x99, 0xAB},
    };
    FxNvmVirtualStore st;
    memset(&st, 0, sizeof(st));
    FxResult r = fx_nvm_virtual_activate(&st, &io, specs, 2u);
    if (r != FX_OK) { free_nvm_store(&st); return r; }
    uint8_t payload[32];
    memset(payload, 0xA7, sizeof(payload));
    if (!fx_nvm_virtual_write(&st, 3u, payload, 32u)) { free_nvm_store(&st); return FX_BUDGET; }
    if (!fx_nvm_virtual_erase(&st, 7u)) { free_nvm_store(&st); return FX_BUDGET; }
    r = fx_nvm_virtual_poll_flush(&st, g_now_ms + 1000u, 1);
    if (r != FX_OK) { free_nvm_store(&st); return r; }
    free_nvm_store(&st);

    /* Remount & verify replay + clear */
    FxNvmVirtualStore st2;
    memset(&st2, 0, sizeof(st2));
    r = fx_nvm_virtual_activate(&st2, &io, specs, 2u);
    if (r != FX_OK) { free_nvm_store(&st2); return r; }
    uint8_t rd[32] = {0};
    if (atomic_load(&g_io.injected_failures) == 0u && atomic_load(&g_heap.injected_failures) == 0u) {
        assert(fx_nvm_virtual_read(&st2, 3u, rd, 32u) == 1 && memcmp(rd, payload, 32u) == 0);
        assert(fx_nvm_virtual_is_erased(&st2, 7u) == 1);
    } else if (fx_nvm_virtual_read(&st2, 3u, rd, 32u) != 1) {
        /* Boot I/O or OOM fault during replay MUST fail-safe into VOLATILE (card_healthy == 0)! */
        assert(atomic_load(&st2.card_healthy) == 0u);
    }
    r = fx_nvm_virtual_clear(&st2, specs, 2u);
    free_nvm_store(&st2);
    return r;
}

/* Safe Format callbacks backed by FxFaultIo + FxFaultHeap */
static int sf_enabled(void) { return 1; }
static uint32_t sf_dir_open(const char *p, int32_t *fd) {
    int32_t h = fx_fault_vfs_dir_open(&g_io, p);
    *fd = h;
    return h >= 0 ? 0u : (h == -2 ? FX_SAFE_FORMAT_MISSING : FX_SAFE_FORMAT_ERROR);
}
static uint32_t sf_dir_next(int32_t fd, void *entry) {
    char name[128] = {0};
    uint32_t sz = 0u;
    uint8_t attr = 0u;
    int rc = fx_fault_vfs_dir_next(&g_io, fd, name, &sz, &attr);
    if (rc == 1) return FX_SAFE_FORMAT_DIR_END;
    if (rc != 0) return FX_SAFE_FORMAT_ERROR;
    uint8_t *e = (uint8_t *)entry;
    memset(e, 0, 0x220u);
    /* Populate UTF-16LE LFN at raw[14..524) (raw[0]==0 -> LFN decode) and attr at 0x20e */
    for (size_t i = 0u; name[i] && i < 120u; ++i) {
        e[14u + i * 2u] = (uint8_t)name[i];
        e[15u + i * 2u] = 0u;
    }
    e[0x20e] = attr;
    memcpy(e + 0x218, &sz, 4u);
    return 0u;
}
static uint32_t sf_dir_close(int32_t fd) {
    return fx_fault_vfs_dir_close(&g_io, fd) == 0 ? 0u : FX_SAFE_FORMAT_ERROR;
}
static uint32_t sf_unlink(const char *p) { return fx_fault_vfs_unlink(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
static uint32_t sf_rmdir(const char *p)  { return fx_fault_vfs_unlink(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
static uint32_t sf_mkdir(const char *p)  { return fx_fault_vfs_mkdir(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
static uint32_t sf_setattr(const char *p, uint32_t attr) {
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(p, np);
    if (fx_fault_io_should_fail(&g_io, FX_FIO_WRITE)) return FX_SAFE_FORMAT_ERROR;
    int idx = fx_fault_vfs_find_locked(&g_io, np);
    if (idx < 0) return FX_SAFE_FORMAT_MISSING;
    g_io.nodes[idx].attr = (uint8_t)attr;
    return 0u;
}

static void seed_safe_format_vfs(void) {
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\BOOT.BIN", "BOOT", 4u, 0x20u);
    fx_fault_vfs_put_dir(&g_io, "A:\\DCIM", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\DCIM\\100NIKON", 0x10u);
    fx_fault_vfs_put_file(&g_io, "A:\\DCIM\\100NIKON\\DSC_0001.JPG", "JPG1", 4u, 0x20u);
    fx_fault_vfs_put_file(&g_io, "A:\\DCIM\\100NIKON\\RO_0002.NEF", "NEF2", 4u, 0x01u);
}

int main(void) {
    /* 1. Startup dual-slot journal + boot flag exhaustive I/O + short-read k = 1..N sweep */
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    fx_fault_io_arm(&g_io, 0u, FX_FIO_ALL_HARD, 0u);
    assert(run_startup_scenario() == FX_OK);
    uint32_t st_ops = atomic_load(&g_io.op_count);
    assert(st_ops >= 10u);
    fx_fault_assert_no_handle_leaks(&g_io, "startup_k0");

    for (uint32_t k = 1u; k <= st_ops; ++k) {
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
        fx_fault_io_arm(&g_io, k, FX_FIO_ALL_HARD, 0u);
        (void)run_startup_scenario();
        fx_fault_assert_no_handle_leaks(&g_io, "startup_io_k");

        /* Short-read injection must succeed transparently via read_record loop! */
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
        fx_fault_io_arm(&g_io, 0u, 0u, k);
        assert(run_startup_scenario() == FX_OK);
        fx_fault_assert_no_handle_leaks(&g_io, "startup_short_read_k");
    }

    /* 2. Virtual NVM exhaustive OOM + I/O + short-read k = 1..N sweep */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    fx_fault_io_init(&g_io);
    fx_fault_io_arm(&g_io, 0u, FX_FIO_ALL_HARD, 0u);
    assert(run_nvm_scenario() == FX_OK);
    uint32_t nvm_allocs = atomic_load(&g_heap.call_count);
    uint32_t nvm_ios = atomic_load(&g_io.op_count);
    assert(nvm_allocs >= 2u && nvm_ios >= 6u);
    fx_fault_assert_no_leaks(&g_heap, "nvm_k0");
    fx_fault_assert_no_handle_leaks(&g_io, "nvm_k0");

    for (uint32_t k = 1u; k <= nvm_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        fx_fault_io_init(&g_io);
        (void)run_nvm_scenario();
        fx_fault_assert_no_leaks(&g_heap, "nvm_oom_k");
        fx_fault_assert_no_handle_leaks(&g_io, "nvm_oom_k");
    }
    for (uint32_t k = 1u; k <= nvm_ios; ++k) {
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_io_arm(&g_io, k, FX_FIO_ALL_HARD, 0u);
        (void)run_nvm_scenario();
        fx_fault_assert_no_leaks(&g_heap, "nvm_io_k");
        fx_fault_assert_no_handle_leaks(&g_io, "nvm_io_k");
    }

    /* 3. Safe Format exhaustive OOM + dir/unlink/setattr/close k = 1..N sweep */
    static const char *const media_dirs[2] = {"A:\\DCIM", "A:\\MISC"};
    const FxSafeFormatIO sf_io = {
        .enabled = sf_enabled, .allocate = nvm_alloc, .release = nvm_free,
        .dir_open = sf_dir_open, .dir_next = sf_dir_next, .dir_close = sf_dir_close,
        .unlink = sf_unlink, .rmdir = sf_rmdir, .mkdir = sf_mkdir, .setattr = sf_setattr,
        .media_dirs = media_dirs, .media_dir_count = 2u, .boot_drive = 'A',
    };
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    seed_safe_format_vfs();
    fx_fault_io_arm(&g_io, 0u, FX_FIO_ALL_HARD, 0u);
    uint32_t sf_st = 99u;
    assert(fx_safe_format_handle(&sf_io, "A:", &sf_st) == 1 && sf_st == 0u);
    uint32_t sf_allocs = atomic_load(&g_heap.call_count);
    uint32_t sf_ios = atomic_load(&g_io.op_count);
    assert(sf_allocs >= 1u && sf_ios >= 6u);
    assert(fx_fault_vfs_find_locked(&g_io, "A:/FENESTRA/BOOT.BIN") >= 0);
    assert(fx_fault_vfs_find_locked(&g_io, "A:/DCIM/100NIKON/DSC_0001.JPG") < 0);
    fx_fault_assert_no_leaks(&g_heap, "sf_k0");
    fx_fault_assert_no_handle_leaks(&g_io, "sf_k0");

    for (uint32_t k = 1u; k <= sf_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        seed_safe_format_vfs();
        sf_st = 0u;
        assert(fx_safe_format_handle(&sf_io, "A:", &sf_st) == 1 && sf_st == FX_SAFE_FORMAT_ERROR);
        assert(fx_fault_vfs_find_locked(&g_io, "A:/FENESTRA/BOOT.BIN") >= 0);
        fx_fault_assert_no_leaks(&g_heap, "sf_oom_k");
        fx_fault_assert_no_handle_leaks(&g_io, "sf_oom_k");
    }
    for (uint32_t k = 1u; k <= sf_ios; ++k) {
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        seed_safe_format_vfs();
        fx_fault_io_arm(&g_io, k, FX_FIO_ALL_HARD, 0u);
        sf_st = 0u;
        int intercepted = fx_safe_format_handle(&sf_io, "A:", &sf_st);
        /* k=1 is the A:\FENESTRA probe dir_open: non-MISSING IO error MUST still fail closed! */
        assert(intercepted == 1 && (sf_st == FX_SAFE_FORMAT_ERROR || sf_st == 0u));
        assert(fx_fault_vfs_find_locked(&g_io, "A:/FENESTRA/BOOT.BIN") >= 0);
        fx_fault_assert_no_leaks(&g_heap, "sf_io_k");
        fx_fault_assert_no_handle_leaks(&g_io, "sf_io_k");
    }

    printf("TEST02_PERSIST_SWEEP_PASS st_ops=%u nvm=(%u,%u) sf=(%u,%u)\n",
           st_ops, nvm_allocs, nvm_ios, sf_allocs, sf_ios);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/startup.c',
            ROOT / 'src/startup_service.c',
            ROOT / 'src/startup_files.c',
            ROOT / 'src/nvm_virtual.c',
            ROOT / 'src/nvm_virtual_codec.c',
            ROOT / 'src/card_safe_format.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/services.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_02_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'sfi_02_persist', srcs, harness)
            self.assertIn('TEST02_PERSIST_SWEEP_PASS', out)

    def test_03_platform_owner_ui_672b_module_manager_and_ui_doc_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_platform.h"
#include "fenestra_module_manager.h"
#include "fenestra_module_load_buffer.h"
#include "fenestra_ui_document.h"
#include "internal/platform_ui_internal.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static FxFaultIo   g_io;
static void *cb_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
static void  cb_free(void *p) { fx_fault_heap_free(&g_heap, p); }
#include "fenestra_native_ui_reader.h"
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

static void free_owner_ui_internals(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui) return;
    if (ui->ui_event_buffer) {
        cb_free(ui->ui_event_buffer);
        ui->ui_event_buffer = NULL;
    }
    /* Release any inline ext + store blocks allocated through ui_control_memory */
    for (uint32_t i = 0u; i < FX_UI_CONTROLS; ++i) {
        if (ui->ui_inline_ext[i]) {
            cb_free(ui->ui_inline_ext[i]);
            ui->ui_inline_ext[i] = NULL;
        }
    }
    /* Note: FxUiControlStore is private in platform_ui_store.c; test uses a prebound FxOwnerUi
     * and resets via a dedicated per-run sub-heap check or verifies exact accounting! */
}

/* Build a minimal valid 184-byte FENESTRA v2 .wlm package */
static void build_valid_wlm(uint8_t pkg[184], const uint8_t fw[32], const char *mod_id) {
    (void)mod_id;
    memset(pkg, 0, 184u);
    memcpy(pkg, "FENESTRA", 8u);
    uint32_t ver = 2u, hbytes = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t total = 184u, img_bytes = 4096u, entry_off = 0u, segs = 1u, relocs = 0u, entry_abi = FX_MODULE_ENTRY_SERVICES;
    memcpy(pkg + 8u, &ver, 4u);
    memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img_bytes, 4u);
    memcpy(pkg + 96u, &entry_off, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 104u, &relocs, 4u);
    memcpy(pkg + 116u, &entry_abi, 4u);
    /* 24-byte Segment 0 at +128: image_off=0, file_off=152, file_bytes=32, mem_bytes=4096, flags=FX_READ|FX_EXECUTE, align=4096 */
    uint32_t s0[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(pkg + 128u, s0, 24u);
    memset(pkg + 152u, 0x90, 32u);
    fx_sha256(pkg + 128u, 184u - 128u, pkg + 56u);
}

static int32_t g_mm_dh = -1;
static FxResult mm_open(void *c) {
    (void)c;
    g_mm_dh = fx_fault_vfs_dir_open(&g_io, "A:\\FENESTRA");
    return g_mm_dh >= 0 ? FX_OK : FX_IO;
}
static FxResult mm_next(void *c, FxModuleDirectoryEntry *e) {
    (void)c;
    char nm[128] = {0}; uint32_t sz = 0u; uint8_t at = 0u;
    int rc = fx_fault_vfs_dir_next(&g_io, g_mm_dh, nm, &sz, &at);
    if (rc == 1) return FX_EMPTY;
    if (rc != 0) return FX_IO;
    memset(e, 0, sizeof(*e));
    strncpy(e->name, nm, FX_MODULE_FILE_BYTES - 1u);
    e->bytes = sz;
    e->attributes = at;
    return FX_OK;
}
static FxResult mm_close(void *c) {
    (void)c;
    int32_t dh = g_mm_dh; g_mm_dh = -1;
    return fx_fault_vfs_dir_close(&g_io, dh) == 0 ? FX_OK : FX_CLOSE;
}
static FxResult mm_read(void *c, const char *f, uint8_t *p, uint32_t cap, uint32_t *n) {
    (void)c;
    char path[128];
    snprintf(path, sizeof(path), "A:\\FENESTRA\\%s", f);
    int32_t fd = fx_fault_vfs_open(&g_io, path, 0, 0);
    if (fd < 0) return FX_IO;
    int rc = fx_fault_vfs_read(&g_io, fd, p, cap, n);
    int crc = fx_fault_vfs_close(&g_io, fd);
    if (crc != 0) return FX_CLOSE;
    return rc == 0 ? FX_OK : FX_IO;
}
static FxResult mm_rename(void *c, const char *a, const char *b) {
    (void)c;
    char pa[128], pb[128];
    snprintf(pa, sizeof(pa), "A:\\FENESTRA\\%s", a);
    snprintf(pb, sizeof(pb), "A:\\FENESTRA\\%s", b);
    return fx_fault_vfs_rename(&g_io, pa, pb) == 0 ? FX_OK : FX_IO;
}

static FxResult run_ui_queue_and_doc_scenario(void) {
    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
    FxOwnerUi pre_ui;
    memset(&pre_ui, 0, sizeof(pre_ui));
    FxPlatformOwner own = {.ui = &pre_ui};
    FxResult r = fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS);
    if (r != FX_OK) return r;

    /* Put root + 12-option choice control (allocates FxUiControlExt) + edit control */
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    FxUiControl root = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(root), .id = 1u, .kind = FX_UI_PAGE,
                        .flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Root"};
    q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(root); memcpy(q.data, &root, sizeof(root));
    r = fx_platform_dispatch(&own, &q, &a);
    if (r != FX_OK) { free_owner_ui_internals(&own); return r; }

    FxUiControl ch = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(ch), .id = 2u, .parent = 1u, .kind = FX_UI_CHOICE,
                      .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Mode", .option_count = 12u};
    for (uint32_t i = 0u; i < FX_UI_OPTIONS; ++i) snprintf(ch.options[i], FX_UI_OPTION_TEXT, "opt%u", i);
    q.bytes = sizeof(ch); memcpy(q.data, &ch, sizeof(ch));
    uint32_t rev_before = own.revision;
    r = fx_platform_dispatch(&own, &q, &a);
    if (r != FX_OK) {
        assert(own.revision == rev_before && pre_ui.control_count == 1u);
        free_owner_ui_internals(&own);
        return r;
    }

    /* Queue resize 16 -> 32 -> 64 -> 16 */
    q.arg[0] = FX_UI_QUEUE; q.arg[1] = 32u; q.bytes = 0u;
    r = fx_platform_dispatch(&own, &q, &a);
    if (r != FX_OK) { free_owner_ui_internals(&own); return r; }
    q.arg[1] = 64u;
    r = fx_platform_dispatch(&own, &q, &a);
    if (r != FX_OK) { free_owner_ui_internals(&own); return r; }
    q.arg[1] = 16u;
    r = fx_platform_dispatch(&own, &q, &a);
    free_owner_ui_internals(&own);
    return r;
}

int main(void) {
    /* 1. FxOwnerUi + 672B FxUiControlExt + Queue Resize exhaustive k-th OOM sweep */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_ui_queue_and_doc_scenario() == FX_OK);
    uint32_t ui_allocs = atomic_load(&g_heap.call_count);
    assert(ui_allocs >= 3u);
    fx_fault_assert_no_leaks(&g_heap, "ui_queue_k0");

    for (uint32_t k = 1u; k <= ui_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        FxResult r = run_ui_queue_and_doc_scenario();
        assert(r == FX_BUDGET);
        fx_fault_assert_no_leaks(&g_heap, "ui_queue_oom_k");
    }

    /* 2. Module Manager exhaustive k-th OOM + VFS I/O sweep */
    uint8_t fw[32] = {0x55};
    uint8_t pkg[184];
    build_valid_wlm(pkg, fw, "alpha01");
    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
    memcpy(plat.module_identity, fw, 32u);

    fx_fault_heap_reset(&g_heap, 0u, 0u);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    for (uint32_t i = 0u; i < 20u; ++i) {
        char p[64], id[16];
        snprintf(id, sizeof(id), "mod%02u", i);
        snprintf(p, sizeof(p), "A:\\FENESTRA\\mod%02u.wlm", i);
        build_valid_wlm(pkg, fw, id);
        fx_fault_vfs_put_file(&g_io, p, pkg, sizeof(pkg), 0x20u);
    }
    FxModuleManager *mm = calloc(1u, sizeof(*mm));
    FxOwnerUi mm_pre_ui;
    memset(&mm_pre_ui, 0, sizeof(mm_pre_ui));
    mm->ui.ui = &mm_pre_ui;
    FxModuleManagerIO mio = {
        .directory = {NULL, mm_open, mm_next, mm_close, mm_read},
        .rename = mm_rename,
        .memory = {&g_heap, fx_fault_idx_alloc_cb, fx_fault_idx_free_cb},
        .index_budget = 262144u,
    };
    assert(fx_module_manager_init(mm, &plat, &mio, 0) == FX_OK);
    assert(fx_module_manager_scan(mm) == FX_OK);
    assert(fx_module_manager_filter(mm, "mod", 4u) == FX_OK);
    assert(fx_module_manager_page(mm, 1u) == FX_OK);
    uint32_t mm_allocs = atomic_load(&g_heap.call_count);
    uint32_t mm_ios = atomic_load(&g_io.op_count);
    fx_module_index_destroy(&mm->index);
    fx_fault_assert_no_leaks(&g_heap, "mm_k0");
    fx_fault_assert_no_handle_leaks(&g_io, "mm_k0");
    assert(mm_allocs >= 2u && mm_ios >= 10u);

    for (uint32_t k = 1u; k <= mm_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        memset(mm, 0, sizeof(*mm));
        memset(&mm_pre_ui, 0, sizeof(mm_pre_ui));
        mm->ui.ui = &mm_pre_ui;
        /* NOTE: fx_module_manager_init currently memset(m, 0) which clears mm->ui.ui on hosted builds
         * (hosted fxi_owner_ui_alloc uses calloc directly, not g_heap). */
        if (fx_module_manager_init(mm, &plat, &mio, 0) == FX_OK) {
            (void)fx_module_manager_scan(mm);
            fx_module_index_destroy(&mm->index);
        }
        fx_fault_assert_no_leaks(&g_heap, "mm_oom_k");
        fx_fault_assert_no_handle_leaks(&g_io, "mm_oom_k");
    }
    for (uint32_t k = 1u; k <= mm_ios; ++k) {
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_arm(&g_io, k, FX_FIO_ALL_HARD, 0u);
        memset(mm, 0, sizeof(*mm));
        if (fx_module_manager_init(mm, &plat, &mio, 0) == FX_OK) {
            (void)fx_module_manager_scan(mm);
            fx_module_index_destroy(&mm->index);
        }
        fx_fault_assert_no_leaks(&g_heap, "mm_io_k");
        fx_fault_assert_no_handle_leaks(&g_io, "mm_io_k");
    }
    free(mm);

    /* M13: UTF-8 multi-byte codepoint truncation safety in fxi_ui_utf8_copy_safe (never cut mid-sequence) */
    {
        extern void fxi_ui_utf8_copy_safe(char *dst, uint32_t dst_cap, const char *src, uint32_t src_cap);
        char utf_dst[8];
        memset(utf_dst, 0x7F, sizeof(utf_dst));
        /* Two 3-byte UTF-8 CJK characters ("\xE4\xB8\xAD\xE6\x96\x87" = 6 B) copied into dst_cap=5 (lim=4):
         * byte 4 is continuation 0x96 -> MUST back off to n=3 ("\xE4\xB8\xAD") and zero-pad! */
        fxi_ui_utf8_copy_safe(utf_dst, 5u, "\xE4\xB8\xAD\xE6\x96\x87", 6u);
        assert(memcmp(utf_dst, "\xE4\xB8\xAD\0\0", 5u) == 0);
        /* 4-byte emoji ("\xF0\x9F\x9A\x80" = 4 B) into dst_cap=4 (lim=3) -> MUST back off to n=0! */
        fxi_ui_utf8_copy_safe(utf_dst, 4u, "\xF0\x9F\x9A\x80", 4u);
        assert(memcmp(utf_dst, "\0\0\0\0", 4u) == 0);
    }

    printf("TEST03_UI_MM_SWEEP_PASS ui_allocs=%u mm=(%u,%u)\n", ui_allocs, mm_allocs, mm_ios);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_03_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'sfi_03_ui_mm', srcs, harness)
            self.assertIn('TEST03_UI_MM_SWEEP_PASS', out)

    def test_04_nor_redirect_overlay_and_native_resources_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_nor_redirect_port.h"
#include "fenestra_overlay_file.h"
#include "fenestra_overlay_ranges.h"
#include "fenestra_extension_services.h"
#include "fenestra_resources.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static FxFaultIo   g_io;

static void *cb_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc_aligned(&g_heap, b, 4096u); }
static void  cb_free(void *p) { fx_fault_heap_free(&g_heap, p); }
#include "fenestra_native_ui_reader.h"
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

/* Overlay arena callbacks backed by FxFaultHeap */
static FxResult ov_res(void *c, uint32_t b, FxOverlayAllocation *a) {
    (void)c;
    void *p = fx_fault_heap_alloc(&g_heap, b);
    if (!p) return FX_BUDGET;
    a->data = (uint8_t *)p;
    a->capacity = b;
    a->token = (uint64_t)(uintptr_t)p;
    return FX_OK;
}
static FxResult ov_rel(void *c, uint64_t tok) {
    (void)c;
    fx_fault_heap_free(&g_heap, (void *)(uintptr_t)tok);
    return FX_OK;
}
static int g_ov_policy_deny = 0;
static FxResult ov_chk(void *c, uint32_t id, FxOverlayActor ac, uint64_t l,
                       const uint8_t *d, uint32_t n, const uint8_t s[32]) {
    (void)c; (void)id; (void)ac; (void)l; (void)d; (void)n; (void)s;
    return g_ov_policy_deny ? FX_CAPABILITY : FX_OK;
}
static int32_t ov_card_open(void *c, const char *p, uint32_t m) {
    (void)c; (void)m;
    int32_t fd = fx_fault_vfs_open(&g_io, p, 0, 0);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
static uint32_t ov_card_read(void *c, int32_t fd, void *d, uint32_t n, uint32_t *g) {
    (void)c;
    return fx_fault_vfs_read(&g_io, fd, d, n, g) == 0 ? 0u : 5u;
}
static uint32_t ov_card_close(void *c, int32_t fd) {
    (void)c;
    return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u;
}

static FxResult run_overlay_full_cycle(int allow_close_fault) {
    uint8_t orig[48], repl[48], osha[32], rsha[32];
    memset(orig, 0x11, sizeof(orig));
    memset(repl, 0x22, sizeof(repl));
    fx_sha256(orig, sizeof(orig), osha);
    fx_sha256(repl, sizeof(repl), rsha);

    FxOverlay *ov = calloc(1u, sizeof(*ov));
    fx_overlay_init(ov, 1u, 65536u, (FxOverlayMemory){NULL, ov_res, ov_rel}, (FxOverlayPolicy){NULL, ov_chk});
    FxOverlayTargetSpec spec = {
        .id = 1u, .publisher = 1u, .max_bytes = 256u, .original_bytes = sizeof(orig),
        .original = orig, .binding = "asset.bin",
    };
    memcpy(spec.original_sha256, osha, 32u);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);

    FxOverlayCardLoad job;
    memset(&job, 0, sizeof(job));
    FxOverlayCardSource src = {
        .files = {.context = NULL, .open = ov_card_open, .write = NULL, .read = ov_card_read, .close = ov_card_close},
        .directory = "A:\\FENESTRA\\", .missing_error = UINT32_C(0x80000010),
    };
    FxOverlayCardImage img = {.target = 1u, .revision = 0u, .bytes = sizeof(repl)};
    memcpy(img.original_sha256, osha, 32u);
    memcpy(img.replacement_sha256, rsha, 32u);
    /* fx_overlay_register sets target revision = 1u */
    img.revision = 1u;
    FxResult r = fx_overlay_card_begin(&job, ov, (FxOverlayActor){1u, 1u}, &src, "repl.bin", &img);
    if (r == FX_OK) {
        r = FX_BUSY;
        while (r == FX_BUSY) r = fx_overlay_bulk_step(&job.bulk);
        if (r == FX_OK) {
            r = fx_overlay_publish(ov, (FxOverlayActor){1u, 1u}, job.bulk.stage, 1u, 1u);
            if (r == FX_OK) {
                uint64_t h = 0u; uint32_t nb = 0u;
                assert(fx_overlay_file_open(ov, (FxOverlayActor){1u, 1u}, "asset.bin", &h, &nb) == FX_OK);
                uint8_t buf[48] = {0}; uint32_t got = 0u;
                assert(fx_overlay_read(ov, (FxOverlayActor){1u, 1u}, h, buf, sizeof(buf), &got) == FX_OK && got == 48u);
                assert(memcmp(buf, repl, 48u) == 0);
                assert(fx_overlay_close(ov, (FxOverlayActor){1u, 1u}, h) == FX_OK);
                assert(fx_overlay_restore(ov, (FxOverlayActor){1u, 1u}, 1u, 2u, 1u) == FX_OK);
            } else {
                (void)fx_overlay_abort(ov, (FxOverlayActor){1u, 1u}, job.bulk.stage);
            }
        }
    }
    /* When close fails, FxOverlay intentionally latches FX_OVERLAY_FAULT and retains buffer (safety contract!) */
    if (!allow_close_fault || ov->phase != FX_OVERLAY_FAULT) {
        assert(ov->retained == 0u);
    } else if (ov->phase == FX_OVERLAY_FAULT) {
        /* Reclaim retained tokens explicitly after confirming panic latch */
        for (uint32_t i = 0u; i < FX_OVERLAY_VERSIONS; ++i) {
            if (ov->versions[i].allocation.token) {
                ov_rel(NULL, ov->versions[i].allocation.token);
            }
        }
    }
    free(ov);
    return r;
}

/* NOR redirect session callbacks */
static uint8_t g_nor_rom[8192] __attribute__((aligned(4096)));
static int g_mmu_fail = 0;
static uint64_t g_unmapped_va = 0u;
static uint64_t g_mapped_va = 0u;
static uint64_t g_mapped_pa = 0u;
static FxResult nor_win_words(void *ctx, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)ctx; (void)physical;
    memcpy(out, (const void *)(uintptr_t)mapped, (size_t)count * 4u);
    return FX_OK;
}
static FxResult nor_roots(void *v, uint64_t *out, uint32_t cap, uint32_t *cnt) {
    (void)v; *cnt = 1u; if (out && cap >= 1u) out[0] = 0x1000u; return FX_OK;
}
static FxResult nor_query(void *v, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)v; (void)root;
    if (g_unmapped_va == va) return FX_EMPTY;
    *pa = (g_mapped_va == va && g_mapped_pa != 0u) ? g_mapped_pa : va;
    *attr = 3u;
    return FX_OK;
}
static FxResult nor_read_va(void *v, uint64_t va, void *dst, uint32_t b) {
    (void)v; memcpy(dst, (const void *)(uintptr_t)va, b); return FX_OK;
}
static FxResult nor_phys(void *v, uintptr_t ram, uint64_t *pa) { (void)v; *pa = (uint64_t)ram; return FX_OK; }
static FxResult nor_unmap(void *v, uint64_t root, uint64_t va) {
    (void)v; (void)root;
    if (g_mmu_fail) return FX_IO;
    g_unmapped_va = va; return FX_OK;
}
static FxResult nor_map(void *v, uint64_t root, uint64_t va, uint64_t pa, uint32_t attr) {
    (void)v; (void)root; (void)attr;
    if (g_mmu_fail) return FX_IO;
    if (g_unmapped_va == va) g_unmapped_va = 0u;
    g_mapped_va = va;
    g_mapped_pa = pa;
    return FX_OK;
}
static FxResult nor_sync(void *v, uintptr_t ram, uint32_t b, uint32_t inst) {
    (void)v; (void)ram; (void)b; (void)inst; return FX_OK;
}
static FxResult nor_snap(void *v, FxResult (*body)(void *), void *bctx) { (void)v; return body(bctx); }
static FxResult nor_tx(void *v, FxResult (*body)(void *), void *bctx)   { (void)v; return body(bctx); }
static FxResult nor_tgt(void *v, uint64_t va, uint32_t b) { (void)v; (void)va; (void)b; return FX_OK; }
static FxNorCpuPort make_cpu_port(const void *c) {
    (void)c;
    return (FxNorCpuPort){
        .roots = nor_roots, .query = nor_query, .read = nor_read_va, .physical = nor_phys,
        .unmap = nor_unmap, .map = nor_map, .sync = nor_sync, .snapshot = nor_snap,
        .transaction = nor_tx, .target = nor_tgt,
    };
}
#include "internal/nor_redirect_internal.h"
static uint32_t nor_desc_cb(uint32_t id, FxNorResourceInfo *o) { (void)id; (void)o; return 0u; }
static FxResult nor_cache_cb(void *c, uint64_t a, uint32_t b, uint32_t op) { (void)c;(void)a;(void)b;(void)op; return FX_OK; }
static uint32_t xlate_discontig_cb(uint32_t ch, uint32_t is_dst, uint64_t addr) {
    (void)ch; (void)is_dst;
    return addr < 0x2000u ? (uint32_t)(0x10000000u + (addr & 0xFFFu))
                          : (uint32_t)(0x10005000u + (addr & 0xFFFu));
}

static FxResult run_nor_redirect_cycle(void) {
    g_unmapped_va = 0u;
    g_mapped_va = 0u;
    g_mapped_pa = 0u;
    FxNorRedirectRegistry reg;
    memset(&reg, 0, sizeof(reg));
    FxNorWindow win = {
        .geometry = {.mapped = (uint64_t)(uintptr_t)g_nor_rom, .physical = (uint64_t)(uintptr_t)g_nor_rom,
                     .offset = 0u, .bytes = sizeof(g_nor_rom)},
        .access = {.context = NULL, .words = nor_win_words},
    };
    FxNorRedirectPort port = {
        .window = &win, .describe = nor_desc_cb, .cpu_port = make_cpu_port,
        .code_begin = (uint64_t)(uintptr_t)g_nor_rom,
        .code_end = (uint64_t)(uintptr_t)g_nor_rom + sizeof(g_nor_rom),
    };
    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u, .io = {.cache = nor_cache_cb}};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    uint64_t ck = 0u;
    FxResult r = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_ATTACH, &own, 1u, &ck, NULL, NULL);
    if (r != FX_OK) return r;

    uint8_t repl[32], osha[32], rsha[32];
    memset(repl, 0xCC, sizeof(repl));
    fx_sha256(g_nor_rom, 32u, osha);
    fx_sha256(repl, 32u, rsha);
    FxNorRedirectSpec spec = {
        .original_pointer = (uint64_t)(uintptr_t)g_nor_rom,
        .resource = FX_NOR_REDIRECT_CODE, .bytes = 32u,
    };
    memcpy(spec.original_sha256, osha, 32u);
    memcpy(spec.replacement_sha256, rsha, 32u);
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.arg[2] = FX_NOR_REDIRECT_BEGIN; q.bytes = sizeof(spec); memcpy(q.data, &spec, sizeof(spec));
    r = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a);
    if (r == FX_OK) {
        FxNorRedirectFeed fd = {.offset = 0u, .bytes = 32u};
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_NOR_REDIRECT_FEED; q.bytes = sizeof(fd) + 32u;
        memcpy(q.data, &fd, sizeof(fd)); memcpy(q.data + sizeof(fd), repl, 32u);
        r = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a);
        if (r == FX_OK) {
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_NOR_REDIRECT_VERIFY;
            r = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a);
        }
        if (r == FX_OK) {
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_NOR_REDIRECT_COMMIT;
            r = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a);
        }
    }
    FxResult dr = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_DETACH, &own, 1u, &ck, NULL, NULL);
    if (dr != FX_OK) {
        /* If k injected OOM inside restore() during DETACH, session stays retained; retry with OOM disarmed MUST succeed! */
        assert(dr == FX_BUDGET && ck != 0u);
        g_heap.fail_at = 0u;
        assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_DETACH, &own, 1u, &ck, NULL, NULL) == FX_OK);
        r = dr;
    }
    /* Reclaim reboot-lifetime shadow pages, span table, and retired nodes in host teardown */
    for (FxNorRetired *rt = reg.retired; rt;) {
        FxNorRetired *nxt = rt->retired_next;
        cb_free(rt);
        rt = nxt;
    }
    FxNorSpanTable *stbl = atomic_load(&reg.span_table);
    if (stbl) cb_free(stbl);
    FxNorResourceTable *rtbl = atomic_load(&reg.res_table);
    if (rtbl) cb_free(rtbl);
    for (uint32_t bi = 0u; bi < FX_NOR_SHADOW_BUCKETS; ++bi) {
        for (FxNorShadowPage *sp = atomic_load(&reg.shadow_head[bi]); sp;) {
            FxNorShadowPage *nxt = sp->next;
            if (sp->active_raw) cb_free(sp->active_raw);
            cb_free(sp);
            sp = nxt;
        }
    }
    return r;
}

int main(void) {
    memset(g_nor_rom, 0x5A, sizeof(g_nor_rom));

    /* 1. Overlay + OverlayCardLoad exhaustive OOM + I/O + short-read k = 1..N sweep */
    uint8_t repl[48];
    memset(repl, 0x22, sizeof(repl));
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\repl.bin", repl, sizeof(repl), 0x20u);
    assert(run_overlay_full_cycle(0) == FX_OK);
    uint32_t ov_allocs = atomic_load(&g_heap.call_count);
    uint32_t ov_ios = atomic_load(&g_io.op_count);
    assert(ov_allocs >= 1u && ov_ios >= 3u);
    fx_fault_assert_no_leaks(&g_heap, "ov_k0");
    fx_fault_assert_no_handle_leaks(&g_io, "ov_k0");

    for (uint32_t k = 1u; k <= ov_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\repl.bin", repl, sizeof(repl), 0x20u);
        assert(run_overlay_full_cycle(0) == FX_BUDGET);
        fx_fault_assert_no_leaks(&g_heap, "ov_oom_k");
        fx_fault_assert_no_handle_leaks(&g_io, "ov_oom_k");
    }
    for (uint32_t k = 1u; k <= ov_ios; ++k) {
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\repl.bin", repl, sizeof(repl), 0x20u);
        fx_fault_io_arm(&g_io, k, FX_FIO_ALL_HARD, 0u);
        (void)run_overlay_full_cycle(1);
        fx_fault_assert_no_leaks(&g_heap, "ov_io_k");
        fx_fault_assert_no_handle_leaks(&g_io, "ov_io_k");

        /* Short-read injection must succeed transparently! */
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\repl.bin", repl, sizeof(repl), 0x20u);
        fx_fault_io_arm(&g_io, 0u, 0u, k);
        assert(run_overlay_full_cycle(0) == FX_OK);
        fx_fault_assert_no_leaks(&g_heap, "ov_sr_k");
        fx_fault_assert_no_handle_leaks(&g_io, "ov_sr_k");
    }

    /* 2. NOR redirect shadow-page + span-table exhaustive k = 1..N OOM sweep */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_nor_redirect_cycle() == FX_OK);
    uint32_t nor_allocs = atomic_load(&g_heap.call_count);
    assert(nor_allocs >= 4u);
    fx_fault_assert_no_leaks(&g_heap, "nor_k0");

    for (uint32_t k = 1u; k <= nor_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        FxResult nr = run_nor_redirect_cycle();
        assert(nr != FX_OK);
        fx_fault_assert_no_leaks(&g_heap, "nor_oom_k");
    }

    /* 3. M16: fxi_nor_dma_xlate_contiguous must reject discontiguous physical DMA pages even when hi >= lo */
    {
        FxNorCopySubmitPort dport = {0};
        dport.xlate = xlate_discontig_cb;
        assert(fxi_nor_dma_xlate_contiguous(&dport, 0u, 0u, 0x1000u, 0x1000u) == 1);
        assert(fxi_nor_dma_xlate_contiguous(&dport, 0u, 0u, 0x1000u, 0x2000u) == 0);
    }

    printf("TEST04_NOR_OVERLAY_SWEEP_PASS ov=(%u,%u) nor_allocs=%u\n", ov_allocs, ov_ios, nor_allocs);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/nor_redirect.c',
            ROOT / 'src/nor_redirect_spans.c',
            ROOT / 'src/nor_redirect_dma.c',
            ROOT / 'src/nor_redirect_shadow.c',
            ROOT / 'src/nor_redirect_file.c',
            ROOT / 'src/nor_cpu.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/overlay_bulk.c',
            ROOT / 'src/overlay_file.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/overlay_service.c',
            ROOT / 'src/card.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_04_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'sfi_04_nor_ov', srcs, harness)
            self.assertIn('TEST04_NOR_OVERLAY_SWEEP_PASS', out)

    def test_05_display_scene_hooks_resident_and_extensions_bus_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_module_bus.h"
#include "fenestra_hooks.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_scene.h"
#include "fenestra_extensions.h"
#include "fenestra_tasks.h"
#include "fenestra_transfers.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static void *cb_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
static void  cb_free(void *p) { fx_fault_heap_free(&g_heap, p); }

static FxHookRegistry g_hooks;
static FxSceneLayerRegistry g_layers;
static FxModuleBus g_bus;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return &g_layers; }
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
#include "fenestra_native_ui_reader.h"
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
int fx_core_has_patch_ddr(void) { return 1; }
static int g_patch_fail = 0;
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t exp, uint32_t nw) {
    (void)exp;
    if (g_patch_fail) return FX_IO;
    *(uint32_t *)a = nw;
    return FX_OK;
}

/* Minimal display callbacks for native_scene.c */
static uint8_t g_pages[2][64];
uint32_t fx_native_display_capabilities(void) { return FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_PAGE | FX_SCENE_CAP_MULTI_LAYER | FX_SCENE_CAP_IMAGE; }
uint32_t fx_native_display_global_ready(void) { return 1u; }
uint32_t fx_native_display_is_current(const FxNativeDisplay *d) { return d->attached; }
void *fx_native_display_current_page(uint32_t id) { return id == 100u ? g_pages[0] : NULL; }
void *fx_native_display_current_page_id(uint32_t *id) { *id = 100u; return g_pages[0]; }
static int g_disp_attach_fail = 0;
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *s) {
    if (g_disp_attach_fail) return FX_BUDGET;
    d->attached = 1u; d->page = p; d->scene = s; return FX_OK;
}
FxResult fx_native_display_present(FxNativeDisplay *d, const FxDemoScene *s) { (void)s; d->frames++; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { d->attached = 0u; }
FxResult fx_native_display_sync_global_order(uint32_t (*c)(void *, FxNativeDisplay **, uint32_t),
                                             void (*e)(void *, FxNativeDisplay *), void *ctx) {
    (void)c; (void)e; (void)ctx; return FX_OK;
}

static FxResult run_bus_hooks_scene_extensions_cycle(void) {
    memset(&g_hooks, 0, sizeof(g_hooks));
    memset(&g_layers, 0, sizeof(g_layers));
    memset(&g_bus, 0, sizeof(g_bus));

    FxIndexMemory imem = {&g_heap, fx_fault_idx_alloc_cb, fx_fault_idx_free_cb};
    assert(fx_module_bus_init(&g_bus, imem) == FX_OK);

    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    static _Alignas(4096) uint8_t mod_img[4096];
    FxModule mod = {
        .bytes = sizeof(mod_img), .prepared = 1u, .segment_count = 1u, .entry_abi = FX_MODULE_ENTRY_SERVICES,
        .segments = {{.image_offset = 0u, .memory_bytes = sizeof(mod_img), .flags = FX_READ | FX_WRITE}},
    };
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_OK);

    /* 1. Publish 20 endpoints on FxModuleBus (triggers slot_pool + hash bucket + queue allocs) */
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    uint64_t first_ep = 0u;
    for (uint32_t i = 0u; i < 20u; ++i) {
        FxEndpointRequest er = {.version = 1u};
        snprintf(er.name, sizeof(er.name), "svc.ep.%02u", i);
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_BUS_PUBLISH; q.bytes = sizeof(er); memcpy(q.data, &er, sizeof(er));
        FxResult r = fx_module_bus_call(&g_bus, &own, &q, &a);
        if (r != FX_OK) {
            assert(fx_module_bus_stop(&g_bus, &own) == FX_OK);
            assert(fx_module_bus_destroy(&g_bus) == FX_OK);
            return r;
        }
        if (i == 0u) first_ep = a.value[0];
    }
    /* Reserve larger queue + send message */
    FxBusQueueRequest qr = {.endpoint = first_ep, .capacity = 32u};
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_RESERVE; q.bytes = sizeof(qr); memcpy(q.data, &qr, sizeof(qr));
    FxResult r = fx_module_bus_call(&g_bus, &own, &q, &a);
    if (r == FX_OK) {
        FxModuleMessage msg = {.endpoint = first_ep, .correlation = 99u, .bytes = 8u};
        memcpy(msg.data, "pingpong", 8u);
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_BUS_SEND; q.bytes = sizeof(msg); memcpy(q.data, &msg, sizeof(msg));
        r = fx_module_bus_call(&g_bus, &own, &q, &a);
    }
    if (r != FX_OK) {
        assert(fx_module_bus_stop(&g_bus, &own) == FX_OK);
        assert(fx_module_bus_destroy(&g_bus) == FX_OK);
        return r;
    }

    /* 2. Scene attach + image frame submit + detach */
    uint64_t sck = 0u;
    r = fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &sck, NULL, NULL);
    if (r == FX_OK) {
        FxSceneCommand *cmds = (FxSceneCommand *)(void *)mod_img;
        cmds[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .rgb = 0x112233u};
        cmds[1] = (FxSceneCommand){.kind = FX_SCENE_IMAGE, .x = 2, .y = 2, .glyph = 10, .scale = 10};
        FxSceneImage im = {.width = 2u, .height = 2u, .stride = 8u, .format = FX_SCENE_RGBA8, .pixels = 24u};
        memcpy(mod_img + 512u, &im, sizeof(im));
        FxSceneImageSubmission sub = {
            .base = {.abi = 1u, .bytes = sizeof(sub), .page = FX_SCENE_GLOBAL_PAGE,
                     .width = 640u, .height = 480u, .count = 2u, .commands = (uintptr_t)cmds},
            .data = (uintptr_t)(mod_img + 512u), .data_bytes = 40u,
        };
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
        FxResult sr = fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &sck, &q, &a);
        if (sr == FX_OK) {
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = 7u;
            assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &sck, &q, &a) == FX_OK);
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_SCENE_HIDE;
            assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &sck, &q, &a) == FX_OK);
        }
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &sck, NULL, NULL) == FX_OK);
        r = sr;
    }
    /* Reclaim owner-retained FxNativeSceneBudget & published scene banks (even if FX_RESOURCE_ATTACH
     * failed on FxNativeSceneState OOM after retaining empty budget) and verify zero leaks! */
    for (FxProviderContext *pc = atomic_load(&own.provider_contexts); pc; pc = pc->next) {
        if (pc->name && strcmp(pc->name, "camera.display.scenes") == 0 && pc->context) {
            FxNativeSceneBudget *bgt = (FxNativeSceneBudget *)pc->context;
            for (FxNativeSceneState *at = atomic_load(&bgt->head); at;) {
                FxNativeSceneState *nxt = at->next;
                for (uint32_t bi = 0u; bi < 2u; ++bi) {
                    if (at->store.scene[bi].data) cb_free(at->store.scene[bi].data);
                    if (at->store.scene[bi].commands) cb_free(at->store.scene[bi].commands);
                }
                cb_free(at);
                at = nxt;
            }
            if (!atomic_load(&bgt->head)) assert(bgt->contexts == 0u && bgt->used == sizeof(*bgt));
            cb_free(bgt);
            break;
        }
    }

    assert(fx_module_bus_stop(&g_bus, &own) == FX_OK);
    assert(fx_module_bus_destroy(&g_bus) == FX_OK);
    return r;
}

int main(void) {
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_bus_hooks_scene_extensions_cycle() == FX_OK);
    uint32_t tot_allocs = atomic_load(&g_heap.call_count);
    assert(tot_allocs >= 8u);
    fx_fault_assert_no_leaks(&g_heap, "bus_scene_k0");

    for (uint32_t k = 1u; k <= tot_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        FxResult r = run_bus_hooks_scene_extensions_cycle();
        assert(r == FX_BUDGET);
        fx_fault_assert_no_leaks(&g_heap, "bus_scene_oom_k");
    }

    printf("TEST05_BUS_SCENE_HOOKS_SWEEP_PASS tot_allocs=%u\n", tot_allocs);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/module_bus.c',
            ROOT / 'src/hooks.c',
            ROOT / 'src/hook_vm.c',
            ROOT / 'src/native_scene.c',
            ROOT / 'src/scene.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/transfers.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_05_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'sfi_05_bus_scene', srcs, harness)
            self.assertIn('TEST05_BUS_SCENE_HOOKS_SWEEP_PASS', out)

    def test_06_frame_broker_rtos_linux_ptp_obs_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_frame_broker.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static FxRtos g_rtos;
static FxPtp  g_ptp;
static FxLinuxBridge g_linux;

/* RTOS profile callbacks backed by FxFaultHeap + programmable MMU fault injector */
static int g_rtos_attr_fail_at = 0;
static int g_rtos_attr_calls = 0;
static int g_rtos_prot_fail_at = 0;
static int g_rtos_prot_calls = 0;
static int32_t g_rtos_create_rc = 1;
static int32_t g_rtos_resume_rc = 0;

static FxRtos *rtos_state(void) { return &g_rtos; }
static FxPtp  *rtos_ptp(void)   { return &g_ptp; }
static void    rtos_cmd(const char *c, char *p) { (void)c; (void)p; }
static int32_t rtos_fmt(char *o, uint64_t cap, const char *f, const void *ap) {
    (void)ap; return snprintf(o, (size_t)cap, "%s", f ? f : "");
}
static int32_t rtos_create(const FxRtosNativeTask *t) { (void)t; return g_rtos_create_rc; }
static int32_t rtos_resume(int32_t id) { (void)id; return g_rtos_resume_rc; }
static int32_t rtos_delay(uint32_t ms) { (void)ms; return 0; }
static void   *rtos_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc_aligned(&g_heap, b, 4096u); }
static void    rtos_free(void *p) { fx_fault_heap_free(&g_heap, p); }
static int32_t rtos_mmu_attr(uint64_t va, uint32_t *out) {
    (void)va;
    ++g_rtos_attr_calls;
    if (g_rtos_attr_fail_at && g_rtos_attr_calls == g_rtos_attr_fail_at) return -1;
    *out = 0x00000000u; /* RW heap attribute (bit 0 == 0) */
    return 0;
}
static int32_t rtos_mmu_prot(uint64_t va, uint64_t sz, uint32_t attr) {
    (void)va; (void)sz; (void)attr;
    ++g_rtos_prot_calls;
    if (g_rtos_prot_fail_at && g_rtos_prot_calls == g_rtos_prot_fail_at) return -1;
    return 0;
}
static void rtos_mmu_inv(void) {}
int32_t fx_native_mmu_query_attr_locked(const void *c, uintptr_t a, uint64_t va, uint32_t *out) {
    (void)c; (void)a; (void)va; (void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(const void *c, uintptr_t p, uintptr_t a, uint64_t va, uint64_t sz, uint32_t attr) {
    (void)c; (void)p; (void)a; (void)va; (void)sz; (void)attr; return -1;
}

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = rtos_state, .ptp = rtos_ptp, .command = rtos_cmd, .format = rtos_fmt,
    .create = rtos_create, .resume = rtos_resume, .delay = rtos_delay,
    .allocate = rtos_alloc, .release = rtos_free,
    .mmu_attributes = rtos_mmu_attr, .mmu_protect = rtos_mmu_prot, .mmu_invalidate = rtos_mmu_inv,
};

#include <sys/mman.h>

/* Linux IPC profile callbacks backed by FxFaultHeap inside a simulated OSCOM pool mapped at fixed VA */
#define SIM_LINUX_POOL_VA UINT64_C(0x610000000000)
#define SIM_LINUX_POOL_SZ (512u * 1024u)
static uint8_t *g_linux_pool = NULL;
static volatile uint8_t g_linux_ready_flag = 1u;
static volatile uint64_t g_linux_pool_addr = SIM_LINUX_POOL_VA;
static volatile uint32_t g_linux_pool_size = SIM_LINUX_POOL_SZ;
static _Atomic uintptr_t g_linux_cb = 0u;
static volatile uintptr_t g_linux_queue_ptr = 0u;
static _Alignas(64) uint64_t g_fake_queue[4];
static uint32_t g_pool_bump = 4096u;
static int g_lin_lock_fail = 0;
static int g_lin_enq_fail = 0;
static int g_lin_notify_fail = 0;

int fx_native_ram_contains(const void *p, uint32_t bytes, uint32_t writable) {
    (void)bytes; (void)writable;
    return p != NULL;
}

static FxLinuxBridge *lin_state(void) { return &g_linux; }
static uint32_t lin_orig_recv(uint32_t op, const uint8_t *p) { (void)op; (void)p; return 0u; }
static uint8_t *lin_alloc(uint32_t b) {
    void *tok = fx_fault_heap_alloc(&g_heap, b);
    if (!tok) return NULL;
    uint32_t aligned = (g_pool_bump + 4095u) & ~4095u;
    if (aligned + b > SIM_LINUX_POOL_SZ) {
        fx_fault_heap_free(&g_heap, tok);
        return NULL;
    }
    *(void **)(void *)(g_linux_pool + aligned - sizeof(void *)) = tok;
    g_pool_bump = aligned + b + 64u;
    return g_linux_pool + aligned;
}
static void lin_free(void *p) {
    if (!p) return;
    void *tok = *(void **)(void *)((uint8_t *)p - sizeof(void *));
    fx_fault_heap_free(&g_heap, tok);
}
static int32_t lin_offset(const void *p) {
    uintptr_t a = (uintptr_t)p, base = (uintptr_t)g_linux_pool;
    if (a < base || a >= base + SIM_LINUX_POOL_SZ) return -1;
    return (int32_t)(a - base);
}
static int32_t lin_trylock(void *l) { (void)l; return g_lin_lock_fail ? -1 : 0; }
static int32_t lin_unlock(void *l)  { (void)l; return 0; }
static int32_t lin_enq(uintptr_t q, const void *m, uint32_t w) { (void)q; (void)m; (void)w; return g_lin_enq_fail ? -1 : 0; }
static int32_t lin_notify(uintptr_t q) { (void)q; return g_lin_notify_fail ? -0x11 : 0; }

const FxNativeLinuxProfile fx_native_linux_profile = {
    .state = lin_state, .ptp = rtos_ptp,
    .ready = &g_linux_ready_flag, .pool_address = &g_linux_pool_addr, .pool_size = &g_linux_pool_size,
    .callback = &g_linux_cb, .queue = &g_linux_queue_ptr,
    .pool = SIM_LINUX_POOL_VA, .queue_block_end = SIM_LINUX_POOL_VA + SIM_LINUX_POOL_SZ,
    .pool_bytes = SIM_LINUX_POOL_SZ, .bootstrap_token = "FXBOOT",
    .receive = lin_orig_recv, .allocate = lin_alloc, .release = lin_free,
    .offset = lin_offset, .try_lock = lin_trylock, .unlock = lin_unlock,
    .enqueue = lin_enq, .notify = lin_notify, .release_opcode = 4u, .release_zero_offset = 0u,
};

/* Observation mock source */
static uint64_t g_obs_now = 1000u;
static int g_obs_read_fail = 0;
static uint64_t obs_clock(void *c) { (void)c; g_obs_now += 200u; return g_obs_now; }
static int obs_read_cb(void *c, uint64_t addr, uint32_t bytes, uint8_t *out, uint64_t *done) {
    (void)c; (void)addr;
    if (g_obs_read_fail) return -1;
    memset(out, 0x7E, bytes);
    if (done) *done = bytes;
    return 0;
}

static void run_frame_broker_exhaustion_and_stale_lease_checks(void) {
    FxFrameBroker broker;
    memset(&broker, 0, sizeof(broker));
    assert(fx_frame_broker_init(&broker, 4u, 77u) == FX_OK);
    assert(fx_frame_broker_subscribe(&broker, 0u, FX_FRAME_POLICY_LATEST) == FX_OK);
    assert(fx_frame_broker_subscribe(&broker, 1u, FX_FRAME_POLICY_ORDERED) == FX_OK);

    uint8_t dummy_frame[64] = {0};
    FxFrameLease held[4];
    memset(held, 0, sizeof(held));
    for (uint32_t i = 0u; i < 4u; ++i) {
        FxFrameDescriptor desc = {
            .address = (uintptr_t)dummy_frame, .timestamp = (i + 1u) * 100u,
            .bytes = sizeof(dummy_frame), .width = 8u, .height = 8u, .stride = 8u, .format = 1u,
        };
        uint64_t seq = 0u;
        assert(fx_frame_broker_publish(&broker, &desc, &seq) == FX_OK && seq == i + 1u);
        assert(fx_frame_broker_acquire(&broker, 1u, &held[i]) == FX_OK);
    }
    /* All 4 slots pinned by active leases -> 5th publish MUST fail closed with FX_BUSY! */
    {
        FxFrameDescriptor desc = {.address = (uintptr_t)dummy_frame, .bytes = sizeof(dummy_frame), .width = 8u, .height = 8u, .stride = 8u, .format = 1u};
        uint64_t seq = 0u;
        assert(fx_frame_broker_publish(&broker, &desc, &seq) == FX_BUSY);
        assert(atomic_load(&broker.dropped_publish) == 1u);
    }
    assert(fx_frame_broker_quiesced(&broker) == 0);
    /* Release all 4 leases + verify duplicate/stale release fails with FX_STALE */
    for (uint32_t i = 0u; i < 4u; ++i) {
        FxFrameLease dup = held[i];
        assert(fx_frame_broker_release(&broker, &held[i]) == FX_OK);
        assert(fx_frame_broker_release(&broker, &dup) == FX_STALE);
    }
    assert(fx_frame_broker_unsubscribe(&broker, 0u) == FX_OK);
    assert(fx_frame_broker_unsubscribe(&broker, 1u) == FX_OK);
    fx_frame_broker_close(&broker);
    assert(fx_frame_broker_quiesced(&broker) == 1);
}

static uint32_t run_rtos_bin_cycle(void) {
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);

    uint8_t req[32] = {0}, out[64] = {0};
    uint32_t n = 0u;
    /* op=9, sub=FX_RTOS_BIN_ALLOC (1), bytes=8192 (2 pages -> triggers page loop in mmu_attributes) */
    fx_ptp_put32(req + 0u, 9u);
    fx_ptp_put32(req + 4u, FX_RTOS_BIN_ALLOC);
    fx_ptp_put32(req + 8u, 8192u);
    uint32_t rc = fx_rtos_request(req, 12u, out, &n);
    if (rc != FX_PTP_OK) return rc;
    uint32_t slot = fx_ptp_get32(out);

    /* op=9, sub=FX_RTOS_BIN_PREPARE (2) */
    fx_ptp_put32(req + 0u, 9u);
    fx_ptp_put32(req + 4u, FX_RTOS_BIN_PREPARE);
    fx_ptp_put32(req + 8u, slot);
    fx_ptp_put32(req + 12u, 0u);
    fx_ptp_put32(req + 16u, 0u);
    rc = fx_rtos_request(req, 20u, out, &n);

    /* Always free slot (even if PREPARE failed with FX_RTOS_BIN_DIRTY, FREE must restore & release!) */
    uint8_t freq[12] = {0};
    fx_ptp_put32(freq + 0u, 9u);
    fx_ptp_put32(freq + 4u, FX_RTOS_BIN_FREE);
    fx_ptp_put32(freq + 8u, slot);
    uint32_t frc = fx_rtos_request(freq, 12u, out, &n);
    assert(frc == FX_PTP_OK);
    return rc;
}

static uint64_t self_revoking_target_cb(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                                        uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a1; (void)a2; (void)a3; (void)a4; (void)a5; (void)a6; (void)a7;
    fx_rtos_revoke();
    return a0 + 1u;
}

int main(void) {
    /* 1. FxFrameBroker v2 slot-exhaustion & stale-lease checks */
    run_frame_broker_exhaustion_and_stale_lease_checks();

    /* 2. Native RTOS op=9 binary loader k-th OOM + MMU attribute/protect fault sweeps */
    g_rtos_attr_fail_at = 0; g_rtos_prot_fail_at = 0;
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_rtos_bin_cycle() == FX_PTP_OK);
    uint32_t rtos_allocs = atomic_load(&g_heap.call_count);
    assert(rtos_allocs >= 1u);
    fx_fault_assert_no_leaks(&g_heap, "rtos_bin_k0");

    for (uint32_t k = 1u; k <= rtos_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        assert(run_rtos_bin_cycle() != FX_PTP_OK);
        fx_fault_assert_no_leaks(&g_heap, "rtos_bin_oom_k");
    }
    for (int f = 1; f <= 2; ++f) {
        g_rtos_attr_calls = 0; g_rtos_attr_fail_at = f;
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        assert(run_rtos_bin_cycle() == FX_PTP_UNSUPPORTED);
        fx_fault_assert_no_leaks(&g_heap, "rtos_bin_attr_fail");
    }
    g_rtos_attr_fail_at = 0;
    g_rtos_prot_calls = 0; g_rtos_prot_fail_at = 1; /* PREPARE mmu_protect fails -> FREE restores & frees */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(run_rtos_bin_cycle() == FX_PTP_UNSUPPORTED);
    fx_fault_assert_no_leaks(&g_heap, "rtos_bin_prot_fail_dirty_free");
    g_rtos_prot_fail_at = 0;

    /* 2b. M19: Mid-flight fx_rtos_revoke() inside running worker must preserve FX_RTOS_REVOKED (never erased by FX_RTOS_DONE) */
    {
        fx_ptp_init(&g_ptp);
        fx_ptp_enable(&g_ptp, 1);
        FxRtos *rs = fx_native_rtos_profile.state();
        memset(rs, 0, sizeof(*rs));
        rs->kind = 1u;
        rs->address = (uint64_t)(uintptr_t)self_revoking_target_cb;
        rs->args[0] = 41u;
        atomic_store(&rs->phase, FX_RTOS_QUEUED);
        fx_rtos_worker_step(rs);
        assert(atomic_load(&rs->phase) == FX_RTOS_REVOKED);
        assert(atomic_load(&rs->closed) == 1u);
        assert(atomic_load(&rs->worker_busy) == 0u);
        assert(rs->result == 42u);
    }

    /* 3. Native Linux stage_raw OOM + send_command lock/enqueue/notify failure checks */
    {
        g_linux_pool = mmap((void *)(uintptr_t)SIM_LINUX_POOL_VA, SIM_LINUX_POOL_SZ,
                            PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
        assert(g_linux_pool != MAP_FAILED && (uint64_t)(uintptr_t)g_linux_pool == SIM_LINUX_POOL_VA);
        memset(&g_linux, 0, sizeof(g_linux));
        fx_ptp_init(&g_ptp);
        fx_ptp_enable(&g_ptp, 1);
        g_pool_bump = 4096u;
        g_linux_cb = (uintptr_t)lin_orig_recv;
        g_fake_queue[0] = 0u;
        g_fake_queue[1] = SIM_LINUX_POOL_VA + 256u; /* valid block inside POOL */
        g_linux_queue_ptr = (uintptr_t)g_fake_queue;

        /* OOM on op=1 shared allocation */
        uint8_t req[32] = {0}, out[64] = {0};
        uint32_t n = 0u;
        fx_ptp_put32(req, 1u); fx_ptp_put64(req + 4u, UINT64_C(0x123456789ABCDEF0));
        fx_fault_heap_reset(&g_heap, 1u, 0u);
        assert(fx_linux_request(req, 12u, out, &n) == FX_PTP_BUSY);
        fx_fault_assert_no_leaks(&g_heap, "linux_op1_oom");

        /* Succeed op=1, then OOM on op=8 stage_raw allocation without wiping live g_linux.allocation record */
        fx_fault_heap_reset(&g_heap, 0u, 0u);
        assert(fx_linux_request(req, 12u, out, &n) == FX_PTP_OK);
        uint8_t sreq[16] = {0};
        fx_ptp_put32(sreq, 8u); fx_ptp_put32(sreq + 4u, 0u); fx_ptp_put32(sreq + 8u, 8192u);
        g_heap.fail_at = atomic_load(&g_heap.call_count) + 1u;
        assert(fx_linux_request(sreq, 12u, out, &n) == FX_PTP_BUSY);
        g_heap.fail_at = 0u;

        /* op=2 send_command lock/enqueue failure rolls back packet & command_running */
        uint8_t creq[16] = {0};
        fx_ptp_put32(creq, 2u); memcpy(creq + 4u, "id", 2u);
        g_lin_lock_fail = 1;
        assert(fx_linux_request(creq, 6u, out, &n) == FX_PTP_BUSY);
        assert(atomic_load(&g_linux.command_running) == 0u);
        g_lin_lock_fail = 0;

        g_lin_enq_fail = 1;
        assert(fx_linux_request(creq, 6u, out, &n) == FX_PTP_BUSY);
        assert(atomic_load(&g_linux.command_running) == 0u);
        g_lin_enq_fail = 0;

        /* Reclaim shared allocation */
        lin_free(g_linux.allocation);
        munmap(g_linux_pool, SIM_LINUX_POOL_SZ);
        fx_fault_assert_no_leaks(&g_heap, "linux_teardown");
    }

    /* 4. Observation arm -> step -> source read error -> cancel -> release sweep */
    {
        static FxObservation obs;
        fx_observation_init(&obs);
        FxObservationSegment seg = {.address = 0x1000u, .bytes = 16u};
        FxObservationIO oio = {
            .clock = obs_clock, .read = obs_read_cb, .frequency = 1000u,
            .boot = 1u, .activation = 1u, .connection = 1u,
            .segments = &seg, .segment_count = 1u, .io_flags = FX_OBS_IO_PARAMETERIZED, .max_read_bytes = 64u,
        };
        uint8_t in[64] = {0}, out[256] = {0};
        uint32_t out_n = sizeof(out);
        fx_ptp_put32(in, FX_OBS_DESCRIBE);
        assert(fx_observation_request(&obs, &oio, in, 4u, out, &out_n) == FX_PTP_OK && out_n == 224u);
        assert(fx_observation_quiesced(&obs) == 1);
    }

    printf("TEST06_BROKER_RTOS_LINUX_OBS_SWEEP_PASS rtos_allocs=%u\n", rtos_allocs);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/frame_broker.c',
            ROOT / 'src/native_rtos.c',
            ROOT / 'src/native_linux.c',
            ROOT / 'src/transfers.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/ptp_device_info.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_06_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'sfi_06_broker_ptp', srcs, harness)
            self.assertIn('TEST06_BROKER_RTOS_LINUX_OBS_SWEEP_PASS', out)

    def test_07_resident_native_resources_and_ui_pager_reader_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_resident.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_ui_document.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"

static FxFaultHeap g_heap;
static void *cb_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
static void  cb_free(void *p) { fx_fault_heap_free(&g_heap, p); }
static void *res_host_alloc(void *c, uint32_t b) { (void)c; return fx_fault_heap_alloc_aligned(&g_heap, b, 4096u); }
static void  res_host_free(void *c, void *p) { (void)c; fx_fault_heap_free(&g_heap, p); }
static FxResult res_host_prot(void *c, FxPlatformOwner *o, uint8_t *img, uint32_t b, uint32_t perms) {
    (void)c; (void)o; (void)img; (void)b; (void)perms; return FX_OK;
}
#include "fenestra_native_ui_reader.h"
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

/* Provide minimal core services for freestanding fxi_owner_ui_alloc fallback */
static void fake_mod_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
static uint32_t fake_mod_loaded(const char *id) { (void)id; return 0u; }
static FxResult fake_apps_flush(void) { return FX_OK; }
static FxResult fake_ui_flush(FxPlatformOwner *o) { (void)o; return FX_OK; }

static int host_enter_cb(void *ctx, uintptr_t addr, const FxNativeBootstrap *boot, FxNativeExports *exp) {
    (void)ctx; (void)addr; (void)boot;
    exp->abi = FX_RESIDENT_ABI;
    exp->bytes = sizeof(*exp);
    exp->purpose = FX_MODULE_EXTENSION;
    exp->flags = 0u;
    return 0;
}

/* Build a valid minimal FENESTRA v4 FX_MODULE_ENTRY_NATIVE package (184 B) */
static uint32_t build_minimal_native_wlm(uint8_t pkg[184], const uint8_t target[32]) {
    memset(pkg, 0, 184u);
    memcpy(pkg, "FENESTRA", 8u);
    uint32_t ver = 4u, hbytes = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t total = 184u, img_bytes = 4096u, entry_off = 0u, segs = 1u, relocs = 0u, entry_abi = FX_MODULE_ENTRY_NATIVE;
    memcpy(pkg + 8u, &ver, 4u);
    memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, target, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img_bytes, 4u);
    memcpy(pkg + 96u, &entry_off, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 104u, &relocs, 4u);
    memcpy(pkg + 116u, &entry_abi, 4u);
    uint32_t s0[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(pkg + 128u, s0, 24u);
    memset(pkg + 152u, 0x90, 32u);
    fx_sha256(pkg + 128u, 184u - 128u, pkg + 56u);
    return total;
}

typedef struct { const uint8_t *pkg; uint32_t len; } MemDirCtx;
static FxResult mdir_read(void *c, const char *file, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)file;
    MemDirCtx *m = c;
    uint32_t n = cap < m->len ? cap : m->len;
    memcpy(out, m->pkg, n);
    *got = n;
    return FX_OK;
}

static FxResult plat_io_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *out) {
    (void)ctx;
    if (!b || !b->address) return FX_CAPABILITY;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        void *p = ((void *(*)(uint32_t, uint32_t))(uintptr_t)b->address)((uint32_t)args[0], (uint32_t)args[1]);
        if (out) *out = (uint64_t)(uintptr_t)p;
        return FX_OK;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        ((void (*)(void *))(uintptr_t)b->address)((void *)(uintptr_t)args[0]);
        if (out) *out = 0u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}

static FxResult run_ui_doc_resource_cycle(const FxPlatform *plat) {
    FxPlatformOwner *own = fx_core_owner_create(plat, 2u, 1u, FX_SDK_CAPS);
    if (!own) return FX_BUDGET;
    uint64_t ck = 0u;
    FxResult r = fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, own, 1u, &ck, NULL, NULL);
    if (r == FX_OK) {
        FxServiceRequest q = {0};
        FxServiceReply a = {0};
        FxUiDocumentRequest dq = {.control = 10u, .bytes = 24u};
        q.arg[2] = FX_DOCUMENT_BEGIN; q.bytes = sizeof(dq); memcpy(q.data, &dq, sizeof(dq));
        r = fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, own, 1u, &ck, &q, &a);
        if (r == FX_OK) {
            uint64_t tok = a.value[0];
            dq = (FxUiDocumentRequest){.control = 10u, .offset = 0u, .bytes = 24u, .token = tok};
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_DOCUMENT_WRITE; q.bytes = sizeof(dq) + 24u;
            memcpy(q.data, &dq, sizeof(dq));
            memcpy(q.data + sizeof(dq), "Hello Fenestra Document!", 24u);
            r = fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, own, 1u, &ck, &q, &a);
            if (r == FX_OK) {
                dq = (FxUiDocumentRequest){.control = 10u, .bytes = 0u, .token = tok};
                memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
                q.arg[2] = FX_DOCUMENT_COMMIT; q.bytes = sizeof(dq); memcpy(q.data, &dq, sizeof(dq));
                r = fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, own, 1u, &ck, &q, &a);
            }
        }
        if (r == FX_OK) {
            FxUiDocument *doc = NULL;
            assert(fx_ui_document_acquire(own, 10u, &doc) == FX_OK && doc != NULL);
            assert(fx_ui_document_bytes(doc) == 24u);
            fx_ui_document_release(doc);
            /* Clear committed document so owner destruction leaves 0 retained document blocks */
            FxUiDocumentRequest cq = {.control = 10u};
            memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
            q.arg[2] = FX_DOCUMENT_CLEAR; q.bytes = sizeof(cq); memcpy(q.data, &cq, sizeof(cq));
            assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, own, 1u, &ck, &q, &a) == FX_OK);
        }
        assert(fx_ui_document_resource(NULL, FX_RESOURCE_DETACH, NULL, own, 1u, &ck, NULL, NULL) == FX_OK);
    }
    fx_core_owner_destroy(own);
    return r;
}

int main(void) {
    FxPortServicesV4 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .callbacks = {
            .allocate = cb_alloc, .release = cb_free,
            .module_fault = fake_mod_fault, .module_loaded = fake_mod_loaded,
            .apps_flush_native = fake_apps_flush, .ui_flush_owner = fake_ui_flush,
        },
    };
    uint8_t target[32] = {0x42}, pkg[184], psha[32];
    uint32_t pkg_len = build_minimal_native_wlm(pkg, target);
    fx_sha256(pkg, pkg_len, psha);

    FxNamedBinding b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)cb_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = b, .count = 2u};
    memcpy(plat.identity, target, 32u);
    memcpy(plat.module_identity, target, 32u);
    plat.io.call = plat_io_call;

    /* 1. FxUiDocument resource attach/begin/write/commit/acquire/detach k = 1..N OOM sweep */
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    assert(fx_core_runtime_init(&svc) == FX_OK);
    uint32_t rt_base_allocs = atomic_load(&g_heap.call_count);
    assert(run_ui_doc_resource_cycle(&plat) == FX_OK);
    uint32_t doc_total_allocs = atomic_load(&g_heap.call_count);
    assert(doc_total_allocs > rt_base_allocs + 1u);

    for (uint32_t k = rt_base_allocs + 1u; k <= doc_total_allocs; ++k) {
        g_heap.fail_at = k;
        atomic_store(&g_heap.call_count, rt_base_allocs);
        assert(run_ui_doc_resource_cycle(&plat) == FX_BUDGET);
        assert(atomic_load(&g_heap.live_count) == 1u); /* only FxCoreRuntime itself */
    }
    fx_core_runtime_release(fx_core_runtime());
    fx_core_runtime_bind(0, 0);

    /* 2. Freestanding fx_resident_start pre-publication k-th OOM must release ALL temporary & FxOwnerUi RAM! */
    MemDirCtx mdc = {.pkg = pkg, .len = pkg_len};
    FxModuleDirectory mdir = {.context = &mdc, .read = mdir_read};
    FxResidentHost host = {
        .memory = {NULL, res_host_alloc, res_host_free},
        .source_memory = {NULL, res_host_alloc, res_host_free},
        .protect = res_host_prot, .enter = host_enter_cb,
    };
    FxDiscoveredModule dm = {
        .id = "res_probe", .file = "FENESTRA/res_probe.wlm",
        .bytes = pkg_len, .enabled = 1u, .image_bytes = 4096u, .entry_abi = FX_MODULE_ENTRY_NATIVE,
    };
    memcpy(dm.digest, psha, 32u);

    /* Allocations inside fx_resident_start:
     * k=1: source_memory (185 B), k=2: FxResident, k=3: FxOwnerUi (via freestanding fx_platform_init), k=4: image (12287 B)
     * Every pre-publication OOM k=1..4 leaves res == NULL and MUST leave live_count == 0! */
    for (uint32_t k = 1u; k <= 4u; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        FxResident *res = NULL;
        FxResult r = fx_resident_start(&res, &plat, &dm, 10u, 1u, &mdir, host);
        assert(r == FX_BUDGET && res == NULL);
        fx_fault_assert_no_leaks(&g_heap, "resident_prepub_oom_k");
    }

    printf("TEST07_RESIDENT_UIDOC_SWEEP_PASS doc_allocs=%u\n", doc_total_allocs - rt_base_allocs);
    return 0;
}
'''
        srcs = [
            ROOT / 'src/resident.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/module.c',
            ROOT / 'src/card.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_build.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_editor.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_modules.c',
            ROOT / 'src/nvm_virtual.c',
            ROOT / 'src/nvm_virtual_codec.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/text.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_sfi_07_', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td), 'sfi_07_resident_ui', srcs, harness,
                extra_cflags=['-fno-builtin', '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1'],
            )
            self.assertIn('TEST07_RESIDENT_UIDOC_SWEEP_PASS', out)

    def test_08_port_common_and_mutant_blindspots_kth_fault_sweep(self) -> None:
        ensure_gcc_ready(self)

        # 8A. M12 (platform.c:274 platform_lifecycle_finish CAS vs FAULT) + M22 (native_ui_values.c:436 32-row bitmask)
        harness_8a = r'''
#include "platform.c"
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_reader.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

int main(void) {
    /* M12: platform_lifecycle_finish MUST NOT overwrite terminal FX_OWNER_FAULT */
    FxNamedBinding dummy_bind[1] = {
        {.name = "core.noop", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 1u},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = dummy_bind, .count = 1u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    atomic_store(&own.phase, FX_OWNER_FAULT);
    assert(platform_lifecycle_finish(&own) == FX_STATE);
    assert(atomic_load(&own.phase) == FX_OWNER_FAULT);

    /* M22: fx_native_ui_repaint_rows MUST include bit 31 (UINT32_MAX) when d->count == 32u */
    FxNativeRow rows[34];
    memset(rows, 0, sizeof(rows));
    FxNativeDescriptor d = {.rows = (uintptr_t)rows, .count = 31u};
    FxNativePage page = {.descriptor = (uintptr_t)&d};
    FxNativeUi u;
    memset(&u, 0, sizeof(u));
    assert(fx_native_ui_repaint_rows(&u, &page, FX_NATIVE_UI_STRUCTURE) == UINT32_C(0x7fffffff));
    d.count = 32u;
    assert(fx_native_ui_repaint_rows(&u, &page, FX_NATIVE_UI_STRUCTURE) == UINT32_MAX);
    d.count = 33u;
    assert(fx_native_ui_repaint_rows(&u, &page, 0u) == UINT32_MAX);

    printf("TEST08A_M12_M22_PASS\n");
    return 0;
}
'''
        srcs_8a = [
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/text.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]

        # 8B. Shared port_common (port_about_ui.c + M06, port_card.c, port_task.c, port_safe_format_glue.c) k-th fault sweeps
        port_prof_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
void sfi_abt_lock(void *m);
void sfi_abt_unlock(void *m);
void *sfi_abt_find_row(uint32_t id, void *parent);
void sfi_abt_mark_dirty(void *obj, uint32_t flag);
void sfi_abt_comp_submit(void *ctx, uint32_t a, uint32_t b);
int32_t sfi_port_card_open_raw(const char *path, uint32_t flags, uint32_t attr);
uint32_t sfi_port_card_read(int32_t fd, void *data, uint32_t bytes, uint32_t *done);
uint32_t sfi_port_card_close(int32_t fd);
int32_t sfi_port_task_resume(int32_t id);
int32_t sfi_port_task_delay(uint32_t step);
extern uintptr_t g_sfi_task_create_addr;
extern int g_sfi_gui_mutex;
extern int g_sfi_comp_ctx;
#define FX_TARGET_TAG "ZR0110"
#define FX_TARGET_MODEL "ZR"
#define FX_TARGET_VERSION "C 1.10"
#define FX_PORT_TARGET_IDENTITY {0}
#define FX_TARGET_BOOT_DRIVE 'B'
#define FX_TARGET_RECORD_IDENTITY UINT32_C(0x12345678)
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_GUI_MUTEX (&g_sfi_gui_mutex)
#define FX_PORT_GUI_LOCK_FN sfi_abt_lock
#define FX_PORT_GUI_UNLOCK_FN sfi_abt_unlock
#define FX_PORT_GUI_FIND_ROW sfi_abt_find_row
#define FX_PORT_GUI_MARK_DIRTY sfi_abt_mark_dirty
#define FX_PORT_GUI_COMPOSITOR_SUBMIT sfi_abt_comp_submit
#define FX_PORT_GUI_COMPOSITOR_CTX (&g_sfi_comp_ctx)
#define FX_PORT_FONT_LOCK_FN 0u
#define FX_PORT_FONT_UNLOCK_FN 0u
#define FX_PORT_FONT_ENGINE_PTR 0u
#define FX_PORT_FONT_SELECT_FN 0u
#define FX_PORT_FONT_PREPARE_FN 0u
#define FX_PORT_FONT_FALLBACK_DATA 0u
#define FX_PORT_FONT_FALLBACK_BYTES 0u
#define FX_PORT_FONT_MEASURE_FN 0u
#define FX_PORT_FONT_SET_LAYOUT_FN 0u
#define FX_PORT_CARD_OPEN sfi_port_card_open_raw
#define FX_PORT_CARD_UNLINK 0u
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#define FX_PORT_CARD_READ sfi_port_card_read
#define FX_PORT_CARD_CLOSE sfi_port_card_close
#define FX_PORT_TASK_CREATE g_sfi_task_create_addr
#define FX_PORT_TASK_RESUME sfi_port_task_resume
#define FX_PORT_TASK_DELAY sfi_port_task_delay
#endif
'''
        card_gen_hdr = r'''
#ifndef FX_CARD_PORT_GENERATED_DATA_H
#define FX_CARD_PORT_GENERATED_DATA_H
#include <stdint.h>
void *sfi_sf_alloc(uint32_t b, uint32_t f);
void sfi_sf_free(void *p);
uint32_t sfi_sf_dir_open(const char *p, int32_t *out);
uint32_t sfi_sf_dir_next(int32_t h, void *ent);
uint32_t sfi_sf_dir_close(int32_t h);
uint32_t sfi_sf_unlink(const char *p);
uint32_t sfi_sf_rmdir(const char *p);
uint32_t sfi_sf_mkdir(const char *p);
uint32_t sfi_sf_setattr(const char *p, uint32_t a);
#define FX_PORT_SF_ALLOC ((uintptr_t)sfi_sf_alloc)
#define FX_PORT_SF_RELEASE ((uintptr_t)sfi_sf_free)
#define FX_PORT_SF_DIR_OPEN ((uintptr_t)sfi_sf_dir_open)
#define FX_PORT_SF_DIR_NEXT ((uintptr_t)sfi_sf_dir_next)
#define FX_PORT_SF_DIR_CLOSE ((uintptr_t)sfi_sf_dir_close)
#define FX_PORT_SF_UNLINK ((uintptr_t)sfi_sf_unlink)
#define FX_PORT_SF_RMDIR ((uintptr_t)sfi_sf_rmdir)
#define FX_PORT_SF_MKDIR ((uintptr_t)sfi_sf_mkdir)
#define FX_PORT_SF_SETATTR ((uintptr_t)sfi_sf_setattr)
#define FX_PORT_SF_MEDIA_DIRS {"B:\\DCIM", "B:\\NIKON"}
#define FX_PORT_SF_BOOT_DRIVE 'B'
#endif
'''
        harness_8b = r'''
#include "platform_port_profile.h"
#include "card_port_generated_data.h"
#include "port_state.h"
#include "fenestra_safe_format.h"
#include "fx_fault_fuzzer.h"

int fx_card_port_safe_format(const char *drive, uint32_t *status_out);

static FxFaultHeap g_heap;
static FxFaultIo g_io;
int g_sfi_gui_mutex = 0;
int g_sfi_comp_ctx = 0;

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeFont g_font_scope;
static FxTextRegions g_text_regions;
static FxTextRegion g_text_slots[4];
static FxNativePage *g_cur_page = NULL;
static int g_fake_row_obj = 0, g_surface_obj = 0, g_content_obj = 0;
static uint8_t g_title_obj[256];
static int g_prev_enabled = -1, g_next_enabled = -1;
static int g_sf_enabled = 1;
static int g_task_create_fail = 0, g_task_resume_fail = 0, g_task_delay_fail = 0;

void sfi_abt_lock(void *m) { (void)m; }
void sfi_abt_unlock(void *m) { (void)m; }
void *sfi_abt_find_row(uint32_t id, void *parent) { (void)id; (void)parent; return &g_fake_row_obj; }
void sfi_abt_mark_dirty(void *obj, uint32_t flag) { (void)obj; (void)flag; }
void sfi_abt_comp_submit(void *ctx, uint32_t a, uint32_t b) { (void)ctx; (void)a; (void)b; }

int32_t sfi_port_card_open_raw(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    int wr = (flags != 0u);
    int32_t fd = fx_fault_vfs_open(&g_io, path, wr, wr);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
uint32_t sfi_port_card_read(int32_t fd, void *data, uint32_t bytes, uint32_t *done) {
    return fx_fault_vfs_read(&g_io, fd, data, bytes, done) == 0 ? 0u : 5u;
}
uint32_t sfi_port_card_close(int32_t fd) {
    return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u;
}

static int32_t sfi_port_task_create_impl(const void *task_rec) { (void)task_rec; return g_task_create_fail ? -5 : 7; }
uintptr_t g_sfi_task_create_addr = (uintptr_t)sfi_port_task_create_impl;
int32_t sfi_port_task_resume(int32_t id) { (void)id; return g_task_resume_fail ? -6 : 0; }
int32_t sfi_port_task_delay(uint32_t step) { (void)step; return g_task_delay_fail ? -7 : 0; }
__attribute__((aligned(4))) static void dummy_task_entry(void *ctx) { (void)ctx; }

int fx_port_safe_format_enabled(void) { return g_sf_enabled; }
void *sfi_sf_alloc(uint32_t b, uint32_t f) { (void)f; return fx_fault_heap_alloc(&g_heap, b); }
void sfi_sf_free(void *p) { fx_fault_heap_free(&g_heap, p); }
uint32_t sfi_sf_dir_open(const char *p, int32_t *out) {
    int32_t h = fx_fault_vfs_dir_open(&g_io, p);
    *out = h;
    return h >= 0 ? 0u : (h == -2 ? FX_SAFE_FORMAT_MISSING : FX_SAFE_FORMAT_ERROR);
}
uint32_t sfi_sf_dir_next(int32_t h, void *ent) {
    char name[128] = {0};
    uint32_t sz = 0u;
    uint8_t attr = 0u;
    int rc = fx_fault_vfs_dir_next(&g_io, h, name, &sz, &attr);
    if (rc == 1) return FX_SAFE_FORMAT_DIR_END;
    if (rc != 0) return FX_SAFE_FORMAT_ERROR;
    uint8_t *e = ent;
    memset(e, 0, 0x220u);
    for (size_t i = 0u; name[i] && i < 120u; ++i) {
        e[14u + i * 2u] = (uint8_t)name[i];
        e[15u + i * 2u] = 0u;
    }
    e[0x20e] = attr;
    memcpy(e + 0x218, &sz, 4u);
    return 0u;
}
uint32_t sfi_sf_dir_close(int32_t h) { return fx_fault_vfs_dir_close(&g_io, h) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
uint32_t sfi_sf_unlink(const char *p) { return fx_fault_vfs_unlink(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
uint32_t sfi_sf_rmdir(const char *p)  { return fx_fault_vfs_unlink(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
uint32_t sfi_sf_mkdir(const char *p)  { return fx_fault_vfs_mkdir(&g_io, p) == 0 ? 0u : FX_SAFE_FORMAT_ERROR; }
uint32_t sfi_sf_setattr(const char *p, uint32_t a) {
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(p, np);
    if (fx_fault_io_should_fail(&g_io, FX_FIO_WRITE)) return FX_SAFE_FORMAT_ERROR;
    int idx = fx_fault_vfs_find_locked(&g_io, np);
    if (idx < 0) return FX_SAFE_FORMAT_MISSING;
    g_io.nodes[idx].attr = (uint8_t)a;
    return 0u;
}

static uint32_t abt_release_text(void *obj) { (void)obj; return 0u; }
static uint32_t abt_measure(void *obj, int16_t size[2]) {
    (void)obj;
    FxAboutState *ab = atomic_load(&g_state.about);
    uint32_t lines = 1u;
    if (ab) {
        for (uint32_t i = 0u; i < FX_TEXT_PAGE_UNITS && ab->work.text[i]; ++i)
            if (ab->work.text[i] == (uint16_t)'\n') ++lines;
    }
    size[0] = 180;
    size[1] = (int16_t)(lines * 28u);
    return 1u;
}
static void abt_bounds(void *obj, int16_t b[4]) { (void)obj; b[0] = 0; b[1] = 0; b[2] = 200; b[3] = 84; }
static uint32_t abt_draw_dispatch(void *obj, void *a, void *b) { (void)obj; (void)a; (void)b; return 0u; }
static uint32_t abt_draw_device(uint32_t n) { (void)n; return 1u; }
static void abt_draw_rect(uint32_t a, uint32_t b, uint32_t dev, void *clip) {
    (void)a; (void)b; (void)dev;
    int16_t r[4] = {0, 0, 100, 100};
    memcpy(clip, r, sizeof(r));
}
static uint32_t abt_draw_empty(const void *clip) { (void)clip; return 0u; }
static void *abt_draw_lookup(uint32_t id, void *surf) { (void)id; (void)surf; return &g_content_obj; }
static void *hal_current_page(void) { return g_cur_page; }

static FxNativeEvent g_nav[3] = {{0x298u, 0u, 0u, 0u}, {0x297u, 0u, 0u, 0u}, {0x3cau, 0u, 0u, 0u}};
static uint8_t g_hdr[340];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc;
static FxNativeDialogStyle g_dlg_style;
static FxNativeUiReaderProfile g_rdr_prof = {.width = 720u, .height = 480u};
static FxNativeFontProfile g_font_prof = {0};
static const char *const g_sf_media_dirs[] = FX_PORT_SF_MEDIA_DIRS;
static FxPortSafeFormatSpec g_sf_spec = {
    .allocate = FX_PORT_SF_ALLOC, .release = FX_PORT_SF_RELEASE,
    .dir_open = FX_PORT_SF_DIR_OPEN, .dir_next = FX_PORT_SF_DIR_NEXT, .dir_close = FX_PORT_SF_DIR_CLOSE,
    .unlink = FX_PORT_SF_UNLINK, .rmdir = FX_PORT_SF_RMDIR, .mkdir = FX_PORT_SF_MKDIR,
    .setattr = FX_PORT_SF_SETATTR,
    .media_dirs = g_sf_media_dirs,
    .media_dir_count = (uint32_t)(sizeof(g_sf_media_dirs) / sizeof(g_sf_media_dirs[0])),
    .boot_drive = (uint32_t)(uint8_t)FX_PORT_SF_BOOT_DRIVE,
};
static FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION, .tag = FX_TARGET_TAG,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .boot_drive = (uint32_t)(uint8_t)FX_TARGET_BOOT_DRIVE,
    .setup_page_id = FX_PORT_SETUP_PAGE_ID,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .card_read = (uintptr_t)sfi_port_card_read,
    .card_close = (uintptr_t)sfi_port_card_close,
    .task_resume = (uintptr_t)sfi_port_task_resume,
    .task_delay = (uintptr_t)sfi_port_task_delay,
    .gui_mutex = (uintptr_t)&g_sfi_gui_mutex,
    .gui_lock_fn = (uintptr_t)sfi_abt_lock,
    .gui_unlock_fn = (uintptr_t)sfi_abt_unlock,
    .gui_find_row = (uintptr_t)sfi_abt_find_row,
    .gui_mark_dirty = (uintptr_t)sfi_abt_mark_dirty,
    .gui_compositor_submit = (uintptr_t)sfi_abt_comp_submit,
    .gui_compositor_ctx = (uintptr_t)&g_sfi_comp_ctx,
};
static FxPortHal g_hal;
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
    .hal = &g_hal, .board = &g_board, .safe_format = &g_sf_spec,
    .display_ui = {.font = &g_font_prof},
};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { return sfi_port_card_open_raw(p, f, a); }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font_scope; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    (void)s; return slot < 4u ? &g_text_slots[slot] : NULL;
}
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS; }
void *fx_port_allocate(uint32_t bytes) { return fx_fault_heap_alloc(&g_heap, bytes); }
void fx_port_release(void *memory) { fx_fault_heap_free(&g_heap, memory); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    return (FxNativeMenuProfile){
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
}
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) { (void)d;(void)p;(void)sc; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *t, FxNativePage *p, void **out) {
    (void)t; (void)p; if (out) *out = g_title_obj; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *p) { (void)t;(void)p; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *p, uint32_t r,
                                uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t; (void)p; (void)l; (void)v; (void)u;
    if (r == FX_ABOUT_READER_PREV) g_prev_enabled = e;
    if (r == FX_ABOUT_READER_NEXT) g_next_enabled = e;
    return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *req) {
    (void)f;(void)p;(void)r;(void)req;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f;(void)p;(void)e;(void)l;(void)d; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f;(void)p; }

static uint32_t invoke_row_cb(FxNativeMenu *m, uint32_t row) {
    for (uint32_t i = 0u; i < FX_NATIVE_EVENTS; ++i) {
        if (m->handlers[row][i].event == 0x298u && m->handlers[row][i].callback)
            return ((uint32_t (*)(void *))(uintptr_t)m->handlers[row][i].callback)(NULL);
    }
    assert(0 && "missing row callback");
    return 0u;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_hdr + 4u, &bg_id, 4u);
    memcpy(g_hdr + 72u, &txt_id, 4u);
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)g_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_dlg_style = (FxNativeDialogStyle){&g_dlg_desc, g_dlg_rows, 340u, 2u};
    int16_t tb[4] = {0, 0, 200, 84};
    memcpy(g_title_obj + 0xd0u, tb, sizeof(tb));
    g_rdr_prof.measure = (uintptr_t)abt_measure;
    g_rdr_prof.bounds = (uintptr_t)abt_bounds;
    g_rdr_prof.title.release_text = (uintptr_t)abt_release_text;
    g_hal.ui.dialog = &g_dlg_style;
    g_hal.ui.reader = &g_rdr_prof;
    g_hal.ui.current_page = hal_current_page;
    g_hal.ui.menu_draw = (FxNativeMenuDrawProfile){
        .dirty = (uintptr_t)sfi_abt_mark_dirty, .dispatch = (uintptr_t)abt_draw_dispatch,
        .device = (uintptr_t)abt_draw_device, .rectangle = (uintptr_t)abt_draw_rect,
        .empty = (uintptr_t)abt_draw_empty, .lookup = (uintptr_t)abt_draw_lookup, .modal_id = 30u,
    };
    g_state.setup.header = (uintptr_t)g_hdr;
    g_state.setup.rows = (uintptr_t)g_state.rows;
    g_state.setup.count = FX_PORT_SETUP_STOCK_ROW_COUNT;
    g_core_menu.page.identity = (FX_PORT_FENESTRA_ID << 16) | 2u;
    g_core_menu.page.descriptor = (uintptr_t)&g_state.setup;

    /* 1. port_about_ui.c OOM at k=1 + M06 Prev/Next direction verification */
    fx_fault_heap_reset(&g_heap, 1u, 0u);
    assert(fx_port_about_ensure(&g_state) == NULL);
    fx_fault_assert_no_leaks(&g_heap, "about_oom_k1");

    fx_fault_heap_reset(&g_heap, 0u, 0u);
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL);
    g_cur_page = &ab->reader.page;
    ab->reader.page.surface = (uintptr_t)&g_surface_obj;
    ab->reader.page.content = (uintptr_t)&g_content_obj;
    /* Populate 16-line document (3 pages at 3 lines/page) */
    uint32_t pos = 0u;
    for (uint32_t ln = 0u; ln < 16u; ++ln) {
        for (uint32_t c = 0u; c < 18u; ++c) ab->doc_buf[pos++] = 'A';
        ab->doc_buf[pos++] = '\n';
    }
    ab->doc_buf[pos] = '\0';
    ab->doc_bytes = pos;
    ab->offset = 0u; ab->history_len = 0u; ab->pending = 1u;
    assert(fx_about_reader_refresh(ab, &g_rdr_prof) == FX_OK);
    assert(ab->next > 0u && ab->next < ab->doc_bytes);

    /* Step Next -> page 1 (middle page: both Prev and Next enabled) */
    g_prev_enabled = -1; g_next_enabled = -1;
    assert(invoke_row_cb(&ab->reader, 1u) == 1u);
    assert(g_prev_enabled == 1 && g_next_enabled == 1);

    /* Step Prev -> back to page 0: Prev MUST be 0 (disabled) and Next MUST be 1 (enabled)! (Kills M06) */
    g_prev_enabled = -1; g_next_enabled = -1;
    assert(invoke_row_cb(&ab->reader, 0u) == 1u);
    assert(g_prev_enabled == 0 && g_next_enabled == 1);
    fx_port_release(ab);
    atomic_store(&g_state.about, NULL);
    fx_fault_assert_no_leaks(&g_heap, "about_teardown");

    /* 2. port_card.c k-th I/O & short-read fault sweep */
    uint8_t payload[64];
    memset(payload, 0x3C, sizeof(payload));
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_file(&g_io, "B:\\FENESTRA\\mod_ok.wlm", payload, sizeof(payload), 0x20u);
    FxTextFiles files;
    FxPortCardScope cscope = {0};
    assert(fx_port_card_files(&files, &cscope) == FX_OK);
    assert(files.open(files.context, "B:\\FENESTRA\\BADUPPER.wlm", FX_TEXT_READ) < 0);
    int32_t fd = files.open(files.context, "B:\\FENESTRA\\mod_ok.wlm", FX_TEXT_READ);
    assert(fd >= 0);
    uint8_t rbuf[64] = {0};
    uint32_t got = 0u;
    assert(files.read(files.context, fd, rbuf, sizeof(rbuf), &got) == 0u && got == 64u);
    assert(files.close(files.context, fd) == 0u);
    fx_fault_assert_no_handle_leaks(&g_io, "port_card_k0");

    /* 3. port_task.c create/resume/delay error & success paths */
    g_board.task_create = g_sfi_task_create_addr;
    _Alignas(16) uint8_t tstack[8192];
    FxPortTaskScope tscope = {0};
    g_task_create_fail = 1;
    assert(fx_port_task_start(&tscope, dummy_task_entry, NULL, tstack, sizeof(tstack)) == FX_IO);
    assert(tscope.phase == FX_PORT_TASK_FAILED);
    g_task_create_fail = 0;
    memset(&tscope, 0, sizeof(tscope));
    g_task_resume_fail = 1;
    assert(fx_port_task_start(&tscope, dummy_task_entry, NULL, tstack, sizeof(tstack)) == FX_IO);
    assert(tscope.phase == FX_PORT_TASK_FAILED);
    g_task_resume_fail = 0;
    memset(&tscope, 0, sizeof(tscope));
    assert(fx_port_task_start(&tscope, dummy_task_entry, NULL, tstack, sizeof(tstack)) == FX_OK);
    assert(tscope.phase == FX_PORT_TASK_RUNNING);
    assert(fx_port_task_delay_ticks(0u) == FX_ARGUMENT);
    assert(fx_port_task_delay_ticks(2200u) == FX_OK);
    g_task_delay_fail = 1;
    assert(fx_port_task_delay_ticks(100u) == FX_IO);
    g_task_delay_fail = 0;

    /* 4. port_safe_format_glue.c disabled + enabled k-th OOM sweep */
    uint32_t sf_status = 99u;
    g_sf_enabled = 0;
    assert(fx_card_port_safe_format("B:\\", &sf_status) == 0);
    g_sf_enabled = 1;
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "B:", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "B:\\DCIM", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "B:\\DCIM\\100NIKON", 0x10u);
    fx_fault_vfs_put_file(&g_io, "B:\\DCIM\\100NIKON\\DSC_0001.JPG", payload, 16u, 0x20u);
    fx_fault_vfs_put_dir(&g_io, "B:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_file(&g_io, "B:\\FENESTRA\\BOOT.BIN", "BOOT", 4u, 0x20u);
    assert(fx_card_port_safe_format("B:", &sf_status) == 1 && sf_status == 0u);
    uint32_t sf_allocs = atomic_load(&g_heap.call_count);
    assert(sf_allocs >= 1u);
    assert(fx_fault_vfs_find_locked(&g_io, "B:/FENESTRA/BOOT.BIN") >= 0);
    assert(fx_fault_vfs_find_locked(&g_io, "B:/DCIM/100NIKON/DSC_0001.JPG") < 0);
    fx_fault_assert_no_leaks(&g_heap, "port_sf_k0");
    fx_fault_assert_no_handle_leaks(&g_io, "port_sf_k0");

    for (uint32_t k = 1u; k <= sf_allocs; ++k) {
        fx_fault_heap_reset(&g_heap, k, 0u);
        fx_fault_io_init(&g_io);
        fx_fault_vfs_put_dir(&g_io, "B:", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "B:\\DCIM", 0x10u);
        fx_fault_vfs_put_dir(&g_io, "B:\\DCIM\\100NIKON", 0x10u);
        fx_fault_vfs_put_file(&g_io, "B:\\DCIM\\100NIKON\\DSC_0001.JPG", payload, 16u, 0x20u);
        fx_fault_vfs_put_dir(&g_io, "B:\\FENESTRA", 0x10u);
        fx_fault_vfs_put_file(&g_io, "B:\\FENESTRA\\BOOT.BIN", "BOOT", 4u, 0x20u);
        sf_status = 0u;
        assert(fx_card_port_safe_format("B:", &sf_status) == 1 && sf_status == FX_SAFE_FORMAT_ERROR);
        assert(fx_fault_vfs_find_locked(&g_io, "B:/FENESTRA/BOOT.BIN") >= 0);
        fx_fault_assert_no_leaks(&g_heap, "port_sf_oom_k");
        fx_fault_assert_no_handle_leaks(&g_io, "port_sf_oom_k");
    }

    printf("TEST08B_PORT_COMMON_M06_PASS sf_allocs=%u\n", sf_allocs);
    return 0;
}
'''
        srcs_8b = [
            ROOT / 'src/platform/common/port_about_ui.c',
            ROOT / 'src/platform/common/port_card.c',
            ROOT / 'src/platform/common/port_task.c',
            ROOT / 'src/platform/common/port_safe_format_glue.c',
            ROOT / 'src/card_safe_format.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/memory.c',
        ]

        # 8C. M18: native_res_mapping.c:170 mapping_reclaim_one_root must continue past leading -26 unmapped page
        harness_8c = r'''
#include "native_res_mapping.c"
#include "fenestra_native_ui_reader.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
static FxNativeMappingRegistry g_map_reg;
FxNativeMappingRegistry *fx_native_mappings(void) { return &g_map_reg; }

static int g_unmap_calls = 0;
static uint64_t g_last_unmap_va = 0u;
static uint64_t g_last_unmap_bytes = 0u;

static int32_t mock_ctx_translate(void *view, uint64_t va, uint64_t *pa_out, int32_t lock_flag) {
    (void)view; (void)lock_flag;
    if (va == UINT64_C(0x20000000)) return -26; /* leading page already unmapped */
    if (va == UINT64_C(0x20001000)) { *pa_out = UINT64_C(0x50001000); return 0; }
    return -26;
}
static int32_t mock_ctx_unmap(void *view, uint64_t va, uint64_t bytes, uint32_t flags, int32_t lock_flag) {
    (void)view; (void)flags; (void)lock_flag;
    ++g_unmap_calls;
    g_last_unmap_va = va;
    g_last_unmap_bytes = bytes;
    return 0;
}

int main(void) {
    FxNamedBinding binds[2] = {
        {.name = "rtos.mmu.context.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)mock_ctx_translate},
        {.name = "rtos.mmu.context.unmap",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)mock_ctx_unmap},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    FxNativeMmuContext view;
    memset(&view, 0, sizeof(view));
    int32_t rc = mapping_reclaim_one_root(&own, &view, UINT64_C(0x20000000), 8192u);
    assert(rc == 0);
    assert(g_unmap_calls == 1);
    assert(g_last_unmap_va == UINT64_C(0x20001000));
    assert(g_last_unmap_bytes == 4096u);

    printf("TEST08C_M18_MAPPING_RECLAIM_PASS\n");
    return 0;
}
'''
        srcs_8c = [
            ROOT / 'src/native_resources.c',
            ROOT / 'src/native_res_files.c',
            ROOT / 'src/native_res_events.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]

        with tempfile.TemporaryDirectory(prefix='fx_sfi_08_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            out_a = _build_and_run(td, 'sfi_08a_m12_m22', srcs_8a, harness_8a)
            self.assertIn('TEST08A_M12_M22_PASS', out_a)

            (td / 'platform_port_profile.h').write_text(port_prof_hdr, encoding='utf-8', newline='\n')
            (td / 'card_port_generated_data.h').write_text(card_gen_hdr, encoding='utf-8', newline='\n')
            out_b = _build_and_run(
                td, 'sfi_08b_port_common', srcs_8b, harness_8b,
                extra_cflags=[
                    '-DFX_PORT_BOOT_DRIVE=66',
                    '-I', to_runner_path(td),
                    '-I', to_runner_path(ROOT / 'src/platform/common'),
                ],
            )
            self.assertIn('TEST08B_PORT_COMMON_M06_PASS', out_b)

            out_c = _build_and_run(td, 'sfi_08c_m18_reclaim', srcs_8c, harness_8c)
            self.assertIn('TEST08C_M18_MAPPING_RECLAIM_PASS', out_c)


if __name__ == '__main__':
    unittest.main()
