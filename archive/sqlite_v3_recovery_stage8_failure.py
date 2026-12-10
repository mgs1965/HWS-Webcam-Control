#!/usr/bin/env python3
"""Stage 8 failed-attempt reconciliation and guarded failure transition.

Reconciliation is read-only.

Standalone transitions are disabled by default. The lifecycle may transition
an authorised rehearsal or an explicitly isolated disposable test fixture.

The Stage 8 execution lock covers evidence verification and
the complete SQLite checkpoint transaction.

The checkpoint transaction reserves the weather writer while verifying
evidence. It does not claim general cross-database atomicity.

Production databases and the original Stage 8 clone are
protected against modification by this module.
"""

from sqlite_v3_recovery_stage8_config import require_config
from sqlite_v3_recovery_stage8_registered import read_starting_batch

TRANSITION_ENABLED = False


def validate_failed_attempt(config=None):
    """Validate the failed Stage 8 attempt without writes."""

    if TRANSITION_ENABLED:
        raise RuntimeError("Failure transition unexpectedly enabled")

    config = require_config(config)
    with config.connect("checkpoints") as db:
        checkpoint = db.execute("""
            SELECT status,attempt_count,
                   remaining_missing,terminal_failure
            FROM recovery_checkpoint
            WHERE id=1
        """).fetchone()

        attempt = db.execute("""
            SELECT status,starting_batch_id,
                   recovery_batch_id
            FROM recovery_attempt
            WHERE id=1 AND checkpoint_id=1
        """).fetchone()
        starting_batch = read_starting_batch(db)

    if checkpoint != ("RUNNING", 1, 1, 0):
        raise RuntimeError("Unexpected checkpoint state")

    if attempt != ("STARTED", starting_batch, None):
        raise RuntimeError("Unexpected attempt state")

    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "starting_batch": starting_batch,
        "transition_enabled": False,
        "mode": "STAGE8_FAILURE_VALIDATION_ONLY",
    }

def verify_no_batch_evidence(config, lease, lock_path):
    """Verify Stage 8 NO_BATCH evidence without database writes."""

    from sqlite_v3_recovery_stage8_verification import reconcile_stage8

    result = reconcile_stage8(config, lease, lock_path)
    if result["decision"] != "NO_BATCH":
        raise RuntimeError("Committed batch requires verification, not failure")

    return {
        "decision": "NO_BATCH",
        "reason": "Batch boundary and original missing snapshot unchanged",
        "checkpoint_id": 1,
        "mode": "STAGE8_READONLY_EVIDENCE",
    }


def transition_failed_attempt(
    config=None,
    *,
    confirmed_no_batch=False,
    lease=None,
    lock_path=None,
):
    """Atomically close a failed Stage 8 attempt.

    Requires a previously claimed attempt and a continuously held lock.
    """

    if not TRANSITION_ENABLED:
        raise RuntimeError("Failure transition disabled")

    if confirmed_no_batch is not True:
        raise RuntimeError("NO_BATCH reconciliation required")

    return _transition_failed(config, lease, lock_path)


def _transition_failed(
    config, lease, lock_path, *, expected_starting_batch=None, reconciliation=None,
):
    from datetime import datetime, timezone, timedelta

    from sqlite_v3_recovery_stage7_worker_finalise import validate_lock_lease
    from sqlite_v3_recovery_stage8_lifecycle import (
        finish_claim, require_claim, require_mutation,
    )

    config = require_config(config)
    require_mutation(config, reconciliation, lease=lease)
    validate_lock_lease(lease, lock_path)
    if lock_path != config.lock:
        raise RuntimeError("Rehearsal lock mismatch")
    now = datetime.now(timezone.utc)
    retry_at = (now + timedelta(minutes=2)).isoformat()
    reason = "Stage 8 subprocess failed before recovery batch"
    checkpoint_reason = "Stage 8 recovery requires retry"
    if reconciliation is not None:
        retry_at = None
        reason = (
            "Stage 8 reconciled aborted with no committed batch"
            if reconciliation.grant.action == "ABORT_NO_BATCH"
            else "Stage 8 reconciled failed worker with no committed batch"
        )
        reason += f"; operation={reconciliation.grant.operation_id}"
        checkpoint_reason = reason

    # Reserve the weather writer before checking NO_BATCH. A committed batch
    # must not appear between evidence verification and checkpoint commit.
    with config.connect("weather", writable=True) as weather:
        weather.execute("BEGIN IMMEDIATE")
        with config.connect("checkpoints", writable=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")

            try:
                starting_batch = require_claim(
                    db, config, expected_starting_batch=expected_starting_batch,
                )
                if reconciliation is not None:
                    reconciliation.validate(config, lease, db=db, weather=weather)
                verify_no_batch_evidence(config, lease, lock_path)
                checkpoint = db.execute("""
                    SELECT status,attempt_count,remaining_missing
                    FROM recovery_checkpoint
                    WHERE id=1
                """).fetchone()

                attempt = db.execute("""
                    SELECT status,starting_batch_id,recovery_batch_id
                    FROM recovery_attempt
                    WHERE id=1 AND checkpoint_id=1
                """).fetchone()

                if checkpoint != ("RUNNING", 1, 1):
                    raise RuntimeError("Checkpoint identity mismatch")

                if attempt != ("STARTED", starting_batch, None):
                    raise RuntimeError("Attempt identity mismatch")

                updated = db.execute("""
                    UPDATE recovery_attempt
                    SET status='FAILED',
                        completed_at=?,
                        last_error=?
                    WHERE id=1
                      AND checkpoint_id=1
                      AND status='STARTED'
                """, (
                    now.isoformat(),
                    reason,
                ))

                if updated.rowcount != 1:
                    raise RuntimeError("Attempt transition rejected")

                updated = db.execute("""
                    UPDATE recovery_checkpoint
                    SET status='FAILED',
                        next_retry_at=?,
                        last_error=?,
                        updated_at=?
                    WHERE id=1
                      AND status='RUNNING'
                      AND attempt_count=1
                """, (
                    retry_at,
                    checkpoint_reason,
                    now.isoformat(),
                ))

                if updated.rowcount != 1:
                    raise RuntimeError("Checkpoint transition rejected")

                finish_claim(db, config, "FAILED")
                if reconciliation is not None:
                    reconciliation.record_operation(db, "FAILED")
                    reconciliation.validate(
                        config, lease, db=db, weather=weather, terminal="FAILED",
                    )
                config.validate()
                validate_lock_lease(lease, lock_path)
                db.commit()

            except BaseException:
                db.rollback()
                raise

    config.validate()
    validate_lock_lease(lease, lock_path)
    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "status": "FAILED",
        "next_retry_at": retry_at,
    }
