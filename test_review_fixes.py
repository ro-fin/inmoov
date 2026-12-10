"""Regression tests for the bugs found in the 2026-10-28 review (robot hub, Studio loop, head link).
No hardware: fake serial objects only."""
import json
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import head_link
import robot_registry
from arm_desktop import PINS
from test_robot_hub import wait_for
from hands_link import MegaHandsLink
from twin_server import Studio


class StudioFixTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Studio(self.root)
        self.app.ready = self.app.busy = True
        self.app.last_client = time.monotonic()
        self.left = PINS.index(4)

    def tearDown(self):
        self.app.hands_link.disconnect(quiet=True)
        self.app.link.close()
        if self.app.link.thread:
            self.app.link.thread.join(2)
        self.root.destroy()

    def test_a_hub_error_never_stops_the_studio_loop(self):
        scheduled = []
        with patch.object(self.app, 'hub_tick', side_effect=RuntimeError('boom')), \
             patch.object(self.app.root, 'after', side_effect=lambda ms, fn: scheduled.append(fn)):
            self.app.action(dict(action='autonomy', on=True))
            self.app.pump()                                   # must not raise
        self.assertEqual(scheduled, [self.app.pump], 'pump must always reschedule itself')
        self.assertFalse(self.app.autonomy, 'a hub error is handled as an emergency')
        self.assertTrue(any('Robot hub error' in a['label'] for a in self.app.activity))

    def test_body_link_loss_ends_follow_motion_and_autonomy(self):
        self.app.action(dict(action='follow', index=self.left, on=True))
        self.app.action(dict(action='motion_play', name='nod', speed=0.5))
        self.app.autonomy = True
        self.app.on_link_event('error', 'USB lost')
        self.assertFalse(any(self.app.follow))
        self.assertIsNone(self.app.player)
        self.assertFalse(self.app.autonomy)

    def test_hand_signs_recording_and_playback_refused_during_motions(self):
        self.app.action(dict(action='motion_play', name='nod', speed=0.5))
        for name in ('gesture', 'record', 'play'):
            with self.assertRaises(ValueError):
                self.app.action(dict(action=name, name='hi'))

    def test_motion_stops_when_a_hand_sign_starts_running(self):
        self.app.action(dict(action='motion_play', name='nod', speed=0.5))
        self.app.recording = True
        self.app.motion_tick(time.monotonic())
        self.assertIsNone(self.app.player)

    def connect_hands(self):
        self.app.link.firmware = 'MEGA'
        self.app.link.connection_state = 'connected'
        self.app.hands_link = MegaHandsLink(self.app.link, 'COM3')
        self.app.action(dict(action='hands_connect'))
        self.assertTrue(self.app.hands_link.ready)
        return self.app.link

    def test_stop_disarms_camera_hand_mimic(self):
        self.connect_hands()
        pose = dict(thumb=0, index=0, middle=0, ring=0, pinky=0, wrist=80)
        self.app.mimic_armed = True
        self.app.action(dict(action='hands_pose', right=pose, left=pose, source='perception'))
        self.app.action(dict(action='stop_all'))
        with self.assertRaises(ValueError):
            self.app.action(dict(action='hands_pose', right=pose, left=pose, source='perception'))

    def test_hands_home_ends_the_motion_and_motions_start_from_the_real_pose(self):
        fake = self.connect_hands()
        self.app.action(dict(action='motion_play', name='fist', speed=1.0))
        self.app.action(dict(action='hands_home'))
        self.assertIsNone(self.app.player)
        home = fake.commands.get_nowait()
        self.assertEqual(home['type'], 'HANDS')
        self.assertEqual(home['values'], [0, 0, 0, 0, 0, 80] * 2)
        self.app.on_link_event('line', 'HAND_MOTION,1')
        # The camera's display stream (the person's hands) must not become the motion start pose.
        self.app.hands.update(right=dict(thumb=60, index=160, middle=160, ring=160, pinky=160, wrist=10))
        self.app.action(dict(action='motion_play', name='open_hands', speed=1.0))
        frame = self.app.player.tick(time.monotonic() + 0.05, set(self.app.joint_index()))
        self.assertLessEqual(frame['hands'].get('rightIndex', 0), 8, 'starts from home (0), not the camera pose')

    def test_snapshot_is_complete_at_every_moment(self):
        self.app.sync()
        for key in ('hands', 'head', 'link', 'follow', 'camera', 'motion', 'autonomy'):
            self.assertIn(key, self.app.snapshot)


class RegistryFixTests(unittest.TestCase):
    def test_a_broken_source_is_reported_not_raised(self):
        with patch.object(robot_registry, 'head_joints', side_effect=ZeroDivisionError('endpoint A == B')):
            reg = robot_registry.build()
        self.assertIn('head', reg['errors'])
        self.assertTrue(any(j['board'] == 'body' for j in reg['joints']))


class HeadLinkFixTests(unittest.TestCase):
    def make(self, responses):
        calls = []

        class Response:
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(self.data).encode()

        def opener(request, timeout):
            calls.append((request.get_method(), request.full_url))
            return Response(responses(request.full_url))
        events = []
        link = head_link.HeadLink(lambda kind, payload: events.append((kind, payload)),
                                  config=dict(url='http://head', token='t'), opener=opener)
        return link, calls, events

    def test_events_restart_after_the_head_agent_restarts(self):
        state = {'seq': 50}

        def responses(url):
            if '/events' in url:
                after = int(url.split('after=')[1])
                if state['seq'] < after:
                    return {'seq': state['seq'], 'events': []}
                return {'seq': state['seq'], 'events': [{'id': state['seq'], 'kind': 'user_said', 'text': 'stop'}]}
            return {'serial': {'state': 'ready'}}
        link, calls, events = self.make(responses)
        link.after = 400                    # numbers from before the agent restarted
        link.connected = True
        link.start()
        try:
            self.assertTrue(wait_for(lambda: any(k == 'voice' for k, _ in events), 5))
        finally:
            link.stop()

    def test_queued_commands_are_all_sent_promptly(self):
        link, calls, _ = self.make(lambda url: {'seq': 0, 'events': []} if '/events' in url else {'serial': {'state': 'ready'}})
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected, 3))
            for _ in range(5):
                link.action('blink')
            link.action('off')
            self.assertTrue(wait_for(lambda: sum('/action' in u for _, u in calls) >= 6, 1.5),
                            'six queued actions must reach the head within 1.5 s')
        finally:
            link.stop()


class CameraBridgeFixTests(unittest.TestCase):
    def test_camera_shows_stopping_until_the_process_has_exited(self):
        import threading
        import perception_bridge

        exited = threading.Event()

        class FakeProc:
            def __init__(self, *a, **k):
                self.stdin = None
                self.stdout = iter(['{"kind": "status", "state": "live", "camera": 0, "fps": 20}', '{"kind": "stopped"}'])
            def poll(self):
                return 0 if exited.is_set() else None
            def wait(self, timeout=None):
                exited.wait(timeout)
                return 0

        bridge = perception_bridge.PerceptionBridge(python=__file__, popen=FakeProc)   # any existing file
        bridge.start(0)
        self.assertTrue(wait_for(lambda: bridge.state == 'stopping', 2), bridge.state)
        self.assertTrue(bridge.running, 'the webcam is not free yet')
        exited.set()
        self.assertTrue(wait_for(lambda: bridge.state == 'off', 2), bridge.state)
        self.assertFalse(bridge.running)


if __name__ == '__main__':
    unittest.main()
