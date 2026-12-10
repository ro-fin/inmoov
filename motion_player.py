"""Whole-robot keyframe motion player (FULL_ROBOT_PLAN.md §5.3). Pure: no serial, no network, no threads.

Motion file (motions/<name>.json), values in registry units (body "deg", hands "closure", head "pos" 0..1 A->B):

    {"name": "hi", "description": "...", "duration_ms": 8000,
     "keys": [{"at": 1500, "pose": {"leftShoulder": 115}, "ease": "inout"},   # ease: linear | inout (default)
              {"at": 1500, "hold": 1000},                                       # keep the pose until at+hold
              {"at": 4000, "home": true}],                                      # every joint of the motion -> registry home
     "speak": [{"at": 0, "text": "Hello", "lang": "en"}]}                       # optional, lang en | ta

Every key is a full-pose snapshot: a joint the key does not mention holds its value. Before its first key a
joint starts from the caller's `start_pose` (its live position). The caller owns time (`now`, seconds) and the
set of joints it may move (`available`: enabled, linked, not locked out); everything else is skipped and
reported, never guessed. `tick()` returns registry-unit targets; the hub converts to µs and sends them.
"""
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MOTIONS_DIR = ROOT/'motions'
REGISTRY_FILE = ROOT/'robot_joints.json'

# Body D12/D13 (firmware V10). Used only when the registry does not list them yet.
FUTURE_JOINTS = {
    'neck': dict(id='neck', name='Neck', group='head', board='body', channel=12, unit='deg',
                 angleRange=[20, 160], home=90, future=True),
    'rothead': dict(id='rothead', name='Head rotate', group='head', board='body', channel=13, unit='deg',
                    angleRange=[30, 150], home=90, future=True),
}
UNIT_FRAME = {'deg': 'body', 'closure': 'hands', 'pos': 'head'}
MAX_STEP = {'deg': 2.0, 'closure': 8.0, 'pos': 0.08}   # per 50 ms tick at speed 1.0 (≈ 10 units / 250 ms)
ROUNDING = {'deg': 1, 'closure': 0, 'pos': 3}
TICK_MS = 50
MAX_DURATION_MS = 120000
SPEED_MIN, SPEED_MAX = 0.2, 1.0
EASES = ('linear', 'inout')
LANGS = ('en', 'ta')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def joint_table(joints):
    """id -> joint record: the registry (list or {'joints': [...]}) plus FUTURE_JOINTS it lacks."""
    if isinstance(joints, dict):
        joints = joints.get('joints', [])
    table = {j['id']: j for j in joints}
    for ident, joint in FUTURE_JOINTS.items():
        table.setdefault(ident, joint)
    return table


def limits(joint):
    unit = joint.get('unit')
    if unit == 'deg':
        low, high = sorted(joint['angleRange'])
    elif unit == 'closure':
        low, high = sorted(joint.get('travel') or joint['range'])
    elif unit == 'pos':
        low, high = 0.0, 1.0
    else:
        raise ValueError(f"Joint {joint.get('id')} has unknown unit {unit!r}")
    return float(low), float(high)


def home_of(joint):
    low, high = limits(joint)
    return min(high, max(low, float(joint['home']) + 0.0))


def validate_motion(motion, joints):
    """Raise ValueError unless `motion` is a well-formed, in-range motion for these joints. Returns it."""
    table = joints if isinstance(joints, dict) and 'joints' not in joints else joint_table(joints)
    if not isinstance(motion, dict):
        raise ValueError('Motion must be an object')
    name = motion.get('name')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('Motion needs a name')
    where = f'Motion {name!r}'
    if not isinstance(motion.get('description', ''), str):
        raise ValueError(f'{where}: description must be text')
    duration = motion.get('duration_ms')
    if not _number(duration) or not 0 < duration <= MAX_DURATION_MS:
        raise ValueError(f'{where}: duration_ms must be 1..{MAX_DURATION_MS}')
    keys = motion.get('keys')
    if not isinstance(keys, list) or not keys:
        raise ValueError(f'{where}: keys must be a non-empty list')
    earliest = 0
    for i, key in enumerate(keys):
        if not isinstance(key, dict):
            raise ValueError(f'{where}: key {i} must be an object')
        at = key.get('at')
        if not _number(at) or at < 0:
            raise ValueError(f'{where}: key {i} needs a time "at" >= 0')
        if at < earliest:
            raise ValueError(f'{where}: key {i} time {at} is not monotonic (previous ends at {earliest})')
        kinds = [k for k in ('pose', 'home', 'hold') if k in key]
        if len(kinds) != 1:
            raise ValueError(f'{where}: key {i} needs exactly one of pose, home, hold')
        if key.get('ease', 'inout') not in EASES:
            raise ValueError(f'{where}: key {i} ease must be linear or inout')
        end = at
        if kinds[0] == 'pose':
            pose = key['pose']
            if not isinstance(pose, dict) or not pose:
                raise ValueError(f'{where}: key {i} pose must be a non-empty object')
            for ident, value in pose.items():
                if ident not in table:
                    raise ValueError(f'{where}: unknown joint {ident!r}')
                low, high = limits(table[ident])
                if not _number(value) or not low <= value <= high:
                    raise ValueError(f'{where}: {ident}={value!r} outside {low:g}..{high:g}')
        elif kinds[0] == 'home':
            if key['home'] is not True:
                raise ValueError(f'{where}: key {i} home must be true')
        else:
            hold = key['hold']
            if not _number(hold) or hold <= 0:
                raise ValueError(f'{where}: key {i} hold must be > 0 ms')
            end = at + hold
        if end > duration:
            raise ValueError(f'{where}: key {i} ends after duration_ms')
        earliest = end
    if not any('pose' in k for k in keys):
        raise ValueError(f'{where}: needs at least one pose key')
    speak = motion.get('speak', [])
    if not isinstance(speak, list):
        raise ValueError(f'{where}: speak must be a list')
    for i, cue in enumerate(speak):
        if not isinstance(cue, dict) or not _number(cue.get('at')) or not 0 <= cue['at'] <= duration:
            raise ValueError(f'{where}: speak cue {i} needs "at" within the motion')
        if not isinstance(cue.get('text'), str) or not cue['text'].strip():
            raise ValueError(f'{where}: speak cue {i} needs text')
        if cue.get('lang', 'en') not in LANGS:
            raise ValueError(f'{where}: speak cue {i} lang must be en or ta')
    return motion


def load_registry(path=REGISTRY_FILE):
    return json.loads(Path(path).read_text(encoding='utf-8'))['joints']


def load_motions(folder=MOTIONS_DIR, joints=None):
    """{name: motion} for every motions/*.json, each validated (ValueError names the bad file)."""
    joints = load_registry() if joints is None else joints
    table = joint_table(joints)
    motions = {}
    for path in sorted(Path(folder).glob('*.json')):
        try:
            motion = json.loads(path.read_text(encoding='utf-8'))
            validate_motion(motion, table)
        except ValueError as exc:
            raise ValueError(f'{path.name}: {exc}') from exc
        if motion['name'] in motions:
            raise ValueError(f'{path.name}: duplicate motion name {motion["name"]!r}')
        motions[motion['name']] = motion
    return motions


def motion_joints(motion):
    seen = []
    for key in motion['keys']:
        for ident in key.get('pose', {}):
            if ident not in seen:
                seen.append(ident)
    return seen


def compile_tracks(motion, table):
    """Per-joint [(t_ms, value|None, ease)] where None = the joint's start position."""
    idents = motion_joints(motion)
    tracks = {j: [(0.0, None, 'linear')] for j in idents}
    for key in motion['keys']:
        at, ease = float(key['at']), key.get('ease', 'inout')
        if 'hold' in key:
            for j in idents:
                tracks[j].append((at + key['hold'], tracks[j][-1][1], 'linear'))
            continue
        for j in idents:
            if 'home' in key:
                value = home_of(table[j])
            elif j in key['pose']:
                value = float(key['pose'][j])
            else:
                tracks[j].append((at, tracks[j][-1][1], 'linear'))
                continue
            tracks[j].append((at, value, ease))
    return tracks


def _smoothstep(u):
    return u * u * (3 - 2 * u)


def sample(track, t_ms, start):
    """Timeline value of one joint at t_ms."""
    value = lambda v: start if v is None else v
    if t_ms <= track[0][0]:
        return value(track[0][1])
    for (t0, v0, _), (t1, v1, ease) in zip(track, track[1:]):
        if t_ms <= t1:
            a, b = value(v0), value(v1)
            if t1 <= t0:
                return b
            u = (t_ms - t0) / (t1 - t0)
            return a + (b - a) * (_smoothstep(u) if ease == 'inout' else u)
    return value(track[-1][1])


def empty_frame(done=True):
    return dict(body={}, hands={}, head={}, speak=[], done=done, skipped=[])


class MotionPlayer:
    """Plays one motion at a time. Time is passed in (seconds); output is registry units per tick."""

    def __init__(self, joints):
        self.table = joint_table(joints)
        self._reset()
        self._abort = False

    def _reset(self):
        self.motion, self.tracks, self.current = None, {}, {}
        self.skipped, self.spoken = set(), set()
        self.speed, self.start, self.t_ms = 1.0, 0.0, 0.0
        self.returning = False

    def play(self, motion, speed=1.0, now=0.0, start_pose=None):
        """start_pose: {joint_id: value} live positions. None = robot at home. A joint missing from a given
        start_pose has an unknown position and is skipped."""
        validate_motion(motion, self.table)
        if not _number(speed):
            raise ValueError('Speed must be a number')
        self._reset()
        self._abort = False
        self.motion, self.tracks = motion, compile_tracks(motion, self.table)
        self.speed = min(SPEED_MAX, max(SPEED_MIN, float(speed)))
        self.start = float(now)
        for ident in self.tracks:
            joint = self.table[ident]
            if start_pose is None:
                self.current[ident] = home_of(joint)
            elif _number(start_pose.get(ident)):
                low, high = limits(joint)
                self.current[ident] = min(high, max(low, float(start_pose[ident])))
        self.origin = dict(self.current)
        return self.state()

    def stop(self):
        """Abort: the next frame is empty with done=True."""
        if self.motion is not None:
            self._abort = True
        self._reset()

    @property
    def active(self):
        return self.motion is not None

    def tick(self, now, available):
        if self._abort or self.motion is None:
            self._abort = False
            return empty_frame()
        available = set(available or ())
        self.t_ms = max(0.0, round((float(now) - self.start) * 1000.0 * self.speed, 6))
        frame, settled = empty_frame(done=False), True
        for ident, track in self.tracks.items():
            if ident in self.skipped:
                continue
            if ident not in available or ident not in self.current:
                self.skipped.add(ident)
                frame['skipped'].append(ident)
                continue
            joint = self.table[ident]
            unit, (low, high) = joint['unit'], limits(joint)
            target = home_of(joint) if self.returning else sample(track, self.t_ms, self.origin[ident])
            final = home_of(joint) if self.returning else sample(track, math.inf, self.origin[ident])
            step = MAX_STEP[unit] * self.speed
            cur = self.current[ident]
            cur += max(-step, min(step, target - cur))
            cur = min(high, max(low, cur))
            self.current[ident] = cur
            if abs(cur - final) > 1e-6:
                settled = False
            digits = ROUNDING[unit]
            frame[UNIT_FRAME[unit]][ident] = int(round(cur)) if digits == 0 else round(cur, digits)
        for i, cue in enumerate(self.motion.get('speak', [])):
            if i not in self.spoken and cue['at'] <= self.t_ms:
                self.spoken.add(i)
                frame['speak'].append((cue['text'], cue.get('lang', 'en')))
        if self.t_ms >= self.motion['duration_ms'] and settled:
            if self.returning:
                frame['done'] = True
                self._reset()
            else:
                self.returning = True
        return frame

    def state(self):
        if self.motion is None:
            return dict(active=False, name=None, t_ms=0, progress=0.0)
        return dict(active=True, name=self.motion['name'], t_ms=round(self.t_ms),
                    progress=round(min(1.0, self.t_ms / self.motion['duration_ms']), 3))
