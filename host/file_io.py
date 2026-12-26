"""Bounded file reading, SHA-256 helpers, and atomic new-file publication."""
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

MAX_FIRMWARE = 256 * 1024 * 1024
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


def sha(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bounded(path: Path | str, limit: int = MAX_FIRMWARE) -> bytes:
    with Path(path).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('input exceeds supported size')
    return data


def _linux_rename_noreplace(src: Path, dest: Path) -> bool:
    """Attempt Linux renameat2(RENAME_NOREPLACE). Returns True on success,
    False if unsupported by kernel/filesystem, raises FileExistsError on EEXIST."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.renameat2
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
    except (AttributeError, OSError):
        return False
    rc = fn(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dest), _RENAME_NOREPLACE)
    if rc == 0:
        return True
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        raise FileExistsError(err, os.strerror(err), str(dest))
    if err in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.EPERM):
        return False
    raise OSError(err, os.strerror(err), str(src), None, str(dest))


def publish_temp_no_replace(temporary: Path | str, destination: Path | str) -> None:
    """Publish a fully written & fsynced sibling temporary file to destination
    without ever exposing partial bytes at destination or replacing an existing file.

    - Primary path (NTFS / ext4 / APFS): os.link() gives atomic full-file
      visibility and atomic EEXIST refusal.
    - Fallback when the filesystem lacks hard links (e.g. FAT32 / exFAT):
      * Windows: os.rename() (MoveFileW) is both atomic-visibility and refuses
        existing destinations with FileExistsError.
      * Linux: renameat2(RENAME_NOREPLACE) is both atomic-visibility and refuses
        existing destinations; if the kernel/FS lacks RENAME_NOREPLACE, falls back
        to a final non-existence check followed by atomic os.rename().
      * Other POSIX: final non-existence check followed by atomic os.rename()
        (preserves full-file visibility; concurrent creators must still avoid
        racing on the same destination on filesystems lacking link/noreplace).
    """
    tmp = Path(temporary)
    dest = Path(destination)
    try:
        os.link(tmp, dest)
        return
    except FileExistsError:
        raise
    except OSError:
        pass

    if os.name == 'nt':
        os.rename(tmp, dest)
        return
    if sys.platform.startswith('linux'):
        if _linux_rename_noreplace(tmp, dest):
            return
    if os.path.lexists(dest):
        raise FileExistsError(f'destination already exists: {dest}')
    os.rename(tmp, dest)


def atomic_new(path: Path | str, data: bytes | bytearray | memoryview) -> None:
    """Publish a fully written file without replacing an existing destination."""
    dest = Path(path)
    if os.path.lexists(dest):
        raise FileExistsError(f'destination already exists: {dest}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.fenestra-', dir=dest.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        publish_temp_no_replace(temporary, dest)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _is_link_or_junction(p: str) -> bool:
    try:
        if os.path.islink(p):
            return True
        if hasattr(os.path, 'isjunction') and os.path.isjunction(p):
            return True
        if os.name == 'nt':
            st = os.lstat(p)
            tag = getattr(st, 'st_reparse_tag', 0)
            if tag:
                # Only treat symlink/mount-point reparse tags as links; leave
                # OneDrive/WOF/Dedup cloud/storage files as regular entries.
                return tag in (0xA000000C, 0xA0000003)
    except OSError:
        return True
    return False


def _unlink_link_or_file(target: Path) -> None:
    if os.name == 'nt' and _is_link_or_junction(str(target)):
        st = os.lstat(target)
        attrs = getattr(st, 'st_file_attributes', 0)
        if (attrs & getattr(stat, 'FILE_ATTRIBUTE_DIRECTORY', 0x10)) or stat.S_ISDIR(st.st_mode):
            os.rmdir(target)
            return
    target.unlink()


def rmtree_force(path: Path | str, *, ignore_errors: bool = False) -> None:
    """Remove a directory tree without following symlinks/junctions or chmodding outside target."""
    target = Path(path)
    if not os.path.lexists(target):
        return
    if _is_link_or_junction(str(target)) or not target.is_dir():
        try:
            if not _is_link_or_junction(str(target)):
                os.chmod(target, os.lstat(target).st_mode | stat.S_IWRITE | stat.S_IREAD)
            _unlink_link_or_file(target)
        except OSError:
            if not ignore_errors:
                raise
        return

    dir_mode = stat.S_IWRITE | stat.S_IREAD | (0 if os.name == 'nt' else stat.S_IEXEC)
    file_mode = stat.S_IWRITE | stat.S_IREAD

    def _chmod_safe(p: str, mode: int) -> None:
        try:
            if not _is_link_or_junction(p):
                os.chmod(p, os.lstat(p).st_mode | mode)
        except OSError:
            pass

    # Post-order iterative removal: Python 3.11's shutil.rmtree calls os.unlink()
    # on nested Windows junctions, failing with PermissionError and leaking backups.
    stack: list[tuple[str, bool]] = [(str(target), False)]
    while stack:
        cur, visited = stack.pop()
        if _is_link_or_junction(cur):
            try:
                _unlink_link_or_file(Path(cur))
            except OSError:
                if not ignore_errors:
                    raise
            continue
        if visited:
            try:
                os.rmdir(cur)
            except OSError:
                if not ignore_errors:
                    raise
            continue
        _chmod_safe(cur, dir_mode)
        stack.append((cur, True))
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            if not ignore_errors:
                raise
            continue
        for entry in entries:
            ep = entry.path
            try:
                if entry.is_symlink() or _is_link_or_junction(ep):
                    _unlink_link_or_file(Path(ep))
                elif entry.is_dir(follow_symlinks=False):
                    stack.append((ep, False))
                else:
                    _chmod_safe(ep, file_mode)
                    Path(ep).unlink()
            except OSError:
                if not ignore_errors:
                    raise


def replace_dir_atomic(stage: Path | str, dest: Path | str, *, overwrite: bool = False) -> None:
    """Publish a prepared sibling staging directory to dest without losing dest on failure.

    When overwrite=True and dest already exists, moves dest into a sibling backup
    slot before renaming stage into place. If stage.rename(dest) fails, restores
    the original dest; if restoration itself fails, keeps the backup directory intact.
    """
    src = Path(stage)
    out = Path(dest)
    if not os.path.lexists(out):
        if not overwrite and sys.platform.startswith('linux'):
            if _linux_rename_noreplace(src, out):
                return
        src.rename(out)
        return
    if not overwrite:
        raise FileExistsError(f'output directory already exists: {out}')
    backup_dir = Path(tempfile.mkdtemp(prefix=f'.{out.name}.backup-', dir=out.parent))
    backup = backup_dir / out.name
    moved = False
    restored = False
    try:
        out.rename(backup)
        moved = True
        src.rename(out)
    except BaseException as exc:
        if moved and not os.path.lexists(out):
            try:
                backup.rename(out)
                restored = True
            except OSError as restore_exc:
                exc.add_note(f'backup retained at {backup} after restore failure: {restore_exc}')
        if not moved or restored:
            rmtree_force(backup_dir, ignore_errors=True)
        raise
    rmtree_force(backup_dir, ignore_errors=True)


def _raw_output_path(path: Path | str) -> Path:
    raw = Path(path)
    if not raw.name or raw.name in ('.', '..'):
        return raw.resolve()
    return raw.parent.resolve() / raw.name


def validate_output_dir(path: Path | str, *, root: Path | str, overwrite: bool = False) -> Path:
    """Validate an output path without dereferencing leaf symlinks/junctions."""
    out = _raw_output_path(path)
    resolved = out.resolve()
    repo = Path(root).resolve()
    for candidate in (out, resolved):
        if candidate == repo or candidate == candidate.parent or repo.is_relative_to(candidate) or candidate == repo / 'build':
            raise ValueError(f'refusing unsafe output directory: {out}')
    if not overwrite and os.path.lexists(out):
        raise FileExistsError(f'output directory already exists: {out}')
    return out


def prepare_output_dir(
    path: Path | str,
    *,
    root: Path | str,
    overwrite: bool = False,
    create: bool = True,
) -> Path:
    """Validate an in-tree or out-of-tree output directory, refusing root/repo clobbering."""
    out = validate_output_dir(path, root=root, overwrite=overwrite)
    if os.path.lexists(out):
        if _is_link_or_junction(str(out)) or out.is_file():
            _unlink_link_or_file(out)
        else:
            rmtree_force(out)
    if create:
        out.mkdir(parents=True, exist_ok=False)
    return out


def resolve_source_path(name: str, root: Path | str, build: Path | str | None = None) -> Path:
    """Resolve a canonical source or build-generated path (supports out-of-tree build dirs)."""
    repo = Path(root).resolve(strict=True)
    bdir = Path(build).resolve(strict=True) if build is not None else None
    if bdir is not None and name.startswith('generated/'):
        candidate = (bdir / name[len('generated/'):]).resolve(strict=True)
        if not candidate.is_relative_to(bdir):
            raise ValueError(f'generated input escapes build directory: {name}')
        return candidate
    raw = Path(name)
    candidate = raw.resolve(strict=True) if raw.is_absolute() else (repo / name).resolve(strict=True)
    if candidate.is_relative_to(repo) or (bdir is not None and candidate.is_relative_to(bdir)):
        return candidate
    raise ValueError(f'input outside project and build directory: {name}')
