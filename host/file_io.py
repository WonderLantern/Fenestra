"""Bounded file reading, SHA-256 helpers, and atomic new-file publication."""
import hashlib
import os
from pathlib import Path
import tempfile

MAX_FIRMWARE = 256 * 1024 * 1024


def sha(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bounded(path: Path | str, limit: int = MAX_FIRMWARE) -> bytes:
    with Path(path).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('input exceeds supported size')
    return data


def atomic_new(path: Path | str, data: bytes | bytearray | memoryview) -> None:
    """Publish a fully written file without replacing an existing destination."""
    dest = Path(path)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f'destination already exists: {dest}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.fenestra-', dir=dest.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, dest)
    finally:
        os.unlink(temporary)
