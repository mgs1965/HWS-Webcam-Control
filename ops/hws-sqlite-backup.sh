#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
DB=${HWS_SQLITE_DB:-/mnt/weathercam/data/harpenden_weather.db}
PREFIX=${HWS_SQLITE_BACKUP_PREFIX:-harpenden_weather}
[[ $PREFIX =~ ^[a-zA-Z0-9_]+$ ]] || {
  echo 'Invalid backup prefix' >&2
  exit 2
}
OUT=${HWS_SQLITE_BACKUP_DIR:-/mnt/weathercam/backups/sqlite}
KEEP=${HWS_SQLITE_BACKUP_KEEP:-14}
LOCK=${HWS_SQLITE_BACKUP_LOCK:-/mnt/weathercam/backups/sqlite/.backup.lock}
REMOTE=${HWS_SQLITE_BACKUP_REMOTE:-}
[[ $KEEP =~ ^[0-9]+$ ]] && ((KEEP>=2 && KEEP<=365)) || { echo 'Invalid KEEP' >&2; exit 2; }
[[ -f $DB ]] || { echo 'Database missing' >&2; exit 2; }
mkdir -p "$OUT"
exec 9>"$LOCK"
flock -n 9 || { echo 'Backup already running' >&2; exit 1; }
stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="${PREFIX}-${stamp}.db.gz"
tmp=$(mktemp -d "$OUT/.backup-${stamp}.XXXXXXXX")
FAILED=${HWS_LOG_DIR:-/mnt/weathercam/logs}/sqlite_backup_failed
REASON=''
# A failure leaves logs/sqlite_backup_failed, which alerts.py reports; success clears it.
trap 'rc=$?; rm -rf -- "$tmp"; if ((rc)); then echo "SQLite backup FAILED rc=$rc" >&2; printf "%s (exit %s)\n" "${REASON:-see journalctl -u hws-sqlite-backup}" "$rc" > "$FAILED" 2>/dev/null || true; fi' EXIT
snapshot="$tmp/snapshot.db"
archive="$tmp/$base"
ionice -c2 -n7 nice -n 15 sqlite3 "$DB" ".timeout 60000" ".backup '$snapshot'"
[[ $(sqlite3 "$snapshot" 'PRAGMA quick_check;') == ok ]] || { echo 'Snapshot integrity failed' >&2; exit 1; }
ionice -c2 -n7 nice -n 15 gzip -1 -c "$snapshot" > "$archive"
gzip -t "$archive"
sha256sum "$archive" | awk -v name="$base" '{print $1"  "name}' > "$tmp/$base.sha256"
# Atomic publish within same filesystem. Sidecar checksum follows the archive.
mv -- "$archive" "$OUT/$base"
mv -- "$tmp/$base.sha256" "$OUT/$base.sha256"
# Optional remote copy: must be a mounted independent filesystem, not a directory on the source disk.
# Remote replication is required before this can be called off-device protected.
copy_to_nas() {
  [[ -d $REMOTE && -w $REMOTE ]] || { REASON='NAS share is not mounted or not writable'; return 1; }

  # Require the intended mounted NAS, not merely another filesystem.
  local mount_source mount_type
  mount_source=$(findmnt -rn -t cifs -o TARGET,SOURCE |
    awk -v target="$REMOTE" '$1 == target {print $2}')
  mount_type=$(findmnt -rn -t cifs -o TARGET,FSTYPE |
    awk -v target="$REMOTE" '$1 == target {print $2}')
  if [[ "$mount_source" != "//192.168.0.105/hwsbackup" || "$mount_type" != "cifs" ]]; then
    REASON="unexpected NAS mount: ${mount_source:-none} (${mount_type:-none})"
    return 1
  fi
  [[ $(stat -c %d "$REMOTE") != $(stat -c %d "$OUT") ]] || { REASON='NAS path is on the source filesystem'; return 1; }

  cp -- "$OUT/$base" "$REMOTE/.$base.part" || { REASON='copy to NAS failed'; return 1; }
  cp -- "$OUT/$base.sha256" "$REMOTE/.$base.sha256.part" || { REASON='copy to NAS failed'; return 1; }
  cmp -s "$OUT/$base" "$REMOTE/.$base.part" || { REASON='NAS copy does not match the backup'; return 1; }
  mv -- "$REMOTE/.$base.part" "$REMOTE/$base"
  mv -- "$REMOTE/.$base.sha256.part" "$REMOTE/$base.sha256"
  (cd "$REMOTE" && sha256sum -c "$base.sha256" >/dev/null) || { REASON='NAS checksum verification failed'; return 1; }
}

# The NAS can be asleep or busy at 03:00, so retry before giving up.
if [[ -n $REMOTE ]]; then
  attempts=${HWS_SQLITE_NAS_ATTEMPTS:-6}
  delay=${HWS_SQLITE_NAS_RETRY_SECONDS:-120}
  for ((try=1; try<=attempts; try++)); do
    copy_to_nas && break
    rm -f -- "$REMOTE/.$base.part" "$REMOTE/.$base.sha256.part" 2>/dev/null || true
    echo "NAS copy attempt $try/$attempts failed: $REASON" >&2
    ((try<attempts)) || { echo 'NAS copy failed after all attempts' >&2; exit 1; }
    sleep "$delay"
    ls "$REMOTE" >/dev/null 2>&1 || true
  done
fi
# NAS retention: keep the newest configured number of backups.
# Only run after successful remote checksum verification.
# Default is dry-run until explicitly enabled.
prune_remote() {
  local keep=${HWS_SQLITE_REMOTE_KEEP:-30}
  local apply=${HWS_SQLITE_REMOTE_PRUNE:-0}

  [[ "$keep" =~ ^[0-9]+$ ]] &&
    ((keep >= 2 && keep <= 365)) || {
      echo "Invalid NAS retention count" >&2
      return 1
    }

  [[ "$apply" == 0 || "$apply" == 1 ]] || {
    echo "Invalid NAS prune setting" >&2
    return 1
  }

  [[ -n "$REMOTE" ]] || return 0

  # Never prune unless the exact expected NAS is mounted.
  [[ "$(
    findmnt -rn -t cifs -o TARGET,SOURCE |
      awk -v target="$REMOTE" '$1 == target {print $2}'
  )" == "//192.168.0.105/hwsbackup" ]] || return 1

  [[ "$(
    findmnt -rn -t cifs -o TARGET,FSTYPE |
      awk -v target="$REMOTE" '$1 == target {print $2}'
  )" == "cifs" ]] || return 1

  local files=()
  local i name

  mapfile -t files < <(
    find "$REMOTE" -maxdepth 1 -type f       -name "${PREFIX}-*.db.gz"       -printf '%f\n' | sort -r
  )

  echo "NAS backups: ${#files[@]}"
  echo "NAS retention: $keep"

  for ((i=keep; i<${#files[@]}; i++)); do
    name=${files[i]}

    # Only manage archives using our timestamped naming convention.
    [[ "$name" =~ ^${PREFIX}-[0-9]{8}T[0-9]{6}Z\.db\.gz$ ]] ||
      continue

    if [[ "$apply" == 1 ]]; then
      rm -- "$REMOTE/$name"
      rm -f -- "$REMOTE/$name.sha256"
      echo "PRUNED: $name"
    else
      echo "DRY RUN: would remove $name"
    fi
  done
}

# Prune NAS archives after successful backup verification.
prune_remote

# Prune only after all required operations succeeded. Never delete test files or the newest backup.
mapfile -t files < <(find "$OUT" -maxdepth 1 -type f -name "${PREFIX}-*.db.gz" -printf '%f\n' | sort -r)
for ((i=KEEP;i<${#files[@]};i++)); do
  rm -f -- "$OUT/${files[i]}" "$OUT/${files[i]}.sha256"
done
# The pre-2023 archive never changes, so it is copied to the NAS once, not nightly.
backup_archive_once() {
  local src=${HWS_ARCHIVE_DB:-/mnt/weathercam/data/harpenden_weather_archive.db}
  [[ -f $src && -n $REMOTE && -d $REMOTE && -w $REMOTE ]] || return 0
  compgen -G "$REMOTE/${PREFIX}_archive-*.db.gz" >/dev/null && return 0
  local name="${PREFIX}_archive-${stamp}.db.gz"
  ionice -c2 -n7 nice -n 15 sqlite3 "$src" ".timeout 60000" ".backup '$tmp/archive.db'" || return 1
  [[ $(sqlite3 "$tmp/archive.db" 'PRAGMA quick_check;') == ok ]] || return 1
  ionice -c2 -n7 nice -n 15 gzip -1 -c "$tmp/archive.db" > "$tmp/$name" && gzip -t "$tmp/$name" || return 1
  (cd "$tmp" && sha256sum "$name" > "$name.sha256")
  cp -- "$tmp/$name" "$REMOTE/.$name.part" && mv -- "$REMOTE/.$name.part" "$REMOTE/$name" || return 1
  cp -- "$tmp/$name.sha256" "$REMOTE/$name.sha256"
  (cd "$REMOTE" && sha256sum -c "$name.sha256") || return 1
  echo "Archive DB copied once: $REMOTE/$name"
}
backup_archive_once || echo 'WARNING: archive DB backup failed; will retry tomorrow' >&2

rm -f -- "$FAILED"
printf 'PASS: %s verified, %s bytes, remote=%s\n' "$OUT/$base" "$(stat -c %s "$OUT/$base")" "${REMOTE:-NOT CONFIGURED}"
