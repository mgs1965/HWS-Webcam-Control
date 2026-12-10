Reference copies of the units installed by hand on the production Pi (not deployed by install.sh).
Collector: weather/weather_collector.py (= meteobridge/tools/weather_collector_v3_3.py).
Publisher: weather/dashboard.py (= meteobridge/tools/sqlite_weather_json_publisher_v1_2.py).

`meteobridge-wittboy-rain.timer` runs the collector's `--wittboy-rain-hour` mode
at three minutes past each UTC hour. It writes only the previous completed
hour's timestamped `rain1!1total` archive records, leaving missing minutes and
nonzero increments immediately after missing records unwritten. The ordinary
collector still treats rolling `sum1` as diagnostic only. This does not backfill
earlier hours missed while the timer was off.
