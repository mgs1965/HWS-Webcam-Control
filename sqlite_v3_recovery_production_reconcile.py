#!/usr/bin/env python3
"""HWS production recovery reconciliation.

Read-only consistency checker.
No database changes or Meteobridge requests.
"""

import argparse
import sqlite3
from pathlib import Path

from sqlite_v3_recovery_production_preview_config import validate

import sqlite_v3_recovery_interrupted as interrupted
import sqlite_v3_recovery_batch_correlation as correlation

WEATHER = Path("/mnt/weathercam/data/harpenden_weather.db")
CHECKPOINTS = Path("/mnt/weathercam/data/hws_recovery_checkpoints.db")


def readonly(path):
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True,
    )


def reconcile(checkpoint_id):
    validate()

    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as weather:
        row = cp.execute("""
            SELECT station_id, sensor_code, hour_utc,
                   status, remaining_missing, attempt_count
            FROM recovery_checkpoint
            WHERE id=?
        """, (checkpoint_id,)).fetchone()

        if row is None:
            return "REVIEW", "Checkpoint missing"

        station, code, hour, status, remaining, attempts = row

        if status == "RUNNING":
            original_weather = interrupted.WEATHER
            original_checkpoints = interrupted.CHECKPOINTS
            original_correlation = correlation.DB
            original_readonly = interrupted.readonly

            try:
                interrupted.WEATHER = WEATHER
                interrupted.CHECKPOINTS = CHECKPOINTS
                correlation.DB = WEATHER

                def production_readonly(path):
                    path = Path(path).resolve()

                    allowed = {
                        WEATHER.resolve(),
                        CHECKPOINTS.resolve(),
                    }

                    if path not in allowed:
                        raise RuntimeError(
                            "Unapproved production reconciliation database"
                        )

                    return sqlite3.connect(
                        f"{path.as_uri()}?mode=ro",
                        uri=True,
                    )

                interrupted.readonly = production_readonly

                decision, reason = interrupted.reconcile(
                    checkpoint_id
                )

                if decision == "VERIFIED":
                    return "VERIFIED", reason

                if decision == "NO_BATCH":
                    return "NO_BATCH", reason

                return "REVIEW", reason

            finally:
                interrupted.WEATHER = original_weather
                interrupted.CHECKPOINTS = original_checkpoints
                correlation.DB = original_correlation
                interrupted.readonly = original_readonly

        sensor = weather.execute("""
            SELECT id
            FROM sensor
            WHERE station_id=? AND code=?
        """, (station, code)).fetchone()

        if sensor is None:
            return "REVIEW", "Sensor mapping missing"

        observed = {
            ts for (ts,) in weather.execute("""
                SELECT timestamp_utc
                FROM sensor_observation
                WHERE sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (sensor[0], hour, hour + 3600))
            if ts % 60 == 0
        }

        actual_missing = len(
            set(range(hour, hour + 3600, 60)) - observed
        )

        if actual_missing != remaining:
            return (
                "REVIEW",
                f"Missing count differs: checkpoint={remaining}, "
                f"actual={actual_missing}",
            )

        return "CONSISTENT", "Checkpoint matches weather observations"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=int, required=True)
    args = parser.parse_args()

    if args.checkpoint <= 0:
        parser.error("Positive checkpoint ID required")

    decision, reason = reconcile(args.checkpoint)

    print("===== PRODUCTION RECOVERY RECONCILIATION =====")
    print("Mode: READ ONLY")
    print("Checkpoint:", args.checkpoint)
    print("Decision:", decision)
    print("Reason:", reason)
    print("No database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
