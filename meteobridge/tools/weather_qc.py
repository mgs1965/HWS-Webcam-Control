#!/usr/bin/env python3

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

UTC = dt.timezone.utc
DEFAULT_DB = Path("/mnt/weathercam/data/harpenden_weather.db")

PARTIAL_OBSERVATION = 128

WARN_COMPLETENESS = 95.0
BAD_COMPLETENESS = 80.0
WARN_LATEST_AGE_SECONDS = 600
BAD_LATEST_AGE_SECONDS = 1800


def parse_args():
    p = argparse.ArgumentParser(
        description="Read-only Harpenden Weather SQLite quality check"
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument(
        "--date",
        help="Completed UTC day to validate; default yesterday",
    )
    p.add_argument(
        "--status-file",
        type=Path,
        help="Atomically write the latest QC result as JSON",
    )
    return p.parse_args()


def target_day(text):
    if text:
        return dt.date.fromisoformat(text)
    return dt.datetime.now(UTC).date() - dt.timedelta(days=1)


def connect(path):
    if not path.is_file():
        raise RuntimeError(f"Database not found: {path}")

    uri = "file:" + path.resolve().as_posix() + "?mode=ro"

    db = sqlite3.connect(
        uri,
        uri=True,
        timeout=60,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=60000")
    return db


def result(name, status, detail):
    return {
        "name": name,
        "status": status,
        "detail": detail,
    }


def check_sqlite(db):
    value = db.execute(
        "PRAGMA quick_check"
    ).fetchone()[0]

    return result(
        "SQLite quick_check",
        "OK" if value == "ok" else "BAD",
        str(value),
    )


def check_sentinels(db):
    row = db.execute(
        """
        SELECT
            SUM(CASE WHEN value<=-999 THEN 1 ELSE 0 END) AS bad_value,
            SUM(CASE WHEN min_value<=-999 THEN 1 ELSE 0 END) AS bad_min,
            SUM(CASE WHEN max_value<=-999 THEN 1 ELSE 0 END) AS bad_max
        FROM sensor_observation
        """
    ).fetchone()

    bad_value = int(row["bad_value"] or 0)
    bad_min = int(row["bad_min"] or 0)
    bad_max = int(row["bad_max"] or 0)

    total = bad_value + bad_min + bad_max

    return result(
        "Source sentinel scan",
        "OK" if total == 0 else "BAD",
        (
            f"value={bad_value} "
            f"min_value={bad_min} "
            f"max_value={bad_max}"
        ),
    )


def check_plausibility(db):
    row = db.execute(
        """
        SELECT COUNT(*) AS bad_rows
        FROM sensor_observation so
        JOIN sensor s ON s.id=so.sensor_id
        WHERE so.value IS NOT NULL
          AND (
               (
                   s.measurement IN (
                       'air_temperature',
                       'indoor_temperature',
                       'ground_temperature',
                       'soil_temperature',
                       'greenhouse_temperature'
                   )
                   AND (
                       so.value < -40
                       OR so.value > 60
                   )
               )
            OR (
                   s.measurement='relative_humidity'
                   AND (
                       so.value < 0
                       OR so.value > 100
                   )
               )
            OR (
                   s.measurement IN (
                       'station_pressure',
                       'sea_level_pressure'
                   )
                   AND (
                       so.value < 850
                       OR so.value > 1100
                   )
               )
          )
        """
    ).fetchone()

    count = int(row["bad_rows"] or 0)

    return result(
        "Core plausibility",
        "OK" if count == 0 else "WARN",
        f"out-of-range rows={count}",
    )


def check_latest_davis(db):
    row = db.execute(
        """
        SELECT MAX(so.timestamp_utc) AS latest
        FROM sensor_observation so
        JOIN sensor s ON s.id=so.sensor_id
        WHERE s.station_id=0
          AND s.code='th0temp'
          AND so.value IS NOT NULL
        """
    ).fetchone()

    latest = row["latest"]

    if latest is None:
        return result(
            "Latest Davis observation",
            "BAD",
            "no th0temp observations",
        )

    now = int(dt.datetime.now(UTC).timestamp())
    age = max(0, now - int(latest))

    if age > BAD_LATEST_AGE_SECONDS:
        status = "BAD"
    elif age > WARN_LATEST_AGE_SECONDS:
        status = "WARN"
    else:
        status = "OK"

    timestamp = dt.datetime.fromtimestamp(
        latest,
        UTC,
    ).isoformat().replace("+00:00", "Z")

    return result(
        "Latest Davis observation",
        status,
        f"{timestamp} age={age}s",
    )


def check_daily_summary(db, day):
    row = db.execute(
        """
        SELECT
            day,
            rain_mm,
            observation_count,
            expected_observation_count,
            completeness_pct,
            quality_flags
        FROM daily_summary
        WHERE day=?
        """,
        (day.isoformat(),),
    ).fetchone()

    if not row:
        return result(
            "Completed daily summary",
            "BAD",
            f"{day.isoformat()} missing",
        )

    completeness = float(row["completeness_pct"] or 0)
    flags = int(row["quality_flags"] or 0)

    if completeness < BAD_COMPLETENESS:
        status = "WARN"
    elif completeness < WARN_COMPLETENESS:
        status = "WARN"
    else:
        status = "OK"

    partial = bool(flags & PARTIAL_OBSERVATION)

    if (
        completeness < WARN_COMPLETENESS
        and not partial
    ):
        status = "BAD"

    if (
        completeness >= WARN_COMPLETENESS
        and partial
    ):
        status = "WARN"

    return result(
        "Completed daily summary",
        status,
        (
            f"{day.isoformat()} "
            f"observations={row['observation_count']}/"
            f"{row['expected_observation_count']} "
            f"completeness={completeness:.3f}% "
            f"partial={partial} "
            f"flags={flags}"
        ),
    )


def check_rain_reconciliation(db, day):
    row = db.execute(
        """
        SELECT
            ds.rain_mm AS summary_rain,
            wd.rain_today_mm AS authoritative_rain,
            wd.updated_at_utc
        FROM daily_summary ds
        LEFT JOIN weather_daily wd
          ON wd.day_utc=ds.day
        WHERE ds.day=?
        """,
        (day.isoformat(),),
    ).fetchone()

    if not row:
        return result(
            "Daily rainfall reconciliation",
            "BAD",
            f"{day.isoformat()} summary missing",
        )

    summary = row["summary_rain"]
    authoritative = row["authoritative_rain"]

    if summary is None and authoritative is None:
        return result(
            "Daily rainfall reconciliation",
            "WARN",
            f"{day.isoformat()} unresolved in both sources",
        )

    if summary is None or authoritative is None:
        return result(
            "Daily rainfall reconciliation",
            "BAD",
            (
                f"{day.isoformat()} "
                f"summary={summary} "
                f"weather_daily={authoritative}"
            ),
        )

    difference = abs(
        float(summary) - float(authoritative)
    )

    status = "OK" if difference <= 0.001 else "BAD"

    return result(
        "Daily rainfall reconciliation",
        status,
        (
            f"{day.isoformat()} "
            f"summary={summary} "
            f"weather_daily={authoritative} "
            f"updated={row['updated_at_utc']}"
        ),
    )


def write_status_file(path, day, results):
    if path is None:
        return

    bad = sum(
        r["status"] == "BAD"
        for r in results
    )
    warn = sum(
        r["status"] == "WARN"
        for r in results
    )
    ok = len(results) - bad - warn

    status = (
        "BAD"
        if bad
        else "WARN"
        if warn
        else "OK"
    )

    payload = {
        "source": "sqlite-v3-qc",
        "updated": (
            dt.datetime.now(UTC)
            .isoformat()
            .replace("+00:00", "Z")
        ),
        "completed_day": day.isoformat(),
        "status": status,
        "ok": ok,
        "warn": warn,
        "bad": bad,
        "checks": results,
    }

    path = path.resolve()
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    fd, temp_name = tempfile.mkstemp(
        prefix="." + path.name + ".",
        suffix=".tmp",
        dir=path.parent,
    )

    try:
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
        ) as handle:
            json.dump(
                payload,
                handle,
                separators=(",", ":"),
                allow_nan=False,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temp_name, path)

    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def print_results(results):
    width = max(len(r["name"]) for r in results)

    for r in results:
        print(
            f"{r['status']:4} "
            f"{r['name']:<{width}}  "
            f"{r['detail']}"
        )


def main():
    args = parse_args()
    day = target_day(args.date)

    try:
        db = connect(args.db)

        try:
            results = [
                check_sqlite(db),
                check_sentinels(db),
                check_plausibility(db),
                check_latest_davis(db),
                check_daily_summary(db, day),
                check_rain_reconciliation(db, day),
            ]
        finally:
            db.close()

        print("Harpenden Weather SQLite QC")
        print("Database:", args.db)
        print("Completed day:", day.isoformat())
        print()

        print_results(results)

        bad = sum(
            r["status"] == "BAD"
            for r in results
        )

        warn = sum(
            r["status"] == "WARN"
            for r in results
        )

        write_status_file(
            args.status_file,
            day,
            results,
        )

        print()
        print(
            f"Summary: "
            f"OK={len(results)-bad-warn} "
            f"WARN={warn} BAD={bad}"
        )

        # BAD means actionable failure.
        # WARN remains exit 0 so known incomplete historical days
        # do not create false service failures.
        return 1 if bad else 0

    except Exception as exc:
        print(
            f"ERROR: {exc}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
