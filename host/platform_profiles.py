"""Independent firmware identities and named ABI bindings, owned implementation.

Generated fingerprints come from a complete hash-pinned original image. A
generated fingerprint is not evidence of an ABI: the references below name
the existing original-code ABI checks. No NLoader source is used.
"""
import hashlib
import json
import struct
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=0x40160000
FENESTRA_VERSION='1.0.0'
FENESTRA_RELEASE='v1.0'
PORTABLE_MODULE_IDENTITY='291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7'

SHARED_BOOT_FILENAME='BOOT.BIN'

def firmware_tag(sha256_hex:str)->str:
    if not isinstance(sha256_hex,str) or len(sha256_hex)!=64:raise ValueError('expected 64-hex SHA-256')
    bytes.fromhex(sha256_hex)
    return sha256_hex[:6].upper()

def boot_filename(sha256_hex:str='')->str:
    """Single shared byte-identical Core filename on slot 0 (FENESTRA/BOOT.BIN)."""
    if sha256_hex:
        firmware_tag(sha256_hex)
    return SHARED_BOOT_FILENAME

def port_target_tag(target:str,sha256_hex:str)->str:
    return f'P_{firmware_tag(sha256_hex)}'

def validate_unique_firmware_tags(profiles=None)->dict:
    """Reject colliding 24-bit per-firmware card tags across profiles (DIST-03)."""
    table=PROFILES if profiles is None else profiles
    seen={}
    for name,cfg in sorted(table.items()):
        tag=firmware_tag(cfg['sha256'])
        if tag in seen and table[seen[tag]]['sha256']!=cfg['sha256']:
            raise ValueError(f'24-bit firmware tag collision {tag}: {seen[tag]} vs {name}')
        seen[tag]=name
    return seen
def native_optimization(source):
    """Shared size policy for cold control/UI code; native hot paths stay O2."""
    cold=('src/platform.c','src/platform_bindings.c','src/platform_ui_events.c',
        'src/platform_ui_snapshot.c','src/platform_ui_store.c','src/platform_native.c','src/binding_store.c',
        'src/native_ui.c','src/native_ui_build.c','src/native_ui_values.c',
        'src/native_ui_routes.c','src/native_ui_pager.c','src/native_ui_editor.c','src/tasks.c',
        'src/native_resources.c','src/native_res_files.c','src/native_res_mapping.c',
        'src/native_res_events.c','src/worker_wait.c','src/capacity.c','src/slot_pool.c',
        'src/module_manager.c','src/native_modules.c',
        'src/platform/common/port_card.c','src/platform/common/port_module_stage.c',
        'src/platform/common/port_services.c','src/platform/common/port_state.c',
        'src/platform/common/port_ptp_shell.c','src/platform/common/port_observation.c',
        'src/platform/common/port_loader.c',
        'src/platform/common/port_lifecycle.c','src/platform/common/port_about_ui.c',
        'src/platform/common/port_module_ui.c','src/platform/common/port_menu_ui.c',
        'src/platform/z9_c532/hal_profile.c','src/platform/z63_c201/hal_profile.c',
        'src/platform/zr_c110/hal_profile.c',
        'src/startup.c','src/startup_files.c','src/startup_service.c',
        'src/debug.c','src/observation.c','src/settings.c',
        'src/native_nor_redirect.c','src/native_nor.c','src/native_nor_cpu.c',
        'src/native_rtos.c','src/native_linux.c','src/native_rtos_monitor.c',
        'src/hook_vm.c','src/hooks.c','src/module.c','src/services.c','src/module_bus.c',
        'src/ui_document.c',
        'src/overlay.c','src/overlay_bulk.c','src/overlay_file.c',
        'src/native_scene.c','src/native_display.c','src/native_display_restore.c','src/native_display_vg.c','src/native_font.c',
        'src/native_menu.c','src/native_ui_reader.c','src/native_editor.c',
        'src/extensions.c','src/extensions_providers.c','src/extensions_streams.c','src/ptp.c','src/resident.c','src/mmu_geometry.c','src/native_mmu_engine.c',
        'src/nvm_virtual.c','src/nvm_virtual_codec.c','src/card_safe_format.c','src/core_runtime.c')
    return '-Oz' if source in cold else '-O2'

from profile_registry import platform_profiles as _load_platform_profiles
from profile_registry import ui_condition_abi as _load_ui_condition_abi

PROFILES = _load_platform_profiles(ROOT)

REQUIRED_BUILD_DESCRIPTOR_KEYS=(
 'builder','candidate_file','candidate_sha_key','elf_file','bin_file',
 'debug_identity_header','debug_identity_symbol','card_port_attach',
 'verify_mode','native_namespace')

def target_build_descriptor(target:str)->dict:
    if target not in PROFILES or 'build' not in PROFILES[target]:
        raise ValueError(f'missing build descriptor for target {target!r}')
    desc=PROFILES[target]['build']
    missing=[k for k in REQUIRED_BUILD_DESCRIPTOR_KEYS if k not in desc]
    if missing:
        raise ValueError(f'incomplete build descriptor for {target!r}: {missing}')
    return desc

def validate_target_descriptors(profiles=None)->dict:
    """Validate that every registered profile declares a complete BUILD-10 target descriptor."""
    table=PROFILES if profiles is None else profiles
    validate_unique_firmware_tags(table)
    out={}
    for name,cfg in sorted(table.items()):
        desc=cfg.get('build')
        if not isinstance(desc,dict):
            raise ValueError(f'target {name!r} missing build descriptor')
        missing=[k for k in REQUIRED_BUILD_DESCRIPTOR_KEYS if k not in desc]
        if missing:
            raise ValueError(f'target {name!r} build descriptor missing keys: {missing}')
        if desc['verify_mode']=='standard-core' and 'core_hooks' not in desc:
            raise ValueError(f'standard-core target {name!r} missing core_hooks')
        if 'card_boot_hooks' not in cfg or len(cfg['card_boot_hooks'])!=3:
            raise ValueError(f'target {name!r} missing 3-tuple card_boot_hooks')
        if 'card_capacity' not in cfg:
            raise ValueError(f'target {name!r} missing card_capacity')
        if 'ptp_identity' not in cfg:
            raise ValueError(f'target {name!r} missing ptp_identity')
        if desc['verify_mode']=='standard-core' and not desc.get('core_hooks'):
            raise ValueError(f'target {name!r} standard-core verify_mode requires non-empty core_hooks')
        ns=desc['native_namespace']
        for nk in ('root','navigate','apply','prefix','image','code'):
            if nk not in ns:
                raise ValueError(f'target {name!r} native_namespace missing {nk!r}')
        out[name]=desc
    return out

# Independently observed original dispatcher ABI. These are mid-function
# instruction windows, never exported as callable named bindings. The source
# page is x20; selected 32-byte event is x22; x0 is NOT a page argument.
UI_CONDITION_ABI = _load_ui_condition_abi(ROOT)

def verify_ui_condition_abi(target,data):
    if target not in UI_CONDITION_ABI:raise ValueError('unknown native condition ABI')
    address,size,digest=UI_CONDITION_ABI[target];at=address-BASE;original=data[at:at+size];expected=original.hex()
    if len(original)!=size or hashlib.sha256(original).hexdigest()!=digest:raise ValueError('native condition caller ABI differs')
    return dict(schema='fenestra.native-condition/v1',source_page='x20',selected_event='x22',
                ordinary_arguments=False,dispatcher_window=hex(address),original=expected,
                condition_call=hex(address+0xa4),return_address=hex(address+0xa8),
                evidence='docs/porting.md')

def compute_namespace_base(stop_selector):
    """Dynamic collision-free Fenestra page namespace base (SL-32).

    Preserves 0x7000 for cameras whose stock stop < 0x7000, and shifts upward
    on 0x100 alignment for future cameras with larger stock page tables.
    """
    aligned=(int(stop_selector)+0x1ff)&~0xff
    return aligned if aligned>0x7000 else 0x7000

def verify_page_namespace(profile,data):
    """Check the full fixed native array, including gaps, dialogs and live view.

    The stop selector is independently bound by each original navigator. It is
    NOT the first gap or the end of the consecutive kind-2 menu prefix.
    """
    layout=profile['native_pages'];counts={};gaps=[]
    base=int(profile.get('namespace_base') or compute_namespace_base(layout['stop']))
    if not 0<layout['stop']<base or base+0x2500>0xffff:raise ValueError('native page range overlaps extensions')
    for page in range(1,layout['stop']):
        identity=struct.unpack_from('<I',data,layout['first']+(page-1)*96)[0]
        kind=identity&65535;counts[kind]=counts.get(kind,0)+1
        if not identity:gaps.append(page)
        elif identity>>16!=page or kind not in (2,3,5):raise ValueError('native page array differs')
    if counts!=layout['kinds']:raise ValueError('native page kinds/counts differ')
    delta=base-0x7000
    return dict(first_file=layout['first'],native_slots=layout['stop']-1,kinds=counts,gaps=gaps,
                fenestra=base,wonderlantern=base+1,module_base=0x7100+delta,module_limit=0x9500+delta,
                manager_base=0x704a+delta,startup_auto=0x705c+delta,extension_limit=0x9500+delta,collision_free=True)

def verify_card_capacity(target,data):
    """Independent original call chain and FCB bound, not a runtime free count."""
    cfg=PROFILES.get(target,{}).get('card_capacity')
    if not cfg:raise ValueError('unverified native card capacity profile')
    chain,loop,error=cfg['chain'],cfg['loop'],cfg['error']
    for address,destination in chain:
        word=struct.unpack_from('<I',data,address-BASE)[0]
        displacement=word&0x03ffffff
        if displacement&(1<<25):displacement-=1<<26
        if word>>26!=0x25 or address+4*displacement!=destination:
            raise ValueError('original file allocation chain differs')
    # CMP X21,#30 / B.LO (or B.NE) loop; MOV W21,#0x901 / MOVK W21,#0x8000,LSL#16.
    if struct.unpack_from('<II',data,loop-BASE) not in ((0xf1007abf,0x54ffff43),(0xf1007abf,0x54ffff41)):raise ValueError('original FCB limit differs')
    if struct.unpack_from('<II',data,error-BASE)!=(0x52812035,0x72b00015):raise ValueError('original FCB exhaustion code differs')
    return dict(name='camera.card.streams.a',limit=30,exhausted='0x80000901',
        call_chain=[dict(call=hex(a),target=hex(b)) for a,b in chain],loop=hex(loop),error=hex(error),
        coverage='partial; original callers and raw native calls untracked',free_capacity_known=False)

def read_stock_application(profile,firmware):
    """Read an installed EG/MAIN image, a 64/128/256 MiB P0 NOR dump, or an EG+CRC16 member."""
    path=Path(firmware)
    size=path.stat().st_size
    expected_len=profile['bytes']
    chip_base=profile.get('zplugin',{}).get('base',BASE-0x40000000)
    with path.open('rb') as f:
        if size in (0x4000000,0x8000000,0x10000000) and chip_base+expected_len<=size:
            f.seek(chip_base)
            data=f.read(expected_len)
        elif size==expected_len:
            data=f.read(expected_len)
        elif size==expected_len+2:
            from binascii import crc_hqx
            data=f.read(expected_len)
            tail=f.read(2)
            if len(tail)!=2 or crc_hqx(tail,crc_hqx(data,0))!=0:
                raise ValueError('application CRC16 member check failed')
        else:
            raise ValueError('wrong original application length')
    if len(data)!=expected_len:raise ValueError('wrong original application length')
    return data

def load(target,firmware):
    if target not in PROFILES:raise ValueError('unknown platform profile')
    p=PROFILES[target]
    data=read_stock_application(p,firmware)
    if hashlib.sha256(data).hexdigest()!=p['sha256']:raise ValueError('wrong original firmware identity')
    verify_page_namespace(p,data)
    verify_ui_condition_abi(target,data)
    verify_card_capacity(target,data)
    return p,data

def _thin_bindings_prefix(p,data,origin,length,solid_end,nor_access,nor_resource,nor_cpu,latched_entries):
    rom_rows=[
        '{'+json.dumps(name)+',FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,'+
        hex(address)+'ull,{'+','.join(map(str,data[address-BASE:address-BASE+16]))+'}},'
        for name,address in p['functions'].items()
    ]+[
        '{'+json.dumps(name)+',FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'+
        str(size)+','+hex(address)+'ull,{0}},'
        for name,(address,size) in p['tables'].items()
    ]
    thin_latched=latched_entries if latched_entries else '{0u,0u,0u}'
    return [
        '/* Generated from a complete pinned original image (FxCorePort v4 pure-data branch). */',
        '#ifdef FX_CARD_PORT_INPUTS',
        '#include "fenestra_port_services.h"',
        f'static const FxNorLatchedSlot fx_port_nor_latched_slots[]={{{thin_latched}}};',
        'static const FxPortNorBoardSpec fx_port_nor_board_spec={',
        f'    .nor_origin=UINT64_C({origin}),.nor_length=UINT64_C({length}),',
        f'    .request_mutex=(uintptr_t)UINT64_C({nor_access["request_mutex"]}),',
        f'    .try_lock=(uintptr_t)UINT64_C({nor_access["try_lock"]}),',
        f'    .unlock=(uintptr_t)UINT64_C({nor_access["unlock"]}),',
        f'    .describe=(uintptr_t)UINT64_C({nor_resource["describe"]}),',
        f'    .max_resource={nor_resource["limit"]}u,.latched_count={len(nor_resource["latched_slots"])}u,',
        f'    .code_begin=UINT64_C({nor_cpu["code_begin"]}),.code_end=UINT64_C({solid_end}),',
        '    .latched_slots=fx_port_nor_latched_slots,',
        '};',
        'static const FxNamedBinding fx_port_rom_bindings[]={',
        *rom_rows,
        '};',
        '#define FX_PORT_ROM_BINDING_COUNT ((uint32_t)(sizeof(fx_port_rom_bindings)/sizeof(fx_port_rom_bindings[0])))',
        '#else',
    ]


def _port_about_defines(p):
    port_version=p.get('port_version',FENESTRA_VERSION)
    port_author=p.get('port_author','Xizhe Wang')
    port_copyright=p.get('port_copyright',f'Copyright (c) 2026 {port_author}')
    return [
        '#define FX_TARGET_PORT_VERSION '+json.dumps(port_version),
        '#define FX_TARGET_PORT_AUTHOR '+json.dumps(port_author),
        '#define FX_TARGET_PORT_COPYRIGHT '+json.dumps(port_copyright),
    ]


def generate(target,firmware,output,overwrite=False):
    from file_io import prepare_output_dir
    from inspect_nor_layout import decode_layout
    from inspect_nor_access import verify_nor_access
    from inspect_nor_resource import verify_nor_resource
    from inspect_nor_cpu import verify_nor_cpu
    p,data=load(target,firmware)
    out=prepare_output_dir(output,root=ROOT,overwrite=overwrite,create=True)
    records=[];lines=['/* Generated from a complete pinned original image. */',
                     'static const FxNamedBinding fx_target_bindings[]={']
    nor=decode_layout(data,p['nor_layout_offset'],BASE)
    nor_access=verify_nor_access(target,data)
    nor_resource=verify_nor_resource(target,data)
    nor_cpu=verify_nor_cpu(target,data)
    origin=nor[0]['mapped_start'];length=nor[-1]['mapped_end']-origin
    [solid_end]=[row['mapped_end'] for row in nor if row['name']=='SOLID']
    lines.insert(1, '#include "fenestra_nor_sdk.h"\n'
        'static const FxNorNative fx_target_nor={.window={'
        f'{{UINT64_C({origin}),UINT64_C({origin}),0u,UINT64_C({length})}},'
        '{(void *)&fx_target_nor.guard,fx_nor_guarded_words}},.guard={'
        f'(const volatile int32_t *)UINT64_C({nor_access["request_mutex"]}),'
        f'(int32_t (*)(int32_t))UINT64_C({nor_access["try_lock"]}),'
        f'(int32_t (*)(int32_t))UINT64_C({nor_access["unlock"]}),'
        '{NULL,fx_native_nor_read_words}}};\n'
        'static const FxNorApi fx_target_nor_api={\n'
        '    .abi=1u,.bytes=sizeof(FxNorApi),.region=fx_overlay_ranges_region,\n'
        '    .ranges_init=fx_overlay_ranges_init_io,.ranges_verify=fx_overlay_ranges_verify_io,\n'
        '    .window_read=fx_nor_window_read,.view_init=fx_nor_view_init,\n'
        '    .view_read=fx_nor_view_read,.view_apply=fx_nor_view_apply,.store_init=fx_nor_store_init,\n'
        '    .publish=fx_nor_store_publish,.open=fx_nor_store_open,.read=fx_nor_lease_read,\n'
        '    .apply=fx_nor_lease_apply,.close=fx_nor_store_close,.collect=fx_nor_store_collect,\n'
        '    .image_begin=fx_nor_image_begin,.image_step=fx_nor_image_step,.image_borrow=fx_nor_image_borrow,\n'
        '    .image_cancel=fx_nor_image_cancel,.image_finish=fx_nor_image_finish\n};\n'
        'static FxResult fx_target_nor_resource(void *context,uint32_t op,const FxNamedBinding *binding,'
        'FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {\n'
        '    (void)context;return fx_native_nor_resource(&fx_target_nor,op,binding,owner,token,cookie,q,a);\n}')
    lines.append('{"camera.nor",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_target_nor_resource,{0}},')
    records.append(dict(name='camera.nor',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/native_nor.c:fx_native_nor_resource',read_only=True))
    lines.append('{"camera.nor.window",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'
                 'sizeof(FxNorWindow),(uintptr_t)&fx_target_nor.window,{0}},')
    records.append(dict(name='camera.nor.window',kind='table',abi='native-FxNorWindow',version=1,
                        bytes=48,native_provider=True,read_only=True,lifetime='Port; retained through reboot'))
    lines.append('{"camera.nor.api",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'
                 'sizeof(FxNorApi),(uintptr_t)&fx_target_nor_api,{0}},')
    records.append(dict(name='camera.nor.api',kind='table',abi='native-FxNorApi',version=1,
                        bytes=160,native_provider=True,read_only=True,lifetime='Core; retained through reboot'))
    # Card Ports install the independently checked getter, copier, and XIP routes.
    # Legacy monolithic builds do not advertise a device whose routes are absent.
    latched_entries=','.join(f'{{{row["resource"]}u,0u,(uintptr_t)UINT64_C({row["slot"]:#x})}}'
                             for row in nor_resource['latched_slots'])
    lines.insert(2, '#ifdef FX_CARD_NOR_REDIRECT\n#include "fenestra_nor_redirect_port.h"\n'
        '#include "fenestra_nor_cpu_native.h"\n'
        'extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;\n'
        f'static const FxNorLatchedSlot fx_target_nor_latched_slots[]={{{latched_entries}}};\n'
        'static const FxNorRedirectPort fx_target_nor_redirect={&fx_target_nor.window,'
        f'(uint32_t (*)(uint32_t,FxNorResourceInfo *))UINT64_C({nor_resource["describe"]}),'
        f'{nor_resource["limit"]}u,'
        f'fx_native_nor_cpu_make_port,&fx_card_nor_cpu_profile,'
        f'UINT64_C({nor_cpu["code_begin"]}),UINT64_C({solid_end}),'
        f'fx_target_nor_latched_slots,{len(nor_resource["latched_slots"])}u,'
        f'fx_native_nor_bulk_read,&fx_target_nor}};\n'
        'static FxResult fx_target_nor_redirect_resource(void *context,uint32_t op,const FxNamedBinding *binding,'
        'FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {\n'
        '    (void)context;(void)binding;return fx_native_nor_redirect_resource(&fx_target_nor_redirect,op,owner,token,cookie,q,a);\n}'
        '\n#endif')
    lines+=['#ifdef FX_CARD_NOR_REDIRECT',
        '{"camera.nor.redirect",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING|FX_SDK_NATIVE,0,(uintptr_t)fx_target_nor_redirect_resource,{0}},',
        '#endif']
    records.append(dict(name='camera.nor.redirect',kind='device',abi='device',version=1,
        native_provider=True,conditional='FX_CARD_NOR_REDIRECT',origin='src/nor_redirect.c',
        scope='unified rootless global SOLID + SNOR_USER NOR substitution (CPU XIP, DMA copy_submit, resource cache + latched pointers, external .nor)'))
    lines.insert(1, '#include "platform_port_profile.h"\n#include "fenestra_port_card_shim.h"')
    for name,address in p['functions'].items():
        at=address-BASE;original=data[at:at+16]
        if at<0 or len(original)!=16 or not any(original):raise ValueError('missing native function '+name)
        records.append(dict(name=name,kind='function',abi='aapcs64-u64x8',address=hex(address),original=original.hex(),version=1))
        lines.append('{'+json.dumps(name)+',FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,'+
                     hex(address)+'ull,{'+','.join(map(str,original))+'}},')
    for name,(address,size) in p['tables'].items():
        records.append(dict(name=name,kind='table',abi='bytes',address=hex(address),bytes=size,version=1,
                            original=None,note='original keyboard page; geometry only, business callbacks must be replaced' if name=='camera.ui.editor.template' else 'original native correction records' if name=='camera.video.correction.records' else 'BSS pointer storage; populated by original initialization'))
        lines.append('{'+json.dumps(name)+',FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'+
                     str(size)+','+hex(address)+'ull,{0}},')
    lines.insert(1,'#include "fenestra_native_editor.h"')
    lines.append('{"camera.ui.editor.page.build",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_editor_build,{0}},')
    records.append(dict(name='camera.ui.editor.page.build',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_editor.c:fx_native_editor_build',original=None))
    lines.insert(1,'extern int64_t fx_native_irq_mailbox(uintptr_t,uintptr_t);')
    lines.append('{"rtos.irq.mailbox",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_irq_mailbox,{0}},')
    records.append(dict(name='rtos.irq.mailbox',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_res_events.c:fx_native_irq_mailbox',original=None))
    lines.insert(1,'extern int64_t fx_native_event_signal(uintptr_t,uint32_t);')
    lines.append('{"rtos.event.signal",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_event_signal,{0}},')
    records.append(dict(name='rtos.event.signal',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_res_events.c:fx_native_event_signal',original=None))
    lines.append('{"core.context",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_context,{0}},')
    records.append(dict(name='core.context',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/platform_native.c:fx_native_context',original=None))
    lines.append('{"core.translation",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_translation,{0}},')
    records.append(dict(name='core.translation',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/platform_native.c:fx_native_translation',original=None))
    for name in ('core.providers','core.streams','core.logs','core.time','core.self'):
        lines.append('{"%s",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_extensions_resource,{0}},'%name)
        records.append(dict(name=name,kind='device',abi='device',version=1,native_provider=True))
    for name,kind,abi,cap in [('core.schedule','DEVICE','DEVICE','QUERY'),('core.critical','DEVICE','DEVICE','NATIVE'),('rtos.mappings','DEVICE','DEVICE','NATIVE'),('rtos.events','DEVICE','DEVICE','NATIVE'),('core.machine','DEVICE','DEVICE','NATIVE'),('core.memory','DEVICE','DEVICE','MEMORY'),('card.files','DEVICE','DEVICE','FILES'),('core.hooks','HOOK','EVENTS','NATIVE'),('core.tick','HOOK','EVENTS','QUERY'),('core.services','DEVICE','DEVICE','BINDING')]:
        records.append(dict(name=name,kind=kind.lower(),abi=abi.lower(),version=1,native_provider=True))
        lines.append('{'+json.dumps(name)+',FX_BIND_'+kind+',FX_CALL_'+abi+',1,0,FX_SDK_'+cap+',0,1,{0}},')
    lines.insert(1,'extern FxResult fx_account_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);')
    lines.append('{"core.resources",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_account_resource,{0}},')
    records.append(dict(name='core.resources',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/accounting.c:fx_account_resource'))
    lines.insert(1,'extern FxResult fx_capacity_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);')
    lines.append('{"core.capacity",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_capacity_resource,{0}},')
    records.append(dict(name='core.capacity',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/capacity.c:fx_capacity_resource'))
    lines+=['#ifdef FX_NATIVE_SCENE',
            '{"camera.display.scene",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_native_scene_resource,{0}},',
            '#endif']
    lines.insert(1,'#ifdef FX_NATIVE_SCENE\nextern FxResult fx_native_scene_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    records.append(dict(name='camera.display.scene',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_SCENE'))
    lines.insert(1,'#ifdef FX_NATIVE_UI_INPUT\nextern FxResult fx_native_ui_text_input(uint32_t,const char *,uint32_t);\n#endif')
    lines+=['#ifdef FX_NATIVE_UI_INPUT',
            '{"camera.ui.input.text",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_ui_text_input,{0}},',
            '#endif']
    records.append(dict(name='camera.ui.input.text',kind='function',abi='aapcs64-u64x8',version=1,
                        native_builtin=True,conditional='FX_NATIVE_UI_INPUT',
                        origin='src/native_ui_callbacks.c:fx_native_ui_text_input',original=None))
    lines.insert(1,'#ifdef FX_NATIVE_UI_INPUT\nextern FxResult fx_ui_document_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    lines+=['#ifdef FX_NATIVE_UI_INPUT',
            '{"core.ui.document",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_ui_document_resource,{0}},',
            '#endif']
    records.append(dict(name='core.ui.document',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_UI_INPUT',
                        origin='src/ui_document.c:fx_ui_document_resource'))
    lines+=['#ifdef FX_NATIVE_TASKS',
            '{"core.tasks",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_NATIVE,0,(uintptr_t)fx_native_tasks_resource,{0}},',
            '#endif']
    lines.insert(1,'#ifdef FX_NATIVE_TASKS\nextern FxResult fx_native_tasks_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    records.append(dict(name='core.tasks',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_TASKS'))
    tag=firmware_tag(p['sha256'])
    boot_drive=p.get('boot_drive','A')
    ddr_min,ddr_max=p.get('ddr_range',(0xa00000000,0xa40000000))
    rec_id=p.get('build',{}).get('record_identity')
    if rec_id is None:
        rec_id=int(p['sha256'][:8],16)
    lines+=['};', '#define FX_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['sha256'])))+'}',
            '#define FX_TARGET_MODULE_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
            '#define FX_TARGET_MODEL '+json.dumps(p['model']), '#define FX_TARGET_VERSION '+json.dumps(p['version']),
            *_port_about_defines(p), '#define FX_TARGET_TAG '+json.dumps(tag),
            '#define FX_PORT_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
            f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
            f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
            f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
            f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
            f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
            f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
            f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
            '#define FX_TARGET_CARD_STREAM_LIMIT 30u','#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)']
    thin_prefix=_thin_bindings_prefix(p,data,origin,length,solid_end,nor_access,nor_resource,nor_cpu,latched_entries)
    (out/'platform_bindings.h').write_text('\n'.join([*thin_prefix,*lines,'#endif'])+'\n')
    port_header=[
        '/* Generated per-target Port constants from a complete pinned original image. */',
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_TARGET_TAG '+json.dumps(tag),
        '#define FX_TARGET_MODEL '+json.dumps(p['model']),
        '#define FX_TARGET_VERSION '+json.dumps(p['version']), *_port_about_defines(p),
        '#define FX_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['sha256'])))+'}',
        '#define FX_PORT_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{port_target_tag(target,p["sha256"])}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({p["functions"]["camera.card.rename"]:#x})',
    ]
    for k,v in sorted(p.get('port',{}).items()):
        if v>=0x40000000:
            port_header.append(f'#define FX_PORT_{k} UINT64_C({v:#x})')
        else:
            port_header.append(f'#define FX_PORT_{k} {v}u')
    if 'LOCALE_INDEX_ADDR' not in p.get('port',{}):
        port_header.append('#define FX_PORT_LOCALE_INDEX_ADDR 0u')
    port_header.append('#endif')
    (out/'platform_port_profile.h').write_text('\n'.join(port_header)+'\n')
    result=dict(schema='fenestra.named-platform/v1',target=target,model=p['model'],version=p['version'],
                firmware_tag=tag,
                application_sha256=p['sha256'],module_identity=p['module_identity'],bindings=records,
                abi_evidence=p['abi_evidence'],native_namespace=verify_page_namespace(p,data),
                native_condition_abi=verify_ui_condition_abi(target,data),
                native_card_capacity=verify_card_capacity(target,data),
                native_nor_layout=nor,
                native_nor_access=nor_access,
                native_nor_resource=nor_resource,
                native_nor_cpu=nor_cpu,
                runtime_hooks_and_devices_qualified=False,
                registered_native_providers=['core.schedule','core.resources','core.capacity','rtos.mappings','rtos.events','core.machine','core.memory','card.files','core.hooks','core.tick','core.services','camera.nor'])
    (out/'bindings.json').write_text(json.dumps(result,indent=2)+'\n')
    return result
