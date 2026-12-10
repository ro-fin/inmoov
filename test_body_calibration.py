import unittest
import body_calibration
from arm_desktop import defaults


class ConfirmationTests(unittest.TestCase):
    def test_user_confirmation_matches_exact_live_torso_and_waist_settings(self):
        records = body_calibration.load()
        for profile in defaults()[8:10]:
            self.assertTrue(body_calibration.confirmed(profile, records))
            for field in ('minUs','maxUs','restUs','reversed'):
                changed = dict(profile)
                changed[field] = not profile[field] if field == 'reversed' else profile[field]+1
                self.assertFalse(body_calibration.confirmed(changed, records))
        self.assertFalse(body_calibration.confirmed(defaults()[10], records))


if __name__ == '__main__':
    unittest.main()
