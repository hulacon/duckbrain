"""Shared-file writes that several people's GUIs make to one project.

Two helpers, because two failure modes recur wherever duckbrain rewrites a file
someone else may be reading or writing at the same moment:

* :func:`locked` serialises a read-modify-write, so one writer cannot lose
  another's update.
* :func:`atomic_write_text` replaces a file in one step, so a reader never sees
  it truncated and a crash mid-write leaves the old version intact.

Both create their files through ``os.open`` with mode ``0o666`` (lock file
``0o664``), so the process umask decides the permissions. The jobs and GUI
launchers set ``umask 0002``, which keeps a project's files group-writable;
``tempfile.mkstemp`` would force ``0o600`` regardless.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_thread_locks: dict[str, threading.Lock] = {}
_thread_locks_guard = threading.Lock()


def _thread_lock(lock_path: Path) -> threading.Lock:
    key = os.path.abspath(lock_path)
    with _thread_locks_guard:
        return _thread_locks.setdefault(key, threading.Lock())


@contextmanager
def locked(path: str | Path) -> Iterator[None]:
    """Hold an exclusive lock on ``<path>.lock`` (best effort).

    Two layers, because each one misses what the other catches. POSIX ``lockf``
    is coherent across GPFS nodes, so it separates processes, but a record lock
    belongs to the process: two Streamlit sessions are threads in one server
    process, and ``lockf`` alone lets them both in. A per-path thread lock
    separates those. If the lock file cannot be made, the write goes ahead
    holding only the thread lock: losing a record to a race is less bad than
    losing it to a lock that cannot be taken.
    """
    import fcntl

    path = Path(path)
    lock = path.with_name(path.name + ".lock")
    with _thread_lock(lock):
        try:
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o664)
        except OSError:
            yield
            return
        try:
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX)
            except OSError:
                pass
            yield
        finally:
            os.close(fd)


def atomic_write_text(path: str | Path, text: str) -> None:
    """Write *text* (UTF-8) to *path* by writing a sibling and renaming it in.

    The sibling is in the same directory, so the rename is on one filesystem
    and atomic on POSIX. Its name is unique per call, so concurrent writers
    never share a temporary file.
    """
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
