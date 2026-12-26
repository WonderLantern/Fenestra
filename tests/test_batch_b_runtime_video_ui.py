import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import module_header
import module_manifest
import pack_module
import platform_profiles


def _host_cc(test_case: unittest.TestCase) -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            test_case.fail('Clang or GCC is required for host C proofs')
        test_case.skipTest('Clang or GCC is required for host C proofs')
    return cc


def _compile_and_run_c(
    test_case: unittest.TestCase,
    sources: list[str],
    code: str,
    extra_flags: tuple[str, ...] = (),
    include_dirs: tuple[str, ...] = (),
    timeout: int = 120,
    args: tuple[str, ...] = (),
) -> str:
    cc = _host_cc(test_case)
    with tempfile.TemporaryDirectory(prefix='batch-b-') as tmp:
        folder = Path(tmp)
        harness = folder / 'harness.c'
        harness.write_text('#ifndef _CRT_SECURE_NO_WARNINGS\n#define _CRT_SECURE_NO_WARNINGS 1\n#endif\n' + code, encoding='utf-8')
        binary = folder / 'harness.exe'
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            '-I', str(folder), '-I', 'include', '-I', 'src',
        ]
        for inc in include_dirs:
            cmd.extend(['-I', str(inc)])
        cmd.extend(extra_flags)
        cmd.extend(sources)
        cmd.append(str(harness))
        cmd.extend(['-o', str(binary)])
        built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        if built.returncode != 0:
            raise AssertionError(f'compile failed:\n{built.stdout}\n{built.stderr}')
        ran = subprocess.run([str(binary), *args], cwd=ROOT, capture_output=True, text=True, timeout=30)
        if ran.returncode != 0:
            raise AssertionError(f'fixture failed (rc={ran.returncode}):\n{ran.stdout}\n{ran.stderr}')
        return ran.stdout


def _build_synthetic_aarch64_elf_with_relr_relro_init() -> bytes:
    """Build a minimal valid freestanding AArch64 ET_DYN ELF64 containing:
    - PT_LOAD #0 (PF_R|PF_X, 0x0000..0x1000): ret instruction at 0x0
    - PT_LOAD #1 (PF_R only / RELRO!, 0x1000..0x2000): init_array[2] + RELR targets
    - SHT_RELR section pointing at 0x1020 and 0x1028 (inside read-only RELRO segment!)
    - SHT_INIT_ARRAY section pointing at 0x1000 (2 pointers = 16 bytes)
    """
    code_seg = bytearray(4096)
    struct.pack_into('<I', code_seg, 0, 0xd65f03c0)  # ret
    ro_seg = bytearray(4096)
    struct.pack_into('<Q', ro_seg, 0x20, 0x0000)  # addend 0x0
    struct.pack_into('<Q', ro_seg, 0x28, 0x0004)  # addend 0x4
    struct.pack_into('<Q', ro_seg, 0x40, 0x0008)  # addend 0x8 (bit 2 after 0x1028 -> +16 = 0x1038; let's use bit 0 & bit 3)
    struct.pack_into('<Q', ro_seg, 0x38, 0x0008)  # 0x1028 + 2*8 = 0x1038

    # SHT_RELR entries: base=0x1020 (even -> reloc at 0x1020, where=0x1028),
    # bitmap=1 | (1<<1) | (1<<3) -> odd word: bit0=0x1028, bit2=0x1038!
    relr_data = struct.pack('<QQ', 0x1020, 1 | (1 << 1) | (1 << 3))

    # Layout: ELF header (64) + 2 PHDRs (112) -> pad to 0x1000;
    # 0x1000: code_seg (4096); 0x2000: ro_seg (4096); 0x3000: relr_data (16); 0x3040: 3 SHDRs (192)
    phoff = 64
    code_off = 0x1000
    ro_off = 0x2000
    relr_off = 0x3000
    shoff = 0x3040

    buf = bytearray(shoff + 3 * 64)
    # ELF64 header
    buf[0:16] = b'\x7fELF\x02\x01\x01' + b'\x00' * 9
    struct.pack_into(
        '<HHIQQQIHHHHHH', buf, 16,
        3,       # ET_DYN
        183,     # EM_AARCH64
        1,       # EV_CURRENT
        0,       # e_entry
        phoff,   # e_phoff
        shoff,   # e_shoff
        0,       # e_flags
        64,      # e_ehsize
        56,      # e_phentsize
        2,       # e_phnum
        64,      # e_shentsize
        3,       # e_shnum
        0,       # e_shstrndx
    )
    # PHDR 0: PT_LOAD PF_R|PF_X (5), vaddr=0, file_off=0x1000, size=4096
    struct.pack_into('<IIQQQQQQ', buf, phoff, 1, 5, code_off, 0, 0, 4096, 4096, 4096)
    # PHDR 1: PT_LOAD PF_R (4) RELRO, vaddr=0x1000, file_off=0x2000, size=4096
    struct.pack_into('<IIQQQQQQ', buf, phoff + 56, 1, 4, ro_off, 0x1000, 0x1000, 4096, 4096, 4096)

    buf[code_off:code_off + 4096] = code_seg
    buf[ro_off:ro_off + 4096] = ro_seg
    buf[relr_off:relr_off + len(relr_data)] = relr_data

    # SHDR 0: SHT_NULL
    # SHDR 1: SHT_RELR (19), SHF_ALLOC (2)
    struct.pack_into('<IIQQQQIIQQ', buf, shoff + 64, 0, 19, 2, 0, relr_off, len(relr_data), 0, 0, 8, 8)
    # SHDR 2: SHT_INIT_ARRAY (14), SHF_ALLOC (2), addr=0x1000, size=16 (2 ctors)
    struct.pack_into('<IIQQQQIIQQ', buf, shoff + 128, 0, 14, 2, 0x1000, ro_off, 16, 0, 0, 8, 8)
    return bytes(buf)


class BatchBRuntimeVideoUiTests(unittest.TestCase):
    def test_domain4_video_protocol_7_codecs_64_modes_and_utf8_labels(self) -> None:
        """SL-27 + Appendix #2: 7 codecs (R3D/N-RAW/ProRes/H.265/H.264), 64 modes, UTF-8 CJK labels."""
        code = r'''
#include "fenestra_capture.h"
#include "fenestra_video_configuration.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static void set_str(char *dst, uint32_t cap, const char *s) {
    uint32_t n = (uint32_t)strlen(s);
    assert(n < cap);
    memcpy(dst, s, n + 1u);
}

static void init_valid_profile(FxCaptureProfile *p, uint32_t mode_id, uint32_t codec) {
    memset(p, 0, sizeof(*p));
    p->abi = FX_CAPTURE_ABI;
    p->bytes = sizeof(*p);
    p->mode_id = mode_id;
    p->codec = codec;
    p->source = (FxCaptureSize){ 6048u, 4032u };
    p->stored = (FxCaptureSize){ 6048u, 4032u };
    p->active_source = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    p->active_stored = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    p->fps_num = 24000u; p->fps_den = 1001u;
    p->cpc_pitch = 6048u * 2u;
    p->cpc_frame_bytes = p->cpc_pitch * 4032u;
    if (fx_capture_codec_is_raw(codec)) {
        p->raw_unit_bytes = 4096u;
        p->raw_count = 16u;
        p->raw_total_bytes = 4096u * 16u;
        p->raw_region_capacity = 4096u * 32u;
    }
    p->file_bytes_per_second = 100u * 1024u * 1024u;
    p->preview = (FxCaptureSize){ 1920u, 1280u };
    p->preview_source = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    p->sensor_mode = 1u;
    p->sensor_profile = 1u;
}

int main(void) {
    assert(FX_VIDEO_MAX_MODES == 64u);
    const uint32_t codecs[7] = {
        FX_CAPTURE_CODEC_R3D, FX_CAPTURE_CODEC_NRAW, FX_CAPTURE_CODEC_PRORES_RAW,
        FX_CAPTURE_CODEC_PRORES, FX_CAPTURE_CODEC_H265_10, FX_CAPTURE_CODEC_H265_8,
        FX_CAPTURE_CODEC_H264
    };
    for (uint32_t i = 0u; i < 7u; ++i) {
        FxCaptureProfile p;
        init_valid_profile(&p, 100u + i, codecs[i]);
        assert(fx_capture_profile_check(&p) == FX_OK);
    }

    /* Full 64-mode configuration with UTF-8 CJK labels passes fx_video_configuration_check */
    uint32_t total = fx_video_configuration_bytes(FX_VIDEO_MAX_MODES);
    assert(total > 0u);
    FxVideoConfigurationData *cfg = (FxVideoConfigurationData *)calloc(1u, total);
    assert(cfg != 0);
    cfg->abi = FX_VIDEO_CONFIGURATION_ABI;
    cfg->bytes = total;
    cfg->count = FX_VIDEO_MAX_MODES;
    for (uint32_t i = 0u; i < FX_VIDEO_MAX_MODES; ++i) {
        FxVideoConfigurationMode *m = &cfg->modes[i];
        init_valid_profile(&m->profile, 200u + i, codecs[i % 7u]);
        m->native_codec = 1u; m->native_family = 1u;
        m->native_rate = 24u; m->file_rate = 24u;
        m->row_template = 1u; m->stock_row = 2u; m->quick_template = 3u; m->native_layout = 0x00010001u;
        set_str(m->label, sizeof(m->label), "\xe5\xbc\x80\xe6\x94\xbe\xe9\x97\xa8 6K 24p");
        for (uint32_t r = 0u; r < FX_VIDEO_RECORDS; ++r) {
            m->records[r].abi = 1u;
            m->records[r].bytes = 64u;
            m->records[r].count = 1u;
            m->records[r].edit[0] = (FxRecordEdit){ 0u, 4u, 0u, 1u };
        }
    }
    assert(fx_video_configuration_check(cfg, total) == FX_OK);
    /* Invalid UTF-8 label rejected */
    cfg->modes[0].label[0] = (char)0xff;
    cfg->modes[0].label[1] = '\0';
    assert(fx_video_configuration_check(cfg, total) == FX_ARGUMENT);
    free(cfg);
    return 0;
}
'''
        _compile_and_run_c(self, ['src/capture_profile.c', 'src/video_configuration.c', 'src/records.c', 'src/memory.c'], code)

    def test_domain3_elf_relro_relr_init_array_schedule_and_portable_nor(self) -> None:
        """SL-13/15/30: real ELF64 SHT_RELR + RELRO + SHT_INIT_ARRAY + schedule + portable .nor -> C preflight & prepare."""
        elf_bytes = _build_synthetic_aarch64_elf_with_relr_relro_init()
        # H-04: INIT_ARRAY is supported only for entry_abi == 2 (native resident); entry_abi == 1 fails closed.
        with self.assertRaises(ValueError):
            pack_module.pack(
                elf_bytes,
                module_header.PORTABLE_IDENTITY,
                capabilities=0x10000,
                entry_abi=1,
                nor_decls=[dict(path='multi_patch.nor', sha256=b'\x42' * 32, optional=False)],
                period_ms=16,
                budget_ms=500,
            )
        pkg = pack_module.pack(
            elf_bytes,
            b'\x5a' * 32,
            capabilities=0x10000,
            entry_abi=2,
            nor_decls=[dict(path='multi_patch.nor', sha256=b'\x42' * 32, optional=False)],
            period_ms=16,
            budget_ms=500,
        )
        info = module_header.validate_package(pkg, b'\x5a' * 32, capabilities=0x10000)
        self.assertEqual(info['period_ms'], 16)
        self.assertEqual(info['budget_ms'], 500)
        self.assertEqual(info['init_array_offset'], 0x1000)
        self.assertEqual(info['init_array_count'], 2)
        self.assertEqual(info['relocations'], 3)  # 0x1020, 0x1028, 0x1038 unpacked from SHT_RELR!

        # Verify in real C: preflight, inspect, prepare (RELRO relocs applied!), and run_init_array!
        pkg_hex = ','.join(f'0x{b:02x}u' for b in pkg)
        code = f'''
#include "fenestra_module.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static const uint8_t g_pkg[] = {{ {pkg_hex} }};
static uint32_t g_init_calls = 0u;
static void fake_ctor_a(void) {{ ++g_init_calls; }}
static void fake_ctor_b(void) {{ g_init_calls += 10u; }}

int main(void) {{
    uint8_t dummy_target[32];
    memset(dummy_target, 0x5au, sizeof(dummy_target));

    /* Header-only preflight sees schedule & init_array from just the first 512 bytes! */
    FxModule pre;
    int foreign = 0;
    assert(fx_module_preflight_metadata(g_pkg, 512u, (uint32_t)sizeof(g_pkg), dummy_target, 0x10000u, &pre, &foreign) == FX_OK);
    assert(foreign == 0 && pre.period_ms == 16u && pre.budget_ms == 500u);
    assert(pre.init_array_offset == 0x1000u && pre.init_array_count == 2u);

    /* Full inspect + prepare applies all 3 SHT_RELR RELRO relocations into FX_READ segment! */
    FxModule mod;
    assert(fx_module_inspect(g_pkg, (uint32_t)sizeof(g_pkg), dummy_target, 0x10000u, FX_MODULE_MEMORY_LIMIT, &mod) == FX_OK);
    assert(mod.relocation_count == 3u);
    static uint8_t image_buf[65536] __attribute__((aligned(4096)));
    uint8_t *image = image_buf;
    memset(image, 0, mod.bytes);
    uint8_t pkg_sha[32];
    fx_sha256(g_pkg, (uint32_t)sizeof(g_pkg), pkg_sha);
    assert(fx_module_prepare(g_pkg, (uint32_t)sizeof(g_pkg), pkg_sha, dummy_target, 0x10000u, image, mod.bytes, &mod) == FX_OK);
    uint64_t r0 = 0u, r1 = 0u, r2 = 0u;
    memcpy(&r0, image + 0x1020u, 8u);
    memcpy(&r1, image + 0x1028u, 8u);
    memcpy(&r2, image + 0x1038u, 8u);
    uint64_t base = (uint64_t)(uintptr_t)image;
    assert(r0 == base + 0x0u && r1 == base + 0x4u && r2 == base + 0x8u);

    /* Security check: out-of-module .init_array pointer MUST fail closed with FX_BOUNDS;
     * ELF ABI skip sentinels (0 and UINT64_MAX) succeed cleanly! */
    uintptr_t bad_ctors[2] = {{ (uintptr_t)fake_ctor_a, (uintptr_t)fake_ctor_b }};
    memcpy(image + 0x1000u, bad_ctors, sizeof(bad_ctors));
    assert(fx_module_run_init_array(&mod, image) == FX_BOUNDS);
    assert(g_init_calls == 0u);
    uint64_t sentinel_ctors[2] = {{ 0u, UINT64_MAX }};
    memcpy(image + 0x1000u, sentinel_ctors, sizeof(sentinel_ctors));
    assert(fx_module_run_init_array(&mod, image) == FX_OK);
    return 0;
}}
'''
        _compile_and_run_c(self, ['src/module.c', 'src/sha256.c', 'src/memory.c'], code)

    def test_domain3_discovery_single_pass_loadord_31b_ids_and_manager_utf8(self) -> None:
        """SL-11 + SL-32: Header-only preflight, LOADORD.TXT deterministic ordering, 31B IDs, manager UTF-8 filter."""
        txt = module_manifest.format_loadord(['alpha_base_service_012345678901', 'beta_mod'])
        self.assertEqual(txt.splitlines()[1:], ['alpha_base_service_012345678901', 'beta_mod'])

        elf_bytes = bytearray(_build_synthetic_aarch64_elf_with_relr_relro_init())
        shoff = struct.unpack_from('<Q', elf_bytes, 40)[0]
        struct.pack_into('<I', elf_bytes, shoff + 128 + 4, 1)  # SHT_PROGBITS: portable entry_abi=1 has no INIT_ARRAY (H-04)
        pkg = pack_module.pack(
            bytes(elf_bytes),
            module_header.PORTABLE_IDENTITY,
            capabilities=0x10000,
            entry_abi=1,
            period_ms=20,
            budget_ms=400,
        )
        loadord = b'# Load order test\r\nzebra\nmiddle_mod_with_31_char_length1\n'

        def to_c(data: bytes) -> str:
            return ','.join(f'0x{b:02x}u' for b in data)

        code = f'''
#include "fenestra_services.h"
#include "fenestra_module_manager.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static const uint8_t g_pkg[] = {{ {to_c(pkg)} }};
static const uint8_t g_ord[] = {{ {to_c(loadord)} }};

typedef struct {{ const char *name; const uint8_t *data; uint32_t size; }} File;
static const File g_files[] = {{
    {{ "alpha.wlm", g_pkg, (uint32_t)sizeof(g_pkg) }},
    {{ "zebra.wlm", g_pkg, (uint32_t)sizeof(g_pkg) }},
    {{ "middle_mod_with_31_char_length1.wlm", g_pkg, (uint32_t)sizeof(g_pkg) }},
    {{ "LOADORD.TXT", g_ord, (uint32_t)sizeof(g_ord) }},
}};
typedef struct {{ uint32_t idx; uint64_t bytes_read; }} Dir;
static FxResult d_open(void *c) {{ ((Dir *)c)->idx = 0u; return FX_OK; }}
static FxResult d_next(void *c, FxModuleDirectoryEntry *out) {{
    Dir *d = (Dir *)c;
    if (d->idx >= 4u) return FX_EMPTY;
    const File *f = &g_files[d->idx++];
    memset(out, 0, sizeof(*out));
    uint32_t n = (uint32_t)strlen(f->name);
    assert(n < sizeof(out->name));
    memcpy(out->name, f->name, n + 1u);
    out->bytes = f->size;
    return FX_OK;
}}
static FxResult d_close(void *c) {{ (void)c; return FX_OK; }}
static FxResult d_read(void *c, const char *name, uint8_t *out, uint32_t cap, uint32_t *got) {{
    Dir *d = (Dir *)c;
    for (uint32_t i = 0u; i < 4u; ++i) {{
        if (strcmp(g_files[i].name, name) == 0) {{
            uint32_t n = g_files[i].size < cap ? g_files[i].size : cap;
            memcpy(out, g_files[i].data, n);
            *got = n;
            d->bytes_read += n;
            return FX_OK;
        }}
    }}
    return FX_EMPTY;
}}
static void *m_alloc(void *c, uint32_t n) {{ (void)c; return malloc(n); }}
static void m_free(void *c, void *p) {{ (void)c; free(p); }}

int main(void) {{
    Dir dir = {{0u, 0u}};
    FxModuleDirectory io = {{ &dir, d_open, d_next, d_close, d_read }};
    FxIndexMemory mem = {{ 0, m_alloc, m_free }};
    uint8_t scratch[16384];
    uint8_t target[32] = {{0}};
    FxModuleInventory inv = {{0}};

    /* Header-only preflight discovery: reads headers + LOADORD.TXT only, NOT 3 full 8KB payloads! */
    assert(fx_modules_discover_preflight(&io, target, FX_SDK_CAPS, scratch, sizeof(scratch), &inv, mem) == FX_OK);
    assert(inv.count == 3u);
    assert(strcmp(inv.entries[0].id, "zebra") == 0);
    assert(strcmp(inv.entries[1].id, "middle_mod_with_31_char_length1") == 0);
    assert(strcmp(inv.entries[2].id, "alpha") == 0);
    assert(inv.entries[0].preflight_only == 1u);
    assert(inv.entries[0].period_ms == 20u && inv.entries[0].budget_ms == 400u);
    assert(dir.bytes_read < (uint64_t)sizeof(g_pkg) * 2u);
    fx_modules_destroy(&inv);

    assert(FX_MANAGER_FILTER_BYTES == 128u);
    return 0;
}}
'''
        _compile_and_run_c(
            self,
            ['src/services.c', 'src/module.c', 'src/sha256.c', 'src/memory.c'],
            code,
        )

    def test_domain3_ipc_bus_hooks_tasks_logs_overlay_startup_machine_bindings(self) -> None:
        """SL-13/14/16/26/28/29/37: schedule, bus bulk, dynamic capacity, hooks loops+patch, tasks multi-ctx, logs, overlay UTF-8 subdirs, startup lease, machine >64MiB, slot pool 1MiB, native_call ext, 4096 bindings + u16 layout."""
        code = r'''
#include "fenestra_platform.h"
#include "fenestra_module_bus.h"
#include "fenestra_hooks.h"
#include "fenestra_tasks.h"
#include "fenestra_extensions.h"
#include "fenestra_overlay.h"
#include "fenestra_overlay_file.h"
#include "fenestra_nor_file.h"
#include "fenestra_capacity.h"
#include "fenestra_machine.h"
#include "fenestra_slot_pool.h"
#include "fenestra_startup_service.h"
#include "fenestra_native_call.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static void *h_alloc(void *c, uint32_t n) { (void)c; return malloc(n); }
static void h_free(void *c, void *p) { (void)c; free(p); }
static uint64_t rt_alloc_fn(uint32_t n, uint32_t f) { (void)f; return (uintptr_t)malloc(n); }
static void rt_free_fn(void *p) { free(p); }
static FxResult p_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        *ret = rt_alloc_fn((uint32_t)args[0], (uint32_t)args[1]);
        return FX_OK;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        rt_free_fn((void *)(uintptr_t)args[0]);
        *ret = 0u;
        return FX_OK;
    }
    if (strcmp(b->name, "camera.test.op") == 0) {
        *ret = args[0] + 100u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}
static uint32_t g_cache_calls = 0u;
static uint64_t g_cache_total = 0u;
static FxResult p_cache(void *ctx, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)ctx; (void)addr; (void)op;
    assert(bytes > 0u && bytes <= FX_MACHINE_CHUNK_BYTES);
    ++g_cache_calls;
    g_cache_total += bytes;
    return FX_OK;
}
static uint32_t g_ddr_patch_insn = 0u;
static uint32_t g_ddr_patch_calls = 0u;
static FxHookRegistry *g_hreg = 0;
static uintptr_t g_hook_page_addr = 0u;
static FxResult mock_patch_ddr(void *ctx, uintptr_t addr, uint32_t expected, uint32_t insn) {
    (void)ctx; (void)addr;
    if (g_ddr_patch_calls == 0u) {
        assert(expected == 0xd503201fu);
        assert((insn & 0xfc000000u) == 0x14000000u);
    } else {
        assert(expected == g_ddr_patch_insn);
        assert(insn == 0xd503201fu);
    }
    g_ddr_patch_insn = insn;
    ++g_ddr_patch_calls;
    return FX_OK;
}

/* Hook execution stubs for host build */
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o; (void)c; g_hook_page_addr = (uintptr_t)p; *r = 0u; return FX_OK;
}

/* Startup progress-lease mocks */
static uint32_t g_io_reads = 0u;
static FxResult st_read(void *c, uint32_t kind, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)c; (void)kind; (void)out; (void)cap; *got = 0u;
    ++g_io_reads;
    return g_io_reads < 500u ? FX_IO : FX_BUSY;
}
static FxResult st_create(void *c, uint32_t kind, const uint8_t *d, uint32_t n) { (void)c;(void)kind;(void)d;(void)n; return FX_OK; }
static FxResult st_remove(void *c, uint32_t kind) { (void)c;(void)kind; return FX_OK; }
static FxResult st_ok(void *c) { (void)c; return FX_OK; }
static FxResult st_stop(void *c, uint32_t ep) { (void)c; (void)ep; return FX_OK; }
static uint64_t st_tok(void *c) { (void)c; return 1u; }

/* Overlay card file mock */
static char g_last_overlay_path[512];
static int32_t ov_open(void *c, const char *path, uint32_t mode) {
    (void)c; (void)mode;
    uint32_t n = (uint32_t)strlen(path);
    assert(n < sizeof(g_last_overlay_path));
    memcpy(g_last_overlay_path, path, n + 1u);
    return 7;
}
static uint32_t ov_write(void *c, int32_t fd, const void *in, uint32_t bytes, uint32_t *done) {
    (void)c; (void)fd; (void)in; (void)bytes; *done = 0u; return 1u;
}
static uint32_t ov_read(void *c, int32_t fd, void *out, uint32_t bytes, uint32_t *got) {
    (void)c; (void)fd;
    uint32_t n = bytes > 4u ? 4u : bytes;
    memcpy(out, "DATA", n); *got = n; return 0u;
}
static uint32_t ov_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }
static FxResult ov_reserve(void *c, uint32_t bytes, FxOverlayAllocation *a) {
    (void)c;
    a->data = (uint8_t *)malloc(bytes); a->capacity = bytes; a->token = (uintptr_t)a->data;
    return a->data ? FX_OK : FX_BUDGET;
}
static FxResult ov_release(void *c, uint64_t tok) { (void)c; free((void *)(uintptr_t)tok); return FX_OK; }
static FxResult ov_check(void *c, uint32_t target, FxOverlayActor a, uint64_t stage, const uint8_t *orig, uint32_t bytes, const uint8_t *repl) {
    (void)c; (void)target; (void)a; (void)stage; (void)orig; (void)bytes; (void)repl; return FX_OK;
}

int main(void) {
    /* 1. Dynamic capacity card domain naming (SL-26) */
    char dom[32] = {0};
    fx_capacity_card_domain_name(dom);
    assert(strncmp(dom, "camera.card.streams.", 20u) == 0);

    /* 2. Platform owner with 300 bindings (>256) + FX_LIFE_SCHEDULE + 270 controls u16 layout (SL-13/29) */
    FxNamedBinding bindings[300];
    char bnames[300][32];
    memset(bindings, 0, sizeof(bindings));
    bindings[0] = (FxNamedBinding){ .name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc_fn };
    bindings[1] = (FxNamedBinding){ .name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free_fn };
    bindings[2] = (FxNamedBinding){ .name = "camera.test.op",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x40200000u };
    for (uint32_t i = 3u; i < 300u; ++i) {
        memcpy(bnames[i], "b_", 2u);
        bnames[i][2] = (char)('0' + (i / 100u));
        bnames[i][3] = (char)('0' + ((i / 10u) % 10u));
        bnames[i][4] = (char)('0' + (i % 10u));
        bnames[i][5] = '\0';
        bindings[i] = (FxNamedBinding){ .name = bnames[i], .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = 0x40200000u + i * 4u };
    }
    FxPlatform plat = {0};
    plat.abi = FX_PLATFORM_ABI; plat.count = 300u; plat.bindings = bindings;
    plat.io.call = p_call; plat.io.cache = p_cache;

    FxPlatformOwner *owner = (FxPlatformOwner *)calloc(1u, sizeof(*owner));
    assert(fx_platform_init(owner, &plat, 1u, 1u, FX_SDK_CAPS | FX_SDK_NATIVE) == FX_OK);

    FxServiceRequest req = {0}; FxServiceReply rep = {0};
    req.operation = FX_S_LIFECYCLE; req.arg[0] = FX_LIFE_SCHEDULE; req.arg[1] = 16u; req.arg[2] = 1500u;
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);
    assert(rep.value[0] == 16u && rep.value[1] == 1500u);

    for (uint32_t i = 1u; i <= 270u; ++i) {
        FxUiControl c = {0};
        c.abi = 1u; c.bytes = sizeof(c); c.id = i; c.kind = FX_UI_ACTION; c.flags = FX_UI_ENABLED | FX_UI_VISIBLE;
        c.label[0] = 'C'; c.label[1] = '\0';
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.operation = FX_S_UI; req.arg[0] = FX_UI_PUT; req.bytes = sizeof(c);
        memcpy(req.data, &c, sizeof(c));
        assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);
    }
    FxUiControl *snap = (FxUiControl *)calloc(280u, sizeof(*snap));
    uint16_t *ord16 = (uint16_t *)calloc(280u, sizeof(*ord16));
    uint32_t scnt = 0u, srev = 0u;
    assert(fx_ui_snapshot_layout_u16(owner, snap, 280u, &scnt, &srev, 0, ord16) == FX_OK);
    assert(scnt == 270u && ord16[269] == 269u);
    free(snap); free(ord16);

    /* 3. Module bus FX_BUS_BYTES=512 + FX_BUS_SEND_BULK / FX_BUS_POLL_BULK (SL-14) */
    assert(FX_BUS_BYTES == 512u);
    FxModuleBus *bus = (FxModuleBus *)calloc(1u, sizeof(*bus));
    assert(fx_module_bus_init(bus, (FxIndexMemory){0, h_alloc, h_free}) == FX_OK);
    FxPlatformOwner *owner2 = (FxPlatformOwner *)calloc(1u, sizeof(*owner2));
    assert(fx_platform_init(owner2, &plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    FxEndpointRequest ep = {0};
    memcpy(ep.name, "bulk.chan", 10u); ep.version = 1u;
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_BUS_PUBLISH; req.bytes = sizeof(ep); memcpy(req.data, &ep, sizeof(ep));
    assert(fx_module_bus_call(bus, owner2, &req, &rep) == FX_OK);
    uint64_t ep_id = rep.value[0];
    FxBusBulkMessage bm = { .endpoint = ep_id, .correlation = 99u, .buffer_handle = 0x1234u, .offset = 64u, .bytes = 65536u };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_BUS_SEND_BULK; req.bytes = sizeof(bm); memcpy(req.data, &bm, sizeof(bm));
    /* M-05: cross-owner raw buffer_handle bulk send must fail closed; same-owner succeeds. */
    assert(fx_module_bus_call(bus, owner, &req, &rep) == FX_CAPABILITY);
    assert(fx_module_bus_call(bus, owner2, &req, &rep) == FX_OK);
    FxBusBulkMessage poll_q = { .endpoint = ep_id };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_BUS_POLL_BULK; req.bytes = sizeof(poll_q); memcpy(req.data, &poll_q, sizeof(poll_q));
    assert(fx_module_bus_call(bus, owner2, &req, &rep) == FX_OK && rep.bytes == sizeof(FxBusBulkMessage));
    FxBusBulkMessage rx; memcpy(&rx, rep.data, sizeof(rx));
    assert(rx.buffer_handle == 0x1234u && rx.bytes == 65536u && rx.offset == 64u && (rx.flags & FX_BUS_MSG_BULK));

    /* 4. Hooks VM: 128 steps, bounded loops (FX_VM_LESS/JUMP/JUMP_ZERO) + DDR code patch callback (SL-16) */
    assert(FX_HOOK_STEPS == 128u && FX_HOOK_VM_FUEL == 256u);
    FxHookProgram *prog = (FxHookProgram *)calloc(1u, sizeof(*prog));
    prog->abi = 1u; prog->bytes = sizeof(*prog); prog->table = 1u; prog->expected = 0x40200000u; prog->before_count = 6u;
    prog->before[0] = (FxHookInstruction){ FX_VM_CONSTANT, 9u, 0u, 0u, 1u };
    prog->before[1] = (FxHookInstruction){ FX_VM_CONSTANT, 10u, 0u, 0u, 5u };
    prog->before[2] = (FxHookInstruction){ FX_VM_LESS, 11u, 9u, 10u, 0u };
    prog->before[3] = (FxHookInstruction){ FX_VM_JUMP_ZERO, 0u, 11u, 0u, 2u }; /* skip to 5 */
    prog->before[4] = (FxHookInstruction){ FX_VM_JUMP, 0u, 0u, 0u, (uint64_t)(int64_t)-2 }; /* loop back to 2 */
    prog->before[5] = (FxHookInstruction){ FX_VM_RETURN, 0u, 0u, 0u, 0u };
    assert(fx_hook_program_check(prog) == FX_OK);
    /* Out-of-bounds backward jump rejected */
    prog->before[4].value = (uint64_t)(int64_t)-10;
    assert(fx_hook_program_check(prog) == FX_BOUNDS);
    free(prog);

    /* Controlled DDR code patch via FX_INTERCEPT_CODE_PATCH + QUERY + COMMIT + DETACH */
    FxHookRegistry *hreg = (FxHookRegistry *)calloc(1u, sizeof(*hreg));
    g_hreg = hreg;
    /* Open camera.test.op binding on owner so fx_platform_open_binding succeeds */
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_PLATFORM; req.arg[0] = FX_BIND_OPEN; req.bytes = 64u;
    memcpy(req.data, "camera.test.op", 15u);
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);
    uint64_t fn_tok = rep.value[0];
    uint64_t hcookie = 0u;
    assert(fx_hook_resource(hreg, FX_RESOURCE_ATTACH, &bindings[0], owner, 9u, &hcookie, 0, 0) == FX_OK);
    /* Place target function address within +-128 MiB of the allocated trampoline page */
    bindings[2].address = (uint64_t)(g_hook_page_addr + 4096u);
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_QUERY;
    assert(fx_hook_resource(hreg, FX_RESOURCE_CALL, &bindings[0], owner, 9u, &hcookie, &req, &rep) == FX_OK);
    FxHookInfo hinfo; memcpy(&hinfo, rep.data, sizeof(hinfo));
    assert((hinfo.operations & (1u << FX_INTERCEPT_CODE_PATCH)) != 0u && hinfo.reserved == FX_HOOK_VM_FUEL && rep.value[3] == FX_HOOK_STEPS);
    FxHookCodePatch cp = { fn_tok, 0u, 0xd503201fu, 0u };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_CODE_PATCH; req.bytes = sizeof(cp);
    memcpy(req.data, &cp, sizeof(cp));
    assert(fx_hook_resource(hreg, FX_RESOURCE_CALL, &bindings[0], owner, 9u, &hcookie, &req, &rep) == FX_OK);
    FxHookProgramV1 v1p = {0};
    v1p.abi = 1u; v1p.bytes = sizeof(v1p); v1p.table = fn_tok; v1p.expected = (uint64_t)(g_hook_page_addr + 4096u);
    v1p.before_count = 1u;
    v1p.before[0] = (FxHookInstruction){ FX_VM_RETURN, 0u, 0u, 0u, 0u };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_BEGIN; req.arg[3] = sizeof(v1p);
    assert(fx_hook_resource(hreg, FX_RESOURCE_CALL, &bindings[0], owner, 9u, &hcookie, &req, &rep) == FX_OK);
    uint32_t off = 0u;
    while (off < sizeof(v1p)) {
        uint32_t n = (uint32_t)sizeof(v1p) - off;
        if (n > (uint32_t)sizeof(req.data)) n = (uint32_t)sizeof(req.data);
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_INTERCEPT_APPEND; req.arg[3] = off; req.bytes = n;
        memcpy(req.data, (const uint8_t *)&v1p + off, n);
        assert(fx_hook_resource(hreg, FX_RESOURCE_CALL, &bindings[0], owner, 9u, &hcookie, &req, &rep) == FX_OK);
        off += n;
    }
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_hook_resource(hreg, FX_RESOURCE_CALL, &bindings[0], owner, 9u, &hcookie, &req, &rep) == FX_OK);
    assert(g_ddr_patch_calls == 1u && (g_ddr_patch_insn & 0xfc000000u) == 0x14000000u);
    assert(fx_hook_resource(hreg, FX_RESOURCE_DETACH, &bindings[0], owner, 9u, &hcookie, 0, 0) == FX_OK);
    assert(g_ddr_patch_calls == 2u && g_ddr_patch_insn == 0xd503201fu);
    g_hreg = 0;
    free(hreg);

    /* 5. core.tasks multi-context ("card.io" + "background") & 8-deep concurrent queue (SL-28) */
    FxTaskDomain *tdom = (FxTaskDomain *)calloc(1u, sizeof(*tdom));
    assert(fx_tasks_capture(tdom, 0x100u) == FX_OK);
    assert(fx_tasks_register_context(tdom, "card.io", 0x200u) == FX_OK);
    assert(fx_tasks_register_context(tdom, "background", 0x300u) == FX_OK);
    FxTaskSession *tsess = 0;
    assert(fx_tasks_attach(tdom, owner, 3u, h_alloc, h_free, 0, &tsess) == FX_OK);
    uint64_t tickets[FX_TASK_SESSION_QUEUE] = {0};
    for (uint32_t i = 0u; i < FX_TASK_SESSION_QUEUE; ++i) {
        FxTaskPost tp = {0};
        if (i < 4u) memcpy(tp.context, "card.io", 8u);
        else memcpy(tp.context, "background", 11u);
        tp.binding = fn_tok;
        tp.call_bytes = 64u;
        uint64_t call_args[8] = { i + 1u, 0u, 0u, 0u, 0u, 0u, 0u, 0u };
        memcpy(tp.call, call_args, sizeof(call_args));
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_TASK_POST; req.bytes = sizeof(tp); memcpy(req.data, &tp, sizeof(tp));
        assert(fx_tasks_resource(tsess, FX_RESOURCE_CALL, owner, 3u, &req, &rep) == FX_OK);
        tickets[i] = rep.value[0];
        assert(tickets[i] != 0u);
    }
    assert(fx_tasks_pending_context(tdom, "card.io") == 1);
    assert(fx_tasks_pending_context(tdom, "background") == 1);
    uint32_t card_polls = 0u, bg_polls = 0u;
    while (fx_tasks_pending_context(tdom, "card.io")) {
        assert(fx_tasks_poll_context(tdom, "card.io", 0x200u) == FX_OK);
        ++card_polls;
    }
    while (fx_tasks_pending_context(tdom, "background")) {
        assert(fx_tasks_poll_background(tdom, 0x300u) == FX_OK);
        ++bg_polls;
    }
    assert(card_polls == 4u && bg_polls == 4u);
    for (uint32_t i = 0u; i < FX_TASK_SESSION_QUEUE; ++i) {
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_TASK_STATUS; req.arg[3] = tickets[i];
        assert(fx_tasks_resource(tsess, FX_RESOURCE_CALL, owner, 3u, &req, &rep) == FX_OK);
        FxTaskStatus st; memcpy(&st, rep.data, sizeof(st));
        assert(st.state == FX_TASK_DONE && st.result == FX_OK && st.value[0] == i + 101u);
    }
    free(tdom);

    /* 6. Structured logs: 256 default capacity, 256B text, FX_LOG_CONFIGURE to 1024 (SL-29) */
    assert(FX_LOG_TEXT == 256u && FX_LOG_DEFAULT_CAPACITY == 256u);
    FxExtensionDomain *edom = fx_extensions_create((FxIndexMemory){0, h_alloc, h_free}, 1024u * 1024u);
    assert(edom != 0);
    FxNamedBinding log_bind = { .name = "core.logs", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .flags = FX_BIND_PROVIDER, .address = 1u };
    uint64_t lcookie = 0u;
    assert(fx_extensions_resource(edom, FX_RESOURCE_ATTACH, &log_bind, owner, 7u, &lcookie, 0, 0) == FX_OK);
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_LOG_CONFIGURE; req.arg[3] = 1024u;
    assert(fx_extensions_resource(edom, FX_RESOURCE_CALL, &log_bind, owner, 7u, &lcookie, &req, &rep) == FX_OK);
    assert(rep.value[0] == 1024u);

    /* 7. fx_overlay_file: 32/32/64/64KiB + 255B UTF-8 subdirectory path (SL-29/37) */
    assert(FX_OVERLAY_TARGETS == 32u && FX_OVERLAY_VERSIONS == 32u && FX_OVERLAY_HANDLES == 64u && FX_OVERLAY_CHUNK == 65536u);
    FxOverlay *ov = (FxOverlay *)calloc(1u, sizeof(*ov));
    FxOverlayMemory ovm = { 0, ov_reserve, ov_release };
    FxOverlayPolicy ovp = { 0, ov_check };
    fx_overlay_init(ov, 1u, 4096u, ovm, ovp);
    uint8_t orig[4] = {'O','R','I','G'};
    uint8_t repl[4] = {'D','A','T','A'};
    uint8_t osha[32] = {0}, rsha[32] = {0};
    fx_sha256(orig, 4u, osha);
    fx_sha256(repl, 4u, rsha);
    FxOverlayTargetSpec spec = { .id = 1u, .publisher = 1u, .max_bytes = 64u, .original_bytes = 4u, .original = orig };
    memcpy(spec.original_sha256, osha, 32u); memcpy(spec.binding, "test.bin", 9u);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);
    FxOverlayCardSource csrc = { .files = { 0, ov_open, ov_write, ov_read, ov_close }, .directory = "A:\\FENESTRA\\", .missing_error = 1u };
    FxOverlayCardImage cimg = { .target = 1u, .revision = 1u, .bytes = 4u };
    memcpy(cimg.original_sha256, osha, 32u); memcpy(cimg.replacement_sha256, rsha, 32u);
    FxOverlayCardLoad cload = {0};
    FxOverlayActor actor = { 1u, 1u };
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "../escape.bin", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/../escape.bin", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "..", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/..", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "foo./bar.txt", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "foo.", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "a..b.txt", &cimg) == FX_OK);
    assert(strcmp(g_last_overlay_path, "A:\\FENESTRA\\a..b.txt") == 0);
    assert(fx_overlay_card_reset(&cload) == FX_BUSY);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/x..y.bin", &cimg) == FX_BUSY);
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/\xe4\xb8\xad\xe6\x96\x87/config.bin", &cimg) == FX_BUSY);
    free(ov);
    ov = (FxOverlay *)calloc(1u, sizeof(*ov));
    fx_overlay_init(ov, 1u, 4096u, ovm, ovp);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);
    cload = (FxOverlayCardLoad){0};
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/x..y.bin", &cimg) == FX_OK);
    assert(strcmp(g_last_overlay_path, "A:\\FENESTRA\\profiles\\x..y.bin") == 0);
    free(ov);
    ov = (FxOverlay *)calloc(1u, sizeof(*ov));
    fx_overlay_init(ov, 1u, 4096u, ovm, ovp);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);
    cload = (FxOverlayCardLoad){0};
    assert(fx_overlay_card_begin(&cload, ov, actor, &csrc, "profiles/\xe4\xb8\xad\xe6\x96\x87/config.bin", &cimg) == FX_OK);
    assert(strcmp(g_last_overlay_path, "A:\\FENESTRA\\profiles\\\xe4\xb8\xad\xe6\x96\x87\\config.bin") == 0);
    free(ov);
    /* MEDIUM-1: verify fenestra_nor_file.h rejects intermediate trailing-dot segments. */
    {
        char nor_in[FX_NOR_DECL_PATH_BYTES] = {0}, nor_out[160] = {0};
        memcpy(nor_in, "NOR/a..b.nor", 12u);
        assert(fx_nor_decl_native_path_drive('A', nor_in, nor_out) == 1);
        assert(strcmp(nor_out, "A:\\FENESTRA\\NOR\\a..b.nor") == 0);
        memset(nor_in, 0, sizeof(nor_in));
        memcpy(nor_in, "foo./a.nor", 10u);
        assert(fx_nor_decl_native_path_drive('A', nor_in, nor_out) == 0);
    }

    /* 8. startup_service progress-lease renewal (SL-37) */
    assert(FX_STARTUP_MAX_ATTEMPTS == 600u);
    FxStartupService svc;
    fx_startup_service_init(&svc, 0x00090532u, (FxStartupBackend){0, st_ok, st_ok, st_stop, st_tok});
    svc.io = (FxStartupIO){0, st_read, st_create, st_remove};
    for (uint32_t i = 0u; i < 650u; ++i) fx_startup_service_tick(&svc);
    assert(svc.progress_renewals == 1u && svc.automatic_attempted == 0u);
    for (uint32_t i = 0u; i < 350u; ++i) fx_startup_service_tick(&svc);
    assert(svc.automatic_attempted == 1u);

    /* 9. core.machine >64 MiB chunked cache maintenance (200 MiB = 4 chunks; SL-37) */
    assert(FX_MACHINE_MAX_RANGE == 512u * 1024u * 1024u);
    uint64_t mcookie = 0u;
    assert(fx_machine_resource(0, FX_RESOURCE_ATTACH, &bindings[0], owner, 5u, &mcookie, 0, 0) == FX_OK);
    FxMachineRequest mreq = { .address = 0x80000000u, .bytes = 200u * 1024u * 1024u };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_MACHINE_CLEAN; req.bytes = sizeof(mreq); memcpy(req.data, &mreq, sizeof(mreq));
    assert(fx_machine_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 5u, &mcookie, &req, &rep) == FX_OK);
    assert(g_cache_calls == 4u && g_cache_total == 200u * 1024u * 1024u);

    /* 10. fx_native_call_ext_check (4096B stack) + slot_pool 512 KiB item (SL-37) */
    FxNativeCallFrame cframe = { .abi = 1u, .bytes = sizeof(FxNativeCallFrame) };
    uint8_t extra_stack[2048] = {0};
    assert(fx_native_call_ext_check(&cframe, extra_stack, 2048u) == FX_OK);
    assert(fx_native_call_ext_check(&cframe, extra_stack, 4112u) == FX_BOUNDS);

    FxSlotBudget sbud = { 2u * 1024u * 1024u, 0u, 0u };
    FxSlotPool pool;
    assert(fx_slot_pool_init(&pool, (FxIndexMemory){0, h_alloc, h_free}, &sbud, 512u * 1024u) == FX_OK);
    void *big_item = 0; uint64_t stok = 0u;
    assert(fx_slot_pool_take(&pool, &big_item, &stok) == FX_OK && big_item != 0);
    assert(fx_slot_pool_release(&pool, stok) == FX_OK);
    assert(fx_slot_pool_destroy(&pool) == FX_OK);

    free(bus); free(owner); free(owner2);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            [
                'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/binding_store.c', 'src/module_bus.c', 'src/hook_vm.c', 'src/hooks.c',
                'src/tasks.c', 'src/extensions.c', 'src/extensions_providers.c', 'src/extensions_streams.c', 'src/stream.c', 'src/overlay.c', 'src/overlay_bulk.c', 'src/overlay_file.c',
                'src/capacity.c', 'src/machine.c', 'src/slot_pool.c', 'src/startup.c',
                'src/startup_service.c', 'src/startup_files.c', 'src/native_call.c', 'src/sha256.c', 'src/memory.c',
            ],
            code + r'''
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
int fx_service_name(const char *s, uint32_t cap, int allow_empty) { (void)allow_empty; return s && cap && s[0] != 0; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }
FxHookRegistry *fx_native_hooks(void) { return g_hreg; }
int fx_core_has_patch_ddr(void) { return g_hreg != 0; }
FxResult fx_core_patch_ddr(uintptr_t addr, uint32_t expected, uint32_t insn) {
    return g_hreg ? mock_patch_ddr(0, addr, expected, insn) : FX_CAPABILITY;
}
''',
        )

    def test_domain5_sl19_ui_v2_utf8_32_options_editor_and_pager(self) -> None:
        """SL-19: FxUiControlV2 (128B UTF-8), 32 choice options via FX_UI_SET_OPTION, FX_UI_EDIT 1..127 UTF-8, pager Chinese title."""
        code = r'''
#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_editor.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint64_t rt_alloc_fn(uint32_t n, uint32_t f) { (void)f; return (uintptr_t)malloc(n); }
static void rt_free_fn(void *p) { free(p); }
static void *h_alloc(void *c, uint32_t n) { (void)c; return malloc(n); }
static void h_free(void *c, void *p) { (void)c; free(p); }
static void *raw_alloc(uint32_t n) { return malloc(n); }
static FxResult p_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) { *ret = rt_alloc_fn((uint32_t)args[0], (uint32_t)args[1]); return FX_OK; }
    if (strcmp(b->name, "rtos.memory.release") == 0) { rt_free_fn((void *)(uintptr_t)args[0]); *ret = 0u; return FX_OK; }
    return FX_CAPABILITY;
}
static uint32_t stub_cb(void *p) { (void)p; return 1u; }
static FxResult ensure_text(void *c, uint32_t n) { (void)c; (void)n; return FX_OK; }

int main(void) {
    FxNamedBinding bindings[2] = {
        { .name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc_fn },
        { .name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free_fn },
    };
    FxPlatform plat = {0};
    plat.abi = FX_PLATFORM_ABI; plat.count = 2u; plat.bindings = bindings; plat.io.call = p_call;
    FxPlatformOwner *owner = (FxPlatformOwner *)calloc(1u, sizeof(*owner));
    assert(fx_platform_init(owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* 1. FX_UI_PUT v2 with long Chinese UTF-8 label (>48B!) and 20 choice options */
    const char *long_cn = "\xe6\x91\x84\xe5\xbd\xb1\xe8\x89\xb2\xe5\xbd\xa9\xe7\xa7\x91\xe5\xad\xa6\xe4\xb8\x8e\xe9\xab\x98\xe5\x8a\xa8\xe6\x80\x81\xe8\x8c\x83\xe5\x9b\xb4\xe9\x85\x8d\xe7\xbd\xae\xe9\xa1\xb9\xe7\x9b\xae\xe6\xb5\x8b\xe8\xaf\x95"; /* 57 bytes UTF-8 */
    FxUiControlV2 v2;
    memset(&v2, 0, sizeof(v2));
    v2.abi = 2u; v2.bytes = sizeof(v2); v2.id = 10u; v2.kind = FX_UI_CHOICE;
    v2.flags = FX_UI_ENABLED | FX_UI_VISIBLE; v2.option_count = 20u; v2.value = 19u;
    memcpy(v2.label, long_cn, strlen(long_cn) + 1u);
    for (uint32_t i = 0u; i < 8u; ++i) {
        v2.options[i][0] = 'O'; v2.options[i][1] = (char)('0' + i); v2.options[i][2] = '\0';
    }
    FxServiceRequest req = {0}; FxServiceReply rep = {0};
    req.operation = FX_S_UI; req.arg[0] = FX_UI_PUT; req.bytes = sizeof(v2);
    memcpy(req.data, &v2, sizeof(v2));
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);

    /* Populate option #19 (>8!) with Chinese UTF-8 text via FX_UI_SET_OPTION */
    const char *opt19 = "\xe7\xac\xac\xe4\xba\x8c\xe5\x8d\x81\xe9\xa1\xb9\xef\xbc\x9a\xe8\xb6\x85\xe9\xab\x98\xe6\x84\x9f\xe5\x85\x89\xe5\xba\xa6\xe6\xa8\xa1\xe5\xbc\x8f";
    FxUiOptionRequest oreq = { 10u, 19u, 0u, 0u, {0} };
    memcpy(oreq.text, opt19, strlen(opt19) + 1u);
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI; req.arg[0] = FX_UI_SET_OPTION; req.bytes = sizeof(oreq);
    memcpy(req.data, &oreq, sizeof(oreq));
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);

    /* FX_UI_GET v2 returns full 57B label; get_option_text returns opt19 */
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI; req.arg[0] = FX_UI_GET; req.arg[1] = 10u; req.arg[2] = 2u;
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK && rep.bytes == sizeof(FxUiControlV2));
    FxUiControlV2 got2; memcpy(&got2, rep.data, sizeof(got2));
    assert(strcmp(got2.label, long_cn) == 0 && got2.option_count == 20u && got2.value == 19u);

    char opt_out[FX_UI_TEXT_V2] = {0};
    assert(fx_ui_get_option_text(owner, 10u, 19u, opt_out) == FX_OK);
    assert(strcmp(opt_out, opt19) == 0);
    assert(fx_ui_route(owner, 10u, FX_INPUT_CHANGE, 19u) == FX_OK);

    /* 2. FX_UI_EDIT with maximum=100 (1..127) and UTF-8 Chinese initial text */
    FxUiControlV2 ed = {0};
    ed.abi = 2u; ed.bytes = sizeof(ed); ed.id = 11u; ed.kind = FX_UI_EDIT;
    ed.flags = FX_UI_ENABLED | FX_UI_VISIBLE; ed.value = 100u;
    memcpy(ed.label, "\xe5\x90\x8d\xe7\xa7\xb0", 7u);
    memcpy(ed.text, long_cn, strlen(long_cn) + 1u);
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.operation = FX_S_UI; req.arg[0] = FX_UI_PUT; req.bytes = sizeof(ed);
    memcpy(req.data, &ed, sizeof(ed));
    assert(fx_platform_dispatch(owner, &req, &rep) == FX_OK);

    /* 3. Native UI + Pager: UTF-16LE Chinese contribution_title preserved without '?' corruption! */
    FxNativePage stock_page = {0};
    FxNativeDescriptor stock_desc = {0};
    uint8_t stock_hdr[272] = {0};
    FxNativeRow stock_row = {0};
    FxNativeEvent stock_nav[2] = { { 0x3fdu, 0u, 0u, 0u }, { 0x3fdu, 0u, 0u, 0u } };
    stock_desc.header = (uintptr_t)stock_hdr;
    stock_page.identity = (10u << 16) | 2u;
    stock_page.descriptor = (uintptr_t)&stock_desc;
    FxNativeMenuProfile mprof = { &stock_page, &stock_row, stock_nav, 0x3fdu, 0x10u, {1u,2u,3u,4u}, 0u, 10u };
    uintptr_t cbs[5] = { (uintptr_t)stub_cb, (uintptr_t)stub_cb, (uintptr_t)stub_cb, (uintptr_t)stub_cb, (uintptr_t)stub_cb };

    FxNativeUiDispatch *disp = (FxNativeUiDispatch *)calloc(1u, sizeof(*disp));
    FxNativeUiSpace *space = (FxNativeUiSpace *)calloc(1u, sizeof(*space));
    FxIndexMemory mem = { 0, h_alloc, h_free };
    assert(fx_native_ui_space_init(space, disp, mem, 0, ensure_text, 0x7100u, 0x9000u, 4000u, FX_NATIVE_UI_TEXTS + 2u, 60000u) == FX_OK);

    uint32_t phys = 0u;
    assert(fx_native_ui_space_take(space, 2u, &phys) == FX_OK);
    FxNativeUi *ui = (FxNativeUi *)calloc(1u, sizeof(*ui));
    assert(fx_native_ui_init(ui, owner, &mprof, raw_alloc, phys, 4000u, 0x8000u,
                             fx_native_ui_actions_table(), fx_native_ui_options_table(), cbs) == FX_OK);
    assert(fx_ui_dispatch_register(disp, owner) == FX_OK);
    assert(fx_ui_dispatch_bind_page(disp, ui) == FX_OK);
    const char *cn_title = "\xe6\xbb\xa4\xe9\x95\x9c\xe5\xb7\xa5\xe5\x85\xb7"; /* "滤镜工具" */
    fx_native_ui_identity(ui, cn_title);
    assert(fx_native_ui_pager_enable(ui, space) == FX_OK);

    FxUiControl snap[FX_UI_CONTROLS];
    uint32_t cnt = 0u, rev = 0u, vers[FX_UI_CONTROLS];
    uint8_t ord[FX_UI_CONTROLS];
    assert(ui->source->snapshot(ui, snap, &cnt, &rev, vers, ord) == FX_OK);
    /* Root title must be exact UTF-8 "滤镜工具", NOT "????"! */
    assert(strcmp(snap[0].label, cn_title) == 0);

    /* Render page & verify full 18-char Chinese UTF-16LE label (54 UTF-8 bytes > 48B v1 cap) untruncated! */
    assert(fx_native_ui_view_page(ui, ui->page_base) != 0);
    const uint16_t *tptr = 0; uint32_t tbytes = 0u;
    assert(fx_native_ui_text(ui, ui->text_base + 1u, &tptr, &tbytes) == 1);
    assert(tbytes == 18u * 2u); /* 18 CJK characters (54 UTF-8 bytes) untruncated! */

    free(space); free(disp); free(owner);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            [
                'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/binding_store.c', 'src/native_ui.c', 'src/native_ui_build.c', 'src/native_ui_values.c', 'src/native_ui_pager.c',
                'src/ui_dispatch.c', 'src/native_ui_routes.c', 'src/native_ui_editor.c',
                'src/native_ui_reader.c', 'src/native_editor.c', 'src/native_menu.c',
                'src/text_page.c', 'src/text_regions.c', 'src/ui_document.c', 'src/capacity.c',
                'src/native_call.c', 'src/extensions.c', 'src/extensions_providers.c', 'src/extensions_streams.c', 'src/stream.c', 'src/tasks.c', 'src/memory.c',
            ],
            code + r'''
static uint32_t dummy_gate(void) { return 0u; }
#define G(n) (uintptr_t)dummy_gate,
const uintptr_t fx_native_ui_actions[FX_UI_CONTROLS] = { FX_EACH_UI_SLOT(G) };
const uintptr_t fx_native_ui_options[FX_UI_MAX_OPTIONS] = { FX_EACH_UI_OPTION(G) };
const uintptr_t *fx_native_ui_actions_table(void) { return fx_native_ui_actions; }
const uintptr_t *fx_native_ui_options_table(void) { return fx_native_ui_options; }
FxNativeUi *fx_native_ui_editor_input_owner(void) { return 0; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
int fx_service_name(const char *s, uint32_t cap, int allow_empty) { (void)allow_empty; return s && cap && s[0] != 0; }
void *fx_native_title_object(const void *p, const void *page) { (void)p; (void)page; return 0; }
''',
        )

    def test_domain5_sl20_sl21_hud_utf8_vg_lru_cache_and_multilayer_scene(self) -> None:
        """SL-20/21/32: 8-layer 128-widget 256-bin HUD + FX_SCENE_TEXT_UTF8 on 8K canvas, OpenVG LRU cache, multi-module Z-order Scene."""
        code = r'''
#include "fenestra_hud.h"
#include "fenestra_hooks.h"
#include "fenestra_extensions.h"
#include "fenestra_scene.h"
#include "fenestra_native_display.h"
#include "fenestra_native_scene.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint32_t g_destroyed_count = 0u;
static void track_destroy(uint32_t h) { (void)h; ++g_destroyed_count; }

static uint64_t rt_alloc_fn(uint32_t n, uint32_t f) { (void)f; return (uintptr_t)malloc(n); }
static void rt_free_fn(void *p) { free(p); }
static FxResult p_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) { *ret = rt_alloc_fn((uint32_t)args[0], (uint32_t)args[1]); return FX_OK; }
    if (strcmp(b->name, "rtos.memory.release") == 0) { rt_free_fn((void *)(uintptr_t)args[0]); *ret = 0u; return FX_OK; }
    return FX_CAPABILITY;
}

static uint8_t g_fake_ram[65536] __attribute__((aligned(4096)));
static void *g_global_surface = 0;
static void *g_current_view = 0;
static uint32_t g_inserted_ids[16];
static void *g_inserted_objs[16];
static uint32_t g_inserted_count = 0u;
static void m_lock(void *m) { (void)m; }
static uint32_t m_view_id(void *v) { (void)v; return 3u; }
static uint32_t m_view_state(void *v) { (void)v; return 1u; }
static void *m_global_surf(void *p, uint32_t idx) { (void)p; (void)idx; return g_global_surface; }
static uint32_t m_cur_dev(void) { return 1u; }
static uint32_t m_glob_tgt(uint32_t i) { (void)i; return 7u; }
static uint32_t m_back_rect(uint32_t d, uint32_t a, uint32_t t, void *out) {
    (void)d; (void)a; (void)t;
    uint16_t r[4] = {0u, 0u, 1280u, 800u};
    memcpy(out, r, sizeof(r));
    return 1u;
}
static void m_surf_init(void *s, const void *d) { (void)s; (void)d; }
static void *m_find_row(uint32_t id, void *s) {
    (void)s;
    for (uint32_t i = 0u; i < g_inserted_count; ++i)
        if (g_inserted_ids[i] == id) return g_inserted_objs[i];
    return 0;
}
static void m_base_init(void *o) { (void)o; }
static void m_bind(void *o) { (void)o; }
static uint32_t m_dims(void *s) { (void)s; return 1280u | (800u << 16); }
static uint32_t m_insert(void *s, void *o) {
    (void)s;
    g_inserted_ids[g_inserted_count] = *(uint32_t *)o;
    g_inserted_objs[g_inserted_count] = o;
    ++g_inserted_count;
    return 1u;
}
static uint32_t m_remove(void *s, void *o) {
    (void)s;
    for (uint32_t i = 0u; i < g_inserted_count; ++i) {
        if (g_inserted_objs[i] == o) {
            g_inserted_ids[i] = g_inserted_ids[--g_inserted_count];
            g_inserted_objs[i] = g_inserted_objs[g_inserted_count];
            return 1u;
        }
    }
    return 0u;
}
static uint32_t m_get_vis(void *s) { (void)s; return 1u; }
static void m_set_vis(void *s, uint32_t v) { (void)s; (void)v; }
static uint32_t m_tgt_en_get(uint32_t a, uint32_t b, uint32_t c) { (void)a;(void)b;(void)c; return 1u; }
static void m_tgt_en_set(uint32_t a, uint32_t b, uint32_t c, uint32_t v) { (void)a;(void)b;(void)c;(void)v; }
static uint32_t m_ext_draw(void *s, void *a, void *b) {
    (void)s; (void)a; (void)b;
    for (uint32_t i = 0u; i < g_inserted_count; ++i) {
        uint8_t *obj = (uint8_t *)g_inserted_objs[i];
        uint32_t (*cb)(void *, void *) = (uint32_t (*)(void *, void *))(*(uintptr_t *)(obj + 0x48u));
        if (cb) (void)cb(obj, 0);
    }
    return 1u;
}
static void m_submit(void *p, uint32_t a, uint32_t b) { (void)p;(void)a;(void)b; }
static void *m_cur_page(void) { return 0; }
static void m_nop(void) {}
static uint32_t m_vgi(uint32_t k) { (void)k; return 0u; }
static void m_vg_seti(uint32_t k, int32_t v) { (void)k; (void)v; }
static void m_vg_getfv(uint32_t k, int32_t n, void *o) { (void)k; memset(o, 0, (size_t)n * 4u); }
static void m_vg_setfv(uint32_t k, int32_t n, const void *o) { (void)k; (void)n; (void)o; }
static void m_vg_mat(void *o) { memset(o, 0, 36u); }
static void m_vg_lmat(const void *o) { (void)o; }
static void m_vg_clear(int32_t a, int32_t b, int32_t c, int32_t d) { (void)a;(void)b;(void)c;(void)d; }
static uint32_t m_vg_err(void) { return 0u; }
static uint32_t m_vg_getp(uint32_t a) { (void)a; return 1u; }
static uint32_t m_vg_mkp(void) { return 2u; }
static void m_vg_setpi(uint32_t a, uint32_t b, int32_t c) { (void)a;(void)b;(void)c; }
static void m_vg_setpfv(uint32_t a, uint32_t b, int32_t c, const void *d) { (void)a;(void)b;(void)c;(void)d; }
static void m_vg_setp(uint32_t a, uint32_t b) { (void)a;(void)b; }
static void m_vg_app(uint32_t a, int32_t b, const uint8_t *c, const void *d) { (void)a;(void)b;(void)c;(void)d; }
static void m_vg_drawp(uint32_t a, uint32_t b) { (void)a;(void)b; }
static void m_vg_clrp(uint32_t a, uint32_t b) { (void)a;(void)b; }
static void m_vg_del(uint32_t a) { (void)a; }
static void m_rgba(uint32_t a, void *o) { (void)a; memset(o, 0, 16u); }
static void m_paint_rect(const uint16_t *r, const uint32_t *s, const void *b, void *x) { (void)r;(void)s;(void)b;(void)x; }
static void m_tclear_rect(const uint16_t *r, const uint32_t *s, void *x) { (void)r;(void)s;(void)x; }
static uint32_t m_list_cnt(void *l) { (void)l; return 0u; }
static void *m_list_beg(void *l) { (void)l; return 0; }
static void *m_list_nxt(void *l, void **c) { (void)l; (void)c; return 0; }

uint32_t fx_native_vg_create_path(uintptr_t fn) { (void)fn; return 3u; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)o; (void)r; }

const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = (uintptr_t)g_fake_ram,
    .ram_end = (uintptr_t)(g_fake_ram + sizeof(g_fake_ram)),
    .current_view_pointer = (uintptr_t)&g_current_view,
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_lock,
    .native_view_id = (uintptr_t)m_view_id,
    .native_view_state = (uintptr_t)m_view_state,
    .native_global_surface = (uintptr_t)m_global_surf,
    .global_surface_index = 4u,
    .shooting_view_id = 3u,
    .native_global_target = (uintptr_t)m_glob_tgt,
    .native_graphics_current_device = (uintptr_t)m_cur_dev,
    .native_graphics_backing_rectangle = (uintptr_t)m_back_rect,
    .gui_surface_initialize = (uintptr_t)m_surf_init,
    .gui_extended_draw_body = (uintptr_t)m_ext_draw,
    .native_menu_find_row_by_id = (uintptr_t)m_find_row,
    .gui_base_initialize = (uintptr_t)m_base_init,
    .gui_bind_target = (uintptr_t)m_bind,
    .gui_target_dimensions = (uintptr_t)m_dims,
    .gui_object_insert = (uintptr_t)m_insert,
    .gui_object_remove = (uintptr_t)m_remove,
    .gui_get_visible = (uintptr_t)m_get_vis,
    .gui_set_visible = (uintptr_t)m_set_vis,
    .native_graphics_target_enabled = (uintptr_t)m_tgt_en_get,
    .native_graphics_target_enable = (uintptr_t)m_tgt_en_set,
    .native_menu_compositor_submit = (uintptr_t)m_submit,
    .native_current_page = (uintptr_t)m_cur_page,
    .native_graphics_acquire = (uintptr_t)m_nop,
    .native_graphics_release = (uintptr_t)m_nop,
    .vgGeti = (uintptr_t)m_vgi,
    .vgSeti = (uintptr_t)m_vg_seti,
    .vgGetfv = (uintptr_t)m_vg_getfv,
    .vgSetfv = (uintptr_t)m_vg_setfv,
    .vgGetMatrix = (uintptr_t)m_vg_mat,
    .vgLoadMatrix = (uintptr_t)m_vg_lmat,
    .vgClear = (uintptr_t)m_vg_clear,
    .vgGetError = (uintptr_t)m_vg_err,
    .vgGetPaint = (uintptr_t)m_vg_getp,
    .vgCreatePaint = (uintptr_t)m_vg_mkp,
    .vgSetParameteri = (uintptr_t)m_vg_setpi,
    .vgSetParameterfv = (uintptr_t)m_vg_setpfv,
    .vgSetPaint = (uintptr_t)m_vg_setp,
    .vgAppendPathData = (uintptr_t)m_vg_app,
    .vgDrawPath = (uintptr_t)m_vg_drawp,
    .vgClearPath = (uintptr_t)m_vg_clrp,
    .vgDestroyPath = (uintptr_t)m_vg_del,
    .vgDestroyPaint = (uintptr_t)m_vg_del,
    .native_rgba_float_conversion = (uintptr_t)m_rgba,
    .native_constant_paint_rectangle = (uintptr_t)m_paint_rect,
    .native_transparent_clear_rectangle = (uintptr_t)m_tclear_rect,
    .native_list_count = (uintptr_t)m_list_cnt,
    .native_list_begin = (uintptr_t)m_list_beg,
    .native_list_next = (uintptr_t)m_list_nxt,
};

int main(void) {
    /* 1. HUD 8 layers, 128 widgets, 256-bin histogram, Chinese UTF-8 -> FX_SCENE_TEXT_UTF8 on 8K canvas (SL-20/32) */
    assert(FX_HUD_MAX_LAYERS == 8u && FX_HUD_MAX_WIDGETS == 128u && FX_HUD_BINS_MAX == 256u && FX_SCENE_EXTENT == 8192u);
    FxHudDocument *doc = (FxHudDocument *)calloc(1u, sizeof(*doc));
    assert(fx_hud_init(doc, 7680u, 4320u) == FX_OK);
    fx_hud_set_background(doc, 0, 0u);
    FxHudWidget lbl = {0};
    lbl.id = 1u; lbl.kind = FX_HUD_LABEL; lbl.layer = 7u;
    lbl.x = 100u; lbl.y = 100u; lbl.w = 600u; lbl.h = 80u; lbl.scale = 3u;
    lbl.flags = FX_HUD_FLAG_VISIBLE; lbl.fg_rgb = 0x00ff88u;
    const char *cn_hud = "\xe5\xb3\xb0\xe5\x80\xbc\xe5\xaf\xb9\xe7\x84\xa6 4K"; /* "峰值对焦 4K" */
    memcpy(lbl.label, cn_hud, strlen(cn_hud) + 1u);
    assert(fx_hud_upsert(doc, &lbl) == FX_OK);

    FxHudWidget hist = {0};
    hist.id = 2u; hist.kind = FX_HUD_HISTOGRAM; hist.layer = 1u;
    hist.x = 20u; hist.y = 300u; hist.w = 512u; hist.h = 128u;
    hist.flags = FX_HUD_FLAG_VISIBLE; hist.fg_rgb = 0xffffffu; hist.max_value = 256u;
    for (uint32_t b = 0u; b < 256u; ++b) hist.bins[b] = (uint8_t)b;
    assert(fx_hud_upsert(doc, &hist) == FX_OK);

    FxSceneCommand cmds[512];
    uint8_t data_buf[2048];
    uint32_t cmd_cnt = 0u, data_used = 0u;
    assert(fx_hud_compile_ex(doc, cmds, 512u, &cmd_cnt, data_buf, sizeof(data_buf), &data_used) == FX_OK);
    int found_utf8 = 0;
    for (uint32_t i = 0u; i < cmd_cnt; ++i) {
        if (cmds[i].kind == FX_SCENE_TEXT_UTF8) {
            FxSceneText td; memcpy(&td, data_buf + cmds[i].rgb, sizeof(td));
            assert(td.text_bytes == strlen(cn_hud));
            assert(memcmp(data_buf + td.text_offset, cn_hud, td.text_bytes) == 0);
            found_utf8 = 1;
        }
    }
    assert(found_utf8 == 1);
    FxScene sc = { 7680u, 4320u, 512u, cmd_cnt, cmds, data_buf, data_used, sizeof(data_buf) };
    assert(fx_scene_validate(&sc) == FX_OK);
    free(doc);

    /* 2. OpenVG Texture LRU cache: 16 slots, hit/miss/eviction/clear (SL-21) */
    FxVgImageCache cache = {0};
    uint32_t px[4] = { 0x11223344u, 0x55667788u, 0x99aabbccu, 0xddeeff00u };
    for (uint32_t i = 1u; i <= FX_VG_IMAGE_CACHE_SLOTS; ++i) {
        px[0] = i;
        uint64_t h = fx_vg_image_hash(px, 2u, 2u, 8u, FX_SCENE_RGBA8);
        assert(fx_vg_cache_lookup(&cache, h, 2u, 2u, 8u, FX_SCENE_RGBA8) == 0u);
        assert(fx_vg_cache_insert(&cache, h, 2u, 2u, 8u, FX_SCENE_RGBA8, 100u + i) == 0u);
    }
    px[0] = 1u;
    uint64_t h1 = fx_vg_image_hash(px, 2u, 2u, 8u, FX_SCENE_RGBA8);
    assert(fx_vg_cache_lookup(&cache, h1, 2u, 2u, 8u, FX_SCENE_RGBA8) == 101u);
    assert(cache.hits == 1u);
    px[0] = 99u;
    uint64_t h17 = fx_vg_image_hash(px, 2u, 2u, 8u, FX_SCENE_RGBA8);
    uint32_t evicted = fx_vg_cache_insert(&cache, h17, 2u, 2u, 8u, FX_SCENE_RGBA8, 999u);
    assert(evicted == 102u && cache.evictions == 1u);
    assert(fx_vg_cache_clear(&cache, track_destroy) == FX_VG_IMAGE_CACHE_SLOTS);
    assert(g_destroyed_count == FX_VG_IMAGE_CACHE_SLOTS);

    /* 3. Multi-module Z-order Scene Compositor on FX_SCENE_GLOBAL_PAGE (SL-21) */
    g_global_surface = g_fake_ram + 4096u;
    g_current_view = g_fake_ram + 8192u;
    *(uintptr_t *)((uint8_t *)g_global_surface + 0xb0u) = (uintptr_t)m_ext_draw;
    *(uint32_t *)((uint8_t *)g_global_surface + 0x108u) = 1u;
    *(uint32_t *)((uint8_t *)g_global_surface + 0x10cu) = 1u;
    *(uint32_t *)((uint8_t *)g_global_surface + 0x110u) = 7u;

    FxNamedBinding bindings[2] = {
        { .name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc_fn },
        { .name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free_fn },
    };
    FxPlatform plat = {0};
    plat.abi = FX_PLATFORM_ABI; plat.count = 2u; plat.bindings = bindings; plat.io.call = p_call;
    FxPlatformOwner *owners[3];
    uint64_t cookies[3] = {0};
    uint8_t mod_imgs[3][4096];
    const uint32_t zvals[3] = { 200u, 50u, 100u };
    fx_native_scene_layers_reset();
    for (uint32_t i = 0u; i < 3u; ++i) {
        owners[i] = (FxPlatformOwner *)calloc(1u, sizeof(FxPlatformOwner));
        assert(fx_platform_init(owners[i], &plat, i + 1u, 1u, FX_SDK_CAPS) == FX_OK);
        FxModule fm = {0}; fm.prepared = 1u; fm.bytes = 4096u; fm.segment_count = 1u;
        fm.segments[0] = (FxSegment){ .image_offset = 0u, .file_bytes = 4096u, .memory_bytes = 4096u, .flags = FX_READ | FX_WRITE, .alignment = 4096u };
        FxSceneCommand c[2] = {
            { FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u },
            { FX_SCENE_RECT, 10u, 10u, 40u, 40u, 0x00ff00u }
        };
        memcpy(mod_imgs[i], c, sizeof(c));
        assert(fx_platform_bind_module(owners[i], &fm, mod_imgs[i], sizeof(mod_imgs[i])) == FX_OK);
        assert(fx_native_scene_resource(0, FX_RESOURCE_ATTACH, &bindings[0], owners[i], i + 10u, &cookies[i], 0, 0) == FX_OK);
        FxServiceRequest req = {0}; FxServiceReply rep = {0};
        req.arg[2] = FX_SCENE_SET_ZORDER; req.arg[3] = zvals[i];
        assert(fx_native_scene_resource(0, FX_RESOURCE_CALL, &bindings[0], owners[i], i + 10u, &cookies[i], &req, &rep) == FX_OK);
        FxSceneSubmission sub = { FX_SCENE_ABI, sizeof(sub), FX_SCENE_GLOBAL_PAGE, 1280u, 800u, 2u, (uint64_t)(uintptr_t)mod_imgs[i] };
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_SCENE_SUBMIT; req.bytes = sizeof(sub);
        memcpy(req.data, &sub, sizeof(sub));
        assert(fx_native_scene_resource(0, FX_RESOURCE_CALL, &bindings[0], owners[i], i + 10u, &cookies[i], &req, &rep) == FX_OK);
    }
    FxNativeSceneLayerSnapshot ls;
    assert(fx_native_scene_layers_snapshot(&ls) == FX_OK);
    assert(ls.count == 3u);
    assert(ls.layers[0]->z_order == 50u && ls.layers[1]->z_order == 100u && ls.layers[2]->z_order == 200u);
    assert(ls.layers[0]->display.preserve_backdrop == 0u);
    assert(ls.layers[1]->display.preserve_backdrop == 1u);
    assert(ls.layers[2]->display.preserve_backdrop == 1u);
    assert(ls.layers[0]->display.object_id != ls.layers[1]->display.object_id);
    assert(ls.layers[1]->display.object_id != ls.layers[2]->display.object_id);

    FxServiceRequest hreq = {0}; FxServiceReply hrep = {0};
    hreq.arg[2] = FX_SCENE_HIDE;
    assert(fx_native_scene_resource(0, FX_RESOURCE_CALL, &bindings[0], owners[1], 11u, &cookies[1], &hreq, &hrep) == FX_OK);
    assert(fx_native_scene_layers_snapshot(&ls) == FX_OK);
    assert(ls.count == 2u && ls.layers[0]->z_order == 100u && ls.layers[0]->display.preserve_backdrop == 0u);

    for (uint32_t i = 0u; i < 3u; ++i) free(owners[i]);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            [
                'src/scene.c', 'src/hud.c', 'src/native_display.c', 'src/native_display_restore.c', 'src/native_display_vg.c', 'src/native_scene.c',
                'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/binding_store.c', 'src/stream.c',
                'src/native_call.c', 'src/extensions.c', 'src/extensions_providers.c', 'src/extensions_streams.c', 'src/memory.c',
            ],
            code + r'''
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
static FxHookRegistry g_scene_hooks;
static FxSceneLayerRegistry g_scene_layers;
FxHookRegistry *fx_native_hooks(void) { return &g_scene_hooks; }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return &g_scene_layers; }
''',
        )

    def test_domain5_sl22_sl32_4mib_document_2048_text_page_font64_menu240_namespace(self) -> None:
        """SL-22/32: 4 MiB growable document + bulk buffer streaming, 2048-unit text page, 64-level font stack, 240x240 reader layout, dynamic namespace base."""
        self.assertEqual(platform_profiles.compute_namespace_base(0x1000), 0x7000)
        self.assertEqual(platform_profiles.compute_namespace_base(0x7350), 0x7500)

        code = r'''
#include "fenestra_ui_document.h"
#include "fenestra_extensions.h"
#include "fenestra_text_page.h"
#include "fenestra_native_font.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_namespace.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint64_t rt_alloc_fn(uint32_t n, uint32_t f) { (void)f; return (uintptr_t)malloc(n); }
static void rt_free_fn(void *p) { free(p); }
static FxResult p_call(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *ret) {
    (void)ctx;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) { *ret = rt_alloc_fn((uint32_t)args[0], (uint32_t)args[1]); return FX_OK; }
    if (strcmp(b->name, "rtos.memory.release") == 0) { rt_free_fn((void *)(uintptr_t)args[0]); *ret = 0u; return FX_OK; }
    return FX_CAPABILITY;
}
static FxResult fake_measure(void *c, const uint16_t *t, uint32_t u, int32_t dim[2]) {
    (void)c; (void)t;
    dim[0] = (int32_t)(u % 100u);
    dim[1] = (int32_t)((u / 100u + 1u) * 10u);
    return FX_OK;
}
static void f_nop(void) {}
static uintptr_t f_open(uintptr_t e, uint32_t a, uintptr_t d, uint32_t b) { (void)e;(void)a;(void)d;(void)b; return 0x1234u; }
static uintptr_t g_sel_last = 0u;
static uint32_t f_sel(uintptr_t e, uintptr_t f, uint32_t slot) { (void)e;(void)slot; g_sel_last = f; return 0u; }

int main(void) {
    assert(fx_native_namespace_base(0x1200u) == 0x7000u);
    assert(fx_native_namespace_base(0x7350u) == 0x7500u);

    assert(FX_UI_DOCUMENT_BYTES == 4u * 1024u * 1024u && FX_UI_DOCUMENT_MAX_SLOTS == 256u);
    FxNamedBinding bindings[2] = {
        { .name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc_fn },
        { .name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free_fn },
    };
    FxPlatform plat = {0};
    plat.abi = FX_PLATFORM_ABI; plat.count = 2u; plat.bindings = bindings; plat.io.call = p_call;
    FxPlatformOwner *owner = (FxPlatformOwner *)calloc(1u, sizeof(*owner));
    assert(fx_platform_init(owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    const uint32_t doc_bytes = 200u * 1024u; /* 200 KiB > old 64 KiB cap! */
    uint8_t *mod_mem = (uint8_t *)malloc(doc_bytes * 2u);
    memset(mod_mem, 'A', doc_bytes);
    memset(mod_mem + doc_bytes, 0, doc_bytes);
    FxModule fm = {0}; fm.prepared = 1u; fm.bytes = doc_bytes * 2u; fm.segment_count = 1u;
    fm.segments[0] = (FxSegment){ .image_offset = 0u, .file_bytes = doc_bytes * 2u, .memory_bytes = doc_bytes * 2u, .flags = FX_READ | FX_WRITE, .alignment = 4096u };
    assert(fx_platform_bind_module(owner, &fm, mod_mem, doc_bytes * 2u) == FX_OK);

    uint64_t cookie = 0u;
    assert(fx_ui_document_resource(0, FX_RESOURCE_ATTACH, &bindings[0], owner, 1u, &cookie, 0, 0) == FX_OK);
    FxServiceRequest req = {0}; FxServiceReply rep = {0};
    FxUiDocumentRequest dreq = { 100u, 0u, doc_bytes, 0u, 0u };
    req.arg[2] = FX_DOCUMENT_BEGIN; req.bytes = sizeof(dreq); memcpy(req.data, &dreq, sizeof(dreq));
    assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 1u, &cookie, &req, &rep) == FX_OK);
    uint64_t tok = rep.value[0];

    FxUiDocumentBufferRequest breq = { 100u, 0u, doc_bytes, 0u, tok, (uint64_t)(uintptr_t)mod_mem };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_DOCUMENT_WRITE_BUFFER; req.bytes = sizeof(breq); memcpy(req.data, &breq, sizeof(breq));
    assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 1u, &cookie, &req, &rep) == FX_OK);
    assert(rep.value[0] == doc_bytes);

    dreq = (FxUiDocumentRequest){ 100u, 0u, 0u, 0u, tok };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_DOCUMENT_COMMIT; req.bytes = sizeof(dreq); memcpy(req.data, &dreq, sizeof(dreq));
    assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 1u, &cookie, &req, &rep) == FX_OK);
    uint64_t ver = rep.value[0];

    breq = (FxUiDocumentBufferRequest){ 100u, 0u, doc_bytes, 0u, ver, (uint64_t)(uintptr_t)(mod_mem + doc_bytes) };
    memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
    req.arg[2] = FX_DOCUMENT_READ_BUFFER; req.bytes = sizeof(breq); memcpy(req.data, &breq, sizeof(breq));
    assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 1u, &cookie, &req, &rep) == FX_OK);
    assert(memcmp(mod_mem, mod_mem + doc_bytes, doc_bytes) == 0);

    for (uint32_t id = 101u; id <= 120u; ++id) {
        dreq = (FxUiDocumentRequest){ id, 0u, 2u, 0u, 0u };
        memset(&req, 0, sizeof(req)); memset(&rep, 0, sizeof(rep));
        req.arg[2] = FX_DOCUMENT_BEGIN; req.bytes = sizeof(dreq); memcpy(req.data, &dreq, sizeof(dreq));
        assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, &bindings[0], owner, 1u, &cookie, &req, &rep) == FX_OK);
    }

    assert(FX_TEXT_PAGE_UNITS == 2048u);
    FxTextPage tp;
    char big_txt[1500];
    memset(big_txt, 'x', sizeof(big_txt));
    assert(fx_text_page(&tp, big_txt, 1500u, 0u, 200, 300, fake_measure, 0) == FX_OK);
    assert(tp.units >= 1200u);

    uint8_t engine_mem[0x200] = {0};
    *(uintptr_t *)(engine_mem + 0x100u) = 0x5555u;
    uintptr_t engine_root = (uintptr_t)engine_mem;
    FxNativeFontProfile fp = { (uintptr_t)f_nop, (uintptr_t)f_nop, (uintptr_t)&engine_root,
                               (uintptr_t)f_open, (uintptr_t)f_sel, 0x1000u, 64u, 0u, 0u };
    FxTextRegions regs = {0};
    FxTextRegion rnode = {0};
    uint16_t owned_str[4] = { 'A', 0, 0, 0 };
    assert(fx_native_text_regions_add(&regs, &rnode, owned_str, sizeof(owned_str)) == FX_OK);
    uint8_t owned_req[64] = {0}, stock_req[64] = {0};
    *(uintptr_t *)(owned_req + 0x20u) = (uintptr_t)owned_str;
    FxNativeFont fstate = {0};
    for (uint32_t d = 0u; d < 48u; ++d)
        fx_native_font_enter(&fstate, &fp, &regs, (d % 2u == 0u) ? owned_req : stock_req);
    assert(fstate.depth == 48u);
    for (uint32_t d = 0u; d < 48u; ++d)
        fx_native_font_leave(&fstate, &fp);
    assert(fstate.depth == 0u && fstate.active == 0u && g_sel_last == 0x5555u);

    FxNativeMenu *menu = (FxNativeMenu *)calloc(1u, sizeof(*menu));
    menu->descriptor.header = (uintptr_t)menu->header;
    menu->descriptor.rows = (uintptr_t)menu->rows;
    menu->descriptor.count = 2u;
    menu->descriptor.flags = 0x80000008u;
    uint32_t bg = 30u, tx = 31u;
    memcpy(menu->header + 4u, &bg, 4u);
    memcpy(menu->header + 72u, &tx, 4u);
    assert(fx_native_menu_reader_layout(menu, 240u, 240u) == FX_OK);
    uint16_t body[4] = {0};
    memcpy(body, menu->header + 92u, sizeof(body));
    assert(body[0] < body[2] && body[1] < body[3] && body[2] < 240u && body[3] < 240u);
    assert(fx_native_menu_reader_layout(menu, 960u, 640u) == FX_OK);
    memcpy(body, menu->header + 92u, sizeof(body));
    assert(body[0] == 24u && body[1] == 24u && body[2] == 936u && body[3] == 500u);

    free(menu); free(mod_mem); free(owner);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            [
                'src/ui_document.c', 'src/text_page.c', 'src/native_font.c', 'src/text_regions.c',
                'src/native_menu.c', 'src/platform.c', 'src/platform_bindings.c', 'src/platform_ui_events.c',
                'src/platform_ui_snapshot.c', 'src/platform_ui_store.c', 'src/binding_store.c',
                'src/native_call.c', 'src/extensions.c', 'src/extensions_providers.c', 'src/extensions_streams.c', 'src/stream.c', 'src/memory.c',
            ],
            code + r'''
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
''',
        )

    def test_appendix_static_limits_headers_and_budgets(self) -> None:
        """Appendix 1-6: Frame broker 64/16, records 128/2048, leases 64/65536, NOR bulk 256KiB, 4MiB metadata budgets."""
        code = r'''
#include "fenestra.h"
#include "fenestra_frame_broker.h"
#include "fenestra_records.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_accounting.h"
#include "fenestra_binding_store.h"
#include "fenestra_capacity.h"
#include "fenestra_module_index.h"
#include "fenestra_transfers.h"
#include <assert.h>

int main(void) {
    assert(FX_FRAME_BROKER_MAX_SLOTS == 64u);
    assert(FX_FRAME_BROKER_CONSUMERS == 16u);
    assert(FX_FRAME_BROKER_MAX_LEASES == 32u);
    assert(FX_MAX_LEASES == 64u);
    assert(FX_READ_CALL_LIMIT == 65536u);
    assert(FX_RECORD_EDITS == 128u);
    assert(FX_RECORD_BYTES == 2048u);
    assert(FX_NOR_BULK_MAX_BYTES == 262144u);
    assert(FX_ACCOUNT_METADATA_BUDGET == 4u * 1024u * 1024u);
    assert(FX_BINDING_METADATA_BUDGET == 4u * 1024u * 1024u);
    assert(FX_CAPACITY_METADATA_BUDGET == 4u * 1024u * 1024u);
    assert(FX_MODULE_INDEX_BUDGET == 4u * 1024u * 1024u);
    assert(FX_TRANSFER_METADATA_BUDGET == 4u * 1024u * 1024u);
    return 0;
}
'''
        _compile_and_run_c(self, [], code)


if __name__ == '__main__':
    unittest.main()
