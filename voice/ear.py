"""Mani's hearing: microphone + voice-activity detection + speech recognition.

Two recognisers, fastest first:
  1. Vosk in grammar mode (English / Tanglish phrases from the dataset, ~0.1 s).
     It can only output dataset phrases, so its answer is used only when it is
     confident AND the matcher accepts it.
  2. faster-whisper `base` (Tamil + English, ~1 s on this CPU) for everything else.
"""
import json
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT/'models'
RATE = 16000
FRAME = 480                 # 30 ms at 16 kHz (webrtcvad frame)
VOSK_CONF = 0.92            # minimum mean word confidence for the fast path
TAMIL_SCORE = 0.75          # Tamil model result used directly above this match score
TAMIL_SCORE_ONE_WORD = 0.95
FAST_SCORE = 0.9           # grammar output must be (nearly) a dataset phrase


AGREE = 0.6                 # share of grammar words the free-form pass must also hear


def agreement(grammar_text, free_text):
    from difflib import SequenceMatcher
    g, f = grammar_text.split(), free_text.split()
    if not g or len(f) > 2*len(g)+1:   # free pass heard a much longer sentence
        return 0.0
    hit = sum(1 for w in g if any(SequenceMatcher(None, w, x).ratio() >= .75 for x in f))
    return hit/len(g)


@dataclass
class Heard:
    text: str
    engine: str         # 'vosk' | 'whisper' | ''
    seconds: float      # recognition time
    lang: str = ''
    confidence: float = 0.0


def to_16k(audio, rate):
    audio = np.asarray(audio)
    if audio.dtype != np.int16:
        audio = np.clip(audio, -32768, 32767).astype(np.int16)
    if rate == RATE:
        return audio
    n = int(len(audio)*RATE/rate)
    return np.interp(np.linspace(0, len(audio)-1, n), np.arange(len(audio)), audio).astype(np.int16)


class Ear:
    def __init__(self, understander, whisper_size='base', threads=4):
        import vosk
        from faster_whisper import WhisperModel
        vosk.SetLogLevel(-1)
        self.u = understander
        self.vosk_model = vosk.Model(str(next(MODELS.glob('vosk-model-small-en-in*'))))
        words = set(self.vosk_model.vocab_words()) if hasattr(self.vosk_model, 'vocab_words') else None
        phrases = self.u.phrases()
        if words:
            phrases = [p for p in phrases if all(w in words for w in p.split())]
        self.grammar = json.dumps(sorted(set(phrases+['hey mani', 'mani']))+['[unk]'])
        import onnx_asr
        # AI4Bharat IndicConformer (Tamil): ~0.2 s and far more accurate than Whisper on Tamil.
        self.tamil = onnx_asr.load_model('nemo-conformer-ctc', str(MODELS/'indicconformer-ta'), quantization='int8')
        self.whisper = WhisperModel(whisper_size, device='cpu', compute_type='int8',
                                    download_root=str(MODELS/'whisper'), cpu_threads=threads,
                                    local_files_only=True)
        self.vosk = vosk
        # Building a recogniser compiles the grammar; do it once and Reset() per utterance.
        self._grammar_rec = vosk.KaldiRecognizer(self.vosk_model, RATE, self.grammar)
        self._grammar_rec.SetWords(True)
        self._free_rec = vosk.KaldiRecognizer(self.vosk_model, RATE)
        # Warm both engines so the first real request is not slow.
        silence = np.zeros(RATE//2, np.int16)
        self._vosk(silence)
        self._tamil(silence)
        self._whisper(silence)

    def _tamil(self, audio16):
        return self.tamil.recognize(audio16.astype(np.float32)/32768, sample_rate=RATE).strip()

    def _free(self, audio16):
        rec = self._free_rec
        rec.AcceptWaveform(audio16.tobytes())
        text = json.loads(rec.FinalResult()).get('text', '')
        rec.Reset()
        return text

    def _vosk(self, audio16):
        rec = self._grammar_rec
        rec.AcceptWaveform(audio16.tobytes())
        result = json.loads(rec.FinalResult())
        rec.Reset()
        words = [w for w in result.get('result', []) if w.get('word') != '[unk]']
        text = ' '.join(w['word'] for w in words)
        conf = float(np.mean([w['conf'] for w in words])) if words else 0.0
        unknown = '[unk]' in result.get('text', '')
        return text, conf, unknown

    def _whisper(self, audio16, language=None):
        samples = audio16.astype(np.float32)/32768
        segments, info = self.whisper.transcribe(
            samples, language=language, beam_size=1, without_timestamps=True,
            condition_on_previous_text=False, vad_filter=False)
        # No prompt: on short or unclear audio Whisper repeats the prompt text as if it were heard.
        text = ' '.join(s.text.strip() for s in segments if s.no_speech_prob < .6).strip()
        if language is None and info.language not in ('en', 'ta'):
            probs = dict(info.all_language_probs or [])
            forced = 'ta' if probs.get('ta', 0) >= probs.get('en', 0) else 'en'
            return self._whisper(audio16, forced)
        return text, info.language

    def transcribe(self, audio, rate=RATE, allow_fast=True):
        """Vosk (English phrases) and the Tamil model run together (~0.2 s).
        Whisper runs only when neither is confident."""
        audio16 = to_16k(audio, rate)
        t0 = time.perf_counter()
        results = {}
        jobs = [threading.Thread(target=lambda: results.__setitem__('tamil', self._tamil(audio16)))]
        if allow_fast:
            # Grammar mode forces any sound onto a dataset phrase, so it is only
            # trusted when an unrestricted pass heard the same words.
            jobs.append(threading.Thread(target=lambda: results.__setitem__('free', self._free(audio16))))
        for job in jobs:
            job.start()
        if allow_fast:
            text, conf, unknown = self._vosk(audio16)
        for job in jobs:
            job.join()
        tamil = results.get('tamil', '')
        tm = self.u.match(tamil) if tamil else None
        # One-word results are where English speech turns into a near-Tamil word ("okay" -> "நறி").
        needed = TAMIL_SCORE_ONE_WORD if len(tamil.split()) <= 1 else TAMIL_SCORE
        tamil_sure = tm is not None and tm.decision == 'accept' and tm.score >= needed
        if allow_fast and text and not unknown and conf >= VOSK_CONF and agreement(text, results['free']) >= AGREE:
            m = self.u.match(text)
            # Vosk can force Tamil speech onto an English phrase ("வணக்கம்" -> "come");
            # when both are sure but disagree, the Tamil model wins.
            if m.score >= FAST_SCORE and m.decision == 'accept' and not (tamil_sure and tm.intent != m.intent):
                # Same meaning, but the Tamil model heard more words ("டான்ஸ் ஆடு" vs "dance"):
                # the speaker used Tamil with an English loanword, so answer in Tamil.
                if tm is not None and tm.intent == m.intent and len(tamil.split()) > len(text.split()):
                    return Heard(tamil, 'tamil', time.perf_counter()-t0, 'ta', tm.score)
                return Heard(text, 'vosk', time.perf_counter()-t0, 'en', conf)
        if tamil_sure:
            return Heard(tamil, 'tamil', time.perf_counter()-t0, 'ta', tm.score)
        text, lang = self._whisper(audio16)
        wm = self.u.match(text) if text else None
        # An untrusted Tamil result is never used to act; a 'confirm' only makes Mani ask.
        if tm and tm.decision == 'confirm' and (wm is None or wm.decision == 'fallback'):
            return Heard(tamil, 'tamil', time.perf_counter()-t0, 'ta', tm.score)
        return Heard(text, 'whisper', time.perf_counter()-t0, lang, wm.score if wm else 0.0)

    def quick(self, audio, rate=RATE):
        """Vosk only (~0.1 s): used to hear 'stop' while Mani is talking."""
        text, conf, unknown = self._vosk(to_16k(audio, rate))
        return Heard(text, 'vosk', 0.0, 'en', conf)


class Microphone:
    """Splits the microphone stream into utterances using webrtcvad.

    Utterances arrive on `self.utterances` as (int16 audio, end_time).
    """

    def __init__(self, device=None, aggressiveness=2, end_silence_ms=450, max_seconds=10):
        import webrtcvad
        self.vad = webrtcvad.Vad(aggressiveness)
        self.device = device
        self.end_frames = end_silence_ms//30
        self.max_frames = max_seconds*1000//30
        self.utterances = queue.Queue()
        self.level = 0.0
        self.speech_started = threading.Event()
        self._stream = None

    def start(self):
        import sounddevice as sd
        self._frames = queue.Queue()
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype='int16', blocksize=FRAME,
                                      device=self.device, callback=self._callback)
        self._stream.start()
        threading.Thread(target=self._segment, daemon=True).start()

    def stop(self):
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
            self._frames.put(None)

    def _callback(self, data, frames, when, status):
        self._frames.put(bytes(data))

    def _segment(self):
        preroll, voiced, active, silent = [], [], [], 0
        while True:
            frame = self._frames.get()
            if frame is None:
                return
            samples = np.frombuffer(frame, np.int16)
            self.level = float(np.sqrt(np.mean(samples.astype(np.float32)**2)))/32768
            speech = self.vad.is_speech(frame, RATE)
            if not active:
                preroll = (preroll+[frame])[-10:]
                voiced = (voiced+[speech])[-6:]
                if sum(voiced) >= 4:
                    active, silent = list(preroll), 0
                    self.speech_started.set()
                continue
            active.append(frame)
            silent = 0 if speech else silent+1
            if silent >= self.end_frames or len(active) >= self.max_frames:
                audio = np.frombuffer(b''.join(active[:len(active)-silent+3]), np.int16)
                if len(audio) >= RATE*.3:
                    self.utterances.put((audio, time.monotonic()))
                preroll, voiced, active, silent = [], [], [], 0
                self.speech_started.clear()
