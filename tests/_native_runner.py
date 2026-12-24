"""Portable native/WSL toolchain runner for C sanitizer, QEMU, and Linux helper tests.

On Linux/POSIX hosts, commands execute directly against local tools and the system
temp directory. On Windows hosts, commands dispatch into WSL using
FENESTRA_WSL_DISTRO (or auto-detected via ``wsl -l -q`` unless
``FENESTRA_REQUIRE_EXPLICIT_WSL_DISTRO=1`` is set) and stage temp files under
FENESTRA_TMP_DIR (defaulting to ``tempfile.gettempdir()``).

When a WSL distribution has Windows drive automount disabled (``[automount]
enabled = false``), this module transparently stages referenced host paths into
an isolated per-process directory under ``FENESTRA_WSL_STAGE_ROOT`` (defaulting
to ``/dev/shm`` RAM tmpfs when writable, else ``/tmp``) via ``tar`` and pins
WSL ``TMPDIR`` inside that staging directory, cleaning it up automatically at
interpreter exit. No machine-specific paths or distribution names are embedded
here.
"""
from __future__ import annotations

import atexit
import functools
import io
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import threading
import uuid


_STAGE_LOCK = threading.Lock()
_STAGE_ROOT: str | None = None
_STAGE_REGISTERED: dict[str, Path] = {}
_STAGE_SYNCED_FILES: dict[str, tuple[int, int]] = {}
_STAGE_SYNCED_DIRS: set[str] = set()
_STAGE_SYNCED_DIR_FILES: dict[str, dict[str, tuple[int, int]]] = {}
_STAGE_CLEANUP_REGISTERED = False


def default_tmp_root() -> Path:
    override = os.environ.get('FENESTRA_TMP_DIR')
    base = Path(override) if override else Path(tempfile.gettempdir())
    resolved = base.resolve()

    forbid_raw = os.environ.get('FENESTRA_FORBID_TMP_DRIVES', '').strip()
    if forbid_raw and os.name == 'nt':
        forbidden = {tok.strip().rstrip(':').upper() for tok in forbid_raw.split(',') if tok.strip()}
        drive = resolved.drive.rstrip(':').upper()
        if drive and drive in forbidden:
            raise RuntimeError(
                f'Refusing temp root on disallowed drive {drive}: ({resolved}); '
                'set FENESTRA_TMP_DIR to an allowed drive'
            )

    min_gb_raw = os.environ.get('FENESTRA_MIN_TMP_FREE_GB', '').strip()
    if min_gb_raw:
        min_gb = float(min_gb_raw)
        probe = resolved if resolved.exists() else resolved.parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        free_gb = shutil.disk_usage(probe).free / (1024 ** 3)
        if free_gb < min_gb:
            raise RuntimeError(
                f'Insufficient free space under temp root {probe}: {free_gb:.2f} GiB < {min_gb:.2f} GiB'
            )

    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def is_native_posix() -> bool:
    return os.name != 'nt'


def require_sanitizers() -> bool:
    return os.environ.get('FENESTRA_REQUIRE_SANITIZERS') == '1'


def require_explicit_wsl_distro() -> bool:
    return os.environ.get('FENESTRA_REQUIRE_EXPLICIT_WSL_DISTRO') == '1'


@functools.lru_cache(maxsize=1)
def wsl_distro() -> str | None:
    if is_native_posix():
        return None
    override = os.environ.get('FENESTRA_WSL_DISTRO', '').strip()
    if override:
        return override
    if require_explicit_wsl_distro():
        return None
    if not shutil.which('wsl'):
        return None
    try:
        r = subprocess.run(['wsl', '-l', '-q'], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    raw = r.stdout
    text = raw.decode('utf-16-le', errors='ignore') if b'\x00' in raw else raw.decode('utf-8', errors='ignore')
    distros = [line.strip().lstrip('\ufeff') for line in text.splitlines() if line.strip().lstrip('\ufeff')]
    if not distros:
        return None
    # Prefer a standard LTS distro name when multiple WSL distros are installed.
    for d in distros:
        if d.lower().endswith('noble'):
            return d
    for d in distros:
        if 'noble' in d.lower():
            return d
    for d in distros:
        if 'ubuntu' in d.lower():
            return d
    return distros[0]


def runner_prefix() -> list[str]:
    if is_native_posix():
        return []
    distro = wsl_distro()
    if not distro:
        raise RuntimeError('WSL distro unavailable; set FENESTRA_WSL_DISTRO on Windows')
    return ['wsl', '-d', distro, '--']


def _wsl_subprocess_env(caller_env: dict | None = None) -> dict | None:
    """Use minimal PATH for wsl.exe on Windows to suppress drvfs path-translation spam."""
    if is_native_posix():
        return caller_env
    base = dict(caller_env) if caller_env is not None else dict(os.environ)
    sysroot = base.get('SystemRoot') or r'C:\Windows'
    base['PATH'] = str(Path(sysroot) / 'System32')
    return base


@functools.lru_cache(maxsize=16)
def _wsl_drive_mounted(drive: str) -> bool:
    """Return True if Windows drive letter is actively mounted at /mnt/<drive> in WSL."""
    if is_native_posix():
        return True
    if not wsl_distro():
        return False
    d = drive.lower()
    try:
        r = subprocess.run(
            [*runner_prefix(), 'sh', '-c', f'grep -q " /mnt/{d} " /proc/mounts'],
            env=_wsl_subprocess_env(),
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _cleanup_stage_root() -> None:
    global _STAGE_ROOT
    root = _STAGE_ROOT
    _STAGE_ROOT = None
    if not root or is_native_posix():
        return
    distro = wsl_distro()
    if not distro:
        return
    try:
        subprocess.run(
            ['wsl', '-d', distro, '--', 'rm', '-rf', root],
            env=_wsl_subprocess_env(),
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pass


@functools.lru_cache(maxsize=1)
def _default_wsl_stage_base() -> str:
    override = os.environ.get('FENESTRA_WSL_STAGE_ROOT', '').strip()
    if override:
        return override.rstrip('/')
    if not is_native_posix() and wsl_distro():
        try:
            r = subprocess.run(
                [*runner_prefix(), 'test', '-d', '/dev/shm', '-a', '-w', '/dev/shm'],
                env=_wsl_subprocess_env(),
                capture_output=True,
                timeout=10,
            )
            if r.returncode == 0:
                return '/dev/shm'
        except (OSError, subprocess.SubprocessError):
            pass
    return '/tmp'


def _ensure_stage_root() -> str:
    global _STAGE_ROOT, _STAGE_CLEANUP_REGISTERED
    with _STAGE_LOCK:
        if _STAGE_ROOT is None:
            base = _default_wsl_stage_base()
            _STAGE_ROOT = f'{base}/fx-runner-{os.getpid()}-{uuid.uuid4().hex[:8]}'
            if not _STAGE_CLEANUP_REGISTERED:
                atexit.register(_cleanup_stage_root)
                _STAGE_CLEANUP_REGISTERED = True
        return _STAGE_ROOT


def _tar_bytes_for_entries(entries: list[tuple[str, Path]]) -> bytes:
    """Pack host files/dirs into an uncompressed tar stream with relative POSIX paths."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:') as tf:
        for rel_posix, host_path in entries:
            if host_path.is_dir():
                for child in sorted(host_path.rglob('*')):
                    if not child.is_file() or '__pycache__' in child.parts:
                        continue
                    sub = child.relative_to(host_path).as_posix()
                    data = child.read_bytes()
                    ti = tarfile.TarInfo(name=f'{rel_posix}/{sub}')
                    ti.size = len(data)
                    ti.mode = 0o644
                    tf.addfile(ti, io.BytesIO(data))
            elif host_path.is_file():
                data = host_path.read_bytes()
                ti = tarfile.TarInfo(name=rel_posix)
                ti.size = len(data)
                ti.mode = 0o755 if host_path.suffix in ('.sh', '.elf') else 0o644
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _snapshot_dir_sigs(host_dir: Path) -> dict[str, tuple[int, int]]:
    sigs: dict[str, tuple[int, int]] = {}
    for child in sorted(host_dir.rglob('*')):
        if not child.is_file() or '__pycache__' in child.parts:
            continue
        sub = child.relative_to(host_dir).as_posix()
        st = child.stat()
        sigs[sub] = (st.st_mtime_ns, st.st_size)
    return sigs


def _sync_staged_args(args: list[str]) -> None:
    """Sync any Windows files/dirs referenced via staged WSL paths before exec."""
    if is_native_posix():
        return
    with _STAGE_LOCK:
        stage_root = _STAGE_ROOT
        if not stage_root or not _STAGE_REGISTERED:
            return
        referenced: list[tuple[str, Path]] = []
        seen_wsl: set[str] = set()
        for arg in args:
            if stage_root not in arg:
                continue
            for wsl_path, host_path in _STAGE_REGISTERED.items():
                if wsl_path in arg and wsl_path not in seen_wsl:
                    seen_wsl.add(wsl_path)
                    referenced.append((wsl_path, host_path))

    if not referenced:
        return

    to_pack: list[tuple[str, Path]] = []
    dirs_to_create: set[str] = set()
    new_file_sigs: dict[str, tuple[int, int]] = {}
    new_dirs: set[str] = set()
    updated_dir_sigs: dict[str, dict[str, tuple[int, int]]] = {}

    for wsl_path, host_path in referenced:
        rel = wsl_path.removeprefix(stage_root + '/')
        parent_wsl = wsl_path.rsplit('/', 1)[0]
        dirs_to_create.add(parent_wsl)
        if host_path.is_dir():
            cur_sigs = _snapshot_dir_sigs(host_path)
            if wsl_path not in _STAGE_SYNCED_DIRS:
                to_pack.append((rel, host_path))
                new_dirs.add(wsl_path)
                updated_dir_sigs[wsl_path] = cur_sigs
            else:
                prev_sigs = _STAGE_SYNCED_DIR_FILES.get(wsl_path, {})
                dirty_subs = [sub for sub, sig in cur_sigs.items() if prev_sigs.get(sub) != sig]
                if dirty_subs:
                    for sub in dirty_subs:
                        to_pack.append((f'{rel}/{sub}', host_path / sub))
                    merged = dict(prev_sigs)
                    for sub in dirty_subs:
                        merged[sub] = cur_sigs[sub]
                    updated_dir_sigs[wsl_path] = merged
        elif host_path.is_file():
            st = host_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if _STAGE_SYNCED_FILES.get(wsl_path) != sig:
                to_pack.append((rel, host_path))
                new_file_sigs[wsl_path] = sig

    prefix = runner_prefix()
    dirs_to_create.add(f'{stage_root}/tmp')
    if to_pack:
        payload = _tar_bytes_for_entries(to_pack)
        mkdir_part = ' '.join(f"'{d}'" for d in sorted(dirs_to_create))
        subprocess.run(
            [*prefix, 'sh', '-c', f"mkdir -p '{stage_root}' {mkdir_part} && tar -xf - -C '{stage_root}'"],
            input=payload,
            env=_wsl_subprocess_env(),
            capture_output=True,
            check=True,
            timeout=120,
        )
        with _STAGE_LOCK:
            _STAGE_SYNCED_FILES.update(new_file_sigs)
            _STAGE_SYNCED_DIRS.update(new_dirs)
            _STAGE_SYNCED_DIR_FILES.update(updated_dir_sigs)
    elif dirs_to_create:
        mkdir_part = ' '.join(f"'{d}'" for d in sorted(dirs_to_create))
        subprocess.run(
            [*prefix, 'sh', '-c', f"mkdir -p '{stage_root}' {mkdir_part}"],
            env=_wsl_subprocess_env(),
            capture_output=True,
            check=True,
            timeout=30,
        )


def resolve_tool_command(name: str) -> str:
    """Resolve optional environment-specified overrides for runner tools (e.g. QEMU)."""
    if name == 'qemu-system-aarch64':
        override = os.environ.get('FENESTRA_QEMU_AARCH64', '').strip()
        if override:
            return override
    return name


def _rewrite_tool_args(args: list[str]) -> list[str]:
    qemu_override = os.environ.get('FENESTRA_QEMU_AARCH64', '').strip()
    if not qemu_override:
        return list(args)
    return [qemu_override if a == 'qemu-system-aarch64' else a for a in args]


def to_runner_path(p: Path) -> str:
    resolved_path = p.resolve()
    resolved = str(resolved_path).replace('\\', '/')
    if is_native_posix():
        return resolved
    if len(resolved) >= 2 and resolved[1] == ':':
        drive = resolved[0].lower()
        if _wsl_drive_mounted(drive):
            return f'/mnt/{drive}{resolved[2:]}'
        stage_root = _ensure_stage_root()
        sub = resolved[2:].lstrip('/')
        wsl_path = f'{stage_root}/m/{drive}/{sub}'
        with _STAGE_LOCK:
            _STAGE_REGISTERED[wsl_path] = resolved_path
        return wsl_path
    return resolved


def run_cmd(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    rewritten = _rewrite_tool_args(args)
    _sync_staged_args(rewritten)
    if not is_native_posix():
        kwargs = dict(kwargs)
        kwargs['env'] = _wsl_subprocess_env(kwargs.get('env'))
        stage_root = _STAGE_ROOT
        if stage_root:
            # Pin compiler/tool scratch TMPDIR inside RAM tmpfs stage root (avoids growing WSL ext4.vhdx).
            rewritten = ['env', f'TMPDIR={stage_root}/tmp', *rewritten]
    return subprocess.run([*runner_prefix(), *rewritten], **kwargs)


@functools.lru_cache(maxsize=16)
def tool_available(name: str) -> bool:
    resolved = resolve_tool_command(name)
    if is_native_posix():
        if '/' in resolved:
            return os.path.isfile(resolved) and os.access(resolved, os.X_OK)
        return shutil.which(resolved) is not None
    if not wsl_distro():
        return False
    try:
        probe = ['test', '-x', resolved] if '/' in resolved else ['which', resolved]
        r = subprocess.run(
            [*runner_prefix(), *probe],
            env=_wsl_subprocess_env(),
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


@functools.lru_cache(maxsize=1)
def tsan_available() -> bool:
    if not tool_available('gcc'):
        return False
    try:
        p_res = run_cmd(['gcc', '-print-file-name=libtsan.so'], capture_output=True, text=True, timeout=15)
        if p_res.returncode != 0:
            return False
        lib = p_res.stdout.strip()
        if not lib or lib == 'libtsan.so':
            return False
        r = run_cmd(['test', '-f', lib], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


@functools.lru_cache(maxsize=1)
def runner_is_x86_64() -> bool:
    if is_native_posix():
        return platform.machine().lower() in ('x86_64', 'amd64')
    if not wsl_distro():
        return False
    try:
        r = run_cmd(['uname', '-m'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.strip() == 'x86_64'


def tsan_exec_prefix(include_options: bool = True) -> list[str]:
    prefix: list[str] = []
    if runner_is_x86_64() and tool_available('setarch'):
        prefix += ['setarch', 'x86_64', '-R']
    if include_options:
        prefix += ['env', 'TSAN_OPTIONS=halt_on_error=1:second_deadlock_stack=1']
    return prefix


def asan_exec_prefix() -> list[str]:
    return [
        'env',
        'ASAN_OPTIONS=detect_leaks=1:halt_on_error=1',
        'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1',
    ]


def ensure_gcc_ready(testcase) -> None:
    if tool_available('gcc'):
        return
    if require_sanitizers():
        testcase.fail('gcc required (FENESTRA_REQUIRE_SANITIZERS=1)')
    testcase.skipTest('gcc runner unavailable')


def ensure_tsan_ready(testcase) -> None:
    if tsan_available():
        return
    if require_sanitizers():
        testcase.fail('gcc + libtsan.so required (FENESTRA_REQUIRE_SANITIZERS=1)')
    testcase.skipTest('gcc + libtsan.so runner unavailable')


def ensure_clang_ready(testcase) -> None:
    if tool_available('clang'):
        return
    if require_sanitizers():
        testcase.fail('clang required (FENESTRA_REQUIRE_SANITIZERS=1)')
    testcase.skipTest('clang runner unavailable')


def ensure_qemu_ready(testcase) -> None:
    if tool_available('qemu-system-aarch64'):
        return
    testcase.skipTest('qemu-system-aarch64 runner unavailable')
