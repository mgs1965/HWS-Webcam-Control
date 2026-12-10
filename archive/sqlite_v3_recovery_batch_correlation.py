#!/usr/bin/env python3
"""HWS Stage 3C recovery attempt-to-batch correlation."""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-v2-test-20261205.db"
)

SOURCE = "METEOBRIDGE_LIVE_RECOVERY"
SOURCE_PATH = "meteobridge:database-ui:minute"


def readonly():
    if not DB.is_file():
        raise RuntimeError("Recovery clone missing")

    return sqlite3.connect(
        f"{DB.resolve().as_uri()}?mode=ro",
        uri=True
    )


def iso(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def correlate(batch_id, station, code, hour):
    if batch_id <= 0:
        raise ValueError("Invalid previous batch ID")

    if station not in (0, 1, 2):
        raise ValueError("Invalid station")

    if hour < 0 or hour % 3600:
        raise ValueError("Invalid historical hour")

    with readonly() as db:

        sensor = db.execute(
            """
            SELECT id
            FROM sensor
            WHERE station_id=? AND code=?
            """,
            (station, code)
        ).fetchone()

        if sensor is None:
            raise RuntimeError("Sensor mapping missing")

        sensor_id = sensor[0]

        batches = db.execute(
            """
            SELECT
                b.id,
                s.code,
                b.source_path,
                b.selection_start,
                b.selection_end,
                b.status,
                b.rows_inserted
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE b.id=?
              AND s.code=?
              AND b.source_path=?
              AND b.selection_start=?
              AND b.selection_end=?
            ORDER BY b.id
            """,
            (
                batch_id,
                SOURCE,
                SOURCE_PATH,
                iso(hour),
                iso(hour + 3540),
            )
        ).fetchall()

        if len(batches) != 1:
            raise RuntimeError(
                "Expected exactly one matching recovery batch"
            )

        (
            batch_id,
            source,
            source_path,
            start,
            end,
            status,
            reported_inserted,
        ) = batches[0]

        if status.lower() != "completed":
            raise RuntimeError("Recovery batch incomplete")

        actual_inserted = db.execute(
            """
            SELECT COUNT(*)
            FROM sensor_observation
            WHERE import_batch_id=?
              AND sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<?
            """,
            (
                batch_id,
                sensor_id,
                hour,
                hour + 3600,
            )
        ).fetchone()[0]

        if reported_inserted != actual_inserted:
            raise RuntimeError(
                "Batch insertion provenance mismatch"
            )

        return {
            "batch_id": batch_id,
            "station": station,
            "sensor": code,
            "reported_inserted": reported_inserted,
            "verified_inserted": actual_inserted,
            "status": status,
        }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--batch-id",
        type=int,
        required=True
    )

    parser.add_argument(
        "--station",
        type=int,
        required=True
    )

    parser.add_argument(
        "--sensor",
        required=True
    )

    parser.add_argument(
        "--hour",
        type=int,
        required=True
    )

    args = parser.parse_args()

    result = correlate(
        args.batch_id,
        args.station,
        args.sensor,
        args.hour,
    )

    print("===== RECOVERY BATCH CORRELATION =====")

    for key, value in result.items():
        print(f"{key}: {value}")

    print()
    print("PASS: Recovery batch correlated")
    print("No database changes made")


if __name__ == "__main__":
    main()
