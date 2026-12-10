import sqlite3
import unittest

from meteobridge.tools import sqlite_weather_json_publisher_v1_2 as publisher


class StationComparisonTest(unittest.TestCase):
    def test_comparison_uses_circular_bearings_and_active_wittboy_rain_channel(self):
        codes = ('wind0dir', 'wind1dir', 'wind2!0dir', 'rain1!0rate',
                 'rain1!1rate', 'th1!0temp', 'th1!0hum')
        stations = (0, 1, 2, 1, 1, 1, 1)
        catalogue = {(st, code): sid for sid, (st, code) in enumerate(zip(stations, codes), 1)}
        bucket = 2_000_001_600
        now = bucket + 120
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE sensor_observation(timestamp_utc, sensor_id, value)')
            pairs = [(359, 1), (270, 270), (90, 270), (99, 99),
                     (0.6, 1.2), (10, 10), (100, 100)]
            db.executemany('INSERT INTO sensor_observation VALUES(?,?,?)', (
                (bucket + minute * 60, sid, value)
                for sid, pair in enumerate(pairs, 1) for minute, value in enumerate(pair)
            ))
            result = publisher.compare_data(db, catalogue, now)
        for period in ('24h', '7d'):
            data = result['periods'][period]
            i = next(i for i, t in enumerate(data['t']) if t >= publisher.iso(bucket + 60))
            self.assertEqual([data[f'wind_direction_deg_{st}'][i] for st in range(3)],
                             [0.0, 270.0, None])
            self.assertEqual(data['rain_rate_mm_h_1'][i], 1.2)
            self.assertEqual(data['dew_point_c_1'][i], 10.0)
            self.assertIsNone(data['dew_point_c_0'][i])
            self.assertIsNone(data['wind_direction_deg_0'][i - 1])
