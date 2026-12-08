"""Host packer and real C transport tests using synthetic files."""
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'host'))
from card_payload import ADDRESS, CAPACITY, pack


class CardPayloadTests(unittest.TestCase):
    def test_format_and_bounds(self):
        image = bytes.fromhex('1f2003d5c0035fd6')
        crc = zlib.crc32(image) & 0xffffffff
        self.assertEqual(pack(image,4),struct.pack('<4sIIII',b'FNB2',20,8,4,crc)+image)
        for entry in (-4,2,8):
            with self.assertRaises(ValueError):
                pack(image,entry)
        for size in (3,CAPACITY+1):
            with self.assertRaises(ValueError):
                pack(bytes(size),0)
        header = (ROOT/'include/fenestra_card_payload.h').read_text(encoding='ascii')
        self.assertIn(f'FX_CARD_PAYLOAD_ADDRESS {ADDRESS:#x}',header)
        self.assertIn(f'FX_CARD_PAYLOAD_CAPACITY {CAPACITY:#x}',header)

    def test_native_reader_and_packer(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        if not compiler:
            self.fail('Clang or GCC is required for the card reader fixture')
        build = ROOT/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='card-payload-',dir=build) as tmp:
            folder = Path(tmp)
            binary = folder/'fixture.exe'
            compiled = subprocess.run([compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion',
                '-Wshadow','-I','include','src/card_payload.c','src/memory.c','tests/card_payload_fixture.c',
                '-o',str(binary)],cwd=ROOT,capture_output=True,text=True,timeout=120)
            self.assertEqual(compiled.returncode,0,compiled.stdout+compiled.stderr)
            fixture = subprocess.run([str(binary)],cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertEqual(fixture.returncode,0,fixture.stdout+fixture.stderr)
            raw, card_file = folder/'entry.raw',folder/'BOOT.BIN'
            image = bytes.fromhex('c0035fd6')
            raw.write_bytes(image)
            command = [sys.executable,'-B','fenestra.py','card-payload','--image',str(raw),
                       '--output',str(card_file)]
            wrapped = subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertEqual(wrapped.returncode,0,wrapped.stdout+wrapped.stderr)
            self.assertEqual(card_file.read_bytes(),pack(image,0))
            duplicate = subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertNotEqual(duplicate.returncode,0)
            self.assertEqual(card_file.read_bytes(),pack(image,0))

    def test_port_install_abort_rollback_and_bounded_wait(self):
        """Fault-injection tests on real src/card_port_install.c (BOOT-04, BOOT-05, BOOT-06)."""
        compiler = shutil.which('clang') or shutil.which('gcc')
        if not compiler:
            self.fail('Clang or GCC is required for the port install fixture')
        build = ROOT/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='port-install-',dir=build) as tmp:
            folder = Path(tmp)
            (folder/'card_port_install_test_defs.h').write_text(
                'extern uint8_t g_test_control[4096];\n'
                'extern uint8_t g_test_pages[2][4096];\n'
                'extern uint8_t g_test_phase_page[4096];\n'
                'extern const FxPortRoute fx_card_port_routes[2];\n'
                'static inline uintptr_t fx_test_site_ptr(uint32_t s) {\n'
                '    uint32_t page = (s - 0x40200000u) >> 12;\n'
                '    return (uintptr_t)&g_test_pages[page][s & 0xfffu];\n'
                '}\n'
                '#define FX_ROUTE_SITE_PTR(s) fx_test_site_ptr((s))\n'
                '#define FX_ROUTE_ALIAS_PTR(base, idx) ((uintptr_t)(0x70061000u + (idx) * 4096u))\n'
                'uintptr_t fx_test_write_ptr(uintptr_t alias_base, uintptr_t off);\n'
                '#define FX_ROUTE_WRITE_PTR(a, o) fx_test_write_ptr((a), (o))\n'
                '#define FX_PHASE_ALIAS_ADDR ((uintptr_t)0x70060000u)\n'
                '#define FX_ROUTE_ALIASES_ADDR ((uintptr_t)0x70061000u)\n'
                '#define ROUTE_COUNT 2u\n',
                encoding='ascii',
            )
            harness = folder/'harness.c'
            harness.write_text(
                '#include <assert.h>\n'
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include <string.h>\n'
                'uint8_t g_test_control[4096] __attribute__((aligned(4096)));\n'
                'uint8_t g_test_pages[2][4096] __attribute__((aligned(4096)));\n'
                'uint8_t g_test_phase_page[4096] __attribute__((aligned(4096)));\n'
                '_Atomic uint32_t fx_card_port_phase = 0u;\n'
                '#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_test_control)\n'
                '#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_test_control)\n'
                '#define FX_PORT_INSTALL_TEST 1\n'
                '#include "card_boot_native.h"\n'
                'typedef struct { uint32_t site, before, link, gate; } TestRoute;\n'
                'static int g_abort_on_map_count = -1;\n'
                'static int g_map_calls = 0;\n'
                'static int g_fail_remap = 0;\n'
                'static int g_fail_unmap_at = -1;\n'
                'static int g_unmap_calls = 0;\n'
                'static int g_wait_calls = 0;\n'
                'static uintptr_t g_alias_target[4];\n'
                'static uintptr_t alias_slot(uintptr_t a) { return (a - 0x70060000u) >> 12; }\n'
                'uintptr_t fx_test_write_ptr(uintptr_t alias_base, uintptr_t off) {\n'
                '    uintptr_t s = alias_slot(alias_base);\n'
                '    if (s == 0u) return (uintptr_t)&fx_card_port_phase;\n'
                '    return g_alias_target[s] + off;\n'
                '}\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t addr, uintptr_t alias) {\n'
                '    ++g_map_calls;\n'
                '    if (g_fail_remap && g_map_calls > 3) return FX_IO;\n'
                '    if (g_abort_on_map_count == g_map_calls) {\n'
                '        atomic_fetch_or((_Atomic uint32_t *)(g_test_control + 4u), FX_BOOT_GATE_ABORT);\n'
                '    }\n'
                '    uintptr_t s = alias_slot(alias);\n'
                '    if (s < 4u) g_alias_target[s] = addr;\n'
                '    return FX_OK;\n'
                '}\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t alias) {\n'
                '    ++g_unmap_calls;\n'
                '    if (g_unmap_calls == g_fail_unmap_at) return FX_CLOSE;\n'
                '    uintptr_t s = alias_slot(alias);\n'
                '    if (s < 4u) g_alias_target[s] = 0u;\n'
                '    return FX_OK;\n'
                '}\n'
                'void fx_card_boot_clean(uintptr_t a, uint32_t n) { (void)a; (void)n; }\n'
                'void fx_card_boot_sync_instructions(void) {}\n'
                'FxCardMountState fx_card_boot_mount_state(void *c) { (void)c; return FX_CARD_MOUNT_PENDING; }\n'
                'uint64_t fx_card_boot_clock_ms(void *c) { (void)c; return 0u; /* stalled clock */ }\n'
                'FxResult fx_card_boot_wait_ms(void *c, uint32_t ms) { (void)c; (void)ms; ++g_wait_calls; return FX_OK; }\n'
                '#include "card_port_install.c"\n'
                'const FxPortRoute fx_card_port_routes[2] = {\n'
                '    {0x40200010u, 0xd503201fu, 0u, 0x40200100u},\n'
                '    {0x40201020u, 0xd503201fu, 1u, 0x40201200u},\n'
                '};\n'
                'static void reset_env(void) {\n'
                '    memset(g_test_control, 0, sizeof(g_test_control));\n'
                '    memset(g_test_pages, 0, sizeof(g_test_pages));\n'
                '    *(uint32_t *)&g_test_pages[0][0x10] = 0xd503201fu;\n'
                '    *(uint32_t *)&g_test_pages[1][0x20] = 0xd503201fu;\n'
                '    *(uint32_t *)(uintptr_t)&fx_card_port_phase = 0u;\n'
                '    g_abort_on_map_count = -1; g_map_calls = 0; g_fail_remap = 0;\n'
                '    g_fail_unmap_at = -1; g_unmap_calls = 0; g_wait_calls = 0;\n'
                '}\n'
                'int main(void) {\n'
                '    /* 1. BOOT-04: abort raised concurrently while mapping aliases prevents ANY route write. */\n'
                '    reset_env(); g_abort_on_map_count = 3;\n'
                '    assert(fx_card_port_install() == FX_INTERRUPTED);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] == 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] == 0xd503201fu);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 0u);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_COMMITTED)));\n'
                '    /* 2. BOOT-05: post-write unmap failure reverts BOTH routes cleanly when remap succeeds. */\n'
                '    reset_env(); g_fail_unmap_at = 2;\n'
                '    assert(fx_card_port_install() == FX_CLOSE);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] == 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] == 0xd503201fu);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 0u);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_ROLLBACK_FAILED)));\n'
                '    /* 3. BOOT-05: if remap also fails during rollback, FX_BOOT_GATE_ROLLBACK_FAILED is recorded. */\n'
                '    reset_env(); g_fail_unmap_at = 2; g_fail_remap = 1;\n'
                '    assert(fx_card_port_install() == FX_CLOSE);\n'
                '    assert(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_ROLLBACK_FAILED);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_COMMITTING));\n'
                '    /* 4. Normal commit sets phase=1, COMMITTED bit, clears COMMITTING, duplicate returns FX_STATE. */\n'
                '    reset_env();\n'
                '    assert(fx_card_port_install() == FX_OK);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 1u);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] != 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] != 0xd503201fu);\n'
                '    uint32_t g = atomic_load((_Atomic uint32_t *)(g_test_control + 4u));\n'
                '    assert((g & FX_BOOT_GATE_COMMITTED) && !(g & FX_BOOT_GATE_COMMITTING));\n'
                '    assert(fx_card_port_install() == FX_STATE);\n'
                '    /* 5. BOOT-06: stalled clock (returns 0 forever) terminates via iteration cap. */\n'
                '    reset_env(); atomic_store((_Atomic uint32_t *)g_test_control, 1u);\n'
                '    fx_card_port_wait_boot();\n'
                '    assert(g_wait_calls == 2001);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder/'install_fixture.exe'
            compiled = subprocess.run(
                [compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion','-Wshadow',
                 '-I',str(folder),'-I','include','-I','src',str(harness),'-o',str(binary)],
                cwd=ROOT,capture_output=True,text=True,timeout=120,
            )
            self.assertEqual(compiled.returncode,0,compiled.stdout+compiled.stderr)
            ran = subprocess.run([str(binary)],cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertEqual(ran.returncode,0,ran.stdout+ran.stderr)


if __name__=='__main__':
    unittest.main()
