"""Mega mapping and shared-port protocol checks; no hardware access."""
import json
import re
import unittest
from pathlib import Path

from arm_desktop import IDENTITY_MEGA, IDENTITIES, command, acknowledgement
from hands_link import MegaHandsLink

ROOT = Path(__file__).parent


class FakeBodyLink:
    firmware = 'MEGA'
    connection_state = 'connected'

    def __init__(self):
        self.actions = []

    def send(self, action):
        self.actions.append(action)


class MegaTests(unittest.TestCase):
    def test_v4_profile_and_face_motion_protocol(self):
        self.assertTrue(IDENTITY_MEGA.endswith(',V4'))
        profile = dict(type='PROFILE_HAND', index=6, min=10, max=120, home=15)
        self.assertEqual(command(profile), 'PROFILE_HAND,6,10,120,15')
        self.assertEqual(acknowledgement(profile), 'PROFILE_OK,HAND,6')
        self.assertEqual(command(dict(type='FACE_MOTION')), 'FACE_MOTION')
        self.assertEqual(command(dict(type='HAND_MOTION')), 'HAND_MOTION')

    def test_one_board_identity_and_hand_protocol(self):
        self.assertEqual(IDENTITIES[IDENTITY_MEGA], 'MEGA')
        body = FakeBodyLink()
        hands = MegaHandsLink(body, 'COM8')
        self.assertTrue(hands.ready)
        pose = dict(zip(('thumb', 'index', 'middle', 'ring', 'pinky', 'wrist'),
                        (30, 40, 50, 60, 70, 80)))
        self.assertTrue(hands.pose2(pose, pose))
        action = body.actions[-1]
        self.assertEqual(action['type'], 'HANDS')
        self.assertEqual(action['values'], [30, 40, 50, 60, 70, 80]*2)
        self.assertEqual(acknowledgement(action), 'HANDS_OK')
        self.assertEqual(command(action), 'HANDS,' + ','.join(map(str, action['values'])))
        hands.disconnect()
        self.assertEqual(body.actions[-1], {'type': 'HANDS_OFF'})
        self.assertFalse(hands.ready)

    def test_all_24_physical_pins_match_confirmed_map(self):
        data = json.loads((ROOT/'mega_pinmap.json').read_text())
        firmware = (ROOT/'mega_all_controller/mega_all_controller.ino').read_text()
        expected_body = [40,36,38,34,32,28,30,26,22,24,44,42]
        expected_hands = list(range(23, 46, 2))
        self.assertEqual(list(data['bodyProtocolPinsToPhysical'].values()), expected_body)
        self.assertEqual([p['pin'] for p in data['connections'] if p['pin'] % 2], expected_hands)
        self.assertEqual(len({p['pin'] for p in data['connections']}), 24)
        self.assertIn('constexpr uint8_t PINS[COUNT] = {' + ', '.join(map(str, expected_body)) + '};', firmware)
        self.assertIn('constexpr uint8_t HAND_PINS[12] = {' + ','.join(map(str, expected_hands)) + '};', firmware)


if __name__ == '__main__':
    unittest.main()
