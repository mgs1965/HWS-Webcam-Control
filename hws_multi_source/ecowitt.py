"""Poll a GW3000 local HTTP endpoint into the independent staging database."""

import argparse
import http.client
import ipaddress
import json
import logging
import math
import re
import signal
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from threading import Event

from .staging import Measurement, Reception, Staging, StagingError

LOG = logging.getLogger(__name__)
MAX_BODY = 128 * 1024
NUMERIC = re.compile(r'\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))\s*(.*?)\s*')

# Receiver-local slots, not permanent transmitter identities or SQLite v3 codes.
COMMON = {
    '0x02': ('air_temperature', 'degC', -60, 65),
    '0x07': ('relative_humidity', '%', 0, 100),
    '0x0A': ('wind_direction', 'degree', 0, 360),
    '0x0B': ('wind_speed', 'm/s', 0, 112),
    '0x0C': ('wind_gust', 'm/s', 0, 112),
    '0x15': ('solar_radiation', 'W/m2', 0, 1800),
    '0x17': ('uv_index', 'index', 0, 25),
}
PIEZO = {
    '0x0E': ('rain_rate', 'mm/h', 0, 1000),
}
INDOOR = {
    'intemp': ('indoor_temperature', 'degC', -60, 65),
    'inhumi': ('indoor_humidity', '%', 0, 100),
    'abs': ('station_pressure', 'hPa', 300, 1200),
    'rel': ('sea_level_pressure', 'hPa', 800, 1150),
}
UNITLESS = {'wind_direction': 'degree', 'uv_index': 'index', 'lightning_count': 'count'}


def canonical_value(value: float, unit: str, target: str) -> float:
    unit = unit.casefold()
    if unit == target.casefold():
        return value
    if target == 'degC' and unit in ('c', '°c', 'f', '°f'):
        return (value - 32) * 5 / 9 if unit in ('f', '°f') else value
    if target == 'm/s' and unit in ('mph', 'km/h', 'kmh', 'kph', 'knots', 'kn'):
        return value * {
            'mph': 0.44704, 'km/h': 1 / 3.6, 'kmh': 1 / 3.6, 'kph': 1 / 3.6,
            'knots': 1852 / 3600, 'kn': 1852 / 3600,
        }[unit]
    if target == 'mm' and unit == 'in':
        return value * 25.4
    if target == 'mm/h' and unit in ('mm/hr', 'in/h', 'in/hr'):
        return value * (1 if unit == 'mm/hr' else 25.4)
    if target == 'hPa' and unit in ('inhg', 'mmhg'):
        return value * (33.8638866667 if unit == 'inhg' else 1.33322387415)
    if target == 'km' and unit in ('mi', 'mile', 'miles'):
        return value * 1.609344
    raise ValueError(f'Unsupported unit for {target}')


def _lightning_epoch(raw):
    if not isinstance(raw, str):
        return None
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    epoch = int(stamp.timestamp())
    return epoch if epoch > 0 else None


def _measurement(sensor, spec, raw, separate_unit=None, *, observed_utc=None):
    metric, target, low, high = spec
    match = NUMERIC.fullmatch(raw) if isinstance(raw, str) else None
    default_unit = UNITLESS.get(metric)
    if not match:
        return Measurement(sensor, metric, default_unit or 'unknown', None, observed_utc,
                           status='invalid', reason='missing or nonnumeric value')
    unit = match[2] or (separate_unit.strip() if isinstance(separate_unit, str) else '')
    unit = unit or default_unit or 'unknown'
    value = float(match[1])
    if not math.isfinite(value):
        return Measurement(sensor, metric, unit, None, observed_utc, status='invalid',
                           reason='nonfinite value')
    try:
        canonical = canonical_value(value, unit, target)
    except ValueError as exc:
        return Measurement(sensor, metric, unit, value, observed_utc,
                           status='invalid', reason=str(exc))
    if not low <= canonical <= high:
        return Measurement(sensor, metric, unit, value, observed_utc,
                           status='invalid', reason='outside plausible range')
    return Measurement(sensor, metric, unit, value, observed_utc)


def parse_poll(payload: bytes, receiver_id: str, received_utc: int) -> Reception:
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError('GW3000 live response is not an object')
    rows = []
    for group, sensor, specs in (
        ('common_list', 'gateway:outdoor-main', COMMON),
        ('piezoRain', 'gateway:piezo-rain', PIEZO),
        ('wh25', 'gateway:indoor-main', INDOOR),
        ('lightning', 'gateway:lightning', {
            'count': ('lightning_count', 'count', 0, 100000),
            'distance': ('lightning_last_distance', 'km', 0, 100),
        }),
    ):
        entries = data.get(group, [])
        if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
            raise ValueError(f'Malformed GW3000 group {group}')
        seen = set()
        for item in entries:
            if group in ('common_list', 'piezoRain'):
                field = item.get('id')
                if not isinstance(field, str) or field not in specs:
                    continue
                readings = [(field, item.get('val'), item.get('unit'))]
            else:
                readings = [
                    (field, item[field], item.get('unit') if field == 'intemp' else None)
                    for field in specs if field in item
                ]
            for field, raw, unit in readings:
                if field in seen:
                    raise ValueError(f'Ambiguous duplicate field in GW3000 group {group}')
                seen.add(field)
                measurement = _measurement(
                    sensor, specs[field], raw, unit,
                    observed_utc=_lightning_epoch(item.get('timestamp'))
                    if group == 'lightning' and field == 'distance' else None,
                )
                rows.append(measurement)
    if not rows:
        raise ValueError('GW3000 response contains no recognised measurements')
    return Reception(1, receiver_id, received_utc, 'get_livedata_info', payload, tuple(rows))


def fetch(host: str, timeout: float) -> bytes:
    connection = http.client.HTTPConnection(host, timeout=timeout)
    try:
        connection.request('GET', '/get_livedata_info', headers={'Accept': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f'GW3000 returned HTTP {response.status}')
        payload = response.read(MAX_BODY + 1)
        if len(payload) > MAX_BODY:
            raise ValueError('GW3000 live response exceeds the size limit')
        return payload
    finally:
        connection.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--host', type=ipaddress.IPv4Address, required=True)
    parser.add_argument('--receiver', required=True)
    parser.add_argument('--interval', type=float, default=10)
    parser.add_argument('--timeout', type=float, default=4)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args(argv)
    if not args.receiver.strip() or not 1 <= args.interval <= 3600 or not 0 < args.timeout <= 30:
        parser.error('receiver ID, interval (1-3600s) and timeout (>0 and <=30s) must be valid')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    store = Staging(args.db)
    try:
        store.initialise()
    except (OSError, sqlite3.Error, StagingError) as exc:
        LOG.error('Staging initialisation failed: %s', exc)
        return 1
    while not stop.is_set():
        started = time.monotonic()
        try:
            payload = fetch(str(args.host), args.timeout)
            reception = parse_poll(payload, args.receiver, int(time.time()))
            packet_id, _ = store.record(reception)
            invalid = sum(m.status != 'valid' for m in reception.measurements)
            LOG.log(logging.WARNING if invalid else logging.INFO,
                    'GW3000 %s stored reception %d: %d measurements, %d invalid',
                    args.receiver, packet_id, len(reception.measurements), invalid)
        except (OSError, http.client.HTTPException, sqlite3.Error, ValueError, RecursionError) as exc:
            LOG.warning('GW3000 %s poll failed: %s', args.receiver, exc)
            if args.once:
                return 1
        if args.once:
            return 0
        stop.wait(max(0, args.interval - (time.monotonic() - started)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
