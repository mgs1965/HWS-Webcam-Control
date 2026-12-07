#!/usr/bin/env python3

import argparse
from pathlib import Path
import fcntl
import base64
import html
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

MPH_PER_MS = 2.2369362921

METEOBRIDGE_INVALID_RAW = -999999
INVALID_SOURCE_SENTINEL = 1024

# sensor, station, destination code, native-value conversion
SENSORS = [
    # Davis VP2 Plus
    ("th0temp",       0, "th0temp",       0.001),
    ("th0hum",        0, "th0hum",        0.001),
    ("t3temp",        0, "t3temp",        0.001),
    ("th10temp",      0, "th10temp",      0.001),
    ("th10hum",       0, "th10hum",       0.001),
    ("th11temp",      0, "th11temp",      0.001),
    ("rain0rate",     0, "rain0rate",     0.001),
    ("sol0rad",       0, "sol0rad",       0.001),
    ("uv0index",      0, "uv0index",      0.001),
    ("thb0temp",      0, "thb0temp",      0.001),
    ("thb0press",     0, "thb0press",     0.001),
    ("thb0seapress",  0, "thb0seapress",  0.001),

    # Ecowitt Wittboy
    ("th1!0temp",       1, "th1!0temp",       0.001),
    ("th1!0hum",        1, "th1!0hum",        0.001),
    ("thb1!0temp",      1, "thb1!0temp",      0.001),
    ("thb1!0hum",       1, "thb1!0hum",       0.001),
    ("thb1!0press",     1, "thb1!0press",     0.001),
    ("thb1!0seapress",  1, "thb1!0seapress",  0.001),
    ("rain1!0rate",     1, "rain1!0rate",     0.001),
    ("wind1wind",       1, "wind1wind",       0.001 * MPH_PER_MS),
    ("wind1avgwind",    1, "wind1avgwind",    0.001 * MPH_PER_MS),
    ("wind1dir",        1, "wind1dir",        0.001),
    ("sol1!0rad",       1, "sol1!0rad",       0.001),
    ("uv1!0index",      1, "uv1!0index",      0.001),

    # WeatherFlow Tempest
    ("th2!0temp",       2, "th2!0temp",       0.001),
    ("th2!0hum",        2, "th2!0hum",        0.001),
    ("thb2!0temp",      2, "thb2!0temp",      0.001),
    ("thb2!0hum",       2, "thb2!0hum",       0.001),
    ("thb2!0press",     2, "thb2!0press",     0.001),
    ("thb2!0seapress",  2, "thb2!0seapress",  0.001),
    ("rain2!0rate",     2, "rain2!0rate",     0.001),
    ("wind2!0wind",     2, "wind2!0wind",     0.001 * MPH_PER_MS),
    ("wind2!0avgwind",  2, "wind2!0avgwind",  0.001 * MPH_PER_MS),
    ("wind2!0dir",      2, "wind2!0dir",      0.001),
    ("sol2!0rad",       2, "sol2!0rad",       0.001),
    ("uv2!0index",      2, "uv2!0index",      0.001),
]

# Recovery safety limits.
# Explicit --start and --end arguments are required.
# Maximum recovery window: 6 hours.
# Maximum historical age: 30 days.
MAX_WINDOW_SECONDS = 6 * 3600
MAX_HISTORY_SECONDS = 30 * 86400
RECOVERY_LOCK = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "sqlite-v3-recovery.lock"
)

MAX_REQUESTS = 12
MIN_REQUEST_DELAY = 1.0


def parse_args():
    p = argparse.ArgumentParser(
        description="Recover missing minute observations directly from live Meteobridge PRO2."
    )
    p.add_argument(
        "--db",
        required=True,
        help="Explicit SQLite destination database"
    )
    p.add_argument(
        "--start",
        type=int,
        required=True,
        help="Inclusive Unix UTC start"
    )
    p.add_argument(
        "--end",
        type=int,
        required=True,
        help="Inclusive Unix UTC end"
    )
    p.add_argument(
        "--commit",
        action="store_true",
        help="Actually insert missing observations; default is dry-run"
    )
    p.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay between Meteobridge requests"
    )
    p.add_argument(
        "--only",
        action="append",
        help="Limit to one or more sensor codes"
    )
    return p.parse_args()


def iso(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def credentials():
    host = os.environ["HWS_METEOBRIDGE_URL"].strip()

    if not host.startswith(("http://", "https://")):
        host = "http://" + host

    user = os.environ.get(
        "HWS_METEOBRIDGE_USER",
        "meteobridge"
    )
    password = os.environ["HWS_METEOBRIDGE_PASSWORD"]

    token = base64.b64encode(
        f"{user}:{password}".encode()
    ).decode()

    return (
        host.rstrip("/") + "/cgi-bin/meteobridge",
        "Basic " + token,
    )


def fetch_hour(url, authorization, sensor, ts):
    dt = datetime.fromtimestamp(ts, timezone.utc)

    form = {
        "page": "7",
        "subpage": "2",
        "debug": "0",
        "session": "",
        "stype": "",
        "xhistsensor": sensor,
        "xhistyear": str(dt.year),
        "xhistmonth": str(dt.month),
        "xhistday": str(dt.day),
        "xhisthour": str(dt.hour),
        "setdate": "set date",
    }

    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Authorization": authorization,
            "User-Agent": "HWS-PRO2-live-recovery/1",
            "Content-Type":
                "application/x-www-form-urlencoded",
        },
        method="POST",
    )

    with urllib.request.urlopen(
        request,
        timeout=30
    ) as response:
        return response.read(
            2 * 1024 * 1024
        ).decode("utf-8", "replace")


def convert_raw(raw_text, scale):
    raw_value = int(raw_text)

    if raw_value == METEOBRIDGE_INVALID_RAW:
        return None, True

    return raw_value * scale, False


def parse_minutes(text, sensor, scale):
    text = html.unescape(text)

    safe_sensor = re.escape(sensor)

    pattern = re.compile(
        rf"edit\('{safe_sensor}','(\d\d:\d\d)',"
        rf"(\d+),'[^']*',\d+,'val',"
        rf"(-?\d+),(-?\d+),(-?\d+),(\d+)\)"
    )

    rows = []

    for m in pattern.finditer(text):
        (
            time_text,
            ts,
            raw,
            raw_min,
            raw_max,
            token,
        ) = m.groups()

        value, value_invalid = convert_raw(raw, scale)
        min_value, min_invalid = convert_raw(raw_min, scale)
        max_value, max_invalid = convert_raw(raw_max, scale)

        quality_flags = (
            INVALID_SOURCE_SENTINEL
            if value_invalid or min_invalid or max_invalid
            else 0
        )

        rows.append({
            "time": time_text,
            "ts": int(ts),
            "value": value,
            "min_value": min_value,
            "max_value": max_value,
            "quality_flags": quality_flags,
            "sentinel": bool(
                value_invalid
                or min_invalid
                or max_invalid
            ),
            "token": int(token),
        })

    # One val record should exist for each timestamp.
    unique = {}

    for row in rows:
        unique[row["ts"]] = row

    return [
        unique[key]
        for key in sorted(unique)
    ]


def destination_sensor_map(db):
    return {
        (station, code): sensor_id
        for sensor_id, station, code
        in db.execute(
            "SELECT id,station_id,code FROM sensor"
        )
    }


def compare(existing, recovered, tolerance=1e-6):
    if existing is None:
        return "insert"

    existing_value = existing[0]
    recovered_value = recovered["value"]

    if existing_value is None and recovered_value is None:
        return "duplicate"

    if existing_value is None or recovered_value is None:
        return "conflict"

    if abs(existing_value - recovered_value) <= tolerance:
        return "duplicate"

    return "conflict"


PRODUCTION_WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)


def reject_direct_production_commit(db_path, commit):
    """Fail closed for direct production recovery writes."""

    destination = Path(db_path).resolve()
    production = PRODUCTION_WEATHER.resolve()

    if not commit:
        return

    if destination == production:
        raise RuntimeError(
            "Direct production recovery commits are prohibited"
        )

    # Reject hard links to the production database.
    if destination.exists() and production.exists():
        destination_info = destination.stat()
        production_info = production.stat()

        if (
            destination_info.st_dev == production_info.st_dev
            and destination_info.st_ino == production_info.st_ino
        ):
            raise RuntimeError(
                "Direct production recovery commits are prohibited"
            )


def main():
    a = parse_args()

    reject_direct_production_commit(
        a.db,
        a.commit,
    )

    if a.start > a.end:
        raise SystemExit("start must not be after end")

    now = int(datetime.now(timezone.utc).timestamp())

    if a.start < 0 or a.end > now:
        raise SystemExit(
            "Recovery timestamps must be historical UTC timestamps"
        )

    if a.end - a.start > MAX_WINDOW_SECONDS:
        raise SystemExit(
            "Recovery window exceeds maximum of 6 hours"
        )

    if a.start < now - MAX_HISTORY_SECONDS:
        raise SystemExit(
            "Recovery start exceeds maximum historical age of 30 days"
        )

    selected = SENSORS

    if a.only:
        wanted = set(a.only)
        known = {row[2] for row in SENSORS}

        unknown = wanted - known

        if unknown:
            raise SystemExit(
                "Unknown --only sensor(s): "
                + ", ".join(sorted(unknown))
            )

        selected = [
            row for row in SENSORS
            if row[2] in wanted
        ]

    if not (
        MIN_REQUEST_DELAY <= a.delay <= 60
    ):
        raise SystemExit(
            "Request delay must be between 1 and 60 seconds"
        )

    first_hour = (a.start // 3600) * 3600
    last_hour = (a.end // 3600) * 3600

    hours = ((last_hour - first_hour) // 3600) + 1
    request_count = len(selected) * hours

    if request_count > MAX_REQUESTS:
        raise SystemExit(
            f"Recovery request budget exceeded: "
            f"{request_count} > {MAX_REQUESTS}"
        )

    print(
        f"Request budget: {request_count}/{MAX_REQUESTS}"
    )
    print(f"Request delay: {a.delay:.1f} seconds")

    # Hold an exclusive lock for the lifetime of this process.
    lock_fd = os.open(
        RECOVERY_LOCK,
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
            "Recovery worker already active"
        )

    print("PASS: Exclusive recovery lock acquired")

    url, authorization = credentials()

    db = sqlite3.connect(
        a.db,
        timeout=60
    )

    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=60000")

    source = db.execute(
        """
        SELECT id
        FROM source_system
        WHERE code='METEOBRIDGE_LIVE_RECOVERY'
        """
    ).fetchone()

    if not source:
        raise SystemExit(
            "source_system METEOBRIDGE_LIVE_RECOVERY missing"
        )

    source_system_id = source[0]
    sensor_map = destination_sensor_map(db)

    stats = {
        "retrieved": 0,
        "insertable": 0,
        "duplicate": 0,
        "conflict": 0,
        "rejected": 0,
        "sentinel": 0,
    }

    insert_rows = []
    conflicts = []

    print(
        "Mode:",
        "COMMIT" if a.commit else "DRY RUN"
    )
    print("Window:", iso(a.start), "through", iso(a.end))
    print("Sensors:", len(selected))
    print()

    for (
        source_sensor,
        station,
        code,
        scale,
    ) in selected:

        sensor_id = sensor_map.get(
            (station, code)
        )

        if sensor_id is None:
            raise SystemExit(
                f"Destination sensor missing: "
                f"station={station} code={code}"
            )

        sensor_stats = {
            "retrieved": 0,
            "insertable": 0,
            "duplicate": 0,
            "conflict": 0,
            "rejected": 0,
            "sentinel": 0,
        }

        first = None
        last = None

        hour_ts = (
            a.start // 3600
        ) * 3600

        while hour_ts <= a.end:
            text = fetch_hour(
                url,
                authorization,
                source_sensor,
                hour_ts,
            )

            rows = parse_minutes(
                text,
                source_sensor,
                scale,
            )

            for row in rows:
                ts = row["ts"]

                if ts < a.start or ts > a.end:
                    continue

                sensor_stats["retrieved"] += 1
                stats["retrieved"] += 1

                if row.get("sentinel"):
                    sensor_stats["sentinel"] += 1
                    stats["sentinel"] += 1

                    # Never insert invalid Meteobridge readings.
                    sensor_stats["rejected"] += 1
                    stats["rejected"] += 1
                    continue

                if first is None or ts < first:
                    first = ts

                if last is None or ts > last:
                    last = ts

                existing = db.execute(
                    """
                    SELECT value,min_value,max_value,
                           min_timestamp_utc,
                           max_timestamp_utc,
                           source_resolution_minutes,
                           import_batch_id,
                           quality_flags
                    FROM sensor_observation
                    WHERE timestamp_utc=?
                      AND sensor_id=?
                    """,
                    (ts, sensor_id),
                ).fetchone()

                classification = compare(
                    existing,
                    row,
                )

                if classification == "insert":
                    sensor_stats["insertable"] += 1
                    stats["insertable"] += 1

                    insert_rows.append(
                        (
                            ts,
                            sensor_id,
                            row["value"],
                            row["min_value"],
                            row["max_value"],
                            row["quality_flags"],
                        )
                    )

                elif classification == "duplicate":
                    sensor_stats["duplicate"] += 1
                    stats["duplicate"] += 1

                else:
                    sensor_stats["conflict"] += 1
                    stats["conflict"] += 1

                    conflicts.append(
                        (
                            station,
                            code,
                            ts,
                            existing[0]
                            if existing else None,
                            row["value"],
                        )
                    )

            hour_ts += 3600

            if a.delay:
                time.sleep(a.delay)

        print(
            f"station={station} "
            f"{code:18} "
            f"retrieved={sensor_stats['retrieved']:3} "
            f"insertable={sensor_stats['insertable']:3} "
            f"duplicate={sensor_stats['duplicate']:3} "
            f"conflict={sensor_stats['conflict']:3} "
            f"sentinel={sensor_stats['sentinel']:3} "
            f"range="
            f"{iso(first) if first else '-'}.."
            f"{iso(last) if last else '-'}"
        )

    print()
    print("TOTAL")
    print(" retrieved :", stats["retrieved"])
    print(" insertable:", stats["insertable"])
    print(" duplicate :", stats["duplicate"])
    print(" conflict  :", stats["conflict"])
    print(" rejected  :", stats["rejected"])
    print(" sentinel  :", stats["sentinel"])

    if conflicts:
        print()
        print("First conflicts:")

        for (
            station,
            code,
            ts,
            existing,
            recovered,
        ) in conflicts[:20]:
            print(
                f" station={station} "
                f"code={code} "
                f"utc={iso(ts)} "
                f"existing={existing} "
                f"recovered={recovered}"
            )

    if not a.commit:
        print()
        print(
            "DRY RUN ONLY - no database changes made."
        )
        db.close()
        return 0

    started_at = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S")

    cursor = db.execute(
        """
        INSERT INTO import_batch(
            source_system_id,
            source_path,
            source_sha256,
            selection_start,
            selection_end,
            started_at,
            rows_read,
            rows_inserted,
            rows_updated,
            rows_rejected,
            status,
            message
        )
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            source_system_id,
            "meteobridge:database-ui:minute",
            None,
            iso(a.start),
            iso(a.end),
            started_at,
            stats["retrieved"],
            0,
            0,
            stats["conflict"] + stats["rejected"],
            "running",
            "Direct Meteobridge PRO2 minute recovery; "
            "Davis and Tempest only",
        ),
    )

    batch_id = cursor.lastrowid

    inserted = 0
    late_duplicates = 0

    try:
        for (
            ts,
            sensor_id,
            value,
            min_value,
            max_value,
            quality_flags,
        ) in insert_rows:

            cursor = db.execute(
                """
                INSERT OR IGNORE INTO sensor_observation(
                    timestamp_utc,
                    sensor_id,
                    value,
                    min_value,
                    max_value,
                    min_timestamp_utc,
                    max_timestamp_utc,
                    source_resolution_minutes,
                    import_batch_id,
                    quality_flags
                )
                VALUES(?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    ts,
                    sensor_id,
                    value,
                    min_value,
                    max_value,
                    None,
                    None,
                    1,
                    batch_id,
                    quality_flags,
                ),
            )

            inserted += cursor.rowcount

            if cursor.rowcount == 0:
                late_duplicates += 1

        completed_at = datetime.now(
            timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S")

        db.execute(
            """
            UPDATE import_batch
            SET completed_at=?,
                rows_inserted=?,
                status='completed',
                last_timestamp_utc=?,
                message=?
            WHERE id=?
            """,
            (
                completed_at,
                inserted,
                a.end,
                "Direct Meteobridge PRO2 minute recovery; "
                f"inserted={inserted}; "
                f"duplicates={stats['duplicate']}; "
                f"late_duplicates={late_duplicates}; "
                f"conflicts={stats['conflict']}; "
                f"sentinels={stats['sentinel']}",
                batch_id,
            ),
        )

        db.commit()

    except BaseException:
        db.rollback()
        raise

    print()
    print(
        f"COMMITTED batch={batch_id} "
        f"inserted={inserted}"
    )

    db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
