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
PORT_ABI = 2
R_AARCH64_RELATIVE = 1027
SAFE_SYMBOL = re.compile(SYMBOL)
SLOTS = sorted(
    re.findall(r'X\((fx_\w+),(?:(fx_\w+),\w+,)?(\d+)\)',
               (ROOT / 'include/fenestra_core_port.h').read_text(), re.M),
    key=lambda slot: int(slot[2]),
)
if [int(s[2]) for s in SLOTS] != list(range(len(SLOTS))):
    raise ValueError('FxCorePort import slots must be contiguous 0..N-1')
IMPORTS = tuple(name for name, _, _ in SLOTS)
# FxCorePort v2 (248 B): 4I + 32s + 32s + 8I + (3 + 14)Q
HEADER = struct.Struct(f'<4I32s32s8I{3 + len(IMPORTS)}Q')
PROFILES = {name for name, accessor, _ in SLOTS if accessor}
# Dead unbacked src/audio.c removed from Core SHARED (SL-22; kept in repo/SDK for modules).
SHARED = tuple('src/' + name for name in '''
    accounting.c binding_store.c capacity.c capture_profile.c card.c exec.c
    extensions.c extensions_native.c file_card.c hooks.c loader.c machine.c memory.c module.c module_bus.c
    module_load_buffer.c module_manager.c native_apps.c native_call.c
    native_call_a64.S native_display.c native_editor.c native_font.c
    native_hook_pages.c native_linux.c native_menu.c native_mmu_engine.c native_modules.c
    native_ptp.c native_resources.c native_rtos.c native_rtos_monitor.c native_scene.c
    native_tasks.c native_text.c native_title.c native_ui.c native_ui_callbacks.c
    native_ui_dispatch.c native_ui_editor.c native_ui_pager.c native_ui_reader.c
    native_ui_routes.c native_vg_call.S native_visibility.c nvm_virtual.c observation.c overlay.c
    overlay_bulk.c overlay_file.c overlay_ranges.c overlay_service.c nor.c native_nor.c
    nor_redirect.c native_nor_redirect.c nor_cpu.c native_nor_cpu.c platform.c ptp.c
    ptp_device_info.c records.c resident.c resident_native.c runtime.c scene.c services.c sha256.c slot_pool.c
    startup.c startup_files.c stream.c tasks.c text_fit.c text_page.c text_regions.c
    transfers.c ui_dispatch.c ui_document.c video_configuration.c worker_wait.c
'''.split())
FEATURES = ('FX_PLATFORM_PROFILE=1', 'FX_NATIVE_SCENE=1', 'FX_NATIVE_TASKS=1', 'FX_NATIVE_UI_INPUT=1')
HOT_CORE_SOURCES = frozenset({
    'src/memory.c', 'src/sha256.c', 'src/native_nor_redirect.c', 'src/scene.c',
})
CORE_INTERNAL_SKIP = frozenset({
    *IMPORTS,
    'fx_universal_core_start',
    'fx_core_exports',
    'fx_core_export_count',
    'fx_core_abi_descriptor',
    'fx_active_port',
    'fx_core_port_display',
    'fx_core_port_linux',
    'fx_core_port_ptp',
    'fx_core_port_rtos',
    'fx_core_port_ui',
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
                if name not in CORE_INTERNAL_SKIP and SAFE_SYMBOL.fullmatch(name):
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
            '-I', ROOT / 'include', '-I', ROOT / 'src', '-I', out, '-c', path, '-o', obj, timeout=timeout)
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


def build_core(destination, *, overwrite=False, timeout=180):
    out = new_output(destination, overwrite=overwrite)
    core_sources = (*SHARED, 'src/core_port.c', 'src/core_port_imports.S', 'src/card_payload.c')
    objs = compile_pie_sources(out, 'main', core_sources, defines=(*FEATURES, 'FX_UNIVERSAL_CORE=1'), timeout=timeout)

    # Collect all Core exported functions and build sorted (hash64, addr) table (SL-33).
    export_names = defined_object_functions(objs)
    export_rows = sorted(((symbol_hash64(n), n) for n in export_names), key=lambda r: r[0])
    for i in range(1, len(export_rows)):
        if export_rows[i][0] == export_rows[i - 1][0]:
            raise ValueError(f'64-bit Core export hash collision: {export_rows[i - 1][1]} vs {export_rows[i][1]}')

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
    export_obj = compile_pie_sources(out, 'exports', (export_src,), defines=(*FEATURES, 'FX_UNIVERSAL_CORE=1'), timeout=timeout)

    elf, pie, table = link_pie(out, 'main', (*objs, *export_obj), 'fx_universal_core_start', timeout=timeout)
    entry = table['fx_universal_core_start'][0]

    # Compute canonical semantic Core<->Port ABI SHA-256 directly from Core's compiled descriptor (SL-33).
    desc_addr, desc_size, _ = table['fx_core_abi_descriptor']
    if desc_size < 40 or (desc_size % 4) != 0 or desc_addr + desc_size > pie['rx_bytes']:
        raise ValueError('invalid fx_core_abi_descriptor in Core ELF')
    desc_bytes = pie['image'][desc_addr:desc_addr + desc_size]
    core_abi_sha = hashlib.sha256(b'FXPORT-ABI-v2:' + desc_bytes).hexdigest()

    (out / 'main.bin').write_bytes(pie['image'])
    payload = pack_pie(pie['image'], pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
                       pie['relocs'], entry)
    card = out / 'FENESTRA'
    card.mkdir()
    (card / 'BOOT.BIN').write_bytes(payload)

    exports = {name: f'{h:016x}' for h, name in export_rows}
    report = dict(
        abi=PORT_ABI,
        pie=True,
        core_sha256=sha(pie['image']),
        core_abi_sha256=core_abi_sha,
        core_bytes=len(pie['image']),
        boot_bytes=len(payload),
        rx_bytes=pie['rx_bytes'],
        rw_file_bytes=pie['rw_file_bytes'],
        rw_mem_bytes=pie['rw_mem_bytes'],
        total_mem_bytes=pie['total_mem_bytes'],
        reloc_count=len(pie['relocs']),
        export_count=len(exports),
        entry=entry,
        exports=exports,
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
    want_abi = hashlib.sha256(b'FXPORT-ABI-v2:' + pie['image'][desc_addr:desc_addr + desc_size]).hexdigest()
    if core['core_abi_sha256'] != want_abi:
        raise ValueError('Core semantic ABI hash mismatch')
    for name, hex_hash in core['exports'].items():
        if name not in table or int(hex_hash, 16) != symbol_hash64(name) or not SAFE_SYMBOL.fullmatch(name):
            raise ValueError('Core export table integrity failure: ' + name)
    return core, payload


def native_link(target, firmware, out, *, native_capture=True, sensor_trace=False, event_trace=False, timeout=180):
    desc = target_build_descriptor(target)
    features = []
    if desc['supports_native_capture'] and native_capture:
        features.append('--native-capture')
    if desc['supports_trace_hooks']:
        if sensor_trace:
            features.append('--sensor-trace')
        if event_trace:
            features.append('--event-trace')
    run(sys.executable, '-B', ROOT / 'host' / desc['builder'], '--firmware', firmware, '--output-dir', out,
        '--card-port-inputs', '--timeout', str(timeout), *features, timeout=max(180, timeout * 4))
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


def make_port_source(out, plan, core, original, boot_site):
    from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
    from inspect_nor_resource import verify_nor_resource
    from inspect_nor_cpu import merge_byte_ranges, verify_nor_cpu
    from inspect_nor_layout import decode_layout
    from inspect_card_format import inspect_card_format
    from inspect_nvm_guard import inspect_nvm_guard
    from displaced import SITES as DISPLACED_SITES
    decode = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    routes = plan['routes']
    target = plan['target']
    resource = verify_nor_resource(target, original)
    nor_cpu = verify_nor_cpu(target, original)
    card_fmt = inspect_card_format(target, original)
    nvm_guard = inspect_nvm_guard(target, original)
    nor_layout = decode_layout(original, TARGETS[target]['nor_layout_offset'], BASE)
    [code_end] = [row['mapped_end'] for row in nor_layout if row['name'] == 'SOLID']
    nor_end = nor_layout[-1]['mapped_end']
    desc = target_build_descriptor(target)
    displaced_16 = set(DISPLACED_SITES[target].values())
    if desc['capture_trampolines_module']:
        import importlib
        cap_mod = importlib.import_module(desc['capture_trampolines_module'])
        displaced_16.update(addr for addr, _ in (*cap_mod.HOOKS.values(), *cap_mod.RUNTIME_HOOKS.values()))
    functions = TARGETS[target]['functions']
    tables = TARGETS[target]['tables']
    routes = [
        *routes,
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
    routes.sort(key=lambda row: row['site'])
    [dispatch] = [row['symbol'] for row in routes if row['site'] == boot_site]

    # FxCorePort v2 header (248 B) at offset 0 of RX; PIE metadata fields (+80..+112)
    # are patched post-link before stamping IEEE CRC-32 at +12.
    assembly = [
        '.section .fx_card_header,"aw",%progbits', '.p2align 3',
        f'.word {PORT_MAGIC:#x},{PORT_ABI},{HEADER.size},0',
        '.byte ' + ','.join(str(v) for v in bytes.fromhex(plan['application_sha256'] + core['core_abi_sha256'])),
        '.word 0,0,0,0,0,0,0,0',
        f'.quad fx_card_port_install,fx_card_port_attach,{dispatch}',
        '.quad ' + ','.join(IMPORTS),
        '.section .data.fx_card_port_phase,"aw",%progbits', '.p2align 2',
        '.global fx_card_port_phase', 'fx_card_port_phase:', '.word 0',
        '.section .text.card_port_routes,"ax",%progbits',
    ]
    rows = []

    for gate_name, target_addr in (
        ('fx_card_nor_pointer_gate', resource['inner']),
        ('fx_card_nor_rom_pointer_gate', resource['getter2_rom']),
    ):
        assembly.extend((
            '.p2align 2', f'.global {gate_name}', f'{gate_name}:',
            'stp x19,x30,[sp,#-16]!', 'mov w19,w0',
            f'ldr x16,.L_{gate_name}_reader', 'blr x16',
            'sub sp,sp,#160',
        ))
        for register in range(1, 19, 2):
            assembly.append(f'stp x{register},x{register + 1},[sp,#{(register - 1) * 8}]')
        assembly.extend((
            'mrs x16,nzcv', 'str x16,[sp,#144]',
            'mov x1,x0', 'mov w0,w19', 'bl fx_native_nor_redirect_pointer',
            'ldr x16,[sp,#144]', 'msr nzcv,x16',
        ))
        for register in range(1, 19, 2):
            assembly.append(f'ldp x{register},x{register + 1},[sp,#{(register - 1) * 8}]')
        assembly.extend((
            'add sp,sp,#160', 'ldp x19,x30,[sp],#16', 'ret',
            '.balign 8', f'.L_{gate_name}_reader: .quad {target_addr:#x}',
        ))

    ram_quads = ','.join(hex(x) for x in (*resource['copy_ram'], *resource['copy_alt_ram']))
    assembly.extend((
        '.p2align 2', '.global fx_card_nor_copy_submit_gate', 'fx_card_nor_copy_submit_gate:',
        'adrp x5,fx_card_nor_copy_submit_profile', 'add x5,x5,:lo12:fx_card_nor_copy_submit_profile',
        'b fx_native_nor_copy_submit',
        '.p2align 2', 'fx_card_nor_copy_submit_original:',
        f'.inst {int.from_bytes(bytes.fromhex(resource["copy_submit_before"]), "little"):#x}',
        'ldr x16,.L_copy_submit_tail', 'br x16',
        '.balign 8', f'.L_copy_submit_tail: .quad {resource["copy_submit"] + 4:#x}',
        '.section .data.rel.ro.card_nor_copy,"aw",%progbits', '.p2align 3',
        'fx_card_nor_copy_submit_profile:',
        f'.quad fx_card_nor_copy_submit_original,{functions["rtos.memory.allocate"]:#x},{functions["rtos.memory.release"]:#x},fx_native_nor_source,fx_native_nor_destination',
        f'.quad {ram_quads},{nor_cpu["code_begin"]:#x},{nor_end:#x},{resource["copy_xlate"]:#x}',
        '.section .text.card_port_routes,"ax",%progbits',
    ))
    assembly.extend((
        '.p2align 2', '.global fx_card_nor_callback_gate', 'fx_card_nor_callback_gate:',
        'adrp x1,fx_card_nor_cpu_profile', 'add x1,x1,:lo12:fx_card_nor_cpu_profile',
        'b fx_native_nor_callback_wrapper',
    ))
    for kind, site_addr, before_hex in (
        ('unmap', nor_cpu['mmu_unmap'], nor_cpu['mmu_unmap_before']),
        ('map', nor_cpu['mmu_map'], nor_cpu['mmu_map_before']),
        ('protect', nor_cpu['mmu_protect'], nor_cpu['mmu_protect_before']),
    ):
        gate = f'fx_card_nor_mmu_{kind}_gate'
        orig = f'fx_card_nor_mmu_{kind}_original'
        assembly.extend((
            '.p2align 2', f'.global {gate}', f'{gate}:',
            'stp x29,x30,[sp,#-96]!', 'stp x19,x20,[sp,#16]',
            'stp x0,x1,[sp,#32]', 'stp x2,x3,[sp,#48]', 'stp x4,x5,[sp,#64]', 'stp x6,x7,[sp,#80]',
            'mov x1,x0', 'adrp x0,fx_card_nor_cpu_profile', 'add x0,x0,:lo12:fx_card_nor_cpu_profile',
            'bl fx_native_nor_mmu_enter', 'mov x19,x0',
            f'tbnz x19,#63,{gate}_fail',
            'ldp x0,x1,[sp,#32]', 'ldp x2,x3,[sp,#48]', 'ldp x4,x5,[sp,#64]', 'ldp x6,x7,[sp,#80]',
            f'bl {orig}', 'mov x20,x0',
            'mov x0,x19', 'adrp x1,fx_card_nor_cpu_profile', 'add x1,x1,:lo12:fx_card_nor_cpu_profile',
            'ldr x2,[sp,#32]', 'bl fx_native_nor_mmu_leave',
            'cmp x0,#0', 'csel x0,x20,x0,eq',
            'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#96', 'ret',
            f'{gate}_fail:',
            'mov x0,x19', 'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#96', 'ret',
            '.p2align 2', f'{orig}:',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex), "little"):#x}',
            f'ldr x16,.L_{orig}_tail', 'br x16',
            '.balign 8', f'.L_{orig}_tail: .quad {site_addr + 4:#x}',
        ))
    for gate, site_addr, before_hex in (
        ('fx_card_safe_format_gate', card_fmt['format_site'], card_fmt['format_before']),
        ('fx_card_safe_format_mbr_gate', card_fmt['format_mbr_site'], card_fmt['format_mbr_before']),
    ):
        assembly.extend((
            '.p2align 2', f'.global {gate}', f'{gate}:',
            'stp x29,x30,[sp,#-96]!',
            'stp x0,x1,[sp,#16]', 'stp x2,x3,[sp,#32]', 'stp x4,x5,[sp,#48]', 'stp x6,x7,[sp,#64]',
            'str wzr,[sp,#80]', 'add x1,sp,#80',
            'bl fx_card_port_safe_format',
            f'cbz w0,{gate}_pass',
            'ldr w0,[sp,#80]', 'ldp x29,x30,[sp],#96', 'ret',
            f'{gate}_pass:',
            'ldp x0,x1,[sp,#16]', 'ldp x2,x3,[sp,#32]', 'ldp x4,x5,[sp,#48]', 'ldp x6,x7,[sp,#64]',
            'ldp x29,x30,[sp],#96',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex), "little"):#x}',
            f'ldr x16,.L_{gate}_tail', 'br x16',
            '.balign 8', f'.L_{gate}_tail: .quad {site_addr + 4:#x}',
        ))
    port_cfg = TARGETS[target]['port']
    boot_drive = TARGETS[target].get('boot_drive', 'A')
    media_dirs = [
        (boot_drive + d[1:]) if (len(d) >= 2 and d[1] == ':') else f'{boot_drive}:\\{d.lstrip(chr(92) + "/")}'
        for d in card_fmt['media_dirs']
    ]
    media_literals = ','.join(json.dumps(d) for d in media_dirs)
    (out / 'card_safe_format_port.c').write_text(
        '#include "fenestra_safe_format.h"\n'
        'extern int fx_port_safe_format_enabled(void);\n'
        f'static const char *const fx_port_media_dirs[] = {{{media_literals}}};\n'
        'static const FxSafeFormatIO fx_port_safe_format_io = {\n'
        '    .enabled = fx_port_safe_format_enabled,\n'
        f'    .allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)UINT64_C({port_cfg["HEAP_ALLOCATE"]:#x}),\n'
        f'    .release = (void (*)(void *))(uintptr_t)UINT64_C({port_cfg["HEAP_RELEASE"]:#x}),\n'
        f'    .dir_open = (uint32_t (*)(const char *, int32_t *))(uintptr_t)UINT64_C({port_cfg["CARD_DIR_OPEN"]:#x}),\n'
        f'    .dir_next = (uint32_t (*)(int32_t, void *))(uintptr_t)UINT64_C({port_cfg["CARD_DIR_NEXT"]:#x}),\n'
        f'    .dir_close = (uint32_t (*)(int32_t))(uintptr_t)UINT64_C({port_cfg["CARD_DIR_CLOSE"]:#x}),\n'
        f'    .unlink = (uint32_t (*)(const char *))(uintptr_t)UINT64_C({port_cfg["CARD_UNLINK"]:#x}),\n'
        f'    .rmdir = (uint32_t (*)(const char *))(uintptr_t)UINT64_C({card_fmt["rmdir"]:#x}),\n'
        f'    .mkdir = (uint32_t (*)(const char *))(uintptr_t)UINT64_C({card_fmt["mkdir"]:#x}),\n'
        f'    .setattr = (uint32_t (*)(const char *, uint32_t))(uintptr_t)UINT64_C({card_fmt["setattr"]:#x}),\n'
        '    .media_dirs = fx_port_media_dirs,\n'
        f'    .media_dir_count = {len(media_dirs)}u,\n'
        f"    .boot_drive = '{boot_drive}',\n"
        '};\n'
        'int fx_card_port_safe_format(const char *drive, uint32_t *status_out) {\n'
        '    return fx_safe_format_handle(&fx_port_safe_format_io, drive, status_out);\n'
        '}\n',
        encoding='ascii',
    )
    for gate, handler, site_addr, before_hex in (
        ('fx_card_nvm_write_schema_gate', 'fx_card_port_nvm_write_schema', nvm_guard['write_schema_site'], nvm_guard['write_schema_before']),
        ('fx_card_nvm_write_block_gate', 'fx_card_port_nvm_write_block', nvm_guard['write_block_site'], nvm_guard['write_block_before']),
        ('fx_card_nvm_erase_block_gate', 'fx_card_port_nvm_erase_block', nvm_guard['erase_block_site'], nvm_guard['erase_block_before']),
    ):
        assembly.extend((
            '.p2align 2', f'.global {gate}', f'{gate}:',
            'stp x29,x30,[sp,#-80]!',
            'stp x0,x1,[sp,#16]', 'stp x2,x3,[sp,#32]', 'stp x4,x5,[sp,#48]', 'stp x6,x7,[sp,#64]',
            f'bl {handler}',
            f'cbz w0,{gate}_pass',
            'mov w0,#1', 'ldp x29,x30,[sp],#80', 'ret',
            f'{gate}_pass:',
            'ldp x0,x1,[sp,#16]', 'ldp x2,x3,[sp,#32]', 'ldp x4,x5,[sp,#48]', 'ldp x6,x7,[sp,#64]',
            'ldp x29,x30,[sp],#80',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex), "little"):#x}',
            f'ldr x16,.L_{gate}_tail', 'br x16',
            '.balign 8', f'.L_{gate}_tail: .quad {site_addr + 4:#x}',
        ))
    assembly.extend((
        '.p2align 2', '.global fx_card_nvm_read_schema_gate', 'fx_card_nvm_read_schema_gate:',
        'stp x29,x30,[sp,#-96]!',
        'stp x19,x20,[sp,#16]',
        'stp x0,x1,[sp,#32]', 'stp x2,x3,[sp,#48]', 'stp x4,x5,[sp,#64]', 'stp x6,x7,[sp,#80]',
        'bl fx_card_port_nvm_read_pre',
        'cbnz w0,fx_card_nvm_read_schema_erased',
        'ldp x0,x1,[sp,#32]', 'ldp x2,x3,[sp,#48]', 'ldp x4,x5,[sp,#64]', 'ldp x6,x7,[sp,#80]',
        'mov w19,w0', 'mov x20,x1',
        'bl fx_card_nvm_read_schema_original',
        'mov w2,w0', 'mov w0,w19', 'mov x1,x20',
        'bl fx_card_port_nvm_read_schema_post',
        'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#96', 'ret',
        'fx_card_nvm_read_schema_erased:',
        'mov w0,#0', 'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#96', 'ret',
        '.p2align 2', 'fx_card_nvm_read_schema_original:',
        f'.inst {int.from_bytes(bytes.fromhex(nvm_guard["read_schema_before"]), "little"):#x}',
        'ldr x16,.L_fx_card_nvm_read_schema_tail', 'br x16',
        '.balign 8', f'.L_fx_card_nvm_read_schema_tail: .quad {nvm_guard["read_schema_site"] + 4:#x}',
        '.p2align 2', '.global fx_card_nvm_read_block_gate', 'fx_card_nvm_read_block_gate:',
        'stp x29,x30,[sp,#-112]!',
        'stp x19,x20,[sp,#16]', 'stp x21,x22,[sp,#32]',
        'stp x0,x1,[sp,#48]', 'stp x2,x3,[sp,#64]', 'stp x4,x5,[sp,#80]', 'stp x6,x7,[sp,#96]',
        'bl fx_card_port_nvm_read_pre',
        'cbnz w0,fx_card_nvm_read_block_erased',
        'ldp x0,x1,[sp,#48]', 'ldp x2,x3,[sp,#64]', 'ldp x4,x5,[sp,#80]', 'ldp x6,x7,[sp,#96]',
        'mov w19,w0', 'mov x20,x1', 'mov w21,w2',
        'bl fx_card_nvm_read_block_original',
        'mov w3,w0', 'mov w0,w19', 'mov x1,x20', 'mov w2,w21',
        'bl fx_card_port_nvm_read_block_post',
        'ldp x21,x22,[sp,#32]', 'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#112', 'ret',
        'fx_card_nvm_read_block_erased:',
        'mov w0,#0', 'ldp x21,x22,[sp,#32]', 'ldp x19,x20,[sp,#16]', 'ldp x29,x30,[sp],#112', 'ret',
        '.p2align 2', 'fx_card_nvm_read_block_original:',
        f'.inst {int.from_bytes(bytes.fromhex(nvm_guard["read_block_before"]), "little"):#x}',
        'ldr x16,.L_fx_card_nvm_read_block_tail', 'br x16',
        '.balign 8', f'.L_fx_card_nvm_read_block_tail: .quad {nvm_guard["read_block_site"] + 4:#x}',
    ))
    nvm_mask_literals = ', '.join(f'UINT64_C({w:#018x})' for w in nvm_guard['masks'])
    replay_rows = ',\n    '.join(
        f'{{{bid:#x}u, {sz:#x}u, (uintptr_t)UINT64_C({ram:#x})}}'
        for bid, ram, sz in nvm_guard['replay_blocks']
    )
    app_sha_bytes = ', '.join(str(b) for b in bytes.fromhex(plan['application_sha256']))
    nvm_tag6 = firmware_tag(plan['application_sha256'])
    ram_lo, ram_hi = nor_cpu['ram_range']
    (out / 'card_nvm_guard_port.c').write_text(
        '#include "fenestra_nvm_guard.h"\n'
        '#include "fenestra_nvm_virtual.h"\n'
        '#include "native_translation_impl.h"\n'
        'static const uint64_t fx_port_nvm_guard_masks[] = {' + nvm_mask_literals + '};\n'
        'static const FxNvmGuard fx_port_nvm_guard = {\n'
        '    .active = fx_port_nvm_guard_active,\n'
        '    .masks = fx_port_nvm_guard_masks,\n'
        f'    .mask_words = {len(nvm_guard["masks"])}u,\n'
        '    .fail_closed_above = 0u,\n'
        '};\n'
        'static const FxNvmReplaySpec fx_port_nvm_replay_specs[] = {\n'
        f'    {replay_rows}\n'
        '};\n'
        'static FxNvmVirtualStore fx_port_nvm_store;\n'
        'static uint64_t fx_port_nvm_now_ms(void) {\n'
        '    uint64_t ticks = 0u, freq = 0u;\n'
        '    __asm__ volatile("isb; mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=&r"(ticks), "=r"(freq));\n'
        '    if (!freq || freq > UINT64_MAX / 1000u) return 0u;\n'
        '    return (ticks / freq) * 1000u + ((ticks % freq) * 1000u) / freq;\n'
        '}\n'
        'static int fx_port_nvm_ram_writable(uintptr_t addr, uint32_t bytes) {\n'
        '    if (!addr || !bytes || addr > UINTPTR_MAX - bytes) return 0;\n'
        '    for (uint64_t at = (uint64_t)addr; at < (uint64_t)addr + bytes; ) {\n'
        '        uint64_t par = fx_translation_probe((uintptr_t)at, FX_TRANSLATE_EL1_WRITE);\n'
        '        uint64_t pa = par & UINT64_C(0x0000fffffffff000);\n'
        f'        if ((par & 1u) || pa < UINT64_C({ram_lo:#x}) || pa >= UINT64_C({ram_hi:#x})) return 0;\n'
        '        uint64_t step = 4096u - (at & 4095u);\n'
        '        if (step > ((uint64_t)addr + bytes) - at) step = ((uint64_t)addr + bytes) - at;\n'
        '        at += step;\n'
        '    }\n'
        '    return 1;\n'
        '}\n'
        'static const FxNvmVirtualIO fx_port_nvm_io = {\n'
        f'    .allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)UINT64_C({port_cfg["HEAP_ALLOCATE"]:#x}),\n'
        f'    .release = (void (*)(void *))(uintptr_t)UINT64_C({port_cfg["HEAP_RELEASE"]:#x}),\n'
        f'    .open = (int32_t (*)(const char *, uint32_t, uint32_t))(uintptr_t)UINT64_C({port_cfg["CARD_OPEN"]:#x}),\n'
        f'    .read = (uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))(uintptr_t)UINT64_C({port_cfg["CARD_READ"]:#x}),\n'
        f'    .write = (uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *))(uintptr_t)UINT64_C({port_cfg["CARD_WRITE"]:#x}),\n'
        f'    .close = (uint32_t (*)(int32_t))(uintptr_t)UINT64_C({port_cfg["CARD_CLOSE"]:#x}),\n'
        f'    .unlink = (uint32_t (*)(const char *))(uintptr_t)UINT64_C({port_cfg["CARD_UNLINK"]:#x}),\n'
        f'    .mkdir = (uint32_t (*)(const char *))(uintptr_t)UINT64_C({card_fmt["mkdir"]:#x}),\n'
        '    .now_ms = fx_port_nvm_now_ms,\n'
        '    .ram_writable = fx_port_nvm_ram_writable,\n'
        f"    .drive = '{boot_drive}',\n"
        f'    .tag6 = "{nvm_tag6}",\n'
        f'    .target_sha256 = {{{app_sha_bytes}}},\n'
        '};\n'
        'int fx_card_port_nvm_on_latch(void) {\n'
        '    uint32_t spec_n = (uint32_t)(sizeof(fx_port_nvm_replay_specs) / sizeof(fx_port_nvm_replay_specs[0]));\n'
        '    FxResult r = fx_nvm_virtual_activate(&fx_port_nvm_store, &fx_port_nvm_io, fx_port_nvm_replay_specs, spec_n);\n'
        f'    int32_t (*delay_fn)(uint32_t) = (int32_t (*)(uint32_t))(uintptr_t)UINT64_C({port_cfg["TASK_DELAY"]:#x});\n'
        '    for (uint32_t wait = 0u; r == FX_BUSY && wait < 5000u; ++wait) {\n'
        '        (void)delay_fn(1u);\n'
        '        r = fx_nvm_virtual_activate(&fx_port_nvm_store, &fx_port_nvm_io, fx_port_nvm_replay_specs, spec_n);\n'
        '    }\n'
        '    return (int)r;\n'
        '}\n'
        'int fx_card_port_nvm_poll(uint64_t now_ms, int force_all) {\n'
        '    if (!now_ms && !force_all) now_ms = fx_port_nvm_now_ms();\n'
        '    return (int)fx_nvm_virtual_poll_flush(&fx_port_nvm_store, now_ms, force_all);\n'
        '}\n'
        'int fx_card_port_nvm_clear(void) {\n'
        '    return (int)fx_nvm_virtual_clear(&fx_port_nvm_store,\n'
        '        fx_port_nvm_replay_specs, (uint32_t)(sizeof(fx_port_nvm_replay_specs) / sizeof(fx_port_nvm_replay_specs[0])));\n'
        '}\n'
        'uint32_t fx_card_port_nvm_status(int clearing) {\n'
        '    return fx_nvm_virtual_status(&fx_port_nvm_store, fx_port_nvm_guard_active(), clearing);\n'
        '}\n'
        'int fx_card_port_nvm_should_block(uint32_t block_id) {\n'
        '    return fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id);\n'
        '}\n'
        'int fx_card_port_nvm_write_schema(uint32_t block_id, const void *desc) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;\n'
        '    if (desc) {\n'
        '        const void *buf = *(const void *const *)desc;\n'
        '        uint32_t bytes = *(const uint32_t *)((const uint8_t *)desc + 8u);\n'
        '        (void)fx_nvm_virtual_write(&fx_port_nvm_store, block_id, buf, bytes);\n'
        '    }\n'
        '    return 1;\n'
        '}\n'
        'int fx_card_port_nvm_write_block(uint32_t block_id, const void *buf, uint32_t bytes) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;\n'
        '    (void)fx_nvm_virtual_write(&fx_port_nvm_store, block_id, buf, bytes);\n'
        '    return 1;\n'
        '}\n'
        'int fx_card_port_nvm_erase_block(uint32_t block_id) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;\n'
        '    (void)fx_nvm_virtual_erase(&fx_port_nvm_store, block_id);\n'
        '    return 1;\n'
        '}\n'
        'int fx_card_port_nvm_read_pre(uint32_t block_id) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id)) return 0;\n'
        '    return fx_nvm_virtual_is_erased(&fx_port_nvm_store, block_id);\n'
        '}\n'
        'uint32_t fx_card_port_nvm_read_schema_post(uint32_t block_id, void *desc, uint32_t orig_res) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id) || !desc) return orig_res;\n'
        '    void *buf = *(void *const *)desc;\n'
        '    uint32_t bytes = *(const uint32_t *)((const uint8_t *)desc + 8u);\n'
        '    return fx_nvm_virtual_read(&fx_port_nvm_store, block_id, buf, bytes) ? 1u : orig_res;\n'
        '}\n'
        'uint32_t fx_card_port_nvm_read_block_post(uint32_t block_id, void *buf, uint32_t bytes, uint32_t orig_res) {\n'
        '    if (!fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id) || !buf) return orig_res;\n'
        '    return fx_nvm_virtual_read(&fx_port_nvm_store, block_id, buf, bytes) ? 1u : orig_res;\n'
        '}\n',
        encoding='ascii',
    )
    route_ranges = [(row['site'], row['site'] + (16 if row['site'] in displaced_16 else 4)) for row in routes]
    resource_ranges = [
        (resource['getter'], resource['getter'] + 20),
        (resource['getter2'], resource['getter2'] + 0x44),
        (resource['inner'], resource['inner'] + 40),
        (resource['describe'], resource['describe'] + 128),
        (resource['describe_inner'], resource['describe_inner'] + 236),
        (resource['descriptor'], resource['descriptor'] + 56),
        (resource['group'], resource['group'] + 64),
        (resource['bank_select'], resource['bank_select'] + 128),
        (resource['copy_submit'], resource['copy_submit'] + 0x108),
        (resource['copy_xlate'], resource['copy_xlate'] + 0x80),
        (resource['copy_wait'], resource['copy_wait'] + 0x80),
        (resource['copy_event_wait'], resource['copy_event_wait'] + 0x40),
    ]
    protected = merge_byte_ranges([*nor_cpu['protected_ranges'], *resource_ranges, *route_ranges])
    cpu_ptrs = (
        f'{tables["rtos.mmu.context"][0]:#x}',
        f'{nor_cpu["mmu_translate"]:#x}',
        f'{nor_cpu["mmu_attributes"]:#x}',
        'fx_card_nor_mmu_map_original',
        'fx_card_nor_mmu_unmap_original',
        f'{nor_cpu["mmu_invalidate"]:#x}',
        f'{nor_cpu["spin_init"]:#x}',
        f'{nor_cpu["spin_try"]:#x}',
        f'{nor_cpu["spin_unlock"]:#x}',
        f'{nor_cpu["mutex"]:#x}',
        f'{nor_cpu["event"]:#x}',
        f'{nor_cpu["callback"]:#x}',
        f'{nor_cpu["mutex_lock"]:#x}',
        f'{nor_cpu["mutex_try_lock"]:#x}',
        f'{nor_cpu["mutex_unlock"]:#x}',
        f'{nor_cpu["post"]:#x}',
        f'{nor_cpu["clear"]:#x}',
        f'{nor_cpu["event_wait"]:#x}',
    )
    assembly.extend((
        '.section .rodata.card_nor_cpu_protected,"a",%progbits', '.p2align 3',
        'fx_card_nor_cpu_protected:',
        *(f'.quad {begin:#x},{end:#x}' for begin, end in protected),
        '.section .data.rel.ro.card_nor_cpu,"aw",%progbits', '.p2align 3',
        '.global fx_card_nor_cpu_profile', 'fx_card_nor_cpu_profile:',
        '.quad ' + ','.join(cpu_ptrs),
        f'.quad {nor_cpu["ram_range"][0]:#x},{nor_cpu["ram_range"][1]:#x},{nor_cpu["code_begin"]:#x},{code_end:#x}',
        '.quad fx_card_nor_cpu_protected',
        f'.word {len(protected)},0',
        '.section .text.card_port_routes,"ax",%progbits',
    ))
    observed = set()
    for index, row in enumerate(routes):
        site, extension, link = row['site'], row['symbol'], row['link']
        before = bytes.fromhex(row['before'])
        if (not SAFE_SYMBOL.fullmatch(extension) or type(link) is not bool or site % 4 or site in observed or
            not BASE <= site <= BASE + len(original) - 4 or (ADDRESS <= site < RESERVATION_END) or
            before != original[site - BASE:site - BASE + 4]):
            raise ValueError('native route differs from the pinned application')
        observed.add(site)
        label = f'fx_card_port_gate_{index}'
        [instruction] = decode.disasm(before, site)
        if link and instruction.mnemonic != 'bl':
            raise ValueError(f'original native call differs at {site:#x}')
        # Veneer in [0x401a0000] already executed `stp x16, x17, [sp, #-16]!` before
        # loading this DDR gate address into x16 and jumping here.
        assembly.extend((
            '.p2align 2', f'.global {label}', f'{label}:',
            'adrp x16,fx_card_port_phase', 'add x16,x16,:lo12:fx_card_port_phase', 'ldar w17,[x16]',
            f'cbz w17,{label}_off', 'ldp x16,x17,[sp],#16', f'b {extension}', f'{label}_off:',
            'ldp x16,x17,[sp],#16',
        ))
        if site == boot_site:
            if link:
                raise ValueError('boot dispatch must be a tail branch')
            before = branch(site, LOADER)
            assembly.extend((f'ldr x16,{label}_loader', 'br x16', '.balign 8', f'{label}_loader: .quad {LOADER:#x}'))
        else:
            assembly.extend(original_flow_pie(instruction, label))
        rows.append(f'.quad {label}\n.word {site:#x},{int.from_bytes(before, "little"):#x},{int(link)},0')
    assembly.extend((
        '.section .data.rel.ro.card_port_routes,"aw",%progbits', '.p2align 3',
        '.global fx_card_port_routes', 'fx_card_port_routes:', *rows,
    ))
    source = out / 'card_port.S'
    source.write_text('\n'.join(assembly) + '\n', encoding='ascii')
    (out / 'card_port_routes.h').write_text(
        f'extern const FxPortRoute fx_card_port_routes[{len(rows)}];\n', encoding='ascii')
    return source, dispatch, len(rows)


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


def build_port(target, firmware, core_dir, destination, *, native_capture=True, sensor_trace=False, event_trace=False, overwrite=False, timeout=180):
    firmware = firmware.resolve(strict=True)
    profile, original = load(target, firmware)
    core, payload = read_core(core_dir.resolve(strict=True))
    out = new_output(destination, overwrite=overwrite)
    # Use the loader's exact original dispatch preimage and verified native ABI.
    site, _ = native_inputs(target, profile, original, out)
    native = out / 'native'
    plan = native_link(target, firmware, native, native_capture=native_capture,
                       sensor_trace=sensor_trace, event_trace=event_trace, timeout=timeout)
    if (plan['target'] != target or plan['application_sha256'] != profile['sha256']
        or not 0 < len(plan['routes']) <= 256):
        raise ValueError('native link receipt differs from the requested target')
    objects = native_objects(native, plan)
    source, dispatch, route_count = make_port_source(out, plan, core, original, site)
    safe_fmt_port = out / 'card_safe_format_port.c'
    nvm_guard_port = out / 'card_nvm_guard_port.c'
    desc = target_build_descriptor(target)
    port_c_objs = compile_pie_sources(
        out, 'port',
        (source, 'src/card_boot_native.c', 'src/card_port_install.c',
         'src/card_safe_format.c', safe_fmt_port, 'src/nvm_guard.c', nvm_guard_port),
        defines=(f'FX_CARD_PORT_ATTACH={desc["card_port_attach"]}', 'FX_CARD_PORT_INPUTS=1'),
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

    hashes_off = table['fx_core_import_hashes'][0] if imported_core_syms else 0
    iat_off = table['fx_core_iat'][0] if imported_core_syms else 0
    reloc_bytes = b''.join(struct.pack('<I', off) for off in pie['relocs'])
    patched = bytearray(pie['image']) + bytearray(reloc_bytes)
    # Stamp FxCorePort v2 PIE metadata fields at offset 80..112 before CRC-32!
    struct.pack_into(
        '<8I', patched, 80,
        pie['rx_bytes'], pie['rw_file_bytes'], pie['rw_mem_bytes'],
        len(pie['image']), len(pie['relocs']),
        len(imported_core_syms), hashes_off, iat_off,
    )
    port_crc = zlib.crc32(patched[16:], zlib.crc32(patched[:12])) & 0xffffffff
    struct.pack_into('<I', patched, 12, port_crc)
    image = bytes(patched)

    entries = tuple(table[name][0] for name in ('fx_card_port_install', 'fx_card_port_attach', dispatch, *IMPORTS))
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
        raise ValueError('linked Port v2 entry table or identity differs')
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
