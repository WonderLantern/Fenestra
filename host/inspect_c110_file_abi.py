"""Read-only C1.10 filesystem calling-contract evidence; no camera commands."""
import hashlib
from pathlib import Path
from profile_registry import c110_file_abi_meta, c110_file_abi_ranges, default_target

ROOT=Path(__file__).resolve().parents[1]
BASE=0x40160000
TARGET_RANGES=c110_file_abi_ranges(ROOT)
_TARGET_META=c110_file_abi_meta(ROOT)
_DEFAULT_TARGET=default_target(ROOT)
PIN=_TARGET_META[_DEFAULT_TARGET]['analysis_capture_sha256']
RANGES,_=TARGET_RANGES[_DEFAULT_TARGET]
def inspect(data=None,target=None):
    if data is None:raise ValueError('explicit original application bytes required')
    if target is None:target=_DEFAULT_TARGET
    from platform_profiles import PROFILES
    if target not in TARGET_RANGES:raise ValueError('unknown ZR file ABI target')
    ranges,label=TARGET_RANGES[target]
    digest=hashlib.sha256(data).hexdigest()
    cap_sha=_TARGET_META.get(target,{}).get('analysis_capture_sha256')
    allowed=(cap_sha,PROFILES[target]['sha256']) if cap_sha else (PROFILES[target]['sha256'],)
    if digest not in allowed:raise ValueError(target+' ROM fingerprint differs')
    return {'target':label,'rom_sha256':digest,'public_Nikon_SDK':False,
        'scope':'independently inferred normal native file APIs; physical camera unqualified',
        'create_flags':'0x101 = write and exclusive create; no replace/append/truncate',
        'path':'A:\\FENESTRA\\fenestra.txt','functions':{name:{'address':hex(a),'bytes':n,
            'hex':data[a-BASE:a-BASE+n].hex(),
            'sha256':hashlib.sha256(data[a-BASE:a-BASE+n]).hexdigest()}
            for name,(a,n) in ranges.items()}}
