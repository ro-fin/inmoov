"""Character modes: python -m unittest test_characters (from Head/voice, no models needed)."""
import unittest

import characters as ch

BASE = "Your name is Thing. You are a calm and gentle robot."


class CharacterTests(unittest.TestCase):
    def setUp(self):
        ch.set_active("calm")

    def test_starts_calm_and_calm_prompt_is_unchanged(self):
        self.assertEqual(ch.active(), "calm")
        self.assertEqual(ch.system_prompt(BASE), BASE)

    def test_switch_commands(self):
        for text, name in [("be aggressive", "aggressive"), ("Thing, be polite.", "polite"),
                           ("switch to strategic mode", "strategic"), ("Motivated mode!", "motivated"),
                           ("change into the positive character", "positive"),
                           ("act more optimistic please", "positive"), ("Hey Thing, become tough", "aggressive"),
                           ("go back to normal mode", "calm")]:
            ch.set_active("polite" if name == "calm" else "calm")
            self.assertTrue(ch.handle_command(text), text)
            self.assertEqual(ch.active(), name, text)

    def test_reset_and_ask(self):
        ch.handle_command("be aggressive")
        self.assertIn("aggressive", ch.handle_command("Which mode are you in?"))
        self.assertEqual(ch.active(), "aggressive")
        self.assertTrue(ch.handle_command("Thing, be yourself"))
        self.assertEqual(ch.active(), "calm")

    def test_ordinary_sentences_do_not_switch(self):
        for text in ["How can I be more positive at work?", "My boss is very aggressive",
                     "Tell me something motivating about robots", "look angry", "smile",
                     "What is a strategic plan?", "Be polite to the guests when they arrive tomorrow"]:
            self.assertIsNone(ch.handle_command(text), text)
            self.assertEqual(ch.active(), "calm", text)

    def test_character_prompt_keeps_identity_and_safety(self):
        ch.set_active("aggressive")
        prompt = ch.system_prompt(BASE)
        self.assertTrue(prompt.startswith(BASE))
        self.assertIn("never insult", prompt)
        self.assertIn("child", prompt)

    def test_faces_stay_inside_the_head_poses(self):
        for name in ch.CHARACTERS:
            ch.set_active(name)
            for base in ("calm", "happy", "sad", "focused", "surprised", "curious"):
                face = ch.emotion(base)
                self.assertTrue(face in ch.FACES or face == base, (name, base, face))
        ch.set_active("aggressive")
        self.assertEqual(ch.emotion("calm"), "concerned")
        ch.set_active("positive")
        self.assertEqual(ch.emotion("calm"), "happy")

    def test_voice_falls_back_to_the_users_choice(self):
        self.assertEqual(ch.voice("amy", {"amy", "k-fenrir"}), "amy")
        ch.set_active("aggressive")
        self.assertEqual(ch.voice("amy", {"amy", "k-fenrir"}), "k-fenrir")
        self.assertEqual(ch.voice("amy", {"amy"}), "amy")


if __name__ == "__main__":
    unittest.main()
