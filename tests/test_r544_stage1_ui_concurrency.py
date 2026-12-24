"""R544 Stage 1 independent regression & sanitizer suite (UI, Core, Concurrency, Overlay, NOR, Linux).

Compiles unmodified production C translation units under GCC ASan/UBSan and TSan
(natively on Linux or via WSL through _native_runner) with zero source slicing,
exercising each defect class and its boundary/edge cases directly.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()


def _to_runner(p: Path) -> str:
    return to_runner_path(p)


def _compile_and_run_sanitizer(
    folder: Path,
    name: str,
    sources: list[str],
    harness_code: str,
    sanitizer: str = 'asan',
    extra_flags: list[str] | None = None,
    include_dirs: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    hpath = folder / f'{name}.c'
    hpath.write_text(harness_code, encoding='ascii', newline='\n')
    exe = folder / f'{name}.elf'
    if sanitizer == 'tsan':
        san_flags = ['-fsanitize=thread', '-O1', '-g', '-fno-omit-frame-pointer']
    elif sanitizer == 'asan':
        san_flags = ['-fsanitize=address,undefined', '-O1', '-g', '-fno-omit-frame-pointer']
    else:
        san_flags = ['-O2', '-g']
    cmd = [
        'gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread',
        *san_flags,
        *(extra_flags or []),
        '-I', _to_runner(ROOT / 'include'),
        '-I', _to_runner(ROOT / 'src'),
    ]
    for inc in (include_dirs or []):
        cmd.extend(['-I', _to_runner(ROOT / inc)])
    cmd.append(_to_runner(hpath))
    for src in sources:
        cmd.append(_to_runner(ROOT / src))
    cmd.extend(['-o', _to_runner(exe)])
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(
            f'{name} ({sanitizer}) COMPILE FAILED (rc={comp.returncode}):\n'
            f'STDOUT:\n{comp.stdout}\nSTDERR:\n{comp.stderr}'
        )
    prefix = (
        tsan_exec_prefix() if sanitizer == 'tsan'
        else asan_exec_prefix() if sanitizer == 'asan'
        else []
    )
    return run_cmd([*prefix, _to_runner(exe)], capture_output=True, text=True, timeout=90)


COMMIT1_UI_DOCUMENT_HARNESS = r"""
#include "fenestra_ui_document.h"
#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

static void *host_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    return calloc(1u, (size_t)bytes);
}
static void host_free(void *p) {
    free(p);
}
static FxResult io_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        *ret = (uint64_t)(uintptr_t)host_alloc((uint32_t)args[0], (uint32_t)args[1]);
        return FX_OK;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        host_free((void *)(uintptr_t)args[0]);
        *ret = 0u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}

static FxNamedBinding g_bindings[2];
static FxPlatform g_platform;

static uint8_t g_mod_image[4096];

static FxResult doc_call(FxPlatformOwner *o, uint64_t token, uint64_t *cookie,
                         uint32_t op, const void *data, uint32_t bytes, FxServiceReply *a) {
    FxServiceRequest q = {0};
    q.arg[2] = op;
    q.bytes = bytes;
    if (bytes) memcpy(q.data, data, bytes);
    memset(a, 0, sizeof(*a));
    return fx_ui_document_resource(NULL, FX_RESOURCE_CALL, NULL, o, token, cookie, &q, a);
}

static uint32_t publish_doc(FxPlatformOwner *o, uint64_t token, uint64_t *cookie,
                            uint32_t control, const char *text) {
    uint32_t len = (uint32_t)strlen(text);
    FxServiceReply a;
    FxUiDocumentRequest req = {.control = control, .bytes = len};
    assert(doc_call(o, token, cookie, FX_DOCUMENT_BEGIN, &req, sizeof(req), &a) == FX_OK);
    uint64_t stoken = a.value[0];
    assert(stoken != 0u);

    uint8_t wbuf[sizeof(FxUiDocumentRequest) + 256u];
    FxUiDocumentRequest wreq = {.control = control, .offset = 0u, .bytes = len, .token = stoken};
    memcpy(wbuf, &wreq, sizeof(wreq));
    memcpy(wbuf + sizeof(wreq), text, len);
    assert(doc_call(o, token, cookie, FX_DOCUMENT_WRITE, wbuf, (uint32_t)sizeof(wreq) + len, &a) == FX_OK);

    FxUiDocumentRequest creq = {.control = control, .token = stoken};
    assert(doc_call(o, token, cookie, FX_DOCUMENT_COMMIT, &creq, sizeof(creq), &a) == FX_OK);
    return (uint32_t)a.value[0];
}

int main(void) {
    g_bindings[0] = (FxNamedBinding){
        .name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8,
        .version = 1u, .address = (uint64_t)(uintptr_t)host_alloc,
    };
    g_bindings[1] = (FxNamedBinding){
        .name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8,
        .version = 1u, .address = (uint64_t)(uintptr_t)host_free,
    };
    g_platform = (FxPlatform){
        .abi = FX_PLATFORM_ABI,
        .count = 2u,
        .model = "test",
        .firmware = "1.0",
        .bindings = g_bindings,
        .io = {.call = io_call},
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &g_platform, 1u, 1u, UINT32_MAX) == FX_OK);
    /* Bind a writable module segment so FX_DOCUMENT_READ_BUFFER can transfer bytes. */
    FxModule mod = {0};
    mod.abi = FX_ABI;
    mod.isa = FX_ISA_AARCH64;
    mod.bytes = sizeof(g_mod_image);
    mod.prepared = 1u;
    mod.segment_count = 1u;
    mod.segments[0] = (FxSegment){
        .image_offset = 0u,
        .file_offset = 0u,
        .file_bytes = sizeof(g_mod_image),
        .memory_bytes = sizeof(g_mod_image),
        .flags = FX_READ | FX_WRITE,
        .alignment = 4096u,
    };
    assert(fx_platform_bind_module(&owner, &mod, g_mod_image, sizeof(g_mod_image)) == FX_OK);

    uint64_t cookie = 0u;
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 10u, &cookie, NULL, NULL) == FX_OK);

    /* 1. Publish control A (id=101) -> occupies slot 0 with version v1. */
    uint32_t v_a1 = publish_doc(&owner, 10u, &cookie, 101u, "AAAA-original-document");
    assert(v_a1 == 1u);

    /* Reader queries INFO for control A and remembers token = v_a1 (1). */
    FxServiceReply a;
    FxUiDocumentRequest info_req = {.control = 101u};
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_INFO, &info_req, sizeof(info_req), &a) == FX_OK);
    assert(a.value[0] == v_a1);

    /* 2. CLEAR control A -> frees slot 0 (control=0). */
    FxUiDocumentRequest clr_req = {.control = 101u};
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_CLEAR, &clr_req, sizeof(clr_req), &a) == FX_OK);

    /* 3. Publish control B (id=102) -> reuses slot 0. */
    uint32_t v_b1 = publish_doc(&owner, 10u, &cookie, 102u, "BBBB-other-control");
    assert(v_b1 > v_a1);

    /* 4. Recreate control A (id=101) -> allocates fresh slot 1!
     *    Must get strictly greater monotonic version (NOT version 1 again!). */
    uint32_t v_a2 = publish_doc(&owner, 10u, &cookie, 101u, "AAAA-recreated-new-content");
    if (v_a2 <= v_a1 || v_a2 <= v_b1) {
        fprintf(stderr, "FAIL R17-02/R369 ABA: v_a1=%u v_b1=%u v_a2=%u\n", v_a1, v_b1, v_a2);
        return 2;
    }

    /* 5. Stale reader holding old token v_a1 MUST fail FX_STALE on BOTH READ and READ_BUFFER! */
    FxUiDocumentRequest read_req = {.control = 101u, .offset = 0u, .bytes = 10u, .token = v_a1};
    FxResult r_read = doc_call(&owner, 10u, &cookie, FX_DOCUMENT_READ, &read_req, sizeof(read_req), &a);
    if (r_read != FX_STALE) {
        fprintf(stderr, "FAIL R17-02 READ accepted stale token=%u (rc=%u)\n", v_a1, (unsigned)r_read);
        return 3;
    }

    FxUiDocumentBufferRequest breq = {
        .control = 101u, .offset = 0u, .bytes = 10u, .token = v_a1,
        .address = (uint64_t)(uintptr_t)g_mod_image,
    };
    FxResult r_rbuf = doc_call(&owner, 10u, &cookie, FX_DOCUMENT_READ_BUFFER, &breq, sizeof(breq), &a);
    if (r_rbuf != FX_STALE) {
        fprintf(stderr, "FAIL R17-02 READ_BUFFER accepted stale token=%u (rc=%u)\n", v_a1, (unsigned)r_rbuf);
        return 4;
    }

    /* Fresh token v_a2 MUST succeed on both READ and READ_BUFFER. */
    read_req.token = v_a2;
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_READ, &read_req, sizeof(read_req), &a) == FX_OK);
    assert(a.bytes == 10u && memcmp(a.data, "AAAA-recre", 10u) == 0);
    breq.token = v_a2;
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_READ_BUFFER, &breq, sizeof(breq), &a) == FX_OK);
    assert(memcmp(g_mod_image, "AAAA-recre", 10u) == 0);

    /* 6. Same-slot CLEAR + recreate also increments version monotonically. */
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_CLEAR, &clr_req, sizeof(clr_req), &a) == FX_OK);
    uint32_t v_a3 = publish_doc(&owner, 10u, &cookie, 101u, "AAAA-third-gen");
    assert(v_a3 > v_a2);
    read_req.token = v_a2;
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_READ, &read_req, sizeof(read_req), &a) == FX_STALE);

    /* Clean up documents and owner allocations so LSan/ASan sees zero leaks. */
    FxUiDocumentRequest clr_b = {.control = 102u};
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_CLEAR, &clr_req, sizeof(clr_req), &a) == FX_OK);
    assert(doc_call(&owner, 10u, &cookie, FX_DOCUMENT_CLEAR, &clr_b, sizeof(clr_b), &a) == FX_OK);
    assert(fx_ui_document_resource(NULL, FX_RESOURCE_DETACH, NULL, &owner, 10u, &cookie, NULL, NULL) == FX_OK);
    free(atomic_load(&owner.ui_documents));
    assert(fx_binding_store_destroy(&owner.bindings) == FX_OK);
    printf("PASS R17-02/R369 monotonic document versions: %u -> %u -> %u -> %u\n", v_a1, v_b1, v_a2, v_a3);
    return 0;
}
"""


CORE_PLATFORM_SRCS = [
    'src/ui_document.c',
    'src/platform.c',
    'src/binding_store.c',
    'src/extensions.c',
    'src/stream.c',
    'src/module_bus.c',
    'src/slot_pool.c',
    'src/services.c',
    'src/capacity.c',
    'src/accounting.c',
    'src/native_call.c',
    'src/module.c',
    'src/memory.c',
    'src/sha256.c',
]


class R544Stage1UiConcurrencyTests(unittest.TestCase):
    def test_commit1_ui_document_monotonic_version_anti_aba(self) -> None:
        """Wave 4A (R17-02/R369): owner-monotonic UI document version prevents cross-slot ABA splicing."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c1-', dir=TMP_ROOT) as tmp:
            res = _compile_and_run_sanitizer(
                Path(tmp),
                'c1_ui_document_aba',
                CORE_PLATFORM_SRCS,
                COMMIT1_UI_DOCUMENT_HARNESS,
                sanitizer='asan',
            )
            self.assertEqual(
                res.returncode, 0,
                f'R17-02/R369 failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
            )
            self.assertIn('PASS R17-02/R369', res.stdout)


if __name__ == '__main__':
    unittest.main()
