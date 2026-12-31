"""Build the shared PIE DDR Fenestra Core (BOOT.BIN) and separate PIE DDR model Ports (SL-04 / SL-33)."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import zlib

from build_card_loader import LOADER, RESERVATION_END, branch, native_inputs
from card_payload import ADDRESS, PIE_MAX_BYTES, pack_pie, parse_header
from card_port_inputs import LINK_ROOT, SYMBOL
from core_sources import CORE_SHARED_SOURCES as SHARED, HOT_CORE_SOURCES
from file_io import prepare_output_dir, sha
from platform_profiles import (
    BASE,
    PROFILES as TARGETS,
    ROOT,
    boot_filename,
    firmware_tag,
    load,
    port_target_tag,
    target_build_descriptor,
)

PAGE = 4096
PORT_MAGIC = 0x31504e46
PORT_ABI = 4
PORT_ABI_TAG = b'FXPORT-ABI-v4:'
PORT_MAX_THIN_BYTES = 32768
PORT_MAX_THIN_IMPORTS = 25
R_AARCH64_RELATIVE = 1027
SAFE_SYMBOL = re.compile(SYMBOL)
# FxCorePort v4 (144 B): 4I + 32s + 32s + 8I + 4Q (install, attach, dispatch, services)
HEADER = struct.Struct('<4I32s32s8I4Q')
CORE_ROUTE_SUFFIXES = frozenset({
    'menu_page', 'menu_text', 'menu_navigate', 'system_dispatch',
    'ptp_lookup', 'ptp_session', 'ptp_operations',
    'font_enter', 'font_leave', 'font_line_metrics',
})
PROFILES = (
    'fx_port_services',
    'fx_native_display_profile',
    'fx_native_linux_profile',
    'fx_native_ptp_profile',
    'fx_native_rtos_profile',
    'fx_native_ui_dispatch_profile',
)
FEATURES = ('FX_PLATFORM_PROFILE=1', 'FX_NATIVE_SCENE=1', 'FX_NATIVE_TASKS=1', 'FX_NATIVE_UI_INPUT=1')
CORE_INTERNAL_SKIP = frozenset({
    'fx_native_hooks',
    'fx_native_module_fault',
    'fx_native_apps_domain',
    'fx_native_mappings',
    'fx_native_module_loaded',
    'fx_native_module_bus',
    'fx_native_ui_dispatch_domain',
    'fx_native_apps_flush_native',
    'fx_native_ui_flush_owner',
    'fx_universal_core_start',
    'fx_core_exports',
    'fx_core_export_count',
    'fx_core_abi_descriptor',
    'fx_active_port',
    'fx_native_ui_dispatch_metadata',
    'fx_native_font_index_metadata',
    'fx_native_load_owner_metadata',
})


def symbol_hash64(name: str) -> int:
    """Deterministic 64-bit truncated SHA-256 hash for dynamic Core->Port IAT binding."""
    return int.from_bytes(hashlib.sha256(b'FXSYM:' + name.encode('ascii')).digest()[:8], 'little')


def new_output(path, *, overwrite=False):
    return prepare_output_dir(path, root=ROOT, overwrite=overwrite, create=True)


def run(command, *args, timeout=180):
    executable = shutil.which(str(command))
    if not executable:
        raise RuntimeError(f'{command} is required')
    return subprocess.check_output([executable, *map(str, args)], cwd=ROOT, text=True, timeout=timeout)


def symbols(path):
    rows = dict()
    for line in run('llvm-nm', '--defined-only', '--print-size', path).splitlines():
        fields = line.split()
        if len(fields) == 4:
            address, size, kind, name = fields
            rows[name] = (int(address, 16), int(size, 16), kind)
        elif len(fields) == 3:
            address, kind, name = fields
            rows[name] = (int(address, 16), 0, kind)
    return rows


def undefined_symbols(objects):
    undef = set()
    for obj in objects:
        for line in run('llvm-nm', '--undefined-only', obj).splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == 'U':
                undef.add(parts[1])
    return undef


def defined_object_functions(objects):
    """Collect externally-visible function symbols ('T') defined across object files."""
    funcs = set()
    for obj in objects:
        for line in run('llvm-nm', '--defined-only', '--extern-only', obj).splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] == 'T':
                name = parts[2]
                if name not in CORE_INTERNAL_SKIP and not name.startswith('fxi_') and SAFE_SYMBOL.fullmatch(name):
                    funcs.add(name)
    return sorted(funcs)


def extract_pie_image(elf_path: Path, table: dict) -> dict:
    """Extract clean PIE RX+RW bytes and compact R_AARCH64_RELATIVE relocation table from an ELF64."""
    raw = elf_path.read_bytes()
    if raw[:4] != b'\x7fELF' or raw[4] != 2 or raw[5] != 1:
        raise ValueError('expected 64-bit little-endian ELF')
    e_machine = struct.unpack_from('<H', raw, 18)[0]
    if e_machine != 183:
        raise ValueError(f'expected EM_AARCH64 (183), got {e_machine}')
    e_shoff = struct.unpack_from('<Q', raw, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', raw, 58)
    if not e_shoff or not e_shnum:
        raise ValueError('ELF missing section headers')

    sections = []
    for idx in range(e_shnum):
        off = e_shoff + idx * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize = (
            struct.unpack_from('<IIQQQQIIQQ', raw, off)
        )
        sections.append(dict(
            sh_name=sh_name, sh_type=sh_type, sh_flags=sh_flags, sh_addr=sh_addr,
            sh_offset=sh_offset, sh_size=sh_size, sh_entsize=sh_entsize,
        ))
    shstr = sections[e_shstrndx]
    strtab = raw[shstr['sh_offset']:shstr['sh_offset'] + shstr['sh_size']]
    for sec in sections:
        end = strtab.find(b'\0', sec['sh_name'])
        sec['name'] = strtab[sec['sh_name']:end].decode('ascii', errors='replace')

    rx_bytes = table['__fx_pie_rx_end'][0]
    rw_file_end = table['__fx_pie_rw_file_end'][0]
    mem_end = table['__fx_pie_mem_end'][0]
    if rx_bytes < PAGE or (rx_bytes % PAGE) or rw_file_end < rx_bytes or (rw_file_end % 4) or mem_end < rw_file_end:
        raise ValueError(f'invalid PIE layout rx={rx_bytes:#x} rw_end={rw_file_end:#x} mem_end={mem_end:#x}')
    rw_file_bytes = rw_file_end - rx_bytes
    rw_mem_bytes = mem_end - rx_bytes
    total_mem = (mem_end + PAGE - 1) & ~(PAGE - 1)
    if total_mem > PIE_MAX_BYTES:
        raise ValueError(f'PIE image memory {total_mem:#x} exceeds {PIE_MAX_BYTES:#x}')

    buf = bytearray(rw_file_end)
    SHT_PROGBITS, SHT_RELA, SHT_REL, SHF_ALLOC = 1, 4, 9, 2
    META_SKIP = {'.dynamic', '.dynsym', '.dynstr', '.hash', '.gnu.hash', '.rela.dyn', '.rela.plt'}
    dynamic_ranges = []
    for sec in sections:
        if sec['name'] in META_SKIP:
            if sec['sh_size']:
                dynamic_ranges.append((sec['sh_addr'], sec['sh_addr'] + sec['sh_size']))
            continue
        if (sec['sh_flags'] & SHF_ALLOC) and sec['sh_type'] == SHT_PROGBITS and sec['sh_size']:
            addr, size = sec['sh_addr'], sec['sh_size']
            if addr + size > rw_file_end:
                raise ValueError(f'loaded PROGBITS section {sec["name"]} ({addr:#x}+{size:#x}) exceeds rw_file_end {rw_file_end:#x}')
            buf[addr:addr + size] = raw[sec['sh_offset']:sec['sh_offset'] + size]

    reloc_map = {}
    for sec in sections:
        if sec['sh_type'] == SHT_REL and sec['sh_size']:
            raise ValueError(f'unsupported SHT_REL section {sec["name"]}')
        if sec['sh_type'] == SHT_RELA and sec['sh_size']:
            if sec['name'] == '.rela.plt':
                raise ValueError('unexpected .rela.plt entries in PIE binary')
            entsize = sec['sh_entsize'] or 24
            if entsize != 24 or (sec['sh_size'] % 24):
                raise ValueError(f'invalid RELA entsize {entsize}')
            for off in range(sec['sh_offset'], sec['sh_offset'] + sec['sh_size'], 24):
                r_offset, r_info, r_addend = struct.unpack_from('<QQq', raw, off)
                r_type = r_info & 0xffffffff
                if r_type != R_AARCH64_RELATIVE:
                    raise ValueError(f'unsupported dynamic relocation type {r_type} at {r_offset:#x} in {sec["name"]}')
                if r_offset >= rw_file_end:
                    if any(a <= r_offset < b for a, b in dynamic_ranges):
                        continue
                    raise ValueError(f'R_AARCH64_RELATIVE at {r_offset:#x} targets .bss or outside loaded image')
                if (r_offset % 8) or r_offset > rw_file_end - 8:
                    raise ValueError(f'unaligned or out-of-bounds R_AARCH64_RELATIVE at {r_offset:#x}')
                if not 0 <= r_addend <= total_mem:
                    raise ValueError(f'R_AARCH64_RELATIVE addend {r_addend:#x} at {r_offset:#x} out of PIE bounds')
                if r_offset in reloc_map:
                    raise ValueError(f'duplicate relocation at {r_offset:#x}')
                reloc_map[r_offset] = r_addend
                struct.pack_into('<Q', buf, r_offset, r_addend)

    relocs = sorted(reloc_map.keys())
    return dict(
        image=bytes(buf),
        rx_bytes=rx_bytes,
        rw_file_bytes=rw_file_bytes,
        rw_mem_bytes=rw_mem_bytes,
        total_mem_bytes=total_mem,
        relocs=relocs,
    )


def compile_pie_sources(out, name, sources, *, defines=(), timeout=180):
    inputs = []
    for i, source in enumerate(sources):
        obj = out / f'{name}-{i}.o'
        path = source if isinstance(source, Path) else (ROOT / source)
        rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
        opt_flags = ['-O2', '-fno-unroll-loops'] if rel in HOT_CORE_SOURCES else ['-Oz']
        if path.suffix == '.c':
            args = [
                '-std=c11', *opt_flags, '-fpie', '-fvisibility=hidden',
                '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-DFX_FREESTANDING=1', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                '-mstrict-align', '-fno-stack-protector', '-fno-unwind-tables',
                '-fno-asynchronous-unwind-tables', '-ffunction-sections', '-fdata-sections',
            ]
        else:
            args = []
        run('clang', '--target=aarch64-none-elf', *args, *['-D' + value for value in defines],
            '-I', ROOT / 'include', '-I', ROOT / 'src', '-I', ROOT / 'src/platform/common',
            '-I', out, '-c', path, '-o', obj, timeout=timeout)
        inputs.append(obj)
    return inputs


def link_pie(out, name, objects, entry, *, flags=(), tail_rx='', timeout=180):
    script = out / f'{name}.ld'
    script.write_text(f'''ENTRY({entry})
SECTIONS {{
  . = 0x0;
  .blob : {{ KEEP(*(.fx_card_header)) }}
  .text : {{ *(.text*) }}
  .rodata : {{ *(.rodata*) *(.data.rel.ro*) *(.got*) }}
  {tail_rx}
  . = ALIGN(4096);
  __fx_pie_rx_end = .;
  .data : {{ *(.data*) }}
  . = ALIGN(4);
  __fx_pie_rw_file_end = .;
  .bss : {{ *(.bss*) *(COMMON) }}
  __fx_pie_mem_end = .;
  .dynamic : {{ *(.dynamic) }}
  .rela.dyn : {{ *(.rela.dyn) *(.rela.*) }}
  .dynsym : {{ *(.dynsym) }}
  .dynstr : {{ *(.dynstr) }}
  .hash : {{ *(.hash) }}
  .gnu.hash : {{ *(.gnu.hash) }}
  ASSERT(__fx_pie_mem_end <= {PIE_MAX_BYTES:#x}, "PIE image exceeds 16 MiB capacity")
  /DISCARD/ : {{ *(.comment) *(.eh_frame*) *(.note*) }}
}}
''', encoding='ascii')
    elf, response = out / f'{name}.elf', out / f'{name}.rsp'
    options = ('-m', 'aarch64elf', '-pie', '-Bsymbolic', '--gc-sections', '--no-undefined',
               '-z', 'nocopyreloc', '-z', 'norelro', '-T', script, *flags, *objects, '-o', elf)
    response.write_text('\n'.join('"' + (a.as_posix() if isinstance(a, Path) else a) + '"' for a in options),
                        encoding='utf-8')
    run('ld.lld', '@' + str(response), timeout=timeout)
    table = symbols(elf)
    pie = extract_pie_image(elf, table)
    if not 0 <= table[entry][0] < pie['rx_bytes']:
        raise ValueError(f'entry {entry} outside PIE RX region')
    return elf, pie, table


def _write_core_exports_asm(out: Path, export_rows: list[tuple[int, str]]) -> Path:
    lines = [
        '.section .data.rel.ro.fx_core_exports,"aw",%progbits',
        '.p2align 3',
        '.global fx_core_exports',
        'fx_core_exports:',
        *(f'.quad {h:#018x}, {n}' for h, n in export_rows),
        '.section .rodata.fx_core_export_count,"a",%progbits',
        '.p2align 2',
        '.global fx_core_export_count',
        'fx_core_export_count:',
        f'.word {len(export_rows)}',
    ]
    export_src = out / 'core_exports_table.S'
    export_src.write_text('\n'.join(lines) + '\n', encoding='ascii')
    return export_src


def build_core(destination, *, overwrite=False, timeout=180):
    out = new_output(destination, overwrite=overwrite)
    core_sources = (*SHARED, 'src/core_port.c', 'src/card_payload.c')
    objs = compile_pie_sources(out, 'main', core_sources, defines=(*FEATURES, 'FX_UNIVERSAL_CORE=1'), timeout=timeout)

    export_names = defined_object_functions(objs)
    export_rows = sorted(((symbol_hash64(n), n) for n in export_names), key=lambda r: r[0])
    for i in range(1, len(export_rows)):
        if export_rows[i][0] == export_rows[i - 1][0]:
            raise ValueError(f'64-bit Core export hash collision: {export_rows[i - 1][1]} vs {export_rows[i][1]}')

    export_src = _write_core_exports_asm(out, export_rows)
    export_obj = compile_pie_sources(out, 'exports', (export_src,), defines=(*FEATURES, 'FX_UNIVERSAL_CORE=1'), timeout=timeout)

    elf, pie, table = link_pie(
        out, 'main', (*objs, *export_obj), 'fx_universal_core_start',
        flags=('--undefined=fx_native_load_owner_metadata',),
        tail_rx='__fx_core_code_begin = 0; __fx_core_code_end = .;',
        timeout=timeout,
    )
    entry = table['fx_universal_core_start'][0]

    desc_addr, desc_size, _ = table['fx_core_abi_descriptor']
    if desc_size < 40 or (desc_size % 4) != 0 or desc_addr + desc_size > pie['rx_bytes']:
        raise ValueError('invalid fx_core_abi_descriptor in Core ELF')
    core_abi_sha = hashlib.sha256(PORT_ABI_TAG + pie['image'][desc_addr:desc_addr + desc_size]).hexdigest()

    (out / 'main.bin').write_bytes(pie['image'])
    payload = pack_pie(pie['image'], pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
                       pie['relocs'], entry)
    card = out / 'FENESTRA'
    card.mkdir()
    (card / 'BOOT.BIN').write_bytes(payload)

    exports = {name: f'{h:016x}' for h, name in export_rows}
    report = dict(
        abi=PORT_ABI, pie=True, core_sha256=sha(pie['image']), core_abi_sha256=core_abi_sha,
        core_bytes=len(pie['image']), boot_bytes=len(payload), rx_bytes=pie['rx_bytes'],
        rw_file_bytes=pie['rw_file_bytes'], rw_mem_bytes=pie['rw_mem_bytes'],
        total_mem_bytes=pie['total_mem_bytes'], reloc_count=len(pie['relocs']),
        export_count=len(exports), entry=entry, exports=exports,
    )
    (out / 'core.json').write_text(json.dumps(report, indent=2) + '\n', encoding='ascii')
    return {key: value for key, value in report.items() if key != 'exports'}


def read_core(out):
    core = json.loads((out / 'core.json').read_bytes())
    payload = (out / 'FENESTRA/BOOT.BIN').read_bytes()
    image = (out / 'main.bin').read_bytes()
    parsed = parse_header(payload)
    if (core['abi'] != PORT_ABI or not core.get('pie') or
        core['core_bytes'] != len(image) or core['core_sha256'] != sha(image) or
        not parsed['pie'] or parsed['entry_offset'] != core['entry'] or
        parsed['pie']['rx_bytes'] != core['rx_bytes'] or
        parsed['pie']['rw_file_bytes'] != core['rw_file_bytes'] or
        parsed['pie']['rw_mem_bytes'] != core['rw_mem_bytes'] or
        parsed['pie']['reloc_count'] != core['reloc_count']):
        raise ValueError('Core receipt and PIE boot image differ')
    table = symbols(out / 'main.elf')
    pie = extract_pie_image(out / 'main.elf', table)
    if sha(image) != sha(pie['image']) or core['entry'] != table['fx_universal_core_start'][0]:
        raise ValueError('Core ELF does not match main.bin')
    desc_addr, desc_size, _ = table['fx_core_abi_descriptor']
    if desc_size < 40 or (desc_size % 4) != 0 or desc_addr + desc_size > pie['rx_bytes']:
        raise ValueError('invalid fx_core_abi_descriptor in Core ELF')
    want_abi = hashlib.sha256(PORT_ABI_TAG + pie['image'][desc_addr:desc_addr + desc_size]).hexdigest()
    if core['core_abi_sha256'] != want_abi:
        raise ValueError('Core semantic ABI hash mismatch')
    for name, hex_hash in core['exports'].items():
        if name not in table or int(hex_hash, 16) != symbol_hash64(name) or not SAFE_SYMBOL.fullmatch(name):
            raise ValueError('Core export table integrity failure: ' + name)
    return core, payload


def native_link(target, firmware, out, *, timeout=180):
    desc = target_build_descriptor(target)
    run(sys.executable, '-B', ROOT / 'host' / desc['builder'], '--firmware', firmware, '--output-dir', out,
        '--card-port-inputs', '--timeout', str(timeout), timeout=max(180, timeout * 4))
    return json.loads((out / 'port-inputs.json').read_bytes())


def native_objects(out, plan):
    objects = []
    for row in plan['objects']:
        if row['source'] in SHARED:
            continue
        image = (out / row['name']).resolve(strict=True)
        if image.parent != out or image.suffix != '.o' or image in objects or sha(image.read_bytes()) != row['sha256']:
            raise ValueError('invalid or duplicate native link input')
        objects.append(image)
    if not objects or not all(LINK_ROOT.fullmatch(flag) for flag in plan['roots']):
        raise ValueError('invalid native linker roots')
    return objects


def original_flow_pie(instruction, label):
    """Relocate one displaced stock instruction for a PIE DDR Port (64-bit PC-relative literal jumps)."""
    site, kind, args = instruction.address, instruction.mnemonic, instruction.op_str
    next_addr = site + 4
    if kind == 'b':
        target = int(args.removeprefix('#'), 0)
        return [f'ldr x16,{label}_tgt', 'br x16', '.balign 8', f'{label}_tgt: .quad {target:#x}']
    if kind == 'bl':
        target = int(args.removeprefix('#'), 0)
        return [
            f'ldr x30,{label}_ret', f'ldr x16,{label}_tgt', 'br x16',
            '.balign 8', f'{label}_ret: .quad {next_addr:#x}', f'{label}_tgt: .quad {target:#x}',
        ]
    if kind == 'blr' and args not in ('x30', 'lr'):
        return [f'ldr x30,{label}_ret', f'br {args}', '.balign 8', f'{label}_ret: .quad {next_addr:#x}']
    if kind.startswith('b.') or kind in ('cbz', 'cbnz', 'tbz', 'tbnz'):
        prefix, _, target_str = args.rpartition('#')
        target = int(target_str, 0)
        return [
            f'{kind} {prefix}{label}_taken',
            f'ldr x16,{label}_ret', 'br x16',
            f'{label}_taken:',
            f'ldr x16,{label}_tgt', 'br x16',
            '.balign 8', f'{label}_ret: .quad {next_addr:#x}', f'{label}_tgt: .quad {target:#x}',
        ]
    if kind not in {'add', 'and', 'br', 'cmp', 'ldr', 'ldp', 'ldrb', 'lsl', 'lsr', 'mov', 'movk',
                    'orr', 'ret', 'sub', 'subs', 'str', 'stp', 'strb'} or (kind == 'ldr' and '[' not in args):
        raise ValueError(f'unsupported displaced instruction at {site:#x}: {kind}')
    return [
        f'.inst {int.from_bytes(instruction.bytes, "little"):#x}',
        f'ldr x16,{label}_ret', 'br x16', '.balign 8', f'{label}_ret: .quad {next_addr:#x}',
    ]


def _u32_le(hex_word: str) -> str:
    return hex(int.from_bytes(bytes.fromhex(hex_word), 'little'))


def _inspect_port_tables(plan, original):
    from inspect_nor_resource import verify_nor_resource
    from inspect_nor_cpu import merge_byte_ranges, verify_nor_cpu
    from inspect_nor_layout import decode_layout
    from inspect_card_format import inspect_card_format
    from inspect_nvm_guard import inspect_nvm_guard
    from displaced import SITES as DISPLACED_SITES
    target = plan['target']
    resource = verify_nor_resource(target, original)
    nor_cpu = verify_nor_cpu(target, original)
    card_fmt = inspect_card_format(target, original)
    nvm_guard = inspect_nvm_guard(target, original)
    nor_layout = decode_layout(original, TARGETS[target]['nor_layout_offset'], BASE)
    [code_end] = [row['mapped_end'] for row in nor_layout if row['name'] == 'SOLID']
    nor_end = nor_layout[-1]['mapped_end']
    displaced_16 = set(DISPLACED_SITES[target].values())
    extra_routes = [
        dict(site=resource['site'], symbol='fx_card_nor_pointer_gate', link=False, before=resource['before']),
        dict(site=resource['site2'], symbol='fx_card_nor_pointer_gate', link=False, before=resource['before2']),
        dict(site=resource['site3'], symbol='fx_card_nor_rom_pointer_gate', link=False, before=resource['before3']),
        dict(site=resource['copy_submit'], symbol='fx_card_nor_copy_submit_gate', link=False, before=resource['copy_submit_before']),
        dict(site=nor_cpu['callback_wrapper'], symbol='fx_card_nor_callback_gate', link=False, before=nor_cpu['callback_wrapper_before']),
        dict(site=nor_cpu['mmu_unmap'], symbol='fx_card_nor_mmu_unmap_gate', link=False, before=nor_cpu['mmu_unmap_before']),
        dict(site=nor_cpu['mmu_map'], symbol='fx_card_nor_mmu_map_gate', link=False, before=nor_cpu['mmu_map_before']),
        dict(site=nor_cpu['mmu_protect'], symbol='fx_card_nor_mmu_protect_gate', link=False, before=nor_cpu['mmu_protect_before']),
        dict(site=card_fmt['format_site'], symbol='fx_card_safe_format_gate', link=False, before=card_fmt['format_before']),
        dict(site=card_fmt['format_mbr_site'], symbol='fx_card_safe_format_mbr_gate', link=False, before=card_fmt['format_mbr_before']),
        dict(site=nvm_guard['write_schema_site'], symbol='fx_card_nvm_write_schema_gate', link=False, before=nvm_guard['write_schema_before']),
        dict(site=nvm_guard['read_schema_site'], symbol='fx_card_nvm_read_schema_gate', link=False, before=nvm_guard['read_schema_before']),
        dict(site=nvm_guard['write_block_site'], symbol='fx_card_nvm_write_block_gate', link=False, before=nvm_guard['write_block_before']),
        dict(site=nvm_guard['read_block_site'], symbol='fx_card_nvm_read_block_gate', link=False, before=nvm_guard['read_block_before']),
        dict(site=nvm_guard['erase_block_site'], symbol='fx_card_nvm_erase_block_gate', link=False, before=nvm_guard['erase_block_before']),
    ]
    routes = sorted([*plan['routes'], *extra_routes], key=lambda row: row['site'])
    route_ranges = [(row['site'], row['site'] + (16 if row['site'] in displaced_16 else 4)) for row in routes]
    resource_ranges = [
        (resource['getter'], resource['getter'] + 20), (resource['getter2'], resource['getter2'] + 0x44),
        (resource['inner'], resource['inner'] + 40), (resource['describe'], resource['describe'] + 128),
        (resource['describe_inner'], resource['describe_inner'] + 236), (resource['descriptor'], resource['descriptor'] + 56),
        (resource['group'], resource['group'] + 64), (resource['bank_select'], resource['bank_select'] + 128),
        (resource['copy_submit'], resource['copy_submit'] + 0x108), (resource['copy_xlate'], resource['copy_xlate'] + 0x80),
        (resource['copy_wait'], resource['copy_wait'] + 0x80), (resource['copy_event_wait'], resource['copy_event_wait'] + 0x40),
    ]
    protected = merge_byte_ranges([*nor_cpu['protected_ranges'], *resource_ranges, *route_ranges])
    return dict(
        target=target, resource=resource, nor_cpu=nor_cpu, card_fmt=card_fmt,
        nvm_guard=nvm_guard, code_end=code_end, nor_end=nor_end, routes=routes, protected=protected,
    )


def _remap_core_route_symbol(target: str, symbol: str) -> str:
    """Remap target-prefixed Core route entrypoints (<prefix>_<suffix>) -> fx_port_<suffix>."""
    from profile_registry import builder_specs
    prefix = builder_specs(ROOT)[target]['symbol_prefix']
    head = prefix if prefix.endswith('_') else f'{prefix}_'
    if symbol.startswith(head):
        suffix = symbol[len(head):]
        if suffix in CORE_ROUTE_SUFFIXES:
            return 'fx_port_' + suffix
    return symbol


def _write_card_port_specs_source(out, plan, info, route_count):
    target, card_fmt, nvm_guard, nor_cpu = info['target'], info['card_fmt'], info['nvm_guard'], info['nor_cpu']
    prof = TARGETS[target]
    port_cfg = prof['port']
    fns, tbls = prof['functions'], prof['tables']
    boot_drive = prof.get('boot_drive', 'A')
    ddr_min, ddr_max = prof.get('ddr_range', (0xa00000000, 0xa40000000))
    max_drive_index = prof.get('boot_max_drive_index', 7)
    alias_addr = prof.get('boot_alias_address')
    alias_expr = f'(uintptr_t)UINT64_C({alias_addr:#x})' if alias_addr is not None else '(uintptr_t)FX_BOOT_ALIAS_ADDRESS'
    _, drive_lookup, drive_status = prof['card_boot_hooks']
    media_dirs = [
        (boot_drive + d[1:]) if (len(d) >= 2 and d[1] == ':') else f'{boot_drive}:\\{d.lstrip(chr(92) + "/")}'
        for d in card_fmt['media_dirs']
    ]
    media_literals = ', '.join(json.dumps(d) for d in media_dirs)
    nvm_masks = ', '.join(f'UINT64_C({w:#018x})' for w in nvm_guard['masks'])
    replay_rows = ', '.join(f'{{{bid:#x}u, {sz:#x}u, (uintptr_t)UINT64_C({ram:#x})}}' for bid, ram, sz in nvm_guard['replay_blocks'])
    app_sha = ', '.join(str(b) for b in bytes.fromhex(plan['application_sha256']))
    ram_lo, ram_hi = nor_cpu['ram_range']
    tag6 = firmware_tag(plan['application_sha256'])
    src = f'''/* Pure-data FxCorePort v4 target spec tables (zero C functions, zero Core IAT imports). */
#include "fenestra_boot_control.h"
#include "fenestra_port_services.h"
#include "card_port_routes.h"

extern _Atomic uint32_t fx_card_port_phase;

const FxPortInstallSpec fx_card_port_install_spec = {{
    .routes = fx_card_port_routes,
    .route_count = {route_count}u,
    .max_drive_index = {max_drive_index}u,
    .phase_word = &fx_card_port_phase,
    .ddr_min = UINT64_C({ddr_min:#x}),
    .ddr_max = UINT64_C({ddr_max:#x}),
    .control_address = (uintptr_t)FX_BOOT_CONTROL_ADDRESS,
    .alias_address = {alias_expr},
    .alias_slot_address = (uintptr_t)FX_BOOT_ALIAS_SLOT_ADDRESS,
    .progress_address = (uintptr_t)FX_BOOT_PROGRESS_ADDRESS,
    .mmu_context = (uintptr_t)UINT64_C({tbls["rtos.mmu.context"][0]:#x}),
    .ctx_map = (uintptr_t)UINT64_C({fns["rtos.mmu.context.map"]:#x}),
    .ctx_unmap = (uintptr_t)UINT64_C({fns["rtos.mmu.context.unmap"]:#x}),
    .ctx_protect = (uintptr_t)UINT64_C({fns["rtos.mmu.context.protect"]:#x}),
    .ctx_attributes = (uintptr_t)UINT64_C({fns["rtos.mmu.context.attributes"]:#x}),
    .boot_map = (uintptr_t)UINT64_C({fns["rtos.mmu.map"]:#x}),
    .boot_unmap = (uintptr_t)UINT64_C({fns["rtos.mmu.unmap"]:#x}),
    .boot_attributes = (uintptr_t)UINT64_C({fns["rtos.mmu.attributes"]:#x}),
    .invalidate_all = (uintptr_t)UINT64_C({fns["rtos.mmu.invalidate-all"]:#x}),
    .drive_index = (uintptr_t)UINT64_C({drive_lookup:#x}),
    .drive_status = (uintptr_t)UINT64_C({drive_status:#x}),
    .heap_allocate = (uintptr_t)UINT64_C({port_cfg["HEAP_ALLOCATE"]:#x}),
    .heap_release = (uintptr_t)UINT64_C({port_cfg["HEAP_RELEASE"]:#x}),
    .task_delay = (uintptr_t)UINT64_C({port_cfg["TASK_DELAY"]:#x}),
    .boot_drive = (uint32_t)(uint8_t)'{boot_drive}',
    .reserved = 0u,
}};

static const char *const fx_card_port_sf_media_dirs[] = {{{media_literals}}};

const FxPortSafeFormatSpec fx_card_port_safe_format_spec = {{
    .allocate = (uintptr_t)UINT64_C({port_cfg["HEAP_ALLOCATE"]:#x}),
    .release = (uintptr_t)UINT64_C({port_cfg["HEAP_RELEASE"]:#x}),
    .dir_open = (uintptr_t)UINT64_C({port_cfg["CARD_DIR_OPEN"]:#x}),
    .dir_next = (uintptr_t)UINT64_C({port_cfg["CARD_DIR_NEXT"]:#x}),
    .dir_close = (uintptr_t)UINT64_C({port_cfg["CARD_DIR_CLOSE"]:#x}),
    .unlink = (uintptr_t)UINT64_C({port_cfg["CARD_UNLINK"]:#x}),
    .rmdir = (uintptr_t)UINT64_C({card_fmt["rmdir"]:#x}),
    .mkdir = (uintptr_t)UINT64_C({card_fmt["mkdir"]:#x}),
    .setattr = (uintptr_t)UINT64_C({card_fmt["setattr"]:#x}),
    .media_dirs = fx_card_port_sf_media_dirs,
    .media_dir_count = {len(media_dirs)}u,
    .boot_drive = (uint32_t)(uint8_t)'{boot_drive}',
}};

static const uint64_t fx_card_port_nvm_masks[] = {{{nvm_masks}}};
static const FxNvmReplaySpec fx_card_port_nvm_replay_specs[] = {{{replay_rows}}};

const FxPortNvmSpec fx_card_port_nvm_spec = {{
    .masks = fx_card_port_nvm_masks,
    .mask_words = {len(nvm_guard["masks"])}u,
    .replay_count = {len(nvm_guard["replay_blocks"])}u,
    .replay_specs = fx_card_port_nvm_replay_specs,
    .ram_lo = UINT64_C({ram_lo:#x}),
    .ram_hi = UINT64_C({ram_hi:#x}),
    .allocate = (uintptr_t)UINT64_C({port_cfg["HEAP_ALLOCATE"]:#x}),
    .release = (uintptr_t)UINT64_C({port_cfg["HEAP_RELEASE"]:#x}),
    .open = (uintptr_t)UINT64_C({port_cfg["CARD_OPEN"]:#x}),
    .read = (uintptr_t)UINT64_C({port_cfg["CARD_READ"]:#x}),
    .write = (uintptr_t)UINT64_C({port_cfg["CARD_WRITE"]:#x}),
    .close = (uintptr_t)UINT64_C({port_cfg["CARD_CLOSE"]:#x}),
    .unlink = (uintptr_t)UINT64_C({port_cfg["CARD_UNLINK"]:#x}),
    .mkdir = (uintptr_t)UINT64_C({card_fmt["mkdir"]:#x}),
    .task_delay = (uintptr_t)UINT64_C({port_cfg["TASK_DELAY"]:#x}),
    .boot_drive = (uint32_t)(uint8_t)'{boot_drive}',
    .tag6 = "{tag6}",
    .target_sha256 = {{{app_sha}}},
}};
'''
    specs_path = out / 'card_port_specs.c'
    specs_path.write_text(src, encoding='ascii')
    return specs_path


def _emit_port_routes_asm(target, routes, original, boot_site, decode):
    asm, rows, observed = [], [], set()
    max_site = BASE + (len(original) - 4 if original is not None else 0x8000000)
    for index, row in enumerate(routes):
        site, extension, link, before = (
            row['site'], _remap_core_route_symbol(target, row['symbol']), row['link'], bytes.fromhex(row['before'])
        )
        if (not SAFE_SYMBOL.fullmatch(extension) or type(link) is not bool or site % 4 or site in observed or
            not BASE <= site <= max_site or (ADDRESS <= site < RESERVATION_END) or
            (original is not None and before != original[site - BASE:site - BASE + 4])):
            raise ValueError('native route differs from the pinned application')
        observed.add(site)
        label = f'fx_card_port_gate_{index}'
        [instruction] = decode.disasm(before, site)
        if link and instruction.mnemonic != 'bl':
            raise ValueError(f'original native call differs at {site:#x}')
        asm.append(f'FX_CARD_ROUTE_GATE_PREFIX {label},{extension}')
        if site == boot_site:
            if link:
                raise ValueError('boot dispatch must be a tail branch')
            before = branch(site, LOADER)
            asm.append(f'FX_CARD_ROUTE_BOOT_FALLBACK {label},{LOADER:#x}')
        else:
            asm.extend(original_flow_pie(instruction, label))
        rows.append(f'FX_CARD_ROUTE_ROW {label},{site:#x},{int.from_bytes(before, "little"):#x},{int(link)}')
    return asm, rows


def make_port_source(out, plan, core, original, boot_site, info=None):
    from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
    decode = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    info = _inspect_port_tables(plan, original) if info is None else info
    target, routes = info['target'], info['routes']
    res, ncpu, fmt, nvm = info['resource'], info['nor_cpu'], info['card_fmt'], info['nvm_guard']
    fns, tbls = TARGETS[target]['functions'], TARGETS[target]['tables']
    [raw_dispatch] = [row['symbol'] for row in routes if row['site'] == boot_site]
    dispatch = _remap_core_route_symbol(target, raw_dispatch)
    ram_args = ','.join(hex(x) for x in (*res['copy_ram'], *res['copy_alt_ram']))
    cpu_ptrs = (
        f'{tbls["rtos.mmu.context"][0]:#x}', f'{ncpu["mmu_translate"]:#x}', f'{ncpu["mmu_attributes"]:#x}',
        'fx_card_nor_mmu_map_original', 'fx_card_nor_mmu_unmap_original', f'{ncpu["mmu_invalidate"]:#x}',
        f'{ncpu["spin_init"]:#x}', f'{ncpu["spin_try"]:#x}', f'{ncpu["spin_unlock"]:#x}',
        f'{ncpu["mutex"]:#x}', f'{ncpu["event"]:#x}', f'{ncpu["callback"]:#x}',
        f'{ncpu["mutex_lock"]:#x}', f'{ncpu["mutex_try_lock"]:#x}', f'{ncpu["mutex_unlock"]:#x}',
        f'{ncpu["post"]:#x}', f'{ncpu["clear"]:#x}', f'{ncpu["event_wait"]:#x}',
    )
    route_asm, rows = _emit_port_routes_asm(target, routes, original, boot_site, decode)
    asm = [
        '#include "port_card_gates.inc"',
        f'FX_CARD_PORT_HEADER_BEGIN {PORT_MAGIC:#x},{PORT_ABI},{HEADER.size}',
        '.byte ' + ','.join(str(v) for v in bytes.fromhex(plan['application_sha256'] + core['core_abi_sha256'])),
        f'FX_CARD_PORT_HEADER_TAIL {dispatch}',
        'FX_CARD_PORT_U64_ITEM fx_port_services',
        'FX_CARD_PORT_PHASE_AND_TEXT',
        f'FX_CARD_NOR_POINTER_GATE fx_card_nor_pointer_gate,{res["inner"]:#x}',
        f'FX_CARD_NOR_POINTER_GATE fx_card_nor_rom_pointer_gate,{res["getter2_rom"]:#x}',
        f'FX_CARD_NOR_COPY_SUBMIT_GATE {_u32_le(res["copy_submit_before"])},{res["copy_submit"] + 4:#x},'
        f'{fns["rtos.memory.allocate"]:#x},{fns["rtos.memory.release"]:#x},{ram_args},'
        f'{ncpu["code_begin"]:#x},{info["nor_end"]:#x},{res["copy_xlate"]:#x}',
        'FX_CARD_NOR_CALLBACK_GATE',
        *(f'FX_CARD_NOR_MMU_GATE {k},{_u32_le(ncpu[f"mmu_{k}_before"])},{ncpu[f"mmu_{k}"] + 4:#x}' for k in ('unmap', 'map', 'protect')),
        f'FX_CARD_SAFE_FORMAT_GATE fx_card_safe_format_gate,{_u32_le(fmt["format_before"])},{fmt["format_site"] + 4:#x}',
        f'FX_CARD_SAFE_FORMAT_GATE fx_card_safe_format_mbr_gate,{_u32_le(fmt["format_mbr_before"])},{fmt["format_mbr_site"] + 4:#x}',
        *(f'FX_CARD_NVM_WRITE_GATE fx_card_nvm_{k}_gate,{op},{_u32_le(nvm[f"{k}_before"])},{nvm[f"{k}_site"] + 4:#x}'
          for op, k in enumerate(('write_schema', 'write_block', 'erase_block'))),
        f'FX_CARD_NVM_READ_SCHEMA_GATE {_u32_le(nvm["read_schema_before"])},{nvm["read_schema_site"] + 4:#x}',
        f'FX_CARD_NVM_READ_BLOCK_GATE {_u32_le(nvm["read_block_before"])},{nvm["read_block_site"] + 4:#x}',
        'FX_CARD_NOR_CPU_PROTECTED_BEGIN',
        *(f'FX_CARD_NOR_CPU_PROTECTED_PAIR {a:#x},{b:#x}' for a, b in info['protected']),
        'FX_CARD_NOR_CPU_PROFILE_BEGIN',
        *(f'FX_CARD_PORT_U64_ITEM {p}' for p in cpu_ptrs),
        f'FX_CARD_NOR_CPU_PROFILE_END {ncpu["ram_range"][0]:#x},{ncpu["ram_range"][1]:#x},'
        f'{ncpu["code_begin"]:#x},{info["code_end"]:#x},{len(info["protected"])}',
        *route_asm, 'FX_CARD_ROUTE_TABLE_BEGIN', *rows,
    ]
    source = out / 'card_port.S'
    source.write_text('\n'.join(asm) + '\n', encoding='ascii')
    (out / 'card_port_routes.h').write_text(f'extern const FxPortRoute fx_card_port_routes[{len(rows)}];\n', encoding='ascii')
    return source, _write_card_port_specs_source(out, plan, info, len(rows)), dispatch, len(rows)


def build_port_iat_source(out, core_exports: dict, port_objects):
    """Build dynamic IAT + 12-byte call stubs for every Core function imported by this Port (SL-33)."""
    defined_in_port = set()
    for obj in port_objects:
        for line in run('llvm-nm', '--defined-only', obj).splitlines():
            parts = line.split()
            if len(parts) >= 3:
                defined_in_port.add(parts[-1])
    undef = undefined_symbols(port_objects) - defined_in_port
    # Symbols provided via linker --defsym or linker script stay excluded.
    needed = sorted(sym for sym in undef if sym in core_exports)
    lines = [
        '.section .rodata.fx_core_import_hashes,"a",%progbits', '.p2align 3',
        '.global fx_core_import_hashes', 'fx_core_import_hashes:',
    ]
    for sym in needed:
        lines.append(f'.quad 0x{core_exports[sym]}')
    lines.extend((
        '.section .bss.fx_core_iat,"aw",%nobits', '.p2align 3',
        '.global fx_core_iat', 'fx_core_iat:',
        f'.space {len(needed) * 8}',
        '.section .text.fx_core_iat_stubs,"ax",%progbits',
    ))
    for i, sym in enumerate(needed):
        off = i * 8
        lines.extend((
            '.p2align 2', f'.global {sym}', f'.type {sym},%function', f'{sym}:',
            f'adrp x16,fx_core_iat+{off}',
            f'ldr  x16,[x16,:lo12:(fx_core_iat+{off})]',
            'br   x16',
            f'.size {sym},.-{sym}',
        ))
    iat_src = out / 'port_core_iat.S'
    iat_src.write_text('\n'.join(lines) + '\n', encoding='ascii')
    return iat_src, needed


def build_port(target, firmware, core_dir, destination, *, overwrite=False, timeout=180):
    firmware = firmware.resolve(strict=True)
    profile, original = load(target, firmware)
    core, payload = read_core(core_dir.resolve(strict=True))
    out = new_output(destination, overwrite=overwrite)
    # Use the loader's exact original dispatch preimage and verified native ABI.
    site, _ = native_inputs(target, profile, original, out)
    native = out / 'native'
    plan = native_link(target, firmware, native, timeout=timeout)
    if (plan['target'] != target or plan['application_sha256'] != profile['sha256']
        or not 0 < len(plan['routes']) <= 256):
        raise ValueError('native link receipt differs from the requested target')
    objects = native_objects(native, plan)
    source, specs_source, dispatch, route_count = make_port_source(out, plan, core, original, site)
    port_c_objs = compile_pie_sources(
        out, 'port',
        (source, specs_source),
        defines=('FX_CARD_PORT_INPUTS=1',),
        timeout=timeout,
    )
    all_port_objs = [*port_c_objs, *objects]
    iat_src, imported_core_syms = build_port_iat_source(out, core['exports'], all_port_objs)
    iat_obj = compile_pie_sources(out, 'iat', (iat_src,), timeout=timeout)

    # Pass --undefined on IAT symbols and keep Port routes/entries alive.
    elf, pie, table = link_pie(
        out, 'port', (*all_port_objs, *iat_obj), 'fx_card_port_install',
        flags=(*plan['roots'], '--undefined=fx_core_import_hashes', '--undefined=fx_core_iat'),
        tail_rx='__fx_core_code_begin = 0; __fx_core_code_end = .; __fx_c110_code_end = .;',
        timeout=timeout,
    )

    from displaced import SITES as DISPLACED_SITES
    for sym_name, rom_addr in DISPLACED_SITES[target].items():
        if sym_name not in table:
            raise ValueError(f'missing displaced trampoline symbol {sym_name} in Port ELF')
        off = table[sym_name][0]
        if pie['image'][off:off + 16] != original[rom_addr - BASE:rom_addr - BASE + 16]:
            raise ValueError(f'displaced native instructions differ for {sym_name}')

    hashes_off = table['fx_core_import_hashes'][0] if imported_core_syms else 0
    iat_off = table['fx_core_iat'][0] if imported_core_syms else 0
    reloc_bytes = b''.join(struct.pack('<I', off) for off in pie['relocs'])
    patched = bytearray(pie['image']) + bytearray(reloc_bytes)
    # Stamp FxCorePort v4 PIE metadata fields at offset 80..112 before CRC-32!
    struct.pack_into(
        '<8I', patched, 80,
        pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
        len(pie['image']), len(pie['relocs']),
        len(imported_core_syms), hashes_off, iat_off,
    )
    port_crc = zlib.crc32(patched[16:], zlib.crc32(patched[:12])) & 0xffffffff
    struct.pack_into('<I', patched, 12, port_crc)
    image = bytes(patched)

    if len(image) > PORT_MAX_THIN_BYTES:
        raise ValueError(f'thin Port {target} size {len(image)} exceeds {PORT_MAX_THIN_BYTES} B ratchet')
    if len(imported_core_syms) > PORT_MAX_THIN_IMPORTS:
        raise ValueError(f'thin Port {target} Core imports {len(imported_core_syms)} exceed {PORT_MAX_THIN_IMPORTS} ratchet: {imported_core_syms}')

    entries = tuple(table[name][0] for name in ('fx_card_port_install', 'fx_card_port_attach', dispatch, 'fx_port_services'))
    expected = (
        PORT_MAGIC, PORT_ABI, HEADER.size, port_crc,
        bytes.fromhex(profile['sha256']), bytes.fromhex(core['core_abi_sha256']),
        pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
        len(pie['image']), len(pie['relocs']),
        len(imported_core_syms), hashes_off, iat_off,
        *entries,
    )
    if HEADER.unpack_from(image) != expected or any(
        pc % 4 or not HEADER.size <= pc <= pie['rx_bytes'] - 4 for pc in entries
    ):
        raise ValueError('linked Port v4 entry table or identity differs')
    for name in PROFILES:
        address, size, kind = table[name]
        # Under -fpie, const profiles with function pointers live in .data.rel.ro
        # (nm kind 'D') inside [0..rx_bytes), which protect_rx locks read-only.
        if kind.upper() not in ('R', 'D') or address % 8 or not size or address + size > pie['rx_bytes']:
            raise ValueError('invalid read-only Port profile ' + name)

    tag = firmware_tag(profile['sha256'])
    card = out / 'FENESTRA'
    boot_path = card / boot_filename(profile['sha256'])
    path = card / 'PORTS' / (port_target_tag(target, profile['sha256']) + '.BIN')
    path.parent.mkdir(parents=True)
    boot_path.write_bytes(payload)
    path.write_bytes(image)
    report = dict(
        target=target,
        firmware_tag=tag,
        port_abi=PORT_ABI,
        pie=True,
        core_sha256=core['core_sha256'],
        core_abi_sha256=core['core_abi_sha256'],
        boot_sha256=sha(payload),
        boot_file=boot_path.relative_to(out).as_posix(),
        application_sha256=profile['sha256'],
        port_sha256=sha(image),
        port_crc32=port_crc,
        port_bytes=len(image),
        port_rx_bytes=pie['rx_bytes'],
        port_rw_file_bytes=pie['rw_file_bytes'],
        port_rw_mem_bytes=pie['rw_mem_bytes'],
        port_total_mem_bytes=pie['total_mem_bytes'],
        port_reloc_count=len(pie['relocs']),
        port_core_imports=len(imported_core_syms),
        port_capacity=PIE_MAX_BYTES,
        port_file=path.relative_to(out).as_posix(),
        routes=route_count,
        veneer_island_bytes=route_count * 24,
        nor_pointer_redirect=True,
        nor_copy_redirect=True,
        nor_cpu_xip=True,
        nor_global_solid=True,
        safe_format_protection=True,
        nvm_persistence_guard=True,
        nvm_virtual_persistence=True,
    )
    (out / 'build.json').write_text(json.dumps(report, indent=2) + '\n', encoding='ascii')
    return report
