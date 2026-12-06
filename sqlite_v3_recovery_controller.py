#!/usr/bin/env python3
"""HWS Stage 3C recovery controller: read-only preflight."""

import argparse
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

BASE = Path("/mnt/weathercam/meteobridge-analysis")

DEFAULT_WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
DEFAULT_CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

PRODUCTION = Path("/mnt/weathercam/data/harpenden_weather.db")


def connect_readonly(path):
    if not path.is_file():
        raise SystemExit(f"Missing database: {path}")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True
    )


def count_missing(weather, station, code, hour):
    sensor = weather.execute(
        """
        SELECT id
        FROM sensor
        WHERE station_id=? AND code=?
        """,
        (station, code)
    ).fetchone()

    if sensor is None:
        raise ValueError("Sensor mapping missing")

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
            (sensor[0], hour, hour + 3600)
        )
    }

    expected = set(range(hour, hour + 3600, 60))

    return len(expected - observed)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--weather-db",
        default=str(DEFAULT_WEATHER)
    )

    parser.add_argument(
        "--checkpoint-db",
        default=str(DEFAULT_CHECKPOINTS)
    )

    args = parser.parse_args()

    weather_path = Path(args.weather_db).resolve()
    checkpoint_path = Path(args.checkpoint_db).resolve()

    # Strict development-only safeguards.
    if weather_path != DEFAULT_WEATHER.resolve():
        raise SystemExit(
            "REFUSED: Approved weather clone only"
        )

    if checkpoint_path != DEFAULT_CHECKPOINTS.resolve():
        raise SystemExit(
            "REFUSED: Approved checkpoint database only"
        )

    if (
        weather_path == PRODUCTION.resolve()
        or checkpoint_path == PRODUCTION.resolve()
    ):
        raise SystemExit("REFUSED: Production database")

    now = datetime.now(timezone.utc)

    print("===== HWS RECOVERY CONTROLLER STAGE 3C =====")
    print("Mode: DRY RUN")
    print("Weather database:", weather_path)
    print("Checkpoint database:", checkpoint_path)
    print()

    summary = {
        "COMPLETE": 0,
        "TERMINAL": 0,
        "WAIT": 0,
        "READY": 0,
        "RUNNING": 0,
        "VERIFY": 0,
        "ERROR": 0,
    }

    with connect_readonly(weather_path) as weather, \
         connect_readonly(checkpoint_path) as cp:

        rows = cp.execute(
            """
            SELECT
                id,
                station_id,
                sensor_code,
                hour_utc,
                expected_missing,
                remaining_missing,
                attempt_count,
                status,
                next_retry_at,
                terminal_failure
            FROM recovery_checkpoint
            ORDER BY id
            """
        ).fetchall()

        for row in rows:
            (
                checkpoint_id,
                station,
                code,
                hour,
                expected_missing,
                recorded_remaining,
                attempts,
                status,
                retry_at,
                terminal,
            ) = row

            print("Checkpoint:", checkpoint_id)
            print("Sensor:", station, code)
            print("Status:", status)
            print("Attempts:", attempts)

            try:
                actual_missing = count_missing(
                    weather,
                    station,
                    code,
                    hour
                )
            except ValueError as exc:
                print("Decision: ERROR")
                print("Reason:", exc)
                summary["ERROR"] += 1
                print()
                continue

            print("Recorded remaining:", recorded_remaining)
            print("Actual missing:", actual_missing)

            if status == "COMPLETE":
                if actual_missing == 0:
                    decision = "COMPLETE"
                else:
                    decision = "ERROR"

            elif terminal:
                decision = "TERMINAL"

            elif actual_missing == 0:
                decision = "VERIFY"

            elif status == "RUNNING":
                decision = "RUNNING"

            elif attempts >= 5:
                decision = "TERMINAL"

            elif retry_at:
                due = datetime.fromisoformat(retry_at)

                if due.tzinfo is None:
                    decision = "ERROR"
                elif now < due:
                    decision = "WAIT"
                else:
                    decision = "READY"

            else:
                decision = "READY"

            summary[decision] += 1

            print("Decision:", decision)
            print()

    print("===== SUMMARY =====")

    for decision, count in summary.items():
        print(f"{decision}: {count}")

    print()
    print("No recovery requests executed")
    print("No checkpoint changes made")
    print("No weather database changes made")
    print("STAGE 3C DRY RUN COMPLETE")


if __name__ == "__main__":
    main()
