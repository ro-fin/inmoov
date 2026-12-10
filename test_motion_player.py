import json
import unittest
from pathlib import Path

import motion_player as mp
import robot_registry
from standalone_motion.hi_loop import PINS, poses

ROOT = Path(__file__).resolve().parent
SAFETY = json.loads((ROOT/'standalone_motion'/'left_arm_safety.json').read_text(encoding='utf-8'))
LEFT_PINS = dict(zip(('leftOmoplate', 'leftRotate', 'leftShoulder', 'leftBicep'), PINS))
RIGHT_ARM = ('rightOmoplate', 'rightRotate', 'rightShoulder', 'rightBicep')

JOINTS = [
    dict(id='elbow', board='body', unit='deg', angleRange=[150, 50], home=100),
    dict(id='finger', board='hands', unit='closure', range=[0, 160], travel=[10, 150], home=10),
    dict(id='lid', board='head', unit='pos', home=0.0),
]
ALL = {'elbow', 'finger', 'lid', 'neck', 'rothead'}


def motion(keys, duration=2000, **extra):
    return dict(name='t', description='', duration_ms=duration, keys=keys, **extra)


def run(player, available=ALL, start=0.0, until=5.0, dt=0.05):
    frames, t = [], start + dt
    while t <= until + 1e-9:
        frames.append(player.tick(round(t, 4), available))
        if frames[-1]['done']:
            break
        t += dt
    return frames


def deg_to_us(deg):
    return round(500 + deg * 2000 / 270)


class ValidationTest(unittest.TestCase):
    def bad(self, m, text):
        with self.assertRaisesRegex(ValueError, text):
            mp.validate_motion(m, JOINTS)

    def test_rejects_bad_motions(self):
        self.bad(motion([dict(at=100, pose={'ghost': 1})]), 'unknown joint')
        self.bad(motion([dict(at=100, pose={'elbow': 151})]), 'outside')
        self.bad(motion([dict(at=100, pose={'elbow': 49})]), 'outside')
        self.bad(motion([dict(at=100, pose={'finger': 5})]), 'outside')     # below travel, inside range
        self.bad(motion([dict(at=100, pose={'lid': 1.2})]), 'outside')
        self.bad(motion([dict(at=100, pose={'lid': float('nan')})]), 'outside')
        self.bad(motion([dict(at=500, pose={'lid': .5}), dict(at=400, pose={'lid': .2})]), 'monotonic')
        self.bad(motion([dict(at=100, pose={'lid': .5}), dict(at=100, hold=500), dict(at=300, home=True)]), 'monotonic')
        self.bad(motion([dict(at=100, pose={'lid': .5})], duration=120001), 'duration')
        self.bad(motion([dict(at=3000, pose={'lid': .5})]), 'after duration')
        self.bad(motion([dict(at=100, pose={'lid': .5}, ease='bounce')]), 'ease')
        self.bad(motion([dict(at=100, pose={'lid': .5}, home=True)]), 'exactly one')
        self.bad(motion([dict(at=100, home=True)]), 'pose key')
        self.bad(motion([dict(at=100, pose={'neck': 10})]), 'outside')
        self.bad(motion([dict(at=100, pose={'lid': .5})], speak=[dict(at=0, text='hi', lang='fr')]), 'lang')

    def test_accepts_future_and_sorted_ranges(self):
        mp.validate_motion(motion([dict(at=100, pose={'elbow': 50, 'neck': 20, 'rothead': 150}),
                                   dict(at=200, hold=100), dict(at=300, home=True)],
                                  speak=[dict(at=0, text='Vanakkam', lang='ta')]), JOINTS)


class PlayerTest(unittest.TestCase):
    def setUp(self):
        self.player = mp.MotionPlayer(JOINTS)

    def test_linear_and_inout_interpolation(self):
        self.player.play(motion([dict(at=1000, pose={'lid': 0.5}, ease='linear')]), now=0.0)
        frames = run(self.player, until=0.5)
        self.assertAlmostEqual(frames[9]['head']['lid'], 0.25, places=3)
        self.player.play(motion([dict(at=1000, pose={'lid': 0.5}, ease='inout')]), now=0.0)
        frames = run(self.player, until=0.25)
        self.assertAlmostEqual(frames[4]['head']['lid'], 0.5 * 0.15625, places=3)

    def test_per_tick_step_clamp_scaled_by_speed(self):
        for speed, step in ((1.0, 2.0), (0.5, 1.0)):
            self.player.play(motion([dict(at=50, pose={'elbow': 150, 'finger': 150, 'lid': 1.0})], duration=50),
                             speed=speed, now=0.0)
            frames = run(self.player, until=20)
            values = [100] + [f['body']['elbow'] for f in frames]
            self.assertTrue(all(abs(b - a) <= step + 1e-9 for a, b in zip(values, values[1:])))
            self.assertEqual(values[1], 100 + step)
            self.assertEqual(frames[-1]['body']['elbow'], 100)
            self.assertTrue(frames[-1]['done'])
            self.assertIn(150, values)
            fingers = [10] + [f['hands']['finger'] for f in frames]
            self.assertTrue(all(abs(b - a) <= 8 * speed + 0.5 for a, b in zip(fingers, fingers[1:])))
            lids = [0] + [f['head']['lid'] for f in frames]
            self.assertTrue(all(abs(b - a) <= 0.08 * speed + 1e-3 for a, b in zip(lids, lids[1:])))

    def test_skipped_joints_reported_once_and_never_sent(self):
        self.player.play(motion([dict(at=500, pose={'elbow': 110, 'neck': 80})]), now=0.0)
        frames = run(self.player, available={'elbow'})
        self.assertEqual(frames[0]['skipped'], ['neck'])
        self.assertTrue(all(f['skipped'] == [] for f in frames[1:]))
        self.assertTrue(all('neck' not in f['body'] for f in frames))
        self.assertTrue(frames[-1]['done'])

    def test_unknown_start_position_is_skipped(self):
        self.player.play(motion([dict(at=500, pose={'elbow': 110, 'lid': .3})]), now=0.0, start_pose={'elbow': 100})
        frame = self.player.tick(0.05, ALL)
        self.assertEqual(frame['skipped'], ['lid'])
        self.assertIn('elbow', frame['body'])

    def test_home_key_returns_to_registry_home(self):
        self.player.play(motion([dict(at=500, pose={'elbow': 120, 'finger': 100}), dict(at=1500, home=True)]),
                         now=0.0, start_pose={'elbow': 60, 'finger': 140})
        frames = run(self.player)
        self.assertTrue(60 < frames[0]['body']['elbow'] <= 62)
        self.assertEqual((frames[-1]['body']['elbow'], frames[-1]['hands']['finger']), (100, 10))
        self.assertTrue(frames[-1]['done'])

    def test_hold_keeps_pose(self):
        self.player.play(motion([dict(at=200, pose={'lid': .2}, ease='linear'), dict(at=200, hold=1000),
                                 dict(at=1400, home=True, ease='linear')]), now=0.0)
        frames = run(self.player)
        self.assertEqual(frames[11]['head']['lid'], 0.2)   # t = 600 ms
        self.assertEqual(frames[23]['head']['lid'], 0.2)   # t = 1200 ms
        self.assertEqual(frames[-1]['head']['lid'], 0.0)

    def test_speed_clamped_and_slows_time(self):
        m = motion([dict(at=1000, pose={'lid': .1}, ease='linear')])
        self.player.play(m, speed=5, now=0.0)
        self.assertEqual(self.player.speed, 1.0)
        self.player.play(m, speed=0.01, now=0.0)
        self.assertEqual(self.player.speed, 0.2)
        self.player.tick(1.0, ALL)
        self.assertEqual(self.player.state()['t_ms'], 200)
        with self.assertRaises(ValueError):
            self.player.play(m, speed=float('nan'))

    def test_stop_gives_empty_done_frame(self):
        self.player.play(motion([dict(at=1000, pose={'elbow': 120})]), now=0.0)
        self.player.tick(0.05, ALL)
        self.player.stop()
        self.assertEqual(self.player.tick(0.1, ALL), mp.empty_frame())
        self.assertFalse(self.player.state()['active'])

    def test_speak_cues_once_and_state(self):
        self.player.play(motion([dict(at=1000, pose={'lid': .1})],
                                speak=[dict(at=100, text='Vanakkam', lang='ta')]), now=10.0)
        self.assertEqual(self.player.tick(10.05, ALL)['speak'], [])
        self.assertEqual(self.player.tick(10.1, ALL)['speak'], [('Vanakkam', 'ta')])
        self.assertEqual(self.player.tick(10.15, ALL)['speak'], [])
        self.assertEqual(self.player.state(), dict(active=True, name='t', t_ms=150, progress=0.075))

    def test_deterministic(self):
        m = motion([dict(at=300, pose={'elbow': 140, 'lid': .7}), dict(at=900, home=True)])
        outputs = []
        for _ in range(2):
            self.player.play(m, now=0.0)
            outputs.append(run(self.player))
        self.assertEqual(outputs[0], outputs[1])


class ShippedMotionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.joints = robot_registry.build()['joints']
        cls.table = mp.joint_table(cls.joints)
        cls.motions = mp.load_motions(ROOT/'motions', cls.joints)

    def test_library_complete_and_valid(self):
        expected = {'hi', 'stop_sign', 'go_left', 'vanakkam', 'wave_right', 'nod', 'look_left', 'look_right',
                    'idle_breath', 'listen', 'smile', 'sad', 'surprised', 'open_hands', 'fist'}
        self.assertTrue(expected <= set(self.motions))
        for path in (ROOT/'motions').glob('*.json'):
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['name'], path.stem)

    def test_left_arm_conversion_is_exact_and_inside_lock(self):
        safety = {j['pin']: j for j in SAFETY['joints']}
        for name, gesture in (('hi', 'hi'), ('stop_sign', 'stop'), ('go_left', 'left')):
            _, _, a, b = poses(SAFETY, gesture)
            pose_keys = [k['pose'] for k in self.motions[name]['keys'] if 'pose' in k]
            expected = [a, b, a, b, a] if gesture == 'hi' else [a]
            self.assertEqual([tuple(deg_to_us(p[j]) for j in LEFT_PINS) for p in pose_keys], expected)
            for pose in pose_keys:
                for ident, value in pose.items():
                    us = deg_to_us(value)
                    joint = safety[LEFT_PINS[ident]]
                    self.assertTrue(joint['min_us'] <= us <= joint['max_us'], (name, ident, us))

    def test_every_value_inside_safe_bands(self):
        safety = {j['pin']: j for j in SAFETY['joints']}
        for name, m in self.motions.items():
            for key in m['keys']:
                for ident, value in key.get('pose', {}).items():
                    joint = self.table[ident]
                    if ident in LEFT_PINS:
                        s = safety[LEFT_PINS[ident]]
                        self.assertTrue(s['min_us'] <= deg_to_us(value) <= s['max_us'], (name, ident))
                    elif ident in RIGHT_ARM:
                        # Right arm = mirror of the tested left arm (3000 - us): inside its mirrored limits.
                        low, high = mp.limits(joint)
                        self.assertTrue(low <= value <= high, (name, ident, value))
                    elif joint['board'] == 'body' and not joint.get('future'):
                        self.assertLessEqual(abs(value - joint['home']), 20, (name, ident))

    def test_hi_plays_bounded_and_ends_home(self):
        player = mp.MotionPlayer(self.joints)
        available = {j['id'] for j in self.joints}
        player.play(self.motions['hi'], now=0.0)
        homes = {j: self.table[j]['home'] for j in LEFT_PINS}
        last, t = dict(homes), 0.0
        while True:
            t += 0.05
            frame = player.tick(t, available)
            for ident, value in frame['body'].items():
                self.assertLessEqual(abs(value - last[ident]), 2.1 + 1e-9)
                last[ident] = value
            if frame['done']:
                break
            self.assertLess(t, 30)
        self.assertEqual(last, homes)

    def test_open_hands_returns_all_fingers_home(self):
        player = mp.MotionPlayer(self.joints)
        player.play(self.motions['open_hands'], now=0.0)
        available = {j['id'] for j in self.joints}
        for tick in range(1, 601):
            frame = player.tick(tick * 0.05, available)
            if frame['done']:
                break
        self.assertTrue(frame['done'])
        for ident in mp.motion_joints(self.motions['open_hands']):
            self.assertEqual(frame['hands'][ident], round(self.table[ident]['home']))

    def test_neck_motion_skips_without_neck(self):
        player = mp.MotionPlayer(self.joints)
        player.play(self.motions['nod'], now=0.0)
        frame = player.tick(0.05, {j['id'] for j in self.joints} - {'neck'})
        self.assertEqual((frame['skipped'], frame['body']), (['neck'], {}))


if __name__ == '__main__':
    unittest.main()
