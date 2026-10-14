"""Voice assistant tests: matcher + replies. No microphone, speakers, models or servos."""
import json
import unittest
from datetime import datetime

from voice.evaluate import NOISE, run_text, turns
from voice.respond import Responder
from voice.text import fold
from voice.understand import Match, Understander

U = Understander()


def reply_to(r, text, now=datetime(2026, 10, 14, 10, 30)):
    return r.respond(U.match(text), now)


class Matcher(unittest.TestCase):
    def test_every_dialogue_turn_is_answered_correctly(self):
        for _, t in turns():
            m = U.match(t['say'])
            if t['expect'] == 'fallback':
                self.assertNotEqual(m.decision, 'accept', t['say'])
            else:
                self.assertEqual((m.intent, m.decision), (t['expect'], 'accept'), t['say'])

    def test_distorted_speech_never_triggers_a_wrong_action(self):
        stats, _ = run_text(U, show=False)
        wrong = sum(s.get('WRONG', 0) for s in stats.values())
        self.assertEqual(wrong, 0)

    def test_office_chatter_is_not_acted_on(self):
        for text in NOISE:
            self.assertNotEqual(U.match(text).decision, 'accept', text)

    def test_tamil_vowel_signs_survive_folding(self):
        # Vowel signs (ா, ை, ு) kept; look-alikes merged (ந->ன, ள->ல); pulli dropped.
        self.assertEqual(fold('நாளைக்கு'), 'னாலைககு')

    def test_wake_needs_the_name(self):
        self.assertEqual(U.match('hey mani').intent, 'wake')
        self.assertEqual(U.match('ஹே மணி').intent, 'wake')
        self.assertEqual(U.match('please').decision, 'fallback')

    def test_mani_enna_means_time_not_wake(self):
        self.assertEqual(U.match('மணி என்ன').intent, 'time_now')
        self.assertEqual(U.match('ippo mani enna').intent, 'time_now')

    def test_beginner_english(self):
        for text, intent in [('me want go boss room', 'place:boss_cabin'), ('you name what', 'who_are_you'),
                             ('boss cabin is where only', 'place:boss_cabin'), ('what is time now', 'time_now'),
                             ('i not understand again tell', 'repeat'), ('where toilet', 'where_unknown')]:
            self.assertEqual(U.match(text).intent, intent, text)

    def test_tamil_and_tanglish_get_tamil_answers(self):
        self.assertEqual(U.match('பாஸ் கேபின் எங்க இருக்கு').lang, 'ta')
        self.assertEqual(U.match('boss cabin enga irukku').lang, 'ta')
        self.assertEqual(U.match('where is the boss cabin').lang, 'en')

    def test_dataset_is_complete(self):
        for name, spec in U.data['intents'].items():
            self.assertIn('label', spec, name)
            for lang in ('en', 'ta'):
                self.assertIn(lang, spec['label'], name)
                if 'reply' in spec:
                    self.assertTrue(spec['reply'][lang], name)


class Replies(unittest.TestCase):
    def test_boss_cabin_answer(self):
        r = Responder(U.data)
        en = reply_to(r, 'where is the boss cabin')
        self.assertIn('third floor', en.text)
        self.assertIn('straight', en.text)
        self.assertEqual(en.gesture, 'point_ahead')
        ta = reply_to(r, 'பாஸ் கேபின் எங்க இருக்கு')
        self.assertIn('மூன்றாவது மாடி', ta.text)

    def test_time_greeting_follows_the_clock(self):
        r = Responder(U.data)
        self.assertIn('Good morning', reply_to(r, 'good morning', datetime(2026, 1, 1, 9)).text)
        wrong = reply_to(r, 'good morning', datetime(2026, 1, 1, 18, 5))
        self.assertIn('evening', wrong.text)
        self.assertIn('6:05 PM', wrong.text)

    def test_tamil_time_and_date(self):
        r = Responder(U.data)
        self.assertEqual(reply_to(r, 'இப்போ மணி என்ன', datetime(2026, 10, 14, 16, 35)).text,
                         'இப்போ மணி மாலை 4 மணி 35 நிமிஷம்.')
        self.assertIn('புதன்கிழமை', reply_to(r, 'இன்னைக்கு என்ன கிழமை', datetime(2026, 10, 14)).text)

    def test_repeat_and_slower(self):
        r = Responder(U.data)
        first = reply_to(r, 'where is the boss cabin')
        again = reply_to(r, 'say again')
        self.assertIn(first.text, again.text)
        slow = reply_to(r, 'speak slowly')
        self.assertIn(first.text, slow.text)
        self.assertGreater(slow.length_scale, 1.0)

    def test_confirmation_flow(self):
        r = Responder(U.data)
        ask = r.respond(Match('place:boss_cabin', 'confirm', .55, '', .1, 'en', 'boss cab'))
        self.assertIn('boss cabin', ask.text)
        yes = reply_to(r, 'yes')
        self.assertEqual(yes.intent, 'place:boss_cabin')
        r.respond(Match('place:boss_cabin', 'confirm', .55, '', .1, 'en', 'boss cab'))
        self.assertEqual(reply_to(r, 'no').intent, 'fallback')

    def test_language_lock(self):
        r = Responder(U.data)
        reply_to(r, 'speak in tamil')
        self.assertEqual(reply_to(r, 'where is the boss cabin').lang, 'ta')
        reply_to(r, 'speak in english')
        self.assertEqual(reply_to(r, 'பாஸ் கேபின் எங்க').lang, 'en')

    def test_no_reply_contains_servo_values(self):
        """The voice path may name gestures only; never pulses or pins."""
        text = json.dumps(U.data, ensure_ascii=False)
        for forbidden in ('"us"', '"pin"', 'min_us', 'max_us', 'pulse'):
            self.assertNotIn(forbidden, text)


if __name__ == '__main__':
    unittest.main()
