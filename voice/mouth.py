"""Mani's voice: Piper male voices (English + Tamil), offline.

Every fixed reply is rendered once and cached on disk, so speaking a known
answer starts in a few milliseconds instead of waiting for synthesis.
Playback uses the system default output device (speakers or a headset).
"""
import hashlib
import threading
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd
from piper import PiperVoice
from piper.config import SynthesisConfig

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT/'models'
VOICES = {'en': 'en_US-ryan-medium', 'ta': 'ta_IN-rasa_male-medium'}
CACHE = MODELS/'speech-cache'


class Mouth:
    def __init__(self, models=MODELS, output_device=None):
        self.voices = {lang: PiperVoice.load(str(Path(models)/f'{name}.onnx')) for lang, name in VOICES.items()}
        self.output_device = output_device
        self.cache = {}
        self.lock = threading.Lock()
        self.speaking = threading.Event()
        self._done = None
        CACHE.mkdir(parents=True, exist_ok=True)
        for lang in self.voices:   # first synthesis per voice is slow; pay it now
            self.render('.', lang, use_cache=False)

    def _key(self, text, lang, length_scale):
        return hashlib.sha1(f'{VOICES[lang]}|{length_scale:.2f}|{text}'.encode()).hexdigest()[:20]

    def render(self, text, lang, length_scale=1.0, use_cache=True):
        """Return (int16 samples, sample_rate) for the text."""
        key = self._key(text, lang, length_scale)
        if use_cache and key in self.cache:
            return self.cache[key]
        path = CACHE/f'{key}.wav'
        if use_cache and path.exists():
            with wave.open(str(path)) as w:
                audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16), w.getframerate()
            self.cache[key] = audio
            return audio
        voice = self.voices[lang]
        with self.lock:
            chunks = list(voice.synthesize(text, SynthesisConfig(length_scale=length_scale)))
        audio = np.concatenate([c.audio_int16_array for c in chunks]) if chunks else np.zeros(1, np.int16)
        rate = voice.config.sample_rate
        if use_cache:
            with wave.open(str(path), 'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
                w.writeframes(audio.tobytes())
            self.cache[key] = (audio, rate)
        return audio, rate

    def prerender(self, items, on_progress=None):
        """items: iterable of (text, lang, length_scale)."""
        items = list(items)
        for i, (text, lang, scale) in enumerate(items):
            self.render(text, lang, scale)
            if on_progress:
                on_progress(i+1, len(items))

    def say(self, text, lang, length_scale=1.0, cache=True):
        """Start speaking and return immediately. Call wait() or stop()."""
        audio, rate = self.render(text, lang, length_scale, use_cache=cache)
        self.stop()
        self.speaking.set()
        done = threading.Event()
        self._done = done
        def finished():
            done.set()
            if self._done is done:
                self.speaking.clear()
        # Short silence pad avoids clipping the first syllable on Bluetooth headsets.
        padded = np.concatenate([np.zeros(int(rate*.05), np.int16), audio])
        sd.play(padded, rate, device=self.output_device)
        threading.Thread(target=lambda: (sd.wait(), finished()), daemon=True).start()
        return len(audio)/rate

    def wait(self, timeout=None):
        if self._done:
            self._done.wait(timeout)

    def stop(self):
        if self.speaking.is_set():
            sd.stop()
        self.speaking.clear()
        if self._done:
            self._done.set()
