"""Studio owns the camera (FULL_ROBOT_PLAN.md §6): runs hands/perception/service.py as a child process.

The service (hands .venv: MediaPipe, OpenCV) tracks hands, body and people, sends targets and events to
this Studio, and serves its annotated video on 127.0.0.1:PREVIEW_PORT for the Robot tab. It is stopped
with a "stop" line on its stdin so the webcam is released cleanly (a killed process can hang the webcam
driver); it is only terminated if it does not exit in time. Stdlib only, like voice_bridge.py.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HANDS = ROOT / 'hands'
VENV_PYTHON = HANDS / '.venv' / 'Scripts' / 'python.exe'
PREVIEW_PORT = 8769
STOP_SECONDS = 6.0


class PerceptionBridge:
    def __init__(self, python=VENV_PYTHON, cwd=HANDS, popen=subprocess.Popen):
        self.python, self.cwd, self.popen = Path(python), Path(cwd), popen
        self.lock = threading.Lock()
        self.proc = None
        self.state = 'off'            # off | starting | live | waiting | error | stopping
        self.camera = None
        self.name = ''
        self.fps = 0.0
        self.studio_linked = False
        self.error = ''
        self.mimic = False
        self.webcams = None

    @property
    def installed(self):
        return self.python.exists()

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _command(self, *args):
        return [str(self.python), '-u', '-m', 'perception.service', *args]

    def list_webcams(self, timeout=20):
        """Connected webcams by name, in camera-index order (DirectShow, same as OpenCV)."""
        if not self.installed:
            raise RuntimeError('The camera service needs the hands .venv (MediaPipe).')
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        out = subprocess.run(self._command('--list'), cwd=self.cwd, capture_output=True, text=True,
                             timeout=timeout, creationflags=flags).stdout
        for line in out.splitlines():
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if data.get('kind') == 'webcams':
                self.webcams = dict(names=data.get('names') or [], selected=data.get('selected', 0))
                return self.webcams
        raise RuntimeError('The camera service did not list the webcams.')

    def start(self, camera=None, mimic=False):
        with self.lock:
            if self.running:
                return False
            if not self.installed:
                raise RuntimeError('The camera service needs the hands .venv (MediaPipe).')
            # Two independent stop paths: a "stop" line on stdin, and Studio's own process exiting (the venv
            # launcher sits between the two processes, so stdin EOF alone does not reach the service).
            args = ['--stdin-control', '--parent-pid', str(os.getpid()), '--preview-port', str(PREVIEW_PORT)]
            if camera is not None:
                args += ['--camera', str(int(camera))]
            if mimic:
                args.append('--mimic')
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            self.proc = self.popen(self._command(*args), cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace',
                                   creationflags=flags)
            self.state, self.error, self.camera, self.mimic, self.fps = 'starting', '', camera, mimic, 0.0
            threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
            return True

    def _read(self, proc):
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            with self.lock:
                kind = event.get('kind')
                if kind in ('starting', 'status'):
                    self.camera = event.get('camera', self.camera)
                    self.name = event.get('name', self.name)
                    self.fps = event.get('fps', self.fps)
                    self.studio_linked = bool(event.get('studio', self.studio_linked))
                    camera_state = event.get('state', 'starting')
                    self.state = 'live' if camera_state == 'live' else 'waiting' if camera_state == 'waiting' else 'starting'
                    if event.get('error'):
                        self.error = event['error']
                elif kind == 'error':
                    self.state, self.error = 'error', event.get('text', 'camera error')
                elif kind == 'stopped' and self.state != 'error':
                    self.state = 'stopping'    # still releasing the webcam; 'off' once the process has exited
        proc.wait()                    # stdout closed: wait for the process to be fully gone
        with self.lock:
            if self.proc is proc and self.state not in ('error',):
                self.state = 'off'

    def stop(self):
        with self.lock:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                self.state = 'off' if self.state != 'error' else self.state
                return False
            self.state = 'stopping'
        try:
            proc.stdin.write('stop\n')
            proc.stdin.flush()
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            proc.terminate()            # last resort only: the service did not release the webcam in time
        with self.lock:
            self.state = 'off'
        return True

    def snapshot(self):
        with self.lock:
            return dict(installed=self.installed, running=self.running, state=self.state, camera=self.camera,
                        name=self.name, fps=self.fps, studioLinked=self.studio_linked, error=self.error,
                        mimic=self.mimic, previewPort=PREVIEW_PORT if self.running else None, webcams=self.webcams)
