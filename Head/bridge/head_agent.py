"""InMoov head agent - owns the Uno serial port on the HEAD laptop.

Runs next to IRIS (voice/server.py, ws://127.0.0.1:8766) and replaces the
browser as owner of the face Uno for autonomous operation. Nothing in
Head/firmware, Head/hardware, Head/control_ui or Head/voice is changed; this
module only reads the calibration CSV and speaks the firmware's existing
serial protocol (see Head/README.md "Serial protocol").

Safety model (see README.md in this folder):
  * On connect it only reads the banner and sends ``ALL``; CH0-7 EEPROM rows
    must equal the CSV or the agent refuses to move (calibration_mismatch).
  * Outputs stay off until the hub/operator sends a pose or an action.
  * Every pulse is clamped to the CSV [min(A,B), max(A,B)] and each channel is
    rate limited per 50 ms tick.
  * Watchdog: no hub request and no IRIS motion activity for 3 s while outputs
    are on -> ``2`` (neutral) then ``A1`` (auto-blink). STOP/off -> ``0``.

Standard library only, except pyserial (imported when a real port is opened)
and websockets (imported lazily by the IRIS link) - so the unit tests run
without either.
"""
from __future__ import annotations

import argparse
import array
import collections
import csv
import hmac
import io
import json
import math
import os
import queue
import re
import secrets
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

IDENTITY = "HEAD_AGENT,V1"
HERE = Path(__file__).resolve().parent
DEFAULT_CSV = HERE.parent / "hardware" / "HEAD_CALIBRATION_LOG.csv"
CONFIG_PATH = HERE / "head_agent_config.json"

# Channel ids - must match the hub registry (robot_joints.json).
CHANNEL_IDS = {
    0: "eyeLeftX", 1: "eyeLeftY", 2: "eyeRightX", 3: "eyeRightY",
    4: "lidLeftUpper", 5: "lidLeftLower", 6: "lidRightUpper", 7: "lidRightLower",
    8: "browLeft", 9: "browRight", 10: "nose", 11: "jaw",
    12: "foreheadLeft", 13: "foreheadRight", 14: "cheekLeft", 15: "cheekRight",
}
ID_TO_CHANNEL = {name: ch for ch, name in CHANNEL_IDS.items()}
LID_CHANNELS = (4, 5, 6, 7)
JAW_CHANNEL = 11

DEFAULT_CONFIG = {
    "port": "auto",                 # "auto" = find the Uno by its banner, or e.g. "COM9"
    "baud": 115200,
    "http_host": "0.0.0.0",
    "http_port": 8767,
    "iris_url": "ws://127.0.0.1:8766",
    "iris_reconnect_s": 2.0,
    "calibration_csv": str(DEFAULT_CSV),
    # The user confirmed all 16 channels are calibrated: CSV rows whose status
    # is "needs_recheck" (CH10, CH11, CH14, CH15) are treated as usable. Set to
    # false to refuse every channel whose CSV status is not "confirmed".
    "trust_all_channels": True,
    "tick_ms": 50,
    "max_step_us": {"default": 40, "jaw": 120, "lids": 160},
    "watchdog_s": 3.0,
    # IRIS motion (jaw, speech emotion, voice head actions) only moves the head
    # while outputs are already on. Set true to let a voice command such as
    # "blink" switch the outputs on by itself.
    "iris_may_enable_outputs": False,
    "play_speech_audio": True,      # /api/head/speak plays IRIS's WAV on this laptop
    "banner_timeout_s": 4.0,
    "all_timeout_s": 2.0,
    "serial_retry_s": 2.0,
    # Face Control page (Head/control_ui) may send its own mimic / gesture commands through the
    # agent (POST /api/head/face) instead of owning the serial port. Only these page origins.
    "face_origins": ["http://127.0.0.1:8765", "http://localhost:8765"],
}

FACE_SIMPLE = {"0", "1", "2", "B0", "B1", "E0", "E1", "E2", "E3", "A0", "A1", "ALL"}
FACE_MOVE = re.compile(r"^C(\d{1,2}) (\d{3,4})$")

# ---------------------------------------------------------------- pose tables
# Verbatim from Head/voice/skills.py lines 90-92 (used by the API actions
# smile / sad / surprised). Values outside the CSV range are clamped, exactly
# as the firmware/browser would refuse or clamp them.
SKILLS_SMILE = {8: 1400, 9: 1600, 14: 1380, 15: 1620, 11: 1340}
SKILLS_SAD = {8: 1620, 9: 1380, 14: 1600, 15: 1400}
SKILLS_SURPRISE = {1: 1433, 3: 1589, 8: 1322, 9: 1700, 11: 1560, 12: 1700, 13: 1322}

# Verbatim from Head/control_ui/app.js `gestures` (lines 66-73). Face Control
# uses these for IRIS `head_speech` emotions in applySpeechEmotion().
APP_GESTURES = {
    "Happy": {0: 1422, 1: 1500, 2: 1422, 3: 1522, 8: 1362, 9: 1670, 10: 1411, 11: 1420, 12: 1700, 13: 1322, 14: 1360, 15: 1640},
    "Curious": {0: 1555, 1: 1495, 2: 1555, 3: 1527, 8: 1362, 9: 1322, 10: 1411, 11: 1360, 12: 1700, 13: 1611, 14: 1420, 15: 1580},
    "Surprised": {0: 1477, 1: 1433, 2: 1477, 3: 1589, 8: 1362, 9: 1670, 10: 1460, 11: 1620, 12: 1700, 13: 1322, 14: 1420, 15: 1580},
    "Concerned": {0: 1400, 1: 1504, 2: 1400, 3: 1518, 8: 1677, 9: 1670, 10: 1411, 11: 1380, 12: 1344, 13: 1322, 14: 1640, 15: 1360},
    "Skeptical": {0: 1511, 1: 1544, 2: 1444, 3: 1478, 8: 1677, 9: 1670, 10: 1388, 11: 1360, 12: 1344, 13: 1322, 14: 1360, 15: 1440},
    "Calm": {0: 1367, 1: 1545, 2: 1422, 3: 1442, 8: 1677, 9: 1322, 10: 1411, 11: 1300, 12: 1455, 13: 1566, 14: 1500, 15: 1500},
}
# app.js applySpeechEmotion(): anything else (sad, focused, ...) -> Calm.
APP_SPEECH_ALIASES = {"happy": "Happy", "curious": "Curious", "surprised": "Surprised",
                      "concerned": "Concerned", "calm": "Calm"}

# Verbatim from Head/control_ui/jarvis.js HEAD_POSES / HEAD_EXPRESSION_STRENGTH
# (lines 30-38, 39): used for IRIS `head_action` emotions (happy, sad, ...), which
# only the jarvis page handles (applyHeadAction -> applyHeadEmotion).
JARVIS_POSES = {
    "happy": {0: 1422, 1: 1500, 2: 1422, 3: 1522, 8: 1362, 9: 1670, 10: 1411, 12: 1700, 13: 1322, 14: 1360, 15: 1640},
    "curious": {0: 1555, 1: 1495, 2: 1555, 3: 1527, 8: 1362, 9: 1322, 10: 1411, 12: 1700, 13: 1611, 14: 1420, 15: 1580},
    "surprised": {0: 1477, 1: 1433, 2: 1477, 3: 1589, 8: 1362, 9: 1670, 10: 1460, 12: 1700, 13: 1322, 14: 1420, 15: 1580},
    "concerned": {0: 1400, 1: 1504, 2: 1400, 3: 1518, 8: 1677, 9: 1670, 10: 1411, 12: 1344, 13: 1322, 14: 1640, 15: 1360},
    "sad": {0: 1477, 1: 1580, 2: 1477, 3: 1518, 8: 1677, 9: 1670, 10: 1411, 12: 1344, 13: 1322, 14: 1600, 15: 1400},
    "focused": {0: 1511, 1: 1480, 2: 1444, 3: 1478, 8: 1677, 9: 1670, 10: 1388, 12: 1344, 13: 1322, 14: 1420, 15: 1580},
    "calm": {0: 1367, 1: 1475, 2: 1422, 3: 1442, 8: 1677, 9: 1322, 10: 1411, 12: 1455, 13: 1566, 14: 1500, 15: 1500},
}
JARVIS_STRENGTH = {"happy": .72, "curious": .58, "surprised": .78, "concerned": .62, "sad": .62, "focused": .55, "calm": 1}

API_ACTIONS = ("blink", "wink_left", "wink_right", "lids_open", "lids_closed", "autoblink_on",
               "autoblink_off", "neutral", "off", "smile", "sad", "surprised",
               "calibrate_release", "calibrate_reclaim", "mimic_on", "mimic_off")
# Actions that never move a servo and are allowed in any state.
SAFE_ACTIONS = {"off", "stop", "calibrate_release", "calibrate_reclaim", "mimic_on", "mimic_off"}


def js_round(value: float) -> int:
    """JavaScript Math.round (half rounds up), so pulses equal the browser's."""
    return int(math.floor(value + 0.5))


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


# ---------------------------------------------------------------- calibration
class Channel:
    def __init__(self, ch, name, label_a, a, rest, label_b, b, status):
        self.channel, self.name = ch, name
        self.label_a, self.label_b = label_a, label_b
        self.a, self.rest, self.b = a, rest, b
        self.status = status
        self.lo, self.hi = min(a, b), max(a, b)
        self.trusted = True

    def pulse_at(self, pos: float) -> int:
        """0..1 from endpoint A to endpoint B -> microseconds (inside [lo, hi])."""
        return clamp(js_round(self.a + (self.b - self.a) * pos), self.lo, self.hi)

    def table(self):
        return {"channel": self.channel, "endpointA": self.a, "rest": self.rest, "endpointB": self.b}


def load_calibration(path=DEFAULT_CSV, trust_all_channels=True):
    """Read HEAD_CALIBRATION_LOG.csv (read-only) -> {channel: Channel}."""
    channels = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            ch = int(row["channel"])
            item = Channel(ch, row["part"].strip(), row["endpoint_a_label"].strip(),
                           int(row["endpoint_a_us"]), int(row["neutral_or_rest_us"]),
                           row["endpoint_b_label"].strip(), int(row["endpoint_b_us"]),
                           row["status"].strip())
            item.trusted = trust_all_channels or item.status == "confirmed"
            if not (1000 <= item.lo and item.hi <= 2000 and item.lo <= item.rest <= item.hi):
                raise ValueError(f"CSV row for CH{ch} is not a valid calibration")
            channels[ch] = item
    missing = sorted(set(CHANNEL_IDS) - set(channels))
    if missing:
        raise ValueError(f"CSV is missing channels {missing}")
    return channels


ALL_ROW = re.compile(r"^([0-7]),(-?\d+),(-?\d+),(-?\d+)$")   # same pattern as app.js / jarvis.js


def parse_all_row(line: str):
    match = ALL_ROW.match(line.strip())
    if not match:
        return None
    ch, a, rest, b = (int(x) for x in match.groups())
    return {"channel": ch, "endpointA": a, "rest": rest, "endpointB": b}


def compare_eeprom(calibration, rows):
    """rows: {ch: table}. Returns a list of human-readable mismatches (empty = match)."""
    problems = []
    for ch in range(8):
        expected = calibration[ch].table()
        got = rows.get(ch)
        if got is None:
            problems.append(f"CH{ch}: no EEPROM row received")
        elif (got["endpointA"], got["rest"], got["endpointB"]) != (expected["endpointA"], expected["rest"], expected["endpointB"]):
            problems.append(f"CH{ch}: EEPROM {got['endpointA']},{got['rest']},{got['endpointB']} "
                            f"!= CSV {expected['endpointA']},{expected['rest']},{expected['endpointB']}")
    return problems


# ---------------------------------------------------------------- jaw curves
def jaw_pulse_live(jaw: Channel, raw_level) -> int:
    """IRIS `head_jaw` level -> CH11 pulse.

    Copied from Head/control_ui/jarvis.js line 192-193 (driveHeadJaw), identical
    to app.js line 249-251 (applyLiveJaw):
        level=clamp(Number(rawLevel)||0,0,1); if(level<0.005)level=0;
        pulse=clamp(Math.round(jaw.neutral+(jaw.high-jaw.neutral)*Math.pow(level,0.78)*0.88),low,high)
    with jaw.neutral = CSV rest (1300) and jaw.high = CSV endpoint B (1700).
    """
    try:
        level = float(raw_level)
    except (TypeError, ValueError):
        level = 0.0
    if level != level:   # NaN
        level = 0.0
    level = clamp(level, 0.0, 1.0)
    if level < 0.005:
        level = 0.0
    return clamp(js_round(jaw.rest + (jaw.b - jaw.rest) * math.pow(level, 0.78) * 0.88), jaw.lo, jaw.hi)


def jaw_pulse_envelope(jaw: Channel, level) -> int:
    """Envelope level (speech_envelope) -> CH11, as app.js line 235-236
    (runNextSpeechMotion): Math.pow(level,0.72)*0.88. Used when the agent plays
    a /api/head/speak WAV itself."""
    level = clamp(float(level or 0.0), 0.0, 1.0)
    level = math.pow(level, 0.72) * 0.88
    return clamp(js_round(jaw.rest + (jaw.b - jaw.rest) * level), jaw.lo, jaw.hi)


def _percentile(values, q):
    """numpy.percentile default (linear interpolation)."""
    data = sorted(values)
    if not data:
        return 0.0
    k = (len(data) - 1) * q / 100.0
    f = math.floor(k)
    c = min(f + 1, len(data) - 1)
    return data[f] + (data[c] - data[f]) * (k - f)


def speech_envelope(wav_bytes: bytes, frame_ms=50):
    """Pure-python copy of Head/voice/server.py speech_envelope() (no numpy)."""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2 or not raw:
        return []
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if channels > 1:
        samples = [sum(samples[i:i + channels]) / channels for i in range(0, len(samples) - channels + 1, channels)]
    frame = max(1, int(rate * frame_ms / 1000))
    levels = []
    for start in range(0, len(samples), frame):
        chunk = samples[start:start + frame]
        levels.append(math.sqrt(sum(float(v) * v for v in chunk) / len(chunk)) if len(chunk) else 0.0)
    if not levels:
        return []
    peak = float(_percentile(levels, 92)) or 1.0
    smoothed, previous = [], 0.0
    for raw_level in levels:
        target = max(0.0, min(1.0, (raw_level / peak - 0.06) / 0.94))
        previous = target if target > previous else previous * 0.68 + target * 0.32
        smoothed.append(round(previous, 3))
    smoothed.extend([round(smoothed[-1] * 0.45, 3), 0.0])
    return smoothed


# ---------------------------------------------------------------- config
def load_config(path=CONFIG_PATH):
    """Load config; create it with a random token on first run."""
    path = Path(path)
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    changed = not path.exists()
    if not data.get("token"):
        data["token"] = secrets.token_urlsafe(24)
        changed = True
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, value in data.items():
        if key == "max_step_us" and isinstance(value, dict):
            config[key].update(value)
        else:
            config[key] = value
    if changed:
        stored = {k: config[k] for k in ("token", "port", "http_port", "trust_all_channels")}
        stored.update(data)
        path.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
    return config


class ApiError(Exception):
    def __init__(self, status, message, extra=None):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra or {}


# ---------------------------------------------------------------- serial
def real_serial_factory(port, baud):
    import serial   # pyserial; imported only when a real port is opened
    return serial.Serial(port, baud, timeout=0.2, write_timeout=1)


def find_head_port(baud=115200, factory=real_serial_factory, timeout_s=4.0, log=print):
    """Find the face Uno by its banner (opening resets the Uno; outputs are OFF at boot)."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return None
    for info in list_ports.comports():
        try:
            ser = factory(info.device, baud)
        except Exception:
            continue
        try:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                line = ser.readline().decode("utf-8", "replace").strip()
                if "16-servo face" in line or line.startswith("EYE CALIBRATION"):
                    log(f"[head] face Uno found on {info.device}")
                    return info.device
        except Exception:
            pass
        finally:
            try:
                ser.close()
            except Exception:
                pass
    return None


# ---------------------------------------------------------------- the agent
class HeadAgent:
    def __init__(self, config, calibration=None, serial_factory=real_serial_factory,
                 clock=time.monotonic, audio_player=None, log=print):
        self.config = config
        self.cal = calibration or load_calibration(config["calibration_csv"], config["trust_all_channels"])
        self.serial_factory = serial_factory
        self.clock = clock
        self.log = log
        self.audio_player = audio_player
        self.lock = threading.RLock()
        self.ser = None
        self.port = None
        self.serial_state = "disconnected"
        self.banner = ""
        self.eeprom_rows = {}
        self.calibration_problems = []
        self.released = False           # calibrate_release / mimic_on: port given to the browser
        self.mimic = False
        self.outputs_on = False
        self.autoblink = False
        self.commanded = {ch: None for ch in CHANNEL_IDS}
        self.targets = {}
        self.last_error = None
        self.sent = []                  # last commands (diagnostics)
        self.last_hub = None
        self.last_iris = None
        self.watchdog_idle = False
        self.scheduled = []             # (due, generation, fn)
        self.generation = 0
        self.iris_connected = False
        self.iris_state = "idle"
        self.iris_speaking = False
        self.jaw_silence_at = None      # head_jaw silence timer (app.js: 180 ms)
        self.speech_end_at = None       # infer speech_done after jaw silence
        self.events = collections.deque(maxlen=100)
        self.event_seq = 0
        self.event_cond = threading.Condition()
        self.iris_link = None           # set by main(): IrisLink
        self.speech_queue = None        # set by main(): queue for /speak

    # ---------------- events
    def add_event(self, kind, **fields):
        with self.event_cond:
            # The same conversation line can arrive twice (our own ask path and IRIS's broadcast): keep one.
            if kind in ("user_said", "reply") and fields.get("text"):
                for previous in list(self.events)[-6:]:
                    if (previous["kind"] == kind and previous.get("text") == fields["text"]
                            and time.time() - previous["t"] < 5.0):
                        return previous
            self.event_seq += 1
            event = {"id": self.event_seq, "kind": kind, "t": round(time.time(), 3)}
            event.update({k: v for k, v in fields.items() if v is not None})
            self.events.append(event)
            self.event_cond.notify_all()
        return event

    def events_after(self, after, wait_s=1.0):
        deadline = time.monotonic() + wait_s
        with self.event_cond:
            while True:
                items = [e for e in self.events if e["id"] > after]
                remaining = deadline - time.monotonic()
                if items or remaining <= 0:
                    return {"seq": self.event_seq, "events": items}
                self.event_cond.wait(remaining)

    # ---------------- serial link
    def connect_serial(self, port=None):
        """Open the port, read the banner, send ONLY ``ALL`` and compare CH0-7.

        Never sends a movement command. Returns the resulting serial state.
        The handshake runs on a local handle outside the lock, so status
        requests are answered while the Uno boots."""
        with self.lock:
            if self.ser is not None or self.serial_state == "connecting":
                return self.serial_state
            self.released = False
            self.serial_state = "connecting"
            self.banner, self.eeprom_rows, self.calibration_problems = "", {}, []
            self._reset_outputs_state()
            port = port or self.config.get("port") or "auto"
            if port == "none":
                # Voice only: IRIS works through this agent, no face board is plugged in yet.
                self.serial_state = "disconnected"
                self.last_error = "no face board (voice only)"
                return self.serial_state
        if port == "auto":
            port = find_head_port(self.config["baud"], self.serial_factory,
                                  self.config["banner_timeout_s"], self.log)
            if not port:
                with self.lock:
                    self.serial_state = "disconnected"
                    self.last_error = "face Uno not found (no READY banner on any port)"
                    return self.serial_state
        try:
            ser = self.serial_factory(port, self.config["baud"])
        except Exception as exc:
            with self.lock:
                self.serial_state = "disconnected"
                self.last_error = f"cannot open {port}: {exc}"
                return self.serial_state

        def readline():
            raw = ser.readline()
            return raw.decode("utf-8", "replace").strip() if raw else None

        banner_lines, rows, error = [], {}, None
        try:
            deadline = time.monotonic() + self.config["banner_timeout_s"]
            while time.monotonic() < deadline:
                line = readline()
                if line is None:
                    continue
                banner_lines.append(line)
                if line.startswith("READY") or "I2C FAULT" in line:
                    break
            if not any("I2C FAULT" in line for line in banner_lines):
                ser.write(b"ALL\n")
                with self.lock:
                    self.sent.append("ALL")
                deadline = time.monotonic() + self.config["all_timeout_s"]
                while time.monotonic() < deadline and len(rows) < 8:
                    line = readline()
                    if line is None:
                        continue
                    row = parse_all_row(line)
                    if row:
                        rows[row["channel"]] = row
                    elif "I2C FAULT" in line:
                        banner_lines.append(line)
                        break
        except Exception as exc:
            error = f"serial error during handshake: {exc}"

        with self.lock:
            if error or self.released:
                try:
                    ser.close()
                except Exception:
                    pass
                self.serial_state = "disconnected"
                if error:
                    self.last_error = error
                return self.serial_state
            self.ser, self.port = ser, port
            self.banner = " | ".join(banner_lines)
            self.eeprom_rows = rows
            self.calibration_problems = compare_eeprom(self.cal, rows)
            if "I2C FAULT" in self.banner:
                self.serial_state = "fault"
                self.last_error = "Uno reports I2C FAULT: cut servo power and check wiring"
            elif len(rows) < 8:
                self.serial_state = "fault"
                self.last_error = f"ALL returned {len(rows)}/8 rows - is face_8_servo_uno flashed?"
            elif self.calibration_problems:
                self.serial_state = "calibration_mismatch"
                self.last_error = "EEPROM CH0-7 differ from HEAD_CALIBRATION_LOG.csv; refusing to move"
            else:
                self.serial_state = "ready"
                self.last_error = None
            self.add_event("state", text=f"serial {self.serial_state} on {port}"
                           + (f": {self.last_error}" if self.last_error else ""))
            return self.serial_state

    def _write(self, command):
        if self.ser is None:
            raise ApiError(409, "serial port not open")
        try:
            self.ser.write((command + "\n").encode("ascii"))
        except Exception as exc:
            self._drop_port(f"serial write failed: {exc}")
            raise ApiError(503, self.last_error)
        self.sent.append(command)
        del self.sent[:-50]

    def _drop_port(self, error=None):
        ser, self.ser = self.ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        self.serial_state = "disconnected"
        self._reset_outputs_state()
        if error:
            self.last_error = error
            self.add_event("state", text=error)

    def _reset_outputs_state(self):
        self.outputs_on = False
        self.autoblink = False
        self.commanded = {ch: None for ch in CHANNEL_IDS}
        self.targets = {}
        self.scheduled = []
        self.generation += 1
        self.jaw_silence_at = None

    def handle_serial_line(self, line):
        """Lines read by the background reader after the handshake."""
        if not line:
            return
        with self.lock:
            if "I2C FAULT" in line:
                self.serial_state = "fault"
                self._reset_outputs_state()      # firmware fault() already turned outputs off
                self.last_error = line
                self.add_event("state", text=line)
            elif line.startswith("REJECTED"):
                self.last_error = line
            elif line.startswith("READY"):
                # The Uno rebooted (brown-out / reset): outputs are OFF again.
                self.banner = line
                self._reset_outputs_state()

    def reader_loop(self, stop):
        while not stop.is_set():
            ser = self.ser
            if ser is None or self.serial_state == "connecting":
                stop.wait(0.1)
                continue
            try:
                raw = ser.readline()
            except Exception as exc:
                with self.lock:
                    if self.ser is ser:
                        self._drop_port(f"serial read failed: {exc}")
                continue
            if raw:
                self.handle_serial_line(raw.decode("utf-8", "replace").strip())

    def connector_loop(self, stop):
        """Reconnect a lost port every serial_retry_s. Never after release,
        mismatch or fault (those need calibrate_reclaim)."""
        while not stop.is_set():
            if (self.ser is None and not self.released and self.serial_state == "disconnected"
                    and self.config.get("port") != "none"):
                state = self.connect_serial()
                if state != "ready":
                    self.log(f"[head] serial: {state} {self.last_error or ''}")
            stop.wait(self.config["serial_retry_s"])

    # ---------------- gates
    def note_hub(self):
        self.last_hub = self.clock()

    def _require_ready(self):
        if self.released:
            raise ApiError(409, "serial port released to the browser (calibrate_reclaim / mimic_off first)")
        if self.serial_state != "ready" or self.ser is None:
            raise ApiError(409, f"head not ready: {self.serial_state}",
                           {"calibration": self.calibration_report()})

    def _enable_outputs(self):
        """Mirror the firmware: the first movement command enables every channel at rest."""
        if not self.outputs_on:
            self.outputs_on = True
            for ch, item in self.cal.items():
                self.commanded[ch] = item.rest
        self.watchdog_idle = False

    def _set_target(self, ch, pulse):
        item = self.cal[ch]
        if not item.trusted:
            return False
        self.targets[ch] = clamp(int(pulse), item.lo, item.hi)
        return True

    def _cancel_scheduled(self):
        self.generation += 1
        self.scheduled = []

    def _later(self, delay_s, fn):
        self.scheduled.append((self.clock() + delay_s, self.generation, fn))

    def max_step(self, ch):
        steps = self.config["max_step_us"]
        if ch == JAW_CHANNEL:
            return int(steps.get("jaw", steps["default"]))
        if ch in LID_CHANNELS:
            return int(steps.get("lids", steps["default"]))
        return int(steps.get(str(ch), steps["default"]))

    # ---------------- API: pose
    def pose(self, joints):
        if not isinstance(joints, dict) or not joints:
            raise ApiError(400, "body must be {\"joints\": {id: 0..1}}")
        unknown = [key for key in joints if key not in ID_TO_CHANNEL]
        if unknown:
            raise ApiError(400, f"unknown joint ids: {unknown}")
        values = {}
        for key, value in joints.items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ApiError(400, f"{key}: value must be a number 0..1")
            if number != number:
                raise ApiError(400, f"{key}: NaN")
            values[key] = number
        with self.lock:
            self.note_hub()
            self._require_ready()
            untrusted = [k for k in values if not self.cal[ID_TO_CHANNEL[k]].trusted]
            if untrusted:
                raise ApiError(409, f"channels not trusted (trust_all_channels=false): {untrusted}")
            clamped = []
            self._enable_outputs()
            for key, number in values.items():
                pos = clamp(number, 0.0, 1.0)
                if pos != number:
                    clamped.append(key)
                ch = ID_TO_CHANNEL[key]
                self._set_target(ch, self.cal[ch].pulse_at(pos))
            return {"accepted": len(values), "clamped": clamped}

    def _apply_pulses(self, pulses, skip=()):
        """Set rate-limited targets from {channel: us}; returns clamped channel ids."""
        clamped = []
        self._enable_outputs()
        for ch, pulse in pulses.items():
            ch = int(ch)
            if ch in skip or ch not in self.cal:
                continue
            item = self.cal[ch]
            safe = clamp(int(pulse), item.lo, item.hi)
            if safe != pulse:
                clamped.append(CHANNEL_IDS[ch])
            if ch in LID_CHANNELS:
                self.autoblink = False   # firmware: C on a lid stops auto blink
            self._set_target(ch, safe)
        return clamped

    def _lids(self, command):
        """B0/B1/E0-E3/A0/A1 exactly as the firmware defines them."""
        self._enable_outputs()
        for ch in LID_CHANNELS:
            self.targets.pop(ch, None)
        self._write(command)
        if command in ("B1", "E3"):
            closed = LID_CHANNELS
        elif command == "E1":
            closed = (4, 5)
        elif command == "E2":
            closed = (6, 7)
        else:
            closed = ()
        for ch in LID_CHANNELS:
            self.commanded[ch] = self.cal[ch].b if ch in closed else self.cal[ch].rest
        if command.startswith("A"):
            self.autoblink = command == "A1"
        else:
            self.autoblink = False

    def _restore_autoblink(self, was_on):
        if was_on:
            self._lids("A1")

    # ---------------- API: actions
    def action(self, name, source="hub"):
        name = str(name or "").strip().lower()
        if name == "stop":
            name = "off"
        if name not in API_ACTIONS:
            raise ApiError(400, f"unknown action {name!r}", {"actions": list(API_ACTIONS)})
        with self.lock:
            if source == "hub":
                self.note_hub()
            if name == "off":
                return self.stop()
            if name in ("calibrate_release", "mimic_on"):
                self.release(mimic=name == "mimic_on")
                return {"ok": True, "serial": self.serial_state, "released": True, "mimic": self.mimic}
            if name not in ("calibrate_reclaim", "mimic_off"):
                return self._movement_action(name)
        # Reclaim runs the (slow) connect handshake without holding the lock.
        state = self.reclaim()
        return {"ok": state == "ready", "serial": state, "lastError": self.last_error}

    def _movement_action(self, name):
        with self.lock:
            self._require_ready()
            self._cancel_scheduled()
            was = self.autoblink
            result = {"ok": True, "action": name}
            if name == "blink":
                self._lids("B1")
                self._later(0.19, lambda: (self._lids("B0"), self._restore_autoblink(was)))
            elif name in ("wink_left", "wink_right"):
                self._lids("E1" if name == "wink_left" else "E2")
                self._later(0.55, lambda: (self._lids("E0"), self._restore_autoblink(was)))
            elif name == "lids_open":
                self._lids("B0")
            elif name == "lids_closed":
                self._lids("B1")
            elif name == "autoblink_on":
                self._lids("A1")
            elif name == "autoblink_off":
                self._lids("A0")
            elif name == "neutral":
                self.neutral()
            else:
                table = {"smile": SKILLS_SMILE, "sad": SKILLS_SAD, "surprised": SKILLS_SURPRISE}[name]
                result["clamped"] = self._apply_pulses(table)
            return result

    def stop(self):
        """STOP: ``0`` - all PCA outputs off. Safe in every state."""
        self._cancel_scheduled()
        sent = False
        if self.ser is not None:
            try:
                self._write("0")
                sent = True
            except ApiError:
                pass
        self._reset_outputs_state()
        self.add_event("state", text="outputs off")
        return {"ok": True, "sent": sent, "outputs": "off"}

    # ---------------- API: Face Control page through the agent
    def face_commands(self, lines):
        """Run the Face Control page's firmware commands while the agent owns the port.

        Accepts the movement subset of the firmware protocol: C<ch> <us> (inside the CSV range, sent as
        is - the firmware smooths it, so live face mimic keeps its tuned feel), 0 / 1 / 2, B0/B1, E0-E3,
        A0/A1 and ALL (answered from the EEPROM table read at connect). K<ch> and the EEPROM calibration
        commands are refused: calibrators need the port itself (calibrate_release).
        Returns the reply lines the page would have read from the serial port."""
        if not isinstance(lines, list) or not 0 < len(lines) <= 64:
            raise ApiError(400, "body must be {\"lines\": [1..64 commands]}")
        replies = []
        with self.lock:
            self.note_hub()
            for raw in lines:
                line = str(raw).strip().upper()
                if line == "0":
                    self.stop()
                    replies.append("OFF")
                    continue
                self._require_ready()
                move = FACE_MOVE.match(line)
                if move:
                    ch, pulse = int(move.group(1)), int(move.group(2))
                    item = self.cal.get(ch)
                    if item is None or not item.trusted or not item.lo <= pulse <= item.hi:
                        replies.append("REJECTED: pulse outside calibrated range")
                        continue
                    self._enable_outputs()
                    self.targets.pop(ch, None)          # a direct command replaces a rate-limited target
                    if ch in LID_CHANNELS:
                        self.autoblink = False
                    self._write(f"C{ch} {pulse}")
                    self.commanded[ch] = pulse
                    replies.append(f"CHANNEL {ch} PULSE {pulse}")
                elif line not in FACE_SIMPLE:
                    replies.append(f"REJECTED: {line.split(' ')[0]} needs the serial port (calibrate_release)")
                elif line == "ALL":
                    replies.append("CH,endpointA_us,rest_us,endpointB_us")
                    for ch in sorted(self.eeprom_rows):
                        row = self.eeprom_rows[ch]
                        replies.append(f"{ch},{row['endpointA']},{row['rest']},{row['endpointB']}")
                elif line == "2":
                    self._cancel_scheduled()
                    self.neutral()
                    replies.append("NEUTRAL")
                elif line == "1":
                    self._enable_outputs()
                    self.targets = {}
                    self._write("1")                    # onboard animation: firmware poses and limits
                    replies.append("RUNNING")
                else:
                    self._lids(line)
                    replies.append(line)
        return {"replies": replies}

    def neutral(self):
        self._enable_outputs()
        self._write("2")
        self.targets = {}
        self.autoblink = False
        for ch, item in self.cal.items():
            self.commanded[ch] = item.rest

    def release(self, mimic=False):
        """Give the port to the browser (calibrators / Face Control mimic)."""
        self._cancel_scheduled()
        if self.ser is not None:
            try:
                self._write("0")
            except ApiError:
                pass
        ser, self.ser = self.ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        self.released = True
        self.mimic = mimic
        self.serial_state = "disconnected"
        self._reset_outputs_state()
        self.add_event("state", text="serial released to browser" + (" (mimic)" if mimic else ""))

    def reclaim(self):
        """Reopen the port (also the way to retry after fault/mismatch).
        Sends ``0`` before closing a port that is still open; then the normal
        connect handshake (banner + ``ALL`` only)."""
        with self.lock:
            self._cancel_scheduled()
            if self.ser is not None:
                try:
                    self._write("0")
                except ApiError:
                    pass
                ser, self.ser = self.ser, None
                try:
                    ser.close()
                except Exception:
                    pass
            self.mimic = False
            self.released = False
            self.serial_state = "disconnected"
            self._reset_outputs_state()
        return self.connect_serial()

    # ---------------- IRIS
    def handle_iris_message(self, message):
        """Messages from IRIS's websocket (we are a ``head_client``)."""
        if not isinstance(message, dict):
            return
        if message.get("type") == "head_event" and isinstance(message.get("event"), dict):
            # Optional IRIS_PATCH.md broadcast: other clients' status/user/reply.
            message = message["event"]
            if message.get("type") not in ("status", "user", "reply", "speech_done"):
                return
        kind = message.get("type")
        with self.lock:
            now = self.clock()
            if kind == "head_ready":
                self.iris_connected = True
                self.add_event("state", text="IRIS connected")
                return
            if kind == "sys" or kind in ("memory", "skills", "voices", "jarvis", "playback_ready"):
                return      # keep-alive style traffic; not motion activity
            if kind in ("head_jaw", "head_speech", "head_action", "status", "user", "reply", "speech_done"):
                self.last_iris = now
            if kind == "head_jaw":
                if now - getattr(self, "last_jaw_event", 0) >= 0.1:
                    self.last_jaw_event = now
                    self.add_event("jaw", level=message.get("level"))
                pulse = jaw_pulse_live(self.cal[JAW_CHANNEL], message.get("level"))
                if not self.iris_speaking and pulse > self.cal[JAW_CHANNEL].rest:
                    self.iris_speaking = True
                    self.iris_state = "speaking"
                    self.add_event("speaking")
                if self.iris_speaking:
                    self.speech_end_at = now + 1.2
                if self._iris_can_move():
                    self._enable_outputs()
                    self._set_target(JAW_CHANNEL, pulse)
                    self.jaw_silence_at = now + 0.18
            elif kind == "head_speech":
                emotion = str(message.get("emotion") or "calm")
                self.add_event("emotion", emotion=emotion)
                if not self.iris_speaking:
                    self.iris_speaking = True
                    self.iris_state = "speaking"
                    self.add_event("speaking")
                self.speech_end_at = now + 4.0
                if self._iris_can_move():
                    self.apply_speech_emotion(emotion)
            elif kind == "head_action":
                action = str(message.get("action") or "")
                self.add_event("state", text=f"IRIS head_action {action}")
                if self._iris_can_move(allow_enable=True):
                    try:
                        self.apply_iris_action(action)
                    except ApiError as exc:
                        self.last_error = exc.message
            elif kind == "status":
                state = message.get("state")
                if state in ("idle", "listening", "thinking", "speaking"):
                    self.iris_state = state
                    if state == "listening":
                        self.add_event("listening")
                    else:
                        self.add_event("state", text=f"iris {state}")
            elif kind == "user":
                self.add_event("user_said", text=message.get("text"))
            elif kind == "reply":
                self.add_event("reply", text=message.get("text"))
            elif kind == "speech_done":
                self._speech_finished()

    def _iris_can_move(self, allow_enable=False):
        if self.released or self.serial_state != "ready" or self.ser is None:
            return False
        if self.outputs_on:
            return True
        return allow_enable and bool(self.config.get("iris_may_enable_outputs"))

    def _speech_finished(self):
        if self.iris_speaking:
            self.iris_speaking = False
            self.iris_state = "idle"
            self.speech_end_at = None
            self.add_event("speech_done")
            # app.js runNextSpeechMotion(): Calm 350 ms after speech ends.
            gen = self.generation
            self.scheduled.append((self.clock() + 0.35, gen,
                                   lambda: self._iris_can_move() and self.apply_speech_emotion("calm")))

    def apply_speech_emotion(self, name="calm"):
        """app.js applySpeechEmotion(): app gesture pose, jaw excluded."""
        wanted = APP_SPEECH_ALIASES.get(str(name).lower(), "Calm")
        return self._apply_pulses(APP_GESTURES[wanted], skip=(JAW_CHANNEL,))

    def apply_jarvis_emotion(self, name):
        """jarvis.js applyHeadEmotion(): neutral + (target-neutral)*strength."""
        name = name if name in JARVIS_POSES else "calm"
        strength = JARVIS_STRENGTH.get(name, .65)
        pulses = {}
        for ch, target in JARVIS_POSES[name].items():
            rest = self.cal[ch].rest
            pulses[ch] = rest if name == "calm" else js_round(rest + (target - rest) * strength)
        return self._apply_pulses(pulses)

    def apply_iris_action(self, action):
        """jarvis.js applyHeadAction() with the CSV endpoints instead of the
        page's older HEAD_SERVOS table. Up = endpoint A for CH1 (CSV label
        "Up") and CH3 (same direction app.js/jarvis.js use once EEPROM is loaded)."""
        c = self.cal
        self._cancel_scheduled()
        if action == "close_eyes":
            self._lids("A0"); self._lids("B1")
        elif action == "open_eyes":
            self._lids("B0"); self._lids("A1")
        elif action == "blink":
            self._lids("A0"); self._lids("B1")
            self._later(0.19, lambda: (self._lids("B0"), self._lids("A1")))
        elif action in ("wink_left", "wink_right"):
            self._lids("A0"); self._lids("E1" if action == "wink_left" else "E2")
            self._later(0.55, lambda: (self._lids("E0"), self._lids("A1")))
        elif action == "look_left":
            self._apply_pulses({0: c[0].a, 2: c[2].a})
        elif action == "look_right":
            self._apply_pulses({0: c[0].b, 2: c[2].b})
        elif action == "look_up":
            self._apply_pulses({1: c[1].a, 3: c[3].a})
        elif action == "look_down":
            self._apply_pulses({1: c[1].b, 3: c[3].b})
        elif action == "look_center":
            self._apply_pulses({ch: c[ch].rest for ch in (0, 1, 2, 3)})
        elif action == "look_around":
            self._apply_pulses({0: c[0].b, 2: c[2].b})
            def second():
                self._apply_pulses({0: c[0].a, 2: c[2].a})
                self._later(0.85, lambda: self._apply_pulses({0: c[0].rest, 2: c[2].rest}))
            self._later(0.7, second)
        elif action in JARVIS_POSES:
            self.apply_jarvis_emotion(action)
        else:
            return False
        return True

    # ---------------- speech played by the agent (/api/head/speak)
    def begin_own_speech(self, text):
        with self.lock:
            self.last_iris = self.clock()
            self.iris_speaking = True
            self.iris_state = "speaking"
            self.speech_end_at = None
            self.add_event("speaking", text=text)

    def end_own_speech(self):
        with self.lock:
            self._speech_finished()

    def drive_envelope_level(self, level):
        with self.lock:
            self.last_iris = self.clock()
            self.speech_end_at = self.clock() + 1.2
            if self._iris_can_move():
                self._set_target(JAW_CHANNEL, jaw_pulse_envelope(self.cal[JAW_CHANNEL], level))

    def speak(self, text, lang="auto"):
        text = str(text or "").strip()
        if not text:
            raise ApiError(400, "text is required")
        if lang not in ("auto", "en", "ta"):
            raise ApiError(400, "lang must be auto, en or ta")
        with self.lock:
            self.note_hub()
        if self.speech_queue is None or self.iris_link is None:
            raise ApiError(503, "IRIS link not running")
        if not self.iris_connected:
            raise ApiError(503, "IRIS voice server not connected (ws://127.0.0.1:8766)")
        self.speech_queue.put((text, lang))
        return {"queued": True, "text": text, "lang": lang, "pending": self.speech_queue.qsize()}

    def ask(self, text):
        """Ask IRIS a question as if it had been spoken: IRIS thinks, answers aloud on this laptop with jaw
        sync, and the conversation shows up as user_said / reply events."""
        text = str(text or "").strip()
        if not text or len(text) > 500:
            raise ApiError(400, "text is required (at most 500 characters)")
        with self.lock:
            self.note_hub()
        if self.speech_queue is None or self.iris_link is None:
            raise ApiError(503, "IRIS link not running")
        if not self.iris_connected:
            raise ApiError(503, "IRIS voice server not connected (ws://127.0.0.1:8766)")
        self.speech_queue.put((text, "auto", "ask"))
        return {"queued": True, "text": text, "pending": self.speech_queue.qsize()}

    # ---------------- 50 ms tick: scheduler, jaw silence, watchdog, rate limit
    def tick(self):
        with self.lock:
            now = self.clock()
            due = [item for item in self.scheduled if item[0] <= now]
            if due:
                self.scheduled = [item for item in self.scheduled if item[0] > now]
                for _, gen, fn in sorted(due, key=lambda item: item[0]):
                    if gen == self.generation:
                        try:
                            fn()
                        except ApiError as exc:
                            self.last_error = exc.message
            if self.jaw_silence_at is not None and now >= self.jaw_silence_at:
                self.jaw_silence_at = None
                if self._iris_can_move():
                    self._set_target(JAW_CHANNEL, self.cal[JAW_CHANNEL].rest)
            if self.speech_end_at is not None and now >= self.speech_end_at:
                self._speech_finished()
            self._watchdog(now)
            if not (self.outputs_on and self.ser is not None and self.serial_state == "ready"):
                return
            for ch in sorted(self.targets):
                target, current = self.targets[ch], self.commanded[ch]
                if current is None:
                    current = self.cal[ch].rest
                if target == current:
                    continue
                step = self.max_step(ch)
                nxt = current + clamp(target - current, -step, step)
                item = self.cal[ch]
                nxt = clamp(nxt, item.lo, item.hi)     # never outside the CSV range
                try:
                    self._write(f"C{ch} {nxt}")
                except ApiError:
                    return
                self.commanded[ch] = nxt
            for ch in [ch for ch, t in self.targets.items() if self.commanded[ch] == t]:
                del self.targets[ch]

    def _watchdog(self, now):
        if not self.outputs_on or self.watchdog_idle or self.serial_state != "ready" or self.ser is None:
            return
        contacts = [t for t in (self.last_hub, self.last_iris) if t is not None]
        last = max(contacts) if contacts else None
        if last is None or now - last > self.config["watchdog_s"]:
            self._cancel_scheduled()
            try:
                self.neutral()
                self._lids("A1")
            except ApiError:
                return
            self.watchdog_idle = True
            self.add_event("state", text="watchdog: no hub/IRIS contact - neutral + auto-blink")

    # ---------------- status
    def calibration_report(self):
        return {"csv": [self.cal[ch].table() for ch in range(8)],
                "eeprom": [self.eeprom_rows[ch] for ch in sorted(self.eeprom_rows)],
                "mismatches": list(self.calibration_problems)}

    def status(self):
        with self.lock:
            channels = []
            for ch in range(16):
                item = self.cal[ch]
                channels.append({
                    "id": CHANNEL_IDS[ch], "channel": ch, "name": item.name,
                    "pulseA": item.a, "pulseB": item.b, "labels": [item.label_a, item.label_b],
                    "homeUs": item.rest, "commandUs": self.commanded[ch] if self.outputs_on else None,
                    "csvStatus": item.status, "trusted": item.trusted,
                })
            return {
                "identity": IDENTITY,
                "serial": {"port": self.port, "state": self.serial_state, "banner": self.banner,
                           "released": self.released},
                "channels": channels,
                "iris": {"connected": self.iris_connected, "state": self.iris_state},
                "mimic": self.mimic,
                "outputs": "on" if self.outputs_on else "off",
                "autoblink": self.autoblink,
                "watchdogIdle": self.watchdog_idle,
                "calibration": self.calibration_report(),
                "lastError": self.last_error,
            }


# ---------------------------------------------------------------- IRIS link
class IrisLink:
    """head_client connection to IRIS (reconnects every iris_reconnect_s) and
    a speech worker that asks IRIS to synthesise text with the existing
    ``{"type":"say"}`` message, then plays the WAV here with jaw sync."""

    def __init__(self, agent: HeadAgent, url, reconnect_s=2.0, log=print):
        self.agent, self.url, self.reconnect_s, self.log = agent, url, reconnect_s, log

    @staticmethod
    def _client():
        from websockets.sync.client import connect   # lazy: tests run without websockets
        return connect

    def run(self, stop):
        while not stop.is_set():
            try:
                connect = self._client()
            except ImportError:
                self.log("[iris] websockets not installed; IRIS link disabled")
                return
            try:
                with connect(self.url, open_timeout=3, max_size=32 * 1024 * 1024) as ws:
                    ws.send(json.dumps({"type": "head_client"}))
                    while not stop.is_set():
                        try:
                            raw = ws.recv(timeout=1.0)
                        except TimeoutError:
                            continue
                        if isinstance(raw, str):
                            try:
                                self.agent.handle_iris_message(json.loads(raw))
                            except json.JSONDecodeError:
                                pass
            except Exception as exc:
                if self.agent.iris_connected:
                    self.log(f"[iris] link lost: {exc}")
            with self.agent.lock:
                if self.agent.iris_connected:
                    self.agent.iris_connected = False
                    self.agent.add_event("state", text="IRIS disconnected")
            stop.wait(self.reconnect_s)

    def synthesize(self, text):
        """Separate (normal) client connection: send say, return the WAV bytes."""
        connect = self._client()
        with connect(self.url, open_timeout=3, max_size=32 * 1024 * 1024) as ws:
            ws.send(json.dumps({"type": "say", "text": text}))
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                raw = ws.recv(timeout=max(0.1, deadline - time.monotonic()))
                if isinstance(raw, (bytes, bytearray)):
                    return bytes(raw)
        raise TimeoutError("IRIS did not return audio")

    def ask_stream(self, text):
        """Separate (normal) client connection: send a typed question; yield ("reply", text) and
        ("wav", bytes) as IRIS answers. IRIS streams one WAV per sentence and ends with speech_done."""
        connect = self._client()
        with connect(self.url, open_timeout=3, max_size=32 * 1024 * 1024) as ws:
            ws.send(json.dumps({"type": "text", "text": text}))
            started = replied = False
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                raw = ws.recv(timeout=max(0.1, deadline - time.monotonic()))
                if isinstance(raw, (bytes, bytearray)):
                    yield "wav", bytes(raw)
                    continue
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                kind = message.get("type")
                # IRIS greets every new connection with "idle / ready": the answer only ends after OUR question
                # started ("user"), its "reply" arrived, and the last sentence was sent ("speech_done").
                if kind == "user":
                    started = True
                elif kind == "reply":
                    replied = True
                    yield "reply", message.get("text", "")
                elif kind == "error":
                    raise RuntimeError(message.get("text") or "IRIS error")
                elif kind == "speech_done" and replied:
                    return
                elif (kind == "status" and message.get("state") == "idle" and started
                      and message.get("detail") in ("ready", "duplicate ignored", "heard nothing")):
                    return

    def play_with_jaw(self, wav):
        """Play a WAV on this laptop and move the jaw from its envelope (same curve as the browser)."""
        agent = self.agent
        levels = speech_envelope(wav)
        done = threading.Event()
        if agent.audio_player:
            threading.Thread(target=lambda: (agent.audio_player(wav), done.set()), daemon=True).start()
        else:
            done.set()
        start = time.monotonic()
        for index, level in enumerate(levels):
            agent.drive_envelope_level(level)
            delay = start + (index + 1) * 0.05 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        agent.drive_envelope_level(0.0)
        done.wait(30)

    def speech_worker(self, stop):
        agent = self.agent
        while not stop.is_set():
            try:
                job = agent.speech_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            text, lang = job[0], job[1]
            mode = job[2] if len(job) > 2 else "say"
            try:
                agent.begin_own_speech(text if mode == "say" else "")
                if mode == "say":
                    self.play_with_jaw(self.synthesize(text))
                else:
                    agent.add_event("user_said", text=text)
                    for kind, payload in self.ask_stream(text):
                        if kind == "reply":
                            agent.add_event("reply", text=payload)
                        else:
                            self.play_with_jaw(payload)
                agent.end_own_speech()
            except Exception as exc:
                with agent.lock:
                    agent.last_error = f"{mode} failed: {exc}"
                agent.add_event("state", text=f"{mode} failed: {exc}")
                agent.end_own_speech()


def winsound_player(wav):
    try:
        import winsound
    except ImportError:
        return
    winsound.PlaySound(wav, winsound.SND_MEMORY)


# ---------------------------------------------------------------- HTTP API
def make_handler(agent: HeadAgent, token: str):
    token_bytes = token.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "HeadAgent/1"

        def log_message(self, fmt, *args):   # quiet
            pass

        def _origin(self):
            """The Face Control page's origin when it is one we allow, else None."""
            origin = self.headers.get("Origin")
            return origin if origin and origin in agent.config.get("face_origins", []) else None

        def _reply(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            if self._origin():
                self.send_header("Access-Control-Allow-Origin", self._origin())
                self.send_header("Vary", "Origin")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            supplied = (self.headers.get("X-Head-Token") or "").encode("utf-8")
            if not hmac.compare_digest(supplied, token_bytes):
                try:   # drain the body so the client sees the 401, not a reset
                    length = min(int(self.headers.get("Content-Length") or 0), 65536)
                    if length:
                        self.rfile.read(length)
                except (ValueError, OSError):
                    pass
                self.close_connection = True
                self._reply(401, {"error": "missing or wrong X-Head-Token"})
                return False
            agent.note_hub()
            return True

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 65536:
                raise ApiError(413, "body too large")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ApiError(400, "body must be JSON")
            if not isinstance(data, dict):
                raise ApiError(400, "body must be a JSON object")
            return data

        def _dispatch(self, method):
            if self.headers.get("Origin") and not self._origin():
                self.close_connection = True
                return self._reply(403, {"error": "origin not allowed"})
            if not self._authorized():
                return
            url = urlparse(self.path)
            try:
                if method == "GET" and url.path == "/api/head":
                    return self._reply(200, agent.status())
                if method == "GET" and url.path == "/api/head/events":
                    after = int((parse_qs(url.query).get("after") or ["0"])[0])
                    return self._reply(200, agent.events_after(after, wait_s=1.0))
                if method == "POST" and url.path == "/api/head/pose":
                    return self._reply(200, agent.pose(self._body().get("joints")))
                if method == "POST" and url.path == "/api/head/action":
                    return self._reply(200, agent.action(self._body().get("action")))
                if method == "POST" and url.path == "/api/head/speak":
                    body = self._body()
                    return self._reply(200, agent.speak(body.get("text"), body.get("lang") or "auto"))
                if method == "POST" and url.path == "/api/head/ask":
                    return self._reply(200, agent.ask(self._body().get("text")))
                if method == "POST" and url.path == "/api/head/face":
                    return self._reply(200, agent.face_commands(self._body().get("lines")))
                if method == "POST" and url.path == "/api/head/heartbeat":
                    self._body()
                    return self._reply(200, {"alive": True})
                return self._reply(404, {"error": "not found"})
            except ApiError as exc:
                return self._reply(exc.status, {"error": exc.message, **exc.extra})
            except ValueError as exc:
                return self._reply(400, {"error": str(exc)})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_OPTIONS(self):
            # CORS preflight from the Face Control page (custom X-Head-Token header).
            if not self._origin():
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", self._origin())
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Head-Token")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def claim_port(port):
    """One head agent per HTTP port. Windows' address reuse would let a second agent bind the same port
    (and refusing reuse blocks restarts for minutes after a stop), so a named mutex decides instead."""
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, f"RoboAttisHeadAgent-{int(port)}")
    already = kernel32.GetLastError() == 183                     # ERROR_ALREADY_EXISTS
    claim_port.handle = handle                                   # held for the life of the process
    return bool(handle) and not already


def make_server(agent, host, port, token):
    server = ThreadingHTTPServer((host, port), make_handler(agent, token))
    server.daemon_threads = True
    return server


def tick_loop(agent, stop):
    period = agent.config["tick_ms"] / 1000.0
    nxt = time.monotonic()
    while not stop.is_set():
        try:
            agent.tick()
        except Exception as exc:   # keep ticking; report
            agent.last_error = f"tick error: {exc}"
        nxt += period
        delay = nxt - time.monotonic()
        if delay < 0:
            nxt = time.monotonic()
            delay = 0
        stop.wait(delay)


def main(argv=None):
    parser = argparse.ArgumentParser(description="InMoov head agent (owns the face Uno)")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--port", help="serial port override, e.g. COM9 (default: config 'port')")
    parser.add_argument("--no-iris", action="store_true", help="do not connect to IRIS")
    parser.add_argument("--parent-pid", type=int, default=0,
                        help="when this process (e.g. Studio) exits: outputs off, then stop")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.port:
        config["port"] = args.port
    if not claim_port(config["http_port"]):
        print(f"[head] another head agent already serves port {config['http_port']}; not starting a second one")
        return 2
    agent = HeadAgent(config, audio_player=winsound_player if config.get("play_speech_audio") else None)
    stop = threading.Event()
    threads = [threading.Thread(target=tick_loop, args=(agent, stop), daemon=True, name="tick"),
               threading.Thread(target=agent.connector_loop, args=(stop,), daemon=True, name="serial-connect"),
               threading.Thread(target=agent.reader_loop, args=(stop,), daemon=True, name="serial-read")]
    if not args.no_iris:
        link = IrisLink(agent, config["iris_url"], config["iris_reconnect_s"])
        agent.iris_link, agent.speech_queue = link, queue.Queue(maxsize=20)
        threads += [threading.Thread(target=link.run, args=(stop,), daemon=True, name="iris"),
                    threading.Thread(target=link.speech_worker, args=(stop,), daemon=True, name="speech")]
    for thread in threads:
        thread.start()
    if args.parent_pid:
        def watch_parent():
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            try:
                from parent_watch import wait_for_exit
                wait_for_exit(args.parent_pid)
            except Exception as exc:                       # never leave the face powered by mistake
                print(f"[head] parent watch failed: {exc}")
                return
            try:
                try:
                    print("[head] parent exited: outputs off, stopping")
                except OSError:
                    pass                                    # the parent's output pipe is gone with it
                with agent.lock:
                    agent.stop()
                    if agent.ser is not None:
                        try:
                            agent.ser.close()
                        except Exception:
                            pass
            finally:
                os._exit(0)                                 # whatever happened above, never outlive the parent
        threading.Thread(target=watch_parent, daemon=True, name="parent").start()
    server = make_server(agent, config["http_host"], int(config["http_port"]), config["token"])
    print(f"[head] {IDENTITY} on http://{config['http_host']}:{config['http_port']}/api/head "
          f"(token in {args.config}); outputs OFF until a pose/action arrives")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        with agent.lock:
            agent.stop()
            if agent.ser is not None:
                try:
                    agent.ser.close()
                except Exception:
                    pass
        server.server_close()
        print("[head] stopped; outputs off")


if __name__ == "__main__":
    main()
