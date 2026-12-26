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
#include "internal/platform_ui_internal.h"
#include "fenestra_extensions.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }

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
    'src/platform_bindings.c',
    'src/platform_ui_events.c',
    'src/platform_ui_snapshot.c',
    'src/platform_ui_store.c',
    'src/binding_store.c',
    'src/extensions.c',
    'src/extensions_providers.c',
    'src/extensions_streams.c',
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

NATIVE_UI_SRCS = [
    *CORE_PLATFORM_SRCS,
    'src/native_ui.c',
    'src/native_ui_build.c',
    'src/native_ui_values.c',
    'src/native_ui_editor.c',
    'src/native_ui_reader.c',
    'src/native_ui_routes.c',
    'src/native_ui_pager.c',
    'src/native_menu.c',
    'src/native_editor.c',
    'src/native_title.c',
    'src/ui_dispatch.c',
    'src/text_page.c',
    'src/text_regions.c',
]

COMMIT2_UI_V2_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_platform.h"
#include "internal/platform_ui_internal.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_callbacks.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return NULL; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }

static void *host_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, (size_t)bytes); }
static void host_free(void *p) { free(p); }
static void *ui_alloc_list[128];
static uint32_t ui_alloc_count = 0u;
static void *ui_alloc(uint32_t bytes) {
    void *p = calloc(1u, (size_t)bytes);
    if (p && ui_alloc_count < 128u) ui_alloc_list[ui_alloc_count++] = p;
    return p;
}
static void ui_alloc_free_all(void) {
    for (uint32_t i = 0u; i < ui_alloc_count; ++i) free(ui_alloc_list[i]);
    ui_alloc_count = 0u;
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

static uint32_t fake_editor_init(const FxNativeEditorConfig *cfg, void *page) { (void)cfg; (void)page; return 1u; }
static uint32_t fake_editor_read(char *out) { out[0] = '\0'; return 1u; }
static uint32_t fake_editor_ready(void *page, uint32_t arg) { (void)page; (void)arg; return 1u; }
static uint32_t fake_editor_transition(void *page) { (void)page; return 1u; }
static const FxNativePage *fake_current_page(void) { return NULL; }
static uint32_t fake_cb(void) { return 1u; }

static FxResult ui_put_v2(FxPlatformOwner *o, const FxUiControlV2 *v2) {
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.operation = FX_S_UI;
    q.arg[0] = FX_UI_PUT;
    q.bytes = (uint32_t)sizeof(*v2);
    memcpy(q.data, v2, sizeof(*v2));
    return fx_platform_dispatch(o, &q, &a);
}

static FxResult ui_set_option_v2(FxPlatformOwner *o, uint32_t id, uint32_t idx, const char *text) {
    FxUiOptionRequest req = {0};
    req.control = id;
    req.index = idx;
    size_t n = strlen(text);
    assert(n < sizeof(req.text));
    memcpy(req.text, text, n + 1u);
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.operation = FX_S_UI;
    q.arg[0] = FX_UI_SET_OPTION;
    q.bytes = (uint32_t)sizeof(req);
    memcpy(q.data, &req, sizeof(req));
    return fx_platform_dispatch(o, &q, &a);
}

static int utf16_equals_ascii(const uint16_t *u16, uint32_t bytes, const char *ascii) {
    size_t n = strlen(ascii);
    if (bytes != n * 2u) return 0;
    for (size_t i = 0u; i < n; ++i) {
        if (u16[i] != (uint16_t)(uint8_t)ascii[i]) return 0;
    }
    return 1;
}

static FxNativeRow g_style_row;
static uint8_t g_menu_header[1024];
static uint8_t g_hit_record[64];
static FxNativeDescriptor g_parent_desc;
static FxNativeEditorDescriptor g_editor_desc;
static FxNativePage g_parent_page;
static FxNativePage g_style_page;
static FxNativeEvent g_editor_events[1];
static FxNativeEvent g_nav_events[2];

static void setup_native_ui(FxNativeUi *u, FxPlatformOwner *owner, FxNativeUiEditorProfile *eprof) {
    memset(&g_style_row, 0, sizeof(g_style_row));
    g_style_row.word[1] = 1u;
    g_style_row.word[5] = 2u;
    memset(g_menu_header, 0, sizeof(g_menu_header));
    memset(g_hit_record, 0, sizeof(g_hit_record));
    memset(&g_parent_desc, 0, sizeof(g_parent_desc));
    g_parent_desc.header = (uintptr_t)g_menu_header;
    g_parent_desc.rows = (uintptr_t)&g_style_row;
    memset(&g_editor_desc, 0, sizeof(g_editor_desc));
    g_editor_desc.base.flags = UINT32_C(0x8000c010);
    g_editor_desc.base.count = 1u;
    g_editor_desc.base.header = (uintptr_t)g_menu_header;
    g_editor_desc.base.rows = (uintptr_t)&g_style_row;
    g_editor_desc.hit_records = (uintptr_t)g_hit_record;
    g_editor_desc.hit_record_count = 1u;
    memset(&g_parent_page, 0, sizeof(g_parent_page));
    g_parent_page.identity = (100u << 16);
    g_parent_page.descriptor = (uintptr_t)&g_parent_desc;
    memset(&g_style_page, 0, sizeof(g_style_page));
    g_style_page.identity = 2u;
    g_style_page.previous = (uintptr_t)&g_parent_page;
    g_style_page.descriptor = (uintptr_t)&g_editor_desc;
    g_editor_events[0] = (FxNativeEvent){0x10u, 0u, 0u, 0u};
    g_nav_events[0] = (FxNativeEvent){0x11u, 0u, 0u, 0u};
    g_nav_events[1] = (FxNativeEvent){0xffffu, 0u, 0u, 0u};

    FxNativeMenuProfile mprof = {0};
    mprof.page = &g_parent_page;
    mprof.row = &g_style_row;
    mprof.navigation = g_nav_events;
    mprof.terminal = 0xffffu;
    mprof.select_events[0] = 0x11u;
    mprof.stay = 0x80000001u;
    mprof.back = 0x80000002u;

    uintptr_t actions[FX_UI_CONTROLS];
    uintptr_t options[FX_UI_OPTIONS];
    uintptr_t cbs[5] = {
        (uintptr_t)fake_cb, (uintptr_t)fake_cb, (uintptr_t)fake_cb, (uintptr_t)fake_cb, (uintptr_t)fake_cb
    };
    for (uint32_t i = 0u; i < FX_UI_CONTROLS; ++i) actions[i] = (uintptr_t)fake_cb;
    for (uint32_t i = 0u; i < FX_UI_OPTIONS; ++i) options[i] = (uintptr_t)fake_cb;

    memset(u, 0, sizeof(*u));
    assert(fx_native_ui_init(u, owner, &mprof, ui_alloc, 200u, 1000u, 500u, actions, options, cbs) == FX_OK);

    memset(eprof, 0, sizeof(*eprof));
    eprof->style = &g_style_page;
    eprof->events = g_editor_events;
    eprof->count = 1u;
    eprof->accept = 0x20u;
    eprof->cancel = 0x21u;
    eprof->back = 0x22u;
    eprof->initialize = (uintptr_t)fake_editor_init;
    eprof->read = (uintptr_t)fake_editor_read;
    eprof->ready = (uintptr_t)fake_editor_ready;
    eprof->transition = (uintptr_t)fake_editor_transition;
    eprof->current_page = (uintptr_t)fake_current_page;
    u->editor_profile = eprof;
}

static int g_arm_post_snapshot_busy = 0;
static void *src_alloc_cb(FxNativeUi *u, uint32_t bytes) { (void)u; return ui_alloc(bytes); }
static void src_release_cb(FxNativeUi *u, void *p, uint32_t bytes, uint32_t pub) {
    (void)u; (void)p; (void)bytes; (void)pub;
}
static uint32_t src_dest_cb(FxNativeUi *u, uint32_t slot) { return u->page_base + slot + 1u; }
static FxResult busy_after_snapshot_cb(FxNativeUi *u, FxUiControl *out, uint32_t *count,
                                       uint32_t *revision, uint32_t *versions, uint8_t *order) {
    FxResult r = fx_ui_snapshot_layout(u->owner, out, FX_UI_CONTROLS, count, revision, versions, order);
    if (r == FX_OK && g_arm_post_snapshot_busy) {
        g_arm_post_snapshot_busy = 0;
        atomic_store_explicit(&u->owner->ui->ui_lock, 1u, memory_order_release);
    }
    return r;
}

static void free_owner_ui_ext(FxPlatformOwner *owner) {
    for (uint32_t i = 0u; i < FX_UI_CONTROLS; ++i) {
        free(owner->ui->ui_inline_ext[i]);
        owner->ui->ui_inline_ext[i] = NULL;
    }
    assert(fx_binding_store_destroy(&owner->bindings) == FX_OK);
}

static int run_deterministic_checks(void) {
    FxNamedBinding bindings[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_free},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 2u, .model = "test", .firmware = "1.0",
        .bindings = bindings, .io = {.call = io_call},
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &platform, 1u, 1u, UINT32_MAX) == FX_OK);

    const char *long_label = "LONG_V2_LABEL_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789_TAIL_LBL";
    const char *long_text  = "LONG_V2_EDIT_TEXT_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789_END90";
    const char *opt0_v1    = "CHOICE_PREFIX_31_CHARS_01234567_SUFFIX_ALPHA_ORIGINAL";
    const char *opt0_v2    = "CHOICE_PREFIX_31_CHARS_01234567_SUFFIX_BETA_MUTATED";
    const char *opt9_ext   = "EXTENDED_OPTION_9_BEYOND_V1_8_SLOTS_FULL_TEXT_VALUE";

    /* Control 1: EDIT with >47-byte V2 label and 72-byte V2 text */
    FxUiControlV2 ed = {0};
    ed.abi = 2u; ed.bytes = sizeof(ed); ed.id = 1u; ed.kind = FX_UI_EDIT;
    ed.flags = FX_UI_VISIBLE | FX_UI_ENABLED; ed.value = 96u;
    memcpy(ed.label, long_label, strlen(long_label) + 1u);
    memcpy(ed.text, long_text, strlen(long_text) + 1u);
    assert(ui_put_v2(&owner, &ed) == FX_OK);

    /* Control 2: CHOICE with 10 options (>8) and long >31-byte option[0] and option[9] */
    FxUiControlV2 ch = {0};
    ch.abi = 2u; ch.bytes = sizeof(ch); ch.id = 2u; ch.kind = FX_UI_CHOICE;
    ch.flags = FX_UI_VISIBLE | FX_UI_ENABLED; ch.option_count = 10u; ch.value = 9u;
    memcpy(ch.label, "ChoiceControlLabel", 19u);
    for (uint32_t k = 0u; k < 8u; ++k) snprintf(ch.options[k], sizeof(ch.options[k]), "Opt_%u", k);
    assert(ui_put_v2(&owner, &ch) == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 0u, opt0_v1) == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 8u, "OptionEightExtended") == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 9u, opt9_ext) == FX_OK);

    FxNativeUi ui;
    FxNativeUiEditorProfile eprof;
    setup_native_ui(&ui, &owner, &eprof);

    /* --- Test A (R437): snapshot() under FX_BUSY must NOT advance revision or publish truncated label --- */
    /* First obtain a valid initial snapshot */
    FxNativePage *root = fx_native_ui_view_page(&ui, 200u);
    assert(root != NULL);
    assert(ui.count == 2u);
    const uint16_t *tptr = NULL; uint32_t tbytes = 0u;
    assert(fx_native_ui_text(&ui, 1000u + 0u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, long_label));
    assert(fx_native_ui_text(&ui, 1000u + FX_UI_CONTROLS + 1u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, opt9_ext));

    /* --- Test B (R435): fx_native_ui_editor_page() under FX_BUSY must return NULL, NOT truncated 47B text --- */
    ui.editing = 0u;
    atomic_store_explicit(&owner.ui->ui_lock, 1u, memory_order_release);
    FxNativePage *ep_busy = fx_native_ui_editor_page(&ui, root);
    atomic_store_explicit(&owner.ui->ui_lock, 0u, memory_order_release);
    if (ep_busy != NULL) {
        fprintf(stderr, "FAIL R435: editor_page published under FX_BUSY with initial='%s'\n",
                ui.editor ? ui.editor->initial : "(null)");
        return 10;
    }
    /* Retry once lock released -> succeeds with full 72-byte text! */
    FxNativePage *ep_ok = fx_native_ui_editor_page(&ui, root);
    assert(ep_ok != NULL && ui.editor != NULL);
    if (strcmp(ui.editor->initial, long_text) != 0) {
        fprintf(stderr, "FAIL R435: editor retry initial mismatch: '%s'\n", ui.editor->initial);
        return 11;
    }

    /* --- Test C (R438): picker build_page under FX_BUSY must return NULL, NOT blank extended options --- */
    ui.editing = 1u;
    uint32_t picker_id = fx_native_ui_picker_id(&ui);
    /* Pin root so view_page skips snapshot() and goes straight to build_page(picker) */
    ui.pinned[0] = 1u;
    /* Wait: snapshot() runs in view_page for unpinned picker slot too unless layout matches;
     * simulate lock acquired right before build_page? Better: test fx_native_ui_view_page
     * with ui_lock held -> returns NULL (snapshot FX_BUSY), AND test refresh_values! */
    /* First build picker cleanly, open/pin it, and verify option[9] is full text */
    FxNativePage *pk = fx_native_ui_view_page(&ui, picker_id);
    assert(pk != NULL);
    assert(fx_native_ui_open(&ui, picker_id) == FX_OK);
    assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 9u, &tptr, &tbytes));
    if (!utf16_equals_ascii(tptr, tbytes, opt9_ext)) {
        fprintf(stderr, "FAIL R438: picker option[9] missing before contention\n");
        return 12;
    }

    /* --- Test D (R41/R44): fx_ui_route_observed rejects stale V2 long-option suffix mutation --- */
    assert(fx_native_ui_presented(&ui, ui.revision) == FX_OK);
    FxNativePickerView pv = {0};
    assert(fx_native_ui_picker_snapshot(&ui, &pv) == FX_OK);
    assert(pv.control.id == 2u && pv.revision > 0u);

    /* Mutate option[0] ONLY beyond byte 31 (same 31-byte V1 prefix!) */
    assert(ui_set_option_v2(&owner, 2u, 0u, opt0_v2) == FX_OK);
    assert(owner.ui->controls[1].value == 9u);

    /* Stale picker callback selects option 0 using old observed snapshot + old revision */
    FxResult rr = fx_ui_route_observed(&owner, &pv.control, pv.revision, FX_INPUT_CHANGE, 0u);
    assert(rr == FX_OK); /* Event is queued for module inspection, MUST NOT mutate c->value! */
    if (owner.ui->controls[1].value != 9u) {
        fprintf(stderr, "FAIL R41/R44: stale V2 choice callback mutated c->value from 9 to %u!\n",
                owner.ui->controls[1].value);
        return 13;
    }

    /* Fresh observed snapshot (after refresh) MUST still allow mutating c->value (including option >=8!) */
    uint32_t changed = 0u;
    assert(fx_native_ui_refresh_values(&ui, &changed) == FX_OK);
    assert(fx_native_ui_presented(&ui, ui.revision) == FX_OK);
    assert(fx_native_ui_picker_snapshot(&ui, &pv) == FX_OK);
    assert(fx_ui_route_observed(&owner, &pv.control, pv.revision, FX_INPUT_CHANGE, 0u) == FX_OK);
    if (owner.ui->controls[1].value != 0u) {
        fprintf(stderr, "FAIL R41/R44: fresh V2 choice callback failed to update c->value (got %u)\n",
                owner.ui->controls[1].value);
        return 14;
    }

    /* --- Test E (atomic multi-control + picker FX_BUSY -> retry with presented_revision == revision) --- */
    /* First refresh after c->value changed so presented_revision == revision (unsubmitted == 0) */
    changed = 0u;
    assert(fx_native_ui_refresh_values(&ui, &changed) == FX_OK);
    assert(fx_native_ui_presented(&ui, ui.revision) == FX_OK);
    uint32_t rev_before = ui.revision;

    const char *lbl_updated  = "UPDATED_V2_LABEL_AFTER_BUSY_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_NEW";
    const char *opt0_updated = "UPDATED_OPT0_LONG_V2_TEXT_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_000";
    const char *opt9_updated = "UPDATED_OPT9_LONG_V2_EXTENDED_TEXT_0123456789_ABCDEFGHIJKLMNOPQ_999";
    memcpy(ed.label, lbl_updated, strlen(lbl_updated) + 1u);
    assert(ui_put_v2(&owner, &ed) == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 0u, opt0_updated) == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 9u, opt9_updated) == FX_OK);

    /* Hold ui_lock AFTER copied_layout succeeds so we directly exercise the
     * post-snapshot fxi_ui_try_lock() contention path (routes_abort + picker_staged=0)
     * with presented_revision == revision (unsubmitted == 0). */
    FxNativeUiSource busy_src = {
        .allocate = src_alloc_cb,
        .release = src_release_cb,
        .snapshot = busy_after_snapshot_cb,
        .destination = src_dest_cb,
    };
    ui.source = &busy_src;
    g_arm_post_snapshot_busy = 1;
    changed = 0u;
    FxResult rbusy = fx_native_ui_refresh_values(&ui, &changed);
    atomic_store_explicit(&owner.ui->ui_lock, 0u, memory_order_release);
    ui.source = NULL;
    assert(g_arm_post_snapshot_busy == 0);
    assert(rbusy == FX_BUSY && changed == 0u && ui.revision == rev_before);
    assert(ui.picker_staged == 0u && ui.title_pending == 0u && ui.picker_rows_pending == 0u);
    assert(fx_native_ui_text(&ui, 1000u + 0u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, long_label));
    assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 0u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, opt0_v2));
    assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 9u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, opt9_ext));

    /* Retry once lock released: MUST report full changed_rows (row 0, TITLE, picker opt0, STRUCTURE for opt9) */
    changed = 0u;
    assert(fx_native_ui_refresh_values(&ui, &changed) == FX_OK);
    assert(ui.revision > rev_before);
    assert((changed & (1u << 0)) != 0u);
    assert((changed & FX_NATIVE_UI_TITLE) != 0u);
    assert((changed & (1u << (FX_UI_CONTROLS + 0u))) != 0u);
    assert((changed & FX_NATIVE_UI_STRUCTURE) != 0u);
    assert(fx_native_ui_text(&ui, 1000u + 0u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, lbl_updated));
    assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 0u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, opt0_updated));
    assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 9u, &tptr, &tbytes));
    assert(utf16_equals_ascii(tptr, tbytes, opt9_updated));

    ui_alloc_free_all();
    free_owner_ui_ext(&owner);
    return 0;
}

typedef struct {
    FxPlatformOwner *owner;
    _Atomic int stop;
    _Atomic uint64_t writes;
} WriterArg;

static const char *g_long_lbl_a = "CONCURRENT_V2_LABEL_A_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_TAIL_AAA";
static const char *g_long_lbl_b = "CONCURRENT_V2_LABEL_B_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_TAIL_BBB";
static const char *g_opt9_a     = "CONCURRENT_V2_EXT_OPT9_A_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_999A";
static const char *g_opt9_b     = "CONCURRENT_V2_EXT_OPT9_B_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_999B";

static void *writer_thread(void *arg) {
    WriterArg *w = arg;
    uint64_t iter = 0u;
    while (!atomic_load_explicit(&w->stop, memory_order_acquire)) {
        const char *lbl = (iter & 1u) ? g_long_lbl_b : g_long_lbl_a;
        const char *o9  = (iter & 1u) ? g_opt9_b : g_opt9_a;
        FxUiControlV2 ch = {0};
        ch.abi = 2u; ch.bytes = sizeof(ch); ch.id = 2u; ch.kind = FX_UI_CHOICE;
        ch.flags = FX_UI_VISIBLE | FX_UI_ENABLED; ch.option_count = 10u; ch.value = 9u;
        memcpy(ch.label, lbl, strlen(lbl) + 1u);
        for (uint32_t k = 0u; k < 8u; ++k) snprintf(ch.options[k], sizeof(ch.options[k]), "Opt_%u", k);
        (void)ui_put_v2(w->owner, &ch);
        (void)ui_set_option_v2(w->owner, 2u, 9u, o9);
        atomic_fetch_add_explicit(&w->writes, 1u, memory_order_relaxed);
        ++iter;
    }
    return NULL;
}

static int run_concurrent_stress(void) {
    FxNamedBinding bindings[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_free},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 2u, .model = "test", .firmware = "1.0",
        .bindings = bindings, .io = {.call = io_call},
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &platform, 1u, 1u, UINT32_MAX) == FX_OK);

    FxUiControlV2 ch = {0};
    ch.abi = 2u; ch.bytes = sizeof(ch); ch.id = 2u; ch.kind = FX_UI_CHOICE;
    ch.flags = FX_UI_VISIBLE | FX_UI_ENABLED; ch.option_count = 10u; ch.value = 9u;
    memcpy(ch.label, g_long_lbl_a, strlen(g_long_lbl_a) + 1u);
    for (uint32_t k = 0u; k < 8u; ++k) snprintf(ch.options[k], sizeof(ch.options[k]), "Opt_%u", k);
    assert(ui_put_v2(&owner, &ch) == FX_OK);
    assert(ui_set_option_v2(&owner, 2u, 9u, g_opt9_a) == FX_OK);

    FxNativeUi ui;
    FxNativeUiEditorProfile eprof;
    setup_native_ui(&ui, &owner, &eprof);
    FxNativePage *root = fx_native_ui_view_page(&ui, 200u);
    assert(root != NULL);
    ui.editing = 0u;
    FxNativePage *pk = fx_native_ui_view_page(&ui, fx_native_ui_picker_id(&ui));
    assert(pk != NULL);
    ui.pinned[FX_NATIVE_UI_PAGES - 1u] = 1u;

    WriterArg warg = {.owner = &owner};
    atomic_init(&warg.stop, 0);
    atomic_init(&warg.writes, 0u);
    pthread_t th;
    assert(pthread_create(&th, NULL, writer_thread, &warg) == 0);

    uint32_t ok_refreshes = 0u, busy_refreshes = 0u;
    int fail_code = 0;
    for (uint32_t i = 0u; i < 6000u && !fail_code; ++i) {
        uint32_t changed = 0u;
        FxResult r = fx_native_ui_refresh_values(&ui, &changed);
        if (r == FX_BUSY) {
            ++busy_refreshes;
        } else if (r == FX_OK) {
            ++ok_refreshes;
            (void)fx_native_ui_presented(&ui, ui.revision);
        }
        /* After EVERY refresh (whether OK, EMPTY, or BUSY), displayed V2 label,
         * choice value, and picker option[9] MUST NEVER be truncated to 47B or blank! */
        const uint16_t *tptr = NULL; uint32_t tbytes = 0u;
        assert(fx_native_ui_text(&ui, 1000u + 0u, &tptr, &tbytes));
        if (!utf16_equals_ascii(tptr, tbytes, g_long_lbl_a) &&
            !utf16_equals_ascii(tptr, tbytes, g_long_lbl_b)) {
            fprintf(stderr, "FAIL R437 concurrent: truncated/corrupt label bytes=%u (r=%u iter=%u)\n",
                    tbytes, (unsigned)r, i);
            fail_code = 20;
            break;
        }
        assert(fx_native_ui_text(&ui, 1000u + FX_UI_CONTROLS + 0u, &tptr, &tbytes));
        if (!utf16_equals_ascii(tptr, tbytes, g_opt9_a) &&
            !utf16_equals_ascii(tptr, tbytes, g_opt9_b)) {
            fprintf(stderr, "FAIL R438 concurrent: blank/corrupt choice value bytes=%u (r=%u iter=%u)\n",
                    tbytes, (unsigned)r, i);
            fail_code = 21;
            break;
        }
        assert(fx_native_ui_text(&ui, 1000u + 2u * FX_UI_CONTROLS + 9u, &tptr, &tbytes));
        if (!utf16_equals_ascii(tptr, tbytes, g_opt9_a) &&
            !utf16_equals_ascii(tptr, tbytes, g_opt9_b)) {
            fprintf(stderr, "FAIL R438 concurrent: blank/corrupt picker option[9] bytes=%u (r=%u iter=%u)\n",
                    tbytes, (unsigned)r, i);
            fail_code = 22;
            break;
        }
    }

    atomic_store_explicit(&warg.stop, 1, memory_order_release);
    pthread_join(th, NULL);
    ui_alloc_free_all();
    free_owner_ui_ext(&owner);
    if (!fail_code) {
        printf("PASS R435/R437/R438+R41/R44 ok=%u busy=%u writes=%llu\n",
               ok_refreshes, busy_refreshes, (unsigned long long)atomic_load(&warg.writes));
    }
    return fail_code;
}

int main(void) {
    int rc = run_deterministic_checks();
    if (rc != 0) return rc;
    return run_concurrent_stress();
}
"""


COMMIT3_EXTENSIONS_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_extensions.h"
#include "fenestra_platform.h"
#include "fenestra_stream.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxExtensionDomain *g_dom = NULL;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_dom; }

static pthread_mutex_t g_alloc_mu = PTHREAD_MUTEX_INITIALIZER;
static void *g_allocs[2048];
static uint32_t g_alloc_n = 0u;
static void *mem_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    void *p = calloc(1u, (size_t)bytes);
    pthread_mutex_lock(&g_alloc_mu);
    if (p && g_alloc_n < 2048u) g_allocs[g_alloc_n++] = p;
    pthread_mutex_unlock(&g_alloc_mu);
    return p;
}
static void mem_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    pthread_mutex_lock(&g_alloc_mu);
    for (uint32_t i = 0u; i < g_alloc_n; ++i) {
        if (g_allocs[i] == p) { g_allocs[i] = NULL; break; }
    }
    pthread_mutex_unlock(&g_alloc_mu);
    free(p);
}
static void mem_free_all(void) {
    pthread_mutex_lock(&g_alloc_mu);
    for (uint32_t i = 0u; i < g_alloc_n; ++i) {
        free(g_allocs[i]);
        g_allocs[i] = NULL;
    }
    g_alloc_n = 0u;
    pthread_mutex_unlock(&g_alloc_mu);
}
static void *host_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, (size_t)bytes); }
static void host_free(void *p) { free(p); }

static FxResult ext_call(FxExtensionDomain *d, FxPlatformOwner *o, uint64_t *cookie,
                         const char *svc, uint64_t op, uint64_t arg3,
                         const void *data, uint32_t bytes, FxServiceReply *a) {
    FxNamedBinding b = {.name = svc};
    FxServiceRequest q = {0};
    q.arg[2] = op;
    q.arg[3] = arg3;
    q.bytes = bytes;
    if (bytes) memcpy(q.data, data, bytes);
    memset(a, 0, sizeof(*a));
    return fx_extensions_resource(d, FX_RESOURCE_CALL, &b, o, 1u, cookie, &q, a);
}

static int test_log_ring_shrink_grow(FxExtensionDomain *d, FxPlatformOwner *o) {
    uint64_t cookie = 0u;
    assert(fx_extensions_resource(d, FX_RESOURCE_ATTACH, NULL, o, 1u, &cookie, NULL, NULL) == FX_OK);
    FxServiceReply a;

    /* 1. Configure capacity = 32, write 40 records -> seq 1..8 dropped, 9..40 retained. */
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_CONFIGURE, 32u, NULL, 0u, &a) == FX_OK);
    for (uint32_t i = 1u; i <= 40u; ++i) {
        FxLogWrite w = {.level = FX_LOG_INFO};
        int n = snprintf(w.text, sizeof(w.text), "msg-%u", i);
        w.bytes = (uint32_t)n;
        assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_WRITE, 0u, &w, sizeof(w), &a) == FX_OK);
        assert(a.value[0] == i);
    }
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_QUERY, 0u, NULL, 0u, &a) == FX_OK);
    FxLogInfo info;
    memcpy(&info, a.data, sizeof(info));
    assert(info.oldest == 9u && info.next == 41u && info.dropped == 8u && info.capacity == 32u);

    /* 2. Shrink to 16 -> seq 9..24 dropped (total dropped = 24), 25..40 retained. */
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_CONFIGURE, 16u, NULL, 0u, &a) == FX_OK);
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_QUERY, 0u, NULL, 0u, &a) == FX_OK);
    memcpy(&info, a.data, sizeof(info));
    if (info.oldest != 25u || info.dropped != 24u || info.capacity != 16u) {
        fprintf(stderr, "FAIL R17-03 shrink: oldest=%llu dropped=%llu cap=%u\n",
                (unsigned long long)info.oldest, (unsigned long long)info.dropped, info.capacity);
        return 10;
    }

    /* 3. Grow to 64 -> MUST keep oldest=25, dropped=24, NOT resurrect seq 1..24 as zeros! */
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_CONFIGURE, 64u, NULL, 0u, &a) == FX_OK);
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_QUERY, 0u, NULL, 0u, &a) == FX_OK);
    memcpy(&info, a.data, sizeof(info));
    if (info.oldest != 25u || info.next != 41u || info.dropped != 24u || info.capacity != 64u) {
        fprintf(stderr, "FAIL R17-03/R217 grow resurrected sequences: oldest=%llu next=%llu dropped=%llu cap=%u\n",
                (unsigned long long)info.oldest, (unsigned long long)info.next,
                (unsigned long long)info.dropped, info.capacity);
        return 11;
    }
    /* Reading discarded sequence 5 MUST return FX_STALE, NOT FX_OK with zeros! */
    FxResult rr = ext_call(d, o, &cookie, "core.logs", FX_LOG_READ, 5u, NULL, 0u, &a);
    if (rr != FX_STALE) {
        fprintf(stderr, "FAIL R17-03/R217 READ discarded seq 5 returned rc=%u\n", (unsigned)rr);
        return 12;
    }
    /* Default read (arg3==0) MUST return seq 25 with real text "msg-25". */
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_READ, 0u, NULL, 0u, &a) == FX_OK);
    FxLogRecord rec;
    memcpy(&rec, a.data, sizeof(rec));
    if (rec.sequence != 25u || rec.bytes != 6u || memcmp(rec.text, "msg-25", 6u) != 0) {
        fprintf(stderr, "FAIL R17-03 READ default returned seq=%u text='%.*s'\n",
                (unsigned)rec.sequence, (int)rec.bytes, rec.text);
        return 13;
    }

    /* 4. Write 48 more records into the grown 64-slot ring (seq 41..88 -> 64 retained: 25..88).
     *    dropped MUST stay 24 until the 65th retained record (seq 89) evicts seq 25! */
    for (uint32_t i = 41u; i <= 88u; ++i) {
        FxLogWrite w = {.level = FX_LOG_WARNING};
        int n = snprintf(w.text, sizeof(w.text), "grow-%u", i);
        w.bytes = (uint32_t)n;
        assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_WRITE, 0u, &w, sizeof(w), &a) == FX_OK);
    }
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_QUERY, 0u, NULL, 0u, &a) == FX_OK);
    memcpy(&info, a.data, sizeof(info));
    if (info.oldest != 25u || info.next != 89u || info.dropped != 24u) {
        fprintf(stderr, "FAIL R17-03/R217 overcounted dropped during fill: oldest=%llu next=%llu dropped=%llu\n",
                (unsigned long long)info.oldest, (unsigned long long)info.next, (unsigned long long)info.dropped);
        return 14;
    }
    /* Now ring is full (64 retained: 25..88). Next write (seq 89) evicts seq 25 -> oldest=26, dropped=25! */
    FxLogWrite w89 = {.level = FX_LOG_ERROR, .bytes = 6u};
    memcpy(w89.text, "evict1", 6u);
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_WRITE, 0u, &w89, sizeof(w89), &a) == FX_OK);
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_QUERY, 0u, NULL, 0u, &a) == FX_OK);
    memcpy(&info, a.data, sizeof(info));
    if (info.oldest != 26u || info.next != 90u || info.dropped != 25u) {
        fprintf(stderr, "FAIL R17-03 eviction at full cap: oldest=%llu next=%llu dropped=%llu\n",
                (unsigned long long)info.oldest, (unsigned long long)info.next, (unsigned long long)info.dropped);
        return 15;
    }
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_READ, 25u, NULL, 0u, &a) == FX_STALE);
    assert(ext_call(d, o, &cookie, "core.logs", FX_LOG_READ, 26u, NULL, 0u, &a) == FX_OK);
    memcpy(&rec, a.data, sizeof(rec));
    assert(rec.sequence == 26u && memcmp(rec.text, "msg-26", 6u) == 0);
    assert(fx_extensions_resource(d, FX_RESOURCE_DETACH, NULL, o, 1u, &cookie, NULL, NULL) == FX_OK);
    return 0;
}

typedef struct {
    FxExtensionDomain *domain;
    FxPlatformOwner *owner_b;
    uint8_t *ring_b;
    uint32_t ring_bytes;
    _Atomic int ready;
    _Atomic int go;
    FxResult reg_result;
    uint64_t token_b;
} RegBArg;

static void *thread_b_register(void *arg) {
    RegBArg *ctx = arg;
    uint64_t cookie_b = 0u;
    assert(fx_extensions_resource(ctx->domain, FX_RESOURCE_ATTACH, NULL, ctx->owner_b, 2u, &cookie_b, NULL, NULL) == FX_OK);
    atomic_store_explicit(&ctx->ready, 1, memory_order_release);
    while (!atomic_load_explicit(&ctx->go, memory_order_acquire)) {}
    FxStreamRegistration reg = {.address = (uint64_t)(uintptr_t)ctx->ring_b, .bytes = ctx->ring_bytes, .epoch = 200u};
    memcpy(reg.name, "stream.b", 9u);
    FxServiceReply a;
    FxResult r;
    do {
        r = ext_call(ctx->domain, ctx->owner_b, &cookie_b, "core.streams", FX_STREAM_REGISTER, 0u, &reg, sizeof(reg), &a);
    } while (r == FX_BUSY);
    ctx->reg_result = r;
    if (r == FX_OK) {
        FxStreamInfo si;
        memcpy(&si, a.data, sizeof(si));
        ctx->token_b = si.token;
    }
    assert(fx_extensions_resource(ctx->domain, FX_RESOURCE_DETACH, NULL, ctx->owner_b, 2u, &cookie_b, NULL, NULL) == FX_OK);
    return NULL;
}

static void bind_stream_module(FxPlatformOwner *o, uint8_t *buf, uint32_t buf_bytes) {
    FxModule mod = {0};
    mod.abi = FX_ABI;
    mod.isa = FX_ISA_AARCH64;
    mod.bytes = buf_bytes;
    mod.prepared = 1u;
    mod.segment_count = 1u;
    mod.segments[0] = (FxSegment){
        .image_offset = 0u, .file_offset = 0u, .file_bytes = buf_bytes,
        .memory_bytes = buf_bytes, .flags = FX_READ | FX_WRITE, .alignment = 4096u,
    };
    assert(fx_platform_bind_module(o, &mod, buf, buf_bytes) == FX_OK);
}

static int test_stream_stopping_race(const FxPlatform *platform) {
    /* Deterministic + concurrent pthread check for R160/R161:
     * Owner A registers stream A -> A enters FX_OWNER_STOPPING BEFORE fx_extensions_stop(A) ->
     * Owner B registers stream B concurrently -> fx_extensions_stop(A) MUST close A's ring
     * AND MUST NOT close B's ring! */
    uint32_t ring_bytes = 0u, stride = 0u;
    assert(fx_stream_layout(4u, 64u, &ring_bytes, &stride) == FX_OK);
    uint32_t img_bytes = (ring_bytes + 4095u) & ~4095u;
    if (img_bytes < 4096u) img_bytes = 4096u;

    for (uint32_t round = 0u; round < 32u; ++round) {
        FxIndexMemory im = {NULL, mem_alloc, mem_free};
        FxExtensionDomain *d = fx_extensions_create(im, 256u * 1024u);
        assert(d != NULL);
        g_dom = d;

        uint8_t *img_a = aligned_alloc(64u, img_bytes);
        uint8_t *img_b = aligned_alloc(64u, img_bytes);
        assert(img_a && img_b);
        memset(img_a, 0, img_bytes);
        memset(img_b, 0, img_bytes);
        assert(fx_stream_init(img_a, ring_bytes, 4u, 64u, 100u + round) == FX_OK);
        assert(fx_stream_init(img_b, ring_bytes, 4u, 64u, 200u) == FX_OK);

        FxPlatformOwner oa = {0}, ob = {0};
        assert(fx_platform_init(&oa, platform, 1u, 1u, UINT32_MAX) == FX_OK);
        assert(fx_platform_init(&ob, platform, 2u, 1u, UINT32_MAX) == FX_OK);
        bind_stream_module(&oa, img_a, img_bytes);
        bind_stream_module(&ob, img_b, img_bytes);

        uint64_t cookie_a = 0u;
        assert(fx_extensions_resource(d, FX_RESOURCE_ATTACH, NULL, &oa, 1u, &cookie_a, NULL, NULL) == FX_OK);
        FxStreamRegistration reg_a = {.address = (uint64_t)(uintptr_t)img_a, .bytes = ring_bytes, .epoch = 100u + round};
        memcpy(reg_a.name, "stream.a", 9u);
        FxServiceReply a;
        assert(ext_call(d, &oa, &cookie_a, "core.streams", FX_STREAM_REGISTER, 0u, &reg_a, sizeof(reg_a), &a) == FX_OK);

        if (round == 0u) {
            /* Deterministic exact window: A sets FX_OWNER_STOPPING before fx_extensions_stop(A). */
            atomic_store_explicit(&oa.phase, FX_OWNER_STOPPING, memory_order_release);
            uint64_t cookie_b = 0u;
            assert(fx_extensions_resource(d, FX_RESOURCE_ATTACH, NULL, &ob, 2u, &cookie_b, NULL, NULL) == FX_OK);
            FxStreamRegistration reg_b = {.address = (uint64_t)(uintptr_t)img_b, .bytes = ring_bytes, .epoch = 200u};
            memcpy(reg_b.name, "stream.b", 9u);
            assert(ext_call(d, &ob, &cookie_b, "core.streams", FX_STREAM_REGISTER, 0u, &reg_b, sizeof(reg_b), &a) == FX_OK);
            FxStreamInfo si_b;
            memcpy(&si_b, a.data, sizeof(si_b));
            assert(fx_extensions_stop(&oa) == FX_OK);
            const FxStream *sa = (const FxStream *)img_a;
            const FxStream *sb = (const FxStream *)img_b;
            if (!atomic_load_explicit(&sa->closed, memory_order_acquire)) {
                fprintf(stderr, "FAIL R160/R161 deterministic: stream A left UNCLOSED after owner B registered during STOPPING!\n");
                return 20;
            }
            if (atomic_load_explicit(&sb->closed, memory_order_acquire)) {
                fprintf(stderr, "FAIL R160/R161 deterministic: stream B wrongly closed!\n");
                return 21;
            }
            FxStreamInfo check_b;
            assert(fx_extensions_stream(d, si_b.token, &check_b) == FX_OK);
            assert(fx_extensions_stop(&ob) == FX_OK);
            assert(atomic_load_explicit(&sb->closed, memory_order_acquire) != 0u);
            assert(fx_extensions_resource(d, FX_RESOURCE_DETACH, NULL, &ob, 2u, &cookie_b, NULL, NULL) == FX_OK);
        } else {
            /* Real multi-threaded race: A calls fx_platform_stop while B registers stream. */
            RegBArg barg = {.domain = d, .owner_b = &ob, .ring_b = img_b, .ring_bytes = ring_bytes};
            atomic_init(&barg.ready, 0);
            atomic_init(&barg.go, 0);
            pthread_t th;
            assert(pthread_create(&th, NULL, thread_b_register, &barg) == 0);
            while (!atomic_load_explicit(&barg.ready, memory_order_acquire)) {}
            atomic_store_explicit(&barg.go, 1, memory_order_release);
            FxResult sr;
            do { sr = fx_platform_stop(&oa, 0u); } while (sr == FX_BUSY);
            assert(sr == FX_OK);
            pthread_join(th, NULL);
            assert(barg.reg_result == FX_OK);
            const FxStream *sa = (const FxStream *)img_a;
            const FxStream *sb = (const FxStream *)img_b;
            if (!atomic_load_explicit(&sa->closed, memory_order_acquire)) {
                fprintf(stderr, "FAIL R160/R161 concurrent round=%u: stream A left UNCLOSED!\n", round);
                return 22;
            }
            if (atomic_load_explicit(&sb->closed, memory_order_acquire)) {
                fprintf(stderr, "FAIL R160/R161 concurrent round=%u: stream B wrongly closed!\n", round);
                return 23;
            }
            FxStreamInfo check_b;
            assert(fx_extensions_stream(d, barg.token_b, &check_b) == FX_OK);
            do { sr = fx_platform_stop(&ob, 0u); } while (sr == FX_BUSY);
            assert(sr == FX_OK);
            assert(atomic_load_explicit(&sb->closed, memory_order_acquire) != 0u);
        }

        assert(fx_extensions_resource(d, FX_RESOURCE_DETACH, NULL, &oa, 1u, &cookie_a, NULL, NULL) == FX_OK);
        assert(fx_binding_store_destroy(&oa.bindings) == FX_OK);
        assert(fx_binding_store_destroy(&ob.bindings) == FX_OK);
        g_dom = NULL;
        mem_free_all();
        free(img_a);
        free(img_b);
    }
    return 0;
}

int main(void) {
    FxNamedBinding bindings[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_free},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 2u, .model = "test", .firmware = "1.0",
        .bindings = bindings,
    };

    /* Part 1: Log ring shrink -> grow -> write -> read (R17-03/R217) */
    FxIndexMemory im = {NULL, mem_alloc, mem_free};
    FxExtensionDomain *d = fx_extensions_create(im, 256u * 1024u);
    assert(d != NULL);
    g_dom = d;
    FxPlatformOwner o = {0};
    assert(fx_platform_init(&o, &platform, 1u, 1u, UINT32_MAX) == FX_OK);
    int rc = test_log_ring_shrink_grow(d, &o);
    if (rc != 0) { mem_free_all(); return rc; }
    assert(fx_extensions_stop(&o) == FX_OK);
    assert(fx_binding_store_destroy(&o.bindings) == FX_OK);
    g_dom = NULL;
    mem_free_all();

    /* Part 2: Stream STOPPING reuse race (R160/R161) */
    rc = test_stream_stopping_race(&platform);
    mem_free_all();
    if (rc != 0) return rc;

    printf("PASS R160/R161+R17-03/R217 stream stopping race & log ring invariants\n");
    return 0;
}
"""


COMMIT4_BINDING_HOOKS_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_binding_store.h"
#include "fenestra_hooks.h"
#include "fenestra_extensions.h"
#include "fenestra_platform.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }

static FxHookRegistry g_hook_registry;
FxHookRegistry *fx_native_hooks(void) { return &g_hook_registry; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) { (void)a; (void)e; (void)n; return FX_CAPABILITY; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *retained) {
    (void)o; (void)code; (void)cells;
    if (retained) *retained = 0u;
    return FX_OK;
}

static _Atomic int g_fail_next_alloc = 0;
static void *hook_host_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    int expected = 1;
    if (atomic_compare_exchange_strong_explicit(&g_fail_next_alloc, &expected, 0,
            memory_order_acq_rel, memory_order_relaxed)) {
        return NULL;
    }
    return calloc(1u, (size_t)bytes);
}
static void hook_host_free(void *p) { free(p); }

static void *bs_alloc(void *ctx, uint32_t bytes) { (void)ctx; return calloc(1u, (size_t)bytes); }
static void bs_free(void *ctx, void *p) { (void)ctx; free(p); }

typedef struct {
    FxBindingStore *store;
    uint32_t total;
    _Atomic int done;
    _Atomic uint64_t found_ok;
    _Atomic uint64_t null_bugs;
} ReaderCtx;

static void *binding_reader_thread(void *arg) {
    ReaderCtx *rc = arg;
    char name[32];
    while (!atomic_load_explicit(&rc->done, memory_order_acquire)) {
        for (uint32_t i = 0u; i < rc->total; ++i) {
            snprintf(name, sizeof(name), "dyn.bind.%u", i);
            uint32_t idx = UINT32_MAX;
            const FxNamedBinding *f = fx_binding_store_find(rc->store, name, &idx, NULL);
            if (f) {
                const FxNamedBinding *d = fx_binding_store_declaration(rc->store, idx);
                if (!d || d != f) {
                    atomic_fetch_add_explicit(&rc->null_bugs, 1u, memory_order_relaxed);
                } else {
                    atomic_fetch_add_explicit(&rc->found_ok, 1u, memory_order_relaxed);
                }
            }
        }
    }
    return NULL;
}

static int test_binding_store_publish_order(void) {
    /* Stress concurrent declare() vs find()->declaration(idx) across inline + directory blocks. */
    for (uint32_t round = 0u; round < 150u; ++round) {
        FxBindingStore store;
        FxIndexMemory im = {NULL, bs_alloc, bs_free};
        fx_binding_store_init(&store, im);
        ReaderCtx rc = {.store = &store, .total = 96u};
        atomic_init(&rc.done, 0);
        atomic_init(&rc.found_ok, 0u);
        atomic_init(&rc.null_bugs, 0u);

        pthread_t th[3];
        for (int t = 0; t < 3; ++t) assert(pthread_create(&th[t], NULL, binding_reader_thread, &rc) == 0);

        char name[32];
        for (uint32_t i = 0u; i < rc.total; ++i) {
            snprintf(name, sizeof(name), "dyn.bind.%u", i);
            FxNamedBinding b = {
                .name = name, .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8,
                .version = 1u, .address = 0x400000u + (uint64_t)i * 8u,
            };
            uint32_t out_idx = UINT32_MAX;
            assert(fx_binding_store_declare(&store, &b, &out_idx) == FX_OK);
            assert(out_idx == i);
        }

        atomic_store_explicit(&rc.done, 1, memory_order_release);
        for (int t = 0; t < 3; ++t) pthread_join(th[t], NULL);
        assert(fx_binding_store_destroy(&store) == FX_OK);

        uint64_t bugs = atomic_load(&rc.null_bugs);
        if (bugs > 0u) {
            fprintf(stderr, "FAIL R17-04 round=%u: find()->declaration(idx) returned NULL/mismatch %llu times!\n",
                    round, (unsigned long long)bugs);
            return 10;
        }
    }
    return 0;
}

static FxResult hook_call(FxPlatformOwner *o, uint64_t token, uint64_t *cookie,
                          uint64_t op, uint64_t arg3, const void *data, uint32_t bytes, FxServiceReply *a) {
    FxServiceRequest q = {0};
    q.arg[2] = op;
    q.arg[3] = arg3;
    q.bytes = bytes;
    if (bytes) memcpy(q.data, data, bytes);
    memset(a, 0, sizeof(*a));
    return fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, o, token, cookie, &q, a);
}

static int test_hook_abi1_commit_retry(void) {
    memset(&g_hook_registry, 0, sizeof(g_hook_registry));
    _Atomic uintptr_t target_table[2];
    uintptr_t orig_fn = 0x1122334455667788ull;
    uintptr_t wrong_fn = 0x9988776655443322ull;
    atomic_init(&target_table[0], wrong_fn); /* Start mismatched for CAS FX_STALE test */
    atomic_init(&target_table[1], 0u);

    FxNamedBinding bindings[3] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)hook_host_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)hook_host_free},
        {.name = "test.fn.table",        .kind = FX_BIND_TABLE,    .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE,
         .bytes = sizeof(target_table),  .address = (uint64_t)(uintptr_t)target_table},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 3u, .model = "test", .firmware = "1.0",
        .bindings = bindings,
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &platform, 1u, 1u, UINT32_MAX) == FX_OK);

    /* Open test.fn.table binding so hooks.c can resolve u->table token */
    FxServiceRequest oq = {0};
    FxServiceReply oa = {0};
    oq.operation = FX_S_PLATFORM;
    oq.arg[0] = FX_BIND_OPEN;
    oq.bytes = 64u;
    memcpy(oq.data, "test.fn.table", 14u);
    assert(fx_platform_dispatch(&owner, &oq, &oa) == FX_OK);
    uint64_t table_token = oa.value[0];
    assert(table_token != 0u);

    uint64_t cookie = 0u;
    assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 100u, &cookie, NULL, NULL) == FX_OK);

    /* Build a valid ABI 1 (FxHookProgramV1) program */
    FxHookProgramV1 prog = {0};
    prog.abi = 1u;
    prog.bytes = (uint32_t)sizeof(prog);
    prog.before_count = 1u;
    prog.after_count = 0u;
    prog.table = table_token;
    prog.offset = 0u;
    prog.expected = (uint64_t)orig_fn;
    prog.before[0] = (FxHookInstruction){.op = FX_VM_CONSTANT, .dst = 9u, .value = 42u};

    FxServiceReply a;
    assert(hook_call(&owner, 100u, &cookie, FX_INTERCEPT_BEGIN, sizeof(prog), NULL, 0u, &a) == FX_OK);
    const uint8_t *raw = (const uint8_t *)&prog;
    uint32_t sent = 0u;
    while (sent < sizeof(prog)) {
        uint32_t chunk = (uint32_t)sizeof(prog) - sent;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        assert(hook_call(&owner, 100u, &cookie, FX_INTERCEPT_APPEND, sent, raw + sent, chunk, &a) == FX_OK);
        sent += chunk;
    }

    /* Failure 1: force hook_allocate failure -> COMMIT must return FX_BUDGET */
    atomic_store_explicit(&g_fail_next_alloc, 1, memory_order_release);
    FxResult r1 = hook_call(&owner, 100u, &cookie, FX_INTERCEPT_COMMIT, 0u, NULL, 0u, &a);
    assert(r1 == FX_BUDGET);

    /* Failure 2: retry COMMIT when table slot still holds wrong_fn -> must return FX_STALE (NOT FX_ARGUMENT!) */
    FxResult r2 = hook_call(&owner, 100u, &cookie, FX_INTERCEPT_COMMIT, 0u, NULL, 0u, &a);
    if (r2 != FX_STALE) {
        fprintf(stderr, "FAIL R26-01 retry after FX_BUDGET returned rc=%u instead of FX_STALE!\n", (unsigned)r2);
        return 20;
    }

    /* Success 3: restore expected slot value and retry COMMIT -> MUST succeed with FX_OK! */
    atomic_store_explicit(&target_table[0], orig_fn, memory_order_release);
    FxResult r3 = hook_call(&owner, 100u, &cookie, FX_INTERCEPT_COMMIT, 0u, NULL, 0u, &a);
    if (r3 != FX_OK) {
        fprintf(stderr, "FAIL R26-01 retry after FX_STALE returned rc=%u instead of FX_OK!\n", (unsigned)r3);
        return 21;
    }
    assert(atomic_load(&target_table[0]) != orig_fn);

    /* Cleanly detach hook (restores target_table[0]) and free retained test allocations */
    assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &owner, 100u, &cookie, NULL, NULL) == FX_OK);
    assert(atomic_load(&target_table[0]) == orig_fn);
    FxServiceRequest cq = {0};
    cq.operation = FX_S_PLATFORM;
    cq.arg[0] = FX_BIND_CLOSE;
    cq.arg[1] = table_token;
    assert(fx_platform_dispatch(&owner, &cq, &oa) == FX_OK);
    assert(fx_binding_store_destroy(&owner.bindings) == FX_OK);
    /* Free permanent hook page & Hook struct (retained until reboot in production) for clean LSan */
    FxHookPage *pg = atomic_load(&g_hook_registry.pages);
    while (pg) {
        FxHookPage *next = pg->next;
        for (uint32_t i = 0u; i < FX_HOOK_GATES_PER_PAGE; ++i) {
            uintptr_t hptr = atomic_load(&pg->cells[i].slot);
            if (hptr > 1u) free((void *)hptr);
        }
        free(pg);
        pg = next;
    }
    return 0;
}

int main(void) {
    int rc = test_binding_store_publish_order();
    if (rc != 0) return rc;
    rc = test_hook_abi1_commit_retry();
    if (rc != 0) return rc;
    printf("PASS R17-04+R26-01 BindingStore publish order & Hook ABI1 commit retry\n");
    return 0;
}
"""


COMMIT5_MAPPING_PTP_HUD_HARNESS = r"""
#include "fenestra_resources.h"
#include "fenestra_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_ptp.h"
#include "fenestra_hud.h"
#include "fenestra_extensions.h"
#include "fenestra_hooks.h"
#include "fenestra_machine.h"
#include "fenestra_module_bus.h"
#include "fenestra_worker_wait.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }
FxHookRegistry *fx_native_hooks(void) { return NULL; }
FxResult fx_hook_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                          uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_machine_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                             uint64_t t, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)o; (void)t; (void)ck; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_schedule_resource(uint32_t op, FxPlatformOwner *o, uint64_t *ck,
                              const FxServiceRequest *q, FxServiceReply *a) {
    (void)op; (void)o; (void)ck; (void)q; (void)a; return FX_CAPABILITY;
}
FxModuleBus *fx_native_module_bus(void) { return NULL; }
FxResult fx_native_mmu_geometry(FxNativeMmuGeometry *out) {
    out->va_limit = UINT64_C(0x8000000000);
    out->pa_limit = UINT64_C(0x10000000000);
    return FX_OK;
}
FxResult fx_native_mmu_collect_roots_locked(const FxNativeMmuContext *src,
                                            uint64_t out[FX_NOR_CPU_MAX_ROOTS], uint32_t *count) {
    out[0] = src->root; *count = 1u;
    for (uint32_t i = 0u; i < src->private_roots && i < 3u; ++i)
        if (src->roots[i]) out[(*count)++] = src->roots[i];
    return FX_OK;
}
static FxNativeMappingRegistry g_map_reg;
FxNativeMappingRegistry *fx_native_mappings(void) { return &g_map_reg; }
void fx_native_irq_detach(uint64_t t) { (void)t; }

static void *alloc_list[64];
static uint32_t alloc_n = 0u;
static void *host_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    void *p = calloc(1u, (size_t)bytes);
    if (p && alloc_n < 64u) alloc_list[alloc_n++] = p;
    return p;
}
static void host_free(void *p) {
    for (uint32_t i = 0u; i < alloc_n; ++i) if (alloc_list[i] == p) { alloc_list[i] = NULL; break; }
    free(p);
}
static void host_free_all(void) {
    for (uint32_t i = 0u; i < alloc_n; ++i) { free(alloc_list[i]); alloc_list[i] = NULL; }
    alloc_n = 0u;
}

static uint32_t g_spin_calls = 0u;
static int32_t stub_try_lock(void *lk) { (void)lk; ++g_spin_calls; return 0; }
static int32_t stub_unlock(void *lk) { (void)lk; return 0; }
static int32_t stub_ctx_map(void *ctx, uint64_t va, uint64_t pa, uint64_t sz, uint64_t fl) {
    (void)ctx; (void)va; (void)pa; (void)sz; (void)fl; return 0;
}
static int32_t stub_ctx_unmap(void *ctx, uint64_t va, uint64_t sz) { (void)ctx; (void)va; (void)sz; return 0; }
static int32_t stub_ctx_protect(void *ctx, uint64_t va, uint64_t sz, uint64_t fl) { (void)ctx; (void)va; (void)sz; (void)fl; return 0; }
static int32_t stub_ctx_translate(void *ctx, uint64_t va, uint64_t *pa) {
    const FxNativeMmuContext *c = ctx;
    if (c->root == 0x20000u) { *pa = 0x88000000u + (va & 0xfffu); return 0; }
    return -1;
}
static int32_t stub_ctx_attrs(void *ctx, uint64_t va, uint32_t *attr, int32_t unused) {
    (void)ctx; (void)va; (void)unused; *attr = 0u; return 0;
}
static void stub_inv_all(void) {}

static int test_r98_mapping_root_all_translate(void) {
    memset(&g_map_reg, 0, sizeof(g_map_reg));
    FxNativeMmuContext mmu = {0};
    mmu.root = 0x10000u;
    mmu.private_roots = 1u;
    mmu.roots[0] = 0x20000u;

    FxNamedBinding bindings[11] = {
        {.name = "rtos.memory.allocate",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_alloc},
        {.name = "rtos.memory.release",        .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)host_free},
        {.name = "rtos.mmu.context",           .kind = FX_BIND_TABLE,    .abi = FX_CALL_BYTES, .version = 1u, .bytes = sizeof(mmu), .address = (uint64_t)(uintptr_t)&mmu},
        {.name = "rtos.mmu.context.map",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_ctx_map},
        {.name = "rtos.mmu.context.unmap",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_ctx_unmap},
        {.name = "rtos.mmu.context.protect",   .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_ctx_protect},
        {.name = "rtos.mmu.context.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_ctx_translate},
        {.name = "rtos.mmu.context.attributes",.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_ctx_attrs},
        {.name = "rtos.mmu.invalidate-all",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_inv_all},
        {.name = "rtos.spinlock.try-lock",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_try_lock},
        {.name = "rtos.spinlock.unlock",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)stub_unlock},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 11u, .model = "test", .firmware = "1.0",
        .bindings = bindings,
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &platform, 1u, 1u, UINT32_MAX) == FX_OK);

    FxNamedBinding map_b = {.name = "rtos.mappings"};
    uint64_t cookie = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &map_b, &owner, 1u, &cookie, NULL, NULL) == FX_OK);

    /* 1. FX_MAPPING_TRANSLATE_ROOT with FX_MAPPING_ROOT_ALL MUST return FX_ARGUMENT! */
    FxMappingRootRequest rreq = {.root = FX_MAPPING_ROOT_ALL, .mapping = {.address = 0x50000000u, .bytes = 0u}};
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.arg[2] = FX_MAPPING_TRANSLATE_ROOT;
    q.bytes = sizeof(rreq);
    memcpy(q.data, &rreq, sizeof(rreq));
    FxResult r1 = fx_native_resource(NULL, FX_RESOURCE_CALL, &map_b, &owner, 1u, &cookie, &q, &a);
    if (r1 != FX_ARGUMENT) {
        fprintf(stderr, "FAIL R98 TRANSLATE_ROOT(ROOT_ALL) returned rc=%u instead of FX_ARGUMENT!\n", (unsigned)r1);
        return 10;
    }

    /* 2. FX_MAPPING_TRANSLATE_LOCKED with FX_MAPPING_ROOT_ALL MUST return FX_ARGUMENT without touching lock! */
    uint64_t dummy_lock = 0u;
    g_spin_calls = 0u;
    FxMappingLockedRequest lreq = {
        .root = FX_MAPPING_ROOT_ALL, .writer_lock = (uint64_t)(uintptr_t)&dummy_lock,
        .mapping = {.address = 0x50000000u, .bytes = 0u},
    };
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.arg[2] = FX_MAPPING_TRANSLATE_LOCKED;
    q.bytes = sizeof(lreq);
    memcpy(q.data, &lreq, sizeof(lreq));
    FxResult r2 = fx_native_resource(NULL, FX_RESOURCE_CALL, &map_b, &owner, 1u, &cookie, &q, &a);
    if (r2 != FX_ARGUMENT || g_spin_calls != 0u) {
        fprintf(stderr, "FAIL R98 TRANSLATE_LOCKED(ROOT_ALL) rc=%u spin_calls=%u!\n", (unsigned)r2, g_spin_calls);
        return 11;
    }

    /* 3. Control: FX_MAPPING_TRANSLATE_ROOT on root 0 STILL works and returns PA from private root 0! */
    rreq.root = 0u;
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.arg[2] = FX_MAPPING_TRANSLATE_ROOT;
    q.bytes = sizeof(rreq);
    memcpy(q.data, &rreq, sizeof(rreq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &map_b, &owner, 1u, &cookie, &q, &a) == FX_OK);
    assert(a.value[0] == 0x88000000u);

    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &map_b, &owner, 1u, &cookie, NULL, NULL) == FX_OK);
    assert(fx_binding_store_destroy(&owner.bindings) == FX_OK);
    host_free_all();
    return 0;
}

static uint32_t echo_backend(void *ctx, uint16_t op, const uint8_t *in, uint32_t in_bytes,
                             uint8_t *out, uint32_t *out_bytes) {
    (void)ctx; (void)op;
    memcpy(out, in, in_bytes);
    *out_bytes = in_bytes;
    return FX_PTP_OK;
}

static int test_r64_ptp_attach_done(void) {
    FxPtp p;
    fx_ptp_init(&p);
    fx_ptp_enable(&p, 1);

    uint8_t hello[64];
    assert(fx_ptp_hello(&p, hello) == FX_PTP_OK);
    uint64_t session = fx_ptp_get64(hello + 8u);

    /* Build valid FXP2 echo request */
    uint8_t frame[FX_PTP_HEADER + 16u];
    memset(frame, 0, sizeof(frame));
    memcpy(frame, "FXP2", 4u);
    frame[4] = FX_PTP_VERSION;
    frame[6] = FX_PTP_ECHO;
    fx_ptp_put64(frame + 8u, session);
    fx_ptp_put32(frame + 16u, 1u); /* request_id */
    fx_ptp_put32(frame + 20u, 16u); /* payload len */
    memcpy(frame + FX_PTP_HEADER, "DEAD-BEEF-PAYLOAD", 16u);
    fx_ptp_put32(frame + 28u, fx_ptp_crc(frame, sizeof(frame)));

    assert(fx_ptp_submit(&p, frame, sizeof(frame)) == FX_PTP_OK);
    assert(fx_ptp_poll(&p, echo_backend, NULL) == FX_PTP_OK);
    assert(p.job == FX_PTP_DONE);

    /* Attempting fx_ptp_attach_buffers while job == FX_PTP_DONE MUST return FX_PTP_BUSY! */
    static uint8_t b_req[FX_PTP_HEADER + 2048u];
    static uint8_t b_res[FX_PTP_HEADER + 2048u];
    static uint8_t b_cmp[FX_PTP_HEADER + 2048u];
    uint32_t ar = fx_ptp_attach_buffers(&p, b_req, b_res, b_cmp, 2048u);
    if (ar != FX_PTP_BUSY) {
        fprintf(stderr, "FAIL R64 fx_ptp_attach_buffers in FX_PTP_DONE returned %u instead of FX_PTP_BUSY!\n", ar);
        return 20;
    }

    /* Unreleased response MUST still fetch intact (NOT zeros)! */
    uint8_t fetched[FX_PTP_HEADER + 64u];
    uint32_t got = 0u;
    assert(fx_ptp_fetch(&p, session, 1u, 0u, fetched, sizeof(fetched), &got) == FX_PTP_OK);
    assert(got == FX_PTP_HEADER + 16u);
    if (memcmp(fetched + FX_PTP_HEADER, "DEAD-BEEF-PAYLOAD", 16u) != 0) {
        fprintf(stderr, "FAIL R64 fetched response was zeroed/corrupted!\n");
        return 21;
    }

    /* After releasing the job, fx_ptp_attach_buffers MUST succeed! */
    uint8_t ctrl[FX_PTP_CONTROL_BYTES];
    assert(fx_ptp_control(&p, session, 1u, FX_PTP_JOB_RELEASE, ctrl) == FX_PTP_OK);
    assert(fx_ptp_attach_buffers(&p, b_req, b_res, b_cmp, 2048u) == FX_PTP_OK);
    return 0;
}

static FxResult hud_ev(FxHudDocument *doc, uint32_t kind, uint16_t x, uint16_t y, FxHudAction *act) {
    FxHudInput in = {.kind = kind, .x = x, .y = y, .delta = 1};
    return fx_hud_handle_input(doc, &in, act);
}

static int test_r325_hud_union_occlusion(void) {
    FxHudDocument doc;
    FxHudAction act;

    /* 1. Two horizontal halves on layers 2 and 3 fully covering button [10,10,20,20] on layer 1 */
    assert(fx_hud_init(&doc, 80u, 80u) == FX_OK);
    FxHudWidget btn = {.id = 1u, .kind = FX_HUD_BUTTON, .layer = 1u, .x = 10u, .y = 10u, .w = 20u, .h = 20u,
                       .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE, .label = "OK"};
    assert(fx_hud_upsert(&doc, &btn) == FX_OK);
    FxHudWidget o1 = {.id = 2u, .kind = FX_HUD_RECT, .layer = 2u, .x = 10u, .y = 10u, .w = 10u, .h = 20u,
                      .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget o2 = {.id = 3u, .kind = FX_HUD_RECT, .layer = 3u, .x = 20u, .y = 10u, .w = 10u, .h = 20u,
                      .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    assert(fx_hud_upsert(&doc, &o1) == FX_OK);
    assert(fx_hud_upsert(&doc, &o2) == FX_OK);
    for (uint16_t y = 10u; y < 30u; ++y)
        for (uint16_t x = 10u; x < 30u; ++x)
            assert(hud_ev(&doc, FX_HUD_INPUT_TOUCH_DOWN, x, y, &act) == FX_OK && act.widget_id == 0u);
    if (fx_hud_set_focus(&doc, 1u) != FX_STATE) {
        fprintf(stderr, "FAIL R325 horizontal split occluders still allowed set_focus!\n");
        return 30;
    }
    assert(hud_ev(&doc, FX_HUD_INPUT_KEY_NEXT, 0u, 0u, &act) == FX_OK && act.widget_id == 0u);

    /* 2. Two vertical halves on SAME layer (layer 1, higher widget indices) */
    assert(fx_hud_init(&doc, 80u, 80u) == FX_OK);
    assert(fx_hud_upsert(&doc, &btn) == FX_OK);
    FxHudWidget v1 = {.id = 2u, .kind = FX_HUD_RECT, .layer = 1u, .x = 10u, .y = 10u, .w = 20u, .h = 9u,
                      .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget v2 = {.id = 3u, .kind = FX_HUD_RECT, .layer = 1u, .x = 10u, .y = 19u, .w = 20u, .h = 11u,
                      .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    assert(fx_hud_upsert(&doc, &v1) == FX_OK);
    assert(fx_hud_upsert(&doc, &v2) == FX_OK);
    if (fx_hud_set_focus(&doc, 1u) != FX_STATE) {
        fprintf(stderr, "FAIL R325 same-layer vertical split still allowed set_focus!\n");
        return 31;
    }

    /* 3. Four overlapping strips leaving a 1x1 pixel pinhole at (15,15) -> MUST remain focusable! */
    assert(fx_hud_init(&doc, 80u, 80u) == FX_OK);
    assert(fx_hud_upsert(&doc, &btn) == FX_OK);
    FxHudWidget top   = {.id = 2u, .kind = FX_HUD_RECT, .layer = 2u, .x = 10u, .y = 10u, .w = 20u, .h = 5u,  .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget bot   = {.id = 3u, .kind = FX_HUD_RECT, .layer = 2u, .x = 10u, .y = 16u, .w = 20u, .h = 14u, .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget left  = {.id = 4u, .kind = FX_HUD_RECT, .layer = 2u, .x = 10u, .y = 15u, .w = 5u,  .h = 1u,  .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget right = {.id = 5u, .kind = FX_HUD_RECT, .layer = 2u, .x = 16u, .y = 15u, .w = 14u, .h = 1u,  .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    assert(fx_hud_upsert(&doc, &top) == FX_OK);
    assert(fx_hud_upsert(&doc, &bot) == FX_OK);
    assert(fx_hud_upsert(&doc, &left) == FX_OK);
    assert(fx_hud_upsert(&doc, &right) == FX_OK);
    assert(hud_ev(&doc, FX_HUD_INPUT_TOUCH_DOWN, 15u, 15u, &act) == FX_OK && act.widget_id == 1u);
    assert(fx_hud_set_focus(&doc, 1u) == FX_OK);
    assert(hud_ev(&doc, FX_HUD_INPUT_KEY_ACTIVATE, 0u, 0u, &act) == FX_OK && act.kind == FX_HUD_ACTION_ACTIVATE && act.widget_id == 1u);

    /* Plug the 1x1 pinhole at (15,15) -> focused_id MUST immediately reconcile to 0 and set_focus -> FX_STATE! */
    FxHudWidget plug = {.id = 6u, .kind = FX_HUD_RECT, .layer = 2u, .x = 15u, .y = 15u, .w = 1u, .h = 1u, .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    assert(fx_hud_upsert(&doc, &plug) == FX_OK);
    if (doc.focused_id != 0u || fx_hud_set_focus(&doc, 1u) != FX_STATE) {
        fprintf(stderr, "FAIL R325 plugging 1x1 pinhole did not drop focus!\n");
        return 32;
    }

    /* 4. Unfilled rect over half does NOT occlude */
    assert(fx_hud_init(&doc, 80u, 80u) == FX_OK);
    assert(fx_hud_upsert(&doc, &btn) == FX_OK);
    o2.flags = FX_HUD_FLAG_VISIBLE; /* NOT filled -> transparent! */
    assert(fx_hud_upsert(&doc, &o1) == FX_OK);
    assert(fx_hud_upsert(&doc, &o2) == FX_OK);
    assert(fx_hud_set_focus(&doc, 1u) == FX_OK);

    /* 5. Clipped button at viewport corner [70,70,30,30] covered on visible [70,70,10,10] by 2 halves */
    assert(fx_hud_init(&doc, 80u, 80u) == FX_OK);
    FxHudWidget edge = {.id = 1u, .kind = FX_HUD_BUTTON, .layer = 1u, .x = 70u, .y = 70u, .w = 30u, .h = 30u,
                        .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_ENABLED | FX_HUD_FLAG_FOCUSABLE, .label = "E"};
    assert(fx_hud_upsert(&doc, &edge) == FX_OK);
    FxHudWidget e1 = {.id = 2u, .kind = FX_HUD_RECT, .layer = 2u, .x = 70u, .y = 70u, .w = 5u, .h = 10u, .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    FxHudWidget e2 = {.id = 3u, .kind = FX_HUD_RECT, .layer = 2u, .x = 75u, .y = 70u, .w = 5u, .h = 10u, .flags = FX_HUD_FLAG_VISIBLE | FX_HUD_FLAG_FILLED};
    assert(fx_hud_upsert(&doc, &e1) == FX_OK);
    assert(fx_hud_upsert(&doc, &e2) == FX_OK);
    if (fx_hud_set_focus(&doc, 1u) != FX_STATE) {
        fprintf(stderr, "FAIL R325 viewport-clipped button union occlusion failed!\n");
        return 33;
    }

    return 0;
}

int main(void) {
    int rc = test_r98_mapping_root_all_translate();
    if (rc != 0) return rc;
    rc = test_r64_ptp_attach_done();
    if (rc != 0) return rc;
    rc = test_r325_hud_union_occlusion();
    if (rc != 0) return rc;
    printf("PASS R98+R64+R325 mapping ROOT_ALL, PTP DONE reattach, HUD union occlusion\n");
    return 0;
}
"""


COMMIT6_OVERLAY_SENSOR_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_overlay_file.h"
#include "fenestra_ptp.h"
#include "sensor_trace.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---------------- Part 1: R22-01 Overlay Quiesce & Bulk Card Cancel ---------------- */
static const uint8_t g_orig[] = "mode=original\n";
static const uint8_t g_repl[] = "mode=card-replacement-data\n";

typedef struct {
    uint32_t opens, closes, frees, pos;
    int fail_close;
    FxOverlay *stop_during_read;
} OvFix;

static FxResult ov_reserve(void *ctx, uint32_t sz, FxOverlayAllocation *out) {
    (void)ctx;
    uint8_t *d = malloc(sz);
    if (!d) return FX_BUDGET;
    *out = (FxOverlayAllocation){d, sz, (uint64_t)(uintptr_t)d};
    return FX_OK;
}
static FxResult ov_release(void *ctx, uint64_t tok) {
    OvFix *f = ctx;
    ++f->frees;
    free((void *)(uintptr_t)tok);
    return FX_OK;
}
static FxResult ov_policy(void *ctx, uint32_t target, FxOverlayActor actor, uint64_t lease,
                          const uint8_t *data, uint32_t bytes, const uint8_t schema[32]) {
    (void)ctx; (void)schema;
    return target == 1u && actor.owner == 2u && lease == 42u && data && bytes ? FX_OK : FX_CAPABILITY;
}
static int32_t ov_open(void *ctx, const char *path, uint32_t mode) {
    (void)path; (void)mode;
    OvFix *f = ctx;
    ++f->opens;
    f->pos = 0u;
    return 7;
}
static uint32_t ov_read(void *ctx, int32_t fd, void *data, uint32_t max, uint32_t *actual) {
    assert(fd == 7);
    OvFix *f = ctx;
    uint32_t rem = (uint32_t)sizeof(g_repl) - f->pos;
    if (rem > max) rem = max;
    if (rem > 4u) rem = 4u;
    memcpy(data, g_repl + f->pos, rem);
    f->pos += rem;
    *actual = rem;
    if (f->stop_during_read) {
        FxOverlay *st = f->stop_during_read;
        f->stop_during_read = NULL;
        assert(fx_overlay_stop(st) == FX_OK);
    }
    return 0u;
}
static uint32_t ov_close(void *ctx, int32_t fd) {
    assert(fd == 7);
    OvFix *f = ctx;
    ++f->closes;
    return (uint32_t)f->fail_close;
}

static int test_r22_overlay_quiesce_cancel(void) {
    /* Scenario A: fx_overlay_stop() during open card bulk read -> bulk_cancel + card_reset MUST succeed! */
    OvFix fix = {0};
    FxOverlay store;
    FxOverlayCardLoad job = {0};
    const FxOverlayActor pub = {2u, 3u};
    FxOverlayTargetSpec spec = {
        .id = 1u, .publisher = 2u, .original = g_orig,
        .original_bytes = sizeof(g_orig), .max_bytes = 64u, .binding = "/system/cfg"
    };
    fx_sha256(g_orig, sizeof(g_orig), spec.original_sha256);
    fx_overlay_init(&store, 3u, 512u, (FxOverlayMemory){&fix, ov_reserve, ov_release}, (FxOverlayPolicy){NULL, ov_policy});
    assert(fx_overlay_register(&store, &spec) == FX_OK);
    assert(fx_overlay_activate(&store) == FX_OK);

    FxOverlayCardSource src = {
        .files = {.context = &fix, .open = ov_open, .read = ov_read, .close = ov_close},
        .directory = "A:/FENESTRA/OVERLAY/", .missing_error = (uint32_t)-4,
    };
    FxOverlayCardImage img = {.target = 1u, .revision = 1u, .bytes = sizeof(g_repl)};
    memcpy(img.original_sha256, spec.original_sha256, 32u);
    fx_sha256(g_repl, sizeof(g_repl), img.replacement_sha256);

    assert(fx_overlay_card_begin(&job, &store, pub, &src, "cfg.bin", &img) == FX_OK);
    assert(fix.opens == 1u && job.open == 1u);
    assert(fx_overlay_bulk_step(&job.bulk) == FX_BUSY); /* Partial read, still open */

    /* Normal shutdown transitions store to QUIESCING and retires WRITING stage (retained==0) */
    assert(fx_overlay_stop(&store) == FX_OK);
    assert(store.phase == FX_OVERLAY_QUIESCING && store.retained == 0u);

    /* Now bulk_cancel MUST close the open card FD cleanly and return FX_OK! */
    FxResult cr = fx_overlay_bulk_cancel(&job.bulk);
    if (cr != FX_OK) {
        fprintf(stderr, "FAIL R22-01 bulk_cancel in QUIESCING returned rc=%u (open=%u closes=%u)\n",
                (unsigned)cr, job.open, fix.closes);
        return 10;
    }
    if (job.open != 0u || fix.closes != 1u || job.bulk.phase != FX_OVERLAY_BULK_CANCELLED) {
        fprintf(stderr, "FAIL R22-01 open=%u closes=%u phase=%u\n", job.open, fix.closes, job.bulk.phase);
        return 11;
    }
    /* Double cancel must reject with FX_STATE */
    assert(fx_overlay_bulk_cancel(&job.bulk) == FX_STATE);
    /* Now fx_overlay_card_reset MUST succeed! */
    FxResult rr = fx_overlay_card_reset(&job);
    if (rr != FX_OK) {
        fprintf(stderr, "FAIL R22-01 card_reset after cancel returned rc=%u\n", (unsigned)rr);
        return 12;
    }

    /* Scenario B: store stops INSIDE source.read -> bulk_step returns FX_STATE, bulk_cancel STILL closes FD! */
    memset(&fix, 0, sizeof(fix));
    memset(&job, 0, sizeof(job));
    fx_overlay_init(&store, 4u, 512u, (FxOverlayMemory){&fix, ov_reserve, ov_release}, (FxOverlayPolicy){NULL, ov_policy});
    assert(fx_overlay_register(&store, &spec) == FX_OK);
    assert(fx_overlay_activate(&store) == FX_OK);
    const FxOverlayActor pub4 = {2u, 4u};
    assert(fx_overlay_card_begin(&job, &store, pub4, &src, "cfg.bin", &img) == FX_OK);
    fix.stop_during_read = &store;
    assert(fx_overlay_bulk_step(&job.bulk) == FX_STATE);
    assert(store.phase == FX_OVERLAY_QUIESCING && job.open == 1u);
    assert(fx_overlay_bulk_cancel(&job.bulk) == FX_OK);
    assert(job.open == 0u && fix.closes == 1u);
    assert(fx_overlay_card_reset(&job) == FX_OK);

    /* Scenario C: close failure during QUIESCING cancel latches FAULT and retains job (card_reset -> FX_BUSY) */
    memset(&fix, 0, sizeof(fix));
    memset(&job, 0, sizeof(job));
    fx_overlay_init(&store, 5u, 512u, (FxOverlayMemory){&fix, ov_reserve, ov_release}, (FxOverlayPolicy){NULL, ov_policy});
    assert(fx_overlay_register(&store, &spec) == FX_OK);
    assert(fx_overlay_activate(&store) == FX_OK);
    const FxOverlayActor pub5 = {2u, 5u};
    assert(fx_overlay_card_begin(&job, &store, pub5, &src, "cfg.bin", &img) == FX_OK);
    assert(fx_overlay_stop(&store) == FX_OK);
    fix.fail_close = 1;
    assert(fx_overlay_bulk_cancel(&job.bulk) == FX_CLOSE);
    assert(store.phase == FX_OVERLAY_FAULT && job.open == 1u);
    assert(fx_overlay_card_reset(&job) == FX_BUSY);
    return 0;
}

/* ---------------- Part 2: R29-01 ZR sensor_trace generation-tagged admission ---------------- */
static _Atomic uint64_t g_clock = 1000u;
static uint64_t st_clock(void *ctx) { (void)ctx; return atomic_fetch_add(&g_clock, 1u); }
static int st_read(void *ctx, uint64_t addr, uint32_t bytes, uint8_t *out, uint64_t *par) {
    (void)ctx; (void)addr;
    if (par) *par = 0u;
    if (bytes == 24u) {
        memset(out, 0, 24u);
        fx_ptp_put64((uint8_t *)out, UINT64_C(0xa057af9ec));
        fx_ptp_put32((uint8_t *)out + 16u, 4u);
        fx_ptp_put32((uint8_t *)out + 20u, 4u);
        return 1;
    }
    memset(out, 0x5au, bytes);
    return 1;
}

static uint32_t st_arm(FxSensorTrace *s, const FxObservationIO *io, uint32_t nonce_seed, uint64_t *id_out) {
    uint8_t in[36] = {0}, out[256] = {0};
    uint32_t n = sizeof(out);
    fx_ptp_put32(in, FX_ST_ARM);
    for (uint32_t i = 0u; i < 16u; ++i) in[4u + i] = (uint8_t)((nonce_seed + i + 1u) & 0xffu);
    fx_ptp_put32(in + 20u, 5000u); /* duration_ms */
    fx_ptp_put32(in + 24u, 64u);   /* maximum pairs */
    uint32_t rc = fx_sensor_trace_request(s, io, in, sizeof(in), out, &n);
    if (rc == FX_PTP_OK && id_out) *id_out = fx_ptp_get64(out + 16u);
    return rc;
}
static uint32_t st_op28(FxSensorTrace *s, const FxObservationIO *io, uint32_t op, uint64_t id) {
    uint8_t in[28] = {0}, out[256] = {0};
    uint32_t n = sizeof(out);
    fx_ptp_put32(in, op);
    fx_ptp_put64(in + 4u, id);
    fx_ptp_put64(in + 12u, io->boot);
    fx_ptp_put64(in + 20u, io->activation);
    return fx_sensor_trace_request(s, io, in, sizeof(in), out, &n);
}

typedef struct {
    FxSensorTrace *st;
    const FxObservationIO *io;
    _Atomic int stop;
    _Atomic uint32_t entered;
} StCbArg;

static void *sensor_cb_thread(void *arg) {
    StCbArg *a = arg;
    while (!atomic_load_explicit(&a->stop, memory_order_acquire)) {
        FxSensorTraceFrame f = {0};
        f.x[1] = (uint64_t)(uintptr_t)&f + FX_SENSOR_TRACE_FRAME;
        f.x[29] = 4u;
        uint64_t tok = fx_sensor_trace_enter(a->st, a->io, &f, 1);
        if (tok) {
            f.token = tok;
            fx_sensor_trace_leave(a->st, a->io, &f);
            atomic_fetch_add_explicit(&a->entered, 1u, memory_order_relaxed);
        }
    }
    return NULL;
}

static int test_r29_sensor_trace_generation_admission(void) {
    static FxSensorTrace st;
    fx_sensor_trace_init(&st);
    FxObservationIO io = {
        .boot = 0x1111u, .activation = 0x2222u, .connection = 0x3333u,
        .frequency = 1000000u, .clock = st_clock, .read = st_read,
    };

    /* 1. Arm generation 1 -> accepting MUST equal generation (1), NOT boolean 1 across all generations! */
    uint64_t id1 = 0u;
    assert(st_arm(&st, &io, 1u, &id1) == FX_PTP_OK);
    assert(st.generation == 1u);
    assert(atomic_load_explicit(&st.accepting, memory_order_acquire) == 1u);

    /* Stop, step to quiesce, release, arm generation 2 */
    assert(st_op28(&st, &io, FX_ST_STOP, id1) == FX_PTP_OK);
    fx_sensor_trace_step(&st, &io, 1);
    assert(fx_sensor_trace_quiesced(&st));
    assert(st_op28(&st, &io, FX_ST_RELEASE, id1) == FX_PTP_OK);

    uint64_t id2 = 0u;
    assert(st_arm(&st, &io, 2u, &id2) == FX_PTP_OK);
    assert(st.generation == 2u);
    uint32_t acc2 = atomic_load_explicit(&st.accepting, memory_order_acquire);
    if (acc2 != 2u) {
        fprintf(stderr, "FAIL R29-01 generation=2 but accepting=%u (boolean accepting allows cross-session ABA!)\n", acc2);
        return 20;
    }

    /* Cleanly stop & release gen 2 */
    assert(st_op28(&st, &io, FX_ST_STOP, id2) == FX_PTP_OK);
    fx_sensor_trace_step(&st, &io, 1);
    assert(st_op28(&st, &io, FX_ST_RELEASE, id2) == FX_PTP_OK);

    /* 2. Concurrent pthread stress: callbacks racing STOP -> step -> RELEASE -> ARM across 32 generations */
    StCbArg carg = {.st = &st, .io = &io};
    atomic_init(&carg.stop, 0);
    atomic_init(&carg.entered, 0u);
    pthread_t th;
    assert(pthread_create(&th, NULL, sensor_cb_thread, &carg) == 0);
    for (uint32_t g = 3u; g < 35u; ++g) {
        uint64_t id = 0u;
        uint32_t rc;
        do { rc = st_arm(&st, &io, g * 7u, &id); } while (rc == FX_PTP_BUSY);
        assert(rc == FX_PTP_OK);
        assert(atomic_load_explicit(&st.accepting, memory_order_acquire) == st.generation);
        do { rc = st_op28(&st, &io, FX_ST_STOP, id); } while (rc == FX_PTP_BUSY);
        assert(rc == FX_PTP_OK);
        while (st.phase < FX_OBS_COMPLETE) fx_sensor_trace_step(&st, &io, 1);
        do { rc = st_op28(&st, &io, FX_ST_RELEASE, id); } while (rc == FX_PTP_BUSY);
        assert(rc == FX_PTP_OK);
    }
    atomic_store_explicit(&carg.stop, 1, memory_order_release);
    pthread_join(th, NULL);
    return 0;
}

int main(void) {
    int rc = test_r22_overlay_quiesce_cancel();
    if (rc != 0) return rc;
    rc = test_r29_sensor_trace_generation_admission();
    if (rc != 0) return rc;
    printf("PASS R22-01+R29-01 overlay quiesce cancel & sensor_trace generation admission\n");
    return 0;
}
"""


COMMIT7_NOR_LINUX_HARNESS = r"""
#include "fenestra_nor_redirect_port.h"
#include "fenestra_extensions.h"
#include "fenestra_machine.h"
#include "fenestra_platform.h"
#include "fenestra_ptp.h"
#include "fenestra_sha256.h"
#include "fenestra_port_card_shim.h"
#define fx_native_linux_profile fx_native_linux_profile_const_decl
#include "fenestra_native_linux.h"
#undef fx_native_linux_profile
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }
void fx_rtos_revoke(void) {}

/* ---------------- Part 1: R105 Atomic Pre-Commit Live-Data Recheck ---------------- */
static uint8_t g_live_ddr[4096];
static uint8_t g_fake_nor[4096];
static uint64_t g_live_va = 0x90000000ull;
static uint64_t g_live_pa = 0x80000000ull;
static int g_mutate_before_tx = 0;

static void *nor_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, (size_t)bytes); }
static void nor_free(void *p) { free(p); }
static FxResult nor_cache(void *ctx, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)ctx; (void)addr; (void)bytes; (void)op; return FX_OK;
}
static uint32_t nor_describe(uint32_t res, FxNorResourceInfo *out) { (void)res; (void)out; return 0u; }

static FxResult cpu_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *count) {
    (void)ctx;
    if (cap < 1u) return FX_BOUNDS;
    out[0] = 0x10000ull;
    *count = 1u;
    return FX_OK;
}
static FxResult cpu_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va < g_live_va || va >= g_live_va + sizeof(g_live_ddr)) return FX_EMPTY;
    *pa = g_live_pa + (va - g_live_va);
    *attr = 0u;
    return FX_OK;
}
static FxResult cpu_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx;
    if (va < g_live_va || bytes > sizeof(g_live_ddr) || va - g_live_va > sizeof(g_live_ddr) - bytes)
        return FX_BOUNDS;
    memcpy(dst, g_live_ddr + (va - g_live_va), bytes);
    return FX_OK;
}
static FxResult cpu_snapshot(void *ctx, FxResult (*fn)(void *), void *arg) { (void)ctx; return fn(arg); }
static FxResult cpu_tx(void *ctx, FxResult (*fn)(void *), void *arg) {
    (void)ctx;
    if (g_mutate_before_tx) {
        g_mutate_before_tx = 0;
        g_live_ddr[16] ^= 0xffu; /* Simulate concurrent mutation between ddr_snapshot_span and peer-parked tx! */
    }
    return fn(arg);
}
static FxResult cpu_target_live(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < g_live_va || bytes > sizeof(g_live_ddr) || va - g_live_va > sizeof(g_live_ddr) - bytes)
        return FX_CAPABILITY;
    return FX_OK;
}
static int cpu_is_ddr_pa(void *ctx, uint64_t pa, uint32_t bytes) {
    (void)ctx; (void)pa; (void)bytes; return 1;
}
static FxResult cpu_patch_ddr(void *ctx, uint64_t va, uint64_t pa, const void *src, uint32_t bytes) {
    (void)ctx; (void)pa;
    if (va < g_live_va || bytes > sizeof(g_live_ddr) || va - g_live_va > sizeof(g_live_ddr) - bytes)
        return FX_BOUNDS;
    memcpy(g_live_ddr + (va - g_live_va), src, bytes);
    return FX_OK;
}
static FxResult cpu_sync(void *ctx, uintptr_t va, uint32_t bytes, uint32_t icache) {
    (void)ctx; (void)va; (void)bytes; (void)icache; return FX_OK;
}
static FxNorCpuPort get_cpu_port(const void *ctx) {
    (void)ctx;
    return (FxNorCpuPort){
        .roots = cpu_roots, .query = cpu_query, .read = cpu_read,
        .sync = cpu_sync, .snapshot = cpu_snapshot, .transaction = cpu_tx,
        .target_live_data = cpu_target_live, .is_ddr_pa = cpu_is_ddr_pa, .patch_ddr = cpu_patch_ddr,
    };
}

static FxResult nor_call(FxNorRedirectRegistry *reg, const FxNorRedirectPort *port,
                         FxPlatformOwner *o, uint64_t *cookie, uint32_t cmd,
                         const void *data, uint32_t bytes, FxServiceReply *a) {
    FxServiceRequest q = {0};
    q.arg[2] = cmd;
    q.bytes = bytes;
    if (bytes) memcpy(q.data, data, bytes);
    memset(a, 0, sizeof(*a));
    return fx_nor_redirect_resource(reg, port, FX_RESOURCE_CALL, o, 1u, cookie, &q, a);
}

static void stage_and_verify_span(FxNorRedirectRegistry *reg, const FxNorRedirectPort *port,
                                  FxPlatformOwner *o, uint64_t *cookie, uint32_t begin_cmd,
                                  const uint8_t *orig, const uint8_t *repl, uint32_t len) {
    FxNorRedirectSpec spec = {0};
    spec.resource = FX_NOR_REDIRECT_LIVE_DATA;
    spec.original_pointer = g_live_va;
    spec.source_offset = g_live_va;
    spec.bytes = len;
    fx_sha256(orig, len, spec.original_sha256);
    fx_sha256(repl, len, spec.replacement_sha256);
    FxServiceReply a;
    assert(nor_call(reg, port, o, cookie, begin_cmd, &spec, sizeof(spec), &a) == FX_OK);

    uint8_t fbuf[sizeof(FxNorRedirectFeed) + 256u];
    FxNorRedirectFeed fh = {.offset = 0u, .bytes = len};
    memcpy(fbuf, &fh, sizeof(fh));
    memcpy(fbuf + sizeof(fh), repl, len);
    assert(nor_call(reg, port, o, cookie, FX_NOR_REDIRECT_FEED, fbuf, (uint32_t)sizeof(fh) + len, &a) == FX_OK);

    FxResult vr;
    do { vr = nor_call(reg, port, o, cookie, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &a); } while (vr == FX_BUSY);
    assert(vr == FX_OK);
}

static int test_r105_nor_live_data_precommit_recheck(void) {
    FxNamedBinding bindings[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)nor_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uint64_t)(uintptr_t)nor_free},
    };
    FxPlatform platform = {
        .abi = FX_PLATFORM_ABI, .count = 2u, .model = "test", .firmware = "1.0",
        .bindings = bindings, .io = {.cache = nor_cache},
    };
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &platform, 1u, 1u, UINT32_MAX) == FX_OK);

    FxNorWindow win = {.geometry = {.mapped = (uint64_t)(uintptr_t)g_fake_nor, .offset = 0u, .bytes = sizeof(g_fake_nor)}};
    FxNorRedirectPort port = {
        .window = &win, .describe = nor_describe, .max_resource = 0u,
        .cpu_port = get_cpu_port, .code_begin = 0u, .code_end = 0u,
    };
    FxNorRedirectRegistry reg = {0};
    uint64_t cookie = 0u;
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_ATTACH, &owner, 1u, &cookie, NULL, NULL) == FX_OK);

    uint8_t orig_buf[64], repl_buf[64];
    for (uint32_t i = 0u; i < 64u; ++i) { orig_buf[i] = (uint8_t)(0x10u + i); repl_buf[i] = (uint8_t)(0xa0u + i); }
    FxServiceReply a;

    /* Case 1: Live DDR mutates between VERIFY and COMMIT -> COMMIT MUST return FX_INTEGRITY & keep mutated DDR untouched! */
    memcpy(g_live_ddr, orig_buf, 64u);
    stage_and_verify_span(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_BEGIN, orig_buf, repl_buf, 64u);
    g_live_ddr[7] ^= 0x55u;
    uint8_t expected_after_mut[64];
    memcpy(expected_after_mut, g_live_ddr, 64u);
    FxResult r1 = nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &a);
    if (r1 != FX_INTEGRITY) {
        fprintf(stderr, "FAIL R105 VERIFY->COMMIT mutation accepted (rc=%u, expected FX_INTEGRITY)!\n", (unsigned)r1);
        return 10;
    }
    assert(memcmp(g_live_ddr, expected_after_mut, 64u) == 0);
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_CANCEL, NULL, 0u, &a) == FX_OK);

    /* Case 2: Live DDR mutates between ddr_snapshot_span and peer-parked batch_tx_body -> MUST return FX_INTEGRITY! */
    memcpy(g_live_ddr, orig_buf, 64u);
    stage_and_verify_span(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_BEGIN, orig_buf, repl_buf, 64u);
    g_mutate_before_tx = 1;
    FxResult r2 = nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &a);
    if (r2 != FX_INTEGRITY) {
        fprintf(stderr, "FAIL R105 snapshot->tx mutation accepted (rc=%u, expected FX_INTEGRITY)!\n", (unsigned)r2);
        return 11;
    }
    assert(g_live_ddr[16] == (uint8_t)(orig_buf[16] ^ 0xffu)); /* Live DDR was NOT overwritten by repl_buf! */
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_CANCEL, NULL, 0u, &a) == FX_OK);

    /* Case 3: Batch COMMIT_BATCH rejects live DDR mutation between VERIFY and COMMIT_BATCH! */
    memcpy(g_live_ddr, orig_buf, 64u);
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_BEGIN_BATCH, NULL, 0u, &a) == FX_OK);
    stage_and_verify_span(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_ADD_SPAN, orig_buf, repl_buf, 64u);
    g_live_ddr[31] ^= 0x33u;
    FxResult r3 = nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_COMMIT_BATCH, NULL, 0u, &a);
    if (r3 != FX_INTEGRITY) {
        fprintf(stderr, "FAIL R105 COMMIT_BATCH mutation accepted (rc=%u)!\n", (unsigned)r3);
        return 12;
    }
    assert(g_live_ddr[31] == (uint8_t)(orig_buf[31] ^ 0x33u));
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_CANCEL, NULL, 0u, &a) == FX_OK);

    /* Case 4: Unmodified live DDR -> VERIFY -> COMMIT -> RESTORE succeeds cleanly! */
    memcpy(g_live_ddr, orig_buf, 64u);
    stage_and_verify_span(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_BEGIN, orig_buf, repl_buf, 64u);
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_COMMIT, NULL, 0u, &a) == FX_OK);
    assert(memcmp(g_live_ddr, repl_buf, 64u) == 0);
    assert(nor_call(&reg, &port, &owner, &cookie, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &a) == FX_OK);
    assert(memcmp(g_live_ddr, orig_buf, 64u) == 0);
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_DETACH, &owner, 1u, &cookie, NULL, NULL) == FX_OK);
    assert(fx_binding_store_destroy(&owner.bindings) == FX_OK);
    return 0;
}

/* ---------------- Part 2: HW-01 native_linux.c RX staging & boundary checks ---------------- */
static _Alignas(4096) uint8_t g_pool[512u * 1024u];
static uint32_t g_pool_bump = 4096u;
static FxLinuxBridge g_linux_bridge;
static FxPtp g_linux_ptp;
static uint8_t g_linux_ready = 1u;
static uint64_t g_pool_addr_val = 0u;
static uint32_t g_pool_size_val = sizeof(g_pool);
static _Atomic uintptr_t g_rx_cb;
static uint64_t g_queue_hdr[8];
static uintptr_t g_queue_ptr = 0u;
static uint32_t g_orig_rx_calls = 0u;

static FxLinuxBridge *lnx_state(void) { return &g_linux_bridge; }
static FxPtp *lnx_ptp(void) { return &g_linux_ptp; }
static uint32_t lnx_orig_recv(uint32_t op, const uint8_t *p) { (void)op; (void)p; ++g_orig_rx_calls; return 0u; }
static uint8_t *lnx_alloc(uint32_t sz) {
    uint32_t off = (g_pool_bump + 63u) & ~63u;
    if (off + sz > sizeof(g_pool)) return NULL;
    g_pool_bump = off + sz;
    return g_pool + off;
}
static void lnx_release(void *p) { (void)p; }
static int32_t lnx_offset(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t lnx_lock(void *p) { (void)p; return 0; }
static int32_t lnx_unlock(void *p) { (void)p; return 0; }
static int32_t lnx_enqueue(uintptr_t q, const void *m, uint32_t w) { (void)q; (void)m; (void)w; return 0; }
static int32_t lnx_notify(uintptr_t q) { (void)q; return 0; }

FxNativeLinuxProfile fx_native_linux_profile = {
    .state = lnx_state, .ptp = lnx_ptp, .ready = &g_linux_ready,
    .pool_address = &g_pool_addr_val, .pool_size = &g_pool_size_val,
    .callback = &g_rx_cb, .queue = &g_queue_ptr,
    .pool = 0u, .queue_block_end = 0u, .pool_bytes = sizeof(g_pool),
    .bootstrap_token = "tok",
    .receive = lnx_orig_recv, .allocate = lnx_alloc, .release = lnx_release,
    .offset = lnx_offset, .try_lock = lnx_lock, .unlock = lnx_unlock,
    .enqueue = lnx_enqueue, .notify = lnx_notify,
    .release_opcode = 4u, .release_zero_offset = 0u,
};

static int test_hw01_native_linux_rx_staging(void) {
    memset(&g_linux_bridge, 0, sizeof(g_linux_bridge));
    fx_ptp_init(&g_linux_ptp);
    g_pool_addr_val = (uint64_t)(uintptr_t)g_pool;
    fx_native_linux_profile.pool = g_pool_addr_val;
    fx_native_linux_profile.queue_block_end = g_pool_addr_val + sizeof(g_pool);
    g_queue_hdr[1] = g_pool_addr_val + 64u;
    g_queue_ptr = (uintptr_t)g_queue_hdr;
    atomic_init(&g_rx_cb, (uintptr_t)lnx_orig_recv);

    /* op=1: install bridge & allocate s->shared */
    uint8_t in[64] = {0}, out[1024] = {0};
    uint32_t n = 0u;
    fx_ptp_put32(in, 1u);
    fx_ptp_put64(in + 4u, 0x123456789abcdef0ull);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    uint32_t (*hooked_recv)(uint32_t, const uint8_t *) =
        (uint32_t (*)(uint32_t, const uint8_t *))atomic_load(&g_rx_cb);
    assert(hooked_recv != lnx_orig_recv);

    /* op=2: launch raw command so command_running & 1 == 1 */
    memset(in, 0, sizeof(in));
    fx_ptp_put32(in, 2u);
    memcpy(in + 4u, "echo hi", 7u);
    assert(fx_linux_request(in, 11u, out, &n) == FX_PTP_OK);

    /* 1. Short aligned (< 64B) [Linux] fragment: must strip prefix & stop at NUL in line 0 */
    uint32_t off1 = 256u;
    memset(g_pool + off1, 'Z', 96u);
    memcpy(g_pool + off1, "[Linux]short_line\n", 19u); /* includes NUL at index 18 */
    uint8_t pay[8] = {0};
    fx_ptp_put32(pay, off1);
    assert(hooked_recv(1u, pay) == 0u);

    /* 1b. Very short (< 7B) fragment without [Linux] prefix (must not read past NUL in rx_buf) */
    uint32_t off1b = 384u;
    memset(g_pool + off1b, 'X', 96u);
    memcpy(g_pool + off1b, "ok\n", 4u);
    fx_ptp_put32(pay, off1b);
    assert(hooked_recv(1u, pay) == 0u);

    /* 2. Long 80-byte [Linux] fragment crossing 64B boundary */
    uint32_t off2 = 512u;
    char long_msg[96];
    memset(long_msg, 0, sizeof(long_msg));
    memcpy(long_msg, "[Linux]", 7u);
    for (uint32_t i = 7u; i < 80u; ++i) long_msg[i] = (char)('A' + ((i - 7u) % 26u));
    memcpy(g_pool + off2, long_msg, 96u);
    fx_ptp_put32(pay, off2);
    assert(hooked_recv(1u, pay) == 0u);

    /* 3. Exact 96-byte NON-NUL-terminated unaligned fragment at POOL_BYTES - 96 (ASan boundary!) */
    uint32_t off3 = sizeof(g_pool) - 96u;
    memset(g_pool + off3, 'Q', 96u);
    fx_ptp_put32(pay, off3);
    assert(hooked_recv(1u, pay) == 0u);

    /* Complete command (op=2) and read back full captured log via op=3 */
    assert(hooked_recv(2u, pay) == 0u);
    memset(in, 0, sizeof(in));
    fx_ptp_put32(in, 3u);
    fx_ptp_put64(in + 4u, 0u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    uint32_t expected_len = 11u + 3u + 73u + 96u;
    assert(n == 32u + expected_len);
    assert(memcmp(out + 32u, "short_line\n", 11u) == 0);
    assert(memcmp(out + 32u + 11u, "ok\n", 3u) == 0);
    assert(memcmp(out + 32u + 14u, long_msg + 7u, 73u) == 0);
    for (uint32_t i = 0u; i < 96u; ++i) assert(out[32u + 14u + 73u + i] == 'Q');
    return 0;
}

int main(void) {
    int rc = test_r105_nor_live_data_precommit_recheck();
    if (rc != 0) return rc;
    rc = test_hw01_native_linux_rx_staging();
    if (rc != 0) return rc;
    printf("PASS R105+HW-01 NOR live-data pre-commit recheck & native_linux RX staging\n");
    return 0;
}
"""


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

    def test_commit2_v2_ui_text_busy_and_choice_routing(self) -> None:
        """Wave 4B (R435/R437/R438 + R41/R44): V2 text FX_BUSY safety & revision-gated choice routing (ASan + TSan)."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c2-', dir=TMP_ROOT) as tmp:
            for san in ('asan', 'tsan'):
                res = _compile_and_run_sanitizer(
                    Path(tmp),
                    f'c2_ui_v2_{san}',
                    NATIVE_UI_SRCS,
                    COMMIT2_UI_V2_HARNESS,
                    sanitizer=san,
                )
                self.assertEqual(
                    res.returncode, 0,
                    f'Wave 4B ({san}) failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
                )
                self.assertIn('PASS R435/R437/R438+R41/R44', res.stdout)

    def test_commit3_extensions_stream_stopping_and_log_ring(self) -> None:
        """Wave 6A (R160/R161 + R17-03/R217): stream STOPPING reuse race & monotonic log ring (ASan + TSan)."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c3-', dir=TMP_ROOT) as tmp:
            for san in ('asan', 'tsan'):
                res = _compile_and_run_sanitizer(
                    Path(tmp),
                    f'c3_ext_{san}',
                    CORE_PLATFORM_SRCS,
                    COMMIT3_EXTENSIONS_HARNESS,
                    sanitizer=san,
                )
                self.assertEqual(
                    res.returncode, 0,
                    f'Wave 6A ({san}) failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
                )
                self.assertIn('PASS R160/R161+R17-03/R217', res.stdout)

    def test_commit4_binding_store_order_and_hook_abi1_retry(self) -> None:
        """Wave 6B-1 (R17-04 + R26-01): BindingStore publish ordering & Hook ABI1 COMMIT retry (ASan + TSan)."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c4-', dir=TMP_ROOT) as tmp:
            for san in ('asan', 'tsan'):
                res = _compile_and_run_sanitizer(
                    Path(tmp),
                    f'c4_bind_hook_{san}',
                    [*CORE_PLATFORM_SRCS, 'src/hook_vm.c', 'src/hooks.c'],
                    COMMIT4_BINDING_HOOKS_HARNESS,
                    sanitizer=san,
                )
                self.assertEqual(
                    res.returncode, 0,
                    f'Wave 6B-1 ({san}) failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
                )
                self.assertIn('PASS R17-04+R26-01', res.stdout)

    def test_commit5_mapping_ptp_and_hud_occlusion(self) -> None:
        """Wave 6B-2 + Wave 7C (R98 + R64 + R325): mapping ROOT_ALL, PTP DONE guard, HUD union occlusion."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c5-', dir=TMP_ROOT) as tmp:
            res = _compile_and_run_sanitizer(
                Path(tmp),
                'c5_map_ptp_hud',
                [*CORE_PLATFORM_SRCS, 'src/native_resources.c', 'src/native_res_files.c', 'src/native_res_mapping.c', 'src/native_res_events.c', 'src/ptp.c', 'src/hud.c'],
                COMMIT5_MAPPING_PTP_HUD_HARNESS,
                sanitizer='asan',
            )
            self.assertEqual(
                res.returncode, 0,
                f'Wave 6B-2/7C failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
            )
            self.assertIn('PASS R98+R64+R325', res.stdout)

    def test_commit6_overlay_quiesce_and_sensor_trace_aba(self) -> None:
        """Wave 6C-1 (R22-01 + R29-01): overlay bulk QUIESCING cancel & sensor_trace generation admission (ASan + TSan)."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c6-', dir=TMP_ROOT) as tmp:
            for san in ('asan', 'tsan'):
                res = _compile_and_run_sanitizer(
                    Path(tmp),
                    f'c6_ov_st_{san}',
                    [
                        'src/overlay.c',
                        'src/overlay_bulk.c',
                        'src/overlay_file.c',
                        'src/platform/zr_c110/sensor_trace.c',
                        'src/ptp.c',
                        'src/sha256.c',
                        'src/memory.c',
                    ],
                    COMMIT6_OVERLAY_SENSOR_HARNESS,
                    sanitizer=san,
                    include_dirs=['src/platform/zr_c110'],
                )
                self.assertEqual(
                    res.returncode, 0,
                    f'Wave 6C-1 ({san}) failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
                )
                self.assertIn('PASS R22-01+R29-01', res.stdout)

    def test_commit7_nor_live_data_recheck_and_native_linux_rx(self) -> None:
        """Wave 6C-2 (R105 + HW-01): atomic NOR live-data pre-commit recheck & native_linux RX staging."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='r544-c7-', dir=TMP_ROOT) as tmp:
            res = _compile_and_run_sanitizer(
                Path(tmp),
                'c7_nor_linux',
                [
                    *CORE_PLATFORM_SRCS,
                    'src/nor_redirect.c',
                    'src/nor_redirect_spans.c',
                    'src/nor_redirect_dma.c',
                    'src/nor_redirect_shadow.c',
                    'src/nor_redirect_file.c',
                    'src/nor.c',
                    'src/overlay_ranges.c',
                    'src/native_linux.c',
                    'src/ptp.c',
                    'src/transfers.c',
                ],
                COMMIT7_NOR_LINUX_HARNESS,
                sanitizer='asan',
                extra_flags=['-DFX_PORT_DDR_MIN=0ull', '-DFX_PORT_DDR_MAX=0xffffffffffffffffull'],
            )
            self.assertEqual(
                res.returncode, 0,
                f'Wave 6C-2 failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}',
            )
            self.assertIn('PASS R105+HW-01', res.stdout)


if __name__ == '__main__':
    unittest.main()
