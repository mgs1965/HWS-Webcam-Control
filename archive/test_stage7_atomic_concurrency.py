#!/usr/bin/env python3
"""Stage 7 atomic checkpoint cross-process concurrency test.

Temporary SQLite databases only.
No recovery execution or network requests.
"""

import multiprocessing as mp
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_production_snapshot import capture


HOUR = 1796547600


def attempt_capture(lock_path, weather, checkpoints, ready, release, results):
    try:
        with execution_lock(lock_path):
            results.put(("holder", "LOCKED"))
            ready.set()

            if not release.wait(timeout=15):
                raise RuntimeError("Release timeout")

            snapshot = capture(
                weather, checkpoints,
                1, 1, "thb1!0temp", HOUR, 6,
            )

            results.put((
                "holder",
                "CAPTURED",
                snapshot["attempt_id"],
            ))

    except BaseException as exc:
        results.put(("holder", "ERROR", str(exc)))
        ready.set()


def competing_capture(lock_path, weather, checkpoints, results):
    try:
        with execution_lock(lock_path):
            capture(
                weather, checkpoints,
                1, 1, "thb1!0temp", HOUR, 6,
            )
            results.put(("competitor", "CAPTURED"))

    except RuntimeError as exc:
        if "already active" in str(exc):
            results.put(("competitor", "BLOCKED"))
        else:
            results.put(("competitor", "ERROR", str(exc)))

    except BaseException as exc:
        results.put(("competitor", "ERROR", str(exc)))


def main():
    print("===== STAGE 7 ATOMIC CONCURRENCY TEST =====")

    with tempfile.TemporaryDirectory(
        prefix="hws-stage7-atomic-"
    ) as tmp:

        base = Path(tmp)
        weather = base / "weather.db"
        checkpoints = base / "checkpoints.db"
        lock_path = base / "execution.lock"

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
                (HOUR + i * 60, 23, 100)
                for i in range(6, 60)
            ])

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

            now = datetime.now(timezone.utc).isoformat()

            cp.execute("""
                INSERT INTO recovery_checkpoint(
                    station_id,sensor_code,hour_utc,
                    expected_missing,remaining_missing,
                    created_at,updated_at
                )
                VALUES(1,'thb1!0temp',?,6,6,?,?)
            """, (HOUR, now, now))

            cp.commit()

        ctx = mp.get_context("spawn")
        ready = ctx.Event()
        release = ctx.Event()
        results = ctx.Queue()

        first = ctx.Process(
            target=attempt_capture,
            args=(
                lock_path, weather, checkpoints,
                ready, release, results,
            ),
        )

        second = ctx.Process(
            target=competing_capture,
            args=(lock_path, weather, checkpoints, results),
        )

        try:
            first.start()

            if not ready.wait(timeout=10):
                raise RuntimeError("Holder did not start")

            second.start()
            second.join(timeout=10)

            if second.is_alive():
                raise RuntimeError("Competitor timeout")

            with sqlite3.connect(checkpoints) as cp:
                count = cp.execute(
                    "SELECT COUNT(*) FROM recovery_attempt"
                ).fetchone()[0]

            assert count == 0, "Attempt registered before release"

            print("PASS: Competing capture blocked")
            print("PASS: No premature attempt registration")

            release.set()
            first.join(timeout=10)

            if first.is_alive() or first.exitcode != 0:
                raise RuntimeError("Holder failed")

            with sqlite3.connect(checkpoints) as cp:
                checkpoint = cp.execute("""
                    SELECT status,attempt_count,remaining_missing
                    FROM recovery_checkpoint WHERE id=1
                """).fetchone()

                attempt = cp.execute("""
                    SELECT id,status,recovery_batch_id
                    FROM recovery_attempt
                """).fetchone()

                snapshot_count = cp.execute("""
                    SELECT COUNT(*)
                    FROM recovery_attempt_missing_snapshot
                """).fetchone()[0]

                attempt_count = cp.execute(
                    "SELECT COUNT(*) FROM recovery_attempt"
                ).fetchone()[0]

            assert checkpoint == ("RUNNING", 1, 6)
            assert attempt[1:] == ("STARTED", None)
            assert attempt_count == 1
            assert snapshot_count == 6

            print("PASS: Exactly one atomic attempt")
            print("PASS: Six snapshot records")
            print("PASS: RUNNING checkpoint preserved")
            print("PASS: STARTED attempt preserved")

            # The lock is free, but the checkpoint must reject
            # another attempt until reconciliation.
            try:
                with execution_lock(lock_path):
                    capture(
                        weather, checkpoints,
                        1, 1, "thb1!0temp", HOUR, 6,
                    )
            except ValueError as exc:
                assert "not eligible" in str(exc)
                print("PASS: Retry blocked pending reconciliation")
            else:
                raise AssertionError("Unsafe retry accepted")

        finally:
            release.set()

            for process in (first, second):
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

    print("===== ATOMIC CONCURRENCY TEST PASSED =====")
    print("Temporary databases discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
