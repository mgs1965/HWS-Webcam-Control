#!/usr/bin/env python3
"""Read-only reconciliation of interrupted SQLite v3 recovery."""

import argparse
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

PRODUCTION = Path("/mnt/weathercam/data/harpenden_weather.db")


@dataclass(frozen=True)
class Reconciliation:
    checkpoint_id: int
    status: str
    expected_missing: int
    recorded_remaining: int
    actual_remaining: int
    recovered_since_registration: int
    decision: str
    reason: str


def readonly(path):
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True
    )


def count_missing(weather, sensor_id, hour):
    observed = {
        ts for (ts,) in weather.execute(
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

    expected = set(range(hour, hour + 3600, 60))
    return len(expected - observed)


def reconcile(checkpoint_id):
    if checkpoint_id <= 0:
        raise ValueError("Invalid checkpoint ID")

    for path in (WEATHER, CHECKPOINTS):
        if not path.is_file():
            raise RuntimeError(f"Missing database: {path}")

        if path.resolve() == PRODUCTION.resolve():
            raise RuntimeError("Production database prohibited")

    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as weather:

        row = cp.execute(
            """
            SELECT station_id,sensor_code,hour_utc,
                   expected_missing,remaining_missing,
                   status
            FROM recovery_checkpoint
            WHERE id=?
            """,
            (checkpoint_id,)
        ).fetchone()

        if row is None:
            raise ValueError("Checkpoint not found")

        (
            station,
            code,
            hour,
            expected_missing,
            recorded_remaining,
            status,
        ) = row

        sensor = weather.execute(
            """
            SELECT id
            FROM sensor
            WHERE station_id=? AND code=?
            """,
            (station, code)
        ).fetchone()

        if sensor is None:
            return Reconciliation(
                checkpoint_id,
                status,
                expected_missing,
                recorded_remaining,
                -1,
                0,
                "REVIEW",
                "Sensor mapping missing",
            )

        actual_remaining = count_missing(
            weather, sensor[0], hour
        )

        progress = (
            recorded_remaining - actual_remaining
        )

        if status == "COMPLETE":
            if actual_remaining == 0:
                decision = "COMPLETE"
                reason = "Previously verified completion"
            else:
                decision = "REVIEW"
                reason = "Completed checkpoint has missing data"

        elif actual_remaining == 0:
            decision = "COMPLETE"
            reason = "All minute observations present"

        elif progress > 0:
            decision = "PARTIAL"
            reason = "Additional observations now present"

        elif progress == 0:
            decision = "UNCHANGED"
            reason = "No additional observations detected"

        else:
            decision = "REVIEW"
            reason = "Actual missing exceeds recorded remaining"

        return Reconciliation(
            checkpoint_id,
            status,
            expected_missing,
            recorded_remaining,
            actual_remaining,
            max(0, progress),
            decision,
            reason,
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True
    )

    args = parser.parse_args()

    result = reconcile(args.checkpoint)

    print("===== INTERRUPTED RECOVERY RECONCILIATION =====")
    print("Mode: READ ONLY")
    print("Checkpoint:", result.checkpoint_id)
    print("Current status:", result.status)
    print("Original missing:", result.expected_missing)
    print("Recorded remaining:", result.recorded_remaining)
    print("Actual remaining:", result.actual_remaining)
    print(
        "Observed progress:",
        result.recovered_since_registration
    )
    print("Decision:", result.decision)
    print("Reason:", result.reason)

    print()
    print("No checkpoint changes")
    print("No weather database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
