"""Build a standalone card loader in a hash-verified original MAIN image."""
import json
import shutil
import struct
import subprocess

from card_payload import ADDRESS, CAPACITY
from displaced import SITES
from file_io import prepare_output_dir, sha
from platform_profiles import BASE, FENESTRA_VERSION, PROFILES, ROOT, boot_filename, load, port_target_tag
from zplugin import build_target_zplugin

LOADER = ADDRESS+CAPACITY
CONTROL = 0x401ff000
RESERVATION_END = 0x40200000
# Derived from PROFILES[target]['card_boot_hooks'] (drive query call, lookup, readiness).
BOOT_DRIVE = {name: cfg['card_boot_hooks'] for name, cfg in PROFILES.items() if 'card_boot_hooks' in cfg}
NATIVE = {
    'DELAY': 'rtos.task.delay',
    'TASK_CREATE': 'rtos.task.create',
    'TASK_RESUME': 'rtos.task.resume',
    'ALLOCATE': 'rtos.memory.allocate',
    'FREE': 'rtos.memory.release',
    'OPEN': 'camera.card.open',
    'READ': 'camera.card.read',
    'CLOSE': 'camera.card.close',
    'MAP': 'rtos.mmu.map',
    'UNMAP': 'rtos.mmu.unmap',
    'ATTRIBUTES': 'rtos.mmu.attributes',
    'CTX_MAP': 'rtos.mmu.context.map',
    'CTX_UNMAP': 'rtos.mmu.context.unmap',
    'CTX_PROTECT': 'rtos.mmu.context.protect',
    'CTX_ATTRIBUTES': 'rtos.mmu.context.attributes',
    'INVALIDATE_ALL': 'rtos.mmu.invalidate-all',
}


def branch(site, destination, link=False):
    delta = destination-site
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise ValueError('out-of-range AArch64 branch')
    return struct.pack('<I', (0x94000000 if link else 0x14000000) | ((delta//4) & 0x3ffffff))


def _is_pc_independent_sp_stp(word: int) -> bool:
    """Match 64-bit pre-indexed `stp Xt1, Xt2, [sp, #-imm]!` prologues (Xt1/Xt2 != xzr/sp)."""
    return (
        (word & 0xffc003e0) == 0xa98003e0
        and (word & 0x00200000) != 0
        and (word & 0x1f) != 31
        and ((word >> 10) & 0x1f) != 31
    )


def _decode_branch_target(word: int, pc: int, *, link: bool) -> int:
    op = 0x94000000 if link else 0x14000000
    if (word & 0xfc000000) != op:
        raise ValueError(f'unexpected AArch64 branch opcode {word:#x} at {pc:#x}')
    imm26 = word & 0x3ffffff
    if imm26 & (1 << 25):
        imm26 -= 1 << 26
    return pc + imm26 * 4


def _decode_mov_imm64(words: tuple[int, ...], reg: int) -> int:
    val = 0
    seen_movz = False
    for w in words:
        if (w & 0x1f) != reg:
            continue
        hw = (w >> 21) & 3
        imm16 = (w >> 5) & 0xffff
        if (w & 0xff800000) == 0xd2800000:
            val = imm16 << (hw * 16)
            seen_movz = True
        elif (w & 0xff800000) == 0xf2800000:
            val = (val & ~(0xffff << (hw * 16))) | (imm16 << (hw * 16))
    if not seen_movz:
        raise ValueError(f'missing movz sequence for x{reg}')
    return val


def extract_sysc_lock(original: bytes, site: int) -> tuple[int, int, int]:
    """Extract and cross-verify (lock_obj, lock_fn, unlock_fn) from stock system_original."""
    off = site - BASE
    if off + 0x10c > len(original):
        raise ValueError('original image too short for system_original Sysc lock inspection')
    lock_words = struct.unpack_from('<5I', original, off + 0x4c)
    lock_obj = _decode_mov_imm64(lock_words[:4], 0)
    lock_fn = _decode_branch_target(lock_words[4], site + 0x5c, link=True)
    tail_words = struct.unpack_from('<9I', original, off + 0xe8)
    unlock_obj = _decode_mov_imm64(tail_words[:8], 0)
    unlock_fn = _decode_branch_target(tail_words[8], site + 0x108, link=False)
    if (
        lock_obj != unlock_obj
        or (lock_obj & 3) != 0
        or not (0xa00000000 <= lock_obj < 0xb00000000)
        or not (BASE <= unlock_fn < BASE + len(original))
        or not (BASE <= lock_fn < BASE + len(original))
    ):
        raise ValueError(
            f'unexpected Sysc lock layout at {site:#x}: '
            f'obj={lock_obj:#x}/{unlock_obj:#x} lock={lock_fn:#x} unlock={unlock_fn:#x}'
        )
    return lock_obj, lock_fn, unlock_fn


def native_inputs(target, profile, original, out):
    probe, lookup, status = profile.get('card_boot_hooks') or BOOT_DRIVE[target]
    port_cfg = profile['port']
    create_2nd, init_2nd = port_cfg['EVT_CREATE_2ND'], port_cfg['EVT_INIT_2ND']
    all_ready, ready_sync, ready = port_cfg['EVT_ALL_APP_READY'], port_cfg['EVT_APP_READY_SYNC'], port_cfg['EVT_APP_READY']
    shutdown, card_mount = port_cfg['EVT_SHUTDOWN'], port_cfg['EVT_CARD_MOUNT']
    power_on = port_cfg.get('EVT_POWER_ON', ready + 1)
    card_insert = port_cfg.get('EVT_CARD_INSERT', card_mount - 2)
    card_mount_err = port_cfg.get('EVT_CARD_MOUNT_ERR', card_mount + 1)
    evts = (create_2nd, init_2nd, all_ready, ready_sync, ready, shutdown, card_mount, power_on, card_insert, card_mount_err)
    if len(set(evts)) != len(evts):
        raise ValueError(f'colliding card boot event IDs for {target}: {evts}')
    [site] = [address for symbol, address in SITES[target].items() if symbol.endswith('_system_original')]
    first, = struct.unpack_from('<I', original, site-BASE)
    if (any(original[ADDRESS-BASE:RESERVATION_END-BASE]) or not _is_pc_independent_sp_stp(first)
        or original[probe-BASE:probe-BASE+4] != branch(probe, lookup, True)
        or original[probe+16-BASE:probe+20-BASE] != branch(probe+16, status, True)):
        raise ValueError('original application startup or reservation differs')
    sysc_lock_obj, sysc_lock_fn, sysc_unlock_fn = extract_sysc_lock(original, site)
    if 'boot_drives' in profile:
        raise ValueError('multi-drive boot_drives is unsupported; Fenestra boots exclusively from slot 0 (boot_drive)')
    boot_drive = profile.get('boot_drive', 'A')
    if not isinstance(boot_drive, str) or len(boot_drive) != 1 or not ('A' <= boot_drive <= 'Z'):
        raise ValueError(f'unsupported slot 0 boot_drive {boot_drive!r}; expected a single uppercase drive letter A..Z')
    fields = {key: profile['functions'][name] for key,name in NATIVE.items()}
    fields.update(CREATE_2ND=create_2nd, INIT_2ND=init_2nd, ALL_APP_READY=all_ready,
                  APP_READY_SYNC=ready_sync, APP_READY=ready, SHUTDOWN=shutdown, CARD_MOUNT=card_mount,
                  POWER_ON=power_on, CARD_INSERT=card_insert, CARD_MOUNT_ERR=card_mount_err,
                  DRIVE_INDEX=lookup, DRIVE_STATUS=status,
                  SYSC_LOCK=sysc_lock_fn, SYSC_UNLOCK=sysc_unlock_fn,
                  MMU_CONTEXT=profile['tables']['rtos.mmu.context'][0])
    ddr_macros = f'#define FX_BOOT_SYSC_LOCK_OBJ UINT64_C({sysc_lock_obj:#x})\n'
    if 'ddr_range' in profile:
        ddr_min, ddr_max = profile['ddr_range']
        if not (isinstance(ddr_min, int) and isinstance(ddr_max, int) and
                0 < ddr_min < ddr_max <= 0x1000000000000 and
                (ddr_min & 0xfff) == 0 and (ddr_max & 0xfff) == 0):
            raise ValueError(f'invalid ddr_range {profile["ddr_range"]!r}')
        ddr_macros += (f'#define FX_BOOT_DDR_MIN UINT64_C({ddr_min:#x})\n'
                       f'#define FX_BOOT_DDR_MAX UINT64_C({ddr_max:#x})\n')
    if 'boot_max_drive_index' in profile:
        max_idx = profile['boot_max_drive_index']
        if not isinstance(max_idx, int) or max_idx < 0 or max_idx > 15:
            raise ValueError(f'invalid boot_max_drive_index {max_idx!r}')
        ddr_macros += f'#define FX_BOOT_MAX_DRIVE_INDEX {max_idx}u\n'
    if 'boot_alias_address' in profile:
        alias_va = profile['boot_alias_address']
        if not isinstance(alias_va, int) or alias_va <= 0 or (alias_va & 0xfff) != 0:
            raise ValueError(f'invalid boot_alias_address {alias_va!r}')
        ddr_macros += f'#define FX_BOOT_ALIAS_ADDRESS UINT64_C({alias_va:#x})\n'
    identity = ','.join(str(byte) for byte in bytes.fromhex(profile['sha256']))
    boot_name = boot_filename(profile['sha256'])
    port_tag = port_target_tag(target, profile['sha256'])
    macros = ''.join(f'#define FX_BOOT_{name} {value:#x}\n' for name,value in fields.items())
    (out/'card_boot_profile.h').write_text(
        '#include <stdint.h>\n'+macros+ddr_macros+f"#define FX_BOOT_DRIVE '{boot_drive}'\n"
        f'#define FX_BOOT_TARGET "{port_tag}"\n'
        f'#define FX_BOOT_PAYLOAD_PATH "{boot_drive}:\\\\FENESTRA\\\\{boot_name}"\n'
        f'static const uint8_t fx_boot_application_sha[32]={{{identity}}};\n', encoding='ascii')
    trampoline = out/'boot_trampoline.S'
    trampoline.write_text(
        '.section .text.card_boot_entry,"ax",%progbits\n.global fx_card_boot_entry\n'
        'fx_card_boot_entry:\nb fx_card_boot_dispatch\n'
        '.text\n.global fx_card_boot_original\nfx_card_boot_original:\n'
        f'.inst {first:#x}\nb fx_card_boot_continue\n', encoding='ascii')
    return site, trampoline


def run(*command, timeout=120):
    return subprocess.run(command, cwd=ROOT, check=True, timeout=timeout, text=True,
                          stdout=subprocess.PIPE).stdout


def link_loader(out, trampoline, continuation, *, timeout=120):
    cc, ld, objcopy, nm = (shutil.which(name) for name in ('clang','ld.lld','llvm-objcopy','llvm-nm'))
    if not all((cc,ld,objcopy,nm)):
        raise RuntimeError('clang, ld.lld, llvm-objcopy and llvm-nm are required')
    sources = [ROOT/'src'/name for name in ('card_boot_entry.c','card_boot_native.c','card_payload.c','memory.c')]
    objects = []
    for source in (*sources,trampoline):
        obj = out/(source.stem+'.o')
        flags = ['-std=c11','-Oz','-flto','-moutline','-Wall','-Wextra','-Werror','-Wconversion','-Wshadow',
                 '-DFX_FREESTANDING=1','-DFX_RAM_TINY=1','-ffreestanding','-fno-builtin','-mgeneral-regs-only',
                 '-mstrict-align','-fno-stack-protector','-fno-asynchronous-unwind-tables',
                 '-ffunction-sections','-fdata-sections'] if source.suffix == '.c' else []
        run(cc,'--target=aarch64-none-elf',*flags,'-I',ROOT/'include','-I',out,'-c',source,'-o',obj,timeout=timeout)
        objects.append(obj)
    script = out/'bootstrap.ld'
    script.write_text(f'''ENTRY(fx_card_boot_entry)
SECTIONS {{
  . = {LOADER:#x};
  .text : {{ KEEP(*(.text.card_boot_entry)) *(.text*) }}
  .rodata : {{ *(.rodata*) }}
  .data : {{ *(.data*) }}
  .bss : {{ *(.bss*) *(COMMON) }}
  ASSERT(. <= {CONTROL:#x}, "loader exceeds its reservation")
  ASSERT(SIZEOF(.data) + SIZEOF(.bss) == 0, "loader needs initialized storage")
  /DISCARD/ : {{ *(.comment) *(.eh_frame*) *(.note*) }}
}}
''', encoding='ascii')
    elf, binary = out/'bootstrap.elf', out/'bootstrap.bin'
    run(ld,'-m','aarch64elf','-T',script,'--no-undefined','--gc-sections',
        f'--defsym=fx_card_boot_continue={continuation:#x}',*objects,'-o',elf,timeout=timeout)
    run(objcopy,'-O','binary',elf,binary,timeout=timeout)
    [entry] = [int(line.split()[0],16) for line in run(nm,'--defined-only',elf,timeout=timeout).splitlines()
               if line.endswith(' fx_card_boot_entry')]
    image = binary.read_bytes()
    if entry != LOADER or not 0 < len(image) <= CONTROL-LOADER:
        raise ValueError('invalid loader address or image size')
    return image


def build(target, firmware, output, *, emit_main=False, overwrite=False, timeout=120):
    profile, original = load(target, firmware)
    out = prepare_output_dir(output, root=ROOT, overwrite=overwrite, create=True)
    site, trampoline = native_inputs(target, profile, original, out)
    loader = link_loader(out, trampoline, site+4, timeout=timeout)
    offset, start = site-BASE, LOADER-BASE
    instruction = branch(site, LOADER)
    candidate = bytearray(original)
    candidate[start:start+len(loader)] = loader
    candidate[offset:offset+4] = instruction
    spans = sorted([(start, start+len(loader)), (offset, offset+4)])
    zplugin_name = profile['zplugin']['loader_name']
    zp = build_target_zplugin(target, original, candidate, out/zplugin_name, spans=spans)
    report = dict(fenestra_version=FENESTRA_VERSION, target=target, loader_abi=3,
                  boot_drive=profile.get('boot_drive', 'A'), boot_file='FENESTRA/'+boot_filename(profile['sha256']),
                  original_sha256=profile['sha256'], candidate_sha256=sha(candidate),
                  loader_address=LOADER, loader_bytes=len(loader),
                  loader_capacity=CONTROL-LOADER, loader_headroom_bytes=(CONTROL-LOADER)-len(loader),
                  loader_sha256=sha(loader),
                  branch_site=site, branch_word=instruction.hex(),
                  zplugin_file=zplugin_name, zplugin_bytes=zp['file_bytes'],
                  zplugin_sha256=zp['file_sha256'], zplugin_records=zp['records'],
                  zplugin_touched_units=zp['touched_units'], flashable=False)
    if emit_main:
        (out/'bootstrap.main').write_bytes(candidate)
    (out/'build.json').write_text(json.dumps(report,indent=2)+'\n', encoding='ascii')
    return report
