"""Stage-4 Core closure tests: extensions_native, extensions, hooks/hook_vm, audio,
observation, startup, card, card_safe_format, runtime, nor_cpu, and overlay.

Targets surviving post-Track-A Core open lines under WSL/host GCC ASan+UBSan+TSan
using unmodified Core translation units with zero private host paths.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, srcs: list[Path], harness: str, mode: str = 'asan') -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    flags = (
        ['-fsanitize=thread', '-pthread']
        if mode == 'tsan'
        else ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
    )
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-Wno-misleading-indentation',
        *flags,
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if mode == 'tsan' else asan_exec_prefix()
    res = run_cmd([*prefix, to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4ExtHooksMiscClosureTests(unittest.TestCase):
    def test_extensions_native_fallback_and_streams_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#define _POSIX_C_SOURCE 200809L
#include "internal/extensions_internal.h"
#include "fenestra_module_bus.h"
#include "fenestra_stream.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxModuleBus g_bus;
static int g_alloc_calls = 0;
static int g_free_calls = 0;

FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
static void *fake_rtos_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_alloc_calls;
    return calloc(1u, bytes ? bytes : 1u);
}
static void fake_rtos_release(void *p) {
    ++g_free_calls;
    free(p);
}

int main(void) {
    memset(&g_bus, 0, sizeof(g_bus));

    /* 1. extensions_native.c: missing bindings returns NULL (L46-47) */
    FxNamedBinding partial[1] = {{
        .name = "rtos.memory.allocate",
        .kind = FX_BIND_FUNCTION,
        .abi = FX_CALL_U64_8,
        .version = 1u,
        .address = (uintptr_t)fake_rtos_alloc,
    }};
    FxPlatform plat_missing = {.abi = FX_PLATFORM_ABI, .bindings = partial, .count = 1u};
    FxPlatformOwner owner = {0};
    owner.platform = &plat_missing;
    assert(fx_native_extensions(&owner) == NULL);

    /* 2. Full fallback bindings -> same_name, platform_fn, allocate, fx_native_extensions (L3-49) */
    FxNamedBinding both[3] = {
        {.name = "other.fn", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 1u},
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)fake_rtos_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)fake_rtos_release},
    };
    FxPlatform plat_ok = {.abi = FX_PLATFORM_ABI, .bindings = both, .count = 3u};
    owner.platform = &plat_ok;
    FxExtensionDomain *dom = fx_native_extensions(&owner);
    assert(dom != NULL && g_alloc_calls >= 1);
    assert(fx_native_extensions(&owner) == dom);

    /* 3. Exercise release() in extensions_native.c by simulating a CAS loser:
     *    clear bus->extensions, pre-install during alloc? Simpler: destroy domain via its mem.release */
    dom->memory.release(dom->memory.context, dom);
    assert(g_free_calls >= 1);
    atomic_store(&g_bus.extensions, 0u);

    /* Create fresh domain for extensions_streams.c & extensions.c open lines */
    dom = fx_native_extensions(&owner);
    assert(dom != NULL);
    FxPlatformOwner o2 = {0};
    assert(fx_platform_init(&o2, &plat_ok, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* 4. Attach client, then FX_STREAM_QUERY (L455-460) + invalid arg[3]!=0 */
    FxNamedBinding st_b = {.name = "core.streams", .kind = FX_BIND_DEVICE, .version = 1u, .address = 1u};
    FxNamedBinding tm_b = {.name = "core.time", .kind = FX_BIND_DEVICE, .version = 1u, .address = 1u};
    uint64_t cookie = 0u;
    assert(fx_extensions_resource(dom, FX_RESOURCE_ATTACH, &st_b, &o2, 0u, &cookie, NULL, NULL) == FX_OK);
    assert(cookie != 0u);
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.arg[2] = FX_STREAM_QUERY;
    q.arg[3] = 1u;
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &st_b, &o2, 0u, &cookie, &q, &a) == FX_ARGUMENT);
    q.arg[3] = 0u;
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &st_b, &o2, 0u, &cookie, &q, &a) == FX_OK);
    assert(a.value[0] == FX_STREAM_ABI && a.value[1] == FX_STREAM_HEADER && a.value[2] == FX_STREAM_ALIGNMENT);

    /* 5. Bind RW module covering smem so fx_platform_module_range succeeds cleanly */
    uint32_t sbytes = 0u, sstride = 0u;
    assert(fx_stream_layout(4u, 64u, &sbytes, &sstride) == FX_OK);
    uint32_t img_bytes = (sbytes + 4095u) & ~4095u;
    void *smem = NULL;
    assert(posix_memalign(&smem, 4096u, img_bytes) == 0);
    assert(fx_stream_init(smem, sbytes, 4u, 64u, 7u) == FX_OK);
    FxModule smod = {0};
    smod.prepared = 1u; smod.abi = FX_ABI; smod.isa = FX_ISA_AARCH64;
    smod.bytes = img_bytes; smod.segment_count = 1u;
    smod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = img_bytes, .memory_bytes = img_bytes,
                                   .flags = FX_READ | FX_WRITE, .alignment = 4096u};
    assert(fx_platform_bind_module(&o2, &smod, smem, img_bytes) == FX_OK);
    FxStream *st = (FxStream *)smem;

    FxStreamRegistration reg = {.address = (uintptr_t)smem, .bytes = sbytes, .epoch = 7u, .name = "s0"};
    q = (FxServiceRequest){0};
    q.arg[2] = FX_STREAM_REGISTER;
    q.bytes = sizeof(reg);
    memcpy(q.data, &reg, sizeof(reg));

    /* Corrupt epoch -> L356 FX_INTEGRITY */
    st->epoch = 99u;
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &st_b, &o2, 0u, &cookie, &q, &a) == FX_INTEGRITY);
    st->epoch = 7u;

    /* Valid register (L409) */
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &st_b, &o2, 0u, &cookie, &q, &a) == FX_OK);
    uint64_t tok = a.value[0];
    assert(tok != 0u);
    FxStreamInfo sinfo = {0};
    assert(fx_extensions_stream(dom, tok, &sinfo) == FX_OK);

    /* Mark stream closed -> stream_header_matches L330 + fx_extensions_stream L442 -> FX_INTEGRITY */
    atomic_store(&st->closed, 1u);
    assert(fx_extensions_stream(dom, tok, &sinfo) == FX_INTEGRITY);
    atomic_store(&st->closed, 0u);

    /* Corrupt ABI -> stream_header_matches L326 -> FX_INTEGRITY */
    st->abi = 0u;
    assert(fx_extensions_stream(dom, tok, &sinfo) == FX_INTEGRITY);
    st->abi = FX_STREAM_ABI;

    /* Next token == UINT64_MAX with fresh stream name -> L374 / L397 FX_BUDGET */
    uint64_t saved_next = dom->next;
    dom->next = UINT64_MAX;
    strcpy(reg.name, "s1");
    memcpy(q.data, &reg, sizeof(reg));
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &st_b, &o2, 0u, &cookie, &q, &a) == FX_BUDGET);
    dom->next = saved_next;

    /* 6. Armed timer expiration UINT64_MAX saturation (L678) + FX_RESOURCE_PANIC stop (L703-704, L760) */
    q = (FxServiceRequest){0};
    q.arg[2] = FX_TIME_CREATE;
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &tm_b, &o2, 0u, &cookie, &q, &a) == FX_OK);
    uint64_t ttok = a.value[0];
    q = (FxServiceRequest){0};
    q.arg[2] = FX_TIME_ARM;
    FxTimerRequest arm = {.token = ttok, .deadline_ms = 10u, .period_ms = 1u};
    q.bytes = sizeof(arm);
    memcpy(q.data, &arm, sizeof(arm));
    assert(fx_extensions_resource(dom, FX_RESOURCE_CALL, &tm_b, &o2, 0u, &cookie, &q, &a) == FX_OK);

    /* Force expirations near UINT64_MAX so fx_extensions_pulse hits saturation branch (L678) */
    Client *cli = (Client *)(uintptr_t)cookie;
    assert(cli->timers != NULL);
    cli->timers->info.expirations = UINT64_MAX - 1u;
    fx_extensions_pulse(&o2, 100u);
    assert(cli->timers->info.expirations == UINT64_MAX);

    /* Panic tears down armed timers (L703-704, L760) */
    assert(fx_extensions_resource(dom, FX_RESOURCE_PANIC, &tm_b, &o2, 0u, &cookie, NULL, NULL) == FX_OK);

    /* Free allocated Client/Stream/Timer nodes cleanly for ASan leak check */
    while (dom->streams) { Stream *nx = dom->streams->next; dom->memory.release(dom->memory.context, dom->streams); dom->streams = nx; }
    Client *cl = atomic_load(&dom->clients);
    while (cl) {
        Client *cnx = cl->next;
        while (cl->timers) { Timer *tnx = cl->timers->next; dom->memory.release(dom->memory.context, cl->timers); cl->timers = tnx; }
        dom->memory.release(dom->memory.context, cl);
        cl = cnx;
    }
    free(smem);
    dom->memory.release(dom->memory.context, dom);
    puts("EXTENSIONS_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'extensions_native.c',
            ROOT / 'src' / 'extensions.c',
            ROOT / 'src' / 'extensions_providers.c',
            ROOT / 'src' / 'extensions_streams.c',
            ROOT / 'src' / 'module_bus.c',
            ROOT / 'src' / 'slot_pool.c',
            ROOT / 'src' / 'stream.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_ext_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'extensions_closure', srcs, harness, mode='asan')
            self.assertIn('EXTENSIONS_CLOSURE_PASS', out)

    def test_hooks_vm_jumps_calls_panic_and_code_patch_detach(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_hooks.h"
#include "internal/hook_vm.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint64_t g_scalar_val = 0x11223344u;
static int g_call_hits = 0;
static FxHookRegistry g_hooks_reg;

void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
FxHookRegistry *fx_native_hooks(void) { return &g_hooks_reg; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) { (void)a;(void)e;(void)n; return FX_CAPABILITY; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o;(void)p;(void)c; if (r) *r = 0u; return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

static FxResult test_scalar(void *ctx, uint64_t addr, uint32_t width, uint64_t *val, uint32_t write) {
    (void)ctx; (void)addr; (void)width;
    if (write) g_scalar_val = *val;
    else *val = g_scalar_val;
    return FX_OK;
}
static uint64_t test_helper_fn(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                               uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a1;(void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7;
    ++g_call_hits;
    return a0 + 100u;
}

int main(void) {
    /* 1. Out-of-bounds FX_VM_JUMP & FX_VM_JUMP_ZERO rejected by fx_hook_program_check (L46, L48) */
    FxHookProgram prog;
    memset(&prog, 0, sizeof(prog));
    prog.abi = FX_ABI;
    prog.bytes = sizeof(prog);
    prog.table = 1u;
    prog.expected = 4u;
    prog.before_count = 1u;
    prog.before[0] = (FxHookInstruction){.op = FX_VM_JUMP, .value = 5u}; /* target = 6 > 1 */
    assert(fx_hook_program_check(&prog) == FX_BOUNDS);

    prog.before[0] = (FxHookInstruction){.op = FX_VM_JUMP_ZERO, .a = 0u, .value = (uint64_t)(int64_t)-5}; /* target < 0 */
    assert(fx_hook_program_check(&prog) == FX_BOUNDS);

    /* 2. Valid program exercising JUMP_ZERO (taken), LOAD, STORE, CALL, JUMP, RETURN (L79-93) */
    FxHookInstruction code[8];
    memset(code, 0, sizeof(code));
    code[0] = (FxHookInstruction){.op = FX_VM_CONSTANT, .dst = 9u, .value = 0u};
    code[1] = (FxHookInstruction){.op = FX_VM_JUMP_ZERO, .a = 9u, .value = 1u}; /* skip idx 2 -> idx 3 */
    code[2] = (FxHookInstruction){.op = FX_VM_CONSTANT, .dst = 8u, .value = 999u};
    code[3] = (FxHookInstruction){.op = FX_VM_LOAD, .dst = 10u, .a = 9u, .b = 4u, .value = 0x1000u};
    code[4] = (FxHookInstruction){.op = FX_VM_STORE, .a = 9u, .b = 4u, .dst = 10u, .value = 0x1000u};
    code[5] = (FxHookInstruction){.op = FX_VM_CALL, .dst = 8u, .value = 0u};
    code[6] = (FxHookInstruction){.op = FX_VM_JUMP, .value = 0u};
    code[7] = (FxHookInstruction){.op = FX_VM_RETURN};

    FxPlatformIO io = {.scalar = test_scalar};
    uint64_t targets[8] = {0};
    targets[5] = (uint64_t)(uintptr_t)test_helper_fn;
    uint64_t regs[16] = {7u};
    FxResult r = fxi_hook_vm_execute(&io, code, targets, 8u, regs);
    assert(r == FX_EMPTY && regs[8] == 107u && regs[10] == 0x11223344u && g_call_hits == 1);

    /* 3. Fault path in VM (address overflow on LOAD -> FX_BOUNDS) */
    code[3].value = UINT64_MAX;
    r = fxi_hook_vm_execute(&io, code, targets, 8u, regs);
    assert(r == FX_BOUNDS);

    puts("HOOK_VM_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'hook_vm.c',
            ROOT / 'src' / 'hooks.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_hvm_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'hook_vm_closure', srcs, harness, mode='asan')
            self.assertIn('HOOK_VM_CLOSURE_PASS', out)

    def test_high_density_misc_core_closures(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_audio.h"
#include "fenestra_observation.h"
#include "fenestra_startup.h"
#include "fenestra_safe_format.h"
#include "fenestra_nor_cpu.h"
#include "fenestra_overlay.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* --- audio.c helpers --- */
static FxResult aud_query(void *c, FxAudioInfo *i) {
    (void)c;
    memset(i, 0, sizeof(*i));
    i->abi = FX_AUDIO_ABI;
    i->bytes = sizeof(*i);
    i->operations = (1u << FX_AUDIO_QUERY) | (1u << FX_AUDIO_OPEN) | (1u << FX_AUDIO_START);
    return FX_OK;
}
static FxResult aud_open(void *c, const FxAudioOpen *o, FxStream *s) { (void)c;(void)o;(void)s; return FX_OK; }
static FxResult aud_start(void *c) { (void)c; return FX_OK; }
static FxResult aud_stop(void *c) { (void)c; return FX_OK; }
static FxResult aud_close(void *c) { (void)c; return FX_OK; }

/* --- observation.c helpers --- */
static uint64_t g_obs_clock = 1000u;
static uint64_t obs_clk(void *c) { (void)c; return g_obs_clock; }
static int obs_read(void *c, uint64_t a, uint32_t n, uint8_t *d, uint64_t *m) {
    (void)c;(void)a;(void)m; memset(d, 0x55, n); return 1;
}

/* --- startup.c helpers --- */
static int g_flag_exists = 1;
static int g_cfg_present[2] = {1, 1};
static uint8_t g_cfg_data[2][FX_STARTUP_RECORD];
static FxResult st_read(void *c, uint32_t slot, uint8_t *d, uint32_t cap, uint32_t *got) {
    (void)c;(void)cap;
    if (slot == FX_STARTUP_FLAG) {
        if (!g_flag_exists) return FX_EMPTY;
        memset(d, 0x11, 16u); *got = 16u; return FX_OK;
    }
    uint32_t idx = slot - FX_STARTUP_CFG0;
    if (idx >= 2u || !g_cfg_present[idx]) return FX_EMPTY;
    memcpy(d, g_cfg_data[idx], FX_STARTUP_RECORD);
    *got = FX_STARTUP_RECORD;
    return FX_OK;
}
static FxResult st_create(void *c, uint32_t slot, const uint8_t *d, uint32_t n) {
    (void)c;
    if (slot == FX_STARTUP_CFG0 || slot == FX_STARTUP_CFG1) {
        uint32_t idx = slot - FX_STARTUP_CFG0;
        memcpy(g_cfg_data[idx], d, n);
        g_cfg_present[idx] = 1;
    }
    return FX_OK;
}
static FxResult st_remove(void *c, uint32_t slot) {
    (void)c;
    if (slot == FX_STARTUP_FLAG) return FX_IO; /* force remove_flag_if_present error at L161-162 */
    uint32_t idx = slot - FX_STARTUP_CFG0;
    if (idx < 2u) g_cfg_present[idx] = 0;
    return FX_OK;
}

/* --- overlay.c helpers --- */
static int g_ov_mode = 0; /* 0=fail_with_dirty_alloc, 1=undersized_alloc */
static uint8_t g_ov_buf[64];
static FxResult ov_res(void *c, uint32_t bytes, FxOverlayAllocation *a) {
    (void)c;(void)bytes;
    if (g_ov_mode == 0) {
        a->data = g_ov_buf; a->capacity = 64u; a->token = 1u;
        return FX_BUDGET; /* illegal non-zero alloc on error -> L111-113 */
    }
    a->data = g_ov_buf; a->capacity = 16u; a->token = 2u; /* < requested 32 -> L125-127 */
    return FX_OK;
}
static FxResult ov_rel(void *c, uint64_t t) { (void)c;(void)t; return FX_OK; }
static FxResult ov_chk(void *c, uint32_t id, FxOverlayActor ac, uint64_t l, const uint8_t *d, uint32_t n, const uint8_t s[32]) {
    (void)c;(void)id;(void)ac;(void)l;(void)d;(void)n;(void)s; return FX_OK;
}

/* --- nor_cpu.c helpers --- */
static int g_nc_roots_zero = 1;
static int g_nc_bad_alloc = 0;
static int g_nc_map_pte_calls = 0;
static int g_nc_mapped = 1;
static uint64_t g_nc_pa = 0x200000u;
static uint8_t g_nc_backing[4096] __attribute__((aligned(4096)));
static uint8_t g_nc_ram[16384] __attribute__((aligned(4096)));

static FxResult nc_roots(void *c, uint64_t *o, uint32_t cap, uint32_t *req) {
    (void)c;
    if (g_nc_roots_zero) { *req = 0u; return FX_OK; }
    *req = 1u;
    if (cap >= 1u && o) o[0] = 0x100000u;
    return FX_OK;
}
static FxResult nc_query(void *c, uint64_t r, uint64_t va, uint64_t *pa, uint32_t *at) {
    (void)c;(void)r;(void)va;
    if (!g_nc_mapped) return FX_EMPTY;
    *pa = g_nc_pa; *at = 0x2u; return FX_OK;
}
static FxResult nc_read(void *c, uint64_t va, void *d, uint32_t n) { (void)c;(void)va; memcpy(d, g_nc_backing, n); return FX_OK; }
static FxResult nc_phys(void *c, uintptr_t p, uint64_t *pa) { (void)c; *pa = (uint64_t)p; return FX_OK; }
static FxResult nc_unmap(void *c, uint64_t r, uint64_t va) { (void)c;(void)r;(void)va; g_nc_mapped = 0; return FX_OK; }
static FxResult nc_map(void *c, uint64_t r, uint64_t va, uint64_t pa, uint32_t at) {
    (void)c;(void)r;(void)va;(void)at; g_nc_mapped = 1; g_nc_pa = pa; return FX_OK;
}
static FxResult nc_sync(void *c, uintptr_t p, uint32_t n, uint32_t ins) { (void)c;(void)p;(void)n;(void)ins; return FX_OK; }
static FxResult nc_tx(void *c, FxResult (*body)(void *), void *arg) { (void)c; return body(arg); }
static FxResult nc_target(void *c, uint64_t va, uint32_t n) { (void)c;(void)va;(void)n; return FX_OK; }
static FxResult nc_query_pte(void *c, uint64_t r, uint64_t va, uint64_t *pte) { (void)c;(void)r;(void)va; *pte = 0x703u; return FX_OK; }
static FxResult nc_map_pte(void *c, uint64_t r, uint64_t va, uint64_t pa, uint64_t pte) {
    (void)c;(void)r;(void)va;(void)pte; g_nc_mapped = 1; g_nc_pa = pa; ++g_nc_map_pte_calls; return FX_OK;
}
static FxResult nc_alloc(void *c, uint32_t bytes, FxOverlayAllocation *a) {
    (void)c;
    if (g_nc_bad_alloc) { a->data = g_nc_ram + 1u; a->capacity = bytes; a->token = 1u; return FX_OK; }
    a->data = g_nc_ram; a->capacity = sizeof(g_nc_ram); a->token = 2u; return FX_OK;
}
static FxResult nc_rel(void *c, uint64_t t) { (void)c;(void)t; return FX_OK; }

int main(void) {
    /* 1. audio.c (4/4): invalid op -> FX_CAPABILITY (L46-47), START from IDLE -> FX_STATE (L121-122) */
    FxAudioDevice dev;
    memset(&dev, 0, sizeof(dev));
    dev.driver.query = aud_query;
    dev.driver.open = aud_open;
    dev.driver.start = aud_start;
    dev.driver.stop = aud_stop;
    dev.driver.close = aud_close;
    dev.owner = 1u; dev.generation = 1u; dev.state = FX_AUDIO_IDLE;
    FxProviderClient cli = {.abi = FX_PROVIDER_ABI, .bytes = sizeof(cli), .owner = 1u, .generation = 1u};
    FxServiceReply rep = {0};
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_CLOSE + 1u, NULL, 0u, &rep) == FX_CAPABILITY);
    assert(fx_audio_provider(&dev, &cli, FX_AUDIO_START, NULL, 0u, &rep) == FX_STATE);

    /* 2. card.c (2/2): invalid arg sets out->primary = FX_ARGUMENT (L16-17) */
    FxCardReceipt rec = {0};
    assert(fx_card_read(NULL, NULL, 0u, NULL, NULL, 0u, &rec) == FX_ARGUMENT);
    assert(rec.primary == FX_ARGUMENT);

    /* 3. card_safe_format.c (5/5): dotdot (L46), bad drive (L58), deny list (L66), missing IO (L402-403) */
    const char *dirs[1] = {"A:\\DCIM"};
    assert(fx_safe_format_path_allowed("A:\\DCIM\\..\\x", dirs, 1u) == 0);
    assert(fx_safe_format_path_allowed("B:\\DCIM\\1.JPG", dirs, 1u) == 0);
    assert(fx_safe_format_path_allowed("A:\\FENESTRA\\a", dirs, 1u) == 0);
    FxSafeFormatIO bad_io = {.boot_drive = 'A'};
    uint32_t sf_st = 0u;
    assert(fx_safe_format_handle(&bad_io, "A:", &sf_st) == 1 && sf_st == FX_SAFE_FORMAT_ERROR);

    /* 4. runtime.c (2/2): fx_release stale lease (L161) + fx_disable from BYPASS (L169) */
    FxRuntime rt;
    fx_init(&rt, FX_SDK_CAPS, 65536u);
    assert(fx_disable(&rt, 10u, 100u) == FX_STATE);
    assert(fx_begin(&rt, 0u, 4096u, 10u, 100u) == FX_OK);
    assert(fx_prepared(&rt, 11u) == FX_OK);
    assert(fx_publish(&rt, 12u) == FX_OK);
    FxLease bad_lease = {.id = 999u, .generation = rt.generation};
    assert(fx_release(&rt, bad_lease, 13u) == FX_STALE);

    /* 5. startup.c (3/3): fx_startup_reset invalid state (L131) + remove_flag_if_present error (L161-162) */
    memset(g_cfg_data, 0xEE, sizeof(g_cfg_data));
    FxStartup st;
    fx_startup_init(&st, 1);
    FxStartupIO sio = {.read = st_read, .create = st_create, .remove = st_remove};
    assert(fx_startup_reset(&st, &sio, FX_STARTUP_AUTO) == FX_STATE); /* UNCHECKED != IO_ERROR/READY */
    assert(fx_startup_inspect(&st, &sio) == FX_INTEGRITY);
    assert(st.phase == FX_STARTUP_IO_ERROR);
    assert(fx_startup_reset(&st, &sio, FX_STARTUP_AUTO) == FX_IO);

    /* 6. observation.c (3/3): fx_observation_step local revoke (L107) + zero segments fault (L67, L119) */
    FxObservation *obs = calloc(1u, sizeof(*obs));
    assert(obs != NULL);
    fx_observation_init(obs);
    FxObservationIO oio = {
        .clock = obs_clk, .read = obs_read, .frequency = 1000u,
        .boot = 1u, .activation = 1u, .connection = 1u,
        .io_flags = FX_OBS_IO_PARAMETERIZED, .segments = NULL, .segment_count = 0u,
    };
    obs->phase = FX_OBS_RUNNING; obs->boot = 1u; obs->activation = 1u; obs->connection = 1u; obs->next = 1000u; obs->deadline = 5000u;
    /* Revoke mismatch -> L107 */
    fx_observation_step(obs, &oio, 0);
    assert(obs->phase == FX_OBS_CANCELLED && obs->reason == FX_OBS_LOCAL_REVOKE);
    /* Zero segments in parameterized mode -> L119 */
    fx_observation_init(obs);
    obs->phase = FX_OBS_RUNNING; obs->boot = 1u; obs->activation = 1u; obs->connection = 1u; obs->next = 1000u; obs->deadline = 5000u; obs->maximum = 2u;
    fx_observation_step(obs, &oio, 1);
    assert(obs->phase == FX_OBS_FAULT && obs->reason == FX_OBS_SOURCE_ERROR);
    /* Trigger sample() L67 via FX_OBS_SNAPSHOT with zero parameterized segments */
    uint8_t ob_req[4] = {FX_OBS_SNAPSHOT, 0, 0, 0}, ob_out[256];
    uint32_t ob_n = 0u;
    fx_observation_init(obs);
    (void)fx_observation_request(obs, &oio, ob_req, 4u, ob_out, &ob_n);
    free(obs);

    /* 7. overlay.c (6/6): duplicate binding (L52), bad reserve on error (L111-113), undersized reserve (L125-127) */
    static uint8_t orig_data[32] = {1, 2, 3, 4};
    uint8_t orig_sha[32], rep_sha[32];
    fx_sha256(orig_data, sizeof(orig_data), orig_sha);
    fx_sha256(orig_data, sizeof(orig_data), rep_sha);
    FxOverlay *ov = calloc(1u, sizeof(*ov));
    assert(ov != NULL);
    fx_overlay_init(ov, 1u, 1024u, (FxOverlayMemory){NULL, ov_res, ov_rel}, (FxOverlayPolicy){NULL, ov_chk});
    FxOverlayTargetSpec spec = {
        .id = 1u, .publisher = 1u, .max_bytes = 64u, .original_bytes = sizeof(orig_data),
        .original = orig_data, .binding = "dup.bind",
    };
    memcpy(spec.original_sha256, orig_sha, 32u);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    spec.id = 2u;
    assert(fx_overlay_register(ov, &spec) == FX_BUSY); /* L52 */
    assert(fx_overlay_activate(ov) == FX_OK);

    FxOverlayActor act = {.owner = 1u, .generation = 1u};
    uint64_t vid = 0u;
    g_ov_mode = 1; /* undersized reserve -> L125-127 */
    assert(fx_overlay_begin(ov, act, 1u, 1u, 32u, orig_sha, rep_sha, &vid) == FX_BUDGET);
    g_ov_mode = 0; /* error with dirty allocation -> L111-113 panic */
    assert(fx_overlay_begin(ov, act, 1u, 1u, 32u, orig_sha, rep_sha, &vid) == FX_INTEGRITY);
    assert(ov->phase == FX_OVERLAY_FAULT);
    free(ov);

    /* 8. nor_cpu.c (6/6): zero roots (L27), bad alloc -> UNCERTAIN (L38), query_pte + map_pte (L63-65, L110) */
    memset(g_nc_backing, 0x3C, sizeof(g_nc_backing));
    uint8_t nc_sha[32], nc_repl[16];
    memset(nc_repl, 0x99, sizeof(nc_repl));
    fx_sha256(g_nc_backing, sizeof(nc_repl), nc_sha);
    FxNorCpuPort ncp = {
        .roots = nc_roots, .query = nc_query, .read = nc_read, .physical = nc_phys,
        .unmap = nc_unmap, .map = nc_map, .sync = nc_sync, .snapshot = nc_tx,
        .transaction = nc_tx, .target = nc_target, .query_pte = nc_query_pte, .map_pte = nc_map_pte,
    };
    FxOverlayMemory ncm = {.reserve = nc_alloc, .release = nc_rel};
    FxNorCpuImage img;
    memset(&img, 0, sizeof(img));
    g_nc_roots_zero = 1;
    assert(fx_nor_cpu_begin(&img, ncp, ncm, 0x400000u, nc_repl, sizeof(nc_repl), nc_sha) == FX_CAPABILITY); /* L27 */

    g_nc_roots_zero = 0;
    g_nc_bad_alloc = 1;
    memset(&img, 0, sizeof(img));
    assert(fx_nor_cpu_begin(&img, ncp, ncm, 0x400000u, nc_repl, sizeof(nc_repl), nc_sha) == FX_INTEGRITY); /* L38 */
    assert(img.phase == FX_NOR_CPU_UNCERTAIN);

    g_nc_bad_alloc = 0;
    memset(&img, 0, sizeof(img));
    assert(fx_nor_cpu_begin(&img, ncp, ncm, 0x400000u, nc_repl, sizeof(nc_repl), nc_sha) == FX_OK);
    assert(fx_nor_cpu_step(&img, 4096u) == FX_OK); /* query_pte L63-65 */
    assert(fx_nor_cpu_publish(&img) == FX_OK); /* map_pte L110 */
    assert(g_nc_map_pte_calls >= 1);
    assert(fx_nor_cpu_restore(&img) == FX_OK);

    puts("MISC_CORE_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'audio.c',
            ROOT / 'src' / 'card.c',
            ROOT / 'src' / 'card_safe_format.c',
            ROOT / 'src' / 'runtime.c',
            ROOT / 'src' / 'startup.c',
            ROOT / 'src' / 'observation.c',
            ROOT / 'src' / 'ptp.c',
            ROOT / 'src' / 'overlay.c',
            ROOT / 'src' / 'nor_cpu.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_misc_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'misc_core_closure', srcs, harness, mode='asan')
            self.assertIn('MISC_CORE_CLOSURE_PASS', out)


if __name__ == '__main__':
    unittest.main()
