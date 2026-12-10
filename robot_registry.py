"""Whole-robot joint registry (FULL_ROBOT_PLAN.md §4). Read-only view of the three calibration sources.

    body  : Studio session profiles (arm_desktop_session.json via arm_desktop)       unit "deg"
    hands : hands firmware constants + hands/controller_settings.json travel bands   unit "closure"
    head  : Head/hardware/HEAD_CALIBRATION_LOG.csv                                    unit "pos" (0..1, A -> B)

Nothing here writes a calibration file or talks to a board. `build()` returns the registry;
`python robot_registry.py` regenerates robot_joints.json for tools that only read files.
Body "degrees" are the command scale each servo is driven with (270-degree arm servos:
0/135/270 deg = 500/1500/2500 us; MyRobotLab torso and neck: 0/180 deg = 544/2400 us), not measured joint angles.
"""
import csv
import json
import re
from pathlib import Path
import mega_calibration
from arm_controls import control_profile

ROOT = Path(__file__).resolve().parent
HANDS_FIRMWARE = ROOT/'hands'/'arduino'/'gesture_control_via_camera'/'gesture_control_via_camera.ino'
HANDS_SETTINGS = ROOT/'hands'/'controller_settings.json'
HEAD_CSV = ROOT/'Head'/'hardware'/'HEAD_CALIBRATION_LOG.csv'
OUTPUT = ROOT/'robot_joints.json'
FORMAT, VERSION = 'RoboAttis-Robot-Joints', 1

# Body: Studio pin order D2..D13 -> twin ids (digital_twin/twin.js HARDWARE) and command scales.
# D12/D13 (neck, i01.head.neck / i01.head.rothead) need body firmware V10.
BODY_TWIN = {2: 'leftOmoplate', 3: 'leftRotate', 4: 'leftShoulder', 5: 'leftBicep',
             6: 'rightOmoplate', 7: 'rightRotate', 8: 'rightShoulder', 9: 'rightBicep',
             10: 'lean', 11: 'waist', 12: 'neck', 13: 'rothead'}
MEGA_BODY_PINS = {2: 40, 3: 36, 4: 38, 5: 34, 6: 32, 7: 28, 8: 30, 9: 26, 10: 22, 11: 24, 12: 44, 13: 42}
ARM_SCALE = dict(us=[500, 2500], deg=[0, 270])
MRL_SCALE = dict(us=[544, 2400], deg=[0, 180])

HAND_CHANNELS = ('thumb', 'index', 'middle', 'ring', 'pinky', 'wrist')
HAND_TWIN = {'thumb': 'Thumb', 'index': 'Index', 'middle': 'Majeure', 'ring': 'RingFinger', 'pinky': 'Pinky', 'wrist': 'Wrist'}
HAND_SIDES = (('right', 23), ('left', 35))   # Mega physical pins, stride 2

# Head: PCA9685 channel -> registry id and twin id (None = not modelled on the twin yet).
HEAD_IDS = {0: ('eyeLeftX', 'eyeLeft'), 1: ('eyeLeftY', 'eyeY'), 2: ('eyeRightX', 'eyeRight'), 3: ('eyeRightY', None),
            4: ('lidLeftUpper', None), 5: ('lidLeftLower', None), 6: ('lidRightUpper', None), 7: ('lidRightLower', None),
            8: ('browLeft', None), 9: ('browRight', None), 10: ('nose', None), 11: ('jaw', 'jaw'),
            12: ('foreheadLeft', None), 13: ('foreheadRight', None), 14: ('cheekLeft', None), 15: ('cheekRight', None)}


def us_to_deg(us, scale):
    (u0, u1), (d0, d1) = scale['us'], scale['deg']
    return round(d0 + (us - u0) * (d1 - d0) / (u1 - u0), 1)


def body_joints(profiles, locked_pins=(), torso_pins=(), neck_pins=()):
    joints = []
    for p in profiles:
        pin = p['pin']
        scale = MRL_SCALE if pin in torso_pins or pin in neck_pins else ARM_SCALE
        group = ('torso' if pin in torso_pins else 'head' if pin in neck_pins else
                 'leftArm' if pin <= 5 else 'rightArm')
        joints.append(dict(
            id=BODY_TWIN[pin], name=p['name'], group=group,
            board='body', channel=pin, physicalPin=MEGA_BODY_PINS[pin], unit='deg', scale=scale,
            angleRange=[us_to_deg(p['minUs'], scale), us_to_deg(p['maxUs'], scale)],
            home=us_to_deg(p['restUs'], scale), pulseRange=[p['minUs'], p['maxUs']], homeUs=p['restUs'],
            reversed=bool(p.get('reversed', False)), locked=pin in locked_pins, twin=BODY_TWIN[pin],
            source='arm_desktop_session.json', armControl=control_profile(p)))
    return joints


def _int_array(text, name):
    match = re.search(name + r'\s*\[[^\]]*\]\s*=\s*\{([^}]*)\}', text)
    if not match:
        raise ValueError(f'{name} not found in the hands firmware')
    return [int(v) for v in match.group(1).replace(' ', '').split(',') if v]


def _bool_array(text, name):
    match = re.search(name + r'\s*\[[^\]]*\]\s*=\s*\{([^}]*)\}', text)
    if not match:
        raise ValueError(f'{name} not found in the hands firmware')
    return [v.strip() == 'true' for v in match.group(1).split(',') if v.strip()]


def hand_joints(firmware=HANDS_FIRMWARE, settings=HANDS_SETTINGS):
    text = Path(firmware).read_text(encoding='utf-8')
    command_max = _int_array(text, 'kChannelCommandMax')
    lows, highs = _int_array(text, 'kServoSafeMinimums'), _int_array(text, 'kServoSafeMaximums')
    homes, inverted = _int_array(text, 'kNeutralCommandValues'), _bool_array(text, 'kServoInverted')
    travel = {}
    try:
        travel = json.loads(Path(settings).read_text(encoding='utf-8')).get('travel', {})
    except (OSError, ValueError):
        pass   # no controller settings yet: full travel
    joints = []
    mega = mega_calibration.load()
    for side, first_pin in HAND_SIDES:
        for i, name in enumerate(HAND_CHANNELS):
            pin = first_pin + 2*i
            profile = mega_calibration.hand_profile(pin, mega)
            band = travel.get(name)
            valid = isinstance(band, list) and len(band) == 2 and all(type(v) is int for v in band)
            joints.append(dict(
                id=side + HAND_TWIN[name], name=f'{side.title()} {name}', group=side + 'Hand', board='hands',
                channel=pin, physicalPin=pin, slot=i, unit='closure', range=[0, command_max[i]],
                travel=[profile['minValue'], profile['maxValue']] if str(pin) in mega['hands'] else (band if valid else [0, command_max[i]]),
                home=profile['homeValue'] if str(pin) in mega['hands'] else homes[i],
                firmwareRange=[0, command_max[i]], servoAngles=[lows[i], highs[i]],
                reversed=inverted[i], locked=False, twin=side + HAND_TWIN[name],
                source='hands firmware + ' + ('mega_calibration.json' if str(pin) in mega['hands'] else 'hands/controller_settings.json')))
    return joints


def head_joints(path=HEAD_CSV):
    joints = []
    mega = mega_calibration.load()
    with open(path, newline='', encoding='utf-8') as handle:
        for row in csv.DictReader(handle):
            channel = int(row['channel'])
            ident, twin = HEAD_IDS[channel]
            profile = mega_calibration.face_profile(channel, mega)
            a, rest, b = profile['aUs'], profile['homeUs'], profile['bUs']
            base_a, base_b = int(row['endpoint_a_us']), int(row['endpoint_b_us'])
            joints.append(dict(
                id=ident, name=row['part'], group='head', board='head', channel=channel, unit='pos',
                physicalChannel=mega_calibration.FACE_PHYSICAL[channel], firmwarePulseRange=[min(base_a, base_b), max(base_a, base_b)],
                pulseA=a, pulseB=b, labels=[row['endpoint_a_label'], row['endpoint_b_label']],
                home=round((rest - a) / (b - a), 3), homeUs=rest, pulseRange=[min(a, b), max(a, b)],
                status=row['status'], locked=False, twin=twin,
                source='Head/hardware/HEAD_CALIBRATION_LOG.csv' +
                       (' + mega_calibration.json' if str(channel) in mega['face'] else '')))
    if sorted(j['channel'] for j in joints) != list(range(16)):
        raise ValueError('Head calibration log must list channels 0-15 exactly once')
    return joints


def build(profiles=None, locked_pins=None, torso_pins=None, neck_pins=None):
    """Registry dict. Pass Studio's live profiles; otherwise the saved session is read.
    `neck_pins` defaults to arm_desktop.NECK, so older three-argument callers keep working."""
    if profiles is None or locked_pins is None or torso_pins is None or neck_pins is None:
        from arm_desktop import NECK, SESSION, TORSO, defaults, upgrade_session
        from calibrator_motion import JOINT_SAFETY
        if profiles is None:
            try:
                profiles = upgrade_session(json.loads(SESSION.read_text(encoding='utf-8')))['servos']
            except (OSError, ValueError):
                profiles = defaults()
        locked_pins = JOINT_SAFETY.keys() if locked_pins is None else locked_pins
        torso_pins = TORSO.keys() if torso_pins is None else torso_pins
        neck_pins = NECK.keys() if neck_pins is None else neck_pins
    joints, errors = body_joints(profiles, set(locked_pins), set(torso_pins), set(neck_pins)), {}
    for board, loader in (('hands', hand_joints), ('head', head_joints)):
        try:
            joints += loader()
        except Exception as exc:          # a bad source file must never take Studio down; report it
            errors[board] = f'{type(exc).__name__}: {exc}'
    return dict(format=FORMAT, version=VERSION, joints=joints, errors=errors)


def write(registry=None, path=OUTPUT):
    registry = registry or build()
    tmp = Path(path).with_suffix('.tmp')
    tmp.write_text(json.dumps(registry, indent=1, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return registry


if __name__ == '__main__':
    reg = write()
    counts = {}
    for j in reg['joints']:
        counts[j['board']] = counts.get(j['board'], 0) + 1
    print(f"{len(reg['joints'])} joints {counts} -> {OUTPUT.name}", '| errors:', reg['errors'] or 'none')
