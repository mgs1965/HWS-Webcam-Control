import sqlite3
import tempfile
import unittest
from pathlib import Path

from meteobridge.tools import weather_collector_v3_3 as collector


class WittboyRainTest(unittest.TestCase):
    hour = 3600

    def archive(self, changes=None):
        changes = changes or {}
        return '\n'.join(
            f"edit('rain1!1total','01:{i:02d}',{self.hour + i * 60},'',0,"
            f"'val',{raw},{raw},{raw},0)"
            for i in range(60) for raw in [changes.get(i, 0)]
        )

    def test_reconnect_increment_is_skipped(self):
        rows = collector.parse_rain_archive(
            self.archive({0: 100, 8: -999999, 9: 25100, 16: 100}), self.hour
        )
        accepted, gaps, resets = collector.eligible_rain_minutes(rows, self.hour, 0)
        self.assertEqual((gaps, resets), (1, 1))
        self.assertNotIn(self.hour + 9 * 60, accepted)
        self.assertAlmostEqual(sum(accepted.values()), 0.2)

    def test_wrong_hour_and_duplicate_minutes_fail(self):
        archive = self.archive()
        with self.assertRaisesRegex(ValueError, 'requested 60 UTC minutes'):
            collector.parse_rain_archive(archive, self.hour + 3600)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            collector.parse_rain_archive(archive + '\n' + archive, self.hour)

    def test_repeat_is_idempotent_and_conflict_is_atomic(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'weather.db'
            with sqlite3.connect(path) as db:
                db.executescript('''
                    PRAGMA user_version=3;
                    CREATE TABLE source_system(id INTEGER PRIMARY KEY, code TEXT);
                    INSERT INTO source_system VALUES(4,'METEOBRIDGE_LIVE');
                    CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INTEGER, code TEXT);
                    INSERT INTO sensor VALUES(7,1,'rain1!1total');
                    CREATE TABLE import_batch(id INTEGER PRIMARY KEY, source_system_id INTEGER,
                        source_path TEXT, selection_start TEXT, selection_end TEXT, started_at TEXT,
                        completed_at TEXT, status TEXT, message TEXT, rows_read INTEGER,
                        rows_inserted INTEGER, rows_rejected INTEGER);
                    CREATE TABLE sensor_observation(timestamp_utc INTEGER, sensor_id INTEGER,
                        value REAL, source_resolution_minutes INTEGER, import_batch_id INTEGER,
                        quality_flags INTEGER, PRIMARY KEY(timestamp_utc,sensor_id));
                ''')
            self.assertEqual(collector.write_rain_archive(path, self.hour, {self.hour: 0.1}), 1)
            self.assertEqual(collector.write_rain_archive(path, self.hour, {self.hour: 0.1}), 0)
            with self.assertRaisesRegex(ValueError, 'no rows written'):
                collector.write_rain_archive(path, self.hour, {self.hour: 0.2, self.hour + 60: 0})
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT value FROM sensor_observation').fetchall(), [(0.1,)])
                self.assertEqual(db.execute('SELECT source_path FROM import_batch').fetchall(),
                                 [(collector.RAIN_ARCHIVE_SOURCE,)])


class CarryForwardTest(unittest.TestCase):
    def test_short_gap_minute_is_carried_forward(self):
        import datetime as dt
        base = 1_800_000_020 // 60 * 60
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'weather.db'
            with sqlite3.connect(path) as db:
                db.executescript('''
                    CREATE TABLE quality_flag(bit INTEGER PRIMARY KEY, code TEXT UNIQUE, description TEXT);
                    CREATE TABLE import_batch(id INTEGER PRIMARY KEY, source_system_id INTEGER,
                        source_path TEXT, source_sha256 TEXT, selection_start TEXT, selection_end TEXT,
                        started_at TEXT, status TEXT, message TEXT, rows_read INTEGER,
                        rows_inserted INTEGER, rows_rejected INTEGER);
                    CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INTEGER, code TEXT);
                    CREATE TABLE sensor_observation(timestamp_utc INTEGER, sensor_id INTEGER, value REAL,
                        min_value REAL, max_value REAL, min_timestamp_utc INTEGER, max_timestamp_utc INTEGER,
                        source_resolution_minutes INTEGER, import_batch_id INTEGER, quality_flags INTEGER,
                        PRIMARY KEY(timestamp_utc,sensor_id));
                    INSERT INTO sensor VALUES(1,0,'th10temp');
                ''')
                collector.ensure_tables(db)
                # stamps 59 s into minute 0, then 5 s into minute 2 (66 s later): minute 1 has no stamp
                for epoch, value in ((base + 59, 7.8), (base + 125, 7.9), (base + 190, 8.0)):
                    db.execute('INSERT INTO hws_direct_raw_sample VALUES(1,?,?,0,"x",0)', (epoch, value))
            now = dt.datetime.fromtimestamp(base + 600, dt.timezone.utc)
            collector.finalize(path, 1, {1: 'th10temp'}, now, 2, 7)
            with sqlite3.connect(path) as db:
                rows = dict(db.execute('SELECT timestamp_utc,value FROM sensor_observation').fetchall())
            self.assertEqual(rows, {base: 7.8, base + 60: 7.8, base + 120: 7.9, base + 180: 8.0})

    def test_gap_of_about_150_seconds_is_carried_forward(self):
        import datetime as dt
        base = 1_800_000_020 // 60 * 60
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'weather.db'
            with sqlite3.connect(path) as db:
                db.executescript('''
                    CREATE TABLE quality_flag(bit INTEGER PRIMARY KEY, code TEXT UNIQUE, description TEXT);
                    CREATE TABLE import_batch(id INTEGER PRIMARY KEY, source_system_id INTEGER,
                        source_path TEXT, source_sha256 TEXT, selection_start TEXT, selection_end TEXT,
                        started_at TEXT, status TEXT, message TEXT, rows_read INTEGER,
                        rows_inserted INTEGER, rows_rejected INTEGER);
                    CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INTEGER, code TEXT);
                    CREATE TABLE sensor_observation(timestamp_utc INTEGER, sensor_id INTEGER, value REAL,
                        min_value REAL, max_value REAL, min_timestamp_utc INTEGER, max_timestamp_utc INTEGER,
                        source_resolution_minutes INTEGER, import_batch_id INTEGER, quality_flags INTEGER,
                        PRIMARY KEY(timestamp_utc,sensor_id));
                    INSERT INTO sensor VALUES(1,0,'th10temp');
                ''')
                collector.ensure_tables(db)
                # 154 s between readings leaves minute 1 without a stamp
                for epoch, value in ((base + 15, 7.8), (base + 169, 7.9), (base + 190, 8.0)):
                    db.execute('INSERT INTO hws_direct_raw_sample VALUES(1,?,?,0,"x",0)', (epoch, value))
            now = dt.datetime.fromtimestamp(base + 600, dt.timezone.utc)
            collector.finalize(path, 1, {1: 'th10temp'}, now, 2, 7)
            with sqlite3.connect(path) as db:
                rows = dict(db.execute('SELECT timestamp_utc,value FROM sensor_observation').fetchall())
            self.assertEqual(rows, {base: 7.8, base + 60: 7.8, base + 120: 7.9, base + 180: 8.0})
