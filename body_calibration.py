"""Explicit operator confirmations bound to the exact saved body calibration."""
import json
from pathlib import Path

FILE = Path(__file__).with_name('body_calibration_confirmations.json')
FIELDS = ('minUs', 'maxUs', 'restUs', 'reversed')


def load(path=FILE):
    if not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('format') != 'RoboAttis-Body-Calibration-Confirmations' or data.get('version') != 1:
        raise ValueError('Unknown body calibration confirmation format.')
    return data['joints']


def confirmed(profile, records):
    record = records.get(str(profile['pin']), {})
    return record.get('confirmed') is True and all(
        key in record and type(record[key]) is type(profile.get(key)) and record[key] == profile[key]
        for key in FIELDS)
