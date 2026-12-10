#!/usr/bin/env python3
"""Atomic finalisation of a verified recovery attempt."""

from datetime import datetime, timezone

from sqlite_v3_recovery_transitions import decide


def finalise_atomic(
    db,
    checkpoint_id,
    attempt_id,
    batch_id,
    before,
    after,
    audit_inserted,
):
    """Update checkpoint and attempt in one transaction.

    Caller must independently verify:
      - Recovery batch identity and provenance.
      - Batch insertion count.
      - Actual remaining observations.

    Caller owns transaction commit/rollback.
    """

    if not db.in_transaction:
        raise ValueError("Transaction required")

    if checkpoint_id <= 0 or attempt_id <= 0:
        raise ValueError("Invalid identifiers")

    if batch_id <= 0:
        raise ValueError("Invalid batch ID")

    checkpoint = db.execute(
        """
        SELECT status,attempt_count,remaining_missing
        FROM recovery_checkpoint
        WHERE id=?
        """,
        (checkpoint_id,)
    ).fetchone()

    if checkpoint is None:
        raise ValueError("Checkpoint missing")

    status, attempts, recorded_remaining = checkpoint

    if status != "RUNNING":
        raise ValueError("Checkpoint not RUNNING")

    if recorded_remaining != before:
        raise ValueError("Checkpoint count mismatch")

    attempt = db.execute(
        """
        SELECT checkpoint_id,attempt_number,
               starting_batch_id,status
        FROM recovery_attempt
        WHERE id=?
        """,
        (attempt_id,)
    ).fetchone()

    if attempt is None:
        raise ValueError("Attempt missing")

    owner, attempt_number, starting_batch, attempt_status = attempt

    if owner != checkpoint_id:
        raise ValueError("Attempt checkpoint mismatch")

    if attempt_number != attempts:
        raise ValueError("Attempt number mismatch")

    if attempt_status != "STARTED":
        raise ValueError("Attempt already processed")

    if batch_id <= starting_batch:
        raise ValueError("Recovery batch precedes attempt")

    decision = decide(
        before=before,
        after=after,
        attempts=attempts,
        audit_inserted=audit_inserted,
    )

    now = datetime.now(timezone.utc).isoformat()

    cursor = db.execute(
        """
        UPDATE recovery_attempt
        SET recovery_batch_id=?,
            verified_inserted=?,
            remaining_missing=?,
            status=?,
            completed_at=?
        WHERE id=?
          AND status='STARTED'
          AND recovery_batch_id IS NULL
        """,
        (
            batch_id,
            decision.inserted,
            decision.remaining,
            decision.status,
            now,
            attempt_id,
        )
    )

    if cursor.rowcount != 1:
        raise RuntimeError("Attempt finalisation rejected")

    cursor = db.execute(
        """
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
        """,
        (
            decision.status,
            decision.remaining,
            decision.inserted,
            decision.retry_at,
            int(decision.terminal),
            now,
            checkpoint_id,
            attempts,
        )
    )

    if cursor.rowcount != 1:
        raise RuntimeError("Checkpoint finalisation rejected")

    return decision
