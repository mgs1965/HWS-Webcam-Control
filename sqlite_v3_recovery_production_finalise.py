#!/usr/bin/env python3
"""Atomic finalisation of verified production recovery attempts.

Caller owns the SQLite transaction.
No automatic recovery execution.
"""

from datetime import datetime, timezone

from sqlite_v3_recovery_production_transitions import decide_production


def finalise_production(
    db,
    checkpoint_id,
    attempt_id,
    batch_id,
    before,
    after,
    recovery_inserted,
    other_inserted,
    other_verified=False,
):
    if not db.in_transaction:
        raise ValueError("Write transaction required")

    if min(checkpoint_id, attempt_id, batch_id) <= 0:
        raise ValueError("Invalid identifiers")

    checkpoint = db.execute("""
        SELECT status,attempt_count,remaining_missing
        FROM recovery_checkpoint
        WHERE id=?
    """, (checkpoint_id,)).fetchone()

    if checkpoint is None:
        raise ValueError("Checkpoint missing")

    status, attempts, recorded_remaining = checkpoint

    if status != "RUNNING":
        raise ValueError("Checkpoint not RUNNING")

    if recorded_remaining != before:
        raise ValueError("Checkpoint count mismatch")

    attempt = db.execute("""
        SELECT checkpoint_id,attempt_number,
               starting_batch_id,status,recovery_batch_id
        FROM recovery_attempt
        WHERE id=?
    """, (attempt_id,)).fetchone()

    if attempt is None:
        raise ValueError("Attempt missing")

    owner, number, starting_batch, attempt_status, existing_batch = attempt

    if owner != checkpoint_id or number != attempts:
        raise ValueError("Attempt identity mismatch")

    if attempt_status != "STARTED" or existing_batch is not None:
        raise ValueError("Attempt already processed")

    if batch_id <= starting_batch:
        raise ValueError("Recovery batch precedes attempt")

    decision = decide_production(
        before=before,
        after=after,
        attempts=attempts,
        recovery_inserted=recovery_inserted,
        other_inserted=other_inserted,
        other_verified=other_verified,
    )

    now = datetime.now(timezone.utc).isoformat()

    cursor = db.execute("""
        UPDATE recovery_attempt
        SET recovery_batch_id=?,
            verified_inserted=?,
            remaining_missing=?,
            status=?,
            completed_at=?
        WHERE id=?
          AND status='STARTED'
          AND recovery_batch_id IS NULL
    """, (
        batch_id,
        decision.inserted,
        decision.remaining,
        decision.status,
        now,
        attempt_id,
    ))

    if cursor.rowcount != 1:
        raise RuntimeError("Attempt finalisation rejected")

    cursor = db.execute("""
        UPDATE recovery_checkpoint
        SET status=?,
            remaining_missing=?,
            inserted_total=inserted_total+?,
            next_retry_at=?,
            terminal_failure=?,
            updated_at=?,
            last_error=NULL
        WHERE id=?
          AND status='RUNNING'
          AND attempt_count=?
    """, (
        decision.status,
        decision.remaining,
        decision.inserted,
        decision.retry_at,
        int(decision.terminal),
        now,
        checkpoint_id,
        attempts,
    ))

    if cursor.rowcount != 1:
        raise RuntimeError("Checkpoint finalisation rejected")

    return decision
