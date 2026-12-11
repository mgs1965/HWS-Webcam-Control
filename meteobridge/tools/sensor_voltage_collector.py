#!/usr/bin/env python3
"""Record battery voltage for the Tempest and the Ecowitt WS90 into SQLite.

Meteobridge only exposes a low-battery flag for these units, so this reads the real values from the LAN:
  Tempest: the hub broadcasts a device_status packet every minute on UDP 50222 (voltage, rssi).
  Ecowitt: the GW3000A gateway local API /get_livedata_info and /get_sensors_info (WS90 voltage, supercap, rssi).
Run it from a timer; it makes one pass and exits.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

TEMPEST_PORT = 50222
SCHEMA = ('CREATE TABLE IF NOT EXISTS sensor_voltage_health(timestamp_utc INTEGER NOT NULL,unit TEXT NOT NULL,'
          'voltage_v REAL,aux_voltage_v REAL,rssi_dbm REAL,battery_level INTEGER,PRIMARY KEY(timestamp_utc,unit)) WITHOUT ROWID')


def number(value):
    try:
        out = float(str(value).strip().split()[0])
    except (ValueError, IndexError):
        return None
    return out if out == out else None


def tempest_status(listen_seconds):
    """Latest Tempest device_status packet heard within listen_seconds, or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(('', TEMPEST_PORT))
    except OSError:
        return None
    deadline = time.monotonic() + listen_seconds
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            sock.settimeout(left)
            try:
                data, _ = sock.recvfrom(4096)
                packet = json.loads(data.decode('utf-8', 'replace'))
            except (socket.timeout, ValueError):
                continue
            if isinstance(packet, dict) and packet.get('type') == 'device_status' and str(packet.get('serial_number', '')).startswith('ST-'):
                volt = number(packet.get('voltage'))
                if volt is not None:
                    return {'unit': 'tempest', 'voltage_v': volt, 'aux_voltage_v': None, 'rssi_dbm': number(packet.get('rssi')), 'battery_level': None}
    finally:
        sock.close()


def get_json(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read(262144).decode('utf-8', 'replace'))


def ecowitt_status(host):
    """WS90 outdoor array and WH57 lightning sensor from the gateway's local API."""
    out = []
    try:
        live = get_json(f'http://{host}/get_livedata_info')
        sensors = get_json(f'http://{host}/get_sensors_info?page=1')
    except (OSError, ValueError):
        return out
    ws90 = next((r for r in live.get('piezoRain', []) if isinstance(r, dict) and 'voltage' in r), None)
    info = next((s for s in sensors if isinstance(s, dict) and s.get('img') == 'wh90'), {}) if isinstance(sensors, list) else {}
    if ws90:
        out.append({'unit': 'ecowitt', 'voltage_v': number(ws90.get('voltage')), 'aux_voltage_v': number(ws90.get('ws90cap_volt')),
                    'rssi_dbm': number(info.get('rssi')), 'battery_level': int(number(ws90.get('battery'))) if number(ws90.get('battery')) is not None else None})
    lightning = next((r for r in live.get('lightning', []) if isinstance(r, dict) and 'battery' in r), None)
    linfo = next((s for s in sensors if isinstance(s, dict) and s.get('img') == 'wh57'), {}) if isinstance(sensors, list) else {}
    if lightning and number(lightning.get('battery')) is not None:
        out.append({'unit': 'ecowitt_lightning', 'voltage_v': None, 'aux_voltage_v': None,
                    'rssi_dbm': number(linfo.get('rssi')), 'battery_level': int(number(lightning.get('battery')))})
    return out


def write(db, rows, now):
    if not rows:
        return 0
    conn = sqlite3.connect(db, timeout=30)
    try:
        minute = int(now) // 60 * 60
        with conn:
            conn.execute(SCHEMA)
            conn.executemany('INSERT OR REPLACE INTO sensor_voltage_health VALUES(?,?,?,?,?,?)',
                             [(minute, r['unit'], r['voltage_v'], r['aux_voltage_v'], r['rssi_dbm'], r['battery_level']) for r in rows])
        return len(rows)
    finally:
        conn.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--ecowitt-host', default=os.environ.get('HWS_ECOWITT_GATEWAY', '192.168.0.21'))
    p.add_argument('--listen', type=int, default=80, help='seconds to wait for a Tempest status packet')
    a = p.parse_args(argv)
    rows = ecowitt_status(a.ecowitt_host)
    tempest = tempest_status(a.listen)
    if tempest:
        rows.append(tempest)
    count = write(a.db, rows, time.time())
    print(f'voltage rows written={count} units={[r["unit"] for r in rows]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
