#!/usr/bin/env python3
"""Production recovery before-state snapshot capture."""

import sqlite3
from pathlib import Path

from sqlite_v3_recovery_atomic_start import start_atomic


def readonly(path):
    path = Path(path).resolve()

    if not path.is_file():
        raise RuntimeError("Weather database missing")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def capture(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    station,
    code,
    hour,
    expected_missing,
):
    """Atomically register attempt and missing-timestamp evidence."""

    if hour < 0 or hour % 3600:
        raise ValueError("Invalid recovery hour")

    with readonly(weather_path) as weather:
        sensor = weather.execute("""
            SELECT id
            FROM sensor
            WHERE station_id=? AND code=?
        """, (station, code)).fetchone()

        if sensor is None:
            raise RuntimeError("Sensor mapping missing")

        sensor_id = sensor[0]

        observed = {
            ts for (ts,) in weather.execute("""
                SELECT timestamp_utc
                FROM sensor_observation
                WHERE sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (sensor_id, hour, hour + 3600))
            if ts % 60 == 0
        }

        missing = sorted(
            set(range(hour, hour + 3600, 60)) - observed
        )

        starting_batch = weather.execute("""
            SELECT COALESCE(MAX(id),0)
            FROM import_batch
        """).fetchone()[0]

        collector_batch = weather.execute("""
            SELECT COALESCE(MAX(b.id),0)
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE s.code='METEOBRIDGE_LIVE'
        """).fetchone()[0]

    if len(missing) != expected_missing:
        raise RuntimeError("Missing-timestamp count changed")

    with sqlite3.connect(str(checkpoint_path)) as cp:
        cp.execute("PRAGMA foreign_keys=ON")
        cp.execute("BEGIN IMMEDIATE")

        try:
            attempt_id, attempt_number = start_atomic(
                cp,
                checkpoint_id=checkpoint_id,
                starting_batch_id=starting_batch,
                expected_identity=(
                    station,
                    code,
                    hour,
                    expected_missing,
                ),
            )

            cp.executemany("""
                INSERT INTO recovery_attempt_missing_snapshot(
                    attempt_id,
                    sensor_id,
                    timestamp_utc,
                    starting_collector_batch_id
                )
                VALUES(?,?,?,?)
            """, [
                (
                    attempt_id,
                    sensor_id,
                    ts,
                    collector_batch,
                )
                for ts in missing
            ])

            recorded = cp.execute("""
                SELECT COUNT(*)
                FROM recovery_attempt_missing_snapshot
                WHERE attempt_id=?
            """, (attempt_id,)).fetchone()[0]

            if recorded != expected_missing:
                raise RuntimeError("Snapshot count mismatch")

            cp.commit()

        except BaseException:
            cp.rollback()
            raise

    return {
        "attempt_id": attempt_id,
        "attempt_number": attempt_number,
        "sensor_id": sensor_id,
        "missing": missing,
        "starting_batch": starting_batch,
        "collector_batch": collector_batch,
    }
