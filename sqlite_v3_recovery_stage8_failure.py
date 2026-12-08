#!/usr/bin/env python3
"""Stage 8 failed-attempt reconciliation and fixture transition.

Reconciliation is read-only.

Failure transitions are disabled by default and restricted to
an explicitly approved disposable checkpoint fixture.

The Stage 8 execution lock covers evidence verification and
the complete SQLite checkpoint transaction.

The lock coordinates cooperating Stage 8 processes. It does
not provide cross-database atomicity or exclude independent
writers to the weather database.

Production databases and the original Stage 8 clone are
protected against modification by this module.
"""

import sqlite3
from pathlib import Path

from sqlite_v3_recovery_stage8_subprocess import BASE

TRANSITION_ENABLED = False


def validate_failed_attempt():
    """Validate the failed Stage 8 attempt without writes."""

    if TRANSITION_ENABLED:
        raise RuntimeError("Failure transition unexpectedly enabled")

    checkpoints = BASE / "checkpoints.db"

    with sqlite3.connect(
        f"{checkpoints.resolve().as_uri()}?mode=ro",
        uri=True,
    ) as db:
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

    if checkpoint != ("RUNNING", 1, 1, 0):
        raise RuntimeError("Unexpected checkpoint state")

    if attempt != ("STARTED", 8337, None):
        raise RuntimeError("Unexpected attempt state")

    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "starting_batch": 8337,
        "transition_enabled": False,
        "mode": "STAGE8_FAILURE_VALIDATION_ONLY",
    }



def verify_no_batch_evidence(checkpoint_path):
    """Verify Stage 8 NO_BATCH evidence without database writes."""

    from sqlite_v3_recovery_production_reconcile import (
        reconcile,
    )
    import sqlite_v3_recovery_production_reconcile as module

    candidate = Path(checkpoint_path)

    if candidate.is_symlink():
        raise RuntimeError("Symbolic-link fixture prohibited")

    fixture = candidate.resolve()
    weather = BASE / "weather.db"

    approved = Path(
        "/mnt/weathercam/meteobridge-analysis/"
        "stage8-failure-transition-fixture.db"
    ).resolve()

    production = Path(
        "/mnt/weathercam/data/hws_recovery_checkpoints.db"
    ).resolve()

    original_checkpoint = (BASE / "checkpoints.db").resolve()

    if not fixture.is_file():
        raise RuntimeError("Checkpoint fixture missing")

    if fixture != approved:
        raise RuntimeError("Unapproved checkpoint fixture")

    for protected in (production, original_checkpoint):
        if protected.exists() and fixture.samefile(protected):
            raise RuntimeError("Protected checkpoint database")

    if fixture.stat().st_nlink != 1:
        raise RuntimeError("Hard-linked fixture prohibited")

    original_weather = module.WEATHER
    original_checkpoints = module.CHECKPOINTS

    try:
        module.WEATHER = weather
        module.CHECKPOINTS = fixture

        decision, reason = reconcile(1)

    finally:
        module.WEATHER = original_weather
        module.CHECKPOINTS = original_checkpoints

    if decision != "NO_BATCH":
        raise RuntimeError(
            f"Reconciliation rejected: {decision}: {reason}"
        )

    return {
        "decision": decision,
        "reason": reason,
        "checkpoint_id": 1,
        "mode": "STAGE8_READONLY_EVIDENCE",
    }


def transition_failed_attempt(
    checkpoint_path,
    *,
    confirmed_no_batch=False,
):
    """Atomically close a failed Stage 8 attempt.

    Intended for disposable checkpoint fixtures only.
    """

    from datetime import datetime, timezone, timedelta

    if not TRANSITION_ENABLED:
        raise RuntimeError("Failure transition disabled")

    if confirmed_no_batch is not True:
        raise RuntimeError("NO_BATCH reconciliation required")

    from sqlite_v3_recovery_stage7_lock import execution_lock

    lock = BASE / "stage8-execution.lock"

    with execution_lock(lock) as lease:
        lease.require_active()

        evidence = verify_no_batch_evidence(checkpoint_path)

        if evidence["decision"] != "NO_BATCH":
            raise RuntimeError(
                "Independent NO_BATCH evidence required"
            )

        lease.require_active()

        path = Path(checkpoint_path)

        if path.is_symlink():
            raise RuntimeError("Symbolic-link database prohibited")

        path = path.resolve()

        production = Path(
            "/mnt/weathercam/data/hws_recovery_checkpoints.db"
        ).resolve()

        stage8 = BASE / "checkpoints.db"

        if not path.is_file():
            raise RuntimeError("Checkpoint fixture missing")

        if path.is_symlink():
            raise RuntimeError("Symbolic-link database prohibited")

        for protected in (production, stage8.resolve()):
            if protected.exists() and path.samefile(protected):
                raise RuntimeError("Protected checkpoint database")

        # Reject multiply linked SQLite files.
        # This prevents alternative hard-link filenames.
        info = path.stat()

        if info.st_nlink != 1:
            raise RuntimeError("Hard-linked checkpoint prohibited")

        now = datetime.now(timezone.utc)
        retry_at = (
            now + timedelta(minutes=2)
        ).isoformat()

        with sqlite3.connect(path) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")

            try:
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

                if attempt != ("STARTED", 8337, None):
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
                    "Stage 8 subprocess failed before recovery batch",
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
                    "Stage 8 recovery requires retry",
                    now.isoformat(),
                ))

                if updated.rowcount != 1:
                    raise RuntimeError("Checkpoint transition rejected")

                db.commit()

            except BaseException:
                db.rollback()
                raise

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "status": "FAILED",
            "next_retry_at": retry_at,
        }
