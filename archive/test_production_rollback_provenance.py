#!/usr/bin/env python3
"""Isolated production rollback provenance tests."""

import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_production_rollback_check import check


HOUR = 1796547600
SENSOR = 23
BATCH = 101


def create_fixture(base):
    weather = base / "weather.db"
    checkpoints = base / "checkpoints.db"

    start = datetime.fromtimestamp(
        HOUR, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    end = datetime.fromtimestamp(
        HOUR + 3540, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    with sqlite3.connect(weather) as db:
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

        db.execute(
            "INSERT INTO source_system VALUES(4,?)",
            ("METEOBRIDGE_LIVE_RECOVERY",)
        )

        db.execute(
            "INSERT INTO sensor VALUES(23,1,?)",
            ("thb1!0temp",)
        )

        db.execute("""
            INSERT INTO import_batch
            VALUES(101,4,?,?,?,'completed',3)
        """, (
            "meteobridge:database-ui:minute",
            start,
            end,
        ))

        # 57 observations existed before recovery.
        db.executemany("""
            INSERT INTO sensor_observation
            VALUES(?,?,NULL,1)
        """, [
            (HOUR + i * 60, SENSOR)
            for i in range(57)
        ])

        # Recovery inserted the final three observations.
        db.executemany("""
            INSERT INTO sensor_observation
            VALUES(?,?,101,1)
        """, [
            (HOUR + i * 60, SENSOR)
            for i in range(57, 60)
        ])

    with sqlite3.connect(checkpoints) as db:
        db.executescript("""
            CREATE TABLE recovery_checkpoint(
                id INTEGER PRIMARY KEY,
                station_id INTEGER,
                sensor_code TEXT,
                hour_utc INTEGER,
                status TEXT,
                remaining_missing INTEGER,
                attempt_count INTEGER
            );

            CREATE TABLE recovery_attempt(
                id INTEGER PRIMARY KEY,
                checkpoint_id INTEGER,
                attempt_number INTEGER,
                starting_batch_id INTEGER,
                recovery_batch_id INTEGER,
                verified_inserted INTEGER,
                status TEXT
            );
        """)

        db.execute("""
            INSERT INTO recovery_checkpoint
            VALUES(1,1,'thb1!0temp',?,'COMPLETE',0,1)
        """, (HOUR,))

        db.execute("""
            INSERT INTO recovery_attempt
            VALUES(1,1,1,100,101,3,'COMPLETE')
        """)

    return weather, checkpoints


def require_review(findings, label):
    assert any(
        decision == "REVIEW"
        for _, decision, _ in findings
    ), (label, findings)

    print("PASS:", label)


def main():
    print("===== ROLLBACK PROVENANCE SAFETY TEST =====")

    with tempfile.TemporaryDirectory(
        prefix="hws-rollback-provenance-"
    ) as tmp:

        weather, checkpoints = create_fixture(Path(tmp))

        # 1. Valid recovery provenance.
        assert check(weather, checkpoints) == []
        print("PASS: Valid recovery batch accepted")

        # 2. Missing recovery batch.
        with sqlite3.connect(weather) as db:
            db.execute(
                "DELETE FROM import_batch WHERE id=101"
            )

        require_review(
            check(weather, checkpoints),
            "Missing recovery batch rejected",
        )

        # Restore the test batch.
        with sqlite3.connect(weather) as db:
            start = datetime.fromtimestamp(
                HOUR, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            end = datetime.fromtimestamp(
                HOUR + 3540, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            db.execute("""
                INSERT INTO import_batch
                VALUES(101,4,?,?,?,'completed',3)
            """, (
                "meteobridge:database-ui:minute",
                start,
                end,
            ))

        # 3. Incorrect recovery source path.
        with sqlite3.connect(weather) as db:
            db.execute("""
                UPDATE import_batch
                SET source_path='invalid-source'
                WHERE id=101
            """)

        require_review(
            check(weather, checkpoints),
            "Incorrect provenance rejected",
        )

        with sqlite3.connect(weather) as db:
            db.execute("""
                UPDATE import_batch
                SET source_path='meteobridge:database-ui:minute'
                WHERE id=101
            """)

        # 4. Incorrect reported insertion count.
        with sqlite3.connect(weather) as db:
            db.execute("""
                UPDATE import_batch
                SET rows_inserted=4
                WHERE id=101
            """)

        require_review(
            check(weather, checkpoints),
            "Incorrect insertion count rejected",
        )

        with sqlite3.connect(weather) as db:
            db.execute("""
                UPDATE import_batch
                SET rows_inserted=3
                WHERE id=101
            """)

        # 5. Interrupted attempt.
        with sqlite3.connect(checkpoints) as db:
            db.execute("""
                UPDATE recovery_checkpoint
                SET status='RUNNING'
                WHERE id=1
            """)

            db.execute("""
                UPDATE recovery_attempt
                SET status='STARTED',
                    recovery_batch_id=NULL
                WHERE id=1
            """)

        findings = check(weather, checkpoints)

        assert any(
            decision == "HOLD"
            for _, decision, _ in findings
        )

        print("PASS: Interrupted attempt held")

    print()
    print("ROLLBACK PROVENANCE SAFETY TEST PASSED")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No NAS access")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
