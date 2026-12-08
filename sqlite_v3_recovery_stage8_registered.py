#!/usr/bin/env python3
"""Stage 8 registered clone attempt validation.

Read-only. No recovery execution.
"""

from sqlite_v3_recovery_stage8_config import (
    require_config,
    APPROVED_HOUR,
    APPROVED_SENSOR,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

EXECUTION_ENABLED = False


def validate_registered_stage8(lease, lock_path, config=None, *, before_execution=True):
    """Validate exact registered Stage 8 attempt under lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    validate_lock_lease(lease, lock_path)
    config = require_config(config)
    if config.lock != lease.path:
        raise RuntimeError("Rehearsal lock mismatch")

    with config.connect("checkpoints") as db:
        row = db.execute("""
            SELECT c.station_id,c.sensor_code,c.hour_utc,
                   c.status,c.remaining_missing,c.attempt_count,
                   a.status,a.attempt_number,
                   a.starting_batch_id,a.recovery_batch_id,
                   c.terminal_failure
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
            WHERE c.id=1 AND a.id=1
        """).fetchone()

        snapshot = db.execute("""
            SELECT timestamp_utc
            FROM recovery_attempt_missing_snapshot
            WHERE attempt_id=1
        """).fetchall()

    expected = (
        0, APPROVED_SENSOR, APPROVED_HOUR,
        "RUNNING", 1, 1,
        "STARTED", 1, 8337, None, 0,
    )

    if row != expected:
        raise RuntimeError("Registered attempt identity mismatch")

    if snapshot != [(APPROVED_HOUR + 24 * 60,)]:
        raise RuntimeError("Missing snapshot mismatch")

    with config.connect("weather") as db:
        latest = db.execute(
            "SELECT COALESCE(MAX(id),0) FROM import_batch"
        ).fetchone()[0]

    if before_execution and latest != 8337:
        raise RuntimeError("Recovery batch boundary changed")

    validate_lock_lease(lease, lock_path)

    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "starting_batch": 8337,
        "missing": 1,
        "execution_enabled": False,
    }
