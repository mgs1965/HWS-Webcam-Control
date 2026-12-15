#### V2026.12.15.05
- Show indoor and outdoor humidity on Home and remove coordinates from About and Station.

#### V2026.12.15.04
- Allow bulk daily re-finalising to skip the whole-database check

#### V2026.12.15.03
- Rebuild missing sea-level pressure from station pressure across gaps of up to 6 hours

#### V2026.12.15.02
- Alert when a Davis transmitter reports a low battery for hours

#### V2026.12.15.01
- Fill gaps up to 10 minutes on slow Davis channels (pressure, UV, solar), flagged, history and hourly catch-up

#### V2026.12.14.06
- Carry single-minute gaps up to 160 s on slow sensors (UV, solar)

#### V2026.12.14.05
- install.sh restarts the collector only when its code or unit changed

#### V2026.12.14.04
- Carry single-minute gaps on slow Davis sensors (pressure, UV, solar): collector limit 120 s, backfill fills the same gaps

#### V2026.12.14.03
- Trickle backfill batch raised to 10 requests; docs and unit descriptions tidied

#### V2026.12.14.02
- Catch-up backfill runs hourly now that it has caught up

#### V2026.12.14.01
- Database backup retries the NAS copy and raises an alert if it still fails

#### V2026.12.13.11
- Move the slow data-quality scans into the 5-minute alerts job so the per-minute build only reads their cached results

#### V2026.12.13.10
- Log which cached build sections are rebuilt and how long they take

#### V2026.12.13.09
- Replace the 5-minute heavy build with a cheap per-minute build: slow camera analysis is cached, data feeds upload every run, gallery and pages every 5 minutes; separate light feed job retired

#### V2026.12.13.08
- Backfill: mirror indoor temp (thb0temp) from Ecowitt master channel

#### V2026.12.13.07
- Backfill: skip Davis console temperature (unreliable Meteobridge history)

#### V2026.12.13.06
- Health: colour the 30-day quality strips

#### V2026.12.13.05
- Collector retries on 504; 2-day catch-up backfill every 20 min

#### V2026.12.13.04
- Health: rolling 30-day data quality per station

#### V2026.12.13.03
- Back-fill only counts/fetches active channels (skip dormant 60d, Ecowitt lightning is event-sparse)

#### V2026.12.13.02
- Nightly back-fill covers last 30 days (outages); trickle job covers the wide history

#### V2026.12.13.01
- Low-impact trickle back-fill timer (opt-in HWS_BACKFILL_TRICKLE=1)

#### V2026.12.12.13
- Fix live rain today (Meteobridge rain0total-daysum; sum@D0 returned 0)

#### V2026.12.12.12
- Mobile fix: rainfall tables scroll inside their cards

#### V2026.12.12.11
- Per-station channel panel, offline JSON cache, previous-year overlay

#### V2026.12.12.10
- Reversible observation flag tool; live feeds hide flagged observations

#### V2026.12.12.09
- Per-minute latest.jpg and camera status upload, upload retry, publish-stall alert

#### V2026.12.12.08
- Upload summary per publish run, site-wide stale-data banner

#### V2026.12.12.07
- Config-change and stuck-wind watchdogs; humidity cross-check

#### V2026.12.12.06
- Strip null values from per-year daily feeds; plan update

#### V2026.12.12.05
- Static site: per-year daily feeds, slim graph feed, health.json split, leaner home data

#### V2026.12.12.04
- Static site cutover: hash-skip uploads, light feeds job, min interval, full static pages

#### V2026.12.12.03
- Static site stage 1: optional DASHBOARD_STATIC_PAGES switch (off by default)

#### V2026.12.12.02
- Records: gust tolerance loosened to 45 mph

#### V2026.12.12.01
- Backfill runs once a night (150 requests); collector polls every 60 s

#### V2026.12.11.19
- Backfill runs at night with a gentler request rate

#### V2026.12.11.18
- Live collector polls every 30s and carries slow-sensor readings across empty minutes

#### V2026.12.11.17
- Backfill service timeout 2h

#### V2026.12.11.16
- Backfill optimisation

#### V2026.12.11.15
- Davis battery names, rain-at hour re-collection

#### V2026.12.11.14
- Fix publisher crash for lightning battery unit

#### V2026.12.11.13
- Ecowitt lightning sensor battery

#### V2026.12.11.12
- Health page shows Ecowitt array, capacitor and level

#### V2026.12.11.11
- Tempest and Ecowitt battery voltage collector

#### V2026.12.11.10
- Battery flags for Ecowitt and Tempest

#### V2026.12.11.09
- Fix 7-day/month rain graph; merge greenhouse+soil battery unit

#### V2026.12.11.08
- Sensor battery/signal health collection; graph rain falls back to minute counter

#### V2026.12.11.07
- Graphs from SQLite: complete 7-day and month series, rain accumulation

#### V2026.12.11.06
- Collect exact minute rain for Davis and Tempest as well as Wittboy

#### V2026.12.11.05
- Rain records: heaviest 10 minutes and 1 hour

#### V2026.12.11.04
- Records page: drop the duplicate year-to-date tile and the unreliable rain-rate record

#### V2026.12.11.03
- Records: wider wind tolerance, solar capped below the solar constant

#### V2026.12.11.02
- Records: spike-proof all-time records (neighbour agreement), one merged all-time tile, rain rate, warmest night, coldest day

#### V2026.12.11.01
- Release tool: auto date prefix from today (fixes wrong 12.10 prefix); stricter all-time record ranges

#### V2026.12.10.20
- All-time records: stricter solar, UV and wind plausibility

#### V2026.12.10.19
- All-time records: tighter plausibility ranges for wind, solar and UV

#### V2026.12.10.18
- Records page shows all-time minute records (live DB plus pre-2023 archive)

#### V2026.12.10.17
- Pre-2023 minute history in a separate read-only archive DB (tools/build_archive_db.py), attached by the publisher for the data-quality months and copied to the NAS once by the SQLite backup.

#### V2026.12.10.16
- Installer now deploys collector, publisher, Wittboy rain and SQLite backup units; collector watchdog, per-station quality and cross-station alerts; Davis radio link on Data quality page; back-fill covers all Meteobridge history (to Jan 2023); finaliser gap report; daily record fix

#### V2026.12.10.15
- Data quality page is now per station (Davis VP2 Plus, Ecowitt, Tempest) and per sensor, scored from each sensor's own start; lightning and rain counters are not scored; installer now deploys the weather publisher

#### V2026.12.10.14
- New Data quality page in the Health section showing completeness for every year and month in the database

#### V2026.12.10.13
- Back-fill --lookback-days option, longer retry for hours Meteobridge cannot supply, weather coverage in status and health checks

#### V2026.12.10.12
- Fix finaliser wiping daily rain on re-finalise; back-fill progress logging and real attempt stamps; static pages and data feeds

#### V2026.12.10.11
- Docs and tooling: soil/greenhouse sensor mapping, completeness_pct definition, static-site plan, rainfall static preview tool, Pi legacy cleanup script (not run automatically)

#### V2026.12.10.10
- Back-fill budget counts Meteobridge requests only, so skipped offline station-hours no longer use it up

#### V2026.12.10.09
- Back-fill finds the daily-summary finaliser in the release tree

#### V2026.12.10.08
- Back-fill fetches biggest gaps first and adds a read-only --probe diagnostic

#### V2026.12.10.07
- Back-fill: skips sensors with no history, spends one request per offline station-hour, lists incomplete hours per sensor in the dry run

#### V2026.12.10.06
- Reorganised: tests moved to tests/, release tooling to tools/; superseded publisher and one-off tools archived

#### V2026.12.10.05
- Archived the one-off Weather Display import tools

#### V2026.12.10.04
- Repository clean-up: retired recovery framework moved to archive/, junk and backup files removed, CI simplified

#### V2026.12.10.03
- Automatic Meteobridge gap back-fill: every six hours, finds missing minutes in the last 30 days for all 46 Davis, Wittboy and Tempest sensors the collector writes, inserts only absent minutes and re-finalises the affected daily and monthly summaries (enable with HWS_BACKFILL=1)

#### V2026.12.10.02
- Annual, monthly and weekly timelapses no longer log a false 'stream copy failed' warning: the join check now tolerates the small frame-rate drift of concatenated sample clips

#### V2026.12.10.01
- Add station wind direction and dew point comparisons; verify Wittboy wind and collect archived rainfall

#### V2026.12.09.01
- Fix annual timelapse timestamp failures with a validated re-encode fallback

#### V2026.12.04.12
- Dashboard keeps up to 6500 days of daily history so all 15 years (2011 onward) appear in graphs and on-this-date stats

#### V2026.12.04.11
- Daily history feed also carries ground temperature, so Daily by year and Monthly by year charts use all years

#### V2026.12.04.10
- Today in Harpenden and long-term daily statistics now use the full SQLite daily_summary history (2023 onward) via a new weather_daily_history.json feed; redeploy the publisher script to the Pi

#### V2026.12.04.09
- Stations graphs: rain accumulated is now estimated from each station's rain rate, because the collector does not write rain totals

#### V2026.12.04.08
- Stations graphs: Difference vs Davis view, CSV export for the Stations tab, and accumulated rain per station (publisher feed now includes rain_mm buckets; redeploy the publisher script to the Pi)

#### V2026.12.04.07
- Graphs page: new Stations tab overlays Davis, Wittboy and Tempest (temperature, humidity, pressure, wind, gust, rain rate, solar, UV) from a new weather_stations_compare.json feed written by the SQLite publisher

#### V2026.12.04.06
- Installer no longer installs or starts a second collector or publisher; only refreshes the QC and daily-summary scripts and units, and ships the collector and publisher sources for reference

#### V2026.12.04.05
- Ship the SQLite v3 weather backend: collector, JSON publisher, nightly summary and QC scripts and schema are now in the release, and install.sh installs their scripts and systemd units (replaces the stale meteobridge-direct-v3 unit)

#### V2026.12.04.04
- Meteobridge SQLite v3 live weather feed, rainfall history with provenance and intraday cumulative series, field-level station health, nightly QC status and logical indoor temperature mapping

#### V2026.12.01.03
- Reports tab: daily capture completeness graph now has a month selector to view history

#### V2026.12.01.02
- Fix dashboard losing camera telemetry after the monthly file is compressed (reads .csv.gz); fixes red Activity bar and gaps in camera graphs at month start

#### V2026.12.01.01
- Health pages restructured: diagnostics on Overview; webcam page with full-width image, 48-period activity bars, image-quality graphs and mode performance; Pi graphs tab on Graphs; Advanced, Trends and Archive tabs removed with Current details, Events, Reports, Weather and Insights promoted; Pi and FTP storage tile; FTP inventory and orphan marker cleanup (annual timelapses kept)

#### V2026.11.29.01
- Display pressure in millibars, remove the Yesterday webcam card, and add indoor temperature to current readings and graphs.
- Sample week-, month- and year-to-date timelapses every minute, five minutes and hour respectively. Retain completed weekly videos for five weeks, monthly videos for twelve months, and annual videos indefinitely, with FTP cleanup.
- Add Meteobridge graphs and station details, and consolidate health pages with clearer missing-data states and redirects from previous addresses.

#### V2026.11.26.01
- Record Pi health snapshots every 15 minutes

#### V2026.11.25.11
- update.sh and backup.sh no longer show a permission error when the log folder is not writable

#### V2026.11.25.10
- Health page: status banner, Pi and backup card, ages, uploads, 24h history, events, disk forecast, sensor checks, quick actions; removed dashboard image overlay

#### V2026.11.25.09
- Site pages show the camera's newcam.jpg (uploaded every frame) refreshed every 10s, falling back to latest.jpg

#### V2026.11.25.08
- Publish V2026.11.25.08

#### V2026.11.25.07
- Pi health storage/power/last backup/update tiles, remote backup pruning, restore.sh, weekly digest, ftp. prefix and ftps:// for backups, tests split by area, docs refresh

#### V2026.11.25.06
- Fix backup failing when logs change during archiving

#### V2026.11.25.05
- Backups via FTP (curl) and optional second destination, strapline in title gold

#### V2026.11.25.04
- Strapline under logo, news driven by editable file, automatic updates, off-Pi backups, storage/power health alerts, selftest.sh and CI

#### V2026.11.25.03
- New HWS logo on every page, icon and share card; 'Keeping an eye on the weather!' strapline in each page header

#### V2026.11.25.02
- Merge V55.13 updater fixes; accept dotted date versions (YYYY.MM.DD.NN) in release, install and update scripts

#### V2026-11-24-01
- Use daily summaries when detailed trend samples are missing

#### V55.13
- update.sh reads GITHUB_TOKEN from the root-only dashboard.env via sudo

#### V55.12
- Live webcam shows the whole image with its overlay; all pages 1550px wide; CSV download on Graphs, Rainfall and Records; health alerts (alerts.py); one-command release.py and Pi update.sh; version-neutral install/rollback/verify scripts; shared page helper and tidied stylesheet; headless-Chrome smoke test

#### V55.11
- Greenhouse soil labels everywhere; About page shows project version.

#### V55.10
- Live webcam tile double width; header picture shows moon and tree top; webcam direction note; Greenhouse soil labels.

#### V55.9
- Webcam page shows full image; HWS Health removed from menu and linked from the logo; Live webcam tile matches Records tile height; Rainfall graphs laid out like Graphs; click any graph to enlarge.

#### V55.8
- Pages 1500px wide; Meteobridge health graphs match Pi Health; slightly shorter webcam image; pages open scrolled to top.

#### V55.7
- Moved the Live page last-reading line below the header, as on Home.
- Removed the keogram image from the Home page (still on the Archive).

#### V55.6
- Fixed all pages to a common 1300px width (Mobile excluded) so the header banner is the same on every page.

#### V55.5
- Added a sunset and full-moon banner behind the logo and title on every page header.

#### V55.4
- Doubled the logo size and switched the whole site to Verdana.
- Fixed the Weather34 console frame so the page scrolls to the footer (resize once, capped at 2400px).
- Footer disclaimer now breaks after "depend".

#### V55.3
- Added selectable-year daily and monthly Meteobridge health trends using available recorded and imported history.
- Monthly health trends average available daily values, use the last uptime reading, and preserve signal extrema.

#### V55.2
- Reduced the Weather34 frame fallback height and allowed automatic resizing to shrink or grow with same-origin content.
- Unified health view and detail navigation, made button fonts consistent and added Wind to the Satellite page.

#### V55.1
- Added Meteobridge base-board and RF-board temperatures, including daily history and backfill for board and extra weather sensors.
- Enlarged the Weather34 console frame and adjusted its height for same-origin content.
- Consolidated Meteobridge health graphs, clarified signal units and source details, and aligned health and radar navigation.

#### V55.0
- Corrected Meteobridge uptime to hours and soil wetness to centibars; added signal minimum/maximum health trends.
- Corrected station coordinates for dashboard astronomy, forecast and camera solar calculations.
- Added selected-year daily and monthly graph views, selected-year rainfall totals, additional live sensor readings and a Weather34 console page.
- Added Meteobridge health sensors and trends, and unified health navigation and footer donation text.

#### V54.9

- Retry transient Meteobridge failures with configurable timeouts; backfill pauses between requests and saves progress on interruption.
- Show the last reading time, age and persistent stale/offline warning; do not overwrite the live upload during dashboard publication.
- Move health links into the dashboard menu, rename Live to Current and remove the duplicate Camera Dashboard button.
- Document secure credential rotation, deployment and rollback.

#### V54.8

- Fixed dashboard publication overwriting live weather with an empty or older snapshot; retain the last timestamped reading when the station is unavailable.
- Shared logo/title, ordered button navigation with current-page highlight, and station disclaimer on every page. About includes Station; Data and Home's More tile are removed.
- HWS Health uses the camera dashboard layout with Meteobridge checks and links to detailed health pages. Satellite imagery is accessible from Radar.
- Fixed compact keogram dates and live refresh fallback.
- Calendar-month filters, selectable rainfall/graph years, expanded Compare charts and wider Records cards.
- Add and publish news locally using `dashboard.py --add-news TITLE --news-text TEXT --upload`; entries persist in the logs directory.

#### V54.7

- Meteobridge data: backfill and daily recording now include average temperature, humidity high/low, dew point high/low, average pressure, average wind, wind chill low, heat index high, peak solar and UV, sunshine hours, peak rain rate, max pressure and gust. Re-run `--backfill` after installing.
- Six new daily charts on Graphs (year) and extra CSV columns on Reports.
- Fixed Meteobridge health page showing unknown readings; new Wind sensor check (flat battery).
- Webcam keogram: clicking a thumbnail swaps it into the large slot, with dates shown.

#### V54.6

- Faster live data: weather fetch every 30 s and live-file upload every 30 s by default (was 60 s / 120 s), so the live tiles are about 30-60 s old.
- Site chooser links to the original and new sites use absolute http URLs.

#### V54.5

- Meteobridge-only: all clientraw code, settings and the raw-data/source-comparison views removed (`CLIENTRAW_URL`, `HWS_CLIENTRAW_ENABLED` are ignored; `HWS_METEOBRIDGE_URL` is required).
- New "Live fields" health check flags blank core readings. Meteobridge credentials also load from the environment outside the main loop.
- Removed dead chart code from several pages.

#### V54.4

- All graphs now have y-axis scales, x-axis ticks and legends (rainfall, compare, console, home sparkline); wind rose has a speed-band legend and ring scales.
- Sunshine hours fixed (the station reports minutes). Lightning row hidden when there is no lightning sensor.
- Live rain today reads `rain0total-sum@D0`.

#### V54.3

- Rainfall page fixed: 24 h rain-rate chart reads the right data; `--backfill` falls back to `rain0total-daysum` and refills days missing rain (re-run `weather_station.py --backfill`).
- Reports: monthly/yearly rain-days total is now a sum. Records, tiles and mobile no longer overspill.
- Pi health: axis scales on charts and a readable disk forecast. Mobile page polls live data immediately.
- Camera dashboard tiles follow the site theme. Station page shows Davis Vantage Pro 2 Plus with UV and Solar sensors.
- New Donate page with PayPal button (`DASHBOARD_PAYPAL_BUTTON_ID` to override); `donate.php` redirects to it.

#### V54.2

- Home page loads live weather immediately, shows a "data is N minutes old" warning when the station goes quiet, trend arrows with 24 h high/low on temperature and pressure, live alert banner, and a "Share today's weather" link.
- Weather alerts for frost, strong gusts and heavy rain, by email (SMTP) and/or ntfy push, once per 6 hours per alert; thresholds and settings in `dashboard.env.example`.
- `share.png`: auto-generated 1200x630 social card of the current weather (needs Pillow).
- New `compare.html`: overlay any two months or years (daily highs, cumulative rain, summary table).
- Reports can be printed or saved as PDF; print stylesheet for all pages.
- Mobile layout polish; PNG logo and favicon.

#### V54.1

- New `index.html` site chooser in the racing-green theme: tiles for the original site (`indexold.php`) and the new site (`indexnew.html`), a short note that the new site is under development, and a feedback box that emails info@harpendenweatherstation.co.uk. Rename the old site's `index.php` to `indexold.php` on the server.
- Copyright footer "© 2026 Mark Sanders · Contact Me" on every page, including the camera dashboard.

#### V54.0

- New pages: `news.html` (49 entries imported from the old site, plus your own via `DASHBOARD_SITE_CONTENT` `news`), `rainfall.html` (rain rate, daily, monthly, cumulative by year, year table, wettest days, built from the Meteobridge backfill), `wind.html` (speed-banded wind rose for 24 h, 7 d, 30 d), `mbhealth.html` (Meteobridge link, clientraw comparison, history coverage) and `pihealth.html` (CPU, memory, disk, uptime and trends).
- Home page (`indexnew.html`): "Today in Harpenden" line (day length and this date in earlier years), latest news, sunrise and sunset highlight videos, racing-green theme, logo and keogram banner.
- Daily timelapse now also builds `sunrise_YYYYMMDD.mp4` and `sunset_YYYYMMDD.mp4` (±60 min, `HWS_HIGHLIGHT_MINUTES`) and uploads them with `latest_sunrise.mp4`/`latest_sunset.mp4`.
- Scene log records wind direction and gust, so the 7 and 30 day wind roses build up over time.
- Records page shows earlier records from the old site; `indexnew.html` stays unpublished-as-index and redirects stay opt-in.

#### V53.9

- Site pages to replace the old website: `index.html` (home), `webcam.html`, `radar.html`, `records.html`, `reports.html` (day, month and year tables with CSV), `almanac.html`, `data.html`, `health.html`; About shows news and donate text.
- Unit toolbar (°C/°F, mph/km/h, hPa/inHg) and dark/light theme, favicon, and a generated `redirects.htaccess` for old `.php` URLs.
- `weather_station.py --backfill` imports old Meteobridge daily history into `weather_station_archive.json`; graphs and records use it, keeping up to about 11 years of daily rows.
- `DEPLOYMENT.md` documents the cut-over from the old site.

#### V53.8

- Wind direction is shown as 16-point compass names (N, NNE, NE ...) in the live strip, Weather tab, sparkline and source comparison.
- New `console.html`: live console (temperature, wind compass, pressure, rain, solar/UV, sun and moon, webcam, year records) refreshing from `weather-live.json`.
- New `graphs.html`: 24 hour, 7 day, 30 day and year charts, with a daily rainfall total. The daily log now records each day's rainfall (`rain_mm`), so year rainfall builds up from this release.
- New `forecast.html`: 8-day and 48-hour forecast from MET Norway (the data behind yr.no), cached for an hour (`DASHBOARD_FORECAST`, `DASHBOARD_FORECAST_REFRESH_MINUTES`); the camera computer needs internet access.
- New `about.html`, `station.html` and `mobile.html` (phone view); text can be customised with `DASHBOARD_SITE_CONTENT`.
- All pages share one navigation bar and are uploaded with the dashboard.

#### V53.7

- New Insights tab: quality forecast (next hour and after sunset), "why was quality poor?", lens-maintenance predictor, weather correlations, daily summaries, monthly and year-to-date statistics (persisted in `dashboard_daily_stats.json`).
- Smart events: rapid fog formation, sudden visibility collapse, sunset cloud break, heavy rain onset, possible snow.
- Weather tab: Temperature metric, live strip (`weather-live.json`, `HWS_LIVE_UPLOAD_SECONDS`), stale-station banner and recommendation; page auto-reloads every 5 minutes.
- `weather_station.py --diagnose` prints raw vs converted Meteobridge values for unit checks.

#### V53.6

- On start-up the weather service back-fills the local minute log (last hour) and daily log (last 30 days) from the clientraw hour/daily files, without overwriting real readings. Needs both `CLIENTRAW_URL` and `HWS_METEOBRIDGE_URL`; seed before setting `HWS_CLIENTRAW_ENABLED=0`.
- Meteobridge year records (`-ymax`/`-ymin`) confirmed working on the device.

#### V53.5

- New `HWS_CLIENTRAW_ENABLED` option (set 0) switches off the clientraw feed; the weather service then uses only the Meteobridge.
- Meteobridge-only mode keeps a local minute log and daily log, so hour charts, 1h trends and 30-day history build up from the Meteobridge readings (both modes record them).
- Year records are read from the Meteobridge (`-ymax`/`-ymin`, untested on the device).
- The raw "Weather data" tab and the source comparison need clientraw and stay empty when it is off.
- `CLIENTRAW_URL` is no longer required when `HWS_METEOBRIDGE_URL` is set.

#### V53.4 - 2026-11-21
- Weather: new "Source comparison" table on the Weather tab showing the clientraw value, the Meteobridge value, the difference and a match/differs result for each shared field (temperature, humidity, pressure, wind, gust, direction, dew point, rain, UV, solar, max gust, lightning). Useful for checking units.
- Weather station: saves both readings to `weather_station_compare.json` (`HWS_WEATHER_COMPARE_PATH`, `--compare-output`) whenever both sources are available. Restart the weather service after installing.

#### V53.3 - 2026-11-21
- Weather station: Meteobridge login support. Set `HWS_METEOBRIDGE_PASSWORD` (and `HWS_METEOBRIDGE_USER`, default `meteobridge`) in `/etc/weathercam/dashboard.env` when the Meteobridge answers HTTP 401; the log now hints at this.

#### V53.2 - 2026-11-21
- Weather station: can read the Meteobridge directly (`HWS_METEOBRIDGE_URL=192.168.0.65` or `--meteobridge`) using its template.cgi live-data API, with the clientraw files kept as the fallback and for the hour/daily/extra data. Live values override clientraw where both exist.
- New values from the Meteobridge: heat index, wet bulb, wind chill, sunshine hours, lightning energy and the bridge's data age, shown on the Weather tab.
- Units requested: wind in mph, rain in mm, pressure sea-level hPa. Confirm against the console after installing.
- Set `HWS_METEOBRIDGE_URL` in `/etc/weathercam/dashboard.env`, then restart the weather service.

#### V53.1 - 2026-11-21
- Dashboard: the weather station panel moves from the Live page to its own "Weather" tab (the raw clientraw tab stays as "Weather data").
- Dashboard: new graphs for dew point, rain today, wind direction, lightning today, sky clarity and droplet score (24 h), and humidity and pressure for the last hour.

#### V53.0 - 2026-11-22
- Scene analysis: with the sun below 10 degrees the cloud estimate now counts only pixels that depart from their own row's median red/blue ratio, so a warm clear sunset sky no longer reads as ~40-50% cloud (the reported sunset image drops from 52% to 2%).
- Dashboard: `dashboard.py` split into `astronomy.py`, `analytics.py`, `station.py` and `recommendations.py` (loaded by `dashboard.py`; no behaviour change).
- Tests: added coverage for the low-sun cloud estimate and the module split. Live-data items still to confirm on the Pi: midday UV, hour-file minute order, lightning distance unit, gust-record unit.

#### V52.17 - 2026-11-21
- Dashboard: solar cloud cross-check (clear-sky estimate from sun elevation vs measured solar W/m2, compared with the camera's cloud cover; a large disagreement suggests a dirty or fogged lens).
- Dashboard: 30-day charts (daily high, low, lowest pressure), last-hour minute charts (wind, gust, temperature, solar) from the hour file, wind rose, and a 24-hour station summary.
- Dashboard: year-to-date record alerts (temperature and pressure), frost/freezing notes, and fog-condition and lightning entries in the event timeline.
- Camera overlay: adds gust, solar, UV and lightning to the weather line (set `HWS_OVERLAY_STATION_EXTRAS=0` to disable).
- Weather station: the rolling series now also stores wind direction, dew point, rain, lightning count and distance.
- Not included: the hour file on this station has no 24-hour solar/UV arrays (only 482 fields), so the hourly graphs cover the last hour; the daily rain block looked like a constant placeholder and the gust-record unit is unknown, so neither is charted or alerted on.

#### V52.16 - 2026-11-21
- Dashboard: new "Weather data" tab with sub-tabs for the live, hour, daily and extra clientraw files, showing every field number, label, value and unit (knots also shown in mph) with a filter box. Labels come from `weathercam_dashboard/weather_labels.json`.
- Weather station: the raw tokens of all four files are written to `weather_station_raw.json` (`HWS_WEATHER_RAW_PATH`, `--raw-output`) for the tab. The tab fills in after the weather service restarts.

#### V52.15 - 2026-11-21
- Timelapse: weekly and monthly videos have separate upload switches (`HWS_UPLOAD_WEEKLY_TIMELAPSE`, `HWS_UPLOAD_MONTHLY_TIMELAPSE`, default on). When off, the video is still created and kept, just not uploaded; daily uploads are unaffected.
- Weather station: UV index now read from the documented token 79 (V52.13 wrongly used token 34, which is solar percent of maximum). Added lightning counts, last-strike distance and maximum gusts (today and last hour).
- Weather station: new rolling 24-hour `weather_station_series.json`; the dashboard graphs (temperature, humidity, pressure, wind, gust, solar, UV) now draw from it instead of the scene logs, with scene logs as fallback. Cloud cover and fog index still come from the camera.
- Dashboard: lightning and strong-gust notes in the weather insight list; max gust and lightning metrics on the card. The 1-hour gust note previously never appeared because the value was filtered out; fixed.

#### V52.14 - 2026-11-20
- Dashboard: weather station graphs now have value scales (max/mid/min) and a time axis with grid lines.

#### V52.13 - 2026-11-20
- Weather station: reads UV index (clientraw token 34) and solar radiation in W/m2 (token 127) from the Davis VP2 sensors.
- Dashboard: Solar and UV metrics plus 24-hour sparklines on the Weather station card; both are recorded in scene history.

#### V52.12 - 2026-11-20
- Dashboard: new "Weather station" card with dew point, pressure, 1-hour changes, rain rate, fog risk, plain-language reasons (for example humidity close to the dew point, a fast temperature drop, strong gusts, rain), 24-hour temperature/humidity/cloud/fog sparklines from the scene history, and 7-day plus year-record temperatures from `weather_station_history.json`.
- Scene: new `fog_risk` (LOW/MODERATE/HIGH) from the air/dew-point spread and humidity, available day and night and recorded in scene history.
- Lens: at NIGHT with exposure above 2000 ms (`NIGHT_LENS_TOLERANT_EXPOSURE_US`) a sharpness warning no longer reports lens `DEGRADED`; a critical sustained loss still reports `POSSIBLE OBSTRUCTION`.

#### V52.11 - 2026-11-20
- Weather station: `weather_station.py` now also reads `clientrawhour.txt` (adds 1-hour temperature, humidity and pressure change and peak gust to `weather_station.json`; recorded in scene history with the dew point) and writes `weather_station_history.json` (`HWS_WEATHER_HISTORY_PATH`) every 30 minutes with 30 days of daily temperature/pressure extremes from `clientrawdaily.txt` and year records from `clientrawextra.txt`. Sibling files are located next to `CLIENTRAW_URL`; any that fail are skipped without affecting live data.

#### V52.10 - 2026-11-20
- New: `weather_station.py` fetches a Weather Display `clientraw.txt` (`CLIENTRAW_URL`) and writes `weather_station.json` for the existing weather overlay, status file and scene history. Stale, malformed or out-of-range data is never written; network errors are retried with back-off and the loop exits after 10 consecutive failed cycles so systemd restarts it.
- New: `systemd/weathercam-weather-station.service` (Restart=on-failure, start-limit protected, refuses to start without `CLIENTRAW_URL`); the installer installs it and enables it only when `CLIENTRAW_URL` is set.

#### V52.9 - 2026-11-20
- Fix: partly broken cloud still read 100% because the uniform-sky shortcut was too loose; its red/blue spread limit is lowered from 0.08 to 0.04.

#### V52.8 - 2026-11-20
- Fix: cloud cover read ~90-100% with clear blue gaps in the sky; the red/blue cloud threshold is raised from 0.62 to 0.80.

#### V52.7 - 2026-11-20
- Dashboard: Control status `IDLE` (no exposure/gain change needed recently) now shows green instead of grey.

#### V52.6 - 2026-11-20
- Dawn brightness filter: NIGHT/LOW LIGHT before solar noon use `DAWN_BRIGHTNESS_FILTER_ALPHA` (0.1 instead of 0.2) to stop gain ping-pong.
- Night quality: NIGHT frames are labelled GOOD/DARK/NOISY/WASHED; changes log `[NIGHT QUALITY]` and raise `night_quality_*` audit events.
- Control ACK retry: a timed-out control is resubmitted once with `CONTROL_ACK_RETRY_CAPTURES` extra captures before reconciling.
- Mode-aware exposure cap: at dawn the NIGHT exposure cap tapers from 4.5 s to the LOW LIGHT cap between -8 and -5 degrees, so long exposures do not carry into the transition.
- White balance by mode: dawn LOW LIGHT keeps the locked NIGHT colour gains (`LOW_LIGHT_DAWN_AWB_LOCK`) instead of re-running Auto AWB.

#### V52.5 - 2026-11-20
- Dashboard: new "Sun, moon & modes" card with next predicted mode change, sunrise/sunset, golden hours, day length, moon phase, a mode strip for today and a 24-hour event strip.
- Dashboard: daily calendar heatmap (5 weeks) with day detail, timelapse library (daily/weekly/monthly), keogram history (last 7 days, also uploaded to `keograms/`), analogue gain trend chart, PNG download for each chart, disk-fill forecast, FTP outage/recovery counts and a red night mode.
- Fix: `[MODE TRANSITION]` log lines now appear in the dashboard events list (it was filtering for a tag that is never logged).

#### V52.4 - 2026-11-20
- Fix: cloud cover under-reported uniform overcast skies (71% "mostly cloudy" when 100% cloud); the red/blue threshold is lowered to 0.62 and a uniform cloud-coloured sky now reads 100%.
- Fix: control ACK gain tolerance scales with the requested gain (12%), ending the 2.12/2.35 reconcile loop and timeout warnings during long pre-dawn exposures.
- Logging: `MODE TRANSITION` lines include exposure and gain.

#### V52.3 - 2026-11-20
- Reliability: weekly/monthly timelapse attempts are counted per day (3 per day), so a bad night no longer stops retries until restart; giving up is logged and audited.
- Reliability: daily videos are checked for compatible codec/size/pixel format before joining; incompatible sets (or a failed stream copy) fall back to a libx264 re-encode.
- Dashboard: weekly/monthly timelapse status (waiting, building, failed, complete) is shown on the Sky & scene card.
- Fix: daily health expected captures are based on monitored uptime, so a restart no longer reports a false DEGRADED day.
- Dashboard: Sky, Cloud cover, Visibility and Lens show "Paused (night)" instead of N/A when scene analysis is not running.

#### V52.2 - 2026-11-20
- Fix: weekly/monthly timelapses failed validation (5.12 fps) because daily videos with different track timescales (1/15360 vs 1/90000) were joined by stream copy. Each daily video is now rewritten to a 90 kHz timescale before joining; this replaces the V52.1 fps retiming, which did not address the cause.

#### V52.1 - 2026-11-19
- Fix: daily videos from earlier releases with a different frame rate are retimed to 30 fps before joining, so weekly/monthly timelapses pass validation (the first weekly build failed at 5.12 fps).

#### V52.0 - 2026-11-19
- Camera/image: new `scene_analysis.py` estimates cloud cover, fog/haze, lens droplets, frozen and blocked views and focus drift; alerts are logged, audited and shown in dashboard recommended checks. Scene history is kept in `logs/scene/` (30 days).
- Camera/image: optional weather-station JSON (`HWS_WEATHER_DATA_PATH`, default `logs/weather_station.json`) is validated and shown in a top overlay bar, the status file and the dashboard.
- Camera/image: new `keogram.py` builds a daily keogram (one slice per minute) uploaded as `keogram_YYYYMMDD.png` and `latest_keogram.png`, and shown in the dashboard Archive.
- Camera/image: weekly (`weekly_timelapse_YYYYMMDD.mp4`) and monthly (`monthly_timelapse_YYYYMM.mp4`) summary timelapses are joined from existing daily videos and uploaded as `latest_weekly_timelapse.mp4` / `latest_monthly_timelapse.mp4`.
- Retention: daily videos are kept 37 days (was 30) so the monthly build is complete; weekly 365 days, monthly 1095 days, keograms 90 days.
- Camera control and telemetry-v4 (58 fields) are unchanged; new data is additive in `camera_status.json`.
- Release: archives are named `HWS-Webcam-Control-<version>.zip` and extract to `HWS-Webcam-Control-<version>/`; `build_release.py` builds it from `manifest.json`.

#### V51.0.2 - 2026-11-19
- Dashboard: alert thresholds are configurable through `DASHBOARD_*` variables in `dashboard.env` (see `dashboard.env.example`).
- Dashboard: Events view can be filtered by severity, date range and message text; event severities now display correctly.
- Dashboard: brightness, quality and exposure graphs show camera-mode bands and sunrise/sunset lines; added a best/worst image-quality summary.
- Dashboard: latest timelapse can be played in the page (size-limited, uploaded only when changed).
- Dashboard: a banner warns when the page is offline or its data is older than `DASHBOARD_STALE_MINUTES`.

#### V51.0.1 - 2026-11-19
- Dashboard: critical disk usage is reported when free space is unavailable, unknown Pi throttling is no longer shown as inactive, and urgent health reasons are listed first.
- Dashboard: log events now carry timestamps, FTP connections are always closed, and an empty remote gallery no longer aborts publishing.
- Dashboard: telemetry files are ordered by name so a file removed mid-run cannot crash generation.
- Removed unused globals, an unused variable and an unused import.

#### V51.0 - 2026-11-19
- Expanded Live with recommended diagnostic checks and the latest daily timelapse/capture report.
- Added CPU, memory, disk and active-throttling history, source coverage and event markers to Trends.
- Added daily reliability reports, capture-completeness history and client-side CSV exports.
- Added a recent-frame Archive view and automatic dashboard refresh.
- Downsampled older capture telemetry while preserving the latest 24 hours at full resolution to bound memory use.
- Preserved camera-control behavior and telemetry-v4 58-field contract.

#### V50.3.5 - 2026-11-19
- Corrected Raspberry Pi throttling bit decoding and aligned daily timelapse updates with daily health reports.
- Validate persisted quality-state structure and isolate camera-restart failures from the capture loop.
- Corrected controller configuration fingerprint constants.
- Added a camera systemd unit for clean installs without overwriting an existing unit.

#### V50.3.4 - 2026-11-19
- Added a Trends panel comparing the last 24 hours of camera-mode time, capture counts, quality, sharpness, brightness, exposure and gain.
- Added recent mode transitions and sample-count cues; all summaries are observational and do not alter camera control.

#### V50.3.3 - 2026-11-19
- Moved native main-view radio controls outside the page container so CSS view selectors reveal the selected dashboard view.

#### V50.3.2 - 2026-11-19
- Made main dashboard navigation work through native radio controls and CSS, independently of JavaScript.
- Retained JavaScript updates for dashboard URLs and chart rendering when available.

#### V50.3.1 - 2026-11-19
- Fixed navigation by isolating main-view handlers from Trends period tabs.
- Made the dashboard template valid and navigable before data injection; the generator injects its JSON payload once into a non-executable data block.
- Kept V50.3 trend periods, process-memory graph and telemetry-v4 contract.

#### V50.3 - 2026-11-19
- Added camera process RSS memory history to Trends.
- Restored trend graphs for 7-day and 30-day periods as Trends subtabs, alongside 24 hours.
- Preserved camera-control behavior and telemetry-v4 58-field schema.

#### V50.2 - 2026-11-19
- Made Advanced a clearly named, visible dashboard view.
- Restored Raspberry Pi CPU, memory, process, storage and uptime statistics on Live.
- Preserved the Gallery-free interface and V50.1 reliability behavior.
- Kept camera-control behavior and telemetry-v4 58-field schema unchanged.

#### V50.1 - 2026-11-19
- Simplified the dashboard to Live, 24-hour Trends, Events and Advanced.
- Removed Gallery, 7/30-day and detailed Controller views without changing background image publication.
- Added clear capture/FTP/control/storage states, concise alerts and no-data handling.
- Restored an explicit Advanced navigation view and Raspberry Pi statistics on Live.
- Preserved camera-control behaviour and the telemetry-v4 58-field schema.

#### V50 - 2026-11-19
- Added explicit release configuration validation and removed embedded FTP credentials.
- Added telemetry row validation and a structured incident/audit history.
- Added bounded camera and FTP worker recovery safeguards.
- Added dashboard incident visibility and package integrity verification.
- Preserved camera-control behaviour and the telemetry-v4 58-field schema.

#### V49.11.2 - 2026-11-18
- Removed the undeclared pathlib.Path dependency from controller analytics retention.
- Added a defined, defensive dashboard fmtTime() formatter.
- Registered all seven dashboard navigation handlers before optional panel rendering.
- Isolated Controller panel rendering so it cannot disable navigation.
- Added retention execution and JavaScript runtime/navigation verifier gates.
- Normalised malformed release paths in documentation.
- Camera-control behaviour and telemetry-v4 58-field schema remain unchanged.

### V49.11.1 - 2026-11-18
- Fixed controller analytics NameError caused by undefined MIN_FREE_SPACE_GB.
- Added ANALYTICS_MIN_FREE_SPACE_GB = 5.0 as the explicit analytics storage threshold.
- Isolated controller analytics failures from the primary capture cycle.
- Added verifier regression checks for analytics summary creation and capture-cycle isolation.
- Camera-control behaviour and telemetry-v4 58-field schema remain unchanged.

### V49.11 - 2026-11-18
- Combined V49.10 Controller Analytics and V49.11 anomaly intelligence.
- Added 48-hour controller history, limit persistence, per-mode learning and transition events.
- Added configuration fingerprint, per-mode anomaly baselines and explainable camera-health score.
- Extended Controller dashboard with health, persistence, learning, events and anomaly panels.
- Camera-control behaviour and telemetry-v4 58-field schema remain unchanged.

### V49.9.1 - 2026-11-18
- Added a dedicated seventh Controller dashboard view and navigation target.
- Moved detailed controller observability out of the Live Health Checks card.
- Added controller state, learning, limit and current-decision panels.
- Fixed controller rendering to use the embedded D.controller payload.
- Added seven-view and controller-renderer verifier gates.
- Camera control and telemetry-v4 58-field schema remain unchanged.

## Change log

### V49.9 - 2026-11-18
- Fixed the V49.8.0 browser runtime regression caused by the missing `fmt()` dashboard value formatter.
- Restored navigation for 24 Hours, 7 Days, 30 Days, Gallery and Diagnostics.
- Restored rendering of the V49.8 Mode Effectiveness and Mode Separation panels.
- Added verifier assertions for the formatter and all six navigation targets.
- Camera-control behaviour, mode thresholds and telemetry-v4 58-field schema remain unchanged.

### V49.9 - 2026-11-18
- Added Mode Effectiveness analysis using real rolling 24-hour telemetry.
- Added per-mode duration and sample-count cards for DAY, TWILIGHT, LOW LIGHT and NIGHT.
- Added Mode Separation metrics for brightness, exposure, analogue gain and image quality.
- Added observational DISTINCT / REVIEW / NO DATA assessments.
- Added TWILIGHT versus LOW LIGHT evidence summary without changing control behaviour.
- Fixed independent Live and 24 Hours mode timeline render targets.
- Collapsed repeated mode samples into proportional timeline segments with time tooltips.
- Corrected series downsampling to retain the newest point.
- Camera control, thresholds and telemetry-v4 58-field schema remain unchanged.

# Change log
## V49.7.1 - 2026-11-17
- Approved mock-up Live-page geometry is the frozen visual baseline.
- Restored the approved mock-up UI as the dashboard visual source of truth.
- Added persistent operational health strip.
- Added real DAY/TWILIGHT/LOW LIGHT/NIGHT mode timeline from telemetry.
- Added separate diagnostics graphs, log exposure scaling, readable axes/ticks/legends and summary statistics.
- Added telemetry-enriched Gallery cards and filters.
- Renamed Settings to read-only Diagnostics and eliminated raw missing values.
- Preserved V49.5 exact-set Gallery reconciliation and FTP transactional publication.
- Corrected release identity across version, core, documentation and deployment scripts.
- Camera-control behaviour and telemetry-v4 58-field schema unchanged.
