# Static site plan (draft)

Goal: replace the 5-minute full-site build in `weathercam_dashboard/dashboard.py` with static HTML/JS that reads small JSON feeds in the browser. The existing publisher stays running as the fallback until each page is proven.

## Where things stand

- `sqlite-weather-publisher` (every 60 s) already writes the feeds below to `/mnt/weathercam/logs/`.
- `weathercam-dashboard` (every 5 min) renders ~25 templates, injecting a JSON blob at `__DATA__` and the menu at `__NAV__`, then FTP-uploads the result.
- Only 4 feeds are fetched by pages today (`weather-live.json`, `weather_rainfall_daily/minute.json`, `weather_stations_compare.json`). Every other page depends on its `__DATA__` blob.
- **Proven:** `rainfall.html`, `mobile.html`, `compare.html` and `records.html` render completely (tiles, charts, year table, wettest days) from feeds alone. Build it with `tools/static_preview.py --feeds <dir> --serve`.

## Feeds (publisher, 60 s unless noted)

| Feed | Size | Used for |
|---|---|---|
| `weather-live.json`, `weather_live.json` | 1 KB | current conditions |
| `weather-stations.json`, `weather_stations_compare.json` | 2 / 89 KB | per-station and comparison |
| `weather_station_minute.json`, `weather_station_series.json`, `weather_station_history.json` | 29 / 221 / 29 KB | live and short-term charts |
| `weather_rainfall_minute/today/daily.json` | 64 / 51 / 740 KB | rainfall page |
| `weather_daily_history.json`, `weather_station_daily_log.json` | 1.5 MB / 242 KB | graphs, records |
| `weather_qc_status.json` (daily, 00:20) | <1 KB | health |

`weather_daily_history.json` (1.5 MB) is the one to watch: fetch it only on pages that need it and serve it gzipped.

## Page order

1. **rainfall** – done in prototype; deploy first.
2. **mobile** – done in prototype. It already polls `weather-live.json`; the template now fetches `dashboard_forecast.json` (already written to the logs directory by the existing build) when no embedded forecast is present. Existing build behaviour is unchanged.

**Out of scope:** `console.html` and `weather34.html` are a third-party deployment fed directly by Meteobridge. They must not be modified or migrated.
3. **compare, records** – done in prototype. Both fall back to a feed when no embedded data is present: `compare.html` reads `weather_daily_series.json` (daily rows as a list with `date`) and `records.html` reads `weather_records.json` (`legacy`, `records`, `year_records`). The preview tool derives both from `weather_daily_history.json`; in production the publisher must write them (records via the existing `records_data`).
   **graphs, wind** – done in the templates and preview, pending publisher deployment. `dashboard.py` now also writes `weather_wind_rose.json` (rose periods plus live weather) and `weather_graphs.json` (`graphs` and `pi`), and both are in the FTP upload list. `wind.html` fetches its feed when no data is embedded; `graphs.html` does the same with a synchronous request, because its tests and the rest of its script rely on globals. The feeds only exist on the Pi after the next release is installed, so the preview needs them copied from a build.
   Data check resolved 2026-12-10: the 54.5 °C was a stuck sensor (1–5 July 2022). The DB was repaired (`ops/fix_2022_07_stuck_temperature.py`, plus `ops/fix_isolated_sensor_glitches.py` for 17 further single-minute glitches), and records ignore daily temperatures outside −30..45 °C.
4. **almanac, forecast, radar, webcam, news, reports, info pages** – need new small feeds (sun/moon is deterministic and can be computed client-side; news/reports from a single `site.json`).
5. **health pages** – last, they read Pi and webcam state that has no feed yet.

## Work per page

1. Move the `__DATA__` fields it uses into a feed (or a new `*.json` written by the publisher).
2. Change the page to fetch that feed and re-poll at the feed's refresh rate.
3. Preview locally with `tools/static_preview.py`, compare with the live page.
4. Upload the static page alongside the existing one under the same file name only after the check; keep the old build for rollback.

## Gates before deploy

- Back-fill catch-up finished, timer enabled and healthy.
- Legacy cleanup applied.
- 8-day counter-history retention verified (12–13 Dec).

## Rollback

The current `weathercam-dashboard` build is untouched; disabling a static page means re-enabling its entry in the existing build. No database or collector change is required.

## Remaining content pages (2026-12-10)

Almanac, forecast, radar, webcam, news, reports and about/info now render from feeds in the preview. Mechanism: `HWS.page()` (and forecast and info, which parse their own data) load `<page>.data.json` with a synchronous request when no data is embedded. `dashboard.py` writes those files for `DATA_PAGES` and also `weather_daily_series.json` and `weather_records.json` (used by reports, compare and records); all are in the FTP upload list (`STATIC_FEEDS`). Until the new release is installed, `tools/static_preview.py` reads each page's data from the embedded JSON of the already published HTML. Left: health pages, and deployment (gated on the Pi catch-up and a release).

Health page: `health.html` (the `dashboard.html` template) falls back to a synchronous fetch of `dashboard-data.json`, which the publisher already writes and uploads. The preview lifts it from the published health page until then. Raw health data is public on the static site only if the site is published that way; consider access control before deployment.

## Staged deployment runbook (2026-12-11)

Nothing below has been run; every step is gated and reversible. Do not touch `console.html` or `weather34.html`.

1. **Gates** (all must hold): back-fill catch-up finished and `weathercam-backfill.timer` healthy; `ops/pi_cleanup_data.sh` legacy clean-up applied; 8-day counter retention verified (12–13 Dec); a release installed that writes every feed in `STATIC_FEEDS`.
2. **Confirm feeds exist and are fresh** on the Pi in `/mnt/weathercam/logs/` (`<page>.data.json`, `weather_daily_series.json`, `weather_records.json`, `weather_wind_rose.json`, `weather_graphs.json`, `weather_data_quality.json`).
3. **Preview locally** against copies of those feeds: `python3 tools/static_preview.py --out DIR --feeds DIR --serve 8096`, and compare each page with the live one.
4. **Upload one page at a time**, in the order above (rainfall, mobile, compare, records, graphs, wind, then content pages, health last). Before each upload save the live file (`curl -o rollback/<page>.html http://www.harpendenweatherstation.co.uk/<page>.html`); upload the static page under the same name; check it in a browser and that its feed loads (HTTP 200, no console errors).
5. **Rollback** a page by re-uploading its saved file, or simply wait for the next `weathercam-dashboard` run (every 5 minutes), which rewrites every page from the existing build. No database or collector change is involved.
6. **Health page**: `dashboard-data.json` is public once the static health page is. Decide on access control (Apache basic auth on `/dashboard-data.json` and `/health.html`) before step 4 for that page.
7. When all pages are proven, stop re-uploading them from the existing build (keep the build itself for a release cycle as the fallback).

## Stage 1 switch (2026-12-12)

Feeds were checked on the Pi (all fresh in `/mnt/weathercam/dashboard/`). The live `rainfall.html` embeds 4.6 MB of graph data that the page does not need; the static version is 16 KB plus the feeds it already fetches. The existing build re-uploads every page every 5 minutes, so a manual upload would be overwritten. Instead `DASHBOARD_STATIC_PAGES` (comma-separated page names, empty by default) makes the build publish those pages without the embedded blob. Enable with `DASHBOARD_STATIC_PAGES=rainfall.html` in `/etc/weathercam/dashboard.env`; roll back by removing the line (the next run, within 5 minutes, restores the embedded page). Only use it for pages proven from feeds (rainfall, mobile, compare, records).

## Cutover (V2026.12.12.04)

All code is released but inert until `/etc/weathercam/dashboard.env` has:

    DASHBOARD_STATIC_PAGES=all          # every page except console/weather34 becomes a small static shell
    DASHBOARD_MIN_INTERVAL_SECONDS=900  # heavy build at most every 15 min (timer stays 5 min)

Then re-run `install.sh` (it enables `weathercam-feeds.timer` when `DASHBOARD_STATIC_PAGES` is set). The light job (`dashboard.py --feeds-only`, every 60 s) uploads only changed rainfall, stations and forecast feeds. Uploads are hash-skipped (`.upload_state.json`, reset daily); big feeds are throttled (`weather_graphs.json` 15 min, `weather_daily_series.json` 1 h).

Rollback: remove the two env lines and `systemctl disable --now weathercam-feeds.timer`; the next build re-embeds all data.

## Re-architecture (decided 2026-12-12): no live change until complete

Live site stays on the 5-minute build until all steps below are done and verified together. Order: (2) health split into a small `health.json` plus daily history; (3) page-data feeds (`indexnew`, almanac, forecast, news, webcam) from their producers; (4) graph feeds split by period (24h/7d/month/year-YYYY); (5) retire page generation from `dashboard.py`. `dashboard-data.json` is 1.4 MB, mostly `weather_series` (241 KB), `data_quality` (136 KB), `series` (133 KB) and `modes` (76 KB), none of which are live status.

## Delivered in V2026.12.12.05 (still inert until cutover)

- `daily/<year>.json` + `daily/index.json` (per-year, nulls stripped, index carries a version per year so closed years upload once). `weather_graphs.json` drops `daily` (5 MB -> 150 KB). Graphs, compare and reports load years on demand via `HWS.dailyYear/dailyAll`.
- `health.json` (about 20 KB live status) and `health-history.json` (slow data); the health page merges them. `dashboard-data.json` is still written for compatibility.
- `indexnew.data.json` trimmed from 250 KB to 40 KB.
- Not done: the build still computes everything in one pass (about 40 s CPU on the Pi: telemetry parsing, quality problems, scene records). With static pages and hash-skipped uploads each run now sends only a few small files, so it can stay at 5 minutes or be throttled with `DASHBOARD_MIN_INTERVAL_SECONDS`. Removing the compute itself needs incremental producers for health and insights.

## Live state (V2026.12.12.10)

- Cutover done (`DASHBOARD_STATIC_PAGES=all`); the heavy build stays at 5 minutes by choice (`DASHBOARD_MIN_INTERVAL_SECONDS` can throttle it; 900 cuts CPU and uploads by two thirds).
- Light job every minute: rainfall/station feeds, `latest.jpg` and `status-live.json` (camera and upload age, overlaid on the health page's slower snapshot).
- Every full publish logs `[PUBLISH] uploaded N files (X KB)` and writes `publish_summary.json` (shown on the health page). Failed uploads retry 3 times; an alert fires after 45 minutes without a successful upload.
- Every page except health/console/weather34 shows a banner when `weather-live.json` is 15+ minutes old.
- Watchdogs in `alerts.py`: dropped channel, stuck-zero wind versus another station, humidity cross-check, publish stall.
- Known-bad observations are hidden, not deleted: `tools/flag_observations.py` sets bit 16777216 (`SUSPECT_CONFIG_OUTAGE`) in `sensor_observation.quality_flags`; live series feeds skip flagged rows. Dry run by default; `--clear` reverses it. Precomputed daily summaries are not recalculated. Pre-flag backup: `/mnt/weathercam/data/pre-flag-20261212.db`.
- Done since: the heavy 5-minute build is replaced by a per-minute cached build (`memo()` sections, `publish_cycle()`), the slow quality and problem scans run in the alerts job, per-station rolling 30-day quality, year-on-year overlays and offline caching are in place.
- Still open: retire the remaining page generation in `generate()`, access control for `health.html` and `dashboard-data.json`, and a shared `stations.json`.
