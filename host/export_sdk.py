"""Export a standalone module SDK from public sources; no firmware required."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from file_io import replace_dir_atomic, rmtree_force, validate_output_dir
from platform_profiles import FENESTRA_RELEASE, FENESTRA_VERSION

ROOT=Path(__file__).resolve().parents[1]
# Declarative target profiles live in targets/*.json and are loaded by
# host/profile_registry.py; targets/nikon-zr.json is retained for legacy
# host/target_c110.py callers.
FILES=('LICENSE','EXCEPTIONS.md','NOTICE','docs/compatibility.md',
       'src/memory.c','src/stream.c','src/audio.c','src/frame_broker.c','src/hud.c',
       'src/sha256.c','src/overlay_ranges.c','src/capture_profile.c','src/records.c','src/video_configuration.c',
       'host/build_sdk_module.py','host/file_io.py','host/module_manifest.py','host/pack_module.py','host/nor_file.py','host/module_header.py','host/symbolize_module.py',
       'host/target_c110.py','host/profile_registry.py','host/platform_profiles.py','targets/nikon-zr.json')

# Explicit public SDK header allowlist (P1-13): excludes all camera-private
# fenestra_c110_*.h, internal Core/Port/Loader/startup/PTP/display/UI headers.
PUBLIC_SDK_HEADERS=(
    'include/fenestra.h',
    'include/fenestra_accounting.h',
    'include/fenestra_accounting_sdk.h',
    'include/fenestra_allocation_observer.h',
    'include/fenestra_api.h',
    'include/fenestra_async.h',
    'include/fenestra_audio.h',
    'include/fenestra_binding_store.h',
    'include/fenestra_bus_sdk.h',
    'include/fenestra_canvas.h',
    'include/fenestra_capacity.h',
    'include/fenestra_capture.h',
    'include/fenestra_critical.h',
    'include/fenestra_critical_sdk.h',
    'include/fenestra_document_sdk.h',
    'include/fenestra_events.h',
    'include/fenestra_events_sdk.h',
    'include/fenestra_extensions.h',
    'include/fenestra_extensions_sdk.h',
    'include/fenestra_file_sdk.h',
    'include/fenestra_frame_broker.h',
    'include/fenestra_hud.h',
    'include/fenestra_manifest.h',
    'include/fenestra_mapping.h',
    'include/fenestra_mapping_sdk.h',
    'include/fenestra_memory.h',
    'include/fenestra_mmu_context.h',
    'include/fenestra_mmu_sdk.h',
    'include/fenestra_module.h',
    'include/fenestra_module_bus.h',
    'include/fenestra_module_index.h',
    'include/fenestra_module_lifecycle.h',
    'include/fenestra_mutex_sdk.h',
    'include/fenestra_native_call.h',
    'include/fenestra_native_hook.h',
    'include/fenestra_native_mapping.h',
    'include/fenestra_native_sdk.h',
    'include/fenestra_nor.h',
    'include/fenestra_nor_file.h',
    'include/fenestra_nor_redirect.h',
    'include/fenestra_nor_sdk.h',
    'include/fenestra_overlay.h',
    'include/fenestra_overlay_ranges.h',
    'include/fenestra_platform.h',
    'include/fenestra_records.h',
    'include/fenestra_resident.h',
    'include/fenestra_resources.h',
    'include/fenestra_scene.h',
    'include/fenestra_scene_sdk.h',
    'include/fenestra_schedule.h',
    'include/fenestra_sdk.h',
    'include/fenestra_semaphore_sdk.h',
    'include/fenestra_services.h',
    'include/fenestra_sha256.h',
    'include/fenestra_slot_pool.h',
    'include/fenestra_stream.h',
    'include/fenestra_tasks.h',
    'include/fenestra_tasks_sdk.h',
    'include/fenestra_time.h',
    'include/fenestra_ui_document.h',
    'include/fenestra_ui_list_sdk.h',
    'include/fenestra_version.h',
    'include/fenestra_video_configuration.h',
    'include/fenestra_video_sdk.h',
)

def export(output,*,overwrite=False):
    output=validate_output_dir(output,root=ROOT,overwrite=overwrite)
    target_files=tuple(sorted(p.relative_to(ROOT).as_posix() for p in (ROOT/'targets').glob('*.json')))
    names=set(FILES) | set(target_files) | set(PUBLIC_SDK_HEADERS)
    contents={name:(ROOT/name).read_bytes() for name in sorted(names)}
    contents['build_module.py']=b'import sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path(__file__).resolve().parent/"host"))\nfrom build_sdk_module import main\nif __name__=="__main__":main()\n'
    contents['README.md']=(
        f'# Fenestra standalone module SDK ({FENESTRA_RELEASE})\n\n'
        'Requires Python 3.11+ and LLVM clang/ld.lld. No original firmware or keys are needed.\n\n'
        'Build an external project:\n\n'
        '    python build_module.py /path/to/project/module.c --target zr-c110 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --target zr-c200 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --target z9-c532 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --target z9-c533 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --target z63-c201 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --portable --id my_module --output-dir /path/to/new/build\n\n'
        'Add `--portable` for cross-camera EL0 SDK modules, `--native` for target-pinned `fenestra_native_entry`, '
        '`--nor <relpath.nor>` to declare external `.nor` overlays, '
        '`--native-stack-bytes` / `--user-stack-bytes` for v3 stack sizing, '
        '`--lifecycle-tier {resident,oneshot,on-demand,dormant}` / `--trigger-mask` for declarative module lifecycle, '
        '`--source` for additional scalar C/C++/asm translation units, '
        '`--optional 0x400000 --simd-source <file.c>` to isolate FP/NEON code behind runtime `FX_SDK_SIMD` checks '
        '(scalar entry/support/`src/memory.c` remain `-mgeneral-regs-only`; `.S`/`.a` inputs are not scanned), '
        '`--library` for static archives, `--include-dir` for external headers, and `--debug` for local symbols. '
        'Include `fenestra_version.h` for version/ABI macros (see `docs/compatibility.md`), '
        'use `src/stream.c` (`fx_stream_*_bounded`), `src/audio.c`, `src/frame_broker.c` (zero-copy multi-consumer leases), '
        'and `src/hud.c` (interactive shooting HUD over `FxScene`) as optional module-side libraries, and pass '
        '`--feature-id` / `--requires` / `--provides` / `--conflicts` to emit `fenestra.module-manifest/v1` metadata '
        'resolved via `host/module_manifest.py`. '
        'Native callbacks and code remain resident until restart.\n'
    ).encode()
    output.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix=f'.{output.name}.stage-',dir=output.parent))
    try:
        for name,data in contents.items():
            path=stage/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
        manifest={'schema':'fenestra.sdk/v1','version':FENESTRA_VERSION,'files':[{'path':name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in sorted(contents.items())]}
        (stage/'SDK-INVENTORY.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
        if not overwrite and os.path.lexists(output):
            raise ValueError('SDK output must be a new directory')
        replace_dir_atomic(stage, output, overwrite=overwrite)
    except BaseException:
        rmtree_force(stage,ignore_errors=True)
        raise
    return manifest

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--overwrite',action='store_true',help='replace an existing --output directory atomically')
    args=parser.parse_args(argv);result=export(args.output,overwrite=args.overwrite);print(json.dumps({'files':len(result['files'])}))

if __name__=='__main__':main()
