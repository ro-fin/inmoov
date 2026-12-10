import unittest

from behavior.engine import BehaviorEngine


def people(n=1, x=0.5, y=0.4, d=1.5):
    return dict(kind='people', count=n, nearest=dict(x=x, y=y, distance_m=d) if n else None)


def kinds(intents, kind):
    return [i for i in intents if i['kind'] == kind]


def plays(intents):
    return [i['name'] for i in intents if i['kind'] == 'play']


class Rig:
    """Feeds people updates every 0.5 s like the perception service and collects intents."""

    def __init__(self, hour=10, autonomy=True, **config):
        self.engine = BehaviorEngine(dict(local_hour=lambda now: hour, **config))
        self.engine.set_autonomy(autonomy, 0.0)
        self.t = 0.0

    def run(self, seconds, event=None, dt=0.05):
        out, end = [], self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + dt, 4)
            if event is not None and abs(self.t * 2 - round(self.t * 2)) < 1e-6:
                self.engine.on_perception(event, self.t)
            out += self.engine.tick(self.t)
        return out

    def voice(self, kind, **extra):
        self.engine.on_voice(dict(kind=kind, **extra), self.t)
        return self.engine.tick(self.t)


class AutonomyTest(unittest.TestCase):
    def test_off_by_default_and_silent_but_tracking(self):
        engine = BehaviorEngine(dict(local_hour=lambda now: 9))
        self.assertFalse(engine.state()['autonomy'])
        out = []
        for i in range(1, 200):
            t = i * 0.05
            engine.on_perception(people(), t)
            out += engine.tick(t)
        self.assertEqual(out, [])
        self.assertEqual(engine.state()['state'], 'attend')   # greeted (state only) 1.5 s after arrival, held 6 s
        self.assertEqual(engine.state()['last_greet'], 1.55)
        self.assertTrue(engine.state()['person_present'])


class GreetTest(unittest.TestCase):
    def test_greet_after_1_5_s_once_per_person(self):
        rig = Rig(hour=9)
        self.assertEqual(plays(rig.run(1.0, people())), [])
        out = rig.run(1.0, people())
        self.assertEqual(plays(out), ['vanakkam'])
        self.assertEqual(kinds(out, 'speak'), [dict(kind='speak', text='Vanakkam! Welcome.', lang='en')])
        self.assertEqual(rig.engine.state()['state'], 'greet')
        self.assertEqual(plays(rig.run(10, people())), [])          # still the same person
        self.assertEqual(rig.engine.state()['state'], 'attend')
        rig.run(30, people(0))                                       # away 30 s: same person on return
        self.assertEqual(plays(rig.run(5, people())), [])
        rig.run(61, people(0))                                       # away >= 60 s: new person
        self.assertEqual(kinds(rig.run(5, people()), 'speak')[0]['text'], 'Vanakkam! Welcome.')

    def test_time_of_day_greeting_and_config(self):
        self.assertEqual(plays(Rig(hour=11).run(3, people())), ['vanakkam'])
        self.assertEqual(plays(Rig(hour=12).run(3, people())), ['hi'])
        out = Rig(hour=18, greeting_text='Hello!', greeting_lang='ta').run(3, people())
        self.assertEqual(kinds(out, 'speak')[0], dict(kind='speak', text='Hello!', lang='ta'))

    def test_brief_presence_is_not_greeted(self):
        rig = Rig()
        rig.run(1.0, people())
        self.assertEqual(plays(rig.run(5, people(0))), [])

    def test_gaze_follows_nearest_face(self):
        rig = Rig()
        out = rig.run(1.0, people(x=0.2, y=0.7))
        self.assertTrue(kinds(out, 'gaze'))
        self.assertEqual(kinds(out, 'gaze')[-1], dict(kind='gaze', x=0.2, y=0.7))
        self.assertIn(dict(kind='set_listening', on=True), out)


class ConverseTest(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.rig.run(8, people())   # greeted, back to attend

    def test_flow(self):
        out = self.rig.voice('listening')
        self.assertEqual(self.rig.engine.state()['state'], 'converse')
        self.assertEqual(plays(out), ['listen'])
        self.assertTrue(kinds(out, 'gaze'))
        self.rig.voice('user_said', text='how are you')
        self.rig.voice('emotion', emotion='happy')
        self.assertEqual(plays(self.rig.voice('reply', text='I am well, thank you.')), ['smile'])
        self.assertEqual(plays(self.rig.voice('speaking')), [])   # one motion per turn
        self.rig.voice('speech_done')
        self.assertEqual(self.rig.engine.state()['state'], 'attend')

    def test_motion_choice(self):
        cases = [(dict(text='Hello there!'), 'wave_right'), (dict(text='Vanakkam friend'), 'wave_right'),
                 (dict(text='The door is on your left'), 'look_left'), (dict(text='Turn right here'), 'look_right'),
                 (dict(text='Oh no.', emotion='sad'), 'sad'), (dict(text='Wow', emotion='surprised'), 'surprised'),
                 (dict(text='Paris is the capital.'), 'nod')]
        for event, expected in cases:
            self.rig.voice('listening')
            self.assertEqual(plays(self.rig.voice('reply', **event)), [expected], event)
            self.rig.voice('speech_done')

    def test_speaking_without_reply_still_moves(self):
        self.rig.voice('listening')
        self.assertEqual(plays(self.rig.voice('speaking')), ['nod'])

    def test_converse_beats_greeting(self):
        rig = Rig()
        rig.run(0.5, people())
        rig.voice('listening')
        out = rig.run(3, people())
        self.assertNotIn('speak', [i['kind'] for i in out])
        self.assertEqual(rig.engine.state()['state'], 'converse')

    def test_show_command_performs(self):
        out = self.rig.voice('user_said', text='show me a fist')
        self.assertEqual(plays(out), ['fist'])
        self.assertEqual(self.rig.engine.state()['state'], 'perform')


class StopTest(unittest.TestCase):
    def test_stop_word_latches_until_arm(self):
        for text in ('Stop!', 'please stop moving', 'நிறுத்து'):
            rig = Rig()
            rig.run(8, people())
            out = rig.voice('user_said', text=text)
            self.assertEqual(out, [dict(kind='stop_motion', reason='stop word')])
            self.assertEqual(rig.engine.state()['state'], 'stopped')
            self.assertEqual(rig.voice('listening'), [])
            self.assertEqual(rig.run(100, people(0)), [])
            self.assertEqual(rig.engine.state()['state'], 'stopped')
            self.assertTrue(rig.engine.arm(rig.t))
            self.assertEqual(rig.engine.state()['state'], 'idle')

    def test_reply_mentioning_stop_is_not_a_stop(self):
        rig = Rig()
        rig.run(8, people())
        rig.voice('reply', text='The bus stop is near.')
        self.assertEqual(rig.engine.state()['state'], 'converse')


class SafetyCapTest(unittest.TestCase):
    def test_slow_when_near(self):
        out = Rig(hour=9).run(3, people(d=0.7))
        self.assertEqual([(i['name'], i['speed']) for i in kinds(out, 'play')], [('vanakkam', 0.3)])
        out = Rig(hour=9).run(3, people(d=1.2))
        self.assertEqual([(i['name'], i['speed']) for i in kinds(out, 'play')], [('vanakkam', 1.0)])

    def test_within_reach_only_head_motions(self):
        out = Rig(hour=9).run(3, people(d=0.4))
        self.assertEqual([(i['name'], i['speed']) for i in kinds(out, 'play')], [('nod', 0.3)])

    def test_arm_motion_stopped_when_person_comes_close(self):
        rig = Rig(hour=9)
        self.assertEqual(plays(rig.run(2, people(d=1.0))), ['vanakkam'])
        out = rig.run(0.5, people(d=0.4))
        self.assertEqual(kinds(out, 'stop_motion'), [dict(kind='stop_motion', reason='person too close')])

    def test_head_motion_not_stopped_when_close(self):
        rig = Rig()
        rig.run(8, people(d=1.0))
        rig.voice('listening')
        rig.voice('reply', text='Paris.')
        self.assertEqual(kinds(rig.run(0.5, people(d=0.4)), 'stop_motion'), [])

    def test_perception_loss_blocks_arms(self):
        rig = Rig(hour=9)
        rig.run(2, people(d=1.0))
        out = rig.run(4)    # no updates for 4 s
        self.assertEqual(kinds(out, 'stop_motion'), [dict(kind='stop_motion', reason='perception lost')])
        self.assertEqual(kinds(rig.run(1), 'gaze'), [])


class IdleTest(unittest.TestCase):
    def test_idle_schedule(self):
        rig = Rig(hour=9)
        rig.run(8, people())
        out = rig.run(19.9, people(0))
        self.assertEqual(rig.engine.state()['state'], 'attend')
        self.assertEqual(plays(out), [])
        rig.run(0.7, people(0))     # last seen at 8.5 s (first empty people update) -> idle at 28.5 s
        self.assertEqual(rig.engine.state()['state'], 'idle')
        start = rig.engine.state()['since']
        timed = []
        while rig.t < start + 70:
            rig.t = round(rig.t + 0.05, 4)
            for name in plays(rig.engine.tick(rig.t)):
                timed.append((round(rig.t - start, 2), name))
        self.assertEqual(timed, [(8.0, 'idle_breath'), (16.0, 'waist_sway'), (24.0, 'torso_lean'),
                                 (30.0, 'look_left'), (32.0, 'torso_sway'), (40.0, 'idle_breath'),
                                 (48.0, 'waist_sway'), (56.0, 'torso_lean'), (60.0, 'look_right'),
                                 (64.0, 'torso_sway')])

    def test_person_returns_from_idle_to_attend(self):
        rig = Rig()
        rig.run(25, people(0))
        self.assertEqual(rig.engine.state()['state'], 'idle')
        rig.run(0.5, people())
        self.assertEqual(rig.engine.state()['state'], 'attend')


if __name__ == '__main__':
    unittest.main()
