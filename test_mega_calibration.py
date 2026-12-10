import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
import tkinter as tk

import mega_calibration as cal
import robot_registry
from arm_desktop import acknowledgement, command
from hands_link import MegaHandsLink
from mega_face_link import MegaFaceLink
from twin_server import Studio


class MegaCalibrationTest(unittest.TestCase):
    def make_studio(self):
        root = tk.Tk(); root.withdraw()
        studio = Studio(root)
        self.addCleanup(lambda: (root.update_idletasks(), root.destroy()))
        self.addCleanup(studio.link.close)
        return studio

    def test_home_only_moves_enabled_body_joints_in_bounded_steps(self):
        studio = self.make_studio()
        studio.ready = True
        studio.enabled[0] = studio.confirmed_enabled[0] = True
        studio.ack[0] = studio.positions[0] = studio.profiles[0]['minUs']
        studio.follow[0] = True
        studio.angle_ranges[0] = [0, 270000]
        studio.action(dict(action='home_position'))
        self.assertEqual(studio.calibration_target, {'body:0': studio.profiles[0]['restUs']})
        self.assertFalse(any(studio.follow))
        self.assertIsNone(studio.angle_ranges[0])
        studio.calibration_tick()
        self.assertEqual(studio.pending, {0: studio.profiles[0]['minUs'] + 20})
        self.assertFalse(any(studio.enabled[1:]))

    def test_home_rejects_released_outputs_unacknowledged_positions_and_profile_sync(self):
        studio = self.make_studio()
        studio.ready = True
        for state in ('released', 'unacknowledged', 'synchronizing'):
            if state == 'unacknowledged':
                studio.enabled[0] = True
            if state == 'synchronizing':
                studio.profile_sync_pending = 1
            with self.subTest(state=state), self.assertRaises(ValueError):
                studio.action(dict(action='home_position'))
        self.assertFalse(studio.calibration_target)
        self.assertTrue(studio.link.commands.empty())

    def test_restore_reads_measured_sources_without_writing_or_enabling_outputs(self):
        studio = self.make_studio()
        original = [dict(p) for p in studio.profiles]
        studio.profiles[4]['restUs'] += 1
        studio.angle_ranges[4] = [0, 270000]
        with patch.object(Path, 'write_text') as write:
            result = studio.action(dict(action='restore_saved_calibration'))
        self.assertEqual(studio.profiles, original)
        self.assertEqual(result, dict(restored=True, joints=40))
        self.assertFalse(any(studio.enabled))
        self.assertTrue(all(value is None for value in studio.angle_ranges))
        self.assertTrue(studio.link.commands.empty())
        write.assert_not_called()

    def test_restore_rejects_active_output(self):
        studio = self.make_studio()
        studio.enabled[0] = True
        with self.assertRaises(ValueError):
            studio.action(dict(action='restore_saved_calibration'))

    def test_home_returns_only_the_active_face_channel_to_its_recorded_rest(self):
        studio = self.make_studio()
        studio.ready = True
        studio.firmware = studio.link.firmware = 'MEGA'
        studio.link.connection_state = 'connected'
        studio.link.channel_supported = True
        studio.face_link = MegaFaceLink(studio.link)
        studio.face_link.pca_ready = True
        studio.action(dict(action='cal_channel', board='head', channel=4,
                           operation='enable', confirmedChannel=True))
        studio.link.clear()
        studio.calibration_active['head:4'] = 1500
        studio.action(dict(action='home_position'))
        self.assertEqual(studio.calibration_active, {'head:4': 1367})
        self.assertEqual(studio.face_link.last_pose, {'lidLeftUpper': 0.0})
        queued = studio.link.commands.get_nowait()
        self.assertEqual(queued['type'], 'FACE_POSE')
        self.assertEqual(queued['values'], [-1]*4 + [1367] + [-1]*11)

    def test_invalid_saved_calibration_does_not_replace_live_profiles(self):
        studio = self.make_studio()
        original = [dict(p) for p in studio.profiles]
        with patch.object(Path, 'read_text', return_value='{}'), self.assertRaises(ValueError):
            studio.action(dict(action='restore_saved_calibration'))
        self.assertEqual(studio.profiles, original)
        self.assertTrue(studio.link.commands.empty())

    def test_all_saved_sources_are_present(self):
        joints = robot_registry.build()['joints']
        self.assertEqual({board: sum(j['board'] == board for j in joints)
                          for board in ('body', 'hands', 'head')},
                         {'body': 12, 'hands': 12, 'head': 16})
        self.assertEqual(next(j for j in joints if j['id'] == 'rightThumb')['physicalPin'], 23)
        self.assertEqual(next(j for j in joints if j['id'] == 'leftWrist')['physicalPin'], 45)
        self.assertEqual(next(j for j in joints if j['id'] == 'jaw')['physicalChannel'], 13)

    def test_calibration_can_only_narrow_recorded_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'mega.json'
            cal.save_joint('hands', 23, {'minValue': 2, 'homeValue': 5, 'maxValue': 55}, path)
            cal.save_joint('head', 4, {'aUs': 1370, 'homeUs': 1375, 'bUs': 1500}, path)
            self.assertEqual(cal.hand_profile(23, cal.load(path))['maxValue'], 55)
            self.assertEqual(cal.face_profile(4, cal.load(path))['aUs'], 1370)
            for board, channel, values in (
                ('hands', 23, {'minValue': 0, 'homeValue': 0, 'maxValue': 61}),
                ('head', 4, {'aUs': 1300, 'homeUs': 1367, 'bUs': 1527}),
                ('head', 5, {'aUs': 1453, 'homeUs': 1500, 'bUs': 1623}),
            ):
                with self.assertRaises(ValueError):
                    cal.save_joint(board, channel, values, path)

    def test_individual_channel_protocol(self):
        self.assertEqual(command({'type':'HAND_SET', 'index':0, 'value':5}), 'HAND_SET,0,5')
        self.assertEqual(acknowledgement({'type':'HAND_SET', 'index':0, 'value':5}), 'HAND_OK,0,5')
        self.assertEqual(command({'type':'HAND_OFF', 'index':11}), 'HAND_OFF,11')
        self.assertEqual(command({'type':'FACE_CHANNEL_OFF', 'index':11}), 'FACE_OFF,11')

    def test_studio_single_channel_commands_are_small_and_releasable(self):
        root = tk.Tk(); root.withdraw()
        studio = Studio(root)
        try:
            studio.ready = True
            studio.busy = True
            studio.last_client = time.monotonic()
            studio.firmware = studio.link.firmware = 'MEGA'
            studio.link.connection_state = 'connected'
            studio.link.channel_supported = True
            studio.hands_link = MegaHandsLink(studio.link, 'COM3')
            studio.face_link = MegaFaceLink(studio.link)
            studio.face_link.pca_ready = True
            studio.action(dict(action='cal_channel', board='hands', channel=23, operation='enable'))
            self.assertEqual(studio.calibration_active['hands:23'], 0)
            studio.on_link_event('line', 'HAND_OK,0,0')
            self.assertEqual(studio.calibration_ack['hands:23'], 0)
            studio.action(dict(action='cal_channel', board='hands', channel=23, operation='move', value=5))
            self.assertEqual(studio.calibration_target['hands:23'], 5)
            studio.action(dict(action='cal_channel', board='hands', channel=23, operation='move', value=40))
            self.assertEqual(studio.calibration_target['hands:23'], 40)
            studio.link.clear()
            studio.calibration_tick()
            self.assertEqual(studio.calibration_active['hands:23'], 5)
            self.assertNotIn('hands:23', studio.calibration_ack)
            studio.action(dict(action='cal_channel', board='hands', channel=23, operation='off'))
            self.assertNotIn('hands:23', studio.calibration_active)
            studio.link.clear()
            with self.assertRaises(ValueError):
                studio.action(dict(action='cal_channel', board='head', channel=4, operation='enable'))
            studio.action(dict(action='cal_channel', board='head', channel=4, operation='enable', confirmedChannel=True))
            studio.on_link_event('line', 'FACE_OK')
            self.assertEqual(studio.calibration_ack['head:4'], 1367)
            studio.action(dict(action='cal_channel', board='head', channel=4, operation='move', value=1377))
            studio.link.clear()  # fake serial: acknowledge and drain the preceding command
            studio.action(dict(action='cal_channel', board='head', channel=4, operation='move', value=1500))
            self.assertEqual(studio.calibration_active['head:4'], 1500)
            studio.action(dict(action='cal_channel', board='head', channel=4, operation='off'))
            self.assertNotIn('head:4', studio.calibration_active)
        finally:
            studio.link.close()
            root.destroy()


if __name__ == '__main__':
    unittest.main()
