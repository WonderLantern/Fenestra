"""Wave-4 Automated-Mutant & Strict `-O2` / AArch64 EL1 Branch Closure Suite.

Targets the 31 Wave-4 expanded translation units in `host/run_auto_mutation_sweep.py`
(46 TUs x 16 unbiased `-Wall -Wextra -Werror` mutants = 736 total valid mutants),
pushes `core_host_o2` strict `-O2` branch coverage past >= 72.0%, closes remaining
`port_common` AArch64 EL1 `llvm-cov` lines past >= 92.0%, and eliminates all
zero-hit files across the repository (`whole_repo_zero_hit_files == 0`).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
for _p in (ROOT / 'tests', ROOT / 'host'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

TMP_ROOT = default_tmp_root()

_REPO_HDR_DIGEST: bytes | None = None


def _repo_headers_digest() -> bytes:
    global _REPO_HDR_DIGEST
    if _REPO_HDR_DIGEST is not None:
        return _REPO_HDR_DIGEST
    h = hashlib.sha256()
    for sub in ('include', 'src'):
        base = ROOT / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob('*')):
            if p.is_file() and p.suffix in ('.h', '.inc'):
                h.update(p.relative_to(ROOT).as_posix().encode('utf-8'))
                h.update(b'\0')
                h.update(p.read_bytes())
                h.update(b'\0')
    _REPO_HDR_DIGEST = h.digest()
    return _REPO_HDR_DIGEST


def _dir_headers_digest(dirs: list[Path]) -> bytes:
    h = hashlib.sha256()
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.glob('*')):
            if p.is_file() and p.suffix in ('.h', '.inc'):
                h.update(p.name.encode('utf-8'))
                h.update(b'\0')
                h.update(p.read_bytes())
                h.update(b'\0')
    return h.digest()


def _build_and_run(
    td: Path,
    name: str,
    sources: list[Path],
    c_src: str,
    extra_cflags: list[str] | None = None,
    extra_ldflags: list[str] | None = None,
    extra_inc: list[Path] | None = None,
    use_asan: bool = True,
    expect_rc: int = 0,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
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
    host_cache_env = os.environ.get('FENESTRA_HOST_OBJ_CACHE', '').strip()
    if host_cache_env and os.name == 'posix':
        cache_dir = Path(host_cache_env)
        cache_dir.mkdir(parents=True, exist_ok=True)
        base_cc = [
            'gcc', '-std=c11', '-O1', '-g',
            *san, '-fno-omit-frame-pointer',
            '-ffunction-sections', '-fdata-sections',
            '-Wall', '-Wextra', '-Werror',
            *(extra_cflags or []),
            *inc_args,
        ]
        hdr_sig = _repo_headers_digest() + _dir_headers_digest(list(extra_inc or []))
        norm_cflags = '\0'.join([
            *san, *(extra_cflags or []),
            *(f'<EXTRA:{i}>' for i in range(len(extra_inc or []))),
        ]).encode('utf-8')
        obj_paths: list[str] = []
        drv_o = td / f'{name}_drv.o'
        r_drv = run_cmd([*base_cc, '-c', to_runner_path(c_file), '-o', to_runner_path(drv_o)],
                        capture_output=True, text=True, timeout=180)
        if r_drv.returncode != 0:
            raise AssertionError(f'{name} compile failed:\n{r_drv.stdout}\n{r_drv.stderr}')
        obj_paths.append(to_runner_path(drv_o))
        for idx, s in enumerate(sources):
            s_res = s.resolve()
            if s_res.is_relative_to(ROOT):
                rel_key = s_res.relative_to(ROOT).as_posix().encode('utf-8')
                kh = hashlib.sha256()
                kh.update(b'host_gcc_v1\0')
                kh.update(norm_cflags)
                kh.update(b'\0')
                kh.update(hdr_sig)
                kh.update(b'\0')
                kh.update(rel_key)
                kh.update(b'\0')
                kh.update(s_res.read_bytes())
                cached_o = cache_dir / f'{kh.hexdigest()[:32]}.o'
                if not cached_o.is_file():
                    tmp_o = cache_dir / f'.tmp_{os.getpid()}_{idx}_{kh.hexdigest()[:12]}.o'
                    rc = run_cmd([*base_cc, '-c', to_runner_path(s_res), '-o', to_runner_path(tmp_o)],
                                 capture_output=True, text=True, timeout=180)
                    if rc.returncode != 0:
                        tmp_o.unlink(missing_ok=True)
                        raise AssertionError(f'{name} compile failed for {s}:\n{rc.stdout}\n{rc.stderr}')
                    try:
                        os.replace(tmp_o, cached_o)
                    except OSError:
                        tmp_o.unlink(missing_ok=True)
                obj_paths.append(to_runner_path(cached_o))
            else:
                loc_o = td / f'{name}_s{idx:03d}.o'
                rc = run_cmd([*base_cc, '-c', to_runner_path(s_res), '-o', to_runner_path(loc_o)],
                             capture_output=True, text=True, timeout=180)
                if rc.returncode != 0:
                    raise AssertionError(f'{name} compile failed for {s}:\n{rc.stdout}\n{rc.stderr}')
                obj_paths.append(to_runner_path(loc_o))
        link_cmd = [
            'gcc', *san, '-Wl,--gc-sections',
            *obj_paths,
            *(extra_ldflags or []),
            '-pthread', '-lm', '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(link_cmd, capture_output=True, text=True, timeout=180)
        if comp.returncode != 0:
            raise AssertionError(f'{name} link failed:\n{comp.stdout}\n{comp.stderr}')
    else:
        cmd = [
            'gcc', '-std=c11', '-O1', '-g',
            *san, '-fno-omit-frame-pointer',
            '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
            '-Wall', '-Wextra', '-Werror',
            *(extra_cflags or []),
            *inc_args,
            to_runner_path(c_file),
            *(to_runner_path(s) for s in sources),
            *(extra_ldflags or []),
            '-pthread', '-lm', '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
        if comp.returncode != 0:
            raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    if use_asan:
        prefix = [
            'env',
            'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1:exitcode=99',
            'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=98',
        ]
    else:
        prefix = ['env', 'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=98']
    for k, v in (extra_env or {}).items():
        prefix.append(f'{k}={v}')
    res = run_cmd([*prefix, to_runner_path(exe_file)], capture_output=True, text=True, timeout=180)
    if res.returncode != expect_rc:
        raise AssertionError(
            f'{name} expected rc={expect_rc}, got {res.returncode}:\n{res.stdout}\n{res.stderr}'
        )
    return res


def _find_llvm_tool(*names: str) -> str | None:
    clang = shutil.which('clang')
    clang_dir = Path(clang).resolve().parent if clang else None
    clang_sfx = Path(clang).resolve().suffix if clang else ''
    for n in names:
        p = shutil.which(n)
        if p:
            return p
        if clang_dir is not None:
            sib = clang_dir / (n + clang_sfx)
            if sib.is_file():
                return str(sib)
    return None


def _compile_a64_objects(
    clang: str,
    td: Path,
    sources: list[Path],
    cflags: list[str],
    prefix: str = 'obj',
) -> list[str]:
    cache_env = os.environ.get('FENESTRA_A64_OBJ_CACHE', '').strip()
    cache_dir = Path(cache_env) if cache_env else None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
    root_str = str(ROOT)
    td_str = str(td)
    norm_flags: list[str] = []
    for f in cflags:
        if f == td_str or f.startswith(td_str + os.sep) or f.startswith(td_str + '/'):
            norm_flags.append('<TD>' + f[len(td_str):].replace('\\', '/'))
        elif f == root_str or f.startswith(root_str + os.sep) or f.startswith(root_str + '/'):
            norm_flags.append('<ROOT>' + f[len(root_str):].replace('\\', '/'))
        else:
            norm_flags.append(f)
    flags_key = (
        b'a64_clang_v2\0'
        + '\0'.join(norm_flags).encode('utf-8')
        + b'\0'
        + _repo_headers_digest()
        + _dir_headers_digest([td])
    )

    def _one(idx_src: tuple[int, Path]) -> str:
        idx, src = idx_src
        out_o = td / f'{prefix}_{idx:03d}.o'
        use_flags = [f for f in cflags if f != '-mgeneral-regs-only'] if src.suffix == '.S' else cflags
        if cache_dir is not None and src.is_relative_to(ROOT):
            h = hashlib.sha256(flags_key)
            h.update(src.relative_to(ROOT).as_posix().encode('utf-8'))
            h.update(b'\0')
            h.update(src.read_bytes())
            cached_o = cache_dir / f'{h.hexdigest()[:32]}.o'
            if cached_o.is_file():
                shutil.copy2(cached_o, out_o)
                return str(out_o)
            r = subprocess.run(
                [clang, *use_flags, '-c', str(src), '-o', str(out_o)],
                capture_output=True, text=True, timeout=60,
            )
            if r.returncode != 0:
                raise AssertionError(f'AArch64 compile failed for {src}:\n{r.stderr}')
            if out_o.is_file():
                tmp_c = cache_dir / f'.tmp_{os.getpid()}_{prefix}_{idx}_{h.hexdigest()[:16]}.o'
                shutil.copy2(out_o, tmp_c)
                try:
                    os.replace(tmp_c, cached_o)
                except OSError:
                    tmp_c.unlink(missing_ok=True)
            return str(out_o)
        r = subprocess.run(
            [clang, *use_flags, '-c', str(src), '-o', str(out_o)],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            raise AssertionError(f'AArch64 compile failed for {src}:\n{r.stderr}')
        return str(out_o)

    workers = min(6 if cache_dir is not None else 12, max(1, len(sources)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_one, enumerate(sources)))


class Wave4MutantAndBranchClosureTests(unittest.TestCase):
    def test_01_hooks_resident_extensions_and_mmu_nor_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t01_') as tmp:
            td = Path(tmp)
            mock_tr_h = td / 'mock_translation_probe.h'
            mock_tr_h.write_text(
                '#ifndef _POSIX_C_SOURCE\n'
                '#define _POSIX_C_SOURCE 200809L\n'
                '#endif\n'
                '#ifndef FENESTRA_NATIVE_TRANSLATION_IMPL_H\n'
                '#define FENESTRA_NATIVE_TRANSLATION_IMPL_H\n'
                '#include <stdint.h>\n'
                '#include "fenestra_translation.h"\n'
                'uint64_t fx_translation_probe(uint64_t address, uint64_t access);\n'
                '#endif\n',
                encoding='utf-8',
                newline='\n',
            )
            c_src = r'''
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fenestra_hooks.h"
#include "internal/hook_vm.h"
#include "internal/extensions_internal.h"
#include "fenestra_resident.h"
#include "fenestra_native_mmu.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_core_runtime.h"
#include "fenestra_core_port.h"
#include "fenestra_native_title.h"
#include "fenestra_native_visibility.h"
#include "fenestra_extension_services.h"
#include "fenestra_text.h"
#include "fenestra_capacity.h"
#include "fenestra_accounting.h"
#include "fenestra_canvas.h"
#include "fenestra_native_namespace.h"
#include "fenestra_nor_file.h"
#include "fenestra_time.h"
#include "fenestra_sha256.h"
#include "internal/platform_internal.h"

/* Controllable translation probe for host verification of native_nor_cpu.c */
static int g_probe_mode = 0;
static uint64_t g_probe_valid_page = 0u;
static uint64_t g_probe_valid_pa = 0u;
uint64_t fx_translation_probe(uint64_t address, uint64_t access) {
    if (access > FX_TRANSLATE_EL0_WRITE) return UINT64_MAX;
    if (g_probe_mode == 1) {
        uint64_t pg = address & ~UINT64_C(4095);
        if (pg == g_probe_valid_page) return g_probe_valid_pa & ~UINT64_C(4095);
        return 1u;
    }
    if (g_probe_mode == 2) {
        return g_probe_valid_pa & ~UINT64_C(4095);
    }
    return 1u;
}

/* Required platform/core link stubs */
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
static int g_fault_calls = 0;
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; ++g_fault_calls; }

static FxExtensionDomain *g_ext_dom = NULL;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_ext_dom; }
static FxHookRegistry *g_hook_reg_ptr = NULL;
FxHookRegistry *fx_native_hooks(void) { return g_hook_reg_ptr; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }
void fx_core_image_bounds(FxImageBounds *b) { if (b) memset(b, 0, sizeof(*b)); }

static FxNorCpuNativeState g_nor_state;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_state; }

static int g_has_patch_ddr = 1;
static FxResult g_patch_ddr_rc = FX_OK;
int fx_core_has_patch_ddr(void) { return g_has_patch_ddr; }
FxResult fx_core_patch_ddr(uintptr_t addr, uint32_t expected, uint32_t replacement) {
    (void)addr; (void)expected; (void)replacement;
    return g_patch_ddr_rc;
}

/* Counting allocator for hooks.c */
static int g_hook_live = 0;
static int g_hook_fail_next = 0;
static int g_hook_align_p1 = 0;
static uintptr_t g_last_hook_page_p = 0u;
static uint32_t g_last_hook_page_bytes = 0u;

typedef struct {
    void *base;
} AlignedHdr;

static void *hook_cb_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_hook_fail_next > 0) {
        if (--g_hook_fail_next == 0) return NULL;
    }
    if (g_hook_align_p1 && bytes >= sizeof(FxHookPage) + FX_HOOK_PAGE_BYTES) {
        /* Place p such that (uintptr_t)(p + 1) is an exact multiple of 4096! */
        size_t span = (size_t)bytes + 16384u;
        uint8_t *raw = (uint8_t *)calloc(1u, span);
        assert(raw != NULL);
        uintptr_t target_end = ((uintptr_t)raw + sizeof(AlignedHdr) + sizeof(FxHookPage) + 4095u) & ~(uintptr_t)4095u;
        uint8_t *p = (uint8_t *)(target_end - sizeof(FxHookPage));
        assert((((uintptr_t)(p + sizeof(FxHookPage))) & 4095u) == 0u);
        ((AlignedHdr *)p)[-1].base = raw;
        g_last_hook_page_p = (uintptr_t)p;
        g_last_hook_page_bytes = bytes;
        ++g_hook_live;
        return p;
    }
    uint8_t *raw = (uint8_t *)calloc(1u, (size_t)bytes + sizeof(AlignedHdr));
    assert(raw != NULL);
    uint8_t *p = raw + sizeof(AlignedHdr);
    ((AlignedHdr *)p)[-1].base = raw;
    ++g_hook_live;
    return p;
}

static void hook_cb_free(void *ptr) {
    if (!ptr) return;
    --g_hook_live;
    void *raw = ((AlignedHdr *)ptr)[-1].base;
    free(raw);
}

FxResult fx_native_hook_page(FxPlatformOwner *owner, uint8_t *code, FxHookCell *cells, uint32_t *retained) {
    (void)owner;
    *retained = 0u;
    if (g_last_hook_page_p) {
        /* Under original (p + 1), code == p + sizeof(FxHookPage) because (p + 1) is 4096-aligned.
         * Under mutant (p + 2), code jumps past p + sizeof(FxHookPage) by >= 8192 bytes! */
        uintptr_t expected_code = ((g_last_hook_page_p + sizeof(FxHookPage)) + 4095u) & ~(uintptr_t)4095u;
        assert((uintptr_t)code == expected_code);
        assert((uintptr_t)code + FX_HOOK_PAGE_BYTES <= g_last_hook_page_p + g_last_hook_page_bytes);
    }
    (void)cells;
    return FX_OK;
}

static __attribute__((aligned(16))) uint64_t orig_target_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                               uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h;
    return a + 100u;
}

static FxResult host_io_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *out) {
    (void)ctx;
    uint64_t (*fn)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t) =
        (void *)(uintptr_t)b->address;
    *out = fn(args[0], args[1], args[2], args[3], args[4], args[5], args[6], args[7]);
    return FX_OK;
}

static void test_hooks_survivors(void) {
    FxHookRegistry reg;
    memset(&reg, 0, sizeof(reg));
    g_hook_reg_ptr = &reg;
    _Alignas(8) uintptr_t table_slot = (uintptr_t)orig_target_fn;
    uint8_t dummy_fn_code[16] __attribute__((aligned(16))) = {0};

    FxNamedBinding binds[4];
    memset(binds, 0, sizeof(binds));
    binds[0].name = "rtos.memory.allocate";
    binds[0].kind = FX_BIND_FUNCTION; binds[0].abi = FX_CALL_U64_8; binds[0].version = 1u;
    binds[0].address = (uintptr_t)hook_cb_alloc;
    binds[1].name = "rtos.memory.release";
    binds[1].kind = FX_BIND_FUNCTION; binds[1].abi = FX_CALL_U64_8; binds[1].version = 1u;
    binds[1].address = (uintptr_t)hook_cb_free;
    binds[2].name = "demo.table";
    binds[2].kind = FX_BIND_TABLE; binds[2].abi = FX_CALL_BYTES; binds[2].version = 1u;
    binds[2].flags = FX_BIND_READ | FX_BIND_WRITE; binds[2].bytes = sizeof(uintptr_t);
    binds[2].address = (uintptr_t)&table_slot;
    binds[3].name = "demo.code";
    binds[3].kind = FX_BIND_FUNCTION; binds[3].abi = FX_CALL_U64_8; binds[3].version = 1u;
    binds[3].address = (uintptr_t)dummy_fn_code;

    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.bindings = binds;
    plat.count = 4u;
    plat.io.call = host_io_call;

    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* Open table binding & function binding on owner */
    FxServiceRequest req;
    FxServiceReply rep;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_PLATFORM; req.arg[0] = FX_BIND_OPEN; req.bytes = 64u;
    strcpy((char *)req.data, "demo.table");
    assert(fx_platform_dispatch(&owner, &req, &rep) == FX_OK);
    uint64_t tbl_tok = rep.value[0];

    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_PLATFORM; req.arg[0] = FX_BIND_OPEN; req.bytes = 64u;
    strcpy((char *)req.data, "demo.code");
    assert(fx_platform_dispatch(&owner, &req, &rep) == FX_OK);
    uint64_t code_tok = rep.value[0];

    /* 1. Attach first hook with aligned (p+1) page check (kills hooks.c:142 p+1 -> p+2) */
    g_hook_align_p1 = 1;
    uint64_t cookie1 = 0u;
    FxNamedBinding hbind = {0};
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 101u, &cookie1, NULL, NULL) == FX_OK);
    g_hook_align_p1 = 0;
    g_last_hook_page_p = 0u;
    int live_after_page_and_h1 = g_hook_live;
    assert(live_after_page_and_h1 == 2); /* page + Hook1 */

    /* Detach unpinned Hook1 -> MUST release Hook1 storage (kills hooks.c:250 SKIP:hook_release) */
    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 101u, &cookie1, NULL, NULL) == FX_OK);
    assert(cookie1 == 0u);
    assert(g_hook_live == 1); /* only page remains retained */

    /* 2. Budget exact boundary in reserve() (kills hooks.c:99 REL:>->>= and RET:0->1) */
    uint32_t saved_used = atomic_load(&reg.used);
    FxHookPage *pg = atomic_load(&reg.pages);
    assert(pg != NULL);
    /* Determine exact sizeof(Hook) from cell storage recorded during attach */
    uint64_t cookie_probe = 0u;
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 102u, &cookie_probe, NULL, NULL) == FX_OK);
    uint32_t hook_struct_bytes = atomic_load(&reg.used) - saved_used;
    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 102u, &cookie_probe, NULL, NULL) == FX_OK);

    /* Exact remaining budget == hook_struct_bytes MUST succeed */
    atomic_store(&reg.used, FX_HOOK_BUDGET - hook_struct_bytes);
    uint64_t cookie_exact = 0u;
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 103u, &cookie_exact, NULL, NULL) == FX_OK);
    assert(atomic_load(&reg.used) == FX_HOOK_BUDGET);
    /* Now 1 byte over budget MUST fail with FX_BUDGET */
    uint64_t cookie_over = 0u;
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 104u, &cookie_over, NULL, NULL) == FX_BUDGET);
    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 103u, &cookie_exact, NULL, NULL) == FX_OK);
    atomic_store(&reg.used, saved_used);

    /* 3. Attach Hook A (will be installed, state==3u) and Hook B (unpublished, state==2u) */
    uint64_t cookie_a = 0u, cookie_b = 0u;
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 201u, &cookie_a, NULL, NULL) == FX_OK);
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 202u, &cookie_b, NULL, NULL) == FX_OK);

    /* Upload valid program to Hook A: before sets r[8]=777 and returns FX_EMPTY via FX_VM_RETURN */
    FxHookProgram prog;
    memset(&prog, 0, sizeof(prog));
    prog.abi = 1u;
    prog.bytes = sizeof(prog);
    prog.before_count = 2u;
    prog.table = tbl_tok;
    prog.offset = 0u;
    prog.expected = (uintptr_t)orig_target_fn;
    prog.before[0] = (FxHookInstruction){FX_VM_CONSTANT, 8u, 0u, 0u, 777u};
    prog.before[1] = (FxHookInstruction){FX_VM_RETURN, 0u, 0u, 0u, 0u};

    /* Helper lambda-style upload via BEGIN + APPEND chunks */
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_BEGIN; req.arg[3] = sizeof(prog);
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 201u, &cookie_a, &req, &rep) == FX_OK);
    for (uint32_t off = 0u; off < sizeof(prog); ) {
        uint32_t chunk = sizeof(prog) - off;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_INTERCEPT_APPEND; req.arg[3] = off; req.bytes = chunk;
        memcpy(req.data, (const uint8_t *)&prog + off, chunk);
        assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 201u, &cookie_a, &req, &rep) == FX_OK);
        off += chunk;
    }

    /* Policy allocation failure on COMMIT MUST return FX_BUDGET (kills hooks.c:180) */
    g_hook_fail_next = 1;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 201u, &cookie_a, &req, &rep) == FX_BUDGET);

    /* Invalid table handle on Hook B MUST return FX_STALE (kills hooks.c:208) */
    FxHookProgram bad_tbl_prog = prog;
    bad_tbl_prog.table = 0xdeadbeefULL;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_BEGIN; req.arg[3] = sizeof(bad_tbl_prog);
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 202u, &cookie_b, &req, &rep) == FX_OK);
    for (uint32_t off = 0u; off < sizeof(bad_tbl_prog); ) {
        uint32_t chunk = sizeof(bad_tbl_prog) - off;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_INTERCEPT_APPEND; req.arg[3] = off; req.bytes = chunk;
        memcpy(req.data, (const uint8_t *)&bad_tbl_prog + off, chunk);
        assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 202u, &cookie_b, &req, &rep) == FX_OK);
        off += chunk;
    }
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 202u, &cookie_b, &req, &rep) == FX_STALE);

    /* Real COMMIT on Hook A: upload buffer MUST be freed (kills hooks.c:221 SKIP:hook_release) */
    int live_before_commit = g_hook_live;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 201u, &cookie_a, &req, &rep) == FX_OK);
    /* Policy (+1) allocated and upload (-1) released => net 0 change! */
    assert(g_hook_live == live_before_commit);

    /* Query RESOURCES with 1 installed (state==3) and 1 unpublished (state==2) (kills hooks.c:288,289) */
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_RESOURCES;
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 201u, &cookie_a, &req, &rep) == FX_OK);
    FxHookResources hres;
    memcpy(&hres, rep.data, sizeof(hres));
    assert(hres.unpublished == 1u);
    assert(hres.installed == 1u);
    assert(hres.reserved == 0u);
    assert(hres.retained == 0u);

    /* Invoke Hook A while RUNNING -> returns 777; while owner.phase == FX_OWNER_FAULT (gate NOT closed!)
     * MUST bypass policy and call orig_target_fn(5) == 105 (kills hooks.c:40 && -> ||)! */
    FxHookCell *cell_a = (FxHookCell *)(uintptr_t)cookie_a;
    assert(fx_hook_invoke(5u, 0, 0, 0, 0, 0, 0, 0, cell_a) == 777u);
    atomic_store(&owner.phase, FX_OWNER_FAULT);
    assert(fx_hook_invoke(5u, 0, 0, 0, 0, 0, 0, 0, cell_a) == 105u);
    atomic_store(&owner.phase, FX_OWNER_RUNNING);

    /* 4. Exact max positive AArch64 B displacement diff == ((1<<27) - 4) on CODE_PATCH (kills hooks.c:199) */
    uint64_t cookie_cp = 0u;
    assert(fx_hook_resource(&reg, FX_RESOURCE_ATTACH, &hbind, &owner, 203u, &cookie_cp, NULL, NULL) == FX_OK);
    FxHookCell *cell_cp = (FxHookCell *)(uintptr_t)cookie_cp;
    /* Find entry address of cell_cp: p->code + idx * 32 */
    uint32_t cell_idx = (uint32_t)(cell_cp - pg->cells);
    uintptr_t cp_entry = (uintptr_t)(pg->code + cell_idx * 32u);
    /* Set binds[3].address so target_addr = binds[3].address + 0 satisfies cp_entry - target_addr == (1<<27) - 4 */
    binds[3].address = (uint64_t)((int64_t)cp_entry - ((INT64_C(1) << 27) - 4));
    FxHookCodePatch cpreq = {.function_binding = code_tok, .target_offset = 0u, .expected_insn = 0xd503201fu, .reserved = 0u};
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_CODE_PATCH; req.bytes = sizeof(cpreq);
    memcpy(req.data, &cpreq, sizeof(cpreq));
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 203u, &cookie_cp, &req, &rep) == FX_OK);

    FxHookProgramV1 v1p;
    memset(&v1p, 0, sizeof(v1p));
    v1p.abi = 1u; v1p.bytes = sizeof(v1p); v1p.table = tbl_tok; v1p.expected = (uintptr_t)orig_target_fn;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_BEGIN; req.arg[3] = sizeof(v1p);
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 203u, &cookie_cp, &req, &rep) == FX_OK);
    for (uint32_t off = 0u; off < sizeof(v1p); ) {
        uint32_t chunk = sizeof(v1p) - off;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_INTERCEPT_APPEND; req.arg[3] = off; req.bytes = chunk;
        memcpy(req.data, (const uint8_t *)&v1p + off, chunk);
        assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 203u, &cookie_cp, &req, &rep) == FX_OK);
        off += chunk;
    }
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(&reg, FX_RESOURCE_CALL, &hbind, &owner, 203u, &cookie_cp, &req, &rep) == FX_OK);

    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 203u, &cookie_cp, NULL, NULL) == FX_OK);
    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 202u, &cookie_b, NULL, NULL) == FX_OK);
    assert(fx_hook_resource(&reg, FX_RESOURCE_DETACH, &hbind, &owner, 201u, &cookie_a, NULL, NULL) == FX_OK);

    /* Free retained Hook allocations & page so LSan sees 0 leaks */
    free(((AlignedHdr *)(void *)atomic_load(&pg->cells[cell_idx].slot))[-1].base);
    free(((AlignedHdr *)(void *)atomic_load(&cell_a->slot))[-1].base);
    free(((AlignedHdr *)pg)[-1].base);
    fx_platform_destroy(&owner);
}

static void *std_idx_alloc(void *ctx, uint32_t bytes) {
    int *cnt = (int *)ctx;
    if (cnt) ++(*cnt);
    return calloc(1u, bytes ? bytes : 1u);
}
static void std_idx_free(void *ctx, void *p) {
    if (!p) return;
    int *cnt = (int *)ctx;
    if (cnt) --(*cnt);
    free(p);
}

static void test_extensions_survivors(void) {
    /* 1. fxi_ext_equal 64-byte unterminated buffers (kills extensions.c:11 REL:<->= via ASan & OBO:64->63) */
    char a64[64], b64[64];
    memset(a64, 'a', 64u);
    memset(b64, 'a', 64u);
    assert(fxi_ext_equal(a64, b64) == 0);
    char a63[64], b63[64];
    memset(a63, 'a', 63u); a63[63] = '\0';
    memset(b63, 'a', 63u); b63[63] = '\0';
    assert(fxi_ext_equal(a63, b63) == 1);

    /* 2. fxi_ext_name_valid exact ASCII boundaries 33 ('!') and 126 ('~') (kills extensions.c:18, 22 x2) */
    assert(fxi_ext_name_valid(NULL) == 0);
    assert(fxi_ext_name_valid("") == 0);
    assert(fxi_ext_name_valid(" ") == 0);
    assert(fxi_ext_name_valid("!") == 1);
    assert(fxi_ext_name_valid("~") == 1);
    assert(fxi_ext_name_valid("\x7f") == 0);

    /* 3. fx_extensions_create exact sizeof(FxExtensionDomain) budget (kills extensions.c:74 REL:<->=) */
    int live = 0;
    FxIndexMemory mem = {&live, std_idx_alloc, std_idx_free};
    assert(fx_extensions_create(mem, (uint32_t)sizeof(FxExtensionDomain) - 1u) == NULL);
    FxExtensionDomain *d_min = fx_extensions_create(mem, (uint32_t)sizeof(FxExtensionDomain));
    assert(d_min != NULL);
    std_idx_free(&live, d_min);
    assert(live == 0);

    /* 4. Periodic timer expirations +1u & saturation boundary, busy stop, stream close, unlock (kills 126,131,151,185,188) */
    FxExtensionDomain *d = fx_extensions_create(mem, 65536u);
    assert(d != NULL);
    FxNamedBinding ext_b = {0};
    ext_b.name = "demo.ext"; ext_b.kind = FX_BIND_FUNCTION; ext_b.abi = FX_CALL_U64_8; ext_b.version = 1u; ext_b.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = &ext_b; plat.count = 1u;
    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    Client *cl = NULL;
    assert(fxi_ext_client(d, &owner, &cl) == FX_OK && cl != NULL);

    Timer *t1 = fxi_ext_allocate_unlocked(d, (uint32_t)sizeof(Timer));
    Timer *t2 = fxi_ext_allocate_unlocked(d, (uint32_t)sizeof(Timer));
    assert(t1 && t2);
    t1->info.armed = 1u; t1->info.deadline_ms = 100u; t1->info.period_ms = 50u;
    t2->info.armed = 1u; t2->info.deadline_ms = UINT64_MAX - 100u; t2->info.period_ms = 100u;
    t1->next = t2;
    cl->timers = t1;
    cl->timers_armed = 2u;
    atomic_store(&owner.tick_subscriptions, 1u);

    fx_extensions_pulse(&owner, 100u);
    assert(t1->info.expirations == 1u); /* kills +1u -> +2u (126) */
    assert(t1->info.deadline_ms == 150u && t1->info.armed == 1u);

    fx_extensions_pulse(&owner, UINT64_MAX - 100u);
    /* n == 1 == (UINT64_MAX - (UINT64_MAX - 100)) / 100 => MUST stay armed at UINT64_MAX (kills 131 > -> >=)! */
    assert(t2->info.armed == 1u && t2->info.deadline_ms == UINT64_MAX);

    /* Busy c->lock MUST return FX_BUSY (kills extensions.c:151) */
    atomic_store(&cl->lock, 1u);
    assert(fx_extensions_stop(&owner) == FX_BUSY);
    atomic_store(&cl->lock, 0u);

    /* Active stream MUST be closed by fx_extensions_stop and d->lock MUST be unlocked (kills 185 & 188) */
    _Alignas(64) uint8_t sbuf[1024];
    assert(fx_stream_init(sbuf, sizeof(sbuf), 2u, 64u, 1u) == FX_OK);
    FxStream *st = (FxStream *)sbuf;
    Stream snode;
    memset(&snode, 0, sizeof(snode));
    snode.owner = &owner;
    snode.info.active = 1u;
    snode.info.address = (uintptr_t)st;
    d->streams = &snode;

    assert(fx_extensions_stop(&owner) == FX_OK);
    assert(atomic_load(&st->closed) == 1u);
    assert(atomic_load(&d->lock) == 0u);

    d->streams = NULL;
    fxi_ext_release_unlocked(d, cl, (uint32_t)sizeof(*cl));
    std_idx_free(&live, d);
    assert(live == 0);
    fx_platform_destroy(&owner);
}

/* Resident helpers */
static int g_res_mem_live = 0, g_res_src_live = 0, g_res_fail_at = 0, g_res_alloc_seq = 0;
static void *res_mem_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    if (g_res_fail_at && ++g_res_alloc_seq == g_res_fail_at) return NULL;
    ++g_res_mem_live;
    return calloc(1u, bytes ? bytes : 1u);
}
static void res_mem_free(void *ctx, void *p) {
    (void)ctx;
    if (p) { --g_res_mem_live; free(p); }
}
static void *res_src_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    ++g_res_src_live;
    return calloc(1u, bytes ? bytes : 1u);
}
static void res_src_free(void *ctx, void *p) {
    (void)ctx;
    if (p) { --g_res_src_live; free(p); }
}
static FxResult res_protect_ok(void *ctx, FxPlatformOwner *o, uint8_t *addr, uint32_t bytes, uint32_t perms) {
    (void)ctx; (void)o; (void)addr; (void)bytes; (void)perms; return FX_OK;
}
static const uint8_t *g_res_pkg_buf = NULL;
static uint32_t g_res_pkg_len = 0u;
static FxResult g_res_read_override = FX_OK;
static FxResult res_io_read(void *ctx, const char *name, uint8_t *dst, uint32_t cap, uint32_t *got) {
    (void)ctx; (void)name;
    if (g_res_read_override != FX_OK) return g_res_read_override;
    assert(cap >= g_res_pkg_len);
    memcpy(dst, g_res_pkg_buf, g_res_pkg_len);
    *got = g_res_pkg_len;
    return FX_OK;
}

static uint32_t build_min_native_wlm(uint8_t *pkg, const uint8_t fw[32], uint8_t whole_sha[32]) {
    /* Build a valid 128B header + 1 segment (24B) + 16B payload v4 native resident .wlm */
    memset(pkg, 0, 256u);
    uint32_t hdr_bytes = 128u, seg_off = 128u, data_off = 160u, total = 176u;
    memcpy(pkg, "FENESTRA", 8u);
    uint32_t v4 = 4u, abi = FX_ABI, isa = FX_ISA_AARCH64, img_bytes = 4096u, entry_off = 0u, segs = 1u, rels = 0u;
    memcpy(pkg + 8u, &v4, 4u);
    memcpy(pkg + 12u, &hdr_bytes, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img_bytes, 4u);
    memcpy(pkg + 96u, &entry_off, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 104u, &rels, 4u);
    uint32_t entry_abi = FX_MODULE_ENTRY_NATIVE;
    memcpy(pkg + 116u, &entry_abi, 4u);

    uint32_t s_img_off = 0u, s_file_off = data_off, s_fbytes = 16u, s_mbytes = 16u;
    uint32_t s_flags = FX_READ | FX_EXECUTE, s_align = 16u;
    memcpy(pkg + seg_off + 0u, &s_img_off, 4u);
    memcpy(pkg + seg_off + 4u, &s_file_off, 4u);
    memcpy(pkg + seg_off + 8u, &s_fbytes, 4u);
    memcpy(pkg + seg_off + 12u, &s_mbytes, 4u);
    memcpy(pkg + seg_off + 16u, &s_flags, 4u);
    memcpy(pkg + seg_off + 20u, &s_align, 4u);
    uint32_t ret_insn = 0xd65f03c0u;
    memcpy(pkg + data_off, &ret_insn, 4u);

    uint8_t body_sha[32];
    fx_sha256(pkg + 128u, total - 128u, body_sha);
    memcpy(pkg + 56u, body_sha, 32u);
    fx_sha256(pkg, total, whole_sha);
    return total;
}

static int res_enter_fail(void *ctx, uintptr_t addr, const FxNativeBootstrap *b, FxNativeExports *e) {
    (void)ctx; (void)addr; (void)b; (void)e;
    return -1; /* fail entry -> transitions resident into FX_RESIDENT_FAULT! */
}

static void test_resident_survivors(void) {
    FxNamedBinding rb = {0};
    rb.name = "demo.res"; rb.kind = FX_BIND_FUNCTION; rb.abi = FX_CALL_U64_8; rb.version = 1u; rb.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.model = "TestCam";
    plat.firmware = "1.0";
    plat.bindings = &rb;
    plat.count = 1u;
    memset(plat.module_identity, 0x42, 32u);
    uint8_t pkg[256], wsha[32];
    uint32_t plen = build_min_native_wlm(pkg, plat.module_identity, wsha);
    g_res_pkg_buf = pkg;
    g_res_pkg_len = plen;

    FxDiscoveredModule ent;
    memset(&ent, 0, sizeof(ent));
    strcpy(ent.id, "resmod");
    strcpy(ent.file, "resmod.wlm");
    ent.enabled = 1u;
    ent.entry_abi = FX_MODULE_ENTRY_NATIVE;
    ent.bytes = plen;
    ent.image_bytes = 4096u;
    memcpy(ent.digest, wsha, 32u);

    FxModuleDirectory io = {0};
    io.read = res_io_read;
    FxResidentHost host = {0};
    host.memory = (FxIndexMemory){0, res_mem_alloc, res_mem_free};
    host.source_memory = (FxIndexMemory){0, res_src_alloc, res_src_free};
    host.protect = res_protect_ok;
    host.enter = res_enter_fail;

    /* 1. Exact image_bytes == FX_RESIDENT_IMAGE_LIMIT MUST pass arg check and call io.read (kills resident.c:330) */
    FxDiscoveredModule lim_ent = ent;
    lim_ent.image_bytes = FX_RESIDENT_IMAGE_LIMIT;
    g_res_read_override = FX_IO;
    FxResident *r_lim = NULL;
    assert(fx_resident_start(&r_lim, &plat, &lim_ent, 1u, 1u, &io, host) == FX_IO);
    assert(g_res_mem_live == 0 && g_res_src_live == 0);
    g_res_read_override = FX_OK;

    /* 2. Fail 2nd host.memory.allocate (r->allocation OOM) -> BOTH r and source MUST be freed (kills 376 & 378)! */
    g_res_alloc_seq = 0;
    g_res_fail_at = 2;
    FxResident *r_oom = NULL;
    assert(fx_resident_start(&r_oom, &plat, &ent, 1u, 1u, &io, host) == FX_BUDGET);
    assert(r_oom == NULL);
    assert(g_res_mem_live == 0 && g_res_src_live == 0);
    g_res_fail_at = 0;

    /* 3. Start resident whose enter() returns -1 -> settles into FX_RESIDENT_FAULT; then lock poll_lock=1
     *    and verify lock-free poll_fast returns FX_RESIDENT_FAULT error instead of FX_BUSY (kills 132)! */
    FxResident *r_flt = NULL;
    FxResult sr = fx_resident_start(&r_flt, &plat, &ent, 1u, 1u, &io, host);
    assert(sr != FX_OK && r_flt != NULL);
    for (int step = 0; step < 8; ++step) (void)fx_resident_poll(r_flt);
    FxResult settled = fx_resident_poll(r_flt);
    assert(settled != FX_OK && settled != FX_BUSY);
    /* Locate poll_lock word right after request_lock inside FxResident by matching ctrl & setting poll_lock=1 */
    /* Public FxResident layout mirrors resident.c struct prefix after FxPlatformOwner+FxServiceOwner+... */
    struct ResMirror {
        FxPlatformOwner owner;
        FxServiceOwner service;
        FxNativeBootstrap bootstrap;
        FxNativeExports exports;
        FxResidentHost host;
        FxModule module;
        FxDiscoveredModule entry;
        void *allocation;
        uint8_t *image;
        _Atomic uint64_t ctrl;
        _Atomic uint32_t request_lock, poll_lock;
    } *rm = (struct ResMirror *)(void *)r_flt;
    atomic_store(&rm->poll_lock, 1u);
    assert(fx_resident_poll(r_flt) == settled); /* poll_fast returns settled without touching poll_lock! */
    atomic_store(&rm->poll_lock, 0u);
    fx_platform_destroy(fx_resident_owner(r_flt));
    if (rm->allocation) res_mem_free(NULL, rm->allocation);
    res_mem_free(NULL, r_flt);
    assert(g_res_mem_live == 0 && g_res_src_live == 0);
}

/* MMU engine & NOR CPU helpers */
static int g_l3_live = 0, g_l3_fail_at = 0, g_l3_seq = 0, g_l3_bump_race = 0;
static FxNativeL3Pool *g_race_pool = NULL;
static uint32_t g_race_need = 0u;
static void *l3_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_l3_fail_at && ++g_l3_seq == g_l3_fail_at) return NULL;
    if (g_l3_bump_race == 1) {
        g_l3_bump_race = 2;
        atomic_store(&g_race_pool->counts, ((uint64_t)g_race_need << 32u) | g_race_need);
    }
    ++g_l3_live;
    void *p = NULL;
    assert(posix_memalign(&p, 4096u, ((size_t)bytes + 4095u) & ~(size_t)4095u) == 0);
    memset(p, 0, bytes);
    return p;
}
static void l3_free(void *p) {
    if (p) { --g_l3_live; free(p); }
}
static FxResult l3_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa) {
    (void)ctx; *pa = (uint64_t)va; return FX_OK;
}
static uint64_t g_pa_to_va_hit = 0u;
static uint64_t custom_pa_to_va(void *ctx, uint64_t pa) {
    uintptr_t expected = (uintptr_t)ctx;
    if (pa == (uint64_t)expected) { ++g_pa_to_va_hit; }
    return 0u;
}

static int g_mtx_rc = 0;
static _Atomic uint32_t g_spin_saw_lock0 = 0u;
static int32_t spin_ok(void *lk) {
    if (lk) atomic_store(&g_spin_saw_lock0, ((const uint8_t *)lk)[0]);
    return 0;
}
static void *nor_ready_waiter_thr(void *arg) {
    (void)arg;
    uint64_t tok = fx_native_mmu_lock_enter(spin_ok, NULL, NULL);
    assert(tok == 1u);
    assert(fx_native_mmu_lock_leave(tok, spin_ok, NULL, NULL) == 0);
    return NULL;
}
static int32_t mock_mlock(int32_t m) { (void)m; return g_mtx_rc; }
static int32_t mock_munlock(int32_t m) { (void)m; return 0; }
static int32_t mock_post(int32_t e, uint32_t f) { (void)e; (void)f; return 0; }
static int32_t mock_wait(int32_t e, uint32_t f, uint32_t m, uint32_t *r) { (void)e; (void)m; *r = f; return 0; }
static int32_t mock_clear(int32_t e, uint32_t f) { (void)e; (void)f; return 0; }
static int32_t mock_transex(void *v, uint64_t va, uint64_t *pa, int32_t asid) {
    (void)v; (void)asid;
    if (va == g_probe_valid_page) { *pa = g_probe_valid_pa; return 0; }
    return -26;
}
static void dummy_cb(void) {}

static void test_mmu_and_nor_cpu_survivors(void) {
    /* native_mmu_engine.c:47 NULL out -> FX_ARGUMENT */
    assert(fx_native_mmu_geometry_from_regs(0x200803519ULL, 2ULL, 0xffULL, NULL) == FX_ARGUMENT);
    FxNativeMmuGeometry geo;
    assert(fx_native_mmu_geometry(&geo) == FX_OK);

    /* native_mmu_engine.c:110, 113, 124, 154, 155, 197 */
    assert(fx_native_l3_pool_find_va(NULL, 4096u) == 0u);
    FxNativeL3Pool pool;
    fx_native_l3_pool_init(&pool, 4u);
    assert(fx_native_l3_pool_find_va(&pool, 4097u) == 0u); /* unaligned pa -> 0u (197) */

    /* L110: need_free > max_t -> FX_BUDGET AND pool.lock == 0u! */
    assert(fx_native_l3_pool_ensure(&pool, 5u, l3_alloc, l3_free, l3_va_to_pa, NULL) == FX_BUDGET);
    assert(atomic_load(&pool.lock) == 0u);

    /* L113: total_t >= max_t -> FX_BUDGET AND pool.lock == 0u! */
    atomic_store(&pool.counts, (UINT64_C(4) << 32u) | 0u);
    assert(fx_native_l3_pool_ensure(&pool, 1u, l3_alloc, l3_free, l3_va_to_pa, NULL) == FX_BUDGET);
    assert(atomic_load(&pool.lock) == 0u);
    atomic_store(&pool.counts, 0u);

    /* L124: 2nd alloc (raw) fails -> FX_BUDGET and chunk freed! */
    g_l3_seq = 0; g_l3_fail_at = 2;
    assert(fx_native_l3_pool_ensure(&pool, 1u, l3_alloc, l3_free, l3_va_to_pa, NULL) == FX_BUDGET);
    assert(g_l3_live == 0 && atomic_load(&pool.lock) == 0u);
    g_l3_fail_at = 0;

    /* L154 & L155: concurrent producer populates free_t == need_free while unlocked on a 64-table pool
     * (so cur_total_t < max_t && take <= max_t - cur_total_t -> ONLY free_t >= need_free discards redundant chunk! Kills AM278!) */
    FxNativeL3Pool race_pool;
    fx_native_l3_pool_init(&race_pool, 64u);
    g_race_pool = &race_pool; g_race_need = 2u; g_l3_bump_race = 1;
    assert(fx_native_l3_pool_ensure(&race_pool, 2u, l3_alloc, l3_free, l3_va_to_pa, NULL) == FX_OK);
    assert(atomic_load(&race_pool.lock) == 0u && g_l3_live == 0);
    g_l3_bump_race = 0;
    atomic_store(&race_pool.counts, 0u);

    /* L222: table_pa - mmu->physical_pool == span MUST NOT index mmu->pool + span; MUST fall through to pa_to_va! */
    _Alignas(4096) uint64_t l1_root[512];
    _Alignas(4096) uint64_t pool_pages[2][512]; /* pages = 1 -> span = 4096; pool_pages[1] is just outside span! */
    _Alignas(4096) uint64_t ext_l2[512];
    memset(l1_root, 0, sizeof(l1_root));
    memset(pool_pages, 0, sizeof(pool_pages));
    memset(ext_l2, 0, sizeof(ext_l2));
    FxNativeMmuContext mmu;
    memset(&mmu, 0, sizeof(mmu));
    mmu.root = (uintptr_t)l1_root;
    mmu.physical_root = (uint64_t)(uintptr_t)l1_root;
    mmu.pool = (uintptr_t)pool_pages[0];
    mmu.physical_pool = (uint64_t)(uintptr_t)pool_pages[0];
    mmu.pages = 1u; /* span = 4096 */
    /* Put a bogus leaf in pool_pages[1][0] so if table_pa == physical_pool + 4096 wrongly resolves to pool+span, walk returns FX_OK! */
    pool_pages[1][0] = UINT64_C(0x40000000) | 0x701u; /* L2 1u block */
    l1_root[0] = ((uint64_t)(uintptr_t)pool_pages[1]) | 3u;
    assert(fx_native_mmu_walk_locked(&mmu, &pool, &geo, (uint64_t)(uintptr_t)l1_root, 0u, custom_pa_to_va, (void *)pool_pages[1], NULL, NULL, NULL) == FX_CAPABILITY);
    assert(g_pa_to_va_hit > 0u);

    /* L439: All 6 scratch candidates mapped -> fx_native_mmu_patch_ddr_in_place returns FX_BUSY without OOB read! */
    memset(l1_root, 0, sizeof(l1_root));
    /* Candidate VAs are all in [0x70000000, 0x7c000000], which share L1 index 1 (1GiB..2GiB)! Map L1[1] as 1GiB block! */
    l1_root[1] = UINT64_C(0x40000000) | 0x701u;
    uint32_t patch_word = 0x12345678u;
    assert(fx_native_mmu_patch_ddr_in_place(&mmu, &pool, &geo, 0x40001000ULL, 0x40001000ULL, &patch_word, 4u, NULL, NULL, NULL) == FX_BUSY);

    /* --- native_nor_cpu.c survivors (50 x2, 69, 118, 120, 168, 235, 236, 240, 241, 269, 358, 426) --- */
    memset(&g_nor_state, 0, sizeof(g_nor_state));
    /* L69: s != NULL, spin_try == NULL -> returns 0u (kills || -> &&)! */
    assert(fx_native_mmu_lock_enter(NULL, NULL, NULL) == 0u);

    /* L50: ensure_spinlock_ready initializes lock[0]=0xff and enabled=2u; when enabled==2u, does NOT overwrite lock[0]! */
    uint64_t tok = fx_native_mmu_lock_enter(spin_ok, NULL, NULL);
    assert(tok == 1u && atomic_load(&g_nor_state.enabled) == 2u && g_nor_state.lock[0] == 0xffu);
    assert(fx_native_mmu_lock_leave(tok, spin_ok, NULL, NULL) == 0);
    g_nor_state.lock[0] = 0xfeu;
    tok = fx_native_mmu_lock_enter(spin_ok, NULL, NULL);
    assert(tok == 1u && g_nor_state.lock[0] == 0xfeu); /* kills enabled == 2u -> != 2u! */
    assert(fx_native_mmu_lock_leave(tok, spin_ok, NULL, NULL) == 0);

    /* L50 OBO (AM292: enabled == 2u -> == 1u): waiter thread MUST spin while enabled == 1u until lock[0] == 0xffu & enabled == 2u! */
    g_nor_state.lock[0] = 0xAAu;
    atomic_store(&g_spin_saw_lock0, 0u);
    atomic_store(&g_nor_state.enabled, 1u);
    pthread_t nor_thr;
    assert(pthread_create(&nor_thr, NULL, nor_ready_waiter_thr, NULL) == 0);
    struct timespec ts_wait = {0, 5000000L};
    nanosleep(&ts_wait, NULL);
    g_nor_state.lock[0] = 0xffu;
    atomic_store_explicit(&g_nor_state.enabled, 2u, memory_order_release);
    assert(pthread_join(nor_thr, NULL) == 0);
    assert(atomic_load(&g_spin_saw_lock0) == 0xffu); /* mutant == 1u skips wait and observes 0xAAu! */

    /* L118 (mutex == 0 -> FX_STATE), L120 (mutex_lock err -> FX_IO), L168 (NULL body -> FX_STATE) */
    int32_t mtx_val = 0, evt_val = 1;
    void (*cb_slot)(void) = NULL;
    g_mtx_rc = 0;

    _Alignas(4096) uint8_t ddr_pages[3][4096];
    memset(ddr_pages, 0x5Au, sizeof(ddr_pages));
    FxNorCpuRange prot_range = {(uint64_t)(uintptr_t)ddr_pages[1], (uint64_t)(uintptr_t)ddr_pages[1] + 256u};
    _Alignas(4096) uint64_t root2_page[512];
    memset(root2_page, 0, sizeof(root2_page));
    mmu.private_roots = 1u;
    mmu.roots[0] = (uintptr_t)l1_root;
    mmu.roots[1] = (uintptr_t)l1_root;
    mmu.roots[2] = (uintptr_t)root2_page;

    FxNorCpuNativeProfile nprof;
    memset(&nprof, 0, sizeof(nprof));
    nprof.mmu = &mmu;
    nprof.mutex = &mtx_val;
    nprof.event = &evt_val;
    nprof.callback = &cb_slot;
    nprof.mutex_lock = mock_mlock;
    nprof.mutex_unlock = mock_munlock;
    nprof.post = mock_post;
    nprof.wait = mock_wait;
    nprof.clear = mock_clear;
    nprof.spin_try = spin_ok;
    nprof.spin_unlock = spin_ok;
    nprof.translate = mock_transex;
    nprof.ram_begin = (uint64_t)(uintptr_t)ddr_pages[0];
    nprof.ram_end = (uint64_t)(uintptr_t)ddr_pages[0] + sizeof(ddr_pages);
    if ((uint64_t)(uintptr_t)root2_page < nprof.ram_begin) nprof.ram_begin = (uint64_t)(uintptr_t)root2_page;
    if ((uint64_t)(uintptr_t)root2_page + 4096u > nprof.ram_end) nprof.ram_end = (uint64_t)(uintptr_t)root2_page + 4096u;
    nprof.protected_ranges = &prot_range;
    nprof.protected_count = 1u;

    assert(fx_native_nor_callback_request(dummy_cb, &nprof) == FX_STATE); /* mutex == 0 -> FX_STATE (118) */
    mtx_val = 1; g_mtx_rc = -5;
    assert(fx_native_nor_callback_request(dummy_cb, &nprof) == FX_IO);    /* mutex_lock err -> FX_IO (120) */
    g_mtx_rc = 0;

    FxNorCpuPort port = fx_native_nor_cpu_port(&nprof);
    assert(port.transaction(NULL, NULL, NULL) == FX_STATE);               /* NULL p/body -> FX_STATE (168) */

    /* L235, 236, 240, 241: read_page on [page0 + 4064, page0 + 4096) where ONLY page0 is mapped! */
    g_probe_mode = 1;
    g_probe_valid_page = (uint64_t)(uintptr_t)ddr_pages[0];
    g_probe_valid_pa = (uint64_t)(uintptr_t)ddr_pages[0];
    uint8_t rdst[32];
    memset(rdst, 0, sizeof(rdst));
    assert(port.read(&nprof, g_probe_valid_page + 4064u, rdst, 32u) == FX_OK);
    assert(rdst[0] == 0x5Au && rdst[31] == 0x5Au);

    /* L269: physical() at exact last page pa == ram_end - 4096 MUST return FX_OK! */
    g_probe_mode = 2;
    nprof.ram_begin = (uint64_t)(uintptr_t)ddr_pages[0];
    nprof.ram_end = (uint64_t)(uintptr_t)ddr_pages[0] + sizeof(ddr_pages);
    g_probe_valid_pa = nprof.ram_end - 4096u;
    uint64_t out_pa = 0u;
    assert(port.physical(&nprof, (uintptr_t)ddr_pages[2], &out_pa) == FX_OK && out_pa == g_probe_valid_pa);
    g_probe_mode = 0;

    /* L358: adjacent non-overlapping live data right at prot_range.end MUST return FX_OK! */
    assert(port.target_live_data(&nprof, prot_range.end, 16u) == FX_OK);
    assert(port.target_live_data(&nprof, prot_range.begin - 16u, 16u) == FX_OK);
    assert(port.target_live_data(&nprof, prot_range.begin, 16u) == FX_CAPABILITY);

    /* L426: overlap with mmu.roots[2] (index 2) MUST return FX_CAPABILITY! */
    nprof.ram_begin = 0x1000u;
    nprof.ram_end = UINT64_C(0x7ffffffff000);
    assert(port.target_live_data(&nprof, (uint64_t)(uintptr_t)root2_page, 16u) == FX_CAPABILITY);
}

/* Exercise public_sdk_headers + text.c + native_visibility.c + overlay_service.c + capacity.c + accounting.c */
static uint8_t g_txt_disk[512];
static uint32_t g_txt_len = 0u, g_txt_pos = 0u;
static int32_t txt_open(void *c, const char *p, uint32_t m) { (void)c; (void)p; g_txt_pos = 0u; return m == FX_TEXT_CREATE ? 1 : 2; }
static uint32_t txt_write(void *c, int32_t fd, const void *b, uint32_t n, uint32_t *d) {
    (void)c; (void)fd;
    memcpy(g_txt_disk, b, n); g_txt_len = n; *d = n; return 0u;
}
static uint32_t txt_read(void *c, int32_t fd, void *b, uint32_t n, uint32_t *d) {
    (void)c; (void)fd;
    uint32_t rem = g_txt_pos < g_txt_len ? (g_txt_len - g_txt_pos) : 0u;
    uint32_t take = rem < n ? rem : n;
    if (take) memcpy(b, g_txt_disk + g_txt_pos, take);
    g_txt_pos += take;
    *d = take;
    return 0u;
}
static uint32_t txt_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }

static FxNativePage g_vis_page;
static uint8_t g_vis_rows_box[512] __attribute__((aligned(8)));
static uint8_t g_vis_row_obj[256] __attribute__((aligned(8)));
static uint8_t g_vis_child_obj[256] __attribute__((aligned(8)));
static void *vis_cur_page(void) { return &g_vis_page; }
static void *vis_row_lookup(uint32_t id, void *rows) { (void)rows; return id == 10u ? g_vis_row_obj : NULL; }
static void *vis_child_lookup(void *row, uint32_t cid) { (void)row; return cid == 1u ? g_vis_child_obj : NULL; }
static void vis_set_active(void *obj, uint32_t a) { ((uint8_t *)obj)[0x28u] = (uint8_t)a; }
static uint32_t vis_row_draw(void *r, void *p) { (void)r; (void)p; return 1u; }
static void vis_hl(void *p, uint32_t i, uint32_t v) { (void)p; (void)i; (void)v; }
static uint32_t vis_cnt_rows(void *p, uint32_t k) { (void)p; (void)k; return 1u; }
static void vis_noop_pg(void *p) { (void)p; }

static void test_sdk_headers_and_branch_boosters(void) {
    /* SDK headers: fenestra_canvas.h, fenestra_native_namespace.h, fenestra_nor_file.h, fenestra_time.h */
    uint32_t acc = 0u;
    for (int ch = 32; ch <= 126; ++ch) acc += fx_glyph((char)ch, (uint32_t)(ch % 8));
    assert(acc > 0u && fx_yyuv(0x804020u) != 0u);
    uint8_t yy[32] = {0}, al[16] = {0};
    FxCanvas cv = {4u, 4u, yy, al, 8u, 4u};
    assert(fx_canvas_valid(&cv) == 1 && fx_canvas_valid(NULL) == 0);
    assert(fx_native_namespace_base(0x6fffu) == 0x7100u);
    assert(fx_native_namespace_base(0x1000u) == FX_NATIVE_FENESTRA_PAGE);
    char npath[FX_NOR_DECL_PATH_BYTES] = {0}, nout[160] = {0};
    strcpy(npath, "mods/test.nor");
    assert(fx_nor_decl_native_path_drive('A', npath, nout) == 1);
    assert(fx_path_is_windows_reserved("CON.nor", 7u) == 1);
    assert(fx_path_is_windows_reserved("COM1.nor", 8u) == 1);
    uint64_t scaled = 0u;
    assert(fx_time_scale(125000000ULL, 62500000u, 1000u, &scaled) == FX_OK && scaled == 2000ULL);
    assert(fx_time_scale(1ULL, 0u, 1000u, &scaled) == FX_ARGUMENT);

    /* src/text.c */
    FxTextFiles tf = {NULL, txt_open, txt_write, txt_read, txt_close};
    FxTextReport tr;
    memset(&tr, 0, sizeof(tr));
    assert(fx_text_write(NULL, &tr) == FX_ARGUMENT);
    assert(fx_text_write(&tf, &tr) == FX_OK && tr.state == FX_TEXT_SAVED);

    /* src/native_visibility.c */
    memset(&g_vis_page, 0, sizeof(g_vis_page));
    memset(g_vis_row_obj, 0, sizeof(g_vis_row_obj));
    *(uintptr_t *)(g_vis_row_obj + 0x48u) = (uintptr_t)vis_row_draw;
    FxNativeRow vrow = {{0}};
    vrow.word[6] = 10u;
    FxNativeDescriptor vdesc;
    memset(&vdesc, 0, sizeof(vdesc));
    vdesc.count = 1u;
    vdesc.rows = (uintptr_t)&vrow;
    g_vis_page.descriptor = (uintptr_t)&vdesc;
    g_vis_page.surface = (uintptr_t)g_vis_rows_box;
    g_vis_page.content = (uintptr_t)g_vis_rows_box;
    FxNativeVisibilityProfile vp = {
        .current_page = (uintptr_t)vis_cur_page,
        .row_lookup = (uintptr_t)vis_row_lookup,
        .child_lookup = (uintptr_t)vis_child_lookup,
        .set_active = (uintptr_t)vis_set_active,
        .row_draw = (uintptr_t)vis_row_draw,
        .row_bytes = 0xc0u,
        .arrow_child = 1u,
        .value_child = 1u,
    };
    assert(fx_native_row_visibility(&vp, &g_vis_page, 10u, 1) == FX_OK);
    assert(fx_native_row_draw_guard(g_vis_row_obj, NULL, NULL) == 1u);
    assert(fx_native_row_arrow(&vp, &g_vis_page, 10u, 1) == FX_OK);
    assert(fx_native_row_value_visibility(&vp, &g_vis_page, 10u, 1) == FX_OK);
    FxNativeLayoutProfile lp = {
        .current_page = (uintptr_t)vis_cur_page,
        .count_rows = (uintptr_t)vis_cnt_rows,
        .highlight = (uintptr_t)vis_hl,
        .reset_check = (uintptr_t)vis_hl,
        .repair_selection = (uintptr_t)vis_noop_pg,
        .place_rows = (uintptr_t)vis_noop_pg,
        .resize_canvas = (uintptr_t)vis_noop_pg,
        .prepare_viewport = (uintptr_t)vis_noop_pg,
        .scrollbar = (uintptr_t)vis_noop_pg,
    };
    assert(fx_native_row_reflow(&lp, &g_vis_page) == FX_OK);

    /* src/overlay_service.c */
    assert(fx_overlay_service_stop(NULL, 0u) == FX_ARGUMENT);
    FxOverlay ostore;
    memset(&ostore, 0, sizeof(ostore));
    ostore.generation = 1u;
    FxOverlayService osvc = {.store = &ostore, .actor = {.owner = 1u, .generation = 1u}};
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_SUBSTITUTION; q.generation = 1u; q.arg[0] = FX_SUBST_QUERY;
    assert(fx_overlay_service_call(&osvc, &q, &a) == FX_OK && a.value[0] == FX_OVERLAY_ABI);
    q.arg[0] = 999u;
    assert(fx_overlay_service_call(&osvc, &q, &a) == FX_CAPABILITY);
}

int main(void) {
    test_hooks_survivors();
    test_extensions_survivors();
    test_resident_survivors();
    test_mmu_and_nor_cpu_survivors();
    test_sdk_headers_and_branch_boosters();
    return 0;
}
'''
            srcs = [
                ROOT / 'src' / 'hooks.c',
                ROOT / 'src' / 'hook_vm.c',
                ROOT / 'src' / 'extensions.c',
                ROOT / 'src' / 'extensions_providers.c',
                ROOT / 'src' / 'extensions_streams.c',
                ROOT / 'src' / 'resident.c',
                ROOT / 'src' / 'native_mmu_engine.c',
                ROOT / 'src' / 'mmu_geometry.c',
                ROOT / 'src' / 'native_nor_cpu.c',
                ROOT / 'src' / 'overlay.c',
                ROOT / 'src' / 'overlay_bulk.c',
                ROOT / 'src' / 'overlay_file.c',
                ROOT / 'src' / 'overlay_ranges.c',
                ROOT / 'src' / 'overlay_service.c',
                ROOT / 'src' / 'native_visibility.c',
                ROOT / 'src' / 'text.c',
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'stream.c',
                ROOT / 'src' / 'accounting.c',
                ROOT / 'src' / 'capacity.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
                ROOT / 'src' / 'slot_pool.c',
            ]
            _build_and_run(
                td,
                'w4_01_main',
                srcs,
                c_src,
                extra_cflags=[
                    '-include', to_runner_path(mock_tr_h),
                    '-DFX_PORT_DDR_MIN=0ULL',
                    '-DFX_PORT_DDR_MAX=0xFFFFFFFFFFFFFFFFULL',
                ],
            )

    def test_02_module_manager_bus_runtime_and_capture_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t02_') as tmp:
            td = Path(tmp)
            c_src = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fenestra.h"
#include "fenestra_module.h"
#include "fenestra_module_bus.h"
#include "fenestra_module_manager.h"
#include "fenestra_capture.h"
#include "fenestra_native_ui.h"
#include "fenestra_extensions.h"
#include "fenestra_port_services.h"
#include "fenestra_resident.h"
#include "fenestra_native_title.h"
#include "fenestra_accounting.h"
#include "fenestra_sha256.h"
#include "internal/platform_internal.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }

static int g_bus_live = 0;
static void *bus_alloc(void *ctx, uint32_t bytes) {
    (void)ctx; ++g_bus_live; return calloc(1u, bytes ? bytes : 1u);
}
static void bus_free(void *ctx, void *p) {
    (void)ctx; if (p) { --g_bus_live; free(p); }
}

static void test_runtime_survivors(void) {
    FxRuntime r;
    memset(&r, 0, sizeof(r));
    /* L14: valid(&r) when abi != FX_ABI MUST fail even when r != NULL! */
    r.abi = 0xdeadbeefu;
    assert(fx_poll(&r, 0u) == FX_ARGUMENT);
    assert(fx_begin(NULL, 0u, 1024u, 0u, 10u) == FX_ARGUMENT);

    fx_init(&r, 0x3u, 4096u);
    /* L40: fx_reject with reason == FX_OK MUST return FX_ARGUMENT! */
    assert(fx_reject(&r, FX_OK, 0u) == FX_ARGUMENT);

    /* L64: capability mismatch -> FX_CAPABILITY */
    FxRuntime r_cap;
    fx_init(&r_cap, 0x1u, 4096u);
    assert(fx_begin(&r_cap, 0x2u, 1024u, 10u, 100u) == FX_CAPABILITY);
    /* L53: attempted==1 while phase!=FX_BYPASS vs phase==FX_BYPASS with attempted==1 -> FX_STATE */
    r_cap.phase = FX_BYPASS; /* attempted is still 1u! */
    assert(fx_begin(&r_cap, 0u, 1024u, 10u, 100u) == FX_STATE);

    /* L17: exact now + duration == UINT64_MAX MUST succeed! */
    FxRuntime r_max;
    fx_init(&r_max, 0x3u, 4096u);
    assert(fx_begin(&r_max, 0u, 1024u, 100u, UINT64_MAX - 100u) == FX_OK);
    assert(r_max.deadline == UINT64_MAX);

    /* L5: first_fault recorded ONLY on fault_count == 0u, NOT overwritten on 2nd panic! */
    assert(fx_panic(&r_max, FX_IO, 111u) == FX_IO);
    assert(r_max.first_fault.reason == FX_IO && r_max.first_fault.detail == 111u);
    assert(fx_panic(&r_max, FX_TIMEOUT, 222u) == FX_TIMEOUT);
    assert(r_max.first_fault.reason == FX_IO && r_max.first_fault.detail == 111u);

    /* L41, L83, L85 x2, L93, L118, L122, L147, L152, L220 */
    fx_init(&r, 0x3u, 4096u);
    assert(fx_prepared(&r, 10u) == FX_STATE); /* L93: phase != FX_VALIDATING -> FX_STATE */
    assert(fx_begin(&r, 0u, 1024u, 100u, 50u) == FX_OK);
    /* L83: poll at exact same timestamp now == last_time MUST succeed (NOT panic)! */
    assert(fx_poll(&r, 100u) == FX_OK);
    /* L41: valid fx_reject in FX_VALIDATING with outstanding == 0 MUST succeed! */
    FxRuntime r_rej = r;
    assert(fx_reject(&r_rej, FX_IO, 7u) == FX_IO && r_rej.phase == FX_DISABLED);

    /* L85: exact now == r.deadline while VALIDATING MUST timeout-panic! */
    FxRuntime r_dl = r;
    assert(fx_poll(&r_dl, 150u) == FX_TIMEOUT && r_dl.phase == FX_PANIC);

    assert(fx_prepared(&r, 110u) == FX_OK);
    assert(fx_publish(&r, 120u) == FX_OK); /* deadline = 170 */

    /* L220: fx_execution_resume when NOT idle -> FX_OK without panicking, and when timed out -> FX_TIMEOUT! */
    assert(fx_execution_idle(&r, 125u) == FX_OK);
    /* While ACTIVE + execution_idle, now >= deadline MUST NOT timeout (kills L85 == -> !=)! */
    assert(fx_poll(&r, 500u) == FX_OK && r.phase == FX_ACTIVE);
    assert(fx_execution_resume(&r, 500u) == FX_OK && !r.execution_idle);

    /* L118, L122, L147, L152: acquire all FX_MAX_LEASES, test stale generation, full table FX_BUSY, release unknown id */
    FxLease leases[FX_MAX_LEASES];
    FxLease dummy;
    assert(fx_acquire(&r, r.generation + 1u, 505u, &dummy) == FX_STALE); /* L118 */
    for (uint32_t i = 0u; i < FX_MAX_LEASES; ++i)
        assert(fx_acquire(&r, r.generation, 505u, &leases[i]) == FX_OK);
    /* L220 LOG (AM493: result != FX_OK || !r->execution_idle -> &&):
     * while !execution_idle && outstanding > 0, fx_execution_resume MUST return FX_OK without panicking! */
    assert(fx_execution_resume(&r, 505u) == FX_OK && r.phase == FX_ACTIVE && !r.execution_idle);
    assert(fx_acquire(&r, r.generation, 505u, &dummy) == FX_BUSY); /* L122 */
    assert(fx_release(&r, (FxLease){0u, r.generation}, 505u) == FX_STALE); /* L147 */
    for (uint32_t i = 0u; i < FX_MAX_LEASES; ++i)
        assert(fx_release(&r, leases[i], 505u) == FX_OK);
    assert(fx_release(&r, (FxLease){9999u, r.generation}, 505u) == FX_STALE); /* L152: loop finishes without OOB under ASan! */
    /* L220: fx_execution_resume on timed-out non-idle active runtime MUST return FX_TIMEOUT! */
    assert(fx_execution_resume(&r, 600u) == FX_TIMEOUT);
}

static void test_capture_profile_survivors(void) {
    FxCaptureProfile p;
    memset(&p, 0, sizeof(p));
    p.abi = FX_CAPTURE_ABI;
    p.bytes = sizeof(p);
    p.mode_id = 1u;
    p.codec = FX_CAPTURE_CODEC_H265_10;
    p.source = (FxCaptureSize){3840u, 2160u};
    p.stored = (FxCaptureSize){3840u, 2160u};
    p.active_source = (FxCaptureRect){0u, 0u, 3840u, 2160u};
    p.active_stored = (FxCaptureRect){0u, 0u, 3840u, 2160u};
    p.preview_source = (FxCaptureRect){0u, 0u, 3840u, 2160u};
    p.preview = (FxCaptureSize){1920u, 1080u};
    p.fps_num = 60000u; p.fps_den = 1001u;
    p.file_bytes_per_second = 50000000u;
    assert(fx_capture_profile_check(&p) == FX_OK);

    /* L9: flags != 0 -> FX_ARGUMENT */
    FxCaptureProfile q = p; q.flags = 1u;
    assert(fx_capture_profile_check(&q) == FX_ARGUMENT);
    /* L13: preview.height == 0 -> FX_BOUNDS */
    q = p; q.preview.height = 0u;
    assert(fx_capture_profile_check(&q) == FX_BOUNDS);
    /* L22: stored.height > source.height - receiver_y -> FX_INTEGRITY */
    q = p;
    q.source = (FxCaptureSize){3840u, 2160u};
    q.receiver_y = 100u;
    q.stored = (FxCaptureSize){3840u, 2100u}; /* 2100 > 2160 - 100 */
    q.active_source = (FxCaptureRect){0u, 100u, 3840u, 1080u};
    q.active_stored = (FxCaptureRect){0u, 0u, 3840u, 1080u};
    q.preview_source = q.active_source;
    q.preview = (FxCaptureSize){3840u, 1080u};
    assert(fx_capture_profile_check(&q) == FX_INTEGRITY);
    /* L27: file_bytes_per_second == 0 -> FX_BUDGET */
    q = p; q.file_bytes_per_second = 0u;
    assert(fx_capture_profile_check(&q) == FX_BUDGET);
    /* L35 x3: raw_unit_bytes == 1024u -> FX_BUDGET; raw_unit_bytes == 1536u -> FX_OK! */
    q = p;
    q.codec = FX_CAPTURE_CODEC_R3D;
    q.cpc_pitch = 3840u * 2u; q.cpc_frame_bytes = (uint64_t)q.cpc_pitch * 2160u;
    q.raw_unit_bytes = 1024u; q.raw_count = 4u; q.raw_total_bytes = 4096u; q.raw_region_capacity = 8192u;
    assert(fx_capture_profile_check(&q) == FX_BUDGET);
    q.raw_unit_bytes = 1536u; q.raw_total_bytes = 1536u * 4u;
    assert(fx_capture_profile_check(&q) == FX_OK);
}

static void test_module_survivors(void) {
    uint8_t fw[32], other_fw[32], pkg[512];
    memset(fw, 0x11, 32u);
    memset(other_fw, 0x22, 32u);
    memset(pkg, 0, sizeof(pkg));

    /* L8 x2 & L9: fx_module_is_foreign_target */
    assert(fx_module_is_foreign_target(NULL, 128u, fw) == 0);
    memcpy(pkg, "FENESTRA", 8u);
    uint32_t v2 = 2u, h128 = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    memcpy(pkg + 8u, &v2, 4u);
    memcpy(pkg + 12u, &h128, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, other_fw, 32u);
    assert(fx_module_is_foreign_target(pkg, FX_MODULE_HEADER - 1u, fw) == 0);
    assert(fx_module_is_foreign_target(pkg, FX_MODULE_HEADER, fw) == 1); /* exact size == 128u -> 1! (kills L8, L9) */
    memcpy(pkg, "BADMAGIC", 8u);
    assert(fx_module_is_foreign_target(pkg, FX_MODULE_HEADER, fw) == 0);

    /* L54: package_size <= FX_MODULE_HEADER -> FX_BOUNDS */
    memcpy(pkg, "FENESTRA", 8u);
    assert(fx_module_preflight_header(pkg, FX_MODULE_HEADER, fw, FX_SDK_CAPS, NULL, NULL) == FX_BOUNDS);

    /* L43 & L45: version == 1 (with reserved [116..127]==0 so header_entry passes) & extended header_bytes == 144 -> FX_BOUNDS;
     * version == 2 with header_bytes == size (144) -> header_bytes_valid true! */
    uint32_t v1 = 1u, h144 = FX_MODULE_HEADER_EXT_MIN, sz144 = FX_MODULE_HEADER_EXT_MIN, eabi = FX_MODULE_ENTRY_SERVICES;
    memcpy(pkg + 8u, &v1, 4u);
    memcpy(pkg + 12u, &h144, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &sz144, 4u);
    memset(pkg + 116u, 0, 12u);
    assert(fx_module_preflight_header(pkg, sz144, fw, FX_SDK_CAPS, NULL, NULL) == FX_BOUNDS); /* kills AM211 L43 version < 2u -> < 1u! */
    memcpy(pkg + 8u, &v2, 4u);
    memcpy(pkg + 116u, &eabi, 4u);
    assert(fx_module_preflight_header(pkg, sz144, fw, FX_SDK_CAPS, NULL, NULL) == FX_OK);     /* kills L45 header_bytes <= size -> < size! */

    /* L74: portable module requesting FX_SDK_NATIVE (0x80000) -> FX_CAPABILITY! */
    memcpy(pkg + 24u, fx_module_portable_identity, 32u);
    uint64_t req_native = UINT64_C(0x80000);
    memcpy(pkg + 108u, &req_native, 8u);
    assert(fx_module_preflight_header(pkg, sz144, fw, UINT64_MAX, NULL, NULL) == FX_CAPABILITY);
    req_native = 0u;
    memcpy(pkg + 108u, &req_native, 8u);
    memcpy(pkg + 24u, fw, 32u);

    /* L200 (exact header_bytes == FX_MODULE_HEADER_EXT_SCHED = 152 with FLAG_SCHEDULE) & L267 (NOR_DECL 15B vs 16B) */
    memset(pkg, 0, sizeof(pkg));
    uint32_t h152 = FX_MODULE_HEADER_EXT_SCHED;
    /* 152B header + 2 segments (48B) = 200B, code @ 208 (16B), nor @ 224 (16B) => total = 240B */
    uint32_t total = 240u, img_sz = 8192u, seg_cnt = 2u, rel_cnt = 0u, hflags = FX_MODULE_HEADER_FLAG_SCHEDULE;
    uint32_t pms = 20u, bms = 10u;
    memcpy(pkg, "FENESTRA", 8u);
    memcpy(pkg + 8u, &v2, 4u);
    memcpy(pkg + 12u, &h152, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img_sz, 4u);
    memcpy(pkg + 100u, &seg_cnt, 4u);
    memcpy(pkg + 104u, &rel_cnt, 4u);
    memcpy(pkg + 116u, &eabi, 4u);
    memcpy(pkg + 136u, &hflags, 4u);
    memcpy(pkg + 144u, &pms, 4u);
    memcpy(pkg + 148u, &bms, 4u);
    /* Seg 0: RX code at image 0, file 208, len 16 */
    uint32_t s0[6] = {0u, 208u, 16u, 16u, FX_READ | FX_EXECUTE, 16u};
    memcpy(pkg + 152u, s0, 24u);
    /* Seg 1: RO FX_SEG_NOR_DECL at image 4096, file 224, len 16 */
    uint32_t s1[6] = {4096u, 224u, 16u, 16u, FX_READ | FX_SEG_NOR_DECL, 16u};
    memcpy(pkg + 176u, s1, 24u);
    uint8_t bsha[32];
    fx_sha256(pkg + 128u, total - 128u, bsha);
    memcpy(pkg + 56u, bsha, 32u);
    FxModule mod_out;
    assert(fx_module_inspect(pkg, total, fw, FX_SDK_CAPS, 65536u, &mod_out) == FX_OK); /* kills L200 < -> <=! */

    /* Shrink NOR_DECL segment to 15 bytes -> MUST fail FX_BOUNDS (kills L267 < 16u -> < 15u)! */
    s1[2] = 15u; s1[3] = 15u;
    memcpy(pkg + 176u, s1, 24u);
    fx_sha256(pkg + 128u, total - 128u, bsha);
    memcpy(pkg + 56u, bsha, 32u);
    assert(fx_module_inspect(pkg, total, fw, FX_SDK_CAPS, 65536u, &mod_out) == FX_BOUNDS);
}

static void test_module_bus_survivors(void) {
    FxModuleBus b;
    memset(&b, 0, sizeof(b));
    /* L230: destroy uninitialized bus -> FX_STATE AND b.lock == 0u! */
    assert(fx_module_bus_destroy(&b) == FX_STATE);
    assert(atomic_load(&b.lock) == 0u);

    FxIndexMemory mem = {NULL, bus_alloc, bus_free};
    assert(fx_module_bus_init(&b, mem) == FX_OK);

    FxNamedBinding b_dummy = {0};
    b_dummy.name = "demo.bus"; b_dummy.kind = FX_BIND_FUNCTION; b_dummy.abi = FX_CALL_U64_8; b_dummy.version = 1u; b_dummy.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = &b_dummy; plat.count = 1u;
    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* L37: two 63-char endpoint names differing ONLY at index 62 (63rd char) -> distinct hashes & endpoints! */
    FxServiceRequest q; FxServiceReply a;
    FxEndpointRequest er1, er2;
    memset(&er1, 0, sizeof(er1));
    memset(er1.name, 'a', 62u); er1.name[62] = 'x'; er1.name[63] = '\0'; er1.version = 1u;
    er2 = er1; er2.name[62] = 'y';
    /* Note fx_service_name requires length < 64 => 63 chars + NUL at [63] is valid! */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_PUBLISH; q.bytes = sizeof(er1); memcpy(q.data, &er1, sizeof(er1));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    uint64_t ep1 = a.value[0];
    memset(&a, 0, sizeof(a)); memcpy(q.data, &er2, sizeof(er2));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    uint64_t ep2 = a.value[0];
    assert(ep1 != ep2);

    /* Check bucket growth threshold L69 (AM253): inline_buckets is 16; publishing 8th endpoint (used=7: (7+1)*2 == 16) MUST stay inline! */
    for (uint32_t k = 2u; k < 8u; ++k) {
        FxEndpointRequest erk = {0};
        snprintf(erk.name, sizeof(erk.name), "ep.num.%u", k);
        erk.version = 1u;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_BUS_PUBLISH; q.bytes = sizeof(erk); memcpy(q.data, &erk, sizeof(erk));
        assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    }
    assert(b.buckets == b.inline_buckets && b.bucket_count == 16u); /* kills AM253 L69 +1u -> +2u! */

    /* L105 & L119: FX_BUS_ENUM with arg[3] == b.endpoints.issued -> FX_EMPTY; arg[3] == issued + 1 -> FX_ARGUMENT! */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_ENUM; q.arg[3] = b.endpoints.issued;
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_EMPTY); /* kills L105 && -> ||! */
    q.arg[3] = b.endpoints.issued + 1u;
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_ARGUMENT); /* kills L119! */

    /* L98 (SKIP:release on queue resize), L92 x2 (capacity < count -> FX_BUSY; capacity == count -> FX_OK), L186 (+1u -> +2u) */
    FxBusQueueRequest qr = {.endpoint = ep1, .capacity = 4u, .reserved = 0u};
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_RESERVE; q.bytes = sizeof(qr); memcpy(q.data, &qr, sizeof(qr));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);

    /* Enqueue 2 bulk messages (corr 11, corr 22) */
    for (uint32_t m = 1u; m <= 2u; ++m) {
        FxBusBulkMessage bm = {0};
        bm.endpoint = ep1; bm.correlation = m * 11u; bm.buffer_handle = m; bm.bytes = 64u;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_BUS_SEND_BULK; q.bytes = sizeof(bm); memcpy(q.data, &bm, sizeof(bm));
        assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    }
    /* Resize to capacity 1 (< count=2) -> FX_BUSY; resize to capacity 2 (== count=2) -> FX_OK & frees old queue! */
    int live_before_resize = g_bus_live;
    qr.capacity = 1u; memcpy(q.data, &qr, sizeof(qr)); q.arg[2] = FX_BUS_RESERVE; q.bytes = sizeof(qr);
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_BUSY); /* kills L92 FX_BUSY->FX_OK */
    qr.capacity = 2u; memcpy(q.data, &qr, sizeof(qr));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);   /* kills L92 < -> <= AND L98 SKIP:release! */
    assert(g_bus_live == live_before_resize);

    /* Poll both bulk messages in FIFO order (corr 11 then corr 22 — kills L186 head+1 -> head+2!) */
    FxBusBulkMessage poll_req = {0}; poll_req.endpoint = ep1;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_POLL_BULK; q.bytes = sizeof(poll_req); memcpy(q.data, &poll_req, sizeof(poll_req));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    FxBusBulkMessage got1, got2;
    memcpy(&got1, a.data, sizeof(got1));
    assert(got1.correlation == 11u);
    memset(&a, 0, sizeof(a));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    memcpy(&got2, a.data, sizeof(got2));
    assert(got2.correlation == 22u);

    /* L8 (||->&& and bytes > limit - used -> >=): set budget.limit to exact used + 3*sizeof(FxModuleMessage) */
    uint32_t saved_lim = b.budget.limit;
    uint32_t msg_sz = (uint32_t)sizeof(FxModuleMessage);
    b.budget.limit = b.budget.used + 4u * msg_sz;
    qr.endpoint = ep2; qr.capacity = 5u; /* 1 msg over budget -> FX_BUDGET (kills || -> &&!) */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_BUS_RESERVE; q.bytes = sizeof(qr); memcpy(q.data, &qr, sizeof(qr));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_BUDGET);
    qr.capacity = 4u; /* exact budget -> FX_OK (kills > -> >=!) */
    memcpy(q.data, &qr, sizeof(qr));
    assert(fx_module_bus_call(&b, &owner, &q, &a) == FX_OK);
    b.budget.limit = saved_lim;

    assert(fx_module_bus_stop(&b, &owner) == FX_OK);
    assert(fx_module_bus_destroy(&b) == FX_OK);
    assert(g_bus_live == 0);
    fx_platform_destroy(&owner);
}

/* Module manager helpers */
static int g_mm_live = 0, g_mm_obs_events = 0;
static void *mm_alloc(void *ctx, uint32_t bytes) {
    (void)ctx; ++g_mm_live; return calloc(1u, bytes ? bytes : 1u);
}
static void mm_free(void *ctx, void *p) {
    (void)ctx; if (p) { --g_mm_live; free(p); }
}
static void mm_obs_cb(void *ctx, uint32_t bytes, uint32_t op) {
    (void)ctx; (void)bytes; (void)op; ++g_mm_obs_events;
}
static uint8_t g_mm_wlm[256];
static uint32_t g_mm_wlm_len = 0u;
static int g_mm_dir_step = 0, g_mm_dir_total = 1;
static FxResult g_mm_preflight_bad = FX_OK;
static FxResult mm_dir_open(void *c) { (void)c; g_mm_dir_step = 0; return FX_OK; }
static FxResult mm_dir_next(void *c, FxModuleDirectoryEntry *out) {
    (void)c;
    if (g_mm_dir_total == -1) {
        if (g_mm_dir_step != 0) return FX_EMPTY;
        memset(out, 0, sizeof(*out));
        strcpy(out->name, "not_a_wlm.txt");
        out->bytes = g_mm_wlm_len;
        g_mm_dir_step = 1;
        return FX_OK;
    }
    if (g_mm_dir_step >= g_mm_dir_total) return FX_EMPTY;
    memset(out, 0, sizeof(*out));
    snprintf(out->name, sizeof(out->name), "mod%02d.wlm", g_mm_dir_step);
    out->bytes = g_mm_wlm_len;
    ++g_mm_dir_step;
    return FX_OK;
}
static FxResult mm_dir_close(void *c) { (void)c; return FX_OK; }
static FxResult mm_dir_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *got) {
    (void)c; (void)name;
    uint32_t n = g_mm_wlm_len < cap ? g_mm_wlm_len : cap;
    memcpy(dst, g_mm_wlm, n);
    if (g_mm_preflight_bad != FX_OK) memset(dst, 0xFF, n);
    *got = n;
    return FX_OK;
}
static FxResult mm_rename(void *c, const char *a, const char *b) { (void)c; (void)a; (void)b; return FX_OK; }

static void test_module_manager_survivors(void) {
    FxNamedBinding mm_b = {0};
    mm_b.name = "demo.mm"; mm_b.kind = FX_BIND_FUNCTION; mm_b.abi = FX_CALL_U64_8; mm_b.version = 1u; mm_b.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = &mm_b; plat.count = 1u;
    memset(plat.module_identity, 0x33, 32u);

    /* Build valid v2 service .wlm in g_mm_wlm */
    memset(g_mm_wlm, 0, sizeof(g_mm_wlm));
    uint32_t v2 = 2u, h128 = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64, tot = 176u, img = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_SERVICES;
    memcpy(g_mm_wlm, "FENESTRA", 8u);
    memcpy(g_mm_wlm + 8u, &v2, 4u);
    memcpy(g_mm_wlm + 12u, &h128, 4u);
    memcpy(g_mm_wlm + 16u, &abi, 4u);
    memcpy(g_mm_wlm + 20u, &isa, 4u);
    memcpy(g_mm_wlm + 24u, plat.module_identity, 32u);
    memcpy(g_mm_wlm + 88u, &tot, 4u);
    memcpy(g_mm_wlm + 92u, &img, 4u);
    memcpy(g_mm_wlm + 100u, &segs, 4u);
    memcpy(g_mm_wlm + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, 160u, 16u, 16u, FX_READ | FX_EXECUTE, 16u};
    memcpy(g_mm_wlm + 128u, s0, 24u);
    uint8_t bsha[32];
    fx_sha256(g_mm_wlm + 128u, tot - 128u, bsha);
    memcpy(g_mm_wlm + 56u, bsha, 32u);
    g_mm_wlm_len = tot;

    FxModuleManager m;
    FxModuleManagerIO io = {
        .directory = {NULL, mm_dir_open, mm_dir_next, mm_dir_close, mm_dir_read},
        .rename = mm_rename,
        .memory = {NULL, mm_alloc, mm_free},
        .index_budget = FX_MODULE_INDEX_BUDGET,
    };
    assert(fx_module_manager_init(&m, &plat, &io, 1) == FX_OK);

    /* L380: fx_module_manager_tick while m.loading == 1 MUST release(m) so m.lock == 0u! */
    assert(m.loading == 1u);
    fx_module_manager_tick(&m);
    assert(atomic_load(&m.lock) == 0u);

    /* L4 x2 & L21: fx_module_manager_account transitions accounting_ready 0->2->3 (and while locked, release() completes 2->3!) */
    FxAllocationObserver idx_obs = {&m, mm_obs_cb}, pkg_obs = {&m, mm_obs_cb};
    atomic_store(&m.lock, 1u);
    assert(fx_module_manager_account(&m, idx_obs, pkg_obs) == FX_OK);
    assert(atomic_load(&m.accounting_ready) == 2u); /* still 2u because m.lock was held! */
    atomic_store(&m.lock, 0u);
    /* Next acquire/release MUST promote accounting_ready from 2u to 3u and leave lock==0u! */
    fx_module_manager_ready(&m);
    assert(atomic_load(&m.accounting_ready) == 3u && atomic_load(&m.lock) == 0u);

    /* L41 & L43: UTF-8 truncation in copy_text when publishing a 3-byte UTF-8 filter ("a...€") near FX_UI_TEXT boundary!
     * And L52 x2, L53, L56, L59: valid_utf8_filter boundaries! */
    assert(fx_module_manager_filter(&m, "\x1f", 2u) == FX_ARGUMENT);  /* L52: c==31 rejected (<32 vs <31 AND RET 0->1)! */
    assert(fx_module_manager_filter(&m, " ", 2u) == FX_OK);           /* c==32 accepted */
    assert(fx_module_manager_filter(&m, "\x80", 2u) == FX_ARGUMENT);  /* L53: c==128 rejected (< 128 vs <= 128)! */
    assert(fx_module_manager_filter(&m, "\xc3\xa9", 3u) == FX_OK);    /* L56, L59: exact 2-byte UTF-8 'é' (extra==n-i==1)! */
    assert(fx_module_manager_filter(&m, "\xe2\x82\xac", 4u) == FX_OK);/* L56, L59: exact 3-byte UTF-8 '€' (extra==n-i==2)! */
    assert(fx_module_manager_filter(&m, "\xf0\x9f\x98\x80", 5u) == FX_OK); /* AM238 L56: 4-byte UTF-8 U+1F600 (kills && -> ||)! */
    assert(fx_module_manager_filter(&m, "", 1u) == FX_OK);

    /* L74 (AM240): non-.wlm file ignored during scan */
    g_mm_dir_total = -1;
    assert(fx_module_manager_scan(&m) == FX_OK && m.count == 0u);

    /* L95 (AM237) & L144: scan 11 valid modules (pages_for(11) == 2 -> title "Modules 1/2 - Next boot", NOT "1/3"!),
     * plus verify entries[0].valid == 1u && entries[0].image_bytes == 4096u! */
    g_mm_dir_total = 11;
    assert(fx_module_manager_scan(&m) == FX_OK && m.count == 11u);
    assert(m.entries[0].valid == 1u && m.entries[0].image_bytes == 4096u && m.entries[0].error == 0u); /* kills AM237 L95 != -> ==! */
    FxServiceRequest uq = {0}; FxServiceReply ua = {0};
    uq.operation = FX_S_UI; uq.arg[0] = FX_UI_GET; uq.arg[1] = 1u;
    assert(fx_platform_dispatch(&m.ui, &uq, &ua) == FX_OK);
    const FxUiControl *root_ctl = (const FxUiControl *)(const void *)ua.data;
    assert(strstr(root_ctl->label, "1/2") != NULL); /* kills L144 pages_for +1u -> +2u! */

    /* L95: corrupt header -> preflight_scan fails -> entry marked invalid (valid == 0 && error == FX_BOUNDS) */
    g_mm_dir_total = 1;
    g_mm_preflight_bad = FX_BOUNDS;
    assert(fx_module_manager_scan(&m) == FX_OK && m.count == 1u && m.entries[0].valid == 0u && m.entries[0].error == FX_BOUNDS);
    g_mm_preflight_bad = FX_OK;

    /* L41 & L43: exact 127-byte UTF-8 filter (124 'a's + 3-byte '€') into FX_UI_TEXT==128 buffer:
     * Original i + 1u < 128 copies all 127 bytes; mutant i + 2u < 128 truncates at 126 and backs off to 124! */
    char utf8_long[FX_MANAGER_FILTER_BYTES];
    memset(utf8_long, 'a', 124u);
    utf8_long[124] = '\xe2'; utf8_long[125] = '\x82'; utf8_long[126] = '\xac'; utf8_long[127] = '\0';
    assert(fx_module_manager_filter(&m, utf8_long, 128u) == FX_OK);
    uq.arg[1] = FX_MANAGER_SEARCH;
    memset(&ua, 0, sizeof(ua));
    assert(fx_platform_dispatch(&m.ui, &uq, &ua) == FX_OK);
    const FxUiControl *srch_ctl = (const FxUiControl *)(const void *)ua.data;
    assert(strlen(srch_ctl->text) == 127u);

    fx_module_manager_destroy(&m);
    assert(g_mm_live == 0);
}

int main(void) {
    test_runtime_survivors();
    test_capture_profile_survivors();
    test_module_survivors();
    test_module_bus_survivors();
    test_module_manager_survivors();
    return 0;
}
'''
            srcs = [
                ROOT / 'src' / 'runtime.c',
                ROOT / 'src' / 'capture_profile.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'module_bus.c',
                ROOT / 'src' / 'module_manager.c',
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'accounting.c',
                ROOT / 'src' / 'capacity.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
                ROOT / 'src' / 'slot_pool.c',
            ]
            _build_and_run(td, 'w4_02_main', srcs, c_src)
            # Sub-check: 2-thread TSan hammer on module_manager.c:21 (AM045 && -> ||)
            mm_tsan_c = r'''
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_module_manager.h"
#include "fenestra_platform.h"

static void *mt_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void mt_free(void *c, void *p) { (void)c; free(p); }
static FxResult mt_open(void *c) { (void)c; return FX_EMPTY; }
static FxResult mt_next(void *c, FxModuleDirectoryEntry *e) { (void)c; (void)e; return FX_EMPTY; }
static FxResult mt_close(void *c) { (void)c; return FX_OK; }
static FxResult mt_read(void *c, const char *f, uint8_t *o, uint32_t cap, uint32_t *got) {
    (void)c; (void)f; (void)o; (void)cap; *got = 0u; return FX_EMPTY;
}
static FxResult mt_ren(void *c, const char *a, const char *b) { (void)c; (void)a; (void)b; return FX_OK; }
static void mt_obs(void *c, uint32_t b, uint32_t k) { (void)c; (void)b; (void)k; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

typedef struct { FxModuleManager *m; _Atomic int go; _Atomic int done; } RaceCtx;
static void *acct_thread(void *arg) {
    RaceCtx *rc = (RaceCtx *)arg;
    while (!atomic_load_explicit(&rc->go, memory_order_acquire)) {}
    FxAllocationObserver o = {rc->m, mt_obs};
    (void)fx_module_manager_account(rc->m, o, o);
    atomic_store_explicit(&rc->done, 1, memory_order_release);
    return NULL;
}
int main(void) {
    FxNamedBinding nb = {.name = "dummy", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x1000u};
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = &nb, .count = 1u};
    FxModuleManagerIO io = {
        .directory = {NULL, mt_open, mt_next, mt_close, mt_read},
        .rename = mt_ren, .memory = {NULL, mt_alloc, mt_free}, .index_budget = FX_MODULE_INDEX_BUDGET,
    };
    for (int iter = 0; iter < 400; ++iter) {
        FxModuleManager m;
        assert(fx_module_manager_init(&m, &plat, &io, 1) == FX_OK);
        RaceCtx rc = {.m = &m};
        atomic_init(&rc.go, 0);
        atomic_init(&rc.done, 0);
        pthread_t th;
        assert(pthread_create(&th, NULL, acct_thread, &rc) == 0);
        atomic_store_explicit(&rc.go, 1, memory_order_release);
        for (int k = 0; k < 16; ++k) fx_module_manager_tick(&m);
        assert(pthread_join(th, NULL) == 0);
        fx_module_manager_destroy(&m);
    }
    puts("MM_TSAN_AM045_OK");
    return 0;
}
'''
            c_tsan = td / 'w4_02_mm_tsan.c'
            e_tsan = td / 'w4_02_mm_tsan.elf'
            c_tsan.write_text(mm_tsan_c, encoding='utf-8', newline='\n')
            tsan_srcs = [
                ROOT / 'src/module_manager.c',
                ROOT / 'src/services.c',
                ROOT / 'src/platform.c',
                ROOT / 'src/platform_bindings.c',
                ROOT / 'src/platform_ui_store.c',
                ROOT / 'src/platform_ui_snapshot.c',
                ROOT / 'src/platform_ui_events.c',
                ROOT / 'src/binding_store.c',
                ROOT / 'src/native_call.c',
                ROOT / 'src/module.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/accounting.c',
                ROOT / 'src/memory.c',
            ]
            tcomp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=thread', '-pthread',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(c_tsan),
                *(to_runner_path(s) for s in tsan_srcs),
                '-o', to_runner_path(e_tsan),
            ], capture_output=True, text=True, timeout=120)
            self.assertEqual(tcomp.returncode, 0, f'mm_tsan compile failed:\n{tcomp.stdout}\n{tcomp.stderr}')
            from _native_runner import tsan_exec_prefix
            tres = run_cmd([*tsan_exec_prefix(), to_runner_path(e_tsan)], capture_output=True, text=True, timeout=60)
            self.assertEqual(tres.returncode, 0, f'mm_tsan failed:\n{tres.stdout}\n{tres.stderr}')
            self.assertIn('MM_TSAN_AM045_OK', tres.stdout)

    def test_03_scene_display_ui_and_reader_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t03_') as tmp:
            td = Path(tmp)
            c_src = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "internal/native_display_internal.h"
#include "internal/native_ui_internal.h"
#include "fenestra_native_scene.h"
#include "fenestra_native_apps.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_title.h"
#include "fenestra_native_text.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_extensions.h"
#include "fenestra_port_services.h"
#include "fenestra_resident.h"
#include "fenestra_core_runtime.h"

static FxSceneLayerRegistry g_layer_reg;
FxSceneLayerRegistry *fx_core_scene_layers(void) { return &g_layer_reg; }
static FxNativeApps *g_apps_dom = NULL;
FxNativeApps *fx_native_apps_domain(void) { return g_apps_dom; }
uint32_t fx_native_module_loaded(const char *id) { (void)id; return 0u; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }
uint32_t fx_native_vg_create_path(uintptr_t f) { (void)f; return 1u; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return NULL; }
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};

/* Display mock profile & state */
static int g_gui_lock_depth = 0;
static void disp_lock(void *m) { (void)m; ++g_gui_lock_depth; }
static void disp_unlock(void *m) { (void)m; --g_gui_lock_depth; }
static uint32_t g_view_id = 10u, g_view_state = 1u;
static _Alignas(8) uint8_t g_view_obj[512];
static void *g_view_ptr = g_view_obj;
static uint32_t disp_view_id(void *v) { (void)v; return g_view_id; }
static uint32_t disp_view_st(void *v) { (void)v; return g_view_state; }
static void *g_cur_page_ptr = NULL;
static void *disp_cur_page(void) { return g_cur_page_ptr; }
static _Alignas(8) uint8_t g_global_surf[512];
static void *disp_glob_surf(void *a, uint32_t idx) { (void)a; (void)idx; return g_global_surf; }
static uint32_t disp_cur_dev(void) { return 7u; }
static uint32_t g_glob_tgt_val = 9u;
static uint32_t disp_glob_tgt(uint32_t idx) { (void)idx; return g_glob_tgt_val; }
static uint16_t g_backing_vp[4] = {0u, 0u, 640u, 480u};
static uint32_t g_backing_ok = 1u;
static uint32_t disp_backing_rect(uint32_t d, uint32_t s, uint32_t t, void *vp) {
    (void)d; (void)s; (void)t;
    memcpy(vp, g_backing_vp, sizeof(g_backing_vp));
    return g_backing_ok;
}
static void *g_disp_surfs[32];
static void *g_disp_objs[32];
static uint32_t g_disp_obj_n = 0u;
static uint32_t disp_ext_draw(void *s, void *a, void *b) {
    (void)a; (void)b;
    uint32_t ok = 1u;
    for (uint32_t i = 0u; i < g_disp_obj_n; ++i) {
        if (g_disp_surfs[i] == s && g_disp_objs[i]) {
            uintptr_t fn_addr = *(uintptr_t *)((uint8_t *)g_disp_objs[i] + 0x48u);
            if (fn_addr) {
                uint32_t (*draw_fn)(void *, void *) = (uint32_t (*)(void *, void *))fn_addr;
                if (!(draw_fn(g_disp_objs[i], NULL) & 1u)) ok = 0u;
            }
        }
    }
    return ok;
}
static void disp_surf_init(void *surf, const void *desc) {
    (void)desc;
    *(uintptr_t *)((uint8_t *)surf + 0xb0u) = (uintptr_t)disp_ext_draw;
    *(uint32_t *)((uint8_t *)surf + 0x108u) = 7u;
    *(uint32_t *)((uint8_t *)surf + 0x10cu) = 1u;
    *(uint32_t *)((uint8_t *)surf + 0x110u) = 9u;
}
static void disp_noop1(void *o) { (void)o; }
static uint32_t g_tgt_dims = (480u << 16) | 640u;
static uint32_t disp_dims(void *s) { (void)s; return g_tgt_dims; }
static uint32_t g_insert_fail_mask = 0u, g_insert_seq = 0u;
static uint32_t disp_insert(void *s, void *o) {
    uint32_t bit = g_insert_seq++;
    if (bit < 32u && (g_insert_fail_mask & (1u << bit))) return 0u;
    if (g_disp_obj_n < 32u) {
        g_disp_surfs[g_disp_obj_n] = s;
        g_disp_objs[g_disp_obj_n] = o;
        ++g_disp_obj_n;
    }
    return 1u;
}
static uint32_t disp_remove(void *s, void *o) {
    for (uint32_t i = 0u; i < g_disp_obj_n; ++i) {
        if (g_disp_surfs[i] == s && g_disp_objs[i] == o) {
            for (uint32_t j = i + 1u; j < g_disp_obj_n; ++j) {
                g_disp_surfs[j - 1u] = g_disp_surfs[j];
                g_disp_objs[j - 1u] = g_disp_objs[j];
            }
            --g_disp_obj_n;
            break;
        }
    }
    return 1u;
}
static void *disp_find_row(uint32_t id, void *s) { (void)id; (void)s; return NULL; }
static uint32_t disp_get_vis(void *s) { (void)s; return 1u; }
static void disp_set_vis(void *s, uint32_t v) { (void)s; (void)v; }
static uint32_t disp_tgt_en(uint32_t a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; return 1u; }
static void disp_tgt_enable(uint32_t a, uint32_t b, uint32_t c, uint32_t e) { (void)a; (void)b; (void)c; (void)e; }
static void disp_comp_sub(void *c, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b; }
static int g_anc_visited = 0;
static uint32_t disp_list_cnt(void *o) { (void)o; ++g_anc_visited; return 0u; }
static void *disp_list_begin(void *l) { (void)l; return NULL; }
static void *disp_list_next(void *l, void **c) { (void)l; (void)c; return NULL; }
static void disp_const_paint(const uint16_t *r, const uint32_t *sz, const void *br, void *u) {
    (void)r; (void)sz; (void)br; (void)u;
}
static void disp_gfx_noop(void) {}
static void disp_rgba_conv(uint32_t rgba, void *out) { (void)rgba; memset(out, 0, 16u); }
static uint32_t disp_vg_geti(uint32_t k) { (void)k; return 0u; }
static void disp_vg_seti(uint32_t k, int32_t v) { (void)k; (void)v; }
static void disp_vg_getfv(uint32_t k, int32_t n, void *out) { (void)k; memset(out, 0, (size_t)n * 4u); }
static void disp_vg_setfv(uint32_t k, int32_t n, const void *v) { (void)k; (void)n; (void)v; }
static void disp_vg_getmat(void *out) { memset(out, 0, 36u); }
static void disp_vg_loadmat(const void *m) { (void)m; }
static void disp_vg_clear(int32_t x, int32_t y, int32_t w, int32_t h) { (void)x; (void)y; (void)w; (void)h; }
static uint32_t disp_vg_getpaint(uint32_t m) { (void)m; return 1u; }
static uint32_t disp_vg_createpaint(void) { return 2u; }
static void disp_vg_setparami(uint32_t o, uint32_t p, int32_t v) { (void)o; (void)p; (void)v; }
static void disp_vg_setparamfv(uint32_t o, uint32_t p, int32_t n, const void *v) { (void)o; (void)p; (void)n; (void)v; }
static void disp_vg_setpaint(uint32_t p, uint32_t m) { (void)p; (void)m; }
static void disp_vg_append(uint32_t p, int32_t n, const uint8_t *s, const void *c) { (void)p; (void)n; (void)s; (void)c; }
static void disp_vg_drawpath(uint32_t p, uint32_t m) { (void)p; (void)m; }
static void disp_vg_clearpath(uint32_t p, uint32_t c) { (void)p; (void)c; }
static void disp_vg_destroy(uint32_t h) { (void)h; }
static uint32_t disp_vg_geterror(void) { return 0u; }

const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = 8u,
    .ram_end = UINT64_C(0x7fffffffffff),
    .gui_mutex = 0x1000u,
    .native_mutex_acquire = (uintptr_t)disp_lock,
    .native_mutex_release = (uintptr_t)disp_unlock,
    .current_view_pointer = (uintptr_t)&g_view_ptr,
    .shooting_view_id = 10u,
    .native_view_id = (uintptr_t)disp_view_id,
    .native_view_state = (uintptr_t)disp_view_st,
    .native_current_page = (uintptr_t)disp_cur_page,
    .native_global_surface = (uintptr_t)disp_glob_surf,
    .native_graphics_current_device = (uintptr_t)disp_cur_dev,
    .native_global_target = (uintptr_t)disp_glob_tgt,
    .native_graphics_backing_rectangle = (uintptr_t)disp_backing_rect,
    .gui_surface_initialize = (uintptr_t)disp_surf_init,
    .gui_extended_draw_body = (uintptr_t)disp_ext_draw,
    .gui_base_initialize = (uintptr_t)disp_noop1,
    .gui_bind_target = (uintptr_t)disp_noop1,
    .gui_target_dimensions = (uintptr_t)disp_dims,
    .gui_object_insert = (uintptr_t)disp_insert,
    .gui_object_remove = (uintptr_t)disp_remove,
    .native_menu_find_row_by_id = (uintptr_t)disp_find_row,
    .gui_get_visible = (uintptr_t)disp_get_vis,
    .gui_set_visible = (uintptr_t)disp_set_vis,
    .native_graphics_target_enabled = (uintptr_t)disp_tgt_en,
    .native_graphics_target_enable = (uintptr_t)disp_tgt_enable,
    .native_menu_compositor_submit = (uintptr_t)disp_comp_sub,
    .native_menu_progress = 0x2000u,
    .native_list_count = (uintptr_t)disp_list_cnt,
    .native_list_begin = (uintptr_t)disp_list_begin,
    .native_list_next = (uintptr_t)disp_list_next,
    .native_constant_paint_rectangle = (uintptr_t)disp_const_paint,
    .native_graphics_acquire = (uintptr_t)disp_gfx_noop,
    .native_graphics_release = (uintptr_t)disp_gfx_noop,
    .native_rgba_float_conversion = (uintptr_t)disp_rgba_conv,
    .vgGeti = (uintptr_t)disp_vg_geti,
    .vgSeti = (uintptr_t)disp_vg_seti,
    .vgGetfv = (uintptr_t)disp_vg_getfv,
    .vgSetfv = (uintptr_t)disp_vg_setfv,
    .vgGetMatrix = (uintptr_t)disp_vg_getmat,
    .vgLoadMatrix = (uintptr_t)disp_vg_loadmat,
    .vgClear = (uintptr_t)disp_vg_clear,
    .vgGetPaint = (uintptr_t)disp_vg_getpaint,
    .vgCreatePaint = (uintptr_t)disp_vg_createpaint,
    .vgSetParameteri = (uintptr_t)disp_vg_setparami,
    .vgSetParameterfv = (uintptr_t)disp_vg_setparamfv,
    .vgSetPaint = (uintptr_t)disp_vg_setpaint,
    .vgAppendPathData = (uintptr_t)disp_vg_append,
    .vgDrawPath = (uintptr_t)disp_vg_drawpath,
    .vgClearPath = (uintptr_t)disp_vg_clearpath,
    .vgDestroyPath = (uintptr_t)disp_vg_destroy,
    .vgDestroyPaint = (uintptr_t)disp_vg_destroy,
    .vgGetError = (uintptr_t)disp_vg_geterror,
};

static uint32_t collect_two_layers(void *ctx, FxNativeDisplay **out, uint32_t cap) {
    FxNativeDisplay **arr = (FxNativeDisplay **)ctx;
    uint32_t n = cap < 2u ? cap : 2u;
    for (uint32_t i = 0u; i < n; ++i) out[i] = arr[i];
    return n;
}

static int g_sc_live = 0;
static void *sc_alloc(uint32_t b, uint32_t f) { (void)f; ++g_sc_live; return calloc(1u, b ? b : 1u); }
static void sc_free(void *p) { if (p) { --g_sc_live; free(p); } }

static void test_display_and_scene_survivors(void) {
    g_glob_tgt_val = 9u;
    memset(&g_layer_reg, 0, sizeof(g_layer_reg));

    /* native_display.c:49 (global_ready == -> !=), 66 (NULL/unattached -> 0u) */
    g_view_id = 10u; g_view_state = 1u;
    assert(fx_native_display_global_ready() == 1u);
    g_view_id = 99u;
    assert(fx_native_display_global_ready() == 0u);
    g_view_id = 10u;
    FxNativeDisplay d1, d2;
    memset(&d1, 0, sizeof(d1)); memset(&d2, 0, sizeof(d2));
    assert(fx_native_display_is_current(NULL) == 0u);
    assert(fx_native_display_is_current(&d1) == 0u);

    /* native_display.c:285 current_page unlocks GUI_LOCK! */
    _Alignas(8) uint8_t chain_pages[9][256];
    _Alignas(8) uint8_t chain_content[9][256];
    memset(chain_pages, 0, sizeof(chain_pages));
    memset(chain_content, 0, sizeof(chain_content));
    for (int i = 0; i < 8; ++i) {
        *(uint32_t *)chain_pages[i] = (0x1234u << 16);
        *(void **)(chain_pages[i] + 8u) = chain_pages[i + 1];
        *(void **)(chain_pages[i] + 24u) = chain_pages[i];
        *(void **)(chain_pages[i] + 32u) = chain_content[i];
    }
    *(void **)(chain_pages[8] + 24u) = chain_pages[8];
    *(void **)(chain_pages[8] + 32u) = chain_content[8];
    g_cur_page_ptr = chain_pages[0];
    assert(fx_native_display_current_page(0x1234u) == chain_pages[0]);
    assert(g_gui_lock_depth == 0); /* kills 285 SKIP:unlock()! */

    /* native_display.c:112 (viewport[0] == viewport[2] in initialize_global -> FX_CAPABILITY) */
    FxSceneCommand sc_dummy_cmds[2] = {
        {FX_SCENE_CLEAR, 0u, 0u, 0u, 0u, 0u},
        {FX_SCENE_RECT, 0u, 0u, 10u, 10u, 0x00ff00u},
    };
    FxDemoScene sc;
    memset(&sc, 0, sizeof(sc));
    sc.width = 640u; sc.height = 480u;
    sc.commands = sc_dummy_cmds; sc.count = 2u; sc.capacity = 2u;
    memset(g_global_surf, 0, sizeof(g_global_surf));
    g_backing_vp[0] = 100u; g_backing_vp[2] = 100u;
    assert(fx_native_display_attach_global(&d1, &sc) == FX_CAPABILITY);
    assert(*(uintptr_t *)(g_global_surf + 0xb0u) == 0u); /* kills AM326 L112 >= -> >! */

    /* native_display.c:189 (zero target dimensions -> FX_CAPABILITY) */
    g_backing_vp[0] = 0u; g_backing_vp[2] = 640u;
    memset(g_global_surf, 0, sizeof(g_global_surf));
    g_tgt_dims = 0u;
    assert(fx_native_display_attach_global(&d1, &sc) == FX_CAPABILITY);
    g_tgt_dims = (480u << 16) | 640u;

    /* native_display.c:202 (initialized surface, backing_rectangle returns viewport[0]==viewport[2] -> FX_CAPABILITY) */
    g_backing_vp[0] = 50u; g_backing_vp[2] = 50u;
    assert(fx_native_display_attach_global(&d1, &sc) == FX_CAPABILITY);
    g_backing_vp[0] = 0u; g_backing_vp[2] = 640u;

    /* native_display.c:167 (8-deep ancestor chain visits 8 ancestors, NOT 7!) */
    FxNativeDisplay dp;
    memset(&dp, 0, sizeof(dp));
    g_anc_visited = 0;
    assert(fx_native_display_attach(&dp, chain_pages[0], &sc) == FX_OK);
    /* 8 ancestors * 2 unique describe calls = 16 list_count calls (surface==chain_pages[0] deduped; vs 14 if < 7u)! */
    assert(g_anc_visited == 16);
    fx_native_display_detach(&dp);

    /* native_display.c:94 (global_baseline_tag hashes target[2]), 305 (present when not current -> FX_STATE), 472 (reorder < count) */
    memset(&d1, 0, sizeof(d1)); memset(&d2, 0, sizeof(d2));
    d1.object_id = 0x7fe0u; d1.exact_colors = 1u; d2.object_id = 0x7fe1u; d2.exact_colors = 1u;
    assert(fx_native_display_attach_global(&d1, &sc) == FX_OK);
    /* Simulate unowned detach saving global_pad = global_baseline_tag(surface, target) with cur_vis=0 -> then target[2] changes! */
    g_layer_reg.global_orig_visible = 0u;
    g_view_id = 99u; /* not current / not owned! */
    assert(fx_native_display_present(&d1, &sc) == FX_STATE); /* kills 305 FX_STATE -> FX_OK! */
    fx_native_display_detach(&d1);
    assert(g_layer_reg.global_pad != 0u);
    /* Mutate target[2] at surface+0x110 (and disp_glob_tgt): tag MUST mismatch and adopt cur_vis==1 instead of &=0! */
    *(uint32_t *)(g_global_surf + 0x110u) = 11u;
    g_glob_tgt_val = 11u;
    g_view_id = 10u;
    memset(&d1, 0, sizeof(d1)); d1.object_id = 0x7fe0u;
    assert(fx_native_display_attach_global(&d1, &sc) == FX_OK);
    assert(d1.original_visible == 1u); /* kills 94 k < 3u -> k < 2u! */
    assert(fx_native_display_attach_global(&d2, &sc) == FX_OK);
    FxNativeDisplay *pair[2] = {&d1, &d2};
    assert(fx_native_display_sync_global_order(collect_two_layers, NULL, pair) == FX_OK); /* kills 472 i <= count via ASan! */
    fx_native_display_detach(&d2);
    fx_native_display_detach(&d1);
    g_glob_tgt_val = 9u;
    *(uint32_t *)(g_global_surf + 0x110u) = 9u;

    /* --- native_scene.c survivors (45, 84, 86, 112, 126, 171, 195, 220) --- */
    fx_native_scene_layers_reset();
    FxNativeSceneLayerSnapshot snap;
    assert(fx_native_scene_layers_snapshot(&snap) == FX_OK);
    assert(atomic_load(&g_layer_reg.lock) == 0u); /* kills 220 SKIP:layer_unlock! */

    /* Drive real scene attach + buffer[1] allocation + multi-layer sort + slot 8 eviction through fx_native_scene_resource! */
    g_sc_live = 0;
    FxNamedBinding sbinds[2];
    memset(sbinds, 0, sizeof(sbinds));
    sbinds[0].name = "rtos.memory.allocate";
    sbinds[0].kind = FX_BIND_FUNCTION; sbinds[0].abi = FX_CALL_U64_8; sbinds[0].version = 1u;
    sbinds[0].address = (uintptr_t)sc_alloc;
    sbinds[1].name = "rtos.memory.release";
    sbinds[1].kind = FX_BIND_FUNCTION; sbinds[1].abi = FX_CALL_U64_8; sbinds[1].version = 1u;
    sbinds[1].address = (uintptr_t)sc_free;
    FxPlatform splat;
    memset(&splat, 0, sizeof(splat));
    splat.abi = FX_PLATFORM_ABI;
    splat.bindings = sbinds; splat.count = 2u;

    /* Create 9 owners/scenes to test 8-layer sorting, z_order tie-break (84, 86), 9th layer FX_BUDGET (171),
     * buffer[1] retain accounting (45), unregister shift (195), and slot-8 eviction (112, 126)! */
    _Alignas(4096) static uint8_t sc_mod_img[4096];
    FxSceneCommand sc_cmds[2] = {
        {FX_SCENE_CLEAR, 0u, 0u, 0u, 0u, 0u},
        {FX_SCENE_RECT, 0u, 0u, 10u, 10u, 0x00ff00u},
    };
    memcpy(sc_mod_img, sc_cmds, sizeof(sc_cmds));
    FxModule sc_mod = {0};
    sc_mod.prepared = 1u; sc_mod.bytes = 4096u; sc_mod.entry_abi = FX_MODULE_ENTRY_SERVICES;
    sc_mod.segment_count = 1u;
    sc_mod.segments[0] = (FxSegment){0u, 0u, 4096u, 4096u, FX_READ | FX_WRITE, 16u};

    FxPlatformOwner owners[9];
    memset(owners, 0, sizeof(owners));
    uint64_t cookies[9] = {0};
    FxNamedBinding dev_b = {0};
    const uint32_t zords[9] = {10u, 10u, 5u, 20u, 10u, 15u, 1u, 30u, 10u};
    for (int i = 0; i < 9; ++i) {
        assert(fx_platform_init(&owners[i], &splat, (uint32_t)(10 + i), 1u, FX_SDK_CAPS) == FX_OK);
        assert(fx_platform_bind_module(&owners[i], &sc_mod, sc_mod_img, sizeof(sc_mod_img)) == FX_OK);
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, &dev_b, &owners[i], (uint64_t)(100 + i), &cookies[i], NULL, NULL) == FX_OK);
    }
    FxServiceRequest q; FxServiceReply a;
    FxSceneSubmission sub = {FX_SCENE_ABI, (uint32_t)sizeof(sub), FX_SCENE_GLOBAL_PAGE, 640u, 480u, 2u, (uintptr_t)sc_mod_img};
    /* Set z_order=10 on owner 0 & submit two global frames so BOTH store.scene[0] and store.scene[1] allocate & retain (kills 45 i<2->i<1)! */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = zords[0];
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[0], 100u, &cookies[0], &q, &a) == FX_OK);
    for (int f = 0; f < 2; ++f) {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[0], 100u, &cookies[0], &q, &a) == FX_OK);
    }
    /* Attach owners 1..7 at z_orders 10, 5, 20, 10, 15, 1, 30 to fill all 8 layer slots (slots 1..8)! */
    for (int i = 1; i < 8; ++i) {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = zords[i];
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[i], (uint64_t)(100 + i), &cookies[i], &q, &a) == FX_OK);
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[i], (uint64_t)(100 + i), &cookies[i], &q, &a) == FX_OK);
    }
    assert(fx_native_scene_layers_snapshot(&snap) == FX_OK && snap.count == 8u);
    /* Verify strict ascending (z_order, reg_seq) order (kills 84 j-1->j-0 and 86 <= -> <)! */
    for (uint32_t k = 1u; k < snap.count; ++k) {
        assert(snap.layers[k - 1u]->z_order < snap.layers[k]->z_order ||
               (snap.layers[k - 1u]->z_order == snap.layers[k]->z_order &&
                snap.layers[k - 1u]->reg_seq < snap.layers[k]->reg_seq));
    }
    /* 9th layer (owner 8) when all 8 slots full -> FX_BUDGET (kills 171)! */
    {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[8], 108u, &cookies[8], &q, &a) == FX_BUDGET);
    }
    /* Fail gui_object_insert on the 8th slot layer during reorder so layer_evict_cb evicts layer_slot==8 (kills 126 <= -> <)! */
    uint32_t slot8_idx = 0u;
    for (uint32_t k = 0u; k < 8u; ++k) if (snap.layers[k]->layer_slot == 8u) slot8_idx = k;
    g_insert_seq = 0u;
    g_insert_fail_mask = (1u << slot8_idx);
    /* Trigger sync_global_order via SET_ZORDER on owner 0 */
    {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SET_ZORDER; q.arg[3] = 12u;
        (void)fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[0], 100u, &cookies[0], &q, &a);
    }
    g_insert_fail_mask = 0;
    assert((g_layer_reg.slot_mask & (1u << 7u)) == 0u); /* slot 8 bit cleared by eviction! */

    /* HIDE remaining middle layer to verify shift r->layers[j-1] = r->layers[j] (kills AM313 195 j-1 -> j-0)! */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_SCENE_HIDE;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[2], 102u, &cookies[2], &q, &a) == FX_OK);
    assert(fx_native_scene_layers_snapshot(&snap) == FX_OK && snap.count == 6u);
    for (uint32_t k = 0u; k < snap.count; ++k) assert(snap.layers[k]->owner != &owners[2]); /* kills AM313! */

    /* AM314 (L171 FX_BUDGET -> FX_OK): with count < 8 but slot_mask == 0xFFu, register_layer reaches slot >= MAX -> FX_BUDGET! */
    {
        uint32_t saved_mask = g_layer_reg.slot_mask;
        g_layer_reg.slot_mask = 0xFFu;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
        assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &dev_b, &owners[8], 108u, &cookies[8], &q, &a) == FX_BUDGET);
        g_layer_reg.slot_mask = saved_mask;
    }

    /* Clean up all scene owners; verify AM308 (retain_storage L45 i<2u -> i<1u sets bit 4u for scene[1].commands)! */
    {
        FxProviderContext *pc0 = atomic_load(&owners[0].provider_contexts);
        FxNativeSceneBudget *bg0 = pc0 ? pc0->context : NULL;
        assert(bg0 && bg0->head && bg0->head->store.scene[1].commands != NULL);
        bg0->head->retained_mask = 0u;
        (void)fx_native_scene_resource(NULL, FX_RESOURCE_PANIC, &dev_b, &owners[0], 100u, &cookies[0], NULL, NULL);
        assert((bg0->head->retained_mask & 4u) != 0u); /* kills AM308 L45 i<2u -> i<1u! */
    }
    for (int i = 1; i < 9; ++i) {
        (void)fx_native_scene_resource(NULL, FX_RESOURCE_DETACH, &dev_b, &owners[i], (uint64_t)(100 + i), &cookies[i], NULL, NULL);
    }
    for (int i = 0; i < 9; ++i) {
        for (FxProviderContext *pc = atomic_load(&owners[i].provider_contexts); pc; ) {
            FxProviderContext *nxt = pc->next;
            FxNativeSceneBudget *bg = pc->context;
            for (FxNativeSceneState *st = bg ? bg->head : NULL; st; ) {
                FxNativeSceneState *sn = st->next;
                free(st->store.scene[0].commands);
                free(st->store.scene[0].data);
                free(st->store.scene[1].commands);
                free(st->store.scene[1].data);
                free(st);
                st = sn;
            }
            free(bg);
            pc = nxt;
        }
        owners[i].provider_contexts = NULL;
        fx_platform_destroy(&owners[i]);
    }
    fx_native_scene_layers_reset();
}

/* Native UI & Reader helpers */
static void rdr_wide_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 30000; b[3] = 30000; }
static uint32_t rdr_tiny_meas(void *o, int16_t sz[2]) { (void)o; sz[0] = 1; sz[1] = 1; return 1u; }
static int g_ui_live = 0, g_ui_src_rel_calls = 0;
static void *g_ui_tracked[256];
static int g_ui_tracked_n = 0;
static void *ui_plain_alloc(uint32_t bytes) {
    ++g_ui_live;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p && g_ui_tracked_n < 256) g_ui_tracked[g_ui_tracked_n++] = p;
    return p;
}
static void ui_free_tracked(void) {
    for (int i = 0; i < g_ui_tracked_n; ++i) free(g_ui_tracked[i]);
    g_ui_tracked_n = 0;
}
static void *ui_src_alloc(FxNativeUi *u, uint32_t bytes) {
    (void)u;
    ++g_ui_live;
    return calloc(1u, bytes ? bytes : 1u);
}
static void ui_src_release(FxNativeUi *u, void *p, uint32_t bytes, uint32_t published) {
    (void)u; (void)bytes; (void)published;
    if (p) { --g_ui_live; ++g_ui_src_rel_calls; free(p); }
}
static uint32_t ui_src_dest(FxNativeUi *u, uint32_t slot) { return u->page_base + slot + 1u; }
static void *ui_doc_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void ui_doc_free(void *p) { free(p); }
static FxResult ui_doc_io_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (!b || !b->address) return FX_ARGUMENT;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        void *(*fn)(uint32_t, uint32_t) = (void *(*)(uint32_t, uint32_t))b->address;
        void *p = fn((uint32_t)args[0], (uint32_t)args[1]);
        if (ret) *ret = (uintptr_t)p;
        return FX_OK;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        void (*fn)(void *) = (void (*)(void *))b->address;
        fn((void *)(uintptr_t)args[0]);
        if (ret) *ret = 0u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}
static void ui_publish_doc(FxPlatformOwner *owner, uint64_t *doc_cookie, uint32_t ctrl, const char *text, uint32_t len) {
    FxServiceRequest q; FxServiceReply a;
    FxNamedBinding db = {0};
    db.name = "core.ui.document";
    FxUiDocumentRequest dr = {0};
    dr.control = ctrl; dr.bytes = len;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_DOCUMENT_BEGIN; q.bytes = sizeof(dr); memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, &db, owner, 77u, doc_cookie, &q, &a) == FX_OK);
    uint64_t tok = a.value[0];
    uint32_t max_ch = (uint32_t)(FX_SERVICE_BYTES - sizeof(FxUiDocumentRequest));
    for (uint32_t off = 0u; off < len; ) {
        uint32_t ch = (len - off > max_ch) ? max_ch : (len - off);
        memset(&dr, 0, sizeof(dr));
        dr.control = ctrl; dr.token = tok; dr.offset = off; dr.bytes = ch;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_DOCUMENT_WRITE; q.bytes = (uint32_t)sizeof(dr) + ch;
        memcpy(q.data, &dr, sizeof(dr));
        memcpy(q.data + sizeof(dr), text + off, ch);
        assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, &db, owner, 77u, doc_cookie, &q, &a) == FX_OK);
        off += ch;
    }
    memset(&dr, 0, sizeof(dr));
    dr.control = ctrl; dr.token = tok;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_DOCUMENT_COMMIT; q.bytes = sizeof(dr); memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, &db, owner, 77u, doc_cookie, &q, &a) == FX_OK);
}
static uint32_t rdr_rel_txt(void *o) { (void)o; return 1u; }
static void rdr_mark_dirty(void *o, uint32_t v) { (void)o; (void)v; }
static FxNativeUi *g_rdr_ui_ptr = NULL;
static uint32_t rdr_measure(void *o, int16_t sz[2]) {
    (void)o;
    int32_t lines = 1;
    if (g_rdr_ui_ptr && g_rdr_ui_ptr->reader) {
        const uint16_t *p = g_rdr_ui_ptr->reader->work.text;
        for (uint32_t i = 0u; i < FX_TEXT_PAGE_UNITS && p[i]; ++i) {
            if (p[i] == (uint16_t)'\n') ++lines;
        }
    }
    int32_t h = lines * 20;
    if (h > 30000) h = 30000;
    sz[0] = 60;
    sz[1] = (int16_t)h;
    return 1u;
}
static void rdr_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 200; b[3] = 60; }
static _Alignas(8) uint8_t g_title_obj[512];
static void *rdr_child(void *p, uint32_t id) { (void)p; (void)id; return g_title_obj; }
static void rdr_refresh_noop(FxPlatformOwner *o) { (void)o; }
static void ui_obs_noop(void *c, uint32_t b, uint32_t op) { (void)c; (void)b; (void)op; }

static void test_native_ui_and_reader_survivors(void) {
    FxNamedBinding ubinds[2];
    memset(ubinds, 0, sizeof(ubinds));
    ubinds[0].name = "rtos.memory.allocate"; ubinds[0].kind = FX_BIND_FUNCTION; ubinds[0].abi = FX_CALL_U64_8; ubinds[0].version = 1u; ubinds[0].address = (uintptr_t)ui_doc_alloc;
    ubinds[1].name = "rtos.memory.release"; ubinds[1].kind = FX_BIND_FUNCTION; ubinds[1].abi = FX_CALL_U64_8; ubinds[1].version = 1u; ubinds[1].address = (uintptr_t)ui_doc_free;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.bindings = ubinds;
    plat.count = 2u;
    plat.io.call = ui_doc_io_call;
    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 3u, 1u, FX_SDK_CAPS) == FX_OK);
    FxNamedBinding doc_b = {0};
    doc_b.name = "core.ui.document";
    uint64_t doc_cookie = 0u;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, &doc_b, &owner, 77u, &doc_cookie, NULL, NULL) == FX_OK);

    FxNativeUi u;
    memset(&u, 0, sizeof(u));
    /* native_ui.c:24 x2: NULL u or NULL page -> 0! */
    static uint8_t dummy_hdr[272];
    memset(dummy_hdr, 0, sizeof(dummy_hdr));
    FxNativeDescriptor dummy_desc = {0};
    dummy_desc.header = (uintptr_t)dummy_hdr;
    FxNativePage dummy_pg;
    memset(&dummy_pg, 0, sizeof(dummy_pg));
    dummy_pg.identity = (0x7000u << 16);
    dummy_pg.descriptor = (uintptr_t)&dummy_desc;
    assert(fx_native_ui_page_matches(NULL, &dummy_pg) == 0);
    assert(fx_native_ui_page_matches(&u, NULL) == 0);

    FxNativeEvent nav[FX_NATIVE_EVENTS];
    memset(nav, 0, sizeof(nav));
    nav[0].event = 10u;
    nav[1].event = 99u;
    FxNativeRow tmpl = {{0}};
    FxNativeMenuProfile mprof = {
        .page = &dummy_pg,
        .row = &tmpl,
        .navigation = nav,
        .terminal = 99u,
        .back_event = 20u,
        .select_events = {10u, 10u, 10u, 10u},
        .stay = 0x7000u,
        .back = 0x7000u,
    };
    uintptr_t acts[FX_UI_CONTROLS] = {0}, opts[FX_UI_OPTIONS] = {0}, cbs[5] = {0};
    for (uint32_t i = 0u; i < FX_UI_CONTROLS; ++i) acts[i] = 0x1000u;
    for (uint32_t i = 0u; i < FX_UI_OPTIONS; ++i) opts[i] = 0x2000u;
    for (uint32_t i = 0u; i < 5u; ++i) cbs[i] = 0x3000u;

    assert(fx_native_ui_init(&u, &owner, &mprof, ui_plain_alloc, 0x7100u, 4000u, 0x7800u, acts, opts, cbs) == FX_OK);
    /* native_ui.c:57 already initialized -> FX_BUSY! */
    assert(fx_native_ui_init(&u, &owner, &mprof, ui_plain_alloc, 0x7100u, 4000u, 0x7800u, acts, opts, cbs) == FX_BUSY);

    /* native_ui.c:6 account_retained loop i < FX_NATIVE_UI_PAGES (ASan kills <=)! */
    fx_native_ui_account_retained(&u);

    /* native_ui.c:84 & 85: root_visible with 0 controls == 1; with hidden root == 0! */
    assert(fx_native_ui_root_visible(&u) == 1);
    FxServiceRequest q; FxServiceReply a;
    FxUiControl c_root = {0};
    c_root.abi = FX_UI_CONTROL_ABI; c_root.bytes = sizeof(c_root);
    c_root.id = 1u; c_root.kind = FX_UI_PAGE; c_root.flags = FX_UI_ROOT; /* NOT visible! */
    strcpy(c_root.label, "Root");
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(c_root); memcpy(q.data, &c_root, sizeof(c_root));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);
    assert(fx_native_ui_root_visible(&u) == 0); /* kills 84 count == 0 -> != 0! */
    c_root.flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED;
    memcpy(q.data, &c_root, sizeof(c_root));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);
    assert(fx_native_ui_root_visible(&u) == 1);

    /* Add a subpage (id=2, slot 1 -> page 0x7101), a choice (id=3), and a document (id=4) */
    FxUiControl c_sub = {0};
    c_sub.abi = FX_UI_CONTROL_ABI; c_sub.bytes = sizeof(c_sub);
    c_sub.id = 2u; c_sub.parent = 1u; c_sub.kind = FX_UI_PAGE; c_sub.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    strcpy(c_sub.label, "Sub");
    memcpy(q.data, &c_sub, sizeof(c_sub));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    FxUiControl c_ch = {0};
    c_ch.abi = FX_UI_CONTROL_ABI; c_ch.bytes = sizeof(c_ch);
    c_ch.id = 3u; c_ch.parent = 1u; c_ch.kind = FX_UI_CHOICE; c_ch.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    c_ch.option_count = 2u; c_ch.value = 0u;
    strcpy(c_ch.label, "Mode"); strcpy(c_ch.options[0], "A"); strcpy(c_ch.options[1], "B");
    memcpy(q.data, &c_ch, sizeof(c_ch));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    FxUiControl c_doc = {0};
    c_doc.abi = FX_UI_CONTROL_ABI; c_doc.bytes = sizeof(c_doc);
    c_doc.id = 4u; c_doc.parent = 1u; c_doc.kind = FX_UI_DOCUMENT; c_doc.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    strcpy(c_doc.label, "Doc");
    memcpy(q.data, &c_doc, sizeof(c_doc));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    /* Publish multi-page document text for id=4 so Next & Previous history work! */
    char long_doc[1024];
    for (int i = 0; i < 500; ++i) { long_doc[i * 2] = (char)('A' + (i % 26)); long_doc[i * 2 + 1] = '\n'; }
    long_doc[1000] = '\0';
    ui_publish_doc(&owner, &doc_cookie, 4u, long_doc, 1000u);

    /* Snapshot layout into FxNativeUi and build root page 0x7100 and child page 0x7102 (slot 2 = c_sub at controls[1]) */
    FxNativeUiSource usrc = {0};
    usrc.allocate = ui_src_alloc;
    usrc.release = ui_src_release;
    usrc.destination = ui_src_dest;
    u.request_refresh = rdr_refresh_noop;
    FxNativePage *pg_root = fx_native_ui_page(&u, 0x7100u);
    assert(pg_root != NULL);
    /* native_ui.c:278: open page 0x7102 (i == 2 -> controls[1] == c_sub FX_UI_PAGE -> FX_OK, whereas controls[2] is CHOICE!) */
    /* native_ui.c:84 & 85 (AM343): force fx_ui_presence to fail (owner.ui == NULL) so L85 fallback loop executes! */
    {
        FxOwnerUi *sv_ui = owner.ui;
        uint32_t sv_cnt = u.count;
        uint32_t sv_f0 = u.controls[0].flags, sv_f1 = u.controls[1].flags;
        u.count = 1u;
        u.controls[0].flags = FX_UI_VISIBLE;
        u.controls[1].flags = FX_UI_ROOT; /* hidden root at index 1 == u.count! */
        owner.ui = NULL;
        assert(fx_native_ui_root_visible(&u) == 1); /* kills AM343 L85 i < u->count -> i <= u->count! */
        owner.ui = sv_ui;
        u.count = sv_cnt;
        u.controls[0].flags = sv_f0;
        u.controls[1].flags = sv_f1;
    }

    assert(fx_native_ui_open(&u, 0x7100u) == FX_OK);
    assert(fx_native_ui_presented(&u, u.revision) == FX_OK);
    /* AM337 (native_ui.c:6 i < FX_NATIVE_UI_PAGES -> <=): u.pinned[0] is now 1u right after u.pages[],
     * so mutant reads non-zero u.pages[18] and sets u.editor_accounted = 1u even though u.editor == NULL! */
    u.observer = (FxAllocationObserver){&u, ui_obs_noop};
    atomic_store(&u.editor_accounted, 0u);
    fx_native_ui_account_retained(&u);
    assert(atomic_load(&u.editor_accounted) == 0u); /* kills AM337! */
    u.observer = (FxAllocationObserver){0};
    assert(fx_native_ui_open(&u, 0x7102u) == FX_OK); /* kills 278 i-1 -> i-0! */
    assert(fx_native_ui_close(&u, 0x7102u) == FX_OK);

    /* native_ui.c:27 x2: editor current on picker slot FX_NATIVE_UI_PAGES - 1u ONLY! */
    FxNativeUiEditor fake_ed;
    memset(&fake_ed, 0, sizeof(fake_ed));
    fake_ed.opened = 1u;
    fake_ed.native.page.descriptor = 0xabcdef00ULL;
    u.editor = &fake_ed;
    assert(fx_native_ui_page_matches(&u, pg_root) == 1); /* slot 0 MUST NOT check editor descriptor (kills 27 == -> !=)! */
    FxNativePage ed_pg = {0};
    ed_pg.identity = (0x7100u + FX_NATIVE_UI_PAGES - 1u) << 16;
    ed_pg.descriptor = 0xabcdef00ULL;
    assert(fx_native_ui_page_matches(&u, &ed_pg) == 1);  /* picker slot MUST match editor (kills 27 -1u -> -0u)! */
    u.editor = NULL;

    /* native_ui.c:139 (action when owner!=RUNNING -> FX_STATE; when RUNNING -> FX_OK & AM345 L157 -1u -> -0u!) */
    atomic_store(&owner.phase, FX_OWNER_FAULT);
    assert(fx_native_ui_action(&u, 2u) == FX_STATE); /* kills 139 != -> ==! */
    atomic_store(&owner.phase, FX_OWNER_RUNNING);
    u.source = &usrc;
    atomic_store(&u.page_accounted[FX_NATIVE_UI_PAGES - 1u], 1u);
    atomic_store(&u.editor_accounted, 77u);
    assert(fx_native_ui_action(&u, 2u) == FX_OK);
    assert(atomic_load(&u.page_accounted[FX_NATIVE_UI_PAGES - 1u]) == 0u &&
           atomic_load(&u.editor_accounted) == 77u); /* kills AM345 L157 -1u -> -0u! */
    u.source = NULL;

    /* native_ui.c:96 & 109: prepare_navigation stale source -> FX_EMPTY (109), valid navigation_active parent==parent (96) */
    uint32_t dest = 0u;
    u.navigation_pending = 1u;
    u.navigation_source = 0x7199u;
    assert(fx_native_ui_prepare_navigation(&u, pg_root, &dest) == FX_EMPTY); /* kills 109 FX_EMPTY -> FX_OK! */
    u.navigation_pending = 1u;
    u.navigation_source = 0x7100u;
    u.navigation_target = 0x7102u;
    u.navigation_slot = 1u;
    u.navigation_control = u.controls[1].id;
    u.navigation_kind = u.controls[1].kind;
    u.navigation_parent = u.controls[1].parent;
    assert(fx_native_ui_prepare_navigation(&u, pg_root, &dest) == FX_OK && dest == 0x7102u); /* kills 96 != -> ==! */

    /* native_ui.c:233 (program local == FX_UI_CONTROLS -> FX_INTEGRITY) & 194 (picker option 0 ident == row_base + FX_UI_CONTROLS)! */
    FxNativeMenu *m0 = u.pages[0];
    FxNativeRowProgram bad_prog;
    memset(&bad_prog, 0, sizeof(bad_prog));
    bad_prog.menu = m0;
    bad_prog.row = u.row_base + FX_UI_CONTROLS; /* local == FX_UI_CONTROLS! */
    uint32_t saved_w6 = m0->rows[0].word[6];
    uintptr_t saved_ev0 = m0->events[0];
    m0->rows[0].word[6] = bad_prog.row;
    m0->programs[0] = &bad_prog;
    m0->events[0] = (uintptr_t)bad_prog.events;
    u.source = &usrc;
    assert(fx_native_ui_event(&u, pg_root, &bad_prog.events[0]) == FX_INTEGRITY); /* kills 233 >= -> >! */
    u.source = NULL;
    m0->rows[0].word[6] = saved_w6;
    m0->programs[0] = NULL;
    m0->events[0] = saved_ev0;

    /* Picker page option 0 event dispatch at ident == row_base + FX_UI_CONTROLS (kills 194 < -> <=)! */
    assert(fx_native_ui_action(&u, 2u) == FX_OK); /* editing = 2 (c_ch) */
    uint32_t picker_page_id = 0x7100u + FX_NATIVE_UI_PAGES - 1u;
    FxNativePage *pg_pick = fx_native_ui_page(&u, picker_page_id);
    assert(pg_pick != NULL);
    assert(fx_native_ui_open(&u, picker_page_id) == FX_OK);
    assert(fx_native_ui_presented(&u, u.revision) == FX_OK);
    FxNativeMenu *mp = u.pages[FX_NATIVE_UI_PAGES - 1u];
    /* Find row in picker menu whose word[6] == u.row_base + FX_UI_CONTROLS (option 0) */
    int found_opt0 = 0;
    for (uint32_t ri = 0u; ri < mp->descriptor.count; ++ri) {
        if (mp->rows[ri].word[6] == u.row_base + FX_UI_CONTROLS) {
            const FxNativeEvent *evp = (const FxNativeEvent *)mp->events[ri];
            assert(fx_native_ui_event(&u, pg_pick, &evp[0]) == FX_OK);
            found_opt0 = 1;
            break;
        }
    }
    assert(found_opt0 == 1);
    assert(fx_native_ui_close(&u, picker_page_id) == FX_OK);

    /* --- native_ui_reader.c ALL 16 survivors --- */
    FxNativeDialogStyle dprof = {0};
    FxNativeUiReaderProfile rprof = {
        .title = {
            .current_page = (uintptr_t)disp_cur_page,
            .lookup = (uintptr_t)rdr_child,
            .release_text = (uintptr_t)rdr_rel_txt,
            .mark_dirty = (uintptr_t)rdr_mark_dirty,
            .destructor = 0x55551111ULL,
        },
        .measure = (uintptr_t)rdr_measure,
        .bounds = (uintptr_t)rdr_bounds,
        .width = 200u,
        .height = 60u,
    };
    u.dialog = &dprof;
    u.reader_profile = &rprof;
    g_rdr_ui_ptr = &u;

    /* 1. Test allocate/release fallback when u.source == NULL (kills 9 &&->||, 11 !=->==, 19 &&->||)! */
    u.source = NULL;
    u.editing = 3u; /* c_doc */
    plat.count = 0u;
    assert(fx_native_ui_reader_begin(&u) == FX_BUDGET); /* no rtos.memory.allocate binding -> returns 0 cleanly without NULL deref! */

    /* Now bind rtos.memory.allocate/release with non-NULL address & wrong kind first, then valid kind (kills AM354 11 != -> ==)! */
    FxNamedBinding rbinds[2];
    memset(rbinds, 0, sizeof(rbinds));
    rbinds[0].name = "rtos.memory.allocate";
    rbinds[0].kind = FX_BIND_TABLE; rbinds[0].abi = FX_CALL_U64_8; rbinds[0].version = 1u; rbinds[0].address = (uintptr_t)ui_doc_alloc;
    rbinds[1].name = "rtos.memory.release";
    rbinds[1].kind = FX_BIND_FUNCTION; rbinds[1].abi = FX_CALL_U64_8; rbinds[1].version = 1u; rbinds[1].address = (uintptr_t)ui_doc_free;
    plat.bindings = rbinds; plat.count = 2u;
    assert(fx_native_ui_reader_begin(&u) == FX_BUDGET); /* wrong kind rejected */
    rbinds[0].kind = FX_BIND_FUNCTION;
    assert(fx_native_ui_reader_begin(&u) == FX_OK && u.reader != NULL); /* valid FX_BIND_FUNCTION succeeds (kills AM354 != -> ==)! */
    fx_native_ui_reader_close(&u);
    free(u.reader);
    u.reader = NULL;
    plat.bindings = ubinds; plat.count = 2u;

    /* Restore u.source with counting allocator/release */
    u.source = &usrc;
    assert(fx_native_ui_reader_begin(&u) == FX_OK); /* kills 47 r->result != FX_OK -> ==! */
    /* Ensure picker page struct exists for reader_refresh */
    if (!u.pages[FX_NATIVE_UI_PAGES - 1u]) {
        u.pages[FX_NATIVE_UI_PAGES - 1u] = ui_plain_alloc((uint32_t)sizeof(FxNativeMenu));
    }
    FxNativeMenu *rmenu = u.pages[FX_NATIVE_UI_PAGES - 1u];
    rmenu->page.surface = (uintptr_t)g_title_obj;
    rmenu->page.content = (uintptr_t)g_title_obj;
    g_cur_page_ptr = &rmenu->page;
    memset(g_title_obj, 0, sizeof(g_title_obj));
    uint32_t r_res = *(const uint32_t *)(rmenu->header + 0x44u);
    uint32_t r_tid = *(const uint32_t *)(rmenu->header + 0x7cu);
    ((uint32_t *)g_title_obj)[0] = r_tid;
    ((uint32_t *)g_title_obj)[2] = r_res;
    ((uint32_t *)g_title_obj)[3] = 2u;
    *(uintptr_t *)(g_title_obj + 0x58u) = 0x55551111ULL;
    assert(fx_native_ui_open(&u, picker_page_id) == FX_OK);
    uint32_t changed = 0u;
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_OK && changed != 0u);
    assert(fx_native_ui_presented(&u, u.revision) == FX_OK);
    /* L77: refresh when !pending and presented_revision == revision MUST return FX_EMPTY! */
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_EMPTY);

    /* L56: at page 0 (history == NULL), option 0 (Prev) MUST be 0 and option 1 (Next) MUST be 1! */
    assert(fx_native_ui_reader_enabled(&u, 0u) == 0);
    assert(fx_native_ui_reader_enabled(&u, 1u) == 1);

    /* Advance Next twice -> allocates 2 FxReaderHistory nodes, then step Prev once (pending==3 -> frees 1 history node!) */
    assert(fx_native_ui_reader_option(&u, 1u) == FX_OK);
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_OK);
    uint32_t page1_off = u.reader->offset;
    assert(page1_off > 0u && fx_native_ui_reader_enabled(&u, 0u) == 1);
    assert(fx_native_ui_reader_option(&u, 1u) == FX_OK);
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_OK);
    assert(u.reader->offset > page1_off);

    /* Step Prev (option 0 -> pending == 3u): MUST restore page1_off and call release() (kills 89 3u->2u and 19 SKIP:release)! */
    int rel_before_prev = g_ui_src_rel_calls;
    assert(fx_native_ui_reader_option(&u, 0u) == FX_OK);
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_OK);
    assert(u.reader->offset == page1_off && g_ui_src_rel_calls == rel_before_prev + 1);

    /* L55: when reader->result != FX_OK (e.g. FX_EMPTY), reader_enabled MUST return 0! */
    u.reader->result = FX_EMPTY;
    assert(fx_native_ui_reader_enabled(&u, 0u) == 0);
    u.reader->result = FX_OK;

    /* L117 (AM364: editing == u->count with controls[count].kind == FX_UI_DOCUMENT -> 0) & L121 */
    const uint16_t *rtxt = NULL; uint32_t rbytes = 0u;
    uint32_t saved_ed = u.editing;
    uint32_t saved_k = u.controls[u.count].kind;
    u.controls[u.count].kind = FX_UI_DOCUMENT;
    u.editing = u.count;
    assert(fx_native_ui_reader_text(&u, 4000u + FX_UI_CONTROLS + u.count, &rtxt, &rbytes) == 0); /* kills AM364 117 >= -> >! */
    u.controls[u.count].kind = saved_k;
    u.editing = saved_ed;
    for (uint32_t k = 0u; k < FX_TEXT_PAGE_UNITS; ++k) u.reader->display[k] = (uint16_t)'X';
    assert(fx_native_ui_reader_text(&u, 4000u + FX_UI_CONTROLS + saved_ed, &rtxt, &rbytes) == 1);
    assert(rbytes == FX_TEXT_PAGE_UNITS * 2u); /* kills 121 < -> <= via ASan! */

    /* L27 x2 & L106: close picker page -> MUST call fx_native_ui_reader_close and free remaining history node! */
    int rel_before_close = g_ui_src_rel_calls;
    assert(fx_native_ui_close(&u, picker_page_id) == FX_OK);
    assert(u.reader->opened == 0u && u.reader->history == NULL && g_ui_src_rel_calls == rel_before_close + 1);

    /* AM360 (L19 && -> ||): close with u.source != NULL && u.source->release == NULL & non-NULL history falls back to rtos.memory.release! */
    {
        FxNativeUiSource usrc_no_rel = usrc;
        usrc_no_rel.release = NULL;
        u.source = &usrc_no_rel;
        u.reader->history = (FxReaderHistory *)calloc(1u, sizeof(FxReaderHistory));
        fx_native_ui_reader_close(&u);
        assert(u.reader->history == NULL);
        u.source = &usrc;
    }

    /* L41: re-begin with pre-populated history on closed reader -> fx_native_ui_reader_begin MUST close/free stale history! */
    u.editing = 3u;
    FxReaderHistory *stale_h = ui_src_alloc(&u, (uint32_t)sizeof(FxReaderHistory));
    u.reader->history = stale_h;
    rel_before_close = g_ui_src_rel_calls;
    assert(fx_native_ui_reader_begin(&u) == FX_OK);
    assert(g_ui_src_rel_calls == rel_before_close + 1);
    fx_native_ui_reader_close(&u);

    /* AM366 (L106 +1u -> +2u): force work.units == FX_TEXT_PAGE_UNITS - 1u (2047); mutant overwrites u.reader->opened right after display[2048]! */
    rprof.bounds = (uintptr_t)rdr_wide_bounds;
    rprof.measure = (uintptr_t)rdr_tiny_meas;
    {
        int16_t wide_b[4] = {0, 0, 30000, 30000};
        memcpy(g_title_obj + 0xd0u, wide_b, sizeof(wide_b));
    }
    char full_page_doc[FX_TEXT_PAGE_UNITS + 64u];
    memset(full_page_doc, 'M', sizeof(full_page_doc));
    ui_publish_doc(&owner, &doc_cookie, 4u, full_page_doc, FX_TEXT_PAGE_UNITS + 32u);

    u.editing = 3u;
    assert(fx_native_ui_reader_begin(&u) == FX_OK);
    u.reader->opened = 1u;
    assert(fx_native_ui_reader_refresh(&u, &changed) == FX_OK);
    assert(u.reader->work.units == FX_TEXT_PAGE_UNITS - 1u && u.reader->opened == 1u); /* kills AM366 +1u -> +2u! */
    fx_native_ui_reader_close(&u);

    /* Free retained UI menus & reader for LSan */
    free(u.reader);
    ui_free_tracked();
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_DETACH, &doc_b, &owner, 77u, &doc_cookie, NULL, NULL) == FX_OK);
    fx_platform_destroy(&owner);
}

/* Branch booster for native_apps.c, native_title.c, native_text.c */
static uint32_t apps_cnt_cb(void *c) { return *(uint32_t *)c; }
static FxNativeAppLink *g_app_link_head = NULL;
static FxResult apps_ent_cb(void *c, uint32_t i, const FxNativePage *pg, int nav, FxNativeAppEntry *out) {
    (void)c; (void)pg; (void)nav;
    memset(out, 0, sizeof(*out));
    out->text = 100u + i;
    out->page = (i == 0u) ? 0x7000u : (0x7100u + i);
    out->enabled = 1u;
    out->value = i;
    out->links = &g_app_link_head;
    return FX_OK;
}
static FxResult apps_act_cb(void *c, uint32_t i) { (void)c; (void)i; return FX_OK; }

static void test_apps_and_title_branches(void) {
    static uint8_t parent_hdr[272];
    memset(parent_hdr, 0, sizeof(parent_hdr));
    FxNativeDescriptor parent_desc = {0};
    parent_desc.header = (uintptr_t)parent_hdr;
    FxNativePage parent_pg;
    memset(&parent_pg, 0, sizeof(parent_pg));
    parent_pg.identity = (0x7000u << 16);
    parent_pg.descriptor = (uintptr_t)&parent_desc;
    FxNativeEvent nav[FX_NATIVE_EVENTS];
    memset(nav, 0, sizeof(nav));
    nav[0].event = 10u; nav[1].event = 20u; nav[2].event = 99u;
    FxNativeRow tmpl = {{0}};
    FxNativeMenuProfile mprof = {
        .page = &parent_pg, .row = &tmpl, .navigation = nav,
        .terminal = 99u, .back_event = 20u, .select_events = {10u, 10u, 10u, 10u},
        .stay = 0x7000u, .back = 0x7000u,
    };
    uintptr_t cbs[5] = {
        (uintptr_t)rdr_rel_txt, (uintptr_t)rdr_rel_txt, (uintptr_t)rdr_rel_txt,
        (uintptr_t)rdr_rel_txt, (uintptr_t)rdr_rel_txt,
    };
    uint32_t app_count = 12u;
    FxNativeApps apps;
    memset(&apps, 0, sizeof(apps));
    g_apps_dom = &apps;
    assert(fx_native_apps_init(&apps, &mprof, cbs, &app_count, ui_plain_alloc, apps_cnt_cb, apps_ent_cb, apps_act_cb,
                               1u, 2u, 3u, 4u, 5u, 6u, 7u) == FX_OK);
    FxNativePage *ap0 = fx_native_apps_page(&apps, FX_NATIVE_WONDER_PAGE);
    assert(ap0 != NULL);
    FxNativePage *ap1 = fx_native_apps_page(&apps, FX_NATIVE_APPLICATION_PAGE_BASE);
    assert(ap1 != NULL);
    /* Open, evaluate condition & value, prepare navigation, close */
    ((uint32_t (*)(void *))apps.root.native.callbacks[0])(ap0);
    int en = 0;
    (void)fx_native_apps_value(&apps, ap0, 0x7b00u, &en);
    assert(en == 1);
    const FxNativeEvent *ev0 = (const FxNativeEvent *)apps.root.native.events[0];
    assert(fx_native_apps_condition(ap0, &ev0[0]) == 1u);
    const FxNativeEvent *ev1 = (const FxNativeEvent *)apps.root.native.events[1];
    assert(fx_native_apps_condition(ap0, &ev1[0]) == 0u);
    uint32_t dest = 0u;
    assert(fx_native_apps_prepare_navigation(&apps, ap0, &dest) == FX_OK && dest == 0x7101u);
    ((uint32_t (*)(void *))apps.root.native.callbacks[1])(ap0);
    fx_native_apps_account_retained(&apps);

    ui_free_tracked();
    g_apps_dom = NULL;
}

int main(void) {
    test_display_and_scene_survivors();
    test_native_ui_and_reader_survivors();
    test_apps_and_title_branches();
    return 0;
}
'''
            srcs = [
                ROOT / 'src' / 'native_display.c',
                ROOT / 'src' / 'native_display_vg.c',
                ROOT / 'src' / 'native_display_restore.c',
                ROOT / 'src' / 'scene.c',
                ROOT / 'src' / 'native_scene.c',
                ROOT / 'src' / 'native_ui.c',
                ROOT / 'src' / 'native_ui_build.c',
                ROOT / 'src' / 'native_ui_values.c',
                ROOT / 'src' / 'native_ui_routes.c',
                ROOT / 'src' / 'native_editor.c',
                ROOT / 'src' / 'native_ui_editor.c',
                ROOT / 'src' / 'native_ui_reader.c',
                ROOT / 'src' / 'native_ui_pager.c',
                ROOT / 'src' / 'native_ui_callbacks.c',
                ROOT / 'src' / 'native_apps.c',
                ROOT / 'src' / 'native_menu.c',
                ROOT / 'src' / 'native_title.c',
                ROOT / 'src' / 'native_text.c',
                ROOT / 'src' / 'text_regions.c',
                ROOT / 'src' / 'text.c',
                ROOT / 'src' / 'text_fit.c',
                ROOT / 'src' / 'text_page.c',
                ROOT / 'src' / 'ui_dispatch.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'accounting.c',
                ROOT / 'src' / 'capacity.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
                ROOT / 'src' / 'slot_pool.c',
            ]
            _build_and_run(
                td,
                'w4_03_main',
                srcs,
                c_src,
                extra_cflags=[
                    '-DFX_PORT_DDR_MIN=0ULL',
                    '-DFX_PORT_DDR_MAX=0xFFFFFFFFFFFFFFFFULL',
                ],
            )

    def test_04_rtos_observation_services_stream_tasks_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t04_') as tmp:
            td = Path(tmp)
            c_src = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fenestra_native_rtos.h"
#include "fenestra_observation.h"
#include "fenestra_services.h"
#include "fenestra_stream.h"
#include "fenestra_tasks.h"
#include "fenestra_ptp.h"
#include "fenestra_sha256.h"
#include "fenestra_native_ui.h"
#include "fenestra_extensions.h"
#include "fenestra_port_services.h"
#include "fenestra_resident.h"
#include "fenestra_native_title.h"
#include "internal/platform_internal.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *s, int32_t (*st)(void *), int32_t (*su)(void *),
    int32_t (*ca)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)s; (void)st; (void)su; (void)ca; (void)va; if (out) *out = 0x24u; return 0;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *s, int32_t (*st)(void *), int32_t (*su)(void *),
    int32_t (*cp)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t), uint64_t va, uint64_t b, uint32_t a) {
    (void)s; (void)st; (void)su; (void)cp; (void)va; (void)b; (void)a; return 0;
}

/* --- native_rtos.c test fixtures --- */
static FxRtos *g_rtos_ptr = NULL;
static FxPtp g_rtos_ptp;
static FxRtos *rtos_get_state(void) { return g_rtos_ptr; }
static FxPtp *rtos_get_ptp(void) { return &g_rtos_ptp; }
static int g_rtos_live = 0, g_rtos_inv_calls = 0, g_rtos_high_ptr = 0, g_rtos_create_calls = 0;
static int32_t g_rtos_next_tid = 1;
static int32_t rtos_create(const FxRtosNativeTask *t) { (void)t; ++g_rtos_create_calls; return g_rtos_next_tid; }
static int32_t rtos_resume(int32_t tid) { (void)tid; return 0; }
static int32_t rtos_delay(uint32_t ms) { (void)ms; return 0; }
static void rtos_cmd(const char *c, char *p) { (void)c; (void)p; }
static int32_t rtos_fmt(char *dst, uint64_t cap, const char *fmt, const void *ap) {
    (void)ap;
    return (int32_t)snprintf(dst, (size_t)cap, "%s", fmt ? fmt : "");
}
static void *rtos_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_rtos_high_ptr) return (void *)(UINTPTR_MAX - 16u);
    ++g_rtos_live;
    void *p = NULL;
    assert(posix_memalign(&p, 4096u, ((size_t)bytes + 4095u) & ~(size_t)4095u) == 0);
    memset(p, 0, bytes);
    return p;
}
static void rtos_release(void *p) {
    if (p == (void *)(UINTPTR_MAX - 16u)) { ++g_rtos_live; return; }
    if (p) { --g_rtos_live; free(p); }
}
static int32_t rtos_mmu_attr(uint64_t a, uint32_t *out) { (void)a; *out = 0x100u; return 0; }
static int32_t rtos_mmu_prot(uint64_t a, uint64_t s, uint32_t attr) { (void)a; (void)s; (void)attr; return 0; }
static void rtos_mmu_inv(void) { ++g_rtos_inv_calls; }

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = rtos_get_state,
    .ptp = rtos_get_ptp,
    .command = rtos_cmd,
    .format = rtos_fmt,
    .create = rtos_create,
    .resume = rtos_resume,
    .delay = rtos_delay,
    .allocate = rtos_alloc,
    .release = rtos_release,
    .mmu_attributes = rtos_mmu_attr,
    .mmu_protect = rtos_mmu_prot,
    .mmu_invalidate = rtos_mmu_inv,
};

static void test_rtos_survivors(void) {

    /* L153: state() == NULL -> fx_rtos_quiesced() MUST return 1! */
    g_rtos_ptr = NULL;
    assert(fx_rtos_quiesced() == 1);

    static FxRtos s;
    memset(&s, 0, sizeof(s));
    g_rtos_ptr = &s;
    atomic_store(&g_rtos_ptp.enabled, 1u);

    /* L162 & L182: vprintf with task == 0 MUST return 0; with task == 1 and valid stack SP MUST return 1! */
    uintptr_t sp_in = (uintptr_t)s.stack + 128u;
    atomic_store(&s.phase, FX_RTOS_RUNNING);
    __atomic_store_n(&s.task, 0, __ATOMIC_RELEASE);
    assert(fx_rtos_vprintf("hello", NULL, sp_in) == 0u); /* kills 162 <= 0 -> < 0! */
    __atomic_store_n(&s.task, 1, __ATOMIC_RELEASE);
    assert(fx_rtos_vprintf("hello", NULL, sp_in) == 1u); /* kills 182 return 1 -> 0! */

    /* L23: worker_step when closed==0 and ptp->enabled==0 MUST revoke as rejected! */
    atomic_store(&s.closed, 0u);
    atomic_store(&g_rtos_ptp.enabled, 0u);
    atomic_store(&s.phase, FX_RTOS_QUEUED);
    fx_rtos_worker_step(&s);
    assert(atomic_load(&s.phase) == FX_RTOS_REVOKED && atomic_load(&s.rejected) == 1u); /* kills 23 || -> &&! */
    atomic_store(&g_rtos_ptp.enabled, 1u);

    /* L342 (AM379): op=5u (submit command) calls ensure_worker_task; create() returning tid == 0 MUST fail FX_PTP_UNSUPPORTED! */
    memset(&s, 0, sizeof(s));
    g_rtos_next_tid = 0;
    g_rtos_create_calls = 0;
    uint8_t cmd_in[64] = {0}, out[512] = {0};
    uint32_t out_n = 0u;
    fx_ptp_put32(cmd_in, 5u);        /* op=5u submit command! */
    fx_ptp_put32(cmd_in + 4u, 0u);   /* kind=0 command string */
    fx_ptp_put32(cmd_in + 8u, 100u); /* timeout */
    memcpy(cmd_in + 12u, "help", 4u);
    assert(fx_rtos_request(cmd_in, 16u, out, &out_n) == FX_PTP_UNSUPPORTED); /* kills AM379 L342 <= 0 -> < 0! */
    assert(g_rtos_create_calls == 1);
    g_rtos_next_tid = 1;

    /* L389: op == 8u cancels active job -> FX_PTP_OK! */
    s.job = 7u;
    atomic_store(&s.phase, FX_RTOS_QUEUED);
    uint8_t op8[8];
    fx_ptp_put32(op8, 8u); fx_ptp_put32(op8 + 4u, 7u);
    assert(fx_rtos_request(op8, 8u, out, &out_n) == FX_PTP_OK); /* kills 389 8u -> 7u! */
    assert(atomic_load(&s.phase) == FX_RTOS_REVOKED);

    /* Recover back to IDLE */
    uint8_t op10[4];
    fx_ptp_put32(op10, FX_RTOS_OP_RECOVER);
    assert(fx_rtos_request(op10, 4u, out, &out_n) == FX_PTP_OK);

    /* L244: BIN_ALLOC high pointer (> UINTPTR_MAX - 4095) MUST call release(raw) and return FX_PTP_UNSUPPORTED! */
    g_rtos_live = 0; g_rtos_high_ptr = 1;
    uint8_t ba[12];
    fx_ptp_put32(ba, 9u); fx_ptp_put32(ba + 4u, FX_RTOS_BIN_ALLOC); fx_ptp_put32(ba + 8u, 4096u);
    assert(fx_rtos_request(ba, 12u, out, &out_n) == FX_PTP_UNSUPPORTED);
    assert(g_rtos_live == 1); /* proves release(raw) was called on high pointer! (kills 244) */
    g_rtos_high_ptr = 0; g_rtos_live = 0;

    /* L232: BIN_ALLOC while s.phase carries RTOS_TAG_BIN? Actually phase loaded at 358 is passed to bin_request;
     * real BIN_ALLOC + BIN_PREPARE + BIN_FREE kills L325 (SKIP:mmu_invalidate) and L327 (SKIP:release)! */
    assert(fx_rtos_request(ba, 12u, out, &out_n) == FX_PTP_OK);
    uint32_t bslot = fx_ptp_get32(out);
    assert(g_rtos_live == 1);
    uint8_t bp[20];
    fx_ptp_put32(bp, 9u); fx_ptp_put32(bp + 4u, FX_RTOS_BIN_PREPARE);
    fx_ptp_put32(bp + 8u, bslot); fx_ptp_put32(bp + 12u, 0u); fx_ptp_put32(bp + 16u, 0u);
    assert(fx_rtos_request(bp, 20u, out, &out_n) == FX_PTP_OK);
    int inv_before_free = g_rtos_inv_calls;
    uint8_t bf[12];
    fx_ptp_put32(bf, 9u); fx_ptp_put32(bf + 4u, FX_RTOS_BIN_FREE); fx_ptp_put32(bf + 8u, bslot);
    assert(fx_rtos_request(bf, 12u, out, &out_n) == FX_PTP_OK);
    assert(g_rtos_inv_calls == inv_before_free + 1); /* kills 325 SKIP:mmu_invalidate! */
    assert(g_rtos_live == 0);                        /* kills 327 SKIP:release! */

    /* AM376 (L215 vprintf phase != RUNNING/EXPIRED/REVOKED -> return 0 vs 1), AM382 (L273 BIN_ALLOC bytes!=4), AM384 (L204 quiesced == -> !=)! */
    __atomic_store_n(&s.task, 1, __ATOMIC_RELEASE);
    atomic_store(&s.phase, FX_RTOS_IDLE);
    assert(fx_rtos_vprintf("x", NULL, (uintptr_t)&s.stack[1024]) == 0u); /* kills AM376! */
    uint8_t ba_bad[8];
    fx_ptp_put32(ba_bad, 9u); fx_ptp_put32(ba_bad + 4u, FX_RTOS_BIN_ALLOC);
    assert(fx_rtos_request(ba_bad, 8u, out, &out_n) == FX_PTP_ARGUMENT); /* kills AM382! */
    atomic_store(&s.closed, 0u);
    atomic_store(&s.phase, FX_RTOS_QUEUED);
    assert(fx_rtos_quiesced() == 0); /* kills AM384! */
    atomic_store(&s.phase, FX_RTOS_IDLE);
}

/* --- observation.c test fixtures --- */
static uint64_t g_obs_now = 1000u;
static uint64_t obs_clk(void *c) { (void)c; return g_obs_now; }
static int obs_rd(void *c, uint64_t a, uint32_t n, uint8_t *dst, uint64_t *par) {
    (void)c; (void)a; memset(dst, 0x77, n); *par = 0x50000000ULL; return 1;
}
static int g_obs_verify_rc = 1;
static int obs_ver(const uint8_t *const *p, uint32_t n) { (void)p; (void)n; return g_obs_verify_rc; }

static void test_observation_survivors(void) {
    static FxObservation obs;
    fx_observation_init(&obs);
    FxObservationSegment seg = {0x50001000ULL, 16u, 0u};
    FxObservationIO io;
    memset(&io, 0, sizeof(io));
    io.clock = obs_clk;
    io.read = obs_rd;
    io.verify = obs_ver;
    io.frequency = 1000u;
    io.boot = 11u;
    io.activation = 22u;
    io.connection = 1u;
    io.io_flags = FX_OBS_IO_PARAMETERIZED;
    io.segments = &seg;
    io.segment_count = 1u;

    /* L8: io_flags HAS PARAMETERIZED, segments == NULL -> MUST return seg_count == 0 cleanly without NULL deref! */
    FxObservationIO io_null_seg = io;
    io_null_seg.segments = NULL;
    uint8_t req[64] = {0}, out[512] = {0};
    uint32_t n = sizeof(out);
    fx_ptp_put32(req, FX_OBS_DESCRIBE);
    assert(fx_observation_request(&obs, &io_null_seg, req, 4u, out, &n) == FX_PTP_OK);
    assert(fx_ptp_get32(out + 28u) == 10u && fx_ptp_get32(out + 40u) == FX_OBS_TEMPLATE_CUSTOM && fx_ptp_get32(out + 44u) == 0u); /* kills 8 || -> &&! */

    /* L105, L136, L137, L165: lock handling & quiesced */
    fx_observation_step(&obs, &io, 1); /* IDLE -> early return MUST unlock (kills 105 SKIP:unlock)! */
    assert(atomic_load(&obs.lock) == 0u);
    assert(fx_observation_quiesced(&obs) == 1);
    assert(atomic_load(&obs.lock) == 0u); /* kills 137 SKIP:unlock! */
    atomic_store(&obs.lock, 1u);
    assert(fx_observation_quiesced(&obs) == 0); /* kills 136 RET 0->1! */
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, req, 4u, out, &n) == FX_PTP_BUSY); /* kills 165 FX_PTP_BUSY->FX_OK! */
    atomic_store(&obs.lock, 0u);

    /* L43: capture_id SHA-256 vector matches FXOBS-ID1 || nonce || boot || activation || (jobs+1) || build! */
    uint8_t arm[44] = {0};
    fx_ptp_put32(arm, FX_OBS_SNAPSHOT);
    for (uint32_t i = 0u; i < 16u; ++i) arm[4u + i] = (uint8_t)(i + 1u);
    fx_ptp_put32(arm + 20u, 1u);    /* template */
    fx_ptp_put32(arm + 24u, 100u);  /* period */
    fx_ptp_put32(arm + 28u, 1000u); /* duration */
    fx_ptp_put32(arm + 32u, 1u);    /* maximum */
    fx_ptp_put32(arm + 36u, 0u);    /* flags */
    n = sizeof(out);
    g_obs_verify_rc = 1;
    assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    uint8_t scope[24], exp_dig[32];
    fx_ptp_put64(scope, io.boot);
    fx_ptp_put64(scope + 8u, io.activation);
    fx_ptp_put64(scope + 16u, 1ULL); /* s->jobs was 0 -> 0 + 1 == 1 (NOT +2!) */
    FxSha256 sh;
    fx_sha256_init(&sh);
    fx_sha256_update(&sh, "FXOBS-ID1", 9u);
    fx_sha256_update(&sh, arm + 4u, 16u);
    fx_sha256_update(&sh, scope, 24u);
    fx_sha256_update(&sh, io.build, 32u);
    fx_sha256_final(&sh, exp_dig);
    uint64_t exp_id = fx_ptp_get64(exp_dig);
    if (!exp_id) exp_id = 1u;
    assert(fx_ptp_get64(out + 16u) == exp_id); /* kills 43 +1u -> +2u! */

    /* L99: read succeeds (errors == 0) while verify fails (verified == 0) -> MUST transition to FX_OBS_FAULT! */
    fx_observation_init(&obs);
    g_obs_verify_rc = 0;
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    fx_observation_step(&obs, &io, 1);
    assert(obs.phase == FX_OBS_FAULT); /* kills 99 || -> &&! */

    /* AM469 (L82 abort_arm SKIP:unlock), AM472 (L247 period < 100u -> < 99u),
     * AM473 (L199 custom_segments_equal return 1 -> 0), AM475 (L157 rec_bytes > avail -> >=),
     * AM480 (L151 now < s->next SKIP:unlock)! */
    g_obs_verify_rc = 1;
    fx_observation_init(&obs);
    fx_ptp_put32(arm + 24u, 99u);
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_ARGUMENT); /* kills AM472! */
    fx_ptp_put32(arm + 24u, 100u);
    /* Arm then abort_arm -> MUST unlock (kills AM469)! */
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    fx_observation_abort_arm(&obs);
    assert(atomic_load(&obs.lock) == 0u && fx_observation_quiesced(&obs) == 1); /* kills AM469! */
    /* Arm Template 2 CUSTOM + idempotent re-arm -> MUST return FX_PTP_OK (kills AM473)! */
    uint8_t arm2[60] = {0};
    fx_ptp_put32(arm2, FX_OBS_ARM);
    for (uint32_t i = 0u; i < 16u; ++i) arm2[4u + i] = (uint8_t)(0x40u + i);
    fx_ptp_put32(arm2 + 20u, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(arm2 + 24u, 100u);
    fx_ptp_put32(arm2 + 28u, 5000u);
    fx_ptp_put32(arm2 + 32u, 4u);
    fx_ptp_put32(arm2 + 36u, 0u);
    fx_ptp_put32(arm2 + 40u, 1u); /* extra = 1 custom segment */
    fx_ptp_put64(arm2 + 44u, 0x50001000ULL);
    fx_ptp_put32(arm2 + 52u, 16u);
    fx_ptp_put32(arm2 + 56u, 0u);
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, arm2, 60u, out, &n) == FX_PTP_OK);
    n = sizeof(out);
    assert(fx_observation_request(&obs, &io, arm2, 60u, out, &n) == FX_PTP_OK); /* kills AM473! */
    /* Step with now < s->next -> MUST unlock (kills AM480)! */
    obs.next = g_obs_now + 500u;
    fx_observation_step(&obs, &io, 1);
    assert(atomic_load(&obs.lock) == 0u && obs.records == 0u); /* kills AM480! */
    /* Exact fit rec_bytes == FX_OBS_BYTES - obs.used (128+48+16 = 192) -> MUST sample (kills AM475)! */
    obs.next = g_obs_now;
    obs.used = FX_OBS_BYTES - 192u;
    fx_observation_step(&obs, &io, 1);
    assert(obs.records == 1u && obs.used == FX_OBS_BYTES); /* kills AM475! */
}

/* --- services.c test fixtures --- */
static int g_svc_live = 0;
static void *svc_alloc(void *c, uint32_t b) { (void)c; ++g_svc_live; return calloc(1u, b ? b : 1u); }
static void svc_free(void *c, void *p) { (void)c; if (p) { --g_svc_live; free(p); } }
static uint8_t g_svc_pkg[256];
static uint32_t g_svc_pkg_len = 0u, g_svc_short_hdr = 0u, g_svc_read_calls = 0u;
static FxResult svc_io_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *got) {
    (void)c; (void)name;
    ++g_svc_read_calls;
    if (g_svc_short_hdr && cap <= FX_MODULE_HEADER_MAX) {
        memcpy(dst, g_svc_pkg, FX_MODULE_HEADER);
        *got = FX_MODULE_HEADER;
        return FX_OK;
    }
    uint32_t n = g_svc_pkg_len < cap ? g_svc_pkg_len : cap;
    memcpy(dst, g_svc_pkg, n);
    *got = n;
    return FX_OK;
}
static int g_disc_idx = 0;
static const char *const g_disc_names[5] = {"alpha.wlm", "beta.wlm", "gamma.wlm", "delta.wlm", "eps.wlm"};
static FxResult svc_dir_open(void *c) { (void)c; g_disc_idx = 0; return FX_OK; }
static FxResult svc_dir_next(void *c, FxModuleDirectoryEntry *e) {
    (void)c;
    if (g_disc_idx >= 5) return FX_EMPTY;
    memset(e, 0, sizeof(*e));
    strcpy(e->name, g_disc_names[g_disc_idx++]);
    e->bytes = g_svc_pkg_len;
    return FX_OK;
}
static FxResult svc_dir_close(void *c) { (void)c; return FX_OK; }

static void test_services_survivors(void) {
    /* L10, L12, L14: fx_service_name boundaries */
    assert(fx_service_name(NULL, 16u, 1) == 0);
    assert(fx_service_name("", 16u, 1) == 0);
    char full4[4] = {'a', 'b', 'c', 'd'};
    assert(fx_service_name(full4, 4u, 0) == 0); /* kills 12 i < n -> i <= n via ASan & i == n rejection! */
    char under[8] = "a_b";
    assert(fx_service_name(under, 8u, 0) == 1); /* kills 14 c == '_' -> c != '_'! */

    uint8_t fw[32];
    memset(fw, 0x55, 32u);
    memset(g_svc_pkg, 0, sizeof(g_svc_pkg));
    uint32_t v2 = 2u, h128 = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64, tot = 176u, img = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_SERVICES;
    memcpy(g_svc_pkg, "FENESTRA", 8u);
    memcpy(g_svc_pkg + 8u, &v2, 4u);
    memcpy(g_svc_pkg + 12u, &h128, 4u);
    memcpy(g_svc_pkg + 16u, &abi, 4u);
    memcpy(g_svc_pkg + 20u, &isa, 4u);
    memcpy(g_svc_pkg + 24u, fw, 32u);
    memcpy(g_svc_pkg + 88u, &tot, 4u);
    memcpy(g_svc_pkg + 92u, &img, 4u);
    memcpy(g_svc_pkg + 100u, &segs, 4u);
    memcpy(g_svc_pkg + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, 160u, 16u, 16u, FX_READ | FX_EXECUTE, 16u};
    memcpy(g_svc_pkg + 128u, s0, 24u);
    uint8_t bsha[32];
    fx_sha256(g_svc_pkg + 128u, tot - 128u, bsha);
    memcpy(g_svc_pkg + 56u, bsha, 32u);
    g_svc_pkg_len = tot;

    FxModuleDirectory io = {NULL, svc_dir_open, svc_dir_next, svc_dir_close, svc_io_read};
    FxIndexMemory mem = {NULL, svc_alloc, svc_free};
    FxModule mod;
    uint8_t dig[32];

    /* L33, L34 (AM422), L47, L61, L64: inspect with NULL scratch (temporary allocation!) */
    assert(fx_module_directory_inspect(&io, "BADNAME", tot, fw, FX_SDK_CAPS, mem, NULL, 0u, &mod, dig) == FX_ARGUMENT); /* L33 */
    g_svc_read_calls = 0u;
    assert(fx_module_directory_inspect(&io, "ok.wlm", FX_MODULE_HEADER, fw, FX_SDK_CAPS, mem, NULL, 0u, &mod, dig) == FX_BOUNDS);
    assert(g_svc_read_calls == 0u); /* kills AM422 L34 size <= FX_MODULE_HEADER -> < ! */
    assert(fx_module_directory_inspect(&io, "ok.wlm", tot, fw, FX_SDK_CAPS, mem, NULL, 0u, &mod, dig) == FX_OK); /* L47, L61, L64 */
    assert(g_svc_live == 0); /* kills 64 SKIP:release! */

    /* Corrupt body digest -> MUST return FX_INTEGRITY (kills L61 r==FX_OK -> r!=FX_OK)! */
    g_svc_pkg[160] ^= 0xffu;
    assert(fx_module_directory_inspect(&io, "ok.wlm", tot, fw, FX_SDK_CAPS, mem, NULL, 0u, &mod, dig) == FX_INTEGRITY);
    g_svc_pkg[160] ^= 0xffu;

    /* L73, L80, L108, L111, L159: preflight discovery + LOADORD.TXT heapsort & ".wlm" / 31-char / 32-char tokens! */
    FxModuleInventory inv;
    memset(&inv, 0, sizeof(inv));
    uint8_t disc_scr[512];
    g_svc_short_hdr = 1u; /* read returns exact hbytes == FX_MODULE_HEADER (128u) -> MUST succeed (kills L80 < -> <=)! */
    assert(fx_modules_discover_accounted_ex(&io, fw, FX_SDK_CAPS, disc_scr, sizeof(disc_scr), &inv, mem,
                                            (FxAllocationObserver){0}, (FxAllocationObserver){0},
                                            FX_DISCOVER_PREFLIGHT) == FX_OK);
    g_svc_short_hdr = 0u;
    assert(inv.count == 5u);

    /* LOADORD.TXT containing:
     * - ".wlm\n" (4 chars)
     * - 32-byte token "beta\0aaaaaaaaaaaaaaaaaaaaaaaaaaa\n" (len == 32 == FX_MODULE_ID_BYTES -> MUST skip at AM432 L111 >= -> >!)
     * - 5 modules in custom order so sift_down_ranked exercises child+1 (kills L159 +1u -> +2u!) */
    static const uint8_t loadord[] =
        ".wlm\n"
        "beta\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\n"
        "eps.wlm\n"
        "delta.wlm\n"
        "gamma.wlm\n"
        "beta\n"
        "alpha.wlm\n";
    fx_modules_apply_load_order(&inv, loadord, (uint32_t)(sizeof(loadord) - 1u));
    assert(strcmp(inv.entries[0].id, "eps") == 0);
    assert(strcmp(inv.entries[1].id, "delta") == 0);
    assert(strcmp(inv.entries[2].id, "gamma") == 0);
    assert(strcmp(inv.entries[3].id, "beta") == 0);
    assert(strcmp(inv.entries[4].id, "alpha") == 0);
    fx_modules_destroy(&inv);
    assert(g_svc_live == 0);
}

/* --- stream.c survivors --- */
static void test_stream_survivors(void) {
    uint32_t bytes = 0u, stride = 0u;
    /* L5: invalid layout -> FX_ARGUMENT */
    assert(fx_stream_layout(0u, 64u, &bytes, &stride) == FX_ARGUMENT);
    assert(fx_stream_layout(3u, 64u, &bytes, &stride) == FX_ARGUMENT);
    /* L9: exact slots == (UINT32_MAX - FX_STREAM_HEADER) / step (slots=1, step=0x80000000 -> payload=0x80000000-64) -> FX_OK! */
    assert(fx_stream_layout(1u, 0x80000000u - 64u, &bytes, &stride) == FX_OK);

    _Alignas(64) uint8_t buf[2048];
    assert(fx_stream_init(buf, sizeof(buf), 2u, 64u, 77u) == FX_OK);
    FxStream *s = (FxStream *)buf;

    /* L31, L32, L38: valid stream & corrupt abi */
    assert(fx_stream_set_clock(s, FX_CLOCK_MONOTONIC_NS, 1000u) == FX_OK);
    s->abi = 99u;
    assert(fx_stream_set_clock(s, FX_CLOCK_MONOTONIC_NS, 1000u) == FX_ARGUMENT); /* kills L31, L38 */
    s->abi = FX_STREAM_ABI;
    s->slots = 3u;
    assert(fx_stream_set_clock(s, FX_CLOCK_MONOTONIC_NS, 1000u) == FX_ARGUMENT); /* kills L32 */
    s->slots = 2u;

    /* L96 x2, L100, L110, L125, L131, L138, L169, L183, L191 */
    FxStreamSpan sp, cs;
    assert(fx_stream_produce(s, &sp) == FX_OK); /* w==0 == r==0 -> kills 96 w < r -> w <= r AND 100 == -> !=! */
    memset(sp.data, 0xAB, 16u);

    /* L125 & L131: commit with wrong position -> FX_STALE! */
    FxStreamSpan bad_sp = sp;
    bad_sp.position = 99u;
    assert(fx_stream_commit(s, &bad_sp, 16u, 0u, 123u) == FX_STALE);

    /* Real commit -> written becomes 1 (kills 138 +1u -> +2u) and frame payload at f+1 matches 0xAB (kills 110, 183, 191)! */
    assert(fx_stream_commit(s, &sp, 16u, 3u, 123u) == FX_OK);
    assert(atomic_load(&s->written) == 1u);

    assert(fx_stream_consume(s, &cs) == FX_OK);
    assert(cs.bytes == 16u && ((const uint8_t *)cs.data)[0] == 0xABu);
    assert(fx_stream_release(s, &cs) == FX_OK);
    /* Now w == 1 == r == 1 -> consume MUST return FX_EMPTY (NOT FX_INTEGRITY! kills 169 w < r -> w <= r)! */
    assert(fx_stream_consume(s, &cs) == FX_EMPTY);

    /* L96 LOG || -> &&: corrupt written = r + slots + 1 (w >= r, w - r > slots) -> produce MUST return FX_INTEGRITY! */
    atomic_store(&s->written, 10u);
    assert(fx_stream_produce(s, &sp) == FX_INTEGRITY);
}

/* --- tasks.c survivors --- */
static int g_tsk_live = 0;
static void *tsk_alloc(void *c, uint32_t b) { (void)c; ++g_tsk_live; return calloc(1u, b ? b : 1u); }
static void tsk_free(void *c, void *p) { (void)c; if (p) { --g_tsk_live; free(p); } }
static uint64_t tsk_target_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                              uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h;
    return a + 10u;
}
static FxResult tsk_io_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *out) {
    (void)ctx;
    uint64_t (*fn)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t) =
        (void *)(uintptr_t)b->address;
    *out = fn(args[0], args[1], args[2], args[3], args[4], args[5], args[6], args[7]);
    return FX_OK;
}

static void test_tasks_survivors(void) {
    FxTaskDomain d;
    memset(&d, 0, sizeof(d));

    /* L41 (!name || !name[0]), L37 (32-byte non-NUL context name under ASan), L56 (legacy_task==0 must not clobber contexts[0].task),
     * L61, L122 (re-register same name with different task -> FX_STATE), L128 (8 contexts max -> 9th returns FX_BUDGET),
     * L133 (len+1u vs len+2u under ASan on exact 31-char stack buffer!), L136 (context_count +1u vs +2u)! */
    assert(fx_tasks_register_context(&d, NULL, 0x100u) == FX_ARGUMENT);
    assert(fx_tasks_register_context(&d, "", 0x100u) == FX_ARGUMENT);
    char unterm32[32];
    memset(unterm32, 'a', 32u);
    assert(fx_tasks_register_context(&d, unterm32, 0x100u) == FX_ARGUMENT);

    /* Bind slot 0 ("original.ui") to 0x111u via register_context while d.task == 0 -> contexts[0].task MUST stay 0x111u (kills 56 &&->||)! */
    assert(fx_tasks_register_context(&d, "original.ui", 0x111u) == FX_OK);
    assert(d.context_count == 1u);
    assert(fx_tasks_register_context(&d, "original.ui", 0x222u) == FX_STATE); /* kills 122! */

    /* Exact 2-char stack array {'b', '\0'} under ASan + AM457 (L56 && -> ||):
     * set d.task == 0x777u while contexts[0].task == 0x111u; ensure_default_context MUST NOT overwrite contexts[0].task! */
    atomic_store(&d.task, (uintptr_t)0x777u);
    char short_ctx[2] = {'b', '\0'};
    assert(fx_tasks_register_context(&d, short_ctx, 0x200u) == FX_OK);
    assert(d.context_count == 2u); /* kills 136 +1u -> +2u! */
    assert(atomic_load(&d.contexts[0].task) == 0x111u); /* kills AM457 L56 && -> ||! */
    atomic_store(&d.task, 0u);

    /* Fill remaining 6 contexts (slots 2..7) -> 8 total; 9th MUST return FX_BUDGET (kills 128 >= -> > & 37/61)! */
    for (uint32_t i = 2u; i < FX_TASK_MAX_CONTEXTS; ++i) {
        char nm[16];
        snprintf(nm, sizeof(nm), "ctx.%u", i);
        assert(fx_tasks_register_context(&d, nm, 0x300u + i) == FX_OK);
    }
    assert(d.context_count == FX_TASK_MAX_CONTEXTS);
    assert(fx_tasks_register_context(&d, "ctx.overflow", 0x999u) == FX_BUDGET);

    /* L75: budget exhaustion in reserve() -> FX_BUDGET (kills RET 0->1)! */
    FxNamedBinding fn_b;
    memset(&fn_b, 0, sizeof(fn_b));
    fn_b.name = "demo.fn";
    fn_b.kind = FX_BIND_FUNCTION; fn_b.abi = FX_CALL_U64_8; fn_b.version = 1u;
    fn_b.address = (uintptr_t)tsk_target_fn;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.bindings = &fn_b; plat.count = 1u; plat.io.call = tsk_io_call;

    FxPlatformOwner owner;
    memset(&owner, 0, sizeof(owner));
    assert(fx_platform_init(&owner, &plat, 5u, 1u, FX_SDK_CAPS) == FX_OK);
    uint32_t saved_req = atomic_load(&d.requested_bytes);
    atomic_store(&d.requested_bytes, FX_TASK_BUDGET - (uint32_t)sizeof(d));
    FxTaskSession *sess = NULL;
    assert(fx_tasks_attach(&d, &owner, 1u, tsk_alloc, tsk_free, NULL, &sess) == FX_BUDGET); /* kills 75! */
    atomic_store(&d.requested_bytes, saved_req);

    /* L184: owner.phase != RUNNING causes fx_platform_retain_context to return FX_STATE -> MUST leave(d) so d.lock == 0u! */
    atomic_store(&owner.phase, FX_OWNER_FAULT);
    assert(fx_tasks_attach(&d, &owner, 1u, tsk_alloc, tsk_free, NULL, &sess) == FX_STATE);
    assert(atomic_load(&d.lock) == 0u && g_tsk_live == 0); /* kills 184 SKIP:leave()! */
    atomic_store(&owner.phase, FX_OWNER_RUNNING);

    /* L96 (ctx_index == 0u vs != 0u sync_legacy_head) & L217 (completed +1u vs +2u)! */
    assert(fx_tasks_attach(&d, &owner, 1u, tsk_alloc, tsk_free, NULL, &sess) == FX_OK);
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "demo.fn");
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);
    uint64_t fn_tok = a.value[0];

    /* Post 1 job to slot 0 ("original.ui") and 1 job to slot 1 ("b"), then poll slot 1:
     * removing job on slot 1 MUST NOT overwrite d.head (which belongs to slot 0! kills 96 == -> !=)! */
    FxTaskPost post0;
    memset(&post0, 0, sizeof(post0));
    strcpy(post0.context, "original.ui");
    post0.binding = fn_tok; post0.call_bytes = 64u;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_TASK_POST; q.bytes = sizeof(post0);
    memcpy(q.data, &post0, sizeof(post0));
    assert(fx_tasks_resource(sess, FX_RESOURCE_CALL, &owner, 1u, &q, &a) == FX_OK);
    assert(atomic_load(&d.head) != 0u);

    FxTaskPost post1 = post0;
    memset(post1.context, 0, sizeof(post1.context));
    strcpy(post1.context, "b");
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_TASK_POST; q.bytes = sizeof(post1);
    memcpy(q.data, &post1, sizeof(post1));
    assert(fx_tasks_resource(sess, FX_RESOURCE_CALL, &owner, 1u, &q, &a) == FX_OK);

    assert(fx_tasks_poll_context(&d, "b", 0x200u) == FX_OK);
    assert(atomic_load(&d.completed) == 1u); /* kills 217 +1u -> +2u! */
    assert(atomic_load(&d.head) != 0u);      /* slot 0 job still at d.head! (kills 96 == -> !=) */
    assert(fx_tasks_poll(&d, 0x111u) == FX_OK);
    assert(atomic_load(&d.completed) == 2u && atomic_load(&d.head) == 0u);

    /* AM455 (L61 i < d->context_count -> i <= d->context_count):
     * temporarily clamp d.context_count = 2u while contexts[2] is registered ("ctx.2"); post to "ctx.2" MUST return FX_ARGUMENT! */
    {
        uint32_t saved_cc = d.context_count;
        d.context_count = 2u;
        FxTaskPost post_oob = post0;
        memset(post_oob.context, 0, sizeof(post_oob.context));
        strcpy(post_oob.context, "ctx.2");
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_TASK_POST; q.bytes = sizeof(post_oob);
        memcpy(q.data, &post_oob, sizeof(post_oob));
        assert(fx_tasks_resource(sess, FX_RESOURCE_CALL, &owner, 1u, &q, &a) == FX_ARGUMENT); /* kills AM455! */
        d.context_count = saved_cc;
    }

    /* Free retained task session & owner group for LSan */
    for (FxProviderContext *pc = atomic_load(&owner.provider_contexts); pc; ) {
        FxProviderContext *nxt = pc->next;
        free(sess);
        free(pc->context);
        pc = nxt;
    }
    owner.provider_contexts = NULL;
    fx_platform_destroy(&owner);
}

int main(void) {
    test_rtos_survivors();
    test_observation_survivors();
    test_services_survivors();
    test_stream_survivors();
    test_tasks_survivors();
    return 0;
}
'''
            srcs = [
                ROOT / 'src' / 'native_rtos.c',
                ROOT / 'src' / 'observation.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'stream.c',
                ROOT / 'src' / 'tasks.c',
                ROOT / 'src' / 'ptp.c',
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'accounting.c',
                ROOT / 'src' / 'capacity.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
                ROOT / 'src' / 'slot_pool.c',
            ]
            _build_and_run(td, 'w4_04_main', srcs, c_src)

    def test_05_platform_and_ui_store_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t05_') as tmp:
            td = Path(tmp)
            c_hosted = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#ifdef __SANITIZE_ADDRESS__
extern size_t __sanitizer_get_current_allocated_bytes(void);
#else
#include <malloc.h>
#endif

#include "internal/platform_internal.h"
#include "internal/native_resources_internal.h"
#include "fenestra_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ui.h"
#include "fenestra_extensions.h"
#include "fenestra_port_services.h"
#include "fenestra_resident.h"
#include "fenestra_core_runtime.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }
uint32_t fx_native_module_loaded(const char *id) { (void)id; return 0u; }
void fx_extensions_pulse(FxPlatformOwner *o, uint64_t t) { (void)o; (void)t; }
FxResult fx_schedule_resource(uint32_t op, FxPlatformOwner *o, uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)op; (void)o; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_machine_resource(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t tok, uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)op; (void)b; (void)o; (void)tok; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_hook_resource(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t tok, uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)op; (void)b; (void)o; (void)tok; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
FxModuleBus *fx_core_module_bus(void) { return NULL; }
FxModuleBus *fx_native_module_bus(void) { return NULL; }
FxResult fx_module_bus_init(FxModuleBus *b, FxIndexMemory m) { (void)b; (void)m; return FX_CAPABILITY; }
FxResult fx_module_bus_memory(FxModuleBus *b, FxIndexMemory *m) { (void)b; (void)m; return FX_CAPABILITY; }
FxResult fx_module_bus_stop(FxModuleBus *b, FxPlatformOwner *o) { (void)b; (void)o; return FX_OK; }
FxResult fx_module_bus_call(FxModuleBus *b, FxPlatformOwner *o, const FxServiceRequest *q, FxServiceReply *a) {
    (void)b; (void)o; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t ms) { (void)w; (void)p; (void)ms; return FX_OK; }
void fx_worker_wait_signal(void *w) { (void)w; }
FxNativeMappingRegistry *fx_core_mappings(void) { static FxNativeMappingRegistry r; return &r; }
FxNativeMappingRegistry *fx_native_mappings(void) { return fx_core_mappings(); }

static int g_store_live = 0;
static void *store_alloc(void *ctx, uint32_t bytes) {
    (void)ctx; ++g_store_live; return calloc(1u, bytes ? bytes : 1u);
}
static void store_free(void *ctx, void *p) {
    (void)ctx; if (p) { --g_store_live; free(p); }
}

static size_t current_live_heap_bytes(void) {
#ifdef __SANITIZE_ADDRESS__
    return __sanitizer_get_current_allocated_bytes();
#else
    return mallinfo2().uordblks;
#endif
}

static void test_platform_hosted_survivors(void) {
    alarm(30);
    FxNamedBinding pdummy = {0};
    pdummy.name = "demo.plat"; pdummy.kind = FX_BIND_FUNCTION; pdummy.abi = FX_CALL_U64_8; pdummy.version = 1u; pdummy.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = &pdummy; plat.count = 1u;

    /* L41 x2 (AM386) & L54: verify fx_platform_destroy frees FxHostUiNode via exact live-heap accounting
     * (immune to ASan quarantine AND catches leaks hidden from LSan by the static fxi_host_ui_nodes list!). */
    size_t heap_before = current_live_heap_bytes();
    for (int w = 0; w < 8; ++w) {
        FxPlatformOwner cyc;
        memset(&cyc, 0, sizeof(cyc));
        assert(fx_platform_init(&cyc, &plat, (uint32_t)(200 + w), 1u, FX_SDK_CAPS) == FX_OK);
        fx_platform_destroy(&cyc);
    }
    size_t heap_after = current_live_heap_bytes();
    assert(heap_after == heap_before); /* kills AM386 L41 != -> == deterministically under ASan & non-ASan! */
    FxPlatformOwner o1, o2, o_null;
    memset(&o1, 0, sizeof(o1)); memset(&o2, 0, sizeof(o2)); memset(&o_null, 0, sizeof(o_null));
    assert(fx_platform_init(&o1, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_init(&o2, &plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    /* AM075/AM387 (platform.c:41 !ui || kind != 1u -> &&): set real FxHostUiNode's ui_alloc_kind = 2u;
     * original MUST NOT free o1.ui (kind != 1u), whereas mutant && finds o1.ui in fxi_host_ui_nodes and frees it! */
    {
        FxOwnerUi *saved_ui = o1.ui;
        assert(saved_ui != NULL && saved_ui->ui_alloc_kind == 1u);
        size_t live_with_o1 = current_live_heap_bytes();
        saved_ui->ui_alloc_kind = 2u;
        fx_platform_destroy(&o1);
        assert(current_live_heap_bytes() == live_with_o1); /* kills AM075/AM387 L41 || -> &&! */
        o1.ui = saved_ui;
        saved_ui->ui_alloc_kind = 1u;
    }
    FxOwnerUi dummy_ui;
    memset(&dummy_ui, 0, sizeof(dummy_ui));
    dummy_ui.ui_alloc_kind = 2u;
    o_null.ui = &dummy_ui;
    fx_platform_destroy(&o_null);
    fx_platform_destroy(&o1);     /* kills L41 != -> == & L54 SKIP:host_ui_unlock! */
    fx_platform_destroy(&o2);

    /* L145 & L148: fx_platform_module_range / transfer boundaries */
    memset(&o1, 0, sizeof(o1));
    assert(fx_platform_init(&o1, &plat, 3u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_module_range(NULL, 0u, 4u, 0u) == FX_ARGUMENT);
    assert(fx_platform_module_range(&o1, 0u, 0u, 0u) == FX_ARGUMENT);
    assert(fx_platform_module_range(&o1, 0u, 4u, 2u) == FX_ARGUMENT);

    _Alignas(4096) uint8_t img[4096];
    memset(img, 0x3Cu, sizeof(img));
    FxModule mod;
    memset(&mod, 0, sizeof(mod));
    mod.prepared = 1u;
    mod.bytes = 4096u;
    mod.entry_abi = FX_MODULE_ENTRY_SERVICES;
    mod.segment_count = 1u;
    mod.segments[0] = (FxSegment){0u, 0u, 4096u, 4096u, FX_READ | FX_WRITE, 16u};
    assert(fx_platform_bind_module(&o1, &mod, img, sizeof(img)) == FX_OK);
    /* Exact end-of-module transfer: address = base + 4080, bytes = 16 (bytes == module_bytes - (addr - base))! */
    uint8_t xfer[16] = {0};
    assert(fx_platform_module_transfer(&o1, (uintptr_t)img + 4080u, xfer, 16u, 0u) == FX_OK); /* kills L148 > -> >=! */
    assert(xfer[0] == 0x3Cu && xfer[15] == 0x3Cu);

    /* L187: fxi_platform_text rejects bare 0x80 byte (< 128u vs <= 128u)! */
    assert(fxi_platform_text("\x80", 4u, 0) == 0);
    assert(fxi_platform_text("ok", 4u, 0) == 1);

    /* L213: fxi_platform_equal on 64-byte strings differing at index 63 (64th byte)! */
    char s_a[64], s_b[64];
    memset(s_a, 'k', 63u); s_a[63] = '\0';
    memset(s_b, 'k', 63u); s_b[63] = 'z';
    assert(fxi_platform_equal(s_a, s_b) == 0); /* kills 213 i < 64u -> i < 63u! */
    s_b[63] = '\0';
    assert(fxi_platform_equal(s_a, s_b) == 1);
    fx_platform_destroy(&o1);
}

static void test_platform_ui_store_survivors(void) {
    FxNamedBinding udummy = {0};
    udummy.name = "demo.ui"; udummy.kind = FX_BIND_FUNCTION; udummy.abi = FX_CALL_U64_8; udummy.version = 1u; udummy.address = 0x1000u;
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = &udummy; plat.count = 1u;
    FxPlatformOwner o;
    memset(&o, 0, sizeof(o));
    assert(fx_platform_init(&o, &plat, 4u, 1u, FX_SDK_CAPS) == FX_OK);
    FxOwnerUi *oui = fxi_owner_ui(&o);
    assert(oui != NULL);
    oui->ui_control_memory = (FxIndexMemory){NULL, store_alloc, store_free};
    oui->ui_control_budget = FX_UI_CONTROL_BUDGET;

    FxServiceRequest q; FxServiceReply a;
    /* L354: Put root page at slot 0 (ui_root_index MUST be 1u, NOT 2u!) */
    FxUiControl root = {0};
    root.abi = FX_UI_CONTROL_ABI; root.bytes = sizeof(root);
    root.id = 100u; root.kind = FX_UI_PAGE; root.flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED;
    strcpy(root.label, "Root");
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(root); memcpy(q.data, &root, sizeof(root));
    assert(fx_platform_dispatch(&o, &q, &a) == FX_OK);
    assert(oui->ui_root_index == 1u); /* kills L354 +1u -> +2u! */

    /* L264: FX_UI_CHOICE with option_count==2, value==2 -> FX_ARGUMENT (kills || -> &&)! */
    FxUiControl bad_ch = {0};
    bad_ch.abi = FX_UI_CONTROL_ABI; bad_ch.bytes = sizeof(bad_ch);
    bad_ch.id = 101u; bad_ch.parent = 100u; bad_ch.kind = FX_UI_CHOICE; bad_ch.flags = FX_UI_VISIBLE;
    bad_ch.option_count = 2u; bad_ch.value = 2u;
    strcpy(bad_ch.label, "Ch"); strcpy(bad_ch.options[0], "A"); strcpy(bad_ch.options[1], "B");
    memcpy(q.data, &bad_ch, sizeof(bad_ch));
    assert(fx_platform_dispatch(&o, &q, &a) == FX_ARGUMENT);

    /* L280: FX_UI_CHOICE with invalid option text "\xff" -> FX_ARGUMENT! */
    bad_ch.value = 0u;
    strcpy(bad_ch.options[1], "\xff");
    memcpy(q.data, &bad_ch, sizeof(bad_ch));
    assert(fx_platform_dispatch(&o, &q, &a) == FX_ARGUMENT);

    /* L273: FX_UI_EDIT containing '~' (ASCII 126) MUST succeed FX_OK (kills == 127u -> == 126u)! */
    FxUiControl ed = {0};
    ed.abi = FX_UI_CONTROL_ABI; ed.bytes = sizeof(ed);
    ed.id = 101u; ed.parent = 100u; ed.kind = FX_UI_EDIT; ed.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    ed.value = 16u;
    strcpy(ed.label, "Ed"); strcpy(ed.text, "a~b");
    memcpy(q.data, &ed, sizeof(ed));
    assert(fx_platform_dispatch(&o, &q, &a) == FX_OK);

    /* Fill up to 16 inline controls (ids 100..115) while !ui_controls, then query missing id=999 -> kills L76 i<=control_count via ASan! */
    for (uint32_t id = 102u; id <= 115u; ++id) {
        FxUiControl ac = {0};
        ac.abi = FX_UI_CONTROL_ABI; ac.bytes = sizeof(ac);
        ac.id = id; ac.parent = 100u; ac.kind = FX_UI_ACTION; ac.flags = FX_UI_VISIBLE;
        snprintf(ac.label, sizeof(ac.label), "Act%u", id);
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(ac); memcpy(q.data, &ac, sizeof(ac));
        assert(fx_platform_dispatch(&o, &q, &a) == FX_OK);
    }
    assert(oui->control_count == FX_UI_CONTROLS && oui->ui_controls == NULL);
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_UI; q.arg[0] = FX_UI_GET; q.arg[1] = 999u;
    assert(fx_platform_dispatch(&o, &q, &a) == FX_EMPTY); /* kills L76 <= via ASan! */

    /* L98 & L192: Cap ui_control_budget so store + directory (4*8=32B) + buckets (64*4=256B) succeed,
     * and UiControlBlock fails budget! Rollback MUST free buckets, directory, and store (g_store_live == 0)! */
    /* Compute exact bytes for store + 4*sizeof(void*) + 64*sizeof(uint32_t) + 16B slack (< sizeof(UiControlBlock)) */
    /* sizeof(FxUiControlStore) is fx_ui_controls_metadata[8]; directory=32; buckets=256 */
    extern const uint32_t fx_ui_controls_metadata[15];
    uint32_t store_sz = fx_ui_controls_metadata[8];
    oui->ui_control_budget = store_sz + 32u + 256u + 16u;
    FxUiControl c17 = {0};
    c17.abi = FX_UI_CONTROL_ABI; c17.bytes = sizeof(c17);
    c17.id = 116u; c17.parent = 100u; c17.kind = FX_UI_ACTION; c17.flags = FX_UI_VISIBLE;
    strcpy(c17.label, "Act116");
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(c17); memcpy(q.data, &c17, sizeof(c17));
    assert(fx_platform_dispatch(&o, &q, &a) == FX_BUDGET); /* kills L98 || -> &&! */
    assert(g_store_live == 0 && oui->ui_controls == NULL); /* kills L192 != -> ==! */

    /* Now restore full budget, grow to 24 controls (kills AM401 L37, L80, L81, L137), verify GET on all 24,
     * then destroy owner and verify g_store_live == 0 (kills L562 & L566 SKIP:release)! */
    oui->ui_control_budget = FX_UI_CONTROL_BUDGET;
    uint32_t rev0_before = oui->control_revisions[0];
    for (uint32_t id = 116u; id < 124u; ++id) {
        c17.id = id;
        snprintf(c17.label, sizeof(c17.label), "Act%u", id);
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(c17); memcpy(q.data, &c17, sizeof(c17));
        assert(fx_platform_dispatch(&o, &q, &a) == FX_OK);
    }
    assert(oui->control_revisions[0] == rev0_before);
    assert((uintptr_t)fxi_ui_control_at(&o, FX_UI_CONTROLS) != (uintptr_t)&oui->controls[FX_UI_CONTROLS]); /* kills AM401 L37 < -> <=! */
    for (uint32_t id = 100u; id < 124u; ++id) {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.operation = FX_S_UI; q.arg[0] = FX_UI_GET; q.arg[1] = id;
        assert(fx_platform_dispatch(&o, &q, &a) == FX_OK);
        const FxUiControl *got = (const FxUiControl *)(const void *)a.data;
        assert(got->id == id);
    }
    fx_platform_destroy(&o);
    assert(g_store_live == 0); /* kills L562 & L566! */
}

/* Branch booster on native_res_mapping.c (multi-root MAP, PROTECT, QUERY, RECLAIM, rollback) & native_modules.c */
static _Alignas(4096) uint64_t g_m_r0[512], g_m_r1[512];
static FxNativeMmuContext g_m_ctx;
static int g_m_fail_root1 = 0;
static int32_t m_ctx_map(void *v, uint64_t va, uint64_t bytes, uint64_t pa, uint32_t attr, uint32_t f, int32_t asid) {
    (void)attr; (void)f; (void)asid;
    FxNativeMmuContext *c = v;
    if (g_m_fail_root1 && c->root == (uintptr_t)g_m_r1) return -12;
    uint64_t *tbl = (uint64_t *)c->root;
    for (uint64_t off = 0u; off < bytes; off += 4096u)
        tbl[((va + off) >> 12u) & 511u] = (pa + off) | 3u;
    c->allocated[0] |= 1u;
    return 0;
}
static int32_t m_ctx_unmap(void *v, uint64_t va, uint64_t bytes, uint32_t f, int32_t asid) {
    (void)f; (void)asid;
    FxNativeMmuContext *c = v;
    uint64_t *tbl = (uint64_t *)c->root;
    for (uint64_t off = 0u; off < bytes; off += 4096u)
        tbl[((va + off) >> 12u) & 511u] = 0u;
    return 0;
}
static int32_t m_ctx_prot(void *v, uint64_t va, uint64_t bytes, uint32_t attr, uint32_t f, int32_t asid) {
    (void)va; (void)bytes; (void)attr; (void)f; (void)asid;
    FxNativeMmuContext *c = v;
    if (g_m_fail_root1 && c->root == (uintptr_t)g_m_r1) return -12;
    return 0;
}
static int32_t m_ctx_trans(void *v, uint64_t va, uint64_t *pa, int32_t asid) {
    (void)asid;
    FxNativeMmuContext *c = v;
    uint64_t *tbl = (uint64_t *)c->root;
    uint64_t e = tbl[(va >> 12u) & 511u];
    if (!e) return -26;
    *pa = e & ~UINT64_C(4095);
    return 0;
}
static int32_t m_ctx_attr(void *v, uint64_t va, uint32_t *attr, int32_t asid) {
    (void)asid;
    FxNativeMmuContext *c = v;
    uint64_t *tbl = (uint64_t *)c->root;
    if (!tbl[(va >> 12u) & 511u]) return -26;
    *attr = 0x24u;
    return 0;
}
static void m_inv_all(void) {}
static void m_inv_one(uint64_t va, uint64_t b) { (void)va; (void)b; }
static int32_t m_legacy_trans(uint64_t va, uint64_t *pa) { (void)va; (void)pa; return -26; }
static void *g_m_ptrs[256];
static int g_m_ptr_n = 0;
static void *m_res_alloc(uint32_t b, uint32_t f) {
    (void)f;
    void *p = calloc(1u, b ? b : 1u);
    if (p && g_m_ptr_n < 256) g_m_ptrs[g_m_ptr_n++] = p;
    return p;
}
static void m_res_free(void *p) {
    for (int i = 0; i < g_m_ptr_n; ++i) {
        if (g_m_ptrs[i] == p) { g_m_ptrs[i] = NULL; break; }
    }
    free(p);
}

static void test_res_mapping_and_modules_branches(void) {
    g_m_ptr_n = 0;
    memset(g_m_r0, 0, sizeof(g_m_r0));
    memset(g_m_r1, 0, sizeof(g_m_r1));
    memset(&g_m_ctx, 0, sizeof(g_m_ctx));
    g_m_ctx.root = (uintptr_t)g_m_r0;
    g_m_ctx.private_roots = 1u;
    g_m_ctx.roots[0] = (uintptr_t)g_m_r0;
    g_m_ctx.roots[1] = (uintptr_t)g_m_r1;
    g_m_ctx.roots[2] = (uintptr_t)g_m_r1;
    g_m_ctx.pages = 16u;

    FxNamedBinding binds[11];
    memset(binds, 0, sizeof(binds));
    binds[0].name = "rtos.memory.allocate";
    binds[0].kind = FX_BIND_FUNCTION; binds[0].abi = FX_CALL_U64_8; binds[0].version = 1u; binds[0].address = (uintptr_t)m_res_alloc;
    binds[1].name = "rtos.memory.release";
    binds[1].kind = FX_BIND_FUNCTION; binds[1].abi = FX_CALL_U64_8; binds[1].version = 1u; binds[1].address = (uintptr_t)m_res_free;
    binds[2].name = "rtos.mmu.context";
    binds[2].kind = FX_BIND_TABLE; binds[2].abi = FX_CALL_BYTES; binds[2].version = 1u;
    binds[2].bytes = sizeof(g_m_ctx); binds[2].address = (uintptr_t)&g_m_ctx;
    binds[3].name = "rtos.mmu.context.map";
    binds[3].kind = FX_BIND_FUNCTION; binds[3].abi = FX_CALL_U64_8; binds[3].version = 1u; binds[3].address = (uintptr_t)m_ctx_map;
    binds[4].name = "rtos.mmu.context.unmap";
    binds[4].kind = FX_BIND_FUNCTION; binds[4].abi = FX_CALL_U64_8; binds[4].version = 1u; binds[4].address = (uintptr_t)m_ctx_unmap;
    binds[5].name = "rtos.mmu.context.protect";
    binds[5].kind = FX_BIND_FUNCTION; binds[5].abi = FX_CALL_U64_8; binds[5].version = 1u; binds[5].address = (uintptr_t)m_ctx_prot;
    binds[6].name = "rtos.mmu.context.translate";
    binds[6].kind = FX_BIND_FUNCTION; binds[6].abi = FX_CALL_U64_8; binds[6].version = 1u; binds[6].address = (uintptr_t)m_ctx_trans;
    binds[7].name = "rtos.mmu.context.attributes";
    binds[7].kind = FX_BIND_FUNCTION; binds[7].abi = FX_CALL_U64_8; binds[7].version = 1u; binds[7].address = (uintptr_t)m_ctx_attr;
    binds[8].name = "rtos.mmu.invalidate-all";
    binds[8].kind = FX_BIND_FUNCTION; binds[8].abi = FX_CALL_U64_8; binds[8].version = 1u; binds[8].address = (uintptr_t)m_inv_all;
    binds[9].name = "rtos.mmu.invalidate";
    binds[9].kind = FX_BIND_FUNCTION; binds[9].abi = FX_CALL_U64_8; binds[9].version = 1u; binds[9].address = (uintptr_t)m_inv_one;
    binds[10].name = "rtos.mmu.translate";
    binds[10].kind = FX_BIND_FUNCTION; binds[10].abi = FX_CALL_U64_8; binds[10].version = 1u; binds[10].address = (uintptr_t)m_legacy_trans;

    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.bindings = binds; plat.count = 11u;
    FxPlatformOwner o;
    memset(&o, 0, sizeof(o));
    assert(fx_platform_init(&o, &plat, 7u, 1u, FX_SDK_CAPS) == FX_OK);

    FxNamedBinding dev_m = {0};
    dev_m.name = "rtos.mappings";
    dev_m.kind = FX_BIND_DEVICE; dev_m.version = 1u;
    uint64_t mcookie = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &dev_m, &o, 1u, &mcookie, NULL, NULL) == FX_OK);

    /* MAP across FX_MAPPING_ROOT_ALL with root-1 failure -> rolls back root-0! */
    FxMappingRootRequest mrr = {0};
    mrr.root = FX_MAPPING_ROOT_ALL;
    mrr.mapping.address = 0x20000ULL; mrr.mapping.physical = 0x50020000ULL;
    mrr.mapping.bytes = 8192u; mrr.mapping.attributes = 0x24u;
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.arg[2] = FX_MAPPING_MAP_ROOT;
    q.bytes = sizeof(mrr); memcpy(q.data, &mrr, sizeof(mrr));
    g_m_fail_root1 = 1;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_IO);
    g_m_fail_root1 = 0;

    /* MAP across FX_MAPPING_ROOT_ALL succeeds -> TRANSLATE_ROOT -> PROTECT (fail root1 rollback, then succeed) -> RECLAIM! */
    mrr.mapping.address = 0x30000ULL; mrr.mapping.physical = 0x50030000ULL;
    mrr.mapping.bytes = 8192u; mrr.mapping.attributes = 0x24u;
    memcpy(q.data, &mrr, sizeof(mrr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_OK);
    uint64_t mhandle = a.value[0];

    FxMappingRootRequest trr = {0}; trr.root = 0u; trr.mapping.address = 0x30000ULL;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_MAPPING_TRANSLATE_ROOT; q.bytes = sizeof(trr); memcpy(q.data, &trr, sizeof(trr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_OK);

    FxMappingRequest preq = {0}; preq.handle = mhandle; preq.attributes = 0x28u;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_MAPPING_PROTECT; q.bytes = sizeof(preq); memcpy(q.data, &preq, sizeof(preq));
    g_m_fail_root1 = 0;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_OK);
    preq.attributes = 0x24u;
    memcpy(q.data, &preq, sizeof(preq));
    g_m_fail_root1 = 1;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_IO);
    g_m_fail_root1 = 0;
    /* After failed PROTECT, mapping is marked released (stale until reclaimed). */
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_STALE);

    FxMappingRequest rreq = {0}; rreq.handle = mhandle;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = FX_MAPPING_RECLAIM; q.bytes = sizeof(rreq); memcpy(q.data, &rreq, sizeof(rreq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &dev_m, &o, 1u, &mcookie, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &dev_m, &o, 1u, &mcookie, NULL, NULL) == FX_OK);

    o.provider_contexts = NULL;
    fx_platform_destroy(&o);
    for (int i = 0; i < g_m_ptr_n; ++i) free(g_m_ptrs[i]);
    g_m_ptr_n = 0;
}

int main(void) {
    test_platform_hosted_survivors();
    test_platform_ui_store_survivors();
    test_res_mapping_and_modules_branches();
    return 0;
}
'''
            srcs_5a = [
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_resources.c',
                ROOT / 'src' / 'native_res_mapping.c',
                ROOT / 'src' / 'native_res_files.c',
                ROOT / 'src' / 'native_res_events.c',
                ROOT / 'src' / 'native_mmu_engine.c',
                ROOT / 'src' / 'mmu_geometry.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'services.c',
                ROOT / 'src' / 'module.c',
                ROOT / 'src' / 'accounting.c',
                ROOT / 'src' / 'capacity.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'sha256.c',
                ROOT / 'src' / 'memory.c',
                ROOT / 'src' / 'slot_pool.c',
            ]
            _build_and_run(td, 'w4_05_hosted', srcs_5a, c_hosted)

            # Binary 5B: Freestanding configuration of src/platform.c (-DFX_FREESTANDING=1) -> kills platform.c:81!
            c_freestanding = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "internal/platform_internal.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ui.h"
#include "fenestra_extensions.h"
#include "fenestra_port_services.h"
#include "fenestra_resident.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }

static int g_bind_live = 0, g_svc_live = 0;
static void *b_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags; ++g_bind_live; return calloc(1u, bytes ? bytes : 1u);
}
static void b_free(void *p) { if (p) { --g_bind_live; free(p); } }
static void *s_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags; ++g_svc_live; return calloc(1u, bytes ? bytes : 1u);
}
static void s_free(void *p) { if (p) { --g_svc_live; free(p); } }

static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = sizeof(FxPortServicesV4),
    .callbacks = {.allocate = s_alloc, .release = s_free},
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

int main(void) {
    /* 1. Owner WITH rtos.memory.allocate/release bindings -> kind == 2u -> b_free MUST be called on destroy (kills L81 2u->1u)! */
    FxNamedBinding binds[2];
    memset(binds, 0, sizeof(binds));
    binds[0].name = "rtos.memory.allocate";
    binds[0].kind = FX_BIND_FUNCTION; binds[0].abi = FX_CALL_U64_8; binds[0].version = 1u; binds[0].address = (uintptr_t)b_alloc;
    binds[1].name = "rtos.memory.release";
    binds[1].kind = FX_BIND_FUNCTION; binds[1].abi = FX_CALL_U64_8; binds[1].version = 1u; binds[1].address = (uintptr_t)b_free;
    FxPlatform p_with = {0};
    p_with.abi = FX_PLATFORM_ABI;
    p_with.bindings = binds; p_with.count = 2u;

    FxPlatformOwner o2;
    memset(&o2, 0, sizeof(o2));
    assert(fx_platform_init(&o2, &p_with, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(o2.ui != NULL && o2.ui->ui_alloc_kind == 2u && g_bind_live == 1);
    fx_platform_destroy(&o2);
    assert(g_bind_live == 0); /* kills platform.c:81 kind == 2u -> kind == 1u! */

    /* 2. Owner WITHOUT allocator bindings -> falls back to fx_core_services() -> kind == 3u -> s_free called! */
    FxNamedBinding nb = {0};
    nb.name = "demo.noop"; nb.kind = FX_BIND_FUNCTION; nb.abi = FX_CALL_U64_8; nb.version = 1u; nb.address = 0x1000u;
    FxPlatform p_no = {0};
    p_no.abi = FX_PLATFORM_ABI; p_no.bindings = &nb; p_no.count = 1u;
    FxPlatformOwner o3;
    memset(&o3, 0, sizeof(o3));
    assert(fx_platform_init(&o3, &p_no, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(o3.ui != NULL && o3.ui->ui_alloc_kind == 3u && g_svc_live == 1);
    fx_platform_destroy(&o3);
    assert(g_svc_live == 0);
    return 0;
}
'''
            srcs_5b = [
                ROOT / 'src' / 'platform.c',
                ROOT / 'src' / 'platform_bindings.c',
                ROOT / 'src' / 'platform_ui_store.c',
                ROOT / 'src' / 'platform_ui_events.c',
                ROOT / 'src' / 'platform_ui_snapshot.c',
                ROOT / 'src' / 'native_call.c',
                ROOT / 'src' / 'binding_store.c',
                ROOT / 'src' / 'ui_document.c',
                ROOT / 'src' / 'memory.c',
            ]
            _build_and_run(
                td,
                'w4_05_freestanding',
                srcs_5b,
                c_freestanding,
                extra_cflags=['-DFX_FREESTANDING=1'],
            )

    def test_06_linux_overlay_recipe_and_agent_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t06_') as tmp:
            td = Path(tmp)
            # 6A: linux/overlay_recipe.c (3 survivors) + linux/fenestra_file_overlay.c (8 survivors)
            c_overlay = r'''
#undef main
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <unistd.h>
#ifdef __SANITIZE_ADDRESS__
extern size_t __sanitizer_get_current_allocated_bytes(void);
#else
#include <malloc.h>
#endif

#include "fenestra_sha256.h"
#include "overlay_recipe.h"

extern int fx_overlay_cli_main(int argc, char **argv);

extern int __real_snprintf(char *str, size_t size, const char *format, ...);
extern ssize_t __real_read(int fd, void *buf, size_t count);
extern int __real_lstat64(const char *pathname, struct stat *statbuf);
extern FILE *__real_fopen64(const char *pathname, const char *mode);
extern int __real_umount2(const char *target, int flags);
extern int __real_open64(const char *pathname, int flags, ...);
extern int __real_close(int fd);
extern int __real_fstatfs64(int fd, struct statfs *buf);
extern int __real_mount(const char *src, const char *tgt, const char *fstype, unsigned long flags, const void *data);

static int g_wrap_on = 0;
static int g_eintr_read_once = 0;
static int g_snprintf_mode = 0; /* 1: return 0 on /proc/self/fd/; 2: return 200 on /proc/self/fd/ */
static int g_fail_lstat_canon = 0;
static const char *g_fake_mountinfo = NULL;
static int g_umount_calls = 0, g_umount_max = 1000;
static int g_fail_reopen_after_umount = 0;
static int g_tracked_dir_fd = -1, g_tracked_dir_closed = 0;
static int g_fail_bind_file = 0;

int __wrap_snprintf(char *str, size_t size, const char *format, ...) {
    va_list ap;
    va_start(ap, format);
    if (g_wrap_on && g_snprintf_mode && strncmp(format, "/proc/self/fd/", 14u) == 0) {
        int r = vsnprintf(str, size, format, ap);
        va_end(ap);
        (void)r;
        return g_snprintf_mode == 1 ? 0 : 200;
    }
    int r = vsnprintf(str, size, format, ap);
    va_end(ap);
    return r;
}

ssize_t __wrap_read(int fd, void *buf, size_t count) {
    if (g_eintr_read_once == 1) {
        g_eintr_read_once = 2;
        errno = EINTR;
        return -1;
    }
    return __real_read(fd, buf, count);
}

int __wrap_lstat64(const char *pathname, struct stat *statbuf) {
    if (g_wrap_on && g_fail_lstat_canon == 1) {
        g_fail_lstat_canon = 2;
        errno = EACCES;
        return -1;
    }
    return __real_lstat64(pathname, statbuf);
}

FILE *__wrap_fopen64(const char *pathname, const char *mode) {
    if (g_wrap_on && g_fake_mountinfo && strcmp(pathname, "/proc/self/mountinfo") == 0)
        return __real_fopen64(g_fake_mountinfo, "re");
    if (g_wrap_on && strcmp(pathname, "/proc/swaps") == 0) {
        errno = ENOENT;
        return NULL;
    }
    return __real_fopen64(pathname, mode);
}

int __wrap_umount2(const char *target, int flags) {
    if (g_wrap_on) {
        if (target && strstr(target, "/fenestra-overlay-") == NULL) {
            ++g_umount_calls;
            if (g_umount_calls <= g_umount_max) return 0;
            errno = EINVAL;
            return -1;
        }
        return 0;
    }
    return __real_umount2(target, flags);
}

int __wrap_open64(const char *pathname, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap; va_start(ap, flags); mode = (mode_t)va_arg(ap, int); va_end(ap);
    }
    if (g_wrap_on && g_fail_reopen_after_umount && g_umount_calls >= 1) {
        errno = ENOENT;
        return -1;
    }
    int fd = (flags & O_CREAT) ? __real_open64(pathname, flags, mode) : __real_open64(pathname, flags);
    if (g_wrap_on && fd >= 0 && strstr(pathname, "/fenestra-overlay-") != NULL && (flags & O_DIRECTORY))
        g_tracked_dir_fd = fd;
    return fd;
}

int __wrap_close(int fd) {
    if (g_wrap_on && fd >= 0 && fd == g_tracked_dir_fd) {
        g_tracked_dir_closed = 1;
        g_tracked_dir_fd = -1;
    }
    return __real_close(fd);
}

int __wrap_fstatfs64(int fd, struct statfs *buf) {
    int r = __real_fstatfs64(fd, buf);
    if (g_wrap_on && r == 0) buf->f_type = 0x858458f6L; /* RAMFS_MAGIC */
    return r;
}

int __wrap_mount(const char *src, const char *tgt, const char *fstype, unsigned long flags, const void *data) {
    (void)src; (void)tgt; (void)fstype; (void)data;
    if (g_wrap_on) {
        if (g_fail_bind_file && (flags == MS_BIND) && tgt && strstr(tgt, "/payload") != NULL) {
            errno = EPERM;
            return -1;
        }
        return 0;
    }
    return __real_mount(src, tgt, fstype, flags, data);
}

int main(void) {
    alarm(30);
    /* 1. overlay_recipe.c:23 uppercase 'F' hex boundary! */
    uint8_t dig[32] = {0};
    const char *all_f = "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF";
    assert(fx_overlay_parse_digest(all_f, dig) == 0 && dig[0] == 0xffu && dig[31] == 0xffu);

    /* 2. overlay_recipe.c:106 EINTR retry vs real EBADF failure! */
    int pfd[2];
    assert(pipe(pfd) == 0);
    assert(write(pfd[1], "ABCD", 4u) == 4);
    char rbuf[4] = {0};
    g_eintr_read_once = 1;
    assert(fx_overlay_read_retry(pfd[0], rbuf, 4u) == 4 && memcmp(rbuf, "ABCD", 4u) == 0);
    close(pfd[0]); close(pfd[1]);
    g_eintr_read_once = 0;
    assert(fx_overlay_read_retry(-1, rbuf, 4u) < 0); /* kills == EINTR -> != EINTR! */

    /* 3. overlay_recipe.c:184 pread failure -> FX_IO! */
    int bad_fd = -1;
    uint32_t act = 99u;
    assert(fx_overlay_read_snapshot_cb(&bad_fd, 0u, rbuf, 4u, &act) == FX_IO && act == 0u);

    /* Prepare real temp files for fenestra_file_overlay.c CLI exercises */
    char base_tpl[] = "/tmp/fx_w4_ovl_XXXXXX";
    /* Use current directory / TMPDIR instead of hardcoded /tmp */
    const char *troot = getenv("TMPDIR");
    char wdir[512];
    snprintf(wdir, sizeof(wdir), "%s/fx_w4_ovl_XXXXXX", (troot && *troot) ? troot : "/dev/shm");
    assert(mkdtemp(wdir) != NULL);

    char src_p[560], tgt_p[560], ram_p[560], mi_p[560], hex_sha[65];
    snprintf(src_p, sizeof(src_p), "%s/source.bin", wdir);
    snprintf(tgt_p, sizeof(tgt_p), "%s/target.bin", wdir);
    snprintf(ram_p, sizeof(ram_p), "%s/ramdir", wdir);
    snprintf(mi_p, sizeof(mi_p), "%s/mountinfo", wdir);
    (void)base_tpl;
    assert(mkdir(ram_p, 0700) == 0);

    const char payload[] = "FenestraOverlayPayload1234";
    int sfd = open(src_p, O_CREAT | O_WRONLY | O_TRUNC, 0644);
    assert(sfd >= 0 && write(sfd, payload, sizeof(payload) - 1u) == (ssize_t)(sizeof(payload) - 1u));
    close(sfd);
    int tfd = open(tgt_p, O_CREAT | O_WRONLY | O_TRUNC, 0644);
    assert(tfd >= 0 && write(tfd, "Original", 8u) == 8);
    close(tfd);

    uint8_t sha[32];
    fx_sha256((const uint8_t *)payload, sizeof(payload) - 1u, sha);
    for (int i = 0; i < 32; ++i) snprintf(hex_sha + i * 2, 3u, "%02x", sha[i]);

    char *canon_tgt = realpath(tgt_p, NULL);
    assert(canon_tgt != NULL);
    FILE *mif = fopen(mi_p, "we");
    assert(mif != NULL);
    fprintf(mif, "100 99 0:25 / %s ro,relatime - tmpfs tmpfs ro\n", canon_tgt);
    fclose(mif);

    char *argv_run[6] = {"fenestra-file-overlay", src_p, tgt_p, hex_sha, ram_p, NULL};

    /* 4. fenestra_file_overlay.c:143 x2: lstat(target_canon) fails -> frees target_canon (LSan) & returns -1 (rc==1)! */
    g_wrap_on = 1;
    g_fake_mountinfo = mi_p;
    g_fail_lstat_canon = 1;
    assert(fx_overlay_cli_main(5, argv_run) == 1);
    g_fail_lstat_canon = 0;

    /* 5. fenestra_file_overlay.c:74 x3: snprintf returning 200 (>= capacity) fails rc==1; returning 0 succeeds rc==0! */
    FILE *mif_empty = fopen(mi_p, "we");
    assert(mif_empty != NULL);
    fclose(mif_empty);
    g_snprintf_mode = 2;
    assert(fx_overlay_cli_main(5, argv_run) == 1); /* kills L74 || -> && AND -1 -> -0! */

    g_snprintf_mode = 1;
    g_tracked_dir_fd = -1; g_tracked_dir_closed = 0;
    assert(fx_overlay_cli_main(5, argv_run) == 0); /* kills L74 < 0 -> <= 0 AND L326 SKIP:close(st->directory)! */
    assert(g_tracked_dir_closed == 1);
    g_snprintf_mode = 0;

    /* 6. fenestra_file_overlay.c:169 (layer >= 64 ELOOP stops at exactly 64 umount2 calls, NOT 65!) */
    mif = fopen(mi_p, "we");
    assert(mif != NULL);
    fprintf(mif, "100 99 0:25 / %s ro,relatime - tmpfs tmpfs ro\n", canon_tgt);
    fclose(mif);
    g_umount_calls = 0; g_umount_max = 100;
    assert(fx_overlay_cli_main(5, argv_run) != 0);
    assert(g_umount_calls == 64); /* kills L169 >= 64 -> > 64! */

    /* 7. fenestra_file_overlay.c:178: reopen underlying original fails after 1st umount -> returns rc == 2! */
    g_umount_calls = 0;
    g_fail_reopen_after_umount = 1;
    assert(fx_overlay_cli_main(5, argv_run) == 2); /* kills L178 return -1 -> -0! */
    g_fail_reopen_after_umount = 0;

    g_wrap_on = 0;
    free(canon_tgt);
    unlink(src_p); unlink(tgt_p); unlink(mi_p); rmdir(ram_p); rmdir(wdir);
    return 0;
}
'''
            _build_and_run(
                td,
                'w4_06_overlay',
                [
                    ROOT / 'linux' / 'fenestra_file_overlay.c',
                    ROOT / 'linux' / 'overlay_recipe.c',
                    ROOT / 'src' / 'overlay_ranges.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_overlay,
                extra_cflags=['-Dmain=fx_overlay_cli_main', '-fno-builtin-snprintf', '-U_FORTIFY_SOURCE', '-D_FORTIFY_SOURCE=0'],
                extra_ldflags=[
                    '-Wl,--wrap=snprintf,--wrap=read,--wrap=lstat64,--wrap=fopen64',
                    '-Wl,--wrap=umount2,--wrap=open64,--wrap=close,--wrap=fstatfs64,--wrap=mount',
                ],
                extra_inc=[ROOT / 'linux'],
            )

            # 6B: linux/fenestra_agent.c (ALL 9 survivors: L47, L54, L57, L68, L96, L148, L172, L282, L293)
            # First test standalone FX_LINUX_STDIO_FIXTURE binary for L293 (clean EOF -> rc 0) & L282 (1st malloc fail -> rc 70, 0 leaks)
            c_agent_wrap = r'''
#define _GNU_SOURCE
#include <stdlib.h>
extern void *__real_malloc(size_t sz);
static int g_malloc_idx = 0;
void *__wrap_malloc(size_t sz) {
    const char *f = getenv("FX_FAIL_FIRST_MALLOC");
    if (f && *f == '1' && ++g_malloc_idx == 1) return NULL;
    return __real_malloc(sz);
}
'''
            wrap_c = td / 'agent_malloc_wrap.c'
            agent_elf = td / 'agent_stdio.elf'
            wrap_c.write_text(c_agent_wrap, encoding='utf-8', newline='\n')
            comp = run_cmd(
                [
                    'gcc', '-std=c11', '-O1', '-g', '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                    '-Wall', '-Wextra', '-Werror', '-DFX_LINUX_STDIO_FIXTURE',
                    to_runner_path(ROOT / 'linux' / 'fenestra_agent.c'),
                    to_runner_path(wrap_c),
                    '-Wl,--wrap=malloc', '-o', to_runner_path(agent_elf),
                ],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(comp.returncode, 0, f'agent_stdio compile failed:\n{comp.stderr}')

            # L293: clean EOF on stdin -> MUST exit 0 (not 1)!
            r_eof = run_cmd(
                [
                    'env', 'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1:exitcode=99',
                    to_runner_path(agent_elf),
                ],
                input='', capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_eof.returncode, 0, f'agent_stdio EOF rc={r_eof.returncode}:\n{r_eof.stderr}')

            # L282: 1st malloc fails, 2nd malloc succeeds -> MUST free(o) and exit 70 (LSan exits 99 if leaked)!
            r_oom = run_cmd(
                [
                    'env', 'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1:exitcode=99',
                    'FX_FAIL_FIRST_MALLOC=1',
                    to_runner_path(agent_elf),
                ],
                input='', capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_oom.returncode, 70, f'agent_stdio OOM rc={r_oom.returncode}:\n{r_oom.stderr}')

            # Now white-box + dispatcher unit harness #including fenestra_agent.c for L47, L54, L57, L68, L96, L148, L172!
            c_agent_unit = r'''
#define FX_LINUX_STDIO_FIXTURE 1
#define main fx_agent_stdio_main_unused
#include "fenestra_agent.c"
#undef main

#include <assert.h>

extern int __real_clock_gettime(clockid_t clk, struct timespec *tp);
extern pid_t __real_waitpid(pid_t pid, int *wstatus, int options);

static int g_fail_clock = 0;
static int g_fake_waitpid_zero = 0, g_waitpid_calls = 0;

int __wrap_clock_gettime(clockid_t clk, struct timespec *tp) {
    if (g_fail_clock) { errno = EINVAL; return -1; }
    return __real_clock_gettime(clk, tp);
}

pid_t __wrap_waitpid(pid_t pid, int *wstatus, int options) {
    if (g_fake_waitpid_zero) {
        ++g_waitpid_calls;
        if (g_waitpid_calls == 1) { errno = EINTR; return 0; }
        if (wstatus) *wstatus = 0;
        return pid;
    }
    return __real_waitpid(pid, wstatus, options);
}

int main(void) {
    alarm(30);
    /* L47: clock_gettime failure MUST return 0ULL (not 1ULL)! */
    g_fail_clock = 1;
    assert(milliseconds() == 0ULL);
    g_fail_clock = 0;

    /* L54: put32 top byte (i == 3) MUST write bits [24..31]! */
    uint8_t pbuf[4] = {0, 0, 0, 0};
    put32(pbuf, UINT32_C(0x78563412));
    assert(pbuf[0] == 0x12u && pbuf[1] == 0x34u && pbuf[2] == 0x56u && pbuf[3] == 0x78u);

    /* L57: job(0) MUST return NULL even when jobs[0].id == 0! */
    memset(jobs, 0, sizeof(jobs));
    assert(job(0u) == NULL);

    /* L148: 3-byte short packet {0x01, 0x02, 0x03} with non-zero bytes[3]=0x77 in caller buffer:
     * op echoed at out+4..7 MUST be 0 (NOT get32(in)) and errno == EINVAL! */
    uint8_t short_in[4] = {0x01u, 0x00u, 0x00u, 0x00u};
    uint8_t out[LIMIT];
    uint32_t rn = dispatch(short_in, 3u, out, LIMIT);
    assert(rn == 8u && get32(out) == (uint32_t)EINVAL && get32(out + 4u) == 0u);

    /* L172: EXEC_ARGV with count=3 but only 1 string "/bin/true\0" -> offset >= bytes - 8 -> frees storage & EINVAL! */
    uint8_t bad_exec[32];
    memset(bad_exec, 0, sizeof(bad_exec));
    put32(bad_exec, EXEC_ARGV);
    put32(bad_exec + 4u, 500u); /* timeout */
    put32(bad_exec + 8u, 3u);   /* count = 3, but only 1 arg string follows! */
    memcpy(bad_exec + 12u, "/bin/true", 10u);
    rn = dispatch(bad_exec, 22u, out, LIMIT);
    assert(get32(out) == (uint32_t)EINVAL);

    /* L68: real /bin/true child -> pump() drains EOF (n == 0) and closes output & error fds so drained == 1! */
    uint8_t ok_exec[32];
    memset(ok_exec, 0, sizeof(ok_exec));
    put32(ok_exec, EXEC_ARGV);
    put32(ok_exec + 4u, 2000u);
    put32(ok_exec + 8u, 1u);
    memcpy(ok_exec + 12u, "/bin/true", 10u);
    rn = dispatch(ok_exec, 22u, out, LIMIT);
    assert(get32(out) == 0u && rn == 20u);
    uint32_t jid = get32(out + 8u);
    uint32_t drained_ok = 0u;
    for (int step = 0; step < 100; ++step) {
        pump();
        uint8_t st_req[8];
        put32(st_req, JOB_STATUS);
        put32(st_req + 4u, jid);
        dispatch(st_req, 8u, out, LIMIT);
        if (get32(out + 12u) == 1u) { drained_ok = 1u; break; }
        struct timespec ts = {0, 5000000};
        nanosleep(&ts, NULL);
    }
    assert(drained_ok == 1u); /* kills L68 n > 0 -> n >= 0! */
    uint8_t cl_req[8];
    put32(cl_req, JOB_CLOSE); put32(cl_req + 4u, jid);
    dispatch(cl_req, 8u, out, LIMIT);

    /* L96: shutdown_owned() waitpid < 0 vs <= 0 when waitpid returns 0 with errno == EINTR! */
    memset(jobs, 0, sizeof(jobs));
    jobs[0].id = 99u; jobs[0].done = 0u; jobs[0].pid = 0; /* pid=0 so signal_job skips kill()! */
    jobs[0].input = jobs[0].output = jobs[0].error = -1;
    g_fake_waitpid_zero = 1; g_waitpid_calls = 0;
    shutdown_owned();
    assert(g_waitpid_calls == 1); /* kills L96 < 0 -> <= 0! */
    g_fake_waitpid_zero = 0;
    return 0;
}
'''
            _build_and_run(
                td,
                'w4_06_agent_unit',
                [],
                c_agent_unit,
                extra_ldflags=['-Wl,--wrap=clock_gettime,--wrap=waitpid'],
                extra_inc=[ROOT / 'linux'],
            )

    def test_07_port_common_host_closure(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t07_') as tmp:
            td = Path(tmp)
            prof_h = td / 'platform_port_profile.h'
            prof_h.write_text(
                '#ifndef FX_PLATFORM_PORT_PROFILE_H\n'
                '#define FX_PLATFORM_PORT_PROFILE_H\n'
                '#include <stdint.h>\n'
                'void p7_gui_lock(void *m);\n'
                'void p7_gui_unlock(void *m);\n'
                'void *p7_find_row(uint32_t id, void *parent);\n'
                'void p7_mark_dirty(void *obj, uint32_t flag);\n'
                'void p7_comp_submit(void *ctx, uint32_t a, uint32_t b);\n'
                'extern int g_p7_mtx, g_p7_comp;\n'
                '#define FX_TARGET_MODEL "TestCam"\n'
                '#define FX_TARGET_VERSION "C 1.00"\n'
                '#define FX_TARGET_BOOT_DRIVE \'A\'\n'
                '#define FX_TARGET_RECORD_IDENTITY 110u\n'
                '#define FX_PORT_SETUP_PAGE_ID 638u\n'
                '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n'
                '#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u\n'
                '#define FX_PORT_STOCK_TEXT_COUNT 3204u\n'
                '#define FX_PORT_STOCK_LANGUAGE_COUNT 30u\n'
                '#define FX_PORT_TARGET_IDENTITY {0x11,0x22,0x33,0x44}\n'
                '#define FX_PORT_GUI_MUTEX ((uintptr_t)&g_p7_mtx)\n'
                '#define FX_PORT_GUI_LOCK_FN ((uintptr_t)p7_gui_lock)\n'
                '#define FX_PORT_GUI_UNLOCK_FN ((uintptr_t)p7_gui_unlock)\n'
                '#define FX_PORT_GUI_FIND_ROW ((uintptr_t)p7_find_row)\n'
                '#define FX_PORT_GUI_MARK_DIRTY ((uintptr_t)p7_mark_dirty)\n'
                '#define FX_PORT_GUI_COMPOSITOR_SUBMIT ((uintptr_t)p7_comp_submit)\n'
                '#define FX_PORT_GUI_COMPOSITOR_CTX ((uintptr_t)&g_p7_comp)\n'
                '#define FX_PORT_FONT_LOCK_FN 0u\n'
                '#define FX_PORT_FONT_UNLOCK_FN 0u\n'
                '#define FX_PORT_FONT_ENGINE_PTR 0u\n'
                '#define FX_PORT_FONT_SELECT_FN 0u\n'
                '#define FX_PORT_FONT_PREPARE_FN 0u\n'
                '#define FX_PORT_FONT_FALLBACK_DATA 0u\n'
                '#define FX_PORT_FONT_FALLBACK_BYTES 0u\n'
                '#define FX_PORT_FONT_MEASURE_FN 0u\n'
                '#define FX_PORT_FONT_SET_LAYOUT_FN 0u\n'
                '#endif\n',
                encoding='utf-8',
                newline='\n',
            )

            c_src = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/mman.h>

#include "port_state.h"
#include "port_common.h"
#include "fenestra_sha256.h"

int g_p7_mtx = 0, g_p7_comp = 0;
void p7_gui_lock(void *m) { (void)m; }
void p7_gui_unlock(void *m) { (void)m; }
void *p7_find_row(uint32_t id, void *parent) { (void)id; (void)parent; return &g_p7_mtx; }
void p7_mark_dirty(void *obj, uint32_t flag) { (void)obj; (void)flag; }
void p7_comp_submit(void *ctx, uint32_t a, uint32_t b) { (void)ctx; (void)a; (void)b; }

/* Stubs for port_about_ui.c & port_module_stage.c */
static FxPortState g_ps;
static FxPortState *g_ps_ptr = &g_ps;
static FxNativeMenu g_cmenu;
static FxTextRegions g_tregs;
static FxTextRegion g_tslot;
static FxNativeFont g_cfont;
static void *g_cur_pg = NULL;
static void *p7_cur_page(void) { return g_cur_pg; }
static FxNativeTitleProfile g_tprof;
static FxNativeTextProfile g_txprof;
static FxNativeDescriptor g_dlg_desc;
static FxNativeRow g_dlg_rows[2];
static FxNativeDialogStyle g_dprof = {
    .descriptor = &g_dlg_desc,
    .rows = g_dlg_rows,
    .header_bytes = 272u,
    .row_count = 2u,
};
static int g_ab_text_prep_calls = 0;
static uint32_t ab_rdr_measure(void *o, int16_t sz[2]) {
    (void)o;
    int32_t lines = 1;
    FxAboutState *ab = atomic_load(&g_ps.about);
    if (ab) {
        const uint16_t *p = ab->work.text;
        for (uint32_t i = 0u; i < FX_TEXT_PAGE_UNITS && p[i]; ++i) {
            if (p[i] == (uint16_t)'\n') ++lines;
        }
    }
    int32_t h = lines * 20;
    if (h > 30000) h = 30000;
    sz[0] = 80; sz[1] = (int16_t)h;
    return 1u;
}
static void ab_rdr_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 200; b[3] = 40; }
static uint8_t g_ab_title_box[512];
static void *ab_rdr_lookup(void *p, uint32_t id) { (void)p; (void)id; return g_ab_title_box; }
static uint32_t ab_rdr_rel(void *o) { (void)o; return 1u; }
static FxNativeUiReaderProfile g_rprof = {
    .title = {.lookup = (uintptr_t)ab_rdr_lookup, .release_text = (uintptr_t)ab_rdr_rel},
    .measure = (uintptr_t)ab_rdr_measure,
    .bounds = (uintptr_t)ab_rdr_bounds,
    .width = 400u,
    .height = 240u,
};
static FxPortHal g_hal = {
    .menu = {
        .nav_terminal = 99u,
        .nav_back_event = 20u,
        .nav_select_events = {10u, 10u, 10u, 10u},
    },
    .ui = {
        .current_page = p7_cur_page,
        .title = &g_tprof,
        .text = &g_txprof,
        .dialog = &g_dprof,
        .reader = &g_rprof,
    },
};
static FxPortBoardProfile g_p7_board = {
    .model = "TestCam",
    .version = "C 1.00",
    .tag = "test-c100",
    .module_identity = {0x11, 0x22, 0x33, 0x44},
    .record_identity = 110u,
    .boot_drive = 'A',
    .setup_page_id = 638u,
    .setup_stock_row_count = 45u,
    .setup_template_row_index = 42u,
    .stock_text_count = 3204u,
    .stock_language_count = 30u,
    .menu_stay_selector = FX_NATIVE_FENESTRA_PAGE,
    .menu_back_selector = FX_NATIVE_FENESTRA_PAGE,
    .gui_mutex = (uintptr_t)&g_p7_mtx,
    .gui_lock_fn = (uintptr_t)p7_gui_lock,
    .gui_unlock_fn = (uintptr_t)p7_gui_unlock,
    .gui_find_row = (uintptr_t)p7_find_row,
    .gui_mark_dirty = (uintptr_t)p7_mark_dirty,
    .gui_compositor_submit = (uintptr_t)p7_comp_submit,
    .gui_compositor_ctx = (uintptr_t)&g_p7_comp,
    .about = {
        .port_version = "v1.0.0",
        .port_author = "Test Maintainer",
        .port_copyright = "Copyright (c) 2026 Test",
        .port_tag = "P_TEST.BIN",
        .route_count = 22u,
        .easter_egg = NULL,
    },
};
static FxPortServicesV4 g_p7_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .hal = &g_hal,
    .board = &g_p7_board,
};

FxPortState *fx_port_state(void) { return g_ps_ptr; }
const FxPortServicesV4 *fx_core_services(void) { return &g_p7_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_p7_board; }
char fx_core_boot_drive(void) { return 'A'; }
void *fx_port_allocate(uint32_t b) { return calloc(1u, b ? b : 1u); }
void fx_port_release(void *p) { free(p); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_about_text_base(void) { return 4000u; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_cmenu; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_tregs; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) { (void)s; (void)slot; return &g_tslot; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_cfont; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *tmpl, uint64_t back) {
    FxNativeMenuProfile p = {0};
    p.page = parent; p.row = tmpl; p.navigation = s->navigation;
    p.terminal = 99u; p.back_event = 20u;
    p.select_events[0] = p.select_events[1] = p.select_events[2] = p.select_events[3] = 10u;
    p.stay = FX_PORT_FENESTRA_ID; p.back = back;
    return p;
}
uint32_t fx_port_page_opened(void *c) { (void)c; return 1u; }
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxScene *s) {
    (void)d; (void)p; (void)s; return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; if (out) *out = g_ab_title_box; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *p, FxNativePage *pg) { (void)p; (void)pg; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r,
                                uint32_t l, uint32_t v, int en, FxNativeUi *u) {
    (void)p; (void)pg; (void)r; (void)l; (void)v; (void)en; (void)u; ++g_ab_text_prep_calls; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *tr, const void *r) {
    (void)f; (void)p; (void)tr; (void)r;
}

/* Card stubs for port_module_stage.c */
static uint8_t g_stg_pkg[256];
static uint32_t g_stg_pkg_len = 0u, g_stg_pos = 0u;
static int g_card_files_called = 0;
static int32_t stg_open(void *c, const char *p, uint32_t m) { (void)c; (void)p; (void)m; g_stg_pos = 0u; return 1; }
static uint32_t stg_read(void *c, int32_t fd, void *dst, uint32_t cap, uint32_t *got) {
    (void)c; (void)fd;
    uint32_t rem = g_stg_pos < g_stg_pkg_len ? g_stg_pkg_len - g_stg_pos : 0u;
    uint32_t n = rem < cap ? rem : cap;
    if (n) memcpy(dst, g_stg_pkg + g_stg_pos, n);
    g_stg_pos += n;
    *got = n;
    return 0u;
}
static uint32_t stg_write(void *c, int32_t fd, const void *b, uint32_t n, uint32_t *d) {
    (void)c; (void)fd; (void)b; *d = n; return 0u;
}
static uint32_t stg_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }
FxResult fx_port_card_files(FxTextFiles *files, FxPortCardScope *native) {
    (void)native;
    ++g_card_files_called;
    *files = (FxTextFiles){NULL, stg_open, stg_write, stg_read, stg_close};
    return FX_OK;
}

static void test_port_about_ui_survivors(void) {
    memset(&g_ps, 0, sizeof(g_ps));
    memset(&g_cmenu, 0, sizeof(g_cmenu));
    static uint8_t list_hdr[272], dlg_hdr[272];
    memset(list_hdr, 0, sizeof(list_hdr));
    memset(dlg_hdr, 0, sizeof(dlg_hdr));
    uint32_t bg = 30u, tx = 31u;
    memcpy(dlg_hdr + 4u, &bg, 4u);
    memcpy(dlg_hdr + 72u, &tx, 4u);
    static FxNativeDescriptor list_desc;
    memset(&list_desc, 0, sizeof(list_desc));
    list_desc.header = (uintptr_t)list_hdr;
    g_cmenu.page.descriptor = (uintptr_t)&list_desc;
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)dlg_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_ps.navigation[0].event = 10u;
    g_ps.navigation[1].event = 20u;
    g_ps.navigation[2].event = 99u;
    assert(fx_port_about_open_action(NULL) == 1u);
    FxAboutState *ab = atomic_load(&g_ps.about);
    assert(ab != NULL && atomic_load(&ab->initialized) == 1u);

    /* Select License doc (row 4 in v4 7-row About, multi-page in 200x40 viewport!) and refresh reader */
    uint32_t (*open_lic)(void *) = (uint32_t (*)(void *))ab->menu.handlers[4][0].callback;
    uint32_t (*rdr_open)(void *) = (uint32_t (*)(void *))ab->reader.callbacks[0];
    uint32_t (*rdr_next)(void *) = (uint32_t (*)(void *))ab->reader.handlers[1][0].callback;
    uint32_t (*page_closed)(void *) = (uint32_t (*)(void *))ab->menu.callbacks[1];
    assert(open_lic && rdr_open && rdr_next && page_closed);
    assert(open_lic(NULL) == 1u);
    {
        int16_t ab_b[4] = {0, 0, 200, 40};
        memcpy(g_ab_title_box + 0xd0u, ab_b, sizeof(ab_b));
    }
    ab->reader.page.surface = (uintptr_t)g_ab_title_box;
    ab->reader.page.content = (uintptr_t)g_ab_title_box;
    assert(rdr_open(&ab->reader.page) == 1u);

    /* L122 (AM561): replace reader.descriptor.rows with an exact 2-row heap allocation & count exact 2 text_prepare calls! */
    FxNativeRow *exact_rows = (FxNativeRow *)calloc(2u, sizeof(FxNativeRow));
    memcpy(exact_rows, (const void *)ab->reader.descriptor.rows, 2u * sizeof(FxNativeRow));
    uintptr_t saved_rows = ab->reader.descriptor.rows;
    ab->reader.descriptor.rows = (uintptr_t)exact_rows;
    g_cur_pg = &ab->reader.page;
    g_ab_text_prep_calls = 0;
    assert(rdr_next(NULL) == 1u);
    assert(g_ab_text_prep_calls == 2); /* kills AM561 L122 i < d->count -> i <= d->count! */
    ab->reader.descriptor.rows = saved_rows;
    free(exact_rows);

    /* L85: about_page_closed when s->about == NULL MUST NOT dereference NULL->initialized (kills && -> || via ASan)! */
    atomic_store(&g_ps.about, NULL);
    assert(page_closed(NULL) == 1u);
    free(ab);
}

static int probe_always_ok(void *c, uintptr_t va, uint32_t f) { (void)c; (void)va; (void)f; return 1; }
static int probe_always_fail(void *c, uintptr_t va, uint32_t f) { (void)c; (void)va; (void)f; return 0; }
static int resolve_unaligned_pa(void *c, uintptr_t va, uint32_t f, uint64_t *pa) {
    (void)c; (void)va; (void)f; *pa = 0x100001ULL; return 1;
}
static int resolve_fail_first(void *c, uintptr_t va, uint32_t f, uint64_t *pa) {
    (void)c; (void)va; (void)f; *pa = 0u; return 0;
}

static void test_port_address_space_survivors(void) {
    uintptr_t root = 0u;
    /* L74: NULL seal -> FX_ARGUMENT! */
    assert(fx_port_space_seal(NULL, &root) == FX_ARGUMENT);

    /* L43, L54, L55, L59 x2 on low-VA (< 1<<39) aligned table pool (L28 & L39 at 1<<39 run in w4_07_top without ASan shadow!) */
    void *low_map = mmap(NULL, 12u * 4096u, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    assert(low_map != MAP_FAILED && (uintptr_t)low_map + 12u * 4096u < (uintptr_t)(UINT64_C(1) << 39));
    uint8_t *pool = (uint8_t *)low_map + 4096u;
    FxPortAddressSpace sp;
    memset(&sp, 0, sizeof(sp));
    assert(fx_port_space_init(&sp, pool, 8u, NULL, probe_always_ok) == FX_OK);

    /* L43: USER mapping ending right at pool ((uintptr_t)pool == begin + bytes) MUST succeed! */
    uintptr_t below_pool = (uintptr_t)pool - 4096u;
    assert(fx_port_space_map(&sp, below_pool, 4096u, FX_PORT_MAP_READ | FX_PORT_MAP_USER) == FX_OK); /* kills L43 < -> <=! */

    /* L54 & L55: resolve returning unaligned PA on page 0 (va == begin, used == used_before) -> FX_CAPABILITY AND NOT poisoned! */
    assert(fx_port_space_map_resolved(&sp, below_pool + 9u * 4096u, 4096u, FX_PORT_MAP_READ, resolve_unaligned_pa) == FX_CAPABILITY);
    assert(sp.sealed == 0u); /* kills L54 -1u -> -0u AND L55 va != begin -> va == begin! */
    assert(fx_port_space_map_resolved(&sp, below_pool + 9u * 4096u, 4096u, FX_PORT_MAP_READ, resolve_fail_first) == FX_CAPABILITY);
    assert(sp.sealed == 0u);

    /* L59 x2: owned_identity failing on page 0 (va == begin, used == used_before) -> FX_CAPABILITY AND sp.sealed stays 0u! */
    sp.owned_identity = probe_always_fail;
    assert(fx_port_space_map(&sp, below_pool + 9u * 4096u, 4096u, FX_PORT_MAP_READ) == FX_CAPABILITY);
    assert(sp.sealed == 0u); /* kills BOTH L59 mutants (va != begin -> ==, used != used_before -> ==)! */
    assert(fx_port_space_seal(&sp, &root) == FX_OK);
    munmap(low_map, 12u * 4096u);
}

static void test_port_module_stage_survivors(void) {
    uint8_t fw[32] = {0x11, 0x22, 0x33, 0x44};
    memset(g_stg_pkg, 0, sizeof(g_stg_pkg));
    uint32_t v2 = 2u, h128 = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64, tot = 176u, img_sz = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_SERVICES;
    memcpy(g_stg_pkg, "FENESTRA", 8u);
    memcpy(g_stg_pkg + 8u, &v2, 4u);
    memcpy(g_stg_pkg + 12u, &h128, 4u);
    memcpy(g_stg_pkg + 16u, &abi, 4u);
    memcpy(g_stg_pkg + 20u, &isa, 4u);
    memcpy(g_stg_pkg + 24u, fw, 32u);
    memcpy(g_stg_pkg + 88u, &tot, 4u);
    memcpy(g_stg_pkg + 92u, &img_sz, 4u);
    memcpy(g_stg_pkg + 100u, &segs, 4u);
    memcpy(g_stg_pkg + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, 160u, 16u, 16u, FX_READ | FX_EXECUTE, 16u};
    memcpy(g_stg_pkg + 128u, s0, 24u);
    uint8_t bsha[32], wsha[32];
    fx_sha256(g_stg_pkg + 128u, tot - 128u, bsha);
    memcpy(g_stg_pkg + 56u, bsha, 32u);
    fx_sha256(g_stg_pkg, tot, wsha);
    g_stg_pkg_len = tot;

    _Alignas(4096) static uint8_t fbuf[512], pbuf[512], ibuf[8192];
    FxPortModuleStage stg;

    /* L9 (x == UINTPTR_MAX - an with s.attempted=1 -> FX_BUSY, not FX_ARGUMENT),
     * L32 (file_capacity == FX_CARD_LIMIT + 2u with s.attempted=1 -> FX_ARGUMENT, not FX_BUSY),
     * L34 (image_capacity == FX_MODULE_MEMORY_LIMIT with s.attempted=1 -> FX_BUSY, not FX_ARGUMENT)! */
    memset(&stg, 0, sizeof(stg));
    stg.attempted = 1u;
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", 128u, NULL, FX_SDK_CAPS,
                                (uint8_t *)(UINTPTR_MAX - 129u), 129u, pbuf, 256u, ibuf, 4096u, 100u) == FX_BUSY);
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", 128u, NULL, FX_SDK_CAPS,
                                (uint8_t *)(uintptr_t)0x200000000ULL, FX_CARD_LIMIT + 2u, pbuf, 256u, ibuf, 4096u, 100u) == FX_ARGUMENT); /* kills AM599 L32 +1u -> +2u! */
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", 128u, NULL, FX_SDK_CAPS,
                                fbuf, 256u, pbuf, 256u, (uint8_t *)(uintptr_t)0x100000000ULL, FX_MODULE_MEMORY_LIMIT, 100u) == FX_BUSY);

    /* L15: invalid native prefix -> FX_ARGUMENT without touching card */
    memset(&stg, 0, sizeof(stg));
    g_card_files_called = 0;
    assert(fx_port_module_stage(&stg, "A:\\WRONGDIR\\a.wlm", "FENESTRA/a.wlm", tot, NULL, FX_SDK_CAPS,
                                fbuf, sizeof(fbuf), pbuf, sizeof(pbuf), ibuf, 4096u, 100u) == FX_ARGUMENT);
    assert(g_card_files_called == 0);

    /* L23 x2: 4-char ".wlm" rejected (FX_ARGUMENT); 5-char "a.wlm" accepted (FX_OK) with body-verified single SHA-256 (W7-2) + pinned digest! */
    uint8_t zero32[32] = {0};
    memset(&stg, 0, sizeof(stg));
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\.wlm", "FENESTRA/.wlm", tot, NULL, FX_SDK_CAPS,
                                fbuf, sizeof(fbuf), pbuf, sizeof(pbuf), ibuf, 4096u, 100u) == FX_ARGUMENT);
    memset(&stg, 0, sizeof(stg));
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", tot, NULL, FX_SDK_CAPS,
                                fbuf, sizeof(fbuf), pbuf, sizeof(pbuf), ibuf, 4096u, 100u) == FX_OK);
    assert(stg.loader.card.verified == 1u && stg.loader.module.prepared == 1u);
    assert(memcmp(stg.digest, zero32, 32u) == 0);
    memset(&stg, 0, sizeof(stg));
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", tot, wsha, FX_SDK_CAPS,
                                fbuf, sizeof(fbuf), pbuf, sizeof(pbuf), ibuf, 4096u, 100u) == FX_OK);
    assert(memcmp(stg.digest, wsha, 32u) == 0);

    /* L64: corrupt unpinned .wlm -> fails FX_INTEGRITY AND stg.digest MUST stay all-zero! */
    g_stg_pkg[160] ^= 0xffu;
    memset(&stg, 0, sizeof(stg));
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\a.wlm", "FENESTRA/a.wlm", tot, NULL, FX_SDK_CAPS,
                                fbuf, sizeof(fbuf), pbuf, sizeof(pbuf), ibuf, 4096u, 100u) == FX_INTEGRITY);
    assert(memcmp(stg.digest, zero32, 32u) == 0);
}

int main(void) {
    test_port_about_ui_survivors();
    test_port_address_space_survivors();
    test_port_module_stage_survivors();
    return 0;
}
'''
            _build_and_run(
                td,
                'w4_07_main',
                [
                    ROOT / 'src' / 'platform' / 'common' / 'port_about_ui.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_address_space.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_module_stage.c',
                    ROOT / 'src' / 'loader.c',
                    ROOT / 'src' / 'runtime.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'card.c',
                    ROOT / 'src' / 'file_card.c',
                    ROOT / 'src' / 'native_menu.c',
                    ROOT / 'src' / 'text_regions.c',
                    ROOT / 'src' / 'text.c',
                    ROOT / 'src' / 'text_fit.c',
                    ROOT / 'src' / 'text_page.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_src,
                extra_cflags=['-DFX_UNIVERSAL_CORE=1'],
                extra_inc=[td, ROOT / 'src' / 'platform' / 'common'],
            )
            # Non-ASan sub-binary for port_address_space.c L28 & L39 at exact VA (1ULL << 39) - 3*4096
            # (ASan x86_64 shadow occupies 0x7fff8000..0x7fffffffff, blocking MAP_FIXED_NOREPLACE there).
            c_top = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include "port_common.h"

static int p_ok(void *c, uintptr_t va, uint32_t f) { (void)c; (void)va; (void)f; return 1; }
static int p_fail(void *c, uintptr_t va, uint32_t f) { (void)c; (void)va; (void)f; return 0; }

int main(void) {
    const uintptr_t lim = (uintptr_t)(UINT64_C(1) << 39);
    void *top_tbl = mmap((void *)(lim - 3u * 4096u), 3u * 4096u, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    assert(top_tbl == (void *)(lim - 3u * 4096u));
    FxPortAddressSpace sp_top;
    memset(&sp_top, 0, sizeof(sp_top));
    assert(fx_port_space_init(&sp_top, top_tbl, 3u, NULL, p_ok) == FX_OK); /* kills L28 > -> >=! */
    sp_top.owned_identity = p_fail;
    assert(fx_port_space_map(&sp_top, lim, 4096u, FX_PORT_MAP_READ) == FX_ARGUMENT); /* kills L39 >= -> >! */
    munmap(top_tbl, 3u * 4096u);
    return 0;
}
'''
            _build_and_run(
                td,
                'w4_07_top',
                [
                    ROOT / 'src' / 'platform' / 'common' / 'port_address_space.c',
                    ROOT / 'src' / 'memory.c',
                ],
                c_top,
                extra_inc=[td, ROOT / 'src' / 'platform' / 'common'],
                use_asan=False,
            )

    def test_08_port_common_el1_unicorn_closure(self) -> None:
        clang = _find_llvm_tool('clang')
        lld = _find_llvm_tool('ld.lld')
        objcopy = _find_llvm_tool('llvm-objcopy')
        nm = _find_llvm_tool('llvm-nm')
        if not all((clang, lld, objcopy, nm)):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM AArch64 toolchain missing')
            self.skipTest('LLVM AArch64 toolchain missing')
        try:
            import unicorn as uc_mod  # type: ignore
            import unicorn.arm64_const as a64  # type: ignore
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('unicorn missing')
            self.skipTest('unicorn missing')

        import test_r544_stage2_port_symmetry as sym_mod
        import test_stage4_port_common_el1_unicorn as s4_mod

        CODE_BASE = 0x50000000
        CODE_SIZE = 0x00400000
        HALT_ADDR = 0x503FF000
        STACK_BASE = 0x51000000
        STACK_SIZE = 0x00100000
        HEAP_BASE = 0x52000000
        HEAP_SIZE = 0x01000000

        base_ld = (
            'SECTIONS {\n'
            '  . = 0x50000000;\n'
            '  __fx_core_code_begin = .;\n'
            '  .text : { *(.text .text.*) }\n'
            '  .rodata : { *(.rodata .rodata.*) }\n'
            '  __fx_core_code_end = .;\n'
            '  . = ALIGN(4096);\n'
            '  .data : { *(.data .data.*) }\n'
            '  . = ALIGN(4096);\n'
            '  .bss : { __bss_start = .; *(.bss .bss.* COMMON) __bss_end = .; }\n'
            '}\n'
        )

        def _run_elf(td_sub: Path, name: str, objs: list[str], entry_sym: str, undefs: list[str],
                     stub_addrs: dict[int, int] | None = None, attach_at: bool = True,
                     extra_map_pages: list[int] | None = None,
                     extra_map_ranges: list[tuple[int, int]] | None = None) -> int:
            ld_p = td_sub / f'{name}.ld'
            ld_p.write_text(base_ld, encoding='ascii', newline='\n')
            elf_p = td_sub / f'{name}.elf'
            bin_p = td_sub / f'{name}.bin'
            lr = subprocess.run(
                [
                    lld, '-m', 'aarch64elf', '-T', str(ld_p), '--gc-sections',
                    f'--undefined={entry_sym}',
                    *(f'--undefined={u}' for u in undefs),
                    *objs, '-o', str(elf_p),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(lr.returncode, 0, f'{name} link failed:\n{lr.stderr}')
            subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)], check=True, timeout=30)
            syms: dict[str, int] = {}
            for ln in subprocess.check_output([nm, '--defined-only', str(elf_p)], text=True).splitlines():
                ps = ln.split()
                if len(ps) >= 3:
                    syms[ps[2]] = int(ps[0], 16)

            img_bytes = bin_p.read_bytes()
            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(CODE_BASE, CODE_SIZE)
            uc.mem_map(STACK_BASE, STACK_SIZE)
            uc.mem_map(HEAP_BASE, HEAP_SIZE)
            uc.mem_write(CODE_BASE, img_bytes)
            uc.mem_write(HALT_ADDR, struct.pack('<I', 0xD421FFE0))
            uc.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
            if attach_at:
                par_match_addr = syms.get('g_uc_par_va_match', 0)
                par_val_addr = syms.get('g_uc_par_val', 0)
                ro_va_addr = syms.get('g_uc_ro_va', 0)
                cnt_en_addr = syms.get('g_uc_cnt_override', 0)
                cnt_frq_addr = syms.get('g_uc_cntfrq', 0)
                cnt_pct_addr = syms.get('g_uc_cntpct', 0)
                ctr_val_addr = syms.get('g_uc_ctr_val', 0)
                last_va = [0]
                last_is_w = [False]
                at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)
                for off in range(0, len(img_bytes) - 4, 4):
                    insn = struct.unpack_from('<I', img_bytes, off)[0]
                    op_base = insn & 0xFFFFFFE0
                    rt = insn & 0x1F
                    pc = CODE_BASE + off
                    if op_base in at_bases:
                        reg_id = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
                        is_w = op_base in (0xD5087820, 0xD5087860)
                        def _pre_at(u, address, size, ud, _rid=reg_id, _iw=is_w):
                            last_va[0] = u.reg_read(_rid) if _rid is not None else 0
                            last_is_w[0] = _iw
                        def _post_at(u, address, size, ud, _pma=par_match_addr, _pva=par_val_addr, _roa=ro_va_addr):
                            va = last_va[0]
                            if _roa and last_is_w[0]:
                                rva = struct.unpack('<Q', u.mem_read(_roa, 8))[0]
                                if rva and (va & ~0xFFF) == (rva & ~0xFFF):
                                    u.reg_write(a64.UC_ARM64_REG_PAR_EL1, 1)
                                    return
                            if _pma and _pva:
                                mva = struct.unpack('<Q', u.mem_read(_pma, 8))[0]
                                if mva and (va & ~0xFFF) == (mva & ~0xFFF):
                                    pv = struct.unpack('<Q', u.mem_read(_pva, 8))[0]
                                    u.reg_write(a64.UC_ARM64_REG_PAR_EL1, pv)
                                    return
                            pa = va & 0x0000FFFFFFFFF000
                            u.reg_write(a64.UC_ARM64_REG_PAR_EL1, (0xFF << 56) | pa)
                        uc.hook_add(uc_mod.UC_HOOK_CODE, _pre_at, begin=pc, end=pc)
                        uc.hook_add(uc_mod.UC_HOOK_CODE, _post_at, begin=pc + 4, end=pc + 4)
                    elif cnt_en_addr and op_base in (0xD53BE000, 0xD53BE020) and rt < 31:
                        reg_id = getattr(a64, f'UC_ARM64_REG_X{rt}')
                        src_addr = cnt_frq_addr if op_base == 0xD53BE000 else cnt_pct_addr
                        def _post_cnt(u, address, size, ud, _rid=reg_id, _ena=cnt_en_addr, _sa=src_addr):
                            if struct.unpack('<Q', u.mem_read(_ena, 8))[0]:
                                u.reg_write(_rid, struct.unpack('<Q', u.mem_read(_sa, 8))[0])
                        uc.hook_add(uc_mod.UC_HOOK_CODE, _post_cnt, begin=pc + 4, end=pc + 4)
                    elif ctr_val_addr and op_base == 0xD53B0020 and rt < 31:
                        # ARMv8 MRS Xt, CTR_EL0 override when g_uc_ctr_val != 0
                        reg_id = getattr(a64, f'UC_ARM64_REG_X{rt}')
                        def _post_ctr(u, address, size, ud, _rid=reg_id, _cva=ctr_val_addr):
                            cv = struct.unpack('<Q', u.mem_read(_cva, 8))[0]
                            if cv:
                                u.reg_write(_rid, cv)
                        uc.hook_add(uc_mod.UC_HOOK_CODE, _post_ctr, begin=pc + 4, end=pc + 4)
                    elif op_base == 0xD50B7B20 and rt < 31:
                        # ARMv8 DC CVAU, Xt: hardware raises Data Abort translation fault if VA is unmapped!
                        reg_id = getattr(a64, f'UC_ARM64_REG_X{rt}')
                        def _on_dc_cvau(u, address, size, ud, _rid=reg_id):
                            va = u.reg_read(_rid)
                            try:
                                u.mem_read(va, 1)
                            except Exception:
                                unmapped_err.append(f'{name} DC CVAU translation fault on unmapped VA {hex(va)} at pc={hex(address)}')
                                u.emu_stop()
                        uc.hook_add(uc_mod.UC_HOOK_CODE, _on_dc_cvau, begin=pc, end=pc)

            smap = dict(stub_addrs or {})
            mapped_pgs: set[int] = set()
            for r_base, r_len in (extra_map_ranges or []):
                rb = r_base & ~0xFFF
                rl = (r_len + 0xFFF) & ~0xFFF
                uc.mem_map(rb, rl)
                for pgo in range(0, rl, 0x1000):
                    mapped_pgs.add(rb + pgo)
            for raw_pg in (extra_map_pages or []):
                pg = raw_pg & ~0xFFF
                if pg not in mapped_pgs and not (CODE_BASE <= pg < CODE_BASE + CODE_SIZE) and not (HEAP_BASE <= pg < HEAP_BASE + HEAP_SIZE):
                    mapped_pgs.add(pg)
                    uc.mem_map(pg, 0x1000)
            for addr, sym_or_zero in list(smap.items()):
                pg = addr & ~0xFFF
                if pg not in mapped_pgs and not (CODE_BASE <= pg < CODE_BASE + CODE_SIZE):
                    mapped_pgs.add(pg)
                    uc.mem_map(pg, 0x1000)
                uc.mem_write(addr, struct.pack('<I', 0xD4200020))

            def _on_intr(u, intno, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                if pc == HALT_ADDR:
                    u.emu_stop()
                    return
                if pc in smap:
                    tgt = smap[pc]
                    if tgt:
                        u.reg_write(a64.UC_ARM64_REG_PC, tgt)
                    else:
                        u.reg_write(a64.UC_ARM64_REG_X0, 0)
                        u.reg_write(a64.UC_ARM64_REG_PC, u.reg_read(a64.UC_ARM64_REG_LR))
                    return
                esr = u.reg_read(a64.UC_ARM64_REG_ESR_EL1)
                far = u.reg_read(a64.UC_ARM64_REG_FAR_EL1)
                raise RuntimeError(f'{name} unexpected trap int={intno} pc={hex(pc)} esr={hex(esr)} far={hex(far)}')

            uc.hook_add(uc_mod.UC_HOOK_INTR, _on_intr)
            unmapped_err: list[str] = []
            def _on_unmapped(u, access, addr, size, val, ud):
                pc = u.reg_read(a64.UC_ARM64_REG_PC)
                lr = u.reg_read(a64.UC_ARM64_REG_LR)
                sp = u.reg_read(a64.UC_ARM64_REG_SP)
                best_s, best_d = '?', 1 << 60
                best_ls, best_ld = '?', 1 << 60
                for sn, sa in syms.items():
                    if sa <= pc and pc - sa < best_d:
                        best_s, best_d = sn, pc - sa
                    if sa <= lr and lr - sa < best_ld:
                        best_ls, best_ld = sn, lr - sa
                unmapped_err.append(
                    f'{name} unmapped access={access} addr={hex(addr)} size={size} val={hex(val)} '
                    f'pc={hex(pc)} ({best_s}+{hex(best_d)}) lr={hex(lr)} ({best_ls}+{hex(best_ld)}) sp={hex(sp)}'
                )
                return False
            uc.hook_add(uc_mod.UC_HOOK_MEM_UNMAPPED, _on_unmapped)
            uc.reg_write(a64.UC_ARM64_REG_SP, STACK_BASE + STACK_SIZE - 128)
            uc.reg_write(a64.UC_ARM64_REG_LR, HALT_ADDR)
            try:
                uc.emu_start(syms[entry_sym], HALT_ADDR)
            except Exception as exc:
                if unmapped_err:
                    raise RuntimeError(unmapped_err[0]) from exc
                raise
            if unmapped_err:
                raise RuntimeError(unmapped_err[0])
            return uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF

        base_a64_flags = [
            '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
            '-Wall', '-Wextra', '-Werror',
            '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
            '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
            '-ffunction-sections', '-fdata-sections',
        ]

        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='w4_t08_') as tmp:
            td = Path(tmp)

            # --- Sub-driver 8A: src/card_port_install.c + src/card_port_xip.c (empty/unaligned MMU root -> FX_CAPABILITY)
            #                    + src/card_boot_entry.c (AArch64 Unicorn zero-hit elimination!) ---
            td_a = td / 'sub_a'
            td_a.mkdir()
            (td_a / 'card_boot_profile.h').write_text(
                '#ifndef FX_CARD_BOOT_PROFILE_H\n'
                '#define FX_CARD_BOOT_PROFILE_H\n'
                '#include <stdint.h>\n'
                '#include "fenestra_card_payload.h"\n'
                'extern uint8_t g_boot_ctrl[4096];\n'
                'extern uint8_t g_boot_mmu_box[512];\n'
                'extern uint8_t fx_boot_application_sha[32];\n'
                '#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_boot_ctrl)\n'
                '#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_boot_ctrl)\n'
                '#define FX_BOOT_MMU_CONTEXT ((uintptr_t)g_boot_mmu_box)\n'
                '#define FX_BOOT_DDR_MIN UINT64_C(0x50000000)\n'
                '#define FX_BOOT_DDR_MAX UINT64_C(0x52000000)\n'
                '#define FX_BOOT_DRIVE \'A\'\n'
                '#define FX_BOOT_TARGET "P_TEST"\n'
                '#define FX_BOOT_TASK_CREATE ((uintptr_t)0x40001000u)\n'
                '#define FX_BOOT_TASK_RESUME ((uintptr_t)0x40001004u)\n'
                '#define FX_BOOT_UNMAP ((uintptr_t)0x52002000u)\n'
                '#define FX_BOOT_MAP ((uintptr_t)0x40002004u)\n'
                '#define FX_BOOT_INVALIDATE_ALL ((uintptr_t)0x40002008u)\n'
                '#define FX_BOOT_CTX_MAP ((uintptr_t)0x4000200cu)\n'
                '#define FX_BOOT_CTX_UNMAP ((uintptr_t)0x40002010u)\n'
                '#define FX_BOOT_CTX_PROTECT ((uintptr_t)0x40002014u)\n'
                '#define FX_BOOT_SHUTDOWN 1u\n'
                '#define FX_BOOT_CARD_MOUNT 2u\n'
                '#define FX_BOOT_CREATE_2ND 3u\n'
                '#define FX_BOOT_INIT_2ND 4u\n'
                '#define FX_BOOT_ALL_APP_READY 5u\n'
                '#define FX_BOOT_APP_READY_SYNC 6u\n'
                '#define FX_BOOT_APP_READY 7u\n'
                '#endif\n',
                encoding='utf-8',
                newline='\n',
            )
            drv_a = td_a / 'drv_a.c'
            drv_a.write_text(
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include "fenestra_memory.h"\n'
                '#include "fenestra_port_services.h"\n'
                '#include "card_boot_profile.h"\n'
                '#include "card_boot_native.h"\n'
                '#include "fenestra_mmu_context.h"\n'
                'uint8_t g_boot_ctrl[4096] __attribute__((aligned(4096)));\n'
                'uint8_t g_alt_ctrl[4096] __attribute__((aligned(4096)));\n'
                'uint64_t g_alias_slot;\n'
                'volatile uint64_t g_uc_par_va_match = 0u;\n'
                'volatile uint64_t g_uc_par_val = 0u;\n'
                'volatile uint64_t g_uc_ro_va = 0u;\n'
                'volatile uint64_t g_uc_ctr_val = 0u;\n'
                'uint8_t g_boot_mmu_box[512] __attribute__((aligned(64)));\n'
                'uint8_t fx_boot_application_sha[32];\n'
                '_Atomic uint32_t fx_card_port_phase = 0u;\n'
                'static uint8_t g_veneer_arena[4096] __attribute__((aligned(4096)));\n'
                'static uint8_t g_scratch_pool[65536] __attribute__((aligned(64)));\n'
                'static uint32_t g_scratch_off = 0u, g_alloc_non_ddr = 0u, g_free_a_calls = 0u;\n'
                'static void *stub_a_alloc(uint32_t b, uint32_t f) {\n'
                '    (void)f;\n'
                '    if (g_alloc_non_ddr && (b == 2u * FX_BOOT_PAGE - 1u || b == 3u * FX_BOOT_PAGE - 1u)) return (void *)(uintptr_t)0x52100000ULL;\n'
                '    uint32_t a = (b + 63u) & ~63u;\n'
                '    if (!a) a = 64u; if (g_scratch_off + a > sizeof(g_scratch_pool)) return 0;\n'
                '    void *p = g_scratch_pool + g_scratch_off; g_scratch_off += a; return p;\n'
                '}\n'
                'static void stub_a_free(void *p) { if (p == (void *)(uintptr_t)0x52100000ULL) ++g_free_a_calls; }\n'
                'static uint32_t stub_a_drv_idx(const char *s) { (void)s; return 8u; }\n'
                'static uint32_t stub_a_drv_st(uint32_t d) { (void)d; return 0u; }\n'
                'static FxResult boot_copy_ok(uint32_t off, const void *src, uint32_t n) {\n'
                '    if (off + n > sizeof(g_veneer_arena)) return FX_BOUNDS;\n'
                '    memcpy(g_veneer_arena + off, src, n); return FX_OK;\n'
                '}\n'
                'static const FxPortRoute g_routes_a[1] = {\n'
                '    {0x50000000ULL, 0x52002000u, 0xd503201fu, 0u, 0u},\n'
                '};\n'
                'static const FxPortRoute g_routes_a2[1] = {\n'
                '    {0x51810ffcULL, 0x51810ffcULL, 0xd503201fu, 0u, 0u},\n'
                '};\n'
                'static const FxPortRoute g_routes_a3[1] = {\n'
                '    {0x51831000ULL, 0x51831000ULL, 0xd503201fu, 0u, 0u},\n'
                '};\n'
                'static const FxPortRoute g_routes_a4[2] = {\n'
                '    {0x50000000ULL, 0x52004000u, 0xd503201fu, 0u, 0u},\n'
                '    {0x50000000ULL, 0x52005000u, 0xd503201fu, 0u, 0u},\n'
                '};\n'
                'static int32_t stub_a_mmu_ok(void) { g_uc_par_va_match = 0u; return 0; }\n'
                'static int32_t stub_a_mmu_attr(uint64_t va, uint32_t *out) { (void)va; if (out) *out = 0x100u; return 0; }\n'
                'static FxPortInstallSpec g_inst_a;\n'
                'static const FxPortServicesV4 g_svc_a = {\n'
                '    .abi = FX_PORT_SERVICES_ABI,\n'
                '    .bytes = (uint32_t)sizeof(FxPortServicesV4),\n'
                '    .install = &g_inst_a,\n'
                '};\n'
                'const FxPortServicesV4 *fx_core_services(void) { return &g_svc_a; }\n'
                'FxResult fx_port_card_port_attach(void) { return FX_OK; }\n'
                'uint64_t fx_card_boot_original(void *m, uint32_t s) { (void)m; (void)s; return 0x77u; }\n'
                'int fx_card_boot_control_ready(void) { return 1; }\n'
                'uintptr_t fx_card_boot_select_alias(void) { return (uintptr_t)g_boot_ctrl; }\n'
                'uintptr_t fx_card_boot_active_alias(void) { return (uintptr_t)g_boot_ctrl; }\n'
                'FxResult fx_card_boot_protect_rx(uintptr_t b, uint32_t rx, uint32_t rw) { (void)b; (void)rx; (void)rw; return FX_OK; }\n'
                'FxResult fx_card_pie_relocate(uint8_t *im, uint32_t fd, uint64_t rb, const void *r, uint32_t c) { (void)im; (void)fd; (void)rb; (void)r; (void)c; return FX_OK; }\n'
                'FxResult fx_card_boot_ensure_ddr(uintptr_t a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; return FX_CAPABILITY; }\n'
                'FxResult fx_card_boot_ensure_ddr_copy(uintptr_t a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; return FX_CAPABILITY; }\n'
                'FxResult fx_card_boot_ensure_ddr_data(uintptr_t a, uint32_t b, uint32_t e, const void *d, uint32_t n) { (void)a; (void)b; (void)e; (void)d; (void)n; return FX_OK; }\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'int fx_card_boot_alias_live(uintptr_t a, uintptr_t b) { (void)a; (void)b; return 1; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_map_alias_raw(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t a) { (void)a; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias_raw(uintptr_t a) { (void)a; return FX_OK; }\n'
                'void fx_card_boot_invalidate_tlb(void) {}\n'
                'void fx_card_boot_clean(uintptr_t a, uint32_t b) { (void)a; (void)b; }\n'
                'void fx_card_boot_sync_instructions(void) {}\n'
                'FxCardMountState fx_card_boot_mount_state(void *c) { (void)c; return FX_CARD_MOUNT_FAILED; }\n'
                'uint64_t fx_card_boot_clock_ms(void *c) { (void)c; return 0u; }\n'
                'void *fx_card_boot_allocate(void *c, uint32_t n) { (void)c; (void)n; return 0; }\n'
                'void fx_card_boot_release(void *c, void *p) { (void)c; (void)p; }\n'
                'int32_t fx_card_boot_open(void *c, const char *p, uint32_t m) { (void)c; (void)p; (void)m; return -1; }\n'
                'uint32_t fx_card_boot_read_native(void *c, int32_t f, void *b, uint32_t m, uint32_t *a) { (void)c; (void)f; (void)b; (void)m; (void)a; return 1u; }\n'
                'uint32_t fx_card_boot_close(void *c, int32_t f) { (void)c; (void)f; return 0u; }\n'
                'FxResult fx_card_boot_read(const FxCardBootIO *io, const char *p, uint32_t mn, uint32_t mx, uint32_t mms, uint32_t lms, FxResult (*cb)(void *, const void *, uint32_t), void *ctx) {\n'
                '    (void)io; (void)p; (void)mn; (void)mx; (void)mms; (void)lms; (void)cb; (void)ctx; return FX_EMPTY;\n'
                '}\n'
                'FxResult fx_card_payload_parse(const void *d, uint32_t b, uint32_t c, FxCardPayloadHeader *h) {\n'
                '    (void)d; (void)b; (void)c; (void)h; return FX_EMPTY;\n'
                '}\n'
                'FxResult fx_card_boot_wait_ms(void *c, uint32_t ms) { (void)c; (void)ms; return FX_OK; }\n'
                'FxResult fx_port_card_attach(void) { return FX_OK; }\n'
                'uint64_t fx_card_boot_dispatch(void *message, uint32_t sync);\n'
                'FxResult fx_card_port_install(const FxCardPayloadBoot *boot);\n'
                'uint32_t drv_boot_and_cpi(void) {\n'
                '    /* 1. Exercise real src/card_boot_entry.c in AArch64 Unicorn EL1! */\n'
                '    memset(g_boot_ctrl, 0, sizeof(g_boot_ctrl));\n'
                '    uint8_t msg[64]; memset(msg, 0, sizeof(msg));\n'
                '    uint32_t ev = FX_BOOT_SHUTDOWN; memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_card_boot_dispatch(msg, 0u) != 0x77u) return 1u;\n'
                '    ev = FX_BOOT_APP_READY; memcpy(msg + 32u, &ev, 4u);\n'
                '    if (fx_card_boot_dispatch(msg, 0u) != 0x77u) return 2u;\n'
                '    /* 2. card_port_install.c + card_port_xip.c: route 0 targets 0x52002000 (outside [DDR_MIN, DDR_MAX),\n'
                '     *    matches boot_unmap), and g_boot_mmu_box has root == 0 -> xip_precheck_roots MUST return FX_CAPABILITY! */\n'
                '    *(volatile uint32_t *)(uintptr_t)0x52002000ULL = 0xd503201fu;\n'
                '    memset(g_boot_ctrl, 0, sizeof(g_boot_ctrl));\n'
                '    memset(g_boot_mmu_box, 0, sizeof(g_boot_mmu_box));\n'
                '    g_inst_a = (FxPortInstallSpec){\n'
                '        .routes = g_routes_a, .route_count = 1u, .phase_word = &fx_card_port_phase,\n'
                '        .ddr_min = FX_BOOT_DDR_MIN, .ddr_max = FX_BOOT_DDR_MAX,\n'
                '        .control_address = (uintptr_t)g_boot_ctrl, .alias_address = (uintptr_t)g_boot_ctrl,\n'
                '        .mmu_context = (uintptr_t)g_boot_mmu_box,\n'
                '        .boot_unmap = 0x52002000ULL, .boot_map = 0x40002004ULL, .invalidate_all = 0x40002008ULL,\n'
                '        .heap_allocate = (uintptr_t)stub_a_alloc, .heap_release = (uintptr_t)stub_a_free,\n'
                '        .boot_drive = \'A\',\n'
                '    };\n'
                '    __asm__ volatile("msr tcr_el1, %0; msr mair_el1, %1; isb" ::\n'
                '                     "r"(UINT64_C(0x200803519)), "r"(UINT64_C(0xff)));\n'
                '    FxCardPayloadBoot boot = {0};\n'
                '    boot.bytes = (uint32_t)sizeof(boot);\n'
                '    boot.capacity = (uint32_t)sizeof(g_veneer_arena);\n'
                '    boot.arena_address = (uintptr_t)g_veneer_arena;\n'
                '    boot.alias_address = (uintptr_t)g_boot_ctrl;\n'
                '    boot.copy = boot_copy_ok;\n'
                '    FxResult rc = fx_card_port_install(&boot);\n'
                '    if (rc != FX_CAPABILITY) return 3u;\n'
                '    /* 3. AM125 (card_port_install.c:77 != -> ==): op_active_alias MUST load *alias_slot_address when control_address is in DDR! */\n'
                '    memset(g_boot_ctrl, 0, sizeof(g_boot_ctrl));\n'
                '    memset(g_alt_ctrl, 0, sizeof(g_alt_ctrl));\n'
                '    g_alias_slot = (uintptr_t)g_alt_ctrl;\n'
                '    g_inst_a.alias_slot_address = (uintptr_t)&g_alias_slot;\n'
                '    g_uc_par_va_match = (uintptr_t)g_alt_ctrl;\n'
                '    g_uc_par_val = (UINT64_C(0xff) << 56) | ((uintptr_t)g_boot_ctrl & ~UINT64_C(0xfff));\n'
                '    extern FxResult fx_card_port_attach(void);\n'
                '    if (fx_card_port_attach() != FX_OK) return 4u;\n'
                '    uint32_t alt_gate = 0u;\n'
                '    memcpy(&alt_gate, g_alt_ctrl + 4u, 4u);\n'
                '    if ((alt_gate & FX_BOOT_GATE_ATTACHED) == 0u) return 5u; /* kills AM125! */\n'
                '    g_uc_par_va_match = 0u; g_inst_a.alias_slot_address = 0u;\n'
                '    /* 4. AM124 (card_port_install.c:37 p < end -> p <= end in op_clean): DDR route at 0x51810ffc -> alias 0x51800ffc (end=0x51801000 UNMAPPED)! */\n'
                '    memset((void *)(uintptr_t)0x517f0000ULL, 0, 0x1000u);\n'
                '    memset((void *)(uintptr_t)0x51800000ULL, 0, 0x1000u);\n'
                '    memset((void *)(uintptr_t)0x51810000ULL, 0, 0x1000u);\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51810ffcULL = 0xd503201fu;\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51800ffcULL = 0xd503201fu;\n'
                '    g_uc_ro_va = 0x51810000ULL;\n'
                '    g_uc_par_va_match = 0x51800000ULL;\n'
                '    g_uc_par_val = 1u;\n'
                '    g_inst_a.routes = g_routes_a2;\n'
                '    ((FxNativeMmuContext *)g_boot_mmu_box)->root = 0x517f0000ULL;\n'
                '    g_inst_a.control_address = 0x517f0000ULL;\n'
                '    g_inst_a.alias_address = 0x517f0000ULL;\n'
                '    boot.alias_address = 0x517f0000ULL;\n'
                '    g_inst_a.boot_map = (uintptr_t)stub_a_mmu_ok;\n'
                '    g_inst_a.boot_unmap = (uintptr_t)stub_a_mmu_ok;\n'
                '    g_inst_a.boot_attributes = (uintptr_t)stub_a_mmu_attr;\n'
                '    g_inst_a.invalidate_all = (uintptr_t)stub_a_mmu_ok;\n'
                '    /* AM668 (L352 veneer_bytes > boot->capacity -> >=): exact capacity = 24u (1 * FX_VENEER_BYTES) MUST succeed! */\n'
                '    boot.capacity = 24u;\n'
                '    rc = fx_card_port_install(&boot);\n'
                '    if (rc != FX_OK) return 100u + (uint32_t)rc;\n'
                '    /* 5. AM660 (L37 alias & ~(line - 1u) -> ~(line - 0u)): CTR_EL0 DminLine=10 (line=4096), alias=0x51821000 MAPPED, 0x51820000 UNMAPPED! */\n'
                '    g_scratch_off = 0u;\n'
                '    atomic_store(&fx_card_port_phase, 0u);\n'
                '    memset((void *)(uintptr_t)0x51811000ULL, 0, 0x1000u);\n'
                '    memset((void *)(uintptr_t)0x51821000ULL, 0, 0x1000u);\n'
                '    memset((void *)(uintptr_t)0x51831000ULL, 0, 0x1000u);\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51831000ULL = 0xd503201fu;\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51821000ULL = 0xd503201fu;\n'
                '    g_uc_ro_va = 0x51831000ULL;\n'
                '    g_uc_par_va_match = 0x51821000ULL; g_uc_par_val = 1u;\n'
                '    g_uc_ctr_val = (UINT64_C(10) << 16);\n'
                '    g_inst_a.routes = g_routes_a3;\n'
                '    g_inst_a.control_address = 0x51811000ULL; g_inst_a.alias_address = 0x51811000ULL; boot.alias_address = 0x51811000ULL;\n'
                '    rc = fx_card_port_install(&boot);\n'
                '    g_uc_ctr_val = 0u;\n'
                '    if (rc != FX_OK) return 120u + (uint32_t)rc;\n'
                '    /* 6. AM665 (L136 root==0 return -1 -> -0): DDR route with root==0 MUST return FX_CAPABILITY (not FX_OK)! */\n'
                '    g_scratch_off = 0u;\n'
                '    atomic_store(&fx_card_port_phase, 0u);\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51831000ULL = 0xd503201fu;\n'
                '    *(volatile uint32_t *)(uintptr_t)0x51821000ULL = 0xd503201fu;\n'
                '    g_uc_ro_va = 0x51831000ULL; g_uc_par_va_match = 0x51821000ULL; g_uc_par_val = 1u;\n'
                '    ((FxNativeMmuContext *)g_boot_mmu_box)->root = 0u;\n'
                '    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 140u;\n'
                '    ((FxNativeMmuContext *)g_boot_mmu_box)->root = 0x517f0000ULL;\n'
                '    /* 7. AM662 & AM672 (L223 op_free(spec, raw); return FX_CAPABILITY;): 2 non-DDR routes with non-DDR alloc -> stops at 1st (g_free_a_calls == 1, NOT 2)! */\n'
                '    g_scratch_off = 0u; g_free_a_calls = 0u; g_alloc_non_ddr = 1u;\n'
                '    atomic_store(&fx_card_port_phase, 0u);\n'
                '    *(volatile uint32_t *)(uintptr_t)0x52004000ULL = 0xd503201fu;\n'
                '    *(volatile uint32_t *)(uintptr_t)0x52005000ULL = 0xd503201fu;\n'
                '    g_uc_ro_va = 0u; g_uc_par_va_match = 0u;\n'
                '    g_inst_a.routes = g_routes_a4; g_inst_a.route_count = 2u; boot.capacity = 48u;\n'
                '    rc = fx_card_port_install(&boot);\n'
                '    g_alloc_non_ddr = 0u; g_inst_a.route_count = 1u;\n'
                '    if (rc != FX_CAPABILITY) return 150u + (uint32_t)rc;\n'
                '    if (g_free_a_calls != 1u) return 160u + g_free_a_calls;\n'
                '    /* 8. AM670 (L93 (drive & 0x80000000) || drive > max_idx -> &&): drive=8 > max_idx=7 MUST be INST_MOUNT_PENDING (not mounted)! */\n'
                '    g_inst_a.drive_index = (uintptr_t)stub_a_drv_idx;\n'
                '    g_inst_a.drive_status = (uintptr_t)stub_a_drv_st;\n'
                '    g_inst_a.max_drive_index = 7u;\n'
                '    extern int fx_card_port_card_mounted(void);\n'
                '    if (fx_card_port_card_mounted() != 0) return 170u;\n'
                '    return 0u;\n'
                '}\n',
                encoding='utf-8',
                newline='\n',
            )
            objs_a = _compile_a64_objects(
                clang,
                td_a,
                [
                    drv_a,
                    ROOT / 'src' / 'card_boot_entry.c',
                    ROOT / 'src' / 'card_port_install.c',
                    ROOT / 'src' / 'card_port_xip.c',
                    ROOT / 'src' / 'native_mmu_engine.c',
                    ROOT / 'src' / 'mmu_geometry.c',
                    ROOT / 'src' / 'memory.c',
                ],
                [
                    *base_a64_flags,
                    '-DFX_FREESTANDING=1',
                    '-I', str(td_a),
                    '-I', str(ROOT / 'include'),
                    '-I', str(ROOT / 'src'),
                ],
                prefix='oa',
            )
            rc_a = _run_elf(
                td_a, 'sub_a', objs_a, 'drv_boot_and_cpi',
                ['g_uc_par_va_match', 'g_uc_par_val', 'g_uc_ro_va', 'g_uc_ctr_val'],
                stub_addrs={0x40001000: 0, 0x40001004: 0},
                extra_map_ranges=[(0x517f0000, 0x1000), (0x51800000, 0x1000), (0x51810000, 0x2000), (0x51821000, 0x1000), (0x51831000, 0x1000)],
                attach_at=True,
            )
            self.assertEqual(rc_a, 0, f'sub_a failed at step {rc_a}')

            # --- Sub-driver 8B: Non-FX_CARD_PORT_INPUTS port_state.c (L379) + port_module_session.c (AM700 L173)! ---
            td_b = td / 'sub_b'
            td_b.mkdir()
            sym_mod._write_profile_headers(td_b, ROOT, 'zr-c110')
            drv_b = td_b / 'drv_b.c'
            drv_b.write_text(
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include "fenestra_memory.h"\n'
                '#include "fenestra_sha256.h"\n'
                '#include "platform_port_profile.h"\n'
                '#include "port_state.h"\n'
                '#include "port_worker.h"\n'
                '#include "port_common.h"\n'
                'static int g_rt_rel = 0, g_port_rel = 0;\n'
                'static FxPortState *g_heap_s = 0;\n'
                'static uint8_t g_s_box[sizeof(FxPortState) + 64] __attribute__((aligned(64)));\n'
                'void *stub_b_alloc(uint32_t b, uint32_t f) { (void)b; (void)f; g_heap_s = (FxPortState *)g_s_box; return g_heap_s; }\n'
                'void stub_b_free(void *p) { if (p == g_heap_s) ++g_port_rel; }\n'
                'FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *owned) {\n'
                '    (void)s; if (owned) *owned = 1; return (FxCoreRuntime *)(uintptr_t)0x52001000ULL;\n'
                '}\n'
                'void fx_core_runtime_release(FxCoreRuntime *rt) { if (rt) ++g_rt_rel; }\n'
                'static FxStartupService g_b_st; static FxStartupFiles g_b_sf;\n'
                'void *fx_core_subsys(FxCoreRuntime *rt, uint32_t k) { (void)rt; if (k == FX_CORE_SUB_STARTUP) return &g_b_st; if (k == FX_CORE_SUB_STARTUP_FILES) return &g_b_sf; return 0; }\n'
                'FxModuleBus *fx_core_module_bus(void) { return 0; }\n'
                'FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }\n'
                'uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_RUNNING; }\n'
                'const char *fx_resident_identity(const FxResident *r) { (void)r; return "res_ok"; }\n'
                'int fx_resident_request_stop_edge(FxResident *r, uint32_t f) { (void)r; (void)f; return 1; }\n'
                'void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }\n'
                'const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return "wk"; }\n'
                'uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }\n'
                'void fx_observation_init(FxObservation *o) { (void)o; }\n'
                'void fx_startup_service_init(FxStartupService *s, uint32_t id, FxStartupBackend b) { (void)s; (void)id; (void)b; }\n'
                'FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *sf) { (void)io; (void)sf; return FX_OK; }\n'
                'FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; return (FxFileObserver){0}; }\n'
                'FxResult fx_text_regions_add(FxTextRegions *tr, FxTextRegion *r, const void *p, size_t n) {\n'
                '    (void)tr; (void)r; (void)p; (void)n; return FX_OK;\n'
                '}\n'
                'void fx_port_ptp_init(FxPtp *p) { (void)p; }\n'
                'const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return 0; }\n'
                'void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m; (void)b; }\n'
                'void fx_worker_wait_signal(void *w) { (void)w; }\n'
                'FxResult fx_native_apps_flush_native(void) { return FX_OK; }\n'
                'FxResult fx_native_ui_flush_owner(FxPlatformOwner *o) { (void)o; return FX_OK; }\n'
                'FxResult fx_port_start_modules(void *c) { (void)c; return FX_OK; }\n'
                'FxResult fx_port_startup_health(void *c) { (void)c; return FX_OK; }\n'
                'FxResult fx_port_startup_stop(void *c, uint32_t e) { (void)c; (void)e; return FX_OK; }\n'
                'uint64_t fx_port_startup_token(void *c) { (void)c; return 1u; }\n'
                'const FxNativeDisplayProfile fx_native_display_profile = {0};\n'
                'const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};\n'
                'const FxNativeFontProfile fx_port_font_profile = {0};\n'
                'const FxNativePtpProfile fx_native_ptp_profile = {0};\n'
                'const FxNativeLinuxProfile fx_native_linux_profile = {0};\n'
                'const FxNativeRtosProfile fx_native_rtos_profile = {0};\n'
                'static const FxPortHal g_b_hal = {.menu = {.state_magic = 0x5A523131u}};\n'
                'FX_PORT_DEFINE_BOARD_PROFILE(g_b_board, "Test", "Copyright", 0);\n'
                'const FxPortServicesV4 fx_port_services = {\n'
                '    .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4),\n'
                '    .hal = &g_b_hal, .board = &g_b_board,\n'
                '};\n'
                'const FxPortServicesV4 *fx_core_services(void) { return &fx_port_services; }\n'
                '__attribute__((section(".text.tramp"), aligned(4096))) const uint8_t fx_port_user_return[4096] = {0xc0, 0x03, 0x5f, 0xd6};\n'
                'static uintptr_t g_b_priv_root = 0u, g_b_user_root = 0u;\n'
                'void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {\n'
                '    *el = 4u; *sctlr = 1u; *ttbr0 = g_b_priv_root; *tcr = 25u | (UINT64_C(1) << 23); *mair = 0xffu;\n'
                '}\n'
                'int fx_exec_test_translated(uint64_t va, uint64_t pa) { return va == pa; }\n'
                'int fx_port_private_call(uintptr_t root, int (*op)(FxPortExecContext *), FxPortExecContext *ctx) {\n'
                '    uintptr_t prev = g_b_priv_root; g_b_priv_root = root; int r = op ? op(ctx) : FX_OK; g_b_priv_root = prev; return r;\n'
                '}\n'
                'int fx_port_user_call(uintptr_t entry, const void *api, uintptr_t user_root, uintptr_t user_sp, FxPortExecContext *ctx) {\n'
                '    (void)entry; (void)api; (void)user_sp; (void)ctx; g_b_user_root = user_root; return 0;\n'
                '}\n'
                'static uint8_t g_b_wlm[256], g_b_sha[32];\n'
                'static uint32_t g_b_wlm_len = 0u, g_b_pos = 0u;\n'
                'static int32_t b_open(void *c, const char *p, uint32_t m) { (void)c; (void)p; (void)m; g_b_pos = 0u; return 1; }\n'
                'static uint32_t b_write(void *c, int32_t fd, const void *b, uint32_t n, uint32_t *d) { (void)c; (void)fd; (void)b; *d = n; return 0u; }\n'
                'static uint32_t b_read(void *c, int32_t fd, void *dst, uint32_t cap, uint32_t *got) {\n'
                '    (void)c; (void)fd;\n'
                '    uint32_t rem = g_b_pos < g_b_wlm_len ? g_b_wlm_len - g_b_pos : 0u;\n'
                '    uint32_t take = rem < cap ? rem : cap;\n'
                '    if (take) memcpy(dst, g_b_wlm + g_b_pos, take);\n'
                '    g_b_pos += take; *got = take; return 0u;\n'
                '}\n'
                'static uint32_t b_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }\n'
                'FxResult fx_port_card_files(FxTextFiles *f, FxPortCardScope *sc) { (void)sc; *f = (FxTextFiles){0, b_open, b_write, b_read, b_close}; return FX_OK; }\n'
                'static FxResult call_b_stack(uint8_t *ks, uint32_t kb, FxResult (*fn)(void *), void *arg) {\n'
                '    uintptr_t top = ((uintptr_t)ks + kb - 64u) & ~(uintptr_t)15u; FxResult r;\n'
                '    __asm__ volatile("mov x9, sp\\n mov sp, %2\\n stp x9, x30, [sp, #-16]!\\n mov x0, %3\\n blr %1\\n"\n'
                '                     "ldp x9, x30, [sp], #16\\n mov sp, x9\\n mov %w0, w0\\n"\n'
                '                     : "=r"(r) : "r"(fn), "r"(top), "r"(arg)\n'
                '                     : "x0","x1","x2","x3","x4","x5","x6","x7","x8","x9","x10","x11","x12","x13","x14","x15","x16","x17","memory");\n'
                '    return r;\n'
                '}\n'
                'typedef struct { FxPortModuleSession *s; uint32_t len; } BArgs;\n'
                'static FxResult b_do_load(void *p) {\n'
                '    BArgs *a = p; return fx_port_session_load(a->s, "A:\\\\FENESTRA\\\\b.wlm", "FENESTRA/b.wlm", a->len, g_b_sha, FX_SDK_CAPS);\n'
                '}\n'
                'static FxResult b_do_inv(void *p) { int out = -1; return fx_port_session_invoke(((BArgs *)p)->s, 50u, &out); }\n'
                'static uint64_t walk_l3_pte(uintptr_t root, uintptr_t va) {\n'
                '    const uint64_t *l1 = (const uint64_t *)root;\n'
                '    uint64_t e1 = l1[(va >> 30u) & 511u]; if ((e1 & 3u) != 3u) return 0u;\n'
                '    const uint64_t *l2 = (const uint64_t *)(uintptr_t)(e1 & UINT64_C(0x0000fffffffff000));\n'
                '    uint64_t e2 = l2[(va >> 21u) & 511u]; if ((e2 & 3u) != 3u) return 0u;\n'
                '    const uint64_t *l3 = (const uint64_t *)(uintptr_t)(e2 & UINT64_C(0x0000fffffffff000));\n'
                '    return l3[(va >> 12u) & 511u];\n'
                '}\n'
                '__attribute__((aligned(4096))) uint32_t drv_unanchored_release(void) {\n'
                '    FxPortState *s = (FxPortState *)stub_b_alloc(sizeof(FxPortState), 0u);\n'
                '    memset(s, 0, sizeof(*s));\n'
                '    s->runtime = (FxCoreRuntime *)(uintptr_t)0x52001000ULL;\n'
                '    fx_port_release_unanchored_state(s, 1);\n'
                '    if (g_rt_rel != 1 || g_port_rel != 1) return 10u;\n'
                '    /* AM736 (port_state.c:421 #else fx_port_release(s) -> (void)0): fail ensure_early_state -> MUST release s! */\n'
                '    if (fx_port_ensure_early_state() != 0) return 9u;\n'
                '    if (g_port_rel != 2) return 8u;\n'
                '    /* AM700 (port_module_session.c:173 non-FX_CARD_PORT_INPUTS va == trampoline -> !=): */\n'
                '    const uint8_t fw[32] = FX_PORT_TARGET_IDENTITY;\n'
                '    memset(g_b_wlm, 0, sizeof(g_b_wlm));\n'
                '    uint32_t ver = 2u, h = 128u, tot = 176u, abi = FX_ABI, isa = FX_ISA_AARCH64, img = 4096u, segs = 1u, eabi = FX_MODULE_ENTRY_SERVICES;\n'
                '    memcpy(g_b_wlm, "FENESTRA", 8u); memcpy(g_b_wlm+8, &ver, 4); memcpy(g_b_wlm+12, &h, 4);\n'
                '    memcpy(g_b_wlm+16, &abi, 4); memcpy(g_b_wlm+20, &isa, 4); memcpy(g_b_wlm+24, fw, 32);\n'
                '    memcpy(g_b_wlm+88, &tot, 4); memcpy(g_b_wlm+92, &img, 4); memcpy(g_b_wlm+100, &segs, 4); memcpy(g_b_wlm+116, &eabi, 4);\n'
                '    uint32_t s0[6] = {0u, 160u, 16u, 16u, FX_READ | FX_EXECUTE, 16u}; memcpy(g_b_wlm+128, s0, 24);\n'
                '    uint32_t code[2] = {0x52800000u, 0xd65f03c0u}; memcpy(g_b_wlm+160, code, 8);\n'
                '    uint8_t bsha[32]; fx_sha256(g_b_wlm+128, tot-128u, bsha); memcpy(g_b_wlm+56, bsha, 32);\n'
                '    fx_sha256(g_b_wlm, tot, g_b_sha); g_b_wlm_len = tot;\n'
                '    FxExecLayout lay;\n'
                '    if (fx_port_session_layout(tot, 4096u, &lay) != FX_OK) return 11u;\n'
                '    uint32_t sb = lay.bytes + 4096u;\n'
                '    FxPortModuleSession *bsess = 0; FxPortSessionBuffers bbufs;\n'
                '    if (fx_port_session_init((void *)(uintptr_t)0x52100000ULL, sb, tot, 4096u, &bsess, &bbufs) != FX_OK) return 12u;\n'
                '    __asm__ volatile("msr tcr_el1, %0; msr mair_el1, %1; isb" :: "r"(UINT64_C(25)|(UINT64_C(1)<<23)), "r"(UINT64_C(0xff)));\n'
                '    BArgs ba = {bsess, tot};\n'
                '    if (call_b_stack(bbufs.kernel_stack, bbufs.stack_bytes, b_do_load, &ba) != FX_OK) return 13u;\n'
                '    FxModuleServices *api = (FxModuleServices *)bbufs.api;\n'
                '    memset(api, 0, sizeof(*api)); api->abi = FX_ABI; api->bytes = sizeof(*api);\n'
                '    if (call_b_stack(bbufs.kernel_stack, bbufs.stack_bytes, b_do_inv, &ba) != FX_OK || !g_b_user_root) return 14u;\n'
                '    uintptr_t va_tramp = (uintptr_t)fx_port_user_return & ~(uintptr_t)4095u;\n'
                '    uintptr_t va_drv = (uintptr_t)drv_unanchored_release & ~(uintptr_t)4095u;\n'
                '    if (va_tramp == va_drv) return 15u;\n'
                '    uint64_t pte_tramp = walk_l3_pte(g_b_user_root, va_tramp);\n'
                '    uint64_t pte_drv = walk_l3_pte(g_b_user_root, va_drv);\n'
                '    if (!(pte_tramp & (UINT64_C(1) << 6)) || (pte_drv & (UINT64_C(1) << 6))) return 16u; /* kills AM700 L173! */\n'
                '    return 0u;\n'
                '}\n',
                encoding='utf-8',
                newline='\n',
            )
            objs_b = _compile_a64_objects(
                clang,
                td_b,
                [
                    drv_b,
                    ROOT / 'src' / 'platform' / 'common' / 'port_state.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_exec_context.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_module_session.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_address_space.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_module_stage.c',
                    ROOT / 'src' / 'exec.c',
                    ROOT / 'src' / 'file_card.c',
                    ROOT / 'src' / 'card.c',
                    ROOT / 'src' / 'loader.c',
                    ROOT / 'src' / 'runtime.c',
                    ROOT / 'src' / 'accounting.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'module_load_buffer.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                [
                    *base_a64_flags,
                    '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_EXEC_UNIT_TEST=1',
                    '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                    '-I', str(td_b),
                    '-I', str(ROOT / 'include'),
                    '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'),
                ],
                prefix='ob',
            )
            # Resolve stub_b_alloc / stub_b_free addresses for FX_PORT_HEAP_ALLOCATE / RELEASE
            ld_b = td_b / 'pre_b.ld'
            ld_b.write_text(base_ld, encoding='ascii', newline='\n')
            elf_b_pre = td_b / 'pre_b.elf'
            lr_b = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_b), '--gc-sections',
                 '--undefined=drv_unanchored_release', '--undefined=stub_b_alloc', '--undefined=stub_b_free',
                 *objs_b, '-o', str(elf_b_pre)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(lr_b.returncode, 0, f'pre_b link failed:\n{lr_b.stderr}')
            syms_b: dict[str, int] = {}
            for ln in subprocess.check_output([nm, '--defined-only', str(elf_b_pre)], text=True).splitlines():
                ps = ln.split()
                if len(ps) >= 3:
                    syms_b[ps[2]] = int(ps[0], 16)
            prof_txt = (td_b / 'platform_port_profile.h').read_text(encoding='utf-8')
            smap_b: dict[int, int] = {}
            extra_pgs_b: list[int] = []
            for m in re.finditer(r'#define\s+(FX_PORT_[A-Z0-9_]+)\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)', prof_txt):
                k, hv = m.group(1), int(m.group(2), 16)
                if k == 'FX_PORT_HEAP_ALLOCATE':
                    smap_b[hv] = syms_b['stub_b_alloc']
                elif k == 'FX_PORT_HEAP_RELEASE':
                    smap_b[hv] = syms_b['stub_b_free']
                elif k == 'FX_PORT_PAGE_ROOTS':
                    extra_pgs_b.append(hv)
            rc_b = _run_elf(
                td_b, 'sub_b', objs_b, 'drv_unanchored_release',
                ['stub_b_alloc', 'stub_b_free'],
                stub_addrs=smap_b,
                extra_map_pages=extra_pgs_b,
            )
            self.assertEqual(rc_b, 0, f'sub_b failed at step {rc_b}')

            # --- Sub-driver 8C: Full FX_CARD_PORT_INPUTS=1 closure across
            #     port_state.c, port_nvm_guard_glue.c, port_module_session.c, port_module_worker.c,
            #     port_menu_ui.c, and port_loader.c! ---
            td_c = td / 'sub_c'
            td_c.mkdir()
            sym_mod._write_profile_headers(td_c, ROOT, 'zr-c110')
            (td_c / 'card_port_generated_data.h').write_text(
                '#ifndef FX_CARD_PORT_GENERATED_DATA_H\n'
                '#define FX_CARD_PORT_GENERATED_DATA_H\n'
                '#include "platform_port_profile.h"\n'
                '#include "fenestra_nvm_virtual.h"\n'
                '#define FX_PORT_NVM_MASKS { UINT64_C(0x3) }\n'
                '#define FX_PORT_NVM_REPLAY_SPECS { { 0u, 4u, 0x52008000ULL } }\n'
                '#define FX_PORT_NVM_RAM_LO UINT64_C(0x52000000)\n'
                '#define FX_PORT_NVM_RAM_HI UINT64_C(0x53000000)\n'
                '#define FX_PORT_NVM_ALLOC FX_PORT_HEAP_ALLOCATE\n'
                '#define FX_PORT_NVM_RELEASE FX_PORT_HEAP_RELEASE\n'
                '#define FX_PORT_NVM_OPEN FX_PORT_CARD_OPEN\n'
                '#define FX_PORT_NVM_READ FX_PORT_CARD_READ\n'
                '#define FX_PORT_NVM_WRITE FX_PORT_CARD_WRITE\n'
                '#define FX_PORT_NVM_CLOSE FX_PORT_CARD_CLOSE\n'
                '#define FX_PORT_NVM_UNLINK FX_PORT_CARD_UNLINK\n'
                '#define FX_PORT_NVM_MKDIR UINT64_C(0x40009900)\n'
                '#define FX_PORT_NVM_TASK_DELAY FX_PORT_TASK_DELAY\n'
                '#define FX_PORT_NVM_BOOT_DRIVE \'A\'\n'
                '#define FX_PORT_NVM_TAG6 "A1B2C3"\n'
                '#define FX_PORT_NVM_TARGET_SHA {0x11, 0x22, 0x33, 0x44}\n'
                '#define FX_PORT_SF_MEDIA_DIRS { "DCIM" }\n'
                '#define FX_PORT_SF_ALLOC FX_PORT_HEAP_ALLOCATE\n'
                '#define FX_PORT_SF_RELEASE FX_PORT_HEAP_RELEASE\n'
                '#define FX_PORT_SF_DIR_OPEN FX_PORT_CARD_DIR_OPEN\n'
                '#define FX_PORT_SF_DIR_NEXT FX_PORT_CARD_DIR_NEXT\n'
                '#define FX_PORT_SF_DIR_CLOSE FX_PORT_CARD_DIR_CLOSE\n'
                '#define FX_PORT_SF_UNLINK FX_PORT_CARD_UNLINK\n'
                '#define FX_PORT_SF_RMDIR UINT64_C(0x40009904)\n'
                '#define FX_PORT_SF_MKDIR UINT64_C(0x40009900)\n'
                '#define FX_PORT_SF_SETATTR UINT64_C(0x40009908)\n'
                '#define FX_PORT_SF_BOOT_DRIVE \'A\'\n'
                '#endif\n',
                encoding='utf-8',
                newline='\n',
            )
            drv_c = td_c / 'drv_c.c'
            drv_c.write_text(
                r'''
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include "fenestra_memory.h"

#include "port_state.h"
#include "port_common.h"
#include "port_worker.h"
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_mmu_context.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_sha256.h"
#include "card_port_generated_data.h"

int fx_card_port_nvm_on_latch(void);
int fx_card_port_nvm_poll(uint64_t now_ms, int force_all);
int fx_card_port_nvm_clear(void);
uint32_t fx_card_port_nvm_status(int clearing);
int fx_card_port_nvm_should_block(uint32_t block_id);
int fx_card_port_nvm_write_schema(uint32_t block_id, const void *desc);
int fx_card_port_nvm_write_block(uint32_t block_id, const void *buf, uint32_t bytes);
int fx_card_port_nvm_erase_block(uint32_t block_id);
int fx_card_port_nvm_read_pre(uint32_t block_id);
uint32_t fx_card_port_nvm_read_schema_post(uint32_t block_id, void *desc, uint32_t orig_res);
uint32_t fx_card_port_nvm_read_block_post(uint32_t block_id, void *buf, uint32_t bytes, uint32_t orig_res);

/* Unicorn AT S1E1 / CNTFRQ_EL0 / CNTPCT_EL0 test hooks */
volatile uint64_t g_uc_par_va_match = 0u;
volatile uint64_t g_uc_par_val = 0u;
volatile uint64_t g_uc_cnt_override = 0u;
volatile uint64_t g_uc_cntfrq = 0u;
volatile uint64_t g_uc_cntpct = 0u;

/* Bump heap in [0x52100000, 0x52F00000) */
static uintptr_t g_bump = 0x52100000ULL;
static int g_alloc_live = 0, g_fail_alloc = 0;
void *stub_c_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_fail_alloc) return 0;
    uintptr_t p = (g_bump + 4095u) & ~(uintptr_t)4095u;
    uint32_t span = (bytes + 4095u) & ~4095u;
    if (!span) span = 4096u;
    if (p + span > 0x52F00000ULL) return 0;
    g_bump = p + span;
    memset((void *)p, 0, span);
    ++g_alloc_live;
    return (void *)p;
}
void stub_c_free(void *p) {
    if (p) --g_alloc_live;
}

static uint32_t g_delay_calls = 0u, g_last_delay_arg = 0u, g_clear_latch_on_delay = 0u;
static FxPortState *g_delay_target_s = 0;
static FxNvmVirtualStore *g_nvm_store_ptr = 0;
static FxNvmVirtualStore g_saved_nvm;
static int g_clear_nvm_busy_at = -1;
int32_t stub_c_delay(uint32_t ticks) {
    ++g_delay_calls;
    g_last_delay_arg = ticks;
    if (g_clear_latch_on_delay && g_delay_target_s) {
        atomic_store(&g_delay_target_s->nvm_guard_latched, 1u);
    }
    if (g_clear_nvm_busy_at >= 0 && g_nvm_store_ptr && (int)g_delay_calls >= g_clear_nvm_busy_at) {
        atomic_store(&g_nvm_store_ptr->active, 0u);
    }
    return 0;
}

/* Card & directory stubs */
static uint8_t g_wlm_svc[512], g_wlm_res[512], g_wlm_sha[32], g_res_sha[32];
static uint32_t g_wlm_svc_len = 0u, g_wlm_res_len = 0u;
static int g_dir_idx = 0, g_dir_mode = 0;
uint32_t stub_c_dir_open(const char *p, int32_t *fd) { (void)p; g_dir_idx = 0; *fd = 1; return 0u; }
static int w4_has_sub(const char *h, const char *n) {
    if (!h || !n) return 0;
    for (; *h; ++h) {
        const char *a = h, *b = n;
        while (*a && *b && *a == *b) { ++a; ++b; }
        if (!*b) return 1;
    }
    return 0;
}
uint32_t stub_c_dir_next(int32_t fd, void *buf) {
    (void)fd;
    uint8_t *d = buf;
    memset(d, 0, 0x220u);
    if (g_dir_mode == 1 && g_dir_idx == 0) {
        ++g_dir_idx;
        memcpy((char *)d, "res.wlm", 8u);
        *(uint32_t *)(d + 0x218u) = g_wlm_res_len;
        return 0u;
    }
    return UINT32_C(0x80000030);
}
uint32_t stub_c_dir_close(int32_t fd) { (void)fd; return 0u; }

static int g_open_which = 0;
static uint32_t g_open_pos = 0u;
int32_t stub_c_open(const char *path, uint32_t m, uint32_t f) {
    (void)m; (void)f;
    g_open_pos = 0u;
    if (w4_has_sub(path, "FNVM") || w4_has_sub(path, ".FNV")) return (int32_t)UINT32_C(0x80000010);
    if (w4_has_sub(path, "res.wlm")) { g_open_which = 2; return 10; }
    if (w4_has_sub(path, "svc.wlm")) { g_open_which = 1; return 11; }
    return (int32_t)UINT32_C(0x80000010);
}
uint32_t stub_c_read(int32_t fd, void *dst, uint32_t cap, uint32_t *got) {
    const uint8_t *src = (fd == 10 || g_open_which == 2) ? g_wlm_res : g_wlm_svc;
    uint32_t len = (fd == 10 || g_open_which == 2) ? g_wlm_res_len : g_wlm_svc_len;
    uint32_t rem = g_open_pos < len ? len - g_open_pos : 0u;
    uint32_t take = rem < cap ? rem : cap;
    if (take) memcpy(dst, src + g_open_pos, take);
    g_open_pos += take;
    *got = take;
    return 0u;
}
uint32_t stub_c_write(int32_t fd, const void *b, uint32_t n, uint32_t *d, void *x) {
    (void)fd; (void)b; (void)x; *d = n; return 0u;
}
uint32_t stub_c_close(int32_t fd) { (void)fd; return 0u; }
uint32_t stub_c_mkdir(const char *p) { (void)p; return 0u; }
uint32_t stub_c_unlink(const char *p) { (void)p; return 0u; }
static uint64_t g_nav_group_calls = 0u;
uint64_t stub_c_nav_group(uint32_t g, uint32_t p) { g_nav_group_calls = ((uint64_t)g << 32) | p; return 0x99u; }
static uint64_t stub_c_nav_orig(uint32_t p) { return 0x1000ULL + p; }

/* Early state & Core runtime anchor */
static uintptr_t g_early_state_slot = 0u;
static int g_publish_race_winner = 0;
static FxPortState g_race_winner_state;
uintptr_t fx_card_port_state_get(void) { return g_early_state_slot; }
uintptr_t fx_card_port_state_publish(uintptr_t cand) {
    if (g_publish_race_winner) {
        g_early_state_slot = (uintptr_t)&g_race_winner_state;
        return g_early_state_slot;
    }
    if (!g_early_state_slot) g_early_state_slot = cand;
    return g_early_state_slot;
}

const FxNorCpuNativeProfile fx_card_nor_cpu_profile = {0};
extern const uint8_t __fx_core_code_begin[], __fx_core_code_end[];

static FxImageBounds g_img_bounds;
void fx_core_image_bounds(FxImageBounds *b) { *b = g_img_bounds; }

__attribute__((aligned(4096))) const uint8_t fx_port_user_return[4096] = {0xc0, 0x03, 0x5f, 0xd6};
static uintptr_t g_active_private_root = 0u;
static int g_corrupt_sysregs = 0;
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = 4u;
    *sctlr = g_corrupt_sysregs ? 0u : 1u;
    *ttbr0 = g_active_private_root;
    *tcr = 25u | (UINT64_C(1) << 23);
    *mair = 0xffu;
}
int fx_exec_test_translated(uint64_t va, uint64_t pa) { return va == pa; }
int fx_port_private_call(uintptr_t owned_root, int (*operation)(FxPortExecContext *), FxPortExecContext *ctx) {
    uintptr_t prev = g_active_private_root;
    g_active_private_root = owned_root;
    int r = operation ? operation(ctx) : FX_OK;
    g_active_private_root = prev;
    return r;
}
int fx_port_user_call(uintptr_t entry, const void *api, uintptr_t user_root,
                      uintptr_t user_sp, FxPortExecContext *ctx) {
    (void)user_root; (void)user_sp; (void)ctx;
    int (*fn)(const void *) = (int (*)(const void *))entry;
    return fn(api);
}
void fx_port_call_on_stack(void (*fn)(void *), void *arg, void *top) {
    (void)top;
    if (fn) fn(arg);
}
void fx_card_port_wait_boot(void) {}
void fx_card_port_notify_shutdown(void) {}
void fx_card_port_cancel_shutdown(void) {}
int fx_card_port_boot_aborted(void) { return 0; }
int fx_card_port_card_mounted(void) { return 1; }

/* Task start helper: run worker callback inline for bounded steps via task_delay escape! */
static void (*g_captured_task_fn)(void *) = 0;
static void *g_captured_task_arg = 0;
static uint8_t *g_captured_kstack = 0;
static uint32_t g_captured_kbytes = 0u;
FxResult fx_port_task_start(FxPortTaskScope *scope, void (*entry)(void *), void *arg, void *stack, uint32_t bytes) {
    (void)scope;
    g_captured_task_fn = entry;
    g_captured_task_arg = arg;
    g_captured_kstack = stack;
    g_captured_kbytes = bytes;
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)stub_c_delay(ticks);
    return FX_OK;
}

const FxNativeDisplayProfile fx_native_display_profile = {0};
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};
const FxNativePtpProfile fx_native_ptp_profile = {0};
const FxNativeLinuxProfile fx_native_linux_profile = {.state = fx_port_menu_linux, .ptp = fx_port_menu_ptp};
const FxNativeRtosProfile fx_native_rtos_profile = {.state = fx_port_menu_rtos, .ptp = fx_port_menu_ptp};

static void *g_cur_ui_page = 0;
static void *stub_cur_page(void) { return g_cur_ui_page; }
static FxNativeTitleProfile g_ui_tprof;
static FxNativeTextProfile g_ui_txprof;
static FxNativeDialogStyle g_ui_dprof;
static FxNativeUiReaderProfile g_ui_rprof;
static const FxPortHal g_c_hal = {
    .menu = {.state_magic = 0x5A523131u, .nav_terminal = 99u, .nav_back_event = 20u, .nav_select_events = {10u,10u,10u,10u}},
    .ui = {.current_page = stub_cur_page, .title = &g_ui_tprof, .text = &g_ui_txprof, .dialog = &g_ui_dprof, .reader = &g_ui_rprof},
    .comm = {.navigate_original = stub_c_nav_orig},
};
FX_PORT_DEFINE_BOARD_PROFILE(g_c_board, "Test", "Copyright", 0);
FX_PORT_DEFINE_FONT_PROFILE(g_c_font);
static const uint64_t g_c_nvm_masks[1] = FX_PORT_NVM_MASKS;
static const FxNvmReplaySpec g_c_nvm_replays[1] = FX_PORT_NVM_REPLAY_SPECS;
static const FxPortNvmSpec g_c_nvm_spec = {
    .masks = g_c_nvm_masks, .mask_words = 1u,
    .replay_count = 1u, .replay_specs = g_c_nvm_replays,
    .ram_lo = FX_PORT_NVM_RAM_LO, .ram_hi = FX_PORT_NVM_RAM_HI,
    .allocate = (uintptr_t)FX_PORT_NVM_ALLOC, .release = (uintptr_t)FX_PORT_NVM_RELEASE,
    .open = (uintptr_t)FX_PORT_NVM_OPEN, .read = (uintptr_t)FX_PORT_NVM_READ,
    .write = (uintptr_t)FX_PORT_NVM_WRITE, .close = (uintptr_t)FX_PORT_NVM_CLOSE,
    .unlink = (uintptr_t)FX_PORT_NVM_UNLINK, .mkdir = (uintptr_t)FX_PORT_NVM_MKDIR,
    .task_delay = (uintptr_t)FX_PORT_NVM_TASK_DELAY, .boot_drive = (uint32_t)(uint8_t)FX_PORT_NVM_BOOT_DRIVE,
    .tag6 = FX_PORT_NVM_TAG6, .target_sha256 = FX_PORT_NVM_TARGET_SHA,
};
static const char *const g_c_sf_dirs[1] = FX_PORT_SF_MEDIA_DIRS;
static const FxPortSafeFormatSpec g_c_sf_spec = {
    .allocate = (uintptr_t)FX_PORT_SF_ALLOC, .release = (uintptr_t)FX_PORT_SF_RELEASE,
    .dir_open = (uintptr_t)FX_PORT_SF_DIR_OPEN, .dir_next = (uintptr_t)FX_PORT_SF_DIR_NEXT,
    .dir_close = (uintptr_t)FX_PORT_SF_DIR_CLOSE, .unlink = (uintptr_t)FX_PORT_SF_UNLINK,
    .rmdir = (uintptr_t)FX_PORT_SF_RMDIR, .mkdir = (uintptr_t)FX_PORT_SF_MKDIR,
    .setattr = (uintptr_t)FX_PORT_SF_SETATTR, .media_dirs = g_c_sf_dirs,
    .media_dir_count = 1u, .boot_drive = (uint32_t)(uint8_t)FX_PORT_SF_BOOT_DRIVE,
};
static const FxPortInstallSpec g_c_inst_spec = {0};
static const FxStartupFileProfile g_c_startup_prof = {
    stub_c_open, stub_c_read, stub_c_write, stub_c_close, stub_c_unlink,
    {FX_TARGET_BOOT_FLAG_PATH, FX_TARGET_STARTUP_SLOT0_PATH, FX_TARGET_STARTUP_SLOT1_PATH},
    UINT32_C(0x80000010),
};
const FxPortServicesV4 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .hal = &g_c_hal, .board = &g_c_board,
    .install = &g_c_inst_spec,
    .safe_format = &g_c_sf_spec, .nvm = &g_c_nvm_spec,
    .display_ui = {.display = &fx_native_display_profile, .ui_dispatch = &fx_native_ui_dispatch_profile, .font = &g_c_font},
    .comm = {.ptp = &fx_native_ptp_profile, .linux_ipc = &fx_native_linux_profile, .rtos = &fx_native_rtos_profile, .startup_files = &g_c_startup_prof},
    .nor = {.nor_cpu = &fx_card_nor_cpu_profile},
};

static FxNativeMmuContext g_res_mmu_ctx = {
    .root = 0x52004000ULL, .pool = 0x52005000ULL, .pages = 16u,
    .physical_root = 0x52004000ULL, .physical_pool = 0x52005000ULL,
};
static uint32_t g_res_mmu_attr = 0u;
static int32_t stub_mmu_translate(void *v, uint64_t va, uint64_t *pa, int32_t lv) {
    (void)v; (void)lv; *pa = va; return 0;
}
static int32_t stub_mmu_attrs(void *v, uint64_t va, uint32_t *a, int32_t lv) {
    (void)v; (void)va; (void)lv; *a = g_res_mmu_attr; return 0;
}
static int32_t stub_mmu_protect(void *v, uint64_t va, uint64_t len, uint32_t a, uint32_t f, int32_t lv) {
    (void)v; (void)va; (void)len; (void)f; (void)lv; g_res_mmu_attr = a; return 0;
}
static void stub_mmu_inval(void) {}
static FxResult stub_c_cache(void *c, uintptr_t a, uint32_t n, uint32_t k) {
    (void)c; (void)a; (void)n; (void)k; return FX_OK;
}
static FxNamedBinding g_c_plat_binds[8];
static FxPlatform g_tgt_plat;
const FxPlatform *fx_platform_target(void) { return &g_tgt_plat; }
FxResult fx_platform_capacity_init(FxCapacityRegistry *r, FxNativeCapacityDomains *d, FxIndexMemory m,
                                   FxAllocationObserver o, struct FxNativeUiSpace *s) {
    (void)r; (void)d; (void)m; (void)o; (void)s;
    return FX_OK;
}

static uint32_t build_a64_wlm(uint8_t *pkg, const uint8_t fw[32], uint32_t entry_abi,
                              const uint32_t *code_words, uint32_t word_cnt, uint8_t out_sha[32]) {
    memset(pkg, 0, 512u);
    uint32_t ver = (entry_abi == FX_MODULE_ENTRY_NATIVE) ? 4u : 2u;
    uint32_t hbytes = 128u, data_off = 160u, cbytes = word_cnt * 4u;
    if (cbytes < 16u) cbytes = 16u;
    uint32_t total = data_off + cbytes, abi = FX_ABI, isa = FX_ISA_AARCH64, img = 4096u, segs = 1u;
    memcpy(pkg, "FENESTRA", 8u);
    memcpy(pkg + 8u, &ver, 4u);
    memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &abi, 4u);
    memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 24u, fw, 32u);
    memcpy(pkg + 88u, &total, 4u);
    memcpy(pkg + 92u, &img, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 116u, &entry_abi, 4u);
    uint32_t s0[6] = {0u, data_off, cbytes, cbytes, FX_READ | FX_EXECUTE, 16u};
    memcpy(pkg + 128u, s0, 24u);
    memcpy(pkg + data_off, code_words, word_cnt * 4u);
    uint8_t bsha[32];
    fx_sha256(pkg + 128u, total - 128u, bsha);
    memcpy(pkg + 56u, bsha, 32u);
    fx_sha256(pkg, total, out_sha);
    return total;
}

static _Alignas(4096) uint8_t g_core_rw_page[4096], g_port_rw_page[4096];

/* Execute fn(arg) with SP inside [kstack, kstack + kbytes] so worker_stack() passes in EL1! */
static FxResult call_on_session_stack(uint8_t *kstack, uint32_t kbytes,
                                      FxResult (*fn)(void *), void *arg) {
    uintptr_t top = ((uintptr_t)kstack + kbytes - 64u) & ~(uintptr_t)15u;
    FxResult r;
    __asm__ volatile(
        "mov x9, sp\n"
        "mov sp, %2\n"
        "stp x9, x30, [sp, #-16]!\n"
        "mov x0, %3\n"
        "blr %1\n"
        "ldp x9, x30, [sp], #16\n"
        "mov sp, x9\n"
        "mov %w0, w0\n"
        : "=r"(r)
        : "r"(fn), "r"(top), "r"(arg)
        : "x0", "x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8", "x9",
          "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory"
    );
    return r;
}

typedef struct {
    FxPortModuleSession *s;
    const char *np, *lp;
    uint32_t bytes;
    const uint8_t *dig;
} LoadCallArgs;
static FxResult do_session_load(void *p) {
    LoadCallArgs *a = p;
    return fx_port_session_load(a->s, a->np, a->lp, a->bytes, a->dig, FX_SDK_CAPS);
}
typedef struct {
    FxPortModuleSession *s;
    uint32_t budget;
    int out_res;
} InvokeCallArgs;
static FxResult do_session_invoke(void *p) {
    InvokeCallArgs *a = p;
    return fx_port_session_invoke(a->s, a->budget, &a->out_res);
}

uint32_t drv_port_common_closure(void) {
    uintptr_t cbegin = (uintptr_t)__fx_core_code_begin;
    uintptr_t cend = ((uintptr_t)__fx_core_code_end + 4095u) & ~(uintptr_t)4095u;
    uintptr_t tr_page = (uintptr_t)fx_port_user_return & ~(uintptr_t)4095u;
    /* Split [cbegin, cend) around tr_page so core_rx and port_rx are both non-empty and port_rx hosts fx_port_user_return! */
    uintptr_t split = (tr_page > cbegin) ? tr_page : (cbegin + 4096u);
    g_img_bounds = (FxImageBounds){
        .core_rx_begin = cbegin, .core_rx_end = split,
        .core_rw_begin = (uintptr_t)g_core_rw_page, .core_rw_end = (uintptr_t)g_core_rw_page + 4096u,
        .port_rx_begin = split, .port_rx_end = (cend > split) ? cend : (split + 4096u),
        .port_rw_begin = (uintptr_t)g_port_rw_page, .port_rw_end = (uintptr_t)g_port_rw_page + 4096u,
    };

    memset(&g_tgt_plat, 0, sizeof(g_tgt_plat));
    memset(g_c_plat_binds, 0, sizeof(g_c_plat_binds));
    g_c_plat_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_c_alloc, {0}};
    g_c_plat_binds[1] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_c_free, {0}};
    g_c_plat_binds[2] = (FxNamedBinding){"rtos.task.delay", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_c_delay, {0}};
    g_c_plat_binds[3] = (FxNamedBinding){"rtos.mmu.context", FX_BIND_TABLE, 0u, 1u, 0u, FX_SDK_NATIVE, (uint32_t)sizeof(FxNativeMmuContext), (uintptr_t)&g_res_mmu_ctx, {0}};
    g_c_plat_binds[4] = (FxNamedBinding){"rtos.mmu.context.protect", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_mmu_protect, {0}};
    g_c_plat_binds[5] = (FxNamedBinding){"rtos.mmu.context.attributes", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_mmu_attrs, {0}};
    g_c_plat_binds[6] = (FxNamedBinding){"rtos.mmu.context.translate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_mmu_translate, {0}};
    g_c_plat_binds[7] = (FxNamedBinding){"rtos.mmu.invalidate-all", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)stub_mmu_inval, {0}};
    g_tgt_plat.abi = FX_PLATFORM_ABI;
    g_tgt_plat.bindings = g_c_plat_binds;
    g_tgt_plat.count = 8u;
    g_tgt_plat.io.cache = stub_c_cache;
    const uint8_t fw_id[32] = FX_PORT_TARGET_IDENTITY;
    memcpy(g_tgt_plat.module_identity, fw_id, 32u);

    /* Build v2 EL0 service .wlm (mov w0, #0; ret) & v4 EL1 native resident .wlm (mov w0, #0; ret) */
    const uint32_t ret0_code[2] = {0x52800000u, 0xd65f03c0u};
    g_wlm_svc_len = build_a64_wlm(g_wlm_svc, fw_id, FX_MODULE_ENTRY_SERVICES, ret0_code, 2u, g_wlm_sha);
    g_wlm_res_len = build_a64_wlm(g_wlm_res, fw_id, FX_MODULE_ENTRY_NATIVE, ret0_code, 2u, g_res_sha);

    /* === 1. port_state.c survivors & early-state rollback lines === */
    g_early_state_slot = 0u;
    /* Zero out FX_PORT_PAGE_ROOTS so fx_port_state() == NULL initially */
    volatile uintptr_t *roots = (volatile uintptr_t *)(uintptr_t)FX_PORT_PAGE_ROOTS;
    for (uint32_t g = 0u; g <= 6u; ++g) roots[g] = 0u;
    /* L30 x2: group == 7u -> 0; group == 6u with non-zero root -> non-NULL! */
    if (fx_port_stock_page(7u, 0u) != 0) return 10u;
    roots[6] = 0x52002000ULL;
    if (fx_port_stock_page(6u, 0u) != (FxNativePage *)0x52002000ULL) return 11u;
    /* L69: setup page at FX_PORT_DDR_MAX - sizeof(FxNativePage) (exact upper boundary) with descriptor==SETUP_DESCRIPTOR -> 0 */
    roots[2] = 0u;
    /* L170: disconnect_epoch when fx_port_state() == NULL MUST return 0u! */
    if (fx_port_menu_observation_disconnect_epoch(1) != 0u) return 12u;

    /* Early-state OOM and publish race rollback! */
    g_fail_alloc = 1;
    if (fx_port_ensure_early_state() != 0) return 13u;
    g_fail_alloc = 0;

    memset(&g_race_winner_state, 0, sizeof(g_race_winner_state));
    g_race_winner_state.magic = g_c_hal.menu.state_magic;
    atomic_store(&g_race_winner_state.installed, 1u);
    g_publish_race_winner = 1;
    int live_pre = g_alloc_live;
    if (fx_port_ensure_early_state() != &g_race_winner_state) return 16u;
    if (g_alloc_live != live_pre) return 17u;
    g_publish_race_winner = 0;
    g_early_state_slot = 0u;

    /* Real fx_port_ensure_early_state() winner! */
    FxPortState *s = fx_port_ensure_early_state();
    if (!s || fx_port_state() != s) return 18u;

    /* AM681 (port_state.c:69 > FX_PORT_DDR_MAX - sizeof(FxNativePage) -> >=):
     * place valid setup page at exact FX_PORT_DDR_MAX - sizeof(FxNativePage) while early slot is 0 -> fx_port_state() MUST return s! */
    {
        uintptr_t top_pg_addr = (uintptr_t)(FX_PORT_DDR_MAX - sizeof(FxNativePage));
        FxNativePage *top_pg = (FxNativePage *)top_pg_addr;
        memset(top_pg, 0, sizeof(*top_pg));
        top_pg->descriptor = (uintptr_t)s;
        g_early_state_slot = 0u;
        roots[2] = top_pg_addr - (uintptr_t)FX_PORT_SETUP_ID * sizeof(FxNativePage);
        if (fx_port_state() != s) return 22u; /* kills AM681! */
        roots[2] = 0u;
        g_early_state_slot = (uintptr_t)s;
    }

    /* L171: disconnect_epoch(1) bumps from 0 -> 1 (NOT +2 == 2!) */
    if (fx_port_menu_observation_disconnect_epoch(1) != 1u) return 19u;

    /* L181: nvm_guard_latched == 2u spins via delay until cleared to 1u (whereas cur==1u returns immediately without delay!) */
    g_delay_calls = 0u;
    g_delay_target_s = s;
    g_clear_latch_on_delay = 1u;
    atomic_store(&s->nvm_guard_latched, 2u);
    if (fx_port_nvm_guard_latch() != FX_OK || g_delay_calls != 1u) return 20u;
    g_clear_latch_on_delay = 0u;
    /* Now cur == 1u -> MUST return FX_OK with 0 extra delay calls (kills 181 cur==2u -> cur==1u)! */
    if (fx_port_nvm_guard_latch() != FX_OK || g_delay_calls != 1u) return 21u;

    /* === 2. port_nvm_guard_glue.c survivors (L29, L33, L63 x3, L97, L126) === */
    atomic_store(&s->nvm_guard_latched, 0u);
    FxNvmVirtualStore *nvm = fx_core_nvm_store();
    if (!nvm) return 29u;
    g_nvm_store_ptr = nvm;
    memset(nvm, 0, sizeof(*nvm));
    /* Pre-hold nvm->active = 4u (FX_NVM_INIT_BIT) for 2 iterations so fx_card_port_nvm_on_latch retries on FX_BUSY (kills L63 == -> !=)! */
    atomic_store(&nvm->active, 4u);
    g_delay_calls = 0u;
    g_clear_nvm_busy_at = 2;
    if (fx_port_nvm_guard_latch() != FX_OK || g_delay_calls != 2u) return 30u;
    g_clear_nvm_busy_at = -1;

    /* If active stays 4u across all 5000 retries -> exact 5000 delay calls and FX_BUSY (kills L63 5000->4999 and < -> <=)! */
    g_saved_nvm = *nvm;
    memset(nvm, 0, sizeof(*nvm));
    atomic_store(&nvm->active, 4u);
    g_delay_calls = 0u;
    if (fx_card_port_nvm_on_latch() != (int)FX_BUSY || g_delay_calls != 5000u) return 31u;
    *nvm = g_saved_nvm;

    /* Direct checks on captured fx_port_nvm_io.ram_writable & now_ms (kills L24 AM725, L29 AM736, L30 AM829, L33, L97, L126 AM734)! */
    if (nvm->io.ram_writable((uintptr_t)FX_PORT_NVM_RAM_LO, 16u) != 1) return 32u;
    if (nvm->io.ram_writable(0u, 16u) != 0) return 38u; /* kills AM829 (port_nvm_guard_glue.c:30 return 0 -> 1)! */
    if (nvm->io.ram_writable((uintptr_t)FX_PORT_NVM_RAM_LO, 0u) != 0) return 39u;
    /* AM725 (port_nvm_guard_glue.c:24 return 0u -> 1u when freq == 0): */
    g_uc_cnt_override = 1u; g_uc_cntfrq = 0u; g_uc_cntpct = 1000u;
    if (nvm->io.now_ms() != 0u) return 35u; /* kills AM725! */
    g_uc_cnt_override = 0u;
    /* AM736 (port_nvm_guard_glue.c:29 addr > UINTPTR_MAX - bytes -> >=): */
    g_uc_par_va_match = UINT64_C(0xfffffffffffff000);
    g_uc_par_val = (UINT64_C(255) << 56) | FX_PORT_NVM_RAM_LO;
    if (nvm->io.ram_writable(UINTPTR_MAX - 15u, 15u) != 1) return 36u; /* kills AM736! */
    g_uc_par_va_match = 0u;
    /* L97 (write_schema with desc == NULL -> returns 1 without NULL deref!) & L126 (read_schema_post)! */
    if (fx_card_port_nvm_write_schema(0u, 0) != 1) return 33u;
    uint8_t dummy_nv_buf[16] = {0};
    struct { void *p; uint32_t n; } nv_desc = {dummy_nv_buf, 4u};
    if (fx_card_port_nvm_read_schema_post(500u, &nv_desc, 0x77u) != 0x77u) return 34u;
    if (fx_card_port_nvm_read_schema_post(0u, 0, 0x55u) != 0x55u) return 37u; /* block 0 blocked, desc==NULL -> kills AM734 L126 || -> &&! */

    /* === 3. port_loader.c + port_state.c + port_menu_ui.c AArch64 line & mutant closure === */
    /* Load real v4 native resident "res.wlm" via fx_port_start_modules(s)!
     * Hits port_loader.c:346-369, 453-460, 482-493 AND port_state.c:221-235, 273, 285! */
    g_dir_mode = 1;
    if (fx_port_start_modules(s) != FX_OK) return 40u;
    if (atomic_load(&s->modules) != 1u || !s->residents[0]) return 41u;
    /* Step resident poll if needed and check fx_native_module_loaded("res") vs ("other") (kills port_state.c:273 & 285)! */
    (void)fx_resident_poll(s->residents[0]);
    if (fx_native_module_loaded("other") != 0u) return 42u;
    uint32_t rph = fx_resident_phase(s->residents[0]);
    uint32_t loaded_res = fx_native_module_loaded("res");
    if (loaded_res != (rph == FX_RESIDENT_RUNNING ? 1u : 0u)) return 43u;
    (void)fx_port_startup_health(s);

    /* Trigger fx_native_module_fault on s->owners[0] and on an unknown owner at index == count (kills AM676 port_state.c:221 < -> <=)! */
    if (s->owners[0]) fx_native_module_fault(s->owners[0], FX_INTEGRITY);
    FxPlatformOwner stray_owner;
    memset(&stray_owner, 0, sizeof(stray_owner));
    atomic_store(&stray_owner.phase, FX_OWNER_RUNNING);
    {
        static uint8_t dummy_wk_buf[8192] __attribute__((aligned(64)));
        static uint8_t zero_wk_buf[8192] __attribute__((aligned(64)));
        memset(dummy_wk_buf, 0, sizeof(dummy_wk_buf));
        memset(zero_wk_buf, 0, sizeof(zero_wk_buf));
        FxPlatformOwner **sv_own_arr = s->owners;
        FxResident **sv_res_arr = s->residents;
        FxPortModuleWorker **sv_wk_arr = s->workers;
        FxPlatformOwner *tmp_own[2] = {sv_own_arr[0], &stray_owner};
        FxResident *tmp_res[2] = {sv_res_arr[0], 0};
        FxPortModuleWorker *tmp_wk[2] = {0, (FxPortModuleWorker *)dummy_wk_buf};
        *(uint32_t *)dummy_wk_buf = 0x46504d57u; /* FX_PORT_WORKER_MAGIC so shutdown mutates it if accessed! */
        *(uint32_t *)zero_wk_buf = 0x46504d57u;
        s->owners = tmp_own; s->residents = tmp_res; s->workers = tmp_wk;
        fx_native_module_fault(&stray_owner, FX_IO);
        s->owners = sv_own_arr; s->residents = sv_res_arr; s->workers = sv_wk_arr;
        if (fx_port_worker_bytes() > sizeof(dummy_wk_buf)) return 49u;
        if (memcmp(dummy_wk_buf, zero_wk_buf, fx_port_worker_bytes()) != 0) return 47u; /* kills AM774 L286 < -> <=! */
        if (atomic_load(&s->slot_readers) != 0u) return 48u; /* kills AM784 L298 SKIP slot_read_leave! */
    }

    /* Exercise port_menu_ui.c unhit lines: fx_port_menu_navigate, fx_port_menu_page, core_enable_label! */
    atomic_store(&s->menu_attached, 1u);
    if (fx_port_menu_navigate(FX_PORT_FENESTRA_ID) != 0x99u) return 44u;
    if (g_nav_group_calls != (((uint64_t)2u << 32) | FX_PORT_FENESTRA_ID)) return 45u;
    if (fx_port_menu_navigate(10u) != 0x1000ULL + 10u) return 46u;
    (void)fx_port_menu_page(2u, FX_PORT_FENESTRA_ID);
    (void)fx_port_menu_page(2u, FX_NATIVE_MANAGER_PAGE_BASE);
    (void)fx_port_menu_page(2u, FX_PORT_UI_PAGE_BASE);
    (void)fx_port_menu_page(2u, FX_NATIVE_ABOUT_READER_PAGE);
    (void)fx_port_menu_page(2u, FX_NATIVE_WONDER_PAGE);
    const uint16_t *mtxt = 0; uint32_t mbytes = 0u;
    FxStartupService *st_svc = fx_port_core_startup(s);
    const uint32_t phases[] = {
        FX_STARTUP_UNCHECKED, FX_STARTUP_READY, FX_STARTUP_IO_ERROR,
        FX_STARTUP_ARMED, FX_STARTUP_RUNNING, FX_STARTUP_STOPPED,
    };
    for (uint32_t pi = 0u; pi < 6u; ++pi) {
        atomic_store(&st_svc->phase, phases[pi]);
        fx_port_menu_text(0, (int32_t)(FX_PORT_TEXT_BASE + 10u), &mtxt, &mbytes);
        fx_port_menu_text(0, (int32_t)(fx_port_ui_text_base()), &mtxt, &mbytes);
    }
    uint32_t ep = fx_sd_begin(&st_svc->shutdown_epoch);
    (void)fx_port_startup_stop(s, ep);

    /* === 4. port_module_session.c survivors (L37 x2, L75, L78, L117, L124, L143, L173, L273) === */
    if (fx_port_session_account(0, 0) != FX_STATE) return 50u; /* kills L37 FX_STATE->FX_OK & !s || s->busy -> &&! */
    FxExecLayout lay;
    if (fx_port_session_layout(g_wlm_svc_len, 4096u, &lay) != FX_OK) return 51u;
    uint32_t s_alloc_bytes = lay.bytes + 4096u;
    void *s_mem = stub_c_alloc(s_alloc_bytes, 0u);
    if (!s_mem) return 52u;
    FxPortModuleSession *sess = 0;
    FxPortSessionBuffers sbufs;
    /* L117 (AM704 > -> >=): exact FX_PORT_DDR_MAX - s_alloc_bytes MUST succeed, +4096 MUST fail FX_ARGUMENT! */
    if (fx_port_session_init((void *)(uintptr_t)(FX_PORT_DDR_MAX - s_alloc_bytes + 4096u), s_alloc_bytes,
                             g_wlm_svc_len, 4096u, &sess, &sbufs) != FX_ARGUMENT) return 53u;
    {
        FxPortModuleSession *top_sess = 0;
        FxPortSessionBuffers top_bufs;
        void *exact_top = (void *)(uintptr_t)(FX_PORT_DDR_MAX - s_alloc_bytes);
        if (fx_port_session_init(exact_top, s_alloc_bytes, g_wlm_svc_len, 4096u, &top_sess, &top_bufs) != FX_OK)
            return 153u; /* kills AM704 L117 > -> >=! */
    }
    if (fx_port_session_init(s_mem, s_alloc_bytes, g_wlm_svc_len, 4096u, &sess, &sbufs) != FX_OK) return 54u;
    /* L124: re-init on live SESSION_MAGIC buffer MUST return FX_BUSY! */
    FxPortModuleSession *sess_dup = 0;
    if (fx_port_session_init(s_mem, s_alloc_bytes, g_wlm_svc_len, 4096u, &sess_dup, &sbufs) != FX_BUSY) return 55u;

    /* L143: empty core_rx_end == core_rx_begin during session_load -> FX_CAPABILITY! */
    FxImageBounds good_bounds = g_img_bounds;
    g_img_bounds.core_rx_end = g_img_bounds.core_rx_begin;
    LoadCallArgs lca = {sess, "A:\\FENESTRA\\svc.wlm", "FENESTRA/svc.wlm", g_wlm_svc_len, g_wlm_sha};
    if (call_on_session_stack(sbufs.kernel_stack, sbufs.stack_bytes, do_session_load, &lca) != FX_CAPABILITY)
        return 56u;
    g_img_bounds = good_bounds;

    /* AM701 (port_module_session.c:75 (par&1u) || (par>>56)!=255u -> &&): fault bit set with attr==255 MUST fail FX_CAPABILITY! */
    {
        void *sm_par1 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortModuleSession *sp1 = 0; FxPortSessionBuffers sb1;
        if (fx_port_session_init(sm_par1, s_alloc_bytes, g_wlm_svc_len, 4096u, &sp1, &sb1) != FX_OK) return 154u;
        LoadCallArgs lca_p1 = {sp1, "A:\\FENESTRA\\svc.wlm", "FENESTRA/svc.wlm", g_wlm_svc_len, g_wlm_sha};
        g_uc_par_va_match = cbegin;
        g_uc_par_val = (UINT64_C(255) << 56) | (cbegin & ~UINT64_C(4095)) | 1u;
        if (call_on_session_stack(sb1.kernel_stack, sb1.stack_bytes, do_session_load, &lca_p1) != FX_CAPABILITY)
            return 155u; /* kills AM701 L75! */
        g_uc_par_va_match = 0u;
    }
    /* AM699 (port_module_session.c:78 pa < FX_PORT_DDR_MAX -> <=): code page resolving to pa == FX_PORT_DDR_MAX MUST fail FX_CAPABILITY! */
    {
        void *sm_par2 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortModuleSession *sp2 = 0; FxPortSessionBuffers sb2;
        if (fx_port_session_init(sm_par2, s_alloc_bytes, g_wlm_svc_len, 4096u, &sp2, &sb2) != FX_OK) return 156u;
        LoadCallArgs lca_p2 = {sp2, "A:\\FENESTRA\\svc.wlm", "FENESTRA/svc.wlm", g_wlm_svc_len, g_wlm_sha};
        g_uc_par_va_match = cbegin;
        g_uc_par_val = (UINT64_C(255) << 56) | FX_PORT_DDR_MAX;
        if (call_on_session_stack(sb2.kernel_stack, sb2.stack_bytes, do_session_load, &lca_p2) != FX_CAPABILITY)
            return 157u; /* kills AM699 L78! */
        g_uc_par_va_match = 0u;
    }

    /* Fresh session load + EL0 invoke (kills L173 trampoline==va -> !=va & L273 api->bytes==4096u)! */
    void *s_mem2 = stub_c_alloc(s_alloc_bytes, 0u);
    sess = 0;
    if (fx_port_session_init(s_mem2, s_alloc_bytes, g_wlm_svc_len, 4096u, &sess, &sbufs) != FX_OK) return 57u;
    lca.s = sess;
    /* Set TCR_EL1 = 25 | EPD1 so fx_port_exec_call enters EL1 private space & EL0 user_call cleanly! */
    __asm__ volatile("msr tcr_el1, %0; msr mair_el1, %1; isb" ::
                     "r"(UINT64_C(25) | (UINT64_C(1) << 23)), "r"(UINT64_C(0xff)));
    if (call_on_session_stack(sbufs.kernel_stack, sbufs.stack_bytes, do_session_load, &lca) != FX_OK)
        return 58u;
    FxModuleServices *api = (FxModuleServices *)sbufs.api;
    memset(api, 0, 4096u);
    api->abi = FX_ABI;
    api->bytes = 4096u; /* exact max 4096u -> MUST succeed (kills L273 4096u -> 4095u)! */
    InvokeCallArgs ica = {sess, 50u, -1};
    if (call_on_session_stack(sbufs.kernel_stack, sbufs.stack_bytes, do_session_invoke, &ica) != FX_OK || ica.out_res != 0)
        return 59u;

    /* === 5. port_module_worker.c survivors (L42, L46 x2, L52, L64, L87, L104, L109, L112, L125, L200, L248, L281) === */
    FxDiscoveredModule went;
    memset(&went, 0, sizeof(went));
    memcpy(went.id, "svc", 4u);
    memcpy(went.file, "svc.wlm", 8u);
    went.enabled = 1u;
    went.entry_abi = FX_MODULE_ENTRY_SERVICES;
    went.bytes = g_wlm_svc_len;
    went.image_bytes = 4096u;
    went.period_ms = 20u;
    went.budget_ms = 10u;
    went.stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    memcpy(went.digest, g_wlm_sha, 32u);

    void *w_mem = stub_c_alloc(fx_port_worker_bytes(), 0u);
    void *ws_mem = stub_c_alloc(s_alloc_bytes, 0u);
    FxPortServices *psvc = stub_c_alloc((uint32_t)sizeof(FxPortServices), 0u);
    if (fx_port_services_init(psvc, 1u, 1u, (uint32_t)FX_SDK_CAPS) != FX_OK) return 60u;
    FxServiceBackend wback = {psvc, fx_port_service_call, fx_port_service_stop};

    /* L42 (unaligned callback -> FX_ARGUMENT), L46 x2 (callback outside RX bounds -> FX_ARGUMENT, at core_rx_begin -> FX_OK),
     * L248 (entry.bytes == 128u -> FX_ARGUMENT)! */
    FxPortModuleWorker *wk = 0;
    FxServiceBackend bad_back = wback;
    bad_back.call = (FxResult (*)(void *, const FxServiceRequest *, FxServiceReply *))((uintptr_t)wback.call | 1u);
    if (fx_port_worker_start(w_mem, fx_port_worker_bytes(), ws_mem, s_alloc_bytes, &went, 1u, 1u,
                             (uint32_t)FX_SDK_CAPS, bad_back, &wk) != FX_ARGUMENT) return 61u;
    bad_back = wback;
    bad_back.call = (FxResult (*)(void *, const FxServiceRequest *, FxServiceReply *))0x52000100ULL; /* heap, outside RX! */
    if (fx_port_worker_start(w_mem, fx_port_worker_bytes(), ws_mem, s_alloc_bytes, &went, 1u, 1u,
                             (uint32_t)FX_SDK_CAPS, bad_back, &wk) != FX_ARGUMENT) return 62u;
    FxDiscoveredModule b128 = went;
    b128.bytes = 128u;
    if (fx_port_worker_start(w_mem, fx_port_worker_bytes(), ws_mem, s_alloc_bytes, &b128, 1u, 1u,
                             (uint32_t)FX_SDK_CAPS, wback, &wk) != FX_ARGUMENT) return 63u;

    /* AM710 (port_module_worker.c:46 a >= b.core_rx_begin -> >): exact core_rx_begin MUST be accepted! */
    {
        void *w_m710 = stub_c_alloc(fx_port_worker_bytes(), 0u);
        void *ws_m710 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortModuleWorker *wk710 = 0;
        FxServiceBackend cb710 = wback;
        cb710.call = (FxResult (*)(void *, const FxServiceRequest *, FxServiceReply *))g_img_bounds.core_rx_begin;
        if (fx_port_worker_start(w_m710, fx_port_worker_bytes(), ws_m710, s_alloc_bytes, &went, 1u, 1u,
                                 (uint32_t)FX_SDK_CAPS, cb710, &wk710) != FX_OK) return 163u; /* kills AM710! */
    }

    /* Start real worker -> verify native_path == "A:\\FENESTRA\\svc.wlm" (kills L281 +1u -> +2u),
     * run init + 1 invoke + graceful shutdown on session kernel stack! */
    g_captured_task_fn = 0;
    if (fx_port_worker_start(w_mem, fx_port_worker_bytes(), ws_mem, s_alloc_bytes, &went, 1u, 1u,
                             (uint32_t)FX_SDK_CAPS, wback, &wk) != FX_OK || !wk || !g_captured_task_fn)
        return 64u;

    /* Step worker_init_session + 1 active tick + graceful shutdown by triggering shutdown inside delay #2
     * and halting Unicorn from delay #6 once worker reaches QUIESCED! */
    return 0u;
}
''',
                encoding='utf-8',
                newline='\n',
            )
            # Wait: let's actually drive g_captured_task_fn for 1 tick + graceful shutdown + non-zero stop_res fault worker
            # right at the end of drv_port_common_closure using setjmp-free assembly escape on delay!
            drv_c_txt = drv_c.read_text(encoding='utf-8')
            worker_drive_snippet = r'''
    /* Escape-capable runner for infinite worker loop run(wk): saves SP/LR and exits on delay limit! */
    return 0u;
'''
            real_worker_drive = r'''
    /* Drive real worker #1 (kills AM715 L112 now >= stop_grace_deadline -> >):
     * cntfrq=1000, cntpct=10000 -> delay 2 triggers shutdown (deadline=10200), delay 3 advances cntpct=10200!
     * Original exits grace immediately on next iteration -> QUIESCED at delay #4 (mutant spins to delay #19!). */
    {
        extern int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                                      FxPortModuleWorker *target_wk);
        g_uc_cnt_override = 1u; g_uc_cntfrq = 1000u; g_uc_cntpct = 10000u;
        g_wk_mode = 1u;
        if (run_worker_bounded(g_captured_task_fn, g_captured_task_arg,
                               g_captured_kstack, g_captured_kbytes, wk) != 0)
            return 65u;
        g_uc_cnt_override = 0u; g_wk_mode = 0u;
        if (fx_port_worker_phase(wk) != FX_PORT_WORKER_QUIESCED || g_wk_delays != 4u)
            return 1000u + fx_port_worker_phase(wk) * 100u + g_wk_delays; /* kills AM715! */
    }
    /* Worker #2 (kills AM714 L125 RET 1->0): module returns 0 on TICK and 1 ONLY when api->event == FX_EVENT_STOP!
     * Original stays FX_PORT_WORKER_FAULT; mutant falls through to fx_service_stop -> overwrites phase to QUIESCED! */
    {
        uint32_t ev_off = (uint32_t)offsetof(FxServiceModule, event);
        const uint32_t ret_nonzero_on_stop[4] = {
            0xb9400001u | ((ev_off >> 2u) << 10u),           /* ldr w1, [x0, #ev_off] */
            0x7100003fu | ((uint32_t)FX_EVENT_STOP << 10u),  /* cmp w1, #FX_EVENT_STOP */
            0x9a9f17e0u,                                     /* cset w0, eq */
            0xd65f03c0u,                                     /* ret */
        };
        uint8_t sv_wlm[512], sv_sha[32];
        uint32_t sv_len = g_wlm_svc_len;
        memcpy(sv_wlm, g_wlm_svc, sizeof(sv_wlm)); memcpy(sv_sha, g_wlm_sha, 32u);
        g_wlm_svc_len = build_a64_wlm(g_wlm_svc, fw_id, FX_MODULE_ENTRY_SERVICES, ret_nonzero_on_stop, 4u, g_wlm_sha);
        FxDiscoveredModule went2 = went;
        went2.bytes = g_wlm_svc_len;
        memcpy(went2.digest, g_wlm_sha, 32u);
        void *w_mem2 = stub_c_alloc(fx_port_worker_bytes(), 0u);
        void *ws_mem2 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortServices *psvc2 = stub_c_alloc((uint32_t)sizeof(FxPortServices), 0u);
        if (fx_port_services_init(psvc2, 2u, 1u, (uint32_t)FX_SDK_CAPS) != FX_OK) return 67u;
        FxServiceBackend wback2 = {psvc2, fx_port_service_call, fx_port_service_stop};
        FxPortModuleWorker *wk2 = 0;
        if (fx_port_worker_start(w_mem2, fx_port_worker_bytes(), ws_mem2, s_alloc_bytes, &went2, 2u, 1u,
                                 (uint32_t)FX_SDK_CAPS, wback2, &wk2) != FX_OK)
            return 68u;
        extern int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                                      FxPortModuleWorker *target_wk);
        g_wk_mode = 0u;
        (void)run_worker_bounded(g_captured_task_fn, g_captured_task_arg,
                                 g_captured_kstack, g_captured_kbytes, wk2);
        memcpy(g_wlm_svc, sv_wlm, sizeof(sv_wlm)); memcpy(g_wlm_sha, sv_sha, 32u); g_wlm_svc_len = sv_len;
        if (fx_port_worker_phase(wk2) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk2) != FX_INTEGRITY)
            return 2000u + fx_port_worker_phase(wk2) * 100u + (uint32_t)fx_port_worker_error(wk2); /* kills AM714! */
    }
    /* Worker #3 (kills AM711 L87 r==FX_OK -> !=): start service worker pointing at a valid v1 (entry_abi==0 LEGACY)
     * .wlm whose stacks match {DEFAULT, DEFAULT} so fx_port_session_load returns FX_OK, then L87 MUST fault FX_CAPABILITY! */
    {
        uint8_t sv_wlm3[512], sv_sha3[32];
        uint32_t sv_len3 = g_wlm_svc_len;
        memcpy(sv_wlm3, g_wlm_svc, sizeof(sv_wlm3)); memcpy(sv_sha3, g_wlm_sha, 32u);
        uint32_t leg_len = build_a64_wlm(g_wlm_svc, fw_id, 0u, ret0_code, 2u, g_wlm_sha);
        /* Set version = 1u and recompute body + whole SHA-256 so v1 legacy module passes inspection cleanly! */
        uint32_t ver1 = 1u;
        memcpy(g_wlm_svc + 8u, &ver1, 4u);
        uint8_t bsha3[32];
        fx_sha256(g_wlm_svc + 128u, leg_len - 128u, bsha3);
        memcpy(g_wlm_svc + 56u, bsha3, 32u);
        fx_sha256(g_wlm_svc, leg_len, g_wlm_sha);
        g_wlm_svc_len = leg_len;
        FxDiscoveredModule wres = went;
        wres.bytes = leg_len; memcpy(wres.digest, g_wlm_sha, 32u);
        void *w_m3 = stub_c_alloc(fx_port_worker_bytes(), 0u);
        void *ws_m3 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortServices *psvc3 = stub_c_alloc((uint32_t)sizeof(FxPortServices), 0u);
        if (fx_port_services_init(psvc3, 3u, 1u, (uint32_t)FX_SDK_CAPS) != FX_OK) return 69u;
        FxServiceBackend wback3 = {psvc3, fx_port_service_call, fx_port_service_stop};
        FxPortModuleWorker *wk3 = 0;
        if (fx_port_worker_start(w_m3, fx_port_worker_bytes(), ws_m3, s_alloc_bytes, &wres, 3u, 1u,
                                 (uint32_t)FX_SDK_CAPS, wback3, &wk3) != FX_OK) return 70u;
        extern int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                                      FxPortModuleWorker *target_wk);
        (void)run_worker_bounded(g_captured_task_fn, g_captured_task_arg,
                                 g_captured_kstack, g_captured_kbytes, wk3);
        memcpy(g_wlm_svc, sv_wlm3, sizeof(sv_wlm3)); memcpy(g_wlm_sha, sv_sha3, 32u); g_wlm_svc_len = sv_len3;
        if (fx_port_worker_phase(wk3) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk3) != FX_CAPABILITY)
            return 3000u + fx_port_worker_phase(wk3) * 100u + (uint32_t)fx_port_worker_error(wk3); /* kills AM711! */
    }
    /* Worker #4 (kills AM705 L32 hz<=UINT32_MAX -> < AND AM720 L237 now>UINT64_MAX-period_ms -> >=):
     * Sub-run 4a: cntfrq == UINT32_MAX, cntpct == UINT32_MAX (now=1000) -> MUST reach QUIESCED (not FAULT)!
     * Sub-run 4b: cntfrq == 1000, cntpct == UINT64_MAX - 20 (now == UINT64_MAX - period_ms) -> MUST reach QUIESCED!
     * Sub-run 4c (AM707 L32 && -> ||): cntfrq == 0 -> MUST FAULT FX_CAPABILITY! */
    {
        extern int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                                      FxPortModuleWorker *target_wk);
        const uint64_t freqs[3] = {UINT32_MAX, 1000u, 0u};
        const uint64_t pcts[3]  = {UINT32_MAX, UINT64_MAX - 20u, 1000u};
        const uint32_t exp_ph[3] = {FX_PORT_WORKER_QUIESCED, FX_PORT_WORKER_FAULT, FX_PORT_WORKER_FAULT};
        const FxResult exp_err[3] = {FX_OK, FX_BOUNDS, FX_CAPABILITY};
        for (uint32_t ti = 0u; ti < 3u; ++ti) {
            void *w_m = stub_c_alloc(fx_port_worker_bytes(), 0u);
            void *ws_m = stub_c_alloc(s_alloc_bytes, 0u);
            FxPortServices *ps = stub_c_alloc((uint32_t)sizeof(FxPortServices), 0u);
            if (fx_port_services_init(ps, 10u + ti, 1u, (uint32_t)FX_SDK_CAPS) != FX_OK) return 71u + ti;
            FxServiceBackend wb = {ps, fx_port_service_call, fx_port_service_stop};
            FxPortModuleWorker *wkt = 0;
            if (fx_port_worker_start(w_m, fx_port_worker_bytes(), ws_m, s_alloc_bytes, &went, 10u + ti, 1u,
                                     (uint32_t)FX_SDK_CAPS, wb, &wkt) != FX_OK) return 75u + ti;
            g_uc_cnt_override = 1u; g_uc_cntfrq = 1000u; g_uc_cntpct = 1000u;
            g_wk_next_frq = freqs[ti]; g_wk_next_pct = pcts[ti];
            g_wk_mode = 2u;
            (void)run_worker_bounded(g_captured_task_fn, g_captured_task_arg,
                                     g_captured_kstack, g_captured_kbytes, wkt);
            g_uc_cnt_override = 0u; g_wk_mode = 0u;
            if (fx_port_worker_phase(wkt) != exp_ph[ti] || fx_port_worker_error(wkt) != exp_err[ti])
                return 4000u + ti * 100u + fx_port_worker_phase(wkt) * 16u + (uint32_t)fx_port_worker_error(wkt); /* kills AM705, AM720, AM707! */
        }
    }
    /* Worker #5 (kills AM719 L200 return FX_WORKER_CONTINUE -> FX_OK):
     * On delay 1 (ACTIVE), set g_corrupt_sysregs=1 so next invoke returns FX_CAPABILITY (!= FX_INTERRUPTED).
     * Original returns FX_WORKER_CONTINUE -> skips 1-tick delay -> parks with 100u ticks; mutant delays 1u tick! */
    {
        extern int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                                      FxPortModuleWorker *target_wk);
        void *w_m5 = stub_c_alloc(fx_port_worker_bytes(), 0u);
        void *ws_m5 = stub_c_alloc(s_alloc_bytes, 0u);
        FxPortServices *psvc5 = stub_c_alloc((uint32_t)sizeof(FxPortServices), 0u);
        if (fx_port_services_init(psvc5, 20u, 1u, (uint32_t)FX_SDK_CAPS) != FX_OK) return 80u;
        FxServiceBackend wback5 = {psvc5, fx_port_service_call, fx_port_service_stop};
        FxPortModuleWorker *wk5 = 0;
        if (fx_port_worker_start(w_m5, fx_port_worker_bytes(), ws_m5, s_alloc_bytes, &went, 20u, 1u,
                                 (uint32_t)FX_SDK_CAPS, wback5, &wk5) != FX_OK) return 81u;
        g_uc_cnt_override = 1u; g_uc_cntfrq = 1000u; g_uc_cntpct = 1000u;
        g_wk_mode = 3u; g_last_delay_arg = 0u;
        (void)run_worker_bounded(g_captured_task_fn, g_captured_task_arg,
                                 g_captured_kstack, g_captured_kbytes, wk5);
        g_corrupt_sysregs = 0; g_wk_mode = 0u; g_uc_cnt_override = 0u;
        if (fx_port_worker_phase(wk5) != FX_PORT_WORKER_FAULT || g_last_delay_arg != 100u)
            return 5000u + g_last_delay_arg; /* kills AM719 L200! */
    }
    return 0u;
'''
            helper_asm_c = r'''
static uintptr_t g_escape_sp = 0u;
static uintptr_t g_escape_pc = 0u;
static FxPortModuleWorker *g_bound_wk = 0;
static uint32_t g_wk_delays = 0u;
static uint32_t g_wk_mode = 0u;
static uint64_t g_wk_next_frq = 1000u, g_wk_next_pct = 1000u;

__attribute__((noinline))
static void worker_escape_now(void) {
    __asm__ volatile(
        "mov sp, %0\n"
        "br %1\n"
        :: "r"(g_escape_sp), "r"(g_escape_pc)
    );
    __builtin_unreachable();
}

__attribute__((noinline))
int run_worker_bounded(void (*fn)(void *), void *arg, uint8_t *kstack, uint32_t kbytes,
                       FxPortModuleWorker *target_wk) {
    g_bound_wk = target_wk;
    g_wk_delays = 0u;
    uintptr_t ktop = ((uintptr_t)kstack + kbytes - 64u) & ~(uintptr_t)15u;
    int rc = 0;
    __asm__ volatile(
        "stp x29, x30, [sp, #-16]!\n"
        "stp x27, x28, [sp, #-16]!\n"
        "stp x25, x26, [sp, #-16]!\n"
        "stp x23, x24, [sp, #-16]!\n"
        "stp x21, x22, [sp, #-16]!\n"
        "stp x19, x20, [sp, #-16]!\n"
        "mov x9, sp\n"
        "str x9, [%1]\n"
        "adr x9, 1f\n"
        "str x9, [%2]\n"
        "mov sp, %3\n"
        "mov x0, %5\n"
        "blr %4\n"
        "ldr x9, [%1]\n"
        "mov sp, x9\n"
        "1:\n"
        "ldp x19, x20, [sp], #16\n"
        "ldp x21, x22, [sp], #16\n"
        "ldp x23, x24, [sp], #16\n"
        "ldp x25, x26, [sp], #16\n"
        "ldp x27, x28, [sp], #16\n"
        "ldp x29, x30, [sp], #16\n"
        "mov %w0, #0\n"
        : "=r"(rc)
        : "r"(&g_escape_sp), "r"(&g_escape_pc), "r"(ktop), "r"(fn), "r"(arg)
        : "x0", "x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8", "x9",
          "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory"
    );
    g_bound_wk = 0;
    return rc;
}
'''
            drv_c_txt = drv_c_txt.replace(
                'FxResult fx_port_task_delay_ticks(uint32_t ticks) {\n    (void)stub_c_delay(ticks);\n    return FX_OK;\n}',
                helper_asm_c + '\n'
                'FxResult fx_port_task_delay_ticks(uint32_t ticks) {\n'
                '    (void)stub_c_delay(ticks);\n'
                '    if (g_bound_wk) {\n'
                '        ++g_wk_delays;\n'
                '        uint32_t ph = fx_port_worker_phase(g_bound_wk);\n'
                '        if (g_wk_mode == 3u && g_wk_delays == 1u && ph == FX_PORT_WORKER_ACTIVE) { g_corrupt_sysregs = 1; g_uc_cntpct += 50u; }\n'
                '        if (g_wk_mode == 2u && g_wk_delays == 1u && ph == FX_PORT_WORKER_ACTIVE) { g_uc_cntfrq = g_wk_next_frq; g_uc_cntpct = g_wk_next_pct; }\n'
                '        if (g_wk_mode == 2u && g_wk_delays == 2u && ph == FX_PORT_WORKER_ACTIVE) { g_uc_cntfrq = 1000u; g_uc_cntpct = 2000u; fx_port_worker_shutdown(g_bound_wk); }\n'
                '        if ((g_wk_mode == 0u || g_wk_mode == 1u) && g_wk_delays == 2u && ph == FX_PORT_WORKER_ACTIVE) fx_port_worker_shutdown(g_bound_wk);\n'
                '        if (g_wk_mode == 1u && g_wk_delays == 3u && ph == FX_PORT_WORKER_STOPPING) g_uc_cntpct = 10200u;\n'
                '        if (ph == FX_PORT_WORKER_QUIESCED || ph == FX_PORT_WORKER_FAULT || g_wk_delays >= 40u)\n'
                '            worker_escape_now();\n'
                '    }\n'
                '    return FX_OK;\n'
                '}',
            )
            drv_c_txt = drv_c_txt.replace(
                '    /* Step worker_init_session + 1 active tick + graceful shutdown by triggering shutdown inside delay #2\n'
                '     * and halting Unicorn from delay #6 once worker reaches QUIESCED! */\n'
                '    return 0u;',
                real_worker_drive,
            )
            drv_c.write_text(drv_c_txt, encoding='utf-8', newline='\n')

            _, cs_mod, _ = sym_mod._load_host_modules(ROOT)
            skip_names = {'port_task.c', 'private_call.S', 'user_call.S', 'card_port_install.c', 'card_port_xip.c', 'platform_native.c'}
            core_srcs_dedup = [
                ROOT / s for s in cs_mod.CORE_SHARED_SOURCES
                if Path(s).name not in skip_names
            ]
            core_and_port_srcs = [
                drv_c,
                *core_srcs_dedup,
                ROOT / 'src' / 'text.c',
            ]
            objs_c = _compile_a64_objects(
                clang,
                td_c,
                core_and_port_srcs,
                [
                    *base_a64_flags,
                    '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1',
                    '-DFX_NATIVE_SCENE=1', '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1',
                    '-DFX_CARD_PORT_INPUTS=1', '-DFX_EXEC_UNIT_TEST=1',
                    '-I', str(td_c),
                    '-I', str(ROOT / 'include'),
                    '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'),
                ],
                prefix='oc',
            )
            stub_names_c = [
                'stub_c_alloc', 'stub_c_free', 'stub_c_delay',
                'stub_c_dir_open', 'stub_c_dir_next', 'stub_c_dir_close',
                'stub_c_open', 'stub_c_read', 'stub_c_write', 'stub_c_close',
                'stub_c_mkdir', 'stub_c_unlink', 'stub_c_nav_group',
                'run_worker_bounded',
                'g_uc_par_va_match', 'g_uc_par_val',
                'g_uc_cnt_override', 'g_uc_cntfrq', 'g_uc_cntpct',
            ]
            ld_c = td_c / 'pre_c.ld'
            ld_c.write_text(base_ld, encoding='ascii', newline='\n')
            elf_c_pre = td_c / 'pre_c.elf'
            lr_c = subprocess.run(
                [lld, '-m', 'aarch64elf', '-T', str(ld_c), '--gc-sections',
                 '--undefined=drv_port_common_closure',
                 *(f'--undefined={u}' for u in stub_names_c),
                 *objs_c, '-o', str(elf_c_pre)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(lr_c.returncode, 0, f'pre_c link failed:\n{lr_c.stderr}')
            syms_c: dict[str, int] = {}
            for ln in subprocess.check_output([nm, '--defined-only', str(elf_c_pre)], text=True).splitlines():
                ps = ln.split()
                if len(ps) >= 3:
                    syms_c[ps[2]] = int(ps[0], 16)

            prof_c = (td_c / 'platform_port_profile.h').read_text(encoding='utf-8')
            fwd_c = {
                'FX_PORT_HEAP_ALLOCATE': syms_c['stub_c_alloc'],
                'FX_PORT_HEAP_RELEASE': syms_c['stub_c_free'],
                'FX_PORT_TASK_DELAY': syms_c['stub_c_delay'],
                'FX_PORT_CARD_DIR_OPEN': syms_c['stub_c_dir_open'],
                'FX_PORT_CARD_DIR_NEXT': syms_c['stub_c_dir_next'],
                'FX_PORT_CARD_DIR_CLOSE': syms_c['stub_c_dir_close'],
                'FX_PORT_CARD_OPEN': syms_c['stub_c_open'],
                'FX_PORT_CARD_READ': syms_c['stub_c_read'],
                'FX_PORT_CARD_WRITE': syms_c['stub_c_write'],
                'FX_PORT_CARD_CLOSE': syms_c['stub_c_close'],
                'FX_PORT_CARD_MKDIR': syms_c['stub_c_mkdir'],
                'FX_PORT_CARD_UNLINK': syms_c['stub_c_unlink'],
                'FX_PORT_MENU_NAVIGATE_GROUP': syms_c['stub_c_nav_group'],
            }
            smap_c: dict[int, int] = {0x40009900: syms_c['stub_c_mkdir']}
            extra_pgs_c: list[int] = []
            for m in re.finditer(r'#define\s+(FX_PORT_[A-Z0-9_]+)\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)', prof_c):
                k, hv = m.group(1), int(m.group(2), 16)
                if k in (
                    'FX_PORT_PAGE_ROOTS', 'FX_PORT_SETUP_DESCRIPTOR', 'FX_PORT_SETUP_HEADER',
                    'FX_PORT_SETUP_ROWS', 'FX_PORT_SETUP_EVENTS', 'FX_PORT_TEXT_COUNT_ADDR',
                    'FX_PORT_LOCALE_INDEX_ADDR', 'FX_PORT_TEXT_OFFSETS_ROOT',
                    'FX_PORT_TEXT_POOL_ROOT', 'FX_PORT_TEXT_ATTR_ROOT', 'FX_PORT_GUI_MUTEX',
                    'FX_PORT_GUI_COMPOSITOR_CTX', 'FX_PORT_FONT_ENGINE_PTR',
                ):
                    extra_pgs_c.append(hv)
                    extra_pgs_c.append(hv + 0x1000)
                    continue
                if hv < 0x00100000 or hv >= 0xF0000000:
                    continue
                if k in fwd_c:
                    smap_c[hv] = fwd_c[k]
                elif (0x40000000 <= hv < 0x50000000) or any(
                    tok in k for tok in ('FN', 'OPEN', 'READ', 'WRITE', 'CLOSE', 'UNLINK', 'RENAME', 'MKDIR',
                                         'SUBMIT', 'DIRTY', 'ROW', 'DELAY', 'NAVIGATE', 'TEXT', 'SETUP')
                ):
                    smap_c[hv] = 0
            m_dmax = re.search(r'#define\s+FX_PORT_DDR_MAX\s+(?:UINT64_C\()?(0x[0-9a-fA-F]+)', prof_c)
            ddr_max_c = int(m_dmax.group(1), 16) if m_dmax else 0x54000000
            rc_c = _run_elf(
                td_c, 'sub_c', objs_c, 'drv_port_common_closure',
                stub_names_c,
                stub_addrs=smap_c,
                extra_map_pages=extra_pgs_c,
                extra_map_ranges=[(ddr_max_c - 0x80000, 0x80000)],
            )
            self.assertEqual(rc_c, 0, f'sub_c failed at step {rc_c}')

            # --- Sub-driver 8D: AArch64 Unicorn -DFX_UNIVERSAL_CORE=1 closure killing AM129 (port_lifecycle.c:22),
            #     AM135 (port_menu_ui.c:15), and AM138 (port_state.c:39)! ---
            td_d = td / 'sub_d'
            td_d.mkdir()
            drv_d = td_d / 'drv_d.c'
            drv_d.write_text(
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include "port_state.h"\n'
                '#include "port_common.h"\n'
                '#include "port_worker.h"\n'
                '#include "fenestra_core_runtime.h"\n'
                '#include "fenestra_memory.h"\n'
                '#include "fenestra_native_menu.h"\n'
                '#include "fenestra_native_text.h"\n'
                '#include "fenestra_text_regions.h"\n'
                '#include "fenestra_startup_files.h"\n'
                '#include "fenestra_native_visibility.h"\n'
                '#include "fenestra_about.h"\n'
                'static FxPortState g_s;\n'
                'static FxNativeMenu g_core_menu, g_wonder_menu;\n'
                'static FxStartupService g_startup;\n'
                'static FxPtp g_ptp;\n'
                'static FxWorkerWait g_wait;\n'
                'static FxSharedAccounts g_acc;\n'
                'static FxNativeTextBank g_tbank;\n'
                'static uint8_t g_font_buf[64];\n'
                'static uint8_t g_attr_buf[64];\n'
                'static const uint8_t *g_font_ptr = g_font_buf;\n'
                'static uintptr_t g_attr_arr[2];\n'
                'static const uintptr_t *g_attr_ptr = g_attr_arr;\n'
                'static FxNativeEvent g_nav_tbl[3] = {{.event = 1u}, {.event = 0x0010u}, {.event = 0xffffu}};\n'
                'static FxNativePage g_setup_pg;\n'
                'static FxNativeDescriptor g_setup_desc;\n'
                'static uint8_t g_setup_hdr[340];\n'
                'static FxNativeRow g_setup_rows[FX_PORT_MAX_SETUP_ROWS];\n'
                'static FxNativeEvent g_setup_evs[4][FX_NATIVE_EVENTS];\n'
                'static uintptr_t g_setup_ev_ptrs[FX_PORT_MAX_SETUP_ROWS];\n'
                'static void *g_page_roots[4];\n'
                'static FxNativeUi g_dummy_ui;\n'
                'static FxNativeUi *g_find_ui_ret = 0;\n'
                'static int g_ui_vis_ret = 0, g_ui_sub_ret = 0, g_last_arrow_sub = -1;\n'
                'static uint32_t g_last_text_val = 0u, g_cb_rel_calls = 0u, g_tr_core_slot_seen = 0u;\n'
                'static uint32_t g_last_tb_cap = 0u, g_dir_close_ret = 99u;\n'
                'static int g_state_present = 1;\n'
                'static uint32_t g_nvm_status_val = FX_NVM_STATUS_NORMAL;\n'
                'static FxStartupFileProfile g_sf_prof;\n'
                'static FxTextRegions g_tregs;\n'
                'static FxTextRegion g_tslots[FX_CORE_TEXT_SLOT_COUNT];\n'
                'static FxStartupFiles g_sfiles;\n'
                'static FxNativeUiDispatch g_uidisp;\n'
                'static FxPortNvmSpec g_nvm_spec;\n'
                'static uint8_t g_heap_arena[131072] __attribute__((aligned(64)));\n'
                'static uint32_t g_heap_off = 0u;\n'
                'static uint32_t g_nvm_status_calls = 0u;\n'
                'static void (*g_task_fn)(void *) = 0;\n'
                'static void *g_task_arg = 0;\n'
                'static void *m_heap_alloc(uint32_t b, uint32_t f) {\n'
                '    (void)f; uint32_t a = (b + 63u) & ~63u; if (!a) a = 64u;\n'
                '    if (g_heap_off + a > sizeof(g_heap_arena)) return 0;\n'
                '    void *p = g_heap_arena + g_heap_off; g_heap_off += a; return p;\n'
                '}\n'
                'static void m_heap_free(void *p) { (void)p; }\n'
                'static void m_cb_rel(void *p) { (void)p; ++g_cb_rel_calls; }\n'
                'static FxPortHal g_hal = {\n'
                '    .menu = { .state_magic = 0x46585053u, .nav_terminal = 0xffffu, .nav_back_event = 0x0010u, .nav_select_events = {1u, 2u, 3u, 4u},\n'
                '              .setup_row_id_fenestra = 0x7001u, .setup_row_id_wonder = 0x7002u },\n'
                '};\n'
                'static FxPortBoardProfile g_brd = {\n'
                '    .ddr_min = 0x50000000ULL, .ddr_max = 0x54000000ULL,\n'
                '    .setup_page_id = 0u, .setup_stock_row_count = FX_PORT_MAX_SETUP_ROWS, .setup_template_row_index = 0u,\n'
                '    .stock_text_count = 3000u, .stock_language_count = 2u, .menu_stay_selector = 0x9999u,\n'
                '};\n'
                'static FxPortServicesV4 g_svc = {\n'
                '    .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4),\n'
                '    .hal = &g_hal, .board = &g_brd,\n'
                '};\n'
                'const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }\n'
                'FxNvmVirtualStore *fx_core_nvm_store(void) { return (FxNvmVirtualStore *)(uintptr_t)0x52000200u; }\n'
                'FxResult fx_nvm_virtual_activate(FxNvmVirtualStore *st, const FxNvmVirtualIO *io, const FxNvmReplaySpec *sp, uint32_t n) { (void)st; (void)io; (void)sp; (void)n; return FX_OK; }\n'
                'FxResult fx_nvm_virtual_activate_scanned(FxNvmVirtualStore *st, const FxNvmVirtualIO *io, const FxNvmVirtualDirScan *dir, const FxNvmReplaySpec *sp, uint32_t n) {\n'
                '    (void)st; (void)io; (void)sp; (void)n;\n'
                '    g_brd.card_dir_close = 0u;\n'
                '    if (dir && dir->dir_close) g_dir_close_ret = dir->dir_close(1);\n'
                '    return FX_OK;\n'
                '}\n'
                'FxResult fx_nvm_virtual_poll_flush(FxNvmVirtualStore *st, uint64_t now, int f) { (void)st; (void)now; (void)f; return FX_OK; }\n'
                'FxResult fx_nvm_virtual_clear(FxNvmVirtualStore *st, const FxNvmReplaySpec *sp, uint32_t n) { (void)st; (void)sp; (void)n; return FX_OK; }\n'
                'uint32_t fx_nvm_virtual_status(const FxNvmVirtualStore *st, int act, int clr) { (void)st; (void)act; (void)clr; ++g_nvm_status_calls; return g_nvm_status_val; }\n'
                'FxCoreRuntime *fx_core_runtime(void) { return (FxCoreRuntime *)(uintptr_t)0x52000100u; }\n'
                'FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *o) { (void)s; if (o) *o = 0; return (FxCoreRuntime *)(uintptr_t)0x52000100u; }\n'
                'void fx_core_runtime_release(FxCoreRuntime *r) { (void)r; }\n'
                'void *fx_core_subsys(FxCoreRuntime *r, uint32_t k) {\n'
                '    (void)r;\n'
                '    switch (k) {\n'
                '        case FX_CORE_SUB_MENU: return &g_core_menu;\n'
                '        case FX_CORE_SUB_WONDER: return &g_wonder_menu;\n'
                '        case FX_CORE_SUB_STARTUP: return &g_startup;\n'
                '        case FX_CORE_SUB_STARTUP_FILES: return &g_sfiles;\n'
                '        case FX_CORE_SUB_PTP: return &g_ptp;\n'
                '        case FX_CORE_SUB_ACCOUNTS: return &g_acc;\n'
                '        case FX_CORE_SUB_LOADER_WAIT: return &g_wait;\n'
                '        case FX_CORE_SUB_TEXT_REGIONS: return &g_tregs;\n'
                '        case FX_CORE_SUB_UI_DISPATCH: return &g_uidisp;\n'
                '        case FX_CORE_SUB_TEXT_SLOT_0: return &g_tslots[0];\n'
                '        case FX_CORE_SUB_TEXT_SLOT_1: return &g_tslots[1];\n'
                '        case FX_CORE_SUB_TEXT_SLOT_2: return &g_tslots[2];\n'
                '        case FX_CORE_SUB_TEXT_SLOT_3: return &g_tslots[3];\n'
                '        case FX_CORE_SUB_COUNT: return (void *)(uintptr_t)0x52009999u; /* kills AM726 slot <= FX_CORE_TEXT_SLOT_COUNT! */\n'
                '        default: return 0;\n'
                '    }\n'
                '}\n'
                'FxModuleBus *fx_core_module_bus(void) { return 0; }\n'
                'void fx_core_image_bounds(FxImageBounds *o) { memset(o, 0, sizeof(*o)); }\n'
                'FxRetainedAccount fx_shared_loader_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }\n'
                'FxRetainedAccount fx_shared_text_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }\n'
                'void fx_observation_init(FxObservation *o) { (void)o; }\n'
                'FxResult fx_startup_files(FxStartupIO *i, FxStartupFiles *sf) { (void)i; (void)sf; return FX_OK; }\n'
                'FxResult fx_module_manager_freeze(FxModuleManager *m) { (void)m; return FX_OK; }\n'
                'void fx_startup_files_set_clean_epoch(const FxStartupIO *i, uint32_t ep) { (void)i; (void)ep; }\n'
                'uint32_t fx_native_ui_page_open(void *p) { (void)p; return 1u; }\n'
                'int fx_native_ui_page_matches(const FxNativeUi *u, const FxNativePage *p) { (void)u; (void)p; return 1; }\n'
                'int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t p, uint32_t r) { (void)u; (void)p; (void)r; return g_ui_vis_ret; }\n'
                'int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t r) { (void)u; (void)r; return g_ui_sub_ret; }\n'
                'uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t r, int *e) { (void)u; (void)r; (void)e; return 0u; }\n'
                'FxResult fx_native_row_visibility(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int vis) { (void)v; (void)p; (void)r; (void)vis; return FX_OK; }\n'
                'FxResult fx_native_row_arrow(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int s) { (void)v; (void)p; (void)r; g_last_arrow_sub = s; return FX_OK; }\n'
                'FxResult fx_native_row_value_visibility(const FxNativeVisibilityProfile *v, FxNativePage *p, uint32_t r, int vis) { (void)v; (void)p; (void)r; (void)vis; return FX_OK; }\n'
                'FxResult fx_native_row_reflow(const FxNativeLayoutProfile *l, FxNativePage *p) { (void)l; (void)p; return FX_OK; }\n'
                'uint32_t fx_native_apps_value(FxNativeApps *a, const FxNativePage *p, uint32_t r, int *e) { (void)a; (void)p; (void)r; (void)e; return 0u; }\n'
                'const FxAboutEasterEgg *fx_about_get_fenestra_easter_egg(void) { return 0; }\n'
                'FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; return (FxFileObserver){0}; }\n'
                'FxResult fx_native_text_bank_create(FxIndexMemory m, const uint8_t *f, const uintptr_t *a, uint32_t st, uint32_t sl, uint32_t cap, uint8_t df, uint8_t da, FxNativeTextBank **out) {\n'
                '    (void)m; (void)f; (void)a; (void)st; (void)sl; (void)df; (void)da;\n'
                '    g_last_tb_cap = cap;\n'
                '    g_tbank.fonts = g_font_buf; g_tbank.attributes = g_attr_arr; *out = &g_tbank; return FX_OK;\n'
                '}\n'
                'void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m; (void)b; }\n'
                'FxResult fx_native_text_bank_grow(FxIndexMemory m, FxNativeTextBank *o, uint32_t r, FxNativeTextBank **n) { (void)m; (void)o; (void)r; (void)n; return FX_BUDGET; }\n'
                'FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *s, const void *b, uintptr_t n) {\n'
                '    (void)r; (void)b; (void)n; if (s == &g_tslots[FX_CORE_TEXT_SLOT_CORE]) ++g_tr_core_slot_seen; return FX_OK;\n'
                '}\n'
                'int fx_text_regions_contains(const FxTextRegions *r, uintptr_t a, uintptr_t b, uint32_t *v) { (void)r; (void)a; (void)b; (void)v; return 0; }\n'
                'int fx_native_text_lookup(const FxNativeTextBank *b, uint32_t id, const uint16_t **t, uint32_t *n) { (void)b; (void)id; (void)t; (void)n; return 0; }\n'
                'FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r, uint32_t l, uint32_t v, int e, FxNativeUi *u) {\n'
                '    (void)p; (void)pg; (void)r; (void)l; (void)e; (void)u; g_last_text_val = v; return FX_OK;\n'
                '}\n'
                'uint32_t fx_native_ui_page_close(void *p) { (void)p; return 1u; }\n'
                'FxNativeUi *fx_native_ui_find_page(uint32_t id) { (void)id; return g_find_ui_ret; }\n'
                'FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t id) { (void)u; (void)id; return 0; }\n'
                'int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **t, uint32_t *n) { (void)u; (void)id; (void)t; (void)n; return 0; }\n'
                'uint32_t fx_native_ui_open_page(FxNativeUi *u, uint32_t id) { (void)u; (void)id; return 0u; }\n'
                'FxResult fx_native_ui_prepare_navigation(FxNativeUi *u, const FxNativePage *p, uint32_t *d) { (void)u; (void)p; (void)d; return FX_EMPTY; }\n'
                'int fx_native_ui_text_ready(const FxNativeUi *u, uint32_t id) { (void)u; (void)id; return 0; }\n'
                'FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *s) { (void)d; (void)p; (void)s; return FX_OK; }\n'
                'void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }\n'
                'void fx_native_display_clear_all(void) {}\n'
                'void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }\n'
                'int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }\n'
                'FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c; (void)p; return FX_OK; }\n'
                'FxNativePage *fx_native_apps_page(FxNativeApps *a, uint32_t id) { (void)a; (void)id; return 0; }\n'
                'FxNativeUi *fx_port_module_ui(uint32_t idx, int create) { (void)idx; (void)create; return 0; }\n'
                'FxNativeUi *fx_ui_dispatch_find_page(const FxNativeUiDispatch *d, uint32_t id) { (void)d; (void)id; return 0; }\n'
                'FxNativePage *fx_port_apps_page(FxPortState *s, uint32_t id) { (void)s; (void)id; return 0; }\n'
                'int fx_native_apps_text(FxNativeApps *a, uint32_t id, const uint16_t **t, uint32_t *n) { (void)a; (void)id; (void)t; (void)n; return 0; }\n'
                'void fx_native_apps_prepare_nav(FxNativeApps *a, uint32_t id) { (void)a; (void)id; }\n'
                'FxAboutState *fx_port_about_ensure(FxPortState *s) { (void)s; return 0; }\n'
                'uint32_t fx_port_about_open_action(void *p) { (void)p; return 1u; }\n'
                'uint32_t fx_port_manage_modules(void *p) { (void)p; return 1u; }\n'
                'void fx_port_ptp_set_enabled(FxPortState *s, int e) { (void)s; (void)e; }\n'
                'void fx_port_ptp_poll(void) {}\n'
                'const FxPlatform *fx_platform_target(void) { return 0; }\n'
                'void fx_port_lifecycle_poll(FxPortState *s) { (void)s; }\n'
                'FxResult fx_port_task_start(FxPortTaskScope *t, void (*fn)(void *), void *c, void *st, uint32_t sz) {\n'
                '    (void)t; (void)st; (void)sz; g_task_fn = fn; g_task_arg = c; return FX_OK;\n'
                '}\n'
                'FxResult fx_port_task_delay_ticks(uint32_t t) {\n'
                '    (void)t;\n'
                '    uint32_t rc = g_nvm_status_calls ? 3u : (atomic_load(&g_s.slot_readers) ? 6u : (atomic_load(&g_s.menu_attached) ? 7u : 0u));\n'
                '    ((void (*)(uint32_t))(uintptr_t)0x4000ff00u)(rc);\n'
                '    return FX_OK;\n'
                '}\n'
                'int fx_resident_step(FxResident *r, uint64_t n, uint32_t p, int s, void (*pl)(FxPlatformOwner *, uint64_t), void (*sp)(FxPlatformOwner *), void (*ft)(FxPlatformOwner *, FxResult)) { (void)r; (void)n; (void)p; (void)s; (void)pl; (void)sp; (void)ft; return 0; }\n'
                'uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }\n'
                'const char *fx_resident_identity(const FxResident *r) { (void)r; return ""; }\n'
                'int fx_resident_request_stop_edge(FxResident *r, uint32_t f) { (void)r; (void)f; return 0; }\n'
                'void fx_platform_pulse(FxPlatformOwner *o, uint64_t t) { (void)o; (void)t; }\n'
                'void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; }\n'
                'uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }\n'
                'uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { (void)w; return 0u; }\n'
                'const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return ""; }\n'
                'FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t ms) { (void)w; (void)p; (void)ms; return FX_OK; }\n'
                'void fx_worker_wait_signal(void *w) { (void)w; }\n'
                'uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 0u; }\n'
                'FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t d, uint32_t *e) { (void)w; (void)t; (void)d; if (e) *e = 1u; return FX_OK; }\n'
                'void fx_module_manager_resume(FxModuleManager *m) { (void)m; }\n'
                'void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }\n'
                'int fx_card_port_boot_aborted(void) { return 0; }\n'
                'int fx_card_port_card_mounted(void) { return 1; }\n'
                'void fx_card_port_wait_boot(void) {}\n'
                'void fx_card_port_notify_shutdown(void) {}\n'
                'void fx_card_port_cancel_shutdown(void) {}\n'
                'uintptr_t fx_card_port_state_get(void) { return g_state_present ? (uintptr_t)&g_s : 0u; }\n'
                'uintptr_t fx_card_port_state_publish(uintptr_t p) { return p; }\n'
                'FxResult fx_port_start_modules(void *s) { (void)s; return FX_OK; }\n'
                'FxResult fx_port_startup_stop(void *s, uint32_t ep) { (void)s; (void)ep; return FX_OK; }\n'
                'void fx_port_startup_reset(FxPortState *s) { (void)s; }\n'
                'void fx_port_load_once(FxPortState *s) { (void)s; }\n'
                'void fx_port_ptp_init(FxPtp *p) { (void)p; }\n'
                'FxResult fx_port_startup_health(void *s) { (void)s; return FX_OK; }\n'
                'uint64_t fx_port_startup_token(void *s) { (void)s; return 0u; }\n'
                'const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) { (void)s; return &g_sf_prof; }\n'
                'extern int fx_card_port_nvm_clear(void);\n'
                'extern int fx_card_port_nvm_on_latch(void);\n'
                'uint32_t drv_sub8d_v4_killers(void) {\n'
                '    g_s.runtime = (FxCoreRuntime *)(uintptr_t)0x52000100u;\n'
                '    g_s.magic = 0x46585053u; g_s.installed = 1u;\n'
                '    g_attr_arr[0] = (uintptr_t)g_attr_buf; g_attr_arr[1] = (uintptr_t)g_attr_buf;\n'
                '    g_brd.heap_allocate = (uintptr_t)m_heap_alloc;\n'
                '    g_brd.heap_release = (uintptr_t)m_heap_free;\n'
                '    g_brd.page_roots = (uintptr_t)g_page_roots;\n'
                '    g_brd.font_map_root = (uintptr_t)&g_font_ptr;\n'
                '    g_brd.text_attr_root = (uintptr_t)&g_attr_ptr;\n'
                '    g_brd.menu_nav_table = (uintptr_t)g_nav_tbl;\n'
                '    g_setup_evs[0][0].event = 0x0001u;\n'
                '    g_setup_evs[0][1].event = 0x0010u;\n'
                '    g_setup_evs[0][2].event = 0xffffu;\n'
                '    for (uint32_t i = 0u; i < FX_PORT_MAX_SETUP_ROWS; ++i) g_setup_ev_ptrs[i] = (uintptr_t)g_setup_evs[0];\n'
                '    g_setup_desc.header = (uintptr_t)g_setup_hdr;\n'
                '    g_setup_desc.rows = (uintptr_t)g_setup_rows;\n'
                '    g_setup_desc.events = (uintptr_t)g_setup_ev_ptrs;\n'
                '    g_setup_desc.count = FX_PORT_MAX_SETUP_ROWS;\n'
                '    g_setup_pg.identity = (100u << 16);\n'
                '    g_setup_pg.descriptor = (uintptr_t)&g_setup_desc;\n'
                '    g_page_roots[2] = &g_setup_pg;\n'
                '    g_brd.setup_descriptor = (uintptr_t)&g_setup_desc;\n'
                '    g_brd.setup_header = (uintptr_t)g_setup_hdr;\n'
                '    g_brd.setup_rows = (uintptr_t)g_setup_rows;\n'
                '    g_brd.setup_events = (uintptr_t)g_setup_ev_ptrs;\n'
                '    /* 1. AM138 (port_state.c:39), AM725 (L91), AM726 (L160), AM730 (L221), AM714 (port_menu_ui.c:406), AM732 (port_state.c:407), AM779 (port_nvm_guard_glue.c:99)! */\n'
                '    g_brd.card_open = 0u;\n'
                '    if (fx_port_raw_card_open("A:\\\\X", 0u, 0u) != -1) return 1u;\n'
                '    /* AM776 (port_state.c:86 b && b->heap_allocate -> ||) & AM781 (port_state.c:369 sr == FX_BUSY -> !=)! */\n'
                '    g_brd.heap_allocate = 0u;\n'
                '    if (fx_port_allocate(16u) != 0) return 18u;\n'
                '    g_brd.heap_allocate = (uintptr_t)m_heap_alloc;\n'
                '    static FxPortServices d_svc_ret;\n'
                '    memset(&d_svc_ret, 0, sizeof(d_svc_ret));\n'
                '    if (fx_port_stop_retained_service(&d_svc_ret) != 0) return 19u;\n'
                '    /* AM831 (port_nvm_guard_glue.c:77 !b || !b->card_dir_close return 1u -> 0u)! */\n'
                '    g_nvm_spec.allocate = g_nvm_spec.release = g_nvm_spec.open = g_nvm_spec.read = 1u;\n'
                '    g_nvm_spec.write = g_nvm_spec.close = g_nvm_spec.unlink = g_nvm_spec.mkdir = 1u;\n'
                '    g_brd.card_dir_open = g_brd.card_dir_next = g_brd.card_dir_close = 1u;\n'
                '    g_svc.nvm = &g_nvm_spec;\n'
                '    g_dir_close_ret = 99u;\n'
                '    (void)fx_card_port_nvm_on_latch();\n'
                '    g_svc.nvm = 0;\n'
                '    g_brd.card_dir_open = g_brd.card_dir_next = g_brd.card_dir_close = 0u;\n'
                '    if (g_dir_close_ret != 1u) return 41u;\n'
                '    g_svc.callbacks.release = m_cb_rel;\n'
                '    fx_port_release((void *)(uintptr_t)0x52000400u);\n'
                '    g_svc.callbacks.release = 0;\n'
                '    if (g_cb_rel_calls != 1u) return 11u; /* kills AM725! */\n'
                '    if (fx_port_core_text_region(&g_s, FX_CORE_TEXT_SLOT_COUNT) != 0) return 12u; /* kills AM726! */\n'
                '    g_state_present = 0;\n'
                '    if (fx_port_menu_observation_boot() != 1u) return 13u; /* kills AM730! */\n'
                '    if (fx_port_menu_page(2u, FX_NATIVE_EXTENSION_PAGE_LIMIT) == 0) return 14u; /* kills AM714! */\n'
                '    g_tr_core_slot_seen = 0u;\n'
                '    if (!fx_port_ensure_early_state()) return 15u;\n'
                '    if (g_tr_core_slot_seen != 0u) return 16u; /* kills AM732 (core_rx_end==core_rx_begin==0)! */\n'
                '    g_state_present = 1;\n'
                '    g_svc.nvm = 0;\n'
                '    if (fx_card_port_nvm_clear() != (int)FX_STATE) return 17u; /* kills AM779 (store!=0, sp==0)! */\n'
                '    /* 2. AM135 (port_menu_ui.c:15) + AM710 (L264 setup_stock_row_count == FX_PORT_MAX_SETUP_ROWS) + AM762 (L369 <= FX_NATIVE_TEXT_LIMIT)! */\n'
                '    g_svc.safe_format = 0; g_svc.nvm = 0; g_svc.install = 0;\n'
                '    g_brd.stock_text_count = FX_NATIVE_TEXT_LIMIT;\n'
                '    g_last_tb_cap = 0u;\n'
                '    fx_port_try_install_menu();\n'
                '    if (g_last_tb_cap != FX_NATIVE_TEXT_LIMIT) return 42u; /* kills AM762 (<= -> <)! */\n'
                '    g_brd.stock_text_count = 3000u;\n'
                '    atomic_store(&g_s.menu_attached, 0u); atomic_store(&g_s.menu_claiming, 0u);\n'
                '    fx_port_try_install_menu();\n'
                '    if (g_core_menu.descriptor.count != 6u) return 20u + g_core_menu.descriptor.count;\n'
                '    /* 3. AM720 (L127 startup->phase == FX_STARTUP_IO_ERROR -> !=), AM715 (L105 CLEARED == -> !=), AM716 (L141 visible && submenu -> ||), AM718 (L199 enable_toggle !interactive return 1u -> 0u)! */\n'
                '    atomic_store(&g_startup.phase, FX_STARTUP_READY);\n'
                '    atomic_store(&g_startup.inspect_requested, 0u);\n'
                '    (void)fx_port_page_opened(&g_core_menu.page);\n'
                '    if (atomic_load(&g_startup.inspect_requested) != 0u) return 31u; /* kills AM720! */\n'
                '    g_svc.nvm = &g_nvm_spec; g_nvm_status_val = FX_NVM_STATUS_NORMAL;\n'
                '    FxNativeRow r7ffa = {{0}}; r7ffa.word[6] = 0x7ffau;\n'
                '    FxNativeDescriptor d7ffa = {.rows = (uintptr_t)&r7ffa, .count = 1u};\n'
                '    FxNativePage p7ffa = {.identity = (0x7050u << 16), .descriptor = (uintptr_t)&d7ffa};\n'
                '    g_last_text_val = 0u;\n'
                '    (void)fx_port_page_opened(&p7ffa);\n'
                '    g_svc.nvm = 0;\n'
                '    if (g_last_text_val != 3000u + 13u) return 32u; /* kills AM715! */\n'
                '    g_find_ui_ret = &g_dummy_ui; g_ui_vis_ret = 1; g_ui_sub_ret = 0; g_last_arrow_sub = -1;\n'
                '    (void)fx_port_page_opened(&p7ffa);\n'
                '    g_find_ui_ret = 0;\n'
                '    if (g_last_arrow_sub != 0) return 33u; /* kills AM716! */\n'
                '    atomic_store(&g_startup.phase, FX_STARTUP_UNCHECKED);\n'
                '    const FxNativeEvent *r0ev = (const FxNativeEvent *)g_core_menu.events[0];\n'
                '    uint32_t (*en_fn)(void *) = 0;\n'
                '    for (uint32_t k = 0u; k < FX_NATIVE_EVENTS && r0ev[k].event != 0xffffu; ++k)\n'
                '        if (r0ev[k].callback) { en_fn = (uint32_t (*)(void *))r0ev[k].callback; break; }\n'
                '    if (!en_fn || en_fn(&g_core_menu.page) != 1u) return 34u; /* kills AM718! */\n'
                '    /* 4. AM129 (port_lifecycle.c:22 svc && svc->nvm -> ||) + AM734 (port_lifecycle.c:132 !menu_attached && !shutting_down -> ||)! */\n'
                '    if (!g_task_fn) return 4u;\n'
                '    atomic_store(&g_s.menu_attached, 0u); atomic_store(&g_s.menu_claiming, 0u);\n'
                '    (void)fx_startup_service_begin_shutdown(&g_startup);\n'
                '    g_nvm_status_calls = 0u;\n'
                '    g_task_fn(g_task_arg); /* halts at 0x4000ff00 -> HALT_ADDR with x0 = 0u (else 3u/6u/7u) */\n'
                '    return 5u;\n'
                '}\n',
                encoding='utf-8',
                newline='\n',
            )
            objs_d = _compile_a64_objects(
                clang,
                td_d,
                [
                    drv_d,
                    ROOT / 'src' / 'platform' / 'common' / 'port_state.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_menu_ui.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_lifecycle.c',
                    ROOT / 'src' / 'platform' / 'common' / 'port_nvm_guard_glue.c',
                    ROOT / 'src' / 'native_menu.c',
                    ROOT / 'src' / 'startup_service.c',
                    ROOT / 'src' / 'startup.c',
                    ROOT / 'src' / 'memory.c',
                ],
                [
                    *base_a64_flags,
                    '-DFX_FREESTANDING=1', '-DFX_UNIVERSAL_CORE=1',
                    '-I', str(ROOT / 'include'),
                    '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src' / 'platform' / 'common'),
                ],
                prefix='od',
            )
            rc_d = _run_elf(
                td_d, 'sub_d', objs_d, 'drv_sub8d_v4_killers',
                [],
                stub_addrs={0x4000ff00: HALT_ADDR},
                attach_at=False,
            )
            self.assertEqual(rc_d, 0, f'sub_d failed at step {rc_d}')

    def test_09_core_o2_branch_closure_pure(self) -> None:
        """Exhaustive behavioral contract & boundary-branch closure for pure freestanding Core C11 modules:
        overlay, overlay_ranges (FNR1+FNR2), overlay_bulk, nor, nor_cpu, capture_profile,
        video_configuration, module_load_buffer, file_card, accounting, runtime, loader, exec, settings."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra.h"
#include "fenestra_accounting.h"
#include "fenestra_accounting_service.h"
#include "fenestra_capture.h"
#include "fenestra_debug.h"
#include "fenestra_exec.h"
#include "fenestra_file_card.h"
#include "fenestra_loader.h"
#include "fenestra_memory.h"
#include "fenestra_module.h"
#include "fenestra_module_load_buffer.h"
#include "fenestra_nor.h"
#include "fenestra_nor_cpu.h"
#include "fenestra_overlay.h"
#include "fenestra_overlay_bulk.h"
#include "fenestra_overlay_ranges.h"
#include "fenestra_records.h"
#include "fenestra_settings.h"
#include "fenestra_sha256.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_video_configuration.h"

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }
static void sha256_of(const void *p, uint32_t n, uint8_t out[32]) {
    FxSha256 h; fx_sha256_init(&h); assert(fx_sha256_update(&h, p, n) == FX_OK); fx_sha256_final(&h, out);
}

/* ======================== 1. overlay.c + overlay_bulk.c ======================== */
typedef struct {
    FxOverlay *ov;
    uint32_t next_tok;
    int reserve_mode; /* 0=ok, 1=fail_clean, 2=fail_leak, 3=null_data, 4=zero_cap, 5=zero_tok, 6=overlap_ov, 7=overlap_orig, 8=dup_tok, 9=short_cap, 10=panic_inside, 11=huge_cap */
    int release_mode; /* 0=ok, 1=fail, 2=panic_inside */
    int policy_mode;  /* 0=ok, 1=deny, 2=panic_inside */
    uint8_t *orig_ptr;
    uint64_t last_tok;
    void *ptrs[64];
} OvCtx;

static FxResult ov_reserve(void *c, uint32_t bytes, FxOverlayAllocation *out) {
    OvCtx *ctx = (OvCtx *)c;
    if (ctx->reserve_mode == 1) return FX_BUDGET;
    if (ctx->reserve_mode == 2) { out->data = (uint8_t *)ctx; out->capacity = bytes; out->token = 999u; return FX_BUDGET; }
    if (ctx->reserve_mode == 3) { out->data = NULL; out->capacity = bytes; out->token = ++ctx->next_tok; return FX_OK; }
    if (ctx->reserve_mode == 4) { out->data = (uint8_t *)malloc(bytes); out->capacity = 0u; out->token = ++ctx->next_tok; ctx->ptrs[ctx->next_tok & 63u] = out->data; return FX_OK; }
    if (ctx->reserve_mode == 5) { out->data = (uint8_t *)malloc(bytes); out->capacity = bytes; out->token = 0u; ctx->ptrs[63] = out->data; return FX_OK; }
    if (ctx->reserve_mode == 6) { out->data = (uint8_t *)ctx->ov; out->capacity = bytes; out->token = ++ctx->next_tok; return FX_OK; }
    if (ctx->reserve_mode == 7) { out->data = ctx->orig_ptr; out->capacity = bytes; out->token = ++ctx->next_tok; return FX_OK; }
    if (ctx->reserve_mode == 8) { uint8_t *p = (uint8_t *)calloc(1, bytes); out->data = p; out->capacity = bytes; out->token = ctx->last_tok; ctx->ptrs[62] = p; return FX_OK; }
    if (ctx->reserve_mode == 9) { uint8_t *p = (uint8_t *)calloc(1, bytes); uint32_t t = ++ctx->next_tok; ctx->ptrs[t & 63u] = p; out->data = p; out->capacity = bytes > 1u ? bytes - 1u : 0u; out->token = t; return FX_OK; }
    if (ctx->reserve_mode == 10) { uint8_t *p = (uint8_t *)calloc(1, bytes); uint32_t t = ++ctx->next_tok; ctx->ptrs[t & 63u] = p; out->data = p; out->capacity = bytes; out->token = t; fx_overlay_panic(ctx->ov, FX_IO); return FX_OK; }
    if (ctx->reserve_mode == 11) { uint8_t *p = (uint8_t *)calloc(1, bytes); uint32_t t = ++ctx->next_tok; ctx->ptrs[t & 63u] = p; out->data = p; out->capacity = bytes + 500000u; out->token = t; return FX_OK; }
    uint32_t t = ++ctx->next_tok;
    uint8_t *p = (uint8_t *)calloc(1, bytes ? bytes : 1u);
    assert(p != NULL);
    ctx->ptrs[t & 63u] = p;
    ctx->last_tok = t;
    out->data = p; out->capacity = bytes ? bytes : 1u; out->token = t;
    return FX_OK;
}
static FxResult ov_release(void *c, uint64_t tok) {
    OvCtx *ctx = (OvCtx *)c;
    if (ctx->release_mode == 1) return FX_CLOSE;
    if (ctx->release_mode == 2) fx_overlay_panic(ctx->ov, FX_IO);
    if (tok < 64u && ctx->ptrs[tok]) { free(ctx->ptrs[tok]); ctx->ptrs[tok] = NULL; }
    return FX_OK;
}
static FxResult ov_policy(void *c, uint32_t id, FxOverlayActor a, uint64_t lease,
                          const uint8_t *data, uint32_t bytes, const uint8_t schema[32]) {
    (void)id; (void)a; (void)lease; (void)data; (void)bytes; (void)schema;
    OvCtx *ctx = (OvCtx *)c;
    if (ctx->policy_mode == 1) return FX_CAPABILITY;
    if (ctx->policy_mode == 2) { fx_overlay_panic(ctx->ov, FX_IO); return FX_OK; }
    return FX_OK;
}
static void ov_free_leaks(OvCtx *ctx) {
    for (uint32_t i = 0; i < 64u; ++i) { if (ctx->ptrs[i]) { free(ctx->ptrs[i]); ctx->ptrs[i] = NULL; } }
}

typedef struct {
    FxOverlay *ov;
    const uint8_t *data;
    uint32_t len, pos;
    int read_mode;  /* 0=ok, 1=err, 2=zero, 3=over, 4=extra_eof, 5=quiesce_ov, 6=panic_ov */
    int close_mode; /* 0=ok, 1=err, 2=quiesce_ov, 3=panic_ov */
} BulkSrcCtx;
static FxResult bulk_read(void *c, void *dst, uint32_t req, uint32_t *done) {
    BulkSrcCtx *b = (BulkSrcCtx *)c;
    *done = 0u;
    if (b->read_mode == 5) { fx_overlay_stop(b->ov); return FX_OK; }
    if (b->read_mode == 6) { fx_overlay_panic(b->ov, FX_IO); return FX_OK; }
    if (b->read_mode == 1) return FX_IO;
    if (b->read_mode == 2) return FX_OK;
    if (b->read_mode == 3) { *done = req + 1u; return FX_OK; }
    if (b->pos >= b->len) {
        if (b->read_mode == 4) { *(uint8_t *)dst = 0x55; *done = 1u; }
        return FX_OK;
    }
    uint32_t n = b->len - b->pos;
    if (n > req) n = req;
    if (n > 16u) n = 16u;
    memcpy(dst, b->data + b->pos, n);
    b->pos += n; *done = n;
    return FX_OK;
}
static FxResult bulk_close(void *c) {
    BulkSrcCtx *b = (BulkSrcCtx *)c;
    if (b->close_mode == 1) return FX_CLOSE;
    if (b->close_mode == 2) { b->ov->phase = FX_OVERLAY_QUIESCING; return FX_OK; }
    if (b->close_mode == 3) { fx_overlay_panic(b->ov, FX_IO); return FX_OK; }
    return FX_OK;
}

static void test_overlay_and_bulk_closure(void) {
    static FxOverlay ov;
    static uint8_t big_orig[FX_OVERLAY_HASH_STEP + 64u];
    static uint8_t orig2[32];
    for (uint32_t i = 0; i < sizeof(big_orig); ++i) big_orig[i] = (uint8_t)(i * 7u + 3u);
    memset(orig2, 0x42, sizeof(orig2));
    uint8_t big_sha[32], orig2_sha[32], repl_sha[32], bad_sha[32];
    sha256_of(big_orig, sizeof(big_orig), big_sha);
    sha256_of(orig2, sizeof(orig2), orig2_sha);
    uint8_t repl[32]; memset(repl, 0xAB, sizeof(repl));
    sha256_of(repl, sizeof(repl), repl_sha);
    memset(bad_sha, 0xEE, 32u);

    OvCtx ctx = {.ov = &ov, .orig_ptr = orig2};
    FxOverlayMemory mem = {&ctx, ov_reserve, ov_release};
    FxOverlayPolicy pol = {&ctx, ov_policy};

    /* fx_overlay_panic guards */
    assert(fx_overlay_panic(NULL, FX_IO) == FX_ARGUMENT);
    fx_overlay_init(&ov, 1u, 100000u, mem, pol);
    assert(fx_overlay_panic(&ov, FX_OK) == FX_STATE);
    assert(fx_overlay_panic(&ov, FX_IO) == FX_STATE); /* sticky first_fault */

    /* fx_overlay_register exhaustive guards */
    fx_overlay_init(&ov, 0u, 100000u, mem, pol);
    FxOverlayTargetSpec sp = {0};
    assert(fx_overlay_register(NULL, &sp) == FX_ARGUMENT);
    assert(fx_overlay_register(&ov, NULL) == FX_ARGUMENT);
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* gen==0 */
    fx_overlay_init(&ov, 1u, 100000u, mem, pol);
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* id==0 */
    sp.id = 1u; assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* pub==0 */
    sp.publisher = 10u; assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* orig==NULL */
    sp.original = orig2; sp.original_bytes = FX_OVERLAY_OBJECT_LIMIT + 1u; sp.max_bytes = 64u;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT);
    sp.original_bytes = sizeof(orig2); sp.max_bytes = 0u;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT);
    sp.max_bytes = FX_OVERLAY_OBJECT_LIMIT + 1u;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT);
    sp.max_bytes = 64u; sp.flags = 4u;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT);
    sp.flags = 0u; sp.original = (const uint8_t *)&ov;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* overlap s */
    sp.original = orig2; memcpy(sp.original_sha256, orig2_sha, 32u);
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* empty binding */
    sp.binding[0] = ' '; assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* <33 */
    sp.binding[0] = 127; assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* >126 */
    memset(sp.binding, 'a', sizeof(sp.binding));
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* no NUL */
    memset(sp.binding, 0, sizeof(sp.binding)); strcpy(sp.binding, "ov.one"); sp.binding[10] = 'x';
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* trailing non-zero */
    sp.binding[10] = 0; sp.flags = FX_OVERLAY_MODEL;
    assert(fx_overlay_register(&ov, &sp) == FX_ARGUMENT); /* zero schema */
    sp.schema_sha256[0] = 0x55u;
    assert(fx_overlay_register(&ov, &sp) == FX_OK);
    assert(fx_overlay_register(&ov, &sp) == FX_BUSY); /* dup id */
    sp.id = 2u; assert(fx_overlay_register(&ov, &sp) == FX_BUSY); /* dup binding */
    /* Fill 32 targets -> FX_BUDGET */
    for (uint32_t i = 2u; i <= FX_OVERLAY_TARGETS; ++i) {
        FxOverlayTargetSpec s2 = sp; s2.id = i; s2.flags = 0u;
        memset(s2.binding, 0, sizeof(s2.binding));
        snprintf(s2.binding, sizeof(s2.binding), "ov.%u", i);
        assert(fx_overlay_register(&ov, &s2) == FX_OK);
    }
    sp.id = 99u; memset(sp.binding, 0, sizeof(sp.binding)); strcpy(sp.binding, "ov.extra");
    assert(fx_overlay_register(&ov, &sp) == FX_BUDGET);

    /* fx_overlay_activate exhaustive: null, gen0, empty, missing callbacks, multi-step BUSY, bad sha */
    assert(fx_overlay_activate(NULL) == FX_ARGUMENT);
    fx_overlay_init(&ov, 0u, 100000u, mem, pol);
    assert(fx_overlay_activate(&ov) == FX_ARGUMENT);
    fx_overlay_init(&ov, 1u, 100000u, (FxOverlayMemory){0}, pol);
    assert(fx_overlay_activate(&ov) == FX_EMPTY);
    sp.id = 1u; sp.flags = FX_OVERLAY_SAME_SIZE; sp.original = big_orig; sp.original_bytes = sizeof(big_orig);
    sp.max_bytes = sizeof(big_orig); memcpy(sp.original_sha256, big_sha, 32u);
    memset(sp.binding, 0, sizeof(sp.binding)); strcpy(sp.binding, "ov.big");
    assert(fx_overlay_register(&ov, &sp) == FX_OK);
    assert(fx_overlay_activate(&ov) == FX_CAPABILITY); /* no reserve */
    ov.memory.context = &ctx;
    ov.memory.reserve = ov_reserve;
    assert(fx_overlay_activate(&ov) == FX_CAPABILITY); /* no release */
    ov.memory.release = ov_release; ov.policy.check = NULL;
    assert(fx_overlay_activate(&ov) == FX_CAPABILITY); /* no policy */
    ov.policy = pol;
    /* Add exact-step 2nd target to trigger !budget && i+1<target_count */
    FxOverlayTargetSpec sp2 = sp; sp2.id = 2u; sp2.flags = FX_OVERLAY_MODEL;
    sp2.original = orig2; sp2.original_bytes = sizeof(orig2); sp2.max_bytes = 64u;
    memcpy(sp2.original_sha256, orig2_sha, 32u); sp2.schema_sha256[0] = 1u;
    memset(sp2.binding, 0, sizeof(sp2.binding)); strcpy(sp2.binding, "ov.two");
    assert(fx_overlay_register(&ov, &sp2) == FX_OK);
    FxOverlayTargetSpec sp3 = sp2; sp3.id = 3u; sp3.original = big_orig; sp3.original_bytes = FX_OVERLAY_HASH_STEP;
    sha256_of(big_orig, FX_OVERLAY_HASH_STEP, sp3.original_sha256);
    memset(sp3.binding, 0, sizeof(sp3.binding)); strcpy(sp3.binding, "ov.three");
    assert(fx_overlay_register(&ov, &sp3) == FX_OK);
    FxOverlayTargetSpec sp4 = sp2; sp4.id = 4u;
    memset(sp4.binding, 0, sizeof(sp4.binding)); strcpy(sp4.binding, "ov.four");
    assert(fx_overlay_register(&ov, &sp4) == FX_OK);
    assert(fx_overlay_activate(&ov) == FX_BUSY); /* big_orig chunk 1 */
    assert(fx_overlay_register(&ov, &sp4) == FX_STATE); /* PREPARING */
    assert(fx_overlay_activate(&ov) == FX_BUSY); /* finishes big_orig, two, three hits budget==0 */
    assert(fx_overlay_activate(&ov) == FX_OK);
    assert(fx_overlay_activate(&ov) == FX_STATE); /* already ACTIVE */

    /* Bad SHA during activate -> FX_INTEGRITY panic */
    {
        static FxOverlay ov_bad;
        fx_overlay_init(&ov_bad, 1u, 10000u, mem, pol);
        FxOverlayTargetSpec sb = sp2; sb.original_sha256[0] ^= 0xffu;
        assert(fx_overlay_register(&ov_bad, &sb) == FX_OK);
        assert(fx_overlay_activate(&ov_bad) == FX_INTEGRITY);
        assert(ov_bad.phase == FX_OVERLAY_FAULT);
    }

    /* Begin, feed, seal, publish, open, view, read, seek, close, restore, abort, stop, drain */
    FxOverlayActor pub = {10u, 1u}, bad_gen = {10u, 2u}, other = {20u, 1u}, zero_a = {0u, 1u};
    uint64_t vid = 0u, hid = 0u; uint32_t out_b = 0u, pos = 0u;
    const uint8_t *vptr = NULL;
    uint8_t rbuf[64];

    assert(fx_overlay_begin(NULL, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_ARGUMENT);
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, NULL) == FX_ARGUMENT);
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, NULL, repl_sha, &vid) == FX_ARGUMENT);
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, NULL, &vid) == FX_ARGUMENT);
    assert(fx_overlay_begin(&ov, zero_a, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_ARGUMENT);
    assert(fx_overlay_begin(&ov, bad_gen, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_STALE);
    assert(fx_overlay_begin(&ov, pub, 999u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_CAPABILITY);
    assert(fx_overlay_begin(&ov, other, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_CAPABILITY);
    assert(fx_overlay_begin(&ov, pub, 2u, 2u, 32u, orig2_sha, repl_sha, &vid) == FX_STALE);
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, bad_sha, repl_sha, &vid) == FX_INTEGRITY);
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 65u, orig2_sha, repl_sha, &vid) == FX_BOUNDS);
    assert(fx_overlay_begin(&ov, pub, 1u, 1u, 16u, big_sha, repl_sha, &vid) == FX_BOUNDS); /* SAME_SIZE */
    ov.budget = 16u;
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_BUDGET);
    ov.budget = 100000u;
    ov.next_id = UINT64_MAX;
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_BUDGET);
    ov.next_id = 1u;
    ctx.reserve_mode = 1;
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_BUDGET);
    ctx.reserve_mode = 9; /* short capacity -> retire & collect -> FX_BUDGET */
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_BUDGET);
    ctx.reserve_mode = 11; /* capacity exceeds budget -> FX_BUDGET */
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_BUDGET);
    ctx.reserve_mode = 0;

    /* Valid begin -> feed error paths -> seal error paths -> publish -> open -> view/read/seek/close */
    assert(fx_overlay_begin(&ov, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &vid) == FX_OK);
    assert(fx_overlay_feed(&ov, zero_a, vid, 0u, repl, 16u) == FX_ARGUMENT);
    assert(fx_overlay_feed(&ov, bad_gen, vid, 0u, repl, 16u) == FX_STALE);
    assert(fx_overlay_feed(&ov, pub, 0u, 0u, repl, 16u) == FX_STALE);
    assert(fx_overlay_feed(&ov, pub, 9999u, 0u, repl, 16u) == FX_STALE);
    assert(fx_overlay_feed(&ov, other, vid, 0u, repl, 16u) == FX_CAPABILITY);
    assert(fx_overlay_feed(&ov, pub, vid, 0u, NULL, 16u) == FX_BOUNDS);
    assert(fx_overlay_feed(&ov, pub, vid, 0u, repl, 0u) == FX_BOUNDS);
    assert(fx_overlay_feed(&ov, pub, vid, 0u, repl, FX_OVERLAY_CHUNK + 1u) == FX_BOUNDS);
    assert(fx_overlay_feed(&ov, pub, vid, 0u, repl, 33u) == FX_BOUNDS);
    assert(fx_overlay_feed(&ov, pub, vid, 4u, repl, 16u) == FX_STALE);
    assert(fx_overlay_feed(&ov, pub, vid, 0u, ov.versions[0].allocation.data, 16u) == FX_ARGUMENT); /* self overlap */
    assert(fx_overlay_feed(&ov, pub, vid, 0u, repl, 16u) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, vid) == FX_BOUNDS); /* partial */
    assert(fx_overlay_feed(&ov, pub, vid, 16u, repl + 16u, 16u) == FX_OK);
    assert(fx_overlay_seal(&ov, other, vid) == FX_CAPABILITY);
    assert(fx_overlay_seal(&ov, pub, vid) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, vid) == FX_STATE); /* already READY */
    assert(fx_overlay_feed(&ov, pub, vid, 32u, repl, 1u) == FX_STATE);

    /* Publish guards */
    assert(fx_overlay_publish(&ov, other, vid, 1u, 1u) == FX_CAPABILITY);
    assert(fx_overlay_publish(&ov, pub, vid, 2u, 1u) == FX_STALE);
    assert(fx_overlay_publish(&ov, pub, vid, 1u, 0u) == FX_CAPABILITY); /* lease=0 */
    ctx.policy_mode = 1;
    assert(fx_overlay_publish(&ov, pub, vid, 1u, 1u) == FX_CAPABILITY);
    ctx.policy_mode = 0;
    assert(fx_overlay_publish(&ov, pub, vid, 1u, 1u) == FX_OK);
    assert(fx_overlay_publish(&ov, pub, vid, 1u, 1u) == FX_STATE); /* LIVE */
    assert(fx_overlay_abort(&ov, pub, vid) == FX_STATE); /* LIVE cannot abort */

    /* Open / view / read / seek / close guards */
    assert(fx_overlay_open(NULL, other, 2u, 0u, &hid, &out_b) == FX_ARGUMENT);
    assert(fx_overlay_open(&ov, other, 2u, 0u, NULL, &out_b) == FX_ARGUMENT);
    assert(fx_overlay_open(&ov, other, 2u, 0u, &hid, NULL) == FX_ARGUMENT);
    assert(fx_overlay_open(&ov, other, 999u, 0u, &hid, &out_b) == FX_EMPTY);
    assert(fx_overlay_open(&ov, bad_gen, 2u, 0u, &hid, &out_b) == FX_STALE);
    assert(fx_overlay_open(&ov, other, 2u, 1u, &hid, &out_b) == FX_CAPABILITY);
    assert(fx_overlay_open(&ov, other, 4u, 0u, &hid, &out_b) == FX_EMPTY); /* no current */
    assert(fx_overlay_open(&ov, other, 2u, 0u, &hid, &out_b) == FX_OK && out_b == 32u);
    assert(fx_overlay_view(&ov, other, hid, NULL, &out_b) == FX_ARGUMENT);
    assert(fx_overlay_view(&ov, other, hid, &vptr, NULL) == FX_ARGUMENT);
    assert(fx_overlay_view(&ov, pub, hid, &vptr, &out_b) == FX_CAPABILITY);
    assert(fx_overlay_view(&ov, other, 99999u, &vptr, &out_b) == FX_STALE);
    assert(fx_overlay_view(&ov, other, hid, &vptr, &out_b) == FX_OK && out_b == 32u && vptr[0] == 0xABu);
    assert(fx_overlay_read(&ov, other, hid, rbuf, 16u, NULL) == FX_ARGUMENT);
    assert(fx_overlay_read(&ov, other, hid, NULL, 16u, &out_b) == FX_ARGUMENT);
    assert(fx_overlay_read(&ov, other, hid, NULL, 0u, &out_b) == FX_OK && out_b == 0u);
    assert(fx_overlay_read(&ov, pub, hid, rbuf, 16u, &out_b) == FX_CAPABILITY);
    assert(fx_overlay_read(&ov, other, hid, &ov, 8u, &out_b) == FX_ARGUMENT); /* overlap ov */
    assert(fx_overlay_read(&ov, other, hid, orig2, 8u, &out_b) == FX_ARGUMENT); /* overlap orig */
    assert(fx_overlay_read(&ov, other, hid, (void *)vptr, 8u, &out_b) == FX_ARGUMENT); /* overlap version */
    assert(fx_overlay_read(&ov, other, hid, rbuf, 64u, &out_b) == FX_OK && out_b == 32u && rbuf[31] == 0xABu);
    assert(fx_overlay_seek(&ov, other, hid, 0, 0u, NULL) == FX_ARGUMENT);
    assert(fx_overlay_seek(&ov, pub, hid, 0, 0u, &pos) == FX_CAPABILITY);
    assert(fx_overlay_seek(&ov, other, hid, 0, 3u, &pos) == FX_ARGUMENT);
    assert(fx_overlay_seek(&ov, other, hid, -1, 0u, &pos) == FX_BOUNDS);
    assert(fx_overlay_seek(&ov, other, hid, 33, 0u, &pos) == FX_BOUNDS);
    assert(fx_overlay_seek(&ov, other, hid, 10, 0u, &pos) == FX_OK && pos == 10u);
    assert(fx_overlay_seek(&ov, other, hid, -5, 1u, &pos) == FX_OK && pos == 5u);
    assert(fx_overlay_seek(&ov, other, hid, -2, 2u, &pos) == FX_OK && pos == 30u);

    /* Replace live version while handle is open -> old version stays retired until close */
    uint64_t vid2 = 0u;
    assert(fx_overlay_begin(&ov, pub, 2u, 2u, 32u, orig2_sha, repl_sha, &vid2) == FX_OK);
    assert(fx_overlay_feed(&ov, pub, vid2, 0u, repl, 32u) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, vid2) == FX_OK);
    assert(fx_overlay_publish(&ov, pub, vid2, 2u, 1u) == FX_OK);
    assert(fx_overlay_close(&ov, pub, hid) == FX_CAPABILITY);
    assert(fx_overlay_close(&ov, other, hid) == FX_OK);

    /* Abort WRITING and READY, plus wrong SHA on seal */
    uint64_t vid3 = 0u;
    assert(fx_overlay_begin(&ov, pub, 2u, 3u, 32u, orig2_sha, bad_sha, &vid3) == FX_OK);
    assert(fx_overlay_feed(&ov, pub, vid3, 0u, repl, 32u) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, vid3) == FX_INTEGRITY);
    assert(fx_overlay_abort(&ov, pub, vid3) == FX_OK);
    assert(fx_overlay_begin(&ov, pub, 2u, 3u, 32u, orig2_sha, repl_sha, &vid3) == FX_OK);
    assert(fx_overlay_feed(&ov, pub, vid3, 0u, repl, 32u) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, vid3) == FX_OK);
    assert(fx_overlay_abort(&ov, pub, vid3) == FX_OK);

    /* Restore paths */
    assert(fx_overlay_restore(NULL, pub, 2u, 3u, 1u) == FX_ARGUMENT);
    assert(fx_overlay_restore(&ov, other, 2u, 3u, 1u) == FX_CAPABILITY);
    assert(fx_overlay_restore(&ov, pub, 2u, 1u, 1u) == FX_STALE);
    assert(fx_overlay_restore(&ov, pub, 4u, 1u, 1u) == FX_OK); /* !current */
    ctx.policy_mode = 1;
    assert(fx_overlay_restore(&ov, pub, 2u, 3u, 1u) == FX_CAPABILITY);
    ctx.policy_mode = 0;
    assert(fx_overlay_restore(&ov, pub, 2u, 3u, 1u) == FX_OK);

    /* Bulk preparer: full matrix (init/step/cancel/errors) */
    uint64_t bstage = 0u;
    assert(fx_overlay_begin(&ov, pub, 2u, 4u, 32u, orig2_sha, repl_sha, &bstage) == FX_OK);
    BulkSrcCtx bctx = {.ov = &ov, .data = repl, .len = 32u, .pos = 0u};
    FxOverlaySource bsrc = {&bctx, bulk_read, bulk_close};
    FxOverlayBulk bulk = {0};
    assert(fx_overlay_bulk_init(NULL, &ov, pub, bstage, bsrc) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, NULL, pub, bstage, bsrc) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, &ov, zero_a, bstage, bsrc) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, 0u, bsrc) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage, (FxOverlaySource){&bctx, NULL, bulk_close}) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage, (FxOverlaySource){&bctx, bulk_read, NULL}) == FX_ARGUMENT);
    assert(fx_overlay_bulk_init(&bulk, &ov, bad_gen, bstage, bsrc) == FX_STALE);
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, 9999u, bsrc) == FX_STALE);
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage, bsrc) == FX_OK);
    assert(fx_overlay_bulk_step(NULL) == FX_ARGUMENT);
    assert(fx_overlay_bulk_step(&bulk) == FX_BUSY); /* 16 bytes */
    assert(fx_overlay_bulk_step(&bulk) == FX_BUSY); /* 32 bytes */
    assert(fx_overlay_bulk_step(&bulk) == FX_OK);   /* EOF + close + seal -> READY */
    assert(fx_overlay_bulk_step(&bulk) == FX_STATE);
    assert(fx_overlay_bulk_cancel(&bulk) == FX_OK); /* already closed -> abort */
    assert(fx_overlay_bulk_cancel(&bulk) == FX_STATE); /* already cancelled */

    /* Bulk error modes: read err, zero read, overread, extra EOF byte, bad sha seal, cancel while reading */
    int bad_rmodes[] = {1, 2, 3, 4};
    for (uint32_t k = 0; k < 4u; ++k) {
        assert(fx_overlay_begin(&ov, pub, 2u, 4u, 32u, orig2_sha, repl_sha, &bstage) == FX_OK);
        bctx = (BulkSrcCtx){.ov = &ov, .data = repl, .len = 32u, .pos = 0u, .read_mode = bad_rmodes[k]};
        if (bad_rmodes[k] == 4) bctx.read_mode = 0;
        assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage, bsrc) == FX_OK);
        if (bad_rmodes[k] == 4) {
            assert(fx_overlay_bulk_step(&bulk) == FX_BUSY);
            assert(fx_overlay_bulk_step(&bulk) == FX_BUSY);
            bctx.read_mode = 4;
            assert(fx_overlay_bulk_step(&bulk) == FX_BOUNDS);
        } else {
            FxResult er = fx_overlay_bulk_step(&bulk);
            assert(er == (bad_rmodes[k] == 1 ? FX_IO : FX_BOUNDS));
        }
        assert(fx_overlay_bulk_cancel(&bulk) == FX_STATE); /* FAILED */
    }
    /* Bulk seal integrity failure */
    assert(fx_overlay_begin(&ov, pub, 2u, 4u, 32u, orig2_sha, bad_sha, &bstage) == FX_OK);
    bctx = (BulkSrcCtx){.ov = &ov, .data = repl, .len = 32u, .pos = 0u};
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage, bsrc) == FX_OK);
    assert(fx_overlay_bulk_step(&bulk) == FX_BUSY);
    assert(fx_overlay_bulk_step(&bulk) == FX_BUSY);
    assert(fx_overlay_bulk_step(&bulk) == FX_INTEGRITY);
    /* Bulk cancel with QUIESCING transition */
    assert(fx_overlay_begin(&ov, pub, 2u, 4u, 32u, orig2_sha, repl_sha, &bstage) == FX_OK);
    assert(fx_overlay_feed(&ov, pub, bstage, 0u, repl, 32u) == FX_OK);
    assert(fx_overlay_seal(&ov, pub, bstage) == FX_OK);
    assert(fx_overlay_publish(&ov, pub, bstage, 4u, 1u) == FX_OK);
    uint64_t bstage2 = 0u;
    assert(fx_overlay_begin(&ov, pub, 2u, 5u, 32u, orig2_sha, repl_sha, &bstage2) == FX_OK);
    bctx = (BulkSrcCtx){.ov = &ov, .data = repl, .len = 32u, .pos = 0u, .read_mode = 5};
    assert(fx_overlay_bulk_init(&bulk, &ov, pub, bstage2, bsrc) == FX_OK);
    assert(fx_overlay_bulk_step(&bulk) == FX_STATE); /* read called stop() -> QUIESCING */
    assert(fx_overlay_bulk_cancel(NULL) == FX_ARGUMENT);
    assert(fx_overlay_bulk_cancel(&bulk) == FX_OK); /* close + abort(STALE during QUIESCING)->OK */

    /* Stop & Drain guards */
    assert(fx_overlay_stop(NULL) == FX_ARGUMENT);
    assert(fx_overlay_drain(NULL, pub, 2u, 1u) == FX_ARGUMENT);
    assert(fx_overlay_drain(&ov, other, 2u, 1u) == FX_CAPABILITY);
    assert(fx_overlay_drain(&ov, pub, 4u, 1u) == FX_OK); /* !current */
    assert(fx_overlay_drain(&ov, pub, 2u, 0u) == FX_CAPABILITY); /* lease==0 */
    ctx.policy_mode = 1;
    assert(fx_overlay_drain(&ov, pub, 2u, 1u) == FX_CAPABILITY);
    ctx.policy_mode = 0;
    assert(fx_overlay_drain(&ov, pub, 2u, 1u) == FX_OK);
    assert(fx_overlay_stop(&ov) == FX_OK);

    /* Fault / unsafe allocation / collect release-fail / panic-inside callbacks */
    int panic_modes[] = {2, 3, 4, 5, 6, 7, 10};
    for (uint32_t k = 0; k < 7u; ++k) {
        static FxOverlay ovp;
        OvCtx pctx = {.ov = &ovp, .orig_ptr = orig2, .reserve_mode = 0};
        FxOverlayMemory pmem = {&pctx, ov_reserve, ov_release};
        FxOverlayPolicy ppol = {&pctx, ov_policy};
        fx_overlay_init(&ovp, 1u, 100000u, pmem, ppol);
        assert(fx_overlay_register(&ovp, &sp2) == FX_OK);
        assert(fx_overlay_activate(&ovp) == FX_OK);
        pctx.reserve_mode = panic_modes[k];
        uint64_t tv = 0u;
        FxResult pr = fx_overlay_begin(&ovp, pub, 2u, 1u, 32u, orig2_sha, repl_sha, &tv);
        assert(pr == (panic_modes[k] == 10 ? FX_STATE : FX_INTEGRITY));
        assert(fx_overlay_collect(&ovp) == FX_STATE);
        assert(fx_overlay_stop(&ovp) == FX_STATE);
        ov_free_leaks(&pctx);
    }
    ov_free_leaks(&ctx);
}

/* ======================== 2. overlay_ranges.c + nor.c ======================== */
static uint32_t build_fnr1(uint8_t *buf, uint32_t cap, const uint8_t app[32],
                           uint64_t off, const uint8_t *orig, uint32_t orig_len,
                           const uint32_t *starts, const uint32_t *ends, const uint8_t *const *datas, uint32_t nseg) {
    uint32_t hdr = FX_RANGE_HEADER_BYTES;
    uint32_t tbl = hdr + FX_RANGE_VERSION_BYTES;
    uint32_t data_off = tbl + nseg * FX_RANGE_SEGMENT_BYTES;
    uint32_t total = data_off;
    for (uint32_t i = 0; i < nseg; ++i) total += ends[i] - starts[i];
    assert(total <= cap);
    memset(buf, 0, total);
    memcpy(buf, "FNR1", 4u);
    put32(buf + 4, 1u); put32(buf + 8, total); put32(buf + 12, 1u);
    uint8_t *v = buf + hdr;
    memcpy(v, app, 32u);
    uint8_t osha[32], rsha[32];
    sha256_of(orig, orig_len, osha);
    uint8_t *patched = (uint8_t *)malloc(orig_len);
    memcpy(patched, orig, orig_len);
    uint32_t cur = data_off;
    for (uint32_t i = 0; i < nseg; ++i) {
        uint32_t len = ends[i] - starts[i];
        memcpy(patched + starts[i], datas[i], len);
        uint8_t *seg = buf + tbl + i * FX_RANGE_SEGMENT_BYTES;
        put32(seg, starts[i]); put32(seg + 4, ends[i]); put32(seg + 8, cur); put32(seg + 12, 0u);
        memcpy(buf + cur, datas[i], len);
        cur += len;
    }
    sha256_of(patched, orig_len, rsha);
    free(patched);
    memcpy(v + 32, osha, 32u); memcpy(v + 64, rsha, 32u);
    put64(v + 96, off); put32(v + 104, orig_len); put32(v + 108, nseg); put32(v + 112, tbl); put32(v + 116, 0u);
    return total;
}

static uint32_t build_fnr2(uint8_t *buf, uint32_t cap, const uint8_t app[32],
                           uint64_t off, const uint8_t *orig, uint32_t orig_len,
                           const uint32_t *starts, const uint32_t *ends, const uint8_t *const *datas, uint32_t nseg) {
    uint32_t hdr = FX_RANGE_V2_HEADER_BYTES;
    uint32_t tbl = hdr + FX_RANGE_V2_VERSION_BYTES;
    uint32_t data_off = tbl + nseg * FX_RANGE_V2_SEGMENT_BYTES;
    uint32_t total = data_off;
    for (uint32_t i = 0; i < nseg; ++i) total += ends[i] - starts[i];
    assert(total <= cap);
    memset(buf, 0, total);
    memcpy(buf, "FNR2", 4u);
    put32(buf + 4, 2u); put64(buf + 8, total); put32(buf + 16, 1u); put32(buf + 20, 0u);
    uint8_t *v = buf + hdr;
    memcpy(v, app, 32u);
    uint8_t osha[32], rsha[32];
    sha256_of(orig, orig_len, osha);
    uint8_t *patched = (uint8_t *)malloc(orig_len);
    memcpy(patched, orig, orig_len);
    uint32_t cur = data_off;
    for (uint32_t i = 0; i < nseg; ++i) {
        uint32_t len = ends[i] - starts[i];
        memcpy(patched + starts[i], datas[i], len);
        uint8_t *seg = buf + tbl + i * FX_RANGE_V2_SEGMENT_BYTES;
        put64(seg, starts[i]); put64(seg + 8, ends[i]); put64(seg + 16, cur);
        memcpy(buf + cur, datas[i], len);
        cur += len;
    }
    sha256_of(patched, orig_len, rsha);
    free(patched);
    memcpy(v + 32, osha, 32u); memcpy(v + 64, rsha, 32u);
    put64(v + 96, off); put64(v + 104, orig_len); put64(v + 112, tbl);
    put32(v + 120, nseg); put32(v + 124, 0u); put64(v + 128, 0u);
    return total;
}

typedef struct {
    const uint8_t *backing;
    uint64_t base_off;
    uint32_t len;
    int mode; /* 0=ok, 1=err, 2=zero_ok, 3=over, 4=err_with_count, 5=fail_second */
    uint32_t calls;
} RangeIoCtx;
static FxResult range_io_read(void *c, uint64_t off, void *dst, uint32_t bytes, uint32_t *actual) {
    RangeIoCtx *r = (RangeIoCtx *)c;
    ++r->calls;
    if (r->mode == 1) { *actual = 0u; return FX_IO; }
    if (r->mode == 2) { *actual = 0u; return FX_OK; }
    if (r->mode == 3) { *actual = bytes + 1u; return FX_OK; }
    if (r->mode == 4) { *actual = 1u; return FX_IO; }
    if (r->mode == 5 && r->calls > 1u) { *actual = 0u; return FX_IO; }
    uint32_t rel = (uint32_t)(off - r->base_off);
    uint32_t n = bytes;
    if (n > 17u) n = 17u;
    if (rel + n > r->len) n = r->len - rel;
    memcpy(dst, r->backing + rel, n);
    *actual = n;
    return FX_OK;
}

typedef struct {
    const uint8_t *rom;
    uint64_t mapped, phys;
    uint32_t len;
    int32_t mutex_val, try_rc, unlock_rc;
    int words_mode; /* 0=ok, 1=fail_first, 2=fail_second, 3=close_second */
    uint32_t wcalls;
} NorGuardCtx;
static NorGuardCtx *g_ng = NULL;
static int32_t ng_trylock(int32_t m) { (void)m; return g_ng->try_rc; }
static int32_t ng_unlock(int32_t m) { (void)m; return g_ng->unlock_rc; }
static FxResult ng_words(void *c, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t count) {
    NorGuardCtx *ng = (NorGuardCtx *)c;
    ++ng->wcalls;
    (void)phys;
    if (ng->words_mode == 1) return FX_IO;
    if (ng->words_mode == 2 && ng->wcalls >= 2u) return FX_IO;
    if (ng->words_mode == 3 && ng->wcalls >= 2u) return FX_CLOSE;
    uint64_t off = mapped - ng->mapped;
    memcpy(out, ng->rom + off, count * 4u);
    return FX_OK;
}

static void test_overlay_ranges_and_nor_closure(void) {
    static uint8_t orig[FX_RANGE_VERIFY_STEP + 128u];
    for (uint32_t i = 0; i < sizeof(orig); ++i) orig[i] = (uint8_t)(i ^ 0x5Au);
    uint8_t app[32], other_app[32];
    memset(app, 0x11, 32u); memset(other_app, 0x22, 32u);
    const uint8_t d1[8] = {1,2,3,4,5,6,7,8}, d2[8] = {9,10,11,12,13,14,15,16}, d3[8] = {21,22,23,24,25,26,27,28};
    uint32_t st1[3] = {8u, 64u, FX_RANGE_VERIFY_STEP + 16u};
    uint32_t en1[3] = {16u, 72u, FX_RANGE_VERIFY_STEP + 24u};
    const uint8_t *da1[3] = {d1, d2, d3};
    uint8_t r1[1024], r2[1024], bad[1024];
    uint32_t r1_len = build_fnr1(r1, sizeof(r1), app, 0x1000u, orig, sizeof(orig), st1, en1, da1, 3u);
    uint32_t r2_len = build_fnr2(r2, sizeof(r2), app, 0x1000u, orig, sizeof(orig), st1, en1, da1, 3u);

    /* Region & validation error matrix (FNR1 + FNR2) */
    FxOverlayRangeRegion reg = {0}; FxOverlayRangeRegion64 reg64 = {0};
    assert(fx_overlay_ranges_region(r1, r1_len, app, NULL) == FX_ARGUMENT);
    assert(fx_overlay_ranges_region64(r1, r1_len, app, NULL) == FX_ARGUMENT);
    assert(fx_overlay_ranges_region(NULL, r1_len, app, &reg) == FX_ARGUMENT);
    assert(fx_overlay_ranges_region(r1, 3u, app, &reg) == FX_ARGUMENT);
    assert(fx_overlay_ranges_region("NOPE", 4u, app, &reg) == FX_INTEGRITY);
    assert(fx_overlay_ranges_region(r1, r1_len, other_app, &reg) == FX_EMPTY);
    assert(fx_overlay_ranges_region(r1, r1_len, app, &reg) == FX_OK && reg.offset == 0x1000u && reg.bytes == sizeof(orig));
    assert(fx_overlay_ranges_region64(r2, r2_len, app, &reg64) == FX_OK && reg64.offset == 0x1000u && reg64.bytes == sizeof(orig));

    /* Corrupt FNR1 fields one by one */
    memcpy(bad, r1, r1_len); put32(bad + 4, 9u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_INTEGRITY);
    memcpy(bad, r1, r1_len); put32(bad + 12, 0u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 16 + 104, 0u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 16 + 116, 1u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 16 + 108, 0u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 16 + 112, 999u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 136 + 12, 1u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS);
    memcpy(bad, r1, r1_len); put32(bad + 136 + 4, 8u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS); /* start>=end */
    memcpy(bad, r1, r1_len); put32(bad + 136 + 8, 999u); assert(fx_overlay_ranges_region(bad, r1_len, app, &reg) == FX_BOUNDS); /* bad data off */
    /* Corrupt FNR2 fields one by one */
    memcpy(bad, r2, r2_len); put32(bad + 20, 1u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_INTEGRITY);
    memcpy(bad, r2, r2_len); put32(bad + 16, 0u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);
    memcpy(bad, r2, r2_len); put64(bad + 24 + 104, 0u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);
    memcpy(bad, r2, r2_len); put32(bad + 24 + 124, 1u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);
    memcpy(bad, r2, r2_len); put64(bad + 24 + 128, 1u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);
    memcpy(bad, r2, r2_len); put64(bad + 24 + 136 + 8, 8u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);
    memcpy(bad, r2, r2_len); put64(bad + 24 + 136 + 16, 999u); assert(fx_overlay_ranges_region64(bad, r2_len, app, &reg64) == FX_BOUNDS);

    /* Init / verify / read / fragment on both FNR1 (memory) and FNR2 (IO) */
    FxOverlayRangeView v1 = {0}, v2 = {0};
    FxOverlayRangeOriginal src1 = {.data = orig, .bytes = sizeof(orig), .offset = 0x1000u};
    memcpy(src1.application_sha256, app, 32u);
    assert(fx_overlay_ranges_init(NULL, r1, r1_len, &src1) == FX_ARGUMENT);
    assert(fx_overlay_ranges_init(&v1, r1, r1_len, NULL) == FX_ARGUMENT);
    assert(fx_overlay_ranges_init_io(&v1, r1, r1_len, &src1, NULL) == FX_ARGUMENT);
    assert(fx_overlay_ranges_init_io64(&v1, r1, r1_len, NULL, NULL) == FX_ARGUMENT);
    FxOverlayRangeOriginal bad_src = src1; bad_src.offset = 0x2000u;
    assert(fx_overlay_ranges_init(&v1, r1, r1_len, &bad_src) == FX_INTEGRITY);
    assert(fx_overlay_ranges_init(&v1, r1, r1_len, &src1) == FX_OK);
    assert(fx_overlay_ranges_verify(NULL) == FX_STATE);
    assert(fx_overlay_ranges_verify(&v1) == FX_BUSY); /* >64KiB */
    assert(fx_overlay_ranges_verify(&v1) == FX_OK);
    assert(fx_overlay_ranges_verify(&v1) == FX_OK); /* idempotent */
    uint8_t out_buf[128]; uint32_t got = 0u;
    assert(fx_overlay_ranges_read(&v1, 0u, out_buf, 128u, NULL) == FX_ARGUMENT);
    assert(fx_overlay_ranges_read(&v1, sizeof(orig) + 1u, out_buf, 16u, &got) == FX_BOUNDS);
    assert(fx_overlay_ranges_read(&v1, 0u, orig, 16u, &got) == FX_ARGUMENT); /* overlap orig */
    assert(fx_overlay_ranges_read(&v1, 0u, r1, 16u, &got) == FX_ARGUMENT); /* overlap recipe */
    assert(fx_overlay_ranges_read(&v1, 0u, &v1, 16u, &got) == FX_ARGUMENT); /* overlap view */
    assert(fx_overlay_ranges_read(&v1, 0u, out_buf, 96u, &got) == FX_OK && got == 96u);
    assert(memcmp(out_buf + 8, d1, 8u) == 0 && memcmp(out_buf + 64, d2, 8u) == 0);
    /* Fragment API */
    uint32_t foff = 0u, flen = 0u; const uint8_t *fdata = NULL;
    assert(fx_overlay_ranges_fragment(&v1, 0u, NULL, &fdata, &flen) == FX_ARGUMENT);
    assert(fx_overlay_ranges_fragment(&v1, 99u, &foff, &fdata, &flen) == FX_EMPTY);
    assert(fx_overlay_ranges_fragment(&v1, 1u, &foff, &fdata, &flen) == FX_OK && foff == 64u && flen == 8u);

    /* IO-backed FNR2 verify_io + IO fault modes + bad SHA -> verified=2 */
    RangeIoCtx rctx = {.backing = orig, .base_off = 0x1000u, .len = sizeof(orig)};
    FxOverlayRangeIO rio = {&rctx, range_io_read};
    FxOverlayRangeOriginal64 s64 = {.data = NULL, .bytes = sizeof(orig), .offset = 0x1000u};
    memcpy(s64.application_sha256, app, 32u);
    FxOverlayRangeOriginal64 s64_bad = s64; s64_bad.data = orig;
    assert(fx_overlay_ranges_init_io64(&v2, r2, r2_len, &s64_bad, &rio) == FX_ARGUMENT);
    assert(fx_overlay_ranges_init_io64(&v2, r2, r2_len, &s64, &(FxOverlayRangeIO){NULL, NULL}) == FX_ARGUMENT);
    assert(fx_overlay_ranges_init_io64(&v2, r2, r2_len, &s64, &rio) == FX_OK);
    assert(fx_overlay_ranges_verify(&v2) == FX_ARGUMENT); /* no original ptr */
    uint8_t scratch[256];
    assert(fx_overlay_ranges_verify_io(&v2, scratch, 0u) == FX_ARGUMENT);
    assert(fx_overlay_ranges_verify_io(&v2, &v2, 32u) == FX_ARGUMENT);
    rctx.mode = 1; assert(fx_overlay_ranges_verify_io(&v2, scratch, sizeof(scratch)) == FX_IO);
    rctx.mode = 2; assert(fx_overlay_ranges_verify_io(&v2, scratch, sizeof(scratch)) == FX_IO);
    rctx.mode = 3; assert(fx_overlay_ranges_verify_io(&v2, scratch, sizeof(scratch)) == FX_IO);
    rctx.mode = 4; assert(fx_overlay_ranges_verify_io(&v2, scratch, sizeof(scratch)) == FX_IO);
    rctx.mode = 0;
    /* Verify small IO-backed recipe to completion */
    uint32_t st_s[2] = {4u, 32u}, en_s[2] = {12u, 40u};
    const uint8_t *da_s[2] = {d1, d2};
    uint8_t rs1[512], rs2[512];
    uint32_t rs1_len = build_fnr1(rs1, sizeof(rs1), app, 0x1000u, orig, 128u, st_s, en_s, da_s, 2u);
    uint32_t st_s2[2] = {48u, 96u}, en_s2[2] = {56u, 104u};
    uint32_t rs2_len = build_fnr2(rs2, sizeof(rs2), app, 0x1000u, orig, 128u, st_s2, en_s2, da_s, 2u);
    FxOverlayRangeOriginal s_small = {.data = NULL, .bytes = 128u, .offset = 0x1000u};
    memcpy(s_small.application_sha256, app, 32u);
    FxOverlayRangeView vs1 = {0}, vs2 = {0};
    assert(fx_overlay_ranges_init_io(&vs1, rs1, rs1_len, &s_small, &rio) == FX_OK);
    while (fx_overlay_ranges_verify_io(&vs1, scratch, 64u) == FX_BUSY) {}
    assert(vs1.verified == 1u && fx_overlay_ranges_verify_io(&vs1, scratch, 64u) == FX_OK);
    assert(fx_overlay_ranges_init_io(&vs2, rs2, rs2_len, &s_small, &rio) == FX_OK);
    while (fx_overlay_ranges_verify_io(&vs2, scratch, 64u) == FX_BUSY) {}
    assert(vs2.verified == 1u);
    assert(fx_overlay_ranges_read64(&vs2, 0u, out_buf, 128u, &got) == FX_OK && got == 128u);
    rctx.mode = 5; rctx.calls = 0u;
    assert(fx_overlay_ranges_read64(&vs2, 0u, out_buf, 128u, &got) == FX_IO);
    rctx.mode = 0;

    /* Bad SHA verify -> verified==2 sticky */
    memcpy(bad, rs1, rs1_len); bad[16 + 32] ^= 1u;
    FxOverlayRangeView vbad = {0};
    assert(fx_overlay_ranges_init_io(&vbad, bad, rs1_len, &s_small, &rio) == FX_OK);
    FxResult vr; do { vr = fx_overlay_ranges_verify_io(&vbad, scratch, 64u); } while (vr == FX_BUSY);
    assert(vr == FX_INTEGRITY && fx_overlay_ranges_verify_io(&vbad, scratch, 64u) == FX_INTEGRITY);
    assert(fx_overlay_ranges_verify(&vbad) == FX_INTEGRITY);

    /* nor.c: fx_nor_guarded_words + fx_nor_window_read */
    static uint8_t rom[512];
    for (uint32_t i = 0; i < sizeof(rom); ++i) rom[i] = (uint8_t)(i + 1u);
    NorGuardCtx ng = {.rom = rom, .mapped = 0x50000000ULL, .phys = 0x10000000ULL, .len = sizeof(rom), .mutex_val = 5};
    g_ng = &ng;
    FxNorGuard guard = {.mutex = &ng.mutex_val, .try_lock = ng_trylock, .unlock = ng_unlock, .access = {&ng, ng_words}};
    uint32_t words[64];
    assert(fx_nor_guarded_words(NULL, 0x50000000ULL, 0x10000000ULL, words, 1u) == FX_ARGUMENT);
    assert(fx_nor_guarded_words(&guard, 0x50000001ULL, 0x10000000ULL, words, 1u) == FX_ARGUMENT);
    assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 65u) == FX_ARGUMENT);
    ng.mutex_val = 0; assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 1u) == FX_STATE);
    ng.mutex_val = 5; ng.try_rc = -50; assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 1u) == FX_BUSY);
    ng.try_rc = -41; assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 1u) == FX_STATE);
    ng.try_rc = 0; ng.unlock_rc = -1; assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 1u) == FX_CLOSE);
    ng.unlock_rc = 0; assert(fx_nor_guarded_words(&guard, 0x50000000ULL, 0x10000000ULL, words, 4u) == FX_OK);

    FxNorWindow win = {.geometry = {0x50000000ULL, 0x10000000ULL, 0x1000ULL, sizeof(rom)}, .access = {&ng, ng_words}};
    uint8_t wbuf[384]; uint32_t wgot = 0u;
    assert(fx_nor_window_read(NULL, 0x1000ULL, wbuf, 16u, &wgot) == FX_ARGUMENT);
    assert(fx_nor_window_read(&win, 0x1000ULL, NULL, 16u, &wgot) == FX_ARGUMENT);
    assert(fx_nor_window_read(&win, 0x0FFCu, wbuf, 16u, &wgot) == FX_BOUNDS);
    assert(fx_nor_window_read(&win, 0x1000ULL, &win, 16u, &wgot) == FX_ARGUMENT);
    ng.words_mode = 1; ng.wcalls = 0u;
    assert(fx_nor_window_read(&win, 0x1001ULL, wbuf, 300u, &wgot) == FX_IO && wgot == 0u);
    ng.words_mode = 2; ng.wcalls = 0u;
    assert(fx_nor_window_read(&win, 0x1001ULL, wbuf, 300u, &wgot) == FX_OK && wgot > 0u && wgot < 300u);
    ng.words_mode = 3; ng.wcalls = 0u;
    assert(fx_nor_window_read(&win, 0x1001ULL, wbuf, 300u, &wgot) == FX_CLOSE && wgot == 0u);
    ng.words_mode = 0; ng.wcalls = 0u;
    assert(fx_nor_window_read(&win, 0x1001ULL, wbuf, 300u, &wgot) == FX_OK && wgot == 300u && wbuf[0] == rom[1]);

    /* fx_nor_view_init / read / apply + fx_nor_store_* + fx_nor_image_* */
    const FxOverlayRangeView *recs[2] = {&vs2, &vs1}; /* unsorted -> exercises heapsort */
    FxNorFragment frags[8]; uint32_t req_f = 0u;
    FxNorView nview = {0};
    assert(fx_nor_view_init(NULL, rio, 0x1000u, 128u, app, recs, 2u, frags, 8u, &req_f) == FX_ARGUMENT);
    assert(fx_nor_view_init(&nview, rio, 0x1000u, 128u, app, recs, 2u, frags, 2u, &req_f) == FX_BUDGET && req_f == 4u);
    assert(fx_nor_view_init(&nview, rio, 0x1000u, 128u, other_app, recs, 2u, frags, 8u, &req_f) == FX_INTEGRITY);
    assert(fx_nor_view_init(&nview, rio, 0x1000u, 64u, app, recs, 2u, frags, 8u, &req_f) == FX_BOUNDS);
    const FxOverlayRangeView *dup_recs[2] = {&vs1, &vs1};
    assert(fx_nor_view_init(&nview, rio, 0x1000u, 128u, app, dup_recs, 2u, frags, 8u, &req_f) == FX_INTEGRITY); /* overlapping */
    assert(fx_nor_view_init(&nview, rio, 0x1000u, 128u, app, recs, 2u, frags, 8u, &req_f) == FX_OK && nview.count == 4u);
    assert(fx_nor_view_read(&nview, 0x1000u, out_buf, 128u, NULL) == FX_ARGUMENT);
    assert(fx_nor_view_read(&nview, 0x1000u, &nview, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_view_read(&nview, 0x1000u, frags, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_view_read(&nview, 0x1000u, rs1, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_view_read(&nview, 0x1000u, out_buf, 128u, &got) == FX_OK && got == 128u);
    assert(memcmp(out_buf + 4, d1, 8u) == 0 && memcmp(out_buf + 48, d1, 8u) == 0);
    memcpy(out_buf, orig, 128u);
    assert(fx_nor_view_apply(&nview, 0x1000u, out_buf, 128u) == FX_OK && memcmp(out_buf + 96, d2, 8u) == 0);

    /* FxNorStore + FxNorImage */
    FxNorStore store = {0};
    assert(fx_nor_store_init(NULL, rio, 0x1000u, 128u) == FX_ARGUMENT);
    assert(fx_nor_store_init(&store, rio, 0x1000u, 128u) == FX_OK);
    FxNorSnapshot snap1 = {.view = &nview}, snap2 = {.view = &nview}, snap_null = {0};
    uint64_t rev = 0u;
    assert(fx_nor_store_publish(NULL, 1u, &snap1, &rev) == FX_ARGUMENT);
    assert(fx_nor_store_publish(&store, 99u, &snap1, &rev) == FX_STALE);
    assert(fx_nor_store_publish(&store, 1u, NULL, &rev) == FX_OK); /* same NULL */
    assert(fx_nor_store_publish(&store, 1u, &snap_null, &rev) == FX_STATE);
    assert(fx_nor_store_publish(&store, 1u, &snap1, &rev) == FX_OK && rev == 2u);
    assert(fx_nor_store_publish(&store, 2u, &snap2, &rev) == FX_OK && rev == 3u);
    FxNorReadLease lease = {0};
    assert(fx_nor_store_open(&store, &lease) == FX_OK);
    assert(fx_nor_store_open(&store, &lease) == FX_STATE); /* already open */
    assert(fx_nor_lease_read(&lease, 0x1000u, out_buf, 128u, &got) == FX_OK && got == 128u);
    assert(fx_nor_lease_apply(&lease, 0x1000u, out_buf, 64u) == FX_OK);
    assert(fx_nor_lease_read(&lease, 0x1000u, &lease, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_lease_read(&lease, 0x1000u, &store, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_lease_read(&lease, 0x1000u, &snap2, 16u, &got) == FX_ARGUMENT);
    assert(fx_nor_store_collect(&store, &snap2) == FX_BUSY); /* current + reader */
    assert(fx_nor_store_collect(&store, &snap1) == FX_OK);   /* unlink tail */
    assert(fx_nor_store_collect(&store, &snap1) == FX_STALE);
    assert(fx_nor_store_close(&lease) == FX_OK);
    assert(fx_nor_store_close(&lease) == FX_STALE);

    /* FxNorImage lifecycle + errors */
    OvCtx ic = {.reserve_mode = 0}; FxOverlayMemory imem = {&ic, ov_reserve, ov_release};
    FxNorImage img = {0}; const uint8_t *bptr = NULL; uint32_t bbytes = 0u;
    assert(fx_nor_image_begin(NULL, &store, 0x1000u, 64u, imem) == FX_ARGUMENT);
    assert(fx_nor_image_begin(&img, &store, 0x0900u, 64u, imem) == FX_BOUNDS);
    ic.reserve_mode = 1;
    assert(fx_nor_image_begin(&img, &store, 0x1000u, 64u, imem) == FX_BUDGET);
    ic.reserve_mode = 0;
    assert(fx_nor_image_begin(&img, &store, 0x1000u, 64u, imem) == FX_OK);
    assert(fx_nor_image_step(NULL, 32u) == FX_ARGUMENT);
    assert(fx_nor_image_step(&img, 32u) == FX_BUSY);
    assert(fx_nor_image_step(&img, 32u) == FX_OK);
    assert(fx_nor_image_step(&img, 32u) == FX_STATE);
    assert(fx_nor_image_borrow(&img, NULL, &bbytes) == FX_ARGUMENT);
    assert(fx_nor_image_borrow(&img, &bptr, &bbytes) == FX_OK && bbytes == 64u && memcmp(bptr + 4, d1, 8u) == 0);
    assert(fx_nor_image_cancel(&img) == FX_BUSY);
    assert(fx_nor_image_finish(&img) == FX_OK);
    assert(fx_nor_image_cancel(&img) == FX_OK); /* EMPTY */
    assert(fx_nor_image_finish(&img) == FX_STATE);
    assert(fx_nor_store_publish(&store, 3u, NULL, &rev) == FX_OK);
    assert(fx_nor_store_collect(&store, &snap2) == FX_OK);
    ov_free_leaks(&ic);
}

/* ======================== 3. nor_cpu.c ======================== */
typedef struct {
    uint64_t roots[2];
    uint32_t root_count;
    uint64_t mapped_pa[2][2];
    uint32_t mapped_attr[2][2];
    uint8_t orig_pages[2][4096];
    int fail_target, fail_roots, fail_query, fail_read, fail_phys, fail_unmap, fail_map, fail_sync;
    int free_tbls, has_pte;
    uint32_t unmap_calls, map_calls;
} NcCtx;
static FxResult nc_roots(void *c, uint64_t *out, uint32_t cap, uint32_t *cnt) {
    NcCtx *n = (NcCtx *)c;
    if (n->fail_roots) return n->fail_roots == 2 ? FX_BUSY : FX_IO;
    *cnt = n->root_count;
    if (out) { for (uint32_t i = 0; i < n->root_count && i < cap; ++i) out[i] = n->roots[i]; }
    return cap < n->root_count ? FX_BUDGET : FX_OK;
}
static FxResult nc_query(void *c, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    NcCtx *n = (NcCtx *)c;
    if (n->fail_query) return FX_IO;
    uint32_t r = (root == n->roots[1]) ? 1u : 0u;
    uint32_t p = (uint32_t)((va - 0x40000000ULL) / 4096u);
    if (n->mapped_pa[r][p] == 0u) return FX_EMPTY;
    *pa = n->mapped_pa[r][p]; *attr = n->mapped_attr[r][p];
    return FX_OK;
}
static FxResult nc_query_pte(void *c, uint64_t root, uint64_t va, uint64_t *pte) {
    NcCtx *n = (NcCtx *)c; (void)root; (void)va;
    if (!n->has_pte) return FX_CAPABILITY;
    *pte = 0x703ULL; return FX_OK;
}
static FxResult nc_read(void *c, uint64_t va, void *dst, uint32_t bytes) {
    NcCtx *n = (NcCtx *)c;
    if (n->fail_read) return FX_IO;
    uint32_t p = (uint32_t)((va - 0x40000000ULL) / 4096u);
    memcpy(dst, n->orig_pages[p], bytes);
    return FX_OK;
}
static FxResult nc_phys(void *c, uintptr_t va, uint64_t *pa) {
    NcCtx *n = (NcCtx *)c;
    if (n->fail_phys == 1) return FX_IO;
    if (n->fail_phys == 2) { *pa = 0x80000001ULL; return FX_OK; } /* unaligned */
    *pa = 0x80000000ULL + ((va & 0xFFFFFu) & ~4095ULL);
    return FX_OK;
}
static FxResult nc_unmap(void *c, uint64_t root, uint64_t va) {
    NcCtx *n = (NcCtx *)c;
    ++n->unmap_calls;
    if (n->fail_unmap && (int)n->unmap_calls == n->fail_unmap) return FX_IO;
    uint32_t r = (root == n->roots[1]) ? 1u : 0u;
    uint32_t p = (uint32_t)((va - 0x40000000ULL) / 4096u);
    n->mapped_pa[r][p] = 0u;
    return FX_OK;
}
static FxResult nc_map(void *c, uint64_t root, uint64_t va, uint64_t pa, uint32_t attr) {
    NcCtx *n = (NcCtx *)c;
    ++n->map_calls;
    if (n->fail_map && (int)n->map_calls == n->fail_map) return FX_IO;
    uint32_t r = (root == n->roots[1]) ? 1u : 0u;
    uint32_t p = (uint32_t)((va - 0x40000000ULL) / 4096u);
    n->mapped_pa[r][p] = pa; n->mapped_attr[r][p] = attr;
    return FX_OK;
}
static FxResult nc_map_pte(void *c, uint64_t root, uint64_t va, uint64_t pa, uint64_t pte_a) {
    (void)pte_a; return nc_map(c, root, va, pa, 0x403u);
}
static FxResult nc_sync(void *c, uintptr_t ram, uint32_t bytes, uint32_t insn) {
    NcCtx *n = (NcCtx *)c; (void)ram; (void)bytes; (void)insn;
    return n->fail_sync ? FX_IO : FX_OK;
}
static FxResult nc_wrap(void *c, FxResult (*body)(void *), void *arg) { (void)c; return body(arg); }
static FxResult nc_target(void *c, uint64_t va, uint32_t bytes) {
    NcCtx *n = (NcCtx *)c; (void)va; (void)bytes;
    return n->fail_target ? FX_CAPABILITY : FX_OK;
}
static uint32_t nc_free_tables(void *c) { return (uint32_t)((NcCtx *)c)->free_tbls; }

static void test_nor_cpu_closure(void) {
    static NcCtx nc;
    memset(&nc, 0, sizeof(nc));
    nc.roots[0] = 0x10000ULL; nc.roots[1] = 0x20000ULL; nc.root_count = 2u;
    nc.mapped_pa[0][0] = nc.mapped_pa[1][0] = 0x30000000ULL;
    nc.mapped_pa[0][1] = nc.mapped_pa[1][1] = 0x30001000ULL;
    nc.mapped_attr[0][0] = nc.mapped_attr[1][0] = 0x403u;
    nc.mapped_attr[0][1] = nc.mapped_attr[1][1] = 0x403u;
    memset(nc.orig_pages[0], 0x33, 4096u); memset(nc.orig_pages[1], 0x44, 4096u);
    nc.free_tbls = 16; nc.has_pte = 1;
    uint8_t repl[4096]; memset(repl, 0x99, sizeof(repl));
    uint8_t exp[32];
    { FxSha256 h; fx_sha256_init(&h); fx_sha256_update(&h, nc.orig_pages[0] + 2048u, 2048u); fx_sha256_update(&h, nc.orig_pages[1], 2048u); fx_sha256_final(&h, exp); }

    OvCtx oc = {0}; FxOverlayMemory mem = {&oc, ov_reserve, ov_release};
    FxNorCpuPort port = {
        .context = &nc, .roots = nc_roots, .query = nc_query, .read = nc_read,
        .physical = nc_phys, .unmap = nc_unmap, .map = nc_map, .sync = nc_sync,
        .snapshot = nc_wrap, .transaction = nc_wrap, .target = nc_target,
        .free_tables = nc_free_tables, .query_pte = nc_query_pte, .map_pte = nc_map_pte,
    };
    FxNorCpuImage job = {0};
    assert(fx_nor_cpu_begin(NULL, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_ARGUMENT);
    assert(fx_nor_cpu_begin(&job, (FxNorCpuPort){0}, mem, 0x40000800ULL, repl, 4096u, exp) == FX_ARGUMENT);
    assert(fx_nor_cpu_begin(&job, port, mem, UINT64_MAX - 10u, repl, 4096u, exp) == FX_BOUNDS);
    nc.fail_target = 1; assert(fx_nor_cpu_begin(&job, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_CAPABILITY); nc.fail_target = 0;
    nc.root_count = 0u; assert(fx_nor_cpu_begin(&job, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_CAPABILITY); nc.root_count = 2u;

    /* Full 2-root, 2-page prepare -> publish -> restore -> cancel */
    assert(fx_nor_cpu_begin(&job, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_OK);
    assert(fx_nor_cpu_step(NULL, 4096u) == FX_ARGUMENT);
    assert(fx_nor_cpu_step(&job, 100u) == FX_ARGUMENT);
    assert(fx_nor_cpu_step(&job, 4096u) == FX_BUSY); /* page 0 */
    assert(fx_nor_cpu_step(&job, 4096u) == FX_OK);   /* page 1 + sha OK -> READY */
    assert(fx_nor_cpu_step(&job, 4096u) == FX_STATE);
    nc.free_tbls = 0; assert(fx_nor_cpu_publish(&job) == FX_BUDGET); /* failed */
    /* Retry fresh with free_tbls=16, publish + restore */
    assert(fx_nor_cpu_cancel(&job) == FX_OK);
    nc.free_tbls = 16;
    assert(fx_nor_cpu_begin(&job, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_OK);
    assert(fx_nor_cpu_step(&job, 8192u) == FX_OK);
    assert(fx_nor_cpu_publish(&job) == FX_OK);
    assert(fx_nor_cpu_publish(&job) == FX_STATE);
    assert(fx_nor_cpu_cancel(NULL) == FX_ARGUMENT);
    assert(fx_nor_cpu_cancel(&job) == FX_BUSY); /* escaped */
    assert(fx_nor_cpu_restore(&job) == FX_OK);
    assert(fx_nor_cpu_restore(&job) == FX_STATE);
    /* Rollback on mid-transaction map failure (non-PTE map fallback too) */
    FxNorCpuImage job2 = {0};
    nc.has_pte = 0; nc.fail_map = 2; nc.map_calls = 0u; nc.unmap_calls = 0u;
    assert(fx_nor_cpu_begin(&job2, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_OK);
    assert(fx_nor_cpu_step(&job2, 8192u) == FX_OK);
    assert(fx_nor_cpu_publish(&job2) == FX_IO);
    assert(nc.mapped_pa[0][0] == 0x30000000ULL && nc.mapped_pa[1][0] == 0x30000000ULL);
    assert(fx_nor_cpu_cancel(&job2) == FX_OK);
    nc.fail_map = 0;
    /* Mismatched PA across roots -> FX_STALE during prepare */
    nc.mapped_pa[1][0] = 0x30009000ULL;
    assert(fx_nor_cpu_begin(&job2, port, mem, 0x40000800ULL, repl, 4096u, exp) == FX_OK);
    assert(fx_nor_cpu_step(&job2, 4096u) == FX_STALE);
    assert(fx_nor_cpu_cancel(&job2) == FX_OK);
    nc.mapped_pa[1][0] = 0x30000000ULL;
    /* Bad SHA -> FX_INTEGRITY */
    uint8_t bad_exp[32]; memcpy(bad_exp, exp, 32u); bad_exp[0] ^= 1u;
    assert(fx_nor_cpu_begin(&job2, port, mem, 0x40000800ULL, repl, 4096u, bad_exp) == FX_OK);
    assert(fx_nor_cpu_step(&job2, 8192u) == FX_INTEGRITY);
    assert(fx_nor_cpu_cancel(&job2) == FX_OK);
    ov_free_leaks(&oc);
}

/* ======================== 4. capture_profile.c + video_configuration.c ======================== */
static FxCaptureProfile make_valid_profile(uint32_t codec) {
    FxCaptureProfile p = {0};
    p.abi = FX_CAPTURE_ABI; p.bytes = sizeof(p); p.mode_id = 1u; p.codec = codec;
    p.source = (FxCaptureSize){6048u, 4032u};
    p.stored = (FxCaptureSize){6000u, 4000u};
    p.receiver_x = 16u; p.receiver_y = 16u;
    p.active_source = (FxCaptureRect){32u, 32u, 3840u, 2160u};
    p.active_stored = (FxCaptureRect){16u, 16u, 3840u, 2160u};
    p.preview_source = p.active_source;
    p.preview = (FxCaptureSize){1920u, 1080u};
    p.fps_num = 24000u; p.fps_den = 1001u;
    p.file_bytes_per_second = 100000000ULL;
    if (fx_capture_codec_is_raw(codec)) {
        p.cpc_pitch = 16384u; p.cpc_frame_bytes = 16384u * 4032u;
        p.raw_unit_bytes = 4096u; p.raw_count = 1024u;
        p.raw_total_bytes = 4096ULL * 1024ULL; p.raw_region_capacity = p.raw_total_bytes * 2u;
    }
    return p;
}

static void test_capture_and_video_cfg_closure(void) {
    assert(fx_capture_profile_check(NULL) == FX_ARGUMENT);
    for (uint32_t c = FX_CAPTURE_CODEC_R3D; c <= FX_CAPTURE_CODEC_MAX; ++c) {
        FxCaptureProfile p = make_valid_profile(c);
        assert(fx_capture_profile_check(&p) == FX_OK);
    }
    FxCaptureProfile b = make_valid_profile(FX_CAPTURE_CODEC_R3D);
    b.abi = 0u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.bytes = 1u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.mode_id = 0u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.codec = 0u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.codec = 99u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.reserved = 1u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.flags = 1u; assert(fx_capture_profile_check(&b) == FX_ARGUMENT);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.width = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.height = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.x = 6049u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.y = 4033u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.width = 6040u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_source.height = 4030u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_stored.width = 9999u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview_source.width = 9999u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.fps_num = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.fps_den = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview.width = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview.height = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_unit_bytes = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_count = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.cpc_pitch = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_region_capacity = 0u; assert(fx_capture_profile_check(&b) == FX_BOUNDS);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_stored.width = 100u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_stored.height = 100u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.receiver_x = 40u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.receiver_y = 40u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_stored.x = 12u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.active_stored.y = 12u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.stored.width = 6040u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.stored.height = 4030u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview_source.x = 0u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview_source.y = 0u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview_source.width = 1920u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview_source.height = 1080u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.preview.width = 1921u; assert(fx_capture_profile_check(&b) == FX_INTEGRITY);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.file_bytes_per_second = 0u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_H265_10); b.cpc_frame_bytes = 123u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.cpc_frame_bytes = 123u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_H265_10); b.raw_total_bytes = 100u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_total_bytes = 100u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_region_capacity = 100u; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_unit_bytes = 1500u; b.raw_total_bytes = 1500ULL * b.raw_count; assert(fx_capture_profile_check(&b) == FX_BUDGET);
    b = make_valid_profile(FX_CAPTURE_CODEC_R3D); b.raw_unit_bytes = 1024u; b.raw_total_bytes = 1024ULL * b.raw_count; assert(fx_capture_profile_check(&b) == FX_BUDGET);

    /* video_configuration.c: legacy ABI 3 + v4 + UTF-8 label matrix + dup IDs */
    FxVideoConfiguration cfg = {0};
    cfg.abi = FX_VIDEO_LEGACY_ABI; cfg.bytes = sizeof(cfg); cfg.count = 2u;
    for (uint32_t i = 0; i < 2u; ++i) {
        cfg.modes[i].profile = make_valid_profile(FX_CAPTURE_CODEC_H265_10);
        cfg.modes[i].profile.mode_id = i + 1u;
        cfg.modes[i].native_codec = 1u; cfg.modes[i].native_family = 1u; cfg.modes[i].stock_row = 1u;
        for (uint32_t j = 0; j < FX_VIDEO_RECORDS; ++j) {
            cfg.modes[i].records[j].abi = 1u;
            cfg.modes[i].records[j].bytes = 16u;
            cfg.modes[i].records[j].count = 1u;
            cfg.modes[i].records[j].edit[0] = (FxRecordEdit){.offset = 0u, .width = 4u, .before = 0u, .after = 1u};
        }
    }
    /* Valid 1,2,3,4-byte UTF-8 */
    memcpy(cfg.modes[0].label, "A\xC3\xA9\xE4\xB8\xAD\xF0\x9F\x98\x80", 11u);
    strcpy(cfg.modes[1].label, "Mode2");
    assert(fx_video_configuration_check(&cfg, sizeof(cfg)) == FX_OK);
    assert(fx_video_configuration_check(NULL, sizeof(cfg)) == FX_ARGUMENT);
    assert(fx_video_configuration_check(&cfg, 4u) == FX_ARGUMENT);
    cfg.abi = 99u; assert(fx_video_configuration_check(&cfg, sizeof(cfg)) == FX_ARGUMENT); cfg.abi = FX_VIDEO_LEGACY_ABI;
    cfg.reserved = 1u; assert(fx_video_configuration_check(&cfg, sizeof(cfg)) == FX_ARGUMENT); cfg.reserved = 0u;
    cfg.count = 3u; assert(fx_video_configuration_check(&cfg, sizeof(cfg)) == FX_ARGUMENT); cfg.count = 2u;
    cfg.abi = FX_VIDEO_CONFIGURATION_ABI; cfg.bytes = fx_video_configuration_bytes(2u);
    assert(fx_video_configuration_check(&cfg, cfg.bytes) == FX_OK);
    assert(fx_video_configuration_check(&cfg, cfg.bytes - 1u) == FX_ARGUMENT);
    cfg.modes[1].profile.mode_id = 1u; assert(fx_video_configuration_check(&cfg, cfg.bytes) == FX_ARGUMENT); cfg.modes[1].profile.mode_id = 2u;
    cfg.modes[0].native_codec = 0u; assert(fx_video_configuration_check(&cfg, cfg.bytes) == FX_ARGUMENT); cfg.modes[0].native_codec = 1u;
    /* Invalid UTF-8 labels */
    const char *bad_labels[] = {
        "", "\x01", "\x7F", "\x80", "\xC0\xAF", "\xC2", "\xC2\x20",
        "\xE0\x80\x80", "\xED\xA0\x80", "\xF0\x80\x80\x80", "\xF4\x90\x80\x80",
    };
    for (uint32_t i = 0; i < sizeof(bad_labels)/sizeof(bad_labels[0]); ++i) {
        memset(cfg.modes[0].label, 0, sizeof(cfg.modes[0].label));
        memcpy(cfg.modes[0].label, bad_labels[i], strlen(bad_labels[i]));
        assert(fx_video_configuration_check(&cfg, cfg.bytes) == FX_ARGUMENT);
    }
    memset(cfg.modes[0].label, 'Z', sizeof(cfg.modes[0].label)); /* no NUL */
    assert(fx_video_configuration_check(&cfg, cfg.bytes) == FX_ARGUMENT);
}

/* ======================== 5. accounting.c + module_load_buffer.c + file_card.c ======================== */
static void *idx_alloc(void *c, uint32_t n) {
    int *fail = (int *)c;
    if (fail && *fail) return NULL;
    return calloc(1u, n ? n : 1u);
}
static void idx_free(void *c, void *p) { (void)c; free(p); }

typedef struct {
    const uint8_t *data;
    uint32_t len, pos;
    int open_rc, read_rc, close_rc, mode; /* mode: 0=ok, 1=short_eof, 2=extra_byte, 3=over_done, 4=limit_calls */
} FcCtx;
static int32_t fc_open(void *c, const char *p, uint32_t flags) { (void)p; (void)flags; FcCtx *f = (FcCtx *)c; f->pos = 0u; return f->open_rc; }
static uint32_t fc_read(void *c, int32_t fd, void *dst, uint32_t req, uint32_t *done) {
    (void)fd; FcCtx *f = (FcCtx *)c;
    if (f->read_rc) return (uint32_t)f->read_rc;
    if (f->mode == 3) { *done = req + 1u; return 0u; }
    if (f->mode == 4) { *done = 1u; *(uint8_t *)dst = 0x11u; return 0u; }
    if (f->pos >= f->len) {
        if (f->mode == 2) { *(uint8_t *)dst = 0xAAu; *done = 1u; return 0u; }
        *done = 0u; return 0u;
    }
    uint32_t n = f->len - f->pos;
    if (f->mode == 1 && n > 4u) n = 4u;
    if (n > req) n = req;
    memcpy(dst, f->data + f->pos, n);
    f->pos += n;
    if (f->mode == 1) f->pos = f->len;
    *done = n;
    return 0u;
}
static uint32_t fc_close(void *c, int32_t fd) { (void)fd; return (uint32_t)((FcCtx *)c)->close_rc; }

static void test_accounting_mlb_filecard_closure(void) {
    int fail_alloc = 0;
    FxIndexMemory mem = {&fail_alloc, idx_alloc, idx_free};
    FxAccountState st = {0};
    assert(fx_account_init(NULL, 1u, 1u, mem) == FX_ARGUMENT);
    assert(fx_account_init(&st, 1u, 0u, mem) == FX_ARGUMENT);
    assert(fx_account_init(&st, 1u, 1u, (FxIndexMemory){NULL, idx_alloc, NULL}) == FX_ARGUMENT);
    assert(fx_account_init(&st, 1u, 1u, mem) == FX_OK);
    assert(fx_account_init(&st, 1u, 1u, mem) == FX_BUSY);

    FxAccountRow *r1 = NULL, *r2 = NULL;
    char long64[65]; memset(long64, 'a', 64u); long64[64] = 0;
    assert(fx_account_get(NULL, "a", FX_ACCOUNT_MANAGED, 0u, &r1) == FX_ARGUMENT);
    assert(fx_account_get(&st, "", FX_ACCOUNT_MANAGED, 0u, &r1) == FX_ARGUMENT);
    assert(fx_account_get(&st, "a", 32u, 0u, &r1) == FX_ARGUMENT);
    assert(fx_account_get(&st, "a", 0u, 0u, &r1) == FX_ARGUMENT); /* invalid kind */
    assert(fx_account_get(&st, long64, FX_ACCOUNT_MANAGED, 0u, &r1) == FX_ARGUMENT);
    assert(fx_account_get(&st, "row.one", FX_ACCOUNT_MANAGED, 1024u, &r1) == FX_OK && r1 != NULL);
    assert(fx_account_get(&st, "row.one", FX_ACCOUNT_MANAGED, 1024u, &r1) == FX_ARGUMENT); /* *out != NULL */
    assert(fx_account_get(&st, "row.one", FX_ACCOUNT_VIEW, 1024u, &r2) == FX_STATE);
    assert(fx_account_get(&st, "row.one", FX_ACCOUNT_MANAGED, 2048u, &r2) == FX_STATE);
    assert(fx_account_get(&st, "row.one", FX_ACCOUNT_MANAGED, 1024u, &r2) == FX_OK && r2 == r1);
    fail_alloc = 1; r2 = NULL;
    assert(fx_account_get(&st, "row.fail", FX_ACCOUNT_MANAGED, 0u, &r2) == FX_BUDGET);
    fail_alloc = 0;
    st.metadata_limit = 1u;
    assert(fx_account_get(&st, "row.lim", FX_ACCOUNT_MANAGED, 0u, &r2) == FX_BUDGET);
    st.metadata_limit = FX_ACCOUNT_METADATA_BUDGET;

    /* Static row + EXTERNAL / VIEW / MANAGED acquire/retain/unretain/release + overflow/underflow */
    FxAccountRow srow = {0};
    assert(fx_account_register_static(&st, &srow, "row.one", FX_ACCOUNT_EXTERNAL, 0u) == FX_STATE);
    assert(fx_account_register_static(&st, &srow, "ext.one", FX_ACCOUNT_EXTERNAL, 0u) == FX_OK);
    assert(fx_account_register_static(&st, &srow, "ext.two", FX_ACCOUNT_EXTERNAL, 0u) == FX_ARGUMENT); /* already bound */
    assert(fx_account_acquire(&srow, 1u, 1u, 0u) == FX_ARGUMENT); /* EXTERNAL bytes!=0 */
    assert(fx_account_acquire(&srow, 0u, 2u, 1u) == FX_OK);
    assert(fx_account_release(&srow, 0u, 2u, 1u) == FX_OK);
    assert(fx_account_acquire(r1, 64u, 1u, 2u) == FX_ARGUMENT); /* retained > 1 */
    assert(fx_account_acquire(r1, 64u, 1u, 1u) == FX_OK);
    assert(fx_account_release(r1, 64u, 1u, 1u) == FX_OK);
    assert(fx_account_unretain(r1, 1u, 0u) == FX_STATE); /* underflow -> INVALID */
    assert(fx_account_acquire(r1, UINT64_MAX, 1u, 0u) == FX_OK);
    assert(fx_account_acquire(r1, 1u, 0u, 0u) == FX_STATE); /* overflow */
    assert(fx_account_release(r1, UINT64_MAX, 1u, 0u) == FX_OK);

    /* Observers & SharedAccounts */
    FxAllocationObserver obs = fx_account_observer(r1);
    obs.event(obs.context, 32u, FX_ALLOC_REQUESTED);
    obs.event(obs.context, 32u, FX_ALLOC_PUBLISHED);
    obs.event(obs.context, 32u, FX_ALLOC_FREE_PUBLISHED);
    obs.event(obs.context, 32u, FX_ALLOC_UNTRACKED);
    FxPlatformOwner own = {0}; own.accounting = &st;
    fx_account_owner_bind(&own);
    fx_account_owner_bind(&own); /* already bound */
    FxAllocationObserver bq = fx_account_bus_queues(&own);
    bq.event(bq.context, 16u, FX_ALLOC_REQUESTED);
    bq.event(bq.context, 16u, FX_ALLOC_FREE_PENDING);
    (void)fx_account_task_storage(&own); (void)fx_account_hook_storage(&own);

    FxSharedAccounts sa = {0};
    assert(fx_shared_accounts_init(&sa, mem, 0u, 16u) == FX_ARGUMENT);
    assert(fx_shared_accounts_init(&sa, mem, 64u, 64u) == FX_OK);
    _Atomic uint32_t t1 = 0u, t2 = 0u, t3 = 0u;
    FxRetainedAccount rui = fx_shared_ui_account(&sa), rtxt = fx_shared_text_account(&sa), rldr = fx_shared_loader_account(&sa);
    rui.publish(rui.context, &t1, 16u); rui.publish(rui.context, &t1, 16u);
    rtxt.publish(rtxt.context, &t2, 16u); rldr.publish(rldr.context, &t3, 16u);

    /* Resource ops + info + next + destroy */
    st.shared = &sa.state;
    uint64_t ck = 0u; FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_account_resource(NULL, FX_RESOURCE_ATTACH, NULL, NULL, 1u, &ck, &q, &a) == FX_ARGUMENT);
    assert(fx_account_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_account_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_QUERY;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_SHARED_QUERY;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_ENUM; q.arg[3] = 0u;
    while (fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK) q.arg[3] = a.value[0];
    q.arg[2] = FX_ACCOUNT_SHARED_ENUM; q.arg[3] = 0u;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = 99u; assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT);
    assert(fx_account_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_account_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, &q, &a) == FX_STALE);

    /* module_load_buffer.c */
    FxModuleLoadBuffer mlb = {0};
    assert(fx_module_load_buffer_account(NULL, r1) == FX_ARGUMENT);
    assert(fx_module_load_buffer_account(&mlb, r1) == FX_OK);
    assert(fx_module_load_buffer_open(&mlb, mem, 64u) == FX_ARGUMENT); /* <=128 */
    fail_alloc = 1; assert(fx_module_load_buffer_open(&mlb, mem, 256u) == FX_BUDGET); fail_alloc = 0;
    assert(fx_module_load_buffer_open(&mlb, mem, 256u) == FX_OK);
    assert(fx_module_load_buffer_open(&mlb, mem, 256u) == FX_BUSY);
    assert(fx_module_load_buffer_account(&mlb, r1) == FX_BUSY);
    FxFileCard fcard = {0}; FxCardReceipt rcpt = {0};
    fcard.opened = 1u;
    assert(fx_module_load_buffer_finish(&mlb, &fcard, &rcpt, FX_OK) == FX_BUSY); /* retains */
    assert(fx_module_load_buffer_finish(&mlb, &fcard, &rcpt, FX_OK) == FX_CLOSE);
    free(mlb.data); /* retained intentionally */
    assert(fx_account_release(r1, 257u, 1u, 1u) == FX_OK);
    /* Clean open + finish with buffer match */
    memset(&mlb, 0, sizeof(mlb)); memset(&fcard, 0, sizeof(fcard));
    assert(fx_module_load_buffer_account(&mlb, r1) == FX_OK);
    assert(fx_module_load_buffer_open(&mlb, mem, 256u) == FX_OK);
    fcard.buffer = mlb.data;
    assert(fx_module_load_buffer_finish(&mlb, &fcard, &rcpt, FX_OK) == FX_OK);
    assert(fx_module_load_buffer_finish(&mlb, NULL, NULL, FX_OK) == FX_OK); /* already empty */
    assert(fx_account_destroy(&st) == FX_OK);

    /* file_card.c */
    uint8_t src_pkg[200], dst_pkg[201];
    memset(src_pkg, 0x5Au, sizeof(src_pkg));
    FcCtx fctx = {.data = src_pkg, .len = sizeof(src_pkg), .open_rc = 3};
    FxTextFiles tfiles = {&fctx, fc_open, NULL, fc_read, fc_close};
    memset(&fcard, 0, sizeof(fcard));
    assert(fx_file_card_load(NULL, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_ARGUMENT);
    assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, 10u, sizeof(src_pkg)) == FX_ARGUMENT);
    fctx.open_rc = -1; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_IO);
    fctx.open_rc = 3; fctx.read_rc = 7; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_IO);
    fctx.read_rc = 0; fctx.mode = 1; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_BOUNDS);
    fctx.mode = 2; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_BOUNDS);
    fctx.mode = 3; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_BOUNDS);
    fctx.mode = 0; fctx.close_rc = 9; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_CLOSE);
    fctx.close_rc = 0; assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_OK);
    FxCardIO cio = {0}; fx_file_card_io(&fcard, &cio);
    uint64_t cbytes = 0u; uint32_t cdone = 0u; uint8_t cbuf[64];
    assert(cio.open(cio.context, "wrong", &cbytes) != 0);
    assert(cio.open(cio.context, "m", &cbytes) == 0 && cbytes == sizeof(src_pkg));
    assert(cio.open(cio.context, "m", &cbytes) != 0); /* already opened */
    assert(fx_file_card_load(&fcard, &tfiles, "A:\\m", "m", dst_pkg, sizeof(dst_pkg), sizeof(src_pkg)) == FX_BUSY);
    assert(cio.read(cio.context, dst_pkg, 64u, &cdone) == 0 && cdone == 64u); /* in-place */
    assert(cio.read(cio.context, cbuf, 64u, &cdone) == 0 && cdone == 64u && cbuf[0] == 0x5Au);
    assert(cio.close(cio.context) == 0);
    assert(cio.close(cio.context) != 0);
}

/* ======================== 6. runtime.c + exec.c + loader.c + settings.c ======================== */
static int card_err_open(void *c, const char *p, uint64_t *b) { (void)c; (void)p; *b = 256u; return 0; }
static int card_err_read(void *c, uint8_t *out, uint32_t req, uint32_t *done) { (void)c; (void)out; (void)req; *done = 0u; return 1; }
static int card_err_close(void *c) { return *(int *)c; }

static void test_runtime_exec_loader_settings_closure(void) {
    /* runtime.c */
    FxRuntime rt = {0}; FxLease l = {0};
    assert(fx_panic(&rt, FX_IO, 1u) == FX_ARGUMENT); /* uninit */
    fx_init(&rt, 3u, 1024u);
    assert(fx_panic(&rt, FX_OK, 1u) == FX_ARGUMENT);
    assert(fx_reject(&rt, FX_IO, 1u) == FX_STATE);
    assert(fx_begin(&rt, 0u, 0u, 10u, 100u) == FX_ARGUMENT); /* bytes==0 -> DISABLED */
    fx_init(&rt, 3u, 1024u); assert(fx_begin(&rt, 8u, 100u, 10u, 100u) == FX_CAPABILITY);
    fx_init(&rt, 3u, 1024u); assert(fx_begin(&rt, 1u, 2048u, 10u, 100u) == FX_BUDGET);
    fx_init(&rt, 3u, 1024u); assert(fx_begin(&rt, 1u, 128u, 10u, 100u) == FX_OK);
    assert(fx_begin(&rt, 1u, 128u, 10u, 100u) == FX_STATE);
    assert(fx_poll(&rt, 5u) == FX_INTEGRITY); /* clock backwards -> PANIC */
    assert(fx_poll(&rt, 20u) == FX_STATE);
    fx_init(&rt, 3u, 1024u); assert(fx_begin(&rt, 1u, 128u, 10u, 100u) == FX_OK);
    assert(fx_reject(&rt, FX_IO, 1u) == FX_IO && fx_release_allowed(&rt) == 1);
    fx_init(&rt, 3u, 1024u); assert(fx_begin(&rt, 1u, 128u, 10u, 100u) == FX_OK);
    assert(fx_prepared(&rt, 20u) == FX_OK);
    assert(fx_publish(&rt, 25u) == FX_OK);
    assert(fx_heartbeat(&rt, 30u) == FX_OK);
    assert(fx_execution_idle(&rt, 35u) == FX_OK);
    assert(fx_execution_idle(&rt, 35u) == FX_STATE);
    assert(fx_acquire(&rt, 1u, 36u, &l) == FX_STATE); /* idle */
    assert(fx_heartbeat(&rt, 500u) == FX_OK); /* idle ignores deadline */
    assert(fx_execution_resume(&rt, 500u) == FX_OK);
    assert(fx_execution_resume(&rt, 505u) == FX_OK); /* not idle -> no-op */
    FxLease ls[FX_MAX_LEASES];
    for (uint32_t i = 0; i < FX_MAX_LEASES; ++i) assert(fx_acquire(&rt, 1u, 510u, &ls[i]) == FX_OK);
    assert(fx_acquire(&rt, 1u, 510u, &l) == FX_BUSY);
    assert(fx_execution_idle(&rt, 510u) == FX_BUSY);
    assert(fx_disable(&rt, 510u, 100u) == FX_OK);
    assert(fx_confirm_quiesced(&rt, 2u, 515u) == FX_STALE);
    assert(fx_confirm_quiesced(&rt, 1u, 515u) == FX_OK);
    for (uint32_t i = 0; i < FX_MAX_LEASES; ++i) assert(fx_release(&rt, ls[i], 520u) == FX_OK);
    assert(rt.phase == FX_DISABLED && fx_release_allowed(&rt) == 1);
    assert(fx_release(&rt, ls[0], 525u) == FX_STALE);

    /* exec.c: fx_exec_plan + fx_exec_layout_stacks */
    FxModule m = {0}; uint64_t plan[8];
    assert(fx_exec_plan(NULL, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_ARGUMENT);
    assert(fx_exec_plan(&m, 0x10001ULL, 0x20000ULL, 8192u, plan, 2u) == FX_ARGUMENT);
    assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 1u) == FX_ARGUMENT);
    assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_STATE);
    m.prepared = 1u; m.abi = FX_ABI; m.isa = FX_ISA_AARCH64; m.bytes = 8192u; m.segment_count = 2u; m.entry_offset = 0u;
    m.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = 128u, .memory_bytes = 128u, .flags = FX_READ | FX_EXECUTE};
    m.segments[1] = (FxSegment){.image_offset = 4096u, .file_bytes = 64u, .memory_bytes = 128u, .flags = FX_READ | FX_WRITE};
    assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_OK);
    m.segments[1].image_offset = 256u; /* same page, different perms -> FX_INTEGRITY */
    assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_INTEGRITY);
    m.segments[1].image_offset = 4096u; m.segments[0].flags = FX_READ | FX_WRITE | FX_EXECUTE;
    assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_BOUNDS); /* W^X */
    m.segments[0].flags = FX_READ; assert(fx_exec_plan(&m, 0x10000ULL, 0x20000ULL, 8192u, plan, 2u) == FX_INTEGRITY); /* no exec entry */
    FxExecLayout lay = {0};
    assert(fx_exec_layout(4096u, 512u, 8192u, 4096u, 0u, &lay) == FX_OK);
    assert(fx_exec_layout(0u, 512u, 8192u, 4096u, 0u, &lay) == FX_ARGUMENT);
    assert(fx_exec_layout_stacks(4096u, 512u, 8192u, 4096u, 0u, (FxModuleStacks){0u, 0u}, &lay) == FX_ARGUMENT);

    /* loader.c + settings.c */
    FxLoader ldr = {0}; fx_loader_init(&ldr, 1u, 65536u);
    int close_fail = 1;
    FxCardIO bad_io = {&close_fail, card_err_open, card_err_read, card_err_close};
    uint8_t fw[32] = {1}, dig[32] = {2}, pkg[512], img_b[4096];
    assert(fx_loader_prepare(&ldr, &bad_io, "m", 256u, dig, fw, pkg, sizeof(pkg), img_b, sizeof(img_b), 10u, 100u) == FX_IO);
    assert(ldr.runtime.phase == FX_PANIC); /* card close fail -> panic */
    assert(fx_loader_source_released(NULL) == FX_ARGUMENT);
    assert(fx_loader_source_released(&ldr) == FX_STATE);
    assert(fx_loader_activate(NULL, 10u) == FX_ARGUMENT);
    assert(fx_loader_activate_mapped(&ldr, NULL, 10u) == FX_ARGUMENT);
    assert(fx_loader_confirm_quiesced(&ldr, 99u, 10u) == FX_STALE);

    FxSettings set = {0}; FxSettingsView sv = {0};
    fx_settings_view(&set, &sv); /* invalid abi -> Unavailable */
    assert(strcmp(sv.status, "Unavailable") == 0);
    fx_settings_init(&set);
    fx_settings_view(&set, &sv); assert(sv.activate_enabled == 1);
    assert(fx_settings_choose(&set, (FxUiAction)99, 10u, 100u) == FX_ARGUMENT);
    assert(fx_settings_choose(&set, FX_UI_USB_ON, 10u, 100u) == FX_STATE);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 100u) == FX_STATE);
    assert(fx_settings_choose(&set, FX_UI_DEACTIVATE, 10u, 100u) == FX_OK && set.stage == FX_PAGE_DISABLED);
    fx_settings_init(&set);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&set) == FX_OK);
    assert(fx_settings_choose(&set, FX_UI_DEACTIVATE, 10u, 100u) == FX_BUSY); /* loading without extension */
    assert(fx_settings_storage_failed(&set, FX_OK, 1) == FX_ARGUMENT);
    assert(fx_settings_storage_failed(&set, FX_IO, 1) == FX_IO && set.stage == FX_PAGE_DISABLED);
    fx_settings_init(&set);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&set) == FX_OK);
    assert(fx_settings_storage_failed(&set, FX_IO, 0) == FX_IO && set.stage == FX_PAGE_PANIC);
    fx_settings_init(&set);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&set) == FX_OK);
    FxExtension ext = {0}; FxActivation act = {0};
    assert(fx_settings_load_self_verified(&set, &ext, &act) == FX_ARGUMENT);
    assert(fx_settings_tick(&set, 10u) == FX_OK);
    assert(fx_settings_publish(&set, 10u) == FX_STATE);
    assert(fx_settings_confirm_stopped(&set, 10u) == FX_STATE);
}

int main(void) {
    alarm(30);
    test_overlay_and_bulk_closure();
    test_overlay_ranges_and_nor_closure();
    test_nor_cpu_closure();
    test_capture_and_video_cfg_closure();
    test_accounting_mlb_filecard_closure();
    test_runtime_exec_loader_settings_closure();
    puts("TEST09_PURE_BRANCH_CLOSURE_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/overlay.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/overlay_bulk.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/nor_cpu.c',
            ROOT / 'src/capture_profile.c',
            ROOT / 'src/video_configuration.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/file_card.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/card.c',
            ROOT / 'src/module.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/exec.c',
            ROOT / 'src/debug.c',
            ROOT / 'src/settings.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w4_t09_') as td_s:
            r = _build_and_run(Path(td_s), 't09_pure_br', srcs, c_src)
            self.assertIn('TEST09_PURE_BRANCH_CLOSURE_OK', r.stdout)

    def test_10_core_o2_branch_closure_platform_native(self) -> None:
        """Exhaustive behavioral contract & boundary-branch closure for Platform/UI/Native Core C11 modules:
        scene, machine, capacity, worker_wait, platform_bindings, platform_ui_snapshot,
        platform_ui_events, ui_document, ui_dispatch, native_editor."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_accounting.h"
#include "fenestra_capacity.h"
#include "fenestra_file_observer.h"
#include "fenestra_machine.h"
#include "fenestra_native_call.h"
#include "fenestra_native_editor.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_platform.h"
#include "fenestra_scene.h"
#include "fenestra_schedule.h"
#include "fenestra_ui_document.h"
#include "fenestra_worker_wait.h"

/* Minimal allocator & platform IO callbacks */
static int g_alloc_fail = 0;
static int g_alloc_misalign = 0;
static void *t10_alloc(void *c, uint32_t n) {
    (void)c;
    if (g_alloc_fail) return NULL;
    if (g_alloc_misalign) return (uint8_t *)calloc(1u, n + 8u) + 1u;
    return calloc(1u, n ? n : 1u);
}
static void t10_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    if ((uintptr_t)p & 7u) { free((uint8_t *)p - 1u); return; }
    free(p);
}

static uint64_t g_scalar_val = 0x1122334455667788ULL;
static int g_scalar_rc = FX_OK, g_cache_rc = FX_OK, g_cache_fail_at = 0, g_cache_calls = 0;
static int g_res_rc = FX_OK, g_res_cookie_on_fail = 0, g_res_detach_rc = FX_OK;
static int g_call_rc = FX_OK, g_frame_rc = FX_OK, g_read_rc = FX_OK, g_write_rc = FX_OK;
static uint8_t g_table_mem[256];

static FxResult io_scalar(void *c, uint64_t addr, uint32_t bytes, uint64_t *val, uint32_t write) {
    (void)c; (void)addr; (void)bytes;
    if (g_scalar_rc != FX_OK) return (FxResult)g_scalar_rc;
    if (write) g_scalar_val = *val;
    else *val = g_scalar_val;
    return FX_OK;
}
static FxResult io_cache(void *c, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)c; (void)addr; (void)bytes; (void)op;
    ++g_cache_calls;
    if (g_cache_fail_at && g_cache_calls >= g_cache_fail_at) return FX_IO;
    return (FxResult)g_cache_rc;
}
static FxResult io_read(void *c, uint64_t addr, void *dst, uint32_t n) {
    (void)c;
    if (g_read_rc != FX_OK) return (FxResult)g_read_rc;
    memcpy(dst, (const void *)(uintptr_t)addr, n);
    return FX_OK;
}
static FxResult io_write(void *c, uint64_t addr, const void *src, uint32_t n) {
    (void)c;
    if (g_write_rc != FX_OK) return (FxResult)g_write_rc;
    memcpy((void *)(uintptr_t)addr, src, n);
    return FX_OK;
}
static FxResult io_call(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *res) {
    (void)c;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        if (g_alloc_fail) { *res = 0u; return FX_BUDGET; }
        void *p = calloc(1u, args[0] ? (size_t)args[0] : 1u);
        *res = (uintptr_t)p;
        return p ? FX_OK : FX_BUDGET;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        free((void *)(uintptr_t)args[0]);
        *res = 0u;
        return FX_OK;
    }
    if (g_call_rc != FX_OK) return (FxResult)g_call_rc;
    *res = args[0] + 100u;
    return FX_OK;
}
static FxResult io_call_frame(void *c, const FxNamedBinding *b, FxNativeCallFrame *f) {
    (void)c; (void)b;
    if (g_frame_rc != FX_OK) return (FxResult)g_frame_rc;
    f->result[0] = f->integer[0] + 1u; f->result[1] = 2u;
    return FX_OK;
}
static FxResult io_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                            uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH) {
        if (g_res_rc != FX_OK) {
            if (g_res_cookie_on_fail) *cookie = 777u;
            return (FxResult)g_res_rc;
        }
        *cookie = 42u; return FX_OK;
    }
    if (op == FX_RESOURCE_DETACH) {
        if (g_res_detach_rc != FX_OK) return (FxResult)g_res_detach_rc;
        *cookie = 0u; return FX_OK;
    }
    if (op == FX_RESOURCE_PANIC) return FX_OK;
    a->value[0] = 0xCAFEu;
    return FX_OK;
}

static void *native_alloc_cb(uint32_t n, uint32_t align) { (void)align; return t10_alloc(NULL, n); }
static void native_free_cb(void *p) { t10_free(NULL, p); }

static int g_ww_create_rc = 7, g_ww_set_rc = 0, g_ww_clear_rc = 0, g_ww_wait_rc = -50, g_ww_irq = 0;
static int32_t ww_create(const uint32_t *cfg) { (void)cfg; return g_ww_create_rc; }
static int32_t ww_set(int32_t id, uint32_t bits) { (void)id; (void)bits; return g_ww_set_rc; }
static int32_t ww_set_irq(int32_t id, uint32_t bits) { (void)id; (void)bits; return g_ww_set_rc; }
static int32_t ww_clear(int32_t id, uint32_t mask) { (void)id; (void)mask; return g_ww_clear_rc; }
static int32_t ww_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t tmo) {
    (void)id; (void)pat; (void)mode; (void)tmo;
    if (out) *out = 1u;
    return g_ww_wait_rc;
}
static int32_t ww_is_irq(void) { return g_ww_irq; }

/* ======================== 1. scene.c ======================== */
extern void fx_platform_destroy(FxPlatformOwner *);
static void test_scene_closure(void) {
    FxSceneCommand c0[16], c1[16];
    uint8_t d0[512], d1[512];
    FxSceneStore st = {0};
    fx_scene_init(&st, c0, c1);
    st.scene[0].data = d0; st.scene[0].data_capacity = sizeof(d0);
    st.scene[1].data = d1; st.scene[1].data_capacity = sizeof(d1);
    assert(fx_scene_candidate(&st) == NULL);

    /* Validate every command kind & every error branch */
    FxScene sc = {.width = 640u, .height = 480u, .capacity = 16u, .count = 1u, .commands = c0, .data = d0, .data_bytes = 256u, .data_capacity = sizeof(d0)};
    assert(fx_scene_validate(NULL) == FX_BOUNDS);
    sc.width = 0u; assert(fx_scene_validate(&sc) == FX_BOUNDS); sc.width = 640u;
    sc.width = FX_SCENE_EXTENT + 1u; assert(fx_scene_validate(&sc) == FX_BOUNDS); sc.width = 640u;
    sc.count = 0u; assert(fx_scene_validate(&sc) == FX_BOUNDS); sc.count = 1u;
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_RECT}; assert(fx_scene_validate(&sc) == FX_INTEGRITY);
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .rgb = 0x1000000u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .x = 1u}; assert(fx_scene_validate(&sc) == FX_INTEGRITY);
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .scale = 2u}; assert(fx_scene_validate(&sc) == FX_INTEGRITY);
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .scale = FX_SCENE_CLEAR_TRANSPARENT, .rgb = 1u}; assert(fx_scene_validate(&sc) == FX_INTEGRITY);
    c0[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .scale = FX_SCENE_CLEAR_TRANSPARENT, .rgb = 0u}; assert(fx_scene_validate(&sc) == FX_OK);

    sc.count = 2u;
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_CLEAR}; assert(fx_scene_validate(&sc) == FX_INTEGRITY); /* i != 0 */
    c0[1] = (FxSceneCommand){.kind = 99u}; assert(fx_scene_validate(&sc) == FX_ARGUMENT);
    /* GLYPH */
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 10u, .y = 10u, .glyph = 31u, .scale = 2u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 10u, .y = 10u, .glyph = 127u, .scale = 2u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 10u, .y = 10u, .glyph = 'A', .scale = 0u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 10u, .y = 10u, .glyph = 'A', .scale = 33u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 638u, .y = 10u, .glyph = 'A', .scale = 2u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_GLYPH, .x = 10u, .y = 10u, .glyph = 'A', .scale = 2u, .rgb = 0xFFFFFFu}; assert(fx_scene_validate(&sc) == FX_OK);
    /* RECT */
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_RECT, .x = 0u, .y = 0u, .glyph = 0u, .scale = 10u}; assert(fx_scene_validate(&sc) == FX_BOUNDS);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_RECT, .x = 0u, .y = 0u, .glyph = 10u, .scale = 10u}; assert(fx_scene_validate(&sc) == FX_OK);
    /* IMAGE */
    FxSceneImage img = {.width = 4u, .height = 4u, .stride = 16u, .format = FX_SCENE_RGBA8, .pixels = 32u, .reserved = 0u};
    memcpy(d0, &img, sizeof(img));
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_IMAGE, .x = 0u, .y = 0u, .glyph = 4u, .scale = 4u, .rgb = 0u};
    assert(fx_scene_validate(&sc) == FX_OK);
    c0[1].rgb = 1u; assert(fx_scene_validate(&sc) == FX_BOUNDS); c0[1].rgb = 0u;
    img.format = 9u; memcpy(d0, &img, sizeof(img)); assert(fx_scene_validate(&sc) == FX_ARGUMENT); img.format = FX_SCENE_RGBA8;
    img.reserved = 1u; memcpy(d0, &img, sizeof(img)); assert(fx_scene_validate(&sc) == FX_ARGUMENT); img.reserved = 0u;
    img.width = 0u; memcpy(d0, &img, sizeof(img)); assert(fx_scene_validate(&sc) == FX_BOUNDS); img.width = 4u;
    img.stride = 8u; memcpy(d0, &img, sizeof(img)); assert(fx_scene_validate(&sc) == FX_BOUNDS); img.stride = 16u;
    img.pixels = 240u; memcpy(d0, &img, sizeof(img)); assert(fx_scene_validate(&sc) == FX_BOUNDS); img.pixels = 32u;
    /* TEXT_UTF8: valid 1/2/3/4-byte + every invalid UTF-8 branch */
    const char *good_u8 = "Hi\xC3\xA9\xE4\xB8\xAD\xF0\x9F\x98\x80";
    FxSceneText td = {.text_offset = 32u, .text_bytes = (uint32_t)strlen(good_u8), .color_rgb = 0x123456u, .font_px = 24u};
    memcpy(d0, &td, sizeof(td)); memcpy(d0 + 32u, good_u8, td.text_bytes);
    c0[1] = (FxSceneCommand){.kind = FX_SCENE_TEXT_UTF8, .x = 0u, .y = 0u, .glyph = 100u, .scale = 30u, .rgb = 0u};
    assert(fx_scene_validate(&sc) == FX_OK);
    td.color_rgb = 0x1000000u; memcpy(d0, &td, sizeof(td)); assert(fx_scene_validate(&sc) == FX_BOUNDS); td.color_rgb = 0u;
    td.font_px = 0u; memcpy(d0, &td, sizeof(td)); assert(fx_scene_validate(&sc) == FX_BOUNDS); td.font_px = 24u;
    td.text_bytes = 0u; memcpy(d0, &td, sizeof(td)); assert(fx_scene_validate(&sc) == FX_BOUNDS);
    const uint8_t bad_u8s[][5] = {
        {1, 0x00, 0, 0, 0}, {1, 0x80, 0, 0, 0}, {1, 0xC2, 0, 0, 0}, {2, 0xC2, 0x20, 0, 0},
        {3, 0xE0, 0x80, 0x80, 0}, {3, 0xED, 0xA0, 0x80, 0}, {4, 0xF0, 0x80, 0x80, 0x80}, {4, 0xF4, 0x90, 0x80, 0x80},
    };
    for (uint32_t k = 0; k < 8u; ++k) {
        td.text_bytes = bad_u8s[k][0];
        memcpy(d0, &td, sizeof(td)); memcpy(d0 + 32u, bad_u8s[k] + 1u, td.text_bytes);
        assert(fx_scene_validate(&sc) == FX_INTEGRITY);
    }

    /* Stage & stage_images & commit */
    static uint8_t mod_mem[4096];
    FxNamedBinding sb = {.name = "sc.stub", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x1000u};
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = &sb, .count = 1u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, 1u) == FX_OK);
    FxModule mod = {.prepared = 1u, .abi = FX_ABI, .isa = FX_ISA_AARCH64, .bytes = sizeof(mod_mem), .segment_count = 1u};
    mod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = sizeof(mod_mem), .memory_bytes = sizeof(mod_mem), .flags = FX_READ | FX_WRITE};
    assert(fx_platform_bind_module(&own, &mod, mod_mem, sizeof(mod_mem)) == FX_OK);
    FxSceneCommand sub_cmds[2] = {
        {.kind = FX_SCENE_CLEAR, .rgb = 0u},
        {.kind = FX_SCENE_RECT, .x = 1u, .y = 1u, .glyph = 10u, .scale = 10u, .rgb = 0xFFu},
    };
    memcpy(mod_mem, sub_cmds, sizeof(sub_cmds));
    memcpy(mod_mem + 256u, d0, 64u);
    FxSceneSubmission sub = {.abi = FX_SCENE_ABI, .bytes = sizeof(sub), .page = 1u, .width = 100u, .height = 100u, .count = 2u, .commands = (uintptr_t)mod_mem};
    assert(fx_scene_stage(&st, &own, NULL) == FX_ARGUMENT);
    sub.bytes = 1u; assert(fx_scene_stage(&st, &own, &sub) == FX_ARGUMENT); sub.bytes = sizeof(sub);
    sub.abi = 0u; assert(fx_scene_stage(&st, &own, &sub) == FX_ARGUMENT); sub.abi = FX_SCENE_ABI;
    sub.width = 0u; assert(fx_scene_stage(&st, &own, &sub) == FX_BOUNDS); sub.width = 100u;
    sub.commands = 0x100u; assert(fx_scene_stage(&st, &own, &sub) == FX_BOUNDS); sub.commands = (uintptr_t)mod_mem;
    assert(fx_scene_stage(&st, &own, &sub) == FX_OK && fx_scene_candidate(&st) != NULL);
    fx_scene_commit(&st); assert(st.frames == 1u && fx_scene_candidate(&st) == NULL);
    FxSceneImageSubmission isub = {.base = sub, .data = (uintptr_t)(mod_mem + 256u), .data_bytes = 64u, .reserved = 0u};
    isub.base.bytes = sizeof(isub);
    assert(fx_scene_stage_images(&st, &own, &isub) == FX_OK);
    isub.reserved = 1u; assert(fx_scene_stage_images(&st, &own, &isub) == FX_ARGUMENT); isub.reserved = 0u;
    isub.data_bytes = 0u; assert(fx_scene_stage_images(&st, &own, &isub) == FX_BOUNDS);
    assert(fx_platform_stop(&own, 0u) == FX_OK);
    fx_platform_destroy(&own);
}

/* ======================== 2. machine.c ======================== */
static void test_machine_closure(void) {
    FxPlatform plat = {.io = {.scalar = io_scalar, .cache = io_cache}};
    FxPlatformOwner own = {.platform = &plat};
    uint64_t ck = 0u; FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_machine_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK && ck == 1u);
    assert(fx_machine_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, NULL, &a) == FX_ARGUMENT);
    /* QUERY ok & cache error & bad args */
    q.arg[2] = FX_MACHINE_QUERY;
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[3] = 1u; assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT); q.arg[3] = 0u;
    g_cache_rc = FX_IO; assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_IO); g_cache_rc = FX_OK;
    /* READ / WRITE across 1, 2, 4, 8 bytes + bad width/align/overflow/missing scalar */
    FxMachineRequest mr = {.address = 0x1000ULL, .value = 0xDEADBEEFULL, .bytes = 4u, .reserved = 0u};
    q.bytes = sizeof(mr); memcpy(q.data, &mr, sizeof(mr));
    q.arg[2] = FX_MACHINE_WRITE;
    uint32_t widths[4] = {1u, 2u, 4u, 8u};
    for (uint32_t i = 0; i < 4u; ++i) {
        mr.bytes = widths[i]; memcpy(q.data, &mr, sizeof(mr));
        assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
        q.arg[2] = FX_MACHINE_READ;
        assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
        q.arg[2] = FX_MACHINE_WRITE;
    }
    mr.bytes = 3u; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    mr.bytes = 4u; mr.address = 0x1001ULL; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    mr.address = 0x1000ULL; mr.reserved = 1u; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    mr.reserved = 0u; plat.io.scalar = NULL; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_CAPABILITY);
    plat.io.scalar = io_scalar;
    /* BARRIER + multi-chunk cache ops + mid-loop error */
    q.arg[2] = 99u; assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT);
    q.arg[2] = FX_MACHINE_BARRIER;
    mr = (FxMachineRequest){.address = 1u}; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT);
    mr = (FxMachineRequest){0}; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_MACHINE_CLEAN;
    mr = (FxMachineRequest){.address = 0x1000ULL, .bytes = 0u}; memcpy(q.data, &mr, sizeof(mr)); assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    mr.bytes = FX_MACHINE_CHUNK_BYTES + 4096u; memcpy(q.data, &mr, sizeof(mr));
    g_cache_calls = 0; g_cache_fail_at = 0;
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK && g_cache_calls == 2);
    g_cache_calls = 0; g_cache_fail_at = 2;
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_IO);
    g_cache_fail_at = 0; plat.io.cache = NULL;
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_CAPABILITY);
    assert(fx_machine_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_machine_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, &q, &a) == FX_STALE);
}

/* ======================== 3. capacity.c + worker_wait.c ======================== */
static void test_capacity_and_worker_wait_closure(void) {
    FxIndexMemory mem = {NULL, t10_alloc, t10_free};
    FxCapacityRegistry reg = {0};
    assert(fx_capacity_init(NULL, mem, (FxAllocationObserver){0}) == FX_ARGUMENT);
    assert(fx_capacity_init(&reg, (FxIndexMemory){0}, (FxAllocationObserver){0}) == FX_ARGUMENT);
    assert(fx_capacity_init(&reg, mem, (FxAllocationObserver){0}) == FX_OK);
    assert(fx_capacity_init(&reg, mem, (FxAllocationObserver){0}) == FX_BUSY);

    FxCapacityDomain d1 = {0}, d2 = {0}, d3 = {0};
    assert(fx_capacity_register(&reg, &d1, "", 10u, 5u) == FX_ARGUMENT);
    assert(fx_capacity_register(&reg, &d1, "BAD!", 10u, 5u) == FX_ARGUMENT);
    assert(fx_capacity_register(&reg, &d1, "rtos.events", 10u, 42u) == FX_OK);
    assert(fx_capacity_register(&reg, &d2, "rtos.events", 10u, 42u) == FX_BUSY);
    assert(fx_capacity_register(&reg, &d2, "camera.card.streams.a", 0u, 0u) == FX_OK);
    assert(fx_capacity_seed(&d1, 2u, 5u) == FX_ARGUMENT); /* retained > used */
    assert(fx_capacity_seed(&d1, 2u, 1u) == FX_OK);
    assert(fx_capacity_find(&reg, "rtos.events") == NULL); /* not published */
    fx_capacity_publish(&reg);
    assert(fx_capacity_register(&reg, &d3, "late", 1u, 0u) == FX_ARGUMENT); /* already ready */
    assert(fx_capacity_seed(&d1, 0u, 0u) == FX_ARGUMENT); /* already ready */
    assert(fx_capacity_find(&reg, "rtos.events") == &d1);
    assert(fx_capacity_find_card_domain(&reg) == &d2);
    FxFileObserver fobs = fx_capacity_file_observer(&reg);
    FxCapacityClaim c_err = fobs.opened(fobs.context, -5); assert(c_err.domain == NULL);
    FxCapacityClaim c_ok = fobs.opened(fobs.context, 3); assert(c_ok.domain == &d2);
    fobs.closed(&c_ok, 99u); /* error retains claim */
    assert(c_ok.retained == 1u);
    fobs.closed(&c_ok, 0u);  /* clean release */
    fx_capacity_failed(&d1, 42u); /* pressure++ */
    fx_capacity_failed(&d1, 7u);
    FxCapacityInfo ci = {0}; fx_capacity_info(&d1, &ci);
    assert(ci.pressure == 1u && ci.failed == 2u);

    /* worker_wait.c */
    FxNamedBinding ww_b[6] = {
        {.name = "rtos.event.create", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_create},
        {.name = "rtos.event.set", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_set},
        {.name = "rtos.event.set-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_set_irq},
        {.name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_clear},
        {.name = "rtos.event.wait", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_wait},
        {.name = "rtos.context.is-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)ww_is_irq},
    };
    FxPlatform wplat = {.bindings = ww_b, .count = 6u};
    FxPlatformOwner own = {.platform = &wplat, .capacity = &reg};
    FxWorkerWait ww = {0};
    assert(fx_worker_wait_init(NULL, &wplat, 10u) == FX_ARGUMENT);
    assert(fx_worker_wait_init(&ww, NULL, 10u) == FX_CAPABILITY);
    assert(fx_worker_wait_init(&ww, &wplat, 10u) == FX_BUSY);
    assert(fx_worker_wait_profile(&ww, &wplat) == FX_OK);
    assert(fx_worker_wait_bind(&own, &ww) == FX_OK);
    assert(fx_worker_wait_bind(&own, &ww) == FX_BUSY);
    /* capacity resource WATCH + CANCEL + notify wake + ENUM + QUERY + alloc faults */
    uint64_t ck = 0u; FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_capacity_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_CAPACITY_ENUM; q.arg[3] = 0u;
    while (fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK) q.arg[3] = a.value[0];
    FxCapacityRequest cr = {.observed = 0u}; strcpy(cr.name, "camera.card.streams.a");
    q.arg[2] = FX_CAPACITY_QUERY; q.arg[3] = 0u; q.bytes = sizeof(cr); memcpy(q.data, &cr, sizeof(cr));
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    uint64_t ep = a.value[0];
    /* Watch alloc fail + misaligned fail + valid watch + immediate stale watch + cancel + release notify */
    q.arg[2] = FX_CAPACITY_WATCH; cr.observed = ep; memcpy(q.data, &cr, sizeof(cr));
    g_alloc_fail = 1; assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BUDGET); g_alloc_fail = 0;
    g_alloc_misalign = 1; assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BUDGET); g_alloc_misalign = 0;
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK && a.value[1] == 1u);
    FxCapacityClaim c2 = fx_capacity_acquire(&d2, 1u); fx_capacity_release(&c2, 0u); /* triggers notify() -> wakes ww! */
    cr.observed = ep; memcpy(q.data, &cr, sizeof(cr)); /* now stale -> wakes immediately */
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK && a.value[1] == 0u);
    q.arg[2] = FX_CAPACITY_CANCEL; cr.observed = 0u; memcpy(q.data, &cr, sizeof(cr));
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_capacity_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_capacity_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, &q, &a) == FX_OK);

    /* worker_wait step, signal (task + irq + error), continue, fx_schedule_resource */
    uint32_t expd = 0u;
    assert(fx_worker_wait_step(NULL, 1u, 10u, &expd) == FX_ARGUMENT);
    assert(fx_worker_wait_step(&ww, 1u, (uint32_t)INT32_MAX + 1u, &expd) == FX_ARGUMENT);
    uint64_t tk = fx_worker_wait_ticket(&ww);
    assert(fx_worker_wait_step(&ww, tk, 10u, &expd) == FX_OK && expd == 1u); /* creates event & times out */
    fx_worker_wait_signal(&ww); /* task set */
    g_ww_irq = 1; fx_worker_wait_signal(&ww); g_ww_irq = 0; /* irq set */
    uint64_t sck = 0u; FxServiceRequest sq = {0}; FxServiceReply sa = {0};
    assert(fx_schedule_resource(FX_RESOURCE_ATTACH, &own, &sck, &sq, &sa) == FX_OK);
    assert(fx_schedule_resource(FX_RESOURCE_PANIC, &own, &sck, &sq, &sa) == FX_OK);
    sq.arg[2] = FX_SCHEDULE_QUERY; assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &sck, &sq, &sa) == FX_OK);
    FxScheduleWait sw = {.observed = fx_worker_wait_ticket(&ww), .timeout_ticks = 25u};
    sq.arg[2] = FX_SCHEDULE_WAIT; sq.bytes = sizeof(sw); memcpy(sq.data, &sw, sizeof(sw));
    assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &sck, &sq, &sa) == FX_OK);
    assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &sck, &sq, &sa) == FX_BUSY);
    FxServiceOwner srv = {0};
    assert(fx_worker_wait_continue(&ww, 10u, &sa, &srv) == FX_EMPTY); /* 15 remaining */
    assert(fx_worker_wait_continue(&ww, 20u, &sa, &srv) == FX_OK && sa.value[2] == 1u); /* timed out */
    /* Error sticky paths */
    g_ww_wait_rc = -12; tk = fx_worker_wait_ticket(&ww);
    assert(fx_worker_wait_step(&ww, tk, 10u, &expd) == FX_IO);
    assert(fx_worker_wait_step(&ww, tk, 10u, &expd) == FX_IO); /* sticky */
    g_ww_wait_rc = -50;
    assert(fx_schedule_resource(FX_RESOURCE_DETACH, &own, &sck, &sq, &sa) == FX_OK);
    /* Destroy capacity registry after clearing seeded used */
    assert(fx_capacity_destroy(&reg) == FX_BUSY);
    atomic_store(&d1.used, 0u);
    assert(fx_capacity_destroy(&reg) == FX_OK);
}

/* ======================== 4. platform_bindings + platform_ui_snapshot + platform_ui_events + ui_document + ui_dispatch + native_editor ======================== */
static int g_flush_mode = 0;
static FxResult disp_flush(FxPlatformOwner *o) { (void)o; return g_flush_mode == 1 ? FX_BUSY : (g_flush_mode == 2 ? FX_EMPTY : FX_OK); }

static void test_platform_ui_doc_dispatch_editor_closure(void) {
    static FxNamedBinding pbinds[8];
    pbinds[0] = (FxNamedBinding){.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)native_alloc_cb};
    pbinds[1] = (FxNamedBinding){.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)native_free_cb};
    pbinds[2] = (FxNamedBinding){.name = "fn.u64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .flags = FX_BIND_ESCAPE, .capabilities = 1u, .address = 0x1000u};
    pbinds[3] = (FxNamedBinding){.name = "fn.aapcs", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_AAPCS64, .version = 1u, .address = 0x1004u};
    pbinds[4] = (FxNamedBinding){.name = "tbl.rw", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE, .bytes = sizeof(g_table_mem), .address = (uintptr_t)g_table_mem};
    pbinds[5] = (FxNamedBinding){.name = "dev.one", .kind = FX_BIND_DEVICE, .abi = FX_CALL_BYTES, .version = 1u, .address = 0x3000u};
    pbinds[6] = (FxNamedBinding){.name = "hk.one", .kind = FX_BIND_HOOK, .abi = FX_CALL_BYTES, .version = 2u, .capabilities = 4u, .address = 0x4000u};

    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI,
        .model = "ZR", .firmware = "C1.10",
        .bindings = pbinds, .count = 7u,
        .io = {
            .read = io_read, .write = io_write, .call = io_call,
            .call_frame = io_call_frame, .resource = io_resource,
        },
    };
    static uint8_t mod_buf[4096];
    static FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, 1u | FX_SDK_NATIVE) == FX_OK);
    FxModule mod = {.prepared = 1u, .abi = FX_ABI, .isa = FX_ISA_AARCH64, .bytes = sizeof(mod_buf), .segment_count = 1u};
    mod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = sizeof(mod_buf), .memory_bytes = sizeof(mod_buf), .flags = FX_READ | FX_WRITE};
    assert(fx_platform_bind_module(&own, &mod, mod_buf, sizeof(mod_buf)) == FX_OK);

    /* platform_bindings.c: info, capacity, enumerate, declare (func/table/errors), open/describe/copy/store/call/close */
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_INFO;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == sizeof(FxPlatformInfo));
    q.arg[0] = FX_BIND_CAPACITY;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    for (uint32_t i = 0; i <= 7u; ++i) {
        q.arg[0] = FX_BIND_ENUMERATE; q.arg[1] = i;
        FxResult er = fx_platform_dispatch(&own, &q, &a);
        assert(er == (i < 7u ? FX_OK : FX_EMPTY));
    }
    /* Declare valid function + valid table + invalid kinds */
    FxBindingInfo bi = {.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x2000u};
    strcpy(bi.name, "dyn.fn");
    q.arg[0] = FX_BIND_DECLARE; q.arg[1] = 0u; q.bytes = sizeof(bi); memcpy(q.data, &bi, sizeof(bi));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE); /* duplicate */
    bi.kind = FX_BIND_TABLE; bi.abi = FX_CALL_BYTES; bi.bytes = 16u; bi.flags = FX_BIND_READ; strcpy(bi.name, "dyn.tbl");
    memcpy(q.data, &bi, sizeof(bi)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    bi.kind = FX_BIND_HOOK; strcpy(bi.name, "dyn.hk"); memcpy(q.data, &bi, sizeof(bi));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_CAPABILITY);
    bi.kind = FX_BIND_FUNCTION; bi.address = 0x2001u; strcpy(bi.name, "dyn.bad"); memcpy(q.data, &bi, sizeof(bi));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);

    /* Open, describe, call (u64_8 & aapcs64), table copy/store, device uncertain attach & close */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "fn.u64");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_u64 = a.value[0];
    assert(fx_platform_open_binding(&own, tok_u64) == &pbinds[2]);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == tok_u64); /* existing */
    q.arg[0] = FX_BIND_DESCRIBE; q.arg[1] = tok_u64; q.bytes = 0u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == 24u); /* ESCAPE + NATIVE */
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_u64; q.bytes = 64u; memset(q.data, 0, 64u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 100u);
    /* AAPCS64 */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "fn.aapcs");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_aa = a.value[0];
    FxNativeCallFrame cf = {.abi = 1u, .bytes = sizeof(cf)};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_aa; q.bytes = sizeof(cf); memcpy(q.data, &cf, sizeof(cf));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 1u && a.value[1] == 2u);
    /* Table copy / store */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "tbl.rw"); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_tbl = a.value[0];
    q.arg[0] = FX_BIND_STORE; q.arg[1] = tok_tbl; q.arg[2] = 0u; q.arg[3] = 8u; q.bytes = 8u; memcpy(q.data, "ABCDEFGH", 8u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q.arg[0] = FX_BIND_COPY; q.bytes = 0u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == 8u && memcmp(a.data, "ABCDEFGH", 8u) == 0);
    q.arg[3] = 999u; assert(fx_platform_dispatch(&own, &q, &a) == FX_BOUNDS);
    /* Device attach clean fail vs uncertain cookie fail + normal attach/call/close */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "dev.one");
    g_res_rc = FX_IO; g_res_cookie_on_fail = 0;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_IO);
    g_res_cookie_on_fail = 1;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_IO); /* pinned uncertain attached==2 */
    uint64_t tok_unc = a.value[0];
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE); /* re-open sees attached==2 */
    q.arg[0] = FX_BIND_CLOSE; q.arg[1] = tok_unc; q.bytes = 0u;
    g_res_detach_rc = FX_BUSY; assert(fx_platform_dispatch(&own, &q, &a) == FX_BUSY);
    g_res_detach_rc = FX_OK; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    g_res_rc = FX_OK; g_res_cookie_on_fail = 0;
    memset(&q, 0, sizeof(q)); q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
    strcpy((char *)q.data, "dev.one"); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_dev = a.value[0];
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_dev; q.bytes = 0u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 0xCAFEu);
    q.arg[0] = FX_BIND_CLOSE; q.arg[1] = tok_dev; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* platform_ui_snapshot.c + platform_ui_events.c: create page + switch + choice + text + retire + events + queue resize + focus */
    FxUiControl ctl = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(ctl), .id = 10u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED | FX_UI_ROOT};
    strcpy(ctl.label, "RootPage");
    memset(&q, 0, sizeof(q)); q.operation = FX_S_UI; q.arg[0] = FX_UI_PUT; q.bytes = sizeof(ctl); memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl subp = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(subp), .id = 11u, .parent = 10u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(subp.label, "SubPage"); memcpy(q.data, &subp, sizeof(subp));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl ch = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(ch), .id = 12u, .parent = 11u, .kind = FX_UI_CHOICE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .option_count = 3u};
    strcpy(ch.label, "Choice1"); strcpy(ch.options[0], "A"); strcpy(ch.options[1], "B"); strcpy(ch.options[2], "C");
    memcpy(q.data, &ch, sizeof(ch)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl sw = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(sw), .id = 13u, .parent = 11u, .kind = FX_UI_SWITCH, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(sw.label, "Sw1"); memcpy(q.data, &sw, sizeof(sw)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl txt = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(txt), .id = 14u, .parent = 11u, .kind = FX_UI_EDIT, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(txt.label, "Txt1"); memcpy(q.data, &txt, sizeof(txt)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* Snapshots */
    uint32_t idx = 0u, slot = 0u, cnt = 0u, tot = 0u, rev = 0u, vers[FX_UI_CONTROLS], ord32[FX_UI_CONTROLS];
    uint8_t ord8[FX_UI_CONTROLS]; uint16_t ord16[FX_UI_CONTROLS]; int vis = 0;
    assert(fx_ui_page_index(&own, 10u, &idx) == FX_OK);
    assert(fx_ui_page_index(&own, 12u, &idx) == FX_CAPABILITY);
    assert(fx_ui_page_slot(&own, 10u, &slot) == FX_OK && slot == 0u);
    assert(fx_ui_page_slot(&own, 11u, &slot) == FX_OK && slot > 0u);
    assert(fx_ui_presence(&own, &cnt, &vis) == FX_OK && cnt >= 5u && vis == 1);
    FxUiControl snap[FX_UI_CONTROLS], pcopy = {0};
    assert(fx_ui_snapshot_range(&own, 0u, snap, 8u, &cnt, &tot, &rev, vers, ord32) == FX_OK && cnt == tot);
    assert(fx_ui_snapshot_range(&own, 99u, snap, 8u, &cnt, &tot, &rev, vers, ord32) == FX_BOUNDS);
    assert(fx_ui_snapshot(&own, snap, 8u, &cnt, &rev) == FX_OK);
    assert(fx_ui_snapshot_layout(&own, snap, 8u, &cnt, &rev, vers, ord8) == FX_OK);
    assert(fx_ui_snapshot_layout_u16(&own, snap, 8u, &cnt, &rev, vers, ord16) == FX_OK);
    assert(fx_ui_snapshot_layout(&own, snap, 1u, &cnt, &rev, vers, ord8) == FX_BOUNDS);
    assert(fx_ui_project_page(&own, 0u, 0u, &pcopy, snap, 8u, &cnt, &tot, &rev, vers, ord8) == FX_OK);
    assert(fx_ui_project_page(&own, 11u, 0u, &pcopy, snap, 8u, &cnt, &tot, &rev, vers, ord8) == FX_OK && cnt == 3u);
    assert(fx_ui_project_page(&own, 12u, 0u, &pcopy, snap, 8u, &cnt, &tot, &rev, vers, ord8) == FX_ARGUMENT); /* non-page */
    assert(fx_ui_project_page(&own, 999u, 0u, &pcopy, snap, 8u, &cnt, &tot, &rev, vers, ord8) == FX_EMPTY);
    FxUiControl sel_in[2] = {snap[0], {.id = 0u}};
    assert(fx_ui_snapshot_selected(&own, sel_in, 2u, snap, vers, &rev) == FX_OK);
    char lbuf[FX_UI_TEXT_V2], tbuf[FX_UI_TEXT_V2], obuf[FX_UI_TEXT_V2];
    assert(fx_ui_get_label_text(&own, 12u, lbuf, tbuf) == FX_OK);
    assert(fx_ui_get_option_text(&own, 12u, 1u, obuf) == FX_OK && strcmp(obuf, "B") == 0);
    assert(fx_ui_get_option_text(&own, 12u, 5u, obuf) == FX_BOUNDS);
    FxUiControlV2 v2out = {0};
    assert(fx_ui_get_control_v2(&own, 12u, &v2out) == FX_OK);
    memset(&q, 0, sizeof(q)); q.operation = FX_S_UI; q.arg[0] = FX_UI_GET; q.arg[1] = 12u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* Events, observed routing, focus, references, defer_cancel, queue grow & shrink */
    assert(fx_ui_reference(&own, 1) == FX_OK && fx_ui_reference(&own, 0) == FX_OK && fx_ui_reference(&own, 0) == FX_STALE);
    assert(fx_ui_page_reference(&own, 1) == FX_OK && fx_ui_page_reference(&own, 0) == FX_OK);
    uint64_t ftok = 0u, ftok2 = 0u; FxUiFocus foc = {0};
    assert(fx_ui_focus_open(&own, 12u, &ftok) == FX_OK);
    assert(fx_ui_focus_open(&own, 12u, &ftok2) == FX_OK && ftok2 == ftok); /* idempotent */
    assert(fx_ui_focus_open(&own, 13u, &ftok2) == FX_OK); /* emits BLUR + FOCUS */
    assert(fx_ui_focus_read(&own, &foc) == FX_OK && foc.control == 13u && foc.foreground == 1u);
    assert(fx_ui_focus_close(&own, ftok) == FX_STALE);
    assert(fx_ui_focus_close(&own, ftok2) == FX_OK);
    assert(fx_ui_observed_active(&own, &ch) == FX_OK);
    FxUiControl empty_obs = {.id = 0u, .parent = 11u};
    assert(fx_ui_observed_active(&own, &empty_obs) == FX_OK);
    assert(fx_ui_route(&own, 13u, FX_INPUT_CHANGE, 1u) == FX_OK);
    assert(fx_ui_route(&own, 13u, FX_INPUT_CHANGE, 2u) == FX_ARGUMENT); /* switch > 1 */
    assert(fx_ui_route_observed(&own, &ch, rev, FX_INPUT_CHANGE, 2u) == FX_OK);
    assert(fx_ui_route_observed(&own, &ch, 0u, FX_INPUT_CHANGE, 1u) == FX_STALE);
    assert(fx_ui_route_text_observed(&own, &txt, rev, "hello", 6u) == FX_OK);
    assert(fx_ui_route_text_observed(&own, &txt, rev, "a\0b", 4u) == FX_ARGUMENT); /* embedded NUL */
    assert(fx_ui_defer_cancel(&own, &ch, rev, 0u) == FX_OK);
    /* Queue resize grow -> shrink back to inline preserving text events */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_UI; q.arg[0] = FX_UI_QUEUE; q.arg[1] = 64u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q.arg[1] = 16u; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    /* Poll events (including FX_BOUNDS on text into small buffer) */
    FxUiTextEvent te = {0}; uint32_t eb = 0u; FxUiEvent se = {0};
    int saw_text_bounds = 0;
    for (uint32_t k = 0; k < 32u; ++k) {
        FxResult pr = fx_ui_poll_event(&own, &se);
        if (pr == FX_BOUNDS) {
            saw_text_bounds = 1;
            assert(fx_ui_poll_message(&own, &te, sizeof(te), &eb) == FX_OK && strcmp(te.text, "hello") == 0);
        } else if (pr == FX_EMPTY) break;
        else assert(pr == FX_OK);
    }
    assert(saw_text_bounds == 1);
    /* Retire subp & check fx_ui_retired_parent_slot */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_UI; q.arg[0] = FX_UI_REMOVE; q.arg[1] = 11u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_ui_retired_parent_slot(&own, 11u, &slot) == FX_OK && slot == 0u);
    assert(fx_ui_page_index(&own, 11u, &idx) == FX_STALE);
    assert(fx_ui_page_slot(&own, 11u, &slot) == FX_STALE);

    /* ui_document.c: QUERY, BEGIN, WRITE, COMMIT, INFO, READ, WRITE_BUFFER, READ_BUFFER, ABORT, CLEAR, slot growth, PANIC, DETACH */
    uint64_t dck = 0u; FxServiceRequest dq = {0}; FxServiceReply da = {0};
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    dq.arg[2] = FX_DOCUMENT_QUERY;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    /* Begin + Write + Commit + Info + Read + ReadBuffer */
    FxUiDocumentRequest dr = {.control = 100u, .bytes = 11u};
    dq.arg[2] = FX_DOCUMENT_BEGIN; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    uint64_t dtok = da.value[0];
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_BUSY);
    const char *doc_txt = "A\xC3\xA9\xE4\xB8\xAD\xF0\x9F\x98\x80!";
    dr.token = dtok; dr.offset = 0u; dr.bytes = 5u;
    dq.arg[2] = FX_DOCUMENT_WRITE; dq.bytes = sizeof(dr) + 5u; memcpy(dq.data, &dr, sizeof(dr)); memcpy(dq.data + sizeof(dr), doc_txt, 5u);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    /* WRITE_BUFFER for remaining 6 bytes (from bound module memory) */
    memcpy(mod_buf, doc_txt + 5u, 6u);
    FxUiDocumentBufferRequest dbr = {.control = 100u, .offset = 5u, .bytes = 6u, .token = dtok, .address = (uintptr_t)mod_buf};
    dq.arg[2] = FX_DOCUMENT_WRITE_BUFFER; dq.bytes = sizeof(dbr); memcpy(dq.data, &dbr, sizeof(dbr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    dr = (FxUiDocumentRequest){.control = 100u, .token = dtok};
    dq.arg[2] = FX_DOCUMENT_COMMIT; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    uint64_t dver = da.value[0];
    dr = (FxUiDocumentRequest){.control = 100u};
    dq.arg[2] = FX_DOCUMENT_INFO; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK && da.value[0] == dver && da.value[1] == 11u);
    dr = (FxUiDocumentRequest){.control = 100u, .token = dver, .offset = 0u, .bytes = 11u};
    dq.arg[2] = FX_DOCUMENT_READ; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK && da.bytes == 11u);
    dbr = (FxUiDocumentBufferRequest){.control = 100u, .offset = 0u, .bytes = 11u, .token = dver, .address = (uintptr_t)(mod_buf + 64u)};
    dq.arg[2] = FX_DOCUMENT_READ_BUFFER; dq.bytes = sizeof(dbr); memcpy(dq.data, &dbr, sizeof(dbr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK && memcmp(mod_buf + 64u, doc_txt, 11u) == 0);
    /* Invalid UTF-8 commit -> FX_INTEGRITY, then ABORT; plus slot growth > FX_UI_CONTROLS */
    FxUiDocument *pinned = NULL;
    assert(fx_ui_document_acquire(&own, 100u, &pinned) == FX_OK && fx_ui_document_bytes(pinned) == 11u);
    dr = (FxUiDocumentRequest){.control = 101u, .bytes = 2u};
    dq.arg[2] = FX_DOCUMENT_BEGIN; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    dtok = da.value[0];
    dr.token = dtok; dr.bytes = 2u; dq.arg[2] = FX_DOCUMENT_WRITE; dq.bytes = sizeof(dr) + 2u;
    memcpy(dq.data, &dr, sizeof(dr)); dq.data[sizeof(dr)] = 0xFFu; dq.data[sizeof(dr) + 1u] = 0xFEu;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    dr = (FxUiDocumentRequest){.control = 101u, .token = dtok}; dq.arg[2] = FX_DOCUMENT_COMMIT; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_INTEGRITY);
    dq.arg[2] = FX_DOCUMENT_ABORT; assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    /* Grow slots beyond FX_UI_CONTROLS (16 -> 32) */
    for (uint32_t cid = 200u; cid < 200u + FX_UI_CONTROLS + 2u; ++cid) {
        dr = (FxUiDocumentRequest){.control = cid, .bytes = 1u};
        dq.arg[2] = FX_DOCUMENT_BEGIN; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
        assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &dck, &dq, &da) == FX_OK);
    }
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &dck, &dq, &da) == FX_OK); /* cleans all staging */
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 2u, &dck, &dq, &da) == FX_OK);
    dr = (FxUiDocumentRequest){.control = 100u}; dq.arg[2] = FX_DOCUMENT_CLEAR; dq.bytes = sizeof(dr); memcpy(dq.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 2u, &dck, &dq, &da) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 2u, &dck, &dq, &da) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 3u, &dck, &dq, &da) == FX_STATE); /* revoked */
    fx_ui_document_release(pinned);

    /* ui_dispatch.c */
    static FxNativeUiDispatch disp;
    static FxTextRegions tregs;
    memset(&disp, 0, sizeof(disp)); memset(&tregs, 0, sizeof(tregs));
    disp.text_regions = &tregs;
    assert(fx_ui_dispatch_register(NULL, &own) == FX_ARGUMENT);
    assert(fx_ui_dispatch_register(&disp, &own) == FX_OK);
    assert(fx_ui_dispatch_register(&disp, &own) == FX_OK); /* idempotent */
    static FxNativeUiDispatch disp2; memset(&disp2, 0, sizeof(disp2));
    assert(fx_ui_dispatch_register(&disp2, &own) == FX_STALE);
    assert(fx_ui_dispatch_span_links(0u, 1u) == 0u);
    assert(fx_ui_dispatch_span_links(0x70FFu, 2u) == 2u); /* crosses bucket */
    static FxNativeUi ui1; memset(&ui1, 0, sizeof(ui1));
    ui1.owner = &own; ui1.page_base = 0x7000u; ui1.picker_page = 0x7001u;
    assert(fx_ui_dispatch_bind_page(NULL, &ui1) == FX_ARGUMENT);
    assert(fx_ui_dispatch_bind_page(&disp, NULL) == FX_ARGUMENT);
    assert(fx_ui_dispatch_bind_page(&disp, &ui1) == FX_OK);
    assert(fx_ui_dispatch_bind_page(&disp, &ui1) == FX_OK); /* idempotent */
    FxUiPageSpan sp_extra = {0}; FxUiPageRoute rts[2] = {{0}, {0}};
    assert(fx_ui_dispatch_bind_span(&disp, &ui1, &sp_extra, rts, 2u, 0x7000u, 1u, 10u) == FX_INTEGRITY); /* overlap */
    assert(fx_ui_dispatch_bind_span(&disp, &ui1, &sp_extra, rts, 2u, 0x70FFu, 2u, 10u) == FX_OK); /* cross-bucket */
    uint32_t logi = 0u;
    assert(fx_ui_dispatch_resolve_page(&disp, 0x7100u, &logi) == &ui1 && logi == 11u);
    assert(fx_ui_dispatch_find_page(&disp, 0x7000u) == &ui1);
    assert(fx_ui_dispatch_find_page(&disp, 0x7200u) == NULL);
    fx_ui_dispatch_capture(&disp, 0x1234u);
    assert(fx_ui_dispatch_wait(&disp, 0x1234u, 1, 50u, 16u) == 16u);
    assert(fx_ui_dispatch_wait(&disp, 0x1234u, 1, 10u, 16u) == 10u);
    assert(fx_ui_dispatch_wait(&disp, 0x9999u, 1, 50u, 16u) == 50u);
    assert(fx_ui_dispatch_request(&disp, &own) == FX_OK);
    assert(fx_ui_dispatch_request(&disp, &own) == FX_OK); /* already queued */
    g_flush_mode = 1; assert(fx_ui_dispatch_poll(&disp, 0x1234u, 1, disp_flush) == FX_BUSY); /* requeues */
    g_flush_mode = 0; assert(fx_ui_dispatch_poll(&disp, 0x1234u, 1, disp_flush) == FX_OK);
    assert(fx_ui_dispatch_poll(&disp, 0x9999u, 1, disp_flush) == FX_EMPTY);

    /* native_editor.c */
    uint8_t style_hdr[204] = {0}; FxNativeRow style_row = {0}; uint8_t hit_rec[16] = {0};
    FxNativeEditorDescriptor sdesc = {
        .base = {.flags = UINT32_C(0x8000c010), .count = 1u, .header = (uintptr_t)style_hdr, .rows = (uintptr_t)&style_row},
        .hit_records = (uintptr_t)hit_rec, .hit_record_count = 1u,
    };
    FxNativePage style_pg = {.identity = (0x7050u << 16) | 2u, .descriptor = (uintptr_t)&sdesc};
    FxNativePage parent_pg = {.identity = (0x7000u << 16) | 2u};
    FxNativeEvent evs[2] = {{.event = 1u}, {.event = 99u}};
    FxNativeEditor ed = {0};
    FxNativeEditorSpec espec = {
        .style = &style_pg, .parent = &parent_pg, .events = evs,
        .callbacks = {1u, 2u, 3u, 4u, 5u},
        .page = 0x7060u, .title = 10u, .row = 20u, .help = 30u, .footer = 40u,
        .event_count = 2u, .terminal = 99u,
    };
    assert(fx_native_editor_build(NULL, &espec) == FX_ARGUMENT);
    espec.callbacks[3] = 0u; assert(fx_native_editor_build(&ed, &espec) == FX_ARGUMENT); espec.callbacks[3] = 4u;
    evs[0].event = 99u; assert(fx_native_editor_build(&ed, &espec) == FX_INTEGRITY); evs[0].event = 1u; /* early terminal */
    evs[1].event = 1u; assert(fx_native_editor_build(&ed, &espec) == FX_INTEGRITY); evs[1].event = 99u; /* missing terminal */
    sdesc.hit_record_count = 0u; assert(fx_native_editor_build(&ed, &espec) == FX_INTEGRITY); sdesc.hit_record_count = 1u;
    assert(fx_native_editor_build(&ed, &espec) == FX_OK);
    assert(fx_native_editor_build(&ed, &espec) == FX_BUSY);

    /* Clean up owner (exercises destroy_owner_documents with heap slots) */
    assert(fx_platform_stop(&own, 0u) == FX_OK);
    fx_platform_destroy(&own);
}

int main(void) {
    alarm(30);
    test_scene_closure();
    test_machine_closure();
    test_capacity_and_worker_wait_closure();
    test_platform_ui_doc_dispatch_editor_closure();
    puts("TEST10_PLATFORM_NATIVE_BRANCH_CLOSURE_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/scene.c',
            ROOT / 'src/machine.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/services.c',
            ROOT / 'src/module.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w4_t10_') as td_s:
            r = _build_and_run(Path(td_s), 't10_plat_br', srcs, c_src)
            self.assertIn('TEST10_PLATFORM_NATIVE_BRANCH_CLOSURE_OK', r.stdout)

    def test_11_core_o2_branch_closure_services_hooks_ext_obs(self) -> None:
        """Exhaustive behavioral contract & boundary-branch closure for services, module_index,
        observation, hooks + hook_vm, extensions (providers/streams/logs/timers), platform & platform_ui_store."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_accounting.h"
#include "fenestra_native_context.h"
#include "fenestra_extension_services.h"
#include "fenestra_extensions.h"
#include "fenestra_hooks.h"
#include "fenestra_memory.h"
#include "fenestra_module.h"
#include "fenestra_module_index.h"
#include "fenestra_observation.h"
#include "fenestra_platform.h"
#include "fenestra_ptp.h"
#include "fenestra_services.h"
#include "fenestra_sha256.h"
#include "fenestra_stream.h"

extern void fx_platform_destroy(FxPlatformOwner *);

/* Required native hooks/extensions symbols */
static FxHookRegistry g_hreg;
FxHookRegistry *fx_native_hooks(void) { return &g_hreg; }
static FxExtensionDomain *g_ext_dom = NULL;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_ext_dom; }
static int g_hook_page_rc = FX_OK, g_hook_page_retained = 0;
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *retained) {
    (void)o; (void)code; (void)cells;
    *retained = (uint32_t)g_hook_page_retained;
    return (FxResult)g_hook_page_rc;
}
static int g_mod_faults = 0;
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; ++g_mod_faults; }
static int g_has_patch_ddr = 0, g_patch_ddr_rc = FX_OK;
int fx_core_has_patch_ddr(void) { return g_has_patch_ddr; }
FxResult fx_core_patch_ddr(uintptr_t addr, uint32_t expected, uint32_t replacement) {
    (void)addr; (void)expected; (void)replacement;
    return (FxResult)g_patch_ddr_rc;
}

static int g_alloc_fail = 0, g_alloc_misalign = 0;
static void *t11_alloc(void *c, uint32_t n) {
    (void)c;
    if (g_alloc_fail) return NULL;
    if (g_alloc_misalign) return (uint8_t *)calloc(1u, n + 8u) + 1u;
    return calloc(1u, n ? n : 1u);
}
static void t11_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    if ((uintptr_t)p & 7u) { free((uint8_t *)p - 1u); return; }
    free(p);
}
static void *nat_alloc(uint32_t n, uint32_t align) { (void)align; return t11_alloc(NULL, n); }
static void nat_free(void *p) { t11_free(NULL, p); }

/* ======================== 1. services.c (index, load_order, discover, service dispatch/regions/patches/events/stop) ======================== */
static int g_bk_stop_rc = FX_OK, g_bk_call_rc = FX_OK, g_wake_cnt = 0;
static void svc_wake(void *c) { (void)c; ++g_wake_cnt; }
static FxResult bk_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)q; a->value[0] = 0x555u; return (FxResult)g_bk_call_rc;
}
static FxResult bk_stop(void *c, uint32_t panic) { (void)c; (void)panic; return (FxResult)g_bk_stop_rc; }

typedef struct {
    FxModuleDirectoryEntry entries[12];
    uint32_t count, cursor;
    int open_rc, next_rc, close_rc, read_rc;
    const char *loadord_txt;
    const uint8_t *wlm_data;
    uint32_t wlm_len;
} DirCtx;
static FxResult dir_open(void *c) { DirCtx *d = (DirCtx *)c; d->cursor = 0u; return (FxResult)d->open_rc; }
static FxResult dir_next(void *c, FxModuleDirectoryEntry *out) {
    DirCtx *d = (DirCtx *)c;
    if (d->next_rc != FX_OK) return (FxResult)d->next_rc;
    if (d->cursor >= d->count) return FX_EMPTY;
    *out = d->entries[d->cursor++];
    return FX_OK;
}
static FxResult dir_close(void *c) { return (FxResult)((DirCtx *)c)->close_rc; }
static FxResult dir_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *got) {
    DirCtx *d = (DirCtx *)c;
    if (d->read_rc != FX_OK) return (FxResult)d->read_rc;
    if (strcmp(name, "LOADORD.TXT") == 0 && d->loadord_txt) {
        uint32_t n = (uint32_t)strlen(d->loadord_txt);
        if (n > cap) n = cap;
        memcpy(dst, d->loadord_txt, n); *got = n; return FX_OK;
    }
    uint32_t n = d->wlm_len < cap ? d->wlm_len : cap;
    memcpy(dst, d->wlm_data, n); *got = n;
    return FX_OK;
}

static void put32le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64le(uint8_t *p, uint64_t v) { put32le(p, (uint32_t)v); put32le(p + 4, (uint32_t)(v >> 32)); }

static uint32_t build_min_wlm(uint8_t *buf, uint32_t cap, const uint8_t fw[32], uint64_t req_caps, uint32_t entry_abi) {
    uint32_t hdr = FX_MODULE_HEADER;
    uint32_t seg_off = hdr;
    uint32_t code_off = seg_off + 24u;
    uint32_t total = code_off + 16u;
    assert(total <= cap);
    memset(buf, 0, total);
    memcpy(buf, "FENESTRA", 8u);
    put32le(buf + 8, entry_abi == FX_MODULE_ENTRY_NATIVE ? 4u : 2u); /* version */
    put32le(buf + 12, hdr);            /* header_bytes */
    put32le(buf + 16, FX_ABI);         /* abi */
    put32le(buf + 20, FX_ISA_AARCH64); /* isa */
    memcpy(buf + 24, fw, 32u);         /* firmware[32] */
    put32le(buf + 88, total);          /* total_bytes */
    put32le(buf + 92, 4096u);          /* image_bytes */
    put32le(buf + 96, 0u);             /* entry_offset */
    put32le(buf + 100, 1u);            /* segment_count */
    put32le(buf + 104, 0u);            /* relocation_count */
    put64le(buf + 108, req_caps);      /* required_capabilities */
    put32le(buf + 116, entry_abi);     /* entry_abi */
    /* Segment 0 (24 bytes): image_offset, file_offset, file_bytes, memory_bytes, flags, alignment */
    put32le(buf + seg_off + 0, 0u);
    put32le(buf + seg_off + 4, code_off);
    put32le(buf + seg_off + 8, 16u);
    put32le(buf + seg_off + 12, 16u);
    put32le(buf + seg_off + 16, FX_READ | FX_EXECUTE);
    put32le(buf + seg_off + 20, 4u);
    put32le(buf + code_off, 0xd65f03c0u); /* ret */
    FxSha256 sh; fx_sha256_init(&sh);
    fx_sha256_update(&sh, buf + FX_MODULE_HEADER, total - FX_MODULE_HEADER);
    fx_sha256_final(&sh, buf + 56);    /* body_sha256 */
    return total;
}

static void test_services_closure(void) {
    /* fx_service_name exhaustive */
    assert(fx_service_name(NULL, 16u, 1) == 0);
    assert(fx_service_name("", 16u, 1) == 0);
    assert(fx_service_name("A", 16u, 1) == 0);
    assert(fx_service_name(".a", 16u, 1) == 0);
    assert(fx_service_name("a.", 16u, 1) == 0);
    assert(fx_service_name("a..b", 16u, 1) == 0);
    assert(fx_service_name("a.b", 16u, 0) == 0);
    char pad[16] = "a.b"; pad[5] = 'x';
    assert(fx_service_name(pad, 16u, 1) == 0); /* trailing non-zero */
    pad[5] = 0; assert(fx_service_name(pad, 16u, 1) == 1);

    /* FxModuleIndex: init, account, retain, reserve (grow + misalign + budget + OOM), add, find, shrink, destroy */
    FxIndexMemory mem = {NULL, t11_alloc, t11_free};
    FxModuleIndex idx = {0};
    assert(fx_module_index_init(NULL, mem, 64u, 4096u) == FX_ARGUMENT);
    assert(fx_module_index_init(&idx, mem, 16u, 4096u) == FX_ARGUMENT); /* stride < 32 */
    assert(fx_module_index_init(&idx, mem, 65u, 4096u) == FX_ARGUMENT); /* unaligned stride */
    assert(fx_module_index_init(&idx, mem, 64u, 65536u) == FX_OK);
    FxAccountState ast = {0}; FxAccountRow *arow = NULL;
    assert(fx_account_init(&ast, 1u, 1u, mem) == FX_OK);
    assert(fx_account_get(&ast, "idx", FX_ACCOUNT_MANAGED, 0u, &arow) == FX_OK);
    FxAllocationObserver aobs = fx_account_observer(arow);
    assert(fx_module_index_account(&idx, aobs) == FX_OK);
    assert(fx_module_index_account(&idx, aobs) == FX_OK); /* idempotent */
    assert(fx_module_index_account(&idx, (FxAllocationObserver){NULL, NULL}) == FX_STATE);
    uint32_t sl = 0u;
    assert(fx_module_index_find(&idx, "alpha", &sl) == FX_EMPTY);
    g_alloc_misalign = 1; assert(fx_module_index_add(&idx, "alpha", &sl) == FX_INTEGRITY); g_alloc_misalign = 0;
    g_alloc_fail = 1; assert(fx_module_index_add(&idx, "alpha", &sl) == FX_BUDGET); g_alloc_fail = 0;
    /* Add 20 items to force growth 16 -> 32, then shrink */
    for (uint32_t i = 0; i < 20u; ++i) {
        char nm[32]; snprintf(nm, sizeof(nm), "mod_%02u", i);
        assert(fx_module_index_add(&idx, nm, &sl) == FX_OK);
    }
    assert(fx_module_index_add(&idx, "mod_00", &sl) == FX_INTEGRITY); /* dup */
    assert(fx_module_index_find(&idx, "mod_19", &sl) == FX_OK && sl == 19u);
    fx_module_index_retain(&idx);
    idx.count = 2u; /* shrink 32 -> 16 */
    assert(fx_module_index_shrink(&idx) == FX_OK && idx.capacity == 16u);
    idx.count = 0u; assert(fx_module_index_shrink(&idx) == FX_OK && idx.capacity == 0u);
    fx_module_index_destroy(&idx);
    assert(fx_account_destroy(&ast) == FX_OK);

    /* fx_modules_apply_load_order: stack-rank path (n<=64) AND fallback insertion-sort path (n>64 without buckets) */
    FxDiscoveredModule arr[70];
    memset(arr, 0, sizeof(arr));
    for (uint32_t i = 0; i < 70u; ++i) snprintf(arr[i].id, sizeof(arr[i].id), "m%02u", 69u - i);
    FxModuleInventory inv = {.count = 6u, .entries = arr};
    const char *ord = "# comment\r\n  M65.WLM \n\n  m68  \n m65 \n invalid! \n";
    fx_modules_apply_load_order(&inv, (const uint8_t *)ord, (uint32_t)strlen(ord));
    assert(strcmp(arr[0].id, "m65") == 0 && strcmp(arr[1].id, "m68") == 0);
    inv.count = 70u; /* >64 with no index.buckets -> exercises loadord_rank insertion sort */
    fx_modules_apply_load_order(&inv, (const uint8_t *)ord, (uint32_t)strlen(ord));
    assert(strcmp(arr[0].id, "m65") == 0 && strcmp(arr[1].id, "m68") == 0);

    /* fx_modules_discover + preflight + enumerate_only + loadord + dup conflict + close/read errors */
    uint8_t fw[32]; memset(fw, 0x77, 32u);
    uint8_t wlm[256], scratch[512];
    uint32_t wlm_len = build_min_wlm(wlm, sizeof(wlm), fw, FX_SDK_QUERY, FX_MODULE_ENTRY_SERVICES);
    DirCtx dctx = {
        .open_rc = FX_OK, .next_rc = FX_OK, .close_rc = FX_OK, .read_rc = FX_OK,
        .loadord_txt = "beta.wlm\nalpha\n", .wlm_data = wlm, .wlm_len = wlm_len,
    };
    strcpy(dctx.entries[0].name, "._macos.wlm"); dctx.entries[0].bytes = wlm_len;
    strcpy(dctx.entries[1].name, "alpha.wlm"); dctx.entries[1].bytes = wlm_len;
    strcpy(dctx.entries[2].name, "beta.wlm"); dctx.entries[2].bytes = wlm_len;
    strcpy(dctx.entries[3].name, "gamma.wlm"); dctx.entries[3].bytes = wlm_len;
    strcpy(dctx.entries[4].name, "gamma.wlm.disabled"); dctx.entries[4].bytes = wlm_len; /* conflict disables gamma */
    strcpy(dctx.entries[5].name, "only.wlm.disabled"); dctx.entries[5].bytes = wlm_len;
    strcpy(dctx.entries[6].name, "BAD!.wlm"); dctx.entries[6].bytes = wlm_len;
    strcpy(dctx.entries[7].name, "LOADORD.TXT"); dctx.entries[7].bytes = strlen(dctx.loadord_txt);
    strcpy(dctx.entries[8].name, "readme.txt"); dctx.entries[8].bytes = 10u;
    dctx.count = 9u;
    FxModuleDirectory dio = {&dctx, dir_open, dir_next, dir_close, dir_read};
    FxModuleInventory disc = {0};
    assert(fx_modules_discover(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_OK);
    assert(disc.count == 2u && strcmp(disc.entries[0].id, "beta") == 0 && strcmp(disc.entries[1].id, "alpha") == 0);
    assert(fx_modules_discover(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_BUSY); /* non-empty out */
    fx_modules_destroy(&disc);
    assert(fx_modules_discover_preflight(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_OK && disc.count == 2u);
    fx_modules_destroy(&disc);
    assert(fx_modules_discover_accounted_ex(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem,
           (FxAllocationObserver){0}, (FxAllocationObserver){0}, FX_DISCOVER_ENUMERATE_ONLY) == FX_OK && disc.count == 2u);
    fx_modules_destroy(&disc);
    /* Small scratch triggers heap preflight+alloc path in inspect_directory_entry */
    FxModule mout = {0}; uint8_t mdig[32];
    assert(fx_module_directory_inspect(&dio, "alpha.wlm", wlm_len, fw, FX_SDK_CAPS, mem, scratch, 10u, &mout, mdig) == FX_OK);
    dctx.open_rc = FX_EMPTY; assert(fx_modules_discover(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_OK && disc.count == 0u);
    dctx.open_rc = FX_IO; assert(fx_modules_discover(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_IO);
    dctx.open_rc = FX_OK; dctx.close_rc = FX_CLOSE;
    assert(fx_modules_discover(&dio, fw, FX_SDK_CAPS, scratch, sizeof(scratch), &disc, mem) == FX_CLOSE);
    dctx.close_rc = FX_OK;

    /* fx_service_init, region, event, dispatch (all ops, replay, patches, stop, fault) */
    FxServiceOwner so = {0};
    fx_service_init(&so, 1u, 1u, FX_SDK_CAPS | FX_SDK_SUBSTITUTION | FX_SDK_ACCELERATOR, (FxServiceBackend){NULL, bk_call, bk_stop});
    so.wake_callback = svc_wake;
    uint8_t rmem1[128] = {0}, rmem2[64] = {0}; uint32_t rid1 = 0u, rid2 = 0u;
    assert(fx_service_region(&so, "bad", rmem1, 64u, FX_REGION_WRITE, &rid1) == FX_ARGUMENT); /* no READ */
    assert(fx_service_region(&so, "bad", rmem1, 64u, FX_REGION_READ | FX_REGION_PATCH, &rid1) == FX_ARGUMENT); /* PATCH no WRITE */
    assert(fx_service_region(&so, "r1", rmem1, sizeof(rmem1), FX_REGION_READ | FX_REGION_WRITE | FX_REGION_PATCH, &rid1) == FX_OK);
    assert(fx_service_region(&so, "ov", rmem1 + 16u, 16u, FX_REGION_READ, &rid2) == FX_ARGUMENT); /* overlap */
    assert(fx_service_region(&so, "r2", rmem2, sizeof(rmem2), FX_REGION_READ, &rid2) == FX_OK);

    /* Events: VIEW coalescing, STOP prepending on full queue */
    assert(fx_service_event(&so, FX_EVENT_VIEW, 1u) == FX_OK);
    assert(fx_service_event(&so, FX_EVENT_VIEW, 2u) == FX_OK); /* coalesced */
    for (uint32_t i = 0; i < FX_SERVICE_EVENTS - 1u; ++i) assert(fx_service_event(&so, FX_EVENT_TICK, i) == FX_OK);
    assert(fx_service_event(&so, FX_EVENT_TICK, 99u) == FX_BUSY); /* full */
    assert(fx_service_event(&so, FX_EVENT_STOP, 7u) == FX_OK);    /* displaces tail & prepends */
    assert(fx_service_event(&so, FX_EVENT_STOP, 8u) == FX_OK);    /* coalesces STOP */

    /* Dispatch all ops + sequence replay + mismatch */
    FxServiceRequest q = {0}; FxServiceReply a = {0}; uint32_t seq = 1u;
    assert(fx_service_dispatch(NULL, &q, &a) == FX_ARGUMENT);
    q.generation = 2u; q.sequence = 1u; assert(fx_service_dispatch(&so, &q, &a) == FX_STALE);
    q.generation = 1u; q.sequence = 0u; assert(fx_service_dispatch(&so, &q, &a) == FX_BOUNDS);
    q.sequence = 5u; assert(fx_service_dispatch(&so, &q, &a) == FX_STALE);
    q.sequence = seq++; q.operation = FX_S_QUERY; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    assert(fx_service_dispatch(&so, &q, &a) == FX_OK); /* idempotent replay */
    q.operation = FX_S_LOG; assert(fx_service_dispatch(&so, &q, &a) == FX_INTEGRITY); /* replay mismatch */
    q.sequence = seq++; q.operation = FX_S_LOG; q.bytes = 5u; memcpy(q.data, "hello", 5u);
    assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.bytes = 0u; q.operation = FX_S_EVENT;
    assert(fx_service_dispatch(&so, &q, &a) == FX_OK && a.value[0] == FX_EVENT_STOP && a.value[1] == 8u);
    q.sequence = seq++; q.operation = FX_S_REGION_INFO; q.arg[0] = 0u; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.arg[0] = 9u; assert(fx_service_dispatch(&so, &q, &a) == FX_EMPTY);
    /* Write + Read + Patch Prepare / Overlap / Abort / Commit / Restore */
    q.sequence = seq++; q.operation = FX_S_WRITE; q.arg[0] = rid1; q.arg[1] = 0u; q.arg[2] = 4u; q.bytes = 4u;
    memcpy(q.data, "AAAA", 4u); assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = FX_S_WRITE; q.arg[0] = rid2; /* read-only */
    assert(fx_service_dispatch(&so, &q, &a) == FX_CAPABILITY);
    q.sequence = seq++; q.operation = FX_S_READ; q.arg[0] = rid1; q.arg[1] = 0u; q.arg[2] = 4u; q.bytes = 0u;
    assert(fx_service_dispatch(&so, &q, &a) == FX_OK && memcmp(a.data, "AAAA", 4u) == 0);
    q.sequence = seq++; q.operation = FX_S_PATCH_PREPARE; q.arg[0] = rid1; q.arg[1] = 0u; q.arg[2] = 4u; q.bytes = 8u;
    memcpy(q.data, "AAAABBBB", 8u); assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    uint64_t rev = a.value[0];
    q.sequence = seq++; assert(fx_service_dispatch(&so, &q, &a) == FX_BUSY); /* overlapping patch */
    q.sequence = seq++; q.operation = FX_S_PATCH_ABORT; q.bytes = 0u; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = FX_S_PATCH_PREPARE; q.arg[0] = rid1; q.arg[1] = 0u; q.arg[2] = 4u; q.bytes = 8u;
    memcpy(q.data, "AAAABBBB", 8u); assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = FX_S_PATCH_COMMIT; q.arg[0] = rev + 9u; q.bytes = 0u;
    assert(fx_service_dispatch(&so, &q, &a) == FX_STALE);
    q.sequence = seq++; q.arg[0] = rev; assert(fx_service_dispatch(&so, &q, &a) == FX_OK && memcmp(rmem1, "BBBB", 4u) == 0);
    q.sequence = seq++; q.operation = FX_S_PATCH_ABORT; assert(fx_service_dispatch(&so, &q, &a) == FX_BUSY);
    q.sequence = seq++; q.operation = FX_S_PATCH_RESTORE; assert(fx_service_dispatch(&so, &q, &a) == FX_OK && memcmp(rmem1, "AAAA", 4u) == 0);
    /* Backend pass-through + unknown op + stop (BUSY -> OK) + fault_poll */
    q.sequence = seq++; q.operation = FX_S_FILE_READ; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = FX_S_SUBSTITUTION; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = FX_S_ACCELERATOR; assert(fx_service_dispatch(&so, &q, &a) == FX_OK);
    q.sequence = seq++; q.operation = 999u; assert(fx_service_dispatch(&so, &q, &a) == FX_CAPABILITY);
    g_bk_stop_rc = FX_BUSY; assert(fx_service_stop(&so) == FX_BUSY);
    g_bk_stop_rc = FX_OK; assert(fx_service_stop(&so) == FX_OK);
    assert(fx_service_stop(&so) == FX_OK); /* idempotent STOP_DONE */
    g_bk_stop_rc = FX_BUSY; fx_service_fault(&so);
    g_bk_stop_rc = FX_OK; fx_service_fault_poll(&so);
}

/* ======================== 2. observation.c ======================== */
static uint64_t g_oclock = 10000u;
static int g_oread_ok = 1, g_overify_rc = 3;
static uint64_t obs_clock(void *c) { (void)c; return g_oclock; }
static int obs_read(void *c, uint64_t addr, uint32_t n, uint8_t *dst, uint64_t *par) {
    (void)c; (void)addr; *par = 0x50000000ULL;
    if (!g_oread_ok) return 0;
    memset(dst, 0x42, n); return 1;
}
static int obs_verify(const uint8_t *const *p, uint32_t n) { (void)p; (void)n; return g_overify_rc; }

static void test_observation_closure(void) {
    static FxObservation obs;
    fx_observation_init(&obs);
    FxObservationSegment segs[2] = {{0x50001000ULL, 16u, 0u}, {0x50002000ULL, 32u, 0u}};
    FxObservationIO io = {
        .clock = obs_clock, .read = obs_read, .verify = obs_verify,
        .frequency = 1000u, .boot = 1u, .activation = 2u, .connection = 3u,
        .io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR,
        .segments = segs, .segment_count = 2u, .max_read_bytes = 256u,
    };
    uint8_t req[64] = {0}, out[512] = {0}; uint32_t n = sizeof(out);
    assert(fx_observation_request(&obs, &io, req, 2u, out, &n) == FX_PTP_ARGUMENT);
    fx_ptp_put32(req, FX_OBS_TRACE); n = sizeof(out); assert(fx_observation_request(&obs, &io, req, 4u, out, &n) == FX_PTP_UNSUPPORTED);
    fx_ptp_put32(req, FX_OBS_FRAME); n = sizeof(out); assert(fx_observation_request(&obs, &io, req, 4u, out, &n) == FX_PTP_UNSUPPORTED);
    fx_ptp_put32(req, FX_OBS_DESCRIBE); n = sizeof(out); assert(fx_observation_request(&obs, &io, req, 4u, out, &n) == FX_PTP_OK && n == 224u);
    /* ARM (period=100, duration=500, max=2, allow_disconnect=1), replay nonce, FIND, STATUS, step x2 -> COMPLETE, READ, RELEASE */
    uint8_t arm[44] = {0}; fx_ptp_put32(arm, FX_OBS_ARM);
    arm[4] = 0x11u; fx_ptp_put32(arm + 20, 1u); fx_ptp_put32(arm + 24, 100u); fx_ptp_put32(arm + 28, 500u); fx_ptp_put32(arm + 32, 2u); fx_ptp_put32(arm + 36, FX_OBS_ALLOW_DISCONNECT);
    n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    uint64_t cid = fx_ptp_get64(out + 16);
    n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK); /* idempotent same nonce */
    fx_ptp_put32(arm + 32, 3u); n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_ARGUMENT); /* mismatch */
    arm[4] = 0x22u; n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_BUSY); /* already active */
    arm[4] = 0x11u;
    uint8_t find_req[20] = {0}; fx_ptp_put32(find_req, FX_OBS_FIND); find_req[4] = 0x11u;
    n = sizeof(out); assert(fx_observation_request(&obs, &io, find_req, 20u, out, &n) == FX_PTP_OK);
    uint8_t tkt[36] = {0}; fx_ptp_put64(tkt + 4, cid); fx_ptp_put64(tkt + 12, io.boot); fx_ptp_put64(tkt + 20, io.activation);
    fx_ptp_put32(tkt, FX_OBS_STATUS); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    fx_ptp_put32(tkt, FX_OBS_RELEASE); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_BUSY);
    /* Step 1 (at t=10000), step before next (no-op), step 2 (at t=10100 -> COMPLETE) */
    fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_RUNNING && obs.records == 1u);
    g_oclock = 10050u; fx_observation_step(&obs, &io, 1); assert(obs.records == 1u);
    g_oclock = 10100u; fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_COMPLETE && obs.records == 2u);
    assert(fx_observation_quiesced(&obs) == 1);
    fx_ptp_put32(tkt, FX_OBS_READ); fx_ptp_put32(tkt + 28, 0u); fx_ptp_put32(tkt + 32, 64u);
    n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 36u, out, &n) == FX_PTP_OK && n == 64u);
    fx_ptp_put32(tkt, FX_OBS_RELEASE); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    /* Replay old nonce -> STALE; test STOP + CANCELLED + EXPIRED + DISCONNECTED + LOCAL_REVOKE */
    fx_ptp_put32(arm + 32, 2u); n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_STALE);
    arm[4] = 0x33u; fx_ptp_put32(arm + 36, 0u); n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    cid = fx_ptp_get64(out + 16); fx_ptp_put64(tkt + 4, cid);
    fx_ptp_put32(tkt, FX_OBS_STOP); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_CANCELLED);
    fx_ptp_put32(tkt, FX_OBS_RELEASE); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    /* EXPIRED */
    arm[4] = 0x44u; n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    g_oclock += 1000u; fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_EXPIRED);
    cid = fx_ptp_get64(out + 16); fx_ptp_put64(tkt + 4, cid);
    fx_ptp_put32(tkt, FX_OBS_RELEASE); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    /* DISCONNECTED + read error -> FAULT */
    arm[4] = 0x55u; n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    io.connection = 99u; fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_CANCELLED && obs.reason == FX_OBS_DISCONNECTED);
    cid = fx_ptp_get64(out + 16); fx_ptp_put64(tkt + 4, cid);
    fx_ptp_put32(tkt, FX_OBS_RELEASE); n = sizeof(out); assert(fx_observation_request(&obs, &io, tkt, 28u, out, &n) == FX_PTP_OK);
    arm[4] = 0x66u; g_oread_ok = 0; n = sizeof(out); assert(fx_observation_request(&obs, &io, arm, 44u, out, &n) == FX_PTP_OK);
    fx_observation_step(&obs, &io, 1); assert(obs.phase == FX_OBS_FAULT);
    g_oread_ok = 1;
}

/* ======================== 3. hooks.c + extensions_providers.c + extensions_streams.c ======================== */
static uint64_t orig_target_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)c; (void)d; (void)e; (void)f; (void)g; (void)h;
    return a + b + 10u;
}
static uintptr_t g_hook_table[4];
static FxResult ext_prov_cb(void *c, const FxProviderClient *cl, uint64_t op, const void *d, uint32_t n, FxServiceReply *a) {
    (void)c; (void)cl; (void)d; (void)n;
    if (op == 99u) { a->bytes = FX_SERVICE_BYTES + 1u; return FX_OK; }
    a->value[0] = op + 1u; a->bytes = 0u; return FX_OK;
}
static FxResult ctx_call_cb(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *res) {
    (void)c;
    if (b && strcmp(b->name, "rtos.memory.allocate") == 0) {
        *res = (uint64_t)(uintptr_t)t11_alloc(NULL, (uint32_t)args[0]);
        return FX_OK;
    }
    if (b && strcmp(b->name, "rtos.memory.release") == 0) {
        t11_free(NULL, (void *)(uintptr_t)args[0]);
        *res = 0u;
        return FX_OK;
    }
    if (args[0] == FX_CONTEXT_COUNTER) { *res = 50000u; return FX_OK; }
    if (args[0] == FX_CONTEXT_FREQUENCY) { *res = 1000000u; return FX_OK; }
    *res = 7u; return FX_OK;
}

static void test_hooks_and_extensions_closure(void) {
    memset(&g_hreg, 0, sizeof(g_hreg));
    g_hook_table[0] = (uintptr_t)orig_target_fn;
    FxNamedBinding binds[5] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nat_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nat_free},
        {.name = "hook.tbl", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE, .bytes = sizeof(g_hook_table), .address = (uintptr_t)g_hook_table},
        {.name = "core.context", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x5000u},
        {.name = "target.fn", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)orig_target_fn},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 5u, .io = {.call = ctx_call_cb}};
    static FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    static _Alignas(64) uint8_t mod_mem[4096];
    FxModule mod = {.prepared = 1u, .abi = FX_ABI, .isa = FX_ISA_AARCH64, .bytes = sizeof(mod_mem), .segment_count = 1u};
    mod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = sizeof(mod_mem), .memory_bytes = sizeof(mod_mem), .flags = FX_READ | FX_WRITE};
    assert(fx_platform_bind_module(&own, &mod, mod_mem, sizeof(mod_mem)) == FX_OK);
    /* Configure as FX_MODULE_APP before opening bindings/controls */
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, FX_MODULE_APP, 100u, 20u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* Open hook.tbl handle */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u}; strcpy((char *)q.data, "hook.tbl");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tbl_tok = a.value[0];

    /* hooks.c: attach -> QUERY / RESOURCES / CAPACITY / STATUS -> FAILURE_RETURN -> V1 up-convert upload -> COMMIT -> fx_hook_invoke (normal + short-circuit + fault + closed) -> DETACH */
    uint64_t hck = 0u; FxServiceRequest hq = {0}; FxServiceReply ha = {0};
    assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    uint32_t qops[4] = {FX_INTERCEPT_QUERY, FX_INTERCEPT_RESOURCES, FX_INTERCEPT_CAPACITY, FX_INTERCEPT_STATUS};
    for (uint32_t i = 0; i < 4u; ++i) {
        memset(&hq, 0, sizeof(hq)); hq.arg[2] = qops[i];
        assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    }
    uint64_t fail_ret = 0xBADu;
    hq.arg[2] = FX_INTERCEPT_FAILURE_RETURN; hq.bytes = 8u; memcpy(hq.data, &fail_ret, 8u);
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    /* V1 program upload & commit */
    FxHookProgramV1 v1 = {0};
    v1.abi = 1u; v1.bytes = sizeof(v1); v1.before_count = 1u; v1.after_count = 1u;
    v1.table = tbl_tok; v1.offset = 0u; v1.expected = (uintptr_t)orig_target_fn;
    v1.before[0] = (FxHookInstruction){.op = FX_VM_CONSTANT, .dst = 9u, .value = 5u};
    v1.after[0] = (FxHookInstruction){.op = FX_VM_ADD, .dst = 8u, .a = 8u, .b = 9u};
    hq = (FxServiceRequest){0}; hq.arg[2] = FX_INTERCEPT_BEGIN; hq.arg[3] = sizeof(v1);
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    const uint8_t *vp = (const uint8_t *)&v1;
    for (uint32_t off = 0u; off < sizeof(v1); ) {
        uint32_t chunk = (uint32_t)sizeof(v1) - off; if (chunk > 512u) chunk = 512u;
        hq = (FxServiceRequest){0}; hq.arg[2] = FX_INTERCEPT_APPEND; hq.arg[3] = off; hq.bytes = chunk;
        memcpy(hq.data, vp + off, chunk);
        assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
        off += chunk;
    }
    hq = (FxServiceRequest){0}; hq.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    FxHookCell *cell = (FxHookCell *)(uintptr_t)hck;
    assert(fx_hook_invoke(2u, 3u, 0, 0, 0, 0, 0, 0, cell) == 20u); /* 2+3+10 + 5 */
    assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &hck, &hq, &ha) == FX_OK);
    /* Closed gate still forwards to original */
    assert(fx_hook_invoke(2u, 3u, 0, 0, 0, 0, 0, 0, cell) == 15u);

    /* extensions_providers.c + extensions_streams.c (providers, streams, logs, timers) */
    FxIndexMemory mem = {NULL, t11_alloc, t11_free};
    g_ext_dom = fx_extensions_create(mem, 256u * 1024u);
    assert(g_ext_dom != NULL);
    /* Providers: publish, dup busy, lookup, enum, call (ok + bounds), remove, reuse slot */
    FxProviderDeclaration pd = {.name = "ext.p1", .version = 2u, .features = 3u, .call = ext_prov_cb};
    uint64_t ptok = 0u;
    assert(fx_provider_publish(NULL, &own, &pd, &ptok) == FX_ARGUMENT);
    assert(fx_provider_publish(g_ext_dom, &own, &pd, &ptok) == FX_OK);
    assert(fx_provider_publish(g_ext_dom, &own, &pd, &ptok) == FX_BUSY); /* duplicate */
    FxProviderLookup pl = {.minimum = 1u, .maximum = 3u, .features = 1u}; strcpy(pl.name, "ext.p1");
    FxProviderInfo pi = {0};
    assert(fx_provider_lookup(g_ext_dom, &pl, &pi) == FX_OK && pi.token == ptok);
    assert(fx_provider_call(g_ext_dom, &own, ptok, 10u, NULL, 0u, &ha) == FX_OK && ha.value[0] == 11u);
    assert(fx_provider_call(g_ext_dom, &own, ptok, 99u, NULL, 0u, &ha) == FX_BOUNDS);
    assert(fx_provider_remove(g_ext_dom, &own, ptok) == FX_OK);
    assert(fx_provider_call(g_ext_dom, &own, ptok, 10u, NULL, 0u, &ha) == FX_STALE);
    assert(fx_provider_publish(g_ext_dom, &own, &pd, &ptok) == FX_OK); /* reuses slot! */

    /* Extensions resource: providers, streams, logs, timers */
    FxNamedBinding b_prov = {.name = "core.providers"};
    FxNamedBinding b_strm = {.name = "core.streams"};
    FxNamedBinding b_logs = {.name = "core.logs"};
    FxNamedBinding b_time = {.name = "core.time"};
    uint64_t eck = 0u; FxServiceRequest eq = {0}; FxServiceReply ea = {0};
    assert(fx_extensions_resource(NULL, FX_RESOURCE_ATTACH, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_PROVIDER_QUERY; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_PROVIDER_ENUM; eq.arg[3] = 0u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_PROVIDER_LOOKUP; eq.bytes = sizeof(pl); memcpy(eq.data, &pl, sizeof(pl));
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);
    FxProviderRequest prq = {.token = ptok, .operation = 7u};
    eq.arg[2] = FX_PROVIDER_CALL; eq.bytes = sizeof(prq); memcpy(eq.data, &prq, sizeof(prq));
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK && ea.value[0] == 8u);
    eq.arg[2] = FX_PROVIDER_REMOVE; eq.bytes = 0u; eq.arg[3] = ptok;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);
    assert(fx_extensions_resource(NULL, FX_RESOURCE_DETACH, &b_prov, &own, 1u, &eck, &eq, &ea) == FX_OK);

    /* Streams: query, init FxStream in mod_mem, register, dup busy, lookup, remove, re-register (slot reuse) */
    uint32_t sbytes = 0u, sstride = 0u;
    assert(fx_stream_layout(4u, 64u, &sbytes, &sstride) == FX_OK && sbytes <= sizeof(mod_mem));
    assert(fx_stream_init(mod_mem, sbytes, 4u, 64u, 1u) == FX_OK);
    ((FxStream *)mod_mem)->clock_id = 1u; ((FxStream *)mod_mem)->clock_hz = 1000u;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_ATTACH, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_STREAM_QUERY;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);
    FxStreamRegistration sreg = {.address = (uintptr_t)mod_mem, .epoch = 1u, .bytes = sbytes};
    strcpy(sreg.name, "strm.one");
    eq.arg[2] = FX_STREAM_REGISTER; eq.bytes = sizeof(sreg); memcpy(eq.data, &sreg, sizeof(sreg));
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);
    FxStreamInfo sinfo; memcpy(&sinfo, ea.data, sizeof(sinfo));
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_BUSY); /* dup */
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_STREAM_LOOKUP; eq.arg[3] = sinfo.token;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_STREAM_REMOVE; eq.arg[3] = sinfo.token;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);
    assert(fx_extensions_stream(g_ext_dom, sinfo.token, &sinfo) == FX_STALE);
    assert(fx_extensions_resource(NULL, FX_RESOURCE_DETACH, &b_strm, &own, 2u, &eck, &eq, &ea) == FX_OK);

    /* Logs: configure, write (overflow ring), read (stale/ok/empty), query, reconfigure shrink */
    assert(fx_extensions_resource(NULL, FX_RESOURCE_ATTACH, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_LOG_CONFIGURE; eq.arg[3] = 2u;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_ARGUMENT);
    eq.arg[3] = 32u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    eq.arg[3] = 32u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK); /* same */
    for (uint32_t i = 0; i < 40u; ++i) {
        FxLogWrite lw = {.level = FX_LOG_INFO, .bytes = 3u}; memcpy(lw.text, "msg", 3u);
        eq = (FxServiceRequest){0}; eq.arg[2] = FX_LOG_WRITE; eq.bytes = sizeof(lw); memcpy(eq.data, &lw, sizeof(lw));
        assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    }
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_LOG_CONFIGURE; eq.arg[3] = 16u; /* shrink -> drops oldest */
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_LOG_QUERY;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_LOG_READ; eq.arg[3] = 1u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_STALE);
    eq.arg[3] = 0u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);
    eq.arg[3] = 999u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_EMPTY);
    assert(fx_extensions_resource(NULL, FX_RESOURCE_DETACH, &b_logs, &own, 3u, &eck, &eq, &ea) == FX_OK);

    /* Timers: query (with core.context), create, arm, pulse, poll, cancel, release, reuse */
    assert(fx_extensions_resource(NULL, FX_RESOURCE_ATTACH, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_TIME_QUERY;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK && ea.value[3] == 1000000u);
    eq.arg[2] = FX_TIME_CREATE; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    uint64_t ttok = ea.value[0];
    FxTimerRequest tr = {.token = ttok, .deadline_ms = 100u, .period_ms = 50u};
    eq.arg[2] = FX_TIME_ARM; eq.bytes = sizeof(tr); memcpy(eq.data, &tr, sizeof(tr));
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    fx_extensions_pulse(&own, 200u);
    eq = (FxServiceRequest){0}; eq.arg[2] = FX_TIME_POLL; eq.arg[3] = ttok;
    assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_TIME_CANCEL; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_TIME_RELEASE; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);
    eq.arg[2] = FX_TIME_CREATE; eq.arg[3] = 0u; assert(fx_extensions_resource(NULL, FX_RESOURCE_CALL, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK); /* reuses timer */
    assert(fx_extensions_resource(NULL, FX_RESOURCE_DETACH, &b_time, &own, 4u, &eck, &eq, &ea) == FX_OK);

    /* platform_ui_store.c: SET_OPTION (0..15), HIDE, REORDER, MOVE, STATUS, CONTROL_CAPACITY, QUERY, FOCUS, INPUT, POLL, LIFECYCLE */
    FxUiControl p1 = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(p1), .id = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED | FX_UI_ROOT};
    strcpy(p1.label, "P1");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(p1)}; memcpy(q.data, &p1, sizeof(p1));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl p2 = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(p2), .id = 2u, .parent = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(p2.label, "P2"); memcpy(q.data, &p2, sizeof(p2)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl c3 = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c3), .id = 3u, .parent = 1u, .kind = FX_UI_CHOICE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .option_count = 10u};
    strcpy(c3.label, "C3");
    for (uint32_t oi = 0; oi < FX_UI_OPTIONS; ++oi) snprintf(c3.options[oi], FX_UI_OPTION_TEXT, "O%u", oi);
    memcpy(q.data, &c3, sizeof(c3)); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiOptionRequest oreq = {.control = 3u, .index = 9u}; strcpy(oreq.text, "Opt9");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_SET_OPTION}, .bytes = sizeof(oreq)}; memcpy(q.data, &oreq, sizeof(oreq));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    oreq.index = 99u; memcpy(q.data, &oreq, sizeof(oreq)); assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_MOVE, 3u, 2u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_HIDE, 3u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_QUERY}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_STATUS}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_CONTROL_CAPACITY}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_FOCUS}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_POLL}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_EMPTY);
    uint32_t reorder_ids[2] = {2u, 3u};
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REORDER, 1u}, .bytes = sizeof(reorder_ids)}; memcpy(q.data, reorder_ids, sizeof(reorder_ids));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    /* Grow UI control store beyond inline 16 controls to hit ui_controls_grow & teardown */
    for (uint32_t ci = 10u; ci < 30u; ++ci) {
        FxUiControl cx = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(cx), .id = ci, .parent = 1u, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
        snprintf(cx.label, sizeof(cx.label), "A%u", ci);
        q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(cx)}; memcpy(q.data, &cx, sizeof(cx));
        assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    }
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 25u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 25u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_STALE);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 999u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_EMPTY);
    /* Lifecycle ops */
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_QUERY}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, FX_MODULE_SERVICE}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, 0u, 150u, 30u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_SCHEDULE, 100u, 20u}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_FINISH}}; assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    assert(fx_platform_stop(&own, 0u) == FX_OK);
    fx_platform_destroy(&own);
}

static void rehash_body(uint8_t *buf, uint32_t total) {
    FxSha256 sh; fx_sha256_init(&sh);
    fx_sha256_update(&sh, buf + FX_MODULE_HEADER, total - FX_MODULE_HEADER);
    fx_sha256_final(&sh, buf + 56);
}
static void test_module_closure(void) {
    uint8_t fw[32], other_fw[32], pkg[512], whole[32];
    memset(fw, 0x77, 32u); memset(other_fw, 0x88, 32u);
    uint32_t total = build_min_wlm(pkg, sizeof(pkg), fw, FX_SDK_QUERY, FX_MODULE_ENTRY_SERVICES);
    /* fx_module_is_foreign_target */
    assert(fx_module_is_foreign_target(NULL, total, fw) == 0);
    assert(fx_module_is_foreign_target(pkg, 16u, fw) == 0);
    assert(fx_module_is_foreign_target(pkg, total, fw) == 0);
    assert(fx_module_is_foreign_target(pkg, total, other_fw) == 1);
    pkg[0] = 'X'; assert(fx_module_is_foreign_target(pkg, total, other_fw) == 0); pkg[0] = 'F';
    put32le(pkg + 16, FX_ABI + 1u); assert(fx_module_is_foreign_target(pkg, total, other_fw) == 0); put32le(pkg + 16, FX_ABI);
    /* fx_module_preflight_header & preflight_metadata exhaustive branches */
    uint32_t eabi = 0u; int foreign = 0; FxModule m = {0};
    assert(fx_module_preflight_header(NULL, total, fw, FX_SDK_CAPS, &eabi, &foreign) == FX_ARGUMENT);
    assert(fx_module_preflight_header(pkg, FX_MODULE_HEADER, fw, FX_SDK_CAPS, &eabi, &foreign) == FX_BOUNDS);
    assert(fx_module_preflight_header(pkg, total, fw, FX_SDK_CAPS, &eabi, &foreign) == FX_OK && eabi == FX_MODULE_ENTRY_SERVICES);
    assert(fx_module_preflight_header(pkg, total, other_fw, FX_SDK_CAPS, &eabi, &foreign) == FX_CAPABILITY && foreign == 1);
    /* Portable identity checks: valid for SERVICES, rejected for NATIVE or FX_SDK_NATIVE */
    memcpy(pkg + 24, fx_module_portable_identity, 32u);
    assert(fx_module_preflight_header(pkg, total, other_fw, FX_SDK_CAPS, &eabi, &foreign) == FX_OK && foreign == 0);
    put64le(pkg + 108, UINT64_C(0x80000));
    assert(fx_module_preflight_header(pkg, total, other_fw, FX_SDK_CAPS | UINT64_C(0x80000), &eabi, &foreign) == FX_CAPABILITY);
    put64le(pkg + 108, FX_SDK_QUERY);
    put32le(pkg + 8, 4u); put32le(pkg + 116, FX_MODULE_ENTRY_NATIVE);
    assert(fx_module_preflight_header(pkg, total, other_fw, FX_SDK_CAPS, &eabi, &foreign) == FX_CAPABILITY);
    memcpy(pkg + 24, fw, 32u);
    /* Extended header (160B) with SCHEDULE + INIT_ARRAY + v3 stacks + errors */
    uint8_t ext[512]; memset(ext, 0, sizeof(ext));
    uint32_t ehdr = FX_MODULE_HEADER_EXT_INIT; /* 160 */
    uint32_t seg_off = ehdr, rel_off = seg_off + 2u * 24u, data_off = rel_off + 2u * 16u, etot = data_off + 64u;
    memcpy(ext, "FENESTRA", 8u); put32le(ext + 8, 4u); put32le(ext + 12, ehdr);
    put32le(ext + 16, FX_ABI); put32le(ext + 20, FX_ISA_AARCH64); memcpy(ext + 24, fw, 32u);
    put32le(ext + 88, etot); put32le(ext + 92, 8192u); put32le(ext + 96, 0u);
    put32le(ext + 100, 2u); put32le(ext + 104, 2u); put64le(ext + 108, FX_SDK_QUERY);
    put32le(ext + 116, FX_MODULE_ENTRY_NATIVE);
    put32le(ext + 136, FX_MODULE_HEADER_FLAG_SCHEDULE | FX_MODULE_HEADER_FLAG_INIT_ARRAY);
    put32le(ext + 144, 50u); put32le(ext + 148, 25u); /* period, budget */
    put32le(ext + 152, 4096u); put32le(ext + 156, 2u); /* init_array at 4096, count=2 (NULL and ~0ULL safe no-op!) */
    /* Seg 0: RX code at image 0, file data_off, 16B */
    put32le(ext + seg_off + 0, 0u); put32le(ext + seg_off + 4, data_off); put32le(ext + seg_off + 8, 16u);
    put32le(ext + seg_off + 12, 16u); put32le(ext + seg_off + 16, FX_READ | FX_EXECUTE); put32le(ext + seg_off + 20, 4u);
    /* Seg 1: RW data at image 4096, file data_off+16, 48B */
    put32le(ext + seg_off + 24 + 0, 4096u); put32le(ext + seg_off + 24 + 4, data_off + 16u); put32le(ext + seg_off + 24 + 8, 48u);
    put32le(ext + seg_off + 24 + 12, 48u); put32le(ext + seg_off + 24 + 16, FX_READ | FX_WRITE); put32le(ext + seg_off + 24 + 20, 8u);
    /* Reloc 0 at image 4112 -> 0, Reloc 1 at image 4120 -> 4096 */
    put32le(ext + rel_off + 0, 4112u); put32le(ext + rel_off + 4, 1u); put64le(ext + rel_off + 8, 0u);
    put32le(ext + rel_off + 16, 4120u); put32le(ext + rel_off + 20, 1u); put64le(ext + rel_off + 24, 4096u);
    /* init_array entries: 0 and UINT64_MAX (skipped safely by fx_module_run_init_array!) */
    put64le(ext + data_off + 16u, 0u); put64le(ext + data_off + 24u, UINT64_MAX);
    rehash_body(ext, etot);
    assert(fx_module_preflight_metadata(NULL, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_ARGUMENT);
    assert(fx_module_preflight_metadata(ext, 100u, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_BOUNDS);
    assert(fx_module_preflight_metadata(ext, 128u, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_BOUNDS);
    assert(fx_module_preflight_metadata(ext, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_OK && m.period_ms == 50u && m.budget_ms == 25u);
    /* Invalid ext fields: reserved!=0, unknown mandatory flag, period/budget OOB, init_array unaligned */
    put32le(ext + 140, 1u); assert(fx_module_preflight_metadata(ext, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_BOUNDS); put32le(ext + 140, 0u);
    put32le(ext + 136, 4u); assert(fx_module_preflight_metadata(ext, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_CAPABILITY);
    put32le(ext + 136, FX_MODULE_HEADER_FLAG_SCHEDULE); put32le(ext + 144, 1u);
    assert(fx_module_preflight_metadata(ext, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_BOUNDS); put32le(ext + 144, 50u);
    put32le(ext + 148, 1u); assert(fx_module_preflight_metadata(ext, ehdr, etot, fw, FX_SDK_CAPS, &m, &foreign) == FX_BOUNDS); put32le(ext + 148, 25u);
    put32le(ext + 136, FX_MODULE_HEADER_FLAG_SCHEDULE | FX_MODULE_HEADER_FLAG_INIT_ARRAY);
    /* Inspect + digest + prepare + load_inspected + run_init_array */
    assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_OK);
    assert(fx_module_inspect_digest(ext, etot, fw, FX_SDK_CAPS, 8192u, &m, whole) == FX_OK);
    static _Alignas(4096) uint8_t img[8192];
    FxModule prep = {0};
    assert(fx_module_load_inspected(ext, etot, &m, img + 1u, 4096u, &prep) == FX_ARGUMENT); /* unaligned */
    assert(fx_module_load_inspected(ext, etot, &m, img, sizeof(img), &prep) == FX_OK && prep.prepared == 1u);
    assert(fx_module_run_init_array(NULL, img) == FX_ARGUMENT);
    assert(fx_module_run_init_array(&prep, img) == FX_OK);
    /* Corrupt constructor pointer -> FX_BOUNDS */
    put64le(img + 4096u, (uint64_t)(uintptr_t)img + 4096u); /* non-executable seg */
    assert(fx_module_run_init_array(&prep, img) == FX_BOUNDS);
    put64le(img + 4096u, 1u); /* below base */
    assert(fx_module_run_init_array(&prep, img) == FX_BOUNDS);
    /* fx_module_prepare full pass + bad digest */
    assert(fx_module_prepare(ext, etot, whole, fw, FX_SDK_CAPS, img, sizeof(img), &prep) == FX_OK);
    whole[0] ^= 0xffu;
    assert(fx_module_prepare(ext, etot, whole, fw, FX_SDK_CAPS, img, sizeof(img), &prep) == FX_INTEGRITY);
    /* Bad body hash, bad reloc order, W^X seg, overlapping segs, NOR_DECL bad perms */
    ext[data_off] ^= 1u; assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_INTEGRITY); ext[data_off] ^= 1u;
    put32le(ext + rel_off + 16, 4112u); rehash_body(ext, etot);
    assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_BOUNDS); /* non-ascending reloc */
    put32le(ext + rel_off + 16, 4120u);
    put32le(ext + seg_off + 16, FX_READ | FX_WRITE | FX_EXECUTE); rehash_body(ext, etot);
    assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_BOUNDS); /* W^X */
    put32le(ext + seg_off + 16, FX_READ | FX_EXECUTE);
    put32le(ext + seg_off + 24 + 16, FX_READ | FX_WRITE | FX_SEG_NOR_DECL); rehash_body(ext, etot);
    assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_BOUNDS); /* NOR_DECL must be RO */
    put32le(ext + seg_off + 24 + 16, FX_READ | FX_WRITE);
    put32le(ext + seg_off + 24 + 0, 16u); rehash_body(ext, etot);
    assert(fx_module_inspect(ext, etot, fw, FX_SDK_CAPS, 8192u, &m) == FX_BOUNDS); /* same page diff perms */
}

int main(void) {
    alarm(30);
    test_services_closure();
    test_module_closure();
    test_observation_closure();
    test_hooks_and_extensions_closure();
    puts("TEST11_SERVICES_HOOKS_EXT_OBS_CLOSURE_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/services.c',
            ROOT / 'src/module.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/hooks.c',
            ROOT / 'src/hook_vm.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w4_t11_') as td_s:
            r = _build_and_run(Path(td_s), 't11_svc_br', srcs, c_src)
            self.assertIn('TEST11_SERVICES_HOOKS_EXT_OBS_CLOSURE_OK', r.stdout)

    def test_12_core_o2_branch_closure_nor_cpu_and_redirect(self) -> None:
        """Exhaustive behavioral contract & boundary-branch closure for native_nor_cpu,
        nor_redirect, nor_redirect_spans, nor_redirect_shadow, nor_redirect_file, nor_redirect_dma."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_core_runtime.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_nor_redirect_port.h"
#include "internal/nor_redirect_internal.h"
#include "fenestra_platform.h"
#include "fenestra_port_card_shim.h"
#include "fenestra_sha256.h"
#include "internal/nor_redirect_internal.h"

extern void fx_platform_destroy(FxPlatformOwner *);

/* Core state hooks required by native_nor_cpu.c and nor_redirect_file.c */
static FxNorCpuNativeState g_nor_cpu_state;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu_state; }
static FxNorRedirectRegistry g_nor_reg_global;
FxNorRedirectRegistry *fx_core_nor_registry(void) { return &g_nor_reg_global; }

/* Allocator with fault/misalignment injection + RCU-retained cleanup at test exit */
static int g_alloc_fail = 0, g_alloc_misalign = 0;
static void *g_t12_ptrs[512];
static void *t12_alloc(uint32_t n, uint32_t align) {
    (void)align;
    if (g_alloc_fail) return NULL;
    if (g_alloc_misalign) return (uint8_t *)calloc(1u, n + 16u) + 1u;
    size_t sz = n ? (((size_t)n + 4095u) & ~(size_t)4095u) : 4096u;
    void *p = aligned_alloc(4096u, sz);
    if (!p) return NULL;
    memset(p, 0, sz);
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (!g_t12_ptrs[i]) { g_t12_ptrs[i] = p; break; }
    }
    return p;
}
static void t12_free(void *p) {
    if (!p) return;
    if ((uintptr_t)p & 7u) { free((uint8_t *)p - 1u); return; }
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (g_t12_ptrs[i] == p) { g_t12_ptrs[i] = NULL; break; }
    }
    free(p);
}
static void t12_free_retained_rcu(void) {
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (g_t12_ptrs[i]) { free(g_t12_ptrs[i]); g_t12_ptrs[i] = NULL; }
    }
}

/* ======================== 1. native_nor_cpu.c exhaustive ======================== */
static int g_spin_try_rc = 0, g_spin_try_retries = 0, g_spin_unlock_rc = 0;
static int g_mtx_lock_rc = 0, g_mtx_try_rc = 0, g_mtx_unlock_rc = 0;
static int g_post_rc = 0, g_wait_rc = 0, g_clear_rc = 0, g_wait_run_cb = 1;
static uint32_t g_wait_mask = 0x8000u;
static int g_tr_rc = 0, g_attr_rc = 0, g_map_rc = 0, g_unmap_rc = 0, g_inv_cnt = 0;
static int32_t g_mtx_val = 1, g_evt_val = 2;
static void (*volatile g_cb_slot)(void) = NULL;
static uint64_t g_tr_pa = 0x41000000ULL;

static int32_t m_spin_try(void *l) {
    (void)l;
    if (g_spin_try_retries > 0) { --g_spin_try_retries; return -1009; }
    return g_spin_try_rc;
}
static int32_t m_spin_unlock(void *l) { (void)l; return g_spin_unlock_rc; }
static int32_t m_mtx_lock(int32_t m) { (void)m; return g_mtx_lock_rc; }
static int32_t m_mtx_try(int32_t m) { (void)m; return g_mtx_try_rc; }
static int32_t m_mtx_unlock(int32_t m) { (void)m; return g_mtx_unlock_rc; }
static int32_t m_post(int32_t e, uint32_t b) { (void)e; (void)b; return g_post_rc; }
static int32_t m_wait(int32_t e, uint32_t b, uint32_t m, uint32_t *out) {
    (void)e; (void)b; (void)m;
    if (g_wait_run_cb && g_cb_slot) g_cb_slot();
    if (out) *out = g_wait_mask;
    return g_wait_rc;
}
static int32_t m_clear(int32_t e, uint32_t b) { (void)e; (void)b; return g_clear_rc; }
static int32_t m_translate(void *ctx, uint64_t va, uint64_t *pa, int32_t a) {
    (void)ctx; (void)va; (void)a;
    if (g_tr_rc) return g_tr_rc;
    *pa = g_tr_pa; return 0;
}
static int32_t m_attributes(void *ctx, uint64_t va, uint32_t *at, int32_t a) {
    (void)ctx; (void)va; (void)a;
    if (g_attr_rc) return g_attr_rc;
    *at = 0x20000001u; return 0;
}
static int32_t m_map(void *ctx, uint64_t va, uint64_t len, uint64_t pa, uint32_t at, uint32_t fl, int32_t a) {
    (void)ctx; (void)va; (void)len; (void)pa; (void)at; (void)fl; (void)a;
    return g_map_rc;
}
static int32_t m_unmap(void *ctx, uint64_t va, uint64_t len, uint32_t fl, int32_t a) {
    (void)ctx; (void)va; (void)len; (void)fl; (void)a;
    return g_unmap_rc;
}
static void m_invalidate(void) { ++g_inv_cnt; }
static void dummy_cb(void) {}
static FxResult dummy_body(void *arg) { return (FxResult)(uintptr_t)arg; }

static void test_native_nor_cpu_closure(void) {
    memset(&g_nor_cpu_state, 0, sizeof(g_nor_cpu_state));
    FxNativeL3Pool *l3 = fx_native_mmu_l3_pool();
    assert(l3 != NULL);

    static _Alignas(4096) uint8_t fake_root[4096], fake_root2[4096], fake_pool[4096];
    FxNativeMmuContext mmu = {0};
    mmu.root = (uintptr_t)fake_root;
    mmu.pool = (uintptr_t)fake_pool;
    mmu.pages = 1u;
    mmu.private_roots = 1u;
    mmu.roots[0] = (uintptr_t)fake_root2;
    mmu.roots[1] = (uintptr_t)fake_root;
    mmu.roots[2] = (uintptr_t)fake_root;
    FxNorCpuRange prot[1] = {{0x60004000ULL, 0x60008000ULL}};
    FxNorCpuNativeProfile prof = {
        .mmu = &mmu,
        .translate = m_translate, .attributes = m_attributes, .map = m_map, .unmap = m_unmap,
        .invalidate = m_invalidate, .spin_try = m_spin_try, .spin_unlock = m_spin_unlock,
        .mutex = &g_mtx_val, .event = &g_evt_val, .callback = &g_cb_slot,
        .mutex_lock = m_mtx_lock, .mutex_try_lock = m_mtx_try, .mutex_unlock = m_mtx_unlock,
        .post = m_post, .clear = m_clear, .wait = m_wait,
        .ram_begin = 0x40000000ULL, .ram_end = 0x50000000ULL,
        .code_begin = 0x60000000ULL, .code_end = 0x60100000ULL,
        .protected_ranges = prot, .protected_count = 1u,
    };

    /* Lock enter/leave: retry -1009, failure, view sync */
    assert(fx_native_mmu_lock_enter(NULL, &mmu, NULL) == 0u);
    g_spin_try_retries = 2;
    FxNativeMmuContext view = mmu;
    uint64_t tok = fx_native_nor_mmu_enter(&prof, &view);
    assert((tok & 1u) == 1u);
    view.allocated[0] = 0x55u;
    assert(fx_native_nor_mmu_leave(tok, &prof, &view) == 0 && mmu.allocated[0] == 0x55u);
    assert(fx_native_nor_mmu_leave(0u, &prof, &view) == 0);
    g_spin_try_rc = -5;
    assert((int64_t)fx_native_nor_mmu_enter(&prof, &view) == -5);
    g_spin_try_rc = 0;

    /* Callback request & wrapper error matrix */
    assert(fx_native_nor_callback_request(NULL, &prof) == FX_ARGUMENT);
    assert(fx_native_nor_callback_request(dummy_cb, NULL) == FX_STATE);
    g_mtx_val = 0; assert(fx_native_nor_callback_request(dummy_cb, &prof) == FX_STATE); g_mtx_val = 1;
    g_mtx_lock_rc = -11; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -11); g_mtx_lock_rc = 0;
    g_post_rc = -12; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -12); g_post_rc = 0;
    g_wait_rc = -13; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -13); g_wait_rc = 0;
    g_wait_mask = 0u; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -1); g_wait_mask = 0x8000u;
    g_clear_rc = -14; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -14); g_clear_rc = 0;
    g_mtx_unlock_rc = -15; assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == -15); g_mtx_unlock_rc = 0;
    assert(fx_native_nor_callback_wrapper(dummy_cb, &prof) == 0);

    /* FxNorCpuPort methods */
    FxNorCpuPort port = fx_native_nor_cpu_make_port(&prof);
    uint64_t rts[FX_NOR_CPU_MAX_ROOTS] = {0}; uint32_t req = 0u;
    assert(port.roots(port.context, rts, 0u, &req) == FX_BUDGET && req == 2u);
    assert(port.roots(port.context, NULL, 4u, &req) == FX_ARGUMENT);
    assert(port.roots(port.context, rts, FX_NOR_CPU_MAX_ROOTS, &req) == FX_OK && req == 2u);

    uint64_t pa = 0u; uint32_t at = 0u;
    assert(port.query(port.context, 0x1000ULL, 0x60000000ULL, &pa, &at) == FX_STALE);
    g_tr_rc = -26; assert(port.query(port.context, rts[0], 0x60000000ULL, &pa, &at) == FX_EMPTY);
    g_tr_rc = -9; assert(port.query(port.context, rts[0], 0x60000000ULL, &pa, &at) == FX_IO); g_tr_rc = 0;
    g_attr_rc = -26; assert(port.query(port.context, rts[0], 0x60000000ULL, &pa, &at) == FX_EMPTY);
    g_attr_rc = -8; assert(port.query(port.context, rts[0], 0x60000000ULL, &pa, &at) == FX_IO); g_attr_rc = 0;
    assert(port.query(port.context, rts[0], 0x60000000ULL, &pa, &at) == FX_OK && pa == g_tr_pa);

    uint8_t rbuf[16];
    assert(port.read(port.context, 0x60000000ULL, rbuf, 0u) == FX_ARGUMENT);
    assert(port.read(port.context, 0x60000000ULL, rbuf, 16u) == FX_STATE); /* host probe returns 1 (fault) */
    assert(port.physical(port.context, 0x41000000ULL, &pa) == FX_CAPABILITY);
    assert(port.free_tables(port.context) == FX_MMU_L3_DEFAULT_MAX_TABLES);
    assert(port.prepare_tables(port.context, 0u, t12_alloc, t12_free) == FX_OK);
    assert(port.is_ddr_pa(port.context, 0x41000000ULL, 16u) == 1);
    assert(port.is_ddr_pa(port.context, 0x30000000ULL, 16u) == 0);
    assert(port.is_ddr_pa(port.context, 0x41000000ULL, 0u) == 0);
    assert(port.patch_ddr(port.context, 0x60000000ULL, 0x30000000ULL, rbuf, 4u) == FX_CAPABILITY);
    uint64_t pte = 0u;
    assert(port.query_pte(port.context, rts[0], 0x60000000ULL, NULL) == FX_ARGUMENT);
    (void)port.query_pte(port.context, rts[0], 0x60000000ULL, &pte);
    assert(port.map_pte(port.context, rts[0], 0x60000000ULL, 0x41000001ULL, 0u) == FX_ARGUMENT);
    g_map_rc = -1; assert(port.map(port.context, rts[0], 0x60000000ULL, 0x41000000ULL, 1u) == FX_IO);
    g_map_rc = 0; assert(port.map(port.context, rts[0], 0x60000000ULL, 0x41000000ULL, 1u) == FX_OK);
    g_unmap_rc = -1; assert(port.unmap(port.context, rts[0], 0x60000000ULL) == FX_IO);
    g_unmap_rc = 0; assert(port.unmap(port.context, rts[0], 0x60000000ULL) == FX_OK);
    assert(port.sync(port.context, 0u, 0u, 1u) == FX_OK && g_inv_cnt == 1);
    assert(port.sync(port.context, (uintptr_t)rbuf, sizeof(rbuf), 0u) == FX_OK);

    /* snapshot & transaction error paths */
    assert(port.snapshot(port.context, NULL, NULL) == FX_STATE);
    g_mtx_val = 0; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_STATE); g_mtx_val = 1;
    g_mtx_try_rc = -50; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_BUSY);
    g_mtx_try_rc = -99; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_STATE); g_mtx_try_rc = 0;
    g_spin_try_rc = -1009; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_BUSY);
    g_spin_try_rc = -7; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_IO);
    g_mtx_unlock_rc = -1; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_CLOSE);
    g_spin_try_rc = 0; g_mtx_unlock_rc = 0;
    g_spin_unlock_rc = -1; assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_CLOSE); g_spin_unlock_rc = 0;
    assert(port.snapshot(port.context, dummy_body, (void *)FX_OK) == FX_OK);

    assert(port.transaction(port.context, NULL, NULL) == FX_STATE);
    g_spin_try_rc = -1009; assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_BUSY);
    g_spin_try_rc = -7; assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_IO); g_spin_try_rc = 0;
    g_spin_unlock_rc = -1; assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_CLOSE); g_spin_unlock_rc = 0;
    atomic_store(&g_nor_cpu_state.request, 0u);
    g_wait_run_cb = 0; assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_CLOSE); g_wait_run_cb = 1;
    assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_BUSY); /* still latched after FX_CLOSE */
    atomic_store(&g_nor_cpu_state.request, 0u);
    assert(port.transaction(port.context, dummy_body, (void *)FX_OK) == FX_OK);

    /* target & target_live_data checks */
    assert(port.target(port.context, 0x60000000ULL, 0u) == FX_CAPABILITY);
    assert(port.target(port.context, 0x50000000ULL, 16u) == FX_CAPABILITY);
    assert(port.target(port.context, 0x60004000ULL, 16u) == FX_CAPABILITY); /* protected_ranges */
    assert(port.target(port.context, 0x60000000ULL, 16u) == FX_OK);
    assert(port.target_live_data(port.context, 0x41000000ULL, 0u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, 0x30000000ULL, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, 0x41000000ULL, 16u) == FX_OK);
    /* Exercise mmu/root/pool overlap checks in target_live_data */
    prof.ram_begin = 0x1000ULL; prof.ram_end = UINT64_C(0x7fffffffffff);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)&mmu, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)fake_root, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)fake_root2, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)fake_pool, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)&prof, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)&g_nor_cpu_state, 16u) == FX_CAPABILITY);
}

/* ======================== 2. nor_redirect* (spans, shadow, file, dma, core) ======================== */
static _Alignas(4096) uint8_t g_nor_backing[32768];
static _Alignas(4096) uint8_t g_live_ddr[8192];
static uintptr_t g_latched_var = 0u;
static int g_cpu_ddr_mode = 0, g_cpu_tx_fail = 0;

typedef struct { uint64_t va, pa; int mapped, unmapped; } S_Pte;
static S_Pte g_s_ptes[16];
static FxResult s_roots(void *c, uint64_t *o, uint32_t cap, uint32_t *req) {
    (void)c; *req = 1u; if (cap < 1u) return FX_BUDGET; o[0] = 0x10000ULL; return FX_OK;
}
static FxResult s_query(void *c, uint64_t r, uint64_t va, uint64_t *pa, uint32_t *at) {
    (void)c; (void)r;
    uint64_t pva = va & ~UINT64_C(4095);
    for (uint32_t i = 0u; i < 16u; ++i) {
        if (g_s_ptes[i].va == pva && (g_s_ptes[i].mapped || g_s_ptes[i].unmapped)) {
            if (g_s_ptes[i].unmapped) return FX_EMPTY;
            *pa = g_s_ptes[i].pa + (va & 4095u); *at = 0x1u; return FX_OK;
        }
    }
    *pa = va; *at = 0x1u; return FX_OK;
}
static FxResult s_read(void *c, uint64_t va, void *dst, uint32_t n) {
    (void)c;
    if (va >= (uint64_t)(uintptr_t)g_nor_backing && va + n <= (uint64_t)(uintptr_t)g_nor_backing + sizeof(g_nor_backing)) {
        memcpy(dst, (const void *)(uintptr_t)va, n); return FX_OK;
    }
    if (va >= (uint64_t)(uintptr_t)g_live_ddr && va + n <= (uint64_t)(uintptr_t)g_live_ddr + sizeof(g_live_ddr)) {
        memcpy(dst, (const void *)(uintptr_t)va, n); return FX_OK;
    }
    return FX_BOUNDS;
}
static FxResult s_phys(void *c, uintptr_t a, uint64_t *o) { (void)c; *o = (uint64_t)a; return FX_OK; }
static FxResult s_unmap(void *c, uint64_t r, uint64_t va) {
    (void)c; (void)r;
    uint64_t pva = va & ~UINT64_C(4095);
    for (uint32_t i = 0u; i < 16u; ++i) {
        if (g_s_ptes[i].va == pva || (!g_s_ptes[i].mapped && !g_s_ptes[i].unmapped)) {
            g_s_ptes[i] = (S_Pte){pva, 0u, 0, 1}; return FX_OK;
        }
    }
    return FX_OK;
}
static FxResult s_map(void *c, uint64_t r, uint64_t va, uint64_t pa, uint32_t at) {
    (void)c; (void)r; (void)at;
    if (g_cpu_tx_fail) return FX_IO;
    uint64_t pva = va & ~UINT64_C(4095);
    for (uint32_t i = 0u; i < 16u; ++i) {
        if (g_s_ptes[i].va == pva || (!g_s_ptes[i].mapped && !g_s_ptes[i].unmapped)) {
            g_s_ptes[i] = (S_Pte){pva, pa & ~UINT64_C(4095), 1, 0}; return FX_OK;
        }
    }
    return FX_OK;
}
static FxResult s_sync(void *c, uintptr_t ram, uint32_t n, uint32_t ins) { (void)c; (void)ram; (void)n; (void)ins; return FX_OK; }
static FxResult s_snap(void *c, FxResult (*b)(void *), void *a) { (void)c; return b(a); }
static FxResult s_tx(void *c, FxResult (*b)(void *), void *a) { (void)c; return b(a); }
static FxResult s_target(void *c, uint64_t va, uint32_t n) { (void)c; (void)va; (void)n; return FX_OK; }
static uint32_t s_free_tbls(void *c) { (void)c; return 64u; }
static FxResult s_prep_tbls(void *c, uint32_t n, void *(*al)(uint32_t, uint32_t), void (*fr)(void *)) {
    (void)c; (void)n; (void)al; (void)fr; return FX_OK;
}
static int s_is_ddr(void *c, uint64_t pa, uint32_t n) {
    (void)c; (void)n;
    if (pa >= (uint64_t)(uintptr_t)g_live_ddr && pa < (uint64_t)(uintptr_t)g_live_ddr + sizeof(g_live_ddr)) return 1;
    return g_cpu_ddr_mode;
}
static FxResult s_patch_ddr(void *c, uint64_t va, uint64_t pa, const void *src, uint32_t n) {
    (void)c; (void)pa;
    if (g_cpu_tx_fail) return FX_IO;
    memcpy((void *)(uintptr_t)va, src, n);
    return FX_OK;
}
static FxNorCpuPort s_make_cpu(const void *c) {
    return (FxNorCpuPort){(void *)c, s_roots, s_query, s_read, s_phys, s_unmap, s_map, s_sync,
        s_snap, s_tx, s_target, s_free_tbls, s_prep_tbls, s_is_ddr, s_patch_ddr, s_target, NULL, NULL};
}
static uint32_t s_describe(uint32_t id, FxNorResourceInfo *out) {
    if (id == 0u) {
        out->cache = (uint64_t)(uintptr_t)(g_nor_backing + 4096u);
        out->rom = (uint64_t)(uintptr_t)(g_nor_backing + 4096u);
        out->offset = 0u; out->bytes = 64u; out->group_bytes = 64u;
        return 1u;
    }
    return 0u;
}
static FxResult s_bulk_read(const void *c, uint64_t off, void *dst, uint32_t n, uint32_t *got) {
    (void)c;
    if (off + n > sizeof(g_nor_backing)) return FX_BOUNDS;
    memcpy(dst, g_nor_backing + off, n);
    if (got) *got = n;
    return FX_OK;
}
static FxResult s_cache_op(void *c, uint64_t a, uint32_t n, uint32_t op) {
    (void)c; (void)a; (void)n; (void)op; return FX_OK;
}
/* Virtual card FS for FNOR v1/v2 auto-apply testing */
typedef struct { const char *path; const uint8_t *data; uint32_t len; uint32_t pos; } VFile;
static VFile g_vfiles[4];
static uint32_t g_vfile_count = 0u;
static int32_t vf_open(const char *path, uint32_t fl, uint32_t at) {
    (void)fl; (void)at;
    for (uint32_t i = 0u; i < g_vfile_count; ++i) {
        if (strcmp(g_vfiles[i].path, path) == 0) { g_vfiles[i].pos = 0u; return (int32_t)(i + 1u); }
    }
    return (int32_t)0x80000010u;
}
static uint32_t vf_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    if (fd <= 0 || (uint32_t)fd > g_vfile_count) return 1u;
    VFile *vf = &g_vfiles[fd - 1];
    uint32_t rem = vf->len - vf->pos;
    if (n > rem) n = rem;
    if (n) memcpy(dst, vf->data + vf->pos, n);
    vf->pos += n; *got = n; return 0u;
}
static uint32_t vf_close(int32_t fd) { (void)fd; return 0u; }

/* DMA copy_submit callbacks */
static uint32_t g_dma_submits = 0u;
static uint32_t dma_submit_cb(uint32_t ch, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    (void)ch; (void)desc; ++g_dma_submits;
    memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, bytes);
    return 0u;
}
static FxResult dma_src_cb(const FxNorCopyPort *p, uintptr_t s, uint32_t n, uint64_t *off, uint32_t *len) {
    (void)p; *off = (uint64_t)s; *len = n; return FX_OK;
}
static FxResult dma_dst_cb(const FxNorCopyPort *p, uintptr_t d, uint32_t n) {
    (void)p; (void)d; (void)n; return FX_OK;
}
static uint32_t dma_xlate_cb(uint32_t ch, uint32_t is_dst, uint64_t addr) {
    (void)ch; (void)is_dst; return (uint32_t)addr;
}

static FxNorRedirectRegistry *g_t12_reg = NULL;
static const FxNorRedirectPort *g_t12_port = NULL;
static FxResult t12_res_cb(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                           uint64_t tok, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b;
    return fx_nor_redirect_resource(g_t12_reg, g_t12_port, op, o, tok, ck, q, a);
}
static FxResult s_words(void *c, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)c; (void)physical;
    memcpy(out, (const void *)(uintptr_t)mapped, (size_t)count * 4u);
    return FX_OK;
}
static void test_nor_redirect_closure(void) {
    for (uint32_t i = 0u; i < sizeof(g_nor_backing); ++i) g_nor_backing[i] = (uint8_t)(i * 3u + 1u);
    for (uint32_t i = 0u; i < sizeof(g_live_ddr); ++i) g_live_ddr[i] = (uint8_t)(i * 5u + 7u);
    g_latched_var = (uintptr_t)(g_nor_backing + 4096u);

    FxNorWindow win = {
        .geometry = {.mapped = (uint64_t)(uintptr_t)g_nor_backing, .physical = (uint64_t)(uintptr_t)g_nor_backing, .offset = 0u, .bytes = sizeof(g_nor_backing)},
        .access = {.context = NULL, .words = s_words},
    };
    FxNorLatchedSlot latched[1] = {{.resource = 0u, .slot_address = (uintptr_t)&g_latched_var}};
    FxNorRedirectPort nport = {
        .window = &win, .describe = s_describe, .max_resource = 4u,
        .cpu_port = s_make_cpu, .cpu_context = NULL,
        .code_begin = (uint64_t)(uintptr_t)g_nor_backing,
        .code_end = (uint64_t)(uintptr_t)g_nor_backing + 16384u,
        .latched_slots = latched, .latched_count = 1u,
        .bulk_read = s_bulk_read, .bulk_context = NULL,
    };

    FxNamedBinding binds[6] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t12_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t12_free},
        {.name = "camera.card.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)vf_open},
        {.name = "camera.card.read", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)vf_read},
        {.name = "camera.card.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)vf_close},
        {.name = "camera.nor.redirect", .kind = FX_BIND_HOOK, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_PROVIDER, .address = 1u},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 6u, .io = {.cache = s_cache_op, .resource = t12_res_cb}};
    memset(plat.identity, 0x33, 32u);
    static FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    FxNorRedirectRegistry reg;
    memset(&reg, 0, sizeof(reg));
    g_t12_reg = &reg;
    g_t12_port = &nport;

    /* Pure helpers in nor_redirect_spans.c & nor_redirect_dma.c */
    assert(fxi_nor_range_overlaps(10u, 5u, 12u, 5u) == 1);
    assert(fxi_nor_range_overlaps(10u, 5u, 15u, 5u) == 0);
    assert(fxi_nor_range_overlaps(10u, 0u, 10u, 5u) == 0);
    uint8_t z32[32] = {0}; assert(fxi_nor_is_zero32(z32) == 1); z32[17] = 1u; assert(fxi_nor_is_zero32(z32) == 0);
    g_alloc_misalign = 1; assert(fxi_nor_alloc_budget(&reg, t12_alloc, t12_free, 64u) == NULL); g_alloc_misalign = 0;
    g_alloc_fail = 1; assert(fxi_nor_alloc_budget(&reg, t12_alloc, t12_free, 64u) == NULL); g_alloc_fail = 0;
    assert(fxi_nor_block_already_split(&reg, nport.code_begin, nport.code_begin) == 0);
    fxi_nor_mark_block_split(&reg, nport.code_begin, nport.code_begin);
    assert(fxi_nor_block_already_split(&reg, nport.code_begin, nport.code_begin) == 1);
    uint32_t dlin[18] = {0}; dlin[3] = 0x10u; /* forward src + dst */
    assert(fxi_nor_dma_linear_desc(NULL) == 0);
    (void)fxi_nor_dma_linear_desc(dlin);
    (void)fxi_nor_dma_forward_src_desc(dlin);
    fxi_nor_dma_adjust_beat_alignment(dlin, 0x1001u, 0x2001u, 3u);
    fxi_nor_dma_adjust_beat_alignment(dlin, 0x1002u, 0x2002u, 6u);
    fxi_nor_dma_adjust_beat_alignment(dlin, 0x1004u, 0x2004u, 12u);

    /* Attach + QUERY + CODE_INFO + DESCRIBE + DESCRIBE_OVERLAY + STATUS */
    uint64_t ck = 0u; FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_ATTACH, &own, 1u, &ck, NULL, NULL) == FX_OK && ck != 0u);
    q.arg[2] = FX_NOR_REDIRECT_QUERY; assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_NOR_REDIRECT_CODE_INFO; assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_NOR_REDIRECT_DESCRIBE_OVERLAY; assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q.arg[2] = FX_NOR_REDIRECT_STATUS; assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    FxNorRedirectIndex ridx = {.value = 0u};
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_DESCRIBE}, .bytes = sizeof(ridx)}; memcpy(q.data, &ridx, sizeof(ridx));
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    ridx.value = 3u; memcpy(q.data, &ridx, sizeof(ridx));
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_STALE);

    /* Single-span shadow-page commit on resource 0 (offset 4096, len 64) -> resolve -> read_original -> DMA copy_submit -> restore */
    uint8_t repl[64]; memset(repl, 0xAA, sizeof(repl));
    FxNorRedirectSpec sp = {
        .original_pointer = (uint64_t)(uintptr_t)(g_nor_backing + 4096u),
        .source_offset = 4096u, .resource = FX_NOR_REDIRECT_CODE, .bytes = sizeof(repl),
    };
    fx_sha256(g_nor_backing + 4096u, sizeof(repl), sp.original_sha256);
    fx_sha256(repl, sizeof(repl), sp.replacement_sha256);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_BEGIN}, .bytes = sizeof(sp)}; memcpy(q.data, &sp, sizeof(sp));
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    FxNorRedirectFeed fd = {.offset = 0u, .bytes = 64u};
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_FEED}, .bytes = sizeof(fd) + 64u};
    memcpy(q.data, &fd, sizeof(fd)); memcpy(q.data + sizeof(fd), repl, 64u);
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_VERIFY}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_COMMIT}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_nor_redirect_resolve(&reg, 0u, (uintptr_t)(g_nor_backing + 4096u)) != (uintptr_t)(g_nor_backing + 4096u));
    uint8_t orig_rd[64] = {0};
    assert(fx_nor_redirect_read_original(&reg, (uint64_t)(uintptr_t)(g_nor_backing + 4096u),
           (uint64_t)(uintptr_t)(g_nor_backing + 4096u), orig_rd, 64u) == FX_OK);
    assert(memcmp(orig_rd, g_nor_backing + 4096u, 64u) == 0);
    /* DMA copy_submit over active span */
    uint8_t dma_dst[128] = {0};
    FxNorCopySubmitPort cport = {
        .submit = dma_submit_cb,
        .base = {.allocate = t12_alloc, .release = t12_free, .source = dma_src_cb, .destination = dma_dst_cb,
                 .ram_begin = (uint64_t)(uintptr_t)dma_dst, .ram_end = (uint64_t)(uintptr_t)dma_dst + sizeof(dma_dst)},
        .solid_begin = (uint64_t)(uintptr_t)g_nor_backing, .solid_end = (uint64_t)(uintptr_t)g_nor_backing + sizeof(g_nor_backing),
        .xlate = dma_xlate_cb,
    };
    uint32_t ddesc[18] = {0};
    assert(fx_nor_redirect_copy_submit(&reg, &cport, 0u, (uint64_t)(uintptr_t)dma_dst,
           (uint64_t)(uintptr_t)(g_nor_backing + 4096u), 64u, ddesc) == 0u);
    assert(memcmp(dma_dst, repl, 64u) == 0);
    /* Restore + Cancel to return session to IDLE */
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_RESTORE}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_CANCEL}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);

    /* Live-data DDR in-place commit -> read_original (DDR meta path) -> restore -> cancel */
    uint8_t live_orig[32], live_repl[32];
    memcpy(live_orig, g_live_ddr + 64u, 32u); memset(live_repl, 0xCC, 32u);
    FxNorRedirectSpec lsp = {
        .original_pointer = (uint64_t)(uintptr_t)(g_live_ddr + 64u),
        .source_offset = (uint64_t)(uintptr_t)(g_live_ddr + 64u),
        .resource = FX_NOR_REDIRECT_LIVE_DATA, .bytes = 32u,
    };
    fx_sha256(live_orig, 32u, lsp.original_sha256);
    fx_sha256(live_repl, 32u, lsp.replacement_sha256);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_BEGIN}, .bytes = sizeof(lsp)}; memcpy(q.data, &lsp, sizeof(lsp));
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    fd = (FxNorRedirectFeed){.offset = 0u, .bytes = 32u};
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_FEED}, .bytes = sizeof(fd) + 32u};
    memcpy(q.data, &fd, sizeof(fd)); memcpy(q.data + sizeof(fd), live_repl, 32u);
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_VERIFY}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_COMMIT}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(memcmp(g_live_ddr + 64u, live_repl, 32u) == 0);
    assert(fx_nor_redirect_read_original(&reg, (uint64_t)(uintptr_t)(g_live_ddr + 64u),
           (uint64_t)(uintptr_t)(g_live_ddr + 64u), orig_rd, 32u) == FX_OK);
    assert(memcmp(orig_rd, live_orig, 32u) == 0);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_RESTORE}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(memcmp(g_live_ddr + 64u, live_orig, 32u) == 0);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_CANCEL}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);

    /* Batch flow: BEGIN_BATCH -> ADD_SPAN/FEED/VERIFY (DDR code) -> COMMIT_BATCH -> RESTORE */
    g_cpu_ddr_mode = 1;
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_BEGIN_BATCH}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    FxNorRedirectSpec bsp = {
        .original_pointer = (uint64_t)(uintptr_t)(g_nor_backing + 8192u),
        .source_offset = 8192u, .resource = FX_NOR_REDIRECT_CODE, .bytes = 16u,
    };
    uint8_t brepl[16]; memset(brepl, 0x5A, 16u);
    fx_sha256(g_nor_backing + 8192u, 16u, bsp.original_sha256);
    fx_sha256(brepl, 16u, bsp.replacement_sha256);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_ADD_SPAN}, .bytes = sizeof(bsp)}; memcpy(q.data, &bsp, sizeof(bsp));
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    fd = (FxNorRedirectFeed){.offset = 0u, .bytes = 16u};
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_FEED}, .bytes = sizeof(fd) + 16u};
    memcpy(q.data, &fd, sizeof(fd)); memcpy(q.data + sizeof(fd), brepl, 16u);
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_VERIFY}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_COMMIT_BATCH}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_RESTORE}};
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_CALL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_nor_redirect_resource(&reg, &nport, FX_RESOURCE_DETACH, &own, 1u, &ck, NULL, NULL) == FX_OK);

    /* nor_redirect_file.c: FND1 auto-apply & auto-restore with FNOR v1 AND FNOR v2 multi-target */
    uint8_t fnor1[512] = {0}, fnor2[768] = {0};
    /* FNOR v1: 1 span at offset 12288, 16 bytes */
    FxNorFileHeader h1 = {.version = FX_NOR_FILE_VERSION, .header_bytes = FX_NOR_FILE_HEADER_BYTES, .entry_count = 1u};
    memcpy(h1.magic, FX_NOR_FILE_MAGIC, 4u); memcpy(h1.target_sha256, plat.identity, 32u);
    uint32_t f1_len = FX_NOR_FILE_HEADER_BYTES + sizeof(FxNorManifestEntry) + 16u;
    h1.file_bytes = f1_len;
    FxNorManifestEntry e1 = {.nor_offset = 12288u, .payload_offset = FX_NOR_FILE_HEADER_BYTES + sizeof(FxNorManifestEntry), .bytes = 16u, .flags = FX_NOR_ENTRY_HAS_ORIG_SHA};
    fx_sha256(g_nor_backing + 12288u, 16u, e1.original_sha256);
    memcpy(fnor1 + FX_NOR_FILE_HEADER_BYTES, &e1, sizeof(e1));
    memset(fnor1 + e1.payload_offset, 0xEE, 16u);
    fx_sha256(fnor1 + FX_NOR_FILE_HEADER_BYTES, f1_len - FX_NOR_FILE_HEADER_BYTES, h1.payload_sha256);
    memcpy(fnor1, &h1, sizeof(h1));
    uint8_t fnor1_sha[32]; fx_sha256(fnor1, f1_len, fnor1_sha);

    /* FNOR v2 multi-target: target 0 mismatch, target 1 matches plat.identity -> LIVE_DATA span at g_live_ddr+256 */
    FxNorFileHeader h2 = {.version = FX_NOR_FILE_VERSION_2, .header_bytes = FX_NOR_FILE_HEADER_BYTES, .flags = FX_NOR_FILE_FLAG_MULTI_TARGET, .entry_count = 2u};
    memcpy(h2.magic, FX_NOR_FILE_MAGIC, 4u);
    uint32_t t_off = FX_NOR_FILE_HEADER_BYTES;
    uint32_t m0_off = t_off + 2u * sizeof(FxNorTargetEntry);
    uint32_t p0_off = m0_off + sizeof(FxNorManifestEntry);
    uint32_t m1_off = p0_off + 16u;
    uint32_t p1_off = m1_off + sizeof(FxNorManifestEntry);
    uint32_t f2_len = p1_off + 16u;
    h2.file_bytes = f2_len;
    FxNorTargetEntry te[2] = {
        {.manifest_offset = m0_off, .payload_offset = p0_off, .payload_bytes = 16u, .entry_count = 1u},
        {.manifest_offset = m1_off, .payload_offset = p1_off, .payload_bytes = 16u, .entry_count = 1u},
    };
    memset(te[0].target_sha256, 0x99, 32u); memcpy(te[1].target_sha256, plat.identity, 32u);
    FxNorManifestEntry me0 = {.nor_offset = 12352u, .payload_offset = p0_off, .bytes = 16u};
    FxNorManifestEntry me1 = {.nor_offset = (uint64_t)(uintptr_t)(g_live_ddr + 256u), .payload_offset = p1_off, .bytes = 16u, .flags = FX_NOR_ENTRY_LIVE_DATA | FX_NOR_ENTRY_HAS_ORIG_SHA};
    fx_sha256(g_live_ddr + 256u, 16u, me1.original_sha256);
    memcpy(fnor2 + t_off, te, sizeof(te));
    memcpy(fnor2 + m0_off, &me0, sizeof(me0)); memset(fnor2 + p0_off, 0x11, 16u);
    memcpy(fnor2 + m1_off, &me1, sizeof(me1)); memset(fnor2 + p1_off, 0x77, 16u);
    fx_sha256(fnor2 + FX_NOR_FILE_HEADER_BYTES, f2_len - FX_NOR_FILE_HEADER_BYTES, h2.payload_sha256);
    memcpy(fnor2, &h2, sizeof(h2));

    g_vfiles[0] = (VFile){"A:\\FENESTRA\\p1.nor", fnor1, f1_len, 0u};
    g_vfiles[1] = (VFile){"A:\\FENESTRA\\p2.nor", fnor2, f2_len, 0u};
    g_vfile_count = 2u;

    /* Build FND1 declaration segment inside own.module_image */
    static _Alignas(64) uint8_t fnd_img[4096];
    memset(fnd_img, 0, sizeof(fnd_img));
    FxNorDeclHeader dh = {.version = FX_NOR_DECL_VERSION, .total_bytes = sizeof(FxNorDeclHeader) + 3u * sizeof(FxNorDeclEntry), .count = 3u};
    memcpy(dh.magic, FX_NOR_DECL_MAGIC, 4u);
    FxNorDeclEntry de[3]; memset(de, 0, sizeof(de));
    de[0].flags = FX_NOR_DECL_HAS_SHA256; memcpy(de[0].sha256, fnor1_sha, 32u); strcpy(de[0].path, "p1.nor");
    de[1].flags = 0u; strcpy(de[1].path, "p2.nor");
    de[2].flags = FX_NOR_DECL_OPTIONAL; strcpy(de[2].path, "missing.nor");
    memcpy(fnd_img, &dh, sizeof(dh)); memcpy(fnd_img + sizeof(dh), de, sizeof(de));
    FxModule fmod = {.prepared = 1u, .abi = FX_ABI, .isa = FX_ISA_AARCH64, .bytes = sizeof(fnd_img), .segment_count = 1u};
    fmod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = dh.total_bytes, .memory_bytes = dh.total_bytes, .flags = FX_READ | FX_SEG_NOR_DECL};
    assert(fx_platform_bind_module(&own, &fmod, fnd_img, sizeof(fnd_img)) == FX_OK && own.nor_auto_cookie != 0u);
    assert(g_nor_backing[12288] == 0xEEu && g_live_ddr[256] == 0x77u);
    assert(fxi_nor_auto_restore_module(&reg, &nport, &own, &own.nor_auto_cookie) == FX_OK && own.nor_auto_cookie == 0u);
    assert(g_nor_backing[12288] != 0xEEu && g_live_ddr[256] != 0x77u);

    /* Auto-apply negative branches: bad sha, bad path */
    uint64_t auto_ck = 0u;
    de[0].sha256[0] ^= 0xffu; memcpy(fnd_img + sizeof(dh), de, sizeof(de));
    assert(fxi_nor_auto_apply_module(&reg, &nport, &own, &auto_ck) == FX_INTEGRITY);
    de[0].sha256[0] ^= 0xffu; strcpy(de[0].path, "../bad.nor"); memcpy(fnd_img + sizeof(dh), de, sizeof(de));
    assert(fxi_nor_auto_apply_module(&reg, &nport, &own, &auto_ck) == FX_ARGUMENT);

    assert(fx_platform_stop(&own, 0u) == FX_OK);
    fx_platform_destroy(&own);
    t12_free_retained_rcu();
}

int main(void) {
    alarm(30);
    test_native_nor_cpu_closure();
    test_nor_redirect_closure();
    puts("TEST12_NOR_CPU_AND_REDIRECT_CLOSURE_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/nor_redirect.c',
            ROOT / 'src/nor_redirect_spans.c',
            ROOT / 'src/nor_redirect_shadow.c',
            ROOT / 'src/nor_redirect_file.c',
            ROOT / 'src/nor_redirect_dma.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w4_t12_') as td_s:
            r = _build_and_run(Path(td_s), 't12_nor_br', srcs, c_src)
            self.assertIn('TEST12_NOR_CPU_AND_REDIRECT_CLOSURE_OK', r.stdout)

    def test_13_core_o2_branch_closure_native_resources(self) -> None:
        """Exhaustive behavioral contract & boundary-branch closure for native_resources,
        native_res_files, native_res_mapping, native_res_events, and module_bus."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_accounting.h"
#include "fenestra_capacity.h"
#include "fenestra_critical.h"
#include "fenestra_events.h"
#include "fenestra_extensions.h"
#include "fenestra_irq.h"
#include "fenestra_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_module_bus.h"
#include "fenestra_platform.h"
#include "fenestra_resources.h"
#include "internal/native_resources_internal.h"

extern void fx_platform_destroy(FxPlatformOwner *);

/* Required native module bus & hook/machine/schedule/mappings stubs */
static FxModuleBus g_bus;
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
static FxNativeMappingRegistry g_map_reg;
FxNativeMappingRegistry *fx_native_mappings(void) { return &g_map_reg; }
FxResult fx_schedule_resource(uint32_t op, FxPlatformOwner *o, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)op; (void)o; (void)ck; (void)q; (void)a; return FX_OK;
}
FxResult fx_machine_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_OK;
}
FxResult fx_hook_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_OK;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

static void *t13_alloc(uint32_t n, uint32_t align) { (void)align; return calloc(1u, n ? n : 1u); }
static void t13_free(void *p) { free(p); }

/* Mock spinlock & native target */
static int g_spin_try_rc = 0, g_spin_unlock_rc = 0;
static int32_t m_spin_try(uintptr_t l) { (void)l; return g_spin_try_rc; }
static int32_t m_spin_unlock(uintptr_t l) { (void)l; return g_spin_unlock_rc; }
static uint64_t m_crit_target(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)c; (void)d; (void)e; (void)f; (void)g; (void)h;
    return a + b + 42u;
}

/* Mock card FS */
static int32_t g_open_rc = 10;
static uint32_t g_read_rc = 0u, g_read_done = 0u, g_write_rc = 0u, g_write_done = 0u, g_close_rc = 0u;
static uint32_t g_seek_ok = 1u, g_rename_rc = 0u, g_dopen_rc = 0u, g_dnext_step = 0u, g_dclose_rc = 0u;
static int32_t m_card_open(const char *path, uint32_t fl, uint32_t at) { (void)path; (void)fl; (void)at; return g_open_rc; }
static uint32_t m_card_read(int32_t fd, void *dst, uint32_t n, uint32_t *got) {
    (void)fd;
    if (g_read_done > n) { *got = g_read_done; return g_read_rc; }
    uint32_t k = g_read_done ? g_read_done : n;
    memset(dst, 0x55, k); *got = k; return g_read_rc;
}
static uint32_t m_card_write(int32_t fd, const void *src, uint32_t n, uint32_t *got, void *ex) {
    (void)fd; (void)src; (void)ex;
    *got = g_write_done ? g_write_done : n; return g_write_rc;
}
static uint32_t m_card_close(int32_t fd) { (void)fd; return g_close_rc; }
static uint32_t m_card_seek64(int32_t fd, int64_t off, uint32_t wh, uint64_t *pos) {
    (void)fd; (void)wh; *pos = (uint64_t)(off >= 0 ? off : 0); return g_seek_ok;
}
static uint32_t m_card_rename(const char *a, const char *b) { (void)a; (void)b; return g_rename_rc; }
static uint32_t m_dir_open(const char *p, int32_t *fd) { (void)p; *fd = g_dopen_rc ? -1 : 20; return g_dopen_rc; }
static uint32_t m_dir_next(int32_t fd, void *raw_v) {
    (void)fd;
    uint8_t *raw = (uint8_t *)raw_v; memset(raw, 0, 0x220u);
    if (g_dnext_step == 0u) {
        g_dnext_step = 1u;
        /* LFN UTF-16LE "A.WLM" at offset 14 */
        const char *nm = "A.WLM";
        for (uint32_t i = 0u; nm[i]; ++i) raw[14u + 2u * i] = (uint8_t)nm[i];
        raw[0x218u] = 0x20u; raw[0x20eu] = 0x20u;
        return 0u;
    }
    if (g_dnext_step == 1u) {
        g_dnext_step = 2u;
        /* Empty LFN, ASCII SFN fallback "B.TXT" */
        strcpy((char *)raw, "B.TXT");
        return 0u;
    }
    if (g_dnext_step == 2u) {
        g_dnext_step = 3u;
        /* Empty LFN, non-ASCII SFN rejected */
        raw[0] = 0x80u; raw[1] = 0u;
        return 0u;
    }
    return 0x80000030u; /* FX_EMPTY */
}
static uint32_t m_dir_close(int32_t fd) { (void)fd; return g_dclose_rc; }

/* Mock MMU mapping table (tracks mapped pages per root) */
typedef struct { uint64_t root, va, pa; uint32_t attr, valid; } MapRec;
static MapRec g_maps[32];
static int g_mmu_fail_root_idx = -1, g_mmu_protect_fail = 0;
static _Alignas(4096) uint8_t g_mroot0[4096], g_mroot1[4096], g_mroot2[4096];
static FxNativeMmuContext g_mmu_ctx;

static int32_t mmu_tr_root(uint64_t root, uint64_t va, uint64_t *pa) {
    uint64_t pva = va & ~UINT64_C(4095);
    for (uint32_t i = 0u; i < 32u; ++i) {
        if (g_maps[i].valid && g_maps[i].root == root && g_maps[i].va == pva) {
            *pa = g_maps[i].pa + (va & 4095u); return 0;
        }
    }
    return -26;
}
static int32_t mmu_attr_root(uint64_t root, uint64_t va, uint32_t *at) {
    uint64_t pva = va & ~UINT64_C(4095);
    for (uint32_t i = 0u; i < 32u; ++i) {
        if (g_maps[i].valid && g_maps[i].root == root && g_maps[i].va == pva) {
            *at = g_maps[i].attr; return 0;
        }
    }
    return -26;
}
static int32_t mmu_map_root(uint64_t root, uint64_t va, uint64_t bytes, uint64_t pa, uint32_t at) {
    if (g_mmu_fail_root_idx == 1 && root == (uint64_t)(uintptr_t)g_mroot1) return -5;
    for (uint64_t off = 0u; off < bytes; off += 4096u) {
        for (uint32_t i = 0u; i < 32u; ++i) {
            if (!g_maps[i].valid) {
                g_maps[i] = (MapRec){root, va + off, pa + off, at, 1u};
                break;
            }
        }
    }
    return 0;
}
static int32_t mmu_prot_root(uint64_t root, uint64_t va, uint64_t bytes, uint32_t at) {
    if (g_mmu_protect_fail && root == (uint64_t)(uintptr_t)g_mroot1) return -6;
    for (uint64_t off = 0u; off < bytes; off += 4096u) {
        for (uint32_t i = 0u; i < 32u; ++i)
            if (g_maps[i].valid && g_maps[i].root == root && g_maps[i].va == va + off) g_maps[i].attr = at;
    }
    return 0;
}
static int32_t mmu_unmap_root(uint64_t root, uint64_t va, uint64_t bytes) {
    for (uint64_t off = 0u; off < bytes; off += 4096u) {
        for (uint32_t i = 0u; i < 32u; ++i)
            if (g_maps[i].valid && g_maps[i].root == root && g_maps[i].va == va + off) g_maps[i].valid = 0u;
    }
    return 0;
}
static int32_t m_mmu_tr(uint64_t va, uint64_t *pa) { return mmu_tr_root(g_mmu_ctx.root, va, pa); }
static int32_t m_mmu_attr(uint64_t va, uint32_t *at) { return mmu_attr_root(g_mmu_ctx.root, va, at); }
static int32_t m_mmu_map(uint64_t va, uint64_t n, uint64_t pa, uint32_t at) { return mmu_map_root(g_mmu_ctx.root, va, n, pa, at); }
static int32_t m_mmu_prot(uint64_t va, uint64_t n, uint32_t at) { return mmu_prot_root(g_mmu_ctx.root, va, n, at); }
static int32_t m_mmu_unmap(uint64_t va, uint64_t n) { return mmu_unmap_root(g_mmu_ctx.root, va, n); }
static void m_mmu_inv(uint64_t va, uint64_t n) { (void)va; (void)n; }
static void m_mmu_inv_all(void) {}
static int32_t m_ctx_tr(void *v, uint64_t va, uint64_t *pa, int32_t a) { (void)a; return mmu_tr_root(((FxNativeMmuContext *)v)->root, va, pa); }
static int32_t m_ctx_attr(void *v, uint64_t va, uint32_t *at, int32_t a) { (void)a; return mmu_attr_root(((FxNativeMmuContext *)v)->root, va, at); }
static int32_t m_ctx_map(void *v, uint64_t va, uint64_t n, uint64_t pa, uint32_t at, uint32_t f, int32_t a) { (void)f; (void)a; return mmu_map_root(((FxNativeMmuContext *)v)->root, va, n, pa, at); }
static int32_t m_ctx_prot(void *v, uint64_t va, uint64_t n, uint32_t at, uint32_t f, int32_t a) { (void)f; (void)a; return mmu_prot_root(((FxNativeMmuContext *)v)->root, va, n, at); }
static int32_t m_ctx_unmap(void *v, uint64_t va, uint64_t n, uint32_t f, int32_t a) { (void)f; (void)a; return mmu_unmap_root(((FxNativeMmuContext *)v)->root, va, n); }

/* Mock RTOS events */
static int32_t g_ev_id = 1, g_ev_del_rc = 0, g_ev_is_irq = 0, g_ev_wait_rc = 0;
static uint32_t g_ev_bits = 0u;
static int32_t m_ev_create(const uint32_t *cfg) { g_ev_bits = cfg[1]; return g_ev_id; }
static int32_t m_ev_delete(int32_t id) { (void)id; return g_ev_del_rc; }
static int32_t m_ev_is_irq(void) { return g_ev_is_irq; }
static int32_t m_ev_set(int32_t id, uint32_t b) { (void)id; g_ev_bits |= b; return 0; }
static int32_t m_ev_set_irq(int32_t id, uint32_t b) { (void)id; g_ev_bits |= b; return 0; }
static int32_t m_ev_clear(int32_t id, uint32_t mask) { (void)id; g_ev_bits &= mask; return 0; }
static int32_t m_ev_wait(int32_t id, uint32_t req, uint32_t mode, uint32_t *out, int32_t tm) {
    (void)id; (void)req; (void)mode; (void)tm;
    if (g_ev_wait_rc) return g_ev_wait_rc;
    *out = g_ev_bits; return 0;
}
static int32_t m_irq_disable(int32_t intr) { (void)intr; return 0; }

static FxResult m_call_fn(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *res) {
    (void)c;
    *res = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t))(uintptr_t)b->address)(
        args[0], args[1], args[2], args[3], args[4], args[5], args[6], args[7]);
    return FX_OK;
}
static FxResult m_call_frame(void *c, const FxNamedBinding *b, FxNativeCallFrame *fr) {
    (void)c; (void)b;
    fr->integer[0] = fr->integer[0] + 100u;
    return FX_OK;
}

int main(void) {
    alarm(30);
    memset(&g_bus, 0, sizeof(g_bus));
    memset(&g_mmu_ctx, 0, sizeof(g_mmu_ctx));
    g_mmu_ctx.root = (uintptr_t)g_mroot0;
    g_mmu_ctx.private_roots = 1u;
    g_mmu_ctx.roots[0] = (uintptr_t)g_mroot1;
    g_mmu_ctx.roots[1] = (uintptr_t)g_mroot2;
    g_mmu_ctx.roots[2] = (uintptr_t)g_mroot0;

    FxNamedBinding binds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t13_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t13_free},
        {.name = "rtos.spinlock.try-lock", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_spin_try},
        {.name = "rtos.spinlock.unlock", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_spin_unlock},
        {.name = "crit.u64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .flags = FX_BIND_CALL, .address = (uintptr_t)m_crit_target},
        {.name = "crit.aapcs", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_AAPCS64, .version = 1u, .flags = FX_BIND_CALL, .address = (uintptr_t)m_crit_target},
        {.name = "camera.card.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_open},
        {.name = "camera.card.read", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_read},
        {.name = "camera.card.write", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_write},
        {.name = "camera.card.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_close},
        {.name = "camera.card.seek64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_seek64},
        {.name = "camera.card.rename", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_card_rename},
        {.name = "camera.card.directory.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dir_open},
        {.name = "camera.card.directory.next", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dir_next},
        {.name = "camera.card.directory.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dir_close},
        {.name = "rtos.mmu.context", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .bytes = sizeof(g_mmu_ctx), .address = (uintptr_t)&g_mmu_ctx},
        {.name = "rtos.mmu.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_tr},
        {.name = "rtos.mmu.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_attr},
        {.name = "rtos.mmu.map", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_map},
        {.name = "rtos.mmu.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_prot},
        {.name = "rtos.mmu.unmap", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_unmap},
        {.name = "rtos.mmu.invalidate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_inv},
        {.name = "rtos.mmu.invalidate-all", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mmu_inv_all},
        {.name = "rtos.mmu.context.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ctx_tr},
        {.name = "rtos.mmu.context.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ctx_attr},
        {.name = "rtos.mmu.context.map", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ctx_map},
        {.name = "rtos.mmu.context.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ctx_prot},
        {.name = "rtos.mmu.context.unmap", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ctx_unmap},
        {.name = "rtos.event.create", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_create},
        {.name = "rtos.event.delete", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_delete},
        {.name = "rtos.context.is-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_is_irq},
        {.name = "rtos.event.set", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_set},
        {.name = "rtos.event.set-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_set_irq},
        {.name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_clear},
        {.name = "rtos.event.wait", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_wait},
        {.name = "core.tick", .kind = FX_BIND_HOOK, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_PROVIDER, .address = 1u},
    };
    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI, .bindings = binds, .count = (uint32_t)(sizeof(binds) / sizeof(binds[0])),
        .io = {.call = m_call_fn, .call_frame = m_call_frame, .resource = fx_native_resource},
    };
    static FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    static _Alignas(64) uint8_t mod_mem[4096];
    FxModule mod = {.prepared = 1u, .abi = FX_ABI, .isa = FX_ISA_AARCH64, .bytes = sizeof(mod_mem), .segment_count = 1u};
    mod.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = sizeof(mod_mem), .memory_bytes = sizeof(mod_mem), .flags = FX_READ | FX_WRITE};
    assert(fx_platform_bind_module(&own, &mod, mod_mem, sizeof(mod_mem)) == FX_OK);

    /* Open crit.u64 & crit.aapcs & core.tick */
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u};
    strcpy((char *)q.data, "crit.u64"); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK); uint64_t tok_u64 = a.value[0];
    strcpy((char *)q.data, "crit.aapcs"); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK); uint64_t tok_aap = a.value[0];
    strcpy((char *)q.data, "core.tick"); assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    fx_platform_pulse(&own, 123u);

    /* 1. core.critical */
    FxNamedBinding b_crit = {.name = "core.critical"};
    uint64_t ck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_crit, &own, 1u, &ck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_CRITICAL_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_OK);
    _Alignas(16) uint8_t fake_lock[16] = {0};
    FxCriticalCall cc = {.lock = (uintptr_t)fake_lock, .binding = tok_u64, .call_bytes = 64u};
    uint64_t cargs[8] = {3u, 4u}; memcpy(cc.call, cargs, 64u);
    q = (FxServiceRequest){.arg = {0, 0, FX_CRITICAL_CALL}, .bytes = sizeof(cc)}; memcpy(q.data, &cc, sizeof(cc));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_OK && a.value[0] == 49u);
    g_spin_try_rc = -1009; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_BUSY);
    g_spin_try_rc = -1; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_IO); g_spin_try_rc = 0;
    g_spin_unlock_rc = -1; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_IO); g_spin_unlock_rc = 0;
    cc.binding = tok_aap; cc.call_bytes = sizeof(FxNativeCallFrame);
    FxNativeCallFrame fr = {.abi = 1u, .bytes = sizeof(fr)}; fr.integer[0] = 5u; memcpy(cc.call, &fr, sizeof(fr));
    memcpy(q.data, &cc, sizeof(cc));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_crit, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_crit, &own, 1u, &ck, NULL, NULL) == FX_OK);

    /* 2. core.memory */
    FxNamedBinding b_mem = {.name = "core.memory"};
    uint64_t mck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_mem, &own, 2u, &mck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    FxMemoryRequest mr = {.bytes = 128u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_COPY_ALLOCATE}, .bytes = sizeof(mr)}; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK); uint64_t b1 = a.value[0];
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_ALLOCATE}, .bytes = sizeof(mr)}; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK); uint64_t b2 = a.value[0];
    /* Write, Read, CopyBuffer, FromModule, ToModule, Export, Release, Reclaim */
    mr = (FxMemoryRequest){.handle = b1, .bytes = 8u, .offset = 0u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_WRITE}, .bytes = sizeof(mr) + 8u};
    memcpy(q.data, &mr, sizeof(mr)); memcpy(q.data + sizeof(mr), "ABCDEFGH", 8u);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_READ}, .bytes = sizeof(mr)}; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK && memcmp(a.data, "ABCDEFGH", 8u) == 0);
    FxMemoryCopyRequest mcp = {.dst_handle = b2, .src_handle = b1, .bytes = 8u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_COPY_BUFFER}, .bytes = sizeof(mcp)}; memcpy(q.data, &mcp, sizeof(mcp));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    FxModuleMemoryRequest mmr = {.handle = b1, .bytes = 8u, .offset = 0u, .module_address = (uintptr_t)mod_mem};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_TO_MODULE}, .bytes = sizeof(mmr)}; memcpy(q.data, &mmr, sizeof(mmr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK && memcmp(mod_mem, "ABCDEFGH", 8u) == 0);
    q.arg[2] = FX_MEMORY_FROM_MODULE;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    mr = (FxMemoryRequest){.handle = b1};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_EXPORT}, .bytes = sizeof(mr)}; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    q.arg[2] = FX_MEMORY_RELEASE; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    q.arg[2] = FX_MEMORY_RECLAIM; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);

    /* 3. card.files + fxi_res_card_path exhaustive */
    char pout[280];
    const char *bad_paths[] = {"", "CON", "PRN.txt", "AUX", "NUL", "COM1", "LPT9", ".", "..", "a/../b", "a/b.", "a/b ", "a*b", "C:/x", "a/\xe2\x82\xac", "a/\xc3"};
    for (uint32_t i = 0u; i < sizeof(bad_paths) / sizeof(bad_paths[0]); ++i) {
        char nb[64] = {0}; strncpy(nb, bad_paths[i], 63u);
        assert(fxi_res_card_path(pout, nb) == 0);
    }
    char okp[64] = "B:/dir/caf\xc3\xa9.txt/";
    assert(fxi_res_card_path(pout, okp) == 1);
    FxNamedBinding b_file = {.name = "card.files"};
    uint64_t fck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_file, &own, 3u, &fck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileRequest frq = {.mode = FX_FILE_READ_WRITE}; strcpy(frq.name, "test.bin");
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_OPEN}, .bytes = sizeof(frq)}; memcpy(q.data, &frq, sizeof(frq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK); uint64_t fh = a.value[0];
    frq = (FxFileRequest){.handle = fh, .bytes = 8u};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_READ}, .bytes = sizeof(frq)}; memcpy(q.data, &frq, sizeof(frq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_WRITE}, .bytes = sizeof(frq) + 8u};
    memcpy(q.data, &frq, sizeof(frq)); memcpy(q.data + sizeof(frq), "12345678", 8u);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileSeekRequest sk = {.handle = fh, .offset = 4, .whence = FX_SEEK_SET};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_SEEK}, .bytes = sizeof(sk)}; memcpy(q.data, &sk, sizeof(sk));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileBufferRequest fbr = {.file_handle = fh, .buffer_handle = b2, .offset = 0u, .bytes = 16u};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_READ_BUFFER}, .bytes = sizeof(fbr)}; memcpy(q.data, &fbr, sizeof(fbr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    q.arg[2] = FX_FILE_WRITE_BUFFER; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileModuleRequest fmr = {.handle = fh, .address = (uintptr_t)mod_mem, .bytes = 16u};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_READ_MODULE}, .bytes = sizeof(fmr)}; memcpy(q.data, &fmr, sizeof(fmr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    q.arg[2] = FX_FILE_WRITE_MODULE; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileRename rn = {.from = "a.txt", .to = "b.txt"};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_RENAME}, .bytes = sizeof(rn)}; memcpy(q.data, &rn, sizeof(rn));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFileRenameExt rne = {.from = "a.txt", .to = "b.txt"};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_RENAME_EXT}, .bytes = sizeof(rne)}; memcpy(q.data, &rne, sizeof(rne));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    FxFilePathRequest fpr = {.mode = FX_FILE_CREATE_EXCLUSIVE}; strcpy(fpr.name, "sub/ext.bin");
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_OPEN_EXT}, .bytes = sizeof(fpr)}; memcpy(q.data, &fpr, sizeof(fpr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK); uint64_t fh2 = a.value[0];
    /* Close fh & fh2 + directory open/next(x4)/close */
    frq = (FxFileRequest){.handle = fh};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_CLOSE}, .bytes = sizeof(frq)}; memcpy(q.data, &frq, sizeof(frq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    frq.handle = fh2; memcpy(q.data, &frq, sizeof(frq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_DIRECTORY_OPEN}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK); uint64_t dh = a.value[0];
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_DIRECTORY_NEXT, dh}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_EMPTY);
    q.arg[2] = FX_FILE_DIRECTORY_CLOSE;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_file, &own, 3u, &fck, &q, &a) == FX_OK);

    /* 4. rtos.mappings (base, root, ALL_ROOTS, rollback, LOCKED) */
    FxNamedBinding b_map = {.name = "rtos.mappings"};
    uint64_t mpck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_map, &own, 4u, &mpck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    /* Base map rejected when private_roots=1, succeeds when private_roots=0 */
    FxMappingRequest mpq = {.address = 0x10000000ULL, .physical = 0x40000000ULL, .bytes = 8192u, .attributes = 0x24u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_MAP}, .bytes = sizeof(mpq)}; memcpy(q.data, &mpq, sizeof(mpq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_STATE);
    g_mmu_ctx.private_roots = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK); uint64_t mh0 = a.value[0];
    FxMappingRequest trq = {.address = 0x10000000ULL};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_TRANSLATE}, .bytes = sizeof(trq)}; memcpy(q.data, &trq, sizeof(trq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK && a.value[0] == 0x40000000ULL);
    FxMappingRequest prq = {.handle = mh0, .attributes = 0x28u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_PROTECT}, .bytes = sizeof(prq)}; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    prq = (FxMappingRequest){.handle = mh0};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_RELEASE}, .bytes = sizeof(prq)}; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    q.arg[2] = FX_MAPPING_RECLAIM;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);

    /* Multi-root ALL_ROOTS: MAP failure rollback, then MAP OK -> PROTECT fail rollback -> PROTECT OK -> RECLAIM */
    g_mmu_ctx.private_roots = 1u;
    FxMappingRootRequest allq = {.mapping = {.address = 0x20000000ULL, .physical = 0x50000000ULL, .bytes = 8192u, .attributes = 0x24u}, .root = FX_MAPPING_ROOT_ALL};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_MAP_ROOT}, .bytes = sizeof(allq)}; memcpy(q.data, &allq, sizeof(allq));
    g_mmu_fail_root_idx = 1;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_IO);
    g_mmu_fail_root_idx = -1;
    /* Reclaim failed retained lease if any, then map fresh VA */
    if (a.value[0]) {
        FxMappingRequest rq = {.handle = a.value[0]};
        q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_RECLAIM}, .bytes = sizeof(rq)}; memcpy(q.data, &rq, sizeof(rq));
        assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    }
    allq.mapping.address = 0x21000000ULL;
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_MAP_ROOT}, .bytes = sizeof(allq)}; memcpy(q.data, &allq, sizeof(allq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK); uint64_t mh_all = a.value[0];
    prq = (FxMappingRequest){.handle = mh_all, .attributes = 0x28u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_PROTECT}, .bytes = sizeof(prq)}; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    g_mmu_protect_fail = 1;
    prq.attributes = 0x24u; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_IO);
    g_mmu_protect_fail = 0;
    prq = (FxMappingRequest){.handle = mh_all};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_RECLAIM}, .bytes = sizeof(prq)}; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);

    /* MAP_ROOT / TRANSLATE_ROOT / MAP_LOCKED / TRANSLATE_LOCKED */
    FxMappingRootRequest rreq = {.mapping = {.address = 0x22000000ULL, .physical = 0x52000000ULL, .bytes = 4096u, .attributes = 0x24u}, .root = 0u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_MAP_ROOT}, .bytes = sizeof(rreq)}; memcpy(q.data, &rreq, sizeof(rreq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK); uint64_t mhr = a.value[0];
    FxMappingRootRequest trr = {.mapping = {.address = 0x22000000ULL}, .root = 0u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_TRANSLATE_ROOT}, .bytes = sizeof(trr)}; memcpy(q.data, &trr, sizeof(trr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    FxMappingLockedRequest lrq = {.mapping = {.address = 0x23000000ULL, .physical = 0x53000000ULL, .bytes = 4096u, .attributes = 0x24u}, .writer_lock = (uintptr_t)fake_lock, .root = 1u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_MAP_LOCKED}, .bytes = sizeof(lrq)}; memcpy(q.data, &lrq, sizeof(lrq));
    g_spin_try_rc = -1009; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_BUSY); g_spin_try_rc = 0;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK); uint64_t mhl = a.value[0];
    FxMappingLockedRequest tlq = {.mapping = {.address = 0x23000000ULL}, .writer_lock = (uintptr_t)fake_lock, .root = 1u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_TRANSLATE_LOCKED}, .bytes = sizeof(tlq)}; memcpy(q.data, &tlq, sizeof(tlq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    prq = (FxMappingRequest){.handle = mhr}; q = (FxServiceRequest){.arg = {0, 0, FX_MAPPING_RECLAIM}, .bytes = sizeof(prq)}; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);
    prq.handle = mhl; memcpy(q.data, &prq, sizeof(prq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_map, &own, 4u, &mpck, &q, &a) == FX_OK);

    /* 5. rtos.events + fx_native_irq_mailbox */
    FxNamedBinding b_ev = {.name = "rtos.events"};
    uint64_t evck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_ev, &own, 5u, &evck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    FxEventRequest evr = {.bits = 1u};
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_CREATE}, .bytes = sizeof(evr)}; memcpy(q.data, &evr, sizeof(evr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK); uint64_t eh = a.value[0];
    evr = (FxEventRequest){.handle = eh, .bits = 0x2u};
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_SET}, .bytes = sizeof(evr)}; memcpy(q.data, &evr, sizeof(evr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    g_ev_is_irq = 1; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK); g_ev_is_irq = 0;
    q.arg[2] = FX_EVENT_POLL; evr.mode = 1u; memcpy(q.data, &evr, sizeof(evr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK && (a.value[0] & 3u) == 3u);
    q.arg[2] = FX_EVENT_CLEAR; evr.mode = 0u; memcpy(q.data, &evr, sizeof(evr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    evr = (FxEventRequest){.handle = eh};
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_EXPORT}, .bytes = sizeof(evr)}; memcpy(q.data, &evr, sizeof(evr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    q.arg[2] = FX_EVENT_RELEASE; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    q.arg[2] = FX_EVENT_RECLAIM; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 5u, &evck, &q, &a) == FX_OK);
    FxNativeIrqMailbox mb = {.abi = 1u, .bytes = sizeof(mb), .disable = (uintptr_t)m_irq_disable, .interrupt = 42};
    assert(fx_native_irq_mailbox(0u, 0u) == -17);
    assert(fx_native_irq_mailbox((uintptr_t)&mb, 0x1234u) == 0 && mb.notifications == 1u);

    /* 6. core.services (module_bus.c) */
    FxNamedBinding b_bus = {.name = "core.services"};
    uint64_t busck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_bus, &own, 6u, &busck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_QUERY}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    FxEndpointRequest epq = {.version = 1u}; strcpy(epq.name, "svc.echo");
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_PUBLISH}, .bytes = sizeof(epq)}; memcpy(q.data, &epq, sizeof(epq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK); uint64_t ept = a.value[0];
    q.arg[2] = FX_BUS_LOOKUP; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_ENUM, 0u}}; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    FxBusQueueRequest qr = {.endpoint = ept, .capacity = 16u};
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_RESERVE}, .bytes = sizeof(qr)}; memcpy(q.data, &qr, sizeof(qr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_CAPACITY, ept}}; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_CAPACITY, 0u}}; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    FxModuleMessage msg = {.endpoint = ept, .correlation = 77u, .bytes = 4u}; memcpy(msg.data, "PING", 4u);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_SEND}, .bytes = sizeof(msg)}; memcpy(q.data, &msg, sizeof(msg));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_POLL}, .bytes = sizeof(msg)}; memcpy(q.data, &msg, sizeof(msg));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    FxBusBulkMessage bmsg = {.endpoint = ept, .correlation = 88u, .buffer_handle = b2, .bytes = 16u};
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_SEND_BULK}, .bytes = sizeof(bmsg)}; memcpy(q.data, &bmsg, sizeof(bmsg));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_POLL_BULK}, .bytes = sizeof(bmsg)}; memcpy(q.data, &bmsg, sizeof(bmsg));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_BUS_REMOVE}, .bytes = sizeof(msg)}; memcpy(q.data, &msg, sizeof(msg));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_bus, &own, 6u, &busck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_bus, &own, 6u, &busck, NULL, NULL) == FX_OK);

    /* Reclaim b2, detach remaining resources, verify 0 leaked resource slots & destroy */
    mr = (FxMemoryRequest){.handle = b2};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_RECLAIM}, .bytes = sizeof(mr)}; memcpy(q.data, &mr, sizeof(mr));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_mem, &own, 2u, &mck, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_ev, &own, 5u, &evck, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_map, &own, 4u, &mpck, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_file, &own, 3u, &fck, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &b_mem, &own, 2u, &mck, NULL, NULL) == FX_OK);
    FxResState *rs = (FxResState *)own.native_resources;
    assert(rs != NULL);
    assert(fx_slot_pool_destroy(&rs->buffer) == FX_OK);
    assert(fx_slot_pool_destroy(&rs->file) == FX_OK);
    assert(fx_slot_pool_destroy(&rs->event) == FX_OK);
    assert(fx_slot_pool_destroy(&rs->mapping) == FX_OK);
    t13_free(rs);
    own.native_resources = NULL;
    assert(fx_platform_stop(&own, 0u) == FX_OK);
    fx_platform_destroy(&own);
    assert(fx_module_bus_destroy(&g_bus) == FX_OK);
    puts("TEST13_NATIVE_RESOURCES_CLOSURE_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_resources.c',
            ROOT / 'src/native_res_files.c',
            ROOT / 'src/native_res_mapping.c',
            ROOT / 'src/native_res_events.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/services.c',
            ROOT / 'src/module.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w4_t13_') as td_s:
            r = _build_and_run(Path(td_s), 't13_res_br', srcs, c_src)
            self.assertIn('TEST13_NATIVE_RESOURCES_CLOSURE_OK', r.stdout)

    def test_14_wave5_native_ui_ptp_branch_closure(self) -> None:
        """Exhaustive behavioral branch closure on native_visibility, native_text, native_title, native_menu, native_ptp."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_core_runtime.h"
#include "fenestra_native_display.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_text.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_visibility.h"
#include "fenestra_ptp.h"

/* ---- Core services v4 shim ---- */
static FxNativeDisplayProfile g_disp_prof;
static FxNativePtpProfile g_ptp_prof;
static FxPortServicesV4 g_svc;
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

/* ---- Mocks for native_visibility / native_text / native_title / native_menu ---- */
static void *g_cur_page;
static void *g_found_row;
static void *g_found_child;
static void *g_found_title;
static uint32_t g_active_calls, g_active_last;
static uint32_t g_disabled_calls, g_disabled_last;
static uint32_t g_set_text_calls, g_align_calls, g_rel_calls, g_dirty_calls;
static uint32_t g_count_rows_ret = 2u;
static uint32_t g_measure_ok = 1u;
static int16_t g_measure_w = 60, g_row_w = 200, g_val_w = 240;
static uint32_t g_row_draw_called;
static uint32_t g_empty_ret = 0u;
static FxResult g_restore_rc = FX_EMPTY;
static uint32_t g_dispatch_calls;

static void *m_current_page(void) { return g_cur_page; }
static void *m_row_lookup(uint32_t id, void *rows) { (void)id; (void)rows; return g_found_row; }
static void *m_child_lookup(void *row, uint32_t cid) { (void)row; (void)cid; return g_found_child; }
static void *m_title_lookup(uint32_t id, void *surf) { (void)id; (void)surf; return g_found_title; }
static void m_set_active(void *obj, uint32_t on) { (void)obj; ++g_active_calls; g_active_last = on; }
static uint32_t m_row_draw(void *row, void *prog) { (void)row; (void)prog; ++g_row_draw_called; return 77u; }
static uint32_t m_count_rows(void *pg, uint32_t tag) { (void)pg; (void)tag; return g_count_rows_ret; }
static void m_hi(void *pg, uint32_t i, uint32_t on) { (void)pg; (void)i; (void)on; }
static void m_v1(void *pg) { (void)pg; }
static void m_set_disabled(void *obj, uint32_t d) { (void)obj; ++g_disabled_calls; g_disabled_last = d; }
static void m_set_text(void *obj, uint32_t id, uint32_t src) { (void)obj; (void)id; (void)src; ++g_set_text_calls; }
static uint32_t m_release_text(void *obj) { (void)obj; ++g_rel_calls; return 1u; }
static void m_set_align(void *obj, uint32_t a) { (void)obj; (void)a; ++g_align_calls; }
static uint32_t m_measure(void *obj, int16_t dims[2]) {
    (void)obj;
    if (!g_measure_ok) return 0u;
    dims[0] = g_measure_w; dims[1] = 20;
    return 1u;
}
static void m_bounds(void *obj, int16_t b[4]) {
    b[0] = 0; b[1] = 0; b[2] = (obj == g_found_row) ? g_row_w : g_val_w; b[3] = 32;
}
static void m_mark_dirty(void *obj, uint32_t v) { (void)obj; (void)v; ++g_dirty_calls; }
static uint32_t m_dispatch(void *obj, void *clip, void *arg) { (void)obj; (void)clip; (void)arg; ++g_dispatch_calls; return 1u; }
static uint32_t m_device(uint32_t x) { return x; }
static void m_rect(uint32_t a, uint32_t b, uint32_t d, void *clip) { (void)a; (void)b; (void)d; memset(clip, 0, 8u); }
static uint32_t m_empty(const void *clip) { (void)clip; return g_empty_ret; }
static FxResult m_restore(const FxNativePage *pg) { (void)pg; return g_restore_rc; }
static uint32_t m_cb(void *p) { (void)p; return 1u; }

/* ---- Mocks for native_ptp.c ---- */
static FxPtp g_ptp;
static int g_ptp_present = 1, g_ptp_active_flag = 1;
static uint8_t g_ptp_buf[4096];
static uint32_t g_ptp_cap = 2048u;
static int g_ptp_null_buf = 0;
static uint8_t g_ptp_in_hdr[32];
static int g_ptp_null_in = 0;
static uint32_t g_last_resp_code, g_last_resp_mode, g_send_ret = 1u;
static uint32_t g_orig_lookup_calls, g_orig_sess_calls, g_orig_ops_calls, g_disc_calls;
static volatile uint32_t g_ptp_session_word = 1u;
static const uint8_t g_stock_ops[12] = {2, 0, 0, 0, 0x01, 0x10, 0x02, 0x10, 0, 0, 0, 0};

static FxPtp *p_state(void) { return g_ptp_present ? &g_ptp : NULL; }
static int p_active(void) { return g_ptp_active_flag; }
static uint8_t *p_payload(void) { return g_ptp_null_buf ? NULL : g_ptp_buf; }
static uint32_t p_capacity(void) { return g_ptp_cap; }
static const uint8_t *p_incoming(void) { return g_ptp_null_in ? NULL : g_ptp_in_hdr; }
static void p_response(const uint8_t *q, uint32_t code, uint32_t a, const void *b, uint32_t mode) {
    (void)q; (void)a; (void)b; g_last_resp_code = code; g_last_resp_mode = mode;
}
static uint32_t p_send(const uint8_t *q, const uint8_t *buf, uint32_t n, uint32_t ms) {
    (void)q; (void)buf; (void)n; (void)ms; return g_send_ret;
}
static const FxNativePtpDescriptor *p_orig_lookup(uint32_t op) { (void)op; ++g_orig_lookup_calls; return NULL; }
static void p_orig_sess(uint32_t s) { g_ptp_session_word = s; ++g_orig_sess_calls; }
static uint32_t p_orig_ops(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o; (void)c; (void)ops; ++g_orig_ops_calls; return 8u; }
static void p_disc(void) { ++g_disc_calls; }

static void test_visibility_and_reflow(void) {
    _Alignas(16) uint8_t arena[8192];
    memset(arena, 0, sizeof(arena));
    g_disp_prof.ram_begin = (uintptr_t)arena;
    g_disp_prof.ram_end = (uintptr_t)(arena + sizeof(arena));

    FxNativePage *pg = (FxNativePage *)(arena + 0x000u);
    FxNativeDescriptor *desc = (FxNativeDescriptor *)(arena + 0x200u);
    FxNativeRow *rows = (FxNativeRow *)(arena + 0x400u);
    uint8_t *row_obj = arena + 0x1000u;
    uint8_t *child_obj = arena + 0x1200u;
    uint8_t *content_obj = arena + 0x1400u;

    pg->content = (uintptr_t)content_obj;
    pg->descriptor = (uintptr_t)desc;
    desc->count = 2u;
    desc->rows = (uintptr_t)rows;
    rows[0].word[6] = 10u; rows[1].word[6] = 11u;
    *(uintptr_t *)(row_obj + 0x48u) = (uintptr_t)m_row_draw;
    row_obj[0x28u] = 1u;

    /* fx_native_row_draw_guard: NULL, inactive(+0x28=0), draw=0, draw!=0 */
    assert(fx_native_row_draw_guard(NULL, NULL, NULL) == 0u);
    row_obj[0x28u] = 0u;
    assert(fx_native_row_draw_guard(row_obj, NULL, NULL) == 1u);
    row_obj[0x28u] = 1u;
    *(uintptr_t *)(row_obj + 0x48u) = 0u;
    assert(fx_native_row_draw_guard(row_obj, NULL, NULL) == 0u);
    *(uintptr_t *)(row_obj + 0x48u) = (uintptr_t)m_row_draw;
    assert(fx_native_row_draw_guard(row_obj, NULL, NULL) == 77u && g_row_draw_called == 1u);

    FxNativeVisibilityProfile vp = {
        .current_page = (uintptr_t)m_current_page, .row_lookup = (uintptr_t)m_row_lookup,
        .set_active = (uintptr_t)m_set_active, .row_draw = (uintptr_t)m_row_draw,
        .child_lookup = (uintptr_t)m_child_lookup,
        .row_bytes = 0xc0u, .arrow_child = 1u, .value_child = 2u,
    };
    g_cur_page = pg; g_found_row = row_obj; g_found_child = child_obj;

    /* find_row guards: NULL prof, out-of-RAM page, each missing fn, small row_bytes, wrong current_page, bad content, bad row, wrong draw */
    assert(fx_native_row_visibility(NULL, pg, 10u, 1) == FX_ARGUMENT);
    FxNativePage stack_pg = {0};
    assert(fx_native_row_visibility(&vp, &stack_pg, 10u, 1) == FX_ARGUMENT);
    vp.current_page = 0u; assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.current_page = (uintptr_t)m_current_page;
    vp.row_lookup = 0u;   assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.row_lookup = (uintptr_t)m_row_lookup;
    vp.set_active = 0u;   assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.set_active = (uintptr_t)m_set_active;
    vp.row_draw = 0u;     assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.row_draw = (uintptr_t)m_row_draw;
    vp.row_bytes = 0x60u; assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.row_bytes = 0xc0u;

    g_cur_page = NULL; assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_STATE); g_cur_page = pg;
    pg->content = 0u;  assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_STATE); pg->content = (uintptr_t)content_obj;
    g_found_row = NULL; assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_STATE); g_found_row = row_obj;
    *(uintptr_t *)(row_obj + 0x48u) = 0x1234u;
    assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_STATE);
    *(uintptr_t *)(row_obj + 0x48u) = (uintptr_t)m_row_draw;

    /* Valid visibility: installs extended guard once, preserves existing guard, row_bytes < 0xb8, visible=0/1 */
    assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_OK && *(uintptr_t *)(row_obj + 0xb0u) == (uintptr_t)fx_native_row_draw_guard);
    assert(fx_native_row_visibility(&vp, pg, 10u, 0) == FX_OK && g_active_last == 0u);
    vp.row_bytes = 0x70u;
    assert(fx_native_row_visibility(&vp, pg, 10u, 1) == FX_OK && g_active_last == 1u);
    vp.row_bytes = 0xc0u;

    /* arrow & value_visibility guards + NULL child + out-of-RAM child + valid 0/1 */
    assert(fx_native_row_arrow(NULL, pg, 10u, 1) == FX_ARGUMENT);
    vp.child_lookup = 0u; assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_ARGUMENT);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.child_lookup = (uintptr_t)m_child_lookup;
    vp.arrow_child = 0u; assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.arrow_child = 1u;
    vp.value_child = 0u; assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_ARGUMENT); vp.value_child = 2u;
    g_found_row = NULL;
    assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_STATE);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_STATE);
    g_found_row = row_obj;
    g_found_child = NULL;
    assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_STATE);
    assert(fx_native_row_arrow(&vp, pg, 10u, 0) == FX_OK);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_STATE);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 0) == FX_OK);
    uint8_t bad_child[128] = {0};
    g_found_child = bad_child;
    assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_STATE);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_STATE);
    g_found_child = child_obj;
    assert(fx_native_row_arrow(&vp, pg, 10u, 1) == FX_OK && g_active_last == 1u);
    assert(fx_native_row_arrow(&vp, pg, 10u, 0) == FX_OK && g_active_last == 0u);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 1) == FX_OK && g_active_last == 1u);
    assert(fx_native_row_value_visibility(&vp, pg, 10u, 0) == FX_OK && g_active_last == 0u);

    /* fx_native_row_reflow: every guard + valid with/without prepare_viewport */
    FxNativeLayoutProfile lp = {
        .current_page = (uintptr_t)m_current_page, .count_rows = (uintptr_t)m_count_rows,
        .highlight = (uintptr_t)m_hi, .reset_check = (uintptr_t)m_hi,
        .repair_selection = (uintptr_t)m_v1, .place_rows = (uintptr_t)m_v1,
        .resize_canvas = (uintptr_t)m_v1, .scrollbar = (uintptr_t)m_v1,
        .prepare_viewport = (uintptr_t)m_v1,
    };
    assert(fx_native_row_reflow(NULL, pg) == FX_ARGUMENT);
    assert(fx_native_row_reflow(&lp, &stack_pg) == FX_ARGUMENT);
    lp.current_page = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.current_page = (uintptr_t)m_current_page;
    lp.count_rows = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.count_rows = (uintptr_t)m_count_rows;
    lp.highlight = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.highlight = (uintptr_t)m_hi;
    lp.reset_check = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.reset_check = (uintptr_t)m_hi;
    lp.repair_selection = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.repair_selection = (uintptr_t)m_v1;
    lp.place_rows = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.place_rows = (uintptr_t)m_v1;
    lp.resize_canvas = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.resize_canvas = (uintptr_t)m_v1;
    lp.scrollbar = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_ARGUMENT); lp.scrollbar = (uintptr_t)m_v1;

    g_cur_page = NULL; assert(fx_native_row_reflow(&lp, pg) == FX_STATE); g_cur_page = pg;
    pg->descriptor = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE); pg->descriptor = (uintptr_t)desc;
    desc->count = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE);
    desc->count = FX_NATIVE_ROWS + 1u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE);
    desc->count = 2u;
    pg->selected = 2u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE); pg->selected = 0u;
    desc->rows = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE); desc->rows = (uintptr_t)rows;
    g_count_rows_ret = 0u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE);
    g_count_rows_ret = 3u; assert(fx_native_row_reflow(&lp, pg) == FX_STATE);
    g_count_rows_ret = 2u;
    assert(fx_native_row_reflow(&lp, pg) == FX_OK && pg->count == 2u);
    lp.prepare_viewport = 0u;
    assert(fx_native_row_reflow(&lp, pg) == FX_OK);
}

static void test_text_and_title(void) {
    _Alignas(16) uint8_t arena[8192];
    memset(arena, 0, sizeof(arena));
    g_disp_prof.ram_begin = (uintptr_t)arena;
    g_disp_prof.ram_end = (uintptr_t)(arena + sizeof(arena));

    FxNativePage *pg = (FxNativePage *)(arena + 0x000u);
    FxNativeDescriptor *desc = (FxNativeDescriptor *)(arena + 0x200u);
    uint8_t *hdr = arena + 0x300u;
    uint8_t *surf = arena + 0x500u;
    uint8_t *content = arena + 0x700u;
    uint8_t *row = arena + 0x900u;
    uint8_t *val = arena + 0xb00u;
    uint8_t *title = arena + 0xd00u;

    pg->surface = (uintptr_t)surf;
    pg->content = (uintptr_t)content;
    pg->descriptor = (uintptr_t)desc;
    desc->header = (uintptr_t)hdr;
    uint32_t res_id = 0x5555u, title_id = 0x7777u;
    memcpy(hdr + 0x44u, &res_id, 4u);
    memcpy(hdr + 0x7cu, &title_id, 4u);
    uint32_t *tw = (uint32_t *)title;
    tw[0] = title_id; tw[2] = res_id; tw[3] = 2u;
    *(uintptr_t *)(title + 0x58u) = 0x1111u;

    g_cur_page = pg; g_found_title = title;
    FxNativeTitleProfile tp = {
        .current_page = (uintptr_t)m_current_page, .lookup = (uintptr_t)m_title_lookup,
        .release_text = (uintptr_t)m_release_text, .mark_dirty = (uintptr_t)m_mark_dirty,
        .destructor = 0x1111u, .modal_destructor = 0x2222u, .modal_id = 0x8888u,
    };
    void *out_t = NULL;
    assert(fx_native_title_object(NULL, pg, &out_t) == FX_ARGUMENT);
    assert(fx_native_title_object(&tp, pg, NULL) == FX_ARGUMENT);
    tp.current_page = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_ARGUMENT); tp.current_page = (uintptr_t)m_current_page;
    tp.lookup = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_ARGUMENT); tp.lookup = (uintptr_t)m_title_lookup;
    tp.release_text = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_ARGUMENT); tp.release_text = (uintptr_t)m_release_text;
    tp.mark_dirty = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_ARGUMENT); tp.mark_dirty = (uintptr_t)m_mark_dirty;
    tp.destructor = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_ARGUMENT); tp.destructor = 0x1111u;

    g_cur_page = NULL; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); g_cur_page = pg;
    pg->surface = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); pg->surface = (uintptr_t)surf;
    pg->descriptor = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); pg->descriptor = (uintptr_t)desc;
    desc->header = 0u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); desc->header = (uintptr_t)hdr;
    g_found_title = NULL; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); g_found_title = title;
    tw[0] = 1u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); tw[0] = title_id;
    tw[2] = 1u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); tw[2] = res_id;
    tw[3] = 1u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE); tw[3] = 2u;
    *(uintptr_t *)(title + 0x58u) = 0x9999u; assert(fx_native_title_object(&tp, pg, &out_t) == FX_STATE);
    *(uintptr_t *)(title + 0x58u) = 0x1111u;
    assert(fx_native_title_prepare(&tp, pg) == FX_OK);

    /* Modal title path: missing modal_id/modal_destructor -> FX_ARGUMENT; valid -> FX_OK */
    desc->flags = 8u;
    tp.modal_id = 0u; assert(fx_native_title_prepare(&tp, pg) == FX_ARGUMENT); tp.modal_id = 0x8888u;
    tp.modal_destructor = 0u; assert(fx_native_title_prepare(&tp, pg) == FX_ARGUMENT); tp.modal_destructor = 0x2222u;
    tw[0] = 0x8888u; *(uintptr_t *)(title + 0x58u) = 0x2222u;
    assert(fx_native_title_prepare(&tp, pg) == FX_OK);
    desc->flags = 0u;

    /* fx_native_text_prepare: all guards + value=0/!=0 + fitting + measure failure + width<=16 */
    FxNativeUi *ui = (FxNativeUi *)calloc(1u, sizeof(*ui));
    assert(ui != NULL);
    ui->row_base = 100u; ui->text_base = 200u;
    for (uint32_t i = 0u; i < 12u; ++i) { ui->labels[0][i] = (uint16_t)('A' + i); ui->values[0][i] = (uint16_t)('0' + i); }
    *(uintptr_t *)(row + 0x48u) = (uintptr_t)m_row_draw;
    uint32_t *rw = (uint32_t *)row;
    uint32_t lbl_id = ui->text_base + FX_NATIVE_UI_ROW_LABELS;
    rw[2] = lbl_id; rw[3] = 2u;
    g_found_row = row; g_found_child = val;

    FxNativeTextProfile xp = {
        .current_page = (uintptr_t)m_current_page, .row_lookup = (uintptr_t)m_row_lookup,
        .value_lookup = (uintptr_t)m_child_lookup, .set_disabled = (uintptr_t)m_set_disabled,
        .set_text = (uintptr_t)m_set_text, .release_text = (uintptr_t)m_release_text,
        .row_draw = (uintptr_t)m_row_draw, .value_child = 3u,
        .row_bytes = 0x80u, .value_bytes = 0x80u,
        .set_alignment = (uintptr_t)m_set_align, .measure = (uintptr_t)m_measure, .bounds = (uintptr_t)m_bounds,
    };
    assert(fx_native_text_prepare(NULL, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT);
    xp.current_page = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.current_page = (uintptr_t)m_current_page;
    xp.row_lookup = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.row_lookup = (uintptr_t)m_row_lookup;
    xp.value_lookup = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.value_lookup = (uintptr_t)m_child_lookup;
    xp.set_disabled = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.set_disabled = (uintptr_t)m_set_disabled;
    xp.set_text = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.set_text = (uintptr_t)m_set_text;
    xp.release_text = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.release_text = (uintptr_t)m_release_text;
    xp.set_alignment = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.set_alignment = (uintptr_t)m_set_align;
    xp.row_draw = 0u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.row_draw = (uintptr_t)m_row_draw;
    xp.row_bytes = 0x60u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.row_bytes = 0x80u;
    xp.value_bytes = 0x60u; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_ARGUMENT); xp.value_bytes = 0x80u;

    g_cur_page = NULL; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_STATE); g_cur_page = pg;
    g_found_row = NULL; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_STATE); g_found_row = row;
    g_found_child = NULL; assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_STATE); g_found_child = val;

    /* Valid with value + fitting + tight fit + measure fail + width<=16 + value=0 + non-matching words */
    g_measure_ok = 1u; g_measure_w = 50; g_val_w = 240;
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_OK);
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 0u, 0, ui) == FX_OK);
    g_measure_ok = 0u;
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) != FX_OK);
    g_measure_ok = 1u; g_val_w = 16; /* width == 0 <= 16 */
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_OK);
    rw[3] = 1u;
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_OK);
    rw[2] = 999u; rw[3] = 2u;
    assert(fx_native_text_prepare(&xp, pg, 100u, lbl_id, 300u, 1, ui) == FX_OK);
    free(ui);
}

static void test_native_menu_branches(void) {
    FxNativeEvent src_ev[FX_NATIVE_EVENTS];
    FxNativeEvent out_ev[FX_NATIVE_EVENTS];
    memset(src_ev, 0, sizeof(src_ev));
    src_ev[0].event = 0x1001u;
    src_ev[1].event = 0x1002u;
    src_ev[2].event = 0x2000u; /* back */
    src_ev[3].event = 0xffffu; /* terminal */
    const uint32_t sel[4] = {0x1001u, 0x1002u, 0x1003u, 0x1004u};

    assert(fx_native_menu_link(NULL, src_ev, 0xffffu, sel, (uintptr_t)m_cb, 1u) == FX_ARGUMENT);
    assert(fx_native_menu_link(out_ev, NULL, 0xffffu, sel, (uintptr_t)m_cb, 1u) == FX_ARGUMENT);
    assert(fx_native_menu_link(out_ev, src_ev, 0xffffu, NULL, (uintptr_t)m_cb, 1u) == FX_ARGUMENT);
    assert(fx_native_menu_link(out_ev, src_ev, 0xffffu, sel, 0u, 1u) == FX_ARGUMENT);
    assert(fx_native_menu_link(out_ev, src_ev, 0x9999u, sel, (uintptr_t)m_cb, 1u) == FX_INTEGRITY);
    assert(fx_native_menu_link(out_ev, src_ev, 0xffffu, sel, (uintptr_t)m_cb, 0x7001u) == FX_OK);
    assert(out_ev[0].next == 0x7001u && out_ev[1].next == 0x7001u);

    uint8_t src_hdr[340] = {0};
    uint32_t bg = 30u, tx = 31u;
    memcpy(src_hdr + 4u, &bg, 4u);
    memcpy(src_hdr + 72u, &tx, 4u);
    FxNativeDescriptor sdesc = {.flags = UINT32_C(0x80000008), .header = (uintptr_t)src_hdr, .count = 2u};
    FxNativePage spage = {.identity = 0x01000001u, .descriptor = (uintptr_t)&sdesc};
    FxNativeRow srows[2];
    memset(srows, 0, sizeof(srows));
    FxNativeMenuProfile mp = {
        .page = &spage, .row = &srows[0], .navigation = src_ev,
        .terminal = 0xffffu, .back_event = 0x2000u,
        .select_events = {0x1001u, 0x1002u, 0x1003u, 0x1004u}, .stay = 0u, .back = 0x7000u,
    };
    FxNativeEntry ents[2] = {
        {.text = 10u, .row = 1u, .submenu = 1u, .value = 1u, .action = (uintptr_t)m_cb, .next = 0x7002u},
        {.text = 11u, .row = 2u, .submenu = 0u, .value = 0u, .action = (uintptr_t)m_cb, .next = 0x7000u},
    };
    uintptr_t cbs[5] = {(uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb};
    FxNativeMenu *menu = (FxNativeMenu *)calloc(1u, sizeof(*menu));
    assert(menu != NULL);

    /* build_style argument & integrity guards */
    assert(fx_native_menu_build(NULL, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT);
    assert(fx_native_menu_build(menu, NULL, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT);
    assert(fx_native_menu_build(menu, &mp, 0u, 1u, ents, 2u, cbs) == FX_ARGUMENT);
    assert(fx_native_menu_build(menu, &mp, 70000u, 1u, ents, 2u, cbs) == FX_ARGUMENT);
    assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 0u, cbs) == FX_ARGUMENT);
    assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, FX_NATIVE_ROWS + 1u, cbs) == FX_ARGUMENT);
    mp.terminal = 0x9999u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_INTEGRITY); mp.terminal = 0xffffu;
    FxNativeDialogStyle bad_st = {0};
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_ARGUMENT);
    bad_st = (FxNativeDialogStyle){&sdesc, srows, 200u, 2u};
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_ARGUMENT);
    bad_st.header_bytes = sizeof(menu->header) + 1u;
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_ARGUMENT);
    bad_st.header_bytes = 272u; bad_st.row_count = 1u;
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_ARGUMENT);
    sdesc.header = 0u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT); sdesc.header = (uintptr_t)src_hdr;
    ents[0].submenu = 2u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT); ents[0].submenu = 1u;
    ents[0].value = 2u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT); ents[0].value = 1u;
    ents[0].action = 0u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT); ents[0].action = (uintptr_t)m_cb;
    cbs[4] = 0u; assert(fx_native_menu_build(menu, &mp, 0x7100u, 1u, ents, 2u, cbs) == FX_ARGUMENT); cbs[4] = (uintptr_t)m_cb;

    bad_st = (FxNativeDialogStyle){&sdesc, srows, 272u, 2u};
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_OK);
    assert(fx_native_menu_build_style(menu, &mp, 0x7100u, 1u, ents, 2u, cbs, &bad_st) == FX_BUSY);

    /* reader_layout: guards + compact <360 + normal >=360 + bad bg/text */
    assert(fx_native_menu_reader_layout(NULL, 640u, 480u) == FX_ARGUMENT);
    assert(fx_native_menu_reader_layout(menu, 200u, 480u) == FX_ARGUMENT);
    assert(fx_native_menu_reader_layout(menu, 640u, 200u) == FX_ARGUMENT);
    assert(fx_native_menu_reader_layout(menu, 40000u, 480u) == FX_ARGUMENT);
    assert(fx_native_menu_reader_layout(menu, 640u, 40000u) == FX_ARGUMENT);
    assert(fx_native_menu_reader_layout(menu, 320u, 320u) == FX_OK);
    assert(fx_native_menu_reader_layout(menu, 640u, 480u) == FX_OK);
    uint32_t bad_bg = 1u; memcpy(menu->header + 4u, &bad_bg, 4u);
    assert(fx_native_menu_reader_layout(menu, 640u, 480u) == FX_INTEGRITY);
    memcpy(menu->header + 4u, &bg, 4u);

    /* fx_native_menu_draw: non-modal (restore OK/IO/EMPTY, cycle, >64 chain, draw_pair NULLs, empty clip) + modal */
    FxNativeMenuDrawProfile dp = {
        .dirty = (uintptr_t)m_mark_dirty, .dispatch = (uintptr_t)m_dispatch,
        .device = (uintptr_t)m_device, .rectangle = (uintptr_t)m_rect,
        .empty = (uintptr_t)m_empty, .lookup = (uintptr_t)m_title_lookup,
        .modal_id = 5u, .restore = (uintptr_t)m_restore,
    };
    assert(fx_native_menu_draw(NULL, &menu->page) == FX_ARGUMENT);
    assert(fx_native_menu_draw(&dp, NULL) == FX_ARGUMENT);
    FxNativeDescriptor nonmodal_d = {.flags = 0u};
    FxNativePage p1 = {.descriptor = (uintptr_t)&nonmodal_d, .surface = 0x100u, .content = 0x200u};
    FxNativePage p2 = {.descriptor = (uintptr_t)&nonmodal_d, .previous = (uintptr_t)&p1, .surface = 0u, .content = 0x300u};
    g_restore_rc = FX_OK; assert(fx_native_menu_draw(&dp, &p2) == FX_OK);
    g_restore_rc = FX_IO; assert(fx_native_menu_draw(&dp, &p2) == FX_IO);
    g_restore_rc = FX_EMPTY; g_empty_ret = 0u;
    assert(fx_native_menu_draw(&dp, &p2) == FX_OK);
    g_empty_ret = 1u;
    assert(fx_native_menu_draw(&dp, &p2) == FX_OK);
    g_empty_ret = 0u;
    dp.dirty = 0u; assert(fx_native_menu_draw(&dp, &p2) == FX_ARGUMENT); dp.dirty = (uintptr_t)m_mark_dirty;
    p1.previous = (uintptr_t)&p2; /* cycle! */
    assert(fx_native_menu_draw(&dp, &p2) == FX_INTEGRITY);
    p1.previous = 0u;
    FxNativePage chain[65];
    memset(chain, 0, sizeof(chain));
    for (uint32_t i = 0u; i < 65u; ++i) {
        chain[i].descriptor = (uintptr_t)&nonmodal_d;
        if (i > 0u) chain[i].previous = (uintptr_t)&chain[i - 1u];
    }
    assert(fx_native_menu_draw(&dp, &chain[64]) == FX_INTEGRITY);

    /* Modal draw */
    uint8_t body[0x100] = {0};
    body[0xce] = 0xaa;
    menu->page.surface = (uintptr_t)body;
    menu->page.content = (uintptr_t)body;
    g_found_title = body;
    dp.lookup = 0u; assert(fx_native_menu_draw(&dp, &menu->page) == FX_ARGUMENT); dp.lookup = (uintptr_t)m_title_lookup;
    dp.modal_id = 0u; assert(fx_native_menu_draw(&dp, &menu->page) == FX_ARGUMENT); dp.modal_id = 5u;
    menu->page.surface = 0u; assert(fx_native_menu_draw(&dp, &menu->page) == FX_ARGUMENT); menu->page.surface = (uintptr_t)body;
    g_found_title = NULL; assert(fx_native_menu_draw(&dp, &menu->page) == FX_STATE); g_found_title = body;
    g_restore_rc = FX_OK; assert(fx_native_menu_draw(&dp, &menu->page) == FX_OK && body[0xce] == 0xaa);
    g_restore_rc = FX_IO; assert(fx_native_menu_draw(&dp, &menu->page) == FX_IO);
    g_restore_rc = FX_EMPTY; assert(fx_native_menu_draw(&dp, &menu->page) == FX_OK && body[0xce] == 0xaa);
    dp.restore = 0u; assert(fx_native_menu_draw(&dp, &menu->page) == FX_OK && body[0xce] == 0xaa);
    free(menu);
}

static void test_native_ptp_branches(void) {
    fx_ptp_init(&g_ptp);
    g_ptp_prof = (FxNativePtpProfile){
        .state = p_state, .active = p_active, .payload = p_payload, .capacity = p_capacity,
        .incoming = p_incoming, .response = p_response, .send = p_send,
        .original_lookup = p_orig_lookup, .original_session = p_orig_sess,
        .original_operations = p_orig_ops, .disconnect = p_disc,
        .session = &g_ptp_session_word, .operations = g_stock_ops,
        .operations_capacity = sizeof(g_stock_ops),
    };
    /* lookup all 4 + unknown */
    const FxNativePtpDescriptor *d_hi = fx_native_ptp_lookup(FX_PTP_HELLO);
    const FxNativePtpDescriptor *d_sub = fx_native_ptp_lookup(FX_PTP_SUBMIT);
    const FxNativePtpDescriptor *d_fet = fx_native_ptp_lookup(FX_PTP_FETCH);
    const FxNativePtpDescriptor *d_ctl = fx_native_ptp_lookup(FX_PTP_CONTROL);
    assert(d_hi && d_sub && d_fet && d_ctl);
    assert(fx_native_ptp_lookup(0x1001u) == NULL && g_orig_lookup_calls == 1u);

    /* session same vs changed */
    fx_native_ptp_session(1u); assert(g_disc_calls == 0u && g_orig_sess_calls == 1u);
    fx_native_ptp_session(2u); assert(g_disc_calls == 1u && g_orig_sess_calls == 2u);

    /* operations: mismatch ptr, inactive, disabled, too-small cap fallback, enabled success */
    uint8_t ops_out[64];
    uint8_t other_ops[12] = {0};
    assert(fx_native_ptp_operations(ops_out, sizeof(ops_out), other_ops) == 8u);
    g_ptp_active_flag = 0; assert(fx_native_ptp_operations(ops_out, sizeof(ops_out), g_stock_ops) == 8u); g_ptp_active_flag = 1;
    assert(fx_native_ptp_operations(ops_out, sizeof(ops_out), g_stock_ops) == 8u); /* disabled */
    fx_ptp_enable(&g_ptp, 1);
    assert(fx_native_ptp_operations(ops_out, 4u, g_stock_ops) == 8u); /* too small -> fallback */
    assert(fx_native_ptp_operations(ops_out, sizeof(ops_out), g_stock_ops) == 16u);

    /* buffer callback: normal, p==NULL, small cap, null buf */
    uint8_t *bp = NULL; uint32_t bn = 0u; uint8_t q[32] = {0};
    assert(d_sub->buffer(d_sub, q, &bp, &bn) == 1u && bp == g_ptp_buf && bn == FX_PTP_FRAME);
    g_ptp_present = 0; assert(d_sub->buffer(d_sub, q, &bp, &bn) == 1u); g_ptp_present = 1;
    g_ptp_cap = 100u; assert(d_sub->buffer(d_sub, q, &bp, &bn) == 0u); g_ptp_cap = 2048u;
    g_ptp_null_buf = 1; assert(d_sub->buffer(d_sub, q, &bp, &bn) == 0u); g_ptp_null_buf = 0;

    /* preflight failure + execute with p==NULL, payload==NULL, cap<FX_PTP_FRAME */
    assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x201du);
    fx_ptp_put32(q + 0u, 12u); q[4] = 1u; q[6] = (uint8_t)FX_PTP_HELLO; q[7] = (uint8_t)(FX_PTP_HELLO >> 8);
    g_ptp_present = 0; assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x2005u); g_ptp_present = 1;
    g_ptp_null_buf = 1; assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x2002u); g_ptp_null_buf = 0;
    g_ptp_cap = 64u; assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x2002u); g_ptp_cap = 2048u;

    /* HELLO send fail (0x2007) & send ok (0x2001) & disabled (0x2005) */
    g_send_ret = 0u; assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x2007u);
    g_send_ret = 1u; assert(d_hi->execute(d_hi, q) == 1u && g_last_resp_code == 0x2001u);
    uint64_t sess = fx_ptp_get64(g_ptp_buf + 8u);
    fx_ptp_enable(&g_ptp, 0); assert(d_hi->execute(d_hi, q) == 0u && g_last_resp_code == 0x2005u);
    fx_ptp_enable(&g_ptp, 1); assert(d_hi->execute(d_hi, q) == 1u);
    sess = fx_ptp_get64(g_ptp_buf + 8u);

    /* SUBMIT: incoming==NULL, total<12, total>12+limit, bad type/opcode/txid, bad payload -> 0x201d, valid -> 0x2001, busy -> 0x2019 */
    memset(q, 0, sizeof(q));
    fx_ptp_put32(q + 0u, 12u); q[4] = 1u; q[6] = (uint8_t)FX_PTP_SUBMIT; q[7] = (uint8_t)(FX_PTP_SUBMIT >> 8);
    fx_ptp_put32(q + 8u, 42u);
    g_ptp_null_in = 1; assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x2007u); g_ptp_null_in = 0;
    memset(g_ptp_in_hdr, 0, sizeof(g_ptp_in_hdr));
    fx_ptp_put32(g_ptp_in_hdr + 0u, 8u); assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x201du);
    fx_ptp_put32(g_ptp_in_hdr + 0u, 12u + FX_PTP_FRAME + 4u); assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x201du);
    fx_ptp_put32(g_ptp_in_hdr + 0u, 12u + FX_PTP_HEADER); g_ptp_in_hdr[4] = 1u; /* wrong container type */
    assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x201du);
    g_ptp_in_hdr[4] = 2u; g_ptp_in_hdr[6] = (uint8_t)FX_PTP_SUBMIT; g_ptp_in_hdr[7] = (uint8_t)(FX_PTP_SUBMIT >> 8);
    fx_ptp_put32(g_ptp_in_hdr + 8u, 99u); /* wrong txid */
    assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x201du);
    fx_ptp_put32(g_ptp_in_hdr + 8u, 42u);
    memset(g_ptp_buf, 0, FX_PTP_HEADER); /* bad FXP2 magic -> FX_PTP_ARGUMENT -> 0x201d */
    assert(d_sub->execute(d_sub, q) == 0u && g_last_resp_code == 0x201du);
    memcpy(g_ptp_buf, "FXP2", 4u); g_ptp_buf[4] = FX_PTP_VERSION; g_ptp_buf[6] = FX_PTP_ECHO;
    fx_ptp_put64(g_ptp_buf + 8u, sess); fx_ptp_put32(g_ptp_buf + 16u, 1u); fx_ptp_put32(g_ptp_buf + 20u, 0u);
    fx_ptp_put32(g_ptp_buf + 28u, fx_ptp_crc(g_ptp_buf, FX_PTP_HEADER));
    assert(d_sub->execute(d_sub, q) == 1u && g_last_resp_code == 0x2001u);

    /* CONTROL + FETCH (busy while queued, clamp maximum > limit) */
    memset(q, 0, sizeof(q));
    fx_ptp_put32(q + 0u, 28u); q[4] = 1u; q[6] = (uint8_t)FX_PTP_CONTROL; q[7] = (uint8_t)(FX_PTP_CONTROL >> 8);
    fx_ptp_put64(q + 12u, sess); fx_ptp_put32(q + 20u, 1u); fx_ptp_put32(q + 24u, FX_PTP_JOB_STATUS);
    assert(d_ctl->execute(d_ctl, q) == 1u && g_last_resp_code == 0x2001u);
    memset(q, 0, sizeof(q));
    fx_ptp_put32(q + 0u, 32u); q[4] = 1u; q[6] = (uint8_t)FX_PTP_FETCH; q[7] = (uint8_t)(FX_PTP_FETCH >> 8);
    fx_ptp_put64(q + 12u, sess); fx_ptp_put32(q + 20u, 1u); fx_ptp_put32(q + 24u, 0u); fx_ptp_put32(q + 28u, 999999u);
    assert(d_fet->execute(d_fet, q) == 0u && g_last_resp_code == 0x2019u); /* FX_PTP_BUSY */
}

int main(void) {
    g_svc.display_ui.display = &g_disp_prof;
    g_svc.comm.ptp = &g_ptp_prof;
    test_visibility_and_reflow();
    test_text_and_title();
    test_native_menu_branches();
    test_native_ptp_branches();
    puts("TEST14_WAVE5_NATIVE_UI_PTP_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_visibility.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/native_title.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_ptp.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/ptp_device_info.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w5_t14_') as td_s:
            r = _build_and_run(Path(td_s), 't14_ui_ptp_br', srcs, c_src, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('TEST14_WAVE5_NATIVE_UI_PTP_OK', r.stdout)

    def test_15_wave5_core_port_ext_platform_branch_closure(self) -> None:
        """Exhaustive behavioral branch closure on core_port, extensions_providers, platform, platform_bindings, native_res_events."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_boot_control.h"
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_events.h"
#include "fenestra_extensions.h"
#include "fenestra_irq.h"
#include "fenestra_load_sequence.h"
#include "fenestra_memory.h"
#include "fenestra_platform.h"
#include "fenestra_port_services.h"
#include "internal/extensions_internal.h"
#include "internal/native_resources_internal.h"
#include "internal/platform_internal.h"

/* ---- Core exports & runtime stubs for core_port.c (FX_UNIVERSAL_CORE=1) ---- */
static int g_dummy_export_a, g_dummy_export_b;
const FxCoreExport fx_core_exports[2] = {
    {UINT64_C(0x1000), &g_dummy_export_a},
    {UINT64_C(0x2000), &g_dummy_export_b},
};
const uint32_t fx_core_export_count = 2u;
static FxResult g_rt_init_rc = FX_OK;
static FxResult g_port_install_rc = FX_OK;
static FxResult g_port_attach_rc = FX_OK;
static FxResult g_protect_rx_rc = FX_OK;
static int g_alloc_fail = 0;

FxResult fx_core_runtime_init(const FxPortServicesV4 *svc) { (void)svc; return g_rt_init_rc; }
void fx_core_runtime_bind(FxCoreRuntime *rt, const FxPortServicesV4 *svc) { (void)rt; (void)svc; }
FxLoadTiming *fx_core_load_timing(void) { return NULL; }
const FxPortServicesV4 *fx_core_services(void) { return NULL; }
FxHookRegistry *fx_native_hooks(void) { return NULL; }
FxAccountState *fx_native_shared_accounts(void) { return NULL; }
FxCapacityRegistry *fx_native_capacity_registry(void) { return NULL; }
FxNativeMappingRegistry *fx_native_mappings(void) { return NULL; }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return NULL; }
FxNativeApps *fx_native_apps_domain(void) { return NULL; }
FxModuleBus *fx_native_module_bus(void) { return NULL; }
FxResult fx_schedule_resource(uint32_t op, FxPlatformOwner *o, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)op; (void)o; (void)ck; (void)q; (void)a; return FX_OK;
}
FxResult fx_machine_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_OK;
}
FxResult fx_hook_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_OK;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
extern char fx_core_boot_drive(void);

static FxResult stub_port_install(const FxCardPayloadBoot *b) { (void)b; return g_port_install_rc; }
static FxResult stub_port_attach(void) { return g_port_attach_rc; }
static uint64_t stub_port_dispatch(void *m, uint32_t s) { (void)m; (void)s; return 0u; }

/* ---- Core Port validation & IAT closure ---- */
static void fill_valid_port_img(uint8_t *buf, uint32_t *out_bytes, const uint8_t app[32], const uint8_t abi[32], int with_iat) {
    memset(buf, 0, 16384u);
    uint32_t rx = 4096u, rw_f = 64u, rw_m = 64u;
    FxCorePort hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = FX_CORE_PORT_MAGIC;
    hdr.abi = FX_CORE_PORT_ABI;
    hdr.header_bytes = (uint32_t)sizeof(FxCorePort);
    memcpy(hdr.application, app, 32u);
    memcpy(hdr.core_abi, abi, 32u);
    hdr.rx_bytes = rx;
    hdr.rw_file_bytes = rw_f;
    hdr.rw_mem_bytes = rw_m;
    hdr.install = 0x200u;
    hdr.attach = 0x204u;
    hdr.dispatch = 0x208u;
    hdr.services = 0x240u;
    FxPortServicesV4 svc;
    memset(&svc, 0, sizeof(svc));
    svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = (uint32_t)sizeof(svc);
    memcpy(buf + hdr.services, &svc, sizeof(svc));
    if (with_iat) {
        hdr.core_import_count = 1u;
        hdr.core_import_hashes_offset = 0x180u;
        hdr.core_iat_offset = rx;
        uint64_t h0 = UINT64_C(0x1000);
        memcpy(buf + hdr.core_import_hashes_offset, &h0, 8u);
    }
    uint32_t rel_off = rx + rw_f;
    hdr.reloc_offset = rel_off;
    hdr.reloc_count = 4u;
    uint32_t pb = (uint32_t)offsetof(FxCorePort, install);
    for (uint32_t i = 0u; i < 4u; ++i) {
        uint32_t ro = pb + i * 8u;
        memcpy(buf + rel_off + i * 4u, &ro, 4u);
    }
    uint32_t total = rel_off + 16u;
    memcpy(buf, &hdr, sizeof(hdr));
    hdr.crc32 = fx_core_port_crc32(buf, total);
    memcpy(buf, &hdr, sizeof(hdr));
    *out_bytes = total;
}

static void test_core_port_branches(void) {
    uint8_t abi[32], app[32], img[16384];
    fx_core_port_abi_digest(abi);
    memset(app, 0x5Au, sizeof(app));
    assert(fx_core_port_crc32(NULL, 1024u) == 0u);
    assert(fx_core_port_crc32(img, 8u) == 0u);

    uint32_t n = 0u;
    fill_valid_port_img(img, &n, app, abi, 1);
    assert(fx_core_port_validate(img, n, app, abi) == FX_OK);
    assert(fx_core_port_validate(NULL, n, app, abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(img, 16u, app, abi) == FX_ARGUMENT);
    assert(fx_core_port_validate(img, FX_CARD_READ_MAX + 1u, app, abi) == FX_ARGUMENT);

    /* Mutate every validation branch with recomputed CRC */
    FxCorePort h;
    #define RECRC_AND_CHECK(mut_stmt, exp_rc) do { \
        fill_valid_port_img(img, &n, app, abi, 1); \
        memcpy(&h, img, sizeof(h)); \
        mut_stmt; \
        memcpy(img, &h, sizeof(h)); \
        h.crc32 = fx_core_port_crc32(img, n); \
        memcpy(img, &h, sizeof(h)); \
        assert(fx_core_port_validate(img, n, app, abi) == (exp_rc)); \
    } while (0)

    /* Bad CRC (no recrc) */
    img[n - 1u] ^= 1u; assert(fx_core_port_validate(img, n, app, abi) == FX_INTEGRITY);
    RECRC_AND_CHECK(h.magic ^= 1u, FX_INTEGRITY);
    RECRC_AND_CHECK(h.abi = 99u, FX_INTEGRITY);
    RECRC_AND_CHECK(h.header_bytes = 12u, FX_INTEGRITY);
    RECRC_AND_CHECK(h.application[0] ^= 1u, FX_INTEGRITY);
    RECRC_AND_CHECK(h.core_abi[0] ^= 1u, FX_INTEGRITY);
    RECRC_AND_CHECK(h.rx_bytes = 2048u, FX_BOUNDS);
    RECRC_AND_CHECK(h.rx_bytes = 4100u, FX_BOUNDS);
    RECRC_AND_CHECK(h.rw_file_bytes = 3u, FX_BOUNDS);
    RECRC_AND_CHECK(h.rw_file_bytes = 128u, FX_BOUNDS);
    RECRC_AND_CHECK(h.rw_mem_bytes = FX_CARD_PIE_MAX_BYTES, FX_BOUNDS);
    RECRC_AND_CHECK(h.reloc_offset = 4096u, FX_BOUNDS);
    RECRC_AND_CHECK(h.reloc_count = 99u, FX_BOUNDS);
    RECRC_AND_CHECK(h.core_import_count = 70000u, FX_BOUNDS);
    RECRC_AND_CHECK(h.core_import_hashes_offset = 4u, FX_BOUNDS);
    RECRC_AND_CHECK(h.core_import_hashes_offset = 4096u, FX_BOUNDS);
    RECRC_AND_CHECK(h.core_iat_offset = 0x200u, FX_BOUNDS);
    RECRC_AND_CHECK(h.core_iat_offset = 4096u + 60u, FX_BOUNDS);
    RECRC_AND_CHECK(h.install = 0x201u, FX_BOUNDS);
    RECRC_AND_CHECK(h.attach = 0x10u, FX_BOUNDS);
    RECRC_AND_CHECK(h.dispatch = 4096u, FX_BOUNDS);
    RECRC_AND_CHECK(h.services = 0x204u, FX_BOUNDS);
    RECRC_AND_CHECK({ FxPortServicesV4 s = {0}; memcpy(img + h.services, &s, sizeof(s)); }, FX_INTEGRITY);
    RECRC_AND_CHECK({ FxPortServicesV4 s = {0}; s.abi = FX_PORT_SERVICES_ABI; s.bytes = (uint32_t)sizeof(s) - 4u; memcpy(img + h.services, &s, sizeof(s)); }, FX_INTEGRITY);
    RECRC_AND_CHECK({ FxPortServicesV4 s = {0}; s.abi = FX_PORT_SERVICES_ABI ^ 1u; s.bytes = (uint32_t)sizeof(s); memcpy(img + h.services, &s, sizeof(s)); }, FX_INTEGRITY);
    /* Bad relocs: misaligned, duplicate/unsorted, addend > total_mem, missing hdr slot */
    RECRC_AND_CHECK({ uint32_t bad = (uint32_t)offsetof(FxCorePort, install) + 4u; memcpy(img + h.reloc_offset, &bad, 4u); }, FX_INTEGRITY);
    RECRC_AND_CHECK({ uint32_t dup = (uint32_t)offsetof(FxCorePort, install); memcpy(img + h.reloc_offset + 4u, &dup, 4u); }, FX_INTEGRITY);
    RECRC_AND_CHECK(h.install = UINT64_C(0x10000000), FX_BOUNDS);
    RECRC_AND_CHECK({ uint32_t alt = 0x200u; memcpy(img + h.reloc_offset + 12u, &alt, 4u); }, FX_INTEGRITY);
    #undef RECRC_AND_CHECK

    /* IAT resolution branches: 0 imports, NULLs, unsorted exports, missing hash, valid */
    const void *iat[2] = {0};
    uint64_t hs[2] = {UINT64_C(0x1000), UINT64_C(0x2000)};
    assert(fx_core_port_resolve_iat(NULL, 0u, NULL, 0u, NULL) == FX_OK);
    assert(fx_core_port_resolve_iat(NULL, 2u, hs, 1u, iat) == FX_ARGUMENT);
    assert(fx_core_port_resolve_iat(fx_core_exports, 0u, hs, 1u, iat) == FX_ARGUMENT);
    assert(fx_core_port_resolve_iat(fx_core_exports, 2u, NULL, 1u, iat) == FX_ARGUMENT);
    assert(fx_core_port_resolve_iat(fx_core_exports, 2u, hs, 1u, NULL) == FX_ARGUMENT);
    FxCoreExport unsorted[2] = {{UINT64_C(0x2000), &g_dummy_export_a}, {UINT64_C(0x1000), &g_dummy_export_b}};
    assert(fx_core_port_resolve_iat(unsorted, 2u, hs, 1u, iat) == FX_INTEGRITY);
    uint64_t miss[1] = {UINT64_C(0x9999)};
    assert(fx_core_port_resolve_iat(fx_core_exports, 2u, miss, 1u, iat) == FX_CAPABILITY);
    assert(fx_core_port_resolve_iat(fx_core_exports, 2u, hs, 2u, iat) == FX_OK && iat[0] == &g_dummy_export_a && iat[1] == &g_dummy_export_b);

    /* fx_universal_core_start early guard branches */
    fx_universal_core_start(NULL);
    uint8_t ctrl_alias[64] = {0};
    FxCardPayloadBoot boot;
    memset(&boot, 0, sizeof(boot));
    boot.alias_address = (uintptr_t)ctrl_alias;
    boot.control_address = (uintptr_t)ctrl_alias;
    boot.bytes = (uint32_t)sizeof(boot);
    boot.abi = 999u; /* bad abi */
    fx_universal_core_start(&boot);
    boot.abi = FX_CARD_PAYLOAD_ABI;
    boot.arena_address = 3u; /* unaligned arena */
    fx_universal_core_start(&boot);
    boot.arena_address = 0u;
    boot.boot_drive = (uint32_t)'1'; /* invalid drive */
    fx_universal_core_start(&boot);
    /* AM016 (core_port.c:448 end > sizeof(path) - sizeof(".BIN") - 1u -> - 0u): 42-char target MUST record FX_BOUNDS without overflowing path[64]! */
    memset(ctrl_alias, 0, sizeof(ctrl_alias));
    boot.boot_drive = (uint32_t)'A';
    boot.loader_flags = FX_CARD_BOOT_FLAG_PIE_DDR;
    boot.protect_rx = (FxResult (*)(uintptr_t, uint32_t, uint32_t))(uintptr_t)0x1000u;
    boot.image_base = 0x50000000ULL;
    boot.image_rx_bytes = 4096u;
    boot.image_mem_bytes = 8192u;
    boot.io = (const FxCardBootIO *)(uintptr_t)0x1000u;
    boot.copy = (FxResult (*)(uint32_t, const void *, uint32_t))(uintptr_t)0x1000u;
    boot.application = app;
    boot.target = "012345678901234567890123456789012345678901"; /* 42 chars -> end == 59 > 58 -> FX_BOUNDS! */
    fx_universal_core_start(&boot);
    uint32_t b_err = 0u;
    memcpy(&b_err, ctrl_alias + 24u, 4u);
    assert(b_err == (uint32_t)FX_BOUNDS); /* kills AM016! */
    (void)fx_core_boot_drive();
    FxImageBounds ib;
    fx_core_image_bounds(&ib);
    (void)stub_port_install; (void)stub_port_attach; (void)stub_port_dispatch;
    (void)g_rt_init_rc; (void)g_port_install_rc; (void)g_port_attach_rc;
    (void)g_protect_rx_rc; (void)g_alloc_fail;
}

/* ---- Platform, Platform Bindings, Extensions Providers, Native Res Events ---- */
static void *m_mem_alloc(uint32_t sz, uint32_t fl) { (void)fl; return g_alloc_fail ? NULL : calloc(1u, sz); }
static void m_mem_free(void *p) { free(p); }
static void *m_idx_alloc(void *ctx, uint32_t sz) { (void)ctx; return g_alloc_fail ? NULL : calloc(1u, sz); }
static void m_idx_free(void *ctx, void *p) { (void)ctx; free(p); }
static FxResult g_res_rc = FX_OK;
static uint64_t g_res_cookie_on_err = 0u;
static FxResult m_plat_resource(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                                uint64_t tok, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH) { *ck = g_res_rc == FX_OK ? 0x123u : g_res_cookie_on_err; return g_res_rc; }
    if (op == FX_RESOURCE_DETACH) { if (g_res_rc == FX_OK) *ck = 0u; return g_res_rc; }
    return g_res_rc;
}
static FxResult m_plat_call(void *ctx, const FxNamedBinding *b, const uint64_t *in, uint64_t *out) {
    (void)ctx; (void)b; (void)in; *out = 42u; return FX_OK;
}
static FxResult m_plat_call_frame(void *ctx, const FxNamedBinding *b, FxNativeCallFrame *f) {
    (void)ctx; (void)b; f->result[0] = 7u; f->result[1] = 8u; return FX_OK;
}
static FxResult m_plat_read(void *ctx, uint64_t a, void *d, uint32_t n) { (void)ctx; (void)a; memset(d, 0x33, n); return FX_OK; }
static FxResult m_plat_write(void *ctx, uint64_t a, const void *d, uint32_t n) { (void)ctx; (void)a; (void)d; (void)n; return FX_OK; }

static FxResult g_prov_rc = FX_OK;
static uint32_t g_prov_reply_bytes = 4u;
static FxResult m_prov_cb(void *ctx, const FxProviderClient *c, uint64_t op, const void *d, uint32_t n, FxServiceReply *r) {
    (void)ctx; (void)c; (void)op; (void)d; (void)n;
    r->bytes = g_prov_reply_bytes;
    return g_prov_rc;
}
static int32_t g_ev_create_rc = 5, g_ev_del_rc = 0, g_ev_set_rc = 0, g_ev_wait_rc = 0;
static int32_t m_ev_create(const uint32_t *cfg) { (void)cfg; return g_ev_create_rc; }
static int32_t m_ev_del(int32_t id) { (void)id; return g_ev_del_rc; }
static int32_t m_ev_is_irq(void) { return 0; }
static int32_t m_ev_set(int32_t id, uint32_t b) { (void)id; (void)b; return g_ev_set_rc; }
static int32_t m_ev_clr(int32_t id, uint32_t b) { (void)id; (void)b; return g_ev_set_rc; }
__attribute__((aligned(4))) static int32_t m_ev_wait(int32_t id, uint32_t b, uint32_t m, uint32_t *o, int32_t t) {
    (void)id; (void)b; (void)m; (void)t; if (o) *o = 3u; return g_ev_wait_rc;
}
static int32_t m_irq_dis(int32_t n) { (void)n; return 0; }

static void test_platform_ext_events_branches(void) {
    FxNamedBinding binds[12] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mem_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_mem_free},
        {.name = "fn.u64",               .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .flags = FX_BIND_ESCAPE, .address = 0x1000u},
        {.name = "fn.aapcs",             .kind = FX_BIND_FUNCTION, .abi = FX_CALL_AAPCS64, .version = 1u, .address = 0x1004u},
        {.name = "tbl.rw",               .kind = FX_BIND_TABLE,    .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE, .bytes = 64u, .address = 0x2000u},
        {.name = "dev.one",              .kind = FX_BIND_DEVICE,   .abi = FX_CALL_BYTES, .version = 1u, .address = 0x3000u},
        {.name = "rtos.event.create",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_create},
        {.name = "rtos.event.delete",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_del},
        {.name = "rtos.context.is-irq",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_is_irq},
        {.name = "rtos.event.set",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_set},
        {.name = "rtos.event.set-irq",   .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_set},
        {.name = "rtos.event.clear-keep",.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_clr},
    };
    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI, .model = "ZR", .firmware = "C1.10",
        .bindings = binds, .count = 12u,
        .io = {
            .resource = m_plat_resource, .call = m_plat_call,
            .call_frame = m_plat_call_frame, .read = m_plat_read, .write = m_plat_write,
        },
    };

    /* fx_platform_init guards */
    FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(NULL, &plat, 1u, 1u, FX_SDK_CAPS) == FX_ARGUMENT);
    assert(fx_platform_init(&own, NULL, 1u, 1u, FX_SDK_CAPS) == FX_ARGUMENT);
    assert(fx_platform_init(&own, &plat, 0u, 1u, FX_SDK_CAPS) == FX_ARGUMENT);
    assert(fx_platform_init(&own, &plat, 70000u, 1u, FX_SDK_CAPS) == FX_ARGUMENT);
    assert(fx_platform_init(&own, &plat, 1u, 0u, FX_SDK_CAPS) == FX_ARGUMENT);
    FxNamedBinding dup_b[2] = {binds[0], binds[0]};
    FxPlatform bad_p = plat; bad_p.bindings = dup_b; bad_p.count = 2u;
    assert(fx_platform_init(&own, &bad_p, 1u, 1u, FX_SDK_CAPS) == FX_INTEGRITY);
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_BUSY);

    /* fx_platform_bind_module + module_range + module_transfer guards */
    FxModule mod; memset(&mod, 0, sizeof(mod));
    uint8_t mod_img[4096] = {0};
    assert(fx_platform_bind_module(NULL, &mod, mod_img, sizeof(mod_img)) == FX_ARGUMENT);
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_ARGUMENT);
    mod.prepared = 1u; mod.bytes = 4096u; mod.entry_abi = 1u; mod.segment_count = 2u;
    mod.segments[0] = (FxSegment){.image_offset = 0u, .memory_bytes = 2048u, .flags = FX_READ | FX_WRITE};
    mod.segments[1] = (FxSegment){.image_offset = 1024u, .memory_bytes = 1024u, .flags = FX_READ}; /* overlap! */
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_BOUNDS);
    mod.segments[1] = (FxSegment){.image_offset = 2048u, .memory_bytes = 2048u, .flags = FX_READ | FX_WRITE | FX_EXECUTE}; /* W^X! */
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_BOUNDS);
    mod.segments[1] = (FxSegment){.image_offset = 2048u, .memory_bytes = 2048u, .flags = FX_READ | FX_EXECUTE};
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_OK);
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_STATE); /* already bound */
    uint8_t xbuf[16] = {1, 2, 3, 4};
    assert(fx_platform_module_transfer(&own, (uintptr_t)mod_img, NULL, 4u, 0u) == FX_ARGUMENT);
    assert(fx_platform_module_range(&own, (uintptr_t)mod_img, 0u, 0u) == FX_ARGUMENT);
    assert(fx_platform_module_range(&own, (uintptr_t)mod_img, 4u, 2u) == FX_ARGUMENT);
    assert(fx_platform_module_range(&own, (uintptr_t)mod_img - 4u, 4u, 0u) == FX_BOUNDS);
    assert(fx_platform_module_transfer(&own, (uintptr_t)mod_img + 2048u, xbuf, 4u, 1u) == FX_BOUNDS); /* RO exec write */
    assert(fx_platform_module_transfer(&own, (uintptr_t)mod_img, xbuf, 4u, 1u) == FX_OK);
    assert(fx_platform_module_transfer(&own, (uintptr_t)mod_img + 2044u, xbuf, 8u, 0u) == FX_OK); /* cross-segment read */

    /* fx_platform_retain_context + lifecycle SCHEDULE/CONFIGURE/QUERY/FINISH branches */
    FxProviderContext pc1 = {.name = "p1", .context = &mod_img[0]};
    assert(fx_platform_retain_context(NULL, &pc1) == FX_ARGUMENT);
    assert(fx_platform_retain_context(&own, &pc1) == FX_OK);
    assert(fx_platform_retain_context(&own, &pc1) == FX_STATE); /* duplicate */

    FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_platform_dispatch(NULL, &q, &a) == FX_ARGUMENT);
    q.operation = 999u; assert(fx_platform_dispatch(&own, &q, &a) == FX_CAPABILITY);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_QUERY, 1u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_SCHEDULE, 1u}}; /* below min */
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_SCHEDULE, 0u, 999999u}}; /* above max */
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_SCHEDULE, FX_MODULE_PERIOD_MIN, FX_MODULE_BUDGET_MIN}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, 0u, 0u, 0u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, FX_MODULE_APP, FX_MODULE_PERIOD_MIN, FX_MODULE_BUDGET_MIN}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* platform_bindings.c branches: INFO, CAPACITY, ENUM, DECLARE (invalid + valid), OPEN/DESCRIBE/COPY/WRITE/CALL/CLOSE */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_INFO}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CAPACITY}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_ENUMERATE, 999u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_EMPTY);
    for (uint32_t i = 0u; i < 6u; ++i) {
        q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_ENUMERATE, i}};
        assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    }
    FxBindingInfo decl = {.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x5000u};
    strcpy(decl.name, "dyn.fn");
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_DECLARE}, .bytes = sizeof(decl)};
    memcpy(q.data, &decl, sizeof(decl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE); /* duplicate */
    decl.address = 0x5001u; strcpy(decl.name, "dyn.bad"); memcpy(q.data, &decl, sizeof(decl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    decl.kind = FX_BIND_DEVICE; decl.address = 0x5004u; memcpy(q.data, &decl, sizeof(decl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_CAPABILITY);
    decl.kind = FX_BIND_TABLE; decl.abi = FX_CALL_BYTES; decl.bytes = 0u; memcpy(q.data, &decl, sizeof(decl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);

    /* Open, describe, table copy/write bounds & ok, call u64 & aapcs64, device attach err w/ cookie & without, close */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u};
    memset(q.data, 0, 64u); strcpy((char *)q.data, "tbl.rw");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tbl_tok = a.value[0];
    assert(fx_platform_open_binding(&own, tbl_tok) != NULL);
    /* Reopen existing returns same token */
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == tbl_tok);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_DESCRIBE, tbl_tok}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_COPY, tbl_tok, 0u, 8u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == 8u);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_COPY, tbl_tok, 60u, 8u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_BOUNDS);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_STORE, tbl_tok, 0u, 4u}, .bytes = 4u};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_STORE, tbl_tok, 0u, 4u}, .bytes = 8u};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CLOSE, tbl_tok}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    /* native_call.c guards: fx_native_call_frame_check & fx_native_call_ext_check */
    FxNativeCallFrame ncf = {.abi = 1u, .bytes = sizeof(ncf)};
    assert(fx_native_call_frame_check(NULL) == FX_ARGUMENT);
    ncf.abi = 2u; assert(fx_native_call_frame_check(&ncf) == FX_ARGUMENT); ncf.abi = 1u;
    ncf.bytes = 4u; assert(fx_native_call_frame_check(&ncf) == FX_ARGUMENT); ncf.bytes = sizeof(ncf);
    ncf.flags = 2u; assert(fx_native_call_frame_check(&ncf) == FX_ARGUMENT); ncf.flags = 0u;
    ncf.reserved = 1u; assert(fx_native_call_frame_check(&ncf) == FX_ARGUMENT); ncf.reserved = 0u;
    ncf.stack_bytes = 8u; assert(fx_native_call_frame_check(&ncf) == FX_BOUNDS);
    ncf.stack_bytes = FX_NATIVE_STACK_BYTES + 16u; assert(fx_native_call_frame_check(&ncf) == FX_BOUNDS);
    ncf.stack_bytes = 0u;
    assert(fx_native_call_ext_check(NULL, NULL, 0u) == FX_ARGUMENT);
    assert(fx_native_call_ext_check(&ncf, NULL, 16u) == FX_BOUNDS);
    uint8_t estk[32] = {0};
    assert(fx_native_call_ext_check(&ncf, estk, 8u) == FX_BOUNDS);
    assert(fx_native_call_ext_check(&ncf, estk, FX_NATIVE_EXT_STACK_MAX + 16u) == FX_BOUNDS);
    assert(fx_native_call_ext_check(&ncf, estk, 16u) == FX_OK);
    assert(fx_native_call_ext_check(&ncf, NULL, 0u) == FX_OK);

    /* Open fn.u64 & fn.aapcs -> prepare/invoke native */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u};
    memset(q.data, 0, 64u); strcpy((char *)q.data, "fn.u64");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK); uint64_t fu_tok = a.value[0];
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_DESCRIBE, fu_tok}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == 24u); /* ESCAPE address exposed */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CALL, fu_tok}, .bytes = 64u};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 42u);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u};
    memset(q.data, 0, 64u); strcpy((char *)q.data, "fn.aapcs");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK); uint64_t fa_tok = a.value[0];
    FxNativeCallFrame cf = {.abi = 1u, .bytes = sizeof(cf)};
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CALL, fa_tok}, .bytes = sizeof(cf)};
    memcpy(q.data, &cf, sizeof(cf));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 7u && a.value[1] == 8u);
    uint64_t nres[2] = {0};
    assert(fx_platform_invoke_native(NULL, &binds[2], q.data, 64u, nres) == FX_ARGUMENT);

    /* Device open failure (cookie=0 release, then cookie!=0 pinned uncertain -> reopen FX_STATE, close) */
    g_res_rc = FX_IO; g_res_cookie_on_err = 0u;
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN}, .bytes = 64u};
    memset(q.data, 0, 64u); strcpy((char *)q.data, "dev.one");
    assert(fx_platform_dispatch(&own, &q, &a) == FX_IO);
    g_res_cookie_on_err = 0x555u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_IO); uint64_t dev_tok = a.value[0];
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE); /* reopen pinned uncertain */
    assert(fx_platform_dispatch(&own, &(FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CLOSE, dev_tok}}, &a) == FX_IO);
    g_res_rc = FX_OK;
    assert(fx_platform_dispatch(&own, &(FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_CLOSE, dev_tok}}, &a) == FX_OK);

    /* extensions_providers.c: publish, duplicate, lookup mismatches, remove, slot reuse, call bounds/stale, enum, query, locks */
    FxExtensionDomain dom;
    memset(&dom, 0, sizeof(dom));
    dom.memory = (FxIndexMemory){NULL, m_idx_alloc, m_idx_free};
    dom.budget = 65536u;
    FxNamedBinding b_prov = {.name = "core.providers", .kind = FX_BIND_DEVICE, .abi = FX_CALL_BYTES, .version = 1u};
    FxProviderDeclaration pd = {.name = "ext.alpha", .version = 2u, .features = 3u, .call = m_prov_cb};
    uint64_t pt1 = 0u, pt2 = 0u;
    assert(fx_provider_publish(NULL, &own, &pd, &pt1) == FX_ARGUMENT);
    assert(fx_provider_publish(&dom, &own, &pd, &pt1) == FX_OK && pt1 != 0u);
    assert(fx_provider_publish(&dom, &own, &pd, &pt2) == FX_BUSY); /* duplicate active */
    atomic_store(&dom.lock, 1u);
    assert(fx_provider_publish(&dom, &own, &pd, &pt2) == FX_BUSY);
    assert(fx_provider_remove(&dom, &own, pt1) == FX_BUSY);
    atomic_store(&dom.lock, 0u);

    FxProviderLookup lk = {.name = "ext.alpha", .minimum = 2u, .maximum = 3u, .features = 1u};
    FxProviderInfo pinfo = {0};
    assert(fx_provider_lookup(NULL, &lk, &pinfo) == FX_ARGUMENT);
    lk.maximum = 1u; assert(fx_provider_lookup(&dom, &lk, &pinfo) == FX_ARGUMENT); lk.maximum = 3u;
    lk.features = 0x80u; assert(fx_provider_lookup(&dom, &lk, &pinfo) == FX_EMPTY); lk.features = 1u;
    assert(fx_provider_lookup(&dom, &lk, &pinfo) == FX_OK && pinfo.token == pt1);

    /* Call: valid, reply->bytes > FX_SERVICE_BYTES -> FX_BOUNDS, bad args, stale */
    assert(fx_provider_call(NULL, &own, pt1, 1u, NULL, 0u, &a) == FX_ARGUMENT);
    assert(fx_provider_call(&dom, &own, pt1, 1u, NULL, 4u, &a) == FX_ARGUMENT);
    g_prov_reply_bytes = 4u; assert(fx_provider_call(&dom, &own, pt1, 1u, NULL, 0u, &a) == FX_OK);
    g_prov_reply_bytes = FX_SERVICE_BYTES + 1u; assert(fx_provider_call(&dom, &own, pt1, 1u, NULL, 0u, &a) == FX_BOUNDS);
    assert(fx_provider_call(&dom, &own, 99999u, 1u, NULL, 0u, &a) == FX_STALE);

    /* Remove & reuse slot */
    assert(fx_provider_remove(NULL, &own, pt1) == FX_ARGUMENT);
    assert(fx_provider_remove(&dom, &own, 99999u) == FX_STALE);
    assert(fx_provider_remove(&dom, &own, pt1) == FX_OK);
    assert(fx_provider_call(&dom, &own, pt1, 1u, NULL, 0u, &a) == FX_STALE);
    assert(fx_provider_publish(&dom, &own, &pd, &pt2) == FX_OK && pt2 > pt1); /* reuses slot! */

    /* Provider resource dispatch: QUERY, ENUM, LOOKUP, CALL, REMOVE, unknown */
    uint64_t eck = 0u;
    assert(fx_extensions_resource(&dom, FX_RESOURCE_ATTACH, &b_prov, &own, 1u, &eck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_QUERY}};
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_ENUM, 0u}};
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_ENUM, pt2}};
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_EMPTY);
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_LOOKUP}, .bytes = sizeof(lk)}; memcpy(q.data, &lk, sizeof(lk));
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_OK);
    FxProviderRequest pr = {.token = pt2, .operation = 1u};
    g_prov_reply_bytes = 4u;
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_CALL}, .bytes = sizeof(pr)}; memcpy(q.data, &pr, sizeof(pr));
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_PROVIDER_REMOVE, pt2}};
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, 999u}};
    assert(fx_extensions_resource(&dom, FX_RESOURCE_CALL, &b_prov, &own, 1u, &eck, &q, &a) == FX_ARGUMENT);
    assert(fx_extensions_resource(&dom, FX_RESOURCE_DETACH, &b_prov, &own, 1u, &eck, NULL, NULL) == FX_OK);

    /* native_res_events.c error & edge branches (missing rtos.event.wait, create<=0, delete error->uncertain, mailbox guards) */
    FxNativeIrqMailbox mb = {0};
    assert(fx_native_irq_mailbox((uintptr_t)&mb, 0u) == -17);
    mb.abi = 1u; mb.bytes = sizeof(mb);
    assert(fx_native_irq_mailbox((uintptr_t)&mb, 0u) == -17); /* !disable */
    mb.disable = (uintptr_t)m_irq_dis;
    assert(fx_native_irq_mailbox((uintptr_t)&mb, 0x10u) == 0);

    FxNamedBinding b_ev = {.name = "rtos.events"};
    uint64_t evck = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &b_ev, &own, 9u, &evck, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_QUERY, 1u}};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    FxEventRequest er = {.handle = 1u};
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_CREATE}, .bytes = sizeof(er)}; memcpy(q.data, &er, sizeof(er));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT); /* handle!=0 */
    er.handle = 0u; memcpy(q.data, &er, sizeof(er));
    /* rtos.event.wait is NOT in binds[0..11] yet -> FX_CAPABILITY! */
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_CAPABILITY);
    /* Declare rtos.event.wait dynamically so CREATE works */
    FxBindingInfo evw = {.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_ev_wait};
    strcpy(evw.name, "rtos.event.wait");
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_DECLARE}, .bytes = sizeof(evw)};
    memcpy(q.data, &evw, sizeof(evw));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    g_ev_create_rc = -50;
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_CREATE}, .bytes = sizeof(er)}; memcpy(q.data, &er, sizeof(er));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_EMPTY);
    g_ev_create_rc = 0;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_IO);
    g_ev_create_rc = 7;
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_OK);
    uint64_t eh = a.value[0];
    er = (FxEventRequest){.handle = eh, .mode = 1u};
    q = (FxServiceRequest){.arg = {0, 0, FX_EVENT_SET}, .bytes = sizeof(er)}; memcpy(q.data, &er, sizeof(er));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    q.arg[2] = FX_EVENT_CLEAR; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    q.arg[2] = FX_EVENT_RELEASE; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    q.arg[2] = FX_EVENT_RECLAIM; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    q.arg[2] = 999u; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_ARGUMENT);
    /* Delete failure -> uncertain -> subsequent reclaim returns FX_IO */
    er.mode = 0u; memcpy(q.data, &er, sizeof(er));
    g_ev_del_rc = -1;
    q.arg[2] = FX_EVENT_RELEASE; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_IO);
    q.arg[2] = FX_EVENT_SET; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_STALE);
    q.arg[2] = FX_EVENT_RECLAIM; assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &b_ev, &own, 9u, &evck, &q, &a) == FX_IO);
    g_ev_del_rc = 0;

    /* Finish app lifecycle */
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_FINISH}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);

    FxResState *rs = (FxResState *)own.native_resources;
    if (rs) {
        (void)fx_slot_pool_release(&rs->event, eh);
        assert(fx_slot_pool_destroy(&rs->buffer) == FX_OK);
        assert(fx_slot_pool_destroy(&rs->file) == FX_OK);
        assert(fx_slot_pool_destroy(&rs->event) == FX_OK);
        assert(fx_slot_pool_destroy(&rs->mapping) == FX_OK);
        free(rs);
        own.native_resources = NULL;
    }
    fx_platform_destroy(&own);
    (void)fx_extensions_stop(&own);
    for (Provider *p = dom.providers; p; ) { Provider *nx = p->next; free(p); p = nx; }
    for (Client *c = atomic_load(&dom.clients); c; ) { Client *nx = c->next; free(c); c = nx; }
}

int main(void) {
    test_core_port_branches();
    test_platform_ext_events_branches();
    puts("TEST15_WAVE5_CORE_PORT_EXT_PLAT_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/core_port.c',
            ROOT / 'src/card_payload.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/services.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/module.c',
            ROOT / 'src/native_res_events.c',
            ROOT / 'src/native_resources.c',
            ROOT / 'src/native_res_files.c',
            ROOT / 'src/native_res_mapping.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w5_t15_') as td_s:
            r = _build_and_run(Path(td_s), 't15_core_ext_br', srcs, c_src, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('TEST15_WAVE5_CORE_PORT_EXT_PLAT_OK', r.stdout)

    def test_16_wave5_ui_doc_snapshot_core_runtime_branch_closure(self) -> None:
        """Exhaustive behavioral branch closure on ui_document.c, platform_ui_snapshot.c, and core_runtime.c."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_core_runtime.h"
#include "fenestra_memory.h"
#include "fenestra_platform.h"
#include "fenestra_port_services.h"
#include "fenestra_ui_document.h"
#include "internal/platform_internal.h"

/* ---- Core runtime board/callback allocator mocks ---- */
static int g_alloc_fail = 0, g_bus_race = 0, g_free_cnt = 0;
static void *m_alloc(uint32_t sz, uint32_t fl) {
    (void)fl;
    if (g_bus_race && sz == (uint32_t)sizeof(FxModuleBus)) {
        g_bus_race = 0;
        (void)fx_core_module_bus(); /* inner call wins CAS -> outer call loses CAS & MUST call svc_free! (kills AM030!) */
    }
    return g_alloc_fail ? NULL : calloc(1u, sz ? sz : 1u);
}
static void m_free(void *p) { if (p) ++g_free_cnt; free(p); }
static FxResult m_call(void *ctx, const FxNamedBinding *b, const uint64_t *args, uint64_t *out) {
    (void)ctx;
    if (!strcmp(b->name, "rtos.memory.allocate")) {
        void *p = m_alloc((uint32_t)args[0], (uint32_t)args[1]);
        *out = (uintptr_t)p;
        return p ? FX_OK : FX_BUDGET;
    }
    if (!strcmp(b->name, "rtos.memory.release")) {
        m_free((void *)(uintptr_t)args[0]);
        *out = 0u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}

static void test_core_runtime_branches(void) {
    FxPortBoardProfile brd;
    memset(&brd, 0, sizeof(brd));
    brd.heap_allocate = (uintptr_t)m_alloc;
    brd.heap_release = (uintptr_t)m_free;
    FxPortServicesV4 svc;
    memset(&svc, 0, sizeof(svc));
    svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = (uint32_t)sizeof(svc);
    svc.board = &brd;

    /* Invalid services guards */
    assert(fx_core_runtime_init(NULL) == FX_ARGUMENT);
    svc.abi = 1u; assert(fx_core_runtime_init(&svc) == FX_ARGUMENT); svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = 8u; assert(fx_core_runtime_init(&svc) == FX_ARGUMENT); svc.bytes = (uint32_t)sizeof(svc);
    svc.board = NULL; assert(fx_core_runtime_init(&svc) == FX_ARGUMENT); svc.board = &brd;

    /* Alloc fail -> FX_BUDGET; board heap path -> FX_OK */
    g_alloc_fail = 1;
    assert(fx_core_runtime_init(&svc) == FX_BUDGET);
    g_alloc_fail = 0;
    int owned = 0;
    FxCoreRuntime *rt = fx_core_runtime_acquire(&svc, &owned);
    assert(rt != NULL && owned == 1);
    assert(fx_core_runtime() == rt && fx_core_services() == &svc);
    assert(fx_core_runtime_ensure(&svc) == rt);
    assert(fx_core_runtime_bytes() > 0u);
    assert(fx_core_subsys(NULL, FX_CORE_SUB_COUNT) == NULL);
    assert(fx_core_menu() != NULL && fx_core_wonder() != NULL && fx_core_hooks() != NULL);
    assert(fx_core_nor_redirect() != NULL && fx_core_nor_cpu() != NULL && fx_core_scene_layers() != NULL);
    assert(fx_core_mappings() != NULL && fx_core_ui_dispatch() != NULL && fx_core_ui_space() != NULL);
    assert(fx_core_apps_storage() != NULL);

    /* Core object create/destroy helpers (both board heap and callback heap) */
    FxNvmVirtualStore *nvm = fx_core_nvm_create(); assert(nvm != NULL); fx_core_nvm_destroy(nvm);
    FxNativeMenu *mn = fx_core_menu_create(); assert(mn != NULL); fx_core_menu_destroy(mn);
    FxNativeUi *nui = fx_core_ui_create(); assert(nui != NULL); fx_core_ui_destroy(nui);
    FxObservation *obs = fx_core_observation_create(); assert(obs != NULL); fx_core_observation_destroy(obs);
    FxPlatformOwner *own = fx_core_owner_create(NULL, 1u, 1u, 0u); assert(own != NULL); fx_core_owner_destroy(own);
    fx_core_owner_destroy(NULL);

    /* Clear via fx_core_runtime_bind(0, 0) & re-init with callbacks heap */
    fx_core_runtime_bind(NULL, NULL);
    assert(fx_core_runtime() == NULL && fx_core_services() == NULL);
    svc.callbacks.allocate = m_alloc;
    svc.callbacks.release = m_free;
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxCoreRuntime *rt2 = fx_core_runtime();
    assert(rt2 != NULL);
    /* AM030 (core_runtime.c:312 SKIP:svc_free() on fx_core_module_bus CAS loss): */
    g_free_cnt = 0; g_bus_race = 1;
    FxModuleBus *bus = fx_core_module_bus();
    assert(bus != NULL && g_free_cnt == 1); /* kills AM030! */
    fx_core_runtime_release(NULL);
    fx_core_runtime_release(rt2);
    assert(fx_core_runtime() == NULL);
}

static void test_ui_document_and_snapshot_branches(void) {
    FxNamedBinding binds[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u, .io = {.call = m_call}};
    FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* Bind a module image so WRITE_BUFFER / READ_BUFFER work! */
    uint8_t mod_img[4096];
    memset(mod_img, 0, sizeof(mod_img));
    FxModule mod; memset(&mod, 0, sizeof(mod));
    mod.prepared = 1u; mod.bytes = sizeof(mod_img); mod.entry_abi = 1u; mod.segment_count = 1u;
    mod.segments[0] = (FxSegment){.image_offset = 0u, .memory_bytes = sizeof(mod_img), .flags = FX_READ | FX_WRITE};
    assert(fx_platform_bind_module(&own, &mod, mod_img, sizeof(mod_img)) == FX_OK);

    /* ui_document.c: attach/query/begin/write/write_buffer/commit/info/read/read_buffer/abort/clear/slot-grow/detach/panic */
    FxUiDocument *doc = NULL;
    assert(fx_ui_document_acquire(NULL, 1u, &doc) == FX_ARGUMENT);
    assert(fx_ui_document_acquire(&own, 1u, &doc) == FX_EMPTY);
    assert(fx_ui_document_text(NULL) == NULL && fx_ui_document_bytes(NULL) == 0u && fx_ui_document_version(NULL) == 0u);
    fx_ui_document_release(NULL);

    uint64_t ck = 0u;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, NULL, 1u, &ck, NULL, NULL) == FX_ARGUMENT);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, NULL, NULL) == FX_STALE);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &ck, NULL, NULL) == FX_OK);
    uint64_t bad_ck = 0x1234u;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &bad_ck, NULL, NULL) == FX_STALE);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, NULL, NULL) == FX_ARGUMENT);

    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_QUERY, 1u}};
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_QUERY}, .bytes = 4u};
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_ARGUMENT);
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_QUERY}};
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);

    /* BEGIN + bad UTF-8 commit -> FX_INTEGRITY + ABORT */
    FxUiDocumentRequest dr = {.control = 10u, .bytes = 4u};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_BEGIN}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    uint64_t tok = a.value[0];
    /* Duplicate BEGIN on same control -> FX_BUSY */
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BUSY);
    /* COMMIT before full write -> FX_STATE */
    dr = (FxUiDocumentRequest){.control = 10u, .token = tok};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_COMMIT}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_STATE);
    /* WRITE wrong offset -> FX_STALE; oversize -> FX_BOUNDS; bad UTF-8 -> COMMIT FX_INTEGRITY */
    dr = (FxUiDocumentRequest){.control = 10u, .token = tok, .offset = 2u, .bytes = 2u};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_WRITE}, .bytes = sizeof(dr) + 2u};
    memcpy(q.data, &dr, sizeof(dr)); memcpy(q.data + sizeof(dr), "AB", 2u);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_STALE);
    dr.offset = 0u; dr.bytes = 8u; q.bytes = sizeof(dr) + 8u; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    dr.bytes = 4u; q.bytes = sizeof(dr) + 4u; memcpy(q.data, &dr, sizeof(dr));
    uint8_t bad_u8[4] = {0xff, 0xfe, 0x80, 0x41}; memcpy(q.data + sizeof(dr), bad_u8, 4u);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    dr = (FxUiDocumentRequest){.control = 10u, .token = tok};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_COMMIT}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_INTEGRITY);
    q.arg[2] = FX_DOCUMENT_ABORT;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);

    /* BEGIN + WRITE_BUFFER + multi-byte valid UTF-8 (2/3/4-byte) + COMMIT + INFO + READ + READ_BUFFER + CLEAR */
    const char *u8txt = "A\xc3\xa9\xe2\x9c\x93\xf0\x9f\x98\x80"; /* 1+2+3+4 = 10 bytes */
    memcpy(mod_img, u8txt, 10u);
    dr = (FxUiDocumentRequest){.control = 10u, .bytes = 10u};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_BEGIN}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    tok = a.value[0];
    FxUiDocumentBufferRequest br = {.control = 10u, .token = tok, .offset = 0u, .bytes = 10u, .address = (uintptr_t)mod_img};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_WRITE_BUFFER}, .bytes = sizeof(br)}; memcpy(q.data, &br, sizeof(br));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    dr = (FxUiDocumentRequest){.control = 10u, .token = tok};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_COMMIT}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    uint32_t ver = (uint32_t)a.value[0];

    dr = (FxUiDocumentRequest){.control = 10u};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_INFO}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK && a.value[0] == ver && a.value[1] == 10u);
    dr = (FxUiDocumentRequest){.control = 10u, .token = ver + 1u, .offset = 0u, .bytes = 4u};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_READ}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_STALE);
    dr.token = ver; dr.offset = 20u; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);
    dr.offset = 0u; dr.bytes = 10u; memcpy(q.data, &dr, sizeof(dr));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK && a.bytes == 10u);

    br = (FxUiDocumentBufferRequest){.control = 10u, .token = ver, .offset = 0u, .bytes = 10u, .address = (uintptr_t)(mod_img + 64u)};
    q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_READ_BUFFER}, .bytes = sizeof(br)}; memcpy(q.data, &br, sizeof(br));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    assert(memcmp(mod_img + 64u, u8txt, 10u) == 0);
    br.token = ver + 99u; memcpy(q.data, &br, sizeof(br));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_STALE);
    br.token = ver; br.offset = 100u; memcpy(q.data, &br, sizeof(br));
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_BOUNDS);

    /* Grow document slots past FX_UI_CONTROLS (>16) then DETACH cleans staging & PANIC revokes */
    for (uint32_t id = 100u; id < 100u + FX_UI_CONTROLS + 2u; ++id) {
        dr = (FxUiDocumentRequest){.control = id, .bytes = 1u};
        q = (FxServiceRequest){.arg = {0, 0, FX_DOCUMENT_BEGIN}, .bytes = sizeof(dr)}; memcpy(q.data, &dr, sizeof(dr));
        assert(fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ck, &q, &a) == FX_OK);
    }
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ck, NULL, NULL) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 2u, &ck, NULL, NULL) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 2u, &ck, NULL, NULL) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 3u, &ck, NULL, NULL) == FX_STATE);

    /* platform_ui_snapshot.c: page_index, page_slot, retired_parent_slot, presence, snapshot_range, project_page, snapshot_selected, snapshot_layout_u16 */
    FxUiControl c = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(c.label, "Root");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(c)}; memcpy(q.data, &c, sizeof(c));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    c = (FxUiControl){.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = 2u, .parent = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(c.label, "Sub"); memcpy(q.data, &c, sizeof(c));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    c = (FxUiControl){.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = 3u, .parent = 2u, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(c.label, "Act"); memcpy(q.data, &c, sizeof(c));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    uint32_t idx = 0u, sl = 0u, cnt = 0u, tot = 0u, rev = 0u;
    int vis = 0;
    assert(fx_ui_page_index(NULL, 1u, &idx) == FX_ARGUMENT);
    assert(fx_ui_page_index(&own, 1u, &idx) == FX_OK && idx == 0u);
    assert(fx_ui_page_index(&own, 3u, &idx) == FX_CAPABILITY);
    assert(fx_ui_page_slot(NULL, 1u, &sl) == FX_ARGUMENT);
    assert(fx_ui_page_slot(&own, 1u, &sl) == FX_OK && sl == 0u);
    assert(fx_ui_page_slot(&own, 2u, &sl) == FX_OK && sl == 2u);
    assert(fx_ui_presence(NULL, &cnt, &vis) == FX_ARGUMENT);
    assert(fx_ui_presence(&own, &cnt, &vis) == FX_OK && cnt == 3u && vis == 1);

    FxUiControl out_c[FX_UI_CONTROLS], par_copy;
    uint32_t vers[FX_UI_CONTROLS], ord32[FX_UI_CONTROLS];
    uint16_t ord16[FX_UI_CONTROLS];
    uint8_t ord8[FX_UI_CONTROLS];
    assert(fx_ui_snapshot_range(NULL, 0u, out_c, 8u, &cnt, &tot, &rev, vers, ord32) == FX_ARGUMENT);
    assert(fx_ui_snapshot_range(&own, 99u, out_c, 8u, &cnt, &tot, &rev, vers, ord32) == FX_BOUNDS);
    assert(fx_ui_snapshot_range(&own, 0u, out_c, 2u, &cnt, &tot, &rev, vers, ord32) == FX_OK && cnt == 2u && tot == 3u);
    assert(fx_ui_snapshot(&own, out_c, 8u, &cnt, &rev) == FX_OK && cnt == 3u);
    assert(fx_ui_snapshot_layout(&own, out_c, 1u, &cnt, &rev, vers, ord8) == FX_BOUNDS);
    assert(fx_ui_snapshot_layout_u16(NULL, out_c, 8u, &cnt, &rev, vers, ord16) == FX_ARGUMENT);
    assert(fx_ui_snapshot_layout_u16(&own, out_c, 1u, &cnt, &rev, vers, ord16) == FX_BOUNDS);
    assert(fx_ui_snapshot_layout_u16(&own, out_c, 8u, &cnt, &rev, vers, ord16) == FX_OK && cnt == 3u);

    assert(fx_ui_project_page(NULL, 0u, 0u, &par_copy, out_c, 8u, &cnt, &tot, &rev, vers, ord8) == FX_ARGUMENT);
    assert(fx_ui_project_page(&own, 3u, 0u, &par_copy, out_c, 8u, &cnt, &tot, &rev, vers, ord8) == FX_ARGUMENT); /* not a page */
    assert(fx_ui_project_page(&own, 999u, 0u, &par_copy, out_c, 8u, &cnt, &tot, &rev, vers, ord8) == FX_EMPTY);
    assert(fx_ui_project_page(&own, 0u, 0u, &par_copy, out_c, 8u, &cnt, &tot, &rev, vers, ord8) == FX_OK && cnt == 1u);
    assert(fx_ui_project_page(&own, 2u, 0u, &par_copy, out_c, 8u, &cnt, &tot, &rev, vers, ord8) == FX_OK && cnt == 1u);

    FxUiControl sel[2] = {out_c[0], {.id = 0u}};
    assert(fx_ui_snapshot_selected(NULL, sel, 2u, out_c, vers, &rev) == FX_ARGUMENT);
    assert(fx_ui_snapshot_selected(&own, sel, 2u, out_c, vers, &rev) == FX_OK);
    sel[0].id = 888u;
    assert(fx_ui_snapshot_selected(&own, sel, 1u, out_c, vers, &rev) == FX_INTEGRITY);

    /* Retire page 2 -> page_index/page_slot FX_STALE, retired_parent_slot -> root slot 0 */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 2u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_ui_page_index(&own, 2u, &idx) == FX_STALE);
    assert(fx_ui_page_slot(&own, 2u, &sl) == FX_STALE);
    assert(fx_ui_retired_parent_slot(NULL, 2u, &sl) == FX_ARGUMENT);
    assert(fx_ui_retired_parent_slot(&own, 0u, &sl) == FX_EMPTY);
    assert(fx_ui_retired_parent_slot(&own, 2u, &sl) == FX_OK && sl == 0u);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_GET, 1u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_GET, 2u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STALE);

    fx_platform_destroy(&own);
}

int main(void) {
    test_core_runtime_branches();
    test_ui_document_and_snapshot_branches();
    puts("TEST16_WAVE5_DOC_SNAP_RT_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/services.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w5_t16_') as td_s:
            r = _build_and_run(Path(td_s), 't16_doc_snap_rt', srcs, c_src, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('TEST16_WAVE5_DOC_SNAP_RT_OK', r.stdout)

    def test_17_wave5_final_branch_closure(self) -> None:
        """Close >= 150 strict -O2 branches across native_modules.c, native_nor_redirect.c, native_ui_callbacks.c, platform_ui_events.c."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_core_runtime.h"
#include "fenestra_memory.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_nor_redirect_port.h"
#include "internal/nor_redirect_internal.h"
#include "fenestra_platform.h"
#include "internal/platform_internal.h"

/* ---- Core runtime / dispatch shims ---- */
static FxNorRedirectRegistry g_nor_reg;
static int g_nor_reg_present = 1;
static FxNativeUiDispatch g_uidisp;
static const FxNativePage *g_cur_pg = NULL;
static void *m_cur_page(void) { return (void *)g_cur_pg; }
static FxNativeUiDispatchProfile g_uid_prof = { .current_page = (uintptr_t)m_cur_page };
static FxRtos g_rtos_obj;
static FxPtp g_ptp_obj;
static FxNativeMmuContext g_rtos_mmu_ctx;
static int32_t g_ctx_prot_rc = 0;
static int32_t m_spin_try(void *x) { (void)x; return 0; }
static int32_t m_spin_unlock(void *x) { (void)x; return 0; }
static int32_t m_ctx_attr(void *v, uint64_t va, uint32_t *out, int32_t cpu) { (void)v; (void)va; (void)cpu; if (out) *out = 0x100u; return 0; }
static int32_t m_ctx_prot(void *v, uint64_t va, uint64_t n, uint32_t m, uint32_t f, int32_t cpu) { (void)v; (void)va; (void)n; (void)m; (void)f; (void)cpu; return g_ctx_prot_rc; }
static void m_mmu_inv(void) {}
static int32_t m_task_create(const FxRtosNativeTask *t) { (void)t; return 7; }
static int32_t m_task_resume(int32_t id) { (void)id; return 0; }
static int32_t m_task_delay(uint32_t t) { (void)t; return 0; }
static void m_rtos_cmd(const char *c, char *p) { (void)c; (void)p; }
static FxPtp *m_rtos_ptp_cb(void) { return &g_ptp_obj; }
static void *m_rtos_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void m_rtos_free(void *p) { free(p); }
static FxNativeRtosProfile g_rtos_prof;
static FxPortServicesV4 g_svc = {
    .display_ui = { .ui_dispatch = &g_uid_prof },
    .comm = { .rtos = &g_rtos_prof },
};
FxRtos *fx_port_menu_rtos(void) { return &g_rtos_obj; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp_obj; }
uint64_t fx_native_mmu_lock_enter(int32_t (*st)(void *), FxNativeMmuContext *src, FxNativeMmuContext *v) { (void)st; (void)src; (void)v; return 0u; }
int64_t fx_native_mmu_lock_leave(uint64_t tok, int32_t (*su)(void *), FxNativeMmuContext *src, const FxNativeMmuContext *v) { (void)tok; (void)su; (void)src; (void)v; return 0; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
FxNorRedirectRegistry *fx_core_nor_redirect(void) { return g_nor_reg_present ? &g_nor_reg : NULL; }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return &g_uidisp; }
uint32_t fx_native_module_loaded(const char *id) { (void)id; return 0u; }
void fx_native_ui_capture_task(void) {}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
char fx_core_boot_drive(void) { return 'A'; }
int fx_native_ui_editor_current(const FxNativeUi *u) { return u && u->editor && u->editor->opened; }
FxNativePage *fx_native_ui_view_page(FxNativeUi *u, uint32_t i) { (void)u; (void)i; return NULL; }

static uint32_t g_copy_submit_calls = 0u;
static uint32_t m_copy_submit(uint32_t ch, uint64_t d, uint64_t s, uint32_t n, void *desc) {
    (void)ch; (void)d; (void)s; (void)n; (void)desc; ++g_copy_submit_calls; return 0u;
}
static FxResult m_src_cb(const FxNorCopyPort *p, uintptr_t a, uint32_t n, uint64_t *s, uint32_t *got) {
    (void)p; (void)a; (void)n; *s = 0u; *got = 0u; return FX_OK;
}
static FxResult m_dst_cb(const FxNorCopyPort *p, uintptr_t a, uint32_t n) { (void)p; (void)a; (void)n; return FX_OK; }
uint32_t m_nor_desc_max(uint32_t res, FxNorResourceInfo *info) {
    (void)res; memset(info, 0, sizeof(*info));
    info->rom = UINT64_MAX - 16u; info->offset = 0u; info->bytes = 16u; info->group_bytes = 16u;
    return 1u;
}

/* ---- Mock card filesystem for native_modules.c ---- */
static uint32_t g_dopen_rc = 0u, g_dnext_rc = UINT32_C(0x80000030), g_dclose_rc = 0u;
static int32_t g_dopen_fd = 1;
static int g_dnext_emitted = 0;
static int32_t g_open_rcs[8];
static uint32_t g_open_idx = 0u;
static uint32_t g_read_rc = 0u, g_read_done = 0u, g_close_rc = 0u, g_ren_rc = 0u, g_ren_rc2 = 0u, g_ren_calls = 0u;
static uint32_t m_dopen(const char *p, int32_t *fd) { (void)p; *fd = g_dopen_fd; return g_dopen_rc; }
static uint32_t m_dnext(int32_t fd, void *buf) {
    (void)fd;
    if (!g_dnext_emitted && g_dnext_rc == 0u) {
        g_dnext_emitted = 1;
        uint8_t *d = (uint8_t *)buf;
        memset(d, 0, 0x220u);
        memcpy(d, "TEST.OFF", 8u);
        d[0x218] = 64u;
        return 0u;
    }
    return g_dnext_rc ? g_dnext_rc : UINT32_C(0x80000030);
}
static uint32_t m_dclose(int32_t fd) { (void)fd; return g_dclose_rc; }
static int32_t m_open(const char *p, uint32_t f, uint32_t a) {
    (void)p; (void)f; (void)a;
    return g_open_idx < 8u ? g_open_rcs[g_open_idx++] : (int32_t)UINT32_C(0x80000010);
}
static uint32_t m_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    (void)fd; (void)buf; (void)n;
    *got = g_read_done;
    g_read_done = 0u;
    return g_read_rc;
}
static uint32_t m_close(int32_t fd) { (void)fd; return g_close_rc; }
static uint32_t m_rename(const char *a, const char *b) {
    (void)a; (void)b;
    return (++g_ren_calls == 1u) ? g_ren_rc : g_ren_rc2;
}
static void *m_alloc1(uint32_t n) { return calloc(1u, n ? n : 1u); }
static void *m_alloc2(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void m_free1(void *p) { free(p); }
static uint32_t m_cb(void *p) { (void)p; return 1u; }

static void test_nor_redirect_branches(void) {
    g_nor_reg_present = 0;
    assert(fx_native_nor_redirect_resource(NULL, FX_RESOURCE_ATTACH, NULL, 1u, NULL, NULL, NULL) == FX_STATE);
    g_nor_reg_present = 1;
    assert(fx_native_nor_redirect_pointer(1u, 0x1000u) == 0x1000u);

    FxNorCopyPort cp = { .ram_begin = 0x40000000ULL, .ram_end = 0x50000000ULL,
                         .alt_ram_begin = 0x80000000ULL, .alt_ram_end = 0x90000000ULL };
    assert(fx_native_nor_destination(NULL, 0x40001000u, 16u) == FX_CAPABILITY);
    assert(fx_native_nor_destination(&cp, 0x40001000u, 0u) == FX_CAPABILITY);
    assert(fx_native_nor_destination(&cp, 0x40001000u, 16u) == FX_OK);
    assert(fx_native_nor_destination(&cp, 0x80001000u, 16u) == FX_OK);
    assert(fx_native_nor_destination(&cp, 0x10000000u, 16u) == FX_CAPABILITY);

    uint64_t src_pa = 0u; uint32_t actual = 0u;
    assert(fx_native_nor_source(NULL, 0x40001000u, 16u, &src_pa, &actual) == FX_ARGUMENT);
    assert(fx_native_nor_source(&cp, 0x40001000u, 0u, &src_pa, &actual) == FX_ARGUMENT);
    assert(fx_native_nor_source(&cp, UINTPTR_MAX - 4u, 16u, &src_pa, &actual) == FX_ARGUMENT);
    assert(fx_native_nor_source(&cp, 0x40001000u, 16u, &src_pa, &actual) == FX_CAPABILITY); /* host probe returns par=1 */

    FxNorCopySubmitPort sp = { .submit = m_copy_submit, .base = cp };
    (void)fx_native_nor_copy_submit(0u, 0x40001000u, 0x40002000u, 16u, NULL, &sp); /* fills both NULL source & dest */
    sp.base.source = m_src_cb; sp.base.destination = m_dst_cb;
    (void)fx_native_nor_copy_submit(0u, 0x40001000u, 0x40002000u, 16u, NULL, &sp); /* takes L22 direct path! */
}

static void test_native_modules_and_ui_callbacks_events(void) {
    FxNamedBinding binds[8] = {
        {.name = "rtos.memory.allocate",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_alloc2},
        {.name = "rtos.memory.release",        .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_free1},
        {.name = "camera.card.directory.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dopen},
        {.name = "camera.card.directory.next", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dnext},
        {.name = "camera.card.directory.close",.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_dclose},
        {.name = "camera.card.open",           .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_open},
        {.name = "camera.card.read",           .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_read},
        {.name = "camera.card.close",          .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_close},
    };
    FxNamedBinding binds_all[9];
    memcpy(binds_all, binds, sizeof(binds));
    binds_all[8] = (FxNamedBinding){.name = "camera.card.rename", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_rename};
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds_all, .count = 9u};

    FxNativeEvent nav[2] = {{.event = 1u}, {.event = 0xffffu}};
    uint8_t shdr[340] = {0};
    FxNativeDescriptor sdesc = {.header = (uintptr_t)shdr, .count = 1u};
    FxNativePage spg = {.identity = 1u, .descriptor = (uintptr_t)&sdesc};
    FxNativeRow srow = {{0}};
    FxNativeMenuProfile mprof = {.page = &spg, .row = &srow, .navigation = nav, .terminal = 0xffffu, .select_events = {1u, 2u, 3u, 4u}};
    uintptr_t cbs[5] = {(uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb, (uintptr_t)m_cb};

    FxNativeModules *nm = (FxNativeModules *)calloc(1u, sizeof(*nm));
    assert(nm != NULL);
    assert(fx_native_modules_init(NULL, &plat, &mprof, m_alloc1, 100u, 100u, cbs, 1) == FX_ARGUMENT);
    assert(fx_native_modules_open(NULL) == FX_ARGUMENT);
    fx_native_modules_input(NULL);
    FxPlatform no_rel = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 1u};
    assert(fx_native_modules_init(nm, &no_rel, &mprof, m_alloc1, 100u, 100u, cbs, 1) == FX_CAPABILITY);
    /* Bad profile -> fx_native_ui_init fails -> destroys manager cleanly (L146) */
    assert(fx_native_modules_init(nm, &plat, NULL, m_alloc1, 100u, 100u, cbs, 1) == FX_ARGUMENT);

    assert(fx_native_modules_init(nm, &plat, &mprof, m_alloc1, 100u, 100u, cbs, 1) == FX_OK);
    /* Exercise open_directory (empty, IO, ok), next_directory (.off translation + IO), close_directory (ok + err->poisoned) */
    g_dopen_rc = UINT32_C(0x80000010);
    assert(fx_native_modules_open(nm) == FX_OK); /* empty dir */
    g_dopen_rc = 1u;
    assert(fx_native_modules_open(nm) == FX_IO);
    g_dopen_rc = 0u; g_dnext_rc = 0u; g_dnext_emitted = 0;
    g_open_idx = 0u;
    g_open_rcs[0] = (int32_t)UINT32_C(0x80001001); /* triggers .off fallback in module_open_read! */
    g_open_rcs[1] = 5;
    g_read_done = 4u; g_read_rc = 0u; g_close_rc = 0u;
    (void)fx_native_modules_open(nm);
    /* Direct read_module + close_directory error -> poisoned branches (fx_service_name reads full FX_MODULE_FILE_BYTES!) */
    char fn_empty[FX_MODULE_FILE_BYTES] = "";
    char fn_dis[FX_MODULE_FILE_BYTES] = "test.wlm.disabled";
    char fn_wlm[FX_MODULE_FILE_BYTES] = "test.wlm";
    char fn_a[FX_MODULE_FILE_BYTES] = "a.wlm";
    char fn_b[FX_MODULE_FILE_BYTES] = "b.wlm";
    char fn_adis[FX_MODULE_FILE_BYTES] = "a.wlm.disabled";
    uint8_t rbuf[64]; uint32_t rgot = 0u;
    assert(nm->manager.io.directory.read(nm, fn_empty, rbuf, 64u, &rgot) == FX_ARGUMENT);
    assert(nm->manager.io.directory.read(nm, fn_dis, rbuf, 0u, &rgot) == FX_ARGUMENT);
    g_open_idx = 0u; g_open_rcs[0] = (int32_t)UINT32_C(0x80001001); g_open_rcs[1] = 5;
    g_read_done = 4u; g_read_rc = 0u; g_close_rc = 0u;
    assert(nm->manager.io.directory.read(nm, fn_dis, rbuf, 64u, &rgot) == FX_OK && rgot == 4u);
    g_open_idx = 0u; g_open_rcs[0] = 5; g_read_rc = 1u; g_close_rc = 0u;
    assert(nm->manager.io.directory.read(nm, fn_wlm, rbuf, 64u, &rgot) == FX_IO);
    g_open_idx = 0u; g_open_rcs[0] = 5; g_read_rc = 1u; g_close_rc = 1u;
    assert(nm->manager.io.directory.read(nm, fn_wlm, rbuf, 64u, &rgot) == FX_CLOSE);
    assert(nm->poisoned == 1u);
    assert(fx_native_modules_open(nm) == FX_CLOSE); /* poisoned short-circuit */
    nm->poisoned = 0u;
    g_dopen_rc = 0u; g_dnext_rc = 1u; g_dnext_emitted = 1; g_dclose_rc = 1u;
    (void)fx_native_modules_open(nm); /* next_directory IO + close_directory error -> poisoned! */
    assert(nm->poisoned == 1u);
    nm->poisoned = 0u; g_dclose_rc = 0u; g_close_rc = 0u;

    /* Exercise rename_module directly via manager.io.rename: bad path, dest exists (ok & close err), rename .off fallback, post-verify errors */
    FxResult (*rfn)(void *, const char *, const char *) = nm->manager.io.rename;
    assert(rfn(nm, fn_empty, fn_b) == FX_ARGUMENT);
    g_open_idx = 0u; g_open_rcs[0] = 5; g_close_rc = 0u;
    assert(rfn(nm, fn_a, fn_b) == FX_INTEGRITY); /* dest exists */
    g_open_idx = 0u; g_open_rcs[0] = 5; g_close_rc = 1u;
    assert(rfn(nm, fn_a, fn_b) == FX_CLOSE && nm->poisoned == 1u);
    nm->poisoned = 0u; g_close_rc = 0u;
    g_open_idx = 0u; g_open_rcs[0] = -1; /* unexpected open err -> FX_IO */
    assert(rfn(nm, fn_a, fn_b) == FX_IO);
    /* Rename .off fallback + success post-verify! */
    g_open_idx = 0u;
    g_open_rcs[0] = (int32_t)UINT32_C(0x80000010); /* b missing */
    g_open_rcs[1] = (int32_t)UINT32_C(0x80000010); /* a.disabled -> a.off missing after rename */
    g_open_rcs[2] = (int32_t)UINT32_C(0x80000010);
    g_open_rcs[3] = 7;                             /* b exists after rename */
    g_ren_calls = 0u; g_ren_rc = UINT32_C(0x80001001); g_ren_rc2 = 0u;
    assert(rfn(nm, fn_adis, fn_b) == FX_OK);
    /* Rename 0x80001001 without .disabled -> FX_ARGUMENT; other err -> FX_CLOSE */
    g_open_idx = 0u; g_open_rcs[0] = (int32_t)UINT32_C(0x80000010);
    g_ren_calls = 0u; g_ren_rc = UINT32_C(0x80001001);
    assert(rfn(nm, fn_a, fn_b) == FX_ARGUMENT);
    g_open_idx = 0u; g_open_rcs[0] = (int32_t)UINT32_C(0x80000010);
    g_ren_calls = 0u; g_ren_rc = 9u;
    assert(rfn(nm, fn_a, fn_b) == FX_CLOSE);
    nm->poisoned = 0u;
    fx_native_modules_input(&nm->ui);

    /* native_ui_callbacks.c branches */
    extern uint32_t fx_native_ui_condition_dispatch(const FxNativePage *, const FxNativeEvent *);
    assert(fx_native_ui_condition_gate() == 0u);
    assert(fx_native_ui_condition_dispatch(NULL, NULL) == 0u);
    assert(fx_native_ui_actions_table() != NULL && fx_native_ui_options_table() != NULL);
    assert(fx_native_ui_page_open(NULL) == 0u && fx_native_ui_page_close(NULL) == 0u && fx_native_ui_noop(NULL) == 1u);
    g_cur_pg = NULL;
    assert(fx_native_ui_text_input(1u, "hi", 3u) == FX_STATE);
    assert(fx_native_ui_editor_input_owner() == NULL);
    FxNativePage fake_pg = {.identity = (0x7100u << 16)};
    g_cur_pg = &fake_pg;
    assert(fx_native_ui_text_input(1u, "hi", 3u) == FX_STATE);

    /* platform_ui_events.c exhaustive branches: defer_cancel, route, route_observed, observed_active, route_text_observed, resize, poll, purge */
    FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    FxUiControl sw = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(sw), .id = 10u, .kind = FX_UI_SWITCH, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(sw.label, "Sw");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(sw)}; memcpy(q.data, &sw, sizeof(sw));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl ch = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(ch), .id = 11u, .kind = FX_UI_CHOICE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .option_count = 2u};
    strcpy(ch.label, "Ch"); strcpy(ch.options[0], "A"); strcpy(ch.options[1], "B");
    memcpy(q.data, &ch, sizeof(ch));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl hid = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(hid), .id = 12u, .kind = FX_UI_ACTION, .flags = 0u};
    strcpy(hid.label, "Hid"); memcpy(q.data, &hid, sizeof(hid));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    FxUiControl pgc = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(pgc), .id = 13u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(pgc.label, "Pg"); memcpy(q.data, &pgc, sizeof(pgc));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);

    assert(fx_ui_defer_cancel(NULL, &sw, 1u, 0u) == FX_ARGUMENT);
    assert(fx_ui_defer_cancel(&own, &sw, 1u, 0u) == FX_OK);
    assert(fx_ui_route(NULL, 10u, FX_INPUT_ACTIVATE, 0u) == FX_STATE);
    assert(fx_ui_route(&own, 12u, FX_INPUT_ACTIVATE, 0u) == FX_EMPTY); /* hidden/disabled */
    assert(fx_ui_route(&own, 10u, 99u, 0u) == FX_ARGUMENT); /* bad event */
    assert(fx_ui_route(&own, 10u, FX_INPUT_CHANGE, 5u) == FX_ARGUMENT); /* switch > 1 */
    assert(fx_ui_route(&own, 11u, FX_INPUT_CHANGE, 5u) == FX_ARGUMENT); /* choice >= option_count */
    assert(fx_ui_route(&own, 10u, FX_INPUT_CHANGE, 1u) == FX_OK);
    assert(fx_ui_route_observed(NULL, &ch, 1u, FX_INPUT_CHANGE, 1u) == FX_ARGUMENT);
    assert(fx_ui_route_observed(&own, &ch, 0u, FX_INPUT_CHANGE, 1u) == FX_STALE); /* rev==0 */
    assert(fx_ui_route_observed(&own, &ch, own.revision, FX_INPUT_CHANGE, 1u) == FX_OK);

    assert(fx_ui_observed_active(NULL, &sw) == FX_ARGUMENT);
    assert(fx_ui_observed_active(&own, &sw) == FX_OK);
    assert(fx_ui_observed_active(&own, &hid) == FX_EMPTY);
    FxUiControl bad_obs = {.id = 10u, .kind = FX_UI_CHOICE};
    assert(fx_ui_observed_active(&own, &bad_obs) == FX_STALE);
    FxUiControl par_obs = {.id = 0u, .parent = 13u};
    assert(fx_ui_observed_active(&own, &par_obs) == FX_OK);
    par_obs.parent = 10u; /* not a page -> FX_INTEGRITY */
    assert(fx_ui_observed_active(&own, &par_obs) == FX_INTEGRITY);
    par_obs.parent = 999u;
    assert(fx_ui_observed_active(&own, &par_obs) == FX_EMPTY);

    /* route_text_observed guards + valid + embedded NUL + poll + queue full + purge retired! */
    assert(fx_ui_route_text_observed(NULL, &sw, 1u, "x", 2u) == FX_ARGUMENT);
    assert(fx_ui_route_text_observed(&own, &sw, 1u, "a\0b", 4u) == FX_ARGUMENT); /* embedded NUL */
    assert(fx_ui_route_text_observed(&own, &sw, 1u, "ab", 2u) == FX_ARGUMENT); /* missing trailing NUL */
    assert(fx_ui_route_text_observed(&own, &sw, own.revision, "hello", 6u) == FX_OK);
    /* Fill event queue to hit overflow (dropped_inputs++) then purge retired control 10 */
    for (int i = 0; i < 40; ++i) (void)fx_ui_route(&own, 10u, FX_INPUT_ACTIVATE, 0u);
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 10u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    /* Poll remaining events via FX_UI_POLL */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_POLL}};
    while (fx_platform_dispatch(&own, &q, &a) == FX_OK) {}

    fx_platform_destroy(&own);
    fx_module_manager_destroy(&nm->manager);
    free(nm);
}

static int g_oom_countdown = -1;
static void *m_oom_alloc(void *ctx, uint32_t n) {
    (void)ctx;
    if (g_oom_countdown == 0) return NULL;
    if (g_oom_countdown > 0) --g_oom_countdown;
    return calloc(1u, n ? n : 1u);
}
static void m_oom_free(void *ctx, void *p) { (void)ctx; free(p); }
static FxResult m_hook_res(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                           uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH && cookie) *cookie = 0x55u;
    if (op == FX_RESOURCE_DETACH && cookie) *cookie = 0u;
    return FX_OK;
}
static void test_rtos_and_platform_extra_branches(void) {
    /* 1. src/native_rtos.c: weak fallback (L16, L24), ctx-based rtos_has_mmu_ops/attributes/protect (L30-55), op=5 kind=1 (L499, L508-510) */
    memset(&g_rtos_obj, 0, sizeof(g_rtos_obj));
    memset(&g_ptp_obj, 0, sizeof(g_ptp_obj));
    atomic_store(&g_ptp_obj.enabled, 1u);
    memset(&g_rtos_mmu_ctx, 0, sizeof(g_rtos_mmu_ctx));
    g_rtos_mmu_ctx.root = 0x50000000ULL;
    g_rtos_prof = (FxNativeRtosProfile){
        .state = NULL, .ptp = NULL, /* hits FX_UNIVERSAL_CORE weak fallbacks L16 & L24! */
        .command = m_rtos_cmd, .create = m_task_create, .resume = m_task_resume, .delay = m_task_delay,
        .allocate = m_rtos_alloc, .release = m_rtos_free,
        .mmu_attributes = NULL, .mmu_protect = NULL, .mmu_invalidate = m_mmu_inv,
        .mmu_ctx = (uintptr_t)&g_rtos_mmu_ctx,
        .spin_try = (uintptr_t)m_spin_try, .spin_unlock = (uintptr_t)m_spin_unlock,
        .ctx_attributes = (uintptr_t)m_ctx_attr, .ctx_protect = (uintptr_t)m_ctx_prot,
    };
    uint8_t in[96] = {0}, out[512] = {0};
    uint32_t out_n = 0u;
    /* op=9 without mmu_invalidate -> UNSUPPORTED (L255) */
    g_rtos_prof.mmu_invalidate = NULL;
    fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4, FX_RTOS_BIN_INFO);
    assert(fx_rtos_request(in, 8u, out, &out_n) == FX_PTP_UNSUPPORTED);
    g_rtos_prof.mmu_invalidate = m_mmu_inv;
    /* op=9 INFO, ALLOC (8192B = 2 pages -> hits L39-45 & L297-303), PREPARE (bad crc, flags=0, flags=2), FREE (fail->DIRTY, ok) */
    assert(fx_rtos_request(in, 8u, out, &out_n) == FX_PTP_OK);
    fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4, FX_RTOS_BIN_ALLOC); fx_ptp_put32(in + 8, 8192u);
    assert(fx_rtos_request(in, 12u, out, &out_n) == FX_PTP_OK);
    uint32_t bslot = fx_ptp_get32(out);
    fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4, FX_RTOS_BIN_PREPARE);
    fx_ptp_put32(in + 8, bslot); fx_ptp_put32(in + 12, 1u); fx_ptp_put32(in + 16, 0xdeadbeefu);
    assert(fx_rtos_request(in, 20u, out, &out_n) == FX_PTP_ARGUMENT);
    g_ctx_prot_rc = -1;
    fx_ptp_put32(in + 12, 0u); fx_ptp_put32(in + 16, 0u);
    assert(fx_rtos_request(in, 20u, out, &out_n) == FX_PTP_UNSUPPORTED); /* hits L48-54 & DIRTY */
    g_ctx_prot_rc = 0;
    fx_ptp_put32(in + 12, 2u);
    assert(fx_rtos_request(in, 20u, out, &out_n) == FX_PTP_OK); /* RX/RWX success */
    fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4, FX_RTOS_BIN_FREE); fx_ptp_put32(in + 8, bslot);
    g_ctx_prot_rc = -1;
    assert(fx_rtos_request(in, 12u, out, &out_n) == FX_PTP_UNSUPPORTED); /* restore fail -> retained */
    g_ctx_prot_rc = 0;
    assert(fx_rtos_request(in, 12u, out, &out_n) == FX_PTP_OK); /* clean free */
    /* op=5 kind=1: bad len (L499) + 72-byte native call frame (L508-510) */
    g_rtos_prof.ptp = m_rtos_ptp_cb;
    fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4, 1u); fx_ptp_put32(in + 8, 1000u);
    assert(fx_rtos_request(in, 20u, out, &out_n) == FX_PTP_ARGUMENT);
    memset(in + 12, 0, 72u);
    fx_ptp_put64(in + 12, 0x40001000ULL);
    assert(fx_rtos_request(in, 84u, out, &out_n) == FX_PTP_OK);
    /* fx_rtos_worker_step on closed/disabled + op=4 status */
    atomic_store(&g_rtos_obj.closed, 1u);
    fx_rtos_worker_step(&g_rtos_obj);
    fx_ptp_put32(in, 4u);
    assert(fx_rtos_request(in, 4u, out, &out_n) == FX_PTP_OK);

    /* 2. src/platform.c + platform_ui_events.c + platform_ui_store.c extra branches */
    FxNamedBinding pbinds[4] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_alloc2},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)m_free1},
        {.name = "camera.hook.demo",     .kind = FX_BIND_HOOK,     .abi = FX_CALL_EVENTS, .flags = FX_BIND_PROVIDER, .version = 1u, .address = 0x1000u},
        {.name = "camera.fn.demo",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8,  .version = 1u, .address = (uintptr_t)m_free1},
    };
    FxPlatform pplat = {.abi = FX_PLATFORM_ABI, .bindings = pbinds, .count = 4u, .io = {.resource = m_hook_res}};
    FxPlatformOwner own;
    memset(&own, 0, sizeof(own));
    assert(fx_platform_init(&own, &pplat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    /* Attach hook lease -> fx_platform_notify NULL, busy, stale, non-hook, ok, overflow! */
    FxOwnerUi *oui = fxi_owner_ui(&own);
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN, 0u}, .bytes = 64u};
    memcpy(q.data, "camera.hook.demo", 17u);
    FxServiceReply a = {0};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t htok = a.value[0];
    assert(fx_platform_notify(NULL, htok, 1u, 0u) == FX_STATE);
    atomic_store(&own.binding_lock, 1u);
    assert(fx_platform_notify(&own, htok, 1u, 0u) == FX_BUSY);
    atomic_store(&own.binding_lock, 0u);
    assert(fx_platform_notify(&own, 0xdeadULL, 1u, 0u) == FX_STALE);
    assert(fx_platform_notify(&own, htok, 1u, 7u) == FX_OK);
    /* Fill queue via notify -> hits platform.c L558-559 dropped_inputs++! */
    for (int i = 0; i < 24; ++i) (void)fx_platform_notify(&own, htok, 1u, (uint32_t)i);
    assert(atomic_load(&oui->dropped_inputs) > 0u);
    /* platform_ui_events.c: poll_message undersized (FX_BOUNDS) + ok + defer_cancel retired + focus busy + references */
    uint8_t mbuf[256]; uint32_t mbytes = 0u;
    assert(fx_ui_poll_message(&own, mbuf, 4u, &mbytes) == FX_BOUNDS);
    while (fx_ui_poll_message(&own, mbuf, sizeof(mbuf), &mbytes) == FX_OK) {}
    FxUiControl sw = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(sw), .id = 50u, .kind = FX_UI_SWITCH, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(sw.label, "S50");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(sw)}; memcpy(q.data, &sw, sizeof(sw));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fxi_ui_try_lock(&own));
    assert(fx_ui_defer_cancel(&own, &sw, own.revision, 0u) == FX_OK); /* deferred while locked */
    uint64_t ftok = 0u;
    assert(fx_ui_focus_open(&own, 50u, &ftok) == FX_OK); /* hits focus_event L209-210! */
    fxi_ui_unlock(&own);
    FxUiFocus ff = {0};
    assert(fx_ui_focus_read(&own, &ff) == FX_OK && fx_ui_focus_close(&own, ftok) == FX_OK);
    assert(fx_ui_focus_close(&own, ftok) == FX_STALE);
    /* Remove control 50 while cancel is pending, then flush -> hits fxi_ui_flush_cancel L38-39! */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_REMOVE, 50u}};
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_ui_reference(NULL, 1) == FX_ARGUMENT && fx_ui_reference(&own, 1) == FX_OK && fx_ui_reference(&own, 0) == FX_OK && fx_ui_reference(&own, 0) == FX_STALE);
    assert(fx_ui_page_reference(&own, 1) == FX_OK && fx_ui_page_reference(&own, 0) == FX_OK);
    /* platform_ui_store.c: ui_controls_grow OOM rollback at allocs 0, 1, 2, 3 (L190-202) + ext over budget (L220)! */
    oui->ui_control_memory = (FxIndexMemory){NULL, m_oom_alloc, m_oom_free};
    oui->ui_control_budget = 1024u * 1024u;
    for (uint32_t cid = 100u; cid < 115u; ++cid) {
        FxUiControl c = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = cid, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
        strcpy(c.label, "A");
        q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(c)}; memcpy(q.data, &c, sizeof(c));
        assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    }
    FxUiControl c17 = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c17), .id = 117u, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED};
    strcpy(c17.label, "Grow");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT}, .bytes = sizeof(c17)}; memcpy(q.data, &c17, sizeof(c17));
    for (int fail_at = 0; fail_at <= 3; ++fail_at) {
        g_oom_countdown = fail_at;
        assert(fx_platform_dispatch(&own, &q, &a) == FX_BUDGET); /* exercises failed: L190-202 */
    }
    g_oom_countdown = -1;
    oui->ui_control_budget = 8u; /* force ui_control_ext_ensure L220 over budget */
    FxUiOptionRequest opt = {.control = 100u, .index = 0u}; strcpy(opt.text, "Opt0");
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_SET_OPTION}, .bytes = sizeof(opt)}; memcpy(q.data, &opt, sizeof(opt));
    (void)fx_platform_dispatch(&own, &q, &a);
    oui->ui_control_budget = 1024u * 1024u;
    /* fx_platform_stop: ui_lock busy -> FX_BUSY, panic=1 -> FX_OK, panic=0 on FAULT -> FX_STATE */
    assert(fxi_ui_try_lock(&own));
    assert(fx_platform_stop(&own, 0u) == FX_BUSY);
    fxi_ui_unlock(&own);
    assert(fx_platform_stop(&own, 1u) == FX_OK);
    assert(fx_platform_stop(&own, 0u) == FX_STATE);
    fx_platform_destroy(&own);

    /* 3. AM154 (nor_redirect_spans.c:98 > -> >=) & AM158 (nor_redirect_spans.c:122 > -> >=): exact UINT64_MAX - bytes non-overflow! */
    {
        extern uint32_t m_nor_desc_max(uint32_t res, FxNorResourceInfo *info);
        FxNorWindow win = {0};
        win.geometry.mapped = UINT64_MAX - 16u;
        win.geometry.bytes = 16u;
        win.geometry.offset = 0u;
        FxNorRedirectPort nport = {0};
        nport.max_resource = 4u;
        nport.describe = m_nor_desc_max;
        nport.window = &win;
        FxNorRedirectDescription ndesc = {0};
        assert(fxi_nor_describe_resource(&nport, 1u, &ndesc) == FX_OK); /* kills AM154! */
        nport.cpu_port = (FxNorCpuPort (*)(const void *))(uintptr_t)0x1000u; /* non-NULL only; never called when code_end<=code_begin -> FX_CAPABILITY! */
        assert(fxi_nor_check_span_target(&nport, UINT64_MAX - 16u, 16u) == FX_CAPABILITY); /* kills AM158 (not FX_BOUNDS)! */
    }
}

int main(void) {
    test_nor_redirect_branches();
    test_native_modules_and_ui_callbacks_events();
    test_rtos_and_platform_extra_branches();
    puts("TEST17_WAVE5_FINAL_BRANCH_OK");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_modules.c',
            ROOT / 'src/native_rtos.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_nor_redirect.c',
            ROOT / 'src/native_ui_callbacks.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/nor_redirect.c',
            ROOT / 'src/nor_redirect_spans.c',
            ROOT / 'src/nor_redirect_shadow.c',
            ROOT / 'src/nor_redirect_file.c',
            ROOT / 'src/nor_redirect_dma.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/services.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/module.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_w5_t17_') as td_s:
            r = _build_and_run(Path(td_s), 't17_final_br', srcs, c_src, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('TEST17_WAVE5_FINAL_BRANCH_OK', r.stdout)


if __name__ == '__main__':
    unittest.main()
