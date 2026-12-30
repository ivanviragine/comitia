"""Process locks for run files, released on close even when a worker dies."""

from __future__ import annotations

import errno
import logging
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from comitia import store


class BusyError(store.StoreError):
    """A different process holds a non-blocking lock."""


HANDOFF_NOTICE_SECONDS = 10.0
HANDOFF_BLOCKED = "A report reader is blocking the handoff. Close it and resume."


class WaitCancelledError(Exception):
    """The worker stopped before it could publish under the handoff lock."""


@contextmanager
def exclusive(
    path: Path,
    *,
    wait: bool = True,
    cancel: threading.Event | None = None,
) -> Iterator[None]:
    notice = time.monotonic() + HANDOFF_NOTICE_SECONDS
    with path.open("a+b") as lock:
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    # LK_LOCK gives up after ten seconds. Poll the nonblocking
                    # operation so a writer can wait or honor cooperative stop.
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    flags = fcntl.LOCK_EX
                    if not wait or cancel is not None:
                        flags |= fcntl.LOCK_NB
                    fcntl.flock(lock, flags)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if not wait:
                    raise BusyError("Execution already owned") from exc
                if time.monotonic() >= notice:
                    logging.getLogger(__name__).info("Waiting for the active reader to finish")
                    notice = float("inf")
                if cancel is None:
                    time.sleep(0.05)
                elif cancel.wait(0.05):
                    raise WaitCancelledError from exc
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
