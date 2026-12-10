"""Head board plugged into THIS laptop: Studio runs the head agent here (Head/bridge/head_agent.py).

Same agent as on the head laptop: it owns the Uno + PCA9685, checks the EEPROM against
Head/hardware/HEAD_CALIBRATION_LOG.csv before any movement, keeps outputs off until a pose arrives,
and has its own watchdog. Studio reaches it on 127.0.0.1 through the normal HeadLink, so everything
else (Robot tab, motions, autonomy, gaze, IRIS tab) works the same as with a remote head laptop.
IRIS joins in when its voice server runs on this laptop too (ws://127.0.0.1:8766).
"""
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from iris_local import stop_tree

ROOT = Path(__file__).resolve().parent
AGENT = ROOT / 'Head' / 'bridge' / 'head_agent.py'
CONFIG = ROOT / 'Head' / 'bridge' / 'head_agent_local_config.json'     # gitignored with the bridge configs
PORT = 8767
START_SECONDS = 12.0


class LocalHead:
    def __init__(self, python=None, popen=subprocess.Popen):
        # IRIS's venv has websockets, so the agent can also talk to IRIS; otherwise Studio's own Python.
        iris_venv = ROOT / 'Head' / 'voice' / 'venv' / 'Scripts' / 'python.exe'
        self.python = python or (str(iris_venv) if iris_venv.exists() else sys.executable)
        self.popen = popen
        self.lock = threading.Lock()
        self.proc = None
        self.port = ''
        self.state = 'off'            # off | starting | running | error
        self.error = ''
        self.lines = []
        self.token = None

    @property
    def available(self):
        return AGENT.exists()

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _config(self):
        """Local-only config: HTTP on 127.0.0.1, a token of our own, everything else from the agent defaults."""
        try:
            data = json.loads(CONFIG.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        data.update(http_host='127.0.0.1', http_port=PORT)
        data.setdefault('token', secrets.token_urlsafe(24))
        CONFIG.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.token = data['token']
        return data

    def start(self, port):
        with self.lock:
            if self.running:
                raise RuntimeError(f'The head board is already connected on {self.port}.')
            if not self.available:
                raise RuntimeError('Head/bridge/head_agent.py is missing.')
            self._config()
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(ROOT / '.runtime-packages'),
                                                                              os.environ.get('PYTHONPATH', '')])))
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            self.proc = self.popen([self.python, '-u', str(AGENT), '--config', str(CONFIG), '--port', port,
                                    '--parent-pid', str(os.getpid())],
                                   cwd=str(AGENT.parent), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                   creationflags=flags)
            self.port, self.state, self.error, self.lines = port, 'starting', '', []
            threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return dict(url=f'http://127.0.0.1:{PORT}', token=self.token)

    def _read(self, proc):
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            with self.lock:
                self.lines = (self.lines + [line])[-20:]
                if 'HEAD_AGENT' in line and 'http://' in line:
                    self.state = 'running'
                if 'Address already in use' in line or 'error while attempting to bind' in line.lower():
                    self.state, self.error = 'error', f'Port {PORT} is busy: is a head agent already running here?'
        proc.wait()
        with self.lock:
            if self.proc is proc and self.state != 'error':
                self.state = 'error' if proc.returncode else 'off'
                if proc.returncode:
                    self.error = self.lines[-1] if self.lines else f'head agent exited ({proc.returncode})'

    def stop(self):
        """The agent has no webcam: closing it is safe. Studio sends 'off' through the link first."""
        with self.lock:
            proc, self.proc = self.proc, None
            self.state = 'off'
        stop_tree(proc)             # the agent and its venv launcher: the COM port and :8767 are freed

    def snapshot(self):
        with self.lock:
            return dict(available=self.available, running=self.running, port=self.port if self.running else '',
                        state=self.state, error=self.error, log=self.lines[-3:])
