#!/usr/bin/env python3
"""Stage 7 clone-only checkpoint eligibility preflight.

Read-only. No recovery execution or database modifications.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)

MAX_ATTEMPTS = 5


def check(weather_path, checkpoint_path, checkpoint_id):
    """Validate checkpoint eligibility without modifying it."""

    if (
        not isinstance(checkpoint_id, int)
        or isinstance(checkpoint_id, bool)
        or checkpoint_id <= 0
    ):
        raise ValueError("Invalid checkpoint ID")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    with sqlite3.connect(
        f"{checkpoints.as_uri()}?mode=ro",
        uri=True,
    ) as db:
        row = db.execute("""
            SELECT station_id,sensor_code,hour_utc,
                   remaining_missing,attempt_count,
                   status,next_retry_at,terminal_failure
            FROM recovery_checkpoint
            WHERE id=?
        """, (checkpoint_id,)).fetchone()

    if row is None:
        raise RuntimeError("Checkpoint missing")

    (
        station, code, hour, remaining,
        attempts, status, retry_at, terminal,
    ) = row

    if status not in ("PENDING", "PARTIAL", "FAILED"):
        raise RuntimeError(
            f"Checkpoint not executable: {status}"
        )

    if terminal or attempts >= MAX_ATTEMPTS:
        raise RuntimeError("Retry limit reached")

    if remaining <= 0:
        raise RuntimeError("No missing observations")

    if retry_at:
        due = datetime.fromisoformat(retry_at)

        if due.tzinfo is None:
            raise RuntimeError("Invalid retry timezone")

        if datetime.now(timezone.utc) < due:
            raise RuntimeError("Retry not due")

    if hour < 0 or hour % 3600:
        raise RuntimeError("Invalid recovery hour")

    return {
        "checkpoint_id": checkpoint_id,
        "station": station,
        "sensor": code,
        "hour": hour,
        "missing": remaining,
        "attempts": attempts,
        "status": status,
        "execution_enabled": False,
    }
