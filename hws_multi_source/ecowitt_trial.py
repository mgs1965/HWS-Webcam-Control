"""Print daily read-only Ecowitt evidence or combine seven complete UTC days."""

import argparse
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, time as clock, timezone
from pathlib import Path
from statistics import mean

from .pilot_report import ECOWITT, ECOWITT_REPLAY_METRICS, SETTLE_SECONDS, ecowitt_metric, open_readonly
from .staging import APPLICATION_ID, SCHEMA_VERSION

DAY = 86400
FIELDS = {code: profile for code, profile in ECOWITT.items() if profile[0] in ECOWITT_REPLAY_METRICS}
RULES = ('minute_start_poll', 'spread_poll_median')


def daily(stage_path, v3_path, day, now):
    start = int(datetime.combine(day, clock(), timezone.utc).timestamp())
    end = start + DAY
    if now < end + SETTLE_SECONDS:
        raise ValueError('Wait until the UTC day and settling buffer are complete')
    with closing(open_readonly(stage_path)) as stage, closing(open_readonly(v3_path)) as v3:
        for db in (stage, v3):
            db.execute('BEGIN')
        if (stage.execute('SELECT application_id,user_version FROM pragma_application_id(),pragma_user_version()').fetchone()
                != (APPLICATION_ID, SCHEMA_VERSION) or v3.execute('PRAGMA user_version').fetchone() != (3,)):
            raise ValueError('Unexpected staging or authoritative schema')
        fields = {code: ecowitt_metric(stage, v3, code, profile, start, end, now)['poll_estimate_replay']
                  for code, profile in FIELDS.items()}
    return {'kind': 'ecowitt_trial_day_v1', 'start_utc': start, 'fields': fields}


def stats(errors, denominator, tolerance):
    absolute = sorted(map(abs, errors))
    return {'reference_minutes': denominator, 'scored': len(errors),
            'coverage': len(errors) / denominator if denominator else None,
            'within_tolerance': sum(value <= tolerance for value in absolute) / len(errors) if errors else None,
            'signed_bias': mean(errors) if errors else None,
            'mean_absolute_error': mean(absolute) if absolute else None,
            'p95_absolute_error': absolute[math.ceil(.95 * len(absolute)) - 1] if absolute else None,
            'max_absolute_error': absolute[-1] if absolute else None}


def scorecard(reports):
    reports = sorted(reports, key=lambda row: row['start_utc'])
    starts = [row['start_utc'] for row in reports]
    if (len(starts) != 7 or any(t % DAY for t in starts)
            or starts != list(range(starts[0], starts[0] + 7 * DAY, DAY))
            or any(row['kind'] != 'ecowitt_trial_day_v1' for row in reports)):
        raise ValueError('Need seven distinct consecutive UTC-day trial reports')
    fields = {}
    for code, profile in FIELDS.items():
        days = [report['fields'][code] for report in reports]
        measured = sum(day['measured_reference_minutes'] for day in days)
        changing = {minute for day in days for minute in day['changing_reference_minutes']}
        errors = {rule: {row['minute_utc']: row['error'] for day in days
                         for row in day['rules'][rule]['minutes'] if row['error'] is not None}
                  for rule in RULES}
        shared = sorted(errors[RULES[0]].keys() & errors[RULES[1]].keys())
        results = {}
        for rule in RULES:
            values = errors[rule]
            overall = stats(list(values.values()), measured, profile[3])
            daily_references = [day['measured_reference_minutes'] for day in days]
            outages = {length: {key: sum(day['rules'][rule]['simulated_outages'][length][key] for day in days)
                                for key in days[0]['rules'][rule]['simulated_outages'][length]}
                       for length in ('1', '5', '30')}
            results[rule] = {
                'overall': overall,
                'changing': stats([values[m] for m in sorted(changing & values.keys())], len(changing), profile[3]),
                'shared': stats([values[m] for m in shared], len(shared), profile[3]),
                'simulated_outages': outages,
                'numerical_screen_passed': (all(daily_references) and bool(overall['scored'])
                                            and overall['coverage'] >= .95 and overall['within_tolerance'] >= .99),
            }
        fields[code] = results
    return {'kind': 'ecowitt_trial_scorecard_v1', 'start_utc': starts[0], 'end_utc': starts[-1] + DAY,
            'fields': fields, 'production_eligible': False,
            'limitations': ['Changing means measured minute-to-minute change of at least half the field tolerance.',
                            'Outage windows do not span day files; representativeness, holdout and independent freshness need review.']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    capture = commands.add_parser('daily')
    capture.add_argument('--staging', type=Path, required=True)
    capture.add_argument('--v3', type=Path, required=True)
    capture.add_argument('--day', type=date.fromisoformat, required=True)
    combine = commands.add_parser('scorecard')
    combine.add_argument('reports', nargs=7, type=Path)
    args = parser.parse_args(argv)
    try:
        result = (daily(args.staging, args.v3, args.day, int(time.time())) if args.command == 'daily'
                  else scorecard([json.loads(path.read_text()) for path in args.reports]))
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Trial report failed: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
