#!/usr/bin/env python3
"""Stage 7 clone-only recovery execution lock.

Separate from production controller locking.
"""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

DEFAULT_LOCK = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "stage7-clone-execution.lock"
)


def _lock_identity(path, fd):
    try:
        descriptor = os.fstat(fd)
        pathname = path.lstat()
    except OSError as exc:
        raise RuntimeError("Stage 7 lock descriptor or pathname invalid") from exc

    for info in (descriptor, pathname):
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Invalid lock file type")
        if info.st_nlink != 1:
            raise RuntimeError("Hard-linked lock prohibited")
        if info.st_uid != os.geteuid():
            raise RuntimeError("Invalid lock ownership")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise RuntimeError("Insecure lock permissions")

    identity = (descriptor.st_dev, descriptor.st_ino)
    if identity != (pathname.st_dev, pathname.st_ino):
        raise RuntimeError("Stage 7 lock pathname identity changed")
    return identity


class LockLease:
    """Represents an active Stage 7 execution lock."""

    def __init__(self, path, fd):
        path = Path(path)
        self.path = path.parent.resolve() / path.name
        self._fd = fd
        self._identity = _lock_identity(self.path, fd)
        self._active = True

    def require_active(self):
        if not self._active:
            raise RuntimeError("Stage 7 lock no longer held")

        if _lock_identity(self.path, self._fd) != self._identity:
            raise RuntimeError("Stage 7 lock original identity changed")

    def invalidate(self):
        self._active = False


@contextmanager
def execution_lock(path=DEFAULT_LOCK):
    """Prevent overlapping Stage 7 clone recovery operations."""

    path = Path(path)

    if not path.parent.is_dir():
        raise RuntimeError("Lock directory missing")

    path = path.parent.resolve() / path.name
    fd = os.open(
        path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )

    try:
        lease = LockLease(path, fd)

        try:
            try:
                fcntl.flock(
                    fd,
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
            except BlockingIOError:
                raise RuntimeError(
                    "Stage 7 clone recovery already active"
                ) from None

            lease.require_active()
            yield lease
        finally:
            lease.invalidate()

    finally:
        os.close(fd)
