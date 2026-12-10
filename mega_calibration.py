"""Saved, narrower per-channel limits for the single Mega controller.

The existing body session and head CSV remain the measured source records. This
file can only narrow the hand and face ranges accepted by the Mega firmware.
"""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILE = ROOT / 'mega_calibration.json'
HEAD_CSV = ROOT / 'Head' / 'hardware' / 'HEAD_CALIBRATION_LOG.csv'
HAND_MAX = (60, 160, 160, 160, 160, 160)
HAND_HOME = (0, 0, 0, 0, 0, 80)
FACE_PHYSICAL = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 13, 10, 11, 14, 15)


def base_face():
    with HEAD_CSV.open(newline='', encoding='utf-8') as stream:
        rows = sorted(csv.DictReader(stream), key=lambda row: int(row['channel']))
    if [int(row['channel']) for row in rows] != list(range(16)):
        raise ValueError('Head calibration must contain channels 0..15.')
    return rows


def hand_default(pin):
    slot = ((pin - 23) // 2) % 6
    return dict(minValue=0, maxValue=HAND_MAX[slot], homeValue=HAND_HOME[slot])


def face_default(channel, rows=None):
    row = (rows or base_face())[channel]
    return dict(aUs=int(row['endpoint_a_us']), bUs=int(row['endpoint_b_us']),
                homeUs=int(row['neutral_or_rest_us']))


def validate_hand(pin, value):
    if type(pin) is not int or pin not in range(23, 46, 2):
        raise ValueError('Unknown Mega hand pin.')
    if not isinstance(value, dict) or any(type(value.get(k)) is not int for k in ('minValue', 'maxValue', 'homeValue')):
        raise ValueError('Hand limits must be whole closure values.')
    lo, hi, home = (value[k] for k in ('minValue', 'maxValue', 'homeValue'))
    if not 0 <= lo <= home <= hi <= HAND_MAX[((pin - 23) // 2) % 6] or lo == hi:
        raise ValueError('Hand limits must stay inside the Mega firmware range and contain home.')
    return dict(minValue=lo, maxValue=hi, homeValue=home)


def validate_face(channel, value, rows=None):
    if type(channel) is not int or not 0 <= channel < 16:
        raise ValueError('Unknown head channel.')
    if not isinstance(value, dict) or any(type(value.get(k)) is not int for k in ('aUs', 'bUs', 'homeUs')):
        raise ValueError('Head pulses must be whole microseconds.')
    base = face_default(channel, rows)
    a, b, home = (value[k] for k in ('aUs', 'bUs', 'homeUs'))
    lower, upper = sorted((base['aUs'], base['bUs']))
    if not (lower <= a <= upper and lower <= b <= upper and
            lower <= home <= upper and min(a, b) <= home <= max(a, b) and a != b and
            (a < b) == (base['aUs'] < base['bUs'])):
        raise ValueError('Head endpoints must keep their recorded direction and stay inside the firmware limits; home must be between them.')
    return dict(aUs=a, bUs=b, homeUs=home)


def load(path=FILE):
    data = {'format': 'RoboAttis-Mega-Calibration', 'version': 1, 'hands': {}, 'face': {}}
    if Path(path).exists():
        stored = json.loads(Path(path).read_text(encoding='utf-8'))
        if stored.get('format') != data['format'] or stored.get('version') != 1:
            raise ValueError('Unknown Mega calibration format.')
        rows = base_face()
        for pin, value in stored.get('hands', {}).items():
            data['hands'][str(int(pin))] = validate_hand(int(pin), value)
        for channel, value in stored.get('face', {}).items():
            data['face'][str(int(channel))] = validate_face(int(channel), value, rows)
    return data


def hand_profile(pin, data=None):
    return dict((data or load())['hands'].get(str(pin), hand_default(pin)))


def face_profile(channel, data=None, rows=None):
    return dict((data or load())['face'].get(str(channel), face_default(channel, rows)))


def save_joint(board, channel, values, path=FILE):
    data = load(path)
    if board == 'hands':
        data['hands'][str(channel)] = validate_hand(channel, values)
    elif board == 'head':
        data['face'][str(channel)] = validate_face(channel, values)
    else:
        raise ValueError('Only hands and head use the Mega calibration file.')
    path = Path(path)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)
    return data
