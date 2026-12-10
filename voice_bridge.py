"""Runs the Mani voice service (voice/service.py in .venv-voice) as a child process.

The voice process has no access to the serial link; it only reports gesture names.
Stdlib only, so twin_server.py can import it on the studio's Python.
"""
import collections
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PYTHON = ROOT/'.venv-voice'/'Scripts'/'python.exe'
EVENT_KINDS = {'heard', 'match', 'reply', 'status', 'ignored', 'error', 'ready', 'state'}


class VoiceBridge:
    def __init__(self, command=None, history=80):
        self.command = command or [str(VENV_PYTHON), '-u', '-m', 'voice.service']
        self.proc = None
        self.reader_thread = None
        self.lock = threading.Lock()
        self.events = collections.deque(maxlen=history)
        self.seq = 0
        self.state = 'off'
        self.level = 0.0
        self.awake = False
        self.mic = False
        self.ready = False
        self.error = ''

    def available(self):
        return Path(self.command[0]).exists() if self.command[0].endswith('.exe') else True

    def start(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return True
            if not self.available():
                self.error = 'Voice stack not installed. Run SETUP_VOICE.ps1.'
                return False
            self.ready, self.error, self.state = False, '', 'starting'
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            log = open(ROOT/'voice-error.log', 'ab')
            self.proc = subprocess.Popen(
                self.command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8', 'HF_HUB_OFFLINE': '1'},
                creationflags=flags)
            log.close()
            self.reader_thread = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
            self.reader_thread.start()
            return True

    def _read(self, proc):
        for raw in proc.stdout:
            try:
                event = json.loads(raw.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            self._handle(event)
        with self.lock:
            if self.proc is proc:
                self.state, self.mic, self.ready, self.level = 'off', False, False, 0.0

    def _handle(self, event):
        kind = event.get('kind')
        with self.lock:
            if kind == 'level':
                self.level, self.state, self.awake = event.get('value', 0), event.get('state', self.state), event.get('awake', False)
                return
            if kind == 'state':
                self.state = event.get('state', self.state)
                self.mic = event.get('mic', self.mic)
            elif kind == 'ready':
                self.ready, self.mic = True, True
            elif kind == 'error':
                self.error = event.get('text', '')
            if kind in EVENT_KINDS:
                self.seq += 1
                self.events.append(dict(event, id=self.seq))

    def send(self, command):
        with self.lock:
            proc = self.proc
        if not proc or proc.poll() is not None:
            return False
        try:
            proc.stdin.write((json.dumps(command, ensure_ascii=False)+'\n').encode('utf-8'))
            proc.stdin.flush()
            return True
        except OSError:
            return False

    def stop(self, timeout=3):
        with self.lock:
            proc = self.proc
        if not proc:
            return
        self.send({'cmd': 'quit'})
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if self.reader_thread:
            self.reader_thread.join(timeout=1)
        for stream in (proc.stdin, proc.stdout):
            if stream and not stream.closed:
                stream.close()
        with self.lock:
            if self.proc is proc:
                self.proc = None
                self.reader_thread = None
                self.state, self.mic, self.ready, self.level = 'off', False, False, 0.0

    def snapshot(self, after=0):
        with self.lock:
            running = bool(self.proc and self.proc.poll() is None)
            return dict(running=running, ready=self.ready, state=self.state if running else 'off',
                        mic=self.mic and running, level=self.level, awake=self.awake, error=self.error,
                        installed=self.available(), events=[e for e in self.events if e['id'] > after])

    def action(self, body):
        """Handle a POST /api/voice body. Returns (status, response)."""
        act = body.get('action')
        if act == 'start':
            ok = self.start()
            return (200 if ok else 409), self.snapshot()
        if act == 'stop':
            self.stop()
            return 200, self.snapshot()
        if act == 'mic':
            return (200 if self.send({'cmd': 'mic', 'on': bool(body.get('on'))}) else 409), self.snapshot()
        if act == 'hush':
            return (200 if self.send({'cmd': 'hush'}) else 409), self.snapshot()
        if act == 'text':
            text = str(body.get('text', '')).strip()[:300]
            if not text:
                return 400, dict(error='Type something for Mani.')
            return (200 if self.send({'cmd': 'text', 'text': text}) else 409), self.snapshot()
        return 400, dict(error='Unknown voice action.')
