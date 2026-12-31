"""Regression and negative-case tests for 5f5e81b review fixes (C-01..C-03, H-01..H-10, M-01..M-12, L-02/L-05)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import inspect_nor_cpu as inc  # noqa: E402
import module_header as mh  # noqa: E402
from platform_profiles import BASE, load  # noqa: E402


def _run_c(tc: unittest.TestCase, sources: list[str], code: str, extra_flags: list[str] | None = None) -> None:
    cc = shutil.which('clang')
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('clang unavailable')
        tc.skipTest('clang unavailable')
    with tempfile.TemporaryDirectory(prefix='fx-rfix-', ignore_cleanup_errors=True) as tmp:
        td = Path(tmp)
        src = td / 't.c'
        exe = td / ('t.exe' if os.name == 'nt' else 't')
        src.write_text(code, encoding='utf-8')
        cmd = [
            cc, '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
            '-D_CRT_SECURE_NO_WARNINGS',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            *(extra_flags or []),
            str(src), *(str(ROOT / s) for s in sources), '-o', str(exe),
        ]
        built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        tc.assertEqual(built.returncode, 0, f'compile failed:\n{built.stdout}\n{built.stderr}')
        ran = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True)
        tc.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')


class ReviewFixes5f5e81bTests(unittest.TestCase):
    def test_compiled_z63_hal_and_private_call_isb_disassembly(self) -> None:
        """C-01 / H-01 / L-05: compile real z63 hal_profile.c & assemble private_call.S for AArch64."""
        clang = shutil.which('clang')
        objdump = shutil.which('llvm-objdump')
        if not (clang and objdump):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('clang and llvm-objdump required')
            self.skipTest('clang and llvm-objdump unavailable')
        with tempfile.TemporaryDirectory(prefix='fx-rfix-5f5-') as tmp:
            td = Path(tmp)
            # L-05: assemble real src/platform/common/private_call.S and inspect AArch64 machine code!
            priv_obj = td / 'private_call.o'
            subprocess.run(
                [clang, '--target=aarch64-none-elf', '-I', str(ROOT / 'include'), '-c', str(ROOT / 'src/platform/common/private_call.S'), '-o', str(priv_obj)],
                cwd=ROOT, check=True, timeout=30,
            )
            dis = subprocess.check_output([objdump, '-d', str(priv_obj)], cwd=ROOT, text=True, timeout=30).lower()
            insns = [
                re.sub(r'\s+', ' ', m.group(1)).strip()
                for ln in dis.splitlines()
                if (m := re.match(r'^\s*[0-9a-f]+:\s+[0-9a-f]{8}\s+(.*)$', ln))
            ]
            msr_idxs = [i for i, op in enumerate(insns) if op.startswith('msr ttbr0_el1')]
            self.assertGreaterEqual(len(msr_idxs), 2, f'expected >=2 msr ttbr0_el1 in private_call.S:\n{insns}')
            for idx in msr_idxs:
                self.assertEqual(insns[idx + 1], 'isb', f'missing isb right after msr ttbr0_el1: {insns[idx:idx+4]}')
                self.assertTrue(insns[idx + 2].startswith('dsb ish'), f'missing dsb ish after isb: {insns[idx:idx+4]}')

            # C-01 / H-01: compile real src/platform/z63_c201/hal_profile.c and assert live FxPortHal fields!
            from platform_profiles import PROFILES, firmware_tag
            prof = PROFILES['z63-c201']
            tag = firmware_tag(prof['sha256'])
            hdr_lines = [
                '#ifndef FX_PLATFORM_PORT_PROFILE_H',
                '#define FX_PLATFORM_PORT_PROFILE_H',
                '#include <stdint.h>',
                f'#define FX_TARGET_TAG "{tag}"',
                f'#define FX_TARGET_MODEL "{prof["model"]}"',
                f'#define FX_TARGET_VERSION "{prof["version"]}"',
                '#define FX_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(prof['sha256']))) + '}',
                '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, bytes.fromhex(prof['module_identity']))) + '}',
                "#define FX_TARGET_BOOT_DRIVE 'A'",
                '#define FX_TARGET_RECORD_IDENTITY 201u',
                '#define FX_PORT_DDR_MIN UINT64_C(0xa00000000)',
                '#define FX_PORT_DDR_MAX UINT64_C(0xa40000000)',
                f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/P_{tag}.BIN"',
                f'#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_{tag}.FLG"',
                f'#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_{tag}.0"',
                f'#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_{tag}.1"',
                f'#define FX_PORT_CARD_RENAME UINT64_C({prof["functions"]["camera.card.rename"]:#x})',
            ]
            for k, v in sorted(prof['port'].items()):
                hdr_lines.append(f'#define FX_PORT_{k} ' + (f'UINT64_C({v:#x})' if v >= 0x40000000 else f'{v}u'))
            if 'LOCALE_INDEX_ADDR' not in prof['port']:
                hdr_lines.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
            hdr_lines.append('#endif\n')
            (td / 'platform_port_profile.h').write_text('\n'.join(hdr_lines), encoding='ascii')
            (td / 'z63_debug_identity.h').write_text(
                'static const uint8_t fx_z63_debug_application[32]={0}, fx_z63_debug_module[32]={0}, fx_z63_debug_build[32]={0};\n',
                encoding='ascii',
            )
            c_hal = (
                '#include <assert.h>\n#include <stdint.h>\n#include "port_state.h"\n'
                '#undef FX_PORT_DEFINE_TARGET_EXPORTS\n#define FX_PORT_DEFINE_TARGET_EXPORTS(p)\n'
                'const FxNativeDisplayProfile fx_native_display_profile = {0};\n'
                'const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};\n'
                'const FxNativeRtosProfile fx_native_rtos_profile = {0};\n'
                'void *fx_z63_current_page(void) { return 0; }\n'
                'FxPtp *fx_port_menu_ptp(void) { return 0; }\n'
                'int fx_port_menu_ptp_active(void) { return 0; }\n'
                'void fx_port_ptp_disconnect(void) {}\n'
                'FxLinuxBridge *fx_port_menu_linux(void) { return 0; }\n'
                'uint64_t fx_z63_system_original(void *m, uint32_t s) { (void)m;(void)s; return 0u; }\n'
                'uint64_t fx_z63_navigate_original(uint32_t p) { (void)p; return 0u; }\n'
                'const FxNativePtpDescriptor *fx_z63_ptp_original_lookup(uint32_t op) { (void)op; return 0; }\n'
                'void fx_z63_ptp_original_session(uint32_t s) { (void)s; }\n'
                'uint32_t fx_z63_ptp_original_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }\n'
                '#include "hal_profile.c"\n'
                'const FxPortHal *fx_port_hal(void) { return fx_port_services.hal; }\n'
                'int main(void) {\n'
                '    const FxPortHal *h = fx_port_hal();\n'
                '    assert(h->menu.nav_terminal == 0x3f2u);\n'
                '    assert(h->menu.nav_back_event == 0x2b2u);\n'
                '    assert(h->menu.page_close_cb == UINT64_C(0x403c32c8));\n'
                '    assert(h->ui.editor->cancel == 0x2abu);\n'
                '    assert(h->ui.editor->accept == 0x2dcu);\n'
                '    return 0;\n'
                '}\n'
            )
            _run_c(
                self,
                ['src/memory.c'],
                c_hal,
                extra_flags=['-I', str(td), '-I', str(ROOT / 'src/platform/z63_c201'), '-I', str(ROOT / 'src/platform/common'), '-I', str(ROOT / 'src'), '-Wno-unused-const-variable'],
            )

    def test_c02_h02_nvm_virtual_nonblocking_and_races(self) -> None:
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_nvm_virtual.h"

typedef struct { char path[64]; uint8_t *data; uint32_t len; int used; } File;
static File g_files[16];
static int g_fds[16];
static uint32_t g_pos[16];
static FxNvmVirtualStore g_store;
static int g_fail_unlink;
static int g_reenter_in_write;
static int g_write_during_clear;
static int g_add_slot_in_write;
static int g_write_during_activate;
static int g_did_reenter, g_did_clear_write, g_did_add_slot, g_did_act_write;
static uint64_t g_now = 1000u;

static File *find_f(const char *p, int create) {
    for (int i = 0; i < 16; ++i) if (g_files[i].used && !strcmp(g_files[i].path, p)) return &g_files[i];
    if (!create) return NULL;
    for (int i = 0; i < 16; ++i) if (!g_files[i].used) {
        memset(&g_files[i], 0, sizeof(g_files[i]));
        g_files[i].used = 1;
        strncpy(g_files[i].path, p, 63);
        return &g_files[i];
    }
    return NULL;
}
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n ? n : 1); }
static void m_free(void *p) { free(p); }
static uint64_t m_now(void) { return g_now; }
static int32_t m_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    if (g_write_during_activate && !g_did_act_write) {
        g_did_act_write = 1;
        uint8_t tmp[4] = {9, 9, 9, 9};
        /* Before activate() publishes ACTIVE_BIT, concurrent writes must return 0 (no half-init IO!). */
        assert(fx_nvm_virtual_write(&g_store, 0x11u, tmp, 4u) == 0);
    }
    File *f = find_f(p, (flags & 0x300u) != 0u);
    if (!f) return (int32_t)UINT32_C(0x80000010);
    if (flags & 0x200u) { free(f->data); f->data = NULL; f->len = 0; }
    for (int i = 1; i < 16; ++i) if (!g_fds[i]) { g_fds[i] = (int)(f - g_files) + 1; g_pos[i] = 0; return i; }
    return -1;
}
static uint32_t m_read(int32_t fd, void *buf, uint32_t n, uint32_t *got) {
    *got = 0;
    File *f = &g_files[g_fds[fd] - 1];
    uint32_t rem = f->len > g_pos[fd] ? f->len - g_pos[fd] : 0;
    if (n > rem) n = rem;
    if (n) memcpy(buf, f->data + g_pos[fd], n);
    g_pos[fd] += n; *got = n; return 0;
}
static uint32_t m_write(int32_t fd, const void *buf, uint32_t n, uint32_t *put, void *res) {
    (void)res;
    if (g_reenter_in_write && !g_did_reenter) {
        g_did_reenter = 1;
        /* C-02: reentrant force_all poll_flush and clear MUST return FX_BUSY, never spin/deadlock! */
        assert(fx_nvm_virtual_poll_flush(&g_store, g_now, 1) == FX_BUSY);
        assert(fx_nvm_virtual_clear(&g_store, NULL, 0u) == FX_BUSY);
    }
    if (g_add_slot_in_write && !g_did_add_slot) {
        g_did_add_slot = 1;
        uint8_t extra[8] = {0xaa, 0xbb, 0xcc, 0xdd, 1, 2, 3, 4};
        assert(fx_nvm_virtual_write(&g_store, 0x22u, extra, sizeof(extra)) == 1);
    }
    File *f = &g_files[g_fds[fd] - 1];
    uint32_t need = g_pos[fd] + n;
    if (need > f->len) {
        f->data = realloc(f->data, need);
        f->len = need;
    }
    memcpy(f->data + g_pos[fd], buf, n);
    g_pos[fd] += n; *put = n; return 0;
}
static uint32_t m_close(int32_t fd) { g_fds[fd] = 0; return 0; }
static uint32_t m_unlink(const char *p) {
    if (g_write_during_clear && !g_did_clear_write) {
        g_did_clear_write = 1;
        uint8_t d[4] = {7, 7, 7, 7};
        assert(fx_nvm_virtual_write(&g_store, 0x11u, d, sizeof(d)) == 1);
    }
    if (g_fail_unlink) return 1u;
    File *f = find_f(p, 0);
    if (!f) return 1u;
    free(f->data); f->data = NULL; f->len = 0; f->used = 0; return 0u;
}
int main(void) {
    FxNvmVirtualIO io = { m_alloc, m_free, m_open, m_read, m_write, m_close, m_unlink, NULL, m_now, NULL, 'A', "606D61", {1} };
    FxNvmReplaySpec specs[2] = { {0x11u, 4u, 0}, {0x22u, 8u, 0} };
    g_write_during_activate = 1;
    assert(fx_nvm_virtual_activate(&g_store, &io, specs, 2u) == FX_OK);
    assert(g_did_act_write == 1);

    /* C-02 + H-02 poll_flush catches newly added slot 0x22 during write of 0x11. */
    uint8_t v1[4] = {1, 2, 3, 4};
    assert(fx_nvm_virtual_write(&g_store, 0x11u, v1, sizeof(v1)) == 1);
    g_reenter_in_write = 1;
    g_add_slot_in_write = 1;
    assert(fx_nvm_virtual_poll_flush(&g_store, g_now, 1) == FX_OK);
    assert(g_did_reenter == 1 && g_did_add_slot == 1);
    assert(atomic_load(&g_store.dirty_count) == 0u);

    /* H-02: failed unlink returns FX_IO, keeps cleared_state==0, and keeps monotonic generation. */
    g_fail_unlink = 1;
    assert(fx_nvm_virtual_clear(&g_store, specs, 2u) == FX_IO);
    assert(atomic_load(&g_store.cleared_state) == 0u);
    assert(atomic_load(&g_store.card_healthy) == 0u);
    uint64_t gen_after_fail = g_store.slots[0].generation;
    assert(gen_after_fail >= 1u);
    assert(fx_nvm_virtual_write(&g_store, 0x11u, v1, sizeof(v1)) == 1);
    assert(g_store.slots[0].generation > gen_after_fail);
    g_fail_unlink = 0;
    assert(fx_nvm_virtual_poll_flush(&g_store, g_now, 1) == FX_OK);

    /* H-02: concurrent write during clear() unlink prevents cleared_state=1. */
    g_write_during_clear = 1;
    assert(fx_nvm_virtual_clear(&g_store, specs, 2u) == FX_OK);
    assert(g_did_clear_write == 1);
    assert(atomic_load(&g_store.cleared_state) == 0u);

    /* Clean clear sets cleared_state=1; erase() clears cleared_state back to 0. */
    g_write_during_clear = 0;
    assert(fx_nvm_virtual_clear(&g_store, specs, 2u) == FX_OK);
    assert(atomic_load(&g_store.cleared_state) == 1u);
    assert(fx_nvm_virtual_erase(&g_store, 0x11u) == 1);
    assert(atomic_load(&g_store.cleared_state) == 0u);
    return 0;
}
'''
        _run_c(self, ['src/nvm_virtual.c', 'src/nvm_virtual_codec.c', 'src/memory.c'], code)

    def test_h04_init_array_rejected_for_el0(self) -> None:
        hdr = bytearray(160)
        hdr[0:8] = b'FENESTRA'
        struct.pack_into('<IIII', hdr, 8, 2, 160, 1, 0)
        hdr[24:56] = b'\x11' * 32
        struct.pack_into('<I', hdr, 88, 160)
        struct.pack_into('<I', hdr, 92, 64)
        struct.pack_into('<I', hdr, 100, 1)
        struct.pack_into('<Q', hdr, 128, 0)
        struct.pack_into('<II', hdr, 136, 2, 0)  # HEADER_FLAG_INIT_ARRAY on entry_abi=1
        struct.pack_into('<II', hdr, 152, 0, 1)
        with self.assertRaises(ValueError):
            mh.validate_package(bytes(hdr), b'\x11' * 32, capabilities=0xffffffff)
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "fenestra_module.h"
int main(void) {
    uint8_t fw[32]; memset(fw, 0x11, 32);
    uint8_t h[160]; memset(h, 0, sizeof(h));
    memcpy(h, "FENESTRA", 8);
    h[8] = 2; h[12] = 160; h[16] = FX_ABI; h[20] = FX_ISA_AARCH64;
    memcpy(h + 24, fw, 32);
    h[88] = 200u; h[92] = 64u; h[100] = 1u;
    h[116] = 1; /* entry_abi = 1 (EL0) */
    h[136] = FX_MODULE_HEADER_FLAG_INIT_ARRAY;
    h[156] = 1; /* init_array_count = 1 */
    FxModule m;
    assert(fx_module_preflight_metadata(h, sizeof(h), 200u, fw, UINT64_MAX, &m, NULL) == FX_CAPABILITY);
    h[8] = 4; h[116] = 2; /* version 4, entry_abi = 2 (native resident) */
    assert(fx_module_preflight_metadata(h, sizeof(h), 200u, fw, UINT64_MAX, &m, NULL) == FX_OK);
    return 0;
}
'''
        _run_c(self, ['src/module.c', 'src/sha256.c', 'src/memory.c'], code)

    def test_h06_h07_m01_m07_m09d_m12_unit_checks(self) -> None:
        # H-06: MAIR without 0xff fails closed.
        code_mmu = r'''
#include <assert.h>
#include "fenestra_native_mmu.h"
uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}
int main(void) {
    FxNativeMmuGeometry g;
    assert(fx_native_mmu_geometry_from_regs(UINT64_C(0x200803519), 2u, UINT64_C(0x0400), &g) == FX_CAPABILITY);
    assert(fx_native_mmu_geometry_from_regs(UINT64_C(0x200803519), 2u, UINT64_C(0xff00), &g) == FX_OK);
    assert(g.wbwa_mair_idx == 1u);
    return 0;
}
'''
        _run_c(self, ['src/native_mmu_engine.c', 'src/mmu_geometry.c', 'src/memory.c'], code_mmu)

        # H-07: LFN .off reverse translation up to 31 chars, rejects 32+.
        code_shim = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#define FX_PORT_SHIM_TEST 1
#include "fenestra_port_card_shim.h"
static void set_lfn(uint8_t d[0x220], const char *s) {
    memset(d, 0, 0x220);
    for (size_t i = 0; s[i]; ++i) d[14u + i * 2u] = (uint8_t)s[i];
}
static void get_lfn(const uint8_t d[0x220], char *out) {
    size_t i = 0;
    for (; d[14u + i * 2u]; ++i) out[i] = (char)d[14u + i * 2u];
    out[i] = 0;
}
int main(void) {
    uint8_t d[0x220]; char out[128];
    const char *n31 = "abcdefghijklmnopqrstuvwxy012345.off";
    const char *n32 = "abcdefghijklmnopqrstuvwxy0123456.off";
    set_lfn(d, n31); fx_port_translate_module_dirent(d); get_lfn(d, out);
    assert(strcmp(out, "abcdefghijklmnopqrstuvwxy012345.wlm.disabled") == 0);
    set_lfn(d, n32); fx_port_translate_module_dirent(d); get_lfn(d, out);
    assert(strcmp(out, n32) == 0);
    return 0;
}
'''
        _run_c(self, [], code_shim)

        # M-07 / M-05 / M-12: compile real module_bus.c & fenestra_safe_format.h + fenestra_native_rtos.h contracts.
        code_contracts = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_module_bus.h"
#include "fenestra_safe_format.h"
#include "fenestra_native_rtos.h"

_Static_assert(FX_SAFE_FORMAT_NAME_MAX == 768u, "safe format name max");
_Static_assert(FX_SAFE_FORMAT_PATH_MAX == 1024u, "safe format path max");
_Static_assert(FX_RTOS_OP_CALL_EXT_RESULT > 0u, "rtos call ext result op");

static void *b_alloc(void *c, uint32_t n) { (void)c; return calloc(1u, n ? n : 1u); }
static void b_free(void *c, void *p) { (void)c; free(p); }

int main(void) {
    FxModuleBus bus;
    memset(&bus, 0, sizeof(bus));
    FxIndexMemory mem = {0, b_alloc, b_free};
    assert(fx_module_bus_init(&bus, mem) == FX_OK);
    FxPlatformOwner o1, o2;
    memset(&o1, 0, sizeof(o1));
    memset(&o2, 0, sizeof(o2));
    o1.owner = 1u; o1.generation = 1u; o1.phase = FX_OWNER_RUNNING;
    o2.owner = 2u; o2.generation = 1u; o2.phase = FX_OWNER_RUNNING;
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    FxEndpointRequest ep = { .name = "svc.owner1", .version = 1u };
    q.arg[2] = FX_BUS_PUBLISH;
    memcpy(q.data, &ep, sizeof(ep)); q.bytes = sizeof(ep);
    assert(fx_module_bus_call(&bus, &o1, &q, &a) == FX_OK);
    uint64_t token = a.value[0];
    /* M-05: cross-owner unregistration must return FX_CAPABILITY! */
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    FxModuleMessage rm_msg;
    memset(&rm_msg, 0, sizeof(rm_msg));
    rm_msg.endpoint = token;
    q.arg[2] = FX_BUS_REMOVE;
    q.bytes = sizeof(rm_msg);
    memcpy(q.data, &rm_msg, sizeof(rm_msg));
    assert(fx_module_bus_call(&bus, &o2, &q, &a) == FX_CAPABILITY);
    assert(fx_module_bus_call(&bus, &o1, &q, &a) == FX_OK);
    assert(fx_module_bus_destroy(&bus) == FX_OK);
    return 0;
}
'''
        _run_c(self, ['src/module_bus.c', 'src/slot_pool.c', 'src/services.c', 'src/module.c', 'src/sha256.c', 'src/memory.c'], code_contracts)

    def test_h03_and_m09a_nor_cpu_ram_range_and_multihop_closure(self) -> None:
        fw_env = os.environ.get('FENESTRA_TEST_Z63_FW')
        if not fw_env or not Path(fw_env).is_file():
            self.skipTest('FENESTRA_TEST_Z63_FW not set')
        _, data = load('z63-c201', Path(fw_env))
        rep = inc.verify_nor_cpu('z63-c201', data)
        self.assertEqual(rep['ram_range'], [0xa00000000, 0xa40000000])
        orig = inc.PROFILES['z63-c201']['extra_protected']
        try:
            inc.PROFILES['z63-c201']['extra_protected'] = orig[1:]
            with self.assertRaises(ValueError):
                inc.verify_nor_cpu('z63-c201', data)
        finally:
            inc.PROFILES['z63-c201']['extra_protected'] = orig


if __name__ == '__main__':
    unittest.main()
