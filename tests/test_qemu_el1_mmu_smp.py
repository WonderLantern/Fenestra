"""Tier 3 bare-metal AArch64 EL1 SMP QEMU testbench (-M virt -cpu cortex-a53 -smp 4).

Links real unmodified src/native_mmu_engine.c and src/memory.c directly into a minimal
EL1 kernel with live 39-bit TTBR0_EL1 page tables, sets VBAR_EL1 on all 4 cores, boots
Cores 1..3 FIRST so they hold hot TLB/I-cache entries for target_fn() == 11 and
g_remap_slot == 0x11223344, THEN Core 0 executes fx_native_mmu_patch_ddr_in_place()
(Fallback RW/XN scratch VA at 0x70000000) and live remap to page_b (0x55667788) before
releasing already-running Cores 1..3 to verify cross-core coherence with NO self-flush.
Positive control mutates src/native_mmu_engine.c directly (dropping mmu_tlbi_all body)
and verifies a real EL1 Data Abort (ESR EC=0x25, FAR=0x70000000) is missed on LDR 0x70000000
('scratch_stale_tlb'). Note: Core 0 uses its own inline tlbi vmalle1is for the g_remap_slot
test remap; no separate mmu_ic_all mutant is run under QEMU TCG.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from _native_runner import default_tmp_root, run_cmd, to_runner_path, tool_available

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()


def _to_wsl(p: Path) -> str:
    return to_runner_path(p)


def _find_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _qemu_ready() -> bool:
    return tool_available('qemu-system-aarch64')


START_S = r"""
.section .text.boot, "ax"
.global _start
.global secondary_entry
.global target_code_page
.global target_fn
.global psci_cpu_on
.global el1_vectors

_start:
    mrs x0, mpidr_el1
    and x0, x0, #0xff
    cbnz x0, 2f
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =__bss_start
    ldr x2, =__bss_end
1:  cmp x1, x2
    b.hs 3f
    str xzr, [x1], #8
    b 1b
3:  ldr x1, =stack0_top
    mov sp, x1
    bl kernel_main
2:  wfi
    b 2b

secondary_entry:
    /* x0 = core index (1..3), passed via PSCI context_id. */
    mov x19, x0
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    lsl x1, x19, #14
    ldr x2, =secondary_stacks
    add x1, x2, x1
    add x1, x1, #0x4000
    mov sp, x1
    mov x0, x19
    bl secondary_main
4:  wfi
    b 4b

psci_cpu_on:
    hvc #0
    ret

.balign 2048
el1_vectors:
.macro vec_entry id
.balign 128
    sub sp, sp, #176
    stp x0, x1, [sp, #0]
    stp x2, x3, [sp, #16]
    stp x4, x5, [sp, #32]
    stp x6, x7, [sp, #48]
    stp x8, x9, [sp, #64]
    stp x10, x11, [sp, #80]
    stp x12, x13, [sp, #96]
    stp x14, x15, [sp, #112]
    stp x16, x17, [sp, #128]
    stp x18, x29, [sp, #144]
    str x30, [sp, #160]
    mov x0, #\id
    mrs x1, esr_el1
    mrs x2, elr_el1
    mrs x3, far_el1
    bl el1_exception_handler
    ldr x30, [sp, #160]
    ldp x18, x29, [sp, #144]
    ldp x16, x17, [sp, #128]
    ldp x14, x15, [sp, #112]
    ldp x12, x13, [sp, #96]
    ldp x10, x11, [sp, #80]
    ldp x8, x9, [sp, #64]
    ldp x6, x7, [sp, #48]
    ldp x4, x5, [sp, #32]
    ldp x2, x3, [sp, #16]
    ldp x0, x1, [sp, #0]
    add sp, sp, #176
    eret
.endm
    vec_entry 0
    vec_entry 1
    vec_entry 2
    vec_entry 3
    vec_entry 4
    vec_entry 5
    vec_entry 6
    vec_entry 7
    vec_entry 8
    vec_entry 9
    vec_entry 10
    vec_entry 11
    vec_entry 12
    vec_entry 13
    vec_entry 14
    vec_entry 15

/* Aligned 4 KiB executable page in its OWN 2 MiB L2 block (0x40400000) so BBM
 * split never unmaps the executing code page, stacks, or VBAR_EL1 vectors. */
.section .custom_target_page, "ax"
.balign 4096
target_code_page:
target_fn:
    mov w0, #11
    ret
.balign 4096
"""

KERNEL_C = r"""
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <stdatomic.h>
#include <stdint.h>

extern void secondary_entry(uint64_t core_id);
extern int64_t psci_cpu_on(uint64_t fn, uint64_t cpu, uint64_t entry, uint64_t ctx);
extern uint8_t target_code_page[];
extern uint32_t target_fn(void);

uint8_t stack0[16384] __attribute__((aligned(16)));
uint8_t *const stack0_top = stack0 + sizeof(stack0);
uint8_t secondary_stacks[4][16384] __attribute__((aligned(16)));

static uint64_t g_l1[512] __attribute__((aligned(4096)));
static uint64_t g_l2[512] __attribute__((aligned(4096)));
static uint8_t g_page_a[4096] __attribute__((aligned(4096)));
static uint8_t g_page_b[4096] __attribute__((aligned(4096)));
static uint8_t g_remap_slot[4096] __attribute__((section(".custom_remap_page"), aligned(4096)));

static uint8_t g_pool_mem[64 * 4096] __attribute__((aligned(4096)));
static uint32_t g_pool_bump = 0u;
static FxNativeL3Pool g_pool;
static FxNativeMmuContext g_mmu;

static _Atomic uint32_t g_sec_ready[4];
static _Atomic uint32_t g_sec_done[4];
static _Atomic uint32_t g_sec_old_fn[4];
static _Atomic uint32_t g_sec_old_remap[4];
static _Atomic uint32_t g_sec_new_fn[4];
static _Atomic uint32_t g_sec_new_remap[4];
static _Atomic uint32_t g_phase = 0u;
static volatile uint64_t g_tcr_val;
static volatile uint64_t g_ttbr_val;
static volatile uint32_t g_expect_fault = 0u;
static volatile uint32_t g_saw_fault = 0u;

static void uart_puts(const char *s) {
    volatile uint32_t *uart = (volatile uint32_t *)(uintptr_t)0x09000000u;
    while (*s) *uart = (uint32_t)(uint8_t)*s++;
}
static void uart_hex(uint64_t v) {
    static const char d[] = "0123456789abcdef";
    char buf[19] = "0x";
    for (int i = 0; i < 16; ++i) buf[2 + i] = d[(v >> (60 - i * 4)) & 15u];
    buf[18] = '\0';
    uart_puts(buf);
}
static void semi_exit(uint64_t code) {
    uint64_t args[2] = { 0x20026u, code };
    register uint64_t x0 __asm__("x0") = 0x20u;
    register uint64_t x1 __asm__("x1") = (uint64_t)(uintptr_t)args;
    __asm__ volatile("hlt #0xf000" :: "r"(x0), "r"(x1) : "memory");
    for (;;) __asm__ volatile("wfi");
}
static void fail(const char *msg, uint64_t code) {
    uart_puts("FAIL: "); uart_puts(msg); uart_puts(" "); uart_hex(code); uart_puts("\n");
    semi_exit(code ? code : 1u);
}
void el1_exception_handler(uint64_t vec, uint64_t esr, uint64_t elr, uint64_t far) {
    if (g_expect_fault && (esr >> 26u) == 0x25u && far == UINT64_C(0x70000000)) {
        g_saw_fault = 1u;
        g_expect_fault = 0u;
        __asm__ volatile("msr elr_el1, %0" :: "r"(elr + 4u) : "memory");
        return;
    }
    uart_puts("EXC vec="); uart_hex(vec);
    uart_puts(" esr="); uart_hex(esr);
    uart_puts(" elr="); uart_hex(elr);
    uart_puts(" far="); uart_hex(far);
    uart_puts("\n");
    semi_exit(99u);
}

static void *bump_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t aligned = (g_pool_bump + 4095u) & ~4095u;
    uint32_t need = (bytes + 4095u) & ~4095u;
    if (aligned + need > sizeof(g_pool_mem)) return NULL;
    g_pool_bump = aligned + need;
    return &g_pool_mem[aligned];
}
static void bump_free(void *p) { (void)p; }
static FxResult id_pa(void *ctx, uintptr_t va, uint64_t *pa) {
    (void)ctx; *pa = (uint64_t)va; return FX_OK;
}
static uint64_t id_va(void *ctx, uint64_t pa) { (void)ctx; return pa; }

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}

static void enable_mmu_here(uint64_t ttbr, uint64_t tcr) {
    uint64_t mair = UINT64_C(0x00000000000004ff);
    __asm__ volatile(
        "msr mair_el1, %0\n"
        "msr tcr_el1, %1\n"
        "msr ttbr0_el1, %2\n"
        "isb\n"
        "tlbi vmalle1is\n"
        "dsb sy\n"
        "isb\n"
        "mrs x9, sctlr_el1\n"
        "orr x9, x9, #(1 << 0)\n"
        "orr x9, x9, #(1 << 2)\n"
        "orr x9, x9, #(1 << 12)\n"
        "msr sctlr_el1, x9\n"
        "isb\n"
        :: "r"(mair), "r"(tcr), "r"(ttbr) : "x9", "memory");
}

void secondary_main(uint64_t core_id) {
    enable_mmu_here(g_ttbr_val, g_tcr_val);
    /* Warm live I-cache and D-TLB BEFORE Core 0 patches RO+X code or remaps page_a -> page_b! */
    atomic_store_explicit(&g_sec_old_fn[core_id], target_fn(), memory_order_release);
    atomic_store_explicit(&g_sec_old_remap[core_id], *(volatile uint32_t *)(uintptr_t)g_remap_slot, memory_order_release);
    atomic_store_explicit(&g_sec_ready[core_id], 1u, memory_order_release);
    while (atomic_load_explicit(&g_phase, memory_order_acquire) < 1u) {
        __asm__ volatile("yield");
    }
    /* Do NOT issue any local TLBI/IC flush on secondary cores: rely strictly on Core 0's broadcasts! */
    atomic_store_explicit(&g_sec_new_fn[core_id], target_fn(), memory_order_release);
    atomic_store_explicit(&g_sec_new_remap[core_id], *(volatile uint32_t *)(uintptr_t)g_remap_slot, memory_order_release);
    atomic_store_explicit(&g_sec_done[core_id], 1u, memory_order_release);
}

static void setup_page_tables(void) {
    uint64_t dev_attr = (UINT64_C(1) << 2u) | (UINT64_C(1) << 10u) | (UINT64_C(3) << 53u);
    uint64_t norm_attr = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u);
    g_l1[0] = dev_attr | UINT64_C(1);
    g_l1[1] = ((uint64_t)(uintptr_t)g_l2) | UINT64_C(3);
    for (uint32_t i = 0u; i < 512u; ++i) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
        if (pa == UINT64_C(0x70000000)) {
            g_l2[i] = 0u;
            continue;
        }
        g_l2[i] = norm_attr | pa | UINT64_C(1);
    }
    *(volatile uint32_t *)(uintptr_t)g_page_a = UINT32_C(0x11223344);
    *(volatile uint32_t *)(uintptr_t)g_page_b = UINT32_C(0x55667788);
    *(volatile uint32_t *)(uintptr_t)g_remap_slot = UINT32_C(0xdeadbeef);
}

void kernel_main(void) {
    setup_page_tables();
    uint64_t tcr = UINT64_C(25) | (UINT64_C(1) << 8u) | (UINT64_C(1) << 10u) |
                   (UINT64_C(3) << 12u) | (UINT64_C(1) << 23u) | (UINT64_C(2) << 32u);
    g_tcr_val = tcr;
    g_ttbr_val = (uint64_t)(uintptr_t)g_l1;
    __asm__ volatile("dsb sy" ::: "memory");
    enable_mmu_here(g_ttbr_val, tcr);

    uart_puts("QEMU_EL1_START\n");
    FxNativeMmuGeometry geo;
    if (fx_native_mmu_geometry(&geo) != FX_OK) fail("geometry", 2u);
    if (geo.va_bits != 39u || geo.start_level != 1u || geo.wbwa_mair_idx != 0u) fail("geo_vals", geo.va_bits);

    fx_native_l3_pool_init(&g_pool, 64u);
    if (fx_native_l3_pool_ensure(&g_pool, 16u, bump_alloc, bump_free, id_pa, NULL) != FX_OK)
        fail("pool_ensure", 3u);
    g_mmu.root = (uintptr_t)g_l1;
    g_mmu.physical_root = (uint64_t)(uintptr_t)g_l1;

    /* 1. Split isolated target_code_page & g_remap_slot BEFORE booting peer cores
     *    (honoring ARMv8 BBM precondition: no live peer touches sibling pages in split block). */
    uint64_t code_va = (uint64_t)(uintptr_t)target_code_page;
    uint64_t *code_pte = NULL;
    if (fx_native_mmu_ensure_l3_locked(&g_mmu, &g_pool, &geo, (uint64_t)(uintptr_t)g_l1, code_va,
                                       0, id_va, NULL, NULL, &code_pte) != FX_OK || !code_pte)
        fail("split_code", 4u);
    uint64_t ro_pte = (*code_pte & ~UINT64_C(0xc0)) | (UINT64_C(2) << 6u);
    fx_native_mmu_write_pte_locked(code_pte, ro_pte);

    uint64_t remap_va = (uint64_t)(uintptr_t)g_remap_slot;
    uint64_t *remap_pte = NULL;
    if (fx_native_mmu_ensure_l3_locked(&g_mmu, &g_pool, &geo, (uint64_t)(uintptr_t)g_l1, remap_va,
                                       0, id_va, NULL, NULL, &remap_pte) != FX_OK || !remap_pte)
        fail("split_remap", 7u);
    uint64_t attrs = *remap_pte & ~(FX_MMU_PA_MASK | UINT64_C(3));
    fx_native_mmu_write_pte_locked(remap_pte, attrs | ((uint64_t)(uintptr_t)g_page_a & FX_MMU_PA_MASK) | 3u);
    __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");

    uint64_t par_r = fx_translation_probe(code_va, FX_TRANSLATE_EL1_READ);
    uint64_t par_w = fx_translation_probe(code_va, FX_TRANSLATE_EL1_WRITE);
    if (par_r & 1u) fail("code_ro_read_fault", par_r);
    if (!(par_w & 1u)) fail("code_ro_write_allowed", par_w);
    if (target_fn() != 11u) fail("init_fn", target_fn());
    if (*(volatile uint32_t *)(uintptr_t)g_remap_slot != UINT32_C(0x11223344)) fail("remap_a", 8u);

    /* 2. Boot Cores 1..3 FIRST and wait until all 3 hold hot TLB/I-cache entries! */
    __asm__ volatile("dc cvac, %0; dc cvac, %1; dsb sy" :: "r"(&g_tcr_val), "r"(&g_ttbr_val) : "memory");
    for (uint64_t cpu = 1u; cpu <= 3u; ++cpu) {
        int64_t rc = psci_cpu_on(UINT64_C(0xc4000003), cpu, (uint64_t)(uintptr_t)secondary_entry, cpu);
        if (rc != 0) fail("psci_cpu_on", (uint64_t)rc);
    }
    for (uint32_t cpu = 1u; cpu <= 3u; ++cpu) {
        for (uint32_t w = 0u; w < 5000000u && !atomic_load_explicit(&g_sec_ready[cpu], memory_order_acquire); ++w)
            __asm__ volatile("yield");
        if (!atomic_load(&g_sec_ready[cpu])) fail("sec_ready_timeout", cpu);
        if (atomic_load(&g_sec_old_fn[cpu]) != 11u) fail("sec_old_fn", atomic_load(&g_sec_old_fn[cpu]));
        if (atomic_load(&g_sec_old_remap[cpu]) != UINT32_C(0x11223344))
            fail("sec_old_remap", atomic_load(&g_sec_old_remap[cpu]));
    }

    /* 3. With Cores 1..3 LIVE and warmed, patch RO+X target_fn via REAL Fallback path 2
     *    (temporary RW/XN scratch VA 0x70000000) and remap g_remap_slot to page_b! */
    const uint32_t patched_insns[2] = { UINT32_C(0x52800540), UINT32_C(0xd65f03c0) }; /* mov w0,#42; ret */
    if (fx_native_mmu_patch_ddr_in_place(&g_mmu, &g_pool, &geo, code_va, code_va,
                                         patched_insns, sizeof(patched_insns),
                                         NULL, NULL, NULL) != FX_OK)
        fail("patch_ddr", 5u);
    /* Actual LDR hits QEMU softmmu TLB (unlike AT S1E1R which walks tables directly):
     * MUST take EL1 Data Abort (ESR EC=0x25) once scratch VA 0x70000000 is unmapped + TLBI'd! */
    g_saw_fault = 0u;
    g_expect_fault = 1u;
    __asm__ volatile(
        "mov x9, %0\n"
        "ldr w10, [x9]\n"
        :: "r"(UINT64_C(0x70000000)) : "x9", "x10", "memory");
    g_expect_fault = 0u;
    if (!g_saw_fault) fail("scratch_stale_tlb", 6u);
    if (target_fn() != 42u) fail("patched_fn_c0", target_fn());

    fx_native_mmu_write_pte_locked(remap_pte, attrs | ((uint64_t)(uintptr_t)g_page_b & FX_MMU_PA_MASK) | 3u);
    __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
    if (*(volatile uint32_t *)(uintptr_t)g_remap_slot != UINT32_C(0x55667788))
        fail("remap_b_c0", *(volatile uint32_t *)(uintptr_t)g_remap_slot);

    /* 4. Release already-running Cores 1..3 (NO local TLBI/IC flush on secondaries!). */
    atomic_store_explicit(&g_phase, 1u, memory_order_release);
    for (uint32_t cpu = 1u; cpu <= 3u; ++cpu) {
        for (uint32_t w = 0u; w < 5000000u && !atomic_load_explicit(&g_sec_done[cpu], memory_order_acquire); ++w)
            __asm__ volatile("yield");
        if (!atomic_load(&g_sec_done[cpu])) fail("sec_done_timeout", cpu);
        if (atomic_load(&g_sec_new_fn[cpu]) != 42u) fail("sec_new_fn", atomic_load(&g_sec_new_fn[cpu]));
        if (atomic_load(&g_sec_new_remap[cpu]) != UINT32_C(0x55667788))
            fail("sec_new_remap", atomic_load(&g_sec_new_remap[cpu]));
    }
    uart_puts("QEMU_EL1_SMP_OK\n");
    semi_exit(0u);
}
"""


def _build_and_run_qemu(mmu_engine_override: Path | None = None) -> subprocess.CompletedProcess[str]:
    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    assert clang and lld
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fenestra-t3-qemu-', dir=TMP_ROOT) as tmp:
        folder = Path(tmp)
        start_s = folder / 'start.S'
        kernel_c = folder / 'kernel.c'
        start_s.write_text(START_S, encoding='ascii', newline='\n')
        kernel_c.write_text(KERNEL_C, encoding='ascii', newline='\n')
        ld_script = folder / 'link.ld'
        ld_script.write_text(
            'ENTRY(_start)\n'
            'SECTIONS {\n'
            '  . = 0x40080000;\n'
            '  .text : { *(.text.boot) *(.text*) }\n'
            '  .rodata : { *(.rodata*) }\n'
            '  .data : { *(.data*) }\n'
            '  .bss (NOLOAD) : { . = ALIGN(16); __bss_start = .; *(.bss*) *(COMMON) . = ALIGN(16); __bss_end = .; }\n'
            '  . = 0x40400000;\n'
            '  .target_page : { *(.custom_target_page) }\n'
            '  . = 0x40600000;\n'
            '  .remap_page (NOLOAD) : { *(.custom_remap_page) }\n'
            '}\n',
            encoding='ascii', newline='\n',
        )
        mmu_src = mmu_engine_override if mmu_engine_override else (ROOT / 'src/native_mmu_engine.c')
        objs = []
        for idx, src in enumerate((start_s, kernel_c, mmu_src, ROOT / 'src/mmu_geometry.c', ROOT / 'src/memory.c')):
            obj = folder / f'o{idx}.o'
            flags = [clang, '--target=aarch64-none-elf', '-mstrict-align', '-ffreestanding',
                     '-fno-builtin', '-mgeneral-regs-only', '-fno-stack-protector',
                     '-fno-asynchronous-unwind-tables', '-O2', '-g',
                     '-DFX_FREESTANDING=1',
                     '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src')]
            if src.suffix == '.c':
                flags += ['-std=c11', '-Wall', '-Wextra', '-Werror']
            flags += ['-c', str(src), '-o', str(obj)]
            subprocess.run(flags, cwd=ROOT, check=True, timeout=60)
            objs.append(str(obj))
        elf = folder / 'kernel.elf'
        subprocess.run([lld, '-m', 'aarch64elf', '-T', str(ld_script), *objs, '-o', str(elf)],
                       cwd=ROOT, check=True, timeout=60)
        return run_cmd(
            ['timeout', '10',
             'qemu-system-aarch64', '-M', 'virt', '-cpu', 'cortex-a53', '-smp', '4',
             '-m', '1024', '-nic', 'none', '-nographic', '-semihosting',
             '-kernel', _to_wsl(elf)],
            capture_output=True, text=True, timeout=45,
        )


class QemuEl1MmuSmpTests(unittest.TestCase):
    def test_qemu_el1_mmu_bbm_patch_smp_and_prod_tlbi_mutant(self) -> None:
        if not (_find_tool('clang') and _find_tool('ld.lld') and _qemu_ready()):
            if (
                os.environ.get('FENESTRA_STRICT_TESTS') == '1'
                or os.environ.get('FENESTRA_REQUIRE_QEMU') == '1'
            ):
                self.fail('AArch64 clang/lld and qemu-system-aarch64 required')
            self.skipTest('AArch64 clang/lld or WSL qemu-system-aarch64 unavailable')
        res = _build_and_run_qemu()
        self.assertEqual(res.returncode, 0, f'QEMU EL1 SMP failed:\n{res.stdout}\n{res.stderr}')
        self.assertIn('QEMU_EL1_SMP_OK', res.stdout)

        # Positive control directly on production src/native_mmu_engine.c:
        # omit mmu_flush_tlb(invalidate) on scratch VA unmap -> AT S1E1R must catch stale TLB
        # OR remove mmu_tlbi_all() body so stale TLB persists.
        src = (ROOT / 'src/native_mmu_engine.c').read_text(encoding='utf-8')
        old_tlbi = 'static inline void mmu_tlbi_all(void) { __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory"); }'
        self.assertIn(old_tlbi, src)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fenestra-t3-mut-', dir=TMP_ROOT) as tmp:
            mut = Path(tmp) / 'native_mmu_engine.c'
            mut.write_text(src.replace(old_tlbi, 'static inline void mmu_tlbi_all(void) { __asm__ volatile("dsb sy; isb" ::: "memory"); }', 1),
                           encoding='utf-8', newline='\n')
            mr = _build_and_run_qemu(mmu_engine_override=mut)
            self.assertNotEqual(mr.returncode, 0, f'Production no-TLBI mutant unexpectedly passed!\n{mr.stdout}')
            self.assertIn('scratch_stale_tlb', mr.stdout)


if __name__ == '__main__':
    unittest.main()
