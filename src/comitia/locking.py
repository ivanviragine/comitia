"""Process locks for run files, released on close even when a worker dies."""

from __future__ import annotations

import sys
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
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise store.StoreError("Execution already owned") from exc
        yield


@contextmanager
def publication(path: Path) -> Iterator[None]:
    """Allow concurrent readers but exclude writers during a private handoff."""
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
