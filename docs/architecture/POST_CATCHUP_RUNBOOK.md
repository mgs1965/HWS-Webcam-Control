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
7. **12–13 Dec.** Verify the 8-day counter-history retention.
8. **After a few days of normal running.** Free about 59 GB with `ops/pi_cleanup_data.sh --purge` (deletes `_retired-20261210`).

Parked: back up `WDExtract/` (about 32 GB) to the NAS; decide whether sun-heated peaks (2025-04-30, September 2023) count as bad data.
