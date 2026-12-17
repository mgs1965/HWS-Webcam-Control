"""Build a read-only, per-field rollout decision sheet from the saved trial."""

import argparse
import json
from pathlib import Path

from .davis_acceptance import EXPECTED
from .ecowitt_trial import FIELDS
from .shadow import PROFILES

INSUFFICIENT = 'Insufficient evidence'
STAGING = 'Keep in staging'
APPROVE = 'Approve for limited rollout (recommendation only)'
QUERY_CONFIRMED = {'sensor_hour_queried_some_rows_recovered',
                   'core_sensor_hour_queried_zero_rows_inserted'}


def build_sheet(reports, scorecard, reviews):
    rows = []
    for code, (metric, unit, _, tolerance) in FIELDS.items():
        candidates = set()
        queried = set()
        for day in reports:
            data = day['tempest_and_ecowitt']['ecowitt'][code]
            candidates.update(row['minute_utc'] for row in
                              data['poll_estimate_replay']['rules']['spread_poll_median']['minutes']
                              if row['status'] == 'missing_raw_and_canonical')
            queried.update(row['minute_utc'] for row in data['backfill_evidence']['minutes']
                           if row['median_estimate_available'] and row['state'] in QUERY_CONFIRMED)
        review = reviews.get(code, {})
        confirmed = candidates & queried & set(review.get('confirmed_exact_missing_minutes', ()))
        screen = (scorecard['ecowitt']['fields'][code]['spread_poll_median'] if scorecard else None)
        quality = screen['overall'] if screen else None
        outcome = INSUFFICIENT
        if screen and quality['scored']:
            if not screen['numerical_screen_passed']:
                outcome = STAGING
            elif (confirmed and all(review.get(check) is True for check in
                                    ('representative_holdout', 'freshness_and_outages_reviewed',
                                     'operator_rehearsal_passed'))):
                outcome = APPROVE
        rows.append({'source': 'Ecowitt', 'field': code, 'metric': metric, 'unit': unit,
                     'outcome': outcome, 'quality': quality, 'tolerance': tolerance,
                     'minimum_coverage': .95, 'minimum_within_tolerance': .99,
                     'potential_gap_minutes': len(candidates),
                     'history_confirmed_gap_minutes': len(confirmed),
                     'unreviewed_candidates_with_backfill_evidence': len((candidates & queried) - confirmed),
                     'abstain': ['Existing row (including NULL)', 'Pending live raw or unconfirmed backfill',
                                 'No exact-minute missing history evidence', 'Known stale or insufficient polls']})
    for code in PROFILES:
        samples = [day['tempest_and_ecowitt']['tempest'][code] for day in reports]
        rows.append({'source': 'Tempest', 'field': code, 'outcome': STAGING,
                     'paired': sum(row['coverage']['both_sources'] for row in samples),
                     'within_tolerance': sum(row['both_within_tolerance'] for row in samples),
                     'potential_gap_minutes': sum(row['gap_classes']['no_raw_or_canonical_tempest_would_fill']
                                                  for row in samples),
                     'history_confirmed_gap_minutes': None,
                     'abstain': ['Field-specific rollout gate not approved', 'Unknown source or observation time',
                                 'Existing row or unconfirmed backfill']})
    probes = (scorecard or {}).get('davis_probes', {})
    main = ('th0temp', 'th0hum', 'sol0rad', 'uv0index', 'wind0wind', 'wind0dir', 'rain0total')
    for code in (*[entry[0] for entry in EXPECTED.values()], *main):
        samples = []
        for day in reports:
            data = day['davis_main']
            if code in data['tx1']:
                samples.append(data['tx1'][code])
            elif code in ('wind0wind', 'wind0dir'):
                samples.append(data['tx2']['speed_mps' if code == 'wind0wind' else 'non_calm_direction_degrees'])
            elif code == 'rain0total':
                samples.append(data['tx1_rain_by_utc_day'])
        rows.append({'source': 'Davis', 'field': code, 'outcome': STAGING,
                     'quality': probes.get(code), 'daily_comparisons': samples,
                     'history_confirmed_gap_minutes': None,
                     'abstain': ['Computed CRC unconfirmed or raw decoder not field-validated',
                                 'Reception time is not a measurement timestamp']})
    inventory = [{'source': 'Staging inventory', 'field': row['field'], 'days_seen': row['days_seen'],
                  'outcome': STAGING, 'basis': 'Inventory only; see mapped field rows for comparisons'}
                 for row in (scorecard or {}).get('all_staged_fields', ())]
    return {'days_available': len(reports), 'production_authorized': False, 'fields': rows,
            'staging_inventory': inventory,
            'other_channels': 'Keep in staging; no field-specific fallback rule approved.',
            'notes': ['A history-confirmed count of zero means none were evidenced, not that none exist.',
                      'Recheck live, canonical and backfill evidence before any future write.']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reports', type=Path)
    parser.add_argument('--review', type=Path, help='Optional explicit evidence and review gates per field')
    args = parser.parse_args(argv)
    reports = [json.loads(path.read_text()) for path in sorted(args.reports.glob('2026-12-??.json'))]
    scorecard = args.reports / 'scorecard.json'
    sheet = build_sheet(reports, json.loads(scorecard.read_text()) if scorecard.exists() else None,
                        json.loads(args.review.read_text()) if args.review else {})
    print(json.dumps(sheet, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
