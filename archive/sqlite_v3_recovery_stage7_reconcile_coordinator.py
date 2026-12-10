#!/usr/bin/env python3
"""Stage 7 clone-only interrupted recovery reconciliation.

Read-only. No checkpoint finalisation or recovery execution.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_production_evidence_coordinator import (
    assess,
    PRODUCTION_WEATHER,
    PRODUCTION_CHECKPOINTS,
)
from sqlite_v3_recovery_stage7_reconciliation import (
    decide_reconciliation,
)

SOURCE = "METEOBRIDGE_LIVE_RECOVERY"
SOURCE_PATH = "meteobridge:database-ui:minute"


def readonly(path):
    path = Path(path).resolve()

    if not path.is_file():
        raise RuntimeError("Database missing")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def iso(timestamp):
    return datetime.fromtimestamp(
        timestamp, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def reconcile(weather_path, checkpoint_path, checkpoint_id):
    """Assess an interrupted attempt without modifying databases."""

    weather_path = Path(weather_path).resolve()
    checkpoint_path = Path(checkpoint_path).resolve()

    if checkpoint_id <= 0:
        raise ValueError("Invalid checkpoint ID")

    # Clone-only protection.
    for candidate in (weather_path, checkpoint_path):
        for production in (
            PRODUCTION_WEATHER.resolve(),
            PRODUCTION_CHECKPOINTS.resolve(),
        ):
            if candidate == production or (
                candidate.exists()
                and production.exists()
                and candidate.samefile(production)
            ):
                raise RuntimeError("Production database prohibited")

    if weather_path == checkpoint_path or (
        weather_path.exists()
        and checkpoint_path.exists()
        and weather_path.samefile(checkpoint_path)
    ):
        raise RuntimeError("Database identity conflict")

    with readonly(checkpoint_path) as cp, readonly(weather_path) as db:
        row = cp.execute("""
            SELECT c.station_id,c.sensor_code,c.hour_utc,
                   c.remaining_missing,c.attempt_count,
                   c.status,a.id,a.starting_batch_id,
                   a.status,a.recovery_batch_id
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
             AND a.attempt_number=c.attempt_count
            WHERE c.id=?
        """, (checkpoint_id,)).fetchone()

        if row is None:
            return "REVIEW", "Matching attempt missing"

        (
            station, code, hour, before, attempts,
            checkpoint_status, attempt_id,
            starting_batch, attempt_status,
            existing_batch,
        ) = row

        if checkpoint_status != "RUNNING":
            return "REVIEW", "Checkpoint not RUNNING"

        if attempt_status != "STARTED" or existing_batch is not None:
            return "REVIEW", "Attempt not eligible"

        batches = db.execute("""
            SELECT b.id,b.status
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE b.id>?
              AND s.code=?
              AND b.source_path=?
              AND b.selection_start=?
              AND b.selection_end=?
            ORDER BY b.id
        """, (
            starting_batch,
            SOURCE,
            SOURCE_PATH,
            iso(hour),
            iso(hour + 3540),
        )).fetchall()

    if not batches:
        return decide_reconciliation(0)

    if len(batches) != 1:
        return decide_reconciliation(len(batches))

    batch_id, status = batches[0]

    if not isinstance(status, str) or status.lower() != "completed":
        return "REVIEW", "Recovery batch not completed"

    try:
        assessment = assess(
            weather_path=weather_path,
            checkpoint_path=checkpoint_path,
            checkpoint_id=checkpoint_id,
            attempt_id=attempt_id,
            recovery_batch_id=batch_id,
            before=before,
            attempts=attempts,
        )
    except (RuntimeError, ValueError, sqlite3.Error):
        return "REVIEW", "Recovery provenance verification failed"

    return decide_reconciliation(1, assessment)
