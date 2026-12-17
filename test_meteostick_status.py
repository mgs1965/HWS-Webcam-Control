import sqlite3
from contextlib import closing

from hws_multi_source.meteostick_status import receiver_status


def test_receiver_analysis_separates_local_diagnostics_and_detects_rf_gaps():
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript('''CREATE TABLE reception(id,station_id,receiver_id,received_utc);
            CREATE TABLE measurement(reception_id,sensor_key,metric,value,status);
            INSERT INTO reception VALUES
                (1,0,'davis-meteostick',900),(2,0,'davis-meteostick',990),
                (3,0,'davis-meteostick',998),(4,0,'other',1000),
                (5,0,'davis-meteostick',999),(6,0,'davis-meteostick',750);
            INSERT INTO measurement VALUES
                (1,'davis:tx1','radio_signal_strength',-82,'unverified'),
                (2,'davis:tx1','radio_signal_strength',-70,'unverified'),
                (3,'receiver:barometer','receiver_pressure',999,'valid'),
                (4,'davis:tx2','radio_signal_strength',-60,'unverified'),
                (5,'davis:tx2','radio_signal_strength',-1,'invalid'),
                (6,'davis:tx3','radio_signal_strength',-68,'unverified');''')
        status = receiver_status(db, 1000)
    tx1, tx2, tx3, tx4 = status['transmitters']
    assert status['last_rf_age_seconds'] == 10
    assert status['last_local_age_seconds'] == 2
    assert tx1['windows']['3600'] == {'records': 2, 'mean_dbm': -76, 'min_dbm': -82,
                                     'max_dbm': -70, 'max_gap_seconds': 90, 'gaps_at_least_minute': 1}
    assert [tx['state'] for tx in (tx1, tx2, tx3, tx4)] == ['warn', 'bad', 'bad', 'bad']
    assert tx2['last_dbm'] is None
