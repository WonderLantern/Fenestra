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
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid


_STAGE_LOCK = threading.Lock()
_STAGE_SYNC_LOCK = threading.Lock()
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


def strict_tests_enabled() -> bool:
    return os.environ.get('FENESTRA_STRICT_TESTS') == '1'


def require_sanitizers() -> bool:
    return os.environ.get('FENESTRA_REQUIRE_SANITIZERS') == '1' or strict_tests_enabled()


def require_qemu() -> bool:
    return os.environ.get('FENESTRA_REQUIRE_QEMU') == '1' or strict_tests_enabled()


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


_WSL_MOUNT_CACHE: dict[str, tuple[float, bool]] = {}


def _wsl_drive_mounted(drive: str) -> bool:
    """Return True if Windows drive letter is actively mounted and readable at /mnt/<drive> in WSL."""
    if is_native_posix():
        return True
    if os.environ.get('FENESTRA_WSL_FORCE_STAGE') == '1' or _STAGE_ROOT is not None:
        return False
    if not wsl_distro():
        return False
    d = drive.lower()
    now = time.monotonic()
    cached = _WSL_MOUNT_CACHE.get(d)
    if cached is not None and (now - cached[0]) < 10.0:
        return cached[1]
    try:
        r = subprocess.run(
            [*runner_prefix(), 'sh', '-c', f'grep -q " /mnt/{d} " /proc/mounts && test -d "/mnt/{d}/."'],
            env=_wsl_subprocess_env(),
            capture_output=True,
            timeout=15,
        )
        ok = r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _WSL_MOUNT_CACHE[d] = (now, ok)
    return ok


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


_LOCAL_INCLUDE_RE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
_LOCAL_INCLUDE_EXTS = frozenset({'.c', '.h', '.inc', '.s', '.cc', '.cpp'})


def _collect_local_includes(host_file: Path, wsl_file: str, stage_root: str, seen: set[Path]) -> list[tuple[str, Path]]:
    """Discover existing relative quoted #include targets alongside a staged C/header file."""
    if host_file.suffix.lower() not in _LOCAL_INCLUDE_EXTS:
        return []
    try:
        text = host_file.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return []
    found: list[tuple[str, Path]] = []
    wsl_parent = posixpath.dirname(wsl_file)
    stage_prefix = stage_root + '/m/'
    for raw_inc in _LOCAL_INCLUDE_RE.findall(text):
        inc = raw_inc.replace('\\', '/').strip()
        if not inc or inc.startswith('/'):
            continue
        try:
            cand = (host_file.parent / inc).resolve()
        except OSError:
            continue
        if cand in seen or not cand.is_file():
            continue
        cand_wsl = posixpath.normpath(posixpath.join(wsl_parent, inc))
        if not cand_wsl.startswith(stage_prefix):
            continue
        seen.add(cand)
        found.append((cand_wsl, cand))
        found.extend(_collect_local_includes(cand, cand_wsl, stage_root, seen))
    return found


def _sync_staged_args(args: list[str]) -> None:
    """Sync Windows files/dirs registered via to_runner_path() before WSL exec.

    Syncs all live registered entries whenever any staged path appears in ``args``
    (covering paths embedded in generated C ``#include`` or ``fopen`` strings)
    plus any relative quoted ``#include "..."`` siblings of staged C/header files.
    """
    if is_native_posix():
        return
    with _STAGE_SYNC_LOCK:
        _sync_staged_args_locked(args)


def _sync_staged_args_locked(args: list[str]) -> None:
    with _STAGE_LOCK:
        stage_root = _STAGE_ROOT
        if not stage_root or not _STAGE_REGISTERED:
            return
        if not any(stage_root in arg for arg in args):
            return
        has_cached = bool(_STAGE_SYNCED_FILES or _STAGE_SYNCED_DIRS)
    if has_cached:
        alive = subprocess.run(
            [*runner_prefix(), 'test', '-f', f'{stage_root}/.fx_alive'],
            env=_wsl_subprocess_env(),
            capture_output=True,
            timeout=15,
        )
        if alive.returncode != 0:
            with _STAGE_LOCK:
                _STAGE_SYNCED_FILES.clear()
                _STAGE_SYNCED_DIRS.clear()
                _STAGE_SYNCED_DIR_FILES.clear()
    with _STAGE_LOCK:
        registered_items = list(_STAGE_REGISTERED.items())

    to_pack: list[tuple[str, Path]] = []
    packed_wsl: set[str] = set()
    dirs_to_create: set[str] = set()
    new_file_sigs: dict[str, tuple[int, int]] = {}
    new_dirs: set[str] = set()
    updated_dir_sigs: dict[str, dict[str, tuple[int, int]]] = {}
    discovered_regs: dict[str, Path] = {}
    stale_keys: list[str] = []
    dropped_sigs: list[str] = []
    seen_inc: set[Path] = set()

    def _queue_file(wsl_path: str, host_path: Path, in_args: bool) -> None:
        rel = wsl_path.removeprefix(stage_root + '/')
        parent_wsl = posixpath.dirname(wsl_path)
        if in_args:
            dirs_to_create.add(parent_wsl)
        st = host_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if _STAGE_SYNCED_FILES.get(wsl_path) != sig and wsl_path not in packed_wsl:
            packed_wsl.add(wsl_path)
            dirs_to_create.add(parent_wsl)
            to_pack.append((rel, host_path))
            new_file_sigs[wsl_path] = sig
            seen_inc.add(host_path.resolve())
            for inc_wsl, inc_path in _collect_local_includes(host_path, wsl_path, stage_root, seen_inc):
                discovered_regs[inc_wsl] = inc_path
                inc_st = inc_path.stat()
                inc_sig = (inc_st.st_mtime_ns, inc_st.st_size)
                if _STAGE_SYNCED_FILES.get(inc_wsl) != inc_sig and inc_wsl not in packed_wsl:
                    packed_wsl.add(inc_wsl)
                    dirs_to_create.add(posixpath.dirname(inc_wsl))
                    to_pack.append((inc_wsl.removeprefix(stage_root + '/'), inc_path))
                    new_file_sigs[inc_wsl] = inc_sig

    for wsl_path, host_path in registered_items:
        in_args = any(wsl_path in arg for arg in args)
        rel = wsl_path.removeprefix(stage_root + '/')
        parent_wsl = posixpath.dirname(wsl_path)
        if host_path.is_dir():
            if in_args:
                dirs_to_create.add(parent_wsl)
            cur_sigs = _snapshot_dir_sigs(host_path)
            if wsl_path not in _STAGE_SYNCED_DIRS:
                dirs_to_create.add(parent_wsl)
                to_pack.append((rel, host_path))
                new_dirs.add(wsl_path)
                updated_dir_sigs[wsl_path] = cur_sigs
            else:
                prev_sigs = _STAGE_SYNCED_DIR_FILES.get(wsl_path, {})
                dirty_subs = [sub for sub, sig in cur_sigs.items() if prev_sigs.get(sub) != sig]
                if dirty_subs:
                    dirs_to_create.add(parent_wsl)
                    for sub in dirty_subs:
                        to_pack.append((f'{rel}/{sub}', host_path / sub))
                    merged = dict(prev_sigs)
                    for sub in dirty_subs:
                        merged[sub] = cur_sigs[sub]
                    updated_dir_sigs[wsl_path] = merged
        elif host_path.is_file():
            _queue_file(wsl_path, host_path, in_args)
        else:
            dropped_sigs.append(wsl_path)
            if in_args:
                dirs_to_create.add(parent_wsl)
            elif not host_path.parent.exists():
                stale_keys.append(wsl_path)

    prefix = runner_prefix()
    dirs_to_create.add(f'{stage_root}/tmp')
    if to_pack:
        payload = _tar_bytes_for_entries(to_pack)
        mkdir_part = ' '.join(f"'{d}'" for d in sorted(dirs_to_create))
        subprocess.run(
            [*prefix, 'sh', '-c', f"mkdir -p '{stage_root}' {mkdir_part} && tar --unlink-first -xf - -C '{stage_root}' && : > '{stage_root}/.fx_alive'"],
            input=payload,
            env=_wsl_subprocess_env(),
            capture_output=True,
            check=True,
            timeout=120,
        )
    elif dirs_to_create:
        mkdir_part = ' '.join(f"'{d}'" for d in sorted(dirs_to_create))
        subprocess.run(
            [*prefix, 'sh', '-c', f"mkdir -p '{stage_root}' {mkdir_part} && : > '{stage_root}/.fx_alive'"],
            env=_wsl_subprocess_env(),
            capture_output=True,
            check=True,
            timeout=30,
        )
    with _STAGE_LOCK:
        _STAGE_REGISTERED.update(discovered_regs)
        for k in dropped_sigs:
            _STAGE_SYNCED_FILES.pop(k, None)
            _STAGE_SYNCED_DIRS.discard(k)
            _STAGE_SYNCED_DIR_FILES.pop(k, None)
        for k in stale_keys:
            _STAGE_REGISTERED.pop(k, None)
        _STAGE_SYNCED_FILES.update(new_file_sigs)
        _STAGE_SYNCED_DIRS.update(new_dirs)
        _STAGE_SYNCED_DIR_FILES.update(updated_dir_sigs)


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
    if require_qemu():
        testcase.fail('qemu-system-aarch64 required (FENESTRA_REQUIRE_QEMU=1 / FENESTRA_STRICT_TESTS=1)')
    testcase.skipTest('qemu-system-aarch64 runner unavailable')
