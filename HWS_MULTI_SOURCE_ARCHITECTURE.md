# HWS Multi-Source V1.0: production baseline and integration design

## Verified on `juipter-1`, 2026-12-15

Inspected the installed systemd metadata, deployed Python, live catalogue and
SQLite DDL (`mode=ro`, `query_only` for schema inspection). No service was
started or stopped and no production data, configuration or schemas were
changed. Deployed line references below are from this inspection.

| Installed unit | Entrypoint and role |
| --- | --- |
| `meteobridge-direct-v3.service` (running) | `/mnt/weathercam/weather/weather_collector.py:444` `main`; `--all-sensors --commit --interval 60 --db /mnt/weathercam/data/harpenden_weather.db`. |
| `meteobridge-wittboy-rain.{timer,service}` (hourly at :03) | Same Python, `--wittboy-rain-hour --rain-hours 3 --commit`; `collect_rain` at :183 and `write_rain_archive` at :161. Despite the unit name, it reads completed minute rain for Davis, Wittboy and Tempest (catalogue at :24). |
| `weathercam-backfill{,-catchup}.{timer,service}` | `/mnt/weathercam/weather/backfill_sqlite_v3_missing.py:559` `main`. Nightly 03:20 UTC: 30 days, 150 requests, 4s pacing. Hourly at :15: 2 days, 3 requests, 8s pacing, separate catch-up status JSON. Both units run with `--commit` against the canonical DB. |
| `sqlite-weather-publisher.{timer,service}` | `/mnt/weathercam/weather/dashboard.py:1734` `main`, every minute, canonical DB to `/mnt/weathercam/logs`. |
| `weathercam-dashboard.{timer,service}` | `/mnt/weathercam/app/current/weathercam_dashboard/dashboard.py`; deployed feed copy at :863 packages local JSON for site publication (tracked counterpart `weathercam_dashboard/dashboard.py:686`). |
| `weathercam-weather-station.service` (running) | `/mnt/weathercam/app/current/weather_station.py:702` `main`, 30-second interval; separate Meteobridge fetch/JSON path (`fetch_meteobridge` :208, `write_json_atomic` :598), not the canonical minute ingestion interface. |
| `weathercam-daily-summary.{timer,service}` | `/mnt/weathercam/weather/finalise_daily_summary.py:1260` `main`; observation statistics :250, summary upserts :683/:990. |
| `hws-sqlite-backup.{timer,service}` | `/mnt/weathercam/weather/hws-sqlite-backup.sh`, 03:00 UTC. Tracked analogue `ops/hws-sqlite-backup.sh:4-26` uses a controlled SQLite online backup and checks the snapshot. Do not assume it also backs up staging. |

Installed units above resolve under `/etc/systemd/system`; direct and rain
collectors and the two backfills run as `mgs` and use
`/etc/weathercam/dashboard.env`. Credential values were not collected.
`/mnt/weathercam/app/current` resolved to `HarpendenWeatherCamera-V2026.12.15.04`.
The separate `/mnt/weathercam/weather` directory is not a Git checkout.
`cmp` confirmed deployed collector, publisher, and finaliser differ from
`meteobridge/tools/weather_collector_v3_3.py`,
`meteobridge/tools/sqlite_weather_json_publisher_v1_2.py`, and
`meteobridge/tools/finalise_daily_summary.py` respectively. The deployed
`recover_live_meteobridge_minutes_v2.py` matched the tracked root file.
`backfill_sqlite_v3_missing.py` has no tracked counterpart at the branch base.
Do not roll these files back to repository copies to add the new feature.
Installed Stage 8 preview/checkpoint timers were disabled; Stage 8 is not
part of this design.

### Canonical schema, identity and writes

- **Authoritative:** live `/mnt/weathercam/data/harpenden_weather.db`,
  `PRAGMA user_version=3`, WAL. `docs/operations/phase-c-20261205T154255Z/schema.sql`
  is a historical snapshot (index :7, `import_batch` :114, `sensor` :322,
  `sensor_mapping` :338, `sensor_observation` :354, `source_system` :369,
  `weather_station` :394). Neither the root `weather_schema.sql` nor
  `meteobridge/meteobridge-schema-v3.sql` defines the production contract.
- `weather_station.id` identifies Davis 0, Wittboy 1, Tempest 2.
  `sensor.id` resolves from `(station_id, code)`; measurement, unit, role and
  confidence are separate fields. `sensor_mapping` supports time-bounded
  physical identities. Verified Davis IDs: `th0temp` 1, `t3temp` 3,
  `th11temp` 6; those codes do not prove present-day RF channels. Wittboy
  has alternate wind/rain codes. Tempest `thb2!0temp/hum` are *alternate
  outdoor* metrics, not indoor. Absolute and sea-level pressure are
  separate; lightning energy uses a Meteobridge-specific unit.
- Canonical `sensor_observation` is `WITHOUT ROWID`, primary key
  `(timestamp_utc, sensor_id)` plus a sensor/time index. Time is UTC epoch
  seconds at the start of the minute for live rows. Value, extrema, extrema
  timestamps, source resolution and quality flags are separate fields.
  Provenance is `import_batch_id` → `import_batch.source_system_id` →
  `source_system`. Existing source codes are Meteobridge live/import/recovery
  and Weather Display; do not label direct receivers as Meteobridge.
- `weather_collector.py`: `fetch` :101 requests `template.cgi`;
  `parse` :199 validates timestamps, values and freshness (default max
  age 180s); `validate_db` :348 resolves v3 sensor IDs. `stage` :386
  inserts exact-time samples into the **production** internal raw table
  `hws_direct_raw_sample`, keyed by `(sensor_id, source_epoch)`; replays are
  ignored. This is not a suitable multi-source staging table: there is no
  receiver dimension and different sources would suppress one another.
- `finalize` :398 applies a one-minute extra hold by default, then calls
  `aggregate` :361 (scalar mean/min/max, circular direction, latest for
  lightning). It creates a Meteobridge live batch, inserts canonical
  rows with `ON CONFLICT ... DO NOTHING` (:415), records discrepant
  existing values (:419-421), marks raw samples finalized and prunes old
  raw rows (:429-430). The deployed version also carries certain slow
  readings into a short gap (:423-428). Preserve this existing fallback
  behaviour separately; a carried value is not a new measured candidate.
  `main` :482-485 also writes unrelated health, battery and derived data.
- Live rain totals are deliberately rejected by `parse` pending window
  alignment. `write_rain_archive` :161 inserts eligible absent minute
  archive rows; rain rate, increments and rolling/cumulative amounts
  are not interchangeable.

### Backfill and publication

The simplified backfill uses `find_incomplete_hours` (:142) to look for
incomplete sensor-hours outside a three-hour live safety lag (:38).
It shares a non-blocking lock (:74, :585) and persists attempt state
with a three-day retry interval for incomplete attempts (:63).
`run` (:224) budgets/paces requests through `fetch_hour` and
`parse_minutes` in `recover_live_meteobridge_minutes_v2.py` (:150/:197).
`backfill_hour` (:187) rejects sentinels/out-of-range values and inserts
only missing minutes, counting disagreements. Existing mirror, short-gap
carry and sea-level derivation are invoked at :368-377; affected days
are re-finalised at :624-635. Neither the recovery script's CLI nor
Stage 8 drives these services.

The SQLite publisher's `connect_ro` (:65) opens the canonical DB read-only
and optionally attaches a read-only pre-2023 archive. `sensor_ids` (:87)
and `latest_values` (:93) resolve the catalogue and query canonical values;
`minute_series` (:145) reads minute values; `main` :1796-1823 reads daily
summary/provenance; :1887-1909 writes JSON via `atomic_json` (:76).
The site's release-packaged dashboard consumes/publishes these feeds.
Keep all consumers unchanged, including the independent Meteobridge-fed
`console.html` and `weather34.html` deployments.

### Receiver evidence

- The configured GW3000 `/get_livedata_info` endpoint responded read-only; `common_list`
  contained outdoor temperature, humidity, wind, solar and UV values,
  and `piezoRain` included WS90 diagnostics. This is evidence the
  gateway is reporting Wittboy readings now, not a sensor-clock freshness
  guarantee: ordinary readings have no per-measurement source time in
  this response. `wh25` reported indoor temperature/humidity and absolute
  and relative pressure. The paginated `get_sensors_info` roster confirmed
  registrations for the WS90 and a separate lightning sensor, both with
  signal. Lightning reported zero strikes and no last-event distance/time.
  The [GW3000 manual, §8.10](https://oss.ecowitt.net/uploads/20260320/GW3000Manual.pdf)
  documents FAT32, Web UI card management and CSV files, but the
  [published local HTTP endpoint list](https://doc.ecowitt.net/gw-http-api/)
  does not specify an SD-history endpoint. The installed firmware's
  card-management UI nevertheless exposes a read-only file list and CSV
  download. See the [SD export inspection](HWS_MULTI_SOURCE_DEVELOPMENT_PLAN.md#gw3000-sd-export-inspection)
  for field and timestamp evidence. These are five-minute gateway archive
  records, not individually timestamped sensor readings. No SD recovery
  job is proposed.
- A bounded passive UDP probe on port 50222 received 11 `rapid_wind`,
  one `device_status` and one `obs_st`. It did not store captured data
  or send packets. This confirms live receipt and parsing, not full sensor
  acceptance or archive equivalence. Reference:
  [WeatherFlow UDP v170](https://weatherflow.github.io/Tempest/api/udp/v170/).
- No Meteostick is attached; it is on order. The
  [Smartbedded manual, pp. 3–7](https://www.smartbedded.com/files/manual-en.pdf)
  documents 115200 baud 8N1, transmitter masks, Davis Europe (`m1`) and
  computed output (`o1`). It explicitly documents firmware CRC filtering
  for raw `o0`; test the actual firmware's computed-mode integrity or
  validate raw frames before enabling Davis promotion. The
  [WeeWX Meteostick driver](https://github.com/weewx-packages/weewx-meteostick)
  is a GPL-3.0-or-later reference, not a code dependency. No driver code was
  copied. The built-in Meteostick barometer measures at the receiver,
  not through Davis RF. Ground, greenhouse and soil/leaf physical mappings
  remain unverified; probe numbers in fixtures are not site mappings.

## Proposed, not active

Use `/mnt/weathercam/data/hws_collector_staging.db` for a future approved
deployment: separate file on the same local ext4 NVMe mount with ample
space, parent owned by `mgs:mgs` (0755). Use no default database in
development; use disposable DBs and explicitly provision a restricted
staging path at deployment. Short packet transactions, WAL, bounded lock
timeout, and independent receiver restarts; approve staging retention and
online backup separately, not by adding it silently to canonical backups.

The collector boundary is a received packet/poll envelope and measurement
rows: station + receiver + receiver-local sensor identity, measurement,
original units/value, observation and reception times, validation status,
kind and interval. Keep raw payloads and deduplicate only with defensible
source event identities; identical unstamped polls alone do not prove
duplicate observations. Use explicit, evidence-backed and time-bounded
crosswalks to map to physical sensors and then canonical codes. Unverified
channels remain staging-only. Never infer indoor Tempest readings.

Option C belongs immediately **before canonical minute insertion**, after
source-specific aggregation, not alongside or after `finalize`. Construct
Meteobridge and staging candidates independently for each physical sensor,
metric, UTC minute and aggregation semantic. Filter invalid, stale,
incompatible or unverified candidates; rank by configured per-sensor
preferences and deterministic freshness/source/event tie-breaks; record
disagreement with metric-specific tolerances (circular for direction).
Default to Meteobridge on disagreement until any override is approved.
Never average between receivers or instruments. Unstamped polls require
an explicit per-metric eligibility policy; reception time is never
promoted to source time. Rapid wind, events and rain counters do not
automatically qualify as ordinary archive minute rows.

There is **no generic production ingestion API** to call as-is.
`finalize` is hard-wired to a Meteobridge raw buffer and batch. On an
isolated fixture, prototype an adapter around its existing insert-only
transaction contract; for eventual integration, baseline the deployed
source and extract/reuse the canonical insert within that same collector,
not a competing canonical writer. Preserve the rain/backfill/health and
no-staging paths. Prefer registered direct-source codes via the existing
`source_system`/`import_batch` relationship (data changes, no DDL);
keep selection evidence and raw event references in staging. Reconcile
shadow evidence before any production change. Preserve **all** existing
canonical rows by default, including null rows; any correction or
replacement needs a separate reviewed policy and explicit approval.

### Implemented read-only shadow pilot

`hws_multi_source.shadow` reads SQLite v3 and optional staging via SQLite
read-only connections. It uses the checked-in collector's `aggregate`
helper; its AST, helper and relevant constants matched the deployed file
inspected on 2026-12-15 (deployed SHA-256
`8a17f88455a3a8099739595526db49896ffdb6be8a09e728597a3838fe705a90`).
The CLI has no write or service-management mode. It reports per-minute
eligibility, sample references, source availability, disagreement,
canonical deltas and rows that would be filled or preserved.

The pilot accepts only station 2 temperature, humidity, station pressure,
solar radiation and UV. Each direct sample must be from an `obs_st`
packet for the exact configured hub/device, with the expected metric and
unit, a genuine source timestamp, and a crosswalk covering the entire
minute. Percent and millibar are numerically identical to the expected
v3 percent and hPa representations. Each source forms its own sample
mean. Rain, wind, lightning, status, indoor aliases, and unstamped
GW3000/Davis data are not eligible. Conflicting Tempest values with the
same metric and timestamp quarantine that candidate minute.

The deterministic cutoff is minute end plus the configured lag.
Meteobridge's raw `collected_at_utc` is the poll **cycle start**, not
actual sample receipt, and the report labels it accordingly. When it
precedes the source timestamp the sample is excluded and counted rather
than inventing an availability time. Historical canonical rows in the
report reflect the current read-only snapshot, not historical DB state
at the cutoff. The report does not select any replacement for an existing
row, including an explicit null. No writer has been integrated.

### Fixture-only write rehearsal

The checked-in collector's `finalize` now calls `insert_live_minute`,
an extraction of its existing insert-only statement with identical
columns and conflict handling. The deployed `finalize` was not changed;
its current minute insert SQL and `aggregate` matched the checked-in
contract on 2026-12-15. Other deployed behaviour, including the
short-gap carry, remains outside this rehearsal.

`hws_multi_source.rehearsal.rehearse_tempest` has no CLI or service
entry point and rejects persistent or attached databases. In a disposable
v3 clone, a shadow-selected Tempest gap is rechecked in a transaction
before the insert. It uses `source_system` and `import_batch` to record
the direct receiver, capture ID, source and reception times, decision
cutoff and staging references without a schema change. It never uses the
Meteobridge live quality flag for Tempest. Inserts and provenance roll
back together on failure. This does not authorise a live writer,
registration in production, or promotion of the experimental crosswalk.

The bounded paired pilot on 2026-12-15 corroborated the station 2 device
identity from observed data: one hub/device pair, 25 of 25 raw readings
within Meteobridge's display precision, and source timestamps 1–3
seconds apart. Solar radiation changed at all five matched timestamps.
This supports the crosswalk for the six-minute capture only; it is not
confirmation of the Meteobridge configuration or proof of a permanent
mapping. The report retains an eligible candidate's delta against the
canonical row even when that candidate was not selected. A `would_fill`
result against a recent snapshot may reflect normal finalizer delay;
check whether the canonical row appears before counting a permanent gap.

### Operator-supplied Meteobridge alias snapshot (2026-12-15)

The supplied list records **Meteobridge input selectors → logical
aliases**, not a device-to-receiver crosswalk. The deployed collector
catalogue (`weather_collector.py:29-41`) and live SQLite v3 sensor
catalogue were checked read-only. Do not apply this snapshot to earlier
periods; it did not include effective dates.

| Supplied alias mapping | Relevance to HWS v3 |
| --- | --- |
| `th0!0temp` → `th0temp`; `th0!0hum` → `th0hum` | Matches the deployed Davis outdoor selectors. |
| `t0!3temp` → `t3temp` | The deployed collector reads the logical alias; v3 labels it ground temperature. This does not identify a Davis transmitter or probe. |
| `th0!10{temp,hum}` through `th0!13{temp,hum}` → `soil0{temp,hum}` through `soil3{temp,hum}` | Confirms four Meteobridge soil input pairs. v3 has `th10temp` and `th10hum`, not `soil0*`–`soil3*` canonical rows. The collector requests the `th10*` logical selectors; the supplied list does not establish their equivalence to a specific soil pair. |
| `thb1!0temp` → `thb0temp` | Confirms the logical indoor-temperature alias. v3 preserves the existing station 0 `thb0temp` and station 1 `thb1!0temp` series separately. |
| `wind1!0{wind,avgwind,dir}` → `wind1{wind,avgwind,dir}` | Confirms the extra wind aliases. v3 has station 1 primary logical and alternate input codes. The export alone does not establish which physical instrument supplies them. |

The export did not include `th11temp` (the existing v3 greenhouse code),
Tempest station 2 entries, or hardware identifiers. It cannot confirm
the wired/RF locations of the extra Davis sensors, or the configuration
side of the Tempest pairing. No selector, crosswalk, or schema was changed.

### Operator-supplied Davis transmitter configuration (2026-12-15)

| Davis transmitter | Configured role | Field verification still needed |
| --- | --- | --- |
| 1 | Integrated Sensor Suite (ISS), rain resolution 0.2 mm | Confirm RF reception and the rain counter before converting tips to rainfall. |
| 2 | Wind station | Confirm that this is the transmitter feeding the intended Davis wind series; do not infer it from the `wind1*` aliases. |
| 3 | Ground temperature station | Verify the received temperature against `t3temp`. |
| 4, pair 1 | Greenhouse soil temperature and soil wetness | Verify both received fields against the existing `th10temp` and `th10hum` series. Do not equate receiver probe numbers with Meteobridge alias indices. |
| 4, pair 2 | Greenhouse temperature only | Verify the received temperature against `th11temp`. No moisture reading is expected for this pair. |
| 4, pairs 3–4 | Unused | Do not map or publish readings for these pairs. |

These are current operator-confirmed physical assignments, not historical
assignments or observations from the new Meteostick. Use IDs 1–4 for the
first receiver acceptance run after authorisation. Confirm the receiver
reports the expected channels and values before enabling a crosswalk.
