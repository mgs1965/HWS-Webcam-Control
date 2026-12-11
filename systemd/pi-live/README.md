Reference copies of the units installed by hand on the production Pi (not deployed by install.sh; the collector and publisher scripts they run are copied into /mnt/weathercam/weather by install.sh, but a running collector is not restarted).
Collector: weather/weather_collector.py (= meteobridge/tools/weather_collector_v3_3.py).
Publisher: weather/dashboard.py (= meteobridge/tools/sqlite_weather_json_publisher_v1_2.py).

`meteobridge-wittboy-rain.timer` runs the collector's `--wittboy-rain-hour --rain-hours 3` mode
at three minutes past each UTC hour. For all three gauges (Davis `rain0total`, Wittboy `rain1!1total`,
Tempest `rain2!0total`) it copies Meteobridge's exact per-minute rain history for the last three
completed hours, so a missed run heals itself. Missing minutes and nonzero increments immediately
after missing records are left unwritten. The ordinary collector still treats rolling `sum1` as
diagnostic only. For a longer gap run it by hand with a larger `--rain-hours` (up to 2000).

`weathercam-backfill.timer` (in `systemd/`, installed by `install.sh`; enabled only when `HWS_BACKFILL=1`) runs `backfill_sqlite_v3_missing.py` every six
hours. It finds UTC hours in the last 30 days with fewer than 60 canonical
minutes for all 46 sensors the live collector writes (Davis 15, Wittboy 16, Tempest 15; the four rain-total counters are excluded as the collector disables them), fetches only those
hours from Meteobridge and inserts absent minutes (never updating existing
rows; differing values are counted as conflicts). It skips the newest three
hours, caps each run at 400 requests, and does not retry an attempted hour for
three days. Dry run (no requests, no writes):
`python3 backfill_sqlite_v3_missing.py --db <db>`. Needs
`source_system` METEOBRIDGE_LIVE_RECOVERY; creates `hws_backfill_hour_attempt`.
After inserting, it re-runs `finalise_daily_summary.py --date D` for each completed UTC day that gained rows (skip with `--no-finalise`), which upserts that day's daily and monthly summaries; the script must sit beside `finalise_daily_summary.py` in the weather directory.
