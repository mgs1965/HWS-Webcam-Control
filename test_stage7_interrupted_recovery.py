#!/usr/bin/env python3
"""Stage 7 isolated interruption safety test."""

import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from sqlite_v3_recovery_production_snapshot import capture
import sqlite_v3_recovery_production_evidence_coordinator as coordinator
from sqlite_v3_recovery_stage7_execution_simulator import simulate
from sqlite_v3_recovery_stage7_lock import execution_lock


def main():
    print("===== STAGE 7 INTERRUPTION SAFETY TEST =====")

    with tempfile.TemporaryDirectory(prefix="hws-stage7-interrupt-") as tmp:
        base = Path(tmp)
        weather = base / "weather.db"
        checkpoints = base / "checkpoints.db"

        hour = 1796547600

        with sqlite3.connect(weather) as db:
            db.executescript("""
                CREATE TABLE sensor(
                    id INTEGER PRIMARY KEY,
                    station_id INTEGER,
                    code TEXT
                );

                CREATE TABLE source_system(
                    id INTEGER PRIMARY KEY,
                    code TEXT
                );

                CREATE TABLE import_batch(
                    id INTEGER PRIMARY KEY,
                    source_system_id INTEGER
                );

                CREATE TABLE sensor_observation(
                    timestamp_utc INTEGER,
                    sensor_id INTEGER,
                    import_batch_id INTEGER,
                    source_resolution_minutes INTEGER
                );

                INSERT INTO sensor VALUES(23,1,'thb1!0temp');
                INSERT INTO source_system
                VALUES(3,'METEOBRIDGE_LIVE');
                INSERT INTO import_batch VALUES(100,3);
            """)

            db.executemany("""
                INSERT INTO sensor_observation
                VALUES(?,?,?,1)
            """, [
                (hour + i * 60, 23, 100)
                for i in range(6, 60)
            ])

            db.commit()

        with sqlite3.connect(checkpoints) as cp:
            schema = Path(
                "/tmp/hws-production-checkpoint-schema.sql"
            )

            cp.executescript(schema.read_text())

            cp.executescript(
                Path(
                    "sqlite_v3_recovery_production_snapshot.sql"
                ).read_text()
            )

            now = datetime.now(timezone.utc).isoformat()

            cp.execute("""
                INSERT INTO recovery_checkpoint(
                    station_id,sensor_code,hour_utc,
                    expected_missing,remaining_missing,
                    created_at,updated_at
                )
                VALUES(1,'thb1!0temp',?,6,6,?,?)
            """, (hour, now, now))

            checkpoint_id = cp.execute(
                "SELECT last_insert_rowid()"
            ).fetchone()[0]

            cp.commit()

        lock_path = base / "stage7-execution.lock"

        with execution_lock(lock_path):
            snapshot = capture(
                weather,
                checkpoints,
                checkpoint_id,
                1,
                "thb1!0temp",
                hour,
                6,
            )

            print("PASS: Atomic attempt registered")

            handoff = {
                "checkpoint_id": checkpoint_id,
                "weather": str(weather),
                "checkpoints": str(checkpoints),
                "execution_enabled": False,
                "mode": "CLONE_ONLY_HANDOFF",
                "command": [
                    "/usr/bin/python3",
                    "recover_live_meteobridge_minutes_v2.py",
                    "--db", str(weather),
                    "--only", "thb1!0temp",
                ],
            }

            for kind, expected in (
                ("SUCCESS", "VERIFY_REQUIRED"),
                ("FAILURE", "RECONCILIATION_REQUIRED"),
                ("TIMEOUT", "RECONCILIATION_REQUIRED"),
                ("INTERRUPTED", "RECONCILIATION_REQUIRED"),
            ):
                outcome = {"kind": kind}

                if kind == "SUCCESS":
                    outcome["returncode"] = 0
                elif kind == "FAILURE":
                    outcome["returncode"] = 1

                result = simulate(handoff, outcome)

                assert result["status"] == expected
                assert result["execution_enabled"] is False

                print(f"PASS: {kind} outcome preserved")

            with patch.object(
                coordinator,
                "verify_insertions",
                side_effect=RuntimeError(
                    "Simulated provenance failure"
                ),
            ):
                try:
                    coordinator.assess(
                        weather,
                        checkpoints,
                        checkpoint_id,
                        snapshot["attempt_id"],
                        101,
                        6,
                        1,
                    )
                except RuntimeError as exc:
                    assert str(exc) == "Simulated provenance failure"
                    print("PASS: Verification failure propagated")
                else:
                    raise AssertionError(
                        "Verification failure unexpectedly accepted"
                    )

            with sqlite3.connect(checkpoints) as cp:
                status = cp.execute("""
                    SELECT status,remaining_missing,attempt_count
                    FROM recovery_checkpoint
                    WHERE id=?
                """, (checkpoint_id,)).fetchone()

                attempt = cp.execute("""
                    SELECT status,recovery_batch_id
                    FROM recovery_attempt
                    WHERE id=?
                """, (snapshot["attempt_id"],)).fetchone()

                assert status == ("RUNNING", 6, 1), status
                assert attempt == ("STARTED", None), attempt

            print("PASS: RUNNING checkpoint preserved")
            print("PASS: STARTED attempt preserved")
            print("PASS: No unverified finalisation")

    print("===== INTERRUPTION SAFETY TEST PASSED =====")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
