#!/usr/bin/env python3
"""One-off repair: restore daily rainfall wiped by the 2026-12-10 back-fill re-finalise.

Re-finalising a day takes rain only from `weather_daily`; when that has no row the
daily rain_mm is overwritten with NULL. This copies rain_mm back from a pre-run
backup, only for days where the live value is NULL and the backup has a value, then
rebuilds the affected monthly rows. Dry run by default
(rolled back); --apply commits after writing CSV backups.

  python3 ops/restore_daily_rain.py --db LIVE.db --backup OLD.db [--apply]
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path


def dump(db, sql, params, path):
    cur = db.execute(sql, params)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c[0] for c in cur.description])
        w.writerows(cur.fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--backup", type=Path, required=True)
    ap.add_argument("--finaliser-dir", type=Path, default=Path("/mnt/weathercam/app/current/meteobridge/tools"))
    ap.add_argument("--backup-dir", type=Path, default=Path("/mnt/weathercam/backups/restore-daily-rain"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    sys.path.insert(0, str(a.finaliser_dir))
    import finalise_daily_summary as fin

    db = fin.connect_database(a.db)
    db.execute("BEGIN IMMEDIATE")
    db.execute("ATTACH DATABASE ? AS old", (str(a.backup),))
    rows = db.execute(
        "SELECT n.day, o.rain_mm FROM daily_summary n JOIN old.daily_summary o USING(day) "
        "WHERE n.rain_mm IS NULL AND o.rain_mm IS NOT NULL ORDER BY n.day"
    ).fetchall()
    days = [r["day"] for r in rows]
    months = sorted({d[:7] for d in days})
    years = sorted({d[:4] for d in days})
    print("days to restore:", len(days), days[:1], days[-1:])
    if not days or len(days) > 100:
        raise SystemExit("unexpected number of days; aborting")

    if a.apply:
        a.backup_dir.mkdir(parents=True, exist_ok=True)
        for table, col, keys in (("daily_summary", "day", days), ("monthly_summary", "month", months)):
            marks = ",".join("?" for _ in keys)
            dump(db, f"SELECT * FROM {table} WHERE {col} IN ({marks})", keys, a.backup_dir / f"{table}.csv")

    for r in rows:
        db.execute("UPDATE daily_summary SET rain_mm=? WHERE day=?", (r["rain_mm"], r["day"]))
    for month in months:
        old = db.execute("SELECT rain_mm FROM monthly_summary WHERE month=?", (month,)).fetchone()
        fin.upsert_monthly_summary(db, fin.build_monthly_summary(db, month))
        new = db.execute("SELECT rain_mm FROM monthly_summary WHERE month=?", (month,)).fetchone()
        print("monthly", month, tuple(old), "->", tuple(new))
    left = db.execute("SELECT COUNT(*) FROM daily_summary n JOIN old.daily_summary o USING(day) WHERE n.rain_mm IS NULL AND o.rain_mm IS NOT NULL").fetchone()[0]
    print("still missing but present in backup:", left)
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise SystemExit("quick_check failed")
    if a.apply:
        db.commit()
        print("APPLIED. Backups in", a.backup_dir)
    else:
        db.rollback()
        print("Dry run: rolled back. Re-run with --apply.")


if __name__ == "__main__":
    main()
