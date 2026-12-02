# V2026.12.01.03 Architecture

## Runtime assembly

`weather_camera.py` calls `loader.load_runtime()`. The loader executes physical subsystem files in `MODULE_ORDER` into one shared namespace, preserving the application's shared mutable state model. `runtime.py` owns the clock-aligned capture loop, signal handling, worker startup and shutdown.

The capture loop coordinates camera acquisition, camera-mode and exposure control, image-quality analysis, state persistence, FTP upload queuing, timelapse work, housekeeping and system-health snapshots. Dashboard recommendations and charts are read-only; they do not influence camera behavior.

## Telemetry and health history

`publishing.py` writes camera status and monthly capture telemetry. Telemetry schema v4 remains an immutable 58-field contract. `monitoring.py` records system-health snapshots every 15 minutes under `/mnt/weathercam/telemetry/health`, including CPU, storage, memory, process RSS, service state and Pi throttling flags.

## Dashboard generation and publication

`weathercam_dashboard/dashboard.py` combines current status, system-health history, capture telemetry, daily health reports, timelapse files and operational events. `generate()` injects one JSON payload into `weathercam_dashboard/templates/dashboard.html`; it checks for exactly one `__DATA__` placeholder and escapes closing-script text. The dashboard publisher remains a lightweight oneshot job scheduled every five minutes.

The dashboard has Live, Trends, Events, Advanced, Reports and Archive views. Live includes a latest-image view, component health, recommended diagnostic checks and the latest daily timelapse report. Trends provides 24-hour, 7-day and 30-day image and Pi-health graphs, with event markers and per-chart sample/time coverage. Older capture telemetry is sampled at a fixed stride outside the latest 24 hours to retain a 30-day view without loading the complete high-frequency history into memory. Health history remains unsampled. Reports show daily capture completeness and timelapse results with CSV export. Archive displays up to 48 recent retained frames. CSV exports are built client-side from the generated data.

The generator keeps numeric trend series bounded and publishes gallery images before the dashboard page. FTP reconciliation still preserves unrelated remote files and makes the HTML the final asset committed.

The Meteobridge health page uses the shared daily graph data, including available local and imported history, to offer daily and monthly trends by year. Monthly values average available daily readings, except uptime uses the last available reading and signal strength uses extrema.

Weather, rainfall-rate and Meteobridge health trend charts use detailed samples when present and fall back per series to matching daily summaries for 7-day and current-month views. The pages label fallback use. Wind roses and local camera/Pi health charts remain tied to their own source readings because daily weather summaries cannot represent those measurements.

## Release and deployment

`version.py` is the release identity source for V2026.12.01.03 and telemetry schema v4. `manifest.json` records the release baseline, package filename and file inventory. `verify.py` checks the release identity, telemetry contract, dashboard payload structure and regression guards. The installer deploys to `/mnt/weathercam/app/releases/HarpendenWeatherCamera-V2026.12.01.03`, records a rollback target, and installs the camera unit only when no existing unit is registered.

## Operations tooling

`alerts.py` runs from a systemd timer, compares `find_problems()` with its saved state and sends new, repeated and recovered problems. `system_status()` exposes the same storage and power facts to the dashboard, which adds them to the Pi health page together with `backup_last_ok.json` and `update_last_ok.json` written by `backup.sh` and `update.sh` into the logs folder. `backup.sh` and `restore.sh` handle off-Pi copies (FTP via curl, rsync over ssh, or a folder) and recovery; remote pruning only touches names matching `hws-backup-YYYYMMDD-HHMMSS.tar.gz`. `digest.py` builds the weekly summary from the weather history and daily log. Tests are grouped by area: `test_dashboard.py`, `test_camera.py`, `test_ops.py`, `test_weather_station.py`, with shared helpers in `hws_testlib.py`.

---

## Weather Data Architecture - Meteobridge to SQLite v3

### Overview

The Harpenden Weather Station weather-data architecture uses the Meteobridge PRO2 as the collection interface for three independent weather stations:

- Station 0 - Davis Vantage Pro2 Plus
- Station 1 - Ecowitt Wittboy
- Station 2 - WeatherFlow Tempest

The target architecture removes the legacy JSON weather file from the data-ingestion path. Meteobridge data is collected directly into the SQLite v3 weather database.

The SQLite database is the authoritative local weather-data store.

### Data Flow

    Davis VP2 Plus --------\
                            \
    Ecowitt Wittboy --------> Meteobridge PRO2
                            /        |
    WeatherFlow Tempest ---/         |
                                     v
                          Direct Meteobridge Collector
                          meteobridge_direct_v3_3.py
                                     |
                                     v
                          SQLite Weather Database
                          harpenden_weather.db
                                     |
                  +------------------+------------------+
                  |                  |                  |
                  v                  v                  v
             Aggregation         Recovery/         Read-only
              and daily          historical         publisher
              summaries            tools              |
                                                        v
                                                   JSON output
                                                        |
                                                        v
                                                  Web hosting

### Direct Collector

The direct collector is:

    meteobridge_direct_v3_3.py

The collector obtains observations directly from Meteobridge and writes them into the SQLite v3 schema.

Configuration is externalised through environment variables rather than embedded credentials.

Relevant configuration includes:

    HWS_METEOBRIDGE_URL
    HWS_METEOBRIDGE_USER
    HWS_METEOBRIDGE_PASSWORD

Credentials must not be stored in the Git repository.

The collector is operated by:

    systemd/meteobridge-direct-v3.service

### SQLite v3

The SQLite v3 database is the authoritative local source for weather observations.

The expanded Meteobridge schema is documented in:

    meteobridge/meteobridge-schema-v3.sql

This schema is intentionally retained separately from the earlier weather_schema.sql while the older database components remain in the repository.

The v3 model supports the multi-station architecture and associated observation, quality, aggregation and recovery requirements.

### JSON Publishing

JSON is an output of SQLite rather than an input to the SQLite weather database.

The read-only publisher is:

    sqlite_weather_json_publisher_v1_1.py

Its role is to read the authoritative SQLite data and produce the JSON required by externally hosted web content.

The external hosting service cannot proxy requests directly back to the Raspberry Pi. Published JSON therefore provides the interface between the local weather database and externally hosted dashboard components.

### Aggregation and Summary Processing

Current v3 aggregation development includes:

    dry_run_daily_summary_v3.py
    load_daily_summary_preview.py
    build_monthly_summaries_v3_test.py

These components are intended to derive daily and monthly information from the authoritative SQLite observation data.

### Historical Recovery

Historical and missing observation recovery is handled separately from normal live collection.

Relevant tools include:

    fetch_meteobridge_minute_hour.py
    recover_live_meteobridge_minutes.py

Historical recovery must preserve the distinction between normally collected observations and observations reconstructed or recovered from retained Meteobridge history.

### Diagnostics

Reusable Meteobridge diagnostics are maintained under:

    meteobridge/diagnostics/

These include diagnostics for:

- direct Meteobridge requests
- timestamps
- rainfall
- rainfall sum1 behaviour
- short-interval rainfall
- comparison of rainfall channels

Diagnostic scripts should remain non-destructive unless explicitly designed otherwise.

### Architectural Principles

1. SQLite is the authoritative local weather-data store.
2. Meteobridge is queried directly for live weather ingestion.
3. JSON is generated from SQLite for publishing and is not the primary weather datastore.
4. Davis, Wittboy and Tempest remain distinct stations within the data model.
5. Sensor identity must not be inferred solely from historical Meteobridge channel numbering.
6. Credentials and deployment-specific secrets remain outside the source repository.
7. Recovery and diagnostic tooling is kept separate from normal live collection.
8. Data-quality and provenance information should be retained when observations are reconstructed or their interpretation remains uncertain.
