"""Turn a Match into what Mani says (stdlib only, no audio, no motion).

The reply carries a gesture *name* only. Whether it is ever played on the
robot is decided elsewhere, behind the calibrator's safety limits.
"""
import itertools
import time
from dataclasses import dataclass
from datetime import datetime

from voice.text import fold

TA_WEEKDAYS = ['திங்கள்கிழமை', 'செவ்வாய்க்கிழமை', 'புதன்கிழமை', 'வியாழக்கிழமை', 'வெள்ளிக்கிழமை',
               'சனிக்கிழமை', 'ஞாயிற்றுக்கிழமை']
TA_MONTHS = ['ஜனவரி', 'பிப்ரவரி', 'மார்ச்', 'ஏப்ரல்', 'மே', 'ஜூன்', 'ஜூலை', 'ஆகஸ்ட்', 'செப்டம்பர்',
             'அக்டோபர்', 'நவம்பர்', 'டிசம்பர்']
TA_PERIOD = {'morning': 'காலை', 'afternoon': 'மதியம்', 'evening': 'மாலை', 'night': 'இரவு'}
# Words that tell which greeting the user used ("good morning" at 6 pm).
PERIOD_WORDS = {'morning': ['morning', 'mrng', 'காலை', 'மார்னிங்', 'kaalai'],
                'afternoon': ['afternoon', 'noon', 'மதிய', 'ஆஃப்டர்நூன்'],
                'evening': ['evening', 'மாலை', 'ஈவினிங்', 'maalai'],
                'night': ['night', 'இரவு', 'நைட்']}
TONE_SPEED = {'enthusiastic': .95, 'calm': 1.0, 'firm': 1.0, 'urgent': .9}
SLOW_FOR = 120  # seconds the "speak slowly" request lasts


@dataclass
class Reply:
    text: str
    lang: str
    intent: str
    gesture: str = None
    tone: str = 'calm'
    length_scale: float = 1.0   # Piper speed: >1 is slower
    action: str = None
    cacheable: bool = True      # False when the text contains the time/date


def period_of(hour, periods):
    for name, (start, end) in periods.items():
        if (start <= hour < end) if start < end else (hour >= start or hour < end):
            return name
    return 'morning'


class Responder:
    def __init__(self, data):
        self.data = data
        self.lang_lock = None
        self.slow_until = 0.0
        self.last = None
        self.pending = None          # intent waiting for a yes/no
        self._turns = {}

    def _pick(self, key, options):
        if key not in self._turns:
            self._turns[key] = itertools.cycle(range(len(options)))
        return options[next(self._turns[key])]

    def _fill(self, text, now, lang):
        period = period_of(now.hour, self.data['periods'])
        hour12 = now.hour % 12 or 12
        values = dict(
            time=now.strftime('%I:%M %p').lstrip('0'),
            time_ta=f'{TA_PERIOD[period]} {hour12} மணி {now.minute} நிமிஷம்' if now.minute else f'{TA_PERIOD[period]} {hour12} மணி',
            date=f'{now.day} {now.strftime("%B %Y")}', date_ta=f'{TA_MONTHS[now.month-1]} {now.day}',
            weekday=now.strftime('%A'), weekday_ta=TA_WEEKDAYS[now.weekday()],
            period=period, period_ta=TA_PERIOD[period], label='')
        return text.format(**values), any('{'+k in text for k in ('time', 'date', 'weekday', 'period'))

    def _speed(self, tone):
        scale = TONE_SPEED.get(tone, 1.0)
        return round(scale*1.3, 2) if time.monotonic() < self.slow_until else scale

    def _say(self, intent, options, lang, now, spec=None, key=None):
        spec = spec or {}
        text, dynamic = self._fill(self._pick(key or intent+lang, options), now, lang)
        tone = spec.get('tone', 'calm')
        return Reply(text, lang, intent, spec.get('gesture'), tone, self._speed(tone), spec.get('action'), not dynamic)

    def fallback(self, lang, now=None):
        return self._say('fallback', self.data['fallback'][lang], lang, now or datetime.now())

    def respond(self, match, now=None):
        now = now or datetime.now()
        lang = self.lang_lock or match.lang
        intents = self.data['intents']

        if match.decision == 'fallback':
            self.pending = None
            reply = self.fallback(lang, now)
            self.last = reply
            return reply

        if match.decision == 'confirm':
            self.pending = match.intent
            label = intents[match.intent]['label'][lang]
            text = self._pick('confirm'+lang, self.data['confirm'][lang]).format(label=label)
            return Reply(text, lang, 'confirm:'+match.intent, None, 'calm', self._speed('calm'), 'confirm')

        intent = match.intent
        if intent in ('yes', 'no') and self.pending:
            pending, self.pending = self.pending, None
            if intent == 'no':
                return self.fallback(lang, now)
            intent = pending
        else:
            self.pending = None

        spec = intents[intent]
        action = spec.get('action')
        if action == 'lang_ta':
            self.lang_lock = lang = 'ta'
        elif action == 'lang_en':
            self.lang_lock = lang = 'en'
        elif action == 'slower':
            self.slow_until = time.monotonic()+SLOW_FOR
        if action in ('repeat', 'slower') and self.last:
            prefix = self._say(intent, spec['reply'][lang], lang, now, spec).text
            last = self.last
            return Reply(f'{prefix.strip()} {last.text}'.strip(), last.lang, intent, last.gesture, last.tone,
                         self._speed(last.tone), action, False)

        if action == 'time_greeting':
            reply = self._time_greeting(match, spec, lang, now)
        else:
            reply = self._say(intent, spec['reply'][lang], lang, now, spec)
        if action not in ('stop', 'yes', 'no'):
            self.last = reply
        return reply

    def _time_greeting(self, match, spec, lang, now):
        actual = period_of(now.hour, self.data['periods'])
        heard = fold(match.text)
        said = next((p for p, words in PERIOD_WORDS.items() if any(fold(w) in heard for w in words)), actual)
        if said != actual and not (said == 'night' and actual == 'evening'):
            return self._say('greet_time', spec['reply_wrong_period'][lang], lang, now, spec, 'greet_wrong'+lang)
        return self._say('greet_time', spec['reply_by_period'][actual][lang], lang, now, spec, 'greet_'+actual+lang)
