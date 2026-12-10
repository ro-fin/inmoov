"""RoboAttis Hand Controller.

One window for driving the robotic hand: live camera gesture tracking, manual joint
sliders, presets, per-joint travel calibration and the Arduino serial link.

Pose math and gesture classification are reused from gesture_control_tracker.py, and
the serial protocol (POSE / HOME / PING / STATUS / HELP) is unchanged.
"""

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from tkinter import messagebox, simpledialog, ttk

import cv2
import mediapipe as mp
from PIL import Image, ImageTk

from gesture_control_tracker import (
    BAUD_RATE,
    HAND_CONNECTIONS,
    LANDMARK_TO_SERVO,
    SAFE_LIMITS,
    SERIAL_KEEPALIVE_SECONDS,
    SERIAL_MIN_DELTA,
    SERVO_COLORS,
    SERVO_NAMES,
    HandTracker,
    TrackerConfig,
    clamp_pose_value,
    find_candidate_ports,
    openness_to_closure,
)
from hand_pose3d import LandmarkFilter, PoseFilter, ValueStabilizer, landmark_cutoff, pose_from_world
from perception import body_map
from studio_client import StudioClient

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

import numpy as np


APP_TITLE = "RoboAttis Hand Controller"
BASE_PATH = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
SETTINGS_PATH = Path(__file__).resolve().parent / "controller_settings.json"
NO_HAND_GRACE_SECONDS = 0.35
POSE_MODEL = Path(__file__).resolve().parent / "pose_landmarker_lite.task"
# Fallback people detector: at a desk only head and shoulders are visible and the pose model may find nobody.
FACE_DETECTOR_MODEL = Path(__file__).resolve().parent / "face_detector_short.tflite"
FACE_FALLBACK_SECONDS = 0.2     # face check at most 5 Hz, only while the pose model sees nobody
# Thin body skeleton: shoulders, arms, torso (MediaPipe Pose landmark indices).
BODY_CONNECTIONS = ((11, 12), (11, 13), (13, 15), (12, 14), (14, 16), (11, 23), (12, 24), (23, 24))
STUDIO_SEND_SECONDS = 0.05     # camera targets to Studio, 20 Hz
STUDIO_HANDS_SECONDS = 0.1     # hands display to Studio, 10 Hz
PEOPLE_SECONDS = 0.5           # people summary to Studio, 2 Hz
# Short confirmations for Studio actions that change what the robot may do.
STUDIO_DONE_MESSAGES = {"enable": "Joint enabled at home", "release": "Joint released", "follow": "Camera follow updated",
                        "motion": "Motion started", "motion stop": "Motion stopped", "autonomy": "Autonomy updated",
                        "speak": "Sent to IRIS", "release all": "All body outputs off", "head": "Sent to the head",
                        "hands owner": "Hands board owner changed"}
# Body joint groups, in rail order.
BODY_GROUPS = (("leftArm", "Left arm"), ("rightArm", "Right arm"), ("torso", "Torso"), ("head", "Neck"))
CAMERA_STALL_SECONDS = 12.0
MIN_TRAVEL_SPAN = 10
ROBOT_SIDES = ("right", "left")
PORT_SCAN_SECONDS = 2.0
LOG_MAX_LINES = 600
RESOLUTIONS = ("640x480", "800x600", "1280x720", "1920x1080")

# Theme: Swiss/minimal dark operator console (ui-ux-pro-max neutrals + RoboAttis cyan).
# Every text pair is >= 4.5:1 and every data bar / focus ring >= 3:1 (WCAG AA), verified.
BG = "#0D1117"
HEADER = "#10161D"
SURFACE = "#151B23"          # cards
SURFACE2 = "#1E252E"         # buttons, inputs
SURFACE3 = "#28303A"         # hover
PRESSED = "#323B46"
BORDER = "#30363D"
TRACK = "#2D3540"            # slider / bar track
TRACK_HI = "#4A5A70"         # allowed-travel band
TEXT = "#E6EDF3"
MUTED = "#94A3B8"
FAINT = "#8B97A6"
ACCENT = "#3FC6F5"           # RoboAttis cyan: primary action, focus ring, selection
ACCENT_HOVER = "#6BD5FA"
ACCENT_DIM = "#123447"
ON_ACCENT = "#05141C"
OK = "#3DDC97"
WARN = "#F5B83D"
DANGER = "#C62F38"
DANGER_HOVER = "#D23944"
DANGER_PRESSED = "#A8262E"
ON_DANGER = "#FFFFFF"
KNOB = "#FFFFFF"
OVERLAY = "#0B1218"          # chips and cards drawn over the video
VIDEO_BG = "#05080B"
DIM_TEXT = "#B4C0CC"         # the tracked hand that is not driving a robot hand
DIM_BAR = "#8B97A6"

JOINT_LABELS = {
    "thumb": "Thumb",
    "index": "Index",
    "middle": "Middle",
    "ring": "Ring",
    "pinky": "Pinky",
    "wrist": "Wrist",
}
JOINT_COLORS = {name: "#{:02X}{:02X}{:02X}".format(b[2], b[1], b[0]) for name, b in SERVO_COLORS.items()}
JOINT_MAX = {name: SAFE_LIMITS[name][1] for name in SERVO_NAMES}
FINGERS = ("thumb", "index", "middle", "ring", "pinky")

# Joint values are closure: 0 = open (servo at its minimum angle), joint max = fully closed
# (servo at its maximum angle). The wrist is rotation, 80 = centre. Finger presets leave the wrist alone.
_OPEN = {name: 0 for name in FINGERS}
# Matches the firmware's HOME / power-up pose: hand open, wrist centred.
HOME_POSE = {**_OPEN, "wrist": 80}
_SHUT = {name: JOINT_MAX[name] for name in FINGERS}
BUILTIN_PRESETS = (
    ("Open hand", dict(_OPEN)),
    ("Fist", dict(_SHUT)),
    ("Point", {**_SHUT, "index": 0}),
    ("Peace", {**_SHUT, "index": 0, "middle": 0}),
    ("Thumbs up", {**_SHUT, "thumb": 0}),
    ("Rock on", {**_SHUT, "thumb": 0, "index": 0, "pinky": 0}),
    ("Call me", {**_SHUT, "thumb": 0, "pinky": 0}),
    ("OK sign", {**_OPEN, "thumb": JOINT_MAX["thumb"] // 2, "index": JOINT_MAX["index"] // 2}),
    ("Neutral", dict(HOME_POSE)),
    ("Wrist left", {"wrist": 0}),
    ("Wrist center", {"wrist": JOINT_MAX["wrist"] // 2}),
    ("Wrist right", {"wrist": JOINT_MAX["wrist"]}),
)

DEFAULT_SETTINGS = {
    "camera_index": 0,
    "camera_name": "",
    "resolution": "640x480",
    "mirror": True,
    "smoothing": 0.22,
    "dead_zone": 7,
    "send_hz": 20,
    "no_hand": "neutral",
    "follow_hand": "both",
    "swap_hands": True,
    "tracking_method": "3d",
    "landmark_smoothing": 0.2,
    "wrist_mode": "rotation",
    "wrist_reverse": False,
    "auto_connect": True,
    "show_pose_traffic": False,
    "body_tracking": True,
    "swap_body": False,
    "body_overrides": {},
    "hands_owner": "controller",
    "travel": {name: [0, JOINT_MAX[name]] for name in SERVO_NAMES},
    "user_presets": {},
}

SCALE = 1.0


def px(value: float) -> int:
    return int(round(value * SCALE))


def load_settings() -> dict:
    settings = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        stored = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return settings
    for key, value in stored.items():
        if key == "travel" and isinstance(value, dict):
            for name in SERVO_NAMES:
                pair = value.get(name)
                if isinstance(pair, list) and len(pair) == 2:
                    lo = max(0, min(JOINT_MAX[name], int(pair[0])))
                    hi = max(0, min(JOINT_MAX[name], int(pair[1])))
                    lo, hi = min(lo, hi), max(lo, hi)
                    # A collapsed range freezes the joint at one value; fall back to full travel.
                    if hi - lo >= MIN_TRAVEL_SPAN:
                        settings["travel"][name] = [lo, hi]
        elif key in settings and isinstance(value, type(settings[key])):
            settings[key] = value
    if settings["resolution"] not in RESOLUTIONS:
        settings["resolution"] = DEFAULT_SETTINGS["resolution"]
    return settings


def save_settings(settings: dict) -> None:
    try:
        SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[SETTINGS] Could not save: {exc}")


def list_webcams() -> list[str] | None:
    """Names of connected webcams, in the same DirectShow order OpenCV uses for camera indexes.

    Returns None when the list cannot be read, so the UI keeps its previous list.
    """
    try:
        import comtypes
        from pygrabber.dshow_graph import FilterGraph
    except ImportError:
        return None
    try:
        comtypes.CoInitialize()
        try:
            return list(FilterGraph().get_input_devices())
        finally:
            comtypes.CoUninitialize()
    except Exception:
        return None


def apply_dark_title_bar(root: tk.Tk, caption_hex: str, text_hex: str) -> None:
    """Colour the Windows title bar to match the app (dark mode on Windows 10, exact colour on Windows 11)."""
    def colorref(hex_color: str) -> ctypes.c_uint:
        r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
        return ctypes.c_uint(r | (g << 8) | (b << 16))

    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        dwm = ctypes.windll.dwmapi
        for attribute, value in (
            (20, ctypes.c_int(1)),           # DWMWA_USE_IMMERSIVE_DARK_MODE
            (19, ctypes.c_int(1)),           # same flag on older Windows 10 builds
            (35, colorref(caption_hex)),     # DWMWA_CAPTION_COLOR (Windows 11)
            (34, colorref(caption_hex)),     # DWMWA_BORDER_COLOR (Windows 11)
            (36, colorref(text_hex)),        # DWMWA_TEXT_COLOR (Windows 11)
        ):
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attribute, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


def is_bluetooth_port(port) -> bool:
    text = " ".join(filter(None, [port.description, port.hwid])).lower()
    return "bluetooth" in text or "bthenum" in text


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


SINGLE_INSTANCE_MUTEX = "RoboAttisHandControllerSingleton"
CAMERA_APP_TITLES = {"camera", "kamera", "caméra", "cámara", "fotocamera", "câmera"}


def acquire_single_instance():
    """Return a mutex handle, or None when another controller window is already open."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    if handle and kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.user32.MessageBoxW(
            None, "RoboAttis Hand Controller is already open.\nOnly one window can use the camera and board at a time.",
            APP_TITLE, 0x30,
        )
        return None
    return handle or True


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32),
    ]


class CameraAppCapture:
    """Reads frames from the Windows Camera app window, even when other windows cover it.

    Only a window titled exactly "Camera" that belongs to another process is accepted, so
    browser tabs, terminals or this controller (all of which may mention "camera") are never grabbed.
    """

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        handle = ctypes.c_void_p
        u, g = self.user32, self.gdi32
        u.GetWindowDC.argtypes = [handle]
        u.GetWindowDC.restype = handle
        u.ReleaseDC.argtypes = [handle, handle]
        u.PrintWindow.argtypes = [handle, handle, ctypes.c_uint]
        u.GetClientRect.argtypes = [handle, ctypes.POINTER(_RECT)]
        u.IsIconic.argtypes = [handle]
        u.IsWindow.argtypes = [handle]
        u.GetWindowThreadProcessId.argtypes = [handle, ctypes.POINTER(ctypes.c_ulong)]
        g.CreateCompatibleDC.argtypes = [handle]
        g.CreateCompatibleDC.restype = handle
        g.CreateCompatibleBitmap.argtypes = [handle, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = handle
        g.SelectObject.argtypes = [handle, handle]
        g.SelectObject.restype = handle
        g.DeleteObject.argtypes = [handle]
        g.DeleteDC.argtypes = [handle]
        g.GetDIBits.argtypes = [handle, handle, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        self.hwnd = None
        self.problem = ""

    @staticmethod
    def find_window():
        user32 = ctypes.windll.user32
        own_pid = os.getpid()
        found = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 20:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
            if buffer.value.strip().casefold() in CAMERA_APP_TITLES and pid.value != own_pid:
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(callback), 0)
        return found[0] if found else None

    def isOpened(self) -> bool:
        self.hwnd = self.find_window()
        return self.hwnd is not None

    def read(self):
        if self.hwnd is None or not self.user32.IsWindow(self.hwnd):
            if not self.isOpened():
                self.problem = "Windows Camera app window not found"
                return False, None
        if self.user32.IsIconic(self.hwnd):
            self.problem = "The Camera app is minimized - restore its window"
            return False, None
        rect = _RECT()
        self.user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width < 64 or height < 64:
            return False, None
        window_dc = self.user32.GetWindowDC(self.hwnd)
        memory_dc = self.gdi32.CreateCompatibleDC(window_dc)
        bitmap = self.gdi32.CreateCompatibleBitmap(window_dc, width, height)
        previous = self.gdi32.SelectObject(memory_dc, bitmap)
        try:
            # PW_CLIENTONLY | PW_RENDERFULLCONTENT: renders the app's own pixels, ignoring overlapping windows.
            if not self.user32.PrintWindow(self.hwnd, memory_dc, 0x1 | 0x2):
                return False, None
            info = _BITMAPINFOHEADER()
            info.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            info.biWidth, info.biHeight = width, -height
            info.biPlanes, info.biBitCount = 1, 32
            buffer = ctypes.create_string_buffer(width * height * 4)
            if not self.gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(info), 0):
                return False, None
        finally:
            self.gdi32.SelectObject(memory_dc, previous)
            self.gdi32.DeleteObject(bitmap)
            self.gdi32.DeleteDC(memory_dc)
            self.user32.ReleaseDC(self.hwnd, window_dc)
        self.problem = ""
        frame = np.frombuffer(buffer.raw, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
        return True, np.ascontiguousarray(frame)

    def release(self) -> None:
        self.hwnd = None


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------


class SerialLink:
    """Threaded serial connection; reports lines and state changes through callbacks."""

    def __init__(self, on_line, on_state) -> None:
        self._on_line = on_line
        self._on_state = on_state
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.link = None
        self.port = ""
        self.state = "disconnected"

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    def _set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        self._on_state(state, detail)

    def connect(self, port: str) -> None:
        if serial is None:
            self._set_state("error", "pyserial is not installed")
            return
        if self.state == "connecting":
            return
        self.disconnect(quiet=True)
        self._set_state("connecting", port)
        threading.Thread(target=self._connect_worker, args=(port,), daemon=True).start()

    def _connect_worker(self, port: str) -> None:
        auto = port == "auto"
        if auto:
            bluetooth = {p.device for p in serial.tools.list_ports.comports() if is_bluetooth_port(p)}
            candidates = [name for name in find_candidate_ports() if name not in bluetooth]
        else:
            candidates = [port]
        if not candidates:
            self._set_state("error", "No Arduino port found - plug in the board")
            return
        for name in candidates:
            self._on_line("sys", f"Opening {name} at {BAUD_RATE} baud...")
            try:
                link = serial.Serial(name, BAUD_RATE, timeout=0.1, write_timeout=0.2)
            except Exception as exc:
                self._on_line("err", f"{name}: {exc}")
                continue
            answered = self._handshake(link)
            if answered or not auto:
                if not answered:
                    self._on_line("sys", f"{name} opened but the board did not answer READY. Using it anyway.")
                with self._lock:
                    self.link = link
                    self.port = name
                self._stop.clear()
                threading.Thread(target=self._reader, args=(link,), daemon=True).start()
                self._set_state("ready", name)
                return
            self._on_line("sys", f"{name} did not answer, skipping.")
            link.close()
        self._set_state("error", "No RoboAttis board answered")

    def _handshake(self, link) -> bool:
        # Opening the port resets the board; it prints its READY banner after booting.
        # While an FTDI Nano sits in its bootloader, the Windows driver can replay the tail of
        # the previous session thousands of times; identical repeats are counted, not logged.
        opened = time.time()
        status_sent = False
        previous, repeats = None, 0
        while time.time() - opened < 5.0:
            if not status_sent and time.time() - opened > 2.5:
                try:
                    link.write(b"STATUS\n")
                except Exception:
                    return False
                status_sent = True
            try:
                raw = link.readline()
            except Exception:
                return False
            line = raw.decode("ascii", errors="ignore").strip()
            if not line:
                continue
            if line == previous:
                repeats += 1
                continue
            if repeats:
                self._on_line("sys", f"(ignored {repeats} repeated lines from the USB driver during board reset)")
                repeats = 0
            previous = line
            self._on_line("rx", line)
            if "READY" in line.upper() or line == "PONG":
                return True
        return False

    def _reader(self, link) -> None:
        while not self._stop.is_set():
            try:
                raw = link.readline()
            except Exception:
                if not self._stop.is_set():
                    self._drop("Connection lost")
                return
            line = raw.decode("ascii", errors="ignore").strip()
            if line:
                self._on_line("rx", line)

    def _drop(self, reason: str) -> None:
        with self._lock:
            link, self.link = self.link, None
        if link is not None:
            try:
                link.close()
            except Exception:
                pass
        self._set_state("error", reason)

    def send(self, line: str) -> bool:
        with self._lock:
            link = self.link
            if link is None or self.state != "ready":
                return False
            try:
                link.write(f"{line}\n".encode("ascii"))
                return True
            except Exception as exc:
                self._on_line("err", f"Write failed: {exc}")
        self._drop("Write failed")
        return False

    def disconnect(self, quiet: bool = False) -> None:
        self._stop.set()
        with self._lock:
            link, self.link = self.link, None
        if link is not None:
            try:
                link.close()
            except Exception:
                pass
        if not quiet or self.state == "ready":
            self._set_state("disconnected", "")


class CameraWorker(threading.Thread):
    """Reads frames, runs MediaPipe and the tracker pose math, renders the overlay."""

    def __init__(self, settings: dict, source: str = "device") -> None:
        super().__init__(daemon=True)
        width, height = (int(v) for v in settings["resolution"].split("x"))
        self.config = TrackerConfig(
            camera_index=int(settings["camera_index"]),
            capture_width=width,
            capture_height=height,
            port="none",
            baud=BAUD_RATE,
            smoothing=float(settings["smoothing"]),
            dead_zone=int(settings["dead_zone"]),
            mirror=bool(settings["mirror"]),
            send_when_no_hand=False,
            ros_enabled=False,
            ros_node_name="",
            ros_pose_topic="",
            ros_status_topic="",
            ros_command_topic="",
        )
        # The live settings dict is shared with the UI, so swap/follow changes apply instantly.
        self.settings = settings
        self.tracker = HandTracker(self.config)
        # One tracker per hand keeps median filtering and smoothing separate for each hand.
        self.hand_trackers = {"Right": HandTracker(self.config), "Left": HandTracker(self.config)}
        self.pose_filters = {"Right": PoseFilter(SERVO_NAMES), "Left": PoseFilter(SERVO_NAMES)}
        # Per hand: (image landmarks, world landmarks) smoothing, and the servo-step stabilizer.
        self.landmark_filters = {label: (LandmarkFilter(), LandmarkFilter()) for label in ("Right", "Left")}
        self.stabilizers = {label: ValueStabilizer() for label in ("Right", "Left")}
        self.pose_landmarker = None
        self.face_detector = None
        self.face_checked_at = 0.0
        self.face_people = (0, None)
        # Body landmarks get the same One Euro smoothing as the hands (image, world).
        self.body_filters = (LandmarkFilter(), LandmarkFilter())
        self.source = source
        self.display_size = (960, 720)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.latest = None
        self.seq = 0
        self.status = "starting"
        self.started_at = time.time()
        self.error = ""
        self.backend = ""

    def snapshot(self):
        with self.lock:
            return self.latest

    def stop(self) -> None:
        self.stop_event.set()

    def _fail(self, message: str) -> None:
        self.error = message
        self.status = "error"

    def _open_device(self):
        """Open the webcam, trying each backend until one actually delivers a frame."""
        index = self.config.camera_index
        for name, flag in (("DSHOW", cv2.CAP_DSHOW), ("MSMF", cv2.CAP_MSMF)):
            if self.stop_event.is_set():
                return None
            print(f"[CAM] Opening camera {index} via {name}...")
            capture = cv2.VideoCapture(index, flag)
            if not capture.isOpened():
                capture.release()
                continue
            capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.config.capture_width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config.capture_height)
            capture.set(cv2.CAP_PROP_FPS, 30)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            # USB webcams can take a few seconds to send their first frame after opening.
            deadline = time.time() + 4.0
            while time.time() < deadline and not self.stop_event.is_set():
                ok, frame = capture.read()
                if ok and frame is not None and frame.size:
                    self.backend = name
                    print(f"[CAM] Camera {index} live via {name}")
                    return capture
                time.sleep(0.05)
            print(f"[CAM] {name} opened but sent no frames")
            capture.release()
        return None

    def _open(self):
        if self.source == "window":
            capture = CameraAppCapture()
            deadline = time.time() + 10.0
            while time.time() < deadline and not self.stop_event.is_set():
                if capture.isOpened():
                    ok, _frame = capture.read()
                    if ok:
                        self.backend = "Camera app"
                        return capture
                time.sleep(0.25)
            self.error = capture.problem or "Windows Camera app window not found"
            return None
        capture = self._open_device()
        if capture is None:
            if CameraAppCapture.find_window() is not None:
                self.error = "The Windows Camera app is using the webcam.\nClose it, then press Start camera."
            else:
                self.error = (f"Camera {self.config.camera_index} is not sending video.\n"
                              "Check the cable, or another app may be using it.")
        return capture

    def run(self) -> None:
        capture = None
        landmarker = None
        try:
            capture = self._open()
            # A missing or busy webcam often comes back (replugged, other app closed), so keep retrying.
            while capture is None and self.source == "device" and not self.stop_event.is_set():
                self.status = "waiting"
                self.stop_event.wait(2.0)
                capture = self._open()
            if capture is None:
                if not self.stop_event.is_set():
                    self._fail(self.error)
                return
            landmarker = self.tracker._create_landmarker(num_hands=2)
            self.pose_landmarker = self._create_pose_landmarker()
            self.face_detector = self._create_face_detector()
            self.status = "live"
            capture = self._loop(capture, landmarker)
        except Exception as exc:
            self._fail(str(exc))
        finally:
            if capture is not None:
                capture.release()
            if landmarker is not None:
                landmarker.close()
            if self.pose_landmarker is not None:
                self.pose_landmarker.close()
            if self.face_detector is not None:
                self.face_detector.close()
            if self.status in ("live", "reconnecting", "waiting"):
                self.status = "stopped"

    def _create_pose_landmarker(self):
        """Body tracking for the arms and torso (FULL_ROBOT_PLAN.md step 4); None when the model is missing."""
        if not POSE_MODEL.is_file():
            print(f"[POSE] {POSE_MODEL.name} not found - body tracking off")
            return None
        tasks = mp.tasks
        options = tasks.vision.PoseLandmarkerOptions(
            base_options=tasks.BaseOptions(model_asset_path=str(POSE_MODEL)),
            running_mode=tasks.vision.RunningMode.VIDEO, num_poses=1,
            min_pose_detection_confidence=0.5, min_pose_presence_confidence=0.5, min_tracking_confidence=0.5)
        return tasks.vision.PoseLandmarker.create_from_options(options)

    def _create_face_detector(self):
        if not FACE_DETECTOR_MODEL.is_file():
            return None
        tasks = mp.tasks
        options = tasks.vision.FaceDetectorOptions(
            base_options=tasks.BaseOptions(model_asset_path=str(FACE_DETECTOR_MODEL)),
            running_mode=tasks.vision.RunningMode.VIDEO, min_detection_confidence=0.6)
        return tasks.vision.FaceDetector.create_from_options(options)

    def _faces(self, rgb_image, timestamp):
        """(count, nearest) from faces, for when the pose model cannot see a torso (close to the camera)."""
        now = time.monotonic()
        if self.face_detector is None or now - self.face_checked_at < FACE_FALLBACK_SECONDS:
            return self.face_people
        self.face_checked_at = now
        detections = self.face_detector.detect_for_video(rgb_image, timestamp).detections
        if not detections:
            self.face_people = (0, None)
            return self.face_people
        width, height = rgb_image.width, rgb_image.height
        boxes = [d.bounding_box for d in detections]
        box = max(boxes, key=lambda b: b.width * b.height)      # nearest = largest face
        face_w = box.width / width
        # An adult face is ~0.15 m wide; same ~60 degree lens estimate as the shoulder rule.
        distance = 0.15 / max(face_w * 1.15, 1e-3)
        self.face_people = (len(boxes), dict(x=round((box.origin_x + box.width / 2) / width, 3),
                                             y=round((box.origin_y + box.height / 2) / height, 3),
                                             distance_m=round(distance, 2), source="face"))
        return self.face_people

    def _track_body(self, rgb_image, timestamp):
        """Pose landmarks -> (image landmarks, body features, people summary); steadied like the hands."""
        if self.pose_landmarker is None or not self.settings.get("body_tracking", True):
            return None, {}, self._faces(rgb_image, timestamp)
        result = self.pose_landmarker.detect_for_video(rgb_image, timestamp)
        if not result.pose_landmarks:
            for landmark_filter in self.body_filters:
                landmark_filter.reset()
            return None, {}, self._faces(rgb_image, timestamp)
        now = time.monotonic()
        image_filter, world_filter = self.body_filters
        image_filter.min_cutoff = world_filter.min_cutoff = landmark_cutoff(self.settings.get("landmark_smoothing", 0.2))
        image = result.pose_landmarks[0]
        world = result.pose_world_landmarks[0] if result.pose_world_landmarks else None
        # Keep MediaPipe's per-landmark visibility on the smoothed points (hidden elbows are skipped).
        visibility = [getattr(lm, "visibility", 1.0) for lm in image]
        steady = lambda points: [SimpleNamespace(x=p.x, y=p.y, z=p.z, visibility=v) for p, v in zip(points, visibility)]
        smooth_image = steady(image_filter(image, now))
        smooth_world = steady(world_filter(world, now)) if world else None
        features = body_map.human_features(smooth_world, smooth_image, mirrored=self.config.mirror,
                                           swap=self.settings.get("swap_body", False)) if smooth_world else {}
        return smooth_image, features, body_map.people_summary(smooth_world, smooth_image)

    def _reconnect(self, capture):
        """Re-open the source after the feed drops; returns the new capture or None when stopping."""
        self.status = "reconnecting"
        print("[CAM] Feed lost, reconnecting...")
        capture.release()
        while not self.stop_event.is_set():
            capture = self._open()
            if capture is not None:
                self.status = "live"
                self.error = ""
                return capture
            self.stop_event.wait(1.0)
        return None

    def _track_hands(self, result) -> list[dict]:
        hands = []
        used = set()
        for index, landmarks in enumerate(result.hand_landmarks):
            detected = result.handedness[index][0].category_name if index < len(result.handedness) else "Right"
            label = detected
            if self.settings.get("swap_hands"):
                label = "Left" if label == "Right" else "Right"
            if label in used:
                label = "Left" if label == "Right" else "Right"
            used.add(label)
            tracker = self.hand_trackers[label]
            world = result.hand_world_landmarks[index] if index < len(result.hand_world_landmarks) else None
            # Steady the landmarks first, so the drawn skeleton, the gesture and the pose all agree.
            now = time.monotonic()
            image_filter, world_filter = self.landmark_filters[label]
            image_filter.min_cutoff = world_filter.min_cutoff = landmark_cutoff(self.settings.get("landmark_smoothing", 0.2))
            landmarks = image_filter(landmarks, now)
            world = world_filter(world, now) if world else None
            if self.settings.get("tracking_method", "3d") == "3d" and world:
                # Joint angles from 3D world landmarks: unaffected by how the hand is turned.
                # The wrist uses the anatomical label so both hands roll the same way.
                raw_pose = pose_from_world(world, label, wrist_mode=self.settings.get("wrist_mode", "rotation"),
                                           image_landmarks=landmarks, reverse_wrist=self.settings.get("wrist_reverse", False))
                raw_pose = {name: clamp_pose_value(name, value) for name, value in raw_pose.items()}
                gesture = tracker._classify_gesture(raw_pose, landmarks, detected)
                pose_filter = self.pose_filters[label]
                pose_filter.configure(self.config.smoothing, self.config.dead_zone)
                pose = pose_filter(raw_pose, time.monotonic())
            else:
                # Classic 2D method; pose math keeps MediaPipe's own label (its thumb geometry was tuned against it).
                raw_pose = tracker._extract_pose(landmarks, detected)
                gesture = tracker._classify_gesture(raw_pose, landmarks, detected)
                tracker.current_pose = tracker._apply_smoothing(tracker._filter_pose(raw_pose))
                pose = dict(tracker.current_pose)
            # Tracking and gesture names work in openness; the robot uses closure (open palm = 0).
            pose = openness_to_closure(pose)
            # Approximate values: snap to the servo's step so a value on a boundary cannot flicker.
            pose = {name: clamp_pose_value(name, value) for name, value in self.stabilizers[label](pose).items()}
            hands.append({"label": label, "gesture": gesture, "pose": pose, "landmarks": landmarks})
        for label, tracker in self.hand_trackers.items():
            if label not in used:
                tracker.pose_history.clear()
                self.pose_filters[label].reset()
                self.stabilizers[label].reset()
                for landmark_filter in self.landmark_filters[label]:
                    landmark_filter.reset()
        return hands

    def _pick_drivers(self, hands: list[dict]) -> list[dict]:
        """The hands that drive a robot hand: both in two-hand mode, otherwise at most one."""
        follow = self.settings.get("follow_hand", "auto")
        if follow == "both":
            return list(hands)
        if follow == "auto":
            chosen = next((hand for hand in hands if hand["label"] == "Right"), hands[0] if hands else None)
        else:
            chosen = next((hand for hand in hands if hand["label"].lower() == follow), None)
        return [chosen] if chosen else []

    def _render(self, frame, hands: list[dict], drivers: list[dict], body=None):
        """Scale the frame to fill the display box (cropping overflow) and draw thin landmarks."""
        frame_h, frame_w = frame.shape[:2]
        box_w, box_h = self.display_size
        scale = max(box_w / frame_w, box_h / frame_h)
        scaled_w, scaled_h = max(box_w, int(round(frame_w * scale))), max(box_h, int(round(frame_h * scale)))
        interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        resized = cv2.resize(frame, (scaled_w, scaled_h), interpolation=interpolation)
        off_x, off_y = (scaled_w - box_w) // 2, (scaled_h - box_h) // 2
        view = resized[off_y:off_y + box_h, off_x:off_x + box_w].copy()

        line = max(1, int(round(1.5 * SCALE)))
        if body is not None:
            # Body skeleton under the hands, thin and neutral so the hand colours stay readable.
            points = [(int(lm.x * scaled_w) - off_x, int(lm.y * scaled_h) - off_y) for lm in body]
            for start, end in BODY_CONNECTIONS:
                if min(getattr(body[start], "visibility", 1.0), getattr(body[end], "visibility", 1.0)) >= 0.5:
                    cv2.line(view, points[start], points[end], (245, 198, 63), line, cv2.LINE_AA)
        for hand in sorted(hands, key=lambda h: any(h is d for d in drivers)):
            points = [(int(lm.x * scaled_w) - off_x, int(lm.y * scaled_h) - off_y) for lm in hand["landmarks"]]
            driving = any(hand is d for d in drivers)
            for start, end in HAND_CONNECTIONS:
                servo_a, servo_b = LANDMARK_TO_SERVO.get(start, "wrist"), LANDMARK_TO_SERVO.get(end, "wrist")
                color = SERVO_COLORS[servo_a if servo_a == servo_b else "wrist"] if driving else (170, 170, 170)
                cv2.line(view, points[start], points[end], color, line, cv2.LINE_AA)
            for index, point in enumerate(points):
                radius = max(2, int(round((3 if index in (4, 8, 12, 16, 20) else 2) * SCALE)))
                color = SERVO_COLORS[LANDMARK_TO_SERVO.get(index, "wrist")] if driving else (200, 200, 200)
                cv2.circle(view, point, radius + 1, (16, 22, 28), -1, cv2.LINE_AA)
                cv2.circle(view, point, radius, color, -1, cv2.LINE_AA)
        return cv2.cvtColor(view, cv2.COLOR_BGR2RGB)

    def _loop(self, capture, landmarker):
        last_ts = 0
        last_good = time.time()
        fps = 0.0
        last_time = time.perf_counter()
        while not self.stop_event.is_set():
            ok, frame = capture.read()
            if not ok or frame is None:
                if time.time() - last_good > 2.0:
                    capture = self._reconnect(capture)
                    if capture is None:
                        return None
                    last_good = time.time()
                else:
                    time.sleep(0.05)
                continue
            last_good = time.time()
            if self.config.mirror:
                frame = cv2.flip(frame, 1)

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            timestamp = max(last_ts + 1, int(time.monotonic() * 1000))
            last_ts = timestamp
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = landmarker.detect_for_video(image, timestamp)
            body, features, people = self._track_body(image, timestamp)

            hands = self._track_hands(result)
            drivers = self._pick_drivers(hands)
            driver = drivers[0] if drivers else None

            now = time.perf_counter()
            fps = fps * 0.85 + (1.0 / max(now - last_time, 1e-6)) * 0.15 if fps else 1.0 / max(now - last_time, 1e-6)
            last_time = now

            display = self._render(frame, hands, drivers, body)
            with self.lock:
                self.seq += 1
                self.latest = {
                    "seq": self.seq,
                    "image": display,
                    "pose": driver["pose"] if driver else None,
                    "hand": driver["label"] if driver else None,
                    "gesture": driver["gesture"] if driver else "",
                    "hands": [(h["label"], h["gesture"], any(h is d for d in drivers), h["pose"]) for h in hands],
                    "fps": fps,
                    "body": features,
                    "people": people,
                    "size": (frame.shape[1], frame.shape[0]),
                    "time": time.time(),
                }
        return capture


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------


class FlatButton(tk.Label):
    """Flat button with distinct hover / pressed / selected / disabled states and a keyboard focus ring."""

    PALETTES = {
        # kind: (bg, hover bg, pressed bg, fg, active bg, active fg)
        "ghost": (SURFACE2, SURFACE3, PRESSED, TEXT, ACCENT_DIM, ACCENT),
        "primary": (ACCENT, ACCENT_HOVER, ACCENT, ON_ACCENT, ACCENT, ON_ACCENT),
        "danger": (DANGER, DANGER_HOVER, DANGER_PRESSED, ON_DANGER, DANGER, ON_DANGER),
        "seg": (SURFACE2, SURFACE3, PRESSED, MUTED, ACCENT_DIM, ACCENT),
        "live": (SURFACE2, SURFACE3, PRESSED, OK, SURFACE2, OK),
    }

    def __init__(self, master, text, command=None, kind="ghost", font=None, padx=12, pady=6, **kwargs) -> None:
        super().__init__(master, text=text, cursor="hand2", padx=px(padx), pady=px(pady), bd=0, font=font,
                         takefocus=1, highlightthickness=2, **kwargs)
        self.command = command
        self.kind = kind
        self.active = False
        self.enabled = True
        self.hover = False
        self.pressed = False
        self.bind("<Enter>", lambda _e: self._set_state(hover=True))
        self.bind("<Leave>", lambda _e: self._set_state(hover=False, pressed=False))
        self.bind("<ButtonPress-1>", lambda _e: self._set_state(pressed=True))
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<Return>", self._key_press)
        self.bind("<space>", self._key_press)
        self._paint()

    def _set_state(self, hover=None, pressed=None) -> None:
        if hover is not None:
            self.hover = hover
        if pressed is not None:
            self.pressed = pressed
        self._paint()

    def _click(self, event) -> None:
        self._set_state(pressed=False)
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        if self.enabled and inside and self.command is not None:
            self.command()

    def _key_press(self, _event=None) -> str:
        if self.enabled and self.command is not None:
            self.command()
        return "break"

    def _paint(self) -> None:
        bg, hover_bg, pressed_bg, fg, active_bg, active_fg = self.PALETTES[self.kind]
        if not self.enabled:
            self.configure(bg=SURFACE2, fg=FAINT, cursor="arrow", takefocus=0,
                           highlightbackground=SURFACE2, highlightcolor=SURFACE2)
            return
        if self.active:
            bg, fg = active_bg, active_fg
        elif self.pressed:
            bg = pressed_bg
        elif self.hover:
            bg = hover_bg
        # The ring blends into the button until it has keyboard focus, then shows in cyan.
        self.configure(bg=bg, fg=fg, cursor="hand2", takefocus=1, highlightbackground=bg,
                       highlightcolor=KNOB if self.kind == "primary" else ACCENT)

    def set_active(self, value: bool) -> None:
        self.active = value
        self._paint()

    def set_enabled(self, value: bool) -> None:
        if value == self.enabled:
            return
        self.enabled = value
        self._paint()

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self._paint()


class Segmented(tk.Frame):
    def __init__(self, master, options, command, font, bg=SURFACE) -> None:
        super().__init__(master, bg=bg)
        self.command = command
        self.buttons = {}
        for index, (value, label) in enumerate(options):
            button = FlatButton(self, label, lambda v=value: self.command(v), kind="seg", font=font, pady=7)
            button.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else px(2), 0))
            self.columnconfigure(index, weight=1, uniform="seg")
            self.buttons[value] = button

    def set(self, value) -> None:
        for key, button in self.buttons.items():
            button.set_active(key == value)


class Switch(tk.Canvas):
    def __init__(self, master, value: bool, command, bg=SURFACE) -> None:
        super().__init__(master, width=px(38), height=px(22), bg=bg, highlightthickness=2, highlightbackground=bg,
                         highlightcolor=ACCENT, takefocus=1, bd=0, cursor="hand2")
        self.value = value
        self.command = command
        self.bind("<ButtonRelease-1>", self._toggle)
        self.bind("<Return>", lambda _e: (self._toggle(), "break")[1])
        self.bind("<space>", lambda _e: (self._toggle(), "break")[1])
        self._draw()

    def _toggle(self, _event=None) -> None:
        self.value = not self.value
        self._draw()
        self.command(self.value)

    def _draw(self) -> None:
        self.delete("all")
        w, h = px(38), px(22)
        r = h // 2
        o = 2  # drawing starts inside the 2 px focus ring
        fill = ACCENT if self.value else TRACK_HI
        self.create_oval(o, o, o + h, o + h, fill=fill, outline=fill)
        self.create_oval(o + w - h, o, o + w, o + h, fill=fill, outline=fill)
        self.create_rectangle(o + r, o, o + w - r, o + h, fill=fill, outline=fill)
        knob = o + (w - h + px(3) if self.value else px(3))
        self.create_oval(knob, o + px(3), knob + h - px(6), o + h - px(3), fill=KNOB, outline="")


class Slider(tk.Canvas):
    """Canvas slider with a coloured fill, an allowed-range band and an optional ghost marker."""

    def __init__(self, master, vmin, vmax, value, color, on_change, step=1, height=26, bg=SURFACE) -> None:
        super().__init__(master, height=px(height), bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.vmin = vmin
        self.vmax = vmax
        self.step = step
        self.value = value
        self.color = color
        self.on_change = on_change
        self.ghost = None
        self.lo = vmin
        self.hi = vmax
        self.following = False
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<ButtonPress-1>", self._pointer)
        self.bind("<B1-Motion>", self._pointer)
        self.bind("<MouseWheel>", self._wheel)

    def _pad(self) -> int:
        return px(11)

    def _x(self, value) -> float:
        pad = self._pad()
        width = max(self.winfo_width() - 2 * pad, 1)
        return pad + (value - self.vmin) / (self.vmax - self.vmin) * width

    def _value_at(self, x):
        pad = self._pad()
        width = max(self.winfo_width() - 2 * pad, 1)
        raw = self.vmin + (x - pad) / width * (self.vmax - self.vmin)
        return self._quantize(raw)

    def _quantize(self, raw):
        stepped = round(raw / self.step) * self.step
        stepped = max(self.lo, min(self.hi, stepped))
        return int(stepped) if isinstance(self.step, int) else round(stepped, 4)

    def _pointer(self, event) -> str:
        self._user_set(self._value_at(event.x))
        return "break"

    def _wheel(self, event) -> str:
        direction = 1 if event.delta > 0 else -1
        multiplier = 10 if event.state & 0x0001 else 1
        self._user_set(self._quantize(self.value + direction * self.step * multiplier))
        return "break"

    def _user_set(self, value) -> None:
        if value != self.value:
            self.value = value
            self.redraw()
        self.on_change(value)

    def set(self, value, ghost=None) -> None:
        if value == self.value and ghost == self.ghost:
            return
        self.value = value
        self.ghost = ghost
        self.redraw()

    def set_range(self, lo, hi) -> None:
        self.lo, self.hi = lo, hi
        self.redraw()

    def set_following(self, value: bool) -> None:
        if value != self.following:
            self.following = value
            self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        cy = self.winfo_height() // 2
        thick = px(6)
        self.create_line(self._x(self.vmin), cy, self._x(self.vmax), cy, fill=TRACK, width=thick, capstyle=tk.ROUND)
        if self.lo > self.vmin or self.hi < self.vmax:
            self.create_line(self._x(self.lo), cy, self._x(self.hi), cy, fill=TRACK_HI, width=thick, capstyle=tk.ROUND)
        fill = self.color
        self.create_line(self._x(self.vmin), cy, self._x(self.value), cy, fill=fill, width=thick, capstyle=tk.ROUND)
        if self.ghost is not None:
            gx = self._x(self.ghost)
            self.create_line(gx, cy - px(10), gx, cy + px(10), fill=MUTED, width=px(2))
        r = px(8)
        hx = self._x(self.value)
        knob_fill = SURFACE3 if self.following else KNOB
        self.create_oval(hx - r, cy - r, hx + r, cy + r, fill=knob_fill, outline=self.color, width=px(3))


class RangeSlider(tk.Canvas):
    """Two-handle slider for per-joint travel limits."""

    def __init__(self, master, vmax, lo, hi, color, on_change, bg=SURFACE) -> None:
        super().__init__(master, height=px(26), bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.vmax = vmax
        self.lo = lo
        self.hi = hi
        self.color = color
        self.on_change = on_change
        self.dragging = None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)

    def _x(self, value) -> float:
        pad = px(11)
        return pad + value / self.vmax * max(self.winfo_width() - 2 * pad, 1)

    def _value_at(self, x) -> int:
        pad = px(11)
        raw = (x - pad) / max(self.winfo_width() - 2 * pad, 1) * self.vmax
        return int(round(max(0, min(self.vmax, raw))))

    def _press(self, event) -> None:
        value = self._value_at(event.x)
        self.dragging = "lo" if abs(value - self.lo) <= abs(value - self.hi) else "hi"
        self._drag(event)

    def _drag(self, event) -> None:
        value = self._value_at(event.x)
        span = min(MIN_TRAVEL_SPAN, self.vmax)
        if self.dragging == "lo":
            self.lo = max(0, min(value, self.hi - span))
        elif self.dragging == "hi":
            self.hi = min(self.vmax, max(value, self.lo + span))
        self.redraw()
        self.on_change(self.lo, self.hi, self.dragging, False)

    def _release(self, _event) -> None:
        if self.dragging:
            self.on_change(self.lo, self.hi, self.dragging, True)
        self.dragging = None

    def set(self, lo, hi) -> None:
        self.lo, self.hi = lo, hi
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        cy = self.winfo_height() // 2
        thick = px(6)
        self.create_line(self._x(0), cy, self._x(self.vmax), cy, fill=TRACK, width=thick, capstyle=tk.ROUND)
        self.create_line(self._x(self.lo), cy, self._x(self.hi), cy, fill=self.color, width=thick, capstyle=tk.ROUND)
        r = px(8)
        for value in (self.lo, self.hi):
            x = self._x(value)
            self.create_oval(x - r, cy - r, x + r, cy + r, fill=KNOB, outline=self.color, width=px(3))


class ScrollFrame(tk.Frame):
    def __init__(self, master, bg) -> None:
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.pack(fill="both", expand=True)
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.window, width=e.width))

    def contains(self, widget) -> bool:
        return widget is not None and str(widget).startswith(str(self.canvas))

    def wheel(self, event) -> None:
        if self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def scroll_top(self) -> None:
        self.canvas.yview_moveto(0)


class StatusPill(tk.Frame):
    def __init__(self, master, label, font, bg=HEADER) -> None:
        super().__init__(master, bg=bg)
        self.dot = tk.Canvas(self, width=px(10), height=px(10), bg=bg, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, px(6)))
        self.text = tk.Label(self, text=label, font=font, fg=MUTED, bg=bg)
        self.text.pack(side="left")
        self._state = None

    def set(self, color: str, text: str) -> None:
        if self._state == (color, text):
            return
        self._state = (color, text)
        self.dot.delete("all")
        self.dot.create_oval(1, 1, px(10) - 1, px(10) - 1, fill=color, outline="")
        self.text.configure(text=text)


class JointRow(tk.Frame):
    def __init__(self, app, master, name: str, fonts: dict) -> None:
        super().__init__(master, bg=SURFACE, highlightthickness=1, highlightbackground=SURFACE, highlightcolor=SURFACE)
        self.app = app
        self.name = name
        self.color = JOINT_COLORS[name]
        top = tk.Frame(self, bg=SURFACE)
        top.pack(fill="x", padx=px(10), pady=(px(4), 0))
        dot = tk.Canvas(top, width=px(10), height=px(10), bg=SURFACE, highlightthickness=0)
        dot.create_oval(1, 1, px(10) - 1, px(10) - 1, fill=self.color, outline="")
        dot.pack(side="left", padx=(0, px(8)))
        self.title = tk.Label(top, text=JOINT_LABELS[name], font=fonts["body_bold"], fg=TEXT, bg=SURFACE)
        self.title.pack(side="left")
        self.key_hint = tk.Label(top, text=str(SERVO_NAMES.index(name) + 1), font=fonts["small"], fg=FAINT, bg=SURFACE)
        self.key_hint.pack(side="left", padx=(px(6), 0))
        # Allowed travel, shown next to the value; the slider shades the same band.
        self.range_label = tk.Label(top, text="", font=fonts["small"], fg=MUTED, bg=SURFACE, width=7, anchor="e")
        self.range_label.pack(side="right")
        self.entry_var = tk.StringVar(value="0")
        self.entry = tk.Entry(
            top, textvariable=self.entry_var, width=4, justify="right", font=fonts["mono"],
            bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        self.entry.pack(side="right", padx=(0, px(6)), ipady=px(1))
        self.entry.bind("<Return>", self._commit_entry)
        self.entry.bind("<FocusOut>", self._commit_entry)
        self.entry.bind("<Escape>", lambda _e: (self.app.root.focus_set(), "break")[1])
        self.slider = Slider(self, 0, JOINT_MAX[name], 0, self.color, self._slider_changed, height=22)
        self.slider.pack(fill="x", padx=px(6), pady=(px(1), px(4)))
        self.set_travel(0, JOINT_MAX[name])
        for widget in (self, top, self.title, dot):
            widget.bind("<ButtonPress-1>", lambda _e: self.app.select_joint(SERVO_NAMES.index(self.name)))

    def _slider_changed(self, value) -> None:
        self.app.select_joint(SERVO_NAMES.index(self.name))
        self.app.on_manual_input(self.name, value)

    def _commit_entry(self, _event=None):
        try:
            value = int(float(self.entry_var.get()))
        except ValueError:
            self.entry_var.set(str(self.slider.value))
            return "break"
        if value != self.slider.value:
            self.app.on_manual_input(self.name, value)
        if _event is not None and _event.keysym == "Return":
            self.app.root.focus_set()
        return None

    def show(self, value: int, ghost, following: bool) -> None:
        self.slider.set_following(following)
        self.slider.set(value, ghost)
        if self.app.focused() is not self.entry:
            text = str(value)
            if self.entry_var.get() != text:
                self.entry_var.set(text)

    def set_travel(self, lo: int, hi: int) -> None:
        self.slider.set_range(lo, hi)
        limited = lo > 0 or hi < JOINT_MAX[self.name]
        self.range_label.configure(text=f"{lo}–{hi}", fg=WARN if limited else MUTED)

    def set_selected(self, selected: bool) -> None:
        border = ACCENT if selected else SURFACE
        self.configure(highlightbackground=border, highlightcolor=border)
        self.key_hint.configure(fg=ACCENT if selected else FAINT)


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------


class ControllerApp:
    def __init__(self) -> None:
        global SCALE
        enable_dpi_awareness()
        self.root = tk.Tk()
        SCALE = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        try:
            self.root.iconbitmap(default=str(BASE_PATH / "assets" / "finstein-logo.ico"))
        except Exception:
            pass

        self.settings = load_settings()
        self.mode = "gesture"
        self.armed = True
        # One pose per robot hand: "right" = PCA9685 outputs 0-5, "left" = outputs 6-11.
        neutral = {name: self._clamp_travel(name, HOME_POSE[name]) for name in SERVO_NAMES}
        self.manual_sides = {side: dict(neutral) for side in ROBOT_SIDES}
        self.display_sides = {side: dict(neutral) for side in ROBOT_SIDES}
        self.edit_side = "right"
        self.tracked_hands = {}
        self.tracked = None
        self.hand = None
        self.gesture = ""
        self.hand_seen_at = 0.0
        self.last_payload = None
        self.last_send = 0.0
        self.last_tx = ""
        self.selected = 0
        self.events = queue.Queue()
        self.serial = SerialLink(
            lambda kind, text: self.events.put(("line", kind, text)),
            lambda state, detail: self.events.put(("state", state, detail)),
        )
        self.board_state = ("disconnected", "")
        self.camera = None
        self.pending_camera_source = None
        self.frame_seq = -1
        self.photo = None
        self.fps = 0.0
        self.last_frame_at = 0.0
        self.hand_count = 0
        self.known_ports = None
        self.webcams = None
        self.webcam_scan_running = False
        self.last_webcam_scan = 0.0
        self.port_map = {}
        self.last_port_scan = 0.0
        self.toast_until = 0.0
        self.save_job = None
        # Whole robot: Studio is the hub for the body, head, motions and autonomy (FULL_ROBOT_PLAN.md).
        self.studio = StudioClient()
        self.studio.start()
        self.last_follow_post = self.last_people_post = self.last_hands_post = 0.0
        self.people_present, self.people_change = False, 0.0

        self._init_fonts()
        self._init_styles()
        self._build_ui()
        self._bind_keys()
        self._fit_window()

        self.set_mode("gesture")
        self._on_follow(self.settings["follow_hand"], announce=False)
        self.select_joint(0)
        self._refresh_armed()
        self._scan_ports()
        self.log("sys", "Ready. Esc = STOP, Space = switch mode, 1-6 = pick joint, arrows = nudge.")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(200, self.start_camera)
        self.root.after(30, self._tick)

    # ----- setup ---------------------------------------------------------

    def _init_fonts(self) -> None:
        # Mono + sans pairing ("Dashboard Data"): every number in monospace, labels in sans.
        # No text below 10 pt (~13 px); uppercase section labels stay at 9 pt semibold.
        self.fonts = {
            "brand": ("Segoe UI Black", 17),
            "subtitle": ("Segoe UI", 11),
            "h": ("Segoe UI Semibold", 9),
            "body": ("Segoe UI", 11),
            "body_bold": ("Segoe UI Semibold", 11),
            "small": ("Segoe UI", 10),
            "btn": ("Segoe UI Semibold", 10),
            "btn_big": ("Segoe UI Black", 12),
            "mono": ("Cascadia Mono", 12),
            "mono_small": ("Cascadia Mono", 10),
            "chip": ("Segoe UI Semibold", 11),
            "empty": ("Segoe UI Semibold", 15),
        }

    def _init_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox",
            fieldbackground=SURFACE2, background=SURFACE3, foreground=TEXT, arrowcolor=TEXT,
            bordercolor=BORDER, lightcolor=SURFACE2, darkcolor=SURFACE2,
            selectbackground=SURFACE2, selectforeground=TEXT, padding=px(4),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", SURFACE2)],
            foreground=[("readonly", TEXT), ("disabled", FAINT)],
            selectbackground=[("readonly", SURFACE2)],
            selectforeground=[("readonly", TEXT)],
            background=[("active", SURFACE3), ("readonly", SURFACE3)],
            bordercolor=[("focus", ACCENT)],
        )
        self.root.option_add("*TCombobox*Listbox.background", SURFACE2)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", BG)
        self.root.option_add("*TCombobox*Listbox.font", self.fonts["body"])

    def _fit_window(self) -> None:
        screen_w, screen_h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        width = min(px(1480), screen_w - px(40))
        height = min(px(920), screen_h - px(80))
        self.root.geometry(f"{width}x{height}+{(screen_w - width) // 2}+{max((screen_h - height) // 2 - px(20), 0)}")
        self.root.minsize(min(px(1100), width), min(px(680), height))
        apply_dark_title_bar(self.root, HEADER, TEXT)

    def _card(self, parent, title: str | None = None, right=None) -> tk.Frame:
        card = tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        if title:
            head = tk.Frame(card, bg=SURFACE)
            head.pack(fill="x", padx=px(12), pady=(px(10), px(4)))
            tk.Label(head, text=title.upper(), font=self.fonts["h"], fg=MUTED, bg=SURFACE).pack(side="left")
            if right is not None:
                right(head)
        return card

    def _build_ui(self) -> None:
        # Cockpit layout: header with status, camera filling the left, one control rail, console drawer.
        self._build_header()
        self._build_footer()
        self.main = tk.Frame(self.root, bg=BG)
        self.main.pack(fill="both", expand=True, padx=px(14), pady=(px(12), 0))
        self.main.columnconfigure(0, weight=1)
        self.main.columnconfigure(1, weight=0, minsize=px(390))
        self.main.rowconfigure(0, weight=1)

        left = tk.Frame(self.main, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(12)))
        self._build_camera(left)

        right = tk.Frame(self.main, bg=BG, width=px(390))
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_propagate(False)
        right.pack_propagate(False)
        self._build_side(right)
        self._build_console()

    def _build_header(self) -> None:
        bar = tk.Frame(self.root, bg=HEADER, height=px(60))
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x", side="top")

        brand = tk.Frame(bar, bg=HEADER)
        brand.pack(side="left", padx=(px(18), px(10)))
        tk.Label(brand, text="ROBO", font=self.fonts["brand"], fg=TEXT, bg=HEADER).pack(side="left")
        tk.Label(brand, text="ATTIS", font=self.fonts["brand"], fg=ACCENT, bg=HEADER).pack(side="left")

        right = tk.Frame(bar, bg=HEADER)
        right.pack(side="right", padx=px(14))
        self.stop_btn = FlatButton(right, "STOP  (Esc)", self.emergency_stop, kind="danger", font=self.fonts["btn_big"], padx=18, pady=8)
        self.stop_btn.pack(side="right")
        self.arm_btn = FlatButton(right, "", self.toggle_armed, kind="ghost", font=self.fonts["btn"], padx=14, pady=8)
        self.arm_btn.pack(side="right", padx=(0, px(10)))
        tk.Frame(right, bg=BORDER, width=1, height=px(30)).pack(side="right", padx=px(12))
        self.page_buttons = {}
        for key, label in (("settings", "Settings"), ("calibrate", "Calibrate")):
            button = FlatButton(right, label, lambda k=key: self.show_tab(k), kind="seg", font=self.fonts["btn"], padx=12, pady=8)
            button.pack(side="right", padx=(px(4), 0))
            self.page_buttons[key] = button
        tk.Frame(right, bg=BORDER, width=1, height=px(30)).pack(side="right", padx=px(12))
        self.connect_btn = FlatButton(right, "Connect", self.toggle_connect, kind="primary", font=self.fonts["btn"], padx=16, pady=8)
        self.connect_btn.pack(side="right")
        self.refresh_btn = FlatButton(right, "⟳", self._scan_ports_now, kind="ghost", font=self.fonts["btn"], padx=10, pady=8)
        self.refresh_btn.pack(side="right", padx=px(6))
        self.port_var = tk.StringVar(value="Auto-detect")
        self.port_combo = ttk.Combobox(right, textvariable=self.port_var, state="readonly", width=20, style="Dark.TCombobox", font=self.fonts["small"])
        self.port_combo.pack(side="right", ipady=px(3))

        # Packed last so it is the part that gives way on narrow windows.
        pills = tk.Frame(bar, bg=HEADER)
        pills.pack(side="left", fill="x", expand=True, padx=px(10))
        inner = tk.Frame(pills, bg=HEADER)
        inner.pack(anchor="center")
        self.pill_cam = StatusPill(inner, "Camera", self.fonts["small"])
        self.pill_cam.pack(side="left", padx=(0, px(16)))
        self.pill_hand = StatusPill(inner, "Hands", self.fonts["small"])
        self.pill_hand.pack(side="left", padx=(0, px(16)))
        self.pill_board = StatusPill(inner, "Board", self.fonts["small"])
        self.pill_board.pack(side="left", padx=(0, px(16)))
        self.pill_studio = StatusPill(inner, "Studio", self.fonts["small"])
        self.pill_studio.pack(side="left")

    def _build_footer(self) -> None:
        bar = tk.Frame(self.root, bg=SURFACE, height=px(40), highlightthickness=1, highlightbackground=BORDER)
        bar.pack(fill="x", side="bottom", padx=px(14), pady=px(12))
        bar.pack_propagate(False)
        self.console_btn = FlatButton(bar, "Console  ▲", self.toggle_console, kind="ghost", font=self.fonts["small"], padx=10, pady=3)
        self.console_btn.pack(side="left", padx=px(8))
        self.tx_label = tk.Label(bar, text="TX  —", font=self.fonts["mono_small"], fg=FAINT, bg=SURFACE)
        self.tx_label.pack(side="right", padx=px(12))
        self.toast = tk.Label(bar, text="", font=self.fonts["small"], fg=ACCENT, bg=SURFACE)
        self.toast.pack(side="right", padx=px(12))
        self.last_line = tk.Label(bar, text="", font=self.fonts["mono_small"], fg=MUTED, bg=SURFACE, anchor="w")
        self.last_line.pack(side="left", fill="x", expand=True, padx=px(8))

    def _build_camera(self, parent) -> None:
        frame = tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        frame.pack(fill="both", expand=True)
        self.video = tk.Canvas(frame, bg=VIDEO_BG, highlightthickness=0, bd=0)
        self.video.pack(fill="both", expand=True, padx=px(1), pady=px(1))
        self.video.bind("<Configure>", self._on_video_resize)
        self.video_image = self.video.create_image(0, 0, anchor="center")
        self.video_empty = self.video.create_text(0, 0, text="", fill=MUTED, font=self.fonts["empty"], justify="center")
        self.chip_items = []

        # Camera controls float over the bottom-right corner of the video.
        controls = tk.Frame(self.video, bg=SURFACE)
        self.cam_index_var = tk.StringVar(value="Looking for webcams...")
        self.cam_combo = ttk.Combobox(controls, textvariable=self.cam_index_var, state="disabled", width=22,
                                      values=[], style="Dark.TCombobox", font=self.fonts["body"])
        self.cam_combo.pack(side="left", padx=(px(6), px(4)), pady=px(6))
        self.cam_combo.bind("<<ComboboxSelected>>", self._on_camera_index)
        self.cam_app_btn = FlatButton(controls, "Use Camera app", self.start_camera_app, kind="ghost", font=self.fonts["btn"], pady=4)
        self.cam_app_btn.pack(side="left", padx=(0, px(4)))
        self.cam_btn = FlatButton(controls, "Stop camera", self.toggle_camera, kind="ghost", font=self.fonts["btn"], pady=4)
        self.cam_btn.pack(side="left", padx=(0, px(6)))
        self.cam_controls = self.video.create_window(0, 0, window=controls, anchor="se")

    def _build_console(self) -> None:
        # Drawer above the footer bar; hidden until "Console" is pressed.
        self.console_open = False
        self.console_panel = tk.Frame(self.root, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        tools = tk.Frame(self.console_panel, bg=SURFACE)
        tools.pack(fill="x", padx=px(10), pady=(px(8), px(4)))
        tk.Label(tools, text="SERIAL CONSOLE", font=self.fonts["h"], fg=MUTED, bg=SURFACE).pack(side="left")
        FlatButton(tools, "Clear", self._clear_log, kind="ghost", font=self.fonts["small"], padx=8, pady=2).pack(side="right")
        for command in ("HELP", "STATUS", "PING"):
            FlatButton(tools, command, lambda c=command: self.send_raw(c), kind="ghost", font=self.fonts["small"], padx=8, pady=2).pack(
                side="right", padx=(0, px(4))
            )
        body = tk.Frame(self.console_panel, bg=SURFACE)
        body.pack(fill="x", padx=px(10), pady=(0, px(10)))
        self.log_text = tk.Text(
            body, height=8, bg=OVERLAY, fg=TEXT, font=self.fonts["mono_small"], relief="flat", bd=0,
            wrap="none", padx=px(8), pady=px(6), state="disabled", insertbackground=TEXT,
            highlightthickness=0,
        )
        self.log_text.pack(fill="x")
        for tag, color in (("tx", ACCENT), ("rx", OK), ("err", DANGER), ("sys", MUTED), ("time", FAINT)):
            self.log_text.tag_configure(tag, foreground=color)
        entry_row = tk.Frame(body, bg=SURFACE)
        entry_row.pack(fill="x", pady=(px(6), 0))
        self.cmd_var = tk.StringVar()
        entry = tk.Entry(
            entry_row, textvariable=self.cmd_var, font=self.fonts["mono_small"], bg=SURFACE2, fg=TEXT,
            insertbackground=TEXT, relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        entry.pack(side="left", fill="x", expand=True, ipady=px(5))
        entry.bind("<Return>", lambda _e: self._send_typed())
        FlatButton(entry_row, "Send", self._send_typed, kind="ghost", font=self.fonts["btn"], pady=4).pack(side="left", padx=(px(6), 0))

    def toggle_console(self) -> None:
        self.console_open = not self.console_open
        if self.console_open:
            self.console_panel.pack(fill="x", side="bottom", padx=px(14), pady=(px(12), 0), before=self.main)
            self.log_text.see("end")
        else:
            self.console_panel.pack_forget()
        self.console_btn.configure(text="Console  ▼" if self.console_open else "Console  ▲")

    def _build_side(self, parent) -> None:
        self.tab_frames = {}
        self.current_tab = "control"
        for key in ("control", "calibrate", "settings"):
            self.tab_frames[key] = ScrollFrame(parent, BG)
        for key, title in (("calibrate", "Calibrate"), ("settings", "Settings")):
            head = tk.Frame(self.tab_frames[key].inner, bg=BG)
            head.pack(fill="x", pady=(0, px(10)))
            FlatButton(head, "←  Back to controls", lambda: self.show_tab("control"), kind="ghost", font=self.fonts["btn"], pady=6).pack(side="left")
            tk.Label(head, text=title.upper(), font=self.fonts["h"], fg=MUTED, bg=BG).pack(side="right")
        self._build_control_tab(self.tab_frames["control"].inner)
        self._build_calibrate_tab(self.tab_frames["calibrate"].inner)
        self._build_settings_tab(self.tab_frames["settings"].inner)
        self.show_tab("control")

    def show_tab(self, key: str) -> None:
        # The header's Calibrate / Settings buttons toggle their page; pressing again returns to the controls.
        if key == self.current_tab and key != "control":
            key = "control"
        self.current_tab = key
        for name, frame in self.tab_frames.items():
            if name == key:
                frame.pack(fill="both", expand=True)
                frame.scroll_top()
            else:
                frame.pack_forget()
        for name, button in self.page_buttons.items():
            button.set_active(name == key)

    def _build_control_tab(self, parent) -> None:
        self._build_part_selector(parent)
        hands_part = tk.Frame(parent, bg=BG)
        self.part_frames["hands"] = hands_part
        self._build_body_part(parent)
        self._build_robot_part(parent)
        parent = hands_part
        mode_card = self._card(parent, None)
        mode_card.pack(fill="x")
        self.mode_seg = Segmented(mode_card, (("gesture", "Gesture"), ("manual", "Manual")), self.set_mode, self.fonts["btn"])
        self.mode_seg.pack(fill="x", padx=px(12), pady=(px(12), 0))
        self.mode_hint = tk.Label(mode_card, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE, justify="left", anchor="w", wraplength=px(350))
        self.mode_hint.pack(fill="x", padx=px(12), pady=(px(6), px(6)))
        follow = tk.Frame(mode_card, bg=SURFACE)
        follow.pack(fill="x", padx=px(12), pady=(0, px(12)))
        tk.Label(follow, text="Robot follows", font=self.fonts["body"], fg=TEXT, bg=SURFACE).pack(side="left")
        self.follow_seg = Segmented(follow, (("both", "Both"), ("auto", "Auto"), ("right", "Right"), ("left", "Left")),
                                    self._on_follow, self.fonts["small"])
        self.follow_seg.pack(side="right")
        self.follow_seg.set(self.settings["follow_hand"])

        def joint_tools(head):
            FlatButton(head, "Copy camera", self.copy_camera_pose, kind="ghost", font=self.fonts["small"], padx=8, pady=2).pack(side="right")
            # Which robot hand the sliders show and edit; only shown when both robot hands are driven.
            self.side_seg = Segmented(head, (("right", "Robot R"), ("left", "Robot L")), self.set_edit_side,
                                      self.fonts["small"])
            self.side_seg.set(self.edit_side)

        joints = self._card(parent, "Joints", right=joint_tools)
        joints.pack(fill="x", pady=(px(10), 0))
        self.rows = {}
        for name in SERVO_NAMES:
            row = JointRow(self, joints, name, self.fonts)
            row.pack(fill="x", padx=px(6), pady=(0, px(1)))
            row.set_travel(*self.settings["travel"][name])
            self.rows[name] = row
        tk.Frame(joints, bg=SURFACE, height=px(6)).pack()

        presets = self._card(parent, "Presets")
        presets.pack(fill="x", pady=(px(10), 0))
        grid = tk.Frame(presets, bg=SURFACE)
        grid.pack(fill="x", padx=px(12))
        hand_presets = [(label, values) for label, values in BUILTIN_PRESETS if not label.startswith("Wrist")]
        for index, (label, values) in enumerate(hand_presets):
            button = FlatButton(grid, label, lambda v=values, n=label: self.apply_preset(n, v), kind="ghost", font=self.fonts["small"], pady=4)
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=px(2), pady=px(2))
        for column in range(3):
            grid.columnconfigure(column, weight=1, uniform="preset")
        user_head = tk.Frame(presets, bg=SURFACE)
        user_head.pack(fill="x", padx=px(12), pady=(px(8), px(2)))
        tk.Label(user_head, text="MY POSES", font=self.fonts["h"], fg=MUTED, bg=SURFACE).pack(side="left")
        tk.Label(user_head, text="right-click to delete", font=self.fonts["small"], fg=FAINT, bg=SURFACE).pack(side="left", padx=px(8))
        FlatButton(user_head, "+ Save current", self.save_user_preset, kind="ghost", font=self.fonts["small"], padx=8, pady=2).pack(side="right")
        self.user_grid = tk.Frame(presets, bg=SURFACE)
        self.user_grid.pack(fill="x", padx=px(12), pady=(0, px(12)))
        self._render_user_presets()
        self.show_part("hands")

    def _build_calibrate_tab(self, parent) -> None:
        intro = self._card(parent, "Travel limits")
        intro.pack(fill="x")
        tk.Label(
            intro,
            text="Limit how far each joint may move. Gesture output is scaled into this range and manual sliders "
                 "stop at it. The firmware still enforces its own hardware-safe limits. To just move a servo, "
                 "use the Joints sliders instead.",
            font=self.fonts["small"], fg=MUTED, bg=SURFACE, justify="left", anchor="w", wraplength=px(350),
        ).pack(fill="x", padx=px(12), pady=(0, px(8)))
        # Limits are locked on every start: dragging these handles saves new limits, which is easy to
        # do by accident while trying to move a servo.
        self.limits_locked = True
        unlock = tk.Frame(intro, bg=SURFACE)
        unlock.pack(fill="x", padx=px(12), pady=(0, px(8)))
        Switch(unlock, False, self._on_unlock_limits).pack(side="left")
        self.lock_label = tk.Label(unlock, text="Unlock limits (locked: handles cannot be moved)", font=self.fonts["small"],
                                   fg=WARN, bg=SURFACE)
        self.lock_label.pack(side="left", padx=px(8))
        live = tk.Frame(intro, bg=SURFACE)
        live.pack(fill="x", padx=px(12), pady=(0, px(12)))
        self.calib_live = True
        Switch(live, True, lambda v: setattr(self, "calib_live", v)).pack(side="left")
        tk.Label(live, text="Move the joint while dragging (switches to Manual)", font=self.fonts["small"], fg=TEXT, bg=SURFACE).pack(side="left", padx=px(8))

        card = self._card(parent, "Joints", right=lambda head: FlatButton(
            head, "Reset all", self.reset_travel, kind="ghost", font=self.fonts["small"], padx=8, pady=2).pack(side="right"))
        card.pack(fill="x", pady=(px(10), 0))
        self.range_rows = {}
        for name in SERVO_NAMES:
            lo, hi = self.settings["travel"][name]
            row = tk.Frame(card, bg=SURFACE)
            row.pack(fill="x", padx=px(12), pady=(px(4), px(2)))
            head = tk.Frame(row, bg=SURFACE)
            head.pack(fill="x")
            dot = tk.Canvas(head, width=px(10), height=px(10), bg=SURFACE, highlightthickness=0)
            dot.create_oval(1, 1, px(10) - 1, px(10) - 1, fill=JOINT_COLORS[name], outline="")
            dot.pack(side="left", padx=(0, px(8)))
            tk.Label(head, text=JOINT_LABELS[name], font=self.fonts["body_bold"], fg=TEXT, bg=SURFACE).pack(side="left")
            value_label = tk.Label(head, text=f"{lo} – {hi}", font=self.fonts["mono_small"], fg=MUTED, bg=SURFACE)
            value_label.pack(side="right")
            slider = RangeSlider(row, JOINT_MAX[name], lo, hi, JOINT_COLORS[name],
                                 lambda a, b, which, done, n=name: self._on_travel(n, a, b, which, done))
            slider.pack(fill="x")
            self.range_rows[name] = (slider, value_label)
        tk.Frame(card, bg=SURFACE, height=px(8)).pack()

    def _build_settings_tab(self, parent) -> None:
        def row(card, label, widget_factory, hint=None):
            line = tk.Frame(card, bg=SURFACE)
            line.pack(fill="x", padx=px(12), pady=(px(4), px(4)))
            text = tk.Frame(line, bg=SURFACE)
            text.pack(side="left", fill="x", expand=True)
            tk.Label(text, text=label, font=self.fonts["body"], fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x")
            if hint:
                tk.Label(text, text=hint, font=self.fonts["small"], fg=FAINT, bg=SURFACE, anchor="w", justify="left",
                         wraplength=px(250)).pack(fill="x")
            widget_factory(line).pack(side="right")

        camera = self._card(parent, "Camera")
        camera.pack(fill="x")
        self.res_var = tk.StringVar(value=self.settings["resolution"])

        def res_combo(master):
            combo = ttk.Combobox(master, textvariable=self.res_var, values=RESOLUTIONS, state="readonly", width=11,
                                 style="Dark.TCombobox", font=self.fonts["body"])
            combo.bind("<<ComboboxSelected>>", self._on_resolution)
            return combo

        row(camera, "Resolution", res_combo, "640x480 is the most reliable on USB webcams.")
        row(camera, "Mirror preview", lambda m: Switch(m, self.settings["mirror"], self._on_mirror), "Move like a mirror: your right hand appears on the right.")
        row(camera, "Swap left / right", lambda m: Switch(m, self.settings["swap_hands"], self._on_swap_hands),
            "Turn on if your left hand is labelled as the right hand.")
        row(camera, "Swap body left / right", lambda m: Switch(m, self.settings["swap_body"],
                                                               lambda v: self._set_setting("swap_body", v)),
            "Turn on if raising your right arm moves the robot's left arm.")
        tk.Frame(camera, bg=SURFACE, height=px(6)).pack()

        tracking = self._card(parent, "Tracking")
        tracking.pack(fill="x", pady=(px(10), 0))

        def segmented_setting(key, options):
            def factory(master):
                seg = Segmented(master, options, lambda v: (self._set_setting(key, v), seg.set(v)), self.fonts["small"])
                seg.set(self.settings[key])
                return seg
            return factory

        row(tracking, "Finger tracking", segmented_setting("tracking_method", (("3d", "3D angles"), ("classic", "Classic 2D"))),
            "3D joint angles stay correct when the hand turns. Classic is the original method.")
        row(tracking, "Wrist follows", segmented_setting("wrist_mode", (("rotation", "Rotation"), ("position", "Position"))),
            "Rotation: turn your hand like a doorknob. Position: move it left / right (3D mode).")
        row(tracking, "Reverse wrist", lambda m: Switch(m, self.settings["wrist_reverse"],
                                                        lambda v: self._set_setting("wrist_reverse", v)),
            "Flip the wrist direction if the robot turns the wrong way.")
        self._value_slider(tracking, "Landmark stability", 0.05, 0.95, 0.01, self.settings["landmark_smoothing"], "{:.2f}",
                           lambda v: self._set_setting("landmark_smoothing", float(v)),
                           "Lower = steadier hand skeleton, higher = follows fast moves more closely.")
        self._value_slider(tracking, "Smoothing", 0.05, 0.95, 0.01, self.settings["smoothing"], "{:.2f}",
                           self._on_smoothing, "Lower = steadier, higher = snappier (One Euro filter in 3D mode).")
        self._value_slider(tracking, "Dead zone", 0, 20, 1, self.settings["dead_zone"], "{}",
                           self._on_dead_zone, "Ignore changes smaller than this (reduces jitter).")
        tk.Frame(tracking, bg=SURFACE, height=px(6)).pack()

        output = self._card(parent, "Output")
        output.pack(fill="x", pady=(px(10), 0))
        self._value_slider(output, "Send rate", 5, 50, 1, self.settings["send_hz"], "{} Hz", self._on_send_hz,
                           "How often pose updates are sent to the board.")

        def no_hand_seg(master):
            seg = Segmented(master, (("neutral", "Neutral"), ("hold", "Hold")), self._on_no_hand, self.fonts["small"])
            seg.set(self.settings["no_hand"])
            self.no_hand_seg = seg
            return seg

        row(output, "When no hand is seen", no_hand_seg, "Gesture mode: go to the neutral pose, or hold the last pose.")
        row(output, "Auto-connect board", lambda m: Switch(m, self.settings["auto_connect"], self._on_auto_connect),
            "Connect automatically when an Arduino is plugged in.")
        row(output, "Log pose traffic", lambda m: Switch(m, self.settings["show_pose_traffic"], self._on_pose_traffic),
            "Show every POSE line in the serial console.")
        tk.Frame(output, bg=SURFACE, height=px(6)).pack()

        keys = self._card(parent, "Keyboard")
        keys.pack(fill="x", pady=(px(10), 0))
        shortcuts = (
            ("Esc", "STOP: send HOME and pause output"),
            ("Space", "Switch Gesture / Manual"),
            ("1 - 6", "Select joint"),
            ("↑ ↓", "Previous / next joint"),
            ("← →", "Nudge joint by 2 (Shift: 10)"),
            ("O / F", "Open hand / Fist"),
            ("P", "Pause or resume output"),
        )
        for key, text in shortcuts:
            line = tk.Frame(keys, bg=SURFACE)
            line.pack(fill="x", padx=px(12), pady=px(2))
            tk.Label(line, text=key, font=self.fonts["mono_small"], fg=ACCENT, bg=SURFACE2, padx=px(6), width=7).pack(side="left")
            tk.Label(line, text=text, font=self.fonts["small"], fg=TEXT, bg=SURFACE).pack(side="left", padx=px(10))
        tk.Frame(keys, bg=SURFACE, height=px(10)).pack()

    def _value_slider(self, card, label, vmin, vmax, step, value, fmt, callback, hint) -> None:
        block = tk.Frame(card, bg=SURFACE)
        block.pack(fill="x", padx=px(12), pady=(px(4), 0))
        head = tk.Frame(block, bg=SURFACE)
        head.pack(fill="x")
        tk.Label(head, text=label, font=self.fonts["body"], fg=TEXT, bg=SURFACE).pack(side="left")
        value_label = tk.Label(head, text=fmt.format(value), font=self.fonts["mono_small"], fg=ACCENT, bg=SURFACE)
        value_label.pack(side="right")
        tk.Label(block, text=hint, font=self.fonts["small"], fg=FAINT, bg=SURFACE, anchor="w").pack(fill="x")

        def changed(v):
            value_label.configure(text=fmt.format(v))
            callback(v)

        Slider(block, vmin, vmax, value, ACCENT, changed, step=step).pack(fill="x", pady=(px(2), px(4)))

    def _bind_keys(self) -> None:
        self.root.bind_all("<ButtonPress-1>", self._focus_away, add="+")
        # Sliders handle the wheel themselves and return "break"; everything else scrolls the side panel.
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind("<Escape>", lambda _e: self.emergency_stop())
        bindings = {
            "<space>": lambda: self.set_mode("manual" if self.mode == "gesture" else "gesture"),
            "<Up>": lambda: self.select_joint((self.selected - 1) % len(SERVO_NAMES)),
            "<Down>": lambda: self.select_joint((self.selected + 1) % len(SERVO_NAMES)),
            "<Left>": lambda: self.nudge(-2),
            "<Right>": lambda: self.nudge(2),
            "<Shift-Left>": lambda: self.nudge(-10),
            "<Shift-Right>": lambda: self.nudge(10),
            "<o>": lambda: self.apply_preset("Open hand", BUILTIN_PRESETS[0][1]),
            "<f>": lambda: self.apply_preset("Fist", BUILTIN_PRESETS[1][1]),
            "<p>": self.toggle_armed,
        }
        for index in range(len(SERVO_NAMES)):
            bindings[f"<Key-{index + 1}>"] = lambda i=index: self.select_joint(i)
        for sequence, action in bindings.items():
            self.root.bind(sequence, lambda event, a=action: self._key(event, a))

    def focused(self):
        # focus_get() raises KeyError while a combobox dropdown ("popdown") is open.
        try:
            return self.root.focus_get()
        except (KeyError, tk.TclError):
            return None

    def _key(self, _event, action):
        if isinstance(self.focused(), (tk.Entry, ttk.Combobox)):
            return None
        action()
        return "break"

    def _wheel(self, event) -> None:
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        for frame in self.tab_frames.values():
            if frame.winfo_ismapped() and frame.contains(widget):
                frame.wheel(event)
                return

    def _focus_away(self, event) -> None:
        if not isinstance(event.widget, (tk.Entry, ttk.Combobox)):
            try:
                self.root.focus_set()
            except tk.TclError:
                pass

    # ----- control logic -------------------------------------------------

    def _two_hands(self) -> bool:
        return self.settings["follow_hand"] == "both"

    @property
    def manual(self) -> dict:
        """Manual pose of the robot hand the sliders currently edit."""
        return self.manual_sides[self.edit_side]

    @manual.setter
    def manual(self, pose: dict) -> None:
        self.manual_sides[self.edit_side] = pose

    @property
    def display_pose(self) -> dict:
        return self.display_sides[self.edit_side]

    def _tracked_for(self, side: str):
        """Live camera pose (0..max, before travel mapping) for a robot hand, or None if no hand drives it."""
        now = time.time()
        if self._two_hands():
            entry = self.tracked_hands.get(side.title())
            return entry[0] if entry and now - entry[1] <= NO_HAND_GRACE_SECONDS else None
        if self.tracked is not None and now - self.hand_seen_at <= NO_HAND_GRACE_SECONDS:
            return self.tracked
        return None

    def set_edit_side(self, side: str) -> None:
        self.edit_side = side
        self.side_seg.set(side)
        self._refresh_rows()

    def _clamp_travel(self, name: str, value: int) -> int:
        lo, hi = self.settings["travel"][name]
        return int(max(lo, min(hi, value)))

    def _map_travel(self, name: str, raw: int) -> int:
        lo, hi = self.settings["travel"][name]
        return int(round(lo + (raw / JOINT_MAX[name]) * (hi - lo)))

    def set_mode(self, mode: str) -> None:
        if mode == "manual" and self.mode != "manual":
            # Bumpless hand-over: start each robot hand's sliders where that hand currently is.
            for side in ROBOT_SIDES:
                self.manual_sides[side] = {name: self._clamp_travel(name, self.display_sides[side][name]) for name in SERVO_NAMES}
        self.mode = mode
        self.mode_seg.set(mode)
        if mode == "gesture":
            self.mode_hint.configure(text="Camera drives the robot. Touch a slider, preset or arrow key to take over.")
        else:
            self.mode_hint.configure(text="Sliders drive the robot; grey ticks show the camera. "
                                          "Space = back to Gesture.")
        self.last_payload = None

    def on_manual_input(self, name: str, value: int) -> None:
        if self.mode != "manual":
            self.set_mode("manual")
            self.show_toast("Switched to Manual control")
        self.manual[name] = self._clamp_travel(name, int(value))
        self._refresh_rows()

    def select_joint(self, index: int) -> None:
        self.selected = index
        for position, name in enumerate(SERVO_NAMES):
            self.rows[name].set_selected(position == index)

    def nudge(self, delta: int) -> None:
        name = SERVO_NAMES[self.selected]
        base = self.manual[name] if self.mode == "manual" else self.display_pose[name]
        self.on_manual_input(name, base + delta)

    def apply_preset(self, label: str, values: dict) -> None:
        if self.mode != "manual":
            self.set_mode("manual")
        for name, value in values.items():
            if name in self.manual:
                self.manual[name] = self._clamp_travel(name, int(value))
        self._refresh_rows()
        self.show_toast(f"Pose: {label}")

    def copy_camera_pose(self) -> None:
        raw = self._tracked_for(self.edit_side)
        if raw is None:
            self.show_toast("No hand in view to copy")
            return
        self.apply_preset("copied from camera", {name: self._map_travel(name, raw[name]) for name in SERVO_NAMES})

    def save_user_preset(self) -> None:
        name = simpledialog.askstring("Save pose", "Name for this pose:", parent=self.root)
        if not name:
            return
        source = self.manual if self.mode == "manual" else self.display_pose
        self.settings["user_presets"][name.strip()[:24]] = {key: int(source[key]) for key in SERVO_NAMES}
        self._render_user_presets()
        self._save_soon()
        self.show_toast(f"Saved pose '{name.strip()[:24]}'")

    def _render_user_presets(self) -> None:
        for child in self.user_grid.winfo_children():
            child.destroy()
        presets = self.settings["user_presets"]
        if not presets:
            tk.Label(self.user_grid, text="Set the sliders, then press + Save current.", font=self.fonts["small"], fg=FAINT,
                     bg=SURFACE, anchor="w").grid(row=0, column=0, columnspan=3, sticky="w")
        for index, (label, values) in enumerate(presets.items()):
            button = FlatButton(self.user_grid, label, lambda v=values, n=label: self.apply_preset(n, v), kind="ghost",
                                font=self.fonts["small"], pady=6)
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=px(2), pady=px(2))
            button.bind("<Button-3>", lambda _e, n=label: self._delete_user_preset(n))
        for column in range(3):
            self.user_grid.columnconfigure(column, weight=1, uniform="user")

    def _delete_user_preset(self, label: str) -> None:
        if not messagebox.askyesno("Delete pose", f"Delete the saved pose '{label}'?", icon="warning", parent=self.root):
            return
        self.settings["user_presets"].pop(label, None)
        self._render_user_presets()
        self._save_soon()
        self.show_toast(f"Deleted pose '{label}'")

    def _on_unlock_limits(self, unlocked: bool) -> None:
        self.limits_locked = not unlocked
        self.lock_label.configure(
            text="Limits unlocked: dragging saves new limits" if unlocked else "Unlock limits (locked: handles cannot be moved)",
            fg=DANGER if unlocked else WARN)

    def _on_travel(self, name: str, lo: int, hi: int, which: str, done: bool) -> None:
        if self.limits_locked:
            # Put the handles back; nothing is saved and no joint moves.
            saved_lo, saved_hi = self.settings["travel"][name]
            self.range_rows[name][0].set(saved_lo, saved_hi)
            if done:
                self.show_toast("Travel limits are locked. To move a servo use the Joints sliders; "
                                "to change limits switch on 'Unlock limits'.", color=WARN, seconds=5)
            return
        self.settings["travel"][name] = [lo, hi]
        slider, label = self.range_rows[name]
        label.configure(text=f"{lo} – {hi}")
        self.rows[name].set_travel(lo, hi)
        if self.calib_live:
            if self.mode != "manual":
                self.set_mode("manual")
            self.manual[name] = lo if which == "lo" else hi
        for side in ROBOT_SIDES:
            self.manual_sides[side][name] = self._clamp_travel(name, self.manual_sides[side][name])
        self._refresh_rows()
        if done:
            self._save_soon()

    def reset_travel(self) -> None:
        if not messagebox.askyesno("Reset travel limits",
                                   "Reset all six joints to their full travel range?\nYour calibrated limits will be lost.",
                                   icon="warning", parent=self.root):
            return
        for name in SERVO_NAMES:
            self.settings["travel"][name] = [0, JOINT_MAX[name]]
            slider, label = self.range_rows[name]
            slider.set(0, JOINT_MAX[name])
            label.configure(text=f"0 – {JOINT_MAX[name]}")
            self.rows[name].set_travel(0, JOINT_MAX[name])
        self._save_soon()
        self.show_toast("Travel limits reset")

    def _compute_outputs(self) -> dict:
        """Target pose per robot hand (None = hold). One-hand modes drive only "right", sent mirrored to both."""
        outputs = {}
        for side in (ROBOT_SIDES if self._two_hands() else ("right",)):
            if self.mode == "manual":
                outputs[side] = dict(self.manual_sides[side])
                continue
            raw = self._tracked_for(side)
            if raw is not None:
                outputs[side] = {name: self._map_travel(name, raw[name]) for name in SERVO_NAMES}
            elif self.settings["no_hand"] == "neutral" and self._camera_live():
                outputs[side] = {name: self._clamp_travel(name, HOME_POSE[name]) for name in SERVO_NAMES}
            else:
                outputs[side] = None
        return outputs

    def _send_output(self, outputs: dict) -> None:
        if self.settings["hands_owner"] == "hub":
            self._send_output_hub(outputs)
            return
        if not self.armed or not self.serial.ready or all(pose is None for pose in outputs.values()):
            return
        now = time.time()
        if now - self.last_send < 1.0 / max(1, self.settings["send_hz"]):
            return
        if self._two_hands():
            # A robot hand whose human hand is out of view holds its last pose.
            poses = [outputs[side] or self.display_sides[side] for side in ROBOT_SIDES]
            payload = tuple(int(pose[name]) for pose in poses for name in SERVO_NAMES)
            line = "POSE2 " + " ".join(str(value) for value in payload)
        else:
            payload = tuple(int(outputs["right"][name]) for name in SERVO_NAMES)
            line = "POSE {} {} {} {} {} {}".format(*payload)
        min_delta = 1 if self.mode == "manual" else SERIAL_MIN_DELTA
        changed = (self.last_payload is None or len(payload) != len(self.last_payload)
                   or any(abs(a - b) >= min_delta for a, b in zip(payload, self.last_payload)))
        if not changed and now - self.last_send < SERIAL_KEEPALIVE_SECONDS:
            return
        if self.serial.send(line):
            self.last_payload = payload
            self.last_send = now
            self.last_tx = line
            if self.settings["show_pose_traffic"]:
                self.log("tx", line)

    def _send_output_hub(self, outputs: dict) -> None:
        """Studio owns the hands board: send the same two-hand pose through the hub (step 6)."""
        if not self.armed or not self.studio.connected or all(pose is None for pose in outputs.values()):
            return
        now = time.time()
        if now - self.last_send < 1.0 / max(1, self.settings["send_hz"]):
            return
        if self._two_hands():
            right, left = (outputs[side] or self.display_sides[side] for side in ROBOT_SIDES)
        else:
            right = left = outputs["right"]
        self.studio.stream("hands_pose", dict(right=dict(right), left=dict(left), source="controller"))
        self.last_send = now
        self.last_tx = "hub " + " ".join(str(int(p[n])) for p in (right, left) for n in SERVO_NAMES)

    def send_raw(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        if not self.serial.ready:
            self.log("err", f"Not connected - '{command}' not sent")
            return
        if self.serial.send(command):
            self.log("tx", command)

    def _send_typed(self) -> None:
        self.send_raw(self.cmd_var.get().upper())
        self.cmd_var.set("")

    def emergency_stop(self) -> None:
        self.armed = False
        # Whole robot: body outputs off, motions/autonomy/follow off, hub hands HOME, head off.
        if self.studio.connected:
            self.studio.action("stop", dict(action="stop_all"))
        if self.serial.ready:
            self.serial.send("HOME")
            self.log("tx", "HOME")
        # The firmware HOME pose is open hand + centred wrist (HOME_POSE); mirror it so resuming does not jump.
        self.set_mode("manual")
        for side in ROBOT_SIDES:
            self.manual_sides[side] = {name: self._clamp_travel(name, HOME_POSE[name]) for name in SERVO_NAMES}
        self._refresh_rows()
        self._refresh_armed()
        self.show_toast("STOPPED - hand sent HOME, output paused. Press Resume (P) to continue.", color=DANGER)

    def toggle_armed(self) -> None:
        self.armed = not self.armed
        self.last_payload = None
        self._refresh_armed()
        self.show_toast("Output resumed" if self.armed else "Output paused")

    def _refresh_armed(self) -> None:
        if not self.armed:
            state = ("▶  Resume output", "primary")
        elif self.serial.ready:
            state = ("●  Output live", "live")
        else:
            state = ("○  Output (no board)", "ghost")
        if getattr(self, "_arm_state", None) != state:
            self._arm_state = state
            self.arm_btn.configure(text=state[0])
            self.arm_btn.set_kind(state[1])

    # ----- serial ----------------------------------------------------------

    def toggle_connect(self) -> None:
        state = self.serial.state
        if state == "ready":
            self.serial.disconnect()
        elif state != "connecting":
            self.serial.connect(self._selected_port())

    def _selected_port(self) -> str:
        return self.port_map.get(self.port_var.get(), "auto")

    def _scan_ports_now(self) -> None:
        self._scan_ports()
        self.show_toast("Ports refreshed")

    def _scan_ports(self) -> None:
        self.last_port_scan = time.time()
        if serial is None:
            return
        try:
            ports = list(serial.tools.list_ports.comports())
        except Exception:
            ports = []
        # Bluetooth serial links are never the Mega; probing them is slow and can wake paired devices.
        devices = sorted(port.device for port in ports if not is_bluetooth_port(port))
        self.port_map = {"Auto-detect": "auto"}
        for port in sorted(ports, key=lambda p: p.device):
            description = port.description if port.description and port.description != "n/a" else "Serial port"
            self.port_map[f"{port.device}  -  {description}"[:44]] = port.device
        self.port_combo.configure(values=list(self.port_map))
        if self.port_var.get() not in self.port_map:
            self.port_var.set("Auto-detect")

        previous = self.known_ports
        self.known_ports = devices
        added = set(devices) - set(previous or [])
        if added and previous is not None:
            self.log("sys", f"Port detected: {', '.join(sorted(added))}")
        if added and self.settings["auto_connect"] and self.settings["hands_owner"] == "controller" and self.serial.state in ("disconnected", "error") \
                and self.board_state[0] != "connecting":
            self.serial.connect(self._selected_port())

    def _on_serial_state(self, state: str, detail: str) -> None:
        self.board_state = (state, detail)
        if state == "ready":
            self.log("sys", f"Connected to {detail}")
            self.last_payload = None
            self.show_toast(f"Board connected on {detail}", color=OK)
        elif state == "error":
            self.log("err", detail)
        elif state == "connecting":
            self.log("sys", "Searching for the board..." if detail == "auto" else f"Connecting to {detail}...")
        elif state == "disconnected":
            self.log("sys", "Disconnected")
        self.connect_btn.configure(text={"ready": "Disconnect", "connecting": "Connecting..."}.get(state, "Connect"))
        self.connect_btn.set_kind("ghost" if state == "ready" else "primary")
        self.connect_btn.set_enabled(state != "connecting")

    # ----- camera ----------------------------------------------------------

    def _camera_live(self) -> bool:
        return self.camera is not None and self.camera.status == "live"

    @staticmethod
    def _studio_has_camera() -> bool:
        """True while Studio's camera service (hands/perception/service.py) holds the webcam."""
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenMutexW(0x00100000, False, "RoboAttisPerceptionService")
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return False

    def start_camera(self, source: str = "device") -> None:
        if source == "device" and self._studio_has_camera():
            # Only one program can use the webcam; say who has it instead of failing with a driver error.
            self.video.itemconfigure(self.video_empty, text="Studio is using the webcam.\n\n"
                                     "Stop it in Studio (Robot tab -> Camera -> Stop),\nthen press 'Start camera' here.")
            self.cam_btn.configure(text="Start camera")
            self.log("sys", "Webcam in use by Studio's camera service - stop it in Studio first.")
            return
        if self.camera is not None and self.camera.is_alive():
            self.camera.stop()
            self.pending_camera_source = source
            return
        self.pending_camera_source = None
        self.camera = CameraWorker(self.settings, source)
        self.camera.display_size = (max(self.video.winfo_width(), 320), max(self.video.winfo_height(), 240))
        self.camera.start()
        self.frame_seq = -1
        self.cam_btn.configure(text="Stop camera")
        self.log("sys", "Starting Windows Camera app capture..." if source == "window" else
                 f"Starting {self.settings.get('camera_name') or 'camera ' + str(self.settings['camera_index'])}"
                 f" at {self.settings['resolution']}...")

    def stop_camera(self) -> None:
        if self.camera is not None:
            self.camera.stop()
        self.pending_camera_source = None
        self.cam_btn.configure(text="Start camera")

    def toggle_camera(self) -> None:
        if self.camera is not None and self.camera.is_alive() and not self.camera.stop_event.is_set():
            self.stop_camera()
        else:
            self.start_camera()

    def start_camera_app(self) -> None:
        try:
            subprocess.Popen(["explorer.exe", "microsoft.windows.camera:"])
        except Exception as exc:
            self.log("err", f"Could not open the Camera app: {exc}")
        self.start_camera("window")

    def _on_camera_index(self, _event=None) -> None:
        index = self.cam_combo.current()
        if index < 0 or index >= len(self.webcams):
            return
        self.settings["camera_index"] = index
        self.settings["camera_name"] = self.webcams[index]
        self._save_soon()
        self.start_camera()

    def _scan_webcams_async(self) -> None:
        self.last_webcam_scan = time.time()
        if self.webcam_scan_running:
            return
        self.webcam_scan_running = True

        def worker():
            names = list_webcams()
            self.events.put(("webcams", names, None))

        threading.Thread(target=worker, daemon=True).start()

    def _on_webcams(self, names) -> None:
        self.webcam_scan_running = False
        if names is None or names == self.webcams:
            return
        self.webcams = names
        # Same-named cameras (two identical webcams) get a number so they stay distinguishable.
        labels = [f"{name}  #{names[:i].count(name) + 1}" if names.count(name) > 1 else name for i, name in enumerate(names)]
        self.cam_combo.configure(values=labels)
        if not names:
            self.cam_combo.configure(state="disabled")
            self.cam_index_var.set("No webcam connected")
            return
        self.cam_combo.configure(state="readonly")
        # Follow the chosen camera by name: Windows renumbers webcams when they are plugged in or out.
        wanted = self.settings.get("camera_name")
        index = names.index(wanted) if wanted in names else min(self.settings["camera_index"], len(names) - 1)
        self.cam_combo.current(index)
        changed = index != self.settings["camera_index"] or wanted != names[index]
        self.settings["camera_index"] = index
        self.settings["camera_name"] = names[index]
        if changed:
            self._save_soon()
            if self.camera is not None and self.camera.source == "device" and self.camera.config.camera_index != index:
                self.start_camera()

    def _on_resolution(self, _event=None) -> None:
        self.settings["resolution"] = self.res_var.get()
        self._save_soon()
        self.start_camera()

    def _on_mirror(self, value: bool) -> None:
        self.settings["mirror"] = value
        if self.camera is not None:
            self.camera.config.mirror = value
        self._save_soon()

    def _on_follow(self, value: str, announce: bool = True) -> None:
        self.settings["follow_hand"] = value
        self.follow_seg.set(value)
        self.last_payload = None
        if value == "both":
            self.side_seg.pack(side="right", padx=(0, px(8)))
        else:
            self.side_seg.pack_forget()
            self.edit_side = "right"
            self.side_seg.set("right")
        self._refresh_rows()
        if not announce:
            return
        self._save_soon()
        messages = {
            "both": "Your right hand drives robot right (outputs 0-5), your left hand drives robot left (6-11)",
            "auto": "Both robot hands follow your right hand (or the only hand in view)",
        }
        self.show_toast(messages.get(value, f"Both robot hands follow your {value} hand"))

    def _set_setting(self, key: str, value) -> None:
        # The camera worker reads the same settings dict, so tracking options apply on the next frame.
        self.settings[key] = value
        self._save_soon()

    def _on_swap_hands(self, value: bool) -> None:
        self.settings["swap_hands"] = value
        self._save_soon()

    def _on_smoothing(self, value) -> None:
        self.settings["smoothing"] = float(value)
        if self.camera is not None:
            self.camera.config.smoothing = float(value)
        self._save_soon()

    def _on_dead_zone(self, value) -> None:
        self.settings["dead_zone"] = int(value)
        if self.camera is not None:
            self.camera.config.dead_zone = int(value)
        self._save_soon()

    def _on_send_hz(self, value) -> None:
        self.settings["send_hz"] = int(value)
        self._save_soon()

    def _on_no_hand(self, value: str) -> None:
        self.settings["no_hand"] = value
        self.no_hand_seg.set(value)
        self._save_soon()

    def _on_auto_connect(self, value: bool) -> None:
        self.settings["auto_connect"] = value
        self._save_soon()

    def _on_pose_traffic(self, value: bool) -> None:
        self.settings["show_pose_traffic"] = value
        self._save_soon()

    def _on_video_resize(self, event) -> None:
        self.video.coords(self.video_image, event.width // 2, event.height // 2)
        self.video.coords(self.video_empty, event.width // 2, event.height // 2)
        self.video.coords(self.cam_controls, event.width - px(16), event.height - px(16))
        if self.camera is not None:
            self.camera.display_size = (max(event.width, 320), max(event.height, 240))

    def _update_camera(self) -> None:
        worker = self.camera
        if worker is None:
            return
        if self.pending_camera_source is not None and not worker.is_alive():
            self.start_camera(self.pending_camera_source)
            return
        snap = worker.snapshot()
        if snap is not None and snap["seq"] != self.frame_seq and worker.status == "live":
            self.frame_seq = snap["seq"]
            self.last_frame_at = time.time()
            self.photo = ImageTk.PhotoImage(Image.fromarray(snap["image"]))
            self.video.itemconfigure(self.video_image, image=self.photo, state="normal")
            self.fps = snap["fps"]
            if snap["pose"] is not None:
                self.tracked = snap["pose"]
                self.hand = snap["hand"]
                self.gesture = snap["gesture"]
                self.hand_seen_at = snap["time"]
            for label, _gesture, _driving, pose in snap["hands"]:
                self.tracked_hands[label] = (pose, snap["time"])
            self.hand_count = len(snap["hands"])
            self._draw_chips(snap)
        if worker.status != "live":
            self.video.itemconfigure(self.video_image, state="hidden")
            self._clear_chips()
            self.hand_count = 0
            if worker.status == "error":
                message = f"{worker.error}\n\nPick another camera index, or press 'Start camera' to retry."
            elif worker.status == "reconnecting":
                message = "Camera signal lost - reconnecting...\n\nCheck the USB cable."
            elif worker.status == "waiting":
                message = f"Waiting for camera...\n\n{worker.error}\nIt will start automatically when available."
            elif worker.status == "starting" and time.time() - worker.started_at > CAMERA_STALL_SECONDS:
                # The webcam driver sometimes hangs inside "open" (e.g. after a crash) and never returns.
                message = ("The webcam is not responding.\n\nUnplug the webcam, plug it back in,\n"
                           "then press 'Start camera'.")
            elif worker.status == "starting":
                message = "Starting camera..."
            else:
                message = "Camera is off\n\nPress 'Start camera' to begin."
            self.video.itemconfigure(self.video_empty, text=message)
        else:
            self.video.itemconfigure(self.video_empty, text="")
        if worker.status == "error" and not getattr(worker, "_reported", False):
            worker._reported = True
            self.log("err", f"Camera: {worker.error}")
            self.cam_btn.configure(text="Start camera")

    def _clear_chips(self) -> None:
        for item in self.chip_items:
            self.video.delete(item)
        self.chip_items = []

    def _chip(self, x, y, text, fg, anchor="nw") -> int:
        item = self.video.create_text(x, y, text=text, fill=fg, font=self.fonts["chip"], anchor=anchor)
        x0, y0, x1, y1 = self.video.bbox(item)
        pad = px(8)
        rect = self.video.create_rectangle(x0 - pad, y0 - px(4), x1 + pad, y1 + px(4), fill=OVERLAY, outline=BORDER)
        self.video.tag_raise(item)
        self.chip_items += [rect, item]
        return y1 + px(4)

    def _hand_card(self, x, y, align_right, label, gesture, driving, pose) -> None:
        """A hand's gesture and six values drawn on the video; the hand driving the robot is outlined."""
        width, row_h = px(214), px(17)
        height = px(52) + row_h * len(SERVO_NAMES) + px(6)
        x0 = x - width if align_right else x
        items = [self.video.create_rectangle(x0, y, x0 + width, y + height, fill=OVERLAY,
                                             outline=ACCENT if driving else BORDER, width=1)]
        # Hand name and robot tag on one line, the gesture on its own line so long names never collide.
        items.append(self.video.create_text(x0 + px(10), y + px(15), text=f"{label} hand", anchor="w",
                                            fill=TEXT if driving else DIM_TEXT, font=self.fonts["body_bold"]))
        if driving:
            tag = f"▶ robot {label.lower()}" if self._two_hands() else "▶ robot"
            items.append(self.video.create_text(x0 + width - px(10), y + px(15), text=tag, anchor="e",
                                                fill=OK, font=self.fonts["small"]))
        items.append(self.video.create_text(x0 + px(10), y + px(33), text=gesture, anchor="w",
                                            fill=OK if driving else MUTED, font=self.fonts["small"]))
        bar_x0, bar_x1 = x0 + px(58), x0 + width - px(38)
        for index, name in enumerate(SERVO_NAMES):
            cy = y + px(54) + index * row_h
            value = self._map_travel(name, pose[name])
            fill_x = bar_x0 + (bar_x1 - bar_x0) * value / JOINT_MAX[name]
            items.append(self.video.create_text(x0 + px(10), cy, text=JOINT_LABELS[name], anchor="w", fill=MUTED, font=self.fonts["small"]))
            items.append(self.video.create_line(bar_x0, cy, bar_x1, cy, fill=TRACK, width=px(4), capstyle=tk.ROUND))
            items.append(self.video.create_line(bar_x0, cy, max(bar_x0 + 1, fill_x), cy, width=px(4), capstyle=tk.ROUND,
                                                fill=JOINT_COLORS[name] if driving else DIM_BAR))
            items.append(self.video.create_text(x0 + width - px(10), cy, text=str(value), anchor="e",
                                                fill=TEXT if driving else DIM_TEXT, font=self.fonts["mono_small"]))
        self.chip_items += items

    def _draw_chips(self, snap) -> None:
        self._clear_chips()
        width, height = self.video.winfo_width(), self.video.winfo_height()
        left, top = px(16), px(16)
        right, bottom = width - px(16), height - px(16)
        hands = {label: (gesture, driving, pose) for label, gesture, driving, pose in snap["hands"]}
        # Each hand's card sits on its own side of the (mirrored) picture.
        if "Left" in hands:
            self._hand_card(left, top, False, "Left", *hands["Left"])
        if "Right" in hands:
            self._hand_card(right, top, True, "Right", *hands["Right"])
        if not hands:
            self._chip(left, top, "No hand in view", MUTED)
        if self.mode == "gesture":
            if not self.armed:
                label, color = "GESTURE  ·  OUTPUT PAUSED", WARN
            elif self._two_hands():
                label, color = "GESTURE CONTROL  ·  both hands", ACCENT
            elif snap["pose"] is None and hands:
                label, color = f"GESTURE  ·  waiting for the {self.settings['follow_hand']} hand", WARN
            elif snap["pose"] is not None:
                label, color = f"GESTURE CONTROL  ·  following {snap['hand'].lower()} hand", ACCENT
            else:
                label, color = "GESTURE CONTROL", ACCENT
        else:
            label, color = "MANUAL  ·  camera preview only", WARN
        self._chip(left, bottom, label, color, anchor="sw")

    # ----- UI refresh --------------------------------------------------------

    def _refresh_rows(self) -> None:
        raw = self._tracked_for(self.edit_side)
        for name in SERVO_NAMES:
            if self.mode == "manual":
                ghost = self._map_travel(name, raw[name]) if raw is not None else None
                self.rows[name].show(self.manual[name], ghost, following=False)
            else:
                self.rows[name].show(self.display_pose[name], None, following=True)

    def _refresh_status(self) -> None:
        worker = self.camera
        if worker is None or worker.status in ("stopped",) or (worker.stop_event.is_set() and not worker.is_alive()):
            self.pill_cam.set(FAINT, "Camera off")
        elif worker.status == "live":
            source = "Camera app" if worker.source == "window" else (self.settings.get("camera_name") or "Camera")
            # Only call the feed live while frames keep arriving; otherwise say how stale it is.
            age = time.time() - self.last_frame_at
            if self.last_frame_at and age > 1.0:
                self.pill_cam.set(WARN, f"{source}  ·  no new frame for {age:.0f}s")
            else:
                self.pill_cam.set(OK, f"{'Camera app' if worker.source == 'window' else 'Camera'} · {self.fps:.0f} fps")
        elif worker.status == "starting" and time.time() - worker.started_at > CAMERA_STALL_SECONDS:
            self.pill_cam.set(DANGER, "Webcam not responding - replug it")
        elif worker.status == "starting":
            self.pill_cam.set(WARN, "Camera starting")
        elif worker.status == "reconnecting":
            self.pill_cam.set(WARN, "Camera reconnecting")
        elif worker.status == "waiting":
            self.pill_cam.set(WARN, "Waiting for camera")
        else:
            self.pill_cam.set(DANGER, "Camera error")

        if self._camera_live() and self.hand_count:
            self.pill_hand.set(OK, "2 hands" if self.hand_count > 1 else "1 hand")
        else:
            self.pill_hand.set(FAINT, "No hand")

        state, detail = self.board_state
        if state == "ready":
            self.pill_board.set(OK, f"Hands {detail}")
        elif state == "connecting":
            self.pill_board.set(WARN, "Hands connecting")
        elif state == "error":
            self.pill_board.set(DANGER, "Hands board error")
        else:
            self.pill_board.set(FAINT, "Hands via Studio" if self.settings["hands_owner"] == "hub" else "No hands board")

        self._refresh_armed()
        self.tx_label.configure(text=f"TX  {self.last_tx}" if self.last_tx else "TX  —",
                                fg=ACCENT if self.serial.ready and self.armed else FAINT)
        if self.last_tx and time.time() - self.last_send > 2.0:
            # The last command is getting old: show its age so it is not mistaken for a live value.
            self.tx_label.configure(text=f"TX  {self.last_tx}  ·  {time.time() - self.last_send:.0f}s ago", fg=FAINT)
        if self.toast_until and time.time() > self.toast_until:
            self.toast.configure(text="")
            self.toast_until = 0.0

    def show_toast(self, text: str, color: str = ACCENT, seconds: float = 3.0) -> None:
        self.toast.configure(text=text, fg=color)
        self.toast_until = time.time() + seconds

    def log(self, kind: str, text: str) -> None:
        self.log_text.configure(state="normal")
        prefix = {"tx": ">> ", "rx": "<< ", "err": "!! ", "sys": "-- "}.get(kind, "")
        # The closed console drawer still previews the latest line in the footer bar.
        self.last_line.configure(text=f"{prefix}{text}", fg={"err": DANGER, "rx": OK}.get(kind, MUTED))
        self.log_text.insert("end", time.strftime("%H:%M:%S "), "time")
        self.log_text.insert("end", f"{prefix}{text}\n", kind)
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > LOG_MAX_LINES:
            self.log_text.delete("1.0", f"{lines - LOG_MAX_LINES}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _save_soon(self) -> None:
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(600, self._save_now)

    def _save_now(self) -> None:
        self.save_job = None
        save_settings(self.settings)

    # ----- main loop ----------------------------------------------------------

    def _tick(self) -> None:
        # Always reschedule, so one failing refresh can never freeze the controller.
        try:
            self._tick_once()
        except Exception as exc:
            self.log("err", f"UI error: {exc}")
        self.root.after(30, self._tick)

    def _tick_once(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "line":
                    if event[1] == "rx" and event[2].startswith("ERR"):
                        self.log("err", event[2])
                    else:
                        self.log(event[1], event[2])
                elif event[0] == "state":
                    self._on_serial_state(event[1], event[2])
                elif event[0] == "webcams":
                    self._on_webcams(event[1])
        except queue.Empty:
            pass

        self._update_camera()
        outputs = self._compute_outputs()
        for side, pose in outputs.items():
            if pose is not None:
                self.display_sides[side] = pose
        self._send_output(outputs)
        self._refresh_rows()
        self._refresh_status()
        self._studio_tick()
        if time.time() - self.last_port_scan >= PORT_SCAN_SECONDS:
            self._scan_ports()
        if time.time() - self.last_webcam_scan >= PORT_SCAN_SECONDS:
            self._scan_webcams_async()

    def _on_close(self) -> None:
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
        save_settings(self.settings)
        if self.camera is not None:
            self.camera.stop()
            self.camera.join(timeout=1.5)
        self.serial.disconnect(quiet=True)
        self.studio.stop()
        self.root.destroy()

    # ----- whole robot: Studio hub (FULL_ROBOT_PLAN.md steps 2-9) ------------
    # The controller never opens the body or head board. Body joints, motions, autonomy and the head
    # are requested from Studio, which validates everything against its calibration and owns the ports.

    def _build_part_selector(self, parent) -> None:
        self.part = "hands"
        card = self._card(parent, None)
        card.pack(fill="x", pady=(0, px(10)))
        self.part_seg = Segmented(card, (("hands", "Hands"), ("body", "Body"), ("robot", "Robot")),
                                  self.show_part, self.fonts["btn"])
        self.part_seg.pack(fill="x", padx=px(12), pady=px(12))
        self.part_frames = {}

    def show_part(self, key: str) -> None:
        self.part = key
        self.part_seg.set(key)
        for name, frame in self.part_frames.items():
            if name == key:
                frame.pack(fill="x")
            else:
                frame.pack_forget()

    def _build_body_part(self, parent) -> None:
        frame = tk.Frame(parent, bg=BG)
        self.part_frames["body"] = frame
        intro = self._card(frame, "Body · via Studio")
        intro.pack(fill="x")
        self.body_status = tk.Label(intro, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE, justify="left",
                                    anchor="w", wraplength=px(350))
        self.body_status.pack(fill="x", padx=px(12), pady=(0, px(6)))
        tk.Label(intro, text="Enable puts a joint at its saved home. Follow lets the camera move an enabled, "
                             "calibrated joint (slowly, inside its limits). Studio enforces every limit.",
                 font=self.fonts["small"], fg=FAINT, bg=SURFACE, justify="left", anchor="w",
                 wraplength=px(350)).pack(fill="x", padx=px(12), pady=(0, px(6)))
        tools = tk.Frame(intro, bg=SURFACE)
        tools.pack(fill="x", padx=px(12), pady=(0, px(10)))
        FlatButton(tools, "Release all", lambda: self._studio_action("release all", dict(action="emergency")),
                   kind="ghost", font=self.fonts["small"], padx=8, pady=3).pack(side="left")
        FlatButton(tools, "Open Studio", self._open_studio, kind="ghost", font=self.fonts["small"],
                   padx=8, pady=3).pack(side="left", padx=px(6))
        self.body_track_switch = Switch(tools, self.settings["body_tracking"],
                                        lambda v: self._set_setting("body_tracking", v))
        self.body_track_switch.pack(side="right")
        tk.Label(tools, text="Body tracking", font=self.fonts["small"], fg=TEXT, bg=SURFACE).pack(side="right", padx=px(6))
        self.body_card = self._card(frame, "Body joints")
        self.body_card.pack(fill="x", pady=(px(10), 0))
        self.body_rows = {}
        self.body_row_key = None
        self.body_drag_until = {}
        self.body_send = {}
        self.body_last_flush = 0.0

    def _build_robot_part(self, parent) -> None:
        frame = tk.Frame(parent, bg=BG)
        self.part_frames["robot"] = frame

        owner = self._card(frame, "Hands board owner")
        owner.pack(fill="x")
        self.owner_seg = Segmented(owner, (("controller", "This window"), ("hub", "Studio hub")),
                                   self._set_hands_owner, self.fonts["small"])
        self.owner_seg.pack(fill="x", padx=px(12), pady=(0, px(6)))
        self.owner_seg.set(self.settings["hands_owner"])
        self.owner_status = tk.Label(owner, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE, anchor="w",
                                     justify="left", wraplength=px(350))
        self.owner_status.pack(fill="x", padx=px(12), pady=(0, px(10)))

        motions = self._card(frame, "Motions")
        motions.pack(fill="x", pady=(px(10), 0))
        self.motion_grid = tk.Frame(motions, bg=SURFACE)
        self.motion_grid.pack(fill="x", padx=px(12))
        self.motion_names = None
        self.motion_speed = 0.5
        self._value_slider(motions, "Speed", 0.2, 1.0, 0.1, self.motion_speed, "{:.1f}",
                           lambda v: setattr(self, "motion_speed", round(float(v), 1)),
                           "Try new motions at 0.2-0.3 first, arms supported.")
        row = tk.Frame(motions, bg=SURFACE)
        row.pack(fill="x", padx=px(12), pady=(px(4), px(10)))
        FlatButton(row, "Stop motion", lambda: self._studio_action("motion stop", dict(action="motion_stop")),
                   kind="ghost", font=self.fonts["small"], padx=8, pady=3).pack(side="left")
        self.motion_status = tk.Label(row, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE)
        self.motion_status.pack(side="left", padx=px(8))

        auto = self._card(frame, "Autonomy")
        auto.pack(fill="x", pady=(px(10), 0))
        line = tk.Frame(auto, bg=SURFACE)
        line.pack(fill="x", padx=px(12), pady=(0, px(4)))
        self.autonomy_switch = Switch(line, False, self._set_autonomy)
        self.autonomy_switch.pack(side="left")
        tk.Label(line, text="Greet, look at and talk with people", font=self.fonts["body"], fg=TEXT,
                 bg=SURFACE).pack(side="left", padx=px(8))
        self.autonomy_status = tk.Label(auto, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE, anchor="w",
                                        justify="left", wraplength=px(350))
        self.autonomy_status.pack(fill="x", padx=px(12), pady=(0, px(10)))

        head = self._card(frame, "Head · IRIS")
        head.pack(fill="x", pady=(px(10), 0))
        self.head_status = tk.Label(head, text="", font=self.fonts["small"], fg=MUTED, bg=SURFACE, anchor="w",
                                    justify="left", wraplength=px(350))
        self.head_status.pack(fill="x", padx=px(12), pady=(0, px(6)))
        say = tk.Frame(head, bg=SURFACE)
        say.pack(fill="x", padx=px(12), pady=(0, px(6)))
        self.say_var = tk.StringVar()
        entry = tk.Entry(say, textvariable=self.say_var, font=self.fonts["small"], bg=SURFACE2, fg=TEXT,
                         insertbackground=TEXT, relief="flat", bd=0, highlightthickness=1,
                         highlightbackground=BORDER, highlightcolor=ACCENT)
        entry.pack(side="left", fill="x", expand=True, ipady=px(4))
        entry.bind("<Return>", lambda _e: self._say())
        FlatButton(say, "Speak", self._say, kind="ghost", font=self.fonts["small"], padx=8, pady=3).pack(
            side="left", padx=(px(6), 0))
        buttons = tk.Frame(head, bg=SURFACE)
        buttons.pack(fill="x", padx=px(12), pady=(0, px(10)))
        for label, name in (("Blink", "blink"), ("Smile", "smile"), ("Neutral", "neutral"), ("Face off", "off")):
            FlatButton(buttons, label, lambda n=name: self._studio_action("head", dict(action="head_action", name=n)),
                       kind="ghost", font=self.fonts["small"], padx=8, pady=3).pack(side="left", padx=(0, px(4)))

    def _open_studio(self) -> None:
        launcher = Path(__file__).resolve().parent.parent / "LAUNCH_ARM_DESKTOP.bat"
        try:
            subprocess.Popen(["cmd", "/c", str(launcher)], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.show_toast("Opening Studio...")
        except Exception as exc:
            self.log("err", f"Could not start Studio: {exc}")

    def _studio_action(self, label: str, body: dict) -> None:
        if not self.studio.connected:
            self.show_toast("Studio is not running - press Open Studio", color=WARN)
            return
        if not self.studio.action(label, body):
            self.show_toast("Studio is busy - try again", color=WARN)

    def _say(self) -> None:
        text = self.say_var.get().strip()
        if text:
            self._studio_action("speak", dict(action="head_speak", text=text))
            self.say_var.set("")

    def _set_autonomy(self, on: bool) -> None:
        if on and not messagebox.askyesno(
                "Start autonomy",
                "The robot will greet, look at and gesture to people on its own.\n\n"
                "Only enabled, calibrated body joints move, slowly and inside their limits. "
                "Keep the servo power switch in reach. STOP (Esc) ends it at once.\n\nStart autonomy?",
                icon="warning", parent=self.root):
            self.autonomy_switch.value = False
            self.autonomy_switch._draw()
            return
        self._studio_action("autonomy", dict(action="autonomy", on=on))

    def _set_hands_owner(self, owner: str) -> None:
        """Hand the hands board to Studio (robot runs without this window) or take it back."""
        if owner == self.settings["hands_owner"]:
            return
        self.settings["hands_owner"] = owner
        self.owner_seg.set(owner)
        self._save_soon()
        if owner == "hub":
            port = self.serial.port if self.serial.ready else "auto"
            self.serial.disconnect()
            self._studio_action("hands owner", dict(action="hands_connect", port=port))
            self.show_toast("Hands board handed to Studio")
        else:
            self._studio_action("hands owner", dict(action="hands_disconnect"))
            self.root.after(800, lambda: self.serial.connect(self._selected_port()))
            self.show_toast("Hands board back in this window")

    @staticmethod
    def _deg_to_us(joint: dict, deg: float) -> int:
        (u0, u1), (d0, d1) = joint["scale"]["us"], joint["scale"]["deg"]
        lo, hi = joint["pulseRange"]
        return int(max(lo, min(hi, round(u0 + (deg - d0) * (u1 - u0) / (d1 - d0)))))

    def _sync_body_rows(self) -> None:
        joints = self.studio.joints("body")
        key = tuple((j["id"], tuple(j["angleRange"])) for j in joints)
        if key != self.body_row_key:
            self.body_row_key = key
            for child in self.body_card.winfo_children()[1:]:
                child.destroy()
            self.body_rows = {}
            for group, title in BODY_GROUPS:
                members = [j for j in joints if j.get("group") == group]
                if not members:
                    continue
                tk.Label(self.body_card, text=title.upper(), font=self.fonts["h"], fg=MUTED, bg=SURFACE,
                         anchor="w").pack(fill="x", padx=px(12), pady=(px(10), px(2)))
                for j in members:
                    self.body_rows[j["id"]] = self._body_row(j)
        body_ready = bool(((self.studio.robot or {}).get("boards") or {}).get("body", {}).get("ready"))
        for j in joints:
            row = self.body_rows.get(j["id"])
            if row is None:
                continue
            tag = "locked" if j.get("locked") else ("calibrated" if j.get("calibrated") else "not calibrated")
            row["tag"].configure(text=tag, fg=OK if j.get("calibrated") else WARN)
            enabled = bool(j.get("enabled"))
            row["state"].configure(text="on" if enabled else "off", fg=OK if enabled else FAINT)
            # Buttons that cannot work right now are disabled, and the reason is written, not only coloured.
            row["enable"].set_enabled(body_ready and not enabled)
            row["release"].set_enabled(body_ready and enabled)
            row["follow_label"].configure(text="Follow camera" if j.get("calibrated") else "Follow (calibrate first)",
                                          fg=TEXT if j.get("calibrated") else FAINT)
            row["value"].configure(text=f"{j['commandDeg']:.0f}°" + (f"  cam {j['camera']:.0f}°" if j.get("camera") is not None else ""))
            if time.time() > self.body_drag_until.get(j["id"], 0):
                row["slider"].set(j["commandDeg"], j.get("camera"))
            if row["follow"].value != bool(j.get("follow")):
                row["follow"].value = bool(j.get("follow"))
                row["follow"]._draw()

    def _body_row(self, j: dict) -> dict:
        frame = tk.Frame(self.body_card, bg=SURFACE)
        frame.pack(fill="x", padx=px(12), pady=(px(4), px(4)))
        top = tk.Frame(frame, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text=j["name"], font=self.fonts["body_bold"], fg=TEXT, bg=SURFACE).pack(side="left")
        tag = tk.Label(top, text="", font=self.fonts["small"], fg=FAINT, bg=SURFACE)
        tag.pack(side="left", padx=px(6))
        value = tk.Label(top, text="", font=self.fonts["mono_small"], fg=MUTED, bg=SURFACE)
        value.pack(side="right")
        lo, hi = sorted(j["angleRange"])
        slider = Slider(frame, lo, hi, j["home"], ACCENT, lambda v, ident=j["id"]: self._body_slider(ident, v),
                        step=0.5, height=22)
        slider.pack(fill="x", pady=(px(1), px(2)))
        bottom = tk.Frame(frame, bg=SURFACE)
        bottom.pack(fill="x")
        index = j["index"]
        enable = FlatButton(bottom, "Enable", lambda: self._studio_action("enable", dict(action="enable", index=index)),
                            kind="ghost", font=self.fonts["small"], padx=8, pady=2)
        enable.pack(side="left")
        release = FlatButton(bottom, "Release", lambda: self._studio_action("release", dict(action="off", index=index)),
                             kind="ghost", font=self.fonts["small"], padx=8, pady=2)
        release.pack(side="left", padx=px(4))
        state = tk.Label(bottom, text="off", font=self.fonts["small"], fg=FAINT, bg=SURFACE)
        state.pack(side="left", padx=px(4))
        follow = Switch(bottom, False, lambda on: self._studio_action("follow", dict(action="follow", index=index, on=on)))
        follow.pack(side="right")
        follow_label = tk.Label(bottom, text="Follow camera", font=self.fonts["small"], fg=TEXT, bg=SURFACE)
        follow_label.pack(side="right", padx=px(6))
        # Which way this joint moves for the camera; the right arm and torso directions are only guesses
        # until they are calibrated. Saved in settings (body_overrides), never changes the servo itself.
        reverse = FlatButton(top, "", lambda ident=j["id"]: self._toggle_camera_direction(ident), kind="ghost",
                             font=self.fonts["small"], padx=6, pady=1)
        reverse.pack(side="right", padx=(0, px(8)))
        row = dict(tag=tag, value=value, slider=slider, state=state, follow=follow, reverse=reverse,
                   enable=enable, release=release, follow_label=follow_label)
        self._paint_camera_direction(j["id"], reverse)
        return row

    def _toggle_camera_direction(self, ident: str) -> None:
        overrides = self.settings["body_overrides"]
        if overrides.get(ident) == "reverse":
            overrides.pop(ident)
        else:
            overrides[ident] = "reverse"
        self._save_soon()
        self._paint_camera_direction(ident, self.body_rows[ident]["reverse"])
        self.show_toast(f"Camera direction for {ident}: {'reversed' if ident in overrides else 'normal'}")

    def _paint_camera_direction(self, ident: str, button) -> None:
        reversed_ = self.settings["body_overrides"].get(ident) == "reverse"
        button.configure(text="Direction: reversed" if reversed_ else "Direction")
        button.set_kind("live" if reversed_ else "ghost")

    def _body_slider(self, ident: str, value) -> None:
        joint = next((j for j in self.studio.joints("body") if j["id"] == ident), None)
        if joint is None:
            return
        self.body_drag_until[ident] = time.time() + 0.8
        if not joint.get("enabled"):
            self.show_toast(f"Enable {joint['name']} first", color=WARN)
            return
        self.body_send[joint["index"]] = self._deg_to_us(joint, float(value))

    def _studio_tick(self) -> None:
        now = time.time()
        while True:
            try:
                label, ok, payload = self.studio.results.get_nowait()
            except queue.Empty:
                break
            if not ok:
                self.show_toast(f"Studio: {payload}", color=DANGER, seconds=5)
                self.log("err", f"Studio {label}: {payload}")
            elif label in STUDIO_DONE_MESSAGES:
                self.show_toast(STUDIO_DONE_MESSAGES[label], color=OK)
            elif label == "motions":
                self._render_motions([m["name"] for m in payload.get("motions", [])])
        if self.body_send and now - self.body_last_flush >= 0.1:
            for index, us in self.body_send.items():
                self.studio.action("move", dict(action="move", index=index, us=us))
            self.body_send, self.body_last_flush = {}, now
        robot = self.studio.robot if self.studio.connected else None
        if self.part == "body":
            self._sync_body_rows()
        self._refresh_robot_panels(robot)
        if robot and self.motion_names is None and not getattr(self, "_motions_asked", False):
            self._motions_asked = True
            self.studio.action("motions", dict(action="motions"))
        if not robot:
            self._motions_asked = False
            return
        snap = self.camera.snapshot() if self.camera is not None and self._camera_live() else None
        if snap and snap.get("body") and now - self.last_follow_post >= STUDIO_SEND_SECONDS:
            targets = body_map.joint_targets(snap["body"], self.studio.joints("body"), self.settings["body_overrides"])
            if targets:
                self.studio.stream("follow", dict(source="controller", joints=targets))
                self.last_follow_post = now
        if snap and now - self.last_people_post >= PEOPLE_SECONDS:
            count, nearest = snap.get("people") or (0, None)
            count = max(count, len(snap.get("hands", [])) and 1)
            events = [dict(kind="people", count=count, nearest=nearest)]
            if count and not self.people_present and now - self.people_change >= 0.5:
                events.append(dict(kind="appeared"))
                self.people_present, self.people_change = True, now
            elif not count and self.people_present and now - self.people_change >= 2.0:
                events.append(dict(kind="left"))
                self.people_present, self.people_change = False, now
            elif bool(count) == self.people_present:
                self.people_change = now
            self.studio.stream("perception", events)
            self.last_people_post = now
        if self.settings["hands_owner"] == "controller" and now - self.last_hands_post >= STUDIO_HANDS_SECONDS:
            self.studio.stream("hands", dict(right=dict(self.display_sides["right"]),
                                             left=dict(self.display_sides["left" if self._two_hands() else "right"]),
                                             source="controller",
                                             board=dict(port=self.serial.port, state=self.serial.state)))
            self.last_hands_post = now

    def _render_motions(self, names) -> None:
        self.motion_names = names
        for child in self.motion_grid.winfo_children():
            child.destroy()
        if not names:
            tk.Label(self.motion_grid, text="No motions installed in Studio.", font=self.fonts["small"], fg=FAINT,
                     bg=SURFACE).grid(row=0, column=0, sticky="w")
        for index, name in enumerate(names):
            FlatButton(self.motion_grid, name.replace("_", " ").title(),
                       lambda n=name: self._studio_action("motion", dict(action="motion_play", name=n,
                                                                          speed=self.motion_speed)),
                       kind="ghost", font=self.fonts["small"], pady=4).grid(
                row=index // 3, column=index % 3, sticky="ew", padx=px(2), pady=px(2))
        for column in range(3):
            self.motion_grid.columnconfigure(column, weight=1, uniform="motion")

    def _refresh_robot_panels(self, robot) -> None:
        if robot is None:
            text = self.studio.error or "Studio not running"
            self.pill_studio.set(FAINT, "No Studio")
            self.body_status.configure(text=f"{text}. Body, head, motions and autonomy need Studio.", fg=WARN)
            if self.part == "robot":
                for label in (self.owner_status, self.motion_status, self.autonomy_status, self.head_status):
                    label.configure(text="Studio offline", fg=FAINT)
            return
        body = robot["boards"]["body"]
        if body.get("ready"):
            self.pill_studio.set(OK, f"Body {body.get('port', '').split(' ')[0]}")
            self.body_status.configure(text=f"Body Nano connected on {body.get('port')} through Studio.", fg=OK)
        else:
            self.pill_studio.set(WARN, "Body off")
            self.body_status.configure(text="Studio is running, but its body Nano is not connected. "
                                            "Connect it in Studio. Sliders show the twin values.", fg=WARN)
        if self.part != "robot":
            return
        hands = robot["boards"]["hands"]
        if self.settings["hands_owner"] == "hub":
            self.owner_status.configure(text=f"Studio drives the hands board ({hands.get('link')} {hands.get('port') or ''}). "
                                             "Motions and autonomy can move the fingers.", fg=OK if hands.get('link') == 'ready' else WARN)
        else:
            self.owner_status.configure(text="This window drives the hands board directly. Choose Studio hub so "
                                             "motions and autonomy can use the fingers without this window.", fg=MUTED)
        motion = robot.get("motion") or {}
        self.motion_status.configure(text=f"Playing {motion['name']}" if motion.get("active") else "Idle",
                                     fg=ACCENT if motion.get("active") else MUTED)
        if self.motion_names is None and motion.get("available"):
            self._render_motions(motion["available"])
        auto = robot.get("autonomy") or {}
        if self.autonomy_switch.value != bool(auto.get("on")):
            self.autonomy_switch.value = bool(auto.get("on"))
            self.autonomy_switch._draw()
        state = (auto.get("state") or {}).get("state", "-")
        self.autonomy_status.configure(
            text=(f"On · {state}" if auto.get("on") else "Off. Turns off on every start and on any STOP.")
            if auto.get("installed") else "Behaviour engine not installed in Studio.",
            fg=ACCENT if auto.get("on") else MUTED)
        head = robot["boards"]["head"]
        if not head.get("configured"):
            self.head_status.configure(text="Head agent not configured: add its address and token to "
                                            "robot_config.json in Studio's folder.", fg=WARN)
        elif head.get("ready"):
            self.head_status.configure(text="Head agent connected · face servos ready · IRIS speaks here.", fg=OK)
        elif head.get("connected"):
            self.head_status.configure(text="Head agent connected, its Uno is not ready.", fg=WARN)
        else:
            self.head_status.configure(text=f"Head laptop unreachable {head.get('error') or ''}".strip(), fg=WARN)

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    instance = acquire_single_instance()
    if instance is None:
        return 1
    ControllerApp().run()
    # Settings are saved and the serial port closed by now. A camera thread stuck inside the
    # webcam driver would otherwise keep the process (and the camera) alive after the window closes.
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
