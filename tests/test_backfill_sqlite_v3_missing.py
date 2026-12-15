import sqlite3
import unittest

import backfill_sqlite_v3_missing as bf

NOW = 1_800_000_000 - (1_800_000_000 % 3600) + 600
HOUR = ((NOW - bf.SAFE_LAG_SECONDS) // 3600) * 3600 - 3600  # last eligible hour
SENSOR = ("th0temp", 0, "th0temp", 0.001)


def page(sensor, hour, minutes, raw=15000, invalid=()):
    out = []
    for m in minutes:
        r = -999999 if m in invalid else raw
        out.append(f"edit('{sensor}','00:{m:02d}',{hour + m * 60},'x',1,'val',{r},{r},{r},7)")
    return "\n".join(out)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(
            """
            CREATE TABLE source_system(id INTEGER PRIMARY KEY, code TEXT);
            CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INT, code TEXT);
            CREATE TABLE import_batch(id INTEGER PRIMARY KEY, source_system_id, source_path,
              source_sha256, selection_start, selection_end, started_at, completed_at,
              rows_read, rows_inserted, rows_updated, rows_rejected, status, message,
              last_timestamp_utc);
            CREATE TABLE sensor_observation(timestamp_utc INT, sensor_id INT, value, min_value,
              max_value, min_timestamp_utc, max_timestamp_utc, source_resolution_minutes,
              import_batch_id, quality_flags, PRIMARY KEY(timestamp_utc, sensor_id));
            INSERT INTO source_system VALUES(1,'METEOBRIDGE_LIVE_RECOVERY');
            INSERT INTO sensor VALUES(10,0,'th0temp');
            INSERT INTO sensor VALUES(11,0,'th0hum');
            INSERT INTO sensor VALUES(12,0,'th11hum');
            INSERT INTO sensor_observation VALUES(1,10,0,0,0,NULL,NULL,1,NULL,0),(2,10,0,0,0,NULL,NULL,1,NULL,0),
              (1,11,0,0,0,NULL,NULL,1,NULL,0),(2,11,0,0,0,NULL,NULL,1,NULL,0),(1,12,0,0,0,NULL,NULL,1,NULL,0);
            """
        )
        self.db.execute(bf.ATTEMPT_DDL)
        self.calls = []

    def run_bf(self, pages, commit=True, now=NOW):
        def fetch(sensor, hour):
            self.calls.append((sensor, hour))
            return pages(hour)
        return bf.run(self.db, fetch, lambda s: None, now, 1000, 1, commit,
                      only={"th0temp"}, log=lambda *_: None)

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM sensor_observation WHERE timestamp_utc>2").fetchone()[0]

    def test_inserts_only_missing_minutes_and_never_overwrites(self):
        self.db.execute("INSERT INTO sensor_observation VALUES(?,10,99.0,99,99,NULL,NULL,1,NULL,0)", (HOUR,))
        t = self.run_bf(lambda h: page("th0temp", h, range(60)) if h == HOUR else "")
        self.assertEqual(t["inserted"], 59)
        self.assertEqual(t["conflicts"], 1)
        value = self.db.execute("SELECT value FROM sensor_observation WHERE timestamp_utc=?", (HOUR,)).fetchone()[0]
        self.assertEqual(value, 99.0)
        self.assertEqual(self.count(), 60)

    def test_sentinels_not_inserted_and_hour_not_retried_soon(self):
        pages = lambda h: page("th0temp", h, range(60), invalid=(5,)) if h == HOUR else ""
        t = self.run_bf(pages)
        self.assertEqual(t["inserted"], 59)
        self.calls.clear()
        self.run_bf(pages, now=NOW + 3600)
        self.assertNotIn(("th0temp", HOUR), self.calls)
        self.calls.clear()
        self.run_bf(pages, now=NOW + bf.RETRY_AFTER_SECONDS + 3600)
        self.assertIn(("th0temp", HOUR), self.calls)

    def test_recent_hours_skipped_and_dry_run_makes_no_requests(self):
        t = self.run_bf(lambda h: "", commit=False)
        self.assertEqual(self.calls, [])
        self.assertEqual(t["requests"], 0)
        self.assertGreater(t["hours_needed"], 0)
        self.run_bf(lambda h: "")
        newest = max(h for _, h in self.calls)
        self.assertLessEqual(newest + 3600, NOW - bf.SAFE_LAG_SECONDS)

    def test_stops_after_consecutive_errors(self):
        def boom(h):
            raise OSError("down")
        t = self.run_bf(boom)
        self.assertEqual(t["errors"], bf.MAX_CONSECUTIVE_ERRORS)

    def test_transient_error_is_retried_once(self):
        attempts = []
        def flaky(h):
            attempts.append(h)
            if len(attempts) == 1:
                raise OSError("reset")
            return page("th0temp", h, range(60))
        t = self.run_bf(flaky)
        self.assertEqual(t["errors"], 0)
        self.assertGreater(t["inserted"], 0)

    def test_status_file_written(self):
        import json, os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "status.json")
        totals = {"hours_needed": 5, "requests": 3, "inserted": 7, "conflicts": 0,
                  "errors": 0, "days": ["2026-11-01"]}
        self.assertTrue(bf.write_status(path, totals, 0, 400, NOW))
        doc = json.load(open(path))
        self.assertEqual((doc["rows_inserted"], doc["days_refinalised"], doc["budget"]), (7, 1, 400))
        self.assertFalse(bf.write_status("/nonexistent-dir/x.json", totals, 0, 400, NOW))

    def test_complete_hours_not_requested(self):
        for m in range(60):
            self.db.execute("INSERT INTO sensor_observation VALUES(?,10,1,1,1,NULL,NULL,1,NULL,0)", (HOUR + m * 60,))
        self.run_bf(lambda h: "")
        self.assertNotIn(("th0temp", HOUR), self.calls)

    def test_reports_affected_days_and_finalises_only_completed_days(self):
        t = self.run_bf(lambda h: page("th0temp", h, range(5)) if h == HOUR else "")
        self.assertEqual(len(t["days"]), 1)
        done = []
        failures = bf.finalise_days(
            ["2026-01-01", "2026-01-02", "2026-01-03"], "2026-01-03",
            lambda d: done.append(d) or (1 if d == "2026-01-02" else 0),
            log=lambda *_: None)
        self.assertEqual(done, ["2026-01-01", "2026-01-02"])
        self.assertEqual(failures, 1)

    def run_only(self, only, pages):
        def fetch(sensor, hour):
            self.calls.append((sensor, hour))
            return pages(sensor, hour)
        return bf.run(self.db, fetch, lambda s: None, NOW, 1000, 1, True,
                      only=only, log=lambda *_: None)

    def test_offline_station_hour_costs_one_request_and_is_not_retried(self):
        t = self.run_only({"th0temp", "th0hum"}, lambda s, h: "")
        self.assertEqual({c[0] for c in self.calls}, {"th0temp"})
        self.assertEqual(t["requests"], len(self.calls))
        n = self.db.execute("SELECT COUNT(*) FROM hws_backfill_hour_attempt WHERE sensor_id=11").fetchone()[0]
        self.assertGreater(n, 0)

    def test_progress_is_logged_every_n_requests(self):
        lines = []
        bf.PROGRESS_EVERY = 1
        try:
            bf.run(self.db, lambda s, h: page("th0temp", h, range(60)), lambda s: None, NOW, 2, 1, True,
                   only={"th0temp"}, log=lines.append)
        finally:
            bf.PROGRESS_EVERY = 25
        self.assertEqual([l for l in lines if l.startswith("PROGRESS")][0][:21], "PROGRESS requests=1/2")

    def test_no_data_hours_wait_longer_than_partly_filled_hours(self):
        self.db.execute(bf.ATTEMPT_DDL)
        self.db.execute("INSERT INTO hws_backfill_hour_attempt VALUES(10,?,?,0)", (HOUR, NOW - 5 * 86400))
        self.db.execute("INSERT INTO hws_backfill_hour_attempt VALUES(10,?,?,7)", (HOUR - 3600, NOW - 5 * 86400))
        hours = {h for h, _ in bf.find_incomplete_hours(
            self.db, 10, HOUR - 3600, HOUR + 3600, NOW, bf.RETRY_AFTER_SECONDS)}
        self.assertNotIn(HOUR, hours)  # nothing inserted 5 days ago: wait 14 days
        self.assertIn(HOUR - 3600, hours)  # partly filled: retry after 3 days

    def test_old_empty_hours_wait_months_and_station_start_is_a_floor(self):
        self.db.execute(bf.ATTEMPT_DDL)
        old = NOW - 60 * 86400
        self.db.execute("INSERT INTO hws_backfill_hour_attempt VALUES(10,?,?,0)", (old, NOW - 40 * 86400))
        hours = [h for h, _ in bf.find_incomplete_hours(
            self.db, 10, old, old + 7200, NOW, bf.RETRY_AFTER_SECONDS)]
        self.assertNotIn(old, hours)
        floor = NOW - 10 * 86400
        hours = [h for h, _ in bf.find_incomplete_hours(
            self.db, 10, NOW - 30 * 86400, NOW - 86400, NOW, bf.RETRY_AFTER_SECONDS, not_before=floor)]
        self.assertEqual(min(hours), (floor // 3600) * 3600)

    def test_lookback_days_extends_the_window(self):
        old = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False,
                     only={"th0temp"}, log=lambda *_: None)
        longer = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False,
                        only={"th0temp"}, log=lambda *_: None, lookback_days=60)
        self.assertGreater(longer["hours_needed"], old["hours_needed"])

    def test_deep_window_starts_at_the_sensors_first_row(self):
        first = NOW - 400 * 86400
        self.db.execute("INSERT INTO sensor_observation VALUES(?,10,0,0,0,NULL,NULL,1,NULL,0)", (first,))
        hours = [h for h, _ in bf.find_incomplete_hours(
            self.db, 10, NOW - 1000 * 86400, NOW - 300 * 86400, NOW, bf.RETRY_AFTER_SECONDS)]
        self.assertEqual(min(hours), (first // 3600) * 3600)

    def test_coverage_summary_averages_finished_days(self):
        self.db.execute(
            "CREATE TABLE daily_summary(day TEXT, completeness_pct REAL)")
        self.db.executemany("INSERT INTO daily_summary VALUES(?,?)",
                            [("2026-01-01", 100.0), ("2026-01-02", 80.0), ("2026-01-03", 10.0)])
        cov = bf.coverage_summary(self.db, "2026-01-03")
        self.assertEqual(cov["coverage_7d_pct"], 90.0)
        self.assertEqual(cov["low_days_30d"], 1)

    def test_budget_counts_requests_not_skipped_offline_hours(self):
        def fetch(sensor, hour):
            self.calls.append((sensor, hour))
            return ""
        t = bf.run(self.db, fetch, lambda s: None, NOW, 2, 1, True,
                   only={"th0temp", "th0hum"}, log=lambda *_: None)
        self.assertEqual(t["requests"], 2)

    def test_biggest_gaps_first_and_probe_is_read_only(self):
        # HOUR-1 is half full, HOUR is empty: the emptier hour is fetched first.
        for m in range(30):
            self.db.execute("INSERT INTO sensor_observation VALUES(?,10,1.0,1,1,NULL,NULL,1,NULL,0)",
                            (HOUR - 3600 + m * 60,))
        self.run_only({"th0temp"}, lambda s, h: "")
        hours = [c[1] for c in self.calls]
        self.assertLess(hours.index(HOUR), hours.index(HOUR - 3600))
        before = self.count()
        info = bf.probe(self.db, lambda s, h: page("th0temp", h, range(5)), "th0temp", HOUR)
        self.assertEqual(info["would_insert"], 5)
        self.assertEqual(self.count(), before)

    def test_never_written_sensor_is_skipped(self):
        t = self.run_only({"th11hum"}, lambda s, h: "")
        self.assertEqual(self.calls, [])
        self.assertEqual(t["hours_needed"], 0)

    def test_event_sparse_lightning_skipped_unless_explicit(self):
        self.db.execute("INSERT INTO sensor VALUES(13,2,'lgt2!0total')")
        self.db.execute("INSERT INTO sensor_observation VALUES(1,13,0,0,0,NULL,NULL,1,NULL,0),(2,13,0,0,0,NULL,NULL,1,NULL,0)")
        self.db.execute("INSERT INTO sensor_observation VALUES(?,10,0,0,0,NULL,NULL,1,NULL,0),(?,11,0,0,0,NULL,NULL,1,NULL,0)", (NOW - 3600,) * 2)
        everything = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False,
                            log=lambda *_: None)
        explicit = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False,
                          only={"lgt2!0total"}, log=lambda *_: None)
        self.assertGreater(explicit["hours_needed"], 0)
        self.assertEqual(everything["hours_needed"], self.run_only({"th0temp", "th0hum"}, lambda s, h: "")["hours_needed"])

    def test_dormant_channels_are_skipped_unless_explicit(self):
        quiet = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False, log=lambda *_: None)
        explicit = bf.run(self.db, lambda s, h: "", lambda s: None, NOW, 1000, 1, False,
                          only={"th0temp"}, log=lambda *_: None)
        self.assertEqual(quiet["hours_needed"], 0)
        self.assertGreater(explicit["hours_needed"], 0)

    def test_mapped_indoor_sensor_is_mirrored_from_ecowitt_channel(self):
        self.db.executescript("INSERT INTO sensor VALUES(20,0,'thb0temp');INSERT INTO sensor VALUES(21,1,'thb1!0temp');")
        for m in range(3):
            self.db.execute("INSERT INTO sensor_observation VALUES(?,21,18.5,18.5,18.5,NULL,NULL,1,NULL,0)", (HOUR + m * 60,))
        self.db.execute("INSERT INTO sensor_observation VALUES(?,20,19.0,19,19,NULL,NULL,1,NULL,0)", (HOUR,))
        self.assertEqual(bf.mirror_sensors(self.db, NOW, 30), 2)
        rows = self.db.execute("SELECT value FROM sensor_observation WHERE sensor_id=20 ORDER BY timestamp_utc").fetchall()
        self.assertEqual(rows, [(19.0,), (18.5,), (18.5,)])

    def test_indoor_humidity_mirrors_only_missing_rows_with_source_metadata(self):
        self.db.executescript(
            "INSERT INTO sensor VALUES(20,0,'thb0hum'),(21,1,'thb1!0hum'),(22,1,'th1!0hum');"
        )
        metadata = (56.0, 55.0, 57.0, HOUR + 3, HOUR + 8, 1, 3, 16)
        self.db.executemany(
            "INSERT INTO sensor_observation VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(HOUR, 21, *metadata), (HOUR, 20, 59, 59, 59, None, None, 1, None, 0),
             (HOUR + 60, 21, *metadata), (HOUR + 120, 22, 84, 84, 84, None, None, 1, None, 0)],
        )
        self.assertEqual(bf.mirror_sensors(self.db, NOW, 30), 1)
        self.assertEqual(bf.mirror_sensors(self.db, NOW, 30), 0)
        rows = self.db.execute("SELECT * FROM sensor_observation WHERE sensor_id=20 ORDER BY timestamp_utc").fetchall()
        self.assertEqual(rows, [(HOUR, 20, 59, 59, 59, None, None, 1, None, 0), (HOUR + 60, 20, *metadata)])

    def test_short_gaps_on_slow_sensor_are_carried_forward_and_flagged(self):
        self.db.execute("INSERT INTO sensor VALUES(30,0,'thb0press')")
        for m in (0, 2, 3, 6, 30):
            self.db.execute("INSERT INTO sensor_observation VALUES(?,30,1010.0,1010,1010,NULL,NULL,1,NULL,0)", (HOUR + m * 60,))
        self.assertEqual(bf.carry_short_gaps(self.db, NOW, 30, commit=False), 3)
        self.assertEqual(bf.carry_short_gaps(self.db, NOW, 30), 3)
        rows = self.db.execute("SELECT timestamp_utc, quality_flags FROM sensor_observation WHERE sensor_id=30 ORDER BY 1").fetchall()
        self.assertEqual([r[0] for r in rows], [HOUR + m * 60 for m in (0, 1, 2, 3, 4, 5, 6, 30)])
        self.assertEqual([r[1] for r in rows if r[1]], [bf.CARRIED_FLAG] * 3)

    def test_solar_gap_with_large_jump_is_interpolated(self):
        self.db.execute("INSERT INTO sensor VALUES(31,0,'sol0rad')")
        for m, v in ((0, 400.0), (4, 0.0)):
            self.db.execute("INSERT INTO sensor_observation VALUES(?,31,?,?,?,NULL,NULL,1,NULL,0)", (HOUR + m * 60, v, v, v))
        bf.carry_short_gaps(self.db, NOW, 30)
        got = [r[0] for r in self.db.execute("SELECT value FROM sensor_observation WHERE sensor_id=31 ORDER BY timestamp_utc")]
        self.assertEqual(got, [400.0, 300.0, 200.0, 100.0, 0.0])

    def test_sea_pressure_gap_is_rebuilt_from_station_pressure(self):
        self.db.execute("INSERT INTO sensor VALUES(21,0,'thb0press')")
        self.db.execute("INSERT INTO sensor VALUES(22,0,'thb0seapress')")
        for m in range(5):
            p = 1000.0 + m
            self.db.execute("INSERT INTO sensor_observation VALUES(?,21,?,?,?,NULL,NULL,1,NULL,0)", (HOUR + m * 60, p, p, p))
        for m, off in ((0, 15.0), (4, 15.4)):
            v = 1000.0 + m + off
            self.db.execute("INSERT INTO sensor_observation VALUES(?,22,?,?,?,NULL,NULL,1,NULL,0)", (HOUR + m * 60, v, v, v))
        self.assertEqual(bf.derive_sea_pressure(self.db, NOW, 30), 3)
        got = [round(r[0], 2) for r in self.db.execute("SELECT value FROM sensor_observation WHERE sensor_id=22 ORDER BY timestamp_utc")]
        self.assertEqual(got, [1015.0, 1016.1, 1017.2, 1018.3, 1019.4])

    def test_out_of_range_values_rejected(self):
        t = self.run_bf(lambda h: page("th0temp", h, range(3), raw=99_000_000) if h == HOUR else "")
        self.assertEqual(t["inserted"], 0)

    def test_catalogue_matches_collector_written_sensors(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "collector", "meteobridge/tools/weather_collector_v3_3.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        written = {(m[0], m[1]) for m in mod.M if m[1] not in mod.RAIN_TOTAL_CODES}
        # Master indoor humidity is recovered only by mirroring its Ecowitt source.
        written.remove((0, "thb0hum"))
        self.assertEqual({(c[1], c[2]) for c in bf.CATALOGUE}, written)
        for c in bf.CATALOGUE:
            m = next(m for m in mod.M if (m[0], m[1]) == (c[1], c[2]))
            self.assertEqual((c[4], c[5]), (m[4], m[5]), c[2])
            self.assertEqual(c[6], m[6], c[2])


if __name__ == "__main__":
    unittest.main()
