import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from hws_multi_source.health import inspect, main
from hws_multi_source.staging import Measurement, Reception, Staging

NOW = 1_800_000_000


def record(store, station, message, received, observed, metrics=('air_temperature', 'relative_humidity')):
    store.record(Reception(station, 'fixture', received, message, b'fixture', tuple(
        Measurement('fixture', metric, 'degC' if metric == 'air_temperature' else '%', 12, observed)
        for metric in metrics
    )))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr('hws_multi_source.health.shutil.disk_usage', lambda _: SimpleNamespace(free=10 * 1024**3))
    db = Staging(tmp_path / 'staging.db')
    db.initialise()
    for station in ('ecowitt', 'tempest'):
        (tmp_path / f'hws-staging-{station}.log').touch()
    return db


def test_health_uses_observation_time_only_where_available(store, tmp_path):
    record(store, 1, 'get_livedata_info', NOW - 30, None)
    record(store, 1, 'get_livedata_info', NOW - 1, None, ('air_temperature',))
    record(store, 2, 'obs_st', NOW - 1, NOW - 180)
    record(store, 2, 'rapid_wind', NOW, NOW, ('air_temperature',))
    report = inspect(store.path, tmp_path, NOW)
    assert report['sources']['ecowitt']['poll_reception'] == {'state': 'warning', 'age_seconds': 30}
    assert report['sources']['tempest']['regular_reception']['state'] == 'ok'
    assert report['sources']['tempest']['temperature_observation']['state'] == 'stale'
    assert report['state'] == 'critical'


def test_write_failure_is_distinct_from_missing_lightning_and_clears(store, tmp_path):
    record(store, 1, 'get_livedata_info', NOW - 10, None)
    record(store, 2, 'obs_st', NOW - 10, NOW - 10)
    log = tmp_path / 'hws-staging-ecowitt.log'
    success = 'WARNING GW3000 gw3000 stored reception 1: 14 measurements, 1 invalid\n'
    log.write_text('WARNING GW3000 gw3000 poll failed: database is locked\n' + success
                   + 'WARNING GW3000 gw3000 poll failed: timed out\n')
    baseline = inspect(store.path, tmp_path, NOW)
    assert baseline['state'] == 'ok'
    failure = 'WARNING GW3000 gw3000 poll failed: disk I/O error\n'
    with log.open('a') as out:
        out.write(failure)
    report = inspect(store.path, tmp_path, NOW + 1, baseline)
    assert report['sources']['ecowitt']['write_failures'] == {'state': 'detected', 'count': 1}
    assert report['state'] == 'critical'
    assert report['disk']['growth'] == {'interval_seconds': 1, 'delta_bytes': len(failure)}
    with log.open('a') as out:
        out.write(success)
    assert inspect(store.path, tmp_path, NOW + 2)['state'] == 'ok'


def test_cli_does_not_create_missing_database_or_accept_other_schema(tmp_path, capsys):
    path = tmp_path / 'other.db'
    assert main(['--db', str(path)]) == 3
    assert json.loads(capsys.readouterr().out)['state'] == 'unknown'
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA user_version=3')
    assert main(['--db', str(path)]) == 3
    assert 'Not a compatible HWS staging database' in json.loads(capsys.readouterr().out)['error']


def test_low_space_and_missing_log_warn_with_fresh_data(store, tmp_path, monkeypatch):
    record(store, 1, 'get_livedata_info', NOW - 10, None)
    record(store, 2, 'obs_st', NOW - 10, NOW - 10)
    (tmp_path / 'hws-staging-tempest.log').unlink()
    monkeypatch.setattr('hws_multi_source.health.shutil.disk_usage', lambda _: SimpleNamespace(free=1024**3))
    report = inspect(store.path, tmp_path, NOW)
    assert report['state'] == report['disk']['state'] == 'warning'
    assert report['sources']['tempest']['write_failures'] == {'state': 'log_missing', 'count': None}


def test_pilot_stop_goes_stale_and_fresh_data_recovers(store, tmp_path):
    for station, kind in [(1, 'get_livedata_info'), (2, 'obs_st')]:
        record(store, station, kind, NOW, NOW if station == 2 else None)
    assert inspect(store.path, tmp_path, NOW + 30)['state'] == 'warning'
    assert inspect(store.path, tmp_path, NOW + 180)['state'] == 'critical'
    for station, kind in [(1, 'get_livedata_info'), (2, 'obs_st')]:
        record(store, station, kind, NOW + 181, NOW + 181 if station == 2 else None)
    assert inspect(store.path, tmp_path, NOW + 181)['state'] == 'ok'
