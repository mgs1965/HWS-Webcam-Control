import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hws_multi_source.ecowitt import parse_poll
from hws_multi_source.selection import Policy
from hws_multi_source.fallback_policy import review_estimate
from hws_multi_source.meteobridge_history import HistoryCheck, check_minute
from hws_multi_source.pilot_report import backfill_evidence, ecowitt_metric, ecowitt_replay, tempest_summary
from hws_multi_source.rehearsal import (
    ARCHIVE_SOURCE, ESTIMATE_SOURCE, HISTORY_SOURCE, GapEvidence, rehearse_ecowitt_archive,
    rehearse_ecowitt_estimate, rehearse_meteobridge_correction, rehearse_staged_ecowitt, rehearse_tempest,
)
from hws_multi_source.shadow import Crosswalk, Rule, ShadowError, compare_window, load_rules
from hws_multi_source.staging import Measurement, Reception, Staging
from meteobridge.tools.sqlite_weather_json_publisher_v1_2 import connect_ro, latest_values, sensor_ids
from meteobridge.tools.weather_collector_v3_3 import FLAG_LIVE_MINUTE, ensure_tables, finalize, stage

START = 1700000040
END = START + 180
CODE = 'th2!0temp'
HUB = 'HB-00000001'
DEVICE = 'ST-00000001'
SID = 44


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc)


def gap(code=CODE, minute=START):
    return GapEvidence(code, minute, True, HistoryCheck('review_gap', 'explicit_missing_value'))


@pytest.fixture
def v3(tmp_path):
    path = tmp_path / 'fixture-v3.db'
    export = Path(__file__).parent / 'docs/operations/phase-c-20261205T154255Z/schema.sql'
    with closing(sqlite3.connect(path)) as db, db:
        # The read-only schema export lists indexes before the tables they reference.
        statement, indexes = '', []
        for line in export.read_text().splitlines(keepends=True):
            if line.startswith('--') and not statement.strip():
                continue
            statement += line
            if sqlite3.complete_statement(statement):
                if statement.lstrip().startswith('CREATE INDEX'):
                    indexes.append(statement)
                else:
                    db.execute(statement)
                statement = ''
        for index in indexes:
            db.execute(index)
        db.executescript("""
            PRAGMA user_version=3;
            INSERT INTO weather_station(id, code, name) VALUES (2, 'tempest', 'Tempest');
            INSERT INTO sensor(id, station_id, code, measurement, unit)
                VALUES (44, 2, 'th2!0temp', 'air_temperature', 'degC');
            INSERT INTO source_system(id, code) VALUES (3, 'METEOBRIDGE_LIVE');
        """)
        db.execute(
            'INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,NULL)',
            (START + 60, SID),
        )
        ensure_tables(db)
    return path


@pytest.fixture
def staging(tmp_path):
    store = Staging(tmp_path / 'staging.db')
    store.initialise()
    return store


@pytest.fixture
def rule():
    return Rule(CODE, 'fixture:tempest-outdoor', Policy(('tempest', 'meteobridge'), 180, .5),
                Crosswalk(HUB, DEVICE, START, END, 'fixture same instrument'))


def direct(store, minute, value, *, observed=None, received=None, message='obs_st', unit='degC'):
    observed = minute + 25 if observed is None else observed
    received = observed + 2 if received is None else received
    return store.record(Reception(
        2, HUB, received, message, b'fixture packet',
        (Measurement(DEVICE, 'air_temperature', unit, value, observed),),
    ))[0]


def mb(path, minute, offset, value, collected=None):
    observed = minute + offset
    stage(path, [(2, CODE, observed, value, 0, '')], {(2, CODE): SID},
          stamp(observed + 3 if collected is None else collected))


def test_uses_existing_v3_aggregation_and_preserves_every_stored_row(v3, staging, rule):
    mb(v3, START, 10, 10)
    mb(v3, START, 40, 12)
    finalize(v3, 3, {SID: CODE}, stamp(END + 60), 1, 7)
    ref = direct(staging, START, 11.2)
    direct(staging, START + 60, 12)
    direct(staging, START + 120, 13)
    before = v3.read_bytes(), staging.path.read_bytes()
    report = compare_window(v3, staging, rule, START, END, END + 60)
    again = compare_window(v3, staging, rule, START, END, END + 90)
    assert again == report
    assert (v3.read_bytes(), staging.path.read_bytes()) == before
    first, null, gap = report['minutes']
    candidate = first['candidates']['meteobridge']
    assert first['canonical']['value'] == candidate['value'] == 11
    assert first['canonical']['quality_flags'] == candidate['quality_flags'] == FLAG_LIVE_MINUTE
    assert (candidate['min_value'], candidate['max_timestamp_utc']) == (10, START + 40)
    assert first['candidates']['tempest']['sample_refs'] == [f'staging:{ref}:0']
    assert first['selected'] == 'tempest' and first['canonical_status'] == 'existing_preserved'
    assert first['selected_minus_canonical'] == pytest.approx(.2)
    assert first['candidate_minus_canonical'] == pytest.approx({'meteobridge': 0, 'tempest': .2})
    assert null['canonical']['value'] is None and null['canonical_status'] == 'existing_preserved'
    assert gap['canonical'] is None and gap['canonical_status'] == 'would_fill'


def test_pilot_report_distinguishes_pending_raw_from_true_gap(v3, staging, rule, monkeypatch):
    monkeypatch.setattr('hws_multi_source.pilot_report.PROFILES',
                        {CODE: ('air_temperature', 'degC', 'degC', .5)})
    mb(v3, START, 20, 12, collected=START + 121)
    for minute in range(START, END, 60):
        direct(staging, minute, 13)
    summary = tempest_summary(v3, staging, rule.direct, START, END, END + 180)[CODE]
    assert summary['gap_classes'] == {
        'canonical_missing_pending_finalization': 1,
        'tempest_selected_but_meteobridge_raw_present': 1,
        'no_raw_or_canonical_tempest_would_fill': 1,
        'no_raw_tempest_existing_canonical_preserved': 1,
    }


def test_ecowitt_matching_is_diagnostic_only(v3, staging):
    code = 'th1!0temp'
    with closing(sqlite3.connect(v3)) as db, db:
        db.execute("INSERT INTO weather_station(id,code,name) VALUES(1,'ecowitt','Ecowitt')")
        db.execute("INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(45,1,?,'air_temperature','degC')",
                   (code,))
    for offset in (20, 100):
        stage(v3, [(1, code, START + offset, 10, 0, '')], {(1, code): 45}, stamp(START + offset + 2))
    finalize(v3, 3, {45: code}, stamp(END + 60), 1, 7)
    for offset in (4, 24, 140):
        staging.record(Reception(1, 'gw', START + offset, 'get_livedata_info', b'fixture',
                                 (Measurement('outdoor', 'air_temperature', 'F', 50),)))
    with closing(sqlite3.connect(staging.path)) as s, closing(sqlite3.connect(v3)) as db:
        result = ecowitt_metric(s, db, code, ('air_temperature', 'degC', 'degC', .5), START, END,
                                END + 180)
    assert result['within_tolerance'] == result['unmatched_meteobridge'] == 1
    assert result['unmatched_direct_polls'] == 2
    assert result['max_absolute_collection_offset_seconds'] == 2
    assert result['poll_minutes_without_raw_or_canonical_ineligible'] == 1
    replay = result['poll_estimate_replay']['rules']['minute_start_poll']
    assert replay['scored'] == replay['within_tolerance'] == 1
    assert replay['minutes'][0]['poll_received_utc'] == [START + 4]


def test_ecowitt_replay_compares_rules_and_preserves_existing_unscored_rows():
    polls = [(START + offset, value) for offset, value in (
        (0, 18), (10, 12), (20, 12), (30, 12), (40, 12), (50, 12),
        (60, 12), (60, 12), (61, 12), (62, 12),
        (120, 12), (120, 18), (125, 12), (180, 12),
    )]
    report = ecowitt_replay(polls, {START: 12, START + 60: None}, {START + 120: True},
                            START, START + 240, .5)
    early = report['rules']['minute_start_poll']
    spread = report['rules']['spread_poll_median']
    assert early['outside_tolerance'] == early['existing_unscored'] == 1
    assert early['raw_present_without_canonical'] == early['missing_raw_and_canonical'] == 1
    assert spread['eligible_minutes'] == spread['within_tolerance'] == 1
    assert spread['minutes'][0]['poll_received_utc'] == list(range(START, START + 60, 10))
    assert report['shared_scored_minutes'] == 1
    assert report['shared_mean_absolute_error'] == {'minute_start_poll': 6, 'spread_poll_median': 0}


def test_backfill_evidence_distinguishes_hour_outcomes_without_authorizing_fill():
    start = START // 3600 * 3600
    end = start + 4 * 3600
    now = end + 1
    replay = {'rules': {'spread_poll_median': {'minutes': [{'minute_utc': start}]}}}
    with closing(sqlite3.connect(':memory:')) as db:
        def state(code, minute=start, raw=None):
            result = backfill_evidence(db, 1, code, {minute + 60: None}, raw or {}, replay,
                                       minute, minute + 120, now)
            row, = result['minutes']
            assert result['mode'] == 'evidence_only_no_promotion'
            return row

        assert state('th1!0temp')['state'] == 'attempt_ledger_unavailable'
        db.execute('CREATE TABLE hws_backfill_hour_attempt(sensor_id, hour_utc, attempted_at, rows_inserted)')
        assert state('th1!0temp')['state'] == 'no_recorded_attempt'
        assert state('th1!0temp', start + 3600)['state'] == 'not_yet_eligible'
        db.execute('INSERT INTO hws_backfill_hour_attempt VALUES(1,?,?,0)', (start, end))
        core = state('th1!0temp')
        assert core['state'] == 'core_sensor_hour_queried_zero_rows_inserted'
        assert core['median_estimate_available']
        assert state('th1!0hum')['state'] == 'zero_rows_inserted_query_or_offline_skip'
        assert state('th1!0hum', raw={start: True})['state'] == 'raw_pending_finalization'
        db.execute('UPDATE hws_backfill_hour_attempt SET rows_inserted=3')
        assert state('th1!0hum')['state'] == 'sensor_hour_queried_some_rows_recovered'


def test_ecowitt_outage_replay_requires_contiguous_measured_reference_and_counts_lost_polls():
    end = START + 32 * 60
    canonical = dict.fromkeys(range(START, end, 60), 12)
    canonical[START + 30 * 60] = None
    polls = [(minute + offset, 13 if minute == START else 12)
             for minute in canonical if minute != START + 29 * 60 for offset in range(0, 60, 10)]
    median = ecowitt_replay(polls, canonical, {}, START, end, .5)['rules']['spread_poll_median']
    outage = median['simulated_outages']['30']
    assert outage == {'scored_windows': 1, 'fully_covered': 0, 'fully_within_tolerance': 0,
                      'estimate_minutes': 29, 'within_tolerance_minutes': 28}
    assert median['simulated_outages']['5']['fully_within_tolerance'] == 24


def test_disagreement_and_duplicate_conflict_fall_back_to_meteobridge(v3, staging, rule):
    mb(v3, START, 10, 11)
    mb(v3, START + 60, 10, 12)
    finalize(v3, 3, {SID: CODE}, stamp(END + 60), 1, 7)
    direct(staging, START, 15)
    direct(staging, START, 15)
    direct(staging, START + 60, 12)
    direct(staging, START + 60, 13)
    direct(staging, START + 120, 13, message='rapid_wind')
    report = compare_window(v3, staging, rule, START, END, END + 60)
    first, second, third = report['minutes']
    assert first['selected'] == second['selected'] == 'meteobridge'
    assert first['disagreements'] == [{'sources': ['tempest', 'meteobridge'], 'difference': 4}]
    assert first['selected_minus_canonical'] == 0
    assert first['candidate_minus_canonical'] == {'meteobridge': 0, 'tempest': 4}
    assert third['selected'] is None
    assert report['excluded_samples'] == {
        'duplicate_tempest_sample': 1, 'conflicting_tempest_minute': 1,
        'incompatible_tempest_semantics_or_unit': 1,
    }


def test_replay_does_not_use_late_data_or_mismatched_crosswalk(v3, staging, rule):
    mb(v3, START, 40, 11, collected=START + 39)
    mb(v3, START, 20, 10, collected=START + 121)
    direct(staging, START, 13, received=START + 121)
    direct(staging, START + 120, 13)
    limited = replace(rule, direct=replace(rule.direct, valid_to_utc=END - 1))
    report = compare_window(v3, staging, limited, START, END, END + 60)
    assert report['coverage']['selected'] == 0
    assert report['excluded_samples'] == {
        'meteobridge_cycle_started_before_observation': 1, 'late_meteobridge_sample': 1,
        'tempest_sample_outside_cutoff': 1, 'outside_crosswalk': 1,
    }


def test_missing_staging_falls_back_without_creating_database(v3, tmp_path, rule):
    mb(v3, START, 20, 11)
    path = tmp_path / 'missing.db'
    report = compare_window(v3, Staging(path), rule, START, END, END + 60)
    assert not path.exists()
    assert report['tempest_status'] == 'unavailable:SQLITE_CANTOPEN'
    assert report['coverage']['selected_meteobridge'] == 1
    assert compare_window(v3, None, rule, START, END, END + 60)['tempest_status'] == 'not_supplied'


def test_fails_closed_for_wrong_v3_schema_or_incomplete_window(v3, rule):
    with pytest.raises(ShadowError, match='completed'):
        compare_window(v3, None, rule, START, END, END)
    with closing(sqlite3.connect(v3)) as db, db:
        db.execute("UPDATE sensor SET unit='degF'")
    with pytest.raises(ShadowError, match='mismatch'):
        compare_window(v3, None, rule, START, END, END + 60)


def test_loads_time_bounded_crosswalk_and_explicit_priority(tmp_path, rule):
    config = tmp_path / 'shadow.toml'
    config.write_text(f"""
[[sensor]]
code = "{CODE}"
physical_sensor = "{rule.physical_sensor}"
prefer_direct = true
[sensor.direct]
hub = "{HUB}"
device = "{DEVICE}"
valid_from_utc = {START}
valid_to_utc = {END}
evidence = "fixture same instrument"
""")
    assert load_rules(config) == [rule]


def clone_into(v3, destination):
    with closing(sqlite3.connect(f'{v3.as_uri()}?mode=ro', uri=True)) as source:
        source.backup(destination)


def test_rehearsal_preserves_history_and_provenance_on_replay(v3, staging, rule, tmp_path):
    mb(v3, START, 10, 10)
    finalize(v3, 3, {SID: CODE}, stamp(END + 60), 1, 7)
    direct(staging, START, 11)
    direct(staging, START + 60, 12)
    first = direct(staging, START + 120, 13)
    second = direct(staging, START + 120, 15, observed=START + 160)
    report = compare_window(v3, staging, rule, START, END, END + 60)
    before = v3.read_bytes(), staging.path.read_bytes()
    later_fixture = tmp_path / 'later-meteobridge.db'
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        history = db.execute('SELECT * FROM sensor_observation ORDER BY timestamp_utc').fetchall()
        evidence = {t: gap(minute=t) for t in range(START, END, 60)}
        assert rehearse_tempest(db, report, 'fixture-capture', evidence=evidence) == 1
        assert rehearse_tempest(db, report, 'fixture-capture', evidence=evidence) == 0
        rows = db.execute('SELECT * FROM sensor_observation ORDER BY timestamp_utc').fetchall()
        assert rows[:2] == history
        assert rows[2][:8] == (START + 120, SID, 14, 13, 15, START + 145, START + 160, 1)
        assert rows[2][-1] == 0
        source, path, message, rows_read, rows_inserted = db.execute(
            """SELECT s.code,b.source_path,b.message,b.rows_read,b.rows_inserted
               FROM import_batch b JOIN source_system s ON s.id=b.source_system_id
               WHERE b.id=?""", (rows[2][-2],),
        ).fetchone()
        assert (source, path, rows_read, rows_inserted) == ('TEMPEST_LIVE', 'staging:tempest:fixture-capture', 2, 1)
        details = json.loads(message)
        assert details['sample_refs'] == [f'staging:{first}:0', f'staging:{second}:0']
        assert (details['observed_utc'], details['received_utc']) == (START + 160, START + 162)
        assert db.execute('SELECT COUNT(*) FROM import_batch').fetchone() == (2,)
        with closing(sqlite3.connect(later_fixture)) as destination:
            db.backup(destination)
    assert (v3.read_bytes(), staging.path.read_bytes()) == before

    mb(later_fixture, START + 120, 30, 18)
    assert finalize(later_fixture, 3, {SID: CODE}, stamp(END + 60), 1, 7) == (0, 1, 1, 1)
    with closing(connect_ro(later_fixture)) as db:
        assert db.execute('SELECT * FROM sensor_observation ORDER BY timestamp_utc').fetchall() == rows
        ids, _ = sensor_ids(db, {'temperature': (2, CODE)})
        assert latest_values(db, ids, END, 300) == ({'temperature': 14}, START + 120)


def test_rehearsal_checks_for_rows_created_after_shadow_selection(v3, staging, rule):
    direct(staging, START, 11)
    report = compare_window(v3, staging, rule, START, END, END + 60)
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        with db:
            db.execute('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,NULL)',
                       (START, SID))
        assert rehearse_tempest(db, report, 'fixture-capture', evidence={START: gap()}) == 0
        assert db.execute('SELECT value FROM sensor_observation WHERE timestamp_utc=?', (START,)).fetchone() == (None,)
        assert db.execute('SELECT COUNT(*) FROM import_batch').fetchone() == (0,)


def test_rehearsal_rolls_back_rows_and_provenance_on_insert_failure(v3, staging, rule):
    direct(staging, START, 11)
    direct(staging, START + 120, 13)
    report = compare_window(v3, staging, rule, START, END, END + 60)
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        db.execute(f"""CREATE TRIGGER reject_later BEFORE INSERT ON sensor_observation
                       WHEN NEW.timestamp_utc={START + 120}
                       BEGIN SELECT RAISE(ABORT, 'fixture insert failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match='fixture insert failure'):
            rehearse_tempest(db, report, 'fixture-capture',
                             evidence={t: gap(minute=t) for t in (START, START + 120)})
        assert db.execute('SELECT timestamp_utc,value FROM sensor_observation').fetchall() == [(START + 60, None)]
        assert db.execute('SELECT COUNT(*) FROM import_batch').fetchone() == (0,)
        assert db.execute('SELECT code FROM source_system').fetchall() == [('METEOBRIDGE_LIVE',)]


def test_rehearsal_refuses_disk_backed_or_attached_databases(v3):
    before = v3.read_bytes()
    with closing(sqlite3.connect(v3)) as db:
        with pytest.raises(ValueError, match='memory-only fixture'):
            rehearse_tempest(db, {}, 'fixture-capture', evidence={})
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('ATTACH DATABASE ? AS fixture', (str(v3),))
        with pytest.raises(ValueError, match='without attached'):
            rehearse_tempest(db, {}, 'fixture-capture', evidence={})
    assert v3.read_bytes() == before


def test_tempest_fallback_waits_for_backfill_and_yields_to_same_station_raw(v3, staging, rule):
    direct(staging, START, 11)
    direct(staging, START + 120, 12)
    report = compare_window(v3, staging, rule, START, END, END + 60)
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        for proof in (replace(gap(), normal_backfill_finished=False),
                      replace(gap(), history=HistoryCheck('defer_to_backfill', 'usable_value', 14)),
                      gap('th1!0temp')):
            assert rehearse_tempest(db, report, 'fixture', evidence={START: proof}) == 0
        assert rehearse_tempest(db, report, 'fixture', evidence={START: gap()}) == 1
        assert not rehearse_meteobridge_correction(db, CODE, START)
        original = db.execute('SELECT import_batch_id FROM sensor_observation WHERE timestamp_utc=? AND sensor_id=?',
                              (START, SID)).fetchone()[0]
        with db:
            db.executemany(
                'INSERT INTO hws_direct_raw_sample(sensor_id,source_epoch,value,quality_flags,collected_at_utc)'
                ' VALUES(?,?,?,?,?)',
                [(SID, START + offset, value, 0, stamp(END).isoformat())
                 for offset, value in ((10, 15), (30, 17), (130, 23))],
            )
        assert rehearse_tempest(db, report, 'fixture', evidence={START + 120: gap(minute=START + 120)}) == 0
        assert rehearse_meteobridge_correction(db, CODE, START)
        assert not rehearse_meteobridge_correction(db, CODE, START)
        rows = db.execute('SELECT timestamp_utc,value,min_value,max_value FROM sensor_observation ORDER BY 1').fetchall()
        assert rows == [(START, 16, 15, 17), (START + 60, None, None, None)]
        audit = db.execute('SELECT message FROM import_batch ORDER BY id').fetchall()
        assert len(audit) == 2
        assert json.loads(audit[0][0])['method'] == 'tempest_gap_fill'
        assert json.loads(audit[1][0])['superseded_batch_id'] == original


def test_ecowitt_sd_fallback_requires_confirmed_fresh_snapshot_and_yields_to_meteobridge(v3):
    code, sid = 'th1!0temp', 45
    with closing(sqlite3.connect(v3)) as db:
        with pytest.raises(ValueError, match='memory-only'):
            rehearse_ecowitt_archive(db, code, START, START + 44, 11, 'test.csv',
                                     evidence=gap(code), independently_fresh=True)
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        with db:
            db.execute("INSERT INTO weather_station(id,code,name) VALUES(1,'ecowitt','Ecowitt')")
            db.execute("INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(45,1,?,'air_temperature','degC')",
                       (code,))
            db.execute('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,NULL)',
                       (START + 60, sid))
        def archive(*, proof=gap(code), fresh=True, minute=START, timestamp=START + 44):
            return rehearse_ecowitt_archive(db, code, minute, timestamp, 11, 'test.csv',
                                            evidence=proof, independently_fresh=fresh)

        assert not archive(fresh=False)
        assert not archive(proof=gap())
        assert not archive(minute=START + 60, timestamp=START + 104, proof=gap(code, START + 60))
        with pytest.raises(ValueError, match='same-minute'):
            archive(timestamp=START - 16)
        assert archive()
        assert not archive()
        assert not rehearse_meteobridge_correction(db, code, START)
        with db:
            db.executemany(
                'INSERT INTO hws_direct_raw_sample(sensor_id,source_epoch,value,quality_flags,collected_at_utc)'
                ' VALUES(?,?,?,?,?)',
                [(SID, START + 10, 18, 0, stamp(END).isoformat()),
                 (sid, START + 10, 12, 0, stamp(END).isoformat())],
            )
        before = db.execute('SELECT * FROM sensor_observation WHERE sensor_id=? AND timestamp_utc=?',
                            (sid, START)).fetchone()
        assert before[:8] == (START, sid, 11, None, None, None, None, 1)
        assert not rehearse_meteobridge_correction(db, CODE, START)
        assert rehearse_meteobridge_correction(db, code, START)
        assert not rehearse_meteobridge_correction(db, code, START)
        assert db.execute('SELECT value FROM sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc',
                          (sid,)).fetchall() == [(12,), (None,)]
        batches = db.execute('SELECT s.code,b.message FROM import_batch b JOIN source_system s'
                             ' ON s.id=b.source_system_id ORDER BY b.id').fetchall()
        assert [r[0] for r in batches] == [ARCHIVE_SOURCE, 'METEOBRIDGE_LIVE']
        provenance = json.loads(batches[0][1])
        assert provenance['archive_utc'] == START + 44
        assert provenance['time_basis'] == 'gateway_archive_snapshot'
        assert json.loads(batches[1][1])['superseded_batch_id'] == before[8]

        minute = START + 120
        assert archive(minute=minute, timestamp=minute + 44, proof=gap(code, minute))
        assert not rehearse_meteobridge_correction(db, code, minute, fetch_history=lambda *_: 'No history')

        def late_history(selector, hour):
            assert (selector, hour) == (code, minute // 3600 * 3600)
            clock = stamp(minute).strftime('%H:%M')
            return f"edit('{code}','{clock}',{minute},'',0,'val',13500,13000,14000,1)"

        assert rehearse_meteobridge_correction(db, code, minute, fetch_history=late_history)
        assert not rehearse_meteobridge_correction(db, code, minute, fetch_history=late_history)
        history_row = db.execute(
            """SELECT o.value,o.min_value,o.max_value,o.min_timestamp_utc,o.max_timestamp_utc,s.code
               FROM sensor_observation o JOIN import_batch b ON o.import_batch_id=b.id
               JOIN source_system s ON s.id=b.source_system_id
               WHERE o.sensor_id=? AND o.timestamp_utc=?""", (sid, minute),
        ).fetchone()
        assert history_row == (13.5, 13, 14, None, None, HISTORY_SOURCE)


@pytest.mark.parametrize(('code', 'metric', 'unit', 'group', 'key', 'wire_unit', 'base'), [
    ('th1!0temp', 'air_temperature', 'degC', 'common_list', '0x02', 'C', 13),
    ('th1!0hum', 'relative_humidity', 'percent', 'common_list', '0x07', '%', 68),
    ('thb1!0press', 'station_pressure', 'hPa', 'wh25', 'abs', 'hPa', 1002),
])
def test_ecowitt_accepts_verified_staging_when_history_confirms_absence(
        v3, staging, code, metric, unit, group, key, wire_unit, base):
    for offset, delta in zip(range(0, 60, 10), (-1, -1, 0, 0, 1, 2)):
        for receiver, observed in (('gw3000', base + delta), ('other', base + 10)):
            reading = f'{observed} {wire_unit}'
            entry = {key: reading} if group == 'wh25' else {'id': key, 'val': reading}
            payload = json.dumps({group: [entry]}).encode()
            staging.record(parse_poll(payload, receiver, START + offset))
    before = staging.path.read_bytes(), v3.read_bytes()
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        with db:
            db.execute("INSERT INTO weather_station(id,code,name) VALUES(1,'ecowitt','Ecowitt')")
            db.execute("INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(45,1,?,?,?)",
                       (code, metric, unit))

        def replay(receiver='gw3000', **args):
            return rehearse_staged_ecowitt(db, staging.path, receiver, code, START, 'test',
                                           **({'evidence': gap(code)} | args))

        assert not replay('absent')
        assert not replay(independently_fresh=False)
        assert not replay(evidence=replace(gap(code), normal_backfill_finished=False))
        assert not replay(evidence=replace(gap(code), history=HistoryCheck('defer_to_backfill', 'usable_value', base + 1)))
        with db:
            db.execute("INSERT INTO hws_direct_raw_sample VALUES(45,?,?,0,?,0)",
                       (START + 10, base + 1, stamp(END).isoformat()))
        assert not replay()
        with db:
            db.execute('DELETE FROM hws_direct_raw_sample WHERE sensor_id=45')
        assert replay()
        assert not replay()
        row = db.execute('SELECT value,min_timestamp_utc,max_timestamp_utc FROM sensor_observation WHERE sensor_id=45')
        assert row.fetchall() == [(base, None, None)]
        details = json.loads(db.execute('SELECT message FROM import_batch').fetchone()[0])
        assert details['receiver_id'] == 'gw3000'
        assert len(details['sample_refs']) == 6 and details['independent_freshness'] is None
        assert details['time_basis'] == 'gateway_poll_reception'
        with db:
            db.execute("INSERT INTO hws_direct_raw_sample VALUES(45,?,?,0,?,0)",
                       (START + 10, base + 1, stamp(END).isoformat()))
        assert rehearse_meteobridge_correction(db, code, START)
        assert not rehearse_meteobridge_correction(db, code, START)
        assert db.execute('SELECT value FROM sensor_observation WHERE sensor_id=45').fetchone() == (base + 1,)
    assert (staging.path.read_bytes(), v3.read_bytes()) == before


def test_ecowitt_rehearsal_preserves_rows_and_audits_late_correction(v3):
    from meteobridge.tools.finalise_daily_summary import SENSORS, build_daily_summary, scalar_statistics, sensor_catalogue
    from meteobridge.tools.sqlite_weather_json_publisher_v1_2 import compare_data

    code, sid = 'th1!0temp', 45
    polls = [(START + offset, value) for offset, value in zip(range(0, 60, 10), (12, 13, 13, 13, 14, 15))]
    with closing(sqlite3.connect(v3)) as db:
        with pytest.raises(ValueError, match='memory-only'):
            rehearse_ecowitt_estimate(db, code, START, polls, 'fixture')
        with pytest.raises(ValueError, match='memory-only'):
            rehearse_meteobridge_correction(db, code, START)
    # Ensure the collector's real raw-table schema exists before cloning.
    mb(v3, START, 5, 12)
    before = v3.read_bytes()
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        with db:
            db.execute("INSERT INTO weather_station(id,code,name) VALUES(1,'ecowitt','Ecowitt')")
            db.execute("INSERT INTO weather_station(id,code,name) VALUES(0,'davis','Davis')")
            db.execute("INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(45,1,?,'air_temperature','degC')",
                       (code,))
            db.executemany('INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(?,?,?, ?,?)',
                           [(i, station, sensor_code, name, 'fixture')
                            for i, (name, (station, sensor_code)) in enumerate(SENSORS.items(), 100)])
            db.execute('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,?)',
                       (START, 100, 8))
            db.executemany('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,?)',
                           [(START + 60, sid, None), (START + 120, sid, 16)])
        for minute in (START + 60, START + 120):
            assert not rehearse_ecowitt_estimate(db, code, minute,
                                               [(minute + t - START, v) for t, v in polls], 'fixture')
        clock = stamp(START).strftime('%H:%M')
        history = check_minute(code, START, lambda *_: (
            f"edit('{code}','{clock}',{START},'',0,'val',-999999,-999999,-999999,1)"
        ))
        gates = dict(existing_row=False, pending_raw=False, backfill_eligible=True,
                     sensor_hour_queried=True, history=history, independently_fresh=True)
        assert review_estimate(START, [t for t, _ in polls], enabled=False, **gates) == 'disabled'
        assert review_estimate(START, [t for t, _ in polls], enabled=True, **gates) == 'review_only'
        assert rehearse_ecowitt_estimate(db, code, START, polls, 'fixture')
        assert not rehearse_ecowitt_estimate(db, code, START, polls, 'fixture')
        estimate = db.execute('SELECT * FROM sensor_observation WHERE timestamp_utc=? AND sensor_id=?',
                              (START, sid)).fetchone()
        assert estimate[:8] == (START, sid, 13, None, None, None, None, 1)
        def consumer_values():
            db.row_factory = sqlite3.Row
            try:
                daily_inputs = scalar_statistics(db, sid, START, START + 86400)
                graph = compare_data(db, {(1, code): sid}, START)['periods']['24h']
                # The authoritative daily summary uses station 0, not the Ecowitt series.
                davis = sensor_catalogue(db)
                daily_summary = build_daily_summary(db, davis, stamp(START).date(), 95)
            finally:
                db.row_factory = None
            return daily_inputs['average'], graph['temperature_c_1'][-1], daily_summary

        ecowitt_average, plotted, daily_before = consumer_values()
        assert (ecowitt_average, plotted) == (14.5, 13)
        assert daily_before['temperature_mean'] == 8
        assert not rehearse_meteobridge_correction(db, code, START)
        with db:
            db.executemany(
                'INSERT INTO hws_direct_raw_sample(sensor_id,source_epoch,value,quality_flags,collected_at_utc) VALUES(?,?,?,?,?)',
                [(sid, START + offset, value, 0, stamp(END).isoformat())
                 for offset, value in ((10, 17), (25, 19), (70, 20), (130, 21))])
            db.execute("""CREATE TRIGGER reject_correction BEFORE UPDATE ON sensor_observation
                          BEGIN SELECT RAISE(ABORT, 'fixture correction rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError, match='fixture correction rejected'):
            rehearse_meteobridge_correction(db, code, START)
        assert db.execute('SELECT COUNT(*) FROM import_batch').fetchone() == (1,)
        db.execute('DROP TRIGGER reject_correction')
        assert rehearse_meteobridge_correction(db, code, START)
        for minute in range(START, END, 60):
            assert not rehearse_meteobridge_correction(db, code, minute)
        rows = db.execute('SELECT * FROM sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc', (sid,)).fetchall()
        assert rows[0][:8] == (START, sid, 18, 17, 19, START + 10, START + 25, 1)
        assert [row[2] for row in rows[1:]] == [None, 16]
        assert consumer_values() == (17, 18, daily_before)
        batches = db.execute("""SELECT s.code,b.rows_updated,b.message FROM import_batch b
                               JOIN source_system s ON s.id=b.source_system_id ORDER BY b.id""").fetchall()
        assert [(source, updated) for source, updated, _ in batches] == [(ESTIMATE_SOURCE, 0), ('METEOBRIDGE_LIVE', 1)]
        assert json.loads(batches[0][2])['polls'] == [list(poll) for poll in polls]
        assert json.loads(batches[1][2]) == {'code': code, 'minute_utc': START,
                                            'source_epochs': [START + 10, START + 25],
                                            'superseded_batch_id': estimate[-2], 'superseded_value': 13}
    assert v3.read_bytes() == before


def test_operator_enables_one_field_then_disables_without_stopping_measured_ingestion(v3, staging, tmp_path):
    from meteobridge.tools.sqlite_weather_json_publisher_v1_2 import compare_data

    temperature, humidity = 'th1!0temp', 'th1!0hum'
    for offset in range(0, 60, 10):
        staging.record(parse_poll(
            b'{"common_list":[{"id":"0x02","val":"13 C"},{"id":"0x07","val":"68 %"}]}',
            'gw3000', START + offset))
    before = v3.read_bytes(), staging.path.read_bytes()
    with closing(sqlite3.connect(':memory:')) as db:
        clone_into(v3, db)
        with db:
            db.execute("INSERT INTO weather_station(id,code,name) VALUES(1,'ecowitt','Ecowitt')")
            db.executemany('INSERT INTO sensor(id,station_id,code,measurement,unit) VALUES(?,1,?,?,?)',
                           [(45, temperature, 'air_temperature', 'degC'),
                            (46, humidity, 'relative_humidity', 'percent')])
        enabled = set()

        def run_field(code):
            decision = review_estimate(
                START, range(START, START + 60, 10), enabled=code in enabled,
                existing_row=False, pending_raw=False, backfill_eligible=True,
                sensor_hour_queried=True, history=gap(code).history,
                independently_fresh=True, verified_staging=True)
            return decision == 'review_only' and rehearse_staged_ecowitt(
                db, staging.path, 'gw3000', code, START, 'operator-rehearsal', evidence=gap(code))

        assert not run_field(temperature)
        enabled.add(temperature)
        assert run_field(temperature)
        assert not run_field(humidity)
        db.row_factory = sqlite3.Row
        assert compare_data(db, {(1, temperature): 45}, START)['periods']['24h']['temperature_c_1'][-1] == 13
        db.row_factory = None
        assert db.execute('SELECT count(*) FROM import_batch').fetchone() == (1,)
        enabled.clear()
        assert not run_field(humidity)
        assert db.execute('SELECT count(*) FROM import_batch').fetchone() == (1,)
        with db:
            db.execute('INSERT INTO hws_direct_raw_sample VALUES(45,?,14,0,?,0)',
                       (START + 10, stamp(END).isoformat()))
        assert rehearse_meteobridge_correction(db, temperature, START)
        assert db.execute('SELECT value FROM sensor_observation WHERE sensor_id=45').fetchone() == (14,)
        measured_clone = tmp_path / 'after-disable.db'
        with closing(sqlite3.connect(measured_clone)) as destination:
            db.backup(destination)
        next_minute = START + 60
        stage(measured_clone, [(1, temperature, next_minute + 10, 15, 0, '')],
              {(1, temperature): 45}, stamp(END))
        assert finalize(measured_clone, 3, {45: temperature}, stamp(END + 60), 1, 7)[0] == 1
        with closing(sqlite3.connect(measured_clone)) as destination:
            assert destination.execute(
                'SELECT value FROM sensor_observation WHERE sensor_id=45 ORDER BY timestamp_utc'
            ).fetchall() == [(14,), (15,)]
    assert (v3.read_bytes(), staging.path.read_bytes()) == before
