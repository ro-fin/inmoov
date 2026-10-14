"""Match a transcript to an intent from the dataset (stdlib only, no audio).

The robot acts only on an `accept`. Anything less certain becomes a `confirm`
("Did you mean the boss cabin?") or a `fallback` ("Sorry, say again"), so a
recognition error turns into a question instead of a wrong answer.
"""
import json
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from voice.text import WAKE_WORDS, fold, has_tamil, ngrams, strip_fillers

DATA = Path(__file__).with_name('data')
ACCEPT = 0.66      # best score needed to act
MARGIN = 0.05      # lead over the runner-up intent needed to act
CONFIRM = 0.48     # below this Mani says he didn't understand
WAKE = {fold(w) for w in WAKE_WORDS}
SHORTLIST = 60     # examples that get the full word-level comparison


@dataclass
class Example:
    intent: str
    lang: str            # 'en', 'ta' or 'tanglish'
    raw: str             # folded, fillers kept
    clean: str           # folded, fillers removed
    grams: set = field(repr=False, default_factory=set)
    words: list = field(repr=False, default_factory=list)


@dataclass
class Match:
    intent: str          # intent id, 'place:<id>' or 'fallback'
    decision: str        # 'accept' | 'confirm' | 'fallback'
    score: float
    runner_up: str
    margin: float
    lang: str            # language to answer in: 'en' or 'ta'
    text: str            # what was heard
    matched: str = ''    # dataset example that won


def load(data_dir=DATA):
    intents = json.loads((Path(data_dir)/'intents.json').read_text(encoding='utf-8'))
    places = json.loads((Path(data_dir)/'places.json').read_text(encoding='utf-8'))
    for pid, place in places['places'].items():
        examples = {lang: list(names) for lang, names in place['names'].items()}
        for lang, templates in places['question_templates'].items():
            for name in place['names'].get(lang, []):
                examples[lang] += [t.format(p=name) for t in templates]
        intents['intents']['place:'+pid] = dict(
            label=place['label'], gesture=place.get('gesture'), tone=place.get('tone', 'calm'),
            examples=examples, reply=place['reply'])
    return intents


def _dice(a, b):
    return 2*len(a & b)/(len(a)+len(b)) if a and b else 0.0


_CLOSE = {}


def _close(a, b):
    key = (a, b) if a < b else (b, a)
    if key not in _CLOSE:
        _CLOSE[key] = a == b or SequenceMatcher(None, a, b).ratio() >= .8
    return _CLOSE[key]


# Grammar words beginners drop or misuse ("where boss cabin", "me want go").
# They still count, but a missing or extra one barely moves the score.
LIGHT = {'is', 'are', 'am', 'was', 'were', 'be', 'the', 'a', 'an', 'to', 'of', 'in', 'on', 'at', 'for',
         'do', 'does', 'did', 'will', 'would', 'could', 'should', 'shall', 'only', 'na', 'it', 'this',
         'that', 'there', 'here', 'me', 'my', 'i', 'we', 'can', 'want', 'need', 'tell', 'go', 'going'}


def _weight(w):
    return .25 if w in LIGHT else 1.0


def _word_f1(q, e):
    if not q or not e:
        return 0.0
    def hits(src, dst):
        found = sum(_weight(w) for w in src if any(_close(w, d) for d in dst))
        return found/sum(_weight(w) for w in src)
    p, r = hits(q, e), hits(e, q)
    return 2*p*r/(p+r) if p+r else 0.0


def _similarity(query_clean, q_grams, q_words, ex):
    if query_clean == ex.clean:
        return 1.0
    return .55*_dice(q_grams, ex.grams) + .45*_word_f1(q_words, ex.words)


class Understander:
    def __init__(self, data=None):
        self.data = data or load()
        self.examples = []
        for intent, spec in self.data['intents'].items():
            for lang, items in spec.get('examples', {}).items():
                for text in items:
                    raw = fold(text)
                    clean = strip_fillers(raw)
                    if WAKE & set(raw.split()) and intent != 'wake':
                        # "மணி என்ன" means "what time"; stripping the name would leave
                        # just "என்ன" ("what") and match every lone "what".
                        clean = raw
                    ex = Example(intent, lang, raw, clean)
                    ex.grams, ex.words = ngrams(clean or raw), (clean or raw).split()
                    self.examples.append(ex)
        self.priority = {i for i, s in self.data['intents'].items() if s.get('priority')}

    def phrases(self, lang='en'):
        """English/Tanglish phrases for a grammar-restricted recogniser (Vosk)."""
        return sorted({e.raw for e in self.examples if e.lang in ('en', 'tanglish') and e.raw})

    def match(self, text):
        raw = fold(text)
        clean = strip_fillers(raw)
        tamil = has_tamil(text)
        if raw and not clean:
            if WAKE & set(raw.split()):
                return Match('wake', 'accept', 1.0, '', 1.0, 'ta' if tamil else 'en', text, raw)
            return Match('fallback', 'fallback', 0.0, '', 0.0, 'ta' if tamil else 'en', text, raw)
        if not raw:
            return Match('fallback', 'fallback', 0.0, '', 0.0, 'en', text)
        variants = {(clean, frozenset(ngrams(clean)), tuple(clean.split()))}
        if raw != clean:
            variants.add((raw, frozenset(ngrams(raw)), tuple(raw.split())))
        # Cheap trigram pass over every example, then the word-level comparison
        # only for the strongest candidates. Both spellings (with and without
        # fillers) are compared so "மணி என்ன" (what time) still matches time_now
        # even though "மணி" alone is the wake word.
        coarse = []
        for ex in self.examples:
            if raw in (ex.raw, ex.clean) or clean == ex.clean:
                coarse.append((9.0, ex))
                continue
            coarse.append((max(_dice(g, ex.grams) for _, g, _ in variants), ex))
        coarse.sort(key=lambda c: c[0], reverse=True)
        best = {}
        for quick, ex in coarse[:SHORTLIST]:
            if quick == 9.0:
                score = 1.0
            else:
                score = max(_similarity(q, g, list(w), ex) for q, g, w in variants)
            if score > best.get(ex.intent, (-1,))[0]:
                best[ex.intent] = (score, ex)
        if len(best) < 2:
            best.setdefault('fallback', (0.0, Example('fallback', 'en', '', '')))
        ranked = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)
        (top, (score, ex)), (second, (score2, _)) = ranked[0], ranked[1]
        if second in self.priority and top not in self.priority and score - score2 < MARGIN:
            (top, (score, ex)), (second, (score2, _)) = ranked[1], ranked[0]
        margin = score - score2
        lang = 'ta' if tamil or ex.lang in ('ta', 'tanglish') else 'en'
        if score >= ACCEPT and (margin >= MARGIN or score >= .97):
            decision = 'accept'
        elif score >= CONFIRM:
            decision = 'confirm'
        else:
            return Match('fallback', 'fallback', round(score, 3), top, round(margin, 3), lang, text, ex.raw)
        return Match(top, decision, round(score, 3), second, round(margin, 3), lang, text, ex.raw)
