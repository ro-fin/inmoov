"""VoiceBridge tests with a fake voice service (no models, microphone or serial port)."""
import sys
import time
import unittest

from voice_bridge import VoiceBridge

FAKE = r'''
import json, sys
def emit(**e): print(json.dumps(e), flush=True)
emit(kind="ready", text="ready")
emit(kind="level", value=0.1, state="listening", awake=False)
for line in sys.stdin:
    cmd = json.loads(line)
    if cmd["cmd"] == "quit": break
    if cmd["cmd"] == "text":
        emit(kind="heard", text=cmd["text"], engine="typed", asr_s=0)
        emit(kind="reply", text="echo " + cmd["text"], lang="en", intent="x", gesture="point_ahead")
    if cmd["cmd"] == "mic": emit(kind="state", state="mic-off", mic=cmd["on"])
'''


def wait_for(check, timeout=5):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(.02)
    return False


class Bridge(unittest.TestCase):
    def setUp(self):
        self.bridge = VoiceBridge(command=[sys.executable, '-u', '-c', FAKE])
        self.addCleanup(self.bridge.stop)

    def test_start_text_reply_and_stop(self):
        self.assertEqual(self.bridge.action({'action': 'start'})[0], 200)
        self.assertTrue(wait_for(lambda: self.bridge.snapshot()['ready']))
        status, _ = self.bridge.action({'action': 'text', 'text': 'where is the boss cabin'})
        self.assertEqual(status, 200)
        self.assertTrue(wait_for(lambda: any(e['kind'] == 'reply' for e in self.bridge.snapshot()['events'])))
        reply = [e for e in self.bridge.snapshot()['events'] if e['kind'] == 'reply'][0]
        self.assertEqual(reply['text'], 'echo where is the boss cabin')
        later = self.bridge.snapshot(after=reply['id'])['events']
        self.assertTrue(all(e['id'] > reply['id'] for e in later))
        self.bridge.action({'action': 'stop'})
        self.assertFalse(self.bridge.snapshot()['running'])

    def test_rejects_bad_requests(self):
        self.assertEqual(self.bridge.action({'action': 'text', 'text': '  '})[0], 400)
        self.assertEqual(self.bridge.action({'action': 'move', 'pin': 2})[0], 400)
        self.assertEqual(self.bridge.action({'action': 'text', 'text': 'hi'})[0], 409)   # not running

    def test_missing_venv_is_reported(self):
        bridge = VoiceBridge(command=['C:/nowhere/python.exe', '-m', 'voice.service'])
        status, snap = bridge.action({'action': 'start'})
        self.assertEqual(status, 409)
        self.assertIn('SETUP_VOICE', snap['error'])


if __name__ == '__main__':
    unittest.main()
