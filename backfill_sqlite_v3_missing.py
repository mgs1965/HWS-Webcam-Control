#!/usr/bin/env python3
"""Regularly back-fill missing minute observations from Meteobridge.

For every sensor on every station known to the recovery catalogue, find the
UTC hours in the last LOOKBACK_DAYS (--lookback-days) that have fewer than 60 canonical minute
observations, fetch only those hours from the Meteobridge minute history and
insert the minutes that are absent.

Safety rules (deliberately simple):
  * Existing observations are never updated or deleted. Values that differ
    from Meteobridge are counted as conflicts and left alone.
  * Invalid-source sentinels are never inserted.
  * The most recent SAFE_LAG_SECONDS are skipped so the live collector can
    finalise them first.
  * Request budget per run and paced requests; hours that were tried but
    stayed incomplete are not retried for RETRY_AFTER_SECONDS.
  * Default is a dry run; --commit is required to write.
"""

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import recover_live_meteobridge_minutes_v2 as mb

# Meteobridge keeps minute history back to 2023-01-01 (measured 11 Dec 2026), so the whole of it is
# in reach; a sensor is only searched from its own first row so absent stations cost no requests.
LOOKBACK_DAYS = 30
MAX_LOOKBACK_DAYS = 2000
DEEP_AFTER_DAYS = 120
SAFE_LAG_SECONDS = 3 * 3600
# Per-station temperature sensors, fetched first: if Meteobridge has no data for
# one of them in an hour, the station was offline and its other sensors are skipped.
CORE_SENSORS = {"th0temp", "th1!0temp", "th2!0temp"}
# Tempest lightning only logs a row when a strike occurs, so hours are never "complete".
# Skipped unless named explicitly with --only.
EVENT_SPARSE_SENSORS = {"lgt1!0dist", "lgt1!0energy", "lgt1!0total",
                        "lgt2!0dist", "lgt2!0energy", "lgt2!0total"}
# Meteobridge's history disagrees with the live minute value for the Davis console (indoor) temperature
# by several degrees on about one row in six, so back-filled rows would add spikes. Left to the live collector.
UNRELIABLE_HISTORY_SENSORS = {"thb0temp"}
# Meteobridge maps these Ecowitt indoor channels onto its master indoor channels.
MIRRORED_SENSORS = {
    ("thb0temp", 0): ("thb1!0temp", 1),
    ("thb0hum", 0): ("thb1!0hum", 1),
}
# Slow-updating Davis channels skip minutes because their readings arrive about a minute apart or less often.
CARRY_SENSORS = ("thb0press", "thb0seapress", "uv0index", "sol0rad")
# Meteobridge repeats a slow sensor's last reading for its Tolerated Data Age (10 minutes), so a gap up to that long is
# filled. Solar swings fast at dawn and dusk, so where the two ends differ a lot it is interpolated instead.
CARRY_MAX_MINUTES = 10
INTERPOLATE_SENSORS = {"sol0rad"}
INTERPOLATE_JUMP = 100.0
SUSPECT_FLAG = 16777216
CARRIED_FLAG = 268435456  # row was filled by carry-forward or interpolation, not measured
# A channel with no row for this long is dormant (unplugged, retired, never wired): there is nothing to recover.
ACTIVE_WITHIN_DAYS = 60
RETRY_AFTER_SECONDS = 3 * 86400
# Hours where Meteobridge supplied nothing new are almost certainly gaps in its own
# record, so they are retried far less often than hours that partly filled.
NO_DATA_RETRY_SECONDS = 14 * 86400
# Meteobridge never gains minutes for hours more than a month old, so empty ones are retried rarely.
OLD_NO_DATA_AGE_SECONDS = 30 * 86400
OLD_NO_DATA_RETRY_SECONDS = 120 * 86400
DEFAULT_BUDGET = 400
MAX_CONSECUTIVE_ERRORS = 5
PROGRESS_EVERY = 25
DEFAULT_STATUS = Path("/mnt/weathercam/logs/weather_backfill_status.json")
DEFAULT_LOCK = Path("/mnt/weathercam/meteobridge-analysis/sqlite-v3-backfill.lock")
SOURCE_CODE = "METEOBRIDGE_LIVE_RECOVERY"

FLAG_ENERGY = 2097152
FLAG_DISTANCE = 4194304
S = 0.001
WIND = S * mb.MPH_PER_MS

# Sensors the live collector writes that the v2 recovery catalogue lacks.
# Scales follow Meteobridge's thousandths convention and are unverified for
# the lightning sensors; the plausibility ranges below reject wrong scales.
EXTRA_SENSORS = [
    ("wind0wind", 0, "wind0wind", WIND),
    ("wind0avgwind", 0, "wind0avgwind", WIND),
    ("wind0dir", 0, "wind0dir", S),
    ("rain1!1rate", 1, "rain1!1rate", S),
    ("lgt1!0dist", 1, "lgt1!0dist", S),
    ("lgt1!0energy", 1, "lgt1!0energy", S),
    ("lgt1!0total", 1, "lgt1!0total", S),
    ("lgt2!0dist", 2, "lgt2!0dist", S),
    ("lgt2!0energy", 2, "lgt2!0energy", S),
    ("lgt2!0total", 2, "lgt2!0total", S),
]

EXPLICIT_RANGES = {
    "th10hum": (0, 200),
    "lgt1!0dist": (0, 40), "lgt2!0dist": (0, 100),
    "lgt1!0energy": (0, 1e12), "lgt2!0energy": (0, 1e12),
    "lgt1!0total": (0, 100000), "lgt2!0total": (0, 100000),
}
SUFFIX_RANGES = [
    ("seapress", (800, 1150)), ("press", (800, 1150)),
    ("avgwind", (0, 250)), ("wind", (0, 250)), ("dir", (0, 360)),
    ("rate", (0, 500)), ("rad", (0, 1800)), ("index", (0, 20)),
    ("hum", (0, 100)), ("temp", (-60, 60)),
]
EXTRA_FLAGS = {
    "lgt2!0dist": FLAG_DISTANCE,
    "lgt1!0energy": FLAG_ENERGY, "lgt2!0energy": FLAG_ENERGY,
}


def plausible_range(code):
    if code in EXPLICIT_RANGES:
        return EXPLICIT_RANGES[code]
    for suffix, bounds in SUFFIX_RANGES:
        if code.endswith(suffix):
            return bounds
    raise KeyError(code)


# (history sensor, station, code, scale, lo, hi, quality flags)
CATALOGUE = [
    (src, st, code, scale, *plausible_range(code), EXTRA_FLAGS.get(code, 0))
    for src, st, code, scale in mb.SENSORS + EXTRA_SENSORS
]

ATTEMPT_DDL = """
CREATE TABLE IF NOT EXISTS hws_backfill_hour_attempt (
    sensor_id INTEGER NOT NULL,
    hour_utc INTEGER NOT NULL,
    attempted_at INTEGER NOT NULL,
    rows_inserted INTEGER NOT NULL,
    PRIMARY KEY (sensor_id, hour_utc)
)
"""


def find_incomplete_hours(db, sensor_id, start, end, now, retry_after,
                          no_data_retry=NO_DATA_RETRY_SECONDS, not_before=None):
    """Return (hour start, rows present) for hours in [start, end) with <60
    observations, oldest first, excluding hours attempted recently."""
    first_hour = (start // 3600) * 3600
    # Beyond the recent window, never search before the sensor's first row: a station that did not
    # exist yet (Ecowitt before May 2023, Tempest before Nov 2026) has nothing to recover.
    deep_start = now - DEEP_AFTER_DAYS * 86400
    if first_hour < deep_start:
        first_row = db.execute(
            "SELECT MIN(timestamp_utc) FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=?",
            (sensor_id, first_hour)).fetchone()[0]
        first_hour = deep_start if first_row is None else min(max(first_hour, (first_row // 3600) * 3600), deep_start)
    if not_before is not None:
        first_hour = max(first_hour, (not_before // 3600) * 3600)
    counts = dict(
        db.execute(
            """
            SELECT (timestamp_utc / 3600) * 3600, COUNT(*)
            FROM sensor_observation
            WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?
            GROUP BY 1
            """,
            (sensor_id, first_hour, end),
        )
    )
    recent = {
        hour_utc
        for hour_utc, attempted_at, inserted in db.execute(
            "SELECT hour_utc, attempted_at, rows_inserted FROM hws_backfill_hour_attempt "
            "WHERE sensor_id=?",
            (sensor_id,),
        )
        if attempted_at > now - (retry_after if inserted else
                                 OLD_NO_DATA_RETRY_SECONDS if hour_utc < now - OLD_NO_DATA_AGE_SECONDS else no_data_retry)
    }
    hours = []
    hour = first_hour
    while hour + 3600 <= end:
        if counts.get(hour, 0) < 60 and hour not in recent:
            hours.append((hour, counts.get(hour, 0)))
        hour += 3600
    return hours


def backfill_hour(db, sensor_id, rows, hour, batch_id, lo=-1e300, hi=1e300, flags=0):
    """Insert absent minutes of one hour; return (inserted, conflicts)."""
    inserted = conflicts = 0
    days = set()
    for row in rows:
        ts = row["ts"]
        if not hour <= ts < hour + 3600 or row["sentinel"]:
            continue
        if any(v is not None and not lo <= v <= hi
               for v in (row["value"], row["min_value"], row["max_value"])):
            continue
        existing = db.execute(
            "SELECT value FROM sensor_observation "
            "WHERE timestamp_utc=? AND sensor_id=?",
            (ts, sensor_id),
        ).fetchone()
        if existing is not None:
            if mb.compare(existing, row) == "conflict":
                conflicts += 1
            continue
        cur = db.execute(
            """
            INSERT OR IGNORE INTO sensor_observation(
                timestamp_utc, sensor_id, value, min_value, max_value,
                min_timestamp_utc, max_timestamp_utc,
                source_resolution_minutes, import_batch_id, quality_flags)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (ts, sensor_id, row["value"], row["min_value"], row["max_value"],
             None, None, 1, batch_id, row["quality_flags"] | flags),
        )
        if cur.rowcount:
            inserted += 1
            days.add(datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d"))
    return inserted, conflicts, days


def run(db, fetch, sleep, now, budget, delay, commit, only=None, log=print, clock=None,
        lookback_days=LOOKBACK_DAYS):
    # Attempts are stamped with the real time of each request (clock), so long runs can be monitored live.
    clock = clock or (lambda: now)
    start = now - lookback_days * 86400
    end = ((now - SAFE_LAG_SECONDS) // 3600) * 3600

    source = db.execute(
        "SELECT id FROM source_system WHERE code=?", (SOURCE_CODE,)
    ).fetchone()
    if not source:
        raise RuntimeError(f"source_system {SOURCE_CODE} missing")
    sensor_ids = {
        (st, code): sid
        for sid, st, code in db.execute("SELECT id,station_id,code FROM sensor")
    }

    # A station cannot have history from before its first stored row (Tempest began 30 Nov 2026).
    station_start = {}
    for (st, _code), sid in sensor_ids.items():
        first = db.execute("SELECT MIN(timestamp_utc) FROM sensor_observation WHERE sensor_id=?", (sid,)).fetchone()[0]
        if first is not None:
            station_start[st] = min(first, station_start.get(st, first))

    work = []
    skipped = []
    inactive = []
    for source_sensor, station, code, scale, lo, hi, flags in CATALOGUE:
        if only and code not in only:
            continue
        if (code in EVENT_SPARSE_SENSORS or code in UNRELIABLE_HISTORY_SENSORS) and not only:
            continue
        sid = sensor_ids.get((station, code))
        if sid is None:
            skipped.append((station, code))
            continue
        if not db.execute(
            "SELECT 1 FROM sensor_observation WHERE sensor_id=? LIMIT 1 OFFSET 1", (sid,)
        ).fetchone():
            inactive.append((station, code))  # never written: nothing to back-fill into
            continue
        if not only and not db.execute(
            "SELECT 1 FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? LIMIT 1",
            (sid, now - ACTIVE_WITHIN_DAYS * 86400),
        ).fetchone():
            inactive.append((station, code))  # dormant: no recent rows, so not a real channel today
            continue
        for hour, present in find_incomplete_hours(db, sid, start, end, now, RETRY_AFTER_SECONDS,
                                                   not_before=station_start.get(station)):
            work.append((hour, station, code, source_sensor, scale, sid, lo, hi, flags, present))
    # Newest hours first, so the budget goes to gaps that show on the dashboard before ancient history;
    # core sensors lead each station-hour so offline hours are cheap.
    work.sort(key=lambda w: (-w[0], w[1], w[2] not in CORE_SENSORS, w[2]))
    per_sensor = {}
    for w in work:
        per_sensor[(w[1], w[2])] = per_sensor.get((w[1], w[2]), 0) + 1

    affected_days = set()
    totals = {"hours_needed": len(work), "requests": 0, "inserted": 0,
              "conflicts": 0, "errors": 0, "skipped_sensors": len(skipped)}
    for station, code in skipped:
        log(f"WARNING: destination sensor missing station={station} code={code}")
    for station, code in inactive:
        log(f"Skipping inactive sensor (no history in DB) station={station} {code}")
    log(f"Incomplete sensor-hours: {len(work)}; budget {budget}")
    for (station, code), n in sorted(per_sensor.items()):
        log(f"  station={station} {code}: {n} incomplete hours")

    if not commit:
        log("DRY RUN: no requests made, no changes written.")
        return totals

    batch_id = None
    consecutive = 0
    offline = set()  # (station, hour) where the station's core sensor had no source data
    try:
        for hour, station, code, source_sensor, scale, sid, lo, hi, flags, _present in work:
            if totals["requests"] >= budget:
                break
            if consecutive >= MAX_CONSECUTIVE_ERRORS:
                log("Stopping: too many consecutive Meteobridge errors.")
                break
            if (station, hour) in offline:
                db.execute(
                    "INSERT OR REPLACE INTO hws_backfill_hour_attempt VALUES(?,?,?,0)",
                    (sid, hour, int(clock())),
                )
                db.commit()
                continue
            totals["requests"] += 1
            try:
                try:
                    text = fetch(source_sensor, hour)
                except Exception:
                    sleep(delay * 3)  # one retry for a transient reset or timeout
                    text = fetch(source_sensor, hour)
                rows = mb.parse_minutes(text, source_sensor, scale)
            except Exception as exc:
                totals["errors"] += 1
                consecutive += 1
                log(f"ERROR station={station} {code} {mb.iso(hour)}: {exc}")
                sleep(delay)
                continue
            consecutive = 0
            if batch_id is None:
                batch_id = db.execute(
                    """
                    INSERT INTO import_batch(source_system_id, source_path,
                        selection_start, selection_end, started_at, rows_read,
                        rows_inserted, rows_updated, rows_rejected, status, message)
                    VALUES(?,?,?,?,?,0,0,0,0,'running',?)
                    """,
                    (source[0], "meteobridge:database-ui:minute",
                     mb.iso(start), mb.iso(end),
                     datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                     "Automatic Meteobridge gap backfill"),
                ).lastrowid
            if code in CORE_SENSORS and not any(not r["sentinel"] for r in rows):
                offline.add((station, hour))
            inserted, conflicts, days = backfill_hour(db, sid, rows, hour, batch_id, lo, hi, flags)
            affected_days |= days
            db.execute(
                "INSERT OR REPLACE INTO hws_backfill_hour_attempt VALUES(?,?,?,?)",
                (sid, hour, int(clock()), inserted),
            )
            db.commit()
            totals["inserted"] += inserted
            totals["conflicts"] += conflicts
            if totals["requests"] % PROGRESS_EVERY == 0:
                log(f"PROGRESS requests={totals['requests']}/{min(budget, len(work))} "
                    f"inserted={totals['inserted']} errors={totals['errors']}")
            sleep(delay)
    finally:
        if batch_id is not None:
            db.execute(
                "UPDATE import_batch SET completed_at=?, rows_inserted=?, rows_rejected=?, "
                "status='completed', message=? WHERE id=?",
                (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                 totals["inserted"], totals["conflicts"],
                 f"Automatic Meteobridge gap backfill; requests={totals['requests']}; "
                 f"errors={totals['errors']}; conflicts={totals['conflicts']}",
                 batch_id),
            )
            db.commit()
    if commit:
        mirrored = mirror_sensors(db, now, lookback_days)
        totals["inserted"] += mirrored
        log(f"Mirrored {mirrored} minutes onto mapped sensors")
        carried = carry_short_gaps(db, now, lookback_days)
        totals["inserted"] += carried
        log(f"Carried {carried} minutes of short gaps on slow sensors")
        derived = derive_sea_pressure(db, now, lookback_days)
        totals["inserted"] += derived
        log(f"Derived {derived} minutes of sea-level pressure")
    log("TOTAL " + " ".join(f"{k}={v}" for k, v in totals.items()))
    totals["days"] = sorted(affected_days)
    return totals


def mirror_sensors(db, now, lookback_days):
    """Copy minutes missing from a mapped sensor out of its source channel; return rows inserted."""
    inserted = 0
    start = now - lookback_days * 86400
    end = now - SAFE_LAG_SECONDS
    for (code, station), (src_code, src_station) in MIRRORED_SENSORS.items():
        ids = [db.execute("SELECT id FROM sensor WHERE station_id=? AND code=?", k).fetchone()
               for k in ((station, code), (src_station, src_code))]
        if None in ids:
            continue
        cur = db.execute(
            "INSERT INTO sensor_observation(timestamp_utc, sensor_id, value, min_value, max_value, "
            "min_timestamp_utc, max_timestamp_utc, source_resolution_minutes, import_batch_id, quality_flags) "
            "SELECT timestamp_utc, ?, value, min_value, max_value, min_timestamp_utc, max_timestamp_utc, "
            "source_resolution_minutes, import_batch_id, quality_flags FROM sensor_observation "
            "WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<? AND value IS NOT NULL "
            "ON CONFLICT(timestamp_utc, sensor_id) DO NOTHING",
            (ids[0][0], ids[1][0], start, end))
        inserted += cur.rowcount
    db.commit()
    return inserted


def carry_short_gaps(db, now, lookback_days, commit=True):
    """Fill gaps of up to CARRY_MAX_MINUTES on slow sensors; return the minutes filled (or that would be)."""
    filled = 0
    start = now - lookback_days * 86400
    end = now - SAFE_LAG_SECONDS
    marks = ",".join("?" * len(CARRY_SENSORS))
    for sid, code in db.execute(f"SELECT id, code FROM sensor WHERE code IN ({marks})", CARRY_SENSORS).fetchall():
        pairs = db.execute(
            "SELECT timestamp_utc, value, nts, nvalue FROM ("
            " SELECT timestamp_utc, value, quality_flags,"
            "  LEAD(timestamp_utc) OVER w AS nts, LEAD(value) OVER w AS nvalue, LEAD(quality_flags) OVER w AS nflags"
            " FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?"
            " WINDOW w AS (ORDER BY timestamp_utc)) "
            "WHERE nts-timestamp_utc BETWEEN 120 AND ? AND value IS NOT NULL AND nvalue IS NOT NULL "
            "AND (quality_flags | nflags) & ?=0",
            (sid, start, end, (CARRY_MAX_MINUTES + 1) * 60, SUSPECT_FLAG)).fetchall()
        batch = []
        for t0, v0, t1, v1 in pairs:
            span = (t1 - t0) // 60
            line = code in INTERPOLATE_SENSORS and abs(v1 - v0) > INTERPOLATE_JUMP
            for k in range(1, span):
                v = v0 + (v1 - v0) * k / span if line else v0
                batch.append((t0 + 60 * k, sid, v, v, v, CARRIED_FLAG))
        filled += len(batch)
        if not commit:
            continue
        for i in range(0, len(batch), 20000):
            db.executemany(
                "INSERT OR IGNORE INTO sensor_observation(timestamp_utc, sensor_id, value, min_value, max_value, "
                "source_resolution_minutes, quality_flags) VALUES(?,?,?,?,?,1,?)", batch[i:i + 20000])
            db.commit()
    return filled


def derive_sea_pressure(db, now, lookback_days, commit=True, max_minutes=360):
    """Rebuild missing sea-level pressure from station pressure plus the offset interpolated across the gap.

    Sea-level pressure is station pressure scaled for altitude and temperature, so the offset
    drifts slowly and a gap of a few hours can be bridged. Returns minutes filled (or that would be)."""
    ids = dict(db.execute("SELECT code, id FROM sensor WHERE code IN ('thb0press','thb0seapress')").fetchall())
    if len(ids) < 2:
        return 0
    press, sea = ids["thb0press"], ids["thb0seapress"]
    start = now - lookback_days * 86400
    end = now - SAFE_LAG_SECONDS
    pairs = db.execute(
        "SELECT timestamp_utc, value, nts, nvalue FROM ("
        " SELECT timestamp_utc, value, quality_flags,"
        "  LEAD(timestamp_utc) OVER w AS nts, LEAD(value) OVER w AS nvalue, LEAD(quality_flags) OVER w AS nflags"
        " FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?"
        " WINDOW w AS (ORDER BY timestamp_utc)) "
        "WHERE nts-timestamp_utc BETWEEN 120 AND ? AND value>0 AND nvalue>0 AND (quality_flags | nflags) & ?=0",
        (sea, start, end, (max_minutes + 1) * 60, SUSPECT_FLAG)).fetchall()
    batch = []
    for t0, v0, t1, v1 in pairs:
        have = dict(db.execute(
            "SELECT timestamp_utc, value FROM sensor_observation WHERE sensor_id=? AND timestamp_utc BETWEEN ? AND ? "
            "AND value>0 AND quality_flags & ?=0", (press, t0, t1, SUSPECT_FLAG)).fetchall())
        if t0 not in have or t1 not in have:
            continue
        o0, o1 = v0 - have[t0], v1 - have[t1]
        for t in range(t0 + 60, t1, 60):
            if t in have:
                batch.append((t, sea, have[t] + o0 + (o1 - o0) * (t - t0) / (t1 - t0), CARRIED_FLAG))
    if commit:
        for i in range(0, len(batch), 20000):
            db.executemany(
                "INSERT OR IGNORE INTO sensor_observation(timestamp_utc, sensor_id, value, min_value, max_value, "
                "source_resolution_minutes, quality_flags) VALUES(?,?,?,?,?,1,?)",
                [(t, sid, v, v, v, f) for t, sid, v, f in batch[i:i + 20000]])
            db.commit()
    return len(batch)


def probe(db, fetch, code, hour):
    """Fetch one sensor-hour and compare it with the DB without writing."""
    entry = next((c for c in CATALOGUE if c[2] == code), None)
    if entry is None:
        raise SystemExit(f"unknown sensor code {code}")
    source_sensor, station, _code, scale, lo, hi, _flags = entry
    sid = db.execute(
        "SELECT id FROM sensor WHERE station_id=? AND code=?", (station, code)
    ).fetchone()
    if sid is None:
        raise SystemExit("sensor missing from destination DB")
    rows = mb.parse_minutes(fetch(source_sensor, hour), source_sensor, scale)
    present = {
        r[0] for r in db.execute(
            "SELECT timestamp_utc FROM sensor_observation "
            "WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?",
            (sid[0], hour, hour + 3600))
    }
    valid = [r for r in rows if not r["sentinel"] and hour <= r["ts"] < hour + 3600]
    return {
        "source_rows": len(rows),
        "source_sentinels": sum(1 for r in rows if r["sentinel"]),
        "db_rows": len(present),
        "would_insert": sum(1 for r in valid if r["ts"] not in present),
    }


def coverage_summary(db, today):
    """Average daily completeness over the last 7 and 30 finished UTC days."""
    def window(days):
        row = db.execute(
            "SELECT AVG(completeness_pct), SUM(completeness_pct<90), COUNT(*) FROM ("
            "SELECT completeness_pct FROM daily_summary WHERE day<? ORDER BY day DESC LIMIT ?)",
            (today, days)).fetchone()
        return None if not row[2] else (round(row[0], 1), int(row[1]))
    week, month = window(7), window(30)
    return {
        "coverage_7d_pct": week and week[0],
        "coverage_30d_pct": month and month[0],
        "low_days_30d": month and month[1],
    }


def write_status(path, totals, failures, budget, now, coverage=None):
    """Write the last run's outcome for the QC and health pages (atomic, best effort)."""
    doc = {
        "updated": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "budget": budget,
        "incomplete_sensor_hours_at_start": totals["hours_needed"],
        "requests": totals["requests"],
        "rows_inserted": totals["inserted"],
        "conflicts": totals["conflicts"],
        "errors": totals["errors"],
        "finaliser_failures": failures,
        "days_refinalised": len(totals.get("days", [])),
    }
    doc.update(coverage or {})
    try:
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(doc, separators=(",", ":")))
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def finalise_days(days, today, finalise, log=print):
    """Re-run the daily/monthly finaliser for completed days that gained rows.
    Returns the number of failures."""
    failures = 0
    for day in days:
        if day >= today:
            continue  # the nightly finaliser handles the current day's successor
        if finalise(day) != 0:
            failures += 1
            log(f"ERROR: finaliser failed for {day}")
        else:
            log(f"Re-finalised {day}")
    return failures


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True)
    p.add_argument("--commit", action="store_true", help="write; default is dry run")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET,
                   help="maximum Meteobridge requests per run")
    p.add_argument("--delay", type=float, default=1.0)
    p.add_argument("--only", action="append", help="limit to sensor code(s)")
    p.add_argument("--lookback-days", type=int, default=LOOKBACK_DAYS,
                   help=f"how many days back to look for gaps (1-{MAX_LOOKBACK_DAYS})")
    p.add_argument("--no-finalise", action="store_true",
                   help="do not re-finalise daily/monthly summaries for back-filled days")
    p.add_argument("--fill-gaps-only", action="store_true",
                   help="only fill short gaps on slow sensors from the database itself (no Meteobridge requests)")
    p.add_argument("--probe", nargs=2, metavar=("CODE", "HOUR"),
                   help="read-only: fetch one sensor-hour (HOUR like 2026-11-12T08:00 UTC) and report")
    p.add_argument("--status-file", default=str(DEFAULT_STATUS),
                   help="write a JSON summary of a committed run here (skipped if its folder is missing)")
    p.add_argument("--lock", default=str(DEFAULT_LOCK))
    a = p.parse_args()
    if not 1 <= a.budget <= 2000 or not 1 <= a.delay <= 60:
        raise SystemExit("budget must be 1-2000 and delay 1-60 seconds")

    if not 1 <= a.lookback_days <= MAX_LOOKBACK_DAYS:
        raise SystemExit(f"lookback-days must be 1-{MAX_LOOKBACK_DAYS}")

    lock_fd = os.open(a.lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Backfill already running")

    db = sqlite3.connect(a.db, timeout=60)
    db.execute("PRAGMA busy_timeout=60000")
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='hws_backfill_hour_attempt'"
    ).fetchone()
    if a.commit:
        db.execute(ATTEMPT_DDL)
    elif not exists:
        # Dry run must not alter the database schema.
        db.execute(ATTEMPT_DDL.replace("CREATE TABLE", "CREATE TEMP TABLE", 1))
    if a.fill_gaps_only:
        n = carry_short_gaps(db, int(time.time()), a.lookback_days, a.commit)
        n += derive_sea_pressure(db, int(time.time()), a.lookback_days, a.commit)
        print(f"{'Filled' if a.commit else 'Would fill'} {n} minutes")
        return 0
    url, authorization = mb.credentials() if a.commit or a.probe else (None, None)

    def fetch(sensor, hour):
        return mb.fetch_hour(url, authorization, sensor, hour)

    if a.probe:
        hour = int(datetime.strptime(a.probe[1], "%Y-%m-%dT%H:%M")
                   .replace(tzinfo=timezone.utc).timestamp()) // 3600 * 3600
        print(probe(db, fetch, a.probe[0], hour))
        return 0

    totals = run(db, fetch, time.sleep, int(time.time()), a.budget, a.delay,
                 a.commit, set(a.only) if a.only else None, clock=time.time,
                 lookback_days=a.lookback_days)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    coverage = coverage_summary(db, today) if a.commit else None
    db.close()

    failures = 0
    if a.commit and not a.no_finalise and totals["days"]:
        here = Path(__file__).resolve().parent
        finaliser = next((c for c in (here / "finalise_daily_summary.py",
                                      here / "meteobridge" / "tools" / "finalise_daily_summary.py",
                                      Path("/mnt/weathercam/weather/finalise_daily_summary.py"))
                          if c.exists()), here / "finalise_daily_summary.py")
        failures = finalise_days(
            totals["days"], today,
            lambda day: subprocess.run(
                [sys.executable, str(finaliser), "--db", a.db, "--date", day],
                timeout=600).returncode)
    if a.commit and Path(a.status_file).parent.is_dir():
        write_status(a.status_file, totals, failures, a.budget, time.time(), coverage)
    return 1 if totals["errors"] or totals["skipped_sensors"] or failures else 0


if __name__ == "__main__":
    sys.exit(main())
