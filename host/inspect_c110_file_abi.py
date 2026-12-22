"""Read-only C1.10 filesystem calling-contract evidence; no camera commands."""
import hashlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=0x40160000
PIN='7d81293b5a793f034f15c31554e0ca7b552847da8d15055eec33541c3a509957'
RANGES={
    'mutex_serialized_open_path_flags_attributes':(0x402e883c,0x60),
    'mutex_serialized_close':(0x402e889c,0x48),
    'mutex_serialized_read_fd_buffer_count_out':(0x402e8a0c,0xc4),
    'mutex_serialized_write_fd_buffer_count_out_callback':(0x402e8ad0,0xf8),
    'native_create_truncate_wrapper_uses_0x301':(0x402e8ca0,0x54),
    'open_flags_to_write_create_and_truncate':(0x4090c4f8,0xbc),
    'existing_exclusive_create_returns_0x80000002':(0x40904f9c,0x64),
    'close_updates_directory_and_flushes':(0x4090dc80,0x108),
    'drive_and_backslash_ASCII_path_parser':(0x409136fc,0x58),
    'drive_mount_state_gate':(0x40913620,0x60),
    'ordinary_register_and_mount':(0x40912c70,0xbc),
    'three_device_callbacks_registered':(0x40911ce4,0x74),
    'geometry_and_sector_read_callbacks':(0x40914034,0x58),
    'geometry_callback_and_exfat_type07':(0x40914174,0x58),
    'type07_reads_exfat_boot_region':(0x40912264,0x54),
    'ordinary_drive_unregistration':(0x40913428,0xd4),
    'mutex_serialized_directory_open_path_out_handle':(0x402e8fb8,0x50),
    'mutex_serialized_directory_read_handle_record':(0x402e9068,0x50),
    'mutex_serialized_directory_close_handle':(0x402e90b8,0x48),
    'directory_record_utf16_attributes_size_and_end':(0x40902a5c,0x384),
}
TARGET_RANGES={
    'zr-c110':(RANGES,'Nikon ZR C1.10'),
    'zr-c200':({
        'mutex_serialized_open_path_flags_attributes':(0x402e88e4,0x60),
        'mutex_serialized_close':(0x402e898c,0x48),
        'mutex_serialized_read_fd_buffer_count_out':(0x402e8afc,0xc4),
        'mutex_serialized_write_fd_buffer_count_out_callback':(0x402e8bc0,0xf8),
        'native_create_truncate_wrapper_uses_0x301':(0x402e8d90,0x54),
        'open_flags_to_write_create_and_truncate':(0x4090e410,0xbc),
        'existing_exclusive_create_returns_0x80000002':(0x40906eb0,0x64),
        'close_updates_directory_and_flushes':(0x4090fbec,0x108),
        'drive_and_backslash_ASCII_path_parser':(0x409156bc,0x58),
        'drive_mount_state_gate':(0x409155e0,0x60),
        'ordinary_register_and_mount':(0x40914c30,0xbc),
        'three_device_callbacks_registered':(0x40913ca4,0x74),
        'geometry_and_sector_read_callbacks':(0x40915ff4,0x58),
        'geometry_callback_and_exfat_type07':(0x40916134,0x58),
        'type07_reads_exfat_boot_region':(0x40914224,0x54),
        'ordinary_drive_unregistration':(0x409153e8,0xd4),
        'mutex_serialized_directory_open_path_out_handle':(0x402e90a8,0x50),
        'mutex_serialized_directory_read_handle_record':(0x402e9158,0x50),
        'mutex_serialized_directory_close_handle':(0x402e91a8,0x48),
        'directory_record_utf16_attributes_size_and_end':(0x409048dc,0x384),
    },'Nikon ZR C2.00'),
}
def inspect(data=None,target='zr-c110'):
    if data is None:raise ValueError('explicit original application bytes required')
    from platform_profiles import PROFILES
    if target not in TARGET_RANGES:raise ValueError('unknown ZR file ABI target')
    ranges,label=TARGET_RANGES[target]
    digest=hashlib.sha256(data).hexdigest()
    allowed=(PIN,PROFILES['zr-c110']['sha256']) if target=='zr-c110' else (PROFILES[target]['sha256'],)
    if digest not in allowed:raise ValueError(target+' ROM fingerprint differs')
    return {'target':label,'rom_sha256':digest,'public_Nikon_SDK':False,
        'scope':'independently inferred normal native file APIs; physical camera unqualified',
        'create_flags':'0x101 = write and exclusive create; no replace/append/truncate',
        'path':'A:\\FENESTRA\\fenestra.txt','functions':{name:{'address':hex(a),'bytes':n,
            'hex':data[a-BASE:a-BASE+n].hex(),
            'sha256':hashlib.sha256(data[a-BASE:a-BASE+n]).hexdigest()}
            for name,(a,n) in ranges.items()}}
