import pytest

from hws_multi_source.davis_raw import decode_iss, parse_frame


FRAME = b'I 104 82 01 02 03 04 05 DD 68 FF FF -62 5375036 241\r\n'


def test_crc_checked_transmitter_comes_from_frame_not_serial_diagnostic():
    assert parse_frame(FRAME) == (3, bytes.fromhex('82 01 02 03 04 05 dd 68 ff ff'))
    assert parse_frame(b'B 23758 330055 264 99614 63 13\n') is None


@pytest.mark.parametrize(('line', 'reason'), [
    (FRAME.replace(b'82', b'83', 1), 'CRC mismatch'),
    (FRAME.replace(b'82', b'GG', 1), 'frame layout'),
    (b'I\n', 'frame layout'),
    (FRAME.rstrip(), 'incomplete'),
])
def test_rejects_bad_raw_frames(line, reason):
    with pytest.raises(ValueError, match=reason):
        parse_frame(line)


def test_iss_decoder_handles_signed_temperature_and_masks_rain_counter():
    assert decode_iss(1, bytes.fromhex('80 00 00 f6 00 00 00 00 ff ff')) == ('th0temp', -80 / 3)
    assert decode_iss(1, bytes.fromhex('a0 00 00 a9 3d 00 00 00 ff ff')) == ('th0hum', 93.7)
    assert decode_iss(1, bytes.fromhex('e0 00 00 fd 05 00 00 00 ff ff')) == ('rain_tip_counter', 125)
    assert decode_iss(2, bytes.fromhex('81 00 00 f6 00 00 00 00 ff ff')) is None
    assert decode_iss(1, bytes.fromhex('80 00 00 f6 00 00 00 00 fe ff')) is None
