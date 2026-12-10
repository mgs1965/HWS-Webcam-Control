#!/usr/bin/env python3
"""HWS Stage 5B read-only recovery orchestration preview."""

import argparse
import fcntl
import os
import json
import tempfile
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from sqlite_v3_recovery_register_selected import register_selected

ROOT = Path("/mnt/weathercam/HWS-Webcam-Control")
BASE = Path("/mnt/weathercam/meteobridge-analysis")

from sqlite_v3_recovery_stage5b_config import (
    WEATHER, CHECKPOINTS, validate
)

QUEUE = ROOT / "sqlite_v3_recovery_queue.py"

START = "2026-12-04T10:00:00Z"
END = "2026-12-04T16:00:00Z"

MAX_REQUESTS = 10

ORCHESTRATOR_LOCK = Path(
    "/run/hws-recovery-preview/orchestrator.lock"
)


def readonly(path):
    if not path.is_file():
        raise RuntimeError(f"Database missing: {path}")

    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True
    )


def dynamic_window(now=None):
    """Return the previous six completed UTC hours."""

    if now is None:
        now = datetime.now(timezone.utc)

    if now.tzinfo is None:
        raise ValueError("Timezone-aware UTC required")

    now = now.astimezone(timezone.utc)

    end = now.replace(
        minute=0,
        second=0,
        microsecond=0
    )

    start = end - timedelta(hours=6)

    return (
        start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        end.strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def load_queue(start=None, end=None):
    if start is None:
        start = START
    if end is None:
        end = END
    result = subprocess.run(
        [
            sys.executable,
            str(QUEUE),
            "--weather-db", str(WEATHER),
            "--checkpoints-db", str(CHECKPOINTS),
            "--start", start,
            "--end", end,
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        cwd=str(ROOT),
    )

    return json.loads(result.stdout)


def main():
    validate()

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dynamic-window",
        action="store_true"
    )

    parser.add_argument(
        "--register-test",
        action="store_true"
    )
    args = parser.parse_args()

    print("===== STAGE 5B RECOVERY ORCHESTRATOR =====")
    print("Mode: READ ONLY")
    print("Recovery execution: DISABLED")
    print()

    if args.dynamic_window:
        window_start, window_end = dynamic_window()
    else:
        window_start, window_end = START, END

    print("Window:", window_start, "to", window_end)

    queue = load_queue(window_start, window_end)

    selected = queue["selected"]

    if len(selected) > MAX_REQUESTS:
        raise RuntimeError("Request budget exceeded")

    registered = []
    new = []
    rejected = []

    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as weather:

        for item in selected:

            row = cp.execute(
                """
                SELECT id,status,remaining_missing,
                       attempt_count,terminal_failure,
                       next_retry_at
                FROM recovery_checkpoint
                WHERE station_id=?
                  AND sensor_code=?
                  AND hour_utc=?
                """,
                (
                    item["station"],
                    item["sensor"],
                    item["hour"],
                )
            ).fetchone()

            if row is None:
                new.append(item)
                continue

            checkpoint_id, status, remaining, attempts, terminal, retry_at = row

            if (
                status not in ("PENDING", "PARTIAL", "FAILED")
                or terminal
                or attempts >= 5
                or remaining != item["actual_remaining"]
            ):
                rejected.append((checkpoint_id, item))
                continue

            if retry_at:
                try:
                    due = datetime.fromisoformat(retry_at)
                except ValueError:
                    rejected.append((checkpoint_id, item))
                    continue

                if due.tzinfo is None:
                    rejected.append((checkpoint_id, item))
                    continue

                if datetime.now(timezone.utc) < due:
                    rejected.append((checkpoint_id, item))
                    continue

            registered.append((checkpoint_id, item))

    if args.register_test:
        with tempfile.TemporaryDirectory(
            prefix="hws-stage5b-registration-"
        ) as tmp:
            test_db = Path(tmp) / "checkpoints.db"

            with readonly(CHECKPOINTS) as source:
                with sqlite3.connect(test_db) as target:
                    source.backup(target)

            with sqlite3.connect(test_db) as cp:
                cp.execute("PRAGMA foreign_keys=ON")
                cp.execute("BEGIN IMMEDIATE")

                try:
                    with readonly(WEATHER) as weather:
                        inserted = []

                        for item in new:
                            checkpoint_id = register_selected(
                                cp, weather, item
                            )
                            inserted.append(checkpoint_id)

                    cp.commit()

                except BaseException:
                    cp.rollback()
                    raise

            print(
                "PASS: Test registrations committed:",
                len(inserted)
            )
            print(
                "PASS: Temporary registration database "
                "discarded"
            )

    print("Selected requests:", len(selected))
    print("Registered eligible:", len(registered))
    print("New registrations required:", len(new))
    print("Rejected:", len(rejected))

    print()
    print("===== REGISTERED REQUESTS =====")

    for checkpoint_id, item in registered:
        print(
            f"checkpoint={checkpoint_id} "
            f"station={item['station']} "
            f"sensor={item['sensor']} "
            f"hour={item['hour']} "
            f"missing={item['actual_remaining']}"
        )

    print()
    print("===== NEW REGISTRATIONS =====")

    for item in new:
        print(
            f"station={item['station']} "
            f"sensor={item['sensor']} "
            f"hour={item['hour']}"
        )

    if rejected:
        print()
        print("===== REJECTED =====")

        for checkpoint_id, item in rejected:
            print(
                checkpoint_id,
                item["sensor"],
                item["hour"]
            )

    print()
    print("No recovery executed")
    print("No checkpoint changes")
    print("No weather database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    lock_fd = os.open(
        ORCHESTRATOR_LOCK,
        os.O_CREAT | os.O_RDWR,
        0o600,
    )

    try:
        fcntl.flock(
            lock_fd,
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )
    except BlockingIOError:
        os.close(lock_fd)
        raise SystemExit(
            "Orchestrator already running"
        )

    try:
        main()
    finally:
        os.close(lock_fd)
