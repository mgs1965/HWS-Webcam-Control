#!/usr/bin/env python3
"""Exclusive production recovery controller lock."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

CONTROLLER_LOCK = Path(
    "/run/hws-recovery-production/production-controller.lock"
)


@contextmanager
def controller_lock(path=CONTROLLER_LOCK):
    """Prevent overlapping production controller invocations."""

    path = Path(path)

    fd = os.open(
        path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Controller lock is not a regular file")

        if info.st_uid != os.geteuid():
            raise RuntimeError("Controller lock ownership invalid")

        if stat.S_IMODE(info.st_mode) & 0o077:
            raise RuntimeError("Controller lock permissions invalid")

        try:
            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            raise RuntimeError(
                "Production recovery controller already active"
            )

        yield

    finally:
        os.close(fd)
