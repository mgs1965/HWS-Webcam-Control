#!/usr/bin/env python3
"""Reversibly flag known-bad observations (bit 16777216, SUSPECT_CONFIG_OUTAGE).

No data is deleted: the flag only hides rows from the live graph and wind rose feeds.
Dry run by default. --apply sets the flag, --clear removes it again.

Example (Davis reads exactly 0 while the Tempest sees wind):
  flag_observations.py --db /mnt/weathercam/data/harpenden_weather.db \
    --codes wind0wind,wind0avgwind,wind0dir --start 2026-12-11T16:00 --end 2026-12-12T18:00 \
    --zero-while-reference wind2!0wind --reference-min 1.0 --apply
"""
import argparse, sqlite3, sys
from datetime import datetime, timezone

FLAG = 16777216


def epoch(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())


def select_rows(con, codes, start, end, reference=None, reference_min=1.0):
    marks = ','.join('?' * len(codes))
    rows = con.execute(
        'SELECT o.timestamp_utc, o.sensor_id FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
        'WHERE s.code IN (%s) AND o.timestamp_utc>=? AND o.timestamp_utc<? ORDER BY o.timestamp_utc' % marks,
        (*codes, start, end)).fetchall()
    if not reference:
        return rows
    ref = {t: v for t, v in con.execute(
        'SELECT o.timestamp_utc, o.value FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
        'WHERE s.code=? AND o.timestamp_utc>=? AND o.timestamp_utc<?', (reference, start, end))}
    zero = {(t, i) for t, i, v in con.execute(
        'SELECT o.timestamp_utc, o.sensor_id, o.value FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
        'WHERE s.code=? AND o.timestamp_utc>=? AND o.timestamp_utc<?', (codes[0], start, end)) if v == 0}
    # Only minutes where the first listed channel read exactly zero while the reference station saw wind.
    bad_minutes = {t for (t, _) in zero if (ref.get(t) or 0) >= reference_min}
    return [(t, i) for t, i in rows if t in bad_minutes]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db', required=True)
    p.add_argument('--codes', required=True, help='comma separated sensor codes')
    p.add_argument('--start', required=True, help='UTC, e.g. 2026-12-11T16:00')
    p.add_argument('--end', required=True, help='UTC, exclusive')
    p.add_argument('--zero-while-reference', help='only flag minutes where the first code is exactly 0 and this sensor code is not')
    p.add_argument('--reference-min', type=float, default=1.0)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--clear', action='store_true', help='remove the flag instead of setting it')
    a = p.parse_args(argv)
    con = sqlite3.connect(a.db, timeout=30)
    codes = [c.strip() for c in a.codes.split(',') if c.strip()]
    rows = select_rows(con, codes, epoch(a.start), epoch(a.end), a.zero_while_reference, a.reference_min)
    print('%d observations match (%s)' % (len(rows), 'clear' if a.clear else 'flag'))
    if not a.apply:
        print('dry run; add --apply to change the database')
        return 0
    expr = 'quality_flags & ~%d' % FLAG if a.clear else 'quality_flags | %d' % FLAG
    con.execute("INSERT OR IGNORE INTO quality_flag(bit,code,description) VALUES(?,?,?)",
                (FLAG, 'SUSPECT_CONFIG_OUTAGE', 'Collected while the Meteobridge configuration was damaged; hidden from live feeds, data kept'))
    con.executemany('UPDATE sensor_observation SET quality_flags=%s WHERE timestamp_utc=? AND sensor_id=?' % expr, rows)
    con.commit()
    print('done')
    return 0


if __name__ == '__main__':
    sys.exit(main())
