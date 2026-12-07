#!/usr/bin/env python3
"""Read-only HWS production rollback readiness checker.

Checks candidate weather and checkpoint databases.
Never restores, modifies or executes recovery.
"""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def readonly(path):
    path = Path(path).resolve(strict=True)

    if not path.is_file():
        raise RuntimeError("Database path is not a file")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def check_database(db, name):
    result = db.execute(
        "PRAGMA integrity_check"
    ).fetchone()[0]

    if result != "ok":
        raise RuntimeError(
            f"{name} SQLite integrity failure"
        )

    violations = db.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if violations:
        raise RuntimeError(
            f"{name} foreign-key violations"
        )


def check(weather_path, checkpoint_path):
    findings = []

    with readonly(weather_path) as weather, \
         readonly(checkpoint_path) as cp:

        check_database(weather, "Weather")
        check_database(cp, "Checkpoint")

        checkpoints = cp.execute("""
            SELECT id,station_id,sensor_code,hour_utc,
                   status,remaining_missing
            FROM recovery_checkpoint
            ORDER BY id
        """).fetchall()

        if not checkpoints:
            findings.append((
                0,
                "REVIEW",
                "No checkpoints available to establish recovery history",
            ))

        for checkpoint_id, station, code, hour, status, recorded in checkpoints:

            if status == "RUNNING":
                findings.append((
                    checkpoint_id,
                    "HOLD",
                    "Interrupted attempt requires reconciliation",
                ))
                continue

            sensor = weather.execute("""
                SELECT id
                FROM sensor
                WHERE station_id=? AND code=?
            """, (station, code)).fetchone()

            if sensor is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Sensor mapping missing",
                ))
                continue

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

            actual = len(
                set(range(hour, hour + 3600, 60))
                - observed
            )

            if actual != recorded:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Missing count mismatch: recorded={recorded}, actual={actual}",
                ))

            elif status == "COMPLETE" and actual != 0:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Completed checkpoint has missing observations",
                ))

        attempts = cp.execute("""
            SELECT id,checkpoint_id,attempt_number,
                   starting_batch_id,recovery_batch_id,
                   verified_inserted,status
            FROM recovery_attempt
            ORDER BY id
        """).fetchall()

        for (
            attempt_id,
            checkpoint_id,
            attempt_number,
            starting_batch,
            recovery_batch,
            verified_inserted,
            attempt_status,
        ) in attempts:

            if attempt_status == "STARTED":
                findings.append((
                    checkpoint_id,
                    "HOLD",
                    f"Attempt {attempt_id} requires reconciliation",
                ))
                continue

            if recovery_batch is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Attempt {attempt_id} missing recovery batch",
                ))
                continue

            if recovery_batch <= starting_batch:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Attempt {attempt_id} invalid batch ordering",
                ))
                continue

            checkpoint = cp.execute("""
                SELECT station_id,sensor_code,hour_utc,
                       attempt_count
                FROM recovery_checkpoint
                WHERE id=?
            """, (checkpoint_id,)).fetchone()

            if checkpoint is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Attempt checkpoint missing",
                ))
                continue

            station, code, hour, attempts_recorded = checkpoint

            if attempt_number > attempts_recorded:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Attempt number exceeds checkpoint count",
                ))
                continue

            start = datetime.fromtimestamp(
                hour, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            end = datetime.fromtimestamp(
                hour + 3540, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            batch = weather.execute("""
                SELECT s.code,b.source_path,
                       b.selection_start,b.selection_end,
                       b.status,b.rows_inserted
                FROM import_batch b
                JOIN source_system s
                  ON s.id=b.source_system_id
                WHERE b.id=?
            """, (recovery_batch,)).fetchone()

            if batch is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Recovery batch {recovery_batch} missing",
                ))
                continue

            source, path, batch_start, batch_end, status, inserted = batch

            sensor = weather.execute("""
                SELECT id FROM sensor
                WHERE station_id=? AND code=?
            """, (station, code)).fetchone()

            if sensor is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Recovery sensor mapping missing",
                ))
                continue

            actual_inserted = weather.execute("""
                SELECT COUNT(*)
                FROM sensor_observation
                WHERE import_batch_id=?
                  AND sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (
                recovery_batch,
                sensor[0],
                hour,
                hour + 3600,
            )).fetchone()[0]

            if (
                source != "METEOBRIDGE_LIVE_RECOVERY"
                or path != "meteobridge:database-ui:minute"
                or batch_start != start
                or batch_end != end
                or status.lower() != "completed"
                or inserted != verified_inserted
                or actual_inserted != verified_inserted
            ):
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Recovery batch {recovery_batch} provenance mismatch",
                ))

    return findings


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--weather", required=True)
    parser.add_argument("--checkpoints", required=True)

    args = parser.parse_args()

    findings = check(
        args.weather,
        args.checkpoints,
    )

    print("===== HWS ROLLBACK READINESS =====")
    print("Mode: READ ONLY")

    if findings:
        for checkpoint_id, decision, reason in findings:
            print(
                f"Checkpoint {checkpoint_id}: "
                f"{decision}: {reason}"
            )

        print("ROLLBACK READINESS: REVIEW REQUIRED")
        raise SystemExit(2)

    print("PASS: No checkpoint inconsistencies detected")
    print("ROLLBACK READINESS: CONSISTENT")
    print("RESTORE AUTHORISATION: NOT GRANTED")
    print("RECOVERY EXECUTION: NOT AUTHORISED")
    print("No database changes")


if __name__ == "__main__":
    main()
