"""Meteostick computed-mode collection, gated on field verification."""

import argparse
import logging
import math
import signal
import sqlite3
import time
from pathlib import Path
from threading import Event

from .staging import Measurement, Reception, Staging, StagingError

LOG = logging.getLogger(__name__)
MAX_LINE = 512
RF_FIELDS = {
    'W': (('wind_speed', 'm/s', 0, 112), ('wind_direction', 'degree', 0, 360)),
    'T': (('temperature', 'degC', -65, 65), ('relative_humidity', '%', 0, 100)),
    'R': (('rain_tip_counter', 'count', 0, 255),),
    'S': (('solar_radiation', 'W/m2', 0, 1800),),
    'U': (('uv_index', 'index', 0, 25),),
    'L': (('leaf_wetness', 'index', 0, 15),),
    'M': (('soil_moisture', 'cbar', 0, 200),),
    'O': (('soil_leaf_temperature', 'degC', -65, 65),),
    'P': (('solar_panel_power', '%', 0, 100),),
}
SIGNAL = ('radio_signal_strength', 'dBm', -150, 0)
BATTERY = ('low_battery', 'bit', 0, 1)


def _is_setup_echo(token: str) -> bool:
    if token in ('f1', 'o1', 'm1'):
        return True
    mask = token[1:]
    return (token.startswith('t') and 1 <= len(mask) <= 3
            and mask.isdecimal() and 1 <= int(mask) <= 255)


def _row(sensor, spec, text, *, rf=True):
    metric, unit, low, high = spec
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or not low <= value <= high:
        return Measurement(sensor, metric, unit, None, status='invalid',
                           reason='invalid Meteostick field')
    if rf:
        return Measurement(sensor, metric, unit, value, status='unverified',
                           reason='computed RF output pending firmware and field verification')
    return Measurement(sensor, metric, unit, value)


def parse_line(payload: bytes, receiver_id: str, received_utc: int,
               transmitters: frozenset[int]) -> Reception | None:
    if len(payload) > MAX_LINE or not payload.endswith(b'\n'):
        raise ValueError('Meteostick line must be complete and bounded')
    fields = payload.decode('ascii').split()
    if not fields or fields[0].startswith(('#', '?')):
        return None
    kind, *values = fields
    if not values and _is_setup_echo(kind):
        return None
    if kind == 'B':
        sensor = 'receiver:barometer'
        specs = [('receiver_temperature', 'degC', -60, 100), ('receiver_pressure', 'hPa', 300, 1200)]
        if len(values) == 4:
            specs += [('rf_packets_ok', 'count', 0, 2**64 - 1),
                      ('rf_packets_failed', 'count', 0, 2**64 - 1)]
        elif len(values) == 3 and values[2].endswith('%'):
            specs += [('rf_diagnostic_percentage', '%', 0, 100)]
            values[2] = values[2][:-1]
        elif len(values) != 2:
            raise ValueError('Invalid Meteostick barometer layout')
        rows = [_row(sensor, spec, value, rf=False) for spec, value in zip(specs, values)]
    elif kind in RF_FIELDS:
        has_channel = kind in ('L', 'M', 'O')
        specs = RF_FIELDS[kind]
        low_battery = values[-1:] == ['L']
        if low_battery:
            values.pop()
        if len(values) != len(specs) + 2 + has_channel or values[0] not in tuple('12345678'):
            raise ValueError('Invalid Meteostick RF layout or transmitter')
        transmitter = int(values.pop(0))
        if transmitter not in transmitters:
            return None
        sensor = f'davis:tx{transmitter}'
        if has_channel:
            channel = values.pop(0)
            if channel not in ('1', '2', '3', '4'):
                raise ValueError('Invalid Meteostick probe channel')
            sensor += f':probe{channel}'
        rows = [_row(sensor, spec, value) for spec, value in zip(specs, values)]
        rf_sensor = f'davis:tx{transmitter}'
        rows += [_row(rf_sensor, SIGNAL, values[-1]), _row(rf_sensor, BATTERY, str(int(low_battery)))]
    else:
        raise ValueError('Unknown Meteostick computed record')
    return Reception(0, receiver_id, received_utc, f'meteostick:{kind}', payload, tuple(rows))


def configure(port, transmitters: frozenset[int], stop: Event) -> bool:
    """Request documented Europe Davis computed-mode output after the boot prompt."""
    port.reset_input_buffer()
    port.write(b'\nr\n')
    deadline = time.monotonic() + 8
    while not stop.is_set() and time.monotonic() < deadline:
        if port.read_until(b'?', MAX_LINE).endswith(b'?'):
            mask = sum(1 << (transmitter - 1) for transmitter in transmitters)
            port.write(f't{mask}\nf1\no1\nm1\n'.encode('ascii'))
            return True
    if stop.is_set():
        return False
    raise TimeoutError('No Meteostick boot prompt')


def collect(open_port, store: Staging, receiver: str, transmitters: frozenset[int],
            stop: Event, *, reconnect_delay: float = 5, idle_timeout: float = 120) -> None:
    while not stop.is_set():
        try:
            with open_port() as port:
                if not configure(port, transmitters, stop):
                    return
                LOG.info('Meteostick %s configured for EU, awaiting decoded RF', receiver)
                last_rf = time.monotonic()
                pending = bytearray()
                discarding = False
                last_warning = float('-inf')
                while not stop.is_set():
                    chunk = port.read_until(b'\n', MAX_LINE + 1)
                    if not discarding:
                        pending.extend(chunk)
                        if len(pending) > MAX_LINE:
                            discarding = True
                            LOG.warning('Oversized Meteostick line discarded')
                    if chunk.endswith(b'\n'):
                        if not discarding:
                            try:
                                packet = parse_line(bytes(pending), receiver, int(time.time()), transmitters)
                                if packet is not None:
                                    store.record(packet)
                                    if packet.message_type != 'meteostick:B' and packet.measurements[0].value is not None:
                                        last_rf = time.monotonic()
                            except (ValueError, sqlite3.Error) as exc:
                                now = time.monotonic()
                                if now - last_warning >= 30:
                                    LOG.warning('Meteostick frame rejected: %s', exc)
                                    last_warning = now
                        pending.clear()
                        discarding = False
                    if time.monotonic() - last_rf >= idle_timeout:
                        raise TimeoutError('No decoded Meteostick RF frames')
        except OSError as exc:
            LOG.warning('Meteostick %s serial connection failed: %s', receiver, exc)
            stop.wait(reconnect_delay)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--port', required=True, help='Use a stable /dev/serial/by-id path')
    parser.add_argument('--receiver', required=True)
    parser.add_argument('--transmitter', type=int, choices=range(1, 9), action='append', required=True)
    parser.add_argument('--configure-receiver', action='store_true', required=True,
                        help='Explicitly allow receiver reset and EU configuration')
    args = parser.parse_args(argv)
    if not args.receiver.strip():
        parser.error('receiver ID must not be blank')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    try:
        from serial import Serial
    except ImportError:
        LOG.error('Install pyserial from requirements-multi-source.txt before running this receiver')
        return 1
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    store = Staging(args.db)
    try:
        store.initialise()
        collect(lambda: Serial(args.port, 115200, timeout=1, write_timeout=2, exclusive=True),
                store, args.receiver, frozenset(args.transmitter), stop)
    except (OSError, sqlite3.Error, StagingError) as exc:
        LOG.error('Meteostick collector failed: %s', exc)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
