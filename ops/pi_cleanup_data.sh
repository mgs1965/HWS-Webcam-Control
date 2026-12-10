#!/usr/bin/env bash
# Pi disk tidy-up of /mnt/weathercam after the recovery work. Dry run by default.
#
#   (no flag)   list what would be retired, with sizes
#   --apply     MOVE the items into /mnt/weathercam/_retired-<date>/ (same disk,
#               instant, fully reversible; nothing is deleted)
#   --purge     delete every /mnt/weathercam/_retired-* folder (irreversible;
#               do this only after a few days of everything running normally)
#
# Never touched: the live database and its -wal/-shm, app/, dashboard/, logs/,
# frames/, timelapse/, keogram/, telemetry/, backups/*.tar.gz, the daily
# backups, nas-backups/ (NAS share), HWS-Webcam-Control/ (backup script runs
# from it), weather/ (see pi_cleanup_legacy.sh), WDExtract/ (original
# WeatherDisplay source data) and the original Meteobridge evidence files
# (dbase-corrupt-original, dbase-202611301423.gz, meteobridge-salvaged.db).
set -Eeuo pipefail

ROOT=/mnt/weathercam
HOLD=$ROOT/_retired-$(date -u +%Y%m%d)
APPLY=0
PURGE=0
for arg in "$@"; do
  case $arg in
    --apply) APPLY=1 ;;
    --purge) PURGE=1 ;;
    *) echo "Usage: $0 [--apply|--purge]" >&2; exit 2 ;;
  esac
done

if ((PURGE)); then
  shopt -s nullglob
  dirs=("$ROOT"/_retired-*)
  ((${#dirs[@]})) || { echo "No _retired-* folders."; exit 0; }
  du -sh "${dirs[@]}"
  read -r -p "Permanently delete these? type yes: " answer
  [[ $answer == yes ]] || { echo "Aborted."; exit 1; }
  sudo rm -rf -- "${dirs[@]}"
  df -h "$ROOT" | tail -1
  exit 0
fi

patterns=(
  # Rehearsal / test databases and scratch SQL from the recovery framework
  'meteobridge-analysis/hws-stage7-*'
  'meteobridge-analysis/hws-stage8-*'
  'meteobridge-analysis/stage8-*'
  'meteobridge-analysis/outage-recovery-v2-test-*'
  'meteobridge-analysis/provenance-finaliser-test-*'
  'meteobridge-analysis/rainfall-2026-deploy-test-*'
  'meteobridge-analysis/rainfall-2026-rehearsal-*'
  'meteobridge-analysis/rainfall-preproduction-*'
  'meteobridge-analysis/rainfall-rollback-test-*'
  'meteobridge-analysis/rainfall-2026-production/rainfall-preproduction-*'
  'meteobridge-analysis/recovery-production-rehearsal-*'
  'meteobridge-analysis/test-*.sql'
  'meteobridge-analysis/salvage-*.sql'
  # Migration-era milestone snapshots, superseded by the verified daily backups
  # (harpenden-weather-v3-historical-complete-* is kept as the baseline)
  'backups/harpenden-pre-*.db'
  'backups/harpenden_weather-pre-*.db'
  'backups/harpenden_weather-post-schema-*.db'
  'data/harpenden_weather-pre-rain-backfill-*.db'
  # Intraday and test copies in the local backup folder (daily 03:00 ones stay)
  'backups/sqlite/harpenden_weather-20261205T14*'
  'backups/sqlite/harpenden_weather-20261205T15*'
  'backups/sqlite/harpenden_weather-20261208T093730Z*'
  'backups/sqlite/harpenden_weather-test.db.gz'
  # Old hand-made copies and stray scripts
  'weather.bak-*'
  'webcam_health_v1.py'
  'webcam_health_v2.py'
  'untitled'
  'WDRepository'
  '.Trash-1000'
)

cd "$ROOT"
shopt -s nullglob dotglob
total=0
found=()
for p in "${patterns[@]}"; do
  for f in $p; do
    [[ -e $f ]] || continue
    # Skip anything a process currently has open.
    if sudo lsof -- "$f" >/dev/null 2>&1 || { [[ -d $f ]] && sudo lsof +D "$f" >/dev/null 2>&1; }; then
      echo "skip $f (in use)"; continue
    fi
    found+=("$f")
  done
done

((${#found[@]})) || { echo "Nothing to retire."; exit 0; }
du -sh -- "${found[@]}" | sort -h
echo "Total: $(du -shc -- "${found[@]}" | tail -1 | cut -f1)"

if ((APPLY)); then
  mkdir -p "$HOLD"
  for f in "${found[@]}"; do
    dest=$HOLD/$(dirname "$f")
    mkdir -p "$dest"
    mv -- "$f" "$dest/"
  done
  echo "Moved to $HOLD. Purge later with: $0 --purge"
else
  echo
  echo "Dry run only. Re-run with --apply to move these into $HOLD."
fi
