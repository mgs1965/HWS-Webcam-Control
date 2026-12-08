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


def read_starting_batch(db, *, expected_starting_batch=None):
    """Read the fixed attempt's boundary and enforce any durable execution pin."""
    row = db.execute("""
        SELECT starting_batch_id FROM recovery_attempt
        WHERE id=1 AND checkpoint_id=1
    """).fetchone()
    if row is None or type(row[0]) is not int or row[0] <= 0:
        raise RuntimeError("Registered starting batch must be a positive integer")
    starting_batch = row[0]
    if db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='stage8_execution_claim'
    """).fetchone() is not None:
        columns = {
            entry[1] for entry in db.execute("PRAGMA table_info(stage8_execution_claim)")
        }
        if "starting_batch_id" not in columns:
            raise RuntimeError("Unpinned legacy Stage 8 claim requires manual review")
        claims = db.execute("""
            SELECT starting_batch_id FROM stage8_execution_claim WHERE attempt_id=1
        """).fetchall()
        if claims and (
            len(claims) != 1
            or type(claims[0][0]) is not int
            or claims[0][0] != starting_batch
        ):
            raise RuntimeError("Registered starting batch changed after execution claim")
    if expected_starting_batch is not None:
        if type(expected_starting_batch) is not int or expected_starting_batch <= 0:
            raise ValueError("Expected starting batch must be a positive integer")
        if starting_batch != expected_starting_batch:
            raise RuntimeError("Registered starting batch changed during attempt")
    return starting_batch


def validate_registered_stage8(
    lease, lock_path, config=None, *,
    before_execution=True, expected_starting_batch=None,
):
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
        starting_batch = read_starting_batch(
            db, expected_starting_batch=expected_starting_batch,
        )

    expected = (
        0, APPROVED_SENSOR, APPROVED_HOUR,
        "RUNNING", 1, 1,
        "STARTED", 1, starting_batch, None, 0,
    )

    if row != expected:
        raise RuntimeError("Registered attempt identity mismatch")

    if snapshot != [(APPROVED_HOUR + 24 * 60,)]:
        raise RuntimeError("Missing snapshot mismatch")

    with config.connect("weather") as db:
        latest = db.execute(
            "SELECT COALESCE(MAX(id),0) FROM import_batch"
        ).fetchone()[0]

    if before_execution and (type(latest) is not int or latest != starting_batch):
        raise RuntimeError("Recovery batch boundary changed")

    validate_lock_lease(lease, lock_path)

    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "starting_batch": starting_batch,
        "missing": 1,
        "execution_enabled": False,
    }
