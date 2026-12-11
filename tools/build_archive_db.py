#!/usr/bin/env python3
"""Build the read-only pre-2023 archive database from the Weather Display CSV.

The archive has the same sensor_observation schema and sensor ids as the live
database, so it can be ATTACHed alongside it. Re-running is safe: rows are
INSERT OR IGNORE and an interrupted run resumes after its last timestamp.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SOURCE_CODE = "WEATHER_DISPLAY_CSV"
STATION_ID = 0
# (sensor code, csv column, valid range). Pressure in the extract is sea level
# (it joins the live thb0seapress series without a step); wind speed is the
# average (wind0avgwind) and the gust is the instantaneous series (wind0wind).
SENSOR_MAP = [
    ("th0temp", "temperature_c", (-40, 55)),
    ("th0hum", "humidity_pct", (0, 100)),
    ("thb0seapress", "pressure_hpa", (850, 1100)),
    ("wind0avgwind", "wind_speed_mph", (0, 200)),
    ("wind0wind", "wind_gust_mph", (0, 250)),
    ("wind0dir", "wind_direction_deg", (0, 360)),
    ("sol0rad", "solar_radiation_wm2", (0, 2000)),
    ("uv0index", "uv_index", (0, 30)),
    ("thb0temp", "indoor_temperature_c", (-10, 50)),
    ("rain0total", "daily_rain_counter_mm", (0, 1000)),
]
RAIN_RATE = ("rain0rate", "rain_last_minute_mm")  # mm per interval -> mm/h

SCHEMA = """
CREATE TABLE IF NOT EXISTS weather_station(id INTEGER PRIMARY KEY, code TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS sensor(
    id INTEGER PRIMARY KEY, station_id INTEGER NOT NULL, code TEXT NOT NULL,
    measurement TEXT NOT NULL, unit TEXT, role TEXT NOT NULL DEFAULT 'primary',
    is_derived INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1,
    confidence TEXT NOT NULL DEFAULT 'confirmed', notes TEXT,
    UNIQUE(station_id, code));
CREATE TABLE IF NOT EXISTS source_system(id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, description TEXT);
CREATE TABLE IF NOT EXISTS import_batch(
    id INTEGER PRIMARY KEY, source_system_id INTEGER NOT NULL, source_path TEXT NOT NULL,
    source_sha256 TEXT, selection_start TEXT, selection_end TEXT, started_at TEXT NOT NULL,
    completed_at TEXT, rows_read INTEGER NOT NULL DEFAULT 0, rows_inserted INTEGER NOT NULL DEFAULT 0,
    rows_updated INTEGER NOT NULL DEFAULT 0, rows_rejected INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL, last_timestamp_utc INTEGER, message TEXT);
CREATE TABLE IF NOT EXISTS sensor_observation(
    timestamp_utc INTEGER NOT NULL, sensor_id INTEGER NOT NULL REFERENCES sensor(id),
    value REAL, min_value REAL, max_value REAL, min_timestamp_utc INTEGER, max_timestamp_utc INTEGER,
    source_resolution_minutes INTEGER NOT NULL DEFAULT 1, import_batch_id INTEGER,
    quality_flags INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(timestamp_utc, sensor_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_sensor_observation_sensor_time
    ON sensor_observation(sensor_id, timestamp_utc);
"""


def copy_reference(archive: sqlite3.Connection, live_path: Path) -> dict[str, int]:
    """Copy the Davis sensor rows from the live DB so sensor ids match."""
    live = sqlite3.connect(f"file:{live_path}?mode=ro", uri=True)
    try:
        for row in live.execute("SELECT id,code,name FROM weather_station WHERE id=?", (STATION_ID,)):
            archive.execute("INSERT OR IGNORE INTO weather_station(id,code,name) VALUES(?,?,?)", row)
        for row in live.execute(
            "SELECT id,station_id,code,measurement,unit,role,is_derived,is_active,confidence,notes "
            "FROM sensor WHERE station_id=?", (STATION_ID,)):
            archive.execute("INSERT OR IGNORE INTO sensor VALUES(?,?,?,?,?,?,?,?,?,?)", row)
        sensors = {code: sid for sid, code in archive.execute(
            "SELECT id,code FROM sensor WHERE station_id=?", (STATION_ID,))}
    finally:
        live.close()
    needed = [c for c, _, _ in SENSOR_MAP] + [RAIN_RATE[0]]
    missing = [c for c in needed if c not in sensors]
    if missing:
        raise SystemExit(f"live DB has no Davis sensor(s): {', '.join(missing)}")
    archive.execute(
        "INSERT OR IGNORE INTO source_system(code,description) VALUES(?,?)",
        (SOURCE_CODE, "Weather Display 2011-2022 normalised CSV (archive)"))
    return sensors


def number(text: str):
    try:
        return float(text) if text != "" else None
    except ValueError:
        return None


def convert(row: list[str], idx: dict[str, int], sensors: dict[str, int]):
    """Yield (sensor_id, value) pairs for one CSV row."""
    for code, column, (low, high) in SENSOR_MAP:
        value = number(row[idx[column]])
        if value is not None and low <= value <= high:
            yield sensors[code], value
    rain = number(row[idx[RAIN_RATE[1]]])
    if rain is not None and 0 <= rain <= 100:
        minutes = int(number(row[idx["source_resolution_minutes"]]) or 1)
        yield sensors[RAIN_RATE[0]], round(rain * 60.0 / max(minutes, 1), 3)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def build(csv_path: Path, live_db: Path, archive_db: Path, *, commit_rows: int = 200_000,
          cutoff: str = "2023-01-01", compute_sha: bool = False, limit: int | None = None) -> dict:
    cutoff_epoch = int(datetime.fromisoformat(cutoff).replace(tzinfo=timezone.utc).timestamp())
    archive = sqlite3.connect(archive_db)
    archive.execute("PRAGMA journal_mode=WAL")
    archive.executescript(SCHEMA)
    sensors = copy_reference(archive, live_db)
    source_id = archive.execute("SELECT id FROM source_system WHERE code=?", (SOURCE_CODE,)).fetchone()[0]
    previous = archive.execute(
        "SELECT id,last_timestamp_utc FROM import_batch WHERE source_path=? AND status='RUNNING' "
        "ORDER BY id DESC LIMIT 1", (str(csv_path),)).fetchone()
    if previous:
        batch, last = previous
    else:
        batch = archive.execute(
            "INSERT INTO import_batch(source_system_id,source_path,source_sha256,selection_end,started_at,status) "
            "VALUES(?,?,?,?,?,'RUNNING')",
            (source_id, str(csv_path), sha256(csv_path) if compute_sha else None, cutoff,
             datetime.now(timezone.utc).isoformat())).lastrowid
        last = None
    archive.commit()

    read = inserted = rejected = 0
    pending: list[tuple] = []

    def flush(final_epoch):
        nonlocal inserted
        if pending:
            before = archive.total_changes
            archive.executemany(
                "INSERT OR IGNORE INTO sensor_observation"
                "(timestamp_utc,sensor_id,value,source_resolution_minutes,import_batch_id) VALUES(?,?,?,?,?)",
                pending)
            inserted += archive.total_changes - before
            pending.clear()
        archive.execute(
            "UPDATE import_batch SET rows_read=?,rows_inserted=?,rows_rejected=?,last_timestamp_utc=? WHERE id=?",
            (read, inserted, rejected, final_epoch, batch))
        archive.commit()

    epoch = last
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        idx = {name: position for position, name in enumerate(header)}
        for needed in ("observed_at_utc", "source_resolution_minutes", *[c for _, c, _ in SENSOR_MAP], RAIN_RATE[1]):
            if needed not in idx:
                raise SystemExit(f"CSV has no column {needed}")
        for row in reader:
            try:
                epoch = int(datetime.fromisoformat(row[idx["observed_at_utc"]]).timestamp())
            except (ValueError, IndexError):
                rejected += 1
                continue
            if epoch >= cutoff_epoch or (last is not None and epoch <= last):
                continue
            read += 1
            minutes = int(number(row[idx["source_resolution_minutes"]]) or 1)
            for sensor_id, value in convert(row, idx, sensors):
                pending.append((epoch, sensor_id, value, minutes, batch))
            if read % commit_rows == 0:
                flush(epoch)
                print(f"{read:,} rows read, {inserted:,} observations, at "
                      f"{datetime.fromtimestamp(epoch, timezone.utc):%Y-%m-%d}", flush=True)
            if limit and read >= limit:
                break
    flush(epoch)
    if not (limit and read >= limit):
        archive.execute(
            "UPDATE import_batch SET status='COMPLETE',completed_at=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), batch))
        archive.commit()
        # Leave a single self-contained file that read-only connections can open.
        archive.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        archive.execute("PRAGMA journal_mode=DELETE")
    archive.close()
    return {"batch": batch, "rows_read": read, "observations": inserted, "rejected": rejected}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--live-db", type=Path, required=True, help="live DB to copy sensor ids from (read-only)")
    parser.add_argument("--archive-db", type=Path, required=True)
    parser.add_argument("--cutoff", default="2023-01-01", help="import rows before this UTC date")
    parser.add_argument("--sha256", action="store_true", help="record the CSV checksum (reads the whole file)")
    parser.add_argument("--limit", type=int, help="stop after this many rows (testing)")
    args = parser.parse_args(argv)
    result = build(args.csv, args.live_db, args.archive_db, cutoff=args.cutoff,
                   compute_sha=args.sha256, limit=args.limit)
    print("COMPLETE", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
