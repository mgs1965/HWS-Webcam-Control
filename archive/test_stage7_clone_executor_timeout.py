#!/usr/bin/env python3
"""Stage 7 worker integration using isolated SQLite databases."""

import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from sqlite_v3_recovery_stage7_worker import run, run_atomic_simulation, run_controlled_clone, run_continuous_atomic_simulation
from sqlite_v3_recovery_stage7_clone_execution_integration import run_mocked_clone


def main():
    print("===== STAGE 7 REAL SQLITE WORKER TEST =====")

    now = int(datetime.now(timezone.utc).timestamp())
    hour = ((now - 7200) // 3600) * 3600

    with tempfile.TemporaryDirectory(
        prefix="hws-stage7-worker-integration-"
    ) as tmp:

        base = Path(tmp)
        weather = base / "weather.db"
        checkpoints = base / "checkpoints.db"
        lock = base / "execution.lock"

        with sqlite3.connect(weather) as db:
            db.executescript("""
                CREATE TABLE sensor(
                    id INTEGER PRIMARY KEY,
                    station_id INTEGER,
                    code TEXT,
                    is_active INTEGER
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
                    source_resolution_minutes INTEGER
                );

                INSERT INTO source_system
                VALUES(3,'METEOBRIDGE_LIVE');

                INSERT INTO import_batch
                VALUES(100,3);

                INSERT INTO sensor
                VALUES(23,1,'thb1!0temp',1);

                INSERT INTO sensor
                VALUES(24,1,'th1!0temp',1);
            """)

            db.executemany("""
                INSERT INTO sensor_observation
                VALUES(?,?,1)
            """, [
                (hour + i * 60, 23)
                for i in range(6, 60)
            ])

            db.execute("""
                INSERT INTO sensor_observation
                VALUES(?,24,1)
            """, (now - 60,))

            db.commit()

        with sqlite3.connect(checkpoints) as cp:
            cp.execute("PRAGMA foreign_keys=ON")

            cp.executescript(
                Path(
                    "/tmp/hws-production-checkpoint-schema.sql"
                ).read_text()
            )

            cp.executescript(
                Path(
                    "sqlite_v3_recovery_production_snapshot.sql"
                ).read_text()
            )

            timestamp = datetime.now(timezone.utc).isoformat()

            cp.execute("""
                INSERT INTO recovery_checkpoint(
                    station_id,sensor_code,hour_utc,
                    expected_missing,remaining_missing,
                    created_at,updated_at
                )
                VALUES(1,'thb1!0temp',?,6,6,?,?)
            """, (hour, timestamp, timestamp))

            cp.commit()

        orchestration = run_controlled_clone(
            weather,
            checkpoints,
            1,
            lock,
        )

        assert orchestration["mode"] == "CLONE_ORCHESTRATION_DISABLED"
        assert orchestration["execution_enabled"] is False
        assert orchestration["controlled_clone_enabled"] is False
        assert orchestration["eligibility"]["missing"] == 6
        assert orchestration["weather_validation"]["missing"] == 6
        assert orchestration["weather_validation"]["collector_health"] == "HEALTHY"
        assert orchestration["weather_validation"]["station_health"] == "HEALTHY"

        print("PASS: Real SQLite orchestration preflight")
        print("PASS: Controlled execution remains disabled")

        with patch("subprocess.run") as subprocess_mock:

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

                result = run(
                    weather,
                    checkpoints,
                    1,
                    simulated_outcome=outcome,
                    lock_path=lock,
                )

                assert result["status"] == expected
                assert result["execution_enabled"] is False

                print(f"PASS: {kind} with real SQLite preflight")

            subprocess_mock.assert_not_called()

        print("PASS: No subprocess invoked")

        with sqlite3.connect(checkpoints) as cp:
            row = cp.execute("""
                SELECT status,attempt_count,remaining_missing
                FROM recovery_checkpoint
                WHERE id=1
            """).fetchone()

        assert row == ("PENDING", 0, 6), row

        print("PASS: Checkpoint unchanged")

        import subprocess
        import sqlite_v3_recovery_stage7_clone_preflight as clone_preflight

        def timeout_runner(command):
            raise subprocess.TimeoutExpired(command, 120)

        with patch.object(
            clone_preflight,
            "check_station",
            return_value="HEALTHY",
        ):
            try:
                run_mocked_clone(
                    weather,
                    checkpoints,
                    1,
                    lock,
                    runner=timeout_runner,
                )
            except subprocess.TimeoutExpired:
                print("PASS: Timeout propagated")
            else:
                raise AssertionError("Timeout unexpectedly accepted")

        with sqlite3.connect(checkpoints) as cp:
            checkpoint = cp.execute("""
                SELECT status,attempt_count,remaining_missing
                FROM recovery_checkpoint
                WHERE id=1
            """).fetchone()

            attempts = cp.execute("""
                SELECT id,status,recovery_batch_id
                FROM recovery_attempt
                WHERE checkpoint_id=1
            """).fetchall()

            assert len(attempts) == 1
            attempt_id, status, batch_id = attempts[0]

            snapshot_count = cp.execute("""
                SELECT COUNT(*)
                FROM recovery_attempt_missing_snapshot
                WHERE attempt_id=?
            """, (attempt_id,)).fetchone()[0]

        assert checkpoint == ("RUNNING", 1, 6), checkpoint
        assert status == "STARTED", status
        assert batch_id is None, batch_id
        assert snapshot_count == 6, snapshot_count

        print("PASS: RUNNING checkpoint preserved")
        print("PASS: STARTED attempt preserved")
        print("PASS: Six snapshots verified")

        try:
            run_atomic_simulation(
                weather,
                checkpoints,
                1,
                {"kind": "SUCCESS", "returncode": 0},
                lock,
            )
        except RuntimeError as exc:
            assert "Checkpoint not executable" in str(exc)
            print("PASS: Unsafe retry rejected")
        else:
            raise AssertionError("Unsafe retry accepted")

    print("===== WORKER INTEGRATION TEST PASSED =====")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
