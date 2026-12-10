#!/usr/bin/env python3
"""HWS Stage 3C persistent recovery attempt tracking."""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-checkpoints-test.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_attempt (
    id INTEGER PRIMARY KEY,

    checkpoint_id INTEGER NOT NULL
        REFERENCES recovery_checkpoint(id),

    attempt_number INTEGER NOT NULL
        CHECK(attempt_number BETWEEN 1 AND 5),

    starting_batch_id INTEGER NOT NULL
        CHECK(starting_batch_id >= 0),

    recovery_batch_id INTEGER,

    started_at TEXT NOT NULL,
    completed_at TEXT,

    verified_inserted INTEGER NOT NULL DEFAULT 0
        CHECK(verified_inserted >= 0),

    remaining_missing INTEGER
        CHECK(remaining_missing >= 0),

    status TEXT NOT NULL
        CHECK(status IN (
            'STARTED',
            'COMMITTED',
            'COMPLETE',
            'PARTIAL',
            'FAILED',
            'REVIEW'
        )),

    last_error TEXT,

    UNIQUE(checkpoint_id,attempt_number),
    UNIQUE(recovery_batch_id)
);

CREATE INDEX IF NOT EXISTS
    idx_recovery_attempt_status
ON recovery_attempt(status);
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def connect():
    if not DB.is_file():
        raise RuntimeError("Checkpoint test database missing")

    db = sqlite3.connect(str(DB), timeout=10)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


def initialise(db):
    db.executescript(SCHEMA)
    db.commit()


def start_attempt(
    db,
    checkpoint_id,
    attempt_number,
    starting_batch_id,
):
    if starting_batch_id < 0:
        raise ValueError("Invalid starting batch ID")

    row = db.execute(
        """
        SELECT status,attempt_count,terminal_failure
        FROM recovery_checkpoint
        WHERE id=?
        """,
        (checkpoint_id,)
    ).fetchone()

    if row is None:
        raise ValueError("Checkpoint missing")

    status, attempts, terminal = row

    if status != "RUNNING":
        raise ValueError("Checkpoint must be RUNNING")

    if terminal:
        raise ValueError("Terminal checkpoint protected")

    if attempts != attempt_number:
        raise ValueError("Attempt number mismatch")

    cursor = db.execute(
        """
        INSERT INTO recovery_attempt(
            checkpoint_id,
            attempt_number,
            starting_batch_id,
            started_at,
            status
        )
        VALUES(?,?,?,?,?)
        """,
        (
            checkpoint_id,
            attempt_number,
            starting_batch_id,
            utc_now(),
            "STARTED",
        )
    )

    db.commit()
    return cursor.lastrowid


def record_batch(db, attempt_id, batch_id):
    if batch_id <= 0:
        raise ValueError("Invalid recovery batch ID")

    cursor = db.execute(
        """
        UPDATE recovery_attempt
        SET recovery_batch_id=?,
            status='COMMITTED'
        WHERE id=?
          AND status='STARTED'
          AND recovery_batch_id IS NULL
          AND starting_batch_id<?
        """,
        (batch_id, attempt_id, batch_id)
    )

    db.commit()

    if cursor.rowcount != 1:
        raise ValueError("Attempt batch transition rejected")


def finish_attempt(
    db,
    attempt_id,
    status,
    inserted,
    remaining,
    error=None,
):
    if status not in (
        "COMPLETE",
        "PARTIAL",
        "FAILED",
        "REVIEW",
    ):
        raise ValueError("Invalid final status")

    if inserted < 0 or remaining < 0:
        raise ValueError("Invalid observation counts")

    cursor = db.execute(
        """
        UPDATE recovery_attempt
        SET status=?,
            verified_inserted=?,
            remaining_missing=?,
            completed_at=?,
            last_error=?
        WHERE id=?
          AND status='COMMITTED'
        """,
        (
            status,
            inserted,
            remaining,
            utc_now(),
            error,
            attempt_id,
        )
    )

    db.commit()

    if cursor.rowcount != 1:
        raise ValueError("Attempt completion rejected")


def show(db):
    rows = db.execute(
        """
        SELECT
            id,
            checkpoint_id,
            attempt_number,
            starting_batch_id,
            recovery_batch_id,
            status,
            verified_inserted,
            remaining_missing
        FROM recovery_attempt
        ORDER BY id
        """
    ).fetchall()

    for row in rows:
        print(*row, sep=" | ")


def main():
    parser = argparse.ArgumentParser()

    sub = parser.add_subparsers(
        dest="command",
        required=True
    )

    sub.add_parser("init")
    sub.add_parser("list")

    args = parser.parse_args()

    with connect() as db:
        if args.command == "init":
            initialise(db)

        elif args.command == "list":
            show(db)

    print("Stage 3C attempts:", args.command, "completed")


if __name__ == "__main__":
    main()
