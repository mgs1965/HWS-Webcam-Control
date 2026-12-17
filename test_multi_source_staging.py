import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import pytest

from hws_multi_source.staging import Measurement, Reception, Staging, StagingError


@pytest.fixture
def store(tmp_path):
    staging = Staging(tmp_path / 'staging.db', timeout=0.1)
    staging.initialise()
    return staging


@pytest.fixture
def packet():
    return Reception(
        2, 'tempest-local', 1700000030, 'obs_st', b'raw UDP bytes',
        (Measurement('ST-fixture', 'air_temperature', 'degC', 9.8, 1700000020),),
        'ST-fixture:obs_st:1700000020',
    )


def query(store, receiver='tempest-local', start=1700000020, end=1700000021):
    return store.observations(2, receiver, 'ST-fixture', 'air_temperature', start, end)


def test_restart_preserves_first_reception_and_deduplicates(store, packet):
    first, inserted = store.record(packet)
    assert inserted
    restarted = Staging(store.path)
    restarted.initialise()
    assert restarted.record(replace(packet, received_utc=1700000040)) == (first, False)
    row, = query(restarted)
    assert (row['observed_utc'], row['received_utc']) == (1700000020, 1700000030)
    assert (row['payload'], row['value'], row['unit']) == (packet.payload, 9.8, 'degC')
    assert not query(restarted, end=1700000020)


def test_receivers_are_independent_and_conflicts_do_not_overwrite(store, packet):
    store.record(packet)
    assert store.record(replace(packet, receiver_id='separate-receiver'))[1]
    with pytest.raises(StagingError, match='different payload'):
        store.record(replace(packet, payload=b'different'))
    assert query(store)[0]['payload'] == packet.payload
    assert len(query(store, 'separate-receiver')) == 1


def test_unstamped_identical_polls_are_retained_without_inventing_timestamps(store):
    poll = Reception(1, 'gw3000', 1700000030, 'poll', b'{"value":"12.1"}', (
        Measurement('WS90', 'air_temperature', 'C', 12.1),
        Measurement('WH25', 'indoor_humidity', '%', None, status='invalid', reason='missing'),
    ))
    assert store.record(poll)[1]
    assert store.record(replace(poll, received_utc=1700000040))[1]
    assert store.observations(1, 'gw3000', 'WS90', 'air_temperature', 0, 1700000100) == []
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute('SELECT DISTINCT observed_utc FROM measurement').fetchall() == [(None,)]
        assert db.execute("SELECT COUNT(*) FROM measurement WHERE reason='missing'").fetchone() == (2,)


def test_busy_writer_is_bounded_and_can_retry(store, packet):
    with closing(sqlite3.connect(store.path)) as blocker, blocker:
        blocker.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.OperationalError, match='locked'):
            store.record(packet)
        assert query(store) == []
    assert store.record(packet)[1]


def test_concurrent_replay_has_one_reception(store, packet):
    with ThreadPoolExecutor(max_workers=4) as threads:
        results = list(threads.map(lambda _: store.record(packet), range(8)))
    assert len({packet_id for packet_id, _ in results}) == 1
    assert sum(inserted for _, inserted in results) == 1
    assert len(query(store)) == 1


def test_packet_failure_rolls_back_reception_and_measurements(store, packet):
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON measurement
                      WHEN NEW.ordinal=1 BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='fixture failure'):
        store.record(replace(packet, measurements=packet.measurements * 2))
    assert query(store) == []
    assert store.record(packet)[1]


def test_rejects_non_staging_database_without_modification(tmp_path, packet):
    path = tmp_path / 'canonical-fixture.db'
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript('PRAGMA user_version=3; CREATE TABLE sensor_observation(value REAL);')
    before = path.read_bytes()
    staging = Staging(path)
    with pytest.raises(StagingError, match='Not a compatible'):
        staging.initialise()
    with pytest.raises(StagingError, match='Not a compatible'):
        staging.record(packet)
    assert path.read_bytes() == before


@pytest.mark.parametrize('bad', [
    {'value': float('nan')}, {'value': None}, {'observed_utc': -1},
    {'kind': 'archive'}, {'status': 'unverified'},
])
def test_invalid_measurement_representation_is_rejected(bad):
    args = {'sensor_key': 'sensor', 'metric': 'air_temperature', 'value': 12.1, 'unit': 'degC'}
    with pytest.raises(StagingError):
        Measurement(**(args | bad))
