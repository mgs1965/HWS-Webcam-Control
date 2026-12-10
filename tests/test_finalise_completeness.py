import datetime
import sqlite3
import unittest

from meteobridge.tools import finalise_daily_summary as fin

DAY = datetime.date(2026, 11, 20)
START = fin.utc_epoch(DAY)


class CompletenessTests(unittest.TestCase):
    def build(self, minutes):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript(
            """
            CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INT, code TEXT);
            CREATE TABLE sensor_observation(timestamp_utc INT, sensor_id INT, value REAL,
              quality_flags INT DEFAULT 0, PRIMARY KEY(timestamp_utc, sensor_id));
            CREATE TABLE weather_daily(day_utc TEXT, rain_today_mm REAL, updated_at_utc TEXT);
            """
        )
        catalogue = {}
        for i, (name, (station, code)) in enumerate(fin.SENSORS.items(), start=1):
            db.execute("INSERT INTO sensor VALUES(?,?,?)", (i, station, code))
            catalogue[name] = i
        temp = catalogue["temperature"]
        db.executemany(
            "INSERT INTO sensor_observation(timestamp_utc, sensor_id, value) VALUES(?,?,10.0)",
            [(START + m * 60, temp) for m in range(minutes)],
        )
        return db, catalogue

    def summary(self, minutes):
        db, cat = self.build(minutes)
        return fin.build_daily_summary(db, cat, DAY, 95.0)

    def test_completeness_is_temperature_minutes_over_1440(self):
        self.assertEqual(self.summary(1440)["completeness_pct"], 100.0)
        s = self.summary(720)
        self.assertEqual(s["completeness_pct"], 50.0)
        self.assertEqual(s["observation_count"], 720)
        self.assertEqual(s["expected_observation_count"], 1440)

    def test_below_95_percent_is_flagged_partial(self):
        self.assertFalse(self.summary(1368)["quality_flags"] & fin.PARTIAL_OBSERVATION)  # exactly 95.0%
        self.assertTrue(self.summary(1367)["quality_flags"] & fin.PARTIAL_OBSERVATION)
        self.assertTrue(self.summary(1000)["quality_flags"] & fin.PARTIAL_OBSERVATION)


if __name__ == "__main__":
    unittest.main()
