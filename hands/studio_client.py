"""Hand controller -> Studio hub client (FULL_ROBOT_PLAN.md §2.3, steps 2-6).

Never blocks the Tk thread: a worker thread polls GET /api/robot (2 Hz) and sends queued requests.
Streams (hands display, camera targets, perception, hub-owned hands pose) keep only their newest
value, so a slow or absent Studio never builds a backlog. The session token comes from
../studio_runtime.json, written by Studio on start (same machine only).
"""
import json
import queue
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent / 'studio_runtime.json'
POLL_SECONDS = 0.5
STREAMS = ('hands', 'follow', 'perception', 'hands_pose')


class StudioClient:
    def __init__(self, runtime=RUNTIME, opener=urllib.request.urlopen):
        self.runtime = Path(runtime)
        self.opener = opener
        self.lock = threading.Lock()
        self.streams = {}                    # name -> latest payload (sent once, newest wins)
        self.actions = queue.Queue(maxsize=32)
        self.results = queue.Queue(maxsize=100)   # (label, ok, payload) for the UI thread; bounded
        self.robot = None                    # last GET /api/robot
        self.connected = False
        self.error = 'Studio not running'
        self.base = self.token = None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    # ----- API for the UI thread --------------------------------------------
    def stream(self, name, payload):
        assert name in STREAMS
        with self.lock:
            self.streams[name] = payload

    def action(self, label, body):
        """Queue a Studio action; the result arrives on `results` as (label, ok, payload)."""
        try:
            self.actions.put_nowait((label, body))
            return True
        except queue.Full:
            return False

    def _result(self, item):
        """Report to the UI; when nobody reads the results (headless service) the oldest are dropped."""
        try:
            self.results.put_nowait(item)
        except queue.Full:
            try:
                self.results.get_nowait()
            except queue.Empty:
                pass
            self.results.put_nowait(item)

    def joints(self, board=None):
        robot = self.robot or {}
        return [j for j in robot.get('joints', []) if board is None or j['board'] == board]

    # ----- worker -------------------------------------------------------------
    def _discover(self):
        try:
            data = json.loads(self.runtime.read_text(encoding='utf-8'))
            self.base, self.token = data['url'].split('#')[0].rstrip('/'), data['token']
            return True
        except (OSError, ValueError, KeyError):
            self.base = self.token = None
            return False

    def _call(self, method, path, body=None, timeout=1.5):
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={'X-Studio-Token': self.token, 'Content-Type': 'application/json'})
        try:
            with self.opener(request, timeout=timeout) as response:
                return json.loads(response.read() or b'{}')
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read()).get('error', str(exc))
            except Exception:
                message = str(exc)
            if exc.code == 403:
                self.base = None            # token changed: Studio restarted, rediscover
            raise ValueError(message) from None

    def _run(self):
        next_poll = 0.0
        while not self.stop_event.is_set():
            if self.base is None and not self._discover():
                self.connected, self.error = False, 'Studio not running'
                self.stop_event.wait(1.0)
                continue
            try:
                now = time.monotonic()
                if now >= next_poll:
                    self.robot = self._call('GET', '/api/robot')
                    self.connected, self.error = True, ''
                    next_poll = now + POLL_SECONDS
                with self.lock:
                    streams, self.streams = self.streams, {}
                for name, payload in streams.items():
                    try:
                        if name == 'hands':
                            self._call('POST', '/api/hands', payload)
                        elif name == 'follow':
                            self._call('POST', '/api/follow', payload)
                        elif name == 'perception':
                            for event in payload:
                                self._call('POST', '/api/perception', event)
                        elif name == 'hands_pose':
                            self._call('POST', '/api/action', dict(payload, action='hands_pose'))
                    except ValueError as exc:
                        self._result((name, False, str(exc)))
                try:
                    label, body = self.actions.get(timeout=0.03)
                except queue.Empty:
                    continue
                try:
                    self._result((label, True, self._call('POST', '/api/action', body, timeout=5)))
                    next_poll = 0.0          # show the effect at once
                except ValueError as exc:
                    self._result((label, False, str(exc)))
            except (urllib.error.URLError, OSError) as exc:
                self.connected, self.error, self.base = False, f'Studio unreachable ({getattr(exc, "reason", exc)})', None
                self.stop_event.wait(1.0)
