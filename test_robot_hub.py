"""Hub behaviour (robot_hub.py): Follow gating, hands link, perception, head, stop paths.
No hardware: the hands board is a fake serial object and the head agent is never contacted."""
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import hands_link
from mega_face_link import MegaFaceLink
from arm_desktop import PINS
from twin_server import Studio


class FakeHandsSerial:
    def __init__(self, banner=('GESTURE_CONTROL_VIA_CAMERA_READY', 'BOARD HANDS')):
        self.lines = [l.encode() + b'\n' for l in banner]
        self.written = []
        self.closed = False

    def readline(self):
        if self.closed:
            raise OSError('closed')
        if self.lines:
            return self.lines.pop(0)
        time.sleep(0.01)
        return b''

    def write(self, data):
        self.written.append(data.decode().strip())

    def close(self):
        self.closed = True


def wait_for(condition, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


class HubTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Studio(self.root)
        self.app.body_confirmations = {}  # Existing cases simulate unconfirmed factory profiles.
        self.app.ready = True
        self.app.busy = True
        self.app.last_client = time.monotonic()
        self.left = PINS.index(4)        # left shoulder: tested, locked limits
        self.right = PINS.index(10)      # torso lean: MyRobotLab default limits = uncalibrated

    def tearDown(self):
        self.app.hands_link.disconnect(quiet=True)
        self.app.link.close()
        if self.app.link.thread:
            self.app.link.thread.join(2)
        self.root.destroy()

    def commands(self):
        out = []
        while not self.app.link.commands.empty():
            out.append(self.app.link.commands.get_nowait())
        return out

    # ----- Follow -----------------------------------------------------------
    def test_follow_refused_for_uncalibrated_joints(self):
        self.assertFalse(self.app.calibrated(self.right))
        with self.assertRaises(ValueError):
            self.app.action(dict(action='follow', index=self.right, on=True))
        self.assertTrue(self.app.calibrated(self.left))
        self.app.action(dict(action='follow', index=self.left, on=True))
        self.assertTrue(self.app.follow[self.left])

    def test_follow_moves_only_enabled_joints_step_limited_within_limits(self):
        profile = self.app.profiles[self.left]
        self.app.action(dict(action='follow', index=self.left, on=True))
        self.app.action(dict(action='camera', joints=dict(leftShoulder=80.0)))   # far from home (152 deg)
        self.app.follow_tick(time.monotonic())
        self.assertNotIn(self.left, self.app.pending, 'a released joint must never follow')
        self.app.enabled[self.left] = True
        self.app.positions[self.left] = profile['restUs']
        self.app.follow_tick(time.monotonic())
        us = self.app.pending[self.left]
        self.assertLess(us, profile['restUs'])
        self.assertLessEqual(profile['restUs'] - us, 15, 'one tick moves at most ~2 command degrees')
        self.assertGreaterEqual(us, profile['minUs'])
        for _ in range(400):
            self.app.follow_tick(time.monotonic())
        self.assertEqual(self.app.pending[self.left], max(profile['minUs'], 1093))

    def test_stale_camera_and_emergency_stop_following(self):
        self.app.enabled[self.left] = True
        self.app.action(dict(action='follow', index=self.left, on=True))
        self.app.action(dict(action='camera', joints=dict(leftShoulder=100.0)))
        self.app.camera_at -= 1.0
        self.app.follow_tick(time.monotonic())
        self.assertNotIn(self.left, self.app.pending)
        self.app.action(dict(action='emergency'))
        self.assertFalse(any(self.app.follow))

    def test_snapshot_reports_calibration_and_camera_pulses(self):
        self.app.action(dict(action='camera', joints=dict(leftShoulder=152.0)))
        self.app.sync()
        snap = self.app.snapshot
        self.assertTrue(snap['calibrated'][self.left])
        self.assertFalse(snap['calibrated'][self.right])
        self.assertEqual(snap['cameraUs']['leftShoulder'], 1626)

    # ----- Hands ------------------------------------------------------------
    def mega_hands(self):
        self.app.hands_link.disconnect(quiet=True)
        self.app.link.firmware = 'MEGA'
        self.app.link.connection_state = 'connected'
        self.app.hands_link = hands_link.MegaHandsLink(self.app.link, 'COM3')

    def test_controller_hands_state_is_clamped_for_the_twin(self):
        pose = dict(thumb=99, index=40, middle=200, ring=0, pinky=0, wrist=80)
        self.app.action(dict(action='hands_state', right=pose, left=None, board=dict(port='COM6')))
        self.app.sync()
        hands = self.app.snapshot['hands']
        self.assertEqual((hands['right']['thumb'], hands['right']['middle']), (60, 160))
        self.assertFalse(hands['stale'])
        with self.assertRaises(ValueError):
            self.app.action(dict(action='hands_state', right=dict(thumb=1)))
        self.assertEqual(self.commands(), [], 'reporting hands must not touch the body board')

    def test_hub_hands_use_the_shared_mega_and_stop_releases_outputs(self):
        self.mega_hands()
        self.app.action(dict(action='hands_connect'))
        self.assertTrue(self.app.hands_link.ready)
        open_hand = dict(thumb=0, index=0, middle=0, ring=0, pinky=0, wrist=80)
        self.app.action(dict(action='hands_pose', right=dict(open_hand, index=160), left=open_hand))
        self.app.hands_last_send = 0
        self.app.hands_tick(time.monotonic())
        self.assertIn({'type':'HANDS','values':[0,160,0,0,0,80,0,0,0,0,0,80]}, self.commands())
        self.app.action(dict(action='stop_all'))
        self.assertTrue(self.app.link.urgent_off.is_set())
        self.assertIsNone(self.app.hands_target)
        self.assertTrue(self.app.hands_link.ready, 'STOP must not strand the shared Mega hand link')

    def test_open_hands_uses_saved_home_and_refuses_offline_link(self):
        with self.assertRaisesRegex(ValueError, 'not ready'):
            self.app.action(dict(action='hands_home'))
        self.mega_hands()
        joints = self.app.joint_index()
        joints['rightThumb'] = dict(joints['rightThumb'], home=12)
        joints['leftThumb'] = dict(joints['leftThumb'], home=9)
        with patch.object(self.app, 'joint_index', return_value=joints):
            result = self.app.action(dict(action='hands_home'))
        self.assertEqual(result['state'], 'home_queued')
        self.assertEqual(self.commands()[-1]['values'], [12, 0, 0, 0, 0, 80, 9, 0, 0, 0, 0, 80])

    def test_hands_link_rejects_a_board_that_is_not_the_hands(self):
        link = hands_link.HandsLink(lambda *a: None, opener=lambda n: FakeHandsSerial(('BOOT,ARMS,V9',)),
                                    ports=lambda: ['COM3'])
        link_handshake = link._handshake
        link._handshake = lambda dev: (setattr(hands_link, 'HANDSHAKE_SECONDS', 0.2), link_handshake(dev))[1]
        try:
            link.connect('auto')
            self.assertTrue(wait_for(lambda: link.state == 'error'))
        finally:
            hands_link.HANDSHAKE_SECONDS = 5.0

    def test_hands_pose_needs_the_hub_link(self):
        with self.assertRaises(ValueError):
            self.app.action(dict(action='hands_pose', right={}, left={}))

    # ----- Perception, head, autonomy ----------------------------------------
    def test_perception_validation(self):
        self.app.action(dict(action='perception', kind='people', count=1, nearest=dict(x=0.4, y=0.5, distance_m=1.5)))
        self.app.action(dict(action='perception', kind='appeared'))
        self.app.sync()
        self.assertEqual(self.app.snapshot['perception']['people']['count'], 1)
        for bad in (dict(kind='people', count=-1), dict(kind='people', count=1, nearest=dict(x='a')), dict(kind='boom')):
            with self.assertRaises(ValueError):
                self.app.action(dict(action='perception', **bad))

    def test_head_commands_need_the_head_agent(self):
        for body in (dict(action='head_speak', text='hello'), dict(action='head_action', name='blink'),
                     dict(action='head_pose', joints=dict(jaw=0.5))):
            with self.assertRaises(ValueError):
                self.app.action(body)

    def test_stop_word_from_iris_is_an_emergency(self):
        self.app.enabled[self.left] = True
        self.app.action(dict(action='follow', index=self.left, on=True))
        self.app.hub_events.append(('head', 'voice', dict(kind='user_said', text='Robot, stop!')))
        self.app.drain_hub_events()
        self.assertFalse(any(self.app.follow))
        self.assertFalse(any(self.app.enabled))

    def test_autonomy_is_off_at_start(self):
        self.app.sync()
        self.assertFalse(self.app.snapshot['autonomy']['on'])

    def test_preview_autonomy_animates_torso_without_moving_enabled_hardware(self):
        self.app.enabled[self.left] = True
        self.app.action(dict(action='autonomy', on=True, previewOnly=True))
        self.run_ticks(3)
        self.assertTrue(self.app.motion_pose)
        self.assertIn('waist', self.app.motion_pose)
        self.assertTrue(self.app.player_preview_only)
        self.assertFalse(self.app.player_hw)
        self.assertFalse(self.app.pending)
        self.assertEqual(self.commands(), [])

    def test_confirmed_torso_autonomy_only_moves_the_two_enabled_outputs(self):
        import body_calibration
        self.app.body_confirmations = body_calibration.load()
        self.assertTrue(self.app.calibrated(8))
        self.assertTrue(self.app.calibrated(9))
        self.assertFalse(self.app.calibrated(10))
        for i in (8,9):
            self.app.enabled[i] = self.app.confirmed_enabled[i] = True
            self.app.positions[i] = self.app.ack[i] = self.app.profiles[i]['restUs']
        self.app.action(dict(action='autonomy', on=True, previewOnly=False))
        t = time.monotonic()
        saw = set()
        for k in range(120):
            self.app.motion_tick(t+k*0.05)
            for i,value in self.app.pending.items():
                saw.add(i)
                self.assertIn(i,(8,9))
                self.assertLessEqual(abs(value-self.app.profiles[i]['restUs']),63)
        self.assertEqual(saw,{8,9})
        self.app.action(dict(action='stop_all'))
        self.assertFalse(self.app.autonomy)
        self.assertFalse(self.app.pending)

    # ----- Motions and autonomy (steps 8, 9) -----------------------------------
    def run_ticks(self, seconds, step=0.05):
        t = time.monotonic()
        for k in range(int(seconds / step)):
            self.app.motion_tick(t + k * step)
            self.app.behavior_tick(t + k * step)

    def test_motion_drives_only_enabled_body_joints_inside_limits(self):
        for i in range(4):
            self.app.enabled[i] = True            # left arm enabled at home
        self.app.action(dict(action='motion_play', name='hi', speed=0.5))
        self.assertTrue(self.app.player)
        seen = {}
        t = time.monotonic()
        for k in range(200):
            self.app.motion_tick(t + k * 0.05)
            seen.update({i: us for i, us in self.app.pending.items()})
            for i, us in self.app.pending.items():
                p = self.app.profiles[i]
                self.assertTrue(p['minUs'] <= us <= p['maxUs'], (i, us))
            if not self.app.player:
                break
        self.assertEqual(set(seen) - {0, 1, 2, 3}, set(), 'released or right-arm joints must not move')
        self.assertTrue(seen, 'the enabled left arm should have moved')

    def test_motion_validation_and_stop(self):
        for body in (dict(name='nope'), dict(name='hi', speed=2.0)):
            with self.assertRaises(ValueError):
                self.app.action(dict(action='motion_play', **body))
        self.app.action(dict(action='motion_play', name='nod', speed=0.5))
        self.app.action(dict(action='motion_stop'))
        self.assertIsNone(self.app.player)

    def test_motion_drives_the_hub_hands(self):
        self.mega_hands()
        self.app.action(dict(action='hands_connect'))
        self.assertTrue(self.app.hands_link.ready)
        self.app.action(dict(action='motion_play', name='fist', speed=1.0))
        t = time.monotonic()
        frames = []
        for k in range(120):
            self.app.motion_tick(t + k * 0.05)
            self.app.hands_last_send = 0
            self.app.hands_tick(t + k * 0.05)
            frames += [cmd['values'] for cmd in self.commands() if cmd['type'] == 'HANDS']
        self.assertTrue(frames)
        self.assertTrue(all(0 <= v <= 160 for f in frames for v in f) and all(f[0] <= 60 and f[6] <= 60 for f in frames))
        self.assertGreater(max(f[1] for f in frames), 100, 'index finger should close for the fist')
        self.assertEqual(frames[-1][1], 0, 'the fist motion ends with the hands open again')

    def test_motion_waits_for_megas_hand_ramp(self):
        self.mega_hands()
        self.app.action(dict(action='hands_connect'))
        self.app.action(dict(action='motion_play', name='fist', speed=1.0))
        t = time.monotonic()
        for k in range(200):
            now = t + k * 0.05
            self.app.motion_tick(now)
            self.app.hands_tick(now)
            self.commands()  # fake serial accepts the queued frame
            if not self.app.player.active:
                break
        self.assertIsNotNone(self.app.player)
        self.assertFalse(self.app.hands_link.settled)
        self.app.motion_tick(t + 11)
        self.assertIsNotNone(self.app.player)
        self.app.hands_link.settled = True  # firmware reports HAND_MOTION,1
        self.app.motion_tick(t + 11.05)
        self.assertIsNone(self.app.player)

    def test_motion_waits_for_pca_face_ramp(self):
        self.app.link.firmware = 'MEGA'
        self.app.link.connection_state = 'connected'
        self.app.face_link = MegaFaceLink(self.app.link)
        self.app.face_link.pca_ready = True
        self.app.face_link.verify_channel(14)
        self.app.face_link.verify_channel(15)
        self.app.action(dict(action='motion_play', name='smile', speed=1.0))
        t = time.monotonic()
        for k in range(160):
            self.app.motion_tick(t + k * 0.05)
            self.commands()
            if not self.app.player.active:
                break
        self.assertIsNotNone(self.app.player)
        self.assertFalse(self.app.face_link.settled)
        self.app.motion_tick(t + 9)
        self.assertIsNotNone(self.app.player)
        self.commands()
        self.app.face_link.settled = True  # firmware reports FACE_MOTION,1
        self.app.motion_tick(t + 9.05)
        self.assertIsNone(self.app.player)

    def test_autonomy_greets_a_new_person_with_a_library_motion(self):
        self.app.action(dict(action='autonomy', on=True))
        self.app.action(dict(action='perception', kind='people', count=1, nearest=dict(x=0.5, y=0.5, distance_m=1.5)))
        self.app.action(dict(action='perception', kind='appeared'))
        t = time.monotonic()
        played = set()
        for k in range(80):
            now = t + k * 0.05
            if k % 10 == 0:
                self.app.engine.on_perception(dict(kind='people', count=1, nearest=dict(x=0.5, y=0.5, distance_m=1.5)), now)
            self.app.behavior_tick(now)
            if self.app.player_name:
                played.add(self.app.player_name)
        self.assertTrue(played & {'vanakkam', 'hi'}, played)
        self.app.action(dict(action='stop_all'))
        self.assertFalse(self.app.autonomy)
        self.assertIsNone(self.app.player)

    def test_autonomy_off_runs_nothing(self):
        self.app.action(dict(action='perception', kind='appeared'))
        self.run_ticks(3)
        self.assertIsNone(self.app.player)

    def test_motion_preview_without_hardware_and_no_jump_for_late_joints(self):
        self.app.ready = False                     # nothing connected: the motion still plays on the twin
        self.app.action(dict(action='motion_play', name='hi', speed=1.0))
        t = time.monotonic()
        for k in range(20):
            self.app.motion_tick(t + k * 0.05)
        self.app.sync()
        motion = self.app.snapshot['motion']
        self.assertTrue(motion['active'])
        self.assertIn('leftShoulder', motion['pose'])
        self.assertIn('leftShoulder', motion['poseUs'])
        self.assertEqual(motion['liveJoints'], 0)
        self.assertEqual(self.app.pending, {}, 'no board: no command')
        # A joint enabled while the motion runs must not jump to the motion's mid-way pose.
        self.app.ready = True
        self.app.enabled[self.left] = True
        for k in range(20, 40):
            self.app.motion_tick(t + k * 0.05)
        self.assertNotIn(self.left, self.app.pending)

    def test_new_motion_waits_for_home_before_starting(self):
        self.app.action(dict(action='motion_play', name='nod', speed=0.5))
        with self.assertRaisesRegex(ValueError, 'returning home'):
            self.app.action(dict(action='motion_play', name='smile', speed=0.5))
        t = time.monotonic()
        for k in range(300):
            self.app.motion_tick(t + k * 0.05)
            if not self.app.player:
                break
        self.assertIsNone(self.app.player)
        self.app.action(dict(action='motion_play', name='smile', speed=0.5))
        self.assertEqual(self.app.player_name, 'smile')


if __name__ == '__main__':
    unittest.main()
