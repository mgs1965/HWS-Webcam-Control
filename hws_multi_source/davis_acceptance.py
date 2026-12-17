"""Audit a disposable Meteostick capture against the expected Davis probe wiring."""

import argparse
import json
import math
import sqlite3
import sys
from bisect import bisect_right
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

from .staging import APPLICATION_ID, SCHEMA_VERSION

# These are site acceptance expectations, not an active source-selection crosswalk.
EXPECTED = {
    ('davis:tx3', 'temperature'): ('t3temp', 'ground_temperature', 'degC', 'meteostick:T'),
    ('davis:tx4:probe1', 'soil_leaf_temperature'): ('th10temp', 'soil_temperature', 'degC', 'meteostick:O'),
    ('davis:tx4:probe1', 'soil_moisture'): ('th10hum', 'soil_wetness', 'cbar', 'meteostick:M'),
    ('davis:tx4:probe2', 'soil_leaf_temperature'): ('th11temp', 'greenhouse_temperature', 'degC', 'meteostick:O'),
}
LOOKBACK = 180


@contextmanager
def read_only(path: Path):
    with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield db


def _references(v3, start, end):
    result = {}
    with read_only(v3) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] != 3:
            raise ValueError('Expected SQLite schema v3 for the reference')
        for code, metric, unit, _ in EXPECTED.values():
            row = db.execute(
                'SELECT id,measurement,unit FROM sensor WHERE station_id=0 AND code=? AND is_active=1',
                (code,),
            ).fetchone()
            if row is None or row[1:] != (metric, unit):
                raise ValueError(f'Unexpected v3 catalogue entry for {code}')
            points = db.execute(
                """SELECT source_epoch,value FROM hws_direct_raw_sample
                   WHERE sensor_id=? AND source_epoch>=? AND source_epoch<?
                   ORDER BY source_epoch""",
                (row[0], start - LOOKBACK, end),
            ).fetchall()
            result[code] = [(ts, value) for ts, value in points if math.isfinite(value)]
    return result


def audit(staging: Path, v3: Path, receiver: str, start: int, end: int) -> dict:
    if not receiver.strip() or start < 0 or not 0 < end - start <= 7200:
        raise ValueError('Specify a receiver and a UTC reception window of at most two hours')
    references = _references(v3, start, end)
    series = {code: {
        'sensor_key': key, 'decoded_metric': metric, 'unit': unit,
        'structurally_decoded': 0, 'paired': 0, 'max_absolute_delta': None,
    } for (key, metric), (code, _, unit, _) in EXPECTED.items()}
    stamps = {code: [ts for ts, _ in points] for code, points in references.items()}
    unexpected, rejected = Counter(), Counter()
    with read_only(staging) as db:
        identity = db.execute(
            'SELECT application_id,user_version FROM pragma_application_id(),pragma_user_version()'
        ).fetchone()
        if identity != (APPLICATION_ID, SCHEMA_VERSION):
            raise ValueError('Expected HWS staging schema')
        rows = db.execute(
            """SELECT m.sensor_key,m.metric,m.unit,m.value,m.status,m.observed_utc,
                      m.kind,r.message_type,r.received_utc
               FROM reception r JOIN measurement m ON m.reception_id=r.id
               WHERE r.station_id=0 AND r.receiver_id=?
                 AND r.received_utc>=? AND r.received_utc<?
                 AND (m.sensor_key='davis:tx3' OR m.sensor_key LIKE 'davis:tx4:probe%')""",
            (receiver, start, end),
        )
        for key, metric, unit, value, status, observed, kind, message, received in rows:
            contract = EXPECTED.get((key, metric))
            if contract is None:
                if key.startswith('davis:tx4:probe') and status != 'invalid' and value is not None:
                    unexpected[f'{key}:{metric}'] += 1
                continue
            code, _, expected_unit, expected_message = contract
            if (unit != expected_unit or message != expected_message or kind != 'raw'
                    or status not in ('unverified', 'valid') or value is None
                    or not math.isfinite(value) or observed is not None):
                rejected[code] += 1
                continue
            entry = series[code]
            entry['structurally_decoded'] += 1
            index = bisect_right(stamps[code], received) - 1
            if index < 0:
                continue
            source_epoch, reference = references[code][index]
            if received - source_epoch > LOOKBACK:
                continue
            delta = abs(value - reference)
            entry['paired'] += 1
            previous = entry['max_absolute_delta']
            entry['max_absolute_delta'] = delta if previous is None else max(previous, delta)
    return {
        'mode': 'read_only_reception_time_diagnostic',
        'start_utc': start, 'end_utc': end, 'receiver': receiver,
        'reference_lookback_seconds': LOOKBACK, 'expected_series': series,
        'missing_channels': [code for code, entry in series.items() if not entry['structurally_decoded']],
        'unexpected_probe_fields': dict(unexpected), 'rejected_expected_fields': dict(rejected),
        'rf_integrity_verified': False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--staging', type=Path, required=True)
    parser.add_argument('--v3', type=Path, required=True)
    parser.add_argument('--receiver', required=True)
    parser.add_argument('--start-utc', type=int, required=True)
    parser.add_argument('--end-utc', type=int, required=True)
    args = parser.parse_args(argv)
    try:
        report = audit(args.staging, args.v3, args.receiver, args.start_utc, args.end_utc)
        print(json.dumps(report, allow_nan=False, sort_keys=True))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f'Davis acceptance audit failed: {exc}', file=sys.stderr)
        return 1
    incomplete = (report['missing_channels'] or report['unexpected_probe_fields']
                  or report['rejected_expected_fields']
                  or any(not entry['paired'] for entry in report['expected_series'].values()))
    return 2 if incomplete else 0


if __name__ == '__main__':
    raise SystemExit(main())
