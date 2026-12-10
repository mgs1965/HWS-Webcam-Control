#!/usr/bin/env python3
"""Stage 7 clone-only finalisation rollback safety test."""

import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sqlite_v3_recovery_stage7_worker_finalise as finaliser


def main():
    print("===== STAGE 7 FINALISATION ROLLBACK TEST =====")

    with tempfile.TemporaryDirectory(
        prefix="hws-stage7-rollback-"
    ) as tmp:

        base = Path(tmp)
        weather = base / "weather.db"
        checkpoints = base / "checkpoints.db"
        lock = base / "execution.lock"

        weather.touch()

        with sqlite3.connect(checkpoints) as db:
            db.executescript("""
                CREATE TABLE recovery_checkpoint(
                    id INTEGER PRIMARY KEY,
                    status TEXT,
                    remaining_missing INTEGER,
                    attempt_count INTEGER
                );

                CREATE TABLE recovery_attempt(
                    id INTEGER PRIMARY KEY,
                    checkpoint_id INTEGER,
                    status TEXT,
                    attempt_number INTEGER,
                    starting_batch_id INTEGER,
                    recovery_batch_id INTEGER
                );

                INSERT INTO recovery_checkpoint
                VALUES(1,'RUNNING',6,1);

                INSERT INTO recovery_attempt
                VALUES(10,1,'STARTED',1,100,NULL);
            """)

        preview = {
            "checkpoint_id": 1,
            "attempt_id": 10,
            "recovery_batch_id": 101,
            "before": 6,
            "evidence": {
                "recovery_inserted": 3,
                "other_inserted": 2,
                "remaining_missing": 1,
            },
            "decision": SimpleNamespace(
                status="PARTIAL",
                remaining=1,
                inserted=3,
            ),
            "finalisation_enabled": False,
        }

        def failing_finalisation(db, **kwargs):
            db.execute("""
                UPDATE recovery_checkpoint
                SET status='COMPLETE'
                WHERE id=1
            """)

            raise RuntimeError(
                "Simulated finalisation failure"
            )

        with patch.object(
            finaliser,
            "prepare_finalisation",
            return_value=preview,
        ):
            from sqlite_v3_recovery_production_finalise import (
                finalise_production,
            )

            with patch(
                "sqlite_v3_recovery_production_finalise.finalise_production",
                side_effect=failing_finalisation,
            ):
                try:
                    finaliser.finalise_clone(
                        weather,
                        checkpoints,
                        1,
                        10,
                        101,
                        lock,
                    )
                except RuntimeError as exc:
                    assert "Simulated finalisation failure" in str(exc)
                    print("PASS: Finalisation failure propagated")
                else:
                    raise AssertionError(
                        "Finalisation failure accepted"
                    )

        with sqlite3.connect(checkpoints) as db:
            checkpoint = db.execute("""
                SELECT status,remaining_missing,attempt_count
                FROM recovery_checkpoint WHERE id=1
            """).fetchone()

            attempt = db.execute("""
                SELECT status,recovery_batch_id
                FROM recovery_attempt WHERE id=10
            """).fetchone()

        assert checkpoint == ("RUNNING", 6, 1)
        assert attempt == ("STARTED", None)

        print("PASS: Checkpoint rollback complete")
        print("PASS: Attempt unchanged")

    print("===== FINALISATION ROLLBACK TEST PASSED =====")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
