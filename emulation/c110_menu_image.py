"""Verify declared C1.10 hooks and restore the complete pinned original image."""
import hashlib
import json
import importlib.util
from pathlib import Path
import sys
_HOST_DIR = str(Path(__file__).resolve().parents[1] / 'host')
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)
from profile_registry import c110_menu_image_configs, c110_menu_image_flags, default_target

BASE=0x40160000
SOURCE_SHA="7d81293b5a793f034f15c31554e0ca7b552847da8d15055eec33541c3a509957"
TARGET_CONFIGS=c110_menu_image_configs()
_TARGET_FLAGS=c110_menu_image_flags()
_DEFAULT_TARGET=default_target()
_DEF_CFG=TARGET_CONFIGS[_DEFAULT_TARGET]
HOOKS=_DEF_CFG['hooks']
PTP_HOOKS=_DEF_CFG['ptp_hooks']
PTP_INFO_HOOKS=_DEF_CFG['ptp_info_hooks']
STARTUP_HOOKS=_DEF_CFG['startup_hooks']
RTOS_HOOKS=_DEF_CFG['rtos_hooks']
NAVIGATION_HOOKS=_DEF_CFG['navigation_hooks']
UI_DISPATCH_HOOKS=_DEF_CFG['ui_dispatch_hooks']
FONT_SCOPE_HOOKS=_DEF_CFG['font_scope_hooks']
OFFICIAL_EG_SHA=_DEF_CFG['sha']


def direct_branch(address,target):
    delta=target-address
    if delta%4 or not -(1<<27)<=delta<(1<<27):raise ValueError('branch out of range')
    return (0x14000000|((delta//4)&0x3ffffff)).to_bytes(4,'little')


def reservation(manifest):
    code=manifest.get('code_bytes',0)
    if not isinstance(code,int) or isinstance(code,bool) or not 0<code<=0x60000:
        raise ValueError('extension size exceeds the independently pinned padding')
    size=0x60000 if code>0x20000 else 0x20000
    if manifest.get('emulator_rom_reservation',{}).get('bytes')!=size:
        raise ValueError('extension reservation differs')
    return size


def verify(payload,manifest_path):
    manifest=json.loads(Path(manifest_path).read_text())
    version=manifest.get('ptp_hook_version',0)
    if version not in (0,1,2):raise ValueError('unknown C1.10 PTP hook version')
    startup=manifest.get('startup_hook_version',0)
    if startup not in (0,1):raise ValueError('unknown startup hook version')
    rtos=manifest.get('rtos_hook_version',0)
    if rtos not in (0,1):raise ValueError('unknown RTOS hook version')
    navigation=manifest.get('navigation_hook_version',0)
    if navigation not in (0,1):raise ValueError('unknown native navigation hook version')
    ui_dispatch=manifest.get('ui_dispatch_hook_version',0)
    if ui_dispatch not in (0,1):raise ValueError('unknown native UI dispatch version')
    font_scope=manifest.get('font_scope_hook_version',0)
    if font_scope not in (0,1,2):raise ValueError('unknown native font scope version')
    target=manifest.get('target',_DEFAULT_TARGET)
    if target not in TARGET_CONFIGS:raise ValueError('unknown ZR menu image target')
    cfg=TARGET_CONFIGS[target]
    flags=_TARGET_FLAGS.get(target,{})
    font_hooks=dict(cfg['font_scope_hooks']) if font_scope else {}
    if font_scope>=2:font_hooks[cfg['font_line_probe'][0]]=cfg['font_line_probe'][1]
    limit=reservation(manifest)
    hooks={**cfg['hooks'],**(cfg['ptp_hooks'] if version else {}),**(cfg['startup_hooks'] if startup else {}),
           **(cfg['ptp_info_hooks'] if version>=2 else {}),
           **(cfg['rtos_hooks'] if rtos else {}),**(cfg['navigation_hooks'] if navigation else {}),
           **(cfg['ui_dispatch_hooks'] if ui_dispatch else {}),**font_hooks}
    kind=manifest.get('source_kind','analysis-capture')
    if kind not in ('analysis-capture','official-c110-eg'):raise ValueError('unknown C1.10 program source kind')
    if not flags.get('supports_analysis_capture') and kind!='official-c110-eg':raise ValueError('only official EG images supported for '+target)
    source_sha=cfg['sha'] if kind=='official-c110-eg' else SOURCE_SHA
    source_bytes=cfg['bytes'] if kind=='official-c110-eg' else 88157336
    if (manifest.get("target_version")!=cfg['version'] or manifest.get("flashable") is not False or
        manifest.get("base_sha256")!=source_sha or manifest.get("original_bytes")!=source_bytes or
        manifest.get("code_address")!="0x401a0000" or
        not 0<manifest.get("code_bytes",0)<=limit or
        len(payload)!=source_bytes or
        hashlib.sha256(payload).hexdigest()!=manifest.get("sha256")):
        raise ValueError("fixed native menu experiment pin differs")
    narrow_set=set(cfg['ui_dispatch_hooks'])|set(font_hooks)
    restored=bytearray(payload);seen=set()
    for change in manifest["changes"]:
        address=int(change["address"],16)
        if address in seen or hooks.get(address)!=change["symbol"]:
            raise ValueError("only declared menu/PTP interfaces may change")
        seen.add(address);at=address-BASE
        before,after=bytes.fromhex(change["before"]),bytes.fromhex(change["after"])
        count=len(before)
        if ((address==0x401a0000 and (count!=manifest['code_bytes'] or any(before))) or
            (address!=0x401a0000 and count!=(4 if address in narrow_set else 16)) or len(after)!=count or payload[at:at+count]!=after):
            raise ValueError("menu build patch bytes differ")
        if address in cfg['ui_dispatch_hooks'] or address in font_hooks:
            target=int(manifest['symbols'][{**cfg['ui_dispatch_hooks'],**font_hooks}[address]],16)
            expected=(int.from_bytes(direct_branch(address,target),'little')|0x80000000).to_bytes(4,'little')
            if not 0x401a0000<=target<0x401a0000+manifest['code_bytes'] or after!=expected:raise ValueError('native UI call differs')
        restored[at:at+count]=before
    if seen!=set(hooks) or hashlib.sha256(restored).hexdigest()!=source_sha:
        raise ValueError("restored C1.10 original bytes differ")
    if any(restored[0x401a0000-BASE:0x401a0000-BASE+limit]):
        raise ValueError('original extension padding differs')
    return manifest
