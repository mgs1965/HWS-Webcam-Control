#!/usr/bin/env python3
"""Validate Stage 8 authorisation delivered by systemd.

This does not authorise production recovery.
"""

import os
import stat
from pathlib import Path

from sqlite_v3_recovery_stage8_authorisation import EXPECTED, parse_authorisation
from sqlite_v3_recovery_stage8_authorisation import parse_reconciliation_grant

CREDENTIAL_NAME = "stage8-authorisation"
RECONCILIATION_CREDENTIAL = "stage8-reconciliation-authorisation"


def read_service_reconciliation_grant():
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if (
        not directory or not Path(directory).is_absolute()
        or str(Path(directory)) != directory or ".." in Path(directory).parts
        or "\x00" in directory
    ):
        raise RuntimeError("Explicit reconciliation credentials unavailable")
    path = Path(directory) / RECONCILIATION_CREDENTIAL
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise RuntimeError("Symlinked reconciliation credential prohibited")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info, current = os.fstat(fd), path.lstat()
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid not in (0, 1000)
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise RuntimeError("Invalid reconciliation credential")
        with os.fdopen(fd, "r", closefd=False) as handle:
            content = handle.read(65537)
        if len(content) > 65536:
            raise RuntimeError("Oversized reconciliation credential")
        return parse_reconciliation_grant(content)
    finally:
        os.close(fd)


def read_service_authorisation():
    """Read only the credential delivered by systemd, never an environment flag."""

    directory = os.environ.get("CREDENTIALS_DIRECTORY")

    if not directory:
        raise RuntimeError("Systemd credentials unavailable")

    path = Path(directory) / CREDENTIAL_NAME

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Invalid credential file type")

    if info.st_mode & 0o007:
        raise RuntimeError("Credential accessible to others")

    return parse_authorisation(path.read_text())


def check_service_authorisation(config=None):
    """Fail closed unless systemd supplies this clone's exact authorisation."""
    from sqlite_v3_recovery_stage8_config import require_config

    approved_base, approved_id = read_service_authorisation()
    config = require_config(config)
    if (approved_base, approved_id) != (config.base, config.authorisation_id):
        raise RuntimeError("Stage 8 clone recovery not authorised")

    return True
