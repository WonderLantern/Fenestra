"""Export a standalone module SDK from public sources; no firmware required."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from platform_profiles import FENESTRA_RELEASE, FENESTRA_VERSION

ROOT=Path(__file__).resolve().parents[1]
FILES=('LICENSE','EXCEPTIONS.md','NOTICE','docs/compatibility.md',
       'src/memory.c','src/stream.c','src/audio.c','src/frame_broker.c','src/hud.c',
       'host/build_sdk_module.py','host/module_manifest.py','host/pack_module.py','host/nor_file.py','host/module_header.py','host/symbolize_module.py',
       'host/target_c110.py','host/platform_profiles.py','targets/nikon-zr.json')

def export(output):
    output=Path(output).resolve()
    if output.exists() or output.is_symlink():raise ValueError('SDK output must be a new directory')
    names=set(FILES)
    names.update(p.relative_to(ROOT).as_posix() for p in (ROOT/'include').glob('*.h'))
    contents={name:(ROOT/name).read_bytes() for name in sorted(names)}
    contents['build_module.py']=b'import sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path(__file__).resolve().parent/"host"))\nfrom build_sdk_module import main\nif __name__=="__main__":main()\n'
    contents['README.md']=(
        f'# Fenestra standalone module SDK ({FENESTRA_RELEASE})\n\n'
        'Requires Python 3.11+ and LLVM clang/ld.lld. No original firmware or keys are needed.\n\n'
        'Build an external project:\n\n'
        '    python build_module.py /path/to/project/module.c --target zr-c110 --id my_module --output-dir /path/to/new/build\n'
        '    python build_module.py /path/to/project/module.c --portable --id my_module --output-dir /path/to/new/build\n\n'
        'Add `--portable` for cross-camera EL0 SDK modules, `--native` for target-pinned `fenestra_native_entry`, '
        '`--nor <relpath.nor>` to declare external `.nor` overlays, '
        '`--native-stack-bytes` / `--user-stack-bytes` for v3 stack sizing, '
        '`--source` for additional C translation units, '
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
        if output.exists() or output.is_symlink():raise ValueError('SDK output must be a new directory')
        stage.rename(output)
    except BaseException:
        shutil.rmtree(stage,ignore_errors=True)
        raise
    return manifest

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv);result=export(args.output);print(json.dumps({'files':len(result['files'])}))

if __name__=='__main__':main()
