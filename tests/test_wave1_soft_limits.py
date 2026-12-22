import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import build_card_fenestra
import build_card_loader
import card_payload
import inspect_nor_resource
import platform_profiles
import ptp_observe


def _host_cc(test_case):
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        test_case.skipTest('Clang or GCC is required for host C proofs')
    return cc


def _compile_and_run_c(test_case, sources, code, extra_flags=(), include_dirs=(), timeout=120, args=()):
    cc = _host_cc(test_case)
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='w1-c-', dir=build) as tmp:
        folder = Path(tmp)
        harness = folder / 'harness.c'
        harness.write_text('#define _CRT_SECURE_NO_WARNINGS\n' + code, encoding='ascii')
        binary = folder / 'harness.exe'
        cmd = [
            cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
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


def _elf64_symbols(elf_path: Path) -> dict[str, tuple[int, str]]:
    """Pure-Python ELF64 .symtab reader (avoids requiring llvm-nm on Ubuntu CI)."""
    raw = elf_path.read_bytes()
    if raw[:4] != b'\x7fELF' or raw[4] != 2 or raw[5] != 1:
        raise ValueError('expected little-endian ELF64')
    e_shoff = struct.unpack_from('<Q', raw, 40)[0]
    e_shentsize, e_shnum = struct.unpack_from('<HH', raw, 58)
    sections = []
    for i in range(e_shnum):
        sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize = (
            struct.unpack_from('<IIQQQQIIQQ', raw, e_shoff + i * e_shentsize)
        )
        sections.append((sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    out: dict[str, tuple[int, str]] = {}
    for sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        if sh_type != 2:  # SHT_SYMTAB
            continue
        _, str_off, str_sz, _, _ = sections[sh_link]
        strtab = raw[str_off:str_off + str_sz]
        step = sh_entsize or 24
        for off in range(sh_offset, sh_offset + sh_size, step):
            st_name, st_info, _st_other, st_shndx, st_value, _st_size = struct.unpack_from('<IBBHQQ', raw, off)
            if not st_name or st_shndx == 0:
                continue
            end = strtab.find(b'\0', st_name)
            name = strtab[st_name:end].decode('ascii', errors='ignore')
            if name:
                out[name] = (st_value, 'T' if (st_info & 0xf) == 2 else 'D')
    return out


class Wave1SoftLimitsTests(unittest.TestCase):
    def test_sl04_pie_ddr_veneer_and_iat_unicorn_execution(self):
        """SL-04: real C fx_card_pie_parse/relocate + AArch64 PIE Core/Port (>38 GiB DDR) via 24B veneer + IAT in Unicorn."""
        clang = shutil.which('clang')
        lld = shutil.which('ld.lld')
        if not (clang and lld):
            self.skipTest('clang and ld.lld are required for AArch64 PIE execution proof')
        try:
            import unicorn
            from unicorn import arm64_const as uc_arm64
        except ImportError as exc:
            self.skipTest(f'unicorn is required for AArch64 PIE execution proof: {exc}')

        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='w1-pie-uc-', dir=build) as tmp:
            folder = Path(tmp)
            core_c = folder / 'core.c'
            core_c.write_text(
                '#include <stdint.h>\n'
                'static uint64_t g_counter = 1u;\n'
                'uint64_t *volatile g_ptr_reloc = &g_counter;\n'
                'uint64_t core_add_inc(uint64_t a, uint64_t b) {\n'
                '    uint64_t *p = g_ptr_reloc;\n'
                '    uint64_t v = *p;\n'
                '    *p = v + 1u;\n'
                '    return a + b + v;\n'
                '}\n'
                'uint64_t core_entry(void) { return *g_ptr_reloc; }\n',
                encoding='ascii',
            )
            port_s = folder / 'port.S'
            port_s.write_text(
                '.section .text.port_gate, "ax", %progbits\n'
                '.global port_gate_0\n'
                'port_gate_0:\n'
                '    ldp x16, x17, [sp], #16\n'
                '    stp x29, x30, [sp, #-32]!\n'
                '    stp x16, x17, [sp, #16]\n'
                '    bl core_add_inc\n'
                '    ldp x16, x17, [sp, #16]\n'
                '    ldp x29, x30, [sp], #32\n'
                '    ret\n'
                '.section .text.core_iat, "ax", %progbits\n'
                '.global core_add_inc\n'
                'core_add_inc:\n'
                '    adrp x16, port_iat\n'
                '    ldr x16, [x16, :lo12:port_iat]\n'
                '    br x16\n'
                '.section .data.port_iat, "aw", %progbits\n'
                '.balign 8\n'
                '.global port_iat\n'
                'port_iat:\n'
                '    .quad 0\n',
                encoding='ascii',
            )
            ld_script = folder / 'pie.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data.rel.ro : { *(.data.rel.ro*) }\n'
                '  .got : { *(.got*) }\n'
                '  . = ALIGN(4096);\n'
                '  __fx_pie_rx_end = .;\n'
                '  .data : { *(.data*) }\n'
                '  __fx_pie_rw_file_end = .;\n'
                '  .bss : { *(.bss*) *(COMMON) }\n'
                '  . = ALIGN(4096);\n'
                '  __fx_pie_mem_end = .;\n'
                '}\n',
                encoding='ascii',
            )

            def build_pie(src_path, out_elf, entry_sym):
                obj = folder / (src_path.stem + '.o')
                c_flags = [
                    clang, '--target=aarch64-none-elf', '-mgeneral-regs-only',
                    '-fpie', '-ffreestanding', '-fno-builtin', '-O2',
                    '-c', str(src_path), '-o', str(obj),
                ]
                r = subprocess.run(c_flags, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                l_flags = [
                    lld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'norelro',
                    '--no-undefined', '-T', str(ld_script), '-e', entry_sym,
                    str(obj), '-o', str(out_elf),
                ]
                r = subprocess.run(l_flags, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                syms = _elf64_symbols(out_elf)
                return build_card_fenestra.extract_pie_image(out_elf, syms), syms

            core_elf = folder / 'core.elf'
            port_elf = folder / 'port.elf'
            core_pie, core_syms = build_pie(core_c, core_elf, 'core_entry')
            port_pie, port_syms = build_pie(port_s, port_elf, 'port_gate_0')
            self.assertGreater(len(core_pie['relocs']), 0, 'Core PIE must emit real R_AARCH64_RELATIVE reloc')

            # Pack Core with FNB3+FPI1 and relocate it via REAL C fx_card_payload_parse + fx_card_pie_parse + fx_card_pie_relocate!
            packed_core = card_payload.pack_pie(
                core_pie['image'],
                core_pie['rx_bytes'],
                core_pie['rw_file_bytes'],
                core_pie['rw_mem_bytes'],
                core_pie['relocs'],
                core_syms['core_entry'][0],
            )
            self.assertEqual(packed_core[:4], b'FNB3')
            self.assertEqual(packed_core[24:28], b'FPI1')

            core_base = 0xA12340000
            port_base = 0xA25670000
            veneer_va = 0x401A0000
            stack_top = 0x401FF000
            ret_sentinel = 0x401FE000

            packed_path = folder / 'core.fnb3'
            reloc_out_path = folder / 'core_relocated.bin'
            packed_path.write_bytes(packed_core)

            c_reloc_harness = r'''
#include "fenestra_card_payload.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    assert(argc == 3);
    FILE *in = fopen(argv[1], "rb");
    assert(in);
    assert(fseek(in, 0, SEEK_END) == 0);
    long sz = ftell(in);
    assert(sz > 48 && sz < 1024 * 1024);
    rewind(in);
    uint8_t *file = (uint8_t *)malloc((size_t)sz);
    assert(file && fread(file, 1u, (size_t)sz, in) == (size_t)sz);
    fclose(in);

    FxCardPayloadHeader hdr;
    FxCardPieHeader pie;
    assert(fx_card_payload_parse(file, (uint32_t)sz, FX_CARD_PIE_MAX_BYTES, &hdr) == FX_OK);
    assert((hdr.flags & FX_CARD_PAYLOAD_FLAG_PIE) != 0u);
    assert(fx_card_pie_parse(file, (uint32_t)sz, &hdr, &pie) == FX_OK);
    assert(pie.reloc_count > 0u);

    uint32_t total_mem = (pie.rx_bytes + pie.rw_mem_bytes + 4095u) & ~4095u;
    uint32_t file_data = pie.rx_bytes + pie.rw_file_bytes;
    uint8_t *mem = (uint8_t *)calloc(1u, total_mem);
    assert(mem);
    const uint8_t *payload = file + hdr.header_bytes;
    memcpy(mem, payload, file_data);
    assert(fx_card_pie_relocate(mem, file_data, UINT64_C(0xa12340000),
                                payload + pie.reloc_offset, pie.reloc_count) == FX_OK);

    /* Negative: duplicate relocation offset fails closed with FX_INTEGRITY. */
    uint32_t dup_rel[2] = { 0u, 0u };
    uint8_t scratch[32] = {0};
    assert(fx_card_pie_relocate(scratch, sizeof(scratch), UINT64_C(0xa12340000), dup_rel, 2u) == FX_INTEGRITY);
    /* Negative: unsorted relocation offsets fail closed with FX_INTEGRITY. */
    uint32_t unsort_rel[2] = { 16u, 8u };
    assert(fx_card_pie_relocate(scratch, sizeof(scratch), UINT64_C(0xa12340000), unsort_rel, 2u) == FX_INTEGRITY);

    FILE *out = fopen(argv[2], "wb");
    assert(out && fwrite(mem, 1u, total_mem, out) == total_mem);
    fclose(out);
    free(mem);
    free(file);
    return 0;
}
'''
            _compile_and_run_c(
                self,
                ['src/card_payload.c', 'src/memory.c'],
                c_reloc_harness,
                args=(str(packed_path), str(reloc_out_path)),
            )
            core_mem = reloc_out_path.read_bytes()

            total_port = (port_pie['rx_bytes'] + port_pie['rw_mem_bytes'] + 4095) & ~4095
            port_mem = bytearray(total_port)
            port_mem[:len(port_pie['image'])] = port_pie['image']
            for off in port_pie['relocs']:
                val = struct.unpack_from('<Q', port_mem, off)[0]
                struct.pack_into('<Q', port_mem, off, val + port_base)

            # Resolve Port IAT slot -> C-relocated Core export address.
            core_add_va = core_base + core_syms['core_add_inc'][0]
            port_iat_off = port_syms['port_iat'][0]
            struct.pack_into('<Q', port_mem, port_iat_off, core_add_va)

            # Emit exact 24-byte veneer island from src/card_port_install.c at 0x401a0000.
            port_gate_va = port_base + port_syms['port_gate_0'][0]
            veneer = struct.pack('<IIIIQ', 0xA9BF47F0, 0x58000070, 0xD61F0200, 0xD503201F, port_gate_va)

            mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
            mu.mem_map(0x401A0000, 0x60000)
            mu.mem_map(core_base, len(core_mem))
            mu.mem_map(port_base, len(port_mem))
            mu.mem_write(veneer_va, veneer)
            mu.mem_write(core_base, core_mem)
            mu.mem_write(port_base, bytes(port_mem))
            # Enforce W^X in Unicorn: Core & Port RX are RO+X; RW is RW+NX.
            mu.mem_protect(core_base, core_pie['rx_bytes'], unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
            mu.mem_protect(core_base + core_pie['rx_bytes'], len(core_mem) - core_pie['rx_bytes'],
                           unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
            mu.mem_protect(port_base, port_pie['rx_bytes'], unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
            mu.mem_protect(port_base + port_pie['rx_bytes'], len(port_mem) - port_pie['rx_bytes'],
                           unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)

            for call_idx, expected in ((1, 124), (2, 125)):
                mu.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_top)
                mu.reg_write(uc_arm64.UC_ARM64_REG_LR, ret_sentinel)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X0, 100)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X1, 23)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X16, 0x1122334455667788)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X17, 0x99AABBCCDDEEFF00)
                mu.emu_start(veneer_va, ret_sentinel, count=100)
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X0), expected, f'call {call_idx}')
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X16), 0x1122334455667788)
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X17), 0x99AABBCCDDEEFF00)
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_SP), stack_top)

    def test_sl33_core_port_semantic_abi_decoupling(self):
        """SL-33: Core rebuild changes addresses/exports without breaking an existing Port; header/ABI tampering fails closed."""
        code = r'''
#include "fenestra_core_port.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

extern const uint32_t fx_core_abi_descriptor[];

static void build_port(uint8_t *buf, uint32_t *out_bytes, const uint8_t app[32],
                       const uint8_t core_abi[32], const uint64_t *hashes, uint32_t import_count,
                       const uint32_t *relocs, uint32_t reloc_cnt) {
    uint32_t rx_bytes = 4096u;
    uint32_t rw_file = 64u;
    uint32_t rw_mem = 64u;
    uint32_t reloc_off = rx_bytes + rw_file;
    uint32_t total = reloc_off + reloc_cnt * 4u;
    memset(buf, 0, total);

    FxCorePort p;
    memset(&p, 0, sizeof(p));
    p.magic = FX_CORE_PORT_MAGIC;
    p.abi = FX_CORE_PORT_ABI;
    p.header_bytes = (uint32_t)sizeof(p);
    memcpy(p.application, app, 32u);
    memcpy(p.core_abi, core_abi, 32u);
    p.rx_bytes = rx_bytes;
    p.rw_file_bytes = rw_file;
    p.rw_mem_bytes = rw_mem;
    p.reloc_offset = reloc_off;
    p.reloc_count = reloc_cnt;
    p.core_import_count = import_count;
    p.core_import_hashes_offset = 512u;
    p.core_iat_offset = rx_bytes;
    p.install = 256u;
    p.attach = 260u;
    p.dispatch = 264u;
    for (uint32_t i = 0u; i < FX_CORE_PORT_IMPORT_COUNT; ++i)
        p.imports[i] = 1024u + (uint64_t)i * 192u;
    memcpy(buf, &p, sizeof(p));
    if (import_count)
        memcpy(buf + p.core_import_hashes_offset, hashes, (size_t)import_count * 8u);
    if (reloc_cnt)
        memcpy(buf + reloc_off, relocs, (size_t)reloc_cnt * 4u);
    uint32_t crc = fx_core_port_crc32(buf, total);
    memcpy(buf + 12u, &crc, 4u);
    *out_bytes = total;
}

int main(void) {
    uint8_t app[32], abi_a[32], abi_b[32];
    memset(app, 0x5a, sizeof(app));
    fx_core_port_abi_digest(abi_a);
    fx_core_port_abi_digest(abi_b);
    assert(memcmp(abi_a, abi_b, 32u) == 0);
    for (uint32_t i = 0u; i < 32u; ++i) printf("%02x", abi_a[i]);
    printf("\n");

    const uint64_t hashes[2] = { UINT64_C(0x1000000000000011), UINT64_C(0x9000000000000099) };
    uint32_t full_relocs[18];
    for (uint32_t i = 0u; i < 17u; ++i)
        full_relocs[i] = (uint32_t)offsetof(FxCorePort, install) + i * 8u;
    full_relocs[17] = 256u;

    static uint8_t port_buf[8192];
    uint32_t port_len = 0u;
    build_port(port_buf, &port_len, app, abi_a, hashes, 2u, full_relocs, 18u);
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_OK);

    /* Core v1.0.0 exports */
    int sym_a1 = 1, sym_b1 = 2;
    const FxCoreExport core_v1[2] = {
        { hashes[0], &sym_a1 },
        { hashes[1], &sym_b1 },
    };
    const void *iat[2] = {0, 0};
    assert(fx_core_port_resolve_iat(core_v1, 2u, hashes, 2u, iat) == FX_OK);
    assert(iat[0] == &sym_a1 && iat[1] == &sym_b1);

    /* Core v1.0.1 bugfix rebuild: shifted addresses AND extra export -> ZERO Port rebuild! */
    int sym_a2 = 10, sym_mid = 20, sym_b2 = 30;
    const FxCoreExport core_v2[3] = {
        { hashes[0], &sym_a2 },
        { UINT64_C(0x5000000000000055), &sym_mid },
        { hashes[1], &sym_b2 },
    };
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_OK);
    assert(fx_core_port_resolve_iat(core_v2, 3u, hashes, 2u, iat) == FX_OK);
    assert(iat[0] == &sym_a2 && iat[1] == &sym_b2);

    /* Negative 1: semantic ABI digest mismatch fails closed with FX_INTEGRITY. */
    abi_b[0] ^= 1u;
    assert(fx_core_port_validate(port_buf, port_len, app, abi_b) == FX_INTEGRITY);

    /* Negative 2: missing required export fails closed with FX_CAPABILITY. */
    const FxCoreExport core_missing[1] = { { hashes[0], &sym_a2 } };
    assert(fx_core_port_resolve_iat(core_missing, 1u, hashes, 2u, iat) == FX_CAPABILITY);

    /* Negative 3: unsorted or duplicate export table fails closed with FX_INTEGRITY. */
    const FxCoreExport core_unsorted[2] = { { hashes[1], &sym_b2 }, { hashes[0], &sym_a2 } };
    assert(fx_core_port_resolve_iat(core_unsorted, 2u, hashes, 2u, iat) == FX_INTEGRITY);
    const FxCoreExport core_dup[2] = { { hashes[0], &sym_a2 }, { hashes[0], &sym_a2 } };
    assert(fx_core_port_resolve_iat(core_dup, 2u, hashes, 2u, iat) == FX_INTEGRITY);

    /* Negative 4: omitting ANY of the 17 header pointer relocations fails closed with FX_INTEGRITY. */
    build_port(port_buf, &port_len, app, abi_a, hashes, 2u, full_relocs, 16u);
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_INTEGRITY);

    /* Negative 5: relocation targeting immutable header metadata [0..111] fails closed with FX_INTEGRITY. */
    uint32_t bad_hdr_rel[18];
    bad_hdr_rel[0] = 0u;
    memcpy(bad_hdr_rel + 1, full_relocs, 17u * sizeof(uint32_t));
    build_port(port_buf, &port_len, app, abi_a, hashes, 2u, bad_hdr_rel, 18u);
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_INTEGRITY);

    /* Negative 6: duplicate relocation offset fails closed with FX_INTEGRITY. */
    uint32_t dup_hdr_rel[18];
    memcpy(dup_hdr_rel, full_relocs, 17u * sizeof(uint32_t));
    dup_hdr_rel[17] = full_relocs[16];
    build_port(port_buf, &port_len, app, abi_a, hashes, 2u, dup_hdr_rel, 18u);
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_INTEGRITY);

    /* Negative 7: IAT inside RX region (< rx_bytes) fails closed with FX_BOUNDS. */
    build_port(port_buf, &port_len, app, abi_a, hashes, 2u, full_relocs, 18u);
    FxCorePort bad;
    memcpy(&bad, port_buf, sizeof(bad));
    bad.core_iat_offset = 2048u;
    memcpy(port_buf, &bad, sizeof(bad));
    uint32_t crc = fx_core_port_crc32(port_buf, port_len);
    memcpy(port_buf + 12u, &crc, 4u);
    assert(fx_core_port_validate(port_buf, port_len, app, abi_a) == FX_BOUNDS);
    return 0;
}
'''
        out = _compile_and_run_c(
            self,
            ['src/core_port.c', 'src/card_payload.c', 'src/sha256.c', 'src/memory.c'],
            code,
        )
        c_digest_hex = out.strip().splitlines()[0]
        self.assertEqual(len(c_digest_hex), 64)
        # Verify Python's little-endian truncated SHA-256("FXSYM:" + name)[0..8) helper.
        import hashlib
        expected_h1 = struct.unpack('<Q', hashlib.sha256(b'FXSYM:fx_sha256').digest()[:8])[0]
        self.assertEqual(build_card_fenestra.symbol_hash64('fx_sha256'), expected_h1)
        self.assertNotEqual(build_card_fenestra.symbol_hash64('fx_sha256'),
                            build_card_fenestra.symbol_hash64('fx_module_inspect'))

    def test_sl01_native_text_bank_unlimited_languages_and_budget(self):
        """SL-01: FxNativeTextBank accepts 36 (Z8) and 64 languages while enforcing 8 MiB budget overflow-safely."""
        code = r'''
#include "fenestra_native_font.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static void *test_alloc(void *ctx, uint32_t bytes) { (void)ctx; return malloc(bytes); }
static void test_free(void *ctx, void *p) { (void)ctx; free(p); }

static void verify_lang_count(uint32_t langs) {
    FxIndexMemory mem = {0, test_alloc, test_free};
    uint32_t stock = 128u;
    uint8_t *fonts = (uint8_t *)malloc(stock);
    uintptr_t *attrs = (uintptr_t *)malloc(langs * sizeof(uintptr_t));
    uint8_t **rows = (uint8_t **)malloc(langs * sizeof(uint8_t *));
    assert(fonts && attrs && rows);
    for (uint32_t i = 0u; i < stock; ++i) fonts[i] = (uint8_t)(i & 0x3fu);
    for (uint32_t l = 0u; l < langs; ++l) {
        rows[l] = (uint8_t *)malloc(stock);
        assert(rows[l]);
        memset(rows[l], (int)(0x10u + (l & 0x7fu)), stock);
        attrs[l] = (uintptr_t)rows[l];
    }
    FxNativeTextBank *bank = 0;
    assert(fx_native_text_bank_create(mem, fonts, attrs, stock, langs, stock + 10u, 7u, 9u, &bank) == FX_OK);
    assert(bank && bank->languages == langs && bank->capacity >= stock + 10u);
    for (uint32_t l = 0u; l < langs; ++l) {
        const uint8_t *row = (const uint8_t *)bank->attributes[l];
        assert(row[0] == (uint8_t)(0x10u + (l & 0x7fu)));
        assert(row[stock - 1u] == (uint8_t)(0x10u + (l & 0x7fu)));
        assert(row[stock] == 9u);
    }
    FxNativeTextBank *grown = 0;
    assert(fx_native_text_bank_grow(mem, bank, stock + 100u, &grown) == FX_OK);
    assert(grown && grown != bank && grown->languages == langs && grown->capacity >= stock + 100u);
    assert(grown->retained_bytes == bank->bytes + grown->bytes);
    for (uint32_t l = 0u; l < langs; ++l) {
        const uint8_t *row = (const uint8_t *)grown->attributes[l];
        assert(row[0] == (uint8_t)(0x10u + (l & 0x7fu)));
        assert(row[stock + 50u] == 9u);
    }
    free(grown);
    free(bank);
    for (uint32_t l = 0u; l < langs; ++l) free(rows[l]);
    free(rows); free(attrs); free(fonts);
}

int main(void) {
    verify_lang_count(36u); /* Nikon Z8 count: previously rejected by languages > 32u */
    verify_lang_count(64u);

    /* Negative: 0 languages -> FX_ARGUMENT; huge language count checked BEFORE dereferencing attributes -> FX_BUDGET. */
    FxIndexMemory mem = {0, test_alloc, test_free};
    uint8_t fonts[16] = {0};
    uintptr_t tiny_row[1] = { (uintptr_t)fonts };
    FxNativeTextBank *bank = 0;
    assert(fx_native_text_bank_create(mem, fonts, tiny_row, 16u, 0u, 16u, 1u, 1u, &bank) == FX_ARGUMENT);
    assert(fx_native_text_bank_create(mem, fonts, tiny_row, 16u, 1000000u, 8000u, 1u, 1u, &bank) == FX_BUDGET);
    assert(bank == 0);
    return 0;
}
'''
        _compile_and_run_c(self, ['src/native_font.c', 'src/text_regions.c', 'src/memory.c'], code)

    def test_sl02_ddr_range_2gib_and_bounds(self):
        """SL-02: real fx_native_ram_contains() defaults to verified 1 GiB DDR and honors 2+ GiB overrides."""
        prof_src = (ROOT / 'host' / 'platform_profiles.py').read_text(encoding='utf-8')
        self.assertIn("ddr_min,ddr_max=p.get('ddr_range',(0xa00000000,0xa40000000))", prof_src)
        self.assertIn('#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})', prof_src)
        self.assertIn('#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})', prof_src)
        ptp_src = Path(ptp_observe.__file__).read_text(encoding='utf-8')
        self.assertIn("get('ddr_range', (0xa00000000, 0xa40000000))", ptp_src)
        self.assertIn('ddr_range', Path(inspect_nor_resource.__file__).read_text(encoding='utf-8'))

        # Compile and execute the REAL fx_native_ram_contains() from src/core_port_profiles.h!
        code_1g = r'''
#include <assert.h>
#include <stdint.h>
#include "core_port_profiles.h"

int main(void) {
    /* Verified EXPEED 7 default 1 GiB range [0xa00000000, 0xa40000000) */
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa3fff0000), 4096u, 8u) == 1);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa3ffff000), 8192u, 8u) == 0);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa40000000), 4096u, 8u) == 0);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa50000000), 4096u, 8u) == 0);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0x9fffff000), 4096u, 8u) == 0);
    /* Alignment rejection */
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa10000004), 4096u, 8u) == 0);
    return 0;
}
'''
        _compile_and_run_c(self, [], code_1g)
        code_2g = r'''
#include <assert.h>
#include <stdint.h>
#define FX_PORT_DDR_MIN UINT64_C(0xa00000000)
#define FX_PORT_DDR_MAX UINT64_C(0xa80000000)
#include "core_port_profiles.h"

int main(void) {
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa50000000), 4096u, 8u) == 1);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa7ffff000), 4096u, 8u) == 1);
    assert(fx_native_ram_contains((const void *)(uintptr_t)UINT64_C(0xa80000000), 4096u, 8u) == 0);
    return 0;
}
'''
        _compile_and_run_c(self, [], code_2g)

    def test_sl03_safe_format_255_lfn_latin1_utf8_and_deep_tree(self):
        """SL-03: Safe Format deletes 200-char LFN, Latin-1 exFAT, 20-level deep tree; fails closed on >0xFF CJK/emoji; preserves FENESTRA."""
        code = r'''
#include "fenestra_safe_format.h"
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char path[FX_SAFE_FORMAT_PATH_MAX];
    uint16_t lfn[256];
    uint32_t lfn_len;
    char sfn[13];
    uint32_t attr;
    int alive;
} Node;

static Node g_nodes[64];
static uint32_t g_node_count = 0u;
static uint32_t g_unlinked = 0u, g_rmdirs = 0u;

typedef struct {
    char dir[FX_SAFE_FORMAT_PATH_MAX];
    uint32_t next_idx;
    int open;
} Iter;
static Iter g_iters[48];

static void copy_str(char *dst, size_t cap, const char *src) {
    size_t n = strlen(src);
    assert(n < cap);
    memcpy(dst, src, n + 1u);
}

static void add_node(const char *path, const char *sfn, const uint16_t *lfn, uint32_t lfn_len, uint32_t attr) {
    assert(g_node_count < 64u);
    Node *nd = &g_nodes[g_node_count++];
    memset(nd, 0, sizeof(*nd));
    copy_str(nd->path, sizeof(nd->path), path);
    if (sfn) copy_str(nd->sfn, sizeof(nd->sfn), sfn);
    if (lfn && lfn_len) {
        memcpy(nd->lfn, lfn, lfn_len * sizeof(uint16_t));
        nd->lfn_len = lfn_len;
    }
    nd->attr = attr;
    nd->alive = 1;
}

static int is_direct_child(const char *dir, const char *cand) {
    size_t dlen = strlen(dir);
    if (strncmp(cand, dir, dlen) != 0) return 0;
    if (cand[dlen] != '\\') return 0;
    const char *rest = cand + dlen + 1u;
    return rest[0] != '\0' && strchr(rest, '\\') == 0;
}

static void fill_raw(const Node *nd, uint8_t raw[0x220]) {
    memset(raw, 0, 0x220u);
    if (nd->sfn[0]) memcpy(raw, nd->sfn, strlen(nd->sfn));
    if (nd->lfn_len) {
        for (uint32_t i = 0u; i < nd->lfn_len; ++i) {
            raw[14u + i * 2u] = (uint8_t)(nd->lfn[i] & 0xffu);
            raw[15u + i * 2u] = (uint8_t)((nd->lfn[i] >> 8u) & 0xffu);
        }
    }
    raw[0x20e] = (uint8_t)nd->attr;
}

static int m_enabled(void) { return 1; }
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void m_free(void *p) { free(p); }

static uint32_t m_dir_open(const char *path, int32_t *fd) {
    int exists = 0;
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && (g_nodes[i].attr & 0x10u) && strcmp(g_nodes[i].path, path) == 0) {
            exists = 1; break;
        }
    }
    if (!exists) return FX_SAFE_FORMAT_MISSING;
    for (int32_t h = 1; h < 48; ++h) {
        if (!g_iters[h].open) {
            memset(&g_iters[h], 0, sizeof(g_iters[h]));
            copy_str(g_iters[h].dir, sizeof(g_iters[h].dir), path);
            g_iters[h].open = 1;
            *fd = h;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}

static uint32_t m_dir_next(int32_t h, void *entry) {
    if (h <= 0 || h >= 48 || !g_iters[h].open) return FX_SAFE_FORMAT_ERROR;
    for (uint32_t i = g_iters[h].next_idx; i < g_node_count; ++i) {
        if (g_nodes[i].alive && is_direct_child(g_iters[h].dir, g_nodes[i].path)) {
            fill_raw(&g_nodes[i], (uint8_t *)entry);
            g_iters[h].next_idx = i + 1u;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_DIR_END;
}

static uint32_t m_dir_close(int32_t h) {
    if (h > 0 && h < 48) g_iters[h].open = 0;
    return 0u;
}

static uint32_t m_unlink(const char *path) {
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && strcmp(g_nodes[i].path, path) == 0 && !(g_nodes[i].attr & 0x10u)) {
            g_nodes[i].alive = 0;
            ++g_unlinked;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}

static uint32_t m_rmdir(const char *path) {
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && is_direct_child(path, g_nodes[i].path)) return FX_SAFE_FORMAT_ERROR;
    }
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && strcmp(g_nodes[i].path, path) == 0 && (g_nodes[i].attr & 0x10u)) {
            g_nodes[i].alive = 0;
            ++g_rmdirs;
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}

static uint32_t m_mkdir(const char *path) {
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && strcmp(g_nodes[i].path, path) == 0) return 0u;
    }
    add_node(path, "DCIM", 0, 0u, 0x10u);
    return 0u;
}

static uint32_t m_setattr(const char *path, uint32_t attr) {
    for (uint32_t i = 0u; i < g_node_count; ++i) {
        if (g_nodes[i].alive && strcmp(g_nodes[i].path, path) == 0) {
            g_nodes[i].attr = (g_nodes[i].attr & 0x10u) | (attr & ~0x10u);
            return 0u;
        }
    }
    return FX_SAFE_FORMAT_ERROR;
}

int main(void) {
    const char *dirs[1] = { "A:\\DCIM" };
    add_node("A:\\FENESTRA", "FENESTRA", 0, 0u, 0x10u);
    add_node("A:\\FENESTRA\\BOOT.BIN", "BOOT.BIN", 0, 0u, 0x20u);
    add_node("A:\\SAPPLED.BIN", "SAPPLED.BIN", 0, 0u, 0x20u);
    add_node("A:\\DCIM", "DCIM", 0, 0u, 0x10u);

    /* 1. 200-char ASCII exFAT LFN (no SFN). */
    char long_path[FX_SAFE_FORMAT_PATH_MAX];
    uint16_t long_lfn[204];
    memcpy(long_path, "A:\\DCIM\\", 8u);
    for (uint32_t i = 0u; i < 196u; ++i) {
        long_path[8u + i] = (char)('a' + (i % 26u));
        long_lfn[i] = (uint16_t)long_path[8u + i];
    }
    memcpy(long_path + 204u, ".NEF", 5u);
    long_lfn[196] = '.'; long_lfn[197] = 'N'; long_lfn[198] = 'E'; long_lfn[199] = 'F';
    add_node(long_path, "", long_lfn, 200u, 0x20u);

    /* 2. Latin-1 accented exFAT LFN ("caf\xe9.NEF") -> single-byte 0xe9 matching PrFILE2. */
    uint16_t lat_lfn[8] = { 'c', 'a', 'f', 0x00e9u, '.', 'N', 'E', 'F' };
    add_node("A:\\DCIM\\caf\xe9.NEF", "", lat_lfn, 8u, 0x20u);

    /* 3. 20-level deep nested tree under A:\DCIM\d01\...\d20\IMG.NEF */
    char cur[FX_SAFE_FORMAT_PATH_MAX] = "A:\\DCIM";
    for (uint32_t d = 1u; d <= 20u; ++d) {
        size_t len = strlen(cur);
        char seg[5] = { '\\', 'd', (char)('0' + d / 10u), (char)('0' + d % 10u), '\0' };
        memcpy(cur + len, seg, 5u);
        add_node(cur, seg + 1u, 0, 0u, 0x10u);
    }
    size_t dlen = strlen(cur);
    memcpy(cur + dlen, "\\IMG.NEF", 9u);
    add_node(cur, "IMG.NEF", 0, 0u, 0x20u);

    FxSafeFormatIO io = {
        m_enabled, m_alloc, m_free, m_dir_open, m_dir_next, m_dir_close,
        m_unlink, m_rmdir, m_mkdir, m_setattr, dirs, 1u, 'A'
    };
    uint32_t status = 123u;
    assert(fx_safe_format_handle(&io, "A:", &status) == 1);
    assert(status == 0u);
    assert(g_unlinked == 3u);
    assert(g_rmdirs == 20u);
    /* FENESTRA + BOOT.BIN + SAPPLED.BIN + DCIM root itself remain intact. */
    assert(g_nodes[0].alive && g_nodes[1].alive && g_nodes[2].alive && g_nodes[3].alive);
    for (uint32_t i = 4u; i < g_node_count; ++i) assert(!g_nodes[i].alive);

    /* Negative 1: >0xFF CJK / emoji surrogate pair fails closed on narrow PrFILE2 API. */
    uint16_t utf_lfn[8] = { 0x7167u, '_', 0xd83du, 0xdcf7u, '.', 'N', 'E', 'F' };
    add_node("A:\\DCIM\\\xe7\x85\xa7_\xf0\x9f\x93\xb7.NEF", "", utf_lfn, 8u, 0x20u);
    status = 0u;
    assert(fx_safe_format_handle(&io, "A:", &status) == 1);
    assert(status == FX_SAFE_FORMAT_ERROR);
    assert(g_nodes[g_node_count - 1u].alive);
    g_nodes[g_node_count - 1u].alive = 0;

    /* Negative 2: unpaired UTF-16 high surrogate fails closed with non-zero status and is not deleted. */
    uint16_t bad_surr[4] = { 0xd83du, 'a', '.', 'x' };
    add_node("A:\\DCIM\\bad_surr", "", bad_surr, 4u, 0x20u);
    status = 0u;
    assert(fx_safe_format_handle(&io, "A:", &status) == 1);
    assert(status != 0u);

    /* Negative 2: non-slot-0 drive not intercepted; path traversal rejected; custom drive 'B' isolates A:. */
    assert(fx_safe_format_handle(&io, "B:", &status) == 0);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\..\\FENESTRA\\BOOT.BIN", dirs, 1u) == 0);
    const char *b_dirs[1] = { "B:\\DCIM" };
    assert(fx_safe_format_path_allowed_drive("B:\\DCIM\\100NZ_01\\IMG.NEF", 'B', b_dirs, 1u) == 1);
    assert(fx_safe_format_path_allowed_drive("A:\\DCIM\\100NZ_01\\IMG.NEF", 'B', b_dirs, 1u) == 0);
    return 0;
}
'''
        _compile_and_run_c(self, ['src/card_safe_format.c', 'src/memory.c'], code)

    def test_sl08_sl09_sl10_sl26_boot_loader_progress_multiroot_and_alias(self):
        """SL-08/09/10/26: progress-lease reader/barrier, multi-root MMU, dynamic alias VA, Slot-0 exclusivity."""
        # 1. Verify Slot-0 exclusive boot (SL-09 dual-slot declined) is still enforced in build_card_loader.
        from displaced import SITES
        base_profile = dict(platform_profiles.PROFILES['zr-c110'])
        bad_profile = dict(base_profile, boot_drives=('A', 'B'))
        probe, lookup, status_fn = build_card_loader.BOOT_DRIVE['zr-c110']
        [site] = [addr for sym, addr in SITES['zr-c110'].items() if sym.endswith('_system_original')]
        max_off = max(site, probe + 20, build_card_loader.RESERVATION_END) - platform_profiles.BASE
        fake_orig = bytearray(max_off + 64)
        struct.pack_into('<I', fake_orig, site - platform_profiles.BASE, 0xA9BF7BFD)
        fake_orig[probe - platform_profiles.BASE:probe - platform_profiles.BASE + 4] = build_card_loader.branch(probe, lookup, True)
        fake_orig[probe + 16 - platform_profiles.BASE:probe + 20 - platform_profiles.BASE] = build_card_loader.branch(probe + 16, status_fn, True)
        build_dir = ROOT / 'build'
        build_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='w1-slot0-', dir=build_dir) as tmp_s0:
            with self.assertRaises(ValueError):
                build_card_loader.native_inputs('zr-c110', bad_profile, bytes(fake_orig), Path(tmp_s0))

        # 2. Progress-lease & dynamic buffer growth (>512 KiB) on real src/card_payload.c.
        payload_code = r'''
#include "fenestra_card_payload.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint64_t now_ms;
    uint32_t step_ms;
    uint32_t total_size;
    uint32_t offset;
    uint32_t progress_calls;
    uint32_t accepted_bytes;
} FakeRead;

static FxCardMountState f_mount(void *c) { (void)c; return FX_CARD_MOUNT_READY; }
static uint64_t f_clock(void *c) { return ((FakeRead *)c)->now_ms; }
static FxResult f_wait(void *c, uint32_t ms) { ((FakeRead *)c)->now_ms += ms; return FX_OK; }
static void *f_alloc(void *c, uint32_t n) { (void)c; return malloc(n); }
static void f_free(void *c, void *p) { (void)c; free(p); }
static void f_prog(void *c) { ++((FakeRead *)c)->progress_calls; }
static int32_t f_open(void *c, const char *p, uint32_t m) { (void)c; (void)p; (void)m; return 1; }
static uint32_t f_read(void *c, int32_t fd, void *buf, uint32_t want, uint32_t *got) {
    (void)fd;
    FakeRead *f = (FakeRead *)c;
    f->now_ms += f->step_ms;
    if (f->offset >= f->total_size) { *got = 0u; return 0u; }
    uint32_t rem = f->total_size - f->offset;
    uint32_t n = want < rem ? want : rem;
    memset(buf, 0x42, n);
    f->offset += n;
    *got = n;
    return 0u;
}
static uint32_t f_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }
static FxResult f_accept(void *c, const void *buf, uint32_t n) {
    FakeRead *f = (FakeRead *)c;
    assert(n == f->total_size);
    const uint8_t *p = (const uint8_t *)buf;
    assert(p[0] == 0x42u && p[n - 1u] == 0x42u);
    f->accepted_bytes = n;
    return FX_OK;
}

int main(void) {
    /* Case A: 700 KiB slow-but-making-progress read (11 chunks x 1000ms = 11s > 5s idle timeout, < 60s hard cap). */
    FakeRead fr = { 0u, 1000u, 700u * 1024u, 0u, 0u, 0u };
    FxCardBootIO io = {
        &fr, f_mount, f_clock, f_wait, f_alloc, f_free, f_prog,
        { .context = &fr, .open = f_open, .read = f_read, .close = f_close }, 0x80000010u
    };
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 64u, FX_CARD_READ_MAX, 5000u, 5000u, f_accept, &fr) == FX_OK);
    assert(fr.accepted_bytes == 700u * 1024u);
    assert(fr.progress_calls >= 11u);

    /* Case B: Single stalled chunk >= load_timeout (5000ms) fails closed with FX_TIMEOUT. */
    FakeRead stall = { 0u, 5000u, 128u * 1024u, 0u, 0u, 0u };
    io.context = &stall; io.files.context = &stall;
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 64u, FX_CARD_READ_MAX, 5000u, 5000u, f_accept, &stall) == FX_TIMEOUT);

    /* Case C: Slow drip exceeding 60s hard cap fails closed with FX_TIMEOUT even though each chunk < 5000ms. */
    FakeRead drip = { 0u, 4000u, 20u * 65536u, 0u, 0u, 0u };
    io.context = &drip; io.files.context = &drip;
    assert(fx_card_boot_read(&io, "A:\\FENESTRA\\BOOT.BIN", 64u, FX_CARD_READ_MAX, 5000u, 5000u, f_accept, &drip) == FX_TIMEOUT);
    return 0;
}
'''
        _compile_and_run_c(self, ['src/card_payload.c', 'src/memory.c'], payload_code)

        # 3. Multi-root MMU (private_roots != 0), misaligned-root fail-closed, partial-fail TLB inv, +0x10000 alias probe!
        native_code = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_mmu_context.h"

static FxNativeMmuContext g_mmu;
static uint8_t g_ctrl[4096] __attribute__((aligned(4096)));
static uint8_t g_pie[8192] __attribute__((aligned(4096)));
static uintptr_t g_seen_roots[16];
static uint32_t g_seen_ops[16];
static uint32_t g_seen_count = 0u;
static uint32_t g_inv_calls = 0u;
static int g_fail_protect_on_call = -1;
static int g_protect_calls = 0;
static int g_alias0_route_collision = 0;
static int g_all_aliases_occupied = 0;

static uint64_t mock_probe(uintptr_t va, uint64_t access) {
    (void)access;
    if (va == (uintptr_t)g_ctrl) return UINT64_C(0xa10000000);
    if (va >= (uintptr_t)g_pie && va < (uintptr_t)g_pie + sizeof(g_pie))
        return UINT64_C(0xa20000000) + (uint64_t)(va - (uintptr_t)g_pie);
    if (g_all_aliases_occupied) return UINT64_C(0xa30000000);
    /* Only +0x10000 (FX_ROUTE_ALIASES_BASE) occupied in window 0 -> select_alias MUST skip 0x70000000! */
    if (g_alias0_route_collision && va == UINT64_C(0x70010000))
        return UINT64_C(0xa30000000);
    return 1u; /* unmapped fault */
}
static int32_t mock_ctx_attr(void *v, uint64_t va, uint32_t *out, int32_t core) {
    (void)v; (void)va; (void)core;
    *out = 0x00000024u;
    return 0;
}
static int32_t mock_ctx_map(void *v, uint64_t va, uint64_t len, uint64_t pa, uint32_t mode, uint32_t dev, int32_t core) {
    (void)va; (void)len; (void)pa; (void)mode; (void)dev; (void)core;
    FxNativeMmuContext *ctx = (FxNativeMmuContext *)v;
    g_seen_roots[g_seen_count] = ctx->root;
    g_seen_ops[g_seen_count++] = 1u;
    ctx->allocated[0] |= 0x04u;
    return 0;
}
static int32_t mock_ctx_unmap(void *v, uint64_t va, uint64_t len, uint32_t flags, int32_t core) {
    (void)va; (void)len; (void)core;
    assert(flags == 1u);
    FxNativeMmuContext *ctx = (FxNativeMmuContext *)v;
    g_seen_roots[g_seen_count] = ctx->root;
    g_seen_ops[g_seen_count++] = 2u;
    return 0;
}
static int32_t mock_ctx_protect(void *v, uint64_t va, uint64_t len, uint32_t mode, uint32_t cache_flag, int32_t core) {
    (void)va; (void)len; (void)core;
    assert(cache_flag == 0u);
    assert((mode & 0x20u) == 0u);
    ++g_protect_calls;
    if (g_fail_protect_on_call == g_protect_calls) return -5;
    FxNativeMmuContext *ctx = (FxNativeMmuContext *)v;
    g_seen_roots[g_seen_count] = ctx->root;
    g_seen_ops[g_seen_count++] = 3u;
    ctx->allocated[1] |= 0x80u;
    return 0;
}
static void mock_inv_all(void) { ++g_inv_calls; }
static int32_t mock_open(const char *p, uint32_t f, uint32_t m) { (void)p; (void)f; (void)m; return 7; }
static uint32_t mock_drv_idx(const char *s) { return s[0] == 'A' ? 0u : 1u; }
static uint32_t mock_drv_st(uint32_t d) { (void)d; return 0u; }
static int32_t mock_delay(uint32_t t) { (void)t; return 0; }
static void *mock_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void mock_free(void *p) { free(p); }
static uint32_t mock_read(int32_t fd, void *b, uint32_t n, uint32_t *a) { (void)fd; (void)b; (void)n; *a = 0u; return 0u; }
static uint32_t mock_close(int32_t fd) { (void)fd; return 0u; }

#define FX_BOOT_DRIVE 'A'
#define FX_BOOT_DRIVE_INDEX ((uintptr_t)mock_drv_idx)
#define FX_BOOT_DRIVE_STATUS ((uintptr_t)mock_drv_st)
#define FX_BOOT_DELAY ((uintptr_t)mock_delay)
#define FX_BOOT_ALLOCATE ((uintptr_t)mock_alloc)
#define FX_BOOT_FREE ((uintptr_t)mock_free)
#define FX_BOOT_OPEN ((uintptr_t)mock_open)
#define FX_BOOT_READ ((uintptr_t)mock_read)
#define FX_BOOT_CLOSE ((uintptr_t)mock_close)
#define FX_BOOT_INVALIDATE_ALL ((uintptr_t)mock_inv_all)
#define FX_BOOT_MMU_CONTEXT ((uintptr_t)&g_mmu)
#define FX_BOOT_CTX_ATTRIBUTES ((uintptr_t)mock_ctx_attr)
#define FX_BOOT_CTX_MAP ((uintptr_t)mock_ctx_map)
#define FX_BOOT_CTX_UNMAP ((uintptr_t)mock_ctx_unmap)
#define FX_BOOT_CTX_PROTECT ((uintptr_t)mock_ctx_protect)
#define FX_BOOT_MAP 0u
#define FX_BOOT_UNMAP 0u
#define FX_BOOT_ATTRIBUTES 0u
#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_ctrl)
#define FX_BOOT_ALIAS_ADDRESS UINT64_C(0x70000000)

#define FX_NATIVE_TRANSLATION_IMPL_H
#define FX_TRANSLATE_EL1_READ 0u
#define FX_TRANSLATE_EL1_WRITE 1u
static inline uint64_t fx_translation_probe(uintptr_t va, uint64_t access) { return mock_probe(va, access); }
#include "card_boot_native.h"
void fx_card_boot_clean(uintptr_t a, uint32_t b) { (void)a; (void)b; }
void fx_card_boot_sync_instructions(void) {}
uint64_t fx_card_boot_clock_ms(void *unused) { (void)unused; return 0u; }
#include "card_boot_native_host.c"

int main(void) {
    /* 1. Multi-root MMU (private_roots=1 with 3 unique roots + 1 dup). */
    memset(&g_mmu, 0, sizeof(g_mmu));
    g_mmu.root = 0x10000u;
    g_mmu.private_roots = 1u;
    g_mmu.roots[0] = 0x10000u;
    g_mmu.roots[1] = 0x20000u;
    g_mmu.roots[2] = 0x30000u;
    g_mmu.pages = 32u;
    g_mmu.allocated[0] = 0x01u;
    g_seen_count = 0u; g_inv_calls = 0u; g_protect_calls = 0; g_fail_protect_on_call = -1;
    assert(fx_card_boot_protect_rx((uintptr_t)g_pie, 4096u, 4096u) == FX_OK);
    assert(g_seen_count == 6u);
    assert(g_inv_calls == 1u);
    assert(g_seen_roots[0] == 0x10000u && g_seen_roots[1] == 0x20000u && g_seen_roots[2] == 0x30000u);
    assert(g_seen_roots[3] == 0x10000u && g_seen_roots[4] == 0x20000u && g_seen_roots[5] == 0x30000u);
    assert(g_mmu.allocated[0] == 0x01u && g_mmu.allocated[1] == 0x80u);

    /* 2. Partial protect failure MUST still invalidate TLB before returning FX_IO. */
    g_inv_calls = 0u; g_protect_calls = 0; g_fail_protect_on_call = 2;
    assert(fx_card_boot_protect_rx((uintptr_t)g_pie, 4096u, 4096u) == FX_IO);
    assert(g_inv_calls == 1u);

    /* 3. Non-zero misaligned private root MUST fail closed (rejected at mmu_attr_query -> FX_CAPABILITY). */
    g_fail_protect_on_call = -1; g_mmu.roots[1] = 0x20123u;
    assert(fx_card_boot_protect_rx((uintptr_t)g_pie, 4096u, 4096u) == FX_CAPABILITY);
    g_mmu.roots[1] = 0x20000u;

    /* 4. Dynamic alias VA skips window 0 when +0x10000 route-alias page is occupied -> picks 0x72000000. */
    g_alias0_route_collision = 1; g_all_aliases_occupied = 0;
    assert(fx_card_boot_select_alias() == UINT64_C(0x72000000));
    g_all_aliases_occupied = 1;
    assert(fx_card_boot_select_alias() == 0u);

    /* 5. Slot-0 exclusive boot open rejects B: and accepts A:. */
    assert(fx_card_boot_open(0, "B:\\FENESTRA\\BOOT.BIN", FX_TEXT_READ) == -1);
    assert(fx_card_boot_open(0, "A:\\FENESTRA\\BOOT.BIN", FX_TEXT_READ) == 7);
    return 0;
}
'''
        cc = _host_cc(self)
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='w1-native-', dir=build) as tmp:
            folder = Path(tmp)
            (folder / 'card_boot_profile.h').write_text('/* host test stub */\n', encoding='ascii')
            (folder / 'native_translation_impl.h').write_text('/* overridden by harness */\n', encoding='ascii')
            raw_native = (ROOT / 'src' / 'card_boot_native.c').read_text(encoding='utf-8')
            cut_clock_start = raw_native.index('uint64_t fx_card_boot_clock_ms(')
            cut_clock_end = raw_native.index('FxResult fx_card_boot_wait_ms(')
            cut_clean = raw_native.index('void fx_card_boot_clean(')
            host_native = raw_native[:cut_clock_start] + raw_native[cut_clock_end:cut_clean]
            (folder / 'card_boot_native_host.c').write_text(host_native, encoding='utf-8')
            harness = folder / 'harness.c'
            harness.write_text('#define _CRT_SECURE_NO_WARNINGS\n' + native_code, encoding='ascii')
            binary = folder / 'harness.exe'
            cmd = [
                cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                '-Wno-unused-but-set-variable', '-Wno-unused-variable',
                '-I', str(folder), '-I', 'include', '-I', 'src',
                'src/memory.c', str(harness), '-o', str(binary),
            ]
            built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            ran = subprocess.run([str(binary)], cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

        # 4. Progress-lease barrier on real src/card_port_install.c (fx_card_port_wait_boot).
        with tempfile.TemporaryDirectory(prefix='w1-wait-', dir=build) as tmp:
            folder = Path(tmp)
            (folder / 'card_port_install_test_defs.h').write_text(
                'extern uint8_t g_ctrl[4096];\n'
                'extern const FxPortRoute fx_card_port_routes[1];\n'
                '#define FX_ROUTE_SITE_PTR(s) ((uintptr_t)(s))\n'
                '#define FX_ROUTE_ALIAS_PTR(b, i) ((uintptr_t)(b) + (i) * 4096u)\n'
                '#define FX_ROUTE_WRITE_PTR(a, o) ((uintptr_t)(a) + (o))\n'
                '#define FX_ROUTE_ALIASES_ADDR ((uintptr_t)0x70061000u)\n'
                '#define ROUTE_COUNT 1u\n',
                encoding='ascii',
            )
            wait_harness = folder / 'wait.c'
            wait_harness.write_text(
                '#include <assert.h>\n'
                '#include <stdatomic.h>\n'
                '#include <stdint.h>\n'
                '#include <string.h>\n'
                'uint8_t g_ctrl[4096] __attribute__((aligned(4096)));\n'
                '_Atomic uint32_t fx_card_port_phase = 0u;\n'
                '#define FX_BOOT_CONTROL_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_BOOT_ALIAS_ADDRESS ((uintptr_t)g_ctrl)\n'
                '#define FX_PORT_INSTALL_TEST 1\n'
                '#include "card_boot_native.h"\n'
                'static int g_mode = 0;\n'
                'static uint32_t g_polls = 0u;\n'
                'FxResult fx_card_boot_ensure_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'int fx_card_boot_alias_live(uintptr_t a, uintptr_t b) { (void)a; (void)b; return 1; }\n'
                'FxResult fx_card_boot_map_alias(uintptr_t a, uintptr_t b) { (void)a; (void)b; return FX_OK; }\n'
                'FxResult fx_card_boot_unmap_alias(uintptr_t a) { (void)a; return FX_OK; }\n'
                'void fx_card_boot_clean(uintptr_t a, uint32_t b) { (void)a; (void)b; }\n'
                'void fx_card_boot_sync_instructions(void) {}\n'
                'FxCardMountState fx_card_boot_mount_state(void *c) { (void)c; return FX_CARD_MOUNT_READY; }\n'
                'uint64_t fx_card_boot_clock_ms(void *c) { (void)c; return (uint64_t)g_polls * 5u; }\n'
                'FxResult fx_card_boot_wait_ms(void *u, uint32_t ms) {\n'
                '    (void)u; (void)ms;\n'
                '    ++g_polls;\n'
                '    if (g_mode == 1) {\n'
                '        if ((g_polls % 500u) == 0u)\n'
                '            atomic_fetch_add((_Atomic uint32_t *)(g_ctrl + 36u), 1u);\n'
                '        if (g_polls == 2600u)\n'
                '            atomic_store((_Atomic uint32_t *)g_ctrl, 4u);\n'
                '    } else if (g_mode == 2) {\n'
                '        if ((g_polls % 500u) == 0u)\n'
                '            atomic_fetch_add((_Atomic uint32_t *)(g_ctrl + 36u), 1u);\n'
                '    }\n'
                '    return FX_OK;\n'
                '}\n'
                '#include "card_port_install.c"\n'
                'const FxPortRoute fx_card_port_routes[1] = { { 0u, 0u, 0u, 0u, 0u } };\n'
                'int main(void) {\n'
                '    memset(g_ctrl, 0, sizeof(g_ctrl)); g_polls = 0u; g_mode = 1;\n'
                '    atomic_store((_Atomic uint32_t *)g_ctrl, 1u);\n'
                '    fx_card_port_wait_boot();\n'
                '    assert(g_polls == 2600u);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_ctrl + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED) == 0u);\n'
                '    memset(g_ctrl, 0, sizeof(g_ctrl)); g_polls = 0u; g_mode = 2;\n'
                '    atomic_store((_Atomic uint32_t *)g_ctrl, 1u);\n'
                '    fx_card_port_wait_boot();\n'
                '    assert(g_polls == 6000u);\n'
                '    assert((atomic_load((_Atomic uint32_t *)(g_ctrl + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED) != 0u);\n'
                '    return 0;\n'
                '}\n',
                encoding='ascii',
            )
            binary = folder / 'wait.exe'
            cmd = [
                cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                '-I', str(folder), '-I', 'include', '-I', 'src',
                str(wait_harness), '-o', str(binary),
            ]
            built = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            ran = subprocess.run([str(binary)], cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)

    def test_sl25_exec_48bit_4level_mair_and_4096_tables(self):
        """SL-25: real src/exec.c supports 31..48-bit VA (3 & 4 levels), dynamic MAIR WBWA, >128 tables; rejects PXNTable/APTable[1]/sub-4KiB TTBR0/aliases."""
        code = r'''
#include "fenestra_exec.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint64_t g_el = 4u, g_sctlr = 1u, g_ttbr0 = 0u, g_tcr = 0u, g_mair = 0xffu;
static uint64_t g_arena_va = 0u, g_arena_pa = 0u;
static uint32_t g_arena_pages = 0u;
static uintptr_t g_tables[220];
static uint32_t g_table_count = 0u;

void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = g_el; *sctlr = g_sctlr; *ttbr0 = g_ttbr0; *tcr = g_tcr; *mair = g_mair;
}

int fx_exec_test_translated(uint64_t va, uint64_t pa) {
    if (va == pa) {
        for (uint32_t i = 0u; i < g_table_count; ++i)
            if (g_tables[i] == (uintptr_t)pa) return 1;
    }
    if (va >= g_arena_va && va < g_arena_va + (uint64_t)g_arena_pages * 4096u) {
        return pa == g_arena_pa + (va - g_arena_va);
    }
    return 0;
}

static uint64_t *alloc_table(void) {
    uint8_t *raw = (uint8_t *)calloc(1u, 8192u);
    assert(raw);
    uintptr_t aligned = ((uintptr_t)raw + 4095u) & ~(uintptr_t)4095u;
    assert(g_table_count < 220u);
    g_tables[g_table_count++] = aligned;
    return (uint64_t *)aligned;
}

static void run_case(uint32_t t0sz, uint64_t va, uint64_t pa, uint64_t mair, uint64_t benign_hi_attrs,
                     uint32_t extra_dummy_tables) {
    g_table_count = 0u;
    g_el = 4u; g_sctlr = 1u;
    g_tcr = (uint64_t)t0sz | (UINT64_C(1) << 23);
    g_mair = mair;
    g_arena_va = va; g_arena_pa = pa; g_arena_pages = 2u;

    uint64_t wbwa_slot = 0u;
    for (uint32_t i = 0u; i < 8u; ++i) {
        if (((mair >> (i * 8u)) & 0xffu) == 0xffu) { wbwa_slot = i; break; }
    }
    uint64_t rw_xn = (FX_EXEC_RW_XN & ~(UINT64_C(7) << 2)) | (wbwa_slot << 2);

    uint64_t *root = alloc_table();
    g_ttbr0 = (uint64_t)(uintptr_t)root;

    uint64_t *cur = root;
    uint64_t *parent_of_l3 = 0;
    uint32_t parent_l2_idx = 0u;
    unsigned start_shift = t0sz <= 24u ? 39u : 30u;
    for (unsigned sh = start_shift; sh > 12u; sh -= 9u) {
        uint64_t *next = alloc_table();
        uint32_t idx = (uint32_t)((va >> sh) & 511u);
        cur[idx] = (uint64_t)(uintptr_t)next | 3u | benign_hi_attrs;
        if (sh == 21u) { parent_of_l3 = cur; parent_l2_idx = idx; }
        cur = next;
    }
    uint64_t *l3 = cur;
    uint32_t l3_idx = (uint32_t)((va >> 12) & 511u);
    l3[l3_idx + 0u] = (pa + 0u) | rw_xn;
    l3[l3_idx + 1u] = (pa + 4096u) | rw_xn;

    if (extra_dummy_tables) {
        uint64_t *dummy_l1 = (t0sz <= 24u) ? alloc_table() : root;
        if (t0sz <= 24u) root[1] = (uint64_t)(uintptr_t)dummy_l1 | 3u;
        uint64_t *dummy_l2 = alloc_table();
        /* Unrelated branch CAN legally carry PXNTable | APTable[1] without failing aliases_walk! */
        dummy_l1[2] = (uint64_t)(uintptr_t)dummy_l2 | 3u | (UINT64_C(1) << 59) | (UINT64_C(1) << 62);
        for (uint32_t k = 0u; k < extra_dummy_tables; ++k) {
            uint64_t *dt = alloc_table();
            dummy_l2[k] = (uint64_t)(uintptr_t)dt | 3u;
        }
    }

    uint64_t expected[2] = {0}, staging[2] = {0};
    FxExecStorage st = { expected, staging, 2u };
    FxExecArena arena;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, pa, 8192u, &l3[l3_idx], st) == FX_OK);
    assert(fx_exec_live(&arena) == FX_OK);

    FxModule mod;
    memset(&mod, 0, sizeof(mod));
    mod.prepared = 1u; mod.abi = FX_ABI; mod.isa = FX_ISA_AARCH64;
    mod.bytes = 8192u; mod.entry_offset = 0u; mod.segment_count = 2u;
    mod.segments[0] = (FxSegment){ 0u, 0u, 4096u, 4096u, FX_READ | FX_EXECUTE, 4096u };
    mod.segments[1] = (FxSegment){ 4096u, 4096u, 4096u, 4096u, FX_READ | FX_WRITE, 4096u };

    assert(fx_exec_publish(&arena, &mod) == FX_OK);
    assert(((l3[l3_idx + 0u] >> 2) & 7u) == wbwa_slot);
    assert((l3[l3_idx + 0u] & FX_EXEC_PXN) == 0u);
    assert(((l3[l3_idx + 1u] >> 2) & 7u) == wbwa_slot);
    assert((l3[l3_idx + 1u] & FX_EXEC_PXN) != 0u);
    assert(fx_exec_revoke(&arena) == FX_OK);
    assert(l3[l3_idx + 0u] == 0u && l3[l3_idx + 1u] == 0u);

    /* Restore RW/XN for fail-closed tests. */
    l3[l3_idx + 0u] = (pa + 0u) | rw_xn;
    l3[l3_idx + 1u] = (pa + 4096u) | rw_xn;

    /* Fail-closed: PXNTable (bit 59) on arena's parent table MUST return FX_CAPABILITY! */
    uint64_t saved_l2 = parent_of_l3[parent_l2_idx];
    parent_of_l3[parent_l2_idx] = saved_l2 | (UINT64_C(1) << 59);
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, pa, 8192u, &l3[l3_idx], st) == FX_CAPABILITY);
    /* Fail-closed: APTable[1] (bit 62, force read-only) on arena's parent table MUST return FX_CAPABILITY! */
    parent_of_l3[parent_l2_idx] = saved_l2 | (UINT64_C(1) << 62);
    assert(fx_exec_bind(&arena, va, pa, 8192u, &l3[l3_idx], st) == FX_CAPABILITY);
    parent_of_l3[parent_l2_idx] = saved_l2;

    /* Fail-closed: L3 physical alias at different VA -> FX_INTEGRITY! */
    l3[(l3_idx + 10u) & 511u] = (pa + 0u) | rw_xn;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, va, pa, 8192u, &l3[l3_idx], st) == FX_INTEGRITY);
    l3[(l3_idx + 10u) & 511u] = 0u;

    /* Fail-closed: L2 2 MiB block alias with nT bit 16 set overlapping pa -> FX_INTEGRITY! */
    if (t0sz == 25u) {
        uint64_t *alias_l2 = alloc_table();
        root[3] = (uint64_t)(uintptr_t)alias_l2 | 3u;
        uint64_t block_base = pa & ~(UINT64_C(0x200000) - 1u);
        alias_l2[0] = block_base | (UINT64_C(1) << 16) | 1u;
        memset(&arena, 0, sizeof(arena));
        assert(fx_exec_bind(&arena, va, pa, 8192u, &l3[l3_idx], st) == FX_INTEGRITY);
    }
}

int main(void) {
    /* 1. 39-bit 3-level (T0SZ=25) + 160 extra tables (> old 128 cap) + benign NSTable|UXNTable */
    run_case(25u, UINT64_C(0x40000000), UINT64_C(0xa10000000), UINT64_C(0x00000000000000ff),
             (UINT64_C(1) << 63) | (UINT64_C(1) << 60), 160u);
    /* 2. 31-bit 3-level edge (T0SZ=33, 2 L1 root entries) */
    run_case(33u, UINT64_C(0x40000000), UINT64_C(0xa10000000), UINT64_C(0x00000000000000ff),
             0u, 0u);
    /* 3. 40-bit 4-level (T0SZ=24, VA >= 512 GiB) + non-zero MAIR WBWA slot 3 + UXNTable */
    run_case(24u, UINT64_C(0x8000200000), UINT64_C(0xa20000000), UINT64_C(0x00000000ff000000),
             (UINT64_C(1) << 60), 0u);
    /* 4. 48-bit 4-level (T0SZ=16, high 48-bit VA) + MAIR WBWA slot 7 */
    run_case(16u, UINT64_C(0x800000200000), UINT64_C(0xa30000000), UINT64_C(0xff00000000000000),
             0u, 0u);

    /* 5. Unaligned 2 MiB boundary crossing (spans 2 leaf tables) */
    g_table_count = 0u; g_el = 4u; g_sctlr = 1u; g_tcr = 25u | (UINT64_C(1) << 23); g_mair = 0xffu;
    uint64_t cross_va = UINT64_C(0x401ff000), cross_pa = UINT64_C(0xa10000000);
    g_arena_va = cross_va; g_arena_pa = cross_pa; g_arena_pages = 2u;
    uint64_t *r1 = alloc_table(), *r2 = alloc_table(), *l3a = alloc_table(), *l3b = alloc_table();
    g_ttbr0 = (uint64_t)(uintptr_t)r1;
    r1[1] = (uint64_t)(uintptr_t)r2 | 3u;
    r2[0] = (uint64_t)(uintptr_t)l3a | 3u;
    r2[1] = (uint64_t)(uintptr_t)l3b | 3u;
    l3a[511] = (cross_pa + 0u) | FX_EXEC_RW_XN;
    l3b[0]   = (cross_pa + 4096u) | FX_EXEC_RW_XN;
    uint64_t exp[2] = {0}, stg[2] = {0};
    FxExecStorage st = { exp, stg, 2u };
    FxExecArena arena;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, cross_va, cross_pa, 8192u, &l3a[511], st) == FX_OK);
    assert(arena.leaf_table_count == 2u);
    assert(fx_exec_revoke(&arena) == FX_OK);

    /* Negative: sub-4 KiB TTBR0_EL1.BADDR (e.g. 64B aligned) MUST fail closed with FX_CAPABILITY! */
    g_ttbr0 = ((uint64_t)(uintptr_t)r1) | 0x40u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, cross_va, cross_pa, 8192u, &l3a[511], st) == FX_CAPABILITY);
    g_ttbr0 = (uint64_t)(uintptr_t)r1;

    /* Negative: MAIR with no 0xff WBWA slot -> FX_CAPABILITY */
    g_mair = UINT64_C(0x4444444444444444);
    assert(fx_exec_bind(&arena, UINT64_C(0x40000000), UINT64_C(0xa10000000), 8192u, l3a, st) == FX_CAPABILITY);

    /* Negative: T0SZ out of [16..33] -> FX_CAPABILITY */
    g_mair = 0xffu;
    g_tcr = 15u | (UINT64_C(1) << 23);
    assert(fx_exec_bind(&arena, UINT64_C(0x40000000), UINT64_C(0xa10000000), 8192u, l3a, st) == FX_CAPABILITY);
    g_tcr = 34u | (UINT64_C(1) << 23);
    assert(fx_exec_bind(&arena, UINT64_C(0x40000000), UINT64_C(0xa10000000), 8192u, l3a, st) == FX_CAPABILITY);

    /* Layout base overhead >= 26 tables for up to 16 MiB Core + 16 MiB Port */
    FxExecLayout lay;
    assert(fx_exec_layout(4096u, 8192u, 4096u, 4096u, 0u, &lay) == FX_OK);
    assert(lay.tables >= 27u);

    /* Explicit table budget uses the same layout order, with bounds checking. */
    FxModuleStacks std_stacks = {FX_MODULE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    FxExecLayout explicit27, small, large;
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 27u, &explicit27) == FX_OK);
    assert(explicit27.tables == lay.tables && explicit27.bytes == lay.bytes);
    assert(explicit27.private_tables == lay.private_tables && explicit27.user_tables == lay.user_tables &&
           explicit27.image == lay.image && explicit27.image_bytes == lay.image_bytes);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 3u, &small) == FX_OK);
    assert(small.tables == 3u);
    assert(small.user_tables - small.private_tables == 3u * 4096u);
    assert(small.native_stack - small.user_tables == 3u * 4096u + 4096u);
    assert(small.bytes < lay.bytes);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 256u, &large) == FX_OK);
    assert(large.tables == 256u && large.bytes > lay.bytes);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 0u, &small) == FX_ARGUMENT);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 2u, &small) == FX_ARGUMENT);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 257u, &small) == FX_BUDGET);
    assert(fx_exec_layout_stacks_tables(4096u, 8192u, 4096u, 4096u, 0u, std_stacks, 3u, NULL) == FX_ARGUMENT);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            ['src/exec.c', 'src/memory.c'],
            code,
            extra_flags=['-DFX_EXEC_UNIT_TEST=1'],
        )


    def test_z63_table_footprint_counts_only_distinct_blocks(self):
        """Z6III layout footprint deduplicates blocks and falls back on overflow/out-of-range VA."""
        code = r'''
#include "table_footprint.h"
#include "fenestra_exec.h"
#include <assert.h>
#include <stdint.h>

int main(void) {
    FxZ63TableFootprint f = {{0}, 0u, {0}, 0u};
    assert(fx_z63_footprint_add(&f, 0u, 0u));
    assert(!f.m2_count && !f.g1_count);
    /* Measured Z6III Core/Port image bounds: one 1 GiB block, two 2 MiB blocks. */
    assert(fx_z63_footprint_add(&f, UINT64_C(0xa175a5000), UINT64_C(0xa175f1000)));
    assert(fx_z63_footprint_add(&f, UINT64_C(0xa175f1000), UINT64_C(0xa175f2000)));
    assert(fx_z63_footprint_add(&f, UINT64_C(0xa175f3000), UINT64_C(0xa17649000)));
    assert(fx_z63_footprint_add(&f, UINT64_C(0xa17649000), UINT64_C(0xa176b5000)));
    assert(f.m2_count == 2u && f.g1_count == 1u);
    /* The session allocation window only adds 1 GiB blocks, never all 512 L3 blocks. */
    assert(fx_z63_footprint_window(&f, UINT64_C(0xa00000000), UINT64_C(0xa40000000)));
    assert(f.m2_count == 2u && f.g1_count == 1u && f.g1[0] == (uint32_t)(UINT64_C(0xa00000000) >> 30));
    /* A range crossing a 2 MiB boundary adds the second block and a low 1 GiB block. */
    assert(fx_z63_footprint_add(&f, UINT64_C(0x401ff000), UINT64_C(0x40201000)));
    assert(f.m2_count == 4u && f.g1_count == 2u);
    /* Out-of-range VAs and set overflow ask the caller for the conservative layout. */
    assert(!fx_z63_footprint_add(&f, UINT64_C(1) << 39, (UINT64_C(1) << 39) + 4096u));
    assert(!fx_z63_footprint_add(&f, (UINT64_C(1) << 39) - 4096u, (UINT64_C(1) << 39) + 4096u));
    FxZ63TableFootprint m2 = {{0}, 0u, {0}, 0u};
    for (uint32_t i = 0u; i < FX_Z63_FOOTPRINT_2M; ++i)
        assert(fx_z63_footprint_add(&m2, (uintptr_t)i << 21, ((uintptr_t)i << 21) + 4096u));
    assert(!fx_z63_footprint_add(&m2, (uintptr_t)FX_Z63_FOOTPRINT_2M << 21,
                                 ((uintptr_t)FX_Z63_FOOTPRINT_2M << 21) + 4096u));
    FxZ63TableFootprint g1 = {{0}, 0u, {0}, 0u};
    for (uint32_t i = 0u; i < FX_Z63_FOOTPRINT_1G; ++i)
        assert(fx_z63_footprint_add(&g1, (uintptr_t)i << 30, ((uintptr_t)i << 30) + 4096u));
    assert(!fx_z63_footprint_add(&g1, (uintptr_t)FX_Z63_FOOTPRINT_1G << 30,
                                 ((uintptr_t)FX_Z63_FOOTPRINT_1G << 30) + 4096u));

    /* Fixed point with the measured bounds yields 6 tables per view for a small plugin. */
    FxZ63TableFootprint real = {{0}, 0u, {0}, 0u};
    assert(fx_z63_footprint_add(&real, UINT64_C(0xa175a5000), UINT64_C(0xa175f1000)));
    assert(fx_z63_footprint_add(&real, UINT64_C(0xa175f1000), UINT64_C(0xa175f2000)));
    assert(fx_z63_footprint_add(&real, UINT64_C(0xa175f3000), UINT64_C(0xa17649000)));
    assert(fx_z63_footprint_add(&real, UINT64_C(0xa17649000), UINT64_C(0xa176b5000)));
    assert(fx_z63_footprint_window(&real, UINT64_C(0xa00000000), UINT64_C(0xa40000000)));
    uint32_t base = 1u + real.g1_count + real.m2_count;
    FxModuleStacks stacks = {FX_MODULE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    FxExecLayout layout;
    uint32_t tables = base + 1u;
    for (; tables <= 256u;) {
        assert(fx_exec_layout_stacks_tables(5712u, 10488u, 22376u, 4096u, 0u, stacks, tables, &layout) == FX_OK);
        uint32_t spans = (layout.bytes + 2093055u) / 2097152u + 1u;
        uint32_t want = base + spans;
        if (want == tables) break;
        tables = want;
    }
    assert(tables == 6u && layout.bytes == 237568u);
    return 0;
}
'''
        _compile_and_run_c(
            self,
            ['src/exec.c', 'src/memory.c'],
            code,
            include_dirs=[ROOT / 'src/platform/z63_c201'],
        )

    def test_sl22_dead_audio_removed_and_text_target_neutral(self):
        """SL-22: dead src/audio.c removed from Core/firmware builds; fenestra_text.h does not hardcode Nikon ZR C1.10."""
        self.assertNotIn('src/audio.c', build_card_fenestra.SHARED)
        text_hdr = (ROOT / 'include' / 'fenestra_text.h').read_text(encoding='utf-8')
        self.assertNotIn('Target: Nikon ZR C1.10', text_hdr)


if __name__ == '__main__':
    unittest.main()
