"""Behavioral regression tests for the 6 fixes on top of e033e54 and red-team hardening."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _run_c(tc: unittest.TestCase, sources: list[str], code: str, *, extra_flags: list[str] | None = None) -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        tc.skipTest('host C compiler unavailable')
    (ROOT / 'build').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='rfix4-', dir=ROOT / 'build') as tmp:
        td = Path(tmp)
        src = td / 't.c'
        exe = td / ('t.exe' if os.name == 'nt' else 't')
        src.write_text(code, encoding='utf-8')
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            *(extra_flags or []),
            str(src), *[str(ROOT / s) for s in sources],
            '-o', str(exe),
        ]
        comp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        if comp.returncode != 0:
            raise AssertionError(f'C compile failed ({comp.returncode}):\nstdout={comp.stdout}\nstderr={comp.stderr}')
        res = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise AssertionError(f'C test failed ({res.returncode}):\nstdout={res.stdout}\nstderr={res.stderr}')
        return res.stdout


class ReviewFixesE033e54Tests(unittest.TestCase):
    def test_abi_descriptor_covers_all_shared_state_and_rejects_legacy_digest(self) -> None:
        code = r'''
#include "fenestra_core_port.h"
#include "fenestra_hooks.h"
#include "fenestra_nor_redirect.h"
#include "fenestra_native_display.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_mapping.h"
#include "fenestra_native_apps.h"
#include "fenestra_module_bus.h"
#include "fenestra_platform_native.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_ptp.h"
#include "fenestra_observation.h"
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include "fenestra_native_font.h"
#include "fenestra_text_regions.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_capacity.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_ui.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

extern const uint32_t fx_core_abi_descriptor[];

static void build_port(uint8_t *buf, uint32_t *out_bytes, const uint8_t app[32],
                       const uint8_t core_abi[32]) {
    uint32_t rx_bytes = 4096u, rw_file = 64u, rw_mem = 64u;
    uint32_t reloc_cnt = 17u;
    uint32_t reloc_off = rx_bytes + rw_file;
    uint32_t total = reloc_off + reloc_cnt * 4u;
    memset(buf, 0, total);
    FxCorePort p;
    memset(&p, 0, sizeof(p));
    p.magic = FX_CORE_PORT_MAGIC;
    p.abi = FX_CORE_PORT_ABI;
    p.header_bytes = (uint32_t)sizeof(p);
    memcpy(p.application, app, 32u);
    memcpy(p.core_abi, core_abi, 32u);
    p.rx_bytes = rx_bytes;
    p.rw_file_bytes = rw_file;
    p.rw_mem_bytes = rw_mem;
    p.reloc_offset = reloc_off;
    p.reloc_count = reloc_cnt;
    p.core_import_hashes_offset = 512u;
    p.core_iat_offset = rx_bytes;
    p.install = 256u; p.attach = 260u; p.dispatch = 264u;
    for (uint32_t i = 0u; i < FX_CORE_PORT_IMPORT_COUNT; ++i)
        p.imports[i] = 1024u + (uint64_t)i * 192u;
    memcpy(buf, &p, sizeof(p));
    for (uint32_t i = 0u; i < 17u; ++i) {
        uint32_t off = (uint32_t)offsetof(FxCorePort, install) + i * 8u;
        memcpy(buf + reloc_off + i * 4u, &off, 4u);
    }
    uint32_t crc = fx_core_port_crc32(buf, total);
    memcpy(buf + 12u, &crc, 4u);
    *out_bytes = total;
}

int main(void) {
    const uint32_t expected[79] = {
        FX_CORE_PORT_ABI,
        (uint32_t)sizeof(FxCorePort),
        FX_CORE_PORT_IMPORT_COUNT,
        (uint32_t)sizeof(FxImageBounds),
        (uint32_t)sizeof(FxNativeDisplayProfile),
        (uint32_t)sizeof(FxNativeLinuxProfile),
        (uint32_t)sizeof(FxNativePtpProfile),
        (uint32_t)sizeof(FxNativeRtosProfile),
        (uint32_t)sizeof(FxNativeUiDispatchProfile),
        (uint32_t)sizeof(FxNorApi),
        (uint32_t)sizeof(FxHookRegistry),
        (uint32_t)offsetof(FxHookRegistry,nor_pointers),
        (uint32_t)offsetof(FxHookRegistry,nor_cpu),
        (uint32_t)offsetof(FxHookRegistry,scene_layers),
        (uint32_t)offsetof(FxHookRegistry,patch_ddr),
        (uint32_t)sizeof(FxNorRedirectRegistry),
        (uint32_t)offsetof(FxNorRedirectRegistry,shadow_head),
        (uint32_t)sizeof(FxNorCpuNativeState),
        (uint32_t)sizeof(FxNativeL3Pool),
        (uint32_t)sizeof(FxSceneLayerRegistry),
        (uint32_t)sizeof(FxNativeMappingRegistry),
        (uint32_t)sizeof(FxNativeApps),
        (uint32_t)sizeof(FxModuleBus),
        (uint32_t)sizeof(FxNativeUiDispatch),
        (uint32_t)sizeof(FxPlatformOwner),
        (uint32_t)sizeof(FxNvmVirtualStore),
        (uint32_t)sizeof(FxNvmVirtualIO),
        (uint32_t)sizeof(FxNorCpuNativeProfile),
        (uint32_t)sizeof(FxNorCopySubmitPort),
        (uint32_t)sizeof(FxNorRedirectPort),
        (uint32_t)sizeof(FxPtp),
        (uint32_t)sizeof(FxRtos),
        (uint32_t)sizeof(FxLinuxBridge),
        (uint32_t)sizeof(FxObservation),
        (uint32_t)sizeof(FxStartupService),
        (uint32_t)offsetof(FxStartupService,shutdown_epoch),
        (uint32_t)offsetof(FxStartupService,shutdown_active_epoch),
        (uint32_t)offsetof(FxStartupService,shutdown_done_epoch),
        (uint32_t)offsetof(FxStartupService,phase),
        (uint32_t)offsetof(FxStartupService,error),
        (uint32_t)sizeof(FxStartupFiles),
        (uint32_t)sizeof(FxNativeFont),
        (uint32_t)sizeof(FxTextRegions),
        (uint32_t)sizeof(FxTextRegion),
        (uint32_t)sizeof(FxSharedAccounts),
        (uint32_t)sizeof(FxCapacityRegistry),
        (uint32_t)sizeof(FxNativeCapacityDomains),
        (uint32_t)sizeof(FxNativeUiSpace),
        (uint32_t)sizeof(FxNativeModules),
        (uint32_t)sizeof(FxNvmReplaySpec),
        (uint32_t)sizeof(FxNativeDisplay),
        (uint32_t)offsetof(FxNativeDisplay,preserve_backdrop),
        (uint32_t)offsetof(FxNativeDisplay,image_cache),
        (uint32_t)offsetof(FxNorRedirectRegistry,span_table),
        (uint32_t)offsetof(FxNorRedirectRegistry,retired_tables),
        (uint32_t)offsetof(FxNorRedirectRegistry,res_table),
        (uint32_t)offsetof(FxNorRedirectRegistry,override_count),
        (uint32_t)offsetof(FxNorRedirectRegistry,active_copiers),
        (uint32_t)offsetof(FxNorRedirectRegistry,used),
        (uint32_t)offsetof(FxNorRedirectRegistry,revision),
        (uint32_t)offsetof(FxSceneLayerRegistry,global_attach_count),
        (uint32_t)offsetof(FxSceneLayerRegistry,global_surface),
        (uint32_t)offsetof(FxSceneLayerRegistry,lock),
        (uint32_t)offsetof(FxHookRegistry,used),
        (uint32_t)offsetof(FxHookRegistry,peak),
        (uint32_t)offsetof(FxHookRegistry,pages),
        (uint32_t)offsetof(FxNativeL3Pool,free_tables),
        (uint32_t)offsetof(FxNativeL3Pool,total_tables),
        (uint32_t)offsetof(FxNativeL3Pool,lock),
        (uint32_t)sizeof(FxNativeMenu),
        (uint32_t)offsetof(FxNativeMenu,backdrop),
        (uint32_t)sizeof(FxNativeTextBank),
        (uint32_t)sizeof(FxNativeUi),
        (uint32_t)sizeof(FxNativePage),
        (uint32_t)sizeof(FxNativeBackdrop),
        (uint32_t)sizeof(FxNativeRow),
        (uint32_t)sizeof(FxNativeEvent),
        (uint32_t)sizeof(FxNativeDescriptor),
        (uint32_t)sizeof(FxStartupFileProfile),
    };
    for (uint32_t i = 0u; i < 79u; ++i)
        assert(fx_core_abi_descriptor[i] == expected[i]);

    uint8_t digest[32];
    fx_core_port_abi_digest(digest);
    for (uint32_t i = 0u; i < 32u; ++i) printf("%02x", digest[i]);
    printf("\n");
    for (uint32_t i = 0u; i < 79u; ++i) printf("%u%c", fx_core_abi_descriptor[i], i == 78u ? '\n' : ',');

    /* Legacy 10-word and 30-word digests MUST fail closed with FX_INTEGRITY. */
    uint8_t app[32], old_abi[32], buf[8192];
    memset(app, 0x33, sizeof(app));
    uint32_t len = 0u;
    for (uint32_t old_n = 10u; old_n <= 30u; old_n += 20u) {
        uint8_t raw[14 + 120];
        memcpy(raw, "FXPORT-ABI-v2:", 14u);
        for (uint32_t i = 0u; i < old_n; ++i) {
            uint32_t v = fx_core_abi_descriptor[i];
            raw[14u + i * 4u + 0u] = (uint8_t)(v & 0xffu);
            raw[14u + i * 4u + 1u] = (uint8_t)((v >> 8) & 0xffu);
            raw[14u + i * 4u + 2u] = (uint8_t)((v >> 16) & 0xffu);
            raw[14u + i * 4u + 3u] = (uint8_t)((v >> 24) & 0xffu);
        }
        fx_sha256(raw, 14u + old_n * 4u, old_abi);
        assert(memcmp(old_abi, digest, 32u) != 0);
        build_port(buf, &len, app, old_abi);
        assert(fx_core_port_validate(buf, len, app, digest) == FX_INTEGRITY);
    }
    build_port(buf, &len, app, digest);
    assert(fx_core_port_validate(buf, len, app, digest) == FX_OK);
    return 0;
}
'''
        out = _run_c(self, ['src/core_port.c', 'src/card_payload.c', 'src/sha256.c', 'src/memory.c'], code)
        lines = out.strip().splitlines()
        c_digest = lines[0]
        words = [int(x) for x in lines[1].split(',')]
        self.assertEqual(len(words), 79)
        py_digest = hashlib.sha256(b'FXPORT-ABI-v2:' + struct.pack('<79I', *words)).hexdigest()
        py_legacy10 = hashlib.sha256(b'FXPORT-ABI-v2:' + struct.pack('<10I', *words[:10])).hexdigest()
        py_legacy30 = hashlib.sha256(b'FXPORT-ABI-v2:' + struct.pack('<30I', *words[:30])).hexdigest()
        self.assertEqual(c_digest, py_digest)
        self.assertNotEqual(c_digest, py_legacy10)
        self.assertNotEqual(c_digest, py_legacy30)

        # Cross-check that every shared Fx* struct type embedded in Z9/Z6III State is listed.
        core_port_txt = (ROOT / 'src/core_port.c').read_text(encoding='utf-8')
        required_shared = (
            'FxHookRegistry', 'FxNativeMappingRegistry', 'FxNativeUiDispatch', 'FxNativeUiSpace',
            'FxStartupService', 'FxStartupFiles', 'FxStartupFileProfile', 'FxPtp', 'FxRtos', 'FxLinuxBridge',
            'FxObservation', 'FxNativeFont', 'FxTextRegions', 'FxTextRegion', 'FxSharedAccounts',
            'FxCapacityRegistry', 'FxNativeCapacityDomains', 'FxNativeApps', 'FxNativeModules', 'FxModuleBus',
            'FxNvmVirtualStore', 'FxNvmVirtualIO', 'FxNvmReplaySpec', 'FxNativeDisplay', 'FxNorRedirectRegistry',
            'FxNativeMenu', 'FxNativeTextBank', 'FxNativeUi', 'FxNativePage', 'FxNativeBackdrop',
            'FxNativeRow', 'FxNativeEvent', 'FxNativeDescriptor',
        )
        for name in required_shared:
            self.assertIn(f'sizeof({name})', core_port_txt)
        # Ensure dynamic desc_size validation rejects invalid sizes in build_card_fenestra.py.
        bcf = (ROOT / 'host/build_card_fenestra.py').read_text(encoding='utf-8')
        self.assertEqual(len(re.findall(r'desc_size < 40 or \(desc_size % 4\) != 0', bcf)), 2)

    def test_h09_alignment_fx_close_cross_allocator_and_concurrent_readers(self) -> None:
        code = r'''
#include "fenestra_nor_redirect.h"
#include "fenestra_capacity.h"
#include "fenestra_memory.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#if defined(_WIN32)
#include <windows.h>
#else
#include <pthread.h>
#endif

#define CODE_BASE UINT64_C(0x40200000)
#define DDR_PA_BASE UINT64_C(0xa10000000)
#define TOTAL_PAGES 4u

static uint8_t ddr_code[TOTAL_PAGES * 4096u];
static _Atomic int g_alloc_a = 0, g_free_a = 0, g_alloc_b = 0, g_free_b = 0;
static _Atomic int g_force_close = 0;
static _Atomic int g_reader_stop = 0;
static _Atomic int g_reader_ready = 0;
static _Atomic int g_reader_reads = 0;
static FxNorRedirectRegistry g_reg;

static void digest(const void *p, uint32_t n, uint8_t out[32]) {
    FxSha256 h; fx_sha256_init(&h); fx_sha256_update(&h, p, n); fx_sha256_final(&h, out);
}
static void *alloc_a(uint32_t bytes, uint32_t flags) {
    (void)flags; atomic_fetch_add(&g_alloc_a, 1); return malloc(bytes);
}
static void free_a(void *p) { atomic_fetch_add(&g_free_a, 1); free(p); }
static void *alloc_b(uint32_t bytes, uint32_t flags) {
    (void)flags; atomic_fetch_add(&g_alloc_b, 1); return malloc(bytes);
}
static void free_b(void *p) { atomic_fetch_add(&g_free_b, 1); free(p); }
static FxResult my_cache(void *ctx, uint64_t a, uint32_t b, uint32_t op) {
    (void)ctx; (void)a; (void)b; (void)op; return FX_OK;
}
static FxResult nor_read_words(void *ctx, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)ctx; (void)physical;
    for (uint32_t i = 0u; i < count; ++i) {
        uint64_t pos = (mapped - CODE_BASE) + (uint64_t)i * 4u;
        uint32_t w = 0u; memcpy(&w, ddr_code + pos, 4u); out[i] = w;
    }
    return FX_OK;
}
static const FxNorWindow g_window = {
    {CODE_BASE, CODE_BASE, 0u, sizeof(ddr_code)},
    {NULL, nor_read_words},
};
static uint32_t describe_res(uint32_t id, FxNorResourceInfo *info) { (void)id; (void)info; return 0u; }
static FxResult cpu_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    (void)ctx; *req = 1u; if (cap < 1u) return FX_BUDGET; out[0] = 0x1000u; return FX_OK;
}
static FxResult cpu_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va >= CODE_BASE && va < CODE_BASE + sizeof(ddr_code)) {
        *pa = DDR_PA_BASE + ((va - CODE_BASE) & ~UINT64_C(4095));
        *attr = 0x12u;
        return FX_OK;
    }
    return FX_EMPTY;
}
static FxResult cpu_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx; memcpy(dst, ddr_code + (va - CODE_BASE), bytes); return FX_OK;
}
static FxResult cpu_physical(void *ctx, uintptr_t a, uint64_t *pa) {
    (void)ctx; *pa = (uint64_t)a & ~UINT64_C(4095); return FX_OK;
}
static FxResult cpu_unmap(void *ctx, uint64_t r, uint64_t va) { (void)ctx;(void)r;(void)va; return FX_IO; }
static FxResult cpu_map(void *ctx, uint64_t r, uint64_t va, uint64_t pa, uint32_t a) { (void)ctx;(void)r;(void)va;(void)pa;(void)a; return FX_IO; }
static FxResult cpu_sync(void *ctx, uintptr_t a, uint32_t b, uint32_t i) { (void)ctx;(void)a;(void)b;(void)i; return FX_OK; }
static FxResult cpu_snap(void *ctx, FxResult (*body)(void *), void *arg) { (void)ctx; return body(arg); }
static FxResult cpu_tx(void *ctx, FxResult (*body)(void *), void *arg) {
    (void)ctx;
    if (atomic_load(&g_force_close)) return FX_CLOSE;
    return body(arg);
}
static FxResult cpu_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    return (va >= CODE_BASE && va + bytes <= CODE_BASE + sizeof(ddr_code)) ? FX_OK : FX_CAPABILITY;
}
static int cpu_is_ddr_pa(void *ctx, uint64_t pa, uint32_t bytes) {
    (void)ctx; (void)bytes;
    return pa >= DDR_PA_BASE && pa < DDR_PA_BASE + sizeof(ddr_code);
}
static FxResult cpu_patch_ddr(void *ctx, uint64_t va, uint64_t pa, const void *src, uint32_t bytes) {
    (void)ctx; (void)va; memcpy(ddr_code + (pa - DDR_PA_BASE), src, bytes); return FX_OK;
}
static FxResult cpu_prepare_tables(void *ctx, uint32_t need, void *(*a)(uint32_t, uint32_t), void (*f)(void *)) {
    (void)ctx; (void)need; (void)a; (void)f; return FX_OK;
}
static FxNorCpuPort make_cpu(const void *ctx) {
    return (FxNorCpuPort){
        .context = (void *)ctx, .roots = cpu_roots, .query = cpu_query, .read = cpu_read,
        .physical = cpu_physical, .unmap = cpu_unmap, .map = cpu_map, .sync = cpu_sync,
        .snapshot = cpu_snap, .transaction = cpu_tx, .target = cpu_target,
        .prepare_tables = cpu_prepare_tables, .is_ddr_pa = cpu_is_ddr_pa, .patch_ddr = cpu_patch_ddr,
    };
}
static const FxNorRedirectPort g_port = {
    .window = &g_window, .describe = describe_res, .max_resource = 0u,
    .cpu_port = make_cpu, .cpu_context = &g_port,
    .code_begin = CODE_BASE, .code_end = CODE_BASE + sizeof(ddr_code),
};
static FxPlatform g_plat;
static FxPlatformOwner g_owner;
static FxNamedBinding g_binds[2];

FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *name) { (void)r;(void)name; return NULL; }
FxCapacityDomain *fx_capacity_find_card_domain(FxCapacityRegistry *r) { (void)r; return NULL; }
FxCapacityClaim fx_capacity_file_open(FxCapacityDomain *d, int32_t res) { (void)d;(void)res; return (FxCapacityClaim){0}; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t res) { (void)c;(void)res; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0u; i < 2u; ++i)
        if (!strcmp(g_binds[i].name, name)) return &g_binds[i];
    return NULL;
}
static FxResult call_svc_tok(uint64_t tok, uint64_t *cookie, uint32_t cmd, const void *in, uint32_t in_len, FxServiceReply *out) {
    FxServiceRequest q = {0}; q.arg[2] = cmd; q.bytes = in_len;
    if (in_len) memcpy(q.data, in, in_len);
    memset(out, 0, sizeof(*out));
    return fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_CALL, &g_owner, tok, cookie, &q, out);
}

static void reader_loop(void) {
    uint8_t buf[32];
    FxNorRedirectOverlayInfo info;
    atomic_store_explicit(&g_reader_ready, 1, memory_order_release);
    while (!atomic_load_explicit(&g_reader_stop, memory_order_acquire)) {
        (void)fx_nor_redirect_read_original(&g_reg, CODE_BASE + 4096u + 64u,
                                            DDR_PA_BASE + 4096u + 64u, buf, 32u);
        (void)fx_nor_redirect_describe_overlay(&g_reg, &info);
        atomic_fetch_add_explicit(&g_reader_reads, 1, memory_order_relaxed);
    }
}
#if defined(_WIN32)
static DWORD WINAPI reader_proc(LPVOID arg) { (void)arg; reader_loop(); return 0; }
#else
static void *reader_proc(void *arg) { (void)arg; reader_loop(); return NULL; }
#endif

int main(void) {
    for (uint32_t i = 0u; i < sizeof(ddr_code); ++i) ddr_code[i] = (uint8_t)(i * 11u + 3u);
    g_plat.io.cache = my_cache;
    g_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)alloc_a, {0}};
    g_binds[1] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)free_a, {0}};
    g_owner.platform = &g_plat; g_owner.phase = FX_OWNER_RUNNING;

    uint8_t orig[32], rep_b[32];
    memcpy(orig, ddr_code + 4096u + 64u, 32u);
    for (uint32_t i = 0u; i < 32u; ++i) rep_b[i] = orig[i] ^ 0x5au;
    FxNorRedirectSpec sp = {.original_pointer = CODE_BASE + 4096u + 64u, .source_offset = 4096u + 64u,
                            .resource = FX_NOR_REDIRECT_CODE, .bytes = 32u};
    digest(orig, 32u, sp.original_sha256);
    digest(rep_b, 32u, sp.replacement_sha256);
    uint8_t blk[sizeof(FxNorRedirectFeed) + 32u];
    FxNorRedirectFeed f = {0u, 32u};
    memcpy(blk, &f, sizeof(f)); memcpy(blk + sizeof(f), rep_b, 32u);
    FxServiceReply rep;

    /* 1. Allocator A commits, pins active_copiers=1, restores & detaches (retired nodes owned by A). */
    g_binds[0].address = (uintptr_t)alloc_a;
    g_binds[1].address = (uintptr_t)free_a;
    uint64_t c1 = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 1u, &c1, NULL, NULL) == FX_OK);
    assert(call_svc_tok(1u, &c1, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc_tok(1u, &c1, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc_tok(1u, &c1, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(1u, &c1, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);

    atomic_store(&g_reg.active_copiers, 1u);
    assert(call_svc_tok(1u, &c1, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(g_reg.retired_tables != NULL && g_reg.used > 0u);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 1u, &c1, NULL, NULL) == FX_OK);
    assert(g_reg.retired_tables != NULL && atomic_load(&g_reg.global_spans) == NULL);

    /* 2. Drop pin and drain during a session owned by Allocator B -> A's free_a MUST release A's retired nodes! */
    atomic_store(&g_reg.active_copiers, 0u);
    g_binds[0].address = (uintptr_t)alloc_b;
    g_binds[1].address = (uintptr_t)free_b;
    int free_a_before = atomic_load(&g_free_a);
    uint64_t c2 = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 2u, &c2, NULL, NULL) == FX_OK);
    assert(call_svc_tok(2u, &c2, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc_tok(2u, &c2, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc_tok(2u, &c2, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(2u, &c2, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
    assert(g_reg.retired_tables == NULL);
    assert(atomic_load(&g_free_a) > free_a_before);
    assert(atomic_load(&g_alloc_a) == atomic_load(&g_free_a));
    assert(call_svc_tok(2u, &c2, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 2u, &c2, NULL, NULL) == FX_OK);
    assert(g_reg.used == 0u);
    assert(atomic_load(&g_alloc_b) == atomic_load(&g_free_b));

    /* 2b. prev_table allocated by A MUST be freed by free_a even when B commits a non-overlapping span! */
    atomic_store(&g_alloc_a, 0); atomic_store(&g_free_a, 0);
    atomic_store(&g_alloc_b, 0); atomic_store(&g_free_b, 0);
    memset(&g_reg, 0, sizeof(g_reg));
    g_binds[0].address = (uintptr_t)alloc_a; g_binds[1].address = (uintptr_t)free_a;
    uint64_t ca = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 5u, &ca, NULL, NULL) == FX_OK);
    assert(call_svc_tok(5u, &ca, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc_tok(5u, &ca, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc_tok(5u, &ca, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(5u, &ca, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
    int free_a_mid = atomic_load(&g_free_a);
    /* Non-overlapping second span committed by Allocator B replaces tbl_A with tbl_B. */
    uint8_t orig2[32], rep2[32];
    memcpy(orig2, ddr_code + 4096u + 160u, 32u);
    for (uint32_t i = 0u; i < 32u; ++i) rep2[i] = orig2[i] ^ 0xa5u;
    FxNorRedirectSpec sp2 = {.original_pointer = CODE_BASE + 4096u + 160u, .source_offset = 4096u + 160u,
                             .resource = FX_NOR_REDIRECT_CODE, .bytes = 32u};
    digest(orig2, 32u, sp2.original_sha256); digest(rep2, 32u, sp2.replacement_sha256);
    uint8_t blk2[sizeof(FxNorRedirectFeed) + 32u];
    memcpy(blk2, &f, sizeof(f)); memcpy(blk2 + sizeof(f), rep2, 32u);
    g_binds[0].address = (uintptr_t)alloc_b; g_binds[1].address = (uintptr_t)free_b;
    uint64_t cb = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 6u, &cb, NULL, NULL) == FX_OK);
    assert(call_svc_tok(6u, &cb, FX_NOR_REDIRECT_BEGIN, &sp2, sizeof(sp2), &rep) == FX_OK);
    assert(call_svc_tok(6u, &cb, FX_NOR_REDIRECT_FEED, blk2, sizeof(blk2), &rep) == FX_OK);
    assert(call_svc_tok(6u, &cb, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(6u, &cb, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
    /* tbl_A was allocated by A -> MUST be freed by free_a (not free_b)! */
    assert(atomic_load(&g_free_a) == free_a_mid + 1);
    assert(call_svc_tok(6u, &cb, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 6u, &cb, NULL, NULL) == FX_OK);
    assert(call_svc_tok(5u, &ca, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 5u, &ca, NULL, NULL) == FX_OK);
    assert(atomic_load(&g_alloc_a) == atomic_load(&g_free_a));
    assert(atomic_load(&g_alloc_b) == atomic_load(&g_free_b));

    /* 3. FX_CLOSE during commit MUST free unpublished ddr_meta (LOW-2). */
    atomic_store(&g_force_close, 1);
    uint64_t c3 = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 3u, &c3, NULL, NULL) == FX_OK);
    assert(call_svc_tok(3u, &c3, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc_tok(3u, &c3, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc_tok(3u, &c3, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(3u, &c3, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_CLOSE);
    /* Span is UNCERTAIN (kept), while unpublished ddr_meta is freed (alloc_b - free_b == 2: Session + Span). */
    assert(atomic_load(&g_alloc_b) - atomic_load(&g_free_b) == 2);
    atomic_store(&g_force_close, 0);

    /* 4. Concurrent reader thread hammering read_original + describe_overlay while writer commits/restores. */
    memset(&g_reg, 0, sizeof(g_reg));
    atomic_store(&g_reader_stop, 0);
    atomic_store(&g_reader_ready, 0);
    atomic_store(&g_reader_reads, 0);
    atomic_store(&g_alloc_a, 0); atomic_store(&g_free_a, 0);
    atomic_store(&g_alloc_b, 0); atomic_store(&g_free_b, 0);
    g_binds[0].address = (uintptr_t)alloc_a;
    g_binds[1].address = (uintptr_t)free_a;
#if defined(_WIN32)
    HANDLE th = CreateThread(NULL, 0, reader_proc, NULL, 0, NULL);
    assert(th != NULL);
#else
    pthread_t th;
    assert(pthread_create(&th, NULL, reader_proc, NULL) == 0);
#endif
    while (!atomic_load_explicit(&g_reader_ready, memory_order_acquire) ||
           atomic_load_explicit(&g_reader_reads, memory_order_acquire) < 10) {}
    for (int iter = 0; iter < 40; ++iter) {
        uint64_t ct = 0u;
        uint64_t tok = (uint64_t)(10 + iter);
        assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, tok, &ct, NULL, NULL) == FX_OK);
        assert(call_svc_tok(tok, &ct, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
        assert(call_svc_tok(tok, &ct, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
        assert(call_svc_tok(tok, &ct, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
        assert(call_svc_tok(tok, &ct, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
        assert(call_svc_tok(tok, &ct, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
        assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, tok, &ct, NULL, NULL) == FX_OK);
    }
    atomic_store_explicit(&g_reader_stop, 1, memory_order_release);
#if defined(_WIN32)
    WaitForSingleObject(th, INFINITE);
    CloseHandle(th);
#else
    pthread_join(th, NULL);
#endif
    assert(atomic_load(&g_reader_reads) > 0);
    assert(atomic_load(&g_reg.active_copiers) == 0u);
    /* Final quiesced attach+detach pass drains any retired items pushed while reader was live. */
    uint64_t cf = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 99u, &cf, NULL, NULL) == FX_OK);
    assert(call_svc_tok(99u, &cf, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp), &rep) == FX_OK);
    assert(call_svc_tok(99u, &cf, FX_NOR_REDIRECT_FEED, blk, sizeof(blk), &rep) == FX_OK);
    assert(call_svc_tok(99u, &cf, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(99u, &cf, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &rep) == FX_OK);
    assert(call_svc_tok(99u, &cf, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 99u, &cf, NULL, NULL) == FX_OK);
    assert(g_reg.retired_tables == NULL && g_reg.used == 0u);
    assert(atomic_load(&g_alloc_a) == atomic_load(&g_free_a));
    /* Check source contract: FX_RESOURCE_ATTACH sets setup.release, discard() returns int without UNCERTAIN. */
    return 0;
}
'''
        _run_c(self, ['src/nor_redirect.c', 'src/nor.c', 'src/overlay_ranges.c', 'src/sha256.c', 'src/memory.c'], code)
        nor_txt = (ROOT / 'src/nor_redirect.c').read_text(encoding='utf-8')
        self.assertIn('.release = (void (*)(void *))free_fn', nor_txt)
        self.assertIn('if (!discard(s)) return FX_BUSY;', nor_txt)
        self.assertIn('return discard(s) ? FX_OK : FX_BUSY;', nor_txt)
        self.assertIn('if (!all_freed) return FX_BUSY;', nor_txt)

    def test_h05_partial_evict_rnull_ownership_submit_once_and_zorder_rollback(self) -> None:
        code = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_native_display.h"
#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_ui.h"

static FxHookRegistry g_hooks;
static FxHookRegistry *g_hooks_ptr = &g_hooks;
FxHookRegistry *fx_native_hooks(void) { return g_hooks_ptr; }
FxResult fx_native_vg_create_path(void) { return FX_OK; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *p, uint32_t b, uint32_t w) {
    (void)o; (void)a; (void)p; (void)b; (void)w; return FX_OK;
}
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void m_free(void *p) { free(p); }
static FxNamedBinding g_binds[2];
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0u; i < 2u; ++i)
        if (!strcmp(g_binds[i].name, name)) return &g_binds[i];
    return NULL;
}
FxResult fx_platform_retain_context(FxPlatformOwner *o, FxProviderContext *c) {
    c->next = atomic_load(&o->provider_contexts);
    atomic_store(&o->provider_contexts, c);
    return FX_OK;
}
FxResult fx_ui_reference(FxPlatformOwner *o, int a) { (void)o;(void)a; return FX_OK; }
FxResult fx_ui_page_slot(FxPlatformOwner *o, uint32_t c, uint32_t *s) { (void)o;(void)c; if (s)*s = 0u; return FX_OK; }
FxResult fx_ui_poll_message(FxPlatformOwner *o, void *d, uint32_t c, uint32_t *n) { (void)o;(void)d;(void)c; if (n)*n = 0u; return FX_EMPTY; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; }

static int g_gui_locked = 0, g_collect_saw_locked = -1;
static int g_vis_calls = 0, g_en_calls = 0, g_destroy_calls = 0;
static int g_bind_calls = 0, g_touch_calls = 0, g_bind_before_clear = 0;
static int g_draw_body_calls = 0, g_submit_calls = 0, g_submit_saw_locked = -1;
static int g_clear_calls = 0, g_remove_calls = 0, g_insert_calls = 0;
static void *g_inserted_objs[8];
static int g_inserted_n = 0;
static uint32_t g_last_vis = 99u, g_last_en = 99u;
static uint32_t g_insert_mask = 0xffu; /* bit i = insert result for i-th insert in call */
static uint32_t g_cur_view_id = 1u, g_cur_dev = 10u, g_cur_glob_tgt = 2u;
static _Alignas(8) uint8_t g_surf[0x200];
static uint32_t g_target_arr[3] = { 10u, 1u, 2u };
static _Alignas(8) uint8_t g_view_buf[0x200];
static void *g_cur_view_val = g_view_buf;

static void m_lock(void *p) { (void)p; assert(g_gui_locked == 0); g_gui_locked = 1; }
static void m_unlock(void *p) { (void)p; assert(g_gui_locked == 1); g_gui_locked = 0; }
static void m_gfx_acq(void) {}
static void m_gfx_rel(void) {}
static void m_destroy_img(uint32_t img) { (void)img; ++g_destroy_calls; }
static uint32_t m_remove(void *s, void *o) { (void)s; (void)o; assert(g_gui_locked == 1); ++g_remove_calls; return 1u; }
static uint32_t m_insert(void *s, void *o) {
    (void)s; assert(g_gui_locked == 1);
    uint32_t idx = (uint32_t)(g_insert_calls++);
    uint32_t ok = (g_insert_mask >> (idx & 7u)) & 1u;
    if (ok && g_inserted_n < 8) g_inserted_objs[g_inserted_n++] = o;
    return ok;
}
static void m_bind(void *o) { (void)o; ++g_bind_calls; }
static void m_touch_clear(const uint16_t *r, const uint32_t *sz, void *p) { (void)r;(void)sz;(void)p; ++g_touch_calls; }
static void m_set_vis(void *s, uint32_t v) { (void)s; ++g_vis_calls; g_last_vis = v; }
static void m_target_en(uint32_t a, uint32_t b, uint32_t c, uint32_t en) {
    (void)a; (void)b; (void)c; ++g_en_calls; g_last_en = en;
}
static uint32_t m_draw_body(void *s, void *a, void *b) { (void)s;(void)a;(void)b; ++g_draw_body_calls; return 0u; }
static void m_submit(void *p, uint32_t a, uint32_t b) {
    (void)p;(void)a;(void)b;
    g_submit_saw_locked = g_gui_locked;
    ++g_submit_calls;
}
static uint32_t m_vgi(uint32_t k) { (void)k; return 0u; }
static void m_vggetfv(uint32_t k, int32_t c, void *o) { (void)k; memset(o, 0, (size_t)c * 4u); }
static void m_vgseti(uint32_t k, int32_t v) { (void)k;(void)v; }
static void m_vgsetfv(uint32_t k, int32_t c, const void *v) { (void)k;(void)c;(void)v; }
static void m_vgclear(int32_t x, int32_t y, int32_t w, int32_t h) {
    (void)x;(void)y;(void)w;(void)h;
    if (g_bind_calls > 0 && g_touch_calls > 0) g_bind_before_clear = 1;
    ++g_clear_calls;
}
static uint32_t m_vgerr(void) { return 0u; }
static uint32_t m_cur_device(void) { return g_cur_dev; }
static uint32_t m_global_target(uint32_t idx) { (void)idx; return g_cur_glob_tgt; }
static uint32_t m_view_id(void *v) { (void)v; return g_cur_view_id; }
static uint32_t m_view_state(void *v) { (void)v; return 1u; }

static int g_progress = 1;
const FxNativeDisplayProfile fx_native_display_profile = {
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .native_graphics_acquire = (uintptr_t)m_gfx_acq,
    .native_graphics_release = (uintptr_t)m_gfx_rel,
    .vgDestroyImage = (uintptr_t)m_destroy_img,
    .vgGeti = (uintptr_t)m_vgi,
    .vgGetfv = (uintptr_t)m_vggetfv,
    .vgSeti = (uintptr_t)m_vgseti,
    .vgSetfv = (uintptr_t)m_vgsetfv,
    .vgClear = (uintptr_t)m_vgclear,
    .vgGetError = (uintptr_t)m_vgerr,
    .gui_bind_target = (uintptr_t)m_bind,
    .native_transparent_clear_rectangle = (uintptr_t)m_touch_clear,
    .gui_object_remove = (uintptr_t)m_remove,
    .gui_object_insert = (uintptr_t)m_insert,
    .gui_set_visible = (uintptr_t)m_set_vis,
    .native_graphics_target_enable = (uintptr_t)m_target_en,
    .gui_extended_draw_body = (uintptr_t)m_draw_body,
    .native_menu_compositor_submit = (uintptr_t)m_submit,
    .native_menu_progress = (uintptr_t)&g_progress,
    .ram_begin = (uintptr_t)g_view_buf,
    .ram_end = (uintptr_t)g_view_buf + sizeof(g_view_buf),
    .current_view_pointer = (uintptr_t)&g_cur_view_val,
    .native_view_id = (uintptr_t)m_view_id,
    .native_view_state = (uintptr_t)m_view_state,
    .shooting_view_id = 1u,
    .native_graphics_current_device = (uintptr_t)m_cur_device,
    .native_global_target = (uintptr_t)m_global_target,
};

static FxNativeDisplay *g_pair[2];
static uint32_t collect_pair(void *ctx, FxNativeDisplay **out, uint32_t cap) {
    (void)ctx; assert(cap >= 2u);
    g_collect_saw_locked = g_gui_locked;
    out[0] = g_pair[0]; out[1] = g_pair[1];
    return 2u;
}
static int g_evicted = 0;
static void on_evict_count(void *ctx, FxNativeDisplay *d) { (void)ctx;(void)d; assert(g_gui_locked == 1); ++g_evicted; }

int main(void) {
    /* 1. Verify mutex-first + partial insert failure on r == NULL does NOT disable live surface! */
    FxNativeDisplay d0, d1;
    memset(&d0, 0, sizeof(d0)); memset(&d1, 0, sizeof(d1));
    memcpy(g_surf + 0x108u, g_target_arr, sizeof(g_target_arr));
    d0.application = (uintptr_t)g_view_buf; d1.application = (uintptr_t)g_view_buf;
    d0.attached = 1u; d0.global_overlay = 1u; d0.surface = g_surf; d0.width = 640u; d0.height = 480u;
    d1.attached = 1u; d1.global_overlay = 1u; d1.surface = g_surf; d1.width = 640u; d1.height = 480u;
    memcpy(d0.target, g_target_arr, sizeof(g_target_arr));
    memcpy(d1.target, g_target_arr, sizeof(g_target_arr));
    d0.image_cache.entries[0].valid = 1u; d0.image_cache.entries[0].handle = 11u;
    d1.image_cache.entries[0].valid = 1u; d1.image_cache.entries[0].handle = 22u;
    g_pair[0] = &d0; g_pair[1] = &d1;

    g_hooks_ptr = NULL;
    g_insert_calls = 0; g_insert_mask = 0x01u; /* d0 succeeds, d1 fails */
    assert(fx_native_display_sync_global_order(collect_pair, on_evict_count, NULL) == FX_IO);
    assert(g_collect_saw_locked == 1 && g_gui_locked == 0 && g_evicted == 1);
    assert(d0.attached == 1u && d1.attached == 0u);
    assert(g_vis_calls == 0 && g_en_calls == 0 && g_clear_calls == 0);

    /* 2. Last-layer insert failure when owns_global_target() == 0 skips restore. */
    g_hooks_ptr = &g_hooks;
    memset(&g_hooks, 0, sizeof(g_hooks));
    d0.attached = 1u; d1.attached = 0u;
    g_hooks.scene_layers.global_attach_count = 1u;
    g_hooks.scene_layers.global_surface = g_surf;
    g_hooks.scene_layers.global_orig_visible = 7u;
    g_hooks.scene_layers.global_orig_target_enabled = 3u;
    g_cur_dev = 999u; /* mismatch -> owns_global_target == 0 */
    g_insert_calls = 0; g_insert_mask = 0u;
    assert(fx_native_display_sync_global_order(collect_pair, NULL, NULL) == FX_IO);
    assert(g_vis_calls == 0 && g_en_calls == 0 && g_submit_calls == 0);

    /* 3. Last-layer insert failure when owned runs clear, invalidate, restore, draw_body, and submits AFTER unlock. */
    g_cur_dev = 10u;
    d0.attached = 1u; d0.width = 640u; d0.height = 480u;
    d0.image_cache.entries[0].valid = 1u; d0.image_cache.entries[0].handle = 33u;
    g_hooks.scene_layers.global_attach_count = 1u;
    g_hooks.scene_layers.global_surface = g_surf;
    g_insert_calls = 0; g_insert_mask = 0u; g_destroy_calls = 0;
    assert(fx_native_display_sync_global_order(collect_pair, NULL, NULL) == FX_IO);
    assert(g_destroy_calls == 1 && g_clear_calls == 1 && g_bind_before_clear == 1 && g_draw_body_calls == 1);
    assert(g_vis_calls == 1 && g_last_vis == 7u && g_en_calls == 1 && g_last_en == 3u);
    assert(g_submit_calls == 1 && g_submit_saw_locked == 0 && g_gui_locked == 0);

    /* 4. Real native_scene.c integration: partial evict cleans r->layers[], slot_mask, gate, preserve_backdrop, AND SET_ZORDER rolls back! */
    g_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)m_alloc, {0}};
    g_binds[1] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)m_free, {0}};
    FxPlatformOwner owner; memset(&owner, 0, sizeof(owner)); owner.owner = 1u;
    uint64_t c0 = 0u, c1 = 0u;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 1u, &c0, NULL, NULL) == FX_OK);
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 2u, &c1, NULL, NULL) == FX_OK);
    FxNativeSceneState *s0 = (FxNativeSceneState *)(uintptr_t)c0;
    FxNativeSceneState *s1 = (FxNativeSceneState *)(uintptr_t)c1;
    memset(&g_hooks, 0, sizeof(g_hooks));
    s0->z_order = 10u; s1->z_order = 20u;
    s0->reg_seq = 1u; s1->reg_seq = 2u;
    s0->layer_slot = 1u; s1->layer_slot = 2u;
    g_hooks.scene_layers.slot_mask = 3u;
    g_hooks.scene_layers.count = 2u;
    g_hooks.scene_layers.layers[0] = s0;
    g_hooks.scene_layers.layers[1] = s1;
    g_hooks.scene_layers.global_attach_count = 2u;
    g_hooks.scene_layers.global_surface = g_surf;
    atomic_store(&s0->gate, 1u); atomic_store(&s1->gate, 1u);
    s0->display.attached = 1u; s0->display.global_overlay = 1u; s0->display.surface = g_surf;
    s1->display.attached = 1u; s1->display.global_overlay = 1u; s1->display.surface = g_surf;
    atomic_store(&s0->display.preserve_backdrop, 0u);
    atomic_store(&s1->display.preserve_backdrop, 1u);

    /* SET_ZORDER fails on s0 insert (bit0=0, bit1=1): s0 evicted, s1 becomes index 0 with preserve_backdrop=0, slot_mask drops bit 0! */
    g_insert_calls = 0; g_insert_mask = 0x02u;
    FxServiceRequest q = {0}; q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = 5u;
    FxServiceReply a = {0};
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, &owner, 1u, &c0, &q, &a) == FX_IO);
    assert(s0->z_order == 10u); /* rolled back */
    assert(g_hooks.scene_layers.count == 1u && g_hooks.scene_layers.layers[0] == s1);
    assert(g_hooks.scene_layers.slot_mask == 2u);
    assert((atomic_load(&s0->gate) & 1u) == 0u);
    assert(atomic_load(&s1->display.preserve_backdrop) == 0u);
    assert(s1->display.attached == 1u);

    /* 5. 3-layer SET_ZORDER rollback when s2 fails evict MUST re-sync GUI surface order to [s0, s1]! */
    uint64_t c2 = 0u;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 3u, &c2, NULL, NULL) == FX_OK);
    FxNativeSceneState *s2 = (FxNativeSceneState *)(uintptr_t)c2;
    memset(&g_hooks, 0, sizeof(g_hooks));
    s0->z_order = 10u; s1->z_order = 20u; s2->z_order = 30u;
    s0->reg_seq = 1u; s1->reg_seq = 2u; s2->reg_seq = 3u;
    s0->layer_slot = 1u; s1->layer_slot = 2u; s2->layer_slot = 3u;
    g_hooks.scene_layers.slot_mask = 7u; g_hooks.scene_layers.count = 3u;
    g_hooks.scene_layers.layers[0] = s0; g_hooks.scene_layers.layers[1] = s1; g_hooks.scene_layers.layers[2] = s2;
    g_hooks.scene_layers.global_attach_count = 3u; g_hooks.scene_layers.global_surface = g_surf;
    atomic_store(&s0->gate, 1u); atomic_store(&s1->gate, 1u); atomic_store(&s2->gate, 0u); /* even gate test! */
    s0->display.attached = 1u; s0->display.global_overlay = 1u; s0->display.surface = g_surf;
    s1->display.attached = 1u; s1->display.global_overlay = 1u; s1->display.surface = g_surf;
    s2->display.attached = 1u; s2->display.global_overlay = 1u; s2->display.surface = g_surf;
    /* First reorder: [s1, s0, s2], s2 fails (bit2=0); rollback re-sync inserts [s0, s1] (bits3,4=1). */
    g_insert_calls = 0; g_inserted_n = 0; g_insert_mask = 0x1bu;
    q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = 25u;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, &owner, 1u, &c0, &q, &a) == FX_IO);
    assert(s0->z_order == 10u);
    assert(g_hooks.scene_layers.count == 2u && g_hooks.scene_layers.layers[0] == s0 && g_hooks.scene_layers.layers[1] == s1);
    assert(atomic_load(&s0->display.preserve_backdrop) == 0u && atomic_load(&s1->display.preserve_backdrop) == 1u);
    /* Verify final GUI insert order matches rolled-back [s0, s1]! */
    assert(g_inserted_n == 4 && g_inserted_objs[2] == s0->display.object && g_inserted_objs[3] == s1->display.object);
    /* Verify evicted s2 had its even gate epoch bumped (0 -> 2), blocking stale CAS(0 -> 1)! */
    assert(atomic_load(&s2->gate) == 2u);
    return 0;
}
'''
        _run_c(self, ['src/native_scene.c', 'src/native_display.c', 'src/scene.c', 'src/memory.c'], code)
        scene_txt = (ROOT / 'src/native_scene.c').read_text(encoding='utf-8')
        # Confirm redundant sync_global_order() was removed from layer_register().
        reg_idx = scene_txt.index('static FxResult layer_register(')
        unreg_idx = scene_txt.index('static void layer_unregister(')
        self.assertNotIn('sync_global_order(r)', scene_txt[reg_idx:unreg_idx])

    def test_h10_epoch_races_a_b_c_and_second_shutdown(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "fenestra_startup_service.h"
#include "fenestra_c110_startup.h"

static uint8_t g_files[3][128];
static uint32_t g_sizes[3];
static int g_exists[3];
static int g_stop_calls = 0, g_mode = 0;
static FxStartupService g_svc;

static FxResult io_read(void *c, uint32_t k, uint8_t *buf, uint32_t cap, uint32_t *out) {
    (void)c;
    if (k >= 3u) return FX_ARGUMENT;
    if (!g_exists[k]) return FX_EMPTY;
    uint32_t n = g_sizes[k]; if (n > cap) n = cap;
    memcpy(buf, g_files[k], n); *out = n; return FX_OK;
}
static FxResult io_create(void *c, uint32_t k, const uint8_t *buf, uint32_t n) {
    (void)c;
    if (k >= 3u || n > sizeof(g_files[0])) return FX_ARGUMENT;
    memcpy(g_files[k], buf, n); g_sizes[k] = n; g_exists[k] = 1; return FX_OK;
}
static FxResult io_remove(void *c, uint32_t k) {
    (void)c;
    if (k >= 3u) return FX_ARGUMENT;
    g_exists[k] = 0; g_sizes[k] = 0u; return FX_OK;
}
static FxResult b_act(void *c) { (void)c; return FX_OK; }
static FxResult b_health(void *c) { (void)c; return FX_OK; }
static uint64_t b_tok(void *c) { (void)c; return 42u; }
static FxResult b_stop(void *c) {
    (void)c;
    ++g_stop_calls;
    if (g_mode == 1) {
        /* Race B: cancel AND immediate 2nd shutdown arrive BEFORE stop() returns FX_OK! */
        g_mode = 0;
        assert(fx_startup_service_cancel_shutdown(&g_svc) == 0);
        uint32_t ep2 = fx_startup_service_begin_shutdown(&g_svc);
        assert(ep2 == 15u);
        return FX_OK;
    }
    return FX_OK;
}

static int32_t sf_open(const char *p, uint32_t m, uint32_t f) { (void)p;(void)m;(void)f; return 1; }
static uint32_t sf_read(int32_t fd, void *b, uint32_t n, uint32_t *d) { (void)fd;(void)b;(void)n; *d = 0u; return 0u; }
static uint32_t sf_write(int32_t fd, const void *b, uint32_t n, uint32_t *d, void *x) { (void)fd;(void)b;(void)x; *d = n; return 0u; }
static uint32_t sf_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t sf_remove(const char *p) { (void)p; return 0u; }

int main(void) {
    FxStartupBackend be = {NULL, b_act, b_health, b_stop, b_tok};
    fx_startup_service_init(&g_svc, 0x1234u, be);
    g_svc.io = (FxStartupIO){NULL, io_read, io_create, io_remove};
    assert(fx_startup_inspect(&g_svc.journal, &g_svc.io) == FX_OK);
    assert(fx_startup_reset(&g_svc.journal, &g_svc.io, FX_STARTUP_AUTO) == FX_OK);
    assert(fx_startup_arm(&g_svc.journal, &g_svc.io, 1u) == FX_OK);
    fx_startup_running(&g_svc.journal);

    /* Race B: ep1 (gen=4|3=7) cancelled (->8) + ep2 (gen=12|3=15) started inside stop()! */
    g_mode = 1;
    uint32_t ep1 = fx_startup_service_begin_shutdown(&g_svc);
    assert(ep1 == 7u);
    fx_startup_service_tick(&g_svc);
    assert(g_stop_calls == 1);
    assert(!fx_startup_service_shutdown_completed(&g_svc, 7u));
    assert(!fx_startup_service_shutdown_completed(&g_svc, 15u));
    assert(g_svc.journal.phase == FX_STARTUP_RUNNING && g_exists[FX_STARTUP_FLAG] == 1);

    /* Next tick executes real shutdown for ep2 (gen=12|3=15) -> clean_shutdown + done_epoch==12. */
    fx_startup_service_tick(&g_svc);
    assert(g_stop_calls == 2);
    assert(fx_startup_service_shutdown_completed(&g_svc, 15u));
    assert(g_svc.journal.phase == FX_STARTUP_STOPPED && g_exists[FX_STARTUP_FLAG] == 0);
    fx_startup_service_end_cleanup(&g_svc, 15u);
    assert(!fx_startup_service_cleanup_open(&g_svc, 15u));
    assert(fx_startup_service_shutting_down(&g_svc));

    /* Race C + wraparound on FxC110Startup: stale worker writes done_epoch=4 after cancel moved 7->8 -> never fools ep=15! */
    FxC110Startup zs;
    memset(&zs, 0, sizeof(zs));
    uint32_t zep1 = fx_c110_startup_begin_shutdown(&zs);
    assert(zep1 == 7u && fx_c110_startup_shutting_down(&zs) && fx_c110_startup_cleanup_open(&zs, zep1));
    assert(fx_c110_startup_cancel_shutdown(&zs) == 0); /* not completed yet */
    assert(!fx_c110_startup_shutting_down(&zs) && !fx_c110_startup_cleanup_open(&zs, zep1));
    atomic_store_explicit(&zs.shutdown_done_epoch, 4u, memory_order_release);
    uint32_t zep3 = fx_c110_startup_begin_shutdown(&zs);
    assert(zep3 == 15u);
    assert(!fx_c110_startup_shutdown_completed(&zs, zep3));
    fx_c110_startup_end_cleanup(&zs, zep1);
    assert(fx_c110_startup_cleanup_open(&zs, zep3));
    atomic_store_explicit(&zs.shutdown_done_epoch, 12u, memory_order_release);
    assert(fx_c110_startup_shutdown_completed(&zs, zep3));
    assert(fx_c110_startup_cancel_shutdown(&zs) == 1);
    /* Wraparound from UINT32_MAX (0xFFFFFFFC|3) must skip legacy 0u and land on 4u! */
    atomic_store_explicit(&zs.shutdown_epoch, UINT32_C(0xFFFFFFFF), memory_order_release);
    assert(fx_c110_startup_cancel_shutdown(&zs) == 0);
    assert(atomic_load_explicit(&zs.shutdown_epoch, memory_order_acquire) == 4u);
    /* Single-word authority check on real startup_files.c: stale legacy shutdown=1 is ignored when epoch=8u! */
    FxStartupFiles sf; memset(&sf, 0, sizeof(sf));
    _Atomic uint32_t leg_sd = 1u, leg_cw = 0u, ep_word = 8u;
    sf.shutdown = &leg_sd; sf.cleanup_window = &leg_cw; sf.shutdown_epoch = &ep_word;
    static const FxStartupFileProfile prof = {sf_open, sf_read, sf_write, sf_close, sf_remove, {"a", "b", "c"}, UINT32_C(0x80000010)};
    sf.profile = &prof;
    FxStartupIO sf_io;
    assert(fx_startup_files(&sf_io, &sf) == FX_OK);
    uint8_t rec[FX_STARTUP_RECORD]; memset(rec, 0x11, sizeof(rec));
    assert(sf_io.create(sf_io.context, FX_STARTUP_CFG0, rec, FX_STARTUP_RECORD) == FX_OK);
    /* Active + cleanup (7u): create blocked (FX_STATE), FLAG remove allowed (FX_OK), CFG0 remove blocked (FX_TIMEOUT). */
    atomic_store(&leg_sd, 0u); atomic_store(&ep_word, 7u);
    assert(sf_io.create(sf_io.context, FX_STARTUP_CFG0, rec, FX_STARTUP_RECORD) == FX_STATE);
    assert(sf_io.remove(sf_io.context, FX_STARTUP_FLAG) == FX_OK);
    assert(sf_io.remove(sf_io.context, FX_STARTUP_CFG0) == FX_TIMEOUT);
    /* Active, cleanup closed (5u): FLAG remove blocked (FX_TIMEOUT). */
    atomic_store(&ep_word, 5u);
    assert(sf_io.remove(sf_io.context, FX_STARTUP_FLAG) == FX_TIMEOUT);
    return 0;
}
'''
        _run_c(self, ['src/startup_service.c', 'src/startup_files.c', 'src/startup.c', 'src/sha256.c', 'src/memory.c'], code)
        # Race A: Z9 and Z6III startup_stop() must NEVER write s->shutdown = 1u, no code reads ->shutdown directly.
        for p in ('src/platform/z9_c532/menu.c', 'src/platform/z63_c201/menu.c'):
            txt = (ROOT / p).read_text(encoding='utf-8')
            self.assertNotIn('atomic_store(&s->shutdown,1u)', txt)
            self.assertIsNone(re.search(r'->shutdown\)', txt), f'raw ->shutdown read in {p}')
            self.assertIn('return FX_BUSY;', txt[txt.index('static FxResult startup_stop('):txt.index('static uint64_t startup_token(')])
            self.assertIn('fx_startup_service_begin_shutdown(&s->startup)', txt)
            self.assertIn('fx_startup_service_cancel_shutdown(&s->startup)', txt)
            self.assertIn('.shutdown_epoch=&s->startup.shutdown_epoch', txt)
        zr_st = (ROOT / 'src/platform/zr_c110/startup.c').read_text(encoding='utf-8')
        self.assertIn('if(still_same && cw_ok && s->journal.phase==FX_STARTUP_RUNNING)', zr_st)
        self.assertIn('.shutdown_epoch=&s->shutdown_epoch', (ROOT / 'src/platform/zr_c110/startup_files.c').read_text(encoding='utf-8'))

    def test_m01_observation_step_and_read_oob_hardening(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_observation.h"
#include "fenestra_ptp.h"

static uint64_t g_now = 1000u;
static uint64_t m_clk(void *c) { (void)c; return g_now; }
static int m_rd(void *c, uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) {
    (void)c; (void)a; (void)p; memset(o, 0x11, n); return 0;
}

static uint64_t arm(FxObservation *obs, FxObservationIO *io, uint8_t nonce_byte) {
    uint8_t req[44]; memset(req, 0, sizeof(req));
    fx_ptp_put32(req, FX_OBS_ARM);
    req[4] = nonce_byte;
    fx_ptp_put32(req + 20, 1u);
    fx_ptp_put32(req + 24, 100u);
    fx_ptp_put32(req + 28, 1000u);
    fx_ptp_put32(req + 32, 4u);
    uint8_t out[256]; uint32_t n = sizeof(out);
    assert(fx_observation_request(obs, io, req, sizeof(req), out, &n) == FX_PTP_OK);
    return fx_ptp_get64(out + 16u);
}

int main(void) {
    FxObservation *obs = calloc(1u, sizeof(*obs));
    assert(obs);
    FxObservationSegment seg = { .address = 0x1000u, .bytes = 16u };
    FxObservationIO io = {
        .clock = m_clk, .read = m_rd, .frequency = 1000u, .boot = 1u, .activation = 1u,
        .segments = &seg, .segment_count = 0u, .io_flags = FX_OBS_IO_PARAMETERIZED,
    };

    /* 0. DESCRIBE with seg_count==0 returns record_size==0 and rejects short out_cap. */
    uint8_t desc[4]; fx_ptp_put32(desc, FX_OBS_DESCRIBE);
    uint8_t out[256]; uint32_t n = 100u;
    assert(fx_observation_request(obs, &io, desc, 4u, out, &n) == FX_PTP_ARGUMENT);
    n = sizeof(out);
    assert(fx_observation_request(obs, &io, desc, 4u, out, &n) == FX_PTP_OK);
    assert(fx_ptp_get32(out + 44u) == 0u);

    /* 1. record_size_for(io) == 0u sentinel after ARM -> FAULT/SOURCE_ERROR, zero bytes written. */
    io.segment_count = 1u;
    memset(obs->data, 0xaa, sizeof(obs->data));
    (void)arm(obs, &io, 1u);
    seg.bytes = FX_OBS_BYTES;
    g_now = 1150u;
    fx_observation_step(obs, &io, 1);
    assert(obs->phase == FX_OBS_FAULT && obs->reason == FX_OBS_SOURCE_ERROR);
    assert(obs->used == 0u && obs->data[0] == 0xaau && obs->data[127] == 0xaau);

    /* 2. segment_count == 0 after ARM -> FAULT/SOURCE_ERROR, zero bytes written. */
    seg.bytes = 16u;
    fx_observation_init(obs);
    memset(obs->data, 0xbb, sizeof(obs->data));
    g_now = 1200u;
    (void)arm(obs, &io, 2u);
    io.segment_count = 0u;
    g_now = 1350u;
    fx_observation_step(obs, &io, 1);
    assert(obs->phase == FX_OBS_FAULT && obs->reason == FX_OBS_SOURCE_ERROR);
    assert(obs->used == 0u && obs->data[0] == 0xbbu);

    /* 3. Corrupted s->used > FX_OBS_BYTES -> FAULT, s->used cleared to 0, and FX_OBS_READ fails closed! */
    io.segment_count = 1u;
    fx_observation_init(obs);
    g_now = 1400u;
    uint64_t cid = arm(obs, &io, 3u);
    obs->used = FX_OBS_BYTES + 16u;
    g_now = 1550u;
    fx_observation_step(obs, &io, 1);
    assert(obs->phase == FX_OBS_FAULT && obs->reason == FX_OBS_SOURCE_ERROR && obs->used == 0u);
    uint8_t rd[36]; memset(rd, 0, sizeof(rd));
    fx_ptp_put32(rd, FX_OBS_READ);
    fx_ptp_put64(rd + 4u, cid);
    fx_ptp_put64(rd + 12u, 1u);
    fx_ptp_put64(rd + 20u, 1u);
    fx_ptp_put32(rd + 28u, FX_OBS_BYTES);
    fx_ptp_put32(rd + 32u, 16u);
    n = sizeof(out);
    assert(fx_observation_request(obs, &io, rd, sizeof(rd), out, &n) == FX_PTP_ARGUMENT);
    /* out_cap == 0 on FX_OBS_READ must also fail closed! */
    n = 0u;
    fx_ptp_put32(rd + 28u, 0u);
    assert(fx_observation_request(obs, &io, rd, sizeof(rd), out, &n) == FX_PTP_ARGUMENT);

    /* 4. ALL 5 status()-returning ops reject out_cap < FX_OBS_STATUS_BYTES (191u and 0u). */
    fx_observation_init(obs);
    uint8_t req[44]; memset(req, 0, sizeof(req));
    req[4] = 9u; fx_ptp_put32(req + 20u, 1u); fx_ptp_put32(req + 24u, 100u);
    fx_ptp_put32(req + 28u, 1000u); fx_ptp_put32(req + 32u, 1u);
    fx_ptp_put32(req, FX_OBS_ARM); n = FX_OBS_STATUS_BYTES - 1u;
    assert(fx_observation_request(obs, &io, req, 44u, out, &n) == FX_PTP_ARGUMENT);
    fx_ptp_put32(req, FX_OBS_SNAPSHOT); n = 0u;
    assert(fx_observation_request(obs, &io, req, 44u, out, &n) == FX_PTP_ARGUMENT);
    uint8_t fnd[20]; memset(fnd, 0, sizeof(fnd)); fx_ptp_put32(fnd, FX_OBS_FIND); fnd[4] = 9u;
    fx_ptp_put32(req, FX_OBS_ARM); n = sizeof(out);
    assert(fx_observation_request(obs, &io, req, 44u, out, &n) == FX_PTP_OK);
    uint64_t cid2 = fx_ptp_get64(out + 16u);
    n = FX_OBS_STATUS_BYTES - 1u;
    assert(fx_observation_request(obs, &io, fnd, sizeof(fnd), out, &n) == FX_PTP_ARGUMENT);
    uint8_t tkt[28]; memset(tkt, 0, sizeof(tkt));
    fx_ptp_put64(tkt + 4u, cid2); fx_ptp_put64(tkt + 12u, 1u); fx_ptp_put64(tkt + 20u, 1u);
    fx_ptp_put32(tkt, FX_OBS_STATUS); n = FX_OBS_STATUS_BYTES - 1u;
    assert(fx_observation_request(obs, &io, tkt, sizeof(tkt), out, &n) == FX_PTP_ARGUMENT);
    fx_ptp_put32(tkt, FX_OBS_STOP); n = FX_OBS_STATUS_BYTES - 1u;
    assert(fx_observation_request(obs, &io, tkt, sizeof(tkt), out, &n) == FX_PTP_ARGUMENT);
    free(obs);
    return 0;
}
'''
        _run_c(self, ['src/observation.c', 'src/ptp.c', 'src/sha256.c', 'src/memory.c'], code)

    def test_h06_l3_pool_free_tables_atomic_concurrent_with_barrier(self) -> None:
        code = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#if defined(_WIN32)
#include <windows.h>
#else
#include <pthread.h>
#endif
#include "fenestra_native_mmu.h"

static FxNativeL3Pool g_pool;
static _Atomic uint32_t g_mmu_lock = 0u;
static _Atomic uint32_t g_ready = 0u;
static _Atomic uint32_t g_stop = 0u;
static _Atomic uint32_t g_taken = 0u;

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}
static void *my_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, bytes); }
static void my_free(void *p) { free(p); }
static FxResult my_pa(void *ctx, uintptr_t va, uint64_t *pa) { (void)ctx; *pa = ((uint64_t)va & ~UINT64_C(4095)); return FX_OK; }
static void mmu_lock(void) { while (atomic_exchange_explicit(&g_mmu_lock, 1u, memory_order_acquire)) {} }
static void mmu_unlock(void) { atomic_store_explicit(&g_mmu_lock, 0u, memory_order_release); }

static void worker_take(void) {
    atomic_fetch_add_explicit(&g_ready, 1u, memory_order_release);
    while (atomic_load_explicit(&g_ready, memory_order_acquire) < 2u) {}
    for (uint32_t i = 0u; i < 4000u; ++i) {
        uint64_t va = 0u, pa = 0u;
        mmu_lock();
        if (fx_native_l3_pool_take_locked(&g_pool, &va, &pa) == FX_OK)
            atomic_fetch_add_explicit(&g_taken, 1u, memory_order_relaxed);
        mmu_unlock();
    }
    atomic_store_explicit(&g_stop, 1u, memory_order_release);
}
#if defined(_WIN32)
static DWORD WINAPI thread_proc(LPVOID arg) { (void)arg; worker_take(); return 0; }
#else
static void *thread_proc(void *arg) { (void)arg; worker_take(); return NULL; }
#endif

int main(void) {
    fx_native_l3_pool_init(&g_pool, 2048u);
    assert(fx_native_l3_pool_ensure(&g_pool, 8u, my_alloc, my_free, my_pa, NULL) == FX_OK);
#if defined(_WIN32)
    HANDLE th = CreateThread(NULL, 0, thread_proc, NULL, 0, NULL);
    assert(th != NULL);
#else
    pthread_t th;
    assert(pthread_create(&th, NULL, thread_proc, NULL) == 0);
#endif
    atomic_fetch_add_explicit(&g_ready, 1u, memory_order_release);
    while (atomic_load_explicit(&g_ready, memory_order_acquire) < 2u) {}
    for (uint32_t round = 0u; round < 500u && !atomic_load_explicit(&g_stop, memory_order_acquire); ++round)
        (void)fx_native_l3_pool_ensure(&g_pool, 64u, my_alloc, my_free, my_pa, NULL);
#if defined(_WIN32)
    WaitForSingleObject(th, INFINITE);
    CloseHandle(th);
#else
    pthread_join(th, NULL);
#endif
    uint32_t actual_free = 0u, actual_total = 0u, actual_used = 0u;
    for (FxNativeL3Chunk *c = atomic_load(&g_pool.chunks); c; c = c->next) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            ++actual_total;
            if (c->entries[i].in_use) ++actual_used;
            else ++actual_free;
        }
    }
    assert(actual_total == atomic_load(&g_pool.total_tables));
    assert(actual_used == atomic_load(&g_taken));
    assert(actual_free == atomic_load(&g_pool.free_tables));
    assert(actual_free + actual_used == actual_total);
    assert(fx_native_l3_pool_available(&g_pool) == actual_free + (2048u - actual_total));

    /* Verify UINT32_MAX-near max_tables check cannot overflow even when total_tables is near UINT32_MAX! */
    FxNativeL3Pool near_max;
    fx_native_l3_pool_init(&near_max, UINT32_MAX);
    atomic_store_explicit(&near_max.total_tables, UINT32_MAX - 2u, memory_order_release);
    assert(fx_native_l3_pool_ensure(&near_max, 4u, my_alloc, my_free, my_pa, NULL) == FX_BUDGET);
    assert(atomic_load(&near_max.total_tables) == UINT32_MAX);
    assert(atomic_load(&near_max.free_tables) == 2u);
    assert(fx_native_l3_pool_ensure(&near_max, 4u, my_alloc, my_free, my_pa, NULL) == FX_BUDGET);
    assert(atomic_load(&near_max.total_tables) == UINT32_MAX);
    return 0;
}
'''
        flags = None if os.name == 'nt' else ['-pthread']
        _run_c(self, ['src/native_mmu_engine.c', 'src/memory.c'], code, extra_flags=flags)


if __name__ == '__main__':
    unittest.main()
