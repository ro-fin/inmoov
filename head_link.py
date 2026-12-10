"""Hub client for the head agent on the head laptop (FULL_ROBOT_PLAN.md §5.4, step 10b).

The head agent (Head/bridge/head_agent.py) owns the Uno + PCA9685 and talks to IRIS locally;
speech and lip-sync never cross the network. This client only:
  * heartbeats the agent every 0.4 s (its watchdog neutralises the face without it),
  * reads its state and conversation events (user_said, reply, emotion, speaking, ...),
  * forwards face poses (0..1 from endpoint A to B), actions and text to speak.
Configuration lives in robot_config.json (gitignored):  {"head": {"url": "http://<head-laptop>:8767", "token": "..."}}
"""
import json
import queue
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path(__file__).resolve().parent / 'robot_config.json'
HEARTBEAT_SECONDS = 0.4
STATE_SECONDS = 1.0


def load_config(path=CONFIG):
    try:
        head = json.loads(Path(path).read_text(encoding='utf-8')).get('head') or {}
    except (OSError, ValueError):
        return None
    url, token = head.get('url'), head.get('token')
    if isinstance(url, str) and url.startswith('http') and isinstance(token, str) and token:
        return dict(url=url.rstrip('/'), token=token)
    return None


class HeadLink:
    def __init__(self, on_event, config=None, opener=urllib.request.urlopen):
        self.on_event = on_event              # on_event(kind, payload): 'state' | 'voice' | 'error'
        self.config = config if config is not None else load_config()
        self.opener = opener
        self.outbox = queue.Queue(maxsize=64)
        self.stop_event = threading.Event()
        self.thread = None
        self.connected = False
        self.head = {}                        # last GET /api/head
        self.last_error = ''
        self.after = 0
        self.last_pose = None

    @property
    def configured(self):
        return self.config is not None

    @property
    def ready(self):
        serial = (self.head.get('serial') or {}).get('state')
        return self.connected and serial == 'ready'

    def start(self):
        if not self.configured or (self.thread and self.thread.is_alive()):
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    # ----- requests ------------------------------------------------------
    def _call(self, method, path, body=None, timeout=3.0):
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(self.config['url'] + path, data=data, method=method,
                                         headers={'X-Head-Token': self.config['token'],
                                                  'Content-Type': 'application/json'})
        with self.opener(request, timeout=timeout) as response:
            return json.loads(response.read() or b'{}')

    def pose(self, joints):
        """Face pose {id: 0..1}. Only the newest pose waits in the queue."""
        self.last_pose = dict(joints)
        self._queue(('POST', '/api/head/pose', dict(joints=dict(joints))), replace='pose')

    def action(self, name):
        self._queue(('POST', '/api/head/action', dict(action=name)))

    def speak(self, text, lang='auto'):
        self._queue(('POST', '/api/head/speak', dict(text=str(text)[:500], lang=lang)))

    def ask(self, text):
        """IRIS answers a typed question aloud on the head laptop, as if it had been spoken."""
        self._queue(('POST', '/api/head/ask', dict(text=str(text)[:500])))

    def _queue(self, item, replace=None):
        if not self.configured:
            return
        if replace:
            # Drop older poses so a slow network never replays stale face positions.
            kept = []
            while True:
                try:
                    queued = self.outbox.get_nowait()
                except queue.Empty:
                    break
                if queued[1] != item[1]:
                    kept.append(queued)
            for queued in kept:
                self.outbox.put_nowait(queued)
        try:
            self.outbox.put_nowait(item)
        except queue.Full:
            self.last_error = 'head command queue full'

    # ----- worker --------------------------------------------------------
    def _set_connected(self, value, error=''):
        if value != self.connected or (error and error != self.last_error):
            self.connected, self.last_error = value, error or ('' if value else self.last_error)
            self.on_event('state', dict(connected=value, error=error))

    def _events(self):
        """Conversation events on their own thread: the 1 s long-poll never delays face commands or stop."""
        while not self.stop_event.is_set():
            if not self.connected:
                self.stop_event.wait(0.5)
                continue
            try:
                events = self._call('GET', f'/api/head/events?after={self.after}', timeout=4.0)
            except (urllib.error.URLError, OSError, ValueError):
                self.stop_event.wait(1.0)
                continue
            seq = int(events.get('seq', 0))
            if seq < self.after:
                self.after = 0           # the head agent restarted: its event numbers began again
                continue
            for event in events.get('events', []):
                self.after = max(self.after, int(event.get('id', 0)))
                self.on_event('voice', event)
            self.after = max(self.after, seq)

    def _run(self):
        threading.Thread(target=self._events, daemon=True).start()
        next_beat = next_state = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            try:
                if now >= next_beat:
                    self._call('POST', '/api/head/heartbeat', {})
                    next_beat = now + HEARTBEAT_SECONDS
                if now >= next_state:
                    self.head = self._call('GET', '/api/head')
                    next_state = now + STATE_SECONDS
                    self._set_connected(True)
                    self.on_event('state', dict(connected=True, head=self.head))
                # Send everything queued (poses, actions, speech, stop) before waiting again.
                try:
                    method, path, body = self.outbox.get(timeout=0.05)
                    self._call(method, path, body)
                    while True:
                        method, path, body = self.outbox.get_nowait()
                        self._call(method, path, body)
                except queue.Empty:
                    pass
            except (urllib.error.URLError, OSError, ValueError) as exc:
                # One slow reply (busy laptop, IRIS loading) is not a lost head: offline after 3 in a row.
                self.failures = getattr(self, 'failures', 0) + 1
                if self.failures >= 3 or not self.connected:
                    self._set_connected(False, str(getattr(exc, 'reason', exc)))
                self.stop_event.wait(1.0)
                next_beat = next_state = 0.0
                continue
            self.failures = 0
