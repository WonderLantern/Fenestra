"""Portable native/WSL toolchain runner for C sanitizer, QEMU, and Linux helper tests.

On Linux/POSIX hosts, commands execute directly against local tools and the system
temp directory. On Windows hosts, commands dispatch into WSL using
FENESTRA_WSL_DISTRO (auto-detected via `wsl -l -q` when unset) and stage temp files
under FENESTRA_TMP_DIR (defaulting to tempfile.gettempdir()).
"""
from __future__ import annotations

import functools
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile


def default_tmp_root() -> Path:
    override = os.environ.get('FENESTRA_TMP_DIR')
    base = Path(override) if override else Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return base


def is_native_posix() -> bool:
    return os.name != 'nt'


def require_sanitizers() -> bool:
    return os.environ.get('FENESTRA_REQUIRE_SANITIZERS') == '1'


@functools.lru_cache(maxsize=1)
def wsl_distro() -> str | None:
    if is_native_posix():
        return None
    override = os.environ.get('FENESTRA_WSL_DISTRO')
    if override:
        return override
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


def to_runner_path(p: Path) -> str:
    resolved = str(p.resolve()).replace('\\', '/')
    if is_native_posix():
        return resolved
    if len(resolved) >= 2 and resolved[1] == ':':
        return f'/mnt/{resolved[0].lower()}{resolved[2:]}'
    return resolved


def run_cmd(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([*runner_prefix(), *args], **kwargs)


@functools.lru_cache(maxsize=16)
def tool_available(name: str) -> bool:
    if is_native_posix():
        return shutil.which(name) is not None
    if not wsl_distro():
        return False
    try:
        r = run_cmd(['which', name], capture_output=True, timeout=15)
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
