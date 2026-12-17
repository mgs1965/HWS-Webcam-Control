import json
import sqlite3
from contextlib import closing

import pytest

from hws_multi_source.davis_baseline import baseline
from hws_multi_source.ecowitt import parse_poll
from hws_multi_source.ecowitt_trial import DAY, FIELDS, scorecard
from hws_multi_source.fallback_policy import review_estimate
from hws_multi_source.meteobridge_history import HistoryCheck
from hws_multi_source.pilot_report import ecowitt_replay

START = 1_800_000_000


def test_scorecard_uses_measured_denominator_and_shared_minutes():
    reports = []
    for day in range(7):
        t = START // DAY * DAY + day * DAY
        fields = {
            code: ecowitt_replay([(t + i, 10) for i in (12, 22, 32, 42, 52)], {t: 9.9},
                                 {}, t, t + DAY, profile[3])
            for code, profile in FIELDS.items()
        }
        reports.append({'kind': 'ecowitt_trial_day_v1', 'start_utc': t, 'fields': fields})
    result = scorecard(reports[::-1])
    air = result['fields']['th1!0temp']
    assert air['spread_poll_median']['overall']['coverage'] == 1
    assert air['spread_poll_median']['overall']['signed_bias'] == pytest.approx(.1)
    assert air['spread_poll_median']['numerical_screen_passed']
    assert air['minute_start_poll']['overall']['coverage'] == 0
    assert air['spread_poll_median']['shared']['scored'] == 0
    assert not result['production_eligible']
    with pytest.raises(ValueError, match='distinct consecutive'):
        scorecard(reports[:-1] + reports[:1])


@pytest.fixture
def gates():
    return dict(enabled=True, existing_row=False, pending_raw=False, backfill_eligible=True,
                sensor_hour_queried=True, history=HistoryCheck('review_gap', 'explicit_missing_value'),
                independently_fresh=True)


@pytest.mark.parametrize(('change', 'reason'), [
    ({'enabled': False}, 'disabled'),
    ({'existing_row': True}, 'preserve_existing'),
    ({'pending_raw': True}, 'live_raw_pending_or_unknown'),
    ({'backfill_eligible': False}, 'backfill_not_yet_eligible'),
    ({'sensor_hour_queried': None}, 'backfill_query_unconfirmed'),
    ({'history': HistoryCheck('defer_to_backfill', 'usable_value', 12)}, 'history_not_confirmed_missing'),
    ({'history': HistoryCheck('leave_untouched', 'history_request_failed')}, 'history_not_confirmed_missing'),
])
def test_fallback_gates_abstain(change, reason, gates):
    assert review_estimate(START, range(START, START + 60, 10), **(gates | change)) == reason


def test_frozen_and_steady_weather_are_indistinguishable_without_freshness_evidence(gates):
    payload = json.dumps({'common_list': [{'id': '0x02', 'val': '12 °C'}]}).encode()
    for scenario in ('frozen_gateway', 'steady_weather'):
        polls = [parse_poll(payload, scenario, t) for t in range(START, START + 60, 10)]
        assert all(p.measurements[0].observed_utc is None for p in polls)
        times = [p.received_utc for p in polls]
        assert review_estimate(START, times, **(gates | {'independently_fresh': None})) == 'freshness_unverified'
        assert review_estimate(START, times[:2], **gates) == 'insufficient_poll_coverage'
        after = [parse_poll(payload, scenario, t + 60).received_utc for t in times]
        assert review_estimate(START + 60, after, **gates) == 'review_only'


def test_davis_baseline_separates_moved_and_control_probes(tmp_path):
    path = tmp_path / 'fixture.db'
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            PRAGMA user_version=3;
            CREATE TABLE sensor(id,station_id,code,measurement,unit);
            INSERT INTO sensor VALUES (1,0,'th10temp','soil_temperature','degC'),
                                      (2,0,'th11temp','greenhouse_temperature','degC');
            CREATE TABLE hws_direct_raw_sample(sensor_id, source_epoch, value);
        """)
        db.executemany('INSERT INTO hws_direct_raw_sample VALUES(?,?,?)',
                       [(1, START - 1, 12), (1, START + 1, 12), (2, START - 1, 12), (2, START + 1, 17)])
    report = baseline(path, START, 1, START + 60)
    assert report['series']['th10temp']['delta_c'] == 0
    assert report['series']['th11temp']['delta_c'] == 5
    assert not report['rf_integrity_verified']
