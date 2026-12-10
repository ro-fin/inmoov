"""Step 1 of FULL_ROBOT_PLAN.md: whole-robot registry, /api/robot and twin-only /api/follow.
No hardware: nothing here opens a port, and every test checks that no servo command is produced."""
import hashlib
import json
import threading
import time
import tkinter as tk
import unittest
from functools import partial
from http.client import HTTPConnection

import robot_registry
from arm_desktop import NECK, PINS, TORSO, defaults
from calibrator_motion import JOINT_SAFETY
from twin_server import Handler, Studio, StudioServer

SOURCES = (robot_registry.HANDS_FIRMWARE, robot_registry.HANDS_SETTINGS, robot_registry.HEAD_CSV)


def digest(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.reg = robot_registry.build(defaults(), JOINT_SAFETY.keys(), TORSO.keys())
        self.by_id = {j['id']: j for j in self.reg['joints']}

    def test_every_board_is_listed_once(self):
        self.assertEqual(self.reg['errors'], {})
        counts = {}
        for j in self.reg['joints']:
            counts[j['board']] = counts.get(j['board'], 0) + 1
        self.assertEqual(counts, dict(body=12, hands=12, head=16))
        self.assertEqual(len(self.by_id), len(self.reg['joints']), 'joint ids must be unique')
        self.assertEqual([j['channel'] for j in self.reg['joints'] if j['board'] == 'body'], list(PINS))

    def test_left_arm_degrees_match_the_tested_command_ranges(self):
        # INMOOV_STUDIO.md: omoplate 120-149, rotate 95-160, shoulder 80-183, bicep 68-149 (old command values).
        expected = dict(leftOmoplate=[120.0, 149.0], leftRotate=[95.0, 160.0],
                        leftShoulder=[80.0, 183.0], leftBicep=[68.0, 149.0])
        for ident, angles in expected.items():
            joint = self.by_id[ident]
            self.assertEqual([round(a) for a in joint['angleRange']], [round(a) for a in angles], ident)
            self.assertTrue(joint['locked'])
        self.assertFalse(self.by_id['rightBicep']['locked'])

    def test_torso_uses_the_myrobotlab_scale(self):
        self.assertEqual(self.by_id['lean']['angleRange'], [60.0, 120.0])
        self.assertEqual(self.by_id['waist']['angleRange'], [0.0, 180.0])
        self.assertEqual(self.by_id['waist']['home'], 90.0)

    def test_neck_uses_the_myrobotlab_scale_and_head_group(self):
        neck, rothead = self.by_id['neck'], self.by_id['rothead']
        self.assertEqual((neck['channel'], neck['board'], neck['group'], neck['twin']), (12, 'body', 'head', 'neck'))
        self.assertEqual((rothead['channel'], rothead['group'], rothead['twin']), (13, 'head', 'rothead'))
        self.assertEqual(neck['angleRange'], [20.0, 160.0])
        self.assertEqual(rothead['angleRange'], [30.0, 150.0])
        self.assertEqual((neck['home'], rothead['home']), (90.0, 90.0))
        self.assertEqual(neck['scale'], robot_registry.MRL_SCALE)
        # Explicit neck pins give the same result as the backward-compatible three-argument call.
        explicit = robot_registry.build(defaults(), JOINT_SAFETY.keys(), TORSO.keys(), NECK.keys())
        self.assertEqual(explicit['joints'], self.reg['joints'])

    def test_hands_follow_the_firmware_and_travel_bands(self):
        thumb, wrist = self.by_id['rightThumb'], self.by_id['leftWrist']
        self.assertEqual((thumb['channel'], thumb['range'], thumb['servoAngles']), (23, [0, 60], [20, 110]))
        self.assertEqual((wrist['channel'], wrist['range'], wrist['home']), (45, [0, 160], 80))
        for j in self.reg['joints']:
            if j['board'] == 'hands':
                lo, hi = j['travel']
                self.assertTrue(0 <= lo < hi <= j['range'][1], j['id'])

    def test_head_matches_the_calibration_log(self):
        jaw, eye = self.by_id['jaw'], self.by_id['eyeLeftY']
        self.assertEqual((jaw['channel'], jaw['pulseA'], jaw['pulseB'], jaw['home']), (11, 1300, 1700, 0.0))
        # Reversed servo: endpoint A (Up) has the larger pulse; the registry keeps that order.
        self.assertEqual((eye['pulseA'], eye['pulseB'], eye['pulseRange']), (1715, 1375, [1375, 1715]))

    def test_building_never_writes_a_calibration_source(self):
        before = [digest(p) for p in SOURCES]
        robot_registry.build(defaults(), JOINT_SAFETY.keys(), TORSO.keys())
        self.assertEqual([digest(p) for p in SOURCES], before)


class StudioRobotTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Studio(self.root)
        self.app.ready = True
        self.app.busy = True
        self.app.last_client = time.monotonic()

    def tearDown(self):
        self.app.link.close()
        if self.app.link.thread:
            self.app.link.thread.join(2)
        self.root.destroy()

    def no_commands(self):
        self.assertTrue(self.app.link.commands.empty(), 'a servo command was queued')

    def test_robot_view_reports_live_body_state(self):
        view = self.app.action(dict(action='robot'))
        body = [j for j in view['joints'] if j['board'] == 'body']
        self.assertEqual(len(body), 12)
        self.assertTrue(all(j['enabled'] is False and j['follow'] is False for j in body))
        self.assertIn('boards', view)
        self.no_commands()

    def test_camera_targets_are_clamped_shown_and_never_sent(self):
        result = self.app.action(dict(action='camera', source='camera',
                                      joints=dict(leftBicep=500, rightIndex=-20, jaw=0.4, waist=91.5)))
        self.assertEqual(result['accepted'], 4)
        self.assertEqual(sorted(result['clamped']), ['leftBicep', 'rightIndex'])
        self.assertFalse(result['servos'])
        self.app.sync()
        targets = self.app.snapshot['camera']['targets']
        self.assertEqual(targets['leftBicep'], 149.0)
        self.assertEqual(targets['rightIndex'], 0)
        self.assertFalse(self.app.snapshot['camera']['stale'])
        self.no_commands()

    def test_camera_rejects_unknown_joints_and_bad_values(self):
        for joints in ({'tail': 1}, {'jaw': float('nan')}, {'jaw': 'open'}, {}):
            with self.assertRaises(ValueError):
                self.app.action(dict(action='camera', joints=joints))
        self.assertEqual(self.app.camera_targets, {})

    def test_camera_targets_go_stale(self):
        self.app.action(dict(action='camera', joints=dict(jaw=0.2)))
        self.app.camera_at -= 1.0
        self.app.sync()
        self.assertTrue(self.app.snapshot['camera']['stale'])

    def test_follow_is_off_at_start_and_cleared_by_emergency(self):
        self.assertEqual(self.app.follow, [False] * 12)
        # Follow needs a calibrated joint (limits narrowed from the factory defaults).
        self.app.action(dict(action='calibrate', index=4, minUs=1000, maxUs=2000, restUs=1500))
        self.app.action(dict(action='follow', index=4, on=True))
        self.assertTrue(self.app.follow[4])
        self.no_commands()
        self.app.action(dict(action='emergency'))
        self.assertEqual(self.app.follow, [False] * 12)

    def test_follow_validates_its_input(self):
        for body in (dict(index=12, on=True), dict(index=-1, on=True), dict(index=0, on=1), dict(index='0', on=True)):
            with self.assertRaises(ValueError):
                self.app.action(dict(action='follow', **body))
        self.app.recording = True
        with self.assertRaises(ValueError):
            self.app.action(dict(action='follow', index=0, on=True))


class RobotRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Studio(self.root)
        self.server = StudioServer(('127.0.0.1', 0), partial(Handler, studio=self.app, token='test-secret'))
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()
        self.app.link.close()
        self.root.destroy()

    def request(self, method, path, body=None, token='test-secret'):
        result = {}

        def call():
            connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
            data = json.dumps(body).encode() if body is not None else b''
            headers = {'Content-Length': str(len(data)), 'Content-Type': 'application/json'}
            if token:
                headers['X-Studio-Token'] = token
            try:
                connection.request(method, path, data, headers)
                response = connection.getresponse()
                result['value'] = (response.status, json.loads(response.read()))
            finally:
                connection.close()

        thread = threading.Thread(target=call)
        thread.start()
        # The Tk thread must keep pumping so the queued job is answered.
        while thread.is_alive():
            self.root.update()
            time.sleep(0.005)
        return result['value']

    def test_routes_need_the_token(self):
        self.assertEqual(self.request('GET', '/api/robot', token=None)[0], 403)
        self.assertEqual(self.request('POST', '/api/follow', dict(joints=dict(jaw=0.1)), token='wrong')[0], 403)

    def test_robot_and_follow_round_trip(self):
        status, view = self.request('GET', '/api/robot')
        self.assertEqual(status, 200)
        self.assertEqual(len(view['joints']), 40)
        status, result = self.request('POST', '/api/follow', dict(source='test', joints=dict(rightShoulder=135)))
        self.assertEqual((status, result['accepted'], result['servos']), (200, 1, False))
        status, error = self.request('POST', '/api/follow', dict(joints=dict(tail=1)))
        self.assertEqual(status, 400)
        self.assertIn('Unknown joint', error['error'])
        status, view = self.request('GET', '/api/robot')
        self.assertEqual(next(j for j in view['joints'] if j['id'] == 'rightShoulder')['camera'], 135)
        self.assertTrue(self.app.link.commands.empty())

    def test_robot_polling_does_not_count_as_browser_contact(self):
        self.app.last_client = 0
        self.request('GET', '/api/robot')
        self.assertEqual(self.app.last_client, 0)


if __name__ == '__main__':
    unittest.main()
