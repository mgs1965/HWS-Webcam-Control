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

        def simulated_insertions(weather, eligibility, snapshot):
            recovery_hour = eligibility["hour"]

            start_iso = datetime.fromtimestamp(
                recovery_hour, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            end_iso = datetime.fromtimestamp(
                recovery_hour + 3540, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            missing = snapshot["missing"]

            assert len(missing) == 6

            with sqlite3.connect(weather) as db:
                db.executemany("""
                    INSERT INTO import_batch
                    VALUES(?,?,?,?,?,?,?)
                """, [
                    (
                        101, 4, "meteobridge:database-ui:minute",
                        start_iso, end_iso, "completed", 3
                    ),
                    (
                        102, 3, "meteobridge:template.cgi:v3.3",
                        None, None, "completed", 2
                    ),
                ])

                db.executemany("""
                    INSERT INTO sensor_observation
                    VALUES(?,?,?,1)
                """, [
                    (missing[0], 23, 101),
                    (missing[1], 23, 101),
                    (missing[2], 23, 101),
                    (missing[3], 23, 102),
                    (missing[4], 23, 102),
                ])

                db.commit()

            return 101

        import sqlite_v3_recovery_stage7_test_lifecycle as lifecycle
        from sqlite_v3_recovery_stage7_worker_finalise import (
            validate_lock_lease,
        )

        original_finalise = lifecycle.finalise_with_lease
        finalisation_calls = []

        def checked_finalise(
            weather_path,
            checkpoint_path,
            checkpoint_id,
            attempt_id,
            recovery_batch_id,
            lease,
            lock_path,
        ):
            validate_lock_lease(lease, lock_path)

            finalisation_calls.append(
                (checkpoint_id, attempt_id, recovery_batch_id)
            )

            return original_finalise(
                weather_path,
                checkpoint_path,
                checkpoint_id,
                attempt_id,
                recovery_batch_id,
                lease,
                lock_path,
            )

        # Wittboy is offline. Mock health only in this
        # isolated historical recovery integration test.
        from unittest.mock import patch
        import sqlite_v3_recovery_stage7_weather_preflight as wp

        with patch.object(
            wp, "classify", return_value="HEALTHY"
        ), patch.object(
            wp, "check_station", return_value="HEALTHY"
        ):
            with patch.object(
                lifecycle,
                "finalise_with_lease",
                side_effect=checked_finalise,
            ):
                result = rehearse(
                    weather_path,
                    checkpoint_path,
                    checkpoint_id,
                    lock_path,
                    simulated_insertions,
                )

        assert len(finalisation_calls) == 1
        assert finalisation_calls[0][0] == checkpoint_id

        print("PASS: Finalisation invoked exactly once")
        print("PASS: Active Stage 7 lease verified")

        assert result["status"] == "PARTIAL"
        assert result["remaining"] == 1
        assert result["recovery_inserted"] == 3
        assert result["snapshot_count"] == 6
        assert result["real_recovery_executed"] is False

        print("PASS: Complete simulated lifecycle")
        print("PASS: Mixed-source recovery accounting")
        print("PASS: Continuous-lock finalisation")

    print()
    print("PRODUCTION INTEGRATION REHEARSAL PASSED")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
