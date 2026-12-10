"""Behaviour engine (FULL_ROBOT_PLAN.md §5.5). Pure state machine: events and time in, intents out.

States: stopped, idle, attend, greet, converse, perform, mimic.
Arbitration: Stopped > stop word > safety caps (distance, perception loss) > Converse > Greet > Idle.

Inputs
    on_perception({"kind": "people", "count": n, "nearest": {"x", "y", "distance_m"}} | {"kind": "appeared"|"left"|"wave"|"hand_raised"}, now)
    on_voice({"kind": "listening"|"user_said"|"reply"|"emotion"|"speaking"|"speech_done", "text"?, "emotion"?}, now)
Output of tick(now): list of intents
    {"kind": "play", "name", "speed"} · {"kind": "stop_motion", "reason"} · {"kind": "speak", "text", "lang"}
    {"kind": "gaze", "x", "y"} · {"kind": "head_action", "action", ...} · {"kind": "set_listening", "on"}
Autonomy is off by default; while off tick() returns [] but the state is still tracked for display.
Stopped latches until arm(). The engine never touches hardware; the hub turns intents into motion/head calls.
"""
import re
import time

STATES = ('stopped', 'idle', 'attend', 'greet', 'converse', 'perform', 'mimic')

DEFAULTS = dict(
    greet_after_s=1.5,            # person present this long before the greeting
    new_person_gap_s=60.0,        # nobody seen this long -> the next person is "new"
    idle_after_s=20.0,            # nobody this long -> idle
    idle_breath_every_s=8.0,
    idle_motions=('idle_breath', 'waist_sway', 'torso_lean', 'torso_sway'),
    look_every_s=30.0,            # look_left / look_right alternate
    greeting_text='Vanakkam! Welcome.',
    greeting_lang='en',
    morning_motion='vanakkam',    # before noon_hour local time
    later_motion='hi',
    noon_hour=12,
    local_hour=None,              # callable(now) -> local hour 0..23; default time.localtime(now)
    speed=1.0,
    slow_distance_m=0.8,          # nearer -> slow_speed
    slow_speed=0.3,
    stop_distance_m=0.45,         # nearer -> arm motions stop, only close_allowed motions play
    close_allowed=('nod', 'look_left', 'look_right', 'smile', 'sad', 'surprised'),
    close_fallback='nod',         # played instead of a blocked motion (None = drop it)
    perception_timeout_s=3.0,     # person present but no people update this long -> treated as close
    greet_hold_s=6.0,
    converse_timeout_s=30.0,      # no voice event this long while conversing -> attend
    motion_durations=None,        # {name: seconds}; unknown motions assume default_motion_s
    default_motion_s=10.0,
    gesture_cooldown_s=5.0,       # wave / hand_raised responses
    emotion_motions={'happy': 'smile', 'joy': 'smile', 'excited': 'smile', 'sad': 'sad',
                     'surprised': 'surprised', 'surprise': 'surprised'},
    default_reply_motion='nod',
    keyword_motions=((r'\b(hello|hi|vanakkam)\b|வணக்கம்', 'wave_right'),
                     (r'\bleft\b', 'look_left'),
                     (r'\bright\b', 'look_right')),
    stop_words=r'\bstop\b|நிறுத்து',
    perform_aliases={'vanakkam': 'vanakkam', 'hi': 'hi', 'wave': 'wave_right', 'go left': 'go_left',
                     'nod': 'nod', 'smile': 'smile', 'sad face': 'sad', 'surprise': 'surprised',
                     'fist': 'fist', 'open hands': 'open_hands', 'look left': 'look_left',
                     'look right': 'look_right'},
)


class BehaviorEngine:
    def __init__(self, config=None):
        cfg = dict(DEFAULTS)
        cfg.update(config or {})
        cfg['close_allowed'] = set(cfg['close_allowed'])
        cfg['motion_durations'] = dict(cfg['motion_durations'] or {})
        self.cfg = cfg
        self._stop_rx = re.compile(cfg['stop_words'], re.IGNORECASE)
        self._keywords = [(re.compile(rx, re.IGNORECASE), name) for rx, name in cfg['keyword_motions']]
        aliases = sorted(cfg['perform_aliases'].items(), key=lambda kv: -len(kv[0]))
        self._perform_rx = [(re.compile(r'\b(?:show|do|perform)\b(?: me)?(?: (?:a|an|the|your))? ' + re.escape(k) + r'\b',
                                        re.IGNORECASE), v) for k, v in aliases]
        self.autonomy = False
        self.state_name, self.since = 'idle', None
        self.present, self.present_since, self.last_seen = False, None, None
        self.greet_pending, self.last_greet = False, None
        self.nearest, self.people_at = None, None
        self.stop_reason = None
        self._pending = []
        self._active = None            # (motion name, until)
        self._close = False
        self._turn_played, self._reply_text, self._emotion = False, '', None
        self._voice_at = None
        self._perform_until = None
        self._last_gesture = None
        self._next_breath = self._next_look = None
        self._look_index = 0
        self._idle_index = 0

    # ------------------------------------------------------------------ helpers
    def _start(self, now):
        if self.since is None:
            self.since = now
            self._anchor_idle(now)

    def _anchor_idle(self, now):
        self._idle_index = 0
        self._next_breath = now + self.cfg['idle_breath_every_s']
        self._next_look = now + self.cfg['look_every_s']

    def _enter(self, state, now):
        if state == self.state_name:
            return
        self.state_name, self.since = state, now
        if state == 'idle':
            self._anchor_idle(now)
            self._push(kind='head_action', action='autoblink', on=True)
        if state != 'converse':
            self._turn_played, self._reply_text, self._emotion = False, '', None

    def _push(self, **intent):
        self._pending.append(intent)

    def _duration(self, name):
        return self.cfg['motion_durations'].get(name, self.cfg['default_motion_s'])

    def _rest_state(self):
        return 'attend' if self.present else 'idle'

    def _choose_reply_motion(self):
        for rx, name in self._keywords:
            if rx.search(self._reply_text or ''):
                return name
        emotion = (self._emotion or '').strip().lower()
        return self.cfg['emotion_motions'].get(emotion, self.cfg['default_reply_motion'])

    def greeting_motion(self, now):
        hour_fn = self.cfg['local_hour'] or (lambda t: time.localtime(t).tm_hour)
        return self.cfg['morning_motion'] if hour_fn(now) < self.cfg['noon_hour'] else self.cfg['later_motion']

    # ------------------------------------------------------------------ inputs
    def on_perception(self, event, now):
        self._start(now)
        kind = event.get('kind')
        if kind == 'people':
            self.people_at = now
            count = event.get('count') or 0
            nearest = event.get('nearest')
            self.nearest = nearest if count > 0 and isinstance(nearest, dict) else None
            self._seen(now) if count > 0 else self._gone(now)
        elif kind == 'appeared':
            self._seen(now)
        elif kind == 'left':
            self._gone(now)
        elif kind in ('wave', 'hand_raised'):
            if self.present:
                self.last_seen = now
            if self.state_name in ('attend', 'greet') and self.present and (
                    self._last_gesture is None or now - self._last_gesture >= self.cfg['gesture_cooldown_s']):
                self._last_gesture = now
                self._push(kind='play', name='wave_right' if kind == 'wave' else 'nod')

    def _seen(self, now):
        if not self.present:
            gap = self.cfg['new_person_gap_s']
            self.greet_pending = self.last_seen is None or now - self.last_seen >= gap
            self.present, self.present_since = True, now
            if self.state_name == 'idle':
                self._enter('attend', now)
            if self.state_name != 'stopped':
                self._push(kind='set_listening', on=True)
        self.last_seen = now

    def _gone(self, now):
        if self.present:
            self.present, self.last_seen = False, now
            self.greet_pending, self.nearest = False, None
            if self.state_name not in ('stopped', 'converse'):
                self._push(kind='set_listening', on=False)

    def on_voice(self, event, now):
        self._start(now)
        kind, text = event.get('kind'), event.get('text') or ''
        if kind == 'user_said' and self._stop_rx.search(text):
            self.stop(now, 'stop word')
            return
        if self.state_name in ('stopped', 'mimic'):
            return
        self._voice_at = now
        if kind == 'emotion':
            self._emotion = event.get('emotion') or self._emotion
            return
        if kind == 'user_said':
            for rx, name in self._perform_rx:
                if rx.search(text):
                    self.perform(name, now)
                    return
            self._enter('converse', now)
            self._turn_played = False
        elif kind == 'listening':
            self._enter('converse', now)
            self._turn_played, self._reply_text, self._emotion = False, '', None
            self._push(kind='play', name='listen')
        elif kind in ('reply', 'speaking'):
            self._enter('converse', now)
            if text:
                self._reply_text = text
            if event.get('emotion'):
                self._emotion = event['emotion']
            if not self._turn_played and (kind == 'speaking' or self._reply_text or self._emotion):
                self._turn_played = True
                self._push(kind='play', name=self._choose_reply_motion())
        elif kind == 'speech_done':
            if self.state_name == 'converse':
                self._enter('attend', now)
        else:
            return
        self.greet_pending = False   # whoever is talking to the robot needs no separate greeting

    # ------------------------------------------------------------------ operator
    def set_autonomy(self, on, now):
        self._start(now)
        self.autonomy = bool(on)
        self._pending = [i for i in self._pending if i['kind'] == 'stop_motion']
        self._active = None
        if self.state_name == 'idle':
            self._anchor_idle(now)

    def stop(self, now, reason='stop'):
        """STOP button, stop word or link fault. Latches until arm()."""
        self._start(now)
        self._pending = [dict(kind='stop_motion', reason=reason)]
        self._active, self.stop_reason = None, reason
        self.greet_pending = False
        self.state_name, self.since = 'stopped', now

    def arm(self, now):
        if self.state_name != 'stopped':
            return False
        self.stop_reason = None
        self._pending = []
        self.state_name = None
        self._enter(self._rest_state(), now)
        return True

    def set_mimic(self, on, now):
        self._start(now)
        if self.state_name == 'stopped':
            return False
        if on and self.state_name != 'mimic':
            self._push(kind='stop_motion', reason='mimic')
            self._active = None
            self._enter('mimic', now)
            self._push(kind='head_action', action='mimic', on=True)
        elif not on and self.state_name == 'mimic':
            self._push(kind='head_action', action='mimic', on=False)
            self._enter(self._rest_state(), now)
        return True

    def perform(self, name, now):
        self._start(now)
        if self.state_name in ('stopped', 'mimic'):
            return False
        self._enter('perform', now)
        self._perform_until = now + self._duration(name)
        self._push(kind='play', name=name)
        return True

    # ------------------------------------------------------------------ tick
    def _caps(self, now):
        distance = (self.nearest or {}).get('distance_m') if self.present else None
        stale = self.present and self.people_at is not None and now - self.people_at > self.cfg['perception_timeout_s']
        close = stale or (isinstance(distance, (int, float)) and distance < self.cfg['stop_distance_m'])
        slow = close or (isinstance(distance, (int, float)) and distance < self.cfg['slow_distance_m'])
        return close, (self.cfg['slow_speed'] if slow else self.cfg['speed']), stale

    def tick(self, now):
        self._start(now)
        cfg = self.cfg
        if self.state_name == 'stopped':
            out, self._pending = self._pending, []
            return out if self.autonomy else []
        close, speed, stale = self._caps(now)
        generated = []
        if self._active and now >= self._active[1]:
            self._active = None
        if close and not self._close and self._active and self._active[0] not in cfg['close_allowed']:
            generated.append(dict(kind='stop_motion', reason='perception lost' if stale else 'person too close'))
            self._active = None
        self._close = close

        state = self.state_name
        if state == 'converse' and self._voice_at is not None and now - self._voice_at > cfg['converse_timeout_s']:
            self._enter('attend', now)
        elif state == 'greet' and now - self.since >= cfg['greet_hold_s']:
            self._enter('attend', now)
        elif state == 'perform' and self._perform_until is not None and now >= self._perform_until:
            self._enter(self._rest_state(), now)
        if (self.greet_pending and self.present and self.state_name in ('idle', 'attend')
                and now - self.present_since >= cfg['greet_after_s']):
            self.greet_pending, self.last_greet = False, now
            self._enter('greet', now)
            generated.append(dict(kind='play', name=self.greeting_motion(now)))
            generated.append(dict(kind='speak', text=cfg['greeting_text'], lang=cfg['greeting_lang']))
        if self.state_name == 'attend' and not self.present:
            gone_since = self.last_seen if self.last_seen is not None else self.since
            if now - gone_since >= cfg['idle_after_s']:
                self._enter('idle', now)
        if self.state_name == 'idle':
            if now >= self._next_look:
                generated.append(dict(kind='play', name=('look_left', 'look_right')[self._look_index % 2]))
                self._look_index += 1
                while self._next_look <= now:
                    self._next_look += cfg['look_every_s']
                while self._next_breath <= now:
                    self._next_breath += cfg['idle_breath_every_s']
            elif now >= self._next_breath:
                cycle = cfg['idle_motions'] or ('idle_breath',)
                generated.append(dict(kind='play', name=cycle[self._idle_index % len(cycle)]))
                self._idle_index += 1
                while self._next_breath <= now:
                    self._next_breath += cfg['idle_breath_every_s']
        if self.state_name in ('attend', 'greet', 'converse') and self.present and self.nearest and not stale:
            x, y = self.nearest.get('x'), self.nearest.get('y')
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                generated.append(dict(kind='gaze', x=min(1.0, max(0.0, x)), y=min(1.0, max(0.0, y))))

        intents, self._pending = self._pending + generated, []
        if not self.autonomy:
            return []
        out = []
        for intent in intents:
            if intent['kind'] == 'play':
                name = intent['name']
                if close and name not in cfg['close_allowed']:
                    name = cfg['close_fallback'] if cfg['close_fallback'] in cfg['close_allowed'] else None
                    if name is None:
                        continue
                out.append(dict(kind='play', name=name, speed=speed))
                self._active = (name, now + self._duration(name))
            else:
                out.append(intent)
        return out

    def state(self):
        return dict(state=self.state_name, since=self.since, person_present=self.present,
                    last_greet=self.last_greet, autonomy=self.autonomy)
