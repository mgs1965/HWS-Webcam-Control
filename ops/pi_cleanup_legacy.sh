#!/usr/bin/env bash
# One-off Pi tidy-up after the retirement of the SQLite v3 recovery framework.
# Dry run by default; pass --apply to make changes. Nothing is ever deleted:
# stale files are moved to a dated holding folder and timers are only disabled.
#
# Never touched: the weather database, backups, the main 03:00 backup timer,
# and /mnt/weathercam/HWS-Webcam-Control (the main backup script runs from it).
#
#   --include-checkpoint-backup  also disable the 03:20 backup of the retired
#                                recovery-checkpoints database
set -Eeuo pipefail

APPLY=0
CHECKPOINT=0
for arg in "$@"; do
  case $arg in
    --apply) APPLY=1 ;;
    --include-checkpoint-backup) CHECKPOINT=1 ;;
    *) echo "Usage: $0 [--apply] [--include-checkpoint-backup]" >&2; exit 2 ;;
  esac
done

WEATHER=/mnt/weathercam/weather
SYSTEMD=/etc/systemd/system
HOLD=$WEATHER/_old-$(date -u +%Y%m%d)

run() {
  if ((APPLY)); then echo "+ $*"; "$@"; else echo "[dry-run] $*"; fi
}

timers=(hws-sqlite-v3-recovery-preview.timer)
((CHECKPOINT)) && timers+=(hws-recovery-checkpoint-backup.timer)

echo "== Timers to disable"
for t in "${timers[@]}"; do
  if systemctl cat "$t" >/dev/null 2>&1; then
    run sudo systemctl disable --now "$t"
  else
    echo "skip $t (not installed)"
  fi
done

echo "== Stale backup copies to move to $HOLD"
mapfile -t stale < <(
  find "$WEATHER" -maxdepth 1 -type f \( -name '*.pre-*' -o -name '*.bak*' \) | sort
  find "$SYSTEMD" -maxdepth 1 -type f -name '*.pre-*' | sort
)
if ((${#stale[@]} == 0)); then
  echo "none found"
else
  run sudo mkdir -p "$HOLD"
  for f in "${stale[@]}"; do
    run sudo mv -- "$f" "$HOLD/"
  done
fi

echo "== Unused scripts in $WEATHER to move to $HOLD"
# Live files (weather_collector.py, dashboard.py, finaliser, QC, back-fill) are NOT listed.
unused=(collector.py summaries.py dashboard.baseline.py
        weather_collector.v3.3-baseline.py weather_collector_v3_3_base.py)
moved=0
for name in "${unused[@]}"; do
  f=$WEATHER/$name
  [[ -f $f ]] || continue
  if grep -rqF -- "$name" "$SYSTEMD" --include='*.service' --include='*.timer' 2>/dev/null &&
     grep -rEq -- "(^|[^_a-z])${name//./\\.}" "$SYSTEMD" --include='*.service' --include='*.timer' 2>/dev/null; then
    echo "skip $name (referenced by a systemd unit)"
    continue
  fi
  ((moved)) || run sudo mkdir -p "$HOLD"
  moved=1
  run sudo mv -- "$f" "$HOLD/"
done
((moved)) || echo "none found"

if ((APPLY)); then
  run sudo systemctl daemon-reload
  echo "== Remaining hws/weathercam timers"
  systemctl list-timers --all --no-pager | grep -iE 'weathercam|hws' || true
else
  echo
  echo "Dry run only. Re-run with --apply to make these changes."
fi
