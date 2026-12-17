"""Read the Davis greenhouse channels around an operator-recorded probe move."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from statistics import median

from .pilot_report import open_readonly


def baseline(path, pivot, minutes, now):
    if not 1 <= minutes <= 120 or pivot < minutes * 60 or pivot + minutes * 60 > now:
        raise ValueError('Use an elapsed pivot with a completed 1–120 minute window on each side')
    start, end = pivot - minutes * 60, pivot + minutes * 60
    report = {'pivot_utc': pivot, 'start_utc': start, 'end_utc': end, 'series': {},
              'rf_integrity_verified': False}
    with closing(open_readonly(path)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA user_version').fetchone() != (3,):
            raise ValueError('Expected authoritative SQLite schema v3')
        for code, metric in (('th10temp', 'soil_temperature'), ('th11temp', 'greenhouse_temperature')):
            sensor = db.execute('SELECT id,measurement,unit FROM sensor WHERE station_id=0 AND code=?',
                                (code,)).fetchone()
            if sensor is None or sensor[1:] != (metric, 'degC'):
                raise ValueError(f'Unexpected catalogue for {code}')
            rows = db.execute(
                """SELECT source_epoch,value FROM hws_direct_raw_sample
                   WHERE sensor_id=? AND source_epoch>=? AND source_epoch<? AND value BETWEEN -65 AND 65
                   ORDER BY source_epoch""", (sensor[0], start, end)).fetchall()
            before = [v for t, v in rows if t < pivot]
            after = [v for t, v in rows if t >= pivot]
            report['series'][code] = {'before_count': len(before), 'after_count': len(after),
                                      'before_median_c': median(before) if before else None,
                                      'after_median_c': median(after) if after else None,
                                      'delta_c': median(after) - median(before) if before and after else None,
                                      'samples': rows}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v3', type=Path, required=True)
    parser.add_argument('--pivot-utc', type=int, required=True, help='Recorded move time in Unix UTC seconds')
    parser.add_argument('--minutes', type=int, default=30)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(baseline(args.v3, args.pivot_utc, args.minutes, int(time.time())), allow_nan=False))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f'Davis baseline failed: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
