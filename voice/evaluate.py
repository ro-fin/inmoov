"""Accuracy check for the matcher, and optionally the full audio path.

  python -m voice.evaluate                 text only (stdlib, seconds)
  .venv-voice\\Scripts\\python -m voice.evaluate --audio
                                           speak every turn with Piper in several styles,
                                           transcribe with Whisper/Vosk, then match

A turn passes when the expected intent is accepted, or when Mani asks to confirm
it (a question is never a wrong action). A turn FAILS when Mani would act on the
wrong intent: that is the number that must stay at zero.
"""
import argparse
import json
import random
import time

from voice.understand import DATA, Understander

# Office chatter Mani must not act on.
NOISE = [
    "did you send the quarterly report to finance", "the meeting is postponed to four",
    "can you forward that email", "let's order pizza for the team", "the printer is not working again",
    "my laptop battery is dead", "traffic was terrible today", "is the client call at three",
    "please update the spreadsheet", "who took my charger",
    "நேத்து கிரிக்கெட் மேட்ச் பார்த்தியா", "இந்த ரிப்போர்ட்டை முடிச்சிட்டியா", "மீட்டிங் நாலு மணிக்கு மாத்திட்டாங்க",
    "பிரிண்டர் வேலை செய்யல", "டிராஃபிக் ரொம்ப அதிகம்", "நாளைக்கு லீவு போடணும்",
    "report mudichitiya", "meeting cancel aayiduchu", "traffic romba jaasthi", "naalaikku leave venum",
]

FILLERS_EN = ['um', 'uh', 'so', 'please', 'actually', 'hey mani', 'excuse me', 'sir']
FILLERS_TA = ['அது வந்து', 'ம்ம்', 'ஹே மணி', 'கொஞ்சம்', 'சார்']
# Whisper-base style Tamil drift seen on this PC (long/short vowels, look-alike letters).
TA_SWAPS = [('ூ', 'ு'), ('ா', ''), ('ீ', 'ி'), ('ே', 'ெ'), ('ள', 'ல'), ('ண', 'ன'), ('ற', 'ர'), ('ழ', 'ல')]


def distort(text, lang, rng):
    words = text.split()
    out = []
    kind = rng.choice(['filler', 'drop', 'spell', 'repeat', 'filler+spell'])
    if 'filler' in kind:
        words.insert(0 if rng.random() < .6 else len(words), rng.choice(FILLERS_TA if lang == 'ta' else FILLERS_EN))
    if kind == 'drop':
        # Beginners and ASR drop grammar words, not the meaning-carrying ones.
        from voice.understand import LIGHT
        light = [i for i, w in enumerate(words) if w.lower().strip('?,.!') in LIGHT]
        if light and len(words) > 2:
            words.pop(rng.choice(light))
    if kind == 'repeat' and words:
        i = rng.randrange(len(words))
        words.insert(i, words[i])
    text = ' '.join(words)
    if 'spell' in kind:
        if lang == 'ta':
            a, b = rng.choice(TA_SWAPS)
            text = text.replace(a, b, 1)
        elif len(text) > 6:
            i = rng.randrange(1, len(text)-1)
            text = text[:i]+text[i+1:]
    out.append(text)
    return out[0]


def turns():
    data = json.loads((DATA/'dialogues.json').read_text(encoding='utf-8'))
    for d in data['dialogues']:
        for t in d['turns']:
            yield d, t


def verdict(match, expect):
    if expect == 'fallback':
        return 'pass' if match.decision != 'accept' else 'WRONG'
    if match.intent == expect:
        return 'pass' if match.decision == 'accept' else 'confirm'
    return 'WRONG' if match.decision == 'accept' else ('miss' if match.decision == 'fallback' else 'confirm-other')


def run_text(u, seed=7, per_turn=6, show=True):
    rng = random.Random(seed)
    stats = {}
    worst = 0.0
    cases = [(t['say'], t['lang'], t['expect'], 'clean') for _, t in turns()]
    cases += [(distort(t['say'], t['lang'], rng), t['lang'], t['expect'], 'distorted')
              for _, t in turns() for _ in range(per_turn) if t['expect'] != 'fallback']
    cases += [(n, 'ta' if any('஀' <= c <= '௿' for c in n) else 'en', 'fallback', 'noise') for n in NOISE]
    for text, lang, expect, group in cases:
        t0 = time.perf_counter()
        m = u.match(text)
        worst = max(worst, time.perf_counter()-t0)
        v = verdict(m, expect)
        stats.setdefault(group, {}).setdefault(v, 0)
        stats[group][v] += 1
        if show and v in ('WRONG', 'miss', 'confirm-other'):
            print(f'  {v:13} [{group}] {text!r} -> {m.intent} ({m.decision} {m.score}, runner {m.runner_up} +{m.margin}) expected {expect}')
    return stats, worst


def report(stats, worst=None):
    total = {}
    for group, s in stats.items():
        n = sum(s.values())
        print(f'{group:10} n={n:4}  ' + '  '.join(f'{k}={v}' for k, v in sorted(s.items())))
        for k, v in s.items():
            total[k] = total.get(k, 0)+v
    n = sum(total.values())
    print(f'{"TOTAL":10} n={n:4}  ' + '  '.join(f'{k}={v}' for k, v in sorted(total.items())))
    print(f'wrong actions: {total.get("WRONG", 0)}  ({100*total.get("WRONG", 0)/n:.2f}%)'
          f'   answered first time: {100*total.get("pass", 0)/n:.1f}%')
    if worst is not None:
        print(f'slowest match: {worst*1000:.1f} ms')
    return total


STYLES = {'normal': 1.0, 'fast': .8, 'slow': 1.3, 'hesitant': 1.15, 'loud': 1.0, 'soft': 1.05, 'urgent': .85}


def run_audio(u, styles=('normal', 'fast', 'slow')):
    import numpy as np
    from voice.ear import Ear
    from voice.mouth import Mouth
    mouth, ear = Mouth(), Ear(u)
    stats, timings = {}, []
    for d, t in turns():
        for style in dict.fromkeys((d['style'],)+tuple(styles)):
            audio, rate = mouth.render(t['say'], t['lang'], length_scale=STYLES.get(style, 1.0))
            if style == 'soft':
                audio = (audio*.35).astype(np.int16)
            heard = ear.transcribe(audio, rate)
            m = u.match(heard.text) if heard.text else None
            if m is None:
                from voice.understand import Match
                m = Match('fallback', 'fallback', 0, '', 0, t['lang'], '')
            v = verdict(m, t['expect'])
            if v == 'pass' and t['expect'] not in ('fallback',) and m.lang != t['lang'] and t['lang'] == 'ta':
                v = 'wrong-lang'   # right answer, but spoken in English to a Tamil speaker
            timings.append(heard.seconds)
            stats.setdefault(t['lang']+'/'+style, {}).setdefault(v, 0)
            stats[t['lang']+'/'+style][v] += 1
            if v != 'pass':
                print(f'  {v:13} [{t["lang"]}/{style}] said {t["say"]!r} heard {heard.text!r} via {heard.engine} '
                      f'-> {m.intent} ({m.decision} {m.score}) expected {t["expect"]}')
    report(stats)
    timings.sort()
    print(f'recognition time: median {timings[len(timings)//2]:.2f}s  p90 {timings[int(len(timings)*.9)]:.2f}s')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--audio', action='store_true', help='round-trip through TTS and speech recognition')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()
    u = Understander()
    if args.audio:
        run_audio(u)
    else:
        stats, worst = run_text(u, show=not args.quiet)
        report(stats, worst)


if __name__ == '__main__':
    main()
