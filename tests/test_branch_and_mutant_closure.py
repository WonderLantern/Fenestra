"""Targeted Branch & Unbiased-Mutant Closure Suite (Engine 3A).

Compiles real unmodified Fenestra C11 translation units under GCC
``-Wall -Wextra -Werror`` + ASan/UBSan (and AArch64 ``clang`` + Unicorn for
``port_common`` EL1 modules), closing branch and boundary blind spots exposed by
``host/run_auto_mutation_sweep.py`` across all 12 highest-risk subsystems:
  - ``src/core_port.c`` & ``src/core_runtime.c``
  - ``src/card_port_install.c``
  - ``src/nvm_virtual.c`` & ``src/nvm_virtual_codec.c``
  - ``src/card_safe_format.c``, ``src/startup.c`` & ``src/startup_service.c``
  - ``src/frame_broker.c``, ``src/nor_redirect.c``, ``src/nor_redirect_spans.c`` & ``src/native_linux.c``
  - ``src/platform/common/port_{lifecycle,loader,menu_ui}.c``
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))
TMP_ROOT = default_tmp_root()


def _find_llvm_tool(name: str) -> str | None:
    return shutil.which(name)


def _build_and_run(
    td: Path,
    name: str,
    sources: list[Path],
    c_src: str,
    extra_cflags: list[str] | None = None,
    extra_inc: list[Path] | None = None,
    use_asan: bool = True,
    disable_uar: bool = False,
) -> str:
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    san = ['-fsanitize=address,undefined'] if use_asan else ['-fsanitize=undefined']
    inc_args: list[str] = []
    for inc in (extra_inc or []):
        inc_args.extend(['-I', to_runner_path(inc)])
    inc_args.extend([
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
    ])
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        *san, '-fno-omit-frame-pointer',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-Wall', '-Wextra', '-Werror',
        *(extra_cflags or []),
        *inc_args,
        to_runner_path(c_file),
        *(to_runner_path(s) for s in sources),
        '-pthread', '-o', to_runner_path(exe_file),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    if not use_asan:
        prefix = ['env', 'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1']
    elif disable_uar:
        prefix = [
            'env',
            'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1:detect_stack_use_after_return=0',
            'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1',
        ]
    else:
        prefix = asan_exec_prefix()
    res = run_cmd([*prefix, to_runner_path(exe_file)], capture_output=True, text=True, timeout=180)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class BranchAndMutantClosureTests(unittest.TestCase):
    def test_01_core_port_and_runtime_branches(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_boot_control.h"
#include "fenestra_native_title.h"
#include "fenestra_sha256.h"
#include "internal/core_runtime_internal.h"
#include "internal/platform_ui_internal.h"

/* Minimal link stubs for unreferenced UI/platform destroy hooks */
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

static int dummy_exp_fn(void) { return 7; }
const FxCoreExport fx_core_exports[9] = {
    {UINT64_C(0x10), (const void *)((uintptr_t)dummy_exp_fn + 0u)},
    {UINT64_C(0x20), (const void *)((uintptr_t)dummy_exp_fn + 1u)},
    {UINT64_C(0x30), (const void *)((uintptr_t)dummy_exp_fn + 2u)},
    {UINT64_C(0x40), (const void *)((uintptr_t)dummy_exp_fn + 3u)},
    {UINT64_C(0x50), (const void *)((uintptr_t)dummy_exp_fn + 4u)},
    {UINT64_C(0x60), (const void *)((uintptr_t)dummy_exp_fn + 5u)},
    {UINT64_C(0x70), (const void *)((uintptr_t)dummy_exp_fn + 6u)},
    {UINT64_C(0x80), (const void *)((uintptr_t)dummy_exp_fn + 7u)},
    {UINT64_C(0x90), (const void *)((uintptr_t)dummy_exp_fn + 8u)},
};
const uint32_t fx_core_export_count = 9u;
extern const uint32_t fx_core_abi_descriptor[25];

static uint32_t ref_ieee_crc32(const uint8_t *data, size_t len, uint32_t init_inv) {
    uint32_t c = init_inv;
    for (size_t i = 0u; i < len; ++i) {
        c ^= data[i];
        for (int b = 0; b < 8; ++b)
            c = (c >> 1u) ^ ((c & 1u) ? UINT32_C(0xEDB88320) : 0u);
    }
    return c;
}

static size_t g_rt_live = 0u;
static void *g_last_alloc = NULL;
static FxCoreRuntime *g_race_winner_rt = NULL;
static const FxPortServicesV4 *g_race_winner_svc = NULL;
static void *rt_cb_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    void *p = NULL;
    if (posix_memalign(&p, 16u, bytes ? bytes : 16u) != 0) return NULL;
    memset(p, 0, bytes ? bytes : 16u);
    ++g_rt_live;
    g_last_alloc = p;
    if (g_race_winner_rt) {
        FxCoreRuntime *w = g_race_winner_rt;
        g_race_winner_rt = NULL;
        fx_core_runtime_bind(w, g_race_winner_svc);
    }
    return p;
}
static void rt_cb_free(void *p) {
    if (p) {
        assert(g_rt_live > 0u);
        --g_rt_live;
        free(p);
    }
}
static void rt_cb_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
static uint32_t rt_cb_loaded(const char *id) { (void)id; return 1u; }
static FxResult rt_cb_apps_flush(void) { return FX_OK; }
static FxResult rt_cb_ui_flush(FxPlatformOwner *o) { (void)o; return FX_OK; }

/* Boot IO harness for fx_universal_core_start */
static size_t g_boot_live = 0u;
static uint8_t *g_port_blob = NULL;
static uint32_t g_port_blob_len = 0u;
static int g_open_fail = 0;

static void *b_alloc(void *c, uint32_t b) {
    (void)c;
    void *p = calloc(1u, b ? b : 1u);
    if (p) ++g_boot_live;
    return p;
}
static void b_free(void *c, void *p) {
    (void)c;
    if (p) {
        assert(g_boot_live > 0u);
        --g_boot_live;
        free(p);
    }
}
static FxCardMountState b_mount(void *c) { (void)c; return FX_CARD_MOUNT_READY; }
static int32_t b_open(void *c, const char *p, uint32_t m) {
    (void)c; (void)p; (void)m;
    if (g_open_fail) return -5;
    return 1;
}
static uint32_t b_read_pos = 0u;
static uint32_t b_read(void *c, int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    (void)c; (void)fd;
    uint32_t rem = (b_read_pos < g_port_blob_len) ? (g_port_blob_len - b_read_pos) : 0u;
    uint32_t take = n < rem ? n : rem;
    if (take) memcpy(dst, g_port_blob + b_read_pos, take);
    b_read_pos += take;
    *got = take;
    return 0u;
}
static uint32_t b_close(void *c, int32_t fd) { (void)c; (void)fd; b_read_pos = 0u; return 0u; }
static FxResult b_wait(void *c, uint32_t ms) { (void)c; (void)ms; return FX_OK; }
static uint64_t b_now(void *c) { (void)c; static uint64_t t = 10u; t += 1000u; return t; }
static FxResult b_copy(uint32_t s, const void *d, uint32_t b) { (void)s; (void)d; (void)b; return FX_OK; }
static FxResult b_prot(uintptr_t base, uint32_t rx, uint32_t rw) { (void)base; (void)rx; (void)rw; return FX_OK; }

static void build_valid_port_image(uint8_t **out_buf, uint32_t *out_len,
                                   const uint8_t app_sha[32], const uint8_t abi_sha[32],
                                   uint32_t rw_mem_bytes, uint64_t import_hash0) {
    const uint32_t rx_bytes = 4096u;
    const uint32_t rw_file_bytes = 64u;
    const uint32_t reloc_off = rx_bytes + rw_file_bytes;
    const uint32_t reloc_cnt = 4u;
    const uint32_t total_file = reloc_off + reloc_cnt * 4u;
    uint8_t *img = (uint8_t *)calloc(1u, total_file);
    assert(img != NULL);

    FxCorePort hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = FX_CORE_PORT_MAGIC;
    hdr.abi = FX_CORE_PORT_ABI;
    hdr.header_bytes = sizeof(FxCorePort);
    memcpy(hdr.application, app_sha, 32u);
    memcpy(hdr.core_abi, abi_sha, 32u);
    hdr.rx_bytes = rx_bytes;
    hdr.rw_file_bytes = rw_file_bytes;
    hdr.rw_mem_bytes = rw_mem_bytes;
    hdr.reloc_offset = reloc_off;
    hdr.reloc_count = reloc_cnt;
    hdr.core_import_count = import_hash0 ? 1u : 0u;
    hdr.core_import_hashes_offset = import_hash0 ? 256u : 0u;
    hdr.core_iat_offset = import_hash0 ? rx_bytes : 0u;
    hdr.install = 160u;
    hdr.attach = 164u;
    hdr.dispatch = 168u;
    hdr.services = 512u;
    memcpy(img, &hdr, sizeof(hdr));

    if (import_hash0) {
        memcpy(img + 256u, &import_hash0, 8u);
    }

    FxPortServicesV4 svc;
    memset(&svc, 0, sizeof(svc));
    svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = sizeof(svc);
    memcpy(img + 512u, &svc, sizeof(svc));

    uint32_t rslots[4] = {
        (uint32_t)offsetof(FxCorePort, install),
        (uint32_t)offsetof(FxCorePort, attach),
        (uint32_t)offsetof(FxCorePort, dispatch),
        (uint32_t)offsetof(FxCorePort, services),
    };
    memcpy(img + reloc_off, rslots, sizeof(rslots));
    hdr.crc32 = fx_core_port_crc32(img, total_file);
    memcpy(img, &hdr, sizeof(hdr));
    *out_buf = img;
    *out_len = total_file;
}

int main(void) {
    /* 1. Exact 114-byte ("FXPORT-ABI-v4:" + 25 LE u32 words) ABI digest verification */
    uint8_t got_abi[32], want_abi[32], raw114[114];
    memcpy(raw114, "FXPORT-ABI-v4:", 14u);
    for (uint32_t i = 0u; i < 25u; ++i) {
        uint32_t v = fx_core_abi_descriptor[i];
        raw114[14u + i * 4u + 0u] = (uint8_t)(v & 0xFFu);
        raw114[14u + i * 4u + 1u] = (uint8_t)((v >> 8u) & 0xFFu);
        raw114[14u + i * 4u + 2u] = (uint8_t)((v >> 16u) & 0xFFu);
        raw114[14u + i * 4u + 3u] = (uint8_t)((v >> 24u) & 0xFFu);
    }
    fx_sha256(raw114, 114u, want_abi);
    fx_core_port_abi_digest(got_abi);
    assert(memcmp(got_abi, want_abi, 32u) == 0);

    /* 2. fx_core_port_crc32 NULL, < sizeof(FxCorePort), == sizeof(FxCorePort), and external IEEE CRC-32 */
    uint8_t sample[sizeof(FxCorePort)];
    for (size_t i = 0u; i < sizeof(sample); ++i) sample[i] = (uint8_t)(i * 7u + 3u);
    assert(fx_core_port_crc32(NULL, (uint32_t)sizeof(FxCorePort)) == 0u);
    assert(fx_core_port_crc32(sample, (uint32_t)sizeof(FxCorePort) - 1u) == 0u);
    uint32_t c_exact = fx_core_port_crc32(sample, (uint32_t)sizeof(FxCorePort));
    uint32_t c_ref = ref_ieee_crc32(sample, 12u, UINT32_C(0xFFFFFFFF));
    c_ref = ~ref_ieee_crc32(sample + 16u, sizeof(FxCorePort) - 16u, c_ref);
    assert(c_exact == c_ref && c_exact != 0u);

    /* 3. fx_core_port_validate boundaries: NULL/short/oversize, exact PIE_MAX rw_mem_bytes, IAT bounds */
    uint8_t app_sha[32];
    memset(app_sha, 0xA5, sizeof(app_sha));
    uint8_t *good_img = NULL;
    uint32_t good_len = 0u;
    build_valid_port_image(&good_img, &good_len, app_sha, want_abi, 64u, UINT64_C(0x50));
    assert(fx_core_port_validate(NULL, good_len, app_sha, want_abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(good_img, good_len, NULL, want_abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(good_img, good_len, app_sha, NULL) == FX_ARGUMENT);
    assert(fx_core_port_validate(good_img, (uint32_t)sizeof(FxCorePort) + 7u, app_sha, want_abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(good_img, FX_CARD_READ_MAX + 1u, app_sha, want_abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(good_img, good_len, app_sha, want_abi) == FX_OK);
    free(good_img);

    /* Exact upper boundary rw_mem_bytes == FX_CARD_PIE_MAX_BYTES - rx_bytes must pass; +1 must fail FX_BOUNDS */
    uint8_t *max_img = NULL;
    uint32_t max_len = 0u;
    build_valid_port_image(&max_img, &max_len, app_sha, want_abi, FX_CARD_PIE_MAX_BYTES - 4096u, 0u);
    assert(fx_core_port_validate(max_img, max_len, app_sha, want_abi) == FX_OK);
    FxCorePort mhdr;
    memcpy(&mhdr, max_img, sizeof(mhdr));
    mhdr.rw_mem_bytes = (FX_CARD_PIE_MAX_BYTES - 4096u) + 1u;
    memcpy(max_img, &mhdr, sizeof(mhdr));
    mhdr.crc32 = fx_core_port_crc32(max_img, max_len);
    memcpy(max_img, &mhdr, sizeof(mhdr));
    assert(fx_core_port_validate(max_img, max_len, app_sha, want_abi) == FX_BOUNDS);

    /* Out-of-bounds core_import_hashes_offset must return FX_BOUNDS */
    mhdr.rw_mem_bytes = 64u;
    mhdr.core_import_count = 2u;
    mhdr.core_import_hashes_offset = 4096u - 8u; /* 2*8 = 16 > 4096 - 4088 */
    mhdr.core_iat_offset = 4096u;
    memcpy(max_img, &mhdr, sizeof(mhdr));
    mhdr.crc32 = fx_core_port_crc32(max_img, max_len);
    memcpy(max_img, &mhdr, sizeof(mhdr));
    assert(fx_core_port_validate(max_img, max_len, app_sha, want_abi) == FX_BOUNDS);
    free(max_img);

    /* 4. fx_core_port_resolve_iat binary search across all 9 indices + misses */
    uint64_t all_9[9] = {0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70, 0x80, 0x90};
    const void *resolved[9] = {0};
    assert(fx_core_port_resolve_iat(fx_core_exports, 9u, all_9, 9u, resolved) == FX_OK);
    for (uint32_t i = 0u; i < 9u; ++i)
        assert(resolved[i] == fx_core_exports[i].addr);
    uint64_t miss_mid = 0x55u;
    assert(fx_core_port_resolve_iat(fx_core_exports, 9u, &miss_mid, 1u, resolved) == FX_CAPABILITY);

    /* 5. fx_universal_core_start: failed IAT / live validation MUST release allocated port buffer,
     *    and failed card read MUST record non-OK error at STAGE_PORT_READ! */
    _Alignas(64) uint8_t ctrl_page[256] = {0};
    _Alignas(4096) uint8_t core_img[8192] = {0};
    FxCardBootIO bio = {
        .context = NULL,
        .mount_state = b_mount,
        .clock_ms = b_now,
        .wait_ms = b_wait,
        .allocate = b_alloc,
        .release = b_free,
        .progress = NULL,
        .files = {.open = b_open, .read = b_read, .write = NULL, .close = b_close},
        .missing_file_error = 2u,
    };
    FxCardPayloadBoot boot;
    memset(&boot, 0, sizeof(boot));
    boot.abi = FX_CARD_PAYLOAD_ABI;
    boot.bytes = sizeof(boot);
    boot.io = &bio;
    boot.copy = b_copy;
    boot.application = app_sha;
    boot.target = "ZRC110";
    boot.arena_address = 0x401A0000u;
    boot.capacity = 0x50000u;
    boot.control_address = (uint64_t)(uintptr_t)ctrl_page;
    boot.alias_address = (uint64_t)(uintptr_t)ctrl_page;
    boot.boot_drive = 'A';
    boot.loader_flags = FX_CARD_BOOT_FLAG_PIE_DDR;
    boot.image_base = (uint64_t)(uintptr_t)core_img;
    boot.image_rx_bytes = 4096u;
    boot.image_mem_bytes = 8192u;
    boot.protect_rx = b_prot;

    /* (5a) Unresolved import hash 0xDEAD causes publish() failure -> raw buffer MUST be freed! */
    build_valid_port_image(&g_port_blob, &g_port_blob_len, app_sha, want_abi, 64u, UINT64_C(0xDEAD));
    g_open_fail = 0;
    fx_universal_core_start(&boot);
    assert(g_boot_live == 0u);
    uint32_t st_stage = *(uint32_t *)(ctrl_page + 20u);
    uint32_t st_err = *(uint32_t *)(ctrl_page + 24u);
    assert(st_stage == FX_BOOT_STAGE_PORT_VALIDATE && st_err == FX_CAPABILITY);
    free(g_port_blob);
    g_port_blob = NULL;

    /* (5b) Card open failure leaves stage at FX_BOOT_STAGE_PORT_READ and records non-OK error */
    memset(ctrl_page, 0, sizeof(ctrl_page));
    g_open_fail = 1;
    fx_universal_core_start(&boot);
    st_stage = *(uint32_t *)(ctrl_page + 20u);
    st_err = *(uint32_t *)(ctrl_page + 24u);
    assert(st_stage == FX_BOOT_STAGE_PORT_READ && st_err != FX_OK);

    /* 6. src/core_runtime.c: 16B zero-slack alignment, CAS race release, bus teardown, text slot bounds */
    FxPortServicesV4 rtsvc;
    memset(&rtsvc, 0, sizeof(rtsvc));
    rtsvc.abi = FX_PORT_SERVICES_ABI;
    rtsvc.bytes = sizeof(rtsvc);
    rtsvc.callbacks.allocate = rt_cb_alloc;
    rtsvc.callbacks.release = rt_cb_free;
    rtsvc.callbacks.module_fault = rt_cb_fault;
    rtsvc.callbacks.module_loaded = rt_cb_loaded;
    rtsvc.callbacks.apps_flush_native = rt_cb_apps_flush;
    rtsvc.callbacks.ui_flush_owner = rt_cb_ui_flush;

    fx_core_runtime_bind(NULL, NULL);
    int owned = 0;
    FxCoreRuntime *rt = fx_core_runtime_acquire(&rtsvc, &owned);
    assert(rt != NULL && owned == 1);
    /* When raw is 16B-aligned, ((raw + 15) & ~15) MUST equal raw (not raw + 16)! */
    assert((void *)rt == rt->raw_alloc);
    assert(fx_core_text_region_slot(0u) != NULL);
    assert(fx_core_text_region_slot(FX_CORE_TEXT_SLOT_COUNT - 1u) != NULL);
    assert(fx_core_text_region_slot(FX_CORE_TEXT_SLOT_COUNT) == NULL);

    FxPlatformOwner *ow = fx_core_owner_create(NULL, 1u, 1u, 0u);
    assert(ow != NULL && ow->ui != NULL);
    assert((void *)ow == ow->ui->owner_raw_alloc);
    fx_core_owner_destroy(ow);

    /* Exercise module bus lazy init + NULL-callback rt_map_allocate + CAS race release */
    FxModuleBus *bus = fx_core_module_bus();
    assert(bus != NULL);
    FxIndexMemory bmem = {0};
    assert(fx_module_bus_memory(bus, &bmem) == FX_OK && bmem.allocate != NULL);
    rtsvc.callbacks.allocate = NULL;
    assert(bmem.allocate(bmem.context, 32u) == NULL);
    rtsvc.callbacks.allocate = rt_cb_alloc;
    /* Test teardown_runtime_bus when rt->services is NULL: must NOT crash on NULL svc! */
    void *bus_raw = (void *)bus;
    void *rt_raw = rt->raw_alloc;
    rt->services = NULL;
    fx_core_runtime_release(rt);
    rt_cb_free(bus_raw);
    rt_cb_free(rt_raw);
    assert(g_rt_live == 0u);

    /* NULL-services lazy bus init calls rt_map_allocate(NULL, ...) -> must return NULL cleanly */
    FxCoreRuntime bare_rt;
    memset(&bare_rt, 0, sizeof(bare_rt));
    fx_core_runtime_bind(&bare_rt, NULL);
    assert(fx_core_module_bus() == NULL);
    fx_core_runtime_bind(NULL, NULL);

    /* CAS race loss in fx_core_runtime_acquire MUST release losing allocation (src/core_runtime.c:79) */
    FxCoreRuntime winner_rt;
    memset(&winner_rt, 0, sizeof(winner_rt));
    g_race_winner_rt = &winner_rt;
    g_race_winner_svc = &rtsvc;
    owned = 1;
    FxCoreRuntime *got_rt = fx_core_runtime_acquire(&rtsvc, &owned);
    assert(got_rt == &winner_rt && owned == 0);
    assert(g_rt_live == 0u);
    fx_core_runtime_bind(NULL, NULL);
    printf("CORE_PORT_RUNTIME_BRANCHES_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'closure_core_port_rt',
                [
                    ROOT / 'src' / 'core_port.c',
                    ROOT / 'src' / 'core_runtime.c',
                    ROOT / 'src' / 'card_payload.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                    ROOT / 'src' / 'module_bus.c',
                    ROOT / 'src' / 'slot_pool.c',
                    ROOT / 'src' / 'accounting.c',
                    ROOT / 'src' / 'platform.c',
                    ROOT / 'src' / 'platform_bindings.c',
                    ROOT / 'src' / 'binding_store.c',
                    ROOT / 'src' / 'platform_ui_store.c',
                    ROOT / 'src' / 'platform_ui_events.c',
                    ROOT / 'src' / 'ui_document.c',
                    ROOT / 'src' / 'text.c',
                    ROOT / 'src' / 'module_manager.c',
                    ROOT / 'src' / 'observation.c',
                    ROOT / 'src' / 'transfers.c',
                ],
                c_src,
                extra_cflags=['-DFX_UNIVERSAL_CORE=1'],
            )
            self.assertIn('CORE_PORT_RUNTIME_BRANCHES_OK', out)

    def test_03_nvm_virtual_and_codec_branches(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_nvm_virtual.h"
#include "internal/nvm_virtual_codec.h"

static uint32_t ref_crc32_ieee(const uint8_t *buf, size_t len, uint32_t c) {
    for (size_t i = 0u; i < len; ++i) {
        c ^= buf[i];
        for (int b = 0; b < 8; ++b)
            c = (c >> 1u) ^ ((c & 1u) ? UINT32_C(0xEDB88320) : 0u);
    }
    return c;
}

typedef struct {
    char path[64];
    uint8_t data[256];
    uint32_t len;
    int exists;
} VFile;

static VFile g_vf[8];
static int g_fd0_used = 0;
static int g_fd0_fidx = -1;
static uint32_t g_fd0_pos = 0u;
static int g_mkdir_d2_fail = 0;
static int g_unlink_fail_at = 0;
static int g_unlink_calls = 0;
static char g_last_probe_open[64];
static FxNvmVirtualStore *g_race_store = NULL;
static int g_trigger_clear_in_now = 0;

static void *v_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void v_free(void *p) { free(p); }

static int v_find(const char *p, int create) {
    for (int i = 0; i < 8; ++i)
        if (g_vf[i].path[0] && strcmp(g_vf[i].path, p) == 0) return i;
    if (!create) return -1;
    for (int i = 0; i < 8; ++i) {
        if (!g_vf[i].path[0]) {
            strncpy(g_vf[i].path, p, 63u);
            return i;
        }
    }
    return -1;
}

/* Deliberately returns fd == 0 (valid non-negative FD!) to kill `fd < 0` -> `fd <= 0`! */
static int32_t v_open(const char *p, uint32_t fl, uint32_t at) {
    (void)at;
    if (strstr(p, "FXCHK.0") != NULL) {
        strncpy(g_last_probe_open, p, sizeof(g_last_probe_open) - 1u);
    }
    int wr = (fl != 0u);
    int idx = v_find(p, wr);
    if (idx < 0 || (!wr && !g_vf[idx].exists))
        return (int32_t)UINT32_C(0x80000010);
    if (wr) {
        g_vf[idx].exists = 1;
        g_vf[idx].len = 0u;
    }
    assert(!g_fd0_used);
    g_fd0_used = 1;
    g_fd0_fidx = idx;
    g_fd0_pos = 0u;
    return 0; /* fd == 0! */
}

static uint32_t v_read(int32_t fd, void *buf, uint32_t b, uint32_t *got) {
    if (fd != 0 || !g_fd0_used) return 5u;
    VFile *f = &g_vf[g_fd0_fidx];
    uint32_t rem = (g_fd0_pos < f->len) ? (f->len - g_fd0_pos) : 0u;
    uint32_t n = b < rem ? b : rem;
    if (n) memcpy(buf, f->data + g_fd0_pos, n);
    g_fd0_pos += n;
    *got = n;
    return 0u;
}

static uint32_t v_write(int32_t fd, const void *buf, uint32_t b, uint32_t *put, void *r) {
    (void)r;
    if (fd != 0 || !g_fd0_used) return 5u;
    VFile *f = &g_vf[g_fd0_fidx];
    memcpy(f->data + g_fd0_pos, buf, b);
    g_fd0_pos += b;
    f->len = g_fd0_pos;
    *put = b;
    return 0u;
}

static uint32_t v_close(int32_t fd) {
    if (fd != 0 || !g_fd0_used) return 5u;
    g_fd0_used = 0;
    return 0u;
}

static uint32_t v_unlink(const char *p) {
    if (strstr(p, "B_07.") != NULL) {
        ++g_unlink_calls;
        if (g_unlink_fail_at > 0 && g_unlink_calls == g_unlink_fail_at) return 5u;
    }
    int idx = v_find(p, 0);
    if (idx < 0 || !g_vf[idx].exists) return UINT32_C(0x80000010);
    g_vf[idx].exists = 0;
    return 0u;
}

static uint32_t v_mkdir(const char *p) {
    if (g_mkdir_d2_fail && strlen(p) > strlen("A:\\FENESTRA\\NVM"))
        return 1u; /* force nvm_prepare_dir FXCHK.0 probe path! */
    return 0u;
}

static uint64_t v_now_ms(void) {
    if (g_trigger_clear_in_now && g_race_store) {
        g_trigger_clear_in_now = 0;
        /* Simulate concurrent fx_nvm_virtual_clear freeing slot buffer between lock_leave and lock_enter! */
        assert(fx_nvm_virtual_clear(g_race_store, NULL, 0u) == FX_OK);
    }
    return 1234u;
}

int main(void) {
    /* 1. Codec boundaries: NULL hdr, NULL payload with non-zero bytes, non-NULL payload with 0 bytes,
     *    external IEEE 802.3 CRC-32 check, and drive 'A'..'Z' boundary in fx_nvm_virtual_path */
    uint8_t sha[32];
    memset(sha, 0x3C, sizeof(sha));
    uint8_t pay[16] = {'0', '1', '2', '3', '4', '5', '6', '7', '8', '9', 'A', 'B', 'C', 'D', 'E', 'F'};
    assert(fx_nvm_virtual_crc32(NULL, pay, 16u) == 0u);

    FxNvmRecordHeader hdr;
    fxi_nvm_encode_header(&hdr, 0x07u, 3u, 0u, sha, pay, 16u);
    uint32_t ref_c = ref_crc32_ieee((const uint8_t *)&hdr, offsetof(FxNvmRecordHeader, crc32), UINT32_C(0xFFFFFFFF));
    ref_c = ~ref_crc32_ieee(pay, 16u, ref_c);
    assert(hdr.crc32 == ref_c);

    uint32_t c_null_pay = fx_nvm_virtual_crc32(&hdr, NULL, 16u);
    uint32_t c_zero_len = fx_nvm_virtual_crc32(&hdr, pay, 0u);
    uint32_t ref_hdr_only = ~ref_crc32_ieee((const uint8_t *)&hdr, offsetof(FxNvmRecordHeader, crc32), UINT32_C(0xFFFFFFFF));
    assert(c_null_pay == ref_hdr_only);
    assert(c_zero_len == ref_hdr_only);
    assert(fxi_nvm_crc32_step(0x12345678u, NULL, 4u) == 0x12345678u);
    assert(fxi_nvm_crc32_step(0x12345678u, pay, 0u) == 0x12345678u);
    assert(fxi_nvm_validate_header(NULL, 0x07u, 16u, sha) == FX_ARGUMENT);
    assert(fxi_nvm_validate_header(&hdr, 0x07u, 16u, NULL) == FX_ARGUMENT);
    assert(fxi_nvm_validate_header(&hdr, 0x07u, 16u, sha) == FX_OK);

    char pbuf[64] = {0};
    assert(fx_nvm_virtual_path('A', "0123af", 0x01u, 0u, pbuf) == 1);
    assert(fx_nvm_virtual_path('Z', "abcdef", 0x1234u, 1u, pbuf) == 1);
    assert(strcmp(pbuf, "Z:\\FENESTRA\\NVM\\ABCDEF\\B_1234.1") == 0);
    assert(fx_nvm_virtual_path('@', "abcdef", 0x01u, 0u, pbuf) == 0);
    assert(fx_nvm_virtual_path('[', "abcdef", 0x01u, 0u, pbuf) == 0);

    /* 2. fx_nvm_virtual_activate argument rejection + stale slots[slot_count] guard + fd == 0 + mkdir probe */
    FxNvmVirtualIO io = {
        .allocate = v_alloc, .release = v_free,
        .open = v_open, .read = v_read, .write = v_write,
        .close = v_close, .unlink = v_unlink, .mkdir = v_mkdir, .now_ms = v_now_ms,
        .drive = 'A', .tag6 = "AB12CD",
    };
    memcpy(io.target_sha256, sha, 32u);

    FxNvmVirtualStore st;
    memset(&st, 0, sizeof(st));
    assert(fx_nvm_virtual_activate(NULL, &io, NULL, 0u) == FX_ARGUMENT);
    assert(fx_nvm_virtual_activate(&st, NULL, NULL, 0u) == FX_ARGUMENT);
    FxNvmVirtualIO bad_io = io;
    bad_io.drive = '[';
    assert(fx_nvm_virtual_activate(&st, &bad_io, NULL, 0u) == FX_ARGUMENT);
    bad_io = io;
    memcpy(bad_io.tag6, "GGGGGG", 6u);
    assert(fx_nvm_virtual_activate(&st, &bad_io, NULL, 0u) == FX_ARGUMENT);

    /* Pre-poison st.slots[0] before activate(spec_count=0) to prove find_slot_locked stops strictly at < slot_count */
    uint8_t fake_data[8] = "POISON!";
    st.slots[0].block_id = 0x55u;
    st.slots[0].valid = 1u;
    st.slots[0].bytes = 8u;
    st.slots[0].data = fake_data;
    g_mkdir_d2_fail = 1;
    memset(g_last_probe_open, 0, sizeof(g_last_probe_open));
    assert(fx_nvm_virtual_activate(&st, &io, NULL, 0u) == FX_OK);
    assert(strcmp(g_last_probe_open, "A:\\FENESTRA\\NVM\\AB12CD\\FXCHK.0") == 0);
    assert(fx_nvm_virtual_status(&st, 1, 0) == FX_NVM_STATUS_VIRTUAL);
    uint8_t q8[8] = {0};
    assert(fx_nvm_virtual_read(&st, 0x55u, q8, 8u) == 0);
    st.slots[0].data = NULL;

    /* Write + flush using fd == 0, then reboot and confirm fd == 0 loads VALID */
    assert(fx_nvm_virtual_write(&st, 0x07u, pay, 16u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st, 2000u, 1) == FX_OK);

    /* Exercise 2-attempt concurrent clear() retry inside fx_nvm_virtual_write via now_ms hook! */
    g_race_store = &st;
    g_trigger_clear_in_now = 1;
    uint8_t pay2[16] = {'R', 'E', 'T', 'R', 'Y', '_', 'A', 'F', 'T', 'E', 'R', '_', 'C', 'L', 'R', '!'};
    assert(fx_nvm_virtual_write(&st, 0x07u, pay2, 16u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st, 3000u, 1) == FX_OK);
    free(st.slots[0].data);

    uint8_t ram7[16] = {0};
    FxNvmReplaySpec sp7 = {0x07u, 16u, (uintptr_t)ram7};
    FxNvmVirtualStore st2;
    memset(&st2, 0, sizeof(st2));
    g_mkdir_d2_fail = 0;
    assert(fx_nvm_virtual_activate(&st2, &io, &sp7, 1u) == FX_OK);
    assert(memcmp(ram7, pay2, 16u) == 0);

    /* Prove clear_one_block stream_crc loop validates non-empty payload in BOTH slots (.0 gen > .1 gen)
     * so older .1 is unlinked FIRST and survives torn 2nd unlink without resurrecting older .1! */
    uint8_t pay3[16] = {'N', 'E', 'W', 'E', 'R', '_', 'S', 'L', 'O', 'T', '_', 'Z', 'E', 'R', 'O', '!'};
    assert(fx_nvm_virtual_write(&st2, 0x07u, pay3, 16u) == 1);
    assert(fx_nvm_virtual_poll_flush(&st2, 4000u, 1) == FX_OK);
    /* Ensure .0 holds higher generation than .1 */
    if (st2.slots[0].active_slot != 0u) {
        uint8_t pay4[16] = {'N', 'E', 'W', 'E', 'S', 'T', '_', 'I', 'N', '_', 'S', 'L', 'O', 'T', '0', '!'};
        assert(fx_nvm_virtual_write(&st2, 0x07u, pay4, 16u) == 1);
        assert(fx_nvm_virtual_poll_flush(&st2, 5000u, 1) == FX_OK);
    }
    assert(st2.slots[0].active_slot == 0u);
    g_unlink_calls = 0;
    g_unlink_fail_at = 2; /* 1st unlink (older .1) succeeds; 2nd unlink (newer .0) fails! */
    assert(fx_nvm_virtual_clear(&st2, NULL, 0u) == FX_IO);
    g_unlink_fail_at = 0;
    int i_s0 = v_find("A:\\FENESTRA\\NVM\\AB12CD\\B_07.0", 0);
    int i_s1 = v_find("A:\\FENESTRA\\NVM\\AB12CD\\B_07.1", 0);
    assert(i_s0 >= 0 && g_vf[i_s0].exists == 1);
    assert(i_s1 >= 0 && g_vf[i_s1].exists == 0);
    free(st2.slots[0].data);

    printf("NVM_VIRTUAL_BRANCHES_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'closure_nvm',
                [
                    ROOT / 'src' / 'nvm_virtual.c',
                    ROOT / 'src' / 'nvm_virtual_codec.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('NVM_VIRTUAL_BRANCHES_OK', out)

    def test_04_safe_format_and_startup_branches(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_safe_format.h"
#include "fenestra_startup.h"
#include "fenestra_startup_service.h"

static uint32_t ref_crc32_60(const uint8_t p[64]) {
    uint32_t c = UINT32_MAX;
    for (uint32_t i = 0u; i < 60u; ++i) {
        c ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            c = (c >> 1u) ^ ((c & 1u) ? UINT32_C(0xEDB88320) : 0u);
    }
    return ~c;
}

/* Minimal Safe Format VFS for LFN space/0x1F, root trailing slash, and max-length root checks */
static int g_sf_stage = 0;
static char g_sf_unlinked[FX_SAFE_FORMAT_PATH_MAX];
static void *sf_a(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void sf_r(void *p) { free(p); }
static uint32_t sf_dopen(const char *p, int32_t *fd) {
    if (strstr(p, "FENESTRA") != NULL) { *fd = 1; return 0u; }
    if (strstr(p, "DCIM") != NULL) { *fd = 2; return 0u; }
    *fd = 3;
    return 0u;
}
static uint32_t sf_dnext(int32_t fd, void *raw_v) {
    uint8_t *raw = (uint8_t *)raw_v;
    memset(raw, 0, 0x220u);
    if (fd == 2 && g_sf_stage == 0) {
        /* UTF-16LE LFN containing space 0x20: "CLIP 01.MOV" (SFN raw[0] == 0) */
        const char *lfn = "CLIP 01.MOV";
        for (size_t i = 0u; lfn[i]; ++i) {
            raw[14u + i * 2u] = (uint8_t)lfn[i];
            raw[15u + i * 2u] = 0u;
        }
        raw[0x20e] = 0x20u;
        g_sf_stage = 1;
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t sf_dclose(int32_t fd) { (void)fd; return 0u; }
static uint32_t sf_unlink(const char *p) { strncpy(g_sf_unlinked, p, sizeof(g_sf_unlinked) - 1u); return 0u; }
static uint32_t sf_rmdir(const char *p) { (void)p; return 0u; }
static uint32_t sf_mkdir(const char *p) { (void)p; return 0u; }

/* Startup & StartupService programmable IO */
typedef struct {
    uint8_t slot[3][64];
    uint32_t len[3];
    int present[3];
    FxResult force_read_err;
    uint32_t read_calls;
    uint32_t remove_calls;
    uint32_t fail_remove_at;
    int short_create;
    FxStartupService *begin_sd_on_read_svc;
} SMem;
static SMem g_sm;

static FxResult sm_read(void *c, uint32_t id, uint8_t *d, uint32_t cap, uint32_t *b) {
    (void)c; (void)cap;
    ++g_sm.read_calls;
    if (g_sm.begin_sd_on_read_svc) {
        FxStartupService *sv = g_sm.begin_sd_on_read_svc;
        g_sm.begin_sd_on_read_svc = NULL;
        (void)fx_startup_service_begin_shutdown(sv);
    }
    if (g_sm.force_read_err != FX_OK) return g_sm.force_read_err;
    if (!g_sm.present[id]) return FX_EMPTY;
    *b = g_sm.len[id];
    memcpy(d, g_sm.slot[id], *b);
    return FX_OK;
}
static FxResult sm_create(void *c, uint32_t id, const uint8_t *d, uint32_t b) {
    (void)c;
    g_sm.present[id] = 1;
    g_sm.len[id] = g_sm.short_create ? 32u : b;
    memcpy(g_sm.slot[id], d, g_sm.len[id]);
    return FX_OK;
}
static FxResult sm_remove(void *c, uint32_t id) {
    (void)c;
    ++g_sm.remove_calls;
    if (g_sm.fail_remove_at && g_sm.remove_calls == g_sm.fail_remove_at) return FX_IO;
    if (!g_sm.present[id]) return FX_EMPTY;
    g_sm.present[id] = 0;
    return FX_OK;
}

static FxResult g_be_health = FX_OK;
static FxResult g_be_stop_rc = FX_OK;
static int g_be_activations = 0;
static uint64_t be_tok(void *c) { (void)c; return 99u; }
static FxResult be_act(void *c) { (void)c; ++g_be_activations; return FX_OK; }
static FxResult be_hlth(void *c) { (void)c; return g_be_health; }
static FxResult be_stp(void *c, uint32_t ep) { (void)c; (void)ep; return g_be_stop_rc; }

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8u); p[2] = (uint8_t)(v >> 16u); p[3] = (uint8_t)(v >> 24u);
}

int main(void) {
    /* 1. card_safe_format.c boundary tests */
    const char *const dirs_a[2] = {NULL, "A:\\DCIM\\"};
    assert(fx_safe_format_path_allowed(NULL, dirs_a, 2u) == 0);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\A_IMG.JPG", NULL, 2u) == 0);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\A_IMG.JPG", dirs_a, 2u) == 1);
    assert(fx_safe_format_path_allowed("a:/dcim/a..b/..hidden.jpg", dirs_a, 2u) == 1);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\SUB/..", dirs_a, 2u) == 0);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\SUB\\..\\X", dirs_a, 2u) == 0);
    assert(fx_safe_format_path_allowed("@:\\DCIM\\X.JPG", dirs_a, 2u) == 0);
    assert(fx_safe_format_path_allowed("[:\\DCIM\\X.JPG", dirs_a, 2u) == 0);

    const char *const dirs_z[1] = {"Z:\\DCIM/"};
    assert(fx_safe_format_path_allowed_drive("z:\\dcim\\Z_CLIP.MOV", 'z', dirs_z, 1u) == 1);
    assert(fx_safe_format_path_allowed_drive("A:\\DCIM\\Z_CLIP.MOV", 'Z', dirs_z, 1u) == 0);
    /* Drive root "A:\\" (plen == 3) MUST NOT strip trailing slash to "A:" and allow arbitrary root paths! */
    const char *const dirs_root_only[1] = {"A:\\"};
    assert(fx_safe_format_path_allowed("A:\\DCIM\\A_IMG.JPG", dirs_root_only, 1u) == 0);

    /* UTF-16LE LFN with space 0x20 + preceding root leaving '/' at w->scratch[7] before "A:\\DCIM" join_path! */
    const char *const dirs_slash[2] = {"A:\\ABCD/EFGH/LEAF", "A:\\DCIM/"};
    FxSafeFormatIO sfio = {
        .allocate = sf_a, .release = sf_r,
        .dir_open = sf_dopen, .dir_next = sf_dnext, .dir_close = sf_dclose,
        .unlink = sf_unlink, .rmdir = sf_rmdir, .mkdir = sf_mkdir,
        .media_dirs = dirs_slash, .media_dir_count = 2u, .boot_drive = 'A',
    };
    uint32_t sf_st = 99u;
    g_sf_stage = 0;
    memset(g_sf_unlinked, 0, sizeof(g_sf_unlinked));
    assert(fx_safe_format_handle(&sfio, "A:", &sf_st) == 1 && sf_st == 0u);
    assert(strcmp(g_sf_unlinked, "A:\\DCIM\\CLIP 01.MOV") == 0);

    /* Exact FX_SAFE_FORMAT_PATH_MAX - 1 (255) root path must succeed; 256 must fail FX_SAFE_FORMAT_ERROR! */
    char long_root[FX_SAFE_FORMAT_PATH_MAX + 4];
    memcpy(long_root, "A:\\M\\", 5u);
    memset(long_root + 5u, 'X', FX_SAFE_FORMAT_PATH_MAX - 6u);
    long_root[FX_SAFE_FORMAT_PATH_MAX - 1u] = '\0'; /* strlen == 255 == FX_SAFE_FORMAT_PATH_MAX - 1 */
    const char *const dirs_255[1] = {long_root};
    sfio.media_dirs = dirs_255;
    sfio.media_dir_count = 1u;
    sf_st = 99u;
    assert(fx_safe_format_handle(&sfio, "A:", &sf_st) == 1 && sf_st == 0u);

    memset(long_root + 5u, 'X', FX_SAFE_FORMAT_PATH_MAX - 5u);
    long_root[FX_SAFE_FORMAT_PATH_MAX] = '\0'; /* strlen == 256 == FX_SAFE_FORMAT_PATH_MAX */
    const char *const dirs_over[1] = {long_root};
    sfio.media_dirs = dirs_over;
    sf_st = 0u;
    assert(fx_safe_format_handle(&sfio, "A:", &sf_st) == 1 && sf_st == FX_SAFE_FORMAT_ERROR);

    /* 2. startup.c external IEEE CRC-32 vector, inspect state checks, equal-gen identical slots, foreign slot 1 */
    memset(&g_sm, 0, sizeof(g_sm));
    FxStartupIO sio = {NULL, sm_read, sm_create, sm_remove};
    assert(fx_startup_inspect(NULL, &sio) == FX_STATE);

    /* Hand-craft valid 64-byte FXCONF1 record using external reference IEEE 802.3 CRC-32 */
    uint8_t rec[64] = {0};
    memcpy(rec, "FXCONF1\0", 8u);
    put32(rec + 8u, 110u);  /* identity */
    put32(rec + 12u, 5u);   /* generation */
    put32(rec + 16u, FX_STARTUP_DEMO | FX_STARTUP_AUTO);
    put32(rec + 60u, ref_crc32_60(rec));
    memcpy(g_sm.slot[1], rec, 64u); g_sm.len[1] = 64u; g_sm.present[1] = 1;
    memcpy(g_sm.slot[2], rec, 64u); g_sm.len[2] = 64u; g_sm.present[2] = 1;

    FxStartup st;
    fx_startup_init_profile(&st, 0, 110u);
    assert(fx_startup_inspect(&st, &sio) == FX_OK);
    /* Equal generation identical records in slot 0 and slot 1 MUST keep slot == 0 (not >= flipping to 1)! */
    assert(st.slot == 0u && st.generation == 5u);
    /* Calling inspect again when phase == FX_STARTUP_READY must return FX_STATE (not FX_OK)! */
    assert(fx_startup_inspect(&st, &sio) == FX_STATE);

    /* Readback mismatch after create (r == FX_OK, bytes == 32 != 64) MUST return FX_INTEGRITY (not FX_OK)! */
    g_sm.short_create = 1;
    assert(fx_startup_configure(&st, &sio, FX_STARTUP_DEMO) == FX_INTEGRITY);
    g_sm.short_create = 0;

    /* Tied generation in CFG0 and CFG1 during fx_startup_reset MUST keep winner == 0 (delete CFG1 first)! */
    uint8_t rec_alt[64];
    memcpy(rec_alt, rec, 64u);
    put32(rec_alt + 16u, FX_STARTUP_DEMO); /* gen==5, different flags -> tied conflict */
    put32(rec_alt + 60u, ref_crc32_60(rec_alt));
    memcpy(g_sm.slot[1], rec, 64u); g_sm.len[1] = 64u; g_sm.present[1] = 1;
    memcpy(g_sm.slot[2], rec_alt, 64u); g_sm.len[2] = 64u; g_sm.present[2] = 1;
    g_sm.remove_calls = 0u;
    g_sm.fail_remove_at = 2u; /* 1st remove (CFG1) succeeds, 2nd remove (CFG0) fails! */
    assert(fx_startup_reset(&st, &sio, FX_STARTUP_DEMO) == FX_IO);
    g_sm.fail_remove_at = 0u;
    assert(g_sm.present[1] == 1 && g_sm.present[2] == 0);

    /* Foreign identity record in slot 1 (CFG1) MUST be rejected by fx_startup_reset with FX_INTEGRITY! */
    uint8_t foreign[64] = {0};
    memcpy(foreign, "FXCONF1\0", 8u);
    put32(foreign + 8u, 999u); /* foreign camera identity! */
    put32(foreign + 12u, 1u);
    put32(foreign + 16u, FX_STARTUP_DEMO);
    put32(foreign + 60u, ref_crc32_60(foreign));
    g_sm.present[1] = 0;
    memcpy(g_sm.slot[2], foreign, 64u); g_sm.len[2] = 64u; g_sm.present[2] = 1;
    assert(fx_startup_reset(&st, &sio, FX_STARTUP_DEMO) == FX_INTEGRITY);

    /* 3. startup_service.c: SL-37 progress-lease renewals, max_attempts limit, command bounds, health==FX_BUSY, shutdown */
    memset(&g_sm, 0, sizeof(g_sm));
    FxStartupService svc;
    FxStartupBackend be = {NULL, be_act, be_hlth, be_stp, be_tok};
    fx_startup_service_init(&svc, 110u, be);
    svc.io = sio;
    svc.max_attempts = 4u;

    /* Command bounds: FX_START_RESET accepted, FX_START_RESET + 1 rejected! */
    assert(fx_startup_service_request(&svc, FX_START_RESET + 1u) == FX_STATE);
    assert(fx_startup_service_request(&svc, 0u) == FX_STATE);

    /* SL-37 progress-lease renewal precision:
     * Attempt 1: FX_IO (initial failure: must NOT consume a renewal! renewals == 0)
     * Attempt 2: FX_IO (same error: renewals == 0, attempts == 2)
     * Attempt 3: FX_TIMEOUT (error changed at attempt 3 > limit/2 (2) -> renewal #1! attempts clamped to 2!)
     * Next tick (attempt 3 again): FX_STALE (error changed -> renewal #2! attempts clamped to 2!)
     * Next tick (attempt 3): FX_BUSY (error changed, but renewals == 2 cap reached -> NO 3rd renewal! attempts == 3)
     * Next tick (attempt 4 == limit): FX_IO -> automatic_attempted closes at limit!
     * 7th tick: read_calls MUST NOT increase past limit! */
    g_sm.force_read_err = FX_IO;
    fx_startup_service_tick(&svc);
    assert(svc.inspect_attempts == 1u && svc.progress_renewals == 0u);
    fx_startup_service_tick(&svc);
    assert(svc.inspect_attempts == 2u && svc.progress_renewals == 0u);

    g_sm.force_read_err = FX_TIMEOUT;
    fx_startup_service_tick(&svc);
    assert(svc.progress_renewals == 1u && svc.inspect_attempts == 2u);

    g_sm.force_read_err = FX_STALE;
    fx_startup_service_tick(&svc);
    assert(svc.progress_renewals == 2u && svc.inspect_attempts == 2u);

    g_sm.force_read_err = FX_BUSY;
    fx_startup_service_tick(&svc);
    assert(svc.progress_renewals == 2u && svc.inspect_attempts == 3u);

    g_sm.force_read_err = FX_IO;
    fx_startup_service_tick(&svc);
    assert(svc.inspect_attempts == 4u && svc.automatic_attempted == 1u);
    uint32_t reads_at_limit = g_sm.read_calls;
    fx_startup_service_tick(&svc);
    assert(g_sm.read_calls == reads_at_limit); /* strictly < limit, NOT <= limit! */

    /* FX_START_RESET on FX_INTEGRITY error clears config_error to 0 on success, and leaves non-zero on failure */
    memset(&g_sm, 0, sizeof(g_sm));
    fx_startup_service_init(&svc, 110u, be);
    svc.io = sio;
    g_sm.present[1] = 1; g_sm.len[1] = 12u; /* corrupt 12-byte CFG0 -> FX_INTEGRITY */
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.phase) == FX_STARTUP_IO_ERROR && atomic_load(&svc.error) == FX_INTEGRITY);
    atomic_store(&svc.config_error, 99u);
    assert(fx_startup_service_request(&svc, FX_START_RESET) == FX_OK);
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.config_error) == 0u && atomic_load(&svc.phase) == FX_STARTUP_READY);

    /* Shutdown when phase == FX_STARTUP_READY (not RUNNING!) must NOT unlink an external boot.flag! */
    g_sm.present[0] = 1; g_sm.len[0] = 64u;
    uint32_t ep = fx_startup_service_begin_shutdown(&svc);
    fx_startup_service_tick(&svc);
    assert(g_sm.present[0] == 1);
    fx_startup_service_end_cleanup(&svc, ep);

    /* Active RUNNING service: health() == FX_BUSY must NOT overwrite journal.error, and clean shutdown unlinks flag */
    memset(&g_sm, 0, sizeof(g_sm));
    memcpy(g_sm.slot[1], rec, 64u); g_sm.len[1] = 64u; g_sm.present[1] = 1;
    g_be_activations = 0;
    g_be_health = FX_BUSY;
    fx_startup_service_init(&svc, 110u, be);
    svc.io = sio;
    fx_startup_service_tick(&svc); /* arms & activates -> ARMED; health==FX_BUSY leaves error==FX_OK! */
    assert(g_be_activations == 1 && atomic_load(&svc.error) == FX_OK);
    assert(atomic_load(&svc.phase) == FX_STARTUP_ARMED);
    g_be_health = FX_OK;
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.phase) == FX_STARTUP_RUNNING);
    /* While backend.stop returns FX_BUSY, shutdown_done_epoch MUST NOT complete prematurely! */
    g_be_stop_rc = FX_BUSY;
    ep = fx_startup_service_begin_shutdown(&svc);
    fx_startup_service_tick(&svc);
    assert(fx_startup_service_shutdown_completed(&svc, ep) == 0);
    assert(g_sm.present[0] == 1);
    g_be_stop_rc = FX_OK;
    fx_startup_service_tick(&svc);
    assert(fx_startup_service_shutdown_completed(&svc, ep) == 1);
    assert(g_sm.present[0] == 0 && atomic_load(&svc.phase) == FX_STARTUP_STOPPED);

    /* (a) Attempt 1 FX_IO followed by attempt 2 FX_OK -> phase==READY must NOT increment progress_renewals!
     * (b) Concurrent begin_shutdown arriving during inspect() -> activate() MUST abort before writing boot.flag! */
    memset(&g_sm, 0, sizeof(g_sm));
    memcpy(g_sm.slot[1], rec, 64u); g_sm.len[1] = 64u; g_sm.present[1] = 1;
    g_be_activations = 0;
    fx_startup_service_init(&svc, 110u, be);
    svc.io = sio;
    g_sm.force_read_err = FX_IO;
    fx_startup_service_tick(&svc);
    assert(svc.inspect_attempts == 1u && svc.progress_renewals == 0u);
    g_sm.force_read_err = FX_OK;
    g_sm.begin_sd_on_read_svc = &svc;
    fx_startup_service_tick(&svc);
    assert(svc.progress_renewals == 0u);
    assert(g_be_activations == 0 && g_sm.present[0] == 0);
    assert(svc.journal.phase == FX_STARTUP_READY);

    printf("SAFE_FORMAT_STARTUP_BRANCHES_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'closure_sf_startup',
                [
                    ROOT / 'src' / 'card_safe_format.c',
                    ROOT / 'src' / 'startup.c',
                    ROOT / 'src' / 'startup_service.c',
                    ROOT / 'src' / 'startup_files.c',
                    ROOT / 'src' / 'capacity.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
            )
            self.assertIn('SAFE_FORMAT_STARTUP_BRANCHES_OK', out)

    def test_05_frame_broker_nor_redirect_and_linux_branches(self) -> None:
        ensure_gcc_ready(self)
        c_src = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "fenestra_frame_broker.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_title.h"
#include "fenestra_core_runtime.h"
#include "fenestra_sha256.h"
#include "fenestra_ptp.h"
#include "internal/nor_redirect_internal.h"

/* Required globals for FX_UNIVERSAL_CORE native_linux.c */
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
void fx_rtos_revoke(void) {}
char fx_core_boot_drive(void) { return 'A'; }

static uint32_t ref_crc32_bytes(const uint8_t *p, uint32_t n) {
    uint32_t c = UINT32_C(0xFFFFFFFF);
    for (uint32_t i = 0u; i < n; ++i) {
        c ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            c = (c >> 1u) ^ ((c & 1u) ? UINT32_C(0xEDB88320) : 0u);
    }
    return ~c;
}

/* Minimal NOR CPU + Redirect Port callbacks (track retained registry tables for clean ASan exit) */
static void *g_nor_ptrs[512];
static size_t g_nor_ptr_cnt = 0u;
static int g_nor_oom = 0;
static void *nor_alloc(uint32_t b, uint32_t f) {
    (void)f;
    if (g_nor_oom) return NULL;
    void *p = calloc(1u, b ? b : 1u);
    if (p && g_nor_ptr_cnt < 512u) g_nor_ptrs[g_nor_ptr_cnt++] = p;
    return p;
}
static void nor_free(void *p) {
    if (!p) return;
    for (size_t i = 0u; i < g_nor_ptr_cnt; ++i) {
        if (g_nor_ptrs[i] == p) { g_nor_ptrs[i] = NULL; break; }
    }
    free(p);
}
static void nor_reclaim_retained(void) {
    for (size_t i = 0u; i < g_nor_ptr_cnt; ++i) {
        if (g_nor_ptrs[i]) { free(g_nor_ptrs[i]); g_nor_ptrs[i] = NULL; }
    }
}
static _Alignas(4096) uint8_t g_fake_rom[131072];
static _Alignas(4096) uint8_t g_fake_ddr[4096];
static int g_rom_page_mapped[32];
static uint64_t g_rom_page_pa[32];
static int g_rom_pages_inited = 0;
static void ensure_rom_pages(void) {
    if (g_rom_pages_inited) return;
    for (uint32_t i = 0u; i < 32u; ++i) {
        g_rom_page_mapped[i] = 1;
        g_rom_page_pa[i] = 0x70000000ULL + (uint64_t)i * 4096ULL;
    }
    g_rom_pages_inited = 1;
}

static FxResult cpu_roots(void *c, uint64_t *r, uint32_t cap, uint32_t *cnt) {
    (void)c;
    ensure_rom_pages();
    assert(cap >= 1u);
    r[0] = 0x100000u;
    *cnt = 1u;
    return FX_OK;
}
static FxResult cpu_query(void *c, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *at) {
    (void)c; (void)root;
    ensure_rom_pages();
    uint64_t rom0 = (uint64_t)(uintptr_t)g_fake_rom;
    if (va >= rom0 && va < rom0 + sizeof(g_fake_rom)) {
        uint32_t pg = (uint32_t)((va - rom0) >> 12u);
        if (!g_rom_page_mapped[pg]) return FX_EMPTY;
        *pa = g_rom_page_pa[pg] + ((va - rom0) & 4095ULL);
        *at = 0x2u;
        return FX_OK;
    }
    *pa = va; *at = 1u; return FX_OK;
}
static FxResult cpu_read(void *c, uint64_t va, void *d, uint32_t b) {
    (void)c;
    uint64_t ddr0 = (uint64_t)(uintptr_t)g_fake_ddr;
    uint64_t rom0 = (uint64_t)(uintptr_t)g_fake_rom;
    if (va >= ddr0 && va + b <= ddr0 + sizeof(g_fake_ddr)) {
        memcpy(d, g_fake_ddr + (va - ddr0), b);
        return FX_OK;
    }
    if (va >= rom0 && va + b <= rom0 + sizeof(g_fake_rom)) {
        memcpy(d, g_fake_rom + (va - rom0), b);
        return FX_OK;
    }
    return FX_BOUNDS;
}
static FxResult cpu_phys(void *c, uintptr_t p, uint64_t *pa) { (void)c; *pa = (uint64_t)p; return FX_OK; }
static FxResult cpu_unmap(void *c, uint64_t r, uint64_t va) {
    (void)c; (void)r;
    ensure_rom_pages();
    uint64_t rom0 = (uint64_t)(uintptr_t)g_fake_rom;
    if (va >= rom0 && va < rom0 + sizeof(g_fake_rom)) g_rom_page_mapped[(va - rom0) >> 12u] = 0;
    return FX_OK;
}
static FxResult cpu_map(void *c, uint64_t r, uint64_t va, uint64_t pa, uint32_t a) {
    (void)c; (void)r; (void)a;
    ensure_rom_pages();
    uint64_t rom0 = (uint64_t)(uintptr_t)g_fake_rom;
    if (va >= rom0 && va < rom0 + sizeof(g_fake_rom)) {
        uint32_t pg = (uint32_t)((va - rom0) >> 12u);
        g_rom_page_mapped[pg] = 1;
        g_rom_page_pa[pg] = pa;
    }
    return FX_OK;
}
static FxResult cpu_sync(void *c, uintptr_t p, uint32_t b, uint32_t ins) { (void)c; (void)p; (void)b; (void)ins; return FX_OK; }
static FxResult cpu_snap(void *c, FxResult (*body)(void *), void *bc) { (void)c; return body(bc); }
static FxResult cpu_tx(void *c, FxResult (*body)(void *), void *bc) { (void)c; return body(bc); }
static FxResult cpu_tgt(void *c, uint64_t va, uint32_t b) { (void)c; (void)va; (void)b; return FX_OK; }
static uint32_t cpu_free_tbls(void *c) { (void)c; return 16u; }
static FxResult cpu_prep_tbls(void *c, uint32_t n, void *(*a)(uint32_t, uint32_t), void (*f)(void *)) {
    (void)c; (void)n; (void)a; (void)f; return FX_OK;
}
static FxResult cpu_qpte(void *c, uint64_t r, uint64_t va, uint64_t *pte) {
    (void)c; (void)r;
    ensure_rom_pages();
    uint64_t rom0 = (uint64_t)(uintptr_t)g_fake_rom;
    uint64_t pa = va;
    if (va >= rom0 && va < rom0 + sizeof(g_fake_rom)) {
        uint32_t pg = (uint32_t)((va - rom0) >> 12u);
        if (!g_rom_page_mapped[pg]) return FX_EMPTY;
        pa = g_rom_page_pa[pg];
    }
    *pte = (pa & UINT64_C(0x0000fffffffff000)) | 0x703ULL;
    return FX_OK;
}
static FxResult cpu_mpte(void *c, uint64_t r, uint64_t va, uint64_t pa, uint64_t pte) {
    (void)c; (void)r; (void)pte;
    return cpu_map(NULL, 0u, va, pa, 0u);
}
static int cpu_is_ddr(void *c, uint64_t pa, uint32_t b) {
    (void)c;
    uint64_t ddr0 = (uint64_t)(uintptr_t)g_fake_ddr;
    return pa >= ddr0 && pa + b <= ddr0 + sizeof(g_fake_ddr);
}
static FxResult cpu_patch_ddr(void *c, uint64_t va, uint64_t pa, const void *src, uint32_t b) {
    (void)c; (void)pa;
    memcpy(g_fake_ddr + (va - (uint64_t)(uintptr_t)g_fake_ddr), src, b);
    return FX_OK;
}
static FxNorCpuPort get_cpu_port(const void *c) {
    return (FxNorCpuPort){
        .context = (void *)c, .roots = cpu_roots, .query = cpu_query, .read = cpu_read,
        .physical = cpu_phys, .unmap = cpu_unmap, .map = cpu_map, .sync = cpu_sync,
        .snapshot = cpu_snap, .transaction = cpu_tx, .target = cpu_tgt,
        .free_tables = cpu_free_tbls, .prepare_tables = cpu_prep_tbls,
        .query_pte = cpu_qpte, .map_pte = cpu_mpte,
        .target_live_data = cpu_tgt, .is_ddr_pa = cpu_is_ddr, .patch_ddr = cpu_patch_ddr,
    };
}
static uint32_t res_desc(uint32_t id, FxNorResourceInfo *out) {
    memset(out, 0, sizeof(*out));
    /* Populate id==3 (== max_resource) AND id==4 (> max_resource) so +1u -> +2u over-indexing is caught! */
    if (id == 3u || id == 4u) {
        out->rom = (uint64_t)(uintptr_t)g_fake_rom;
        out->offset = 0x100u;
        out->bytes = 32u;
        out->group_bytes = 0x200u;
        return 1u;
    }
    return 0u;
}
static uint32_t res_desc_8(uint32_t id, FxNorResourceInfo *out) {
    memset(out, 0, sizeof(*out));
    if (id < 8u) {
        out->rom = (uint64_t)(uintptr_t)g_fake_rom;
        out->offset = 0x4000u;
        out->bytes = 32u;
        out->group_bytes = 0x4200u;
        return 1u;
    }
    return 0u;
}
static FxResult win_read_words(void *c, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t words) {
    (void)c; (void)phys;
    size_t off = (size_t)(mapped - (uint64_t)(uintptr_t)g_fake_rom);
    memcpy(out, g_fake_rom + off, words * 4u);
    return FX_OK;
}
static FxResult dummy_cache_op(void *c, uint64_t a, uint32_t b, uint32_t f) {
    (void)c; (void)a; (void)b; (void)f; return FX_OK;
}
static FxResult fail_cache_op(void *c, uint64_t a, uint32_t b, uint32_t f) {
    (void)c; (void)a; (void)b; (void)f; return FX_IO;
}
static void *idx_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void idx_free(void *c, void *p) { (void)c; free(p); }
static int64_t g_live_pkt_bytes = 0;
static void pkt_obs_ev(void *c, uint32_t bytes, uint32_t op) {
    (void)c;
    if (op == FX_ALLOC_PUBLISHED) g_live_pkt_bytes += (int64_t)bytes;
    else if (op == FX_ALLOC_FREE_PUBLISHED) g_live_pkt_bytes -= (int64_t)bytes;
}

/* Native Linux mock profile */
static FxLinuxBridge g_lbridge;
static FxPtp g_lptp;
static _Atomic uintptr_t g_lcb;
static volatile uint8_t g_lready = 1u;
static _Alignas(4096) uint8_t g_lpool[262144];
static volatile uint64_t g_lpool_addr;
static volatile uint32_t g_lpool_sz = 262144u;
static volatile uintptr_t g_lqueue_val;
static uint64_t g_lqueue_mem[4];
static int g_trylock_rc = 0;
static uint32_t g_orig_rx_calls = 0u;
static uint8_t *g_last_tx_pkt = NULL;

static FxLinuxBridge *l_state(void) { return &g_lbridge; }
static FxPtp *l_ptp(void) { return &g_lptp; }
static uint32_t l_orig_rx(uint32_t op, const uint8_t *pay) { (void)op; (void)pay; ++g_orig_rx_calls; return 0x77u; }
static uint8_t *l_palloc(uint32_t b) {
    if (b > 65536u) return g_lpool + 4096u;         /* SHARED + 4096 (135 KiB -> [4096..140K)) */
    if (b >= 4096u) return g_lpool + 163840u;       /* stage_raw (8 KiB -> [160K..168K)) */
    g_last_tx_pkt = g_lpool + 256u;                 /* TX command packet [256..1280) */
    return g_last_tx_pkt;
}
static void l_pfree(void *p) { (void)p; }
static int32_t l_poff(const void *p) {
    const uint8_t *bp = (const uint8_t *)p;
    if (bp >= g_lpool && bp < g_lpool + sizeof(g_lpool)) return (int32_t)(bp - g_lpool);
    return -1;
}
static int32_t l_trylock(void *lk) { (void)lk; return g_trylock_rc; }
static int32_t l_unlock(void *lk) { (void)lk; return 0; }
static int32_t l_enq(uintptr_t q, const void *m, uint32_t w) { (void)q; (void)m; (void)w; return 0; }
static int32_t l_not(uintptr_t q) { (void)q; return 0; }

__attribute__((noinline)) static void fill_stack_non_nul(void) {
    volatile uint8_t sfill[2048];
    for (size_t i = 0u; i < sizeof(sfill); ++i) sfill[i] = (uint8_t)'X';
}

typedef struct {
    FxFrameBroker *fb;
    _Atomic uint32_t phase;
    _Atomic uint32_t ready;
    FxResult r_sub[2];
    FxResult r_unsub[2];
} FbRaceCtx;

static void *fb_race_worker(void *arg) {
    FbRaceCtx * ctx = (FbRaceCtx *)arg;
    const uint32_t tid = 1u;
    for (uint32_t iter = 1u; iter <= 1500u; ++iter) {
        uint32_t want_sub = iter * 2u - 1u;
        atomic_fetch_add_explicit(&ctx->ready, 1u, memory_order_acq_rel);
        while (atomic_load_explicit(&ctx->phase, memory_order_acquire) < want_sub) {}
        ctx->r_sub[tid] = fx_frame_broker_subscribe(ctx->fb, 0u, FX_FRAME_POLICY_ORDERED);

        uint32_t want_unsub = iter * 2u;
        atomic_fetch_add_explicit(&ctx->ready, 1u, memory_order_acq_rel);
        while (atomic_load_explicit(&ctx->phase, memory_order_acquire) < want_unsub) {}
        ctx->r_unsub[tid] = fx_frame_broker_unsubscribe(ctx->fb, 0u);
    }
    atomic_fetch_add_explicit(&ctx->ready, 1u, memory_order_acq_rel);
    return NULL;
}

int main(void) {
    alarm(10u);
    /* ================= 1. src/frame_broker.c ================= */
    FxFrameBroker *fb = (FxFrameBroker *)calloc(1u, sizeof(*fb));
    assert(fb != NULL);
    assert(fx_frame_broker_init(fb, 4u, 101u) == FX_OK);
    assert(fx_frame_broker_unsubscribe(NULL, 0u) == FX_ARGUMENT);
    assert(fx_frame_broker_unsubscribe(fb, FX_FRAME_BROKER_CONSUMERS) == FX_ARGUMENT);
    assert(atomic_load(&fb->active_ops) == 0u);

    /* Unsubscribe on unsubscribed consumer must release active_ops (not leak op_leave!) */
    assert(fx_frame_broker_unsubscribe(fb, 0u) == FX_STATE);
    assert(atomic_load(&fb->active_ops) == 0u);

    /* Subscribe + contend acquire_busy -> unsubscribe returns FX_BUSY and releases active_ops */
    assert(fx_frame_broker_subscribe(fb, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    assert(fx_frame_broker_subscribe(fb, 0u, FX_FRAME_POLICY_ORDERED) == FX_BUSY);
    atomic_store(&fb->consumers[0].acquire_busy, 1u);
    assert(fx_frame_broker_unsubscribe(fb, 0u) == FX_BUSY);
    assert(atomic_load(&fb->active_ops) == 0u);
    atomic_store(&fb->consumers[0].acquire_busy, 0u);
    assert(fx_frame_broker_unsubscribe(fb, 0u) == FX_OK);
    assert(atomic_load(&fb->active_ops) == 0u);

    /* Concurrent subscribe/unsubscribe CAS contention on consumer 0:
     * - Exactly ONE of two racing subscribe() calls on FREE slot 0 may return FX_OK (other MUST return FX_BUSY)!
     * - Losing unsubscribe() CAS MUST call op_leave() so active_ops returns strictly to 0! */
    FbRaceCtx rctx;
    memset(&rctx, 0, sizeof(rctx));
    rctx.fb = fb;
    pthread_t rth;
    assert(pthread_create(&rth, NULL, fb_race_worker, &rctx) == 0);
    for (uint32_t iter = 1u; iter <= 1500u; ++iter) {
        while (atomic_load_explicit(&rctx.ready, memory_order_acquire) < iter * 2u - 1u) {}
        atomic_store_explicit(&rctx.phase, iter * 2u - 1u, memory_order_release);
        rctx.r_sub[0] = fx_frame_broker_subscribe(fb, 0u, FX_FRAME_POLICY_ORDERED);
        while (atomic_load_explicit(&rctx.ready, memory_order_acquire) < iter * 2u) {}
        assert((rctx.r_sub[0] == FX_OK && rctx.r_sub[1] == FX_BUSY) ||
               (rctx.r_sub[0] == FX_BUSY && rctx.r_sub[1] == FX_OK));
        assert(atomic_load(&fb->active_ops) == 0u);

        atomic_store_explicit(&rctx.phase, iter * 2u, memory_order_release);
        rctx.r_unsub[0] = fx_frame_broker_unsubscribe(fb, 0u);
        while (atomic_load_explicit(&rctx.ready, memory_order_acquire) < iter * 2u + 1u) {}
        assert((rctx.r_unsub[0] == FX_OK && rctx.r_unsub[1] == FX_STATE) ||
               (rctx.r_unsub[0] == FX_STATE && rctx.r_unsub[1] == FX_OK));
        assert(atomic_load(&fb->active_ops) == 0u);
    }
    assert(pthread_join(rth, NULL) == 0);

    /* Multi-slot ring wraparound: slot 0 holds seq=5, slot 1 holds seq=2, slot 2 holds seq=3, slot 3 holds seq=4!
     * Proves ORDERED picks minimum seq (slot 1 seq=2, NOT slot 0!) and LATEST picks maximum seq (slot 0 seq=5)! */
    uint8_t fbuf[64] = {0};
    FxFrameDescriptor desc = {.address = (uintptr_t)fbuf, .bytes = 64u, .width = 8u, .height = 8u, .stride = 8u};
    uint64_t pseq = 0u;
    for (int k = 0; k < 5; ++k) {
        assert(fx_frame_broker_publish(fb, &desc, &pseq) == FX_OK);
    }
    assert(pseq == 5u);
    assert(atomic_load(&fb->slots[0].slot_seq) == 5u);
    assert(atomic_load(&fb->slots[1].slot_seq) == 2u);

    /* Subscribe ORDERED consumer and set next_seq = 2 so all 4 slots [5, 2, 3, 4] are eligible */
    assert(fx_frame_broker_subscribe(fb, 1u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    atomic_store(&fb->consumers[1].next_seq, 2u);
    uint64_t expected_ord[4] = {2u, 3u, 4u, 5u};
    for (int k = 0; k < 4; ++k) {
        FxFrameLease ls;
        assert(fx_frame_broker_acquire(fb, 1u, &ls) == FX_OK);
        assert(ls.desc.sequence == expected_ord[k]);
        assert(fx_frame_broker_release(fb, &ls) == FX_OK);
    }

    /* PutNewest in middle slot (publish seq=6 -> evicts oldest slot 1 (seq=2)!) so slot 1 has seq=6 > slot 0 seq=5! */
    assert(fx_frame_broker_publish(fb, &desc, &pseq) == FX_OK && pseq == 6u);
    assert(atomic_load(&fb->slots[1].slot_seq) == 6u);
    assert(fx_frame_broker_subscribe(fb, 2u, FX_FRAME_POLICY_LATEST) == FX_OK);
    atomic_store(&fb->consumers[2].next_seq, 2u);
    FxFrameLease latest_ls;
    assert(fx_frame_broker_acquire(fb, 2u, &latest_ls) == FX_OK);
    assert(latest_ls.desc.sequence == 6u && latest_ls.slot == 1u);
    assert(fx_frame_broker_release(fb, &latest_ls) == FX_OK);

    /* Sequence exhaustion boundary: sequence == UINT64_MAX - 2 succeeds, UINT64_MAX - 1 returns FX_BUDGET! */
    atomic_store(&fb->sequence, UINT64_MAX - 2u);
    assert(fx_frame_broker_publish(fb, &desc, &pseq) == FX_OK && pseq == UINT64_MAX - 1u);
    assert(fx_frame_broker_publish(fb, &desc, &pseq) == FX_BUDGET);

    /* 62-bit slot generation exhaustion boundary on a 1-slot broker: gen == (1<<62)-1 returns FX_BUDGET, (1<<62)-2 succeeds! */
    FxFrameBroker *fb1 = (FxFrameBroker *)calloc(1u, sizeof(*fb1));
    assert(fx_frame_broker_init(fb1, 1u, 202u) == FX_OK);
    const uint64_t max_gen62 = (UINT64_C(1) << 62u) - 1u;
    atomic_store(&fb1->slots[0].gen_state, ((max_gen62 - 1u) << 2u) | 0u);
    assert(fx_frame_broker_publish(fb1, &desc, &pseq) == FX_OK);
    /* Reset back to FREE at exact max_gen62 -> must return FX_BUDGET! */
    atomic_store(&fb1->slots[0].gen_state, (max_gen62 << 2u) | 0u);
    assert(fx_frame_broker_publish(fb1, &desc, &pseq) == FX_BUDGET);
    fx_frame_broker_close(fb1);
    assert(fx_frame_broker_quiesced(fb1) == 1);
    fx_frame_broker_close(fb);
    assert(fx_frame_broker_quiesced(fb) == 1);
    free(fb1);
    free(fb);

    /* ================= 2. src/nor_redirect.c & src/nor_redirect_spans.c ================= */
    /* Adjacent non-overlapping intervals [100, 110) and [110, 120) MUST return 0! */
    assert(fxi_nor_range_overlaps(100u, 10u, 110u, 10u) == 0);
    assert(fxi_nor_range_overlaps(110u, 10u, 100u, 10u) == 0);
    assert(fxi_nor_range_overlaps(100u, 11u, 110u, 10u) == 1);

    uint64_t rom_base = (uint64_t)(uintptr_t)g_fake_rom;
    uint64_t ddr_base = (uint64_t)(uintptr_t)g_fake_ddr;
    FxNorWindow win = {
        .geometry = {.offset = 0x160000ULL, .mapped = rom_base, .physical = 0x70000000ULL, .bytes = sizeof(g_fake_rom)},
        .access = {.words = win_read_words},
    };
    FxNorRedirectPort nport = {
        .window = &win, .code_begin = rom_base, .code_end = rom_base + 0x18000ULL,
        .max_resource = 3u, .describe = res_desc, .cpu_port = get_cpu_port,
    };
    FxNorRedirectDescription rdesc;
    assert(fxi_nor_describe_resource(&nport, 3u, &rdesc) == FX_OK && rdesc.bytes == 32u);
    assert(fxi_nor_describe_resource(&nport, 4u, &rdesc) == FX_ARGUMENT);
    /* Zero geometry bytes -> FX_BOUNDS (not FX_OK!) */
    FxNorWindow zero_win = {.geometry = {.offset = 0u, .mapped = rom_base, .bytes = 0u}};
    FxNorRedirectPort zport = nport;
    zport.window = &zero_win;
    assert(fxi_nor_describe_resource(&zport, 3u, &rdesc) == FX_BOUNDS);
    /* Exact end-of-window resource offset: info.offset == g.bytes - info.bytes -> FX_OK; +1 -> FX_BOUNDS */
    win.geometry.bytes = 0x120u; /* info.offset(0x100) + info.bytes(0x20) == 0x120 */
    assert(fxi_nor_describe_resource(&nport, 3u, &rdesc) == FX_OK);
    win.geometry.bytes = sizeof(g_fake_rom);

    FxNorRedirectRegistry nreg;
    memset(&nreg, 0, sizeof(nreg));
    FxNorRedirectOverlayInfo oinfo;
    assert(fx_nor_redirect_describe_overlay(&nreg, &oinfo) == FX_OK);
    assert(atomic_load(&nreg.active_copiers) == 0u); /* proves fxi_nor_reader_leave ran! */

    /* Validation failure in fxi_nor_global_apply_batch MUST release writer lock (leave(r))! */
    FxNorGlobalSpan *bad_sp = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*bad_sp) + 16u);
    assert(bad_sp != NULL);
    memset(bad_sp, 0, sizeof(*bad_sp) + 16u);
    bad_sp->va = rom_base + 0x99990000ULL; /* out of NOR window -> validation fails */
    bad_sp->bytes = 16u;
    bad_sp->retired.free_fn = nor_free;
    bad_sp->retired.alloc_bytes = sizeof(*bad_sp) + 16u;
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &bad_sp, 1u, 1) != FX_OK);
    assert(atomic_load(&nreg.writer) == 0u);
    fxi_nor_free_budget(&nreg, nor_free, bad_sp, sizeof(*bad_sp) + 16u);

    /* Commit LIVE_DATA DDR span with has_orig_sha == 0 alongside NOR resource span touching id == max_resource (3)! */
    FxNorGlobalSpan *ddr_sp = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*ddr_sp) + 16u);
    FxNorGlobalSpan *res_sp = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*res_sp) + 16u);
    FxNorGlobalSpan *res_sp2 = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*res_sp2) + 16u);
    memset(ddr_sp, 0, sizeof(*ddr_sp) + 16u);
    ddr_sp->va = ddr_base; ddr_sp->bytes = 16u; ddr_sp->kind = FXI_NOR_SPAN_LIVE_DATA;
    ddr_sp->has_orig_sha = 0u; /* exercises !sp->has_orig_sha -> FX_OK! */
    ddr_sp->retired.free_fn = nor_free; ddr_sp->retired.alloc_bytes = sizeof(*ddr_sp) + 16u;
    memset(ddr_sp->data, 0xCC, 16u);

    memset(res_sp, 0, sizeof(*res_sp) + 16u);
    res_sp->va = rom_base + 0x100ULL;
    res_sp->bytes = 16u; res_sp->kind = FXI_NOR_SPAN_NOR;
    res_sp->retired.free_fn = nor_free; res_sp->retired.alloc_bytes = sizeof(*res_sp) + 16u;
    memset(res_sp->data, 0xAA, 16u);

    memset(res_sp2, 0, sizeof(*res_sp2) + 16u);
    res_sp2->va = rom_base + 0x110ULL; /* second non-overlapping NOR span inside same resource 3 [0x100..0x120)! */
    res_sp2->bytes = 16u; res_sp2->kind = FXI_NOR_SPAN_NOR;
    res_sp2->retired.free_fn = nor_free; res_sp2->retired.alloc_bytes = sizeof(*res_sp2) + 16u;
    memset(res_sp2->data, 0xBB, 16u);

    FxNorGlobalSpan *batch3[3] = {ddr_sp, res_sp, res_sp2};
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, batch3, 3u, 1) == FX_OK);
    assert(memcmp(g_fake_ddr, ddr_sp->data, 16u) == 0);
    assert(atomic_load(&nreg.override_count) == 1u);

    /* Revert ddr_sp FIRST so ZERO LIVE_DATA spans remain live, then revert res_sp while res_sp2 stays LIVE:
     * resource 3 MUST stay post_live (override_count == 1) and span_table MUST retain res_sp2 (count == 1, NOT NULL)! */
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &ddr_sp, 1u, 0) == FX_OK);
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &res_sp, 1u, 0) == FX_OK);
    assert(atomic_load(&nreg.override_count) == 1u);
    FxNorSpanTable *live_stbl = atomic_load(&nreg.span_table);
    assert(live_stbl != NULL && live_stbl->count == 1u);

    /* Revert res_sp2 (last NOR span on resource 3, while ddr_sp is LIVE_DATA): override_count MUST drop to 0,
     * and shadow page active_raw MUST be freed with exact 8191B shadow_alloc_size symmetry! */
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &res_sp2, 1u, 0) == FX_OK);
    assert(atomic_load(&nreg.override_count) == 0u);
    /* Pure code span outside resource 3 [0x100..0x120) -> zero retained resource override,
     * so commit+revert on existing shadow page struct checks exact 8191B alloc == 8191B free! */
    FxNorGlobalSpan *code_sp = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*code_sp) + 16u);
    memset(code_sp, 0, sizeof(*code_sp) + 16u);
    code_sp->va = rom_base + 0x300ULL;
    code_sp->bytes = 16u; code_sp->kind = FXI_NOR_SPAN_NOR;
    code_sp->retired.free_fn = nor_free; code_sp->retired.alloc_bytes = sizeof(*code_sp) + 16u;
    fxi_nor_retire_drain_if_quiesced(&nreg);
    uint64_t used_steady = atomic_load(&nreg.used);
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &code_sp, 1u, 1) == FX_OK);
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &code_sp, 1u, 0) == FX_OK);
    fxi_nor_retire_drain_if_quiesced(&nreg);
    assert(atomic_load(&nreg.used) == used_steady);
    assert(fxi_nor_unlink_and_free_span(&nreg, nor_free, code_sp) == 1);

    assert(fxi_nor_unlink_and_free_span(&nreg, nor_free, ddr_sp) == 1);
    assert(fxi_nor_unlink_and_free_span(&nreg, nor_free, res_sp) == 1);
    assert(fxi_nor_unlink_and_free_span(&nreg, nor_free, res_sp2) == 1);

    /* (a1) LIVE_DATA DDR span with wrong orig_sha256 MUST fail FX_INTEGRITY!
     * (a2) Post-shadow-alloc failure (fail_cache_op in batch_prepare_res_plans AFTER plans[0].raw_alloc)
     *      MUST invoke fxi_nor_batch_cleanup_failure and free exact 8191B shadow_alloc_size! */
    FxNorGlobalSpan *bad_sha_ddr = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*bad_sha_ddr) + 16u);
    memset(bad_sha_ddr, 0, sizeof(*bad_sha_ddr) + 16u);
    bad_sha_ddr->va = ddr_base; bad_sha_ddr->bytes = 16u; bad_sha_ddr->kind = FXI_NOR_SPAN_LIVE_DATA;
    bad_sha_ddr->has_orig_sha = 1u;
    memset(bad_sha_ddr->orig_sha256, 0xEE, 32u); /* wrong SHA-256! */
    bad_sha_ddr->retired.free_fn = nor_free; bad_sha_ddr->retired.alloc_bytes = sizeof(*bad_sha_ddr) + 16u;
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, dummy_cache_op, NULL, &bad_sha_ddr, 1u, 1) == FX_INTEGRITY);
    fxi_nor_free_budget(&nreg, nor_free, bad_sha_ddr, sizeof(*bad_sha_ddr) + 16u);

    /* Page rom_base+0x100 already has FxNorShadowPage & FxNorResourceTable cached on nreg,
     * so failing at fail_cache_op after raw_alloc must leave nreg.used unchanged to the exact byte! */
    FxNorGlobalSpan *res_fail_sp = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg, nor_alloc, nor_free, sizeof(*res_fail_sp) + 16u);
    memset(res_fail_sp, 0, sizeof(*res_fail_sp) + 16u);
    res_fail_sp->va = rom_base + 0x100ULL;
    res_fail_sp->bytes = 16u; res_fail_sp->kind = FXI_NOR_SPAN_NOR;
    res_fail_sp->retired.free_fn = nor_free; res_fail_sp->retired.alloc_bytes = sizeof(*res_fail_sp) + 16u;
    fxi_nor_retire_drain_if_quiesced(&nreg);
    uint64_t used_pre_fail = atomic_load(&nreg.used);
    assert(fxi_nor_global_apply_batch(&nreg, &nport, nor_alloc, nor_free, fail_cache_op, NULL, &res_fail_sp, 1u, 1) == FX_IO);
    fxi_nor_retire_drain_if_quiesced(&nreg);
    assert(atomic_load(&nreg.used) == used_pre_fail);
    fxi_nor_free_budget(&nreg, nor_free, res_fail_sp, sizeof(*res_fail_sp) + 16u);

    /* (b) Zero-heap revoke of exact FXI_NOR_INLINE_PLANS (8) resources under 100% OOM! */
    FxNorRedirectRegistry nreg8;
    memset(&nreg8, 0, sizeof(nreg8));
    FxNorRedirectPort nport8 = nport;
    nport8.max_resource = 7u;
    nport8.describe = res_desc_8;
    FxNorGlobalSpan *sp8 = (FxNorGlobalSpan *)fxi_nor_alloc_budget(&nreg8, nor_alloc, nor_free, sizeof(*sp8) + 16u);
    memset(sp8, 0, sizeof(*sp8) + 16u);
    sp8->va = rom_base + 0x4000ULL;
    sp8->bytes = 16u; sp8->kind = FXI_NOR_SPAN_NOR;
    sp8->retired.free_fn = nor_free; sp8->retired.alloc_bytes = sizeof(*sp8) + 16u;
    assert(fxi_nor_global_apply_batch(&nreg8, &nport8, nor_alloc, nor_free, dummy_cache_op, NULL, &sp8, 1u, 1) == FX_OK);
    assert(atomic_load(&nreg8.override_count) == 8u);
    g_nor_oom = 1;
    assert(fxi_nor_global_apply_batch(&nreg8, &nport8, nor_alloc, nor_free, dummy_cache_op, NULL, &sp8, 1u, 0) == FX_OK);
    g_nor_oom = 0;
    assert(atomic_load(&nreg8.override_count) == 0u);
    fxi_nor_retire_drain_if_quiesced(&nreg8);
    assert(fxi_nor_unlink_and_free_span(&nreg8, nor_free, sp8) == 1);

    /* Exercise fx_nor_redirect_resource session: ADD_SPAN before BEGIN_BATCH -> FX_STATE;
     * exact FX_SERVICE_BYTES request bound; BEGIN_BATCH + ADD_SPAN + FEED + DETACH freeing batch_spans! */
    FxNamedBinding nbinds[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)nor_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)nor_free},
    };
    FxPlatform nplat;
    memset(&nplat, 0, sizeof(nplat));
    nplat.abi = FX_PLATFORM_ABI;
    nplat.bindings = nbinds;
    nplat.count = 2u;
    nplat.io.cache = dummy_cache_op;
    FxPlatformOwner nowner;
    memset(&nowner, 0, sizeof(nowner));
    nowner.platform = &nplat;
    nowner.binding_count = 2u;
    atomic_store(&nowner.phase, FX_OWNER_RUNNING);
    uint64_t cookie = 0u;
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_ATTACH, &nowner, 0x11ULL, &cookie, NULL, NULL) == FX_OK);
    FxServiceRequest sreq;
    FxServiceReply srep;
    memset(&sreq, 0, sizeof(sreq));
    memset(&srep, 0, sizeof(srep));
    FxNorRedirectSpec sp_spec;
    memset(&sp_spec, 0, sizeof(sp_spec));
    sp_spec.resource = FX_NOR_REDIRECT_CODE;
    sp_spec.original_pointer = rom_base + 0x100ULL;
    sp_spec.source_offset = 0x160100ULL;
    sp_spec.bytes = 16u;
    fx_sha256(g_fake_rom + 0x100u, 16u, sp_spec.original_sha256);
    uint8_t rep16[16];
    memset(rep16, 0x5Au, sizeof(rep16));
    fx_sha256(rep16, 16u, sp_spec.replacement_sha256);
    sreq.arg[2] = FX_NOR_REDIRECT_ADD_SPAN;
    sreq.bytes = sizeof(sp_spec);
    memcpy(sreq.data, &sp_spec, sizeof(sp_spec));
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_STATE);

    memset(&sreq, 0, sizeof(sreq));
    sreq.arg[2] = FX_NOR_REDIRECT_BEGIN_BATCH;
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);
    sreq.arg[2] = FX_NOR_REDIRECT_ADD_SPAN;
    sreq.bytes = sizeof(sp_spec);
    memcpy(sreq.data, &sp_spec, sizeof(sp_spec));
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);

    FxNorRedirectFeed fd16 = {0u, 16u};
    memset(&sreq, 0, sizeof(sreq));
    sreq.arg[2] = FX_NOR_REDIRECT_FEED;
    sreq.bytes = (uint32_t)sizeof(fd16) + 16u;
    memcpy(sreq.data, &fd16, sizeof(fd16));
    memcpy(sreq.data + sizeof(fd16), rep16, 16u);
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);
    memset(&sreq, 0, sizeof(sreq));
    sreq.arg[2] = FX_NOR_REDIRECT_VERIFY;
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);

    FxNorRedirectSpec big_spec = sp_spec;
    big_spec.resource = FX_NOR_REDIRECT_CODE;
    big_spec.original_pointer = rom_base + 0x200ULL;
    big_spec.source_offset = 0x160200ULL;
    big_spec.bytes = FX_SERVICE_BYTES - (uint32_t)sizeof(FxNorRedirectFeed);
    fx_sha256(g_fake_rom + 0x200u, big_spec.bytes, big_spec.original_sha256);
    uint8_t big_pay[FX_SERVICE_BYTES];
    memset(big_pay, 0x33u, sizeof(big_pay));
    fx_sha256(big_pay, big_spec.bytes, big_spec.replacement_sha256);

    memset(&sreq, 0, sizeof(sreq));
    sreq.arg[2] = FX_NOR_REDIRECT_ADD_SPAN;
    sreq.bytes = sizeof(big_spec);
    memcpy(sreq.data, &big_spec, sizeof(big_spec));
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);

    FxNorRedirectFeed fdbig = {0u, big_spec.bytes};
    memset(&sreq, 0, sizeof(sreq));
    sreq.arg[2] = FX_NOR_REDIRECT_FEED;
    sreq.bytes = FX_SERVICE_BYTES;
    memcpy(sreq.data, &fdbig, sizeof(fdbig));
    memcpy(sreq.data + sizeof(fdbig), big_pay, big_spec.bytes);
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_CALL, &nowner, 0x11ULL, &cookie, &sreq, &srep) == FX_OK);
    assert(fx_nor_redirect_resource(&nreg, &nport, FX_RESOURCE_DETACH, &nowner, 0x11ULL, &cookie, NULL, NULL) == FX_OK);

    /* ================= 3. src/native_linux.c ================= */
    /* NULL bridge safety on fx_linux_account_packets */
    FxIndexMemory lmem = {NULL, NULL, NULL};
    FxAllocationObserver zobs = {0};
    fx_linux_account_packets(NULL, lmem, zobs, zobs);

    /* Bind minimal FxPortServicesV4 so fx_native_linux_profile and fx_native_ram_contains resolve */
    memset(&g_lbridge, 0, sizeof(g_lbridge));
    memset(&g_lptp, 0, sizeof(g_lptp));
    g_lpool_addr = (uintptr_t)g_lpool;
    g_lcb = (uintptr_t)l_orig_rx;
    g_lqueue_mem[0] = 0u;
    g_lqueue_mem[1] = (uint64_t)(uintptr_t)(g_lpool + 64u);
    g_lqueue_val = (uintptr_t)g_lqueue_mem;

    FxNativeDisplayProfile dprof = {
        .ram_begin = (uintptr_t)g_lqueue_mem,
        .ram_end = (uintptr_t)g_lqueue_mem + sizeof(g_lqueue_mem),
    };
    FxNativeLinuxProfile lprof = {
        .state = l_state, .ptp = l_ptp, .callback = &g_lcb, .ready = &g_lready,
        .pool_address = &g_lpool_addr, .pool_size = &g_lpool_sz,
        .pool = (uintptr_t)g_lpool, .pool_bytes = sizeof(g_lpool),
        .queue = &g_lqueue_val, .queue_block_end = (uintptr_t)g_lpool + sizeof(g_lpool),
        .receive = l_orig_rx, .allocate = l_palloc, .release = l_pfree, .offset = l_poff,
        .try_lock = l_trylock, .unlock = l_unlock, .enqueue = l_enq, .notify = l_not,
        .bootstrap_token = "TOK123", .release_opcode = 4u, .release_zero_offset = 0u,
    };
    FxPortServicesV4 lsvc;
    memset(&lsvc, 0, sizeof(lsvc));
    lsvc.abi = FX_PORT_SERVICES_ABI;
    lsvc.bytes = sizeof(lsvc);
    lsvc.callbacks.allocate = nor_alloc;
    lsvc.callbacks.release = nor_free;
    lsvc.display_ui.display = &dprof;
    lsvc.comm.linux_ipc = &lprof;
    int lowned = 0;
    FxCoreRuntime *dummy_rt = fx_core_runtime_acquire(&lsvc, &lowned);
    assert(dummy_rt != NULL);

    uint8_t out_b[1024];
    uint32_t out_n = 0u;

    /* Before op=1 (s->shared == NULL), fx_linux_revoke MUST treat agent as quiesced and reclaim stage_raw! */
    g_lbridge.stage_raw = g_lpool + 163840u;
    g_lbridge.stage_cap = 4096u;
    fx_linux_revoke();
    assert(g_lbridge.stage_raw == NULL);

    /* Session init op=1 (8-byte nonzero nonce):
     *  - exact 3-byte heap buffer rejected with FX_PTP_ARGUMENT (kills native_linux.c:469 4u->3u via ASan 1-byte OOB);
     *  - unexpected callback slot fails install() with FX_PTP_UNSUPPORTED (kills native_linux.c:247 0->1);
     *  - disabled PTP fails closed with FX_PTP_CLOSED; then enabled PTP installs RX hook & allocates s->shared! */
    uint8_t *short3 = (uint8_t *)malloc(3u);
    assert(short3 != NULL);
    short3[0] = 1u; short3[1] = 0u; short3[2] = 0u;
    assert(fx_linux_request(short3, 3u, out_b, &out_n) == FX_PTP_ARGUMENT);
    free(short3);
    uint8_t init_pkt[12] = {0};
    fx_ptp_put32(init_pkt, 1u);
    fx_ptp_put64(init_pkt + 4u, UINT64_C(0x1122334455667788));
    g_lcb = (uintptr_t)l_pfree;
    assert(fx_linux_request(init_pkt, 12u, out_b, &out_n) == FX_PTP_UNSUPPORTED);
    g_lcb = (uintptr_t)l_orig_rx;
    assert(fx_linux_request(init_pkt, 12u, out_b, &out_n) == FX_PTP_CLOSED);
    atomic_store(&g_lptp.enabled, 1u);
    atomic_store(&g_lptp.generation, 1u);
    atomic_store(&g_lptp.backend_session, 1u);
    assert(fx_linux_request(init_pkt, 12u, out_b, &out_n) == FX_PTP_OK);

    /* Typed bootstrap op=7: < 8 payload bytes rejected (with non-NUL stack poison!); stage 0, stage 1, stage 2;
     * try_lock failure returns FX_PTP_BUSY (send_command returns 0, NOT 1!) */
    uint8_t short_bs[8] = {0};
    fx_ptp_put32(short_bs, 7u); /* op = 7 (bootstrap), only 4 bytes left < 8! */
    fill_stack_non_nul();
    assert(fx_linux_request(short_bs, 8u, out_b, &out_n) == FX_PTP_ARGUMENT);

    uint8_t bs_pkt[32] = {0};
    fx_ptp_put32(bs_pkt, 7u);      /* op = 7 (bootstrap) */
    fx_ptp_put32(bs_pkt + 4u, 0u); /* stage = 0 */
    fx_ptp_put32(bs_pkt + 8u, 1u); /* serial = 1 */
    g_trylock_rc = 1; /* lock busy -> send_command MUST return 0 -> FX_PTP_BUSY! */
    assert(fx_linux_request(bs_pkt, 12u, out_b, &out_n) == FX_PTP_BUSY);
    g_trylock_rc = 0;
    assert(fx_linux_request(bs_pkt, 12u, out_b, &out_n) == FX_PTP_OK);
    assert(strstr((const char *)(g_lpool + 256u), "mkdir /tmp/fenestra-") != NULL);

    /* Simulate op=2 completion so command_running clears, then test stage=1 base64 ('a' boundary!) & stage=2 */
    uint32_t (*hook_rx)(uint32_t, const uint8_t *) = (uint32_t (*)(uint32_t, const uint8_t *))atomic_load(&g_lcb);
    assert(hook_rx != l_orig_rx);
    FxIndexMemory real_lmem = {NULL, idx_alloc, idx_free};
    FxAllocationObserver pkt_obs = {NULL, pkt_obs_ev};
    FxAllocationObserver zmeta_obs = {0};
    fx_linux_account_packets(&g_lbridge, real_lmem, pkt_obs, zmeta_obs);

    uint8_t rx_pay[8] = {0};
    /* Test unaligned RX text at offset 64 crossing line boundary AND 100 non-NUL bytes (exact 96B cap without overflow)! */
    fx_ptp_put32(rx_pay, 64u);
    memset(g_lpool + 64u, 'Q', 100u);
    g_lpool[164u] = '\0';
    (void)hook_rx(1u, rx_pay);
    assert(g_lbridge.log_end == 96u);
    (void)hook_rx(2u, rx_pay);
    fx_ptp_put32(rx_pay, 256u);
    (void)hook_rx(4u, rx_pay);

    /* Stage 1 with 0 base64 bytes (12-byte packet) or '`' (0x60 = 'a' - 1) MUST fail FX_PTP_ARGUMENT;
     * with "aBZ=" ('a'..'z' + 'A'..'Z' + '=') MUST succeed & track packet bytes! */
    fx_ptp_put32(bs_pkt + 4u, 1u); /* stage = 1 */
    fx_ptp_put32(bs_pkt + 8u, 2u);
    assert(fx_linux_request(bs_pkt, 12u, out_b, &out_n) == FX_PTP_ARGUMENT);
    memcpy(bs_pkt + 12u, "`BCD", 4u);
    assert(fx_linux_request(bs_pkt, 16u, out_b, &out_n) == FX_PTP_ARGUMENT);
    g_live_pkt_bytes = 0;
    memcpy(bs_pkt + 12u, "aBZ=", 4u);
    assert(fx_linux_request(bs_pkt, 16u, out_b, &out_n) == FX_PTP_OK);
    assert(strstr((const char *)(g_lpool + 256u), ">> agent.b64") != NULL);
    assert(g_live_pkt_bytes > 0);
    /* op=2 MUST NOT release the packet allocation; only op=4 (release_opcode) releases it! */
    fx_ptp_put32(rx_pay, 256u);
    (void)hook_rx(2u, rx_pay);
    assert(g_live_pkt_bytes > 0);
    (void)hook_rx(4u, rx_pay);
    assert(g_live_pkt_bytes == 0);

    /* Stage 2 MUST emit base64 -d (NOT stage 1!) */
    fx_ptp_put32(bs_pkt + 4u, 2u);
    fx_ptp_put32(bs_pkt + 8u, 3u);
    assert(fx_linux_request(bs_pkt, 12u, out_b, &out_n) == FX_PTP_OK);
    assert(strstr((const char *)(g_lpool + 256u), "base64 -d agent.b64") != NULL);
    (void)hook_rx(2u, rx_pay);
    fx_ptp_put32(rx_pay, 256u);
    (void)hook_rx(4u, rx_pay);

    /* Stage binary upload (op=8: sub=0 init + sub=1 chunk + sub=2 finalize external IEEE CRC-32!) */
    uint8_t stg_init[12] = {0};
    fx_ptp_put32(stg_init, 8u);
    fx_ptp_put32(stg_init + 4u, 0u); /* sub = 0 (init) */
    fx_ptp_put32(stg_init + 8u, 8u); /* 8-byte binary payload */
    assert(fx_linux_request(stg_init, 12u, out_b, &out_n) == FX_PTP_OK && out_n == 12u);

    uint8_t stg_chunk[20] = {0};
    fx_ptp_put32(stg_chunk, 8u);
    fx_ptp_put32(stg_chunk + 4u, 1u); /* sub = 1 (chunk) */
    fx_ptp_put32(stg_chunk + 8u, 0u); /* offset = 0 */
    memcpy(stg_chunk + 12u, "ELF_GZIP", 8u);
    assert(fx_linux_request(stg_chunk, 20u, out_b, &out_n) == FX_PTP_OK && out_n == 4u);

    uint32_t want_stg_crc = ref_crc32_bytes((const uint8_t *)"ELF_GZIP", 8u);
    uint8_t stg_ver[8] = {0};
    fx_ptp_put32(stg_ver, 8u);
    fx_ptp_put32(stg_ver + 4u, 2u); /* sub = 2 (finalize & return CRC-32) */
    assert(fx_linux_request(stg_ver, 8u, out_b, &out_n) == FX_PTP_OK && out_n == 16u);
    assert(fx_ptp_get32(out_b + 12u) == want_stg_crc);
    fx_linux_revoke();
    g_lbridge.stage_raw = NULL;
    fx_core_runtime_release(dummy_rt);
    nor_reclaim_retained();
    printf("BROKER_NOR_LINUX_BRANCHES_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td),
                'closure_broker_nor_linux',
                [
                    ROOT / 'src' / 'frame_broker.c',
                    ROOT / 'src' / 'nor_redirect.c',
                    ROOT / 'src' / 'nor_redirect_spans.c',
                    ROOT / 'src' / 'nor_redirect_dma.c',
                    ROOT / 'src' / 'nor_redirect_shadow.c',
                    ROOT / 'src' / 'nor_redirect_file.c',
                    ROOT / 'src' / 'overlay_ranges.c',
                    ROOT / 'src' / 'nor.c',
                    ROOT / 'src' / 'nor_cpu.c',
                    ROOT / 'src' / 'capacity.c',
                    ROOT / 'src' / 'native_linux.c',
                    ROOT / 'src' / 'core_runtime.c',
                    ROOT / 'src' / 'ptp.c',
                    ROOT / 'src' / 'transfers.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                    ROOT / 'src' / 'slot_pool.c',
                    ROOT / 'src' / 'module_bus.c',
                    ROOT / 'src' / 'accounting.c',
                    ROOT / 'src' / 'platform.c',
                    ROOT / 'src' / 'platform_bindings.c',
                    ROOT / 'src' / 'binding_store.c',
                    ROOT / 'src' / 'platform_ui_store.c',
                    ROOT / 'src' / 'platform_ui_snapshot.c',
                    ROOT / 'src' / 'platform_ui_events.c',
                    ROOT / 'src' / 'ui_document.c',
                    ROOT / 'src' / 'services.c',
                    ROOT / 'src' / 'native_call.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'text.c',
                    ROOT / 'src' / 'module_manager.c',
                    ROOT / 'src' / 'observation.c',
                ],
                c_src,
                extra_cflags=['-DFX_UNIVERSAL_CORE=1'],
                disable_uar=True,
            )
            self.assertIn('BROKER_NOR_LINUX_BRANCHES_OK', out)

    def test_02_card_port_install_xip_and_route_branches(self) -> None:
        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        import unicorn as uc_mod
        import unicorn.arm64_const as a64

        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_clos_cpi_') as td_s:
            td = Path(td_s)
            drv_c = td / 'cpi_driver.c'
            drv_c.write_text(r'''
#include "fenestra_boot_control.h"
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include <stdatomic.h>
#include <stdint.h>

#define TEST_CONTROL_ADDRESS    0x52F00000ULL
#define TEST_ALIAS_ADDRESS      0x52F10000ULL
#define FX_BOOT_MMU_CONTEXT     0x54002000ULL
#define FX_BOOT_DDR_MIN         0x52000000ULL
#define FX_BOOT_DDR_MAX         0x53000000ULL
#define FX_BOOT_UNMAP           0x50110010ULL
#define FX_BOOT_MAP             0x50111020ULL
#define FX_BOOT_CTX_PROTECT     0x50100ABCULL

FxPortRoute fx_card_port_routes[2];
_Atomic uint32_t fx_card_port_phase = 0u;
extern FxResult fx_card_port_install(const FxCardPayloadBoot *boot);
extern void fx_card_port_notify_shutdown(void);
extern void fx_card_port_cancel_shutdown(void);
extern int fx_card_port_boot_aborted(void);
extern int fx_card_port_card_mounted(void);
FxResult fx_port_card_port_attach(void) { return FX_OK; }

/* MMU 3-level table pool (48 x 4KiB tables) */
_Alignas(4096) static uint64_t g_mmu_pool[48][512];
static uint32_t g_next_tbl = 4u;
static uintptr_t g_heap_cur = FX_BOOT_DDR_MIN;
static uint32_t g_live_boot_allocs = 0u;
static uint32_t g_total_boot_allocs = 0u;
static uint32_t g_fail_nonprim_attr = 0u;
static uint32_t g_mount_status = 0u;

/* Exposed globals observed/driven by Unicorn hooks (clean/ic/daif/alias mirror) */
volatile uint32_t drv_abort_on_ic_seq = 0u;
volatile uint32_t drv_ic_count = 0u;
volatile uint32_t drv_dc_install_count = 0u;
volatile uintptr_t drv_corrupt_pte_ptr = 0u;
volatile uintptr_t drv_alias_targets[16];

static uint64_t *map_2m(uint64_t *l1, uint64_t va, uint64_t pa, uint64_t attrs) {
    uint32_t i1 = (uint32_t)((va >> 30u) & 511u);
    uint32_t i2 = (uint32_t)((va >> 21u) & 511u);
    if (!(l1[i1] & 3u)) {
        uint64_t *l2 = g_mmu_pool[g_next_tbl++];
        memset(l2, 0, 4096u);
        l1[i1] = ((uint64_t)(uintptr_t)l2 & FX_MMU_PA_MASK) | 3u;
    }
    uint64_t *l2 = (uint64_t *)(uintptr_t)(l1[i1] & FX_MMU_PA_MASK);
    l2[i2] = (pa & UINT64_C(0x0000ffffffe00000)) | attrs | 1u;
    return &l2[i2];
}
static uint64_t *map_4k(uint64_t *l1, uint64_t va, uint64_t pa, uint64_t attrs) {
    uint32_t i1 = (uint32_t)((va >> 30u) & 511u);
    uint32_t i2 = (uint32_t)((va >> 21u) & 511u);
    uint32_t i3 = (uint32_t)((va >> 12u) & 511u);
    if (!(l1[i1] & 3u)) {
        uint64_t *l2 = g_mmu_pool[g_next_tbl++];
        memset(l2, 0, 4096u);
        l1[i1] = ((uint64_t)(uintptr_t)l2 & FX_MMU_PA_MASK) | 3u;
    }
    uint64_t *l2 = (uint64_t *)(uintptr_t)(l1[i1] & FX_MMU_PA_MASK);
    if (!(l2[i2] & 3u)) {
        uint64_t *l3 = g_mmu_pool[g_next_tbl++];
        memset(l3, 0, 4096u);
        l2[i2] = ((uint64_t)(uintptr_t)l3 & FX_MMU_PA_MASK) | 3u;
    }
    uint64_t *l3 = (uint64_t *)(uintptr_t)(l2[i2] & FX_MMU_PA_MASK);
    l3[i3] = (pa & FX_MMU_PA_MASK) | attrs | 3u;
    return &l3[i3];
}
static void unmap_4k(uint64_t *l1, uint64_t va) {
    uint32_t i1 = (uint32_t)((va >> 30u) & 511u);
    if ((l1[i1] & 3u) != 3u) return;
    uint64_t *l2 = (uint64_t *)(uintptr_t)(l1[i1] & FX_MMU_PA_MASK);
    uint32_t i2 = (uint32_t)((va >> 21u) & 511u);
    if ((l2[i2] & 3u) != 3u) return;
    uint64_t *l3 = (uint64_t *)(uintptr_t)(l2[i2] & FX_MMU_PA_MASK);
    uint32_t i3 = (uint32_t)((va >> 12u) & 511u);
    l3[i3] = 0u;
}
static uintptr_t find_mapped_va_for_pa(uint64_t pa) {
    static const uintptr_t cands[] = {
        0x50100000ULL, 0x50102000ULL, 0x50110000ULL, 0x50111000ULL, TEST_CONTROL_ADDRESS
    };
    uint64_t *r0 = g_mmu_pool[0];
    for (uint32_t k = 0u; k < (uint32_t)(sizeof(cands) / sizeof(cands[0])); ++k) {
        uint64_t va = cands[k];
        uint32_t i1 = (uint32_t)((va >> 30u) & 511u);
        if ((r0[i1] & 3u) != 3u) continue;
        uint64_t *l2 = (uint64_t *)(uintptr_t)(r0[i1] & FX_MMU_PA_MASK);
        uint32_t i2 = (uint32_t)((va >> 21u) & 511u);
        if ((l2[i2] & 3u) != 3u) continue;
        uint64_t *l3 = (uint64_t *)(uintptr_t)(l2[i2] & FX_MMU_PA_MASK);
        uint32_t i3 = (uint32_t)((va >> 12u) & 511u);
        if ((l3[i3] & 3u) == 3u && (l3[i3] & FX_MMU_PA_MASK) == pa) return (uintptr_t)va;
    }
    return 0u;
}

static void *mock_heap_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uintptr_t p = (g_heap_cur + 63u) & ~(uintptr_t)63u;
    g_heap_cur = p + (bytes ? bytes : 64u);
    ++g_live_boot_allocs;
    ++g_total_boot_allocs;
    return (void *)p;
}
static void mock_heap_free(void *p) {
    if (p && g_live_boot_allocs > 0u) --g_live_boot_allocs;
}
static int32_t mock_task_delay(uint32_t ticks) { (void)ticks; return 0; }
static void mock_invalidate_all(void) {}
static uint32_t mock_drive_index(const char *d) { (void)d; return 0u; }
static uint32_t mock_drive_status(uint32_t idx) { (void)idx; return g_mount_status; }

static int32_t mock_ctx_attr(void *view, uint64_t va, uint32_t *out, int32_t flag) {
    (void)view; (void)flag;
    if (g_fail_nonprim_attr && va == 0x50102000ULL) return -1;
    *out = (va >= FX_BOOT_DDR_MIN && va < TEST_CONTROL_ADDRESS) ? 0u : 3u;
    return 0;
}
static int32_t mock_ctx_map(void *view_v, uint64_t va, uint64_t len, uint64_t pa,
                            uint32_t mode, uint32_t z, int32_t flag) {
    (void)len; (void)z; (void)flag;
    FxNativeMmuContext *v = (FxNativeMmuContext *)view_v;
    uint64_t *root = (uint64_t *)(uintptr_t)v->root;
    uint64_t attrs = (1ULL << 10) | 0x300ULL | ((mode & 3u) ? (1ULL << 7) : 0ULL);
    map_4k(root, va, pa, attrs);
    if (root == g_mmu_pool[0] && va >= (TEST_ALIAS_ADDRESS + 0x10000ULL) &&
        va < (TEST_ALIAS_ADDRESS + 0x20000ULL)) {
        uint32_t idx = (uint32_t)((va - (TEST_ALIAS_ADDRESS + 0x10000ULL)) >> 12u);
        uintptr_t src_va = find_mapped_va_for_pa(pa);
        if (idx < 16u) {
            drv_alias_targets[idx] = src_va;
            if (src_va) memcpy((void *)(uintptr_t)va, (const void *)src_va, 4096u);
        }
    }
    return 0;
}
static int32_t mock_ctx_unmap(void *view_v, uint64_t va, uint64_t len, uint32_t z, int32_t flag) {
    (void)len; (void)z; (void)flag;
    FxNativeMmuContext *v = (FxNativeMmuContext *)view_v;
    unmap_4k((uint64_t *)(uintptr_t)v->root, va);
    return 0;
}
static FxResult dummy_copy(uint32_t off, const void *d, uint32_t b) {
    (void)off; (void)d; (void)b;
    return FX_OK;
}

static FxPortInstallSpec g_install_spec;
static FxPortServicesV4 g_svc;
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

__attribute__((noinline)) static void poison_call_stack(void) {
    volatile uint8_t trash[768];
    for (uint32_t i = 0u; i < sizeof(trash); ++i) trash[i] = 0xDEu;
}

uint32_t drv_run_cpi_suite(uint32_t *out_swapped_ok) {
    /* Initialize EL1 TCR_EL1 (T0SZ=25, 39-bit VA, 4KiB TG0) and MAIR_EL1 (idx0 = 0xFF WBWA) directly */
    __asm__ volatile("msr tcr_el1, %0; msr mair_el1, %1; isb" :: "r"(UINT64_C(25)), "r"(UINT64_C(0xFF)) : "memory");
    FxNativeMmuContext *mmu = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    memset(mmu, 0, sizeof(*mmu));
    memset(g_mmu_pool, 0, sizeof(g_mmu_pool));
    g_next_tbl = 4u;

    g_install_spec = (FxPortInstallSpec){
        .routes = fx_card_port_routes,
        .route_count = 2u,
        .max_drive_index = 7u,
        .phase_word = &fx_card_port_phase,
        .ddr_min = FX_BOOT_DDR_MIN,
        .ddr_max = FX_BOOT_DDR_MAX,
        .control_address = TEST_CONTROL_ADDRESS,
        .alias_address = TEST_ALIAS_ADDRESS,
        .mmu_context = FX_BOOT_MMU_CONTEXT,
        .ctx_map = (uintptr_t)mock_ctx_map,
        .ctx_unmap = (uintptr_t)mock_ctx_unmap,
        .ctx_protect = FX_BOOT_CTX_PROTECT,
        .ctx_attributes = (uintptr_t)mock_ctx_attr,
        .boot_map = FX_BOOT_MAP,
        .boot_unmap = FX_BOOT_UNMAP,
        .boot_attributes = (uintptr_t)mock_ctx_attr,
        .invalidate_all = (uintptr_t)mock_invalidate_all,
        .drive_index = (uintptr_t)mock_drive_index,
        .drive_status = (uintptr_t)mock_drive_status,
        .heap_allocate = (uintptr_t)mock_heap_alloc,
        .heap_release = (uintptr_t)mock_heap_free,
        .task_delay = (uintptr_t)mock_task_delay,
        .boot_drive = (uint32_t)'A',
    };
    g_svc = (FxPortServicesV4){
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
        .install = &g_install_spec,
    };

    /* Four roots in g_mmu_pool[0..3] */
    uint64_t *r0 = g_mmu_pool[0];
    uint64_t *r1 = g_mmu_pool[1];
    uint64_t *r2 = g_mmu_pool[2];
    uint64_t *r3 = g_mmu_pool[3];
    mmu->root = (uintptr_t)r0;
    mmu->physical_root = (uint64_t)(uintptr_t)r0;
    mmu->pool = (uintptr_t)g_mmu_pool;
    mmu->physical_pool = (uint64_t)(uintptr_t)g_mmu_pool;
    mmu->pages = 48u;
    mmu->private_roots = 1u;
    mmu->roots[0] = (uintptr_t)r1;
    mmu->roots[1] = (uintptr_t)r1;
    mmu->roots[2] = (uintptr_t)r0;

    /* Map control page (RO) and control alias (RW) to same DDR PA TEST_CONTROL_ADDRESS in r0 */
    (void)map_4k(r0, TEST_CONTROL_ADDRESS, TEST_CONTROL_ADDRESS, (1ULL << 10) | (1ULL << 7) | 0x300ULL);
    (void)map_4k(r0, TEST_ALIAS_ADDRESS, TEST_CONTROL_ADDRESS, (1ULL << 10) | 0x300ULL);

    /* Map primitive XIP page 0x50100000 and non-primitive XIP page 0x50102000 (RO=1<<7, AF=1<<10) in BOTH r0 and r1 */
    uint64_t *pte_r0 = map_4k(r0, 0x50100000ULL, 0x50100000ULL, (1ULL << 10) | (1ULL << 7));
    uint64_t *pte_r1 = map_4k(r1, 0x50100000ULL, 0x50100000ULL, (1ULL << 10) | (1ULL << 7));
    (void)map_4k(r0, 0x50102000ULL, 0x50102000ULL, (1ULL << 10) | (1ULL << 7));
    (void)map_4k(r1, 0x50102000ULL, 0x50102000ULL, (1ULL << 10) | (1ULL << 7));

    /* Map DDR heap pages starting at exact FX_BOOT_DDR_MIN (0x52000000..0x52080000) as RW (AP[2]=0) */
    uint64_t *ddr_ptes[128];
    for (uint32_t p = 0u; p < 128u; ++p) {
        uint64_t va = FX_BOOT_DDR_MIN + (uint64_t)p * 4096ULL;
        ddr_ptes[p] = map_4k(r0, va, va, (1ULL << 10) | 0x300ULL);
    }

    /* Seed route preimages at 0x50100010 (primitive page) and 0x50102020 (non-primitive page) */
    *(volatile uint32_t *)(uintptr_t)0x50100010ULL = 0xD503201Fu;
    *(volatile uint32_t *)(uintptr_t)0x50102020ULL = 0xAA0003E0u;

    FxCardPayloadBoot boot;
    memset(&boot, 0, sizeof(boot));
    boot.abi = FX_CARD_PAYLOAD_ABI;
    boot.bytes = sizeof(boot);
    boot.copy = dummy_copy;
    boot.capacity = 4096u;
    boot.arena_address = 0x50200000ULL;
    boot.control_address = TEST_CONTROL_ADDRESS;
    boot.alias_address = TEST_ALIAS_ADDRESS;

    /* 1. Shutdown notify / cancel / boot_aborted */
    memset((void *)(uintptr_t)TEST_CONTROL_ADDRESS, 0, 64u);
    *(volatile uint32_t *)(uintptr_t)TEST_CONTROL_ADDRESS = 1u; /* phase != 0 so gate abort latches */
    g_mount_status = 0u;
    if (fx_card_port_boot_aborted() != 0) return 10u;
    fx_card_port_notify_shutdown();
    if (fx_card_port_boot_aborted() != 1) return 11u;
    fx_card_port_cancel_shutdown();
    if (fx_card_port_boot_aborted() != 0) return 12u;
    if (fx_card_port_card_mounted() != 1) return 13u;

    /* 2. Exact delta == +(1 << 27) out-of-range B/BL rejection */
    fx_card_port_routes[0] = (FxPortRoute){0x50000100ULL, 0x50100010u, 0xD503201Fu, 1u, 0u};
    fx_card_port_routes[1] = (FxPortRoute){0x50000100ULL, 0x50102020u, 0xAA0003E0u, 0u, 0u};
    boot.arena_address = 0x50100010ULL + (UINT64_C(1) << 27);
    if (fx_card_port_install(&boot) != FX_INTEGRITY) return 20u;
    boot.arena_address = 0x50200000ULL;

    /* 3. Non-primitive XIP page returning FX_CAPABILITY from op_ensure_ddr_copy MUST NOT enter xip_swap_mmu_page! */
    *(volatile uint32_t *)(uintptr_t)0x50102010ULL = 0xD503201Fu;
    fx_card_port_routes[0] = (FxPortRoute){0x50000100ULL, 0x50102010u, 0xD503201Fu, 1u, 0u};
    g_fail_nonprim_attr = 1u;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 30u;
    g_fail_nonprim_attr = 0u;
    fx_card_port_routes[0] = (FxPortRoute){0x50000100ULL, 0x50100010u, 0xD503201Fu, 1u, 0u};

    /* 3b. Writable XIP source PTE (!xip_source_pte_ok) MUST fail xip_precheck_roots BEFORE xip_alloc! */
    *pte_r0 &= ~(1ULL << 7);
    uint32_t tot_before_pre = g_total_boot_allocs;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 35u;
    /* Only FxInstallScratch (1 alloc) is allowed; xip_alloc MUST NOT run! */
    if (g_total_boot_allocs != tot_before_pre + 1u) return 36u;
    *pte_r0 |= (1ULL << 7);

    /* 4. xip_swap_mmu_page failure when allocated DDR leaf is Read-Only -> MUST call heap_release! */
    for (uint32_t p = 0u; p < 128u; ++p) *ddr_ptes[p] |= (1ULL << 7); /* set AP[2] RO */
    uint32_t live_before = g_live_boot_allocs;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 40u;
    if (g_live_boot_allocs != live_before) return 41u;
    for (uint32_t p = 0u; p < 128u; ++p) *ddr_ptes[p] &= ~(1ULL << 7); /* restore RW */
    /* Rewind bump pointer to exact FX_BOOT_DDR_MIN so step 5 swaps scratch + 0x50100000 cleanly in DDR! */
    g_heap_cur = FX_BOOT_DDR_MIN;

    /* 5. Post-write ABORT rollback -> MUST call op_clean(dst, 4u) during BOTH write AND rollback,
     *    AND xip_swap_mmu_page MUST swap BOTH pte_r0 and pte_r1 with poisoned stack (2 BBM tlbi executions)! */
    drv_dc_install_count = 0u;
    drv_ic_count = 0u;
    /* ic #1: inside op_ensure_ddr_copy(0x50102000), ic #2: right after route branch writes in inst_commit_phase! */
    drv_abort_on_ic_seq = 2u;
    poison_call_stack();
    FxResult r_ab = fx_card_port_install(&boot);
    drv_abort_on_ic_seq = 0u;
    if (r_ab != FX_INTERRUPTED) return 50u;
    if (drv_dc_install_count != 4u) return 51u; /* 2 routes written + 2 routes rolled back = 4! */
    if ((*pte_r0 & FX_MMU_PA_MASK) < FX_BOOT_DDR_MIN || (*pte_r0 & FX_MMU_PA_MASK) >= FX_BOOT_DDR_MAX) return 52u;
    if ((*pte_r1 & FX_MMU_PA_MASK) != (*pte_r0 & FX_MMU_PA_MASK)) return 53u;
    if (*(volatile uint32_t *)(uintptr_t)0x50100010ULL != 0xD503201Fu) return 54u;
    if (*(volatile uint32_t *)(uintptr_t)0x50102020ULL != 0xAA0003E0u) return 55u;

    /* 6. Clean install after clearing ABORT */
    *(volatile uint32_t *)(uintptr_t)(TEST_CONTROL_ADDRESS + 4u) = 0u;
    *(volatile uint32_t *)(uintptr_t)(TEST_ALIAS_ADDRESS + 4u) = 0u;
    if (fx_card_port_install(&boot) != FX_OK) return 60u;
    if (atomic_load(&fx_card_port_phase) != 1u) return 61u;

    /* 7. 2 MiB L2 block split + multi-entry L3 pool rollback (xip_return_l3_pa MUST match BOTH pa AND in_use!) */
    atomic_store(&fx_card_port_phase, 0u);
    *(volatile uint32_t *)(uintptr_t)0x50110010ULL = 0xD503201Fu;
    *(volatile uint32_t *)(uintptr_t)0x50111020ULL = 0xD503201Fu;
    *(volatile uint32_t *)(uintptr_t)0x50102020ULL = 0xAA0003E0u;
    (void)map_4k(r0, 0x50110000ULL, 0x50110000ULL, (1ULL << 10) | (1ULL << 7));
    uint64_t *r1_l2_slot = map_2m(r1, 0x50000000ULL, 0x50000000ULL, (1ULL << 10) | (1ULL << 7));
    fx_card_port_routes[0] = (FxPortRoute){0x50000100ULL, 0x50110010u, 0xD503201Fu, 1u, 0u};
    fx_card_port_routes[1] = (FxPortRoute){0x50000100ULL, 0x50102020u, 0xAA0003E0u, 0u, 0u};
    if (fx_card_port_install(&boot) != FX_OK) return 70u;
    uint64_t *r1_split_l3 = (uint64_t *)(uintptr_t)((*r1_l2_slot) & FX_MMU_PA_MASK);
    if ((r1_split_l3[0x110] & FX_MMU_PA_MASK) < FX_BOOT_DDR_MIN) return 71u;

    atomic_store(&fx_card_port_phase, 0u);
    (void)map_4k(r0, 0x50111000ULL, 0x50111000ULL, (1ULL << 10) | (1ULL << 7));
    (void)map_2m(r2, 0x50000000ULL, 0x50000000ULL, (1ULL << 10) | (1ULL << 7));
    uint64_t *pte_r3 = map_4k(r3, 0x50111000ULL, 0x50111000ULL, (1ULL << 10) | (1ULL << 7));
    mmu->roots[0] = (uintptr_t)r1;
    mmu->roots[1] = (uintptr_t)r2;
    mmu->roots[2] = (uintptr_t)r3;
    fx_card_port_routes[0] = (FxPortRoute){0x50000100ULL, 0x50111020u, 0xD503201Fu, 1u, 0u};
    *(volatile uint32_t *)(uintptr_t)0x50102020ULL = 0xAA0003E0u;
    drv_corrupt_pte_ptr = (uintptr_t)pte_r3;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 72u;
    drv_corrupt_pte_ptr = 0u;
    *pte_r3 |= (1ULL << 7);
    if (fx_card_port_install(&boot) != FX_OK) return 73u;
    if ((r1_split_l3[0x110] & FX_MMU_PA_MASK) < FX_BOOT_DDR_MIN) return 74u;

    *out_swapped_ok = 1u;
    return 0u;
}
''', encoding='ascii', newline='\n')

            srcs = [
                drv_c,
                ROOT / 'src' / 'card_port_install.c',
                ROOT / 'src' / 'card_port_xip.c',
                ROOT / 'src' / 'native_mmu_engine.c',
                ROOT / 'src' / 'mmu_geometry.c',
                ROOT / 'src' / 'memory.c',
            ]
            flags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1',
                '-Wall', '-Wextra', '-Werror',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1',
                '-I', str(td),
                '-I', str(ROOT / 'include'),
                '-I', str(ROOT / 'src'),
            ]
            objs: list[str] = []
            for idx, s in enumerate(srcs):
                obj = td / f'o{idx}.o'
                r = subprocess.run([*flags, '-c', str(s), '-o', str(obj)], capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    self.fail(f'card_port_install AArch64 compile failed ({s.name}):\n{r.stderr}')
                objs.append(str(obj))

            ld_script = td / 'cpi.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0x50000000;\n'
                '  .text : { *(.text .text.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .rodata : { *(.rodata .rodata.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .data : { *(.data .data.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .bss : { *(.bss .bss.* COMMON) }\n'
                '}\n',
                encoding='ascii',
                newline='\n',
            )
            elf = td / 'cpi.elf'
            bin_p = td / 'cpi.bin'
            lr = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '--undefined=drv_run_cpi_suite',
                 '--undefined=drv_abort_on_ic_seq', '--undefined=drv_ic_count',
                 '--undefined=drv_dc_install_count', '--undefined=drv_corrupt_pte_ptr',
                 '--undefined=drv_alias_targets',
                 *objs, '-o', str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            if lr.returncode != 0:
                self.fail(f'card_port_install link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(bin_p)], check=True, timeout=30)
            syms: dict[str, int] = {}
            sym_sizes: dict[str, int] = {}
            for line in subprocess.check_output([nm, '--defined-only', '-S', str(elf)], text=True).splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    syms[parts[3]] = int(parts[0], 16)
                    sym_sizes[parts[3]] = int(parts[1], 16)
                elif len(parts) == 3:
                    syms[parts[2]] = int(parts[0], 16)

            img = bin_p.read_bytes()
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            code_map_sz = ((len(img) + 0x10000 + 0xFFF) & ~0xFFF)
            uc.mem_map(0x50000000, max(code_map_sz, 0x00400000))
            uc.mem_map(0x51000000, 0x00080000)  # stack
            uc.mem_map(0x52000000, 0x01000000)  # DDR heap + control/alias pages
            uc.mem_map(0x54000000, 0x00040000)  # MMU ctx + scratch
            uc.mem_write(0x50000000, img)

            halt_va = 0x503FF000
            uc.mem_write(halt_va, struct.pack('<I', 0xD421FFE0))

            # Walk real 3-level page table in r0 for `at s1e1r` / `at s1e1w` (fx_translation_probe)!
            r0_base = syms['g_mmu_pool']
            def _walk_r0(u, va: int, is_write: bool) -> int:
                i1 = (va >> 30) & 511
                e1 = struct.unpack('<Q', u.mem_read(r0_base + i1 * 8, 8))[0]
                if (e1 & 3) != 3:
                    return 1
                l2 = e1 & 0x0000FFFFFFFFF000
                i2 = (va >> 21) & 511
                e2 = struct.unpack('<Q', u.mem_read(l2 + i2 * 8, 8))[0]
                if (e2 & 3) == 1:
                    if is_write and (e2 & (1 << 7)):
                        return 1
                    return ((e2 & 0x0000FFFFFFE00000) | (va & 0x1FF000))
                if (e2 & 3) != 3:
                    return 1
                l3 = e2 & 0x0000FFFFFFFFF000
                i3 = (va >> 12) & 511
                e3 = struct.unpack('<Q', u.mem_read(l3 + i3 * 8, 8))[0]
                if (e3 & 3) != 3:
                    return 1
                if is_write and (e3 & (1 << 7)):
                    return 1
                return e3 & 0x0000FFFFFFFFF000

            # Mirror alias page writes to underlying target VA just like hardware VA aliasing!
            alias_targets_va = syms['drv_alias_targets']
            def _on_alias_write(u, access, addr, size, value, ud):
                val_bytes = int(value & ((1 << (size * 8)) - 1)).to_bytes(size, 'little')
                if 0x52F10000 <= addr < 0x52F11000:
                    u.mem_write(0x52F00000 + (addr - 0x52F10000), val_bytes)
                elif 0x52F20000 <= addr < 0x52F30000:
                    idx = (addr - 0x52F20000) >> 12
                    off = addr & 0xFFF
                    tgt = struct.unpack('<Q', u.mem_read(alias_targets_va + idx * 8, 8))[0]
                    if tgt:
                        u.mem_write(tgt + off, val_bytes)
            uc.hook_add(uc_mod.UC_HOOK_MEM_WRITE, _on_alias_write, begin=0x52F10000, end=0x52F2FFFF)

            # Hook `at s1e1r`/`at s1e1w`, `tlbi vmalle1is`, `ic ialluis`, `dc cvau`, and `msr daifset, #3`
            tlbi_count = [0]
            xip_lo = syms['fxi_card_port_xip_swap_mmu_page_spec']
            xip_hi = xip_lo + max(sym_sizes.get('fxi_card_port_xip_swap_mmu_page_spec', 0x400), 0x100)
            abort_seq_va = syms['drv_abort_on_ic_seq']
            ic_cnt_va = syms['drv_ic_count']
            dc_cnt_va = syms['drv_dc_install_count']
            corrupt_pte_va = syms['drv_corrupt_pte_ptr']
            xregs = [getattr(a64, f'UC_ARM64_REG_X{i}') for i in range(31)]

            for off in range(0, len(img) - 4, 4):
                insn = struct.unpack_from('<I', img, off)[0]
                pc = 0x50000000 + off
                if insn == 0xD508831F:  # tlbi vmalle1is
                    uc.hook_add(uc_mod.UC_HOOK_CODE, lambda u, a, s, d: tlbi_count.__setitem__(0, tlbi_count[0] + 1), begin=pc, end=pc)
                elif (insn & 0xFFFFFFE0) in (0xD5087800, 0xD5087820):  # at s1e1r / at s1e1w
                    is_wr = ((insn & 0xFFFFFFE0) == 0xD5087820)
                    rt = insn & 31
                    latched = [0]
                    def _pre_at(u, a, s, d, _rt=rt, _lat=latched):
                        _lat[0] = u.reg_read(xregs[_rt]) if _rt < 31 else 0
                    def _post_at(u, a, s, d, _wr=is_wr, _lat=latched):
                        u.reg_write(a64.UC_ARM64_REG_PAR_EL1, _walk_r0(u, _lat[0], _wr))
                    uc.hook_add(uc_mod.UC_HOOK_CODE, _pre_at, begin=pc, end=pc)
                    uc.hook_add(uc_mod.UC_HOOK_CODE, _post_at, begin=pc + 4, end=pc + 4)
                elif insn == 0xD508711F and not (xip_lo <= pc < xip_hi):  # ic ialluis in card_port_install.c
                    def _on_ic(u, a, s, d):
                        cnt = struct.unpack('<I', u.mem_read(ic_cnt_va, 4))[0] + 1
                        u.mem_write(ic_cnt_va, struct.pack('<I', cnt))
                        arm = struct.unpack('<I', u.mem_read(abort_seq_va, 4))[0]
                        if arm and cnt == arm:
                            cur = struct.unpack('<I', u.mem_read(0x52F00004, 4))[0]
                            u.mem_write(0x52F00004, struct.pack('<I', cur | 4))  # FX_BOOT_GATE_ABORT
                            u.mem_write(0x52F10004, struct.pack('<I', cur | 4))
                    uc.hook_add(uc_mod.UC_HOOK_CODE, _on_ic, begin=pc, end=pc)
                elif (insn & 0xFFFFFFE0) == 0xD50B7B20 and not (xip_lo <= pc < xip_hi):  # dc cvau in card_port_install.c
                    rt = insn & 31
                    def _on_dc(u, a, s, d, _rt=rt):
                        va = u.reg_read(xregs[_rt]) if _rt < 31 else 0
                        if 0x52F20000 <= va < 0x52F30000:
                            cnt = struct.unpack('<I', u.mem_read(dc_cnt_va, 4))[0] + 1
                            u.mem_write(dc_cnt_va, struct.pack('<I', cnt))
                    uc.hook_add(uc_mod.UC_HOOK_CODE, _on_dc, begin=pc, end=pc)
                elif insn == 0xD50343DF and (xip_lo <= pc < xip_hi):  # msr daifset, #3 in xip_swap
                    def _on_daif(u, a, s, d):
                        pptr = struct.unpack('<Q', u.mem_read(corrupt_pte_va, 8))[0]
                        if pptr:
                            pte_v = struct.unpack('<Q', u.mem_read(pptr, 8))[0]
                            u.mem_write(pptr, struct.pack('<Q', pte_v & ~(1 << 7)))
                            u.mem_write(corrupt_pte_va, struct.pack('<Q', 0))
                    uc.hook_add(uc_mod.UC_HOOK_CODE, _on_daif, begin=pc, end=pc)

            def _on_intr(u, intno, ud):
                if u.reg_read(a64.UC_ARM64_REG_PC) == halt_va:
                    u.emu_stop()
                    return
                raise RuntimeError(f'unexpected trap at {hex(u.reg_read(a64.UC_ARM64_REG_PC))}')

            uc.hook_add(uc_mod.UC_HOOK_INTR, _on_intr)
            out_flag_va = 0x54003000
            uc.reg_write(a64.UC_ARM64_REG_X0, out_flag_va)
            uc.reg_write(a64.UC_ARM64_REG_SP, 0x51070000)
            uc.reg_write(a64.UC_ARM64_REG_LR, halt_va)
            uc.emu_start(syms['drv_run_cpi_suite'], halt_va)
            rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            swapped_ok = struct.unpack('<I', uc.mem_read(out_flag_va, 4))[0]
            self.assertEqual(rc, 0, f'drv_run_cpi_suite failed at step {rc}')
            self.assertEqual(swapped_ok, 1)
            # 2 (step 5 swap) + 4 (step 7a BBM L2 split+swap) + 4 (step 7b BBM split+rollback) + 4 (step 7c BBM split+swap) = 14
            self.assertEqual(tlbi_count[0], 14, f'expected 14 BBM tlbi vmalle1is executions, got {tlbi_count[0]}')

    def test_06_port_common_el1_unicorn_branches(self) -> None:
        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 tools required')
            self.skipTest('LLVM AArch64 tools required')
        import unicorn as uc_mod
        import unicorn.arm64_const as a64
        import test_r544_stage2_port_symmetry as sym_mod
        from test_stage4_port_common_el1_unicorn import LINK_SCRIPT, CODE_BASE, _attach_at_s1e1_hooks

        target = 'zr-c110'
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_clos_pc6_') as td_s:
            td = Path(td_s)
            profile = sym_mod._write_profile_headers(td, ROOT, target)
            srcs, inc_dirs, stage2 = sym_mod._collect_target_sources(ROOT, target)
            self.assertTrue(stage2)

            # Augment driver.c so nvm_clear / nvm_status are controllable & observable from C/Unicorn!
            raw_drv = sym_mod._driver_c_for_target(target, stage2)
            raw_drv = raw_drv.replace(
                'int fx_card_port_nvm_clear(void) { return FX_OK; }\n'
                'uint32_t fx_card_port_nvm_status(int a) { (void)a; return 0u; }',
                'volatile int drv_nvm_clear_rc = FX_OK;\n'
                'volatile uint32_t drv_nvm_clear_calls = 0u;\n'
                'volatile uint32_t drv_nvm_status_val = 0u;\n'
                'int fx_card_port_nvm_clear(void) { ++drv_nvm_clear_calls; return drv_nvm_clear_rc; }\n'
                'uint32_t fx_card_port_nvm_status(int a) { (void)a; return drv_nvm_status_val; }'
            )
            drv_c = td / 'driver.c'
            drv_c.write_text(raw_drv, encoding='ascii', newline='\n')

            extra_c = td / 'pc_closure.c'
            extra_c.write_text(r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_virtual.h"
#include <stdatomic.h>
#include <stdint.h>

extern volatile uint32_t drv_boot_aborted;
extern volatile uint32_t drv_card_mounted;
extern volatile uintptr_t drv_port_state;
extern volatile int drv_nvm_clear_rc;
extern volatile uint32_t drv_nvm_clear_calls;
extern volatile uint32_t drv_nvm_status_val;

/* Helpers exposing exact struct field addresses/values to Unicorn Python harness without offset guessing */
uintptr_t drv_addr_text_lock(FxPortState *s) { return (uintptr_t)&s->text_lock; }
uintptr_t drv_addr_boot_settled(FxPortState *s) { return (uintptr_t)&s->boot_settled; }
uintptr_t drv_addr_sd_done_ep(FxPortState *s) { return (uintptr_t)&fx_port_core_startup(s)->shutdown_done_epoch; }
uintptr_t drv_addr_sd_ep(FxPortState *s) { return (uintptr_t)&fx_port_core_startup(s)->shutdown_epoch; }
uintptr_t drv_core_menu_page(FxPortState *s) { return (uintptr_t)&fx_port_core_menu(s)->page; }

/* Test port_lifecycle.c null-state attach/wait, task_start partial/full failures, settle & delay logic */
uint32_t drv_test_lifecycle_edges(uint32_t mode, uint32_t arg) {
    if (mode == 1u) {
        /* wait_boot_ready / ensure_loader_started when s != NULL vs s == NULL */
        FxPortState *s = fx_port_state();
        if (!s) return 101u;
        return atomic_load(&s->boot_settled);
    }
    if (mode == 2u) {
        /* Check task_stack retention vs release after fx_port_ensure_loader_started */
        FxPortState *s = fx_port_ensure_early_state();
        if (!s) return 201u;
        fx_port_ensure_loader_started(s);
        int has_stack = atomic_load(&s->task_stack) != NULL;
        uint32_t err = atomic_load(&s->task_start_error);
        if (arg == 0u) {
            /* TASK_CREATE failed (id < 1): stack MUST have been released (task_stack == NULL) and err != 0 */
            return (!has_stack && err != 0u) ? 0u : 202u;
        }
        /* TASK_CREATE succeeded (id == 1) and TASK_RESUME failed: stack MUST be retained! */
        return (has_stack && s->task.id == 1 && err != 0u) ? 0u : 203u;
    }
    if (mode == 3u) {
        /* Configure startup state for loader() single-step ticks:
         * arg 0: clear_nvm_requested=0 -> nvm_clear MUST NOT run (AM019)
         * arg 1: clear_nvm_requested=1 + FX_BUSY -> re-latches clear_nvm_requested=1 (AM018)
         * arg 2: clear_nvm_requested=1 + FX_OK -> clears clear_nvm_requested=0 (AM018)
         * arg 3: IO_ERROR + card_mounted=0 + journal.error=FX_IO + inspect_attempts=98 -> after 1 tick (99) NOT settled! (AM020)
         * arg 4: one more tick (100) -> MUST settle! (AM017)
         * arg 5: ptp_active=1, ptp.enabled=1, executions=0 -> delay==10; bump executions=1 -> delay==1! (AM024)
         * arg 6: config_error unchanged vs changed -> refresh_core only on change! (AM028) */
        FxPortState *s = fx_port_state();
        FxStartupService *st = fx_port_core_startup(s);
        if (arg == 0u) {
            drv_nvm_clear_calls = 0u;
            atomic_store(&s->clear_nvm_requested, 0u);
            return 0u;
        }
        if (arg == 1u) {
            if (drv_nvm_clear_calls != 0u) return 301u;
            drv_nvm_clear_rc = FX_BUSY;
            atomic_store(&s->clear_nvm_requested, 1u);
            return 0u;
        }
        if (arg == 2u) {
            if (drv_nvm_clear_calls != 1u || atomic_load(&s->clear_nvm_requested) != 1u) return 302u;
            drv_nvm_clear_rc = FX_OK;
            return 0u;
        }
        if (arg == 3u) {
            if (drv_nvm_clear_calls != 2u || atomic_load(&s->clear_nvm_requested) != 0u) return 303u;
            drv_card_mounted = 0u;
            atomic_store(&s->boot_settled, 0u);
            st->automatic_attempted = 0u;
            st->journal.phase = FX_STARTUP_IO_ERROR;
            st->journal.error = FX_IO;
            atomic_store(&st->phase, FX_STARTUP_IO_ERROR);
            atomic_store(&st->error, FX_IO);
            st->inspect_attempts = 98u; /* tick will increment to 99u (< 100u!) */
            return 0u;
        }
        if (arg == 4u) {
            /* After 99th attempt, boot_settled MUST STILL BE 0! */
            if (atomic_load(&s->boot_settled) != 0u || st->inspect_attempts != 99u) return 304u;
            return 0u;
        }
        if (arg == 5u) {
            /* After 100th attempt, boot_settled MUST BE 1! */
            if (atomic_load(&s->boot_settled) != 1u || st->inspect_attempts != 100u) return 305u;
            FxPtp *ptp = fx_port_core_ptp(s);
            atomic_store(&ptp->enabled, 1u);
            ptp->executions = 0u;
            /* Disable lw->initialized temporarily so loader() calls fx_port_task_delay_ticks(delay) directly! */
            fx_port_core_loader_wait(s)->initialized = 0u;
            return 0u;
        }
        if (arg == 6u) {
            FxPtp *ptp = fx_port_core_ptp(s);
            ptp->executions = 1u;
            return 0u;
        }
        if (arg == 7u) {
            /* Mutate config_error? No, loader reads old_cfg_err BEFORE tick and compares AFTER tick.
             * If startup->command == FX_START_AUTO_ON and io fails, tick updates config_error! */
            st->journal.phase = FX_STARTUP_READY;
            atomic_store(&st->phase, FX_STARTUP_READY);
            atomic_store(&st->config_error, FX_OK);
            atomic_store(&st->command, FX_START_AUTO_ON);
            return 0u;
        }
    }
    if (mode == 4u) {
        /* EVT_SHUTDOWN message buffer (event ID at +32) */
        uint8_t msg[48];
        memset(msg, 0, sizeof(msg));
        *(uint32_t *)(msg + 32u) = arg;
        (void)fx_port_system_dispatch(msg, 0u);
        return 0u;
    }
    return 999u;
}

/* Test port_menu_ui.c branches & action callbacks directly */
uint32_t drv_test_menu_ui_edges(uint32_t mode) {
    FxPortState *s = fx_port_state();
    if (mode == 1u) {
        /* AM051 & AM053: fx_port_text_ensure(NULL, 10) and unattached state MUST return 0 without faulting */
        if (fx_port_text_ensure(NULL, 10u) != 0) return 401u;
        uint32_t saved = atomic_exchange(&s->menu_attached, 0u);
        int r_un = fx_port_text_ensure(s, 10u);
        atomic_store(&s->menu_attached, saved);
        if (r_un != 0) return 402u;
        /* AM056: fx_port_page_opened(NULL) MUST return 1u without faulting on NULL page */
        if (fx_port_page_opened(NULL) != 1u) return 403u;
        return 0u;
    }
    if (mode == 2u) {
        /* AM049 & AM052: contended s->text_lock == 1u */
        atomic_store(&s->text_lock, 1u);
        int r = fx_port_text_ensure(s, FX_PORT_TEXT_BASE + fx_port_text_count() + 128u);
        atomic_store(&s->text_lock, 0u);
        return (uint32_t)r;
    }
    if (mode == 3u) {
        /* AM050: fx_port_text_ensure grow success vs OOM failure (exceed current bank->capacity!) */
        FxNativeTextBank *tb = atomic_load(&s->text_bank);
        return (uint32_t)fx_port_text_ensure(s, tb->capacity + 1u);
    }
    if (mode == 4u) {
        /* AM054: verify setup.count == FX_PORT_SETUP_STOCK_ROW_COUNT + 2 and entry_events[0..1] populated,
         * while s->events[2] remained stock (NOT overwritten by r==2!) */
        if (s->setup.count != FX_PORT_SETUP_STOCK_ROW_COUNT + 2u) return 440u;
        if (s->events[0] != (uintptr_t)s->entry_events[0]) return 441u;
        if (s->events[1] != (uintptr_t)s->entry_events[1]) return 442u;
        if (s->events[2] == (uintptr_t)s->entry_events[2]) return 443u;

        /* AM059: fx_port_menu_page(2u, FX_NATIVE_EXTENSION_PAGE_LIMIT) MUST return stock page (or NULL if out of stock,
         * specifically NOT dispatching to ui_dispatch for id == LIMIT)! Put a sentinel page at stock slot LIMIT! */
        FxNativePage *p_lim = fx_port_menu_page(2u, FX_NATIVE_EXTENSION_PAGE_LIMIT);
        FxNativePage *p_stk = fx_port_stock_page(2u, FX_NATIVE_EXTENSION_PAGE_LIMIT);
        if (p_lim != p_stk) return 444u;

        /* AM057: core_enable_label when activation==1 and phase==1 (mphase < 2u) -> u"Loading" (14 bytes)! */
        FxStartupService *st = fx_port_core_startup(s);
        atomic_store(&st->phase, FX_STARTUP_RUNNING);
        atomic_store(&st->desired, FX_STARTUP_DEMO | FX_STARTUP_AUTO);
        atomic_store(&st->command, 0u);
        atomic_store(&st->config_error, FX_OK);
        atomic_store(&s->activation, 1u);
        atomic_store(&s->phase, 1u);
        const uint16_t *txt = NULL;
        uint32_t tbytes = 0u;
        fx_port_menu_text(0, (int32_t)(FX_PORT_TEXT_BASE + 10u), &txt, &tbytes);
        if (!txt || tbytes != 14u || txt[0] != (uint16_t)'L') return 445u;
        atomic_store(&s->activation, 0u);
        atomic_store(&s->phase, 0u);

        /* Invoke real static row callbacks from cm->events (enable_toggle, reset_settings) to kill AM062 & AM064!
         * (2-canvas fx_port_refresh_core dirty loop is tested in Part C with controllable menu_draw stubs.) */
        FxNativeMenu *cm = fx_port_core_menu(s);
        cm->page.surface = 0u;
        cm->page.content = 0u;
        uint32_t (*fn_enable)(void *) = NULL;
        uint32_t (*fn_reset)(void *) = NULL;
        const FxNativeDescriptor *cd = (const FxNativeDescriptor *)cm->page.descriptor;
        const FxNativeRow *crows = (const FxNativeRow *)cd->rows;
        const uintptr_t *cevs = (const uintptr_t *)cd->events;
        for (uint32_t i = 0u; i < cd->count; ++i) {
            const FxNativeEvent *ev = (const FxNativeEvent *)cevs[i];
            if (crows[i].word[6] == 0x7ff5u && ev) fn_enable = (uint32_t (*)(void *))(uintptr_t)ev[0].callback;
            if (crows[i].word[6] == 0x7ff9u && ev) fn_reset = (uint32_t (*)(void *))(uintptr_t)ev[0].callback;
        }
        if (!fn_enable || !fn_reset) return 447u;

        /* AM062: enable_toggle while shutting down MUST return 1u! */
        uint32_t ep = fx_startup_service_begin_shutdown(st);
        uint32_t eret = fn_enable(NULL);
        (void)fx_startup_service_cancel_shutdown(st);
        (void)ep;
        if (eret != 1u) return 448u;

        /* AM064: reset_settings when phase == READY MUST NOT enqueue FX_START_RESET;
         * when phase == IO_ERROR && error == FX_INTEGRITY MUST enqueue FX_START_RESET! */
        atomic_store(&st->phase, FX_STARTUP_READY);
        atomic_store(&st->error, FX_INTEGRITY);
        atomic_store(&st->command, 0u);
        (void)fn_reset(NULL);
        if (atomic_load(&st->command) != 0u) return 449u;

        atomic_store(&st->phase, FX_STARTUP_IO_ERROR);
        atomic_store(&st->error, FX_INTEGRITY);
        (void)fn_reset(NULL);
        if (atomic_load(&st->command) != FX_START_RESET) return 450u;
        atomic_store(&st->command, 0u);

        /* AM055, AM058, AM060: inspect resolve_row_value indirectly via FxAboutReader page + core_menu page!
         * Note: fx_native_text_prepare writes prepared text IDs or calls hal->ui.text! Let's check row 0x7ff9 when error==FX_IO vs FX_INTEGRITY */
        return 0u;
    }
    return 999u;
}
''', encoding='ascii', newline='\n')

            # Also compile a surgical standalone TU check on port_loader.c + port_menu_ui.c static edge helpers
            # by linking the real zr-c110 ELF with object caching for unmutated files!
            all_srcs = [drv_c, extra_c, *srcs]
            base_flags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                '-DFX_CARD_PORT_INPUTS=1', '-DFX_ZR_TARGET_GEN_HEADER=1',
                '-I', str(td),
                *(arg for inc in inc_dirs for arg in ('-I', str(inc))),
            ]
            cache_dir_env = os.environ.get('FENESTRA_A64_OBJ_CACHE', '').strip()
            cache_dir = Path(cache_dir_env) if cache_dir_env else None
            if cache_dir:
                cache_dir.mkdir(parents=True, exist_ok=True)
            flag_sig = '\0'.join(f for f in base_flags if f != str(td)).encode('utf-8')

            def _compile_cached(idx_src: tuple[int, Path]) -> str:
                idx, src = idx_src
                obj = td / f'o{idx:03d}.o'
                src_bytes = src.read_bytes()
                c_obj: Path | None = None
                if cache_dir and src.parent != td:
                    h = hashlib.sha256(flag_sig + b'\0' + src.name.encode('utf-8') + b'\0' + src_bytes).hexdigest()
                    c_obj = cache_dir / f'{src.stem}_{h[:20]}.o'
                    if c_obj.is_file():
                        shutil.copyfile(c_obj, obj)
                        return str(obj)
                flags = [f for f in base_flags if f != '-mgeneral-regs-only'] if src.suffix == '.S' else base_flags
                r = subprocess.run([*flags, '-c', str(src), '-o', str(obj)], capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    raise AssertionError(f'AArch64 compile failed ({src.name}):\n{r.stderr}')
                if c_obj is not None:
                    tmp_co = cache_dir / f'.tmp_{os.getpid()}_{idx}_{c_obj.name}'
                    try:
                        shutil.copyfile(obj, tmp_co)
                        os.replace(tmp_co, c_obj)
                    except OSError:
                        pass
                return str(obj)

            with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as ex:
                objs = list(ex.map(_compile_cached, enumerate(all_srcs)))

            ld_script = td / 'link.ld'
            ld_script.write_text(LINK_SCRIPT, encoding='ascii', newline='\n')
            rsp = td / 'objs.rsp'
            rsp.write_text('\n'.join(f'"{Path(o).as_posix()}"' for o in objs) + '\n', encoding='ascii', newline='\n')
            keep_syms = [
                'drv_test_lifecycle_edges', 'drv_test_menu_ui_edges',
                'drv_addr_text_lock', 'drv_addr_boot_settled', 'drv_addr_sd_done_ep', 'drv_addr_sd_ep', 'drv_core_menu_page',
                'drv_boot_aborted', 'drv_card_mounted', 'drv_nvm_latch_rc', 'drv_port_state',
                'drv_nvm_clear_rc', 'drv_nvm_clear_calls', 'drv_nvm_status_val',
                'fx_port_card_port_attach', 'fx_port_system_dispatch', 'fx_port_menu_page',
                'fx_port_menu_text', 'fx_port_menu_navigate', 'fx_port_page_opened',
                'fx_port_load_once', 'fx_port_start_modules', 'fx_port_startup_stop',
                'fx_port_ensure_early_state', 'fx_port_ensure_loader_started', 'fx_port_state',
            ]
            elf = td / 'pc6.elf'
            bin_p = td / 'pc6.bin'
            lr = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '--unresolved-symbols=report-all', *[f'--undefined={s}' for s in keep_syms],
                 f'@{rsp}', '-o', str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            if lr.returncode != 0:
                self.fail(f'pc6 link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(bin_p)], check=True, timeout=30)
            syms: dict[str, int] = {}
            for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    syms[parts[2]] = int(parts[0], 16)

            image = {
                'target': target, 'family': 'zr', 'stage2': True,
                'profile': profile, 'bin': bin_p.read_bytes(), 'syms': syms,
                'dir': td, 'obj_map': {},
            }

            def _make_vm() -> sym_mod.PortUnicornVM:
                v = sym_mod.PortUnicornVM(image)
                _attach_at_s1e1_hooks(v.uc, a64, uc_mod, CODE_BASE, image['bin'])
                v._map_range(0x54000000, 0x10000)
                return v

            # ---- Part A: port_lifecycle.c ----
            # A1. Early state OOM -> fx_port_card_port_attach returns FX_BUDGET (4) (AM026 L201)
            FX_STATE = 2
            FX_BUDGET = 4
            vm_oom = _make_vm()
            vm_oom.fail_next_alloc = True
            vm_oom.fail_alloc_min_size = 1
            self.assertEqual(vm_oom.call_fn('fx_port_card_port_attach') & 0xFFFFFFFF, FX_BUDGET)

            # A1b. Lost fx_port_state() anchor before wait_boot_ready -> MUST return FX_STATE (2), NOT FX_OK! (AM197 L174)
            vm_ns = _make_vm()
            vm_ns._stubs[vm_ns.port['TASK_CREATE']] = (
                'TASK_CREATE',
                lambda u: (vm_ns._w64(syms['drv_port_state'], 0), 0)[1],
            )
            self.assertEqual(vm_ns.call_fn('fx_port_card_port_attach', step_bg=False) & 0xFFFFFFFF, FX_STATE)

            # A2. TASK_CREATE fails (returns 0 -> id < 1): 64 KiB stack MUST be released via fx_port_release! (AM022 L160)
            vm_tc0 = _make_vm()
            live_ptrs_tc0: dict[int, int] = {}
            orig_alloc0 = vm_tc0._stubs[vm_tc0.port['HEAP_ALLOCATE']][1]
            def _track_alloc0(u):
                sz = u.reg_read(a64.UC_ARM64_REG_X0)
                p = orig_alloc0(u)
                if p:
                    live_ptrs_tc0[p] = sz
                return p
            def _track_free0(u):
                live_ptrs_tc0.pop(u.reg_read(a64.UC_ARM64_REG_X0), None)
                return 0
            vm_tc0._stubs[vm_tc0.port['HEAP_ALLOCATE']] = ('HEAP_ALLOCATE', _track_alloc0)
            vm_tc0._stubs[vm_tc0.port['HEAP_RELEASE']] = ('HEAP_RELEASE', _track_free0)
            vm_tc0._stubs[vm_tc0.port['TASK_CREATE']] = ('TASK_CREATE', lambda u: 0)
            self.assertEqual(vm_tc0.call_fn('drv_test_lifecycle_edges', 2, 0) & 0xFFFFFFFF, 0)
            self.assertTrue(any(sz == 65552 for sz in vm_tc0.alloc_sizes))
            self.assertFalse(any(sz == 65552 for sz in live_ptrs_tc0.values()))

            # A3. TASK_CREATE returns tid=1, TASK_RESUME returns -1 -> stack MUST be retained! (AM023 L154)
            vm_tr1 = _make_vm()
            vm_tr1._stubs[vm_tr1.port['TASK_CREATE']] = ('TASK_CREATE', lambda u: 1)
            vm_tr1._stubs[vm_tr1.port['TASK_RESUME']] = ('TASK_RESUME', lambda u: 1)
            self.assertEqual(vm_tr1.call_fn('drv_test_lifecycle_edges', 2, 1) & 0xFFFFFFFF, 0)

            # A4. wait_boot_ready exact 1600-step loop, timeout, and delay error (AM025 L181, AM030 L196, AM032 L194)
            vm_wb = _make_vm()
            # Prevent menu auto-attach during early attach so we isolate wait_boot_ready
            saved_desc = vm_wb._r64(vm_wb.setup_page_addr + sym_mod.PAGE_DESC_OFF)
            vm_wb._w64(vm_wb.setup_page_addr + sym_mod.PAGE_DESC_OFF, 0)
            wb_delays = [0]
            def _wb_delay_timeout(u):
                wb_delays[0] += 1
                return 0
            vm_wb._stubs[vm_wb.port['TASK_DELAY']] = ('TASK_DELAY', _wb_delay_timeout)
            # step_bg=False so bg loader does NOT run -> wait_boot_ready runs 1600 steps and returns FX_TIMEOUT (7)!
            FX_TIMEOUT = 7
            FX_IO = 8
            self.assertEqual(vm_wb.call_fn('fx_port_card_port_attach', step_bg=False) & 0xFFFFFFFF, FX_TIMEOUT)
            self.assertEqual(wb_delays[0], 1600)

            # Settle on 1599th delay (step == 1599, 1600th iteration!) -> MUST return FX_OK (0), NOT FX_TIMEOUT! (AM025)
            s_ptr = vm_wb.call_fn('fx_port_state')
            settled_va = vm_wb.call_fn('drv_addr_boot_settled', s_ptr)
            wb_delays[0] = 0
            def _wb_delay_1599(u):
                wb_delays[0] += 1
                if wb_delays[0] == 1599:
                    vm_wb._w32(settled_va, 1)
                return 0
            vm_wb._stubs[vm_wb.port['TASK_DELAY']] = ('TASK_DELAY', _wb_delay_1599)
            self.assertEqual(vm_wb.call_fn('fx_port_card_port_attach', step_bg=False) & 0xFFFFFFFF, 0)

            # Delay returning non-zero -> wait_boot_ready MUST return FX_IO! (AM032)
            vm_wb._w32(settled_va, 0)
            vm_wb._stubs[vm_wb.port['TASK_DELAY']] = ('TASK_DELAY', lambda u: 5)
            self.assertEqual(vm_wb.call_fn('fx_port_card_port_attach', step_bg=False) & 0xFFFFFFFF, FX_IO)

            # A5. Loader background loop + EVT_SHUTDOWN exact 60-step wait + menu_ui edges!
            vm = _make_vm()
            vm.call_fn('fx_port_card_port_attach', step_bg=True)
            s_ptr = vm.call_fn('fx_port_state')
            self.assertNotEqual(s_ptr, 0)

            # Track GUI_LOCK calls for fx_port_refresh_core detection (AM028) and MENU_DRAW_DIRTY calls (AM061)
            gui_lock_calls = [0]
            draw_dirty_calls = [0]
            vm._stubs[vm.port['GUI_LOCK_FN']] = ('GUI_LOCK_FN', lambda u: (gui_lock_calls.__setitem__(0, gui_lock_calls[0] + 1), 0)[1])
            menu_draw_dirty_addr = profile['port'].get('MENU_DRAW_DIRTY', 0)
            # Also hook hal->ui.menu_draw.dirty & current_page -> &core_menu->page
            cm_page = vm.call_fn('drv_core_menu_page', s_ptr)
            vm._stubs[vm.port['GUI_CURRENT_PAGE']] = ('GUI_CURRENT_PAGE', lambda u: cm_page)
            # Register stub on menu_draw.dirty / dispatch if not yet registered
            for fn_k, val_addr in profile['functions'].items():
                if 'dirty' in fn_k.lower() and val_addr not in vm._stubs:
                    vm._register_stub(val_addr, fn_k, lambda u: (draw_dirty_calls.__setitem__(0, draw_dirty_calls[0] + 1), 0)[1])
            if menu_draw_dirty_addr:
                vm._register_stub(menu_draw_dirty_addr, 'MENU_DRAW_DIRTY', lambda u: (draw_dirty_calls.__setitem__(0, draw_dirty_calls[0] + 1), 0)[1])
            # Also wrap GUI_MARK_DIRTY or inspect hal.ui.menu_draw.dirty directly from port_profile!
            for k_pt, v_pt in vm.port.items():
                if 'DIRTY' in k_pt and k_pt != 'GUI_MARK_DIRTY' and isinstance(v_pt, int) and v_pt:
                    vm._register_stub(v_pt, k_pt, lambda u: (draw_dirty_calls.__setitem__(0, draw_dirty_calls[0] + 1), 0)[1])

            # Single-step bg loader through modes 0..7 (kills AM017, AM018, AM019, AM020, AM024, AM028)
            last_bg_delay_ticks = [0]
            orig_td = vm._stubs[vm.port['TASK_DELAY']][1]
            def _bg_td(u):
                if vm._in_bg:
                    last_bg_delay_ticks[0] = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
                    return -999999
                return orig_td(u)
            vm._stubs[vm.port['TASK_DELAY']] = ('TASK_DELAY', _bg_td)

            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 0) & 0xFFFFFFFF, 0)
            vm.step_all_bg_tasks()
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 1) & 0xFFFFFFFF, 0)
            vm.step_all_bg_tasks()
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 2) & 0xFFFFFFFF, 0)
            vm.step_all_bg_tasks()
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 3) & 0xFFFFFFFF, 0)
            orig_copen = vm._stubs[vm.port['CARD_OPEN']][1]
            vm._stubs[vm.port['CARD_OPEN']] = ('CARD_OPEN', lambda u: 0x80000001)
            vm.step_all_bg_tasks()
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 4) & 0xFFFFFFFF, 0)
            vm.step_all_bg_tasks()
            vm._stubs[vm.port['CARD_OPEN']] = ('CARD_OPEN', orig_copen)
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 5) & 0xFFFFFFFF, 0)
            # Stub ZR PTP_LEN_FN (prof->capacity()) from targets/<target>.json for fx_port_ptp_ensure_buffers()!
            import json as _json
            tgt_json = _json.loads((ROOT / 'targets' / f'{target}.json').read_text(encoding='utf-8'))
            zr_am = tgt_json.get('builder_spec', {}).get('addr_map', {})
            ptp_len_fn = zr_am.get('PTP_LEN_FN')
            if ptp_len_fn:
                vm._register_stub(int(ptp_len_fn, 16) if isinstance(ptp_len_fn, str) else int(ptp_len_fn),
                                  'PTP_LEN_FN', lambda u: 0x40000)
            # Make fx_port_menu_ptp_active() return 1 by setting USB_PTP_STATE_PTR to 1!
            if vm.port.get('USB_PTP_STATE_PTR'):
                vm._map_range(vm.port['USB_PTP_STATE_PTR'], 64)
                vm._w32(vm.port['USB_PTP_STATE_PTR'], 1)
            vm.step_all_bg_tasks()
            self.assertEqual(last_bg_delay_ticks[0], 10)  # executions unchanged -> delay == 10! (AM024)
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 6) & 0xFFFFFFFF, 0)
            gui_lock_calls[0] = 0
            vm.step_all_bg_tasks()
            self.assertEqual(last_bg_delay_ticks[0], 1)   # executions changed -> ptp_hot=200 -> delay == 1! (AM024)
            self.assertEqual(gui_lock_calls[0], 0)        # nothing in startup changed -> NO refresh_core! (AM028)

            # Trigger config_error change in startup tick -> refresh_core MUST run! (AM028)
            vm.fail_card_close = True
            self.assertEqual(vm.call_fn('drv_test_lifecycle_edges', 3, 7) & 0xFFFFFFFF, 0)
            vm.step_all_bg_tasks()
            vm.fail_card_close = False
            self.assertGreaterEqual(gui_lock_calls[0], 1)

            # EVT_SHUTDOWN exact 60-step wait loop (AM027 i <= 60, AM029 i < 59)
            sd_delays = [0]
            vm._stubs[vm.port['TASK_DELAY']] = ('TASK_DELAY', lambda u: (sd_delays.__setitem__(0, sd_delays[0] + 1), 0)[1] if not vm._in_bg else -999999)
            vm.call_fn('drv_test_lifecycle_edges', 4, vm.port['EVT_SHUTDOWN'])
            self.assertEqual(sd_delays[0], 60)
            vm.call_fn('drv_test_lifecycle_edges', 4, vm.port['EVT_SHUTDOWN_CANCEL'])

            # Complete shutdown on 59th delay (i == 59, 60th iteration!) -> MUST stop at 59 delays, NOT 60!
            sd_done_va = vm.call_fn('drv_addr_sd_done_ep', s_ptr)
            sd_ep_va = vm.call_fn('drv_addr_sd_ep', s_ptr)
            sd_delays[0] = 0
            def _sd_59(u):
                if vm._in_bg:
                    return -999999
                sd_delays[0] += 1
                if sd_delays[0] == 59:
                    vm._w32(sd_done_va, vm._r32(sd_ep_va) & ~3)
                return 0
            vm._stubs[vm.port['TASK_DELAY']] = ('TASK_DELAY', _sd_59)
            vm.call_fn('drv_test_lifecycle_edges', 4, vm.port['EVT_SHUTDOWN'])
            self.assertEqual(sd_delays[0], 59)
            vm.call_fn('drv_test_lifecycle_edges', 4, vm.port['EVT_SHUTDOWN_CANCEL'])

            # ---- Part B: port_menu_ui.c ----
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 1) & 0xFFFFFFFF, 0)

            # Contended text_lock: never unlocked -> 500 delays & returns 0 (AM049, AM052)
            tl_delays = [0]
            tlock_va = vm.call_fn('drv_addr_text_lock', s_ptr)
            vm._stubs[vm.port['TASK_DELAY']] = ('TASK_DELAY', lambda u: (tl_delays.__setitem__(0, tl_delays[0] + 1), 0)[1])
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 2) & 0xFFFFFFFF, 0)
            self.assertEqual(tl_delays[0], 500)

            # Unlocked on 499th delay -> 500th iteration (tries == 499) acquires lock and returns 1! (AM052)
            tl_delays[0] = 0
            def _tl_499(u):
                tl_delays[0] += 1
                if tl_delays[0] == 499:
                    vm._w32(tlock_va, 0)
                return 0
            vm._stubs[vm.port['TASK_DELAY']] = ('TASK_DELAY', _tl_499)
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 2) & 0xFFFFFFFF, 1)

            # Grow OOM -> returns 0; grow OK -> returns 1 (AM050)
            vm.fail_next_alloc = True
            vm.fail_alloc_min_size = 16
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 3) & 0xFFFFFFFF, 0)
            vm.fail_next_alloc = False
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 3) & 0xFFFFFFFF, 1)

            # Menu UI rows, labels, refresh_core 2 canvases, enable_toggle & reset_settings callbacks!
            self.assertEqual(vm.call_fn('drv_test_menu_ui_edges', 4) & 0xFFFFFFFF, 0)

        # ---- Part C: Standalone AArch64 Unicorn surgical check for port_loader.c + port_menu_ui.c static helpers ----
        self._run_port_loader_and_row_value_unicorn(clang, lld, objcopy, nm, uc_mod, a64)

    def _run_port_loader_and_row_value_unicorn(self, clang: str, lld: str, objcopy: str, nm: str, uc_mod, a64) -> None:
        import test_r544_stage2_port_symmetry as sym_mod
        from test_stage4_port_common_el1_unicorn import LINK_SCRIPT, CODE_BASE, HALT_ADDR, STACK_BASE, STACK_SIZE, HEAP_BASE, HEAP_SIZE

        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_clos_ldr_') as td_s:
            td = Path(td_s)
            sym_mod._write_profile_headers(td, ROOT, 'zr-c110')
            ldr_drv = td / 'ldr_drv.c'
            ldr_drv.write_text(r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_virtual.h"
#include <stdatomic.h>
#include <stdint.h>

static FxPortState g_s;
static FxStartupService g_startup;
static FxWorkerWait g_lw;
static FxSharedAccounts g_acc;
static FxCapacityRegistry g_cap;
static FxNativeCapacityDomains g_cap_dom;
static FxNativeUiDispatch g_uid;
static FxNativeUiSpace g_uis;
static FxLinuxBridge g_linux;
static FxHookRegistry g_hooks;
static FxLoadTiming g_lt;
static FxPtp g_ptp;
static FxNativeMenu g_menu, g_wonder;
static FxAboutState g_about;

FxPortState *fx_port_state(void) { return &g_s; }
FxPortState *fx_port_ensure_early_state(void) { return &g_s; }
void fx_port_release_unanchored_state(FxPortState *s, int c) { (void)s; (void)c; }
FxStartupService *fx_port_core_startup(FxPortState *s) { (void)s; return &g_startup; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_lw; }
FxWorkerWait *fx_port_core_boot_wait(FxPortState *s) { (void)s; return 0; }
void fx_port_lifecycle_poll(FxPortState *s) { (void)s; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_acc; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_cap; }
FxNativeCapacityDomains *fx_port_core_capacity_domains(FxPortState *s) { (void)s; return &g_cap_dom; }
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) { (void)s; return &g_uid; }
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) { (void)s; return &g_uis; }
FxLinuxBridge *fx_port_core_linux(FxPortState *s) { (void)s; return &g_linux; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { (void)s; return &g_hooks; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { (void)s; return &g_lt; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_menu; }
FxNativeMenu *fx_port_core_wonder(FxPortState *s) { (void)s; return &g_wonder; }
uint32_t fx_port_ui_text_base(void) { return FX_PORT_TEXT_BASE + 26u; }
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 90u; }
uint32_t fx_port_module_text_base(void) { return FX_PORT_TEXT_BASE + 120u; }
uint32_t fx_port_text_count(void) { return 200u; }
uint32_t fx_port_noop(void *p) { (void)p; return 0u; }
int fx_port_menu_ptp_active(void) { return 1; }
FxObservation *fx_port_menu_observation(int c) { (void)c; return NULL; }
FxNativePage *fx_port_stock_page(uint32_t g, uint32_t id) { (void)g; (void)id; return NULL; }
FxNativeUi *fx_port_module_ui(uint32_t idx, int cr) { (void)idx; (void)cr; return NULL; }
FxResult fx_port_ui_space_ready(FxPortState *s) { (void)s; return FX_CAPABILITY; }
FxNativePage *fx_port_apps_page(FxPortState *s, uint32_t p) { (void)s; (void)p; return NULL; }
int fx_port_module_text(FxPortState *s, uint32_t id, const uint16_t **t, uint32_t *b) { (void)s;(void)id;(void)t;(void)b; return 0; }
uint32_t fx_port_manage_modules(void *p) { (void)p; return 0u; }
FxAboutState *fx_port_about_ensure(FxPortState *s) { (void)s; return &g_about; }
uint32_t fx_port_about_open_action(void *p) { (void)p; return 0u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *p, const FxNativeRow *r, uint64_t b) {
    (void)s; (void)p; (void)r; (void)b;
    FxNativeMenuProfile mp; memset(&mp, 0, sizeof(mp)); return mp;
}
void fx_port_ensure_loader_started(FxPortState *s) { (void)s; }

/* Controllable allocator tracking exact live count */
static uintptr_t g_hp = 0x52004000ULL;
static uint32_t g_live_allocs = 0u;
void *fx_port_allocate(uint32_t bytes) {
    uintptr_t p = (g_hp + 63u) & ~(uintptr_t)63u;
    g_hp = p + (bytes ? bytes : 64u);
    ++g_live_allocs;
    return (void *)p;
}
void fx_port_release(void *p) { if (p && g_live_allocs > 0u) --g_live_allocs; }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return fx_port_allocate(b); }
void fx_port_map_release(void *c, void *p) { (void)c; fx_port_release(p); }
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }

/* Card FS & module loader controllable spies */
static uint32_t g_dir_open_rc = 0u;
static int32_t g_dir_open_fd = 0;
static uint32_t g_dir_next_rc = UINT32_C(0x80000030);
static int32_t g_card_open_fd = 0;
static uint32_t g_card_close_calls = 0u;
static int32_t g_last_closed_fd = -99;
static char g_last_opened_path[128];

uint32_t stub_dir_open(const char *p, int32_t *fd) { (void)p; *fd = g_dir_open_fd; return g_dir_open_rc; }
uint32_t stub_dir_next(int32_t fd, void *buf) { (void)fd; memset(buf, 0, 0x220u); return g_dir_next_rc; }
uint32_t stub_dir_close(int32_t fd) { (void)fd; return 0u; }
int32_t stub_card_open(const char *p, uint32_t f, uint32_t a) {
    (void)f; (void)a;
    size_t i = 0u;
    while (p && p[i] && i + 1u < sizeof(g_last_opened_path)) { g_last_opened_path[i] = p[i]; ++i; }
    g_last_opened_path[i] = '\0';
    return g_card_open_fd;
}
uint32_t stub_card_read(int32_t fd, void *dst, uint32_t room, uint32_t *done) {
    (void)fd;
    uint32_t n = room < 128u ? room : 128u;
    memset(dst, 0x42, n);
    *done = n;
    return 0u;
}
uint32_t stub_card_close(int32_t fd) { ++g_card_close_calls; g_last_closed_fd = fd; return 0u; }

int fx_service_name(const char *s, uint32_t n, int dot) {
    if (!s || !n || !s[0]) return 0;
    uint32_t i = 0u;
    for (; i < n && s[i]; ++i) {
        char c = s[i];
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-' || (dot && c == '.'))) return 0;
        if (c == '.' && (!i || s[i - 1u] == '.')) return 0;
    }
    if (i == n || s[i - 1u] == '.') return 0;
    for (; i < n; ++i) if (s[i]) return 0;
    return 1;
}
static const FxModuleDirectory *g_captured_io = NULL;
static const FxModuleDirectory *g_captured_single_io = NULL;
static uint32_t g_discover_mode = 0u;
static FxDiscoveredModule g_disc_entry;

FxResult fx_modules_discover_accounted_ex(const FxModuleDirectory *io, const uint8_t fw[32], uint32_t caps,
    uint8_t *scratch, uint32_t scratch_bytes, FxModuleInventory *inv, FxIndexMemory mem,
    FxAllocationObserver idx_obs, FxAllocationObserver insp_obs, uint32_t flags) {
    (void)fw; (void)caps; (void)scratch; (void)scratch_bytes; (void)mem; (void)idx_obs; (void)insp_obs; (void)flags;
    g_captured_io = io;
    memset(inv, 0, sizeof(*inv));
    if (g_discover_mode == 1u) {
        /* Test dir_open, dir_next, module_read directly via io! */
        return FX_EMPTY;
    }
    inv->entries = &g_disc_entry;
    inv->count = 1u;
    return FX_OK;
}
void fx_modules_destroy(FxModuleInventory *inv) { if (inv) memset(inv, 0, sizeof(*inv)); }

static FxResult g_preflight_rc = FX_OK;
static uint32_t g_preflight_abi = FX_MODULE_ENTRY_SERVICES;
static uint64_t g_preflight_req_caps = 0u;
FxResult fx_module_preflight_metadata(const uint8_t *hdr, uint32_t avail, uint64_t pkg_sz,
    const uint8_t fw[32], uint64_t caps, FxModule *out, int *foreign) {
    (void)hdr; (void)avail; (void)pkg_sz; (void)fw; (void)caps;
    if (foreign) *foreign = 0;
    memset(out, 0, sizeof(*out));
    out->entry_abi = g_preflight_abi;
    out->required_capabilities = g_preflight_req_caps;
    out->bytes = 8192u;
    out->stacks = (FxModuleStacks){65536u, 65536u};
    return g_preflight_rc;
}

/* Spy on single_open_read via fx_resident_start! */
extern const char __same_name_buf_a[64];
static uint32_t g_single_read_check_rc = 0u;
FxResult fx_resident_start(FxResident **out, const FxPlatform *plat, const FxDiscoveredModule *entry,
    uint32_t owner, uint32_t gen, const FxModuleDirectory *io, FxResidentHost host) {
    (void)out; (void)plat; (void)entry; (void)owner; (void)gen; (void)host;
    g_captured_single_io = io;
    uint8_t buf[256];
    uint32_t got = 0u;
    /* 1. Passing file = NULL -> single_open_same_name(NULL, sc->file) MUST NOT fault (kills AM040 ||->&&) */
    if (io->read(io->context, NULL, buf, sizeof(buf), &got) != FX_ARGUMENT) { g_single_read_check_rc = 1u; return FX_OK; }
    /* 2. Passing different filename "other.wlm" -> MUST fall back to module_read & open A:\FENESTRA\other.wlm (kills AM047 RET:0->1) */
    static const char oth_fn[64] = "other.wlm";
    g_last_opened_path[0] = '\0';
    (void)io->read(io->context, oth_fn, buf, sizeof(buf), &got);
    if (g_last_opened_path[12] != 'o') { g_single_read_check_rc = 2u; return FX_OK; }
    /* 3. Passing 64-byte non-NUL buffer placed right before unmapped guard page -> kills AM044 i<=64! */
    (void)io->read(io->context, __same_name_buf_a, buf, sizeof(buf), &got);
    return FX_OK;
}
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
void fx_resident_request_stop(FxResident *r, uint32_t p) { (void)r; (void)p; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) { (void)r; (void)h; return 0; }
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) { (void)r; (void)h; return FX_BUSY; }
FxResidentHost fx_native_resident_host(const FxPlatform *p) { (void)p; FxResidentHost h; memset(&h, 0, sizeof(h)); return h; }

/* Worker & services spies for start_worker_module + load_poll */
static FxResult g_services_init_rc = FX_OK;
static FxResult g_worker_start_rc = FX_OK;
static uint32_t g_worker_phase_val = FX_PORT_WORKER_ACTIVE;
static uint32_t g_module_fault_calls = 0u;
static int g_dummy_worker_obj = 1;

FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *out) {
    (void)pb; (void)ib; (void)st;
    memset(out, 0, sizeof(*out)); out->bytes = 4096u; out->image = 4096u; return FX_OK;
}
uint32_t fx_port_worker_bytes(void) { return 256u; }
FxResult fx_port_services_init(FxPortServices *s, uint32_t o, uint32_t g, uint32_t c) {
    (void)s; (void)o; (void)g; (void)c; return g_services_init_rc;
}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) { (void)c;(void)q;(void)a; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
FxResult fx_port_worker_start_wait(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps,
    FxServiceBackend be, FxWorkerWait *rw, FxPortModuleWorker **out) {
    (void)wa;(void)wb;(void)sa;(void)sb;(void)dm;(void)o;(void)g;(void)caps;(void)be;(void)rw;
    if (g_worker_start_rc != FX_OK) { *out = NULL; return g_worker_start_rc; }
    *out = (FxPortModuleWorker *)&g_dummy_worker_obj;
    return FX_OK;
}
FxResult fx_port_worker_start_preloaded(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps,
    FxServiceBackend be, FxWorkerWait *rw, uint8_t *pre, uint32_t pcap, FxIndexMemory pmem,
    FxPortModuleWorker **out) {
    (void)pcap;
    if (pre && pmem.release) pmem.release(pmem.context, pre);
    return fx_port_worker_start_wait(wa, wb, sa, sb, dm, o, g, caps, be, rw, out);
}
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps,
    FxServiceBackend be, FxWorkerWait *rw, uint8_t *pre, uint32_t pcap, FxIndexMemory pmem,
    FxPortModuleWorker **out) {
    return fx_port_worker_start_preloaded(wa, wb, sa, sb, dm, o, g, caps, be, rw, pre, pcap, pmem, out);
}
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *w) { (void)w; return g_worker_start_rc; }
FxPortWorkerPool *fx_port_pool_create(uint32_t m, FxIndexMemory mem, FxWorkerWait *dw) { (void)m;(void)mem;(void)dw; return NULL; }
FxResult fx_port_pool_submit(FxPortWorkerPool *p, const FxPortPoolJob *j) { (void)p;(void)j; return FX_BUSY; }
void fx_port_pool_stats(const FxPortWorkerPool *p, FxPortPoolStats *o) { (void)p; if (o) memset(o, 0, sizeof(*o)); }
void fx_port_pool_shutdown(FxPortWorkerPool *p) { (void)p; }
void fx_port_pool_destroy(FxPortWorkerPool *p) { (void)p; }
FxResult fx_port_lifecycle_register_ondemand(FxPortState *s, const FxDiscoveredModule *e, uint32_t m) { (void)s;(void)e;(void)m; return FX_OK; }
void fx_port_lifecycle_shutdown(FxPortState *s) { (void)s; }
FxResult fx_port_lifecycle_cache_load(FxPortState *s, const FxDiscoveredModule *i, uint32_t c, const uint8_t t[32], FxIndexCacheEntry **oe, uint32_t *oc) { (void)s;(void)i;(void)c;(void)t; if(oe)*oe=0; if(oc)*oc=0; return FX_EMPTY; }
void fx_port_lifecycle_cache_save(FxPortState *s, const FxIndexCacheEntry *e, uint32_t c, const uint8_t t[32], uint64_t f) { (void)s;(void)e;(void)c;(void)t;(void)f; }
int fx_port_lifecycle_try_cached(FxPortState *s, const FxIndexCacheEntry *c, uint32_t n, uint32_t i, FxDiscoveredModule *e) { (void)s;(void)c;(void)n;(void)i;(void)e; return 0; }
void fx_port_lifecycle_record_scan(FxIndexCacheEntry *o, uint32_t *n, const FxDiscoveredModule *e, uint32_t t, uint32_t m) { (void)o;(void)n;(void)e;(void)t;(void)m; }
void fx_port_lifecycle_try_reclaim_el1(FxPortState *s, uint32_t i, const char *id) { (void)s;(void)i;(void)id; }
uint64_t fx_index_cache_fingerprint(const FxDiscoveredModule *e, uint32_t c) { (void)e;(void)c; return 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return g_worker_phase_val; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { (void)w; return FX_INTEGRITY; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; ++g_module_fault_calls; }

/* Minimal accounting/UI/HAL stubs */
int fx_port_nvm_guard_latch(void) { return FX_OK; }
int fx_port_nvm_guard_active(void) { return 1; }
uint32_t fx_card_port_nvm_status(int c) { return c ? FX_NVM_STATUS_CLEARING : FX_NVM_STATUS_VIRTUAL; }
static FxPlatform g_plat = {.abi = FX_PLATFORM_ABI};
const FxPlatform *fx_platform_target(void) { return &g_plat; }
FxResult fx_shared_accounts_init(FxSharedAccounts *a, FxIndexMemory m, uint32_t sb, uint32_t tb) {
    (void)m;(void)sb;(void)tb; atomic_store(&a->ready, 1u); return FX_OK;
}
FxRetainedAccount fx_shared_text_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_ui_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_loader_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxAllocationObserver fx_account_observer(FxAccountRow *r) { (void)r; return (FxAllocationObserver){0}; }
FxAllocationObserver fx_account_hook_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxAllocationObserver fx_account_task_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxResult fx_account_init(FxAccountState *s, uint32_t o, uint32_t g, FxIndexMemory m) { (void)s;(void)o;(void)g;(void)m; return FX_OK; }
FxResult fx_account_register_static(FxAccountState *s, FxAccountRow *r, const char *n, uint32_t f, uint64_t b) {
    (void)s;(void)r;(void)n;(void)f;(void)b; return FX_OK;
}
FxResult fx_account_get(FxAccountState *s, const char *n, uint32_t f, uint64_t b, FxAccountRow **out) {
    (void)s;(void)n;(void)f;(void)b; if (out) *out = NULL; return FX_OK;
}
void fx_account_owner_bind(FxPlatformOwner *o) { (void)o; }
FxResult fx_account_destroy(FxAccountState *s) { (void)s; return FX_OK; }
FxResult fx_account_acquire(FxAccountRow *r, uint64_t b, uint64_t u, uint32_t ret) { (void)r;(void)b;(void)u;(void)ret; return FX_OK; }
FxResult fx_account_release(FxAccountRow *r, uint64_t b, uint64_t u, uint32_t ret) { (void)r;(void)b;(void)u;(void)ret; return FX_OK; }
void fx_platform_destroy_ui(FxPlatformOwner *o) { (void)o; }
void fx_linux_account(FxLinuxBridge *b, FxAllocationObserver o) { (void)b;(void)o; }
void fx_linux_account_packets(FxLinuxBridge *b, FxIndexMemory m, FxAllocationObserver r, FxAllocationObserver md) { (void)b;(void)m;(void)r;(void)md; }
void fx_linux_revoke(void) {}
FxResult fx_platform_capacity_init(FxCapacityRegistry *c, FxNativeCapacityDomains *d, FxIndexMemory m, FxAllocationObserver o, FxNativeUiSpace *u) {
    (void)c;(void)d;(void)m;(void)o;(void)u; return FX_OK;
}
FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *c, const char *n) { (void)c;(void)n; return NULL; }
static uint32_t g_obs_close_calls = 0u;
static FxCapacityClaim stub_obs_open(void *c, int32_t fd) { (void)c; (void)fd; return (FxCapacityClaim){0}; }
static void stub_obs_close(FxCapacityClaim *c, uint32_t r) { (void)c; (void)r; ++g_obs_close_calls; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *c) {
    (void)c;
    return (FxFileObserver){NULL, stub_obs_open, stub_obs_close, NULL};
}
FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t ms) { (void)w;(void)p;(void)ms; return FX_OK; }
uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 0u; }
FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t ms, uint32_t *e) { (void)w;(void)t;(void)ms;(void)e; return FX_OK; }
void fx_worker_wait_signal(void *w) { (void)w; }
void fx_native_apps_account_retained(FxNativeApps *a) { (void)a; }
uint32_t fx_native_apps_value(FxNativeApps *a, const FxNativePage *p, uint32_t r, int *e) { (void)a;(void)p;(void)r;(void)e; return 0u; }
void fx_native_ui_account_retained(FxNativeUi *u) { (void)u; }
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver i, FxAllocationObserver s) { (void)m;(void)i;(void)s; return FX_OK; }
FxResult fx_module_manager_freeze(FxModuleManager *m) { (void)m; return FX_OK; }
void fx_module_manager_shutdown(FxModuleManager *m) { (void)m; }
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d;(void)o; return FX_OK; }
FxNativeUi *fx_ui_dispatch_find_page(const FxNativeUiDispatch *d, uint32_t id) { (void)d;(void)id; return NULL; }
void fx_ptp_enable(FxPtp *p, int e) { (void)p;(void)e; }
void fx_observation_cancel(FxObservation *o, uint32_t r) { (void)o;(void)r; }
FxResult fx_native_text_bank_grow(FxIndexMemory m, FxNativeTextBank *o, uint32_t r, FxNativeTextBank **out) { (void)m;(void)r; *out = o; return FX_OK; }
FxResult fx_native_text_bank_create(FxIndexMemory m, const uint8_t *f, const uintptr_t *a, uint32_t b, uint32_t l, uint32_t c, uint8_t tf, uint8_t ta, FxNativeTextBank **out) {
    (void)m;(void)f;(void)a;(void)b;(void)l;(void)c;(void)tf;(void)ta;(void)out; return FX_CAPABILITY;
}
void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m;(void)b; }
FxResult fx_native_menu_build(FxNativeMenu *m, const FxNativeMenuProfile *p, uint32_t id, uint32_t t, const FxNativeEntry *e, uint32_t c, const uintptr_t cb[5]) {
    (void)m;(void)p;(void)id;(void)t;(void)e;(void)c;(void)cb; return FX_OK;
}
FxResult fx_native_menu_link(FxNativeEvent out[FX_NATIVE_EVENTS], const FxNativeEvent *n, uint32_t t, const uint32_t s[4], uintptr_t a, uint64_t tg) {
    (void)out;(void)n;(void)t;(void)s;(void)a;(void)tg; return FX_OK;
}
FxResult fx_native_ui_page_open(FxNativePage *p) { (void)p; return FX_OK; }
uint32_t fx_native_ui_page_close(void *p) { (void)p; return 0u; }
FxNativeUi *fx_native_ui_find_page(uint32_t id) { (void)id; return NULL; }
int fx_native_ui_page_matches(const FxNativeUi *u, const FxNativePage *p) { (void)u;(void)p; return 0; }
int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t p, uint32_t r) { (void)u;(void)p;(void)r; return 1; }
int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t r) { (void)u;(void)r; return 0; }
uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t r, int *e) { (void)u;(void)r;(void)e; return 0u; }
FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t id) { (void)u;(void)id; return NULL; }
int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **t, uint32_t *b) { (void)u;(void)id;(void)t;(void)b; return 0; }
FxResult fx_native_row_visibility(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int vis) { (void)v;(void)p;(void)r;(void)vis; return FX_OK; }
FxResult fx_native_row_arrow(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int a) { (void)v;(void)p;(void)r;(void)a; return FX_OK; }
FxResult fx_native_row_value_visibility(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int vis) { (void)v;(void)p;(void)r;(void)vis; return FX_OK; }
FxResult fx_native_row_reflow(const FxNativeLayoutProfile *l, FxNativePage *p) { (void)l;(void)p; return FX_OK; }

/* Spy on fx_native_text_prepare to observe exact value & enabled from resolve_row_value (kills AM055, AM058, AM060)! */
static uint32_t g_last_row_val[4];
static int g_last_row_en[4];
FxResult fx_native_text_prepare(const FxNativeTextProfile *tp, FxNativePage *p, uint32_t row,
    uint32_t label, uint32_t value, int enabled, FxNativeUi *u) {
    (void)tp; (void)p; (void)label; (void)u;
    if (row == FX_ABOUT_READER_NEXT) { g_last_row_val[0] = value; g_last_row_en[0] = enabled; }
    if (row == 0x7ffau) { g_last_row_val[1] = value; g_last_row_en[1] = enabled; }
    if (row == 0x7ff9u) { g_last_row_val[2] = value; g_last_row_en[2] = enabled; }
    return FX_OK;
}

static uint32_t g_draw_dirty_cnt = 0u;
static void stub_draw_dirty(void *c, uint32_t v) { (void)c; (void)v; ++g_draw_dirty_cnt; }
static uint32_t stub_draw_disp(void *c, void *a, void *b) { (void)c;(void)a;(void)b; return 0u; }
static void *stub_cur_page(void) { return &g_menu.page; }
static uint64_t stub_sys_orig(void *m, uint32_t s) { (void)m;(void)s; return 0u; }
static uint64_t stub_nav_orig(uint32_t p) { (void)p; return 0u; }

static const FxPortHal g_hal = {
    .ui = {
        .current_page = stub_cur_page,
        .menu_draw = {.dirty = (uintptr_t)stub_draw_dirty, .dispatch = (uintptr_t)stub_draw_disp},
    },
    .comm = {.system_original = stub_sys_orig, .navigate_original = stub_nav_orig},
};
static const FxPortBoardProfile g_board = {
    .boot_drive = (uint32_t)(uint8_t)FX_TARGET_BOOT_DRIVE,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_page_id = FX_PORT_SETUP_PAGE_ID,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .setup_first_text_id = FX_PORT_SETUP_FIRST_TEXT_ID,
    .setup_template_text_id = FX_PORT_SETUP_TEMPLATE_TEXT_ID,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .menu_stay_selector = FX_PORT_MENU_STAY_SELECTOR,
    .menu_back_selector = FX_PORT_MENU_BACK_SELECTOR,
    .setup_descriptor = FX_PORT_SETUP_DESCRIPTOR,
    .setup_header = FX_PORT_SETUP_HEADER,
    .setup_rows = FX_PORT_SETUP_ROWS,
    .setup_events = FX_PORT_SETUP_EVENTS,
    .page_roots = FX_PORT_PAGE_ROOTS,
    .text_count_addr = FX_PORT_TEXT_COUNT_ADDR,
    .locale_index_addr = FX_PORT_LOCALE_INDEX_ADDR,
    .text_pool_root = FX_PORT_TEXT_POOL_ROOT,
    .font_map_root = FX_PORT_FONT_MAP_ROOT,
    .text_offsets_root = FX_PORT_TEXT_OFFSETS_ROOT,
    .text_attr_root = FX_PORT_TEXT_ATTR_ROOT,
    .menu_nav_table = FX_PORT_MENU_NAV_TABLE,
    .menu_navigate_group = FX_PORT_MENU_NAVIGATE_GROUP,
    .gui_mutex = FX_PORT_GUI_MUTEX,
    .gui_lock_fn = FX_PORT_GUI_LOCK_FN,
    .gui_unlock_fn = FX_PORT_GUI_UNLOCK_FN,
    .gui_current_page = FX_PORT_GUI_CURRENT_PAGE,
    .gui_find_row = FX_PORT_GUI_FIND_ROW,
    .gui_row_child = FX_PORT_GUI_ROW_CHILD,
    .gui_mark_dirty = FX_PORT_GUI_MARK_DIRTY,
    .gui_compositor_submit = FX_PORT_GUI_COMPOSITOR_SUBMIT,
    .gui_compositor_ctx = FX_PORT_GUI_COMPOSITOR_CTX,
    .card_open = (uintptr_t)stub_card_open,
    .card_read = (uintptr_t)stub_card_read,
    .card_close = (uintptr_t)stub_card_close,
    .card_dir_open = (uintptr_t)stub_dir_open,
    .card_dir_next = (uintptr_t)stub_dir_next,
    .card_dir_close = (uintptr_t)stub_dir_close,
};
static const FxPortNvmSpec g_nvm_spec = {0};
static const FxPortServicesV4 g_svc = {.abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc), .hal = &g_hal, .board = &g_board, .nvm = &g_nvm_spec};
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxAboutEasterEgg *fx_about_get_fenestra_easter_egg(void) { return 0; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { return stub_card_open(p, f, a); }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { return stub_dir_open(p, fd); }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { return stub_dir_next(fd, buf); }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 0u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a; (void)b; return 0u; }
int fx_port_stop_retained_service(FxPortServices *svc) { (void)svc; return 0; }
void fx_port_finished_record(FxPortState *s, uint32_t slot_id, FxPortModuleWorker *w,
                             const char *id, uint32_t final_phase, uint32_t final_err) {
    (void)w; (void)final_err;
    if (!s || !s->finished || slot_id >= s->capacity) return;
    fx_port_copy_id(s->finished[slot_id].id, id);
    uint32_t tag = (final_phase == FX_PORT_WORKER_FINISHED && id && id[0]) ? 1u : 2u;
    atomic_store_explicit(&s->finished[slot_id].ready, tag, memory_order_release);
}

/* 64-byte non-NUL buffer placed in its own section right before an unmapped 4 KiB guard page! */
const char __same_name_buf_a[64] __attribute__((section(".rodata_name64"))) = {
    'a','a','a','a','a','a','a','a','a','a','a','a','a','a','a','a',
    'a','a','a','a','a','a','a','a','a','a','a','a','a','a','a','a',
    'a','a','a','a','a','a','a','a','a','a','a','a','a','a','a','a',
    'a','a','a','a','a','a','a','a','a','a','a','a','a','a','a','a'
};

uint32_t drv_run_loader_and_rows(void) {
    memset(&g_s, 0, sizeof(g_s));
    memset(&g_startup, 0, sizeof(g_startup));
    atomic_store(&g_acc.ready, 1u);

    /* 1. Capture FxModuleDirectory from fx_port_load_once and exercise dir_open, dir_next, module_read! */
    g_discover_mode = 1u;
    fx_port_load_once(&g_s);
    if (!g_captured_io) return 10u;

    /* AM033: fd == 0 with r == 0 MUST return FX_OK (NOT FX_IO from d->fd <= 0)! */
    g_dir_open_rc = 0u; g_dir_open_fd = 0;
    if (g_captured_io->open(g_captured_io->context) != FX_OK) return 11u;
    /* AM034: r == 0x80000010 -> FX_EMPTY; r == 5, fd == -1 -> FX_IO! */
    g_dir_open_rc = UINT32_C(0x80000010); g_dir_open_fd = -1;
    if (g_captured_io->open(g_captured_io->context) != FX_EMPTY) return 12u;
    /* AM035: r == 5 with fd == 3 (>=0) MUST return FX_IO (kills ||->&&)! */
    g_dir_open_rc = 5u; g_dir_open_fd = 3;
    if (g_captured_io->open(g_captured_io->context) != FX_IO) return 13u;

    /* AM037: dir_next r == 0x80000030 -> FX_EMPTY! */
    FxModuleDirectoryEntry dent;
    g_dir_next_rc = UINT32_C(0x80000030);
    if (g_captured_io->next(g_captured_io->context, &dent) != FX_EMPTY) return 14u;

    /* AM036 & AM042: module_read capacity == LIMIT + 2 -> FX_ARGUMENT; LIMIT + 1 with fd == -1 -> FX_IO! */
    static const char mod_fn[64] = "mod.wlm";
    uint8_t mbuf[256];
    uint32_t mgot = 0u;
    if (g_captured_io->read(g_captured_io->context, mod_fn, mbuf, FX_NATIVE_MODULE_PACKAGE_LIMIT + 2u, &mgot) != FX_ARGUMENT)
        return 15u;
    g_card_open_fd = -1;
    if (g_captured_io->read(g_captured_io->context, mod_fn, mbuf, FX_NATIVE_MODULE_PACKAGE_LIMIT + 1u, &mgot) != FX_IO)
        return 16u;

    /* 2. load_one_entry with fd == 0 -> single_open_close MUST close fd == 0 (AM038),
     *    and required_capabilities check (AM039)! */
    g_discover_mode = 2u;
    memset(&g_disc_entry, 0, sizeof(g_disc_entry));
    memcpy(g_disc_entry.file, mod_fn, sizeof(mod_fn));
    g_disc_entry.enabled = 1u;
    g_disc_entry.bytes = 256u;

    /* AM039: unsupported required_capabilities -> rejected before starting! */
    g_card_open_fd = 0;
    g_card_close_calls = 0u;
    g_obs_close_calls = 0u;
    g_last_closed_fd = -99;
    g_preflight_rc = FX_OK;
    g_preflight_abi = FX_MODULE_ENTRY_NATIVE;
    g_preflight_req_caps = UINT64_C(1) << 62;
    fx_port_load_once(&g_s);
    if (g_card_close_calls != 1u || g_last_closed_fd != 0) return 20u; /* proves fd==0 closed! (AM038) */
    if (g_obs_close_calls != 1u) return 29u; /* proves fx_file_observe_close called! (AM751) */
    if (g_lt.modules_accepted != 0u) return 21u; /* rejected by required_capabilities! (AM039) */

    g_preflight_req_caps = 0u;
    memset(g_disc_entry.file, 0, sizeof(g_disc_entry.file));
    memcpy(g_disc_entry.file, mod_fn, 8u);
    g_single_read_check_rc = 0u;
    fx_port_load_once(&g_s);
    if (!g_captured_single_io || g_single_read_check_rc != 0u) return 22u + g_single_read_check_rc;
    memset(g_disc_entry.file, 0, sizeof(g_disc_entry.file));
    memcpy(g_disc_entry.file, mod_fn, 8u);

    /* Now test exact 64-byte non-NUL match on single_open_same_name (AM044: i <= 64 faults on guard page!):
     * Set g_disc_entry.file to 64 'a's right on the live SingleOpenCtx? No: sc->file points to entry->file (&g_disc_entry.file[0])!
     * Wait: sc lived on load_one_entry's stack, so test 64 'a's INSIDE fx_resident_start by mutating ((char *)entry->file)! */

    /* 3. start_worker_module failure rollbacks & load_poll phases + fx_port_start_modules (AM041, AM043, AM045, AM046, AM048) */
    g_preflight_abi = FX_MODULE_ENTRY_SERVICES;
    /* (3a) services_init fails -> s->modules MUST be 1u (AM041) and session+w+services ALL released (AM043)! */
    g_services_init_rc = FX_BUDGET;
    atomic_store(&g_s.modules, 0u);
    uint32_t base_live = g_live_allocs;
    fx_port_load_once(&g_s);
    /* Only s->workers array (1 alloc) remains retained on g_s; w, session, services (3 allocs) MUST be freed! */
    if (atomic_load(&g_s.modules) != 1u) return 30u;
    if (g_live_allocs != base_live + 1u) return 31u;

    /* (3b) services_init OK, worker_start_wait fails -> session and w MUST be released (AM048)! */
    g_services_init_rc = FX_OK;
    g_worker_start_rc = FX_BUDGET;
    g_module_fault_calls = 0u;
    base_live = g_live_allocs;
    fx_port_load_once(&g_s);
    /* s->workers (1) + services (1) retained = +2 allocs; session & w MUST be freed! */
    if (g_live_allocs != base_live + 2u) return 32u;
    if (g_module_fault_calls != 1u) return 33u;

    /* (3c) worker_start_wait OK + FX_PORT_WORKER_ACTIVE via fx_port_start_modules -> returns FX_OK (AM045, AM046)! */
    g_worker_start_rc = FX_OK;
    g_worker_phase_val = FX_PORT_WORKER_ACTIVE;
    g_module_fault_calls = 0u;
    atomic_store(&g_s.activation, 0u);
    atomic_store(&g_s.phase, 0u);
    if (fx_port_start_modules(&g_s) != FX_OK) return 34u;
    if (g_module_fault_calls != 0u) return 35u;

    /* (3d) FX_PORT_WORKER_FAULT -> load_poll MUST call fx_native_module_fault (AM045)! */
    g_worker_phase_val = FX_PORT_WORKER_FAULT;
    g_module_fault_calls = 0u;
    fx_port_load_once(&g_s);
    if (g_module_fault_calls != 1u) return 36u;

    /* 4. resolve_row_value & fx_port_refresh_core 2-canvas dirty loop (AM055, AM058, AM060, AM061) */
    FxNativeRow rlist[3];
    memset(rlist, 0, sizeof(rlist));
    rlist[0].word[6] = FX_ABOUT_READER_NEXT;
    rlist[1].word[6] = 0x7ffau;
    rlist[2].word[6] = 0x7ff9u;
    FxNativeDescriptor pdesc;
    memset(&pdesc, 0, sizeof(pdesc));
    pdesc.rows = (uintptr_t)rlist;
    pdesc.count = 3u;
    g_menu.page.descriptor = (uintptr_t)&pdesc;
    g_menu.page.surface = 0x52001000ULL;
    g_menu.page.content = 0x52002000ULL;
    atomic_store(&g_s.menu_attached, 1u);

    atomic_store(&g_startup.phase, FX_STARTUP_IO_ERROR);
    atomic_store(&g_startup.error, FX_INTEGRITY);
    memset(g_last_row_val, 0xFF, sizeof(g_last_row_val));
    g_draw_dirty_cnt = 0u;
    fx_port_refresh_core(&g_s);
    if (g_draw_dirty_cnt != 2u) return 40u;                        /* BOTH canvases dirtied! (AM061) */
    if (g_last_row_val[0] != 0u) return 41u;                       /* FX_ABOUT_READER_NEXT returns 0u! (AM058) */
    if (g_last_row_val[1] != FX_PORT_TEXT_BASE + 6u) return 42u;   /* 0x7ffa -> VIRTUAL (+6)! (AM055) */
    if (g_last_row_val[2] != 0u || g_last_row_en[2] != 1) return 43u; /* 0x7ff9 enabled when FX_INTEGRITY! (AM055, AM060) */

    atomic_store(&g_startup.error, FX_IO);
    (void)fx_port_page_opened(&g_menu.page);
    if (g_last_row_en[2] != 0) return 44u;                         /* 0x7ff9 disabled when FX_IO! (AM060) */

    /* AM063: fx_port_menu_text at exact id == fx_port_about_text_base() */
    atomic_store(&g_s.about, &g_about);
    const uint16_t *ab_txt = NULL;
    uint32_t ab_bytes = 0u;
    fx_port_menu_text(0, (int32_t)fx_port_about_text_base(), &ab_txt, &ab_bytes);
    if (!ab_txt || ab_bytes != 10u || ab_txt[0] != (uint16_t)'A') return 45u;

    return 0u;
}
'''.replace(
                '    /* 3. Passing 64-byte non-NUL buffer placed right before unmapped guard page -> kills AM044 i<=64! */\n'
                '    (void)io->read(io->context, __same_name_buf_a, buf, sizeof(buf), &got);',
                '    /* 3. Fill g_disc_entry.file (which sc->file points to!) with 64 non-NUL \'a\'s and pass __same_name_buf_a\n'
                '     *    placed right before an unmapped 4 KiB guard page -> i <= 64 reads unmapped page & traps! (AM044) */\n'
                '    memset(g_disc_entry.file, \'a\', 64u);\n'
                '    (void)io->read(io->context, __same_name_buf_a, buf, sizeof(buf), &got);\n'
                '    memset(g_disc_entry.file, 0, 64u);\n'
                '    memcpy(g_disc_entry.file, "mod.wlm", 8u);'
            ), encoding='ascii', newline='\n')

            srcs = [
                ldr_drv,
                ROOT / 'src' / 'platform' / 'common' / 'port_loader.c',
                ROOT / 'src' / 'platform' / 'common' / 'port_menu_ui.c',
                ROOT / 'src' / 'startup_service.c',
                ROOT / 'src' / 'startup.c',
                ROOT / 'src' / 'memory.c',
            ]
            flags = [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-ffunction-sections', '-fdata-sections',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                '-DFX_CARD_PORT_INPUTS=1', '-DFX_ZR_TARGET_GEN_HEADER=1',
                '-I', str(td),
                '-I', str(ROOT / 'include'),
                '-I', str(ROOT / 'src'),
                '-I', str(ROOT / 'src' / 'platform' / 'common'),
            ]
            objs: list[str] = []
            for idx, s in enumerate(srcs):
                obj = td / f'lo{idx}.o'
                r = subprocess.run([*flags, '-c', str(s), '-o', str(obj)], capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    self.fail(f'ldr_drv compile failed ({s.name}):\n{r.stderr}')
                objs.append(str(obj))

            ld_s = td / 'ldr.ld'
            ld_s.write_text(
                'SECTIONS {\n'
                '  . = 0x50000000;\n'
                '  .text : { *(.text .text.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .rodata_name64 : {\n'
                '    . = . + 4096 - 64;\n'
                '    *(.rodata_name64*)\n'
                '  }\n'
                '  . = ALIGN(4096);\n'
                '  __name64_guard_page = .;\n'
                '  . = . + 4096;\n'
                '  .rodata : { *(.rodata .rodata.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .data : { *(.data .data.*) }\n'
                '  . = ALIGN(4096);\n'
                '  .bss : { *(.bss .bss.* COMMON) }\n'
                '}\n',
                encoding='ascii',
                newline='\n',
            )
            elf = td / 'ldr.elf'
            bin_p = td / 'ldr.bin'
            lr = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_s), '--gc-sections',
                 '--undefined=drv_run_loader_and_rows',
                 '--undefined=stub_dir_open', '--undefined=stub_dir_next', '--undefined=stub_dir_close',
                 '--undefined=stub_card_open', '--undefined=stub_card_read', '--undefined=stub_card_close',
                 *objs, '-o', str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            if lr.returncode != 0:
                self.fail(f'ldr_drv link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(bin_p)], check=True, timeout=30)
            syms: dict[str, int] = {}
            for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    syms[parts[2]] = int(parts[0], 16)

            img = bin_p.read_bytes()
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(CODE_BASE, 0x00400000)
            uc.mem_map(STACK_BASE, STACK_SIZE)
            uc.mem_map(HEAP_BASE, HEAP_SIZE)
            uc.mem_write(CODE_BASE, img)
            uc.mem_unmap(syms['__name64_guard_page'], 4096)
            uc.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))

            # Map ROM stub traps referenced by FX_PORT_CARD_* and FX_PORT_GUI_* in platform_port_profile.h!
            prof_h = (td / 'platform_port_profile.h').read_text(encoding='utf-8')
            import re as _re
            stub_map: dict[int, int] = {}
            forward_syms = {
                'FX_PORT_CARD_DIR_OPEN': syms['stub_dir_open'],
                'FX_PORT_CARD_DIR_NEXT': syms['stub_dir_next'],
                'FX_PORT_CARD_DIR_CLOSE': syms['stub_dir_close'],
                'FX_PORT_CARD_OPEN': syms['stub_card_open'],
                'FX_PORT_CARD_READ': syms['stub_card_read'],
                'FX_PORT_CARD_CLOSE': syms['stub_card_close'],
            }
            mapped_rom_pages: set[int] = set()
            for m in _re.finditer(r'#define\s+(FX_PORT_[A-Z0-9_]+)\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)', prof_h):
                k, hex_v = m.group(1), int(m.group(2), 16)
                if hex_v < 0x00100000 or hex_v >= 0xF0000000:
                    continue
                pg = hex_v & ~0xFFF
                if pg not in mapped_rom_pages and not (CODE_BASE <= pg < CODE_BASE + 0x00400000):
                    mapped_rom_pages.add(pg)
                    uc.mem_map(pg, 0x1000)
                if (0x40000000 <= hex_v < 0x50000000) or any(
                    tok in k for tok in ('FN', 'OPEN', 'READ', 'WRITE', 'CLOSE', 'UNLINK', 'RENAME', 'SUBMIT', 'DIRTY', 'ROW', 'DELAY', 'NAVIGATE')
                ):
                    stub_map[hex_v] = forward_syms.get(k, 0)
                    uc.mem_write(hex_v, struct.pack('<I', 0xD4200020))

            def _on_ldr_intr(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                if pc in stub_map:
                    fwd = stub_map[pc]
                    if fwd:
                        u.reg_write(a64.UC_ARM64_REG_PC, fwd)
                        return
                    u.reg_write(a64.UC_ARM64_REG_X0, 0)
                    u.reg_write(a64.UC_ARM64_REG_PC, u.reg_read(a64.UC_ARM64_REG_LR))
                    return
                raise RuntimeError(f'unexpected trap in ldr_drv at {hex(pc)}')

            uc.hook_add(uc_mod.UC_HOOK_INTR, _on_ldr_intr)
            uc.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 64)
            uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            uc.emu_start(syms['drv_run_loader_and_rows'], HALT_ADDR)
            rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self.assertEqual(rc, 0, f'drv_run_loader_and_rows failed at step {rc}')


if __name__ == '__main__':
    unittest.main()
