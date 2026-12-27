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
from card_payload import ADDRESS, CAPACITY, HEADER, HEADER_MAX, HEADER_PREFIX, crc32_file, pack, parse_header


class CardPayloadTests(unittest.TestCase):
    def test_format_and_bounds(self):
        image = bytes.fromhex('1f2003d5c0035fd6')
        prefix = struct.pack('<4sIIII',b'FNB3',24,8,4,0)
        crc = zlib.crc32(image,zlib.crc32(prefix)) & 0xffffffff
        packed = pack(image,4)
        self.assertEqual(packed,prefix+struct.pack('<I',crc)+image)
        self.assertEqual(crc32_file(packed),crc)
        parsed = parse_header(packed)
        self.assertEqual((parsed['magic'],parsed['header_bytes'],parsed['image_bytes'],parsed['entry_offset'],parsed['flags'],parsed['image']),
                         ('FNB3',24,8,4,0,image))
        # Forward-compatible extended FNB3 header with advisory upper flag.
        extra = b'META1234'
        ext = pack(image,4,flags=0x00010000,extra_header=extra)
        parsed_ext = parse_header(ext)
        self.assertEqual((parsed_ext['header_bytes'],parsed_ext['flags'],parsed_ext['extra_header'],parsed_ext['image']),
                         (32,0x00010000,extra,image))
        # Corrupting extra header bytes or flags breaks CRC.
        bad_extra = bytearray(ext); bad_extra[26] ^= 1
        with self.assertRaises(ValueError):
            parse_header(bytes(bad_extra))
        # Mandatory lower flags fail closed (bit 1 is unknown; bit 0 requires FPI1 header).
        mand = pack(image,4,flags=2,allow_mandatory_flags=True)
        with self.assertRaises(ValueError):
            parse_header(mand)
        with self.assertRaises(ValueError):
            pack(image,4,flags=2)
        with self.assertRaises(ValueError):
            pack(image,4,flags=1)
        with self.assertRaises(ValueError):
            pack(image,4,extra_header=b'12')
        with self.assertRaises(ValueError):
            pack(image,4,extra_header=bytes(HEADER_MAX - HEADER.size + 4))
        # Legacy FNB1 and pre-release draft FNB2 magics are rejected.
        for bad_magic in (b'FNB1', b'FNB2'):
            with self.assertRaises(ValueError):
                parse_header(bad_magic + packed[4:])
        for entry in (-4,2,8):
            with self.assertRaises(ValueError):
                pack(image,entry)
        for size in (3,CAPACITY+1):
            with self.assertRaises(ValueError):
                pack(bytes(size),0)
        # test-quality: allow-static-contract (C header macro values match host/card_payload.py constants)
        header = (ROOT/'include/fenestra_card_payload.h').read_text(encoding='ascii')
        self.assertIn(f'FX_CARD_PAYLOAD_ADDRESS {ADDRESS:#x}',header)
        self.assertIn(f'FX_CARD_PAYLOAD_CAPACITY {CAPACITY:#x}',header)
        self.assertIn(f'FX_CARD_PAYLOAD_HEADER_BYTES {HEADER.size}u',header)
        self.assertIn(f'FX_CARD_PAYLOAD_HEADER_MAX {HEADER_MAX}u',header)

    def test_native_reader_and_packer(self):
        compiler = shutil.which('clang') or shutil.which('gcc')
        if not compiler:
            self.fail('Clang or GCC is required for the card reader fixture')
        with tempfile.TemporaryDirectory(prefix='card-payload-') as tmp:
            folder = Path(tmp)
            binary = folder/'fixture.exe'
            compiled = subprocess.run([compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion',
                '-Wshadow','-D_CRT_SECURE_NO_WARNINGS','-I','include','src/card_payload.c','src/memory.c','tests/card_payload_fixture.c',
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
        with tempfile.TemporaryDirectory(prefix='port-install-') as tmp:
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
                '#define FX_ROUTE_ALIAS_PTR(base, idx) ((uintptr_t)((base) + (idx) * 4096u))\n'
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
                '#define FX_PORT_INSTALL_TEST_ATTACH 1\n'
                '#include "card_boot_native.h"\n'
                'typedef struct { uint32_t site, before, link, gate; } TestRoute;\n'
                'static int g_abort_on_map_count = -1;\n'
                'static int g_abort_on_unmap_at = -1;\n'
                'static int g_map_calls = 0;\n'
                'static int g_fail_remap = 0;\n'
                'static int g_fail_unmap_at = -1;\n'
                'static int g_unmap_calls = 0;\n'
                'static int g_wait_calls = 0;\n'
                'static int g_ensure_alias_calls = 0;\n'
                'static int g_alias_live_calls = 0;\n'
                'static int g_alias_live_ret = 0;\n'
                'static FxResult g_ensure_alias_rc = FX_OK;\n'
                'static FxResult g_attach_rc = FX_OK;\n'
                'FxResult fx_test_port_attach_hook(void) { return g_attach_rc; }\n'
                'static uintptr_t g_alias_target[4];\n'
                'static uintptr_t alias_slot(uintptr_t a) { return (a - 0x70060000u) >> 12; }\n'
                'uintptr_t fx_test_write_ptr(uintptr_t alias_base, uintptr_t off) {\n'
                '    uintptr_t s = alias_slot(alias_base);\n'
                '    if (s == 0u) return (uintptr_t)&fx_card_port_phase;\n'
                '    return g_alias_target[s] + off;\n'
                '}\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; ++g_ensure_alias_calls; return g_ensure_alias_rc; }\n'
                'int fx_card_boot_alias_live(uintptr_t a, uintptr_t b) { (void)a; (void)b; ++g_alias_live_calls; return g_alias_live_ret; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t addr, uintptr_t alias) {\n'
                '    ++g_map_calls;\n'
                '    if (g_fail_remap && g_map_calls > 2) return FX_IO;\n'
                '    if (g_abort_on_map_count == g_map_calls) {\n'
                '        atomic_fetch_or((_Atomic uint32_t *)(g_test_control + 4u), FX_BOOT_GATE_ABORT);\n'
                '    }\n'
                '    uintptr_t s = alias_slot(alias);\n'
                '    if (s < 4u) g_alias_target[s] = addr;\n'
                '    return FX_OK;\n'
                '}\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t alias) {\n'
                '    ++g_unmap_calls;\n'
                '    if (g_unmap_calls == g_abort_on_unmap_at) {\n'
                '        atomic_fetch_or((_Atomic uint32_t *)(g_test_control + 4u), FX_BOOT_GATE_ABORT | FX_BOOT_GATE_COMMIT_UNCERTAIN);\n'
                '    }\n'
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
                '    {0x40200100u, 0x40200010u, 0xd503201fu, 0u, 0u},\n'
                '    {0x40201200u, 0x40201020u, 0xd503201fu, 1u, 0u},\n'
                '};\n'
                'static void reset_env(void) {\n'
                '    memset(g_test_control, 0, sizeof(g_test_control));\n'
                '    memset(g_test_pages, 0, sizeof(g_test_pages));\n'
                '    *(uint32_t *)&g_test_pages[0][0x10] = 0xd503201fu;\n'
                '    *(uint32_t *)&g_test_pages[1][0x20] = 0xd503201fu;\n'
                '    *(uint32_t *)(uintptr_t)&fx_card_port_phase = 0u;\n'
                '    g_abort_on_map_count = -1; g_abort_on_unmap_at = -1; g_map_calls = 0; g_fail_remap = 0;\n'
                '    g_fail_unmap_at = -1; g_unmap_calls = 0; g_wait_calls = 0;\n'
                '    g_ensure_alias_rc = FX_OK; g_attach_rc = FX_OK;\n'
                '    g_ensure_alias_calls = 0; g_alias_live_calls = 0; g_alias_live_ret = 0;\n'
                '}\n'
                'int main(void) {\n'
                '    /* 1. BOOT-04: abort raised concurrently while mapping aliases prevents ANY route write. */\n'
                '    reset_env(); g_abort_on_map_count = 2;\n'
                '    assert(fx_card_port_install(0) == FX_INTERRUPTED);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] == 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] == 0xd503201fu);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 0u);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_COMMITTED)));\n'
                '    /* 1b. R4-01 / T01: abort raised mid-COMMITTING during alias unmap rolls back both routes with no late publication. */\n'
                '    reset_env(); g_abort_on_unmap_at = 2;\n'
                '    assert(fx_card_port_install(0) == FX_INTERRUPTED);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] == 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] == 0xd503201fu);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 0u);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_COMMITTED | FX_BOOT_GATE_ROLLBACK_FAILED)));\n'
                '    /* 2. BOOT-05 / T02: post-write unmap failure reverts BOTH routes cleanly when remap succeeds. */\n'
                '    reset_env(); g_fail_unmap_at = 2;\n'
                '    assert(fx_card_port_install(0) == FX_CLOSE);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] == 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] == 0xd503201fu);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 0u);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_ROLLBACK_FAILED)));\n'
                '    /* 3. BOOT-05 / T02: if remap also fails during rollback, FX_BOOT_GATE_ROLLBACK_FAILED is recorded. */\n'
                '    reset_env(); g_fail_unmap_at = 2; g_fail_remap = 1;\n'
                '    assert(fx_card_port_install(0) == FX_CLOSE);\n'
                '    assert(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_ROLLBACK_FAILED);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_COMMITTING));\n'
                '    /* 4. Normal commit sets phase=1, COMMITTED bit, clears COMMITTING, duplicate returns FX_STATE. */\n'
                '    reset_env();\n'
                '    assert(fx_card_port_install(0) == FX_OK);\n'
                '    assert(atomic_load(&fx_card_port_phase) == 1u);\n'
                '    assert(*(uint32_t *)&g_test_pages[0][0x10] != 0xd503201fu);\n'
                '    assert(*(uint32_t *)&g_test_pages[1][0x20] != 0xd503201fu);\n'
                '    uint32_t g = atomic_load((_Atomic uint32_t *)(g_test_control + 4u));\n'
                '    assert((g & FX_BOOT_GATE_COMMITTED) && !(g & FX_BOOT_GATE_COMMITTING));\n'
                '    assert(fx_card_port_install(0) == FX_STATE);\n'
                '    /* 5. BOOT-06 + P1-05: stalled clock terminates via iteration cap AND latches BARRIER_EXPIRED */\n'
                '    reset_env(); atomic_store((_Atomic uint32_t *)g_test_control, 1u);\n'
                '    fx_card_port_wait_boot();\n'
                '    assert(g_wait_calls == 2000);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED) != 0u);\n'
                '    fx_card_port_wait_boot();\n'
                '    assert(g_wait_calls == 2000);\n'
                '    /* 6. R4-02 / T03: fx_card_port_attach propagates errors and sets READY only on FX_OK. */\n'
                '    reset_env(); g_ensure_alias_rc = FX_IO;\n'
                '    assert(fx_card_port_attach() == FX_IO);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_ATTACHED | FX_BOOT_GATE_READY)));\n'
                '    reset_env(); atomic_store((_Atomic uint32_t *)(g_test_control + 4u), FX_BOOT_GATE_ABORT);\n'
                '    assert(fx_card_port_attach() == FX_INTERRUPTED);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_READY));\n'
                '    FxResult fail_rcs[3] = {FX_BUDGET, FX_TIMEOUT, FX_INTERRUPTED};\n'
                '    for (int i = 0; i < 3; ++i) {\n'
                '        reset_env(); g_attach_rc = fail_rcs[i];\n'
                '        assert(fx_card_port_attach() == fail_rcs[i]);\n'
                '        assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_READY));\n'
                '    }\n'
                '    reset_env(); g_attach_rc = FX_OK;\n'
                '    assert(fx_card_port_attach() == FX_OK);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & (FX_BOOT_GATE_ATTACHED | FX_BOOT_GATE_READY)) == (FX_BOOT_GATE_ATTACHED | FX_BOOT_GATE_READY));\n'
                '    assert(fx_card_port_attach() == FX_BUSY);\n'
                '    /* 7. fx_card_port_notify_shutdown uses read-only fx_card_boot_alias_live, never ensure_alias. */\n'
                '    reset_env(); atomic_store((_Atomic uint32_t *)g_test_control, 1u); g_alias_live_ret = 0;\n'
                '    fx_card_port_notify_shutdown();\n'
                '    assert(g_ensure_alias_calls == 0 && g_alias_live_calls == 1);\n'
                '    assert(!(atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_ABORT));\n'
                '    g_alias_live_ret = 1;\n'
                '    fx_card_port_notify_shutdown();\n'
                '    assert(g_ensure_alias_calls == 0 && g_alias_live_calls == 2);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_test_control + 4u)) & FX_BOOT_GATE_ABORT) != 0u);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder/'install_fixture.exe'
            compiled = subprocess.run(
                [compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion','-Wshadow','-D_CRT_SECURE_NO_WARNINGS',
                 '-I',str(folder),'-I','include','-I','src',str(harness),'-o',str(binary)],
                cwd=ROOT,capture_output=True,text=True,timeout=120,
            )
            self.assertEqual(compiled.returncode,0,compiled.stdout+compiled.stderr)
            ran = subprocess.run([str(binary)],cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertEqual(ran.returncode,0,ran.stdout+ran.stderr)

    def test_request_abort_committing_wait_and_uncertain(self):
        """T01 / R4-01: real src/card_boot_entry.c request_abort() wait bound, wait failure & COMMIT_UNCERTAIN."""
        compiler = shutil.which('clang') or shutil.which('gcc')
        if not compiler:
            self.fail('Clang or GCC is required for the boot entry fixture')
        with tempfile.TemporaryDirectory(prefix='boot-entry-') as tmp:
            folder = Path(tmp)
            (folder/'card_boot_profile.h').write_text(
                'extern uint8_t g_ctrl[4096];\n'
                'extern uint8_t g_alias[4096];\n'
                'extern uint8_t fx_boot_application_sha[32];\n'
                '#undef FX_BOOT_CONTROL_ADDRESS\n'
                '#undef FX_BOOT_ALIAS_ADDRESS\n'
                '#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_BOOT_DRIVE \'B\'\n'
                '#define FX_BOOT_TARGET "P_TEST"\n'
                '#define FX_BOOT_TASK_CREATE ((uintptr_t)0x1000u)\n'
                '#define FX_BOOT_TASK_RESUME ((uintptr_t)0x1004u)\n'
                '#define FX_BOOT_SHUTDOWN 1u\n'
                '#define FX_BOOT_CARD_MOUNT 2u\n'
                '#define FX_BOOT_CREATE_2ND 3u\n'
                '#define FX_BOOT_INIT_2ND 4u\n'
                '#define FX_BOOT_ALL_APP_READY 5u\n'
                '#define FX_BOOT_APP_READY_SYNC 6u\n'
                '#define FX_BOOT_APP_READY 7u\n'
                '#define FX_BOOT_POWER_ON 8u\n'
                '#define FX_BOOT_CARD_INSERT 9u\n'
                '#define FX_BOOT_CARD_MOUNT_ERR 10u\n',
                encoding='ascii',
            )
            harness = folder/'harness.c'
            harness.write_text(
                '#include <assert.h>\n'
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include <string.h>\n'
                '#include "card_boot_profile.h"\n'
                '#include "card_boot_native.h"\n'
                'uint8_t g_ctrl[4096] __attribute__((aligned(4096)));\n'
                'uint8_t g_alias[4096] __attribute__((aligned(4096)));\n'
                'uint8_t fx_boot_application_sha[32];\n'
                'static int g_waits = 0, g_commit_on_wait = -1, g_fail_wait_at = -1;\n'
                'static int g_ensure_alias_calls = 0, g_alias_live_calls = 0, g_alias_live_ret = 0;\n'
                'static FxCardMountState g_mount_state = FX_CARD_MOUNT_PENDING;\n'
                'uint64_t fx_card_boot_original(void *m, uint32_t s) { (void)m; (void)s; return 0u; }\n'
                'int fx_card_boot_control_ready(void) { return 1; }\n'
                'uintptr_t fx_card_boot_select_alias(void) { return (uintptr_t)g_ctrl; }\n'
                'uintptr_t fx_card_boot_active_alias(void) { return (uintptr_t)g_ctrl; }\n'
                'FxResult fx_card_boot_protect_rx(uintptr_t b, uint32_t rx, uint32_t rw) { (void)b; (void)rx; (void)rw; return FX_OK; }\n'
                'FxResult fx_card_pie_relocate(uint8_t *im, uint32_t fd, uint64_t rb, const void *r, uint32_t c) { (void)im; (void)fd; (void)rb; (void)r; (void)c; return FX_OK; }\n'
                'FxResult fx_card_boot_ensure_ddr(uintptr_t a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; return FX_OK; }\n'
                'FxResult fx_card_boot_ensure_ddr_data(uintptr_t a, uint32_t b, uint32_t e, const void *d, uint32_t n) { (void)a; (void)b; (void)e; (void)d; (void)n; return FX_OK; }\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; ++g_ensure_alias_calls; return FX_OK; }\n'
                'int fx_card_boot_alias_live(uintptr_t a, uintptr_t b) { (void)a; (void)b; ++g_alias_live_calls; return g_alias_live_ret; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_map_alias_raw(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t a) { (void)a; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias_raw(uintptr_t a) { (void)a; return FX_OK; }\n'
                'void fx_card_boot_invalidate_tlb(void) {}\n'
                'void fx_card_boot_clean(uintptr_t a, uint32_t b) { (void)a; (void)b; }\n'
                'void fx_card_boot_sync_instructions(void) {}\n'
                'FxCardMountState fx_card_boot_mount_state(void *c) { (void)c; return g_mount_state; }\n'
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
                'FxResult fx_card_boot_wait_ms(void *c, uint32_t ms) {\n'
                '    (void)c; (void)ms; ++g_waits;\n'
                '    if (g_waits == g_commit_on_wait) atomic_store((_Atomic uint32_t *)(g_ctrl + 4u), FX_BOOT_GATE_COMMITTED);\n'
                '    if (g_waits == g_fail_wait_at) return FX_IO;\n'
                '    return FX_OK;\n'
                '}\n'
                '#include "card_boot_entry.c"\n'
                'static void reset(uint32_t gate) {\n'
                '    memset(g_ctrl, 0, sizeof(g_ctrl));\n'
                '    atomic_store((_Atomic uint32_t *)(g_ctrl + 4u), gate);\n'
                '    g_waits = 0; g_commit_on_wait = -1; g_fail_wait_at = -1;\n'
                '}\n'
                'static uint32_t gate_val(void) { return atomic_load((_Atomic uint32_t *)(g_ctrl + 4u)); }\n'
                'int main(void) {\n'
                '    const uintptr_t al = (uintptr_t)g_ctrl;\n'
                '    /* 1. Idle gate -> ABORT immediately without waiting or COMMIT_UNCERTAIN */\n'
                '    reset(0u); request_abort(al, 0);\n'
                '    assert(g_waits == 0 && gate_val() == FX_BOOT_GATE_ABORT);\n'
                '    /* 2. COMMITTING resolves to COMMITTED on wait 3 */\n'
                '    reset(FX_BOOT_GATE_COMMITTING); g_commit_on_wait = 3; request_abort(al, 0);\n'
                '    assert(g_waits == 3 && gate_val() == FX_BOOT_GATE_COMMITTED);\n'
                '    reset(FX_BOOT_GATE_COMMITTING); g_commit_on_wait = 2; request_abort(al, 1);\n'
                '    assert(g_waits == 2 && gate_val() == (FX_BOOT_GATE_COMMITTED | FX_BOOT_GATE_ABORT));\n'
                '    /* 3. COMMITTING exhausts COMMIT_WAIT_MAX_ITERS (400) -> ABORT | COMMIT_UNCERTAIN */\n'
                '    reset(FX_BOOT_GATE_COMMITTING); request_abort(al, 0);\n'
                '    assert(g_waits == 400 && gate_val() == (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_COMMIT_UNCERTAIN));\n'
                '    /* 4. wait_ms failure mid-COMMITTING -> ABORT | COMMIT_UNCERTAIN immediately */\n'
                '    reset(FX_BOOT_GATE_COMMITTING); g_fail_wait_at = 1; request_abort(al, 0);\n'
                '    assert(g_waits == 1 && gate_val() == (FX_BOOT_GATE_COMMITTING | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_COMMIT_UNCERTAIN));\n'
                '    /* 5. wait_ms fails just as COMMITTED lands -> no spurious ABORT/COMMIT_UNCERTAIN on timeout path */\n'
                '    reset(FX_BOOT_GATE_COMMITTING); g_commit_on_wait = 1; g_fail_wait_at = 1; request_abort(al, 0);\n'
                '    assert(g_waits == 1 && gate_val() == FX_BOOT_GATE_COMMITTED);\n'
                '    /* 6. COMPAT-01: two-tier control_transition() skips PENDING and advertises loader_abi=3/flags on READY */\n'
                '    reset(0u); g_mount_state = FX_CARD_MOUNT_PENDING;\n'
                '    assert(control_transition(CTRL_OP_START) == 0u);\n'
                '    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 0u)) == 0u);\n'
                '    g_mount_state = FX_CARD_MOUNT_READY;\n'
                '    uintptr_t started_al = control_transition(CTRL_OP_START);\n'
                '    assert(started_al == al);\n'
                '    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 28u)) == FX_BOOT_LOADER_ABI);\n'
                '    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 32u)) == LOADER_FLAGS);\n'
                '    assert(atomic_load((_Atomic uint64_t *)(g_ctrl + 40u)) == (uint64_t)(uintptr_t)g_ctrl);\n'
                '    /* 7. Shutdown never allocates/remaps aliases; uses read-only alias_live probe */\n'
                '    reset(0u); g_ensure_alias_calls = 0; g_alias_live_calls = 0; g_alias_live_ret = 0;\n'
                '    uint8_t msg[64] = {0}; uint32_t ev = FX_BOOT_SHUTDOWN; memcpy(msg + 32u, &ev, 4u);\n'
                '    (void)fx_card_boot_dispatch(msg, 0u);\n'
                '    assert(g_alias_live_calls == 0 && g_ensure_alias_calls == 0);\n'
                '    atomic_store((_Atomic uint32_t *)(g_ctrl + 0u), STARTED);\n'
                '    (void)fx_card_boot_dispatch(msg, 0u);\n'
                '    assert(g_alias_live_calls == 1 && g_ensure_alias_calls == 0 && gate_val() == 0u);\n'
                '    g_alias_live_calls = 0; g_alias_live_ret = 1;\n'
                '    (void)fx_card_boot_dispatch(msg, 0u);\n'
                '    assert(g_alias_live_calls == 1 && g_ensure_alias_calls == 0);\n'
                '    assert(gate_val() == FX_BOOT_GATE_ABORT);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder/'entry_fixture.exe'
            compiled = subprocess.run(
                [compiler,'-std=c11','-Wall','-Wextra','-Werror','-Wconversion','-Wshadow','-D_CRT_SECURE_NO_WARNINGS',
                 '-Wno-unused-function','-I',str(folder),'-I','include','-I','src',
                 str(harness),'src/memory.c','-o',str(binary)],
                cwd=ROOT,capture_output=True,text=True,timeout=120,
            )
            self.assertEqual(compiled.returncode,0,compiled.stdout+compiled.stderr)
            ran = subprocess.run([str(binary)],cwd=ROOT,capture_output=True,text=True,timeout=10)
            self.assertEqual(ran.returncode,0,ran.stdout+ran.stderr)


if __name__=='__main__':
    unittest.main()
