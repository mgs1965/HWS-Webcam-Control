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
                    code TEXT NOT NULL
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
                "INSERT INTO sensor VALUES(23,1,'thb1!0temp')"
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

        with execution_lock(lock_path):
            # Capture the missing observations and register attempt.
            snapshot = capture(
                weather_path,
                checkpoint_path,
                checkpoint_id,
                1,
                "thb1!0temp",
                hour,
                6,
            )

            assert len(snapshot["missing"]) == 6
            assert snapshot["attempt_number"] == 1

            print("PASS: Atomic snapshot and attempt registration")

            start = datetime.fromtimestamp(
                hour, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            end = datetime.fromtimestamp(
                hour + 3540, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            # Simulate recovery and collector commits.
            with sqlite3.connect(weather_path) as db:
                db.executemany("""
                    INSERT INTO import_batch
                    VALUES(?,?,?,?,?,?,?)
                """, [
                    (
                        101, 4, "meteobridge:database-ui:minute",
                        start, end, "completed", 3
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
                    (timestamps[0], 23, 101),
                    (timestamps[1], 23, 101),
                    (timestamps[2], 23, 101),
                    (timestamps[3], 23, 102),
                    (timestamps[4], 23, 102),
                ])

                db.commit()

            print("PASS: Simulated recovery and collector commits")

            evidence = verify(
                weather_path,
                checkpoint_path,
                snapshot["attempt_id"],
                101,
            )

            assert evidence["recovery_inserted"] == 3
            assert evidence["other_inserted"] == 2
            assert evidence["remaining_missing"] == 1

            print("PASS: Independent insertion provenance")

            assessment = assess(
                weather_path=weather_path,
                checkpoint_path=checkpoint_path,
                checkpoint_id=checkpoint_id,
                attempt_id=snapshot["attempt_id"],
                recovery_batch_id=101,
                before=6,
                attempts=1,
            )

            assert assessment["decision"].status == "PARTIAL"
            assert assessment["decision"].inserted == 3
            assert assessment["decision"].remaining == 1
            assert assessment["execution_enabled"] is False
            assert assessment["evidence"] == evidence

            print("PASS: Stage 7 trusted evidence assessment")

            reconciliation, reason = reconcile_stage7(
                weather_path,
                checkpoint_path,
                checkpoint_id,
            )

            assert reconciliation == "VERIFIED", (
                reconciliation,
                reason,
            )

            print("PASS: Stage 7 mixed-source reconciliation")

            preview = prepare_finalisation(
                weather_path,
                checkpoint_path,
                checkpoint_id,
                snapshot["attempt_id"],
                101,
            )

            assert preview["finalisation_enabled"] is False
            assert preview["decision"].status == "PARTIAL"
            assert preview["decision"].inserted == 3
            assert preview["decision"].remaining == 1
            assert preview["evidence"]["other_inserted"] == 2

            print("PASS: Stage 7 worker finalisation preview")

            with sqlite3.connect(checkpoint_path) as cp:
                cp.execute("PRAGMA foreign_keys=ON")
                cp.execute("BEGIN IMMEDIATE")

                try:
                    decision = finalise_production(
                        cp,
                        checkpoint_id,
                        snapshot["attempt_id"],
                        101,
                        before=6,
                        after=evidence["remaining_missing"],
                        recovery_inserted=evidence["recovery_inserted"],
                        other_inserted=evidence["other_inserted"],
                        other_verified=True,
                    )

                    cp.commit()

                except BaseException:
                    cp.rollback()
                    raise

                row = cp.execute("""
                    SELECT status,remaining_missing,inserted_total
                    FROM recovery_checkpoint
                    WHERE id=?
                """, (checkpoint_id,)).fetchone()

                assert row == ("PARTIAL", 1, 3)
                assert decision.inserted == 3

                print("PASS: Atomic checkpoint finalisation")
                print("PASS: Recovery-only accounting")

    print()
    print("PRODUCTION INTEGRATION REHEARSAL PASSED")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
