#!/usr/bin/env python3
"""Stage 7 cross-process checkpoint locking test.

Temporary SQLite database only.
No recovery execution or network requests.
"""

import multiprocessing as mp
import sqlite3
import tempfile
from pathlib import Path

from sqlite_v3_recovery_stage7_lock import execution_lock


def register(db_path, name):
    with sqlite3.connect(db_path) as db:
        db.execute(
            "INSERT INTO registration(name) VALUES(?)",
            (name,),
        )
        db.commit()


def holder(lock_path, db_path, ready, release, results):
    try:
        with execution_lock(lock_path):
            results.put(("holder", "LOCKED"))
            ready.set()

            if not release.wait(timeout=15):
                raise RuntimeError("Holder release timeout")

            register(db_path, "holder")
            results.put(("holder", "REGISTERED"))

    except BaseException as exc:
        results.put(("holder", "ERROR", str(exc)))
        ready.set()


def competitor(lock_path, db_path, results):
    try:
        with execution_lock(lock_path):
            register(db_path, "competitor")
            results.put(("competitor", "REGISTERED"))

    except RuntimeError as exc:
        if "already active" in str(exc):
            results.put(("competitor", "BLOCKED"))
        else:
            results.put(("competitor", "ERROR", str(exc)))

    except BaseException as exc:
        results.put(("competitor", "ERROR", str(exc)))


def main():
    print("===== STAGE 7 CROSS-PROCESS LOCK TEST =====")

    with tempfile.TemporaryDirectory(
        prefix="hws-stage7-process-"
    ) as tmp:

        base = Path(tmp)
        lock_path = base / "execution.lock"
        db_path = base / "checkpoints.db"

        with sqlite3.connect(db_path) as db:
            db.execute("""
                CREATE TABLE registration(
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL
                )
            """)
            db.commit()

        ctx = mp.get_context("spawn")
        ready = ctx.Event()
        release = ctx.Event()
        results = ctx.Queue()

        first = ctx.Process(
            target=holder,
            args=(lock_path, db_path, ready, release, results),
        )

        second = ctx.Process(
            target=competitor,
            args=(lock_path, db_path, results),
        )

        try:
            first.start()

            if not ready.wait(timeout=10):
                raise RuntimeError("Holder did not start")

            second.start()
            second.join(timeout=10)

            if second.is_alive():
                raise RuntimeError("Competitor did not finish")

            with sqlite3.connect(db_path) as db:
                count = db.execute(
                    "SELECT COUNT(*) FROM registration"
                ).fetchone()[0]

            assert count == 0, "Registration occurred before release"

            print("PASS: Competing process blocked")
            print("PASS: No premature registration")

            release.set()
            first.join(timeout=10)

            if first.is_alive():
                raise RuntimeError("Holder did not finish")

            messages = []
            while not results.empty():
                messages.append(results.get())

            assert ("holder", "LOCKED") in messages
            assert ("holder", "REGISTERED") in messages
            assert ("competitor", "BLOCKED") in messages
            assert not any(
                message[1] == "ERROR"
                for message in messages
            ), messages

            with sqlite3.connect(db_path) as db:
                rows = db.execute(
                    "SELECT name FROM registration"
                ).fetchall()

            assert rows == [("holder",)], rows

            print("PASS: Holder registered successfully")
            print("PASS: Competing registration prevented")

            # Confirm a new process can register after release.
            third = ctx.Process(
                target=competitor,
                args=(lock_path, db_path, results),
            )

            third.start()
            third.join(timeout=10)

            if third.is_alive() or third.exitcode != 0:
                raise RuntimeError("Subsequent process failed")

            with sqlite3.connect(db_path) as db:
                rows = db.execute(
                    "SELECT name FROM registration ORDER BY id"
                ).fetchall()

            assert rows == [
                ("holder",),
                ("competitor",),
            ], rows

            print("PASS: Subsequent process acquired lock")

        finally:
            release.set()

            for process in (first, second):
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

    print("===== CROSS-PROCESS LOCK TEST PASSED =====")
    print("Temporary database discarded")
    print("Production databases unchanged")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
