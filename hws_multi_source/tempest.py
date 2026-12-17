"""Receive WeatherFlow Tempest UDP datagrams without promoting them to v3."""

import argparse
import hashlib
import ipaddress
import json
import logging
import math
import re
import signal
import socket
import sqlite3
import time
from pathlib import Path
from threading import Event

from .staging import Measurement, Reception, Staging, StagingError

LOG = logging.getLogger(__name__)
MAX_DATAGRAM = 8192
SERIAL = r'[A-Z0-9]{2}-[0-9]+'
OBS_FIELDS = {
    1: ('wind_lull', 'm/s', 0, 112),
    2: ('wind_mean', 'm/s', 0, 112),
    3: ('wind_gust', 'm/s', 0, 112),
    4: ('wind_direction', 'degree', 0, 360),
    5: ('wind_sample_interval', 's', 1, 3600),
    6: ('station_pressure', 'mbar', 300, 1200),
    7: ('air_temperature', 'degC', -65, 65),
    8: ('relative_humidity', '%', 0, 100),
    9: ('illuminance', 'lux', 0, 200000),
    10: ('uv_index', 'index', 0, 25),
    11: ('solar_radiation', 'W/m2', 0, 1800),
    12: ('rain_previous_minute', 'mm', 0, 100),
    13: ('precipitation_type', 'code', 0, 3),
    14: ('lightning_average_distance', 'km', 0, 100),
    15: ('lightning_interval_count', 'count', 0, 100000),
    16: ('battery_voltage', 'V', 0, 10),
}


def _integer(value, low=0, high=2**63 - 1):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Tempest integer field out of bounds')
    return value


def _array(value, size):
    if not isinstance(value, list) or len(value) != size:
        raise ValueError(f'Expected a Tempest array of length {size}')
    return value


def _measurement(sensor, spec, value, timestamp, interval=None, *, integer=False):
    metric, unit, low, high = spec
    valid_number = type(value) in (int, float) and low <= value <= high
    if not valid_number or (integer and type(value) is not int):
        finite = (type(value) is float and math.isfinite(value)
                  or type(value) is int and -(2**63) <= value < 2**63)
        return Measurement(sensor, metric, unit, value if finite else None, timestamp,
                           interval_seconds=interval, status='invalid',
                           reason='missing or invalid Tempest field')
    return Measurement(sensor, metric, unit, value, timestamp, interval_seconds=interval)


def parse_datagram(payload: bytes, received_utc: int,
                   hub: str, device: str) -> Reception | None:
    if not payload or len(payload) > MAX_DATAGRAM:
        raise ValueError('Invalid Tempest datagram size')
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError('Tempest datagram is not an object')
    kind, serial = data.get('type'), data.get('serial_number')
    if not isinstance(kind, str) or not isinstance(serial, str) or not re.fullmatch(SERIAL, serial):
        raise ValueError('Missing Tempest message type or malformed serial')
    if kind == 'hub_status':
        if serial != hub:
            return None
    elif serial != device or data.get('hub_sn') != hub:
        return None
    rows = []
    if kind == 'obs_st':
        observations = data.get('obs')
        if not isinstance(observations, list) or not observations:
            raise ValueError('Missing Tempest observations')
        for obs in observations:
            row = _array(obs, 18)
            timestamp = _integer(row[0], low=1)
            interval = _integer(row[17], low=1, high=1440) * 60
            for index, spec in OBS_FIELDS.items():
                if index == 14 and row[15] == 0:
                    continue
                window = 60 if index == 12 else interval if index in (1, 2, 3, 4, 14, 15) else None
                rows.append(_measurement(
                    serial, spec, row[index], timestamp, window, integer=index in (5, 13, 15),
                ))
    elif kind == 'rapid_wind':
        ts, speed, direction = _array(data.get('ob'), 3)
        timestamp = _integer(ts, low=1)
        rows.extend((
            _measurement(serial, ('rapid_wind_speed', 'm/s', 0, 112), speed, timestamp),
            _measurement(serial, ('rapid_wind_direction', 'degree', 0, 360), direction, timestamp),
        ))
    elif kind == 'evt_precip':
        timestamp, = _array(data.get('evt'), 1)
        rows.append(Measurement(serial, 'rain_start_event', 'count', 1, _integer(timestamp, low=1)))
    elif kind == 'evt_strike':
        ts, distance, energy = _array(data.get('evt'), 3)
        timestamp = _integer(ts, low=1)
        rows.extend((
            _measurement(serial, ('lightning_event_distance', 'km', 0, 100), distance, timestamp),
            _measurement(serial, ('lightning_event_energy', 'device_raw', 0, 1e15), energy, timestamp),
        ))
    elif kind in ('device_status', 'hub_status'):
        timestamp = _integer(data.get('timestamp'), low=1)
        rows.append(_measurement(serial, ('radio_signal_strength', 'dBm', -150, 0),
                                 data.get('rssi'), timestamp))
        if kind == 'device_status':
            rows.extend((
                _measurement(serial, ('sensor_status', 'bitmask', 0, 2**32-1),
                             data.get('sensor_status'), timestamp, integer=True),
                _measurement(serial, ('battery_voltage', 'V', 0, 10),
                             data.get('voltage'), timestamp),
            ))
    else:
        return None
    # UDP has no universally unique sequence number. Suppress exact datagram replays.
    return Reception(2, hub, received_utc, kind, payload, tuple(rows),
                     hashlib.sha256(payload).hexdigest())


def listen(sock: socket.socket, store: Staging, stop: Event, hub: str,
           device: str, sender: str | None = None) -> None:
    last_observation = time.monotonic()
    last_warning = last_observation
    last_packet_warning = float('-inf')
    suppressed = 0
    while not stop.is_set():
        try:
            payload, peer = sock.recvfrom(MAX_DATAGRAM + 1)
        except socket.timeout:
            payload, peer = None, None
        if payload is not None and (sender is None or peer[0] == sender):
            try:
                packet = parse_datagram(payload, int(time.time()), hub, device)
                if packet is not None:
                    _, new = store.record(packet)
                    if new and packet.message_type == 'obs_st' and any(
                        m.status == 'valid' for m in packet.measurements
                    ):
                        last_observation = time.monotonic()
                        LOG.info('Tempest %s stored regular observation', device)
            except (ValueError, RecursionError, sqlite3.Error) as exc:
                now = time.monotonic()
                if now - last_packet_warning >= 30:
                    LOG.warning('Tempest packet rejected: %s (%d messages suppressed)', exc, suppressed)
                    last_packet_warning, suppressed = now, 0
                else:
                    suppressed += 1
        now = time.monotonic()
        if now - max(last_observation, last_warning) >= 180:
            LOG.warning('No new regular Tempest observation for %ds', int(now - last_observation))
            last_warning = now


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--hub', required=True)
    parser.add_argument('--device', required=True)
    parser.add_argument('--sender', type=ipaddress.IPv4Address)
    parser.add_argument('--bind', type=ipaddress.IPv4Address, default='0.0.0.0')
    parser.add_argument('--port', type=int, default=50222)
    args = parser.parse_args(argv)
    if not re.fullmatch(r'HB-[0-9]+', args.hub) or not re.fullmatch(r'ST-[0-9]+', args.device):
        parser.error('a WeatherFlow HB hub serial and ST device serial are required')
    if not 1 <= args.port <= 65535:
        parser.error('port must be 1-65535')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    store = Staging(args.db)
    try:
        store.initialise()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((str(args.bind), args.port))
            sock.settimeout(1)
            LOG.info('Listening for Tempest UDP on %s:%d', args.bind, args.port)
            listen(sock, store, stop, args.hub, args.device, str(args.sender) if args.sender else None)
    except (OSError, sqlite3.Error, StagingError) as exc:
        LOG.error('Tempest listener failed: %s', exc)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
