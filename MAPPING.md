# Function map

Current release: V2026.12.10.19. The dashboard template is rendered by `weathercam_dashboard/dashboard.py` and is not deployed with its `__DATA__` placeholder intact.

## camera.py
- `CameraAcquisitionError`
- `normalise_camera_array`
- `convert_array_to_image`
- `create_web_image`
- `load_overlay_font`
- `add_overlay`
- `save_jpeg_atomic`
- `replace_latest_image`
- `capture_frame`
- `restart_camera`

## scene_analysis.py
- Observational scene intelligence: `estimate_cloud_cover`, `estimate_fog_index`, `estimate_droplet_score`, `update_frozen_detection`, `update_blocked_detection`, `update_focus_drift`, `parse_weather_data`/`read_weather_data`, `update_scene_analysis`, `scene_overlay_texts`, `record_scene_history`, `cleanup_old_scene_history`.

## keogram.py
- Daily keogram: `record_keogram_slice` (called per capture), `render_keogram_image`, `finalise_keogram`, `process_pending_keograms`, `schedule_keogram_finalise`, `cleanup_old_keograms`.

## modes.py
- `local_now`
- `calculate_sun_time`
- `get_harpenden_sun_times`
- `calculate_solar_elevation`
- `determine_camera_mode`
- `maximum_exposure_for_mode`
- `configure_camera_mode`
- `check_for_new_day`

## exposure.py
- `clamp`
- `limited_change`
- `build_camera_controls`
- `update_awb_learning`
- `update_manual_exposure`

## image_quality.py
- `measure_image`
- `update_night_observability`
- `update_image_quality`

## state.py
- `snapshot_counters`
- `get_audit_log_filename`
- `audit_event`
- `cleanup_old_audit_logs`
- `save_quality_state`
- `load_quality_state`
- `save_controller_state`
- `load_controller_state`

## publishing.py
- `write_status_file`
- `get_monthly_telemetry_filename`
- `get_schema_safe_telemetry_filename`
- `append_monthly_telemetry`
- `connect_to_ftp`
- `upload_to_ftp`
- `remove_upload_snapshot`
- `cleanup_old_ftp_snapshots`
- `queue_live_upload`
- `ftp_worker`

## timelapse.py
- `unique_temporary_filename`
- `probe_video`
- `validate_timelapse`
- `frame_list_fingerprint`
- `get_day_frames`
- `get_hour_frames`
- `get_hourly_segment_directory`
- `get_segment_manifest_filename`
- `new_segment_manifest`
- `load_segment_manifest`
- `save_segment_manifest`
- `manifest_entry_matches`
- `record_segment_manifest`
- `remove_obsolete_partial`
- `_create_timelapse_from_frames_unlocked`
- `create_timelapse_from_frames`
- `build_hourly_segment`
- `build_partial_hour_segment`
- `_concatenate_video_segments_unlocked`
- `concatenate_video_segments`
- `collect_today_completed_segments`
- `process_hourly_today_timelapse`
- `schedule_hourly_today_timelapse`
- `collect_or_repair_daily_segments`
- `create_timelapse`
- `process_timelapse`
- `schedule_timelapse`

- Week/month/year-to-date sampled videos: `record_period_samples`, `build_period_so_far`, `process_period_so_far_timelapses`, `schedule_period_so_far_timelapses`.

## monitoring.py
- `validate_storage_paths`
- `get_free_space_gb`
- `get_cpu_temperature_c`
- `cleanup_incomplete_timelapse_files`
- `compress_previous_month_telemetry`
- `cleanup_expired_telemetry`
- `emergency_storage_cleanup`
- `write_daily_health_summary`
- `update_daily_summary_timelapse_status`
- `cleanup_old_hourly_segments`
- `initialise_anomaly_window`
- `record_capture_anomalies`
- `log_anomaly_summary`
- `cleanup_old_files`

## runtime.py
- `handle_termination_signal`
- `install_signal_handlers`
- `sleep_until_next_capture`
- `main`

## weathercam_dashboard/dashboard.py
- `dt`
- `num`
- `get`
- `jsonfile`
- `controller_analytics`
- `controller_history`
- `controller_events`
- `status`
- `health`
- `daily_health_reports`
- `latest_timelapse`
- `recommended_checks`
- `telemetry`
- `series`
- `sample_coverage`
- `mode_series`
- `mode_effectiveness`
- `events`
- `incidents`
- `atomic`
- `copy`
- `recent_gallery_images`
- `seconds_since`
- `publish`
- `generate`
- `main`

`generate` assembles status, health, telemetry, daily reports, timelapse and event data into the dashboard payload. It prepares bounded 24-hour/7-day/30-day series, health recommendations, sample coverage, chart event markers, recent archive thumbnails and daily capture-completeness summaries. The most recent 24 hours of telemetry remain full resolution; older 30-day history is sampled. The payload is injected exactly once into the template's JSON data block. `publish` uploads the generated page and its assets.

## weathercam_dashboard/templates/dashboard.html
- Renders Live, Trends, Events, Advanced, Reports and Archive views.
- Trends period subtabs select 24-hour, 7-day and 30-day charts for image metrics, process memory, CPU, system memory, disk use and Pi throttling.
- Charts show their source sample count and time span, and annotate warning/error events.
- Trends compares 24-hour camera-mode capture counts, estimated time, descriptive telemetry averages and recent transitions; low sample counts are flagged.
- Reports show daily capture completeness and timelapse results with CSV export.
- Archive shows up to 48 recent retained camera frames.
- Trend and report CSV exports are generated in the browser from the dashboard payload.
- Main-view navigation uses native radio controls and CSS; Trends period controls are separate.
- Reads dashboard data from the `dashboard-data` JSON block; the source template remains navigable before data injection.

## Release and package files
- `version.py` contains the V2026.12.10.19 release identity and telemetry schema version.
- `manifest.json` records the release baseline, package filename and release file inventory.
- `verify.py` validates release identity, telemetry contract, dashboard structure and release guards.
- `tests/test_dashboard.py`, `tests/test_camera.py` and `tests/test_ops.py` hold the regression checks by area (site and data, camera and scene, release/alerts/backup/news); `tests/hws_testlib.py` has their shared helpers; `tests/test_weather_station.py` covers the Meteobridge fetcher.
- `install.sh` installs the release; `rollback.sh` restores its recorded previous target (`/etc/weathercam/rollback-target`). Both, and `verify.py`, are version-neutral.
- `tools/release.py` bumps, tests, builds and optionally publishes a release; `update.sh` installs the latest release on the Pi; `alerts.py` with `systemd/weathercam-alerts.*` sends health alerts; `digest.py` with `systemd/weathercam-digest.*` sends the weekly summary; `backup.sh` backs up (and prunes remote copies) and `restore.sh` restores.
- `tests/test_site_smoke.py` loads every generated page in headless Chrome and fails on JavaScript errors.
- `tools/build_release.py` builds `HWS-Webcam-Control-<version>.zip` (top-level directory `HWS-Webcam-Control-<version>/`) from `manifest.json`.
- `systemd/weathercam.service` provides the camera runtime unit on clean installs; the installer leaves an existing unit untouched.

---

## Meteobridge Multi-Station Sensor Mapping

The Meteobridge PRO2 receives data from three independent weather stations.

| Station ID | Weather station |
|---|---|
| 0 | Davis Vantage Pro2 Plus |
| 1 | Ecowitt Wittboy |
| 2 | WeatherFlow Tempest |

### Station 0 - Davis Vantage Pro2 Plus

The Davis VP2 Plus is the primary station and also has additional external sensors associated with the installation.

Confirmed additional sensor identities include:

| Meteobridge sensor | Physical sensor |
|---|---|
| t3temp | Outside ground-level temperature |
| th10temp | Soil temperature |
| th10hum | Soil wetness (cbar, range 0-200) |
| th11temp | Greenhouse temperature |

The greenhouse/soil station is a four-channel unit with two temperature sensors and one soil moisture sensor attached. The unused channels (`th11hum`, `th12temp`, `th12hum`, `th13temp`, `th13hum`) hold no data.

Historical Weather Display/controller channel numbers must not automatically be treated as permanent physical sensor identities. Sensors were moved between controller channels over time because of sensor/controller issues.

Historical interpretation should therefore use the validated sensor mapping appropriate to the period being analysed.

### Station 1 - Ecowitt Wittboy

Confirmed logical mapping:

| Meteobridge family | Measurement |
|---|---|
| th1! | Outside temperature and humidity |
| thb1!0 | Indoor temperature and humidity |
| uv1!0index | UV index |
| sol1!0rad | Solar radiation |
| wind1* / wind1!0* | Wind |
| rain1! | Rain |
| thb1!0press | Pressure |
| thb1!0seapress | Sea-level pressure |
| lgt1!* | Lightning |

The exact Meteobridge field suffix determines the individual measurement within each sensor family.

### Station 2 - WeatherFlow Tempest

Confirmed logical mapping:

| Meteobridge family | Measurement |
|---|---|
| th2! | Outside temperature and humidity |
| uv2!0index | UV index |
| sol2!0rad | Solar radiation |
| wind2* / wind2!0* | Wind |
| rain2! | Rain |
| thb2!0press | Pressure |
| thb2!0seapress | Sea-level pressure |
| lgt2!* | Lightning |

Meteobridge also exposes temperature and humidity through:

    thb2!0

These readings appear to duplicate the Tempest outdoor temperature and humidity readings.

The Tempest installation has no separate indoor temperature/humidity sensor, so these channels must not be interpreted as genuine indoor Tempest measurements.

### Mapping Rules

1. Preserve station identity when storing observations.
2. Do not merge equivalent Davis, Wittboy and Tempest measurements simply because they measure the same environmental quantity.
3. Treat known duplicate Meteobridge channels explicitly rather than as additional physical sensors.
4. Preserve historical mapping uncertainty where physical sensor identity has not been demonstrated.
5. Prefer confirmed physical sensor identity over assumptions based on channel numbering.
6. Document mapping changes before changing historical interpretation or performing database-wide remapping.

## Davis VP2 rainfall mapping and semantics

For station 0, the Davis VP2 Plus rainfall mappings relevant to SQLite v3 are:

| SQLite sensor ID | Meteobridge code | Measurement | Use |
|---:|---|---|---|
| 12 | `rain0total` | `rain_total` | Historical Meteobridge minute rainfall source for 2023-2025 reconstruction |
| 13 | `rain0rate` | `rain_rate` | Instantaneous rainfall rate and historical validation signal |

For current live collection:

- Meteobridge `sumday` is the authoritative source for today's accumulated
  Davis rainfall.
- The value is stored in `weather_daily.rain_today_mm`.
- The nightly finaliser transfers the completed day's authoritative rainfall
  into `daily_summary.rain_mm`.
- `rain0rate` must not be integrated to derive a daily rainfall total.
- `rain0total-sum1` remains diagnostic-only until its minute-window semantics
  are proven sufficiently safe for permanent storage.

Historical provenance boundary:

- 2011-12-04 through 2022-12-31: Weather Display.
- 2023-01-01 through 2025-12-31: Meteobridge historical observations.
- 2026 onward: direct Meteobridge SQLite collection with `sumday` authoritative
  for daily rainfall.

The first useful non-zero historical `rain0rate` observation is
2023-03-31 18:21 UTC. Earlier `rain0total` rainfall therefore cannot be
rejected simply because `rain0rate` is zero.

Nineteen 2023-2025 dates remain deliberately unresolved rather than assigning
an unsupported rainfall value; see `ARCHITECTURE.md` for the full provenance
and exception list.
