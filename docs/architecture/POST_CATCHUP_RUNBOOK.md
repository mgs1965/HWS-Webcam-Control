# After the back-fill catch-up finishes

The catch-up (`backfill_sqlite_v3_missing.py --commit --budget 2000`) runs in a terminal on the Pi. It prints `PROGRESS` lines (releases from V.12) and a final `TOTAL ...` line, and writes `/mnt/weathercam/logs/weather_backfill_status.json` only when it ends. Do not start any of the steps below while it is running.

1. **Confirm it finished.** `ssh pi 'pgrep -af backfill_sqlite_v3_missing'` returns nothing, the `TOTAL` line shows `errors=0`, the status file exists, and `systemctl --failed` is empty.
2. **Check the database.** `sqlite3 -readonly /mnt/weathercam/data/harpenden_weather.db 'PRAGMA integrity_check'` returns `ok`.
3. **Install the release.** Run the installer from the release zip (see `DEPLOYMENT.md`). This publishes the new feeds (`weather_graphs.json`, `weather_wind_rose.json`, `weather_daily_series.json`, `weather_records.json`, `<page>.data.json`).
4. **Enable the back-fill timer** (only on V.12 or later: V.10 and V.11 re-finalise days with NULL rain and wipe `daily_summary.rain_mm`).
   ```
   sudo sh -c 'echo HWS_BACKFILL=1 >> /etc/weathercam/dashboard.env'
   sudo systemctl enable --now weathercam-backfill.timer
   ```
5. **Final legacy clean-up.** `ops/pi_cleanup_legacy.sh --apply --include-checkpoint-backup`.
6. **Watch for a day.** The health page back-fill row shows the status file; confirm no failed units and that the 03:00 and 03:20 backups ran.
7. **12–13 Dec.** Verify the 8-day counter-history retention. **Done 12 Dec:** the oldest row sat exactly on the 8-day cutoff (4 Dec 17:14 UTC).
8. **After a few days of normal running.** Free about 59 GB with `ops/pi_cleanup_data.sh --purge` (deletes `_retired-20261210`).

Parked: back up `WDExtract/` (about 32 GB) to the NAS; decide whether sun-heated peaks (2025-04-30, September 2023) count as bad data.

## Longer look-back (V.13 or later)

The back-fill looks at the last 30 days by default. To fill an older gap (up to 120 days) once, add `--lookback-days N` to the manual command, for example `--lookback-days 45 --budget 2000`. Meteobridge returns "no data" for minutes it never recorded (mostly daytime sensor dropouts), so those gaps cannot be recovered. Hours where a run inserted nothing are not retried for 14 days.

The status file also records `coverage_7d_pct`, `coverage_30d_pct` and `low_days_30d`; the health page raises a "Weather data coverage" check when the 7-day figure is below 95%.
