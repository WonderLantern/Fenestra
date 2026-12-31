"""Wave-6 Core performance, memory, pool reclamation, and 4-tier lifecycle regression tests."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class Wave6CorePerfLifecycleTests(unittest.TestCase):
    def test_01_slice61_nvm_dir_prescan_and_single_gen_textbank(self) -> None:
        """Slice 6.1: NVM dir pre-scan eliminates FXCHK.0 writes & blind opens; TextBank 0 reallocs at N=31."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#include "fenestra_nvm_virtual.h"
#include "fenestra_native_font.h"
#include "internal/nvm_virtual_codec.h"
#include "port_state.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char name[64];
    uint8_t data[256];
    uint32_t bytes;
    int exists;
} MockFile;

static MockFile g_files[8];
static uint32_t g_file_count = 0u;
static uint32_t g_open_calls = 0u;
static uint32_t g_write_open_calls = 0u;
static uint32_t g_unlink_calls = 0u;
static uint32_t g_dir_open_calls = 0u;
static uint32_t g_dir_idx = 0u;
static uint32_t g_mkdir_d2_rc = UINT32_C(0x80000011);
static uint32_t g_dir_open_rc = 0u;

static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void m_free(void *p) { free(p); }
static uint64_t m_now(void) { return 1000u; }
static uint32_t m_mkdir(const char *p) {
    if (strlen(p) > strlen("A:\\FENESTRA\\NVM")) return g_mkdir_d2_rc;
    return 0u;
}
static int32_t m_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    ++g_open_calls;
    if (flags != 0u) ++g_write_open_calls;
    const char *base = strrchr(path, '\\');
    base = base ? base + 1 : path;
    for (uint32_t i = 0u; i < g_file_count; ++i) {
        if (g_files[i].exists && strcmp(g_files[i].name, base) == 0) return (int32_t)i;
    }
    return (int32_t)UINT32_C(0x80000010);
}
static uint32_t g_pos[8];
static uint32_t m_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    if (fd < 0 || (uint32_t)fd >= g_file_count) { *got = 0u; return 1u; }
    MockFile *f = &g_files[fd];
    uint32_t rem = g_pos[fd] < f->bytes ? f->bytes - g_pos[fd] : 0u;
    uint32_t take = rem < n ? rem : n;
    if (take) memcpy(buf, f->data + g_pos[fd], take);
    g_pos[fd] += take;
    *got = take;
    return 0u;
}
static uint32_t m_write(int32_t fd, const void *b, uint32_t n, uint32_t *p, void *r) {
    (void)fd;(void)b;(void)r; *p = n; return 0u;
}
static uint32_t m_close(int32_t fd) {
    if (fd >= 0 && (uint32_t)fd < 8u) g_pos[fd] = 0u;
    return 0u;
}
static uint32_t m_unlink(const char *p) { (void)p; ++g_unlink_calls; return 0u; }
static uint32_t m_dir_open(const char *p, int32_t *fd) {
    (void)p; ++g_dir_open_calls; g_dir_idx = 0u;
    if (g_dir_open_rc != 0u) { *fd = -1; return g_dir_open_rc; }
    *fd = 7; return 0u;
}
static uint32_t m_dir_next(int32_t fd, char out[64]) {
    (void)fd;
    while (g_dir_idx < g_file_count) {
        MockFile *f = &g_files[g_dir_idx++];
        if (f->exists) {
            strncpy(out, f->name, 63u);
            out[63] = '\0';
            return 0u;
        }
    }
    return 1u;
}
static uint32_t m_dir_close(int32_t fd) { (void)fd; return 0u; }

static void *tb_alloc(void *ctx, uint32_t n) { (void)ctx; return calloc(1u, n ? n : 1u); }
static void tb_free(void *ctx, void *p) { (void)ctx; free(p); }

int main(void) {
    uint8_t sha[32];
    memset(sha, 0x5Au, sizeof(sha));
    FxNvmReplaySpec specs[32];
    uint8_t ram_bufs[32][16];
    memset(ram_bufs, 0, sizeof(ram_bufs));
    for (uint32_t i = 0u; i < 32u; ++i) {
        specs[i] = (FxNvmReplaySpec){ .block_id = i + 1u, .bytes = 16u, .ram_addr = (uintptr_t)ram_bufs[i] };
    }
    /* Populate ONLY 2 valid slot files out of 64 possible (block 0x0B slot 0, block 0x1F slot 1). */
    uint8_t p1[16] = "BLOCK_0B_DATA!!", p2[16] = "BLOCK_1F_DATA!!";
    FxNvmRecordHeader h1, h2;
    fxi_nvm_encode_header(&h1, 0x0Bu, 5u, 0u, sha, p1, 16u);
    fxi_nvm_encode_header(&h2, 0x1Fu, 9u, 0u, sha, p2, 16u);
    g_file_count = 3u;
    strcpy(g_files[0].name, "B_0B.0");
    memcpy(g_files[0].data, &h1, sizeof(h1)); memcpy(g_files[0].data + sizeof(h1), p1, 16u);
    g_files[0].bytes = (uint32_t)sizeof(h1) + 16u; g_files[0].exists = 1;
    strcpy(g_files[1].name, "B_1F.1");
    memcpy(g_files[1].data, &h2, sizeof(h2)); memcpy(g_files[1].data + sizeof(h2), p2, 16u);
    g_files[1].bytes = (uint32_t)sizeof(h2) + 16u; g_files[1].exists = 1;
    strcpy(g_files[2].name, "README.TXT"); /* unrelated file ignored */
    g_files[2].bytes = 4u; g_files[2].exists = 1;

    FxNvmVirtualIO io = {
        .allocate = m_alloc, .release = m_free, .open = m_open, .read = m_read,
        .write = m_write, .close = m_close, .unlink = m_unlink, .mkdir = m_mkdir,
        .now_ms = m_now, .ram_writable = NULL, .drive = 'A', .tag6 = "606D61",
    };
    FxNvmVirtualDirScan dir = {
        .dir_open = m_dir_open, .dir_next = m_dir_next, .dir_close = m_dir_close,
    };
    memcpy(io.target_sha256, sha, 32u);

    /* Case A: Existing directory (mkdir EEXIST) -> 0 FXCHK.0 writes, 1 dir scan, EXACTLY 2 file opens (0 misses!). */
    FxNvmVirtualStore st;
    memset(&st, 0, sizeof(st));
    assert(fx_nvm_virtual_activate_scanned(&st, &io, &dir, specs, 32u) == FX_OK);
    assert(fx_nvm_virtual_status(&st, 1, 0) == FX_NVM_STATUS_VIRTUAL);
    assert(g_write_open_calls == 0u);
    assert(g_unlink_calls == 0u);
    assert(g_dir_open_calls == 1u);
    assert(g_open_calls == 2u);
    assert(memcmp(ram_bufs[0x0Bu - 1u], p1, 16u) == 0);
    assert(memcmp(ram_bufs[0x1Fu - 1u], p2, 16u) == 0);
    for (uint32_t i = 0u; i < st.slot_count; ++i) free(st.slots[i].data);

    /* Case B: Missing directory (dir_open ENOENT -> mkdir returns 0) -> 0 file opens, 0 writes! */
    g_open_calls = g_write_open_calls = g_unlink_calls = g_dir_open_calls = 0u;
    g_dir_open_rc = UINT32_C(0x80000010);
    g_mkdir_d2_rc = 0u;
    memset(&st, 0, sizeof(st));
    assert(fx_nvm_virtual_activate_scanned(&st, &io, &dir, specs, 32u) == FX_OK);
    assert(fx_nvm_virtual_status(&st, 1, 0) == FX_NVM_STATUS_VIRTUAL);
    assert(g_dir_open_calls == 1u && g_open_calls == 0u && g_write_open_calls == 0u);
    g_dir_open_rc = 0u;

    /* Case C: Single-gen FxNativeTextBank with FX_PORT_TEXT_INITIAL_ROOM (4096) handles N=31 UI modules with 0 reallocs! */
    enum { STOCK = 3479u, LANGS = 30u };
    uint8_t *stock_fonts = calloc(1u, STOCK);
    uint8_t *stock_attr_slab = calloc(LANGS, STOCK);
    uintptr_t stock_attrs[LANGS];
    for (uint32_t l = 0u; l < LANGS; ++l) stock_attrs[l] = (uintptr_t)(stock_attr_slab + l * STOCK);
    FxIndexMemory mem = { NULL, tb_alloc, tb_free };
    FxNativeTextBank *bank = NULL;
    assert(fx_native_text_bank_create(mem, stock_fonts, stock_attrs, STOCK, LANGS,
                                      STOCK + FX_PORT_TEXT_INITIAL_ROOM, 1u, 2u, &bank) == FX_OK);
    assert(bank != NULL && bank->previous == NULL);
    /* 136 core/about/mgr + 31 * 100 module UI text slots = 3236 <= 4096 -> 0 reallocs! */
    uint32_t req_n31 = STOCK + 136u + 31u * FX_PORT_MODULE_TEXT_STRIDE;
    FxNativeTextBank *grown = NULL;
    assert(fx_native_text_bank_grow(mem, bank, req_n31, &grown) == FX_OK);
    assert(grown == bank && bank->previous == NULL && bank->retained_bytes == bank->bytes);
    fx_native_text_bank_destroy(mem, bank);
    free(stock_attr_slab);
    free(stock_fonts);

    puts("SLICE_61_NVM_PRESCAN_AND_TEXTBANK_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s61-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's61.c'
            exe = td / 's61.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/nvm_virtual.c'),
                to_runner_path(ROOT / 'src/nvm_virtual_codec.c'),
                to_runner_path(ROOT / 'src/native_font.c'),
                to_runner_path(ROOT / 'src/text_regions.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_61_NVM_PRESCAN_AND_TEXTBANK_PASS', ran.stdout)

    def test_02_slice62a_compact_page_tables_and_stacks(self) -> None:
        """Slice 6.2a: exact live-image EL0 page tables <= 64 KiB/mod and 32 KiB default / 16 KiB min native stack."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#include "fenestra_exec.h"
#include "fenestra_module.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void) {
    /* Real camera bounds (BOOT.BIN ~438 KiB + P_*.BIN ~21 KiB in same 1 GiB DDR): image_tables == 3 (1 L2 + 2 L3). */
    FxExecLayout lay;
    assert(fx_exec_layout_images(4096u, 16384u, 32768u, 8192u, 0u,
           (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT}, 3u, &lay) == FX_OK);
    assert(lay.private_table_count == 8u && lay.user_table_count == 8u);
    assert((lay.private_table_count + lay.user_table_count) * 4096u <= 65536u);
    assert(lay.native_stack_bytes == 32768u && lay.user_stack_bytes == 65536u);

    /* Compact v3 module opting into 16 KiB native + 8 KiB user stack succeeds cleanly! */
    FxExecLayout compact;
    assert(fx_exec_layout_images(4096u, 16384u, 32768u, 8192u, 0u,
           (FxModuleStacks){16384u, 8192u}, 3u, &compact) == FX_OK);
    assert(compact.native_stack_bytes == 16384u && compact.user_stack_bytes == 8192u);
    assert(compact.bytes < lay.bytes);

    /* Sub-16 KiB native stack still rejected fail-closed. */
    assert(fx_exec_layout_images(4096u, 16384u, 32768u, 8192u, 0u,
           (FxModuleStacks){12288u, 8192u}, 3u, &compact) == FX_ARGUMENT);

    /* Unmeasured fx_exec_layout() keeps SL-25 >=27 tables fallback while using 32 KiB native default. */
    FxExecLayout def_lay;
    assert(fx_exec_layout(4096u, 16384u, 32768u, 8192u, 0u, &def_lay) == FX_OK);
    assert(def_lay.native_stack_bytes == 32768u && def_lay.user_stack_bytes == 65536u);
    assert(def_lay.private_table_count >= 27u && def_lay.user_table_count == def_lay.private_table_count);

    puts("SLICE_62A_TABLES_AND_STACKS_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s62a-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's62a.c'
            exe = td / 's62a.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/exec.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_62A_TABLES_AND_STACKS_PASS', ran.stdout)

    def test_03_slice62b2a_stage_memory_zero_reopen(self) -> None:
        """Slice 6.2b2a: fx_port_module_stage_memory stages a preloaded EL0 .wlm with 0 card opens."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#include "port_common.h"
#include "port_hal.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint32_t g_card_open_calls = 0u;
static FxPortBoardProfile g_board;
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
char fx_port_active_drive(void) { return 'A'; }
FxResult fx_port_card_files(FxTextFiles *out, FxPortCardScope *sc) {
    (void)out; (void)sc;
    ++g_card_open_calls;
    return FX_IO;
}

static uint32_t make_el0_wlm(uint8_t *pkg, const uint8_t fw[32], uint8_t out_sha[32]) {
    memset(pkg, 0, 512u);
    uint32_t ver = 2u, hbytes = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t data_off = 160u, cbytes = 16u, total = data_off + cbytes;
    uint32_t img = 4096u, segs = 1u, entry_abi = FX_MODULE_ENTRY_SERVICES;
    uint64_t req = FX_SDK_QUERY;
    memcpy(pkg, "FENESTRA", 8u);
    memcpy(pkg + 8u, &ver, 4u);
    memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 108u, &req, 8u);
    memcpy(pkg + 116u, &entry_abi, 4u);
    uint32_t s0[6] = {0u, data_off, cbytes, cbytes, FX_READ | FX_EXECUTE, 16u};
    memcpy(pkg + 128u, s0, 24u);
    uint32_t code[4] = {0x52800000u, 0xd65f03c0u, 0xd503201fu, 0xd503201fu};
    memcpy(pkg + data_off, code, sizeof(code));
    uint8_t bsha[32];
    fx_sha256(pkg + 128u, total - 128u, bsha);
    memcpy(pkg + 56u, bsha, 32u);
    fx_sha256(pkg, total, out_sha);
    return total;
}

int main(void) {
    memset(&g_board, 0, sizeof(g_board));
    memset(g_board.module_identity, 0xA5, 32u);
    uint8_t pkg[512];
    uint8_t sha[32];
    uint32_t total = make_el0_wlm(pkg, g_board.module_identity, sha);
    static _Alignas(4096) uint8_t img[4096];
    FxPortModuleStage st;
    memset(&st, 0, sizeof(st));
    FxResult r = fx_port_module_stage_memory(&st, "A:\\FENESTRA\\fast.wlm", "FENESTRA/fast.wlm",
        total, NULL, FX_SDK_CAPS, pkg, total + 1u, img, sizeof(img), 1000u);
    assert(r == FX_OK);
    assert(g_card_open_calls == 0u);
    assert(st.loader.card.verified == 1u);
    uint8_t zero_sha[32] = {0};
    assert(memcmp(st.digest, zero_sha, 32u) == 0);
    assert(st.loader.module.entry_abi == FX_MODULE_ENTRY_SERVICES);
    assert(st.loader.module.bytes == 4096u);
    /* Pinned path still verifies and records whole-package SHA-256 with 0 card opens. */
    memset(&st, 0, sizeof(st));
    assert(fx_port_module_stage_memory(&st, "A:\\FENESTRA\\fast.wlm", "FENESTRA/fast.wlm",
        total, sha, FX_SDK_CAPS, pkg, total + 1u, img, sizeof(img), 1000u) == FX_OK);
    assert(g_card_open_calls == 0u && memcmp(st.digest, sha, 32u) == 0);
    /* Corrupt 1 byte -> SHA-256 verification still fails closed with FX_INTEGRITY! */
    pkg[160] ^= 0xffu;
    memset(&st, 0, sizeof(st));
    assert(fx_port_module_stage_memory(&st, "A:\\FENESTRA\\fast.wlm", "FENESTRA/fast.wlm",
        total, NULL, FX_SDK_CAPS, pkg, total + 1u, img, sizeof(img), 1000u) == FX_INTEGRITY);
    assert(g_card_open_calls == 0u);
    puts("SLICE_62B2A_STAGE_MEMORY_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s62b2a-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's62b2a.c'
            exe = td / 's62b2a.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_module_stage.c'),
                to_runner_path(ROOT / 'src/file_card.c'),
                to_runner_path(ROOT / 'src/loader.c'),
                to_runner_path(ROOT / 'src/exec.c'),
                to_runner_path(ROOT / 'src/module.c'),
                to_runner_path(ROOT / 'src/card.c'),
                to_runner_path(ROOT / 'src/runtime.c'),
                to_runner_path(ROOT / 'src/sha256.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_62B2A_STAGE_MEMORY_PASS', ran.stdout)

    def test_04_slice62b2b_worker_pool_reclaim_50_cycles_asan(self) -> None:
        """Slice 6.2b2b: 1-slot reusable worker pool runs 50 FX_LIFE_FINISH cycles with 1 task and 0 B retained RAM (ASan+UBSan)."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_worker.h"
#include "port_state.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static _Atomic uint32_t g_live_mod_allocs = 0u;
static _Atomic uint64_t g_live_mod_bytes = 0u;
static _Atomic uint32_t g_pool_allocs = 0u;
static _Atomic uint32_t g_task_creates = 0u;
static _Atomic uint32_t g_reclaim_cbs = 0u;
static pthread_t g_threads[16];
static _Atomic uint32_t g_thread_count = 0u;

typedef struct { uint32_t bytes; uint32_t tag; } AllocHdr;
static void *mod_alloc(void *ctx, uint32_t n) {
    (void)ctx;
    AllocHdr *h = calloc(1u, sizeof(AllocHdr) + (n ? n : 1u));
    assert(h != NULL);
    h->bytes = n; h->tag = 1u;
    atomic_fetch_add(&g_live_mod_allocs, 1u);
    atomic_fetch_add(&g_live_mod_bytes, n);
    return h + 1;
}
static void mod_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    AllocHdr *h = ((AllocHdr *)p) - 1;
    assert(h->tag == 1u);
    h->tag = 0u;
    atomic_fetch_sub(&g_live_mod_allocs, 1u);
    atomic_fetch_sub(&g_live_mod_bytes, h->bytes);
    free(h);
}
static void *pool_alloc(void *ctx, uint32_t n) {
    (void)ctx;
    atomic_fetch_add(&g_pool_allocs, 1u);
    return calloc(1u, n ? n : 1u);
}
static void pool_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    atomic_fetch_sub(&g_pool_allocs, 1u);
    free(p);
}

/* Minimal stubs for port_worker_pool.c host pthread harness */
typedef struct { void (*fn)(void *); void *arg; } ThrArg;
static void *thr_entry(void *raw) {
    ThrArg a = *(ThrArg *)raw;
    free(raw);
    a.fn(a.arg);
    return NULL;
}
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)st; (void)sz;
    uint32_t idx = atomic_fetch_add(&g_task_creates, 1u);
    assert(idx < 16u);
    sc->id = (int32_t)(idx + 1u);
    ThrArg *ta = malloc(sizeof(*ta));
    assert(ta != NULL);
    ta->fn = fn; ta->arg = arg;
    assert(pthread_create(&g_threads[idx], NULL, thr_entry, ta) == 0);
    atomic_store(&g_thread_count, idx + 1u);
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)ticks;
    struct timespec ts = {0, 200000};
    nanosleep(&ts, NULL);
    return FX_OK;
}
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }

/* Stub worker struct matching pool calls -- exercises REAL port_worker_pool.c end-to-end! */
struct FxPortModuleWorker {
    uint32_t magic;
    _Atomic uint32_t phase;
    _Atomic uint32_t error;
    _Atomic uint32_t shutdown;
    char id[FX_MODULE_ID_BYTES];
    uint8_t *stack_top;
};
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(struct FxPortModuleWorker); }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? atomic_load(&w->phase) : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? atomic_load(&w->error) : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? w->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { return w ? w->stack_top : NULL; }
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) w->magic = 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { if (w) atomic_store(&w->shutdown, 1u); }
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    assert(auto_reclaim == 1u);
    /* Simulate instant ONESHOT FX_LIFE_FINISH completion! */
    atomic_store_explicit(&w->phase, FX_PORT_WORKER_FINISHED, memory_order_release);
}

static void on_reclaim_cb(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                          int retain_svc, FxPortServices *svc) {
    (void)ctx; (void)slot_id; (void)retain_svc; (void)svc;
    assert(ph == FX_PORT_WORKER_FINISHED && err == 0u);
    assert(strncmp(id, "oneshot_", 8u) == 0);
    atomic_fetch_add(&g_reclaim_cbs, 1u);
}

int main(void) {
    FxIndexMemory pmem = { NULL, pool_alloc, pool_free };
    FxIndexMemory mmem = { NULL, mod_alloc, mod_free };
    FxWorkerWait done_wait;
    memset(&done_wait, 0, sizeof(done_wait));
    (void)fx_worker_wait_init(&done_wait, NULL, 10u);
    FxPortWorkerPool *pool = fx_port_pool_create(1u, pmem, &done_wait);
    assert(pool != NULL);

    /* 50 sequential ONESHOT FX_LIFE_FINISH cycles on 1 reusable pool slot! */
    for (uint32_t c = 0u; c < 50u; ++c) {
        FxPortModuleWorker *w = mod_alloc(NULL, fx_port_worker_bytes());
        void *sess = mod_alloc(NULL, 180u * 1024u);
        FxPortServices *svc = mod_alloc(NULL, (uint32_t)sizeof(FxPortServices));
        w->magic = 0x46504d57u;
        atomic_store(&w->phase, FX_PORT_WORKER_LOADING);
        snprintf(w->id, sizeof(w->id), "oneshot_%02u", c);
        w->stack_top = (uint8_t *)sess + 65536u;
        assert(fx_runtime_accounts_init(&svc->accounting, c + 1u, 1u, pmem) == FX_OK);
        uint64_t tot = (uint64_t)fx_port_worker_bytes() + 180u * 1024u + sizeof(FxPortServices);
        assert(fx_account_acquire(&svc->accounting.allocation, tot, 3u, 1u) == FX_OK);
        FxPortPoolJob job = { w, sess, 180u * 1024u, svc, 1u, 0u, c, mmem, on_reclaim_cb, NULL };
        while (fx_port_pool_submit(pool, &job) == FX_BUSY) fx_port_task_delay_ticks(1u);
        while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
        assert(atomic_load(&g_live_mod_allocs) == 0u);
        assert(atomic_load(&g_live_mod_bytes) == 0u);
    }

    /* Fail-closed guard: when native_ui != 0, session+worker freed while services retained! */
    {
        FxPortModuleWorker *w = mod_alloc(NULL, fx_port_worker_bytes());
        void *sess = mod_alloc(NULL, 180u * 1024u);
        FxPortServices *svc = mod_alloc(NULL, (uint32_t)sizeof(FxPortServices));
        w->magic = 0x46504d57u;
        snprintf(w->id, sizeof(w->id), "oneshot_ui");
        w->stack_top = (uint8_t *)sess + 65536u;
        atomic_store(&svc->platform.native_ui, (uintptr_t)0x1234u);
        assert(fx_runtime_accounts_init(&svc->accounting, 99u, 1u, pmem) == FX_OK);
        uint64_t tot = (uint64_t)fx_port_worker_bytes() + 180u * 1024u + sizeof(FxPortServices);
        assert(fx_account_acquire(&svc->accounting.allocation, tot, 3u, 1u) == FX_OK);
        FxPortPoolJob job = { w, sess, 180u * 1024u, svc, 1u, 0u, 50u, mmem, on_reclaim_cb, NULL };
        assert(fx_port_pool_submit(pool, &job) == FX_OK);
        while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
        assert(atomic_load(&g_live_mod_allocs) == 1u);
        assert(atomic_load(&g_live_mod_bytes) == sizeof(FxPortServices));
        /* Clean up retained test stub for ASan leak check */
        (void)fx_account_destroy(&svc->accounting.state);
        mod_free(NULL, svc);
    }

    /* Fail-closed guard (BUG-1): when nor_auto_cookie != 0 (or bindings.active != 0),
     * worker+session are freed while services are retained AND worker/image pointers unbound! */
    {
        FxPortModuleWorker *w = mod_alloc(NULL, fx_port_worker_bytes());
        void *sess = mod_alloc(NULL, 180u * 1024u);
        FxPortServices *svc = mod_alloc(NULL, (uint32_t)sizeof(FxPortServices));
        w->magic = 0x46504d57u;
        snprintf(w->id, sizeof(w->id), "oneshot_nor");
        w->stack_top = (uint8_t *)sess + 65536u;
        svc->platform.nor_auto_cookie = UINT64_C(0x5678);
        atomic_store(&svc->platform.wake_callback, (uintptr_t)0xdeadbeefu);
        svc->platform.wake_context = w;
        svc->platform.module_image = sess;
        svc->platform.module_bytes = 4096u;
        assert(fx_runtime_accounts_init(&svc->accounting, 100u, 1u, pmem) == FX_OK);
        uint64_t tot = (uint64_t)fx_port_worker_bytes() + 180u * 1024u + sizeof(FxPortServices);
        assert(fx_account_acquire(&svc->accounting.allocation, tot, 3u, 1u) == FX_OK);
        FxPortPoolJob job = { w, sess, 180u * 1024u, svc, 1u, 0u, 51u, mmem, on_reclaim_cb, NULL };
        assert(fx_port_pool_submit(pool, &job) == FX_OK);
        while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
        assert(atomic_load(&g_live_mod_allocs) == 1u);
        assert(atomic_load(&g_live_mod_bytes) == sizeof(FxPortServices));
        assert(atomic_load(&svc->platform.wake_callback) == 0u);
        assert(svc->platform.wake_context == NULL);
        assert(svc->platform.module_image == NULL && svc->platform.module_bytes == 0u);
        assert(svc->platform.nor_auto_cookie == UINT64_C(0x5678));
        (void)fx_account_destroy(&svc->accounting.state);
        mod_free(NULL, svc);
    }

    FxPortPoolStats st;
    fx_port_pool_stats(pool, &st);
    assert(st.tasks_created == 1u);
    assert(st.jobs_completed == 52u);
    assert(st.jobs_reclaimed == 52u);
    assert(atomic_load(&g_task_creates) == 1u);
    assert(atomic_load(&g_reclaim_cbs) == 52u);

    fx_port_pool_shutdown(pool);
    for (uint32_t i = 0u; i < atomic_load(&g_thread_count); ++i)
        assert(pthread_join(g_threads[i], NULL) == 0);
    fx_port_pool_destroy(pool);
    assert(atomic_load(&g_pool_allocs) == 0u);
    assert(atomic_load(&g_live_mod_allocs) == 0u);
    puts("SLICE_62B2B_POOL_RECLAIM_50_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s62b2b-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's62b2b.c'
            exe = td / 's62b2b.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-pthread', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-Wl,--gc-sections',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_worker_pool.c'),
                to_runner_path(ROOT / 'src/worker_wait.c'),
                to_runner_path(ROOT / 'src/capacity.c'),
                to_runner_path(ROOT / 'src/accounting.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_62B2B_POOL_RECLAIM_50_PASS', ran.stdout)

    def test_05_slice62b2b_worker_pool_concurrent_tsan(self) -> None:
        """Slice 6.2b2b: 4-slot reusable pool + Dekker slot_readers + concurrent shutdown stress under TSan."""
        from _native_runner import default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path, tsan_exec_prefix

        ensure_gcc_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_worker.h"
#include "port_state.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { NMODS = 40u };
static FxPortState g_state;
static FxPortModuleWorker *g_workers[NMODS];
static FxPortServices *g_services[NMODS];
static FxPlatformOwner *g_owners[NMODS];
static FxPortFinishedSlot g_finished[NMODS];
static _Atomic uint32_t g_stop_readers = 0u;
static _Atomic uint32_t g_reader_hits = 0u;
static pthread_t g_pool_threads[8];
static _Atomic uint32_t g_pool_tc = 0u;

static _Atomic uint32_t g_live_allocs = 0u;
static _Atomic uint32_t g_fast_inline = 0u;
static void *h_alloc(void *c, uint32_t n) {
    (void)c;
    void *p = calloc(1u, n ? n : 1u);
    if (p) atomic_fetch_add(&g_live_allocs, 1u);
    return p;
}
static void h_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    atomic_fetch_sub(&g_live_allocs, 1u);
    free(p);
}
typedef struct { void (*fn)(void *); void *arg; } TA;
static void *t_go(void *raw) { TA a = *(TA *)raw; free(raw); a.fn(a.arg); return NULL; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)st; (void)sz;
    uint32_t idx = atomic_fetch_add(&g_pool_tc, 1u);
    assert(idx < 8u);
    sc->id = (int32_t)(idx + 1u);
    TA *ta = malloc(sizeof(*ta));
    ta->fn = fn; ta->arg = arg;
    assert(pthread_create(&g_pool_threads[idx], NULL, t_go, ta) == 0);
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)ticks;
    if (atomic_load_explicit(&g_fast_inline, memory_order_acquire)) {
        sched_yield();
        return FX_OK;
    }
    struct timespec ts = {0, 50000};
    nanosleep(&ts, NULL);
    return FX_OK;
}
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }

struct FxPortModuleWorker {
    uint32_t magic;
    _Atomic uint32_t phase, error, shutdown;
    char id[FX_MODULE_ID_BYTES];
    uint8_t *stack_top;
};
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(struct FxPortModuleWorker); }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? atomic_load_explicit(&w->phase, memory_order_acquire) : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? atomic_load_explicit(&w->error, memory_order_acquire) : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? w->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { return w ? w->stack_top : NULL; }
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) w->magic = 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { if (w) atomic_store_explicit(&w->shutdown, 1u, memory_order_release); }
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    (void)auto_reclaim;
    atomic_store_explicit(&w->phase, FX_PORT_WORKER_ACTIVE, memory_order_release);
    if (!atomic_load_explicit(&g_fast_inline, memory_order_acquire))
        fx_port_task_delay_ticks(1u);
    atomic_store_explicit(&w->phase, FX_PORT_WORKER_FINISHED, memory_order_release);
}

static void dekker_reclaim(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                           int retain_svc, FxPortServices *svc) {
    FxPortState *s = ctx; (void)err; (void)retain_svc; (void)svc;
    if (ph == FX_PORT_WORKER_FINISHED) {
        memcpy(s->finished[slot_id].id, id, FX_MODULE_ID_BYTES);
        atomic_store_explicit(&s->finished[slot_id].ready, 1u, memory_order_release);
    }
    __atomic_store_n(&s->workers[slot_id], (FxPortModuleWorker *)0, __ATOMIC_SEQ_CST);
    __atomic_store_n(&s->owners[slot_id], (FxPlatformOwner *)0, __ATOMIC_SEQ_CST);
    __atomic_store_n(&s->services[slot_id], (FxPortServices *)0, __ATOMIC_SEQ_CST);
    while (atomic_load_explicit(&s->slot_readers, memory_order_seq_cst) != 0u)
        fx_port_task_delay_ticks(1u);
}

static void *reader_thread(void *arg) {
    FxPortWorkerPool *pool = arg;
    while (!atomic_load_explicit(&g_stop_readers, memory_order_acquire)) {
        uint32_t cnt = atomic_load_explicit(&g_state.modules, memory_order_acquire);
        fx_port_slot_read_enter(&g_state);
        for (uint32_t i = 0u; i < cnt; ++i) {
            FxPortModuleWorker *w = fx_port_slot_worker(&g_state, i);
            if (w) {
                (void)fx_port_worker_phase(w);
                const char *id = fx_port_worker_identity(w);
                if (id && id[0]) atomic_fetch_add(&g_reader_hits, 1u);
            } else if (atomic_load_explicit(&g_state.finished[i].ready, memory_order_acquire)) {
                if (g_state.finished[i].id[0]) atomic_fetch_add(&g_reader_hits, 1u);
            }
        }
        fx_port_slot_read_leave(&g_state);
        FxPortPoolStats st;
        fx_port_pool_stats(pool, &st);
    }
    return NULL;
}

typedef struct {
    FxPortWorkerPool *pool;
    FxIndexMemory mem;
    _Atomic uint32_t *ready;
    _Atomic uint32_t *go;
    uint32_t delay;
} TsanRace;

static void *tsan_race_submit(void *raw) {
    TsanRace *rc = raw;
    enum { NB = 32u };
    FxPortModuleWorker *ws[NB];
    void *ss[NB];
    FxPortServices *sv[NB];
    FxPortPoolJob jobs[NB];
    for (uint32_t k = 0u; k < NB; ++k) {
        ws[k] = h_alloc(NULL, fx_port_worker_bytes());
        ss[k] = h_alloc(NULL, 256u);
        sv[k] = h_alloc(NULL, (uint32_t)sizeof(FxPortServices));
        ws[k]->magic = 0x46504d57u;
        atomic_store(&ws[k]->phase, FX_PORT_WORKER_LOADING);
        snprintf(ws[k]->id, sizeof(ws[k]->id), "tr_%02u", k);
        ws[k]->stack_top = (uint8_t *)ss[k] + 128u;
        jobs[k] = (FxPortPoolJob){ ws[k], ss[k], 256u, sv[k], 1u, 0u, k, rc->mem, NULL, NULL };
    }
    atomic_fetch_add_explicit(rc->ready, 1u, memory_order_release);
    while (!atomic_load_explicit(rc->go, memory_order_acquire)) sched_yield();
    uint32_t k = 0u;
    for (uint32_t tries = 0u; tries < 500u && k < NB; ++tries) {
        FxResult r = fx_port_pool_submit(rc->pool, &jobs[k]);
        if (r == FX_OK) { ++k; continue; }
        assert(r == FX_BUSY || r == FX_STATE);
        if (r == FX_STATE) break;
    }
    for (; k < NB; ++k) { h_free(NULL, sv[k]); h_free(NULL, ss[k]); h_free(NULL, ws[k]); }
    return NULL;
}

static void *tsan_race_stop(void *raw) {
    TsanRace *rc = raw;
    while (!atomic_load_explicit(rc->go, memory_order_acquire)) sched_yield();
    for (uint32_t k = 0u; k < rc->delay; ++k) sched_yield();
    fx_port_pool_shutdown(rc->pool);
    return NULL;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    g_state.workers = g_workers; g_state.services = g_services;
    g_state.owners = g_owners; g_state.finished = g_finished; g_state.capacity = NMODS;
    FxIndexMemory mem = { NULL, h_alloc, h_free };
    FxWorkerWait dw; memset(&dw, 0, sizeof(dw));
    (void)fx_worker_wait_init(&dw, NULL, 10u);
    FxPortWorkerPool *pool = fx_port_pool_create(4u, mem, &dw);
    assert(pool != NULL);

    pthread_t r1, r2;
    assert(pthread_create(&r1, NULL, reader_thread, pool) == 0);
    assert(pthread_create(&r2, NULL, reader_thread, pool) == 0);

    for (uint32_t i = 0u; i < NMODS; ++i) {
        FxPortModuleWorker *w = h_alloc(NULL, fx_port_worker_bytes());
        void *sess = h_alloc(NULL, 65536u);
        FxPortServices *svc = h_alloc(NULL, (uint32_t)sizeof(FxPortServices));
        w->magic = 0x46504d57u;
        atomic_store(&w->phase, FX_PORT_WORKER_LOADING);
        snprintf(w->id, sizeof(w->id), "mod_%02u", i);
        w->stack_top = (uint8_t *)sess + 32768u;
        assert(fx_runtime_accounts_init(&svc->accounting, i + 1u, 1u, mem) == FX_OK);
        uint64_t tot = (uint64_t)fx_port_worker_bytes() + 65536u + sizeof(FxPortServices);
        assert(fx_account_acquire(&svc->accounting.allocation, tot, 3u, 1u) == FX_OK);
        __atomic_store_n(&g_state.owners[i], &svc->platform, __ATOMIC_RELEASE);
        __atomic_store_n(&g_state.services[i], svc, __ATOMIC_RELEASE);
        __atomic_store_n(&g_state.workers[i], w, __ATOMIC_RELEASE);
        atomic_store_explicit(&g_state.modules, i + 1u, memory_order_release);
        FxPortPoolJob job = { w, sess, 65536u, svc, 1u, 0u, i, mem, dekker_reclaim, &g_state };
        while (fx_port_pool_submit(pool, &job) == FX_BUSY) fx_port_task_delay_ticks(1u);
    }
    while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
    fx_port_pool_shutdown(pool);
    atomic_store_explicit(&g_stop_readers, 1u, memory_order_release);
    assert(pthread_join(r1, NULL) == 0 && pthread_join(r2, NULL) == 0);
    for (uint32_t i = 0u; i < atomic_load(&g_pool_tc); ++i)
        assert(pthread_join(g_pool_threads[i], NULL) == 0);
    FxPortPoolStats st;
    fx_port_pool_stats(pool, &st);
    assert(st.tasks_created <= 4u && st.jobs_completed == NMODS && st.jobs_reclaimed == NMODS);
    assert(atomic_load(&g_reader_hits) > 0u);
    for (uint32_t i = 0u; i < NMODS; ++i)
        assert(atomic_load(&g_finished[i].ready) == 1u);
    fx_port_pool_destroy(pool);
    assert(atomic_load(&g_live_allocs) == 0u);

    /* Phase 2: 200x warmed-IDLE submit vs staggered shutdown race under TSan */
    atomic_store_explicit(&g_fast_inline, 1u, memory_order_release);
    for (uint32_t rd = 0u; rd < 200u; ++rd) {
        atomic_store(&g_pool_tc, 0u);
        FxPortWorkerPool *rp = fx_port_pool_create(4u, mem, &dw);
        assert(rp != NULL);
        /* Warm 4 slots to FX_POOL_IDLE before racing submit vs shutdown! */
        for (uint32_t w_i = 0u; w_i < 4u; ++w_i) {
            FxPortModuleWorker *ww = h_alloc(NULL, fx_port_worker_bytes());
            void *ws = h_alloc(NULL, 256u);
            FxPortServices *wsv = h_alloc(NULL, (uint32_t)sizeof(FxPortServices));
            ww->magic = 0x46504d57u; snprintf(ww->id, sizeof(ww->id), "w_%u", w_i);
            ww->stack_top = (uint8_t *)ws + 128u;
            FxPortPoolJob wj = { ww, ws, 256u, wsv, 1u, 0u, w_i, mem, NULL, NULL };
            assert(fx_port_pool_submit(rp, &wj) == FX_OK);
        }
        while (fx_port_pool_busy_count(rp) != 0u) sched_yield();
        _Atomic uint32_t rready = 0u, rgo = 0u;
        TsanRace rc = { rp, mem, &rready, &rgo, rd & 7u };
        pthread_t th[4];
        for (int i = 0; i < 3; ++i) assert(pthread_create(&th[i], NULL, tsan_race_submit, &rc) == 0);
        assert(pthread_create(&th[3], NULL, tsan_race_stop, &rc) == 0);
        while (atomic_load_explicit(&rready, memory_order_acquire) < 3u) sched_yield();
        atomic_store_explicit(&rgo, 1u, memory_order_release);
        for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
        uint32_t nt = atomic_load(&g_pool_tc);
        for (uint32_t i = 0u; i < nt; ++i) assert(pthread_join(g_pool_threads[i], NULL) == 0);
        fx_port_pool_destroy(rp);
        assert(atomic_load(&g_live_allocs) == 0u);
    }
    puts("SLICE_62B2B_POOL_TSAN_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s62b2b-tsan-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's62b2b_tsan.c'
            exe = td / 's62b2b_tsan.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-pthread', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-Wl,--gc-sections',
                '-fsanitize=thread', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_worker_pool.c'),
                to_runner_path(ROOT / 'src/worker_wait.c'),
                to_runner_path(ROOT / 'src/capacity.c'),
                to_runner_path(ROOT / 'src/accounting.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*tsan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'TSan run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_62B2B_POOL_TSAN_PASS', ran.stdout)

    def test_06_slice63a1_el1_fail_closed_reclaim_and_off_dormant(self) -> None:
        """Slice 6.3a-1: .off dormant 0-read skip, lifecycle header validation, and EL1 fail-closed reclaim gate."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#include "fenestra_module_lifecycle.h"
#include "fenestra_resident.h"
#include "fenestra_hooks.h"
#include "fenestra_sha256.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint32_t g_live_allocs = 0u;
static uint32_t g_protect_rw_calls = 0u;
static uint32_t g_dir_idx = 0u;
static uint32_t g_dir_reads = 0u;

static void *t_alloc(void *c, uint32_t n) { (void)c; ++g_live_allocs; return calloc(1u, n ? n : 1u); }
static void t_free(void *c, void *p) { (void)c; if (p) { --g_live_allocs; free(p); } }
static FxResult t_protect(void *c, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t perms) {
    (void)c; (void)o; (void)p; (void)n;
    if (perms == (FX_READ | FX_WRITE)) ++g_protect_rw_calls;
    return FX_OK;
}
static int t_enter(void *c, uintptr_t a, const FxNativeBootstrap *b, FxNativeExports *e) {
    (void)c; (void)a; (void)b;
    e->abi = FX_RESIDENT_ABI; e->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    e->purpose = FX_MODULE_EXTENSION; e->flags = 0u; e->context = NULL; e->notify = NULL;
    return 0;
}
FxHookRegistry *fx_native_hooks(void) { return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o; (void)p; (void)c; (void)r; return FX_CAPABILITY;
}
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }
FxResult fx_platform_init(FxPlatformOwner *o, const FxPlatform *p, uint32_t id, uint32_t g, uint32_t caps) {
    memset(o, 0, sizeof(*o)); o->platform = p; o->owner = id; o->generation = g; o->capabilities = caps;
    atomic_store(&o->phase, FX_OWNER_RUNNING);
    return FX_OK;
}
FxResult fx_platform_bind_module(FxPlatformOwner *o, const FxModule *m, void *img, uint32_t bytes) {
    (void)m; o->module_image = img; o->module_bytes = bytes; return FX_OK;
}
FxResult fx_platform_dispatch(FxPlatformOwner *o, const FxServiceRequest *q, FxServiceReply *a) {
    (void)o; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_platform_stop(FxPlatformOwner *o, uint32_t panic) {
    (void)panic; atomic_store(&o->phase, FX_OWNER_QUIESCED); return FX_OK;
}
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *n) { (void)o; (void)n; return NULL; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
FxResult fx_provider_publish(FxExtensionDomain *d, FxPlatformOwner *o, const FxProviderDeclaration *p, uint64_t *t) {
    (void)d; (void)o; (void)p; (void)t; return FX_CAPABILITY;
}
FxResult fx_provider_remove(FxExtensionDomain *d, FxPlatformOwner *o, uint64_t t) {
    (void)d; (void)o; (void)t; return FX_CAPABILITY;
}
FxResult fx_provider_lookup(FxExtensionDomain *d, const FxProviderLookup *p, FxProviderInfo *o) {
    (void)d; (void)p; (void)o; return FX_CAPABILITY;
}
FxResult fx_extensions_stream(FxExtensionDomain *d, uint64_t t, FxStreamInfo *o) {
    (void)d; (void)t; (void)o; return FX_CAPABILITY;
}
FxResult fx_hook_program_check(const FxHookProgram *p) { (void)p; return FX_OK; }
FxResult fxi_hook_vm_execute(const FxPlatformIO *io, const FxHookInstruction *i, const uint64_t *t, uint32_t c, uint64_t r[16]) {
    (void)io; (void)i; (void)t; (void)c; (void)r; return FX_OK;
}
FxResult fx_binding_store_declare(FxBindingStore *s, const FxNamedBinding *b, uint32_t *i) { (void)s; (void)b; (void)i; return FX_OK; }
const FxNamedBinding *fx_binding_store_find(const FxBindingStore *s, const char *n, uint32_t *i, uint32_t *st) { (void)s;(void)n;(void)i;(void)st; return NULL; }
FxBindingLease *fx_binding_store_lease(const FxBindingStore *s, uint64_t t) { (void)s;(void)t; return NULL; }
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t i) { (void)s;(void)i; return NULL; }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t i) { (void)o;(void)i; return NULL; }
FxResult fx_platform_read_native(const FxPlatformOwner *o, uint64_t a, void *d, uint32_t n) { (void)o;(void)a;(void)d;(void)n; return FX_CAPABILITY; }
FxResult fx_platform_write_native(const FxPlatformOwner *o, uint64_t a, const void *d, uint32_t n) { (void)o;(void)a;(void)d;(void)n; return FX_CAPABILITY; }

static uint8_t g_wlm[512];
static uint32_t g_wlm_len = 0u;
static uint32_t build_el1_wlm(const uint8_t fw[32], uint32_t tier, uint32_t mask) {
    memset(g_wlm, 0, sizeof(g_wlm));
    uint32_t ver = 4u, hbytes = FX_MODULE_HEADER_EXT_LIFECYCLE, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t data_off = hbytes + 24u, cbytes = 16u, total = data_off + cbytes;
    uint32_t img = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_NATIVE;
    uint64_t req = FX_SDK_QUERY;
    uint32_t hflags = FX_MODULE_HEADER_FLAG_LIFECYCLE;
    memcpy(g_wlm, "FENESTRA", 8u);
    memcpy(g_wlm + 8u, &ver, 4u); memcpy(g_wlm + 12u, &hbytes, 4u);
    memcpy(g_wlm + 16u, &abi, 4u); memcpy(g_wlm + 20u, &isa, 4u);
    memcpy(g_wlm + 24u, fw, 32u);
    memcpy(g_wlm + 88u, &total, 4u); memcpy(g_wlm + 92u, &img, 4u);
    memcpy(g_wlm + 100u, &segs, 4u); memcpy(g_wlm + 108u, &req, 8u);
    memcpy(g_wlm + 116u, &eabi, 4u);
    memcpy(g_wlm + 136u, &hflags, 4u);
    memcpy(g_wlm + 160u, &tier, 4u); memcpy(g_wlm + 164u, &mask, 4u);
    uint32_t s0[6] = {0u, data_off, cbytes, cbytes, FX_READ | FX_EXECUTE, 16u};
    memcpy(g_wlm + hbytes, s0, 24u);
    uint32_t code[4] = {0x52800000u, 0xd65f03c0u, 0xd503201fu, 0xd503201fu};
    memcpy(g_wlm + data_off, code, sizeof(code));
    uint8_t bsha[32];
    fx_sha256(g_wlm + 128u, total - 128u, bsha);
    memcpy(g_wlm + 56u, bsha, 32u);
    return total;
}

static const char *g_dir_names[3] = { "dorm.wlm.off", "conflict.wlm", "conflict.wlm.off" };
static FxResult d_open(void *c) { (void)c; g_dir_idx = 0u; return FX_OK; }
static FxResult d_next(void *c, FxModuleDirectoryEntry *out) {
    (void)c;
    if (g_dir_idx >= 3u) return FX_EMPTY;
    memset(out, 0, sizeof(*out));
    strncpy(out->name, g_dir_names[g_dir_idx++], sizeof(out->name) - 1u);
    out->bytes = 256u;
    return FX_OK;
}
static FxResult d_close(void *c) { (void)c; return FX_OK; }
static FxResult d_read_disc(void *c, const char *f, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)c; (void)f; (void)out; (void)cap; *got = 0u; ++g_dir_reads; return FX_IO;
}
static FxResult d_read_el1(void *c, const char *f, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)c; (void)f;
    assert(cap >= g_wlm_len);
    memcpy(out, g_wlm, g_wlm_len);
    *got = g_wlm_len;
    return FX_OK;
}

/* Fake Hook prefix matching hooks.c's Hook struct layout for mechanical gate test?
 * Better: allocate a real FxHookPage cell pointing to a dummy Hook with owner set, OR test
 * via fx_hooks_owner_count on a real FxHookRegistry! Since Hook is private to hooks.c,
 * let's exercise BOTH hooks==NULL fail-closed AND extensions/native_ui/bindings/tick fail-closed! */
int main(void) {
    uint8_t fw[32]; memset(fw, 0x33, sizeof(fw));

    /* 1. .off dormant files trigger 0 reads and isolate duplicate .wlm + .wlm.off conflicts! */
    FxModuleDirectory disc_io = { NULL, d_open, d_next, d_close, d_read_disc };
    FxIndexMemory mem = { NULL, t_alloc, t_free };
    uint8_t scratch[512];
    FxModuleInventory inv; memset(&inv, 0, sizeof(inv));
    assert(fx_modules_discover_accounted_ex(&disc_io, fw, FX_SDK_CAPS, scratch, sizeof(scratch),
        &inv, mem, (FxAllocationObserver){0}, (FxAllocationObserver){0}, FX_DISCOVER_ENUMERATE_ONLY) == FX_OK);
    assert(inv.count == 0u);
    assert(g_dir_reads == 0u);
    fx_modules_destroy(&inv);
    assert(g_live_allocs == 0u);

    /* 2. .wlm lifecycle header parsing & invalid tier rejection */
    g_wlm_len = build_el1_wlm(fw, FX_MODULE_TIER_ON_DEMAND, FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED);
    FxModule meta;
    assert(fx_module_preflight_metadata(g_wlm, g_wlm_len, g_wlm_len, fw, FX_SDK_CAPS, &meta, NULL) == FX_OK);
    uint32_t tmask = 0u;
    assert(fx_module_header_lifecycle(g_wlm, g_wlm_len, &tmask) == FX_MODULE_TIER_ON_DEMAND);
    assert(tmask == (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED));
    /* Invalid tier == 99 must fail closed with FX_BOUNDS! */
    uint32_t bad_len = build_el1_wlm(fw, 99u, 0u);
    assert(fx_module_preflight_metadata(g_wlm, bad_len, bad_len, fw, FX_SDK_CAPS, &meta, NULL) == FX_BOUNDS);

    /* 3. Mechanical EL1 fail-closed reclaim gate */
    g_wlm_len = build_el1_wlm(fw, FX_MODULE_TIER_ONESHOT, 0u);
    FxPlatform plat; memset(&plat, 0, sizeof(plat));
    memcpy(plat.module_identity, fw, 32u);
    FxDiscoveredModule dm; memset(&dm, 0, sizeof(dm));
    strcpy(dm.id, "el1one"); strcpy(dm.file, "el1one.wlm");
    dm.enabled = 1u; dm.entry_abi = FX_MODULE_ENTRY_NATIVE;
    dm.bytes = g_wlm_len; dm.image_bytes = 4096u; dm.preflight_only = 1u;
    FxModuleDirectory el1_io = { NULL, d_open, d_next, d_close, d_read_el1 };
    FxResidentHost host = { .memory = mem, .source_memory = mem, .protect = t_protect, .enter = t_enter };
    FxResident *res = NULL;
    assert(fx_resident_start(&res, &plat, &dm, 1u, 1u, &el1_io, host) == FX_OK);
    assert(res != NULL && g_live_allocs == 2u); /* FxResident + image alloc */

    FxHookRegistry hooks; memset(&hooks, 0, sizeof(hooks));
    /* Unpublished Hook (state == 2) with dangling/unmapped slot MUST NOT be dereferenced! */
    FxHookPage unpub_page; memset(&unpub_page, 0, sizeof(unpub_page));
    unpub_page.ready = 1u;
    atomic_store(&unpub_page.cells[0].state, 2u);
    atomic_store(&unpub_page.cells[0].slot, (uintptr_t)0x100u);
    atomic_store(&hooks.pages, &unpub_page);
    assert(fx_hooks_owner_count(&hooks, fx_resident_owner(res)) == 0u);
    /* RUNNING -> NOT eligible */
    assert(fx_resident_reclaim_eligible(res, &hooks) == 0);
    assert(fx_resident_reclaim(res, &hooks) == FX_BUSY);

    /* Stop cleanly -> STOPPED */
    fx_resident_request_stop(res, 0u);
    assert(fx_resident_poll(res) == FX_OK);
    assert(fx_resident_phase(res) == FX_RESIDENT_STOPPED);

    /* NULL hooks -> FAIL-CLOSED (0) */
    assert(fx_resident_reclaim_eligible(res, NULL) == 0);

    FxPlatformOwner *ow = fx_resident_owner(res);
    /* Active extension -> FAIL-CLOSED (0) */
    atomic_store(&ow->extensions, (uintptr_t)0x1000u);
    assert(fx_resident_reclaim_eligible(res, &hooks) == 0);
    atomic_store(&ow->extensions, 0u);

    /* Active UI callback -> FAIL-CLOSED (0) */
    atomic_store(&ow->native_ui, (uintptr_t)0x2000u);
    assert(fx_resident_reclaim_eligible(res, &hooks) == 0);
    atomic_store(&ow->native_ui, 0u);

    /* Active binding lease -> FAIL-CLOSED (0) */
    ow->bindings.active = 1u;
    assert(fx_resident_reclaim_eligible(res, &hooks) == 0);
    ow->bindings.active = 0u;

    /* Clean (STOPPED && hooks==0 && callbacks==0 && extensions==0) -> ELIGIBLE & 100% RECLAIMED! */
    assert(fx_resident_reclaim_eligible(res, &hooks) == 1);
    uint32_t rw_before = g_protect_rw_calls;
    assert(fx_resident_reclaim(res, &hooks) == FX_OK);
    assert(g_protect_rw_calls == rw_before + 1u); /* Restored DDR RW before free! */
    assert(g_live_allocs == 0u);

    puts("SLICE_63A1_EL1_GATE_AND_OFF_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s63a1-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's63a1.c'
            exe = td / 's63a1.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-Wl,--gc-sections',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/resident.c'),
                to_runner_path(ROOT / 'src/hooks.c'),
                to_runner_path(ROOT / 'src/services.c'),
                to_runner_path(ROOT / 'src/module.c'),
                to_runner_path(ROOT / 'src/sha256.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_63A1_EL1_GATE_AND_OFF_PASS', ran.stdout)

    def test_07_slice63a2_index_fxc_and_ondemand_20_cycles_asan(self) -> None:
        """Slice 6.3a-2: INDEX.FXC CRC/fingerprint invalidation + ON_DEMAND 20x trigger/leave cycles (1 task, 0 B RAM)."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_state.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* --- Tracking allocator + host pthread task harness --- */
static _Atomic uint32_t g_live_allocs = 0u;
static _Atomic uint32_t g_task_creates = 0u;
static pthread_t g_threads[16];
static _Atomic uint32_t g_tc = 0u;
static FxSharedAccounts g_accounts;
static FxCapacityRegistry g_cap;
static FxWorkerWait g_lwait;
static FxPtp g_ptp;
static FxPortBoardProfile g_board;
static uint8_t g_cache_file[32768];
static uint32_t g_cache_len = 0u;
static uint32_t g_cache_pos = 0u;

void *fx_port_allocate(uint32_t n) { atomic_fetch_add(&g_live_allocs, 1u); return calloc(1u, n ? n : 1u); }
void fx_port_release(void *p) { if (p) { atomic_fetch_sub(&g_live_allocs, 1u); free(p); } }
void *fx_port_map_allocate(void *c, uint32_t n) { (void)c; return fx_port_allocate(n); }
void fx_port_map_release(void *c, void *p) { (void)c; fx_port_release(p); }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_accounts; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_cap; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_lwait; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { (void)s; return NULL; }
static _Atomic uint32_t g_mark_persistent = 0u;
FxResult fx_port_services_init(FxPortServices *s, uint32_t o, uint32_t g, uint32_t c) {
    s->platform.owner = o; s->platform.generation = g; s->platform.capabilities = c;
    atomic_store(&s->platform.phase, FX_OWNER_RUNNING);
    if (atomic_load(&g_mark_persistent)) s->platform.nor_auto_cookie = 0xCAFEu;
    return FX_OK;
}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) { (void)c;(void)q;(void)a; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }
FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *lay) {
    (void)pb; (void)ib; (void)st; memset(lay, 0, sizeof(*lay)); lay->bytes = 16384u; lay->image = 4096u; return FX_OK;
}
static _Atomic uint32_t g_el1_reclaims = 0u;
static _Atomic uint32_t g_fast_finish = 0u;
static _Atomic uint32_t g_hammer_stop = 0u;
static _Atomic uint32_t g_nvm_latch_calls = 0u;
static _Atomic int g_nvm_latch_rc = FX_OK;
static _Atomic uint32_t g_retained_stop_calls = 0u;
static _Atomic uint32_t g_retained_stop_busy_left = 0u;
static FxPortServices *g_last_retained_svc = NULL;
int fx_port_nvm_guard_latch(void) {
    atomic_fetch_add(&g_nvm_latch_calls, 1u);
    return atomic_load(&g_nvm_latch_rc);
}
int fx_port_stop_retained_service(FxPortServices *svc) {
    if (!svc) return 0;
    g_last_retained_svc = svc;
    atomic_fetch_add(&g_retained_stop_calls, 1u);
    uint32_t left = atomic_load(&g_retained_stop_busy_left);
    if (left > 0u) {
        atomic_store(&g_retained_stop_busy_left, left - 1u);
        return 1;
    }
    svc->platform.nor_auto_cookie = 0u;
    return 0;
}
void fx_resident_request_stop(FxResident *r, uint32_t p) { (void)r;(void)p; }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) { (void)h; return r != NULL ? 1 : 0; }
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) {
    (void)r; (void)h; atomic_fetch_add(&g_el1_reclaims, 1u); return FX_OK;
}

int32_t fx_port_raw_card_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    if (strstr(path, "INDEX.FXC") == NULL) return -1;
    if (flags == 0x301u) { g_cache_len = 0u; g_cache_pos = 0u; return 2; }
    if (g_cache_len == 0u) return -1;
    g_cache_pos = 0u;
    return 1;
}
static uint32_t mock_card_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    (void)fd;
    uint32_t rem = g_cache_pos < g_cache_len ? g_cache_len - g_cache_pos : 0u;
    uint32_t take = rem < n ? rem : n;
    if (take) memcpy(dst, g_cache_file + g_cache_pos, take);
    g_cache_pos += take; *got = take; return 0u;
}
static uint32_t mock_card_write(int32_t fd, const void *src, uint32_t n, uint32_t *wrote, void *rsv) {
    (void)fd; (void)rsv;
    uint32_t rem = g_cache_len < sizeof(g_cache_file) ? (uint32_t)sizeof(g_cache_file) - g_cache_len : 0u;
    uint32_t put = rem < n ? rem : n;
    if (put) memcpy(g_cache_file + g_cache_len, src, put);
    g_cache_len += put; *wrote = put; return 0u;
}
static uint32_t mock_card_close(int32_t fd) { (void)fd; return 0u; }

typedef struct { void (*fn)(void *); void *arg; } TA;
static void *t_go(void *raw) { TA a = *(TA *)raw; free(raw); a.fn(a.arg); return NULL; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)st; (void)sz;
    uint32_t idx = atomic_fetch_add(&g_task_creates, 1u);
    sc->id = (int32_t)(idx + 1u);
    TA *ta = malloc(sizeof(*ta)); ta->fn = fn; ta->arg = arg;
    assert(pthread_create(&g_threads[idx], NULL, t_go, ta) == 0);
    atomic_store(&g_tc, idx + 1u);
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)ticks; struct timespec ts = {0, 100000}; nanosleep(&ts, NULL); return FX_OK;
}

struct FxPortModuleWorker {
    uint32_t magic; _Atomic uint32_t phase, error, shutdown;
    char id[FX_MODULE_ID_BYTES]; uint8_t *stack_top;
};
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(struct FxPortModuleWorker); }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? atomic_load(&w->phase) : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? atomic_load(&w->error) : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? w->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { return w ? w->stack_top : NULL; }
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) w->magic = 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { if (w) atomic_store(&w->shutdown, 1u); }
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *pre, uint32_t pcap, FxIndexMemory pmem, FxPortModuleWorker **out) {
    (void)wb;(void)sb;(void)o;(void)g;(void)caps;(void)be;(void)rw;(void)pre;(void)pcap;(void)pmem;
    struct FxPortModuleWorker *w = wa;
    memset(w, 0, sizeof(*w)); w->magic = 0x46504d57u;
    memcpy(w->id, dm->id, FX_MODULE_ID_BYTES);
    w->stack_top = (uint8_t *)sa + 8192u;
    atomic_store(&w->phase, FX_PORT_WORKER_LOADING);
    *out = w; return FX_OK;
}
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    assert(auto_reclaim == 1u);
    atomic_store(&w->phase, FX_PORT_WORKER_ACTIVE);
    if (!atomic_load(&g_fast_finish)) {
        while (!atomic_load(&w->shutdown)) fx_port_task_delay_ticks(1u);
    }
    atomic_store(&w->phase, FX_PORT_WORKER_QUIESCED);
}
static void *leave_hammer_fn(void *arg) {
    FxPortState *st = arg;
    while (!atomic_load_explicit(&g_hammer_stop, memory_order_acquire))
        (void)fx_port_lifecycle_leave(st, FX_TRIGGER_USB_CONNECTED);
    return NULL;
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (p) return p;
    FxIndexMemory mem = { NULL, fx_port_map_allocate, fx_port_map_release };
    p = fx_port_pool_create(1u, mem, &g_lwait);
    atomic_store_explicit(&s->worker_pool, p, memory_order_release);
    return p;
}

int main(void) {
    memset(&g_board, 0, sizeof(g_board));
    g_board.card_read = (uintptr_t)mock_card_read;
    g_board.card_write = (uintptr_t)mock_card_write;
    g_board.card_close = (uintptr_t)mock_card_close;
    (void)fx_worker_wait_init(&g_lwait, NULL, 10u);

    FxPortState st; memset(&st, 0, sizeof(st));
    uint8_t sha[32]; memset(sha, 0x77, sizeof(sha));
    FxDiscoveredModule inv[3]; memset(inv, 0, sizeof(inv));
    strcpy(inv[0].id, "dorm"); strcpy(inv[0].file, "dorm.wlm"); inv[0].bytes = 256u; inv[0].enabled = 1u;
    strcpy(inv[1].id, "ond"); strcpy(inv[1].file, "ond.wlm"); inv[1].bytes = 512u; inv[1].enabled = 1u;
    strcpy(inv[2].id, "res"); strcpy(inv[2].file, "res.wlm"); inv[2].bytes = 1024u; inv[2].enabled = 1u;

    /* 1. INDEX.FXC save -> valid load -> corrupt 1-bit invalidation -> size change invalidation */
    FxIndexCacheEntry scan[3]; uint32_t scnt = 0u;
    inv[0].image_bytes = 4096u; inv[0].entry_abi = FX_MODULE_ENTRY_SERVICES;
    inv[1].image_bytes = 4096u; inv[1].entry_abi = FX_MODULE_ENTRY_SERVICES; inv[1].required = FX_SDK_QUERY;
    inv[2].image_bytes = 4096u; inv[2].entry_abi = FX_MODULE_ENTRY_SERVICES;
    fx_port_lifecycle_record_scan(scan, &scnt, &inv[0], FX_MODULE_TIER_DORMANT, 0u);
    fx_port_lifecycle_record_scan(scan, &scnt, &inv[1], FX_MODULE_TIER_ON_DEMAND, FX_TRIGGER_USB_CONNECTED);
    fx_port_lifecycle_record_scan(scan, &scnt, &inv[2], FX_MODULE_TIER_RESIDENT, 0u);
    assert(scnt == 3u);
    uint64_t fp = fx_index_cache_fingerprint(inv, 3u);
    fx_port_lifecycle_cache_save(&st, scan, scnt, sha, fp);
    assert(g_cache_len == 64u + 3u * (uint32_t)sizeof(FxIndexCacheEntry));

    FxIndexCacheEntry *loaded = NULL; uint32_t lcnt = 0u;
    assert(fx_port_lifecycle_cache_load(&st, inv, 3u, sha, &loaded, &lcnt) == FX_OK);
    assert(lcnt == 3u);
    /* Cached try: DORMANT skipped (1), ON_DEMAND registered (1), RESIDENT proceeds (0) -> 0 opens for DORMANT+ON_DEMAND! */
    assert(fx_port_lifecycle_try_cached(&st, loaded, lcnt, 0u, &inv[0]) == 1);
    assert(fx_port_lifecycle_try_cached(&st, loaded, lcnt, 1u, &inv[1]) == 1);
    assert(fx_port_lifecycle_try_cached(&st, loaded, lcnt, 2u, &inv[2]) == 0);
    fx_port_release(loaded);

    /* Hydrate default-stack split: NATIVE gets {0,0}, SERVICES gets {NATIVE_DEFAULT, STACK_DEFAULT} (kills AM700) */
    FxIndexCacheEntry hyd_c[2];
    uint32_t hyd_n = 0u;
    FxDiscoveredModule nat_m, svc_m;
    memset(&nat_m, 0, sizeof(nat_m));
    memset(&svc_m, 0, sizeof(svc_m));
    strcpy(nat_m.id, "nat"); strcpy(nat_m.file, "nat.wlm");
    nat_m.bytes = 128u; nat_m.image_bytes = 4096u; nat_m.entry_abi = FX_MODULE_ENTRY_NATIVE;
    strcpy(svc_m.id, "svc"); strcpy(svc_m.file, "svc.wlm");
    svc_m.bytes = 192u; svc_m.image_bytes = 4096u; svc_m.entry_abi = FX_MODULE_ENTRY_SERVICES;
    fx_port_lifecycle_record_scan(hyd_c, &hyd_n, &nat_m, FX_MODULE_TIER_RESIDENT, 0u);
    fx_port_lifecycle_record_scan(hyd_c, &hyd_n, &svc_m, FX_MODULE_TIER_RESIDENT, 0u);
    assert(hyd_n == 2u);
    FxDiscoveredModule out_nat, out_svc;
    memset(&out_nat, 0, sizeof(out_nat)); strcpy(out_nat.file, "nat.wlm"); out_nat.bytes = 128u;
    memset(&out_svc, 0, sizeof(out_svc)); strcpy(out_svc.file, "svc.wlm"); out_svc.bytes = 192u;
    uint32_t h_tier = 99u, h_mask = 99u, h_bf = 99u;
    assert(fx_port_lifecycle_cache_hydrate(hyd_c, hyd_n, &out_nat, &h_tier, &h_mask, &h_bf) == 1);
    assert(out_nat.stacks.native_bytes == 0u && out_nat.stacks.user_bytes == 0u);
    assert(h_tier == FX_MODULE_TIER_RESIDENT && h_mask == 0u && h_bf == FX_INDEX_CACHE_FLAG_EARLY);
    assert(fx_port_lifecycle_cache_hydrate(hyd_c, hyd_n, &out_svc, &h_tier, &h_mask, &h_bf) == 1);
    assert(out_svc.stacks.native_bytes == FX_MODULE_NATIVE_STACK_DEFAULT && out_svc.stacks.user_bytes == FX_MODULE_STACK_DEFAULT);
    assert(h_bf == 0u);

    /* Corrupt 1 bit -> rejected fail-closed! */
    g_cache_file[80] ^= 0x01u;
    assert(fx_port_lifecycle_cache_load(&st, inv, 3u, sha, &loaded, &lcnt) == FX_EMPTY);
    g_cache_file[80] ^= 0x01u;
    /* File size change -> dir_fingerprint mismatch -> rejected fail-closed! */
    inv[1].bytes = 516u;
    assert(fx_port_lifecycle_cache_load(&st, inv, 3u, sha, &loaded, &lcnt) == FX_EMPTY);
    inv[1].bytes = 512u;
    /* Target SHA change -> rejected fail-closed! */
    sha[0] ^= 1u;
    assert(fx_port_lifecycle_cache_load(&st, inv, 3u, sha, &loaded, &lcnt) == FX_EMPTY);
    sha[0] ^= 1u;

    /* 2. ON_DEMAND fail-closed NVM guard latch + 20x USB trigger/leave cycles -> 1 RTOS task, 0 B retained RAM! */
    FxPortWorkerPool *pool = fx_port_ensure_worker_pool(&st);
    uint32_t baseline_allocs = atomic_load(&g_live_allocs);
    atomic_store(&g_nvm_latch_calls, 0u);
    atomic_store(&g_nvm_latch_rc, FX_IO);
    assert(fx_port_lifecycle_trigger(&st, FX_TRIGGER_USB_CONNECTED) == 0u);
    assert(atomic_load(&g_nvm_latch_calls) == 1u);
    assert(atomic_load(&g_live_allocs) == baseline_allocs);
    atomic_store(&g_nvm_latch_rc, FX_OK);
    for (uint32_t cycle = 0u; cycle < 20u; ++cycle) {
        assert(fx_port_lifecycle_trigger(&st, FX_TRIGGER_USB_CONNECTED) == 1u);
        assert(fx_port_lifecycle_leave(&st, FX_TRIGGER_USB_CONNECTED) == 1u);
        while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
        /* Wait for ondemand_on_reclaim to reset state to INACTIVE */
        while (fx_port_lifecycle_trigger(&st, 0u) != 0u) {}
        /* Every cycle returns to baseline_allocs (+1 on cycle 0 for pool's permanent 8 KiB shell_stack) */
        uint32_t expected_live = baseline_allocs + 1u;
        assert(atomic_load(&g_live_allocs) == expected_live);
    }
    assert(atomic_load(&g_nvm_latch_calls) == 21u);
    FxPortPoolStats pst;
    fx_port_pool_stats(pool, &pst);
    assert(pst.tasks_created == 1u && pst.jobs_completed == 20u && pst.jobs_reclaimed == 20u);
    assert(atomic_load(&g_task_creates) == 1u);

    /* 3. #320 Bug 1 regression: short (< 32 B) C-string literal "ok" in EL1 reclaim (0 OOB under ASan) */
    FxResident *res_arr[1] = { (FxResident *)(uintptr_t)0x1000u };
    FxPlatformOwner *own_arr[1] = { NULL };
    FxPortFinishedSlot fin_arr[1]; memset(fin_arr, 0, sizeof(fin_arr));
    st.residents = res_arr; st.owners = own_arr; st.finished = fin_arr; st.capacity = 1u;
    fx_port_lifecycle_try_reclaim_el1(&st, 0u, "ok");
    assert(atomic_load(&g_el1_reclaims) == 1u);
    assert(res_arr[0] == NULL && atomic_load(&fin_arr[0].ready) == 1u);
    assert(strcmp(fin_arr[0].id, "ok") == 0 && fin_arr[0].id[2] == '\0' && fin_arr[0].id[31] == '\0');

    /* 4. #320 Bug 2 regression: fast-finish worker must never wedge slot in ACTIVE */
    atomic_store(&g_fast_finish, 1u);
    for (uint32_t fc = 0u; fc < 10u; ++fc) {
        uint32_t got = 0u;
        for (uint32_t wait_i = 0u; wait_i < 200u && !got; ++wait_i) {
            got = fx_port_lifecycle_trigger(&st, FX_TRIGGER_USB_CONNECTED);
            if (!got) fx_port_task_delay_ticks(1u);
        }
        assert(got == 1u);
        while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
    }
    atomic_store(&g_fast_finish, 0u);
    /* Wait until fast-finish reclaim finishes resetting slot to INACTIVE */
    for (uint32_t wait_i = 0u; wait_i < 200u; ++wait_i) {
        if (fx_port_lifecycle_trigger(&st, FX_TRIGGER_USB_CONNECTED) == 1u) {
            assert(fx_port_lifecycle_leave(&st, FX_TRIGGER_USB_CONNECTED) == 1u);
            while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
            break;
        }
        fx_port_task_delay_ticks(1u);
    }
    fx_port_task_delay_ticks(5u);

    /* 4b. Persistent ON_DEMAND service survives finish, blocks duplicate re-trigger, and stops cleanly on shutdown */
    FxDiscoveredModule persist_mod; memset(&persist_mod, 0, sizeof(persist_mod));
    strcpy(persist_mod.id, "pnd"); strcpy(persist_mod.file, "pnd.wlm");
    persist_mod.bytes = 512u; persist_mod.image_bytes = 4096u;
    persist_mod.entry_abi = FX_MODULE_ENTRY_SERVICES; persist_mod.required = FX_SDK_QUERY; persist_mod.enabled = 1u;
    assert(fx_port_lifecycle_register_ondemand(&st, &persist_mod, FX_TRIGGER_VIDEO_MODE) == FX_OK);
    atomic_store(&g_fast_finish, 1u);
    atomic_store(&g_mark_persistent, 1u);
    uint32_t before_persist = atomic_load(&g_live_allocs);
    assert(fx_port_lifecycle_trigger(&st, FX_TRIGGER_VIDEO_MODE) == 1u);
    while (fx_port_pool_busy_count(pool) != 0u) fx_port_task_delay_ticks(1u);
    fx_port_task_delay_ticks(5u);
    atomic_store(&g_mark_persistent, 0u);
    atomic_store(&g_fast_finish, 0u);
    /* Retained persistent service MUST keep svc + binding.metadata row live (+2 allocs) and block duplicate launch */
    assert(atomic_load(&g_live_allocs) == before_persist + 2u);
    assert(fx_port_lifecycle_trigger(&st, FX_TRIGGER_VIDEO_MODE) == 0u);
    /* Shutdown stop_retained must poll until service quiesces (1 BUSY -> 0 OK) */
    atomic_store(&g_retained_stop_calls, 0u);
    atomic_store(&g_retained_stop_busy_left, 1u);
    assert(fx_port_lifecycle_stop_retained(&st) == 1);
    assert(fx_port_lifecycle_stop_retained(&st) == 0);
    assert(atomic_load(&g_retained_stop_calls) == 2u);
    assert(g_last_retained_svc != NULL);
    /* Wait for clean shutdown BEFORE releasing retained_svc so no later stop_retained sees a freed pointer */
    FxPortServices *teardown_retained = g_last_retained_svc;
    g_last_retained_svc = NULL;

    /* 5. #320 Bug 3 regression: submit-fail concurrent with fx_port_lifecycle_leave() (Dekker drain, 0 UAF/leak) */
    fx_port_pool_shutdown(pool);
    for (uint32_t i = 0u; i < atomic_load(&g_tc); ++i)
        assert(pthread_join(g_threads[i], NULL) == 0);
    pthread_t hammer;
    atomic_store(&g_hammer_stop, 0u);
    assert(pthread_create(&hammer, NULL, leave_hammer_fn, &st) == 0);
    for (uint32_t tries = 0u; tries < 20u; ++tries)
        assert(fx_port_lifecycle_trigger(&st, FX_TRIGGER_USB_CONNECTED) == 0u);
    atomic_store_explicit(&g_hammer_stop, 1u, memory_order_release);
    assert(pthread_join(hammer, NULL) == 0);

    fx_port_lifecycle_shutdown(&st);
    fx_port_pool_destroy(pool);
    fx_port_release(atomic_load(&st.lifecycle_ctrl));
    /* Release retained service allocation AFTER lifecycle_ctrl is released so no dangling slot pointer ever exists */
    (void)fx_account_release(&teardown_retained->accounting.allocation, sizeof(*teardown_retained), 1u, 1u);
    fx_platform_destroy(&teardown_retained->platform);
    assert(fx_account_destroy(&teardown_retained->accounting.state) == FX_OK);
    fx_port_release(teardown_retained);
    assert(atomic_load(&g_live_allocs) == 0u);
    puts("SLICE_63A2_INDEX_FXC_AND_ONDEMAND_20_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-s63a2-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 's63a2.c'
            exe = td / 's63a2.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-pthread', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-Wl,--gc-sections',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/module_index_cache.c'),
                to_runner_path(ROOT / 'src/platform/common/port_lifecycle_tier.c'),
                to_runner_path(ROOT / 'src/platform/common/port_worker_pool.c'),
                to_runner_path(ROOT / 'src/worker_wait.c'),
                to_runner_path(ROOT / 'src/capacity.c'),
                to_runner_path(ROOT / 'src/accounting.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_63A2_INDEX_FXC_AND_ONDEMAND_20_PASS', ran.stdout)

    def test_08_slice63b_cli_lifecycle_roundtrip_and_sdk_export(self) -> None:
        """Slice 6.3b: CLI --lifecycle-tier/--trigger-mask roundtrip across Python, C preflight, and exported SDK."""
        import json
        import shutil
        import struct
        import subprocess
        import sys
        from _native_runner import default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        sys.path.insert(0, str(ROOT / 'host'))
        import export_sdk
        import module_header as mh
        import pack_module as pm
        import platform_profiles as pp

        # 1. Parser contract (names, ints, hex, comma-separated, fail-closed rejections)
        self.assertEqual(mh.parse_lifecycle_tier('resident'), 0)
        self.assertEqual(mh.parse_lifecycle_tier('oneshot'), 1)
        self.assertEqual(mh.parse_lifecycle_tier('on-demand'), 2)
        self.assertEqual(mh.parse_lifecycle_tier('on_demand'), 2)
        self.assertEqual(mh.parse_lifecycle_tier('dormant'), 3)
        for bad_t in (-1, 4, 'bogus', True):
            with self.assertRaises(ValueError):
                mh.parse_lifecycle_tier(bad_t)
        self.assertEqual(mh.parse_trigger_mask('0'), 0)
        self.assertEqual(mh.parse_trigger_mask('none'), 0)
        self.assertEqual(mh.parse_trigger_mask('0x9'), 0x9)
        self.assertEqual(mh.parse_trigger_mask('menu-open,usb-connected'), 0x9)
        self.assertEqual(mh.parse_trigger_mask('live_view,photo_mode'), 0x12)
        for bad_m in (-1, 0x20, '0x20', 'bad-trigger', True):
            with self.assertRaises(ValueError):
                mh.parse_trigger_mask(bad_m)

        # 2. Backward-compatible default vs extended lifecycle packing via pack_nor_module + validate_package
        fw = bytes.fromhex(pp.PROFILES['zr-c110']['module_identity'])
        wlm_default = pm.pack_nor_module(fw, [{'path': 'demo.nor', 'optional': True}])
        v_def = mh.validate_package(wlm_default, fw)
        self.assertEqual(v_def['header_bytes'], 128)
        self.assertEqual(v_def['header_flags'], 0)
        self.assertEqual(v_def['lifecycle_tier'], 0)
        self.assertEqual(v_def['lifecycle_tier_name'], 'resident')
        self.assertEqual(v_def['trigger_mask'], 0)

        wlm_ondemand = pm.pack_nor_module(
            fw, [{'path': 'demo.nor', 'optional': True}],
            lifecycle_tier='on-demand', trigger_mask='menu-open,usb-connected',
        )
        v_od = mh.validate_package(wlm_ondemand, fw)
        self.assertEqual(v_od['header_bytes'], mh.HEADER_EXT_LIFECYCLE)
        self.assertTrue(v_od['header_flags'] & mh.HEADER_FLAG_LIFECYCLE)
        self.assertEqual(v_od['lifecycle_tier'], 2)
        self.assertEqual(v_od['lifecycle_tier_name'], 'on-demand')
        self.assertEqual(v_od['trigger_mask'], 0x9)

        with self.assertRaises(ValueError):
            pm.pack_nor_module(fw, [{'path': 'demo.nor'}], lifecycle_tier='resident', trigger_mask='menu-open')

        # 3. fenestra.py nor-module CLI roundtrip + negative CLI rejection + C preflight cross-check
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(prefix='fx-s63b-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            out_wlm = td / 'od_nor.wlm'
            cli = subprocess.run([
                sys.executable, str(ROOT / 'fenestra.py'), 'nor-module',
                '--target', 'zr-c110', '--nor', 'demo.nor', '--optional',
                '--lifecycle-tier', 'on-demand', '--trigger-mask', 'menu-open,usb-connected',
                '--output', str(out_wlm),
            ], capture_output=True, text=True, check=True, timeout=60)
            rep = json.loads(cli.stdout)
            self.assertEqual(rep['lifecycle_tier'], 'on-demand')
            self.assertEqual(rep['trigger_mask'], 0x9)
            raw_wlm = out_wlm.read_bytes()
            self.assertEqual(raw_wlm, wlm_ondemand)

            bad_cli = subprocess.run([
                sys.executable, str(ROOT / 'fenestra.py'), 'nor-module',
                '--target', 'zr-c110', '--nor', 'demo.nor',
                '--lifecycle-tier', 'oneshot', '--trigger-mask', 'menu-open',
                '--output', str(td / 'bad.wlm'),
            ], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(bad_cli.returncode, 0)

            # Export standalone SDK and verify fenestra_module_lifecycle.h is included & self-contained
            sdk_dir = td / 'sdk'
            sdk_manifest = export_sdk.export(sdk_dir)
            sdk_paths = {row['path'] for row in sdk_manifest['files']}
            self.assertIn('include/fenestra_module_lifecycle.h', sdk_paths)

            # Cross-check Python-emitted .wlm against real C fx_module_preflight_metadata + exported SDK header
            c_harness = td / 'check_wlm.c'
            c_exe = td / 'check_wlm.elf'
            fw_c = ', '.join(f'0x{b:02x}u' for b in fw)
            c_harness.write_text(
                f"""#include "fenestra_module_lifecycle.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {{
    assert(argc == 2);
    FILE *f = fopen(argv[1], "rb"); assert(f);
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    assert(sz > 0);
    uint8_t *buf = malloc((size_t)sz); assert(buf);
    assert(fread(buf, 1, (size_t)sz, f) == (size_t)sz); fclose(f);
    static const uint8_t fw[32] = {{ {fw_c} }};
    FxModule meta;
    assert(fx_module_preflight_metadata(buf, (uint32_t)sz, (uint64_t)sz, fw, 0xffffffffu, &meta, NULL) == FX_OK);
    uint32_t mask = 0u;
    assert(fx_module_header_lifecycle(buf, (uint32_t)sz, &mask) == FX_MODULE_TIER_ON_DEMAND);
    assert(mask == (FX_TRIGGER_MENU_OPEN | FX_TRIGGER_USB_CONNECTED));
    free(buf);
    puts("SLICE_63B_C_PREFLIGHT_PASS");
    return 0;
}}
""",
                encoding='ascii',
                newline='\n',
            )
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                '-I', to_runner_path(sdk_dir / 'include'),
                to_runner_path(c_harness),
                to_runner_path(ROOT / 'src/module.c'),
                to_runner_path(ROOT / 'src/sha256.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(c_exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([to_runner_path(c_exe), to_runner_path(out_wlm)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('SLICE_63B_C_PREFLIGHT_PASS', ran.stdout)

            # 4. If clang + ld.lld are available on host, also verify fenestra.py module end-to-end build!
            if shutil.which('clang') and shutil.which('ld.lld'):
                mod_src = td / 'tiny_od.c'
                mod_src.write_text(
                    '#include "fenestra_module_lifecycle.h"\n'
                    'int fenestra_module_entry(void *ctx) { (void)ctx; return 0; }\n',
                    encoding='ascii',
                    newline='\n',
                )
                mod_out = td / 'mod_build'
                mcli = subprocess.run([
                    sys.executable, str(ROOT / 'fenestra.py'), 'module',
                    str(mod_src), '--id', 'tiny_od', '--portable',
                    '--lifecycle-tier', 'on-demand', '--trigger-mask', 'menu-open,usb-connected',
                    '--output-dir', str(mod_out),
                ], capture_output=True, text=True, check=True, timeout=60)
                mrep = json.loads(mcli.stdout)
                self.assertEqual(mrep['modules'][0]['lifecycle_tier'], 'on-demand')
                self.assertEqual(mrep['modules'][0]['trigger_mask'], 0x9)
                self.assertEqual(mrep['preflight']['lifecycle_tier'], 2)
                self.assertEqual(mrep['preflight']['trigger_mask'], 0x9)
                self.assertEqual(mrep['preflight']['header_bytes'], mh.HEADER_EXT_LIFECYCLE)

    def test_09_reclaimed_fault_telemetry_and_loaded_state(self) -> None:
        """BUG-1/BUG-3 regression: FxPortFinishedSlot retains fault/exec telemetry while ready==2 keeps module_loaded==0."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path

        ensure_gcc_ready(self)
        harness = r"""
#include "port_state.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static FxPortState g_state;
static FxPortModuleWorker *g_workers[4];
static FxPortServices *g_services[4];
static FxResident *g_residents[4];
static FxPlatformOwner *g_owners[4];
static FxPortFinishedSlot g_finished[4];
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortServicesV4 g_svc_v4;

static FxPortExecContext g_ctx_ok, g_ctx_fault;
struct FxPortModuleWorker { FxPortExecContext *ctx; uint32_t img_sz, pkg_sz, eoff; };
static struct FxPortModuleWorker g_w_ok, g_w_fault;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc_v4; }
uintptr_t fx_card_port_state_get(void) { return (uintptr_t)&g_state; }
uintptr_t fx_card_port_state_publish(uintptr_t v) { return v; }
int fx_card_port_nvm_on_latch(void) { return FX_OK; }
void *fx_core_subsys(FxCoreRuntime *rt, uint32_t id) { (void)rt; (void)id; return NULL; }
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; (void)o; return NULL; }
void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }
void fx_core_image_bounds(FxImageBounds *out) { if (out) memset(out, 0, sizeof(*out)); }
FxModuleBus *fx_core_module_bus(void) { return NULL; }
void fx_observation_init(FxObservation *o) { (void)o; }
void fx_startup_service_init(FxStartupService *s, uint32_t id, FxStartupBackend b) { (void)s;(void)id;(void)b; }
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return NULL; }
FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *f) { (void)io;(void)f; return FX_OK; }
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *s, const void *p, uintptr_t n) { (void)r;(void)s;(void)p;(void)n; return FX_OK; }
void fx_port_ptp_init(FxPtp *p) { (void)p; }
FxResult fx_port_start_modules(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_health(void *c) { (void)c; return FX_OK; }
FxResult fx_port_startup_stop(void *c, uint32_t ep) { (void)c;(void)ep; return FX_OK; }
uint64_t fx_port_startup_token(void *c) { (void)c; return 1u; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *c) { (void)c; return (FxFileObserver){0}; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t p) { (void)r;(void)p; return 0; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return NULL; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return NULL; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
void fx_worker_wait_signal(void *w) { (void)w; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) {
    return (w && w->ctx) ? &w->ctx->diagnostics : NULL;
}
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) {
    if (!w || !w->img_sz) return 0;
    if (st) *st = (const uint8_t *)0x1000u;
    if (sz) *sz = w->img_sz;
    if (eo) *eo = w->eoff;
    if (pb) *pb = w->pkg_sz;
    return 1;
}
static uint32_t g_stop_calls = 0u;
static FxResult g_stop_ret = FX_OK;
static int g_scene_needs = 0;
FxResult fx_port_service_stop(void *ctx, uint32_t panic) { (void)ctx; assert(panic == 0u); ++g_stop_calls; return g_stop_ret; }
void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return g_scene_needs; }

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    g_hal.menu.state_magic = UINT32_C(0x46585053);
    g_board.ddr_min = 1u; g_board.ddr_max = UINTPTR_MAX - 65536u;
    g_svc_v4.hal = &g_hal; g_svc_v4.board = &g_board;
    g_state.magic = g_hal.menu.state_magic;
    atomic_store(&g_state.installed, 1u);
    atomic_store(&g_state.phase, 2u);
    atomic_store(&g_state.modules, 2u);
    g_state.capacity = 4u;
    g_state.workers = g_workers; g_state.services = g_services;
    g_state.residents = g_residents; g_state.owners = g_owners;
    g_state.finished = g_finished;

    /* Slot 0: FINISHED EL0 module with execution telemetry -> ready == 1, loaded == 1 */
    memset(&g_ctx_ok, 0, sizeof(g_ctx_ok));
    g_ctx_ok.diagnostics.invocations = 4u;
    g_ctx_ok.diagnostics.context_checks = 4u;
    g_ctx_ok.user_entries = 3u;
    g_ctx_ok.user_exits = 3u;
    g_ctx_ok.continuation[35] = 7u;
    g_w_ok = (struct FxPortModuleWorker){ &g_ctx_ok, 8192u, 1024u, 64u };
    fx_port_finished_record(&g_state, 0u, &g_w_ok, "nor_mod", FX_PORT_WORKER_FINISHED, FX_OK);
    assert(atomic_load(&g_finished[0].ready) == 1u);
    assert(g_finished[0].el0_entries == 3u && g_finished[0].el0_exits == 3u && g_finished[0].hw_irq == 7u);
    assert(g_finished[0].mod_bytes == 8192u && g_finished[0].pkg_bytes == 1024u && g_finished[0].entry_offset == 64u);
    assert(fx_port_module_loaded("nor_mod") == 1u);

    /* Slot 1: FAULTED EL0 module -> ready == 2 (telemetry retained, loaded == 0!) */
    memset(&g_ctx_fault, 0, sizeof(g_ctx_fault));
    g_ctx_fault.diagnostics.faults = 1u;
    g_ctx_fault.diagnostics.esr = (UINT64_C(0x24) << 26u) | 0x7u;
    g_ctx_fault.diagnostics.far = UINT64_C(0x401ff000);
    g_ctx_fault.user_entries = 1u;
    g_w_fault = (struct FxPortModuleWorker){ &g_ctx_fault, 0u, 0u, 0u };
    fx_port_finished_record(&g_state, 1u, &g_w_fault, "el0_dabort", FX_PORT_WORKER_FAULT, FX_INTEGRITY);
    assert(atomic_load(&g_finished[1].ready) == 2u);
    assert(g_finished[1].faults == 1u && g_finished[1].far == UINT64_C(0x401ff000));
    assert((g_finished[1].esr >> 26u) == 0x24u);
    assert(fx_port_module_loaded("el0_dabort") == 0u);

    /* Retained service shutdown helper: retries on FX_BUSY / active scene, completes on FX_OK */
    FxPortServices svc; memset(&svc, 0, sizeof(svc));
    g_stop_ret = FX_BUSY; g_scene_needs = 0;
    assert(fx_port_stop_retained_service(&svc) == 1);
    g_stop_ret = FX_OK; g_scene_needs = 1;
    assert(fx_port_stop_retained_service(&svc) == 1);
    g_stop_ret = FX_OK; g_scene_needs = 0;
    assert(fx_port_stop_retained_service(&svc) == 0);
    assert(g_stop_calls == 3u);

    puts("BUG123_RETAINED_TELEMETRY_AND_STOP_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-b123-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 'b123.c'
            exe = td / 'b123.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-DFX_UNIVERSAL_CORE=1',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_state.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('BUG123_RETAINED_TELEMETRY_AND_STOP_PASS', ran.stdout)

    def test_10_nvm_post_boot_replay_gate_shutdown_abort_and_stop_state_tsan(self) -> None:
        """High-1 & Medium-1 regression: post-boot_settled NVM RAM replay suppression,
        immediate shutdown abort on FX_BUSY latch spin, and TSan stop_state ordering."""
        from _native_runner import (
            asan_exec_prefix, default_tmp_root, ensure_gcc_ready, ensure_tsan_ready,
            run_cmd, to_runner_path, tsan_exec_prefix,
        )

        ensure_gcc_ready(self)
        ensure_tsan_ready(self)
        nvm_harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port_state.h"
#include "internal/core_runtime_internal.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "internal/nvm_virtual_codec.h"
#include "fenestra_startup_service.h"
#include "fenestra_worker_wait.h"
#include "fenestra_capacity.h"

static FxPortState g_state;
static FxCoreRuntime g_rt;
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortNvmSpec g_nvm_spec;
static FxPortServicesV4 g_svc;
static FxNvmVirtualStore g_store;
static uint32_t g_delay_calls = 0u;
static uint8_t g_ram_buf[64];
static uint8_t g_card_rec[FX_NVM_VIRTUAL_HEADER_BYTES + 64u];
static uint32_t g_card_rec_len = 0u;
static uint32_t g_open_pos = 0u;
static int g_dir_step = 0;

static void *h_alloc(uint32_t b, uint32_t a) { (void)a; return calloc(1u, b ? b : 1u); }
static void h_free(void *p) { free(p); }
static int32_t h_delay(uint32_t t) { (void)t; ++g_delay_calls; return 0; }
static int32_t h_open(const char *path, uint32_t fl, uint32_t attr) {
    (void)fl; (void)attr;
    if (path && strstr(path, "B_01.0")) { g_open_pos = 0u; return 7; }
    return -1;
}
static uint32_t h_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    if (fd != 7) { *got = 0u; return 1u; }
    uint32_t rem = g_open_pos < g_card_rec_len ? g_card_rec_len - g_open_pos : 0u;
    uint32_t take = rem < n ? rem : n;
    if (take) memcpy(buf, g_card_rec + g_open_pos, take);
    g_open_pos += take;
    *got = take;
    return 0u;
}
static uint32_t h_write(int32_t fd, const void *buf, uint32_t n, uint32_t *done, void *r) {
    (void)fd; (void)buf; (void)r; *done = n; return 0u;
}
static uint32_t h_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t h_unlink(const char *p) { (void)p; return 0u; }
static uint32_t h_mkdir(const char *p) { (void)p; return 0u; }
static uint32_t s_dir_open(const char *p, int32_t *fd) { (void)p; g_dir_step = 0; *fd = 3; return 0u; }
static uint32_t s_dir_next(int32_t fd, char out[64]) {
    (void)fd;
    if (g_dir_step > 0) return 1u;
    ++g_dir_step;
    memcpy(out, "B_01.0", 7u);
    return 0u;
}
static uint32_t s_dir_close(int32_t fd) { (void)fd; return 0u; }
static uint64_t h_now_ms(void) { return 1000u; }

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
FxPortState *fx_card_port_state_get(void) { return &g_state; }
FxNvmVirtualStore *fx_core_nvm_store(void) { return &g_store; }
void *fx_core_subsys(FxCoreRuntime *rt, uint32_t kind) {
    if (!rt) return NULL;
    if (kind == FX_CORE_SUB_STARTUP) return &rt->startup;
    return NULL;
}
void fx_core_port_state_set(FxPortState *s) { (void)s; }
const FxPlatform *fx_platform_target(void) { return NULL; }
/* fx_worker_wait_signal provided by linked src/worker_wait.c */
int fx_resident_request_stop_edge(FxResident *r, uint32_t p) { (void)r;(void)p; return 0; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return ""; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c; (void)p; return FX_OK; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }

extern int fx_port_nvm_allow_ram_replay(void);
extern int fx_port_nvm_shutting_down(void);
extern int fx_card_port_nvm_on_latch(void);

static int test_ram_writable(uintptr_t addr, uint32_t bytes) {
    (void)addr; (void)bytes;
    return fx_port_nvm_allow_ram_replay();
}

static int32_t ww_ev_create(const uint32_t *cfg) { (void)cfg; return 77; }
static int32_t ww_ev_set(int32_t id, uint32_t bits) { (void)id; (void)bits; return 0; }
static int32_t ww_ev_clear(int32_t id, uint32_t mask) { (void)id; (void)mask; return 0; }
static int32_t ww_ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t to) {
    (void)id; (void)pat; (void)mode; (void)to; if (out) *out = 1u; return -50;
}
static int32_t ww_is_irq(void) { return 0; }

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_rt, 0, sizeof(g_rt));
    memset(&g_hal, 0, sizeof(g_hal));
    memset(&g_board, 0, sizeof(g_board));
    memset(&g_nvm_spec, 0, sizeof(g_nvm_spec));
    memset(&g_svc, 0, sizeof(g_svc));
    memset(&g_store, 0, sizeof(g_store));
    g_hal.menu.state_magic = UINT32_C(0x46585053);
    g_state.magic = g_hal.menu.state_magic;
    atomic_store(&g_state.installed, 1u);
    g_state.runtime = &g_rt;

    static const FxNvmReplaySpec rspec[1] = { { 1u, 64u, (uintptr_t)g_ram_buf } };
    static const uint64_t masks[1] = { 2u };
    uint8_t sha[32]; memset(sha, 0xA5, sizeof(sha));
    uint8_t payload[64]; memset(payload, 0x42, sizeof(payload));
    FxNvmRecordHeader hdr;
    fxi_nvm_encode_header(&hdr, 1u, 5u, 0u, sha, payload, 64u);
    g_card_rec_len = (uint32_t)sizeof(g_card_rec);
    memcpy(g_card_rec, &hdr, sizeof(hdr));
    memcpy(g_card_rec + sizeof(hdr), payload, 64u);

    g_nvm_spec.masks = masks; g_nvm_spec.mask_words = 1u;
    g_nvm_spec.replay_specs = rspec; g_nvm_spec.replay_count = 1u;
    g_nvm_spec.allocate = (uintptr_t)h_alloc; g_nvm_spec.release = (uintptr_t)h_free;
    g_nvm_spec.open = (uintptr_t)h_open; g_nvm_spec.read = (uintptr_t)h_read;
    g_nvm_spec.write = (uintptr_t)h_write; g_nvm_spec.close = (uintptr_t)h_close;
    g_nvm_spec.unlink = (uintptr_t)h_unlink; g_nvm_spec.mkdir = (uintptr_t)h_mkdir;
    g_nvm_spec.task_delay = (uintptr_t)h_delay; g_nvm_spec.boot_drive = 'A';
    memcpy(g_nvm_spec.tag6, "606D61", 7u);
    memcpy(g_nvm_spec.target_sha256, sha, 32u);

    g_board.boot_drive = 'A';
    g_board.ddr_min = 1u; g_board.ddr_max = UINTPTR_MAX - 65536u;
    g_board.task_delay = (uintptr_t)h_delay;
    g_svc.abi = FX_PORT_SERVICES_ABI; g_svc.bytes = sizeof(g_svc);
    g_svc.hal = &g_hal; g_svc.board = &g_board; g_svc.nvm = &g_nvm_spec;

    /* 1. Post-boot_settled (boot_settled==1): live PreparePhase RAM MUST NOT be overwritten! */
    atomic_store_explicit(&g_state.boot_settled, 1u, memory_order_release);
    assert(fx_port_nvm_allow_ram_replay() == 0);
    memset(g_ram_buf, 0x99, sizeof(g_ram_buf));
    FxNvmVirtualIO io = {
        h_alloc, h_free, h_open, h_read, h_write, h_close, h_unlink, h_mkdir,
        h_now_ms, test_ram_writable, 'A', "606D61", {0}
    };
    memcpy(io.target_sha256, sha, 32u);
    FxNvmVirtualDirScan dscan = { s_dir_open, s_dir_next, s_dir_close };
    assert(fx_nvm_virtual_activate_scanned(&g_store, &io, &dscan, rspec, 1u) == FX_OK);
    for (uint32_t i = 0u; i < 64u; ++i) assert(g_ram_buf[i] == 0x99u);
    assert(g_store.slot_count == 1u && g_store.slots[0].valid == 1u && (g_store.slots[0].replayed & 1u) == 0u);
    uint8_t rd[64] = {0};
    assert(fx_nvm_virtual_read(&g_store, 1u, rd, 64u) == 1 && rd[0] == 0x42u && rd[63] == 0x42u);
    free(g_store.slots[0].data);

    /* 2. Early boot (boot_settled==0): PreparePhase RAM replay IS allowed and restores 0x42! */
    memset(&g_store, 0, sizeof(g_store));
    atomic_store_explicit(&g_state.boot_settled, 0u, memory_order_release);
    assert(fx_port_nvm_allow_ram_replay() == 1);
    memset(g_ram_buf, 0x99, sizeof(g_ram_buf));
    assert(fx_nvm_virtual_activate_scanned(&g_store, &io, &dscan, rspec, 1u) == FX_OK);
    for (uint32_t i = 0u; i < 64u; ++i) assert(g_ram_buf[i] == 0x42u);
    assert(g_store.slot_count == 1u && (g_store.slots[0].replayed & 1u) == 1u);
    free(g_store.slots[0].data);

    /* 2b. Timeout/error exit from wait_boot_ready() sets nvm_replay_closed==1 even while boot_settled==0:
     *     live PreparePhase RAM replay MUST still be suppressed! */
    memset(&g_store, 0, sizeof(g_store));
    atomic_store_explicit(&g_state.boot_settled, 0u, memory_order_release);
    atomic_store_explicit(&g_state.nvm_replay_closed, 1u, memory_order_release);
    assert(fx_port_nvm_allow_ram_replay() == 0);
    memset(g_ram_buf, 0x99, sizeof(g_ram_buf));
    assert(fx_nvm_virtual_activate_scanned(&g_store, &io, &dscan, rspec, 1u) == FX_OK);
    for (uint32_t i = 0u; i < 64u; ++i) assert(g_ram_buf[i] == 0x99u);
    assert(g_store.slot_count == 1u && (g_store.slots[0].replayed & 1u) == 0u);
    free(g_store.slots[0].data);
    atomic_store_explicit(&g_state.nvm_replay_closed, 0u, memory_order_release);

    /* 3. Shutdown abort in BOTH fx_card_port_nvm_on_latch() and fx_port_nvm_guard_latch():
     *    active == FX_NVM_INIT_BIT (4u) returns FX_BUSY, shutdown aborts with 0 delay ticks burned! */
    memset(&g_store, 0, sizeof(g_store));
    atomic_store_explicit(&g_store.active, 4u, memory_order_release); /* FX_NVM_INIT_BIT */
    atomic_store_explicit(&g_rt.startup.shutdown_epoch, (1u << 2u) | 1u, memory_order_release);
    assert(fx_port_nvm_shutting_down() == 1);
    g_delay_calls = 0u;
    assert(fx_card_port_nvm_on_latch() == (int)FX_STATE);
    assert(g_delay_calls == 0u);
    atomic_store_explicit(&g_state.nvm_guard_latched, 2u, memory_order_release);
    assert(fx_port_nvm_guard_latch() == FX_STATE);
    assert(g_delay_calls == 0u);
    /* Already latched (1u) still succeeds even during shutdown */
    atomic_store_explicit(&g_state.nvm_guard_latched, 1u, memory_order_release);
    assert(fx_port_nvm_guard_latch() == FX_OK);

    /* 4. FxWorkerWait retroactive rtos.events capacity claim when event_capacity is bound after event creation: */
    static FxWorkerWait ww;
    memset(&ww, 0, sizeof(ww));
    const FxNamedBinding ww_binds[] = {
        { .name = "rtos.event.create", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_ev_create },
        { .name = "rtos.event.set", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_ev_set },
        { .name = "rtos.event.set-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_ev_set },
        { .name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_ev_clear },
        { .name = "rtos.event.wait", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_ev_wait },
        { .name = "rtos.context.is-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uint64_t)(uintptr_t)ww_is_irq },
    };
    FxPlatform ww_plat = { .bindings = ww_binds, .count = (uint32_t)(sizeof(ww_binds) / sizeof(ww_binds[0])) };
    assert(fx_worker_wait_init(&ww, &ww_plat, 10u) == FX_OK);
    uint32_t ww_exp = 0u;
    assert(fx_worker_wait_step(&ww, fx_worker_wait_ticket(&ww), 5u, &ww_exp) == FX_OK && ww_exp == 1u);
    assert(atomic_load_explicit(&ww.event, memory_order_acquire) == 77 && ww.event_claim.domain == NULL);
    static FxCapacityRegistry ev_reg;
    static FxCapacityDomain ev_dom;
    memset(&ev_reg, 0, sizeof(ev_reg));
    memset(&ev_dom, 0, sizeof(ev_dom));
    atomic_store_explicit(&ev_reg.ready, 1u, memory_order_release);
    ev_dom.registry = &ev_reg;
    ev_dom.limit = 64u;
    ww.event_capacity = &ev_dom;
    assert(fx_worker_wait_step(&ww, fx_worker_wait_ticket(&ww), 5u, &ww_exp) == FX_OK && ww_exp == 1u);
    assert(ww.event_claim.domain == &ev_dom && atomic_load(&ev_dom.used) == 1u && atomic_load(&ev_dom.retained) == 1u);
    assert(fx_worker_wait_step(&ww, fx_worker_wait_ticket(&ww), 5u, &ww_exp) == FX_OK);
    assert(atomic_load(&ev_dom.used) == 1u && atomic_load(&ev_dom.retained) == 1u);

    puts("NVM_REPLAY_GATE_AND_SD_ABORT_PASS");
    return 0;
}
"""
        tsan_harness = r"""
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "fenestra_services.h"

static FxServiceOwner g_svc;
static _Atomic uint32_t g_phase = 0u; /* mimics w->phase (FX_PORT_WORKER_FAULT == 4u) */
static _Atomic int g_in_stop = 0;
static _Atomic int g_stop_done = 0;
static _Atomic uint32_t g_busy_left = 0u;
static _Atomic int g_stop_reader = 0;
static _Atomic uint32_t g_polls = 0u;

static FxResult mock_backend_stop(void *ctx, uint32_t panic) {
    (void)ctx; assert(panic == 1u);
    atomic_store_explicit(&g_in_stop, 1, memory_order_release);
    sched_yield();
    uint32_t rem = atomic_load_explicit(&g_busy_left, memory_order_acquire);
    if (rem > 0u) {
        atomic_store_explicit(&g_busy_left, rem - 1u, memory_order_release);
        atomic_store_explicit(&g_in_stop, 0, memory_order_release);
        return FX_BUSY;
    }
    atomic_store_explicit(&g_stop_done, 1, memory_order_release);
    atomic_store_explicit(&g_in_stop, 0, memory_order_release);
    return FX_OK;
}

static int quiesced_check(void) {
    uint32_t ph = atomic_load_explicit(&g_phase, memory_order_acquire);
    return ph == 4u && __atomic_load_n(&g_svc.stop_state, __ATOMIC_ACQUIRE) != FX_SERVICE_STOP_FAULT_PENDING;
}

static void *reader_fn(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop_reader, memory_order_acquire)) {
        int q = quiesced_check();
        if (q) {
            /* Must NEVER report quiesced before backend.stop returned FX_OK! */
            assert(atomic_load_explicit(&g_stop_done, memory_order_acquire) == 1);
            assert(atomic_load_explicit(&g_in_stop, memory_order_acquire) == 0);
        }
        atomic_fetch_add_explicit(&g_polls, 1u, memory_order_relaxed);
        sched_yield();
    }
    return NULL;
}

int main(void) {
    FxServiceBackend be = { NULL, NULL, mock_backend_stop };
    for (uint32_t round = 0u; round < 150u; ++round) {
        fx_service_init(&g_svc, 1u, round + 1u, FX_SDK_QUERY, be);
        atomic_store_explicit(&g_phase, 0u, memory_order_release);
        atomic_store_explicit(&g_in_stop, 0, memory_order_release);
        atomic_store_explicit(&g_stop_done, 0, memory_order_release);
        atomic_store_explicit(&g_busy_left, 2u, memory_order_release);
        atomic_store_explicit(&g_stop_reader, 0, memory_order_release);
        pthread_t th;
        assert(pthread_create(&th, NULL, reader_fn, NULL) == 0);
        fx_service_fault(&g_svc);
        atomic_store_explicit(&g_phase, 4u, memory_order_release);
        while (__atomic_load_n(&g_svc.stop_state, __ATOMIC_ACQUIRE) == FX_SERVICE_STOP_FAULT_PENDING) {
            fx_service_fault_poll(&g_svc);
            sched_yield();
        }
        assert(quiesced_check() == 1);
        atomic_store_explicit(&g_stop_reader, 1, memory_order_release);
        assert(pthread_join(th, NULL) == 0);
    }
    assert(atomic_load(&g_polls) > 0u);
    puts("STOP_STATE_TSAN_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-nvm-stop-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            nsrc = td / 'nvm_gate.c'
            nexe = td / 'nvm_gate.elf'
            nsrc.write_text(nvm_harness, encoding='ascii', newline='\n')
            comp1 = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                '-DFX_UNIVERSAL_CORE=1',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(nsrc),
                to_runner_path(ROOT / 'src/platform/common/port_state.c'),
                to_runner_path(ROOT / 'src/platform/common/port_nvm_guard_glue.c'),
                to_runner_path(ROOT / 'src/nvm_guard.c'),
                to_runner_path(ROOT / 'src/nvm_virtual.c'),
                to_runner_path(ROOT / 'src/nvm_virtual_codec.c'),
                to_runner_path(ROOT / 'src/worker_wait.c'),
                to_runner_path(ROOT / 'src/capacity.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(nexe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp1.returncode, 0, f'nvm compile failed:\n{comp1.stdout}\n{comp1.stderr}')
            ran1 = run_cmd([*asan_exec_prefix(), to_runner_path(nexe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran1.returncode, 0, f'nvm run failed:\n{ran1.stdout}\n{ran1.stderr}')
            self.assertIn('NVM_REPLAY_GATE_AND_SD_ABORT_PASS', ran1.stdout)

            tsrc = td / 'stop_tsan.c'
            texe = td / 'stop_tsan.elf'
            tsrc.write_text(tsan_harness, encoding='ascii', newline='\n')
            comp2 = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-pthread', '-Wall', '-Wextra', '-Werror',
                '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                '-fsanitize=thread', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(tsrc),
                to_runner_path(ROOT / 'src/services.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(texe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp2.returncode, 0, f'tsan compile failed:\n{comp2.stdout}\n{comp2.stderr}')
            ran2 = run_cmd([*tsan_exec_prefix(), to_runner_path(texe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran2.returncode, 0, f'tsan run failed:\n{ran2.stdout}\n{ran2.stderr}')
            self.assertIn('STOP_STATE_TSAN_PASS', ran2.stdout)


if __name__ == '__main__':
    unittest.main()
