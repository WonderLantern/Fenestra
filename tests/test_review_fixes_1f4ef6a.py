"""Regression tests verifying all confirmed fixes from the 1f4ef6a review."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'host'))
import inspect_nor_cpu as inc  # noqa: E402
from platform_profiles import load  # noqa: E402


def _run_c(tc: unittest.TestCase, sources: list[str], code: str, *, extra_flags: list[str] | None = None) -> None:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        tc.skipTest('host C compiler unavailable')
    (ROOT / 'build').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='rfix2-', dir=ROOT / 'build') as tmp:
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
        subprocess.run(cmd, cwd=ROOT, check=True, timeout=60)
        subprocess.run([str(exe)], cwd=ROOT, check=True, timeout=20)


class ReviewFixes1f4ef6aTests(unittest.TestCase):
    def test_c03_aarch64_hooked_and_unhooked_bitmap_and_rollback(self) -> None:
        clang = shutil.which('clang')
        lld = shutil.which('ld.lld')
        objcopy = shutil.which('llvm-objcopy')
        nm = shutil.which('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            self.skipTest('LLVM AArch64 toolchain unavailable')
        try:
            from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
            from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X30
        except ImportError as exc:
            self.skipTest(f'unicorn unavailable: {exc}')

        (ROOT / 'build').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='c03-uc-', dir=ROOT / 'build') as tmp:
            td = Path(tmp)
            # Fixed guest addresses for synthetic MMU context and callbacks.
            code_base = 0x40000000
            data_base = 0x40100000
            stack_top = 0x40120000
            ctx_addr = data_base
            phase_addr = data_base + 0x100
            log_addr = data_base + 0x200
            fake_raw = data_base + 0x4000

            (td / 'card_boot_profile.h').write_text(f'''
#ifndef TEST_CARD_BOOT_PROFILE_H
#define TEST_CARD_BOOT_PROFILE_H
#include <stdint.h>
#define FX_BOOT_DRIVE 'A'
#define FX_BOOT_PAGE 4096u
#define FX_BOOT_DRIVE_INDEX 0x40020000u
#define FX_BOOT_DRIVE_STATUS 0x40020004u
#define FX_BOOT_DELAY 0x40020008u
#define FX_BOOT_ALLOCATE 0x4002000cu
#define FX_BOOT_FREE 0x40020010u
#define FX_BOOT_OPEN 0x40020014u
#define FX_BOOT_READ 0x40020018u
#define FX_BOOT_CLOSE 0x4002001cu
#define FX_BOOT_CONTROL_ADDRESS 0x401ff000u
#define FX_BOOT_ALIAS_ADDRESS 0x42000000u
#define FX_BOOT_INVALIDATE_ALL 0x40020020u
#define FX_BOOT_UNMAP 0x40020024u
#define FX_BOOT_MAP 0x40020028u
#define FX_BOOT_ATTRIBUTES 0x4002002cu
#define FX_BOOT_MMU_CONTEXT {ctx_addr:#x}u
#define FX_BOOT_CTX_MAP {code_base + 0x8000:#x}u
#define FX_BOOT_CTX_UNMAP {code_base + 0x8100:#x}u
#define FX_BOOT_CTX_PROTECT {code_base + 0x8200:#x}u
#define FX_BOOT_CTX_ATTRIBUTES {code_base + 0x8300:#x}u
#define FX_BOOT_DDR_MIN 0xa00000000ULL
#define FX_BOOT_DDR_MAX 0xa40000000ULL
#endif
''', encoding='ascii')

            (td / 'stubs.c').write_text(f'''
#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_mmu_context.h"
#include <stdatomic.h>
_Atomic uint32_t fx_card_port_phase;
/* Mock hooks placed at exact FX_BOOT_CTX_* addresses via linker sections. */
__attribute__((section(".ctx_map")))
int32_t mock_ctx_map(void *ctx, uint64_t va, uint64_t len, uint64_t pa, uint32_t mode, uint32_t dev, int32_t asid) {{
    (void)va; (void)len; (void)pa; (void)mode; (void)dev; (void)asid;
    FxNativeMmuContext *v = (FxNativeMmuContext *)ctx;
    FxNativeMmuContext *src = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    uint32_t *log = (uint32_t *)(uintptr_t){log_addr:#x}u;
    v->allocated[0] |= 0x05u; /* Allocate bit 0 (also concurrently set in src) and bit 2. */
    if (atomic_load_explicit(&fx_card_port_phase, memory_order_acquire) != 0u) {{
        /* Mimic fx_native_nor_mmu_leave(): copy view.allocated back into src->allocated! */
        for (int i = 0; i < 20; ++i) src->allocated[i] = v->allocated[i];
    }} else {{
        /* Unhooked concurrent race: another core also allocated bit 0 before OR commit. */
        src->allocated[0] |= 0x01u;
    }}
    log[0] += 1u;
    return 0;
}}
__attribute__((section(".ctx_unmap")))
int32_t mock_ctx_unmap(void *ctx, uint64_t va, uint64_t len, uint32_t fl, int32_t asid) {{
    (void)ctx; (void)va; (void)len; (void)fl; (void)asid;
    uint32_t *log = (uint32_t *)(uintptr_t){log_addr:#x}u;
    log[1] += 1u;
    return 0;
}}
__attribute__((section(".ctx_prot")))
int32_t mock_ctx_protect(void *ctx, uint64_t va, uint64_t len, uint32_t m, uint32_t fl, int32_t asid) {{
    (void)ctx; (void)va; (void)len; (void)m; (void)fl; (void)asid;
    return 0;
}}
__attribute__((section(".ctx_attr")))
int32_t mock_ctx_attr(void *ctx, uint64_t va, uint32_t *out, int32_t asid) {{
    (void)ctx; (void)va; (void)asid;
    *out = 0x0fu;
    return 0;
}}
__attribute__((section(".text.drv_inv"))) void mock_inv(void) {{}}
__attribute__((section(".text.drv_alloc"))) void *mock_alloc(uint32_t b, uint32_t f) {{ (void)b; (void)f; return (void *)(uintptr_t){fake_raw:#x}u; }}
__attribute__((section(".text.drv_free"))) void mock_free(void *p) {{ (void)p; }}

int test_hooked(void) {{
    FxNativeMmuContext *src = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    for (int i = 0; i < 20; ++i) src->allocated[i] = 0u;
    src->root = 0x40110000u; src->pool = 0x40120000u; src->pages = 160u; src->private_roots = 0u;
    atomic_store_explicit(&fx_card_port_phase, 1u, memory_order_release);
    /* Direct call through fx_card_boot_map_alias_raw is blocked without real AT S1E1R; test via boot_probe-free check:
     * call mock via mmu_op by wrapping a tiny exported helper in test_entry.c below. */
    return 0;
}}
''', encoding='ascii')

            # Expose internal ctx_op_one + mmu_op + migrate_span via wrapper TU that #includes card_boot_native.c.
            (td / 'wrap.c').write_text('''
#include "card_boot_native.c"
int32_t call_ctx_map(uintptr_t va, uint64_t len, uint64_t pa, uint32_t attr) {
    return mmu_map_all(va, len, pa, attr);
}
uint64_t call_boot_irq_save(void) { return boot_irq_save(); }
void call_boot_irq_restore(uint64_t d) { boot_irq_restore(d); }
''', encoding='ascii')

            (td / 'link.ld').write_text(f'''
SECTIONS {{
  . = {code_base:#x};
  .text : {{ *(.text*) }}
  .rodata : {{ *(.rodata*) }}
  . = {code_base + 0x8000:#x};
  .tmap : {{ KEEP(*(.ctx_map)) }}
  . = {code_base + 0x8100:#x};
  .tunmap : {{ KEEP(*(.ctx_unmap)) }}
  . = {code_base + 0x8200:#x};
  .tprot : {{ KEEP(*(.ctx_prot)) }}
  . = {code_base + 0x8300:#x};
  .tattr : {{ KEEP(*(.ctx_attr)) }}
  . = {data_base + 0x2000:#x};
  .data : {{ *(.data*) }}
  .bss : {{ *(.bss*) *(COMMON) }}
}}
''', encoding='ascii')

            objs = []
            for name in ('wrap.c', 'stubs.c'):
                o = td / (name.replace('.c', '.o'))
                subprocess.run([
                    clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-Wconversion', '-Wshadow', '-DFX_FREESTANDING=1', '-DFX_CARD_PORT_INPUTS=1',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                    '-I', str(td), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-c', str(td / name), '-o', str(o),
                ], cwd=ROOT, check=True, timeout=60)
                objs.append(o)
            mem_o = td / 'memory.o'
            subprocess.run([
                clang, '--target=aarch64-none-elf', '-std=c11', '-O2', '-ffreestanding', '-fno-builtin',
                '-mgeneral-regs-only', '-mstrict-align', '-DFX_FREESTANDING=1',
                '-I', str(ROOT / 'include'), '-c', str(ROOT / 'src/memory.c'), '-o', str(mem_o),
            ], cwd=ROOT, check=True, timeout=60)
            elf = td / 't.elf'
            subprocess.run([lld, '-m', 'aarch64elf', '-T', str(td / 'link.ld'), *map(str, objs), str(mem_o), '-o', str(elf)],
                           cwd=ROOT, check=True, timeout=60)
            raw = td / 't.bin'
            subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw)], check=True)
            syms = {p[2]: int(p[0], 16) for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines()
                    if len(p := line.split()) == 3}

            uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            uc.mem_map(code_base, 0x100000, UC_PROT_ALL)
            uc.mem_map(data_base, 0x100000, UC_PROT_ALL)
            uc.mem_write(code_base, raw.read_bytes())
            # Ensure fx_card_port_phase = 1 (hooked: nor_mmu_leave already wrote src->allocated).
            uc.mem_write(syms['fx_card_port_phase'], struct.pack('<I', 1))
            uc.mem_write(ctx_addr, struct.pack('<QQI', 0x40110000, 0x40120000, 160))
            uc.reg_write(UC_ARM64_REG_SP, stack_top)
            uc.reg_write(UC_ARM64_REG_X30, code_base + 0x9000)
            uc.emu_start(syms['call_ctx_map'], code_base + 0x9000)
            self.assertEqual(uc.reg_read(UC_ARM64_REG_X0), 0)
            alloc_hooked = bytes(uc.mem_read(ctx_addr + 0x14, 4))[0]
            # Without the fix, XOR inverted bit 0 and bit 2 back to 0x00!
            self.assertEqual(alloc_hooked, 0x05)

            # Unhooked concurrent race (phase = 0): src->allocated bit 0 set concurrently -> OR preserves 0x05!
            uc.mem_write(syms['fx_card_port_phase'], struct.pack('<I', 0))
            uc.mem_write(ctx_addr + 0x14, b'\x00' * 20)
            uc.reg_write(UC_ARM64_REG_SP, stack_top)
            uc.reg_write(UC_ARM64_REG_X30, code_base + 0x9000)
            uc.emu_start(syms['call_ctx_map'], code_base + 0x9000)
            alloc_unhooked = bytes(uc.mem_read(ctx_addr + 0x14, 4))[0]
            self.assertEqual(alloc_unhooked, 0x05)

        src_txt = (ROOT / 'src/card_boot_native.c').read_text(encoding='utf-8')
        self.assertIn('daifset,#3', src_txt)
        self.assertIn('if(off>0u)', src_txt)
        self.assertIn('if(rbs)st=rbs;', src_txt)

    def test_h04_inspect_core_and_run_init_array_reject_el0(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "fenestra_module.h"
#include "fenestra_sha256.h"
static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; ++i) p[i] = (uint8_t)(v >> (i * 8));
}
int main(void) {
    uint8_t fw[32]; memset(fw, 0x22, 32);
    /* Valid v2 EL0 package (entry_abi=1) with FX_MODULE_HEADER_FLAG_INIT_ARRAY set. */
    uint8_t pkg[256]; memset(pkg, 0, sizeof(pkg));
    memcpy(pkg, "FENESTRA", 8);
    put32(pkg + 8, 2u);
    put32(pkg + 12, 160u);
    put32(pkg + 16, FX_ABI);
    put32(pkg + 20, FX_ISA_AARCH64);
    memcpy(pkg + 24, fw, 32);
    put32(pkg + 88, sizeof(pkg));
    put32(pkg + 92, 64u);
    put32(pkg + 96, 0u);
    put32(pkg + 100, 1u);
    put32(pkg + 104, 0u);
    put64(pkg + 108, 0u);
    put32(pkg + 116, FX_MODULE_ENTRY_SERVICES);
    put32(pkg + 136, FX_MODULE_HEADER_FLAG_INIT_ARRAY);
    put32(pkg + 152, 0u);
    put32(pkg + 156, 1u);
    /* One RX segment [0..64) at file offset 184. */
    put32(pkg + 160, 0u); put32(pkg + 164, 184u); put32(pkg + 168, 64u);
    put32(pkg + 172, 64u); put32(pkg + 176, FX_READ | FX_EXECUTE); put32(pkg + 180, 4u);
    uint8_t body_sha[32], whole_sha[32];
    fx_sha256(pkg + FX_MODULE_HEADER, sizeof(pkg) - FX_MODULE_HEADER, body_sha);
    memcpy(pkg + 56, body_sha, 32);
    fx_sha256(pkg, sizeof(pkg), whole_sha);

    FxModule m;
    _Alignas(4096) uint8_t img[4096];
    assert(fx_module_inspect(pkg, sizeof(pkg), fw, UINT64_MAX, sizeof(img), &m) == FX_CAPABILITY);
    assert(fx_module_inspect_digest(pkg, sizeof(pkg), fw, UINT64_MAX, sizeof(img), &m, NULL) == FX_CAPABILITY);
    assert(fx_module_prepare(pkg, sizeof(pkg), whole_sha, fw, UINT64_MAX, img, sizeof(img), &m) == FX_CAPABILITY);
    memset(&m, 0, sizeof(m));
    m.entry_abi = FX_MODULE_ENTRY_SERVICES;
    m.prepared = 1u;
    m.init_array_count = 1u;
    assert(fx_module_run_init_array(&m, img) == FX_CAPABILITY);
    return 0;
}
'''
        _run_c(self, ['src/module.c', 'src/sha256.c', 'src/memory.c'], code)

    def test_h02_nvm_mkdir_probe_clear_enoent_and_flushed_any(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_nvm_virtual.h"
static FxNvmVirtualStore g_store;
static uint32_t g_mkdir_rc = 0u;
static int g_probe_fail = 0;
static int32_t g_clear_open_rc = (int32_t)UINT32_C(0x80000010);
static int g_write_fails = 0, g_write_calls = 0;
static int32_t m_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    if (flags == 0u) return g_clear_open_rc;
    if (strstr(p, "FXCHK.0") && g_probe_fail) return (int32_t)UINT32_C(0x80005010);
    return 1;
}
static uint32_t m_read(int32_t fd, void *b, uint32_t n, uint32_t *g) { (void)fd; (void)b; (void)n; *g = 0u; return 1u; }
static uint32_t m_write(int32_t fd, const void *b, uint32_t n, uint32_t *p, void *r) {
    (void)fd; (void)b; (void)r;
    ++g_write_calls;
    if (g_write_fails) { *p = 0u; return 1u; }
    *p = n; return 0u;
}
static uint32_t m_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t m_unlink(const char *p) { (void)p; return 0u; }
static uint32_t m_mkdir(const char *p) { (void)p; return g_mkdir_rc; }
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void m_free(void *p) { free(p); }
static uint64_t m_now(void) { return 1000u; }
int main(void) {
    FxNvmVirtualIO io = { m_alloc, m_free, m_open, m_read, m_write, m_close, m_unlink, m_mkdir, m_now, NULL, 'A', "606D61", {1} };
    FxNvmReplaySpec specs[2] = { {0x11u, 4u, 0}, {0x22u, 4u, 0} };

    /* 1. mkdir fails and probe open fails -> card_healthy == 0 (VOLATILE). */
    g_mkdir_rc = UINT32_C(0x80005010);
    g_probe_fail = 1;
    assert(fx_nvm_virtual_activate(&g_store, &io, specs, 2u) == FX_OK);
    assert(atomic_load(&g_store.card_healthy) == 0u);
    assert(fx_nvm_virtual_status(&g_store, 1, 0) == FX_NVM_STATUS_VOLATILE);

    /* 2. mkdir returns EEXIST-like error, but probe open/close/unlink succeeds -> card_healthy == 1. */
    memset(&g_store, 0, sizeof(g_store));
    g_mkdir_rc = UINT32_C(0x80000002);
    g_probe_fail = 0;
    assert(fx_nvm_virtual_activate(&g_store, &io, specs, 2u) == FX_OK);
    assert(atomic_load(&g_store.card_healthy) == 1u);

    /* 3. flushed_any regression: slot 0 clean + slot 1 failing write stops after pass 1 (not 16 passes). */
    uint8_t d[4] = {1, 2, 3, 4};
    assert(fx_nvm_virtual_write(&g_store, 0x11u, d, 4u) == 1);
    assert(fx_nvm_virtual_poll_flush(&g_store, 1000u, 1) == FX_OK); /* slot 0 clean */
    assert(fx_nvm_virtual_write(&g_store, 0x22u, d, 4u) == 1);
    g_write_fails = 1; g_write_calls = 0;
    assert(fx_nvm_virtual_poll_flush(&g_store, 1000u, 1) == FX_IO);
    assert(g_write_calls == 1);

    /* 4. clear() rejects non-ENOENT open() error instead of faking cleared_state = 1. */
    g_clear_open_rc = (int32_t)UINT32_C(0x80005010);
    assert(fx_nvm_virtual_clear(&g_store, specs, 2u) == FX_IO);
    assert(atomic_load(&g_store.cleared_state) == 0u);
    assert(atomic_load(&g_store.card_healthy) == 0u);

    /* 5. clear() treats PrFILE2 ENOENT (0x80000010) as missing and succeeds. */
    g_clear_open_rc = (int32_t)UINT32_C(0x80000010);
    assert(fx_nvm_virtual_clear(&g_store, specs, 2u) == FX_OK);
    assert(atomic_load(&g_store.cleared_state) == 1u);
    return 0;
}
'''
        _run_c(self, ['src/nvm_virtual.c', 'src/memory.c'], code)

    def test_h05_reorder_error_handling_and_no_double_insert(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "fenestra_native_display.h"
#include "fenestra_hooks.h"
static FxHookRegistry g_hooks;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
FxResult fx_native_vg_create_path(void) { return FX_OK; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *p, uint32_t b, uint32_t w) {
    (void)o; (void)a; (void)p; (void)b; (void)w; return FX_OK;
}
static uint32_t g_remove_rc = 1u, g_insert_rc = 1u;
static uint32_t g_remove_calls = 0u, g_insert_calls = 0u;
static void m_lock(void *p) { (void)p; }
static void m_unlock(void *p) { (void)p; }
static uint32_t m_remove(void *s, void *o) { (void)s; (void)o; ++g_remove_calls; return g_remove_rc; }
static uint32_t m_insert(void *s, void *o) { (void)s; (void)o; ++g_insert_calls; return g_insert_rc; }
const FxNativeDisplayProfile fx_native_display_profile = {
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .gui_object_remove = (uintptr_t)m_remove,
    .gui_object_insert = (uintptr_t)m_insert,
};
static FxNativeDisplay *g_collect_layers[2];
static uint32_t g_collect_count = 0u;
static uint32_t m_collect(void *ctx, FxNativeDisplay **out, uint32_t cap) {
    (void)ctx;
    uint32_t n = g_collect_count < cap ? g_collect_count : cap;
    for (uint32_t i = 0u; i < n; ++i) out[i] = g_collect_layers[i];
    return n;
}
int main(void) {
    FxNativeDisplay d1, d2;
    memset(&d1, 0, sizeof(d1)); memset(&d2, 0, sizeof(d2));
    int surf = 0;
    d1.attached = 1u; d1.global_overlay = 1u; d1.surface = &surf;
    d2.attached = 1u; d2.global_overlay = 1u; d2.surface = &surf;
    g_hooks.scene_layers.global_attach_count = 2u;
    g_hooks.scene_layers.global_surface = &surf;
    g_collect_layers[0] = &d1; g_collect_layers[1] = &d2; g_collect_count = 2u;

    /* remove failure must NOT call insert (no duplicate GUI object). */
    g_remove_rc = 0u; g_insert_rc = 1u; g_remove_calls = g_insert_calls = 0u;
    assert(fx_native_display_sync_global_order(m_collect, NULL, NULL) == FX_IO);
    assert(g_remove_calls == 2u && g_insert_calls == 0u);
    assert(d1.attached == 1u && d2.attached == 1u);

    /* insert failure clears d->attached and decrements global_attach_count. */
    g_remove_rc = 1u; g_insert_rc = 0u; g_remove_calls = g_insert_calls = 0u;
    assert(fx_native_display_sync_global_order(m_collect, NULL, NULL) == FX_IO);
    assert(g_remove_calls == 2u && g_insert_calls == 2u);
    assert(d1.attached == 0u && d2.attached == 0u);
    assert(g_hooks.scene_layers.global_attach_count == 0u);
    assert(g_hooks.scene_layers.global_surface == NULL);
    return 0;
}
'''
        _run_c(self, ['src/native_display.c', 'src/scene.c', 'src/memory.c'], code)
        scene_txt = (ROOT / 'src/native_scene.c').read_text(encoding='utf-8')
        self.assertIn('if(page==FX_SCENE_GLOBAL_PAGE && !was_attached && atomic_load_explicit(&s->display.attached,memory_order_acquire))', scene_txt)
        self.assertIn('static FxResult sync_global_order(', scene_txt)

    def test_m03_safe_format_packed_pool_and_ro_mask(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_safe_format.h"
static int g_step = 0, g_unlinked = 0, g_setattr_calls = 0, g_inject_cjk = 0;
static uint32_t g_setattr_vals[8];
static char g_names[200][64];
static int g_deleted[200];
static int m_enabled(void) { return 1; }
static void *m_alloc(uint32_t n, uint32_t f) {
    (void)f;
    /* M-03: verify SafeFormatWork shrunk dramatically from 232,801 B to <= 65,536 B. */
    assert(n <= 65536u);
    return malloc(n);
}
static void m_free(void *p) { free(p); }
static uint32_t m_dir_open(const char *p, int32_t *fd) {
    if (!strcmp(p, "A:\\FENESTRA")) { *fd = 1; return 0u; }
    if (!strcmp(p, "A:\\DCIM")) { g_step = 0; *fd = 2; return 0u; }
    return FX_SAFE_FORMAT_MISSING;
}
static void write_u16_name(uint8_t raw[0x220], const char *ascii, uint8_t attr) {
    memset(raw, 0, 0x220);
    raw[0x20e] = attr;
    /* Populate long ASCII/Latin-1 LFN (220 code units) + unique ASCII suffix (raw[0]==0). */
    size_t pos = 0u;
    if (g_inject_cjk) {
        raw[14u] = 0x2du; raw[15u] = 0x4eu; /* U+4E2D '中' (> 0xFF -> must fail closed) */
        raw[16u] = 0x00u; raw[17u] = 0x00u;
        return;
    }
    for (int i = 0; i < 219; ++i) {
        uint8_t ch = (i == 0) ? 0xe9u : (uint8_t)('a' + (i % 26)); /* U+00E9 + ASCII */
        raw[14u + pos * 2u] = ch; raw[15u + pos * 2u] = 0u;
        ++pos;
    }
    for (size_t i = 0u; ascii[i]; ++i) {
        raw[14u + pos * 2u] = (uint8_t)ascii[i]; raw[15u + pos * 2u] = 0u;
        ++pos;
    }
}
static uint32_t m_dir_next(int32_t fd, void *entry) {
    if (fd != 2) return FX_SAFE_FORMAT_DIR_END;
    if (g_inject_cjk) {
        if (g_step > 0) return FX_SAFE_FORMAT_DIR_END;
        ++g_step;
        write_u16_name(entry, "", 0x20u);
        return 0u;
    }
    while (g_step < 200) {
        int idx = g_step++;
        if (g_deleted[idx]) continue;
        write_u16_name(entry, g_names[idx], idx == 0 ? 0x27u : 0x20u); /* 0x27 = RO|HIDDEN|SYS|ARCHIVE */
        return 0u;
    }
    return FX_SAFE_FORMAT_DIR_END;
}
static uint32_t m_dir_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t m_unlink(const char *p) {
    for (int i = 0; i < 200; ++i) {
        if (strstr(p, g_names[i])) { g_deleted[i] = 1; ++g_unlinked; return 0u; }
    }
    return FX_SAFE_FORMAT_ERROR;
}
static uint32_t m_rmdir(const char *p) { (void)p; return 0u; }
static uint32_t m_mkdir(const char *p) { (void)p; return 0u; }
static uint32_t m_setattr(const char *p, uint32_t a) {
    (void)p;
    if (g_setattr_calls < 8) g_setattr_vals[g_setattr_calls] = a;
    ++g_setattr_calls;
    return 0u;
}
int main(void) {
    for (int i = 0; i < 200; ++i) {
        g_names[i][0] = (char)('A' + (i / 100));
        g_names[i][1] = (char)('0' + ((i / 10) % 10));
        g_names[i][2] = (char)('0' + (i % 10));
        g_names[i][3] = '\0';
    }
    static const char *const dirs[] = { "A:\\DCIM" };
    FxSafeFormatIO io = { m_enabled, m_alloc, m_free, m_dir_open, m_dir_next, m_dir_close,
                          m_unlink, m_rmdir, m_mkdir, m_setattr, dirs, 1u, 'A' };
    /* Narrow PrFILE2 contract: >0xFF (U+4E2D) fails closed with 0 unlinks. */
    uint32_t st = 0u;
    g_inject_cjk = 1; g_step = 0; g_unlinked = 0;
    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == FX_SAFE_FORMAT_ERROR);
    assert(g_unlinked == 0);
    /* 200 * 223 B = 44.6 KiB > 32 KiB name_pool: spans multiple packed batches cleanly! */
    g_inject_cjk = 0; g_step = 0; g_unlinked = 0; st = 1u;
    assert(fx_safe_format_handle(&io, "A:", &st) == 1 && st == 0u);
    assert(g_unlinked == 200);
    /* Clears ONLY read-only bit 0x01, preserving HIDDEN|SYSTEM|ARCHIVE (0x26). */
    assert(g_setattr_calls == 1 && g_setattr_vals[0] == 0x26u);
    return 0;
}
'''
        _run_c(self, ['src/card_safe_format.c', 'src/memory.c'], code)

    def test_m01_observation_rejects_oversize_and_overflow_segments(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
static uint64_t m_clk(void *c) { (void)c; return 1000u; }
static int m_rd(void *c, uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) { (void)c;(void)a;(void)n;(void)o;(void)p; return 0; }
int main(void) {
    FxObservation *obs = calloc(1u, sizeof(*obs));
    assert(obs);
    FxObservationSegment big = { .address = 0x1000u, .bytes = FX_OBS_BYTES }; /* +128+48 > FX_OBS_BYTES */
    FxObservationIO io = {
        .clock = m_clk, .read = m_rd, .frequency = 1000000u, .boot = 1u, .activation = 1u,
        .segments = &big, .segment_count = 1u, .io_flags = FX_OBS_IO_PARAMETERIZED,
    };
    uint8_t req[44]; memset(req, 0, sizeof(req));
    fx_ptp_put32(req, FX_OBS_ARM);
    req[4] = 1u; /* non-zero nonce */
    fx_ptp_put32(req + 20, 1u);   /* template = 1 */
    fx_ptp_put32(req + 24, 100u); /* period_ms */
    fx_ptp_put32(req + 28, 1000u);/* duration_ms */
    fx_ptp_put32(req + 32, 1u);   /* max_records */
    uint8_t out[256]; uint32_t n = sizeof(out);
    assert(fx_observation_request(obs, &io, req, sizeof(req), out, &n) == FX_PTP_ARGUMENT);
    big.bytes = UINT32_MAX - 10u; /* uint32 overflow guard */
    n = sizeof(out);
    assert(fx_observation_request(obs, &io, req, sizeof(req), out, &n) == FX_PTP_ARGUMENT);
    free(obs);
    return 0;
}
'''
        _run_c(self, ['src/observation.c', 'src/ptp.c', 'src/sha256.c', 'src/memory.c'], code)

    def test_m09a_inspect_nor_cpu_fail_closed_and_veneer_decode(self) -> None:
        txt = (ROOT / 'host/inspect_nor_cpu.py').read_text(encoding='utf-8')
        self.assertIn('exceeded 0x800 byte CFG scan limit', txt)
        self.assertIn('exceeded 8192 instructions', txt)
        self.assertIn('_decode_veneer', txt)
        fw_env = os.environ.get('FENESTRA_TEST_Z63_FW')
        if fw_env and Path(fw_env).is_file():
            _, data = load('z63-c201', Path(fw_env))
            rep = inc.verify_nor_cpu('z63-c201', data)
            self.assertEqual(rep['ram_range'], [0xa00000000, 0xa40000000])

    def test_h10_and_nvm_latch_source_contracts(self) -> None:
        zr_menu = (ROOT / 'src/platform/zr_c110/menu.c').read_text(encoding='utf-8')
        common_state = (ROOT / 'src/platform/common/port_state.c').read_text(encoding='utf-8')
        common_menu = (ROOT / 'src/platform/common/port_menu_ui.c').read_text(encoding='utf-8')
        common_loader = (ROOT / 'src/platform/common/port_loader.c').read_text(encoding='utf-8')
        zr_startup = (ROOT / 'src/platform/zr_c110/startup.c').read_text(encoding='utf-8')
        # H-10: EVT_SHUTDOWN_CANCEL must not call refresh_startup(s) or inspect_requested hack on Sysc thread.
        cancel_idx = zr_menu.index('if(event==FX_PORT_EVT_SHUTDOWN_CANCEL)')
        cancel_blk = zr_menu[cancel_idx:cancel_idx + 300]
        self.assertNotIn('refresh_startup(', cancel_blk)
        self.assertNotIn('inspect_requested', cancel_blk)
        self.assertIn('ep_changed', zr_startup)
        # No duplicate dmb ish.
        self.assertNotIn('__asm__ volatile("dmb ish":::"memory");\n    __asm__ volatile("dmb ish":::"memory");', zr_menu)
        # NVM latch must fail closed on ANY non-OK return (never ignore FX_BUSY).
        self.assertIn('if(rc!=FX_OK) {\n                atomic_store_explicit(&s->nvm_guard_latched,0u,memory_order_release);\n                return rc;\n            }', zr_menu)
        self.assertIn('if (rc != FX_OK) {\n                atomic_store_explicit(&s->nvm_guard_latched, 0u, memory_order_release);\n                return rc;\n            }', common_state)
        for txt in (zr_menu, common_menu):
            self.assertIn('if (!offsets || !pool)', txt.replace('if(!offsets || !pool)', 'if (!offsets || !pool)'))
        # Shared startup_stop retries FX_BUSY instead of ignoring return value.
        self.assertIn('nvm_rc = fx_card_port_nvm_poll(0u, 1);', common_loader)
        # ZR worker avoids re-entering s->stop() once stopped.
        self.assertIn('if(!modules_stopped)', zr_startup)
        # H-09: unified FxNorRetired deferred drain wired.
        nor_txt = (ROOT / 'src/nor_redirect.c').read_text(encoding='utf-8')
        self.assertIn('retire_drain_if_quiesced(', nor_txt)
        self.assertIn('retire_push(', nor_txt)


if __name__ == '__main__':
    unittest.main()
