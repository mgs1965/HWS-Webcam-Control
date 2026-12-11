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


    def test_refinalise_without_rain_source_keeps_existing_daily_rain(self):
        db, cat = self.build(1440)
        db.executescript(
            """
            CREATE TABLE daily_summary(day TEXT PRIMARY KEY, temperature_min REAL, temperature_max REAL,
              temperature_mean REAL, humidity_mean REAL, dew_point_mean REAL, pressure_min REAL,
              pressure_max REAL, pressure_mean REAL, rain_mm REAL, wind_gust_max_mph REAL,
              solar_max_wm2 REAL, uv_max REAL, ground_temperature_min REAL, ground_temperature_max REAL,
              ground_temperature_mean REAL, observation_count INT, expected_observation_count INT,
              completeness_pct REAL, quality_flags INT);
            """
        )
        summary = fin.build_daily_summary(db, cat, DAY, 95.0)
        self.assertIsNone(summary["rain_mm"])
        summary["rain_mm"] = 3.2
        fin.upsert_daily_summary(db, summary)
        summary["rain_mm"] = None
        fin.upsert_daily_summary(db, summary)
        self.assertEqual(db.execute("SELECT rain_mm FROM daily_summary").fetchone()[0], 3.2)


if __name__ == "__main__":
    unittest.main()


class GapAndRainWarningTests(unittest.TestCase):
    def test_gap_report_and_rain_warning(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE sensor_observation(timestamp_utc INT, sensor_id INT, value REAL)")
        present = [m for m in range(1440) if not 100 <= m < 130 and m != 500]
        db.executemany(
            "INSERT INTO sensor_observation VALUES(?,1,5.0)",
            [(START + m * 60,) for m in present],
        )
        missing, gaps = fin.gap_report(db, 1, DAY)
        self.assertEqual(missing, 31)
        self.assertEqual(gaps, [(100, 130, 30)])
        old = {"rain_mm": 1.0}
        self.assertIsNone(fin.rain_change_warning(old, {"day": "d", "rain_mm": 1.0}))
        self.assertIn("1.0 to 2.5", fin.rain_change_warning(old, {"day": "d", "rain_mm": 2.5}))
        self.assertIsNone(fin.rain_change_warning(None, {"day": "d", "rain_mm": 2.5}))
