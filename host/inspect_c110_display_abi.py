"""Pin the C1.10 native GUI/OpenVG bindings to independent ROM evidence."""
import hashlib
import json
from pathlib import Path
from profile_registry import c110_display_abi_meta, c110_display_abi_specs, default_target

ROOT=Path(__file__).resolve().parents[1]
BASE=0x40160000
TARGET_SPECS=c110_display_abi_specs(ROOT)
_TARGET_META=c110_display_abi_meta(ROOT)
_DEFAULT_TARGET=default_target(ROOT)
SOURCE_SHA=_TARGET_META[_DEFAULT_TARGET]['analysis_capture_sha256']
FUNCTIONS,CALLER_RANGES,_=TARGET_SPECS[_DEFAULT_TARGET]


def inspect(original=None,target=None):
    if original is None:raise ValueError('explicit original application bytes required')
    if target is None:target=_DEFAULT_TARGET
    from platform_profiles import PROFILES
    if target not in TARGET_SPECS:raise ValueError('unknown ZR display ABI target')
    fns,callers,label=TARGET_SPECS[target]
    digest=hashlib.sha256(original).hexdigest()
    cap_sha=_TARGET_META.get(target,{}).get('analysis_capture_sha256')
    allowed=(cap_sha,PROFILES[target]['sha256']) if cap_sha else (PROFILES[target]['sha256'],)
    if digest not in allowed:raise ValueError(target+' ROM pin differs')
    def window(address,size):
        start=address-BASE
        if not 0<=start<0x16e7000-size:raise ValueError('outside executable text')
        data=original[start:start+size]
        return {'address':hex(address),'bytes':size,'hex':data.hex(),'sha256':hashlib.sha256(data).hexdigest()}
    return {'target':label,'rom_sha256':digest,
        'scope':'offline original native instructions; physical calling contract remains unqualified',
        'public_Nikon_SDK':False,'binding_origin':label+' native callers; Z7 addresses not reused',
        'OpenVG_API_identity':'inferred from standard constants/prototypes and native VGU calls',
        'OpenVG_reference':'https://raw.githubusercontent.com/KhronosGroup/OpenVG-Registry/main/api/1.1/openvg.h',
        'functions':{name:window(address,32) for name,address in fns.items()},
        'callers':{name:window(address,size) for name,(address,size) in callers.items()}}


