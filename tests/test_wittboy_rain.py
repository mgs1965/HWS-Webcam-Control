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
