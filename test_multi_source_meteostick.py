from contextlib import contextmanager
from threading import Event

import pytest

from hws_multi_source.meteostick import collect, parse_line

NOW = 1700000030
TX = frozenset({1, 3, 6})


@pytest.mark.parametrize(('payload', 'metric', 'sensor', 'value'), [
    (b'T 1 11.6 81 -63\n', 'temperature', 'davis:tx1', 11.6),
    (b'W 1 0.44 241 -67\n', 'wind_speed', 'davis:tx1', 0.44),
    (b'R 3 128 -53 L\n', 'rain_tip_counter', 'davis:tx3', 128),
    (b'S 3 86 -53 L\n', 'solar_radiation', 'davis:tx3', 86),
    (b'U 3 0.4 -58 L\n', 'uv_index', 'davis:tx3', .4),
    (b'M 6 1 49 -51\n', 'soil_moisture', 'davis:tx6:probe1', 49),
    (b'O 6 2 14.3 -51\n', 'soil_leaf_temperature', 'davis:tx6:probe2', 14.3),
    (b'L 6 3 0 -52\n', 'leaf_wetness', 'davis:tx6:probe3', 0),
])
def test_meteostick_retains_rf_identity_without_inventing_mapping_or_time(payload, metric, sensor, value):
    packet = parse_line(payload, 'stick-fixture', NOW, TX)
    measurement = packet.measurements[0]
    assert (measurement.metric, measurement.sensor_key, measurement.value) == (metric, sensor, value)
    assert measurement.status == 'unverified'
    assert measurement.observed_utc is None
    assert packet.event_key is None and packet.payload == payload


def test_barometer_is_receiver_local_not_davis_rf():
    packet = parse_line(b'B 35.2 1023.57 200 4\n', 'stick-fixture', NOW, TX)
    metrics = {m.metric: m for m in packet.measurements}
    pressure = metrics['receiver_pressure']
    assert (pressure.sensor_key, pressure.unit, pressure.value) == ('receiver:barometer', 'hPa', 1023.57)
    assert metrics['rf_packets_failed'].value == 4
    assert parse_line(b'T 2 22 50 -70\n', 'stick-fixture', NOW, TX) is None
    with pytest.raises(ValueError, match='probe channel'):
        parse_line(b'L 6 9 0 -52\n', 'stick-fixture', NOW, TX)


def test_firmware_34_barometer_percentage_is_not_a_packet_counter():
    packet = parse_line(b'B 19.6 996.70 50.0%\r\n', 'stick-fixture', NOW, TX)
    metrics = {m.metric: m for m in packet.measurements}
    diagnostic = metrics['rf_diagnostic_percentage']
    assert (diagnostic.sensor_key, diagnostic.unit, diagnostic.value) == (
        'receiver:barometer', '%', 50.0)
    assert 'rf_packets_ok' not in metrics and 'rf_packets_failed' not in metrics
    with pytest.raises(ValueError, match='barometer layout'):
        parse_line(b'B 19.6 996.70 50.0\n', 'stick-fixture', NOW, TX)


@pytest.mark.parametrize('echo', [b't15\r\n', b'f1\r\n', b'o1\r\n', b'm1\r\n'])
def test_firmware_34_setup_echo_is_not_an_rf_record(echo):
    assert parse_line(echo, 'stick-fixture', NOW, TX) is None


def test_serial_disconnect_reopens_and_reassembles_fragmented_line(caplog):
    stop = Event()
    writes = []
    receptions = []
    response_sets = iter((
        [b'firmware\n?', OSError('fixture unplug')],
        [b'firmware\n?', b'T 1 11.', b'6 81 -63\n'],
    ))

    class Port:
        def __init__(self):
            self.responses = iter(next(response_sets))

        def reset_input_buffer(self):
            pass

        def write(self, data):
            writes.append(data)

        def read_until(self, *_):
            result = next(self.responses)
            if isinstance(result, OSError):
                raise result
            return result

    @contextmanager
    def open_port():
        yield Port()

    class Store:
        def record(self, packet):
            receptions.append(packet)
            stop.set()

    collect(open_port, Store(), 'fixture', TX, stop, reconnect_delay=0)
    assert writes == [b'\nr\n', b't37\nf1\no1\nm1\n'] * 2
    assert 'fixture unplug' in caplog.text
    assert len(receptions) == 1 and receptions[0].measurements[0].value == 11.6
