#!/usr/bin/env python3
"""Stage 7 registered clone execution validation.

Read-only. Real execution remains disabled.
"""

import sqlite3
from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

EXECUTION_ENABLED = False

APPROVED_BASE = Path(
    "/tmp/hws-stage7-davis-execution-omm5c5cd"
).resolve()

APPROVED_HOUR = 1796263200
APPROVED_SENSOR = "th0temp"


def validate_registered(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    lease,
    lock_path,
):
    """Validate an existing unfinished Davis clone attempt."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    validate_lock_lease(lease, lock_path)

    if weather != APPROVED_BASE / "weather.db":
        raise RuntimeError("Unapproved weather database")

    if checkpoints != APPROVED_BASE / "checkpoints.db":
        raise RuntimeError("Unapproved checkpoint database")

    if checkpoint_id != 1 or attempt_id != 1:
        raise RuntimeError("Unapproved checkpoint attempt")

    with sqlite3.connect(
        f"{checkpoints.as_uri()}?mode=ro",
        uri=True,
    ) as cp:
        row = cp.execute("""
            SELECT
                c.station_id,
                c.sensor_code,
                c.hour_utc,
                c.status,
                c.remaining_missing,
                a.status,
                a.attempt_number,
                a.starting_batch_id,
                a.recovery_batch_id
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
            WHERE c.id=? AND a.id=?
        """, (checkpoint_id, attempt_id)).fetchone()

        if row is None:
            raise RuntimeError("Registered attempt missing")

        (
            station,
            sensor,
            hour,
            checkpoint_status,
            remaining,
            attempt_status,
            attempt_number,
            starting_batch,
            recovery_batch,
        ) = row

        snapshots = cp.execute("""
            SELECT timestamp_utc
            FROM recovery_attempt_missing_snapshot
            WHERE attempt_id=?
        """, (attempt_id,)).fetchall()

    if (
        station != 0
        or sensor != APPROVED_SENSOR
        or hour != APPROVED_HOUR
        or checkpoint_status != "RUNNING"
        or remaining != 1
        or attempt_status != "STARTED"
        or attempt_number != 1
        or recovery_batch is not None
    ):
        raise RuntimeError("Registered attempt state mismatch")

    if snapshots != [(APPROVED_HOUR + 240,)]:
        raise RuntimeError("Missing snapshot mismatch")

    with sqlite3.connect(
        f"{weather.as_uri()}?mode=ro",
        uri=True,
    ) as db:
        latest_batch = db.execute("""
            SELECT COALESCE(MAX(id),0)
            FROM import_batch
        """).fetchone()[0]

    if latest_batch != starting_batch:
        raise RuntimeError("Recovery batch boundary changed")

    validate_lock_lease(lease, lock_path)

    return {
        "checkpoint_id": checkpoint_id,
        "attempt_id": attempt_id,
        "starting_batch": starting_batch,
        "missing": 1,
        "execution_enabled": False,
        "mode": "REGISTERED_CLONE_EXECUTION_DISABLED",
    }
