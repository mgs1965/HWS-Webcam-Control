#!/usr/bin/env python3
"""Atomic checkpoint and recovery-attempt registration."""

import sqlite3
from datetime import datetime, timezone

MAX_ATTEMPTS = 5


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def start_atomic(
    db,
    checkpoint_id,
    starting_batch_id,
    expected_identity=None,
):
    """
    Caller must hold a write transaction.

    Atomically:
      1. Mark checkpoint RUNNING.
      2. Increment attempt count.
      3. Register starting recovery batch ID.

    Does not commit the transaction.
    """

    if not db.in_transaction:
        raise ValueError("Write transaction required")

    if checkpoint_id <= 0 or starting_batch_id < 0:
        raise ValueError("Invalid identifiers")

    row = db.execute("""
        SELECT status,attempt_count,
               next_retry_at,terminal_failure,
               remaining_missing,
               station_id,sensor_code,hour_utc
        FROM recovery_checkpoint
        WHERE id=?
    """, (checkpoint_id,)).fetchone()

    if row is None:
        raise ValueError("Checkpoint missing")

    (
        status, attempts, retry_at, terminal, remaining,
        station, code, hour
    ) = row

    if expected_identity is not None:
        actual_identity = (
            station, code, hour, remaining
        )

        if actual_identity != tuple(expected_identity):
            raise ValueError(
                "Checkpoint identity changed before atomic start"
            )

    if status == "COMPLETE":
        raise ValueError("Completed checkpoint protected")

    if terminal or attempts >= MAX_ATTEMPTS:
        raise ValueError("Terminal checkpoint protected")

    if status not in ("PENDING", "PARTIAL", "FAILED"):
        raise ValueError("Checkpoint not eligible")

    if remaining <= 0:
        raise ValueError("No outstanding observations")

    now = datetime.now(timezone.utc)

    if retry_at:
        due = datetime.fromisoformat(retry_at)

        if due.tzinfo is None or now < due:
            raise ValueError("Retry not due")

    attempt_number = attempts + 1
    timestamp = now.isoformat()

    cursor = db.execute("""
        UPDATE recovery_checkpoint
        SET status='RUNNING',
            attempt_count=?,
            last_attempt_at=?,
            updated_at=?,
            next_retry_at=NULL,
            last_error=NULL
        WHERE id=?
          AND status=?
          AND attempt_count=?
          AND terminal_failure=0
    """, (
        attempt_number,
        timestamp,
        timestamp,
        checkpoint_id,
        status,
        attempts
    ))

    if cursor.rowcount != 1:
        raise RuntimeError("Checkpoint transition rejected")

    cursor = db.execute("""
        INSERT INTO recovery_attempt(
            checkpoint_id,
            attempt_number,
            starting_batch_id,
            started_at,
            status
        )
        VALUES(?,?,?,?,?)
    """, (
        checkpoint_id,
        attempt_number,
        starting_batch_id,
        timestamp,
        "STARTED"
    ))

    return cursor.lastrowid, attempt_number
