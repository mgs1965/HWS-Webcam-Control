import sqlite3
from contextlib import closing

from hws_multi_source.trial_status import FIELDS, inventory, outlook, sensor_status


def replay(reference, scored, within):
    return {code: {'measured_reference_minutes': reference, 'rules': {'spread_poll_median': {
        'scored': scored, 'within_tolerance': within, 'missing_raw_and_canonical': 2}}}
        for code in FIELDS}


def test_outlook_distinguishes_empty_inputs_and_failed_thresholds():
    assert outlook([], False)[0]['outlook'] == 'Not enough evidence'
    assert outlook([replay(100, 94, 94)], False)[0]['outlook'] == 'At risk at current rates'
    assert outlook([replay(100, 100, 98)], True)[0]['outlook'] == 'Numerical screen not met'


def test_outlook_weights_minutes_and_does_not_count_potential_gaps_as_fills():
    result = outlook([replay(10, 9, 9), replay(90, 90, 89)], False)[0]
    assert result['coverage'] == .99
    assert result['agreement'] == 98 / 99
    assert result['potential_gap_minutes'] == 4
    assert result['outlook'] == 'At risk at current rates'


def test_sensor_colors_distinguish_running_pending_and_stale_sources():
    for fields, age, expected in ((outlook([], False), 0, 'warn'),
                                  (outlook([replay(100, 100, 100)], False), 0, 'good'),
                                  (outlook([replay(100, 100, 100)], False), 121, 'bad'),
                                  (outlook([replay(100, 100, 98)], True), 0, 'bad')):
        rows = sensor_status(fields, None, {'Ecowitt': age})
        assert {row['state'] for row in rows} == {expected}


def test_inventory_uses_public_labels_and_does_not_flag_missing_events():
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript('''CREATE TABLE reception(id,station_id,received_utc);
            CREATE TABLE measurement(reception_id,sensor_key,metric,unit,value,status);
            INSERT INTO reception VALUES(1,2,100),(2,0,1000);
            INSERT INTO measurement VALUES(1,'private-serial','air_temperature','degC',10,'valid'),
                (2,'davis:tx4:probe2','soil_leaf_temperature','degC',10,'unverified');''')
        channels = inventory(db, 1010, ('private-hub', 'private-serial'))
    by_metric = {row['metric']: row for row in channels}
    assert by_metric['air_temperature']['input'] == 'Weather sensor'
    assert by_metric['air_temperature']['state'] == 'bad'
    assert by_metric['soil_leaf_temperature']['state'] == 'warn'
    assert by_metric['rain_start_event']['state'] == 'unknown'
    assert 'private-' not in str(channels)
