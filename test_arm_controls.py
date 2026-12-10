"""Saved arm ranges retain homes while sharing the original InMoov command scale."""
import json
import unittest
from pathlib import Path

from arm_controls import control_profile
import robot_registry


class ArmControlTests(unittest.TestCase):
    def test_saved_paired_arms_are_mirrored_without_changing_measured_limits(self):
        path = Path(__file__).parent / 'arm_desktop_session.json'
        original = path.read_bytes()
        profiles = json.loads(original)['servos']
        for left, right in zip(profiles[:4], profiles[4:8]):
            a, b = control_profile(left), control_profile(right)
            self.assertEqual((a['min'], a['home'], a['max']), (b['min'], b['home'], b['max']))
            self.assertEqual(a['direction'], -b['direction'])
            self.assertEqual(a['homeUs'] + b['homeUs'], 3000)
            self.assertEqual(a['minUs'] + b['maxUs'], 3000)
            self.assertEqual(a['maxUs'] + b['minUs'], 3000)
        self.assertEqual(original, path.read_bytes())

    def test_registry_exposes_inmoov_scales_only_for_arm_joints(self):
        joints = robot_registry.build()['joints']
        arms = [j for j in joints if j.get('armControl')]
        self.assertEqual(len(arms), 8)
        expected = {'Omoplate':(10,10,80), 'Rotate':(40,90,180),
                    'Shoulder':(0,30,180), 'Bicep':(0,0,90)}
        for joint in arms:
            lo, home, hi = next(v for suffix,v in expected.items() if joint['id'].endswith(suffix))
            self.assertEqual((joint['armControl']['min'],joint['armControl']['home'],joint['armControl']['max']),
                             (lo,home,hi))
            self.assertEqual(joint['pulseRange'], [joint['armControl']['minUs'],joint['armControl']['maxUs']])
            self.assertEqual(joint['homeUs'], joint['armControl']['homeUs'])


if __name__ == '__main__':
    unittest.main()
