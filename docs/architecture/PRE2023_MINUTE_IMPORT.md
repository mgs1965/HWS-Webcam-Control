# Importing pre-2023 minute data (2026-12-11)

**Status: done as option 1, a separate read-only archive database.** See "Implemented" below. The rest of this page is the original feasibility analysis.

## Implemented

- `tools/build_archive_db.py` streams the Weather Display CSV into `/mnt/weathercam/data/harpenden_weather_archive.db` (same `sensor_observation` schema and the same Davis sensor ids as the live DB, source `WEATHER_DISPLAY_CSV`, one `import_batch`). It is resumable and safe to re-run.
- Mapping: `th0temp`, `th0hum`, `thb0seapress` (the extract's pressure is sea level and joins the live series without a step), `wind0avgwind` (average speed), `wind0wind` (gust), `wind0dir`, `sol0rad`, `uv0index`, `thb0temp`, `rain0total` (daily counter) and `rain0rate` (mm in the interval x 60 / interval minutes). Out-of-range values are dropped. Only rows before 2023-01-01 UTC are imported.
- The publisher attaches the archive read-only (`--archive-db`, default path above) and the quality feed then includes the pre-2023 months. The live DB and the dashboard queries are unchanged.
- `hws-sqlite-backup.sh` copies the archive to the NAS once (`harpenden_weather_archive-*.db.gz` plus checksum), not nightly.


## What exists

- **Source:** the Weather Display extract `2011_2022_normalised.csv` (5,029,559 rows, one per minute, Davis VP2 Plus, Dec 2011 to March 2023): temperature, humidity, dew point, pressure, wind speed/gust/direction, rain, solar, UV, plus extra channels as JSON.
- **Quality:** per-year completeness is only about 65–76% (for example 2018 is 75.5%, 2019 is 65.1%). The gaps are in the source logs themselves, so the import adds history but no extra completeness.
- **Meteobridge:** keeps minute history back to 1 January 2023 (measured 11 Dec 2026), so it cannot supply anything older. The DB already holds Davis minutes from January 2023.

## Size

- The DB holds about 46 M observation rows in 3.4 GB (about 74 B/row).
- The import adds roughly 13 sensors × 5 M minutes = about 65 M rows, about 4.8 GB, taking the DB to about 8 GB.
- Nightly gzip backups would grow from about 0.95 GB to about 2.2 GB; 30 NAS copies would use about 66 GB. The Pi disk (58 GB, 34 GB free) can hold it, but the backup, restore test (needs 8 GB free in `/tmp`) and the quality-feed rebuild would all take roughly twice as long.

## Options

1. **Attached archive file (recommended).** Load into `harpenden_weather_archive.db` with the same `sensor_observation` schema, written once and read-only afterwards. The publisher and dashboard `ATTACH` it for history and quality pages; the live DB and its nightly backup stay small. The archive is backed up once, not nightly.
2. **Merge into the live DB.** One file, simplest queries, but +4.8 GB in every backup and slower recovery. Only worth it if single-file history is required.
3. **Leave as CSV/daily summaries.** Current state: daily summaries from 2011 are already in the DB; this loses only minute-level history before 2023.

## Work for either option

- Map the CSV columns to sensor codes (`th0temp`, `th0hum`, `thb0press`, `wind0avgwind`, `wind0wind`, `wind0dir`, `sol0rad`, `uv0index`, rain), with unit conversions as in `archive/import_weather_display.py` (kept for reference).
- Import with `INSERT OR IGNORE` into a new `source_system` (`WEATHER_DISPLAY_CSV`) and an `import_batch`, flagging rows as imported so they can be told from live data and removed again.
- Reconcile against `daily_summary` (they already agree on completeness) and spot-check rain totals.
- Extend the quality feed to treat pre-2023 sensor starts correctly (it already scores each sensor from its own first month).
- Estimated effort: one session for the import and checks, plus the dashboard changes if the archive is attached.
