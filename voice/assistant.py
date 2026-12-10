"""Mani, live: listen -> understand -> talk back. Phase A: NO servo motion.

  .venv-voice\\Scripts\\python -m voice.assistant           microphone, wake word "Hey Mani"
  .venv-voice\\Scripts\\python -m voice.assistant --text    type instead of speaking (still talks back)

Gestures are only reported ("gesture: point_ahead (motion off)"); nothing is sent to the Nano.
"""
import argparse
import json
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

from voice.respond import Responder
from voice.text import fold
from voice.understand import WAKE, Understander

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT/'voice-session.log'
AWAKE_SECONDS = 15      # follow-up questions need no wake word inside this window
ACK_AFTER = 0.35        # play "ம்ம்" if the answer is not ready by then


class Assistant:
    def __init__(self, text_mode=False, speak=True, mic=None, out=None, always=False, log=LOG):
        self.u = Understander()
        self.r = Responder(self.u.data)
        self.text_mode, self.always = text_mode, always
        self.log_path = log
        self.awake_until = 0.0
        self.lang = 'en'
        self.mouth = self.ear = self.mic = None
        if speak:
            from voice.mouth import Mouth
            self.mouth = Mouth(output_device=out)
            threading.Thread(target=self._prerender, daemon=True).start()
        if not text_mode:
            from voice.ear import Ear, Microphone
            self.ear = Ear(self.u)
            self.mic = Microphone(device=mic)

    # ---- output -------------------------------------------------------------
    def event(self, kind, **data):
        data = dict(time=datetime.now().strftime('%H:%M:%S.%f')[:-3], kind=kind, **data)
        try:
            with open(self.log_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(data, ensure_ascii=False)+'\n')
        except OSError:
            pass
        if kind == 'heard':
            print(f"\n  you  : {data['text']}   [{data['engine']} {data['asr_s']}s]")
        elif kind == 'match':
            print(f"  match: {data['intent']} ({data['decision']}, score {data['score']}, lang {data['lang']})")
        elif kind == 'reply':
            print(f"  mani : {data['text']}")
            if data.get('gesture'):
                print(f"  gesture: {data['gesture']} (motion off in Phase A)")
            if data.get('reaction_s') is not None:
                print(f"  reaction: {data['reaction_s']}s from end of speech to Mani's voice")
        elif kind in ('status', 'ignored'):
            print(f"  [{data.get('text', '')}]")

    def _prerender(self):
        """Render every fixed reply so known answers start instantly."""
        from voice.respond import TONE_SPEED
        items = []
        data = self.u.data
        for spec in data['intents'].values():
            scale = TONE_SPEED.get(spec.get('tone', 'calm'), 1.0)
            groups = [spec.get('reply', {})] + list(spec.get('reply_by_period', {}).values())
            for group in groups:
                for lang, texts in group.items():
                    items += [(t, lang, scale) for t in texts if '{' not in t]
        for key in ('fallback', 'ack'):
            for lang, texts in data[key].items():
                items += [(t, lang, 1.0) for t in texts]
        t0 = time.perf_counter()
        self.mouth.prerender(items)
        self.event('status', text=f'{len(items)} replies ready to speak instantly ({time.perf_counter()-t0:.0f}s)')

    def speak(self, reply, heard_at=None):
        reaction = None
        if self.mouth:
            if reply.action == 'stop':
                self.mouth.stop()
            seconds = self.mouth.say(reply.text, reply.lang, reply.length_scale, cache=reply.cacheable)
            if heard_at is not None:
                reaction = round(time.monotonic()-heard_at, 2)
            self.awake_until = time.monotonic()+AWAKE_SECONDS+seconds
        else:
            self.awake_until = time.monotonic()+AWAKE_SECONDS
        self.lang = reply.lang
        self.event('reply', text=reply.text, lang=reply.lang, intent=reply.intent, gesture=reply.gesture,
                   tone=reply.tone, reaction_s=reaction)

    # ---- understanding ------------------------------------------------------
    def handle_text(self, text, engine='typed', asr_s=0.0, heard_at=None, need_wake=False):
        self.event('heard', text=text, engine=engine, asr_s=round(asr_s, 2))
        if need_wake and not (WAKE & set(fold(text).split())):
            self.event('ignored', text='not addressed to Mani (say "Hey Mani")')
            return None
        match = self.u.match(text)
        self.event('match', intent=match.intent, decision=match.decision, score=match.score,
                   lang=match.lang, runner_up=match.runner_up)
        reply = self.r.respond(match)
        self.speak(reply, heard_at)
        return reply

    def _ack(self, done):
        if not done.is_set() and self.mouth and not self.mouth.speaking.is_set():
            ack = self.u.data['ack'][self.lang][0]
            self.mouth.say(ack, self.lang, 1.0)

    def handle_audio(self, audio, heard_at):
        if self.mouth and self.mouth.speaking.is_set():
            # While Mani talks, only listen for "stop" (fast path, Vosk).
            heard = self.ear.quick(audio)
            if heard.text and self.u.match(heard.text).intent == 'stop':
                self.mouth.stop()
                self.event('status', text='stopped by user')
            return
        done = threading.Event()
        timer = threading.Timer(ACK_AFTER, self._ack, args=(done,))
        timer.start()
        heard = self.ear.transcribe(audio)
        done.set()
        timer.cancel()
        if not heard.text.strip():
            return
        awake = self.always or time.monotonic() < self.awake_until
        self.handle_text(heard.text, heard.engine, heard.seconds, heard_at, need_wake=not awake)

    # ---- loops --------------------------------------------------------------
    def run(self):
        if self.text_mode:
            print('Type to Mani (Tamil or English). Empty line to quit.')
            while True:
                try:
                    line = input('\nyou> ').strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if not line:
                    break
                self.handle_text(line)
                if self.mouth:
                    self.mouth.wait(30)
            return
        self.mic.start()
        print('Mani is listening. Say "Hey Mani" (ஹே மணி). Ctrl+C to quit.')
        try:
            while True:
                try:
                    audio, heard_at = self.mic.utterances.get(timeout=.5)
                except queue.Empty:
                    continue
                self.handle_audio(audio, heard_at)
        except KeyboardInterrupt:
            pass
        finally:
            self.mic.stop()
            if self.mouth:
                self.mouth.stop()


def main():
    ap = argparse.ArgumentParser(description='Mani voice assistant (no motion).')
    ap.add_argument('--text', action='store_true', help='type instead of using the microphone')
    ap.add_argument('--no-speak', action='store_true', help='print replies only')
    ap.add_argument('--always', action='store_true', help='answer without the wake word')
    ap.add_argument('--mic', type=int, help='input device index (default: system default)')
    ap.add_argument('--out', type=int, help='output device index (default: system default)')
    ap.add_argument('--devices', action='store_true', help='list audio devices and exit')
    args = ap.parse_args()
    if args.devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    Assistant(text_mode=args.text, speak=not args.no_speak, mic=args.mic, out=args.out, always=args.always).run()


if __name__ == '__main__':
    main()
