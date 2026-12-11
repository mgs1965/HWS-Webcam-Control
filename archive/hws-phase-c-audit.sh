#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
ROOT=/mnt/weathercam/HWS-Webcam-Control
DB=/mnt/weathercam/data/harpenden_weather.db
OUT=${1:-$ROOT/docs/operations/phase-c-$(date -u +%Y%m%dT%H%M%SZ)}
[[ -f $DB && -d $ROOT/.git ]] || { echo 'Missing database or repository' >&2; exit 1; }
mkdir -p "$OUT"
OUT=$(realpath "$OUT")
# Read-only snapshot of schema and metadata. No credential files or service environments exported.
{
  printf '%s\n' '-- SQLite v3 production schema (read-only export)'
  sqlite3 "$DB" 'SELECT sql || ";" FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name;'
} > "$OUT/schema.sql"
sqlite3 -header -csv "$DB" 'SELECT id,station_id,code,measurement,unit,role,is_derived,is_active,confidence,notes FROM sensor ORDER BY station_id,code;' > "$OUT/sensors.csv"
sqlite3 -header -csv "$DB" 'SELECT id,code FROM source_system ORDER BY id;' > "$OUT/sources.csv"
sqlite3 -header -csv "$DB" 'SELECT bit,code FROM quality_flag ORDER BY bit;' > "$OUT/quality_flags.csv"
{
  echo '# Verified configuration baseline'
  echo
  echo "Generated (UTC): $(date -u -Is)"
  echo
  echo '## Database'
  echo '```'
  sqlite3 "$DB" 'PRAGMA user_version; PRAGMA quick_check;'
  echo '```'
  echo
  echo '## Application release'
  echo '```'
  readlink -f /mnt/weathercam/app/current || true
  git -C "$ROOT" log -1 --oneline
  git -C "$ROOT" status -sb
  echo '```'
  echo
  echo '## Script hashes (installed and repository)'
  echo '```'
  for f in /mnt/weathercam/weather/weather_collector.py /mnt/weathercam/weather/dashboard.py /mnt/weathercam/weather/finalise_daily_summary.py "$ROOT/meteobridge/tools/weather_collector_v3_3.py" "$ROOT/meteobridge/tools/sqlite_weather_json_publisher_v1_2.py" "$ROOT/meteobridge/tools/finalise_daily_summary.py" "$ROOT/ops/hws-sqlite-backup.sh"; do
    [[ ! -f $f ]] || sha256sum "$f"
  done
  echo '```'
  echo
  echo '## Counter retention observation'
  echo '```'
  sqlite3 -header -column "$DB" "SELECT COUNT(*) AS rows,datetime(MIN(timestamp_utc),'unixepoch') AS oldest_utc,datetime(MAX(timestamp_utc),'unixepoch') AS newest_utc FROM weather_daily_observation;"
  echo '```'
} > "$OUT/BASELINE.md"
{
  echo '# Installed HWS systemd units (no environment contents)'
  for u in meteobridge-direct-v3.service weathercam.service sqlite-weather-publisher.service sqlite-weather-publisher.timer weathercam-dashboard.service weathercam-dashboard.timer weathercam-daily-summary.service weathercam-daily-summary.timer weathercam-weather-qc.service weathercam-weather-qc.timer weathercam-backup.service weathercam-backup.timer hws-sqlite-backup.service hws-sqlite-backup.timer weathercam-alerts.timer weathercam-update.timer weathercam-digest.timer; do
    echo; echo "## $u"; echo '```ini'
    systemctl cat "$u" 2>&1 || true
    echo '```'
  done
} > "$OUT/systemd-units.md"
{
 echo '# Timers and service states'
 echo '```'
 systemctl list-timers --all --no-pager --full
 echo '```'
 echo; echo '## Failed units'; echo '```'
 systemctl --failed --no-pager
 echo '```'
} > "$OUT/systemd-status.md"
{
 echo '# Candidate obsolete/test artefacts (inventory only; NOTHING deleted)'
 echo
 echo 'Review each candidate against active services, scripts, and backups before removal.'
 echo '```'
 find /mnt/weathercam/meteobridge-analysis -maxdepth 2 -type f \( -iname '*test*.db' -o -iname '*clone*.db' -o -iname '*.db-wal' -o -iname '*.db-shm' \) -printf '%s bytes %TY-%Tm-%Td %TH:%TM %p\n' 2>/dev/null || true
 find /mnt/weathercam/weather -maxdepth 1 -type f \( -name '*.pre-*' -o -name '*.daily-series-new' -o -name '*.indoor-remap-new' \) -printf '%s bytes %TY-%Tm-%Td %TH:%TM %p\n' 2>/dev/null || true
 echo '```'
} > "$OUT/artifact-inventory.md"
{
 echo '# Counter history retention assessment'
 echo 'Policy: timestamp-based rolling 8-day cutoff, verified in collector code.'
 echo '```'
 sqlite3 -header -column "$DB" "SELECT day_utc,COUNT(*) AS samples,datetime(MIN(timestamp_utc),'unixepoch') AS first_utc,datetime(MAX(timestamp_utc),'unixepoch') AS last_utc FROM weather_daily_observation GROUP BY day_utc ORDER BY day_utc;"
 echo '```'
 echo 'This report observes current data only. Mark retention PASS only after at least eight days of live collection and verifying expired rows were removed.'
} > "$OUT/retention-review.md"
cat > "$OUT/README.md" <<'DOC'
# Phase C configuration audit outputs

Generated from Jupiter-1 using read-only SQLite queries and filesystem/systemd inspection. No production data, services, schedules or files are changed.

- `schema.sql`: actual schema DDL (review before publishing)
- `sensors.csv`: full sensor catalogue
- `sources.csv`, `quality_flags.csv`: reference catalogues
- `BASELINE.md`: release, checksums, integrity and retention snapshot
- `systemd-units.md`, `systemd-status.md`: unit definitions and timer states
- `artifact-inventory.md`: potential temporary files, **not a deletion list**
- `retention-review.md`: observational retention status

## Publication safety
Review exports for private paths, secrets, credentials and unexpected tenant details before committing. Unit definitions may contain arguments or Environment= values: redact any credentials before publishing. Do not commit database files, test clones, backup archives, credentials, or environment files.

## Architecture update
Use these exports to update `docs/architecture/SQLITE_V3_ARCHITECTURE.md` with verified schema, sensor mappings, timers and backup behaviour. Do not overwrite it automatically. Record source commit and date. Eight-day expiry remains pending until sufficient elapsed time.
DOC
printf 'Phase C read-only audit written to %s\n' "$OUT"
