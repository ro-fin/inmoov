"""Synthetic poses -> body joint targets. Run: .venv\\Scripts\\python.exe -m unittest test_body_map"""
import unittest
from types import SimpleNamespace as P

from perception import body_map as bm

# Mirrored frame (the controller default): the person's right arm is on the image right and the
# model labels it "left" (landmarks 11/13/15/23).
BASE = {bm.L_SHOULDER: (0.18, -0.5, 0.0), bm.R_SHOULDER: (-0.18, -0.5, 0.0),
        bm.L_HIP: (0.1, 0.0, 0.0), bm.R_HIP: (-0.1, 0.0, 0.0),
        bm.L_ELBOW: (0.2, -0.2, 0.0), bm.R_ELBOW: (-0.2, -0.2, 0.0),
        bm.L_WRIST: (0.2, 0.05, 0.0), bm.R_WRIST: (-0.2, 0.05, 0.0)}

JOINTS = [dict(id='rightShoulder', unit='deg', angleRange=[0.0, 270.0], home=135.0),
          dict(id='rightOmoplate', unit='deg', angleRange=[0.0, 270.0], home=135.0),
          dict(id='rightBicep', unit='deg', angleRange=[0.0, 270.0], home=135.0),
          dict(id='leftShoulder', unit='deg', angleRange=[80.0, 183.0], home=152.0),
          dict(id='leftBicep', unit='deg', angleRange=[68.0, 149.0], home=149.0),
          dict(id='waist', unit='deg', angleRange=[0.0, 180.0], home=90.0)]


def pose(changes=None):
    points = dict(BASE)
    points.update(changes or {})
    return [P(x=points[i][0], y=points[i][1], z=points[i][2], visibility=1.0) if i in points
            else P(x=0, y=0, z=0, visibility=0.0) for i in range(33)]


class BodyMapTests(unittest.TestCase):
    def features(self, world, mirrored=True):
        return bm.human_features(world, mirrored=mirrored)

    def test_relaxed_person_maps_to_home(self):
        f = self.features(pose())
        for key in ('shoulder_right', 'omoplate_right', 'bicep_right', 'shoulder_left', 'bicep_left'):
            self.assertLess(abs(f[key]), 10, key)
        targets = bm.joint_targets(f, JOINTS)
        self.assertAlmostEqual(targets['leftBicep'], 149.0, delta=6)
        self.assertAlmostEqual(targets['rightShoulder'], 135.0, delta=10)

    def test_arm_raised_forward(self):
        f = self.features(pose({bm.L_ELBOW: (0.18, -0.5, -0.3), bm.L_WRIST: (0.18, -0.5, -0.55)}))
        self.assertAlmostEqual(f['shoulder_right'], 90, delta=3)
        self.assertNotIn('rotate_right', f)            # straight elbow: rotation not observable
        target = bm.joint_targets(f, JOINTS)['rightShoulder']
        self.assertAlmostEqual(target, 135 - 0.6 * 135, delta=3)   # 90/150 of the way to the min end

    def test_elbow_bent_ninety(self):
        f = self.features(pose({bm.L_WRIST: (0.2, -0.2, -0.25)}))
        self.assertAlmostEqual(f['bicep_right'], 90, delta=3)
        self.assertAlmostEqual(f['rotate_right'], 0, delta=5)    # forearm pointing forward = neutral rotation

    def test_forearm_across_the_body_is_inward_rotation(self):
        f = self.features(pose({bm.L_WRIST: (-0.05, -0.2, -0.02)}))
        self.assertGreater(f['rotate_right'], 60)

    def test_arm_out_sideways(self):
        f = self.features(pose({bm.L_ELBOW: (0.48, -0.5, 0.0), bm.L_WRIST: (0.75, -0.5, 0.0)}))
        self.assertAlmostEqual(f['omoplate_right'], 90, delta=3)
        self.assertNotIn('shoulder_right', f)

    def test_unmirrored_frame_uses_the_other_labels(self):
        raised = pose({bm.R_ELBOW: (-0.18, -0.5, -0.3)})
        self.assertAlmostEqual(self.features(raised, mirrored=False)['shoulder_right'], 90, delta=3)
        self.assertAlmostEqual(self.features(raised, mirrored=True)['shoulder_left'], 90, delta=3)

    def test_targets_never_leave_the_calibrated_range(self):
        f = dict(shoulder_left=400.0, bicep_left=500.0, waist=-200.0)
        t = bm.joint_targets(f, JOINTS)
        self.assertEqual(t['leftShoulder'], 80.0)
        self.assertEqual(t['leftBicep'], 68.0)
        self.assertIn(t['waist'], (0.0, 180.0))

    def test_hidden_shoulders_give_nothing(self):
        world = pose()
        world[bm.L_SHOULDER].visibility = 0.1
        self.assertEqual(self.features(world), {})

    def test_override_reverses_a_joint(self):
        f = dict(shoulder_right=150.0)
        self.assertEqual(bm.joint_targets(f, JOINTS)['rightShoulder'], 0.0)
        self.assertEqual(bm.joint_targets(f, JOINTS, {'rightShoulder': 'reverse'})['rightShoulder'], 270.0)

    def test_saved_mirrored_right_arm_moves_away_from_home_like_the_left(self):
        import json
        from pathlib import Path
        data = json.loads((Path(__file__).resolve().parent.parent/'arm_desktop_session.json').read_text())
        names = ('Omoplate','Rotate','Shoulder','Bicep')
        joints = [dict(id=('left' if i<4 else 'right')+names[i%4],unit='deg',
                       angleRange=[(p['minUs']-500)*270/2000,(p['maxUs']-500)*270/2000],
                       home=(p['restUs']-500)*270/2000,reversed=p['reversed'])
                  for i,p in enumerate(data['servos'][:8])]
        for ratio in (0.0,0.25,0.5,0.75,1.0):
            features = {f'{feature}_{side}':full*ratio for side in ('left','right')
                        for feature,full in (('omoplate',90),('rotate',90),('shoulder',150),('bicep',140))}
            targets = bm.joint_targets(features,joints)
            for suffix in names:
                self.assertAlmostEqual(targets['left'+suffix]+targets['right'+suffix],270,delta=0.011)
            if ratio:
                self.assertLess(targets['leftBicep'],joints[3]['home'])
                self.assertGreater(targets['rightBicep'],joints[7]['home'])


if __name__ == '__main__':
    unittest.main()
