#!/usr/bin/env python3
"""Send a notification when the camera, weather feed, disk or services go wrong, and when they recover.

Run every few minutes from weathercam-alerts.timer. Configure in /etc/weathercam/dashboard.env:
  HWS_ALERT_NTFY_URL   e.g. https://ntfy.sh/my-secret-topic   (push notification)
  HWS_ALERT_WEBHOOK_URL  any URL that accepts a JSON POST {"text": ...}
  HWS_ALERT_SMTP_HOST / _PORT / _USER / _PASSWORD / HWS_ALERT_EMAIL_FROM / HWS_ALERT_EMAIL_TO  (email)
Thresholds: HWS_ALERT_CAPTURE_MINUTES (10), HWS_ALERT_WEATHER_MINUTES (30), HWS_ALERT_DISK_PERCENT (90),
HWS_ALERT_REPEAT_HOURS (6), HWS_ALERT_INODE_PERCENT (90), HWS_ALERT_TEMP_C (80).
Weather data quality: each active minute sensor is scored over the last 24 hours; below HWS_ALERT_QUALITY_WARN_PERCENT (80) it
is reported per station, below HWS_ALERT_QUALITY_CRITICAL_PERCENT (50) as critical. HWS_ALERT_QUALITY_IGNORE is a comma list of
sensor codes to skip (default rain1!0rate, a retired channel). Sensors with no rows in 30 days are treated as retired.
Collector watchdog: a station with no new database row for HWS_ALERT_COLLECTOR_MINUTES (15) is reported.
Config-change watchdog: an active channel silent for HWS_ALERT_CHANNEL_MINUTES (20) while its station still reports is flagged
(a restored Meteobridge config that lost mappings). Wind reading exactly 0 for HWS_ALERT_WIND_STUCK_HOURS (3) while another station
averages HWS_ALERT_WIND_ACTIVE_MPH (0.5) or more is flagged. Cross-station checks cover temperature, humidity and sea-level pressure.
Storage and board health: read-only filesystem, inode exhaustion, SD-card/kernel I/O errors, Pi under-voltage
or throttling and CPU temperature. update.sh, backup.sh and hws-sqlite-backup.sh leave logs/update_failed, logs/backup_failed and logs/sqlite_backup_failed
markers that are reported here until the next success. State is kept in HWS_ALERT_STATE so each problem is reported once, repeated
after the repeat interval, and followed by a recovery message. Use --test to send a test message.
"""
import json
import os
import shutil
import smtplib
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(os.getenv('WEATHERCAM_ROOT', '/mnt/weathercam'))
IMAGE = Path(os.getenv('WEATHERCAM_LATEST_IMAGE', str(ROOT / 'frames/latest.jpg')))
WEATHER = Path(os.getenv('HWS_WEATHER_DATA_PATH', str(ROOT / 'logs/weather_station.json')))
STATE = Path(os.getenv('HWS_ALERT_STATE', str(ROOT / 'logs/alerts_state.json')))
LOGS = Path(os.getenv('HWS_LOG_DIR', str(ROOT / 'logs')))
DB = Path(os.getenv('HWS_WEATHER_DB', str(ROOT / 'data/harpenden_weather.db')))
STATIONS = {0: 'Davis VP2 Plus', 1: 'Ecowitt', 2: 'Tempest'}
SERVICES = [s for s in os.getenv('HWS_ALERT_SERVICES', 'weathercam.service').split(',') if s]


def env_number(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def file_age_minutes(path, now):
    try:
        return (now - path.stat().st_mtime) / 60
    except OSError:
        return None


def weather_age_minutes(now):
    try:
        stamp = datetime.fromisoformat(json.loads(WEATHER.read_text(encoding='utf-8'))['updated'])
        if stamp.tzinfo is None:
            stamp = stamp.astimezone()
        return (now - stamp.timestamp()) / 60
    except (OSError, ValueError, KeyError, TypeError):
        return None


def service_active(name):
    try:
        return subprocess.run(['systemctl', 'is-active', '--quiet', name], timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell (not systemd): do not raise a false alarm


def read_only_mount(path, mounts='/proc/mounts'):
    """True when the filesystem holding path is mounted read-only (typical after SD-card errors)."""
    try:
        best = ''
        flags = ''
        target = os.path.realpath(path)
        for line in Path(mounts).read_text(encoding='utf-8').splitlines():
            parts = line.split()
            if len(parts) >= 4 and (target == parts[1] or target.startswith(parts[1].rstrip('/') + '/')) and len(parts[1]) >= len(best):
                best, flags = parts[1], parts[3]
        return 'ro' in flags.split(',') if best else None
    except OSError:
        return None


def inode_percent(path):
    try:
        st = os.statvfs(path)
        return (st.f_files - st.f_ffree) * 100 / st.f_files if st.f_files else None
    except OSError:
        return None


def storage_errors(text):
    """Lines from the kernel log that point at a failing SD card or filesystem."""
    keys = ('mmc', 'i/o error', 'ext4-fs error', 'buffer i/o', 'blk_update_request')
    return [l for l in text.splitlines() if any(k in l.lower() for k in keys) and any(w in l.lower() for w in ('error', 'fail', 'timeout', 'crc'))]


def kernel_log():
    try:
        out = subprocess.run(['journalctl', '-k', '-p', 'err', '--since', '1 hour ago', '--no-pager', '-q'],
                             capture_output=True, text=True, timeout=20)
        return out.stdout if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def throttled_flags(raw):
    """Decode `vcgencmd get_throttled` output; returns (under_voltage_now, throttled_now)."""
    try:
        value = int(raw.strip().split('=')[-1], 16)
    except (AttributeError, ValueError):
        return None, None
    return bool(value & 0x1), bool(value & 0x4)


def board_health():
    try:
        result = subprocess.run(['vcgencmd', 'get_throttled'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None, None
    return throttled_flags(result.stdout) if result.returncode == 0 else (None, None)


def cpu_temp_c(path='/sys/class/thermal/thermal_zone0/temp'):
    try:
        return int(Path(path).read_text().strip()) / 1000
    except (OSError, ValueError):
        return None


def system_status():
    """Storage and power facts for the Pi health page. None means 'could not tell'."""
    log = kernel_log()
    under, throttled = board_health()
    inodes = inode_percent(ROOT)
    return {
        'read_only': read_only_mount(ROOT),
        'inode_percent': round(inodes, 1) if inodes is not None else None,
        'under_voltage': under,
        'throttled': throttled,
        'sd_errors_1h': None if log is None else len(storage_errors(log)),
        'cpu_temp_c': cpu_temp_c(),
    }


def marker_problem(path, label):
    try:
        text = path.read_text(encoding='utf-8').strip()
    except OSError:
        return None
    return '%s failed: %s' % (label, text or 'see the log')


def operation_problems():
    markers = (
        ('update', LOGS / 'update_failed', 'Automatic update'),
        ('backup', LOGS / 'backup_failed', 'Backup'),
        ('sqlite_backup', LOGS / 'sqlite_backup_failed', 'Database backup to the NAS'),
        ('staging_backup', ROOT / 'backups/sqlite/staging/sqlite_backup_failed', 'Staging database backup to the NAS'),
    )
    return {key: problem for key, path, label in markers if (problem := marker_problem(path, label))}


def quality_problems(now, db=None):
    """Group sensors scoring below the warning level in the last 24 hours into one problem per station."""
    warn = env_number('HWS_ALERT_QUALITY_WARN_PERCENT', 80)
    critical = env_number('HWS_ALERT_QUALITY_CRITICAL_PERCENT', 50)
    ignore = {c.strip() for c in os.getenv('HWS_ALERT_QUALITY_IGNORE', 'rain1!0rate').split(',') if c.strip()}
    path = db or DB
    if not Path(path).exists():
        return {}
    now = int(now)
    found = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            sensors = con.execute('SELECT id, station_id, code FROM sensor WHERE is_active=1 ORDER BY station_id, id').fetchall()
            counts = dict(con.execute('SELECT sensor_id, COUNT(*) FROM sensor_observation WHERE timestamp_utc>=? AND timestamp_utc<? GROUP BY sensor_id', (now - 86400, now)).fetchall())
            for sid, station, code in sensors:
                if code in ignore or code.startswith('lgt') or (code.startswith('rain') and code.endswith('total')):
                    continue
                last, first = con.execute('SELECT MAX(timestamp_utc), MIN(timestamp_utc) FROM sensor_observation WHERE sensor_id=?', (sid,)).fetchone()
                if last is None or now - last > 30 * 86400:
                    continue
                start = max(now - 86400, first)
                minutes = (now - start) // 60
                if minutes < 360:
                    continue
                if code.startswith('thb') and code.endswith('press'):
                    minutes = minutes * 6 // 7
                count = counts.get(sid, 0)
                pct = min(100.0, 100.0 * count / max(1, minutes))
                if pct < warn:
                    found.setdefault(station, []).append((pct, code))
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    problems = {}
    for station, items in found.items():
        items.sort()
        level = 'CRITICAL' if items[0][0] < critical else 'warning'
        shown = ', '.join('%s %.0f%%' % (c, p) for p, c in items[:8]) + (' and %d more' % (len(items) - 8) if len(items) > 8 else '')
        problems['quality:%s' % station] = 'Data quality %s, %s: %d sensor%s below %.0f%% over 24 h (%s)' % (
            level, STATIONS.get(station, 'station %s' % station), len(items), '' if len(items) == 1 else 's', warn, shown)
    return problems


def collector_problems(now, db=None):
    """Report a station whose newest minute row is older than HWS_ALERT_COLLECTOR_MINUTES (15).

    Stations with no rows in the last 30 days are retired and ignored.
    """
    limit = env_number('HWS_ALERT_COLLECTOR_MINUTES', 15)
    path = db or DB
    if not Path(path).exists():
        return {}
    problems = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            for station, name in STATIONS.items():
                row = con.execute(
                    'SELECT o.timestamp_utc FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
                    'WHERE s.station_id=? AND s.is_active=1 ORDER BY o.timestamp_utc DESC LIMIT 1', (station,)).fetchone()
                if row is None or now - row[0] > 30 * 86400:
                    continue
                age = (now - row[0]) / 60
                if age > limit:
                    problems['collector:%s' % station] = 'Weather collector: no new %s data for %.0f minutes (limit %.0f)' % (
                        name, age, limit)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return problems


CROSS_CHECKS = (('temperature', ('th0temp', 'th1!0temp', 'th2!0temp'), 'HWS_ALERT_CROSS_TEMP_C', 3.0, 'C'),
                ('humidity', ('th0hum', 'th1!0hum', 'th2!0hum'), 'HWS_ALERT_CROSS_HUMIDITY', 15.0, '%'),
                ('sea-level pressure', ('thb0seapress', 'thb1!0seapress', 'thb2!0seapress'), 'HWS_ALERT_CROSS_PRESSURE_HPA', 3.0, 'hPa'))


def cross_station_problems(now, db=None):
    """Flag a station whose 24 h mean temperature or pressure sits far from the other stations.

    The three stations are a few metres apart, so a large offset from the median points at a failing
    sensor or a bad calibration. Wind and rain are not compared: siting and exposure make them differ.
    """
    path = db or DB
    if not Path(path).exists():
        return {}
    problems = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            for label, codes, env, default, unit in CROSS_CHECKS:
                limit = env_number(env, default)
                means = {}
                for row in con.execute(
                        'SELECT s.station_id, s.code, AVG(o.value), COUNT(*) FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
                        'WHERE s.code IN (%s) AND o.timestamp_utc>=? AND o.timestamp_utc<? GROUP BY s.id' % ','.join('?' * len(codes)),
                        codes + (now - 86400, now)):
                    if row[3] >= 720:
                        means[row[0]] = row[2]
                if len(means) < 3:
                    continue
                median = sorted(means.values())[1]
                for station, mean in means.items():
                    if abs(mean - median) > limit:
                        problems['cross:%s:%s' % (label, station)] = '%s: %s 24 h %s %.1f %s differs from the other stations (median %.1f, limit %.1f)' % (
                            'Cross-station check', STATIONS.get(station, station), label, mean, unit, median, limit)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return problems


def channel_problems(now, db=None):
    """Report active channels that stopped while their station is still reporting.

    This is the signature of a Meteobridge config change (a restored or edited config that dropped or renamed a
    mapping): the station keeps sending other channels, one family goes quiet. A whole-station stall is left to
    collector_problems. Channels silent for more than 14 days are treated as retired.
    """
    limit = env_number('HWS_ALERT_CHANNEL_MINUTES', 20)
    ignore = {c.strip() for c in os.getenv('HWS_ALERT_QUALITY_IGNORE', 'rain1!0rate').split(',') if c.strip()}
    path = db or DB
    if not Path(path).exists():
        return {}
    problems = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            lasts = {}
            for sid, station, code in con.execute('SELECT id, station_id, code FROM sensor WHERE is_active=1').fetchall():
                if code in ignore or code.startswith('lgt') or (code.startswith('rain') and code.endswith('total')):
                    continue
                last = con.execute('SELECT MAX(timestamp_utc) FROM sensor_observation WHERE sensor_id=?', (sid,)).fetchone()[0]
                if last is not None and now - last <= 14 * 86400:
                    lasts.setdefault(station, []).append((code, last))
            for station, items in lasts.items():
                newest = max(last for _, last in items)
                if now - newest > env_number('HWS_ALERT_COLLECTOR_MINUTES', 15) * 60:
                    continue
                quiet = sorted((last, code) for code, last in items if now - last > limit * 60)
                if quiet:
                    shown = ', '.join('%s (%.0f min)' % (c, (now - t) / 60) for t, c in quiet[:8]) + (' and %d more' % (len(quiet) - 8) if len(quiet) > 8 else '')
                    problems['channels:%s' % station] = 'Channels stopped on %s while the station is still reporting (check the Meteobridge config): %s' % (
                        STATIONS.get(station, station), shown)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return problems


def station_summary(now=None, db=None):
    """Per-station channel health for the health page: how many active channels, how many are current."""
    now = now if now is not None else time.time()
    limit = env_number('HWS_ALERT_CHANNEL_MINUTES', 20)
    path = db or DB
    if not Path(path).exists():
        return []
    out = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            for sid, station, code in con.execute('SELECT id, station_id, code FROM sensor WHERE is_active=1').fetchall():
                if code.startswith('lgt') or (code.startswith('rain') and code.endswith('total')):
                    continue
                last = con.execute('SELECT MAX(timestamp_utc) FROM sensor_observation WHERE sensor_id=?', (sid,)).fetchone()[0]
                if last is None or now - last > 14 * 86400:
                    continue
                rec = out.setdefault(station, {'station': STATIONS.get(station, str(station)), 'channels': 0, 'reporting': 0, 'quiet': [], 'last_age_seconds': None})
                rec['channels'] += 1
                age = int(now - last)
                if age <= limit * 60:
                    rec['reporting'] += 1
                else:
                    rec['quiet'].append(code)
                if rec['last_age_seconds'] is None or age < rec['last_age_seconds']:
                    rec['last_age_seconds'] = age
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [out[k] for k in sorted(out)]


SUSPECT_FLAG = 16777216


PROBLEMS_FILE = LOGS / 'open_problems.json'


def cached_problems(max_age=900, now=None):
    """Open problems as last found by the alerts job, or None when that is missing or stale."""
    now = now if now is not None else time.time()
    try:
        stored = json.loads(PROBLEMS_FILE.read_text(encoding='utf-8'))
        if 0 <= now - stored['built'] < max_age:
            return stored['problems']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def rolling_quality(now=None, db=None, days=30, cache=None, max_age=1800):
    """Per-station daily data completeness for the last `days` UTC days plus the `days` before, so trends are visible.

    A day's score is the share of expected minutes (active minute channels x minutes elapsed since each channel's first row
    in the window) that hold a row not flagged suspect. The result is cached because the scan takes a few seconds.
    """
    now = now if now is not None else time.time()
    path = db or DB
    cache = Path(cache) if cache else LOGS / 'station_rolling.json'
    try:
        stored = json.loads(cache.read_text(encoding='utf-8'))
        if now - stored['built'] < max_age and stored.get('days') == days:
            return stored['stations']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not Path(path).exists():
        return []
    today = int(now // 86400)
    first_day = today - 2 * days + 1
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            sensors = {}
            for sid, station, code in con.execute('SELECT id, station_id, code FROM sensor WHERE is_active=1').fetchall():
                if code.startswith('lgt') or (code.startswith('rain') and code.endswith('total')):
                    continue
                sensors[sid] = (station, code)
            counts = {}
            for sid, day, good in con.execute(
                    'SELECT sensor_id, timestamp_utc/86400, SUM(CASE WHEN quality_flags&%d=0 THEN 1 ELSE 0 END) '
                    'FROM sensor_observation WHERE timestamp_utc>=? GROUP BY 1, 2' % SUSPECT_FLAG, (first_day * 86400,)):
                if sid in sensors:
                    counts.setdefault(sid, {})[day] = good or 0
        finally:
            con.close()
    except sqlite3.Error:
        return []
    elapsed_today = max(1, min(1440, int(now - today * 86400) // 60))
    stations = {}
    for sid, by_day in counts.items():
        if max(by_day) < today - 14:
            continue
        station, code = sensors[sid]
        rec = stations.setdefault(station, {'good': {}, 'want': {}, 'sensor': {}})
        start = min(by_day)
        for day in range(max(start, first_day), today + 1):
            want = elapsed_today if day == today else 1440
            if day == start:
                want = min(want, 1440)
            rec['good'][day] = rec['good'].get(day, 0) + min(by_day.get(day, 0), want)
            rec['want'][day] = rec['want'].get(day, 0) + want
            if day > today - days:
                acc = rec['sensor'].setdefault(code, [0, 0])
                acc[0] += min(by_day.get(day, 0), want)
                acc[1] += want
    out = []
    for station in sorted(stations):
        rec = stations[station]
        pct = lambda d: round(100.0 * rec['good'].get(d, 0) / rec['want'][d], 1) if rec['want'].get(d) else None
        recent = [(datetime.fromtimestamp(d * 86400, timezone.utc).strftime('%Y-%m-%d'), pct(d)) for d in range(today - days + 1, today + 1)]

        def avg(lo, hi):
            good = sum(rec['good'].get(d, 0) for d in range(lo, hi + 1))
            want = sum(rec['want'].get(d, 0) for d in range(lo, hi + 1))
            return round(100.0 * good / want, 1) if want else None
        worst = sorted(((round(100.0 * g / w, 1), c) for c, (g, w) in rec['sensor'].items() if w), key=lambda t: t[0])[:4]
        out.append({'station': STATIONS.get(station, str(station)), 'days': recent,
                    'avg': avg(today - days + 1, today), 'previous_avg': avg(today - 2 * days + 1, today - days),
                    'worst': [[c, v] for v, c in worst if v < 99.5]})
    try:
        tmp = cache.with_suffix('.tmp')
        tmp.write_text(json.dumps({'built': now, 'days': days, 'stations': out}), encoding='utf-8')
        os.replace(tmp, cache)
    except OSError:
        pass
    return out


WIND_CODES = {0: 'wind0avgwind', 1: 'wind1avgwind', 2: 'wind2!0avgwind'}


def wind_stuck_problems(now, db=None):
    """Flag a station whose wind has read exactly zero for hours while another station records wind."""
    hours = env_number('HWS_ALERT_WIND_STUCK_HOURS', 3)
    active_mph = env_number('HWS_ALERT_WIND_ACTIVE_MPH', 0.5)
    path = db or DB
    if not Path(path).exists():
        return {}
    stats = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            for station, code in WIND_CODES.items():
                row = con.execute(
                    'SELECT COUNT(*), MAX(o.value), AVG(o.value) FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id '
                    'WHERE s.code=? AND o.timestamp_utc>=? AND o.timestamp_utc<?', (code, now - hours * 3600, now)).fetchone()
                if row[0] >= hours * 40:
                    stats[station] = (row[1] or 0, row[2] or 0)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    problems = {}
    for station, (peak, _) in stats.items():
        others = [mean for other, (_, mean) in stats.items() if other != station]
        if peak == 0 and others and max(others) >= active_mph:
            problems['windstuck:%s' % station] = 'Wind sensor check: %s has read 0 mph for %.0f hours while other stations record wind (config or anemometer fault?)' % (
                STATIONS.get(station, station), hours)
    return problems


BATTERY_UNITS = {'iss': 'Davis main sensor', 'wind': 'Davis wind sensor', 'greenhouse': 'Davis greenhouse sensor',
                 'ground': 'Davis ground sensor'}


def battery_problems(now, db=None):
    """Flag a Davis transmitter that has reported a low battery for most of the last few hours."""
    hours = env_number('HWS_ALERT_BATTERY_HOURS', 6)
    share = env_number('HWS_ALERT_BATTERY_SHARE', 0.5)
    path = db or DB
    if not Path(path).exists():
        return {}
    problems = {}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
        try:
            for unit, label in BATTERY_UNITS.items():
                samples, low = con.execute(
                    'SELECT COUNT(low_battery), SUM(low_battery) FROM sensor_battery_health WHERE unit=? AND timestamp_utc>=?',
                    (unit, now - hours * 3600)).fetchone()
                if samples >= hours * 10 and (low or 0) >= share * samples:
                    problems['battery:' + unit] = '%s has reported a low battery for %.0f%% of the last %g hours: it may drop out ' \
                        'and leave gaps in the data' % (label, 100.0 * low / samples, hours)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return problems


def find_problems(now=None):
    """Return {key: message} for everything currently wrong."""
    now = now if now is not None else time.time()
    problems = {}
    limit = env_number('HWS_ALERT_CAPTURE_MINUTES', 10)
    age = file_age_minutes(IMAGE, now)
    if age is None:
        problems['capture'] = 'No camera image found at %s' % IMAGE
    elif age > limit:
        problems['capture'] = 'Camera image is %.0f minutes old (limit %.0f)' % (age, limit)
    summary = Path(os.getenv('DASHBOARD_OUT', str(ROOT / 'dashboard'))) / 'publish_summary.json'
    limit = env_number('HWS_ALERT_PUBLISH_MINUTES', 45)
    age = file_age_minutes(summary, now)
    if age is not None and age > limit:
        problems['publish'] = 'Website upload has not succeeded for %.0f minutes (limit %.0f)' % (age, limit)
    limit = env_number('HWS_ALERT_WEATHER_MINUTES', 30)
    if WEATHER.exists() or os.getenv('HWS_ALERT_REQUIRE_WEATHER') == '1':
        age = weather_age_minutes(now)
        if age is None or age > limit:
            problems['weather'] = 'Weather data is %s (limit %.0f minutes)' % ('missing' if age is None else '%.0f minutes old' % age, limit)
    try:
        usage = shutil.disk_usage(ROOT)
        used = usage.used * 100 / usage.total
        if used > env_number('HWS_ALERT_DISK_PERCENT', 90):
            problems['disk'] = 'Disk is %.0f%% full' % used
    except OSError:
        pass
    if read_only_mount(ROOT):
        problems['readonly'] = 'Storage is mounted read-only (SD card or filesystem errors)'
    inodes = inode_percent(ROOT)
    if inodes is not None and inodes > env_number('HWS_ALERT_INODE_PERCENT', 90):
        problems['inodes'] = 'Filesystem is %.0f%% out of inodes' % inodes
    errors = storage_errors(kernel_log() or '')
    if errors:
        problems['storage'] = 'Storage errors in the kernel log: ' + errors[-1][-160:]
    under, throttled = board_health()
    if under:
        problems['power'] = 'Pi reports under-voltage: check the power supply and cable'
    elif throttled:
        problems['throttled'] = 'Pi is throttling (too hot or low power)'
    temp = cpu_temp_c()
    if temp is not None and temp > env_number('HWS_ALERT_TEMP_C', 80):
        problems['temperature'] = 'CPU temperature is %.0f C' % temp
    problems.update(operation_problems())
    problems.update(quality_problems(now))
    problems.update(collector_problems(now))
    problems.update(cross_station_problems(now))
    problems.update(channel_problems(now))
    problems.update(wind_stuck_problems(now))
    problems.update(battery_problems(now))
    for name in SERVICES:
        if not service_active(name):
            problems['service:' + name] = 'Service %s is not running' % name
    return problems


def send(text):
    sent = False
    url = os.getenv('HWS_ALERT_NTFY_URL')
    if url:
        req = urllib.request.Request(url, data=text.encode('utf-8'), headers={'Title': 'Harpenden Weather Station'})
        urllib.request.urlopen(req, timeout=20).close()
        sent = True
    url = os.getenv('HWS_ALERT_WEBHOOK_URL')
    if url:
        req = urllib.request.Request(url, data=json.dumps({'text': text}).encode('utf-8'), headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=20).close()
        sent = True
    host, to = os.getenv('HWS_ALERT_SMTP_HOST'), os.getenv('HWS_ALERT_EMAIL_TO')
    if host and to:
        msg = EmailMessage()
        msg['Subject'] = 'Harpenden Weather Station alert'
        msg['From'] = os.getenv('HWS_ALERT_EMAIL_FROM') or os.getenv('HWS_ALERT_SMTP_USER') or to
        msg['To'] = to
        msg.set_content(text)
        with smtplib.SMTP(host, int(env_number('HWS_ALERT_SMTP_PORT', 587)), timeout=30) as smtp:
            smtp.starttls()
            if os.getenv('HWS_ALERT_SMTP_USER'):
                smtp.login(os.getenv('HWS_ALERT_SMTP_USER'), os.getenv('HWS_ALERT_SMTP_PASSWORD', ''))
            smtp.send_message(msg)
        sent = True
    if not sent:
        print(text)
    return sent


def decide(problems, state, now, repeat_seconds):
    """Return (messages, new_state). Alert on new problems, repeat after the interval, announce recoveries."""
    messages, new_state = [], {}
    for key, message in problems.items():
        first = state.get(key, {}).get('first', now)
        last = state.get(key, {}).get('last_sent')
        if last is None or now - last >= repeat_seconds:
            messages.append(('PROBLEM: ' if last is None else 'STILL: ') + message)
            last = now
        new_state[key] = {'first': first, 'last_sent': last, 'message': message}
    for key, old in state.items():
        if key not in problems:
            messages.append('RECOVERED: ' + old.get('message', key))
    return messages, new_state


def main(argv):
    if '--test' in argv:
        send('Test alert from the Harpenden Weather Station')
        return 0
    now = time.time()
    try:
        state = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = {}
    problems = find_problems(now)
    try:  # the dashboard build reads these instead of rescanning the database every minute
        PROBLEMS_FILE.write_text(json.dumps({'built': now, 'problems': list(problems.values())}), encoding='utf-8')
        rolling_quality(now, max_age=1700)
    except Exception as exc:
        print('cache refresh failed: %s' % exc, file=sys.stderr)
    messages, new_state = decide(problems, state, now, env_number('HWS_ALERT_REPEAT_HOURS', 6) * 3600)
    if messages:
        try:
            send('\n'.join(messages))
        except Exception as exc:  # keep the state unchanged so the alert is retried next run
            print('alert delivery failed: %s' % exc, file=sys.stderr)
            return 1
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new_state), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
