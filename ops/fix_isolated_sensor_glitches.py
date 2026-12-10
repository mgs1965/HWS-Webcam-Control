#!/usr/bin/env python3
"""One-off repair: isolated sensor glitches found by the data-quality scan.

  * 16 legacy `observation` minutes (2019-2022) reading exactly 0.0 C / 0 % humidity,
  * 2022-12-08 07:32 local: a single 32.0 C reading with 0 % humidity,
  * 2026-04-08 18:04 UTC: a single 38.8 C reading in `sensor_observation`
    (the day averaged 8.9 C).

Readings are set to NULL (quality flags kept), then the affected daily, monthly
and annual rows are rebuilt. Dry run by default (rolled back); --apply commits
after writing CSV backups.

  python3 ops/fix_isolated_sensor_glitches.py --db /mnt/weathercam/data/harpenden_weather.db [--apply]
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

LEGACY_BAD = (
    "(temperature_c=0 AND humidity_percent=0)"
    " OR (timestamp_local='2022-12-08T07:32' AND temperature_c=32.0)"
)
SENSOR_SPIKE = ("2026-04-08", 1775671440)  # 2026-04-08 18:04:00 UTC, temperature sensor 1
DAILY_SQL = """INSERT OR REPLACE INTO daily_summary SELECT ?,min(temperature_c),max(temperature_c),avg(temperature_c),
avg(humidity_percent),avg(dew_point_c),min(pressure_hpa),max(pressure_hpa),avg(pressure_hpa),sum(rain_interval_mm),
max(wind_gust_mph),max(solar_radiation_wm2),max(uv_index),min(ground_temperature_c),max(ground_temperature_c),
avg(ground_temperature_c),count(*),?,round(100.0*count(*)/?,3),max(quality_flags)
FROM observation WHERE substr(timestamp_local,1,10)=?"""


def dump(db, sql, params, path):
    cur = db.execute(sql, params)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c[0] for c in cur.description])
        w.writerows(cur.fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--finaliser-dir", type=Path, default=Path("/mnt/weathercam/app/current/meteobridge/tools"))
    ap.add_argument("--backup-dir", type=Path, default=Path("/mnt/weathercam/backups/fix-isolated-sensor-glitches"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    sys.path.insert(0, str(a.finaliser_dir))
    import finalise_daily_summary as fin

    db = fin.connect_database(a.db)
    db.execute("BEGIN IMMEDIATE")
    rows = db.execute(f"SELECT substr(timestamp_local,1,10) AS d FROM observation WHERE {LEGACY_BAD}").fetchall()
    days = sorted({r["d"] for r in rows})
    spike = db.execute(
        "SELECT value FROM sensor_observation WHERE sensor_id=1 AND timestamp_utc=?", (SENSOR_SPIKE[1],)
    ).fetchone()
    print("legacy minutes:", len(rows), "days:", len(days), "sensor spike:", spike and spike["value"])
    if len(rows) != 17 or not spike or abs(spike["value"] - 38.8) > 0.01:
        raise SystemExit("unexpected data (wanted 17 legacy minutes and the 38.8 C spike); aborting")

    months = sorted({d[:7] for d in days} | {SENSOR_SPIKE[0][:7]})
    years = sorted({m[:4] for m in months})
    if a.apply:
        a.backup_dir.mkdir(parents=True, exist_ok=True)
        dump(db, f"SELECT * FROM observation WHERE {LEGACY_BAD}", (), a.backup_dir / "observation.csv")
        dump(db, "SELECT * FROM sensor_observation WHERE sensor_id=1 AND timestamp_utc=?", (SENSOR_SPIKE[1],), a.backup_dir / "sensor_observation.csv")
        for table, col, keys in (("daily_summary", "day", days + [SENSOR_SPIKE[0]]), ("monthly_summary", "month", months), ("annual_summary", "year", years)):
            marks = ",".join("?" for _ in keys)
            dump(db, f"SELECT * FROM {table} WHERE {col} IN ({marks})", keys, a.backup_dir / f"{table}.csv")

    before = {d: tuple(db.execute("SELECT temperature_min,temperature_max FROM daily_summary WHERE day=?", (d,)).fetchone()) for d in days + [SENSOR_SPIKE[0]]}

    db.execute(f"UPDATE observation SET temperature_c=NULL,humidity_percent=NULL,heat_index_c=NULL WHERE {LEGACY_BAD}")
    db.execute("UPDATE sensor_observation SET value=NULL,min_value=NULL,max_value=NULL WHERE sensor_id=1 AND timestamp_utc=?", (SENSOR_SPIKE[1],))

    for day in days:
        expected = db.execute("SELECT expected_observation_count FROM daily_summary WHERE day=?", (day,)).fetchone()[0]
        db.execute(DAILY_SQL, (day, expected, expected, day))
    # Only the temperature columns of the sensor-based day change.
    t = db.execute(
        "SELECT MIN(value),MAX(value),AVG(value) FROM sensor_observation WHERE sensor_id=1 AND timestamp_utc>=? AND timestamp_utc<? AND value IS NOT NULL",
        (SENSOR_SPIKE[1] - SENSOR_SPIKE[1] % 86400, SENSOR_SPIKE[1] - SENSOR_SPIKE[1] % 86400 + 86400),
    ).fetchone()
    db.execute("UPDATE daily_summary SET temperature_min=?,temperature_max=?,temperature_mean=? WHERE day=?", (*tuple(t), SENSOR_SPIKE[0]))

    for month in months:
        fin.upsert_monthly_summary(db, fin.build_monthly_summary(db, month))

    for year in years:
        def weighted(col):
            num, den = db.execute(
                f"SELECT SUM({col}*observation_count), SUM(CASE WHEN {col} IS NOT NULL THEN observation_count ELSE 0 END) "
                "FROM monthly_summary WHERE substr(month,1,4)=?", (year,)
            ).fetchone()
            return num / den if num is not None and den else None

        lo, hi = db.execute("SELECT MIN(temperature_min),MAX(temperature_max) FROM monthly_summary WHERE substr(month,1,4)=?", (year,)).fetchone()
        db.execute(
            "UPDATE annual_summary SET temperature_min=?,temperature_max=?,temperature_mean=?,humidity_mean=?,dew_point_mean=? WHERE year=?",
            (lo, hi, weighted("temperature_mean"), weighted("humidity_mean"), weighted("dew_point_mean"), int(year)),
        )

    for d, old in before.items():
        new = tuple(db.execute("SELECT temperature_min,temperature_max FROM daily_summary WHERE day=?", (d,)).fetchone())
        print("daily", d, old, "->", new)
    for year in years:
        print("annual", year, tuple(db.execute("SELECT temperature_min,temperature_max,temperature_mean FROM annual_summary WHERE year=?", (int(year),)).fetchone() or ()))

    if a.apply:
        db.commit()
        print("APPLIED. Backups in", a.backup_dir)
    else:
        db.rollback()
        print("Dry run: rolled back. Re-run with --apply.")


if __name__ == "__main__":
    main()
