#!/usr/bin/env python3
"""Stage 8 guarded clone recovery handoff.

Validation only. No recovery execution.
"""

import sys
from pathlib import Path

from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage8_config import (
    require_config, APPROVED_SENSOR, APPROVED_HOUR,
)

EXECUTION_ENABLED = False

ENGINE = Path(
    "/opt/hws-recovery/recover_live_meteobridge_minutes_v2.py"
)


def prepare_registered_handoff(config=None):
    """Validate the registered Stage 8 attempt under lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    config = require_config(config)
    weather = config.weather

    lock = config.lock

    with execution_lock(lock) as lease:
        with config.connect("checkpoints") as db:
            row = db.execute("""
                SELECT c.station_id,c.sensor_code,c.hour_utc,
                       c.status,c.remaining_missing,
                       a.id,a.status,a.starting_batch_id,
                       a.recovery_batch_id
                FROM recovery_checkpoint c
                JOIN recovery_attempt a
                  ON a.checkpoint_id=c.id
                WHERE c.id=1 AND a.id=1
            """).fetchone()

        expected = (
            0,
            APPROVED_SENSOR,
            APPROVED_HOUR,
            "RUNNING",
            1,
            1,
            "STARTED",
            8337,
            None,
        )

        if row != expected:
            raise RuntimeError("Registered attempt identity mismatch")

        if not ENGINE.is_file():
            raise RuntimeError("Trusted recovery engine missing")

        command = [
            sys.executable,
            str(ENGINE),
            "--db", str(weather),
            "--start", str(APPROVED_HOUR),
            "--end", str(APPROVED_HOUR + 3540),
            "--only", APPROVED_SENSOR,
            "--commit",
            "--delay", "2",
        ]

        lease.require_active()

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "starting_batch": 8337,
            "command": command,
            "execution_enabled": False,
            "mode": "STAGE8_REGISTERED_HANDOFF_DISABLED",
        }


def execute_registered_stage8_clone(runner=None, config=None):
    """Mocked Stage 8 execution under one continuous lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real Stage 8 execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    # Authorisation must precede registered-attempt access.
    config = require_config(config)
    validate_stage8_service_boundary(config)

    from sqlite_v3_recovery_stage8_lifecycle import execute_mock_lifecycle

    return execute_mock_lifecycle(runner, config)


def validate_stage8_service_boundary(config=None):
    """Validate service authorisation without executing recovery."""

    import os

    from sqlite_v3_recovery_stage8_service_authorisation import (
        check_service_authorisation,
    )

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution unexpectedly enabled")

    if (
        os.getuid() != 1000
        or os.geteuid() != 1000
        or os.getgid() != 1000
        or os.getegid() != 1000
    ):
        raise RuntimeError("Incorrect execution account")

    config = require_config(config)
    check_service_authorisation(config)

    return {
        "authorised": True,
        "execution_enabled": False,
        "mode": "STAGE8_SERVICE_VALIDATION_ONLY",
    }
