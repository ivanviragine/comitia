"""Process locks for run files, released on close even when a worker dies."""

from __future__ import annotations

import errno
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from comitia import store


@contextmanager
def exclusive(path: Path, *, wait: bool = True) -> Iterator[None]:
    with path.open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt

                # Windows permits locking a region past the end of an empty file.
                lock.seek(0)
                # LK_LOCK gives up after ten seconds. Poll the nonblocking
                # operation so a waiting writer outlives a slow console reader.
                while True:
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                            raise
                        if not wait:
                            raise store.StoreError("Execution already owned") from exc
                        time.sleep(0.05)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise store.StoreError("Execution already owned") from exc
        yield


@contextmanager
def publication(path: Path) -> Iterator[None]:
    """Exclude handoff writers during publication. POSIX readers can share the lock."""
    if sys.platform == "win32":
        with exclusive(path):
            yield
    else:
        import fcntl

        # Mutable runs created before this lock was introduced have no marker.
        # Open an existing marker read-only so inspection also works on archives.
        if not path.exists():
            path.open("ab").close()
        with path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            yield
