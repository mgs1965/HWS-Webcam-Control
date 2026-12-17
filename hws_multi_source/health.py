"""Read-only health report for the Ecowitt and Tempest staging pilot."""

import argparse
import io
import json
import re
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .staging import APPLICATION_ID, SCHEMA_VERSION

GIB = 1024**3
TAIL_BYTES = 64 * 1024
SQLITE_FAILURE = re.compile(
    r'database (?:is (?:locked|busy|full)|table is locked|disk image is malformed)'
    r'|disk i/o error|unable to open database file|readonly database'
    r'|database or disk is full|constraint failed', re.I
)


def latest_tempest_weather(db):
    return db.execute(
        """SELECT MAX(r.received_utc),
                  MAX(CASE WHEN m.metric='air_temperature' THEN m.observed_utc END),
                  MAX(CASE WHEN m.metric='relative_humidity' THEN m.observed_utc END)
           FROM reception r JOIN measurement m ON m.reception_id=r.id
           WHERE r.station_id=2 AND r.message_type='obs_st' AND m.status='valid'
             AND m.metric IN ('air_temperature','relative_humidity')"""
    ).fetchone()


def latest_ecowitt_poll(db):
    return db.execute(
        """SELECT MAX(r.received_utc) FROM reception r
           WHERE r.station_id=1 AND r.message_type='get_livedata_info'
             AND (SELECT COUNT(DISTINCT m.metric) FROM measurement m
                  WHERE m.reception_id=r.id AND m.status='valid'
                    AND m.metric IN ('air_temperature','relative_humidity'))=2"""
    ).fetchone()[0]


def freshness(now, timestamp, warning, critical):
    if timestamp is None:
        return {'state': 'missing', 'age_seconds': None}
    age = now - timestamp
    state = ('future' if age < 0 else 'stale' if age >= critical else
             'warning' if age >= warning else 'ok')
    return {'state': state, 'age_seconds': age}


def file_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def write_failures(path, station):
    try:
        with path.open('rb') as log:
            size = log.seek(0, io.SEEK_END)
            log.seek(max(0, size - TAIL_BYTES))
            data = log.read(TAIL_BYTES)
            if size > TAIL_BYTES:
                data = data.partition(b'\n')[2]
            lines = data.decode('utf-8', errors='replace').splitlines()
    except FileNotFoundError:
        return {'state': 'log_missing', 'count': None}
    count = 0
    for line in reversed(lines):
        if (station == 'ecowitt' and ' stored reception ' in line
                or station == 'tempest' and line.endswith(' stored regular observation')):
            break
        if line.startswith(('ERROR ', 'WARNING ')) and SQLITE_FAILURE.search(line):
            count += 1
    return {'state': 'detected' if count else 'none_in_log_tail', 'count': count}


def inspect(path, logs, now, previous=None):
    path = path.resolve()
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        identity = db.execute(
            'SELECT application_id,user_version FROM pragma_application_id(),pragma_user_version()'
        ).fetchone()
        if identity != (APPLICATION_ID, SCHEMA_VERSION):
            raise ValueError('Not a compatible HWS staging database')
        ecowitt = latest_ecowitt_poll(db)
        tempest, temp, humidity = latest_tempest_weather(db)

    sources = {
        'ecowitt': {'poll_reception': freshness(now, ecowitt, 30, 60)},
        'tempest': {'regular_reception': freshness(now, tempest, 180, 180),
                    'temperature_observation': freshness(now, temp, 180, 180),
                    'humidity_observation': freshness(now, humidity, 180, 180)},
    }
    for station, source in sources.items():
        source['write_failures'] = write_failures(logs / f'hws-staging-{station}.log', station)

    sizes = {'database': file_size(path), 'wal': file_size(Path(str(path) + '-wal')),
             'shm': file_size(Path(str(path) + '-shm'))}
    sizes.update({station + '_log': file_size(logs / f'hws-staging-{station}.log') for station in sources})
    total = sum(sizes.values())
    free = shutil.disk_usage(path.parent).free
    log_free = shutil.disk_usage(logs if logs.exists() else logs.parent).free
    disk = {'bytes_by_file': sizes, 'total_bytes': total, 'free_bytes': free,
            'log_free_bytes': log_free, 'growth': None}
    if previous is not None:
        prior_time, prior_total = previous['checked_utc'], previous['disk']['total_bytes']
        if (previous['database'] != str(path) or previous['log_directory'] != str(logs)
                or type(prior_time) is not int or prior_time >= now
                or type(prior_total) is not int or prior_total < 0):
            raise ValueError('Previous report must be older and for the same database and logs')
        disk['growth'] = {'interval_seconds': now - prior_time, 'delta_bytes': total - prior_total}
    disk['state'] = 'warning' if total >= 2 * GIB or min(free, log_free) < 5 * GIB else 'ok'
    findings = {item['state'] for source in sources.values() for item in source.values()}
    state = ('critical' if findings & {'missing', 'stale', 'future', 'detected'}
             else 'warning' if findings & {'warning', 'log_missing'} or disk['state'] != 'ok' else 'ok')
    return {'state': state, 'checked_utc': now, 'database': str(path), 'log_directory': str(logs),
            'sources': sources, 'disk': disk}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('/mnt/weathercam/data/hws_collector_staging.db'))
    parser.add_argument('--log-dir', type=Path, help='defaults to the database directory')
    parser.add_argument('--previous', type=Path, help='earlier JSON report for measuring disk growth')
    args = parser.parse_args(argv)
    try:
        previous = json.loads(args.previous.read_text()) if args.previous else None
        logs = (args.log_dir or args.db.resolve().parent).resolve()
        report = inspect(args.db, logs, int(time.time()), previous)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({'state': 'unknown', 'error': str(exc)}))
        return 3
    print(json.dumps(report, sort_keys=True))
    return {'ok': 0, 'warning': 1, 'critical': 2}[report['state']]


if __name__ == '__main__':
    raise SystemExit(main())
