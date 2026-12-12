# Harpenden Weather Station: SQLite v3 Architecture

**Document version:** 1.0  
**Baseline:** HarpendenWeatherCamera-V2026.12.04.03, with subsequent indoor-temperature and nightly-provenance finaliser updates  
**Prepared:** 5 December 2026
**Backup automation addendum:** 5 December 2026  
**Status:** Production architecture reference, subject to configuration verification on Jupiter-1  
**Repository target:** `docs/architecture/SQLITE_V3_ARCHITECTURE.md`

## 1. Purpose and scope

This document describes the deployed Harpenden Weather Station (HWS) data pipeline: Meteobridge acquisition, canonical SQLite v3 storage, historical imports, daily finalisation, rainfall provenance, JSON publication, website rendering and operational controls. It distinguishes confirmed production behaviour from deferred features and does not prescribe rebuilding or reclassifying already audited historical data.

### Design principles

- Retain physical source timestamps in UTC and preserve sensor/source identity.
- Separate physical Meteobridge selectors, Meteobridge logical mappings, SQLite sensor codes and website labels.
- Treat missing rainfall as **unknown (`NULL`)**, never zero by default.
- Do not integrate rain rate to fabricate accumulated rainfall.
- Keep raw staging, canonical minute observations, daily counters and completed-day summaries distinct.
- Preserve existing observations and provenance when duplicates or conflicts occur.
- Rehearse database and collector changes on disposable SQLite clones; use backups, dry runs and validation before production deployment.
- Publish generated JSON atomically; consumers should tolerate an expected delay behind the live collector.

## 2. Architecture overview

### 2.1 Data flow

```text
Davis VP2 Plus (station 0)       Ecowitt Wittboy (station 1)       WeatherFlow Tempest (station 2)
             \                             |                              /
                        Meteobridge PRO2
                 template.cgi / logical sensor mappings
                                  |
                  weather_collector.py (systemd)
                                  |
                exact-second samples / validation
                                  |
            hws_direct_raw_sample (staging, deduplication)
                                  |
            UTC minute aggregation / delayed finalisation
                                  |
            sensor_observation (canonical minute records)
                         /                      \
         derived/live counter data        historical source imports
                 |                                  |
       weather_daily and                       daily_summary
       weather_daily_observation                    |
                 |                          monthly_summary
                 |                                  |
                 +-------- SQLite JSON publisher --+
                                      |
                           /mnt/weathercam/logs/*.json
                                      |
                     weathercam_dashboard/dashboard.py
                                      |
                      versioned site / verified upload
                                      |
                          Harpenden weather website
```

The nightly finaliser reads canonical observations and the `weather_daily` counter for the completed UTC day. It writes daily/monthly summaries and, following the provenance enhancement, registers authoritative daily rainfall provenance in the same transaction. A separate nightly QC job validates the result.

### 2.2 Runtime locations

| Component | Production location / identifier |
|---|---|
| SQLite database | `/mnt/weathercam/data/harpenden_weather.db` |
| Live collector | `/mnt/weathercam/weather/weather_collector.py` |
| Collector source in Git | `meteobridge/tools/weather_collector_v3_3.py` |
| SQLite JSON publisher | `/mnt/weathercam/weather/dashboard.py` |
| Publisher source in Git | `meteobridge/tools/sqlite_weather_json_publisher_v1_2.py` |
| Nightly finaliser | `/mnt/weathercam/weather/finalise_daily_summary.py` |
| Finaliser source in Git | `meteobridge/tools/finalise_daily_summary.py` (verify committed version) |
| JSON output | `/mnt/weathercam/logs/` |
| Website release pointer | `/mnt/weathercam/app/current` |
| Verified website baseline | `/mnt/weathercam/app/releases/HarpendenWeatherCamera-V2026.12.04.03` |
| Repository | `HWS-Webcam-Control` (GitHub) |
| Meteobridge credentials | `/etc/weathercam/dashboard.env` (restricted; never publish contents) |

**Note:** Some components are deployed directly under `/mnt/weathercam/weather/` rather than via the website release symlink. Version consistency must be checked across both paths.

## 3. Weather stations and sensor identities

### 3.1 Stations

| Station | Hardware | Core data |
|---|---|---|
| 0 | Davis VP2 Plus | Outdoor/indoor weather, pressure, wind, rainfall, solar, UV and additional ground/soil/greenhouse sensors |
| 1 | Ecowitt Wittboy | Outdoor weather, indoor readings, wind, rainfall, solar, UV, lightning |
| 2 | WeatherFlow Tempest | Outdoor weather, pressure, wind, rainfall, solar, UV, lightning; no genuine indoor sensors |

Tempest `thb2!0temp`/humidity can mirror its outdoor values and must not be assumed to represent an indoor room. Historical Weather Display controller channels also changed physical assignments over time; their channel numbers alone are not stable sensor identities.

### 3.2 Selected verified selectors

| Measurement | Physical / Meteobridge selector | SQLite logical code or note |
|---|---|---|
| Davis outdoor temperature | `th0!0temp` | `th0temp` |
| Davis outdoor humidity | `th0!0hum` | `th0hum` |
| Indoor temperature after 4 Dec remap | physical `thb1!0temp` mapped by Meteobridge to logical `thb0temp` | station 0 sensor ID **19**, code `thb0temp`, measurement `indoor_temperature` |
| Wittboy indoor temperature (separate history) | `thb1!0temp` | station 1 sensor ID **25**, code `thb1!0temp` |
| Ground-level temperature | `t3temp` | Ground-level sensor |
| Greenhouse temperature | `th11temp` | Greenhouse sensor |
| Soil temperature / soil wetness | `th10temp` / `th10hum` | Four-channel Davis temp/soil unit; wetness in cbar (0–200). `th11hum`, `th12*`, `th13*` have no data |
| Davis rain rate | `rain0rate` / physical `rain0!0rate` | Rate, mm/h |
| Davis daily rainfall counter | `rain0total-sumday` | Current-day accumulated rainfall, mm |

**Indoor-temperature mapping:** The physical `thb1!0temp` and Meteobridge logical `thb0temp` returned matching values and source timestamps after the remap, while old physical `thb0!0temp` differed. The collector now requests logical `thb0temp`, preserving HWS sensor ID 19 and historical records. The station-1 `thb1!0temp` history remains separate. Do not confuse logical `t2temp` (an earlier alternative mapping discussed) with the final chosen canonical selector.

For a complete catalogue, export the live `sensor` table and the collector's `M` mapping rather than relying on this representative subset.

## 4. SQLite v3 data model

### 4.1 Reference and provenance

- `source_system`: provenance of each data source; `METEOBRIDGE_LIVE` is source ID **3** in the verified production database.
- `sensor`: station ID, code, measurement, unit, role, activity/confidence and notes. The actual schema has **no `name` column**.
- `quality_flag`: registered bit meanings; the collector guards against flag-code/bit collisions.
- `import_batch`: batch provenance and row statistics.
- `rainfall_provenance`: one record per day with `day_utc`, `classification`, `source_system_id`, `method`, `observation_count`, `confidence`, `audit_reference` and `notes`.

### 4.2 Observations and conflicts

- `hws_direct_raw_sample`: exact `source_epoch`, sensor ID, value, quality flags, collection time and `finalized` state; unique by `(sensor_id, source_epoch)`.
- `sensor_observation`: canonical UTC-minute records, values, extrema and their timestamps, source resolution, batch ID and quality flags.
- `hws_direct_minute_conflict`: records attempted minute values that differ from existing canonical observations.
- `hws_direct_live_receipt` and `hws_direct_live_conflict`: live receipt/conflict audit support.
- `derived_weather_observation`: derived metrics such as dew point, heat index, wet bulb, wind chill and lightning attributes.

### 4.3 Daily and monthly

- `weather_daily`: **one row per UTC day**, containing the latest observed daily counters and `updated_at_utc`; it is **not** an intraday history table.
- `weather_daily_observation`: observed counter snapshots keyed by UTC minute, including `day_utc`, `rain_today_mm`, maximum daily gust, sunshine hours and lightning strikes, plus flags.
- `daily_summary`: completed-day meteorological statistics, `rain_mm`, observation count, expected count, completeness and quality flags.
- `monthly_summary`: aggregation of daily rows with explicit handling of incomplete periods.

`weather_daily_observation` is maintained at roughly one-minute intervals, with retention configured by the collector as `timestamp_utc < current_minute - 8 * 86400`. This is a **rolling eight-day time threshold**, not exactly eight calendar-day partitions.

### 4.4 Health tables

Meteobridge live health observations are populated. Other schema objects, including `meteobridge_health_daily`, `pi_health`, `pi_health_daily` and `repository_health`, were identified as empty or not actively written during the audit. Their existence is not evidence of a failing service; implementation is deferred unless a specific operational requirement is agreed. Nothing in the shipped code reads or writes these tables (only the schema defines them); they may be dropped or left unused, and any future health reporting should be built on `meteobridge_health` and the QC status JSON instead.

## 5. Ingestion and minute aggregation

1. The direct collector polls Meteobridge `template.cgi` for station-specific selectors, values and source timestamps.
2. Measurements are checked for availability, age, plausibility and mapped sensor identity.
3. Accepted exact-second samples are staged with `INSERT OR IGNORE` to avoid duplicate source timestamps.
4. Samples are grouped into UTC minute buckets; finalisation uses a configurable lag (default one extra minute).
5. Aggregation uses arithmetic means for ordinary scalar readings, circular means for direction and latest-value semantics for designated counters/events.
6. Canonical inserts use `ON CONFLICT ... DO NOTHING`; differing values are logged to conflict tables, not silently overwritten.
7. Finalised raw samples are pruned under the collector's separate raw-retention policy (default seven days).

The collector's `rain0total-sum1` minute-accumulation writes remain **disabled** pending precise window-alignment semantics. This does not prevent collection of rain rate or observed daily accumulation.

## 6. Rainfall semantics and provenance

### 6.1 Three distinct products

| Product | Canonical input | Output | Interpretation |
|---|---|---|---|
| Rain rate | `rain0rate` | `weather_rainfall_minute.json` | Observed intensity (mm/h), not an accumulation |
| Rain Today | Meteobridge `rain0total-sumday` sampled into `weather_daily_observation` | `weather_rainfall_today.json` | Observed cumulative counter (mm), with UTC-day reset |
| Completed-day rainfall | `weather_daily.rain_today_mm` finalised to `daily_summary.rain_mm` | `weather_rainfall_daily.json` | Completed daily rainfall (mm), with provenance |

No process should manufacture an accumulation by integrating rate. The Rain Today chart is a **stepped** plot of actual observed counter samples. When the history collector was first deployed on 4 December at about 15:02 UTC, the counter was already 0.6 mm; the earlier day's steps cannot be reconstructed reliably and are not backfilled.

### 6.2 Provenance classes

- `AUTHORITATIVE_DAILY`: reconciled completed-day Meteobridge `sumday`, confidence `AUTHORITATIVE`.
- `RECONSTRUCTED_MINUTE`: conservative historical reconstruction from minute observations, confidence `PROVISIONAL`.
- `UNRESOLVED`: insufficient or anomalous evidence, confidence `UNKNOWN`, daily rainfall remains `NULL`.

The 2026 audit reconstructed **258** days and deliberately left **76** unresolved. Those classifications are not to be revisited without new evidence. The three original authoritative days, 1–3 December, were followed by the 4 December 0.6 mm daily finalisation; the initial finaliser omitted its provenance, which was corrected by an idempotent nightly provenance registration enhancement.

### 6.3 Finaliser provenance behaviour

For a completed UTC day with valid `rain_mm`, the enhanced finaliser:

1. Confirms the `METEOBRIDGE_LIVE` source exists.
2. Confirms a matching `weather_daily` counter exists for that day.
3. Reconciles the authoritative counter with the computed daily summary.
4. Inserts `AUTHORITATIVE_DAILY` provenance with `AUTHORITATIVE` confidence and a nightly audit reference **only if the day has no existing provenance**.
5. Commits or rolls back provenance together with the daily and monthly summary transaction.

Existing `RECONSTRUCTED_MINUTE` and `UNRESOLVED` classifications are not overwritten. The tested 4 December record uses source ID 3, method `Meteobridge weather_daily sumday` and audit reference `nightly-2026-12-05`.

## 7. Historical archive and completeness

- Daily summaries extend back to **2011**; full minute-level canonical history is concentrated from **2023 onward**.
- The historical audit found approximately **46.45 million** canonical sensor observations as of 4 December 2026.
- Low `completeness_pct` in some legacy years (especially 2016–2019) does **not** mean the daily fields are absent; historical recording frequency and field availability are separate dimensions.
- 2021 gaps were examined against original Weather Display files. Supplementary Vantage data existed for some missing days but did not supply complete outdoor weather/rainfall records. Recovery of those partial records was **explicitly declined**.
- Historic channel identity changes must be handled through dated evidence, not assumptions that a channel always represented the same sensor.

**`daily_summary.completeness_pct` definition:** `100 × count(th0temp minutes in the UTC day) / 1440`. It is therefore a measure of Davis outdoor-temperature minutes only, not of every sensor. Days below 95% (`--minimum-completeness`) get the `PARTIAL_OBSERVATION` quality flag, and monthly `complete_days`/`incomplete_days` use the same 95% threshold. The back-fill's per-sensor-hour test (fewer than 60 rows) is stricter and independent of this figure.

Completeness measures must state their denominator: observed minutes, days with a particular field, or days with known rainfall. Monthly/annual rainfall totals are not described as complete when any constituent day is unknown.

## 8. Nightly finalisation and QC

### 8.1 Finaliser

Service: `weathercam-daily-summary.service`  
Executable: `/mnt/weathercam/weather/finalise_daily_summary.py`  
Normal schedule: approximately **00:10 UTC** for the previous completed UTC day.

The finaliser reads canonical observations, obtains daily rainfall from `weather_daily`, upserts `daily_summary`, rebuilds `monthly_summary`, registers authoritative provenance and checks SQLite integrity before commit. It supports `--date`, `--dry-run` and controlled current-day diagnostics. Dry-run rolls back all writes.

### 8.2 QC

Service: `weathercam-weather-qc.service`  
Normal schedule: approximately **00:20 UTC**.

The verified QC checks include SQLite quick check, source sentinel values, plausibility, recent Davis observation, completed daily summary and daily rainfall reconciliation.

**First unattended post-change result (5 December):** Finaliser committed 4 December with **1,399/1,440** observations (**97.153%**) and **0.6 mm** rainfall; QC returned **OK=6, WARN=0, BAD=0**. The counter reset correctly from 0.6 mm on 4 December to 0.0 mm at 00:00 UTC on 5 December. The current-day JSON contained only 5 December samples.

## 9. JSON and website publication

### 9.1 Principal feeds

| File | Meaning |
|---|---|
| `weather-live.json` | Latest weather values, including live indoor temperature, rain rate and today's rainfall |
| `weather_station_minute.json` | Canonical minute weather samples |
| `weather_station_series.json` | General weather history; **do not use its repeated `rain_today_mm` values as authoritative intraday counter history** |
| `weather_rainfall_minute.json` | Minute rain-rate samples |
| `weather_rainfall_today.json` | Actual observed current-UTC-day cumulative rainfall samples |
| `weather_rainfall_daily.json` | Completed daily rainfall, quality and provenance |

The SQLite publisher reads production SQLite and writes JSON under `/mnt/weathercam/logs/`. The dashboard generator copies those feeds into site output and publishes the website with remote verification. Publisher snapshots may trail the collector by one or more minutes; compare JSON with SQLite **only through the last published sample timestamp**, not against all newer rows.

### 9.2 Website behaviour

- **Rainfall:** minute rain-rate graph; stepped Rain Today from observed counters; historical daily/monthly totals; year selection; known-only versus complete-period cumulative comparisons; provenance and completeness; CSV export.
- **Graphs:** Rain Today uses the same observed feed as Rainfall, with stepped rendering. Other graphs retain their existing series semantics.
- **Shared `site.js`:** supports stepped SVG paths and zoom on those paths.
- **Historical gaps:** known-only cumulative lines break at unknown dates and continue with the sum of known rainfall; complete-period lines stop at the first unknown day. Neither mode silently treats unknown days as zero.

The published application baseline is V2026.12.04.03; the preceding V2026.12.04.02 release remains available for website rollback.

## 10. Services, timers and health

### Continuous services

- `meteobridge-direct-v3.service`
- `weathercam.service`

### Active timers verified after the December reboot

- `sqlite-weather-publisher.timer`
- `weathercam-dashboard.timer`
- `weathercam-alerts.timer`
- `weathercam-daily-summary.timer`
- `weathercam-weather-qc.timer`
- `weathercam-backup.timer`
- `weathercam-update.timer`
- `weathercam-digest.timer`

The timer-triggered `.service` units normally return to `inactive (dead)` after successful `oneshot` execution. That is expected. The post-reboot inventory showed both continuous services and all eight timers active, with **zero failed systemd units**.

### Routine checks

```bash
systemctl is-active meteobridge-direct-v3.service weathercam.service
systemctl list-timers --all
systemctl --failed --no-pager
sqlite3 /mnt/weathercam/data/harpenden_weather.db 'PRAGMA quick_check;'
journalctl -u weathercam-daily-summary.service --since today --no-pager
journalctl -u weathercam-weather-qc.service --since today --no-pager
```

Do not treat absence of `ssh.service` activity as a weather-pipeline fault when operating through the local desktop/VNC session.

## 11. Backup, retention and recovery

### 11.1 Backups and test isolation

- Preserve timestamped production collector, publisher and finaliser backups before replacement.
- Use SQLite `.backup` to create a **disposable clone** for testing; never copy a live database file without considering WAL state.
- Validate `PRAGMA quick_check` and, where relevant, `PRAGMA foreign_key_check` on clones.
- Exercise dry-run, commit, repeat-run/idempotency and rollback behaviour before production change.
- Keep website releases immutable in principle, with an atomic `current` symlink switch and a verified previous release.

### 11.2 Retention

| Data | Policy |
|---|---|
| Collector raw staged samples | Default 7 days after finalisation |
| Observed daily-counter minute history | Rolling 8-day timestamp threshold |
| Canonical minute observations | Long-term historical store; no automatic short rolling deletion established here |
| Completed daily/monthly summaries | Historical archive |
| Rainfall provenance | Historical audit record |

### 11.3 Rollback separation

A website symlink rollback does **not** revert the directly deployed collector, publisher, finaliser or SQLite schema. Roll back each component independently, using its pre-change backup, and validate service status and data integrity afterwards. Do not delete a new SQLite table merely because a code rollback occurs; first evaluate data preservation and migration dependencies.


## 11.4 SQLite backup automation addendum (5 December 2026)

The existing `weathercam-backup.service` archives camera logs and optional configuration, **not** `/mnt/weathercam/data/harpenden_weather.db`. Its daily 02:30 backup uploads have succeeded, but some `tar` runs warned that live log files changed during archiving. These archives must not be described as SQLite database backups.

### Verified manual recovery baseline

On 5 December 2026, the SQLite 3.40.1 online `.backup` command created a consistent **3.2 GB** database snapshot without interrupting the collector. The snapshot passed `PRAGMA quick_check`, and gzip level 1 compressed it to **898 MB**. `gzip -t` passed. Decompression into a separate database passed `PRAGMA quick_check`, and SHA-256 plus `cmp` proved the restored file byte-for-byte identical to the original snapshot. The restored database contained **46,507,517** sensor observations, **4** authoritative, **258** reconstructed and **76** unresolved rainfall provenance days, and **1,183** intraday counter observations.

### Prepared automation (not yet confirmed installed)

The companion package `HWS_SQLite_Backup_Automation.zip` contains:

- `hws-sqlite-backup.sh`: uses SQLite online `.backup`, `quick_check`, gzip level 1, `gzip -t`, SHA-256, atomic local publication, locking and retention after success.
- `hws-sqlite-backup.service`: one-shot backup run as `mgs`, with lower scheduling priority.
- `hws-sqlite-backup.timer`: intended daily **03:00 UTC** execution.
- `README.md`: installation and verification instructions.

The default local retention is **14 timestamped archives**. A remote destination is **optional and not configured**; the script supports an independently mounted, writable filesystem via `HWS_SQLITE_BACKUP_REMOTE`. A local snapshot on the same NVMe drive does **not** protect against device failure. Confirm a successful scheduled run, an off-device copy, and a restore rehearsal before claiming automated disaster recovery. The automation must not replace or modify the existing camera backup service.

### Operational verification

```bash
# After installation, perform one controlled backup and inspect its status.
sudo systemctl start hws-sqlite-backup.service
systemctl status hws-sqlite-backup.service --no-pager -l
journalctl -u hws-sqlite-backup.service -n 50 --no-pager

# Validate the latest archive checksum.
cd /mnt/weathercam/backups/sqlite
sha256sum -c "$(ls -1t harpenden_weather-*.db.gz.sha256 | head -1)"

# Enable scheduling only after the manual service run passes.
sudo systemctl enable --now hws-sqlite-backup.timer
systemctl list-timers hws-sqlite-backup.timer
```

**Status distinction:** manual backup, compression and restore are verified; automated scheduling and off-device replication remain pending until Jupiter-1 installation and validation.

## 12. Security and change management

- Credentials remain in restricted environment files; never commit or paste them into public logs or documentation.
- Keep publisher read-only against SQLite; only authorised collectors/finalisers write canonical data.
- Use `systemd` service permissions and resource controls appropriate to each component.
- Prefer focused guarded source patches, syntax checks and `git diff --check`.
- Commit tested repository changes and push to `origin/main`; document release/operational changes separately.
- Verify the deployed script checksums against the committed repository and confirm the active release symlink.

Relevant recent commits include:

| Commit | Change |
|---|---|
| `4f8c668` | Rainfall provenance and completeness indicators |
| `7626c21` | Observed intraday cumulative rainfall series |
| `74769a7` | V2026.12.04.03 deployment summary |
| `b7f5a68` | Logical indoor-temperature mapping |

The nightly provenance finaliser enhancement was tested and subsequently reported deployed; verify its final Git commit identifier from the repository before adding it to the release history.

## 13. Operational acceptance and remaining work

### Gap back-fill (replaces the Stage 7/8 recovery framework)

`backfill_sqlite_v3_missing.py` runs once a night at 03:20 UTC with a budget of 150 requests, 4 s between Meteobridge requests to spare its CPU (`weathercam-backfill.timer`, opt-in via `HWS_BACKFILL=1`). It finds minutes missing in the last 30 days for every sensor the collector writes, fetches them from Meteobridge, inserts absent rows only (`INSERT OR IGNORE`) and re-finalises affected daily/monthly summaries. The earlier Stage 5B-8 framework is retired in `archive/`.

### Confirmed complete

- SQLite v3 canonical storage and three-station collection.
- Controlled minute staging/finalisation with conflict safeguards.
- Historical rainfall recovery decisions and provenance.
- Intraday counter-history storage, current-day JSON and stepped graphs.
- Midnight counter reset, unattended daily finaliser and nightly QC.
- Indoor-temperature logical remapping without rewriting historical observations.
- Idempotent nightly authoritative provenance insertion tested on a clone, then reported deployed.

### Event-driven or deferred

1. **Backup protection:** install and validate the dedicated daily SQLite backup timer; configure and verify independent off-device replication.
2. **Next actual rain:** verify both Rainfall and Graphs display the same genuine vertical increase in the observed `rain_today_mm` counter.
3. **After at least eight days:** verify old `weather_daily_observation` rows are pruned at the configured rolling threshold.
4. **Ongoing:** verify future nightly finalisations register provenance without changing historical reconstructed/unresolved classifications.
5. **Deferred:** exact `rain0total-sum1` minute-window semantics; collector writes stay disabled, and the website has no current dependency on this selector.
6. **Optional:** daily health aggregation, Pi/repository health collection, legacy completeness semantics and inventory of obsolete scripts/test databases.

## 14. Verification appendix

### A. Sensor catalogue

```sql
SELECT id, station_id, code, measurement, unit, role,
       is_derived, is_active, confidence, notes
FROM sensor ORDER BY station_id, code;
```

### B. Rainfall provenance and completed day

```sql
SELECT classification, COUNT(*) AS days
FROM rainfall_provenance GROUP BY classification ORDER BY classification;

SELECT d.day, d.rain_mm, p.classification, p.confidence,
       p.source_system_id, p.audit_reference
FROM daily_summary AS d
LEFT JOIN rainfall_provenance AS p ON p.day_utc=d.day
WHERE d.day BETWEEN '2026-12-01' AND '2026-12-04'
ORDER BY d.day;
```

### C. Current-day counter history

```sql
SELECT day_utc, COUNT(*) AS samples,
       datetime(MIN(timestamp_utc),'unixepoch') AS first_utc,
       datetime(MAX(timestamp_utc),'unixepoch') AS last_utc,
       MIN(rain_today_mm) AS minimum_mm,
       MAX(rain_today_mm) AS maximum_mm
FROM weather_daily_observation
GROUP BY day_utc ORDER BY day_utc;
```

### D. Exact installed source mapping

```bash
grep -n "('thb0temp'" /mnt/weathercam/weather/weather_collector.py
sha256sum /mnt/weathercam/weather/weather_collector.py \
  /mnt/weathercam/HWS-Webcam-Control/meteobridge/tools/weather_collector_v3_3.py
readlink -f /mnt/weathercam/app/current
git -C /mnt/weathercam/HWS-Webcam-Control status -sb
```

### E. Schema inventory

```bash
sqlite3 -header -column /mnt/weathercam/data/harpenden_weather.db \
  "SELECT name, type FROM sqlite_master WHERE type IN ('table','index') ORDER BY type,name;"
```

---

**Maintenance note:** This is a production-grounded architecture reference, not a complete generated schema dump. Before treating it as a definitive configuration baseline, append verified full table DDL, the current sensor mapping export and installed systemd unit definitions from Jupiter-1. Do not substitute inferred values for those exports.
