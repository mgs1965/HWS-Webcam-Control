#!/usr/bin/env python3
"""HWS Stage 3C interrupted recovery reconciliation.

Read-only. No network requests or database mutations.
"""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_batch_correlation import correlate
from sqlite_v3_recovery_transitions import decide

BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

PRODUCTION = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
).resolve()

SOURCE = "METEOBRIDGE_LIVE_RECOVERY"
SOURCE_PATH = "meteobridge:database-ui:minute"


def readonly(path):
    path = path.resolve()

    if path == PRODUCTION:
        raise RuntimeError("Production database prohibited")

    if not path.is_file():
        raise RuntimeError(f"Database missing: {path}")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True
    )


def iso(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def count_missing(db, sensor_id, hour):
    observed = {
        ts for (ts,) in db.execute(
            """
            SELECT timestamp_utc
            FROM sensor_observation
            WHERE sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
            """,
            (sensor_id, hour, hour + 3600)
        )
        if ts % 60 == 0
    }

    required = set(range(hour, hour + 3600, 60))

    return len(required - observed)


def reconcile(checkpoint_id):
    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as weather:

        row = cp.execute(
            """
            SELECT
                c.station_id,
                c.sensor_code,
                c.hour_utc,
                c.remaining_missing,
                c.attempt_count,
                c.status,
                a.id,
                a.starting_batch_id,
                a.status
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
             AND a.attempt_number=c.attempt_count
            WHERE c.id=?
            """,
            (checkpoint_id,)
        ).fetchone()

        if row is None:
            return "REVIEW", "No matching checkpoint attempt"

        (
            station,
            code,
            hour,
            before,
            attempts,
            checkpoint_status,
            attempt_id,
            starting_batch,
            attempt_status,
        ) = row

        if checkpoint_status != "RUNNING":
            return "REVIEW", "Checkpoint is not RUNNING"

        if attempt_status != "STARTED":
            return "REVIEW", "Attempt is not STARTED"

        sensor = weather.execute(
            """
            SELECT id FROM sensor
            WHERE station_id=? AND code=?
            """,
            (station, code)
        ).fetchone()

        if sensor is None:
            return "REVIEW", "Sensor mapping missing"

        batches = weather.execute(
            """
            SELECT b.id
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE b.id>?
              AND s.code=?
              AND b.source_path=?
              AND b.selection_start=?
              AND b.selection_end=?
            ORDER BY b.id
            """,
            (
                starting_batch,
                SOURCE,
                SOURCE_PATH,
                iso(hour),
                iso(hour + 3540),
            )
        ).fetchall()

        if not batches:
            return "NO_BATCH", (
                "No matching committed recovery batch found"
            )

        if len(batches) != 1:
            return "REVIEW", (
                "Multiple matching batches; attribution ambiguous"
            )

        batch_id = batches[0][0]

        try:
            evidence = correlate(
                batch_id,
                station,
                code,
                hour
            )
        except (RuntimeError, ValueError) as exc:
            return "REVIEW", str(exc)

        after = count_missing(
            weather,
            sensor[0],
            hour
        )

        inserted = evidence["verified_inserted"]

        try:
            decision = decide(
                before=before,
                after=after,
                attempts=attempts,
                audit_inserted=inserted,
            )
        except ValueError as exc:
            return "REVIEW", str(exc)

        print("Checkpoint:", checkpoint_id)
        print("Attempt:", attempt_id)
        print("Starting batch:", starting_batch)
        print("Recovery batch:", batch_id)
        print("Missing before:", before)
        print("Missing now:", after)
        print("Verified insertions:", inserted)
        print("Proposed status:", decision.status)

        return "VERIFIED", (
            "Evidence consistent; eligible for "
            "controlled atomic finalisation"
        )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True
    )

    args = parser.parse_args()

    if args.checkpoint <= 0:
        parser.error("Invalid checkpoint ID")

    print("===== INTERRUPTED RECOVERY CHECK =====")
    print("Mode: READ ONLY")
    print()

    decision, reason = reconcile(args.checkpoint)

    print()
    print("Decision:", decision)
    print("Reason:", reason)

    print()
    print("No recovery executed")
    print("No database changes made")


if __name__ == "__main__":
    main()
