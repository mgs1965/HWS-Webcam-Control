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


class LockLease:
    """Represents an active Stage 7 execution lock."""

    def __init__(self, path, fd):
        self.path = Path(path).resolve()
        self._fd = fd
        self._active = True

    def require_active(self):
        if not self._active:
            raise RuntimeError("Stage 7 lock no longer held")

        try:
            os.fstat(self._fd)
        except OSError as exc:
            raise RuntimeError(
                "Stage 7 lock descriptor invalid"
            ) from exc

    def invalidate(self):
        self._active = False


@contextmanager
def execution_lock(path=DEFAULT_LOCK):
    """Prevent overlapping Stage 7 clone recovery operations."""

    path = Path(path)

    if not path.parent.is_dir():
        raise RuntimeError("Lock directory missing")

    fd = os.open(
        path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Invalid lock file type")

        if info.st_uid != os.geteuid():
            raise RuntimeError("Invalid lock ownership")

        if stat.S_IMODE(info.st_mode) & 0o077:
            raise RuntimeError("Insecure lock permissions")

        try:
            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            raise RuntimeError(
                "Stage 7 clone recovery already active"
            )

        lease = LockLease(path, fd)

        try:
            yield lease
        finally:
            lease.invalidate()

    finally:
        os.close(fd)
