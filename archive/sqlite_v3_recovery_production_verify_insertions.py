#!/usr/bin/env python3
"""Verify production recovery insertions using snapshot provenance.

Read-only. No recovery execution or database modifications.
"""

import sqlite3
from pathlib import Path


def readonly(path):
    path = Path(path).resolve()

    if not path.is_file():
        raise RuntimeError("Database missing")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def verify(weather_path, checkpoint_path, attempt_id, recovery_batch_id):
    if attempt_id <= 0 or recovery_batch_id <= 0:
        raise ValueError("Invalid attempt or batch ID")

    with readonly(checkpoint_path) as cp, readonly(weather_path) as db:
        attempt = cp.execute("""
            SELECT checkpoint_id,starting_batch_id,status
            FROM recovery_attempt
            WHERE id=?
        """, (attempt_id,)).fetchone()

        if attempt is None:
            raise RuntimeError("Attempt missing")

        checkpoint_id, starting_batch, status = attempt

        if status != "STARTED":
            raise RuntimeError("Attempt not STARTED")

        if recovery_batch_id <= starting_batch:
            raise RuntimeError("Recovery batch precedes attempt")

        checkpoint = cp.execute("""
            SELECT station_id,sensor_code,hour_utc,
                   remaining_missing,attempt_count,status
            FROM recovery_checkpoint
            WHERE id=?
        """, (checkpoint_id,)).fetchone()

        if checkpoint is None:
            raise RuntimeError("Checkpoint missing")

        station, code, hour, remaining, attempts, cp_status = checkpoint

        if cp_status != "RUNNING":
            raise RuntimeError("Checkpoint not RUNNING")

        attempt_number = cp.execute("""
            SELECT attempt_number
            FROM recovery_attempt
            WHERE id=?
        """, (attempt_id,)).fetchone()[0]

        if attempt_number != attempts:
            raise RuntimeError("Attempt number mismatch")

        sensor = db.execute("""
            SELECT id
            FROM sensor
            WHERE station_id=? AND code=?
        """, (station, code)).fetchone()

        if sensor is None:
            raise RuntimeError("Sensor mapping missing")

        expected_sensor_id = sensor[0]

        batch = db.execute("""
            SELECT s.code,b.source_path,
                   b.selection_start,b.selection_end,
                   b.status,b.rows_inserted
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE b.id=?
        """, (recovery_batch_id,)).fetchone()

        if batch is None:
            raise RuntimeError("Recovery batch missing")

        from datetime import datetime, timezone

        start_iso = datetime.fromtimestamp(
            hour, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        end_iso = datetime.fromtimestamp(
            hour + 3540, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        source, source_path, start, end, batch_status, reported = batch

        if (
            source != "METEOBRIDGE_LIVE_RECOVERY"
            or source_path != "meteobridge:database-ui:minute"
            or start != start_iso
            or end != end_iso
            or batch_status.lower() != "completed"
        ):
            raise RuntimeError("Recovery batch provenance mismatch")

        rows = cp.execute("""
            SELECT sensor_id,timestamp_utc,
                   starting_collector_batch_id
            FROM recovery_attempt_missing_snapshot
            WHERE attempt_id=?
            ORDER BY timestamp_utc
        """, (attempt_id,)).fetchall()

        if not rows:
            raise RuntimeError("Missing snapshot evidence")

        if len(rows) != remaining:
            raise RuntimeError("Snapshot count mismatch")

        for sensor_id, ts, collector_boundary in rows:
            if (
                sensor_id != expected_sensor_id
                or ts < hour
                or ts >= hour + 3600
                or ts % 60 != 0
            ):
                raise RuntimeError("Snapshot identity mismatch")

        recovery = 0
        collector = 0
        missing = 0

        for sensor_id, ts, collector_boundary in rows:
            observation = db.execute("""
                SELECT o.import_batch_id,
                       s.code,
                       b.status
                FROM sensor_observation o
                LEFT JOIN import_batch b
                  ON b.id=o.import_batch_id
                LEFT JOIN source_system s
                  ON s.id=b.source_system_id
                WHERE o.sensor_id=?
                  AND o.timestamp_utc=?
                  AND o.source_resolution_minutes=1
            """, (sensor_id, ts)).fetchone()

            if observation is None:
                missing += 1
                continue

            batch_id, source, batch_status = observation

            if (
                batch_id == recovery_batch_id
                and source == "METEOBRIDGE_LIVE_RECOVERY"
                and batch_status == "completed"
            ):
                recovery += 1

            elif (
                batch_id is not None
                and batch_id > collector_boundary
                and batch_id > starting_batch
                and source == "METEOBRIDGE_LIVE"
                and batch_status == "completed"
            ):
                collector += 1

            else:
                raise RuntimeError(
                    f"Unverified observation provenance: {ts}"
                )

        actual_batch_inserted = db.execute("""
            SELECT COUNT(*)
            FROM sensor_observation
            WHERE import_batch_id=?
              AND sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<?
        """, (
            recovery_batch_id,
            expected_sensor_id,
            hour,
            hour + 3600,
        )).fetchone()[0]

        if (
            reported != actual_batch_inserted
            or recovery != actual_batch_inserted
        ):
            raise RuntimeError("Recovery batch insertion mismatch")

        return {
            "checkpoint_id": checkpoint_id,
            "attempt_id": attempt_id,
            "recovery_inserted": recovery,
            "other_inserted": collector,
            "remaining_missing": missing,
            "snapshot_count": len(rows),
        }
