"""Unit tests for head_agent.py - fake serial + fake IRIS, no hardware.

Run from Head/bridge:  python -m unittest -v
(needs neither pyserial nor websockets)."""
import io
import json
import math
import struct
import threading
import unittest
import urllib.error
import urllib.request
import wave

import head_agent as ha

BANNER = ["EYE CALIBRATION LOADED FROM EEPROM",
          "READY calibrated 16-servo face - outputs OFF",
          "EYE CAL: S 0..7 select | ARM | + | - | M pulse",
          "A endpoint-A | R rest | B endpoint-B | SHOW | ALL | SAVE | OFF"]
CSV_ROWS = {0: (1072, 1412, 1877), 1: (1715, 1545, 1375), 2: (1257, 1482, 1742), 3: (1742, 1472, 1187),
            4: (1367, 1367, 1527), 5: (1623, 1623, 1453), 6: (1520, 1520, 1420), 7: (1287, 1287, 1592)}


class FakeSerial:
    """Records every line written; answers ALL with an EEPROM table."""

    def __init__(self, rows=None, banner=BANNER):
        self.rows = dict(CSV_ROWS if rows is None else rows)
        self.incoming = list(banner)
        self.lines = []
        self.closed = False

    def write(self, data):
        if self.closed:
            raise OSError("port closed")
        for line in data.decode("ascii").splitlines():
            self.lines.append(line)
            if line == "ALL":
                self.incoming.append("CH,endpointA_us,rest_us,endpointB_us")
                self.incoming += [f"{ch},{a},{r},{b}" for ch, (a, r, b) in sorted(self.rows.items())]

    def readline(self):
        return (self.incoming.pop(0) + "\r\n").encode() if self.incoming else b""

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def make_agent(rows=None, **overrides):
    config = dict(ha.DEFAULT_CONFIG, port="FAKE", banner_timeout_s=0.3, all_timeout_s=0.3,
                  token="test-token", **overrides)
    ports = []

    def factory(port, baud):
        ports.append(FakeSerial(rows))
        return ports[-1]

    clock = FakeClock()
    agent = ha.HeadAgent(config, ha.load_calibration(ha.DEFAULT_CSV, True), factory, clock=clock,
                         log=lambda *a: None)
    return agent, ports, clock


def ticks(agent, clock, n, step=0.05):
    for _ in range(n):
        agent.tick()
        clock.advance(step)


class ConnectTests(unittest.TestCase):
    def test_connect_sends_only_all(self):
        agent, ports, clock = make_agent()
        self.assertEqual(agent.connect_serial(), "ready")
        self.assertIn("READY calibrated 16-servo face", agent.status()["serial"]["banner"])
        ticks(agent, clock, 100)          # 5 s of ticks, incl. watchdog period
        self.assertEqual(ports[0].lines, ["ALL"])
        self.assertEqual(agent.status()["outputs"], "off")
        self.assertTrue(all(c["commandUs"] is None for c in agent.status()["channels"]))

    def test_mismatch_refuses_moves(self):
        rows = dict(CSV_ROWS)
        rows[1] = (1650, 1475, 1315)      # an older EEPROM table
        agent, ports, clock = make_agent(rows)
        self.assertEqual(agent.connect_serial(), "calibration_mismatch")
        with self.assertRaises(ha.ApiError) as ctx:
            agent.pose({"jaw": 0.5})
        self.assertEqual(ctx.exception.status, 409)
        for action in ("smile", "blink", "neutral", "autoblink_on"):
            with self.assertRaises(ha.ApiError):
                agent.action(action)
        agent.handle_iris_message({"type": "head_jaw", "level": 0.8})
        ticks(agent, clock, 20)
        self.assertEqual(ports[0].lines, ["ALL"])
        report = agent.status()["calibration"]
        self.assertEqual(len(report["csv"]), 8)
        self.assertEqual(len(report["eeprom"]), 8)
        self.assertTrue(any(m.startswith("CH1:") for m in report["mismatches"]))
        # STOP is still allowed and sends only 0
        agent.action("off")
        self.assertEqual(ports[0].lines, ["ALL", "0"])

    def test_i2c_fault_banner(self):
        agent, ports, _ = make_agent()
        agent.serial_factory = lambda p, b: ports.append(FakeSerial(banner=["I2C FAULT: cut servo power and check wiring."])) or ports[-1]
        self.assertEqual(agent.connect_serial(), "fault")
        self.assertEqual(ports[-1].lines, [])


class PoseTests(unittest.TestCase):
    def setUp(self):
        self.agent, self.ports, self.clock = make_agent()
        self.agent.connect_serial()
        self.ser = self.ports[0]

    def moves(self):
        return [line for line in self.ser.lines if line.startswith("C")]

    def test_conversion_a_to_b_including_reversed(self):
        cal = self.agent.cal
        self.assertEqual(cal[1].pulse_at(0.0), 1715)
        self.assertEqual(cal[1].pulse_at(1.0), 1375)
        self.assertEqual(cal[1].pulse_at(0.5), 1545)
        self.assertEqual(cal[11].pulse_at(0.3), 1420)
        self.assertEqual(cal[0].pulse_at(1.0), 1877)
        result = self.agent.pose({"eyeLeftY": 1.0})
        self.assertEqual(result, {"accepted": 1, "clamped": []})
        ticks(self.agent, self.clock, 10)
        self.assertEqual(self.moves(), ["C1 1505", "C1 1465", "C1 1425", "C1 1385", "C1 1375"])

    def test_clamping_and_unknown_ids(self):
        result = self.agent.pose({"jaw": 1.7, "nose": -0.5})
        self.assertEqual(sorted(result["clamped"]), ["jaw", "nose"])
        self.assertEqual(self.agent.targets[11], 1700)
        self.assertEqual(self.agent.targets[10], 1366)
        with self.assertRaises(ha.ApiError) as ctx:
            self.agent.pose({"neck": 0.5})
        self.assertEqual(ctx.exception.status, 400)
        # expression pulses outside the CSV are clamped (skills.py SURPRISE 9:1700 -> 1670)
        out = self.agent.action("surprised")
        self.assertIn("browRight", out["clamped"])
        ticks(self.agent, self.clock, 40)
        for line in self.moves():
            ch, us = (int(x) for x in line[1:].split())
            item = self.agent.cal[ch]
            self.assertTrue(item.lo <= us <= item.hi, line)

    def test_rate_limit(self):
        self.agent.pose({"jaw": 1.0, "lidLeftUpper": 1.0, "eyeLeftX": 1.0})
        self.agent.tick()
        self.assertEqual(sorted(self.moves()), ["C0 1452", "C11 1420", "C4 1527"])
        ticks(self.agent, self.clock, 5)
        jaw = [line for line in self.moves() if line.startswith("C11 ")]
        self.assertEqual(jaw, ["C11 1420", "C11 1540", "C11 1660", "C11 1700"])
        eye = [int(line.split()[1]) for line in self.moves() if line.startswith("C0 ")]
        steps = [b - a for a, b in zip([1412] + eye, eye)]
        self.assertTrue(all(0 < s <= 40 for s in steps), steps)

    def test_configurable_step(self):
        agent, ports, clock = make_agent(max_step_us={"default": 10, "jaw": 50, "lids": 160})
        agent.connect_serial()
        agent.pose({"jaw": 1.0})
        agent.tick()
        self.assertEqual(ports[0].lines[-1], "C11 1350")

    def test_watchdog_neutral_then_autoblink(self):
        self.agent.pose({"jaw": 0.5})
        ticks(self.agent, self.clock, 10)            # 0.5 s
        self.agent.note_hub()                        # heartbeat keeps it alive
        ticks(self.agent, self.clock, 50)            # 2.5 s
        self.assertNotIn("2", self.ser.lines)
        ticks(self.agent, self.clock, 12)            # > 3 s since last contact
        self.assertEqual(self.ser.lines[-2:], ["2", "A1"])
        count = len(self.ser.lines)
        ticks(self.agent, self.clock, 100)
        self.assertEqual(len(self.ser.lines), count)  # fires once per idle period
        self.assertEqual(self.agent.status()["outputs"], "on")

    def test_off_sends_zero(self):
        self.agent.pose({"jaw": 0.5})
        self.agent.tick()
        out = self.agent.action("off")
        self.assertEqual(self.ser.lines[-1], "0")
        self.assertEqual(out["outputs"], "off")
        self.assertEqual(self.agent.status()["outputs"], "off")
        ticks(self.agent, self.clock, 100)
        self.assertEqual(self.ser.lines[-1], "0")    # no watchdog while off

    def test_lid_actions_use_firmware_commands(self):
        self.agent.action("blink")
        self.assertEqual(self.ser.lines[-1], "B1")
        ticks(self.agent, self.clock, 5)
        self.assertEqual(self.ser.lines[-1], "B0")
        self.agent.action("autoblink_on")
        self.agent.action("wink_left")
        self.assertEqual(self.ser.lines[-1], "E1")
        ticks(self.agent, self.clock, 13)
        self.assertEqual(self.ser.lines[-2:], ["E0", "A1"])   # auto-blink restored
        self.agent.action("neutral")
        self.assertEqual(self.ser.lines[-1], "2")
        with self.assertRaises(ha.ApiError):
            self.agent.action("dance")

    def test_calibrate_release_closes_port(self):
        self.agent.pose({"jaw": 0.4})
        self.agent.tick()
        out = self.agent.action("calibrate_release")
        self.assertTrue(out["released"])
        self.assertEqual(self.ser.lines[-1], "0")
        self.assertTrue(self.ser.closed)
        self.assertEqual(self.agent.status()["serial"]["state"], "disconnected")
        with self.assertRaises(ha.ApiError):
            self.agent.pose({"jaw": 0.4})
        out = self.agent.action("calibrate_reclaim")
        self.assertEqual(out["serial"], "ready")
        self.assertEqual(self.ports[1].lines, ["ALL"])
        self.assertEqual(self.agent.status()["outputs"], "off")

    def test_mimic_releases_port(self):
        self.agent.action("mimic_on")
        self.assertTrue(self.agent.status()["mimic"])
        self.assertTrue(self.ser.closed)
        self.agent.action("mimic_off")
        self.assertFalse(self.agent.status()["mimic"])
        self.assertEqual(self.agent.status()["serial"]["state"], "ready")


class IrisTests(unittest.TestCase):
    def setUp(self):
        self.agent, self.ports, self.clock = make_agent()
        self.agent.connect_serial()
        self.ser = self.ports[0]

    def test_jaw_curve_values(self):
        jaw = self.agent.cal[11]
        self.assertEqual(ha.jaw_pulse_live(jaw, 0), 1300)
        self.assertEqual(ha.jaw_pulse_live(jaw, 0.004), 1300)
        self.assertEqual(ha.jaw_pulse_live(jaw, 0.5), 1505)
        self.assertEqual(ha.jaw_pulse_live(jaw, 1.0), 1652)
        self.assertEqual(ha.jaw_pulse_live(jaw, 3.0), 1652)
        self.assertEqual(ha.jaw_pulse_live(jaw, "junk"), 1300)
        expected = round(1300 + 400 * math.pow(0.25, 0.78) * 0.88)
        self.assertEqual(ha.jaw_pulse_live(jaw, 0.25), expected)
        self.assertEqual(ha.jaw_pulse_envelope(jaw, 1.0), 1652)

    def test_head_jaw_needs_outputs_on(self):
        self.agent.handle_iris_message({"type": "head_jaw", "level": 1.0})
        ticks(self.agent, self.clock, 10)
        self.assertEqual(self.ser.lines, ["ALL"])

    def test_head_jaw_then_silence(self):
        self.agent.action("neutral")
        self.agent.handle_iris_message({"type": "head_jaw", "level": 0.5})
        self.agent.tick()
        self.assertEqual(self.ser.lines[-1], "C11 1420")
        ticks(self.agent, self.clock, 2)
        self.assertEqual(self.ser.lines[-1], "C11 1505")
        ticks(self.agent, self.clock, 6)          # 180 ms silence -> closed
        self.assertEqual(self.ser.lines[-1], "C11 1300")

    def test_speech_emotion_uses_app_gesture(self):
        self.agent.action("neutral")
        self.agent.handle_iris_message({"type": "head_speech", "emotion": "happy"})
        targets = dict(self.agent.targets)
        self.assertNotIn(11, targets)                       # speech envelope owns the jaw
        self.assertEqual(targets[0], 1422)
        self.assertEqual(targets[12], 1551)                 # app.js 1700 clamped to CSV max
        self.agent.handle_iris_message({"type": "head_speech", "emotion": "sad"})
        self.assertEqual(self.agent.targets[0], 1367)       # app.js: unknown -> Calm
        kinds = [e["kind"] for e in self.agent.events_after(0, 0)["events"]]
        self.assertIn("emotion", kinds)
        self.assertIn("speaking", kinds)

    def test_head_action_and_events(self):
        self.agent.handle_iris_message({"type": "head_action", "action": "blink"})
        self.assertEqual(self.ser.lines, ["ALL"])           # outputs off: ignored
        self.agent.action("neutral")
        self.agent.handle_iris_message({"type": "head_action", "action": "blink"})
        self.assertEqual(self.ser.lines[-2:], ["A0", "B1"])
        self.agent.handle_iris_message({"type": "user", "text": "hello"})
        self.agent.handle_iris_message({"type": "reply", "text": "hi there"})
        self.agent.handle_iris_message({"type": "head_event", "event": {"type": "status", "state": "listening"}})
        events = self.agent.events_after(0, 0)["events"]
        self.assertIn({"kind": "user_said", "text": "hello"},
                      [{"kind": e["kind"], "text": e.get("text")} for e in events if e["kind"] == "user_said"])
        self.assertIn("listening", [e["kind"] for e in events])
        self.assertEqual(self.agent.status()["iris"]["state"], "listening")

    def test_envelope(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 5))) for i in range(8000)))
        levels = ha.speech_envelope(buf.getvalue())
        self.assertEqual(len(levels), 10 + 2)
        self.assertEqual(levels[-1], 0.0)
        self.assertTrue(all(0 <= v <= 1 for v in levels))


class ConfigTests(unittest.TestCase):
    def test_config_created_with_token(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "head_agent_config.json")
            first = ha.load_config(path)
            self.assertTrue(len(first["token"]) >= 20)
            self.assertTrue(first["trust_all_channels"])
            self.assertEqual(ha.load_config(path)["token"], first["token"])

    def test_untrusted_channels_when_flag_off(self):
        cal = ha.load_calibration(ha.DEFAULT_CSV, trust_all_channels=False)
        self.assertEqual(sorted(ch for ch, c in cal.items() if not c.trusted), [10, 11, 14, 15])


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent, cls.ports, cls.clock = make_agent()
        cls.agent.connect_serial()
        cls.server = ha.make_server(cls.agent, "127.0.0.1", 0, "test-token")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def call(self, method, path, body=None, token="test-token"):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if token is not None:
            request.add_header("X-Head-Token", token)
        if data:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_token_required(self):
        before = list(self.ports[0].lines)
        self.assertEqual(self.call("GET", "/api/head", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/api/head", token="wrong")[0], 401)
        self.assertEqual(self.call("POST", "/api/head/pose", {"joints": {"jaw": 1}}, token=None)[0], 401)
        self.assertEqual(self.call("POST", "/api/head/action", {"action": "smile"}, token="")[0], 401)
        self.agent.tick()
        self.assertEqual(self.ports[0].lines, before)

    def test_status_and_pose(self):
        status, body = self.call("GET", "/api/head")
        self.assertEqual(status, 200)
        self.assertEqual(body["identity"], "HEAD_AGENT,V1")
        self.assertEqual([c["id"] for c in body["channels"]], [ha.CHANNEL_IDS[i] for i in range(16)])
        self.assertEqual(body["channels"][1]["pulseA"], 1715)
        self.assertEqual(body["serial"]["state"], "ready")
        self.assertEqual(self.call("POST", "/api/head/heartbeat", {})[1], {"alive": True})
        self.assertEqual(self.call("POST", "/api/head/pose", {"joints": {"bogus": 1}})[0], 400)
        status, body = self.call("POST", "/api/head/pose", {"joints": {"jaw": 0.25}})
        self.assertEqual((status, body), (200, {"accepted": 1, "clamped": []}))
        status, body = self.call("GET", "/api/head/events?after=0")
        self.assertEqual(status, 200)
        self.assertIn("seq", body)
        self.assertEqual(self.call("POST", "/api/head/speak", {"text": "hi"})[0], 503)
        self.assertEqual(self.call("POST", "/api/head/action", {"action": "off"})[0], 200)


class FaceControlTests(unittest.TestCase):
    """Face Control page through the agent (POST /api/head/face)."""

    def setUp(self):
        self.agent, self.ports, self.clock = make_agent()
        self.agent.connect_serial()
        self.ser = self.ports[0]

    def test_calibrated_moves_pass_through_unchanged(self):
        result = self.agent.face_commands(["C11 1420", "c0 1500", "B1", "E0", "2"])
        self.assertEqual(result["replies"], ["CHANNEL 11 PULSE 1420", "CHANNEL 0 PULSE 1500", "B1", "E0", "NEUTRAL"])
        self.assertEqual(self.ser.lines[-5:], ["C11 1420", "C0 1500", "B1", "E0", "2"])
        self.assertTrue(self.agent.outputs_on)

    def test_out_of_range_and_calibration_commands_are_refused(self):
        before = list(self.ser.lines)
        replies = self.agent.face_commands(["C11 1800", "C16 1500", "K11 1400", "S 3", "ARM", "SAVE", "M 1500"])["replies"]
        self.assertEqual(replies[0], "REJECTED: pulse outside calibrated range")
        self.assertTrue(all(r.startswith("REJECTED") for r in replies), replies)
        self.assertEqual(self.ser.lines, before, "nothing refused may reach the Uno")

    def test_all_is_answered_from_the_eeprom_table(self):
        before = len(self.ser.lines)
        replies = self.agent.face_commands(["ALL"])["replies"]
        self.assertEqual(replies[0], "CH,endpointA_us,rest_us,endpointB_us")
        self.assertEqual(len(replies), 9)
        self.assertEqual(replies[2].split(","), ["1", "1715", "1545", "1375"])
        self.assertEqual(len(self.ser.lines), before, "ALL is not re-sent to the Uno")

    def test_zero_stops_and_needs_nothing(self):
        self.agent.face_commands(["C11 1420"])
        self.assertEqual(self.agent.face_commands(["0"])["replies"], ["OFF"])
        self.assertEqual(self.ser.lines[-1], "0")
        self.assertFalse(self.agent.outputs_on)

    def test_released_port_refuses_moves(self):
        self.agent.release()
        with self.assertRaises(ha.ApiError):
            self.agent.face_commands(["C11 1420"])

    def test_batch_limits(self):
        for bad in ([], "C11 1420", ["C11 1420"] * 65):
            with self.assertRaises(ha.ApiError):
                self.agent.face_commands(bad)

    def test_http_face_route_cors_and_origin(self):
        server = ha.make_server(self.agent, "127.0.0.1", 0, "test-token")
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def call(method, origin, body=None, token="test-token"):
                data = json.dumps(body).encode() if body is not None else None
                request = urllib.request.Request(f"http://127.0.0.1:{port}/api/head/face", data=data, method=method)
                if token:
                    request.add_header("X-Head-Token", token)
                if origin:
                    request.add_header("Origin", origin)
                if data:
                    request.add_header("Content-Type", "application/json")
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        return response.status, dict(response.headers), response.read()
                except urllib.error.HTTPError as error:
                    return error.code, dict(error.headers), error.read()
            status, headers, _ = call("OPTIONS", "http://127.0.0.1:8765", token=None)
            self.assertEqual(status, 204)
            self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8765")
            self.assertIn("X-Head-Token", headers.get("Access-Control-Allow-Headers", ""))
            status, headers, body = call("POST", "http://127.0.0.1:8765", {"lines": ["C11 1400"]})
            self.assertEqual((status, json.loads(body)["replies"]), (200, ["CHANNEL 11 PULSE 1400"]))
            self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8765")
            self.assertEqual(call("POST", "https://evil.example", {"lines": ["C11 1400"]})[0], 403)
            self.assertEqual(call("OPTIONS", "https://evil.example", token=None)[0], 403)
            self.assertEqual(call("POST", "http://127.0.0.1:8765", {"lines": ["C11 1400"]}, token="wrong")[0], 401)
        finally:
            server.shutdown()
            server.server_close()


class AskTests(unittest.TestCase):
    """POST /api/head/ask: IRIS answers a typed question aloud on the head laptop, with jaw sync."""

    def test_ask_streams_reply_audio_and_events(self):
        import io as _io, queue as _queue, time, wave as _wave

        def wav_bytes():
            buffer = _io.BytesIO()
            with _wave.open(buffer, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
                w.writeframes((b"\x00\x40" * 800) + (b"\x00\x00" * 800))
            return buffer.getvalue()

        # Real IRIS greets every new connection with idle/ready before the question starts.
        sent, script = [], [json.dumps({"type": "status", "state": "idle", "detail": "ready"}),
                            json.dumps({"type": "user", "text": "hello"}), json.dumps({"type": "status", "state": "thinking"}),
                            json.dumps({"type": "reply", "text": "Vanakkam! I am IRIS."}), wav_bytes(), wav_bytes(),
                            json.dumps({"type": "speech_done"})]

        class FakeWs:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def send(self, data): sent.append(json.loads(data))
            def recv(self, timeout=None): return script.pop(0)

        agent, ports, clock = make_agent()
        agent.connect_serial()
        agent.action("neutral")
        agent.speech_queue = _queue.Queue()
        link = ha.IrisLink(agent, "ws://fake")
        link._client = lambda: (lambda url, **kw: FakeWs())
        agent.iris_link, agent.iris_connected = link, True
        played = []
        agent.audio_player = played.append
        self.assertEqual(agent.ask("hello")["queued"], True)
        stop = threading.Event()
        worker = threading.Thread(target=link.speech_worker, args=(stop,), daemon=True)
        worker.start()
        deadline = time.time() + 5
        while time.time() < deadline and len(played) < 2:
            time.sleep(0.05)
        time.sleep(0.3)
        stop.set()
        self.assertEqual(sent, [{"type": "text", "text": "hello"}])
        self.assertEqual(len(played), 2, "both sentence WAVs are played on the head laptop")
        kinds = [e["kind"] for e in agent.events_after(0, wait_s=0)["events"]]
        self.assertIn("user_said", kinds)
        self.assertIn("reply", kinds)
        with self.assertRaises(ha.ApiError):
            agent.ask("")


if __name__ == "__main__":
    unittest.main()
