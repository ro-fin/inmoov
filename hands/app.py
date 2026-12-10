import base64
import ctypes
import json
import math
import os
import random
import subprocess
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import ttk

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

try:
    from PIL import Image, ImageGrab, ImageTk
except ImportError:
    Image = None
    ImageGrab = None
    ImageTk = None

try:
    import mediapipe as mp
except ImportError:
    mp = None
    BaseOptions = None
    HandLandmarker = None
    HandLandmarkerOptions = None
    VisionRunningMode = None
else:
    from mediapipe.tasks.python.core.base_options import BaseOptions
    from mediapipe.tasks.python.vision import HandLandmarker, HandLandmarkerOptions
    from mediapipe.tasks.python.vision.core.vision_task_running_mode import VisionTaskRunningMode
    VisionRunningMode = VisionTaskRunningMode

try:
    import serial as pyserial
    import serial.tools.list_ports as serial_list_ports
except ImportError:
    pyserial = None
    serial_list_ports = None
else:
    pass


APP_TITLE = "RoboAttis Gesture Control"
WINDOW_SIZE = "1600x980"
BRAND_BLUE = "#61F0FF"
BRAND_WHITE = "#F7FCFF"
BRAND_BLACK = "#101821"
APP_BG = "#08131B"
APP_BG_2 = "#0D2231"
INK = "#F4FBFF"
SUBTLE = "#8EAEC5"
ACCENT = "#88FBFF"
DANGER = "#FF626D"
PANEL = "#102C40"
CARD = "#17364E"
LINE = "#53A2C7"
SOFT_BLUE = "#E6FCFF"
WARM = "#6A4D63"
HEADER_BAR = "#091C2B"
HEADER_LINE = "#3FA7C8"
HERO_PANEL = "#15374D"
HERO_CARD = "#1C4763"
GLOW_PANEL = "#1A5672"
CAMERA_FRAME_WIDTH = 960
CAMERA_FRAME_HEIGHT = 540
CAMERA_FRAME_ASPECT = CAMERA_FRAME_WIDTH / CAMERA_FRAME_HEIGHT
SINGLE_INSTANCE_MUTEX_NAME = "RoboAttisGestureControlSingleton"


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _enumerate_windows() -> list[tuple[int, str]]:
    user32 = ctypes.windll.user32
    windows: list[tuple[int, str]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if title:
            windows.append((int(hwnd), title))
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return windows


def _find_camera_window_handle() -> int | None:
    matches: list[tuple[int, str]] = []
    for hwnd, title in _enumerate_windows():
        normalized = title.casefold()
        if "camera" in normalized:
            matches.append((hwnd, title))
    if not matches:
        return None
    for hwnd, _title in matches:
        rect = RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if (rect.right - rect.left) >= 220 and (rect.bottom - rect.top) >= 220:
            return hwnd
    return matches[0][0]


def _camera_window_bbox(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None

    border_x = 8
    title_y = 32
    bottom_y = 8
    left = max(rect.left + border_x, 0)
    top = max(rect.top + title_y, 0)
    right = max(rect.right - border_x, left + 1)
    bottom = max(rect.bottom - bottom_y, top + 1)
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def _crop_frame_to_aspect(frame):
    height, width = frame.shape[:2]
    current_ratio = width / max(height, 1)
    if current_ratio > CAMERA_FRAME_ASPECT:
        target_width = int(height * CAMERA_FRAME_ASPECT)
        x_offset = max((width - target_width) // 2, 0)
        return frame[:, x_offset:x_offset + target_width]
    target_height = int(width / CAMERA_FRAME_ASPECT)
    y_offset = max((height - target_height) // 2, 0)
    return frame[y_offset:y_offset + target_height, :]


def acquire_single_instance_mutex() -> int | None:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == 183:
        ctypes.windll.user32.MessageBoxW(
            None,
            "RoboAttis Gesture Control is already running. Close the other app window first.",
            APP_TITLE,
            0x30,
        )
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


class CameraWindowFallback:
    def __init__(self) -> None:
        self.source_name = "camera-app-window"

    def isOpened(self) -> bool:
        return ImageGrab is not None and _find_camera_window_handle() is not None

    def read(self):
        if ImageGrab is None or cv2 is None or np is None:
            return False, None
        hwnd = _find_camera_window_handle()
        if hwnd is None:
            return False, None
        bbox = _camera_window_bbox(hwnd)
        if bbox is None:
            return False, None
        image = ImageGrab.grab(bbox=bbox, all_screens=True)
        frame = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        frame = _crop_frame_to_aspect(frame)
        frame = cv2.resize(frame, (CAMERA_FRAME_WIDTH, CAMERA_FRAME_HEIGHT), interpolation=cv2.INTER_LINEAR)
        return True, frame

    def release(self) -> None:
        return None


def app_base_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


APP_BASE_PATH = app_base_path()
HAND_LANDMARKER_MODEL = APP_BASE_PATH / "hand_landmarker.task"
ARDUINO_SKETCH_PATH = APP_BASE_PATH / "arduino" / "gesture_control_via_camera" / "gesture_control_via_camera.ino"
HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
)
MAX_FINGER_VALUE = 180
FINGER_THRESHOLDS = {
    "index": (-1.10, 0.55),
    "middle": (-1.20, 0.28),
    "ring": (-1.05, 0.55),
    "pinky": (-0.95, 0.60),
}
FINGER_TRACE_COLORS = {
    "thumb": "#FFD166",
    "index": "#FF9F1C",
    "middle": "#FF5A5F",
    "ring": "#63B8FF",
    "pinky": "#FF8FAB",
    "wrist": "#EAF1F8",
}


@dataclass
class BluetoothDevice:
    name: str
    address: str
    strength: int
    category: str
    detail: str = ""


class GradientCanvas(tk.Canvas):
    def __init__(self, master: tk.Misc, color_a: str, color_b: str, **kwargs) -> None:
        super().__init__(master, highlightthickness=0, bd=0, **kwargs)
        self.color_a = color_a
        self.color_b = color_b
        self.bind("<Configure>", self._draw_gradient)

    def _draw_gradient(self, _event: tk.Event | None = None) -> None:
        self.delete("gradient")
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        r1, g1, b1 = self.winfo_rgb(self.color_a)
        r2, g2, b2 = self.winfo_rgb(self.color_b)
        steps = max(height, 2)
        for index in range(steps):
            ratio = index / max(steps - 1, 1)
            r = int(r1 + (r2 - r1) * ratio) // 256
            g = int(g1 + (g2 - g1) * ratio) // 256
            b = int(b1 + (b2 - b1) * ratio) // 256
            color = f"#{r:02x}{g:02x}{b:02x}"
            self.create_line(0, index, width, index, fill=color, tags="gradient")
        self.lower("gradient")


class GestureControlApp:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry(WINDOW_SIZE)
        self.root.minsize(1360, 900)
        self.root.configure(bg=APP_BG)
        try:
            self.root.state("zoomed")
        except tk.TclError:
            pass

        self.status_var = tk.StringVar(value="Ready for first UI review")
        self.selected_device_var = tk.StringVar(value="No device selected")
        self.connection_var = tk.StringVar(value="Standby")
        self.serial_status_var = tk.StringVar(value="Idle")
        self.source_var = tk.StringVar(value="System Camera")
        self.fps_var = tk.StringVar(value="0.0 FPS")
        self.latency_var = tk.StringVar(value="0 ms")
        self.uptime_var = tk.StringVar(value="00:00:00")
        self.hand_var = tk.StringVar(value="Right hand only")
        self.gesture_name_var = tk.StringVar(value="Waiting")
        self.gesture_emoji_var = tk.StringVar(value="\u270b")
        self.scan_state_var = tk.StringVar(value="Scanning COM ports for the Arduino Mega.")
        self.camera_button_var = tk.StringVar(value="Enable Camera")
        self.datetime_var = tk.StringVar(value="")
        self.auto_sync_var = tk.BooleanVar(value=True)
        self.device_mode_var = tk.StringVar(value="wired")
        self.active_page_var = tk.StringVar(value="home")
        self.scan_button_var = tk.StringVar(value="Scan COM Ports")
        self.mode_help_var = tk.StringVar(value="Mode: Wired serial scanner for COM devices like Arduino Mega and Bluetooth serial ports.")
        self.thumb_var = tk.IntVar(value=162)
        self.index_var = tk.IntVar(value=140)
        self.middle_var = tk.IntVar(value=118)
        self.ring_var = tk.IntVar(value=96)
        self.pinky_var = tk.IntVar(value=76)
        self.wrist_var = tk.IntVar(value=108)
        self.smoothing_var = tk.DoubleVar(value=0.36)
        self.dead_zone_var = tk.IntVar(value=5)
        self.thumb_limit_var = tk.IntVar(value=140)
        self.index_limit_var = tk.IntVar(value=140)
        self.middle_limit_var = tk.IntVar(value=140)
        self.ring_limit_var = tk.IntVar(value=140)
        self.pinky_limit_var = tk.IntVar(value=140)
        self.wrist_limit_var = tk.IntVar(value=140)
        self.preview_scales: dict[str, tk.Scale] = {}

        self.scan_phase = 0.0
        self.transmission_phase = 0.0
        self.scan_running = False
        self.devices: list[BluetoothDevice] = []
        self.device_hit_areas: list[tuple[int, int, int, int, BluetoothDevice]] = []
        self.serial_devices: list[BluetoothDevice] = []
        self.serial_link = None
        self.connected_port: str | None = None
        self.serial_ready = False
        self.serial_connecting = False
        self.serial_probe_active = False
        self.serial_probe_candidates: list[BluetoothDevice] = []
        self.serial_probe_index = 0
        self.serial_probe_deadline = 0.0
        self.serial_retry_scheduled = False
        self.last_status_ping_time = 0.0
        self.last_ack_time = 0.0
        self.pending_serial_payload: tuple[int, int, int, int, int, int] | None = None
        self.capture = None
        self.camera_active = False
        self.camera_index = 0
        self.camera_backend = "not-started"
        self.camera_source_name = "System Camera"
        self.last_frame_time: float | None = None
        self.start_time = time.time()
        self.monitor_image = None
        self.monitor_pil_image = None
        self.last_monitor_refresh = 0.0
        self.last_stats_refresh = 0.0
        self.hand_tracker = None
        self.hand_landmarks = None
        self.hand_center: tuple[int, int] | None = None
        self.last_serial_send_time = 0.0
        self.last_serial_payload: tuple[int, int, int, int, int, int] | None = None
        self.last_values = {
            "thumb": self.thumb_var.get(),
            "index": self.index_var.get(),
            "middle": self.middle_var.get(),
            "ring": self.ring_var.get(),
            "pinky": self.pinky_var.get(),
            "wrist": self.wrist_var.get(),
        }
        try:
            self.arduino_code_text = ARDUINO_SKETCH_PATH.read_text(encoding="utf-8")
        except Exception:
            self.arduino_code_text = "// Arduino code unavailable."
        self._configure_style()
        self._build_ui()
        self._populate_demo_devices()
        self._build_mode_buttons_refresh()
        self._redraw_scan_panel()
        self._draw_monitor_overlay()
        self._animate_scan()
        self.root.after(350, self._start_auto_serial_probe)

    def _configure_style(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=APP_BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Header.TLabel", background=APP_BG, foreground=INK, font=("Segoe UI Variable", 22, "bold"))
        style.configure("Body.TLabel", background=APP_BG, foreground=SUBTLE, font=("Segoe UI Variable", 10))
        style.configure("PanelTitle.TLabel", background=CARD, foreground=INK, font=("Segoe UI Variable", 15, "bold"))
        style.configure("PanelBody.TLabel", background=CARD, foreground=SUBTLE, font=("Segoe UI Variable", 10))

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=APP_BG)
        outer.pack(fill="both", expand=True)

        self.scroll_canvas = tk.Canvas(outer, bg=APP_BG, highlightthickness=0)
        scroll = ttk.Scrollbar(outer, orient="vertical", command=self.scroll_canvas.yview)
        self.scroll_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.scroll_canvas.pack(side="left", fill="both", expand=True)

        self.content = tk.Frame(self.scroll_canvas, bg=APP_BG)
        self.content.bind(
            "<Configure>",
            lambda _event: self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all")),
        )
        self.content_window = self.scroll_canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.scroll_canvas.bind("<Configure>", self._on_canvas_resize)
        self.scroll_canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        self.dashboard_host = tk.Frame(self.content, bg=APP_BG)
        self.dashboard_host.pack(fill="both", expand=True)
        self._build_dashboard(self.dashboard_host)
        self._build_footer(self.content)

    def _set_active_page(self, value: str) -> None:
        if self.active_page_var.get() == value:
            return
        self.active_page_var.set(value)
        self._build_dashboard(self.dashboard_host)

    def _build_dashboard(self, parent: tk.Frame) -> None:
        for child in parent.winfo_children():
            child.destroy()

        body = tk.Frame(parent, bg=APP_BG, padx=40, pady=8)
        body.pack(fill="both", expand=True)
        self._build_controls_page(body)

    def _build_top_summary_panel(self, parent: tk.Frame) -> None:
        header_row = tk.Frame(parent, bg=HEADER_BAR, highlightbackground=HEADER_LINE, highlightthickness=1)
        header_row.pack(fill="x", pady=(0, 12))
        brand_group = tk.Frame(header_row, bg=HEADER_BAR, padx=8, pady=4)
        brand_group.pack(side="left")
        tk.Label(brand_group, text="Robo", font=("Bahnschrift", 23, "bold"), fg=BRAND_BLUE, bg=HEADER_BAR).pack(side="left")
        tk.Label(brand_group, text="Attis", font=("Bahnschrift", 23, "bold"), fg=BRAND_WHITE, bg=HEADER_BAR).pack(side="left")

        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=22, pady=18)
        panel.pack(fill="x")

        tk.Label(panel, text="Control Summary", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w")

        summary = tk.Frame(panel, bg=PANEL)
        summary.pack(fill="x", pady=(14, 12))
        for column in range(4):
            summary.grid_columnconfigure(column, weight=1, uniform="summary")
        blocks = (
            ("LINK", self.connection_var, "#243748"),
            ("TARGET", self.selected_device_var, "#293B4A"),
            ("STATUS", self.serial_status_var, "#223544"),
            ("TRACKING", self.hand_var, "#284052"),
        )
        for index, (title, value_var, color) in enumerate(blocks):
            card = tk.Frame(summary, bg=color, padx=14, pady=14, highlightbackground=LINE, highlightthickness=1, height=78)
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 12) if index < len(blocks) - 1 else (0, 0))
            card.pack_propagate(False)
            tk.Label(card, text=title, font=("Consolas", 8, "bold"), fg=SUBTLE, bg=color).pack(anchor="w")
            tk.Label(card, textvariable=value_var, font=("Segoe UI Variable", 10, "bold"), fg=INK, bg=color, wraplength=180, justify="left").pack(anchor="w", pady=(6, 0))

        note = tk.Frame(panel, bg=GLOW_PANEL, padx=14, pady=12, highlightbackground=HEADER_LINE, highlightthickness=1)
        note.pack(fill="x")
        tk.Label(note, text="Operator Note", font=("Segoe UI Variable", 10, "bold"), fg=BRAND_BLUE, bg=GLOW_PANEL).pack(anchor="w")
        tk.Label(
            note,
            text="Use this exact workspace order: review summary first, then camera monitor, then reaction and output preview, then runtime and servo travel calibration.",
            font=("Segoe UI Variable", 10),
            fg=INK,
            bg=GLOW_PANEL,
            wraplength=980,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

    def _build_controls_page(self, body: tk.Frame) -> None:
        self._build_top_summary_panel(body)

        main = tk.Frame(body, bg=APP_BG)
        main.pack(fill="x", pady=(18, 0))
        left = tk.Frame(main, bg=APP_BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, 18))
        right = tk.Frame(main, bg=APP_BG, width=340)
        right.pack(side="left", fill="y")
        right.pack_propagate(False)

        self._build_monitor_panel(left, canvas_width=980)
        self._build_reaction_panel(right)
        self._build_empty_placeholder_panel(right)
        self._build_controls_panel(right, side_mode=False)

        lower = tk.Frame(body, bg=APP_BG)
        lower.pack(fill="x", pady=(18, 0))
        lower.grid_columnconfigure(0, weight=1)
        lower.grid_columnconfigure(1, weight=1)
        lower.grid_columnconfigure(2, weight=1)
        self._build_runtime_panel(lower).grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self._build_notes_panel(lower).grid(row=0, column=1, sticky="nsew", padx=(0, 10))
        self._build_blank_panel(lower).grid(row=0, column=2, sticky="nsew")

    def _build_empty_placeholder_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, height=112, padx=12, pady=10)
        panel.pack(fill="x", pady=(0, 12))
        panel.pack_propagate(False)
        self.transmission_panel = panel
        self.transmission_canvas = tk.Canvas(panel, bg=PANEL, highlightthickness=0, bd=0, width=300, height=84)
        self.transmission_canvas.pack(fill="both", expand=True)
        self.transmission_canvas.bind("<Configure>", lambda _event: self._draw_transmission_panel())
        self._draw_transmission_panel()

    def _build_reaction_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        panel.pack(fill="x", pady=(2, 12))
        tk.Label(panel, text="Gesture Buddy", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w")

        bubble = tk.Frame(panel, bg="#FFD65A", padx=14, pady=18, highlightbackground="#FFF4BA", highlightthickness=1)
        bubble.pack(fill="x", pady=(10, 0))
        top = tk.Frame(bubble, bg="#FFD65A")
        top.pack(fill="x")
        tk.Label(top, textvariable=self.gesture_emoji_var, font=("Segoe UI Emoji", 34), fg="#5C4300", bg="#FFD65A").pack(side="left")
        text_wrap = tk.Frame(top, bg="#FFD65A")
        text_wrap.pack(side="left", padx=(10, 0), fill="x", expand=True)
        tk.Label(
            text_wrap,
            textvariable=self.gesture_name_var,
            font=("Segoe UI Variable", 11, "bold"),
            fg="#4E3900",
            bg="#FFD65A",
            wraplength=150,
            justify="left",
        ).pack(anchor="w", pady=(4, 0), fill="x")

    def _build_monitor_panel(self, parent: tk.Frame, canvas_width: int = 1180) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        panel.pack(fill="x")

        top = tk.Frame(panel, bg=PANEL)
        top.pack(fill="x")
        title_wrap = tk.Frame(top, bg=PANEL)
        title_wrap.pack(side="left")
        tk.Label(title_wrap, text="Camera Monitor", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w")
        tk.Label(title_wrap, text="Viewport for hand tracking and staged operator review.", font=("Segoe UI Variable", 9), fg=SUBTLE, bg=PANEL).pack(anchor="w", pady=(2, 0))
        controls = tk.Frame(top, bg=PANEL)
        controls.pack(side="right")
        self.camera_button = tk.Button(
            controls,
            textvariable=self.camera_button_var,
            command=self._toggle_camera,
            font=("Segoe UI Variable", 10, "bold"),
            bg="#163F55",
            fg=BRAND_WHITE,
            activebackground="#1D5874",
            activeforeground=BRAND_WHITE,
            relief="flat",
            highlightthickness=1,
            highlightbackground="#4FA4C4",
            padx=14,
            pady=8,
            cursor="hand2",
        )
        self.camera_button.pack(side="right")

        monitor_wrap = tk.Frame(panel, bg=PANEL)
        monitor_wrap.pack(fill="x", pady=(14, 0))
        self.monitor_canvas = GradientCanvas(monitor_wrap, "#287392", "#050D14", width=canvas_width, height=640, bg=PANEL)
        self.monitor_canvas.pack(fill="x")

    def _build_lower_left_panels(self, parent: tk.Frame) -> None:
        row = tk.Frame(parent, bg=APP_BG)
        row.pack(fill="x", pady=(18, 0))
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)

        self._build_runtime_panel(row).grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self._build_notes_panel(row).grid(row=0, column=1, sticky="nsew")

    def _build_runtime_panel(self, parent: tk.Frame) -> tk.Frame:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        tk.Label(panel, text="Runtime Deck", font=("Segoe UI Variable", 15, "bold"), fg=INK, bg=PANEL).pack(anchor="w")
        tk.Label(panel, text="Live operating metrics arranged as compact operator cards.", font=("Segoe UI Variable", 10), fg=SUBTLE, bg=PANEL, wraplength=350, justify="left").pack(anchor="w", pady=(4, 12))

        grid = tk.Frame(panel, bg=PANEL)
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1, uniform="runtime")
        grid.grid_columnconfigure(1, weight=1, uniform="runtime")
        cards = (
            ("Uptime", self.uptime_var, "#31485F"),
            ("Date/Time", self.datetime_var, "#33495F"),
            ("Bluetooth", self.connection_var, "#5E5164"),
            ("Selected", self.selected_device_var, "#3E5168"),
        )
        for index, (title, value_var, color) in enumerate(cards):
            card = tk.Frame(grid, bg=color, padx=12, pady=10)
            card.grid(row=index // 2, column=index % 2, sticky="nsew", padx=4, pady=4)
            tk.Label(card, text=title, font=("Segoe UI Variable", 9, "bold"), fg=SUBTLE, bg=color).pack(anchor="w")
            tk.Label(card, textvariable=value_var, font=("Segoe UI Variable", 11, "bold"), fg=INK, bg=color, wraplength=150, justify="left").pack(anchor="w", pady=(4, 0))
        return panel

    def _build_notes_panel(self, parent: tk.Frame) -> tk.Frame:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        tk.Label(panel, text="Servo Travel", font=("Segoe UI Variable", 15, "bold"), fg=INK, bg=PANEL).pack(anchor="w")
        tk.Label(panel, text="Set the maximum travel angle for each joint. The app will scale outgoing servo values so 180 in the preview becomes this limit on the board.", font=("Segoe UI Variable", 10), fg=SUBTLE, bg=PANEL, wraplength=350, justify="left").pack(anchor="w", pady=(4, 10))
        for label, variable, color in (
            ("Thumb", self.thumb_limit_var, "#F0CA72"),
            ("Index", self.index_limit_var, "#8BDDB6"),
            ("Middle", self.middle_limit_var, "#FFBE7A"),
            ("Ring", self.ring_limit_var, "#C9B2FF"),
            ("Pinky", self.pinky_limit_var, "#FFB5D0"),
            ("Wrist", self.wrist_limit_var, "#BCE6D2"),
        ):
            self._build_limit_row(panel, label, variable, color)
        return panel

    def _build_limit_row(self, parent: tk.Frame, label: str, variable: tk.IntVar, color: str) -> None:
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=3)

        tk.Label(
            row,
            text=label,
            width=8,
            anchor="w",
            font=("Consolas", 10, "bold"),
            fg=FINGER_TRACE_COLORS.get(label.lower(), INK),
            bg=PANEL,
        ).pack(side="left")
        scale = tk.Scale(
            row,
            from_=0,
            to=180,
            orient="horizontal",
            resolution=1,
            variable=variable,
            length=170,
            bg=PANEL,
            fg=INK,
            troughcolor=color,
            highlightthickness=0,
            command=lambda _value: self._on_limit_change(),
        )
        scale.pack(side="left", fill="x", expand=True, padx=(4, 6))
        tk.Label(row, textvariable=variable, width=4, anchor="e", font=("Consolas", 11, "bold"), fg=BRAND_BLUE, bg=PANEL).pack(side="right")

    def _build_blank_panel(self, parent: tk.Frame) -> tk.Frame:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        top = tk.Frame(panel, bg=PANEL)
        top.pack(fill="x")
        tk.Label(top, text="Copy Code", font=("Segoe UI Variable", 15, "bold"), fg=INK, bg=PANEL).pack(side="left")
        tk.Button(
            top,
            text="Copy",
            command=self._copy_arduino_code,
            font=("Segoe UI Variable", 9, "bold"),
            bg="#163F55",
            fg=BRAND_WHITE,
            activebackground="#1D5874",
            activeforeground=BRAND_WHITE,
            relief="flat",
            highlightthickness=1,
            highlightbackground="#4FA4C4",
            padx=12,
            pady=6,
            cursor="hand2",
        ).pack(side="right")

        code_box = tk.Text(
            panel,
            height=13,
            wrap="none",
            bg="#091620",
            fg="#CFF7FF",
            insertbackground=BRAND_WHITE,
            relief="flat",
            highlightthickness=1,
            highlightbackground=LINE,
            font=("Consolas", 9),
        )
        code_box.pack(fill="both", expand=True, pady=(12, 0))
        code_box.insert("1.0", self.arduino_code_text)
        code_box.configure(state="disabled")
        return panel

    def _copy_arduino_code(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.arduino_code_text)
        self.root.update_idletasks()
        self.status_var.set("Arduino gesture-control code copied to clipboard.")

    def _build_bluetooth_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        panel.pack(fill="x")
        top = tk.Frame(panel, bg=PANEL)
        top.pack(fill="x")
        title_wrap = tk.Frame(top, bg=PANEL)
        title_wrap.pack(side="left")
        tk.Label(title_wrap, text="Device Scanner", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w")
        tk.Label(title_wrap, text="Bluetooth and COM discovery for live control sessions.", font=("Segoe UI Variable", 9), fg=SUBTLE, bg=PANEL).pack(anchor="w", pady=(2, 0))
        tk.Button(
            top,
            textvariable=self.scan_button_var,
            command=self._scan_devices,
            font=("Segoe UI Variable", 10, "bold"),
            bg=SOFT_BLUE,
            fg=BRAND_BLUE,
            activebackground="#3D5873",
            activeforeground=BRAND_BLUE,
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

        tk.Label(panel, textvariable=self.mode_help_var, font=("Segoe UI Variable", 10), fg=SUBTLE, bg=PANEL, wraplength=430, justify="left").pack(anchor="w", pady=(8, 8))
        tk.Label(panel, textvariable=self.scan_state_var, font=("Segoe UI Variable", 10), fg=SUBTLE, bg=PANEL, wraplength=430, justify="left").pack(anchor="w", pady=(10, 12))

        self.scan_canvas = tk.Canvas(panel, width=470, height=360, bg=APP_BG_2, highlightthickness=0)
        self.scan_canvas.pack(fill="x")
        self.scan_canvas.bind("<Button-1>", self._handle_scan_click)

    def _mode_toggle(self, parent: tk.Misc, text: str, value: str) -> tk.Frame:
        is_active = self.device_mode_var.get() == value
        bg = SOFT_BLUE if is_active else APP_BG_2
        fg = BRAND_BLUE if is_active else INK
        frame = tk.Frame(parent, bg=bg, highlightbackground=LINE, highlightthickness=1)
        tk.Radiobutton(
            frame,
            text=text,
            value=value,
            variable=self.device_mode_var,
            command=self._on_mode_change,
            font=("Segoe UI Variable", 10, "bold"),
            bg=bg,
            fg=fg,
            selectcolor=bg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            highlightthickness=0,
            padx=12,
            pady=8,
        ).pack()
        return frame

    def _build_mode_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=18, pady=18)
        panel.pack(fill="x", pady=(18, 0))

        tk.Label(panel, text="Connection Mode", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w")
        tk.Label(panel, text="Switch between wireless discovery and direct Mega serial control.", font=("Segoe UI Variable", 10), fg=SUBTLE, bg=PANEL, wraplength=430, justify="left").pack(anchor="w", pady=(4, 12))

        mode_row = tk.Frame(panel, bg=PANEL)
        mode_row.pack(fill="x", pady=(0, 12))
        self._mode_toggle(mode_row, "Bluetooth", "bluetooth").pack(side="left", padx=(0, 8))
        self._mode_toggle(mode_row, "Wired Serial", "wired").pack(side="left")

        info = tk.Frame(panel, bg=APP_BG_2, padx=14, pady=14, highlightbackground=LINE, highlightthickness=1)
        info.pack(fill="x")
        tk.Label(info, text="Current Link", font=("Segoe UI Variable", 10, "bold"), fg=BRAND_BLUE, bg=APP_BG_2).pack(anchor="w")
        tk.Label(info, textvariable=self.connection_var, font=("Segoe UI Variable", 11, "bold"), fg=INK, bg=APP_BG_2, wraplength=360, justify="left").pack(anchor="w", pady=(4, 8))
        tk.Label(info, textvariable=self.selected_device_var, font=("Consolas", 10, "bold"), fg=SUBTLE, bg=APP_BG_2, wraplength=360, justify="left").pack(anchor="w")
        tk.Label(info, textvariable=self.serial_status_var, font=("Consolas", 9, "bold"), fg=SUBTLE, bg=APP_BG_2, wraplength=360, justify="left").pack(anchor="w", pady=(8, 0))

    def _build_controls_panel(self, parent: tk.Frame, side_mode: bool = False) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=HEADER_LINE, highlightthickness=1, padx=16, pady=14)
        panel.pack(fill="both" if side_mode else "x", pady=(0 if side_mode else 14, 0), expand=side_mode)

        tk.Label(panel, text="Gesture Preview", font=("Segoe UI Variable", 16, "bold"), fg=INK, bg=PANEL).pack(anchor="w", pady=(0, 8))

        for name, var, color in (
            ("Thumb", self.thumb_var, "#EAF3FF"),
            ("Index", self.index_var, "#EAFBF7"),
            ("Middle", self.middle_var, "#FFF5EA"),
            ("Ring", self.ring_var, "#F5F0FF"),
            ("Pinky", self.pinky_var, "#FFEFF5"),
            ("Wrist", self.wrist_var, "#EEF7F2"),
        ):
            self._build_value_row(panel, name, var, color, side_mode=side_mode)
        self._refresh_preview_scale_limits()

        tuning = tk.Frame(panel, bg=PANEL)
        tuning.pack(fill="x", pady=(10, 0))
        tuning.grid_columnconfigure(0, weight=1)
        tuning.grid_columnconfigure(1, weight=1)

        left = tk.Frame(tuning, bg="#14384E", padx=12, pady=12, highlightbackground="#4EA8C8", highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        tk.Label(left, text="Smoothing", font=("Segoe UI Variable", 10, "bold"), fg=BRAND_WHITE, bg="#14384E").pack(anchor="w")
        tk.Scale(left, from_=0.05, to=0.70, resolution=0.01, orient="horizontal", variable=self.smoothing_var, bg="#14384E", fg=BRAND_WHITE, highlightthickness=0, troughcolor="#2B6D89", activebackground=BRAND_BLUE).pack(fill="x")

        right = tk.Frame(tuning, bg="#3C2740", padx=12, pady=12, highlightbackground="#8A5E94", highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew")
        tk.Label(right, text="Dead Zone", font=("Segoe UI Variable", 10, "bold"), fg=BRAND_WHITE, bg="#3C2740").pack(anchor="w")
        tk.Scale(right, from_=0, to=20, resolution=1, orient="horizontal", variable=self.dead_zone_var, bg="#3C2740", fg=BRAND_WHITE, highlightthickness=0, troughcolor="#6B4A72", activebackground="#C38FE0").pack(fill="x")

    def _build_value_row(self, parent: tk.Frame, label: str, variable: tk.IntVar, color: str, side_mode: bool = False) -> None:
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=3)

        tk.Label(
            row,
            text=label,
            width=8,
            anchor="w",
            font=("Consolas", 10, "bold"),
            fg=FINGER_TRACE_COLORS.get(label.lower(), INK),
            bg=PANEL,
        ).pack(side="left")
        scale = tk.Scale(
            row,
            from_=0,
            to=180,
            orient="horizontal",
            resolution=1,
            variable=variable,
            length=190 if side_mode else 196,
            bg=PANEL,
            fg=INK,
            troughcolor=color,
            highlightthickness=0,
        )
        scale.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.preview_scales[label.lower()] = scale
        tk.Label(row, textvariable=variable, width=4, anchor="e", font=("Consolas", 11, "bold"), fg=BRAND_BLUE, bg=PANEL).pack(side="right")

    def _build_footer(self, parent: tk.Frame) -> None:
        separator_wrap = tk.Frame(parent, bg=APP_BG, height=10)
        separator_wrap.pack(fill="x", pady=(28, 0))
        separator_wrap.pack_propagate(False)
        tk.Frame(separator_wrap, bg="#2E93BD", height=1).pack(fill="x", padx=36, pady=(4, 0))

        footer = tk.Frame(parent, bg="#07141F", padx=34, pady=32)
        footer.pack(fill="x")

        brand = tk.Frame(footer, bg="#07141F")
        brand.pack(anchor="w")
        tk.Label(brand, text="Robo", font=("Bahnschrift", 28, "bold"), fg=BRAND_BLUE, bg="#07141F").pack(side="left")
        tk.Label(brand, text="Attis", font=("Bahnschrift", 28, "bold"), fg="white", bg="#07141F").pack(side="left")

        tk.Label(footer, text="About Us", font=("Segoe UI Variable", 18, "bold"), fg="white", bg="#07141F").pack(anchor="w", pady=(14, 4))
        tk.Label(
            footer,
            text="we are learning by doing",
            font=("Segoe UI Variable", 11),
            fg="#D7F4FF",
            bg="#07141F",
        ).pack(anchor="w")
        tk.Label(
            footer,
            text="This first build is intended as a usable controller workspace. You can now review the layout, monitor panel, spacing, and branding before the real gesture-processing backend is integrated.",
            wraplength=980,
            justify="left",
            font=("Segoe UI Variable", 10),
            fg="#9BBBCF",
            bg="#07141F",
        ).pack(anchor="w", pady=(10, 0))

    def _draw_monitor_overlay(self) -> None:
        canvas = self.monitor_canvas
        canvas.delete("overlay")
        width = max(canvas.winfo_width(), 860)
        height = max(canvas.winfo_height(), 450)

        canvas.create_oval(width - 352, -30, width + 20, 232, fill="#1B6280", outline="", tags="overlay")
        canvas.create_oval(width - 210, 16, width + 32, 168, fill="#2C88A6", outline="", tags="overlay")
        canvas.create_oval(-122, height - 238, 238, height + 86, fill="#0D3144", outline="", tags="overlay")
        canvas.create_rectangle(28, 28, width - 28, height - 28, outline=LINE, width=2, tags="overlay")
        canvas.create_text(52, 50, anchor="nw", text="Live Gesture Camera Feed", font=("Segoe UI Variable", 19, "bold"), fill=INK, tags="overlay")
        if self.camera_active:
            if self.camera_source_name == "camera-app-window":
                subtitle = "Windows Camera app fallback live preview"
            else:
                subtitle = "Laptop main camera live preview"
        else:
            subtitle = "Click Enable Camera to request access and start the laptop main camera"
        canvas.create_text(52, 82, anchor="nw", text=subtitle, font=("Segoe UI Variable", 10), fill=SUBTLE, tags="overlay")

        frame_box = self._monitor_frame_box(width, height)
        if not self.camera_active or self.monitor_image is None:
            canvas.create_rectangle(*frame_box, fill="#091620", outline=LINE, width=2, tags="overlay")
            self._draw_idle_scanline(frame_box)
            self._draw_empty_state(frame_box)
        else:
            canvas.create_image(frame_box[0], frame_box[1], image=self.monitor_image, anchor="nw", tags="overlay")
            canvas.create_rectangle(frame_box[0], frame_box[1], frame_box[2], frame_box[3], outline=LINE, width=2, tags="overlay")
        self._draw_monitor_chips(frame_box)

    def _monitor_frame_box(self, canvas_width: int, canvas_height: int) -> tuple[int, int, int, int]:
        return (72, 120, canvas_width - 72, canvas_height - 54)

    def _draw_empty_state(self, frame_box: tuple[int, int, int, int]) -> None:
        x1, y1, x2, y2 = frame_box
        center_x = (x1 + x2) / 2
        center_y = (y1 + y2) / 2 + 24
        self.monitor_canvas.create_text(center_x, center_y - 30, text="Camera feed is not active", font=("Segoe UI Variable", 18, "bold"), fill=INK, tags="overlay")
        help_text = "Press Enable Camera and allow access if Windows asks for permission."
        if cv2 is None:
            help_text = "OpenCV is not installed yet, so the app cannot read the system camera."
        elif self.source_var.get() == "Camera blocked":
            help_text = "The app could not read the camera stream. If direct access fails, keep the Windows Camera app visible for fallback capture."
        self.monitor_canvas.create_text(center_x, center_y + 6, text=help_text, font=("Segoe UI Variable", 10), fill="#D2E0E5", tags="overlay")

    def _draw_idle_scanline(self, frame_box: tuple[int, int, int, int]) -> None:
        x1, y1, x2, y2 = frame_box
        travel = max((y2 - y1) - 42, 1)
        offset = ((math.sin(self.scan_phase * 0.7) + 1.0) * 0.5) * travel
        line_y = y1 + 20 + offset
        self.monitor_canvas.create_rectangle(
            x1 + 10,
            line_y - 2,
            x2 - 10,
            line_y + 2,
            fill="#7AF8FF",
            outline="",
            stipple="gray50",
            tags="overlay",
        )

    def _animate_chrome(self) -> None:
        if hasattr(self, "camera_button"):
            pulse = (math.sin(self.scan_phase * 1.25) + 1.0) * 0.5
            if self.camera_active:
                bg = self._mix_hex("#184B60", "#2C88A6", pulse)
                border = self._mix_hex("#53A2C7", "#9AFBFF", pulse)
            else:
                bg = self._mix_hex("#163F55", "#1E6280", pulse)
                border = self._mix_hex("#4FA4C4", "#88FBFF", pulse)
            self.camera_button.configure(
                bg=bg,
                activebackground=bg,
                highlightbackground=border,
            )

    def _draw_monitor_chips(self, frame_box: tuple[int, int, int, int]) -> None:
        x1, y1, x2, _ = frame_box
        chips = (
            ("Thumb", self.thumb_var.get()),
            ("Index", self.index_var.get()),
            ("Middle", self.middle_var.get()),
            ("Ring", self.ring_var.get()),
            ("Pinky", self.pinky_var.get()),
            ("Wrist", self.wrist_var.get()),
        )
        chip_x = x1 + 24
        chip_y = y1 + 28
        for name, value in chips:
            width = 104
            self.monitor_canvas.create_rectangle(chip_x, chip_y, chip_x + width, chip_y + 46, fill="#163245", outline=LINE, width=1, tags="overlay")
            self.monitor_canvas.create_text(chip_x + 12, chip_y + 10, anchor="nw", text=name.upper(), font=("Segoe UI Variable", 8, "bold"), fill=SUBTLE, tags="overlay")
            self.monitor_canvas.create_text(chip_x + 12, chip_y + 24, anchor="nw", text=f"{value:03d}", font=("Consolas", 15, "bold"), fill=INK, tags="overlay")
            chip_x += width + 12
            if chip_x + width > x2 - 20:
                chip_x = x1 + 24
                chip_y += 58

    def _populate_demo_devices(self) -> None:
        self.devices = self._scan_bluetooth_system_devices()
        self.serial_devices = self._scan_serial_system_devices()
        if not self.devices:
            self.devices = [BluetoothDevice("No Bluetooth devices", "", 0, "Unavailable", "Nothing visible to Windows")]
        if not self.serial_devices:
            self.serial_devices = [BluetoothDevice("No Serial devices", "", 0, "Unavailable", "No COM ports detected")]
        else:
            best_device = self.serial_devices[0]
            self.selected_device_var.set(best_device.name)
            self.connection_var.set(f"Ready to probe {best_device.name}")

    def _on_mode_change(self) -> None:
        if self.device_mode_var.get() != "wired":
            self._cancel_auto_serial_probe()
            self._disconnect_serial_device()
            self.connection_var.set("Standby")
        if self.device_mode_var.get() == "bluetooth":
            self.mode_help_var.set("Mode: Bluetooth scanner for paired and visible Windows devices.")
        else:
            self.mode_help_var.set("Mode: Wired serial scanner for COM devices like Arduino Mega and Bluetooth serial ports.")
        self._build_mode_buttons_refresh()
        self._redraw_scan_panel()

    def _build_mode_buttons_refresh(self) -> None:
        self.scan_button_var.set("Search Device" if self.device_mode_var.get() == "bluetooth" else "Scan COM Ports")

    def _scan_devices(self) -> None:
        if self.device_mode_var.get() == "bluetooth":
            self.devices = self._scan_bluetooth_system_devices()
            count = len(self.devices)
            self.scan_state_var.set(f"Found {count} Bluetooth device(s) visible to Windows. Click one to select it.")
            self.status_var.set("Bluetooth scan complete.")
            self.scan_running = True
            if not self.devices:
                self.devices = [BluetoothDevice("No Bluetooth devices", "", 0, "Unavailable", "Nothing visible to Windows")]
                self.scan_state_var.set("No Bluetooth devices were visible to Windows in this scan.")
        else:
            self.serial_devices = self._scan_serial_system_devices()
            count = len(self.serial_devices)
            self.scan_state_var.set(f"Found {count} COM device(s). Click one to select it for wired communication.")
            self.status_var.set("Serial scan complete.")
            self.scan_running = False
            if not self.serial_devices:
                self.serial_devices = [BluetoothDevice("No Serial devices", "", 0, "Unavailable", "No COM ports detected")]
                self.scan_state_var.set("No COM ports were detected in this scan.")
        self._redraw_scan_panel()

    def _scan_bluetooth_system_devices(self) -> list[BluetoothDevice]:
        command = [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-PnpDevice -Class Bluetooth | Select-Object Status,Class,FriendlyName,InstanceId | ConvertTo-Json -Compress",
        ]
        try:
            output = subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL)
        except Exception:
            return []

        try:
            data = json.loads(output)
        except json.JSONDecodeError:
            return []
        if isinstance(data, dict):
            items = [data]
        else:
            items = data

        devices: list[BluetoothDevice] = []
        seen: set[str] = set()
        for item in items:
            name = str(item.get("FriendlyName") or "").strip()
            instance_id = str(item.get("InstanceId") or "").strip()
            if not name:
                continue
            lowered = name.lower()
            if any(word in lowered for word in ("transport", "service", "enumerator", "adapter", "protocol tdi")):
                continue
            if name in seen:
                continue
            seen.add(name)
            address = self._extract_address(instance_id)
            devices.append(
                BluetoothDevice(
                    name=name,
                    address=address,
                    strength=random.randint(46, 94),
                    category="Bluetooth",
                    detail=item.get("Status", "Unknown"),
                )
            )
        devices.sort(key=lambda device: (-device.strength, device.name.lower()))
        return devices

    def _scan_serial_system_devices(self) -> list[BluetoothDevice]:
        if serial_list_ports is None:
            return []
        devices: list[BluetoothDevice] = []
        for port in serial_list_ports.comports():
            detail = port.description or "Serial device"
            score = self._score_serial_port(port.device, detail, getattr(port, "manufacturer", ""), port.hwid or "")
            category = "Arduino" if score >= 6 else "Serial"
            devices.append(
                BluetoothDevice(
                    name=port.device,
                    address=port.hwid or "",
                    strength=max(48, min(100, 50 + (score * 6))),
                    category=category,
                    detail=detail,
                )
            )
        devices.sort(key=lambda device: (-device.strength, device.name))
        return devices

    def _score_serial_port(self, device_name: str, description: str, manufacturer: str, hwid: str) -> int:
        text = " ".join(filter(None, [device_name, description, manufacturer, hwid])).lower()
        preferred_keywords = (
            ("mega", 7),
            ("arduino", 6),
            ("ch340", 5),
            ("wch", 4),
            ("cp210", 4),
            ("ftdi", 4),
            ("usb serial", 4),
            ("serial", 2),
        )
        score = 0
        for keyword, weight in preferred_keywords:
            if keyword in text:
                score += weight
        if device_name.upper().startswith("COM"):
            score += 1
        return score

    def _extract_address(self, instance_id: str) -> str:
        suffix = instance_id.split("_")[-1]
        if len(suffix) >= 12 and suffix.isalnum():
            chars = suffix[-12:]
            return ":".join(chars[index:index + 2] for index in range(0, 12, 2))
        return instance_id[-12:] if instance_id else ""

    def _redraw_scan_panel(self) -> None:
        if not hasattr(self, "scan_canvas"):
            return
        canvas = self.scan_canvas
        canvas.delete("all")
        width = int(canvas["width"])
        height = int(canvas["height"])
        if self.device_mode_var.get() == "wired":
            self._draw_serial_panel(canvas, width, height)
            return

        cx = width // 2
        cy = height // 2 + 8

        canvas.create_oval(cx - 118, cy - 118, cx + 118, cy + 118, outline="#6E88A3", width=2)
        canvas.create_oval(cx - 84, cy - 84, cx + 84, cy + 84, outline="#587188", width=2)
        canvas.create_oval(cx - 52, cy - 52, cx + 52, cy + 52, fill=SOFT_BLUE, outline=BRAND_BLUE, width=2)
        pulse = 10 + 8 * math.sin(self.scan_phase)
        canvas.create_oval(cx - pulse, cy - pulse, cx + pulse, cy + pulse, fill=BRAND_BLUE, outline="")
        canvas.create_text(cx, cy + 76, text="SEARCH HUB", font=("Consolas", 10, "bold"), fill=INK)

        self.device_hit_areas.clear()
        radius = 146
        active_devices = self.devices
        total = max(len(active_devices), 1)
        for index, device in enumerate(active_devices):
            angle = (2 * math.pi * index / total) - math.pi / 2 + (self.scan_phase / 6 if self.scan_running else 0)
            x = cx + math.cos(angle) * radius
            y = cy + math.sin(angle) * radius
            node_radius = 34 if device.name == self.selected_device_var.get() else 30
            fill = "#4A647E" if device.name == self.selected_device_var.get() else "#304455"
            outline = BRAND_BLUE if device.name == self.selected_device_var.get() else "#67809A"
            canvas.create_oval(x - node_radius, y - node_radius, x + node_radius, y + node_radius, fill=fill, outline=outline, width=3 if device.name == self.selected_device_var.get() else 2)
            canvas.create_text(x, y - 5, text=str(device.strength), font=("Consolas", 11, "bold"), fill=INK)
            canvas.create_text(x, y + 12, text="RSSI", font=("Segoe UI Variable", 7, "bold"), fill=SUBTLE)
            canvas.create_text(x, y + 48, text=device.name, width=100, justify="center", font=("Segoe UI Variable", 8, "bold"), fill=INK)
            self.device_hit_areas.append((int(x - node_radius), int(y - node_radius), int(x + node_radius), int(y + node_radius), device))

    def _draw_serial_panel(self, canvas: tk.Canvas, width: int, height: int) -> None:
        canvas.create_text(24, 22, anchor="nw", text="Detected COM Devices", font=("Segoe UI Variable", 12, "bold"), fill=INK)
        canvas.create_text(24, 44, anchor="nw", text="Click a port to select it for wired communication.", font=("Segoe UI Variable", 9), fill=SUBTLE)
        self.device_hit_areas.clear()
        y = 78
        for device in self.serial_devices:
            selected = device.name == self.selected_device_var.get()
            fill = "#4A647E" if selected else "#304455"
            outline = BRAND_BLUE if selected else "#67809A"
            canvas.create_rectangle(20, y, width - 20, y + 70, fill=fill, outline=outline, width=2)
            canvas.create_text(36, y + 14, anchor="nw", text=device.name, font=("Consolas", 14, "bold"), fill=BRAND_BLUE if selected else INK)
            canvas.create_text(36, y + 36, anchor="nw", text=device.detail, font=("Segoe UI Variable", 9, "bold"), fill=INK)
            canvas.create_text(width - 140, y + 14, anchor="nw", text=device.category.upper(), font=("Consolas", 9, "bold"), fill=SUBTLE)
            canvas.create_text(width - 140, y + 36, anchor="nw", text=device.address[:28], font=("Consolas", 8), fill=SUBTLE)
            self.device_hit_areas.append((20, y, width - 20, y + 70, device))
            y += 84

    def _handle_scan_click(self, event: tk.Event) -> None:
        for x1, y1, x2, y2, device in self.device_hit_areas:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self.selected_device_var.set(device.name)
                if self.device_mode_var.get() == "wired":
                    self._cancel_auto_serial_probe()
                    self._connect_serial_device(device)
                else:
                    self.connection_var.set(f"Connected to {device.category}")
                    self.scan_state_var.set(f"Selected Bluetooth device {device.name} at {device.address}")
                    self.status_var.set(f"Bluetooth target selected: {device.name}")
                self._redraw_scan_panel()
                return

    def _connect_serial_device(self, device: BluetoothDevice, auto_probe: bool = False) -> None:
        if pyserial is None:
            self.connection_var.set("pyserial missing")
            self.scan_state_var.set("pyserial is not installed, so wired serial cannot be opened.")
            self.status_var.set("Wired serial unavailable.")
            return

        if self.serial_link is not None:
            self._disconnect_serial_device()

        try:
            self.serial_link = pyserial.Serial(
                device.name,
                115200,
                timeout=0.08,
                write_timeout=1.0,
                rtscts=False,
                dsrdtr=False,
            )
        except Exception as exc:
            self.serial_link = None
            self.connected_port = None
            self.connection_var.set(f"Open failed: {device.name}")
            self.scan_state_var.set(f"Could not open {device.name} | {exc}")
            self.status_var.set(f"Wired serial failed on {device.name}")
            self.serial_status_var.set("Open failed")
            if auto_probe and self.serial_probe_active:
                self.root.after(80, self._probe_next_serial_candidate)
            return

        self.connected_port = device.name
        self.serial_connecting = True
        self.serial_ready = False
        self.connection_var.set(f"Opening {device.name}")
        if auto_probe:
            self.scan_state_var.set(f"Probing {device.name} for Arduino Mega handshake")
            self.status_var.set(f"Trying {device.name}")
        else:
            self.scan_state_var.set(f"Wired serial connected to {device.name} | waiting for ready signal")
            self.status_var.set(f"Wired serial active on {device.name}")
        self.serial_status_var.set("Opening link")
        self.last_serial_payload = None
        self.last_serial_send_time = 0.0
        self.last_ack_time = 0.0
        self.last_status_ping_time = 0.0
        self.pending_serial_payload = None
        self.serial_probe_deadline = time.time() + (5.8 if auto_probe else 0.0)
        self._begin_serial_handshake()

    def _disconnect_serial_device(self) -> None:
        if self.serial_link is not None:
            try:
                self.serial_link.close()
            except Exception:
                pass
        self.serial_link = None
        self.connected_port = None
        self.serial_connecting = False
        self.serial_ready = False
        self.last_serial_payload = None
        self.pending_serial_payload = None
        self.serial_status_var.set("Idle")

    def _cancel_auto_serial_probe(self) -> None:
        self.serial_probe_active = False
        self.serial_probe_candidates = []
        self.serial_probe_index = 0
        self.serial_probe_deadline = 0.0

    def _schedule_auto_serial_probe(self, delay_ms: int = 2500) -> None:
        if self.serial_retry_scheduled:
            return
        self.serial_retry_scheduled = True
        self.root.after(delay_ms, self._run_scheduled_auto_probe)

    def _run_scheduled_auto_probe(self) -> None:
        self.serial_retry_scheduled = False
        if self.serial_link is not None or self.serial_connecting or self.serial_ready or self.serial_probe_active:
            return
        self._start_auto_serial_probe()

    def _start_auto_serial_probe(self) -> None:
        if pyserial is None:
            self.connection_var.set("pyserial missing")
            self.status_var.set("Serial auto-detect unavailable.")
            return
        if self.serial_probe_active:
            return
        if self.serial_link is not None or self.serial_connecting or self.serial_ready:
            return
        self.serial_devices = self._scan_serial_system_devices()
        if not self.serial_devices:
            self.connection_var.set("No COM ports")
            self.scan_state_var.set("Auto-detect found no COM ports to probe.")
            self.status_var.set("Mega auto-detect found no COM ports.")
            self._redraw_scan_panel()
            self._schedule_auto_serial_probe()
            return
        self.serial_probe_active = True
        self.serial_probe_candidates = list(self.serial_devices)
        self.serial_probe_index = 0
        self.connection_var.set("Auto-detecting Mega")
        self.scan_state_var.set(f"Scanning {len(self.serial_probe_candidates)} COM port(s) for Arduino Mega response.")
        self.status_var.set("Mega auto-detect started.")
        self.selected_device_var.set(self.serial_probe_candidates[0].name)
        self._redraw_scan_panel()
        self._probe_next_serial_candidate()

    def _probe_next_serial_candidate(self) -> None:
        if not self.serial_probe_active:
            return
        if self.serial_probe_index >= len(self.serial_probe_candidates):
            self._cancel_auto_serial_probe()
            self.connection_var.set("No Mega detected")
            self.scan_state_var.set("Auto-detect checked all COM ports and did not find a responsive Arduino Mega.")
            self.status_var.set("Mega auto-detect finished with no match.")
            self._redraw_scan_panel()
            self._schedule_auto_serial_probe()
            return
        device = self.serial_probe_candidates[self.serial_probe_index]
        self.serial_probe_index += 1
        self.selected_device_var.set(device.name)
        self._redraw_scan_panel()
        self._connect_serial_device(device, auto_probe=True)

    def _begin_serial_handshake(self) -> None:
        if self.serial_link is None or not self.serial_link.is_open:
            return
        try:
            self.serial_link.reset_input_buffer()
            self.serial_link.reset_output_buffer()
        except Exception:
            pass
        self.serial_status_var.set("Waiting for board ready")
        self.root.after(1200, self._finish_serial_connect)

    def _finish_serial_connect(self) -> None:
        if self.serial_link is None or not self.serial_link.is_open:
            return
        try:
            self.serial_link.reset_input_buffer()
            self.serial_link.reset_output_buffer()
        except Exception:
            pass
        self.serial_connecting = False
        if self.serial_probe_active:
            self.connection_var.set(f"Verifying {self.connected_port}")
            self.serial_status_var.set("Waiting for READY")
        else:
            self.connection_var.set(f"Connected on {self.connected_port}")
            self.serial_status_var.set("Polling STATUS")
        self.last_status_ping_time = 0.0
        self._poll_serial()

    def _animate_scan(self) -> None:
        now = time.time()
        self.scan_phase += 0.08
        self.transmission_phase += 0.12
        if now - self.last_stats_refresh >= 0.5:
            self.datetime_var.set(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            self.uptime_var.set(self._format_uptime())
            self.last_stats_refresh = now
        self._animate_chrome()
        self._draw_transmission_panel()
        if self.scan_running:
            for device in self.devices:
                delta = random.choice((-1, 0, 1))
                device.strength = max(35, min(98, device.strength + delta))
            self._redraw_scan_panel()
        elif not self.camera_active and now - self.last_monitor_refresh >= 0.35:
            self._draw_monitor_overlay()
            self.last_monitor_refresh = now
        self.root.after(180, self._animate_scan)

    def _draw_transmission_panel(self) -> None:
        if not hasattr(self, "transmission_canvas"):
            return
        canvas = self.transmission_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 260)
        height = max(canvas.winfo_height(), 72)
        center_y = (height / 2) + 6
        now = time.time()
        panel_mode = self._transmission_panel_mode(now)
        panel_bg, line_color, title_color, status_color = self._transmission_palette(panel_mode)
        if hasattr(self, "transmission_panel"):
            self.transmission_panel.configure(bg=panel_bg)
        canvas.configure(bg=panel_bg)
        canvas.create_rectangle(0, 0, width, height, fill=panel_bg, outline="")

        canvas.create_text((width / 2) - 38, 10, anchor="n", text="Signal", font=("Segoe UI Variable", 10, "bold"), fill=BRAND_WHITE)

        laptop_x = 30
        phone_x = width - 48
        line_x1 = 58
        line_x2 = width - 82

        canvas.create_line(line_x1, center_y, line_x2, center_y, fill=line_color, width=3, capstyle="round")

        if panel_mode == "active":
            wave_offset = (math.sin(self.transmission_phase) + 1) * 0.5
            signal_x = line_x1 + ((line_x2 - line_x1) * wave_offset)
            for index, radius in enumerate((7, 4, 2)):
                glow = max(0, 120 - index * 28)
                color = f"#{glow:02x}{min(220, glow + 60):02x}ff"
                canvas.create_oval(signal_x - radius, center_y - radius, signal_x + radius, center_y + radius, fill=color, outline="")
        elif panel_mode == "alert":
            for pulse_x in (line_x1 + 22, (line_x1 + line_x2) / 2, line_x2 - 22):
                canvas.create_oval(pulse_x - 4, center_y - 4, pulse_x + 4, center_y + 4, fill="#FF9A6A", outline="")

        screen_w = 28
        canvas.create_rectangle(laptop_x - screen_w / 2, center_y - 16, laptop_x + screen_w / 2, center_y + 2, outline=BRAND_BLUE, width=2)
        canvas.create_rectangle(laptop_x - 18, center_y + 5, laptop_x + 18, center_y + 9, fill=line_color, outline="")
        canvas.create_line(laptop_x - 10, center_y + 9, laptop_x + 10, center_y + 9, fill="#8EACC7", width=2)

        phone_w = 20
        phone_h = 34
        canvas.create_rectangle(phone_x - phone_w / 2, center_y - phone_h / 2, phone_x + phone_w / 2, center_y + phone_h / 2, outline=INK, width=2)
        canvas.create_rectangle(phone_x - 6, center_y - phone_h / 2 + 4, phone_x + 6, center_y - phone_h / 2 + 6, fill=status_color, outline="")
        canvas.create_oval(phone_x - 2, center_y + phone_h / 2 - 6, phone_x + 2, center_y + phone_h / 2 - 2, fill=status_color, outline="")

        if panel_mode == "active":
            status_text = f"Live link to {self.connected_port}"
        elif panel_mode == "alert":
            status_text = f"Link issue | {self.serial_status_var.get()}"
        else:
            status_text = ""
        if status_text:
            canvas.create_text(width / 2, height - 10, text=status_text, font=("Consolas", 8, "bold"), fill=status_color)

    def _transmission_panel_mode(self, now: float) -> str:
        serial_open = self.serial_link is not None and self.serial_link.is_open
        healthy = (
            serial_open
            and self.connected_port is not None
            and self.serial_ready
            and (now - self.last_ack_time) < 1.2
        )
        if healthy:
            return "active"
        if self.serial_connecting or serial_open or self.connected_port is not None:
            return "alert"
        return "standby"

    def _transmission_palette(self, mode: str) -> tuple[str, str, str, str]:
        if mode == "active":
            return ("#18455C", "#8FF6FF", INK, BRAND_WHITE)
        if mode == "alert":
            pulse = (math.sin(self.transmission_phase * 2.0) + 1.0) * 0.5
            panel_bg = self._mix_hex("#17384A", "#6A3942", pulse)
            line_color = self._mix_hex("#7DCBDE", "#FF8B6A", pulse)
            title_color = self._mix_hex(INK, "#FFD3C6", pulse)
            return (panel_bg, line_color, title_color, title_color)
        return ("#123245", "#67A9C8", SUBTLE, SUBTLE)

    def _mix_hex(self, color_a: str, color_b: str, ratio: float) -> str:
        ratio = max(0.0, min(1.0, ratio))
        a = color_a.lstrip("#")
        b = color_b.lstrip("#")
        ar, ag, ab = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        br, bg, bb = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
        rr = int(ar + (br - ar) * ratio)
        rg = int(ag + (bg - ag) * ratio)
        rb = int(ab + (bb - ab) * ratio)
        return f"#{rr:02x}{rg:02x}{rb:02x}"

    def _hex_to_bgr(self, hex_color: str) -> tuple[int, int, int]:
        clean = hex_color.lstrip("#")
        return (int(clean[4:6], 16), int(clean[2:4], 16), int(clean[0:2], 16))

    def _toggle_camera(self) -> None:
        if self.camera_active:
            self._stop_camera()
            return
        self._start_camera()

    def _start_camera(self) -> None:
        if cv2 is None:
            self.status_var.set("OpenCV is not installed yet. Install it first so the app can open the laptop camera.")
            self.source_var.set("Camera unavailable")
            self._draw_monitor_overlay()
            return

        capture, backend_name, source_name = self._open_camera()
        if capture is None:
            self.status_var.set("Could not access the system camera or the Windows Camera app fallback.")
            self.source_var.set("Camera blocked")
            self.camera_button_var.set("Enable Camera")
            self._draw_monitor_overlay()
            return

        self.capture = capture
        self.camera_backend = backend_name
        self.camera_source_name = source_name
        self.camera_active = True
        self.camera_button_var.set("Stop Camera")
        if source_name == "camera-app-window":
            self.status_var.set("Direct camera access is blocked, so the app is reading the Windows Camera window instead.")
            self.source_var.set("Windows Camera App Fallback")
        else:
            self.status_var.set("Laptop main camera connected. Live feed is active inside the monitor panel.")
            self.source_var.set(f"System Camera ({backend_name})")
        self.last_frame_time = None
        self._ensure_hand_tracker()
        self._update_camera_frame()

    def _stop_camera(self) -> None:
        if self.capture is not None:
            self.capture.release()
        self.capture = None
        self.camera_active = False
        self.monitor_image = None
        self.monitor_pil_image = None
        self.hand_landmarks = None
        self.hand_center = None
        self.camera_backend = "not-started"
        self.camera_source_name = "System Camera"
        self.camera_button_var.set("Enable Camera")
        self.fps_var.set("0.0 FPS")
        self.latency_var.set("0 ms")
        self.source_var.set("System Camera")
        self.status_var.set("Camera stopped.")
        self._draw_monitor_overlay()

    def _open_camera(self):
        attempts = []
        if hasattr(cv2, "CAP_MSMF"):
            attempts.append(("MSMF", cv2.CAP_MSMF))
        if hasattr(cv2, "CAP_DSHOW"):
            attempts.append(("DSHOW", cv2.CAP_DSHOW))
        attempts.append(("DEFAULT", cv2.CAP_ANY))

        for backend_name, backend_flag in attempts:
            capture = cv2.VideoCapture(self.camera_index, backend_flag)
            if not capture or not capture.isOpened():
                if capture is not None:
                    capture.release()
                continue
            frame_ok = False
            for _ in range(5):
                ok, _ = capture.read()
                if ok:
                    frame_ok = True
                    break
                time.sleep(0.08)
            if not frame_ok:
                capture.release()
                continue
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, 960)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 540)
            capture.set(cv2.CAP_PROP_FPS, 24)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            return capture, backend_name, "system-camera"

        self._launch_windows_camera()
        for _ in range(16):
            fallback = CameraWindowFallback()
            if fallback.isOpened():
                ok, frame = fallback.read()
                if ok and frame is not None:
                    return fallback, "WINDOW", fallback.source_name
            fallback.release()
            time.sleep(0.35)
        return None, "", ""

    def _launch_windows_camera(self) -> None:
        try:
            os.startfile("microsoft.windows.camera:")
        except OSError:
            subprocess.Popen(
                ["cmd", "/c", "start", "", "microsoft.windows.camera:"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _ensure_hand_tracker(self) -> None:
        if mp is None or self.hand_tracker is not None:
            return
        if not HAND_LANDMARKER_MODEL.exists():
            self.status_var.set("Hand landmarker model is missing.")
            return
        options = HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(HAND_LANDMARKER_MODEL)),
            running_mode=VisionRunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=0.75,
            min_hand_presence_confidence=0.75,
            min_tracking_confidence=0.75,
        )
        self.hand_tracker = HandLandmarker.create_from_options(options)

    def _update_camera_frame(self) -> None:
        if not self.camera_active or self.capture is None:
            return

        frame_started = time.perf_counter()
        ok, frame = self.capture.read()
        if not ok:
            self.status_var.set("Camera read failed while running. Try stopping and enabling the camera again.")
            self._stop_camera()
            return

        frame = cv2.flip(frame, 1)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        if self.hand_tracker is not None:
            self._track_hand(rgb)
            self._draw_hand_overlay_on_frame(rgb)
        rgb = self._fit_frame_to_monitor(rgb)

        if Image is not None and ImageTk is not None:
            self.monitor_pil_image = Image.fromarray(rgb)
            self.monitor_image = ImageTk.PhotoImage(self.monitor_pil_image)
        else:
            ok, png_buffer = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            if ok:
                encoded = base64.b64encode(png_buffer.tobytes())
                self.monitor_image = tk.PhotoImage(data=encoded)

        now = time.perf_counter()
        if self.last_frame_time is not None:
            fps = 1.0 / max(now - self.last_frame_time, 1e-6)
            self.fps_var.set(f"{fps:0.1f} FPS")
        self.last_frame_time = now
        self.latency_var.set(f"{(now - frame_started) * 1000:0.0f} ms")
        self._draw_monitor_overlay()
        self.last_monitor_refresh = time.time()
        self.root.after(50, self._update_camera_frame)

    def _track_hand(self, rgb_frame) -> None:
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
        timestamp_ms = int(time.time() * 1000)
        results = self.hand_tracker.detect_for_video(mp_image, timestamp_ms)
        hand_landmarks = None
        handedness = None
        if results.hand_landmarks:
            hand_landmarks = results.hand_landmarks[0]
            if results.handedness and results.handedness[0]:
                handedness = results.handedness[0][0].category_name
        self.hand_landmarks = hand_landmarks
        self.hand_center = None
        if hand_landmarks is None:
            self.hand_var.set("No hand detected")
            self._set_no_hand_pose()
            return
        self.hand_var.set(f"{handedness or 'Hand'} tracked")
        self._update_finger_values(hand_landmarks, rgb_frame.shape[1], rgb_frame.shape[0], handedness)

    def _update_finger_values(self, landmarks, frame_width: int, frame_height: int, handedness: str | None = None) -> None:
        pts = landmarks
        xs = [int(point.x * frame_width) for point in pts]
        ys = [int(point.y * frame_height) for point in pts]
        self.hand_center = (sum(xs) // len(xs), sum(ys) // len(ys))

        target_values = {
            "thumb": self._thumb_value(pts, handedness),
            "index": self._finger_value("index", pts, 8, 5),
            "middle": self._finger_value("middle", pts, 12, 9),
            "ring": self._finger_value("ring", pts, 16, 13),
            "pinky": self._finger_value("pinky", pts, 20, 17),
            "wrist": self._wrist_value(self.hand_center[0], frame_width),
        }
        self._apply_smoothed_values(target_values)

    def _thumb_value(self, pts, handedness: str | None = None) -> int:
        tip = pts[4]
        mcp = pts[2]
        index_mcp = pts[5]
        wrist = pts[0]
        base_span = self._distance(mcp, index_mcp) + 1e-6
        distance_ratio = self._distance(tip, index_mcp) / base_span
        lateral = (tip.x - mcp.x) if (handedness or "").lower() == "right" else (mcp.x - tip.x)
        lateral_ratio = lateral / (abs(index_mcp.x - wrist.x) + 1e-6)
        open_metric = max(distance_ratio, lateral_ratio + 0.6)
        command_ratio = self._normalize_range(open_metric, 0.55, 1.55)
        return self._snap_command(command_ratio)

    def _finger_value(self, finger_name: str, pts, tip_index: int, base_index: int) -> int:
        tip = pts[tip_index]
        dip = pts[tip_index - 1]
        pip = pts[tip_index - 2]
        mcp = pts[base_index]
        span = abs(mcp.y - pip.y) + 1e-6
        tip_metric = (tip.y - pip.y) / span
        dip_metric = (dip.y - pip.y) / span
        curl_metric = (tip_metric * 0.75) + (dip_metric * 0.25)
        open_reference, closed_reference = FINGER_THRESHOLDS[finger_name]
        command_ratio = self._normalize_range(curl_metric, closed_reference, open_reference)
        if finger_name == "middle":
            command_ratio = max(0.0, min(1.0, command_ratio * 1.05))
        return self._snap_command(command_ratio)

    def _wrist_value(self, center_x: int, frame_width: int) -> int:
        normalized = max(0.0, min(1.0, center_x / max(frame_width, 1)))
        return int(normalized * MAX_FINGER_VALUE)

    def _distance(self, point_a, point_b) -> float:
        return math.hypot(point_a.x - point_b.x, point_a.y - point_b.y)

    def _normalize_range(self, value: float, open_reference: float, closed_reference: float) -> float:
        span = closed_reference - open_reference
        if abs(span) < 1e-6:
            return 0.0
        normalized = (value - open_reference) / span
        return max(0.0, min(1.0, normalized))

    def _snap_command(self, ratio: float) -> int:
        if ratio <= 0.12:
            return 0
        if ratio >= 0.88:
            return MAX_FINGER_VALUE
        return int(ratio * MAX_FINGER_VALUE)

    def _apply_smoothed_values(self, target_values: dict[str, int]) -> None:
        smoothing = float(self.smoothing_var.get())
        dead_zone = int(self.dead_zone_var.get())
        for name, target in target_values.items():
            current = self.last_values[name]
            if abs(target - current) <= dead_zone:
                target = current
            blended = int(current + (target - current) * max(0.05, min(0.95, smoothing)))
            clamped = max(0, min(MAX_FINGER_VALUE, blended))
            self.last_values[name] = clamped
        self._refresh_preview_pose()
        self._update_reaction_state()
        self._maybe_send_pose()

    def _set_no_hand_pose(self) -> None:
        zero_pose = {
            "thumb": 0,
            "index": 0,
            "middle": 0,
            "ring": 0,
            "pinky": 0,
            "wrist": 0,
        }
        for name, value in zero_pose.items():
            self.last_values[name] = value
        self._refresh_preview_pose()
        self.gesture_name_var.set("Waiting")
        self.gesture_emoji_var.set("\u270b")
        self.last_serial_payload = None
        self.pending_serial_payload = None
        self._send_home_pose()

    def _update_reaction_state(self) -> None:
        thumb = self.thumb_var.get()
        index = self.index_var.get()
        middle = self.middle_var.get()
        ring = self.ring_var.get()
        pinky = self.pinky_var.get()

        open_cutoff = 72
        open_flags = {
            "thumb": thumb >= open_cutoff,
            "index": index >= open_cutoff,
            "middle": middle >= open_cutoff,
            "ring": ring >= open_cutoff,
            "pinky": pinky >= open_cutoff,
        }
        signature = (
            int(open_flags["thumb"]),
            int(open_flags["index"]),
            int(open_flags["middle"]),
            int(open_flags["ring"]),
            int(open_flags["pinky"]),
        )
        gesture_map = {
            (1, 0, 0, 0, 0): ("ThumpsUp", "\U0001f44d"),
            (0, 1, 0, 0, 0): ("You", "\U0001f449"),
            (0, 0, 1, 0, 0): ("Nooo", "\U0001faf0"),
            (0, 0, 0, 0, 1): ("ChuChu", "\U0001faf0"),
            (0, 1, 0, 0, 1): ("Spider", "\U0001f577\ufe0f"),
            (1, 1, 0, 0, 0): ("Point", "\U0001f449"),
            (0, 1, 1, 0, 0): ("Peace", "\u270c\ufe0f"),
            (0, 0, 1, 1, 1): ("Super", "\U0001f91f"),
            (0, 1, 1, 1, 1): ("Four", "\U0001f590\ufe0f"),
            (1, 1, 1, 1, 1): ("Opened", "\U0001f590\ufe0f"),
            (0, 0, 0, 0, 0): ("closed", "\u270a"),
            (1, 1, 0, 0, 1): ("BaBa", "\U0001f91f"),
            (1, 0, 0, 0, 1): ("Call", "\U0001f919"),
            (1, 1, 1, 0, 0): ("Shoot", "\U0001faf0"),
        }
        name, emoji = gesture_map.get(signature, ("Hand Pose", "\u270b"))

        self.gesture_name_var.set(name)
        self.gesture_emoji_var.set(emoji)

    def _maybe_send_pose(self) -> None:
        if self.serial_link is None or not self.serial_link.is_open or not self.serial_ready:
            return
        payload = self._preview_pose_payload()
        now = time.time()
        if self.last_serial_payload is not None and payload == self.last_serial_payload and (now - self.last_serial_send_time) < 0.25:
            return
        if (now - self.last_serial_send_time) < 0.05:
            return
        line = f"POSE {payload[0]} {payload[1]} {payload[2]} {payload[3]} {payload[4]} {payload[5]}\n"
        try:
            self.serial_link.write(line.encode("ascii"))
            self.last_serial_payload = payload
            self.pending_serial_payload = None
            self.last_serial_send_time = now
            self.serial_status_var.set("POSE sent")
        except Exception as exc:
            self.connection_var.set(f"Write failed: {self.connected_port or 'serial'}")
            self.status_var.set(f"Serial send error: {exc}")
            self.serial_status_var.set("POSE write failed")
            self._disconnect_serial_device()
            self._schedule_auto_serial_probe()

    def _send_home_pose(self) -> None:
        if self.serial_link is None or not self.serial_link.is_open or not self.serial_ready:
            return
        now = time.time()
        if self.last_serial_payload == ("HOME",) and (now - self.last_serial_send_time) < 0.25:
            return
        try:
            self.serial_link.write(b"HOME\n")
            self.last_serial_payload = ("HOME",)
            self.pending_serial_payload = None
            self.last_serial_send_time = now
            self.serial_status_var.set("HOME sent")
        except Exception as exc:
            self.connection_var.set(f"Write failed: {self.connected_port or 'serial'}")
            self.status_var.set(f"Serial send error: {exc}")
            self.serial_status_var.set("HOME write failed")
            self._disconnect_serial_device()
            self._schedule_auto_serial_probe()

    def _preview_pose_payload(self) -> tuple[int, int, int, int, int, int]:
        # This UI works in openness on a 0..180 scale; the board expects closure (0 = open hand)
        # on thumb 0..60, fingers and wrist 0..160.
        def closure(value: int, channel_max: int) -> int:
            return int(round((MAX_FINGER_VALUE - max(0, min(MAX_FINGER_VALUE, value))) / MAX_FINGER_VALUE * channel_max))

        return (
            closure(self.thumb_var.get(), 60),
            closure(self.index_var.get(), 160),
            closure(self.middle_var.get(), 160),
            closure(self.ring_var.get(), 160),
            closure(self.pinky_var.get(), 160),
            int(round(max(0, min(MAX_FINGER_VALUE, self.wrist_var.get())) / MAX_FINGER_VALUE * 160)),
        )

    def _apply_joint_limit(self, source_value: int, max_angle: int) -> int:
        source_value = max(0, min(180, int(source_value)))
        max_angle = max(0, min(180, int(max_angle)))
        return int(round((source_value / 180.0) * max_angle))

    def _refresh_preview_pose(self) -> None:
        limited_pose = {
            "thumb": self._apply_joint_limit(self.last_values["thumb"], self.thumb_limit_var.get()),
            "index": self._apply_joint_limit(self.last_values["index"], self.index_limit_var.get()),
            "middle": self._apply_joint_limit(self.last_values["middle"], self.middle_limit_var.get()),
            "ring": self._apply_joint_limit(self.last_values["ring"], self.ring_limit_var.get()),
            "pinky": self._apply_joint_limit(self.last_values["pinky"], self.pinky_limit_var.get()),
            "wrist": self._apply_joint_limit(self.last_values["wrist"], self.wrist_limit_var.get()),
        }
        self.thumb_var.set(limited_pose["thumb"])
        self.index_var.set(limited_pose["index"])
        self.middle_var.set(limited_pose["middle"])
        self.ring_var.set(limited_pose["ring"])
        self.pinky_var.set(limited_pose["pinky"])
        self.wrist_var.set(limited_pose["wrist"])
        self._refresh_preview_scale_limits()

    def _refresh_preview_scale_limits(self) -> None:
        scale_limits = {
            "thumb": self.thumb_limit_var.get(),
            "index": self.index_limit_var.get(),
            "middle": self.middle_limit_var.get(),
            "ring": self.ring_limit_var.get(),
            "pinky": self.pinky_limit_var.get(),
            "wrist": self.wrist_limit_var.get(),
        }
        variable_map = {
            "thumb": self.thumb_var,
            "index": self.index_var,
            "middle": self.middle_var,
            "ring": self.ring_var,
            "pinky": self.pinky_var,
            "wrist": self.wrist_var,
        }
        for name, maximum in scale_limits.items():
            scale = self.preview_scales.get(name)
            if scale is None:
                continue
            max_value = max(0, min(180, int(maximum)))
            scale.configure(to=max_value)
            current_value = variable_map[name].get()
            if current_value > max_value:
                variable_map[name].set(max_value)

    def _on_limit_change(self) -> None:
        self._refresh_preview_pose()
        self._update_reaction_state()
        self.last_serial_payload = None
        self._maybe_send_pose()

    def _poll_serial(self) -> None:
        if self.serial_link is None or not self.serial_link.is_open:
            return
        now = time.time()
        try:
            while self.serial_link.in_waiting > 0:
                line = self.serial_link.readline().decode("ascii", errors="ignore").strip()
                if not line:
                    continue
                self._handle_serial_line(line)
        except Exception as exc:
            self.connection_var.set(f"Read failed: {self.connected_port or 'serial'}")
            self.status_var.set(f"Serial read error: {exc}")
            self._disconnect_serial_device()
            self._schedule_auto_serial_probe()
            return

        if self.serial_probe_active and not self.serial_ready and self.serial_probe_deadline and now >= self.serial_probe_deadline:
            failed_port = self.connected_port or "serial port"
            self.scan_state_var.set(f"No Mega response on {failed_port}; trying the next COM port.")
            self.status_var.set(f"Probe timeout on {failed_port}")
            self._disconnect_serial_device()
            self.root.after(80, self._probe_next_serial_candidate)
            return

        if not self.serial_ready and (now - self.last_status_ping_time) >= 0.5:
            self._send_serial_command("STATUS")
            self.last_status_ping_time = now
            self.serial_status_var.set("Requesting STATUS")
        elif self.serial_ready and (now - self.last_status_ping_time) >= 0.9:
            self._send_serial_command("PING")
            self.last_status_ping_time = now
            self.serial_status_var.set("PING")

        self.root.after(40, self._poll_serial)

    def _send_serial_command(self, command: str) -> None:
        if self.serial_link is None or not self.serial_link.is_open:
            return
        try:
            self.serial_link.write(f"{command}\n".encode("ascii"))
        except Exception:
            pass

    def _handle_serial_line(self, line: str) -> None:
        if line == "STATUS READY" or line.endswith("_READY"):
            self._cancel_auto_serial_probe()
            self.serial_ready = True
            self.last_ack_time = time.time()
            self.connection_var.set(f"Connected on {self.connected_port}")
            self.scan_state_var.set(f"Board ready on {self.connected_port}")
            self.status_var.set(f"Serial ready on {self.connected_port}")
            self.serial_status_var.set(line)
            if self.hand_var.get() == "No hand detected":
                self._send_home_pose()
            else:
                self._maybe_send_pose()
            return
        if line == "HOME READY":
            self.last_ack_time = time.time()
            self.connection_var.set(f"Connected on {self.connected_port}")
            self.serial_status_var.set("HOME READY")
            return
        if line.startswith("ACK POSE"):
            self.last_ack_time = time.time()
            self.pending_serial_payload = None
            self.connection_var.set(f"Connected on {self.connected_port}")
            self.serial_status_var.set("ACK POSE")
            return
        if line == "PONG":
            self.last_ack_time = time.time()
            self.serial_status_var.set("PONG")
            return
        if line.startswith("ERR "):
            self.status_var.set(line)
            self.serial_status_var.set(line)

    def _draw_hand_overlay_on_frame(self, rgb_frame) -> None:
        if self.hand_landmarks is None:
            return
        frame_height, frame_width = rgb_frame.shape[:2]
        points: list[tuple[int, int]] = []
        for point in self.hand_landmarks:
            x = int(point.x * frame_width)
            y = int(point.y * frame_height)
            points.append((x, y))
        segment_colors = {
            frozenset((0, 1)): "thumb",
            frozenset((1, 2)): "thumb",
            frozenset((2, 3)): "thumb",
            frozenset((3, 4)): "thumb",
            frozenset((0, 5)): "index",
            frozenset((5, 6)): "index",
            frozenset((6, 7)): "index",
            frozenset((7, 8)): "index",
            frozenset((5, 9)): "middle",
            frozenset((9, 10)): "middle",
            frozenset((10, 11)): "middle",
            frozenset((11, 12)): "middle",
            frozenset((9, 13)): "ring",
            frozenset((13, 14)): "ring",
            frozenset((14, 15)): "ring",
            frozenset((15, 16)): "ring",
            frozenset((13, 17)): "pinky",
            frozenset((17, 18)): "pinky",
            frozenset((18, 19)): "pinky",
            frozenset((19, 20)): "pinky",
            frozenset((0, 17)): "pinky",
        }
        landmark_colors = {
            0: "thumb",
            1: "thumb", 2: "thumb", 3: "thumb", 4: "thumb",
            5: "index", 6: "index", 7: "index", 8: "index",
            9: "middle", 10: "middle", 11: "middle", 12: "middle",
            13: "ring", 14: "ring", 15: "ring", 16: "ring",
            17: "pinky", 18: "pinky", 19: "pinky", 20: "pinky",
        }

        for start_index, end_index in HAND_CONNECTIONS:
            start_point = points[start_index]
            end_point = points[end_index]
            color_name = segment_colors.get(frozenset((start_index, end_index)), "wrist")
            hex_color = FINGER_TRACE_COLORS.get(color_name, "#EAF1F8")
            bgr_color = self._hex_to_bgr(hex_color)
            cv2.line(rgb_frame, start_point, end_point, bgr_color, 2, cv2.LINE_AA)
        for index, (x, y) in enumerate(points):
            color_name = landmark_colors.get(index, "wrist")
            hex_color = FINGER_TRACE_COLORS.get(color_name, "#EAF1F8")
            bgr_color = self._hex_to_bgr(hex_color)
            cv2.circle(rgb_frame, (x, y), 2, bgr_color, -1, cv2.LINE_AA)
            cv2.circle(rgb_frame, (x, y), 4, (18, 42, 51), 1, cv2.LINE_AA)
        if self.hand_center is not None:
            cv2.circle(rgb_frame, self.hand_center, 5, (255, 98, 109), 1, cv2.LINE_AA)

    def _fit_frame_to_monitor(self, rgb_frame):
        canvas_width = max(self.monitor_canvas.winfo_width(), 860)
        canvas_height = max(self.monitor_canvas.winfo_height(), 450)
        x1, y1, x2, y2 = self._monitor_frame_box(canvas_width, canvas_height)
        target_width = max(1, x2 - x1)
        target_height = max(1, y2 - y1)
        frame_height, frame_width = rgb_frame.shape[:2]
        scale = max(target_width / frame_width, target_height / frame_height)
        new_size = (max(1, int(frame_width * scale)), max(1, int(frame_height * scale)))
        resized = cv2.resize(rgb_frame, new_size, interpolation=cv2.INTER_LINEAR)
        y_offset = max((resized.shape[0] - target_height) // 2, 0)
        x_offset = max((resized.shape[1] - target_width) // 2, 0)
        return resized[y_offset:y_offset + target_height, x_offset:x_offset + target_width]

    def _format_uptime(self) -> str:
        elapsed = int(time.time() - self.start_time)
        hours = elapsed // 3600
        minutes = (elapsed % 3600) // 60
        seconds = elapsed % 60
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    def _on_mousewheel(self, event: tk.Event) -> None:
        self.scroll_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_canvas_resize(self, event: tk.Event) -> None:
        target_width = max(event.width - 20, 1200)
        self.scroll_canvas.itemconfigure(self.content_window, width=target_width)

    def run(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.mainloop()

    def _on_close(self) -> None:
        self._disconnect_serial_device()
        self._stop_camera()
        if self.hand_tracker is not None:
            self.hand_tracker.close()
            self.hand_tracker = None
        self.root.destroy()


def main() -> int:
    mutex_handle = acquire_single_instance_mutex()
    if mutex_handle is None:
        return 1
    app = GestureControlApp()
    try:
        app.run()
        return 0
    finally:
        ctypes.windll.kernel32.CloseHandle(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
