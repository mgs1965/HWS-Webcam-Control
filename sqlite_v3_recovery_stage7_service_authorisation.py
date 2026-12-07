#!/usr/bin/env python3
"""Validate Stage 7 authorisation delivered by systemd.

This does not authorise production recovery.
"""

import os
import stat
from pathlib import Path

EXPECTED = "HWS_STAGE7_CLONE_RECOVERY_ENABLED=1"
CREDENTIAL_NAME = "stage7-authorisation"


def check_service_authorisation():
    """Fail closed unless systemd supplies clone authorisation."""

    directory = os.environ.get("CREDENTIALS_DIRECTORY")

    if not directory:
        raise RuntimeError("Systemd credentials unavailable")

    path = Path(directory) / CREDENTIAL_NAME

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Invalid credential file type")

    if info.st_mode & 0o007:
        raise RuntimeError("Credential accessible to others")

    if path.read_text().strip() != EXPECTED:
        raise RuntimeError("Stage 7 clone recovery not authorised")

    return True
