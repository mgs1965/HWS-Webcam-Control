# Harpenden Weather Camera V2026.12.11.12

Raspberry Pi weather camera and the Harpenden Weather Station site generator. Releases are date-numbered (`V2026.12.11.12`); `CHANGELOG.md` lists what changed in each. Telemetry-v4 is unchanged.

## Camera and image features

- **Scene analysis:** observational only; results appear on the dashboard Live view, in `camera_status.json` and in `logs/scene/`. Alerts feed the dashboard's recommended checks.
- **Weather overlay:** write a JSON file (`updated` ISO time plus `temperature_c`, `humidity_percent`, `pressure_hpa`, `wind_speed_mph`, `wind_gust_mph`, `wind_direction_deg`, `rain_rate_mm_h`) to `HWS_WEATHER_DATA_PATH` (default `/mnt/weathercam/logs/weather_station.json`). Data older than 15 minutes is ignored. To populate it from a Meteobridge, run `HWS_METEOBRIDGE_URL=192.168.0.65 python3 weather_station.py --interval 30` (or `--once`); the installer ships `weathercam-weather-station.service`, which runs it with retries once `HWS_METEOBRIDGE_URL` is set in `/etc/weathercam/dashboard.env`; missing or malformed readings are never written. It also writes `weather_station_history.json` (30 daily extremes and year records) from the local daily log, plus `weather_station_series.json` (rolling 24-hour samples every 5 minutes that feed the dashboard graphs). It also reads UV, solar, lightning counts and maximum gusts. Weekly and monthly timelapses are always created; set `HWS_UPLOAD_WEEKLY_TIMELAPSE=0` and/or `HWS_UPLOAD_MONTHLY_TIMELAPSE=0` in `/etc/weathercam/dashboard.env` to stop uploading them.
- **Keogram:** one image per day on the dashboard Archive, uploaded as `latest_keogram.png`.
- **Period timelapses:** the week so far uses one capture per minute, the month so far one per five minutes, and the year so far one per hour. Videos are refreshed hourly and completed weekly, monthly and annual videos are retained for five weeks, twelve months and indefinitely respectively, locally and on the camera FTP server. The first videos contain samples collected after installation; missing captures are not invented. Sample images are retained until their completed period video is built and, when enabled, uploaded, so allow additional disk space.

## Dashboard

- The hidden Health dashboard is reached from the site logo. Its Overview, Webcam, Meteobridge and Raspberry Pi tabs show current status and outstanding issues. The Advanced tab retains diagnostics, trends, events, reports, archive, weather and insights.
- Advanced **Trends** provides 24-hour, 7-day and current-calendar-month image and Pi-health graphs. Warning/error events are marked on the timeline; each graph shows its source sample count and time span.
- Weather and Meteobridge trend charts use detailed samples where available and fall back to matching daily summaries for missing series; the page identifies when it does so. Wind roses and Pi-health trends require their own source readings and do not substitute unrelated weather data.
- The Graphs page has Weather and Meteobridge menus, with period and year selectors and CSV export for the selected category.
- Indoor temperature uses Meteobridge `thb0temp` and appears on the current weather pages, graphs and graph CSV exports. Daily averages accumulate from the time this version is installed, or can be supplied by Meteobridge backfill.
- **Reports:** daily capture completeness, health and timelapse summaries, with CSV export.
- **Archive:** browse the latest 48 available camera frames.
- **Events and Advanced:** recent incidents, camera diagnostics, publishing status and system details.
- **Meteobridge health:** use the Meteobridge tab for connection and sensor checks; its graph link opens the Meteobridge category on the Graphs page.
- **About:** station, sensor and camera information; set `DASHBOARD_SITE_CONTENT` to a JSON file to override the `station`, `about` and `station_details` content.
- Export the selected trend period as CSV. The dashboard refreshes automatically on the existing five-minute publication cycle.

Trend history is kept bounded for Raspberry Pi memory: the most recent 24 hours of capture telemetry remains full-resolution, while older 30-day history is sampled. Health snapshots remain at their recorded 15-minute cadence. Dashboard recommendations are observational and do not change camera settings.

## Operations

All settings live in `/etc/weathercam/dashboard.env` (see `dashboard.env.example`).

- **Updates:** `bash update.sh` installs the latest release and rolls back if the camera does not start; `HWS_AUTO_UPDATE=1` runs it daily.
- **Health alerts:** `alerts.py` (every 5 minutes) reports a stale camera or weather feed, a full or read-only disk, SD-card errors, under-voltage, heat and failed services or jobs by ntfy, webhook or email.
- **Pi health page:** CPU, memory and disk trends, plus power/throttling, SD-card errors, filesystem state, last backup and last update check.
- Health pages identify unavailable station, power, storage and upload readings instead of treating them as healthy. Meteobridge charts leave gaps for missing sample values and days without health records.
- Existing `webcamhealth.html`, `mbhealth.html` and `pihealth.html` addresses redirect to the corresponding Health dashboard tab. Hiding the dashboard from the main menu does not restrict access.
- **Backups:** `backup.sh` (daily) archives the logs folder to `/mnt/weathercam/backups` and copies it to up to two destinations (FTP, ssh/rsync or a folder). `HWS_BACKUP_REMOTE_KEEP_DAYS=N` deletes this script's archives older than N days from the destinations.
- **Restore:** `bash restore.sh --list`, then `sudo bash restore.sh --latest` (or an archive path; `--dry-run` previews, `--with-env` also restores `dashboard.env`).
- **Weekly digest:** `HWS_DIGEST=1` sends a Monday summary of the previous seven days (rain, extremes, strongest gust, open problems); preview with `python3 digest.py --print`.
- **Self check:** `bash selftest.sh` checks the install, services and timers.

## Install

Create `/etc/weathercam/dashboard.env` from `dashboard.env.example` and set `HWS_FTP_PASSWORD` before installing on a new host.

```bash
unzip HWS-Webcam-Control-2026.12.11.12.zip
cd HWS-Webcam-Control-2026.12.11.12
python3 verify.py
sudo bash ./install.sh
```

The installer preserves an existing `weathercam.service`; on a clean installation it installs the included unit after credential preflight.

## Publish immediately

```bash
sudo bash -c 'set -a; . /etc/weathercam/dashboard.env; set +a; exec sudo -u mgs -E /usr/bin/python3 /mnt/weathercam/app/current/weathercam_dashboard/dashboard.py --upload'
```

## Rollback

```bash
sudo bash /mnt/weathercam/app/current/rollback.sh
```
