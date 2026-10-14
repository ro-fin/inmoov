"""Mani as a child process of the calibrator (twin_server.py).

stdin : one JSON command per line  {"cmd": "text", "text": "..."} | {"cmd": "mic", "on": true} | {"cmd": "quit"}
stdout: one JSON event per line    {"kind": "heard"|"match"|"reply"|"state"|"level"|"ready"|"error", ...}

This process has no serial access: gestures are reported by name only.
"""
import json
import queue
import sys
import threading
import time

from voice.assistant import Assistant

_out = threading.Lock()


def emit(kind, **data):
    line = json.dumps(dict(kind=kind, t=round(time.time(), 3), **data), ensure_ascii=False)
    with _out:
        sys.stdout.write(line+'\n')
        sys.stdout.flush()


class ServiceAssistant(Assistant):
    def event(self, kind, **data):
        """Log to voice-session.log and stream to the calibrator (no console printing)."""
        try:
            with open(self.log_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(dict(kind=kind, **data), ensure_ascii=False)+'\n')
        except OSError:
            pass
        emit(kind, **data)


def main():
    emit('state', state='starting', text='Loading speech models…')
    try:
        mani = ServiceAssistant()
    except Exception as exc:   # missing models / venv problems are shown in the Voice tab
        emit('error', text=f'{type(exc).__name__}: {exc}')
        return 1
    busy = threading.Lock()
    mic_on = threading.Event()
    commands = queue.Queue()

    def read_stdin():
        for line in sys.stdin:
            try:
                commands.put(json.loads(line))
            except json.JSONDecodeError:
                pass
        commands.put({'cmd': 'quit'})
    threading.Thread(target=read_stdin, daemon=True).start()

    def state():
        if mani.mouth and mani.mouth.speaking.is_set():
            return 'speaking'
        if busy.locked():
            return 'thinking'
        return 'listening' if mic_on.is_set() else 'mic-off'

    def meter():
        while True:
            awake = time.monotonic() < mani.awake_until
            emit('level', value=round(mani.mic.level, 4) if mic_on.is_set() else 0, state=state(), awake=awake)
            time.sleep(.25)

    def listen():
        while True:
            audio, heard_at = mani.mic.utterances.get()
            if not mic_on.is_set():
                continue
            with busy:
                try:
                    mani.handle_audio(audio, heard_at)
                except Exception as exc:
                    emit('error', text=f'{type(exc).__name__}: {exc}')

    def set_mic(on):
        if on and not mic_on.is_set():
            mani.mic.start()
            mic_on.set()
        elif not on and mic_on.is_set():
            mic_on.clear()
            mani.mic.stop()
        emit('state', state=state(), mic=mic_on.is_set())

    threading.Thread(target=meter, daemon=True).start()
    threading.Thread(target=listen, daemon=True).start()
    set_mic(True)
    emit('ready', text='Mani is listening. Say "Hey Mani" or "ஹே மணி".')

    while True:
        cmd = commands.get()
        name = cmd.get('cmd')
        if name == 'quit':
            break
        if name == 'mic':
            set_mic(bool(cmd.get('on')))
        elif name == 'text':
            text = str(cmd.get('text', ''))[:300].strip()
            if text:
                with busy:
                    mani.handle_text(text)
        elif name == 'hush' and mani.mouth:
            mani.mouth.stop()
    set_mic(False)
    if mani.mouth:
        mani.mouth.stop()
    emit('state', state='stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
