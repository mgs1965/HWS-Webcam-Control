"""Verify Davis RF payloads in saved MeteoStick o3 serial captures."""

import argparse
import json
import re
import sys
from binascii import crc_hqx
from collections import Counter
from pathlib import Path


def decode_iss(transmitter: int, frame: bytes) -> tuple[str, float] | None:
    """Decode direct TX1 payloads already accepted by parse_frame."""
    if transmitter != 1 or frame[8:] != b'\xff\xff':
        return None
    packet_type = frame[0] >> 4
    if packet_type == 8:
        counts = int.from_bytes(frame[3:5], 'big', signed=True)
        value = (counts / 160 - 32) * 5 / 9
        if not -65 <= value <= 65:
            raise ValueError('Davis ISS temperature outside supported range')
        return 'th0temp', value
    if packet_type == 10:
        value = ((frame[4] >> 4) * 256 + frame[3]) / 10
        if value > 100:
            raise ValueError('Davis ISS humidity outside supported range')
        return 'th0hum', value
    if packet_type == 14:
        return 'rain_tip_counter', frame[3] & 127
    return None


def parse_frame(line: bytes) -> tuple[int, bytes] | None:
    if not line.endswith(b'\n'):
        raise ValueError('incomplete serial record')
    fields = line.split()
    if not fields or fields[0] != b'I':
        return None
    if len(fields) != 15:
        raise ValueError('invalid Davis o3 frame layout')
    _, diagnostic, *values = fields
    if (not re.fullmatch(rb'[0-9]+', diagnostic)
            or any(not re.fullmatch(rb'[0-9a-fA-F]{2}', value) for value in values[:10])
            or any(not re.fullmatch(rb'-?[0-9]+', value) for value in values[10:])):
        raise ValueError('invalid Davis o3 frame layout')
    frame = bytes(int(value, 16) for value in values[:10])
    if crc_hqx(frame[:6], 0) != int.from_bytes(frame[6:8], 'big'):
        raise ValueError('Davis primary payload CRC mismatch')
    return 1 + (frame[0] & 7), frame


def inspect(path: Path) -> dict:
    accepted, low_battery, rejected = Counter(), Counter(), Counter()
    with path.open('rb') as stream:
        for line in stream:
            try:
                record = parse_frame(line)
            except ValueError as exc:
                rejected[str(exc)] += 1
                continue
            if record is not None:
                transmitter, frame = record
                accepted[transmitter] += 1
                low_battery[transmitter] += bool(frame[0] & 8)
    return {'crc_valid_frames': dict(accepted), 'low_battery_frames': dict(low_battery),
            'rejected_records': dict(rejected), 'production_eligible': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    args = parser.parse_args(argv)
    try:
        result = inspect(args.capture)
    except OSError as exc:
        print(f'Davis raw audit failed: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 2 if not result['crc_valid_frames'] or result['rejected_records'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
