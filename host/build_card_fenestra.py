"""Build the shared Fenestra boot payload and separate model Ports."""
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import zlib

from build_card_loader import LOADER, RESERVATION_END, branch, native_inputs
from card_payload import ADDRESS, pack
from card_port_inputs import LINK_ROOT, SYMBOL
from file_io import sha
from platform_profiles import BASE, PROFILES as TARGETS, ROOT, boot_filename, firmware_tag, load, port_target_tag, target_build_descriptor

PAGE = 4096
PORT_MAGIC = 0x31504e46
SAFE_SYMBOL = re.compile(SYMBOL)
SLOTS = sorted(re.findall(r'X\((fx_\w+),(?:(fx_\w+),\w+,)?(\d+)\)',
    (ROOT/'include/fenestra_core_port.h').read_text(),re.M),key=lambda slot:int(slot[2]))
if [int(s[2]) for s in SLOTS] != list(range(len(SLOTS))):
    raise ValueError('FxCorePort import slots must be contiguous 0..N-1')
IMPORTS = tuple(name for name,_,_ in SLOTS)
HEADER = struct.Struct(f'<4I32s32s{3 + len(IMPORTS)}Q')
PROFILES = {name for name,accessor,_ in SLOTS if accessor}
SHARED = tuple('src/'+name for name in '''
    accounting.c audio.c binding_store.c capacity.c capture_profile.c card.c exec.c
    extensions.c extensions_native.c file_card.c hooks.c loader.c machine.c memory.c module.c module_bus.c
    module_load_buffer.c module_manager.c native_apps.c native_call.c
    native_call_a64.S native_display.c native_editor.c native_font.c
    native_hook_pages.c native_linux.c native_menu.c native_modules.c
    native_ptp.c native_resources.c native_rtos.c native_rtos_monitor.c native_scene.c
    native_tasks.c native_text.c native_title.c native_ui.c native_ui_callbacks.c
    native_ui_dispatch.c native_ui_editor.c native_ui_pager.c native_ui_reader.c
    native_ui_routes.c native_vg_call.S native_visibility.c overlay.c
    overlay_bulk.c overlay_file.c overlay_ranges.c overlay_service.c nor.c native_nor.c
    nor_redirect.c native_nor_redirect.c nor_cpu.c native_nor_cpu.c platform.c ptp.c
    ptp_device_info.c records.c resident.c resident_native.c runtime.c scene.c services.c sha256.c slot_pool.c
    startup.c startup_files.c stream.c tasks.c text_fit.c text_page.c text_regions.c
    transfers.c ui_dispatch.c ui_document.c video_configuration.c worker_wait.c
'''.split())
FEATURES = ('FX_PLATFORM_PROFILE=1','FX_NATIVE_SCENE=1','FX_NATIVE_TASKS=1','FX_NATIVE_UI_INPUT=1')


def new_output(path):
    out = path.resolve()
    if not out.is_relative_to(ROOT/'build') or out==ROOT/'build':
        raise ValueError('choose a new output directory beneath build/')
    out.mkdir(parents=True)
    return out


def run(command,*args):
    executable=shutil.which(str(command))
    if not executable:
        raise RuntimeError(f'{command} is required')
    return subprocess.check_output([executable,*map(str,args)],cwd=ROOT,text=True,timeout=180)


def symbols(path):
    rows = dict()
    for line in run('llvm-nm','--defined-only','--print-size',path).splitlines():
        fields = line.split()
        if len(fields)==4:
            address,size,kind,name = fields
            rows[name] = (int(address,16),int(size,16),kind)
    return rows


HOT_CORE_SOURCES = frozenset({
    'src/memory.c', 'src/sha256.c', 'src/native_nor_redirect.c', 'src/scene.c',
})


def link(out,name,sources,address,entry,*,defines=(),objects=(),flags=(),tail=''):
    inputs = []
    for i,source in enumerate(sources):
        obj = out/f'{name}-{i}.o'
        path = ROOT/source
        opt_flags = ['-O2','-fno-unroll-loops'] if str(source).replace('\\','/') in HOT_CORE_SOURCES else ['-Oz']
        args = ['-std=c11',*opt_flags,'-Wall','-Wextra','-Werror','-Wconversion','-Wshadow',
                '-DFX_FREESTANDING=1','-ffreestanding','-fno-builtin','-mgeneral-regs-only',
                '-mstrict-align','-fno-stack-protector','-fno-unwind-tables',
                '-fno-asynchronous-unwind-tables','-ffunction-sections','-fdata-sections'] if path.suffix=='.c' else []
        run('clang','--target=aarch64-none-elf',*args,*['-D'+value for value in defines],
            '-I',ROOT/'include','-I',out,'-c',path,'-o',obj)
        inputs.append(obj)
    script = out/f'{name}.ld'
    script.write_text(f'''ENTRY({entry})
SECTIONS {{
  . = {address:#x};
  .blob : {{ KEEP(*(.fx_card_header)) }}
  .text : {{ *(.text*) }}
  .rodata : {{ *(.rodata*) }}
  .data : {{ *(.data*) }}
  .bss : {{ *(.bss*) *(COMMON) }}
  {tail}
  ASSERT(. <= {LOADER:#x}, "card arena exhausted")
  ASSERT(SIZEOF(.data) + SIZEOF(.bss) == 0, "card image requires mutable ELF sections")
  /DISCARD/ : {{ *(.comment) *(.eh_frame*) *(.note*) }}
}}
''',encoding='ascii')
    elf,binary,response = (out/f'{name}.{suffix}' for suffix in ('elf','bin','rsp'))
    options = ('-m','aarch64elf','-T',script,'--no-undefined',*flags,*inputs,*objects,'-o',elf)
    response.write_text('\n'.join('"'+(a.as_posix() if isinstance(a,Path) else a)+'"' for a in options),
                        encoding='utf-8')
    run('ld.lld','@'+str(response))
    run('llvm-objcopy','-O','binary',elf,binary)
    image,table = binary.read_bytes(),symbols(elf)
    if not 0<len(image)<=LOADER-address or not address<=table[entry][0]<address+len(image):
        raise ValueError('linked image or entry exceeds the card arena')
    return image,table


def build_core(destination):
    out = new_output(destination)
    image,table = link(out,'main',(*SHARED,'src/core_port.c','src/core_port_imports.S','src/card_payload.c'),
        ADDRESS,'fx_universal_core_start',defines=(*FEATURES,'FX_UNIVERSAL_CORE=1'),
        tail='__fx_native_port = ALIGN(., 4096);')
    entry = table['fx_universal_core_start'][0]
    port = table['__fx_native_port'][0]
    if port!=(ADDRESS+len(image)+PAGE-1)&-PAGE or port>=LOADER:
        raise ValueError('invalid aligned Port reservation')
    exports = {name:a for name,(a,_,kind) in table.items() if kind in ('T','R') and
               name not in IMPORTS and ADDRESS<=a<ADDRESS+len(image) and SAFE_SYMBOL.fullmatch(name)}
    card = out/'FENESTRA'
    card.mkdir()
    (card/'BOOT.BIN').write_bytes(pack(image,entry-ADDRESS))
    report = dict(abi=1, core_sha256=sha(image),core_bytes=len(image),entry=entry,
                  port_address=port,exports=exports)
    (out/'core.json').write_text(json.dumps(report,indent=2)+'\n',encoding='ascii')
    return {key:value for key,value in report.items() if key!='exports'}


def read_core(out):
    core = json.loads((out/'core.json').read_bytes())
    payload = (out/'FENESTRA/BOOT.BIN').read_bytes()
    image = (out/'main.bin').read_bytes()
    if (core['abi']!=1 or core['core_bytes']!=len(image) or core['core_sha256']!=sha(image) or
        payload!=pack(image,core['entry']-ADDRESS) or
        core['port_address']!=(ADDRESS+len(image)+PAGE-1)&-PAGE or core['port_address']>=LOADER):
        raise ValueError('Core receipt and boot image differ')
    table = symbols(out/'main.elf')
    if sha(image)!=sha_from_elf(out) or core['entry']!=table['fx_universal_core_start'][0] or any(
        name not in table or table[name][0]!=address or not ADDRESS<=address<ADDRESS+len(image)
        or name in IMPORTS or not SAFE_SYMBOL.fullmatch(name) for name,address in core['exports'].items()
    ):
        raise ValueError('Core symbols do not match its image')
    return core,payload


def sha_from_elf(out):
    # Compare ELF load contents without changing any existing Core output.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='core-link-',dir=ROOT/'build') as folder:
        binary=Path(folder)/'image.bin'
        run('llvm-objcopy','-O','binary',out/'main.elf',binary)
        return sha(binary.read_bytes())


def native_link(target,firmware,out,*,native_capture=True,sensor_trace=False,event_trace=False):
    desc = target_build_descriptor(target)
    features = []
    if desc['supports_native_capture'] and native_capture:
        features.append('--native-capture')
    if desc['supports_trace_hooks']:
        if sensor_trace:
            features.append('--sensor-trace')
        if event_trace:
            features.append('--event-trace')
    run(sys.executable,'-B',ROOT/'host'/desc['builder'],'--firmware',firmware,'--output-dir',out,
        '--card-port-inputs',*features)
    return json.loads((out/'port-inputs.json').read_bytes())


def native_objects(out,plan):
    objects = []
    for row in plan['objects']:
        if row['source'] in SHARED:
            continue
        image = (out/row['name']).resolve(strict=True)
        if image.parent!=out or image.suffix!='.o' or image in objects or sha(image.read_bytes())!=row['sha256']:
            raise ValueError('invalid or duplicate native link input')
        objects.append(image)
    if not objects or not all(LINK_ROOT.fullmatch(flag) for flag in plan['roots']):
        raise ValueError('invalid native linker roots')
    return objects


def original_flow(instruction,label,absolute):
    """Relocate one displaced instruction while preserving the native return address."""
    site,kind,args = instruction.address,instruction.mnemonic,instruction.op_str
    next_address = absolute(label+'_return',site+4)
    if kind in ('b','bl'):
        target = absolute(label+'_original',int(args.removeprefix('#'),0))
        if kind=='b':
            return [f'b {target}']
        return [f'adrp x30,{next_address}',f'add x30,x30,:lo12:{next_address}',f'b {target}']
    if kind=='blr' and args not in ('x30','lr'):
        return [f'adrp x30,{next_address}',f'add x30,x30,:lo12:{next_address}',f'br {args}']
    if kind.startswith('b.') or kind in ('cbz','cbnz','tbz','tbnz'):
        prefix,_,target = args.rpartition('#')
        target=absolute(label+'_original',int(target,0))
        return [f'{kind} {prefix}{label}_taken',f'b {next_address}',f'{label}_taken:',f'b {target}']
    if kind not in {'add','and','br','cmp','ldr','ldp','ldrb','lsl','lsr','mov','movk',
                    'orr','ret','sub','subs','str','stp','strb'} or (kind=='ldr' and '[' not in args):
        raise ValueError(f'unsupported displaced instruction at {site:#x}: {kind}')
    return [f'.inst {int.from_bytes(instruction.bytes,"little"):#x}',f'b {next_address}']


def make_port_source(out,plan,core,original,boot_site):
    from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
    from inspect_nor_resource import verify_nor_resource
    from inspect_nor_cpu import merge_byte_ranges, verify_nor_cpu
    from inspect_nor_layout import decode_layout
    from inspect_card_format import inspect_card_format
    from inspect_nvm_guard import inspect_nvm_guard
    from displaced import SITES as DISPLACED_SITES
    decode=Cs(CS_ARCH_ARM64,CS_MODE_ARM)
    routes=plan['routes']
    target=plan['target']
    resource=verify_nor_resource(target,original)
    nor_cpu=verify_nor_cpu(target,original)
    card_fmt=inspect_card_format(target,original)
    nvm_guard=inspect_nvm_guard(target,original)
    nor_layout=decode_layout(original,TARGETS[target]['nor_layout_offset'],BASE)
    [code_end]=[row['mapped_end'] for row in nor_layout if row['name']=='SOLID']
    nor_end=nor_layout[-1]['mapped_end']
    desc=target_build_descriptor(target)
    displaced_16=set(DISPLACED_SITES[target].values())
    if desc['capture_trampolines_module']:
        import importlib
        cap_mod=importlib.import_module(desc['capture_trampolines_module'])
        displaced_16.update(addr for addr,_ in (*cap_mod.HOOKS.values(),*cap_mod.RUNTIME_HOOKS.values()))
    functions=TARGETS[target]['functions']
    tables=TARGETS[target]['tables']
    routes=[*routes,
            dict(site=resource['site'],symbol='fx_card_nor_pointer_gate',link=False,before=resource['before']),
            dict(site=resource['site2'],symbol='fx_card_nor_pointer_gate',link=False,before=resource['before2']),
            dict(site=resource['site3'],symbol='fx_card_nor_rom_pointer_gate',link=False,before=resource['before3']),
            dict(site=resource['copy_submit'],symbol='fx_card_nor_copy_submit_gate',link=False,before=resource['copy_submit_before']),
            dict(site=nor_cpu['callback_wrapper'],symbol='fx_card_nor_callback_gate',link=False,before=nor_cpu['callback_wrapper_before']),
            dict(site=nor_cpu['mmu_unmap'],symbol='fx_card_nor_mmu_unmap_gate',link=False,before=nor_cpu['mmu_unmap_before']),
            dict(site=nor_cpu['mmu_map'],symbol='fx_card_nor_mmu_map_gate',link=False,before=nor_cpu['mmu_map_before']),
            dict(site=nor_cpu['mmu_protect'],symbol='fx_card_nor_mmu_protect_gate',link=False,before=nor_cpu['mmu_protect_before']),
            dict(site=card_fmt['format_site'],symbol='fx_card_safe_format_gate',link=False,before=card_fmt['format_before']),
            dict(site=card_fmt['format_mbr_site'],symbol='fx_card_safe_format_mbr_gate',link=False,before=card_fmt['format_mbr_before']),
            dict(site=nvm_guard['write_schema_site'],symbol='fx_card_nvm_write_schema_gate',link=False,before=nvm_guard['write_schema_before']),
            dict(site=nvm_guard['write_block_site'],symbol='fx_card_nvm_write_block_gate',link=False,before=nvm_guard['write_block_before']),
            dict(site=nvm_guard['erase_block_site'],symbol='fx_card_nvm_erase_block_gate',link=False,before=nvm_guard['erase_block_before'])]
    routes.sort(key=lambda row:row['site'])
    [dispatch]=[row['symbol'] for row in routes if row['site']==boot_site]
    assembly=['.section .fx_card_header,"a",%progbits','.p2align 3',
              f'.word {PORT_MAGIC:#x},1,{HEADER.size},0',
              '.byte '+','.join(str(v) for v in bytes.fromhex(plan['application_sha256']+core['core_sha256'])),
              f'.quad fx_card_port_install,fx_card_port_attach,{dispatch}',
              '.quad '+','.join(IMPORTS),'.global fx_card_port_phase','fx_card_port_phase:','.word 0',
              '.section .text.card_port_routes,"ax",%progbits']
    rows=[]
    definitions=[]
    def absolute(name,value):
        definitions.append(f'--defsym={name}={value:#x}')
        return name
    loader=absolute('fx_card_port_loader_fallback',LOADER)
    reader=absolute('fx_card_nor_original_reader',resource['inner'])
    rom_reader=absolute('fx_card_nor_original_rom_reader',resource['getter2_rom'])
    # The displaced instruction is a tail B: LR is still the original caller.
    # Preserve it, get the unmodified pointer, then run a lock-free lookup.
    # Preserve the original reader's volatile register/flags results too:
    # whole-program native callers may rely on more than baseline AAPCS64.
    # Core/Port compile with -mgeneral-regs-only, so this lookup does not touch SIMD.
    for gate_name,target_reader in (
        ('fx_card_nor_pointer_gate',reader),
        ('fx_card_nor_rom_pointer_gate',rom_reader),
    ):
        assembly.extend(('.p2align 2',f'.global {gate_name}',f'{gate_name}:',
            'stp x19,x30,[sp,#-16]!','mov w19,w0',f'bl {target_reader}',
            'sub sp,sp,#160'))
        for register in range(1,19,2):
            assembly.append(f'stp x{register},x{register+1},[sp,#{(register-1)*8}]')
        assembly.extend(('mrs x16,nzcv','str x16,[sp,#144]',
            'mov x1,x0','mov w0,w19','bl fx_native_nor_redirect_pointer',
            'ldr x16,[sp,#144]','msr nzcv,x16'))
        for register in range(1,19,2):
            assembly.append(f'ldp x{register},x{register+1},[sp,#{(register-1)*8}]')
        assembly.extend(('add sp,sp,#160',
            'ldp x19,x30,[sp],#16','ret'))
    copy_submit_tail=absolute('fx_card_nor_copy_submit_tail',resource['copy_submit']+4)
    copy_xlate=absolute('fx_card_nor_copy_xlate',resource['copy_xlate'])
    copy_alloc=absolute('fx_card_nor_copy_alloc',functions['rtos.memory.allocate'])
    copy_free=absolute('fx_card_nor_copy_free',functions['rtos.memory.release'])
    ram_quads=','.join(hex(x) for x in (*resource['copy_ram'],*resource['copy_alt_ram']))
    assembly.extend(('.p2align 2','.global fx_card_nor_copy_submit_gate','fx_card_nor_copy_submit_gate:',
        'adrp x5,fx_card_nor_copy_submit_profile','add x5,x5,:lo12:fx_card_nor_copy_submit_profile',
        'b fx_native_nor_copy_submit','.p2align 2','fx_card_nor_copy_submit_original:',
        f'.inst {int.from_bytes(bytes.fromhex(resource["copy_submit_before"]),"little"):#x}',f'b {copy_submit_tail}',
        '.section .rodata.card_nor_copy,"a",%progbits','.p2align 3',
        'fx_card_nor_copy_submit_profile:',
        f'.quad fx_card_nor_copy_submit_original,{copy_alloc},{copy_free},fx_native_nor_source,fx_native_nor_destination',
        f'.quad {ram_quads},{nor_cpu["code_begin"]:#x},{nor_end:#x},{copy_xlate}',
        '.section .text.card_port_routes,"ax",%progbits'))
    assembly.extend(('.p2align 2','.global fx_card_nor_callback_gate','fx_card_nor_callback_gate:',
        'adrp x1,fx_card_nor_cpu_profile','add x1,x1,:lo12:fx_card_nor_cpu_profile',
        'b fx_native_nor_callback_wrapper'))
    for kind,site_addr,before_hex in (
        ('unmap',nor_cpu['mmu_unmap'],nor_cpu['mmu_unmap_before']),
        ('map',nor_cpu['mmu_map'],nor_cpu['mmu_map_before']),
        ('protect',nor_cpu['mmu_protect'],nor_cpu['mmu_protect_before']),
    ):
        gate=f'fx_card_nor_mmu_{kind}_gate'
        orig=f'fx_card_nor_mmu_{kind}_original'
        tail=absolute(f'fx_card_nor_mmu_{kind}_tail',site_addr+4)
        assembly.extend(('.p2align 2',f'.global {gate}',f'{gate}:',
            'stp x29,x30,[sp,#-96]!','stp x19,x20,[sp,#16]',
            'stp x0,x1,[sp,#32]','stp x2,x3,[sp,#48]','stp x4,x5,[sp,#64]','stp x6,x7,[sp,#80]',
            'mov x1,x0','adrp x0,fx_card_nor_cpu_profile','add x0,x0,:lo12:fx_card_nor_cpu_profile',
            'bl fx_native_nor_mmu_enter','mov x19,x0',
            f'tbnz x19,#63,{gate}_fail',
            'ldp x0,x1,[sp,#32]','ldp x2,x3,[sp,#48]','ldp x4,x5,[sp,#64]','ldp x6,x7,[sp,#80]',
            f'bl {orig}','mov x20,x0',
            'mov x0,x19','adrp x1,fx_card_nor_cpu_profile','add x1,x1,:lo12:fx_card_nor_cpu_profile',
            'ldr x2,[sp,#32]','bl fx_native_nor_mmu_leave',
            'cmp x0,#0','csel x0,x20,x0,eq',
            'ldp x19,x20,[sp,#16]','ldp x29,x30,[sp],#96','ret',
            f'{gate}_fail:',
            'mov x0,x19','ldp x19,x20,[sp,#16]','ldp x29,x30,[sp],#96','ret',
            '.p2align 2',f'{orig}:',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex),"little"):#x}',f'b {tail}'))
    for gate,site_addr,before_hex in (
        ('fx_card_safe_format_gate',card_fmt['format_site'],card_fmt['format_before']),
        ('fx_card_safe_format_mbr_gate',card_fmt['format_mbr_site'],card_fmt['format_mbr_before']),
    ):
        tail=absolute(f'{gate}_tail',site_addr+4)
        assembly.extend(('.p2align 2',f'.global {gate}',f'{gate}:',
            'stp x29,x30,[sp,#-96]!',
            'stp x0,x1,[sp,#16]','stp x2,x3,[sp,#32]','stp x4,x5,[sp,#48]','stp x6,x7,[sp,#64]',
            'str wzr,[sp,#80]','add x1,sp,#80',
            'bl fx_card_port_safe_format',
            f'cbz w0,{gate}_pass',
            'ldr w0,[sp,#80]','ldp x29,x30,[sp],#96','ret',
            f'{gate}_pass:',
            'ldp x0,x1,[sp,#16]','ldp x2,x3,[sp,#32]','ldp x4,x5,[sp,#48]','ldp x6,x7,[sp,#64]',
            'ldp x29,x30,[sp],#96',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex),"little"):#x}',f'b {tail}'))
    port_cfg=TARGETS[target]['port']
    boot_drive=TARGETS[target].get('boot_drive','A')
    media_dirs=[boot_drive+d[1:] if len(d)>=2 and d[1]==':' else d for d in card_fmt['media_dirs']]
    media_literals=','.join(json.dumps(d) for d in media_dirs)
    (out/'card_safe_format_port.c').write_text(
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
    for gate,site_addr,before_hex in (
        ('fx_card_nvm_write_schema_gate',nvm_guard['write_schema_site'],nvm_guard['write_schema_before']),
        ('fx_card_nvm_write_block_gate',nvm_guard['write_block_site'],nvm_guard['write_block_before']),
        ('fx_card_nvm_erase_block_gate',nvm_guard['erase_block_site'],nvm_guard['erase_block_before']),
    ):
        tail=absolute(f'{gate}_tail',site_addr+4)
        assembly.extend(('.p2align 2',f'.global {gate}',f'{gate}:',
            'stp x29,x30,[sp,#-80]!',
            'stp x0,x1,[sp,#16]','stp x2,x3,[sp,#32]','stp x4,x5,[sp,#48]','stp x6,x7,[sp,#64]',
            'bl fx_card_port_nvm_should_block',
            f'cbz w0,{gate}_pass',
            'mov w0,#1','ldp x29,x30,[sp],#80','ret',
            f'{gate}_pass:',
            'ldp x0,x1,[sp,#16]','ldp x2,x3,[sp,#32]','ldp x4,x5,[sp,#48]','ldp x6,x7,[sp,#64]',
            'ldp x29,x30,[sp],#80',
            f'.inst {int.from_bytes(bytes.fromhex(before_hex),"little"):#x}',f'b {tail}'))
    nvm_mask_literals = ', '.join(f'UINT64_C({w:#018x})' for w in nvm_guard['masks'])
    (out/'card_nvm_guard_port.c').write_text(
        '#include "fenestra_nvm_guard.h"\n'
        f'static const uint64_t fx_port_nvm_guard_masks[] = {{{nvm_mask_literals}}};\n'
        'static const FxNvmGuard fx_port_nvm_guard = {\n'
        '    .active = fx_port_nvm_guard_active,\n'
        '    .masks = fx_port_nvm_guard_masks,\n'
        f'    .mask_words = {len(nvm_guard["masks"])}u,\n'
        '    .fail_closed_above = 0u,\n'
        '};\n'
        'int fx_card_port_nvm_should_block(uint32_t block_id) {\n'
        '    return fx_nvm_guard_should_block(&fx_port_nvm_guard, block_id);\n'
        '}\n',
        encoding='ascii',
    )
    route_ranges=[(row['site'],row['site']+(16 if row['site'] in displaced_16 else 4)) for row in routes]
    resource_ranges=[
        (resource['getter'],resource['getter']+20),
        (resource['getter2'],resource['getter2']+0x44),
        (resource['inner'],resource['inner']+40),
        (resource['describe'],resource['describe']+128),
        (resource['describe_inner'],resource['describe_inner']+236),
        (resource['descriptor'],resource['descriptor']+56),
        (resource['group'],resource['group']+64),
        (resource['bank_select'],resource['bank_select']+128),
        (resource['copy_submit'],resource['copy_submit']+0x108),
        (resource['copy_xlate'],resource['copy_xlate']+0x80),
        (resource['copy_wait'],resource['copy_wait']+0x80),
        (resource['copy_event_wait'],resource['copy_event_wait']+0x40),
    ]
    protected=merge_byte_ranges([*nor_cpu['protected_ranges'],*resource_ranges,*route_ranges])
    cpu_ptrs=(
        absolute('fx_card_nor_cpu_mmu',tables['rtos.mmu.context'][0]),
        absolute('fx_card_nor_cpu_translate',nor_cpu['mmu_translate']),
        absolute('fx_card_nor_cpu_attributes',nor_cpu['mmu_attributes']),
        'fx_card_nor_mmu_map_original',
        'fx_card_nor_mmu_unmap_original',
        absolute('fx_card_nor_cpu_invalidate',nor_cpu['mmu_invalidate']),
        absolute('fx_card_nor_cpu_spin_init',nor_cpu['spin_init']),
        absolute('fx_card_nor_cpu_spin_try',nor_cpu['spin_try']),
        absolute('fx_card_nor_cpu_spin_unlock',nor_cpu['spin_unlock']),
        absolute('fx_card_nor_cpu_mutex',nor_cpu['mutex']),
        absolute('fx_card_nor_cpu_event',nor_cpu['event']),
        absolute('fx_card_nor_cpu_callback',nor_cpu['callback']),
        absolute('fx_card_nor_cpu_mutex_lock',nor_cpu['mutex_lock']),
        absolute('fx_card_nor_cpu_mutex_try_lock',nor_cpu['mutex_try_lock']),
        absolute('fx_card_nor_cpu_mutex_unlock',nor_cpu['mutex_unlock']),
        absolute('fx_card_nor_cpu_post',nor_cpu['post']),
        absolute('fx_card_nor_cpu_clear',nor_cpu['clear']),
        absolute('fx_card_nor_cpu_wait',nor_cpu['event_wait']),
    )
    assembly.extend(('.section .rodata.card_nor_cpu,"a",%progbits','.p2align 3',
        'fx_card_nor_cpu_protected:',
        *(f'.quad {begin:#x},{end:#x}' for begin,end in protected),
        '.global fx_card_nor_cpu_profile','fx_card_nor_cpu_profile:',
        '.quad '+','.join(cpu_ptrs),
        f'.quad {nor_cpu["ram_range"][0]:#x},{nor_cpu["ram_range"][1]:#x},{nor_cpu["code_begin"]:#x},{code_end:#x}',
        '.quad fx_card_nor_cpu_protected',
        f'.word {len(protected)},0',
        '.section .text.card_port_routes,"ax",%progbits'))
    observed=set()
    for index,row in enumerate(routes):
        site,extension,link=row['site'],row['symbol'],row['link']
        before=bytes.fromhex(row['before'])
        if (not SAFE_SYMBOL.fullmatch(extension) or type(link)!=bool or site%4 or site in observed or
            not BASE<=site<=BASE+len(original)-4 or (ADDRESS<=site<RESERVATION_END) or
            before!=original[site-BASE:site-BASE+4]):
            raise ValueError('native route differs from the pinned application')
        observed.add(site)
        label=f'fx_card_port_gate_{index}'
        [instruction]=decode.disasm(before,site)
        if link and instruction.mnemonic!='bl':
            raise ValueError(f'original native call differs at {site:#x}')
        assembly.extend(('.p2align 2',f'.global {label}',f'{label}:','stp x16,x17,[sp,#-16]!',
            'adrp x16,fx_card_port_phase','add x16,x16,:lo12:fx_card_port_phase','ldar w17,[x16]',
            f'cbz w17,{label}_off','ldp x16,x17,[sp],#16',f'b {extension}',f'{label}_off:',
            'ldp x16,x17,[sp],#16'))
        if site==boot_site:
            if link:
                raise ValueError('boot dispatch must be a tail branch')
            before=branch(site,LOADER)
            assembly.append(f'b {loader}')
        else:
            assembly.extend(original_flow(instruction,label,absolute))
        rows.append(f'.word {site:#x},{int.from_bytes(before,"little"):#x},{int(link)},{label}')
    assembly.extend(('.section .rodata.card_port_routes,"a",%progbits','.p2align 2',
                     '.global fx_card_port_routes','fx_card_port_routes:',*rows))
    source=out/'card_port.S'
    source.write_text('\n'.join(assembly)+'\n',encoding='ascii')
    (out/'card_port_routes.h').write_text(
        f'extern const FxPortRoute fx_card_port_routes[{len(rows)}];\n',encoding='ascii')
    imports=out/'core_exports.S'
    imports.write_text(''.join(f'.global {name}\n.set {name},{address:#x}\n'
        for name,address in core['exports'].items()),encoding='ascii')
    return source,imports,dispatch,definitions,len(rows)


def build_port(target,firmware,core_dir,destination,*,native_capture=True,sensor_trace=False,event_trace=False):
    firmware=firmware.resolve(strict=True)
    profile,original=load(target,firmware)
    core,payload=read_core(core_dir.resolve(strict=True))
    out=new_output(destination)
    # Use the loader's exact original dispatch preimage and verified native ABI.
    site,_=native_inputs(target,profile,original,out)
    native=out/'native'
    plan=native_link(target,firmware,native,native_capture=native_capture,
                     sensor_trace=sensor_trace,event_trace=event_trace)
    if (plan['target']!=target or plan['application_sha256']!=profile['sha256']
        or not 0<len(plan['routes'])<=256):
        raise ValueError('native link receipt differs from the requested target')
    objects=native_objects(native,plan)
    source,imports,dispatch,definitions,route_count=make_port_source(out,plan,core,original,site)
    at=core['port_address']
    safe_fmt_port=(out/'card_safe_format_port.c').relative_to(ROOT).as_posix()
    nvm_guard_port=(out/'card_nvm_guard_port.c').relative_to(ROOT).as_posix()
    desc=target_build_descriptor(target)
    image,table=link(out,'port',(source,imports,'src/card_boot_native.c','src/card_port_install.c',
        'src/card_safe_format.c',safe_fmt_port,'src/nvm_guard.c',nvm_guard_port),
        at,'fx_card_port_install',objects=objects,defines=(f'FX_CARD_PORT_ATTACH={desc["card_port_attach"]}',),
        flags=('--gc-sections',*plan['roots'],*definitions,f'--defsym=__fx_core_code_begin={ADDRESS:#x}'),
        tail='__fx_core_code_end = .; __fx_c110_code_end = .;')
    # Stamp IEEE 802.3 CRC-32 over [0..12) + [16..len) into FxCorePort.crc32 (+12) (P0-04).
    port_crc=zlib.crc32(image[16:],zlib.crc32(image[:12]))&0xffffffff
    patched=bytearray(image)
    struct.pack_into('<I',patched,12,port_crc)
    image=bytes(patched)
    entries=tuple(table[name][0] for name in ('fx_card_port_install','fx_card_port_attach',dispatch,*IMPORTS))
    expected=(PORT_MAGIC,1,HEADER.size,port_crc,bytes.fromhex(profile['sha256']),bytes.fromhex(core['core_sha256']),*entries)
    if HEADER.unpack_from(image)!=expected or any(
        pc%4 or not at+HEADER.size+4<=pc<=at+len(image)-4 for pc in entries
    ):
        raise ValueError('linked Port entry table or identity differs')
    for name in PROFILES:
        address,size,kind=table[name]
        if kind.upper()!='R' or address%8 or not size or address+size>at+len(image):
            raise ValueError('invalid read-only Port profile '+name)
    tag=firmware_tag(profile['sha256'])
    card=out/'FENESTRA'
    boot_path=card/boot_filename(profile['sha256'])
    path=card/'PORTS'/(port_target_tag(target,profile['sha256'])+'.BIN')
    path.parent.mkdir(parents=True)
    boot_path.write_bytes(payload)
    path.write_bytes(image)
    report=dict(target=target,firmware_tag=tag,core_sha256=core['core_sha256'],boot_sha256=sha(payload),
                boot_file=boot_path.relative_to(out).as_posix(),
                application_sha256=profile['sha256'],port_sha256=sha(image),port_crc32=port_crc,port_bytes=len(image),
                port_address=at,port_file=path.relative_to(out).as_posix(),routes=route_count,
                nor_pointer_redirect=True,nor_copy_redirect=True,nor_cpu_xip=True,nor_global_solid=True,
                safe_format_protection=True,nvm_persistence_guard=True)
    (out/'build.json').write_text(json.dumps(report,indent=2)+'\n',encoding='ascii')
    return report
