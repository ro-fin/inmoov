"""PC agent: venv\\Scripts\\python.exe -m unittest test_pc_agent (from Head/voice).
Tools and Gemini are faked: nothing opens, types or shuts down while testing."""
import copy
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import pc_agent as pa


def call(tool, **args):
    return {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": tool, "args": args}, "thoughtSignature": "sig-" + tool}]}}]}


def say(text):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]}


class FakeGemini:
    def __init__(self, *replies, fail=None):
        self.replies, self.fail, self.bodies, self.models = list(replies), fail or {}, [], []

    def __call__(self, model, body):
        self.models.append(model)
        if model in self.fail:
            raise self.fail[model]
        self.bodies.append(copy.deepcopy(body))
        return self.replies.pop(0)


class AgentTests(unittest.TestCase):
    def setUp(self):
        pa.configure("test-key", "model-a", "model-b")
        pa.clear_pending()
        self.ran = []
        fake = lambda name: (lambda **a: self.ran.append((name, a)) or f"{name} ok")
        self.tools = mock.patch.dict(pa.TOOLS, {
            n: (fake(n),) + pa.TOOLS[n][1:] for n in ("open_app", "type_text", "power", "close_app")})
        self.tools.start()

    def tearDown(self):
        self.tools.stop()
        pa.clear_pending()

    # ----- routing
    def test_routing(self):
        self.assertTrue(pa.compound("close chrome and open notepad"))
        self.assertTrue(pa.compound("Thing, open notepad then type hello"))
        self.assertFalse(pa.compound("open notepad"))
        self.assertTrue(pa.wants("open notepad"))
        self.assertTrue(pa.wants("can you minimize chrome"))
        self.assertTrue(pa.wants("what's on my screen?"))
        self.assertTrue(pa.wants("set a timer for 5 minutes"))
        self.assertFalse(pa.wants("tell me a joke"))
        self.assertFalse(pa.wants("how are you"))
        pa.configure("", "model-a")
        self.assertFalse(pa.wants("open notepad"))

    # ----- agent loop
    def test_chains_steps_and_keeps_thought_signatures(self):
        g = FakeGemini(call("open_app", name="notepad"), call("type_text", text="milk\neggs"),
                       say("Your list is in Notepad."))
        steps = []
        with mock.patch.object(pa, "_post", g):
            out = pa.run("open notepad and write milk and eggs", "SYSTEM", on_step=steps.append)
        self.assertEqual(out, "Your list is in Notepad.")
        self.assertEqual([n for n, _ in self.ran], ["open_app", "type_text"])
        self.assertEqual(steps, ["Opening notepad", "Typing"])
        echoed = g.bodies[1]["contents"][-2]["parts"][0]
        self.assertEqual(echoed["thoughtSignature"], "sig-open_app")
        answer = g.bodies[1]["contents"][-1]["parts"][0]["functionResponse"]
        self.assertEqual(answer, {"name": "open_app", "response": {"result": "open_app ok"}})
        self.assertIn("PC CONTROL", g.bodies[0]["system_instruction"]["parts"][0]["text"])

    def test_risky_tool_waits_for_a_spoken_yes(self):
        with mock.patch.object(pa, "_post", FakeGemini(call("power", action="shutdown"))):
            out = pa.run("shut down the computer", "SYSTEM")
        self.assertEqual(out, "Shall I shut down the computer? Say yes or no.")
        self.assertEqual(self.ran, [])
        self.assertTrue(pa.pending_text())
        self.assertEqual(pa.answer_pending("no thanks"), "Okay, I will leave it.")
        self.assertEqual(self.ran, [])
        with mock.patch.object(pa, "_post", FakeGemini(call("power", action="shutdown"))):
            pa.run("shut down", "SYSTEM")
        self.assertEqual(pa.answer_pending("Thing, yes do it"), "power ok")
        self.assertEqual(self.ran, [("power", {"action": "shutdown"})])
        self.assertIsNone(pa.answer_pending("yes"))       # nothing pending any more

    def test_lock_needs_no_confirmation_and_unrelated_reply_lapses(self):
        with mock.patch.object(pa, "_post", FakeGemini(call("close_app", name="chrome"))):
            pa.run("close chrome", "SYSTEM")
        self.assertIsNone(pa.answer_pending("what's the weather"))
        self.assertEqual(pa.pending_text(), "")
        with mock.patch.object(pa, "_post", FakeGemini(call("power", action="lock"), say("Locked."))):
            self.assertEqual(pa.run("lock the pc", "SYSTEM"), "Locked.")
        self.assertEqual(self.ran, [("power", {"action": "lock"})])

    def test_busy_model_falls_back_and_offline_returns_none(self):
        busy = urllib.error.HTTPError("u", 429, "busy", {}, None)
        g = FakeGemini(say("Hello."), fail={"model-a": busy})
        with mock.patch.object(pa, "_post", g):
            self.assertEqual(pa.run("open notepad", "SYSTEM"), "Hello.")
        self.assertEqual(g.models, ["model-a", "model-b"])
        offline = FakeGemini(fail={"model-a": urllib.error.URLError("no network")})
        with mock.patch.object(pa, "_post", offline):
            self.assertIsNone(pa.run("open notepad", "SYSTEM"))

    # ----- safety guards (real tool functions, nothing reaches Windows)
    def test_shells_and_programs_are_refused(self):
        for name in ("powershell", "Command Prompt", "windows terminal", "regedit"):
            self.assertTrue(pa.t_open_app(name).startswith("Refused"), name)
        self.assertTrue(pa.t_open_file(r"C:\Windows\notepad.exe").startswith("Refused"))
        with tempfile.NamedTemporaryFile(suffix=".bat", delete=False, dir=Path.home() / "AppData" / "Local" / "Temp") as f:
            bat = f.name
        try:
            self.assertTrue(pa.t_open_file(bat).startswith("Refused"))
        finally:
            Path(bat).unlink()
        for keys in ("win+r", "Windows + X", "ctrl+shift+esc"):
            self.assertTrue(pa.t_press_keys(keys).startswith("Refused"), keys)

    def test_never_types_into_a_command_window(self):
        with mock.patch.object(pa, "_foreground_unsafe", return_value="a command window"), \
                mock.patch.object(pa, "_send") as send:
            self.assertTrue(pa.t_type_text("del *").startswith("Refused"))
            self.assertTrue(pa.t_press_keys("enter").startswith("Refused"))
        send.assert_not_called()

    def test_declarations_are_valid_for_gemini(self):
        for d in pa.declarations():
            self.assertRegex(d["name"], r"^[a-z_]+$")
            if "parameters" in d:
                p = d["parameters"]
                self.assertEqual(p["type"], "object")
                self.assertTrue(set(p["required"]) <= set(p["properties"]), d["name"])
                for prop in p["properties"].values():
                    self.assertNotIn("opt", prop)


if __name__ == "__main__":
    unittest.main()
