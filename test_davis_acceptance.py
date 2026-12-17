import sqlite3
from contextlib import closing

import pytest

from hws_multi_source.davis_acceptance import audit, main
from hws_multi_source.meteostick import parse_line
from hws_multi_source.staging import Staging

START = 1700000040
RECEIVER = 'fixture-stick'
TRANSMITTERS = frozenset({1, 2, 3, 4})


@pytest.fixture
def capture(tmp_path):
    v3 = tmp_path / 'fixture-v3.db'
    with closing(sqlite3.connect(v3)) as db, db:
        db.executescript("""
            PRAGMA user_version=3;
            CREATE TABLE sensor(id INTEGER PRIMARY KEY,station_id,code,measurement,unit,is_active);
            CREATE TABLE hws_direct_raw_sample(sensor_id,source_epoch,value,PRIMARY KEY(sensor_id,source_epoch));
            INSERT INTO sensor VALUES
                (3,0,'t3temp','ground_temperature','degC',1),
                (4,0,'th10temp','soil_temperature','degC',1),
                (5,0,'th10hum','soil_wetness','cbar',1),
                (6,0,'th11temp','greenhouse_temperature','degC',1);
        """)
        db.executemany('INSERT INTO hws_direct_raw_sample VALUES (?,?,?)', [
            (3, START, 8.6), (4, START, 12.3), (5, START, 48), (6, START, 18.4),
            (3, START + 10, 9.2),
        ])
    staging = Staging(tmp_path / 'staging.db')
    staging.initialise()
    return staging, v3


def record(staging, *frames, received=START + 5, receiver=RECEIVER):
    for frame in frames:
        packet = parse_line(frame, receiver, received, TRANSMITTERS)
        assert packet is not None
        staging.record(packet)


def test_site_wiring_reports_expected_series_without_using_future_reference(capture):
    staging, v3 = capture
    record(staging, b'T 1 11.6 81 -63\n', b'W 2 0.44 241 -67\n',
           b'T 3 8.6 81 -63\n', b'O 4 1 12.3 -51\n',
           b'M 4 1 49 -52\n', b'O 4 2 18.4 -51\n')
    before = staging.path.read_bytes(), v3.read_bytes()
    report = audit(staging.path, v3, RECEIVER, START, START + 60)
    assert (staging.path.read_bytes(), v3.read_bytes()) == before
    entries = report['expected_series']
    assert {code: row['max_absolute_delta'] for code, row in entries.items()} == {
        't3temp': 0, 'th10temp': 0, 'th10hum': 1, 'th11temp': 0,
    }
    assert all(row['paired'] == 1 for row in entries.values())
    assert not report['missing_channels'] and not report['unexpected_probe_fields']
    assert not report['rf_integrity_verified']


def test_unused_and_wrong_channels_never_become_series(capture, capsys):
    staging, v3 = capture
    record(staging, b'O 4 3 18.4 -51\n', b'M 4 2 48 -52\n',
           b'M 4 4 49 -51\n', b'L 4 1 4 -51\n', b'O 4 1 300 -51\n')
    record(staging, b'O 4 2 18.4 -51\n', receiver='a-different-receiver')
    report = audit(staging.path, v3, RECEIVER, START, START + 60)
    assert set(report['missing_channels']) == {'t3temp', 'th10temp', 'th10hum', 'th11temp'}
    assert report['unexpected_probe_fields'] == {
        'davis:tx4:probe3:soil_leaf_temperature': 1,
        'davis:tx4:probe2:soil_moisture': 1,
        'davis:tx4:probe4:soil_moisture': 1,
        'davis:tx4:probe1:leaf_wetness': 1,
    }
    assert report['rejected_expected_fields'] == {'th10temp': 1}
    assert main(['--staging', str(staging.path), '--v3', str(v3), '--receiver', RECEIVER,
                 '--start-utc', str(START), '--end-utc', str(START + 60)]) == 2
    assert 'unexpected_probe_fields' in capsys.readouterr().out


def test_old_reference_does_not_count_as_paired(capture):
    staging, v3 = capture
    record(staging, b'T 3 8.6 81 -63\n', received=START + 300)
    row = audit(staging.path, v3, RECEIVER, START + 299, START + 360)['expected_series']['t3temp']
    assert row['structurally_decoded'] == 1 and row['paired'] == 0
    assert row['max_absolute_delta'] is None
