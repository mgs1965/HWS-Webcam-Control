#!/usr/bin/env python3
"""HWS SQLite v3 recovery checkpoint manager, Stage 3A."""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = (
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-checkpoints-test.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_checkpoint (
    id INTEGER PRIMARY KEY,

    station_id INTEGER NOT NULL,
    sensor_code TEXT NOT NULL,
    hour_utc INTEGER NOT NULL,

    expected_missing INTEGER NOT NULL
        CHECK(expected_missing >= 0),

    remaining_missing INTEGER NOT NULL
        CHECK(remaining_missing >= 0),

    attempt_count INTEGER NOT NULL DEFAULT 0,
    inserted_total INTEGER NOT NULL DEFAULT 0,

    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK(status IN (
            'PENDING',
            'RUNNING',
            'PARTIAL',
            'COMPLETE',
            'FAILED'
        )),

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_attempt_at TEXT,
    last_error TEXT,

    UNIQUE(station_id, sensor_code, hour_utc)
);
"""


def utc_now():
    return datetime.now(
        timezone.utc
    ).isoformat()


def connect(path):
    db = sqlite3.connect(path)
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialise(db):
    db.executescript(SCHEMA)
    db.commit()


def register(db, station, sensor, hour, missing):
    if station not in (0, 1, 2):
        raise ValueError("Invalid station")

    if not sensor:
        raise ValueError("Sensor required")

    if hour < 0 or hour % 3600:
        raise ValueError("Hour must be UTC hour-aligned")

    if missing <= 0 or missing > 60:
        raise ValueError("Missing count must be 1 through 60")

    now = utc_now()

    db.execute(
        """
        INSERT OR IGNORE INTO recovery_checkpoint(
            station_id,
            sensor_code,
            hour_utc,
            expected_missing,
            remaining_missing,
            created_at,
            updated_at
        )
        VALUES(?,?,?,?,?,?,?)
        """,
        (
            station,
            sensor,
            hour,
            missing,
            missing,
            now,
            now
        )
    )

    db.commit()


def start_attempt(db, checkpoint_id):
    now = utc_now()

    cursor = db.execute(
        """
        UPDATE recovery_checkpoint
        SET status='RUNNING',
            attempt_count=attempt_count+1,
            last_attempt_at=?,
            updated_at=?,
            last_error=NULL
        WHERE id=?
          AND status IN (
              'PENDING',
              'PARTIAL',
              'FAILED'
          )
        """,
        (now, now, checkpoint_id)
    )

    db.commit()

    if cursor.rowcount != 1:
        raise ValueError(
            "Checkpoint unavailable for new attempt"
        )


def finish_attempt(
    db,
    checkpoint_id,
    remaining,
    inserted=0,
    error=None
):
    if remaining < 0 or inserted < 0:
        raise ValueError("Negative counts prohibited")

    row = db.execute(
        """
        SELECT status,expected_missing
        FROM recovery_checkpoint
        WHERE id=?
        """,
        (checkpoint_id,)
    ).fetchone()

    if row is None:
        raise ValueError("Checkpoint not found")

    status, expected = row

    if status != "RUNNING":
        raise ValueError("Checkpoint is not RUNNING")

    if remaining > expected:
        raise ValueError("Remaining exceeds expected")

    if error:
        new_status = "FAILED"
    elif remaining == 0:
        new_status = "COMPLETE"
    else:
        new_status = "PARTIAL"

    db.execute(
        """
        UPDATE recovery_checkpoint
        SET status=?,
            remaining_missing=?,
            inserted_total=inserted_total+?,
            updated_at=?,
            last_error=?
        WHERE id=?
        """,
        (
            new_status,
            remaining,
            inserted,
            utc_now(),
            error,
            checkpoint_id
        )
    )

    db.commit()


def list_checkpoints(db):
    rows = db.execute(
        """
        SELECT
            id,
            station_id,
            sensor_code,
            hour_utc,
            expected_missing,
            remaining_missing,
            attempt_count,
            inserted_total,
            status
        FROM recovery_checkpoint
        ORDER BY hour_utc,station_id,sensor_code
        """
    ).fetchall()

    for row in rows:
        print(*row, sep=" | ")


def main():
    p = argparse.ArgumentParser()

    p.add_argument("--db", default=DEFAULT_DB)

    sub = p.add_subparsers(
        dest="command",
        required=True
    )

    sub.add_parser("init")
    sub.add_parser("list")

    reg = sub.add_parser("register")
    reg.add_argument("--station", type=int, required=True)
    reg.add_argument("--sensor", required=True)
    reg.add_argument("--hour", type=int, required=True)
    reg.add_argument("--missing", type=int, required=True)

    args = p.parse_args()

    path = Path(args.db).resolve()

    # Stage 3A must never target production.
    production = Path(
        "/mnt/weathercam/data/harpenden_weather.db"
    ).resolve()

    if path == production:
        raise SystemExit(
            "REFUSED: Production database prohibited"
        )

    if path.name != "outage-recovery-checkpoints-test.db":
        raise SystemExit(
            "REFUSED: Stage 3A test database only"
        )

    if not path.parent.is_dir():
        raise SystemExit("Checkpoint directory missing")

    with connect(path) as db:
        initialise(db)

        if args.command == "register":
            register(
                db,
                args.station,
                args.sensor,
                args.hour,
                args.missing
            )

        if args.command == "list":
            list_checkpoints(db)

    print("Stage 3A:", args.command, "completed")


if __name__ == "__main__":
    main()
