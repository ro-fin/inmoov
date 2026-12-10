"""IRIS on this laptop, run by Studio (FULL_ROBOT_PLAN.md §7).

Starts IRIS's voice server (Head/voice/server.py: hearing, thinking, speaking on ws://127.0.0.1:8766)
and its microphone client (Head/voice/assistant.py: tray icon, wake word "Iris", starts muted) from
IRIS's own venv. Studio reaches IRIS through the head agent, which Studio runs in voice-only mode until
the head board is connected. The Gemini key lives only in Head/voice/api_keys.json (git-ignored).
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VOICE = ROOT / 'Head' / 'voice'
VENV = VOICE / 'venv' / 'Scripts'
KEYS = VOICE / 'api_keys.json'
LOG = VOICE / 'models' / 'iris-server.log'          # models/ is git-ignored
IRIS_PORT = 8766
LOCAL_MODEL = 'qwen2.5:3b'                          # offline brain on this CPU-only laptop


def stop_tree(proc, seconds=5.0):
    """Stop a process and its children. A venv's python.exe is only a launcher whose child is the real
    interpreter, so ending the launcher alone leaves the program (and its port) running."""
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == 'win32':
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        proc.terminate()
    try:
        proc.wait(seconds)
    except subprocess.TimeoutExpired:
        proc.kill()


def iris_python():
    return VENV / 'python.exe'


def port_open(port, host='127.0.0.1'):
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


class IrisLocal:
    def __init__(self, popen=subprocess.Popen):
        self.popen = popen
        self.lock = threading.Lock()
        self.server = None
        self.assistant = None
        self.state = 'off'        # off | starting | ready | error
        self.error = ''
        self.started_at = 0.0

    @property
    def installed(self):
        return iris_python().exists() and (VOICE / 'server.py').exists()

    @property
    def running(self):
        return self.server is not None and self.server.poll() is None

    # ----- key file ---------------------------------------------------------
    def keys(self):
        now = time.monotonic()
        cache = getattr(self, '_keys_cache', None)
        if cache and now - cache[0] < 1.0:
            return dict(cache[1])
        try:
            data = json.loads(KEYS.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        self._keys_cache = (now, data)
        return dict(data)

    def has_gemini_key(self):
        key = str(self.keys().get('gemini_api_key', '')).strip()
        return bool(key) and 'YOUR_' not in key

    def save_settings(self, gemini_key=None):
        """Write api_keys.json (git-ignored). The key never leaves this file or this laptop."""
        data = self.keys()
        # Tested 2026-10-29 with this project's key: 3.6 Flash answers in ~2.5 s; older models are retired for
        # new keys and 'flash-latest' was overloaded. Lite (~1 s) is the second cloud choice before the local model.
        data.setdefault('gemini_model', 'gemini-3.6-flash')
        data.setdefault('gemini_fallback_model', 'gemini-flash-lite-latest')
        # Whisper large needs ~35 s per sentence on this CPU; base ~2.5 s, with Gemini re-hearing Tamil.
        data.setdefault('whisper_model', 'base')
        data.setdefault('gemini_stt_model', 'gemini-3.5-flash-lite')
        data.setdefault('llm_provider', 'auto')
        data.setdefault('local_model', LOCAL_MODEL)
        if gemini_key is not None:
            data['gemini_api_key'] = gemini_key.strip()
        KEYS.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self._keys_cache = None

    # ----- processes ----------------------------------------------------------
    def start(self, with_microphone=True):
        with self.lock:
            if self.running:
                return False
            if not self.installed:
                raise RuntimeError('IRIS is not installed on this laptop (Head/voice/venv).')
            if port_open(IRIS_PORT):
                raise RuntimeError(f'Something already uses port {IRIS_PORT}: is IRIS already running?')
            self.save_settings()                       # makes sure the local fallback model is set
            LOG.parent.mkdir(parents=True, exist_ok=True)
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            log = open(LOG, 'ab')
            guard = [str(ROOT / 'child_guard.py'), str(os.getpid())]     # exits with Studio, however Studio ends
            self.server = self.popen([str(iris_python()), '-u', *guard, 'server.py'], cwd=str(VOICE), stdout=log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
            log.close()
            self.assistant = None
            if with_microphone and (VENV / 'pythonw.exe').exists():
                self.assistant = self.popen([str(VENV / 'pythonw.exe'), *guard, 'assistant.py'], cwd=str(VOICE),
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, creationflags=flags)
            self.state, self.error, self.started_at = 'starting', '', time.monotonic()
            threading.Thread(target=self._watch, args=(self.server,), daemon=True).start()
            return True

    def _watch(self, proc):
        while proc.poll() is None:
            if port_open(IRIS_PORT):
                with self.lock:
                    if self.server is proc:
                        self.state = 'ready'
                return
            time.sleep(1.0)
        with self.lock:
            if self.server is proc:
                self.state, self.error = 'error', f'IRIS stopped while starting; see {LOG.name}: {self.log_tail()}'

    def log_tail(self, lines=3):
        now = time.monotonic()
        cache = getattr(self, '_log_cache', None)
        if cache and cache[1] == lines and now - cache[0] < 1.0:
            return cache[2]
        try:
            with open(LOG, 'rb') as handle:                 # only the end of the file, not all of it
                handle.seek(0, 2)
                handle.seek(max(0, handle.tell() - 4096))
                tail = handle.read().decode('utf-8', errors='replace')
            text = ' | '.join(line for line in tail.strip().splitlines()[-lines:])
        except OSError:
            text = ''
        self._log_cache = (now, lines, text)
        return text

    def stop(self):
        with self.lock:
            procs = [p for p in (self.assistant, self.server) if p is not None]
            self.server = self.assistant = None
            self.state = 'off'
        for proc in procs:
            stop_tree(proc)                            # no webcam or serial port is held by IRIS
        deadline = time.monotonic() + 8.0
        while port_open(IRIS_PORT) and time.monotonic() < deadline:
            time.sleep(0.2)                            # a restart must find the port free

    def snapshot(self):
        with self.lock:
            state = self.state
            if state == 'ready' and not self.running:
                state = 'off'
            return dict(installed=self.installed, running=self.running, state=state, error=self.error,
                        geminiKey=self.has_gemini_key(), localModel=self.keys().get('local_model', LOCAL_MODEL),
                        microphone=self.assistant is not None and self.assistant.poll() is None,
                        startingFor=round(time.monotonic() - self.started_at) if state == 'starting' else None,
                        log=self.log_tail(2) if state in ('starting', 'error') else '')
