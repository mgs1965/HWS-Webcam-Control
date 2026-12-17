# HWS Multi-Source V1.0: development plan and handover

Status: Phase 1 verified on `juipter-1`; staging, collector prototypes,
standalone selection and the read-only SQLite v3 shadow adapter are
implemented on the isolated branch.
The [architecture report](HWS_MULTI_SOURCE_ARCHITECTURE.md) is the
production baseline. The operator confirmed the Meteostick is on order
and not attached. That blocks RF acceptance, not protocol research,
fixture development, or work on any other phase.

| Phase | Depends on | Acceptance / progress |
| --- | --- | --- |
| 1. Inspection | — | **Complete:** installed units, runtime sources, read-only canonical DDL/catalogue, live gateway probe and Git drift recorded. |
| 2. Design | 1 | **Initial contract documented:** packet/measurement boundary, source identity, SQLite layout and insert-only integration. Close per-metric semantics, freshness thresholds, disagreement policy and time-bounded mappings with hardware evidence. |
| 3. Shared staging | 2 staging contract | **Complete for development:** UTC and original bytes, receiver-qualified rows, WAL concurrency, bounded lock handling, atomic packet writes, and restart-safe keyed replay verified. The writer refuses unrelated database schemas. Retention and backup remain pre-deployment gates. |
| 4. GW3000 | 2, 3 | **Live smoke and read-only SD export passed:** configurable HTTP polling (10s default), 14 staged fields including the valid lightning count. Ordinary live readings are unstamped. SD CSVs contain five-minute gateway archive timestamps, not sensor acquisition timestamps. No archive ingestion. |
| 5. Tempest | 2, 3 | **Fixture and passive receive checks passed:** `obs_st`, `rapid_wind`, `evt_precip`, `evt_strike`, `device_status`, `hub_status`, allowlisted device/hub, malformed UDP recovery and exact-datagram replay. Only regular, rapid wind and device status observed live. |
| 6. Meteostick | 2, 3 | **Receiver and site acceptance fixture tested:** EU setup, transmitter/probe separation, receiver barometer, RF diagnostics, fragment handling and reconnect; read-only audit covers expected probes and leaves unused channels unmapped. No receiver present on 2026-12-15. Field gate: configure only with approval, verify `o1` CRC treatment or validate raw frames, then confirm all four expected series from actual observations. |
| 7. Option C | 2, 3; verified or fixture mappings | **Standalone selector fixture-tested:** agreement, disagreement, outages, freshness, duplicates, physical identity/units/interval/semantics, tie-breaking and replay. Remaining: vetted crosswalk and per-metric rules, source-specific aggregation, provider integration and persistent decision provenance. |
| 8. Ingestion adapter | 1 deployed baseline, 7 | **Read-only adapter and isolated write rehearsal verified** with the v3 schema export and existing canonical insert. Source provenance, existing null/non-null preservation, replay, later Meteobridge conflict and rollback are tested. Live write integration remains gated; no active ingestion change. |
| 9. Shadow validation | 4–8 as available | **Paired field pilot verified:** 75/75 exact Meteobridge parity comparisons, then 25/25 and 100/100 matched Tempest readings in separate six- and 20-minute windows. Configuration-level identity confirmation, longer representative weather and field outage evidence remain open. |
| 10. Readiness | 9 and all hardware acceptance | Verify permissions, journald health/freshness, staging backup/retention, resource use, isolated recovery and rollback. No cutover without explicit approval. |

## Engineering and release gates

- One staging writer interface for all three stand-alone collectors; each
  run gets an explicit staging path and receiver identifier. Test only
  disposable paths. Run targeted tests per milestone; use realistic
  documented fixtures distinct from actual field evidence.
- Retain raw packet bytes, original units, nullable source time, reception
  time, receiver-local sensor identity, validation reason and interval.
  Staging schema version is independent of SQLite v3. `raw`, `derived`
  and `archive` measurements are separate; instantaneous, interval and
  event semantics must be checked before promotion. Source keys are
  receiver-scoped; repeated polls without a source key remain separate.
- Shadow mode never writes to SQLite v3. Pin the deployed source baseline
  before adapting it. Verify the default path without staging, existing
  history, compatibility with publishing and backfill, and provenance on
  isolated databases. No approval is implied for source registration,
  active configuration, service installation, schema changes or data
  corrections.
- The standalone selector requires a genuine source timestamp. The GW3000
  live poll and Davis computed RF format normally have none; determine
  whether and how to admit explicitly reception-timed candidates before
  treating those feeds as replacements. Never masquerade reception time
  as measurement time. Tempest's interval-end, previous-minute rain,
  status and instantaneous fields need distinct selection contracts.
- Tempest's rapid wind may deliver tens of thousands of packets each day.
  Measure staging growth and set retention/checkpoint/backup procedures
  before unattended operation; keep retention off during this milestone.
- Pre-cutover (approval required): record deployed checksums and unit
  definitions, verify authoritative DB backup/restore on an isolated
  path, stage service files offline, and rehearse a switch back to
  Meteobridge-only. Roll back collector code/config independently of
  website release. Keep rows and provenance; do not restore an old DB over
  newer observations as a routine rollback.

## Handover

- Development branch `hws/multi-source-v1`, worktree
  `/mnt/weathercam/HWS-Webcam-Control-multi-source`, based on `2331376`.
  The original `main` worktree had an edited SQLite architecture note and
  three untracked architecture documents; leave them untouched.
- Completed verification: **70 automated tests passed** across staging,
  collectors, selection, the v3 shadow adapter, Davis acceptance, v3
  write rehearsal and existing rain ingestion.
  One-shot gateway smoke used a temporary
  staging file; the passive Tempest probe retained no packets. The original
  production database was only inspected read-only.
- Reproduce fixture tests from the isolated worktree with
  `python -m pytest -q test_multi_source_staging.py test_multi_source_collectors.py test_multi_source_meteostick.py test_multi_source_selection.py test_multi_source_shadow.py test_davis_acceptance.py test_wittboy_rain.py`.
  The only collector dependency outside Python's standard library is
  `pyserial` for Meteostick (`requirements-multi-source.txt`); the tests
  use fixtures and do not open serial hardware.
- Open risks: deployment source drift; no ordinary GW3000 live source
  timestamps; SD archive measurement semantics; pending Davis hardware and
  field mappings; matched
  rain/wind semantics; historical correction policy is intentionally off.
- Recorded the operator's Meteobridge alias snapshot in the architecture
  report. It confirms existing logical aliases and four soil pairs but
  does not include the Tempest hardware ID or greenhouse selector.
  The separately supplied Davis configuration identifies transmitters
  1–4: ISS at 0.2 mm rain resolution, wind, ground temperature, and soil
  station. The operator confirmed soil pair 1 measures greenhouse soil
  temperature and wetness, pair 2 measures greenhouse temperature only,
  and pairs 3–4 are unused. The receiver-to-v3 crosswalk still requires
  actual Meteostick observations.
- Next: finish the 24-hour Tempest/GW3000 staging pilot and analyze coverage,
  agreement and any natural gaps. The operator confirmed only one Tempest
  on the network; paired readings corroborate its identity for the current
  setup. No production service or configuration changes, ingestion switch,
  or push.
- Before proposing live integration, re-baseline deployed collector
  source drift, verify the live finalizer/carry and simplified backfill
  interaction, and agree source registration and staging evidence
  retention. The memory-only rehearsal is not deployable.
- Remaining work: several focused development sessions for collectors,
  selection, adapter and shadow reporting, followed by hardware-dependent
  acceptance. Deployment timing cannot be estimated until RF verification
  and a shadow comparison window are available.

### GW3000 SD export inspection

Verified 2026-12-15 on `GW3000A_V1.2.6`. The gateway reports a healthy
SDHC/SDXC card and a five-minute logging interval. Its local web UI,
`cardInfo.html`, lists files via `GET /get_sdmmc_info` on port 80. The
page downloads a listed file via `GET /<filename>` on port 81. Use only a
specific listed CSV, with a connection timeout and size limit. Do not use
format, delete or interval-edit controls. No gateway setting was changed.

- Main and all-sensors December CSVs each gave 1,624 rows at the same
  unique epochs, without a gap from 2026-12-09 23:30:04 through 2026-12-15
  14:45:04 UTC. Every adjacent epoch was 300 seconds apart. The `Timestamp`
  column is Unix seconds; in this winter sample the `Time` text matches
  its UTC minute, omitting the four seconds. Use `Timestamp`, not
  timezone-free `Time`; summer/DST display behaviour was not tested.
- Outdoor and indoor temperature/humidity, wind speed/gust/direction,
  solar, UV, absolute and relative pressure, and both conventional and
  piezo rain rates were numeric throughout the main CSV. Keep the two
  rain channels and the two pressure types distinct. A populated column
  is not by itself proof of a physical sensor or a fresh measurement.
- The all-sensors file labels lightning separately: `Thunder time`,
  `Thunder count`, and `Thunder distance(mi)`. There were 1,613 zero
  counts and 11 unavailable counts. Every time and distance was `--`;
  the sample does not establish strike-event time, distance or count
  reset semantics. Do not convert an unavailable value to zero.
- This confirms a timestamped **gateway archive record** at five-minute
  cadence, not the acquisition time of any individual sensor value or
  the meaning of its aggregation. It cannot safely fill the existing
  one-minute stream. If five-minute archive use is ever proposed, verify
  per-field aggregation, physical identity and event semantics first.
  Keep that work separate from the existing backfill. No CSV was imported.

On 2026-12-16 the operator reset the archive and selected one-minute
logging. The first 279 rows in each file covered 09:55:44–14:33:44 UTC
with matching epochs and no cadence gaps. For outdoor temperature and
humidity, absolute pressure, and indoor humidity, all 266 matched
archive values per field agreed exactly with the nearest staging poll.
For varying fields the archive also differed from same-minute and
preceding-60-second poll averages. Treat these rows as timestamped
gateway snapshots, not sensor acquisition times or minute means.
The sampled archive covered no settled canonical gap for the five
comparison fields; it remains a read-only diagnostic source.

### Operating plan for staging

**Collector operations.** Tempest and Ecowitt write independently to
`/mnt/weathercam/data/hws_collector_staging.db`. On the Pi, use the
separate `hws-staging-tempest.service` and `hws-staging-ecowitt.service`
units with a checked-out collector release under
`/mnt/weathercam/staging-collectors/current`. Both restart on failure
and have no collection cutoff. The multi-day scoring window does not
limit collection. Tempest's allowlist lives in the private
`/etc/weathercam/hws-staging-tempest.env`; neither service reads the
production configuration. Use the individual systemd journals for
service logs. The database remains mode `0600`, with automatic
retention disabled. Keep raw payloads and local identifiers out of Git
and public reports. The authoritative data path and publishing do not
consume staging.

**Storage.** After about 24 minutes, 208 SQLite pages at 4 KiB used 832
KiB with no freelist pages; that projects to about 49 MiB/day for these
two stations, excluding WAL and logs. The logs then totalled about
11 KiB. Re-measure after the full pilot and again after Davis joins; the
short extrapolation is not a storage limit. Track the DB, WAL and logs
separately, plus available volume space. Initial planning targets: 14
days of raw staging (~0.7 GiB at the measured rate), a 2 GiB warning
threshold for active staging files combined, and a shared-volume
free-space warning below 5 GiB. Keep retention disabled until approved
and tested. A future pruner should batch by reception time, delete
dependent measurements before their receptions in one transaction per
batch, and protect any evidence window still needed for analysis. Test
busy handling and bounded WAL growth on a copy before enabling it.
SQLite reuses freed pages; do not routinely run `VACUUM` in the
collector path or remove WAL/SHM files by hand.

At about 109 minutes the main DB was 3.29 MiB (about 43 MiB/day
projected); WAL/SHM and logs brought the measured footprint to 3.37 MiB.
The last verified compressed NAS snapshot was 0.22 MiB for about 34
minutes of pilot data. A rough budget at the same compression ratio is
10 MiB per day of data in a snapshot: 14 days in a rolling DB would
imply roughly 2 GiB for 14 local snapshots and 4.1 GiB for 30 NAS
snapshots, not including margin. Full snapshots repeatedly contain
older days, so these are separate from the live DB capacity budget.
Re-measure from the full pilot and report actual compression/WAL peaks
before enabling staging-row deletion.

**Backup and rollback.** Use SQLite's online backup API (or CLI
`.backup`), not a copy of the live main file alone. Take a consistent
snapshot before any future retention run or upgrade; protect the snapshot
like the original and retain pilot evidence separately. A read-only
online backup of the running pilot was opened at an isolated path and
passed `quick_check`, `foreign_key_check`, application ID and both-station
data checks. For operational recovery, validate at a new path and switch
staging independently after approval. Do not restore or edit SQLite v3,
and do not treat stopping either collector as a website rollback.

The daily job is `ops/systemd/hws-staging-backup.{service,timer}`, enabled
at 04:00 UTC, separate from the existing 03:00 authoritative SQLite
backup. It reuses the deployed online backup helper with an explicit
staging source, private local destination
`/mnt/weathercam/backups/sqlite/staging`, independent lock, failure marker
and filename prefix. It keeps 14 successful compressed snapshots locally
and copies the archive and SHA-256 sidecar to the same validated CIFS NAS
mount as the authoritative backup. The helper retries unavailable NAS
copies and verifies the returned checksum. It does not back up the
historical archive as part of this job. Approved NAS retention keeps the
newest 30 staging snapshots and removes older staging snapshots and their
SHA-256 sidecars only after verifying a new NAS copy. Production backups
use a different prefix and are not affected. To roll back, disable only
`hws-staging-backup.timer` and preserve existing snapshots.

**Restart and alerts.** After a future approved service installation,
use one supervised unit per collector with bounded restart backoff.
Restart just the affected collector with the same database and receiver
identity; avoid a second listener or poller. Atomic writes and the
two-second default busy timeout are covered by isolated tests. Exact
Tempest datagram replay is deduplicated across restarts; untimestamped
Ecowitt polls are distinct receptions even if their values repeat.
Neither collector replays observations missed while it was down.

| Read-only health signal | Initial alert rule |
| --- | --- |
| Collector process exits unexpectedly | Alert via supervisor; treat the planned pilot expiry as expected. |
| Tempest regular observations | Alert at 180 seconds without a valid `obs_st`; hub status and rapid wind do not satisfy this check. |
| Ecowitt live observations | Warn after 30 seconds, alert after 60 seconds without a poll containing valid outdoor observations; this checks gateway availability, not sensor-clock freshness. |
| Payload errors and SQLite contention | Alert on sustained failures or loss of successful writes; do not alert solely on absent last-strike data. |
| Capacity | Alert on the staging size and volume limits above; confirm trends and WAL growth before taking action. |

These are proposed alert rules, not installed monitors. Before unattended
operation, run restore/restart and outage/recovery checks on isolated
paths, verify alert transitions and tune from the full pilot. No active
configuration changes, automatic deletions or cutover are authorized here.

Run `python3 -m hws_multi_source.health` from the collector worktree for a
read-only JSON check (exit 0 healthy, 1 warning, 2 critical, 3 check
failed). It checks Ecowitt poll reception with valid outdoor temperature
and humidity, and Tempest regular reception and source timestamps for
those two fields. It scans the last 64 KiB of each pilot log for SQLite
write errors since the last logged weather success; absence there does
not prove there were no errors. It reports database, WAL/SHM and log
sizes and available space. Save stdout privately and pass that file via
`--previous` on a later run to measure net footprint change, which can
include transient WAL or log changes. The check is not scheduled and
does not send notifications. Davis hardware acceptance remains pending
receiver delivery (expected by end of 17 December, not confirmed).

After the planned 24-hour expiry, the health command will report stale
data by design (Ecowitt warning at 30 seconds, critical at 60; Tempest
critical at 180). The outage/recovery transition is fixture-tested.
Leave this health check unscheduled; any future monitor must distinguish
planned expiry from an unexpected outage and notify on recovery, without
changing the separate backup alert or restarting the pilot.

### Reproduce the shadow pilot

Use `python3 -m hws_multi_source.pilot_report --staging STAGING_DB --v3
V3_DB --identity PRIVATE_CAPTURE_JSON --pilot-start UTC_EPOCH` for the
24-hour summary; add `--until UTC_EPOCH` for a shorter checkpoint. Save
the JSON privately. It excludes partial minutes and gives completed
minutes a three-minute settling buffer. Tempest uses the existing
minute selector and reports unfinalized raw data, raw data rejected at
the cutoff and missing raw/canonical rows separately. Ecowitt compares
the nearest valid poll to each Meteobridge collection-cycle time within
15 seconds. It also replays two hypothetical reception-time estimates
for outdoor temperature, outdoor humidity and station pressure: the
first valid poll at most ten seconds into the minute, and the median of
at least four distinct poll seconds with no gap over 20 seconds,
including the minute edges. Score estimates only against measured
Meteobridge live minute rows (not carried, recovered or null rows),
including a comparison on minutes both rules can score. Record the
actual poll times and count hypothetical gaps separately; these
estimates are diagnostic only and never write to SQLite v3.

The report also masks consecutive measured reference minutes in 1-, 5-
and 30-minute windows and scores complete recovery and agreement for
each rule. Overlapping windows are not independent; a gap in the
reference ends the window. This simulates missing Meteobridge data, not
a gateway outage, and cannot establish sensor-clock freshness.

For absent canonical rows, the report checks for raw samples pending
finalization and reads the existing backfill attempt ledger. Backfill
considers only whole hours ending at least three hours before the run.
No ledger row means no recorded outcome, not proof no request was made.
A zero-insert record for a non-core sensor can be an offline skip;
even a confirmed sensor-hour query does not record which minutes were
returned or rejected. Keep all decisions diagnostic. A production
fallback would need an approved policy for sufficient minute-level
evidence and how to handle a genuine observation that arrives later.

The fixture-tested `hws_multi_source.meteobridge_history.check_minute`
adds an exact-minute check for the three Ecowitt estimate fields. It
accepts an injected hourly history fetcher, uses the established
Meteobridge selectors, native value scaling and missing sentinel, and
returns `defer_to_backfill`, `review_gap` or `leave_untouched`. Review
requires an explicit all-sentinel record for the requested minute.
Omitted rows, errors, malformed or duplicate records and clock/epoch
mismatches do not establish absence. Bounded read-only probes on
2026-12-15 confirmed winter UTC labels (180 of 180 parsed temperature
rows across three hours). The installed firmware returns separate
`val`, `minval` and `maxval` edit records, now covered by fixtures.
At 12:30 UTC on 2026-12-15, all three fields returned usable values;
temperature matched the canonical row exactly. Both known temperature
gaps on 2026-12-14 (12:42 and 16:15 UTC) returned explicit all-sentinel
records. Missing humidity/pressure cases and summer/DST labels remain
unverified. The check has no scheduled caller, storage path or authority
to fill a gap. No device or database settings were changed.

The memory-only Ecowitt write rehearsal tests that policy's storage
mechanics, not backfill eligibility. It uses the canonical insert-only
helper to fill an absent row, records the actual poll times and values
under a fixture-only estimate source, and leaves sensor extrema and
their timestamps unknown. A later measured Meteobridge minute can
replace only a marked estimate in the fixture. The correction and its
audit batch commit together, and the original estimate batch is kept.
Existing null and measured rows are protected. Neither helper accepts
a file-backed or attached database, and neither is wired to a collector,
backfill job, or service. Production correction, including dependent
summary/refinalization behaviour, remains subject to approval.

### Proposed Ecowitt fallback acceptance and rollback

Record these proposed gates before reviewing the scheduled 12- and
24-hour summaries. They are not production settings or deployment
approval. The first day is an initial screen, not proof of reliability.

- Limit the initial scope to station 1 outdoor temperature (`th1!0temp`),
  outdoor humidity (`th1!0hum`), and absolute pressure (`thb1!0press`).
  Test at least seven representative days, including changing
  temperature, humidity and pressure, and rehearse an independent
  Meteobridge interruption and a GW3000 stale/failed-feed scenario
  without interrupting production. Hold a later window out of any
  rule tuning. Score against genuinely measured Meteobridge minute
  rows only, not carried or recovered values.
- Use the median of at least four valid, distinct poll seconds in the
  minute, with no gap over 20 seconds including minute edges. Require
  at least 95% estimate coverage of measured reference minutes and 99%
  within tolerance per field in held-out data: 0.5 °C, 3 percentage points
  RH and 1 hPa respectively. Report counts, signed bias, error tails
  and results by changing conditions, plus coverage and error during
  the 1-, 5- and 30-minute masked windows. Compare the first-poll rule
  on the same minutes. The operator accepts valid, time-covered polls
  from the verified Ecowitt staging receiver as estimate input even
  without a separate freshness signal. Known stale data is excluded.
  Identical readings do not establish freshness or staleness, and
  poll reception never becomes a sensor acquisition timestamp.
- Give the live collector and existing backfill priority for each
  sensor-minute. Require an elapsed backfill eligibility window, a
  recorded opportunity for that sensor-hour (not merely its age), no
  pending live raw sample, and affirmative exact-minute evidence of
  no usable Meteobridge value. An ambiguous ledger entry, omitted row
  or failed history read is not sufficient. Apply an insert-only
  recheck in the same transaction; preserve all existing rows,
  including nulls. Retain the estimate's method, poll times and
  provenance without inventing source timestamps or extrema.
- Before authorizing writes, rehearse a late genuine observation
  replacing only the marked estimate, keeping both provenances and
  auditing the correction and any dependent summary refresh. Test
  restart, replay, concurrent arrival and immediate disable on an
  isolated database. Confirm the website and normal backfill still
  behave as expected with the fallback disabled.
- Rollback: disable the proposed estimate writer independently and
  keep Meteobridge collection, backfill and publishing running.
  Verify no new estimate batches appear and measured ingestion
  continues. Preserve previously written estimates and provenance;
  review them individually for authorized correction rather than
  deleting rows or restoring an older database over newer data.

#### Seven-day trial and rollout readiness

Deployment units are templates. Set `HWS_STAGING_ECOWITT_HOST` in
`/etc/weathercam/hws-staging-ecowitt.env`, the Tempest hub and device in
`/etc/weathercam/hws-staging-tempest.env`, and `HWS_TRIAL_REPORT_DIR` in
`/etc/weathercam/hws-trial-tile.env`. Keep these local environment files,
private captures, and trial reports out of Git.

The scored dates are 18–24 December 2026 UTC. Review the final report on
25 December for the 31 December readiness decision. Reporting ends;
Davis, Tempest and Ecowitt collection continues. Meteobridge remains
authoritative unless a separate rollout is approved.

- Run `python3 -m hws_multi_source.readiness REPORT_DIR` to generate the
  private per-field decision sheet. Optionally supply `--review REVIEW_JSON`:
  an object keyed by canonical field code, with
  `confirmed_exact_missing_minutes` (UTC epoch minutes copied from
  independently verified exact-minute history), `representative_holdout`,
  `freshness_and_outages_reviewed` and `operator_rehearsal_passed`.
  The sheet intersects the exact-minute evidence with candidate minutes
  and confirmed backfill opportunities. A recommendation never authorizes
  production writes. Recheck all evidence at write time.
- Rehearse starting disabled, enabling one field only, checking the
  published comparison and estimate provenance, then disabling without
  stopping measured ingestion; use the v3 clone operator test. On rollback,
  preserve estimates and provenance, and only correct marked estimates
  through the separately audited correction path.
- The offline `davis_raw_compare` check decodes only direct TX1
  temperature, humidity and tip counters from saved `o3` captures.
  Packet reception timestamps were not saved in that capture; its
  comparison is window-level, not source time or production eligibility.
  Repeater frames and mappings for other transmitters remain out of scope.
- The Health trial tile warns if daily staging growth reaches **100 MiB/day**
  or free space falls below **20 GiB**. Use
  `python3 -m hws_multi_source.staging_capacity STAGING_DB REPORT_DIR`
  for a read-only check. At 100 MiB/day, 90 days would use about 8.8 GiB
  before sidecars and backups. Proposed retention, subject to approval:
  keep 90 days of raw staging online, preserve the entire trial and any
  evidence referenced by a decision or correction in verified archives,
  and keep daily summaries separately. Before any prune, restore an
  archive on an isolated path and rehearse a bounded, FK-safe deletion and
  checkpoint. Do not prune staging during the trial.

For a repeat trial, choose seven consecutive complete UTC dates distinct
from any tuning data. After each day closes, save one private snapshot
while raw samples are still retained:

```sh
umask 077
python3 -m hws_multi_source.ecowitt_trial daily --staging "$STAGING_DB" \
  --v3 "$V3_DB" --day "$UTC_DATE" > "$PRIVATE_DIR/$UTC_DATE.json"
python3 -m hws_multi_source.ecowitt_trial scorecard "$PRIVATE_DIR/"????-??-??.json
```

Run the second command only once the directory contains those seven
daily files. The scorecard compares shared reference minutes, measures
coverage against all measured reference minutes, and reports signed
bias, P95/max errors and a changing-weather subset. It combines daily
masked-outage results without counting windows across file boundaries.
The numeric screen is not a freshness or deployment decision.

The offline fallback gate abstains on disabled policy, existing rows,
pending raw samples, unconfirmed backfill, ambiguous history,
insufficient polls or known staleness. For unverified input it also
abstains when independent freshness is unknown. The staging rehearsal
checks the configured receiver, station, sensor slot, units, range and
poll coverage, and records the originating staging rows. The gate
grants review only, not permission to write. The isolated
correction test exercises the station-comparison JSON feed and the
daily scalar aggregation; the authoritative Davis daily summary is
unchanged by an Ecowitt correction because it uses station 0.

Additional bounded firmware checks on 2026-12-15 confirmed explicit
missing records for `th1!0hum` at 2026-12-14 16:15 UTC and
`thb1!0press` at 2026-12-14 12:42 UTC, both absent from SQLite v3.
This closes the sampled missing-record check for all three fields,
not summer/DST or every firmware response shape.

From the isolated branch, pass an explicit SQLite v3 path, TOML config
and completed UTC epoch-minute window (maximum two hours). For example,
the verified production parity window was `[1797335520, 1797336420)`;
the live raw buffer is retained for a limited time, so use recent times
once that window expires:

```bash
python -m hws_multi_source.shadow \
  --v3 /mnt/weathercam/data/harpenden_weather.db \
  --config shadow.tempest.example.toml \
  --start-utc 1797335520 --end-utc 1797336420
```

For a paired run, use `--staging` with a disposable capture and configure
`[sensor.direct]` under each mapped `[[sensor]]` entry. The keys are
`hub`, `device`, `valid_from_utc`, `valid_to_utc`, and `evidence`. Verify
the exact device against the Meteobridge channel before adding any
mapping. `prefer_direct` defaults to false; disagreements favour
Meteobridge irrespective of that setting. `max_age_seconds` and
`disagreement_threshold` are configurable per sensor. A `would_fill`
result is diagnostic only and never authorises or performs a write.

### Paired Tempest field evidence

The passive capture covered 12:20–12:26 UTC on 2026-12-15 in a
session-private staging file. It captured five regular observations
from one hub/device pair; 12:21 had no captured `obs_st`. The raw
Meteobridge feed covered all six minutes. All 25 captured pilot
measurements had a unique counterpart within five seconds and matched
within Meteobridge rounding; observed timestamp offsets were 1–3
seconds. UDP reception lag was 1 second median and 2 seconds maximum.
No eligible pair exceeded the configured disagreement threshold.

The first canonical snapshot was missing the 12:25 minute for all
five fields; all five rows appeared on a subsequent read with identical
shadow candidates and decisions. This was finalization delay, not
evidence that a new writer was needed. Against already stored rows,
maximum direct deltas were 0.05 °C, 0.49 percentage points humidity,
0.05 hPa, 0 W/m² solar radiation and 0.04 UV index. Local receiver IDs
and raw values are retained with `paired-shadow-report.json` and the
staging DB in the session artifacts, not in Git. These results are not
a multi-day acceptance test.

The extended passive capture covered **12:32–12:52 UTC** on
2026-12-15. It received 20 regular observations from one hub/device
and saw no other `obs_st` pair or malformed message. The receiver
also saw 397 rapid-wind messages, 20 device statuses and 59 hub
statuses; these were not used for selection. All five scalar fields
had 20 paired minutes and all 100 direct readings had unique
Meteobridge counterparts within rounding and 1–3 seconds of source
time. UDP reception lag was 1 second median and 3 seconds maximum.
The canonical snapshot, read three minutes after window close, had
all 100 rows; there were no disputed, excluded or would-fill minutes.

| Metric | P95 absolute direct-minus-canonical delta | Maximum | Pilot disagreement threshold (unchanged) |
| --- | ---: | ---: | ---: |
| Air temperature (°C) | 0.05 | 0.05 | 0.5 |
| Relative humidity (percentage points) | 0.43 | 0.45 | 3.0 |
| Station pressure (hPa) | 0.05 | 0.05 | 1.0 |
| Solar radiation (W/m²) | 0 | 0 | 30 |
| UV index | 0.05 | 0.05 | 1.0 |

This second capture supports the observed pairing, not a permanent
crosswalk or threshold retuning. It had no natural outage and does not
establish field fallback, extreme-weather performance or rain/wind
equivalence. Retained the raw staging DB and `paired-shadow-report.json`
in the session artifacts; no raw packets or local receiver identifiers
were added to Git.

On 2026-12-16 the completed 24-hour pilot had 103 Tempest candidates
without raw or canonical Meteobridge rows. Paced read-only history
checks covered all 39 candidate sensor-hours: exact history returned
usable readings for eight candidates and explicit missing markers for
95. Four of the 95 had no normal backfill ledger entry and were held
back. The ledger alone is not proof of an exact query for non-core
sensors; the direct exact-minute response supplied that evidence.

An in-memory v3 fixture rehearsed the remaining 91 inserts, preserved
all 7,087 existing observations in the pilot slice, and inserted zero
on replay. The audit is private (`tempest-fallback-history-24h.json`).
The fixture now uses the same replacement contract for Tempest and
Ecowitt: only fill absent same-station rows after normal backfill and
an explicit missing history record, rechecking canonical and raw rows
inside the transaction. Ecowitt SD snapshots also require independent
freshness evidence and are marked estimates, without sensor extrema or
acquisition timestamps. Valid late Meteobridge raw or exact history can
replace only a marked fallback for that sensor and minute. The original
batch is retained and linked by the correction audit. These are
memory-only checks; existing production ingestion remains insert-only.
SD freshness and real gap recovery are still unproven, and no
staging-to-production writer was enabled.

### Davis acceptance procedure once the receiver arrives

Before connecting the receiver, record the UTC time when the operator
moves `th11temp`, leaving `th10temp` unchanged. Once the post-move
window closes, run
`python3 -m hws_multi_source.davis_baseline --v3 V3_DB --pivot-utc MOVE_EPOCH --minutes 30`
and save the raw-reference comparison privately. A pre-move smoke
comparison found both channel medians moved from 13.6 to 13.3 °C in
the same hour; it verifies both traces are readable, not their physical
identity. The post-move comparison needs the actual time, and neither
comparison validates RF integrity.

1. Plug in the receiver and identify it with `ls -l /dev/serial/by-id`.
   Confirm the stable path resolves to the newly attached receiver,
   check access and whether another process owns it, and record the
   model/firmware from the label or verified receiver identification.
   Do not open or configure an unidentified or occupied serial port.
   Obtain explicit approval for receiver reset and EU configuration
   before the capture; the collector repeats setup on reconnect.
2. With that approval, use a new private disposable capture, not pilot
   staging or SQLite v3. From the collector worktree:

   ```sh
   umask 077
   timeout --signal=TERM --kill-after=20s 30m \
     python3 -m hws_multi_source.meteostick \
       --db "$CAPTURE_DB" --port "$SERIAL_BY_ID" --receiver davis-acceptance \
       --transmitter 1 --transmitter 2 --transmitter 3 --transmitter 4 \
       --configure-receiver
   ```

   Set `CAPTURE_DB` to a new private path and `SERIAL_BY_ID` to the
   confirmed device path. Keep production services running. Record
   UTC start and end epochs, receiver startup/reconnects and RF packet
   diagnostics. Timeout exit 124 is expected for the bounded capture;
   verify rows actually arrived. Extend with another bounded capture if
   conditions or slow probes leave inadequate evidence.
3. Audit the capture offline with
   `python -m hws_multi_source.davis_acceptance --staging CAPTURE_DB
   --v3 V3_DB --receiver RECEIVER --start-utc START --end-utc END`.
   Times are UTC epoch seconds. Both files are read-only to the audit.
   The report distinguishes absent channels, invalid fields, and
   unexpected data on unused fields. It compares each received value
   to the preceding exact-time Meteobridge raw sample, if it is at
   most 180 seconds old. It does not invent an RF source timestamp.
4. Confirm TX1 ISS (0.2 mm rain resolution) and TX2 wind are distinct.
   For the four acceptance channels, compare actual readings against
   Meteobridge under changing conditions; when values are too similar,
   use a safe, individually identifiable change or independent probe
   reading before signing off on the mapping.

   | Davis input | Expected Meteobridge code |
   | --- | --- |
   | TX3 ground temperature | `t3temp` |
   | TX4 pair 1 greenhouse soil temperature | `th10temp` |
   | TX4 pair 1 greenhouse soil wetness | `th10hum` |
   | TX4 pair 2 greenhouse temperature | `th11temp` |

   Pair 2 wetness and pairs 3–4 are unused. Treat unexpected valid
   fields as unresolved, not as new mappings. Check `o1` computed
   output CRC behaviour for the actual firmware against vendor
   documentation or verified raw-frame evidence. Packet counters and
   agreement alone are not CRC proof. A zero audit exit status means the expected
   measurements were decoded and paired without flagged channel issues;
   it is not an RF pass or promotion signal. Status 2 means the report
   has incomplete or unexpected evidence; status 1 means it could not
   be generated. Keep all computed RF readings unverified until the
   hardware checks pass.
