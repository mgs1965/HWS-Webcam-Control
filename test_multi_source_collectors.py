import json
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from hws_multi_source import ecowitt, tempest
from hws_multi_source.staging import Staging

NOW = 1700000030
HUB = 'HB-00000001'
DEVICE = 'ST-00000001'


def test_gw3000_preserves_units_and_keeps_indoor_and_lightning_separate():
    raw = json.dumps({
        'common_list': [
            {'id': '0x02', 'val': '53.6', 'unit': 'F'},
            {'id': '0x07', 'val': '90%'},
            {'id': '0x0B', 'val': '5.59 mph'},
            {'id': '0x0C', 'val': '999 mph'},
        ],
        'piezoRain': [{'id': '0x0E', 'val': '0.0 mm/Hr'}],
        'wh25': [{'intemp': '19.3', 'unit': 'C', 'abs': '1006.9 hPa', 'rel': '1022.1 hPa'}],
        'lightning': [{'count': '0', 'distance': '--.-', 'timestamp': '--/--/---- --:--:--'}],
    }).encode()
    poll = ecowitt.parse_poll(raw, 'gw3000', NOW)
    metrics = {m.metric: m for m in poll.measurements}
    out, indoor = metrics['air_temperature'], metrics['indoor_temperature']
    assert (out.value, out.unit, out.status) == (53.6, 'F', 'valid')
    assert out.sensor_key != indoor.sensor_key
    assert metrics['wind_gust'].status == 'invalid'
    assert metrics['lightning_last_distance'].value is None
    assert metrics['lightning_count'].value == 0
    assert (metrics['station_pressure'].value, metrics['sea_level_pressure'].value) == (1006.9, 1022.1)
    assert poll.payload == raw and poll.received_utc == NOW and poll.event_key is None
    assert all(m.observed_utc is None for m in poll.measurements)


@pytest.mark.parametrize(('value', 'unit', 'target', 'expected'), [
    (53.6, 'F', 'degC', 12), (10, 'mph', 'm/s', 4.4704),
    (1, 'in/Hr', 'mm/h', 25.4), (29.92, 'inHg', 'hPa', 1013.2075),
])
def test_gw3000_unit_conversion(value, unit, target, expected):
    assert ecowitt.canonical_value(value, unit, target) == pytest.approx(expected, rel=1e-5)
    with pytest.raises(ValueError, match='Unsupported unit'):
        ecowitt.canonical_value(value, 'unknown', target)


def test_gw3000_does_not_infer_local_lightning_timezone_or_distance_unit():
    raw = b'{"lightning":[{"distance":"10","timestamp":"2023-11-14 22:13:20","count":"1"}]}'
    poll = ecowitt.parse_poll(raw, 'gw3000', NOW)
    metrics = {m.metric: m for m in poll.measurements}
    distance = metrics['lightning_last_distance']
    assert (distance.value, distance.unit, distance.observed_utc, distance.status) == (10, 'unknown', None, 'invalid')
    assert metrics['lightning_count'].observed_utc is None
    known = ecowitt.parse_poll(b'{"lightning":[{"distance":"10 mi","timestamp":"2023-11-14T22:13:20+00:00"}]}',
                              'gw3000', NOW).measurements[0]
    assert (known.value, known.unit, known.observed_utc, known.status) == (10, 'mi', 1700000000, 'valid')


def test_gw3000_once_reports_connection_failure(monkeypatch, tmp_path, caplog):
    def offline(*_):
        raise TimeoutError('fixture timeout')

    monkeypatch.setattr(ecowitt, 'fetch', offline)
    assert ecowitt.main(['--db', str(tmp_path / 'staging.db'), '--host', '127.0.0.1',
                         '--receiver', 'test', '--once']) == 1
    assert 'fixture timeout' in caplog.text


def wire(kind, **fields):
    return json.dumps({'type': kind, 'serial_number': DEVICE, 'hub_sn': HUB, **fields}).encode()


def test_tempest_regular_observation_keeps_interval_semantics():
    data = wire('obs_st', obs=[[1700000000, .18, .22, .27, 144, 6, 1017.57,
                               22.37, 50.26, 328, .03, 3, 0, 0, 0, 0, 2.410, 2]])
    packet = tempest.parse_datagram(data, NOW, HUB, DEVICE)
    rows = {m.metric: m for m in packet.measurements}
    assert rows['air_temperature'].observed_utc == 1700000000 != packet.received_utc
    assert rows['station_pressure'].unit == 'mbar'
    assert rows['wind_mean'].interval_seconds == 120
    assert rows['rain_previous_minute'].interval_seconds == 60
    assert 'lightning_average_distance' not in rows
    assert not any(metric.startswith('indoor_') for metric in rows)


@pytest.mark.parametrize(('raw', 'metric'), [
    (wire('rapid_wind', ob=[1700000000, 2.3, 128]), 'rapid_wind_speed'),
    (wire('evt_precip', evt=[1700000000]), 'rain_start_event'),
    (wire('evt_strike', evt=[1700000000, 27, 3848]), 'lightning_event_distance'),
    (wire('device_status', timestamp=1700000000, rssi=-50, sensor_status=0, voltage=2.4), 'sensor_status'),
    (wire('hub_status', serial_number=HUB, timestamp=1700000000, rssi=-50), 'radio_signal_strength'),
])
def test_tempest_distinguishes_nonarchive_messages(raw, metric):
    packet = tempest.parse_datagram(raw, NOW, HUB, DEVICE)
    assert metric in {m.metric for m in packet.measurements}
    assert all(m.kind != 'archive' for m in packet.measurements)


def test_tempest_rejects_bad_structure_and_ignores_other_identified_senders():
    with pytest.raises(ValueError, match='array of length'):
        tempest.parse_datagram(wire('evt_strike', evt=[1700000000]), NOW, HUB, DEVICE)
    with pytest.raises(ValueError):
        tempest.parse_datagram(b'{broken', NOW, HUB, DEVICE)
    assert tempest.parse_datagram(wire('evt_precip', evt=[1700000000]),
                                  NOW, HUB, 'ST-00000002') is None


def test_tempest_shares_broadcast_with_existing_voltage_listener(monkeypatch, tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as voltage, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        voltage.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        voltage.bind(('', 0))
        voltage.settimeout(1)
        port = voltage.getsockname()[1]
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        def listen(sock, *_):
            payload = wire('device_status', timestamp=NOW, voltage=2.4)
            sender.sendto(payload, ('127.255.255.255', port))
            assert sock.recvfrom(4096)[0] == payload
            assert voltage.recvfrom(4096)[0] == payload

        monkeypatch.setattr(tempest, 'listen', listen)
        assert tempest.main(['--db', str(tmp_path / 'tempest.db'), '--hub', HUB,
                             '--device', DEVICE, '--port', str(port)]) == 0


def test_udp_listener_continues_after_bad_packet_and_deduplicates(tmp_path):
    store = Staging(tmp_path / 'tempest.db')
    store.initialise()
    stop = Event()
    valid = wire('rapid_wind', ob=[1700000000, 2.3, 128])
    recorded_twice = Event()

    class ObservedStore:
        def __init__(self):
            self.results = []

        def record(self, packet):
            result = store.record(packet)
            self.results.append(result)
            if len(self.results) == 2:
                recorded_twice.set()
            return result

    observed = ObservedStore()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        receiver.bind(('127.0.0.1', 0))
        receiver.settimeout(.1)
        with ThreadPoolExecutor(max_workers=1) as threads:
            worker = threads.submit(tempest.listen, receiver, observed, stop, HUB, DEVICE)
            try:
                for payload in (b'{broken', valid, valid):
                    sender.sendto(payload, receiver.getsockname())
                assert recorded_twice.wait(3)
            finally:
                stop.set()
            worker.result(timeout=3)
    assert [new for _, new in observed.results] == [True, False]
