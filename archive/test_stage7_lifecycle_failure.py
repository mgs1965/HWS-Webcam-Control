#!/usr/bin/env python3
"""Isolated HWS production recovery integration rehearsal."""

import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_production_snapshot import capture
from sqlite_v3_recovery_production_verify_insertions import verify
from sqlite_v3_recovery_production_finalise import finalise_production
from sqlite_v3_recovery_production_evidence_coordinator import assess
from sqlite_v3_recovery_stage7_reconcile_coordinator import reconcile as reconcile_stage7
from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage7_test_lifecycle import rehearse
from sqlite_v3_recovery_stage7_worker_finalise import prepare_finalisation


def main():
    print("===== PRODUCTION RECOVERY INTEGRATION TEST =====")

    with tempfile.TemporaryDirectory(prefix="hws-integration-") as tmp:
        base = Path(tmp)
        weather_path = base / "weather.db"
        checkpoint_path = base / "checkpoints.db"

        hour = 1796547600
        timestamps = [hour + i * 60 for i in range(6)]

        with sqlite3.connect(weather_path) as db:
            db.execute("PRAGMA journal_mode=WAL")

            db.executescript("""
                CREATE TABLE source_system(
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL
                );

                CREATE TABLE sensor(
                    id INTEGER PRIMARY KEY,
                    station_id INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE import_batch(
                    id INTEGER PRIMARY KEY,
                    source_system_id INTEGER NOT NULL,
                    source_path TEXT NOT NULL,
                    selection_start TEXT,
                    selection_end TEXT,
                    status TEXT NOT NULL,
                    rows_inserted INTEGER NOT NULL
                );

                CREATE TABLE sensor_observation(
                    timestamp_utc INTEGER NOT NULL,
                    sensor_id INTEGER NOT NULL,
                    import_batch_id INTEGER,
                    source_resolution_minutes INTEGER NOT NULL,
                    PRIMARY KEY(timestamp_utc,sensor_id)
                );
            """)

            db.executemany(
                "INSERT INTO source_system VALUES(?,?)",
                [
                    (3, "METEOBRIDGE_LIVE"),
                    (4, "METEOBRIDGE_LIVE_RECOVERY"),
                ],
            )

            db.execute(
                "INSERT INTO sensor(id,station_id,code) VALUES(23,1,'thb1!0temp')"
            )

            # Existing collector batch establishes the boundary.
            db.execute("""
                INSERT INTO import_batch
                VALUES(100,3,'meteobridge:template.cgi:v3.3',
                       NULL,NULL,'completed',0)
            """)

        # Populate the 54 observations already present.
        # Leave exactly six timestamps missing.
        with sqlite3.connect(weather_path) as db:
            existing = [
                (hour + i * 60, 23, 100)
                for i in range(6, 60)
            ]

            db.executemany("""
                INSERT INTO sensor_observation
                VALUES(?,?,?,1)
            """, existing)

            db.commit()

        with sqlite3.connect(checkpoint_path) as cp:
            cp.execute("PRAGMA journal_mode=WAL")

            # Use the already validated production schema.
            schema = Path(
                "/tmp/hws-production-checkpoint-schema.sql"
            )

            if not schema.is_file():
                raise RuntimeError(
                    "Validated checkpoint schema export missing"
                )

            cp.executescript(schema.read_text())

            snapshot_schema = Path(
                "sqlite_v3_recovery_production_snapshot.sql"
            )

            cp.executescript(snapshot_schema.read_text())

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


        def failing_insertions(weather, eligibility, snapshot):
            assert len(snapshot["missing"]) == 6
            raise RuntimeError("Simulated recovery interruption")

        from unittest.mock import patch
        import sqlite_v3_recovery_stage7_weather_preflight as wp

        with patch.object(
            wp, "classify", return_value="HEALTHY"
        ), patch.object(
            wp, "check_station", return_value="HEALTHY"
        ), patch("subprocess.run") as subprocess_mock:

            try:
                rehearse(
                    weather_path,
                    checkpoint_path,
                    checkpoint_id,
                    lock_path,
                    failing_insertions,
                )
            except RuntimeError as exc:
                assert str(exc) == "Simulated recovery interruption"
                print("PASS: Callback failure propagated")
            else:
                raise AssertionError("Callback failure accepted")

            subprocess_mock.assert_not_called()

        with sqlite3.connect(checkpoint_path) as cp:
            checkpoint = cp.execute("""
                SELECT status,attempt_count,remaining_missing
                FROM recovery_checkpoint
                WHERE id=?
            """, (checkpoint_id,)).fetchone()

            attempt = cp.execute("""
                SELECT id,status,recovery_batch_id
                FROM recovery_attempt
                WHERE checkpoint_id=?
            """, (checkpoint_id,)).fetchone()

            snapshot_count = cp.execute("""
                SELECT COUNT(*)
                FROM recovery_attempt_missing_snapshot
                WHERE attempt_id=?
            """, (attempt[0],)).fetchone()

        assert checkpoint == ("RUNNING", 1, 6), checkpoint
        assert attempt[1:] == ("STARTED", None), attempt
        assert snapshot_count[0] == 6

        print("PASS: RUNNING checkpoint preserved")
        print("PASS: STARTED attempt preserved")
        print("PASS: Six snapshot records preserved")
        print("PASS: No unverified finalisation")
        print("PASS: No subprocess invoked")

        with patch.object(
            wp, "classify", return_value="HEALTHY"
        ), patch.object(
            wp, "check_station", return_value="HEALTHY"
        ):
            try:
                rehearse(
                    weather_path,
                    checkpoint_path,
                    checkpoint_id,
                    lock_path,
                    failing_insertions,
                )
            except RuntimeError as exc:
                assert "Checkpoint not executable" in str(exc)
                print("PASS: Unsafe retry rejected")
            else:
                raise AssertionError("Unsafe retry accepted")

    print()
    print("PRODUCTION INTEGRATION REHEARSAL PASSED")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
