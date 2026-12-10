#!/usr/bin/env python3
"""HWS SQLite v3 recovery retry manager, Stage 3B."""

import argparse
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

DB_PATH = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-checkpoints-test.db"
)

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = (2, 4, 8, 16)
STALE_MINUTES = 15


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat()


def connect():
    if not DB_PATH.is_file():
        raise SystemExit("Checkpoint test database missing")

    db = sqlite3.connect(str(DB_PATH), timeout=10)
    db.execute("PRAGMA busy_timeout=10000")
    return db


def migrate(db):
    columns = {
        row[1]
        for row in db.execute(
            "PRAGMA table_info(recovery_checkpoint)"
        )
    }

    if "next_retry_at" not in columns:
        db.execute(
            "ALTER TABLE recovery_checkpoint "
            "ADD COLUMN next_retry_at TEXT"
        )

    if "terminal_failure" not in columns:
        db.execute(
            "ALTER TABLE recovery_checkpoint "
            "ADD COLUMN terminal_failure INTEGER NOT NULL DEFAULT 0"
        )

    db.commit()


def start(db, checkpoint_id):
    now = now_utc()

    db.execute("BEGIN IMMEDIATE")

    try:
        row = db.execute(
            """
            SELECT status,attempt_count,
                   next_retry_at,terminal_failure
            FROM recovery_checkpoint
            WHERE id=?
            """,
            (checkpoint_id,)
        ).fetchone()

        if row is None:
            raise ValueError("Checkpoint not found")

        status, attempts, retry_at, terminal = row

        if status == "COMPLETE":
            raise ValueError("Completed checkpoint protected")

        if status == "SOURCE_UNAVAILABLE":
            raise ValueError("Source unavailable checkpoint protected")

        if terminal:
            raise ValueError("Terminal failure protected")

        if status == "RUNNING":
            raise ValueError("Checkpoint already running")

        if attempts >= MAX_ATTEMPTS:
            raise ValueError("Maximum attempts reached")

        if retry_at:
            due = datetime.fromisoformat(retry_at)

            if now < due:
                raise ValueError("Retry not yet due")

        cursor = db.execute(
            """
            UPDATE recovery_checkpoint
            SET status='RUNNING',
                attempt_count=attempt_count+1,
                last_attempt_at=?,
                updated_at=?,
                next_retry_at=NULL,
                last_error=NULL
            WHERE id=?
              AND status IN ('PENDING','PARTIAL','FAILED')
              AND terminal_failure=0
            """,
            (iso(now), iso(now), checkpoint_id)
        )

        if cursor.rowcount != 1:
            raise ValueError("Checkpoint transition rejected")

        db.commit()

    except BaseException:
        db.rollback()
        raise


def fail(db, checkpoint_id, error):
    now = now_utc()

    db.execute("BEGIN IMMEDIATE")

    try:
        row = db.execute(
            """
            SELECT status,attempt_count
            FROM recovery_checkpoint
            WHERE id=?
            """,
            (checkpoint_id,)
        ).fetchone()

        if row is None or row[0] != "RUNNING":
            raise ValueError("Checkpoint not running")

        attempts = row[1]
        terminal = int(attempts >= MAX_ATTEMPTS)

        if terminal:
            retry_at = None
        else:
            delay = BACKOFF_MINUTES[attempts - 1]
            retry_at = iso(
                now + timedelta(minutes=delay)
            )

        db.execute(
            """
            UPDATE recovery_checkpoint
            SET status='FAILED',
                terminal_failure=?,
                next_retry_at=?,
                last_error=?,
                updated_at=?
            WHERE id=?
            """,
            (
                terminal,
                retry_at,
                error[:500],
                iso(now),
                checkpoint_id
            )
        )

        db.commit()

    except BaseException:
        db.rollback()
        raise


def recover_stale(db):
    now = now_utc()
    cutoff = now - timedelta(minutes=STALE_MINUTES)

    rows = db.execute(
        """
        SELECT id,last_attempt_at
        FROM recovery_checkpoint
        WHERE status='RUNNING'
        """
    ).fetchall()

    recovered = 0
    held = 0

    for checkpoint_id, started in rows:
        if not started:
            continue

        started_at = datetime.fromisoformat(started)

        if started_at > cutoff:
            continue

        # Tracked attempts require batch reconciliation.
        tracked = db.execute(
            """
            SELECT id,status
            FROM recovery_attempt
            WHERE checkpoint_id=?
              AND status IN ('STARTED','COMMITTED')
            ORDER BY id DESC
            LIMIT 1
            """,
            (checkpoint_id,)
        ).fetchone()

        if tracked is not None:
            print(
                "HELD FOR RECONCILIATION:",
                checkpoint_id,
                "attempt:",
                tracked[0],
                "status:",
                tracked[1]
            )
            held += 1
            continue

        fail(
            db,
            checkpoint_id,
            "Interrupted recovery attempt"
        )
        recovered += 1

    print("Tracked attempts held:", held)

    return recovered


def show(db):
    rows = db.execute(
        """
        SELECT id,status,attempt_count,
               next_retry_at,terminal_failure,
               last_error
        FROM recovery_checkpoint
        ORDER BY id
        """
    ).fetchall()

    for row in rows:
        print(*row, sep=" | ")


def main():
    p = argparse.ArgumentParser()

    sub = p.add_subparsers(
        dest="command",
        required=True
    )

    sub.add_parser("init")
    sub.add_parser("list")
    sub.add_parser("recover-stale")

    start_cmd = sub.add_parser("start")
    start_cmd.add_argument("--id", type=int, required=True)

    fail_cmd = sub.add_parser("fail")
    fail_cmd.add_argument("--id", type=int, required=True)
    fail_cmd.add_argument("--error", required=True)

    args = p.parse_args()

    with connect() as db:
        migrate(db)

        if args.command == "start":
            start(db, args.id)

        elif args.command == "fail":
            fail(db, args.id, args.error)

        elif args.command == "recover-stale":
            print(
                "Recovered stale attempts:",
                recover_stale(db)
            )

        elif args.command == "list":
            show(db)

    print("Stage 3B:", args.command, "completed")


if __name__ == "__main__":
    main()
