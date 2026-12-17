from hws_multi_source.ecowitt_trial import FIELDS
from hws_multi_source.readiness import APPROVE, INSUFFICIENT, STAGING, build_sheet
from hws_multi_source.shadow import PROFILES
from hws_multi_source.staging_capacity import GIB, MIB, assess


def test_decision_sheet_requires_same_minute_evidence_and_reviews():
    replay = {'poll_estimate_replay': {'rules': {'spread_poll_median': {'minutes': [
        {'minute_utc': 60, 'status': 'missing_raw_and_canonical'},
        {'minute_utc': 120, 'status': 'missing_raw_and_canonical'}]}}},
        'backfill_evidence': {'minutes': [
            {'minute_utc': 60, 'median_estimate_available': True,
             'state': 'sensor_hour_queried_some_rows_recovered'}]}}
    tempest = {'coverage': {'both_sources': 1}, 'both_within_tolerance': 1,
               'gap_classes': {'no_raw_or_canonical_tempest_would_fill': 0}}
    reports = [{'tempest_and_ecowitt': {'ecowitt': dict.fromkeys(FIELDS, replay),
                                       'tempest': dict.fromkeys(PROFILES, tempest)},
                'davis_main': {'tx1': {}, 'tx2': {'speed_mps': {}, 'non_calm_direction_degrees': {}},
                               'tx1_rain_by_utc_day': {}}}]
    screen = {'spread_poll_median': {'overall': {'scored': 100}, 'numerical_screen_passed': True}}
    score = {'ecowitt': {'fields': dict.fromkeys(FIELDS, screen)}}
    code = next(iter(FIELDS))
    review = {code: {'confirmed_exact_missing_minutes': [120], 'representative_holdout': True,
                     'freshness_and_outages_reviewed': True, 'operator_rehearsal_passed': True}}
    result = build_sheet(reports, score, review)['fields'][0]
    assert result['outcome'] == INSUFFICIENT
    assert (result['potential_gap_minutes'], result['history_confirmed_gap_minutes']) == (2, 0)
    review[code]['confirmed_exact_missing_minutes'] = [60]
    assert build_sheet(reports, score, review)['fields'][0]['outcome'] == APPROVE
    screen['spread_poll_median']['numerical_screen_passed'] = False
    assert build_sheet(reports, score, review)['fields'][0]['outcome'] == STAGING


def test_capacity_distinguishes_baseline_growth_and_low_free_space():
    assert assess([(0, 100)], 100, 25 * GIB)['status'] == 'baseline_only'
    assert assess([(0, 100), (86400, 100 + 101 * MIB)], 100, 25 * GIB)['status'] == 'warning'
    assert assess([(0, 100), (86400, 100 + MIB)], 100, 19 * GIB)['status'] == 'warning'
