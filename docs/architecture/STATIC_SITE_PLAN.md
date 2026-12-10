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
