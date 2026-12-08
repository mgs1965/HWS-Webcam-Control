#!/usr/bin/env python3
"""Validate Stage 8 authorisation delivered by systemd.

This does not authorise production recovery.
"""

import os
import stat
from pathlib import Path

from sqlite_v3_recovery_stage8_authorisation import EXPECTED, parse_authorisation

CREDENTIAL_NAME = "stage8-authorisation"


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
